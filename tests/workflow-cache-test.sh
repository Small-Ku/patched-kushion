#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"
build=$(cat .github/workflows/build.yml)
arch=$(cat .github/workflows/build-arch.yml)
pipeline=$(cat .github/workflows/pipeline.yml)

source_key=$(grep 'key: patched-kushion-source-v3-' .github/workflows/build.yml | head -1)
[[ "$source_key" == *'matrix.candidate.sourceCacheKey'* ]]
[[ "$source_key" != *'patchAssetHash'* ]]
stock_key=$(grep 'key: patched-kushion-stock-v3-' .github/workflows/build-arch.yml | head -1)
[[ "$stock_key" == *'inputs.source_cache_key'* ]]
[[ "$stock_key" == *'inputs.stock_policy_hash'* ]]
patch_key=$(grep 'key: patched-kushion-patch-v4-' .github/workflows/build-arch.yml | head -1)
[[ "$patch_key" != *'steps.variant.outputs.input_id'* ]]
[[ "$patch_key" == *'matrix.variant.patchProfileHash'* ]]
[[ "$patch_key" == *'inputs.branch_key'* ]]
[[ "$patch_key" == *'steps.patch_identity.outputs.stock_sha'* ]]
[[ "$patch_key" == *'steps.patch_identity.outputs.signing_sha'* ]]
[[ "$patch_key" != *'release_tag'* ]]
[[ "$arch" == *"inputs.force_build != true"* ]]
[[ "$pipeline" == *"force_build:"* ]]
[[ "$build" == *"cache_handoff.py source"* ]]
[[ "$arch" == *"cache_handoff.py stock"* ]]
[[ "$arch" == *"cache_handoff.py patch"* ]]

python3 - <<'PYORDER'
import re
from pathlib import Path

build = Path('.github/workflows/build.yml').read_text()
arch = Path('.github/workflows/build-arch.yml').read_text()
# Patch validation initializes the locked toolchain before test-key generation.
# setup-pixi cannot be invoked twice on the same runner.
patch = arch.split('\n  patch:\n', 1)[1].split('\n  package:\n', 1)[0]
assert '&& inputs.test_signing\n        uses: ./.github/actions/setup-toolchain' in patch
assert 'name: Set Up Locked Toolchain\n        if: inputs.test_signing != true &&' in patch
assert patch.count('uses: ./.github/actions/setup-toolchain') == 2

# The test signing provider is public, pinned by the existing digest check,
# fetched once in the test plan and handed off to both test signing jobs.
real_test = Path('.github/workflows/validate-ranked-real.yml').read_text()
assert "key: patched-kushion-test-bcprov-v1-${{ hashFiles('scripts/ensure-bcprov.sh') }}" in real_test
assert 'path: ${{ runner.temp }}/test-bcprov-cache/patched-kushion' in real_test
assert 'provider=$(scripts/ensure-bcprov.sh)' in real_test
assert 'BCPROV_JAR="$PWD/test-bcprov/bcprov.jar" scripts/ensure-bcprov.sh' in real_test
assert 'name: test-bcprov-${{ github.run_attempt }}' in real_test
assert 'path: test-bcprov/bcprov.jar' in real_test
assert arch.count('name: test-bcprov-${{ github.run_attempt }}') == 2
for stage, status in ((patch, 'stock_status'), (arch.split('\n  package:\n',1)[1], 'patch_status')):
    condition = f"if: steps.variant.outputs.reuse != 'true' && steps.{status}.outputs.ready == 'true' && inputs.test_signing"
    assert 'name: Download Test Signing Provider\n        ' + condition in stage
    assert 'name: Generate Ephemeral Validation Identity\n        ' + condition in stage
    assert stage.index('Download Test Signing Provider') < stage.index('Generate Ephemeral Validation Identity')
    assert 'BCPROV_JAR: ${{ github.workspace }}/test-bcprov/bcprov.jar' in stage


# Pruning, normal source restore/save and stock fallback must agree on the
# implementation fingerprint, including every out-of-line source adapter.
source_hashes = [
    re.search(r"hashFiles\(([^\n]+?)\)", line).group(1)
    for workflow in (build, arch)
    for line in workflow.splitlines()
    if ('patched-kushion-source-v3-' in line or '--source-impl-hash' in line)
    and 'hashFiles(' in line
]
assert len(source_hashes) == 7, source_hashes
assert len(set(source_hashes)) == 1, source_hashes
for adapter in ('googleplay', 'apkfab_inventory', 'apkpure_inventory', 'aptoide_inventory'):
    assert f"'scripts/{adapter}.py'" in source_hashes[0], adapter
