#!/bin/bash -p
# local/release-cut.sh VERSION NOTES_FILE
#
# The owner's first command (plan section 4.5): sign the release tag on the snapshot commit with
# the hardware key, check it, and push the snapshot and the tag to the source repo.
#   VERSION     0.3.0 (public, tag v0.3.0) or 0.3.0-e01 (tester drop, tag drop-0.3.0-e01; 01 to 98)
#   NOTES_FILE  the release notes: they become the tag's message, kept as written (lines that
#               start with # stay). The last line names the platforms, in this order:
#               "Platforms: windows, linux, android"; leave out what the release doesn't have
# The tag carries the fixed release identity PV_TAG_NAME <PV_TAG_EMAIL> and UTC, never this
# machine's name, e-mail or time zone, and never the snapshot repo's user.* (review 4, L2): it
# is shown before the key is touched. Nothing is pushed unless the tag verifies against
# PV_SIGNERS first.
#
# Every address and key comes from a variable, so a rehearsal can point it at throwaway repos:
#   PV_PUBLIC_REPO    local snapshot repo (required: no default until adoption, so a rehearsal
#                     line with one variable missing never touches the real repos); its remote
#                     "github" must be PV_SOURCE_REMOTE, and main's head a snapshot commit
#   PV_SOURCE_REMOTE  where to push (required; the real one: git@github.com:Pyrovisionstreamer/pyrovision.git)
#   PV_KEY            y1 or y2 (default y1): picks the two key files below
#   PV_SIGNING_KEY    tag-signing key handle (default ~/.ssh/pv-release-$PV_KEY)
#   PV_PUSH_KEY       push key handle for ssh remotes (default ~/.ssh/pv-push-$PV_KEY)
#   PV_SIGNERS        your copy of the releases repo's allowed_signers
#                     (default ~/.config/pyrovision/allowed_signers)
#   PV_CHECK_HISTORY  command that checks every public commit's and tag's names, e-mails and text
#                     (plan: "scripts/public-export.py check-history", not written yet);
#                     required: "skip" says out loud that you checked yourself (a rehearsal)
#   PV_PRINCIPAL      default release@pyrovision.app (the tag's signer in PV_SIGNERS)
#   PV_TAG_NAME       the tagger name in every release tag, which is public for good (required):
#                     letters, digits, spaces, dot, dash, underscore; say a project name
#                     ("Pyrovision"), never a person's
#   PV_TAG_EMAIL      the tagger e-mail (required): release@DOMAIN, noreply@DOMAIN or
#                     no-reply@DOMAIN only, so no person's name, login or mailbox can be in it
#                     (the owner's choice, 2026-12-11: Pyrovision <release@pyrovision.app>)
# Every check that can fail runs before the key signs (the snapshot repo and its remote, the
# snapshot commit, VERSION and engine/UPSTREAM, the notes, the key in PV_SIGNERS, the history
# check).
#
# The snapshot repo is made and written by agents, so this script trusts nothing in it but its
# objects (review 3, M2): no config, hook, url rule or helper program of that repo runs. It reads
# one value from its config file as plain text (remote.github.url, without includes), then
# fetches main from it into a new bare repo in a new temporary folder, made with an empty
# template. Every git call runs with GIT_CONFIG_NOSYSTEM=1 and GIT_CONFIG_GLOBAL set to a file
# this script writes there (your own ~/.gitconfig is not read either), every other GIT_*
# variable unset, hooks pointed at an empty folder, gpg.ssh.program = /usr/bin/ssh-keygen,
# protocols limited to file and ssh. The tag is signed there, checked there (the tag check and a
# direct `ssh-keygen -Y verify -n git`), and pushed from there with --atomic to PV_SOURCE_REMOTE
# written out in full, with ssh -F none (your ~/.ssh/config is not read).
# Nothing is written to the snapshot repo: the signed tag lives in the temporary folder and is
# deleted with it. A re-run after a failed push signs again (one more PIN and touch).
#
# Environment (review 4, L4): the script starts its work again under `env -i` with HOME, TERM,
# TMPDIR, LANG, TZ=UTC, PATH=/usr/bin:/bin and the PV_* variables above, nothing else: no
# BASH_ENV, PYTHON*, LD_*, SSH_* or GIT_* reaches a program it runs (python3 runs with -I too).
# ssh-keygen and ssh talk to the hardware key through their built-in FIDO support and need none
# of them. Started as `local/release-cut.sh` (the #!/bin/bash -p line), bash does not read
# BASH_ENV; started as `bash local/release-cut.sh`, it does, once, before the first line
# (README "What your PC trusts"). PV_CHECK_HISTORY runs in the same clean environment.
set -euo pipefail

