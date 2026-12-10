#!/usr/bin/env python3
"""Regression matrix for native-gate.py + forge-state's native gate (WF-024 US-6, T1-E).

The properties the native profile must keep, each proven on a throwaway git repository:
  - a declared critical footprint cannot enter native without escalation;
  - critical impact discovered in the diff (paths, changed lines, deletions, renames) cannot close;
  - risk cannot be downgraded, and the authorization cannot be widened after prepare;
  - missing mandatory evidence prevents acceptance; an agent-written PASS satisfies nothing;
  - invalidated evidence cannot satisfy the gate; valid evidence is reused, not re-run;
  - a check that cannot run is BLOCKED (incomplete), never pass or not-applicable.

The verification commands are replaced in-process by trivial ones (`true` / `false`), so the
suite tests the gate, not a toolchain. Run: uv run --with pyyaml python <this file>
"""
import contextlib
import importlib.util
import io
import json
import os
import re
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


REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
print("native-gate matrix")

# ── PREPARE: refusals before any implementation ──────────────────────────────────────────────
d = project(footprint=("api/src/auth/**",))
code, data, _ = run("prepare", d)
check("prepare: a declared critical footprint is refused (escalation)", code, NG.EXIT["refused"])
check("prepare: the refusal names escalation", any("escalate" in r for r in data.get("refusals", [])), True)
check("prepare: a refused feature gets no base", "base:" in open(os.path.join(d, SPEC)).read(), False)
cleanup(d)

d = project(footprint=("api/src/greet/**",), risk="critical")
check("prepare: a declared critical risk is refused", run("prepare", d)[0], NG.EXIT["refused"])
cleanup(d)

d = project(footprint=("db/migrations/**",), risk="low")
check("prepare: declaring low cannot downgrade a critical footprint", run("prepare", d)[0], NG.EXIT["refused"])
cleanup(d)

d = project(footprint=None)
check("prepare: no footprint is refused (unknown impact)", run("prepare", d)[0], NG.EXIT["refused"])
cleanup(d)

d = project(footprint=("unknown — depends on the API",))
check("prepare: an unknown footprint is refused", run("prepare", d)[0], NG.EXIT["refused"])
cleanup(d)

d = project(rigor="spike")
check("prepare: a tier the native profile does not run is refused", run("prepare", d)[0], NG.EXIT["refused"])
cleanup(d)

d = project()
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace("profile: native\n", ""))
commit(d, "docs(greet): full profile")
check("prepare: a full-profile feature is refused", run("prepare", d)[0], NG.EXIT["refused"])
cleanup(d)

d = project(footprint=("api/src/routes/**",))
code, data, _ = run("prepare", d)
check("prepare: an ordinary route footprint is accepted at standard (risk-v2)",
      (code, data.get("risk", {}).get("footprint"), data.get("risk", {}).get("security_surface")),
      (0, "standard", True))
cleanup(d)

d = project()
code, data, _ = run("prepare", d)
base = sh(d, "rev-parse", "HEAD")
check("prepare: ready — records base = HEAD", (code, data.get("base")), (0, base))
check("prepare: mandatory checks come from the compiled native plan",
      sorted(data.get("mandatory") or []) == sorted(FS.native_obligations("mvp", d)["mandatory"]), True)
check("prepare: mutation is advisory, not mandatory, at native mvp", "mutation" in (data.get("mandatory") or []), False)
run("prepare", d)
check("prepare: a second prepare never moves the base", open(os.path.join(d, SPEC)).read().count("base:"), 1)
cleanup(d)

CMDS = cmds(missing_tool=True)
d = project()
code, data, err = run("prepare", d)
check("readiness: a missing tool is NOT READY before implementation", code, NG.EXIT["not-ready"])
check("readiness: the missing tool is named once", err.count("no-such-tool-xyz") >= 1 and "NOT READY" in err, True)
cleanup(d)
CMDS = cmds()

# ── the happy path, then each way it must fail ───────────────────────────────────────────────
d = prepared()
implement(d)
code, data, _ = review(d)
check("record-review: a PASS is recorded", (code, data.get("verdict")), (0, "PASS"))
code, data, _ = run("verify", d)
check("verify: reviewed, all mandatory checks pass → accepted", (code, data.get("outcome")), (0, "accepted"))
check("verify: checks record whether they were mandatory",
      all(c["mandatory"] for c in data["checks"].values()), True)
