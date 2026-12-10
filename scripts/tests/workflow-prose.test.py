#!/usr/bin/env python3
"""Prose pins for the settled workflow conflicts (WF-006, AC-5.1, AC-5.2).

The maintainer decided each prose conflict once (specs/20261205-workflow-as-code, "Open
questions"). The definitions encode the answer; this suite keeps the PROSE from drifting back,
one pin per decision (K1, K2, K3, K4, K5, K6, K7, K9, plus the migration entry). K7's gate
behaviour (mvp ignores the security verdict) is pinned in forge-state.test.py.

How a pin is built, and how it is proven:
  * a pin is a function of a reader `R(path) -> str` that returns a list of problems (empty = ok);
  * the reader can overlay in-memory text, so a case breaks ONE input and requires the pin to
    notice — every pin is shown to fail on a mutated COPY (nothing here edits the working tree);
  * a mutation that does not change its input is itself a failure, so a pin cannot be "proven"
    against a no-op.

Nothing here runs at plugin run time; it is a repository safeguard (AC-6.5). Stdlib only.

Run: python3 scripts/tests/workflow-prose.test.py
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
P = "wellforge-plugin/"

passed = failed = 0


def check(desc, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"  FAIL: {desc}\n        want {want!r}\n        got  {got!r}")


class Repo:
    """Reads repository files; `overlay` replaces a file's text for one case, in memory only."""

    def __init__(self, overlay=None):
        self.overlay = overlay or {}

    def __call__(self, path):
        if path in self.overlay:
            return self.overlay[path]
        with open(os.path.join(ROOT, path), encoding="utf-8") as f:
            return f.read()


def flat(text):
    """Collapse whitespace so a pin does not depend on where a line wraps."""
    return re.sub(r"\s+", " ", text)


def need(R, path, *phrases, label=None):
    """Every phrase must appear (whitespace-collapsed) in the file."""
    t = flat(R(path))
    return [f"{path}: missing {p!r}" + (f" ({label})" if label else "") for p in phrases if flat(p) not in t]


def forbid(R, path, *phrases):
    t = flat(R(path)).lower()
    return [f"{path}: still says {p!r}" for p in phrases if flat(p).lower() in t]


# ---------------------------------------------------------------------------------------------
# K1 - the floor is the secret scan; the CVE audit is a workflow check that STAYS blocking.
# ---------------------------------------------------------------------------------------------
FLOOR_DESCRIBERS = (
    P + "commands/orchestrate.md", P + "commands/implement.md", P + "commands/spike.md",
    P + "agents/quality-engineer.md", "README.md", "docs/FEATURES.md",
)
MVP_BLOCKING_LISTS = (
    P + "skills/rigor-tiers/SKILL.md", P + "commands/orchestrate.md",
    P + "commands/implement.md", P + "commands/promote.md",
)


def pin_k1(R):
    out = []
    # 1. No parenthetical right after "security floor" lists a CVE audit as part of it.
    for path in FLOOR_DESCRIBERS:
        for m in re.finditer(r"security floor\**\s*\(([^)]*)\)", flat(R(path)), re.I):
            if "cve" in m.group(1).lower():
                out.append(f"{path}: floor description lists the CVE audit: ({m.group(1)})")
    # 2. Nothing was weakened: the spike still STOPs on the local CVE audit, in all three places.
    out += need(R, P + "commands/spike.md",
                "also blocks** on a local critical-CVE audit",
                "critical-CVE audit**: if either trips, STOP and fix",
                "this workflow's critical-CVE audit are non-negotiable", label="spike keeps its STOP")
    # 3. QE and the four mvp lists name the CVE audit as a workflow check (the explicit mvp rule).
    out += need(R, P + "agents/quality-engineer.md", "dependency CVE audit** (a workflow check",
                label="QE blocks on it")
    for path in MVP_BLOCKING_LISTS:
        out += need(R, path, "the dependency CVE audit (a workflow check)", label="mvp list")
    # 4. The "no CVE gate in CI at spike" sentence says the local audit blocks.
    for path in (P + "skills/rigor-tiers/SKILL.md", P + "skills/quality-gates/SKILL.md"):
        out += need(R, path, "blocking local critical-CVE audit as a workflow check")
        out += forbid(R, path, "local is not a gate")
    # 5. README: the spike row no longer says the floor is advisory.
    out += need(R, "README.md", "secret-scan floor and local CVE audit block")
    out += forbid(R, "README.md", "build + secret-scan floor (advisory)")
    return out


# ---------------------------------------------------------------------------------------------
# K2 - no smoke-test rule at mvp.
# ---------------------------------------------------------------------------------------------
K2_SENTENCE = "Smoke tests are not a modelled check at any tier."


def pin_k2(R):
    t = flat(R(P + "skills/rigor-tiers/SKILL.md"))
    out = []
    if K2_SENTENCE not in t:
        out.append("rigor-tiers: the K2 sentence is gone")
    rest = t.replace(K2_SENTENCE, "")
    for m in re.finditer(r"smoke", rest, re.I):
        out.append("rigor-tiers: mentions smoke tests outside the K2 sentence: ..." + rest[max(0, m.start() - 40):m.end() + 40])
    return out


