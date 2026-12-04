#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
cd "$root"
python3 - "$tmp" <<'PY'
from pathlib import Path
import sys, zipfile
root=Path(sys.argv[1])
for name, abis in (
    ("stock.apk", ("arm64-v8a","armeabi-v7a","x86","x86_64")),
    ("legacy.apk", ("arm64-v8a","mips64")),
    ("all.apk", ("arm64-v8a","armeabi-v7a","x86","x86_64","armeabi","mips","mips64")),
):
    with zipfile.ZipFile(root/name,"w") as z:
        z.writestr("AndroidManifest.xml",b"m")
        for abi in abis:
            z.writestr(f"lib/{abi}/libx.so",abi.encode())
PY
source "$root/utils.sh"
stock_before=$(sha256sum "$tmp/stock.apk")
# Simulate the CLI rebuild filter and verify that no input copy or pre-trim
# is passed to it. Output tests also exercise the independent ZIP check.
patch_apk() {
  [ "$1" = "$tmp/stock.apk" ] || return 1
  python3 - "$1" "$2" "$7" <<'PY'
import sys,zipfile
src,dest,keep=sys.argv[1:]
with zipfile.ZipFile(src) as s,zipfile.ZipFile(dest,"w") as d:
    for entry in s.infolist():
        name=entry.filename
        if not name.startswith("lib/") or name.split("/")[1] in keep.split(","):
            d.writestr(entry,s.read(entry))
PY
}
for target in KnitTube KnitMusic KnitPhotos Knitstagram Knittenger; do
  for arch in arm64-v8a arm-v7a x86 x86_64 universal; do
    BUILD_TARGET=$target patch_primary_apk "$tmp/stock.apk" "$tmp/primary.apk" apk "$arch" "" cli patches
    BUILD_TARGET=$target patch_primary_apk "$tmp/stock.apk" "$tmp/primary.apk" module "$arch" "" cli patches
  done
done
[ "$(sha256sum "$tmp/stock.apk")" = "$stock_before" ]
[ ! -e "$tmp/stock.apk.primary-input.apk" ] && [ ! -e "$tmp/primary.apk.trimmed" ]
[ "$(python3 scripts/patch_abi.py keep-set --apk "$tmp/legacy.apk" --mode module --arch universal)" = mips ]
if python3 scripts/patch_abi.py keep-set --apk "$tmp/all.apk" --mode module --arch universal; then
  echo 'Accepted an unrepresentable module keep-set' >&2; exit 1
fi
# CLI ignores requested ABI, or introduces an unexpected ABI: reject.
patch_apk() { cp "$1" "$2"; }
if patch_primary_apk "$tmp/stock.apk" "$tmp/primary.apk" module arm64-v8a "" cli patches; then
  echo 'Accepted native libraries in a module' >&2; exit 1
fi
[ ! -e "$tmp/primary.apk" ]
if patch_primary_apk "$tmp/stock.apk" "$tmp/primary.apk" apk arm64-v8a "" cli patches; then
  echo 'Accepted extra APK ABIs' >&2; exit 1
fi
[ ! -e "$tmp/primary.apk" ]
patch_apk() { python3 -c 'import sys,zipfile; zipfile.ZipFile(sys.argv[1],"w").close()' "$2"; }
if patch_primary_apk "$tmp/stock.apk" "$tmp/primary.apk" apk universal "" cli patches; then
  echo 'Accepted missing universal input ABIs' >&2; exit 1
fi
[ ! -e "$tmp/primary.apk" ]
patch_apk() { cp "$1" "$2"; return 1; }
if patch_primary_apk "$tmp/stock.apk" "$tmp/primary.apk" apk arm64-v8a "" cli patches; then
  echo 'Unexpected success after primary patch failed' >&2; exit 1
fi
[ ! -e "$tmp/primary.apk" ]
echo 'rebuild-time ABI filtering, Stock preservation and fail-closed output validation passed'
