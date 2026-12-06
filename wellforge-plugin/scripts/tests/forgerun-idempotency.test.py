#!/usr/bin/env python3
"""forgerun idempotency: three mechanisms, kept apart (AC-5.1 - AC-5.4, AC-2.10, AC-10.6).

  requests  - every mutating method records request_id + canonical fingerprint + result with the
              mutation; a repeat returns the record and writes nothing; other payload -> conflict
  events    - WF-005 (execution_id, seq): identical repeat once, conflicting key, strictly
              increasing seq, first terminal wins, source never rewritten, size cap; driven with
              the WF-005 fake adapter's scenarios (duplicate_terminal, cancel_race, ...)
  effects   - intent before, confirmation after; conflict on a reused effect_id; same-kind
              effects distinct; complete refused while one is unresolved; and no write
              transaction open across the caller's effect (a second process writes meanwhile)

Time is a FakeClock moved by hand and the cross-process test synchronises on pipes: nothing sleeps.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-idempotency.test.py
"""
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import hooks, Store, FakeClock  # noqa: E402
from forgerun.clock import format_ts, parse_ts  # noqa: E402

# The WF-005 fake runtime adapter is a test double that must never be shipped or referenced by
# name from anything under wellforge-plugin/ (harness-runtime.test.py scans for it), so it is
# located by its directory instead: the one package under adapters/runtime that has a fake/.
import importlib  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(T.SCRIPTS))
RUNTIME_DIR = os.path.join(REPO_ROOT, "adapters", "runtime")
sys.path.insert(0, RUNTIME_DIR)
_PKG = [d for d in sorted(os.listdir(RUNTIME_DIR)) if os.path.isdir(os.path.join(RUNTIME_DIR, d, "fake"))]
assert len(_PKG) == 1, _PKG
FakeAdapter = importlib.import_module(_PKG[0] + ".fake.adapter").FakeAdapter
StartRequest = importlib.import_module(_PKG[0] + ".interface").StartRequest

C = T.Checker("forgerun-idempotency")
ROOT = T.make_tmp()
PLAN_FILE = os.path.join(os.path.dirname(T.SCRIPTS), "config", "workflows", "compiled", "mvp.plan.json")
T0 = "2026-12-06T10:00:00.000000Z"

repo = T.make_repo(ROOT, "r")
clock = FakeClock(T0)
s = Store.open(repo, clock=clock)
conn = s._conn
TABLES = ("runs", "tasks", "attempts", "executions", "runtime_events", "effects", "requests", "journal")

n = [0]


def rid():
    n[0] += 1
    return "req-%d" % n[0]


def count(table):
    return conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]


def rows(sql, *args):
    cur = conn.execute(sql, args)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def row(sql, *args):
    r = rows(sql, *args)
    return r[0] if r else None


def snap():
    """Every table, whole: what a repeat or a refusal must leave exactly as it was."""
    out = {}
    for t in TABLES:
        body = rows("SELECT * FROM %s ORDER BY rowid" % t)
        out[t] = (len(body), hashlib.sha256(repr(body).encode()).hexdigest()[:12])
    return out


def plus(ts, seconds):
    from datetime import timedelta
    return format_ts(parse_ts(ts) + timedelta(seconds=seconds))


RUN = s.create_run(request_id=rid(), feature="f", command="implement", plan_path=PLAN_FILE)["run_id"]


def new_task():
    n[0] += 1
    return s.add_task(request_id=rid(), run_id=RUN, ref="t%d" % n[0], ref_kind="task")["task_id"]


def claimed(holder="w", duration_s=900):
    t = new_task()
    c = s.claim(request_id=rid(), task_id=t, holder=holder, duration_s=duration_s)
    return {"task_id": t, "holder": holder, "token": c["token"], "attempt_id": c["attempt_id"]}


def running(holder="w", execution_id=None):
    k = claimed(holder)
    k["execution_id"] = execution_id or "exec-%d" % n[0]
    s.bind_execution(request_id=rid(), task_id=k["task_id"], holder=holder, token=k["token"],
                     execution_id=k["execution_id"], session_id="sess-1")
    return k


def lease(k):
    return dict(task_id=k["task_id"], holder=k["holder"], token=k["token"])


def intent(k, effect_id, kind="commit", what=None, request_id=None):
    return s.record_effect_intent(request_id=request_id or rid(), effect_id=effect_id, kind=kind,
                                  intent=what or {"message": "m"}, verification={"git": "log"}, **lease(k))


# ══ requests (AC-5.2) ════════════════════════════════════════════════════════════════════

# create_run
before = snap()
a = dict(request_id="rq-create", feature="feat", command="implement", plan_path=PLAN_FILE)
r1 = s.create_run(**a)
after_first = snap()
C.check("create_run wrote its request", count("requests"), before["requests"][0] + 1)
rec = row("SELECT * FROM requests WHERE request_id = 'rq-create'")
C.check("the request keeps operation, fingerprint and result",
        (rec["operation"], len(rec["fingerprint"]), json.loads(rec["result"])), ("create_run", 64, r1))
jev = row("SELECT * FROM journal WHERE id = ?", rec["journal_id"])
C.check("...and points at the journal event the call wrote", (jev["type"], jev["request_id"]),
        ("run.created", "rq-create"))
