#!/bin/bash -p
# local/release-sign.sh RELEASE_JSON
#
# The owner's second command (plan section 4.5): sign the release.json that build.yml made,
# check the signature, and print what publish.yml needs.
#   1. checks release.json against the design's rules and the link pins of PV_NAMESPACE, and
#      shows what it says, every download address included, before the key is touched; under
#      the production namespace it refuses a STUB PAYLOAD; it REFUSES a release.json when you
#      already signed another one for the same namespace, channel and seq (the seq rule, below);
#   2. asks "Sign it? [y/N]" on the terminal (default no: a wrong file costs nothing), writes the
#      line of what it is about to sign to PV_SIGN_LOG, then signs: PIN, then touch (writes
#      RELEASE_JSON.sig next to it; stops if one exists);
#   3. verifies the signature against PV_SIGNERS (and with the app's own checker when
#      PV_RELEASE_VERIFY is set);
#   4. prints the first 12 characters of release.json's SHA-256 (the approval page shows the
#      same 12) and the signature as one base64 line (publish.yml's sig_b64).
# Variables (a rehearsal points them at test keys and the staging names):
#   PV_KEY             y1 or y2 (default y1)
#   PV_SIGNING_KEY     key handle (default ~/.ssh/pv-release-$PV_KEY)
#   PV_SIGNERS         allowed_signers (default ~/.config/pyrovision/allowed_signers)
#   PV_NAMESPACE       required, no default until adoption: pyrovision-release, or
#                      pyrovision-release-staging for a rehearsal
#   PV_RELEASES_REPO   OWNER/NAME of the releases repo (not needed for pyrovision-release:
#   PV_PKG_BASE        https://host of the files     the app's own pins apply there)
#   PV_SIGN_LOG        your log of what you signed (default ~/.local/state/pyrovision/signed.log)
#                      one line per signature: date, namespace, channel, seq, version, SHA-256
#   PV_PRINCIPAL       default release@pyrovision.app
#   PV_RELEASE_VERIFY  path of pv-release-verify (optional): checks what you signed as the Host does
#   PV_V2_DIR          the folder that holds root/ for that check (default: this checkout; update it
#                      to main first). Not a copy of the published v2/: a new root is not in it yet
#
# The seq rule (README.md, "The seq rule"; review 4, part A): one seq, one signed file. A seq you
# signed and did not publish is burned: build again with build.yml's input seq_after set to the
# number this script names (the refused seq, or the first one above it with a free next seq;
# review 5 M1), and publish accepts the gap. The log is the only record of what was
# signed and never published: keep it (a backup with your other PC files). Lost, or a second PC
# with its own log: this rule cannot see the signatures it does not hold (OPEN.md 29).
#
# Environment: the script starts its work again under `env -i` with HOME, TERM, TMPDIR, LANG,
# TZ=UTC, PATH=/usr/bin:/bin and the PV_* variables above, nothing else (review 4, L4): no
# BASH_ENV, PYTHON*, LD_*, SSH_* or GIT_* reaches a program it runs. ssh-keygen talks to the
# hardware key through its built-in FIDO support and needs none of them. Started as
# `local/release-sign.sh` (the #!/bin/bash -p line), bash does not read BASH_ENV either; started
# as `bash local/release-sign.sh`, it does, once, before the first line (README "What your PC
# trusts").
#
# The terminal (review 5, L7): the script refuses to start unless it can open /dev/tty, before
# anything is written. Without a controlling terminal ssh-keygen would read the PIN from its
# input, which is release.json. The question before the log line and its answer go through
# /dev/tty too. There is no switch to skip either: the tests give the script a real terminal
# (a pseudo-terminal made the session's controlling terminal, tests/test_pipeline.py sign_sh).
set -euo pipefail

# ---- a clean environment, before anything else runs (builtins only up to the exec) ----
PV_VARS=(PV_KEY PV_SIGNING_KEY PV_SIGNERS PV_NAMESPACE PV_RELEASES_REPO PV_PKG_BASE PV_SIGN_LOG
    PV_PRINCIPAL PV_RELEASE_VERIFY PV_V2_DIR)