# ---------------------------------------------------------------------------------------------
# K3 - spike dispatches no reviewer.
# ---------------------------------------------------------------------------------------------
def pin_k3(R):
    out = []
    # the yml comment wraps behind '#', so strip the comment markers before comparing
    yml = flat(re.sub(r"^\s*#", "", R(P + "config/security-triggers.yml"), flags=re.M))
    for p in ("`spike` is never reviewed from here", "spawns no subagents",
              "a spike feature run through `/wellforge:implement` is treated as `mvp` and reviewed on a match"):
        if p not in yml:
            out.append(f"security-triggers.yml: missing {p!r}")
    if "`mvp` and `spike` review only" in yml:
        out.append("security-triggers.yml: still says mvp and spike review on a match")
    out += need(R, P + "commands/implement.md", "`mvp` reviews on a match (a spike feature runs here as `mvp`)")
    out += forbid(R, P + "commands/implement.md", "`mvp` and `spike` review on a match")
    # /wellforge:spike still spawns nothing and has no trigger step.
    spike = flat(R(P + "commands/spike.md"))
    if "Never spawn a subagent" not in spike:
        out.append("spike.md: lost 'Never spawn a subagent'")
    if "security-triggers" in spike or "owasp-reviewer" in spike:
        out.append("spike.md: dispatches or names the security reviewer")
    return out


# ---------------------------------------------------------------------------------------------
# K5 - eval remediation shares the per-feature fix-round cap.
# ---------------------------------------------------------------------------------------------
def pin_k5(R):
    out = need(R, P + "commands/eval.md", "count against the feature's fix-round cap",
               "the same per-feature count QE and security findings use, never a fresh one")
    out += need(R, P + "commands/orchestrate.md", "the same per-feature fix-round count, re-eval")
    out += need(R, P + "commands/promote.md", "the same per-feature fix-round count), re-eval",
                "one per-feature cap of 2 fix rounds, shared by QE, security and eval remediation")
    out += forbid(R, P + "commands/orchestrate.md", "same bounded 2-round loop, re-eval")
    out += forbid(R, P + "commands/promote.md", "(same bounded loop), re-eval", "QE/eval fix loop max 2 rounds")
    out += need(R, P + "skills/rigor-tiers/SKILL.md", "Security findings and eval remediation spend the same count")
    out += need(R, P + "skills/observability/SKILL.md", "QE, security and eval remediation rounds share it")
    return out


# ---------------------------------------------------------------------------------------------
# K7 - mvp ignores the security verdict at close, said plainly (option A, no behaviour change).
# ---------------------------------------------------------------------------------------------
def pin_k7(R):
    out = need(R, P + "commands/done.md", "does **not** read `verdicts.security`",
               "a recorded FAIL does not block an mvp close (WF-006 K7, option A)", "Stricter mvp enforcement is WF-010")
    out += need(R, P + "skills/rigor-tiers/SKILL.md", "a recorded security FAIL at mvp is fixed in the loop but does not block the close",
                "WF-010 tracks a stricter policy")
    out += need(R, P + "skills/spec-driven/SKILL.md", "the security verdict is not read at mvp, even a FAIL")
    out += forbid(R, P + "skills/spec-driven/SKILL.md", "(no eval, no security verdict)")
    return out


# ---------------------------------------------------------------------------------------------
# K9 - goal-type gates are data, not counted in the tier.
# ---------------------------------------------------------------------------------------------
def pin_k9(R):
    out = need(R, P + "commands/orchestrate.md", "refactor +1 (the mini-plan)", "redesign +1 (the audit)",
               "infra +1 only for production-like infrastructure or external services", "bugfix none",
               "recorded as data per goal type in the workflow catalogue", "not counted in a tier's gate count")
    # the prose agrees with the data it points at
    cat = json.loads(R(P + "config/workflows/catalogue.json"))
    gates = {g["id"]: [x["id"] for x in g["extra_human_gates"]] for g in cat["goal_types"]}
    want = {"bugfix": [], "refactor": ["mini-plan-approval"], "redesign": ["audit-approval"],
            "infra": ["plan-of-record-approval"]}
    for goal, ids in want.items():
        if gates.get(goal) != ids:
            out.append(f"catalogue.json: goal type {goal} has gates {gates.get(goal)!r}, prose says {ids!r}")
    return out


# ---------------------------------------------------------------------------------------------
# K10 - a native run ends at its outcome: a follow-up is a suggestion, never more work in the run.
# ---------------------------------------------------------------------------------------------
def pin_k10(R):
    step = section(R(P + "commands/orchestrate.md"), r"^## Pipeline: native", r"^## ")
    t = flat(step)
    return [f"orchestrate.md native pipeline: missing {p!r}" for p in
            ("Then the run is over.", "do not start, specify or prepare further work",
             "Report follow-ups as suggestions only",
             "a new objective needs a new, separately authorized invocation") if p not in t]


# ---------------------------------------------------------------------------------------------
# K4 - security review in parallel with QE, on ONE immutable revision, before the eval (BEHAVIOUR).
# ---------------------------------------------------------------------------------------------
def section(text, start_re, end_re=r"^## |^### "):
    """The text from the line matching start_re to the next heading (or the end)."""
    m = re.search(start_re, text, re.M)
    if not m:
        return ""
    rest = text[m.end():]
    e = re.search(end_re, rest, re.M)
    return text[m.start():m.end() + (e.start() if e else len(rest))]


def numbered_steps(text):
    """{'9': body, '5b': body, ...} for lines like `9. **...` (top-level steps of a pipeline)."""
    parts = re.split(r"^(\d+b?)\. \*\*", text, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}


