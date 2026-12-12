#!/usr/bin/env python3
"""D-SHALLOW-1 component regression (WF-009): the history a native run is judged on, through the real submit pipeline.

The chain is the production one, minus the scheduler and the controller: `request.submit` with `RunRepo.fetch_base` wired (as
`forge-sched.py serve` wires it), then the worker's checkout of the base exactly as a host attempt builds it (a tree without .git,
then `wsinit.py --repo <repo.git> --sha <base>`), then the SHIPPED `native-gate.py prepare` in that checkout. Nothing is a stand-in.

It is written against interfaces the pre-fix candidate (7ca1a88) already had, so the same file is the fail-then-pass proof:
on 7ca1a88 the run repository held the base at depth 1, the checkout's history was one parentless commit holding the whole
tree, and prepare refused every v8-shaped request with "work predates the prepared base"; a shallow source was accepted silently.

Cases: the v8 acceptance shape (a baseline commit, then a spec-only commit); the spec several commits before the authorized
revision with spec-directory bookkeeping between; genuine work between the spec and the base (still refused); a source that is
itself a shallow clone (refused at submit, actionable); and the original failure - a run repository already holding the base as
a depth-1 boundary (deepened, then judged on complete history).

The end-to-end proof (scheduler, controller, delivery, the real verify with every production check) is forgesched-scenarios s15
on Linux. Run: .venv/bin/python scripts/tests/forgesched-history.test.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import forgesched_testlaunch as L  # noqa: E402
import forgerun_testlib as T  # noqa: E402

from forgesched import request as R  # noqa: E402

C = T.Checker("forgesched-history")
NATIVE_GATE = os.path.join(L.SCRIPTS, "native-gate.py")
WSINIT = os.path.join(L.SCRIPTS, "forgesched", "wsinit.py")
SPEC_REL = "specs/0001-demo/spec.md"
ROOT = os.path.realpath(tempfile.mkdtemp(prefix="fshist-"))


def make_src(name, steps):
    """An owner-only source repository: a baseline commit, then `steps` [(message, {path: text | None})]. -> (path, head)."""
    old = os.umask(0o077)
    try:
        src = os.path.join(ROOT, name)
        os.makedirs(src)
        L.git(src, "init", "-q", "-b", "main")
        L.git(src, "config", "user.email", "t@t")
        L.git(src, "config", "user.name", "T")
        for message, files in [("chore: baseline", {"README.md": "fixture\n", "src/greeting.ts": "export const g = 1;\n",
                                                     "docs/.keep": ""})] + list(steps):
            for rel, text in files.items():
                p = os.path.join(src, rel)
                if text is None:
                    os.unlink(p)
                    continue
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w") as f:
                    f.write(text)
            L.git(src, "add", "-A")
            L.git(src, "commit", "-q", "--allow-empty", "-m", message)
        return src, L.git(src, "rev-parse", "HEAD")
    finally:
        os.umask(old)


def submit(w, src, base, tag):
    req = {"schema": R.SCHEMA, "request_id": "h-%s" % tag, "repo": src, "base": base, "feature": "specs/0001-demo",
           "objective": "history %s" % tag, "acceptance": ["AC-1"], "profile": "native", "rigor": "production",
           "declared_risk": "low", "harness": {"adapter": "fake"}, "scope": {"paths": ["src/**"]},
           "envelope": {"backend": "host", "network_policy": "unrestricted"}, "preauthorized": ["spec-approval"]}
    adapters, _ = L.fake_adapters()
    return R.submit(w.store, w.cfg, req, os.geteuid(), adapters, spec_reader=R.git_blob_reader(os.path.join(src, ".git")),
                    fetch_base=w.run_repo.fetch_base, node_profile="trusted_development")


def worker_prepare(w, base):
    """A host attempt's checkout of `base` (a tree, then wsinit from repo.git), and the real prepare in it.
    -> (exit, refusals, commits in the checkout's history, shallow?)."""
    ws = w.run_repo.scratch_checkout(base)
    try:
        shutil.rmtree(os.path.join(ws, ".git"))
        p = subprocess.run([sys.executable, "-I", "-S", WSINIT, "--repo", w.run_repo.path, "--sha", base, "--",
                            sys.executable, NATIVE_GATE, "prepare", "--feature", "0001-demo", "--root", "."],
                           cwd=ws, capture_output=True, text=True, timeout=300,
                           env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": ws, "LANG": "C.UTF-8"})
        try:
            out = json.loads(p.stdout) if p.stdout.strip().startswith("{") else {}
        except ValueError:
            out = {}
        count = L.git(ws, "rev-list", "--count", "HEAD", check=False)
        return p.returncode, out.get("refusals") or [], count, os.path.exists(os.path.join(ws, ".git", "shallow"))
    finally:
        shutil.rmtree(ws, ignore_errors=True)


SPEC = L.SPEC
w = L.World(root=os.path.join(ROOT, "world"))

print("# 1. the v8 acceptance shape: a valid baseline, then a spec-only commit")
src, base = make_src("v8", [("docs(spec): 0001-demo", {SPEC_REL: SPEC})])
rep = submit(w, src, base, "v8")
C.check("submit accepted", (rep.get("ok"), rep.get("error")), (True, None))
code, refusals, count, shallow = worker_prepare(w, base)
print("#   prepare exit %s, refusals %s, history %s commit(s), shallow %s" % (code, refusals, count, shallow))
C.check("the worker's checkout carries the whole ancestry of the base (2 commits, not shallow)", (count, shallow), ("2", False))
C.check("the real prepare does not refuse (no 'work predates the prepared base')", (code != 3, refusals), (True, []))

print("# 2. the spec several commits before the authorized revision, with valid bookkeeping between")
src, base = make_src("early", [("docs(spec): 0001-demo", {SPEC_REL: SPEC}),
                               ("docs(spec): notes", {"specs/0001-demo/notes.md": "context\n"}),
                               ("docs(spec): clarify", {SPEC_REL: SPEC + "\nClarified.\n"}),
                               ("docs(spec): more notes", {"specs/0001-demo/notes.md": "more\n"})])
rep = submit(w, src, base, "early")
C.check("submit accepted", (rep.get("ok"), rep.get("error")), (True, None))
code, refusals, count, shallow = worker_prepare(w, base)
print("#   prepare exit %s, refusals %s, history %s commit(s), shallow %s" % (code, refusals, count, shallow))
C.check("the checkout has every commit back to the baseline", (count, shallow), ("5", False))
C.check("the real prepare does not refuse", (code != 3, refusals), (True, []))

print("# 3. genuine work between the spec and the base is still refused")
src, base = make_src("predates", [("docs(spec): 0001-demo", {SPEC_REL: SPEC}),
                                  ("feat: early work", {"src/early.ts": "export const early = 1;\n"})])
rep = submit(w, src, base, "predates")
C.check("submit accepted (prepare is the gate that decides)", rep.get("ok"), True)
code, refusals, count, shallow = worker_prepare(w, base)
print("#   prepare exit %s, refusals %s" % (code, refusals))
C.check("prepare refuses exactly the early work, on complete history",
        (code, any("predates the prepared base" in r and "src/early.ts" in r and "README.md" not in r for r in refusals),
         any("history incomplete" in r for r in refusals)), (3, True, False))

print("# 4. a source that is itself a shallow clone: refused at submit, never judged")
full, fbase = make_src("full", [("docs(spec): 0001-demo (4)", {SPEC_REL: SPEC})])
shallow_src = os.path.join(ROOT, "shallow-clone")
subprocess.run(["git", "clone", "-q", "--no-local", "--depth", "1", "file://" + full, shallow_src], check=True,
               capture_output=True, env=L.GITENV)
rep = submit(w, shallow_src, fbase, "shallow-src")
det = rep.get("detail") or {}
C.check("refused base_invalid / history_incomplete with the remedy",
        (rep.get("ok"), rep.get("error"), det.get("reason"), "--unshallow" in str(det.get("message"))),
        (False, "base_invalid", "history_incomplete", True))

print("# 5. the original failure: the run repository already holds the base as a depth-1 boundary")
src, base = make_src("orig", [("docs(spec): 0001-demo (5)", {SPEC_REL: SPEC})])
w.run_repo.fetch_base(src, base)                      # the pre-fix submit's fetch (the full profile's still)
C.check("setup: the run repository is shallow at the base", os.path.exists(os.path.join(w.run_repo.path, "shallow")), True)
rep = submit(w, src, base, "orig")
C.check("submit accepted", (rep.get("ok"), rep.get("error")), (True, None))
code, refusals, count, shallow = worker_prepare(w, base)
print("#   prepare exit %s, refusals %s, history %s commit(s), shallow %s" % (code, refusals, count, shallow))
C.check("submit deepened it: the checkout has the whole ancestry", (count, shallow), ("2", False))
C.check("the real prepare does not refuse", (code != 3, refusals), (True, []))

w.close()
shutil.rmtree(ROOT, ignore_errors=True)
C.done()
