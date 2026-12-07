#!/usr/bin/env python3
"""Plan/evaluate native Actions waves using same-run artifact handoffs."""
from __future__ import annotations

import argparse
import json
import re
from typing import Any
import os
import shutil
import subprocess
import sys
from pathlib import Path

from publish_release import load_results, sha256
from version_fanout import next_ranked_wave

SAFE_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")
SAFE_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,255}")

def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"))


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def target_plan(plan: dict, key: str, repository: str) -> dict:
    require(plan.get("schemaVersion") == 1 and plan.get("repository") == repository and plan.get("packagingProfile") == "release", "invalid parent plan")
    rows = [row for row in plan.get("targets", []) if row.get("key") == key]
    require(len(rows) == 1 and bool(SAFE_KEY.fullmatch(key)), "invalid target key")
    return rows[0]


def validate_graph(graph: dict, target: dict) -> None:
    require(graph.get("kind") == "source-acquisition-dag" and graph.get("executionPolicy") == "ranked", "invalid ranked graph")
    traversal = graph.get("versionTraversal", [])
    require(isinstance(traversal, list) and all(isinstance(v, str) and SAFE_VERSION.fullmatch(v) for v in traversal) and len(traversal) == len(set(traversal)), "invalid version traversal")
    require(graph.get("declaredVersions") == target["versions"], "graph/plan version mismatch")
    require(set(graph.get("abiVersionRanking", {})) == {a["arch"] for a in target["arches"]}, "graph/plan ABI mismatch")
    require(target.get("forwardCompatibility") is True or not graph.get("forwardProbeVersions"), "forward candidates not permitted")


def exact_graph(graph: dict, version: str) -> dict:
    require(graph.get("executionPolicy") == "ranked" and bool(SAFE_VERSION.fullmatch(version)), "invalid ranked graph projection")
    rows = [row for row in graph["versions"] if row["version"] == version]
    require(len(rows) == 1, "candidate missing from graph")
    out = {k: v for k, v in graph.items() if k not in {"executionPolicy", "abiVersionRanking"}}
    out["versions"] = rows
    out["versionTraversal"] = [version]
    out["candidateVersions"] = [version]
    out["forwardProbeVersions"] = [v for v in graph.get("forwardProbeVersions", []) if v == version]
    out["nodes"] = [n for n in graph.get("nodes", []) if n.get("version") in {None, version}]
    node_ids = {n["id"] for n in out["nodes"]}
    out["edges"] = [e for e in graph.get("edges", []) if e["from"] in node_ids and e["to"] in node_ids]
    out["acquisitionOrder"] = [a for a in graph.get("acquisitionOrder", []) if a["version"] == version]
    return out


def expected_variants(candidate: dict, target: str) -> dict[str, dict]:
    return {v["resultKey"]: {"key": v["resultKey"], "variantKey": v["key"], "inputId": v["inputId"], "target": target, "arch": b["arch"], "mode": v["mode"], "version": candidate["version"]} for b in candidate["arches"] for v in b["variants"]}


def source_rejection(graph: dict, version: str, arch: str, status: dict) -> bool:
    # A single wrong-ABI result is not evidence that all providers rejected it.
    row = next(r for r in graph["versions"] if r["version"] == version)
    providers = set(row["branchSources"])
    diagnostics = status.get("diagnostics") or {}
    attempts = diagnostics.get("providerAttempts", [])
    explicit = {r.get("provider") for r in attempts if r.get("arch") == arch and r.get("status") == "rejected" and r.get("category") in {"wrong-abi", "version-mismatch"}}
    unsafe = any(r.get("arch") in {"", arch} and r.get("category") in {"signer-mismatch", "metadata-request-failed", "metadata-unavailable"} for r in diagnostics.get("events", []))
    return bool(providers) and providers <= explicit and not unsafe


