#!/usr/bin/env python3
"""Evaluate one same-run ranked wave, emitting only the next pending matrix.

The previous ledger records rows whose bytes were checked at the preceding
Evaluate job. Publication still rechecks every selected artifact independently.
"""
from __future__ import annotations
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from publish_release import load_results, sha256
from ranked_controller import (read, write, require, target_plan, validate_graph,
    expected_variants, source_outcome, missing_variant_outcome, compact)
from version_fanout import (
    FORWARD_CODE_POLICY,
    normalized_code_policy,
    next_ranked_wave,
    receipt_stock_identities,
)


def completion_outcomes(completions, target, pending, wave_prefix):
    # download-artifact extracts a single match directly into the destination,
    # but multiple matches into per-artifact directories. Use record identity,
    # not the extraction layout, and never accept an ambiguous completion.
    expected = {
        f'{wave_prefix}-{c["versionKey"]}': (
            c['version'], normalized_code_policy(c.get('codePolicy'))
        )
        for c in pending
    }
    outcomes = {}
    for marker in completions.rglob('candidate-completion.json'):
        record = read(marker)
        require(isinstance(record, dict), 'candidate completion identity mismatch')
        key = record.get('waveKey')
        require(isinstance(key, str) and key in expected
                and record.get('schemaVersion') == 1 and record.get('target') == target
                and record.get('version') == expected[key][0]
                and record.get('sourceCodePolicy') == expected[key][1]
                and record.get('conclusion') in {'success', 'failure'}, 'candidate completion identity mismatch')
        require(key not in outcomes, 'duplicate candidate completion')
        outcomes[key] = record['conclusion'] == 'success'
    return outcomes


