#!/usr/bin/env python3
"""forgerun recovery: reconcile in three phases, and the human exit (US-6, AC-1.2, AC-10.7, AC-10.13).

  scan    one read transaction: expired leases, executions with no ingested terminal, intents,
          runs whose stored plan fails its hash or schema check
  ask     NO transaction: a caller-supplied read-only session probe and a verifier, in a worker
          thread with an injectable timer (nothing here sleeps)
  record  one write transaction per task, compare-and-set against what the scan saw

The session probe is built on the WF-005 fake adapter's `result()`; a call log proves recovery
never starts, resumes, cancels or launches anything. Races are staged INSIDE the probe, over a
second connection (another process), then the record phase must notice and write nothing stale.

Run: python wellforge-plugin/scripts/tests/forgerun-recovery.test.py  (a SQLite >= 3.51.3 Python)
"""
import hashlib
import importlib
import json
import os
import shutil
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import FakeClock, Store  # noqa: E402
from forgerun.clock import format_ts, parse_ts  # noqa: E402

# The WF-005 fake adapter is located by directory, not by package name (harness-runtime.test.py
# forbids the name under wellforge-plugin/).
REPO_ROOT = os.path.dirname(os.path.dirname(T.SCRIPTS))
RUNTIME_DIR = os.path.join(REPO_ROOT, "adapters", "runtime")
sys.path.insert(0, RUNTIME_DIR)
_PKG = [d for d in sorted(os.listdir(RUNTIME_DIR)) if os.path.isdir(os.path.join(RUNTIME_DIR, d, "fake"))]
assert len(_PKG) == 1, _PKG
FakeAdapter = importlib.import_module(_PKG[0] + ".fake.adapter").FakeAdapter
StartRequest = importlib.import_module(_PKG[0] + ".interface").StartRequest
AdapterError = importlib.import_module(_PKG[0] + ".errors").AdapterError
ErrorCode = importlib.import_module(_PKG[0] + ".errors").ErrorCode
Unsupported = importlib.import_module(_PKG[0] + ".errors").Unsupported

C = T.Checker("forgerun-recovery")
ROOT = T.make_tmp()
PLAN_SRC = os.path.join(os.path.dirname(T.SCRIPTS), "config", "workflows", "compiled", "mvp.plan.json")
T0 = "2026-12-06T10:00:00.000000Z"
TABLES = ("runs", "tasks", "attempts", "executions", "runtime_events", "effects", "requests",
          "journal", "plans")

repo = T.make_repo(ROOT, "r")
clock = FakeClock(T0)
s = Store.open(repo, clock=clock)
conn = s._conn

n = [0]


def rid():
    n[0] += 1
    return "req-%d" % n[0]


def rows(sql, *args):
    cur = conn.execute(sql, args)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def row(sql, *args):
    r = rows(sql, *args)
    return r[0] if r else None


def count(table):
    return conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]


def snap():
    """Every table, whole: what a dry run, a second pass or a raced task must leave as it was."""
    out = {}
    for t in TABLES:
        body = rows("SELECT * FROM %s ORDER BY rowid" % t)
        out[t] = (len(body), hashlib.sha256(repr(body).encode()).hexdigest()[:12])
    return out


def task(tid):
    return row("SELECT * FROM tasks WHERE task_id = ?", tid)


def attempts(tid):
    return rows("SELECT * FROM attempts WHERE task_id = ? ORDER BY seq", tid)


def effect(eid):
    return row("SELECT * FROM effects WHERE effect_id = ?", eid)


def events(tid, *types):
    q = "SELECT id, type, request_id, data FROM journal WHERE task_id = ?"
    if types:
        q += " AND type IN (%s)" % ",".join("?" * len(types))
    return [dict(id=r["id"], type=r["type"], request_id=r["request_id"], data=json.loads(r["data"]))
            for r in rows(q + " ORDER BY id", tid, *types)]


def plus(ts, seconds):
    from datetime import timedelta
    return format_ts(parse_ts(ts) + timedelta(seconds=seconds))


def entry(rep, tid):
    got = [e for e in rep["tasks"] if e["task_id"] == tid]
    return got[0] if len(got) == 1 else None


def state(tid):
    t = task(tid)
    return (t["state"], t["state_reason"])


# ── a run from a plan copy (so the on-disk plan can change later) ────────────────────────────
def new_run(store=None, name=None):
    store = store or s
    n[0] += 1
    path = os.path.join(ROOT, "plan-%d.json" % n[0])
    shutil.copy(PLAN_SRC, path)
    rid_ = store.create_run(request_id=rid(), feature="f%d" % n[0], command="implement",
                            plan_path=path)["run_id"]
    return rid_, path


RUN, RUN_PLAN_PATH = new_run()


def make_task(run=None, holder="w", duration_s=60, execution_id=None, bind=True, store=None):
    store = store or s
    n[0] += 1
    t = store.add_task(request_id=rid(), run_id=run or RUN, ref="t%d" % n[0], ref_kind="task")["task_id"]
    c = store.claim(request_id=rid(), task_id=t, holder=holder, duration_s=duration_s)
    k = {"task_id": t, "holder": holder, "token": c["token"], "attempt_id": c["attempt_id"],
         "execution_id": None}
    if bind:
        k["execution_id"] = execution_id or "exec-x%d" % n[0]
        store.bind_execution(request_id=rid(), task_id=t, holder=holder, token=c["token"],
                             execution_id=k["execution_id"], session_id="sess-%d" % n[0])
    return k


def lease(k):
    return dict(task_id=k["task_id"], holder=k["holder"], token=k["token"])


def expire(seconds=1000):
    clock.advance(seconds)


def intent(k, effect_id, kind="commit", what=None):
    return s.record_effect_intent(request_id=rid(), effect_id=effect_id, kind=kind,
                                  intent=what or {"message": "m-" + effect_id},
                                  verification={"git": "log", "id": effect_id}, **lease(k))


# ── the WF-005 fake adapter, behind a call log, and a probe built on its result() ────────────
class Spy:
    """Delegates to the fake adapter and records every operation called on it."""

    def __init__(self, inner):
        self.inner = inner
        self.calls = []

    def __getattr__(self, name):
        target = getattr(self.inner, name)
        if not callable(target):
            return target

        def call(*a, **kw):
            self.calls.append(name)
            return target(*a, **kw)
        return call


ADAPTER = FakeAdapter()
SPY = Spy(ADAPTER)


def start_session(scenario="success"):
    ex = ADAPTER.start(StartRequest(prompt="p", cwd="/tmp", metadata={"scenario": scenario}))
    return ex.execution_id, ex.session_id


def probe_on(spy):
    """Read-only: result() only. Maps the fake's answers to the probe protocol."""
    def probe(execution):
        try:
            res = spy.result(execution["execution_id"])
        except Unsupported as e:
            return "unsupported", {"capability": e.capability}
        except AdapterError as e:
            if e.info.code is ErrorCode.EXECUTION_NOT_FOUND:
                return "not_found", {"code": e.info.code.value}
            if e.info.code is ErrorCode.INVALID_STATE:
                return "active", {"code": e.info.code.value}
            return "inconclusive", {"code": e.info.code.value}
        return "ended", {"state": res.state.value, "exit_status": res.exit_status}
    return probe


PROBE = probe_on(SPY)


class Answers:
    """A scripted probe: execution_id -> (answer, evidence); records what it was asked."""

    def __init__(self, table=None, default=("unknown", {"why": "not scripted"})):
        self.table = dict(table or {})
        self.default = default
        self.asked = []

    def __call__(self, execution):
        self.asked.append(execution)
        return self.table.get(execution["execution_id"], self.default)


def never_probe(execution):
    raise AssertionError("the probe must not be asked about %r" % (execution,))


# ══ scan + ask + record: the session probe's answers (AC-6.1, AC-6.2, AC-6.4) ════════════════

# ended -> the attempt is abandoned with the probe's evidence, the task is ready
eid, sid = start_session()
ADAPTER.settle(eid)
k_ended = make_task(execution_id=eid)
expire()
before_attempts = count("attempts")
rep = s.recover(request_id=rid(), session_probe=PROBE)
e = entry(rep, k_ended["task_id"])
C.check("report: applied pass", (rep["applied"], rep["changed"]), (True, True))
C.check("ended: task moves expired running -> ready",
        (e["from"], e["to"], e["reason"], e["outcome"]), ("running", "ready", None, "applied"))
C.check("ended: the probe's answer is reported", e["answer"], "ended")
C.check("ended: task row is ready, no reason", state(k_ended["task_id"]), ("ready", None))
a = attempts(k_ended["task_id"])[0]
C.check("ended: attempt abandoned with the closed reason",
        (a["state"], a["state_reason"], a["ended_at"] is not None),
        ("abandoned", "session_ended_without_outcome", True))
C.check("ended: the lease is released, the token counter is kept",
        (task(k_ended["task_id"])["lease_holder"], task(k_ended["task_id"])["lease_token"],
         task(k_ended["task_id"])["lease_expires_at"], task(k_ended["task_id"])["fence_counter"]),
        (None, None, None, 1))
C.check("ended: harness_state is NOT written by reconciliation (AC-3.4)",
        row("SELECT harness_state FROM executions WHERE execution_id = ?", eid)["harness_state"], None)
C.check("ended: recovery created no attempt", count("attempts"), before_attempts)
ev = events(k_ended["task_id"], "recovery.attempt_resolved")
C.check("ended: the attempt's resolution is journalled with the probe evidence",
        [(x["data"]["to"], x["data"]["reason"], x["data"]["answer"], x["data"]["evidence"]["state"])
         for x in ev], [("abandoned", "session_ended_without_outcome", "ended", "succeeded")])
C.check("ended: journal events carry the deterministic request id of the entry",
        {x["request_id"] for x in events(k_ended["task_id"], "recovery.attempt_resolved",
                                         "recovery.task_state")}, {e["request_id"]})
C.check("ended: lease_expired then ready are two journalled task transitions",
        [(x["data"]["from"], x["data"]["to"], x["data"]["reason"])
         for x in events(k_ended["task_id"], "recovery.task_state")],
        [("running", "recovery_required", "lease_expired"), ("recovery_required", "ready", None)])

# not_found -> the attempt is lost (session_not_found); ready when no intent is open
k_nf = make_task(execution_id="exec-never-started")
expire()
rep = s.recover(request_id=rid(), session_probe=PROBE)
e = entry(rep, k_nf["task_id"])
C.check("not_found: reported", (e["answer"], e["to"], e["outcome"]), ("not_found", "ready", "applied"))
a = attempts(k_nf["task_id"])[0]
C.check("not_found: attempt lost with session_not_found", (a["state"], a["state_reason"]),
        ("lost", "session_not_found"))
C.check("not_found: task ready", state(k_nf["task_id"]), ("ready", None))

# active -> unresolved, task stays in recovery_required(execution_unresolved), re-asked next pass
eid_active, _ = start_session("long_running")
k_act = make_task(execution_id=eid_active)
expire()
rep = s.recover(request_id=rid(), session_probe=PROBE)
e = entry(rep, k_act["task_id"])
C.check("active: reported", (e["answer"], e["to"], e["reason"]), ("active", "recovery_required",
                                                                     "execution_unresolved"))
C.check("active: task recovery_required(execution_unresolved), never ready",
        state(k_act["task_id"]), ("recovery_required", "execution_unresolved"))
C.check("active: attempt untouched", attempts(k_act["task_id"])[0]["state"], "running")
ADAPTER.settle(eid_active)
rep = s.recover(request_id=rid(), session_probe=PROBE)
C.check("active, later ended: the next pass resolves it", state(k_act["task_id"]), ("ready", None))
C.check("...with the attempt abandoned", attempts(k_act["task_id"])[0]["state"], "abandoned")

# unknown / unsupported / inconclusive / no probe: never ready, needs_human(execution_status_unknown)
for answer in ("unknown", "unsupported", "inconclusive"):
    k = make_task(execution_id="exec-" + answer)
    expire()
    pr = Answers({"exec-" + answer: (answer, {"note": answer})})
    rep = s.recover(request_id=rid(), session_probe=pr)
    e = entry(rep, k["task_id"])
    C.check("%s: reported" % answer, (e["answer"], e["to"], e["reason"]),
            (answer, "needs_human", "execution_status_unknown"))
    C.check("%s: task needs_human, not ready" % answer, state(k["task_id"]),
            ("needs_human", "execution_status_unknown"))
    C.check("%s: the attempt is not resolved" % answer, attempts(k["task_id"])[0]["state"], "running")
    C.check("%s: the lease columns are kept for the human" % answer,
            task(k["task_id"])["lease_holder"], "w")

k_nop = make_task(execution_id="exec-noprobe")
expire()
rep = s.recover(request_id=rid())
e = entry(rep, k_nop["task_id"])
C.check("no probe: answer unknown -> needs_human(execution_status_unknown)",
        (e["answer"], state(k_nop["task_id"])), ("unknown", ("needs_human", "execution_status_unknown")))

# an ingested terminal (session_ended) is an observation: no probe needed
eid_t, sid_t = start_session()
evs = [x.to_json() for x in ADAPTER.events(eid_t)]
k_term = make_task(execution_id=eid_t)
for ev_ in evs:
    s.ingest_event(event=ev_)
C.check("precondition: the terminal was ingested",
        row("SELECT harness_state FROM executions WHERE execution_id = ?", eid_t)["harness_state"],
        "succeeded")
expire()
rep = s.recover(request_id=rid(), session_probe=never_probe)
e = entry(rep, k_term["task_id"])
C.check("ingested terminal: resolved without asking the probe",
        (e["answer"], e["to"], state(k_term["task_id"])), ("ended", "ready", ("ready", None)))