def source_outcome(graph: dict, version: str, arch: str, status: dict, coverage: dict) -> dict | None:
    diagnostics = status.get("diagnostics") or {}
    relevant = [r for r in diagnostics.get("providerAttempts", []) + diagnostics.get("events", [])
                if r.get("arch") in {"", arch}]
    categories = {r.get("category") for r in relevant}
    if diagnostics.get("failureClass") == "security" or categories & {"signer-mismatch", "stock-security-rejected"}:
        return dict(stage="source", category="signer-mismatch" if "signer-mismatch" in categories else "stock-security-rejected",
                    failureClass="security", reason="source acquisition reported a security rejection")
    if categories & {"resource-exhausted", "source-tooling-failed", "split-selection-failed"}:
        return None
    missing = set().union(*(coverage.get(key, []) for key in ("missingRequired", "missingDesired", "missingOptional")))
    absent = (status.get("ready") is False and status.get("acquisitionOutcome") == "failed"
              or status.get("ready") is True and arch in missing and arch not in coverage.get("available", []))
    if absent and source_rejection(graph, version, arch, status):
        return dict(stage="source", category="wrong-abi", failureClass="source",
                    reason="all providers rejected the requested ABI/version")
    known = {"metadata-unavailable", "metadata-request-failed", "payload-failed", "wrong-abi", "version-mismatch"}
    if absent and categories & known and categories <= known | {"unknown"}:
        return dict(stage="source", category="source-unavailable", failureClass="source",
                    reason="no verified source acquired (" + ", ".join(sorted(categories & known)) + ")")
    return None


def missing_variant_outcome(graph: dict, version: str, arch: str, run: dict, source_status: dict, coverage: dict | None = None) -> dict:
    # A successful workflow may have stopped at source acquisition, before
    # creating any Stock/Patch/Package jobs. Preserve the verified outcome.
    if run.get("conclusion") == "success":
        outcome = source_outcome(graph, version, arch, source_status, coverage or {})
        if outcome:
            return outcome
    return dict(stage="source", category="candidate-no-result", failureClass="infrastructure",
                reason="candidate run did not produce a verified result")



def evaluate(graph, target, candidates, raw, sources, output):
    expected = {k: (identity, candidate) for candidate in candidates
                for k, identity in expected_variants(candidate, target['target']).items()}
    found = load_results(raw)
    require(set(found) <= set(expected), 'unexpected wave variant result')
    statuses = {}
    for candidate in candidates:
        folder = sources / candidate['versionKey']
        status = read(folder / 'source-status.json') if (folder / 'source-status.json').is_file() else {}
        coverage = {}
        if status:
            require(status.get('schemaVersion') == 1 and status.get('target') == target['target']
                    and status.get('version') == candidate['version'] and status.get('versionKey') == candidate['versionKey'], 'source result identity mismatch')
        if (folder / 'source.json').is_file():
            source = read(folder / 'source.json')
            require(source.get('schemaVersion') == 2 and source.get('target') == target['target']
                    and source.get('version') == candidate['version'], 'source coverage identity mismatch')
            if source.get('status') == 'ready':
                coverage = source.get('coverage') or {}
        # Matrix job result is aggregate: a failing sibling version must not
        # turn a proven source outage into an unrelated infrastructure failure.
        marker = folder / 'candidate-conclusion.json'
        candidate_conclusion = 'failure'
        if marker.is_file():
            record = read(marker)
            require(record.get('schemaVersion') == 1 and record.get('target') == target['target']
                    and record.get('version') == candidate['version']
                    and record.get('conclusion') in {'success', 'failure'}, 'candidate conclusion identity mismatch')
            candidate_conclusion = record['conclusion']
        statuses[candidate['version']] = status, coverage, candidate_conclusion
    for key, (identity, candidate) in expected.items():
        status, coverage, candidate_conclusion = statuses[candidate['version']]
        if key in found:
            row, asset = found[key]
            require(all(row.get(k) == v for k, v in identity.items()), 'wave variant identity mismatch')
            require(row.get('reused') is not True, 'unexpected wave reuse')
            state = row.get('status')
            require((state == 'ready' and asset is not None and not row.get('failed') and not row.get('skipped'))
                    or (state == 'failed' and row.get('failed') is True and not row.get('skipped'))
                    or (state == 'skipped' and row.get('skipped') is True and not row.get('failed')), 'invalid wave result state')
            if candidate_conclusion == 'success' and state in {'failed', 'skipped'} and row.get('failureClass') == 'input':
                outcome = source_outcome(graph, candidate['version'], identity['arch'], status, coverage)
                source_skip = (row.get('category') in {'patch-unavailable', 'patch-required-unavailable'}
                               and str(row.get('reason', '')).startswith('No configured stock source could acquire '))
                if outcome and (source_skip or outcome['category'] == 'wrong-abi' or outcome['failureClass'] == 'security'):
                    row.update(outcome)
        else:
            asset = None
            outcome = missing_variant_outcome(graph, candidate['version'], identity['arch'], {'conclusion': candidate_conclusion}, status, coverage)
            row = {**identity, 'schemaVersion': 1, 'status': 'failed', 'failed': True, **outcome,
                   'compatibility': candidate['compatibility'], 'traversalIndex': candidate['traversalIndex']}
        destination = output / key
        write(destination / 'result.json', row)
        if asset is not None:
            shutil.copyfile(asset, destination / asset.name)
    return load_results(output)


