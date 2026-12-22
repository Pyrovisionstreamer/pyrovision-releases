#!/usr/bin/env python3
"""Write release.json for one build, in the design's fixed form (release-json.md section 1).

    make-release-json.py check-tag TAG
        Print the tag's meaning as key=value lines (for $GITHUB_OUTPUT); exit 1 if it is not a
        release tag by the design's rules.

    make-release-json.py platforms TAG --tag-object FILE
        Print the platforms the tag's message names as key=value lines (for $GITHUB_OUTPUT):
        platforms=linux android, windows=0, linux=1, android=1. The build jobs run by these.

    make-release-json.py check-snapshot TAG --repo DIR --commit SHA --notes FILE
        --allowed-signers FILE --signing-pub FILE
        release-cut.sh's checks before the key is touched (check_snapshot below).

    make-release-json.py build --tag TAG --repo OWNER/NAME --commit SHA --tree SHA
        --tag-object FILE --commit-object FILE --files DIR --published DIR --roots DIR
        --out FILE --namespace NS [--date YYYY-MM-DDTHH:MM:SSZ] [--pkg-base URL] [--stub] [--seq-after N]

    make-release-json.py check-fresh TAG --tag-object FILE --published DIR [--seq-after N]
        The build's gate before any signing job (check_fresh below): the tag is above what is
        published and was signed at most MAX_TAG_AGE_SECONDS ago. --now EPOCH for the tests.

    make-release-json.py check-regular TAG --repo DIR --commit SHA
        VERSION (and engine/UPSTREAM for a drop) are regular files in the commit's tree, not a
        symlink, a submodule or a path through one (review 4, L5): the build's tag check.

Where each field comes from (plan section 4.5):
  version, versionCode, channel, kind   the tag name
  seq, revoked                          DIR/v2 of the published `updates` branch (--published):
                                        last seq of the channel plus one (1 when the channel has
                                        none), or --seq-after plus one when that is higher (a
                                        seq signed and never published is skipped: README, "The
                                        seq rule"); revoked carried forward
  root_version                          the newest root in --roots (root/ on main), checked by
                                        check-root.py: publish puts a new root on `updates` just
                                        before the first release that names it. 1 when the
                                        namespace has no root (a rehearsal)
  date                                  the build's clock (or --date)
  source.gitea_commit                   the snapshot commit's message ("snapshot of <40 hex>")
  source.export_tree                    the tagged commit's tree (--tree)
  source.export_sha256                  the source bundle in --files
  notes                                 the signed tag's message (--tag-object, raw tag object);
                                        with --stub, first the line STUB_MARK (releasejson.py)
  page_url                              the release page in --repo
  targets                               TARGETS below, github_repo = --repo's name
  files                                 every file in --files: name, size, SHA-256; kind,
                                        platform and urls from the name (FILE_TABLE below)
Unknown file names, a version not above every published one, and any broken rule stop it. So do
a URL off the pins of --namespace (the app's own pins under the production namespace) and
--stub with the production namespace.
"""

import argparse
import datetime
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import releasejson as rj  # noqa: E402

PKG_BASE = "https://pkg.pyrovision.app"

# "display and audit only" (design 1.2); values as the design's two examples, github_repo from
# --repo. These claim what a release is published to; this pipeline itself does only GitHub
# and R2 (OPEN.md).
TARGETS = {
    "drop": {"play_track": "internal", "store": False, "linux_repo": "testing", "export": False,
             "site": False},
    "public": {"play_track": "internal", "store": True, "linux_repo": "stable", "export": True,
               "site": True},
}


