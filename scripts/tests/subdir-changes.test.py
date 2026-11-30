#!/usr/bin/env python3
"""The `changes` job of a subdirectory project's quality workflow, driven on real git
histories (specs/20261130-monorepo-subdir, AC-1.2, AC-1.5).

The job decides whether a push runs the project's gates. Getting it wrong one way silently
skips the gates on a change that needed them; the other way just costs minutes. So the
script is EXTRACTED from a real render of the template — not restated here — and run the
way GitHub runs it: its env variables, a real $GITHUB_OUTPUT file, a real repository.

  only another project changed           → project=false
  a file of this project changed          → project=true
  only this project's workflow changed    → project=true
  a new branch (all-zero before sha)      → project=true   (a doubt runs the gates)
  a base sha the clone does not have      → project=true
  a pull request touching this project    → project=true
  a pull request touching only another    → project=false

Run: uv run --with pyyaml python scripts/tests/subdir-changes.test.py   (needs copier)
"""
import os
import shutil
import subprocess
import sys
import tempfile

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ZERO = "0" * 40
passed = failed = 0


def case(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  ok    {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}\n        {detail}")


def git(cwd, *args):
    r = subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c",
                        "commit.gpgsign=false", "-C", cwd, *args],
                       capture_output=True, text=True, check=True)
    return r.stdout.strip()


copier = shutil.which("copier") or shutil.which("uvx")
if not copier:
    sys.exit("subdir-changes: needs copier (or uvx) on PATH")
cmd = [copier] if copier.endswith("copier") else [copier, "copier"]

work = tempfile.mkdtemp()
try:
    render = os.path.join(work, "render")
    subprocess.run(cmd + ["copy", "--defaults", "--trust", "--quiet", "--vcs-ref", "HEAD",
                          "--data", "preset=go-service", "--data", "repo_path=services/orders",
                          "--data", "project_slug=orders", "--data", "gates_ref=gates-v20",
                          "--answers-file", "services/orders/.copier-answers.yml", ROOT, render],
                   check=True, capture_output=True)
    wf = yaml.safe_load(open(os.path.join(render, ".github/workflows/quality-orders.yml")))
    step = wf["jobs"]["changes"]["steps"][1]
    script, env = step["run"], step["env"]
    case("the rendered changes job looks at the project and its workflow",
         env["PROJECT"] == "services/orders" and env["WORKFLOW"] == ".github/workflows/quality-orders.yml",
         str(env))

    # A repository with two projects and this project's workflow.
    repo = os.path.join(work, "repo")
    os.makedirs(os.path.join(repo, "services/orders"))
    os.makedirs(os.path.join(repo, "services/billing"))
    os.makedirs(os.path.join(repo, ".github/workflows"))
    git(repo, "init", "-q", "--template=")
    for p in ("services/orders/a.go", "services/billing/b.go", ".github/workflows/quality-orders.yml",
              "README.md"):
        open(os.path.join(repo, p), "w").write("v1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    base = git(repo, "rev-parse", "HEAD")

    def commit(path):
        open(os.path.join(repo, path), "a").write("change\n")
        git(repo, "commit", "-qam", f"touch {path}")
        return git(repo, "rev-parse", "HEAD")

    def decide(event, before="", pr_base=""):
        out = os.path.join(work, "github_output")
        open(out, "w").close()
        e = dict(os.environ, EVENT=event, BEFORE=before, PR_BASE=pr_base,
                 PROJECT=env["PROJECT"], WORKFLOW=env["WORKFLOW"], GITHUB_OUTPUT=out)
        r = subprocess.run(["bash", "-e", "-c", script], cwd=repo, env=e, capture_output=True, text=True)
        vals = dict(l.split("=", 1) for l in open(out).read().split() if "=" in l)
        return vals.get("project"), r

    def reset_to(sha):
        git(repo, "reset", "-q", "--hard", sha)

    commit("services/billing/b.go")
    v, r = decide("push", before=base)
    case("only another project changed → false", v == "false", f"{v} {r.stdout}{r.stderr}")

    reset_to(base); commit("README.md")
    v, r = decide("push", before=base)
    case("only a root file outside every project changed → false", v == "false", f"{v} {r.stderr}")

    reset_to(base); commit("services/orders/a.go")
    v, r = decide("push", before=base)
    case("a file of this project changed → true", v == "true", f"{v} {r.stderr}")

    reset_to(base); commit(".github/workflows/quality-orders.yml")
    v, r = decide("push", before=base)
    case("only this project's workflow changed → true", v == "true", f"{v} {r.stderr}")

    reset_to(base); commit("services/billing/b.go")
    v, r = decide("push", before=ZERO)
    case("a new branch (all-zero before) → true", v == "true", f"{v} {r.stderr}")

    v, r = decide("push", before="deadbeef" * 5)
    case("an unknown base sha → true", v == "true", f"{v} {r.stderr}")

    reset_to(base); commit("services/orders/a.go")
    v, r = decide("pull_request", pr_base=base)
    case("a pull request touching this project → true", v == "true", f"{v} {r.stderr}")

    reset_to(base); commit("services/billing/b.go")
    v, r = decide("pull_request", pr_base=base)
    case("a pull request touching only another project → false", v == "false", f"{v} {r.stderr}")

    v, r = decide("workflow_dispatch")
    case("any other event (no base) → true", v == "true", f"{v} {r.stderr}")
finally:
    shutil.rmtree(work)

print(f"\nsubdir-changes: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
