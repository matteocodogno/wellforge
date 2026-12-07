#!/usr/bin/env python3
"""forgerun store, leases and fencing: claim, renew, bind_execution, complete.

Covers AC-4.1, AC-4.2, AC-4.3, AC-4.5 and AC-10.11 (the two-live-process case of AC-4.4 is the
concurrency suite's; the stale-holder-after-handover shape is tested here with two connections).
Time is a FakeClock moved by hand: nothing in this suite sleeps.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-leases.test.py
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import hooks, lifecycle, Store, FakeClock  # noqa: E402
from forgerun.clock import format_ts, parse_ts  # noqa: E402

C = T.Checker("forgerun-leases")
ROOT = T.make_tmp()
PLAN_FILE = os.path.join(os.path.dirname(T.SCRIPTS), "config", "workflows", "compiled", "mvp.plan.json")
PLAN = json.load(open(PLAN_FILE))
STEPS = [x["id"] for x in PLAN["steps"]]
T0 = "2026-12-06T10:00:00.000000Z"

repo = T.make_repo(ROOT, "r")
clock = FakeClock(T0)
s = Store.open(repo, clock=clock)
conn = s._conn

nreq = [0]


def rid():
    nreq[0] += 1
    return "req-%d" % nreq[0]


RUN = s.create_run(request_id=rid(), feature="f", command="implement", plan_path=PLAN_FILE)["run_id"]
nstep = [0]


def new_task():
    """A fresh pending task (each test case gets its own so cases never share lease state)."""
    nstep[0] += 1
    return s.add_task(request_id=rid(), run_id=RUN, ref="t%d" % nstep[0], ref_kind="task")["task_id"]


def row(sql, *args):
    cur = conn.execute(sql, args)
    r = cur.fetchone()
    return None if r is None else {d[0]: v for d, v in zip(cur.description, r)}


def task(tid):
    return row("SELECT * FROM tasks WHERE task_id = ?", tid)


def attempts(tid):
    cur = conn.execute("SELECT * FROM attempts WHERE task_id = ? ORDER BY seq", (tid,))
    return [{d[0]: v for d, v in zip(cur.description, r)} for r in cur.fetchall()]


def count(table):
    # "journal" counts the domain events (see journal() below)
    where = " WHERE type != 'request.recorded'" if table == "journal" else ""
    return conn.execute("SELECT COUNT(*) FROM %s%s" % (table, where)).fetchone()[0]


def journal(tid=None):
    # the domain events; `request.recorded` (the request's own record, for replay) is asserted
    # in forgerun-replay.test.py
    q = "SELECT id, at, type, request_id, task_id, attempt_id, data FROM journal WHERE type != 'request.recorded'"
    rows = conn.execute(q + (" AND task_id = ?" if tid else "") + " ORDER BY id",
                        (tid,) if tid else ()).fetchall()
    return [(r[2], r[3], json.loads(r[6])) for r in rows]


def types(tid):
    return [t for t, _, _ in journal(tid)]


def snap():
    """Everything a refused call must leave alone."""
    return {t: count(t) for t in ("tasks", "attempts", "executions", "journal", "requests")}, \
        [task(r[0]) for r in conn.execute("SELECT task_id FROM tasks ORDER BY rowid")]


def at(ts):
    clock.set(ts)


def plus(ts, seconds):
    from datetime import timedelta
    return format_ts(parse_ts(ts) + timedelta(seconds=seconds))


def force_ready(tid):
    """Stand in for reconciliation (T5): end the open attempt `lost` and make the task `ready`."""
    conn.execute("UPDATE attempts SET state = 'lost', state_reason = 'session_not_found', "
                 "ended_at = ? WHERE task_id = ? AND state IN ('claimed','running')",
                 (clock.now(), tid))
    conn.execute("UPDATE tasks SET state = 'ready', state_reason = NULL WHERE task_id = ?", (tid,))


# ── AC-4.1: claim grants a lease and creates the attempt ─────────────────────────────────
at(T0)
t1 = new_task()
before = snap()
c = s.claim(request_id=rid(), task_id=t1, holder="worker-a")
C.check("claim returns attempt_id, seq, token, expires_at",
        sorted(c), ["attempt_id", "expires_at", "seq", "token"])
C.check("first claim: seq 1 and token 1", (c["seq"], c["token"]), (1, 1))
C.check("default duration is 15 minutes", lifecycle.DEFAULT_LEASE_S, 900)
C.check("expires_at = clock + 900 s", c["expires_at"], plus(T0, 900))
tr = task(t1)
C.check("task row: state, holder, token, counter",
        (tr["state"], tr["state_reason"], tr["lease_holder"], tr["lease_token"], tr["fence_counter"]),
        ("claimed", None, "worker-a", 1, 1))
C.check("task row: acquisition and expiry timestamps",
        (tr["lease_acquired_at"], tr["lease_expires_at"]), (T0, plus(T0, 900)))
C.check("lease_worktree defaults to the store's worktree", tr["lease_worktree"], s.worktree)
att = attempts(t1)
C.check("one attempt, claimed, with the stable id, seq and token",
        [(a["attempt_id"], a["seq"], a["fence_token"], a["state"], a["created_at"], a["ended_at"])
         for a in att], [(c["attempt_id"], 1, 1, "claimed", T0, None)])
C.check("a claim is one attempt and one journal event",
        ({k: v - before[0][k] for k, v in snap()[0].items()}),
        {"tasks": 0, "attempts": 1, "executions": 0, "journal": 1, "requests": 1})
ev = journal(t1)[-1]
C.check("task.claimed is journalled with the request id", (ev[0], ev[1]), ("task.claimed", "req-%d" % nreq[0]))
C.check("the event carries everything a replay needs",
        sorted(ev[2]), ["acquired_at", "attempt_id", "duration_s", "expires_at", "from", "holder",
                        "run_id", "seq", "task_id", "to", "token", "worktree"])
C.check("...with the transition and the lease",
        (ev[2]["from"], ev[2]["to"], ev[2]["holder"], ev[2]["token"], ev[2]["expires_at"]),
        ("pending", "claimed", "worker-a", 1, plus(T0, 900)))

t2 = new_task()
c2 = s.claim(request_id=rid(), task_id=t2, holder="worker-b", duration_s=60, worktree="/tmp/wt-b")
C.check("duration is configurable per claim", c2["expires_at"], plus(T0, 60))
C.check("lease_worktree is recorded when given", task(t2)["lease_worktree"], "/tmp/wt-b")
C.check("tokens are per task: another task starts at 1", c2["token"], 1)
C.check("attempt ids are distinct", c["attempt_id"] != c2["attempt_id"], True)

for bad in ({"holder": ""}, {"holder": "  "}, {"holder": 7}, {"duration_s": 0}, {"duration_s": -5},
            {"duration_s": True}, {"duration_s": 1.5}, {"duration_s": lifecycle.MAX_LEASE_S + 1},
            {"request_id": ""}):
    t = new_task()
    b = snap()
    args = dict(request_id=rid(), task_id=t, holder="w")
    args.update(bad)
    try:
        s.claim(**args)
        got = "accepted"
    except ValueError:
        got = "ValueError"
    C.check("claim usage error %s" % list(bad.items()), (got, snap()), ("ValueError", b))
t = new_task()
C.check("the maximum duration is accepted",
        s.claim(request_id=rid(), task_id=t, holder="w", duration_s=lifecycle.MAX_LEASE_S)["token"], 1)
C.raises("claim of an unknown task is not_found", "not_found",
         lambda: s.claim(request_id=rid(), task_id="task-nope", holder="w"))

# ── claim only from pending|ready ────────────────────────────────────────────────────────
for state in ("claimed", "running", "recovery_required", "needs_human", "succeeded", "failed",
              "cancelled"):
    t = new_task()
    s.claim(request_id=rid(), task_id=t, holder="w")
    conn.execute("UPDATE tasks SET state = ? WHERE task_id = ?", (state, t))
    b = snap()
    C.raises("claim from %s is refused" % state, "invalid_transition",
             lambda: s.claim(request_id=rid(), task_id=t, holder="other"))
    C.check("claim from %s changed nothing" % state, snap(), b)

# a closed run takes no claims
run2 = s.create_run(request_id=rid(), feature="g", command="implement", plan_path=PLAN_FILE)["run_id"]
tc = s.add_task(request_id=rid(), run_id=run2, ref="x", ref_kind="task")["task_id"]
conn.execute("UPDATE runs SET state = 'recovery_required' WHERE run_id = ?", (run2,))
b = snap()
C.raises("claim in a run that is not open is refused", "invalid_transition",
         lambda: s.claim(request_id=rid(), task_id=tc, holder="w"))
C.check("...and nothing changed", snap(), b)

# ── claim on a live lease and on an expired-but-unreconciled one ─────────────────────────
at(T0)
t = new_task()
s.claim(request_id=rid(), task_id=t, holder="w1")
b = snap()
e = C.raises("a second claim on a live lease is refused", "invalid_transition",
             lambda: s.claim(request_id=rid(), task_id=t, holder="w2"))
C.raises("the holder claiming again is refused too", "invalid_transition",
         lambda: s.claim(request_id=rid(), task_id=t, holder="w1"))
C.check("...nothing changed", snap(), b)
at(plus(T0, 901))
e = C.raises("a claim on an expired lease that is still claimed is refused", "invalid_transition",
             lambda: s.claim(request_id=rid(), task_id=t, holder="w2"))
C.check("...it says reconciliation is needed", e.detail.get("lease_expired") if e else None, True)
C.check("...no new attempt, same holder, still claimed",
        (len(attempts(t)), task(t)["lease_holder"], task(t)["state"]), (1, "w1", "claimed"))
C.check("...a refused claim does not even record the expiry", snap(), b)
tr = new_task()
at(T0)
s.claim(request_id=rid(), task_id=tr, holder="w1")
s.bind_execution(request_id=rid(), task_id=tr, holder="w1", token=1, execution_id="exec-" + tr,
                 session_id="sess")
at(plus(T0, 901))
b = snap()
C.raises("a claim on an expired lease that is running is refused", "invalid_transition",
         lambda: s.claim(request_id=rid(), task_id=tr, holder="w2"))
C.check("...nothing changed", snap(), b)

# ── tokens strictly increase per task and are never reused ───────────────────────────────
at(T0)
t = new_task()
seen = []
for i in range(4):
    r = s.claim(request_id=rid(), task_id=t, holder="w%d" % i)
    seen.append((r["seq"], r["token"]))
    force_ready(t)
C.check("seq and token rise by one per claim, one attempt each", seen, [(1, 1), (2, 2), (3, 3), (4, 4)])
C.check("every attempt is kept with its token",
        [(a["seq"], a["fence_token"], a["state"]) for a in attempts(t)],
        [(1, 1, "lost"), (2, 2, "lost"), (3, 3, "lost"), (4, 4, "lost")])
C.check("the counter holds the highest token issued", task(t)["fence_counter"], 4)
t = new_task()
conn.execute("UPDATE tasks SET fence_counter = 41 WHERE task_id = ?", (t,))
C.check("token = fence_counter + 1", s.claim(request_id=rid(), task_id=t, holder="w")["token"], 42)
C.check("...and the counter follows", task(t)["fence_counter"], 42)

# ── AC-4.1: renew extends expiry and keeps the token ─────────────────────────────────────
at(T0)
t = new_task()
c = s.claim(request_id=rid(), task_id=t, holder="w1", duration_s=300)
at(plus(T0, 100))
b = snap()
r = s.renew(request_id=rid(), task_id=t, holder="w1", token=c["token"])
C.check("renew returns the new expiry", sorted(r), ["expires_at"])
C.check("renew without a duration extends by the claim's duration", r["expires_at"], plus(T0, 400))
tr = task(t)
C.check("the token, holder and acquisition time are kept",
        (tr["lease_token"], tr["lease_holder"], tr["lease_acquired_at"], tr["fence_counter"]),
        (1, "w1", T0, 1))
C.check("the stored expiry moved", tr["lease_expires_at"], plus(T0, 400))
C.check("renew is one journal event, no attempt", ({k: v - b[0][k] for k, v in snap()[0].items()}),
        {"tasks": 0, "attempts": 0, "executions": 0, "journal": 1, "requests": 1})
ev = journal(t)[-1]
C.check("task.renewed carries the request id and the new expiry",
        (ev[0], ev[1], ev[2]["expires_at"], ev[2]["token"], ev[2]["holder"]),
        ("task.renewed", "req-%d" % nreq[0], plus(T0, 400), 1, "w1"))
r = s.renew(request_id=rid(), task_id=t, holder="w1", token=1, duration_s=1000)
C.check("an explicit duration is honoured", r["expires_at"], plus(T0, 1100))
r = s.renew(request_id=rid(), task_id=t, holder="w1", token=1)
C.check("a later default renewal still uses the claim's duration", r["expires_at"], plus(T0, 400))
for bad in (0, -1, True, 2.5, lifecycle.MAX_LEASE_S + 1):
    b = snap()
    try:
        s.renew(request_id=rid(), task_id=t, holder="w1", token=1, duration_s=bad)
        got = "accepted"
    except ValueError:
        got = "ValueError"
    C.check("renew duration %r is a usage error" % (bad,), (got, snap()), ("ValueError", b))
C.raises("renew of an unknown task is not_found", "not_found",
         lambda: s.renew(request_id=rid(), task_id="task-nope", holder="w", token=1))

# a running task renews too
at(T0)
t = new_task()
s.claim(request_id=rid(), task_id=t, holder="w1")
s.bind_execution(request_id=rid(), task_id=t, holder="w1", token=1, execution_id="e-" + t, session_id="s")
at(plus(T0, 10))
C.check("a running task renews", s.renew(request_id=rid(), task_id=t, holder="w1", token=1)["expires_at"],
        plus(T0, 910))

# ── AC-4.2: wrong holder or token -> stale_lease, no change (every mutation) ─────────────
at(T0)
t = new_task()
c = s.claim(request_id=rid(), task_id=t, holder="w1")
s.bind_execution(request_id=rid(), task_id=t, holder="w1", token=1, execution_id="e-" + t, session_id="s")
OPS = {
    "renew": lambda h, k: s.renew(request_id=rid(), task_id=t, holder=h, token=k),
    "bind_execution": lambda h, k: s.bind_execution(request_id=rid(), task_id=t, holder=h, token=k,
                                                    execution_id="e2-" + t, session_id="s"),
    "complete": lambda h, k: s.complete(request_id=rid(), task_id=t, holder=h, token=k,
                                        outcome="succeeded"),
}
for name, op in OPS.items():
    for label, h, k in (("wrong holder", "w2", 1), ("lower token", "w1", 0), ("higher token", "w1", 2),
                        ("wrong holder and token", "w2", 9)):
        b = snap()
        C.raises("%s: %s -> stale_lease" % (name, label), "stale_lease", lambda: op(h, k))
        C.check("%s: %s changed nothing" % (name, label), snap(), b)
    for label, h, k in (("a non-string holder", 5, 1), ("a string token", "w1", "1"),
                        ("a boolean token", "w1", True)):
        try:
            op(h, k)
            got = "accepted"
        except ValueError:
            got = "ValueError"
        C.check("%s: %s is a usage error" % (name, label), got, "ValueError")

# the boundary: valid up to the instant before expiry, expired at it
at(T0)
t = new_task()
c = s.claim(request_id=rid(), task_id=t, holder="w1", duration_s=60)
at(plus(T0, 60 - 0.000001))
C.check("one microsecond before expiry the lease is still valid",
        s.renew(request_id=rid(), task_id=t, holder="w1", token=1)["expires_at"], plus(T0, 60 - 0.000001 + 60))
at(T0)
t = new_task()
s.claim(request_id=rid(), task_id=t, holder="w1", duration_s=60)
at(plus(T0, 60))
C.raises("at the expiry instant the lease is expired", "lease_expired",
         lambda: s.renew(request_id=rid(), task_id=t, holder="w1", token=1))

def OPS_FOR(tid, name):
    if name == "bind_execution":
        return s.bind_execution(request_id=rid(), task_id=tid, holder="w1", token=1,
                                execution_id="ex-" + tid, session_id="s")
    return s.complete(request_id=rid(), task_id=tid, holder="w1", token=1, outcome="succeeded")


# ── AC-4.2, AC-4.3, AC-10.11: an expired lease is never renewed, even by its owner ───────
at(T0)
t = new_task()
c = s.claim(request_id=rid(), task_id=t, holder="w1")
at(plus(T0, 1000))
b = snap()
n_attempts = count("attempts")
req = rid()
e = C.raises("renewal of an expired lease by its owner -> lease_expired", "lease_expired",
             lambda: s.renew(request_id=req, task_id=t, holder="w1", token=1))
tr = task(t)
C.check("the task is now recovery_required with reason lease_expired",
        (tr["state"], tr["state_reason"]), ("recovery_required", "lease_expired"))
C.check("the lease was not extended and its evidence is kept",
        (tr["lease_expires_at"], tr["lease_holder"], tr["lease_token"]), (plus(T0, 900), "w1", 1))
C.check("the attempt is untouched (no new attempt, not abandoned)",
        ([(a["seq"], a["state"], a["ended_at"]) for a in attempts(t)], count("attempts") - n_attempts),
        ([(1, "claimed", None)], 0))
ev = journal(t)[-1]
C.check("the detection is journalled with its request id, once",
        (ev[0], ev[1], types(t).count("task.lease_expired")), ("task.lease_expired", req, 1))
C.check("...recording what expired, who found it and where",
        (ev[2]["holder"], ev[2]["token"], ev[2]["expires_at"], ev[2]["detected_at"], ev[2]["from"],
         ev[2]["to"], ev[2]["reason"], ev[2]["detected_by"]),
        ("w1", 1, plus(T0, 900), plus(T0, 1000), "claimed", "recovery_required", "lease_expired",
         "renew"))
b2 = snap()
C.raises("a second renewal is still lease_expired", "lease_expired",
         lambda: s.renew(request_id=rid(), task_id=t, holder="w1", token=1))
C.check("...and changes nothing (detection is recorded once)", snap(), b2)
C.raises("another holder is stale_lease, not lease_expired", "stale_lease",
         lambda: s.renew(request_id=rid(), task_id=t, holder="w2", token=1))
C.raises("a claim on the recovery_required task is refused", "invalid_transition",
         lambda: s.claim(request_id=rid(), task_id=t, holder="w2"))
for name in ("bind_execution", "complete"):
    C.raises("%s after detected expiry -> lease_expired" % name, "lease_expired",
             lambda: OPS_FOR(t, name))
C.check("nothing ever made it ready or created an attempt",
        (task(t)["state"], len(attempts(t))), ("recovery_required", 1))


# expiry is detected by each holder mutation, not only by renew
for name, frm in (("bind_execution", "claimed"), ("complete", "running"), ("renew", "running")):
    at(T0)
    t = new_task()
    s.claim(request_id=rid(), task_id=t, holder="w1")
    if frm == "running":
        s.bind_execution(request_id=rid(), task_id=t, holder="w1", token=1, execution_id="e-" + t,
                         session_id="s")
    at(plus(T0, 900))
    b = snap()
    C.raises("%s on an expired %s lease -> lease_expired" % (name, frm), "lease_expired",
             lambda: OPS_FOR(t, name) if name != "renew" else
             s.renew(request_id=rid(), task_id=t, holder="w1", token=1))
    tr = task(t)
    C.check("%s detected expiry: recovery_required(lease_expired), attempt still %s" % (name, frm),
            (tr["state"], tr["state_reason"], attempts(t)[0]["state"], len(attempts(t))),
            ("recovery_required", "lease_expired", frm, 1))
    C.check("%s expiry: nothing bound or completed, one detection event" % name,
            (count("executions") - b[0]["executions"], types(t).count("task.lease_expired"),
             "task.completed" in types(t)), (0, 1, False))

# ── bind_execution ───────────────────────────────────────────────────────────────────────
at(T0)
t = new_task()
c = s.claim(request_id=rid(), task_id=t, holder="w1")
b = snap()
r = s.bind_execution(request_id=rid(), task_id=t, holder="w1", token=1, execution_id="exec-1",
                     session_id="sess-1")
C.check("bind_execution returns running", r, {"state": "running"})
C.check("task and attempt are running",
        (task(t)["state"], attempts(t)[0]["state"]), ("running", "running"))
ex = row("SELECT * FROM executions WHERE execution_id = 'exec-1'")
C.check("the execution row: attempt, session, no harness_state, last_seq -1, bound_at",
        (ex["attempt_id"], ex["session_id"], ex["harness_state"], ex["last_seq"], ex["bound_at"]),
        (c["attempt_id"], "sess-1", None, -1, T0))
C.check("bind is one execution row and one journal event",
        ({k: v - b[0][k] for k, v in snap()[0].items()}),
        {"tasks": 0, "attempts": 0, "executions": 1, "journal": 1, "requests": 1})
ev = journal(t)[-1]
C.check("execution.bound carries both transitions",
        (ev[0], ev[2]["execution_id"], ev[2]["session_id"], ev[2]["attempt_id"], ev[2]["from"], ev[2]["to"]),
        ("execution.bound", "exec-1", "sess-1", c["attempt_id"], "claimed", "running"))
b = snap()
C.raises("binding twice is invalid_transition", "invalid_transition",
         lambda: s.bind_execution(request_id=rid(), task_id=t, holder="w1", token=1,
                                  execution_id="exec-2", session_id="s"))
C.check("...and changes nothing", snap(), b)
t = new_task()
s.claim(request_id=rid(), task_id=t, holder="w1")
b = snap()
C.raises("an execution id already used is a conflict", "conflict",
         lambda: s.bind_execution(request_id=rid(), task_id=t, holder="w1", token=1,
                                  execution_id="exec-1", session_id="s"))
C.check("...and the task stays claimed, nothing written", snap(), b)
for bad in ({"execution_id": ""}, {"session_id": ""}, {"session_id": 3}):
    args = dict(request_id=rid(), task_id=t, holder="w1", token=1, execution_id="exec-new",
                session_id="s")
    args.update(bad)
    try:
        s.bind_execution(**args)
        got = "accepted"
    except ValueError:
        got = "ValueError"
    C.check("bind_execution usage error %s" % list(bad), (got, snap()), ("ValueError", b))
r = s.bind_execution(request_id=rid(), task_id=t, holder="w1", token=1, execution_id="exec-none",
                     session_id=None)
C.check("a session id is optional", (r["state"], row("SELECT session_id FROM executions WHERE "
                                                     "execution_id='exec-none'")["session_id"]),
        ("running", None))

# ── complete ─────────────────────────────────────────────────────────────────────────────
for outcome in lifecycle.COMPLETE_OUTCOMES:
    at(T0)
    t = new_task()
    c = s.claim(request_id=rid(), task_id=t, holder="w1")
    s.bind_execution(request_id=rid(), task_id=t, holder="w1", token=1, execution_id="e-" + t,
                     session_id="s")
    at(plus(T0, 30))
    b = snap()
    r = s.complete(request_id=rid(), task_id=t, holder="w1", token=1, outcome=outcome,
                   detail={"note": "x"})
    C.check("complete(%s) returns the outcome" % outcome, r, {"task_id": t, "attempt_id": c["attempt_id"],
                                                          "outcome": outcome})
    tr = task(t)
    C.check("%s: task and attempt carry the caller's outcome" % outcome,
            (tr["state"], tr["state_reason"], attempts(t)[0]["state"], attempts(t)[0]["ended_at"]),
            (outcome, None, outcome, plus(T0, 30)))
    C.check("%s: the lease is released, the counter kept" % outcome,
            (tr["lease_holder"], tr["lease_token"], tr["lease_acquired_at"], tr["lease_expires_at"],
             tr["fence_counter"]), (None, None, None, None, 1))
    C.check("%s: harness_state is never written by complete" % outcome,
            row("SELECT harness_state FROM executions WHERE attempt_id = ?", c["attempt_id"])["harness_state"],
            None)
    C.check("%s: one journal event" % outcome, snap()[0]["journal"] - b[0]["journal"], 1)
    ev = journal(t)[-1]
    C.check("%s: task.completed carries outcome, detail and transitions" % outcome,
            (ev[0], ev[2]["outcome"], ev[2]["detail"], ev[2]["from"], ev[2]["to"], ev[2]["ended_at"]),
            ("task.completed", outcome, {"note": "x"}, "running", outcome, plus(T0, 30)))
    b = snap()
    C.raises("%s: a second complete is stale_lease" % outcome, "stale_lease",
             lambda: s.complete(request_id=rid(), task_id=t, holder="w1", token=1, outcome="failed"))
    C.raises("%s: renew after completion is stale_lease" % outcome, "stale_lease",
             lambda: s.renew(request_id=rid(), task_id=t, holder="w1", token=1))
    C.check("%s: ...nothing changed" % outcome, snap(), b)
t = new_task()
s.claim(request_id=rid(), task_id=t, holder="w1")
b = snap()
C.raises("complete before an execution is bound is invalid_transition", "invalid_transition",
         lambda: s.complete(request_id=rid(), task_id=t, holder="w1", token=1, outcome="succeeded"))
C.check("...nothing changed", snap(), b)
s.bind_execution(request_id=rid(), task_id=t, holder="w1", token=1, execution_id="e-" + t, session_id="s")
b = snap()
for bad in ("abandoned", "lost", "ready", "running", "", None):
    try:
        s.complete(request_id=rid(), task_id=t, holder="w1", token=1, outcome=bad)
        got = "accepted"
    except ValueError:
        got = "ValueError"
    C.check("outcome %r is a usage error" % (bad,), (got, snap()), ("ValueError", b))
for bad in ("text", [1], {"x": float("nan")}, {"k": "x" * (70 * 1024)}):
    try:
        s.complete(request_id=rid(), task_id=t, holder="w1", token=1, outcome="failed", detail=bad)
        got = "accepted"
    except (ValueError, Exception) as exc:
        got = type(exc).__name__
    C.true("a bad detail is refused (%s)" % type(bad).__name__, got in ("ValueError", "StoreError"))
C.check("...and nothing was written", snap(), b)
C.check("detail is optional", s.complete(request_id=rid(), task_id=t, holder="w1", token=1,
                                         outcome="succeeded")["outcome"], "succeeded")
C.check("a missing detail is null in the event", journal(t)[-1][2]["detail"], None)

def _raw_update_attempt(tid):
    from forgerun.store import _map_sql
    import sqlite3
    try:
        conn.execute("UPDATE attempts SET state = 'failed' WHERE task_id = ?", (tid,))
    except sqlite3.Error as exc:
        raise _map_sql(exc)


# the terminal attempt cannot be changed afterwards (the trigger from T2 still stands)
C.raises("a completed attempt cannot be rewritten", "invalid_transition",
         lambda: _raw_update_attempt(t))


# ── atomicity: state and journal commit together or not at all (AC-2.1) ──────────────────
class Boom(Exception):
    pass


def boom():
    raise Boom()


for point in ("mid_txn_after_state", "mid_txn_after_event"):
    at(T0)
    t = new_task()
    b = snap()
    hooks.install(point, boom)
    try:
        s.claim(request_id=rid(), task_id=t, holder="w1")
        got = "no crash"
    except Boom:
        got = "crash"
    finally:
        hooks.clear()
    C.check("claim crashed at %s" % point, got, "crash")
    C.check("...left no attempt, lease or event", snap(), b)
    s.claim(request_id=rid(), task_id=t, holder="w1")
    s.bind_execution(request_id=rid(), task_id=t, holder="w1", token=1, execution_id="e-" + t, session_id="s")
    for name, op in (("renew", lambda: s.renew(request_id=rid(), task_id=t, holder="w1", token=1)),
                     ("complete", lambda: s.complete(request_id=rid(), task_id=t, holder="w1", token=1,
                                                     outcome="succeeded"))):
        b = snap()
        hooks.install(point, boom)
        try:
            op()
            got = "no crash"
        except Boom:
            got = "crash"
        finally:
            hooks.clear()
        C.check("%s crashed at %s" % (name, point), got, "crash")
        C.check("...changed nothing", snap(), b)
    # a crash while recording a detected expiry rolls the detection back too
    at(plus(T0, 5000))
    b = snap()
    hooks.install(point, boom)
    try:
        s.renew(request_id=rid(), task_id=t, holder="w1", token=1)
        got = "no crash"
    except Boom:
        got = "crash"
    finally:
        hooks.clear()
    C.check("expiry detection crashed at %s" % point, got, "crash")
    C.check("...the task is still running (recorded or not, never half)", snap(), b)
    C.raises("...and the retry detects it", "lease_expired",
             lambda: s.renew(request_id=rid(), task_id=t, holder="w1", token=1))
    C.check("...recorded now", task(t)["state"], "recovery_required")

# ── a stale holder after the task changed hands (AC-4.4 shape, two connections) ──────────
at(T0)
s2 = Store.open(repo, clock=clock)
t = new_task()
s.claim(request_id=rid(), task_id=t, holder="w-old", duration_s=60)
s.bind_execution(request_id=rid(), task_id=t, holder="w-old", token=1, execution_id="old-" + t,
                 session_id="s")
at(plus(T0, 120))
C.raises("the old holder's renewal finds the expiry", "lease_expired",
         lambda: s.renew(request_id=rid(), task_id=t, holder="w-old", token=1))
force_ready(t)  # reconciliation, as T5 will do it
new = s2.claim(request_id=rid(), task_id=t, holder="w-new")
C.check("a different connection claims: token 2, seq 2", (new["token"], new["seq"]), (2, 2))
b = snap()
for name, op in (("renew", lambda: s.renew(request_id=rid(), task_id=t, holder="w-old", token=1)),
                 ("bind_execution", lambda: s.bind_execution(request_id=rid(), task_id=t, holder="w-old",
                                                             token=1, execution_id="x", session_id="s")),
                 ("complete", lambda: s.complete(request_id=rid(), task_id=t, holder="w-old", token=1,
                                                 outcome="succeeded"))):
    C.raises("%s by the replaced holder -> stale_lease" % name, "stale_lease", op)
C.check("...the new owner's state is untouched", snap(), b)
C.check("...and the new owner still works", s2.renew(request_id=rid(), task_id=t, holder="w-new",
                                                     token=2)["expires_at"], plus(T0, 120 + 900))
# the same holder name, old token: the token alone is enough to refuse
C.raises("the same holder with the superseded token -> stale_lease", "stale_lease",
         lambda: s2.renew(request_id=rid(), task_id=t, holder="w-new", token=1))
s2.close()

# ── bookkeeping ──────────────────────────────────────────────────────────────────────────
C.true("a request is recorded for the calls that succeeded (deduplication is tested in the idempotency suite)",
       count("requests") > 0)
src = "".join(open(os.path.join(T.SCRIPTS, "forgerun", n), encoding="utf-8").read()
              for n in ("store.py", "lifecycle.py"))
C.true("no sleeping in the library or the suite", ("time." + "sleep") not in src
       and ("time." + "sleep") not in open(__file__, encoding="utf-8").read())
C.true("the lease code reads time only from the injected clock",
       not re.search(r"\b(?:datetime\.now|utcnow|time\.time|time\.monotonic)\(", src))
C.check("a store with the default clock still works (SystemClock)", Store.open(repo).info()["schema_version"], 2)

s.close()
T.cleanup(ROOT)
C.done()