CLEAN_PATH=/usr/bin:/bin
clean_env() {
    local v
    [[ ${PATH-} == "$CLEAN_PATH" && ${TZ-} == UTC ]] || return 1
    for v in $(compgen -e); do
        case " HOME TERM TMPDIR LANG TZ PATH PWD OLDPWD SHLVL _ PV_ENV_CLEANED ${PV_VARS[*]} " in
            *" $v "*) ;;
            *) return 1 ;;
        esac
    done
}
if ! clean_env; then
    # PV_ENV_CLEANED only turns a second failure into a stop (no loop); it never skips the check
    [[ -z ${PV_ENV_CLEANED-} ]] || { echo "release-sign: the environment is not clean after env -i: stop" >&2; exit 1; }
    keep=(PV_ENV_CLEANED=1 HOME="${HOME:?HOME is not set}" LANG=C.UTF-8 TZ=UTC PATH="$CLEAN_PATH")
    [[ -n ${TERM-} ]] && keep+=(TERM="$TERM")
    [[ -n ${TMPDIR-} ]] && keep+=(TMPDIR="$TMPDIR")
    for v in "${PV_VARS[@]}"; do [[ -v $v ]] && keep+=("$v=${!v}"); done
    exec /usr/bin/env -i "${keep[@]}" /bin/bash -p "$0" "$@"
fi

# the controlling terminal, read and written on fd 3; none: stop before anything else
if ! { exec 3<>/dev/tty; } 2>/dev/null; then
    echo "release-sign: no terminal (/dev/tty cannot be opened): run it in a terminal window, not through a pipe, an agent's shell or a launcher. Nothing was written or signed" >&2
    exit 1
fi
J=${1:?usage: release-sign.sh RELEASE_JSON}
HERE=$(cd "$(dirname "$0")/.." && pwd)
Y=${PV_KEY:-y1}
KEY=${PV_SIGNING_KEY:-$HOME/.ssh/pv-release-$Y}
SIGNERS=${PV_SIGNERS:-$HOME/.config/pyrovision/allowed_signers}
NS=${PV_NAMESPACE:?PV_NAMESPACE is not set (pyrovision-release, or pyrovision-release-staging in a rehearsal)}
LOG=${PV_SIGN_LOG:-$HOME/.local/state/pyrovision/signed.log}
PRINCIPAL=${PV_PRINCIPAL:-release@pyrovision.app}
SIG=$J.sig

# Everything shown that comes from release.json, a file name, a URL or another program goes
# through safe-text.py first (review 2, M-d); the base64 line at the end is this script's own.
safe() { python3 -I "$HERE/tools/safe-text.py"; }
die() { printf 'release-sign: %s\n' "$*" | safe >&2; exit 1; }
# one key signs tags (namespace "git", which git itself names) and release.json (this namespace):
# the namespace keeps one kind of signature from passing as the other, so this script signs in
# the two release namespaces only, never in "git" (review 3, M2)
[[ $NS == pyrovision-release || $NS == pyrovision-release-staging ]] \
    || die "PV_NAMESPACE $NS is not pyrovision-release or pyrovision-release-staging"
# the system's ssh-keygen, never one found first on PATH
SSHKG=/usr/bin/ssh-keygen
[[ -x $SSHKG ]] || die "no $SSHKG (the system's OpenSSH)"

python3 -I "$HERE/tools/check-files.py" "$J" --namespace "$NS" ${PV_RELEASES_REPO:+--repo "$PV_RELEASES_REPO"} \
    ${PV_PKG_BASE:+--pkg-base "$PV_PKG_BASE"} 2>&1 | safe
python3 -I "$HERE/tools/summary.py" "$J" 2>&1 | safe
[[ ! -e $SIG ]] || die "$SIG exists already; move it away if you mean to sign again"

# the seq rule (review 4, part A): never a second, different file for a seq you signed. An
# abandoned signed file stays publishable until a newer one is published or it is 72 hours old;
# with one file per seq, the files of two signatures can never share a seq.
H=$(sha256sum "$J" | cut -c1-64)
CH=$(jq -er '.channel' "$J")
SEQ=$(jq -er '.seq' "$J")
KEYLINE="$NS $CH seq $SEQ"
if [[ ! -f $LOG ]]; then
    echo "NOTE: no sign log at $LOG yet: this is the first signature it will record. If you lost" | safe
    echo "  an older log, build with seq_after above every seq you may have signed (README.md, \"The seq rule\")."