clock.advance(5)
r2 = s.create_run(**a)
C.check("a repeat of create_run returns the recorded result (same run id)", r2, r1)
C.check("...and writes nothing at all", snap(), after_first)
plan_bytes = open(PLAN_FILE, "rb").read()
C.check("a repeat passing the same plan as bytes (not a path) is the same payload",
        s.create_run(request_id="rq-create", feature="feat", command="implement",
                     plan_bytes=plan_bytes), r1)
C.raises("same id, other feature -> conflict", "conflict", lambda: s.create_run(**dict(a, feature="other")))
C.raises("same id, other command -> conflict", "conflict", lambda: s.create_run(**dict(a, command="spec")))
C.raises("same id, other worktree -> conflict", "conflict", lambda: s.create_run(**dict(a, worktree="/x")))
other_plan = os.path.join(os.path.dirname(PLAN_FILE), "spike.plan.json")
C.raises("same id, other plan -> conflict", "conflict",
         lambda: s.create_run(request_id="rq-create", feature="feat", command="implement",
                              plan_path=other_plan))
C.check("conflicts wrote nothing", snap(), after_first)

# add_task
t_args = dict(request_id="rq-add", run_id=RUN, ref="job-1", ref_kind="task")
t1 = s.add_task(**t_args)
snap1 = snap()
C.check("a repeat of add_task returns the same task id", s.add_task(**t_args), t1)
C.check("...with no second task and nothing written", snap(), snap1)
C.raises("same id, other ref -> conflict", "conflict", lambda: s.add_task(**dict(t_args, ref="job-2")))
C.raises("same id, other ref_kind -> conflict", "conflict", lambda: s.add_task(**dict(t_args, ref_kind="step")))
C.raises("same id, other operation (record_fact) -> conflict", "conflict",
         lambda: s.record_fact(request_id="rq-add", run_id=RUN, kind="agent", data={}))
e = C.raises("the conflict names the operation it clashed with", "conflict",
             lambda: s.close_run(request_id="rq-add", run_id=RUN, result="partial"))
C.check("...in its detail", e.detail["recorded_operation"], "add_task")
C.check("conflicts wrote nothing", snap(), snap1)

# record_fact: key order is not part of the payload
f1 = s.record_fact(request_id="rq-fact", run_id=RUN, kind="verdict",
                   data={"gate": "qe", "verdict": "PASS", "n": 1})
snap1 = snap()
C.check("a repeat with the keys in another order is the same payload",
        s.record_fact(request_id="rq-fact", run_id=RUN, kind="verdict",
                      data={"n": 1, "verdict": "PASS", "gate": "qe"}), f1)
C.check("...and wrote nothing (one fact, not two)", snap(), snap1)
C.raises("same id, other data -> conflict", "conflict",
         lambda: s.record_fact(request_id="rq-fact", run_id=RUN, kind="verdict",
                               data={"gate": "qe", "verdict": "FAIL", "n": 1}))
C.raises("same id, other kind -> conflict", "conflict",
         lambda: s.record_fact(request_id="rq-fact", run_id=RUN, kind="agent",
                               data={"gate": "qe", "verdict": "PASS", "n": 1}))
C.check("conflicts wrote nothing", snap(), snap1)

# claim / renew / bind / complete: a repeat is answered from the record, whatever the lease says now
k = new_task()
claim_args = dict(request_id="rq-claim", task_id=k, holder="w-1", duration_s=600)
c1 = s.claim(**claim_args)
snap1 = snap()
clock.advance(30)
C.check("a repeat of claim returns the recorded lease, token and expiry", s.claim(**claim_args), c1)
C.check("...with no second attempt and nothing written", snap(), snap1)
C.raises("same id, other holder -> conflict (not a second claim)", "conflict",
         lambda: s.claim(**dict(claim_args, holder="w-2")))
C.raises("same id, other duration -> conflict", "conflict",
         lambda: s.claim(**dict(claim_args, duration_s=601)))
C.check("conflicts wrote nothing", snap(), snap1)

ren_args = dict(request_id="rq-renew", task_id=k, holder="w-1", token=c1["token"], duration_s=600)
rn1 = s.renew(**ren_args)
snap1 = snap()
clock.advance(10)
C.check("a repeat of renew returns the recorded expiry, it does not extend again",
        s.renew(**ren_args), rn1)
C.check("...and wrote nothing", snap(), snap1)
C.raises("same id, other token -> conflict", "conflict", lambda: s.renew(**dict(ren_args, token=99)))
C.raises("same id, other duration -> conflict", "conflict", lambda: s.renew(**dict(ren_args, duration_s=5)))
C.check("conflicts wrote nothing", snap(), snap1)

bind_args = dict(request_id="rq-bind", task_id=k, holder="w-1", token=c1["token"],
                 execution_id="exec-rq", session_id="sess-rq")
b1 = s.bind_execution(**bind_args)
snap1 = snap()
C.check("a repeat of bind_execution returns the record (not invalid_transition)",
        s.bind_execution(**bind_args), b1)
C.check("...and wrote nothing (one execution)", snap(), snap1)
C.raises("same id, other execution -> conflict", "conflict",
         lambda: s.bind_execution(**dict(bind_args, execution_id="exec-other")))
C.raises("same id, other session -> conflict", "conflict",
         lambda: s.bind_execution(**dict(bind_args, session_id="sess-other")))

comp_args = dict(request_id="rq-complete", task_id=k, holder="w-1", token=c1["token"],
                 outcome="succeeded", detail={"why": "ok"})
