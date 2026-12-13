"""Replay: the journal is the history, the materialized tables are its projection (AC-7.1).

`rebuild()` re-applies a run's journal (with the stored plans and the runtime events) to an empty
in-memory database that has the same schema, event by event in journal order, and returns the
rows it ends with. `verify()` compares those rows with the store's own, table by table and row by
row (runs, tasks, attempts, executions, effects, requests) and names every difference column by
column. Nothing here writes to the store: there is no "repair", only a report and a rebuilt copy.

Every journal event type the package writes has a handler in `HANDLERS`; a type with no handler
is a reported problem (`unreplayable_event`), never skipped. A handler changes exactly the rows
its event names and refuses to run when the row is not in the state the event says it left
(`UPDATE ... WHERE state = <from>` must touch exactly one row): a journal that disagrees with
itself surfaces as `event_not_applicable`, not as a quiet difference. The handlers read the
event and nothing else - no clock, no random id, no row the store wrote - so the same journal
always rebuilds the same rows.

`plans` and `runtime_events` are sources, like the journal: they are append-only and not
rebuilt. Replay checks them against the events that explain them (a plan against its
`plan.stored` event; a runtime event against its `execution.event` and its fingerprint).
"""
from __future__ import annotations

import contextlib
import json
import sqlite3

from . import canonical, lifecycle, migrations

V1_MATERIALIZED = ("runs", "tasks", "attempts", "executions", "effects", "requests")
# schema v2 (WF-008): replayed and compared like the others, but a table with no rows is left out of
# the result, so a store that never opened an obligation replays to exactly the v1 shape (AC-13.7)
V2_MATERIALIZED = ("resource_obligations", "attempt_bindings", "attempt_seals", "runtime_retirements",
                   "credential_exposures")
# schema v3 (WF-009): the same rule - an empty v3 table is left out, so a store that never used one replays as before
V3_MATERIALIZED = ("run_requests", "task_specs", "task_edges", "approvals", "budgets", "attempt_deadlines",
                   "usage_snapshots", "deliveries", "run_heads", "node_journal")
# schema v4 (WF-008C A1): the same rule
V4_MATERIALIZED = ("attempt_authorizations",)
MATERIALIZED = V1_MATERIALIZED + V2_MATERIALIZED + V3_MATERIALIZED + V4_MATERIALIZED
PK = {"run_requests": "run_id", "task_specs": "task_id", "task_edges": "edge_id", "approvals": "approval_id",
      "budgets": "run_id", "attempt_deadlines": "attempt_id", "usage_snapshots": "snapshot_id",
      "deliveries": "delivery_id", "run_heads": "run_id", "node_journal": "entry_id",
      "runs": "run_id", "tasks": "task_id", "attempts": "attempt_id", "executions": "execution_id",
      "effects": "effect_id", "requests": "request_id", "resource_obligations": "obligation_id",
      "attempt_bindings": "attempt_id", "attempt_seals": "attempt_id", "runtime_retirements": "runtime_id",
      "credential_exposures": "exposure_id", "attempt_authorizations": "attempt_id"}


class _NotApplicable(Exception):
    """The event does not fit the state the earlier events produced."""


# ── the empty database: the store's own schema, in memory ───────────────────────────────────
def _empty():
    m = sqlite3.connect(":memory:", isolation_level=None)
    for _version, steps in migrations.MIGRATIONS:
        for step in steps:
            # a callable step writes `meta`, which is not state; a Guard (trigger) protects LIVE
            # writers - replay rebuilds history that was already validated, from the tables alone
            if isinstance(step, str) and not isinstance(step, migrations.Guard):
                m.execute(step)
    return m


@contextlib.contextmanager
def _snapshot(conn):
    """Everything inside reads one consistent snapshot: the caller's transaction when it has
    one, else a read transaction of our own."""
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN")
    try:
        yield
    finally:
        if conn.in_transaction:
            conn.execute("COMMIT")


def _dicts(cur):
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


