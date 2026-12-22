#!/usr/bin/env python3
"""Check the root files before they go on branch `updates` and on R2.

    check-root.py DIR --namespace NS [--published DIR] [--signers FILE] [--manifest FILE]

DIR (root/ on main, or v2/root on branch updates) holds 1.json, 1.json.sig, 2.json, 2.json.sig and
so on, with no number left out and nothing else. The rules are the Host's (release_root.rs and
release_sig.rs, design release-json.md 3.1 and 3.2):
  - under the production namespace 1.json is the root the Host has built in (ROOT1_SHA256);
  - root 1 is signed by its own cold key and at least one of its hardware keys;
  - each later root N is signed by the cold key and a hardware key of root N-1, and by those of
    root N itself; every signature is good, by a key of one of the two, and a hardware key's says
    touch and PIN;
  - with --published: what is there has the same bytes (a published root never changes), and DIR
    holds every root that is there;
  - with --signers: the keys in that allowed_signers file are the newest root's release keys, no
    more and no fewer (comments are not compared);
  - with --manifest: that release.json's root_version is the newest root's number.
Prints one line "ok root N: ..." per root and exits 0; a root that is not in the --published folder
ends with "(new)". A rehearsal (any other namespace) needs no root: with DIR missing, or holding the
production root, it prints "no root files" and exits 0; --signers then compares nothing, and
--manifest wants root_version 1.
Standard library and ssh-keygen.
"""

import argparse
import base64
import binascii
import os
import re
import subprocess
import sys
import tempfile
from collections import namedtuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import releasejson as rj  # noqa: E402

# release_root.rs embeds the same bytes (host/app/core at 3e21edd4)
ROOT1_SHA256 = "3ae7d623ca3d274ad79c930b420cf826a40a925d75337bcf817eeefa01b143f4"
MAX_ROOT = 64 * 1024
MAX_ROOT_SIG = 128 * 1024
MAX_BLOCK = 16 * 1024
BEGIN, END = "-----BEGIN SSH SIGNATURE-----", "-----END SSH SIGNATURE-----"
PLAIN, SK = b"ssh-ed25519", b"sk-ssh-ed25519@openssh.com"
TOUCH_AND_PIN = 0x01 | 0x04
FILE_RE = re.compile(r"([1-9][0-9]{0,5})\.json(\.sig)?")
ID_RE = re.compile(r"[A-Za-z0-9-]{1,32}")
# principal, namespaces, key type, key, comment (allowed_signers.template). No other option: with
# cert-authority the listed key would not be the one that signs
SIGNER_RE = re.compile(r'[^\s"#][^\s"]*[ \t]+(?:namespaces="[^"]*"[ \t]+)?([a-z0-9@.-]+)[ \t]+([A-Za-z0-9+/=]+)(?:[ \t].*)?')

ROOT_KEYS = ("schema", "type", "version", "date", "release_keys", "root_keys",
             "release_threshold", "root_rule")

# blob: the key's SSH wire bytes; line: "<type> <base64>"
Key = namedtuple("Key", "id role line blob")
# keys: the root keys; release: the release keys
Root = namedtuple("Root", "version keys release")


def suffix(namespace):
    """The Host's staging build has its own namespace and FIDO applications."""
    return "" if namespace == rj.PRODUCTION_NAMESPACE else "-staging"


def b64(text):
    try:
        data = base64.b64decode(text.encode("ascii"), validate=True)
    except (binascii.Error, ValueError):
        raise rj.Bad("bad base64")
    if base64.b64encode(data).decode() != text:  # the Host refuses loose padding bits
        raise rj.Bad("bad base64")
    return data


def ssh_fields(data, kinds):
    """The fields of SSH wire bytes: "s" a string, "4" a uint32, "1" a byte. Nothing may follow."""
    out, at = [], 0
    for kind in kinds:
        size = {"s": 4, "4": 4, "1": 1}[kind]
        field = data[at:at + size]
        at += size
        if len(field) == size and kind == "s":
            size = int.from_bytes(field, "big")
            field = data[at:at + size]
            at += size
        if len(field) != size:
            raise rj.Bad("SSH data ends too early")
        out.append(field if kind == "s" else int.from_bytes(field, "big"))
    if at != len(data):
        raise rj.Bad("SSH data goes on after its end")
    return out


