#!/usr/bin/env python3
"""Regression matrix for forge-state.py — the deterministic half of feature state.

Every case here is state four commands used to re-derive with the model. The point of the
script is that these answers are now testable at all; the point of this file is that they
stay answered the same way.

Run: uv run --with pyyaml python wellforge-plugin/scripts/tests/forge-state.test.py
"""
import importlib.util
import json
import os
import shutil
import time
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "forge-state.py")
spec = importlib.util.spec_from_file_location("forge_state", SCRIPT)
fs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fs)

passed = failed = 0


def check(desc, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"  FAIL: {desc}\n        want {want!r}\n        got  {got!r}")


def repo():
    d = tempfile.mkdtemp()
    subprocess.run(["git", "init", "-q", "-b", "main", d], check=True, capture_output=True)
    for k, v in (("user.email", "t@t"), ("user.name", "T"), ("commit.gpgsign", "false")):
        subprocess.run(["git", "-C", d, "config", k, v], check=True)
    os.makedirs(os.path.join(d, "specs"))
    return d


def feature(root, slug, spec_fm=None, brief_fm=None, tasks=None, tasks_fm=None,
            plan_fm=None, eval_fm=None):
    p = os.path.join(root, "specs", slug)
    os.makedirs(p, exist_ok=True)
    def write(name, fm, body=""):
        if fm is None:
            return
        lines = "\n".join(f"{k}: {v}" for k, v in fm.items())
        open(os.path.join(p, name), "w").write(f"---\n{lines}\n---\n\n# {slug}\n{body}")
    write("spec.md", spec_fm)
    write("brief.md", brief_fm)
    write("plan.md", plan_fm)
    write("eval-report.md", eval_fm)
    if tasks is not None:
        body = "\n".join(f"- [{'x' if done else ' '}] T{i+1}: task" for i, done in enumerate(tasks))
        write("tasks.md", tasks_fm or {"spec": "001"}, "\n" + body + "\n")
    return p


def trace(root, slug, **kw):
    rd = os.path.join(root, ".forge", "runs")
    os.makedirs(rd, exist_ok=True)
    run = {"schema": kw.get("schema", "wellforge-run/v2"), "run_id": kw.get("run_id", f"r-{slug}"),
           "command": "implement", "feature": slug, "rigor": kw.get("rigor", "production"),
           "started": kw.get("at", "2026-09-01T10:00:00Z"),
           "finished": kw.get("at", "2026-09-01T10:30:00Z"),
           "agents": kw.get("agents", []), "drift_events": [],
           "verdicts": kw.get("verdicts", {})}
    json.dump(run, open(os.path.join(rd, run["run_id"] + ".json"), "w"))


def commit(root, msg="chore: fixture"):
    subprocess.run(["git", "-C", root, "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", root, "commit", "-qm", msg], check=True, capture_output=True)


def state(root, **kw):
    return fs.build(os.path.join(root, "specs"), os.path.join(root, ".forge", "runs"),
                    kw.get("feature"), root)


def one(env, slug):
    return next(f for f in env["features"] if f["slug"] == slug)


print("forge-state matrix")

# ── every status ────────────────────────────────────────────────────────────────
r = repo()
feature(r, "001-draft", {"id": "001", "slug": "draft", "status": "draft"})
feature(r, "002-approved", {"id": "002", "slug": "approved", "status": "approved", "approved": "2026-09-01"})
feature(r, "003-inprog", {"id": "003", "slug": "inprog", "status": "in-progress"}, tasks=[True, False])
feature(r, "004-done", {"id": "004", "slug": "done", "status": "done", "done": "2026-09-02"}, tasks=[True])
feature(r, "005-superseded", {"id": "005", "slug": "superseded", "status": "superseded",
                              "superseded_by": "004-done"})
feature(r, "006-archived", {"id": "006", "slug": "archived", "status": "archived",
                            "archive_reason": "approach rejected"})
commit(r)
env = state(r)
for slug, st in [("001-draft", "draft"), ("002-approved", "approved"), ("003-inprog", "in-progress"),
                 ("004-done", "done"), ("005-superseded", "superseded"), ("006-archived", "archived")]:
    check(f"status {st}", one(env, slug)["status"], st)
check("terminal flag: done", one(env, "004-done")["terminal"], True)
check("terminal flag: superseded", one(env, "005-superseded")["terminal"], True)
check("terminal flag: archived", one(env, "006-archived")["terminal"], True)
check("terminal flag: in-progress is not", one(env, "003-inprog")["terminal"], False)
check("superseded_by surfaced", one(env, "005-superseded")["superseded_by"], "004-done")
check("archive_reason surfaced", one(env, "006-archived")["archive_reason"], "approach rejected")
check("no false problems on valid fixtures", sum(len(f["problems"]) for f in env["features"]), 0)
check("task counts", {k: one(env, "003-inprog")["tasks"][k] for k in ("total", "checked")}, {"total": 2, "checked": 1})

# ── every tier, and the precedence ──────────────────────────────────────────────
r = repo()
feature(r, "001-prod", {"id": "001", "slug": "prod", "status": "in-progress", "rigor": "production"})
feature(r, "002-mvp", {"id": "002", "slug": "mvp", "status": "in-progress", "rigor": "mvp"})
feature(r, "003-spike", brief_fm={"id": "003", "slug": "spike", "status": "in-progress", "rigor": "spike"})
feature(r, "004-unset", {"id": "004", "slug": "unset", "status": "in-progress"})
commit(r)
env = state(r)
check("tier production", one(env, "001-prod")["rigor"], "production")
check("tier mvp", one(env, "002-mvp")["rigor"], "mvp")
check("tier spike", one(env, "003-spike")["rigor"], "spike")
check("unset tier defaults to production", one(env, "004-unset")["rigor"], "production")
check("unset tier says where it came from", one(env, "004-unset")["rigor_from"], "default")
check("a brief-only feature is a spike", one(env, "003-spike")["kind"], "spike")
check("spike gate is not machine-checkable", one(env, "003-spike")["done_gate"]["passes"], None)

# project default overrides the absent frontmatter value
os.makedirs(os.path.join(r, ".forge"), exist_ok=True)
json.dump({"rigor": "mvp"}, open(os.path.join(r, ".forge", "manifest.json"), "w"))
env = state(r)
check("project default applies when frontmatter is silent", one(env, "004-unset")["rigor"], "mvp")
check("...and says so", one(env, "004-unset")["rigor_from"], ".forge/manifest.json")
check("frontmatter still wins over the project default", one(env, "001-prod")["rigor"], "production")

# ── drift present / absent ──────────────────────────────────────────────────────
r = repo()
feature(r, "001-clean", {"id": "001", "slug": "clean", "status": "in-progress"}, tasks=[True])
commit(r, "chore: clean feature")
env = state(r)
check("no drift when tasks.md is newest", one(env, "001-clean")["drift"]["drifted"], False)

p = os.path.join(r, "specs", "001-clean", "spec.md")
open(p, "a").write("\nan amendment\n")
commit(r, "docs: amend the spec after tasks")
env = state(r)
d = one(env, "001-clean")["drift"]
check("drift when spec.md is newer than tasks.md", d["drifted"], True)
check("drift names the artifact", [s["artifact"] for s in d["sources"]], ["spec.md"])
check("drift blocks the done gate", "drift" in " ".join(one(env, "001-clean")["done_gate"]["failing"]), True)

# ── schema violations ───────────────────────────────────────────────────────────
r = repo()
feature(r, "001-typo", {"id": "001", "slug": "typo", "status": "doen"})            # the typo case
feature(r, "002-badtier", {"id": "002", "slug": "badtier", "status": "draft", "rigor": "prod"})
feature(r, "003-nopointer", {"id": "003", "slug": "nopointer", "status": "superseded"})
feature(r, "004-noreason", {"id": "004", "slug": "noreason", "status": "archived"})
feature(r, "005-nodate", {"id": "005", "slug": "nodate", "status": "done"})
commit(r)
env = state(r)
check("`status: doen` is rejected", any("doen" in p for p in one(env, "001-typo")["problems"]), True)
check("bad tier is rejected", any("prod" in p for p in one(env, "002-badtier")["problems"]), True)
check("superseded without a pointer is rejected",
      any("superseded_by" in p for p in one(env, "003-nopointer")["problems"]), True)
check("archived without a reason is rejected",
      any("archive_reason" in p for p in one(env, "004-noreason")["problems"]), True)
check("done without a date is rejected", any("`done`" in p for p in one(env, "005-nodate")["problems"]), True)
check("a schema violation does not crash the report", len(env["features"]), 5)

# ── date ids (YYYYMMDD-slug) coexist with legacy NNN-slug ──────────────────────
r = repo()
feature(r, "003-legacy", {"id": "003", "slug": "legacy", "status": "done", "done": "2026-09-02"})
feature(r, "20261112-login", {"id": 20261112, "slug": "login", "status": "superseded",
                              "superseded_by": "20261112-login-sso"})
feature(r, "20261112-login-sso", {"id": 20261112, "slug": "login-sso", "status": "draft"})
feature(r, "20261113-old", {"id": 20261113, "slug": "old", "status": "superseded",
                            "superseded_by": "003-legacy"})
feature(r, "20261114-bad", {"id": 20261114, "slug": "bad", "status": "superseded",
                            "superseded_by": "2026-11-12-login"})
commit(r)
env = state(r)
check("dated id: no problems", one(env, "20261112-login-sso")["problems"], [])
check("dated superseded_by accepted", one(env, "20261112-login")["problems"], [])
check("legacy superseded_by still accepted", one(env, "20261113-old")["problems"], [])
check("dashed date is not a feature ref",
      any("superseded_by" in p for p in one(env, "20261114-bad")["problems"]), True)
check("legacy ids sort before dated ids",
      [f["slug"] for f in env["features"]][0], "003-legacy")

# ── missing .forge/runs/ ────────────────────────────────────────────────────────
r = repo()
feature(r, "001-x", {"id": "001", "slug": "x", "status": "in-progress"}, tasks=[True])
commit(r)
env = state(r)
check("missing runs dir is reported, not crashed", env["runs_available"], False)
check("absent QE verdict is None, not FAIL", one(env, "001-x")["verdicts"]["qe"]["verdict"], None)
check("absent verdict blocks the gate", one(env, "001-x")["done_gate"]["passes"], False)
check("...and says the verdict is absent",
      any("absent" in f for f in one(env, "001-x")["done_gate"]["failing"]), True)

# ── both verdict kinds, and the gate per tier ───────────────────────────────────
r = repo()
feature(r, "001-prod", {"id": "001", "slug": "prod", "status": "in-progress", "rigor": "production"},
        tasks=[True, True], eval_fm={"spec": "001", "verdict": "PASS", "score": 88})
