import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ranked_controller import (candidate_branches, exact_graph, source_rejection, missing_variant_outcome, write)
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

class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.target, self.graph = fixture()

    def test_source_failure_safety_and_coverage(self):
        status=dict(ready=True,acquisitionOutcome="success",diagnostics={"events":[{"arch":"arm64-v8a","category":"payload-failed"}]})
        coverage={"available":["universal"],"missingDesired":["arm64-v8a"]}
        def outcome(arch="arm64-v8a"):
            return missing_variant_outcome(self.graph,"5.0",arch,{"conclusion":"success"},status,coverage)
        self.assertEqual(outcome()["category"],"source-unavailable")
        self.assertEqual(outcome("universal")["category"],"candidate-no-result")
        for category in ("split-selection-failed","resource-exhausted","source-tooling-failed","unexpected-identity-error","stock-security-rejected"):
            status["diagnostics"]["events"].append({"arch":"arm64-v8a","category":category})
            self.assertFalse(candidate_rejected({**outcome(),"status":"failed","failed":True}),category)
            status["diagnostics"]["events"].pop()
        coverage["available"].append("arm64-v8a")
        self.assertEqual(outcome()["category"],"candidate-no-result")

    def completion(self, root, candidate, conclusion='success', prefix='fixture-1-01'):
        wave_key = f'{prefix}-{candidate["versionKey"]}'
        marker = root / f'wave-completion-{wave_key}' / 'candidate-completion.json'
        write(marker, dict(schemaVersion=1,target='Fixture',version=candidate['version'],waveKey=wave_key,conclusion=conclusion))
        return marker

    def test_wave_handoff_preserves_siblings_and_advances(self):
        from ranked_wave import evaluate
        from ranked_controller import expected_variants
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            first,state=evaluate({},self.target,self.graph,None,root/'empty',root/'empty',root/'first',completions=root/'completions',wave_prefix='fixture-1-01')
            self.assertEqual({c['version'] for c in first},{'5.0','4.0','3.0'})
            for c in state['source']:
                self.completion(root/'completions',c)
                for key,row in expected_variants(c,self.target['target']).items():
                    row.update(schemaVersion=1,status='ready')
                    if row['arch']=='arm64-v8a':
                        # Missing variant; the source summary identifies the outage.
                        write(root/'sources'/c['versionKey']/'source-status.json',dict(schemaVersion=1,target='Fixture',version=c['version'],versionKey=c['versionKey'],ready=True,acquisitionOutcome='success',diagnostics={'events':[dict(arch='arm64-v8a',category='payload-failed')]}))
                        write(root/'sources'/c['versionKey']/'source.json',dict(schemaVersion=2,target='Fixture',version=c['version'],status='ready',coverage={'available':['arm-v7a'],'missingDesired':['arm64-v8a']}))
                        continue
                    if row['arch']=='arm-v7a':
                        row.update(status='failed',failed=True,category='signing-failed',failureClass='security')
                    else:
                        payload=root/'raw'/key/'fixture.apk';payload.parent.mkdir(parents=True);payload.write_bytes(b'fixture bytes')
                        row.update(assetName=payload.name,sha256=hashlib.sha256(payload.read_bytes()).hexdigest().upper())
                    write(root/'raw'/key/'result.json',row)
            second,ledger=evaluate({},self.target,self.graph,state,root/'raw',root/'sources',root/'second',completions=root/'completions',wave_prefix='fixture-1-01')
            self.assertEqual([(c['version'],[b['arch'] for b in c['arches']]) for c in second],[('3.0',['arm64-v8a'])])
            self.assertEqual({d['arch']:d['status'] for d in ledger['dispositions']},{'universal':'ready','arm64-v8a':'pending','arm-v7a':'blocked','x86':'ready'})
            self.assertEqual(len(ledger['ledger']),4)
            # The next wave sees previous verified results from metadata alone.
            key,row=next(iter(expected_variants(ledger['source'][0],'Fixture').items()))
            payload=root/'raw2'/key/'fixture.apk';payload.parent.mkdir(parents=True);payload.write_bytes(b'other bytes')
            write(payload.parent/'result.json',{**row,'schemaVersion':1,'status':'ready','assetName':payload.name,'sha256':hashlib.sha256(payload.read_bytes()).hexdigest().upper()})
            self.completion(root/'completions2',ledger['source'][0],prefix='fixture-1-02')
            final,last=evaluate({},self.target,self.graph,ledger,root/'raw2',root/'empty',root/'third',completions=root/'completions2',wave_prefix='fixture-1-02')
            self.assertEqual(final,[])
            self.assertEqual(len(last['ledger']),5)
            payload.write_bytes(b'tampered')
            with self.assertRaises(SystemExit):
                evaluate({},self.target,self.graph,ledger,root/'raw2',root/'empty',root/'tampered',completions=root/'completions2',wave_prefix='fixture-1-02')

    def test_candidate_completion_isolation(self):
        from ranked_wave import evaluate
        from ranked_controller import expected_variants, read
        import copy
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            def run(previous, label):
                return evaluate({},self.target,self.graph,copy.deepcopy(previous),root/'raw',root/'sources',root/label,
                    completions=root/'completions',wave_prefix='fixture-1-01')
            _,initial=run(None,'initial')
            self.assertEqual(len(initial['source']),3)
            source_candidate=next(c for c in initial['source'] if any(b['arch']=='arm64-v8a' for b in c['arches']))
            failing_candidate=next(c for c in initial['source'] if c['version']!=source_candidate['version'])
            for c in initial['source']:
                # Both failed and successful candidates report an unavailable source.
                # The completion, not the existence of a source summary, determines
                # whether a missing result is safe to treat as a source rejection.
                write(root/'sources'/c['versionKey']/'source-status.json',dict(schemaVersion=1,target='Fixture',version=c['version'],versionKey=c['versionKey'],ready=False,acquisitionOutcome='failed',diagnostics={'events':[dict(arch='',category='payload-failed')]}))
                self.completion(root/'completions',c,'failure' if c is failing_candidate else 'success')
            _,state=run(initial,'isolated')
            for c in initial['source']:
                for key in expected_variants(c,'Fixture'):
                    self.assertEqual(state['ledger'][key]['category'],'candidate-no-result' if c is failing_candidate else 'source-unavailable')
            self.assertIn('arm64-v8a',[b['arch'] for c in state['source'] for b in c['arches']])
            # A missing marker must fail closed even with plausible source evidence.
            marker=self.completion(root/'completions',source_candidate)
            marker.unlink()
            _,state=run(initial,'missing')
            for key in expected_variants(source_candidate,'Fixture'):
                self.assertEqual(state['ledger'][key]['category'],'candidate-no-result')
            marker=self.completion(root/'completions',source_candidate)
            record=read(marker);record['waveKey']='another-attempt';write(marker,record)
            with self.assertRaisesRegex(ValueError,'candidate completion identity mismatch'):
                run(initial,'wrong-identity')

    def test_single_completion_download_layout(self):
        from ranked_wave import evaluate
        from ranked_controller import expected_variants, read
        import copy
        import shutil
        target = copy.deepcopy(self.target)
        target['arches'] = [b for b in target['arches'] if b['arch'] == 'arm64-v8a']
        graph = copy.deepcopy(self.graph)
        graph['abiVersionRanking'] = {'arm64-v8a': graph['abiVersionRanking']['arm64-v8a']}
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            def run(previous, label):
                return evaluate({},target,graph,copy.deepcopy(previous),root/'raw',root/'sources',root/label,
                    completions=root/'completions',wave_prefix='fixture-1-01')
            _, initial = run(None,'initial')
            self.assertEqual(len(initial['source']),1)
            candidate = initial['source'][0]
            write(root/'sources'/'source-status.json',dict(schemaVersion=1,target='Fixture',version=candidate['version'],versionKey=candidate['versionKey'],ready=False,acquisitionOutcome='failed',diagnostics={'events':[dict(arch='',category='payload-failed')]}))
            marker = self.completion(root/'completions',candidate)
            next_nested, nested = run(initial,'nested')
            self.assertTrue(next_nested)
            flat = root/'completions'/'candidate-completion.json'
            marker.rename(flat)
            next_flat, flat_state = run(initial,'flat')
            self.assertEqual(next_flat,next_nested)
            self.assertEqual(flat_state,nested)
            result_key = next(iter(expected_variants(candidate,'Fixture')))
            self.assertEqual(flat_state['ledger'][result_key]['category'],'source-unavailable')
            # An identical record in both extraction layouts is ambiguous.
            shutil.copyfile(flat,marker)
            with self.assertRaisesRegex(ValueError,'duplicate candidate completion'):
                run(initial,'duplicate')
            marker.unlink()
            record=read(flat);record['version']='unexpected';write(flat,record)
            with self.assertRaisesRegex(ValueError,'candidate completion identity mismatch'):
                run(initial,'wrong-version')
            flat.unlink()
            next_missing, missing = run(initial,'missing')
            self.assertEqual(next_missing,[])
            self.assertEqual(missing['ledger'][result_key]['category'],'candidate-no-result')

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

if __name__ == "__main__":
    unittest.main()
