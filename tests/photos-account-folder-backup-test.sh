#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
fixtures=tests/fixtures/photos-account-backup
src=kushion-patches/extensions/photos-account-backup/src/main/java/de/kwoo/shion/extension/photos/AccountScopedFolders.java
for profile in 7.99 8.3 8.4-arm64; do
  generated="$tmp/$profile"
  python3 "$fixtures/generate-binding-fixture.py" "$profile" "$generated"
  javac -d "$generated" "$fixtures"/android/content/*.java "$fixtures"/android/util/*.java \
    "$src" "$generated/NativeBindings.java" "$fixtures"/PhotosAccountBackupBridgeTest.java
  java -cp "$generated" PhotosAccountBackupBridgeTest
done