trace(r, "001-prod", verdicts={"qe": "PASS", "security": "PASS", "eval": "PASS"},
      agents=[{"agent": "evaluator", "outcome": "PASS", "score": 88}])
feature(r, "002-mvp", {"id": "002", "slug": "mvp", "status": "in-progress", "rigor": "mvp"}, tasks=[True])
trace(r, "002-mvp", run_id="r-mvp", verdicts={"qe": "PASS"})
feature(r, "003-qefail", {"id": "003", "slug": "qefail", "status": "in-progress"}, tasks=[True])
trace(r, "003-qefail", run_id="r-qefail", verdicts={"qe": "FAIL"})
commit(r)
env = state(r)
check("QE verdict joined from the trace", one(env, "001-prod")["verdicts"]["qe"]["verdict"], "PASS")
check("eval verdict joined from the trace", one(env, "001-prod")["verdicts"]["eval"]["verdict"], "PASS")
check("eval score joined", one(env, "001-prod")["verdicts"]["eval"]["score"], 88)
check("verdict carries its timestamp", one(env, "001-prod")["verdicts"]["qe"]["at"] is not None, True)
check("production gate passes with tasks + QE + eval", one(env, "001-prod")["done_gate"]["passes"], True)
check("mvp gate passes without an eval", one(env, "002-mvp")["done_gate"]["passes"], True)
check("mvp gate does not ask for an eval",
      any("eval" in f for f in one(env, "002-mvp")["done_gate"]["failing"]), False)
check("QE FAIL blocks the gate", one(env, "003-qefail")["done_gate"]["passes"], False)

check("security verdict joined from the trace",
      one(env, "001-prod")["verdicts"]["security"]["verdict"], "PASS")

# Security review at production: every batch is reviewed, so ABSENT means it never ran.
# An unreviewed auth change passes every test — that is the gap this condition closes.
feature(r, "005-nosec", {"id": "005", "slug": "nosec", "status": "in-progress", "rigor": "production"},
        tasks=[True], eval_fm={"spec": "005", "verdict": "PASS"})
trace(r, "005-nosec", run_id="r-nosec", verdicts={"qe": "PASS", "eval": "PASS"})
commit(r, "chore: add nosec fixture")
env = state(r)
check("production without a security verdict is blocked",
      any("security review is absent" in f for f in one(env, "005-nosec")["done_gate"]["failing"]), True)
check("...and mvp is not asked for one",
      any("security" in f for f in one(env, "002-mvp")["done_gate"]["failing"]), False)

feature(r, "006-secfail", {"id": "006", "slug": "secfail", "status": "in-progress", "rigor": "production"},
        tasks=[True], eval_fm={"spec": "006", "verdict": "PASS"})
trace(r, "006-secfail", run_id="r-secfail",
      verdicts={"qe": "PASS", "security": "FAIL", "eval": "PASS"})
commit(r, "chore: add secfail fixture")
env = state(r)
check("a FAIL security verdict blocks too",
      any("security review is FAIL" in f for f in one(env, "006-secfail")["done_gate"]["failing"]), True)

# WF-006 K7 (option A, no behaviour change): mvp does not read the security verdict, even a FAIL;
# production on the same inputs refuses (006-secfail above). Stricter mvp enforcement is WF-010.
feature(r, "007-mvpsecfail", {"id": "007", "slug": "mvpsecfail", "status": "in-progress", "rigor": "mvp"},
        tasks=[True])
trace(r, "007-mvpsecfail", run_id="r-mvpsecfail", verdicts={"qe": "PASS", "security": "FAIL"})
feature(r, "008-prodsecfail", {"id": "008", "slug": "prodsecfail", "status": "in-progress", "rigor": "production"},
        tasks=[True], eval_fm={"spec": "008", "verdict": "PASS"})
trace(r, "008-prodsecfail", run_id="r-prodsecfail", verdicts={"qe": "PASS", "security": "FAIL", "eval": "PASS"})
commit(r, "chore: add K7 fixtures")
env = state(r)
check("K7: mvp with a security FAIL, QE PASS and every task checked still passes the gate",
      one(env, "007-mvpsecfail")["done_gate"]["passes"], True)
check("K7: production on the same verdicts refuses on the security review",
      any("security review is FAIL" in f for f in one(env, "008-prodsecfail")["done_gate"]["failing"]), True)

# WF-006 K6: the done gate reads the OFFICIAL eval under one precondition - every task checked. An
# early eval-report.md PASS with an unchecked task does not close the feature, which is why
# /wellforge:eval itself now refuses until every task is checked (no diagnostic eval exists yet).
feature(r, "009-earlyeval", {"id": "009", "slug": "earlyeval", "status": "in-progress", "rigor": "production"},
        tasks=[True, False], eval_fm={"spec": "009", "verdict": "PASS", "score": 92})
trace(r, "009-earlyeval", run_id="r-earlyeval", verdicts={"qe": "PASS", "security": "PASS", "eval": "PASS"})
commit(r, "chore: add K6 fixture")
env = state(r)
_g = one(env, "009-earlyeval")["done_gate"]
check("K6: an early eval PASS with an unchecked task does not pass the production gate", _g["passes"], False)
check("K6: ...and the gate names the unchecked task, not the eval",
      any("1 of 2 tasks unchecked" in f for f in _g["failing"]) and not any("eval" in f for f in _g["failing"]), True)

# WF-006 K6, option A: the official eval needs every ENGINEERING task checked, excluding the single
# canonical closing task `/wellforge:tasks` always appends ("all gates green, spec status -> done"). It is
# identified by structure (phrase in the title, `all ACs`, touch confined to the feature's spec dir),
# never by position. forge-state exposes it; the done gate is unchanged (every task, closing included).
def tasks_md(root, slug, lines):
    p = os.path.join(root, "specs", slug, "tasks.md")
    open(p, "w").write("---\nspec: \"001\"\n---\n\n# tasks\n\n" + "\n".join(lines) + "\n")


def closing_line(slug, ticked=False, title="All gates green, spec status \u2192 done", refs="all ACs",
                 touch=None, tid="T9"):
    touch = f"`specs/{slug}/*`" if touch is None else touch
    out = [f"- [{'x' if ticked else ' '}] {tid}: {title} \u2014 refs: {refs} \u2014 deps: T1"]
    if touch:
        out.append(f"  - touch: {touch}")
    out.append("  - done when: the gate passes")
    return out


def eng_line(n, ticked, extra=""):
    return [f"- [{'x' if ticked else ' '}] T{n}: build {n}{extra} \u2014 refs: AC-1 \u2014 deps: none",
            f"  - touch: `src/m{n}.py`", "  - done when: tests pass"]


def tasks_of(root, slug):
    return one(state(root), slug)["tasks"]


_r_outer = r


r = repo()
slug = "010-lifecycle"
feature(r, slug, {"id": "010", "slug": "lifecycle", "status": "in-progress", "rigor": "production"},
        eval_fm={"spec": "010", "verdict": "PASS", "score": 92})
tasks_md(r, slug, eng_line(1, True) + eng_line(2, True) + closing_line(slug))
trace(r, slug, run_id="r-lifecycle", verdicts={"qe": "PASS", "security": "PASS", "eval": "PASS"})
os.makedirs(os.path.join(r, "src"), exist_ok=True)
open(os.path.join(r, "src", "m1.py"), "w").write("x = 1\n")
commit(r, "chore: lifecycle fixture, closing task still open")
_t = tasks_of(r, slug)
check("K6 lifecycle: the closing task is identified (id, checked flag)",
      (_t["closing"] or {}).get("id"), "T9")
check("K6 lifecycle: ...it is open", (_t["closing"] or {}).get("checked"), False)
check("K6 lifecycle: closing_status is single", _t["closing_status"], "single")
check("K6 lifecycle: engineering counts exclude the closing task",
      (_t["engineering_total"], _t["engineering_checked"], _t["engineering_unchecked"], _t["total"], _t["checked"]),
      (2, 2, 0, 3, 2))
check("K6 lifecycle: every engineering task done + closing open -> the official eval is allowed",
      _t["official_eval_ready"], True)
_g = one(state(r), slug)["done_gate"]
check("K6 lifecycle: ...but the done gate still refuses on the open closing task", _g["passes"], False)
check("K6 lifecycle: ...naming the task, not the eval", _g["failing"], ["1 of 3 tasks unchecked"])
tasks_md(r, slug, eng_line(1, True) + eng_line(2, True) + closing_line(slug, ticked=True))
commit(r, "docs: tick the closing task after the eval PASS")
_f = one(state(r), slug)
check("K6 lifecycle: ticking the closing task after the PASS leaves the eval fresh (specs/ is not code)",
      _f["done_gate"]["failing"], [])
check("K6 lifecycle: ...and the done gate passes", _f["done_gate"]["passes"], True)
check("K6 lifecycle: a ticked closing task is reported as ticked", _f["tasks"]["closing"]["checked"], True)
shutil.rmtree(r, ignore_errors=True)

r = repo()
slug = "011-engopen"
feature(r, slug, {"id": "011", "slug": "engopen", "status": "in-progress", "rigor": "production"})
tasks_md(r, slug, eng_line(1, True) + eng_line(2, False) + closing_line(slug))
commit(r)
_t = tasks_of(r, slug)
check("K6: an unfinished engineering task blocks the official eval", _t["official_eval_ready"], False)
check("K6: ...and is counted", (_t["engineering_unchecked"], _t["engineering_total"]), (1, 2))
tasks_md(r, slug, eng_line(1, True) + eng_line(2, True) + closing_line(slug, ticked=True))
check("K6: a ticked closing task with every engineering task done is also ready",
      tasks_of(r, slug)["official_eval_ready"], True)
tasks_md(r, slug, eng_line(1, False) + eng_line(2, True) + closing_line(slug, ticked=True))
check("K6: a ticked closing task does not hide an unfinished engineering task",
      (tasks_of(r, slug)["official_eval_ready"], tasks_of(r, slug)["engineering_unchecked"]), (False, 1))
tasks_md(r, slug, closing_line(slug))
_t = tasks_of(r, slug)
check("K6: a list holding only the closing task has built nothing: the official eval is not ready",
      (_t["engineering_total"], _t["official_eval_ready"]), (0, False))
shutil.rmtree(r, ignore_errors=True)

