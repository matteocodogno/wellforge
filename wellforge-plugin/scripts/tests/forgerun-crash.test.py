#!/usr/bin/env python3
"""forgerun crash suite: real process kills at named points (US-10, AC-1.4, AC-2.1, AC-10.1-10.4,
AC-10.9, AC-10.10, AC-10.12).

A child process (`forgerun_driver.py`) installs a crash hook for one named point and the point
calls `os._exit(137)`: no cleanup, no rollback, no `finally`. The parent then reopens the store
and checks what a restart finds. Crashes are named, never timed; nothing here sleeps; time moves
only through a FileClock shared with the children.

  dispatch      killed after the claim commit, before the execution is bound   (AC-10.1)
  completion    effect performed, confirmation not committed                    (AC-10.2)
  handoff       killed after the complete commit, before the next claim         (AC-10.3)
  mid-txn       every operation killed after its state write / after its event  (AC-2.1, AC-10.4)
  migration     killed mid-migration of a store that holds data                 (AC-10.9)
  export        killed before the rename                                        (AC-10.10)
  recovery      killed inside a recovery pass, at each of its points            (AC-6.x, AC-10.x)
  determinism   no sleeping, no environment-triggered crash                     (AC-10.12)

Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-crash.test.py
"""
import json
import os
import re
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402
import forgerun_driver as D  # noqa: E402

T.need_supported_sqlite()
from forgerun import Store  # noqa: E402
from forgerun import hooks  # noqa: E402

C = T.Checker("forgerun-crash")
ROOT = T.make_tmp()
T0 = "2026-12-06T10:00:00.000000Z"
with open(T.PLAN_FILE, "rb") as _f:
    PLAN = _f.read()
KILLED = D.CRASH_STATUS
V1_TABLES = ("meta", "plans", "runs", "tasks", "attempts", "executions", "journal", "runtime_events",
             "effects", "requests")
_n = [0]


class World:
    """One repository, one shared FileClock, and a parent-side store for setup and inspection."""

    def __init__(self, name):
        _n[0] += 1
        self.name = "%s-%d" % (name, _n[0])
        self.repo = T.make_repo(ROOT, self.name)
        self.cf = os.path.join(ROOT, self.name + ".clock")
        self.clock = D.file_clock(self.cf, T0)
        self.dir = os.path.join(ROOT, self.name + "-files")
        os.makedirs(self.dir)
        self.s = Store.open(self.repo, clock=self.clock)
        self.k = 0

    def rid(self):
        self.k += 1
        return "%s-req-%d" % (self.name, self.k)

    def reopen(self):
        """What a restart sees: a brand-new connection, nothing carried over."""
        self.s.close()
        self.s = Store.open(self.repo, clock=self.clock)
        return self.s

    def spec(self, calls, **more):
        return dict({"start": self.repo, "clock_file": self.cf, "calls": calls}, **more)

    def run(self):
        out = self.s.create_run(request_id=self.rid(), feature="009-crash", command="implement",
                                plan_bytes=PLAN)
        return out["run_id"]

    def task(self, run_id, ref=None):
        ref = ref or "t%d" % (self.k + 1)
        return self.s.add_task(request_id=self.rid(), run_id=run_id, ref=ref, ref_kind="task")["task_id"]

    def lease(self, task_id, holder="w", duration=3600, bind=None):
        c = self.s.claim(request_id=self.rid(), task_id=task_id, holder=holder, duration_s=duration)
        key = {"task_id": task_id, "holder": holder, "token": c["token"]}
        if bind:
            self.s.bind_execution(request_id=self.rid(), execution_id=bind, session_id="sess-" + bind,
                                  **key)
        return dict(key, attempt_id=c["attempt_id"])

    def q(self, sql, *args):
        return self.s._conn.execute(sql, args).fetchall()

    def snap(self):
        return T.snapshot(self.s._conn)

    def consistent(self):
        rep = self.s.replay()
        return (rep["identical"], rep["problems"])


def call(method, **kwargs):
    return {"method": method, "kwargs": kwargs}


def killed(desc, w, calls, point, after=0, **more):
    """Run `calls` in a child that dies at `point`; the child must really die there."""
    rc, out, err = D.run(w.spec(calls, crash={"point": point, "after": after}, **more))
    C.check("%s: the child was killed at %s (exit %d, no output)" % (desc, point, KILLED),
            (rc, out), (KILLED, None))
    if rc != KILLED:
        print("        stderr: %s" % err[-400:])
    return rc


def ran(desc, w, calls, **more):
    rc, out, err = D.run(w.spec(calls, **more))
    if rc != 0 or out is None:
        C.check("%s: the child ran to the end" % desc, (rc, err[-300:]), (0, ""))
        return None
    return out["results"]


