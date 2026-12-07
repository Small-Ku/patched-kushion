#!/usr/bin/env python3
"""Require a real, non-production-signed APK from the PR pipeline."""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from publish_release import load_results

rows=load_results(Path(sys.argv[1]))
ready=[(r,a) for r,a in rows.values() if r.get('status')=='ready' and a is not None
       and (r['target'],r['arch'],r['mode'])==('KnitMusic','arm64-v8a','apk')]
assert len(ready)==1, 'Expected one real KnitMusic ARM64 APK; missing or duplicate result'
row,apk=ready[0]
tools=Path(os.environ['ANDROID_BUILD_TOOLS_DIR'])
def run(tool,*args):
    return subprocess.check_output([str(tools/tool),*map(str,args)],text=True)
badging=run('aapt2','dump','badging',apk)
assert "package: name='de.kwoo.shion.music'" in badging
assert "native-code: 'arm64-v8a'" in badging
signature=run('apksigner','verify','--verbose','--print-certs',apk)
assert 'a40da80a59d170caa950cf15c18c454d47a39b26989d8b640ecd745ba71bf5dc' in signature.lower(), 'Unexpected validation certificate'
run('zipalign','-c','-P','16','4',apk)
print(f"Real validation APK: {row['version']} / {apk.stat().st_size} bytes / expected public test certificate")