# ── what a replay starts from ───────────────────────────────────────────────────────────────
def load(conn, run_id=None, upto=None, with_plans=True):
    """The journal (all of it, or one run's, up to journal id `upto`), the runtime events those
    journal rows explain, and the stored plans' metadata - read inside one snapshot.

    Records shape (the one `apply` takes): {"journal": [{"id","at","type","run_id","task_id",
    "attempt_id","request_id","data"}], "runtime_events": [{"execution_id","seq","fingerprint",
    "journal_id","payload"}], "plans": {sha: {plan_schema, tier, provenance, stored_at}} | None}.
    `data` and `payload` are parsed JSON (None when the stored text is not JSON)."""
    where, args = [], []
    if run_id is not None:
        where.append("run_id = ?")
        args.append(run_id)
    if upto is not None:
        where.append("id <= ?")
        args.append(upto)
    cond = (" WHERE " + " AND ".join(where)) if where else ""
    with _snapshot(conn):
        journal = _dicts(conn.execute(
            "SELECT id, at, type, run_id, task_id, attempt_id, request_id, data FROM journal"
            + cond + " ORDER BY id", args))
        runtime = _dicts(conn.execute(
            "SELECT execution_id, seq, fingerprint, journal_id, payload FROM runtime_events "
            "WHERE journal_id IN (SELECT id FROM journal" + cond + ") ORDER BY execution_id, seq", args))
        plans = {r["plan_sha256"]: r for r in _dicts(conn.execute(
            "SELECT plan_sha256, plan_schema, tier, provenance, stored_at FROM plans"))} \
            if with_plans else None
    for ev in journal:
        ev["data"] = _json(ev["data"])
    for r in runtime:
        r["payload"] = _json(r["payload"])
    return {"journal": journal, "runtime_events": runtime, "plans": plans}


def _json(text):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


# ── the handlers: one per journal event type, in the order the store writes them ────────────
class _Run:
    """One replay in progress: the in-memory database, the sources and the problems found."""

    def __init__(self, records):
        self.m = _empty()
        self.rec = records
        self.problems = []
        self.runtime = {(r["execution_id"], r["seq"]): r for r in records["runtime_events"]}
        self.explained = set()

    def problem(self, kind, ev, reason, **more):
        self.problems.append(dict({"kind": kind, "journal_id": ev["id"] if ev else None,
                                   "type": ev["type"] if ev else None, "reason": reason}, **more))

    def put(self, sql, args):
        self.m.execute(sql, args)

    def change(self, sql, args, what):
        """An UPDATE that must touch exactly the one row the event names."""
        if self.m.execute(sql, args).rowcount != 1:
            raise _NotApplicable("%s: no such row in the state the event expects" % what)


def _plan_stored(x, ev, d):
    plans = x.rec["plans"]
    if plans is None:
        return
    row = plans.get(d["plan_sha256"])
    want = (d["plan_schema"], d["tier"], canonical.dumps(d["provenance"]), ev["at"])
    if row is None:
        x.problem("plan_missing", ev, "plan %s is not stored" % d["plan_sha256"][:12])
    elif (row["plan_schema"], row["tier"], row["provenance"], row["stored_at"]) != want:
        x.problem("plan_mismatch", ev, "the stored plan %s differs from its plan.stored event"
                  % d["plan_sha256"][:12])


def _run_created(x, ev, d):
    plans = x.rec["plans"]
    if plans is not None and d["plan_sha256"] not in plans:
        x.problem("plan_missing", ev, "run %s is bound to plan %s, which is not stored"
                  % (d["run_id"], d["plan_sha256"][:12]))
    x.put("INSERT INTO runs (run_id, kind, feature, command, plan_sha256, state, repository_id, "
          "worktree, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
          (d["run_id"], d["kind"], d["feature"], d["command"], d["plan_sha256"], d["state"],
           d["repository_id"], d["worktree"], d["created_at"]))


def _run_closed(x, ev, d):
    x.change("UPDATE runs SET state = ?, result = ?, closed_at = ? WHERE run_id = ? AND state = ?",
             (d["to"], d["result"], d["closed_at"], d["run_id"], d["from"]), "run " + d["run_id"])


def _run_state(x, ev, d):
    x.change("UPDATE runs SET state = ?, state_reason = ? WHERE run_id = ? AND state = ?",
             (d["to"], d["reason"], d["run_id"], d["from"]), "run " + d["run_id"])


def _run_resolved(x, ev, d):
    if d["to"] == "closed":
        x.change("UPDATE runs SET state = 'closed', state_reason = NULL, result = ?, closed_at = ? "
                 "WHERE run_id = ? AND state = ?",
                 (d["result"], d["resolved_at"], d["run_id"], d["from"]), "run " + d["run_id"])
    else:
        x.change("UPDATE runs SET state = ?, state_reason = NULL WHERE run_id = ? AND state = ?",
                 (d["to"], d["run_id"], d["from"]), "run " + d["run_id"])