def exact(obj, keys, what):
    if not isinstance(obj, dict) or set(obj) != set(keys):
        raise rj.Bad(f"{what} does not hold exactly {', '.join(keys)}")


def parse_key(entry, role, applications):
    key_id, line = entry["id"], entry["key"]
    if not isinstance(key_id, str) or not ID_RE.fullmatch(key_id):
        raise rj.Bad(f"bad key id {key_id!r}")
    parts = line.split(" ") if isinstance(line, str) else []
    if len(parts) != 2:
        raise rj.Bad(f"key {key_id} is not '<type> <base64>'")
    want = [PLAIN] if role == "cold" else [SK, applications[role]]
    blob = b64(parts[1])
    if parts[0] == want[0].decode():
        kind, public, *application = ssh_fields(blob, "ss" if role == "cold" else "sss")
        if [kind] + application == want and len(public) == 32:
            return Key(key_id, role, line, blob)
    raise rj.Bad(f"key {key_id} is not a {role} key ({b' '.join(want).decode()})")


def parse_root(data, number, namespace):
    """The root in DATA, which stands at N = NUMBER (release_root.rs parse_root)."""
    r = rj.strict_json(data, MAX_ROOT, f"root {number}")
    exact(r, ROOT_KEYS, f"root {number}")
    for name, want in (("schema", 1), ("type", "pyrovision-root"), ("version", number),
                       ("release_threshold", 1), ("root_rule", "cold+1hardware")):
        if type(r[name]) is not type(want) or r[name] != want:
            raise rj.Bad(f"root {number}: {name} is {r[name]!r}, not {want!r}")
    rj.check_date(r["date"], f"root {number}: date")
    lists = (r["release_keys"], r["root_keys"])
    if not all(isinstance(k, list) for k in lists) or not (1 <= len(lists[0]) <= 4 and 2 <= len(lists[1]) <= 6):
        raise rj.Bad(f"root {number}: wrong number of keys")
    applications = {"release": b"ssh:pyrovision" + suffix(namespace).encode(),
                    "hardware": b"ssh:pyrovision-root" + suffix(namespace).encode()}
    keys = []
    for k in lists[0]:
        exact(k, ("id", "key"), "a release key")
        keys.append(parse_key(k, "release", applications))
    for k in lists[1]:
        exact(k, ("id", "role", "key"), "a root key")
        if k["role"] not in ("cold", "hardware"):
            raise rj.Bad(f"root {number}: role {k['role']!r}")
        keys.append(parse_key(k, k["role"], applications))
    if len({k.id for k in keys}) != len(keys) or len({k.blob for k in keys}) != len(keys):
        raise rj.Bad(f"root {number} lists a key or a key id twice")
    release = [k for k in keys if k.role == "release"]
    keys = [k for k in keys if k.role != "release"]
    roles = [k.role for k in keys]
    if roles.count("cold") != 1 or "hardware" not in roles:
        raise rj.Bad(f"root {number} needs exactly one cold key and at least one hardware key")
    return Root(number, keys, release)


def signatures(sig):
    """[SSHSIG bytes] of a .sig file; only empty lines may stand between its blocks."""
    if len(sig) > MAX_ROOT_SIG:
        raise rj.Bad("the signature file is too large")
    try:
        text = sig.decode("ascii")
    except UnicodeDecodeError:
        raise rj.Bad("the signature file is not text")
    out, cur = [], None
    for line in text.split("\n"):
        if cur is None:
            if line == BEGIN:
                cur = []
            elif line:
                raise rj.Bad("text outside the signature blocks")
        elif line == END:
            if sum(len(c) + 1 for c in cur) + len(BEGIN) + len(END) + 2 > MAX_BLOCK:
                raise rj.Bad("a signature block is too large")
            out.append(b64("".join(c.strip(" \t\r") for c in cur)))
            cur = None
        else:
            cur.append(line)
    if cur is not None or not 2 <= len(out) <= 8:
        raise rj.Bad("not 2 to 8 whole signature blocks")
    return out


