"""Lifecycles as data (AC-3.2 - AC-3.5): one transition table and the closed reason sets per
entity. Nothing here touches the database; `check()` is the single gate every state change
goes through, and the tests enumerate every (from, to) pair against these tables.

An entity moves only along a row of its table; anything else is `invalid_transition` and
changes nothing. A reason is required exactly where the target state has a closed reason set
(`recovery_required`, `needs_human`, `abandoned`, `lost`) and must be a member of it - the
reason is part of the transition, never free text on another state.

Two facts per attempt are never merged (WF-005): `executions.harness_state` comes only from an
ingested adapter-sourced `session_ended`; the attempt states below are the caller's outcome or
reconciliation's finding. This module has no notion of the former.
"""
from __future__ import annotations

from .errors import StoreError

ENTITIES = ("run", "task", "attempt")

STATES = {
    "run": ("open", "recovery_required", "needs_human", "closed"),
    "task": ("pending", "claimed", "running", "succeeded", "failed", "cancelled",
             "recovery_required", "needs_human", "ready"),
    "attempt": ("claimed", "running", "succeeded", "failed", "cancelled", "abandoned", "lost"),
}

INITIAL = {"run": "open", "task": "pending", "attempt": "claimed"}

# Terminal = no row leaves it. A terminal attempt is never reopened. A terminal task is final in
# WF-007; schema v3 (WF-009) adds the one exception, `failed -> ready` by `requeue` under the
# retry policy, which creates no attempt (the next `claim` does) and never touches a terminal one.
TERMINAL = {
    "run": frozenset({"closed"}),
    "task": frozenset({"succeeded", "failed", "cancelled"}),
    "attempt": frozenset({"succeeded", "failed", "cancelled", "abandoned", "lost"}),
}

# Reconciliation precedes execution (AC-4.3, AC-6.4, AC-6.6; fix round 2): a task becomes `ready`
# and a run becomes `open` again only after reconciliation - a task by `recover`, or from
# `needs_human` by a `resolve` that explicitly addresses every outstanding uncertainty (the open
# attempt) and effect intent. From `recovery_required` a human can only TERMINATE (task ->
# failed|cancelled, run -> closed): an administrative end that neither implies the worker has
# stopped nor reconciles any effect. There is no `recovery_required -> ready|open` by a person.
# (from, to) -> the operation that performs it (documentation for readers and error detail).
TRANSITIONS = {
    "run": {
        ("open", "closed"): "close_run",
        ("open", "recovery_required"): "recover",
        ("recovery_required", "needs_human"): "recover",
        ("recovery_required", "closed"): "resolve",
        ("needs_human", "open"): "resolve",
        ("needs_human", "closed"): "resolve",
        # schema v3 (WF-009): reconciliation done and every obligation settled; never `resolve`
        ("recovery_required", "open"): "reopen_run",
    },
    "task": {
        ("pending", "claimed"): "claim",
        ("pending", "cancelled"): "resolve|cancel_queued",  # a never-started task: a run close or a queued cancel
        ("ready", "claimed"): "claim",
        ("claimed", "running"): "bind_execution",
        ("running", "succeeded"): "complete",
        ("running", "failed"): "complete",
        ("running", "cancelled"): "complete",
        ("claimed", "recovery_required"): "renew|recover",
        ("running", "recovery_required"): "renew|recover",
        ("recovery_required", "ready"): "recover",
        ("recovery_required", "needs_human"): "recover",
        ("recovery_required", "failed"): "resolve",
        ("recovery_required", "cancelled"): "resolve",
        ("needs_human", "ready"): "resolve",
        ("needs_human", "failed"): "resolve",
        ("needs_human", "cancelled"): "resolve",
        # schema v3 (WF-009): a policy-controlled re-queue (the next `claim` makes the new attempt) and
        # the cancel of a queued task
        ("failed", "ready"): "requeue",
        ("ready", "cancelled"): "cancel_queued",
    },
    "attempt": {
        ("claimed", "running"): "bind_execution",
        ("running", "succeeded"): "complete",
        ("running", "failed"): "complete",
        ("running", "cancelled"): "complete",
        ("claimed", "abandoned"): "recover",
        ("running", "abandoned"): "recover",
        ("claimed", "lost"): "recover",
        ("running", "lost"): "recover",
    },
}

