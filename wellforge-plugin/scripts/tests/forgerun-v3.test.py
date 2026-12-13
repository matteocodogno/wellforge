#!/usr/bin/env python3
"""forgerun schema v3 (WF-009 T1, specs/20261211-headless-runner plan 3 and 17 R3/R4/R11).

The headless runner's state beside WF-007's: run requests, task specs and edges, approvals, budgets,
attempt deadlines, usage snapshots, deliveries, run heads and the node journal; the transitions
requeue (failed -> ready), cancel_queued (ready|pending -> cancelled) and reopen_run
(recovery_required -> open), each guard inside its own write transaction; the read queries. Every
refusal is shown to write nothing; every mutating call is idempotent by request id; the journal
replays to the same rows. Immutability is tried by direct SQL, as a script would.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-v3.test.py
"""
import os
import re
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import canonical, lifecycle, migrations, replay  # noqa: E402
from forgerun.errors import CODES, StoreError  # noqa: E402

C = T.Checker("forgerun-v3")
ROOT = T.make_tmp()
SHA_A, SHA_B, SHA_C = "a" * 40, "b" * 40, "c" * 40
DIG1, DIG2 = "1" * 64, "2" * 64
_n = [0]


def rid(tag="v3"):
    _n[0] += 1
    return "%s-%d" % (tag, _n[0])


def snap(w):
    c = w.raw()
    try:
        return T.v3_snapshot(c)
    finally:
        c.close()


def unchanged(w, desc, code, fn):
    """fn() is refused with `code` and not one row of any table moved."""
    before = snap(w)
    e = C.raises(desc, code, fn)
    C.check("%s: nothing written" % desc, snap(w) == before, True)
    return e


def reason(e):
    return None if e is None else e.detail.get("reason")


def spec(w, task_id, max_attempts=2, kind="harness", **more):
    return w.s.add_task_spec(request_id=rid(), task_id=task_id, kind=kind, procedure="native-execute",
                             footprint={"paths": ["src/**"], "resources": []},
                             retry_class=["harness_transient"], max_attempts=max_attempts, **more)


def fail(w, k):
    w.s.complete(request_id=rid(), task_id=k["task_id"], holder=k["holder"], token=k["token"], outcome="failed")


def failed_task(w, max_attempts=2):
    t = w.task()
    spec(w, t, max_attempts)
    k = w.lease(t)
    fail(w, k)
    return t, k


def requeue(w, t, eligible=True, why="harness_transient", request_id=None):
    return w.s.requeue(request_id=request_id or rid(), task_id=t, eligible=eligible, policy_reason=why)


def task_state(w, t):
    c = w.raw()
    try:
        return tuple(c.execute("SELECT state, state_reason FROM tasks WHERE task_id = ?", (t,)).fetchone())
    finally:
        c.close()


def raw_exec(w, sql, *args):
    c = w.raw()
    try:
        c.execute(sql, args)
        return None
    except sqlite3.Error as exc:
        return str(exc)
    finally:
        c.close()


SEEN_TYPES = set()


def replay_ok(w, desc, run_id=None):
    c = w.raw()
    SEEN_TYPES.update(r_[0] for r_ in c.execute("SELECT DISTINCT type FROM journal"))
    c.close()
    r = w.s.replay(run_id)
    C.check(desc, (r["identical"], r["differences"], r["problems"]), (True, [], []))


# ══ 1. the schema: version, tables, the v3 contract ══════════════════════════════════════════════
w = T.World(ROOT, "schema")
C.check("a new store is at schema version 4 (v3 and the additive v4)", (migrations.SCHEMA_VERSION, w.s.info()["schema_version"]), (4, 4))
raw = w.raw()
have = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
C.check("the ten v3 tables exist", sorted(have & set(T.V3_TABLES)), sorted(T.V3_TABLES))
meta = dict(raw.execute("SELECT key, value FROM meta"))
C.check("meta records the v3 contract", meta.get("schema_contract_v3"), migrations.contract_v3(raw))
C.check("the v2 contract is unchanged by v3", meta.get("schema_contract"), migrations.contract(raw))
C.check("the v3 objects cover every v3 table, index and trigger",
        sorted(n for t, n in migrations.V3_OBJECTS if t == "table"), sorted(T.V3_TABLES))
C.check("v3 adds no object to a v1 or v2 table's name set",
        set(n for _, n in migrations.V3_OBJECTS) & set(n for _, n in migrations.V2_OBJECTS), set())
C.check("doctor is green on a v3 store", w.s.doctor()["ok"], True)
C.check("new error codes are in the closed set",
        {"approval_stale", "approval_conflict", "approval_mismatch", "request_conflict", "dependency_cycle"} <= CODES, True)
C.check("new fact kinds", [k for k in ("attempt_summary", "cancel_requested", "termination_verified", "reconciled",
                                       "delivery", "approval", "refusal") if k in lifecycle.FACT_KINDS],
        ["attempt_summary", "cancel_requested", "termination_verified", "reconciled", "delivery", "approval", "refusal"])
for kind in ("attempt_summary", "cancel_requested", "termination_verified", "reconciled", "delivery", "approval",
             "refusal"):
    C.check("record_fact accepts %s" % kind,
            w.s.record_fact(request_id=rid(), run_id=w.run_id, kind=kind, data={"x": 1})["kind"], kind)
# a dropped or altered v3 guard is detected by the next write and by doctor
for trig in ("run_request_no_update", "approval_decided_immutable", "usage_no_delete", "node_journal_no_update"):
    sql = raw.execute("SELECT sql FROM sqlite_master WHERE name = ?", (trig,)).fetchone()[0]
    raw.execute("DROP TRIGGER %s" % trig)
    e = C.raises("dropping v3 guard %s: the next write is store_corrupted" % trig, "store_corrupted", lambda: w.task())
    C.check("... naming the v3 contract (%s)" % trig, e and e.detail.get("contract"), "v3")
    C.check("... and doctor fails (%s)" % trig, w.s.doctor()["ok"], False)
    raw.execute(sql)
    C.check("restoring %s makes the store whole again" % trig, bool(w.task()), True)
raw.execute("DROP TRIGGER approval_insert")
raw.execute(migrations.V3[[i for i, s in enumerate(migrations.V3) if "approval_insert " in s][0]].replace(
    "NOT ((NEW.state", "NOT ((1=1 AND NEW.state"))
C.raises("a v3 guard altered in place is store_corrupted", "store_corrupted", lambda: w.task())
raw.execute("DROP TRIGGER approval_insert")
raw.execute([s for s in migrations.V3 if "TRIGGER approval_insert " in s][0])
raw.execute("UPDATE meta SET value = 'x' WHERE key = 'schema_contract_v3'")
C.raises("a missing or wrong recorded v3 contract is store_corrupted", "store_corrupted", lambda: w.task())
raw.execute("UPDATE meta SET value = ? WHERE key = 'schema_contract_v3'", (migrations.contract_v3(raw),))
raw.execute("CREATE TABLE IF NOT EXISTS stray (x)")
C.check("an unrelated table does not touch the contracts", bool(w.task()), True)
raw.close()