C.check("...evidence says where it came from", e["evidence"]["source"], "ingested_terminal")
C.check("...attempt abandoned (the caller never recorded an outcome)",
        attempts(k_term["task_id"])[0]["state"], "abandoned")

# an attempt that never bound an execution has nothing to observe
k_unbound = make_task(bind=False)
expire()
rep = s.recover(request_id=rid(), session_probe=never_probe)
e = entry(rep, k_unbound["task_id"])
C.check("unbound attempt: nothing to observe -> needs_human(execution_status_unknown)",
        (e["answer"], state(k_unbound["task_id"])), ("unknown", ("needs_human", "execution_status_unknown")))

# a live lease is not touched, and the probe is not asked about it (it is only reported)
k_live = make_task(duration_s=80000, execution_id="exec-live")
rep = s.recover(request_id=rid(), session_probe=never_probe)
C.check("live lease: untouched", state(k_live["task_id"]), ("running", None))
C.check("live lease: no entry", entry(rep, k_live["task_id"]), None)
C.check("live lease: reported as an unfinished execution",
        k_live["execution_id"] in [x["execution_id"] for x in rep["scanned"]["unfinished_executions"]],
        True)

# expiry boundary: the instant itself is expired (T3), one microsecond before is not
k_edge = make_task(duration_s=10, execution_id="exec-edge")
exp_at = task(k_edge["task_id"])["lease_expires_at"]
clock.set(plus(exp_at, -0.000001))
rep = s.recover(request_id=rid(), session_probe=never_probe)
C.check("one microsecond before expiry: not a candidate", entry(rep, k_edge["task_id"]), None)
clock.set(exp_at)
pr = Answers({"exec-edge": ("ended", {})})
rep = s.recover(request_id=rid(), session_probe=pr)
C.check("at the expiry instant: a candidate", (entry(rep, k_edge["task_id"]) or {}).get("to"), "ready")
clock.set(plus(exp_at, 5000))

# a task the HOLDER found expired (renew -> recovery_required(lease_expired)) is also recovered
k_held = make_task(duration_s=10, execution_id="exec-held")
expire(100)
C.raises("holder's renew finds the lease expired", "lease_expired",
         lambda: s.renew(request_id=rid(), **lease(k_held)))
C.check("precondition: recovery_required(lease_expired)", state(k_held["task_id"]),
        ("recovery_required", "lease_expired"))
rep = s.recover(request_id=rid(), session_probe=Answers({"exec-held": ("ended", {})}))
e = entry(rep, k_held["task_id"])
C.check("recovery_required(lease_expired) -> ready by recovery",
        (e["from"], e["to"], state(k_held["task_id"])), ("recovery_required", "ready", ("ready", None)))
C.check("...only the second transition is journalled (it was already recovery_required)",
        [(x["data"]["from"], x["data"]["to"]) for x in events(k_held["task_id"], "recovery.task_state")],
        [("recovery_required", "ready")])


# ══ ask: the probe is guarded - exception, garbage, timeout (AC-6.2, AC-10.13) ════════════════
def join_workers():
    for th in threading.enumerate():
        if th.name.startswith("forgerun-ask"):
            th.join(10)


def needs_human_unknown(k):
    return state(k["task_id"]) == ("needs_human", "execution_status_unknown") \
        and attempts(k["task_id"])[0]["state"] == "running"


k_raise = make_task(execution_id="exec-raise")
expire()


def boom(execution):
    raise RuntimeError("probe exploded")


rep = s.recover(request_id=rid(), session_probe=boom)
e = entry(rep, k_raise["task_id"])
C.check("a probe that raises answers inconclusive", e["answer"], "inconclusive")
C.check("...with the exception as evidence", (e["evidence"]["error"], e["evidence"]["message"]),
        ("RuntimeError", "probe exploded"))
C.check("...and the task is needs_human(execution_status_unknown), never ready",
        needs_human_unknown(k_raise), True)

garbage = [("None", None), ("a bare string", "ended"), ("a one-tuple", ("ended",)),
           ("an unknown answer", ("maybe", {})), ("a non-string answer", (7, {})),
           ("a three-tuple", ("ended", {}, {}))]
for label, value in garbage:
    k = make_task()
    expire()
    rep = s.recover(request_id=rid(), session_probe=lambda ex, v=value: v)
    e = entry(rep, k["task_id"])
    C.check("probe returns %s: inconclusive, task needs_human" % label,
            (e["answer"], needs_human_unknown(k)), ("inconclusive", True))
    C.check("...the evidence says the answer was not understood", e["evidence"].get("error"),
            "invalid_probe_answer")

k = make_task(execution_id="exec-ev")
expire()
rep = s.recover(request_id=rid(), session_probe=lambda ex: ("ended", "just text"))
C.check("evidence that is not an object is wrapped, the answer stands",
        (entry(rep, k["task_id"])["answer"], entry(rep, k["task_id"])["evidence"]),
        ("ended", {"value": "just text"}))
k = make_task(execution_id="exec-ev2")
expire()
rep = s.recover(request_id=rid(), session_probe=lambda ex: ("ended", {"bad": {1, 2}}))
C.check("evidence that is not JSON is replaced, the answer stands",
        (entry(rep, k["task_id"])["answer"], entry(rep, k["task_id"])["evidence"]["error"]),
        ("ended", "evidence_not_serializable"))
k = make_task(execution_id="exec-ev3")
expire()
rep = s.recover(request_id=rid(), session_probe=lambda ex: ("ended", {"blob": "x" * 100000}))
ev3 = entry(rep, k["task_id"])["evidence"]
C.check("evidence over the cap is replaced by a marker", (ev3["error"], ev3["limit"]),
        ("evidence_too_large", 65536))

# timeout: the injected timer decides, the probe is abandoned, a late answer is ignored
gate = threading.Event()
started = threading.Event()


def hang(execution):
    started.set()
    gate.wait(30)
    return "ended", {"late": True}


k_hang = make_task(execution_id="exec-hang")
expire()
seen_timeouts = []


def instant_timer(done, timeout_s):
    seen_timeouts.append(timeout_s)
    started.wait(10)  # the worker really is running the probe
    C.check("the timer is called with no transaction open on the store",
            s._conn.in_transaction, False)
    return False  # it timed out, immediately: no sleeping


rep = s.recover(request_id=rid(), session_probe=hang, timer=instant_timer, probe_timeout_s=7)
e = entry(rep, k_hang["task_id"])
C.check("the timer received probe_timeout_s", seen_timeouts, [7])
C.check("a probe that times out answers inconclusive with a timeout evidence",
        (e["answer"], e["evidence"]), ("inconclusive", {"error": "timeout", "timeout_s": 7}))
C.check("...the task is needs_human, never ready", needs_human_unknown(k_hang), True)
gate.set()
join_workers()
C.check("a late answer from the abandoned probe changes nothing", needs_human_unknown(k_hang), True)

k = make_task(execution_id="exec-default-timeout")
expire()
seen_timeouts.clear()
rep = s.recover(request_id=rid(), session_probe=lambda ex: ("ended", {}),
                timer=lambda done, t: (seen_timeouts.append(t), done.wait(t))[1])
C.check("the default probe timeout is 30 s", seen_timeouts, [30])
C.check("a probe that answers in time is used", state(k["task_id"]), ("ready", None))

k = make_task(execution_id="exec-real-timer")
expire()
never = threading.Event()
rep = s.recover(request_id=rid(), session_probe=lambda ex: (never.wait(30), ("ended", {}))[1],
                probe_timeout_s=0.02)
C.check("the default timer enforces the timeout with a real (short) wait",
        (entry(rep, k["task_id"])["answer"], state(k["task_id"])),
        ("inconclusive", ("needs_human", "execution_status_unknown")))
never.set()
join_workers()

for bad in (0, -1, True, "5", 3601, float("nan")):
    try:
        s.recover(request_id=rid(), probe_timeout_s=bad)
        got = "no error"
    except ValueError:
        got = "ValueError"
    C.check("probe_timeout_s=%r is a usage error" % (bad,), got, "ValueError")

# the probe runs outside any transaction: a second connection can write while it is asked
k = make_task(execution_id="exec-outside")
expire()
asked_ctx = []


def writes_meanwhile(execution):
    other = Store.open(repo, clock=clock, busy_timeout_ms=100)  # shortest wait: a held lock fails fast
    try:
        other.record_fact(request_id="meanwhile-%d" % n[0], run_id=RUN, kind="agent", data={"x": 1})
        asked_ctx.append(("wrote", sorted(execution)))
    finally:
        other.close()
    return "ended", {}


rep = s.recover(request_id=rid(), session_probe=writes_meanwhile)
C.check("a write by another connection succeeded while the probe was asked",
        asked_ctx[0][0], "wrote")
C.check("the probe is given the execution and its owners",
        asked_ctx[0][1], ["attempt_id", "execution_id", "run_id", "session_id", "task_id"])


# ══ effects: the verifier, and the ready gate (AC-6.3, AC-6.4) ════════════════════════════════
class Verdicts:
    """A scripted verifier: effect_id -> (outcome, evidence); records what it was asked."""

    def __init__(self, table):
        self.table = dict(table)
        self.asked = []

    def __call__(self, effect):
        self.asked.append(effect)
        return self.table.get(effect["effect_id"], ("unknown", {"why": "not scripted"}))


def with_session(answer="ended", **kw):
    """A running task and its scripted probe; the caller records intents, then lets it lapse."""
    k = make_task(**kw)
    return k, Answers({k["execution_id"]: (answer, {"scripted": answer})})


def effect_states(k):
    return {r["effect_id"]: r["state"] for r in rows(
        "SELECT effect_id, state FROM effects WHERE attempt_id = ?", k["attempt_id"])}


# ended + done and not_done -> both recorded, the task is ready
k, pr = with_session("ended")
intent(k, "ef-done-1")
intent(k, "ef-notdone-1", kind="dispatch")
vd = Verdicts({"ef-done-1": ("done", {"sha": "abc"}), "ef-notdone-1": ("not_done", {"seen": False})})
expire()
rep = s.recover(request_id=rid(), session_probe=pr, verifier=vd)
e = entry(rep, k["task_id"])
C.check("verifier: done and not_done are recorded as the effect's state",
        effect_states(k), {"ef-done-1": "done", "ef-notdone-1": "not_done"})
C.check("verifier: the evidence is stored on the effect",
        (json.loads(effect("ef-done-1")["evidence"]), effect("ef-done-1")["resolved_at"] is not None),
        ({"sha": "abc"}, True))
C.check("all intents resolved and the attempt resolved -> ready", (e["to"], state(k["task_id"])),
        ("ready", ("ready", None)))
C.check("the entry lists each effect's transition",
        sorted((x["effect_id"], x["from"], x["to"]) for x in e["effects"]),
        [("ef-done-1", "intended", "done"), ("ef-notdone-1", "intended", "not_done")])
asked = {x["effect_id"]: x for x in vd.asked}
C.check("the verifier is given the effect: ids, kind, parsed intent and verification",
        (asked["ef-done-1"]["task_id"], asked["ef-done-1"]["attempt_id"], asked["ef-done-1"]["kind"],
         asked["ef-done-1"]["intent"], asked["ef-done-1"]["verification"]),
        (k["task_id"], k["attempt_id"], "commit", {"message": "m-ef-done-1"},
         {"git": "log", "id": "ef-done-1"}))
C.check("the journal records each effect's resolution",
        sorted((x["data"]["effect_id"], x["data"]["to"]) for x in
               events(k["task_id"], "recovery.effect_resolved")),
        [("ef-done-1", "done"), ("ef-notdone-1", "not_done")])

# verifier cannot tell -> effect unknown, needs_human(effect_outcome_unknown), never ready
for label, verifier_ in (("says unknown", lambda ef: ("unknown", {"why": "cannot tell"})),
                         ("is absent", None),
                         ("raises", lambda ef: (_ for _ in ()).throw(KeyError("boom"))),
                         ("returns garbage", lambda ef: "done"),
                         ("returns an unknown outcome", lambda ef: ("maybe", {}))):
    k, pr = with_session("ended")
    intent(k, "ef-%s" % label.replace(" ", "-"))
    expire()
    rep = s.recover(request_id=rid(), session_probe=pr, verifier=verifier_)
    e = entry(rep, k["task_id"])
    C.check("verifier %s: effect unknown, task needs_human(effect_outcome_unknown)" % label,
            (list(effect_states(k).values()), state(k["task_id"])),
            (["unknown"], ("needs_human", "effect_outcome_unknown")))
    C.check("verifier %s: the attempt is still resolved by its own evidence" % label,
            attempts(k["task_id"])[0]["state"], "abandoned")

k, pr = with_session("ended")
intent(k, "ef-vtimeout")
gate2 = threading.Event()
timer_calls = []


def second_call_times_out(done, timeout_s):
    timer_calls.append(timeout_s)
    return done.wait(timeout_s) if len(timer_calls) == 1 else False  # the probe, then the verifier


expire()
rep = s.recover(request_id=rid(), session_probe=pr,
                verifier=lambda ef: (gate2.wait(30), ("done", {}))[1],
                timer=second_call_times_out, probe_timeout_s=5)
gate2.set()
join_workers()
C.check("a verifier that times out is unknown", (list(effect_states(k).values()), state(k["task_id"])),
        (["unknown"], ("needs_human", "effect_outcome_unknown")))

# one done, one unknown -> the done is recorded, the task waits for a human
k, pr = with_session("ended")
intent(k, "ef-mix-a")
intent(k, "ef-mix-b")
expire()
rep = s.recover(request_id=rid(), session_probe=pr,
                verifier=Verdicts({"ef-mix-a": ("done", {}), "ef-mix-b": ("unknown", {})}))
C.check("a mix: done is kept, unknown is recorded, no ready",
        (effect_states(k), state(k["task_id"])),
        ({"ef-mix-a": "done", "ef-mix-b": "unknown"}, ("needs_human", "effect_outcome_unknown")))

