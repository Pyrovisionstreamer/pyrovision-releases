"""The release.json rules shared by make-release-json.py, check-files.py and summary.py.

Source of the rules: docs/design/release-json.md (DRAFT r7) section 1 (byte rules 1.1, fields
1.2) and section 6 (versionCode), at the product repo's main 898c510e. Standard library only;
runs on the runner's Python 3.12.
"""

import calendar
import hashlib
import json
import os
import re
import time
import unicodedata

MAX_JSON = 256 * 1024
MAX_SIG = 16 * 1024

TOP_KEYS = ("schema", "type", "channel", "kind", "version", "versionCode", "seq", "root_version",
            "date", "source", "notes", "page_url", "targets", "revoked", "files")
SOURCE_KEYS = ("gitea_commit", "export_tree", "export_sha256")
TARGET_KEYS = ("github_repo", "play_track", "store", "linux_repo", "export", "site")
REVOKED_KEYS = ("versionCode", "version", "date")
FILE_KEYS = ("name", "size", "sha256", "kind", "platform", "urls")

# files[] order in the written form: the order of both examples in the design (1.3, 1.4)
KIND_ORDER = ("msi", "msi-store", "setup-exe", "arch-pkg", "deb", "rpm", "apk", "aab",
              "source-bundle", "host-licence", "keyring-pkg")
PLATFORM_RE = re.compile(r"windows-x64|linux-x86_64-arch|debian-13-amd64|fedora-[1-9][0-9]-x86_64"
                         r"|android|any")

# Design 1.2: drop X.Y.Z-eNN (NN 01-98), public X.Y.Z; X <= 2099, Y and Z <= 99, no leading zeros
VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]?)\.(0|[1-9][0-9]?)"
                        r"(?:-e(0[1-9]|[1-8][0-9]|9[0-8]))?")
DATE_RE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})Z")
HEX40_64 = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
HEX64 = re.compile(r"[0-9a-f]{64}")
NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")
REPO_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")


class Bad(Exception):
    """A rule of the design is broken."""


def version_code(version):
    """versionCode of a version string (design section 6); Bad if the string is not valid."""
    m = VERSION_RE.fullmatch(version)
    if not m:
        raise Bad(f"version {version!r} is not X.Y.Z or X.Y.Z-eNN (design 1.2)")
    x, y, z, nn = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
    if x > 2099:
        raise Bad(f"version {version!r}: X is above 2099")
    return x * 1_000_000 + y * 10_000 + z * 100 + (int(nn) if nn else 99)


def parse_tag(tag):
    """What a release tag means: vX.Y.Z is public, drop-X.Y.Z-eNN is a tester drop."""
    if tag.startswith("v"):
        version, kind, channel = tag[1:], "public", "public"
        if "-" in version:
            raise Bad(f"{tag!r}: a public tag is vX.Y.Z")
    elif tag.startswith("drop-"):
        version, kind, channel = tag[5:], "drop", "testers"
        if "-e" not in version:
            raise Bad(f"{tag!r}: a drop tag is drop-X.Y.Z-eNN")
    else:
        raise Bad(f"{tag!r} is not a release tag (vX.Y.Z or drop-X.Y.Z-eNN)")
    code = version_code(version)
    base = version.split("-")[0]
    nn = version.split("-e")[1] if kind == "drop" else None
    return {
        "tag": tag, "kind": kind, "channel": channel, "version": version, "versionCode": code,
        # Arch writes a drop as X.Y.ZeNN, no dot and no dash (design section 6)
        "arch_version": f"{base}e{nn}" if nn else base,
        # release-verify-tag.py's --kind
        "verify_kind": kind,
    }


def spoofs_text(c):
    """The Host's own list (host/app/core/src/update_check.rs spoofs_text): Rust's
    char::is_control is the Unicode Cc category; plus bidi and zero-width characters."""
    o = ord(c)
    return (unicodedata.category(c) == "Cc" or o == 0x061C or 0x200B <= o <= 0x200F
            or 0x202A <= o <= 0x202E or 0x2060 <= o <= 0x2069 or o == 0xFEFF)


def check_notes(notes):
    if not isinstance(notes, str):
        raise Bad("notes is not a string")
    if len(notes) > 4000:  # a Python str counts Unicode scalar values
        raise Bad(f"notes has {len(notes)} characters; at most 4000")
    for c in notes:
        if c != "\n" and spoofs_text(c):
            raise Bad(f"notes holds the character U+{ord(c):04X} (control, bidi or zero-width)")