# ══ 2. lifecycle: the three new rows, each with its own reason ═══════════════════════════════════
for ent, frm, to, rsn, op in (("task", "failed", "ready", "retry", "requeue"),
                              ("task", "ready", "cancelled", "cancelled_queued", "cancel_queued"),
                              ("run", "recovery_required", "open", "reconciled", "reopen_run")):
    C.check("%s %s -> %s is a row, by %s" % (ent, frm, to, op), lifecycle.TRANSITIONS[ent].get((frm, to)), op)
    C.check("%s %s -> %s with %s is legal" % (ent, frm, to, rsn), lifecycle.check(ent, frm, to, rsn), None)
    for bad in (None, "lease_expired", "abandoned_unstarted"):
        try:
            lifecycle.check(ent, frm, to, bad)
            got = None
        except StoreError as e:
            got = e.code
        C.check("%s %s -> %s with reason %r is refused" % (ent, frm, to, bad), got, "invalid_transition")
C.check("no other terminal-leaving row: only failed -> ready leaves a terminal task state",
        sorted(p for p in lifecycle.TRANSITIONS["task"] if p[0] in lifecycle.TERMINAL["task"]), [("failed", "ready")])
C.check("resolve still cannot reopen a recovery_required run (only reopen_run)",
        sorted(f for (f, t), op in lifecycle.TRANSITIONS["run"].items() if t == "open" and "resolve" in op),
        ["needs_human"])

# ══ 3. requeue ═══════════════════════════════════════════════════════════════════════════════════
w = T.World(ROOT, "requeue")
t, k = failed_task(w)
before_attempts = w.s.get_run(w.run_id)
r = requeue(w, t, request_id="rq-1")
C.check("requeue: failed -> ready", (r["from"], r["to"], r["attempts"]), ("failed", "ready", 1))
C.check("requeue keeps the reason on the row", task_state(w, t), ("ready", "retry"))
raw = w.raw()
C.check("requeue creates no attempt", raw.execute("SELECT COUNT(*) FROM attempts WHERE task_id = ?", (t,)).fetchone()[0], 1)
C.check("the terminal attempt is untouched", raw.execute("SELECT state FROM attempts WHERE task_id = ?", (t,)).fetchone()[0],
        "failed")
raw.close()
C.check("the same request id returns the recorded result", requeue(w, t, request_id="rq-1"), r)
C.raises("the same request id with another payload is conflict", "conflict",
         lambda: requeue(w, t, why="other", request_id="rq-1"))
c2 = w.s.claim(request_id=rid(), task_id=t, holder="w", duration_s=600)
C.check("the next claim makes attempt 2 with a new fence token", (c2["seq"], c2["token"]), (2, 2))
w.s.bind_execution(request_id=rid(), task_id=t, holder="w", token=2, execution_id="x2-" + t)
fail(w, {"task_id": t, "holder": "w", "token": 2})
e = unchanged(w, "requeue at the attempt bound (2 of 2)", "invalid_transition", lambda: requeue(w, t))
C.check("... reason attempts_exhausted", (reason(e), e and e.detail.get("attempts"), e and e.detail.get("max_attempts")),
        ("attempts_exhausted", 2, 2))
t1, _ = failed_task(w, max_attempts=1)
C.check("max_attempts 1: no retry at all", reason(unchanged(w, "requeue with max_attempts 1", "invalid_transition",
                                                            lambda: requeue(w, t1))), "attempts_exhausted")
t3, _ = failed_task(w, max_attempts=3)
requeue(w, t3)
C.check("max_attempts 3 allows a requeue after one attempt", task_state(w, t3), ("ready", "retry"))
# not eligible
t, k = failed_task(w)
e = unchanged(w, "requeue with eligible=False", "invalid_transition", lambda: requeue(w, t, eligible=False, why="policy_violation"))
C.check("... reason not_eligible, policy reason kept", (reason(e), e and e.detail.get("policy_reason")),
        ("not_eligible", "policy_violation"))
for bad in (1, "true", None):
    C.raises("eligible must be a bool, not %r" % (bad,), "ValueError: eligible must be a bool (the retry policy's verdict)",
             lambda bad=bad: w.s.requeue(request_id=rid(), task_id=t, eligible=bad, policy_reason="x"))
for bad in ("", None, 3):
    try:
        w.s.requeue(request_id=rid(), task_id=t, eligible=True, policy_reason=bad)
        got = "no error"
    except ValueError:
        got = "ValueError"
    C.check("a policy reason is required (%r)" % (bad,), got, "ValueError")
try:
    w.s.requeue(rid(), t, True, "x")  # noqa
    got = "positional accepted"
except TypeError:
    got = "TypeError"
C.check("requeue is keyword-only", got, "TypeError")
# not from any state but failed
for st in ("succeeded", "cancelled"):
    tt = w.task()
    spec(w, tt)
    kk = w.lease(tt)
    w.s.complete(request_id=rid(), task_id=tt, holder="w", token=kk["token"], outcome=st)
    unchanged(w, "requeue of a %s task" % st, "invalid_transition", lambda tt=tt: requeue(w, tt))
tt = w.task()
spec(w, tt)
unchanged(w, "requeue of a pending task", "invalid_transition", lambda: requeue(w, tt))
kk = w.lease(tt)
unchanged(w, "requeue of a running task", "invalid_transition", lambda: requeue(w, tt))
C.raises("requeue of an unknown task", "not_found", lambda: requeue(w, "task-nope"))
# no task spec
tn = w.task()
fail(w, w.lease(tn))
C.check("no task spec: refused", reason(unchanged(w, "requeue without a task spec", "invalid_transition",
                                                  lambda: requeue(w, tn))), "task_spec_missing")
# the last attempt not terminal: an administrative end from recovery_required leaves it running
ta = w.task()
spec(w, ta)
ka = w.lease(ta, dur=60)
w.clock.advance(120)
C.raises("an expired lease is detected", "lease_expired",
         lambda: w.s.renew(request_id=rid(), task_id=ta, holder="w", token=ka["token"]))
w.s.resolve(request_id=rid(), resolved_by="alice", decision="failed", task_id=ta)
C.check("the administrative end left the attempt running", task_state(w, ta)[0], "failed")
e = unchanged(w, "requeue while the last attempt is still running", "invalid_transition", lambda: requeue(w, ta))
C.check("... reason attempt_not_terminal", reason(e), "attempt_not_terminal")
# the same on a second attempt: the first one is terminal, the LAST one decides
tb = w.task()
spec(w, tb, max_attempts=3)
fail(w, w.lease(tb))
requeue(w, tb)
kb = w.lease(tb, dur=60)
w.clock.advance(120)
C.raises("the second attempt's lease expires", "lease_expired",
         lambda: w.s.renew(request_id=rid(), task_id=tb, holder="w", token=kb["token"]))
w.s.resolve(request_id=rid(), resolved_by="alice", decision="failed", task_id=tb)
e = unchanged(w, "requeue while the second (last) attempt is running, the first terminal", "invalid_transition",
              lambda: requeue(w, tb))
C.check("... reason attempt_not_terminal, naming the last attempt", (reason(e), e and (e.detail.get("attempt") or {}).get("seq")),
        ("attempt_not_terminal", 2))
