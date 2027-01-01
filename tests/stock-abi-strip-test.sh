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
    ("single-arm.apk", ("arm64-v8a",)),
    ("no-libs.apk", ()),
    ("bad.apk", ("unexpected",)),
    ("all.apk", ("arm64-v8a","armeabi-v7a","x86","x86_64","armeabi","mips","mips64")),
):
    with zipfile.ZipFile(root/name,"w") as z:
        z.writestr("AndroidManifest.xml",b"m")
        z.writestr("classes.dex", b"dex", compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("assets/lib/keep.bin", b"not-native")
        for abi in abis:
            z.writestr(f"lib/{abi}/libx.so",abi.encode())
PY
source "$root/utils.sh"
stock_before=$(sha256sum "$tmp/stock.apk")
# Simulate Morphe 2.8.0: a requested keep-set with no intersection
# means keep-all. The module pass must remove native entries itself.
# Verify that the original Stock is passed intact.
patch_apk() {
  [[ "$1" == "$tmp/"*.apk && "$1" != "$2" ]] || return 1
  python3 - "$1" "$2" "$7" <<'PY'
import sys,zipfile
src,dest,keep=sys.argv[1:]
with zipfile.ZipFile(src) as s,zipfile.ZipFile(dest,"w") as d:
    present={entry.filename.split("/")[1] for entry in s.infolist() if entry.filename.startswith("lib/")}
    effective=present.intersection(keep.split(",")) or present
    for entry in s.infolist():
        name=entry.filename
        if not name.startswith("lib/") or name.split("/")[1] in effective:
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
# Exercise the actual module ZIP removal for single-ABI, all-ABI and
# no-native inputs. Other entries, compression, and Stock must be preserved.
for fixture in stock legacy single-arm no-libs all; do
  before=$(sha256sum "$tmp/$fixture.apk")
  patch_primary_apk "$tmp/$fixture.apk" "$tmp/primary.apk" module universal "" cli patches
  [ "$(sha256sum "$tmp/$fixture.apk")" = "$before" ]
  python3 - "$tmp/$fixture.apk" "$tmp/primary.apk" <<'PYZIP'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as src, zipfile.ZipFile(sys.argv[2]) as out:
    expected = {e.filename: (src.read(e), e.compress_type) for e in src.infolist() if not e.filename.startswith("lib/")}
    actual = {e.filename: (out.read(e), e.compress_type) for e in out.infolist()}
    assert expected == actual, (expected, actual)
PYZIP
done
# Do not allow the module-only transformation on a normal APK.
if python3 scripts/patch_abi.py strip-module --apk "$tmp/stock.apk" --mode apk --arch universal; then
  echo 'Unexpected APK native stripping' >&2; exit 1
fi
# Unexpected native paths and patch failures still fail closed.
patch_apk() { cp "$tmp/bad.apk" "$2"; }
if patch_primary_apk "$tmp/stock.apk" "$tmp/primary.apk" module arm64-v8a "" cli patches; then
  echo 'Accepted unsupported native library path' >&2; exit 1
fi
[ ! -e "$tmp/primary.apk" ]
# CLI ignores requested ABI: reject a normal APK rather than trimming it silently.
patch_apk() { cp "$1" "$2"; }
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
echo 'APK ABI filtering, module-base native removal, Stock preservation and fail-closed validation passed'
