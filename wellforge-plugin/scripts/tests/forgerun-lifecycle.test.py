#!/usr/bin/env python3
"""forgerun lifecycles: run, task and attempt transition tables and closed reason sets.

Covers AC-3.2, AC-3.3, AC-3.4, AC-3.5. The expected tables below are written out by hand from
plan.md "Lifecycles" - deliberately not derived from lifecycle.py - and every (from, to) pair of
every entity is asserted allowed or refused against them.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-lifecycle.test.py
"""
import itertools
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import lifecycle  # noqa: E402
from forgerun.errors import StoreError  # noqa: E402

C = T.Checker("forgerun-lifecycle")

EXPECT_STATES = {
    "run": {"open", "recovery_required", "needs_human", "closed"},
    "task": {"pending", "claimed", "running", "succeeded", "failed", "cancelled",
             "recovery_required", "needs_human", "ready"},
    "attempt": {"claimed", "running", "succeeded", "failed", "cancelled", "abandoned", "lost"},
}
EXPECT_ALLOWED = {
    "run": {("open", "closed"), ("open", "recovery_required"),
            ("recovery_required", "needs_human"), ("recovery_required", "closed"),
            ("needs_human", "open"), ("needs_human", "closed"),
            ("recovery_required", "open")},  # schema v3 (WF-009): reopen_run, never resolve
    "task": {("pending", "claimed"), ("pending", "cancelled"), ("ready", "claimed"), ("claimed", "running"),
             ("running", "succeeded"), ("running", "failed"), ("running", "cancelled"),
             ("claimed", "recovery_required"), ("running", "recovery_required"),
             ("recovery_required", "ready"), ("recovery_required", "needs_human"),
             ("recovery_required", "failed"), ("recovery_required", "cancelled"),
             ("needs_human", "ready"), ("needs_human", "failed"), ("needs_human", "cancelled"),
             ("failed", "ready"), ("ready", "cancelled")},  # schema v3 (WF-009): requeue, cancel_queued
    "attempt": {("claimed", "running"), ("running", "succeeded"), ("running", "failed"),
                ("running", "cancelled"), ("claimed", "abandoned"), ("running", "abandoned"),
                ("claimed", "lost"), ("running", "lost")},
}
EXPECT_TERMINAL = {
    "run": {"closed"},
    "task": {"succeeded", "failed", "cancelled"},
    "attempt": {"succeeded", "failed", "cancelled", "abandoned", "lost"},
}
EXPECT_REASONS = {
    ("run", "recovery_required"), ("run", "needs_human"),
    ("task", "recovery_required"), ("task", "needs_human"),
    ("attempt", "abandoned"), ("attempt", "lost"),
}
RECOVERY = {"lease_expired", "execution_unresolved", "effect_unresolved", "plan_missing",
            "plan_corrupted", "plan_unsupported", "plan_mismatch", "crash_detected", "resource_unreconciled"}
NEEDS_HUMAN = {"effect_outcome_unknown", "execution_status_unknown", "plan_missing",
               "plan_corrupted", "plan_unsupported", "plan_mismatch", "resource_unreconciled"}


# a reason that belongs to ONE transition, not to every move into the target state (AC-6.8)
EXPECT_TRANSITION_REASONS = {("task", "pending", "cancelled"): {"abandoned_unstarted"},
                             # schema v3 (WF-009): each new move carries its own reason
                             ("task", "failed", "ready"): {"retry"}, ("task", "ready", "cancelled"): {"cancelled_queued"},
                             ("run", "recovery_required", "open"): {"reconciled"}}
# the one row that leaves a terminal state: a policy-controlled re-queue (WF-009), which creates no attempt
EXPECT_TERMINAL_EXITS = {"run": [], "task": [("failed", "ready")], "attempt": []}


def refused(entity, frm, to, reason=None):
    try:
        lifecycle.check(entity, frm, to, reason)
    except StoreError as e:
        return e.code
    return None