def _history_imported(x, ev, d):
    """An imported trace: the one event that makes a historical run. It carries the original
    text, so replay can check it against the hash the run row names; it makes no task, attempt
    or execution, because the trace holds none."""
    prov = d["provenance"]
    if canonical.digest(d["content"].encode("utf-8")) != prov["sha256"]:
        x.problem("history_content_mismatch", ev, "the stored original of %s does not match its "
                  "recorded sha256" % d["run_id"])
    x.put("INSERT INTO runs (run_id, kind, feature, command, plan_sha256, state, result, "
          "repository_id, worktree, created_at, closed_at, provenance) "
          "VALUES (?, ?, ?, ?, NULL, ?, ?, ?, NULL, ?, NULL, ?)",
          (d["run_id"], d["kind"], d["feature"], d["command"], d["state"], d["result"],
           d["repository_id"], d["created_at"], canonical.dumps(prov)))


def _task_added(x, ev, d):
    x.put("INSERT INTO tasks (task_id, run_id, ref, ref_kind, state) VALUES (?, ?, ?, ?, ?)",
          (d["task_id"], d["run_id"], d["ref"], d["ref_kind"], d["state"]))


def _task_claimed(x, ev, d):
    x.put("INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, created_at) "
          "VALUES (?, ?, ?, ?, ?, ?)",
          (d["attempt_id"], d["task_id"], d["seq"], d["token"], lifecycle.INITIAL["attempt"],
           d["acquired_at"]))
    x.change("UPDATE tasks SET state = ?, state_reason = NULL, fence_counter = ?, lease_holder = ?, "
             "lease_token = ?, lease_worktree = ?, lease_acquired_at = ?, lease_expires_at = ? "
             "WHERE task_id = ? AND state = ? AND fence_counter = ?",
             (d["to"], d["token"], d["holder"], d["token"], d["worktree"], d["acquired_at"],
              d["expires_at"], d["task_id"], d["from"], d["token"] - 1), "task " + d["task_id"])


def _task_renewed(x, ev, d):
    x.change("UPDATE tasks SET lease_expires_at = ? WHERE task_id = ? AND lease_holder = ? "
             "AND lease_token = ?", (d["expires_at"], d["task_id"], d["holder"], d["token"]),
             "the lease on task " + d["task_id"])


def _task_lease_expired(x, ev, d):
    x.change("UPDATE tasks SET state = ?, state_reason = ? WHERE task_id = ? AND state = ?",
             (d["to"], d["reason"], d["task_id"], d["from"]), "task " + d["task_id"])


def _execution_bound(x, ev, d):
    x.put("INSERT INTO executions (execution_id, attempt_id, session_id, last_seq, bound_at) "
          "VALUES (?, ?, ?, -1, ?)",
          (d["execution_id"], d["attempt_id"], d["session_id"], d["bound_at"]))
    x.change("UPDATE attempts SET state = ? WHERE attempt_id = ? AND state = ?",
             (d["to"], d["attempt_id"], d["from"]), "attempt " + d["attempt_id"])
    x.change("UPDATE tasks SET state = ? WHERE task_id = ? AND state = ?",
             (d["to"], d["task_id"], d["from"]), "task " + d["task_id"])


_RELEASE = ("state_reason = NULL, lease_holder = NULL, lease_token = NULL, lease_worktree = NULL, "
            "lease_acquired_at = NULL, lease_expires_at = NULL")


def _task_completed(x, ev, d):
    x.change("UPDATE attempts SET state = ?, ended_at = ? WHERE attempt_id = ? AND state = ?",
             (d["outcome"], d["ended_at"], d["attempt_id"], d["from"]), "attempt " + d["attempt_id"])
    x.change("UPDATE tasks SET state = ?, " + _RELEASE + " WHERE task_id = ? AND state = ?",
             (d["outcome"], d["task_id"], d["from"]), "task " + d["task_id"])


def _effect_intended(x, ev, d):
    x.put("INSERT INTO effects (effect_id, attempt_id, kind, intent, verification, fingerprint, "
          "state, intended_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
          (d["effect_id"], d["attempt_id"], d["kind"], canonical.dumps(d["intent"]),
           canonical.dumps(d["verification"]), d["fingerprint"], d["state"], d["intended_at"]))


def _effect_resolved(x, ev, d):
    x.change("UPDATE effects SET state = ?, evidence = ?, resolved_at = ? "
             "WHERE effect_id = ? AND state = ?",
             (d["to"], canonical.dumps(d["evidence"]), d["resolved_at"], d["effect_id"], d["from"]),
             "effect " + d["effect_id"])


