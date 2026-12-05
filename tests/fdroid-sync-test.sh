#!/usr/bin/env bash

set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck disable=SC1091
source "$root/tests/testlib.sh"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin" "$tmp/repo"

cat > "$tmp/releases-self.json" <<'JSON'
[
  {
    "tag_name": "3",
    "name": "Release 3",
    "published_at": "2026-08-03T00:00:00Z",
    "draft": false,
    "prerelease": false,
    "assets": [
      {"id": 103, "name": "self-morphe-v3-universal.apk", "browser_download_url": "https://example/self-morphe-v3-universal.apk"},
      {"id": 104, "name": "retired-v3.apk", "browser_download_url": "https://example/retired-v3.apk"}
    ]
  },
  {
    "tag_name": "2",
    "name": "Release 2",
    "published_at": "2026-08-02T00:00:00Z",
    "draft": false,
    "prerelease": false,
    "assets": [
      {"id": 102, "name": "self-morphe-v2-universal.apk", "browser_download_url": "https://example/self-morphe-v2-universal.apk"}
    ]
  },
  {
    "tag_name": "1",
    "name": "Release 1",
    "published_at": "2026-08-01T00:00:00Z",
    "draft": false,
    "prerelease": false,
    "assets": [
      {"id": 101, "name": "self-morphe-v1-universal.apk", "browser_download_url": "https://example/self-morphe-v1-universal.apk"}
    ]
  }
]
JSON

# The producer state is a small metadata request, not an APK download.
python3 - "$tmp/releases-self.json" <<'PY_STATE'
import json, sys
p=sys.argv[1]
rows=json.load(open(p))
for release in rows:
    release["assets"].append({"id":1000+int(release["tag_name"]),"name":"patched-kushion-build-state.json"})
json.dump(rows,open(p,"w"))
PY_STATE

cat > "$tmp/releases-external.json" <<'JSON'
[
  {
    "tag_name": "v5",
    "name": "External 5",
    "published_at": "2026-08-05T00:00:00Z",
    "draft": false,
    "prerelease": false,
    "assets": [
      {"id": 205, "name": "external-arm64.apk", "browser_download_url": "https://example/external-arm64.apk"},
      {"id": 207, "name": "external-armv7.apk", "browser_download_url": "https://example/external-armv7.apk"},
      {"id": 210, "name": "external-universal.apk", "browser_download_url": "https://example/external-universal.apk"},
      {"id": 209, "name": "external-legacy-arm64.apk", "browser_download_url": "https://example/external-legacy-arm64.apk"},
      {"id": 206, "name": "checksums.txt", "browser_download_url": "https://example/checksums.txt"}
    ]
  }
]
JSON

cat > "$tmp/bin/gh" <<'FAKE_GH'
#!/usr/bin/env bash
set -euo pipefail

[ "$1" = api ] || { echo "unexpected fake gh invocation: $*" >&2; exit 2; }
shift
if [ "${1-}" = -H ]; then
  shift 2
fi
endpoint=$1
case "$endpoint" in
  repos/example/patched-kushion/releases/assets/100[123])
    python3 - "${endpoint: -1}" <<'PY_STATE'
import hashlib,json,os,sys
tag=sys.argv[1]; code=tag; title=f"Self {tag}"
if tag=="2" and os.environ.get("SELF_CONFLICT_MODE")=="1":
    code="3";title="Self 3 old"
asset_id=100+int(tag)
name=f"self-morphe-v{tag}-universal.apk"
payload=f"self|com.example.self|{code}|{title}|{'A'*64}\n"
rows={str(asset_id):dict(mode="apk",packageName="com.example.self",target="self",version=tag,assetId=asset_id,assetName=name,sha256=hashlib.sha256(payload.encode()).hexdigest(),releaseTag=tag)}
if tag=="3":
    payload=f"self|de.kwoo.shion.retired|3|Retired 3|{'A'*64}\n"
    rows["104"]=dict(mode="apk",packageName="de.kwoo.shion.retired",target="retired",version="3",assetId=104,assetName="retired-v3.apk",sha256=hashlib.sha256(payload.encode()).hexdigest(),releaseTag=tag)
print(json.dumps(dict(schemaVersion=1,releaseTag=tag,artifactsByInputId=rows)))
PY_STATE
    exit 0
    ;;