def a_reason(entity, to, frm=None):
    r = EXPECT_TRANSITION_REASONS.get((entity, frm, to)) or lifecycle.REASONS.get((entity, to))
    return sorted(r)[0] if r else None


C.check("the three entities", set(lifecycle.ENTITIES), {"run", "task", "attempt"})
for ent in lifecycle.ENTITIES:
    C.check("%s states are the closed set" % ent, set(lifecycle.STATES[ent]), EXPECT_STATES[ent])
    C.check("%s starts in its initial state" % ent, lifecycle.INITIAL[ent],
            {"run": "open", "task": "pending", "attempt": "claimed"}[ent])
    C.check("%s terminal set" % ent, set(lifecycle.TERMINAL[ent]), EXPECT_TERMINAL[ent])

# ── every (from, to) pair, every entity ──────────────────────────────────────────────
for ent in lifecycle.ENTITIES:
    pairs = list(itertools.product(sorted(EXPECT_STATES[ent]), repeat=2))
    bad_allowed, bad_refused = [], []
    for frm, to in pairs:
        want = (frm, to) in EXPECT_ALLOWED[ent]
        if lifecycle.allowed(ent, frm, to) != want:
            bad_allowed.append((frm, to))
        got = refused(ent, frm, to, a_reason(ent, to, frm))
        if want and got is not None:
            bad_refused.append((frm, to, "legal pair refused: %s" % got))
        if not want and got != "invalid_transition":
            bad_refused.append((frm, to, "illegal pair gave %r" % got))
    C.check("%s: allowed() matches the table on all %d pairs" % (ent, len(pairs)), bad_allowed, [])
    C.check("%s: check() allows exactly the table's pairs" % ent, bad_refused, [])
    C.check("%s: no transition table row outside the state set" % ent,
            [p for p in lifecycle.TRANSITIONS[ent]
             if p[0] not in EXPECT_STATES[ent] or p[1] not in EXPECT_STATES[ent]], [])
    # terminal states have no way out (AC-3.2 / AC-3.5: attempts never leave a terminal state)
    C.check("%s: no row leaves a terminal state but the requeue" % ent,
            sorted(p for p in lifecycle.TRANSITIONS[ent] if p[0] in EXPECT_TERMINAL[ent]), EXPECT_TERMINAL_EXITS[ent])
    # every non-initial state is reachable from the initial state
    seen, todo = {lifecycle.INITIAL[ent]}, [lifecycle.INITIAL[ent]]
    while todo:
        cur = todo.pop()
        for frm, to in EXPECT_ALLOWED[ent]:
            if frm == cur and to not in seen:
                seen.add(to)
                todo.append(to)
    C.check("%s: every state is reachable from the initial state" % ent, seen, EXPECT_STATES[ent])

C.check("a terminal task cannot move to running (no retry in WF-007)",
        refused("task", "failed", "running"), "invalid_transition")
C.check("a terminal task cannot be re-claimed", refused("task", "failed", "claimed"), "invalid_transition")
C.check("a failed task is made ready only with the requeue reason", (refused("task", "failed", "ready"),
        refused("task", "failed", "ready", "retry"), lifecycle.TRANSITIONS["task"][("failed", "ready")]),
        ("invalid_transition", None, "requeue"))
C.check("a terminal attempt cannot be reopened",
        refused("attempt", "failed", "running"), "invalid_transition")
C.check("a lost attempt stays lost", refused("attempt", "lost", "abandoned", "session_ended_without_outcome"),
        "invalid_transition")
C.check("ready is entered only from recovery, a human decision or the requeue",
        sorted(f for f, t in EXPECT_ALLOWED["task"] if t == "ready"), ["failed", "needs_human", "recovery_required"])
C.check("a new attempt (claim) starts only from pending or ready",
        sorted(f for f, t in EXPECT_ALLOWED["task"] if t == "claimed"), ["pending", "ready"])
