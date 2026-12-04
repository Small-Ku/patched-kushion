#!/usr/bin/env bash

set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"

cat > "$tmp/releases.json" <<'JSON'
[
  {
    "tag_name": "v2",
    "name": "Version 2",
    "published_at": "2026-08-07T00:00:00Z",
    "draft": false,
    "prerelease": false,
    "assets": [
      {"id": 202, "name": "app.apk", "browser_download_url": "https://example/app.apk"}
    ]
  }
]
JSON

cat > "$tmp/self-releases.json" <<'JSON'
[
  {
    "tag_name": "10",
    "name": "Release",
    "published_at": "2026-08-07T00:00:00Z",
    "draft": false,
    "prerelease": false,
    "assets": [
      {"id": 101, "name": "self-morphe-v10-universal.apk", "browser_download_url": "https://example/self-morphe-v10-universal.apk"}
    ]
  }
]
JSON

cat > "$tmp/bin/gh" <<'FAKE_GH'
#!/usr/bin/env bash
set -euo pipefail
[ "$1" = api ] || { echo "unexpected fake gh invocation: $*" >&2; exit 2; }
shift
case "$1" in
  repos/example/patched-kushion/releases\?*) cat "$FAKE_SELF_RELEASES" ;;
  repos/upstream/app/releases\?*) cat "$FAKE_RELEASES" ;;
  *) echo "unexpected endpoint: $1" >&2; exit 2 ;;
esac
FAKE_GH
chmod +x "$tmp/bin/gh"

cat > "$tmp/sources.toml" <<'TOML'
config-version = 1
[fdroid]
include-built-releases = true
version-limit = 3

[apps.self]
package-name = "com.example.self"
upstream-package = "com.example.upstream"
[apps.self.build]
build-mode = "apk"

[apps.external]
package-name = "org.example.app"

[apps.external.release]
repository = "upstream/app"
asset-patterns = ["*.apk"]
version-limit = 1
certificates = ["AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"]
TOML

cat > "$tmp/provenance.json" <<'JSON'
{
  "schemaVersion": 2,
  "packages": [
    {
      "source": "patched-kushion",
      "repository": "example/patched-kushion",
      "assetId": 101
    },
    {
      "source": "external",
      "repository": "upstream/app",
      "assetId": 202
    }
  ]
}
JSON

PATH="$tmp/bin:$PATH" FAKE_RELEASES="$tmp/releases.json" FAKE_SELF_RELEASES="$tmp/self-releases.json" GITHUB_REPOSITORY=example/patched-kushion python3 - "$root" "$tmp/sources.toml" "$tmp/provenance.json" <<'PY_DIGEST'
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "scripts"))
import fdroid_sources as f
config = f.load_config(Path(sys.argv[2]))
path = Path(sys.argv[3])
manifest = json.loads(path.read_text())
limit = config.get("max-repo-asset-size")
manifest["selectionDigests"] = {
    source["name"]: f.selection_digest(source, f.matching_assets(source, max_repo_asset_size=limit), limit)
    for source in config["source"]
}
path.write_text(json.dumps(manifest))
PY_DIGEST

unchanged=$(PATH="$tmp/bin:$PATH" FAKE_RELEASES="$tmp/releases.json" FAKE_SELF_RELEASES="$tmp/self-releases.json" \
  GITHUB_REPOSITORY=example/patched-kushion \
  python3 "$root/scripts/fdroid_sources.py" check \
    --config "$tmp/sources.toml" --provenance "$tmp/provenance.json")
grep -q '^changed=0$' <<<"$unchanged"

sed 's/"id": 202/"id": 203/' "$tmp/releases.json" > "$tmp/releases-new.json"
changed=$(PATH="$tmp/bin:$PATH" FAKE_RELEASES="$tmp/releases-new.json" FAKE_SELF_RELEASES="$tmp/self-releases.json" \
  GITHUB_REPOSITORY=example/patched-kushion \
  python3 "$root/scripts/fdroid_sources.py" check \
    --config "$tmp/sources.toml" --provenance "$tmp/provenance.json")
grep -q '^changed=1$' <<<"$changed"
grep -q 'retention policy changed: external' <<<"$changed"


sed 's/"id": 101/"id": 102/' "$tmp/self-releases.json" > "$tmp/self-releases-new.json"
self_changed=$(PATH="$tmp/bin:$PATH" FAKE_RELEASES="$tmp/releases.json" FAKE_SELF_RELEASES="$tmp/self-releases-new.json" \
  GITHUB_REPOSITORY=example/patched-kushion \
  python3 "$root/scripts/fdroid_sources.py" check \
    --config "$tmp/sources.toml" --provenance "$tmp/provenance.json")
grep -q '^changed=1$' <<<"$self_changed"
grep -q 'retention policy changed: patched-kushion' <<<"$self_changed"

missing=$(PATH="$tmp/bin:$PATH" FAKE_RELEASES="$tmp/releases.json" FAKE_SELF_RELEASES="$tmp/self-releases.json" \
  GITHUB_REPOSITORY=example/patched-kushion \
  python3 "$root/scripts/fdroid_sources.py" check \
    --config "$tmp/sources.toml" --provenance "$tmp/missing.json")
grep -q '^changed=1$' <<<"$missing"

echo "fdroid release-app watch test passed"