def check_date(s, what="date"):
    m = DATE_RE.fullmatch(s) if isinstance(s, str) else None
    if not m:
        raise Bad(f"{what} {s!r} is not YYYY-MM-DDTHH:MM:SSZ")
    y, mo, d, h, mi, se = (int(g) for g in m.groups())
    if not (1 <= mo <= 12 and 1 <= d <= calendar.monthrange(y, mo)[1] and h < 24 and mi < 60
            and se < 60):
        raise Bad(f"{what} {s!r} is not a real date and time")


def _int(v, what, low=0, high=2**53 - 1):
    # bool is an int in Python; JSON true is not a number
    if type(v) is not int or not low <= v <= high:
        raise Bad(f"{what} must be an integer in {low}..{high}, not {v!r}")
    return v


def _str(v, what):
    if not isinstance(v, str):
        raise Bad(f"{what} must be a string, not {v!r}")
    return v


def _keys(obj, keys, what):
    if not isinstance(obj, dict):
        raise Bad(f"{what} is not an object")
    missing = [k for k in keys if k not in obj]
    if missing:
        raise Bad(f"{what} lacks {', '.join(missing)}")


def _dot_segment(url):
    """A "." or ".." path segment: the Host's URL parser resolves them (url crate, WHATWG), so
    "/Owner/../evil/x" reads as "/evil/x" there (review 2, L1). validate() refuses a literal
    "." or ".." segment only; "%2e%2e", "//", an upper-case host and a trailing-dot host pass it
    and are refused by check_pins, which publish always runs (review 3, L6)."""
    path = url.split("://", 1)[-1].partition("/")[2]
    return any(s in (".", "..") for s in path.split("/"))


def _https(url, name):
    if not isinstance(url, str) or not re.fullmatch(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9._~/%-]+", url):
        raise Bad(f"url {url!r} is not a plain https URL")
    if _dot_segment(url):
        raise Bad(f"url {url!r} has a . or .. path segment")
    if url.rsplit("/", 1)[1] != name:
        raise Bad(f"url {url!r} does not end with the file name {name}")


