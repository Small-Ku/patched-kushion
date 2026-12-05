#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
cat > "$tmp/graph.json" <<'JSON'
{"kind":"source-acquisition-dag","versionTraversal":["3.0","2.0"],"versions":[{"version":"3.0","compatibility":"forward-probe"},{"version":"2.0","compatibility":"declared"}]}
JSON
mkdir -p "$tmp/status/a" "$tmp/status/b"
printf '%s\n' '{"version":"3.0","ready":true,"strategy":"partition","sourceKey":"fixture-3"}' > "$tmp/status/a/source-status.json"
printf '%s\n' '{"version":"2.0","ready":true,"strategy":"branches","sourceKey":"fixture-2"}' > "$tmp/status/b/source-status.json"
arches='[{"key":"fixture--arm64-v8a","arch":"arm64-v8a","optional":false,"sourcePriority":"required","stockPolicyHash":"stock-policy","variants":[{"key":"fixture--arm64-v8a--apk","mode":"apk","candidateInputIds":{"2.0":"known"},"inputBase":"base","forwardCompatibility":true,"reuseByInputId":{},"optional":false,"sourcePriority":"required","sourcePolicyHash":"source-policy","patchProfileHash":"profile","patchAssetHash":"asset"}]}]'
out=$(scripts/version_fanout.py collect --graph "$tmp/graph.json" --statuses-root "$tmp/status" --arches-json "$arches")
[ "$(jq '.include|length' <<<"$out")" -eq 2 ]
[ "$(jq -r '.include[]|select(.version=="2.0")|.branch.variants[0].inputId' <<<"$out")" = known ]
forward=$(jq -r '.include[]|select(.version=="3.0")|.branch.variants[0].inputId' <<<"$out")
[ "${#forward}" -eq 64 ]
[ "$(jq -r '.include[]|select(.version=="3.0")|.branch.variants[0].compatibility' <<<"$out")" = forward-probe ]
[ "$(jq -r '.include[]|select(.version=="3.0")|.branch.variants[0].resultKey' <<<"$out")" != fixture--arm64-v8a--apk ]
[ "$(jq -r '.include[]|select(.version=="2.0")|.sourceCacheKey|length' <<<"$out")" -eq 64 ]
forward_reuse=$(python3 - <<'PY_REUSE'
import hashlib, json
value={"base":"base","version":"3.0","arch":"arm64-v8a","mode":"apk"}
raw=json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()
print(hashlib.sha256(raw).hexdigest())
PY_REUSE
)
arches_reuse=$(jq -c --arg forward "$forward_reuse" '.[0].variants[0].reuseByInputId={"known":{"inputId":"known","version":"2.0","assetId":20,"assetName":"fixture-2.apk","sha256":"AA","releaseTag":"9"},($forward):{"inputId":$forward,"version":"3.0","assetId":30,"assetName":"fixture-3.apk","sha256":"BB","releaseTag":"9"}}' <<<"$arches")
candidates=$(scripts/version_fanout.py candidates --graph "$tmp/graph.json" --arches-json "$arches_reuse")
[ "$(jq '[.[]|select(.allReusable==true)]|length' <<<"$candidates")" -eq 2 ]
source_cache=$(jq -r '.[]|select(.version=="2.0")|.sourceCacheKey' <<<"$candidates")
[ "${#source_cache}" -eq 64 ]

pruned_candidates=$(scripts/version_fanout.py candidates \
  --graph "$tmp/graph.json" --arches-json "$arches_reuse" \
  --prune-reuse --reuse-statuses-output "$tmp/reused-status" --target-key fixture)
[ "$(jq 'length' <<<"$pruned_candidates")" -eq 0 ]
[ "$(find "$tmp/reused-status" -name source-status.json | wc -l)" -eq 2 ]
rm -rf "$tmp/status-pruned"; mkdir -p "$tmp/status-pruned"
cp -a "$tmp/reused-status/." "$tmp/status-pruned/"
pruned=$(scripts/version_fanout.py collect \
  --graph "$tmp/graph.json" --statuses-root "$tmp/status-pruned" --arches-json "$arches_reuse" \
  --prune-reuse --reuse-output "$tmp/reuse.json" --target Fixture)