def signed_by(data, sig, keys, namespace):
    """The keys of KEYS that signed DATA. Bad when any signature is by another key or is not good."""
    ns = "pyrovision-root" + suffix(namespace)
    by_blob = {k.blob: k for k in keys}
    out = []
    for blob in signatures(sig):
        if blob[:6] != b"SSHSIG":
            raise rj.Bad("not an SSH signature")
        version, public, sig_ns, reserved, hash_alg, made = ssh_fields(blob[6:], "4sssss")
        if (version, sig_ns, reserved, hash_alg) != (1, ns.encode(), b"", b"sha512"):
            raise rj.Bad(f"a signature is not SSHSIG version 1, sha512, in namespace {ns}")
        key = by_blob.get(public)
        if key is None:
            raise rj.Bad("a signature is by a key in none of the roots it may come from")
        if key.role == "hardware":
            kind, _, flags, _ = ssh_fields(made, "ss14")
            if flags & TOUCH_AND_PIN != TOUCH_AND_PIN:
                raise rj.Bad(f"the signature by {key.id} was made without a touch and a PIN")
        else:
            kind, _ = ssh_fields(made, "ss")
        if kind != (SK if key.role == "hardware" else PLAIN):
            raise rj.Bad(f"the signature by {key.id} is of another key type")
        with tempfile.TemporaryDirectory() as work:
            signers, block = os.path.join(work, "signers"), os.path.join(work, "sig")
            with open(signers, "w") as f:
                f.write(f"root {key.line}\n")
            text = base64.b64encode(blob).decode()
            with open(block, "w") as f:
                f.write("\n".join([BEGIN] + [text[i:i + 70] for i in range(0, len(text), 70)] + [END, ""]))
            r = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", signers, "-I", "root", "-n", ns, "-s", block],
                               input=data, capture_output=True)
        if r.returncode != 0:
            raise rj.Bad(f"the signature by {key.id} does not verify")
        out.append(key)
    return out


def need_rule(number, signed, root):
    """The root rule cold+1hardware of ROOT; a key counts once however often it signed."""
    blobs = {k.blob for k in signed}
    roles = {k.role for k in root.keys if k.blob in blobs}
    if roles != {"cold", "hardware"}:
        raise rj.Bad(f"root {number} is not signed by the cold key and a hardware key of root {root.version}")


def verify_chain(files, namespace, pin=None):
    """[[ids that signed root N]] for FILES = [(json, sig)] of roots 1, 2, ..., each checked from
    the one before it. PIN: root 1's SHA-256."""
    if pin is not None and rj.sha256_bytes(files[0][0]) != pin:
        raise rj.Bad(f"root 1 is not the root the Host has built in (SHA-256 {pin[:12]}...)")
    before, out = None, []
    for number, (data, sig) in enumerate(files, 1):
        root = parse_root(data, number, namespace)
        both = [before, root] if before else [root]
        try:
            signed = signed_by(data, sig, [k for r in both for k in r.keys], namespace)
        except rj.Bad as e:
            raise rj.Bad(f"root {number}: {e}")
        for r in both:
            need_rule(number, signed, r)
        out.append(sorted({k.id for k in signed}))
        before = root
    return out


def names_in(folder):
    return sorted(os.listdir(folder)) if os.path.isdir(folder) else []


def read(folder):
    """[(json, sig)] of roots 1..N in FOLDER; Bad for a missing number or any other file."""
    names = names_in(folder)
    found = [FILE_RE.fullmatch(n) for n in names]
    if not names or None in found:
        raise rj.Bad(f"{folder} holds {', '.join(names) or 'nothing'}: only N.json and N.json.sig belong there")
    out = []
    for n in range(1, max(int(m.group(1)) for m in found) + 1):
        pair = []
        for name, most in ((f"{n}.json", MAX_ROOT), (f"{n}.json.sig", MAX_ROOT_SIG)):
            p = os.path.join(folder, name)
            if name not in names:
                raise rj.Bad(f"{folder} lacks {name}: roots go out in order, none left out")
            if os.path.islink(p) or not os.path.isfile(p) or os.path.getsize(p) > most:
                raise rj.Bad(f"{p} is not a regular file of at most {most} bytes")
            with open(p, "rb") as f:
                pair.append(f.read())
        out.append(tuple(pair))
    return out