C.check("an unknown state is refused", refused("task", "bogus", "ready"), "invalid_transition")
C.check("an unknown target is refused", refused("run", "open", "bogus"), "invalid_transition")

# ── closed reason sets (AC-3.3) ──────────────────────────────────────────────────────
C.check("reasons exist exactly for recovery_required, needs_human, abandoned, lost",
        set(lifecycle.REASONS), EXPECT_REASONS)
C.check("task recovery_required reasons", set(lifecycle.REASONS[("task", "recovery_required")]), RECOVERY)
C.check("task needs_human reasons", set(lifecycle.REASONS[("task", "needs_human")]), NEEDS_HUMAN)
C.check("run recovery_required reasons", set(lifecycle.REASONS[("run", "recovery_required")]), RECOVERY)
C.check("run needs_human reasons", set(lifecycle.REASONS[("run", "needs_human")]), NEEDS_HUMAN)
for (ent, to), reasons in sorted(lifecycle.REASONS.items()):
    frm = next(f for f, t in sorted(EXPECT_ALLOWED[ent]) if t == to)
    for r in sorted(reasons):
        C.check("%s %s->%s accepts reason %s" % (ent, frm, to, r), refused(ent, frm, to, r), None)
    C.check("%s %s->%s without a reason is refused" % (ent, frm, to), refused(ent, frm, to), "invalid_transition")
    C.check("%s %s->%s with a free-text reason is refused" % (ent, frm, to),
            refused(ent, frm, to, "because I said so"), "invalid_transition")
    for r in [r for r in sorted(RECOVERY | NEEDS_HUMAN) if r not in reasons][:1]:
        C.check("%s %s->%s refuses %s from the other set" % (ent, frm, to, r),
                refused(ent, frm, to, r), "invalid_transition")
C.check("a reason on a target that takes none is refused",
        refused("task", "pending", "claimed", "lease_expired"), "invalid_transition")
C.check("a run closes without a reason", refused("run", "open", "closed"), None)
# AC-6.8: abandoning a never-started task is its own transition with its own closed reason
C.check("per-transition reasons are data: pending -> cancelled and the three v3 moves",
        {k: set(v) for k, v in lifecycle.TRANSITION_REASONS.items()}, EXPECT_TRANSITION_REASONS)
C.check("pending -> cancelled with abandoned_unstarted is legal",
        refused("task", "pending", "cancelled", "abandoned_unstarted"), None)
C.check("pending -> cancelled without its reason is refused",
        refused("task", "pending", "cancelled"), "invalid_transition")
C.check("pending -> cancelled with another reason is refused",
        refused("task", "pending", "cancelled", "lease_expired"), "invalid_transition")
C.check("the reason is not a free pass: running -> cancelled and recovery_required -> cancelled take none",
        (refused("task", "running", "cancelled"), refused("task", "recovery_required", "cancelled"),
         refused("task", "running", "cancelled", "abandoned_unstarted"),
         refused("task", "recovery_required", "cancelled", "abandoned_unstarted")),
        (None, None, "invalid_transition", "invalid_transition"))
C.check("only a task that never started is abandoned: no other state reaches cancelled by abandonment",
        sorted(f for (f, t), op in lifecycle.TRANSITIONS["task"].items()
               if t == "cancelled" and "resolve" in op.split("|") and (("task", f, t) in lifecycle.TRANSITION_REASONS)),
        ["pending"])
C.check("an administrative run close is escalated or partial, never completed",
        list(lifecycle.ADMIN_CLOSE_RESULTS), ["escalated", "partial"])
C.check("the exits of recovery_required and needs_human are transitions, not annotations",
        sorted(t for f, t in EXPECT_ALLOWED["task"] if f in ("recovery_required", "needs_human")),
        ["cancelled", "cancelled", "failed", "failed", "needs_human", "ready", "ready"])
