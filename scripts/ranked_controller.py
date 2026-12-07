#!/usr/bin/env python3
"""Dispatch exact candidate runs and consume only verified results from them."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from publish_release import load_results, sha256
from version_fanout import next_ranked_wave, variant_for_version, version_key

PARENT_WORKFLOW = ".github/workflows/pipeline.yml"
CHILD_WORKFLOW = ".github/workflows/candidate.yml"
API_VERSION = "2026-03-10"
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
    require(graph.get("declaredVersions") == target["versions"], "graph/plan version mismatch")
    require(set(graph.get("abiVersionRanking", {})) == {a["arch"] for a in target["arches"]}, "graph/plan ABI mismatch")
    require(target.get("forwardCompatibility") is True or not graph.get("forwardProbeVersions"), "forward candidates not permitted")


def candidate_branches(graph: dict, target: dict, version: str, keys: list[str]) -> list[dict]:
    require(bool(SAFE_VERSION.fullmatch(version)), "invalid candidate version")
    require(isinstance(keys, list) and bool(keys) and all(isinstance(k, str) and SAFE_KEY.fullmatch(k) for k in keys) and len(keys) == len(set(keys)), "invalid candidate keys")
    selected = set(keys)
    branches = []
    for branch in target["arches"]:
        arch = branch["arch"]
        variants = [v for v in branch["variants"] if v["key"] in selected]
        if not variants:
            continue
        matches = [r for r in graph["abiVersionRanking"][arch] if r["version"] == version]
        require(len(matches) == 1, "version outside ABI ranking")
        # Keep final publication optionality; do not make acquisition of other
        # ABI branches depend on this branch being available at this version.
        filtered = []
        for variant in variants:
            expanded = variant_for_version(variant, version, matches[0]["compatibility"], version_key(version), arch)
            selected.remove(variant["key"])
            filtered.append({**variant, "reuseByInputId": {k: v for k, v in variant.get("reuseByInputId", {}).items() if k != expanded["inputId"]}})
        branches.append({**branch, "sourcePriority": "desired" if branch.get("sourcePriority") == "required" else branch.get("sourcePriority", "desired"), "variants": filtered})
    require(not selected, "candidate keys outside parent plan")
    return branches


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


class GitHub:
    def __init__(self, repo: str):
        self.repo = repo

    def api(self, suffix: str, data: dict | None = None) -> Any:
        command = ["gh", "api", "-H", f"X-GitHub-Api-Version: {API_VERSION}", f"repos/{self.repo}/{suffix}"]
        if data is not None:
            command += ["--method", "POST", "--input", "-"]
        proc = subprocess.run(command, input=compact(data) if data is not None else None, text=True, capture_output=True, timeout=90, check=False)
        if proc.returncode:
            raise RuntimeError(f"GitHub API failed for {suffix}")
        return json.loads(proc.stdout) if proc.stdout.strip() else None

    def run(self, run_id: int) -> dict:
        return self.api(f"actions/runs/{run_id}")

    def dispatch(self, inputs: dict) -> int:
        response = self.api("actions/workflows/candidate.yml/dispatches", {"ref": "main", "inputs": inputs})
        run_id = response.get("workflow_run_id") if isinstance(response, dict) else None
        require(type(run_id) is int and run_id > 0, "dispatch did not return a run ID; refusing to guess or retry")
        return run_id

    def artifacts(self, run_id: int) -> dict[str, dict]:
        result = {}
        page = 1
        while True:
            response = self.api(f"actions/runs/{run_id}/artifacts?per_page=100&page={page}")
            rows = response["artifacts"]
            for row in rows:
                name = row["name"]
                require(name not in result, "duplicate child artifact name")
                result[name] = row
            if len(rows) < 100:
                return result
            page += 1

    def download(self, run_id: int, name: str, destination: Path) -> None:
        require(bool(SAFE_KEY.fullmatch(name)), "invalid artifact name")
        destination.mkdir(parents=True, exist_ok=False)
        subprocess.run(["gh", "run", "download", str(run_id), "--repo", self.repo, "--name", name, "--dir", str(destination)], check=True, timeout=900)


def validate_run(row: dict, *, run_id: int, sha: str, repository: str, workflow: str, attempt: int) -> None:
    require(row.get("id") == run_id and row.get("head_sha") == sha and row.get("head_branch") == "main" and row.get("run_attempt") == attempt and str(row.get("path", "")).split("@", 1)[0] == workflow and (row.get("head_repository") or {}).get("full_name") == repository, "workflow run identity mismatch")
    if workflow == CHILD_WORKFLOW:
        require(row.get("event") == "workflow_dispatch" and (row.get("actor") or {}).get("login") == "github-actions[bot]", "unexpected candidate workflow actor/event")
    else:
        require(row.get("event") in {"schedule", "workflow_dispatch"}, "unexpected parent workflow event")
        if row.get("status") != "in_progress":
            raise ParentNotActive(row.get("status"))


class ParentNotActive(ValueError):
    def __init__(self, status: Any):
        self.status = status
        super().__init__(f"parent Update is not active (status={status!r})")


def validate_parent(api: GitHub, *, run_id: int, sha: str, repository: str, attempt: int) -> None:
    # The REST run status can lag the running controller job. Do not grant
    # authority to a queued or completed run: require a fresh in_progress
    # observation, keeping the exact run identity and event checks on each read.
    delays = (2, 4, 8, None)
    for delay in delays:
        try:
            validate_run(api.run(run_id), run_id=run_id, sha=sha, repository=repository,
                         workflow=PARENT_WORKFLOW, attempt=attempt)
            return
        except ParentNotActive as exc:
            if delay is None or exc.status not in ("queued", "requested", "waiting", "pending"):
                raise
            print(f"Parent run {run_id}: {exc.status}; rechecking in {delay}s", flush=True)
            time.sleep(delay)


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


def collect_child(api: GitHub, run_id: int, run: dict, candidate: dict, target: dict, graph: dict, results: Path, sources: Path) -> None:
    expected = expected_variants(candidate, target["target"])
    source_name = f"summary-source-{target['key']}--{candidate['versionKey']}"
    artifacts = api.artifacts(run_id)
    source_status = {}
    coverage = {}
    if source_name in artifacts and not artifacts[source_name].get("expired"):
        folder = sources / str(run_id)
        api.download(run_id, source_name, folder)
        if (folder / "source-status.json").is_file():
            source_status = read(folder / "source-status.json")
            require(source_status.get("schemaVersion") == 1 and source_status.get("target") == target["target"] and source_status.get("version") == candidate["version"] and source_status.get("versionKey") == candidate["versionKey"], "source result identity mismatch")
        if (folder / "source.json").is_file():
            source = read(folder / "source.json")
            require(source.get("schemaVersion") == 2 and source.get("target") == target["target"] and source.get("version") == candidate["version"], "source coverage identity mismatch")
            if source.get("status") == "ready":
                coverage = source.get("coverage") or {}

    for key, identity in expected.items():
        name = f"variant-{key}"
        destination = results / key
        if run.get("conclusion") in {"success", "failure"} and name in artifacts and not artifacts[name].get("expired"):
            api.download(run_id, name, destination)
            rows = load_results(destination)
            require(set(rows) == {key}, "unexpected child variant result")
            row, asset = rows[key]
            require(all(row.get(k) == v for k, v in identity.items()), "child variant identity mismatch")
            require(row.get("reused") is not True, "unexpected child reuse")
            state = row.get("status")
            require((state == "ready" and asset is not None and row.get("failed") is not True and row.get("skipped") is not True)
                    or (state == "failed" and row.get("failed") is True and row.get("skipped") is not True)
                    or (state == "skipped" and row.get("skipped") is True and row.get("failed") is not True), "invalid child result state")
            if run.get("conclusion") == "success" and state in {"failed", "skipped"} and row.get("failureClass") == "input":
                outcome = source_outcome(graph, candidate["version"], identity["arch"], source_status, coverage)
                # Only the explicit missing-source marker or a proven ABI
                # rejection can reinterpret a generic input failure. A Stock
                # or Patch failure on an available source is not an outage.
                source_skip = (row.get("category") in {"patch-unavailable", "patch-required-unavailable"}
                               and str(row.get("reason", "")).startswith("No configured stock source could acquire "))
                if outcome and (source_skip or outcome["category"] == "wrong-abi" or outcome["failureClass"] == "security"):
                    row.update(outcome)
                    write(destination / "result.json", row)
            continue
        outcome = missing_variant_outcome(graph, candidate["version"], identity["arch"], run, source_status, coverage)
        write(destination / "result.json", {**identity, "schemaVersion": 1, "status": "failed", "failed": True, **outcome, "compatibility": candidate["compatibility"], "traversalIndex": candidate["traversalIndex"]})


def execute(api: GitHub, target: dict, graph: dict, *, parent_id: int, parent_attempt: int, sha: str, plan_digest: str, graph_digest: str, force: bool, root: Path, poll_seconds: int = 15) -> None:
    validate_graph(graph, target)
    results = root / "variants"
    sources = root / "sources"
    attempted: set[str] = set()
    dispatched: set[int] = set()
    while True:
        wave = next_ranked_wave(graph, target["arches"], load_results(results), target=target["target"], attempted=attempted)
        write(root / "dispositions.json", wave["dispositions"])
        if wave["reused"]:
            manifest = root / "reuse.json"
            write(manifest, {"reused": wave["reused"]})
            subprocess.run([sys.executable, "scripts/write-reuse-results.py", "--manifest", str(manifest), "--output-dir", str(results)], check=True)
        if not wave["source"]:
            if wave["reused"]:
                continue
            break
        validate_parent(api, run_id=parent_id, sha=sha, repository=api.repo, attempt=parent_attempt)
        pending = {}
        for candidate in wave["source"]:
            keys = [v["key"] for b in candidate["arches"] for v in b["variants"]]
            run_id = api.dispatch({"parent_run_id": str(parent_id), "parent_attempt": str(parent_attempt), "target_key": target["key"], "version": candidate["version"], "variant_keys": compact(keys), "plan_digest": plan_digest, "graph_digest": graph_digest, "force_build": force})
            require(run_id != parent_id and run_id not in dispatched, "duplicate dispatch run ID")
            dispatched.add(run_id)
            print(f"Dispatched {target['key']} / {candidate['version']}: run {run_id}", flush=True)
            pending[run_id] = candidate
            attempted.update(expected_variants(candidate, target["target"]))
        # No fixed candidate-count cap. A runner timeout remains the outer
        # resource boundary; a cancelled parent has no publication authority.
        while pending:
            for run_id, candidate in list(pending.items()):
                run = api.run(run_id)
                validate_run(run, run_id=run_id, sha=sha, repository=api.repo, workflow=CHILD_WORKFLOW, attempt=1)
                if run.get("status") != "completed":
                    continue
                collect_child(api, run_id, run, candidate, target, graph, results, sources)
                del pending[run_id]
            if pending:
                time.sleep(poll_seconds)
    metadata = root / "metadata"
    for path in results.glob("*/result.json"):
        dest = metadata / path.parent.name / path.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["execute", "prepare", "project"])
    p.add_argument("--graph", type=Path, required=True)
    p.add_argument("--plan", type=Path)
    p.add_argument("--target-key", default="")
    p.add_argument("--version", default="")
    p.add_argument("--variant-keys", default="[]")
    p.add_argument("--plan-digest", default="")
    p.add_argument("--graph-digest", default="")
    p.add_argument("--parent-run-id", type=int)
    p.add_argument("--parent-attempt", type=int)
    p.add_argument("--force-build", choices=["true", "false"], default="false")
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    graph = read(a.graph)
    if a.command == "project":
        require(sha256(a.graph) == a.graph_digest.upper(), "ranked graph digest mismatch")
        write(a.output, exact_graph(graph, a.version))
        return
    repo = os.environ["GITHUB_REPOSITORY"]
    sha = os.environ["GITHUB_SHA"]
    require(bool(re.fullmatch(r"[0-9a-f]{40}", sha)), "invalid workflow commit")
    require(os.environ["GITHUB_REF"] == "refs/heads/main", "candidate execution requires main")
    api = GitHub(repo)
    plan = read(a.plan)
    target = target_plan(plan, a.target_key, repo)
    validate_graph(graph, target)
    require(a.parent_run_id and a.parent_attempt and a.parent_run_id > 0 and a.parent_attempt > 0, "invalid parent run")
    validate_parent(api, run_id=a.parent_run_id, sha=sha, repository=repo, attempt=a.parent_attempt)
    if a.command == "prepare":
        require(sha256(a.plan) == a.plan_digest.upper() and sha256(a.graph) == a.graph_digest.upper(), "parent handoff digest mismatch")
        branches = candidate_branches(graph, target, a.version, json.loads(a.variant_keys))
        values = {"target": target["target"], "arches": compact(branches), "release_tag": str(plan["releaseTag"])}
        with a.output.open("a", encoding="utf-8") as out:
            for key, value in values.items():
                require("\n" not in value and "\r" not in value, "invalid output value")
                out.write(f"{key}={value}\n")
        return
    execute(api, target, graph, parent_id=a.parent_run_id, parent_attempt=a.parent_attempt, sha=sha, plan_digest=sha256(a.plan), graph_digest=sha256(a.graph), force=a.force_build == "true", root=a.output)


if __name__ == "__main__":
    main()