# ---- a clean environment, before anything else runs (builtins only up to the exec) ----
PV_VARS=(PV_PUBLIC_REPO PV_SOURCE_REMOTE PV_CHECK_HISTORY PV_KEY PV_SIGNING_KEY PV_PUSH_KEY
    PV_SIGNERS PV_PRINCIPAL PV_TAG_NAME PV_TAG_EMAIL)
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
    [[ -z ${PV_ENV_CLEANED-} ]] || { echo "release-cut: the environment is not clean after env -i: stop" >&2; exit 1; }
    keep=(PV_ENV_CLEANED=1 HOME="${HOME:?HOME is not set}" LANG=C.UTF-8 TZ=UTC PATH="$CLEAN_PATH")
    [[ -n ${TERM-} ]] && keep+=(TERM="$TERM")
    [[ -n ${TMPDIR-} ]] && keep+=(TMPDIR="$TMPDIR")
    for v in "${PV_VARS[@]}"; do [[ -v $v ]] && keep+=("$v=${!v}"); done
    exec /usr/bin/env -i "${keep[@]}" /bin/bash -p "$0" "$@"
fi

V=${1:?usage: release-cut.sh VERSION NOTES_FILE}
NOTES=${2:?usage: release-cut.sh VERSION NOTES_FILE}
HERE=$(cd "$(dirname "$0")/.." && pwd)
PUB=${PV_PUBLIC_REPO:?PV_PUBLIC_REPO is not set (the local snapshot repo)}
REMOTE=${PV_SOURCE_REMOTE:?PV_SOURCE_REMOTE is not set (where to push)}
CHECK=${PV_CHECK_HISTORY:?PV_CHECK_HISTORY is not set (the public history check, or skip)}
Y=${PV_KEY:-y1}
SIGNKEY=${PV_SIGNING_KEY:-$HOME/.ssh/pv-release-$Y}
PUSHKEY=${PV_PUSH_KEY:-$HOME/.ssh/pv-push-$Y}
SIGNERS=${PV_SIGNERS:-$HOME/.config/pyrovision/allowed_signers}
PRINCIPAL=${PV_PRINCIPAL:-release@pyrovision.app}
TAGNAME=${PV_TAG_NAME:?PV_TAG_NAME is not set (the tagger name in the public tag, say Pyrovision)}
TAGEMAIL=${PV_TAG_EMAIL:?PV_TAG_EMAIL is not set (the tagger e-mail in the public tag, say release@pyrovision.app)}
SSHKG=/usr/bin/ssh-keygen
SSH=/usr/bin/ssh

# Everything shown that comes from a commit, a tag, a file name, a URL or another program goes
# through safe-text.py first (review 2, M-d): no terminal codes, non-ASCII shown as <U+XXXX>,
# long lines cut and marked.
safe() { python3 -I "$HERE/tools/safe-text.py"; }
say() { printf '%s\n' "$*" | safe; }
die() { printf 'release-cut: %s\n' "$*" | safe >&2; exit 1; }

# Every stop says what this run did, from what it did (review 3): it cannot know what an earlier
# run pushed; `git ls-remote <remote> refs/tags/<tag>` shows that (REHEARSAL.md, "If a test goes wrong").
STAGE=checks
WORK=
finish() {
    local rc=$?
    [[ -n $WORK ]] && rm -rf "$WORK"
    ((rc == 0)) && return
    case $STAGE in
        checks) echo "release-cut: this run signed nothing and pushed nothing" >&2 ;;
        touch) echo "release-cut: the key did not sign; nothing was signed or pushed" >&2 ;;
        signed) echo "release-cut: this run signed a tag but pushed nothing; that tag is deleted with the run's temporary folder" >&2 ;;
        push) echo "release-cut: the push failed; with --atomic the remote took all of it or none of it (check: git ls-remote <remote> refs/tags/<tag>)" >&2 ;;
    esac
}
trap finish EXIT

case $V in
    *-e*) TAG=drop-$V KIND=drop ;;
    *) TAG=v$V KIND=public ;;
