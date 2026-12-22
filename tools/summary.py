#!/usr/bin/env python3
"""What the owner reads before approving a publish, and the release page's notes.

    summary.py RELEASE_JSON [--warn TEXT]... [--run N --run-date DATE]
        Markdown for $GITHUB_STEP_SUMMARY and for release-sign.sh: version, channel, source
        commit, the build run, every file with every address it will be downloaded from, and
        the first 12 characters of release.json's SHA-256 (the same 12 release-sign.sh prints).
    summary.py RELEASE_JSON --page-notes --source-repo OWNER/NAME --principal P --namespace N
        Markdown for the release page.
Reads release.json with the design's rules (it refuses one that breaks them). Standard library.
"""

import argparse
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import releasejson as rj  # noqa: E402


def fenced(text):
    """text in a code fence no line of it can close (the notes are the owner's tag message, but
    the page must show them as they are)."""
    longest = max((len(r) for r in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def tag_of(m):
    return ("v" if m["kind"] == "public" else "drop-") + m["version"]


def platforms(m):
    """The platforms the signed notes name; [] for a published file whose notes have no such line
    (check-files.py --next refuses one before it is published)."""
    try:
        return rj.platforms_of(m["notes"])
    except rj.Bad:
        return []


def missing_platforms(m):
    """The platforms the signed notes leave out, for a reader: "Windows", or ""."""
    named = platforms(m)
    return ", ".join(p.capitalize() for p in rj.PLATFORMS if p not in named) if named else ""


def approval(data, m, warns, run=None, run_date=None):
    out = []
    without = missing_platforms(m)
    if rj.is_stub(m):
        warns = ["STUB PAYLOAD: rehearsal files, not the app (the first line of the notes says so)"] + list(warns)
    for w in warns:
        out.append(f"> **WARNING: {w}**\n")
    out += [
        "## Release to approve",
        "",
        f"**release.json SHA-256 starts `{rj.sha256_bytes(data)[:12]}`**: the same 12 characters "
        "as release-sign.sh printed. Different: reject.",
        "",
        "| | |",
        "|---|---|",
        f"| version | `{m['version']}` (versionCode {m['versionCode']}) |",
        f"| channel, kind | {m['channel']}, {m['kind']} |",
        f"| tag | `{tag_of(m)}` |",
        f"| platforms | {', '.join(platforms(m)) or '**the notes do not say**'}"
        + (f"; **nothing for {without}**" if without else "") + " |",
        f"| seq, root_version | {m['seq']}, {m['root_version']} |",
        f"| source commit (Gitea) | `{m['source']['gitea_commit']}` |",
        f"| snapshot tree | `{m['source']['export_tree']}` |",
        f"| date written | {m['date']} (publish refuses it after {rj.MAX_AGE_SECONDS // 3600} hours) |",
    ]
    if run:
        out.append(f"| build run | {run}, started {run_date or '?'} |")
    out += [
        f"| revoked | {len(m['revoked'])} entries |",
        "",
        "| file | bytes | sha256 (first 12) |",
        "|---|---:|---|",
    ]
    for f in m["files"]:
        out.append(f"| `{f['name']}` | {f['size']:,} | `{f['sha256'][:12]}` |")
    # every address, so a wrong host or repo is seen before the key is touched (review M6)
    out += ["", f"Page: `{m['page_url']}`; targets.github_repo `{m['targets']['github_repo']}`", "",
            "Download addresses:", "", "```text"]
    for f in m["files"]:
        out += f["urls"]
    out += ["```", "", "Notes (your signed tag's message):", "", fenced(m["notes"]), ""]
    return "\n".join(out)


def page_notes(m, source_repo, principal, namespace):
    tag = tag_of(m)
    json_name = "release.json"
    without = missing_platforms(m)
    return "\n".join([
        fenced(m["notes"]),  # the notes are plain text; never markdown on the public page
        "",
        *([f"This release has no files for {without}.", ""] if without else []),
        "---",
        f"Source: signed tag [`{tag}`](https://github.com/{source_repo}/tree/{tag}), "
        f"snapshot tree `{m['source']['export_tree']}`; source bundle attached.",
        "",
        "Check what you downloaded (OpenSSH 8.2 or later). `allowed_signers` is attached for "
        "convenience; a key list from this same page proves nothing alone, so compare its key "
        "with a copy you got elsewhere (the `main` branch of this repo, or an earlier release):",
        "",
        "```",
        f"ssh-keygen -Y verify -f allowed_signers -I {principal} -n {namespace} \\",
        f"  -s {json_name}.sig < {json_name}",
        "sha256sum <file>    # compare with the file's sha256 in release.json",
        "```",
        "",
    ])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("release_json")
    ap.add_argument("--warn", action="append", default=[])
    ap.add_argument("--run", help="the build run's number (shown in the approval summary)")
    ap.add_argument("--run-date", help="when the build run started")
    ap.add_argument("--page-notes", action="store_true")
    ap.add_argument("--source-repo")
    ap.add_argument("--principal", default="release@pyrovision.app")
    ap.add_argument("--namespace", default="pyrovision-release")
    a = ap.parse_args(argv)
    try:
        data, m = rj.read(a.release_json)
    except (rj.Bad, OSError) as e:
        print(f"::error::summary: {e}")
        return 1
    if a.page_notes:
        if not a.source_repo:
            ap.error("--page-notes needs --source-repo")
        print(page_notes(m, a.source_repo, a.principal, a.namespace))
    else:
        print(approval(data, m, a.warn, a.run, a.run_date))
    return 0


if __name__ == "__main__":
    sys.exit(main())