[ "$(jq '.include|length' <<<"$pruned")" -eq 0 ]
[ "$(jq '.reused|length' "$tmp/reuse.json")" -eq 2 ]
scripts/write-reuse-results.py --manifest "$tmp/reuse.json" --output-dir "$tmp/reuse-results"
[ "$(find "$tmp/reuse-results" -name result.json | wc -l)" -eq 2 ]
jq -e '.target=="Fixture" and .reused==true and .sourceAssetId==20 and .version=="2.0"' \
  "$tmp/reuse-results/fixture--arm64-v8a--apk--2.0-d84bdb34/result.json" >/dev/null

arches_patch_changed=$(jq -c '.[0].variants[0].patchAssetHash="different-patch"' <<<"$arches_reuse")
source_cache_after_patch=$(scripts/version_fanout.py candidates --graph "$tmp/graph.json" --arches-json "$arches_patch_changed" | jq -r '.[]|select(.version=="2.0")|.sourceCacheKey')
[ "$source_cache_after_patch" = "$source_cache" ]

arches_stock_policy_changed=$(jq -c '.[0].stockPolicyHash="different-stock-policy"' <<<"$arches_reuse")
source_cache_after_stock_policy=$(scripts/version_fanout.py candidates --graph "$tmp/graph.json" --arches-json "$arches_stock_policy_changed" | jq -r '.[]|select(.version=="2.0")|.sourceCacheKey')
[ "$source_cache_after_stock_policy" = "$source_cache" ]

arches_source_policy_changed=$(jq -c '.[0].variants[0].sourcePolicyHash="different-composition-or-acquisition-policy"' <<<"$arches_reuse")
source_cache_after_source_policy=$(scripts/version_fanout.py candidates --graph "$tmp/graph.json" --arches-json "$arches_source_policy_changed" | jq -r '.[]|select(.version=="2.0")|.sourceCacheKey')
[ "$source_cache_after_source_policy" != "$source_cache" ]

# Ranked discovery includes the entire advertised candidate set. The frontier
# consumes at most one candidate per unresolved variant, not a fixed number
# of candidates per ABI. Same-version source work is grouped within the wave.
python3 - "$tmp" <<'PY'
import hashlib
import json
import subprocess
import sys
from pathlib import Path
sys.path.insert(0, 'scripts')
from source_graph import rank_abi_versions, requested_rows
from version_fanout import next_ranked_wave, version_key, variant_for_version
from publish_release import load_results

root = Path(sys.argv[1]) / 'ranked'
root.mkdir()
results_root = root / 'results'
results_root.mkdir()
architectures = ['universal', 'arm64-v8a', 'arm-v7a', 'x86', 'x86_64']
newer = ['5.0', '4.0', '3.0', '2.5']
declared = ['2.0', '1.0']
provider = dict(source='apkpure', configured=True, status='ready', versions=newer,
    abiCoverage={'3.0': ['arm64-v8a','arm-v7a'], '2.5': architectures[1:]},
    abiCoverageCompleteVersions=newer)
observations = root / 'observations.json'
observations.write_text(json.dumps([provider]))
graph_path = root / 'graph.json'
subprocess.run([sys.executable, 'scripts/source_graph.py', '--observations', str(observations),
    '--versions-json', json.dumps(declared), '--arches-json', json.dumps(architectures),
    '--ranked', '--include-forward', '--output', str(graph_path)], check=True, stdout=subprocess.DEVNULL)