def check_signers(path, root):
    """The keys in allowed_signers file PATH are ROOT's release keys. Else a release signed by one
    file's key and not the other's passes here and the Host refuses it."""
    listed = {}
    with open(path, encoding="utf-8", newline="\n") as f:
        for n, line in enumerate(f.read().split("\n"), 1):
            line = line.strip(" \t\r")
            if not line or line.startswith("#"):
                continue
            m = SIGNER_RE.fullmatch(line)
            if not m:
                raise rj.Bad(f"allowed_signers line {n} is not 'principal namespaces=\"...\" type key comment'")
            listed[f"{m.group(1)} {m.group(2)}"] = n
    wanted = {k.line: k.id for k in root.release}
    wrong = [f"line {n} is not a release key of root {root.version}" for line, n in listed.items() if line not in wanted]
    wrong += [f"{key_id} of root {root.version} is missing" for line, key_id in wanted.items() if line not in listed]
    if wrong:
        raise rj.Bad(f"allowed_signers and root {root.version} differ: {'; '.join(wrong)}")
    print(f"ok allowed_signers: the release keys of root {root.version}, {', '.join(sorted(wanted.values()))}")


def check_manifest(path, newest):
    """release.json names root NEWEST. Hosts order releases by (root_version, seq), so after a key
    change only the new number puts a release above everything the old keys signed."""
    _, m = rj.read(path)
    if m["root_version"] != newest:
        raise rj.Bad(f"release.json names root {m['root_version']}, but the newest root on main is {newest}: "
                     "start a new build and sign that one")
    print(f"ok release.json: root_version {newest}")


def check(folder, namespace, published=None, signers=None):
    """The number of roots, all right; 0 when there is none (never in production)."""
    production = namespace == rj.PRODUCTION_NAMESPACE
    there = names_in(published) if published else []
    if not names_in(folder) and not there and not production:
        return 0
    files = read(folder)
    if not production and rj.sha256_bytes(files[0][0]) == ROOT1_SHA256:
        return 0
    signed = verify_chain(files, namespace, ROOT1_SHA256 if production else None)
    ours = {f"{n}.json{ext}": data for n, pair in enumerate(files, 1) for ext, data in zip(("", ".sig"), pair)}
    for name in there:
        if name not in ours:
            raise rj.Bad(f"{published} holds {name}, which {folder} lacks")
        with open(os.path.join(published, name), "rb") as f:
            if f.read() != ours[name]:
                raise rj.Bad(f"the published {name} has other bytes: a published root never changes")
    for n, ids in enumerate(signed, 1):
        new = " (new)" if published and not {f"{n}.json", f"{n}.json.sig"} <= set(there) else ""
        print(f"ok root {n}: sha256 {rj.sha256_bytes(files[n - 1][0])[:12]}, signed by {', '.join(ids)}{new}")
    if signers:
        check_signers(signers, parse_root(files[-1][0], len(files), namespace))
    return len(files)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("folder", metavar="DIR")
    ap.add_argument("--namespace", required=True, help="the release namespace (RELEASE_NAMESPACE)")
    ap.add_argument("--published", metavar="DIR")
    ap.add_argument("--signers", metavar="FILE", help="allowed_signers")
    ap.add_argument("--manifest", metavar="FILE", help="release.json")
    a = ap.parse_args(argv)
    try:
        newest = check(a.folder, a.namespace, a.published, a.signers)
        if not newest:
            print("no root files for this namespace: none are placed")
        if a.manifest:
            check_manifest(a.manifest, newest or 1)
    except (rj.Bad, OSError, UnicodeDecodeError) as e:
        print(f"::error::check-root: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
