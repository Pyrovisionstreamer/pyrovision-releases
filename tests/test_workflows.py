"""The house rules of the three workflow files (README.md), and the review's fixes in them.

Standard library only: the files are read with the small reader below (the YAML subset these
three files use). Where PyYAML is installed, every file is also read with it and the two
results must be equal, so a mistake of the small reader cannot pass unseen. Every `run:` block
is checked with `bash -n`. Nothing here is skipped.

Run: python3 -m unittest discover -s tests
"""

import glob
import os
import re
import subprocess
import sys
import tempfile
import unittest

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
        self.assertEqual(sorted(after), ["manifest", "sign-apk", "sign-windows", "stub-payload"])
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
