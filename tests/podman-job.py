#!/usr/bin/env python3
"""Run one build job of build.yml in podman, from the YAML itself, on a local source repo.

    tests/podman-job.py JOB --source BARE_REPO --work DIR [--version 0.2.4] [--env K=V ...]
                        [--volume A:B[:ro] ...] [--podman ARG ...]

For what the unit tests can't show: that the real steps build. Every `run:` block runs with bash
in the job's container image (a job without one: --runner-image, a stand-in for GitHub's
ubuntu-24.04 with a user who has sudo), with GITHUB_ENV, GITHUB_PATH and GITHUB_OUTPUT read
between steps as GitHub does. The source repo stands in for github.com; nothing else of this
machine is in the container. Artifacts go to and come from DIR/artifacts/NAME. --env overrides
an env: value of the job (CUDA_ARCHITECTURES=86). DIR/JOB.log has the output, and the last
lines give each step's time. Not shown: GitHub's runners, permissions and approvals.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import releasejson  # noqa: E402
import wfrun  # noqa: E402

a = argparse.ArgumentParser()
a.add_argument("job")
a.add_argument("--source", required=True)
a.add_argument("--work", required=True)
a.add_argument("--version", default="0.2.4")
a.add_argument("--runner-image", default="localhost/pv-runner")
a.add_argument("--env", action="append", default=[])
a.add_argument("--volume", action="append", default=[])
a.add_argument("--podman", action="append", default=[], help="an argument for podman itself, e.g. --root=DIR")
a.add_argument("--run", action="append", default=[], help="an argument for podman run, e.g. --memory=8g")
o = a.parse_args()

wf = wfrun.workflow("build.yml")
job = wf["jobs"][o.job]
source, work = os.path.abspath(o.source), os.path.abspath(o.work)
commit = subprocess.run(["git", "-C", source, "rev-parse", "HEAD"], check=True, capture_output=True,
                        text=True).stdout.strip()
out = {"commit": commit, "version": o.version, "arch_version": o.version.replace("-", ""), "stub": "0", "attempt": "1",
       "windows": "0", "linux": "1", "android": "1"}
tag = ("drop-" if "-e" in o.version else "v") + o.version
out["versionCode"] = str(releasejson.parse_tag(tag)["versionCode"])


def outputs_of(n):
    """What job N output: the hashes of its artifacts, from an earlier run's files."""
    got = {}
    for step in wf["jobs"][n]["steps"]:
        art = os.path.join(work, "artifacts", (step.get("with") or {}).get("name", ""))
        if "upload-artifact" in step.get("uses", "") and os.path.isdir(art):
            got[os.path.basename(art)] = subprocess.run(["bash", "-c", wf["env"]["FILE_SHA256S"], "_", art], check=True,
                                                        capture_output=True, text=True).stdout
    if "host-binary" in got:
        got["sha256"] = got["host-binary"].split()[0]
    return got


ctx = {"inputs": {"tag": tag}, "vars": {}, "secrets": {}, "steps": {}, "env": {},
       "github": {"ref": "refs/heads/main", "run_attempt": "1"},
       "needs": {n: {"result": "success", "outputs": out if n == "verify-tag" else outputs_of(n)}
                 for n in wfrun.declared_needs(wf, o.job)}}
if not wfrun.condition(job["if"], ctx):
    sys.exit(f"{o.job}: its if: is false")
env = {k: wfrun.interpolate(v, ctx) for scope in (wf, job) for k, v in (scope.get("env") or {}).items()}
env.update(GITHUB_ACTIONS="true", CI="true", RUNNER_TEMP="/__w/_temp", GITHUB_WORKSPACE="/__w/ws",
           GITHUB_ENV="/__w/_temp/env", GITHUB_PATH="/__w/_temp/path", GITHUB_OUTPUT="/__w/_temp/output",
           GITHUB_STEP_SUMMARY="/__w/_temp/summary")
env.update(kv.split("=", 1) for kv in o.env)

box = job.get("container")
image = box["image"] if box else o.runner_image
if box:
    image = re.sub(r":[^:@/]+@", "@", "docker.io/library/" + image)
pod = ["podman", *o.podman]
name = f"pv-job-{o.job}-{os.getpid()}"
os.makedirs(work, exist_ok=True)
log = open(os.path.join(work, f"{o.job}.log"), "w")
times = []


def say(text):
    print(text, flush=True)
    log.write(text + "\n")
    log.flush()