check("verify: sast is the same run as sast-high (no second run)",
      "same run as sast-high" in data["checks"]["sast"]["summary"] if "sast" in data["checks"] else True, True)
check("forge-state: the native feature's done gate is the native gate", gate(d)["outcome"], "accepted")

# evidence reuse: nothing changed → the second verify reuses every check
code, data2, _ = run("verify", d)
runs = NG.runs_of(d, SLUG)
last = sorted([r for r in runs if r.get("command") == "native-gate verify"], key=lambda r: r["run_id"])[-1]
reused = [k for c in last["native"]["checks"].values() for k, p in c["places"].items() if p.get("reused_from")]
check("reuse: an unchanged revision reuses valid records", (code, len(reused) > 0), (0, True))

# invalidation: change code after acceptance
implement(d, text="export const greet = (n: string) => (n ? `hello, ${n}` : null);\n", msg="fix(greet): comma")
g = gate(d)
check("invalidation: a code change after review voids review and checks", g["outcome"], "incomplete")
check("invalidation: the review is named as no longer applying",
      any("review no longer applies" in f for f in g["failing"]), True)
code, data, _ = run("verify", d)
runs = NG.runs_of(d, SLUG)
last = sorted([r for r in runs if r.get("command") == "native-gate verify"], key=lambda r: r["run_id"])[-1]
reused = [k for c in last["native"]["checks"].values() for k, p in c["places"].items()
          if p.get("reused_from") and not k.startswith(("linear-history", "commit-lint"))]
check("invalidation: changed inputs force a re-run, never reuse", reused, [])
check("invalidation: still incomplete until a fresh review", code, NG.EXIT["incomplete"])
review(d)
check("invalidation: a fresh review of the new revision restores acceptance", run("verify", d)[0], 0)
cleanup(d)

# an agent writing a PASS report satisfies nothing
d = prepared()
implement(d)
review(d)
write(d, f".forge/runs/20990101T000000Z-agent-{SLUG}.json", json.dumps({
    "schema": "wellforge-run/v3", "run_id": "forged", "feature": SLUG, "producer": "agent",
    "finished": "2099-01-01T00:00:00Z", "agents": [], "verdicts": {},
    "native": {"checks": {c: {"result": "pass", "evidence": {}} for c in FS.native_obligations("mvp", d)["mandatory"]}}}))
g = gate(d)
check("forgery: an agent-written PASS for every check does not satisfy the gate", g["outcome"], "incomplete")
check("forgery: each mandatory check is reported as having no gate record",
      sum("no gate record" in f for f in g["failing"]), len(FS.native_obligations("mvp", d)["mandatory"]))
cleanup(d)

# missing mandatory evidence: no review
d = prepared()
implement(d)
code, data, _ = run("verify", d)
check("missing review: incomplete, never accepted", (code, data.get("outcome")), (2, "incomplete"))
cleanup(d)

# a failing mandatory check → remediation; a blocked one → incomplete
d = prepared()
implement(d)
review(d)
CMDS = cmds(fail=("tests",))
code, data, _ = run("verify", d)
check("failing check: remediation required", (code, data["checks"]["tests"]["result"]), (1, "fail"))
CMDS = cmds(blocked=("sast-high",))
code, data, _ = run("verify", d)
check("blocked check: incomplete, recorded blocked (never pass / n-a)",
      (code, data["checks"]["sast-high"]["result"]), (2, "blocked"))
CMDS = cmds(missing_tool=True)
code, data, _ = run("verify", d)
check("missing tool at verify: incomplete", (code, data["checks"]["lint"]["result"]), (2, "blocked"))
CMDS = cmds()
_c, _d, _ = run("verify", d)
check("the same work verifies once the environment is ready", (_c, _d.get("failing")), (0, []))
cleanup(d)

# review defects
d = prepared()
implement(d)
code, data, _ = review(d, verdict="PASS", blocking=["empty name returns null, AC-2 wants a 400 — index.ts:1"])
check("review: a PASS with blocking findings is recorded as FAIL", data.get("verdict"), "FAIL")
check("review FAIL: remediation required", run("verify", d)[0], NG.EXIT["remediation-required"])
review(d, acs=("AC-1",))
check("review: an unmapped AC is remediation", any("AC-2" in f for f in run("verify", d)[1].get("failing", [])), True)
check("review: one from the implementer's own context is refused", review(d, context="main-loop")[0] != 0, True)
old = sh(d, "rev-parse", "HEAD~1")
review(d, rev=old)
check("review: of an older revision does not apply", run("verify", d)[0], NG.EXIT["incomplete"])
cleanup(d)