# malformed / duplicate / ambiguous closing identification exempts NOTHING
r = repo()
slug = "012-nomatch"
feature(r, slug, {"id": "012", "slug": "nomatch", "status": "in-progress", "rigor": "production"})
_eng = eng_line(1, True) + eng_line(2, True)
cases = {
    "no closing task at all": (_eng, "none"),
    "a closing task that has no `all ACs` refs": (_eng + closing_line(slug, refs="AC-1"), "malformed"),
    "a closing task with no touch line": (_eng + closing_line(slug, touch=""), "malformed"),
    "a closing task that touches code": (_eng + closing_line(slug, touch="`src/x.py`"), "malformed"),
    "a closing task that touches code as well as its spec dir":
        (_eng + closing_line(slug, touch=f"`specs/{slug}/*`, `src/x.py`"), "malformed"),
    "a closing task whose touch escapes with ..":
        (_eng + closing_line(slug, touch=f"`specs/{slug}/../other/x.md`"), "malformed"),
    "a closing task in ANOTHER feature's spec dir": (_eng + closing_line(slug, touch="`specs/999-other/*`"), "malformed"),
    "a closing task whose touch is unknown": (_eng + closing_line(slug, touch="unknown \u2014 why"), "malformed"),
    "two closing tasks": (_eng + closing_line(slug, tid="T8") + closing_line(slug, tid="T9"), "duplicate"),
    "two closing tasks, one of them malformed":
        (_eng + closing_line(slug, tid="T8", refs="AC-1") + closing_line(slug, tid="T9"), "duplicate"),
    "a mixed backticked + un-backticked touch with an outside path":
        (_eng + closing_line(slug, touch=f"`specs/{slug}/*`, src/evil.py"), "malformed"),
    "an un-backticked outside path after a backticked one, no comma-space":
        (_eng + closing_line(slug, touch=f"`specs/{slug}/*` src/evil.py"), "malformed"),
    "two touch lines, the FIRST one outside":
        (_eng + [closing_line(slug)[0], "  - touch: `src/evil.py`", closing_line(slug)[1], "  - done when: x"],
         "malformed"),
    "two touch lines, the LAST one outside":
        (_eng + [closing_line(slug)[0], closing_line(slug)[1], "  - touch: `src/evil.py`", "  - done when: x"],
         "malformed"),
    "a refs field that negates: 'AC-3, not all ACs'": (_eng + closing_line(slug, refs="AC-3, not all ACs"), "malformed"),
    "a refs field that adds ACs: 'AC-1, all ACs'": (_eng + closing_line(slug, refs="AC-1, all ACs"), "malformed"),
    "a refs field that trails text: 'all ACs except AC-2'":
        (_eng + closing_line(slug, refs="all ACs except AC-2"), "malformed"),
    "an absolute touch path": (_eng + closing_line(slug, touch=f"`/repo/specs/{slug}/x.md`"), "malformed"),
    "a touch path that normalises out of the spec dir":
        (_eng + closing_line(slug, touch=f"`specs/{slug}/a/../../x.md`"), "malformed"),
    "a task that only mentions the phrase in its body, not its title":
        (_eng + eng_line(3, False, ", then keep all gates green and move the spec to done")
         + ["  - done when: all gates green -> done"], "none"),
}
for what, (lines, want_status) in cases.items():
    tasks_md(r, slug, lines)
    _t = tasks_of(r, slug)
    check(f"K6: {what}: status {want_status}", _t["closing_status"], want_status)
    check(f"K6: {what}: exempts nothing (closing is null)", _t["closing"], None)
    check(f"K6: {what}: every task still counts as engineering", _t["engineering_total"], _t["total"])
    check(f"K6: {what}: the reason is stated", bool(_t["closing_reason"]), True)
# the lexical guards on their own (no repo root -> no realpath safety net behind them)
_c = lambda touch, refs="all ACs": fs.closing_task(
    [{"id": "T9", "title": "All gates green, spec status \u2192 done", "checked": False, "refs": refs, "touch": touch}],
    f"specs/{slug}")[1]
check("K6 lexical: a path in another feature's dir is not confined", _c("`specs/999-other/x.md`"), "malformed")
check("K6 lexical: a code path is not confined", _c("`src/x.py`"), "malformed")
check("K6 lexical: a path that normalises out of the spec dir is not confined", _c(f"`specs/{slug}/a/../../x.md`"), "malformed")
check("K6 lexical: an absolute path is not confined", _c(f"`/abs/specs/{slug}/x.md`"), "malformed")
check("K6 lexical: a ~ path is not confined", _c(f"`~/specs/{slug}/x.md`"), "malformed")
check("K6 lexical: a sibling dir sharing the prefix is not confined", _c(f"`specs/{slug}-evil/x.md`"), "malformed")
check("K6 lexical: the canonical touch is confined", _c(f"`specs/{slug}/*`"), "single")
check("K6 lexical: './' segments normalise and stay confined", _c(f"`specs/{slug}/./x.md`"), "single")
check("K6 lexical: refs 'not all ACs' is rejected", _c(f"`specs/{slug}/*`", "AC-3, not all ACs"), "malformed")
# a symlink inside specs/<slug>/ that points outside the spec dir (the lexical check alone passes it)
_out = tempfile.mkdtemp()
os.symlink(_out, os.path.join(r, "specs", slug, "escape"))
tasks_md(r, slug, _eng + closing_line(slug, touch=f"`specs/{slug}/escape/x.md`"))
_t = tasks_of(r, slug)
check("K6: a touch path through a symlink that leaves the spec dir: malformed, exempts nothing",
      (_t["closing_status"], _t["closing"]), ("malformed", None))
tasks_md(r, slug, _eng + closing_line(slug, touch=f"`specs/{slug}/escape/*`"))
check("K6: ...also as a glob through the symlink", tasks_of(r, slug)["closing_status"], "malformed")
tasks_md(r, slug, _eng + closing_line(slug))
check("K6: the canonical `specs/<slug>/*` glob matching an escaping symlink is malformed",
      tasks_of(r, slug)["closing_status"], "malformed")
os.unlink(os.path.join(r, "specs", slug, "escape"))
open(os.path.join(r, "specs", slug, "real.md"), "w").write("x")
os.symlink(os.path.join(r, "specs", slug, "real.md"), os.path.join(r, "specs", slug, "inside"))
tasks_md(r, slug, _eng + closing_line(slug, touch=f"`specs/{slug}/inside`, `specs/{slug}/*`"))
check("K6: a symlink that stays inside the spec dir is fine", tasks_of(r, slug)["closing_status"], "single")
# surrounding whitespace / canonical separators around `all ACs` still qualify; two clean touch lines too
tasks_md(r, slug, _eng + closing_line(slug, refs="  All ACs  "))
check("K6: refs 'All ACs' with surrounding whitespace still qualifies", tasks_of(r, slug)["closing_status"], "single")
tasks_md(r, slug, _eng + [closing_line(slug)[0], f"  - touch: `specs/{slug}/tasks.md`",
                          f"  - touch: `specs/{slug}/decisions.md`", "  - done when: x"])
check("K6: several touch lines, all inside the spec dir, still qualify", tasks_of(r, slug)["closing_status"], "single")
tasks_md(r, slug, _eng + closing_line(slug, touch=f"specs/{slug}/*"))
check("K6: an un-backticked touch inside the spec dir still qualifies", tasks_of(r, slug)["closing_status"], "single")
# ...and with the closing candidate unchecked, an unidentified closing task blocks the official eval
tasks_md(r, slug, _eng + closing_line(slug, refs="AC-1"))
check("K6: a malformed closing task left open blocks the official eval (nothing exempt)",
      (tasks_of(r, slug)["official_eval_ready"], tasks_of(r, slug)["engineering_unchecked"]), (False, 1))
tasks_md(r, slug, _eng + closing_line(slug, tid="T8") + closing_line(slug, tid="T9"))
check("K6: two closing tasks left open block the official eval",
      (tasks_of(r, slug)["official_eval_ready"], tasks_of(r, slug)["engineering_unchecked"]), (False, 2))
# identification is by structure, not position
tasks_md(r, slug, closing_line(slug) + eng_line(1, True) + eng_line(2, True))
check("K6: the closing task is found even when it is not last",
      (tasks_of(r, slug)["closing_status"], tasks_of(r, slug)["official_eval_ready"]), ("single", True))
tasks_md(r, slug, _eng + eng_line(3, False))
check("K6: the LAST task is not exempt by position alone", tasks_of(r, slug)["official_eval_ready"], False)
tasks_md(r, slug, _eng + closing_line(slug, title="ALL GATES GREEN, spec -> done", touch=f"specs/{slug}/*"))
check("K6: the phrase is case-insensitive and `->` / an un-ticked touch path also identify it",
      tasks_of(r, slug)["closing_status"], "single")
for _t_title in ("Overall gates green, spec \u2192 done", "all gates greens, spec \u2192 done", "all gates green, spec \u2192 donezo"):
    tasks_md(r, slug, _eng + closing_line(slug, title=_t_title))
    check(f"K6: the phrase matches whole words only ({_t_title!r} is not the closing task)",
          tasks_of(r, slug)["closing_status"], "none")
tasks_md(r, slug, _eng + closing_line(slug, title="Gates are all green, then done"))
check("K6: a paraphrase without the canonical phrase is not the closing task",
      tasks_of(r, slug)["closing_status"], "none")
shutil.rmtree(r, ignore_errors=True)

# WF-006 round 5: the producer-consumer contract. The closing task that /wellforge:tasks and the
# spec-driven skill DOCUMENT must be the closing task forge-state ACCEPTS: the examples are extracted
# from the docs themselves, so a documented format that drifts from the parser fails here.
import re
import textwrap

REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
DOC_SOURCES = {"commands/tasks.md": os.path.join(HERE, "..", "..", "commands", "tasks.md"),
               "skills/spec-driven/SKILL.md": os.path.join(HERE, "..", "..", "skills", "spec-driven", "SKILL.md")}


def documented_closing(path):
    """Every fenced ```markdown block of the doc that holds the closing task → its dedented lines
    (the closing task line plus its indented fields), surrounding blocks and prose ignored."""
    text = open(path, encoding="utf-8").read()
    found = []
    for blk in re.findall(r"^[ \t]*```markdown[^\n]*\n(.*?)^[ \t]*```", text, re.S | re.M):
        lines = textwrap.dedent(blk).splitlines()
        for i, ln in enumerate(lines):
            if re.match(r"- \[[ xX]\] T\d+: .*all gates green", ln, re.I):
                j = i + 1
                while j < len(lines) and lines[j].startswith((" ", "\t")):
                    j += 1
                found.append(lines[i:j])
    return found


def closing_status_of(lines, dirname):
    rr = repo()
    feature(rr, dirname, {"id": dirname.split("-")[0], "slug": dirname.split("-", 1)[1],
                          "status": "in-progress", "rigor": "production"})
    tasks_md(rr, dirname, eng_line(1, True) + eng_line(2, True) + lines)
    t = tasks_of(rr, dirname)
    shutil.rmtree(rr, ignore_errors=True)
    return t


