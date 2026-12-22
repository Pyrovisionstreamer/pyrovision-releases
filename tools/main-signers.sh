#!/bin/bash
# main-signers.sh DEST: write this repo's allowed_signers as it is NOW on branch main to DEST.
#
# Why not the checkout's copy (review 6 M2, confirmed): actions/checkout with no ref checks out
# the run's GITHUB_SHA, and a re-run keeps the original run's GITHUB_SHA (GitHub, "Re-running
# workflows and jobs"). So the checkout's allowed_signers is the list as it was when the run
# first started, and a key you have since removed would still pass in a re-run for 30 days.
# This reads main's current head instead (a public repo: no token), and only when the run's
# own commit is an ancestor of it: the list read is main's newest, never one from a ref the
# run did not start on. Sends no token (an anonymous fetch of a public repo), also in publish.yml's
# jobs that hold the R2 secrets.
set -euo pipefail
dest=${1:?usage: main-signers.sh DEST}
: "${GITHUB_REPOSITORY:?}" "${GITHUB_SHA:?}"
[[ $GITHUB_SHA =~ ^[0-9a-f]{40}$|^[0-9a-f]{64}$ ]] || { echo "::error::GITHUB_SHA is not a commit id"; exit 1; }
d=$(mktemp -d)
git init -q "$d"
git -C "$d" fetch -q --no-tags "https://github.com/$GITHUB_REPOSITORY" "refs/heads/main:refs/remotes/o/main"
head=$(git -C "$d" rev-parse refs/remotes/o/main)
if ! git -C "$d" merge-base --is-ancestor "$GITHUB_SHA" "$head" 2>/dev/null; then
  echo "::error::this run's commit ${GITHUB_SHA:0:12} is not on main as it is now (${head:0:12}): allowed_signers not read"
  exit 1
fi
mode=$(git -C "$d" ls-tree "$head" -- allowed_signers | cut -d' ' -f1)
[[ $mode == 100644 ]] || { echo "::error::allowed_signers on main is not a regular file (mode ${mode:-none})"; exit 1; }
git -C "$d" cat-file blob "$head:allowed_signers" > "$dest"
echo "allowed_signers from main as it is now: ${head:0:12} (this run's commit: ${GITHUB_SHA:0:12})"