def evaluate(plan, target, graph, previous, raw_root, summaries, output, *, completions, wave_prefix):
    validate_graph(graph, target)
    ledger = {} if previous is None else previous['ledger']
    require(isinstance(ledger, dict), 'invalid prior ledger')
    pending = [] if previous is None else previous['source']
    results = load_results(raw_root)
    expected_keys = {
        key
        for candidate in pending
        for key in expected_variants(candidate, target['target'])
    }
    require(set(results) <= expected_keys, 'unexpected wave result')
    normalized = output / 'variants'
    outcomes = completion_outcomes(completions, target['target'], pending, wave_prefix)
    for candidate in pending:
        key = candidate['versionKey']
        policy = normalized_code_policy(candidate.get('codePolicy'))
        # Missing completions fail closed, even with plausible source evidence.
        candidate_success = outcomes.get(f'{wave_prefix}-{key}', False)
        status = {}
        coverage = {}
        stock_codes = {}
        matches = [p for p in summaries.rglob('source-status.json') if read(p).get('versionKey') == key]
        require(len(matches) <= 1, 'duplicate wave source summary')
        if matches:
            status = read(matches[0])
            require(status.get('schemaVersion') == 1 and status.get('target') == target['target'] and status.get('version') == candidate['version'], 'source summary identity mismatch')
            require(normalized_code_policy(status.get('codePolicy')) == policy, 'source summary code policy mismatch')
            path = matches[0].parent/'source.json'
            if path.is_file():
                source = read(path)
                require(source.get('schemaVersion') == 2 and source.get('target') == target['target'] and source.get('version') == candidate['version'], 'source coverage identity mismatch')
                if source.get('sourceCodePolicy') is not None:
                    require(normalized_code_policy(source.get('sourceCodePolicy')) == policy, 'source receipt code policy mismatch')
                stock_codes = receipt_stock_identities(
                    source, candidate['version'], candidate['arches'], policy
                )
                if source.get('status') == 'ready':
                    coverage = source.get('coverage') or {}
            elif policy == FORWARD_CODE_POLICY and status.get('ready') is True:
                raise SystemExit('forward source receipt is missing checked stock versionCode')
        for result_key, identity in expected_variants(candidate,target['target'],stock_codes).items():
            require(result_key not in ledger, 'duplicate attempted result')
            destination = normalized/result_key
            if result_key in results:
                row, asset = results[result_key]
                require(all(row.get(k)==v for k,v in identity.items()), 'wave result identity mismatch')
                state = row.get('status')
                require(row.get('reused') is not True and ((state=='ready' and asset is not None and not row.get('failed') and not row.get('skipped')) or (state=='failed' and row.get('failed') is True and not row.get('skipped')) or (state=='skipped' and row.get('skipped') is True and not row.get('failed'))), 'invalid wave result state')
                if candidate_success and state in {'failed','skipped'} and row.get('failureClass')=='input':
                    outcome=source_outcome(graph,candidate['version'],identity['arch'],status,coverage)
                    source_skip=row.get('category') in {'patch-unavailable','patch-required-unavailable'} and str(row.get('reason','')).startswith('No configured stock source could acquire ')
                    if outcome and (source_skip or outcome['category']=='wrong-abi' or outcome['failureClass']=='security'):
                        row.update(outcome)
                if asset is not None:
                    destination.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(asset,destination/asset.name)
            else:
                row={**identity,'schemaVersion':1,'status':'failed','failed':True,**missing_variant_outcome(graph,candidate['version'],identity['arch'],{'conclusion':'success' if candidate_success else 'failure'},status,coverage)}
            row.update(compatibility=candidate['compatibility'],traversalIndex=candidate['traversalIndex'])
            write(destination/'result.json',row)
            ledger[result_key]=row
    # Ready markers refer to previously verified, immutable same-run artifacts;
    # the publisher will independently load and hash their real bytes.
    def plan_next():
        return next_ranked_wave(graph,target['arches'],{k:(v,Path('verified') if v.get('status')=='ready' else None) for k,v in ledger.items()},target=target['target'])
    wave=plan_next()
    while wave['reused']:
        write(output/'reuse.json',{'reused':wave['reused']})
        subprocess.run([sys.executable,'scripts/write-reuse-results.py','--manifest',str(output/'reuse.json'),'--output-dir',str(normalized)],check=True)
        for row in wave['reused']:
            key=row['variant']['resultKey']
            require(key not in ledger,'duplicate reused result')
            ledger[key]=read(normalized/key/'result.json')
        wave=plan_next()
    matrix=[{
        'version': c['version'],
        'versionKey': c['versionKey'],
        'codePolicy': normalized_code_policy(c.get('codePolicy')),
        'arches': c['arches'],
    } for c in wave['source']]
    require(len(matrix)<=256,'ranked matrix exceeds GitHub Actions capacity')
    state={'schemaVersion':1,'target':target['target'],'ledger':ledger,'source':wave['source'],'dispositions':wave['dispositions']}
    write(output/'state.json',state)
    for path in normalized.glob('*/result.json'):
        destination=output/'metadata'/path.parent.name/path.name
        destination.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(path,destination)
    return matrix,state


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--plan',type=Path,required=True);p.add_argument('--graph',type=Path,required=True)
    p.add_argument('--target-key',required=True);p.add_argument('--previous',type=Path)
    p.add_argument('--raw',type=Path,default=Path('wave-raw'));p.add_argument('--summaries',type=Path,default=Path('wave-sources'))
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--completions',type=Path,default=Path('wave-completions'));p.add_argument('--wave-prefix',default='')
    a=p.parse_args();plan=read(a.plan);graph=read(a.graph);target=target_plan(plan,a.target_key,os.environ['GITHUB_REPOSITORY'])
    previous=read(a.previous) if a.previous else None
    if previous:
        require(previous.get('schemaVersion')==1 and previous.get('target')==target['target'] and previous.get('planDigest')==sha256(a.plan) and previous.get('graphDigest')==sha256(a.graph),'wave ledger identity mismatch')
    matrix,state=evaluate(plan,target,graph,previous,a.raw,a.summaries,a.output,completions=a.completions,wave_prefix=a.wave_prefix)
    state.update(planDigest=sha256(a.plan),graphDigest=sha256(a.graph));write(a.output/'state.json',state)
    print(compact(state['dispositions']))
    with Path(os.environ['GITHUB_OUTPUT']).open('a',encoding='utf-8') as f:
        f.write('matrix='+compact({'include':matrix})+'\n')
        f.write('has_candidates='+('1' if matrix else '0')+'\n')
        f.write('graph_digest='+sha256(a.graph)+'\n')
        f.write('release_tag='+str(plan['releaseTag'])+'\n')

if __name__=='__main__':main()