# HTTP surface: the review must cover OWASP risks
d = prepared(footprint=("api/src/routes/**",))
implement(d, path="api/src/routes/greet.ts", text="export const greet = (n: string) => `hello ${n}`;\n")
review(d)
g = run("verify", d)
check("surface: a review with no security entries is incomplete",
      any("OWASP" in f for f in g[1].get("failing", [])), True)
review(d, security=["A03 injection: name is only interpolated into a string, greet.ts:1"])
check("surface: with security coverage it is accepted at standard", run("verify", d)[1].get("risk", {}).get("effective"),
      "standard")
cleanup(d)

# ── discovered critical impact ───────────────────────────────────────────────────────────────
d = prepared()
implement(d, text="export const greet = (n: string, password: string) => `hello ${n}`;\n")
review(d)
code, data, _ = run("verify", d)
check("discovered critical (content): escalation, incomplete", (code, data["risk"]["effective"]), (2, "critical"))
check("discovered critical: affected work stops (no checks run)", data.get("checks"), {})
check("discovered critical: the work is preserved", "password" in open(os.path.join(d, "api/src/greet/index.ts")).read(), True)
check("discovered critical: the message claims no approval", any("escalation required" in f for f in data["failing"]), True)
cleanup(d)

d = prepared(footprint=("api/src/**",))
sh(d, "rm", "-q", "api/src/legacy/old.ts")
commit(d, "refactor(api): drop legacy")
code, data, _ = run("verify", d)
check("discovered critical (deleted lines): removing an auth check is critical", data["risk"]["effective"], "critical")
cleanup(d)

d = prepared(footprint=("api/src/**",))
os.makedirs(os.path.join(d, "api/src/auth"))
sh(d, "mv", "api/src/greet/index.ts", "api/src/auth/greet.ts")
commit(d, "refactor(api): move greet")
code, data, _ = run("verify", d)
check("discovered critical (rename into a critical path)", data["risk"]["effective"], "critical")
cleanup(d)

d = prepared()
write(d, "api/src/greet/logo.png", "\x89PNG\x00\x00binary")
commit(d, "feat(greet): logo")
review(d)
code, data, _ = run("verify", d)
check("unknown impact: a binary change is unassessed, never low", (code, data["risk"]["effective"] != "low"), (2, True))
cleanup(d)

# ── scope and authorization ──────────────────────────────────────────────────────────────────
d = prepared()
implement(d)
implement(d, path="api/src/other/x.ts", text="export const x = 1;\n", msg="feat(api): stray")
review(d)
code, data, _ = run("verify", d)
check("scope: a change outside the footprint is remediation",
      any("outside the authorized footprint" in f for f in data["failing"]), True)
cleanup(d)

d = prepared()
implement(d)
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace('  - "api/src/greet/**"', '  - "api/src/greet/**"\n  - "api/**"'))
commit(d, "docs(greet): widen")
review(d)
code, data, _ = run("verify", d)
check("authorization: widening the footprint after prepare stops the work", (code, data["stopped"] != []), (2, True))
cleanup(d)

d = prepared(risk="standard")
implement(d)
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace("risk: standard", "risk: low"))
commit(d, "docs(greet): lower risk")
review(d)
check("authorization: lowering the declared risk after prepare is detected",
      any("risk" in f for f in run("verify", d)[1]["failing"]), True)
cleanup(d)

d = prepared(footprint=("api/src/greet/**", "api/src/routes/**"))
implement(d)
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace('  - "api/src/routes/**"\n', ""))
commit(d, "docs(greet): narrow")
review(d)
check("authorization: narrowing the footprint is allowed", run("verify", d)[1].get("stopped"), [])
cleanup(d)

d = prepared()
implement(d)
write(d, "api/src/greet/index.ts", "// wip\n", "a")
review(d)
code, data, _ = run("verify", d)
check("uncommitted work: verify binds to a commit and stops", any("uncommitted" in s for s in data["stopped"]), True)
cleanup(d)