def validate(m):
    """Every field rule of design 1.2 that needs no network and no keys. Unknown fields are
    allowed here (the Host ignores them) but the writer never writes one."""
    _keys(m, TOP_KEYS, "release.json")
    if _int(m["schema"], "schema") != 2:
        raise Bad("schema is not 2")
    if m["type"] != "pyrovision-release":
        raise Bad("type is not pyrovision-release")
    _no_surrogates(m)
    pairs = {"testers": "drop", "public": "public"}
    if not isinstance(m["channel"], str) or m["channel"] not in pairs or pairs[m["channel"]] != m["kind"]:
        raise Bad(f"channel {m['channel']!r} with kind {m['kind']!r}: testers goes with drop, "
                  "public with public")
    code = version_code(_str(m["version"], "version"))
    if ("-e" in m["version"]) != (m["kind"] == "drop"):
        raise Bad(f"version {m['version']} does not fit kind {m['kind']}")
    if _int(m["versionCode"], "versionCode") != code:
        raise Bad(f"versionCode {m['versionCode']} is not {code} (from version {m['version']})")
    _int(m["seq"], "seq", 1)
    _int(m["root_version"], "root_version", 1)
    check_date(m["date"])
    _keys(m["source"], SOURCE_KEYS, "source")
    for k in ("gitea_commit", "export_tree"):
        if not isinstance(m["source"][k], str) or not HEX40_64.fullmatch(m["source"][k]):
            raise Bad(f"source.{k} is not 40 or 64 lowercase hex")
    if not isinstance(m["source"]["export_sha256"], str) or not HEX64.fullmatch(m["source"]["export_sha256"]):
        raise Bad("source.export_sha256 is not 64 lowercase hex")
    check_notes(m["notes"])
    page = _str(m["page_url"], "page_url")
    if not re.fullmatch(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._/-]+", page) or _dot_segment(page):
        raise Bad(f"page_url {page!r} is not an https page on github.com (no . or .. segment)")
    t = m["targets"]
    _keys(t, TARGET_KEYS, "targets")
    if not isinstance(t["github_repo"], str) or not REPO_NAME_RE.fullmatch(t["github_repo"]):
        raise Bad("targets.github_repo is not a repository name")
    if t["play_track"] not in ("internal", None):
        raise Bad("targets.play_track is not internal or null")
    if t["linux_repo"] not in ("testing", "stable", None):
        raise Bad("targets.linux_repo is not testing, stable or null")
    for k in ("store", "export", "site"):
        if not isinstance(t[k], bool):
            raise Bad(f"targets.{k} is not true or false")
    if not isinstance(m["revoked"], list) or len(m["revoked"]) > 512:
        raise Bad("revoked is not a list of at most 512 entries")
    for r in m["revoked"]:
        _keys(r, REVOKED_KEYS, "a revoked entry")
        if _int(r["versionCode"], "revoked versionCode") != version_code(_str(r["version"], "revoked version")):
            raise Bad(f"revoked entry {r['version']}: versionCode does not match")
        check_date(r["date"], "revoked date")
    files = m["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= 64:
        raise Bad("files is not a list of 1 to 64 entries")
    seen = set()
    for f in files:
        _keys(f, FILE_KEYS, "a files[] entry")
        name = _str(f["name"], "file name")
        if not NAME_RE.fullmatch(name) or len(name.encode()) > 128:
            raise Bad(f"file name {name!r} breaks the name rule ([A-Za-z0-9._-], 1-128 bytes, "
                      "not starting with . or -)")
        if name in seen:
            raise Bad(f"file name {name} is listed twice")
        seen.add(name)
        _int(f["size"], f"size of {name}", 1)
        if not isinstance(f["sha256"], str) or not HEX64.fullmatch(f["sha256"]):
            raise Bad(f"sha256 of {name} is not 64 lowercase hex")
        if f["kind"] not in KIND_ORDER:
            raise Bad(f"kind {f['kind']!r} of {name} is not known")
        if not isinstance(f["platform"], str) or not PLATFORM_RE.fullmatch(f["platform"]):
            raise Bad(f"platform {f['platform']!r} of {name} is not known")
        if not isinstance(f["urls"], list) or not 1 <= len(f["urls"]) <= 3:
            raise Bad(f"{name} has not 1 to 3 urls")
        for u in f["urls"]:
            _https(u, name)
    bundles = [f for f in files if f["kind"] == "source-bundle"]
    if len(bundles) != 1:
        raise Bad("files[] must hold exactly one source-bundle")
    if bundles[0]["sha256"] != m["source"]["export_sha256"]:
        raise Bad("source.export_sha256 differs from the source-bundle's sha256")
    # the Host's pick_msi (release_install.rs) refuses a release with two Windows installers
    if len([f for f in files if f["kind"] == "msi" and f["platform"] == "windows-x64"]) > 1:
        raise Bad("files[] lists two msi files for windows-x64 (the Host's pick_msi refuses it)")
    return m


def _no_surrogates(v):
    """A lone surrogate (JSON "\\ud800") is no Unicode scalar value; the Host's parser refuses
    it, so this does too, in every string at any depth."""
    if isinstance(v, str):
        if any(0xD800 <= ord(c) <= 0xDFFF for c in v):
            raise Bad(f"a string holds a lone surrogate: {v.encode('utf-8', 'backslashreplace')!r}")
    elif isinstance(v, dict):
        for k, x in v.items():
            _no_surrogates(k)
            _no_surrogates(x)
    elif isinstance(v, list):
        for x in v:
            _no_surrogates(x)


# ------------------------------------------------------------------ rules for publishing only
# Kept out of validate(): the daily check, commit-updates.sh and r2-upload.sh read manifests that
# are already published through validate(), and an age limit or a pin change must not make them
# unreadable. check-files.py applies these with --namespace / --next.

PRODUCTION_NAMESPACE = "pyrovision-release"
# The first line of `notes` in a stub round (make-release-json.py --stub): it is in the bytes
# the owner signs, so he sees it in release-sign.sh, and publish refuses it under production.
STUB_MARK = "PYROVISION STUB PAYLOAD (rehearsal only, not the app)"
STUB_FILE_MARK = b"PYROVISION STUB PAYLOAD"
# A signed release.json older than this is refused by publish (review M2): a release the owner
# signed and abandoned is not publishable forever. build.yml keeps the artifacts `files` and
# `release` for 3 days for the same reason: one number, change both together.
MAX_AGE_SECONDS = 72 * 3600
# The build's clock and the publish runner's clock may differ a little
MAX_FUTURE_SECONDS = 10 * 60
# The seq rule (review 4, part A): a seq that was signed and not published is never used again,
# so the next build may skip it (build.yml input seq_after) and publish accepts a gap. At most
# this far above the published seq (or above 0 when nothing is published): a typing slip in
# seq_after stops the build instead of jumping the channel far ahead.
MAX_SEQ_GAP = 1000
# A tag older than this (its tagger date, inside the signed tag object) is not built (the owner's
# decision of 2026-12-11, review 6 M1): the bot's token cannot have an old signed tag built and
# code-signed again. A tagger date more than MAX_FUTURE_SECONDS ahead of the build's clock is
# refused too (else a wrong clock at signing time would make a tag young for good).
MAX_TAG_AGE_SECONDS = 7 * 86400

# The Host's link pins (host/app/core/src/release_manifest.rs at main 898c510e: PKG_HOST,
# GITHUB_OWNER, GITHUB_PUBLIC_REPO, the github_repo list in validate(), pinned_url). Under the
# production namespace these, and only these, are accepted: a release the Host would refuse is
# never signed or published (design 1.2 M9: one off-pin url refuses the whole manifest).
APP_PINS = {
    "pkg_host": "pkg.pyrovision.app",
    "owner": "Pyrovisionstreamer",
    "asset_repo": "pyrovision",
    "github_repos": ("pyrovision-testers", "pyrovision"),
}


def is_stub(m):
    return isinstance(m.get("notes"), str) and m["notes"].startswith(STUB_MARK)


def pins_for(namespace, repo=None, pkg_base=None):
    """The pins a release must keep: the app's under the production namespace (repo and
    pkg_base are then ignored); else the same shape with the rehearsal's own names."""
    if namespace == PRODUCTION_NAMESPACE:
        return dict(APP_PINS)
    if not repo or not pkg_base:
        raise Bad(f"namespace {namespace}: the pins need --repo and --pkg-base")
    owner, _, name = repo.partition("/")
    host = re.fullmatch(r"https://([a-z0-9.-]+)", pkg_base)
    if not re.fullmatch(r"[A-Za-z0-9-]+", owner) or not REPO_NAME_RE.fullmatch(name) or not host:
        raise Bad(f"pins: {repo!r} is not OWNER/NAME or {pkg_base!r} is not https://host")
    return {"pkg_host": host.group(1), "owner": owner, "asset_repo": name, "github_repos": (name,)}


_URL_RE = re.compile(r"https://([a-z0-9.-]+)(/[A-Za-z0-9._~/-]*)")


def _segments(url):
    """(host, [path segments]) of a URL the Host would read back unchanged: https, lowercase
    host, no user info, port, query, fragment, percent sign or backslash; else Bad."""
    if not isinstance(url, str) or len(url) > 2048:
        raise Bad(f"url {url!r} is not a string of at most 2048 characters")
    m = _URL_RE.fullmatch(url)
    if not m:
        raise Bad(f"url {url!r} is not a plain https URL (no user, port, query, fragment, %)")
    return m.group(1), m.group(2)[1:].split("/")


def check_pins(m, pins):
    """The Host's link rules (release_manifest.rs validate, pinned_url) with these pins."""
    host, segs = _segments(m["page_url"])
    if (host != "github.com" or len(segs) < 2 or segs[0] != pins["owner"] or "" in segs
            or "." in segs or ".." in segs):
        raise Bad(f"page_url {m['page_url']} is not a github.com page under /{pins['owner']}/")
    if m["targets"]["github_repo"] not in pins["github_repos"]:
        raise Bad(f"targets.github_repo {m['targets']['github_repo']!r} is not one of "
                  f"{', '.join(pins['github_repos'])} (the Host refuses it)")
    for f in m["files"]:
        for u in f["urls"]:
            host, segs = _segments(u)
            if "." in segs or ".." in segs:
                raise Bad(f"url {u} of {f['name']} has a . or .. path segment")
            if host == pins["pkg_host"]:
                ok = segs in (["releases", m["version"], f["name"]], ["source", f["name"]])
            elif host == "github.com" and m["channel"] == "public":
                ok = (len(segs) == 6 and segs[:4] == [pins["owner"], pins["asset_repo"], "releases",
                                                      "download"]
                      and bool(NAME_RE.fullmatch(segs[4])) and segs[5] == f["name"])
            else:
                ok = False
            if not ok:
                raise Bad(f"url {u} of {f['name']} is off the pins ({pins['pkg_host']}/releases/"
                          f"{m['version']}/, {pins['pkg_host']}/source/"
                          + (f", github.com/{pins['owner']}/{pins['asset_repo']}/releases/download/"
                             if m["channel"] == "public" else "") + ")")


def check_namespace(m, namespace, file_dirs=()):
    """A stub never goes out under the production namespace (review H2): neither by the mark in
    the signed notes nor by a stub file among the release files."""
    if namespace != PRODUCTION_NAMESPACE:
        return
    if is_stub(m):
        raise Bad(f"a STUB PAYLOAD release under the production namespace {namespace}")
    for d in file_dirs:
        for f in m["files"]:
            with open(os.path.join(d, f["name"]), "rb") as fh:
                if STUB_FILE_MARK in fh.read(1 << 20):
                    raise Bad(f"{f['name']} is a STUB PAYLOAD file; production namespace {namespace}")


def epoch(s):
    check_date(s)
    return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))


