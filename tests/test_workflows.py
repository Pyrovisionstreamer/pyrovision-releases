"""The house rules of the three workflow files (README.md), and the review's fixes in them.

Standard library only: the files are read with the small reader below (the YAML subset these
three files use). Where PyYAML is installed, every file is also read with it and the two
results must be equal, so a mistake of the small reader cannot pass unseen. Every `run:` block
is checked with `bash -n`. Nothing here is skipped.

Run: python3 -m unittest discover -s tests
"""

import base64
import glob
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

try:
    import yaml
except ImportError:  # the small reader is enough; the cross-check needs PyYAML
    yaml = None

HERE = os.path.dirname(os.path.abspath(__file__))
WF = os.path.join(os.path.dirname(HERE), ".github", "workflows")
FILES = sorted(glob.glob(os.path.join(WF, "*.yml")))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
import releasejson as rj  # noqa: E402


class Unsupported(Exception):
    pass


class MiniYaml:
    """Block mappings and sequences, `key: value`, `- item`, `|`/`|-`/`>`/`>-` block scalars,
    plain, single- and double-quoted scalars, `{}`, `[]`, `[a, b]` and comments. Every value is
    a string, as PyYAML's BaseLoader gives it. Anything else raises Unsupported."""

    def __init__(self, text):
        self.lines = text.split("\n")
        self.i = 0

    @staticmethod
    def indent(line):
        return len(line) - len(line.lstrip(" "))

    def skip(self):
        while self.i < len(self.lines):
            s = self.lines[self.i].strip()
            if s and not s.startswith("#"):
                return
            self.i += 1

    def done(self):
        self.skip()
        return self.i >= len(self.lines)

    def parse(self):
        node = self.block(0)
        if not self.done():
            raise Unsupported(f"line {self.i + 1}: {self.lines[self.i]!r}")
        return node

    def block(self, low):
        self.skip()
        line = self.lines[self.i]
        ind = self.indent(line)
        if ind < low:
            raise Unsupported(f"line {self.i + 1}: indent")
        if line[ind:] == "-" or line[ind:].startswith("- "):
            return self.seq(ind)
        return self.mapping(ind)

    def mapping(self, ind):
        d = {}
        while not self.done():
            line = self.lines[self.i]
            cur = self.indent(line)
            if cur < ind:
                break
            body = line[cur:]
            if cur > ind or body.startswith("- "):
                raise Unsupported(f"line {self.i + 1}: {line!r}")
            m = re.match(r"([A-Za-z0-9_.-]+):(?: |$)(.*)", body)
            if not m:
                raise Unsupported(f"line {self.i + 1}: not key: value: {line!r}")
            key = m.group(1)
            if key in d:
                raise Unsupported(f"line {self.i + 1}: duplicate key {key}")
            self.i += 1
            d[key] = self.value(m.group(2), ind)
        return d

    def seq(self, ind):
        out = []
        while not self.done():
            line = self.lines[self.i]
            cur = self.indent(line)
            body = line[cur:]
            if cur != ind or not (body == "-" or body.startswith("- ")):
                break
            item = body[2:]
            if re.match(r"[A-Za-z0-9_.-]+:(?: |$)", item):
                # "- key: value": a mapping whose keys sit two columns in
                self.lines[self.i] = " " * (ind + 2) + item
                out.append(self.mapping(ind + 2))
            else:
                self.i += 1
                out.append(self.scalar(self.uncomment(item).strip()))
        return out

    def value(self, rest, ind):
        rest = self.uncomment(rest).strip()
        if rest in ("|", "|-", ">", ">-"):
            return self.block_scalar(rest, ind)
        if rest:
            return self.scalar(rest)
        if self.done() or self.indent(self.lines[self.i]) <= ind:
            return ""
        return self.block(ind + 1)

    def block_scalar(self, style, ind):
        raw = []
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if line.strip() and self.indent(line) <= ind:
                break
            raw.append(line)
            self.i += 1
        while raw and not raw[-1].strip():
            raw.pop()
        if not raw:
            return ""
        bi = self.indent(next(x for x in raw if x.strip()))
        body = [x[bi:] if x.strip() else "" for x in raw]
        if style.startswith(">"):
            if any(not x or x.startswith(" ") for x in body):
                raise Unsupported("folded scalar with blank or more-indented lines")
            text = " ".join(body)
        else:
            text = "\n".join(body)
        return text if style.endswith("-") else text + "\n"

    @staticmethod
    def uncomment(s):
        q = None
        for k, c in enumerate(s):
            if q:
                if c == q:
                    q = None
            elif c in "'\"" and (k == 0 or s[k - 1] in " [,"):
                q = c
            elif c == "#" and (k == 0 or s[k - 1] == " "):
                return s[:k]
        return s

    @staticmethod
    def scalar(s):
        if s == "{}":
            return {}
        if s.startswith("[") and s.endswith("]"):
            inner = s[1:-1].strip()
            return [MiniYaml.scalar(x.strip()) for x in inner.split(",")] if inner else []
        if len(s) >= 2 and s[0] == s[-1] == '"':
            if "\\" in s:
                raise Unsupported(f"escape in {s!r}")
            return s[1:-1]
        if len(s) >= 2 and s[0] == s[-1] == "'":
            return s[1:-1].replace("''", "'")
        if s[0] in "{&*!%@`|>":
            raise Unsupported(f"scalar {s!r}")
        return s


