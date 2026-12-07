"""Recovery (AC-6.x): classify what was in flight after a crash or an expired lease and record
what the evidence supports. Never act.

One pass, three phases (plan.md "Recovery"):

1. scan   - one read transaction: the candidates.
2. ask    - no transaction: the caller's read-only session probe.
3. record - one write transaction per task.

Recovery never claims, resumes, cancels, dispatches or creates an attempt (AC-6.2, AC-6.4).

Inputs (all supplied by the caller; the store reaches outside itself for nothing):

* `session_probe(execution) -> (answer, evidence)` - read-only. `execution` is a dict with
  `execution_id`, `session_id`, `attempt_id`, `task_id`, `run_id`. `answer` is an observation
  (`active`, `ended`, `not_found`) or `unknown`, `unsupported`, `inconclusive`. An exception, a
  timeout (`probe_timeout_s`, default 30, enforced by a worker thread that is abandoned) or an
  answer outside that set is `inconclusive`. Only an observation resolves an attempt.
* `verifier(effect) -> ("done" | "not_done" | "unknown", evidence)` - `effect` is a dict with
  `effect_id`, `kind`, `intent`, `verification` (parsed) and the owning ids. Missing, raising,
  timing out or malformed is `unknown`.
* `timer(done_event, timeout_s) -> bool` - how a call is timed. The default waits on the event;
  tests inject one that does not wait.
* `requested_plans={run_id: plan_sha256}` - how a caller asks recovery to continue a run on a
  plan other than its stored one (a freshly compiled plan, say). Recovery always uses the run's
  STORED plan, re-verified against its hash and schema; a request naming another plan is never
  honoured and leaves the run in `recovery_required(plan_mismatch)` for a human.
"""
from __future__ import annotations

import json
import threading

from . import canonical, hooks, lifecycle
from . import store as store_mod
from .errors import StoreError

OBSERVATIONS = frozenset({"active", "ended", "not_found"})
NON_OBSERVATIONS = frozenset({"unknown", "unsupported", "inconclusive"})
ANSWERS = OBSERVATIONS | NON_OBSERVATIONS
OUTCOMES = frozenset({"done", "not_done", "unknown"})
MAX_EVIDENCE_BYTES = 64 * 1024
DEFAULT_PROBE_TIMEOUT_S = 30
MAX_PROBE_TIMEOUT_S = 3600
_worker_n = [0]


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ValueError("request_id must be a non-empty string of at most 200 characters")


def _evidence(value):
    """Whatever a probe or verifier returned as evidence, as a JSON object that fits a journal
    event: an object stays, anything else is wrapped, the unserializable or the huge replaced."""
    if not isinstance(value, dict):
        value = {"value": value}
    try:
        body = canonical.dumps(value)
    except (TypeError, ValueError, RecursionError):
        return {"error": "evidence_not_serializable"}
    if len(body.encode("utf-8")) > MAX_EVIDENCE_BYTES:
        return {"error": "evidence_too_large", "limit": MAX_EVIDENCE_BYTES}
    return value


def _guarded(fn, arg, timeout_s, timer):
    """Call `fn(arg)` in a worker thread. Returns ("ok", value), ("raised", exception) or
    ("timeout", None). The thread is a daemon: a call that outlives the timeout is abandoned and
    its late result is dropped. `timer(done_event, timeout_s) -> bool` says whether the call
    finished in time; the default waits on the event, tests inject one that does not wait."""
    box = {}
    done = threading.Event()

    def work():
        try:
            box["value"] = fn(arg)
        except BaseException as exc:  # noqa: BLE001 - whatever it was, it is not an answer
            box["error"] = exc
        finally:
            done.set()

    _worker_n[0] += 1
    th = threading.Thread(target=work, name="forgerun-ask-%d" % _worker_n[0], daemon=True)
    th.start()
    finished = timer(done, timeout_s) if timer is not None else done.wait(timeout_s)
    if not finished:
        return "timeout", None
    if "error" in box:
        return "raised", box["error"]
    return "ok", box.get("value")


def _probe(session_probe, execution, timeout_s, timer):
    """-> (answer, evidence). Anything but a clean (answer, evidence) is `inconclusive`."""
    how, value = _guarded(session_probe, execution, timeout_s, timer)
    if how == "timeout":
        return "inconclusive", {"error": "timeout", "timeout_s": timeout_s}
    if how == "raised":
        return "inconclusive", {"error": type(value).__name__, "message": str(value)}
    if not (isinstance(value, (tuple, list)) and len(value) == 2 and isinstance(value[0], str)
            and value[0] in ANSWERS):
        return "inconclusive", {"error": "invalid_probe_answer", "got": repr(value)[:200]}
    return value[0], _evidence(value[1])


def _one(c, sql, args=()):
    cur = c.execute(sql, args)
    r = cur.fetchone()
    return None if r is None else {d[0]: v for d, v in zip(cur.description, r)}


def _all(c, sql, args=()):
    cur = c.execute(sql, args)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _json(text):
    return None if text is None else json.loads(text)


def _task_obligations(c, task_id):
    """The task's resource obligations that keep it from being made ready, as `[[id, state], ...]`:
    blocking (open/held/unknown, kind != tombstone) and retired ones (schema v2, plan 7.3 G4). The
    whole set, never a bounded list: it is a decision."""
    return [[r["obligation_id"], r["state"]] for r in _all(
        c, "SELECT o.obligation_id, o.state FROM resource_obligations o WHERE o.task_id = ? AND "
           "((o.state IN ('open','held','unknown') AND o.kind <> 'tombstone') OR o.state = 'retired') "
           "ORDER BY o.rowid", (task_id,))]


# ── phase 1: scan (one read transaction) ─────────────────────────────────────────────────────
PLAN_PROBLEMS = ("plan_missing", "plan_corrupted", "plan_unsupported", "plan_mismatch")