replay_ok(w, "requeue: the store replays identically (whole store)")
replay_ok(w, "requeue: the run replays identically", w.run_id)
# from here on states are built by direct SQL (replay is not expected to agree)
# an unresolved effect, on the last attempt and on an earlier one
for where in ("last", "earlier"):
    te = w.task()
    spec(w, te, max_attempts=3)
    k1 = w.lease(te)
    w.s.record_effect_intent(request_id=rid(), task_id=te, holder="w", token=k1["token"], effect_id="eff-%s-1" % where,
                             kind="commit", intent={"m": 1}, verification={"v": 1})
    w.s.confirm_effect(request_id=rid(), task_id=te, holder="w", token=k1["token"], effect_id="eff-%s-1" % where,
                       outcome="done", evidence={"ok": 1})
    fail(w, k1)
    if where == "earlier":
        requeue(w, te)
        fail(w, w.lease(te))
    for st in ("unknown", "intended"):
        raw_exec(w, "UPDATE effects SET state = ? WHERE effect_id = ?", st, "eff-%s-1" % where)
        e = unchanged(w, "requeue with an %s effect on the %s attempt" % (st, where), "invalid_transition",
                      lambda te=te: requeue(w, te))
        C.check("... reason effect_unresolved (%s, %s)" % (where, st), (reason(e), e and e.detail.get("total")),
                ("effect_unresolved", 1))
    raw_exec(w, "UPDATE effects SET state = 'not_done' WHERE effect_id = ?", "eff-%s-1" % where)
    C.check("a decided effect does not block (%s)" % where, requeue(w, te)["to"], "ready")
# an unsettled obligation (blocking, and retired)
for st in ("open", "held", "unknown", "retired"):
    to = w.task()
    spec(w, to)
    ko = w.lease(to)
    fail(w, ko)
    w.raw_binding(ko["attempt_id"])
    raw = w.raw()
    T.without_trigger(raw, "ob_insert_live", lambda: T.ob_insert(raw, ko, "ob-rq-" + st, name="n-rq-" + st))
    if st == "held":
        raw.execute("UPDATE resource_obligations SET state = 'held', revision = 1, object_id = 'obj', ever_held = 1 "
                    "WHERE obligation_id = ?", ("ob-rq-held",))
    elif st == "unknown":
        raw.execute("UPDATE resource_obligations SET state = 'unknown', revision = 1 WHERE obligation_id = ?",
                    ("ob-rq-unknown",))
    elif st == "retired":
        if not raw.execute("SELECT 1 FROM runtime_retirements").fetchone():
            raw.close()
            w.raw_retirement()
            raw = w.raw()
        raw.execute("UPDATE resource_obligations SET state = 'retired', revision = 1 WHERE obligation_id = ?",
                    ("ob-rq-retired",))
    raw.close()
    e = unchanged(w, "requeue with a %s obligation" % st, "resource_obligation_open", lambda to=to: requeue(w, to))
    C.check("... it is named (%s)" % st, e and [o["obligation_id"] for o in e.detail["obligations"]], ["ob-rq-" + st])
    if st != "retired":
        raw = w.raw()
        raw.execute("UPDATE resource_obligations SET state = 'released', revision = revision + 1, object_id = "
                    "COALESCE(object_id, 'obj'), ever_held = 1 WHERE obligation_id = ?", ("ob-rq-" + st,))
        raw.close()
        C.check("a released obligation does not block (%s)" % st, requeue(w, to)["to"], "ready")
# the database backstop: a direct UPDATE to ready over a blocking obligation is refused by g4
C.check("direct SQL cannot move a failed task with a retired obligation to ready",
        "resource_obligation_open/g4_ready" in (raw_exec(w, "UPDATE tasks SET state = 'ready' WHERE task_id = ?", to) or ""),
        True)
# the run must be open
tr, _ = failed_task(w)
raw_exec(w, "UPDATE runs SET state = 'recovery_required', state_reason = 'plan_missing' WHERE run_id = ?", w.run_id)
C.check("requeue in a run that is not open", reason(unchanged(w, "requeue in a recovery_required run", "invalid_transition",
                                                              lambda: requeue(w, tr))), "run_not_open")
raw_exec(w, "UPDATE runs SET state = 'open', state_reason = NULL WHERE run_id = ?", w.run_id)

# ══ 4. cancel_queued ═════════════════════════════════════════════════════════════════════════════
w = T.World(ROOT, "cancel")
t, _ = failed_task(w)
requeue(w, t)
r = w.s.cancel_queued(request_id="cq-1", task_id=t)
C.check("a ready task is cancelled with cancelled_queued", (r["from"], r["to"], r["reason"], task_state(w, t)),
        ("ready", "cancelled", "cancelled_queued", ("cancelled", "cancelled_queued")))
C.check("the same request id returns the recorded result", w.s.cancel_queued(request_id="cq-1", task_id=t), r)
tp = w.task()
r = w.s.cancel_queued(request_id=rid(), task_id=tp)
C.check("a pending task that never ran: pending -> cancelled, abandoned_unstarted", (r["from"], task_state(w, tp)),
        ("pending", ("cancelled", "abandoned_unstarted")))
replay_ok(w, "cancel_queued: the store replays identically")
tk = w.task()
kk = w.lease(tk, bind=False)
e = unchanged(w, "cancel_queued of a claimed task", "invalid_transition", lambda: w.s.cancel_queued(request_id=rid(), task_id=tk))
C.check("... refused by cancel_queued itself, as not queued (not by the table's reason)",
        (e is not None and "only a queued task" in str(e), e and e.detail.get("from")), (True, "claimed"))
w.s.bind_execution(request_id=rid(), task_id=tk, holder="w", token=kk["token"], execution_id="x-" + tk)
e = unchanged(w, "cancel_queued of a running task", "invalid_transition", lambda: w.s.cancel_queued(request_id=rid(), task_id=tk))
C.check("... refused by cancel_queued itself, as not queued (not by the table's reason)",
        (e is not None and "only a queued task" in str(e), e and e.detail.get("from")), (True, "running"))
fail(w, kk)
unchanged(w, "cancel_queued of a failed task", "invalid_transition", lambda: w.s.cancel_queued(request_id=rid(), task_id=tk))
th = w.task()
fail(w, w.lease(th))
raw_exec(w, "UPDATE tasks SET state = 'pending' WHERE task_id = ?", th)
C.check("a pending task with attempts is not unstarted",
        reason(unchanged(w, "cancel_queued of a pending task with history", "invalid_transition",
                         lambda: w.s.cancel_queued(request_id=rid(), task_id=th))), "attempts_exist")
raw_exec(w, "UPDATE tasks SET state = 'failed' WHERE task_id = ?", th)
tq = w.task()
raw_exec(w, "UPDATE runs SET state = 'closed', result = 'partial' WHERE run_id = ?", w.run_id)
C.check("nothing is cancelled in a closed run", reason(unchanged(w, "cancel_queued in a closed run", "invalid_transition",
                                                                 lambda: w.s.cancel_queued(request_id=rid(), task_id=tq))),
        "run_closed")

# ══ 5. reopen_run ════════════════════════════════════════════════════════════════════════════════
w = T.World(ROOT, "reopen")
tw = w.task()
kw = w.lease(tw)
fail(w, kw)
th = w.task()


def to_recovery(w):
    raw_exec(w, "UPDATE runs SET state = 'recovery_required', state_reason = 'plan_missing' WHERE run_id = ?", w.run_id)


e = unchanged(w, "reopen of an open run", "invalid_transition",
              lambda: w.s.reopen_run(request_id=rid(), run_id=w.run_id, reconciled_by="runner:501"))
