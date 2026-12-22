"""Run the jobs of the three workflow files on this machine, from the YAML itself (review 2, L2).

The tests used to copy the workflows' steps by hand, so a change in a workflow could not make a
test fail. Here every `run:` block, every `env:` value and every `if:` comes from the file:
  - `${{ ... }}` and `if:` are evaluated by Expr below (the subset these files use: contexts
    inputs, vars, secrets, github, needs, steps, env; literals; == != && || ! and parentheses;
    cancelled(), always(), success(), failure()). Strings compare case-insensitively and a
    missing value equals '' (GitHub's coercion: both are 0);
  - a `run:` block runs as GitHub runs it when a step names no shell: `bash -e {0}` (no
    pipefail), in the job's workspace, with GITHUB_OUTPUT, GITHUB_STEP_SUMMARY, GITHUB_REF, GITHUB_SHA,
    GITHUB_REPOSITORY and RUNNER_TEMP set;
  - a `uses:` step is handed to the caller (checkout, upload-artifact, download-artifact):
    tests/test_pipeline.py stands in for GitHub there;
  - a step the caller names in `replace` (one that needs sudo or the network) is replaced by
    the caller's function, and that is the only step not run from the file.
What this cannot show: GitHub's own rules (environments, approvals, permissions, tokens). The
rehearsal does (REHEARSAL.md).
"""

import os
import re
import subprocess
import tempfile

from test_workflows import load  # the small YAML reader, cross-checked with PyYAML

WF = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".github", "workflows")


class ExprError(Exception):
    pass


class Expr:
    TOKEN = re.compile(r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<num>\d+)|(?P<op>==|!=|&&|\|\||!|\(|\))"
                       r"|(?P<name>[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_*][A-Za-z0-9_-]*)*(?:\(\))?))")

    def __init__(self, text, ctx):
        self.toks = []
        pos = 0
        text = text.strip()
        while pos < len(text):
            m = self.TOKEN.match(text, pos)
            if not m or m.end() == pos:
                raise ExprError(f"cannot read {text[pos:]!r}")
            pos = m.end()
            kind = m.lastgroup
            self.toks.append((kind, m.group(kind)))
        self.i = 0
        self.ctx = ctx

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def value(self):
        v = self.or_()
        if self.i != len(self.toks):
            raise ExprError(f"left over: {self.toks[self.i:]}")
        return v

    @staticmethod
    def truthy(v):
        return v not in (None, "", 0, False)

    def or_(self):
        v = self.and_()
        while self.peek() == ("op", "||"):
            self.take()
            w = self.and_()
            v = v if self.truthy(v) else w
        return v

    def and_(self):
        v = self.cmp()
        while self.peek() == ("op", "&&"):
            self.take()
            w = self.cmp()
            v = w if self.truthy(v) else v
        return v

    def cmp(self):
        # ! binds tighter than == and != (`!a == b` is `(!a) == b`): the order of GitHub's operator
        # table; its page names no precedence in words (review 3, L4)
        v = self.not_()
        if self.peek() in (("op", "=="), ("op", "!=")):
            op = self.take()[1]
            w = self.not_()
            return self.equal(v, w) if op == "==" else not self.equal(v, w)
        return v

    def not_(self):
        if self.peek() == ("op", "!"):
            self.take()
            return not self.truthy(self.not_())
        return self.atom()

    @staticmethod
    def number(v):
        """GitHub's coercion to a number when the two sides differ in type (expressions page:
        "If the types do not match, GitHub coerces the type to a number"): null 0, bool 0/1, a
        string by its JSON number ('' is 0, else NaN), anything else NaN."""
        if v is None:
            return 0.0
        if isinstance(v, bool):
            return 1.0 if v else 0.0
        if isinstance(v, (int, float)):
            return float(v)
        if isinstance(v, str):
            t = v.strip()
            if t == "":
                return 0.0
            try:
                return float(t)
            except ValueError:
                return float("nan")
        return float("nan")

    @classmethod
    def equal(cls, a, b):
        if isinstance(a, str) and isinstance(b, str):
            return a.casefold() == b.casefold()
        if type(a) is type(b) and not isinstance(a, (int, float)):
            return a == b
        return cls.number(a) == cls.number(b)  # NaN equals nothing

    def atom(self):
        kind, tok = self.take()
        if (kind, tok) == ("op", "("):
            v = self.or_()
            if self.take() != ("op", ")"):
                raise ExprError("missing )")
            return v
        if kind == "str":
            return tok[1:-1].replace("''", "'")
        if kind == "num":
            return int(tok)
        if kind == "name":
            if tok.endswith("()"):
                fn = tok[:-2]
                if fn in ("cancelled", "failure"):
                    return False
                if fn in ("always", "success"):
                    return True
                raise ExprError(f"unknown function {fn}")
            if tok in ("true", "false"):
                return tok == "true"
            cur = self.ctx
            for part in tok.split("."):
                cur = cur.get(part) if isinstance(cur, dict) else None
            return cur
        raise ExprError(f"unexpected {tok!r}")


def evaluate(text, ctx):
    return Expr(text, ctx).value()


def interpolate(text, ctx):
    """A YAML value with ${{ }} parts, as GitHub writes it into env or with: (null -> '')."""
    def one(m):
        v = evaluate(m.group(1), ctx)
        if v is None:
            return ""
        if isinstance(v, bool):
            return "true" if v else "false"
        return str(v)
    return re.sub(r"\$\{\{(.*?)\}\}", one, text)


def condition(text, ctx):
    """An if: value, with or without ${{ }} around it."""
    m = re.fullmatch(r"\s*\$\{\{(.*)\}\}\s*", text, re.S)
    return Expr.truthy(evaluate(m.group(1) if m else text, ctx))