def _plan_status(c, run):
    """The run's STORED plan, re-verified against its hash and the plan schema by the same code
    that admitted it. Nothing on disk is read: a compiled plan or definition that changed since
    does not matter - and cannot be used instead."""
    row = c.execute("SELECT content FROM plans WHERE plan_sha256 = ?", (run["plan_sha256"],)).fetchone()
    if row is None:
        return "plan_missing"
    raw = row[0].encode("utf-8") if isinstance(row[0], str) else bytes(row[0])
    try:
        plan = store_mod._validate_plan(raw)
    except StoreError as exc:  # plan_invalid; a broken install raises RuntimeError and stops the pass
        return "plan_unsupported" if exc.detail.get("reason") == "unsupported_plan_schema" \
            else "plan_corrupted"
    return "ok" if plan["plan_sha256"] == run["plan_sha256"] else "plan_corrupted"


def _scan(store, now, requested_plans):
    with store._read() as c:
        for run_id in requested_plans:
            if c.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone() is None:
                raise StoreError("not_found", "no run %r to apply a plan request to" % run_id,
                                 {"run_id": run_id})
        plans = {}
        for run in _all(c, "SELECT * FROM runs WHERE kind = 'native' AND state = 'open' ORDER BY rowid"):
            status = _plan_status(c, run)
            item = {"plan_sha256": run["plan_sha256"], "status": status, "source": "stored"}
            want = requested_plans.get(run["run_id"])
            if want is not None:
                item["requested"] = want
                if status == "ok" and want != run["plan_sha256"]:
                    item["status"] = "plan_mismatch"
            plans[run["run_id"]] = dict(item, run_state=run["state"], run_state_reason=run["state_reason"])
        cands = []
        for t in _all(c, "SELECT * FROM tasks WHERE state IN ('claimed','running','recovery_required') "
                         "ORDER BY rowid"):
            if t["state"] in ("claimed", "running") and \
                    (t["lease_expires_at"] is None or now < t["lease_expires_at"]):
                continue
            attempt = _one(c, "SELECT * FROM attempts WHERE task_id = ? ORDER BY seq DESC LIMIT 1",
                           (t["task_id"],))
            execution = None if attempt is None else _one(
                c, "SELECT * FROM executions WHERE attempt_id = ?", (attempt["attempt_id"],))
            effects = [] if attempt is None else _all(
                c, "SELECT * FROM effects WHERE attempt_id IN (SELECT attempt_id FROM attempts "
                   "WHERE task_id = ?) AND state IN ('intended','unknown') "
                   "ORDER BY intended_at, rowid", (t["task_id"],))  # every attempt's, not the latest's
            run_state = c.execute("SELECT state FROM runs WHERE run_id = ?", (t["run_id"],)).fetchone()[0]
            cands.append({"task": t, "attempt": attempt, "execution": execution, "effects": effects,
                          "run_state": run_state, "obligations": _task_obligations(c, t["task_id"])})
        unfinished = _all(
            c, "SELECT e.execution_id, e.attempt_id, a.task_id FROM executions e "
               "JOIN attempts a ON a.attempt_id = e.attempt_id "
               "WHERE e.harness_state IS NULL AND a.state IN ('claimed','running') ORDER BY e.rowid")
        intended = _all(c, "SELECT effect_id, attempt_id, state FROM effects "
                           "WHERE state IN ('intended','unknown') ORDER BY rowid")
    return {"candidates": cands, "unfinished_executions": unfinished, "intended_effects": intended,
            "plans": plans}


# ── phase 2: ask (no transaction) ────────────────────────────────────────────────────────────
def _verify(verifier, effect, timeout_s, timer):
    """-> (outcome, evidence); anything but a clean ("done"|"not_done"|"unknown", evidence)
    is `unknown`. No verifier means the caller cannot verify."""
    if verifier is None:
        return "unknown", {"why": "no verifier"}
    how, value = _guarded(verifier, effect, timeout_s, timer)
    if how == "timeout":
        return "unknown", {"error": "timeout", "timeout_s": timeout_s}
    if how == "raised":
        return "unknown", {"error": type(value).__name__, "message": str(value)}
    if not (isinstance(value, (tuple, list)) and len(value) == 2 and isinstance(value[0], str)
            and value[0] in OUTCOMES):
        return "unknown", {"error": "invalid_verifier_answer", "got": repr(value)[:200]}
    return value[0], _evidence(value[1])


def _ask(cand, session_probe, verifier, timeout_s, timer):
    t, a, ex = cand["task"], cand["attempt"], cand["execution"]
    asked = {"answer": "unknown", "evidence": {"why": "no execution to observe"}, "verdicts": {}}
    open_attempt = a is not None and a["state"] in ("claimed", "running")
    if not open_attempt:  # the attempt already ended: nothing to observe
        asked["answer"], asked["evidence"] = "ended", {"source": "attempt_state", "state": a["state"]}
    elif ex is not None:
        if ex["harness_state"] is not None:
            asked["answer"] = "ended"
            asked["evidence"] = {"source": "ingested_terminal", "harness_state": ex["harness_state"]}
        elif session_probe is None:
            asked["evidence"] = {"why": "no session probe"}
        else:
            asked["answer"], asked["evidence"] = _probe(
                session_probe,
                {"execution_id": ex["execution_id"], "session_id": ex["session_id"],
                 "attempt_id": a["attempt_id"], "task_id": t["task_id"], "run_id": t["run_id"]},
                timeout_s, timer)
    for ef in cand["effects"]:
        view = {"effect_id": ef["effect_id"], "attempt_id": ef["attempt_id"], "task_id": t["task_id"],
                "run_id": t["run_id"], "kind": ef["kind"], "state": ef["state"],
                "intent": _json(ef["intent"]), "verification": _json(ef["verification"]),
                "intended_at": ef["intended_at"]}
        asked["verdicts"][ef["effect_id"]] = _verify(verifier, view, timeout_s, timer)
    return asked


