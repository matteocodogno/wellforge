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


print(f"\nnative-gate-history: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
