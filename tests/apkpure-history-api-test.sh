#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"
# shellcheck disable=SC1091
source "$root/utils.sh"
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
TEMP_DIR="$tmp/temp"; mkdir -p "$TEMP_DIR"

cat > "$tmp/history.json" <<'JSON'
{
  "version_list": [
    {
      "package_name": "com.example.app",
      "version_name": "435.0.0.37.76",
      "version_code": 10,
      "native_code": ["armeabi-v7a"],
      "asset": {"type": "XAPK", "url": "https://cdn.example.invalid/armv7.xapk"}
    },
    {
      "package_name": "com.example.app",
      "version_name": "435.0.0.37.76",
      "version_code": 11,
      "native_code": ["arm64-v8a"],
      "asset": {"type": "APK", "url": "https://cdn.example.invalid/arm64.apk"}
    },
    {
      "package_name": "com.example.app",
      "version_name": "434.0.0.0.1",
      "version_code": 9,
      "native_code": ["arm64-v8a"],
      "asset": {"type": "APK", "url": "https://cdn.example.invalid/old.apk"}
    }
  ]
}
JSON

mapfile -t versions < <(python3 scripts/apkpure_inventory.py versions --json "$tmp/history.json")
[ "${versions[*]}" = "435.0.0.37.76 434.0.0.0.1" ]
selected=$(python3 scripts/apkpure_inventory.py select --json "$tmp/history.json" --version 435.0.0.37.76 --arch arm64-v8a)
[ "$(jq -r .url <<<"$selected")" = 'https://cdn.example.invalid/arm64.apk' ]
[ "$(jq -r '.architectures | join(",")' <<<"$selected")" = arm64-v8a ]
if python3 scripts/apkpure_inventory.py select --json "$tmp/history.json" --version 435.0.0.37.76 --arch x86_64 >/dev/null; then
  echo 'APKPure selector accepted a wrong-ABI payload' >&2
  exit 1
fi

# Explicit multi-ABI standalone metadata is incompatible with concrete branches;
# a bundle with the same ABI coverage remains usable. Ambiguous labels still
# reach downstream byte validation, and universal retains the standalone row.
python3 - <<'PY'
import sys
sys.path.insert(0, 'scripts')
from apkpure_inventory import select


def row(kind, codes, url):
    return {"version_name": "1.0", "native_code": codes,
            "asset": {"type": kind, "url": url}}


codes = ["arm64-v8a", "armeabi-v7a", "x86", "x86_64"]
fat = row("APK", codes, "https://example.invalid/fat.apk")
bundle = row("XAPK", codes, "https://example.invalid/splits.xapk")
for arch in ("arm64-v8a", "arm-v7a", "x86", "x86_64"):
    assert select({"version_list": [fat]}, "1.0", arch) is None
    assert select({"version_list": [fat, bundle]}, "1.0", arch)["url"] == bundle["asset"]["url"]
    for hint in ([], ["universal"], ["unlimited"], ["noarch"]):
        unknown = row("APK", hint, "https://example.invalid/unknown.apk")
        assert select({"version_list": [unknown]}, "1.0", arch) is not None
assert select({"version_list": [fat]}, "1.0", "universal")["url"] == fat["asset"]["url"]
for code, arch in zip(codes, ("arm64-v8a", "arm-v7a", "x86", "x86_64")):
    single = row("APK", [code], "https://example.invalid/single.apk")
    assert select({"version_list": [fat, single]}, "1.0", arch)["url"] == single["asset"]["url"]
PY

python3 - "$tmp/arm64.apk" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1], 'w') as z:
    z.writestr('AndroidManifest.xml', b'manifest')
    z.writestr('lib/arm64-v8a/libx.so', b'x')
PY
history=$(cat "$tmp/history.json")
req() {
  local url=$1 output=$2
  case "$url" in
    'https://tapi.pureapk.com/v3/get_app_his_version?package_name=com.example.app&hl=en')
      printf '%s\n' "$history"
      ;;
    'https://cdn.example.invalid/arm64.apk')
      [ "$output" != - ] || return 1
      cp "$tmp/arm64.apk" "$output"
      ;;
    *) echo "unexpected request: $url" >&2; return 1 ;;
  esac
}

unset __APKPURE_RESP__ APKEEP APKEEP_BIN || :
get_apkpure_resp com.example.app
[ "$(get_apkpure_pkg_name)" = com.example.app ]
[ "$(get_apkpure_vers | head -1)" = 435.0.0.37.76 ]
dl_apkpure com.example.app 435.0.0.37.76 "$tmp/out.apk" arm64-v8a ''
[ -s "$tmp/out.apk" ]
[ ! -e "$tmp/out.apk.bundle" ]
[ "$(jq -r .url "$tmp/out.apk.source.json")" = 'https://cdn.example.invalid/arm64.apk' ]
[ "$(standalone_apk_build_arches "$tmp/out.apk")" = arm64-v8a ]