def table_counts(w, *tables):
    return {t: w.q("SELECT COUNT(*) FROM %s" % t)[0][0] for t in tables}


# ══ dispatch boundary: killed after the claim commit, before binding (AC-10.1) ════════════════
w = World("dispatch")
run_id = w.run()
tid = w.task(run_id, "t1")
killed("dispatch", w, [call("claim", request_id="c1", task_id=tid, holder="w1", duration_s=60)],
       "after_claim_commit")
s = w.reopen()
task = w.q("SELECT state, lease_holder, lease_token, fence_counter FROM tasks WHERE task_id = ?", tid)[0]
C.check("dispatch: the lease is durable after the restart", tuple(task), ("claimed", "w1", 1, 1))
atts = w.q("SELECT attempt_id, state, fence_token FROM attempts WHERE task_id = ?", tid)
C.check("dispatch: exactly one attempt, claimed, with the lease's token", [(a[1], a[2]) for a in atts],
        [("claimed", 1)])
C.check("dispatch: nothing was bound", w.q("SELECT COUNT(*) FROM executions")[0][0], 0)
claimed_events = w.q("SELECT attempt_id, data FROM journal WHERE type = 'task.claimed' AND task_id = ?", tid)
C.check("dispatch: the journal holds the one claim event naming the same attempt and token",
        [(e[0], json.loads(e[1])["token"], json.loads(e[1])["holder"]) for e in claimed_events],
        [(atts[0][0], 1, "w1")])
C.check("dispatch: state and journal agree (replay is identical)", w.consistent(), (True, []))
before = w.snap()
live = s.recover(request_id=w.rid())
C.check("dispatch: while the lease is live recovery leaves it alone", (live["changed"], w.snap() == before),
        (False, True))
again = ran("dispatch retry", w, [call("claim", request_id="c1", task_id=tid, holder="w1",
                                       duration_s=60)])
C.check("dispatch: the dispatcher's retry (same request id) returns the recorded claim, no new attempt",
        (again[0].get("ok", {}).get("attempt_id"), table_counts(w, "attempts")["attempts"]),
        (atts[0][0], 1))
other = ran("dispatch rival", w, [call("claim", request_id="c-rival", task_id=tid, holder="w2")])
C.check("dispatch: a different dispatcher cannot claim under the live lease", other[0].get("error"),
        "invalid_transition")
w.clock.advance(61)
rep = s.recover(request_id=w.rid())
entry = rep["tasks"][0]
C.check("dispatch: once the lease expired recovery resolves the orphan claim to needs_human",
        (entry["task_id"], entry["outcome"], entry["to"], entry["reason"]),
        (tid, "applied", "needs_human", "execution_status_unknown"))
C.check("dispatch: recovery opened no second attempt", table_counts(w, "attempts")["attempts"], 1)
C.check("dispatch: a second recovery pass changes nothing", s.recover(request_id=w.rid())["changed"], False)
C.raises("dispatch: a person cannot make it ready without naming the orphan attempt", "invalid_transition",
         lambda: s.resolve(request_id=w.rid(), task_id=tid, decision="ready", resolved_by="operator"))
C.check("dispatch: ...and the refusal left the orphan attempt as it was",
        w.q("SELECT state FROM attempts WHERE task_id = ?", tid), [("claimed",)])
s.resolve(request_id=w.rid(), task_id=tid, decision="ready", resolved_by="operator", attempt="lost")
C.check("dispatch: the human exit closes the orphan attempt (lost) and still opens none",
        (w.q("SELECT state FROM attempts WHERE task_id = ?", tid), table_counts(w, "attempts")["attempts"]),
        ([("lost",)], 1))
nxt = s.claim(request_id=w.rid(), task_id=tid, holder="w3")
C.check("dispatch: only then does a deliberate claim open attempt 2 with the next token",
        (nxt["seq"], nxt["token"]), (2, 2))
C.check("dispatch: state and journal agree at the end", w.consistent(), (True, []))
w.s.close()

# ══ completion boundary: effect performed, confirmation not committed (AC-10.2) ═══════════════
def completion_world(label, crash_point="after_effect_before_confirm", content="hello\n"):
    cw = World(label)
    cw.run_id = cw.run()
    cw.tid = cw.task(cw.run_id, "t1")
    cw.key = cw.lease(cw.tid, holder="w1", duration=60, bind="exec-1")
    cw.path = os.path.join(cw.dir, "effect.txt")
    cw.log = os.path.join(cw.dir, "effect.log")
    cw.content = content
    killed(label, cw, [call("effect_file", effect_id="eff-1", path=cw.path, content=content, log=cw.log,
                            **{k: cw.key[k] for k in ("task_id", "holder", "token")})], crash_point)
    cw.reopen()
    return cw