def inside(script, extra=None, cwd="/__w/ws"):
    args = [x for k, v in {**env, **(extra or {})}.items() for x in ("-e", f"{k}={v}")]
    path = f'PATH="{":".join(paths)}:$PATH"; ' if paths else ""
    return subprocess.run([*pod, "exec", "-i", "-w", cwd, *args, name, "bash", "--noprofile", "--norc", "-c",
                           path + 'exec bash --noprofile --norc -eo pipefail /dev/stdin < <(printf %s "$0")', script],
                          stdin=subprocess.DEVNULL, stdout=log, stderr=log).returncode


def runner_file(f):
    r = subprocess.run([*pod, "exec", name, "sh", "-c", f"cat {f}; : > {f}"], capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"reading {f} in the container failed ({r.returncode}): {r.stderr}")
    return [x for x in r.stdout.splitlines() if x]


paths, rc = [], 0
gitconfig = f'[url "file:///source"]\n\tinsteadOf = https://github.com/{env["SOURCE_REPO"]}\n[safe]\n\tdirectory = /source\n'
opts = (box or {}).get("options", "").split()
subprocess.run([*pod, "run", "-d", "--rm", "--name", name, "--init", *opts, *o.run,
                *[x for v in [f"{source}:/source:ro", *o.volume] for x in ("-v", v)],
                image, "sleep", "infinity"], check=True, stdout=subprocess.DEVNULL)
try:
    subprocess.run([*pod, "exec", "-u", "0", name, "sh", "-c",
                    "mkdir -p /__w/ws /__w/_temp && cd /__w/_temp && : > env && : > path && : > output && : > summary"
                    " && printf %s \"$0\" > /etc/gitconfig" + ("" if box else " && chown -R runner /__w"), gitconfig],
                   check=True)
    for n, step in enumerate(job["steps"]):
        label = step.get("name") or step.get("uses", "").split("@")[0]
        say(f"=== {o.job}: {label}")
        t = time.time()
        if "uses" in step:
            w, action = step["with"], step["uses"].split("@")[0]
            art = os.path.join(work, "artifacts", w["name"])
            if action == "actions/upload-artifact":
                shutil.rmtree(art, ignore_errors=True)
                os.makedirs(art)
                rc = subprocess.run([*pod, "cp", f"{name}:/__w/ws/{w['path'].rstrip('/')}/.", art]).returncode
                files = [os.path.join(d, f) for d, _, fs in os.walk(art) for f in fs]
                if not files or any(c in os.path.basename(f) for f in files for c in '":<>|*?'):
                    say(f"upload-artifact would refuse: {files}")
                    rc = 1
            elif action == "actions/download-artifact":
                inside(f"mkdir -p {w['path']}")
                rc = subprocess.run([*pod, "cp", art + "/.", f"{name}:/__w/ws/{w['path']}"]).returncode
                # an artifact keeps no modes
                inside(f"find {w['path']} -type f -exec chmod 644 {{}} +")
            else:
                sys.exit(f"no stand-in for {action}")
        else:
            rc = inside(step["run"], {k: wfrun.interpolate(v, ctx) for k, v in (step.get("env") or {}).items()})
            if rc == 0:
                env.update(line.split("=", 1) for line in runner_file("/__w/_temp/env"))
                paths[:0] = reversed(runner_file("/__w/_temp/path"))
            if rc == 0 and "id" in step:
                ctx["steps"][step["id"]] = {"outputs": dict(x.split("=", 1) for x in runner_file("/__w/_temp/output"))}
        times.append((label, time.time() - t))
        if rc:
            say(f"FAILED ({rc}): {label}")
            break
    subprocess.run([*pod, "exec", name, "bash", "-c",
                    "echo peak memory: $(( $(cat /sys/fs/cgroup/memory.peak) / 1048576 )) MiB; du -xsm /* 2>/dev/null | sort -n | tail -8"],
                   stdout=log, stderr=log)
    size = subprocess.run([*pod, "ps", "-s", "--filter", f"name={name}", "--format", "{{.Size}}"], capture_output=True, text=True)
    say("container size: " + size.stdout.strip())
finally:
    subprocess.run([*pod, "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for label, s in times:
    say(f"{s:8.0f} s  {label}")
for k, v in (job.get("outputs") or {}).items():
    say(f"output {k}={wfrun.interpolate(v, ctx)}")
say(f"{o.job}: " + ("FAILED" if rc else "passed"))
sys.exit(1 if rc else 0)