esac
python3 -I "$HERE/tools/make-release-json.py" check-tag "$TAG" >/dev/null || die "$TAG breaks the version rules"
# the tagger identity: an allow rule, no control byte, no person's address (review 4, L2)
[[ $TAGNAME =~ ^[A-Za-z0-9][A-Za-z0-9\ ._-]{0,63}$ ]] \
    || die "PV_TAG_NAME may hold letters, digits, spaces, dot, dash and underscore only (say Pyrovision)"
[[ $TAGEMAIL =~ ^(release|no-?reply)@[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] \
    || die "PV_TAG_EMAIL must be release@DOMAIN, noreply@DOMAIN or no-reply@DOMAIN (lower case): no person's address goes into a public tag"
abs() { [[ $1 == /* ]] && printf '%s' "$1" || printf '%s/%s' "$PWD" "$1"; }
NOTES=$(abs "$NOTES") PUB=$(abs "$PUB") SIGNKEY=$(abs "$SIGNKEY") PUSHKEY=$(abs "$PUSHKEY") SIGNERS=$(abs "$SIGNERS")
[[ -s $NOTES ]] || die "the notes file $NOTES is empty or missing"
[[ -f $SIGNERS ]] || die "no allowed_signers at $SIGNERS"
[[ -f $SIGNKEY.pub ]] || die "no public half $SIGNKEY.pub of the signing key"
[[ -x $SSHKG && -x $SSH ]] || die "no $SSHKG or $SSH (the system's OpenSSH)"
# the push goes to exactly this address, over the one protocol its form names (whole-string
# regular expressions, review 4, L3: no part may start with a dash or hold a space)
if [[ $REMOTE =~ ^/[A-Za-z0-9._/+-]+$ ]]; then
    PROTO=file
elif [[ $REMOTE =~ ^[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*:[A-Za-z0-9_][A-Za-z0-9._/-]*$ \
     || $REMOTE =~ ^ssh://[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*(:[0-9]{1,5})?/[A-Za-z0-9_][A-Za-z0-9._/-]*$ ]]; then
    PROTO=ssh
else
    die "PV_SOURCE_REMOTE $REMOTE is neither user@host:path, ssh://user@host/path nor a local path"
fi

# ---- a clean place: nothing of the snapshot repo's config, hooks or programs runs (review 3, M2)
for v in $(compgen -e); do [[ $v == GIT_* ]] && unset "$v"; done
WORK=$(mktemp -d "${TMPDIR:-/tmp}/release-cut.XXXXXX")
cd "$WORK"
mkdir empty-template no-hooks
CFG=$WORK/gitconfig
: > "$CFG"
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=$CFG GIT_ATTR_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 \
    GIT_NO_LAZY_FETCH=1 GIT_CEILING_DIRECTORIES=$(dirname "$WORK") TZ=UTC
setcfg() { git config --file "$CFG" "$1" "$2"; }
# the snapshot repo's own config file, read as text: no include, no program
[[ -f $PUB/.git/config ]] || die "$PUB is not a git checkout with a .git folder (the snapshot repo)"
pubcfg() { git config --file "$PUB/.git/config" --no-includes "$1"; }

# PV_PUBLIC_REPO is the snapshot repo of PV_SOURCE_REMOTE: its remote "github" (set by
# public-export.py init) is that address. Only a check of the folder: the push below goes to
# PV_SOURCE_REMOTE itself, and no url rule of that repo is ever read.
norm() { local u=${1%/}; printf '%s' "${u%.git}"; }
url=$(pubcfg remote.github.url) || die "$PUB has no remote \"github\": is it the snapshot repo? (public-export.py init sets it)"
[[ $(norm "$url") == "$(norm "$REMOTE")" ]] \
    || die "$PUB pushes to $url (remote github), not to PV_SOURCE_REMOTE $REMOTE: wrong repo or wrong variable"

setcfg core.hooksPath "$WORK/no-hooks"
setcfg core.fsmonitor false
setcfg protocol.allow never
setcfg protocol.file.allow always
[[ $PROTO == ssh ]] && setcfg protocol.ssh.allow always
setcfg transfer.fsckObjects true
setcfg fetch.recurseSubmodules false
setcfg push.recurseSubmodules no
setcfg gc.auto 0
setcfg maintenance.auto false
setcfg gpg.format ssh
setcfg gpg.ssh.program "$SSHKG"
setcfg gpg.ssh.allowedSignersFile "$SIGNERS"
setcfg user.signingkey "$SIGNKEY"
setcfg user.name "$TAGNAME"
setcfg user.email "$TAGEMAIL"
setcfg user.useConfigOnly true
R=$WORK/repo.git
git init -q --bare --template="$WORK/empty-template" -b main "$R"
# main only, no tags: a tag the snapshot repo holds is never used, checked or deleted here
# git's messages come from upload-pack running in that repo: shown through safe-text (review 4, L6)
git -C "$R" fetch -q --no-tags "$PUB" refs/heads/main:refs/heads/main 2>&1 | safe \
    || die "could not read main of $PUB (an empty repo, or no branch main?)"
E=$(git -C "$R" rev-parse --verify 'refs/heads/main^{commit}') || die "main of $PUB is not a commit"
git -C "$R" log -1 --format='snapshot %H%n  %s' "$E" | safe

# ---- every check that can fail runs here, before the key signs anything (review 2, M-a) ----

# the head commit is the snapshot of this version (subject, VERSION, engine/UPSTREAM as the
# build's own checks read them), the notes will make a valid release.json, and the key is listed
python3 -I "$HERE/tools/make-release-json.py" check-snapshot "$TAG" --repo "$R" --commit "$E" \
    --notes "$NOTES" --allowed-signers "$SIGNERS" --signing-pub "$SIGNKEY.pub" 2>&1 | safe \
    || die "the snapshot check failed"

# PV_CHECK_HISTORY runs with PV_CUT_REPO = the repo above (main, and after signing the new tag too)
export PV_CUT_REPO=$R
history_check() {
    if [[ $CHECK == skip ]]; then
        echo "WARNING: PV_CHECK_HISTORY=skip: the public history check did not run; it is yours" >&2
    else
        bash -c "$CHECK" 2>&1 | safe || die "the public history check failed"
    fi
}
# the settings above as written; checked again just before the push, since PV_CHECK_HISTORY
# runs in between (review 4)
cfg_sum=$(sha256sum "$CFG")
# no rewrite of the push address can apply: there is no url rule anywhere git reads now
push_checks() {
    [[ $(sha256sum "$CFG") == "$cfg_sum" ]] || die "this run's git settings were changed: refusing to push"
    [[ -z $(git -C "$R" config --get-regexp '^url\.' || true) ]] || die "a url rewrite rule is set: refusing to push"
    [[ $(git -C "$R" ls-remote --get-url "$REMOTE") == "$REMOTE" ]] || die "the push address would be rewritten"
}
history_check
push_checks

# ---- the tag ----
say "about to sign: $TAG on $E (the snapshot shown above)"
say "  as tagger $TAGNAME <$TAGEMAIL>, date in UTC: this name and e-mail are public for good"
echo "PIN, then touch the key when it blinks"
STAGE=touch
# not through safe-text: ssh-keygen's PIN and touch prompts must show at once
git -C "$R" tag -s --cleanup=whitespace -F "$NOTES" "$TAG" "$E"
STAGE=signed
T=$(git -C "$R" rev-parse --verify "refs/tags/$TAG")

tagger=$(git -C "$R" cat-file tag "$T" | sed -n '1,/^$/s/^tagger //p')
[[ $tagger == "$TAGNAME <$TAGEMAIL> "*" +0000" ]] || die "the tagger line is not the release identity in UTC: $tagger"
python3 -I "$HERE/tools/release-verify-tag.py" "$TAG" --repo "$R" --allowed-signers "$SIGNERS" --kind "$KIND" 2>&1 | safe
# the same signature once more, by the system's ssh-keygen directly, in git's namespace "git"
git -C "$R" cat-file tag "$T" > tag.obj
awk '/^-----BEGIN SSH SIGNATURE-----$/ {s = 1} !s' tag.obj > tag.payload
awk '/^-----BEGIN SSH SIGNATURE-----$/ {s = 1} s' tag.obj > tag.sig
"$SSHKG" -Y verify -f "$SIGNERS" -I "$PRINCIPAL" -n git -s tag.sig < tag.payload 2>&1 | safe
# again, now that the tag exists: a check of every public tag covers this one too
history_check
# the tag pushed is the object checked above, by its id, whatever the check did to the refs
push_checks

say "touch the key again: pushing main and $TAG to $REMOTE"
printf -v ssh_cmd '%q -F none -i %q -o IdentitiesOnly=yes' "$SSH" "$PUSHKEY"
STAGE=push
GIT_SSH_COMMAND=$ssh_cmd git -C "$R" push --atomic "$REMOTE" "$E:refs/heads/main" "$T:refs/tags/$TAG" 2>&1 | safe
STAGE=done
say "pushed $TAG -> $E"