def performed(cw):
    if not os.path.exists(cw.log):
        return 0
    with open(cw.log, encoding="utf-8") as f:
        return len(f.read().splitlines())


class Spy:
    """A verifier that records what it was asked about, then judges by the file."""

    def __init__(self, verdict=D.file_verifier):
        self.seen = []
        self.verdict = verdict

    def __call__(self, effect):
        self.seen.append((effect["effect_id"], effect["kind"], effect["verification"]["path"]))
        return self.verdict(effect)


cw = completion_world("completion")
effects = cw.q("SELECT effect_id, state, kind FROM effects")
C.check("completion: the intent is durable, exactly one, still unconfirmed", effects,
        [("eff-1", "intended", "write_file")])
C.check("completion: the effect itself happened once", (open(cw.path).read(), performed(cw)), ("hello\n", 1))
C.check("completion: the task cannot be completed over the unresolved intent",
        ran("completion complete", cw, [call("complete", request_id=cw.rid(), outcome="succeeded",
                                             **{k: cw.key[k] for k in ("task_id", "holder", "token")})]
            )[0].get("detail", {}).get("reason"), "effect_unresolved")
cw.clock.advance(61)
spy = Spy()
rep = cw.s.recover(request_id=cw.rid(), session_probe=D.table_probe({"exec-1": "ended"}), verifier=spy)
te = rep["tasks"][0]
C.check("completion: recovery asked the verifier about that specific intent, once", spy.seen,
        [("eff-1", "write_file", cw.path)])
C.check("completion: the file settles the intent as done; the task is ready",
        ([(e["effect_id"], e["from"], e["to"], e["answer"]) for e in te["effects"]], te["to"]),
        ([("eff-1", "intended", "done", "done")], "ready"))
C.check("completion: the effect row is resolved, with evidence, and there is still only one",
        [(r[0], r[1], json.loads(r[2])["sha256"] == D.sha256_text(cw.content))
         for r in cw.q("SELECT effect_id, state, evidence FROM effects")], [("eff-1", "done", True)])
C.check("completion: nothing was performed or recorded twice",
        (performed(cw), table_counts(cw, "effects")["effects"],
         cw.q("SELECT COUNT(*) FROM journal WHERE type = 'effect.intended'")[0][0],
         cw.q("SELECT COUNT(*) FROM journal WHERE type = 'recovery.effect_resolved'")[0][0]),
        (1, 1, 1, 1))
C.check("completion: the attempt is closed and no second attempt exists",
        cw.q("SELECT state FROM attempts"), [("abandoned",)])
C.check("completion: a second pass changes nothing and asks nothing",
        (cw.s.recover(request_id=cw.rid(), verifier=spy)["changed"], len(spy.seen)), (False, 1))
C.check("completion: state and journal agree", cw.consistent(), (True, []))
cw.s.close()

# the crash came before the effect: the verifier says not_done, and the caller may do it again
nw = completion_world("completion-before-effect", crash_point="after_intent_before_effect")
C.check("completion/before: the intent is durable and the file was never written",
        (nw.q("SELECT effect_id, state FROM effects"), os.path.exists(nw.path), performed(nw)),
        ([("eff-1", "intended")], False, 0))
nw.clock.advance(61)
rep = nw.s.recover(request_id=nw.rid(), session_probe=D.table_probe({"exec-1": "ended"}),
                   verifier=D.file_verifier)
C.check("completion/before: not_done is recorded and the task is ready (nothing done, nothing assumed)",
        (nw.q("SELECT state FROM effects"), rep["tasks"][0]["to"]), ([("not_done",)], "ready"))
C.check("completion/before: still nothing performed by recovery", performed(nw), 0)
nw.s.close()

# an inconclusive verifier: the human decides
iw = completion_world("completion-inconclusive")
iw.clock.advance(61)
rep = iw.s.recover(request_id=iw.rid(), session_probe=D.table_probe({"exec-1": "ended"}),
                   verifier=D.inconclusive_verifier)
t = rep["tasks"][0]
C.check("completion/inconclusive: the task is needs_human (effect_outcome_unknown), never ready",
        (t["to"], t["reason"]), ("needs_human", "effect_outcome_unknown"))
C.check("completion/inconclusive: the intent stays unresolved, unrepeated",
        (iw.q("SELECT state FROM effects"), performed(iw)), ([("unknown",)], 1))
C.check("completion/inconclusive: a second pass keeps asking nothing new and changes nothing",
        iw.s.recover(request_id=iw.rid(), verifier=D.inconclusive_verifier)["changed"], False)
iw.s.resolve(request_id=iw.rid(), task_id=iw.tid, decision="ready", resolved_by="operator",
             note="checked the file by hand", effects={"eff-1": "done"})