for rel, path in DOC_SOURCES.items():
    ex = documented_closing(path)
    check(f"closing-task contract: {rel} documents exactly one closing-task example", len(ex), 1)
    if len(ex) != 1:
        continue
    lines = [ln.replace("<id>-<slug>", "011-contract") for ln in ex[0]]
    _m = re.search(r"touch: `specs/([^/`]+)/\*`", "\n".join(lines))
    check(f"closing-task contract: {rel} example touches its own spec-dir glob", bool(_m), True)
    if not _m:
        continue
    dirname = _m.group(1)
    t = closing_status_of(lines, dirname)
    check(f"closing-task contract: the {rel} example is classed single by forge-state",
          (t["closing_status"], (t["closing"] or {}).get("id")),
          ("single", re.match(r"- \[.\] (T\d+):", lines[0]).group(1)))
    check(f"closing-task contract: {rel} example: official eval ready when engineering tasks are done",
          t["official_eval_ready"], True)
    check(f"closing-task contract: {rel} example: refs exactly `all ACs`", "refs: all ACs" in lines[0], True)
    # edge: the ASCII arrow variant, a ticked box and the un-ticked/ticked spelling all still identify it
    check(f"closing-task contract: {rel} example with `->` still single",
          closing_status_of([lines[0].replace("→", "->")] + lines[1:], dirname)["closing_status"], "single")
    check(f"closing-task contract: {rel} example ticked is still single and flagged checked",
          (closing_status_of([lines[0].replace("[ ]", "[x]")] + lines[1:], dirname)["closing"] or {}).get("checked"), True)
    # edge: the example pasted with surrounding markdown (heading, prose, a following fence) is unchanged
    wrapped = ["", "Some prose with `refs: AC-9` in it.", ""] + lines + ["", "## Not a task", "- a bullet"]
    check(f"closing-task contract: {rel} example inside surrounding markdown still single",
          closing_status_of(wrapped, dirname)["closing_status"], "single")
    # mutation guards: if the docs ever documented these shapes the contract would break, so the parser
    # must reject them (a documented drift to any of them fails the checks above)
    check(f"closing-task contract: {rel} example with other refs is malformed",
          closing_status_of([lines[0].replace("refs: all ACs", "refs: AC-1, AC-2")] + lines[1:], dirname)["closing_status"],
          "malformed")
    check(f"closing-task contract: {rel} example with a .forge/runs touch is malformed",
          closing_status_of([lines[0], "  - touch: `.forge/runs/*`"] + lines[2:], dirname)["closing_status"], "malformed")
    check(f"closing-task contract: {rel} example with spec dir plus .forge/runs touch is malformed",
          closing_status_of([lines[0], lines[1] + ", `.forge/runs/*`"] + lines[2:], dirname)["closing_status"], "malformed")

# the actionable reason: names the task, the offending field or path, and the canonical format
_rs = fs.closing_task([{"id": "T8", "title": "All gates green, spec status → done", "checked": False,
                        "refs": "all ACs", "touch": "`specs/f-x/*`, `.forge/runs/*`"}], "specs/f-x")
check("closing reason: out-of-spec touch is malformed", _rs[1], "malformed")
for needle in ("T8", "'.forge/runs/*'", "not confined to specs/f-x/", "`refs: all ACs`", "/wellforge:tasks"):
    check(f"closing reason (touch) names {needle}", needle in _rs[2], True)
check("closing reason (touch) does not blame the confined path", "'specs/f-x/*'" in _rs[2], False)
_rs = fs.closing_task([{"id": "T3", "title": "All gates green → done", "checked": False,
                        "refs": "AC-1", "touch": "`specs/f-x/*`"}], "specs/f-x")
for needle in ("T3", "'AC-1'", "all ACs", "specs/f-x/*"):
    check(f"closing reason (refs) names {needle}", needle in _rs[2], True)
_rs = fs.closing_task([{"id": "T3", "title": "All gates green → done", "checked": False,
                        "refs": "all ACs", "touch": None}], "specs/f-x")
check("closing reason (no touch) says so", ("no `touch:` path" in _rs[2], "specs/f-x/*" in _rs[2]), (True, True))
check("closing reason: a closing task without an id is still named", "the closing task" in fs.closing_task(
    [{"id": None, "title": "All gates green → done", "checked": False, "refs": "x", "touch": None}],
    "specs/f-x")[2], True)

# the real guard-degraded-mode T8 touches `.forge/runs/*` outside its spec dir: it stays malformed
# (fail closed, documented), and the same task in the canonical format is single
_gd = "20261202-guard-degraded-mode"
_gd_tasks = os.path.join(REPO_ROOT, "specs", _gd, "tasks.md")
if os.path.exists(_gd_tasks):
    _body = open(_gd_tasks, encoding="utf-8").read()
    _gr = repo()
    os.makedirs(os.path.join(_gr, "specs", _gd))
    open(os.path.join(_gr, "specs", _gd, "tasks.md"), "w").write(_body)
    _c, _st, _why = fs.closing_task(fs.parse_tasks(os.path.join(_gr, "specs", _gd, "tasks.md")), f"specs/{_gd}", _gr)
    check("guard-degraded-mode T8 (touches .forge/runs/*) is classed malformed, exempting nothing", (_st, _c), ("malformed", None))
    check("guard-degraded-mode T8: the reason names the task and the out-of-spec path",
          ("T8" in _why, "'.forge/runs/*'" in _why, f"specs/{_gd}/" in _why), (True, True, True))
    _canon = _body.replace(f"`specs/{_gd}/*`, `.forge/runs/*`", f"`specs/{_gd}/*`")
    check("guard-degraded-mode T8 fixture: the rewrite changed the touch line", _canon != _body, True)
    open(os.path.join(_gr, "specs", _gd, "tasks.md"), "w").write(_canon)
    _c, _st, _why = fs.closing_task(fs.parse_tasks(os.path.join(_gr, "specs", _gd, "tasks.md")), f"specs/{_gd}", _gr)
    check("guard-degraded-mode T8 rewritten to the canonical format is single", (_st, (_c or {}).get("id")), ("single", "T8"))
    shutil.rmtree(_gr, ignore_errors=True)
else:
    check("guard-degraded-mode spec exists for the T8 coverage", False, True)

# the done gate itself is unchanged: every task, the closing task included, at every tier
r = repo()
slug = "013-gate"
feature(r, slug, {"id": "013", "slug": "gate", "status": "in-progress", "rigor": "mvp"})
tasks_md(r, slug, eng_line(1, True) + closing_line(slug))
trace(r, slug, run_id="r-gate", rigor="mvp", verdicts={"qe": "PASS"})
commit(r)
check("K6: the mvp done gate also rejects an unfinished closing task",
      one(state(r), slug)["done_gate"]["failing"], ["1 of 2 tasks unchecked"])
shutil.rmtree(r, ignore_errors=True)
r = _r_outer

# production with QE PASS but no eval → blocked on the eval specifically
feature(r, "004-noeval", {"id": "004", "slug": "noeval", "status": "in-progress", "rigor": "production"},
        tasks=[True])
trace(r, "004-noeval", run_id="r-noeval", verdicts={"qe": "PASS"})
commit(r, "chore: add noeval fixture")
env = state(r)
check("production without an eval is blocked",
      any("eval-report" in f for f in one(env, "004-noeval")["done_gate"]["failing"]), True)

# ── the envelope itself ─────────────────────────────────────────────────────────
check("envelope version", env["version"], "forge-state/v1")
for key in ("generated", "features", "runs_available", "specs_dir", "runs_dir"):
    check(f"envelope carries `{key}`", key in env, True)
check("verdicts carry all three kinds",
      sorted(one(env, "001-prod")["verdicts"]), ["eval", "qe", "security"])
for key in ("slug", "kind", "status", "rigor", "artifacts", "tasks", "drift", "verdicts",
            "done_gate", "problems"):
    check(f"feature carries `{key}`", key in one(env, "001-prod"), True)

# ── the CLI, end to end ─────────────────────────────────────────────────────────
out = subprocess.run([sys.executable, SCRIPT, "--specs-dir", os.path.join(r, "specs"),
                      "--runs-dir", os.path.join(r, ".forge", "runs"), "--root", r, "--json"],
                     capture_output=True, text=True)
check("--json exits 0", out.returncode, 0)
try:
    parsed = json.loads(out.stdout)
    check("--json emits the envelope", parsed["version"], "forge-state/v1")
except json.JSONDecodeError as e:
    check(f"--json is valid JSON ({e})", False, True)
out2 = subprocess.run([sys.executable, SCRIPT, "--specs-dir", os.path.join(r, "specs"),
                       "--runs-dir", os.path.join(r, ".forge", "runs"), "--root", r],
                      capture_output=True, text=True)
check("human table exits 0", out2.returncode, 0)
check("human table has a header", "FEATURE" in out2.stdout, True)
check("--feature filters", len(state(r, feature="001-prod")["features"]), 1)

# ── a v1 trace still counts (schema bumped to v2 in plugin 2.39) ────────────────
# Traces outlive the plugin that wrote them, and forge-state reads them through
# run-report's loader — so the loader accepting both versions has to hold end to end here,
# not just in run-report's own tests.
r_v1 = repo()
feature(r_v1, "001-old", {"id": "001", "slug": "old", "status": "in-progress", "rigor": "mvp"},
        tasks=[True])
trace(r_v1, "001-old", run_id="r-v1", schema="wellforge-run/v1", verdicts={"qe": "PASS"})
commit(r_v1)
env_v1 = state(r_v1)
check("a v1 trace still yields its QE verdict",
      one(env_v1, "001-old")["verdicts"]["qe"]["verdict"], "PASS")
check("...and an mvp gate built on it passes",
      one(env_v1, "001-old")["done_gate"]["passes"], True)

# ── malformed traces must not take the whole report down ─────────────────────
# One bad file in .forge/runs/ raised AttributeError and exited 1, contradicting the
# "Exit 0 always" contract — and post-spec-guard.sh read the empty result as "could not
# evaluate the done gate", so it ALLOWED a `status: done` edit unverified. A single
# unparseable file silently switched the gate off.
for label, body in (
    ("a JSON list",        "[1]"),
    ("a bare string",      '"hello"'),
    ("null",               "null"),
    ("agents as a string", '{"schema":"wellforge-run/v3","feature":"001-bad","agents":"x"}'),
    ("a null in agents",   '{"schema":"wellforge-run/v3","feature":"001-bad","agents":[null]}'),
    ("verdicts as string", '{"schema":"wellforge-run/v3","feature":"001-bad","verdicts":"PASS"}'),
    ("unknown schema",     '{"schema":"wellforge-run/v9","feature":"001-bad"}'),
    ("truncated JSON",     '{"schema":'),
):
    r = repo()
    feature(r, "001-bad", spec_fm={"id": 1, "slug": "bad", "status": "in-progress",
                                   "rigor": "mvp"}, tasks=[True])
    rd = os.path.join(r, ".forge", "runs")
    os.makedirs(rd, exist_ok=True)
    open(os.path.join(rd, "bad.json"), "w").write(body)
    try:
        env = state(r)
        ok = True
    except Exception as e:  # noqa: BLE001
        ok = False
        env = None
        print(f"    raised: {type(e).__name__}: {e}")
    check(f"{label} does not raise", ok, True)
    if env is not None:
        check(f"{label} is reported under top-level problems[]",
              any("bad.json" in p for p in env.get("problems", [])), True)
    shutil.rmtree(r, ignore_errors=True)

