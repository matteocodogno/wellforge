#!/usr/bin/env python3
"""Prose pins for the settled workflow conflicts (WF-006, AC-5.1, AC-5.2).

The maintainer decided each prose conflict once (specs/20261205-workflow-as-code, "Open
questions"). The definitions encode the answer; this suite keeps the PROSE from drifting back,
one pin per decision (K1, K2, K3, K5, K7, K9; K4 and K6 follow with their behaviour changes).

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
# Mutations: each is (path, old, new). `old` must occur, so a mutation cannot be a no-op.
# ---------------------------------------------------------------------------------------------
def mutate(path, old, new):
    text = Repo()(path)
    if old not in text:
        raise SystemExit(f"mutation does not apply to {path}: {old[:60]!r} not found")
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
    ("K9", pin_k9, "orchestrate drops the goal-type gates",
     mutate(P + "commands/orchestrate.md", "refactor +1 (the mini-plan)", "refactor +0")),
    ("K9", pin_k9, "the catalogue drops the refactor gate",
     {P + "config/workflows/catalogue.json": json.dumps(
         {**json.loads(Repo()(P + "config/workflows/catalogue.json")),
          "goal_types": [{"id": "refactor", "extra_human_gates": []}]})}),
]

PINS = {"K1": pin_k1, "K2": pin_k2, "K3": pin_k3, "K5": pin_k5, "K7": pin_k7, "K9": pin_k9}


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
