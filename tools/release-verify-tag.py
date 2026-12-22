#!/usr/bin/env python3
"""Check a release tag before anything is built or signed from it.

    scripts/release-verify-tag.py TAG --allowed-signers FILE --kind public|drop|any [--repo DIR]

Exit 0 only when all of these hold:
  - the name is a release tag of the requested --kind: vX.Y.Z (public) or drop-X.Y.Z-eNN
    (tester drop, NN its number, 01 to 98); --kind is required (the public route passes public,
    the tester route drop; any is for tests);
  - refs/tags/TAG is an annotated tag of a commit whose tag object names TAG itself (a signed
    tag pushed under another name is refused);
  - it carries one SSH signature, at the end, that `git verify-tag` accepts with
    gpg.ssh.allowedSignersFile=FILE (git fails a key not in that file: git-config(1)).
    OpenPGP signatures are refused: the pipeline trusts that file only;
  - VERSION at the tagged commit is X.Y.Z, and for a drop engine/UPSTREAM names an engine
    release (a whole number; NN is a counter and is not compared with it).
Prints the commit, the signer's principal and a drop's engine release. Exit 1 on a failed
check, 2 on bad usage.

Standard library only and imports nothing from this repository: the release-pipeline repo runs
its own reviewed copy, never the copy in the tag being checked (docs/release.md, "Signed tags").
"""

import argparse
import os
import re
import subprocess
import sys

VERSION_RE = r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?"
PUBLIC_RE = re.compile(rf"v({VERSION_RE})")
DROP_RE = re.compile(rf"drop-({VERSION_RE})-e(0[1-9]|[1-8][0-9]|9[0-8])")
SSH_BEGIN = "-----BEGIN SSH SIGNATURE-----"
SSH_END = "-----END SSH SIGNATURE-----"
OTHER_BEGINS = ("-----BEGIN PGP SIGNATURE-----", "-----BEGIN SIGNED MESSAGE-----")


class Fail(Exception):
    pass


def parse_name(tag):
    """("public", version, None) or ("drop", version, NN); Fail otherwise."""
    # fullmatch: "$" would let a trailing newline through
    m = PUBLIC_RE.fullmatch(tag)
    if m:
        return "public", m.group(1), None
    m = DROP_RE.fullmatch(tag)
    if m:
        return "drop", m.group(1), m.group(2)
    raise Fail(f"{tag!r} is not a release tag (vX.Y.Z or drop-X.Y.Z-eNN)")


def signer_lines(path):
    """The key lines of an allowed_signers file (comments and blank lines left out)."""
    try:
        with open(path) as f:
            lines = [l.strip() for l in f]
    except OSError as e:
        raise Fail(f"can't read the allowed signers file {path}: {e.strerror}")
    keys = [l for l in lines if l and not l.startswith("#")]
    if not keys:
        raise Fail(f"{path} lists no signer (only comments: still the template?)")
    return keys


def split_tag_object(body):
    """(headers dict, signature) of a tag object's text. Fail unless it ends with exactly one
    SSH signature block."""
    head, _, _ = body.partition("\n\n")
    headers = {}
    for line in head.splitlines():
        key, _, value = line.partition(" ")
        headers.setdefault(key, value)
    lines = body.splitlines()
    if any(l in OTHER_BEGINS for l in lines):
        raise Fail("the tag has an OpenPGP signature; only SSH signatures are checked here")
    begins = [i for i, l in enumerate(lines) if l == SSH_BEGIN]
    if not begins:
        raise Fail("the tag is not signed")
    if len(begins) != 1:
        raise Fail("the tag has more than one signature block")
    if lines[-1] != SSH_END or lines.count(SSH_END) != 1:
        raise Fail("the tag's signature is not the last thing in it")
    return headers, "\n".join(lines[begins[0]:]) + "\n"


def run_git(repo, *args, config=()):
    cmd = ["git", "-C", repo]
    for c in config:
        cmd += ["-c", c]
    return subprocess.run(cmd + list(args), capture_output=True, text=True)


def git_out(repo, *args):
    r = run_git(repo, *args)
    if r.returncode != 0:
        raise Fail(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def file_at(repo, commit, path):
    r = run_git(repo, "show", f"{commit}:{path}")
    if r.returncode != 0:
        raise Fail(f"{path} is missing at {commit[:12]}")
    return r.stdout


def engine_release(repo, commit):
    """release= in engine/UPSTREAM at the commit: the engine a drop ships. Fail unless it is a
    whole number."""
    m = re.search(r"^release=(\S+)$", file_at(repo, commit, "engine/UPSTREAM"), re.M)
    release = m.group(1).strip("\"'") if m else None
    if release is None or not re.fullmatch(r"[1-9][0-9]*", release):
        raise Fail(f"engine/UPSTREAM at {commit[:12]} names no engine release (release={release})")
    return release


def verify(repo, tag, allowed_signers, kind="any"):
    """Run every check; return (commit, principal). Raises Fail."""
    found, version, _ = parse_name(tag)
    if kind != "any" and found != kind:
        raise Fail(f"{tag} is a {found} tag, not {kind}")
    signer_lines(allowed_signers)
    r = run_git(repo, "rev-parse", "-q", "--verify", f"refs/tags/{tag}")
    if r.returncode != 0:
        raise Fail(f"no tag {tag}")
    # Resolve the ref once and check only this object, so a ref that moves meanwhile can't pair
    # one object's signature with another's commit
    ref = r.stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", ref):
        raise Fail(f"refs/tags/{tag} resolved to {ref!r}, not an object id")
    if git_out(repo, "cat-file", "-t", ref).strip() != "tag":
        raise Fail(f"{tag} is a lightweight tag; a release tag is annotated and signed")
    headers, _ = split_tag_object(git_out(repo, "cat-file", "tag", ref))
    if headers.get("tag") != tag:
        raise Fail(f"the tag object is named {headers.get('tag')!r}, not {tag!r}")
    if headers.get("type") != "commit":
        raise Fail(f"{tag} points at a {headers.get('type')}, not a commit")
    r = run_git(repo, "verify-tag", "--raw", ref,
                config=(f"gpg.ssh.allowedSignersFile={os.path.abspath(allowed_signers)}",))
    if r.returncode != 0:
        detail = (r.stderr.strip().splitlines() or ["no output"])[-1]
        raise Fail(f"the signature does not verify against {allowed_signers}: {detail}")
    m = re.search(r'Good "git" signature for (\S+) with', r.stderr)
    principal = m.group(1) if m else "?"
    commit = headers["object"]
    have = file_at(repo, commit, "VERSION").strip()
    if have != version:
        raise Fail(f"{tag} names {version}, but VERSION at {commit[:12]} is {have}")
    if found == "drop":
        engine_release(repo, commit)
    return commit, principal


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tag")
    ap.add_argument("--allowed-signers", required=True, metavar="FILE")
    ap.add_argument("--repo", default=".", metavar="DIR")
    # Required, so a drop tag can't pass the public route by default
    ap.add_argument("--kind", choices=("public", "drop", "any"), required=True)
    args = ap.parse_args(argv)
    try:
        commit, principal = verify(args.repo, args.tag, args.allowed_signers, args.kind)
        engine = f", engine release {engine_release(args.repo, commit)}" if args.tag.startswith("drop-") else ""
    except Fail as e:
        print(f"::error::{args.tag}: {e}")
        return 1
    print(f"OK {args.tag} -> {commit} signed by {principal}{engine}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