def file_table(t):
    """(regex of the name, kind, platform or None for "from the match", channels) for tag t."""
    v, a = re.escape(t["version"]), re.escape(t["arch_version"])
    both, public = ("drop", "public"), ("public",)
    return [
        (rf"Pyrovision-Host-{v}-x64\.msi", "msi", "windows-x64", both),
        (rf"Pyrovision-Host-{v}-x64-store\.msi", "msi-store", "windows-x64", both),
        (rf"Pyrovision-Host-{v}-x64-setup\.exe", "setup-exe", "windows-x64", both),
        (rf"pyrovision-{a}-[1-9][0-9]{{0,3}}-x86_64\.pkg\.tar\.zst", "arch-pkg", "linux-x86_64-arch", both),
        # deb and rpm write a drop with "~" (design section 6), which no file name may hold:
        # public only until that is settled (OPEN.md)
        (rf"pyrovision_{v}-[1-9][0-9]{{0,3}}_amd64\.deb", "deb", "debian-13-amd64", public),
        (rf"pyrovision-{v}-[1-9][0-9]{{0,3}}\.fc([1-9][0-9])\.x86_64\.rpm", "rpm", None, public),
        (rf"pyrovision-tv-{v}\.apk", "apk", "android", both),
        (rf"pyrovision-tv-{v}\.aab", "aab", "android", both),
        (rf"pyrovision-source-{v}\.tar\.gz", "source-bundle", "any", both),
        (rf"pyrovision-engine-source-{v}\.tar\.zst", "engine-source", "any", both),
        (rf"pyrovision-tv-source-{v}\.tar\.zst", "tv-source", "any", both),
        (r"Pyrovision-Host-LICENSE\.txt", "host-licence", "any", both),
    ]


def describe(name, t, owner, repo, pkg_base):
    """kind, platform and urls of one file, from its name."""
    for pattern, kind, platform, kinds in file_table(t):
        m = re.fullmatch(pattern, name)
        if not m:
            continue
        if t["kind"] not in kinds:
            raise rj.Bad(f"{name}: a {kind} file is not released on a {t['kind']} yet")
        if platform is None:
            platform = f"fedora-{m.group(1)}-x86_64"
        if kind in ("source-bundle", "engine-source", "tv-source"):
            urls = [f"{pkg_base}/source/{name}"]
        else:
            urls = [f"{pkg_base}/releases/{t['version']}/{name}"]
        # The design's public example gives the main installer a GitHub link too; drops list
        # only R2 (design 1.2 urls)
        if kind == "msi" and t["kind"] == "public":
            urls.append(f"https://github.com/{owner}/{repo}/releases/download/{t['tag']}/{name}")
        return kind, platform, urls
    raise rj.Bad(f"{name}: no file of this name belongs in release {t['tag']}")


def message_of(obj_text):
    """The message of a raw git tag or commit object (text after the header block), without a
    trailing SSH signature block."""
    head, sep, body = obj_text.partition("\n\n")
    if not sep:
        return ""
    lines = body.split("\n")
    if "-----BEGIN SSH SIGNATURE-----" in lines:
        lines = lines[:lines.index("-----BEGIN SSH SIGNATURE-----")]
    return "\n".join(lines)


def header(obj_text, key):
    for line in obj_text.partition("\n\n")[0].split("\n"):
        k, _, v = line.partition(" ")
        if k == key:
            return v
    return None


def gitea_commit_of(commit_text):
    first = message_of(commit_text).split("\n", 1)[0]
    m = re.search(r"\bsnapshot of ([0-9a-f]{12,64})\b", first)
    if not m:
        raise rj.Bad(f"the snapshot commit's first line names no Gitea commit: {first!r}")
    if not rj.HEX40_64.fullmatch(m.group(1)):
        raise rj.Bad(f"the snapshot commit names {m.group(1)!r}: release.json needs the full id "
                     "(public-export.py writes 12 characters today; plan section 4.5)")
    return m.group(1)


def published(pub_dir):
    """{channel: manifest} from DIR/v2 of the updates branch."""
    v2 = os.path.join(pub_dir, "v2")
    out = {}
    for ch in ("testers", "public"):
        p = os.path.join(v2, f"{ch}.json")
        if os.path.exists(p):
            _, m = rj.read(p)
            if m["channel"] != ch:
                raise rj.Bad(f"{p} says channel {m['channel']}")
            out[ch] = m
    return out