def pin_k4(R):
    out = []
    orch = R(P + "commands/orchestrate.md")
    # -- orchestrate, feature pipeline: ONE step dispatches the reviewer and QE, in parallel, on REV;
    #    the eval step comes after it and waits for the review to return.
    feat = numbered_steps(section(orch, r"^## Pipeline: feature", r"^## Pipeline: "))
    sec = [n for n, b in feat.items() if "owasp-reviewer" in b]
    sec_feat = sec[0] if len(sec) == 1 else None
    if len(sec) != 1:
        out.append(f"orchestrate feature: the reviewer is dispatched in {len(sec)} steps, want 1")
    else:
        b = flat(feat[sec[0]])
        for need_ in ("wellforge:quality-engineer", "in parallel", "git rev-parse HEAD", "revisions.security"):
            if need_ not in b:
                out.append(f"orchestrate feature step {sec[0]}: missing {need_!r}")
        ev = [n for n, body in feat.items() if flat(body).startswith("Eval")]
        if len(ev) != 1 or int(re.sub(r"\D", "", ev[0])) <= int(re.sub(r"\D", "", sec[0])):
            out.append("orchestrate feature: the eval step does not follow the security/QE step")
        elif "once the security review has returned" not in flat(feat[ev[0]]):
            out.append("orchestrate feature: the eval step does not wait for the security review")
        elif "revisions.eval" not in flat(feat[ev[0]]):
            out.append("orchestrate feature: the eval step does not record revisions.eval")
    # -- orchestrate, mvp: no security step after QE; reviewer and QE-light are one step on REV.
    mvp = numbered_steps(section(orch, r"^## Pipeline: mvp", r"^## Pipeline: "))
    sec = [n for n, b in mvp.items() if "owasp-reviewer" in b]
    if sec != ["5"] or "5b" in mvp:
        out.append(f"orchestrate mvp: the reviewer is dispatched in steps {sec} (want only 5, no 5b)")
    else:
        b = flat(mvp["5"])
        for need_ in ("wellforge:quality-engineer", "in parallel", "git rev-parse HEAD", "There is no security step after QE"):
            if need_ not in b:
                out.append(f"orchestrate mvp step 5: missing {need_!r}")
    # -- implement: 3b alongside QE, Step 4 hands REV, the trace lists revisions.
    imp = R(P + "commands/implement.md")
    s3b, s4, s6 = (flat(section(imp, r"^## Step " + n)) for n in ("3b", "4", "6"))
    if "**alongside** QE" not in s3b or "REV=$(git rev-parse HEAD)" not in s3b:
        out.append("implement Step 3b: not 'alongside QE' on `REV=$(git rev-parse HEAD)`")
    if "before** QE" in s3b or "before QE" in s3b:
        out.append("implement Step 3b: still says before QE")
    if "REV" not in s4 or "in the same message as Step 3b's reviewer" not in s4:
        out.append("implement Step 4: QE is not handed REV in the same message as the reviewer")
    if "`revisions`" not in s6:
        out.append("implement Step 6: the trace does not list revisions")
    # -- promote -> production: QE and the security review in parallel on REV, then the eval.
    prom = R(P + "commands/promote.md")
    up = section(prom, r"^### → production", r"^## ")
    f = flat(up)
    i_sec, i_eval = f.find("Security review** — in parallel"), f.find("**Eval**")
    if i_sec < 0 or i_eval < 0 or i_sec > i_eval:
        out.append("promote -> production: the security review does not precede the eval")
    for need_ in ("in parallel", "`REV=$(git rev-parse HEAD)`", "revisions.security", "revisions.eval"):
        if need_ not in f:
            out.append(f"promote -> production: missing {need_!r}")
    if "4b" in up or "after the eval" in flat(prom).lower():
        out.append("promote: still orders the security review after the eval (4b / 'after the eval')")
    # -- a fix round moves HEAD: QE (and the review, when the fix touched its scope) re-run on the new
    #    REV, a verdict on an older revision is stale, and the FINAL REV is the one recorded.
    reverify = ("Re-verify after a fix round", "re-take", "stale", "FINAL `REV`")
    for label, body in (("orchestrate feature step 9", flat(feat[sec_feat])) if sec_feat else ("orchestrate feature", ""),
                        ("orchestrate mvp step 5", flat(mvp.get("5", ""))),
                        ("implement Step 4", s4),
                        ("promote -> production", f)):
        for need_ in reverify:
            if need_ not in body:
                out.append(f"{label}: the fix-round re-verification rule lacks {need_!r}")
        if "security review whenever the fix touched its scope" not in body:
            out.append(f"{label}: the re-run of the security review on a fix touching its scope is missing")
    # -- an eval fix round that changed code re-runs QE and the security review before the re-eval
    #    (orchestrate step 10 says it; promote step 4 and the rigor-tiers routing must too)
    eval_step = f[f.find("**Eval**"):f.find("5. **Close**")] if "5. **Close**" in f else ""
    if "An eval fix round that changed code" not in eval_step or "re-run QE and the security review on the new" not in eval_step:
        out.append("promote -> production step 4: an eval fix round that changed code does not re-run QE and the security review")
    out += need(R, P + "skills/rigor-tiers/SKILL.md", "re-verify-after-a-fix-round rule")
    # -- the definitions state it too (declared, not executed)
    for tier in ("mvp", "production"):
        dec = [d["text"] for d in json.loads(R(P + f"config/workflows/{tier}.json"))["decisions"] if d["id"] == "K4"]
        if not dec or "re-run on the new revision" not in dec[0] or "final revision" not in dec[0]:
            out.append(f"{tier}.json: the K4 decision does not say a fix round re-runs the invalidated verifications")
    # -- the lines that described the old order
    out += forbid(R, P + "skills/quality-gates/SKILL.md", "before QE")
    out += need(R, P + "skills/quality-gates/SKILL.md", "in parallel with QE and before the eval, both on one revision")
    out += forbid(R, P + "README.md", "call before QE")
    out += need(R, P + "README.md", "call after integration, alongside QE")
    out += need(R, P + "commands/eval.md", "`revisions.eval`")
    # -- observability documents the additive field, in the example and in a bullet
    obs = R(P + "skills/observability/SKILL.md")
    if not re.search(r'"revisions":\s*\{[^}]*"qe"[^}]*"security"[^}]*"eval"', obs):
        out.append("observability: the trace example has no `revisions` object")
    out += need(R, P + "skills/observability/SKILL.md", "**`revisions`** (additive, schema id unchanged)",
                "name the **same** sha")
    return out


