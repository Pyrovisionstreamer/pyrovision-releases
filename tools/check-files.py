#!/usr/bin/env python3
"""Check a release.json, its files, and its place after the published one.

    check-files.py RELEASE_JSON [--files DIR] [--published FILE]
                   [--namespace NS [--repo OWNER/NAME --pkg-base URL]] [--next [--now EPOCH]]

  - release.json passes the design's byte and field rules (release-json.md 1.1, 1.2);
  - with --files: DIR holds exactly the files of files[], each with the listed size and SHA-256;
  - with --published (the channel's manifest now published; a missing file means none yet):
    either the very same bytes (a re-run after a partial publish: nothing to do), or the same
    channel with a higher (root_version, seq) and a higher versionCode. The same pair with other
    bytes is refused (design 4.3);
  - with --namespace: no URL off the pins (the app's own under the production namespace; else
    the same shape with --repo and --pkg-base), and no STUB PAYLOAD under production;
  - with --next (publish only; needs --published): above the published release, by at most
    MAX_SEQ_GAP seq (a gap is a seq signed and never published: the seq rule)
    (releasejson.check_next: a higher seq, a later date, at most 72 hours old, and the complete set
    of files of every platform the notes name).
    The very same bytes as the published file pass (a re-run after a partial publish).
Prints one line per result; exit 0 when all hold, 1 otherwise. Standard library only.
"""

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import releasejson as rj  # noqa: E402


def check_files(m, files_dir):
    listed = {f["name"]: f for f in m["files"]}
    present = set(os.listdir(files_dir))
    extra = sorted(present - set(listed))
    if extra:
        raise rj.Bad(f"{files_dir} holds files release.json does not list: {', '.join(extra)}")
    for name, f in listed.items():
        p = os.path.join(files_dir, name)
        if name not in present or os.path.islink(p) or not os.path.isfile(p):
            raise rj.Bad(f"{name} is missing from {files_dir}")
        size = os.path.getsize(p)
        if size != f["size"]:
            raise rj.Bad(f"{name}: {size} bytes, release.json says {f['size']}")
        sha = rj.sha256_file(p)
        if sha != f["sha256"]:
            raise rj.Bad(f"{name}: sha256 {sha}, release.json says {f['sha256']}")
    return len(listed)


def check_order(data, m, published_path):
    """'first', 'same' or 'newer'; Bad when ours must not replace the published one."""
    if not os.path.exists(published_path):
        return "first"
    with open(published_path, "rb") as f:
        pdata = f.read()
    if pdata == data:
        return "same"
    p = rj.loads(pdata)
    if p["channel"] != m["channel"]:
        raise rj.Bad(f"the published file is channel {p['channel']}, ours {m['channel']}")
    if rj.pair(m) == rj.pair(p):
        raise rj.Bad(f"the published manifest has the same (root_version, seq) {rj.pair(p)} "
                     "with other bytes")
    if rj.pair(m) < rj.pair(p):
        raise rj.Bad(f"ours {rj.pair(m)} is below the published {rj.pair(p)} (root_version, seq)")
    if m["versionCode"] <= p["versionCode"]:
        raise rj.Bad(f"version {m['version']} is not above the published {p['version']}")
    return "newer"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("release_json")
    ap.add_argument("--files", metavar="DIR")
    ap.add_argument("--published", metavar="FILE")
    ap.add_argument("--namespace")
    ap.add_argument("--repo", metavar="OWNER/NAME")
    ap.add_argument("--pkg-base", metavar="URL")
    ap.add_argument("--next", action="store_true")
    ap.add_argument("--now", type=int, help="epoch seconds (tests); default the clock")
    a = ap.parse_args(argv)
    if a.next and not a.published:
        ap.error("--next needs --published")
    try:
        data, m = rj.read(a.release_json)
        print(f"ok rules: {m['channel']} {m['version']} seq {m['seq']} root {m['root_version']}")
        if a.files:
            print(f"ok files: {check_files(m, a.files)} match name, size and sha256")
        if a.published:
            r = check_order(data, m, a.published)
            print({"first": "ok order: nothing published on this channel yet",
                   "same": "ok order: already published, same bytes",
                   "newer": "ok order: above the published manifest"}[r])
        if a.namespace:
            rj.check_namespace(m, a.namespace, [a.files] if a.files else [])
            rj.check_pins(m, rj.pins_for(a.namespace, a.repo, a.pkg_base))
            print(f"ok pins and namespace: {a.namespace}" + (" (STUB PAYLOAD)" if rj.is_stub(m) else ""))
        if a.next:
            if r == "same":
                print("ok next: these bytes are already published (a re-run)")
            else:
                pub = None
                if r == "newer":
                    with open(a.published, "rb") as f:
                        pub = rj.loads(f.read())
                rj.check_next(m, pub, a.now if a.now is not None else int(time.time()))
                print(f"ok next: seq {m['seq']}, written {m['date']}, within "
                      f"{rj.MAX_AGE_SECONDS // 3600} hours")
    except (rj.Bad, OSError) as e:
        print(f"::error::check-files: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