# A malformed trace beside a GOOD one must not cost the good one's verdicts.
r = repo()
feature(r, "001-mix", spec_fm={"id": 1, "slug": "mix", "status": "in-progress",
                               "rigor": "mvp"}, tasks=[True])
trace(r, "001-mix", verdicts={"qe": "PASS"})
open(os.path.join(r, ".forge", "runs", "bad.json"), "w").write("[1]")
env = state(r)
check("a good trace beside a malformed one still yields its verdict",
      one(env, "001-mix")["verdicts"]["qe"]["verdict"], "PASS")
check("...and the malformed one is still reported",
      any("bad.json" in p for p in env.get("problems", [])), True)
shutil.rmtree(r, ignore_errors=True)

# ── drift must see the WORKING TREE, not only the last commit ────────────────
# _newer compared commit times, so an uncommitted spec edit reported no drift (its
# commit is old) and an uncommitted tasks re-sync still reported drift. Both wrong, and
# both wrong in the direction that says "nothing to do".
import time

r = repo()
feature(r, "001-d", spec_fm={"id": 1, "slug": "d", "status": "in-progress", "rigor": "mvp"},
        tasks=[True])
commit(r)
check("committed together → no drift", one(state(r), "001-d")["drift"]["drifted"], False)
time.sleep(1.1)
open(os.path.join(r, "specs", "001-d", "spec.md"), "a").write("\nan uncommitted edit\n")
check("UNCOMMITTED spec edit is drift",
      one(state(r), "001-d")["drift"]["drifted"], True)
# ...and re-syncing tasks (also uncommitted) clears it again.
time.sleep(1.1)
open(os.path.join(r, "specs", "001-d", "tasks.md"), "a").write("\n- [x] T2: resynced\n")
check("UNCOMMITTED tasks re-sync clears the drift",
      one(state(r), "001-d")["drift"]["drifted"], False)
shutil.rmtree(r, ignore_errors=True)

# ── drift is about CONTENT, not about the file having been touched ──────────
# The regression this guards: /wellforge:done writes `status: done` into spec.md's
# frontmatter as its LAST action, so under a plain mtime rule spec.md was always newer
# than tasks.md, the production gate reported drift, and post-spec-guard.sh blocked the
# transition /wellforge:done had just performed.
#
# These ran green on macOS before the fix for a second reason worth knowing: _is_dirty
# compared abspath(path) against abspath(repo) while compute_drift passes a RELATIVE
# path, so on a symlinked /var/folders temp dir nothing was ever dirty and the whole
# code path was dead. Both halves are fixed; these cells fail against either bug.
SPEC_BODY = "\n\n# X\n\nThe requirement.\n"


def spec_text(status="in-progress", extra="", title="Thing", body=SPEC_BODY):
    fm = f"id: 001\nslug: x\nstatus: {status}\nrigor: production\ntitle: {title}"
    return f"---\n{fm}{extra}\n---{body}"


def drift_fixture():
    r = repo()
    d = os.path.join(r, "specs", "001-x")
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "spec.md"), "w").write(spec_text())
    open(os.path.join(d, "tasks.md"), "w").write("---\nspec: 001\nsynced: 2026-09-01\n---\n\n- [x] T1\n")
    commit(r)
    time.sleep(1.05)
    return r, d


def drifted(r, d):
    # getattr, so this file can also be run against an OLDER forge-state.py (the mutation
    # check) and report clean FAILs instead of an AttributeError.
    fs._DIRTY_CACHE.clear()
    getattr(fs, "_CLASS_CACHE", {}).clear()
    getattr(fs, "_CONTENT_COMMIT_CACHE", {}).clear()
    return fs.compute_drift(d, r)


# cell 1 — spec dirty, BODY changed: drift, on the mtime clock
r, d = drift_fixture()
open(os.path.join(d, "spec.md"), "w").write(spec_text(body="\n\n# X\n\nA DIFFERENT requirement.\n"))
res = drifted(r, d)
check("spec dirty / body changed is drift", res["drifted"], True)
check("...on the mtime-dirty clock", res["sources"][0]["clock"], "mtime-dirty")
shutil.rmtree(r, ignore_errors=True)

# cell 2 — spec dirty, LIFECYCLE frontmatter only: NOT drift. This is the close.
r, d = drift_fixture()
open(os.path.join(d, "spec.md"), "w").write(spec_text(status="done", extra="\ndone: 2026-09-20"))
check("spec dirty / lifecycle frontmatter only is NOT drift", drifted(r, d)["drifted"], False)
shutil.rmtree(r, ignore_errors=True)

# ...but a non-lifecycle frontmatter field is a spec change like any other.
r, d = drift_fixture()
open(os.path.join(d, "spec.md"), "w").write(spec_text(title="Something Else"))
check("spec dirty / `title` changed IS drift (not a lifecycle field)",
      drifted(r, d)["drifted"], True)
shutil.rmtree(r, ignore_errors=True)

# cell 3 — tasks dirty: an uncommitted re-sync clears drift left by a committed spec move
r, d = drift_fixture()
open(os.path.join(d, "spec.md"), "w").write(spec_text(body="\n\n# X\n\nNEW requirement.\n"))
commit(r)
check("committed spec body change, tasks not re-synced → drift", drifted(r, d)["drifted"], True)
time.sleep(1.05)
open(os.path.join(d, "tasks.md"), "a").write("- [x] T2: resynced\n")
check("tasks dirty / uncommitted re-sync clears drift", drifted(r, d)["drifted"], False)
shutil.rmtree(r, ignore_errors=True)

# cell 4 — BOTH dirty. Order decides, and it must decide the same way round both ways.
r, d = drift_fixture()
open(os.path.join(d, "spec.md"), "w").write(spec_text(body="\n\n# X\n\nNEW requirement.\n"))
time.sleep(1.05)
open(os.path.join(d, "tasks.md"), "a").write("- [x] T2: resynced\n")
check("both dirty / tasks re-synced last → no drift", drifted(r, d)["drifted"], False)
shutil.rmtree(r, ignore_errors=True)

r, d = drift_fixture()
open(os.path.join(d, "tasks.md"), "a").write("- [x] T2\n")
time.sleep(1.05)
open(os.path.join(d, "spec.md"), "w").write(spec_text(body="\n\n# X\n\nNEW requirement.\n"))
check("both dirty / spec changed last → drift", drifted(r, d)["drifted"], True)
shutil.rmtree(r, ignore_errors=True)

# UNTRACKED: no HEAD version, so there is no baseline and mtime is the only honest answer.
r, d = drift_fixture()
open(os.path.join(d, "plan.md"), "w").write("---\nstatus: approved\n---\n\n# plan\n")
res = drifted(r, d)
check("an untracked plan.md is drift", res["drifted"], True)
check("...and says which clock answered", res["sources"][0]["clock"], "mtime-untracked")
shutil.rmtree(r, ignore_errors=True)

# The path bug itself, asserted directly: compute_drift passes a RELATIVE path.
r, d = drift_fixture()
open(os.path.join(d, "spec.md"), "a").write("edited\n")
_prev = os.getcwd()
os.chdir(r)
fs._DIRTY_CACHE.clear()
check("_is_dirty works on a RELATIVE path (what compute_drift passes)",
      fs._is_dirty(os.path.join("specs", "001-x", "spec.md"), r), True)
os.chdir(_prev)
shutil.rmtree(r, ignore_errors=True)

# The close, end to end through the gate — the shape post-spec-guard evaluates.
r = repo()
p = feature(r, "001-close",
            spec_fm={"id": 1, "slug": "close", "status": "in-progress", "rigor": "production"},
            tasks=[True], eval_fm={"spec": "001", "verdict": "PASS", "score": 90})
trace(r, "001-close", verdicts={"qe": "PASS", "security": "PASS", "eval": "PASS"})
commit(r)
time.sleep(1.05)
# Derive the new frontmatter from the old one, touching ONLY the lifecycle fields — that
# is exactly what /wellforge:done does. (A first draft of this fixture also retyped
# `id: 1` as `id: 001`; the gate correctly called that a spec change, because `id` is not
# a lifecycle field. The fixture was wrong, not the rule.)
_orig = open(os.path.join(p, "spec.md")).read()
_fm, _body = _orig.split("---", 2)[1], _orig.split("---", 2)[2]
_fm = _fm.replace("status: in-progress", "status: done\ndone: 2026-09-20")
open(os.path.join(p, "spec.md"), "w").write("---" + _fm + "---" + _body)
check("closing a production feature leaves the gate passing",
      one(state(r), "001-close")["done_gate"]["passes"], True)
shutil.rmtree(r, ignore_errors=True)

# The close, COMMITTED. The exemption above held only while `status: done` was uncommitted:
# once the closing commit landed, `git log -1 -- spec.md` was that commit, newer than
# tasks.md, and every closed feature read as drifted in /status, /triage and the gate
# (reported by a user on plugin 2.58.0).
r, d = drift_fixture()
open(os.path.join(d, "spec.md"), "w").write(spec_text(status="done", extra="\ndone: 2026-09-20"))
commit(r, "chore: close 001")
res = drifted(r, d)
check("committed close (lifecycle-only commit) is NOT drift", res["drifted"], False)

# ...and stays not-drift through MORE bookkeeping commits on top.
open(os.path.join(d, "spec.md"), "w").write(spec_text(status="done", extra="\ndone: 2026-09-21"))
commit(r, "chore: fix done date")
check("two lifecycle-only commits in a row are still NOT drift", drifted(r, d)["drifted"], False)

# A real requirement change after the close IS drift — the skip must not hide it.
time.sleep(1.05)
open(os.path.join(d, "spec.md"), "w").write(
    spec_text(status="done", extra="\ndone: 2026-09-21", body="\n\n# X\n\nA NEW requirement.\n"))
commit(r, "feat: change requirement")
check("a committed body change after the close IS drift", drifted(r, d)["drifted"], True)
shutil.rmtree(r, ignore_errors=True)

# A content change BEFORE tasks, then a lifecycle commit: no drift (tasks re-synced after).
r, d = drift_fixture()
open(os.path.join(d, "spec.md"), "w").write(spec_text(body="\n\n# X\n\nReworded.\n"))
commit(r, "docs: spec")
open(os.path.join(d, "tasks.md"), "a").write("- [x] T2: resynced\n")
commit(r, "docs: tasks resynced")
open(os.path.join(d, "spec.md"), "w").write(spec_text(status="done", body="\n\n# X\n\nReworded.\n"))
commit(r, "chore: close")
check("content → tasks re-sync → committed close: NOT drift", drifted(r, d)["drifted"], False)
shutil.rmtree(r, ignore_errors=True)