to_recovery(w)
e = unchanged(w, "resolve still cannot reopen a recovery_required run", "invalid_transition",
              lambda: w.s.resolve(request_id=rid(), resolved_by="alice", decision="open", run_id=w.run_id))
C.check("... resolve's own refusal (reconciliation_required), not only the table's reason", reason(e),
        "reconciliation_required")
raw_exec(w, "UPDATE tasks SET state = 'recovery_required', state_reason = 'crash_detected' WHERE task_id = ?", th)
e = unchanged(w, "reopen while a task is recovery_required", "invalid_transition",
              lambda: w.s.reopen_run(request_id=rid(), run_id=w.run_id, reconciled_by="runner:501"))
C.check("... reason tasks_unreconciled, the task named", (reason(e), e and [x["task_id"] for x in e.detail["tasks"]]),
        ("tasks_unreconciled", [th]))
raw_exec(w, "UPDATE tasks SET state = 'needs_human', state_reason = 'execution_status_unknown' WHERE task_id = ?", th)
# a blocking obligation of an attempt of the run
w.raw_binding(kw["attempt_id"])
raw = w.raw()
T.without_trigger(raw, "ob_insert_live", lambda: T.ob_insert(raw, dict(kw), "ob-reopen", name="n-reopen"))
raw.close()
e = unchanged(w, "reopen with an unsettled obligation", "resource_obligation_open",
              lambda: w.s.reopen_run(request_id=rid(), run_id=w.run_id, reconciled_by="runner:501"))
C.check("... it is named", e and [o["obligation_id"] for o in e.detail["obligations"]], ["ob-reopen"])
C.check("(test setup) obligation -> unknown", raw_exec(
    w, "UPDATE resource_obligations SET state = 'unknown', revision = 1 WHERE obligation_id = 'ob-reopen'"), None)
unchanged(w, "reopen with an unknown obligation", "resource_obligation_open",
          lambda: w.s.reopen_run(request_id=rid(), run_id=w.run_id, reconciled_by="runner:501"))
C.check("(test setup) obligation -> released", raw_exec(
    w, "UPDATE resource_obligations SET state = 'released', revision = 2, object_id = 'o', ever_held = 1 "
       "WHERE obligation_id = 'ob-reopen'"), None)
# an unusable stored plan
raw = w.raw()
sha = raw.execute("SELECT plan_sha256 FROM runs WHERE run_id = ?", (w.run_id,)).fetchone()[0]
good = raw.execute("SELECT content FROM plans WHERE plan_sha256 = ?", (sha,)).fetchone()[0]
T.without_trigger(raw, "plans_no_update", lambda: raw.execute("UPDATE plans SET content = ? WHERE plan_sha256 = ?",
                                                              (b"{}", sha)))
raw.close()
e = unchanged(w, "reopen with an unusable stored plan", "plan_invalid",
              lambda: w.s.reopen_run(request_id=rid(), run_id=w.run_id, reconciled_by="runner:501"))
raw = w.raw()
T.without_trigger(raw, "plans_no_update", lambda: raw.execute("UPDATE plans SET content = ? WHERE plan_sha256 = ?",
                                                              (good, sha)))
raw.close()
C.raises("reconciled_by is required", "ValueError: reconciled_by must be a non-empty string of at most 200 characters",
         lambda: w.s.reopen_run(request_id=rid(), run_id=w.run_id, reconciled_by=""))
r = w.s.reopen_run(request_id="ro-1", run_id=w.run_id, reconciled_by="runner:501")
C.check("reopen: recovery_required -> open (a needs_human task does not block)", (r["from"], r["to"]),
        ("recovery_required", "open"))
raw = w.raw()
C.check("the run is open, reason reconciled",
        tuple(raw.execute("SELECT state, state_reason FROM runs WHERE run_id = ?", (w.run_id,)).fetchone()),
        ("open", "reconciled"))
raw.close()
C.check("the same request id returns the recorded result",
        w.s.reopen_run(request_id="ro-1", run_id=w.run_id, reconciled_by="runner:501"), r)
C.raises("the same request id, another payload: conflict", "conflict",
         lambda: w.s.reopen_run(request_id="ro-1", run_id=w.run_id, reconciled_by="someone"))
C.raises("reopen of an unknown run", "not_found", lambda: w.s.reopen_run(request_id=rid(), run_id="nope", reconciled_by="r"))
# a run that went to recovery_required through recover itself, reopened, replays to the same rows
w = T.World(ROOT, "reopen-clean")
fail(w, w.lease(w.task()))
w.task()
w.s.recover(request_id=rid(), requested_plans={w.run_id: "f" * 64})
C.check("recover moved the run to recovery_required", w.s.get_run(w.run_id)["state"], "recovery_required")
C.check("reopen after recover", w.s.reopen_run(request_id=rid(), run_id=w.run_id, reconciled_by="runner:501")["to"], "open")
C.check("the reopened run takes work again", bool(w.lease(w.task())), True)
replay_ok(w, "reopen: the store replays identically")
replay_ok(w, "reopen: the run replays identically", w.run_id)

# ══ 6. edges: acyclic at insert, one run, pending dependents ═════════════════════════════════════
w = T.World(ROOT, "edges")
a, b, c_, d = (w.task() for _ in range(4))


def edge(t, p, kind="start", request_id=None):
    return w.s.add_edge(request_id=request_id or rid(), run_id=w.run_id, task_id=t, prereq_task_id=p, kind=kind)


C.check("an edge", edge(b, a, request_id="e-1")["edge_id"], "%s<-%s" % (b, a))
C.check("the same request id returns the recorded result", edge(b, a, request_id="e-1")["edge_id"], "%s<-%s" % (b, a))
edge(c_, b)
unchanged(w, "a self edge", "dependency_cycle", lambda: edge(a, a))
unchanged(w, "a two-cycle", "dependency_cycle", lambda: edge(a, b))
unchanged(w, "a three-cycle", "dependency_cycle", lambda: edge(a, c_))
edge(d, a, "completion")
unchanged(w, "a cycle through a completion edge", "dependency_cycle", lambda: edge(a, d))
unchanged(w, "a duplicate edge (another kind)", "conflict", lambda: edge(b, a, "completion"))
C.raises("an unknown kind", "ValueError: kind must be one of start, completion", lambda: edge(d, b, "after"))
w2 = T.World(ROOT, "edges-other")
other = w2.task()
unchanged(w, "an edge to a task of another run", "not_found", lambda: edge(d, other))
C.check("the database refuses a cross-run edge too",
        "invalid_transition/task_edge_same_run" in (raw_exec(w, "INSERT INTO task_edges (edge_id, run_id, task_id, "
                                                            "prereq_task_id, kind) VALUES ('x', ?, ?, ?, 'start')",
                                                            w.run_id, d, other) or ""), True)
C.check("the database refuses a self edge", "CHECK" in (raw_exec(w, "INSERT INTO task_edges (edge_id, run_id, task_id, "
                                                                     "prereq_task_id, kind) VALUES ('y', ?, ?, ?, 'start')",
                                                                 w.run_id, d, d) or ""), True)
ka = w.lease(a)
unchanged(w, "an edge on a task that is no longer pending", "invalid_transition", lambda: edge(a, d))

# ready_tasks: start edges gate, completion edges do not
C.check("ready_tasks: a's dependents wait on its start edge; d (completion) does not",
        [x["task_id"] for x in w.s.ready_tasks(w.run_id)], [d])