def check_next(m, published, now):
    """Publish only a release newer than the published one, never an old signed one (review M2,
    review 4 seq rule). published: the channel's manifest now on `updates`, or None. Same root:
    seq above the published seq, by at most MAX_SEQ_GAP (a gap is a seq signed and abandoned:
    burned, never reused), and date later than the published date. Nothing published: seq 1 to
    MAX_SEQ_GAP. And date no older than MAX_AGE_SECONDS at `now` (epoch seconds), and not in the
    future. The Host has exactly one msi for windows-x64 to install (pick_msi)."""
    if published is not None:
        if m["root_version"] == published["root_version"]:
            if m["seq"] <= published["seq"]:
                raise Bad(f"seq {m['seq']} is not above the published {published['seq']}: "
                          "a release.json made before another was published (build again)")
            if m["seq"] > published["seq"] + MAX_SEQ_GAP:
                raise Bad(f"seq {m['seq']} is more than {MAX_SEQ_GAP} above the published "
                          f"{published['seq']}")
        if m["root_version"] < published["root_version"]:
            raise Bad(f"root_version {m['root_version']} is below the published one")
        if epoch(m["date"]) <= epoch(published["date"]):
            raise Bad(f"date {m['date']} is not after the published {published['date']}")
    elif m["seq"] > MAX_SEQ_GAP:
        raise Bad(f"seq {m['seq']}: nothing is published on {m['channel']}, so it must be 1 to "
                  f"{MAX_SEQ_GAP}")
    age = now - epoch(m["date"])
    if age > MAX_AGE_SECONDS:
        raise Bad(f"release.json was written {age // 3600} hours ago; at most "
                  f"{MAX_AGE_SECONDS // 3600} (build again and sign the new one)")
    if age < -MAX_FUTURE_SECONDS:
        raise Bad(f"release.json's date {m['date']} is in the future")
    if len([f for f in m["files"] if f["kind"] == "msi" and f["platform"] == "windows-x64"]) != 1:
        raise Bad("files[] has no msi for windows-x64 (the Host's pick_msi needs exactly one)")


