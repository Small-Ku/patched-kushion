#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1

remote="$scratch/remote.git"
site="$scratch/site"
git init -q --bare "$remote"
git init -q "$site"
git -C "$site" config user.name Test
git -C "$site" config user.email test@example.invalid
git -C "$site" remote add origin "$remote"
publish() { bash "$root/scripts/publish-fdroid-snapshot.sh" "$site" "$1"; }
head_oid() { git --git-dir="$remote" rev-parse refs/heads/fdroid; }
assert_root() {
  test "$(git --git-dir="$remote" rev-list --count refs/heads/fdroid)" = 1
  test "$(git --git-dir="$remote" rev-parse refs/heads/fdroid^{tree})" = "$(git -C "$site" write-tree)"
}

# Initial publication must work when the remote ref does not exist.
printf 'apk bytes' > "$site/app.apk"
printf 'index' > "$site/index"
publish ""
first=$(head_oid)
assert_root

# A competing writer must not be overwritten, including on initial creation.
printf 'changed index' > "$site/index"
if publish ""; then echo >&2 "Empty lease unexpectedly succeeded"; exit 1; fi
test "$(head_oid)" = "$first"
publish "$first"
second=$(head_oid)
test "$second" != "$first"
assert_root
publish "$second"
test "$(head_oid)" = "$second"

# An unchanged stale snapshot is also rejected.
printf 'index' > "$site/index"
if publish "$first"; then echo >&2 "Stale unchanged snapshot unexpectedly succeeded"; exit 1; fi
test "$(head_oid)" = "$second"
printf 'changed index' > "$site/index"
printf 'new apk bytes' > "$site/app.apk"
if publish "$first"; then echo >&2 "Stale lease unexpectedly succeeded"; exit 1; fi
test "$(head_oid)" = "$second"

# Simulate the existing append-only branch and the workflow's shallow fetch.
printf 'apk bytes' > "$site/app.apk"
git -C "$site" add --all
git -C "$site" checkout --detach "$second"
printf 'legacy index' > "$site/index"
git -C "$site" add --all
git -C "$site" commit -qm legacy
git -C "$site" push origin HEAD:refs/heads/fdroid
legacy=$(head_oid)
site="$scratch/shallow"
git init -q "$site"
git -C "$site" config user.name Test
git -C "$site" config user.email test@example.invalid
git -C "$site" remote add origin "$remote"
git -C "$site" fetch --depth=1 origin refs/heads/fdroid
git -C "$site" checkout --detach FETCH_HEAD
test "$(git -C "$site" rev-list --count HEAD)" = 1
publish "$legacy"
test "$(head_oid)" != "$legacy"
assert_root
echo '[PASS] F-Droid snapshot publication and lease checks'