def load(path):
    with open(path) as f:
        text = f.read()
    return text, MiniYaml(text).parse()


def runs(wf):
    for job_id, job in wf["jobs"].items():
        for step in job.get("steps", []):
            if "run" in step:
                yield job_id, step


# build.yml's real build jobs and what each needs
BUILD_JOBS = {
    "versions": ["verify-tag"],
    "engine": ["verify-tag", "versions"],
    "tv": ["verify-tag", "versions"],
    "host": ["verify-tag", "versions"],
    "deb": ["verify-tag", "host"],
    "deb-test": ["verify-tag", "deb"],
    "rpm": ["verify-tag", "host"],
    "rpm-test": ["verify-tag", "rpm"],
    "metadata": ["verify-tag", "engine", "deb", "rpm"],
}


class Reader(unittest.TestCase):
    def test_small_reader(self):
        doc = ("a: 1  # c\nb: {}\nc: [x, y]\nd: \"q # r\"\ne: |\n  one\n\n    two\n"
               "f: >-\n  p\n  q\ng:\n  - h: 1\n    i: 2\n  - j\n")
        self.assertEqual(MiniYaml(doc).parse(), {
            "a": "1", "b": {}, "c": ["x", "y"], "d": "q # r", "e": "one\n\n  two\n", "f": "p q",
            "g": [{"h": "1", "i": "2"}, "j"]})

    def test_same_as_pyyaml_where_installed(self):
        if yaml is None:
            print("\n  (PyYAML not installed: the cross-check ran on the other Python)", file=sys.stderr)
            return
        for path in FILES:
            text, mine = load(path)
            self.assertEqual(mine, yaml.load(text, Loader=yaml.BaseLoader), os.path.basename(path))