# ── the decision: pure, from what was seen and what was answered ─────────────────────────────
def _decide(cand, asked):
    """-> {"attempt": (state, reason)|None, "effects": [...], "target": (state, reason)}.
    Only an observation resolves an attempt; `not_done` is recorded only once the attempt is
    resolved (a session that may still be running could yet perform it); a task is `ready` only
    when its attempt is resolved and no intent is unresolved (AC-6.4)."""
    a = cand["attempt"]
    answer = asked["answer"]
    open_attempt = a["state"] in ("claimed", "running")
    attempt_to = None
    if open_attempt and answer == "ended":
        attempt_to = ("abandoned", "session_ended_without_outcome")
    elif open_attempt and answer == "not_found":
        attempt_to = ("lost", "session_not_found")
    resolved = (not open_attempt) or attempt_to is not None
    effects, unresolved = [], False
    for ef in cand["effects"]:
        outcome, evidence = asked["verdicts"][ef["effect_id"]]
        to = outcome
        if outcome == "not_done" and not resolved:
            to = ef["state"]  # deferred
        item = {"effect_id": ef["effect_id"], "attempt_id": ef["attempt_id"], "from": ef["state"],
                "to": to, "answer": outcome, "evidence": evidence,
                "deferred": to == ef["state"] and outcome == "not_done"}
        effects.append(item)
        if to in ("intended", "unknown"):
            unresolved = True
    obligations = cand.get("obligations", [])
    if answer == "active" and open_attempt:
        target = ("recovery_required", "execution_unresolved")
    elif not resolved:
        target = ("needs_human", "execution_status_unknown")
    elif unresolved:
        target = ("needs_human", "effect_outcome_unknown")
    elif any(state == "retired" for _, state in obligations):
        # retirement never authorizes a new attempt: a person ends the task (the work is re-planned)
        target = ("needs_human", "resource_unreconciled")
    elif obligations:
        # a resource that may still exist is an unresolved effect that a verifier, not a person, can
        # settle: the task waits, and the next pass makes it ready once the schema agrees (G4)
        target = ("recovery_required", "resource_unreconciled")
    else:
        target = ("ready", None)
    return {"attempt": attempt_to, "effects": effects, "target": target}


def _path(task_state, task_reason, target):
    """The transitions that take the task to `target`: through recovery_required first when it is
    still claimed/running (lease_expired), none when already there."""
    steps = []
    cur = task_state
    if cur in ("claimed", "running"):
        reason = target[1] if target[0] == "recovery_required" else "lease_expired"
        steps.append((cur, "recovery_required", reason))
        cur = "recovery_required"
    if cur == "recovery_required" and target[0] != "recovery_required":
        steps.append((cur, target[0], target[1]))
    return steps


def _request_id(cand, decision):
    t, a, ex = cand["task"], cand["attempt"], cand["execution"]
    basis = {"task": [t["state"], t["state_reason"], t["fence_counter"], t["lease_holder"],
                      t["lease_token"], t["lease_expires_at"]],
             "attempt": [a["attempt_id"], a["state"]],
             "execution": None if ex is None else [ex["execution_id"], ex["harness_state"], ex["last_seq"]],
             "effects": [[e["effect_id"], e["state"]] for e in cand["effects"]],
             "obligations": cand.get("obligations", []),
             "decision": [decision["attempt"], decision["target"],
                          [[e["effect_id"], e["to"]] for e in decision["effects"]]]}
    return "recover:%s:%s" % (t["task_id"], canonical.fingerprint(basis)[:16])


# ── phase 3: record (one write transaction per task) ─────────────────────────────────────────
def _view(c, task_id):
    """What the compare-and-set looks at, read inside the write transaction: the task's lease
    generation and state, its run's state, the latest attempt, that attempt's execution binding
    and its unresolved effects. Flat `group.field` keys so a difference names itself."""
    t = _one(c, "SELECT * FROM tasks WHERE task_id = ?", (task_id,))
    a = _one(c, "SELECT * FROM attempts WHERE task_id = ? ORDER BY seq DESC LIMIT 1", (task_id,))
    ex = None if a is None else _one(c, "SELECT * FROM executions WHERE attempt_id = ?",
                                     (a["attempt_id"],))
    effects = [] if a is None else _all(
        c, "SELECT effect_id, state FROM effects WHERE attempt_id IN (SELECT attempt_id FROM "
           "attempts WHERE task_id = ?) AND state IN ('intended','unknown') "
           "ORDER BY intended_at, rowid", (task_id,))
    run = _one(c, "SELECT state, state_reason FROM runs WHERE run_id = ?", (t["run_id"],))
    return _flatten(t, a, ex, effects, run, _task_obligations(c, task_id))


def _flatten(t, a, ex, effects, run, obligations=()):
    out = {"task." + k: t[k] for k in TASK_FIELDS}
    out.update({"run." + k: run[k] for k in ("state",)})
    out.update({"attempt." + k: (a or {}).get(k) for k in ATTEMPT_FIELDS})
    out.update({"execution." + k: (ex or {}).get(k) for k in EXECUTION_FIELDS})
    out["effects"] = [[e["effect_id"], e["state"]] for e in effects]
    out["obligations"] = [list(o) for o in obligations]
    return out


TASK_FIELDS = ("state", "state_reason", "fence_counter", "lease_holder", "lease_token",
               "lease_expires_at")
ATTEMPT_FIELDS = ("attempt_id", "state")
EXECUTION_FIELDS = ("execution_id", "harness_state", "last_seq")


def _changed(now_view, seen_view):
    return [k for k in seen_view if now_view.get(k) != seen_view[k]]