# A content change and a status flip in ONE commit is content: drift if tasks are older.
r, d = drift_fixture()
open(os.path.join(d, "spec.md"), "w").write(spec_text(status="done", body="\n\n# X\n\nChanged too.\n"))
commit(r, "chore: close and edit")
check("a closing commit that ALSO changes the body IS drift", drifted(r, d)["drifted"], True)
shutil.rmtree(r, ignore_errors=True)

# The committed close through the gate, end to end.
r = repo()
p = feature(r, "001-closed",
            spec_fm={"id": 1, "slug": "closed", "status": "in-progress", "rigor": "production"},
            tasks=[True], eval_fm={"spec": "001", "verdict": "PASS", "score": 90})
trace(r, "001-closed", verdicts={"qe": "PASS", "security": "PASS", "eval": "PASS"})
commit(r)
time.sleep(1.05)
_orig = open(os.path.join(p, "spec.md")).read()
_fm, _body = _orig.split("---", 2)[1], _orig.split("---", 2)[2]
_fm = _fm.replace("status: in-progress", "status: done\ndone: 2026-09-20")
open(os.path.join(p, "spec.md"), "w").write("---" + _fm + "---" + _body)
commit(r, "chore: close 001")
_f = one(state(r), "001-closed")
check("after the closing COMMIT the gate still passes", _f["done_gate"]["passes"], True)
check("...and the feature reports no drift", _f.get("drift", {}).get("drifted", False), False)
shutil.rmtree(r, ignore_errors=True)

# ── last_activity: a directory mtime does not move when a file is edited ─────
r = repo()
p = feature(r, "001-act", spec_fm={"id": 1, "slug": "act", "status": "draft", "rigor": "mvp"})
commit(r)
before = one(state(r), "001-act")["last_activity"]
time.sleep(1.1)
open(os.path.join(p, "spec.md"), "a").write("\nedited\n")
after = one(state(r), "001-act")["last_activity"]
check("editing a file inside the feature moves last_activity", after > before, True)
check("last_activity is UTC with a Z", after.endswith("Z"), True)
shutil.rmtree(r, ignore_errors=True)

# ── eval staleness: done.md promised this condition and nothing computed it ──
r = repo()
feature(r, "001-stale",
        spec_fm={"id": 1, "slug": "stale", "status": "in-progress", "rigor": "production"},
        tasks=[True],
        eval_fm={"spec": "001", "verdict": "PASS", "score": 90})
trace(r, "001-stale", verdicts={"qe": "PASS", "security": "PASS", "eval": "PASS"})
os.makedirs(os.path.join(r, "src"), exist_ok=True)
open(os.path.join(r, "src", "app.py"), "w").write("x = 1\n")
commit(r)
check("a fresh eval passes the gate", one(state(r), "001-stale")["done_gate"]["passes"], True)
time.sleep(1.1)
open(os.path.join(r, "src", "app.py"), "a").write("y = 2\n")   # code moved on
g = one(state(r), "001-stale")["done_gate"]
check("a code change AFTER the eval makes it stale", g["passes"], False)
check("...and the reason says so", any("stale" in f for f in g["failing"]), True)
shutil.rmtree(r, ignore_errors=True)

# ── the close sequence: tick the last task, THEN write `status: done` ──────────────
# Both edits uncommitted. tasks.md has a real change (the tick), spec.md only lifecycle
# fields, written seconds later. The old rule fell back to mtime for BOTH files whenever
# either was dirty, so the spec "was newer" and the guard blocked the close it was asked to
# perform (B-01 pilot, the first production feature closed end to end). The spec's last
# REQUIREMENTS change is committed; a tasks.md changed after it cannot be older.
r, d = drift_fixture()
open(os.path.join(d, "tasks.md"), "a").write("- [x] T2: closing task ticked\n")
time.sleep(1.05)
open(os.path.join(d, "spec.md"), "w").write(spec_text(status="done", extra="\ndone: 2026-11-30"))
check("tick the last task, then status: done, both uncommitted → NOT drift", drifted(r, d)["drifted"], False)
shutil.rmtree(r, ignore_errors=True)

# ...the guard must not go blind the other way: a real spec change after the tick still drifts.
r, d = drift_fixture()
open(os.path.join(d, "tasks.md"), "a").write("- [x] T2: ticked\n")
time.sleep(1.05)
open(os.path.join(d, "spec.md"), "w").write(spec_text(body="\n\n# X\n\nA NEW requirement after the tick.\n"))
check("tick, then a spec BODY change, both uncommitted → drift", drifted(r, d)["drifted"], True)
shutil.rmtree(r, ignore_errors=True)

# ── a project in a SUBDIRECTORY of its repository (specs/20261130-monorepo-subdir) ────
# The session is opened in services/a, so `root` is services/a, not the git top. git reports
# porcelain paths relative to the repository root and `git show HEAD:<p>` reads <p> from the
# root too, while forge-state computes paths relative to the project: compared naively,
# nothing in a subdirectory project was ever dirty and no HEAD version ever existed — the
# dirty-drift path and the lifecycle exemption dead again, the way the /var symlink once
# made them. The same four cells, from a subdirectory.
def drift_fixture_sub():
    top = repo()
    proj = os.path.join(top, "services", "a")
    d = os.path.join(proj, "specs", "001-x")
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "spec.md"), "w").write(spec_text())
    open(os.path.join(d, "tasks.md"), "w").write("---\nspec: 001\nsynced: 2026-09-01\n---\n\n- [x] T1\n")
    commit(top)
    time.sleep(1.05)
    return top, proj, d


top, r, d = drift_fixture_sub()
open(os.path.join(d, "spec.md"), "w").write(spec_text(body="\n\n# X\n\nA DIFFERENT requirement.\n"))
res = drifted(r, d)
check("subdirectory: spec dirty / body changed is drift", res["drifted"], True)
check("subdirectory: ...on the mtime-dirty clock", (res["sources"] or [{}])[0].get("clock"), "mtime-dirty")
shutil.rmtree(top, ignore_errors=True)

top, r, d = drift_fixture_sub()
open(os.path.join(d, "spec.md"), "w").write(spec_text(status="done", extra="\ndone: 2026-09-20"))
check("subdirectory: lifecycle frontmatter only is NOT drift", drifted(r, d)["drifted"], False)
shutil.rmtree(top, ignore_errors=True)

top, r, d = drift_fixture_sub()
open(os.path.join(d, "spec.md"), "w").write(spec_text(body="\n\n# X\n\nNEW requirement.\n"))
commit(top)
check("subdirectory: committed spec body change, tasks not re-synced → drift", drifted(r, d)["drifted"], True)
time.sleep(1.05)
open(os.path.join(d, "tasks.md"), "a").write("- [x] T2: resynced\n")
check("subdirectory: uncommitted re-sync clears drift", drifted(r, d)["drifted"], False)
shutil.rmtree(top, ignore_errors=True)

# The whole report, run as the session would: --root is the subdirectory project.
top, r, d = drift_fixture_sub()
out = subprocess.run([sys.executable, SCRIPT, "--json", "--root", r,
                      "--specs-dir", os.path.join(r, "specs"),
                      "--runs-dir", os.path.join(r, ".forge", "runs")],
                     capture_output=True, text=True)
env = json.loads(out.stdout or "{}")
check("subdirectory: the CLI reads the project's own specs/",
      [f["slug"] for f in env.get("features", [])], ["001-x"])
shutil.rmtree(top, ignore_errors=True)

# ── WF-024 P1: start vs completion dependencies, pending decisions ──────────
def sched_of(body):
    d = tempfile.mkdtemp(); p = os.path.join(d, "tasks.md")
    open(p, "w").write("---\nspec: 001\n---\n\n" + body)
    try:
        return fs.schedule(fs.parse_tasks(p), fs.parse_questions(p)), fs.count_tasks(p)
    finally:
        shutil.rmtree(d, ignore_errors=True)

_s, _c = sched_of(
    "- [x] T1: a — refs: AC-1 — deps: none\n"
    "- [ ] T2: b — refs: AC-1 — deps: T1 — completes-after: T3\n"
    "- [ ] T3: c — refs: AC-1 — deps: T1, Q1\n"
    "- [ ] T4: d — refs: AC-1 — deps: T1\n"
    "  - completes-after: Q1\n"
    "\n## Pending decisions\n"
    "- Q1 (open): socket mode for rootful? — class: security-exception — blocks: T3, T4\n")
check("P1: a completes-after blocker does not block the start", "T2" in _s["startable"], True)
check("P1: a completes-after blocker is listed for completion", _s["waiting_completion"].get("T2"), ["T3"])
check("P1: an open question blocks only the tasks naming it in deps", _s["waiting_start"].get("T3"), ["Q1"])
check("P1: a question in completes-after (continuation line) lets the task start", "T4" in _s["startable"], True)
check("P1: independent task stays startable", "T4" in _s["startable"] and "T2" in _s["startable"], True)
check("P1: open questions are listed", _s["open_questions"], ["Q1"])
check("P1: an open question fails the gate", any("Q1 is open" in g for g in _s["gate"]), True)
check("P1: pending-decision lines are not counted as tasks", _c["total"], 4)
check("P1: consistent blocks: produce no problem", _s["problems"], [])

_s, _ = sched_of("- [x] T1: a — refs: AC-1 — deps: none\n- [x] T2: b — refs: AC-1 — deps: T1 — completes-after: T3\n"
                 "- [ ] T3: c — refs: AC-1 — deps: T1\n")
check("P1: a checked task whose completes-after blocker is open fails the gate",
      any("T2 is checked but completes-after T3" in g for g in _s["gate"]), True)

_s, _ = sched_of("- [x] T1: a — refs: AC-1 — deps: Q1\n\n## Pending decisions\n"
                 "- Q1 (answered 2026-12-10): socket mode? — answer: 0660 for trusted group — blocks: T1\n")
check("P1: an answered question blocks nothing and passes the gate", (_s["gate"], _s["open_questions"]), ([], []))

for label, body in (("typo'd state", "## Pending decisions\n- Q1 (Opne): x — blocks: T1\n"),
                    ("misspelled heading", "## Pending decision\n- Q1 (answered 2026-12-10): x — blocks: T1\n"),
                    ("missing state", "## Pending decisions\n- Q1: x — blocks: T1\n")):
    _s, _ = sched_of("- [x] T1: a — refs: AC-1 — deps: Q1\n\n" + body)
    check(f"P1 fail-closed: a {label} reads as open and fails the gate",
          ("Q1" in _s["open_questions"], bool(_s["gate"]), bool(_s["problems"])), (True, True, True))

_s, _ = sched_of("- [x] T1: a — refs: AC-1 — deps: Q7\n")
check("P1 fail-closed: an undefined question in deps fails the gate",
      any("Q7" in g and "not defined" in g for g in _s["gate"]), True)

