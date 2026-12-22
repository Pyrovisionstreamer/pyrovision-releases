"""Throwaway roots for the tests: keys made from one-byte seeds and FIDO signatures made in
software, so no security key is needed (the Host's own tests do the same, release_root.rs
`testroots`). Needs openssl 3 for Ed25519."""

import base64
import functools
import hashlib
import json
import os
import struct
import subprocess
import tempfile

PLAIN, SK = b"ssh-ed25519", b"sk-ssh-ed25519@openssh.com"


def string(b):
    return struct.pack(">I", len(b)) + b


def openssl(seed, *args, data=b""):
    with tempfile.TemporaryDirectory() as d:
        key, inp = os.path.join(d, "key"), os.path.join(d, "in")
        with open(key, "wb") as f:  # PKCS#8 around the 32-byte seed
            f.write(bytes.fromhex("302e020100300506032b657004220420") + bytes([seed]) * 32)
        with open(inp, "wb") as f:
            f.write(data)
        return subprocess.run(["openssl", *[{"KEY": key, "IN": inp}.get(a, a) for a in args]],
                              check=True, capture_output=True).stdout


@functools.lru_cache(None)
def public(seed):
    return openssl(seed, "pkey", "-inform", "DER", "-in", "KEY", "-pubout", "-outform", "DER")[-32:]


class Kit:
    """Roots of one namespace: suffix "" for production, "-staging" for a rehearsal."""

    def __init__(self, suffix=""):
        self.release_app = b"ssh:pyrovision" + suffix.encode()
        self.root_app = b"ssh:pyrovision-root" + suffix.encode()
        self.namespace = b"pyrovision-root" + suffix.encode()

    def blob(self, seed, app=None):
        return string(PLAIN) + string(public(seed)) if app is None else \
            string(SK) + string(public(seed)) + string(app)

    def line(self, seed, app=None):
        return f"{(PLAIN if app is None else SK).decode()} {base64.b64encode(self.blob(seed, app)).decode()}"

    def root(self, version, cold=30, hardware=(31, 32), release=(1, 2), **change):
        """The root as a dict; CHANGE replaces or adds fields."""
        return {
            "schema": 1, "type": "pyrovision-root", "version": version, "date": "2026-12-05T18:00:00Z",
            "release_keys": [{"id": f"Y{s}", "key": self.line(s, self.release_app)} for s in release],
            "root_keys": [{"id": f"C{cold}", "role": "cold", "key": self.line(cold)}]
            + [{"id": f"H{s}", "role": "hardware", "key": self.line(s, self.root_app)} for s in hardware],
            "release_threshold": 1, "root_rule": "cold+1hardware", **change}

    def block(self, data, seed, plain=None, flags=5, namespace=None, reserved=b"", hash_alg=b"sha512",
              version=1, tail=b"", app=None):
        """One armored signature of DATA. Seed 30 and 40 are cold (plain) keys, unless PLAIN says.
        APP: a hardware key's FIDO application (default: a root key's)."""
        app = app or self.root_app
        plain = seed in (30, 40) if plain is None else plain
        ns = self.namespace if namespace is None else namespace
        digest = hashlib.new(hash_alg.decode(), data).digest()
        signed = b"SSHSIG" + string(ns) + string(reserved) + string(hash_alg) + string(digest)
        sign = ("pkeyutl", "-sign", "-rawin", "-keyform", "DER", "-inkey", "KEY", "-in", "IN")
        if plain:
            key, made = self.blob(seed), string(PLAIN) + string(openssl(seed, *sign, data=signed))
        else:
            counter = struct.pack(">BI", flags, 1)
            over = hashlib.sha256(app).digest() + counter + hashlib.sha256(signed).digest()
            key = self.blob(seed, app)
            made = string(SK) + string(openssl(seed, *sign, data=over)) + counter
        out = (b"SSHSIG" + struct.pack(">I", version) + string(key) + string(ns) + string(reserved)
               + string(hash_alg) + string(made) + tail)
        text = base64.b64encode(out).decode()
        return "\n".join(["-----BEGIN SSH SIGNATURE-----"] + [text[i:i + 70] for i in range(0, len(text), 70)]
                         + ["-----END SSH SIGNATURE-----", ""])

    def release_block(self, data, seed, namespace):
        """One armored signature of DATA by release key SEED (a tag: namespace b"git")."""
        return self.block(data, seed, namespace=namespace, app=self.release_app)

    def signers(self, *seeds, principal="release@pyrovision.app"):
        """allowed_signers with these release keys."""
        ns = self.namespace.decode().replace("-root", "-release")
        return "# keys\n" + "".join(
            f'{principal} namespaces="git,{ns}" {self.line(s, self.release_app)} key {s}\n' for s in seeds)

    def signed(self, root, *seeds):
        """(json, sig) bytes of ROOT (a dict or bytes); a signer is a seed or (seed, block options)."""
        data = root if isinstance(root, bytes) else (json.dumps(root, indent=2) + "\n").encode()
        made = [self.block(data, s) if isinstance(s, int) else self.block(data, s[0], **s[1]) for s in seeds]
        return data, "".join(made).encode()


def write(folder, files):
    """FILES = {number: (json, sig)} into FOLDER."""
    os.makedirs(folder, exist_ok=True)
    for n, (data, sig) in files.items():
        for name, b in ((f"{n}.json", data), (f"{n}.json.sig", sig)):
            with open(os.path.join(folder, name), "wb") as f:
                f.write(b)
