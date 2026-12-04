#!/usr/bin/env bash
set -euo pipefail

site=$1
previous=$2
ref=refs/heads/fdroid

git -C "$site" add --all
tree=$(git -C "$site" write-tree)

# A shallow fetch hides ancestry from rev-list. Inspect the raw commit header
# so the first run also replaces an unchanged legacy multi-commit history.
if [ -n "$previous" ]; then
  old_tree=$(git -C "$site" rev-parse "$previous^{tree}")
  parents=$(git -C "$site" cat-file commit "$previous" | sed -n '/^$/,$d; /^parent /p')
  if [ "$tree" = "$old_tree" ] && [ -z "$parents" ]; then
    git -C "$site" push --force-with-lease="$ref:$previous" origin "$previous:$ref"
    echo "F-Droid repository is already current"
    exit 0
  fi
fi

# Publish the verified index as a root commit, without disturbing the worktree.
# The explicit lease protects the exact snapshot used to prepare this tree.
commit=$(git -C "$site" commit-tree "$tree" -m "Update F-Droid repository")
git -C "$site" push --force-with-lease="$ref:$previous" origin "$commit:$ref"