# an already confirmed effect is not asked again
k, pr = with_session("ended")
intent(k, "ef-conf")
s.confirm_effect(request_id=rid(), effect_id="ef-conf", outcome="done", evidence={"by": "holder"},
                 **lease(k))
vd = Verdicts({})
expire()
rep = s.recover(request_id=rid(), session_probe=pr, verifier=vd)
C.check("a confirmed effect is not verified again; the task is ready",
        (vd.asked, state(k["task_id"])), ([], ("ready", None)))

# not_found: the attempt is lost, the intents are resolved on their own - never "no effect"
k, pr = with_session("not_found", execution_id="exec-nf-effects")
intent(k, "ef-nf-done")
expire()
rep = s.recover(request_id=rid(), session_probe=pr, verifier=Verdicts({"ef-nf-done": ("done", {})}))
C.check("not_found + verifier done: attempt lost, effect done, ready",
        (attempts(k["task_id"])[0]["state"], effect_states(k), state(k["task_id"])),
        ("lost", {"ef-nf-done": "done"}, ("ready", None)))
k, pr = with_session("not_found", execution_id="exec-nf-effects-2")
intent(k, "ef-nf-none")
expire()
rep = s.recover(request_id=rid(), session_probe=pr, verifier=None)
C.check("not_found + no verifier: lost, but the intent is NOT assumed not done",
        (attempts(k["task_id"])[0]["state"], effect_states(k), state(k["task_id"])),
        ("lost", {"ef-nf-none": "unknown"}, ("needs_human", "effect_outcome_unknown")))
k, pr = with_session("not_found", execution_id="exec-nf-effects-3")
intent(k, "ef-nf-notdone")
expire()
rep = s.recover(request_id=rid(), session_probe=pr,
                verifier=Verdicts({"ef-nf-notdone": ("not_done", {"checked": "remote"})}))
C.check("not_found + verifier not_done: recorded on the verifier's evidence alone",
        (effect_states(k), state(k["task_id"])), ({"ef-nf-notdone": "not_done"}, ("ready", None)))

# active: a done is a fact worth keeping; a not_done is not (the session may still do it)
k, pr = with_session("active", execution_id="exec-act-effects")
intent(k, "ef-act-done")
intent(k, "ef-act-notdone")
expire()
rep = s.recover(request_id=rid(), session_probe=pr,
                verifier=Verdicts({"ef-act-done": ("done", {}), "ef-act-notdone": ("not_done", {})}))
e = entry(rep, k["task_id"])
C.check("active session: done recorded, not_done deferred (still intended)",
        effect_states(k), {"ef-act-done": "done", "ef-act-notdone": "intended"})
C.check("active session: the task waits in recovery_required(execution_unresolved)",
        state(k["task_id"]), ("recovery_required", "execution_unresolved"))
C.check("...and the deferral is reported",
        sorted((x["effect_id"], x["to"], x.get("deferred", False)) for x in e["effects"]),
        [("ef-act-done", "done", False), ("ef-act-notdone", "intended", True)])

# unknown session + effects: the execution is the first thing a human must settle
k, pr = with_session("unknown", execution_id="exec-unk-effects")
intent(k, "ef-unk-done")
intent(k, "ef-unk-unknown")
intent(k, "ef-unk-notdone")
expire()
rep = s.recover(request_id=rid(), session_probe=pr,
                verifier=Verdicts({"ef-unk-done": ("done", {}), "ef-unk-unknown": ("unknown", {}),
                                   "ef-unk-notdone": ("not_done", {})}))
C.check("unknown session: reason is execution_status_unknown even with unknown effects",
        state(k["task_id"]), ("needs_human", "execution_status_unknown"))
C.check("...the effects are recorded as far as the evidence goes (not_done is deferred)",
        effect_states(k),
        {"ef-unk-done": "done", "ef-unk-unknown": "unknown", "ef-unk-notdone": "intended"})

# an effect left `unknown` is verified again on a later pass
k, pr = with_session("active", execution_id="exec-reverify")
intent(k, "ef-reverify")
expire()
s.recover(request_id=rid(), session_probe=pr, verifier=Verdicts({"ef-reverify": ("unknown", {})}))
C.check("active + unknown verifier: effect unknown, task waiting",
        (effect_states(k), state(k["task_id"])),
        ({"ef-reverify": "unknown"}, ("recovery_required", "execution_unresolved")))
vd = Verdicts({"ef-reverify": ("done", {"now": "visible"})})
rep = s.recover(request_id=rid(), session_probe=Answers({"exec-reverify": ("ended", {})}), verifier=vd)
C.check("a later pass re-verifies the unknown effect and makes the task ready",
        (effect_states(k), state(k["task_id"]), [x["effect_id"] for x in vd.asked]),
        ({"ef-reverify": "done"}, ("ready", None), ["ef-reverify"]))

# a task whose effect is intended but whose lease is live is not recovery's business
k = make_task(duration_s=80000)
intent(k, "ef-live")
vd = Verdicts({})
rep = s.recover(request_id=rid(), session_probe=never_probe, verifier=vd)
C.check("a live lease's intended effect is reported and not verified",
        (vd.asked, effect_states(k), "ef-live" in [x["effect_id"] for x in rep["scanned"]["intended_effects"]]),
        ([], {"ef-live": "intended"}, True))


# ══ record: compare-and-set; a change between the probe and the record is `raced` (AC-6.2, 10.13) ══
RECOVERY_EVENTS = ("recovery.task_state", "recovery.attempt_resolved", "recovery.effect_resolved")


def staged(action, answer="ended"):
    """A probe that, the first time it is asked, lets `action(other_store, execution)` happen
    through a second connection (another process) - then answers. The change lands BETWEEN the
    scan and the record."""
    fired = []

    def probe(execution):
        if not fired:
            fired.append(1)
            other = Store.open(repo, clock=clock)
            try:
                action(other, execution)
            finally:
                other.close()
        return answer, {"staged": True}
    return probe


def raw(sql, *args):
    def action(other, execution):
        other._conn.execute(sql, args)
    return action


def lapsed(**kw):
    """A running task whose lease lapsed; returns it with the time it was claimed at."""
    k = make_task(**kw)
    k["claimed_at"] = clock.now()
    expire()
    return k


def nothing_recorded(tid):
    return events(tid, *RECOVERY_EVENTS) == []


def assert_raced(label, k, rep, changed, exact=True):
    e = entry(rep, k["task_id"])
    C.check("%s: reported raced" % label, e["outcome"], "raced")
    C.check("%s: the fields that changed are named" % label,
            e["changed"] if exact else [f for f in changed if f in e["changed"]], changed)
    C.check("%s: it is in the report's raced list" % label, k["task_id"] in rep["raced"], True)
    C.check("%s: nothing stale was recorded" % label, nothing_recorded(k["task_id"]), True)


# the holder renews between probe and record (clock rewound for that call: a holder whose clock
# says the lease is still live) -> the lease moved on
k = lapsed()


def renew_in_time(other, execution):
    now = clock.now()
    clock.set(plus(k["claimed_at"], 10))
    try:
        other.renew(request_id="race-renew-%d" % n[0], **lease(k))
    finally:
        clock.set(now)


rep = s.recover(request_id=rid(), session_probe=staged(renew_in_time))
assert_raced("renew between probe and record", k, rep, ["task.lease_expires_at"])
C.check("renew: the task and attempt are exactly as the renewing holder left them",
        (state(k["task_id"]), attempts(k["task_id"])[0]["state"]), (("running", None), "running"))
rep = s.recover(request_id=rid(), session_probe=Answers({k["execution_id"]: ("ended", {})}))
C.check("...and the next pass, finding the renewed lease expired too, resolves it once",
        (state(k["task_id"]), len(events(k["task_id"], "recovery.attempt_resolved"))),
        (("ready", None), 1))

# the holder completes between probe and record
k = lapsed()


def complete_in_time(other, execution):
    now = clock.now()
    clock.set(plus(k["claimed_at"], 10))
    try:
        other.complete(request_id="race-complete-%d" % n[0], outcome="succeeded", **lease(k))
    finally:
        clock.set(now)


rep = s.recover(request_id=rid(), session_probe=staged(complete_in_time))
e = entry(rep, k["task_id"])
C.check("complete between probe and record: raced", e["outcome"], "raced")
C.check("...the task state is among what changed", "task.state" in e["changed"], True)
C.check("...the caller's outcome stands: task and attempt succeeded, nothing abandoned",
        (state(k["task_id"]), attempts(k["task_id"])[0]["state"], nothing_recorded(k["task_id"])),
        (("succeeded", None), "succeeded", True))

# a recovery pass elsewhere makes it ready and a new claim lands first
k = lapsed()


def recover_then_claim(other, execution):
    other.recover(request_id="race-other-pass-%d" % n[0],
                  session_probe=Answers({k["execution_id"]: ("ended", {})}))
    other.claim(request_id="race-claim-%d" % n[0], task_id=k["task_id"], holder="w2")


rep = s.recover(request_id=rid(), session_probe=staged(recover_then_claim))
e = entry(rep, k["task_id"])
C.check("a new claim between probe and record: raced", e["outcome"], "raced")
C.check("...the token generation is among what changed",
        ("task.fence_counter" in e["changed"], "attempt.attempt_id" in e["changed"]), (True, True))
C.check("...the new claim stands: claimed by w2 with token 2, two attempts",
        (state(k["task_id"]), task(k["task_id"])["lease_holder"], task(k["task_id"])["lease_token"],
         len(attempts(k["task_id"]))), (("claimed", None), "w2", 2, 2))
C.check("...the other pass reached the same decision from the same state, so under the same "
        "deterministic request id: its events are there once, this pass added none",
        [(x["type"], x["data"].get("to")) for x in events(k["task_id"], *RECOVERY_EVENTS)
         if x["request_id"] == e["request_id"]],
        [("recovery.attempt_resolved", "abandoned"), ("recovery.task_state", "recovery_required"),
         ("recovery.task_state", "ready")])

# the execution moves: a terminal arrives, another event arrives, the binding is replaced
SESSION_ENDED = {"seq": 0, "type": "session_ended", "session_id": None, "at": "2026-12-06T10:00:00Z",
                 "source": "adapter", "data": {"state": "failed"}}
k = lapsed()
rep = s.recover(request_id=rid(), session_probe=staged(
    lambda other, ex: other.ingest_event(event=dict(SESSION_ENDED, execution_id=k["execution_id"]))))
assert_raced("a terminal ingested between probe and record", k, rep,
             ["execution.harness_state", "execution.last_seq"])
rep = s.recover(request_id=rid(), session_probe=never_probe)
C.check("...the next pass uses the ingested terminal",
        (state(k["task_id"]), attempts(k["task_id"])[0]["state_reason"]),
        (("ready", None), "session_ended_without_outcome"))

k = lapsed()
rep = s.recover(request_id=rid(), session_probe=staged(
    lambda other, ex: other.ingest_event(event=dict(SESSION_ENDED, type="message", source="harness",
                                                    execution_id=k["execution_id"], data={}))))
assert_raced("an event ingested between probe and record", k, rep, ["execution.last_seq"])

k = lapsed()
rep = s.recover(request_id=rid(), session_probe=staged(
    raw("UPDATE executions SET execution_id = ? WHERE attempt_id = ?", "exec-rebound", k["attempt_id"])))
assert_raced("a rebound execution", k, rep, ["execution.execution_id"])

# one test per compared field, so none can be dropped from the comparison unnoticed
single = [
    ("fence_counter", "task.fence_counter",
     lambda k: raw("UPDATE tasks SET fence_counter = fence_counter + 1 WHERE task_id = ?", k["task_id"])),
    ("lease_holder", "task.lease_holder",
     lambda k: raw("UPDATE tasks SET lease_holder = 'intruder' WHERE task_id = ?", k["task_id"])),
    ("lease_token", "task.lease_token",
     lambda k: raw("UPDATE tasks SET lease_token = 99 WHERE task_id = ?", k["task_id"])),
    ("lease_expires_at", "task.lease_expires_at",
     lambda k: raw("UPDATE tasks SET lease_expires_at = ? WHERE task_id = ?",
                   plus(k["claimed_at"], 70), k["task_id"])),
    ("task state_reason", "task.state_reason",
     lambda k: raw("UPDATE tasks SET state_reason = 'crash_detected' WHERE task_id = ?", k["task_id"])),
    ("attempt state", "attempt.state",
     lambda k: raw("UPDATE attempts SET state = 'claimed' WHERE attempt_id = ?", k["attempt_id"])),
    ("a newer attempt", "attempt.attempt_id",
     lambda k: raw("INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, created_at) "
                   "VALUES ('attempt-sneak-%s', ?, 2, 2, 'claimed', ?)" % k["task_id"][-6:],
                   k["task_id"], T0)),
    ("run state", "run.state",
     lambda k: raw("UPDATE runs SET state = 'recovery_required', state_reason = 'plan_mismatch' "
                   "WHERE run_id = ?", RUN)),
    ("a new intent", "effects",
     lambda k: raw("INSERT INTO effects (effect_id, attempt_id, kind, intent, verification, fingerprint, "
                   "state, intended_at) VALUES ('ef-late-%s', ?, 'commit', '{}', '{}', 'f', 'intended', ?)"
                   % k["task_id"][-6:], k["attempt_id"], T0)),
]
for label, field, make_action in single:
    k = lapsed()
    rep = s.recover(request_id=rid(), session_probe=staged(make_action(k)))
    assert_raced("only %s changed" % label, k, rep, [field], exact=label != "a newer attempt")
    if label == "run state":
        conn.execute("UPDATE runs SET state = 'open', state_reason = NULL WHERE run_id = ?", (RUN,))
    conn.execute("UPDATE attempts SET state = 'running' WHERE attempt_id = ?", (k["attempt_id"],)) \
        if label == "attempt state" else None