# ---------------------------------------------------------------------------------------------
# K6 - the OFFICIAL eval needs every task checked (BEHAVIOUR). No diagnostic evaluation exists.
# ---------------------------------------------------------------------------------------------
PLUGIN_PROSE_DIRS = ("commands", "agents", "skills", "hooks", "scripts", "config")


def pin_k6(R):
    out = need(R, P + "commands/eval.md", "the **official evaluation**", "`eval-report.md` that `/wellforge:done` reads",
               "**every engineering task must be checked**", "except the single canonical closing task",
               "all gates green, spec status \u2192 done", "which can only be ticked after this eval passes",
               "The done gate itself still needs every task checked, the closing task included",
               "`tasks.official_eval_ready`", "`tasks.engineering_unchecked`", "`tasks.closing_status`",
               "never by position alone", "A missing, duplicate or ambiguous closing task exempts nothing",
               "At least one engineering task must exist", "STOP and point at `/wellforge:implement`",
               "Ticking the closing task afterwards does not stale this report",
               "is not offered yet (WF-011)")
    out += forbid(R, P + "commands/eval.md", "nearly all", "substantially done", "--diagnostic", "eval-diagnostic.md",
                  "have **every** task checked", "could never close")
    # promote and orchestrate run the same official eval, so they state the same precondition
    for rel, anchor in (("commands/promote.md", "runs under `/wellforge:eval`'s Step 2 precondition"),
                        ("commands/orchestrate.md", "`/wellforge:eval`'s Step 2 precondition holds first")):
        out += need(R, P + rel, "**official** evaluation", anchor, "every engineering task checked",
                    "single canonical closing task", "`tasks.official_eval_ready`",
                    "a missing, duplicate or ambiguous closing task exempts nothing" if "orchestrate" in rel
                    else "A missing, duplicate or ambiguous closing task exempts nothing")
    # no diagnostic mode anywhere an agent could pick it up
    out += forbid(R, P + "agents/evaluator.md", "diagnostic", "eval-diagnostic.md")
    for rel in ("commands/eval.md", "commands/done.md", "commands/implement.md", "commands/orchestrate.md",
                "commands/promote.md", "skills/rigor-tiers/SKILL.md", "skills/spec-driven/SKILL.md"):
        out += forbid(R, P + rel, "--diagnostic", "eval-diagnostic.md")
    # the incorrect rationale is gone everywhere it was written: an early report CAN close the feature,
    # because forge-state's last_code_change ignores specs/ and .forge/
    for rel in ("PLUGIN-MIGRATIONS.md", "config/workflows/production.json"):
        out += forbid(R, P + rel, "could never close", "could never accept")
    out += forbid(R, "docs/adr/20261205-official-eval-precondition.md", "can never accept what this step makes",
                  "could therefore produce a report that the done gate could never accept",
                  "the report the done gate can never accept is still written")
    out += need(R, "docs/adr/20261205-official-eval-precondition.md", "`last_code_change()` ignores changes under `specs/`",
                "`except: \"closing-task\"`", "deadlocked the standard flow", "A missing, duplicate or ambiguous closing task, or one that fails those checks, exempts nothing",
                "The done gate is unchanged: it needs every task checked, the closing task included")
    out += need(R, P + "PLUGIN-MIGRATIONS.md", "single canonical closing task", "never by position",
                "exempts nothing", "the done gate ignores changes under `specs/`")
    # round 5: the canonical closing-task format is stated where /wellforge:tasks derives it, and the
    # migration says how to bring an existing closing task to it
    out += need(R, P + "commands/tasks.md", "Include the closing task, in exactly this shape", "`refs:` is exactly `all ACs`",
                "confined to **this feature's own** spec directory", "`specs/<id>-<slug>/*`", "no `.forge/runs/*`",
                "refs: all ACs \u2014 deps: T1, T2, T3", "`closing_status: malformed`", "fails closed")
    out += forbid(R, P + "commands/tasks.md", 'Include the closing task: "all gates green')
    out += need(R, P + "skills/spec-driven/SKILL.md", "The last task is the **closing task**", "`refs: all ACs` (exactly)",
                "confined to the feature's own", "`.forge/runs/*`", "`closing_status: malformed`")
    out += need(R, P + "PLUGIN-MIGRATIONS.md", "If your existing closing task does not match", "`closing_reason`",
                "bring it to the canonical format", "`touch:` `specs/<id>-<slug>/*` and nothing else")
    out += need(R, P + "scripts/forge-state.py", "Fix to the", "`refs: all ACs`", "(see /wellforge:tasks)")
    # the definition says the same: production's evaluate stage has the two official preconditions, the
    # first one exempting only the closing task, and each names a real done-gate condition.
    prod = json.loads(R(P + "config/workflows/production.json"))
    ev = [st for st in prod["stages"] if st.get("id") == "evaluate"]
    pre = ev[0].get("preconditions") if ev else None
    want = [{"condition": "every task checked", "for": "official", "except": "closing-task"},
            {"condition": "tasks.md has >0 tasks", "for": "official"}]
    if pre != want:
        out.append(f"production.json: evaluate.preconditions is {pre!r}, want {want!r}")
    note = (ev[0].get("note") if ev else "") or ""
    if "single canonical closing task" not in note or "The done gate itself exempts nothing" not in note:
        out.append("production.json: the evaluate note does not state the closing-task exemption")
    k6 = [d for d in prod.get("decisions", []) if d.get("id") == "K6"]
    k6text = k6[0]["text"] if k6 else ""
    for phrase in ("every engineering task checked", "single canonical closing task", "exempts nothing",
                   "closing task included"):
        if phrase not in k6text:
            out.append(f"production.json: the K6 decision lacks {phrase!r}")
    gate = R(P + "scripts/forge-state.py")
    for c in want:
        if f'"{c["condition"]}"' not in gate:
            out.append(f"forge-state.py: no GATE_CONDITIONS row {c['condition']!r}")
    for field in ("closing", "closing_status", "engineering_unchecked", "official_eval_ready"):
        if f'"{field}"' not in gate:
            out.append(f"forge-state.py: does not expose tasks.{field}")
    return out