def _attempt_resolved(x, ev, d):
    x.change("UPDATE attempts SET state = ?, state_reason = ?, ended_at = ? "
             "WHERE attempt_id = ? AND state = ?",
             (d["to"], d["reason"], d["resolved_at"], d["attempt_id"], d["from"]),
             "attempt " + d["attempt_id"])


def _task_state(x, ev, d):
    if d["to"] == "ready":
        x.change("UPDATE tasks SET state = 'ready', " + _RELEASE + " WHERE task_id = ? AND state = ?",
                 (d["task_id"], d["from"]), "task " + d["task_id"])
    else:
        x.change("UPDATE tasks SET state = ?, state_reason = ? WHERE task_id = ? AND state = ?",
                 (d["to"], d["reason"], d["task_id"], d["from"]), "task " + d["task_id"])


def _task_resolved(x, ev, d):
    # `reason` exists only on an abandonment by a run's administrative close (AC-6.8)
    x.change("UPDATE tasks SET state = ?, " + _RELEASE.replace("state_reason = NULL", "state_reason = ?")
             + " WHERE task_id = ? AND state = ?",
             (d["to"], d.get("reason"), d["task_id"], d["from"]), "task " + d["task_id"])


def _execution_event(x, ev, d):
    key = (d["execution_id"], d["seq"])
    row = x.runtime.get(key)
    if row is None:
        raise _NotApplicable("runtime event %s/%d is not stored" % key)
    x.explained.add(key)
    body = None if row["payload"] is None else canonical.dumps(row["payload"])
    if body is None or canonical.digest(body) != row["fingerprint"] or row["fingerprint"] != d["fingerprint"] \
            or row["journal_id"] != ev["id"]:
        x.problem("runtime_event_mismatch", ev, "runtime event %s/%d does not match its journal event "
                  "(payload, fingerprint or journal id)" % key)
    elif (row["payload"].get("type"), row["payload"].get("source"), row["payload"].get("at")) != \
            (d["event_type"], d["source"], d["at"]):
        x.problem("runtime_event_mismatch", ev, "runtime event %s/%d disagrees with its journal "
                  "event on type, source or time" % key)
    if d["role"] == "terminal":
        x.change("UPDATE executions SET last_seq = ?, harness_state = ? "
                 "WHERE execution_id = ? AND harness_state IS NULL AND last_seq < ?",
                 (d["seq"], d["harness_state"], d["execution_id"], d["seq"]),
                 "execution " + d["execution_id"])
    else:
        ended = "IS NOT NULL" if d["role"] == "after_terminal" else "IS NULL"
        x.change("UPDATE executions SET last_seq = ? WHERE execution_id = ? AND last_seq < ? "
                 "AND harness_state " + ended, (d["seq"], d["execution_id"], d["seq"]),
                 "execution " + d["execution_id"])


def _request_recorded(x, ev, d):
    x.put("INSERT INTO requests (request_id, operation, fingerprint, result, journal_id) "
          "VALUES (?, ?, ?, ?, ?)",
          (d["request_id"], d["operation"], d["fingerprint"], canonical.dumps(d["result"]),
           d["journal_id"]))


_OB_ROW = ("INSERT INTO resource_obligations (obligation_id, run_id, task_id, attempt_id, node_id, runtime_id, "
           "daemon_id, endpoint, kind, role, name, nonce, guards, object_id, ever_held, state, barrier_ref, "
           "revision, evidence, opened_at, updated_at) VALUES (:obligation_id, :run_id, :task_id, :attempt_id, "
           ":node_id, :runtime_id, :daemon_id, :endpoint, :kind, :role, :name, :nonce, :guards, :object_id, "
           ":ever_held, :state, :barrier_ref, :revision, :evidence, :opened_at, :updated_at)")


def _obligation_opened(x, ev, d):
    x.put(_OB_ROW, d)


def _obligation_observed(x, ev, d):
    x.change("UPDATE resource_obligations SET state = ?, revision = ?, object_id = ?, ever_held = ?, "
             "barrier_ref = ?, evidence = ?, updated_at = ? WHERE obligation_id = ? AND state = ? "
             "AND revision = ?",
             (d["to"], d["revision"], d["object_id"], d["ever_held"], d["barrier_ref"],
              canonical.dumps(d["evidence"]), d["at"], d["obligation_id"], d["from"], d["from_revision"]),
             "obligation " + d["obligation_id"])


def _attempt_bound(x, ev, d):
    x.put("INSERT INTO attempt_bindings (attempt_id, node_id, node_binding_digest, runtime_id, profile, "
          "bound_at) VALUES (?, ?, ?, ?, ?, ?)",
          (d["attempt_id"], d["node_id"], d["node_binding_digest"], d["runtime_id"], d["profile"],
           d["bound_at"]))