C.check("completion/inconclusive: the human's decision settles that intent, once",
        (iw.q("SELECT state FROM effects"), table_counts(iw, "effects")["effects"], performed(iw),
         iw.q("SELECT state FROM tasks")), ([("done",)], 1, 1, [("ready",)]))
C.check("completion/inconclusive: state and journal agree", iw.consistent(), (True, []))
iw.s.close()

# ══ handoff boundary: killed after the complete commit, before the next claim (AC-10.3) ═══════
hw = World("handoff")
hrun = hw.run()
t1, t2 = hw.task(hrun, "t1"), hw.task(hrun, "t2")
k1 = hw.lease(t1, holder="w1", duration=3600, bind="exec-h1")
killed("handoff", hw, [call("complete", request_id="done-1", outcome="succeeded", detail={"summary": "ok"},
                            **{k: k1[k] for k in ("task_id", "holder", "token")})], "after_complete_commit")
s = hw.reopen()
C.check("handoff: succeeded is durable (task, attempt, lease released)",
        (hw.q("SELECT state, lease_holder, lease_token FROM tasks WHERE task_id = ?", t1)[0],
         hw.q("SELECT state FROM attempts WHERE task_id = ?", t1)), (("succeeded", None, None), [("succeeded",)]))
C.check("handoff: the journal holds the one completion", hw.q(
    "SELECT COUNT(*) FROM journal WHERE type = 'task.completed' AND task_id = ?", t1)[0][0], 1)
C.check("handoff: the next task was not claimed", hw.q("SELECT state FROM tasks WHERE task_id = ?", t2),
        [("pending",)])
C.check("handoff: state and journal agree", hw.consistent(), (True, []))
retry = ran("handoff retry", hw, [call("complete", request_id="done-1", outcome="succeeded",
                                       detail={"summary": "ok"},
                                       **{k: k1[k] for k in ("task_id", "holder", "token")})])
C.check("handoff: the worker's retry of the completion (same request id) returns the recorded outcome",
        (retry[0].get("ok", {}).get("outcome"), hw.q("SELECT COUNT(*) FROM journal WHERE type = "
                                                      "'task.completed'")[0][0]), ("succeeded", 1))
first = ran("handoff claim 1", hw, [call("claim", request_id="n1", task_id=t2, holder="w2")])
second = ran("handoff claim 2", hw, [call("claim", request_id="n2", task_id=t2, holder="w3")])
C.check("handoff: the next claim succeeds exactly once", (
    "ok" in first[0], second[0].get("error"),
    hw.q("SELECT COUNT(*) FROM attempts WHERE task_id = ?", t2)[0][0],
    hw.q("SELECT lease_holder, lease_token FROM tasks WHERE task_id = ?", t2)[0]),
    (True, "invalid_transition", 1, ("w2", 1)))
C.check("handoff: state and journal agree at the end", hw.consistent(), (True, []))
hw.s.close()

# ══ mid-transaction: never a state row without its event, or the reverse (AC-2.1, AC-10.4) ════
MID = ("mid_txn_after_state", "mid_txn_after_event")
mw = World("midtxn")
mrun = mw.run()
closed_run = mw.run()
done_t = mw.task(closed_run, "only")
dk = mw.lease(done_t, bind="exec-closed")
mw.s.complete(request_id=mw.rid(), outcome="succeeded", **{k: dk[k] for k in ("task_id", "holder", "token")})
OPS = []


def op(name, points, prep):
    OPS.append((name, points, prep))


def kw_key(k, **more):
    return dict({x: k[x] for x in ("task_id", "holder", "token")}, **more)


def prep_create_run():
    return "create_run", dict(request_id="op-create", feature="009-op", command="implement",
                              plan_path=T.PLAN_FILE)


def prep_add_task():
    return "add_task", dict(request_id="op-add", run_id=mrun, ref="op-ref", ref_kind="task")


def prep_fact():
    return "record_fact", dict(request_id="op-fact", run_id=mrun, kind="agent", data={"n": 1})


def prep_close():
    return "close_run", dict(request_id="op-close", run_id=closed_run, result="completed")


def prep_claim():
    return "claim", dict(request_id="op-claim", task_id=mw.task(mrun), holder="w", duration_s=60)


def prep_renew():
    k = mw.lease(mw.task(mrun))
    return "renew", kw_key(k, request_id="op-renew", duration_s=120)


def prep_bind():
    k = mw.lease(mw.task(mrun))
    return "bind_execution", kw_key(k, request_id="op-bind", execution_id="exec-op-bind", session_id="s")


def prep_complete():
    k = mw.lease(mw.task(mrun), bind="exec-op-complete")
    return "complete", kw_key(k, request_id="op-complete", outcome="succeeded")


