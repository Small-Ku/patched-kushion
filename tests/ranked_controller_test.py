import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ranked_controller import (GitHub, PARENT_WORKFLOW, CHILD_WORKFLOW, candidate_branches,
    exact_graph, execute, source_rejection, validate_run, validate_parent, missing_variant_outcome, collect_child, write)
from source_graph import rank_abi_versions
from version_fanout import variant_for_version, version_key, candidate_rejected
from publish_release import load_results

REPO = "example/patched-kushion"
SHA = "a" * 40
PARENT = 100
ARCHES = ["universal", "arm64-v8a", "arm-v7a", "x86"]
VERSIONS = ["5.0", "4.0", "3.0", "2.0", "1.0"]

def fixture():
    branches = []
    for arch in ARCHES:
        variant = dict(key=f"fixture--{arch}--apk", mode="apk", inputBase="fixture", forwardCompatibility=True,
            candidateInputIds={"1.0": f"declared-{arch}"}, reuseByInputId={}, sourcePolicyHash="source", optional=False)
        branches.append(dict(key=f"fixture--{arch}", arch=arch, optional=False, sourcePriority="required", stockPolicyHash="stock", variants=[variant]))
    target = dict(key="fixture", target="Fixture", versions=["1.0"], forwardCompatibility=True, arches=branches)
    provider = dict(source="apkpure", configured=True, status="ready", versions=VERSIONS,
        abiCoverageCompleteVersions=VERSIONS, abiCoverage={"4.0":["arm64-v8a","arm-v7a"], "3.0":["arm64-v8a","arm-v7a","x86"], "2.0":["arm64-v8a","x86"], "1.0": ARCHES[1:]})
    graph = dict(kind="source-acquisition-dag", executionPolicy="ranked", declaredVersions=["1.0"],
        forwardProbeVersions=VERSIONS[:-1], versionTraversal=VERSIONS,
        versions=[dict(version=v, compatibility="declared" if v == "1.0" else "forward-probe", branchSources=["apkpure"]) for v in VERSIONS],
        abiVersionRanking=rank_abi_versions(VERSIONS[:-1], ["1.0"], [provider], branches))
    return target, graph

def run_row(run_id):
    child = run_id != PARENT
    return dict(id=run_id, head_sha=SHA, head_branch="main", run_attempt=1,
        path=CHILD_WORKFLOW if child else PARENT_WORKFLOW, head_repository={"full_name":REPO},
        event="workflow_dispatch" if child else "schedule", actor={"login":"github-actions[bot]"},
        status="completed" if child else "in_progress", conclusion="success" if child else None)

class FixtureGitHub:
    repo = REPO
    def __init__(self, target, graph):
        self.target, self.graph = target, graph
        self.dispatched = []
        self.results = {}
    def run(self, run_id):
        return run_row(run_id)
    def dispatch(self, inputs):
        self.dispatched.append(inputs)
        run_id = PARENT + len(self.dispatched)
        version = inputs["version"]
        branches = candidate_branches(self.graph, self.target, version, json.loads(inputs["variant_keys"]))
        artifacts = {}
        for b in branches:
            arch = b["arch"]
            for variant in b["variants"]:
                v = variant_for_version(variant, version, "declared" if version == "1.0" else "forward-probe", version_key(version), arch)
                row = dict(schemaVersion=1, key=v["resultKey"], variantKey=v["key"], inputId=v["inputId"],
                    target=self.target["target"], arch=arch, version=version, mode=v["mode"], status="ready")
                if arch == "arm64-v8a" and version != "1.0":
                    row.update(status="failed", failed=True, category="patch-incompatible", failureClass="compatibility")
                elif arch == "arm-v7a":
                    row.update(status="failed", failed=True, category="network-failed", failureClass="infrastructure")
                else:
                    row.update(assetName="fixture.apk", sha256=hashlib.sha256(b"test payload").hexdigest())
                artifacts["variant-" + v["resultKey"]] = row
        self.results[run_id] = artifacts
        return run_id
    def artifacts(self, run_id):
        return {name:{"expired":False} for name in self.results[run_id]}
    def download(self, run_id, name, destination):
        row = self.results[run_id][name]
        write(destination / "result.json", row)
        if row["status"] == "ready":
            (destination / row["assetName"]).write_bytes(b"test payload")