def _attempt_sealed(x, ev, d):
    x.put("INSERT INTO attempt_seals (attempt_id, seal_id, sealed_at, sealed_by, request_id) "
          "VALUES (?, ?, ?, ?, ?)",
          (d["attempt_id"], d["seal_id"], d["sealed_at"], d["sealed_by"], d["request_id"]))


def _runtime_retired(x, ev, d):
    x.put("INSERT INTO runtime_retirements (runtime_id, retirement_id, evidence_class, authorized_by, "
          "record, at) VALUES (?, ?, ?, ?, ?, ?)",
          (d["runtime_id"], d["retirement_id"], d["evidence_class"], d["authorized_by"],
           canonical.dumps(d["record"]), d["at"]))


def _credential_exposed(x, ev, d):
    x.put("INSERT INTO credential_exposures (exposure_id, attempt_id, worker_obligation_id, grant_name, "
          "source_kind, declared_lifetime, declared_revocation, scope_note, profile, recorded_at) "
          "VALUES (:exposure_id, :attempt_id, :worker_obligation_id, :grant_name, :source_kind, "
          ":declared_lifetime, :declared_revocation, :scope_note, :profile, :recorded_at)", d)


def _authorization_consumed(x, ev, d):
    x.put("INSERT INTO attempt_authorizations (attempt_id, run_id, record_id, record_digest, request_sha256, procedure, "
          "attempt_seq, expires_at, consumed_at) VALUES (:attempt_id, :run_id, :record_id, :record_digest, :request_sha256, "
          ":procedure, :attempt_seq, :expires_at, :consumed_at)", d)


# ── schema v3 (WF-009) ──────────────────────────────────────────────────────────────────────
def _run_request_recorded(x, ev, d):
    x.put("INSERT INTO run_requests (run_id, request_sha256, request_json, caller_uid, profile, base_sha, "
          "effective_risk, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
          (d["run_id"], d["request_sha256"], canonical.dumps(d["request"]), d["caller_uid"], d["profile"],
           d["base_sha"], d["effective_risk"], d["created_at"]))


def _task_spec_added(x, ev, d):
    x.put("INSERT INTO task_specs (task_id, kind, procedure, footprint_json, retry_class_json, max_attempts, "
          "remediation_of) VALUES (?, ?, ?, ?, ?, ?, ?)",
          (d["task_id"], d["kind"], d["procedure"], canonical.dumps(d["footprint"]), canonical.dumps(d["retry_class"]),
           d["max_attempts"], d["remediation_of"]))


def _task_edge_added(x, ev, d):
    x.put("INSERT INTO task_edges (edge_id, run_id, task_id, prereq_task_id, kind) VALUES (?, ?, ?, ?, ?)",
          (d["edge_id"], d["run_id"], d["task_id"], d["prereq_task_id"], d["kind"]))


def _approval_opened(x, ev, d):
    x.put("INSERT INTO approvals (approval_id, run_id, task_id, request_sha256, gate, scope_sha256, revision, state, "
          "decided_by_uid, decided_at, request_id, opened_at) VALUES (:approval_id, :run_id, :task_id, "
          ":request_sha256, :gate, :scope_sha256, :revision, :state, :decided_by_uid, :decided_at, :request_id, "
          ":opened_at)", d)


def _approval_decided(x, ev, d):
    x.change("UPDATE approvals SET state = ?, decided_by_uid = ?, decided_at = ?, request_id = ? "
             "WHERE approval_id = ? AND state = ?",
             (d["to"], d["decided_by_uid"], d["decided_at"], d["request_id"], d["approval_id"], d["from"]),
             "approval " + d["approval_id"])


def _budget_set(x, ev, d):
    x.put("INSERT INTO budgets (run_id, run_deadline_utc, attempt_timeout_s, max_remediation, cost_ceiling_usd, "
          "token_ceiling, cap_kind) VALUES (:run_id, :run_deadline_utc, :attempt_timeout_s, :max_remediation, "
          ":cost_ceiling_usd, :token_ceiling, :cap_kind)", d)


def _deadline_set(x, ev, d):
    x.put("INSERT INTO attempt_deadlines (attempt_id, deadline_utc) VALUES (?, ?)", (d["attempt_id"], d["deadline_utc"]))