def prep_intent():
    k = mw.lease(mw.task(mrun), bind="exec-op-intent")
    return "record_effect_intent", kw_key(k, request_id="op-intent", effect_id="eff-op-intent", kind="commit",
                                          intent={"m": 1}, verification={"id": 1})


def prep_confirm():
    k = mw.lease(mw.task(mrun), bind="exec-op-confirm")
    mw.s.record_effect_intent(request_id=mw.rid(), effect_id="eff-op-confirm", kind="commit",
                              intent={"m": 1}, verification={"id": 1}, **kw_key(k))
    return "confirm_effect", kw_key(k, request_id="op-confirm", effect_id="eff-op-confirm",
                                    outcome="done", evidence={"seen": 1})


def prep_ingest():
    mw.lease(mw.task(mrun), bind="exec-op-ingest")
    return "ingest_event", {"event": T.event("exec-op-ingest", 0, "session_started", "harness")}


def prep_import():
    return "import_trace", dict(request_id="op-import",
                                path=os.path.join(HERE, "fixtures", "forgerun", "v2-trace.json"))


def prep_resolve_task():
    tid_ = mw.task(mrun)
    mw.lease(tid_, duration=30)
    mw.clock.advance(31)
    mw.s.recover(request_id=mw.rid())
    return "resolve", dict(request_id="op-resolve-task", task_id=tid_, decision="ready", resolved_by="op",
                           attempt="lost")


def prep_resolve_task_admin():
    tid_ = mw.task(mrun)
    mw.lease(tid_, duration=30, bind="exec-op-admin")
    mw.clock.advance(31)
    mw.s.recover(request_id=mw.rid())
    return "resolve", dict(request_id="op-resolve-admin", task_id=tid_, decision="failed", resolved_by="op")


def prep_resolve_run():
    r = mw.run()
    mw.s.recover(request_id=mw.rid(), requested_plans={r: "0" * 64})
    return "resolve", dict(request_id="op-resolve-run", run_id=r, decision="closed", result="partial",
                           resolved_by="op")


op("create_run", MID, prep_create_run)
op("add_task", MID, prep_add_task)
op("record_fact", MID[1:], prep_fact)
op("close_run", MID, prep_close)
op("claim", MID, prep_claim)
op("renew", MID, prep_renew)
op("bind_execution", MID, prep_bind)
op("complete", MID, prep_complete)
op("record_effect_intent", MID, prep_intent)
op("confirm_effect", MID, prep_confirm)
op("ingest_event", MID[1:], prep_ingest)
op("import_trace", MID, prep_import)
op("resolve (task)", MID, prep_resolve_task)
op("resolve (task, administrative end)", MID, prep_resolve_task_admin)
op("resolve (run)", MID, prep_resolve_run)

for name, points, prep in OPS:
    method, kwargs = prep()
    for point in points:
        before = mw.snap()
        killed("mid-txn %s" % name, mw, [call(method, **kwargs)], point)
        mw.reopen()
        C.check("mid-txn %s @ %s: no table changed - no state row without its event, no event "
                "without its state, no request recorded" % (name, point), mw.snap() == before, True)
        C.check("mid-txn %s @ %s: replay of what survived is identical" % (name, point),
                mw.consistent(), (True, []))
    before = mw.snap()
    res = ran("mid-txn %s (after the kills)" % name, mw, [call(method, **kwargs)])
    mw.reopen()
    C.check("mid-txn %s: the same call, retried after the kills, succeeds" % name,
            res is not None and "ok" in res[0], True)
    after = mw.snap()
    C.check("mid-txn %s: and writes its event%s" % (name, "" if name == "record_fact" else " and its state"),
            (after["journal"] != before["journal"],
             any(after[t] != before[t] for t in V1_TABLES if t not in ("journal", "requests"))),
            (True, name != "record_fact"))
    C.check("mid-txn %s: replay is identical after the retry" % name, mw.consistent(), (True, []))
mw.s.close()

# ══ migration: killed mid-migration of a v1 store that holds data (AC-10.9) ══════════════════
# The v1 store is written by the RELEASED v1 client (fixtures/forgerun-v1); the migration is the real v2.
mrepo = T.make_repo(ROOT, "migration")
mdb = os.path.join(mrepo, ".git", "wellforge", "run-state", "runstate.sqlite3")
v1c = T.V1Client()
v1c.open(mrepo)
T.v1_populate(v1c)
C.check("migration: the populated v1 store replays identically before", v1c.ok("replay")["identical"], True)
v1c.close()


