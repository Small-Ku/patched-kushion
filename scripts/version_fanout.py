#!/usr/bin/env python3
"""Expand source-discovery versions into independent build fan-out nodes."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
from typing import Any


def load(path: Path) -> Any:
    return json.loads(path.read_text())


def sha_json(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def version_key(version: str) -> str:
    readable = re.sub(r"[^A-Za-z0-9._-]+", "-", version).strip("-._") or "version"
    readable = readable[:48]
    suffix = hashlib.sha256(version.encode()).hexdigest()[:8]
    return f"{readable}-{suffix}"


def candidate_rows(graph: dict[str, Any], arches: list[Any] | None = None) -> list[dict[str, Any]]:
    if graph.get("executionPolicy") == "ranked":
        raise ValueError("ranked graphs must use next-wave, not bulk fan-out")
    rows_by_version = {
        str(row.get("version")): row
        for row in graph.get("versions", [])
        if isinstance(row, dict) and row.get("version")
    }
    result: list[dict[str, str]] = []
    for traversal_index, value in enumerate(graph.get("versionTraversal", [])):
        version = str(value)
        row = rows_by_version.get(version, {})
        candidate: dict[str, Any] = {
            "version": version,
            "versionKey": version_key(version),
            "compatibility": str(row.get("compatibility", "declared")),
            "traversalIndex": traversal_index,
        }
        if arches is not None:
            expanded = []
            source_policies: set[str] = set()
            stock_policies: set[str] = set()
            source_arches: list[dict[str, str]] = []
            for raw_branch in arches:
                if not isinstance(raw_branch, dict):
                    continue
                source_arches.append({
                    "arch": str(raw_branch.get("arch", "")),
                    "priority": str(raw_branch.get("sourcePriority", "required")),
                })
                stock_policy = str(raw_branch.get("stockPolicyHash", ""))
                if stock_policy:
                    stock_policies.add(stock_policy)
                for variant in raw_branch.get("variants", []):
                    if isinstance(variant, dict):
                        policy = str(variant.get("sourcePolicyHash", ""))
                        if policy:
                            source_policies.add(policy)
                        expanded.append(variant_for_version(variant, version, candidate["compatibility"], candidate["versionKey"], str(raw_branch.get("arch", "")), traversal_index))
            if len(source_policies) != 1:
                raise SystemExit(f"version {version!r}: expected one source policy hash, got {len(source_policies)}")
            if len(stock_policies) != 1:
                raise SystemExit(f"version {version!r}: expected one stock policy hash, got {len(stock_policies)}")
            candidate["sourceCacheKey"] = sha_json({
                "schemaVersion": 3,
                "version": version,
                "sourcePolicyHash": next(iter(source_policies)),
                "arches": sorted(source_arches, key=lambda row: (row["arch"], row["priority"])),
            })
            candidate["allReusable"] = bool(expanded) and all(isinstance(variant.get("reuse"), dict) for variant in expanded)
        result.append(candidate)
    return result


def variant_for_version(variant: dict[str, Any], version: str, compatibility: str, key: str, arch: str, traversal_index: int = 0) -> dict[str, Any]:
    candidates = variant.get("candidateInputIds")
    input_id = str(candidates.get(version, "")) if isinstance(candidates, dict) else ""
    if not input_id:
        if compatibility != "forward-probe" or variant.get("forwardCompatibility", False) is not True:
            raise SystemExit(f"{variant.get('key')}: version {version!r} is outside the allowed compatibility fan-out")
        base = str(variant.get("inputBase", ""))
        if not base:
            raise SystemExit(f"{variant.get('key')}: forward probe has no inputBase")
        input_id = sha_json({
            "base": base,
            "version": version,
            "arch": arch,
            "mode": variant["mode"],
        })

    reuse_index = variant.get("reuseByInputId")
    reuse = reuse_index.get(input_id) if isinstance(reuse_index, dict) else None
    out = dict(variant)
    out["inputId"] = input_id
    out["selectedVersion"] = version
    out["compatibility"] = compatibility
    out["traversalIndex"] = traversal_index
    out["resultKey"] = f"{variant['key']}--{key}"
    out["reuse"] = reuse if isinstance(reuse, dict) else None
    return out


def collect(graph: dict[str, Any], statuses_root: Path, arches: list[Any], *, prune_reuse: bool = False, target: str = "") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    args_target = target
    statuses: dict[str, dict[str, Any]] = {}
    for path in statuses_root.rglob("source-status.json"):
        row = load(path)
        if not isinstance(row, dict) or not row.get("version"):
            continue
        statuses[str(row["version"])] = row

    candidates = {row["version"]: row for row in candidate_rows(graph, arches)}
    result: list[dict[str, Any]] = []
    reused: list[dict[str, Any]] = []
    for version in graph.get("versionTraversal", []):
        version = str(version)
        status = statuses.get(version)
        if not isinstance(status, dict) or status.get("ready") is not True:
            continue
        candidate = candidates[version]
        for raw_branch in arches:
            if not isinstance(raw_branch, dict) or not isinstance(raw_branch.get("arch"), str):
                raise SystemExit("arches JSON contains an invalid branch")
            branch = dict(raw_branch)
            variants = branch.get("variants", [])
            if not isinstance(variants, list):
                raise SystemExit("architecture branch variants must be an array")
            expanded = [
                variant_for_version(v, version, candidate["compatibility"], candidate["versionKey"], str(branch["arch"]), int(candidate.get("traversalIndex", 0)))
                for v in variants if isinstance(v, dict)
            ]
            branch["key"] = f"{branch['key']}--{candidate['versionKey']}"
            if prune_reuse:
                pending = []
                for variant in expanded:
                    if isinstance(variant.get("reuse"), dict):
                        reused.append({
                            "target": args_target,
                            "version": version,
                            "arch": str(branch["arch"]),
                            "variant": variant,
                        })
                    else:
                        pending.append(variant)
                if not pending:
                    continue
                branch["variants"] = pending
            else:
                branch["variants"] = expanded
            result.append({
                **candidate,
                "sourceStrategy": str(status.get("strategy") or "partition"),
                "sourceKey": str(status.get("sourceKey") or candidate["versionKey"]),
                "branch": branch,
            })
    return result, reused


def candidate_rejected(row: dict[str, Any]) -> bool:
    """Advance on explicit incompatibility or a confirmed acquisition failure.

    Source unavailability is local to this run, not compatibility evidence.
    Unknown input, infrastructure, identity and security failures still stop.
    """
    status = row.get("status")
    if (status == "failed" and row.get("failed") is not True) or (status == "skipped" and row.get("skipped") is not True):
        return False
    if row.get("reused") is True or (row.get("failed") is True and row.get("skipped") is True):
        return False
    return (row.get("failureClass"), row.get("category")) in {
        ("compatibility", "patch-incompatible"),
        ("source", "wrong-abi"),
        ("source", "version-mismatch"),
        ("source", "source-unavailable"),
        ("input", "wrong-abi"),
        ("input", "version-mismatch"),
    }


def exact_reuse(variant: dict[str, Any]) -> bool:
    reuse = variant.get("reuse")
    return (isinstance(reuse, dict) and reuse.get("inputId") == variant["inputId"]
            and reuse.get("version") == variant["selectedVersion"]
            and isinstance(reuse.get("assetId"), int) and reuse["assetId"] > 0
            and bool(reuse.get("assetName"))
            and bool(re.fullmatch(r"[0-9a-fA-F]{64}", str(reuse.get("sha256", "")))))


def next_ranked_wave(
    graph: dict[str, Any], arches: list[dict[str, Any]],
    results: dict[str, tuple[dict[str, Any], Path | None]],
    *, target: str, attempted: set[str] | None = None,
) -> dict[str, Any]:
    """Select one remaining candidate per variant, grouping Source by version.

    Results must have been loaded through the existing digest-checked result
    loader. This planner neither invokes the pipeline nor publishes artifacts.
    All failures are scoped to this execution; no negative cache is written.
    """
    ranking = graph.get("abiVersionRanking")
    if graph.get("executionPolicy") != "ranked" or not isinstance(ranking, dict):
        raise ValueError("missing per-ABI version ranking")
    graph_versions = {row["version"]: row["compatibility"] for row in graph["versions"]}
    attempted = attempted or set()
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    compatibility: dict[str, str] = {}
    dispositions = []
    reused = []
    for branch in arches:
        arch = branch["arch"]
        candidates = ranking.get(arch)
        if not isinstance(candidates, list) or not candidates:
            raise ValueError(f"missing version ranking for {arch}")
        for variant in branch["variants"]:
            if variant.get("target", target) != target or variant.get("arch", arch) != arch:
                raise ValueError("variant does not belong to this target/ABI")
            disposition = {"variantKey": variant["key"], "arch": arch, "mode": variant["mode"]}
            if len({row["version"] for row in candidates}) != len(candidates):
                raise ValueError(f"duplicate ranked candidate for {arch}")
            for index, candidate in enumerate(candidates):
                version = candidate["version"]
                kind = candidate["compatibility"]
                if graph_versions.get(version) != kind:
                    raise ValueError(f"ranked version outside source graph: {version}")
                expanded = variant_for_version(variant, version, kind, version_key(version), arch, index)
                result_key = expanded["resultKey"]
                identity = {"key": result_key, "variantKey": variant["key"], "inputId": expanded["inputId"],
                            "target": target, "arch": arch, "mode": variant["mode"], "version": version}
                if result_key in results:
                    row, asset = results[result_key]
                    if row.get("schemaVersion") != 1 or any(row.get(k) != v for k, v in identity.items()):
                        raise ValueError(f"result identity mismatch: {result_key}")
                    status = row.get("status")
                    if status == "ready" and asset is not None and row.get("failed") is not True and row.get("skipped") is not True and row.get("reused") is not True:
                        disposition.update(status="ready", version=version)
                        break
                    if status == "reused" and row.get("reused") is True and exact_reuse(expanded):
                        reuse = expanded["reuse"]
                        if row.get("sourceAssetId") != reuse["assetId"] or row.get("assetName") != reuse["assetName"] or str(row.get("sha256", "")).upper() != str(reuse["sha256"]).upper():
                            raise ValueError(f"reused asset identity mismatch: {result_key}")
                        disposition.update(status="ready", version=version)
                        break
                    if status in {"failed", "skipped"} and candidate_rejected(row):
                        continue
                    disposition.update(status="blocked", version=version, reason="non-candidate-specific or invalid result")
                    break
                if result_key in attempted:
                    disposition.update(status="blocked", version=version, reason="attempt produced no result")
                    break
                if exact_reuse(expanded):
                    reused.append({"target": target, "version": version, "arch": arch, "variant": expanded})
                    disposition.update(status="reuse", version=version)
                    break
                if version in compatibility and compatibility[version] != kind:
                    raise ValueError(f"inconsistent compatibility for {version}")
                compatibility[version] = kind
                # Invalid ledger metadata must not be recovered by downstream
                # calls to variant_for_version on the selected branch.
                expanded["reuse"] = None
                expanded["reuseByInputId"] = {k: v for k, v in (expanded.get("reuseByInputId") or {}).items() if k != expanded["inputId"]}
                branches = grouped.setdefault(version, {})
                # A failed acquisition for this version cannot veto another
                # ABI's candidate. Required/optional publication flags remain
                # unchanged; source acquisition is best effort for this wave.
                priority = branch.get("sourcePriority", "required")
                selected = branches.setdefault(arch, {**branch, "sourcePriority": "desired" if priority == "required" else priority, "variants": []})
                selected["variants"].append(expanded)
                disposition.update(status="pending", version=version)
                break
            else:
                disposition.update(status="exhausted")
            dispositions.append(disposition)
    source = []
    for version, branches in grouped.items():
        selected_arches = list(branches.values())
        one = {"versionTraversal": [version], "versions": [{"version": version, "compatibility": compatibility[version]}]}
        candidate = candidate_rows(one, selected_arches)[0]
        candidate["traversalIndex"] = graph["versionTraversal"].index(version)
        source.append({**candidate, "allReusable": False, "arches": selected_arches})
    return {"source": source, "reused": reused, "dispositions": dispositions}


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command", required=True)
    cp = sub.add_parser("candidates")
    cp.add_argument("--graph", type=Path, required=True)
    cp.add_argument("--arches-json", default="")
    cp.add_argument("--prune-reuse", action="store_true")
    cp.add_argument("--reuse-statuses-output", type=Path)
    cp.add_argument("--target-key", default="")
    xp = sub.add_parser("collect")
    xp.add_argument("--graph", type=Path, required=True)
    xp.add_argument("--statuses-root", type=Path, required=True)
    xp.add_argument("--arches-json", required=True)
    xp.add_argument("--prune-reuse", action="store_true")
    xp.add_argument("--reuse-output", type=Path)
    xp.add_argument("--target", default="")
    wp = sub.add_parser("next-wave")
    wp.add_argument("--graph", type=Path, required=True)
    wp.add_argument("--arches-json", required=True)
    wp.add_argument("--results-root", type=Path, required=True)
    wp.add_argument("--attempted-json", default="[]")
    wp.add_argument("--target", required=True)
    args = ap.parse_args()

    graph = load(args.graph)
    if not isinstance(graph, dict) or graph.get("kind") != "source-acquisition-dag":
        raise SystemExit("invalid source acquisition DAG")
    if args.command == "next-wave":
        from publish_release import load_results
        arches = json.loads(args.arches_json)
        attempted = json.loads(args.attempted_json)
        if not isinstance(arches, list) or not isinstance(attempted, list) or not all(isinstance(key, str) for key in attempted):
            raise SystemExit("invalid ranked execution input")
        wave = next_ranked_wave(graph, arches, load_results(args.results_root), target=args.target, attempted=set(attempted))
        print(json.dumps(wave, separators=(",", ":")))
        return
    if args.command == "candidates":
        arches = None
        if args.arches_json:
            arches = json.loads(args.arches_json)
            if not isinstance(arches, list):
                raise SystemExit("arches JSON must be an array")
        rows = candidate_rows(graph, arches)
        if args.prune_reuse:
            if args.reuse_statuses_output is None or not args.target_key:
                raise SystemExit("--prune-reuse requires --reuse-statuses-output and --target-key")
            pending = []
            for row in rows:
                if row.get("allReusable") is not True:
                    pending.append(row)
                    continue
                output = args.reuse_statuses_output / str(row["versionKey"]) / "source-status.json"
                output.parent.mkdir(parents=True, exist_ok=True)
                status = {
                    "schemaVersion": 1,
                    "target": "",
                    "version": row["version"],
                    "versionKey": row["versionKey"],
                    "compatibility": row["compatibility"],
                    "traversalIndex": row["traversalIndex"],
                    "sourceKey": f"{args.target_key}--{row['versionKey']}",
                    "strategy": "reuse",
                    "ready": True,
                    "acquisitionOutcome": "reused",
                    "exitCode": "",
                    "category": "",
                    "reason": "",
                    "diagnostics": {},
                }
                output.write_text(json.dumps(status, indent=2, sort_keys=True) + "\n")
            rows = pending
        print(json.dumps(rows, separators=(",", ":")))
        return
    arches = json.loads(args.arches_json)
    if not isinstance(arches, list):
        raise SystemExit("arches JSON must be an array")
    included, reused = collect(graph, args.statuses_root, arches, prune_reuse=args.prune_reuse, target=args.target)
    if args.reuse_output is not None:
        args.reuse_output.parent.mkdir(parents=True, exist_ok=True)
        args.reuse_output.write_text(json.dumps({"schemaVersion": 1, "reused": reused}, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"include": included}, separators=(",", ":")))


if __name__ == "__main__":
    main()
