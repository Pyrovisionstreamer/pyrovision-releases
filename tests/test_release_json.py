"""Unit tests of tools/releasejson.py, make-release-json.py, check-files.py, check-root.py and
summary.py.

Run: python3 -m unittest discover -s tests   (standard library only)
"""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(HERE), "tools")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, TOOLS)
import releasejson as rj  # noqa: E402


def load_tool(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), os.path.join(TOOLS, name))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mk = load_tool("make-release-json.py")
cf = load_tool("check-files.py")
sm = load_tool("summary.py")
cr = load_tool("check-root.py")


def fixture(name):
    with open(os.path.join(FIX, name), "rb") as f:
        return f.read()


def reverse_keys(obj):
    """The same values with every object's keys in reverse order."""
    if isinstance(obj, dict):
        return {k: reverse_keys(obj[k]) for k in reversed(list(obj))}
    if isinstance(obj, list):
        return [reverse_keys(v) for v in obj]
    return obj


class FixtureBytes(unittest.TestCase):
    """The app's fixtures (product repo host/app/core/tests/fixtures/release_json at 3e21edd4)
    are in the design's canonical form: the writer rebuilds them byte for byte."""

    def test_writer_rebuilds_fixtures_from_shuffled_values(self):
        for name in ("public.json", "drop.json", "drop-linux-tv.json"):
            data = fixture(name)
            values = reverse_keys(json.loads(data))
            self.assertEqual(rj.dumps(values), data, name)

    def test_builder_rebuilds_fixtures_from_their_field_values(self):
        cases = {"public.json": "v0.2.5", "drop.json": "drop-0.2.5-e01",
                 "drop-linux-tv.json": "drop-0.2.5-e01"}
        for name, tag in cases.items():
            data = fixture(name)
            m = json.loads(data)
            prev = dict(m, seq=m["seq"] - 1, version="0.2.4", versionCode=20499)
            files = [(f["name"], f["size"], f["sha256"]) for f in reversed(m["files"])]
            out = mk.build(tag, "Pyrovisionstreamer", "pyrovision-releases", m["date"], m["source"]["gitea_commit"],
                           m["source"]["export_tree"], m["notes"], files, {m["channel"]: prev}, 1)
            self.assertEqual(out, data, name)

    def test_loads_accepts_fixtures(self):
        for name in ("public.json", "drop.json", "drop-linux-tv.json"):
            rj.loads(fixture(name))


class Rules(unittest.TestCase):
    def setUp(self):
        self.m = json.loads(fixture("public.json"))

    def bad(self, m=None, data=None):
        with self.assertRaises(rj.Bad):
            rj.loads(data if data is not None else json.dumps(m).encode())

    def test_byte_rules(self):
        data = fixture("public.json")
        self.bad(data=b"\xef\xbb\xbf" + data)
        self.bad(data=data.replace(b'"seq": 9,', b'"seq": 9, "seq": 10,'))
        self.bad(data=data.replace(b'"store": true,', b'"store": true, "store": false,'))
        self.bad(data=data.replace(b"Pyrovision 0.2.5.", b"\xff"))
        self.bad(data=data + b"\x00")

    def test_field_rules(self):
        for change in ({"versionCode": 20598}, {"seq": 0}, {"seq": True}, {"channel": "testers"},
                       {"date": "2027-02-30T00:00:00Z"}, {"notes": "a‮b"}, {"notes": "a\tb"},
                       {"notes": "x" * 4001}, {"version": "0.2.05"}):
            self.bad(dict(self.m, **change))
        m = json.loads(fixture("public.json"))
        m["files"][0]["name"] = "-x.msi"
        self.bad(m)
        m = json.loads(fixture("public.json"))
        m["source"]["export_sha256"] = "0" * 64
        self.bad(m)

    def test_notes_may_hold_newlines_and_non_ascii(self):
        m = dict(self.m, notes="Zeile 1\nÄnderung: ü")
        data = rj.dumps(m)
        self.assertIn("Änderung".encode(), data)
        self.assertEqual(rj.loads(data)["notes"], m["notes"])

    def test_tags(self):
        self.assertEqual(rj.parse_tag("drop-0.3.0-e01")["versionCode"], 30001)
        self.assertEqual(rj.parse_tag("drop-0.3.0-e01")["arch_version"], "0.3.0e01")
        self.assertEqual(rj.parse_tag("v0.3.0")["versionCode"], 30099)
        for bad in ("v0.3.0-rc1", "drop-0.3.0-e99", "drop-0.3.0-e00", "drop-0.3.0", "v01.2.3",
                    "v2100.0.0", "0.3.0", "v0.3.0\n"):
            with self.assertRaises(rj.Bad, msg=bad):
                rj.parse_tag(bad)