# Prepared Stock cannot bypass a changed acquisition implementation through
# the planner's stock-cache fast path.
stock_hashes = [
    re.search(r"hashFiles\(([^\n]+?)\)", line).group(1)
    for workflow in (build, arch)
    for line in workflow.splitlines()
    if ('patched-kushion-stock-v3-' in line or '--stock-impl-hash' in line)
    and 'hashFiles(' in line
]
assert len(stock_hashes) == 5, stock_hashes
assert len(set(stock_hashes)) == 1, stock_hashes
assert set(source_hashes[0].split(', ')) <= set(stock_hashes[0].split(', '))
assert "'scripts/stock_policy.py'" not in source_hashes[0]
assert "'scripts/stock_policy.py'" in stock_hashes[0]

source = build[build.index('  source:\n'):build.index('  collect:\n')]
assert source.index('Restore Acquired Source Cache') < source.index('Set Up Locked Toolchain')
assert "if: matrix.candidate.allReusable != true && steps.source_cache.outputs.cache-hit != 'true'" in source
assert "steps.status.outputs.cacheable == 'true'" in source
assert "coverage.missingDesired" in source and "coverage.missingOptional" in source

discover = build[build.index('  discover:\n'):build.index('  source:\n')]
assert 'scripts/cache_prune.py' in discover
assert '--source-impl-hash' in discover and '--stock-impl-hash' in discover
assert 'actions: read' in build[:build.index('jobs:')]

collect = build[build.index('  collect:\n'):build.index('  arch:\n')]
assert 'Set Up Locked Toolchain' not in collect
# A planner cache hit skips source, but a successful collect can still produce
# a matrix. Override the implicit success() check on skipped ancestors.
arch_job = build[build.index('  arch:\n'):build.index('  validate-handoff:\n')]
assert "if: ${{ !cancelled() && needs.collect.result == 'success' && needs.collect.outputs.has_arches == '1' }}" in arch_job

stock = arch[arch.index('  stock:\n'):arch.index('  patch:\n')]
assert stock.index('Restore Prepared Stock Cache') < stock.index('Set Up Locked Toolchain')
assert stock.index('Validate Prepared Stock Cache') < stock.index('Set Up Locked Toolchain')
# A raw restore hit may be a stale negative or corrupt cache. Every downstream
# source/stock path follows the independently validated positive-only output.
gate = stock[stock.index('  - name: Validate Prepared Stock Cache'):stock.index('  - name: Time Source Cache Restore')]
assert 'id: stock_accepted' in gate and 'echo "hit=$accepted"' in gate
assert 'cache_handoff.py stock' in gate and 'stock_cache.py cacheable' in gate
assert 'rm -rf -- stock-result' in gate
flow = stock[stock.index('  - name: Time Source Cache Restore'):stock.index('  - name: Time Stock Cache Save')]
assert 'stock_cache.outputs.cache-hit' not in flow
assert 'stock_accepted.outputs.hit' in flow
# Cache keys are immutable: do not try to overwrite a rejected exact hit.
save = stock[stock.index('  - name: Time Stock Cache Save'):stock.index('  - name: Retain Stock Cache Measurements')]
assert "steps.stock_cache.outputs.cache-hit != 'true'" in save
assert stock.index('Restore Planner-Pruned Source Cache') < stock.index('Set Up Locked Toolchain')
planner_source = stock[stock.index('Restore Planner-Pruned Source Cache'):stock.index('Validate Planner-Pruned Source Cache')]
assert 'path: source-result' in planner_source
assert 'Recover Source After Planner Cache Race' in stock
assert 'BUILD_STOCK_CACHE_V3: "true"' in stock
assert "steps.stock_status.outputs.cacheable == 'true'" in stock
assert 'source-result/source.cache.json' in stock
assert 'stock_cache.py identity' in arch
assert 'stock_cache.py seal-source' in source
assert 'cache_metrics.py record' in source and 'cache_metrics.py record' in stock
assert "inputs.source_strategy == 'source-cache'" in stock
assert "inputs.source_strategy == 'stock-cache'" in stock

patch = arch[arch.index('  patch:\n'):arch.index('  package:\n')]
identity = patch[patch.index('Resolve Patch Cache Identity'):patch.index('Time Patch Cache Restore')]
assert 'sha256sum signing/package/package.keystore signing/package/package.p12' in identity
assert '${APK_KEY_ALIAS:-patched-kushion}' in identity
assert '${APK_SIGNER_NAME:-patched-kushion}' in identity
assert 'stock.standalone-selection.json' in identity
assert patch.index('Restore Patch Result Cache') < patch.index('Set Up Locked Toolchain')
assert patch.index('Validate Patch Result Cache') < patch.index('Restore Patch Prebuilt Cache')

package = arch[arch.index('  package:\n'):]
assert package.index('Read Patch Status') < package.index('Set Up Locked Toolchain')
PYORDER

echo 'workflow cross-run cache policy test passed'