def v1_rows():
    """Every v1 table whole; `meta` without the rows the v2 and v3 migrations add (schema_contract, _v3)."""
    c = sqlite3.connect(mdb)
    try:
        return {t: [tuple(r) for r in c.execute("SELECT * FROM %s%s ORDER BY rowid" % (
            t, " WHERE key NOT IN ('schema_contract', 'schema_contract_v3', 'schema_contract_v4')" if t == "meta" else ""))] for t in V1_TABLES}
    finally:
        c.close()


v1_before = v1_rows()
rc, out, err = D.run({"start": mrepo, "calls": [call("info")], "crash": {"point": "mid_migration", "after": 0}})
C.check("migration: the child was killed at mid_migration (exit 137, no output)", (rc, out), (KILLED, None))
conn = sqlite3.connect(mdb)
C.check("migration: the old version is intact", conn.execute("PRAGMA user_version").fetchone()[0], 1)
C.check("migration: none of the v2 step is there", conn.execute(
    "SELECT COUNT(*) FROM sqlite_master WHERE name IN ('resource_obligations', 'attempt_seals', 'ob_graph')").fetchone()[0], 0)
conn.close()
v1c = T.V1Client()
v1c.open(mrepo)
C.check("migration: a v1 client opens the store and finds every row as it was", v1_rows() == v1_before, True)
C.check("migration: and replays identically", v1c.ok("replay")["identical"], True)
v1c.close()
rc, out, err = D.run({"start": mrepo, "calls": [call("info")]})
C.check("migration: the next open completes the migration", (rc, out["results"][0]["ok"]["schema_version"]), (0, 4))
conn = sqlite3.connect(mdb)
C.check("migration: with the v1 data untouched", v1_rows() == v1_before, True)
C.check("migration: and the v2 step applied once (tables empty, contract recorded)",
        (conn.execute("SELECT COUNT(*) FROM resource_obligations").fetchone()[0],
         conn.execute("SELECT COUNT(*) FROM meta WHERE key = 'schema_contract'").fetchone()[0]), (0, 1))
conn.close()

# ══ export: killed before the rename (AC-10.10) ═══════════════════════════════════════════════
ew = World("export")
erun = ew.run()
etask = ew.task(erun, "e1")
ek = ew.lease(etask, bind="exec-e")
ew.s.record_fact(request_id=ew.rid(), run_id=erun, kind="verdict", data={"v": 1})
ew.s.complete(request_id=ew.rid(), outcome="succeeded", **{k: ek[k] for k in ("task_id", "holder", "token")})
ew.s.close_run(request_id=ew.rid(), run_id=erun, result="completed")
out = os.path.join(ew.dir, "out")
expected_jsonl = os.path.join(ew.dir, "expected.jsonl")
expected_trace = os.path.join(ew.dir, "expected.json")
ew.s.export_jsonl(erun, expected_jsonl)
ew.s.export_trace(erun, expected_trace)
want_jsonl, want_trace = open(expected_jsonl, "rb").read(), open(expected_trace, "rb").read()
before = ew.snap()
for kind, method, want in (("jsonl", "export_jsonl", want_jsonl), ("trace", "export_trace", want_trace)):
    target = os.path.join(out, "run.%s" % kind)
    killed("export %s" % kind, ew, [call(method, run_id=erun, path=target)], "mid_export_before_rename")
    C.check("export %s: no file at the target" % kind, os.path.exists(target), False)
    C.check("export %s: operational state is unchanged" % kind, (ew.reopen() and ew.snap() == before), True)
    C.check("export %s: the journal replays identically" % kind, ew.consistent(), (True, []))
    getattr(ew.s, method)(erun, target)
    C.check("export %s: re-running it reproduces the expected bytes" % kind, open(target, "rb").read(), want)
    C.check("export %s: and leaves nothing but the file (the dead process's temp file is swept)" % kind,
            sorted(n for n in os.listdir(out) if n.startswith("run.%s" % kind)), ["run.%s" % kind])
# a kill with an older export in place leaves that file whole
target = os.path.join(out, "old.jsonl")
ew.s.export_jsonl(erun, target)
old = open(target, "rb").read()
ew.s.record_fact(request_id=ew.rid(), run_id=ew.run(), kind="agent", data={"later": 1})
killed("export over an existing file", ew, [call("export_jsonl", run_id=erun, path=target)],
       "mid_export_before_rename")
C.check("export: the previous file is intact, byte for byte", open(target, "rb").read(), old)
# the sweep touches only a dead publisher's temp file for the same target
import subprocess  # noqa: E402
dead = subprocess.Popen([sys.executable, "-c", "pass"])
dead.wait()
alive = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
mine = "%s.tmp-%d-aaaaaaaa" % ("sweep.jsonl", dead.pid)
for name in (mine, "sweep.jsonl.tmp-%d-bbbbbbbb" % alive.pid, "sweep.jsonl.tmp-%d-cccccccc" % os.getpid(),
             "other.jsonl.tmp-%d-dddddddd" % dead.pid, "sweep.jsonl.tmp-%d-notahex!" % dead.pid):
    with open(os.path.join(out, name), "w") as f:
        f.write("x")
