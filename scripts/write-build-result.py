#!/usr/bin/env python3
from __future__ import annotations
import argparse, hashlib, json, shutil
from pathlib import Path
from version_fanout import (
    FORWARD_CODE_POLICY,
    normalized_code_policy,
    positive_version_code,
)

p=argparse.ArgumentParser()
p.add_argument('--key', required=True); p.add_argument('--variant-key', default=''); p.add_argument('--input-id', required=True)
p.add_argument('--target', required=True); p.add_argument('--arch', required=True); p.add_argument('--mode', choices=['apk','module'], required=True); p.add_argument('--version', default='')
p.add_argument('--source-code-policy', default='declared')
p.add_argument('--stock-version-code', type=int)
p.add_argument('--declared-version-code', type=int)
p.add_argument('--build-dir', type=Path, default=Path('build')); p.add_argument('--build-log', type=Path, default=Path('build.md'))
p.add_argument('--output-dir', type=Path, required=True)
a=p.parse_args()
policy=normalized_code_policy(a.source_code_policy)
stock_code=None
if a.stock_version_code is not None:
    stock_code=positive_version_code(a.stock_version_code, field='stock versionCode')
declared_code=None
if a.declared_version_code is not None:
    declared_code=positive_version_code(a.declared_version_code, field='declared versionCode')
if policy == FORWARD_CODE_POLICY and stock_code is None:
    raise SystemExit('forward-version-code result requires the checked stock versionCode')
pattern='*.apk' if a.mode=='apk' else '*.zip'
outputs=sorted(a.build_dir.glob(pattern))
skip_file=a.build_dir/'skip.json'
if not outputs and skip_file.is_file():
    try:
        skip=json.loads(skip_file.read_text())
    except json.JSONDecodeError as exc:
        raise SystemExit(f"invalid optional variant skip marker: {exc}")
    a.output_dir.mkdir(parents=True, exist_ok=True)
    result={
        'schemaVersion':1,'key':a.key,'variantKey':a.variant_key or a.key,'inputId':a.input_id,'target':a.target,'arch':a.arch,'mode':a.mode,'version':a.version,
        'sourceCodePolicy':policy,
        'status':'skipped','skipped':True,'reason':str(skip.get('reason','stock variant unavailable')),
    }
    if stock_code is not None:
        result['stockVersionCode']=stock_code
    if declared_code is not None:
        result['declaredVersionCode']=declared_code
    (a.output_dir/'result.json').write_text(json.dumps(result,indent=2,sort_keys=True)+'\n')
    raise SystemExit(0)
if len(outputs)!=1:
    raise SystemExit(f"expected exactly one {pattern} output for {a.key}, found {len(outputs)}: {[x.name for x in outputs]}")
out=outputs[0]
h=hashlib.sha256()
with out.open('rb') as f:
    for chunk in iter(lambda:f.read(1024*1024), b''): h.update(chunk)
a.output_dir.mkdir(parents=True, exist_ok=True)
copy=a.output_dir/out.name
shutil.copyfile(out, copy)
result={
    'schemaVersion':1,'key':a.key,'variantKey':a.variant_key or a.key,'inputId':a.input_id,'target':a.target,'arch':a.arch,'mode':a.mode,'version':a.version,
    'sourceCodePolicy':policy,
    'status':'ready','assetName':out.name,'sha256':h.hexdigest().upper(),'buildLog': a.build_log.read_text() if a.build_log.exists() else ''
}
if stock_code is not None:
    result['stockVersionCode']=stock_code
if declared_code is not None:
    result['declaredVersionCode']=declared_code
(a.output_dir/'result.json').write_text(json.dumps(result,indent=2,sort_keys=True)+'\n')