# an effect resolved elsewhere between probe and record
k = make_task()
intent(k, "ef-race")
expire()
rep = s.recover(request_id=rid(), session_probe=staged(raw(
    "UPDATE effects SET state = 'not_done', evidence = '{}' WHERE effect_id = 'ef-race'")),
    verifier=Verdicts({"ef-race": ("done", {"sha": "x"})}))
e = entry(rep, k["task_id"])
C.check("an effect resolved between probe and record: raced", (e["outcome"], e["changed"]),
        ("raced", ["effects"]))
C.check("...the verifier's stale `done` was not written over it",
        (effect("ef-race")["state"], nothing_recorded(k["task_id"])), ("not_done", True))

# a race on one task does not stop the others in the same pass
k1, k2 = lapsed(), lapsed()
rep = s.recover(request_id=rid(), session_probe=staged(
    raw("UPDATE tasks SET fence_counter = fence_counter + 1 WHERE task_id = ?", k1["task_id"])))
C.check("the raced task is skipped, the other is applied",
        (entry(rep, k1["task_id"])["outcome"], entry(rep, k2["task_id"])["outcome"]),
        ("raced", "applied"))

# the hook for crash tests sits between the ask and the record
seen_hook = []
from forgerun import hooks  # noqa: E402
hooks.install("recovery_before_record", lambda: seen_hook.append(1))
k = lapsed()
rep = s.recover(request_id=rid(), session_probe=Answers({k["execution_id"]: ("ended", {})}))
hooks.clear()
C.check("a named crash point fires before each task's record transaction",
        len(seen_hook), len([x for x in rep["tasks"] if x["outcome"] in ("applied", "raced")]))
C.check("...at least for this task", (len(seen_hook) >= 1, entry(rep, k["task_id"])["outcome"]),
        (True, "applied"))


# ══ plan identity: recovery uses the run's STORED plan, re-verified (AC-1.2, AC-10.7) ═════════
PLANS_DIR = os.path.join(os.path.dirname(T.SCRIPTS), "config", "workflows", "compiled")
OTHER_PLAN = open(os.path.join(PLANS_DIR, "production.plan.json"), "rb").read()

# the compiled plan on disk changes, even vanishes: recovery still uses the stored original
run_a, path_a = new_run()
sha_a = row("SELECT plan_sha256 FROM runs WHERE run_id = ?", run_a)["plan_sha256"]
original = s.get_plan(sha_a)
k = make_task(run=run_a, execution_id="exec-plan-ok")
expire()
with open(path_a, "w") as f:
    f.write('{"plan": "workflow-plan/0.1", "steps": "rewritten on disk"}')
rep = s.recover(request_id=rid(), session_probe=Answers({"exec-plan-ok": ("ended", {})}))
C.check("definitions changed on disk: the run still recovers from its stored plan",
        (state(k["task_id"]), rep["plans"][run_a]), (("ready", None),
                                                      {"plan_sha256": sha_a, "status": "ok",
                                                       "source": "stored"}))
os.remove(path_a)
k = make_task(run=run_a, execution_id="exec-plan-ok-2")
expire()
rep = s.recover(request_id=rid(), session_probe=Answers({"exec-plan-ok-2": ("ended", {})}))
C.check("...and with the file gone altogether", (state(k["task_id"]), rep["plans"][run_a]["status"]),
        (("ready", None), "ok"))
C.check("the stored plan and the run's binding are untouched (AC-1.2)",
        (s.get_plan(sha_a) == original, row("SELECT plan_sha256 FROM runs WHERE run_id = ?", run_a)["plan_sha256"]),
        (True, sha_a))


def fresh():
    """A throwaway store and run for destructive plan tests."""
    root = T.make_tmp()
    r = T.make_repo(root, "p")
    ck = FakeClock(T0)
    st = Store.open(r, clock=ck)
    run_, _ = new_run(st)
    return st, ck, run_


def drop_plan_guards(st):
    for (name,) in st._conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' "
                                    "AND tbl_name = 'plans'").fetchall():
        st._conn.execute("DROP TRIGGER %s" % name)


def plan_sha(st, run_):
    return st._conn.execute("SELECT plan_sha256 FROM runs WHERE run_id = ?", (run_,)).fetchone()[0]


def damage(how, st, run_):
    sha = plan_sha(st, run_)
    good = bytes(st._conn.execute("SELECT content FROM plans WHERE plan_sha256 = ?", (sha,)).fetchone()[0])
    drop_plan_guards(st)
    if how == "missing":
        st._conn.execute("PRAGMA foreign_keys = OFF")
        st._conn.execute("DELETE FROM plans WHERE plan_sha256 = ?", (sha,))
        st._conn.execute("PRAGMA foreign_keys = ON")
        return
    if how == "garbage":
        new = b"\x00 this is not json"
    elif how == "not an object":
        new = b"[1, 2, 3]"
    elif how == "hash mismatch":
        doc = json.loads(good.decode())
        doc["tier"] = "tampered"
        new = json.dumps(doc).encode()
    elif how == "another plan under this key":
        new = OTHER_PLAN
    elif how == "unsupported schema":
        doc = json.loads(good.decode())
        doc["plan"] = "workflow-plan/9.9"
        new = json.dumps(doc).encode()
    st._conn.execute("UPDATE plans SET content = ? WHERE plan_sha256 = ?", (new, sha))


def plan_world(st, ck, run_):
    """An expired running task, a pending one, a live one - and the full table snapshot."""
    def mk(duration):
        st_n = st.add_task(request_id="pw-%d" % n[0], run_id=run_, ref="pw%d" % n[0], ref_kind="task")
        n[0] += 1
        return st_n["task_id"]
    exp = mk(0)
    c = st.claim(request_id="pw-c-%d" % n[0], task_id=exp, holder="w", duration_s=60)
    st.bind_execution(request_id="pw-b-%d" % n[0], task_id=exp, holder="w", token=c["token"],
                      execution_id="exec-pw-%d" % n[0], session_id="s")
    pending = mk(0)
    live = mk(0)
    n[0] += 1
    cl = st.claim(request_id="pw-lc-%d" % n[0], task_id=live, holder="w2", duration_s=80000)
    st.bind_execution(request_id="pw-lb-%d" % n[0], task_id=live, holder="w2", token=cl["token"],
                      execution_id="exec-pw-live-%d" % n[0], session_id="s2")
    ck.advance(1000)
    return {"expired": exp, "pending": pending, "live": live, "attempt": c["attempt_id"]}


def snap_of(st):
    out = {}
    for t in TABLES:
        cur = st._conn.execute("SELECT * FROM %s ORDER BY rowid" % t)
        body = cur.fetchall()
        out[t] = (len(body), hashlib.sha256(repr(body).encode()).hexdigest()[:12])
    return out


def st_row(st, sql, *args):
    cur = st._conn.execute(sql, args)
    r = cur.fetchone()
    return None if r is None else {d[0]: v for d, v in zip(cur.description, r)}


for how, reason in (("missing", "plan_missing"), ("garbage", "plan_corrupted"),
                    ("not an object", "plan_corrupted"), ("hash mismatch", "plan_corrupted"),
                    ("another plan under this key", "plan_corrupted"),
                    ("unsupported schema", "plan_unsupported")):
    st, ck, run_ = fresh()
    w = plan_world(st, ck, run_)
    sha = plan_sha(st, run_)
    damage(how, st, run_)
    before = snap_of(st)
    dry = st.recover(request_id="d-1", session_probe=never_probe, apply=False)
    C.check("stored plan %s (dry run): nothing written" % how, snap_of(st), before)
    C.check("stored plan %s (dry run): planned run move" % how,
            [(x["run_id"], x["from"], x["to"], x["reason"], x["outcome"]) for x in dry["runs"]],
            [(run_, "open", "recovery_required", reason, "planned")])
    rep = st.recover(request_id="d-2", session_probe=never_probe)
    C.check("stored plan %s: reported as %s" % (how, reason),
            (rep["plans"][run_]["status"], rep["plans"][run_]["source"]), (reason, "stored"))
    C.check("stored plan %s: the run is recovery_required(%s)" % (how, reason),
            st_row(st, "SELECT state, state_reason FROM runs WHERE run_id = ?", run_),
            {"state": "recovery_required", "state_reason": reason})
    C.check("stored plan %s: the run's plan binding is unchanged (AC-1.2)" % how,
            plan_sha(st, run_), sha)
    e = [x for x in rep["tasks"] if x["task_id"] == w["expired"]][0]
    C.check("stored plan %s: the expired task is recovery_required(%s), not asked, not ready" % (how, reason),
            (e["to"], e["reason"], e["outcome"],
             st_row(st, "SELECT state, state_reason FROM tasks WHERE task_id = ?", w["expired"])),
            ("recovery_required", reason, "applied",
             {"state": "recovery_required", "state_reason": reason}))
    C.check("stored plan %s: its attempt is untouched" % how,
            st_row(st, "SELECT state FROM attempts WHERE attempt_id = ?", w["attempt"])["state"], "running")
    C.check("stored plan %s: pending and live tasks are left alone" % how,
            (st_row(st, "SELECT state FROM tasks WHERE task_id = ?", w["pending"])["state"],
             st_row(st, "SELECT state FROM tasks WHERE task_id = ?", w["live"])["state"]),
            ("pending", "running"))
    C.check("stored plan %s: nothing in the store is ready" % how,
            st._conn.execute("SELECT COUNT(*) FROM tasks WHERE state = 'ready'").fetchone()[0], 0)
    try:
        st.claim(request_id="d-claim", task_id=w["pending"], holder="x")
        got = "no error"
    except Exception as exc:  # noqa: BLE001
        got = exc.code
    C.check("stored plan %s: no new work is handed out (run not open)" % how, got, "invalid_transition")
    jr = [json.loads(r[0]) for r in st._conn.execute(
        "SELECT data FROM journal WHERE type = 'recovery.run_state'")]
    C.check("stored plan %s: the run's move is journalled" % how,
            [(x["run_id"], x["from"], x["to"], x["reason"]) for x in jr],
            [(run_, "open", "recovery_required", reason)])
    after = snap_of(st)
    again = st.recover(request_id="d-3", session_probe=never_probe)
    C.check("stored plan %s: a second pass changes nothing" % how, (snap_of(st), again["changed"]),
            (after, False))
    st.close()

# a request to switch plans
st, ck, run_ = fresh()
w = plan_world(st, ck, run_)
sha = plan_sha(st, run_)
rep = st.recover(request_id="m-0", session_probe=Answers({}), apply=False,
                 requested_plans={run_: sha})
C.check("a request for the run's own plan is no switch",
        (rep["runs"], rep["plans"][run_]["status"]), ([], "ok"))
before = snap_of(st)
other_sha = json.loads(OTHER_PLAN.decode())["plan_sha256"]
dry = st.recover(request_id="m-1", session_probe=never_probe, apply=False, requested_plans={run_: other_sha})
C.check("a switch request (dry run): planned plan_mismatch, nothing written",
        ([x["reason"] for x in dry["runs"]], snap_of(st)), (["plan_mismatch"], before))
rep = st.recover(request_id="m-2", session_probe=never_probe, requested_plans={run_: other_sha})
C.check("a switch request: the run is recovery_required(plan_mismatch)",
        st_row(st, "SELECT state, state_reason, plan_sha256 FROM runs WHERE run_id = ?", run_),
        {"state": "recovery_required", "state_reason": "plan_mismatch", "plan_sha256": sha})
C.check("...reported with both hashes",
        (rep["plans"][run_]["status"], rep["plans"][run_]["requested"], rep["plans"][run_]["plan_sha256"]),
        ("plan_mismatch", other_sha, sha))
C.check("...the expired task waits in recovery_required(plan_mismatch)",
        st_row(st, "SELECT state, state_reason FROM tasks WHERE task_id = ?", w["expired"]),
        {"state": "recovery_required", "state_reason": "plan_mismatch"})
after = snap_of(st)
st.recover(request_id="m-3", session_probe=never_probe, requested_plans={run_: other_sha})
C.check("the same request again changes nothing", snap_of(st), after)
C.raises("a switch request for an unknown run", "not_found",
         lambda: st.recover(request_id="m-4", requested_plans={"no-such-run": "a" * 64}))
for bad in ("not-a-dict", {run_: 7}, {run_: ""}, {7: "a" * 64}):
    try:
        st.recover(request_id="m-5", requested_plans=bad)
        got = "no error"
    except ValueError:
        got = "ValueError"
    C.check("requested_plans=%r is a usage error" % (bad,), got, "ValueError")
st.close()

# an unusable stored plan wins over a switch request
st, ck, run_ = fresh()
plan_world(st, ck, run_)
damage("garbage", st, run_)
rep = st.recover(request_id="x-1", session_probe=never_probe, requested_plans={run_: other_sha})
C.check("a corrupted stored plan is reported as such even when a switch is requested",
        st_row(st, "SELECT state_reason FROM runs WHERE run_id = ?", run_)["state_reason"], "plan_corrupted")
st.close()

# runs that are not open are not re-judged; a closed run is not scanned at all
st, ck, run_ = fresh()
st.close_run(request_id="c-1", run_id=run_, result="completed")
damage("garbage", st, run_)
rep = st.recover(request_id="c-2", session_probe=never_probe)
C.check("a closed run is not part of the plan scan", (run_ in rep["plans"], rep["runs"]), (False, []))
st.close()


