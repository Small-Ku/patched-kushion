#!/usr/bin/env bash

set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
cd "$repo"

# shellcheck disable=SC1091
source utils.sh

notice=$(patch_notice_file MorpheApp/morphe-patches)
test "$notice" = "$repo/NOTICE"
test -s "$notice"
test "$(patch_notice_archive_name MorpheApp/morphe-patches)" = MORPHE_NOTICE.txt
if patch_notice_file RookieEnough/De-Vanced >/dev/null 2>&1; then
  echo >&2 "De-Vanced unexpectedly inherited the Morphe notice"
  exit 1
fi

# Exercise archive placement. Final signing happens after all APK mutations.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
TEMP_DIR="$tmp"
printf 'payload\n' > "$tmp/payload.txt"
(
  cd "$tmp"
  zip -q unsigned.apk payload.txt
)
embed_patch_notice_in_apk "$tmp/unsigned.apk" MorpheApp/morphe-patches
unzip -p "$tmp/unsigned.apk" assets/patched-kushion/notices/MORPHE_NOTICE.txt > "$tmp/embedded-notice"
cmp NOTICE "$tmp/embedded-notice"

embed_patch_notice_in_apk "$tmp/unsigned.apk" in-repo
unzip -p "$tmp/unsigned.apk" assets/patched-kushion/notices/KUSHION_PATCHES_NOTICE.txt > "$tmp/own-notice"
cmp kushion-patches/NOTICE "$tmp/own-notice"

mkdir "$tmp/module"
copy_patch_notice_to_module MorpheApp/morphe-patches "$tmp/module"
cmp NOTICE "$tmp/module/MORPHE_NOTICE.txt"
copy_patch_notice_to_module in-repo "$tmp/module"
cmp kushion-patches/NOTICE "$tmp/module/KUSHION_PATCHES_NOTICE.txt"

echo "patch notice test passed"