# Exact-version pages expose older variants that the capped history API omits.
# This uses the public APKPure variant-row shape, with synthetic package and
# version codes. A page's default button must not supersede an exact ABI row.
web_html=$(cat <<'HTML'
<a class="download" href="https://d.apkpure.net/b/XAPK/com.example.app?versionCode=19" data-dt-version="433.0" data-dt-version_code="19">Download</a>
<div class="apk" data-dt-app="com.example.app"><div class="info"><span>433.0</span></div>
<a class="download-btn" href="https://d.apkpure.net/b/XAPK/com.example.app?versionCode=19" data-dt-version="433.0" data-dt-version_code="19">Download</a>
<div class="variants-desc-dialog"><p><span class="label one-line">Architecture</span><span class="value one-line">armeabi-v7a</span></p></div></div>
<div class="apk" data-dt-app="com.example.app"><div class="info"><span>433.0</span></div>
<a class="download-btn" href="https://d.apkpure.net/b/XAPK/com.example.app?versionCode=20" data-dt-version="433.0" data-dt-version_code="20">Download</a>
<div class="variants-desc-dialog"><p><span class="label one-line">Architecture</span><span class="value one-line">arm64-v8a</span></p></div></div>
<div class="apk" data-dt-app="com.example.app"><a class="download-btn" href="https://d.apkpure.net/b/XAPK/com.other.app?versionCode=99" data-dt-version="433.0" data-dt-version_code="99">Download</a><div><p><span class="label">Architecture</span><span class="value">arm64-v8a</span></p></div></div>
<div class="apk" data-dt-app="com.example.app"><a class="download-btn" href="https://d.apkpure.net/b/XAPK/com.example.app?versionCode=99" data-dt-version="433.0" data-dt-version_code="98">Download</a><div><p><span class="label">Architecture</span><span class="value">arm64-v8a</span></p></div></div>
<div class="apk" data-dt-app="com.example.app"><a class="download-btn" href="https://evil.invalid/b/XAPK/com.example.app?versionCode=100" data-dt-version="433.0" data-dt-version_code="100">Download</a><div><p><span class="label">Architecture</span><span class="value">arm64-v8a</span></p></div></div>
HTML
)
selected=$(python3 scripts/apkpure_inventory.py select-web --html - --package com.example.app --version 433.0 --arch arm64-v8a <<<"$web_html")
[ "$(jq -r .versionCode <<<"$selected")" = 20 ]
# The provider's same-name same-ABI variant cannot substitute for an
# explicit patch versionCode. Exact code 20 is selected; 21 is unavailable.
python3 scripts/apkpure_inventory.py select-web --html - --package com.example.app --version 433.0 --arch arm64-v8a --version-code 20 <<<"$web_html" >/dev/null
if python3 scripts/apkpure_inventory.py select-web --html - --package com.example.app --version 433.0 --arch arm64-v8a --version-code 21 <<<"$web_html"; then
  echo 'Exact web selector accepted a wrong versionCode' >&2; exit 1
fi
python3 scripts/apkpure_inventory.py select --json "$tmp/history.json" --version 435.0.0.37.76 --arch arm64-v8a --version-code 11 >/dev/null
if python3 scripts/apkpure_inventory.py select --json "$tmp/history.json" --version 435.0.0.37.76 --arch arm64-v8a --version-code 10; then
  echo 'History API selector accepted another ABI/code' >&2; exit 1
fi
if python3 scripts/apkpure_inventory.py select-web --html - --package com.example.app --version 434.0 --arch arm64-v8a <<<"$web_html"; then
  echo 'Exact web selector accepted a wrong version' >&2; exit 1
fi
if python3 scripts/apkpure_inventory.py select-web --html - --package com.example.app --version 433.0 --arch x86_64 <<<"$web_html"; then
  echo 'Exact web selector accepted a wrong ABI' >&2; exit 1
fi

req() {
  case "$1" in
    https://apkpure.net/p/com.example.app/download/433.0) printf '%s\n' "$web_html" ;;
    *) echo "unexpected request" >&2; return 1 ;;
  esac
}
download_split_container() {
  [ "$1" = 'https://d.apkpure.net/b/XAPK/com.example.app?versionCode=20' ]
  [ "$3" = arm64-v8a ]
  cp "$tmp/arm64.apk" "$2"
}
apkeep_download_candidate() { echo 'unexpected apkeep fallback' >&2; return 1; }
dl_apkpure com.example.app 433.0 "$tmp/old.apk" arm64-v8a ''
[ "$(jq -r .versionCode "$tmp/old.apk.source.json")" = 20 ]
[ "$(standalone_apk_build_arches "$tmp/old.apk")" = arm64-v8a ]

echo 'APKPure history API test passed'