def _record(store, cand, asked, decision, request_id):
    """Returns the list of fields that changed since the scan (then nothing was written), or []
    after writing everything in one transaction."""
    t, a = cand["task"], cand["attempt"]
    with store._write() as c:
        now = store.clock.now()
        seen = _flatten(t, a, cand["execution"], cand["effects"], {"state": cand["run_state"]},
                        cand.get("obligations", []))
        moved = _changed(_view(c, t["task_id"]), seen)
        if moved:
            return moved
        hooks.point("recovery_in_record")
        ev = dict(run_id=t["run_id"], task_id=t["task_id"], request_id=request_id)
        for ef in decision["effects"]:
            if ef["to"] == ef["from"]:
                continue
            c.execute("UPDATE effects SET state = ?, evidence = ?, resolved_at = ? "
                      "WHERE effect_id = ? AND state = ?",
                      (ef["to"], canonical.dumps(ef["evidence"]), now, ef["effect_id"], ef["from"]))
            store._journal(c, now, "recovery.effect_resolved",
                           {"effect_id": ef["effect_id"], "task_id": t["task_id"],
                            "attempt_id": ef["attempt_id"], "from": ef["from"], "to": ef["to"],
                            "evidence": ef["evidence"], "resolved_at": now},
                           attempt_id=ef["attempt_id"], **ev)
        if decision["attempt"]:
            state_, reason = decision["attempt"]
            lifecycle.check("attempt", a["state"], state_, reason, ref=a["attempt_id"])
            c.execute("UPDATE attempts SET state = ?, state_reason = ?, ended_at = ? "
                      "WHERE attempt_id = ?", (state_, reason, now, a["attempt_id"]))
            store._journal(c, now, "recovery.attempt_resolved",
                           {"attempt_id": a["attempt_id"], "task_id": t["task_id"], "from": a["state"],
                            "to": state_, "reason": reason, "answer": asked["answer"],
                            "evidence": asked["evidence"], "resolved_at": now},
                           attempt_id=a["attempt_id"], **ev)
        for frm, to, reason in _path(t["state"], t["state_reason"], decision["target"]):
            lifecycle.check("task", frm, to, reason, ref=t["task_id"])
            if to == "ready":
                # defense in depth, in this transaction after the effects above were written: a
                # task never becomes ready with an unresolved effect of any attempt, however the
                # decision was reached (AC-6.4)
                _, total, _ = store_mod._unresolved_of_task(c, t["task_id"])
                store_mod._obligation_gate(c, "recover", task_id=t["task_id"], retired=True)  # G4, API side
                if total:
                    raise StoreError("invalid_transition",
                                     "task %r cannot become ready: %d effects are unresolved"
                                     % (t["task_id"], total),
                                     {"entity": "task", "id": t["task_id"], "from": frm,
                                      "to": "ready", "reason": "effect_unresolved", "total": total})
                c.execute("UPDATE tasks SET state = 'ready', state_reason = NULL, lease_holder = NULL, "
                          "lease_token = NULL, lease_worktree = NULL, lease_acquired_at = NULL, "
                          "lease_expires_at = NULL WHERE task_id = ?", (t["task_id"],))
            else:
                c.execute("UPDATE tasks SET state = ?, state_reason = ? WHERE task_id = ?",
                          (to, reason, t["task_id"]))
            store._journal(c, now, "recovery.task_state",
                           {"task_id": t["task_id"], "attempt_id": a["attempt_id"], "from": frm,
                            "to": to, "reason": reason, "at": now}, attempt_id=a["attempt_id"], **ev)
            hooks.point("recovery_after_task_step")
    return []


def _run_request_id(run_id, item):
    return "recover:%s:%s" % (run_id, canonical.fingerprint(
        [item["run_state"], item["run_state_reason"], item["plan_sha256"], item["status"],
         item.get("requested")])[:16])


def _record_run(store, run_id, item, request_id):
    """open -> recovery_required(plan reason) for a run whose plan cannot be used. Compare-and-set
    on the run's state; returns the changed fields (nothing written) or []."""
    with store._write() as c:
        now = store.clock.now()
        run = _one(c, "SELECT state, state_reason, plan_sha256 FROM runs WHERE run_id = ?", (run_id,))
        moved = [f for f, got, want in (("run.state", run["state"], item["run_state"]),
                                         ("run.plan_sha256", run["plan_sha256"], item["plan_sha256"]))
                 if got != want]
        if moved:
            return moved
        lifecycle.check("run", "open", "recovery_required", item["status"], ref=run_id)
        c.execute("UPDATE runs SET state = 'recovery_required', state_reason = ? WHERE run_id = ? "
                  "AND state = 'open'", (item["status"], run_id))
        store._journal(c, now, "recovery.run_state",
                       {"run_id": run_id, "from": "open", "to": "recovery_required",
                        "reason": item["status"], "plan_sha256": item["plan_sha256"],
                        "requested": item.get("requested"), "at": now},
                       run_id=run_id, request_id=request_id)
    return []


def _check_requested(requested_plans):
    if requested_plans is None:
        return {}
    if not isinstance(requested_plans, dict) or any(
            not isinstance(k, str) or not k or not isinstance(v, str) or not v
            for k, v in requested_plans.items()):
        raise ValueError("requested_plans maps run ids to plan hashes (non-empty strings)")
    return dict(requested_plans)


_OB_NON_TERMINAL = "o.state NOT IN ('released','never_created','retired')"


def _obligation_phase(store, *, request_id, now, reconcile, authorized_by, reconcile_resources):
    """Plan 7.5: one read scans every non-terminal obligation of every NATIVE run - open, waiting
    (`recovery_required`, `needs_human`) and `closed` - whatever state its task is in. With resource
    authorization (`reconcile=True`: `recover(reconcile_resources=True, authorized_by=...)`) each
    attempt is reconciled by `obligations.reconcile_attempt` (seal, settle, commit under
    revalidation), outside this read; otherwise they are only reported. Imported historical runs are
    reported and never touched. It never reopens a run, never changes a run's state or `result`,
    never resumes or dispatches. An attempt whose lease is still live is skipped: sealing it would
    take a healthy worker's authority away."""
    from . import obligations
    with store._read() as c:
        rows = _all(c, "SELECT o.obligation_id, o.run_id, o.task_id, o.attempt_id, o.kind, o.state, "
                       "r.kind AS run_kind, r.state AS run_state, t.state AS task_state, "
                       "t.lease_expires_at AS lease_expires_at "
                       "FROM resource_obligations o JOIN runs r ON r.run_id = o.run_id "
                       "LEFT JOIN tasks t ON t.task_id = o.task_id WHERE " + _OB_NON_TERMINAL + " ORDER BY o.rowid")
    out = {"reconcile_resources": reconcile_resources, "scanned": [], "historical": [], "reconciled": []}
    attempts = {}
    for r in rows:
        if r["run_kind"] != "native":
            out["historical"].append(r["obligation_id"])
            continue
        out["scanned"].append({"obligation_id": r["obligation_id"], "run_id": r["run_id"],
                               "run_state": r["run_state"], "task_id": r["task_id"],
                               "task_state": r["task_state"], "attempt_id": r["attempt_id"],
                               "kind": r["kind"], "state": r["state"],
                               "blocking": r["state"] in lifecycle.OB_BLOCKING and r["kind"] != "tombstone"})
        attempts.setdefault(r["attempt_id"], r)
    if not reconcile:
        return out
    for attempt_id, r in attempts.items():
        entry = {"run_id": r["run_id"], "attempt_id": attempt_id}
        live = r["task_state"] in ("claimed", "running") and r["lease_expires_at"] is not None \
            and now < r["lease_expires_at"]
        if live:
            entry.update(outcome="skipped", reason="lease_live")
        else:
            try:
                res = obligations.reconcile_attempt(
                    store, r["run_id"], attempt_id, authorized_by=authorized_by,
                    request_id="recover:%s:reconcile:%s" % (request_id, attempt_id))
                entry.update(outcome="reconciled", seal_id=res["seal_id"], observation=res["observation"])
            except StoreError as exc:
                entry.update(outcome="error", code=exc.code, message=exc.message)
        out["reconciled"].append(entry)
    return out