# ---------------------------------------------------------------------------------------------
# AC-5.2 - the migration entry lists the behaviour changes (K4, K6) and nothing else.
# ---------------------------------------------------------------------------------------------
def top_migration(R):
    text = R(P + "PLUGIN-MIGRATIONS.md")
    m = re.search(r"^## (\d+\.\d+\.\d+) — workflow as code", text, re.M)
    if not m:
        return None
    rest = text[m.end():]
    e = re.search(r"^## ", rest, re.M)
    return flat(text[m.start():m.end() + (e.start() if e else len(rest))])


def pin_migration(R):
    out = []
    t = top_migration(R)
    versions = re.findall(r"^## (\d+\.\d+\.\d+)", R(P + "PLUGIN-MIGRATIONS.md"), re.M)
    if t is None:
        return ["PLUGIN-MIGRATIONS.md: no 'workflow as code' entry"]
    # The entry was the top one when it shipped; later plugin versions add entries above it (WF-007's
    # 2.80.0), so what stays pinned is that it is listed, and that the entries run newest first.
    as_tuples = [tuple(int(x) for x in v.split(".")) for v in versions]
    if not versions or not any(t.startswith("## " + v) for v in versions):
        out.append("PLUGIN-MIGRATIONS.md: the workflow-as-code entry is not a listed entry")
    elif as_tuples != sorted(as_tuples, reverse=True):
        out.append("PLUGIN-MIGRATIONS.md: the entries are not newest first")
    if "re-runs on the new revision" not in t or "stale" not in t:
        out.append("migration entry: the K4 bullet does not say a fix round re-runs QE on the new revision")
    for k in ("K4", "K6"):
        bullet = re.search(rf"- \*\*[^*]*\({k}\)\.\*\*(.*?)(?=- \*\*|$)", t)
        if not bullet:
            out.append(f"migration entry: no bullet for {k}")
        elif "To keep the old behaviour" not in bullet.group(1) or "Why:" not in bullet.group(1):
            out.append(f"migration entry: {k} needs a reason (Why:) and 'To keep the old behaviour'")
    for k in ("K1", "K2", "K3", "K5", "K7", "K8", "K9"):
        if re.search(rf"\b{k}\b", t):
            out.append(f"migration entry: lists {k}, which is not a behaviour change")
    if re.search(r"\bCVE\b|\bspike\b|\brelax", t, re.I):
        out.append("migration entry: mentions a CVE, spike or relaxation — no enforcement was weakened")
    return out


# ---------------------------------------------------------------------------------------------
# Mutations: each is (path, old, new). `old` must occur, so a mutation cannot be a no-op.
# ---------------------------------------------------------------------------------------------
def mutate(path, old, new):
    text = Repo()(path)
    if old not in text:
        # the prose wraps where it likes: match the phrase across any run of whitespace
        rx = re.compile(r"\s+".join(re.escape(w) for w in old.split()))
        if not rx.search(text):
            raise SystemExit(f"mutation does not apply to {path}: {old[:60]!r} not found")
        return {path: rx.sub(lambda _m: new, text, count=1)}
    return {path: text.replace(old, new, 1)}