class Job:
    def __init__(self, result, outputs, log, summary, steps):
        self.result, self.outputs, self.log, self.summary, self.steps = result, outputs, log, summary, steps

    def __repr__(self):
        return f"Job({self.result}, log tail {self.log[-600:]!r})"


def workflow(name):
    return load(os.path.join(WF, name))[1]


def declared_needs(wf, job_id):
    """The needs: of JOB_ID; an unknown job name stops (GitHub refuses such a workflow file)."""
    needs = wf["jobs"][job_id].get("needs") or []
    needs = [needs] if isinstance(needs, str) else list(needs)
    for n in needs:
        if n not in wf["jobs"]:
            raise ExprError(f"job {job_id} needs {n!r}, which is not a job of this workflow")
    return needs


def order(wf_name):
    """The jobs of WF_NAME in an order their needs allow (file order among equals); a cycle stops."""
    wf = workflow(wf_name)
    done, out = set(), []
    jobs = list(wf["jobs"])
    while len(out) < len(jobs):
        ready = [j for j in jobs if j not in done and set(declared_needs(wf, j)) <= done]
        if not ready:
            raise ExprError(f"{wf_name}: the needs of {sorted(set(jobs) - done)} form a cycle")
        done.add(ready[0])
        out.append(ready[0])
    return out


def run_job(wf_name, job_id, ctx, workspace, base_env, uses=None, replace=None, captured=None):
    """Run one job of WF_NAME. ctx: inputs, vars, secrets, github, needs. Returns a Job: result
    'success', 'failure' or 'skipped' (the job's if: was false)."""
    wf = workflow(wf_name)
    job = wf["jobs"][job_id]
    ctx = dict(ctx, steps={}, env={})
    needs = declared_needs(wf, job_id)
    # a job sees only the needs it declares, and each of them has run (review 3, L4)
    for n in needs:
        if n not in ctx["needs"]:
            raise ExprError(f"{wf_name} {job_id}: runs before its need {n}")
    ctx["needs"] = {n: ctx["needs"][n] for n in needs}
    # GitHub adds success() to a job's if: unless it calls a status function itself
    status_fn = re.search(r"\b(always|cancelled|failure|success)\(\)", job.get("if", ""))
    if not status_fn and any(ctx["needs"].get(n, {}).get("result") != "success" for n in needs):
        return Job("skipped", {}, "", "", [])
    if "if" in job and not condition(job["if"], ctx):
        return Job("skipped", {}, "", "", [])
    os.makedirs(workspace, exist_ok=True)
    env_vals = {}
    for k, v in (wf.get("env") or {}).items():
        env_vals[k] = interpolate(v, ctx)
    ctx["env"] = env_vals
    for k, v in (job.get("env") or {}).items():
        env_vals[k] = interpolate(v, ctx)
    tmp = tempfile.mkdtemp(dir=workspace, prefix=".runner-")
    summary = os.path.join(tmp, "summary.md")
    open(summary, "w").close()
    log = []
    ran = []
    result = "success"
    for n, step in enumerate(job.get("steps", [])):
        label = step.get("name") or step.get("uses") or f"step {n}"
        if "if" in step and not condition(step["if"], ctx):
            continue
        step_env = dict(env_vals)
        for k, v in (step.get("env") or {}).items():
            step_env[k] = interpolate(v, ctx)
        if replace and label in replace:
            ok, out, *outs = replace[label](workspace, step_env)   # (ok, text[, outputs])
            if "id" in step:
                ctx["steps"][step["id"]] = {"outputs": outs[0] if outs else {},
                                            "outcome": "success" if ok else "failure"}
        elif "uses" in step:
            with_ = {k: interpolate(v, ctx) for k, v in (step.get("with") or {}).items()}
            action = step["uses"].split("@")[0]
            if uses is None or action not in uses:
                raise ExprError(f"{wf_name} {job_id}: no stand-in for {action}")
            ok, out = uses[action](workspace, with_)
        else:
            script = os.path.join(tmp, f"step{n}.sh")
            with open(script, "w") as f:
                f.write(step["run"])
            output = os.path.join(tmp, f"out{n}")
            open(output, "w").close()
            env = dict(base_env)
            env.update(step_env)
            env.update({"GITHUB_OUTPUT": output, "GITHUB_STEP_SUMMARY": summary,
                        "GITHUB_REF": ctx["github"]["ref"], "GITHUB_SHA": ctx["github"].get("sha", ""),
                        "GITHUB_REPOSITORY": ctx["github"]["repository"], "RUNNER_TEMP": tmp,
                        "GITHUB_RUN_ATTEMPT": ctx["github"].get("run_attempt", "1")})
            r = subprocess.run(["bash", "-e", script], cwd=workspace, env=env, capture_output=True,
                               text=True)
            out = r.stdout + r.stderr
            ok = r.returncode == 0
            outs = {}
            for line in open(output).read().splitlines():
                k, sep, v = line.partition("=")
                if sep:
                    outs[k] = v
            if "id" in step:
                ctx["steps"][step["id"]] = {"outputs": outs, "outcome": "success" if ok else "failure"}
        log.append(f"--- {label}\n{out}")
        ran.append(label)
        if not ok:
            result = "failure"
            break
    outputs = {k: interpolate(v, ctx) for k, v in (job.get("outputs") or {}).items()}
    text = "\n".join(log)
    summary_text = open(summary).read()
    if captured is not None:
        captured.append(text + "\n" + summary_text)
    return Job(result, outputs, text, summary_text, ran)