# ══ idempotency, dry run, and what recovery never does (AC-6.2, AC-6.4, AC-6.5) ═══════════════
# a world with every outcome: ended, lost, still active, unknown, ended + effects both ways,
# an unverifiable effect, a corrupt-free plain one
ADAPTER_CALLS_FROM = len(SPY.calls)
LAUNCHES_FROM = len(ADAPTER.launch_log)
eid_e, _ = start_session()
ADAPTER.settle(eid_e)
eid_a, _ = start_session("long_running")
w_end = make_task(execution_id=eid_e)
w_lost = make_task(execution_id="exec-idem-lost")
w_act = make_task(execution_id=eid_a)
w_unk = make_task(execution_id="exec-idem-unk")
eid_e2, _ = start_session()
ADAPTER.settle(eid_e2)
w_fx = make_task(execution_id=eid_e2)
intent(w_fx, "ef-idem-done")
intent(w_fx, "ef-idem-unknown")
w_fx2 = make_task(execution_id="exec-idem-fx2")
intent(w_fx2, "ef-idem-fx2")
expire()
def idem_probe(execution):
    if execution["execution_id"] == "exec-idem-unk":
        return "unknown", {"why": "scripted"}
    return PROBE(execution)


IDEM_VERDICTS = Verdicts({"ef-idem-done": ("done", {"a": 1}), "ef-idem-unknown": ("unknown", {}),
                          "ef-idem-fx2": ("not_done", {"b": 2})})
ASKED_IDS = [w["task_id"] for w in (w_end, w_lost, w_act, w_unk, w_fx, w_fx2)]

before = snap()
dry1 = s.recover(request_id=rid(), session_probe=idem_probe, verifier=IDEM_VERDICTS, apply=False)
dry2 = s.recover(request_id=rid(), session_probe=idem_probe, verifier=IDEM_VERDICTS, apply=False)
C.check("dry run writes nothing at all (every table, whole)", snap(), before)
C.check("dry run: applied is False, nothing changed", (dry1["applied"], dry1["changed"]), (False, False))
C.check("dry run: every non-trivial entry is `planned`, none applied",
        sorted({e["outcome"] for e in dry1["tasks"]}), ["planned"])
ids1 = {e["task_id"]: e["request_id"] for e in dry1["tasks"]}
ids2 = {e["task_id"]: e["request_id"] for e in dry2["tasks"]}
C.check("deterministic request ids: two dry runs over one state agree", ids1, ids2)
C.check("...one per task, all different", len(set(ids1.values())), len(ids1))
plan_view = {e["task_id"]: (e["to"], e["reason"]) for e in dry1["tasks"]}
C.check("dry run plans the right outcomes",
        [plan_view[w["task_id"]] for w in (w_end, w_lost, w_act, w_unk, w_fx, w_fx2)],
        [("ready", None), ("ready", None), ("recovery_required", "execution_unresolved"),
         ("needs_human", "execution_status_unknown"), ("needs_human", "effect_outcome_unknown"),
         ("ready", None)])

rep = s.recover(request_id=rid(), session_probe=idem_probe, verifier=IDEM_VERDICTS)
C.check("apply decides what the dry run planned",
        {e["task_id"]: (e["to"], e["reason"]) for e in rep["tasks"] if e["task_id"] in ASKED_IDS},
        {k_: v for k_, v in plan_view.items() if k_ in ASKED_IDS})
C.check("...under the very request ids the dry run reported",
        {e["task_id"]: e["request_id"] for e in rep["tasks"] if e["task_id"] in ids1},
        {k_: v for k_, v in ids1.items() if k_ in {e["task_id"] for e in rep["tasks"]}})
C.check("each applied entry's events are all under its own request id",
        all({x["request_id"] for x in events(e["task_id"], *RECOVERY_EVENTS)} == {e["request_id"]}
            for e in rep["tasks"] if e["task_id"] in ASKED_IDS and e["outcome"] == "applied"), True)
C.check("final states",
        [state(w["task_id"]) for w in (w_end, w_lost, w_act, w_unk, w_fx, w_fx2)],
        [("ready", None), ("ready", None), ("recovery_required", "execution_unresolved"),
         ("needs_human", "execution_status_unknown"), ("needs_human", "effect_outcome_unknown"),
         ("ready", None)])

settled = snap()
for i_, kw in enumerate(({}, {"request_id": "same-id"}, {"request_id": "same-id"})):
    again = s.recover(**dict({"request_id": rid(), "session_probe": PROBE, "verifier": IDEM_VERDICTS}, **kw))
    C.check("pass %d over the same state changes nothing (every table, whole)" % (i_ + 2),
            (snap(), again["changed"], again["raced"]), (settled, False, []))
    C.check("...it reports at most `unchanged` entries",
            {e["outcome"] for e in again["tasks"]} <= {"unchanged"}, True)
dry3 = s.recover(request_id=rid(), session_probe=idem_probe, verifier=IDEM_VERDICTS, apply=False)
C.check("a dry run after the pass plans nothing", {e["outcome"] for e in dry3["tasks"]} <= {"unchanged"}, True)

# the still-active session finishes: the next pass moves it on, once
ADAPTER.settle(eid_a)
rep = s.recover(request_id=rid(), session_probe=idem_probe, verifier=IDEM_VERDICTS)
C.check("the active session ended: task ready now", state(w_act["task_id"]), ("ready", None))
settled = snap()
s.recover(request_id=rid(), session_probe=idem_probe, verifier=IDEM_VERDICTS)
C.check("...and again nothing", snap(), settled)

# recovery never claims, resumes, cancels, launches or creates an attempt
C.check("the adapter was only ever asked `result` (read-only)", set(SPY.calls[ADAPTER_CALLS_FROM:]),
        {"result"})
C.check("...nothing was launched or relaunched (only the three sessions this section started)",
        len(ADAPTER.launch_log) - LAUNCHES_FROM, 3)
C.check("no harness operation among the calls",
        [c_ for c_ in SPY.calls if c_ in ("start", "resume", "cancel", "events")], [])

acting = ("claim", "renew", "bind_execution", "complete", "record_effect_intent", "confirm_effect",
          "ingest_event", "create_run", "add_task", "close_run", "record_fact")
originals = {name: getattr(Store, name) for name in acting}


def forbidden(name):
    def boom_(self, *a, **kw):
        raise AssertionError("recovery called Store.%s" % name)
    return boom_


k_a = lapsed()  # setup needs claim and bind: forbid the acting calls only for the passes below
attempts_before = count("attempts")
claims_before = len(rows("SELECT 1 FROM journal WHERE type = 'task.claimed'"))
for name in acting:
    setattr(Store, name, forbidden(name))
try:
    s.recover(request_id=rid(), session_probe=idem_probe, verifier=IDEM_VERDICTS)
    s.recover(request_id=rid(), session_probe=idem_probe, verifier=IDEM_VERDICTS, apply=False)
    survived = True
except AssertionError as exc:
    survived = str(exc)
finally:
    for name in acting:
        setattr(Store, name, originals[name])
C.check("recovery calls none of claim/renew/bind/complete/intent/confirm/ingest/create/add/close/fact",
        survived, True)
C.check("recovery created no attempt", count("attempts"), attempts_before)
C.check("the only journal types it wrote are recovery ones",
        {r["type"] for r in rows("SELECT DISTINCT type FROM journal WHERE type LIKE 'recovery.%'")}
        <= {"recovery.task_state", "recovery.attempt_resolved", "recovery.effect_resolved",
            "recovery.run_state"}, True)
C.check("no ready task was claimed by recovery",
        len(rows("SELECT 1 FROM journal WHERE type = 'task.claimed'")), claims_before)


# ══ resolve: the explicit human decision - no automatic exit (AC-6.6; fix round 2) ═════════════
# Reconciliation precedes execution: a person makes a task ready only from needs_human, having
# named the open attempt and decided every effect; from recovery_required a person can only END
# a task or run, administratively, leaving attempts and effects exactly as they were.
def waiting(reason="execution_status_unknown", effects=()):
    """A task recovery handed to a human: needs_human(reason)."""
    k = make_task()
    for ef in effects:
        intent(k, ef)
    expire()
    verdicts = Verdicts({ef: ("unknown", {}) for ef in effects})
    s.recover(request_id=rid(), session_probe=Answers({k["execution_id"]: (
        "ended" if reason == "effect_outcome_unknown" else "unknown", {})}), verifier=verdicts)
    assert state(k["task_id"]) == ("needs_human", reason), state(k["task_id"])
    return k


def in_recovery(effects=()):
    """A task whose session is still active: recovery_required(execution_unresolved)."""
    eid_, _ = start_session("long_running")
    k = make_task(execution_id=eid_)
    for ef in effects:
        intent(k, ef)
    expire()
    s.recover(request_id=rid(), session_probe=PROBE, verifier=Verdicts({ef: ("unknown", {}) for ef in effects}))
    assert state(k["task_id"]) == ("recovery_required", "execution_unresolved"), state(k["task_id"])
    return k


def resolve_(k, decision, **kw):
    return s.resolve(request_id=kw.pop("request_id", None) or rid(), task_id=k["task_id"],
                     resolved_by=kw.pop("resolved_by", "alice"), decision=decision, **kw)


def refusal(fn):
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        return (getattr(exc, "code", type(exc).__name__), getattr(exc, "detail", {}).get("reason"))
    return None


# an unobservable execution: the human's decision is the evidence
k = waiting()
before = snap()
C.check("no automatic exit: more passes leave needs_human alone",
        [s.recover(request_id=rid(), session_probe=Answers({k["execution_id"]: ("ended", {})})) and
         state(k["task_id"]) for _ in range(2)],
        [("needs_human", "execution_status_unknown")] * 2)
before = snap()
C.check("needs_human -> ready without addressing the open attempt is refused, nothing written",
        (refusal(lambda: resolve_(k, "ready", note="trust me")), snap()),
        (("invalid_transition", "attempt_unresolved"), before))
C.check("...the attempt is still running and the task still waits",
        (attempts(k["task_id"])[0]["state"], state(k["task_id"])),
        ("running", ("needs_human", "execution_status_unknown")))
out = resolve_(k, "ready", note="session confirmed gone on the host", attempt="lost")
C.check("resolve: task ready", (out["task_id"], out["from"], out["to"], state(k["task_id"])),
        (k["task_id"], "needs_human", "ready", ("ready", None)))
a = attempts(k["task_id"])[0]
C.check("resolve: the attempt is lost because the person said so (execution_unobservable)",
        (a["state"], a["state_reason"], a["ended_at"] is not None, out["attempt"]),
        ("lost", "execution_unobservable", True,
         {"attempt_id": k["attempt_id"], "from": "running", "to": "lost"}))
ev = events(k["task_id"], "recovery.attempt_resolved")
C.check("resolve: the lost attempt is journalled as a human decision, never a probe finding",
        [(x["data"]["answer"], x["data"]["evidence"]["source"], x["data"]["evidence"]["resolved_by"])
         for x in ev][-1], ("human", "human", "alice"))
C.check("resolve: the lease is released, the token counter kept",
        (task(k["task_id"])["lease_holder"], task(k["task_id"])["fence_counter"]), (None, 1))
ev = events(k["task_id"], "task.resolved")
C.check("resolve: one journal event with who, what and why",
        [(x["data"]["resolved_by"], x["data"]["decision"], x["data"]["note"], x["data"]["from"],
          x["data"]["to"], x["data"]["attempt"]["to"], "administrative" in x["data"]) for x in ev],
        [("alice", "ready", "session confirmed gone on the host", "needs_human", "ready", "lost", False)])
C.raises("the old holder is fenced out after resolution", "stale_lease",
         lambda: s.complete(request_id=rid(), outcome="succeeded", **lease(k)))
c2 = s.claim(request_id=rid(), task_id=k["task_id"], holder="w2")
C.check("a ready task is claimed afresh by the caller (new attempt, next token)",
        (c2["seq"], c2["token"]), (2, 2))

# request idempotency; administrative end from needs_human
k = waiting()
rq = rid()
first = resolve_(k, "failed", request_id=rq, note="n")
after = snap()
C.check("a repeat of the same resolve returns the recorded result, writes nothing",
        (resolve_(k, "failed", request_id=rq, note="n"), snap()), (first, after))
C.raises("the same request id with another decision", "conflict",
         lambda: resolve_(k, "cancelled", request_id=rq, note="n"))
C.check("failed is administrative: the attempt is NOT marked lost (nobody saw the worker stop)",
        (state(k["task_id"]), attempts(k["task_id"])[0]["state"],
         attempts(k["task_id"])[0]["state_reason"], attempts(k["task_id"])[0]["ended_at"]),
        (("failed", None), "running", None, None))
ev = events(k["task_id"], "task.resolved")
C.check("...the journal says administrative and lists what stays unreconciled",
        [(x["data"]["administrative"], x["data"]["attempt"],
          [(a_["attempt_id"], a_["state"]) for a_ in x["data"]["unreconciled"]["attempts"]]) for x in ev],
        [(True, None, [(k["attempt_id"], "running")])])
C.check("...and no attempt or effect was resolved by it",
        events(k["task_id"], "recovery.attempt_resolved", "recovery.effect_resolved"), [])
C.raises("a terminal task is not resolved again", "invalid_transition", lambda: resolve_(k, "ready"))
C.raises("a terminal task is not claimed again (terminate-then-reclaim)", "invalid_transition",
         lambda: s.claim(request_id=rid(), task_id=k["task_id"], holder="w9"))
C.raises("...nor completed by its old holder", "stale_lease",
         lambda: s.complete(request_id=rid(), outcome="succeeded", **lease(k)))
rep = s.recover(request_id=rid(), session_probe=never_probe)
C.check("recovery still shows the preserved unfinished execution (the evidence is not hidden)",
        k["attempt_id"] in {u["attempt_id"] for u in rep["scanned"]["unfinished_executions"]}, True)
k = waiting()
resolve_(k, "cancelled")
C.check("cancelled", state(k["task_id"]), ("cancelled", None))

