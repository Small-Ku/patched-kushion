#!/usr/bin/env python3
"""Deterministic same-run scheduler integration scenario (no APK signing)."""
import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from ranked_waves import write, read, expected_variants
from version_fanout import version_key
from publish_release import load_results

VERSIONS = ['3.0', '2.0', '1.0']
ARCHES = ['universal', 'arm64-v8a', 'arm-v7a', 'x86', 'x86_64']


def scenario():
    branches = []
    for arch in ARCHES:
        variant = dict(key=f'fixture--{arch}--apk', mode='apk', inputBase=f'fixture-{arch}',
                       forwardCompatibility=True, candidateInputIds={'1.0':f'declared-{arch}'},
                       reuseByInputId={}, sourcePolicyHash='fixture-source', optional=arch=='x86')
        branches.append(dict(key=f'fixture--{arch}', arch=arch, optional=arch=='x86',
                             sourcePriority='desired', stockPolicyHash='fixture-stock', variants=[variant]))
    target = dict(key='fixture', target='Fixture', version='3.0', versions=['1.0'],
                  forwardCompatibility=True, arches=branches)
    rows = [dict(version=v, compatibility='declared' if v=='1.0' else 'forward-probe', branchSources=['fixture']) for v in VERSIONS]
    ranking = {a:[dict(version=r['version'],compatibility=r['compatibility']) for r in rows] for a in ARCHES}
    ranking['x86_64'] = ranking['x86_64'][1:] + ranking['x86_64'][:1]
    graph = dict(kind='source-acquisition-dag',executionPolicy='ranked',declaredVersions=['1.0'],
                 forwardProbeVersions=VERSIONS[:-1],versionTraversal=VERSIONS,versions=rows,abiVersionRanking=ranking)
    return target, graph


def build(version, arches, root):
    missing, available, events = [], [], []
    for branch in arches:
        arch = branch['arch']
        absent = version=='3.0' and arch in {'arm64-v8a','arm-v7a'}
        (missing if absent else available).append(arch)
        if absent:
            events.append(dict(arch=arch,provider='fixture',category='payload-failed',status='unavailable'))
        for variant in branch['variants']:
            key = variant['resultKey']
            row = dict(schemaVersion=1,key=key,variantKey=variant['key'],inputId=variant['inputId'],
                       target='Fixture',version=version,arch=arch,mode=variant['mode'],status='ready')
            if absent:
                # No package result at all for ARM64; explicit skip for ARMv7.
                if arch=='arm64-v8a':
                    continue
                row.update(status='failed',failed=True,failureClass='input',category='patch-required-unavailable',
                           reason=f'No configured stock source could acquire {arch} for fixture {version}')
            elif arch=='x86':
                row.update(status='failed',failed=True,failureClass='security',category='signer-mismatch')
            elif version=='2.0' and arch=='arm-v7a':
                row.update(status='failed',failed=True,failureClass='compatibility',category='patch-incompatible')
            else:
                data = f'fixture {arch} {version}\n'.encode()
                row.update(assetName='fixture.bin',sha256=hashlib.sha256(data).hexdigest())
                folder=root/'variants'/key;folder.mkdir(parents=True,exist_ok=True)
                (folder/'fixture.bin').write_bytes(data)
            write(root/'variants'/key/'result.json',row)
    write(root/'source'/'source-status.json',dict(schemaVersion=1,target='Fixture',version=version,versionKey=version_key(version),
          ready=bool(available),acquisitionOutcome='success' if available else 'failed',diagnostics={'providerAttempts':events,'events':events}))
    if available:
        write(root/'source'/'source.json',dict(schemaVersion=2,target='Fixture',version=version,status='ready',
              coverage={'available':available,'missingDesired':missing}))


def verify(root, states):
    rows=load_results(root)
    ready={(r['arch'],r['version']) for r,a in rows.values() if r['status']=='ready'}
    assert ready=={('universal','3.0'),('arm64-v8a','2.0'),('arm-v7a','1.0'),('x86_64','2.0')},ready
    assert len(rows)==8,rows.keys()
    state_paths=list(states.rglob('state.json'))
    assert len(state_paths)==4, state_paths
    terminal=[read(p) for p in state_paths if not read(p)['candidates']]
    assert len(terminal)==1,terminal
    assert {d['arch']:d['status'] for d in terminal[0]['dispositions']}=={a:'blocked' if a=='x86' else 'ready' for a in ARCHES}
    assert not terminal[0]['capacityExceeded']
    assert len([r for r,a in rows.values() if r.get('category')=='source-unavailable'])==2
    print('Hosted scheduler fixture: fallback, per-ABI isolation, security stop and terminal skip passed')


def main():
    p=argparse.ArgumentParser();p.add_argument('command',choices=['plan','graph','build','verify']);p.add_argument('path',type=Path)
    p.add_argument('--version');p.add_argument('--arches');p.add_argument('--states',type=Path)
    a=p.parse_args();target,graph=scenario()
    if a.command=='plan':
        write(a.path,dict(schemaVersion=1,repository=os.environ['GITHUB_REPOSITORY'],packagingProfile='release',releaseTag='0',targets=[target]))
        with Path(os.environ['GITHUB_OUTPUT']).open('a') as out:out.write('arches='+json.dumps(target['arches'],separators=(',',':'))+'\n')
    elif a.command=='graph':write(a.path,graph)
    elif a.command=='build':build(a.version,json.loads(a.arches),a.path)
    else:verify(a.path,a.states)

if __name__=='__main__':main()