cp1 = s.complete(**comp_args)
snap1 = snap()
C.check("complete released the lease", row("SELECT lease_holder, state FROM tasks WHERE task_id = ?", k),
        {"lease_holder": None, "state": "succeeded"})
C.check("a repeat of complete AFTER the lease was released returns the recorded result",
        s.complete(**comp_args), cp1)
C.check("...not stale_lease, and nothing written", snap(), snap1)
C.raises("the same call under a NEW request id is stale_lease (control)", "stale_lease",
         lambda: s.complete(**dict(comp_args, request_id=rid())))
C.raises("same id, other outcome -> conflict, even though the lease is gone", "conflict",
         lambda: s.complete(**dict(comp_args, outcome="failed")))
C.raises("same id, other detail -> conflict", "conflict",
         lambda: s.complete(**dict(comp_args, detail={"why": "other"})))
C.raises("same id, other holder -> conflict (a different caller is not a repeat)", "conflict",
         lambda: s.complete(**dict(comp_args, holder="w-2")))
C.check("the refused calls wrote nothing", snap(), snap1)
C.check("a repeat of the old renew / bind / claim still answers from the record after completion",
        (s.renew(**ren_args), s.bind_execution(**bind_args), s.claim(**claim_args)), (rn1, b1, c1))

# close_run
RUN2 = s.create_run(request_id=rid(), feature="f2", command="implement", plan_path=PLAN_FILE)["run_id"]
cl_args = dict(request_id="rq-close", run_id=RUN2, result="completed")
cl1 = s.close_run(**cl_args)
snap1 = snap()
C.check("a repeat of close_run (run now closed) returns the recorded result", s.close_run(**cl_args), cl1)
C.check("...and wrote nothing", snap(), snap1)
C.raises("same id, other result -> conflict", "conflict", lambda: s.close_run(**dict(cl_args, result="partial")))

# ── a failed call is NOT recorded: a repeat is evaluated afresh ─────────────────────────────
tf = new_task()
before = snap()
e1 = C.raises("a call that fails (unknown step ref)", "not_found",
              lambda: s.add_task(request_id="rq-fail", run_id=RUN, ref="no-such-step", ref_kind="step"))
C.check("a refused call leaves no request, no journal event, nothing", snap(), before)
C.raises("its repeat is evaluated again (and refused again)", "not_found",
         lambda: s.add_task(request_id="rq-fail", run_id=RUN, ref="no-such-step", ref_kind="step"))
C.check("...still nothing recorded", snap(), before)
ok = s.add_task(request_id="rq-fail", run_id=RUN, ref="late-task", ref_kind="task")
C.check("the same id with a different payload is then free to succeed (nothing was pinned)",
        row("SELECT operation FROM requests WHERE request_id = 'rq-fail'")["operation"], "add_task")

RUN3 = s.create_run(request_id=rid(), feature="f3", command="implement", plan_path=PLAN_FILE)["run_id"]
tt = s.add_task(request_id=rid(), run_id=RUN3, ref="blocker", ref_kind="task")["task_id"]
C.raises("close_run refused while a task is open", "invalid_transition",
         lambda: s.close_run(request_id="rq-close-later", run_id=RUN3, result="completed"))
cc = s.claim(request_id=rid(), task_id=tt, holder="w")
s.bind_execution(request_id=rid(), task_id=tt, holder="w", token=cc["token"], execution_id="exec-late")
s.complete(request_id=rid(), task_id=tt, holder="w", token=cc["token"], outcome="succeeded")
C.check("the same request id succeeds once the cause is gone (the refusal was not pinned to it)",
        s.close_run(request_id="rq-close-later", run_id=RUN3, result="completed")["state"], "closed")

# an expiry found by the holder's own call: committed, but the call itself is not a recorded success
ke = claimed(duration_s=60)
clock.advance(61)
before_req = count("requests")
C.raises("renewing an expired lease -> lease_expired", "lease_expired",
         lambda: s.renew(request_id="rq-expired", **lease(ke)))
C.check("the expiry is on file, the request is not", (row("SELECT state, state_reason FROM tasks WHERE task_id = ?",
                                                          ke["task_id"]), count("requests")),
        ({"state": "recovery_required", "state_reason": "lease_expired"}, before_req))
snap1 = snap()
C.raises("its repeat is refused again, writing nothing", "lease_expired",
         lambda: s.renew(request_id="rq-expired", **lease(ke)))
C.check("...nothing changed", snap(), snap1)

# the request is written in the same transaction as the mutation (AC-2.1): a crash between them
# leaves neither
class Boom(Exception):
    pass


def boom():
    raise Boom()


for point in ("mid_txn_after_state", "mid_txn_after_event"):
    kk = new_task()
    before = snap()
    hooks.install(point, boom)
    try:
        s.claim(request_id="rq-crash-" + point, task_id=kk, holder="w")
        got = "no crash"
    except Boom:
        got = "crashed"
    finally:
        hooks.clear()
    C.check("a claim crashing at %s" % point, got, "crashed")
    C.check("...left neither the mutation, its event nor its request", snap(), before)
    again = s.claim(request_id="rq-crash-" + point, task_id=kk, holder="w")
    C.check("...and the same request id then simply succeeds", again["token"], 1)

# the record is in the database, not in the process: a second connection sees it
s_b = Store.open(repo, clock=clock)
C.check("a second connection answers a repeat from the same record", s_b.add_task(**t_args), t1)
C.raises("...and refuses a conflicting one", "conflict", lambda: s_b.add_task(**dict(t_args, ref="zzz")))
s_b.close()

