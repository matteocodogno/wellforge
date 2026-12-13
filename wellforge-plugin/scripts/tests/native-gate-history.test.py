#!/usr/bin/env python3
"""D-SHALLOW-1 (WF-009): native-gate.py judges history, so truncated history is refused explicitly, never judged as complete.

`prepare` reads the spec's first commit and the work between it and base (H1, the predating-work check); `verify` diffs base..HEAD,
re-reads the prepared spec from history and runs secret-scan over every commit. In a shallow clone the boundary commit has no parents:
`git log --diff-filter=A` dates the spec to it and `git show` lists the whole tree as added by it, which made every file "work that
predates the base" in the WF-009 Linux acceptance. forge-state's `history_gap` reports the gap; prepare refuses, verify stops before
any check. Each property on a throwaway repository and its clones (depth 1, a depth inside the history, one past it, a partial clone).

Self-contained (reads nothing outside this plugin's scripts/ and config/), so forgesched-mutants.py can run it in a copied tree.
Run: uv run --with pyyaml python <this file>
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sp = importlib.util.spec_from_file_location("native_gate", os.path.join(HERE, "..", "native-gate.py"))
NG = importlib.util.module_from_spec(sp)
sp.loader.exec_module(NG)
FS = NG.FS

passed = failed = 0


def check(desc, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"  FAIL: {desc}\n        want {want!r}\n        got  {got!r}")


def cmds(fail=(), blocked=(), missing_tool=False):
    """Trivial commands for every native check; `fail` exits 1, `blocked` is not runnable."""
    def c(cid):
        return {"run": "false" if cid in fail else ("exit 127" if cid in blocked else "true")}
    stack = {cid: c(cid) for cid in ("lint", "typecheck", "build", "tests", "coverage", "sast-high", "mutation")}
    stack["sast"] = {"same_as": "sast-high"}
    stack["cve-audit"] = dict(c("cve-audit"), network=True, network_error="ENOTFOUND")
    return {"version": "test-commands",
            "stacks": {"fake": {"detect": ["stack.marker"], "tools": ["no-such-tool-xyz"] if missing_tool else [],
                                "checks": stack}},
            "repo": {"secret-scan": c("secret-scan"), "linear-history": {"builtin": "linear-history"},
                     "commit-lint": {"builtin": "commit-lint"}}}


CMDS = cmds()
NG.load_commands = lambda: CMDS


def sh(root, *args):
    return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, check=True).stdout.strip()


def write(root, rel, text, mode="w"):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, mode).write(text)


def commit(root, msg):
    sh(root, "add", "-A")
    sh(root, "commit", "-q", "--allow-empty", "-m", msg)
    return sh(root, "rev-parse", "HEAD")


SLUG = "20261210-greet"
SPEC = f"specs/{SLUG}/spec.md"


def spec_text(footprint=("api/src/greet/**",), risk="low", rigor="mvp", extra=""):
    fp = "\n".join(f"  - \"{g}\"" for g in footprint) if footprint is not None else None
    return ("---\nid: 20261210\nslug: greet\nstatus: approved\nrigor: " + rigor + "\nprofile: native\n"
            + (f"risk: {risk}\n" if risk else "") + (f"footprint:\n{fp}\n" if fp else "") + extra
            + "---\n\n# Greet\n\n## User stories\n- AC-1: GET /greet returns hello.\n- AC-2: an empty name is rejected.\n")


def project(**spec_kw):
    d = tempfile.mkdtemp(prefix="ng-")
    subprocess.run(["git", "init", "-q", "-b", "main", d], check=True, capture_output=True)
    for k, v in (("user.email", "t@t"), ("user.name", "T"), ("commit.gpgsign", "false")):
        sh(d, "config", k, v)
    write(d, "api/stack.marker", "")
    write(d, "api/src/greet/index.ts", "export const greet = (n: string) => `hi ${n}`;\n")
    write(d, "api/src/routes/health.ts", "export const health = () => 'ok';\n")
    write(d, "api/src/legacy/old.ts", "// checks the bearer header before serving\nexport const old = 1;\n")
    write(d, ".gitignore", ".forge/\n")
    commit(d, "chore: baseline")
    write(d, SPEC, spec_text(**spec_kw))
    commit(d, "docs(greet): spec")
    return d


def run(cmd, root, *extra):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = NG.main([cmd, "--feature", SLUG, "--root", root, *extra])
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 5
            err.write(str(e))
    text = out.getvalue()
    try:
        data = json.loads(text) if text.strip().startswith("{") else {}
    except json.JSONDecodeError:
        data = {}
    return code, data, err.getvalue()


def prepared(**spec_kw):
    d = project(**spec_kw)
    code, data, err = run("prepare", d)
    assert code == 0, (code, data, err)
    commit(d, "chore(greet): prepare")
    return d


def review(root, verdict="PASS", acs=("AC-1", "AC-2"), blocking=None, security=None, rev=None, context="agent-r1"):
    rev = rev or sh(root, "rev-parse", "HEAD")
    body = ["REVIEW:", f"revision: {rev}", f"verdict: {verdict}", "acs:"]
    body += [f"  - {a}: api/src/greet/index.test.ts:3" for a in acs]
    body += ["blocking:"] + ([f"  - {b}" for b in blocking] if blocking else ["  - none"])
    body += ["notes:", "  - none", "security:"] + ([f"  - {s}" for s in security] if security else ["  - none"])
    fp = os.path.join(root, ".forge", "review.txt")
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    open(fp, "w").write("I reviewed it.\n\n" + "\n".join(body) + "\n")
    return run("record-review", root, "--file", fp, "--context", context)


def implement(root, text="export const greet = (n: string) => (n ? `hello ${n}` : null);\n",
              path="api/src/greet/index.ts", msg="feat(greet): say hello"):
    write(root, path, text)
    return commit(root, msg)


def gate(root):
    spec = os.path.join(root, SPEC)
    _s, rel, fm, _t = NG.find_feature(root, SLUG)
    a = FS.native_assessment(spec, fm, root, rel)
    return FS.native_done_gate("mvp", a, NG.runs_of(root, SLUG), rel, root, FS.evidence_policy())


def cleanup(*ds):
    for d in ds:
        shutil.rmtree(d, ignore_errors=True)


print("native-gate history contract")
# D-SHALLOW-1: the gate judges history, so truncated history is refused explicitly, never judged as complete
def clone(src, *opts):
    c = tempfile.mkdtemp(prefix="ng-clone-")
    os.rmdir(c)
    subprocess.run(["git", "clone", "-q", "--no-local", *opts, "file://" + src, c], check=True, capture_output=True)
    for k, v in (("user.email", "t@t"), ("user.name", "T"), ("commit.gpgsign", "false")):
        sh(c, "config", k, v)
    return c


d = project()
c = clone(d, "--depth", "1")
code, data, err = run("prepare", c)
refs = data.get("refusals", [])
check("DS1: prepare on a depth-1 clone (the run repo's old shape) refuses", code, 3)
check("DS1: ... naming the truncated history and the remedy",
      any("history incomplete" in r and "--unshallow" in r for r in refs), True)
check("DS1: ... and never the misleading 'work predates' verdict a shallow root produces",
      any("predates" in r for r in refs), False)
check("DS1: nothing was recorded as base", "base:" in open(os.path.join(c, SPEC)).read(), False)
code, data, err = run("prepare", d)
check("DS2: the same revision with complete history: a valid baseline then a spec-only commit prepares", code, 0)
cleanup(c, d)

d = project()
write(d, f"specs/{SLUG}/notes.md", "context\n")
commit(d, "docs(greet): notes")
write(d, SPEC, open(os.path.join(d, SPEC)).read() + "\nClarified.\n")
commit(d, "docs(greet): clarify")
write(d, f"specs/{SLUG}/notes.md", "more context\n")
commit(d, "docs(greet): more notes")
c = clone(d, "--depth", "3")
code, data, err = run("prepare", c)
check("DS3: the spec four commits back, a depth-3 clone: refused as truncated (not as predating work)",
      (code, any("history incomplete" in r for r in data.get("refusals", [])),
       any("predates" in r for r in data.get("refusals", []))), (3, True, False))
c2 = clone(d, "--depth", "10")
code, data, err = run("prepare", c2)
check("DS3: a clone deeper than the history is complete (no boundary in the ancestry): prepares", code, 0)
code, data, err = run("prepare", d)
check("DS3: complete history, the spec several commits before the revision with bookkeeping between: prepares",
      code, 0)
cleanup(c, c2, d)

d = project()
implement(d)
code, data, err = run("prepare", clone(d, "--depth", "50"))
check("DS4: genuine work after the spec, before prepare, is still refused with complete history",
      (code, any("predates the prepared base" in r for r in data.get("refusals", []))), (3, True))
cleanup(d)

d = prepared()
implement(d)
review(d)
c = clone(d, "--depth", "2")
code, data, err = run("verify", c)
check("DS5: verify on truncated history is not accepted", code != 0, True)
check("DS5: ... it stops before any check runs (a secret scan over a cut history would prove nothing)",
      (data.get("checks"), any("history incomplete" in x for x in data.get("stopped", []))), ({}, True))
check("DS5: ... and the gate names the gap", any("history incomplete" in f for f in data.get("failing", [])), True)
c3 = clone(d, "--depth", "3")
code, data, err = run("verify", c3)
check("DS5: base present as the shallow boundary: not accepted, the gap named, no 'predates' verdict computed on it",
      (code != 0, any("history incomplete" in f for f in data.get("failing", [])),
       any("predates" in f for f in data.get("failing", []))), (True, True, False))
cleanup(c3)
code, data, err = run("verify", d)
check("DS5: the same revision with complete history verifies (accepted)", (code, data.get("outcome")), (0, "accepted"))
cleanup(c, d)

d = project()
sh(d, "config", "uploadpack.allowFilter", "true")
c = clone(d, "--filter=blob:none")
code, data, err = run("prepare", c)
check("DS6: a partial clone (objects on demand) is refused as incomplete history",
      (code, any("partial clone" in r for r in data.get("refusals", []))), (3, True))
cleanup(c, d)
check("DS7: history_gap is None outside a work tree (the submit-time spec copy is judged on its own)",
      FS.history_gap(tempfile.gettempdir()), None)


# WF-008C I13-P1: --delegate-history (set only by the runner, isolated backend, depth-1 checkout). The history half is the
# trusted verifier's: reported as delegated, never as passed, and never an acceptance on its own (exit pending-verifier).
d = prepared()
implement(d)
review(d)
c = clone(d, "--depth", "1")
code, data, err = run("verify", c)
check("DX1: host mode on a depth-1 clone still stops on truncated history (unchanged)",
      (code != 0, any("history incomplete" in x for x in data.get("stopped", []))), (True, True))
code, data, err = run("verify", c, "--delegate-history")
check("DX1: delegated mode does not stop on the shallow boundary; the history checks are delegated, the rest run",
      ({k: v["result"] for k, v in data.get("checks", {}).items() if k in FS.HISTORY_CHECKS}, data.get("stopped"),
       any("history incomplete" in f for f in data.get("failing", []))),
      ({k: "delegated" for k in FS.HISTORY_CHECKS}, [], False))
check("DX1: ... and the delegated items are named", data.get("delegated"), ["history-assessment"] + sorted(FS.HISTORY_CHECKS))
check("DX3: a gap that is not history-dependent still fails in delegated mode (the clone has no review: incomplete, never pending)",
      (code, data.get("outcome"), any("no independent review" in f for f in data.get("failing", []))),
      (NG.EXIT["incomplete"], "incomplete", True))
code, data, err = run("verify", d, "--delegate-history")
check("DX2: delegated mode never accepts on its own: a clean revision is pending-verifier (exit 6), not accepted",
      (code, data.get("outcome")), (NG.EXIT["pending-verifier"], "pending-verifier"))
code, data, err = run("verify", d)
check("DX2: the same revision in host mode is accepted (host semantics unchanged)", (code, data.get("outcome")), (0, "accepted"))
cleanup(c, d)
d = project()
c = clone(d, "--depth", "1")
code, data, err = run("prepare", c, "--delegate-history")
check("DX4: delegated prepare on a depth-1 clone is pending-verifier (the predating check is the verifier's)",
      (code, data.get("delegated"), "base:" in open(os.path.join(c, SPEC)).read()),
      (NG.EXIT["pending-verifier"], ["history-assessment"], True))
code, data, err = run("prepare", clone(d, "--depth", "1"))
check("DX4: host prepare on the same depth-1 clone still refuses (unchanged)", code, 3)
cleanup(c, d)


# ── DX5–DX8: WF-008C CI-3 (run 49172013494, H1): the SHIPPED gate on the REAL verification commands ───────────────────────────
# The published worker image's delegated prepare exited 4 (not-ready), never 6, for H1's docs-only production feature: (a) the
# delegated history checks were still required to be READY in the worker image (secret-scan: betterleaks is the verifier's
# tool, not the worker's), and (b) footprint_paths turned `docs/**` into the bare path `docs`, which DOC_PATH (`^docs/`) does
# not classify as documentation, so every stack check was blocked as "changed code no known stack owns (docs, docs)". DX1-DX4
# above use stand-in commands with no tools, so neither showed. Here: the staged gate-runtime closure (the bytes the image
# carries), the real config/verification-commands.yml, `python -I`, HOME that does not exist, a PATH holding git only, and the
# depth-1 workspace the runner gives a container attempt - the CI shape, without Docker.
sys.path.insert(0, os.path.join(HERE, ".."))
from forgesched import gateruntime as GR  # noqa: E402

PLUGIN_DIR = os.path.normpath(os.path.join(HERE, "..", ".."))
CI3_SLUG = "0001-demo"
CI3_SPEC = ("---\nid: 1\nrisk: low\nrigor: production\nprofile: native\nfootprint:\n  - docs/**\n---\n\n# Demo\n\n"
            "## Goal\n\nDocument it.\n\n- AC-1: done\n")


def ci3_repo(spec=CI3_SPEC, files=(("docs/.keep", ""),)):
    d = tempfile.mkdtemp(prefix="ng-ci3-")
    subprocess.run(["git", "init", "-q", "-b", "main", d], check=True, capture_output=True)
    for k, v in (("user.email", "t@t"), ("user.name", "T"), ("commit.gpgsign", "false")):
        sh(d, "config", k, v)
    for rel, text in files:
        write(d, rel, text)
    commit(d, "chore: baseline")
    write(d, f"specs/{CI3_SLUG}/spec.md", spec)
    commit(d, "docs(spec): 0001-demo")
    return d


def staged_gate(proc, ws, *extra):
    """The staged closure's native-gate.py, as the container runs it (gateruntime.gate_argv with this interpreter)."""
    argv = [sys.executable] + GR.gate_argv(proc, CI3_SLUG, PLUGIN_DIR)[1:]
    argv[2] = os.path.join(STAGE, "gate", "scripts", "native-gate.py")
    env = {"PATH": GITBIN, "HOME": os.path.join(STAGE, "no-such-home"), "LANG": "C.UTF-8",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    r = subprocess.run(argv + list(extra), cwd=ws, capture_output=True, text=True, env=env, timeout=300)
    try:
        data = json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}
    except json.JSONDecodeError:
        data = {}
    return r.returncode, data, r.stderr