FLOOR_OLD = "(the secret scan over the full history — also the\n  no-hardcoded-credentials check)"
CASES = [
    ("K1", pin_k1, "orchestrate lists the CVE audit inside the floor",
     mutate(P + "commands/orchestrate.md", FLOOR_OLD, "(secret scan, no hardcoded creds, critical-CVE audit)")),
    ("K1", pin_k1, "README lists the CVE audit inside the floor",
     mutate("README.md", "(a secret scan over the full git history — also the\nno-hardcoded-credentials check)",
            "(secret scan, no hardcoded creds, critical-CVE audit)")),
    ("K1", pin_k1, "spike stops stopping on the CVE audit",
     mutate(P + "commands/spike.md", "if either trips, STOP and fix", "if either trips, note it")),
    ("K1", pin_k1, "spike no longer blocks in the 'also blocks' bullet",
     mutate(P + "commands/spike.md", "also blocks** on a local critical-CVE audit", "does not block** on a local critical-CVE audit")),
    ("K1", pin_k1, "QE loses the CVE audit row",
     mutate(P + "agents/quality-engineer.md", "the **dependency CVE audit**\n  (a workflow check", "the **dependency audit**\n  (a check")),
    ("K1", pin_k1, "implement's mvp list loses the CVE rule",
     mutate(P + "commands/implement.md", "the dependency CVE audit (a workflow check) and the security floor block,", "and the security floor block,")),
    ("K1", pin_k1, "promote's mvp list loses the CVE rule",
     mutate(P + "commands/promote.md", "the dependency CVE audit (a workflow check) and the **security floor**", "and the **security floor**")),
    ("K1", pin_k1, "rigor-tiers calls the spike audit not a gate again",
     mutate(P + "skills/rigor-tiers/SKILL.md", "stops the spike, but it is not a CI gate.", "stops the spike; local is not a gate.")),
    ("K1", pin_k1, "README spike row says the floor is advisory",
     mutate("README.md", "lint/typecheck/build advisory; secret-scan floor and local CVE audit block", "build + secret-scan floor (advisory)")),
    ("K2", pin_k2, "the tier prose claims smoke tests block at mvp",
     mutate(P + "skills/rigor-tiers/SKILL.md", K2_SENTENCE, "Smoke tests block at `mvp`.")),
    ("K2", pin_k2, "a smoke row reappears",
     mutate(P + "skills/rigor-tiers/SKILL.md", "| Budget key |", "| Smoke tests | | blocking | blocking |\n| Budget key |")),
    ("K3", pin_k3, "the trigger file says spike reviews on a match again",
     mutate(P + "config/security-triggers.yml", "# `mvp` reviews only on a pattern match", "# `mvp` and `spike` review only on a pattern match")),
    ("K3", pin_k3, "implement says spike reviews on a match",
     mutate(P + "commands/implement.md", "`mvp` reviews on a match (a spike feature runs here as\n`mvp`)", "`mvp` and `spike` review on a match")),
    ("K3", pin_k3, "spike.md starts dispatching the reviewer",
     mutate(P + "commands/spike.md", "- Never spawn a subagent", "- Spawn owasp-reviewer on a match; never spawn another subagent")),
    ("K5", pin_k5, "eval.md drops the shared cap",
     mutate(P + "commands/eval.md", "Remediation rounds count against the feature's fix-round cap", "Remediation rounds are free")),
    ("K5", pin_k5, "orchestrate says a separate bounded loop again",
     mutate(P + "commands/orchestrate.md", "the same per-feature fix-round count, re-eval", "same bounded 2-round loop, re-eval")),
    ("K5", pin_k5, "promote caps only QE and eval",
     mutate(P + "commands/promote.md", "one per-feature cap of 2 fix rounds, shared by QE, security and eval", "QE/eval fix loop max 2 rounds")),
    ("K7", pin_k7, "done.md stops saying mvp ignores the verdict",
     mutate(P + "commands/done.md", "does **not** read `verdicts.security`", "reads `verdicts.security`")),
    ("K7", pin_k7, "spec-driven says there is no security verdict at mvp",
     mutate(P + "skills/spec-driven/SKILL.md", "(no eval; the security verdict is not read at mvp, even a FAIL — WF-006 K7)", "(no eval, no security verdict)")),
    ("K7", pin_k7, "rigor-tiers drops the WF-010 pointer",
     mutate(P + "skills/rigor-tiers/SKILL.md", "WF-010 tracks a stricter policy", "no follow-up")),
    ("K4", pin_k4, "orchestrate feature: QE is spawned in a later step than the reviewer",
     mutate(P + "commands/orchestrate.md", "`wellforge:owasp-reviewer` scoped to `scope[]` **and**\n   `wellforge:quality-engineer` with the spec dir in the same message",
            "`wellforge:owasp-reviewer` scoped to `scope[]`, then\n   `wellforge:qe-later` with the spec dir afterwards")),
    ("K4", pin_k4, "orchestrate feature: the eval no longer waits for the review",
     mutate(P + "commands/orchestrate.md", "and once the security review has returned", "")),
    ("K4", pin_k4, "orchestrate mvp: a security step reappears after QE",
     mutate(P + "commands/orchestrate.md", "6. **Record the run** → trace as below with `command: orchestrate`, `rigor: mvp`.",
            "5b. **Security review** → spawn `wellforge:owasp-reviewer` after QE.\n6. **Record the run** → trace as below with `command: orchestrate`, `rigor: mvp`.")),
    ("K4", pin_k4, "implement Step 3b is 'before QE' again",
     mutate(P + "commands/implement.md", "After integration, **alongside** QE (Step 4)", "After integration, **before** QE (Step 4)")),
    ("K4", pin_k4, "implement Step 4 does not hand REV to QE",
     mutate(P + "commands/implement.md", "handed `REV` (the\n  revision from Step 3b) in the same message as Step 3b's reviewer", "(after Step 3b)")),
    ("K4", pin_k4, "promote orders the security review after the eval",
     mutate(P + "commands/promote.md", "**Security review** — in parallel with step 3's QE, on the same `REV`",
            "**Security review** — after the eval, before the close")),
    ("K4", pin_k4, "orchestrate feature: the fix-round re-verification rule is dropped",
     mutate(P + "commands/orchestrate.md", "**Re-verify after a fix round.** A fix round triggered by a QE or security finding moves\n   HEAD, so the verdicts",
            "A fix round triggered by a QE or security finding moves\n   HEAD, so the verdicts")),
    ("K4", pin_k4, "orchestrate mvp: a stale verdict is no longer discarded",
     mutate(P + "commands/orchestrate.md", "a verdict on an older revision is\n   stale and is not the one recorded.", "a verdict on an older revision is\n   fine.")),
    ("K4", pin_k4, "implement Step 4: the security review is not re-run on a fix that touched its scope",
     mutate(P + "commands/implement.md", "plus the security review\n  whenever the fix touched its scope", "plus nothing else")),
    ("K4", pin_k4, "promote step 4: an eval fix round no longer re-runs QE and the security review",
     mutate(P + "commands/promote.md", "re-run QE and the security review on the new\n   revision first", "re-evaluate on the new\n   revision first")),
    ("K4", pin_k4, "rigor-tiers Routing a QE FAIL no longer points at the re-verify rule",
     mutate(P + "skills/rigor-tiers/SKILL.md", "re-verify-after-a-fix-round rule", "fix-round rule")),
    ("K4", pin_k4, "promote: the final REV is no longer the recorded one",
     mutate(P + "commands/promote.md", "hold the FINAL `REV`.\n4. **Eval**", "hold the first `REV`.\n4. **Eval**")),
    ("K4", pin_k4, "the production definition's K4 drops the re-run on a fix round",
     {P + "config/workflows/production.json": Repo()(P + "config/workflows/production.json").replace("re-run on the new revision", "kept", 1)}),
    ("MIG", pin_migration, "the K4 migration bullet drops the fix-round re-run",
     mutate(P + "PLUGIN-MIGRATIONS.md", "re-runs on the new revision", "stays as it was")),
    ("K4", pin_k4, "quality-gates says before QE again",
     mutate(P + "skills/quality-gates/SKILL.md", "in parallel with QE and before the eval, both on one revision", "and before QE")),
    ("K4", pin_k4, "observability drops the revisions field",
     mutate(P + "skills/observability/SKILL.md", '  "revisions": { "qe": "9f2c1ab", "security": "9f2c1ab", "eval": "9f2c1ab" },\n', "")),
    ("K6", pin_k6, "eval.md accepts nearly all tasks again",
     mutate(P + "commands/eval.md", "**every engineering task must be checked**", "all or nearly all tasks checked")),
    ("K6", pin_k6, "eval.md drops the closing-task exemption",
     mutate(P + "commands/eval.md", "except the single canonical closing task", "including every task")),
    ("K6", pin_k6, "eval.md lets a duplicate closing task exempt something",
     mutate(P + "commands/eval.md", "A missing, duplicate or ambiguous closing task exempts nothing", "A duplicate closing task exempts the first one")),
    ("K6", pin_k6, "eval.md identifies the closing task by position",
     mutate(P + "commands/eval.md", "never by position alone", "as the last task")),
    ("K6", pin_k6, "eval.md says the done gate exempts the closing task",
     mutate(P + "commands/eval.md", "The done gate itself still needs every task checked, the closing task included", "The done gate exempts it too")),
    ("K6", pin_k6, "eval.md stops pointing at forge-state's field",
     mutate(P + "commands/eval.md", "`tasks.official_eval_ready`", "the task list")),
    ("K6", pin_k6, "eval.md drops the at-least-one-engineering-task rule",
     mutate(P + "commands/eval.md", "At least one engineering task must exist.", "")),
    ("K6", pin_k6, "eval.md claims specs/ changes stale the report",
     mutate(P + "commands/eval.md", "Ticking the closing task afterwards does not stale this report", "Ticking the closing task afterwards stales this report")),
    ("K6", pin_k6, "promote's eval step drops the precondition",
     mutate(P + "commands/promote.md", "runs under `/wellforge:eval`'s Step 2 precondition", "runs")),
    ("K6", pin_k6, "promote's eval step lets an ambiguous closing task exempt",
     mutate(P + "commands/promote.md", "A missing, duplicate or ambiguous closing task exempts nothing", "")),
    ("K6", pin_k6, "orchestrate's eval step does not state the precondition",
     mutate(P + "commands/orchestrate.md", "`/wellforge:eval`'s\n    Step 2 precondition holds first", "`/wellforge:eval`")),
    ("K6", pin_k6, "orchestrate's eval step lets an ambiguous closing task exempt",
     mutate(P + "commands/orchestrate.md", "a missing,\n    duplicate or ambiguous closing task exempts nothing", "")),
    ("K6", pin_k6, "the production definition loses the closing-task exception",
     {P + "config/workflows/production.json": Repo()(P + "config/workflows/production.json").replace('"except": "closing-task"', '"for": "official"', 1)}),
    ("K6", pin_k6, "the production definition's K6 text drops the exemption",
     {P + "config/workflows/production.json": Repo()(P + "config/workflows/production.json").replace("excluding the single canonical closing task", "excluding nothing", 1)}),
    ("K6", pin_k6, "the production evaluate note drops the exemption",
     {P + "config/workflows/production.json": Repo()(P + "config/workflows/production.json").replace("The done gate itself exempts nothing.", "", 1)}),
    ("K6", pin_k6, "the ADR keeps the wrong rationale",
     mutate("docs/adr/20261205-official-eval-precondition.md", "That reason was wrong:", "That reason could never accept what this step makes, because the report the done gate can never accept is still written. That reason was wrong:")),
    ("K6", pin_k6, "the ADR drops the specs/ staleness correction",
     mutate("docs/adr/20261205-official-eval-precondition.md", "`last_code_change()` ignores changes under `specs/`", "`last_code_change()` sees every change")),
    ("K6", pin_k6, "the migration entry keeps the wrong rationale",
     mutate(P + "PLUGIN-MIGRATIONS.md", "Why: \"nearly all\" let an official report be written", "Why: an earlier report could never close the feature, and \"nearly all\" let an official report be written")),
    ("K6", pin_k6, "the migration entry drops the specs/ correction",
     mutate(P + "PLUGIN-MIGRATIONS.md", "the\n  done gate ignores changes under `specs/`", "the\n  done gate sees them")),
    ("K6", pin_k6, "forge-state stops exposing the closing task",
     {P + "scripts/forge-state.py": Repo()(P + "scripts/forge-state.py").replace('"official_eval_ready"', '"ready"')}),
    ("K6", pin_k6, "eval.md grows a --diagnostic flag",
     mutate(P + "commands/eval.md", "is not offered yet (WF-011).", "is offered with `--diagnostic` (WF-011).")),
    ("K6", pin_k6, "eval.md writes an eval-diagnostic.md",
     mutate(P + "commands/eval.md", "never reads is not offered yet", "never reads goes to eval-diagnostic.md; it is not offered yet")),
    ("K6", pin_k6, "the evaluator gains a diagnostic mode",
     {P + "agents/evaluator.md": Repo()(P + "agents/evaluator.md") + "\nIn diagnostic mode, score without the task precondition.\n"}),
    ("K6", pin_k6, "the production definition drops a precondition",
     {P + "config/workflows/production.json": Repo()(P + "config/workflows/production.json").replace('"condition": "tasks.md has >0 tasks"', '"condition": "tasks.md exists"', 1)}),
    ("K6", pin_k6, "tasks.md states only the phrase again",
     mutate(P + "commands/tasks.md", "Include the closing task, in exactly this shape", "Include the closing task")),
    ("K6", pin_k6, "tasks.md drops the refs rule",
     mutate(P + "commands/tasks.md", "`refs:` is exactly `all ACs`", "`refs:` names the ACs")),
    ("K6", pin_k6, "tasks.md drops the spec-dir confinement",
     mutate(P + "commands/tasks.md", "confined to **this feature's own** spec directory", "wherever the task works")),
    ("K6", pin_k6, "tasks.md drops the fail-closed explanation",
     mutate(P + "commands/tasks.md", "`closing_status: malformed`", "an error")),
    ("K6", pin_k6, "the spec-driven format block loses the closing task rule",
     mutate(P + "skills/spec-driven/SKILL.md", "The last task is the **closing task**", "The last task")),
    ("K6", pin_k6, "the migration entry drops the how-to-fix guidance",
     mutate(P + "PLUGIN-MIGRATIONS.md", "If your existing closing task does not match", "If you like")),
    ("K6", pin_k6, "forge-state's closing_reason stops pointing at the format",
     {P + "scripts/forge-state.py": Repo()(P + "scripts/forge-state.py").replace("(see /wellforge:tasks)", "")}),
    ("K6", pin_k6, "the WF-011 pointer is dropped",
     mutate(P + "commands/eval.md", "(WF-011)", "(someday)")),
    ("MIG", pin_migration, "the entry loses K6",
     mutate(P + "PLUGIN-MIGRATIONS.md", "- **`/wellforge:eval` precondition (K6).**", "- **`/wellforge:eval` precondition.**")),
    ("MIG", pin_migration, "the entry loses the way to keep the old behaviour",
     mutate(P + "PLUGIN-MIGRATIONS.md", "**To keep the old behaviour:**", "**Why not:**")),
    ("MIG", pin_migration, "the entry lists a wording-only decision (K5)",
     mutate(P + "PLUGIN-MIGRATIONS.md", "- **Security review order (K4).**", "- **Eval cap (K5).** Wording.\n- **Security review order (K4).**")),
    ("MIG", pin_migration, "the entry claims a CVE relaxation",
     mutate(P + "PLUGIN-MIGRATIONS.md", "every blocking check still\nblocks.", "the CVE audit is advisory now.")),
    ("K9", pin_k9, "orchestrate drops the goal-type gates",
     mutate(P + "commands/orchestrate.md", "refactor +1 (the mini-plan)", "refactor +0")),
    ("K9", pin_k9, "the catalogue drops the refactor gate",
     {P + "config/workflows/catalogue.json": json.dumps(
         {**json.loads(Repo()(P + "config/workflows/catalogue.json")),
          "goal_types": [{"id": "refactor", "extra_human_gates": []}]})}),
]

CASES.append(("K10", pin_k10, "the native pipeline drops its terminal rule",
              mutate(P + "commands/orchestrate.md", "Report follow-ups as suggestions only",
                     "Offer to implement follow-ups")))
PINS = {"K1": pin_k1, "K2": pin_k2, "K3": pin_k3, "K4": pin_k4, "K5": pin_k5, "K6": pin_k6, "K7": pin_k7, "K9": pin_k9, "K10": pin_k10,
        "MIG": pin_migration}


def main():
    base = Repo()
    for name, pin in PINS.items():
        check(f"{name}: the repository passes its pin", pin(base), [])
    for name, pin, desc, overlay in CASES:
        problems = pin(Repo(overlay))
        check(f"{name}: a mutated copy fails ({desc})", bool(problems), True)
    for name in PINS:  # every pin is proven by at least one mutation
        check(f"{name}: has a mutation", any(c[0] == name for c in CASES), True)
    print(f"workflow-prose: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