def reconcile(store, *, request_id, session_probe, verifier, apply, probe_timeout_s, timer,
              requested_plans, reconcile_resources=False, authorized_by=None):
    """One pass. `request_id` correlates the pass for the caller; a pass is idempotent by the
    state it finds, not by that id - every write carries a request id derived from the state it
    was decided on, so the same decision from the same state is the same id."""
    _text(request_id)
    if probe_timeout_s is None:
        probe_timeout_s = DEFAULT_PROBE_TIMEOUT_S
    if isinstance(probe_timeout_s, bool) or not isinstance(probe_timeout_s, (int, float)) \
            or not 0 < probe_timeout_s <= MAX_PROBE_TIMEOUT_S:
        raise ValueError("probe_timeout_s must be a number in (0, %d]" % MAX_PROBE_TIMEOUT_S)
    requested = _check_requested(requested_plans)
    if reconcile_resources and not (isinstance(authorized_by, str) and authorized_by.strip()):
        raise ValueError("reconcile_resources=True needs authorized_by: who authorized touching resources")
    # the obligation phase comes first (plan 7.5): what it settles is what the task phases then see
    obligations_report = _obligation_phase(store, request_id=request_id, now=store.clock.now(),
                                           reconcile=bool(reconcile_resources and apply),
                                           authorized_by=authorized_by, reconcile_resources=bool(reconcile_resources))
    now = store.clock.now()
    seen = _scan(store, now, requested)
    plans = seen["plans"]
    problems = {r: p for r, p in plans.items() if p["status"] != "ok"}
    report = {"applied": bool(apply), "at": now, "tasks": [], "runs": [], "raced": [],
              "changed": False, "obligations": obligations_report,
              "plans": {r: {k: v for k, v in p.items() if k not in ("run_state", "run_state_reason")}
                        for r, p in plans.items()},
              "scanned": {"unfinished_executions": seen["unfinished_executions"],
                          "intended_effects": seen["intended_effects"],
                          "candidates": [c["task"]["task_id"] for c in seen["candidates"]],
                          "plan_problems": sorted(problems)}}
    # phase 2: every question is asked before anything is recorded; a task of a run whose plan
    # cannot be used, or that is itself waiting for a human, is not asked about at all
    planned = []
    for cand in seen["candidates"]:
        run_id = cand["task"]["run_id"]
        if run_id in problems:
            asked = {"answer": None, "evidence": {"plan": problems[run_id]["status"]}, "verdicts": {}}
            target = ("recovery_required", problems[run_id]["status"])
            planned.append((cand, asked, {"attempt": None, "effects": [], "target": target}, None))
        elif cand["run_state"] != "open" and cand["task"]["state"] in ("claimed", "running"):
            # the run is waiting for a person, so the task is not asked about - but its expired
            # lease is still a fact: it moves to recovery_required(lease_expired), nothing else
            # (no probe, attempt and effects untouched), so the task can be ended and the run
            # closed instead of waiting forever on a lease nobody will renew
            asked = {"answer": None, "evidence": {"blocked": "run_" + cand["run_state"],
                                                  "lease": "expired"}, "verdicts": {}}
            planned.append((cand, asked, {"attempt": None, "effects": [],
                                          "target": ("recovery_required", "lease_expired")}, None))
        elif cand["run_state"] != "open":
            planned.append((cand, None, None, "run_" + cand["run_state"]))
        else:
            asked = _ask(cand, session_probe, verifier, probe_timeout_s, timer)
            planned.append((cand, asked, _decide(cand, asked), None))
    # phase 3a: the runs whose plan cannot be used stop handing out work
    moved_runs = {}
    for run_id, item in sorted(problems.items()):
        rid_ = _run_request_id(run_id, item)
        entry = {"run_id": run_id, "from": "open", "to": "recovery_required", "reason": item["status"],
                 "request_id": rid_, "outcome": "planned"}
        if apply:
            hooks.point("recovery_before_record")
            changed = _record_run(store, run_id, item, rid_)
            entry["outcome"] = "raced" if changed else "applied"
            if changed:
                entry["changed"] = changed
                report["raced"].append(run_id)
            moved_runs[run_id] = not changed
        report["runs"].append(entry)
    # phase 3b: one write transaction per task
    for cand, asked, decision, blocked in planned:
        t, a, ex = cand["task"], cand["attempt"], cand["execution"]
        entry = {"task_id": t["task_id"], "run_id": t["run_id"], "attempt_id": a["attempt_id"],
                 "execution_id": ex["execution_id"] if ex else None, "from": t["state"],
                 "outcome": "planned"}
        if blocked:
            entry.update({"to": t["state"], "reason": t["state_reason"], "answer": None,
                          "evidence": {"blocked": blocked}, "attempt": None, "effects": [],
                          "outcome": "blocked", "request_id": None})
            report["tasks"].append(entry)
            continue
        rid_ = _request_id(cand, decision)
        entry.update({
            "to": decision["target"][0], "reason": decision["target"][1],
            "answer": asked["answer"], "evidence": asked["evidence"],
            "attempt": None if not decision["attempt"] else
            {"from": a["state"], "to": decision["attempt"][0], "reason": decision["attempt"][1]},
            "effects": [{"effect_id": e["effect_id"], "from": e["from"], "to": e["to"],
                         "answer": e["answer"], "deferred": e["deferred"]}
                        for e in decision["effects"]],
            "request_id": rid_})
        nothing = not decision["attempt"] and not _path(t["state"], t["state_reason"], decision["target"]) \
            and all(e["to"] == e["from"] for e in decision["effects"])
        if nothing:
            entry["outcome"] = "unchanged"
        elif apply:
            if t["run_id"] in problems:
                if not moved_runs.get(t["run_id"]):
                    entry["outcome"], entry["changed"] = "raced", ["run.state"]
                    report["raced"].append(t["task_id"])
                    report["tasks"].append(entry)
                    continue
                cand["run_state"] = "recovery_required"  # our own move of the run, just recorded
            hooks.point("recovery_before_record")
            moved = _record(store, cand, asked, decision, rid_)
            if moved:
                entry["outcome"], entry["changed"] = "raced", moved
                report["raced"].append(t["task_id"])
            else:
                entry["outcome"] = "applied"
        report["tasks"].append(entry)
    report["changed"] = any(e["outcome"] == "applied" for e in report["tasks"] + report["runs"]) \
        or any(r["outcome"] == "reconciled" for r in obligations_report["reconciled"])
    return report


