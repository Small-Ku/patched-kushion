#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
base=tests/fixtures/photos-account-backup
src=kushion-patches/extensions/photos-account-backup/src/main/java/de/kwoo/shion/extension/photos/BackupAccountFollower.java
folders_src=kushion-patches/extensions/photos-account-backup/src/main/java/de/kwoo/shion/extension/photos/AccountScopedFolders.java
for profile in 7.99 8.3 8.4-arm64; do
  generated="$tmp/$profile"
  python3 "$base/generate-binding-fixture.py" "$profile" "$generated"
  javac -d "$generated" \
    "$base"/android/content/*.java "$base"/android/util/*.java "$base"/android/widget/*.java \
    "$generated/NativeBackupFakes.java" "$generated/BackupAccountFollowerTest.java" \
    "$generated/NativeBindings.java" "$src" "$folders_src"
  java -cp "$generated" BackupAccountFollowerTest
done