# argument errors are usage errors and happen before anything is looked up
for bad in ("", None, "x" * 201):
    try:
        s.add_task(**dict(t_args, request_id=bad))
        got = "no error"
    except ValueError:
        got = "ValueError"
    C.check("request_id %r is a usage error" % (bad if bad is None or len(bad) < 5 else "x*201"),
            got, "ValueError")

# ══ runtime events (AC-5.1) ══════════════════════════════════════════════════════════════
adapter = FakeAdapter()


def play(scenario, cancel=False):
    """Run one WF-005 fake scenario; returns (execution_id, session_id, [Event.to_json()])."""
    ex = adapter.start(StartRequest(prompt="p", cwd="/tmp", metadata={"scenario": scenario}))
    if cancel:
        adapter.cancel(ex.execution_id)
    return ex.execution_id, ex.session_id, [e.to_json() for e in adapter.events(ex.execution_id)]


def bound(execution_id, session_id=None):
    k = claimed()
    s.bind_execution(request_id=rid(), task_id=k["task_id"], holder=k["holder"], token=k["token"],
                     execution_id=execution_id, session_id=session_id)
    return k


def execution(eid):
    return row("SELECT * FROM executions WHERE execution_id = ?", eid)


def event_rows(eid):
    return rows("SELECT * FROM runtime_events WHERE execution_id = ? ORDER BY seq", eid)


def event_journal(eid):
    return [json.loads(r["data"]) for r in rows(
        "SELECT data FROM journal WHERE type = 'execution.event' ORDER BY id")
        if json.loads(r["data"])["execution_id"] == eid]


def terminal_of(events):
    return [e for e in events if e["type"] == "session_ended"][0]


SCENARIOS = ("success", "failure", "duplicate_terminal", "cancel_race", "events_after_terminal",
             "interrupted", "malformed_terminal", "denied_tool", "usage_increment", "missing_usage")
for name in SCENARIOS:
    eid, sid, events = play(name, cancel=(name == "cancel_race"))
    bound(eid, sid)
    want_state = terminal_of(events)["data"]["state"]
    got = [s.ingest_event(event=e)["recorded"] for e in events]
    C.check("%s: every event of the stream is recorded once" % name, got, [True] * len(events))
    ex = execution(eid)
    C.check("%s: harness_state comes from the one session_ended" % name,
            (ex["harness_state"], ex["last_seq"]), (want_state, events[-1]["seq"]))
    stored = event_rows(eid)
    C.check("%s: stored payloads are the events, canonical, source untouched" % name,
            [json.loads(r["payload"]) for r in stored], events)
    C.check("%s: exactly one terminal in the journal" % name,
            [j["role"] for j in event_journal(eid)].count("terminal"), 1)
    before = snap()
    C.check("%s: re-ingesting the whole stream records nothing" % name,
            [s.ingest_event(event=e)["recorded"] for e in events], [False] * len(events))
    C.check("%s: ...in reverse order too" % name,
            [s.ingest_event(event=e)["recorded"] for e in reversed(events)], [False] * len(events))
    C.check("%s: ...and writes nothing at all" % name, snap(), before)

# duplicate_terminal: the fake reports the second terminal as ONE adapter-sourced protocol_violation
eid, sid, events = play("duplicate_terminal")
C.check("duplicate_terminal: the adapter reports the extra terminal as an error event",
        [(e["type"], e["source"]) for e in events if e["type"] == "error"], [("error", "adapter")])
bound(eid, sid)
for e in events:
    s.ingest_event(event=e)
err = [json.loads(r["payload"]) for r in event_rows(eid) if json.loads(r["payload"])["type"] == "error"][0]
C.check("duplicate_terminal: its source stays 'adapter' (never rewritten)", err["source"], "adapter")
C.check("duplicate_terminal: the first terminal (succeeded) stands", execution(eid)["harness_state"], "succeeded")

# the raw wire shape of duplicate_terminal: a second harness terminal after the first
base = {"execution_id": eid, "session_id": sid, "source": "harness", "at": "2026-01-01T00:00:01Z"}
last = events[-1]["seq"]
second = dict(base, seq=last + 1, type="session_ended",
              data={"state": "failed", "exit_status": 1, "reason": None})
before = len(event_rows(eid))
C.check("a second session_ended is recorded as evidence", s.ingest_event(event=second), {"recorded": True})
C.check("...as a stored event", len(event_rows(eid)), before + 1)
C.check("...but never a second terminal: harness_state is still the first",
        (execution(eid)["harness_state"], execution(eid)["last_seq"]), ("succeeded", last + 1))
C.check("...journalled as after_terminal, with no harness_state of its own",
        [(j["role"], "harness_state" in j) for j in event_journal(eid)][-1], ("after_terminal", False))
late = dict(base, seq=last + 2, type="message", data={"role": "assistant", "text": "late"})
C.check("a late message is evidence too", s.ingest_event(event=late), {"recorded": True})
C.check("...and changes no state", execution(eid)["harness_state"], "succeeded")
C.check("an identical repeat of the second terminal is a no-op", s.ingest_event(event=second), {"recorded": False})

# cancel_race: the harness ended on its own at the instant of cancel(); the adapter's own
# cancelled terminal arriving later is evidence, the harness's terminal stands
eid, sid, events = play("cancel_race", cancel=True)
bound(eid, sid)
for e in events:
    s.ingest_event(event=e)