d = prepared()
implement(d, msg="greet stuff")
review(d)
code, data, _ = run("verify", d)
check("commit-lint: a non-conventional subject is remediation", (code, data["checks"]["commit-lint"]["result"]), (1, "fail"))
cleanup(d)

# a closed feature is judged at its close commit, not against later work
def build_gate(root):
    st = json.loads(subprocess.run([sys.executable, os.path.join(HERE, "..", "forge-state.py"), "--json", "--root", root],
                                   capture_output=True, text=True, cwd=root).stdout or "{}")
    return next((f for f in st.get("features", []) if f.get("slug") == SLUG), {}).get("done_gate") or {}


d = prepared()
implement(d)
review(d)
run("verify", d)
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace("status: approved", "status: done\ndone: 2026-12-10"))
commit(d, "chore(greet): close")
check("closed: accepted at its close commit", build_gate(d).get("outcome"), "accepted")
implement(d, path="api/src/other/later.ts", text="export const later = 1;\n", msg="feat(api): later work")
implement(d, text="export const greet = (n: string) => (n ? `hey ${n}` : null);\n", msg="feat(greet): later change")
check("closed: later work outside and inside the footprint does not reopen it", build_gate(d).get("outcome"), "accepted")
cleanup(d)

d = prepared()
implement(d)
implement(d, path="api/src/other/x.ts", text="export const x = 1;\n", msg="feat(api): stray before close")
review(d)
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace("status: approved", "status: done\ndone: 2026-12-10"))
commit(d, "chore(greet): close")
check("closed: a scope violation before the close still shows at the close commit",
      any("outside the authorized footprint" in f for f in build_gate(d).get("failing", [])), True)
cleanup(d)

# unreadable risk policy: unknown critical impact never enters the reduced policy as "standard"
d = project()
write(d, ".forge/risk-policy.yml", "critical_content: [unclosed\n")
code, data, err = run("prepare", d)
check("policy unreadable: prepare does not admit the work", code in (2, 3, 4), True)
cleanup(d)
d = prepared()
implement(d)
review(d)
write(d, ".forge/risk-policy.yml", "critical_content: [unclosed\n")
g = gate(d)
check("policy unreadable: the gate is incomplete, not accepted", g["outcome"], "incomplete")
check("policy unreadable: named as such", any("risk policy is unreadable" in f for f in g["failing"]), True)
check("policy unreadable: the diff is not reported as assessed",
      FS.native_assessment(os.path.join(d, SPEC), NG.find_feature(d, SLUG)[2], d,
                           NG.find_feature(d, SLUG)[1])["diff"]["assessed"], False)
cleanup(d)

# ── security review findings (WF-024 finalization) ───────────────────────────────────────────
# The PRODUCTION matcher, never st=None: with no matcher every path reads critical, which made the
# first M3/N2 checks vacuous (round-2 review).
REAL_ST = FS._security_triggers()
REAL_CFG = REAL_ST.load_config() if REAL_ST else None
check("real matcher: security-triggers.py and its config load", (REAL_ST is not None, REAL_CFG is not None), (True, True))


def real_risk(pth):
    return FS.classify_path_risk(pth, FS._risk_policy(REPO), REAL_CFG, REAL_ST)[0]


# round 3: dot-directories are matched (security-triggers `_norm` stripped leading dots as characters)
for pth in (".github/workflows/ci.yml", ".github/workflows/quality-node.yml", "./.github/workflows/ci.yml",
            ".forge/manifest.json", ".forge/adoption.json", ".forge/risk-policy.yml",
            ".forge/verification-policy.yml", ".codex/wellforge/scripts/native-gate.py",
            ".codex/wellforge/scripts/forge-state.py", ".codex/wellforge/config/risk-policy.yml",
            "api/src/routes/auth.ts"):                   # surface + trigger: critical wins
    check(f"round 3: {pth} is critical (real matcher)", real_risk(pth), "critical")
for pth, want in (("api/src/greet/index.ts", "none"), ("api/src/routes/health.ts", "surface"),
                  ("github/workflows/ci.yml", "none"), ("forge/manifest.json", "none"),
                  ("codex/wellforge/x.py", "none"), (".github/ISSUE_TEMPLATE/bug.md", "none"),
                  (".forge/runs/r.json", "none"), ("docs/codex.md", "none")):
    check(f"round 3 negative: {pth} is {want} (real matcher)", real_risk(pth), want)