class Workflows(unittest.TestCase):
    def test_three_files(self):
        self.assertEqual([os.path.basename(f) for f in FILES], ["build.yml", "daily.yml", "publish.yml"])

    def test_rules(self):
        for path in FILES:
            name = os.path.basename(path)
            text, wf = load(path)
            self.assertEqual(wf.get("permissions"), {}, f"{name}: permissions {{}} at the top")
            for line in text.splitlines():
                m = re.search(r"uses:\s*(\S+)", line)
                if m:
                    self.assertRegex(m.group(1), r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$", f"{name}: {line}")
                    self.assertRegex(line, r"# v\d+\.\d+\.\d+$", f"{name}: version comment: {line}")
            inputs = wf["on"].get("workflow_dispatch") or {}
            for k, spec in (inputs.get("inputs") or {}).items():
                self.assertIn("type", spec, f"{name}: input {k} has a type")
            for job_id, job in wf["jobs"].items():
                where = f"{name} job {job_id}"
                self.assertIn("permissions", job, f"{where}: names its permissions")
                perms = job["permissions"] or {}
                writes = [k for k, v in perms.items() if v == "write"]
                if writes:
                    self.assertIn("environment", job, f"{where} can write {writes}: names an environment")
                for step in job.get("steps", []):
                    run = step.get("run", "")
                    self.assertNotIn("${{", run, f"{where}: an expression inside run: (use env)")
                    if "uses" in step and "checkout" in step["uses"]:
                        with_ = step.get("with") or {}
                        if with_.get("persist-credentials") != "false":
                            self.assertEqual((name, job_id, with_.get("ref")), ("publish.yml", "publish", "updates"),
                                             f"{where}: only publish's updates checkout keeps credentials")

    def test_environments(self):
        envs = {}
        for path in FILES:
            _, wf = load(path)
            for job_id, job in wf["jobs"].items():
                if "environment" in job:
                    envs[f"{os.path.basename(path)}:{job_id}"] = job["environment"]
        self.assertEqual(envs, {"build.yml:oidc-claims": "sign", "build.yml:sign-windows": "sign",
                                "build.yml:sign-apk": "sign-apk", "build.yml:sign-apk-probe": "sign-apk",
                                "publish.yml:publish": "publish",
                                "publish.yml:publish-env-probe": "publish",
                                "publish.yml:finish-r2": "publish"})

    def test_every_signing_job_waits_for_the_tag_gate(self):
        """Owner's decision A of 2026-12-11: no job of `sign` or `sign-apk` starts before the
        tag check (verify-tag, no secrets) passed. GitHub's needs context holds direct needs
        only, so each job names verify-tag itself. The two probes are the exception: they sign
        nothing, hold no key, and run only while their rehearsal variable is set (test 10)."""
        probes = {"oidc-claims": "PV_SHOW_OIDC_CLAIMS", "sign-apk-probe": "PV_PROBE_SIGN_APK_ENV"}
        _, wf = load(os.path.join(WF, "build.yml"))
        seen = set()
        for job_id, job in wf["jobs"].items():
            if job.get("environment") not in ("sign", "sign-apk"):
                continue
            seen.add(job_id)
            if job_id in probes:
                self.assertIn(f"vars.{probes[job_id]} == '1'", job["if"], job_id)
                self.assertNotIn("needs", job, job_id)
                continue
            needs = job.get("needs", [])
            self.assertIn("verify-tag", [needs] if isinstance(needs, str) else needs, job_id)
            self.assertIn("needs.verify-tag.result == 'success'", job["if"], job_id)
            self.assertIn("github.ref == 'refs/heads/main'", job["if"], job_id)
        self.assertEqual(seen, {"oidc-claims", "sign-windows", "sign-apk", "sign-apk-probe"})

    def test_the_gate_counts_only_in_its_own_attempt(self):
        """Review 7 M1: a re-run of some jobs keeps verify-tag's result and outputs from the
        earlier attempt. Every job after the gate (the build, both signing jobs, release.json)
        compares the gate's attempt with its own; the gate writes the runner's attempt."""
        _, wf = load(os.path.join(WF, "build.yml"))
        jobs = wf["jobs"]
        self.assertEqual(jobs["verify-tag"]["outputs"]["attempt"], "${{ steps.tag.outputs.attempt }}")
        tag_step = [st for st in jobs["verify-tag"]["steps"] if st.get("id") == "tag"][0]
        self.assertIn('echo "attempt=$GITHUB_RUN_ATTEMPT" >> "$GITHUB_OUTPUT"', tag_step["run"])
        after = [j for j, job in jobs.items() if "verify-tag" in (
            [job.get("needs")] if isinstance(job.get("needs"), str) else job.get("needs") or [])]
        self.assertEqual(sorted(after), sorted(["manifest", "sign-apk", "sign-windows", "stub-payload", *BUILD_JOBS]))
        for job_id in after:
            cond = " ".join(jobs[job_id]["if"].split())
            self.assertIn("&& needs.verify-tag.outputs.attempt == github.run_attempt", cond, job_id)

    def test_every_run_block_parses_in_bash(self):
        n = 0
        with tempfile.TemporaryDirectory() as d:
            for path in FILES:
                _, wf = load(path)
                for job_id, step in runs(wf):
                    p = os.path.join(d, "run.sh")
                    with open(p, "w") as f:
                        f.write(step["run"])
                    r = subprocess.run(["bash", "-n", p], capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, f"{os.path.basename(path)} {job_id} "
                                     f"{step.get('name', '')}: {r.stderr}")
                    n += 1
        self.assertGreater(n, 20)


class BuildJobs(unittest.TestCase):
    """The real build jobs of build.yml: what they may hold, and when they and the signing jobs run."""

    def setUp(self):
        self.text, self.wf = load(os.path.join(WF, "build.yml"))
        self.jobs = self.wf["jobs"]

    def plan(self, failed=(), stub="0", windows="0", linux="1", android="1", attempt="1", gate="success",
             sign_apk="1", azure=""):
        """The jobs that run, by the file's own needs: and if:, when the jobs in FAILED fail."""
        import wfrun
        outputs = {"stub": stub, "attempt": attempt, "windows": windows, "linux": linux, "android": android}
        azure_vars = {f"AZURE_{k}": azure for k in ("CLIENT_ID", "TENANT_ID", "SIGNING_ENDPOINT",
                                                    "SIGNING_ACCOUNT", "SIGNING_PROFILE")}
        needs = {"verify-tag": {"result": gate, "outputs": outputs if gate == "success" else {}}}
        ran = []
        for job_id in wfrun.order("build.yml"):
            if job_id == "verify-tag":
                continue
            job = self.jobs[job_id]
            direct = {n: needs[n] for n in wfrun.declared_needs(self.wf, job_id)}
            ctx = {"needs": direct, "vars": {"PV_SIGN_APK": sign_apk, **azure_vars}, "steps": {}, "env": {},
                   "github": {"run_attempt": "1", "ref": "refs/heads/main"}, "inputs": {}, "secrets": {}}
            go = "cancelled()" in job["if"] or all(n["result"] == "success" for n in direct.values())
            go = go and wfrun.condition(job["if"], ctx)
            result = "skipped" if not go else "failure" if job_id in failed else "success"
            if go:
                ran.append(job_id)
            out = {"apk": "1" if android == "1" else ""} if job_id == "stub-payload" and go else {}
            needs[job_id] = {"result": result, "outputs": out}
        return ran

    def test_no_secret_no_identity_no_token(self):
        for job_id, needs in BUILD_JOBS.items():
            job = self.jobs[job_id]
            self.assertEqual(job["permissions"], {}, job_id)
            self.assertNotIn("environment", job, job_id)
            for word in ("secrets.", "github.token", "GITHUB_TOKEN", "vars.", "ACTIONS_ID_TOKEN"):
                self.assertNotIn(word, repr(job), job_id)
            got = job["needs"]
            self.assertEqual([got] if isinstance(got, str) else got, needs, job_id)

    def test_only_the_named_actions(self):
        for job_id in BUILD_JOBS:
            for step in self.jobs[job_id]["steps"]:
                if "uses" in step:
                    self.assertRegex(step["uses"], r"^actions/(upload|download)-artifact@[0-9a-f]{40}$", job_id)

    def test_images_and_downloads_are_pinned(self):
        for job_id in BUILD_JOBS:
            job = self.jobs[job_id]
            if "container" in job:
                self.assertRegex(job["container"]["image"], r"^[a-z]+:[A-Za-z0-9.-]+@sha256:[0-9a-f]{64}$", job_id)
            for step in job["steps"]:
                script = step.get("run", "")
                if "://" in script and re.search(r"\b(curl|wget) ", script):
                    self.assertIn("sha256sum -c", script, f"{job_id}: {step.get('name')}")
                self.assertNotRegex(script, r"(curl|wget)[^\n]*\|\s*(ba)?sh\b", job_id)
        self.assertEqual({j for j in BUILD_JOBS if "container" in self.jobs[j]},
                         {"engine", "deb", "deb-test", "rpm", "rpm-test", "metadata"})

    def test_metadata_check(self):
        """The check's own script, on texts as pacman, dpkg and rpm print them."""
        step = next(st for st in self.jobs["metadata"]["steps"] if "no home path" in st.get("name", ""))
        ours = "Pyrovision Inc. <hello@pyrovision.app>"
        files = "-rwxr-xr-x  0 root   root     123 Dec 21 2026 usr/bin/pyrovision-host"
        good = {"a.text": "packager = Unknown Packager\nbuilddir = /build/x\ninstalled = foo-10.1.2.3-1-any",
                "b.text": f"Maintainer: {ours}\n -- {ours}  Mon, 21 Dec 2026 00:00:00 +0000",
                "c.text": "Vendor      : (none)\nBuild Host  : pyrovision-ci\nlibfoo.so.10.0.0.1",
                "a.files": files, "b.files": files.replace("  0 root   root", " root/root"), "c.files": files}
        lines = {"a.text": ["packager = Jane Roe <jane@example.org>", "packager = Jane Roe", "startdir = /home/jane/pkg",
                            "url = http://192.168.7.9/x", "options = host=10.20.30.40", "x = 172.20.1.2"],
                 "b.text": ["Maintainer: Jane Roe", " -- Jane Roe <jane@example.org>  Mon, 21 Dec 2026 00:00:00 +0000"],
                 "c.text": ["Build Host  : janes-pc", "* Mon Dec 21 2026 Jane Roe"],
                 "a.files": [files.replace("root   root", "jane   jane"), files + "/home/jane/x"]}

        def check(texts):
            with tempfile.TemporaryDirectory() as d:
                os.mkdir(os.path.join(d, "meta"))
                for name, text in texts.items():
                    with open(os.path.join(d, "meta", name), "w") as f:
                        f.write(text + "\n")
                return subprocess.run(["bash", "-e", "-c", step["run"]], cwd=d, capture_output=True, text=True)

        r = check(good)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for name, bad in lines.items():
            for line in bad:
                r = check({**good, name: good[name] + "\n" + line})
                self.assertEqual(r.returncode, 1, f"{line}: {r.stdout}{r.stderr}")
                self.assertNotRegex(r.stdout, r"(?i)jane|192\.168", line)
        self.assertEqual(check({**good, "c.text": "nothing"}).returncode, 1)

    def test_app_key_and_version_code(self):
        """sign-apk's own script with the stand-in SDK: only the build job's files, only this app and
        the tag's versionCode, that above the last published one, and only the expected certificate."""
        import wfrun
        check, step = [st for st in self.jobs["sign-apk"]["steps"] if "run" in st][:2]
        # the files are read before any key is in reach
        self.assertNotIn("secrets.", repr(check))
        self.assertIn("secrets.APK_APP_KEYSTORE", step["env"]["APK_APP_KEYSTORE"])
        key = b"throwaway keystore"
        cert = hashlib.sha256(key).hexdigest()
        env = dict(os.environ, ANDROID_HOME=os.path.join(HERE, "fakes", "android-sdk"),
                   APK_APP_KEYSTORE=base64.b64encode(key).decode(), APK_APP_PASSWORD="throwaway",
                   APK_UPLOAD_KEYSTORE="", APK_UPLOAD_PASSWORD="", UPLOAD_ALIAS="upload")

        def sign(code="17", want=None, package="ca.pyrovision.tv", stub="0", name="pyrovision-tv-0.0.1.apk", hashes=None, **vars_):
            text = f"FAKE-APK versionCode={code} package={package}\n"
            with tempfile.TemporaryDirectory() as d:
                os.mkdir(os.path.join(d, "apk"))
                path = os.path.join(d, "apk", name)
                if name.endswith(".aab"):
                    with zipfile.ZipFile(path, "w") as z:
                        z.writestr("base/manifest/AndroidManifest.xml", text)
                        z.writestr("base/resources.pb", "")
                else:
                    with open(path, "w") as f:
                        f.write(text)
                with open(path, "rb") as f:
                    have = f"{hashlib.sha256(f.read()).hexdigest()}  {name};"
                needs = {"verify-tag": {"outputs": {"versionCode": want or code, "stub": stub}},
                         "tv": {"outputs": {"apk-unsigned": have if hashes is None else hashes}}}
                ctx = {"vars": vars_, "env": {}, "needs": needs, "steps": {}, "github": {}, "inputs": {}, "secrets": {}}
                top = {k: wfrun.interpolate(v, ctx) for k, v in self.wf["env"].items()}
                out = ""
                for st, more in ((check, {k: wfrun.interpolate(v, ctx) for k, v in check["env"].items()}), (step, {})):
                    r = subprocess.run(["bash", "-e", "-c", st["run"]], cwd=d, capture_output=True, text=True,
                                       env={**env, **top, **more, "RUNNER_TEMP": d, "GITHUB_STEP_SUMMARY": os.path.join(d, "summary")})
                    out += r.stdout + r.stderr
                    if r.returncode:
                        break
            return r.returncode, out

        staging = {"RELEASE_NAMESPACE": "pyrovision-release-staging"}
        rc, out = sign(**staging, APK_CERT_SHA256=cert)
        self.assertEqual(rc, 0, out)
        self.assertIn("versionName 0.0.1, versionCode 17", out)
        for vars_, why in (({}, f"certificate SHA-256 {cert}, not 2d9beeae"),
                           ({"APK_CERT_SHA256": cert}, f"certificate SHA-256 {cert}, not 2d9beeae"),  # ignored
                           (staging, "APK_CERT_SHA256 is not a SHA-256"),
                           ({**staging, "APK_CERT_SHA256": "0" * 64}, "not 0000")):
            rc, out = sign(**vars_)
            self.assertEqual(rc, 1, out)
            self.assertIn(why, out)
        for args, why in (({"code": "16"}, "is not above 16"),
                          ({"code": "20502", "want": "20501"}, "is not the tag's 20501"),
                          ({"package": "org.example.other"}, "is the app org.example.other, not ca.pyrovision.tv"),
                          ({"stub": "1"}, "is the app ca.pyrovision.tv, not app.pyrovision.stub"),
                          ({"hashes": "0" * 64 + "  pyrovision-tv-0.0.1.apk;"}, "is not what its job uploaded"),
                          ({"hashes": ""}, "is not what its job uploaded")):
            for name in ("pyrovision-tv-0.0.1.apk", "pyrovision-tv-0.0.1.aab"):
                rc, out = sign(name=name, **args, **staging, APK_CERT_SHA256=cert)
                self.assertEqual(rc, 1, out)
                self.assertIn(why, out)
                self.assertNotIn("with the app key", out)

    @unittest.skipUnless(shutil.which("jarsigner") and shutil.which("keytool"), "no JDK on this machine")
    def test_the_upload_keys_certificate(self):
        """The signing step with a real keystore and jarsigner on an App Bundle."""
        step = next(st for st in self.jobs["sign-apk"]["steps"] if "UPLOAD_ALIAS" in st.get("env", {}))
        self.assertEqual(step["env"]["UPLOAD_CERT_SHA256"], "${{ vars.APK_UPLOAD_CERT_SHA256 }}")
        with tempfile.TemporaryDirectory() as d:
            ks = os.path.join(d, "upload.p12")
            subprocess.run(["keytool", "-genkeypair", "-keystore", ks, "-storetype", "PKCS12", "-storepass", "throwaway",
                            "-alias", "upload", "-keyalg", "RSA", "-dname", "CN=throwaway"], check=True, capture_output=True)
            cert = hashlib.sha256(subprocess.run(["keytool", "-exportcert", "-keystore", ks, "-storepass", "throwaway",
                                                  "-alias", "upload"], check=True, capture_output=True).stdout).hexdigest()
            with open(ks, "rb") as f:
                key = base64.b64encode(f.read()).decode()
            for n, (want, rc, text) in enumerate(((cert, 0, f"with the upload key (certificate SHA-256 {cert})"),
                                                  ("", 0, "::warning::APK_UPLOAD_CERT_SHA256 is not set"),
                                                  ("0" * 64, 1, f"signed with certificate SHA-256 {cert}, not APK_UPLOAD_CERT_SHA256"))):
                w = os.path.join(d, str(n))
                os.makedirs(os.path.join(w, "apk"))
                with zipfile.ZipFile(os.path.join(w, "apk", "a.aab"), "w") as z:
                    z.writestr("base/resources.pb", "x")
                r = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=w, capture_output=True, text=True,
                                   env={**os.environ, "ANDROID_HOME": os.path.join(HERE, "fakes", "android-sdk"), "RUNNER_TEMP": w,
                                        "APK_UPLOAD_KEYSTORE": key, "APK_UPLOAD_PASSWORD": "throwaway", "UPLOAD_ALIAS": "upload",
                                        "UPLOAD_CERT_SHA256": want, "GITHUB_STEP_SUMMARY": os.path.join(w, "s")})
                self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
                self.assertIn(text, r.stdout)

    def test_every_artifact_is_compared_with_its_jobs_hashes(self):
        """Each upload is hashed just before it and output under its name; each job that downloads one
        reads that output. `files` and `release` leave the run: publish.yml checks your signature."""
        makers = {}
        for job_id, job in self.jobs.items():
            steps = job.get("steps", [])
            for n, st in enumerate(steps):
                name = (st.get("with") or {}).get("name")
                if "upload-artifact" not in st.get("uses", "") or name in ("files", "release"):
                    continue
                makers[name] = job_id
                if name == "host-binary":  # one file, by its plain hash
                    continue
                step_id = re.fullmatch(r"\$\{\{ steps\.(\w+)\.outputs\." + name + r" \}\}", job["outputs"][name])[1]
                hashed = next(k for k, x in enumerate(steps) if x.get("id") == step_id)
                self.assertRegex(steps[hashed]["run"], r'\$FILE_SHA256S" _ ' + re.escape(st["with"]["path"].rstrip("/")) + r"\b")
                self.assertLess(hashed, n)
                if step_id == "hashes":  # nothing but uploads after it
                    self.assertTrue(all("upload-artifact" in x.get("uses", "") for x in steps[hashed + 1:]), name)
        self.assertEqual(len(makers), 12)
        for job_id, job in self.jobs.items():
            for st in job.get("steps", []):
                if "download-artifact" in st.get("uses", ""):
                    name = st["with"]["name"]
                    out = "sha256" if name == "host-binary" else name
                    self.assertIn(f"needs.{makers[name]}.outputs.{out}", repr(job["steps"]), f"{job_id}: {name}")

    def test_only_the_same_files_pass(self):
        env = {**os.environ, **{k: self.wf["env"][k] for k in ("FILE_SHA256S", "SAME_FILES")}}
        with tempfile.TemporaryDirectory() as d:
            def write(name, text):
                os.makedirs(os.path.dirname(os.path.join(d, name)) or d, exist_ok=True)
                with open(os.path.join(d, name), "w") as f:
                    f.write(text)

            def same(hashes):
                r = subprocess.run(["bash", "-c", env["SAME_FILES"], "_", d, "parts", hashes], env=env, capture_output=True, text=True)
                self.assertEqual("::error::artifact parts is not what its job uploaded" in r.stdout, r.returncode != 0, r.stdout)
                return r.returncode == 0

            write("b.apk", "one")
            write("previous/a b.deb", "two")
            hashes = subprocess.run(["bash", "-c", env["FILE_SHA256S"], "_", d], env=env, check=True, capture_output=True, text=True).stdout
            self.assertEqual(hashes, "".join(f"{hashlib.sha256(t).hexdigest()}  {n};" for n, t in ((("b.apk"), b"one"), ("previous/a b.deb", b"two"))))
            self.assertTrue(same(hashes))
            self.assertFalse(same(""))
            write(".hidden", "")
            self.assertFalse(same(hashes))
            os.remove(os.path.join(d, ".hidden"))
            os.symlink("/", os.path.join(d, "link"))
            self.assertFalse(same(hashes))
            os.remove(os.path.join(d, "link"))
            write("b.apk", "other")
            self.assertFalse(same(hashes))
            os.remove(os.path.join(d, "b.apk"))
            self.assertFalse(same(hashes))

    def test_too_little_disk_stops_at_once(self):
        for job_id, need in (("engine", 22), ("deb", 8), ("rpm", 8)):
            step = self.jobs[job_id]["steps"][0]
            self.assertIn(f'bash -c "$FREE_DISK" _ {need}\n', step["run"], job_id)
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "bin"))
            with open(os.path.join(d, "bin", "df"), "w") as f:
                f.write('#!/bin/bash\n[[ $1 == -h ]] || printf "Avail\\n%s\\n" "$FREE"\n')
            os.chmod(os.path.join(d, "bin", "df"), 0o755)

            def free(have):
                script = self.wf["env"]["FREE_DISK"]
                self.assertIn(" /host-free/*/", script)
                return subprocess.run(["bash", "-c", script.replace("/host-free/", d + "/host/"), "_", "22"], capture_output=True, text=True,
                                      env={**os.environ, "PATH": f"{d}/bin:{os.environ['PATH']}", "FREE": have})

            for p in ("host/dotnet/sdk/x", "host/android/.cache", "host/ghc/stuck/file"):
                os.makedirs(os.path.join(d, p))
            os.mkdir(os.path.join(d, "host", "empty"))
            stuck = os.path.join(d, "host", "ghc", "stuck")
            os.chmod(stuck, 0o555)
            r = free("22000000000")
            os.chmod(stuck, 0o755)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual([os.listdir(os.path.join(d, "host", x)) for x in ("dotnet", "android", "ghc")], [[], [], ["stuck"]])
            self.assertIn(f"::warning::could not delete all of {d}/host/ghc/: stuck", r.stdout)
            self.assertIn(f"::warning::{d}/host/empty/ is empty", r.stdout)
            r = free("21999999999")
            self.assertEqual(r.returncode, 1)
            self.assertIn("::error::21 GB of disk free after the cleanup, and this job needs 22 GB", r.stdout)

    def test_tv_build_carries_the_tags_version_code(self):
        """Both Gradle runs get it, and the tv job's own lines refuse an APK with another."""
        job = self.jobs["tv"]
        self.assertEqual(job["env"]["VERSION_CODE"], "${{ needs.verify-tag.outputs.versionCode }}")
        runs = "\n".join(st.get("run", "") for st in job["steps"]).replace("\\\n", "")
        gradle = [line for line in runs.splitlines() if "./gradlew" in line]
        self.assertEqual(len(gradle), 2)
        for line in gradle:
            self.assertIn('-Ppyro.versionCode="$VERSION_CODE"', line)
        lines = re.search(r"^badging=.*?is not above[^\n]*", runs, re.M | re.S)[0].replace("37.0.0", "99.0.0")
        for code, want, rc, text in (("20501", "20501", 0, "versionCode 20501"),
                                     ("16", "20501", 1, "versionCode 16 is not the tag's 20501"),
                                     ("16", "16", 1, "versionCode 16 is not above 16")):
            with tempfile.TemporaryDirectory() as d:
                apk = os.path.join(d, "a.apk")
                with open(apk, "w") as f:
                    f.write(f"FAKE-APK versionCode={code}\n")
                r = subprocess.run(["bash", "-eo", "pipefail", "-c", 'apks=("$APK"); ' + lines], capture_output=True, text=True,
                                   env={**os.environ, "APK": apk, "VERSION_CODE": want, "TV_VERSION_CODE_ABOVE": "16",
                                        "ANDROID_HOME": os.path.join(HERE, "fakes", "android-sdk"),
                                        "GITHUB_STEP_SUMMARY": os.path.join(d, "s")})
            self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
            self.assertIn(text, r.stdout)

    def test_drop_suffix_reaches_makepkg(self):
        """The step with stand-ins for runuser, makepkg and the source fetch."""
        step = next(st for st in self.jobs["engine"]["steps"] if st.get("name") == "sources and patches")

        def fetch(version, arch, knows_drop=True):
            with tempfile.TemporaryDirectory() as d:
                for name, text in {
                        "bin/runuser": '#!/bin/bash\nshift 3; exec "$@"\n',
                        "bin/makepkg": "#!/bin/bash\necho pkgver=0.2.5" + ("$PYROVISION_DROP" if knows_drop else "") + " > PKGBUILD\n",
                        "src/scripts/ci/engine-source.sh": "#!/bin/bash\n", "pkg/PKGBUILD": "pkgver=0.0.0\n"}.items():
                    p = os.path.join(d, name)
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    with open(p, "w") as f:
                        f.write(text)
                    os.chmod(p, 0o755)
                r = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], cwd=d, capture_output=True, text=True,
                                   env={**os.environ, "PATH": f"{d}/bin:{os.environ['PATH']}", "VERSION": version, "ARCH_VERSION": arch,
                                        "PKG_DIR": f"{d}/pkg", "ENGINE_SRC": d, "PYROVISION_SOURCE": "x",
                                        "GITHUB_ENV": f"{d}/env"})
                with open(os.path.join(d, "env")) as f:
                    return r.returncode, r.stdout + r.stderr + f.read()

        for version, arch, drop in (("0.2.5-e01", "0.2.5e01", "e01"), ("0.2.5", "0.2.5", "")):
            rc, out = fetch(version, arch)
            self.assertEqual(rc, 0, out)
            self.assertIn(f"PYROVISION_DROP={drop}\n", out)
        # makepkg --noextract runs pkgver() again: without the variable the package loses the suffix
        build = next(st["run"] for st in self.jobs["engine"]["steps"] if "makepkg --noextract" in st.get("run", ""))
        self.assertRegex(build.replace("\\\n", ""), r'env [^\n]*PYROVISION_DROP="\$PYROVISION_DROP"[^\n]*makepkg --noextract')
        rc, out = fetch("0.2.5-e01", "0.2.5e01", knows_drop=False)
        self.assertEqual(rc, 1)
        self.assertIn("pkgver=0.2.5 is not the tag's 0.2.5e01", out)

    @unittest.skipUnless(shutil.which("bsdtar"), "no bsdtar on this machine")
    def test_arch_package_name_and_epoch(self):
        """The epoch leaves the file name and must stay in .PKGINFO, with the tag's version."""
        step = next(st for st in self.jobs["engine"]["steps"] if st.get("name") == "release names")

        def names(pkgver):
            with tempfile.TemporaryDirectory() as d:
                os.mkdir(os.path.join(d, "out"))
                os.mkdir(os.path.join(d, "bundle"))
                open(os.path.join(d, "bundle", "pyrovision-engine-2.0-pyrovision.9-source.tar.zst"), "w").close()
                with open(os.path.join(d, ".PKGINFO"), "w") as f:
                    f.write(f"pkgname = pyrovision\npkgver = {pkgver}\n")
                subprocess.run(["bsdtar", "-cf", "p.pkg.tar.zst", ".PKGINFO"], cwd=d, check=True)
                r = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], cwd=d, capture_output=True, text=True,
                                   env={**os.environ, "PACKAGE": "p.pkg.tar.zst", "ARCH_VERSION": "0.2.5e01", "VERSION": "0.2.5-e01"})
                return r.returncode, r.stdout + r.stderr, sorted(os.listdir(os.path.join(d, "out")))

        rc, out, files = names("2:0.2.5e01-1")
        self.assertEqual(rc, 0, out)
        self.assertEqual(files, ["pyrovision-0.2.5e01-1-x86_64.pkg.tar.zst", "pyrovision-engine-source-0.2.5-e01.tar.zst"])
        for bad in ("0.2.5e01-1", "1:0.2.5e01-1", "2:0.2.5-1", "2.0.2.5e01-1", "2:0.2.5e01-0", "2:0.2.5e01"):
            rc, out, files = names(bad)
            self.assertEqual((rc, files), (1, []), f"{bad}: {out}")
            self.assertIn(f"pkgver = {bad}, not 2:0.2.5e01-<pkgrel>", out)

    def test_a_linux_and_tv_release(self):
        self.assertEqual(sorted(self.plan()), sorted([*BUILD_JOBS, "sign-apk", "manifest"]))
        # no Windows job: Azure set or not, nothing asks for that identity
        self.assertNotIn("sign-windows", self.plan(azure="x"))

    def test_only_the_platforms_the_tag_names(self):
        self.assertEqual(sorted(self.plan(linux="0")), ["manifest", "sign-apk", "tv", "versions"])
        self.assertEqual(sorted(self.plan(android="0")), sorted([*(set(BUILD_JOBS) - {"tv"}), "manifest"]))

    def test_one_failed_build_stops_signing_and_the_manifest(self):
        for job_id in BUILD_JOBS:
            ran = self.plan(failed=[job_id])
            self.assertNotIn("sign-apk", ran, job_id)
            self.assertNotIn("manifest", ran, job_id)
        self.assertNotIn("manifest", self.plan(failed=["sign-apk"]))

    def test_stub_and_real_never_together(self):
        stub = self.plan(stub="1", windows="1", azure="x")
        self.assertEqual(sorted(stub), ["manifest", "sign-apk", "sign-windows", "stub-payload"])
        self.assertNotIn("stub-payload", self.plan())
        self.assertNotIn("sign-windows", self.plan(stub="1", windows="0", azure="x"))

    def test_nothing_runs_past_a_failed_or_old_gate(self):
        for stub in "01":
            self.assertEqual(self.plan(stub=stub, gate="failure"), [])
            self.assertEqual(self.plan(stub=stub, attempt="2"), [])