w.s.complete(request_id=rid(), task_id=a, holder="w", token=ka["token"], outcome="succeeded")
C.check("ready_tasks after a succeeded: b and d", [x["task_id"] for x in w.s.ready_tasks(w.run_id)], [b, d])
for col, val in (("task_id", d), ("prereq_task_id", c_), ("kind", "completion"), ("run_id", "x")):
    C.check("an edge is immutable (%s)" % col, "task_edge_no_update" in (raw_exec(
        w, "UPDATE task_edges SET %s = ? WHERE task_id = ?" % col, val, b) or ""), True)
C.check("an edge is never deleted", "task_edge_no_delete" in (raw_exec(w, "DELETE FROM task_edges") or ""), True)
C.check("an edge is never replaced", "task_edge_no_replace" in (raw_exec(
    w, "INSERT OR REPLACE INTO task_edges (edge_id, run_id, task_id, prereq_task_id, kind) VALUES (?, ?, ?, ?, 'completion')",
    "%s<-%s" % (b, a), w.run_id, b, a) or ""), True)
replay_ok(w, "edges: the run replays identically", w.run_id)

# ══ 7. task specs and the run request ════════════════════════════════════════════════════════════
w = T.World(ROOT, "specs")
t = w.task()
r = spec(w, t, 3)
C.check("a task spec", r, {"task_id": t, "kind": "harness"})
unchanged(w, "a second spec for the task", "conflict", lambda: spec(w, t, 2))
for bad in (0, 4, True, "2"):
    C.raises("max_attempts %r is refused" % (bad,), "ValueError: max_attempts must be an integer in 1..3",
             lambda bad=bad: spec(w, w.task(), bad))
C.raises("a kind outside the set", "ValueError: kind must be one of harness, gate, approval, close",
         lambda: spec(w, w.task(), kind="shell"))
tr = w.task()
C.check("remediation_of names a task of the run", spec(w, tr, remediation_of=t)["task_id"], tr)
tx = w.task()
unchanged(w, "remediation_of a task of another run", "not_found", lambda: spec(w, tx, remediation_of="task-x"))
tl = w.task()
w.lease(tl)
unchanged(w, "a spec for a running task", "invalid_transition", lambda: spec(w, tl))
for col, val in (("max_attempts", 1), ("kind", "gate"), ("footprint_json", "{}"), ("procedure", "x")):
    C.check("a task spec is immutable (%s)" % col, "task_spec_no_update" in (raw_exec(
        w, "UPDATE task_specs SET %s = ? WHERE task_id = ?" % col, val, t) or ""), True)
C.check("a task spec is never deleted", "task_spec_no_delete" in (raw_exec(w, "DELETE FROM task_specs") or ""), True)
C.check("a task spec is never replaced", "task_spec_no_replace" in (raw_exec(
    w, "REPLACE INTO task_specs (task_id, kind, footprint_json, retry_class_json, max_attempts) VALUES (?, 'gate', '{}', "
       "'[]', 1)", t) or ""), True)
req = {"schema": "wellforge-run-request/1", "objective": "x", "profile": "native"}
dig = canonical.fingerprint(req)


def record_request(request_id=None, **over):
    kw = dict(request_id=request_id or rid(), run_id=w.run_id, request=req, request_sha256=dig, caller_uid=501,
              profile="native", base_sha=SHA_A, effective_risk="standard")
    kw.update(over)
    return w.s.record_run_request(**kw)


C.raises("a digest that is not the request's fingerprint", "ValueError: request_sha256 is not the canonical fingerprint of request",
         lambda: record_request(request_sha256=DIG1))
C.raises("a profile outside full|native", "ValueError: profile must be one of full, native",
         lambda: record_request(profile="fast"))
C.raises("a risk outside low|standard|critical", "ValueError: effective_risk must be one of low, standard, critical",
         lambda: record_request(effective_risk="high"))
C.raises("a short base sha", "ValueError: base_sha must be a full lowercase hex object id (40 or 64)",
         lambda: record_request(base_sha="abc"))
r = record_request(request_id="rr-1")
C.check("the run request is recorded", r, {"run_id": w.run_id, "request_sha256": dig})
C.check("the same request id returns the recorded result", record_request(request_id="rr-1"), r)
unchanged(w, "a second request for the run", "conflict", lambda: record_request(caller_uid=502))
for col, val in (("request_json", "{}"), ("caller_uid", 0), ("profile", "full")):
    C.check("the run request is immutable (%s)" % col, "run_request_no_update" in (raw_exec(
        w, "UPDATE run_requests SET %s = ?" % col, val) or ""), True)
C.check("the run request is never deleted", "run_request_no_delete" in (raw_exec(w, "DELETE FROM run_requests") or ""), True)
C.check("the run request is never replaced", "run_request_no_replace" in (raw_exec(
    w, "INSERT OR REPLACE INTO run_requests SELECT * FROM run_requests") or ""), True)
replay_ok(w, "specs: the run replays identically", w.run_id)

# ══ 8. approvals: exact binding, stale, conflict, request_conflict ═══════════════════════════════
w = T.World(ROOT, "approvals")
gt, other = w.task(), w.task()
w.s.cas_run_head(request_id=rid(), run_id=w.run_id, expected_sha=None, new_sha=SHA_A)


def open_ap(task=None, revision=SHA_A, request_id=None, **over):
    kw = dict(request_id=request_id or rid(), run_id=w.run_id, task_id=task or gt, request_sha256=DIG1,
              gate="spec-approval", scope_sha256=DIG2, revision=revision)
    kw.update(over)
    return w.s.open_approval(**kw)


def decide(decision="granted", request_id=None, **over):
    kw = dict(request_id=request_id or rid(), run_id=w.run_id, task_id=gt, request_sha256=DIG1, gate="spec-approval",
              scope_sha256=DIG2, revision=SHA_A, decision=decision, decided_by_uid=501)
    kw.update(over)
    return w.s.decide_approval(**kw)


def approvals_of(task):
    return [a_["state"] for t_ in w.s.run_view(w.run_id)["tasks"] if t_["task_id"] == task for a_ in t_["approvals"]]


ap = open_ap(request_id="ap-1")
C.check("an approval is opened pending", ap["state"], "pending")
C.check("the same request id returns the recorded result", open_ap(request_id="ap-1"), ap)
unchanged(w, "a second pending approval on the task at the head", "conflict", lambda: open_ap())
# the run is part of the binding: the same task named under another open run (at the same head) is not found
run_b = w.s.create_run(request_id=rid(), feature="wf009-b", command="implement", plan_bytes=w.plan)["run_id"]
w.s.cas_run_head(request_id=rid(), run_id=run_b, expected_sha=None, new_sha=SHA_A)
unchanged(w, "a decision naming the task under another run", "not_found", lambda: decide(run_id=run_b))
C.check("ready_tasks: a task with a pending approval waits", [x["task_id"] for x in w.s.ready_tasks(w.run_id)], [other])
for field, val in (("request_sha256", "3" * 64), ("gate", "other-gate"), ("scope_sha256", "4" * 64)):
    e = unchanged(w, "a decision with another %s" % field, "approval_mismatch", lambda f=field, v=val: decide(**{f: v}))
    C.check("... names the field (%s)" % field, e and e.detail.get("fields"), [field])