# ── resolve: the explicit human decision (AC-6.6) ────────────────────────────────────────────
TASK_DECISIONS = ("ready", "failed", "cancelled")
ABANDONED = "abandoned_unstarted"  # reason of a never-started task cancelled by a run's closure
RUN_DECISIONS = ("open", "closed")
WAITING = ("needs_human", "recovery_required")
TERMINATING = ("failed", "cancelled")
MAX_NOTE = 4000


def _unresolved_effects(c, task_id):
    """EVERY unresolved effect (`intended`/`unknown`) of EVERY attempt of the task. Authoritative:
    this is the set a person must decide before the task is `ready` (AC-6.4), so it has no limit.
    Only what is SHOWN in a refusal is bounded (`store_mod.DETAIL_LIMIT`)."""
    return _all(c, "SELECT e.effect_id, e.attempt_id, e.kind, e.state FROM effects e "
                   "JOIN attempts a ON a.attempt_id = e.attempt_id WHERE a.task_id = ? "
                   "AND e.state IN ('intended','unknown') ORDER BY e.intended_at, e.rowid",
                (task_id,))


def resolve(store, *, request_id, resolved_by, decision, note, task_id, run_id, effects, result,
            attempt=None):
    """A person decides a task or run waiting in `needs_human` / `recovery_required`: a
    decision, who made it and why. There is no other way out. Idempotent by `request_id`.

    Reconciliation precedes execution. What a person may do:

    * `ready` (task) and `open` (run) only from `needs_human`, never from `recovery_required`
      (that state is left by `recover`). A task is made `ready` only when the person addressed
      every outstanding uncertainty: an attempt still open is declared lost on their word
      (`attempt="lost"`, journalled as human evidence - never a probe finding) and every
      unresolved effect intent is decided (`effects`: effect_id -> "done" | "not_done"). A run
      is reopened only when no task of it is still waiting (`recovery_required` /
      `needs_human`) and its stored plan is usable.
    * `failed` / `cancelled` (task) and `closed` (run, with a `result`, every task finished)
      from either state: an ADMINISTRATIVE end. It does not imply the worker stopped and does
      not reconcile anything: attempts stay as they were, effects stay unresolved (`effects`
      and `attempt` are refused), and the journal event says `administrative` and lists what
      was left unreconciled.

    Everything is checked in one write transaction; a refusal changes nothing."""
    store_mod._text("request_id", request_id)
    store_mod._text("resolved_by", resolved_by)
    if (task_id is None) == (run_id is None):
        raise ValueError("pass exactly one of task_id and run_id")
    if note is not None and (not isinstance(note, str) or len(note) > MAX_NOTE):
        raise ValueError("note must be a string of at most %d characters" % MAX_NOTE)
    decisions = TASK_DECISIONS if task_id is not None else RUN_DECISIONS
    if decision not in decisions:
        raise ValueError("decision for a %s is one of %s" % ("task" if task_id else "run",
                                                           ", ".join(decisions)))
    if effects is not None:
        if task_id is None or not isinstance(effects, dict) or any(
                not isinstance(k, str) or not k or v not in ("done", "not_done")
                for k, v in effects.items()):
            raise ValueError("effects maps effect ids of a task to 'done' or 'not_done'")
        if decision != "ready":
            raise ValueError("effects are decided only by a resolve to ready; an administrative "
                             "end leaves every effect unresolved")
    if attempt is not None:
        if attempt != "lost" or task_id is None or decision != "ready":
            raise ValueError("attempt is 'lost', and only for resolving a task to ready; an "
                             "administrative end leaves the attempt as it is")
    if task_id is not None and result is not None:
        raise ValueError("a result is for closing a run")
    if run_id is not None:
        if decision == "closed" and result not in lifecycle.RUN_RESULTS:
            raise ValueError("closing a run needs a result: %s" % ", ".join(lifecycle.RUN_RESULTS))
        if decision == "open" and result is not None:
            raise ValueError("a result is for closing a run")
    payload = {"task_id": task_id, "run_id": run_id, "resolved_by": resolved_by, "decision": decision,
               "note": note, "effects": effects, "result": result}
    if attempt is not None:  # keeps every earlier request's fingerprint unchanged
        payload["attempt"] = attempt
    with store._write() as c:
        fp, seen = store._seen(c, request_id, "resolve", payload)
        if seen is not None:
            return seen
        now = store.clock.now()
        if task_id is not None:
            out = _resolve_task(store, c, now, request_id, task_id, resolved_by, decision, note,
                                effects or {}, attempt)
        else:
            out = _resolve_run(store, c, now, request_id, run_id, resolved_by, decision, note, result)
        return store._remember(c, request_id, "resolve", fp, out)


def _refuse(task, decision, message, **detail):
    raise StoreError("invalid_transition", message,
                     dict({"entity": "task", "id": task["task_id"], "from": task["state"],
                           "to": decision}, **detail))


