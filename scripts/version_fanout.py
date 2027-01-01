#!/usr/bin/env python3
"""Expand source-discovery versions into independent build fan-out nodes."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
from typing import Any


DECLARED_CODE_POLICY = "declared"
FORWARD_CODE_POLICY = "forward-version-code"
CODE_POLICIES = {DECLARED_CODE_POLICY, FORWARD_CODE_POLICY}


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


def normalized_code_policy(value: Any = DECLARED_CODE_POLICY) -> str:
    policy = str(value or DECLARED_CODE_POLICY)
    if policy not in CODE_POLICIES:
        raise ValueError(f"invalid source code policy: {policy}")
    return policy


def positive_version_code(value: Any, *, field: str = "versionCode") -> int:
    if isinstance(value, bool):
        raise ValueError(f"invalid {field}")
    try:
        code = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid {field}") from exc
    if code <= 0:
        raise ValueError(f"invalid {field}")
    return code


def _arch_variants(arches: list[Any], arch: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for branch in arches:
        if not isinstance(branch, dict) or str(branch.get("arch", "")) != arch:
            continue
        for variant in branch.get("variants", []):
            if isinstance(variant, dict):
                out.append(variant)
    return out


def declared_version_code(arches: list[Any], version: str, arch: str) -> int | None:
    version = str(version).lstrip("v")
    codes = {
        positive_version_code((variant.get("declaredVersionCodes") or {}).get(version),
                              field="declared versionCode")
        for variant in _arch_variants(arches, arch)
        if isinstance(variant.get("declaredVersionCodes"), dict)
        and variant["declaredVersionCodes"].get(version) is not None
    }
    if len(codes) > 1:
        raise ValueError(f"ambiguous declared versionCode for {arch} {version}")
    return next(iter(codes)) if codes else None


def forward_code_allowed(arches: list[Any], version: str, arch: str) -> bool:
    version = str(version).lstrip("v")
    declared = declared_version_code(arches, version, arch)
    return declared is not None and any(
        variant.get("forwardCompatibility") is True for variant in _arch_variants(arches, arch)
    )


def stock_candidate_identity(
    version: str,
    arch: str,
    code_policy: str,
    actual_version_code: Any,
    *,
    declared_version_code_value: Any = None,
) -> dict[str, Any]:
    policy = normalized_code_policy(code_policy)
    actual = positive_version_code(actual_version_code, field="actual stock versionCode")
    declared = None
    if declared_version_code_value not in (None, ""):
        declared = positive_version_code(declared_version_code_value, field="declared versionCode")
    if policy == DECLARED_CODE_POLICY and declared is not None and actual != declared:
        raise ValueError(f"declared stock versionCode mismatch: expected {declared}, got {actual}")
    if policy == FORWARD_CODE_POLICY and (declared is None or actual == declared):
        raise ValueError("forward-version-code requires a different declared and actual stock versionCode")
    return {
        "version": str(version).lstrip("v"),
        "arch": arch,
        "sourceCodePolicy": policy,
        "declaredVersionCode": declared,
        "actualVersionCode": actual,
    }


def resolve_stock_candidate_identity(
    arches: list[Any],
    version: str,
    arch: str,
    code_policy: str,
    actual_version_code: Any,
) -> dict[str, Any]:
    policy = normalized_code_policy(code_policy)
    declared = declared_version_code(arches, version, arch)
    if policy == FORWARD_CODE_POLICY and not forward_code_allowed(arches, version, arch):
        raise ValueError(f"{arch} {version}: forward-version-code is not enabled")
    expected = {
        positive_version_code(variant.get("stockVersionCode"), field="expected stock versionCode")
        for variant in _arch_variants(arches, arch)
        if variant.get("stockVersionCode") not in (None, "")
    }
    if len(expected) > 1:
        raise ValueError(f"ambiguous checked stock versionCode for {arch} {version}")
    identity = stock_candidate_identity(
        version, arch, policy, actual_version_code,
        declared_version_code_value=declared,
    )
    if expected and identity["actualVersionCode"] not in expected:
        raise ValueError(
            f"checked stock versionCode mismatch: expected {next(iter(expected))}, "
            f"got {identity['actualVersionCode']}"
        )
    return identity


def source_candidate_key(version: str, code_policy: str = DECLARED_CODE_POLICY) -> str:
    """Identify a source attempt, not only its advertised versionName.

    Keep the existing exact key for backward compatibility. The alternate
    policy is intentionally a separate node even when the name is identical.
    """
    policy = normalized_code_policy(code_policy)
    return version_key(version) + ("-forward-code" if policy == FORWARD_CODE_POLICY else "")


def source_candidate_input_id(
    variant: dict[str, Any],
    version: str,
    arch: str,
    compatibility: str,
    code_policy: str = DECLARED_CODE_POLICY,
    actual_version_code: Any = None,
) -> str:
    """Derive one canonical input identity for declared and alternate code paths."""
    policy = normalized_code_policy(code_policy)
    source_candidate_key(version, policy)
    candidates = variant.get("candidateInputIds")
    input_id = str(candidates.get(version, "")) if isinstance(candidates, dict) else ""
    declared_raw = (variant.get("declaredVersionCodes") or {}).get(version)
    declared = positive_version_code(declared_raw, field="declared versionCode") if declared_raw is not None else None
    actual = positive_version_code(actual_version_code, field="actual stock versionCode") if actual_version_code is not None else None
    if policy == FORWARD_CODE_POLICY:
        if (compatibility != "forward-probe" or variant.get("forwardCompatibility") is not True
                or not input_id or declared is None or actual is None or actual == declared):
            raise ValueError(f"{variant.get('key')}: alternate code has no declared ABI contract or forward opt-in")
        return sha_json({"declaredInputId": input_id, "version": version, "arch": arch,
                         "mode": variant["mode"], "sourceCodePolicy": policy,
                         "actualVersionCode": actual})
    if declared is not None and actual is not None and actual != declared:
        raise ValueError(f"{variant.get('key')}: declared stock versionCode mismatch")
    if input_id:
        return input_id
    # Preserve the primary input identity used by current plan/result receipts.
    # This path is declared policy only; alternate codes above cannot use it.
    if version == str(variant.get("version", "")) and variant.get("inputId"):
        return str(variant["inputId"])
    if compatibility != "forward-probe" or variant.get("forwardCompatibility", False) is not True:
        raise SystemExit(f"{variant.get('key')}: version {version!r} is outside the allowed compatibility fan-out")
    base = str(variant.get("inputBase", ""))
    if not base:
        raise SystemExit(f"{variant.get('key')}: forward probe has no inputBase")
    return sha_json({"base": base, "version": version, "arch": arch, "mode": variant["mode"]})


def candidate_input_id(
    variant: dict[str, Any],
    version: str,
    arch: str,
    *,
    code_policy: str = DECLARED_CODE_POLICY,
    actual_version_code: Any = None,
) -> str:
    policy = normalized_code_policy(code_policy)
    candidates = variant.get("candidateInputIds")
    compatibility = (
        "forward-probe" if policy == FORWARD_CODE_POLICY
        else "declared" if isinstance(candidates, dict) and candidates.get(version)
        else "forward-probe"
    )
    return source_candidate_input_id(
        variant, version, arch, compatibility, policy, actual_version_code
    )


def source_cache_key(
    version: str,
    source_policy_hash: str,
    arches: list[Any],
    *,
    code_policy: str = DECLARED_CODE_POLICY,
    stock_identities: dict[str, dict[str, Any]] | None = None,
) -> str:
    policy = normalized_code_policy(code_policy)
    source_arches = [
        {
            "arch": str(branch.get("arch", "")),
            "priority": str(branch.get("sourcePriority", "required")),
        }
        for branch in arches
        if isinstance(branch, dict)
    ]
    if policy == DECLARED_CODE_POLICY:
        return sha_json({
            "schemaVersion": 3,
            "version": version,
            "sourcePolicyHash": source_policy_hash,
            "arches": sorted(source_arches, key=lambda row: (row["arch"], row["priority"])),
        })
    checked: list[dict[str, Any]] = []
    for arch, raw in sorted((stock_identities or {}).items()):
        if not isinstance(raw, dict):
            raise ValueError("invalid checked stock identity")
        identity = stock_candidate_identity(
            raw.get("version", ""), arch, raw.get("sourceCodePolicy", ""),
            raw.get("actualVersionCode"),
            declared_version_code_value=raw.get("declaredVersionCode"),
        )
        if identity["version"] != version or identity["sourceCodePolicy"] != policy:
            raise ValueError("checked stock identity does not match source candidate")
        if arch not in {row["arch"] for row in source_arches}:
            raise ValueError("checked stock identity is outside source arches")
        checked.append({
            "arch": arch,
            "declaredVersionCode": identity["declaredVersionCode"],
            "actualVersionCode": identity["actualVersionCode"],
        })
    if not checked:
        raise ValueError("forward-version-code source cache requires checked stock versionCodes")
    return sha_json({
        "schemaVersion": 4,
        "version": version,
        "sourceCodePolicy": policy,
        "sourcePolicyHash": source_policy_hash,
        "arches": sorted(source_arches, key=lambda row: (row["arch"], row["priority"])),
        "stockVersionCodes": checked,
    })


def candidate_rows(
    graph: dict[str, Any],
    arches: list[Any] | None = None,
    *,
    code_policy: str = DECLARED_CODE_POLICY,
    stock_identities: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    if graph.get("executionPolicy") == "ranked":
        raise ValueError("ranked graphs must use next-wave, not bulk fan-out")
    policy = normalized_code_policy(code_policy)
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
            "versionKey": source_candidate_key(version, policy),
            "codePolicy": policy,
            "compatibility": "forward-probe" if policy == FORWARD_CODE_POLICY else str(row.get("compatibility", "declared")),
            "traversalIndex": traversal_index,
        }
        if arches is not None:
            expanded = []
            source_policies: set[str] = set()
            stock_policies: set[str] = set()
            source_arches: list[dict[str, str]] = []
            checked_identities = stock_identities or {}
            for raw_branch in arches:
                if not isinstance(raw_branch, dict):
                    continue
                arch = str(raw_branch.get("arch", ""))
                source_arches.append({
                    "arch": arch,
                    "priority": str(raw_branch.get("sourcePriority", "required")),
                })
                stock_policy = str(raw_branch.get("stockPolicyHash", ""))
                if stock_policy:
                    stock_policies.add(stock_policy)
                for variant in raw_branch.get("variants", []):
                    if isinstance(variant, dict):
                        source_policy = str(variant.get("sourcePolicyHash", ""))
                        if source_policy:
                            source_policies.add(source_policy)
                        identity = checked_identities.get(arch)
                        actual = identity.get("actualVersionCode") if isinstance(identity, dict) else None
                        expanded.append(variant_for_version(
                            variant, version, candidate["compatibility"], candidate["versionKey"],
                            arch, traversal_index, code_policy=policy,
                            actual_version_code=actual,
                        ))
            if len(source_policies) != 1:
                raise SystemExit(f"version {version!r}: expected one source policy hash, got {len(source_policies)}")
            if len(stock_policies) != 1:
                raise SystemExit(f"version {version!r}: expected one stock policy hash, got {len(stock_policies)}")
            candidate["sourcePolicyHash"] = next(iter(source_policies))
            if policy == FORWARD_CODE_POLICY and not checked_identities:
                candidate["sourceCacheKey"] = ""
            else:
                candidate["sourceCacheKey"] = source_cache_key(
                    version, candidate["sourcePolicyHash"], arches,
                    code_policy=policy, stock_identities=checked_identities,
                )
            candidate["sourceCacheable"] = policy == DECLARED_CODE_POLICY
            if checked_identities:
                candidate["stockVersionCodes"] = checked_identities
            candidate["allReusable"] = (
                policy == DECLARED_CODE_POLICY
                and bool(expanded)
                and all(isinstance(variant.get("reuse"), dict) for variant in expanded)
            )
        result.append(candidate)
    return result


def variant_for_version(
    variant: dict[str, Any],
    version: str,
    compatibility: str,
    key: str,
    arch: str,
    traversal_index: int = 0,
    code_policy: str = DECLARED_CODE_POLICY,
    actual_version_code: Any = None,
) -> dict[str, Any]:
    policy = normalized_code_policy(code_policy)
    if policy == FORWARD_CODE_POLICY and actual_version_code is None:
        if compatibility != "forward-probe" or variant.get("forwardCompatibility") is not True:
            raise ValueError(f"{variant.get('key')}: alternate code has no declared ABI contract or forward opt-in")
        declared_raw = (variant.get("declaredVersionCodes") or {}).get(version)
        if declared_raw is None:
            raise ValueError(f"{variant.get('key')}: alternate code has no declared ABI contract")
        positive_version_code(declared_raw, field="declared versionCode")
        input_id = ""
    else:
        input_id = source_candidate_input_id(
            variant, version, arch, compatibility, policy, actual_version_code
        )

    reuse_index = variant.get("reuseByInputId")
    reuse = reuse_index.get(input_id) if isinstance(reuse_index, dict) else None
    out = dict(variant)
    out["inputId"] = input_id
    out["selectedVersion"] = version
    out["compatibility"] = compatibility
    out["traversalIndex"] = traversal_index
    out["resultKey"] = f"{variant['key']}--{key}"
    out["sourceCodePolicy"] = policy
    declared_raw = (variant.get("declaredVersionCodes") or {}).get(version)
    if declared_raw is not None:
        out["declaredVersionCode"] = positive_version_code(
            declared_raw, field="declared versionCode"
        )
    if actual_version_code is not None:
        out["stockVersionCode"] = positive_version_code(actual_version_code, field="actual stock versionCode")
    # Alternate candidates cannot reuse an input identified only by policy;
    # the actual manifest versionCode is checked during stock acquisition.
    if policy == FORWARD_CODE_POLICY:
        if key != source_candidate_key(version, policy):
            raise ValueError("alternate source candidate key mismatch")
        reuse = None
    out["reuse"] = reuse if isinstance(reuse, dict) else None
    return out


def receipt_stock_identities(
    meta: dict[str, Any],
    version: str,
    arches: list[Any],
    code_policy: str,
) -> dict[str, dict[str, Any]]:
    policy = normalized_code_policy(code_policy)
    raw = meta.get("stockVersionCodes")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise SystemExit("invalid source stock candidate receipt")
    identities: dict[str, dict[str, Any]] = {}
    for arch, value in raw.items():
        if not isinstance(arch, str) or not isinstance(value, dict):
            raise SystemExit("invalid source stock candidate receipt")
        actual = value.get("actualVersionCode")
        try:
            expected = resolve_stock_candidate_identity(
                arches, version, arch, policy, actual
            )
        except ValueError as exc:
            raise SystemExit(f"source stock candidate identity mismatch: {exc}") from exc
        if value != expected:
            raise SystemExit(f"source stock candidate receipt mismatch for {arch}")
        identities[arch] = expected
    if policy == FORWARD_CODE_POLICY:
        available = meta.get("availableBuildArches", [])
        if not isinstance(available, list):
            raise SystemExit("invalid source available architecture receipt")
        missing = sorted(str(arch) for arch in available if str(arch) not in identities)
        if missing:
            raise SystemExit(
                "forward source receipt lacks checked stock versionCode for " + ", ".join(missing)
            )
    return identities


def collect(
    graph: dict[str, Any],
    statuses_root: Path,
    arches: list[Any],
    *,
    prune_reuse: bool = False,
    target: str = "",
    code_policy: str = DECLARED_CODE_POLICY,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    args_target = target
    policy = normalized_code_policy(code_policy)
    statuses_by_key: dict[str, tuple[dict[str, Any], Path]] = {}
    statuses_by_version: dict[str, list[tuple[dict[str, Any], Path]]] = {}
    for path in statuses_root.rglob("source-status.json"):
        row = load(path)
        if not isinstance(row, dict) or not row.get("version"):
            continue
        version = str(row["version"])
        statuses_by_version.setdefault(version, []).append((row, path))
        key = str(row.get("versionKey") or "")
        if key:
            if key in statuses_by_key:
                raise SystemExit(f"duplicate source status for candidate {key}")
            statuses_by_key[key] = (row, path)

    candidates = {
        row["version"]: row
        for row in candidate_rows(graph, arches, code_policy=policy)
    }
    result: list[dict[str, Any]] = []
    reused: list[dict[str, Any]] = []
    for version in graph.get("versionTraversal", []):
        version = str(version)
        base_candidate = candidates[version]
        status_entry = statuses_by_key.get(str(base_candidate["versionKey"]))
        if status_entry is None:
            legacy = statuses_by_version.get(version, []) if policy == DECLARED_CODE_POLICY else []
            if len(legacy) == 1:
                status_entry = legacy[0]
            elif len(legacy) > 1:
                raise SystemExit(f"ambiguous source status for version {version}")
        if status_entry is None:
            continue
        status, status_path = status_entry
        if not isinstance(status, dict):
            raise SystemExit(f"invalid source status for {version}")
        status_policy = normalized_code_policy(status.get("codePolicy"))
        if status_policy != policy:
            raise SystemExit(
                f"source status code policy mismatch for {version}: "
                f"expected {policy}, got {status_policy}"
            )
        if status.get("ready") is not True:
            continue
        source_path = status_path.parent / "source.json"
        source_meta: dict[str, Any] = {}
        if source_path.is_file():
            source_meta = load(source_path)
            if not isinstance(source_meta, dict):
                raise SystemExit(f"invalid source receipt {source_path}")
            if (str(source_meta.get("version", "")).lstrip("v") != version.lstrip("v")
                    or source_meta.get("status") != "ready"):
                raise SystemExit(f"source receipt identity mismatch for {version}")
            if (source_meta.get("sourceCodePolicy") is not None
                    and normalized_code_policy(source_meta.get("sourceCodePolicy")) != policy):
                raise SystemExit(f"source receipt code policy mismatch for {version}")
        identities = receipt_stock_identities(source_meta, version, arches, policy)
        one = {
            "versionTraversal": [version],
            "versions": [{
                "version": version,
                "compatibility": base_candidate["compatibility"],
                "codePolicy": policy,
            }],
        }
        candidate = candidate_rows(
            one, arches, code_policy=policy, stock_identities=identities
        )[0]
        candidate["traversalIndex"] = int(base_candidate.get("traversalIndex", 0))
        for raw_branch in arches:
            if not isinstance(raw_branch, dict) or not isinstance(raw_branch.get("arch"), str):
                raise SystemExit("arches JSON contains an invalid branch")
            branch = dict(raw_branch)
            arch = str(branch["arch"])
            identity = identities.get(arch)
            actual = identity.get("actualVersionCode") if isinstance(identity, dict) else None
            variants = branch.get("variants", [])
            if not isinstance(variants, list):
                raise SystemExit("architecture branch variants must be an array")
            expanded = [
                variant_for_version(
                    v, version, candidate["compatibility"], candidate["versionKey"],
                    arch, int(candidate.get("traversalIndex", 0)),
                    code_policy=policy, actual_version_code=actual,
                )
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
                            "arch": arch,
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
    """Select one remaining candidate per variant, grouping Source by code policy.

    Results must have been loaded through the existing digest-checked result
    loader. This planner neither invokes the pipeline nor publishes artifacts.
    All failures are scoped to this execution; no negative cache is written.
    """
    ranking = graph.get("abiVersionRanking")
    if graph.get("executionPolicy") != "ranked" or not isinstance(ranking, dict):
        raise ValueError("missing per-ABI version ranking")
    graph_versions = {
        str(row["version"]): str(row["compatibility"])
        for row in graph["versions"]
    }
    attempted = attempted or set()
    grouped: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    compatibility: dict[tuple[str, str], str] = {}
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
            ranked_keys = [
                (str(row.get("version", "")), normalized_code_policy(row.get("codePolicy")))
                for row in candidates
            ]
            if len(set(ranked_keys)) != len(ranked_keys):
                raise ValueError(f"duplicate ranked candidate for {arch}")
            rejected_declared_sources: set[str] = set()
            for index, candidate in enumerate(candidates):
                version = str(candidate["version"])
                policy = normalized_code_policy(candidate.get("codePolicy"))
                expected_compatibility = graph_versions.get(version)
                kind = "forward-probe" if policy == FORWARD_CODE_POLICY else str(candidate.get("compatibility", ""))
                if expected_compatibility is None:
                    raise ValueError(f"ranked version outside source graph: {version}")
                if policy == FORWARD_CODE_POLICY:
                    if (str(candidate.get("compatibility", "")) != "forward-probe"
                            or kind != "forward-probe"):
                        raise ValueError(f"forward code candidate is not explicitly forward: {version}")
                    if version not in rejected_declared_sources:
                        # Same-name alternate acquisition is a fallback for a failed
                        # declared source, not a way to bypass patch incompatibility.
                        continue
                elif expected_compatibility != kind:
                    raise ValueError(f"ranked version outside source graph: {version}")
                candidate_key = source_candidate_key(version, policy)
                expanded = variant_for_version(
                    variant, version, kind, candidate_key, arch, index,
                    code_policy=policy,
                )
                result_key = expanded["resultKey"]
                if result_key in results:
                    row, asset = results[result_key]
                    if row.get("schemaVersion") != 1:
                        raise ValueError(f"result identity mismatch: {result_key}")
                    base_identity = {
                        "key": result_key, "variantKey": variant["key"],
                        "target": target, "arch": arch, "mode": variant["mode"],
                        "version": version,
                    }
                    if any(row.get(k) != v for k, v in base_identity.items()):
                        raise ValueError(f"result identity mismatch: {result_key}")
                    actual = row.get("stockVersionCode")
                    if policy == FORWARD_CODE_POLICY:
                        if row.get("sourceCodePolicy") not in (None, policy):
                            raise ValueError(f"result identity mismatch: {result_key}")
                        if actual is not None:
                            try:
                                expanded = variant_for_version(
                                    variant, version, kind, candidate_key, arch, index,
                                    code_policy=policy, actual_version_code=actual,
                                )
                            except ValueError as exc:
                                raise ValueError(f"result identity mismatch: {result_key}") from exc
                            if (row.get("inputId") != expanded["inputId"]
                                    or row.get("stockVersionCode") != expanded["stockVersionCode"]
                                    or row.get("sourceCodePolicy") != policy):
                                raise ValueError(f"result identity mismatch: {result_key}")
                        else:
                            if not (row.get("status") in {"failed", "skipped"} and candidate_rejected(row)):
                                raise ValueError(
                                    f"forward result lacks checked stock versionCode: {result_key}"
                                )
                    else:
                        if row.get("sourceCodePolicy") not in (None, policy):
                            raise ValueError(f"result identity mismatch: {result_key}")
                        if actual is not None:
                            try:
                                expanded = variant_for_version(
                                    variant, version, kind, candidate_key, arch, index,
                                    code_policy=policy, actual_version_code=actual,
                                )
                            except ValueError as exc:
                                raise ValueError(f"result identity mismatch: {result_key}") from exc
                        if (row.get("inputId") != expanded["inputId"]
                                or (actual is not None and row.get("stockVersionCode") != expanded.get("stockVersionCode"))):
                            raise ValueError(f"result identity mismatch: {result_key}")
                    status = row.get("status")
                    if status == "ready" and asset is not None and row.get("failed") is not True and row.get("skipped") is not True and row.get("reused") is not True:
                        disposition.update(status="ready", version=version, codePolicy=policy)
                        break
                    if (policy == DECLARED_CODE_POLICY and status == "reused"
                            and row.get("reused") is True and exact_reuse(expanded)):
                        reuse = expanded["reuse"]
                        if row.get("sourceAssetId") != reuse["assetId"] or row.get("assetName") != reuse["assetName"] or str(row.get("sha256", "")).upper() != str(reuse["sha256"]).upper():
                            raise ValueError(f"reused asset identity mismatch: {result_key}")
                        disposition.update(status="ready", version=version, codePolicy=policy)
                        break
                    if status in {"failed", "skipped"} and candidate_rejected(row):
                        if policy == DECLARED_CODE_POLICY and row.get("failureClass") == "source":
                            rejected_declared_sources.add(version)
                        continue
                    disposition.update(status="blocked", version=version, codePolicy=policy, reason="non-candidate-specific or invalid result")
                    break
                if result_key in attempted:
                    disposition.update(status="blocked", version=version, codePolicy=policy, reason="attempt produced no result")
                    break
                if policy == DECLARED_CODE_POLICY and exact_reuse(expanded):
                    reused.append({"target": target, "version": version, "arch": arch, "variant": expanded})
                    disposition.update(status="reuse", version=version, codePolicy=policy)
                    break
                group_key = (version, policy)
                if group_key in compatibility and compatibility[group_key] != kind:
                    raise ValueError(f"inconsistent compatibility for {version} ({policy})")
                compatibility[group_key] = kind
                # Invalid ledger metadata must not be recovered by downstream
                # calls to variant_for_version on the selected branch.
                expanded["reuse"] = None
                expanded["reuseByInputId"] = {k: v for k, v in (expanded.get("reuseByInputId") or {}).items() if k != expanded["inputId"]}
                branches = grouped.setdefault(group_key, {})
                # A failed acquisition for this version cannot veto another
                # ABI's candidate. Required/optional publication flags remain
                # unchanged; source acquisition is best effort for this wave.
                priority = branch.get("sourcePriority", "required")
                selected = branches.setdefault(arch, {**branch, "sourcePriority": "desired" if priority == "required" else priority, "variants": []})
                selected["variants"].append(expanded)
                disposition.update(status="pending", version=version, codePolicy=policy)
                break
            else:
                disposition.update(status="exhausted")
            dispositions.append(disposition)
    source = []
    for (version, policy), branches in grouped.items():
        selected_arches = list(branches.values())
        one = {
            "versionTraversal": [version],
            "versions": [{
                "version": version,
                "compatibility": compatibility[(version, policy)],
                "codePolicy": policy,
            }],
        }
        candidate = candidate_rows(one, selected_arches, code_policy=policy)[0]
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
    cp.add_argument("--code-policy", default="")
    xp = sub.add_parser("collect")
    xp.add_argument("--graph", type=Path, required=True)
    xp.add_argument("--statuses-root", type=Path, required=True)
    xp.add_argument("--arches-json", required=True)
    xp.add_argument("--prune-reuse", action="store_true")
    xp.add_argument("--reuse-output", type=Path)
    xp.add_argument("--target", default="")
    xp.add_argument("--code-policy", default="")
    wp = sub.add_parser("next-wave")
    wp.add_argument("--graph", type=Path, required=True)
    wp.add_argument("--arches-json", required=True)
    wp.add_argument("--results-root", type=Path, required=True)
    wp.add_argument("--attempted-json", default="[]")
    wp.add_argument("--target", required=True)
    np = sub.add_parser("code-policy")
    np.add_argument("--value", default=DECLARED_CODE_POLICY)
    dc = sub.add_parser("declared-code")
    dc.add_argument("--arches-json", required=True)
    dc.add_argument("--version", required=True)
    dc.add_argument("--arch", required=True)
    si = sub.add_parser("stock-identity")
    si.add_argument("--arches-json", required=True)
    si.add_argument("--version", required=True)
    si.add_argument("--arch", required=True)
    si.add_argument("--code-policy", required=True)
    si.add_argument("--actual-version-code", required=True, type=int)
    sk = sub.add_parser("source-cache-key")
    sk.add_argument("--arches-json", required=True)
    sk.add_argument("--version", required=True)
    sk.add_argument("--source-policy-hash", required=True)
    sk.add_argument("--source-json", type=Path, required=True)
    sk.add_argument("--code-policy", required=True)
    args = ap.parse_args()

    if args.command == "code-policy":
        try:
            print(normalized_code_policy(args.value))
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        return
    if args.command == "declared-code":
        arches = json.loads(args.arches_json)
        if not isinstance(arches, list):
            raise SystemExit("arches JSON must be an array")
        code = declared_version_code(arches, args.version, args.arch)
        print("" if code is None else code)
        return
    if args.command == "stock-identity":
        arches = json.loads(args.arches_json)
        if not isinstance(arches, list):
            raise SystemExit("arches JSON must be an array")
        try:
            identity = resolve_stock_candidate_identity(
                arches, args.version, args.arch,
                args.code_policy, args.actual_version_code,
            )
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        print(json.dumps(identity, sort_keys=True, separators=(",", ":")))
        return
    if args.command == "source-cache-key":
        arches = json.loads(args.arches_json)
        if not isinstance(arches, list):
            raise SystemExit("arches JSON must be an array")
        meta = load(args.source_json)
        if not isinstance(meta, dict):
            raise SystemExit("source receipt must be an object")
        try:
            identities = receipt_stock_identities(
                meta, args.version, arches, args.code_policy
            )
            print(source_cache_key(
                args.version, args.source_policy_hash, arches,
                code_policy=args.code_policy, stock_identities=identities,
            ))
        except (ValueError, SystemExit) as exc:
            raise SystemExit(str(exc)) from exc
        return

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
        policy = args.code_policy or str(graph.get("candidateCodePolicy") or DECLARED_CODE_POLICY)
        rows = candidate_rows(graph, arches, code_policy=policy)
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
                    "codePolicy": row["codePolicy"],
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
    policy = args.code_policy or str(graph.get("candidateCodePolicy") or DECLARED_CODE_POLICY)
    included, reused = collect(
        graph, args.statuses_root, arches,
        prune_reuse=args.prune_reuse, target=args.target, code_policy=policy,
    )
    if args.reuse_output is not None:
        args.reuse_output.parent.mkdir(parents=True, exist_ok=True)
        args.reuse_output.write_text(json.dumps({"schemaVersion": 1, "reused": reused}, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"include": included}, separators=(",", ":")))


if __name__ == "__main__":
    main()