# Leases (AC-4.1): the default duration is 15 minutes; the heartbeat interval is the runner's
# business (recommended: one third of the duration) - the store schedules nothing. The upper
# bound only keeps a typo from becoming a timestamp the calendar cannot hold.
DEFAULT_LEASE_S = 900
MAX_LEASE_S = 86400


def lease_active(task, now):
    """Plan 19 A3, the one rule for "is this task's lease in force": every reader (the recovery scan, the commit of
    a transition, an observation's authority, `resolve`) asks this and no other. `task` carries `state`,
    `lease_holder`, `lease_token`, `lease_expires_at`; `now` is read in the caller's own transaction.

    * a lease without an expiration is ACTIVE - it never lapses by itself;
    * a lease with some but not all of its evidence (holder, token, expiry) is ACTIVE: evidence that is
      missing or incomplete never authorizes reassignment;
    * a `claimed`/`running` task with no lease evidence at all is ACTIVE for the same reason; any other state with
      none (a task a recovery pass made ready, a person's decision) holds no lease;
    * otherwise the lease is active until `expires_at` (timestamps are fixed-width UTC, so strings compare)."""
    holder, token, expires = task["lease_holder"], task["lease_token"], task["lease_expires_at"]
    if holder is None and token is None and expires is None:
        return task["state"] in ("claimed", "running")
    if holder is None or token is None or expires is None:
        return True
    return now < expires


# What the caller may complete an attempt with: the caller's task outcome (never harness_state).
COMPLETE_OUTCOMES = ("succeeded", "failed", "cancelled")

# What a run may be closed with: the v3 trace vocabulary.
RUN_RESULTS = ("completed", "escalated", "partial")
# An ADMINISTRATIVE close (a person ending a run waiting in recovery_required / needs_human) never
# records `completed`: nothing was reconciled, so it cannot claim the work was done (AC-6.8).
ADMIN_CLOSE_RESULTS = ("escalated", "partial")

# Closed reason sets, per (entity, target state). A target absent from this table takes no reason.
RECOVERY_REASONS = frozenset({
    "lease_expired", "execution_unresolved", "effect_unresolved",
    "plan_missing", "plan_corrupted", "plan_unsupported", "plan_mismatch", "crash_detected",
    "resource_unreconciled",
})
NEEDS_HUMAN_REASONS = frozenset({
    "effect_outcome_unknown", "execution_status_unknown", "resource_unreconciled",
    "plan_missing", "plan_corrupted", "plan_unsupported", "plan_mismatch",
})
REASONS = {
    ("run", "recovery_required"): RECOVERY_REASONS,
    ("run", "needs_human"): NEEDS_HUMAN_REASONS,
    ("task", "recovery_required"): RECOVERY_REASONS,
    ("task", "needs_human"): NEEDS_HUMAN_REASONS,
    # reconciliation's findings about an attempt; recovery records the evidence beside them
    ("attempt", "abandoned"): frozenset({"session_ended_without_outcome"}),
    ("attempt", "lost"): frozenset({"session_not_found", "execution_unobservable"}),
}

# A reason that belongs to one transition rather than to every move into the target state: a
# `pending` task abandoned by an administrative run close (AC-6.8). (entity, from, to) -> reasons.
# Every other move into `cancelled` takes none.
TRANSITION_REASONS = {
    ("task", "pending", "cancelled"): frozenset({"abandoned_unstarted"}),
    # schema v3 (WF-009): each new move carries its own reason, so no other operation can make it
    ("task", "failed", "ready"): frozenset({"retry"}),
    ("task", "ready", "cancelled"): frozenset({"cancelled_queued"}),
    ("run", "recovery_required", "open"): frozenset({"reconciled"}),
}