for fp in ((".github/workflows/**",), (".forge/manifest.json",), (".codex/wellforge/**",)):
    d = project(footprint=fp)
    code, data, err = run("prepare", d)
    check(f"round 3: prepare refuses the critical footprint {fp[0]}", (code, data.get("outcome")), (3, "refused"))
    cleanup(d)
d = project(footprint=("api/**", ".github/**", ".codex/**"))
code, data, err = run("prepare", d)       # not ready (no stack owns .github/.codex), base recorded
check("round 3: a broad footprint is not refused up front (no protected file exists yet)", code in (0, 4), True)
commit(d, "chore(greet): prepare")
implement(d, path=".github/workflows/ci.yml", text="on: push\njobs: {}\n", msg="ci: change the workflow")
implement(d, path=".codex/wellforge/config/x.yml", text="a: 1\n", msg="chore: change the gate copy")
review(d)
code, data, _ = run("verify", d)
check("round 3: a diff touching protected paths is never accepted", (code, data["risk"]["effective"]), (2, "critical"))
check("round 3: no gate check ran on it", data.get("checks"), {})
cleanup(d)

# H1: work committed after the spec but before prepare would be hidden behind a late base
d = project()
implement(d)
code, data, err = run("prepare", d)
check("H1: late prepare refuses (work predates the base)",
      (code, any("predates the prepared base" in r for r in data.get("refusals", []))), (3, True))
cleanup(d)
d = prepared()
implement(d)
review(d)
head = sh(d, "rev-parse", "HEAD")
old_base = FS._split_frontmatter(open(os.path.join(d, SPEC)).read())[0]
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace(
    next(ln for ln in old_base.splitlines() if ln.startswith("base:")), f"base: {head}"))
commit(d, "chore(greet): move base")
g = gate(d)
check("H1: a base moved past the work is not accepted", g["outcome"] != "accepted", True)
check("H1: it names the hidden work", any("predates the prepared base" in f or "authorization changed" in f
                                          for f in g["failing"]), True)
cleanup(d)
# N1 (re-review): the spec uncommitted, or committed together with the work, hides nothing
d = project()
sh(d, "rm", "--cached", "-q", SPEC)
commit(d, "chore: untrack spec")
implement(d, path="api/src/routes/auth.ts", text="export const password = 1;\n", msg="feat(api): early work")
code, data, err = run("prepare", d)
check("N1: work after the spec was untracked is still refused", code, 3)
cleanup(d)
d = project()
write(d, "api/src/routes/auth.ts", "export const password = 1;\n")
write(d, SPEC, open(os.path.join(d, SPEC)).read() + "\n")
commit(d, "feat(api): spec and work together")
sh(d, "rm", "--cached", "-q", SPEC)
code, data, err = run("prepare", d)
check("N1: prepare refuses when the spec is not committed (untracked again)", code, 3)
cleanup(d)
d = tempfile.mkdtemp(prefix="ng-")
subprocess.run(["git", "init", "-q", "-b", "main", d], check=True, capture_output=True)
for k, v in (("user.email", "t@t"), ("user.name", "T"), ("commit.gpgsign", "false")):
    sh(d, "config", k, v)
write(d, "api/stack.marker", "")
write(d, ".gitignore", ".forge/\n")
commit(d, "chore: baseline")
write(d, "api/src/routes/auth.ts", "export const password = 1;\n")
write(d, SPEC, spec_text())
commit(d, "feat(api): spec and work in one commit")
code, data, err = run("prepare", d)
check("N1: work in the spec's own first commit is refused",
      (code, any("predates the prepared base" in r for r in data.get("refusals", []))), (3, True))
cleanup(d)
d = tempfile.mkdtemp(prefix="ng-")
subprocess.run(["git", "init", "-q", "-b", "main", d], check=True, capture_output=True)
for k, v in (("user.email", "t@t"), ("user.name", "T"), ("commit.gpgsign", "false")):
    sh(d, "config", k, v)
write(d, "api/stack.marker", "")
write(d, ".gitignore", ".forge/\n")
commit(d, "chore: baseline")
implement(d, path="api/src/routes/auth.ts", text="export const password = 1;\n", msg="feat(api): early work")
write(d, SPEC, spec_text())
code, data, err = run("prepare", d)
check("N1: a never-committed spec refuses (the reviewer's reproduction)",
      (code, any("not committed before base" in r for r in data.get("refusals", []))), (3, True))