C.check("cancel_race: the natural terminal won (succeeded, not cancelled)", execution(eid)["harness_state"], "succeeded")
adapter_end = dict(base, execution_id=eid, session_id=sid, seq=events[-1]["seq"] + 1, source="adapter",
                   type="session_ended",
                   data={"state": "cancelled", "exit_status": None,
                         "reason": {"code": "cancel_requested", "detail": "cancel landed after the end"}})
C.check("cancel_race: an adapter-sourced cancelled terminal afterwards is recorded", s.ingest_event(event=adapter_end),
        {"recorded": True})
C.check("cancel_race: ...and does not become the terminal", execution(eid)["harness_state"], "succeeded")
C.check("cancel_race: ...its source is kept as 'adapter'",
        json.loads(event_rows(eid)[-1]["payload"])["source"], "adapter")

# the other order: an adapter-observed terminal first, a harness terminal later -> the first wins
k = bound("exec-adapter-first")
mk = lambda seq, typ, source, data: {"seq": seq, "type": typ, "execution_id": "exec-adapter-first",
                                     "session_id": None, "at": "2026-01-01T00:00:00Z",
                                     "source": source, "data": data}
s.ingest_event(event=mk(0, "session_started", "harness", {"session_id": "x", "resumed": False}))
s.ingest_event(event=mk(1, "session_ended", "adapter",
                        {"state": "interrupted", "exit_status": None,
                         "reason": {"code": "stream_closed", "detail": "eof"}}))
s.ingest_event(event=mk(2, "session_ended", "harness", {"state": "succeeded", "exit_status": 0, "reason": None}))
C.check("the first terminal wins whoever observed it", execution("exec-adapter-first")["harness_state"], "interrupted")

# the harness's fact and the caller's outcome are never merged
att = row("SELECT state FROM attempts WHERE attempt_id = ?", k["attempt_id"])
C.check("ingesting a terminal leaves the attempt and the task as the caller left them",
        (att["state"], row("SELECT state FROM tasks WHERE task_id = ?", k["task_id"])["state"]),
        ("running", "running"))
s.complete(request_id=rid(), outcome="failed", **lease(k))
late2 = mk(3, "message", "harness", {"role": "assistant", "text": "after complete"})
C.check("events are still accepted after the attempt completed (no lease involved)",
        s.ingest_event(event=late2), {"recorded": True})
C.check("...and the caller's outcome stands", row("SELECT state FROM attempts WHERE attempt_id = ?",
                                                   k["attempt_id"])["state"], "failed")

# conflicts
k = bound("exec-conflict")
mk2 = lambda seq, typ="message", source="harness", data=None: {
    "seq": seq, "type": typ, "execution_id": "exec-conflict", "session_id": "s", "at": "2026-01-01T00:00:00Z",
    "source": source, "data": data or {"role": "assistant", "text": "t%d" % seq}}
s.ingest_event(event=mk2(0, "session_started", data={"session_id": "s", "resumed": False}))
s.ingest_event(event=mk2(1))
before = snap()
C.raises("the same key with another payload -> conflict", "conflict",
         lambda: s.ingest_event(event=mk2(1, data={"role": "assistant", "text": "different"})))
C.raises("the same key with another source -> conflict (source is never rewritten)", "conflict",
         lambda: s.ingest_event(event=mk2(1, "error", "adapter",
                                          {"error": {"code": "interrupted", "message": "m", "retryable": True,
                                                     "capability": None, "cause": None}})))
C.raises("the same key with another timestamp -> conflict", "conflict",
         lambda: s.ingest_event(event=dict(mk2(1), at="2026-01-01T00:00:09Z")))
C.check("conflicts wrote nothing", snap(), before)
s.ingest_event(event=mk2(5))
C.check("a gap in seq is accepted (the store records what it is given)", execution("exec-conflict")["last_seq"], 5)
before = snap()
e = C.raises("a new key behind last_seq -> conflict", "conflict", lambda: s.ingest_event(event=mk2(3)))
C.check("...naming the last seq", e.detail["last_seq"], 5)
C.raises("seq equal to last_seq with another payload -> conflict", "conflict",
         lambda: s.ingest_event(event=mk2(5, data={"role": "assistant", "text": "x"})))
C.check("...nothing written", snap(), before)
C.check("a later seq still goes in", s.ingest_event(event=mk2(6)), {"recorded": True})

# unknown execution, malformed events (usage errors), size cap
C.raises("an event for an execution that was never bound -> not_found", "not_found",
         lambda: s.ingest_event(event=dict(mk2(0, "session_started", data={"session_id": "s", "resumed": False}),
                                           execution_id="exec-nobody")))
good = mk2(7)
before = snap()
bad_events = {
    "not an object": [],
    "missing key": {k_: v for k_, v in good.items() if k_ != "at"},
    "extra key": dict(good, extra=1),
    "bool seq": dict(good, seq=True),
    "negative seq": dict(good, seq=-1),
    "unknown type": dict(good, type="telepathy"),
    "empty execution_id": dict(good, execution_id=""),
    "bad session_id": dict(good, session_id=3),
    "bad timestamp": dict(good, at="yesterday"),
    "unknown source": dict(good, source="human"),
    "adapter-sourced message (a fabricated harness event)": dict(good, source="adapter"),
    "data not an object": dict(good, data="text"),
    "session_ended with no valid state": dict(good, type="session_ended", data={"state": "kinda"}),
    "non-JSON data": dict(good, data={"x": float("nan")}),
}
for why, ev in bad_events.items():
    try:
        s.ingest_event(event=ev)
        got = "no error"
    except ValueError:
        got = "ValueError"
    C.check("malformed event (%s) is a usage error" % why, got, "ValueError")