def next_wave(graph, target, *, previous, raw, sources, output, limit_reached=False):
    """Previously digest-verified rows are decision metadata, not release assets.

    The publishing stage independently verifies the original APK bytes again.
    A wave only consumes the exact variants planned by its predecessor.
    """
    validate_graph(graph, target)
    rows = previous.get('results', {}) if previous else {}
    results = {k: (v, Path('verified-in-earlier-wave') if v.get('status') == 'ready' else None) for k, v in rows.items()}
    if previous:
        new = evaluate(graph, target, previous['candidates'], raw, sources, output)
        require(not set(new) & set(results), 'duplicate wave result')
        results.update(new)
    while True:
        wave = next_ranked_wave(graph, target['arches'], results, target=target['target'])
        if not wave['reused']:
            break
        manifest = output.parent / 'reuse.json'
        reuse_dir = output.parent / 'reuse'
        write(manifest, {'reused': wave['reused']})
        subprocess.run([sys.executable, 'scripts/write-reuse-results.py', '--manifest', str(manifest), '--output-dir', str(reuse_dir)], check=True)
        new = load_results(reuse_dir)
        require(not set(new) & set(results), 'duplicate reuse result')
        for key, (row, _) in new.items():
            write(output / key / 'result.json', row)
        results.update(new)
        shutil.rmtree(reuse_dir)
    return {'schemaVersion': 1, 'target': target['target'], 'results': {k: row for k, (row, _) in results.items()},
            'candidates': wave['source'], 'dispositions': wave['dispositions'],
            'capacityExceeded': bool(limit_reached and wave['source'])}


def main():
    p = argparse.ArgumentParser()
    p.add_argument('command', choices=['evaluate', 'project'])
    p.add_argument('--version', default='')
    p.add_argument('--graph-digest', default='')
    p.add_argument('--plan', type=Path)
    p.add_argument('--graph', type=Path, required=True)
    p.add_argument('--target-key')
    p.add_argument('--previous', type=Path)
    p.add_argument('--raw', type=Path)
    p.add_argument('--sources', type=Path)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--limit-reached', action='store_true')
    a = p.parse_args()
    graph = read(a.graph)
    if a.command == 'project':
        require(sha256(a.graph) == a.graph_digest.upper(), 'ranked graph digest mismatch')
        write(a.output, exact_graph(graph, a.version))
        return
    require(a.plan is not None and a.target_key and a.raw is not None and a.sources is not None, 'missing wave evaluation inputs')
    plan = read(a.plan)
    target = target_plan(plan, a.target_key, os.environ['GITHUB_REPOSITORY'])
    previous = read(a.previous) if a.previous else None
    digest = sha256(a.graph)
    if previous:
        require(previous.get('schemaVersion') == 1 and previous.get('target') == target['target']
                and previous.get('graphDigest') == digest and previous.get('planDigest') == sha256(a.plan), 'wave state identity mismatch')
    state = next_wave(graph, target, previous=previous, raw=a.raw, sources=a.sources,
                      output=a.output / 'variants', limit_reached=a.limit_reached)
    state.update(graphDigest=digest, planDigest=sha256(a.plan))
    write(a.output / 'state.json', state)
    for key, row in load_results(a.output / 'variants').items():
        write(a.output / 'metadata' / key / 'result.json', row[0])
    matrix = {'include': [{'version': c['version'], 'versionKey': c['versionKey'], 'arches': compact(c['arches'])} for c in state['candidates']]}
    with Path(os.environ['GITHUB_OUTPUT']).open('a', encoding='utf-8') as out:
        for k, v in {'matrix': compact(matrix), 'has_candidates': str(bool(state['candidates'])).lower(),
                     'graph_digest': digest, 'release_tag': str(plan['releaseTag']),
                     'capacity_exceeded': str(state['capacityExceeded']).lower()}.items():
            out.write(f'{k}={v}\n')
    print(compact({'dispositions': state['dispositions'], 'next': matrix}))


if __name__ == '__main__':
    main()