graph = json.loads(graph_path.read_text())
assert graph['forwardProbeVersions'] == newer and 'forwardProbeLimit' not in graph
assert all(len(rows) == 6 for rows in graph['abiVersionRanking'].values())
assert [v['version'] for v in graph['abiVersionRanking']['universal']] == newer + declared
assert [v['version'] for v in graph['abiVersionRanking']['arm64-v8a']] == ['3.0','2.5','2.0','1.0','5.0','4.0']
assert graph['abiVersionRanking']['x86'][0]['version'] == '2.5'
# Unknown metadata from another ready advertising provider prevents deferral.
unknown = dict(source='googleplay', configured=True, status='ready', versions=['5.0'])
rank = rank_abi_versions(newer, declared, [provider, unknown], requested_rows(architectures))
assert rank['arm64-v8a'][0] == {'version':'5.0','compatibility':'forward-probe','evidence':'unknown'}
opaque = dict(source='direct', configured=True, status='ready', versionOpaque=True, versions=[])
assert rank_abi_versions(newer, declared, [provider, opaque], requested_rows(architectures))['x86'][0]['version'] == '5.0'
assert rank_abi_versions(newer, declared, [], requested_rows(architectures))['x86'][0]['version'] == '5.0'
# The old bulk fan-out must fail closed on the new graph.
assert subprocess.run([sys.executable,'scripts/version_fanout.py','candidates','--graph',str(graph_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0


def make_variant(arch, mode):
    return dict(key=f'fixture--{arch}--{mode}', target='Fixture', arch=arch, mode=mode,
        candidateInputIds={v:f'{arch}-{mode}-{v}' for v in declared}, inputBase='base',
        forwardCompatibility=True, reuseByInputId={}, optional=True, sourcePriority='desired', sourcePolicyHash='source-policy')


branches = [dict(key=f'fixture--{arch}', arch=arch, optional=True, sourcePriority='desired', stockPolicyHash='stock-policy',
    variants=[make_variant(arch,'apk')] + ([make_variant(arch,'module')] if arch == 'arm64-v8a' else [])) for arch in architectures]
by_key = {v['key']:v for b in branches for v in b['variants']}


def wave(attempted=()):
    return next_ranked_wave(graph, branches, load_results(results_root), target='Fixture', attempted=set(attempted))


def selected(w):
    return {c['version']: {b['arch']:[v['mode'] for v in b['variants']] for b in c['arches']} for c in w['source']}


def write_result(arch, mode, version, status, **extra):
    v = by_key[f'fixture--{arch}--{mode}']
    expanded = variant_for_version(v,version,'forward-probe' if version in newer else 'declared',version_key(version),arch)
    folder = results_root / expanded['resultKey']
    folder.mkdir()
    row = dict(schemaVersion=1,key=expanded['resultKey'],variantKey=v['key'],inputId=expanded['inputId'],target='Fixture',arch=arch,mode=mode,version=version,status=status,**extra)
    if status == 'ready':
        payload = b'fixture payload'
        (folder/'fixture.apk').write_bytes(payload)
        row.update(assetName='fixture.apk',sha256=hashlib.sha256(payload).hexdigest())
    (folder/'result.json').write_text(json.dumps(row))
    return expanded['resultKey']

# Required publication and per-candidate source acquisition are independent.
branches[1]['optional'] = False
branches[1]['sourcePriority'] = 'required'
for variant in branches[1]['variants']:
    variant['optional'] = False
    variant['sourcePriority'] = 'required'
first = wave()
arm = next(b for row in first['source'] for b in row['arches'] if b['arch'] == 'arm64-v8a')
assert arm['optional'] is False and arm['sourcePriority'] == 'desired'
assert all(v['optional'] is False and v['sourcePriority'] == 'required' for v in arm['variants'])
assert selected(first) == {'5.0':{'universal':['apk']}, '3.0':{'arm64-v8a':['apk','module'],'arm-v7a':['apk']}, '2.5':{'x86':['apk'],'x86_64':['apk']}}
assert all(len(row['sourceCacheKey']) == 64 and row['allReusable'] is False for row in first['source'])
cli = subprocess.check_output([sys.executable,'scripts/version_fanout.py','next-wave','--graph',str(graph_path),'--arches-json',json.dumps(branches),'--target','Fixture','--results-root',str(results_root)])
assert json.loads(cli) == first
write_result('universal','apk','5.0','ready')
write_result('arm64-v8a','apk','3.0','ready')
write_result('arm64-v8a','module','3.0','failed',failed=True,category='patch-incompatible',failureClass='compatibility')
write_result('arm-v7a','apk','3.0','failed',failed=True,category='network-failed',failureClass='infrastructure')
write_result('x86','apk','2.5','failed',failed=True,category='wrong-abi',failureClass='source')
missing = variant_for_version(by_key['fixture--x86_64--apk'],'2.5','forward-probe',version_key('2.5'),'x86_64')['resultKey']
second = wave([missing])
assert selected(second) == {'2.5':{'arm64-v8a':['module']}, '2.0':{'x86':['apk']}}
assert {d['variantKey']:d['status'] for d in second['dispositions']} == {
 'fixture--universal--apk':'ready','fixture--arm64-v8a--apk':'ready','fixture--arm64-v8a--module':'pending',
 'fixture--arm-v7a--apk':'blocked','fixture--x86--apk':'pending','fixture--x86_64--apk':'blocked'}
# Reuse requires exact input identity and a real ledger asset reference.
x86 = by_key['fixture--x86--apk']
x86['reuseByInputId'][x86['candidateInputIds']['2.0']] = dict(inputId=x86['candidateInputIds']['2.0'],version='2.0',assetId=7,assetName='old.apk',sha256='A'*64)
third = wave([missing])
assert selected(third) == {'2.5':{'arm64-v8a':['module']}} and len(third['reused']) == 1
# Exhaustion is determined by evidence and results, not by the old count.
only = {**branches[0], 'variants': [{**branches[0]['variants'][0], 'forwardCompatibility': True}]}
rejected = {}
for candidate in graph['abiVersionRanking']['universal']:
    current = next_ranked_wave(graph, [only], rejected, target='Fixture')
    assert len(current['source']) == 1 and current['source'][0]['version'] == candidate['version']
    v = current['source'][0]['arches'][0]['variants'][0]
    row = dict(schemaVersion=1, key=v['resultKey'], variantKey=v['key'], inputId=v['inputId'],
        target='Fixture', arch='universal', mode='apk', version=candidate['version'],
        status='failed', failed=True, category='patch-incompatible', failureClass='compatibility')
    rejected[row['key']] = (row, None)
exhausted = next_ranked_wave(graph, [only], rejected, target='Fixture')
assert not exhausted['source'] and exhausted['dispositions'][0]['status'] == 'exhausted'
first_key = next(iter(rejected))
rejected[first_key] = ({**rejected[first_key][0], 'category':'signing-failed', 'failureClass':'security'}, None)
blocked = next_ranked_wave(graph, [only], rejected, target='Fixture')
assert not blocked['source'] and blocked['dispositions'][0]['status'] == 'blocked'
# A stale or malformed result is not allowed to satisfy a different input.
ready_file = next(p for p in results_root.rglob('result.json') if json.loads(p.read_text())['arch'] == 'universal')
ready_row = json.loads(ready_file.read_text())
ready_file.write_text(json.dumps(dict(ready_row,inputId='wrong')))
try:
    wave()
except ValueError as exc:
    assert 'identity mismatch' in str(exc)
else:
    raise AssertionError('stale result accepted')
ready_file.write_text(json.dumps(ready_row))
(ready_file.parent/'fixture.apk').write_bytes(b'corrupted')
try:
    load_results(results_root)
except SystemExit as exc:
    assert 'digest mismatch' in str(exc)
else:
    raise AssertionError('corrupt artifact accepted')
PY

echo 'version fanout test passed'