def above_published(t, pub, seq_after=None):
    """The version rule and the seq rule against the published manifests (pub, from `updates`):
    the tag's versionCode is above every channel's, and seq = 1 + the higher of the channel's
    published seq and seq_after, at most MAX_SEQ_GAP above the published one. Returns (the
    channel's published manifest or None, seq). Used twice: by check-fresh in the build's tag
    check, before any signing job (review 6 M1), and again when release.json is written."""
    for ch, m in pub.items():
        if m["versionCode"] >= t["versionCode"]:
            raise rj.Bad(f"{t['version']} is not above {m['version']}, published on {ch}")
    prev = pub.get(t["channel"])
    base = prev["seq"] if prev else 0
    seq = 1 + max(base, seq_after or 0)
    if seq > base + rj.MAX_SEQ_GAP:
        raise rj.Bad(f"seq_after {seq_after} is too far above the published seq {base} "
                     f"(at most {base + rj.MAX_SEQ_GAP - 1})")
    return prev, seq


def tagger_epoch(tag_text):
    """The tagger date (seconds) of a raw tag object: inside the bytes the tag signature covers."""
    m = re.fullmatch(r".* <[^<>\n]*> ([0-9]{1,12}) [+-][0-9]{4}", header(tag_text, "tagger") or "")
    if not m:
        raise rj.Bad("the tag object has no tagger date")
    return int(m.group(1))


def check_fresh(tag, tag_text, pub, now, seq_after=None):
    """The build's gate before any signing job (owner's decision of 2026-12-11, review 6 M1):
    the tag is above what is published (above_published, against `updates` as it is now) and
    its tagger date is at most MAX_TAG_AGE_SECONDS old (and not ahead of the clock). A re-run of
    a build that failed before its release was published passes while the tag is young; a tag
    of a published version, or of any older one, never does. Returns the tag's age in seconds."""
    t = rj.parse_tag(tag)
    if header(tag_text, "tag") != tag:
        raise rj.Bad(f"the tag object is not the tag object of {tag}")
    above_published(t, pub, seq_after)
    age = now - tagger_epoch(tag_text)
    if age > rj.MAX_TAG_AGE_SECONDS:
        raise rj.Bad(f"{tag} was signed {age // 86400} days ago: a tag older than "
                     f"{rj.MAX_TAG_AGE_SECONDS // 86400} days is not built (cut a new version)")
    if age < -rj.MAX_FUTURE_SECONDS:
        raise rj.Bad(f"{tag}'s tagger date is {-age} seconds ahead of this clock")
    return age