class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.target, self.graph = fixture()

    def test_dispatch_rounds_and_results(self):
        api = FixtureGitHub(self.target, self.graph)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            execute(api, self.target, self.graph, parent_id=PARENT, parent_attempt=1, sha=SHA,
                plan_digest="A"*64, graph_digest="B"*64, force=False, root=root, poll_seconds=0)
            selected = [(r["version"], json.loads(r["variant_keys"])) for r in api.dispatched]
            self.assertEqual(selected, [("5.0",["fixture--universal--apk"]), ("4.0",["fixture--arm64-v8a--apk","fixture--arm-v7a--apk"]),
                ("3.0",["fixture--x86--apk"]), ("3.0",["fixture--arm64-v8a--apk"]), ("2.0",["fixture--arm64-v8a--apk"]), ("1.0",["fixture--arm64-v8a--apk"])])
            self.assertEqual(len(load_results(root/"variants")), 7)
            self.assertEqual(len(list((root/"metadata").rglob("result.json"))), 7)
            dispositions = json.loads((root/"dispositions.json").read_text())
            self.assertEqual({r["arch"]:r["status"] for r in dispositions}, {"universal":"ready","arm64-v8a":"ready","arm-v7a":"blocked","x86":"ready"})

    def test_failed_child_preserves_verified_sibling(self):
        api = FixtureGitHub(self.target, self.graph)
        original = api.run
        api.run = lambda run_id: {**original(run_id), "conclusion": "failure"} if run_id == 102 else original(run_id)
        with tempfile.TemporaryDirectory() as td:
            execute(api, self.target, self.graph, parent_id=PARENT, parent_attempt=1, sha=SHA,
                plan_digest="A"*64, graph_digest="B"*64, force=False, root=Path(td), poll_seconds=0)
            self.assertEqual(len(load_results(Path(td)/"variants")), 7)

    def test_parent_and_child_identity(self):
        for run_id in (PARENT,101):
            row=run_row(run_id)
            args=dict(run_id=run_id,sha=SHA,repository=REPO,workflow=row["path"],attempt=1)
            validate_run(row,**args)
            for field,value in [("head_sha","b"*40),("run_attempt",2),("head_branch","other"),("path","other.yml")]:
                with self.assertRaisesRegex(ValueError,"identity"):
                    validate_run({**row,field:value},**args)
        with self.assertRaises(ValueError):
            validate_run({**run_row(101),"actor":{"login":"other"}},run_id=101,sha=SHA,repository=REPO,workflow=CHILD_WORKFLOW,attempt=1)

    def test_parent_status_rechecked_without_relaxing_identity(self):
        api = FixtureGitHub(self.target, self.graph)
        args = dict(run_id=PARENT, sha=SHA, repository=REPO, attempt=1)
        with patch.object(api, "run", side_effect=[{**run_row(PARENT), "status":"queued"}, run_row(PARENT)]) as call, patch("ranked_controller.time.sleep") as sleep:
            validate_parent(api, **args)
            self.assertEqual(call.call_count, 2)
            sleep.assert_called_once_with(2)
        for invalid in ({"status":"completed"}, {"head_sha":"b"*40}, {"event":"push"}):
            with patch.object(api, "run", return_value={**run_row(PARENT), **invalid}) as call, patch("ranked_controller.time.sleep") as sleep:
                with self.assertRaises(ValueError):
                    validate_parent(api, **args)
                self.assertEqual(call.call_count, 1)
                sleep.assert_not_called()
        with patch.object(api, "run", return_value={**run_row(PARENT), "status":"queued"}) as call, patch("ranked_controller.time.sleep") as sleep:
            with self.assertRaisesRegex(ValueError, "status='queued'"):
                validate_parent(api, **args)
            self.assertEqual(call.call_count, 4)
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [2,4,8])

    def test_missing_variant_preserves_source_outcome(self):
        status = dict(ready=False, acquisitionOutcome="failed", diagnostics={"failureClass":"source", "providerAttempts":[
            {"arch":"arm64-v8a","provider":"apkpure","category":"payload-failed","status":"unavailable"},
            {"arch":"arm64-v8a","provider":"aptoide","category":"version-mismatch","status":"rejected"}],
            "events":[{"arch":"","category":"metadata-request-failed"}]})
        def outcome(run=run_row(101)):
            return missing_variant_outcome(self.graph,"5.0","arm64-v8a",run,status)
        result=outcome()
        self.assertEqual((result["category"],result["failureClass"]),("source-unavailable","source"))
        self.assertTrue(candidate_rejected({**result,"status":"failed","failed":True}))
        self.assertEqual(outcome({**run_row(101),"conclusion":"failure"})["category"],"candidate-no-result")
        status["ready"]=True
        self.assertEqual(outcome()["category"],"candidate-no-result")
        status["diagnostics"]["events"].append({"arch":"arm64-v8a","category":"signer-mismatch"})
        self.assertEqual(outcome()["failureClass"],"security")
        self.assertFalse(candidate_rejected({**outcome(),"status":"failed","failed":True}))

    def test_partial_source_advances_only_missing_abi(self):
        api = FixtureGitHub(self.target, self.graph)
        original_dispatch, original_download = api.dispatch, api.download
        def dispatch(inputs):
            run_id = original_dispatch(inputs)
            if inputs["version"] == "4.0":
                for row in api.results[run_id].values():
                    if row["arch"] == "arm-v7a":
                        row.pop("failed", None)
                        row.update(status="skipped", skipped=True, failureClass="input", category="patch-unavailable",
                                   reason="No configured stock source could acquire arm-v7a for com.example.fixture 4.0")
                api.results[run_id]["summary-source-fixture--"+version_key("4.0")] = None
            elif inputs["version"] == "3.0":
                for row in api.results[run_id].values():
                    if row["arch"] == "arm-v7a":
                        row.pop("failed", None)
                        row.pop("category", None)
                        row.pop("failureClass", None)
                        row.update(status="ready", assetName="fixture.apk",sha256=hashlib.sha256(b"test payload").hexdigest())
            return run_id
        def download(run_id,name,destination):
            if name.startswith("summary-source-"):
                write(destination/"source-status.json",dict(schemaVersion=1,target="Fixture",version="4.0",versionKey=version_key("4.0"),ready=True,acquisitionOutcome="success",diagnostics={"providerAttempts":[{"arch":"arm-v7a","provider":"apkpure","category":"payload-failed","status":"unavailable"}],"events":[]}))
                write(destination/"source.json",dict(schemaVersion=2,target="Fixture",version="4.0",status="ready",coverage={"available":["arm64-v8a"],"missingDesired":["arm-v7a"]}))
            else:
                original_download(run_id,name,destination)
        api.dispatch,api.download=dispatch,download
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            execute(api,self.target,self.graph,parent_id=PARENT,parent_attempt=1,sha=SHA,plan_digest="A"*64,graph_digest="B"*64,force=False,root=root,poll_seconds=0)
            rows=load_results(root/"variants")
            self.assertTrue(any(r["arch"]=="arm-v7a" and r["version"]=="4.0" and r["category"]=="source-unavailable" for r,_ in rows.values()))
            self.assertTrue(any(r["arch"]=="arm-v7a" and r["version"]=="3.0" and r["status"]=="ready" for r,_ in rows.values()))
            self.assertEqual(sum("fixture--arm-v7a--apk" in json.loads(d["variant_keys"]) for d in api.dispatched),2)

    def test_source_failure_safety_and_coverage(self):
        status=dict(ready=True,acquisitionOutcome="success",diagnostics={"events":[{"arch":"arm64-v8a","category":"payload-failed"}]})
        coverage={"available":["universal"],"missingDesired":["arm64-v8a"]}
        def outcome(arch="arm64-v8a"):
            return missing_variant_outcome(self.graph,"5.0",arch,run_row(101),status,coverage)
        self.assertEqual(outcome()["category"],"source-unavailable")
        self.assertEqual(outcome("universal")["category"],"candidate-no-result")
        for category in ("split-selection-failed","resource-exhausted","source-tooling-failed","unexpected-identity-error","stock-security-rejected"):
            status["diagnostics"]["events"].append({"arch":"arm64-v8a","category":category})
            self.assertFalse(candidate_rejected({**outcome(),"status":"failed","failed":True}),category)
            status["diagnostics"]["events"].pop()
        coverage["available"].append("arm64-v8a")
        self.assertEqual(outcome()["category"],"candidate-no-result")

    def test_candidate_and_graph_identity(self):
        b = candidate_branches(self.graph,self.target,"4.0",["fixture--arm64-v8a--apk"])
        self.assertEqual(b[0]["sourcePriority"],"desired")
        self.assertFalse(b[0]["optional"])
        for version,keys in [("4.0",["other"]),("9.0",["fixture--arm64-v8a--apk"]),("4.0;bad",["fixture--arm64-v8a--apk"]),("4.0",["fixture--arm64-v8a--apk"]*2)]:
            with self.assertRaises(ValueError):
                candidate_branches(self.graph,self.target,version,keys)
        projected=exact_graph(self.graph,"4.0")
        self.assertEqual(projected["versionTraversal"],["4.0"])
        self.assertNotIn("executionPolicy",projected)
        self.assertEqual(projected["versions"][0]["compatibility"],"forward-probe")

    def test_source_rejection_requires_all_providers(self):
        status={"diagnostics":{"providerAttempts":[{"provider":"apkpure","arch":"x86","status":"rejected","category":"wrong-abi"}],"events":[]}}
        self.assertTrue(source_rejection(self.graph,"5.0","x86",status))
        self.assertFalse(source_rejection(self.graph,"5.0","arm64-v8a",status))
        self.graph["versions"][0]["branchSources"].append("googleplay")
        self.assertFalse(source_rejection(self.graph,"5.0","x86",status))
        self.graph["versions"][0]["branchSources"].pop()
        status["diagnostics"]["events"].append({"arch":"","category":"metadata-request-failed"})
        self.assertFalse(source_rejection(self.graph,"5.0","x86",status))

    def test_dispatch_exact_response(self):
        api=GitHub(REPO)
        with patch.object(api,"api",return_value={"workflow_run_id":123}) as call:
            self.assertEqual(api.dispatch({"parent_run_id":"100"}),123)
            self.assertEqual(call.call_args.args[1],{"ref":"main","inputs":{"parent_run_id":"100"}})
        with patch.object(api,"api",return_value=None):
            with self.assertRaisesRegex(ValueError,"run ID"):
                api.dispatch({})

if __name__ == "__main__":
    unittest.main()