ew.s.export_jsonl(erun, os.path.join(out, "sweep.jsonl"))
alive.stdin.close()
alive.wait()
left = sorted(n for n in os.listdir(out) if "sweep" in n or n.startswith("other"))
C.check("export: a dead publisher's temp file is swept; a live pid's, this process's, another target's "
        "and a malformed name are not", left,
        sorted(["sweep.jsonl", "sweep.jsonl.tmp-%d-bbbbbbbb" % alive.pid, "sweep.jsonl.tmp-%d-cccccccc" % os.getpid(),
                "other.jsonl.tmp-%d-dddddddd" % dead.pid, "sweep.jsonl.tmp-%d-notahex!" % dead.pid]))
ew.s.close()

# ══ recovery: killed inside a pass, at each of its points; the next pass converges ═════════════
def recovery_world(label):
    rw = World(label)
    rw.run_id = rw.run()
    rw.tasks = {}
    for nm, bind in (("a", "exec-a"), ("b", "exec-b"), ("c", None)):
        tid_ = rw.task(rw.run_id, nm)
        k = rw.lease(tid_, holder="w-" + nm, duration=60, bind=bind)
        rw.tasks[nm] = tid_
        if nm in ("a", "b"):
            path = os.path.join(rw.dir, "effect-%s.txt" % nm)
            rw.s.record_effect_intent(
                request_id=rw.rid(), effect_id="eff-" + nm, kind="write_file", intent={"path": path},
                verification={"path": path, "sha256": D.sha256_text("data-" + nm)}, **kw_key(k))
            if nm == "a":  # a's effect happened, b's did not
                with open(path, "w") as f:
                    f.write("data-a")
    rw.clock.advance(61)
    rw.reopen()
    return rw


PROBE = {"exec-a": "ended", "exec-b": "ended"}
FINAL = {"a": ("ready", None, "abandoned", "done"), "b": ("ready", None, "abandoned", "not_done"),
         "c": ("needs_human", "execution_status_unknown", "claimed", None)}


def states(rw):
    out = {}
    for nm, tid_ in rw.tasks.items():
        t = rw.q("SELECT state, state_reason FROM tasks WHERE task_id = ?", tid_)[0]
        a = rw.q("SELECT state FROM attempts WHERE task_id = ?", tid_)
        e = rw.q("SELECT state FROM effects WHERE effect_id = ?", "eff-" + nm)
        out[nm] = (t[0], t[1], a[0][0], e[0][0] if e else None)
    return out


control = recovery_world("recovery-control")
control.s.recover(request_id=control.rid(), session_probe=D.table_probe(PROBE), verifier=D.file_verifier)
C.check("recovery control: the uninterrupted pass reaches the expected states", states(control), FINAL)
control.s.close()

HITS = {"recovery_before_record": 3, "recovery_in_record": 3, "recovery_after_task_step": 6}
for point, hits in HITS.items():
    for after in range(hits + 1):
        rw = recovery_world("recovery")
        pre = states(rw)
        call_ = call("recover", request_id="rec-%d" % after, probe=PROBE, verifier="file")
        if after < hits:
            killed("recovery @ %s #%d" % (point, after), rw, [call_], point, after=after)
        else:
            res = ran("recovery @ %s (past the last hit)" % point, rw, [call_], crash={"point": point,
                                                                                         "after": after})
            C.check("recovery @ %s: the point is hit exactly %d times in this pass" % (point, hits),
                    res is not None and res[0]["ok"]["changed"], True)
        rw.reopen()
        now = states(rw)
        C.check("recovery @ %s #%d: every task is whole - exactly as before or exactly its final state"
                % (point, after), all(now[nm] in (pre[nm], FINAL[nm]) for nm in now), True)
        C.check("recovery @ %s #%d: journal and state agree" % (point, after), rw.consistent(), (True, []))
        C.check("recovery @ %s #%d: no attempt or effect was duplicated" % (point, after),
                table_counts(rw, "attempts", "effects"), {"attempts": 3, "effects": 2})
        for _ in range(3):  # converge: at most the tasks the kill left behind
            if not rw.s.recover(request_id=rw.rid(), session_probe=D.table_probe(PROBE),
                                verifier=D.file_verifier)["changed"]:
                break
        C.check("recovery @ %s #%d: the next pass converges on the control's states"
                % (point, after), states(rw), FINAL)
        C.check("recovery @ %s #%d: and a further pass changes nothing" % (point, after),
                rw.s.recover(request_id=rw.rid(), session_probe=D.table_probe(PROBE),
                             verifier=D.file_verifier)["changed"], False)
        C.check("recovery @ %s #%d: replay is identical at the end" % (point, after), rw.consistent(), (True, []))
        rw.s.close()