def build(tag, owner, repo, date, gitea_commit, export_tree, notes, files, pub, root,
          pkg_base=PKG_BASE, stub=False, namespace=None, seq_after=None):
    """release.json bytes. files: [(name, size, sha256)]. pub: {channel: published manifest}.
    root: the newest root's number, or None. seq_after: build.yml's input (the seq
    rule): seq = 1 + the higher of it and the published seq, at most MAX_SEQ_GAP above that."""
    t = rj.parse_tag(tag)
    if stub:
        if namespace == rj.PRODUCTION_NAMESPACE:
            raise rj.Bad(f"--stub with the production namespace {namespace}: a stub never goes to users")
        notes = rj.STUB_MARK + "\n\n" + notes
    prev, seq = above_published(t, pub, seq_after)
    root_version = root if root is not None else 1
    if prev and prev["root_version"] > root_version:
        raise rj.Bad(f"the published {t['channel']} manifest names root {prev['root_version']}, "
                     f"but the newest root found is {root_version}")
    entries = []
    for name, size, sha in files:
        kind, platform, urls = describe(name, t, owner, repo, pkg_base)
        entries.append({"name": name, "size": size, "sha256": sha, "kind": kind,
                        "platform": platform, "urls": urls})
    entries.sort(key=lambda e: (rj.KIND_ORDER.index(e["kind"]), e["name"]))
    bundles = [e for e in entries if e["kind"] == "source-bundle"]
    if len(bundles) != 1:
        raise rj.Bad("the build made no source bundle (pyrovision-source-<version>.tar.gz)")
    m = {
        "schema": 2,
        "type": "pyrovision-release",
        "channel": t["channel"],
        "kind": t["kind"],
        "version": t["version"],
        "versionCode": t["versionCode"],
        "seq": seq,
        "root_version": root_version,
        "date": date,
        "source": {"gitea_commit": gitea_commit, "export_tree": export_tree,
                   "export_sha256": bundles[0]["sha256"]},
        "notes": notes,
        "page_url": f"https://github.com/{owner}/{repo}/releases/tag/{tag}",
        "targets": {"github_repo": repo, **TARGETS[t["kind"]]},
        "revoked": list(prev["revoked"]) if prev else [],
        "files": entries,
    }
    data = rj.dumps(m)
    rj.check_platforms(m)
    if namespace is not None:
        rj.check_pins(m, rj.pins_for(namespace, f"{owner}/{repo}", pkg_base))
    return data


def scan(files_dir):
    out = []
    for name in sorted(os.listdir(files_dir)):
        p = os.path.join(files_dir, name)
        if os.path.islink(p) or not os.path.isfile(p):
            raise rj.Bad(f"{p} is not a regular file")
        out.append((name, os.path.getsize(p), rj.sha256_file(p)))
    return out


