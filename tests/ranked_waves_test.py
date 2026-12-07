import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from ranked_waves import next_wave, evaluate, write, read
from ranked_wave_fixture import scenario, build, verify


class NativeWaveTest(unittest.TestCase):
    def setUp(self):self.target,self.graph=scenario()

    def run_scenario(self,root,*,limit=False):
        previous=None
        for n in range(1,5):
            wave=root/f'wave-{n}'
            raw=wave/'raw';sources=wave/'sources'
            state=next_wave(self.graph,self.target,previous=previous,raw=raw,sources=sources,
                            output=root/'results'/f'{n}',limit_reached=limit and n==2)
            write(root/'states'/str(n)/'state.json',state)
            if not state['candidates'] or state['capacityExceeded']:return state
            previous=state
            for candidate in state['candidates']:
                folder=root/f'fixture-{n}'/candidate['versionKey']
                build(candidate['version'],candidate['arches'],folder)
                import shutil
                shutil.copytree(folder/'variants',root/f'wave-{n+1}'/'raw'/candidate['versionKey'])
                shutil.copytree(folder/'source',root/f'wave-{n+1}'/'sources'/candidate['versionKey'])
                write(root/f'wave-{n+1}'/'sources'/candidate['versionKey']/'candidate-conclusion.json',dict(schemaVersion=1,target='Fixture',version=candidate['version'],conclusion='success'))
        raise AssertionError('did not terminate')

    def test_native_artifact_handoffs(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);self.run_scenario(root);verify(root/'results',root/'states')

    def test_capacity_reports_unresolved_and_preserves_results(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);state=self.run_scenario(root,limit=True)
            self.assertTrue(state['capacityExceeded'])
            self.assertTrue(state['candidates'])
            self.assertTrue(any(r['status']=='ready' for r in state['results'].values()))

    def test_failed_candidate_completion_does_not_advance(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            state=next_wave(self.graph,self.target,previous=None,raw=root/'raw',sources=root/'sources',output=root/'out')
            import shutil
            for c in state['candidates']:
                folder=root/'fixture'/c['versionKey'];build(c['version'],c['arches'],folder)
                shutil.copytree(folder/'variants',root/'raw'/c['versionKey'])
                source=root/'sources'/c['versionKey'];shutil.copytree(folder/'source',source)
                write(source/'candidate-conclusion.json',dict(schemaVersion=1,target='Fixture',version=c['version'],conclusion='failure' if c['version']=='3.0' else 'success'))
            later=next_wave(self.graph,self.target,previous=state,raw=root/'raw',sources=root/'sources',output=root/'later')
            self.assertEqual({r['arch']:r['status'] for r in later['dispositions']},
                {'universal':'ready','arm64-v8a':'blocked','arm-v7a':'blocked','x86':'blocked','x86_64':'ready'})
            self.assertEqual(later['candidates'],[])

    def test_exact_reuse_requires_no_build_job(self):
        from version_fanout import variant_for_version,version_key
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);branch=self.target['arches'][0];v=branch['variants'][0]
            candidate=variant_for_version(v,'3.0','forward-probe',version_key('3.0'),branch['arch'])
            v['reuseByInputId'][candidate['inputId']]=dict(inputId=candidate['inputId'],version='3.0',assetId=99,assetName='reused.apk',sha256='A'*64)
            state=next_wave(self.graph,self.target,previous=None,raw=root/'raw',sources=root/'sources',output=root/'out')
            self.assertEqual(state['results'][candidate['resultKey']]['status'],'reused')
            self.assertNotIn('universal',[b['arch'] for c in state['candidates'] for b in c['arches']])

    def test_invalid_artifact_digest_and_identity(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            state=next_wave(self.graph,self.target,previous=None,raw=root/'raw',sources=root/'sources',output=root/'out')
            candidate=state['candidates'][0];folder=root/'fixture';build(candidate['version'],candidate['arches'],folder)
            import shutil
            shutil.copytree(folder/'source',root/'sources'/candidate['versionKey'])
            asset=next((folder/'variants').rglob('fixture.bin'));data=asset.read_bytes();asset.write_bytes(b'wrong')
            with self.assertRaisesRegex(SystemExit,'digest mismatch'):
                evaluate(self.graph,self.target,[candidate],folder/'variants',root/'sources',root/'out')
            asset.write_bytes(data)
            record=asset.parent/'result.json';row=read(record);row['inputId']='other';write(record,row)
            with self.assertRaisesRegex(ValueError,'identity mismatch'):
                evaluate(self.graph,self.target,[candidate],folder/'variants',root/'sources',root/'out')

if __name__=='__main__':unittest.main()