STAGE = tempfile.mkdtemp(prefix="ng-ci3-stage-")
GITBIN = os.path.join(STAGE, "bin")
os.makedirs(GITBIN)
os.symlink(shutil.which("git"), os.path.join(GITBIN, "git"))
GR.stage(PLUGIN_DIR, STAGE)
check("DX5: setup - the history checks' tools are absent (the worker image's PATH has none of them)",
      [t for t in ("betterleaks",) if shutil.which(t, path=GITBIN)], [])
src = ci3_repo()
ws = clone(src, "--depth", "1")
code, data, err = staged_gate("prepare", ws, "--delegate-history")
rd = {c["check"]: c for c in data.get("readiness", [])}
check("DX5: the shipped delegated prepare on CI-3 H1's depth-1 docs-only workspace is pending-verifier (exit 6), nothing blocked",
      (code, data.get("outcome"), data.get("blocked")), (NG.EXIT["pending-verifier"], "ready", []))
check("DX5: ... the history checks are the verifier's (ready here as delegated, not because a tool was found)",
      {c: rd.get(c, {}).get("reason", "").startswith("delegated:") for c in FS.HISTORY_CHECKS},
      {c: True for c in FS.HISTORY_CHECKS})
check("DX5: ... and every stack check is not applicable (docs/** is documentation, not code no stack owns)",
      sorted({c["reason"] for c in data.get("readiness", []) if c["check"] not in FS.HISTORY_CHECKS}),
      ["no changed code in a service directory"])