unchanged(w, "a decision for another task", "not_found", lambda: decide(task_id=other))
unchanged(w, "a decision for an unknown task", "not_found", lambda: decide(task_id="task-zz"))
unchanged(w, "a decision in another run", "not_found",
          lambda: decide(run_id=T.World(ROOT, "approvals-other").run_id))
e = unchanged(w, "a decision naming a revision that is not the head", "approval_stale", lambda: decide(revision=SHA_B))
C.check("... the row stays pending", approvals_of(gt), ["pending"])
C.raises("a decision outside granted|rejected", "ValueError: decision must be one of granted, rejected",
         lambda: decide(decision="stale"))
d1 = decide(request_id="dec-1")
C.check("an exact decision grants", d1["state"], "granted")
C.check("ready_tasks: granted, the task is eligible", [x["task_id"] for x in w.s.ready_tasks(w.run_id)], [gt, other])
C.check("the same request id returns the original result", decide(request_id="dec-1"), d1)
e = unchanged(w, "the same request id with another binding", "request_conflict", lambda: decide(request_id="dec-1",
                                                                                                 gate="other-gate"))
unchanged(w, "the same request id with another decision", "request_conflict",
          lambda: decide(request_id="dec-1", decision="rejected"))
e = unchanged(w, "a different second decision", "approval_conflict", lambda: decide("rejected"))
C.check("... not a replay", e and e.detail.get("replay"), False)
e = unchanged(w, "the same decision replayed under a new request id", "approval_conflict", lambda: decide("granted"))
C.check("... a replay", e and e.detail.get("replay"), True)
for col, val in (("state", "rejected"), ("decided_by_uid", 0), ("request_id", "r-other")):
    C.check("a decided approval is immutable (%s)" % col, "approval_decided_immutable" in (raw_exec(
        w, "UPDATE approvals SET %s = ? WHERE task_id = ?" % col, val, gt) or ""), True)
C.check("an approval is never deleted", "approval_no_delete" in (raw_exec(w, "DELETE FROM approvals") or ""), True)
C.check("an approval is never replaced", "approval_no_replace" in (raw_exec(
    w, "INSERT OR REPLACE INTO approvals SELECT * FROM approvals") or ""), True)
# the head moves: a pending approval at the old revision is stale, recorded, refused
t2 = w.task()
open_ap(t2)
for col, val in (("revision", SHA_B), ("request_sha256", "5" * 64), ("task_id", gt), ("gate", "g"),
                 ("scope_sha256", "6" * 64), ("run_id", "r"), ("opened_at", "x"), ("approval_id", "ap-y")):
    C.check("a pending approval's binding is immutable, even with a decision (%s)" % col, "approval_binding" in (raw_exec(
        w, "UPDATE approvals SET state = 'granted', decided_by_uid = 1, decided_at = 'x', %s = ? "
           "WHERE task_id = ? AND state = 'pending'" % col, val, t2) or ""), True)
C.check("a pending approval cannot stay pending with a decision time", "approval_decision" in (raw_exec(
    w, "UPDATE approvals SET decided_at = 'x' WHERE task_id = ?", t2) or ""), True)
C.check("a grant needs its decider", "approval_decision" in (raw_exec(
    w, "UPDATE approvals SET state = 'granted', decided_at = 'x' WHERE task_id = ?", t2) or ""), True)
C.check("an approval is inserted pending or (preauthorized) granted with its decider", "approval_insert" in (raw_exec(
    w, "INSERT INTO approvals (approval_id, run_id, task_id, request_sha256, gate, scope_sha256, revision, state, "
       "opened_at) VALUES ('ap-x', ?, ?, 'r', 'g', 's', 'v', 'granted', 'now')", w.run_id, t2) or ""), True)
w.s.cas_run_head(request_id=rid(), run_id=w.run_id, expected_sha=SHA_A, new_sha=SHA_B)
e = C.raises("a decision on an approval asked at an earlier head", "approval_stale",
             lambda: decide(task_id=t2, revision=SHA_A))
C.check("... and the approval is now recorded stale", approvals_of(t2), ["stale"])
e = unchanged(w, "a decision naming the new head on the stale approval", "approval_stale",
              lambda: decide(task_id=t2, revision=SHA_B))
C.check("ready_tasks: a stale approval keeps the task waiting", t2 in [x["task_id"] for x in w.s.ready_tasks(w.run_id)],
        False)
ap2 = open_ap(t2, revision=SHA_B)
C.check("a new approval at the new head", ap2["state"], "pending")
t3 = w.task()
open_ap(t3)  # asked at SHA_A, behind the head
ap3 = open_ap(t3, revision=SHA_B)
C.check("opening again after the head moved marks the old pending one stale",
        approvals_of(t3), ["stale", "pending"])
C.check("a decision binds to the newest approval", decide(task_id=t3, revision=SHA_B, decision="rejected")["state"],
        "rejected")
C.check("ready_tasks: a rejected approval keeps the task waiting", t3 in [x["task_id"] for x in w.s.ready_tasks(w.run_id)],
        False)
t4 = w.task()
C.check("a preauthorized gate is written granted", open_ap(t4, revision=SHA_B, granted_by_uid=501)["state"], "granted")
unchanged(w, "a preauthorized approval is not decided again", "approval_conflict",
          lambda: decide(task_id=t4, revision=SHA_B))
wn = T.World(ROOT, "approvals-nohead")
tn = wn.task()
wn.s.open_approval(request_id=rid(), run_id=wn.run_id, task_id=tn, request_sha256=DIG1, gate="g", scope_sha256=DIG2,
                   revision=SHA_A)
C.raises("a run with no head: every decision is stale", "approval_stale", lambda: wn.s.decide_approval(
    request_id=rid(), run_id=wn.run_id, task_id=tn, request_sha256=DIG1, gate="g", scope_sha256=DIG2, revision=SHA_A,
    decision="granted", decided_by_uid=501))
replay_ok(w, "approvals: the run replays identically", w.run_id)
replay_ok(w, "approvals: the store replays identically")
raw_exec(w, "UPDATE runs SET state = 'closed', result = 'partial' WHERE run_id = ?", w.run_id)
C.check("nothing is decided in a closed run", reason(unchanged(w, "decision in a closed run", "invalid_transition",
                                                               lambda: decide(task_id=t2, revision=SHA_B))), "run_closed")
unchanged(w, "no approval is opened in a closed run", "invalid_transition", lambda: open_ap(t2, revision=SHA_B))

# ══ 9. budget, deadline, usage, delivery, run head, node journal ═════════════════════════════════
w = T.World(ROOT, "acct")
DL = "2026-01-01T01:00:00.000000Z"
C.raises("a budget needs a cap kind from the set", "ValueError: cap_kind must be one of strict, soft",
         lambda: w.s.set_budget(request_id=rid(), run_id=w.run_id, cap_kind="hard"))
C.raises("a deadline in another format", "ValueError: run_deadline_utc must be a UTC timestamp like 2026-01-01T00:00:00.000000Z",
         lambda: w.s.set_budget(request_id=rid(), run_id=w.run_id, cap_kind="soft", run_deadline_utc="2026-01-01"))
C.raises("max_remediation 3", "ValueError: max_remediation must be an integer in 0..2",
         lambda: w.s.set_budget(request_id=rid(), run_id=w.run_id, cap_kind="soft", max_remediation=3))
