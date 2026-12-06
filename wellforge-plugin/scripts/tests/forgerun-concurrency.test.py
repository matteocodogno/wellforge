#!/usr/bin/env python3
"""forgerun concurrency suite: real processes against one store (AC-1.4, AC-4.4, AC-10.5, AC-10.6,
AC-10.10, AC-10.12).

Processes are released together by a file barrier (a FIFO: every waiter blocks in the kernel and
wakes on one byte, so there is no sleeping and no polling). Time is a FileClock shared with the
children and moved only by the test. Outcomes are what the store's constraints allow, not what
the scheduler happens to do, so the checks hold however the processes interleave.

  8 claimers, one task            exactly one lease, seven refused               (AC-10.5)
  8 creators, one second          eight distinct, well-formed run ids            (AC-1.4)
  1 request id from 8 creators    one run: the request is idempotent across processes
  a live worker, lease expired    refused on renew, effect confirmation and
                                  completion once ownership changed              (AC-4.4, AC-10.6)
  export while others write       a consistent prefix of the journal, replayable (AC-10.10)
  concurrent openers of an old    migrate once: asserted in forgerun-migrations.test.py (T1)

Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-concurrency.test.py
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402
import forgerun_driver as D  # noqa: E402

T.need_supported_sqlite()
from forgerun import Store, replay  # noqa: E402

C = T.Checker("forgerun-concurrency")
ROOT = T.make_tmp()
T0 = "2026-12-06T10:00:00.000000Z"
N = 8
with open(T.PLAN_FILE, "rb") as _f:
    PLAN = _f.read()
_n = [0]


class World:
    def __init__(self, name):
        _n[0] += 1
        self.name = "%s-%d" % (name, _n[0])
        self.repo = T.make_repo(ROOT, self.name)
        self.cf = os.path.join(ROOT, self.name + ".clock")
        self.fifo = os.path.join(ROOT, self.name + ".fifo")
        self.clock = D.file_clock(self.cf, T0)
        self.s = Store.open(self.repo, clock=self.clock)
        self.k = 0

    def rid(self):
        self.k += 1
        return "%s-%d" % (self.name, self.k)

    def spec(self, calls, **more):
        return dict({"start": self.repo, "clock_file": self.cf, "calls": calls}, **more)

    def run(self):
        return self.s.create_run(request_id=self.rid(), feature="009-conc", command="implement",
                                 plan_bytes=PLAN)["run_id"]

    def task(self, run_id, ref):
        return self.s.add_task(request_id=self.rid(), run_id=run_id, ref=ref, ref_kind="task")["task_id"]

    def q(self, sql, *args):
        return self.s._conn.execute(sql, args).fetchall()

    def snap(self):
        return T.snapshot(self.s._conn)

    def consistent(self):
        rep = self.s.replay()
        return (rep["identical"], rep["problems"])


def call(method, **kwargs):
    return {"method": method, "kwargs": kwargs}


def ok(outs):
    """Every child ran to the end and printed its results."""
    return all(rc == 0 and out is not None for rc, out, _ in outs)


# ══ eight claimers, one task, one lease (AC-10.5) ═════════════════════════════════════════════
for round_ in range(3):  # three tasks, three races: no run depends on one lucky ordering
    w = World("claim")
    run_id = w.run()
    tid = w.task(run_id, "contended")
    outs = D.run_barrier([w.spec([call("claim", request_id="claim-%d" % i, task_id=tid,
                                       holder="worker-%d" % i, duration_s=300)]) for i in range(N)], w.fifo)
    C.check("claim race %d: all %d processes ran to the end" % (round_, N), ok(outs), True)
    results = [out["results"][0] for _, out, _ in outs]
    winners = [i for i, r in enumerate(results) if "ok" in r]
    C.check("claim race %d: exactly one process holds a lease" % round_, len(winners), 1)
    C.check("claim race %d: the other %d are refused (invalid_transition, a live lease)" % (round_, N - 1),
            sorted(r.get("error") for r in results if "ok" not in r), ["invalid_transition"] * (N - 1))
    row = w.q("SELECT state, lease_holder, lease_token, fence_counter FROM tasks WHERE task_id = ?", tid)[0]
    C.check("claim race %d: the store names the winner, token 1" % round_, tuple(row),
            ("claimed", "worker-%d" % winners[0], 1, 1))
    C.check("claim race %d: one attempt, one claim event, nothing from the losers" % round_,
            (w.q("SELECT COUNT(*) FROM attempts WHERE task_id = ?", tid)[0][0],
             w.q("SELECT COUNT(*) FROM journal WHERE type = 'task.claimed'")[0][0],
             w.q("SELECT COUNT(*) FROM requests WHERE operation = 'claim'")[0][0]), (1, 1, 1))
    C.check("claim race %d: the winner's recorded result is the one the store holds" % round_,
            results[winners[0]]["ok"]["attempt_id"], w.q("SELECT attempt_id FROM attempts")[0][0])
    C.check("claim race %d: state and journal agree" % round_, w.consistent(), (True, []))
    w.s.close()

# ══ eight creators in the same second: distinct ids (AC-1.4) ══════════════════════════════════
w = World("create")
outs = D.run_barrier([w.spec([call("create_run", request_id="create-%d" % i, feature="009-conc",
                                   command="implement", plan_path=T.PLAN_FILE)]) for i in range(N)], w.fifo)
C.check("create race: all processes ran to the end", ok(outs), True)
ids = [out["results"][0]["ok"]["run_id"] for _, out, _ in outs]
C.check("create race: eight distinct run ids", len(set(ids)), N)
shape = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}Z)-implement-009-conc-[0-9a-f]{8}$")
C.check("create race: each is <UTC ts>-<command>-<feature>-<random>", [bool(shape.match(i)) for i in ids],
        [True] * N)
C.check("create race: all in the same second (the shared clock never moved)",
        {shape.match(i).group(1) for i in ids}, {"2026-12-06T10-00-00Z"})
C.check("create race: eight run rows, eight run.created events",
        (w.q("SELECT COUNT(*) FROM runs")[0][0], w.q("SELECT COUNT(*) FROM journal WHERE type = 'run.created'")[0][0]),
        (N, N))
C.check("create race: one stored plan, however many runs", w.q("SELECT COUNT(*) FROM plans")[0][0], 1)
C.check("create race: state and journal agree", w.consistent(), (True, []))
w.s.close()

w = World("create-same")
outs = D.run_barrier([w.spec([call("create_run", request_id="the-one", feature="009-conc",
                                   command="implement", plan_path=T.PLAN_FILE)]) for _ in range(N)], w.fifo)
same = {out["results"][0]["ok"]["run_id"] for _, out, _ in outs}
C.check("create race, one request id: every process gets the same run", (ok(outs), len(same)), (True, 1))
C.check("create race, one request id: exactly one run was created",
        (w.q("SELECT COUNT(*) FROM runs")[0][0], w.q("SELECT run_id FROM runs")[0][0] in same), (1, True))
w.s.close()

# ══ a live worker whose lease expired is refused once ownership changed (AC-4.4, AC-10.6) ═════
w = World("stale")
run_id = w.run()
tid = w.task(run_id, "t1")
c1 = w.s.claim(request_id=w.rid(), task_id=tid, holder="worker-1", duration_s=60)
w.s.bind_execution(request_id=w.rid(), task_id=tid, holder="worker-1", token=c1["token"],
                   execution_id="exec-w1", session_id="sess-w1")
w.s.record_effect_intent(request_id=w.rid(), task_id=tid, holder="worker-1", token=c1["token"],
                         effect_id="eff-w1", kind="commit", intent={"m": 1}, verification={"id": 1})
key = {"task_id": tid, "holder": "worker-1", "token": c1["token"]}
worker = D.spawn_run(w.spec([
    call("signal", label="holding"), call("wait_stdin"),
    call("renew", request_id="late-renew", **key),
    call("confirm_effect", request_id="late-confirm", effect_id="eff-w1", outcome="done",
         evidence={"late": True}, **key),
    call("complete", request_id="late-complete", outcome="succeeded", **key)]), stdin=True)
C.check("stale worker: the worker holds its lease and is alive", D.stages(worker)[0], "holding")
w.clock.advance(61)  # the lease expires while the worker process is alive
rep = w.s.recover(request_id=w.rid(), session_probe=D.table_probe({"exec-w1": "active"}),
                  verifier=D.inconclusive_verifier)
C.check("stale worker: recovery finds the live execution unresolved (recovery_required)",
        (rep["tasks"][0]["to"], rep["tasks"][0]["reason"]), ("recovery_required", "execution_unresolved"))
C.raises("stale worker: a person cannot make a recovery_required task ready (only recover can)",
         "invalid_transition",
         lambda: w.s.resolve(request_id=w.rid(), task_id=tid, decision="ready", resolved_by="operator",
                             effects={"eff-w1": "not_done"}))
# the session has ended by now: reconciliation (not a person) resolves the attempt and the effect
rep = w.s.recover(request_id=w.rid(), session_probe=D.table_probe({"exec-w1": "ended"}),
                  verifier=lambda e: ("not_done", {"checked": "by the verifier"}))
C.check("stale worker: the next pass finds the session ended and the effect not done -> ready",
        (rep["tasks"][0]["to"], w.q("SELECT state FROM effects WHERE effect_id = 'eff-w1'")),
        ("ready", [("not_done",)]))
takeover = D.run(w.spec([call("claim", request_id="takeover", task_id=tid, holder="worker-2",
                              duration_s=300)]))
C.check("stale worker: a second live process takes the task over (token 2)",
        (takeover[0], takeover[1]["results"][0]["ok"]["token"]), (0, 2))
frozen = w.snap()
worker.stdin.write("go\n")
worker.stdin.flush()
out, err = worker.communicate()
res = D.parse(out)["results"]
late = res[2:]
C.check("stale worker: its heartbeat, effect confirmation and completion are each refused (stale_lease)",
        [r.get("error") for r in late], ["stale_lease"] * 3)
C.check("stale worker: each refusal names the task and the refused operation, not the new owner",
        [(r["detail"], ) for r in late],
        [({"task_id": tid, "operation": o},) for o in ("renew", "confirm_effect", "complete")])
C.check("stale worker: nothing it did changed the store", w.snap() == frozen, True)
now = w.q("SELECT state, lease_holder, lease_token FROM tasks WHERE task_id = ?", tid)[0]
C.check("stale worker: the new owner's lease is intact", tuple(now), ("claimed", "worker-2", 2))
C.check("stale worker: the late confirmation did not touch the effect",
        w.q("SELECT state FROM effects WHERE effect_id = 'eff-w1'"), [("not_done",)])
C.check("stale worker: state and journal agree", w.consistent(), (True, []))

# the lease expired, but nobody took over: the old holder's renewal is refused and the task parks
tid2 = w.task(run_id, "t2")
c2 = w.s.claim(request_id=w.rid(), task_id=tid2, holder="worker-3", duration_s=60)
key2 = {"task_id": tid2, "holder": "worker-3", "token": c2["token"]}
worker = D.spawn_run(w.spec([call("signal", label="holding"), call("wait_stdin"),
                             call("renew", request_id="late-renew-2", **key2)]), stdin=True)
D.stages(worker)
w.clock.advance(61)
worker.stdin.write("go\n")
worker.stdin.flush()
out, err = worker.communicate()
C.check("expired, not taken over: the live worker's renewal is refused (lease_expired)",
        D.parse(out)["results"][2].get("error"), "lease_expired")
C.check("expired, not taken over: the task is recovery_required (lease_expired), not ready",
        w.q("SELECT state, state_reason FROM tasks WHERE task_id = ?", tid2), [("recovery_required", "lease_expired")])
C.check("expired, not taken over: state and journal agree", w.consistent(), (True, []))
w.s.close()

# ══ export while two other processes write: a consistent prefix of the journal (AC-10.10) ═════
w = World("export")
runs, tasks = [], []
for i in range(3):
    r = w.run()
    t = w.task(r, "t")
    k = w.s.claim(request_id=w.rid(), task_id=t, holder="w%d" % i, duration_s=86400)
    w.s.bind_execution(request_id=w.rid(), task_id=t, holder="w%d" % i, token=k["token"],
                       execution_id="exec-%d" % i, session_id="sess-%d" % i)
    runs.append(r)
conn = w.s._conn
ROUNDS = 100
writers = [T.spawn(["export-writer", w.repo, json.dumps({"n": ROUNDS, "run_id": runs[i],
                                                           "execution_id": "exec-%d" % i, "first_seq": 0})],
                   stdin=True) for i in (1, 2)]
for p in writers:
    assert p.stdout.readline().strip() == "ready"
for p in writers:
    p.stdin.write("go\n")
    p.stdin.flush()
target = os.path.join(ROOT, "live.jsonl")
bad, prefixes, n_exports = [], set(), 0


def records(path):
    with open(path, encoding="utf-8") as f:
        rows = [json.loads(x) for x in f.read().splitlines()]
    return rows, {"journal": [{k: v for k, v in r.items() if k != "record"} for r in rows if r.get("record") == "journal"],
                  "runtime_events": [{k: v for k, v in r.items() if k != "record"}
                                     for r in rows if r.get("record") == "runtime_event"], "plans": None}


while True:
    finished = all(p.poll() is not None for p in writers)  # decided BEFORE exporting
    w.s.export_jsonl(runs[1], target)
    n_exports += 1
    rows, recs = records(target)
    ids = [r["id"] for r in rows if r.get("record") == "journal"]
    last = ids[-1]
    prefixes.add(last)
    want_ids = [r[0] for r in conn.execute("SELECT id FROM journal WHERE run_id = ? AND id <= ? ORDER BY id",
                                           (runs[1], last))]
    got, want = replay.apply(recs), replay.rebuild(conn, runs[1], upto=last)
    if ids != want_ids or got["problems"] or want["problems"] or got["tables"] != want["tables"]:
        bad.append((last, ids == want_ids, got["problems"][:2]))
    if finished:
        break
C.check("export during writes: every export equals the replay of the journal prefix it contains", bad, [])
C.true("export during writes: the export really ran alongside the writers (more than one prefix, %d exports)"
       % n_exports, len(prefixes) > 1)
for p in writers:
    out, err = p.communicate()
    if p.returncode:
        print(err[-600:])
    C.check("export during writes: a writer finished all %d rounds" % ROUNDS,
            (p.returncode, json.loads(out.strip().splitlines()[-1])), (0, {"done": ROUNDS}))
rows, _ = records(target)
C.check("export during writes: the last export holds every runtime event of its run",
        sum(1 for r in rows if r.get("record") == "runtime_event"), ROUNDS)
C.check("export during writes: state and journal agree afterwards", w.consistent(), (True, []))
w.s.close()

# ══ concurrent openers of an old store migrate once (AC-10.9) ═════════════════════════════════
with open(os.path.join(HERE, "forgerun-migrations.test.py"), encoding="utf-8") as f:
    mig = f.read()
C.check("concurrent openers: covered by T1's migrations suite (two processes, fresh and v1->v2, "
        "exactly one migrates)", ("exactly one migrated" in mig, "open-wait" in mig), (True, True))

T.cleanup(ROOT)
C.done()