# the delivered revision: the prepared base recorded, the run's docs change, then depth 1 again as verify's workspace
base = sh(src, "rev-parse", "HEAD")
spec_path = os.path.join(src, "specs", CI3_SLUG, "spec.md")
open(spec_path, "w").write(CI3_SPEC.replace("id: 1\n", f"id: 1\nbase: {base}\n", 1))
commit(src, "chore(spec): prepare 0001-demo")
write(src, "docs/h1.md", "# H1\n\nWritten by the run.\n")
rev = commit(src, "docs: h1")
vws = clone(src, "--depth", "1")
rf = os.path.join(STAGE, "review.txt")
open(rf, "w").write(f"Looks fine.\n\nREVIEW:\nrevision: {rev}\nverdict: PASS\nacs:\n- AC-1: met\nblocking: none\n")
rcode, _d, rerr = staged_gate("record-review", vws, "--file", rf, "--context", "ci3-review")
check("DX6: setup - the review is recorded in the verify workspace", rcode, 0)
code, data, err = staged_gate("verify", vws, "--delegate-history")
check("DX6: the shipped delegated verify on the delivered depth-1 revision is pending-verifier (exit 6), nothing failing",
      (code, data.get("outcome"), data.get("failing")), (NG.EXIT["pending-verifier"], "pending-verifier", []))