# an unverifiable effect: the human decides each one, or the task cannot be made ready
k = waiting("effect_outcome_unknown", effects=("ef-h1", "ef-h2"))
before = snap()
e_ = C.raises("ready with unresolved effects", "invalid_transition", lambda: resolve_(k, "ready"))
C.check("...refused with the effects listed, and nothing written",
        (sorted(x["effect_id"] for x in e_.detail["effects"]), e_.detail["reason"], snap()),
        (["ef-h1", "ef-h2"], "effect_unresolved", before))
C.check("an attempt that is already resolved cannot be 'declared lost' (no open attempt)",
        (refusal(lambda: resolve_(k, "ready", attempt="lost", effects={"ef-h1": "done", "ef-h2": "done"})),
         snap()), (("invalid_transition", "attempt_not_open"), before))
C.raises("an effect that is not this task's", "not_found",
         lambda: resolve_(k, "ready", effects={"ef-nope": "done", "ef-h1": "done", "ef-h2": "done"}))
C.raises("only some of them", "invalid_transition",
         lambda: resolve_(k, "ready", effects={"ef-h1": "done"}))
C.check("...each refusal wrote nothing", snap(), before)
for bad in ({"ef-h1": "maybe"}, {"ef-h1": "unknown"}, ["ef-h1"], {"": "done"}):
    try:
        resolve_(k, "ready", effects=bad)
        got = "no error"
    except ValueError:
        got = "ValueError"
    C.check("effects=%r is a usage error" % (bad,), got, "ValueError")
out = resolve_(k, "ready", effects={"ef-h1": "done", "ef-h2": "not_done"}, note="checked git log")
C.check("with each effect decided the task is ready",
        (state(k["task_id"]), effect_states(k), sorted((x["effect_id"], x["to"]) for x in out["effects"])),
        (("ready", None), {"ef-h1": "done", "ef-h2": "not_done"},
         [("ef-h1", "done"), ("ef-h2", "not_done")]))
C.check("...the effect evidence names the human",
        json.loads(effect("ef-h1")["evidence"]),
        {"source": "human", "resolved_by": "alice", "note": "checked git log"})
k = waiting("effect_outcome_unknown", effects=("ef-h3",))
ev_before, at_before = effect("ef-h3")["evidence"], effect("ef-h3")["resolved_at"]
resolve_(k, "failed")
C.check("an administrative end decides no effect: it stays unresolved, evidence untouched, and is listed",
        (state(k["task_id"]), effect_states(k), effect("ef-h3")["evidence"] == ev_before,
         effect("ef-h3")["resolved_at"] == at_before,
         [(x["effect_id"], x["state"]) for x in
          events(k["task_id"], "task.resolved")[0]["data"]["unreconciled"]["effects"]]),
        (("failed", None), {"ef-h3": "unknown"}, True, True, [("ef-h3", "unknown")]))

# usage: what an administrative end does not take
k = waiting("effect_outcome_unknown", effects=("ef-h4",))
before = snap()
for label, kw in (("effects with failed", dict(decision="failed", effects={"ef-h4": "done"})),
                  ("effects with cancelled", dict(decision="cancelled", effects={"ef-h4": "not_done"})),
                  ("attempt with failed", dict(decision="failed", attempt="lost")),
                  ("attempt other than lost", dict(decision="ready", attempt="abandoned")),
                  ("attempt on a run", dict(run_id=RUN, task_id=None, decision="closed", result="partial",
                                            attempt="lost"))):
    args = dict(request_id=rid(), resolved_by="a", task_id=k["task_id"])
    args.update(kw)
    try:
        s.resolve(**args)
        got = "no error"
    except ValueError:
        got = "ValueError"
    C.check("resolve with %s is a usage error, nothing written" % label, (got, snap()), ("ValueError", before))

# the other exit: from recovery_required (a session that never ends) - a person can only END it
k = in_recovery(effects=("ef-r1",))
before = snap()
C.check("direct bypass: recovery_required -> ready by a person is refused, nothing written",
        (refusal(lambda: resolve_(k, "ready")), snap()), (("invalid_transition", "reconciliation_required"), before))
C.check("...even with the attempt named and the effect decided",
        (refusal(lambda: resolve_(k, "ready", attempt="lost", effects={"ef-r1": "not_done"})), snap()),
        (("invalid_transition", "reconciliation_required"), before))
C.check("...the task is still recovery_required, attempt running, effect unresolved",
        (state(k["task_id"]), attempts(k["task_id"])[0]["state"], effect_states(k)),
        (("recovery_required", "execution_unresolved"), "running", {"ef-r1": "unknown"}))
resolve_(k, "cancelled", resolved_by="bob", note="session is a zombie")
C.check("a person may end a task still in recovery_required, administratively",
        state(k["task_id"]), ("cancelled", None))
C.check("...the worker is not presumed stopped: attempt still running, execution unbound-from-nothing, "
        "effect still unresolved, no recovery event of the person's",
        (attempts(k["task_id"])[0]["state"], effect_states(k),
         events(k["task_id"], "recovery.attempt_resolved", "recovery.effect_resolved")[0:0]),
        ("running", {"ef-r1": "unknown"}, []))
x = events(k["task_id"], "task.resolved")[0]["data"]
C.check("...the journal marks it administrative with the unreconciled attempt and effect",
        (x["administrative"], x["from"], x["to"], len(x["unreconciled"]["attempts"]),
         [e_["effect_id"] for e_ in x["unreconciled"]["effects"]]),
        (True, "recovery_required", "cancelled", 1, ["ef-r1"]))
C.raises("terminate then re-claim: the ended task cannot be claimed", "invalid_transition",
         lambda: s.claim(request_id=rid(), task_id=k["task_id"], holder="w2"))
C.raises("...and the old worker cannot complete it (fenced out)", "stale_lease",
         lambda: s.complete(request_id=rid(), outcome="succeeded", **lease(k)))
rep = s.recover(request_id=rid(), session_probe=never_probe)
C.check("...recovery never touches it again (task and attempt as they were)",
        (state(k["task_id"]), attempts(k["task_id"])[0]["state"], entry(rep, k["task_id"])),
        (("cancelled", None), "running", None))

# a live lease is never overridden by a person
k = in_recovery()
raw_conn = conn
raw_conn.execute("UPDATE tasks SET lease_expires_at = ? WHERE task_id = ?", (plus(clock.now(), 600), k["task_id"]))
before = snap()
C.check("a task whose lease is (still) in force cannot be ended or made ready by a person",
        [refusal(lambda d=d: resolve_(k, d)) for d in ("failed", "cancelled")] + [snap() == before],
        [("invalid_transition", "lease_in_force")] * 2 + [True])
raw_conn.execute("UPDATE tasks SET lease_expires_at = ? WHERE task_id = ?", (plus(clock.now(), -10), k["task_id"]))
resolve_(k, "failed")
C.check("...once it lapsed the administrative end goes through", state(k["task_id"]), ("failed", None))

# the whole matrix: an attempt is lost / an effect resolved by a person only from needs_human, to
# ready, when named - never by an administrative end, never from recovery_required
matrix = []
for src in ("recovery_required", "needs_human"):
    for decision in ("ready", "failed", "cancelled"):
        for kw in ({}, {"attempt": "lost"}) if decision == "ready" else ({},):
            ef_ = "ef-m%d" % len(matrix)
            k = in_recovery(effects=(ef_,)) if src == "recovery_required" else \
                waiting("execution_status_unknown", effects=(ef_,))
            kws = dict(kw)
            if decision == "ready" and src == "needs_human":
                kws["effects"] = {ef_: "done"}
            got = refusal(lambda: resolve_(k, decision, **kws))
            matrix.append((src, decision, tuple(sorted(kw)), got,
                           attempts(k["task_id"])[0]["state"], effect_states(k)[ef_]))
C.check("matrix: only needs_human -> ready (attempt named, effect decided) changes an attempt or an effect",
        matrix,
        [("recovery_required", "ready", (), ("invalid_transition", "reconciliation_required"), "running", "unknown"),
         ("recovery_required", "ready", ("attempt",), ("invalid_transition", "reconciliation_required"), "running", "unknown"),
         ("recovery_required", "failed", (), None, "running", "unknown"),
         ("recovery_required", "cancelled", (), None, "running", "unknown"),
         ("needs_human", "ready", (), ("invalid_transition", "attempt_unresolved"), "running", "unknown"),
         ("needs_human", "ready", ("attempt",), None, "lost", "done"),
         ("needs_human", "failed", (), None, "running", "unknown"),
         ("needs_human", "cancelled", (), None, "running", "unknown")])

# refusals
k_run = make_task(duration_s=80000)
C.raises("a running task is not resolved", "invalid_transition", lambda: resolve_(k_run, "ready"))
C.raises("...not even to end it", "invalid_transition", lambda: resolve_(k_run, "failed"))
t_pending = s.add_task(request_id=rid(), run_id=RUN, ref="pend-%d" % n[0], ref_kind="task")["task_id"]
C.raises("a pending task is not resolved", "invalid_transition",
         lambda: s.resolve(request_id=rid(), task_id=t_pending, resolved_by="a", decision="ready"))
C.raises("an unknown task", "not_found",
         lambda: s.resolve(request_id=rid(), task_id="task-nope", resolved_by="a", decision="ready"))
C.raises("an unknown run", "not_found",
         lambda: s.resolve(request_id=rid(), run_id="run-nope", resolved_by="a", decision="open"))
k = waiting()
for label, kw in (("neither task nor run", dict()), ("both", dict(task_id=k["task_id"], run_id=RUN)),
                  ("no resolved_by", dict(task_id=k["task_id"], resolved_by="")),
                  ("blank resolved_by", dict(task_id=k["task_id"], resolved_by="  ")),
                  ("a task decision `open`", dict(task_id=k["task_id"], decision="open")),
                  ("an unknown decision", dict(task_id=k["task_id"], decision="succeeded")),
                  ("a note that is too long", dict(task_id=k["task_id"], note="x" * 5000)),
                  ("a result on a task", dict(task_id=k["task_id"], result="completed"))):
    args = dict(request_id=rid(), resolved_by="a", decision="ready")
    args.update(kw)
    try:
        s.resolve(**args)
        got = "no error"
    except ValueError:
        got = "ValueError"
    C.check("resolve with %s is a usage error" % label, got, "ValueError")
C.check("...and the task is still waiting", state(k["task_id"]), ("needs_human", "execution_status_unknown"))

# ── runs ─────────────────────────────────────────────────────────────────────────────────────
st, ck, run_ = fresh()
w = plan_world(st, ck, run_)
st.recover(request_id="r-1", session_probe=never_probe, requested_plans={run_: "f" * 64})
C.check("precondition: run recovery_required(plan_mismatch)",
        st_row(st, "SELECT state, state_reason FROM runs WHERE run_id = ?", run_),
        {"state": "recovery_required", "state_reason": "plan_mismatch"})
before = snap_of(st)
C.check("direct bypass: recovery_required -> open by a person is refused, nothing written",
        (refusal(lambda: st.resolve(request_id="r-o", run_id=run_, resolved_by="a", decision="open")),
         snap_of(st)), (("invalid_transition", "reconciliation_required"), before))
C.raises("...so the run still hands out no work (pending task, run not open)", "invalid_transition",
         lambda: st.claim(request_id="r-cl", task_id=w["pending"], holder="w3"))
e_ = None
try:
    st.resolve(request_id="r-2", run_id=run_, resolved_by="a", decision="closed", result="escalated")
except Exception as exc:  # noqa: BLE001
    e_ = exc
C.check("a run with tasks still in recovery_required / running is not closed (they would be hidden)",
        (e_.code, sorted(x["task_id"] for x in e_.detail["open_tasks"]) == sorted(
            [w["expired"], w["live"]]), snap_of(st)), ("invalid_transition", True, before))
try:
    st.resolve(request_id="r-3", run_id=run_, resolved_by="a", decision="closed")
    got = "no error"
except ValueError:
    got = "ValueError"
C.check("closing a run needs a result", got, "ValueError")
C.check("the running task (live lease) cannot be ended by a person while its lease holds",
        refusal(lambda: st.resolve(request_id="r-t-live", task_id=w["live"], resolved_by="a",
                                   decision="failed")), ("invalid_transition", None))
ck.advance(90000)  # its lease lapses; the worker never comes back
rep = st.recover(request_id="r-4", session_probe=never_probe)
e = [x for x in rep["tasks"] if x["task_id"] == w["live"]][0]
C.check("recovery notes the lapsed lease even though the run waits: recovery_required(lease_expired), "
        "no probe, attempt and effects untouched",
        (e["outcome"], e["to"], e["reason"], e["attempt"], e["effects"],
         st_row(st, "SELECT state, state_reason FROM attempts WHERE task_id = ?", w["live"])),
        ("applied", "recovery_required", "lease_expired", None, [],
         {"state": "running", "state_reason": None}))
for tid in (w["expired"], w["live"]):
    st.resolve(request_id="r-t-" + tid, task_id=tid, resolved_by="a", decision="failed")
C.check("each waiting task ended; the pending one was never started",
        [st_row(st, "SELECT state FROM tasks WHERE task_id = ?", t_)["state"]
         for t_ in (w["expired"], w["pending"], w["live"])], ["failed", "pending", "failed"])
out = st.resolve(request_id="r-5", run_id=run_, resolved_by="carol", decision="closed",
                 result="escalated", note="plan switch dropped")
C.check("run: recovery_required -> closed, administratively",
        (out["from"], out["to"], out["result"], out["administrative"],
         st_row(st, "SELECT state, state_reason, result FROM runs WHERE run_id = ?", run_)),
        ("recovery_required", "closed", "escalated", True,
         {"state": "closed", "state_reason": None, "result": "escalated"}))