def _resolve_task(store, c, now, request_id, task_id, resolved_by, decision, note, effects,
                  attempt_decision):
    task = store._task_for_update(c, task_id, "resolve")
    # the parent run is read in this same write transaction (AC-6.7): nothing is resolved in a
    # closed run, and a person makes a task ready only while its run is open
    run_state = _one(c, "SELECT state FROM runs WHERE run_id = ?", (task["run_id"],))["state"]
    if run_state == "closed":
        _refuse(task, decision, "run %r is closed; nothing in a closed run is resolved" % task["run_id"],
                reason="run_closed", run_id=task["run_id"], run_state=run_state)
    if decision == "ready" and run_state != "open":
        _refuse(task, decision, "run %r is %s: a task is made ready only while its run is open; end "
                "the task administratively (failed|cancelled) or reconcile the run first"
                % (task["run_id"], run_state), reason="run_not_open", run_id=task["run_id"],
                run_state=run_state)
    if task["state"] not in WAITING:
        _refuse(task, decision, "task %r is %s; only a task waiting for a human is resolved"
                % (task_id, task["state"]))
    if decision == "ready" and task["state"] == "recovery_required":
        _refuse(task, decision, "task %r is recovery_required: reconciliation (recover) makes a "
                "task ready, a person cannot; end it administratively (failed|cancelled) instead"
                % task_id, reason="reconciliation_required")
    lifecycle.check("task", task["state"], decision, ref=task_id)
    # G2 (an administrative end) and G4 (ready): a human decision never discharges a resource obligation
    store_mod._obligation_gate(c, "resolve", task_id=task_id, retired=decision == "ready")
    if task["lease_expires_at"] is not None and now < task["lease_expires_at"]:
        _refuse(task, decision, "task %r still holds a lease in force until %s; a person does not "
                "override a live lease" % (task_id, task["lease_expires_at"]),
                reason="lease_in_force", expires_at=task["lease_expires_at"])
    ev = dict(run_id=task["run_id"], task_id=task_id, request_id=request_id)
    attempt = _one(c, "SELECT * FROM attempts WHERE task_id = ? ORDER BY seq DESC LIMIT 1", (task_id,))
    open_attempt = attempt is not None and attempt["state"] in ("claimed", "running")
    human = {"source": "human", "resolved_by": resolved_by, "note": note}
    decided, attempt_out, extra = [], None, {}
    if decision == "ready":
        # explicit addressing: every uncertainty named by the person, nothing decided for them
        if open_attempt and attempt_decision != "lost":
            _refuse(task, decision, "task %r has an attempt that was never observed to end (%s, %s); "
                    "declare it lost (attempt='lost') or end the task administratively"
                    % (task_id, attempt["attempt_id"], attempt["state"]),
                    reason="attempt_unresolved", attempt_id=attempt["attempt_id"])
        if not open_attempt and attempt_decision is not None:
            _refuse(task, decision, "task %r has no open attempt to declare lost" % task_id,
                    reason="attempt_not_open")
        left = [e for e in _unresolved_effects(c, task_id) if e["effect_id"] not in effects]
        if left:
            shown = left[:store_mod.DETAIL_LIMIT]
            _refuse(task, decision, "task %r has effects whose outcome is not decided (%s); decide "
                    "each one (effects=) before making it ready"
                    % (task_id, store_mod._more([e["effect_id"] for e in shown], len(left))),
                    reason="effect_unresolved", effects=shown, total=len(left),
                    truncated=len(left) > store_mod.DETAIL_LIMIT)
        for effect_id, outcome in sorted(effects.items()):
            ef = _one(c, "SELECT * FROM effects WHERE effect_id = ? AND attempt_id IN "
                         "(SELECT attempt_id FROM attempts WHERE task_id = ?)", (effect_id, task_id))
            if ef is None:
                raise StoreError("not_found", "no effect %r on task %r" % (effect_id, task_id),
                                 {"effect_id": effect_id, "task_id": task_id})
            if ef["state"] not in ("intended", "unknown"):
                raise StoreError("conflict", "effect %r is already %s; its outcome is recorded once"
                                 % (effect_id, ef["state"]),
                                 {"effect_id": effect_id, "state": ef["state"]})
            c.execute("UPDATE effects SET state = ?, evidence = ?, resolved_at = ? WHERE effect_id = ?",
                      (outcome, canonical.dumps(human), now, effect_id))
            store._journal(c, now, "recovery.effect_resolved",
                           {"effect_id": effect_id, "task_id": task_id, "attempt_id": ef["attempt_id"],
                            "from": ef["state"], "to": outcome, "evidence": human, "resolved_at": now},
                           attempt_id=ef["attempt_id"], **ev)
            decided.append({"effect_id": effect_id, "to": outcome})
        if open_attempt:
            lifecycle.check("attempt", attempt["state"], "lost", "execution_unobservable",
                            ref=attempt["attempt_id"])
            c.execute("UPDATE attempts SET state = 'lost', state_reason = 'execution_unobservable', "
                      "ended_at = ? WHERE attempt_id = ?", (now, attempt["attempt_id"]))
            store._journal(c, now, "recovery.attempt_resolved",
                           {"attempt_id": attempt["attempt_id"], "task_id": task_id,
                            "from": attempt["state"], "to": "lost", "reason": "execution_unobservable",
                            "answer": "human", "evidence": dict(human, decision=decision),
                            "resolved_at": now}, attempt_id=attempt["attempt_id"], **ev)
            attempt_out = {"attempt_id": attempt["attempt_id"], "from": attempt["state"], "to": "lost"}
    else:  # administrative end: nothing is reconciled, nothing is hidden
        extra = {"administrative": True, "unreconciled": store_mod._unreconciled(c, task_id=task_id)}
    c.execute("UPDATE tasks SET state = ?, state_reason = NULL, lease_holder = NULL, "
              "lease_token = NULL, lease_worktree = NULL, lease_acquired_at = NULL, "
              "lease_expires_at = NULL WHERE task_id = ?", (decision, task_id))
    hooks.point("mid_txn_after_state")
    store._journal(c, now, "task.resolved",
                   dict({"task_id": task_id, "run_id": task["run_id"], "from": task["state"],
                         "to": decision, "resolved_by": resolved_by, "decision": decision,
                         "note": note, "attempt": attempt_out, "effects": decided,
                         "resolved_at": now}, **extra),
                   attempt_id=attempt["attempt_id"] if attempt else None, **ev)
    hooks.point("mid_txn_after_event")
    return dict({"task_id": task_id, "from": task["state"], "to": decision, "resolved_by": resolved_by,
                 "attempt": attempt_out, "effects": decided}, **extra)