check("DX6: ... its history checks are delegated, its stack checks not applicable",
      {c: v["result"] for c, v in (data.get("checks") or {}).items()},
      dict({c: "delegated" for c in FS.HISTORY_CHECKS},
           **{c: "not-applicable" for c in (data.get("checks") or {}) if c not in FS.HISTORY_CHECKS}))
cleanup(ws, vws)
# negative controls: nothing else became ready
code, data, err = staged_gate("prepare", clone(src))
check("DX7: host prepare (no delegation) still requires the secret scanner's tool here: not-ready on secret-scan only",
      (code, data.get("blocked")), (NG.EXIT["not-ready"], ["secret-scan @ repo: tool(s) not on PATH: betterleaks"]))
cleanup(src)
src = ci3_repo(spec=CI3_SPEC.replace("docs/**", "src/**"), files=(("src/a.py", "x = 1\n"),))
ws = clone(src, "--depth", "1")
code, data, err = staged_gate("prepare", ws, "--delegate-history")
check("DX7: delegated prepare with code no stack owns (src/**) is still not-ready, every stack check blocked",
      (code, sorted({b.split(" @ ")[0] for b in data.get("blocked", [])}),
       all("changed code no known stack owns (src/" in b for b in data.get("blocked", []))),
      (NG.EXIT["not-ready"], sorted(c["check"] for c in data.get("readiness", []) if c["check"] not in FS.HISTORY_CHECKS), True))
