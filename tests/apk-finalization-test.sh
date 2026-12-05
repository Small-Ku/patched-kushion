#!/usr/bin/env bash

set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
cd "$repo"

# shellcheck disable=SC1091
source utils.sh

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
TEMP_DIR="$tmp"
printf 'payload\n' > "$tmp/input.apk"

cat > "$tmp/zipalign" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf 'zipalign' >> "$FINALIZE_LOG"
printf ' %q' "$@" >> "$FINALIZE_LOG"
printf '\n' >> "$FINALIZE_LOG"
if [ "$1" = -c ]; then
  exit 0
fi
cp -f "${@: -2:1}" "${@: -1}"
if [ "${GROW_ALIGNED_OPTIMIZED:-false}" = true ] && [[ "${@: -2:1}" == *apk-optimized.* ]]; then
  printf 'alignment padding that exceeds the saved bytes\n' >> "${@: -1}"
fi
SH
chmod +x "$tmp/zipalign"
ZIPALIGN="$tmp/zipalign"
export ZIPALIGN
FINALIZE_LOG="$tmp/finalize.log"
export FINALIZE_LOG

resolve_aapt2() { printf "%s\\n" "$tmp/aapt2"; }

optimize_zip() {
  printf 'optimize %s %s\n' "$1" "$2" >> "$FINALIZE_LOG"
  cp -f "$1" "$2"
}
sign_apk() {
  printf 'sign %s %s\n' "$1" "$2" >> "$FINALIZE_LOG"
  cp -f "$1" "$2"
}
verify_apk_signature() {
  printf 'verify %s\n' "$1" >> "$FINALIZE_LOG"
}

# Default dev skips both the optimizer and aapt2, retaining signing and alignment.
unset PACKAGING_PROFILE
finalize_apk "$tmp/input.apk" "$tmp/output.apk"
cmp "$tmp/input.apk" "$tmp/output.apk"
mapfile -t log < "$FINALIZE_LOG"
[ "${#log[@]}" -eq 4 ]
[[ "${log[0]}" == zipalign\ -P\ 16\ -f\ 4\ * ]]
[[ "${log[1]}" == sign\ * ]]
[[ "${log[2]}" == verify\ * ]]
[[ "${log[3]}" == zipalign\ -c\ -P\ 16\ 4\ * ]]
printf 'module\n' > "$tmp/module.zip"
finalize_module_zip "$tmp/module.zip" "$tmp/module-dev.zip"
[ ! -e "$tmp/module.zip" ]
[ "$(cat "$tmp/module-dev.zip")" = module ]
if PACKAGING_PROFILE=invalid finalize_apk "$tmp/input.apk" "$tmp/invalid.apk"; then
  echo "Invalid profile accepted" >&2
  exit 1
fi
[ ! -e "$tmp/invalid.apk" ]
if OS=Android PACKAGING_PROFILE=release packaging_profile; then
  echo "Unsupported Termux release accepted" >&2
  exit 1
fi

export PACKAGING_PROFILE=release
: > "$FINALIZE_LOG"
printf 'module\n' > "$tmp/module.zip"
finalize_module_zip "$tmp/module.zip" "$tmp/module-release.zip"
cmp "$tmp/module.zip" "$tmp/module-release.zip"
grep -q '^optimize ' "$FINALIZE_LOG"
: > "$FINALIZE_LOG"
finalize_apk "$tmp/input.apk" "$tmp/output.apk"
cmp "$tmp/input.apk" "$tmp/output.apk"

mapfile -t log < "$FINALIZE_LOG"
[ "${#log[@]}" -eq 6 ]
[[ "${log[0]}" == optimize\ * ]]
[[ "${log[1]}" == zipalign\ -P\ 16\ -f\ 4\ * ]]
[[ "${log[2]}" == optimize\ *apk-optimized.*apk-native.* ]]
[[ "${log[3]}" == sign\ * ]]
[[ "${log[4]}" == verify\ * ]]
[[ "${log[5]}" == zipalign\ -c\ -P\ 16\ 4\ * ]]