C.check("recovery_required is left by recovery (ready, needs_human) or a person ending it (failed, cancelled)",
        {t: lifecycle.TRANSITIONS["task"][("recovery_required", t)]
         for f, t in EXPECT_ALLOWED["task"] if f == "recovery_required"},
        {"ready": "recover", "needs_human": "recover", "failed": "resolve", "cancelled": "resolve"})
C.check("a run leaves recovery_required by recovery (needs_human), reopen_run after reconciliation (open) or a "
        "person ending it (closed); it leaves needs_human only by a person",
        {(f, t): lifecycle.TRANSITIONS["run"][(f, t)] for f, t in EXPECT_ALLOWED["run"]
         if f in ("recovery_required", "needs_human")},
        {("recovery_required", "needs_human"): "recover", ("recovery_required", "closed"): "resolve",
         ("recovery_required", "open"): "reopen_run",
         ("needs_human", "open"): "resolve", ("needs_human", "closed"): "resolve"})

# ── reconciliation precedes execution: no direct human bypass (fix round 2; AC-4.3, AC-6.4, AC-6.6) ──
C.check("a person cannot make a recovery_required task ready (only recover can)",
        (refused("task", "recovery_required", "ready"), lifecycle.allowed("task", "recovery_required", "ready"),
         lifecycle.TRANSITIONS["task"][("recovery_required", "ready")]),
        (None, True, "recover"))
C.check("the table gives a person no row from recovery_required into an execution-eligible state",
        sorted(t for (f, t), op in lifecycle.TRANSITIONS["task"].items()
               if f == "recovery_required" and t in ("ready", "claimed") and "resolve" in op), [])
C.check("a recovery_required run is reopened only by reopen_run, with its reason (never by resolve)",
        (lifecycle.allowed("run", "recovery_required", "open"),
         refused("run", "recovery_required", "open"), refused("run", "recovery_required", "open", "reconciled"),
         lifecycle.TRANSITIONS["run"][("recovery_required", "open")]),
        (True, "invalid_transition", None, "reopen_run"))
C.check("a run is reopened from needs_human by a person, from recovery_required by reopen_run only",
        sorted((f, op) for (f, t), op in lifecycle.TRANSITIONS["run"].items() if t == "open" and f != "open"),
        [("needs_human", "resolve"), ("recovery_required", "reopen_run")])
C.check("a task is made ready by recover, by a person from needs_human, or by the requeue from failed",
        sorted((f, op) for (f, t), op in lifecycle.TRANSITIONS["task"].items() if t == "ready"),
        [("failed", "requeue"), ("needs_human", "resolve"), ("recovery_required", "recover")])
C.check("a person's exits from recovery_required end the entity: failed, cancelled, closed",
        sorted(t for (f, t), op in lifecycle.TRANSITIONS["task"].items()
               if f == "recovery_required" and op == "resolve")
        + sorted(t for (f, t), op in lifecycle.TRANSITIONS["run"].items()
                 if f == "recovery_required" and op == "resolve"),
        ["cancelled", "failed", "closed"])

# ── an attempt state is the caller's / reconciliation's, never a harness terminal (AC-3.4) ──
C.true("no attempt or task state is named after the harness",
       not [s for ent in lifecycle.ENTITIES for s in lifecycle.STATES[ent] if "harness" in s or "session" in s])
C.check("run results are the v3 vocabulary", list(lifecycle.RUN_RESULTS), ["completed", "escalated", "partial"])
C.check("trace fact kinds", list(lifecycle.FACT_KINDS),
        ["verdict", "fix_round", "extension", "eval_attempt", "agent", "revision", "lifecycle",
         "drift_event", "env_fault", "attempt_summary", "cancel_requested", "termination_verified", "reconciled",
         "delivery", "approval", "refusal"])
try:
    lifecycle.check("task", "failed", "ready")
except StoreError as e:
    C.check("detail carries entity/from/to", (e.detail["entity"], e.detail["from"], e.detail["to"]),
            ("task", "failed", "ready"))

C.done()