cleanup(src, ws)
# footprint_paths: a directory keeps its trailing '/', a file keeps its name, nothing else is reclassified
d = tempfile.mkdtemp(prefix="ng-fp-")
for rel in ("docs/x.txt", "docs/sub/y.txt", "specs/s.md", "src/a.py", "LICENSE.d/t.py", "notes.md.d/z.py"):
    write(d, rel, "")
write(d, "docs.py", "")
check("DX8: footprint_paths keeps directories as trees (docs/, docs/sub/), files as files",
      sorted(set(NG.footprint_paths(d, ["docs/**"]))), ["docs/", "docs/sub/", "docs/sub/y.txt", "docs/x.txt"])
check("DX8: docs/** and specs/** are documentation (no orphan); a plain-named file that is not under docs/ stays code",
      [sorted(set(NG.touched_dirs(NG.footprint_paths(d, g), {})[1])) for g in (["docs/**"], ["specs/**"], ["docs.py"])],
      [[], [], ["docs.py"]])
check("DX8: a directory never earns a documentation suffix match (LICENSE.d/, notes.md.d/ are still code no stack owns)",
      sorted(set(NG.touched_dirs(NG.footprint_paths(d, ["LICENSE.d/**", "notes.md.d/**"]), {})[1])),
      ["LICENSE.d/", "LICENSE.d/t.py", "notes.md.d/", "notes.md.d/z.py"])
cleanup(d, STAGE)

print(f"\nnative-gate-history: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