# ══ determinism: no sleeping, no environment-triggered crash (AC-10.12) ═══════════════════════
for name in ("forgerun-crash.test.py", "forgerun-concurrency.test.py", "forgerun_driver.py", "forgerun_testlib.py"):
    p = os.path.join(HERE, name)
    if os.path.exists(p):
        C.check("%s: no time.sleep and no sleep import" % name,
                re.findall(r"\btime\s*\.\s*sleep\s*\(|from\s+time\s+import[^\n]*\bsleep\b",
                           open(p, encoding="utf-8").read()), [])
PKG = os.path.join(T.SCRIPTS, "forgerun")
pkg_src = {n: open(os.path.join(PKG, n), encoding="utf-8").read() for n in sorted(os.listdir(PKG)) if n.endswith(".py")}
C.check("the package never installs a crash hook (only a driver process does)",
        sorted(n for n, t in pkg_src.items() if n != "hooks.py" and re.search(r"hooks\s*\.\s*install\s*\(", t)), [])
C.check("hooks.py consults nothing: no environment, no file, no argument vector, no exit",
        [w_ for w_ in ("environ", "getenv", "argv", "open(", "_exit", "sys.exit", "import os", "import sys")
         if w_ in pkg_src["hooks.py"]], [])
C.check("the only environment access in the package builds the git subprocess's environment",
        {n: [ln.strip() for ln in t.splitlines() if "os.environ" in ln or "getenv" in ln]
         for n, t in pkg_src.items() if "os.environ" in t or "getenv" in t},
        {"location.py": ["env = {k: v for k, v in os.environ.items() if k not in _LOCATION_ENV}"]})
points = sorted({m for t in pkg_src.values() for m in re.findall(r'hooks\.point\("([a-z_]+)"\)', t)})
C.true("the named points cover dispatch, handoff, mid-txn, migration, export and recovery",
       {"after_claim_commit", "after_complete_commit", "mid_txn_after_state", "mid_txn_after_event",
        "mid_migration", "mid_export_before_rename", "recovery_before_record", "recovery_in_record",
        "recovery_after_task_step", "fallback_before_database"} <= set(points))

# a child with every conceivable environment trigger set runs the whole flow without crashing
env = dict(os.environ)
for pt in points + ["after_effect_before_confirm", "after_intent_before_effect"]:
    for key in (pt, pt.upper(), "FORGERUN_CRASH_" + pt.upper(), "FORGERUN_" + pt.upper(),
                "WELLFORGE_CRASH_" + pt.upper(), "CRASH_AT_" + pt.upper()):
        env[key] = "1"
env.update({"FORGERUN_CRASH": ",".join(points), "FORGERUN_CRASH_POINT": points[0], "CRASH_POINT": points[0],
            "FORGERUN_HOOK": points[0], "WELLFORGE_CRASH": "1", "FORGERUN_FAIL": "all", "PYTHONFAULTHANDLER": "1"})
ow = World("env")
orun = ow.run()
otask = ow.task(orun, "t")
ow.s.close()
spec = ow.spec([call("claim", request_id="env-claim", task_id=otask, holder="w", duration_s=60),
                call("recover", request_id="env-recover", probe={}, verifier="file"),
                call("export_jsonl", run_id=orun, path=os.path.join(ow.dir, "env.jsonl")),
                call("info")])
p = subprocess.run([sys.executable, os.path.join(HERE, "forgerun_driver.py"), "run", json.dumps(spec)],
                   capture_output=True, text=True, env=env)
parsed = D.parse(p.stdout)
C.check("every crash-looking environment variable set: the flow still runs to the end (exit 0)",
        (p.returncode, parsed is not None and all("ok" in r for r in parsed["results"])), (0, True))
fresh = subprocess.run([sys.executable, "-c", "from forgerun import hooks; print(sorted(hooks._installed))"],
                       capture_output=True, text=True, env=dict(env, PYTHONPATH=T.SCRIPTS))
C.check("a fresh interpreter with those variables has no hook installed", fresh.stdout.strip(), "[]")
C.check("the registry is empty in this (suite) process too: only a driver installs a hook",
        hooks._installed, {})
ow.s = Store.open(ow.repo, clock=ow.clock)
C.check("the env-run's flow really happened (claimed, exported)", (
    ow.q("SELECT state FROM tasks WHERE task_id = ?", otask), os.path.exists(os.path.join(ow.dir, "env.jsonl"))),
    ([("claimed",)], True))
ow.s.close()

T.cleanup(ROOT)
C.done()