b = w.s.set_budget(request_id="b-1", run_id=w.run_id, cap_kind="soft", run_deadline_utc=DL, attempt_timeout_s=1200,
                   cost_ceiling_usd=2.0)
C.check("a budget is set", b, {"run_id": w.run_id, "cap_kind": "soft"})
C.check("the same request id returns the recorded result", w.s.set_budget(
    request_id="b-1", run_id=w.run_id, cap_kind="soft", run_deadline_utc=DL, attempt_timeout_s=1200, cost_ceiling_usd=2.0), b)
unchanged(w, "a second budget", "conflict", lambda: w.s.set_budget(request_id=rid(), run_id=w.run_id, cap_kind="strict"))
t = w.task()
k = w.lease(t)
dl = lambda when, request_id=None: w.s.set_attempt_deadline(request_id=request_id or rid(), task_id=t, holder="w",
                                                             token=k["token"], deadline_utc=when)  # noqa: E731
e = unchanged(w, "an attempt deadline after the run deadline", "invalid_transition",
              lambda: dl("2026-01-01T02:00:00.000000Z"))
C.check("... reason beyond_run_deadline", reason(e), "beyond_run_deadline")
unchanged(w, "a deadline by someone else's lease", "stale_lease", lambda: w.s.set_attempt_deadline(
    request_id=rid(), task_id=t, holder="intruder", token=k["token"], deadline_utc=DL))
r = dl("2026-01-01T00:20:00.000000Z", request_id="dl-1")
C.check("the attempt deadline is set", r, {"attempt_id": k["attempt_id"], "deadline_utc": "2026-01-01T00:20:00.000000Z"})
unchanged(w, "a second deadline (it never moves)", "conflict", lambda: dl("2026-01-01T00:30:00.000000Z"))
C.check("the deadline is immutable in the database", "deadline_no_update" in (raw_exec(
    w, "UPDATE attempt_deadlines SET deadline_utc = 'x'") or ""), True)
C.check("live_attempts shows the attempt with its deadline and footprint",
        [(x["attempt_id"], x["deadline_utc"], x["state"]) for x in w.s.live_attempts()],
        [(k["attempt_id"], "2026-01-01T00:20:00.000000Z", "running")])
OBS = "2026-01-01T00:05:00.000000Z"


def usage(**over):
    kw = dict(request_id=rid(), attempt_id=k["attempt_id"], scope="main", observed_at=OBS, cumulative_across_resume=True,
              session_id="s1", model="m1", input=10, output=5, cache_read=0, cache_write=0, cost_usd=0.1,
              cost_kind="estimate")
    kw.update(over)
    return w.s.record_usage(**kw)


C.check("a usage snapshot", sorted(usage()), ["snapshot_id"])
C.check("missing telemetry is null with a reason", sorted(usage(input=None, output=None, cost_usd=None, cost_kind=None,
                                                                missing_reason="included_usage_unmetered")),
        ["snapshot_id"])
for over, msg in (({"input": None}, "missing telemetry is null with a missing_reason"),
                  ({"cost_kind": None}, "cost_usd and cost_kind go together"),
                  ({"scope": "child"}, "scope must be one of main, subagent, unknown"),
                  ({"input": -1}, "input must be an integer in 0..4611686018427387904"),
                  ({"cumulative_across_resume": 1}, "cumulative_across_resume must be a bool")):
    C.raises("usage refused: %s" % msg, "ValueError: " + msg, lambda over=over: usage(**over))
unchanged(w, "usage of an unknown attempt", "not_found", lambda: usage(attempt_id="attempt-x"))
C.check("usage is append-only (update)", "usage_no_update" in (raw_exec(w, "UPDATE usage_snapshots SET input = 0") or ""), True)
C.check("usage is append-only (delete)", "usage_no_delete" in (raw_exec(w, "DELETE FROM usage_snapshots") or ""), True)
C.check("usage is never replaced", "usage_no_replace" in (raw_exec(
    w, "INSERT OR REPLACE INTO usage_snapshots SELECT * FROM usage_snapshots") or ""), True)
# deliveries: recorded pending, settled once
dv = w.s.record_delivery(request_id="dv-1", attempt_id=k["attempt_id"], input_sha=SHA_A, harness_outcome="succeeded",
                         delivery_outcome="pending")
C.check("a pending delivery", dv["delivery_outcome"], "pending")
C.check("the identical record again changes nothing", w.s.record_delivery(
    request_id=rid(), attempt_id=k["attempt_id"], input_sha=SHA_A, harness_outcome="succeeded",
    delivery_outcome="pending")["delivery_outcome"], "pending")
unchanged(w, "a delivery with another input", "conflict", lambda: w.s.record_delivery(
    request_id=rid(), attempt_id=k["attempt_id"], input_sha=SHA_B, harness_outcome="succeeded", delivery_outcome="accepted"))
for col, val in (("input_sha", SHA_B), ("attempt_id", "a"), ("task_id", "t"), ("delivery_id", "d"), ("recorded_at", "x")):
    C.check("what a delivery delivered never changes, even while pending (%s)" % col, "delivery_identity" in (raw_exec(
        w, "UPDATE deliveries SET %s = ? WHERE delivery_outcome = 'pending'" % col, val) or ""), True)
st = w.s.record_delivery(request_id=rid(), attempt_id=k["attempt_id"], input_sha=SHA_A, output_sha=SHA_C,
                         harness_outcome="succeeded", delivery_outcome="accepted", detail={"verify": 0})
C.check("settled: accepted", st["delivery_outcome"], "accepted")
unchanged(w, "a settled delivery is not settled again", "conflict", lambda: w.s.record_delivery(
    request_id=rid(), attempt_id=k["attempt_id"], input_sha=SHA_A, output_sha=SHA_C, harness_outcome="succeeded",
    delivery_outcome="incomplete"))
C.check("a settled delivery is immutable in the database", "delivery_settled_immutable" in (raw_exec(
    w, "UPDATE deliveries SET delivery_outcome = 'rejected'") or ""), True)
C.check("a delivery is never deleted", "delivery_no_delete" in (raw_exec(w, "DELETE FROM deliveries") or ""), True)
# run head: compare-and-set
C.check("the first head", w.s.cas_run_head(request_id=rid(), run_id=w.run_id, expected_sha=None, new_sha=SHA_A)["head_sha"],
        SHA_A)
e = unchanged(w, "a head move from the wrong sha", "conflict",
              lambda: w.s.cas_run_head(request_id=rid(), run_id=w.run_id, expected_sha=SHA_B, new_sha=SHA_C))
C.check("... reason head_moved, the head named", (reason(e), e and e.detail.get("head")), ("head_moved", SHA_A))
unchanged(w, "a second initial head", "conflict",
          lambda: w.s.cas_run_head(request_id=rid(), run_id=w.run_id, expected_sha=None, new_sha=SHA_C))
C.check("a compare-and-set move", w.s.cas_run_head(request_id=rid(), run_id=w.run_id, expected_sha=SHA_A,
                                                   new_sha=SHA_C)["head_sha"], SHA_C)
