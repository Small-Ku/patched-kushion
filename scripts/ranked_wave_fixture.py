#!/usr/bin/env python3
"""Controlled scheduling outcomes using actual small Android APK artifacts.

The fixtures never enter production publication and never access signing secrets.
"""
from pathlib import Path
import argparse,json,os,shutil,subprocess
from ranked_controller import read,write,require
from version_fanout import (
    DECLARED_CODE_POLICY,
    normalized_code_policy,
    variant_for_version,
    version_key,
)
from publish_release import sha256,load_results

ARCHES=('arm64-v8a','arm-v7a','x86','x86_64')
VERSIONS=['3.0','2.0','1.0']
TARGET='WaveFixture'
KEY='wavefixture'

def fixture_plan(repository):
    branches=[]
    for arch in ARCHES:
        variant=dict(key=f'{KEY}--{arch}--apk',mode='apk',inputBase='fixture',forwardCompatibility=False,candidateInputIds={v:f'{arch}-{v}' for v in VERSIONS},reuseByInputId={},sourcePolicyHash='fixture-source',optional=False,packagingProfile='dev')
        branches.append(dict(key=f'{KEY}--{arch}',arch=arch,sourcePriority='required',stockPolicyHash='fixture-stock',optional=False,variants=[variant]))
    target=dict(key=KEY,target=TARGET,versions=VERSIONS,version=VERSIONS[0],forwardCompatibility=False,arches=branches)
    graph=dict(kind='source-acquisition-dag',executionPolicy='ranked',declaredVersions=VERSIONS,forwardProbeVersions=[],versionTraversal=VERSIONS,versions=[dict(version=v,compatibility='declared',branchSources=['fixture']) for v in VERSIONS],abiVersionRanking={a:[dict(version=v,compatibility='declared') for v in VERSIONS] for a in ARCHES})
    graph['abiVersionRanking']['x86_64'] = [dict(version=v,compatibility='declared') for v in ['1.0','3.0','2.0']]
    return dict(schemaVersion=1,repository=repository,packagingProfile='dev',releaseTag='1',targets=[target]),graph

def setup(root):
    plan,graph=fixture_plan(os.environ['GITHUB_REPOSITORY'])
    write(root/'plan/build-plan.json',plan)
    write(root/'ranking/source-graph.json',graph)
    # Generate a valid small APK with the Android toolchain; no private key is
    # persisted or uploaded. Its sole purpose is verifying real ZIP bytes across
    # separate runner jobs, not validating a Knit app's runtime or ABI contents.
    for v in VERSIONS[:2]:
        manifest=root/f'manifest-{v}.xml'
        manifest.write_text(f'<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="com.example.wavefixture" android:versionCode="{int(v[0])}" android:versionName="{v}"><uses-sdk android:minSdkVersion="23"/><application android:hasCode="false" android:label="Wave Fixture"/></manifest>')
        apk=root/'apk'/f'fixture-{v}.apk';apk.parent.mkdir(parents=True,exist_ok=True)
        subprocess.run([os.environ['AAPT2'],'link','--manifest',str(manifest),'-I',os.environ['ANDROID_JAR'],'-o',str(apk)],check=True)
        subprocess.run([os.environ['AAPT2'],'dump','badging',str(apk)],check=True)

def candidate(input_dir,root):
    version=os.environ['VERSION'];target=os.environ['TARGET'];branches=json.loads(os.environ['ARCHES'])
    require(target==TARGET and version in VERSIONS,'invalid validation fixture')
    policy=normalized_code_policy(os.environ['CODE_POLICY'])
    require(policy==DECLARED_CODE_POLICY,'unexpected fixture code policy')
    candidate_key=version_key(version)
    available=[];missing=[];events=[]
    for b in branches:
        arch=b['arch']
        require(arch in ARCHES,'unexpected fixture ABI')
        for variant in b['variants']:
            require(variant.get('sourceCodePolicy')==policy,'fixture variant code policy mismatch')
            v=variant_for_version(variant,version,'declared',candidate_key,arch,code_policy=policy)
            row=dict(schemaVersion=1,key=v['resultKey'],variantKey=v['key'],inputId=v['inputId'],target=target,arch=arch,mode='apk',version=version,sourceCodePolicy=v['sourceCodePolicy'],status='ready')
            folder=root/'variants'/row['key']
            if (arch,version) in {('arm-v7a','3.0'),('x86_64','1.0')}:
                missing.append(arch);events.append(dict(provider='fixture',arch=arch,category='payload-failed',status='unavailable'))
                continue # no result artifact for this requirement
            if arch=='x86':
                row.update(status='failed',failed=True,category='signing-failed',failureClass='security',reason='controlled security rejection')
            else:
                require((arch,version) in {('arm64-v8a','3.0'),('arm-v7a','2.0')},'unexpected extra candidate')
                available.append(arch)
                apk=input_dir/f'fixture-{version}.apk';folder.mkdir(parents=True,exist_ok=True);shutil.copyfile(apk,folder/apk.name)
                row.update(assetName=apk.name,sha256=sha256(apk))
            write(folder/'result.json',row)
    write(root/'source/source-status.json',dict(schemaVersion=1,target=target,version=version,versionKey=candidate_key,codePolicy=policy,ready=bool(available),acquisitionOutcome='success' if available else 'failed',diagnostics={'providerAttempts':events,'events':events}))
    if version == '1.0':
        raise SystemExit('Controlled infrastructure failure after source summary')
    if available:
        write(root/'source/source.json',dict(schemaVersion=2,target=target,version=version,sourceCodePolicy=policy,status='ready',coverage={'available':available,'missingDesired':missing}))

def check(root, completions=None):
    rows=load_results(root)
    actual={(row['arch'],row['version'],row['status'],row.get('category','')) for row,_ in rows.values()}
    expected={('arm64-v8a','3.0','ready',''),('arm-v7a','3.0','failed','source-unavailable'),('arm-v7a','2.0','ready',''),('x86','3.0','failed','signing-failed'),('x86_64','1.0','failed','candidate-no-result')}
    require(actual==expected,f'unexpected wave traversal: {actual}')
    require(all(row.get('sourceCodePolicy')==DECLARED_CODE_POLICY for row,_ in rows.values()),'fixture result missing sourceCodePolicy')
    if completions is not None:
        records=[read(p) for p in completions.rglob('candidate-completion.json')]
        prefix=f'{KEY}-{os.environ["GITHUB_RUN_ATTEMPT"]}'
        expected_records={(v,f'{prefix}-{wave}-{version_key(v)}',result) for v,wave,result in [('3.0','01','success'),('1.0','01','failure'),('2.0','02','success')]}
        require(len(records)==3 and all(r.get('schemaVersion')==1 and r.get('target')==TARGET and r.get('sourceCodePolicy')==DECLARED_CODE_POLICY for r in records), 'invalid candidate completions')
        require({(r['version'],r['waveKey'],r['conclusion']) for r in records}==expected_records, 'candidate completion isolation failed')
    print('RANKED_WAVE_HANDOFF_PASSED')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('command',choices=['setup','candidate','check']);p.add_argument('--input',type=Path);p.add_argument('--output',type=Path);p.add_argument('--completions',type=Path);a=p.parse_args()
    if a.command=='setup':setup(a.output)
    elif a.command=='candidate':candidate(a.input,a.output)
    else:check(a.input,a.completions)
