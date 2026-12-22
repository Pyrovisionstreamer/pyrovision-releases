"""tools/check-root.py on throwaway roots (tests/rootkit.py). Every case also goes through the
Host's own verifier when PV_HOST_VERIFIER names it (host/app/core, `cargo build --bin
pv-release-verify`, a production build), and both must say the same.
"""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
sys.path[:0] = [HERE, TOOLS]
import releasejson as rj  # noqa: E402
import rootkit  # noqa: E402

spec = importlib.util.spec_from_file_location("check_root", os.path.join(TOOLS, "check-root.py"))
cr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cr)
NS = rj.PRODUCTION_NAMESPACE
KIT = rootkit.Kit()
VERIFIER = os.environ.get("PV_HOST_VERIFIER")


def cases():
    """(name, {number: (json, sig)}, accepted, the reason check-root gives)"""
    k = KIT
    one = k.signed(k.root(1), 30, 31)

    def two(name, ok, why, *signers, **change):
        return name, {1: one, 2: k.signed(k.root(2, **change), *signers)}, ok, why

    def raw(name, why, old, new, n=2):
        data = json.dumps(k.root(n), indent=2).encode()
        assert old in data, old
        pair = k.signed(data.replace(old, new, 1), 30, 31)
        return name, {1: one, 2: pair} if n == 2 else {1: pair}, False, why

    def sig(name, ok, why, edit):
        data, s = k.signed(k.root(2), 30, 31)
        return name, {1: one, 2: (data, edit(s))}, ok, why
    lost = k.signed(k.root(2, hardware=(32, 33), release=(2, 3)), 30, 32)
    all_new = {"cold": 40, "hardware": (41, 42)}
    old_only, new_only = "key in none of the roots", "hardware key of root 1"
    yield "root 1 alone", {1: one}, True, ""
    yield "a lost key replaced, then a new cold key", {
        1: one, 2: lost, 3: k.signed(k.root(3, cold=40, hardware=(32, 33)), 30, 40, 33)}, True, ""
    yield two("signed by both sets", True, "", 30, 31, 40, 41, **all_new)
    yield two("signed by only the old set", False, "root 2 is not signed .* of root 2", 30, 31, **all_new)
    yield two("signed by only the new set", False, new_only, 40, 41, **all_new)
    yield two("the new cold key did not sign", False, "of root 2", 30, 31, cold=40)
    yield two("the new hardware keys did not sign", False, "of root 2", 30, 31, hardware=(41, 42))
    yield two("a third party signed too", False, old_only, 30, 31, 41)
    yield two("only hardware keys", False, new_only, 31, 32)
    yield two("only the cold key, twice", False, new_only, 30, 30)
    yield two("one hardware key twice, and the cold key", True, "", 30, 31, 31)
    yield "root 3 where root 2 belongs", {1: one, 2: k.signed(k.root(3), 30, 31)}, False, "version is 3, not 2"
    yield "root 1 again as root 2", {1: one, 2: one}, False, "version is 1, not 2"
    yield "root 3 does not know root 1's old keys", {
        1: one, 2: k.signed(k.root(2, **all_new), 30, 31, 40, 41), 3: k.signed(k.root(3), 30, 31)}, False, "of root 2"
    yield "root 1 with only its cold key", {1: k.signed(k.root(1), 30, 30)}, False, "of root 1"
    yield "root 1 with a stranger's signature", {1: k.signed(k.root(1), 30, 31, 41)}, False, old_only
    for name, change in (("release_threshold 2", {"release_threshold": 2}), ("a weaker root rule", {"root_rule": "cold"}),
                         ("threshold true", {"release_threshold": True}), ("threshold 1.0", {"release_threshold": 1.0}),
                         ("another type", {"type": "pyrovision-release"}), ("schema 2", {"schema": 2}),
                         ("an unknown field", {"more": 1}), ("no such date", {"date": "2026-02-30T00:00:00Z"}),
                         ("a leap second", {"date": "2026-12-31T23:59:60Z"})):
        yield two(name, False, "root 2|date", 30, 31, **change)
    yield two("the year 0", True, "", 30, 31, date="0000-02-29T00:00:00Z")
    yield two("no release key", False, "number of keys", 30, 31, release=())
    yield two("5 release keys", False, "number of keys", 30, 31, release=(1, 2, 3, 4, 5))
    yield two("no hardware key", False, "number of keys", 30, 31, hardware=())
    yield two("7 root keys", False, "number of keys", 30, 31, hardware=(31, 32, 33, 34, 35, 36))
    yield two("a release key that is a root key", False, "not a release key", 30, 31,
              release_keys=[{"id": "Y1", "key": k.line(1, k.root_app)}])
    yield two("a plain release key", False, "not a release key", 30, 31, release_keys=[{"id": "Y1", "key": k.line(1)}])
    yield raw("a key listed twice", "twice", k.line(32, k.root_app).encode(), k.line(31, k.root_app).encode())
    yield raw("a key id used twice", "twice", b'"H32"', b'"Y1"')
    yield raw("two cold keys", "not a cold key", b'"hardware"', b'"cold"')
    yield raw("an unknown role", "role", b'"hardware"', b'"spare"')
    yield two("a key with a comment", False, "not '<type> <base64>'", 30, 31,
              release_keys=[{"id": "Y1", "key": k.line(1, k.release_app) + " me"}])
    yield two("a key id with a space", False, "bad key id", 30, 31,
              release_keys=[{"id": "Y 1", "key": k.line(1, k.release_app)}])
    yield raw("a duplicate JSON key", "duplicate key", b'"schema": 1,', b'"schema": 1, "schema": 1,')
    yield raw("text after the JSON", "not JSON", b'"cold+1hardware"\n}', b'"cold+1hardware"\n} x')
    for name, opts, why in (("no PIN", {"flags": 1}, "touch and a PIN"), ("no touch", {"flags": 4}, "touch and a PIN"),
                            ("the release namespace", {"namespace": b"pyrovision-release"}, "namespace"),
                            ("sha256", {"hash_alg": b"sha256"}, "sha512"), ("SSHSIG version 2", {"version": 2}, "version 1"),
                            ("a reserved field", {"reserved": b"x"}, "version 1"), ("bytes after the end", {"tail": b"x"}, "goes on"),
                            ("a hardware key's bytes as a plain key", {"plain": True}, old_only)):
        yield two(f"a signature with {name}", False, why, 30, (31, opts))
    yield two("one bad signature beside enough good ones", False, "touch and a PIN", 30, 31, (32, {"flags": 1}))
    yield two("9 signatures", False, "2 to 8", *[30, 31, 32] * 3)
    yield "a signature of other bytes", {1: one, 2: (k.signed(k.root(2), 30, 31)[0], k.signed(k.root(3), 30, 31)[1])}, \
        False, "does not verify"
    yield sig("empty lines between signatures", True, "", lambda s: b"\n" + s.replace(b"\n-----BEGIN", b"\n\n-----BEGIN") + b"\n")
    yield sig("text between signatures", False, "outside", lambda s: s + b"x\n")
    yield sig("CRLF line ends", False, "outside", lambda s: s.replace(b"\n", b"\r\n"))
    yield sig("spaces around a line", True, "", lambda s: s.replace(b"\nU1NI", b"\n  U1NI").replace(b"\n-----END", b" \n-----END"))
    yield sig("an ASCII separator beside a line", False, "base64", lambda s: s.replace(b"\nU1NI", b"\n\x1cU1NI"))
    yield sig("the last signature cut off", False, "2 to 8", lambda s: s[:-30])