C.check("the head is never deleted", "run_head_no_delete" in (raw_exec(w, "DELETE FROM run_heads") or ""), True)
C.check("the head's run never changes", "run_head_identity" in (raw_exec(w, "UPDATE run_heads SET run_id = 'x'") or ""), True)
for table, stem in (("run_heads", "run_head"), ("budgets", "budget"), ("attempt_deadlines", "deadline"),
                    ("deliveries", "delivery")):
    C.check("%s rows are never replaced" % table, "%s_no_replace" % stem in (raw_exec(
        w, "INSERT OR REPLACE INTO %s SELECT * FROM %s" % (table, table)) or ""), True)
C.check("the budget is never deleted", "budget_no_delete" in (raw_exec(w, "DELETE FROM budgets") or ""), True)
C.check("the deadline is never deleted", "deadline_no_delete" in (raw_exec(w, "DELETE FROM attempt_deadlines") or ""), True)
# node journal
n1 = w.s.journal_node(request_id="nj-1", kind="refusal", data={"code": "profile_not_permitted", "uid": 501})
C.check("a node journal entry", sorted(n1), ["at", "entry_id"])
C.check("the same request id returns the recorded result",
        w.s.journal_node(request_id="nj-1", kind="refusal", data={"code": "profile_not_permitted", "uid": 501}), n1)
C.raises("a node kind outside the set", "ValueError: kind must be one of refusal, ownership, node",
         lambda: w.s.journal_node(request_id=rid(), kind="debug", data={}))
w.s.journal_node(request_id=rid(), kind="ownership", data={"pid": 1})
C.check("node journal is append-only (update)", "node_journal_no_update" in (raw_exec(
    w, "UPDATE node_journal SET kind = 'node'") or ""), True)
C.check("node journal is append-only (delete)", "node_journal_no_delete" in (raw_exec(w, "DELETE FROM node_journal") or ""),
        True)
C.check("node journal entries are never replaced", "node_journal_no_replace" in (raw_exec(
    w, "INSERT OR REPLACE INTO node_journal SELECT * FROM node_journal") or ""), True)
raw = w.raw()
C.check("node journal entries are tied to no run", raw.execute(
    "SELECT COUNT(*) FROM journal WHERE type = 'node.journaled' AND run_id IS NULL").fetchone()[0], 2)
raw.close()
# run_view gathers it
v = w.s.run_view(w.run_id)
C.check("run_view: budget, head, attempt deadline, delivery, usage",
        (v["budget"]["cap_kind"], v["head"]["head_sha"], v["tasks"][0]["attempts"][0]["deadline_utc"],
         v["tasks"][0]["attempts"][0]["delivery"]["delivery_outcome"], len(v["tasks"][0]["attempts"][0]["usage"])),
        ("soft", SHA_C, "2026-01-01T00:20:00.000000Z", "accepted", 2))
C.raises("run_view of an unknown run", "not_found", lambda: w.s.run_view("nope"))
C.raises("ready_tasks of an unknown run", "not_found", lambda: w.s.ready_tasks("nope"))
w.s.complete(request_id=rid(), task_id=t, holder="w", token=k["token"], outcome="succeeded")
C.check("live_attempts: none once it ended", w.s.live_attempts(), [])
replay_ok(w, "accounting: the run replays identically", w.run_id)
replay_ok(w, "accounting: the whole store, node journal included, replays identically")
tw = w.task()
C.check("ready_tasks: a new pending task of the open run is listed", [x["task_id"] for x in w.s.ready_tasks(w.run_id)], [tw])
raw_exec(w, "UPDATE runs SET state = 'recovery_required', state_reason = 'plan_missing' WHERE run_id = ?", w.run_id)
C.check("ready_tasks of a run that is not open is empty", w.s.ready_tasks(w.run_id), [])
for desc, fn in (("cas_run_head", lambda: w.s.cas_run_head(request_id=rid(), run_id=w.run_id, expected_sha=SHA_C,
                                                           new_sha=SHA_A)),
                 ("set_budget", lambda: w.s.set_budget(request_id=rid(), run_id=w.run_id, cap_kind="soft")),
                 ("requeue", lambda: requeue(w, t))):
    C.check("%s needs an open run" % desc, reason(unchanged(w, "%s in a run that is not open" % desc,
                                                            "invalid_transition", fn)), "run_not_open")

# ══ 10. idempotency of the remaining writes, and replay coverage of every v3 event type ═══════════
w = T.World(ROOT, "idem")
t = w.task()


def idem(name, fn):
    first = fn("idem-" + name)
    before = snap(w)
    C.check("%s: a repeat under its request id returns the recorded result" % name, fn("idem-" + name), first)
    C.check("%s: and writes nothing" % name, snap(w) == before, True)
    C.raises("%s: the request id reused by another operation is conflict" % name, "conflict",
             lambda: w.s.journal_node(request_id="idem-" + name, kind="node", data={"other": name})
             if name != "journal_node" else w.s.set_budget(request_id="idem-" + name, run_id=w.run_id, cap_kind="soft"))


idem("add_task_spec", lambda q: w.s.add_task_spec(request_id=q, task_id=t, kind="gate", footprint={}, retry_class=[]))
idem("cas_run_head", lambda q: w.s.cas_run_head(request_id=q, run_id=w.run_id, expected_sha=None, new_sha=SHA_A))
idem("set_budget", lambda q: w.s.set_budget(request_id=q, run_id=w.run_id, cap_kind="strict"))
idem("journal_node", lambda q: w.s.journal_node(request_id=q, kind="node", data={"boot": 1}))
k = w.lease(t)
idem("set_attempt_deadline", lambda q: w.s.set_attempt_deadline(request_id=q, task_id=t, holder="w", token=k["token"],
                                                                 deadline_utc="2026-01-01T00:10:00.000000Z"))
idem("record_usage", lambda q: w.s.record_usage(request_id=q, attempt_id=k["attempt_id"], scope="unknown",
                                                observed_at=OBS, cumulative_across_resume=False,
                                                missing_reason="no_telemetry"))
idem("record_delivery", lambda q: w.s.record_delivery(request_id=q, attempt_id=k["attempt_id"], input_sha=SHA_A,
                                                      harness_outcome="failed", delivery_outcome="incomplete"))
fail(w, k)
replay_ok(w, "idempotency: the store replays identically")
src = open(os.path.join(T.SCRIPTS, "forgerun", "store.py"), encoding="utf-8").read()
v3_types = set(re.findall(r"_journal\(\s*c\s*,[^\"]*?\"([a-z_]+\.[a-z_]+)\"", src)) - set(replay.HANDLERS)
C.check("the scan finds the v3 event types", len(v3_types) >= 15, True)
C.check("every new event type has a v3 replay handler", sorted(v3_types - set(replay.V3_HANDLERS)), [])
C.check("every v3 replay handler is exercised and replayed by this suite", sorted(set(replay.V3_HANDLERS) - SEEN_TYPES), [])
for kw in ("requeue", "cancel_queued", "reopen_run", "record_run_request", "add_task_spec", "add_edge", "open_approval",
           "decide_approval", "set_budget", "set_attempt_deadline", "record_usage", "record_delivery", "cas_run_head",
           "journal_node"):
    import inspect
    params = inspect.signature(getattr(w.s, kw)).parameters.values()
    C.check("%s is keyword-only and takes request_id" % kw,
            (all(p.kind == p.KEYWORD_ONLY for p in params), "request_id" in [p.name for p in params]), (True, True))

T.cleanup(ROOT)
C.done()
