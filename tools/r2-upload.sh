#!/usr/bin/env bash
# tools/r2-upload.sh STAGE RELEASE_JSON SIG FILES_DIR
#
# Puts one checked release on R2, in the design's order (release-json.md 4.1, 4.4 "Upload order"):
#   files     every file of files[] at the path of its first url (releases/<version>/<name> or
#             source/<name>), then releases/<version>/release.json and its .sig
#   precheck  writes nothing: stops if R2's updates/v2/<channel>.json must not be replaced by this
#             release (publish runs it before its first write)
#   root      updates/v2/root/N.json.sig, then N.json (write-once; both 60 s in caches): RELEASE_JSON is
#             DIR/N.json, checked by check-root.py, and SIG its .sig; FILES_DIR is not read (pass -).
#             Run it for 1, 2, ... in order: root N stops unless R2 holds root N-1 as DIR has it
#   manifest  updates/v2/<channel>.json.sig, then updates/v2/<channel>.json (the json last)
#   archive   updates/v2/archive/<channel>/<root_version>-<seq>.json and .sig (last of all)
#   finish    manifest, then archive, for a release already published on branch `updates`
#             whose publish stopped before R2's copy (review 4, M1; publish.yml input
#             finish_r2): RELEASE_JSON and SIG are branch updates' v2/<channel>.json and its .sig,
#             FILES_DIR is not read (pass -). It first checks that R2 holds that release's own
#             copy releases/<version>/release.json with the same bytes (its files went up first).
# Every object is read back and compared. A re-run changes nothing that is already there:
# write-once objects (files, release copy, archive) that exist with the same bytes are skipped
# and with other bytes stop the run; the channel manifest is replaced only by a newer one
# (check-files.py --published).
# Env: R2_ENDPOINT (https://<account id>.r2.cloudflarestorage.com), R2_BUCKET, and the R2
# token as AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY (environment `publish`). Needs aws, jq.
set -euo pipefail

STAGE=${1:?usage: r2-upload.sh precheck|root|files|manifest|archive|finish RELEASE_JSON SIG FILES_DIR}
J=${2:?}
SIG=${3:?}
FILES=${4:?}
TOOLS=$(cd "$(dirname "$0")" && pwd)
: "${R2_ENDPOINT:?R2_ENDPOINT is not set}" "${R2_BUCKET:?R2_BUCKET is not set}"
export AWS_DEFAULT_REGION=auto
# Cloudflare's advice for recent aws CLI versions against R2
export AWS_REQUEST_CHECKSUM_CALCULATION=when_required AWS_RESPONSE_CHECKSUM_VALIDATION=when_required

WORK=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-.}}/r2.XXXXXX")
trap 'rm -rf "$WORK"' EXIT

if [[ $STAGE != root ]]; then
    VERSION=$(jq -er .version "$J")
    CHANNEL=$(jq -er .channel "$J")
    SEQ=$(jq -er .seq "$J")
    ROOT=$(jq -er .root_version "$J")
fi
LONG="public, max-age=31536000, immutable"
SHORT="no-cache"

die() { echo "::error::r2-upload: $*" >&2; exit 1; }

# get KEY OUT: 0 when the object exists (written to OUT), 1 when it does not; any other failure
# stops the run
get() {
    local err rc=0
    err=$(aws s3api get-object --endpoint-url "$R2_ENDPOINT" --bucket "$R2_BUCKET" --key "$1" "$2" \
        2>&1 >/dev/null) || rc=$?
    [[ $rc == 0 ]] && return 0
    if grep -qE 'NoSuchKey|Not Found|\(404\)' <<<"$err"; then
        return 1
    fi
    die "reading $1: $err"
}

type_of() {
    case $1 in
        *.json) echo application/json ;;
        *.sig) echo text/plain ;;
        *) echo application/octet-stream ;;
    esac
}