class CheckRoot(unittest.TestCase):
    def verdict(self, files, pin):
        with tempfile.TemporaryDirectory() as d:
            rootkit.write(os.path.join(d, "root"), files)
            theirs = None
            if VERIFIER:
                r = subprocess.run([VERIFIER, "roots", d, pin], capture_output=True, text=True)
                self.assertIn(r.returncode, (0, 1), r.stderr)
                theirs = (r.returncode == 0, r.stdout + r.stderr)
            try:
                cr.verify_chain(cr.read(os.path.join(d, "root")), NS, pin)
                return "", theirs
            except rj.Bad as e:
                return str(e), theirs

    def test_the_same_verdict_as_the_host(self):
        for name, files, ok, why in cases():
            with self.subTest(name):
                ours, theirs = self.verdict(files, rj.sha256_bytes(files[1][0]))
                if ok:
                    self.assertEqual(ours, "")
                else:
                    self.assertRegex(ours, why)
                if theirs:
                    self.assertEqual(theirs[0], ok, theirs[1])

    def test_an_altered_root_1(self):
        """Another root 1, well signed by its own keys, is not the pinned one."""
        pin = rj.sha256_bytes(KIT.signed(KIT.root(1))[0])
        for files in ({1: KIT.signed(KIT.root(1, date="2026-12-06T18:00:00Z"), 30, 31)},
                      {1: KIT.signed(KIT.root(1, cold=40, hardware=(41, 42)), 40, 41)}):
            ours, theirs = self.verdict(files, pin)
            self.assertIn("not the root the Host has built in", ours)
            if theirs:
                self.assertFalse(theirs[0])

    def test_a_missing_number_stops(self):
        """Stricter than the Host, which stops at the first missing number and trusts what is before it."""
        files = {1: KIT.signed(KIT.root(1), 30, 31), 3: KIT.signed(KIT.root(3), 30, 31)}
        ours, theirs = self.verdict(files, rj.sha256_bytes(files[1][0]))
        self.assertIn("lacks 2.json", ours)
        if theirs:
            self.assertIn("K 1\n", theirs[1])

    def check(self, folder, published):
        out = io.StringIO()
        with mock.patch.object(cr, "ROOT1_SHA256", rj.sha256_bytes(KIT.signed(KIT.root(1))[0])), \
                contextlib.redirect_stdout(out):
            code = cr.main([folder, "--namespace", NS, "--published", published])
        return code, out.getvalue()

    def test_against_what_is_published(self):
        one, two = KIT.signed(KIT.root(1), 30, 31), KIT.signed(KIT.root(2), 30, 31)
        with tempfile.TemporaryDirectory() as d:
            ours, pub = os.path.join(d, "root"), os.path.join(d, "pub")
            rootkit.write(ours, {1: one, 2: two})
            code, out = self.check(ours, pub)
            self.assertEqual((code, out.count("(new)")), (0, 2), out)
            rootkit.write(pub, {1: one})
            code, out = self.check(ours, pub)
            self.assertEqual((code, out.count("(new)")), (0, 1), out)
            self.assertRegex(out, r"ok root 2: .*signed by C30, H31 \(new\)")
            # the same root 2 with another good signature is other bytes
            rootkit.write(pub, {2: KIT.signed(KIT.root(2), 30, 32)})
            code, out = self.check(ours, pub)
            self.assertEqual(code, 1)
            self.assertIn("published 2.json.sig has other bytes", out)
            rootkit.write(pub, {2: two, 3: KIT.signed(KIT.root(3), 30, 31)})
            code, out = self.check(ours, pub)
            self.assertEqual(code, 1)
            self.assertIn("holds 3.json, which", out)

    def run_main(self, files, signers=None, manifest=None, ns=NS):
        with tempfile.TemporaryDirectory() as d:
            if files:
                rootkit.write(os.path.join(d, "root"), files)
            args = [os.path.join(d, "root"), "--namespace", ns]
            for flag, text in (("--signers", signers), ("--manifest", manifest)):
                if text is not None:
                    args += [flag, os.path.join(d, flag[2:])]
                    with open(args[-1], "wb") as f:
                        f.write(text if isinstance(text, bytes) else text.encode())
            out = io.StringIO()
            with mock.patch.object(cr, "ROOT1_SHA256", rj.sha256_bytes(KIT.signed(KIT.root(1))[0])), \
                    contextlib.redirect_stdout(out):
                return cr.main(args), out.getvalue()

    def test_allowed_signers_are_the_newest_roots_release_keys(self):
        one = {1: KIT.signed(KIT.root(1), 30, 31)}
        two = {**one, 2: KIT.signed(KIT.root(2, release=(2, 3)), 30, 31)}
        y1, y2 = KIT.signers(1, 2).split("\n")[1:3]
        for name, files, signers, why in (
                ("root 1", one, KIT.signers(1, 2), ""),
                ("another order, comments and principal, CRLF", one,
                 KIT.signers(2, 1, principal="x").replace("key ", "me ").replace("\n", "\r\n"), ""),
                ("root 2", two, KIT.signers(2, 3), ""),
                ("root 2 dropped Y1, allowed_signers did not", two, KIT.signers(1, 2), "line 2 is not a release key of root 2; Y3 of root 2 is missing"),
                ("allowed_signers changed, the root did not", one, KIT.signers(2, 3), "line 3 is not a release key of root 1; Y1 of root 1 is missing"),
                ("one key more", one, KIT.signers(1, 2, 3), "line 4 is not"),
                ("one key fewer", one, KIT.signers(1), "Y2 of root 1 is missing"),
                ("only comments", one, "# none\n", "Y1 of root 1 is missing; Y2"),
                ("the right comment on a wrong key", one, KIT.signers(1, 3).replace("key 3", "key 2"), "line 3 is not"),
                ("the key only in a comment", one, y1 + "\n# " + y2, "Y2 of root 1 is missing"),
                ("a root key", one, KIT.signers(1, 2) + "x " + KIT.line(31, KIT.root_app), "line 4 is not"),
                ("a certificate authority", one, y1 + "\n" + y2.replace(" namespaces", " cert-authority,namespaces"), "line 2 is not 'principal"),
                ("a key named only in the options", one,
                 f'{y1}\nx namespaces="git {KIT.line(2, KIT.release_app)}" {KIT.line(3, KIT.release_app)}', "line 2 is not a release")):
            with self.subTest(name):
                code, out = self.run_main(files, signers)
                self.assertEqual(code, 1 if why else 0, out)
                self.assertIn(why or "ok allowed_signers: the release keys of root", out)

    def test_the_manifest_names_the_newest_root(self):
        with open(os.path.join(HERE, "fixtures", "drop-linux-tv.json"), "rb") as f:
            m1 = f.read()
        m2 = m1.replace(b'"root_version": 1', b'"root_version": 2')
        one = {1: KIT.signed(KIT.root(1), 30, 31)}
        two = {**one, 2: KIT.signed(KIT.root(2), 30, 31)}
        for files, manifest, ns, code in ((one, m1, NS, 0), (one, m2, NS, 1), (two, m1, NS, 1), (two, m2, NS, 0),
                                          (None, m1, NS + "-staging", 0), (None, m2, NS + "-staging", 1)):
            got, out = self.run_main(files, manifest=manifest, ns=ns)
            self.assertEqual(got, code, out)
            if code:
                self.assertIn("start a new build", out)


if __name__ == "__main__":
    unittest.main()