_s, _ = sched_of("- [ ] T1: a — refs: AC-1 — deps: none\n\n## Pending decisions\n- Q1 (open): x — blocks: T1\n")
check("P1: blocks: without the matching edge is a problem", any("no deps/completes-after edge" in p for p in _s["problems"]), True)

_s, _ = sched_of("- [x] T1: a — refs: AC-1 — deps: none\n- [x] T2: b — refs: AC-1 — deps: none\n"
                 "- [x] T3: c — refs: AC-1 — deps: none\n"
                 "- [ ] T6: d — refs: AC-1 — deps: T1–T3 (shared ci.yml), fix round 2\n")
check("P1 compat: legacy prose and ranges in deps are read as ids, prose ignored",
      (_s["startable"], _s["problems"]), (["T6"], []))
check("P1 compat: a legacy task without completes-after keeps the old meaning",
      _s["waiting_completion"], {})

r = repo()
feature(r, "009-q", {"id": "009", "slug": "q", "status": "in-progress", "rigor": "mvp"})
open(os.path.join(r, "specs", "009-q", "tasks.md"), "w").write(
    "---\nspec: 009\n---\n\n- [x] T1: a — refs: AC-1 — deps: Q1\n\n## Pending decisions\n- Q1 (open): x — blocks: T1\n")
trace(r, "009-q", verdicts={"qe": "PASS"})
commit(r)
_g = one(state(r), "009-q")["done_gate"]
check("P1: the done gate refuses while a pending decision is open",
      (_g["passes"], any("pending decision Q1" in f for f in _g["failing"])), (False, True))
shutil.rmtree(r, ignore_errors=True)

# ── WF-024: change risk, derived from touch: paths ───────────────────────────
def risk_of(fm, touches, extra_policy=None):
    d = tempfile.mkdtemp()
    if extra_policy:
        os.makedirs(os.path.join(d, ".forge"))
        open(os.path.join(d, ".forge", "risk-policy.yml"), "w").write(extra_policy)
    tasks = [{"id": f"T{i+1}", "touch": t} for i, t in enumerate(touches)]
    try:
        return fs.compute_risk(fm, tasks, d)
    finally:
        shutil.rmtree(d, ignore_errors=True)

_r = risk_of({}, ["`src/auth/login.ts`"])
check("risk: a security-trigger path derives critical", (_r["derived"], _r["effective"]), ("critical", "critical"))
_r = risk_of({}, ["`gates/configs/eval-rubric.yml`"])
check("risk: a critical path derives critical", _r["effective"], "critical")
_r = risk_of({"risk": "low"}, ["`src/ui/Button.tsx`"])
check("risk: declared low, fully assessed, nothing matched → low", (_r["effective"], _r["assessed"]), ("low", True))
_r = risk_of({"risk": "low"}, ["unknown — depends on the spike"])
check("risk: touch unknown never yields low", (_r["effective"], _r["assessed"]), ("standard", False))
_r = risk_of({"risk": "low"}, [None])
check("risk: a missing touch: is an incomplete assessment (B5)", (_r["effective"], _r["assessed"]), ("standard", False))
_r = risk_of({"risk": "low"}, [""])
check("risk: an empty touch: is an incomplete assessment", _r["effective"], "standard")
_r = risk_of({"risk": "critical"}, ["`src/ui/Button.tsx`"])
check("risk: a higher declaration wins over a lower derivation", (_r["derived"], _r["effective"]), ("low", "critical"))
_r = risk_of({"risk": "extreme"}, ["`src/ui/Button.tsx`"])
check("risk: an invalid declared value relaxes nothing (read as critical)", _r["effective"], "critical")
_r = risk_of({}, ["`src/ui/Button.tsx`"])
check("risk: an omitted declaration stays standard (backward compatible)", (_r["declared"], _r["effective"]), ("standard", "standard"))
_r = risk_of({"risk": "low"}, ["`billing/ledger.py`"], extra_policy="critical_paths:\n  - \"billing/**\"\n")
check("risk: a project can ADD critical paths", _r["effective"], "critical")
check("risk: the policy version is reported", risk_of({}, ["`a.txt`"])["policy"], "risk-v2")

# risk-v2 (operator decision 2026-12-10): an ordinary HTTP surface is STANDARD with security
# obligations; every other trigger, critical path and content hit stays CRITICAL and wins.
_r = risk_of({"risk": "low"}, ["`api/src/routes/greeting.ts`"])
check("risk-v2: an ordinary route is standard, flagged as a security surface",
      (_r["effective"], _r.get("security_surface")), ("standard", True))
_r = risk_of({"risk": "low"}, ["`api/src/handlers/x.ts`", "`api/src/middleware/log.ts`"])
check("risk-v2: handlers and non-security middleware are standard", _r["effective"], "standard")
_r = risk_of({}, ["`api/src/routes/auth.ts`"])
check("risk-v2: a route that is also an auth trigger is critical (critical wins)", _r["effective"], "critical")
_r = risk_of({}, ["`api/src/middleware/session.ts`"])
check("risk-v2: session middleware stays critical", _r["effective"], "critical")
_r = risk_of({}, ["`api/src/routes/greeting.ts`", "`db/migrations/001.sql`"])
check("risk-v2: one critical path in the set makes it critical", _r["effective"], "critical")
_r = risk_of({"risk": "critical"}, ["`api/src/routes/greeting.ts`"])
check("risk-v2: a surface never lowers a critical declaration", _r["effective"], "critical")
_r = risk_of({"risk": "low"}, ["`src/auth/login.ts`"],
             extra_policy="standard_surface_rules:\n  - \"**/auth/**\"\n  - \"**/*auth*\"\n")
check("risk-v2: a project cannot downgrade a trigger by adding a standard surface", _r["effective"], "critical")
_r = risk_of({"risk": "low"}, ["`api/src/routes/greeting.ts`"],
             extra_policy="standard_surface_rules: []\ncritical_paths:\n  - \"**/routes/**\"\n")
check("risk-v2: a project can make a surface critical, not remove one", _r["effective"], "critical")
_r = risk_of({"risk": "low"}, ["`src/x.ts`"], extra_policy="critical_content:\n  - \"([\"\n")
check("risk-v2: an invalid project regex fails closed (never low)", _r["effective"] != "low", True)

# ── WF-024 P2: revision-bound evidence ───────────────────────────────────────
POL = fs.evidence_policy()
check("evidence: the shipped policy loads", (POL or {}).get("version"), "evidence-v1")
ENV_EVAL = fs.current_environment("eval", tempfile.gettempdir())
ENV_QE = fs.current_environment("qe", tempfile.gettempdir())
check("evidence: an environment id is computable for eval and qe", bool(ENV_EVAL and ENV_QE), True)