class Derivation(unittest.TestCase):
    args = ("Org", "pyrovision-releases", "2026-12-11T00:00:00Z", "a" * 40, "b" * 40, "notes\n\nPlatforms: windows")

    def files(self, v):
        return [(f"pyrovision-source-{v}.tar.gz", 10, "c" * 64),
                (f"Pyrovision-Host-{v}-x64.msi", 20, "d" * 64),
                (f"Pyrovision-Host-{v}-x64-setup.exe", 21, "f" * 64),
                (f"pyrovision-engine-source-{v}.tar.zst", 30, "1" * 64)]

    def test_first_release_starts_at_seq_1(self):
        m = rj.loads(mk.build("v0.3.0", *self.args, self.files("0.3.0"), {}, None))
        self.assertEqual((m["seq"], m["root_version"], m["revoked"]), (1, 1, []))
        self.assertEqual(m["targets"]["github_repo"], "pyrovision-releases")
        self.assertEqual(m["files"][0]["kind"], "msi")
        self.assertEqual(m["files"][0]["urls"][1],
                         "https://github.com/Org/pyrovision-releases/releases/download/v0.3.0/"
                         "Pyrovision-Host-0.3.0-x64.msi")

    def test_seq_and_revoked_carry_forward_per_channel(self):
        prev = rj.loads(mk.build("drop-0.3.0-e01", *self.args, self.files("0.3.0-e01"), {}, None))
        prev["seq"] = 7
        prev["revoked"] = [{"versionCode": 20901, "version": "0.2.9-e01", "date": "2026-01-01T00:00:00Z"}]
        m = rj.loads(mk.build("drop-0.3.0-e02", *self.args, self.files("0.3.0-e02"),
                              {"testers": prev}, 2))
        self.assertEqual((m["seq"], m["root_version"], m["revoked"]), (8, 2, prev["revoked"]))
        self.assertEqual(len(m["files"][0]["urls"]), 1)  # drops: R2 only

    def test_refusals(self):
        pub = rj.loads(mk.build("v0.3.0", *self.args, self.files("0.3.0"), {}, None))
        with self.assertRaises(rj.Bad):  # not above a published version
            mk.build("drop-0.3.0-e05", *self.args, self.files("0.3.0-e05"), {"public": pub}, None)
        with self.assertRaises(rj.Bad):  # unknown file
            mk.build("v0.4.0", *self.args, self.files("0.4.0") + [("evil.sh", 1, "e" * 64)], {}, None)
        with self.assertRaises(rj.Bad):  # the Arch package's file name carries no epoch
            mk.describe("pyrovision-2:0.4.0-1-x86_64.pkg.tar.zst", rj.parse_tag("v0.4.0"), "o", "r", mk.PKG_BASE)
        with self.assertRaises(rj.Bad):  # no source bundle
            mk.build("v0.4.0", *self.args, self.files("0.4.0")[1:], {}, None)
        with self.assertRaises(rj.Bad):  # deb on a drop
            mk.build("drop-0.4.0-e01", *self.args,
                     self.files("0.4.0-e01") + [("pyrovision_0.4.0-e01-1_amd64.deb", 1, "e" * 64)], {}, None)

    def test_snapshot_message_needs_full_id(self):
        full = "tree x\nauthor a\n\nPyrovision 0.3.0, snapshot of " + "1" * 40 + "\n\nbody\n"
        self.assertEqual(mk.gitea_commit_of(full), "1" * 40)
        with self.assertRaises(rj.Bad):
            mk.gitea_commit_of("tree x\n\nPyrovision 0.3.0, snapshot of 123456789abc\n")

    def test_tag_message_without_signature(self):
        obj = ("object " + "1" * 40 + "\ntype commit\ntag v0.3.0\ntagger P <p@x> 1 +0000\n\n"
               "Line one\n\n# kept\n-----BEGIN SSH SIGNATURE-----\nAAAA\n-----END SSH SIGNATURE-----\n")
        self.assertEqual(mk.message_of(obj).rstrip(), "Line one\n\n# kept")


class CheckFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        os.mkdir(os.path.join(self.d, "files"))
        files = []
        for name, body in (("pyrovision-source-0.3.0.tar.gz", b"src"), ("Pyrovision-Host-0.3.0-x64.msi", b"msi"),
                           ("Pyrovision-Host-0.3.0-x64-setup.exe", b"setup"),
                           ("pyrovision-engine-source-0.3.0.tar.zst", b"engine")):
            with open(os.path.join(self.d, "files", name), "wb") as f:
                f.write(body)
            files.append((name, len(body), rj.sha256_bytes(body)))
        self.data = mk.build("v0.3.0", *Derivation.args, files, {}, None)
        self.rel = os.path.join(self.d, "release.json")
        with open(self.rel, "wb") as f:
            f.write(self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cf(self, *extra):
        return cf.main([self.rel, *extra])

    def test_files_match(self):
        self.assertEqual(self.run_cf("--files", os.path.join(self.d, "files")), 0)

    def test_changed_extra_or_missing_file(self):
        p = os.path.join(self.d, "files", "Pyrovision-Host-0.3.0-x64.msi")
        with open(p, "wb") as f:
            f.write(b"MSI")  # same size, other bytes
        self.assertEqual(self.run_cf("--files", os.path.join(self.d, "files")), 1)
        os.unlink(p)
        self.assertEqual(self.run_cf("--files", os.path.join(self.d, "files")), 1)
        with open(p, "wb") as f:
            f.write(b"msi")
        with open(os.path.join(self.d, "files", "extra"), "wb") as f:
            f.write(b"x")
        self.assertEqual(self.run_cf("--files", os.path.join(self.d, "files")), 1)

    def write_pub(self, data):
        p = os.path.join(self.d, "pub.json")
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_order(self):
        self.assertEqual(self.run_cf("--published", os.path.join(self.d, "none.json")), 0)
        self.assertEqual(self.run_cf("--published", self.write_pub(self.data)), 0)  # same bytes
        m = rj.loads(self.data)
        older = rj.dumps(dict(m, seq=0 + 1, version="0.2.9", versionCode=20999))
        newer = rj.dumps(dict(m, seq=5, version="0.3.1", versionCode=30199))
        same_pair = rj.dumps(dict(m, date="2026-12-12T00:00:00Z"))
        self.assertEqual(self.run_cf("--published", self.write_pub(same_pair)), 1)
        self.assertEqual(self.run_cf("--published", self.write_pub(newer)), 1)
        # an older one at a lower pair: ours (seq 1) is not above seq 1 -> same pair, refused
        self.assertEqual(self.run_cf("--published", self.write_pub(older)), 1)
        mine = rj.dumps(dict(m, seq=2))
        with open(self.rel, "wb") as f:
            f.write(mine)
        self.assertEqual(self.run_cf("--published", self.write_pub(older)), 0)


class Summary(unittest.TestCase):
    def test_shows_the_12_characters_and_every_file(self):
        data = fixture("drop.json")
        out = sm.approval(data, rj.loads(data), ["stub payload"])
        self.assertIn(rj.sha256_bytes(data)[:12], out)
        self.assertIn("WARNING: stub payload", out)
        for f in json.loads(data)["files"]:
            self.assertIn(f["name"], out)

    def test_notes_cannot_close_the_fence(self):
        m = dict(json.loads(fixture("drop.json")), notes="```\n**fake**\n````")
        out = sm.fenced(m["notes"])
        self.assertTrue(out.startswith("`````text\n"))


class FixRound2(unittest.TestCase):
    """Review 2: dot segments (L1) and the text filter of the local scripts (M-d)."""

    def test_dot_segments_refused_like_the_host_resolves_them(self):
        for page in ("https://github.com/Pyrovisionstreamer/../evil/x",
                     "https://github.com/Pyrovisionstreamer/./pyrovision/releases/tag/v0.2.5",
                     "https://github.com/Pyrovisionstreamer/pyrovision/releases/tag/..",
                     # the Host's parser decodes %2e in a segment and resolves it like "."
                     "https://github.com/Pyrovisionstreamer/%2e%2e/evil/x",
                     "https://github.com/Pyrovisionstreamer/%2E%2e/evil/x"):
            m = json.loads(fixture("public.json"))
            m["page_url"] = page
            with self.assertRaises(rj.Bad, msg=page):
                rj.validate(m)
            with self.assertRaises(rj.Bad, msg=page):
                rj.check_pins(m, rj.APP_PINS)
        m = json.loads(fixture("public.json"))
        u = m["files"][0]["urls"][0]
        m["files"][0]["urls"][0] = u.replace("/releases/", "/releases/x/../", 1)
        with self.assertRaises(rj.Bad):
            rj.validate(m)
        with self.assertRaises(rj.Bad):
            rj.check_pins(m, rj.APP_PINS)
        for dots in ("%2e%2e", "%2E%2e", "%2e"):
            m = json.loads(fixture("public.json"))
            m["files"][0]["urls"][0] = u.replace("/releases/", f"/releases/x/{dots}/", 1)
            with self.assertRaises(rj.Bad, msg=dots):  # the pins refuse any "%" (validate() may pass it)
                rj.check_pins(m, rj.APP_PINS)
        rj.check_pins(rj.validate(json.loads(fixture("public.json"))), rj.APP_PINS)  # still fine

    def run_safe(self, data, *args):
        import subprocess
        r = subprocess.run([sys.executable, os.path.join(TOOLS, "safe-text.py"), *args], input=data,
                           capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.decode("ascii")

    def test_safe_text(self):
        st = load_tool("safe-text.py")
        self.assertEqual(st.safe("plain text, 0.0.1 -> abc\n"), "plain text, 0.0.1 -> abc\n")
        self.assertEqual(st.safe("a\x1b[2Kb\rc\td\x7f"), "a<U+001B>[2Kb<U+000D>c<U+0009>d<U+007F>")
        self.assertEqual(st.safe("caf\u00e9 \u202eexe.msi \u200b"), "caf<U+00E9> <U+202E>exe.msi <U+200B>")
        cut = st.safe("x" * 600, width=512)
        self.assertTrue(cut.startswith("x" * 512 + " [... 88 more characters cut]"), cut[500:])
        # the command: bytes that are not UTF-8, a last line without a line end, long lines cut
        # (the width counts what is shown)
        out = self.run_safe(b"ok\n\xff\xfe\x1b]0;title\x07\n" + b"y" * 50 + b"\nend", "--width", "40")
        self.assertEqual(out.split("\n")[0], "ok")
        self.assertEqual(out.split("\n")[1], "<0xFF><0xFE><U+001B>]0;title<U+0007>")
        self.assertEqual(out.split("\n")[2], "y" * 40 + " [... 10 more characters cut]")
        self.assertEqual(out.split("\n")[3], "end")
        self.assertTrue(all(32 <= ord(c) < 127 or c == "\n" for c in out))


if __name__ == "__main__":
    unittest.main()


class FixRound1(unittest.TestCase):
    """Review fixes: the app's link pins (M6), lone surrogates and a list channel (L4), two
    Windows installers, the publish rules (M2) and the stub guard (H2)."""

    def drop(self):
        return json.loads(fixture("drop.json"))

    def test_app_pins_accept_the_app_fixtures(self):
        for name in ("public.json", "drop.json", "drop-linux-tv.json"):
            rj.check_pins(rj.loads(fixture(name)), rj.APP_PINS)

    def test_off_pin_urls_refused(self):
        # host/app/core/src/release_manifest.rs v32 and v53 (3e21edd4), the same vectors
        name = "Pyrovision-Host-0.2.5-e01-x64.msi"
        bad = [
            f"https://evil.example/releases/0.2.5-e01/{name}",
            f"https://github.com/someone/pyrovision/releases/download/x/{name}",
            f"https://user@pkg.pyrovision.app/releases/0.2.5-e01/{name}",
            f"https://pkg.pyrovision.app:443/releases/0.2.5-e01/{name}",
            f"https://pkg.pyrovision.app:8443/releases/0.2.5-e01/{name}",
            f"http://pkg.pyrovision.app/releases/0.2.5-e01/{name}",
            "https://pkg.pyrovision.app/releases/0.2.5-e01/other.msi",
            f"https://pkg.pyrovision.app/releases/0.2.4/{name}",
            f"https://pkg.pyrovision.app/releases/0.2.5-e01/{name}?x=1",
            f"https://pkg.pyrovision.app/releases/x/../0.2.5-e01/{name}",
            f"https://PKG.pyrovision.app/releases/0.2.5-e01/{name}",
            f"https://pkg.pyrovision.app/releases/0.2.5-e01/{name}#x",
            f"https://pkg.pyrovision.app/releases/0.2.5%2De01/{name}",
            # a drop lists only R2; the source and testers repos never
            f"https://github.com/Pyrovisionstreamer/pyrovision-releases/releases/download/drop-0.2.5-e01/{name}",
            f"https://github.com/Pyrovisionstreamer/pyrovision/releases/download/v0.2.5/{name}",
            f"https://github.com/Pyrovisionstreamer/pyrovision-testers/releases/download/drop-0.2.5-e01/{name}",
        ]
        for u in bad:
            m = self.drop()
            m["files"][0]["urls"] = [m["files"][0]["urls"][0], u]
            with self.assertRaises(rj.Bad, msg=u):
                rj.check_pins(rj.validate(m), rj.APP_PINS)
        m = self.drop()
        m["files"][-1]["urls"] = ["https://pkg.pyrovision.app/source/" + m["files"][-1]["name"]]
        rj.check_pins(m, rj.APP_PINS)

    def test_public_asset_only_in_the_pinned_repo(self):
        m = rj.loads(fixture("public.json"))
        rj.check_pins(m, rj.APP_PINS)
        u = m["files"][0]["urls"][1]
        self.assertIn("/Pyrovisionstreamer/pyrovision-releases/releases/download/", u)
        for other in ("pyrovision", "pyrovision-testers"):
            m["files"][0]["urls"][1] = u.replace("/pyrovision-releases/releases/", f"/{other}/releases/")
            with self.assertRaises(rj.Bad, msg=other):
                rj.check_pins(m, rj.APP_PINS)

    def test_page_and_github_repo_pins(self):
        for field, value in (("page_url", "https://github.com/someone/pyrovision/releases/tag/x"),
                             ("page_url", "https://github.com:443/Pyrovisionstreamer/x"),
                             ("page_url", "https://example.com/Pyrovisionstreamer/x")):
            m = self.drop()
            m[field] = value
            with self.assertRaises(rj.Bad, msg=value):
                rj.check_pins(m, rj.APP_PINS)
        for other in ("pyrovision", "pyrovision-testers"):
            m = self.drop()
            m["targets"]["github_repo"] = other
            with self.assertRaises(rj.Bad, msg=other):
                rj.check_pins(rj.validate(m), rj.APP_PINS)

    def test_staging_pins_have_the_same_shape(self):
        p = rj.pins_for("pyrovision-release-staging", "STAGING/rh-releases", "https://pkg.example.test")
        self.assertEqual(p["pkg_host"], "pkg.example.test")
        self.assertEqual(rj.pins_for("pyrovision-release", "x/y", "https://z"), rj.APP_PINS)
        with self.assertRaises(rj.Bad):
            rj.pins_for("pyrovision-release-staging", None, None)

    def test_lone_surrogate_and_list_channel(self):
        data = fixture("drop.json").replace(b'"notes": "Host M', b'"notes": "\\ud800Host M')
        with self.assertRaises(rj.Bad):
            rj.loads(data)
        data = fixture("drop.json").replace(b'"channel": "testers"', b'"channel": ["testers"]')
        with self.assertRaises(rj.Bad):
            rj.loads(data)

    def test_two_windows_msi_refused(self):
        m = self.drop()
        msi = dict(m["files"][0], name="Pyrovision-Host-0.2.5-e01-x64b.msi")
        msi["urls"] = ["https://pkg.pyrovision.app/releases/0.2.5-e01/Pyrovision-Host-0.2.5-e01-x64b.msi"]
        m["files"].insert(1, msi)
        with self.assertRaises(rj.Bad):
            rj.validate(m)

    def test_the_files_are_what_the_signed_notes_say(self):
        """A release without Windows is one whose notes say so; a file missing or left over is not."""
        linux_tv = json.loads(fixture("drop-linux-tv.json"))
        self.assertEqual(rj.check_platforms(linux_tv), ["linux", "android"])
        self.assertEqual(rj.check_platforms(self.drop()), ["windows", "linux", "android"])

        def refused(m, why):
            with self.assertRaisesRegex(rj.Bad, why):
                rj.check_platforms(m)
        # a Windows build that failed: the notes still name windows
        refused(dict(self.drop(), files=linux_tv["files"]), "exactly one msi, not 0")
        for kind in ("msi", "setup-exe", "arch-pkg", "engine-source", "apk", "aab", "tv-source"):
            m = self.drop()
            m["files"] = [f for f in m["files"] if f["kind"] != kind]
            refused(m, f"exactly one {kind}, not 0")
        # files of a platform the notes do not name
        refused(dict(self.drop(), notes=linux_tv["notes"]), r"x64\.msi \(msi\) belongs to no platform")
        refused(dict(linux_tv, notes="x\n\nPlatforms: android"), "belongs to no platform")
        for last in ("", "Platforms:", "Platforms: linux,android", "Platforms: android, linux",
                     "Platforms: linux, linux", "Platforms: linux, mac", "platforms: linux",
                     "Platforms: linux, android\nmore", "Platforms: linux, android\u2028",
                     "Platforms: windows, linux, android\n\nPlatforms: linux, android",
                     "**Platforms:** windows\nPlatforms: linux, android", "- __Platforms__: windows\nPlatforms: linux, android",
                     "Platforms\uff1a windows\nPlatforms: linux, android", "x\u2028Platforms: windows\nPlatforms: linux, android"):
            refused(dict(linux_tv, notes="x\n\n" + last), "last line of the notes")
        pub = json.loads(fixture("public.json"))
        self.assertNotIn("aab", [f["kind"] for f in pub["files"]])
        rj.check_platforms(pub)
        # a kind under another platform's name, and an optional file twice
        for kind, platform in (("msi", "android"), ("apk", "any"), ("arch-pkg", "debian-13-amd64"),
                               ("engine-source", "linux-x86_64-arch"), ("source-bundle", "windows-x64")):
            m = self.drop()
            next(f for f in m["files"] if f["kind"] == kind)["platform"] = platform
            refused(m, f"a {kind} is not for platform {platform}")

        def rpm(fedora, name):
            return dict(pub["files"][0], kind="rpm", platform=f"fedora-{fedora}-x86_64", name=name)
        rpms = [f for f in pub["files"] if f["kind"] != "rpm"]
        rj.check_platforms(dict(pub, files=rpms + [rpm(43, "a"), rpm(44, "b")]))
        refused(dict(pub, files=rpms + [rpm(43, "a"), rpm(43, "b")]), "more than one rpm for fedora-43")
        for kind, platform in (("msi-store", "windows-x64"), ("deb", "debian-13-amd64"), ("host-licence", "any")):
            rest = [f for f in pub["files"] if f["kind"] != kind]
            two = [dict(pub["files"][0], kind=kind, platform=platform, name=n) for n in "ab"]
            rj.check_platforms(dict(pub, files=rest + two[:1]))
            refused(dict(pub, files=rest + two), f"more than one {kind}")

    def test_numbers_and_nesting_the_host_refuses(self):
        data = fixture("drop.json")
        nested = lambda n: b"[" * n + b"]" * n  # noqa: E731
        for value in (b"1e999", b"-1e999", b"9" * 400, b"9" * 5000, nested(126), nested(5000), nested(100000)):
            with self.assertRaises(rj.Bad, msg=value[:10]):
                rj.loads(data.replace(b"{", b'{"more": ' + value + b",", 1))
        for value in (b"1e30", b"18446744073709551615", nested(125)):
            rj.loads(data.replace(b"{", b'{"more": ' + value + b",", 1))

    def test_summary_of_notes_that_name_no_platforms(self):
        m = dict(self.drop(), notes="Old notes")
        self.assertIn("| platforms | **the notes do not say** |", sm.approval(b"x", m, []))
        self.assertNotIn("has no files for", sm.page_notes(m, "o/r", "p", "n"))

    def test_platforms_command(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as f:
            f.write("object " + "1" * 40 + "\ntype commit\ntag drop-0.3.0-e01\ntagger P <p@x> 1 +0000\n\n"
                    "Text\n\nPlatforms: linux, android\n-----BEGIN SSH SIGNATURE-----\nAAAA\n"
                    "-----END SSH SIGNATURE-----\n")
            f.flush()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(mk.main(["platforms", "drop-0.3.0-e01", "--tag-object", f.name]), 0)
            self.assertEqual(out.getvalue(), "platforms=linux android\nwindows=0\nlinux=1\nandroid=1\n")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(mk.main(["platforms", "drop-0.3.0-e02", "--tag-object", f.name]), 1)

    def test_page_says_what_is_missing(self):
        m = rj.loads(fixture("drop-linux-tv.json"))
        self.assertIn("This release has no files for Windows.", sm.page_notes(m, "o/r", "p", "n"))
        self.assertIn("nothing for Windows", sm.approval(b"x", m, []))
        self.assertNotIn("no files for", sm.page_notes(self.drop(), "o/r", "p", "n"))

    def test_the_production_root(self):
        """root/ on main: the root the Host has built in, with its real signatures."""
        ns = rj.PRODUCTION_NAMESPACE
        real = os.path.join(os.path.dirname(HERE), "root")
        self.assertTrue(cr.check(real, ns))
        self.assertFalse(cr.check(real, "pyrovision-release-staging"))  # a rehearsal places no real root
        self.assertFalse(cr.check(os.path.join(os.path.dirname(HERE), "none"), "pyrovision-release-staging"))
        with self.assertRaises(rj.Bad):
            cr.check(os.path.join(os.path.dirname(HERE), "none"), ns)
        with open(os.path.join(real, "1.json"), "rb") as f:
            keys = json.load(f)["release_keys"]
        with tempfile.TemporaryDirectory() as d:
            signers = os.path.join(d, "allowed_signers")
            for listed in (keys, keys[:1]):
                with open(signers, "w") as f:
                    f.writelines(f'release@pyrovision.app namespaces="git,{ns}" {k["key"]} {k["id"]}\n' for k in listed)
                if listed is keys:
                    self.assertEqual(cr.check(real, ns, None, signers), 1)
                else:
                    with self.assertRaisesRegex(rj.Bad, "is missing"):
                        cr.check(real, ns, None, signers)
        with open(os.path.join(real, "1.json.sig")) as f:
            r3, y1, y2 = (b + cr.END + "\n" for b in f.read().split(cr.END + "\n")[:3])
        with tempfile.TemporaryDirectory() as d:
            def put(name, data):
                with open(os.path.join(d, name), "wb") as f:
                    f.write(data)
            with open(os.path.join(real, "1.json"), "rb") as f:
                data = f.read()
            put("1.json", data)
            for sig, why in ((r3 + y1, None), (y1 + y2, "not signed by the cold key"), (r3 + r3, "a hardware key of root 1"),
                             (r3, "2 to 8 whole"), (r3 + "x\n" + y1, "outside the signature blocks"),
                             (r3 + y1[:-10], "2 to 8 whole")):
                put("1.json.sig", sig.encode())
                if why is None:
                    self.assertTrue(cr.check(d, ns, real + "-none"))
                    with self.assertRaisesRegex(rj.Bad, "never changes"):
                        cr.check(d, ns, real)
                else:
                    with self.assertRaisesRegex(rj.Bad, why):
                        cr.check(d, ns)
            put("1.json.sig", (r3 + y1).encode())
            put("1.json", data + b"\n")
            with self.assertRaisesRegex(rj.Bad, "built in"):
                cr.check(d, ns)
            put("1.json", data)
            put("2.json", data)
            with self.assertRaisesRegex(rj.Bad, "lacks 2.json.sig"):
                cr.check(d, ns)

    def test_next(self):
        pub = self.drop()
        now = rj.epoch(pub["date"]) + 3600
        m = self.drop()
        m["seq"], m["date"] = pub["seq"] + 1, "2026-12-10T20:00:00Z"
        rj.check_next(m, pub, now)
        # the seq rule (review 4, part A): a gap is a seq signed and abandoned, burned
        for seq in (pub["seq"] + 2, pub["seq"] + rj.MAX_SEQ_GAP):
            m["seq"] = seq
            rj.check_next(m, pub, now)
        for seq, date, at, why in ((pub["seq"], "2026-12-10T20:00:00Z", now, "the same seq"),
                                   (pub["seq"] - 1, "2026-12-10T20:00:00Z", now, "a lower seq"),
                                   (pub["seq"] + rj.MAX_SEQ_GAP + 1, "2026-12-10T20:00:00Z", now, "gap too wide"),
                                   (pub["seq"] + 1, pub["date"], now, "same date"),
                                   (pub["seq"] + 1, "2026-12-10T20:00:00Z", now + 73 * 3600, "too old"),
                                   (pub["seq"] + 1, "2026-12-11T20:00:00Z", now, "future")):
            m["seq"], m["date"] = seq, date
            with self.assertRaises(rj.Bad, msg=why):
                rj.check_next(m, pub, at)
        m["seq"], m["date"] = rj.MAX_SEQ_GAP + 1, "2026-12-10T20:00:00Z"
        with self.assertRaises(rj.Bad, msg="first on a channel: at most MAX_SEQ_GAP"):
            rj.check_next(m, None, now)
        for seq in (1, 2, rj.MAX_SEQ_GAP):
            m["seq"] = seq
            rj.check_next(m, None, now)
        m["files"] = [f for f in m["files"] if f["kind"] != "msi"]
        with self.assertRaises(rj.Bad, msg="the notes name windows, and no msi"):
            rj.check_next(m, None, now)

    def test_stub_mark(self):
        m = self.drop()
        rj.check_namespace(m, "pyrovision-release")
        m["notes"] = rj.STUB_MARK + "\n\n" + m["notes"]
        rj.check_namespace(m, "pyrovision-release-staging")
        with self.assertRaises(rj.Bad):
            rj.check_namespace(m, "pyrovision-release")
        out = sm.approval(json.dumps(m).encode(), m, [])
        self.assertTrue(out.startswith("> **WARNING: STUB PAYLOAD"))

    def test_summary_lists_every_address(self):
        m = rj.loads(fixture("public.json"))
        out = sm.approval(fixture("public.json"), m, [], "41", "2026-12-11T10:00:00Z")
        for f in m["files"]:
            for u in f["urls"]:
                self.assertIn(u, out)
        self.assertIn("| build run | 41, started 2026-12-11T10:00:00Z |", out)

    def test_page_notes_are_fenced(self):
        m = rj.loads(fixture("public.json"))
        m["notes"] = "[click](https://evil.example)\n\nPlatforms: windows, linux, android"
        out = sm.page_notes(m, "Org/pyrovision", "release@pyrovision.app", "pyrovision-release")
        self.assertTrue(out.startswith("```text\n[click]"))