class ReviewFixes(unittest.TestCase):
    """What the review fixes set in the files themselves. The behaviour (refusals, if:
    conditions, the stub guard, the OIDC checks, branch updates) is tested by running the
    workflows' own steps in tests/test_pipeline.py (review 2, L2: the text checks that stood
    here could not fail when a step changed, so they were removed)."""

    def wf(self, name):
        return load(os.path.join(WF, name))[1]

    def test_m1_no_program_from_the_build_runs_in_publish(self):
        text, p = load(os.path.join(WF, "publish.yml"))
        for job in p["jobs"].values():
            for step in job.get("steps", []):
                if "download-artifact" in step.get("uses", ""):
                    self.assertIn(step["with"]["name"], ("release", "files"))
                self.assertNotRegex(step.get("run", ""), r"in/(tools|files)/[^ ]*\s*(release|$)")
                self.assertNotIn("chmod +x in/", step.get("run", ""))

    def test_retention_fits_the_waits(self):
        """review 2, M-c: the inputs of the signing job are kept 7 days (from when it could wait
        for a tap; nothing waits since 2026-12-11, and nothing in them is code-signed); the
        code-signed files are kept 1 day (read minutes later); files and release.json as long
        as publish accepts them (72 hours)."""
        b = self.wf("build.yml")
        kept = {}
        for job in b["jobs"].values():
            for step in job.get("steps", []):
                if "upload-artifact" in step.get("uses", ""):
                    kept[step["with"]["name"]] = int(step["with"].get("retention-days", "90"))
        self.assertEqual(kept, {"messages": 7, "win-unsigned": 7, "other-files": 7, "win-signed": 1,
                                "apk-unsigned": 7, "apk-signed": 1,
                                "source-files": 7, "engine-files": 7, "tv-files": 7,
                                "host-binary": 1, "deb-packages": 1, "rpm-packages": 1,
                                "files": rj.MAX_AGE_SECONDS // 86400,
                                "release": rj.MAX_AGE_SECONDS // 86400})

    def test_needs_name_real_jobs_and_expressions_read_as_github_does(self):
        """review 3, L4: a needs: entry that names no job, or a cycle, stops the test runner (GitHub
        refuses such a file); a job sees only the needs it declares. Expressions: ! binds tighter
        than ==, and two sides of different types compare as numbers."""
        import wfrun
        for name in ("build.yml", "publish.yml", "daily.yml"):
            self.assertEqual(sorted(wfrun.order(name)), sorted(self.wf(name)["jobs"]))
        ev = wfrun.evaluate
        self.assertIs(ev("!'a' == false", {}), True)     # (!'a') == false
        self.assertIs(ev("!('a' == 'b')", {}), True)
        self.assertIs(ev("'1' == 1", {}), True)
        self.assertIs(ev("'x' == 0", {}), False)
        self.assertIs(ev("x.y == ''", {}), True)          # a missing value is null, null == '' (0 == 0)
        self.assertIs(ev("'Success' == 'success'", {}), True)


if __name__ == "__main__":
    unittest.main()