cleanup(d)
pol_now = FS._risk_policy(REPO)
for pth in (".codex/wellforge/scripts/native-gate.py", ".codex/wellforge/config/verification-commands.yml",
            "wellforge-plugin/scripts/security-triggers.py", "wellforge-plugin/hooks/scripts/stop-verify.sh"):
    check(f"N2: {pth} is critical", real_risk(pth), "critical")

# M2: a non-ASCII path is assessed by content, not skipped as quoted
d = prepared(footprint=("api/**",))
implement(d, path="api/src/greet/résumé.ts", text="export const password = 1;\n")
spec = os.path.join(d, SPEC)
a = FS.native_assessment(spec, NG.find_feature(d, SLUG)[2], d, NG.find_feature(d, SLUG)[1])
check("M2: non-ASCII path content is scanned (critical)", a["diff"]["level"], "critical")
cleanup(d)
# M3: the gate's own definition is critical
pol = FS._risk_policy(REPO)
for pth in ("wellforge-plugin/scripts/native-gate.py", "wellforge-plugin/config/verification-commands.yml",
            "wellforge-plugin/config/workflows/native/mvp.json", "wellforge-plugin/config/gates/betterleaks.toml",
            ".github/workflows/ci.yml", ".forge/manifest.json", ".forge/verification-policy.yml"):
    check(f"M3: {pth} is critical", real_risk(pth), "critical")
# M4: lowering rigor is an authorization change; .forge/ outside runs/ is not bookkeeping
d = prepared(rigor="production")
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace("rigor: production", "rigor: mvp"))
commit(d, "docs(greet): lower rigor")
_s, rel, fm, _t = NG.find_feature(d, SLUG)
check("M4: lowering rigor is an authorization change",
      any(c.startswith("rigor:") for c in FS._authorization_changes(os.path.join(d, SPEC), fm, d)["changed"]), True)
cleanup(d)
check("M4: .forge/manifest.json is not bookkeeping", FS._bookkeeping_path(".forge/manifest.json", "specs/x"), False)
check("M4: executable content in the feature dir is not bookkeeping",
      FS._bookkeeping_path("specs/x/bench/run.py", "specs/x"), False)
check("M4: run traces and the feature's markdown are bookkeeping",
      (FS._bookkeeping_path(".forge/runs/r.json", "specs/x"), FS._bookkeeping_path("specs/x/spec.md", "specs/x")),
      (True, True))
# lows: removed "-- authorize" lines are content; review template / "none —" items
check("low: a changed line starting with -- is content",
      FS._hunk_lines("diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +0,0 @@\n--- authorize admin\n"), ["-- authorize admin"])
d = prepared()
implement(d)
code, _data, err = review(d, verdict="PASS | FAIL")
check("low: an unedited verdict template is refused", code != 0, True)
code, data, err = review(d, blocking=["none — but the input is not validated"])
check("low: 'none — but X' is a blocking item (PASS becomes FAIL)", data.get("verdict"), "FAIL")
cleanup(d)

# AC-6.2 (eval finding): prepare outputs the authorized goal and the EFFECTIVE risk under the policy
d = project(risk="low", footprint=("api/src/routes/**",))
code, data, err = run("prepare", d)
check("AC-6.2: prepare outputs the goal (the spec title when no ## Goal section)",
      data.get("goal"), {"text": "Greet", "from": "title"})
check("AC-6.2: the effective risk is policy-derived, not the declared one",
      ((data.get("risk") or {}).get("declared"), (data.get("risk") or {}).get("effective")), ("low", "standard"))
cleanup(d)
d = project()
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace("# Greet\n", "# Greet\n\n## Goal\n\nSay hello\nto a named caller.\n"))
commit(d, "docs(greet): goal")
code, data, err = run("prepare", d)
check("AC-6.2: a ## Goal section is the goal", data.get("goal"), {"text": "Say hello to a named caller.", "from": "## Goal"})
cleanup(d)
# goal validation (eval finding, remediation 4): the requirement is a stated goal, not a title
d = project()
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace("# Greet\n", "## Goal\n\nSay hello.\n"))
commit(d, "docs(greet): goal, no title")
code, data, err = run("prepare", d)
check("goal: a ## Goal section with no title is accepted (no title requirement)",
      (code, data.get("goal")), (NG.EXIT["accepted"], {"text": "Say hello.", "from": "## Goal"}))
