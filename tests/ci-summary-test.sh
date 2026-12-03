#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/sources/source-one" "$tmp/sources/source-two" "$tmp/results/result-one" "$tmp/release"

cat > "$tmp/plan.json" <<'JSON'
{
  "schemaVersion": 1,
  "releaseTag": "42",
  "generation": "feedfacecafebeef",
  "availability": [
    {"target":"KnitPhotos","versionCandidates":["7.89"],"archPolicy":"auto","availableArches":["universal","arm64-v8a"],"optionalArches":["arm64-v8a"]}
  ],
  "matrix": [{"target":"KnitPhotos","version":"7.89"}],
  "desired": [
    {"key":"knitphotos--universal--apk","target":"KnitPhotos","version":"7.89","arch":"universal","mode":"apk","optional":false,"satisfied":false},
    {"key":"knitphotos--arm64-v8a--apk","target":"KnitPhotos","version":"7.89","arch":"arm64-v8a","mode":"apk","optional":true,"satisfied":false}
  ]
}
JSON
cat > "$tmp/sources/source-one/source-status.json" <<'JSON'
{"schemaVersion":1,"target":"KnitPhotos","version":"7.89","compatibility":"declared","traversalIndex":0,"ready":false,"acquisitionOutcome":"failed","exitCode":"1","category":"wrong-abi","reason":"apkpure: payload can derive arm-v7a, not universal","diagnostics":{"failureClass":"source","providerAttempts":[{"provider":"apkpure","arch":"universal","status":"rejected","category":"wrong-abi","reason":"payload can derive arm-v7a, not universal"}]}}
JSON
cat > "$tmp/sources/source-two/source-status.json" <<'JSON'
{"schemaVersion":1,"target":"KnitPhotos","version":"7.90","compatibility":"forward-probe","traversalIndex":1,"ready":true,"acquisitionOutcome":"success","exitCode":"0"}
JSON
cat > "$tmp/results/result-one/result.json" <<'JSON'
{"schemaVersion":1,"status":"failed","failed":true,"stage":"patch","category":"patch-incompatible","failureClass":"compatibility","reason":"fingerprint LoginExperimentFingerprint not found","compatibility":"forward-probe","traversalIndex":1,"key":"knitphotos--universal--apk--7.90","variantKey":"knitphotos--universal--apk","target":"KnitPhotos","version":"7.90","arch":"universal","mode":"apk"}
JSON
cat > "$tmp/release/publication-status.json" <<'JSON'
{"schemaVersion":1,"releaseTag":"42","complete":false,"pending":["knitphotos--universal--apk"],"pendingDetails":[{"key":"knitphotos--universal--apk","target":"KnitPhotos","version":"7.89","arch":"universal","mode":"apk","category":"patch-incompatible","reason":"candidate 7.90 (forward-probe): fingerprint LoginExperimentFingerprint not found","attemptedVersion":"7.90","attemptedCompatibility":"forward-probe"}]}
JSON
cat > "$tmp/release/published-assets.json" <<'JSON'
{"schemaVersion":1,"assets":[{"target":"KnitPhotos","version":"7.89","arch":"arm64-v8a","mode":"apk","assetName":"knitphotos-arm64.apk","size":85932428},{"target":"KnitPhotos","version":"7.89","arch":"universal","mode":"apk","assetName":"knitphotos-universal.apk","size":120,"fdroidDecision":"excluded-oversize","fdroidDecisionReason":"final APK size 120 bytes exceeds max-repo-asset-size=100","apkComposition":{"containerBytes":10,"categories":{"nativeLibraries":{"compressedBytes":60,"uncompressedBytes":80,"entryCount":2,"percentOfCompressedPayload":50.0},"dex":{"compressedBytes":40,"uncompressedBytes":50,"entryCount":1,"percentOfCompressedPayload":33.33}}}}]}
JSON
cat > "$tmp/before.json" <<'JSON'
{"schemaVersion":1,"packages":[]}
JSON
cat > "$tmp/after.json" <<'JSON'
{"schemaVersion":1,"packages":[{"source":"github","repository":"Small-Ku/patched-kushion","assetId":123,"packageName":"de.kwoo.shion.photos","versionName":"7.89","nativeCodes":["arm64-v8a"],"assetName":"knitphotos-arm64.apk","assetSize":85932428}]}
JSON