esac
case "$endpoint" in
  repos/*/releases/assets/*)
    if [ -n "${FAKE_DOWNLOAD_LOG-}" ]; then
      printf '%s\n' "$endpoint" >> "$FAKE_DOWNLOAD_LOG"
    fi
    if [ "${FAIL_DOWNLOADS-0}" = 1 ]; then
      echo "download unexpectedly attempted: $endpoint" >&2
      exit 99
    fi
    ;;
esac
case "$endpoint" in
  repos/example/patched-kushion/releases\?*)
    if [ "${FAIL_SELF_LIST-0}" = 1 ]; then echo "self release list unavailable" >&2; exit 42; fi
    cat "$FAKE_RELEASES_SELF"
    ;;
  repos/upstream/app/releases\?*) cat "$FAKE_RELEASES_EXTERNAL" ;;
  repos/example/patched-kushion/releases/assets/103) printf 'self|com.example.self|3|Self 3|AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n' ;;
  repos/example/patched-kushion/releases/assets/104) printf 'self|de.kwoo.shion.retired|3|Retired 3|AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n' ;;
  repos/example/patched-kushion/releases/assets/105) printf 'self|com.example.self|4|Self 4|AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n' ;;
  repos/example/patched-kushion/releases/assets/102)
    if [ "${SELF_CONFLICT_MODE-0}" = 1 ]; then
      printf 'self|com.example.self|3|Self 3 old|AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n'
    else
      printf 'self|com.example.self|2|Self 2|AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n'
    fi
    ;;
  repos/example/patched-kushion/releases/assets/101) printf 'self|com.example.self|1|Self 1|AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n' ;;
  repos/upstream/app/releases/assets/205) printf 'external|org.example.external|5|External 5|BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB|arm64-v8a\n' ;;
  repos/upstream/app/releases/assets/207) printf 'external|org.example.external|5|External 5|BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB|armeabi-v7a\n' ;;
  repos/upstream/app/releases/assets/210) printf 'external|org.example.external|5|External 5|BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB|arm64-v8a,armeabi-v7a,x86,x86_64\n' ;;
  *) echo "unexpected endpoint: $endpoint" >&2; exit 2 ;;
esac
FAKE_GH

cat > "$tmp/bin/aapt" <<'FAKE_AAPT'
#!/usr/bin/env bash
set -euo pipefail
file=${3:?missing APK}
IFS='|' read -r _ package code version cert native < "$file"
printf "package: name='%s' versionCode='%s' versionName='%s'\n" "$package" "$code" "$version"
if [ -n "${native-}" ]; then
  IFS=',' read -r -a codes <<< "$native"
  printf 'native-code:'
  for code in "${codes[@]}"; do printf " '%s'" "$code"; done
  printf '\n'
fi
FAKE_AAPT

cat > "$tmp/bin/apksigner" <<'FAKE_APKSIGNER'
#!/usr/bin/env bash
set -euo pipefail
file=${3:?missing APK}
IFS='|' read -r _ package code version cert < "$file"
printf 'Signer #1 certificate SHA-256 digest: %s\n' "$cert"
FAKE_APKSIGNER
chmod +x "$tmp/bin/gh" "$tmp/bin/aapt" "$tmp/bin/apksigner"

cat > "$tmp/sources.toml" <<'TOML'
config-version = 1
[fdroid]
include-built-releases = true
version-limit = 2

[apps.self]
package-name = "com.example.self"
upstream-package = "com.example.upstream"
[apps.self.build]
build-mode = "apk"

[apps.external]
package-name = "org.example.external"

[apps.external.release]
repository = "upstream/app"
asset-patterns = ["external-*.apk"]
asset-exclude-patterns = ["*-legacy-*"]
version-limit = 1
certificates = ["BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"]

[apps.external.release.asset-native-codes]
"external-arm64.apk" = ["arm64-v8a"]
"external-armv7.apk" = ["armeabi-v7a"]
"external-universal.apk" = ["arm64-v8a", "armeabi-v7a", "x86", "x86_64"]
TOML

PATH="$tmp/bin:$PATH" \
GH_TOKEN=test-token \
GITHUB_REPOSITORY=example/patched-kushion \
FAKE_RELEASES_SELF="$tmp/releases-self.json" \
FAKE_RELEASES_EXTERNAL="$tmp/releases-external.json" \
FAKE_DOWNLOAD_LOG="$tmp/downloads.log" \
  python3 "$root/scripts/fdroid_sources.py" sync \
    --config "$tmp/sources.toml" \
    --repo-dir "$tmp/repo" \
    --provenance "$tmp/provenance.json" >/dev/null

mapfile -t apks < <(find "$tmp/repo" -maxdepth 1 -type f -name '*.apk' -printf '%f\n' | sort)
[ "${#apks[@]}" -eq 5 ]
printf '%s\n' "${apks[@]}" | grep -q '^com.example.self_2_'
printf '%s\n' "${apks[@]}" | grep -q '^com.example.self_3_'
printf '%s\n' "${apks[@]}" | grep -q '^org.example.external_5_arm64-v8a_'
printf '%s\n' "${apks[@]}" | grep -q '^org.example.external_5_armeabi-v7a_'
printf '%s\n' "${apks[@]}" | grep -q '^org.example.external_5_arm64-v8a-armeabi-v7a-x86-x86_64_'
! printf '%s\n' "${apks[@]}" | grep -q '_1_'

python3 - "$tmp/provenance.json" <<'PY'
import json
import sys

manifest = json.load(open(sys.argv[1], encoding="utf-8"))
assert manifest["schemaVersion"] == 4
assert len(manifest["packages"]) == 5
assert {row["assetId"] for row in manifest["packages"]} == {102, 103, 205, 207, 210}
external = [row for row in manifest["packages"] if row["source"] == "external"]
assert len(external) == 3
assert {tuple(row["nativeCodes"]) for row in external} == {
    ("arm64-v8a",),
    ("armeabi-v7a",),
    ("arm64-v8a", "armeabi-v7a", "x86", "x86_64"),
}
assert all(row["repository"] == "upstream/app" for row in external)
assert all(row["packageName"] == "org.example.external" for row in external)
assert all(row["certificateSha256"] == "B" * 64 for row in external)
PY

test "$(wc -l < "$tmp/downloads.log")" -eq 5

# A later self release can rebuild the same package/version/ABI with a new APK.
# Keep the newest successful self asset as the canonical F-Droid package.
cat > "$tmp/self-only.toml" <<'TOML'
config-version = 1
[fdroid]
include-built-releases = true
version-limit = 2

[apps.self]
package-name = "com.example.self"
upstream-package = "com.example.upstream"
[apps.self.build]
build-mode = "apk"
TOML

# The Update workflow passes just-published @self assets directly into F-Droid.
# They remain syncable even when the Releases list endpoint has not caught up yet.
cat > "$tmp/publication.json" <<'JSON'
{"schemaVersion":1,"repository":"example/patched-kushion","releaseTag":"4","assets":[
  {"target":"self","version":"4","arch":"universal","mode":"apk","assetId":105,"assetName":"self-morphe-v4-universal.apk","size":96},
  {"target":"self","version":"4","arch":"universal","mode":"apk","assetId":106,"assetName":"self-v4-large.apk","size":120,"fdroidEligibility":false,"fdroidDecision":"excluded-oversize","fdroidDecisionReason":"final APK size 120 bytes exceeds max-repo-asset-size=100","fdroidMaxRepoAssetSize":100,"apkComposition":{"categories":{"dex":{"compressedBytes":120}}}}
]}
JSON
mkdir -p "$tmp/direct-repo"
PATH="$tmp/bin:$PATH" \
GH_TOKEN=test-token \
GITHUB_REPOSITORY=example/patched-kushion \
FAKE_RELEASES_SELF="$tmp/releases-self.json" \
FAIL_SELF_LIST=1 \
  python3 "$root/scripts/fdroid_sources.py" sync \
    --config "$tmp/self-only.toml" \
    --repo-dir "$tmp/direct-repo" \
    --provenance "$tmp/direct-provenance.json" \
    --publication "$tmp/publication.json" >/dev/null
python3 - "$tmp/direct-provenance.json" <<'PY_DIRECT'
import json, sys
rows=json.load(open(sys.argv[1],encoding='utf-8'))['packages']
assert len(rows)==1, rows
assert rows[0]['assetId']==105, rows
assert rows[0]['versionCode']=='4', rows
assert rows[0]['releaseTag']=='4', rows
manifest=json.load(open(sys.argv[1],encoding='utf-8'))
assert manifest['schemaVersion']==4, manifest
assert len(manifest['publicationDiagnostics'])==1, manifest
assert manifest['publicationDiagnostics'][0]['assetName']=='self-v4-large.apk', manifest
PY_DIRECT

# Later scheduled syncs without a publication handoff retain the last explicit
# oversized publication decisions in provenance.
mkdir -p "$tmp/direct-repo-later"
PATH="$tmp/bin:$PATH" \
GH_TOKEN=test-token \
GITHUB_REPOSITORY=example/patched-kushion \
FAKE_RELEASES_SELF="$tmp/releases-self.json" \
  python3 "$root/scripts/fdroid_sources.py" sync \
    --config "$tmp/self-only.toml" \
    --repo-dir "$tmp/direct-repo-later" \
    --provenance "$tmp/direct-provenance.json" >/dev/null
python3 - "$tmp/direct-provenance.json" <<'PY_RETAIN'
import json, sys
manifest=json.load(open(sys.argv[1],encoding='utf-8'))
assert [row['assetName'] for row in manifest['publicationDiagnostics']] == ['self-v4-large.apk'], manifest
PY_RETAIN

# An oversized-only handoff still writes provenance without downloading or
# importing the excluded APK, even when the release listing is unavailable.
python3 - "$tmp/publication.json" "$tmp/oversized-only-publication.json" <<'PY_FILTER'
import json, sys
payload=json.load(open(sys.argv[1],encoding='utf-8'))
payload['assets']=[row for row in payload['assets'] if row.get('fdroidDecision')=='excluded-oversize']
json.dump(payload,open(sys.argv[2],'w',encoding='utf-8'))
PY_FILTER
mkdir -p "$tmp/oversized-only-repo"
PATH="$tmp/bin:$PATH" \
GH_TOKEN=test-token \
GITHUB_REPOSITORY=example/patched-kushion \
FAKE_RELEASES_SELF="$tmp/releases-self.json" \
FAIL_SELF_LIST=1 \
  python3 "$root/scripts/fdroid_sources.py" sync \
    --config "$tmp/self-only.toml" \
    --repo-dir "$tmp/oversized-only-repo" \
    --provenance "$tmp/oversized-only-provenance.json" \
    --publication "$tmp/oversized-only-publication.json" >/dev/null
python3 - "$tmp/oversized-only-provenance.json" <<'PY_OVERSIZE_ONLY'
import json, sys
manifest=json.load(open(sys.argv[1],encoding='utf-8'))
assert manifest['packages']==[], manifest
assert [row['assetName'] for row in manifest['publicationDiagnostics']]==['self-v4-large.apk'], manifest
PY_OVERSIZE_ONLY

mkdir -p "$tmp/self-conflict-repo"
PATH="$tmp/bin:$PATH" \
GH_TOKEN=test-token \
GITHUB_REPOSITORY=example/patched-kushion \
FAKE_RELEASES_SELF="$tmp/releases-self.json" \
FAKE_RELEASES_EXTERNAL="$tmp/releases-external.json" \
SELF_CONFLICT_MODE=1 \
  python3 "$root/scripts/fdroid_sources.py" sync \
    --config "$tmp/self-only.toml" \
    --repo-dir "$tmp/self-conflict-repo" \
    --provenance "$tmp/self-conflict-provenance.json" >/dev/null
python3 - "$tmp/self-conflict-provenance.json" <<'PY_CHECK'
import json, sys
manifest = json.load(open(sys.argv[1], encoding="utf-8"))
rows = [row for row in manifest["packages"] if row["source"] == "patched-kushion"]
assert {row["assetId"] for row in rows} == {101, 103}, rows
PY_CHECK
test "$(find "$tmp/self-conflict-repo" -maxdepth 1 -type f -name '*.apk' | wc -l)" -eq 2

# An unchanged release listing must reuse APKs from the existing fdroid branch.
# Release metadata is still queried, but binary download endpoints must not run.
PATH="$tmp/bin:$PATH" \
GH_TOKEN=test-token \
GITHUB_REPOSITORY=example/patched-kushion \
FAKE_RELEASES_SELF="$tmp/releases-self.json" \
FAKE_RELEASES_EXTERNAL="$tmp/releases-external.json" \
FAKE_DOWNLOAD_LOG="$tmp/downloads.log" \
FAIL_DOWNLOADS=1 \
  python3 "$root/scripts/fdroid_sources.py" sync \
    --config "$tmp/sources.toml" \
    --repo-dir "$tmp/repo" \
    --provenance "$tmp/provenance.json" >/dev/null

test "$(wc -l < "$tmp/downloads.log")" -eq 5

# Replacing a release asset creates a new GitHub asset ID. Even when its name
# is unchanged, the old branch copy must not be accepted as that new asset.
sed 's/"id": 205/"id": 208/' \
  "$tmp/releases-external.json" > "$tmp/releases-external-replaced.json"
before_replacement=$(find "$tmp/repo" -maxdepth 1 -type f -name '*.apk' -print0 | sort -z | xargs -0 sha256sum | sha256sum)
if PATH="$tmp/bin:$PATH" \
  GH_TOKEN=test-token \
  GITHUB_REPOSITORY=example/patched-kushion \
  FAKE_RELEASES_SELF="$tmp/releases-self.json" \
  FAKE_RELEASES_EXTERNAL="$tmp/releases-external-replaced.json" \
  FAKE_DOWNLOAD_LOG="$tmp/replacement-downloads.log" \
  FAIL_DOWNLOADS=1 \
    python3 "$root/scripts/fdroid_sources.py" sync \
      --config "$tmp/sources.toml" \
      --repo-dir "$tmp/repo" \
      --provenance "$tmp/provenance.json" >/dev/null 2>&1; then
  echo "replacement asset unexpectedly reused the previous asset ID" >&2
  exit 1
fi
after_replacement=$(find "$tmp/repo" -maxdepth 1 -type f -name '*.apk' -print0 | sort -z | xargs -0 sha256sum | sha256sum)
[ "$before_replacement" = "$after_replacement" ]
test "$(wc -l < "$tmp/replacement-downloads.log")" -eq 1

# A damaged cached APK is not trusted: only that immutable asset is fetched
# again, while the other four APKs continue to be reused.
damaged=$(find "$tmp/repo" -maxdepth 1 -type f -name 'org.example.external_5_arm64-v8a_*.apk')
test -n "$damaged"
printf 'damaged cache entry\n' > "$damaged"
PATH="$tmp/bin:$PATH" \
GH_TOKEN=test-token \
GITHUB_REPOSITORY=example/patched-kushion \
FAKE_RELEASES_SELF="$tmp/releases-self.json" \
FAKE_RELEASES_EXTERNAL="$tmp/releases-external.json" \
FAKE_DOWNLOAD_LOG="$tmp/downloads.log" \
  python3 "$root/scripts/fdroid_sources.py" sync \
    --config "$tmp/sources.toml" \
    --repo-dir "$tmp/repo" \
    --provenance "$tmp/provenance.json" >/dev/null

test "$(wc -l < "$tmp/downloads.log")" -eq 6
grep -q '^external|' "$damaged"

cp "$tmp/sources.toml" "$tmp/bad-sources.toml"
sed -i 's/BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB/DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD/' "$tmp/bad-sources.toml"
before=$(find "$tmp/repo" -maxdepth 1 -type f -name '*.apk' -print0 | sort -z | xargs -0 sha256sum | sha256sum)
expect_failure_matching \
  'reject an external F-Droid APK whose signer changed' 1 \
  'signer changed' \
  env PATH="$tmp/bin:$PATH" \
    GH_TOKEN=test-token \
    GITHUB_REPOSITORY=example/patched-kushion \
    FAKE_RELEASES_SELF="$tmp/releases-self.json" \
    FAKE_RELEASES_EXTERNAL="$tmp/releases-external.json" \
    FAKE_DOWNLOAD_LOG="$tmp/downloads.log" \
    FAIL_DOWNLOADS=1 \
    python3 "$root/scripts/fdroid_sources.py" sync \
      --config "$tmp/bad-sources.toml" \
      --repo-dir "$tmp/repo" \
      --provenance "$tmp/provenance.json"
after=$(find "$tmp/repo" -maxdepth 1 -type f -name '*.apk' -print0 | sort -z | xargs -0 sha256sum | sha256sum)
[ "$before" = "$after" ]
test "$(wc -l < "$tmp/downloads.log")" -eq 6

# Asset filenames are not trusted as ABI declarations.
cp "$tmp/sources.toml" "$tmp/bad-abi-sources.toml"
sed -i 's/"external-arm64.apk" = \["arm64-v8a"\]/"external-arm64.apk" = ["x86_64"]/' "$tmp/bad-abi-sources.toml"
expect_failure_matching \
  'reject an external F-Droid APK whose declared ABI does not match the APK' 1 \
  'nativeCodes=.*expected' \
  env PATH="$tmp/bin:$PATH" \
    GH_TOKEN=test-token \
    GITHUB_REPOSITORY=example/patched-kushion \
    FAKE_RELEASES_SELF="$tmp/releases-self.json" \
    FAKE_RELEASES_EXTERNAL="$tmp/releases-external.json" \
    FAKE_DOWNLOAD_LOG="$tmp/downloads.log" \
    FAIL_DOWNLOADS=1 \
    python3 "$root/scripts/fdroid_sources.py" sync \
      --config "$tmp/bad-abi-sources.toml" \
      --repo-dir "$tmp/repo" \
      --provenance "$tmp/provenance.json"

echo "fdroid multi-source sync test passed"