def _usage_recorded(x, ev, d):
    x.put("INSERT INTO usage_snapshots (snapshot_id, attempt_id, session_id, model, scope, input, output, cache_read, "
          "cache_write, cost_usd, cost_kind, cumulative_across_resume, observed_at, missing_reason) VALUES "
          "(:snapshot_id, :attempt_id, :session_id, :model, :scope, :input, :output, :cache_read, :cache_write, "
          ":cost_usd, :cost_kind, :cumulative_across_resume, :observed_at, :missing_reason)", d)


def _delivery_recorded(x, ev, d):
    x.put("INSERT INTO deliveries (delivery_id, task_id, attempt_id, input_sha, output_sha, harness_outcome, "
          "delivery_outcome, detail, recorded_at, settled_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
          (d["delivery_id"], d["task_id"], d["attempt_id"], d["input_sha"], d["output_sha"], d["harness_outcome"],
           d["delivery_outcome"], None if d["detail"] is None else canonical.dumps(d["detail"]), d["recorded_at"],
           d["settled_at"]))


def _delivery_settled(x, ev, d):
    x.change("UPDATE deliveries SET output_sha = ?, delivery_outcome = ?, detail = ?, settled_at = ? "
             "WHERE delivery_id = ? AND delivery_outcome = ?",
             (d["output_sha"], d["to"], None if d["detail"] is None else canonical.dumps(d["detail"]), d["settled_at"],
              d["delivery_id"], d["from"]), "delivery " + d["delivery_id"])


def _head_moved(x, ev, d):
    if d["from"] is None:
        x.put("INSERT INTO run_heads (run_id, head_sha, moved_at) VALUES (?, ?, ?)", (d["run_id"], d["to"], d["moved_at"]))
    else:
        x.change("UPDATE run_heads SET head_sha = ?, moved_at = ? WHERE run_id = ? AND head_sha = ?",
                 (d["to"], d["moved_at"], d["run_id"], d["from"]), "the head of run " + d["run_id"])


def _node_journaled(x, ev, d):
    x.put("INSERT INTO node_journal (entry_id, at, kind, data, request_id) VALUES (?, ?, ?, ?, ?)",
          (d["entry_id"], d["at"], d["kind"], canonical.dumps(d["data"]), d["request_id"]))


def _task_moved(x, ev, d):
    """requeue (failed -> ready, `retry`) and a queued cancel (-> cancelled): the reason is kept on the row."""
    x.change("UPDATE tasks SET state = ?, state_reason = ? WHERE task_id = ? AND state = ?",
             (d["to"], d["reason"], d["task_id"], d["from"]), "task " + d["task_id"])


def _nothing(x, ev, d):
    """Facts and nothing else change no row: they are history, read by the trace export."""


HANDLERS = {
    "plan.stored": _plan_stored,
    "run.created": _run_created,
    "history.imported": _history_imported,
    "run.closed": _run_closed,
    "recovery.run_state": _run_state,
    "run.resolved": _run_resolved,
    "task.added": _task_added,
    "task.claimed": _task_claimed,
    "task.renewed": _task_renewed,
    "task.lease_expired": _task_lease_expired,
    "execution.bound": _execution_bound,
    "task.completed": _task_completed,
    "effect.intended": _effect_intended,
    "effect.confirmed": _effect_resolved,
    "recovery.effect_resolved": _effect_resolved,
    "recovery.attempt_resolved": _attempt_resolved,
    "recovery.task_state": _task_state,
    "task.resolved": _task_resolved,
    "execution.event": _execution_event,
    "request.recorded": _request_recorded,
    "fact.recorded": _nothing,
}

# schema v2 (WF-008): managed-resource obligations. A rejection is history, not state.
V2_HANDLERS = {
    "obligation.opened": _obligation_opened,
    "obligation.observed": _obligation_observed,
    "obligation.rejected": _nothing,
    "attempt.bound": _attempt_bound,
    "attempt.sealed": _attempt_sealed,
    "runtime.retired": _runtime_retired,
    "credential.exposed": _credential_exposed,
}

# schema v3 (WF-009): the headless runner's state
V4_HANDLERS = {
    "attempt.authorization_consumed": _authorization_consumed,
}

V3_HANDLERS = {
    "run.request_recorded": _run_request_recorded,
    "task.spec_added": _task_spec_added,
    "task.edge_added": _task_edge_added,
    "approval.opened": _approval_opened,
    "approval.decided": _approval_decided,
    "budget.set": _budget_set,
    "attempt.deadline_set": _deadline_set,
    "usage.recorded": _usage_recorded,
    "delivery.recorded": _delivery_recorded,
    "delivery.settled": _delivery_settled,
    "run.head_moved": _head_moved,
    "run.reopened": _run_state,
    "node.journaled": _node_journaled,
    "task.requeued": _task_moved,
    "task.cancelled_queued": _task_moved,
}