C.check("...and none of them wrote anything", snap(), before)
big = mk2(8, data={"role": "assistant", "text": "x" * (256 * 1024)})
C.raises("an event over the size cap -> payload_too_large", "payload_too_large", lambda: s.ingest_event(event=big))
C.check("...nothing written", snap(), before)
C.check("an event just under the cap is accepted",
        s.ingest_event(event=mk2(8, data={"role": "assistant", "text": "x" * (200 * 1024)})), {"recorded": True})
C.check("a request id is not part of event ingestion: no request recorded for it",
        row("SELECT COUNT(*) AS c FROM requests WHERE operation = 'ingest_event'")["c"], 0)

# the journal carries one 'execution.event' per recorded event, linked from the stored row
jids = [r["journal_id"] for r in event_rows("exec-conflict")]
C.check("each stored event points at its own journal event",
        [row("SELECT type FROM journal WHERE id = ?", j)["type"] for j in jids], ["execution.event"] * len(jids))
try:
    conn.execute("UPDATE runtime_events SET payload = '{}' WHERE seq = 0")
    got = "updated"
except Exception as ex_:  # sqlite3.IntegrityError from the append-only trigger
    got = "append_only" if "append_only" in str(ex_) else str(ex_)
C.check("...and a stored event cannot be rewritten (database trigger)", got, "append_only")

# ══ effects (AC-5.3, AC-5.4) ═════════════════════════════════════════════════════════════
k = running()
clock.set(T0)
before = snap()
res = intent(k, "eff-1", what={"message": "feat: x"}, request_id="rq-eff-1")
C.check("intent returns the effect, its attempt and state intended",
        res, {"effect_id": "eff-1", "attempt_id": k["attempt_id"], "state": "intended"})
eff = row("SELECT * FROM effects WHERE effect_id = 'eff-1'")
C.check("the intent is persisted before the effect: kind, intent, verification, state, time",
        (eff["kind"], json.loads(eff["intent"]), json.loads(eff["verification"]), eff["state"],
         eff["intended_at"], eff["resolved_at"], eff["evidence"]),
        ("commit", {"message": "feat: x"}, {"git": "log"}, "intended", T0, None, None))
jv = [r for r in rows("SELECT * FROM journal WHERE type = 'effect.intended'")][-1]
C.check("...with its journal event in the same transaction, carrying the request id",
        (jv["request_id"], jv["attempt_id"], jv["task_id"], json.loads(jv["data"])["effect_id"]),
        ("rq-eff-1", k["attempt_id"], k["task_id"], "eff-1"))
C.check("...and one request on file", row("SELECT operation FROM requests WHERE request_id = 'rq-eff-1'")["operation"],
        "record_effect_intent")
C.check("a repeat of the intent request returns the record",
        intent(k, "eff-1", what={"message": "feat: x"}, request_id="rq-eff-1"), res)

# stable effect id: the same intent under a NEW request id is the same effect
before = snap()
C.check("the same effect_id and intent under a new request id returns the effect as it stands",
        intent(k, "eff-1", what={"message": "feat: x"}), res)
C.check("...and writes nothing", snap(), before)
for why, kw in (("another intent", dict(what={"message": "feat: y"})),
                ("another kind", dict(kind="push"))):
    C.raises("effect_id reused with %s -> conflict" % why, "conflict", lambda kw=kw: intent(k, "eff-1", **kw))
C.raises("effect_id reused with another verification -> conflict", "conflict",
         lambda: s.record_effect_intent(request_id=rid(), effect_id="eff-1", kind="commit",
                                        intent={"message": "feat: x"}, verification={"git": "other"}, **lease(k)))
k_other = running()
before = snap()
C.raises("effect_id reused by another attempt -> conflict", "conflict",
         lambda: intent(k_other, "eff-1", what={"message": "feat: x"}))
C.check("conflicts wrote nothing", snap(), before)

# two same-kind effects in one attempt are distinct (AC-5.4)
n_effects = count("effects")
r2 = intent(k, "eff-2", what={"message": "feat: x"})
C.check("a second commit with the same kind and intent text is a second effect (own id)",
        (r2["state"], count("effects") - n_effects), ("intended", 1))
r3 = intent(k, "eff-3", kind="commit", what={"message": "feat: z"})
C.check("a third, same kind: three distinct effects in one attempt",
        [r["effect_id"] for r in rows("SELECT effect_id FROM effects WHERE attempt_id = ? ORDER BY rowid",
                                      k["attempt_id"])], ["eff-1", "eff-2", "eff-3"])

# complete refused while one is unresolved
before = snap()
for outcome in ("succeeded", "failed", "cancelled"):
    e = C.raises("complete(%s) with intended effects -> refused" % outcome, "invalid_transition",
                 lambda outcome=outcome: s.complete(request_id=rid(), outcome=outcome, **lease(k)))
C.check("...saying why and which effects", (e.detail["reason"], sorted(x["effect_id"] for x in e.detail["effects"])),
        ("effect_unresolved", ["eff-1", "eff-2", "eff-3"]))