def _resolve_run(store, c, now, request_id, run_id, resolved_by, decision, note, result):
    run = store._run_for_update(c, run_id, "resolve")
    if run["state"] not in WAITING:
        raise StoreError("invalid_transition",
                         "run %r is %s; only a run waiting for a human is resolved"
                         % (run_id, run["state"]),
                         {"entity": "run", "id": run_id, "from": run["state"], "to": decision})
    if decision == "open" and run["state"] == "recovery_required":
        raise StoreError("invalid_transition",
                         "run %r is recovery_required: a person cannot reopen it; end it "
                         "administratively (closed)" % run_id,
                         {"entity": "run", "id": run_id, "from": run["state"], "to": decision,
                          "reason": "reconciliation_required"})
    lifecycle.check("run", run["state"], decision, ref=run_id)
    if decision == "closed":
        store_mod._obligation_gate(c, "resolve", run_id=run_id)  # G5
    extra = {}
    if decision == "open":
        waiting, total, truncated = store_mod._bounded(
            c, "task_id, ref, state", "tasks WHERE run_id = ? AND state IN "
            "('recovery_required','needs_human')", (run_id,), "rowid")
        if total:
            raise StoreError("invalid_transition",
                             "run %r cannot be reopened while tasks of it still wait for "
                             "reconciliation or a person; reconcile or resolve them first" % run_id,
                             {"entity": "run", "id": run_id, "from": run["state"], "to": "open",
                              "reason": "tasks_unreconciled", "tasks": waiting, "total": total,
                              "truncated": truncated})
        status = _plan_status(c, run)
        if status != "ok":
            raise StoreError("plan_invalid",
                             "run %r cannot be reopened: its stored plan is unusable (%s)"
                             % (run_id, status), {"run_id": run_id, "status": status,
                                                   "reason": status})
        c.execute("UPDATE runs SET state = 'open', state_reason = NULL WHERE run_id = ?", (run_id,))
    else:
        if result not in lifecycle.ADMIN_CLOSE_RESULTS:
            # a run is resolved only while it waits for a person, so this close is administrative:
            # nothing was reconciled and it never claims the work completed (AC-6.8)
            raise StoreError("invalid_transition",
                             "an administrative close records %s, never %r: nothing was reconciled"
                             % (" or ".join(lifecycle.ADMIN_CLOSE_RESULTS), result),
                             {"entity": "run", "id": run_id, "from": run["state"], "to": "closed",
                              "reason": "completed_not_administrative", "result": result})
        outstanding, total, truncated = store_mod._bounded(
            c, "task_id, ref, state", "tasks WHERE run_id = ? AND state IN "
            "('claimed','running','recovery_required','needs_human')", (run_id,), "rowid")
        if total:
            raise StoreError("invalid_transition",
                             "run %r still has tasks in flight or waiting (claimed, running, "
                             "recovery_required, needs_human); end or reconcile each one first - "
                             "a run is not closed over work it would hide" % run_id,
                             {"entity": "run", "id": run_id, "from": run["state"], "to": "closed",
                              "open_tasks": outstanding, "total": total, "truncated": truncated})
        # classification is by actual execution history, never by state alone (AC-6.8): a pending
        # task with ANY attempt ever created is not "unstarted" and blocks the close
        pending = _all(c, "SELECT task_id, ref FROM tasks WHERE run_id = ? AND state = 'pending' "
                          "ORDER BY rowid", (run_id,))
        with_history = [t for t in pending if _one(
            c, "SELECT 1 AS n FROM attempts WHERE task_id = ? LIMIT 1", (t["task_id"],)) is not None]
        if with_history:
            raise StoreError("invalid_transition",
                             "run %r has pending tasks that already have attempts; a task with "
                             "execution history is never abandoned as unstarted" % run_id,
                             {"entity": "run", "id": run_id, "from": run["state"], "to": "closed",
                              "reason": "attempts_exist",
                              "tasks": with_history[:store_mod.DETAIL_LIMIT],
                              "total": len(with_history),
                              "truncated": len(with_history) > store_mod.DETAIL_LIMIT})
        abandoned = []
        for t in pending:  # never executed: explicitly abandoned, one replayable event each
            lifecycle.check("task", "pending", "cancelled", ABANDONED, ref=t["task_id"])
            c.execute("UPDATE tasks SET state = 'cancelled', state_reason = ? WHERE task_id = ? "
                      "AND state = 'pending'", (ABANDONED, t["task_id"]))
            store._journal(c, now, "task.resolved",
                           {"task_id": t["task_id"], "run_id": run_id, "from": "pending",
                            "to": "cancelled", "reason": ABANDONED, "resolved_by": resolved_by,
                            "decision": "cancelled", "note": note, "attempt": None, "effects": [],
                            "administrative": True, "closed_with_run": True,
                            "unreconciled": store_mod._nothing_unreconciled(), "resolved_at": now},
                           run_id=run_id, task_id=t["task_id"], request_id=request_id)
            abandoned.append({"task_id": t["task_id"], "ref": t["ref"]})
        # `ready` tasks were reconciled and not re-claimed: left exactly as they are, in a run that
        # can no longer hand them out, with their whole attempt history set down beside the close
        ready = []
        for t in _all(c, "SELECT task_id, ref FROM tasks WHERE run_id = ? AND state = 'ready' "
                         "ORDER BY rowid", (run_id,)):
            ready.append(dict(t, attempts=[dict(a) for a in _all(
                c, "SELECT attempt_id, seq, state FROM attempts WHERE task_id = ? ORDER BY seq",
                (t["task_id"],))]))
        extra = {"administrative": True, "unreconciled": store_mod._unreconciled(c, run_id=run_id),
                 "abandoned": abandoned, "ready": ready}
        c.execute("UPDATE runs SET state = 'closed', state_reason = NULL, result = ?, closed_at = ? "
                  "WHERE run_id = ?", (result, now, run_id))
    hooks.point("mid_txn_after_state")
    store._journal(c, now, "run.resolved",
                   dict({"run_id": run_id, "from": run["state"], "to": decision,
                         "resolved_by": resolved_by, "decision": decision, "note": note,
                         "result": result, "resolved_at": now}, **extra),
                   run_id=run_id, request_id=request_id)
    hooks.point("mid_txn_after_event")
    return dict({"run_id": run_id, "from": run["state"], "to": decision, "result": result}, **extra)