def _tool(name):
    """The tool NAME of this folder, as a module."""
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
    spec = importlib.util.spec_from_file_location(name[:-3].replace("-", "_"), path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _verifier():
    """The unchanged copy of the product repo's tag checker: check-snapshot uses its own rules,
    so a commit that passes here passes there."""
    return _tool("release-verify-tag.py")


def regular_files(tag, repo, commit):
    """The files the tag check reads (VERSION, and engine/UPSTREAM for a drop) must be regular
    files (mode 100644) in the commit's tree (review 4, L5). The verifier reads them with
    `git show COMMIT:PATH`, which gives a symlink's target text, while a checkout follows the
    link: a VERSION link could make the two disagree. A path through a symlinked folder or a
    submodule is not in the tree at all and fails here too. Returns the paths checked."""
    v = _verifier()
    try:
        kind, _, _ = v.parse_name(tag)
        paths = ["VERSION"] + (["engine/UPSTREAM"] if kind == "drop" else [])
        lines = [v.git_out(repo, "ls-tree", "--full-tree", commit, "--", p).rstrip("\n") for p in paths]
    except v.Fail as e:
        raise rj.Bad(str(e))
    for path, line in zip(paths, lines):
        mode, _, rest = line.partition(" ")
        kind, _, rest = rest.partition(" ")
        name = rest.partition("\t")[2]
        if mode != "100644" or kind != "blob" or name != path:
            what = {"120000": "a symlink", "160000": "a submodule", "100755": "an executable file"}.get(
                mode, "not in the tree" if not line else f"mode {mode}")
            raise rj.Bad(f"{path} at {commit[:12]} is {what}: it must be a regular file (mode 100644)")
    return paths


def check_snapshot(tag, repo, commit, notes_path, signers, signing_pub):
    """Everything release-cut.sh can check before the key signs a tag (review 2, M-a, M-d):
    the tag name (the design's rules and the verifier's), the commit is a snapshot commit of
    this version (first line "Pyrovision X.Y.Z, snapshot of <40 or 64 hex>", the form the build
    reads), VERSION and, for a drop, engine/UPSTREAM at the commit as the verifier reads them,
    the notes file as release.json will need it, and the signing key listed for git in the
    allowed signers file."""
    t = rj.parse_tag(tag)
    v = _verifier()
    try:
        kind, version, _ = v.parse_name(tag)
        v.signer_lines(signers)
        if not rj.HEX40_64.fullmatch(commit):
            raise v.Fail(f"{commit!r} is not a full commit id")
        commit_text = v.git_out(repo, "cat-file", "commit", commit)
        have = v.file_at(repo, commit, "VERSION").strip()
        if have != version:
            raise v.Fail(f"{tag} names {version}, but VERSION at {commit[:12]} is {have}")
        if kind == "drop":
            v.engine_release(repo, commit)
    except v.Fail as e:
        raise rj.Bad(str(e))
    regular_files(tag, repo, commit)
    first = message_of(commit_text).split("\n", 1)[0]
    gitea = gitea_commit_of(commit_text)
    if first != f"Pyrovision {version}, snapshot of {gitea}":
        raise rj.Bad(f"the commit at main is not the snapshot of {version}: its first line is "
                     f"{first!r}, not 'Pyrovision {version}, snapshot of <40 hex>'")
    with open(notes_path, "rb") as f:
        raw = f.read()
    try:
        notes = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise rj.Bad(f"the notes file {notes_path} is not UTF-8")
    if not notes:
        raise rj.Bad(f"the notes file {notes_path} is empty")
    rj.check_notes(notes)
    rj.platforms_of(notes)
    with open(signing_pub) as f:
        pub = f.read().split()
    if len(pub) < 2:
        raise rj.Bad(f"{signing_pub} is not a public key line")
    listed = False
    for line in v.signer_lines(signers):
        if f" {pub[0]} {pub[1]}" not in f" {line} ":
            continue
        m = re.search(r'namespaces="([^"]*)"', line)
        if m is None or "git" in m.group(1).split(","):
            listed = True
    if not listed:
        raise rj.Bad(f"the key {signing_pub} is not in {signers} for git tags: a tag it signs "
                     "would not verify")
    return t, gitea


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check-tag")
    c.add_argument("tag")
    p = sub.add_parser("platforms")
    p.add_argument("tag")
    p.add_argument("--tag-object", required=True, metavar="FILE")
    s = sub.add_parser("check-snapshot")
    s.add_argument("tag")
    s.add_argument("--repo", required=True, metavar="DIR")
    s.add_argument("--commit", required=True)
    s.add_argument("--notes", required=True, metavar="FILE")
    s.add_argument("--allowed-signers", required=True, metavar="FILE")
    s.add_argument("--signing-pub", required=True, metavar="FILE")
    b = sub.add_parser("build")
    b.add_argument("--tag", required=True)
    b.add_argument("--repo", required=True, metavar="OWNER/NAME")
    b.add_argument("--commit", required=True)
    b.add_argument("--tree", required=True)
    b.add_argument("--tag-object", required=True, metavar="FILE")
    b.add_argument("--commit-object", required=True, metavar="FILE")
    b.add_argument("--files", required=True, metavar="DIR")
    b.add_argument("--published", required=True, metavar="DIR")
    b.add_argument("--roots", required=True, metavar="DIR", help="root/ on main")
    b.add_argument("--out", required=True, metavar="FILE")
    b.add_argument("--date")
    b.add_argument("--pkg-base", default=PKG_BASE)
    b.add_argument("--namespace", required=True, help="the signature's namespace (pins, stub guard)")
    b.add_argument("--stub", action="store_true", help="a rehearsal stub: marks notes, refused in production")
    b.add_argument("--seq-after", type=int, default=None, metavar="N",
                   help="skip every seq up to N (signed and abandoned ones: the seq rule)")
    f = sub.add_parser("check-fresh")
    f.add_argument("tag")
    f.add_argument("--tag-object", required=True, metavar="FILE")
    f.add_argument("--published", required=True, metavar="DIR")
    f.add_argument("--seq-after", type=int, default=None, metavar="N")
    f.add_argument("--now", type=int, default=None, metavar="EPOCH", help="the clock (tests)")
    r = sub.add_parser("check-regular")
    r.add_argument("tag")
    r.add_argument("--repo", required=True, metavar="DIR")
    r.add_argument("--commit", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "check-tag":
            for k, v in rj.parse_tag(a.tag).items():
                print(f"{k}={v}")
            return 0
        if a.cmd == "platforms":
            with open(a.tag_object, encoding="utf-8") as f:
                tag_text = f.read()
            if header(tag_text, "tag") != a.tag:
                raise rj.Bad(f"the tag object is not the tag object of {a.tag}")
            named = rj.platforms_of(message_of(tag_text))
            print(f"platforms={' '.join(named)}")
            for k in rj.PLATFORMS:
                print(f"{k}={int(k in named)}")
            return 0
        if a.cmd == "check-fresh":
            with open(a.tag_object, encoding="utf-8") as f:
                tag_text = f.read()
            pub = published(a.published)
            now = a.now if a.now is not None else int(datetime.datetime.now(datetime.timezone.utc).timestamp())
            age = check_fresh(a.tag, tag_text, pub, now, a.seq_after)
            shown = ", ".join(f"{m['version']} on {ch}" for ch, m in sorted(pub.items())) or "nothing yet"
            print(f"ok {a.tag}: above what is published ({shown}); signed {max(age, 0) // 3600} hours ago")
            return 0
        if a.cmd == "check-regular":
            for path in regular_files(a.tag, a.repo, a.commit):
                print(f"ok {path}: a regular file in the tree at {a.commit[:12]}")
            return 0
        if a.cmd == "check-snapshot":
            t, gitea = check_snapshot(a.tag, a.repo, a.commit, a.notes, a.allowed_signers,
                                      a.signing_pub)
            print(f"ok snapshot: {a.commit} is the snapshot of {t['version'].split('-')[0]} "
                  f"(Gitea {gitea[:12]}); notes and signing key fit")
            return 0
        owner, _, repo = a.repo.partition("/")
        if not re.fullmatch(r"[A-Za-z0-9-]+", owner) or not rj.REPO_NAME_RE.fullmatch(repo):
            raise rj.Bad(f"--repo {a.repo!r} is not OWNER/NAME")
        if not rj.HEX40_64.fullmatch(a.commit) or not rj.HEX40_64.fullmatch(a.tree):
            raise rj.Bad("--commit and --tree must be full object ids")
        if not re.fullmatch(r"https://[A-Za-z0-9.-]+", a.pkg_base):
            raise rj.Bad(f"--pkg-base {a.pkg_base!r} is not https://HOST")
        with open(a.tag_object, encoding="utf-8") as f:
            tag_text = f.read()
        with open(a.commit_object, encoding="utf-8") as f:
            commit_text = f.read()
        # the messages must be the objects the tag check saw
        if header(tag_text, "tag") != a.tag or header(tag_text, "object") != a.commit:
            raise rj.Bad("--tag-object is not the tag object of --tag at --commit")
        if header(commit_text, "tree") != a.tree:
            raise rj.Bad("--commit-object's tree is not --tree")
        notes = message_of(tag_text).rstrip()
        date = a.date or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        pub = published(a.published)
        root = _tool("check-root.py").check(a.roots, a.namespace, os.path.join(a.published, "v2", "root")) or None
        if root is None:
            print("make-release-json: no root for this namespace: root_version 1 (a rehearsal)", file=sys.stderr)
        data = build(a.tag, owner, repo, date, gitea_commit_of(commit_text), a.tree, notes,
                     scan(a.files), pub, root, a.pkg_base, a.stub, a.namespace, a.seq_after)
    except (rj.Bad, OSError, UnicodeDecodeError) as e:
        print(f"::error::make-release-json: {e}")
        return 1
    with open(a.out, "wb") as f:
        f.write(data)
    print(f"wrote {a.out}: {len(data)} bytes, sha256 {rj.sha256_bytes(data)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