C.check("...and nothing changed (task, attempt, lease)", snap(), before)

# D4: an effect whose outcome is `unknown` (what recovery records) blocks completion too
s._conn.execute("UPDATE effects SET state = 'unknown' WHERE attempt_id = ?", (k["attempt_id"],))
before_unknown = snap()
e = C.raises("complete with `unknown` effects -> refused", "invalid_transition",
             lambda: s.complete(request_id=rid(), outcome="succeeded", **lease(k)))
C.check("...saying effect_unresolved and naming the unknown effects",
        (e.detail["reason"], sorted((x["effect_id"], x["state"]) for x in e.detail["effects"])),
        ("effect_unresolved", [("eff-1", "unknown"), ("eff-2", "unknown"), ("eff-3", "unknown")]))
C.check("...and nothing changed", snap(), before_unknown)
s._conn.execute("UPDATE effects SET state = 'intended' WHERE attempt_id = ?", (k["attempt_id"],))

# confirm
rc = s.confirm_effect(request_id="rq-conf-1", effect_id="eff-1", outcome="done",
                      evidence={"commit": "abc123"}, **lease(k))
C.check("confirm_effect returns the effect and its outcome", rc,
        {"effect_id": "eff-1", "attempt_id": k["attempt_id"], "state": "done"})
eff = row("SELECT * FROM effects WHERE effect_id = 'eff-1'")
C.check("...recording state, evidence and time", (eff["state"], json.loads(eff["evidence"]), eff["resolved_at"]),
        ("done", {"commit": "abc123"}, T0))
jv = rows("SELECT * FROM journal WHERE type = 'effect.confirmed'")[-1]
C.check("...with its event (request id, from/to) in the same transaction",
        (jv["request_id"], json.loads(jv["data"])["from"], json.loads(jv["data"])["to"]),
        ("rq-conf-1", "intended", "done"))
before = snap()
C.check("a repeat of the confirm request returns the record",
        s.confirm_effect(request_id="rq-conf-1", effect_id="eff-1", outcome="done",
                         evidence={"commit": "abc123"}, **lease(k)), rc)
C.check("the same confirmation under a new request id is a no-op", s.confirm_effect(
    request_id=rid(), effect_id="eff-1", outcome="done", evidence={"commit": "abc123"}, **lease(k)), rc)
C.check("...writing nothing", snap(), before)
C.raises("confirming it another way -> conflict (an outcome is recorded once)", "conflict",
         lambda: s.confirm_effect(request_id=rid(), effect_id="eff-1", outcome="not_done",
                                  evidence={"commit": "abc123"}, **lease(k)))
C.raises("confirming it with other evidence -> conflict", "conflict",
         lambda: s.confirm_effect(request_id=rid(), effect_id="eff-1", outcome="done",
                                  evidence={"commit": "zzz"}, **lease(k)))
C.check("the done effect now answers a re-sent intent with its state (the caller learns it is done)",
        intent(k, "eff-1", what={"message": "feat: x"})["state"], "done")
C.raises("complete is still refused: two effects are unresolved", "invalid_transition",
         lambda: s.complete(request_id=rid(), outcome="succeeded", **lease(k)))
s.confirm_effect(request_id=rid(), effect_id="eff-2", outcome="not_done", evidence={"observed": "no commit"}, **lease(k))
C.raises("complete is still refused: one is unresolved", "invalid_transition",
         lambda: s.complete(request_id=rid(), outcome="succeeded", **lease(k)))
s.confirm_effect(request_id=rid(), effect_id="eff-3", outcome="done", evidence={"commit": "def"}, **lease(k))
C.check("with every intent resolved (done or not_done) complete goes through",
        s.complete(request_id=rid(), outcome="succeeded", **lease(k))["outcome"], "succeeded")

# argument and ownership checks on both effect calls
k2 = running()
intent(k2, "eff-own")
for why, kw, code in (("a stranger holder", dict(holder="mallory"), "stale_lease"),
                      ("a stale token", dict(token=k2["token"] + 5), "stale_lease")):
    lz = dict(lease(k2), **kw)
    C.raises("record_effect_intent by %s -> %s" % (why, code), code,
             lambda lz=lz: s.record_effect_intent(request_id=rid(), effect_id="eff-x", kind="commit",
                                                  intent={}, verification={}, **lz))
    C.raises("confirm_effect by %s -> %s" % (why, code), code,
             lambda lz=lz: s.confirm_effect(request_id=rid(), effect_id="eff-own", outcome="done",
                                            evidence={}, **lz))
C.check("none of them recorded an effect", row("SELECT COUNT(*) AS c FROM effects WHERE effect_id = 'eff-x'")["c"], 0)
C.raises("confirming an effect that does not exist -> not_found", "not_found",
         lambda: s.confirm_effect(request_id=rid(), effect_id="eff-none", outcome="done", evidence={}, **lease(k2)))
C.raises("confirming another attempt's effect -> not_found", "not_found",
         lambda: s.confirm_effect(request_id=rid(), effect_id="eff-1", outcome="done", evidence={}, **lease(k2)))