_ALL = {"runs": "SELECT * FROM runs ORDER BY run_id", "tasks": "SELECT * FROM tasks ORDER BY task_id",
        "attempts": "SELECT * FROM attempts ORDER BY attempt_id",
        "executions": "SELECT * FROM executions ORDER BY execution_id",
        "effects": "SELECT * FROM effects ORDER BY effect_id",
        "requests": "SELECT * FROM requests ORDER BY request_id",
        "resource_obligations": "SELECT * FROM resource_obligations ORDER BY obligation_id",
        "attempt_bindings": "SELECT * FROM attempt_bindings ORDER BY attempt_id",
        "attempt_seals": "SELECT * FROM attempt_seals ORDER BY attempt_id",
        "runtime_retirements": "SELECT * FROM runtime_retirements ORDER BY runtime_id",
        "credential_exposures": "SELECT * FROM credential_exposures ORDER BY exposure_id"}
_ALL.update({t: "SELECT * FROM %s ORDER BY %s" % (t, PK[t]) for t in V3_MATERIALIZED + V4_MATERIALIZED})


# ── applying records ────────────────────────────────────────────────────────────────────────
def apply(records):
    """Replay `records` (see `load`) into an empty in-memory database.
    Returns {"tables": {table: [row dicts by key]}, "problems": [...], "events": n}."""
    x = _Run(records)
    for ev in records["journal"]:
        handler = (HANDLERS.get(ev["type"]) or V2_HANDLERS.get(ev["type"]) or V3_HANDLERS.get(ev["type"])
                   or V4_HANDLERS.get(ev["type"]))
        if handler is None:
            x.problem("unreplayable_event", ev, "no replay handler for event type %r" % ev["type"])
            continue
        if not isinstance(ev["data"], dict):
            x.problem("event_not_applicable", ev, "the event's data is not a JSON object")
            continue
        try:
            handler(x, ev, ev["data"])
        except _NotApplicable as exc:
            x.problem("event_not_applicable", ev, str(exc))
        except sqlite3.Error as exc:
            x.problem("event_not_applicable", ev, "%s: %s" % (type(exc).__name__, exc))
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            x.problem("event_not_applicable", ev, "malformed event: %s: %s" % (type(exc).__name__, exc))
    for key in sorted(set(x.runtime) - x.explained):
        row = x.runtime[key]
        x.problem("runtime_event_unexplained", None, "runtime event %s/%d has no execution.event "
                  "in the journal" % key, journal_id=row["journal_id"])
    tables = {}
    for t in MATERIALIZED:
        rows = _dicts(x.m.execute(_ALL[t]))
        if rows or t in V1_MATERIALIZED:
            tables[t] = rows
    x.m.close()
    return {"tables": tables, "problems": x.problems, "events": len(records["journal"])}


def rebuild(conn, run_id=None, upto=None):
    """The materialized tables as the journal says they are (one run's, or all), rebuilt from
    nothing. `upto` stops at that journal id: the state as of an earlier event."""
    return apply(load(conn, run_id, upto))


