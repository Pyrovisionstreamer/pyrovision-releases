#!/usr/bin/env bash
# tools/commit-root.sh PUB_DIR ROOT_DIR
#
# Puts the roots 1.json, 2.json, ... and their signatures (ROOT_DIR, checked by check-root.py) on
# branch `updates`, each new one in a commit of its own, before any manifest that names it
# (release-json.md 3.3, 4.2). PUB_DIR is a checkout of `updates` that may push. Files already there
# are left alone; other bytes stop the run before the push.
set -euo pipefail

PUB=${1:?usage: commit-root.sh PUB_DIR ROOT_DIR}
ROOT=${2:?}

die() { echo "::error::commit-root: $*" >&2; exit 1; }

[[ $(git -C "$PUB" symbolic-ref -q --short HEAD) == updates ]] || die "$PUB is not on branch updates"
[[ -e $ROOT/1.json ]] || die "$ROOT has no 1.json"
new=0
for (( n = 1; ; n++ )); do
    [[ -e $ROOT/$n.json ]] || break
    add=0
    for f in "$n.json" "$n.json.sig"; do
        if [[ -e $PUB/v2/root/$f ]]; then
            cmp -s "$ROOT/$f" "$PUB/v2/root/$f" || die "v2/root/$f is published with other bytes: a root never changes"
        else
            mkdir -p "$PUB/v2/root"
            cp "$ROOT/$f" "$PUB/v2/root/$f"
            add=1
        fi
    done
    [[ $add == 1 ]] || { echo "already there: v2/root/$n.json and $n.json.sig"; continue; }
    git -C "$PUB" add -- "v2/root/$n.json" "v2/root/$n.json.sig"
    GIT_AUTHOR_NAME="github-actions[bot]" GIT_AUTHOR_EMAIL="41898282+github-actions[bot]@users.noreply.github.com" \
    GIT_COMMITTER_NAME="github-actions[bot]" GIT_COMMITTER_EMAIL="41898282+github-actions[bot]@users.noreply.github.com" \
        git -C "$PUB" commit -q -m "root $n"
    echo "committed v2/root/$n.json and $n.json.sig: $(git -C "$PUB" rev-parse --short=12 HEAD)"
    new=1
done
[[ $new == 1 ]] || exit 0
git -C "$PUB" push -q origin HEAD:refs/heads/updates
echo "pushed branch updates"