def ev_repo():
    r = repo()
    os.makedirs(os.path.join(r, "src")); os.makedirs(os.path.join(r, "docs", "plans"))
    open(os.path.join(r, "src", "app.py"), "w").write("x = 1\n")
    open(os.path.join(r, "README.md"), "w").write("# r\n")
    feature(r, "010-ev", {"id": "010", "slug": "ev", "status": "in-progress"}, tasks=[True, False])
    feature(r, "011-other", {"id": "011", "slug": "other", "status": "draft"})
    commit(r)
    rev = subprocess.run(["git", "-C", r, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    return r, rev

def applies(r, rev, kind="eval", **over):
    rec = {"revision": rev, "environment": ENV_EVAL if kind == "eval" else ENV_QE, "policy": "evidence-v1"}
    rec.update(over)
    return fs.evidence_applies(kind, rec, "specs/010-ev", r, POL)

def edit(r, rel, text, mode="w"):
    p = os.path.join(r, rel); os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, mode).write(text)

r, rev = ev_repo()
check("evidence: nothing changed → applies", applies(r, rev)["applies"], True)
for rel, label in ((".forge/runs/x.json", "a run trace"), ("specs/010-ev/eval-report.md", "its own eval report"),
                   ("specs/010-ev/qe-report.md", "its own QE report"), ("specs/011-other/spec.md", "another feature's spec"),
                   ("docs/plans/PLAN.md", "the roadmap")):
    r, rev = ev_repo(); edit(r, rel, "changed\n"); commit(r)
    check(f"evidence: {label} changed (declared non-input) → still applies", applies(r, rev)["applies"], True)
for rel, label in (("src/app.py", "code"), ("README.md", "README"), ("tests/test_app.py", "a test"),
                   ("specs/010-ev/decisions.md", "its own decisions.md"), ("docs/adr/x.md", "an ADR"),
                   ("package.json", "a dependency manifest")):
    r, rev = ev_repo(); edit(r, rel, "changed\n"); commit(r)
    res = applies(r, rev)
    check(f"evidence: {label} changed → stale, and named", (res["applies"], rel in res["changed_inputs"]), (False, True))
r, rev = ev_repo()
t = os.path.join(r, "specs", "010-ev", "tasks.md"); _txt = open(t).read(); open(t, "w").write(_txt.replace("- [ ] T2", "- [x] T2")); commit(r)
check("evidence: ticking a task checkbox → still applies (B1)", applies(r, rev)["applies"], True)
r, rev = ev_repo()
open(t := os.path.join(r, "specs", "010-ev", "tasks.md"), "a").write("- [ ] T3: new task\n"); commit(r)
check("evidence: adding a task → stale", applies(r, rev)["applies"], False)
r, rev = ev_repo()
sp = os.path.join(r, "specs", "010-ev", "spec.md"); _txt = open(sp).read(); open(sp, "w").write(_txt.replace("in-progress", "done")); commit(r)
check("evidence: a lifecycle-only spec edit (status) → still applies", applies(r, rev)["applies"], True)
r, rev = ev_repo()
open(sp := os.path.join(r, "specs", "010-ev", "spec.md"), "a").write("\nNew requirement.\n"); commit(r)
check("evidence: a spec body edit → stale (specifications are not harmless)", applies(r, rev)["applies"], False)
r, rev = ev_repo()
os.makedirs(os.path.join(r, "docs", "plans"), exist_ok=True)
subprocess.run(["git", "-C", r, "mv", "src/app.py", "docs/plans/app.py"], check=True); commit(r)
res = applies(r, rev)
check("evidence: moving code into a non-input class → stale, source path named (B6)",
      (res["applies"], "src/app.py" in res["changed_inputs"]), (False, True))
r, rev = ev_repo(); edit(r, "src/app.py", "x = 2\n")
check("evidence: an uncommitted code edit → stale", applies(r, rev)["applies"], False)
r, rev = ev_repo(); edit(r, "src/new.py", "y = 1\n")
check("evidence: an untracked new file → stale", applies(r, rev)["applies"], False)
r, rev = ev_repo()
check("evidence: another policy version → stale", applies(r, rev, policy="evidence-v0")["applies"], False)
check("evidence: another environment → stale", applies(r, rev, environment="0.0.0/default-v1")["applies"], False)
check("evidence: environment unknown → stale (B7)", applies(r, rev, environment="unknown")["applies"], False)
check("evidence: environment missing → stale (B7)", applies(r, rev, environment=None)["applies"], False)
check("evidence: an unresolvable revision → stale", applies(r, rev, revision="deadbeef" * 5)["applies"], False)
check("evidence: an unquoted (numeric) revision → stale", applies(r, rev, revision=1234567)["applies"], False)
check("evidence: the qe kind has its own environment (no rubric)", applies(r, rev, kind="qe")["applies"], True)
check("evidence: no policy → stale", fs.evidence_applies("eval", {"revision": rev}, "specs/010-ev", r, {})["applies"], False)
shutil.rmtree(r, ignore_errors=True)

# Gate integration — enabled vs shadow, scope, PERF-11.
_real_policy = fs.evidence_policy
def gate_with(enabled, eval_rev=None, qe_ev=None, traces=(), started="2026-12-11T09:00:00Z", code_after=False,
              report_verdict="PASS"):
    pol = dict(POL); pol["enabled"] = enabled; pol["enabled_since"] = "2026-12-11"
    fs.evidence_policy = lambda: pol
    try:
        r, rev = ev_repo()
        efm = {"spec": "010", "verdict": report_verdict, "score": 85}
        if eval_rev:
            efm.update({"revision": f'"{rev if eval_rev == "HEAD" else eval_rev}"', "environment": f'"{ENV_EVAL}"',
                        "policy": "evidence-v1"})
        feature(r, "010-ev", {"id": "010", "slug": "ev", "status": "in-progress"}, tasks=[True, True], eval_fm=efm)
        run = {"verdicts": {"qe": "PASS", "security": "PASS", "eval": "PASS"}, "at": started}
        trace(r, "010-ev", **run)
        if qe_ev is not None:
            p = os.path.join(r, ".forge", "runs", "r-010-ev.json"); tr = json.load(open(p))
            tr["evidence"] = {"qe": dict(qe_ev, revision=rev, environment=ENV_QE, policy="evidence-v1"),
                              "security": dict(qe_ev, revision=rev, environment=ENV_QE, policy="evidence-v1")}
            json.dump(tr, open(p, "w"))
        for i, tr in enumerate(traces):
            trace(r, "010-ev", run_id=f"r-x{i}", **tr)
        commit(r)
        if code_after:
            time.sleep(1.05)          # the legacy rule compares commit times at 1 s resolution
            edit(r, "src/app.py", "x = 3\n"); commit(r)
        return one(state(r), "010-ev")
    finally:
        fs.evidence_policy = _real_policy

_f = gate_with(True, eval_rev="HEAD", qe_ev={"scope": "full"})
check("gate (enabled): eval and QE evidence at HEAD apply → passes", (_f["done_gate"]["passes"], _f["done_gate"]["failing"]), (True, []))
_f = gate_with(True, eval_rev="HEAD", qe_ev={"scope": "full"}, code_after=True)
check("gate (enabled): code changed after the evidence → eval stale and QE no longer applies",
      (_f["done_gate"]["passes"], any("eval is stale" in x for x in _f["done_gate"]["failing"]),
       any("qe evidence no longer applies" in x for x in _f["done_gate"]["failing"])), (False, True, True))
_f = gate_with(True, eval_rev="HEAD", qe_ev={"scope": "targeted"})
check("gate (enabled): a targeted QE verdict never satisfies the gate (AC-2.4)",
      any("targeted" in x for x in _f["done_gate"]["failing"]), True)
_f = gate_with(True, eval_rev="HEAD", qe_ev=None, started="2026-12-11T09:00:00Z")
check("gate (enabled): a verdict without an evidence record since enabled_since counts as targeted (B2)",
      any("no evidence record" in x for x in _f["done_gate"]["failing"]), True)
_f = gate_with(True, eval_rev="HEAD", qe_ev=None, started="2026-12-01T09:00:00Z")
check("gate (enabled): a legacy trace before enabled_since is judged as before", _f["done_gate"]["passes"], True)
_f = gate_with(True, eval_rev=None, qe_ev=None, started="2026-12-01T09:00:00Z")
check("gate (enabled): a report without revision keeps the legacy rule", _f["done_gate"]["passes"], True)
_f = gate_with(False, eval_rev="HEAD", qe_ev={"scope": "full"}, code_after=True)
check("gate (shadow): the legacy rule decides (stale by code change)",
      any("eval is stale" in x and "predates" in x for x in _f["done_gate"]["failing"]), True)
check("gate (shadow): the new rule's verdict is reported beside it",
      (_f["done_gate"]["evidence"]["enabled"], _f["done_gate"]["evidence"]["shadow"]["eval"]["applies"]), (False, False))

# R-B2 (eval finding): a missing scope counts as full ONLY for traces started before enabled_since
_f = gate_with(True, eval_rev="HEAD", qe_ev={}, started="2026-12-11T09:00:00Z")
check("R-B2: an evidence record without scope after enabled_since does not count as full",
      any("records no scope" in x for x in _f["done_gate"]["failing"]), True)
_f = gate_with(True, eval_rev="HEAD", qe_ev={}, started="2026-12-01T09:00:00Z")
check("R-B2: the same record started before enabled_since counts as full", _f["done_gate"]["passes"], True)

# PERF-11 supersede direction (eval finding): a report at a LATER revision supersedes an older trace FAIL
r, rev1 = ev_repo()
edit(r, "src/app.py", "x = 9\n"); commit(r)
rev2 = subprocess.run(["git", "-C", r, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
_pol = dict(POL); _pol["enabled"] = True
def _st(fail_rev, rep_rev):
    hist = [{"verdict": "FAIL", "revision": fail_rev, "at": "2099-01-01T00:00:00Z", "run_id": "f"}]
    return fs.evidence_state("specs/010-ev", r, {"eval": {"history": hist}},
                             {"verdict": "PASS", "revision": rep_rev}, None, _pol)["failing"]
check("PERF-11: a report at a later revision supersedes an older trace FAIL",
      any("newer eval FAIL" in x for x in _st(rev1, rev2)), False)
check("PERF-11: a FAIL at the report's own revision still blocks",
      any("newer eval FAIL" in x for x in _st(rev2, rev2)), True)
check("PERF-11: a FAIL at a later revision than the report still blocks",
      any("newer eval FAIL" in x for x in _st(rev2, rev1)), True)
shutil.rmtree(r, ignore_errors=True)

# PERF-11: one canonical eval result; a newer FAIL is never hidden.
_f = gate_with(False, traces=[{"verdicts": {"eval": "FAIL"}, "at": "2026-09-01T09:00:00Z",
                               "agents": [{"agent": "evaluator", "score": 70}]}])
check("PERF-11: status reports eval-report.md's verdict and score", (_f["verdicts"]["eval"]["verdict"],
      _f["verdicts"]["eval"]["score"], _f["verdicts"]["eval"]["source"]), ("PASS", 85, "eval-report.md"))
check("PERF-11: the trace history is preserved", len(_f["verdicts"]["eval"]["history"]) >= 1, True)
_f = gate_with(False, traces=[{"verdicts": {"eval": "FAIL"}, "at": "2099-01-01T00:00:00Z"}])
check("PERF-11: a trace eval FAIL newer than the report blocks the gate",
      any("newer eval FAIL" in x for x in _f["done_gate"]["failing"]), True)
_t = fs.latest_verdicts([{"run_id": "a", "finished": "2026-01-01", "verdicts": {"eval": "PASS"},
                          "agents": [{"agent": "evaluator", "score": 74.5}, {"agent": "evaluator", "score": 88.2}]}], None)
check("PERF-11: a trace's score is its LAST evaluator entry", _t["eval"]["score"], 88.2)
_t = fs.latest_verdicts([{"run_id": "a", "finished": "2026-01-01", "verdicts": {"qe": "PASS", "eval": "PASS"},
                          "evidence": {"qe": "full", "eval": ["x"]}}], None)
check("evidence: a malformed evidence record in a trace is ignored, not a crash",
      (_t["qe"]["evidence"], _t["eval"]["revision"]), (None, None))

# ── --explain-gate is the single definition the docs quote ───────────────────
out = subprocess.run([sys.executable, SCRIPT, "--explain-gate"],
                     capture_output=True, text=True)
check("--explain-gate exits 0", out.returncode, 0)
for needed in ("verdicts.qe == PASS", "verdicts.security == PASS", "eval is not stale",
               "no drift", "tasks.md exists", "no open pending decision", "completes-after satisfied"):
    check(f"--explain-gate lists `{needed}`", needed in out.stdout, True)

# ── rubric_version (eval remediation 4): the rubric the evaluator resolves, in its order ──────────
print("rubric_version: project gates/, then CI's .wellforge-gates/, then the bundled copy")
_rv = tempfile.mkdtemp()
def _rubric(rel, text):
    p = os.path.join(_rv, rel, "gates", "configs", "eval-rubric.yml") if rel else os.path.join(_rv, "gates", "configs", "eval-rubric.yml")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w", encoding="utf-8").write(text)
    return p
_bundled = open(os.path.join(os.path.dirname(SCRIPT), "..", "config", "eval-rubric.yml"), encoding="utf-8").read()
_bundled_v = next(l.split(":", 1)[1].split("#")[0].strip().strip("'\"") for l in _bundled.splitlines() if l.startswith("version:"))
check("rubric_version: no project or CI rubric -> the bundled copy's version", fs.rubric_version(_rv), _bundled_v)
_rubric(".wellforge-gates", "version: ci-v3\n")
check("rubric_version: CI's .wellforge-gates/ checkout before the bundled copy", fs.rubric_version(_rv), "ci-v3")
_proj = _rubric(None, 'version: "proj-v9"  # pinned\n')
check("rubric_version: the project's gates/ wins; quotes and comments stripped", fs.rubric_version(_rv), "proj-v9")
check("rubric_version: the eval environment carries it", fs.current_environment("eval", _rv),
      f"{fs.plugin_version()}/proj-v9")
open(_proj, "w", encoding="utf-8").write("weights: {}\n")
check("rubric_version: the first rubric found has no version -> None (never a later file's)", fs.rubric_version(_rv), None)
check("rubric_version: no rubric version -> no eval environment (not computable)", fs.current_environment("eval", _rv), None)
_saved = fs._PLUGIN_DIR
try:
    fs._PLUGIN_DIR = tempfile.mkdtemp()
    _empty = tempfile.mkdtemp()
    check("rubric_version: no rubric anywhere -> None", fs.rubric_version(_empty), None)
finally:
    fs._PLUGIN_DIR = _saved
shutil.rmtree(_rv, ignore_errors=True)

print(f"\nforge-state: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