put() {  # KEY FILE CACHE: write, then read back and compare
    aws s3api put-object --endpoint-url "$R2_ENDPOINT" --bucket "$R2_BUCKET" --key "$1" \
        --body "$2" --cache-control "$3" --content-type "$(type_of "$1")" >/dev/null
    get "$1" "$WORK/back" || die "$1 is missing right after the upload"
    cmp -s "$2" "$WORK/back" || die "$1 reads back with other bytes"
    echo "uploaded $1"
}

put_once() {  # KEY FILE CACHE: write-once object
    if get "$1" "$WORK/cur"; then
        cmp -s "$2" "$WORK/cur" || die "$1 exists with other bytes (write-once): stop"
        echo "already there: $1"
    else
        put "$@"
    fi
}

put_same_or_new() {  # KEY FILE CACHE: a channel file, already checked as newer
    if get "$1" "$WORK/cur" && cmp -s "$2" "$WORK/cur"; then
        echo "already there: $1"
    else
        put "$@"
    fi
}

manifest() {
    local key=updates/v2/$CHANNEL.json
    if get "$key" "$WORK/published.json"; then
        # refuses to put an older manifest over a newer one (a re-run of an old publish)
        python3 "$TOOLS/check-files.py" "$J" --published "$WORK/published.json" >&2
    fi
    put_same_or_new "$key.sig" "$SIG" "$SHORT"
    put_same_or_new "$key" "$J" "$SHORT"
}

archive() {
    put_once "updates/v2/archive/$CHANNEL/$ROOT-$SEQ.json" "$J" "$LONG"
    put_once "updates/v2/archive/$CHANNEL/$ROOT-$SEQ.json.sig" "$SIG" "$LONG"
}

case $STAGE in
    root)
        [[ ${J##*/} =~ ^([1-9][0-9]*)\.json$ && $SIG == "$J.sig" ]] || die "$J and $SIG are not N.json and N.json.sig"
        n=${BASH_REMATCH[1]}
        if (( n > 1 )); then
            for f in "$((n - 1)).json" "$((n - 1)).json.sig"; do
                get "updates/v2/root/$f" "$WORK/before" || die "R2 has no root/$f: root $n must wait for it"
                cmp -s "${J%/*}/$f" "$WORK/before" || die "R2's root/$f differs from $f: stop"
            done
        fi
        put_once "updates/v2/root/$n.json.sig" "$SIG" "public, max-age=60"
        put_once "updates/v2/root/$n.json" "$J" "public, max-age=60"
        ;;
    files)
        # the R2 path of each file is the path of its first url (make-release-json.py writes
        # the R2 url first); names and urls passed check-files.py before this runs
        while IFS=$'\t' read -r name url; do
            key=${url#https://*/}
            [[ $key == "releases/$VERSION/$name" || $key == "source/$name" ]] \
                || die "$name: first url $url is not an R2 release or source path"
            put_once "$key" "$FILES/$name" "$LONG"
        done < <(jq -r '.files[] | [.name, .urls[0]] | @tsv' "$J")
        put_once "releases/$VERSION/release.json" "$J" "$LONG"
        put_once "releases/$VERSION/release.json.sig" "$SIG" "$LONG"
        ;;
    precheck)
        key=updates/v2/$CHANNEL.json
        if get "$key" "$WORK/published.json"; then
            python3 "$TOOLS/check-files.py" "$J" --published "$WORK/published.json" >&2
        else
            echo "nothing on R2 at $key yet"
        fi
        ;;
    manifest) manifest ;;
    archive) archive ;;
    finish)
        get "releases/$VERSION/release.json" "$WORK/copy.json" \
            || die "R2 has no releases/$VERSION/release.json: this release's files never reached R2, so its update files must not either"
        cmp -s "$J" "$WORK/copy.json" || die "R2's releases/$VERSION/release.json differs from branch updates' $CHANNEL.json: stop"
        manifest
        archive
        ;;
    *) die "unknown stage $STAGE" ;;
esac