# ── managed-resource obligations (schema v2, plan.md 7.2) ────────────────────────────────────
# Kept apart from ENTITIES: an obligation is not moved by a caller's decision; only a registered
# inspector's finding moves it (obligations.py maps finding -> target), and the database re-checks.
OB_STATES = ("open", "held", "unknown", "quarantined", "released", "never_created", "retired", "unused")
# `unused` (plan 19 C2) is a tombstone's own terminal state: the name reservation was never acquired and cannot
# materialize through an outstanding operation. It is not `removed`/`released` (nothing existed to remove).
OB_TERMINAL = frozenset({"released", "never_created", "retired", "unused"})
# blocking = the resource may still exist and nobody verified it gone (kind != tombstone);
# `quarantined` is contained and every tombstone is non-blocking, non-terminal.
OB_BLOCKING = frozenset({"open", "held", "unknown"})
OB_TRANSITIONS = {
    "open": ("held", "unknown", "quarantined", "released", "never_created", "retired", "unused"),
    "held": ("unknown", "released", "retired"),
    "unknown": ("held", "quarantined", "released", "never_created", "retired", "unused"),
    "quarantined": ("unknown", "released", "never_created", "retired"),
}
OB_KINDS = ("volume", "container", "network", "tombstone", "host_process_group")


def ob_check(frm, to):
    """`invalid_transition` unless frm -> to is a row of the obligation table (every same-state
    update, and every move out of a terminal state, is refused)."""
    if to not in OB_TRANSITIONS.get(frm, ()):
        raise StoreError("invalid_transition", "obligation cannot move from %s to %s" % (frm, to),
                         {"entity": "obligation", "from": frm, "to": to})
    return None


# Trace facts a run records (v3 export reads them back); closed so a typo is refused.
FACT_KINDS = ("verdict", "fix_round", "extension", "eval_attempt", "agent", "revision",
              "lifecycle", "drift_event", "env_fault",
              # schema v3 (WF-009): the runner's per-attempt and cancel/delivery/approval record
              "attempt_summary", "cancel_requested", "termination_verified", "reconciled",
              "delivery", "approval", "refusal")

# ── schema v3 (WF-009, plan 3) ──────────────────────────────
# Node journal entries: what happens on the node outside any run (a submit refused before a run
# exists, scheduler ownership, node events). Closed so a typo is refused.
NODE_KINDS = ("refusal", "ownership", "node")
TASK_KINDS = ("harness", "gate", "approval", "close")
EDGE_KINDS = ("start", "completion")
APPROVAL_STATES = ("pending", "granted", "rejected", "stale")
APPROVAL_DECISIONS = ("granted", "rejected")
DELIVERY_OUTCOMES = ("pending", "accepted", "incomplete", "rejected", "discarded")
USAGE_SCOPES = ("main", "subagent", "unknown")
COST_KINDS = ("estimate", "actual")
CAP_KINDS = ("strict", "soft")
PROFILES = ("full", "native")
RISKS = ("low", "standard", "critical")
MAX_ATTEMPTS = (1, 3)       # task_specs.max_attempts bounds; default 2
DEFAULT_MAX_ATTEMPTS = 2
MAX_REMEDIATION = (0, 2)    # budgets.max_remediation bounds; default 1


def is_terminal(entity, state):
    return state in TERMINAL[entity]


def allowed(entity, frm, to):
    return (frm, to) in TRANSITIONS[entity]


def check(entity, frm, to, reason=None, *, ref=None):
    """Raise `invalid_transition` unless frm -> to is a row of the entity's table and the
    reason is exactly what the target state requires. Returns None when the move is legal."""
    detail = {"entity": entity, "from": frm, "to": to}
    if ref:
        detail["id"] = ref
    if frm not in STATES[entity] or to not in STATES[entity]:
        raise StoreError("invalid_transition",
                         "%s has no state %r" % (entity, frm if frm not in STATES[entity] else to),
                         detail)
    if not allowed(entity, frm, to):
        raise StoreError("invalid_transition",
                         "%s cannot move from %s to %s" % (entity, frm, to), detail)
    want = TRANSITION_REASONS.get((entity, frm, to))
    if want is None:
        want = REASONS.get((entity, to))
    if want is None:
        if reason is not None:
            raise StoreError("invalid_transition",
                             "%s -> %s takes no reason" % (entity, to), dict(detail, reason=reason))
    elif reason not in want:
        raise StoreError("invalid_transition",
                         "%s -> %s needs a reason from %s (got %r)"
                         % (entity, to, sorted(want), reason), dict(detail, reason=reason))
    return None
