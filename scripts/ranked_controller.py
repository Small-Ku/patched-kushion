#!/usr/bin/env python3
"""Pure helpers for ranked same-run wave planning and result validation."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from publish_release import sha256
from version_fanout import (
    DECLARED_CODE_POLICY,
    FORWARD_CODE_POLICY,
    normalized_code_policy,
    resolve_stock_candidate_identity,
    source_candidate_key,
    variant_for_version,
)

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
    require(plan.get("schemaVersion") == 1 and plan.get("repository") == repository and plan.get("packagingProfile") in {"release", "dev"}, "invalid parent plan")
    rows = [row for row in plan.get("targets", []) if row.get("key") == key]
    require(len(rows) == 1 and bool(SAFE_KEY.fullmatch(key)), "invalid target key")
    return rows[0]


def validate_graph(graph: dict, target: dict) -> None:
    require(graph.get("kind") == "source-acquisition-dag" and graph.get("executionPolicy") == "ranked", "invalid ranked graph")
    require(graph.get("declaredVersions") == target["versions"], "graph/plan version mismatch")
    require(set(graph.get("abiVersionRanking", {})) == {a["arch"] for a in target["arches"]}, "graph/plan ABI mismatch")
    require(target.get("forwardCompatibility") is True or not graph.get("forwardProbeVersions"), "forward candidates not permitted")
    for arch, rows in graph.get("abiVersionRanking", {}).items():
        require(isinstance(rows, list), f"{arch}: invalid candidate ranking")
        seen = set()
        for row in rows:
            require(isinstance(row, dict) and isinstance(row.get("version"), str), f"{arch}: invalid ranked candidate")
            try:
                policy = normalized_code_policy(row.get("codePolicy"))
            except ValueError as exc:
                raise ValueError(f"{arch}: invalid ranked code policy") from exc
            identity = (row["version"], policy)
            require(identity not in seen, f"{arch}: duplicate ranked candidate {identity}")
            seen.add(identity)
            if policy == FORWARD_CODE_POLICY:
                require(target.get("forwardCompatibility") is True, "forward code candidate not permitted")
                require(row.get("compatibility") == "forward-probe", "forward code candidate must be explicit")


def candidate_branches(
    graph: dict, target: dict, version: str, keys: list[str],
    code_policy: str = DECLARED_CODE_POLICY,
    stock_identities: dict[str, dict[str, Any]] | None = None,
) -> list[dict]:
    require(bool(SAFE_VERSION.fullmatch(version)), "invalid candidate version")
    require(isinstance(keys, list) and bool(keys) and all(isinstance(k, str) and SAFE_KEY.fullmatch(k) for k in keys) and len(keys) == len(set(keys)), "invalid candidate keys")
    policy = normalized_code_policy(code_policy)
    selected = set(keys)
    branches = []
    for branch in target["arches"]:
        arch = branch["arch"]
        variants = [v for v in branch["variants"] if v["key"] in selected]
        if not variants:
            continue
        matches = [
            r for r in graph["abiVersionRanking"][arch]
            if r["version"] == version and normalized_code_policy(r.get("codePolicy")) == policy
        ]
        require(len(matches) == 1, "version outside ABI ranking")
        identity = (stock_identities or {}).get(arch)
        actual = None
        if identity is not None:
            require(isinstance(identity, dict), f"{arch}: invalid checked stock identity")
            expected = resolve_stock_candidate_identity(
                target["arches"], version, arch, policy,
                identity.get("actualVersionCode"),
            )
            require(identity == expected, f"{arch}: checked stock identity mismatch")
            actual = expected["actualVersionCode"]
        # Keep final publication optionality; do not make acquisition of other
        # ABI branches depend on this branch being available at this version.
        filtered = []
        for variant in variants:
            expanded = variant_for_version(
                variant, version, matches[0]["compatibility"],
                source_candidate_key(version, policy), arch,
                code_policy=policy, actual_version_code=actual,
            )
            selected.remove(variant["key"])
            filtered.append({**variant, "reuseByInputId": {k: v for k, v in variant.get("reuseByInputId", {}).items() if k != expanded["inputId"]}})
        branches.append({**branch, "sourcePriority": "desired" if branch.get("sourcePriority") == "required" else branch.get("sourcePriority", "desired"), "variants": filtered})
    require(not selected, "candidate keys outside parent plan")
    return branches


def exact_graph(
    graph: dict, version: str,
    code_policy: str = DECLARED_CODE_POLICY,
) -> dict:
    require(graph.get("executionPolicy") == "ranked" and bool(SAFE_VERSION.fullmatch(version)), "invalid ranked graph projection")
    policy = normalized_code_policy(code_policy)
    rows = [row for row in graph["versions"] if row["version"] == version]
    require(len(rows) == 1, "candidate missing from graph")
    matches_any = False
    for arch, ranking in graph.get("abiVersionRanking", {}).items():
        matches = [
            row for row in ranking
            if row.get("version") == version
            and normalized_code_policy(row.get("codePolicy")) == policy
        ]
        require(len(matches) <= 1, f"{arch}: duplicate candidate policy in ABI ranking")
        matches_any |= bool(matches)
    # A forward code candidate is meaningful only for the ABI(s) with an
    # explicit alternate contract. candidate_branches filters selected ABIs.
    require(matches_any, "candidate policy missing from ABI ranking")
    out = {k: v for k, v in graph.items() if k not in {"executionPolicy", "abiVersionRanking"}}
    projected = {
        **rows[0],
        "codePolicy": policy,
        "compatibility": "forward-probe" if policy == FORWARD_CODE_POLICY else rows[0]["compatibility"],
    }
    out["candidateCodePolicy"] = policy
    out["versions"] = [projected]
    out["versionTraversal"] = [version]
    out["candidateVersions"] = [version]
    out["forwardProbeVersions"] = [v for v in graph.get("forwardProbeVersions", []) if v == version]
    out["nodes"] = [n for n in graph.get("nodes", []) if n.get("version") in {None, version}]
    node_ids = {n["id"] for n in out["nodes"]}
    out["edges"] = [e for e in graph.get("edges", []) if e["from"] in node_ids and e["to"] in node_ids]
    out["acquisitionOrder"] = [a for a in graph.get("acquisitionOrder", []) if a["version"] == version]
    return out


def expected_variants(
    candidate: dict, target: str,
    stock_codes: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict]:
    policy = normalized_code_policy(candidate.get("codePolicy"))
    candidate_arches = {branch["arch"] for branch in candidate["arches"]}
    identities: dict[str, dict[str, Any]] = {}
    for arch, raw in (stock_codes or {}).items():
        require(arch in candidate_arches, f"{arch}: checked stock identity outside candidate")
        require(isinstance(raw, dict), f"{arch}: invalid checked stock identity")
        expected = resolve_stock_candidate_identity(
            candidate["arches"], candidate["version"], arch, policy,
            raw.get("actualVersionCode"),
        )
        require(raw == expected, f"{arch}: checked stock identity mismatch")
        identities[arch] = expected
    result: dict[str, dict] = {}
    for branch in candidate["arches"]:
        arch = branch["arch"]
        identity = identities.get(arch)
        actual = identity.get("actualVersionCode") if identity else None
        for variant in branch["variants"]:
            expanded = variant_for_version(
                variant, candidate["version"], candidate["compatibility"],
                candidate["versionKey"], arch,
                code_policy=policy, actual_version_code=actual,
            )
            row = {
                "key": expanded["resultKey"],
                "variantKey": expanded["key"],
                "inputId": expanded["inputId"],
                "target": target,
                "arch": arch,
                "mode": expanded["mode"],
                "version": candidate["version"],
                "sourceCodePolicy": policy,
            }
            if expanded.get("declaredVersionCode") is not None:
                row["declaredVersionCode"] = expanded["declaredVersionCode"]
            if actual is not None:
                row["stockVersionCode"] = actual
            result[expanded["resultKey"]] = row
    return result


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


def project_main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["project"])
    p.add_argument("--graph", type=Path, required=True)
    p.add_argument("--graph-digest", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--code-policy", default=DECLARED_CODE_POLICY)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    require(sha256(a.graph) == a.graph_digest.upper(), "ranked graph digest mismatch")
    write(a.output, exact_graph(read(a.graph), a.version, a.code_policy))


if __name__ == "__main__":
    project_main()