python3 scripts/ci_summary.py plan --plan "$tmp/plan.json" --no-github-summary > "$tmp/plan.md"
python3 scripts/ci_summary.py source --status "$tmp/sources/source-one/source-status.json" --no-github-summary > "$tmp/source.md"
python3 scripts/ci_summary.py variant --result "$tmp/results/result-one/result.json" --no-github-summary > "$tmp/variant.md"
python3 scripts/ci_summary.py release --plan "$tmp/plan.json" --status "$tmp/release/publication-status.json" --assets "$tmp/release/published-assets.json" --no-github-summary > "$tmp/release.md"
python3 scripts/ci_summary.py fdroid --before "$tmp/before.json" --after "$tmp/after.json" --json "$tmp/fdroid.json" --no-github-summary > "$tmp/fdroid.md"
python3 scripts/ci_summary.py pipeline \
  --plan "$tmp/plan.json" \
  --source-root "$tmp/sources" \
  --result-root "$tmp/results" \
  --publication-status "$tmp/release/publication-status.json" \
  --published-assets "$tmp/release/published-assets.json" \
  --fdroid-summary "$tmp/fdroid.json" \
  --plan-result success \
  --build-result success \
  --release-result success \
  --fdroid-check-result success \
  --fdroid-result success \
  --fdroid-changed 1 \
  --json "$tmp/pipeline.json" \
  --no-github-summary > "$tmp/pipeline.md"

grep -Fq 'Build plan' "$tmp/plan.md"
grep -Fq 'acquisition exit' "$tmp/source.md"
grep -Fq 'fingerprint LoginExperimentFingerprint not found' "$tmp/variant.md"
grep -Fq 'Pending required variants' "$tmp/release.md"
grep -Fq 'knitphotos-arm64.apk' "$tmp/release.md"
grep -Fq 'Oversized APK composition' "$tmp/release.md"
grep -Fq 'nativeLibraries' "$tmp/release.md"
grep -Fq 'de.kwoo.shion.photos' "$tmp/fdroid.md"
grep -Fq 'Publication needs attention.' "$tmp/pipeline.md"
grep -Fq '7.90' "$tmp/pipeline.md"
grep -Fq 'Candidate attempts for pending requirements' "$tmp/pipeline.md"
grep -Fq 'apkpure:wrong-abi' "$tmp/pipeline.md"
grep -Fq 'patch-incompatible' "$tmp/pipeline.md"
jq -e '.ok == false and .jobResults.plan == "success" and .variantCounts.pending == 1 and ((.fdroid.added | length) == 1) and (.pendingAttempts | length) == 2 and any(.pendingAttempts[]; .version == "7.89" and .stage == "source" and .category == "wrong-abi") and any(.pendingAttempts[]; .version == "7.90" and .stage == "patch" and .category == "patch-incompatible")' "$tmp/pipeline.json" >/dev/null

python3 scripts/write-variant-failure.py \
  --variant-json '{"key":"fixture--arm64-v8a--apk","resultKey":"fixture-result","mode":"apk","inputId":"input-1"}' \
  --target Fixture \
  --arch arm64-v8a \
  --version 1.0 \
  --status-file "$tmp/results/result-one/result.json" \
  --output-dir "$tmp/failure-result"
jq -e '.status == "failed" and .failed == true and .variantKey == "fixture--arm64-v8a--apk" and .reason == "fingerprint LoginExperimentFingerprint not found" and .stage == "patch" and .category == "patch-incompatible"' "$tmp/failure-result/result.json" >/dev/null

echo '[PASS] CI summaries expose stage outcomes, pending reasons, release assets, and F-Droid deltas'
