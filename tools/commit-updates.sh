#!/usr/bin/env bash
# tools/commit-updates.sh PUB_DIR RELEASE_JSON SIG
#
# Writes v2/<channel>.json and v2/<channel>.json.sig in ONE commit on branch `updates` (a
# checkout of it in PUB_DIR, with push rights), and pushes it. A re-run after a partial publish
# changes nothing when both files are already there with the same bytes; an older manifest
# never replaces a newer one (check-files.py --published). The branch must hold no workflow file
# (README.md): this stops if it does. Needs git, jq, python3.
set -euo pipefail

PUB=${1:?usage: commit-updates.sh PUB_DIR RELEASE_JSON SIG}
J=${2:?}
SIG=${3:?}
TOOLS=$(cd "$(dirname "$0")" && pwd)

die() { echo "::error::commit-updates: $*" >&2; exit 1; }

CHANNEL=$(jq -er .channel "$J")
VERSION=$(jq -er .version "$J")
SEQ=$(jq -er .seq "$J")
ROOT=$(jq -er .root_version "$J")

[[ $(git -C "$PUB" symbolic-ref -q --short HEAD) == updates ]] || die "$PUB is not on branch updates"
[[ -z $(git -C "$PUB" ls-files -- .github) ]] || die "branch updates holds .github/: it must hold no workflow"

dst=v2/$CHANNEL.json
if [[ -f $PUB/$dst && -f $PUB/$dst.sig ]] && cmp -s "$J" "$PUB/$dst" && cmp -s "$SIG" "$PUB/$dst.sig"; then
    echo "already there: $dst and $dst.sig at $(git -C "$PUB" rev-parse --short=12 HEAD)"
    exit 0
fi
python3 "$TOOLS/check-files.py" "$J" --published "$PUB/$dst" >&2

mkdir -p "$PUB/v2"
cp "$J" "$PUB/$dst"
cp "$SIG" "$PUB/$dst.sig"
git -C "$PUB" add -- "$dst" "$dst.sig"
GIT_AUTHOR_NAME="github-actions[bot]" GIT_AUTHOR_EMAIL="41898282+github-actions[bot]@users.noreply.github.com" \
GIT_COMMITTER_NAME="github-actions[bot]" GIT_COMMITTER_EMAIL="41898282+github-actions[bot]@users.noreply.github.com" \
    git -C "$PUB" commit -q -m "$CHANNEL $VERSION (root $ROOT, seq $SEQ)"
# no retry and no force: if updates moved meanwhile, this fails and the run is started again
git -C "$PUB" push -q origin HEAD:refs/heads/updates
echo "pushed $dst and $dst.sig: $(git -C "$PUB" rev-parse --short=12 HEAD)"