elif grep -F " $KEYLINE " "$LOG" | grep -v -F "$H" >/dev/null; then
    grep -F " $KEYLINE " "$LOG" | grep -v -F "$H" | sed 's/^/  signed: /' | safe >&2
    # the refused seq, or the lowest number above it whose next seq is free in the log (review 5,
    # M1): the build then takes that next seq. Never the highest seq in the log: one stray line
    # far above would dead-end the build ("too far above the published seq")
    AFTER=$SEQ
    while (( AFTER < SEQ + 1000 )) && grep -q -F " $NS $CH seq $((AFTER + 1)) " "$LOG"; do AFTER=$((AFTER + 1)); done
    die "you already signed another release.json for $KEYLINE: that seq is used up. Build again with seq_after $AFTER (build.yml), then sign that build"
fi

# one line just above the key, so long notes cannot scroll what matters out of sight (review 2, L3)
stub=no
[[ $(jq -r '.notes' "$J") == "PYROVISION STUB PAYLOAD"* ]] && stub=YES
RECAP=$(printf 'SIGNING: %s %s, seq %s, namespace %s, stub payload %s, release.json sha256 starts %s\n' \
    "$(jq -er .channel "$J")" "$(jq -er .version "$J")" "$SEQ" "$NS" "$stub" "${H:0:12}" | safe)
echo "$RECAP"
# the same line on the terminal too, with the question: stdout may go to a file
echo "$RECAP" >&3
# asked before the log line (review 5, M1): a no costs nothing; a yes uses this seq for this file
printf 'Sign it? A yes writes the line to the sign log, then asks for the PIN; seq %s is then used for this file only. [y/N] ' "$SEQ" >&3
ans=
read -r -u 3 ans || ans=
case $ans in
    y | Y | yes | YES) ;;
    *) die "not signed (you did not answer y): nothing was written to the sign log or signed" ;;
esac
# logged before the key is touched, so no signature can exist without its line (review 2, L3;
# review 4): a run stopped at the PIN or the touch leaves the line, and that seq counts as used
mkdir -p "$(dirname "$LOG")"
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $KEYLINE $(jq -er .version "$J") $H" >> "$LOG" \
    || die "cannot write the sign log $LOG: nothing signed"
# Ctrl-C at the PIN or the touch: say what state the log is in (review 5, L7)
trap 'rm -f "$SIG.part"; printf "release-sign: stopped before a signature was written (no %s). The sign log holds the line for this file at seq %s: run this script again on the same release.json\n" "$SIG" "$SEQ" | safe >&2; exit 130' INT TERM
echo "PIN, then touch the key when it blinks"
if ! "$SSHKG" -Y sign -f "$KEY" -n "$NS" < "$J" > "$SIG.part"; then
    rm -f "$SIG.part"
    die "the key did not sign (wrong PIN, no touch in time, key not plugged in): no $SIG was written. The sign log already holds the line for this file at seq $SEQ; leave it. Run this script again on the same release.json (the same file may be signed again); any other file for this seq is refused: build with seq_after $SEQ"
fi
mv "$SIG.part" "$SIG"
"$SSHKG" -Y verify -f "$SIGNERS" -I "$PRINCIPAL" -n "$NS" -s "$SIG" < "$J" 2>&1 | safe \
    || die "the signature in $SIG does NOT verify against $SIGNERS (principal $PRINCIPAL): do not publish it. A signature WAS made, and the sign log holds its line (seq $SEQ is used for this file). Check PV_SIGNING_KEY and PV_SIGNERS, move $SIG away, and run this script again on the same release.json"
if [[ -n ${PV_RELEASE_VERIFY:-} ]]; then
    V2=${PV_V2_DIR:-$HERE}
    python3 -I "$HERE/tools/check-root.py" "$V2/root" --namespace "$NS" --signers "$SIGNERS" --manifest "$J" 2>&1 | safe \
        || die "$V2/root, $SIGNERS and release.json do not fit together (line above): do not publish $SIG. Update the checkout and $SIGNERS to main, then compare again"
    "$PV_RELEASE_VERIFY" release "$V2" "$(jq -er .channel "$J")" "$J" "$SIG" 2>&1 | safe
fi
echo "release.json sha256 starts: ${H:0:12}"
echo "sig_b64 for publish.yml:"
base64 -w0 "$SIG"
echo