# ── comparing with the store ────────────────────────────────────────────────────────────────
_SCOPE = {
    "runs": "SELECT * FROM runs WHERE run_id = ? ORDER BY run_id",
    "tasks": "SELECT * FROM tasks WHERE run_id = ? ORDER BY task_id",
    "attempts": "SELECT * FROM attempts WHERE task_id IN (SELECT task_id FROM tasks WHERE run_id = ?) "
                "ORDER BY attempt_id",
    "executions": "SELECT * FROM executions WHERE attempt_id IN (SELECT attempt_id FROM attempts "
                  "WHERE task_id IN (SELECT task_id FROM tasks WHERE run_id = ?)) ORDER BY execution_id",
    "effects": "SELECT * FROM effects WHERE attempt_id IN (SELECT attempt_id FROM attempts "
               "WHERE task_id IN (SELECT task_id FROM tasks WHERE run_id = ?)) ORDER BY effect_id",
    "requests": "SELECT * FROM requests WHERE journal_id IN (SELECT id FROM journal WHERE run_id = ?) "
                "ORDER BY request_id",
    "resource_obligations": "SELECT * FROM resource_obligations WHERE run_id = ? ORDER BY obligation_id",
    "attempt_bindings": "SELECT * FROM attempt_bindings WHERE attempt_id IN (SELECT attempt_id FROM attempts "
                        "WHERE task_id IN (SELECT task_id FROM tasks WHERE run_id = ?)) ORDER BY attempt_id",
    "attempt_seals": "SELECT * FROM attempt_seals WHERE attempt_id IN (SELECT attempt_id FROM attempts "
                     "WHERE task_id IN (SELECT task_id FROM tasks WHERE run_id = ?)) ORDER BY attempt_id",
    # a retirement belongs to a runtime, not to a run: a run's own replay never carries it
    "runtime_retirements": "SELECT * FROM runtime_retirements WHERE ? IS NULL ORDER BY runtime_id",
    "credential_exposures": "SELECT * FROM credential_exposures WHERE attempt_id IN (SELECT attempt_id FROM "
                            "attempts WHERE task_id IN (SELECT task_id FROM tasks WHERE run_id = ?)) "
                            "ORDER BY exposure_id",
    "attempt_authorizations": "SELECT * FROM attempt_authorizations WHERE run_id = ? ORDER BY attempt_id",
    "run_requests": "SELECT * FROM run_requests WHERE run_id = ? ORDER BY run_id",
    "task_specs": "SELECT * FROM task_specs WHERE task_id IN (SELECT task_id FROM tasks WHERE run_id = ?) "
                  "ORDER BY task_id",
    "task_edges": "SELECT * FROM task_edges WHERE run_id = ? ORDER BY edge_id",
    "approvals": "SELECT * FROM approvals WHERE run_id = ? ORDER BY approval_id",
    "budgets": "SELECT * FROM budgets WHERE run_id = ? ORDER BY run_id",
    "attempt_deadlines": "SELECT * FROM attempt_deadlines WHERE attempt_id IN (SELECT attempt_id FROM attempts "
                         "WHERE task_id IN (SELECT task_id FROM tasks WHERE run_id = ?)) ORDER BY attempt_id",
    "usage_snapshots": "SELECT * FROM usage_snapshots WHERE attempt_id IN (SELECT attempt_id FROM attempts "
                       "WHERE task_id IN (SELECT task_id FROM tasks WHERE run_id = ?)) ORDER BY snapshot_id",
    "deliveries": "SELECT * FROM deliveries WHERE task_id IN (SELECT task_id FROM tasks WHERE run_id = ?) "
                  "ORDER BY delivery_id",
    "run_heads": "SELECT * FROM run_heads WHERE run_id = ? ORDER BY run_id",
    # the node journal belongs to the node, not to a run: a run's own replay never carries it
    "node_journal": "SELECT * FROM node_journal WHERE ? IS NULL ORDER BY entry_id",
}
def stored(conn, run_id=None):
    """The store's own materialized rows, one run's or all of them."""
    out = {}
    for t in MATERIALIZED:
        rows = _dicts(conn.execute(_ALL[t])) if run_id is None else _dicts(conn.execute(_SCOPE[t], (run_id,)))
        if rows or t in V1_MATERIALIZED:
            out[t] = rows
    return out


def differences(have, want):
    """Row-by-row differences between two table sets (`have` = the store, `want` = the replay).
    kinds: `missing` (replay has the row, the store does not), `unexpected` (the store has a
    row the history never made), `differs` (same key, other values: `columns` names each)."""
    out = []
    for t in MATERIALIZED:
        a = {r[PK[t]]: r for r in have.get(t, [])}
        b = {r[PK[t]]: r for r in want.get(t, [])}
        for key in sorted(set(a) | set(b), key=str):
            if key not in a:
                out.append({"table": t, "key": key, "kind": "missing", "replayed": b[key]})
            elif key not in b:
                out.append({"table": t, "key": key, "kind": "unexpected", "stored": a[key]})
            elif a[key] != b[key]:
                cols = {c: {"stored": a[key].get(c), "replayed": b[key].get(c)}
                        for c in sorted(set(a[key]) | set(b[key])) if a[key].get(c) != b[key].get(c)}
                out.append({"table": t, "key": key, "kind": "differs", "columns": cols})
    return out


def verify(conn, run_id=None):
    """Replay from the journal and compare with the store, in one snapshot.
    {"identical": bool, "differences": [...], "problems": [...], "events": n}. Identical means
    no difference AND no problem: a journal that cannot be replayed is not "the same"."""
    with _snapshot(conn):
        records = load(conn, run_id)
        have = stored(conn, run_id)
    res = apply(records)
    diffs = differences(have, res["tables"])
    return {"identical": not diffs and not res["problems"], "differences": diffs,
            "problems": res["problems"], "events": res["events"]}