C.check("...the close lists the attempts left running (nobody saw the workers stop)",
        sorted((a_["task_id"], a_["state"]) for a_ in out["unreconciled"]["attempts"]),
        sorted([(w["expired"], "running"), (w["live"], "running")]))
jr = [json.loads(r[0]) for r in st._conn.execute("SELECT data FROM journal WHERE type = 'run.resolved'")]
C.check("run: journalled with who, what, why and administrative",
        [(x["resolved_by"], x["decision"], x["note"], x["from"], x["to"], x["administrative"]) for x in jr],
        [("carol", "closed", "plan switch dropped", "recovery_required", "closed", True)])
C.raises("a closed run hands out no work (reopen-to-claim does not exist)", "invalid_transition",
         lambda: st.claim(request_id="r-6", task_id=w["pending"], holder="w3"))
C.raises("a closed run is not reopened", "invalid_transition",
         lambda: st.resolve(request_id="r-7", run_id=run_, resolved_by="a", decision="open"))
st.close()

# a run is reopened only from needs_human, with its tasks reconciled and its stored plan usable
for how in ("garbage", "missing"):
    st, ck, run_ = fresh()
    plan_world(st, ck, run_)
    damage(how, st, run_)
    st.recover(request_id="b-1", session_probe=never_probe)
    C.check("stored plan %s: the run is recovery_required, and a person cannot reopen it" % how,
            refusal(lambda: st.resolve(request_id="b-2", run_id=run_, resolved_by="a", decision="open")),
            ("invalid_transition", "reconciliation_required"))
    st._conn.execute("UPDATE runs SET state = 'needs_human', state_reason = 'plan_missing' WHERE run_id = ?",
                     (run_,))
    st._conn.execute("UPDATE tasks SET state = 'failed' WHERE run_id = ?", (run_,))
    before = snap_of(st)
    try:
        st.resolve(request_id="b-3", run_id=run_, resolved_by="a", decision="open")
        got = None
    except Exception as exc:  # noqa: BLE001
        got = (exc.code, exc.detail.get("status"))
    C.check("stored plan %s: a needs_human run is not reopened over an unusable plan" % how,
            (got, snap_of(st)), (("plan_invalid", "plan_missing" if how == "missing" else "plan_corrupted"), before))
    st.close()

st, ck, run_ = fresh()
w = plan_world(st, ck, run_)
st._conn.execute("UPDATE runs SET state = 'needs_human', state_reason = 'plan_mismatch' WHERE run_id = ?", (run_,))
st._conn.execute("UPDATE tasks SET state = 'recovery_required', state_reason = 'plan_mismatch' WHERE task_id = ?",
                 (w["expired"],))
before = snap_of(st)
got = refusal(lambda: st.resolve(request_id="o-1", run_id=run_, resolved_by="a", decision="open"))
C.check("indirect bypass: a needs_human run is not reopened while a task is still recovery_required",
        (got, snap_of(st)), (("invalid_transition", "tasks_unreconciled"), before))
C.raises("...so its pending task cannot be claimed", "invalid_transition",
         lambda: st.claim(request_id="o-c", task_id=w["pending"], holder="w3"))
st._conn.execute("UPDATE tasks SET state = 'needs_human', state_reason = 'execution_status_unknown' "
                 "WHERE task_id = ?", (w["expired"],))
C.check("...nor while a task is needs_human",
        refusal(lambda: st.resolve(request_id="o-2", run_id=run_, resolved_by="a", decision="open")),
        ("invalid_transition", "tasks_unreconciled"))
st.resolve(request_id="o-3", task_id=w["expired"], resolved_by="a", decision="cancelled")
out = st.resolve(request_id="o-4", run_id=run_, resolved_by="carol", decision="open", note="reconciled")
C.check("run: needs_human -> open once its tasks are reconciled (the stored plan is fine)",
        (out, st_row(st, "SELECT state, state_reason FROM runs WHERE run_id = ?", run_)),
        ({"run_id": run_, "from": "needs_human", "to": "open", "result": None},
         {"state": "open", "state_reason": None}))
jr = [json.loads(r[0]) for r in st._conn.execute("SELECT data FROM journal WHERE type = 'run.resolved'")]
C.check("run: journalled with who, what and why, not administrative",
        [(x["resolved_by"], x["decision"], x["note"], x["from"], x["to"], "administrative" in x) for x in jr],
        [("carol", "open", "reconciled", "needs_human", "open", False)])
c_ = st.claim(request_id="o-5", task_id=w["pending"], holder="w3")
C.check("the reopened run hands out work again", c_["token"], 1)
rep = st.recover(request_id="o-6", session_probe=never_probe)
C.check("...and recovery leaves a healthy open run alone", (rep["runs"], rep["plans"][run_]["status"]),
        ([], "ok"))
st.close()

# closing a run: nothing waiting or in flight, result given; from needs_human as well
st, ck, run_ = fresh()
t_ = st.add_task(request_id="c-1", run_id=run_, ref="only", ref_kind="task")["task_id"]
st._conn.execute("UPDATE tasks SET state = 'failed' WHERE task_id = ?", (t_,))
st._conn.execute("UPDATE runs SET state = 'needs_human', state_reason = 'plan_missing' WHERE run_id = ?",
                 (run_,))
out = st.resolve(request_id="c-2", run_id=run_, resolved_by="dana", decision="closed", result="escalated")
C.check("run: needs_human -> closed with a result and a close time",
        (out["to"], out["result"], st_row(st, "SELECT state, state_reason, result, closed_at FROM runs "
                                              "WHERE run_id = ?", run_)),
        ("closed", "escalated", {"state": "closed", "state_reason": None, "result": "escalated",
                                 "closed_at": ck.now()}))
C.raises("a closed run is not resolved again", "invalid_transition",
         lambda: st.resolve(request_id="c-3", run_id=run_, resolved_by="a", decision="open"))
st.close()

# every state of a task that would be hidden by a close, from either waiting state and from open
for run_state in ("recovery_required", "needs_human"):
    for hidden in ("recovery_required", "needs_human", "claimed", "running"):
        st, ck, run_ = fresh()
        t_ = st.add_task(request_id="h-1", run_id=run_, ref="h", ref_kind="task")["task_id"]
        st._conn.execute("UPDATE tasks SET state = ? WHERE task_id = ?", (hidden, t_))
        st._conn.execute("UPDATE runs SET state = ?, state_reason = 'plan_missing' WHERE run_id = ?",
                         (run_state, run_))
        before = snap_of(st)
        C.check("a %s run is not closed over a %s task" % (run_state, hidden),
                (refusal(lambda: st.resolve(request_id="h-2", run_id=run_, resolved_by="a",
                                            decision="closed", result="partial")), snap_of(st)),
                (("invalid_transition", None), before))
        st.close()
for hidden in ("recovery_required", "needs_human", "claimed", "running", "pending", "ready"):
    st, ck, run_ = fresh()
    t_ = st.add_task(request_id="h-1", run_id=run_, ref="h", ref_kind="task")["task_id"]
    st._conn.execute("UPDATE tasks SET state = ? WHERE task_id = ?", (hidden, t_))
    before = snap_of(st)
    C.check("close_run on an open run is refused over a %s task" % hidden,
            (refusal(lambda: st.close_run(request_id="h-3", run_id=run_, result="partial")), snap_of(st)),
            (("invalid_transition", None), before))
    st.close()

# ══ AC-6.8: administrative closure of a waiting run ═════════════════════════════════════════
def ready_with_history(st, ck, run_, tag):
    """A task that really ran: claimed, bound, its lease lapsed, recovery found the session
    ended -> attempt abandoned, task ready. Returns (task_id, attempt_id)."""
    t_ = st.add_task(request_id=tag + "-t", run_id=run_, ref=tag, ref_kind="task")["task_id"]
    c_ = st.claim(request_id=tag + "-c", task_id=t_, holder="w", duration_s=30)
    st.bind_execution(request_id=tag + "-b", task_id=t_, holder="w", token=c_["token"],
                      execution_id="exec-" + tag, session_id="s")
    ck.advance(100)
    st.recover(request_id=tag + "-r", session_probe=Answers({"exec-" + tag: ("ended", {})}))
    return t_, c_["attempt_id"]


def attempt_history(st, tid):
    return [{"attempt_id": r_[0], "seq": r_[1], "state": r_[2]} for r_ in st._conn.execute(
        "SELECT attempt_id, seq, state FROM attempts WHERE task_id = ? ORDER BY seq", (tid,))]


def waiting_run(st, run_, state="recovery_required", reason="plan_mismatch"):
    st._conn.execute("UPDATE runs SET state = ?, state_reason = ? WHERE run_id = ?", (state, reason, run_))


# a mixed run: terminal, never-started, and reconciled-but-not-reclaimed tasks
for run_state in ("recovery_required", "needs_human"):
    st, ck, run_ = fresh()
    t_ok = st.add_task(request_id="m-1", run_id=run_, ref="ok", ref_kind="task")["task_id"]
    c_ok = st.claim(request_id="m-2", task_id=t_ok, holder="w", duration_s=600)
    st.bind_execution(request_id="m-3", task_id=t_ok, holder="w", token=c_ok["token"], execution_id="exec-ok",
                      session_id="s")
    st.complete(request_id="m-4", task_id=t_ok, holder="w", token=c_ok["token"], outcome="succeeded")
    t_rd, a_rd = ready_with_history(st, ck, run_, "rd")
    t_pe = st.add_task(request_id="m-5", run_id=run_, ref="pe", ref_kind="task")["task_id"]
    t_pe2 = st.add_task(request_id="m-6", run_id=run_, ref="pe2", ref_kind="task")["task_id"]
    waiting_run(st, run_, run_state, "plan_mismatch" if run_state == "recovery_required" else "plan_missing")
    C.check("%s: precondition: terminal, ready (one attempt), two pending" % run_state,
            ([st_row(st, "SELECT state FROM tasks WHERE task_id = ?", x)["state"] for x in (t_ok, t_rd, t_pe, t_pe2)],
             attempt_history(st, t_rd)[0]["state"]), (["succeeded", "ready", "pending", "pending"], "abandoned"))
    attempts_before = st._conn.execute("SELECT * FROM attempts ORDER BY rowid").fetchall()
    effects_before = st._conn.execute("SELECT * FROM effects ORDER BY rowid").fetchall()
    execs_before = st._conn.execute("SELECT * FROM executions ORDER BY rowid").fetchall()
    ready_before = st_row(st, "SELECT * FROM tasks WHERE task_id = ?", t_rd)
    C.check("%s: an administrative close never records completed; nothing is written" % run_state,
            (refusal(lambda: st.resolve(request_id="m-7", run_id=run_, resolved_by="a", decision="closed",
                                        result="completed")),), (("invalid_transition", "completed_not_administrative"),))
    C.check("...and the run is still waiting, every task as it was",
            ([st_row(st, "SELECT state FROM tasks WHERE task_id = ?", x)["state"] for x in (t_ok, t_rd, t_pe, t_pe2)],
             st_row(st, "SELECT state FROM runs WHERE run_id = ?", run_)["state"]),
            (["succeeded", "ready", "pending", "pending"], run_state))
    out = st.resolve(request_id="m-8", run_id=run_, resolved_by="carol", decision="closed",
                     result="partial", note="ending it")
    C.check("%s: the never-started pending tasks are abandoned, listed by id" % run_state,
            ([x["task_id"] for x in out["abandoned"]], out.get("unstarted")), ([t_pe, t_pe2], None))
    C.check("...each pending task is cancelled for the closed reason abandoned_unstarted",
            [(r_["state"], r_["state_reason"], r_["lease_holder"]) for r_ in
             (st_row(st, "SELECT state, state_reason, lease_holder FROM tasks WHERE task_id = ?", x)
              for x in (t_pe, t_pe2))], [("cancelled", "abandoned_unstarted", None)] * 2)
    C.check("...the ready task is NOT changed (whole row) and is listed apart with its full history",
            (st_row(st, "SELECT * FROM tasks WHERE task_id = ?", t_rd) == ready_before,
             out["ready"], [x["task_id"] for x in out["abandoned"] if x["task_id"] == t_rd]),
            (True, [{"task_id": t_rd, "ref": "rd", "attempts": [{"attempt_id": a_rd, "seq": 1,
                                                                 "state": "abandoned"}]}], []))
    C.check("...a terminal task is neither abandoned nor listed as ready",
            (t_ok in [x["task_id"] for x in out["abandoned"]], t_ok in [x["task_id"] for x in out["ready"]],
             st_row(st, "SELECT state FROM tasks WHERE task_id = ?", t_ok)["state"]),
            (False, False, "succeeded"))
    C.check("...no attempt erased or changed, no effect touched, no execution fabricated",
            (st._conn.execute("SELECT * FROM attempts ORDER BY rowid").fetchall() == attempts_before,
             st._conn.execute("SELECT * FROM effects ORDER BY rowid").fetchall() == effects_before,
             st._conn.execute("SELECT * FROM executions ORDER BY rowid").fetchall() == execs_before),
            (True, True, True))
    C.check("...the run is closed with the given result, administratively",
            (out["administrative"], st_row(st, "SELECT state, result FROM runs WHERE run_id = ?", run_)),
            (True, {"state": "closed", "result": "partial"}))
    ev_ = [json.loads(r_[0]) for r_ in st._conn.execute("SELECT data FROM journal WHERE type = 'run.resolved'")]
    C.check("...the journal event carries the same abandoned and ready lists",
            (ev_[0]["abandoned"], ev_[0]["ready"], "unstarted" in ev_[0]), (out["abandoned"], out["ready"], False))
    tev = [json.loads(r_[0]) for r_ in st._conn.execute(
        "SELECT data FROM journal WHERE type = 'task.resolved' AND task_id = ?", (t_pe,))]
    C.check("...and each abandonment is its own task.resolved event (replayable), with its reason",
            [(e_["from"], e_["to"], e_["reason"], e_["administrative"], e_["resolved_by"]) for e_ in tev],
            [("pending", "cancelled", "abandoned_unstarted", True, "carol")])
    for t_ in (t_pe, t_pe2, t_rd):
        C.raises("%s: nothing is claimable afterwards (%s)" % (run_state, st_row(
            st, "SELECT state FROM tasks WHERE task_id = ?", t_)["state"]), "invalid_transition",
            lambda t_=t_: st.claim(request_id="m-c-" + t_, task_id=t_, holder="w"))
    again = st.resolve(request_id="m-8", run_id=run_, resolved_by="carol", decision="closed",
                       result="partial", note="ending it")
    C.check("the same request again is the same answer and writes nothing", again, out)
    st.close()