cleanup(d)
d = project()
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace("# Greet\n", "# Greet\n\n## Goal\n\n"))
commit(d, "docs(greet): empty goal section")
code, data, err = run("prepare", d)
check("goal: an empty ## Goal section never borrows the next section's text",
      data.get("goal"), {"text": "Greet", "from": "title"})
cleanup(d)
d = project()
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace("# Greet\n", ""))
commit(d, "docs(greet): no goal stated")
code, data, err = run("prepare", d)
check("goal: a spec that states no goal is refused (prepare cannot resolve it)",
      (code, any("states no goal" in r for r in data.get("refusals", []))), (NG.EXIT["refused"], True))
check("goal: an unresolved goal gets no base", "base:" in open(os.path.join(d, SPEC)).read(), False)
cleanup(d)
# AC-4.5: the review trace records model and effort as given, "unknown" otherwise (never inferred)
d = prepared()
implement(d)
review(d)
tr = [r for r in NG.runs_of(d, SLUG) if (r.get("native") or {}).get("review") or r.get("verdicts", {}).get("review")][-1]
check("AC-4.5: an unreported model/effort is recorded as unknown",
      (tr["agents"][0]["model"], tr["agents"][0]["effort"]), ("unknown", "unknown"))
fp = os.path.join(d, ".forge", "review.txt")
code, _x, _e = run("record-review", d, "--file", fp, "--context", "agent-r2", "--model", "claude-sonnet-5-5",
                   "--effort", "medium")
tr = [r for r in NG.runs_of(d, SLUG) if r.get("verdicts", {}).get("review")][-1]
check("AC-4.5: a reported model/effort is recorded as reported",
      (tr["agents"][0]["model"], tr["agents"][0]["effort"]), ("claude-sonnet-5-5", "medium"))
cleanup(d)

# a project policy is a mandatory requirement too (not only CI); it can only add checks
d = project()
write(d, ".forge/verification-policy.yml", "required: [mutation]\n")
code, data, err = run("prepare", d)
check("project policy: a required check becomes mandatory", "mutation" in (data.get("mandatory") or []), True)
check("project policy: recorded as a repository requirement", "mutation" in (data.get("repo_required") or []), True)
write(d, ".forge/verification-policy.yml", "required: [no-such-check]\n")
code, data, err = run("prepare", d)
check("project policy: an invalid policy refuses, it is not ignored", (code, data.get("outcome")), (3, "refused"))
cleanup(d)

# the shipped SAST command runs exactly the rulesets CI's semgrep step runs (no local-only subset)
import yaml  # noqa: E402  (the suite already needs pyyaml via forge-state)
ci = open(os.path.join(REPO, ".github", "workflows", "quality-node.yml")).read()
step = ci[ci.index("semgrep==") : ci.index("\n\n", ci.index("semgrep=="))]
ci_sets = sorted(os.path.basename(c) for c in re.findall(r"--config\s+\"?([^\s\"\\]+)", step))
vc = yaml.safe_load(open(os.path.join(HERE, "..", "..", "config", "verification-commands.yml")))
sh_spec = vc["stacks"]["node-pnpm"]["checks"]["sast-high"]
local_sets = sorted(os.path.basename(c) for c in re.findall(r"--config\s+(\S+)", sh_spec["run"]))
check("sast ruleset: the local command runs CI's rulesets", local_sets, ci_sets)
check("sast ruleset: the registry pack makes it a network check (blocked, not passed, offline)",
      bool(sh_spec.get("network") and sh_spec.get("network_error")), True)
check("sast ruleset: recorded verbatim", "p/typescript" in sh_spec.get("ruleset", ""), True)

# the full profile is untouched
d = project()
write(d, SPEC, open(os.path.join(d, SPEC)).read().replace("profile: native\n", ""))
commit(d, "docs(greet): full")
st = json.loads(subprocess.run([sys.executable, os.path.join(HERE, "..", "forge-state.py"), "--json", "--root", d],
                               capture_output=True, text=True, cwd=d).stdout or "{}")
feat = next((f for f in st.get("features", []) if f.get("slug") == SLUG), {})
check("compat: a feature without profile resolves to full", (feat.get("profile"), feat.get("profile_from")),
      ("full", "default"))
check("compat: the full gate still applies to it", (feat.get("done_gate") or {}).get("profile"), None)
cleanup(d)

print(f"\nnative-gate: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