# Optional native compression must keep the ordinary optimized APK on error
# or if it grows after alignment. A smaller candidate wins before signing.
optimize_zip() {
  if [ "${3:-}" = --native-only ]; then
    case "${NATIVE_CASE:-smaller}" in
      fail) return 1 ;;
      grow) printf 'native result larger than ordinary result\n' > "$2" ;;
      *) printf 'n\n' > "$2" ;;
    esac
  else
    printf 'ordinary\n' > "$2"
  fi
}
for native_case in fail grow smaller; do
  NATIVE_CASE=$native_case finalize_apk "$tmp/input.apk" "$tmp/output.apk"
  if [ "$native_case" = smaller ]; then
    [ "$(cat "$tmp/output.apk")" = n ]
  else
    [ "$(cat "$tmp/output.apk")" = payload ]
  fi
done

# Even if the encoder saves bytes, alignment can consume the gain.
optimize_zip() {
  printf 'tiny\n' > "$2"
}
export GROW_ALIGNED_OPTIMIZED=true
finalize_apk "$tmp/input.apk" "$tmp/output.apk"
cmp "$tmp/input.apk" "$tmp/output.apk"
unset GROW_ALIGNED_OPTIMIZED
# Optimization failures must not invoke the signer or publish output.
optimize_zip() { return 1; }
rm -f "$tmp/output.apk"
if finalize_apk "$tmp/input.apk" "$tmp/output.apk"; then
  echo "Failed optimizer accepted" >&2
  exit 1
fi
[ ! -e "$tmp/output.apk" ]

mkdir -p "$tmp/sdk/build-tools/35.0.0" "$tmp/sdk/build-tools/36.0.0"
printf '#!/bin/sh\n' > "$tmp/sdk/build-tools/35.0.0/zipalign"
printf '#!/bin/sh\n' > "$tmp/sdk/build-tools/36.0.0/zipalign"
chmod +x "$tmp/sdk/build-tools/35.0.0/zipalign" "$tmp/sdk/build-tools/36.0.0/zipalign"
unset ZIPALIGN
resolved=$(PATH=/usr/bin:/bin ANDROID_HOME="$tmp/sdk" ANDROID_SDK_ROOT= HOME="$tmp/home" resolve_zipalign)
[ "$resolved" = "$tmp/sdk/build-tools/36.0.0/zipalign" ]

printf '#!/bin/sh\n' > "$tmp/sdk/build-tools/35.0.0/apksigner"
printf '#!/bin/sh\n' > "$tmp/sdk/build-tools/36.0.0/apksigner"
chmod +x "$tmp/sdk/build-tools/35.0.0/apksigner" "$tmp/sdk/build-tools/36.0.0/apksigner"
unset APKSIGNER
resolved=$(PATH=/usr/bin:/bin ANDROID_HOME="$tmp/sdk" ANDROID_SDK_ROOT= HOME="$tmp/home" resolve_apksigner)
[ "$resolved" = "$tmp/sdk/build-tools/36.0.0/apksigner" ]

# CI exports both finalization tools from the exact selected Build Tools version,
# preventing PATH from mixing zipalign and apksigner releases.
for tool in aapt aapt2; do
  printf '#!/bin/sh\n' > "$tmp/sdk/build-tools/36.0.0/$tool"
  chmod +x "$tmp/sdk/build-tools/36.0.0/$tool"
done
: > "$tmp/github-env"
: > "$tmp/github-path"
ANDROID_SDK_ROOT="$tmp/sdk" GITHUB_ENV="$tmp/github-env" GITHUB_PATH="$tmp/github-path" \
  scripts/ensure-android-build-tools.sh 36.0.0 >/dev/null
grep -Fx "ZIPALIGN=$tmp/sdk/build-tools/36.0.0/zipalign" "$tmp/github-env" >/dev/null
grep -Fx "APKSIGNER=$tmp/sdk/build-tools/36.0.0/apksigner" "$tmp/github-env" >/dev/null

echo "apk finalization test passed"