# classification is by actual attempts: a pending task that has one is never "unstarted"
st, ck, run_ = fresh()
t_pa = st.add_task(request_id="pa-1", run_id=run_, ref="pa", ref_kind="task")["task_id"]
c_pa = st.claim(request_id="pa-2", task_id=t_pa, holder="w", duration_s=30)
st._conn.execute("UPDATE tasks SET state = 'pending', lease_holder = NULL, lease_token = NULL, "
                 "lease_expires_at = NULL WHERE task_id = ?", (t_pa,))
st._conn.execute("UPDATE attempts SET state = 'failed', ended_at = ? WHERE attempt_id = ?", (ck.now(), c_pa["attempt_id"]))
waiting_run(st, run_)
before = snap_of(st)
C.check("a pending task with an attempt in its history is not abandoned: the close is refused, nothing written",
        (refusal(lambda: st.resolve(request_id="pa-3", run_id=run_, resolved_by="a", decision="closed",
                                    result="partial")), snap_of(st)),
        (("invalid_transition", "attempts_exist"), before))
st.close()

# a ready task that ran, whose run waits (eval 2's case) can no longer be created: see AC-6.7 below.
# Ready tasks of a closed run with several attempts list every one of them in order
st, ck, run_ = fresh()
t_two, a1 = ready_with_history(st, ck, run_, "tw")
cl2 = st.claim(request_id="tw-c2", task_id=t_two, holder="w2", duration_s=30)
st.bind_execution(request_id="tw-b2", task_id=t_two, holder="w2", token=cl2["token"], execution_id="exec-tw2",
                  session_id="s")
ck.advance(100)
st.recover(request_id="tw-r2", session_probe=Answers({"exec-tw2": ("ended", {})}))
waiting_run(st, run_)
out = st.resolve(request_id="tw-x", run_id=run_, resolved_by="a", decision="closed", result="escalated")
C.check("a ready task with two attempts is listed with both, in order, ids and states",
        out["ready"], [{"task_id": t_two, "ref": "tw", "attempts": [
            {"attempt_id": a1, "seq": 1, "state": "abandoned"},
            {"attempt_id": cl2["attempt_id"], "seq": 2, "state": "abandoned"}]}])
C.check("...and nothing is abandoned", out["abandoned"], [])
st.close()

# unresolved effect intents stay recorded and are listed by the close
st, ck, run_ = fresh()
tcl = st.add_task(request_id="ue-1", run_id=run_, ref="ue", ref_kind="task")["task_id"]
cl_ = st.claim(request_id="ue-2", task_id=tcl, holder="w", duration_s=30)
st.bind_execution(request_id="ue-3", task_id=tcl, holder="w", token=cl_["token"], execution_id="exec-ue", session_id="s")
st.record_effect_intent(request_id="ue-4", task_id=tcl, holder="w", token=cl_["token"], effect_id="ef-ue",
                        kind="commit", intent={"m": 1}, verification={"id": "ef-ue"})
ck.advance(100)
st.recover(request_id="ue-5", session_probe=Answers({"exec-ue": ("active", {})}))
st.resolve(request_id="ue-6", task_id=tcl, resolved_by="a", decision="failed")
t_pend = st.add_task(request_id="ue-7", run_id=run_, ref="ue2", ref_kind="task")["task_id"]
waiting_run(st, run_)
eff_before = st._conn.execute("SELECT * FROM effects").fetchall()
out = st.resolve(request_id="ue-8", run_id=run_, resolved_by="a", decision="closed", result="escalated")
C.check("the unresolved effect intent and the unobserved attempt stay recorded and are listed",
        ([(e_["effect_id"], e_["state"]) for e_ in out["unreconciled"]["effects"]],
         [(a_["attempt_id"], a_["state"]) for a_ in out["unreconciled"]["attempts"]],
         st._conn.execute("SELECT * FROM effects").fetchall() == eff_before,
         [x["task_id"] for x in out["abandoned"]]),
        ([("ef-ue", "unknown")], [(cl_["attempt_id"], "running")], True, [t_pend]))
st.close()

# ══ AC-6.7: resolving a task validates its run in the same transaction ═══════════════════════
def task_world(run_state, task_state):
    st, ck, run_ = fresh()
    t_ = st.add_task(request_id="w-1", run_id=run_, ref="w", ref_kind="task")["task_id"]
    c_ = st.claim(request_id="w-2", task_id=t_, holder="w", duration_s=30)
    st.bind_execution(request_id="w-3", task_id=t_, holder="w", token=c_["token"], execution_id="exec-w",
                      session_id="s")
    ck.advance(100)
    st._conn.execute("UPDATE tasks SET state = ?, state_reason = ?, lease_holder = NULL, lease_token = NULL, "
                     "lease_expires_at = NULL WHERE task_id = ?",
                     (task_state, "execution_status_unknown" if task_state == "needs_human" else "lease_expired", t_))
    st._conn.execute("UPDATE runs SET state = ?, state_reason = ?, closed_at = ?, result = ? WHERE run_id = ?",
                     (run_state, "plan_mismatch" if run_state not in ("open", "closed") else None,
                      ck.now() if run_state == "closed" else None, "partial" if run_state == "closed" else None, run_))
    return st, ck, run_, t_


# eval 2's reproduced edge case: a task that ran, needs_human, its run waiting for plan_mismatch
for run_state in ("recovery_required", "needs_human"):
    st, ck, run_, t_ = task_world(run_state, "needs_human")
    before = snap_of(st)
    C.check("a task cannot be made ready while its run is %s (attempt addressed): refused, nothing written" % run_state,
            (refusal(lambda: st.resolve(request_id="w-4", task_id=t_, resolved_by="a", decision="ready",
                                        attempt="lost")), snap_of(st)),
            (("invalid_transition", "run_not_open"), before))
    for decision in ("failed", "cancelled"):
        st2, ck2, run2, t2 = task_world(run_state, "needs_human")
        out = st2.resolve(request_id="w-5", task_id=t2, resolved_by="a", decision=decision)
        C.check("an administrative end (%s) is allowed in a %s run" % (decision, run_state),
                (out["to"], out["administrative"], st_row(st2, "SELECT state FROM runs WHERE run_id = ?", run2)["state"]),
                (decision, True, run_state))
        st2.close()
    st.close()
st, ck, run_, t_ = task_world("open", "needs_human")
out = st.resolve(request_id="w-6", task_id=t_, resolved_by="a", decision="ready", attempt="lost")
C.check("in an OPEN run, needs_human -> ready (attempt addressed) still works", out["to"], "ready")
st.close()
for decision, kw in (("ready", {"attempt": "lost"}), ("failed", {}), ("cancelled", {})):
    for tstate in ("needs_human", "recovery_required"):
        st, ck, run_, t_ = task_world("closed", tstate)
        before = snap_of(st)
        C.check("a task of a CLOSED run is not resolved (%s -> %s): refused, nothing written" % (tstate, decision),
                (refusal(lambda: st.resolve(request_id="w-7", task_id=t_, resolved_by="a", decision=decision,
                                            **kw)), snap_of(st)),
                (("invalid_transition", "run_closed"), before))
        st.close()

# ══ AC-6.7: recover on a run that is not open records the lapsed lease and nothing else ═════
for run_state in ("recovery_required", "needs_human", "closed"):
    for tstate in ("claimed", "running"):
        st, ck, run_ = fresh()
        t_ = st.add_task(request_id="n-1", run_id=run_, ref="n", ref_kind="task")["task_id"]
        c_ = st.claim(request_id="n-2", task_id=t_, holder="w", duration_s=30)
        if tstate == "running":
            st.bind_execution(request_id="n-3", task_id=t_, holder="w", token=c_["token"],
                              execution_id="exec-n", session_id="s")
        st.record_effect_intent(request_id="n-4", task_id=t_, holder="w", token=c_["token"], effect_id="ef-n",
                                kind="commit", intent={"m": 1}, verification={"id": "ef-n"})
        waiting_run(st, run_, run_state, "plan_mismatch" if run_state != "closed" else None)
        if run_state == "closed":
            st._conn.execute("UPDATE runs SET closed_at = ?, result = 'partial' WHERE run_id = ?", (ck.now(), run_))
        ck.advance(100)
        n_attempts = st._conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
        att_before = st._conn.execute("SELECT * FROM attempts").fetchall()
        eff_before = st._conn.execute("SELECT * FROM effects").fetchall()
        exec_before = st._conn.execute("SELECT * FROM executions").fetchall()
        rep = st.recover(request_id="n-5", session_probe=never_probe,
                         verifier=lambda *a_, **k_: (_ for _ in ()).throw(AssertionError("verifier asked")))
        e = [x for x in rep["tasks"] if x["task_id"] == t_][0]
        tag = "%s run, %s task" % (run_state, tstate)
        C.check("%s: only the lapsed lease is recorded (recovery_required, lease_expired), no probe" % tag,
                (e["outcome"], e["to"], e["reason"], e["attempt"], e["effects"]),
                ("applied", "recovery_required", "lease_expired", None, []))
        C.check("%s: the task row is recovery_required(lease_expired), lease released nowhere else" % tag,
                st_row(st, "SELECT state, state_reason FROM tasks WHERE task_id = ?", t_),
                {"state": "recovery_required", "state_reason": "lease_expired"})
        C.check("%s: the run is never reopened or changed" % tag,
                st_row(st, "SELECT state, state_reason FROM runs WHERE run_id = ?", run_)["state"], run_state)
        C.check("%s: no attempt is created, none changed; effects and executions untouched" % tag,
                (st._conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == n_attempts,
                 st._conn.execute("SELECT * FROM attempts").fetchall() == att_before,
                 st._conn.execute("SELECT * FROM effects").fetchall() == eff_before,
                 st._conn.execute("SELECT * FROM executions").fetchall() == exec_before), (True,) * 4)
        C.raises("%s: the task is not claimable" % tag, "invalid_transition",
                 lambda t_=t_: st.claim(request_id="n-6", task_id=t_, holder="w2"))
        C.check("%s: the task is never ready" % tag,
                st_row(st, "SELECT COUNT(*) AS n FROM tasks WHERE state = 'ready'")["n"], 0)
        again = snap_of(st)
        st.recover(request_id="n-7", session_probe=never_probe)
        C.check("%s: a second pass writes nothing" % tag, snap_of(st), again)
        st.close()

# closing an open run over administratively ended tasks carries what they left behind
st, ck, run_ = fresh()
tcl = st.add_task(request_id="x-1", run_id=run_, ref="x", ref_kind="task")["task_id"]
cl_ = st.claim(request_id="x-2", task_id=tcl, holder="w", duration_s=30)
st.bind_execution(request_id="x-3", task_id=tcl, holder="w", token=cl_["token"], execution_id="exec-x", session_id="s")
st.record_effect_intent(request_id="x-4", task_id=tcl, holder="w", token=cl_["token"], effect_id="ef-x",
                        kind="commit", intent={"m": 1}, verification={"id": "ef-x"})
ck.advance(100)
st.recover(request_id="x-5", session_probe=Answers({"exec-x": ("active", {})}))
st.resolve(request_id="x-6", task_id=tcl, resolved_by="a", decision="failed")
out = st.close_run(request_id="x-7", run_id=run_, result="partial")
ev = [json.loads(r[0]) for r in st._conn.execute("SELECT data FROM journal WHERE type = 'run.closed'")]
C.check("close_run after an administrative end: the closing event lists the unreconciled attempt and effect",
        ([(a_["attempt_id"], a_["state"]) for a_ in ev[0]["unreconciled"]["attempts"]],
         [(e_["effect_id"], e_["state"]) for e_ in ev[0]["unreconciled"]["effects"]]),
        ([(cl_["attempt_id"], "running")], [("ef-x", "unknown")]))
st.close()

# a run that is itself waiting for a human: its tasks are not asked about, but a lapsed lease is
# still noted (nothing else is written) so the task can be ended and the run closed
st, ck, run_ = fresh()
w = plan_world(st, ck, run_)
st._conn.execute("UPDATE runs SET state = 'recovery_required', state_reason = 'plan_mismatch' "
                 "WHERE run_id = ?", (run_,))
rep = st.recover(request_id="bl-1", session_probe=never_probe)
e = [x for x in rep["tasks"] if x["task_id"] == w["expired"]][0]
C.check("a task of a run waiting for a human is not asked: its lapsed lease is noted, nothing else",
        (e["outcome"], e["answer"], e["evidence"], e["to"], e["reason"], e["attempt"]),
        ("applied", None, {"blocked": "run_recovery_required", "lease": "expired"},
         "recovery_required", "lease_expired", None))
before = snap_of(st)
rep = st.recover(request_id="bl-2", session_probe=never_probe)
e = [x for x in rep["tasks"] if x["task_id"] == w["expired"]][0]
C.check("...and the next pass is blocked and writes nothing",
        (e["outcome"], e["evidence"], snap_of(st)), ("blocked", {"blocked": "run_recovery_required"}, before))
st.close()

C.done()