def _ordered(obj, keys):
    return {k: obj[k] for k in keys}


def dumps(m):
    """The writer's one fixed form (design 1.1): UTF-8, no BOM, LF, 2-space indent, keys in the
    design's order, non-ASCII as UTF-8, one final LF. Validates first; writes no unknown key."""
    validate(m)
    out = _ordered(m, TOP_KEYS)
    out["source"] = _ordered(m["source"], SOURCE_KEYS)
    out["targets"] = _ordered(m["targets"], TARGET_KEYS)
    out["revoked"] = [_ordered(r, REVOKED_KEYS) for r in m["revoked"]]
    out["files"] = [_ordered(f, FILE_KEYS) for f in m["files"]]
    data = (json.dumps(out, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if len(data) > MAX_JSON:
        raise Bad(f"release.json would be {len(data)} bytes; at most {MAX_JSON}")
    return data


def _no_dupes(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise Bad(f"duplicate key {k!r}")
        d[k] = v
    return d


def _no_constant(name):
    raise Bad(f"{name} is not JSON")


def loads(data):
    """Parse release.json bytes as strictly as the Host's byte rules (1.1): size, UTF-8, no BOM,
    no NUL, no duplicate key at any level. Then validate."""
    if len(data) > MAX_JSON:
        raise Bad(f"release.json is {len(data)} bytes; at most {MAX_JSON}")
    if data.startswith(b"\xef\xbb\xbf"):
        raise Bad("release.json starts with a BOM")
    if b"\x00" in data:
        raise Bad("release.json holds a NUL byte")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise Bad(f"release.json is not UTF-8: {e}")
    try:
        m = json.loads(text, object_pairs_hook=_no_dupes, parse_constant=_no_constant)
    except json.JSONDecodeError as e:
        raise Bad(f"release.json is not JSON: {e}")
    return validate(m)


def read(path):
    with open(path, "rb") as f:
        data = f.read()
    return data, loads(data)


def pair(m):
    """Manifests are ordered by (root_version, seq) (design 4.3)."""
    return (m["root_version"], m["seq"])


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()