for label, call in (
        ("an empty effect_id", lambda: intent(k2, "")),
        ("a non-object intent", lambda: s.record_effect_intent(request_id=rid(), effect_id="e", kind="c",
                                                              intent="x", verification={}, **lease(k2))),
        ("a non-object verification", lambda: s.record_effect_intent(request_id=rid(), effect_id="e", kind="c",
                                                                    intent={}, verification=[], **lease(k2))),
        ("an unknown outcome", lambda: s.confirm_effect(request_id=rid(), effect_id="eff-own",
                                                        outcome="maybe", evidence={}, **lease(k2))),
        ("non-object evidence", lambda: s.confirm_effect(request_id=rid(), effect_id="eff-own",
                                                         outcome="done", evidence="x", **lease(k2)))):
    try:
        call()
        got = "no error"
    except ValueError:
        got = "ValueError"
    C.check("%s is a usage error" % label, got, "ValueError")
C.raises("an oversized intent -> payload_too_large", "payload_too_large",
         lambda: s.record_effect_intent(request_id=rid(), effect_id="eff-big", kind="c",
                                        intent={"x": "y" * 70000}, verification={}, **lease(k2)))

# the dispatch effect happens between claim and bind: an intent is allowed on a claimed attempt
kc = claimed()
C.check("an effect intent on a claimed (not yet bound) attempt is recorded (the dispatch itself)",
        intent(kc, "eff-dispatch", kind="dispatch")["state"], "intended")

# an expired lease cannot record or confirm; the expiry is committed (AC-4.3), the intent is not
ke = running(); intent(ke, "eff-exp")
clock.advance(901)
before_effects = count("effects")
C.raises("record_effect_intent after expiry -> lease_expired", "lease_expired",
         lambda: intent(ke, "eff-late"))
C.check("...the task moved to recovery_required, no effect added",
        (row("SELECT state, state_reason FROM tasks WHERE task_id = ?", ke["task_id"]),
         count("effects")), ({"state": "recovery_required", "state_reason": "lease_expired"}, before_effects))
C.raises("confirm_effect after expiry -> lease_expired", "lease_expired",
         lambda: s.confirm_effect(request_id=rid(), effect_id="eff-exp", outcome="done", evidence={}, **lease(ke)))
C.check("...the intent stays visible as unresolved",
        row("SELECT state FROM effects WHERE effect_id = 'eff-exp'")["state"], "intended")
clock.set(T0)

# ══ no write transaction spans the caller's effect (AC-2.10) ═════════════════════════════
kx = running()
spec = {"task_id": kx["task_id"], "holder": kx["holder"], "token": kx["token"], "effect_id": "eff-span",
        "kind": "commit", "intent": {"message": "m"}, "verification": {"git": "log"},
        "evidence": {"commit": "c0ffee"}}
caller = T.spawn(["effect-caller", repo, json.dumps(spec)], stdin="")
line = json.loads(caller.stdout.readline())  # blocks until the intent is committed: the barrier
C.check("the caller recorded its intent and reported it", line["stage"], "intended")
C.check("...with no transaction open in the caller's connection", line["in_transaction"], False)
C.check("...and none open in this process either", conn.in_transaction, False)
C.check("the intent is visible to another process before the effect runs",
        row("SELECT state FROM effects WHERE effect_id = 'eff-span'")["state"], "intended")
writer = T.spawn(["write-meanwhile", repo, json.dumps({"request_id": "rq-meanwhile", "run_id": RUN})], stdin=None)
out, err = writer.communicate(timeout=60)
res = json.loads(out)
C.check("a second process writes while the caller sits between intent and confirm (100 ms busy timeout)",
        (writer.returncode, res.get("ok")), (0, True))
C.check("...and this process writes too", s.record_fact(request_id=rid(), run_id=RUN, kind="agent", data={"by": "parent"})["kind"], "agent")
caller.stdin.write("go\n")
caller.stdin.flush()
done = json.loads(caller.stdout.readline())
caller.stdin.close()
caller.wait(timeout=60)
C.check("the caller then confirms, its lease untouched by the other writers", (done["stage"], caller.returncode), ("confirmed", 0))
C.check("the effect is done with the caller's evidence",
        (row("SELECT state, evidence FROM effects WHERE effect_id = 'eff-span'")["state"],
         json.loads(row("SELECT evidence FROM effects WHERE effect_id = 'eff-span'")["evidence"])),
        ("done", {"commit": "c0ffee"}))
C.check("the second process's fact is on file", row("SELECT COUNT(*) AS c FROM requests WHERE request_id = 'rq-meanwhile'")["c"], 1)

# the API has no callback that would hold a transaction: both effect calls leave the connection idle
ky = running()
intent(ky, "eff-idle")
C.check("after record_effect_intent the connection holds no transaction", conn.in_transaction, False)
s.confirm_effect(request_id=rid(), effect_id="eff-idle", outcome="done", evidence={}, **lease(ky))
C.check("after confirm_effect neither", conn.in_transaction, False)

# ── bookkeeping ────────────────────────────────────────────────────────────────────────────
src = "".join(open(os.path.join(T.SCRIPTS, "forgerun", n_), encoding="utf-8").read()
              for n_ in ("store.py", "canonical.py"))
C.true("no sleeping in the library or the suite", ("time." + "sleep") not in src
       and ("time." + "sleep") not in open(__file__, encoding="utf-8").read())
C.true("no universal (run, task, attempt, type) key anywhere: effects key on their own effect_id",
       "PRIMARY KEY" not in src and row("SELECT sql FROM sqlite_master WHERE name = 'effects'")["sql"].count("effect_id TEXT PRIMARY KEY") == 1)
s.close()
T.cleanup(ROOT)
C.done()
