#!/usr/bin/env python3
"""forgerun store, core operations: create_run, add_task, record_fact, close_run.

Covers AC-1.1, AC-1.3, AC-1.4 (shape; concurrency is the crash/concurrency suite's), AC-2.1,
AC-2.3, AC-3.2, AC-3.5 and the injectable clock. Plans are the repository's real compiled plans.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-store.test.py
"""
import json
import os
import re
import sqlite3
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import hooks, lifecycle, migrations, store as store_mod, Store, FakeClock  # noqa: E402

C = T.Checker("forgerun-store")
ROOT = T.make_tmp()
PKG = os.path.join(T.SCRIPTS, "forgerun")
PLAN_FILE = os.path.join(os.path.dirname(T.SCRIPTS), "config", "workflows", "compiled", "mvp.plan.json")
PLAN_RAW = open(PLAN_FILE, "rb").read()
PLAN = json.loads(PLAN_RAW)
WF = store_mod._workflow()
RUN_ID = re.compile(r"^\d{4}-\d\d-\d\dT\d\d-\d\d-\d\dZ-(?P<cmd>[^-]+)-(?P<feat>.+)-[0-9a-f]{8}$")

repo = T.make_repo(ROOT, "r")
clock = FakeClock("2026-12-06T10:11:12.250000Z")
s = Store.open(repo, clock=clock)
conn = s._conn


def count(table):
    return conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]


def snapshot():
    out = {t: count(t) for t in ("plans", "runs", "tasks", "attempts")}
    # domain events only: `request.recorded` (a request's own record, for replay) is asserted in
    # forgerun-replay.test.py
    out["journal"] = conn.execute("SELECT COUNT(*) FROM journal WHERE type != 'request.recorded'").fetchone()[0]
    return out


def journal(run_id=None):
    q = "SELECT id, at, type, run_id, task_id, request_id, data FROM journal WHERE type != 'request.recorded'"
    rows = conn.execute(q + (" AND run_id = ?" if run_id else "") + " ORDER BY id",
                        (run_id,) if run_id else ()).fetchall()
    return rows


def rehash(plan):
    body = {k: v for k, v in plan.items() if k != "plan_sha256"}
    return dict(plan, plan_sha256=WF.plan_hash(body))


def raw(plan):
    return json.dumps(plan).encode("utf-8")


nreq = [0]


def rid():
    nreq[0] += 1
    return "req-%d" % nreq[0]


def create(**kw):
    args = dict(request_id=rid(), feature="durable-run-state", command="implement",
                plan_path=PLAN_FILE)
    args.update(kw)
    return s.create_run(**args)


# ── AC-1.1: create_run binds a compiled plan, stored by content ─────────────────────
before = snapshot()
r = create()
C.check("create_run returns run_id, plan_sha256, state",
        sorted(r), ["plan_sha256", "run_id", "state"])
C.check("a new run is open", r["state"], "open")
C.check("the bound hash is the plan's recorded hash", r["plan_sha256"], PLAN["plan_sha256"])
stored = s.get_plan(r["plan_sha256"])
C.check("the exact plan bytes are stored", stored, PLAN_RAW)
prow = conn.execute("SELECT plan_schema, tier, provenance, stored_at FROM plans").fetchone()
C.check("plan row: schema and tier", (prow[0], prow[1]), ("workflow-plan/0.1", "mvp"))
C.check("plan provenance names the source and the definition",
        json.loads(prow[2]), {"definition": PLAN["definition"], "source": PLAN_FILE})
C.check("plan stored_at comes from the injected clock", prow[3], "2026-12-06T10:11:12.250000Z")
run = s.get_run(r["run_id"])
C.check("run row: kind, feature, command, plan, state",
        (run["kind"], run["feature"], run["command"], run["plan_sha256"], run["state"]),
        ("native", "durable-run-state", "implement", PLAN["plan_sha256"], "open"))
C.check("run row: repository id and created_at",
        (run["repository_id"], run["created_at"]), (s.repository_id, "2026-12-06T10:11:12.250000Z"))
C.check("run row: worktree defaults to the store's", run["worktree"], s.worktree)
C.check("one plan, one run, two journal events (plan.stored, run.created)",
        {k: v - before[k] for k, v in snapshot().items()},
        {"plans": 1, "runs": 1, "tasks": 0, "attempts": 0, "journal": 2})

# plan bytes form
r2 = create(plan_path=None, plan_bytes=PLAN_RAW, command="orchestrate")
C.check("plan_bytes works the same", r2["plan_sha256"], PLAN["plan_sha256"])
C.check("the same plan is stored once", count("plans"), 1)
C.check("plan.stored is journalled once, run.created per run",
        [t for _, _, t, *_ in journal() if t in ("plan.stored", "run.created")],
        ["plan.stored", "run.created", "run.created"])

# ── AC-1.4: run id shape ─────────────────────────────────────────────────────────────
m = RUN_ID.match(r["run_id"])
C.true("run id is <ts>-<command>-<feature>-<suffix>", m)
C.check("run id timestamp is the injected clock, ':' replaced", r["run_id"][:21], "2026-12-06T10-11-12Z-")
C.true("run id is a safe file name", re.match(r"^[A-Za-z0-9._-]+$", r["run_id"]))
a, b = create(), create()
C.true("two runs in one instant for one feature and command get different ids",
       len({r["run_id"], a["run_id"], b["run_id"]}) == 3)
C.check("...and the same prefix (same ts, command, feature)",
        len({x["run_id"][:-9] for x in (r, a, b)}), 1)
odd = create(feature="Weird feature/with: chars", command="co mmand")
C.true("unsafe characters in feature and command never reach the id",
       re.match(r"^2026-12-06T10-11-12Z-co-mmand-Weird-feature-with-chars-[0-9a-f]{8}$", odd["run_id"]))
C.check("the run row keeps the feature as given", s.get_run(odd["run_id"])["feature"], "Weird feature/with: chars")
for bad in ({"feature": ""}, {"command": "  "}, {"feature": "///"}, {"feature": "x" * 201},
            {"request_id": ""}, {"plan_path": None}, {"plan_bytes": PLAN_RAW}, {"plan_bytes": "text", "plan_path": None}):
    before = snapshot()
    try:
        create(**bad)
        got = "accepted"
    except ValueError:
        got = "ValueError"
    C.check("create_run usage error %s" % list(bad), (got, snapshot()), ("ValueError", before))

# ── AC-1.1: invalid or hash-mismatched plans are plan_invalid, nothing written ──────
tampered = dict(PLAN, tier="spike")  # content changed, recorded hash kept
no_hash = {k: v for k, v in PLAN.items() if k != "plan_sha256"}
bad_schema_ver = rehash(dict(PLAN, plan="workflow-plan/9.9"))
missing_gates = rehash({k: v for k, v in PLAN.items() if k != "gates"})
extra_key = rehash(dict(PLAN, surprise=1))
cases = [
    ("hash mismatch", raw(tampered), "hash_mismatch"),
    ("a wrong recorded hash", raw(dict(PLAN, plan_sha256="0" * 64)), "hash_mismatch"),
    ("no plan_sha256", raw(no_hash), "hash_missing"),
    ("an unsupported plan schema", raw(bad_schema_ver), "unsupported_plan_schema"),
    ("a plan missing a required section (valid hash)", raw(missing_gates), "schema"),
    ("an unknown top-level key (valid hash)", raw(extra_key), "schema"),
    ("not JSON", b"{nope", "not_json"),
    ("not UTF-8", b"\xff\xfe{}", "not_json"),
    ("a JSON array", b"[1,2]", "not_an_object"),
    ("deeply nested JSON", b"[" * 200000 + b"]" * 200000, "not_json"),
    ("an oversized plan", b" " * (WF.MAX_JSON_BYTES + 1), "too_large"),
]
for name, payload, reason in cases:
    before = snapshot()
    e = C.raises("%s -> plan_invalid" % name, "plan_invalid",
                 lambda p=payload: create(plan_path=None, plan_bytes=p))
    C.check("%s: reason" % name, e.detail.get("reason") if e else None, reason)
    C.check("%s: nothing written" % name, snapshot(), before)
before = snapshot()
e = C.raises("a missing plan file -> plan_invalid", "plan_invalid",
             lambda: create(plan_path=os.path.join(ROOT, "nope.plan.json")))
C.check("a missing plan file: reason", e.detail.get("reason") if e else None, "unreadable")
bad_file = os.path.join(ROOT, "bad.plan.json")
open(bad_file, "wb").write(raw(tampered))
C.raises("a hash-mismatched plan file -> plan_invalid", "plan_invalid", lambda: create(plan_path=bad_file))
C.check("refusals wrote nothing", snapshot(), before)
for tier in ("spike", "mvp", "production"):
    p = os.path.join(os.path.dirname(PLAN_FILE), "%s.plan.json" % tier)
    C.check("the real %s plan is accepted" % tier, create(plan_path=p)["state"], "open")

# the hash is workflow.py's own plan_hash, loaded by path - not restated
C.true("workflow.py is loaded by path, not imported by name", store_mod._workflow().__file__ ==
       os.path.join(T.SCRIPTS, "workflow.py"))
orig = WF.plan_hash
try:
    WF.plan_hash = lambda body: "f" * 64
    C.raises("create_run uses workflow.plan_hash (a swapped one rejects a real plan)", "plan_invalid",
             lambda: create())
finally:
    WF.plan_hash = orig
src = open(os.path.join(PKG, "store.py"), encoding="utf-8").read()
C.true("store.py does not restate the hash algorithm", "hashlib" not in src and "sha256" not in
       src.replace("plan_sha256", "").replace("request_sha256", "").replace("scope_sha256", ""))

# no pyyaml needed: a child where importing yaml fails creates a run
child = subprocess.run(
    [sys.executable, "-I", "-c",
     "import sys; sys.modules['yaml'] = None; sys.path.insert(0, %r)\n"
     "from forgerun import Store\n"
     "s = Store.open(%r)\n"
     "r = s.create_run(request_id='r', feature='f', command='c', plan_path=%r)\n"
     "print(r['state'])" % (T.SCRIPTS, repo, PLAN_FILE)],
    capture_output=True, text=True)
C.check("create_run works with yaml unimportable", (child.returncode, child.stdout.strip()), (0, "open"))

# ── AC-1.3: add_task ────────────────────────────────────────────────────────────────
run_id = create()["run_id"]
steps = [x["id"] for x in PLAN["steps"]]
before = snapshot()
t1 = s.add_task(request_id=rid(), run_id=run_id, ref=steps[0], ref_kind="step")
C.check("add_task returns a pending task", (sorted(t1), t1["state"]), (["state", "task_id"], "pending"))
C.check("one task row and one journal event",
        {k: v - before[k] for k, v in snapshot().items()}, {"plans": 0, "runs": 0, "tasks": 1, "attempts": 0, "journal": 1})
trow = s.get_run(run_id)["tasks"][0]
C.check("task row", (trow["ref"], trow["ref_kind"], trow["state"], trow["fence_counter"], trow["lease_holder"]),
        (steps[0], "step", "pending", 0, None))
before = snapshot()
e = C.raises("an unknown step ref is refused", "not_found",
             lambda: s.add_task(request_id=rid(), run_id=run_id, ref="no-such-step", ref_kind="step"))
C.check("the refusal names the step and plan", (e.detail["ref"], e.detail["run_id"]), ("no-such-step", run_id))
C.check("...and nothing is written", snapshot(), before)
t2 = s.add_task(request_id=rid(), run_id=run_id, ref="T1", ref_kind="task")
C.check("a task-kind ref is not checked against the plan", t2["state"], "pending")
C.raises("the same (run, ref) twice is a conflict (database constraint)", "conflict",
         lambda: s.add_task(request_id=rid(), run_id=run_id, ref=steps[0], ref_kind="step"))
C.check("the conflicting add wrote nothing", snapshot()["tasks"], before["tasks"] + 1)
C.raises("an unknown run", "not_found", lambda: s.add_task(request_id=rid(), run_id="nope", ref="a", ref_kind="task"))
for bad in ({"ref_kind": "other"}, {"ref": ""}, {"request_id": None}):
    args = dict(request_id=rid(), run_id=run_id, ref="x", ref_kind="task")
    args.update(bad)
    try:
        s.add_task(**args)
        got = "accepted"
    except ValueError:
        got = "ValueError"
    C.check("add_task usage error %s" % list(bad), got, "ValueError")
other = create()["run_id"]
t3 = s.add_task(request_id=rid(), run_id=other, ref=steps[0], ref_kind="step")
C.true("the same ref in another run is a different task", t3["task_id"] != t1["task_id"])
# the step check uses the run's own stored plan, not the files on disk now
C.check("steps are read from the stored plan", store_mod.plan_step_ids(json.loads(s.get_plan(PLAN["plan_sha256"]))), steps)

# ── AC-3.2 / AC-3.5: close_run ──────────────────────────────────────────────────────
e = C.raises("close_run with a pending task is refused", "invalid_transition",
             lambda: s.close_run(request_id=rid(), run_id=run_id, result="completed"))
C.check("the refusal lists the outstanding tasks",
        sorted(x["ref"] for x in e.detail["open_tasks"]), sorted([steps[0], "T1"]))
C.check("the run is still open", s.get_run(run_id)["state"], "open")
try:
    s.close_run(request_id=rid(), run_id=run_id, result="great")
    got = "accepted"
except ValueError:
    got = "ValueError"
C.check("an unknown result is a usage error", got, "ValueError")
conn.execute("UPDATE tasks SET state = 'succeeded' WHERE run_id = ?", (run_id,))  # claim/complete are T3's
clock.advance(5)
closed = s.close_run(request_id="req-close", run_id=run_id, result="completed")
C.check("close_run result", closed, {"run_id": run_id, "state": "closed", "result": "completed",
                                     "closed_at": "2026-12-06T10:11:17.250000Z"})
run = s.get_run(run_id)
C.check("closed run row", (run["state"], run["result"], run["closed_at"]),
        ("closed", "completed", "2026-12-06T10:11:17.250000Z"))
C.raises("closing twice", "invalid_transition", lambda: s.close_run(request_id=rid(), run_id=run_id, result="partial"))
C.raises("adding a task to a closed run", "invalid_transition",
         lambda: s.add_task(request_id=rid(), run_id=run_id, ref="T9", ref_kind="task"))
C.raises("a fact on a closed run", "invalid_transition",
         lambda: s.record_fact(request_id=rid(), run_id=run_id, kind="verdict", data={"gate": "qe"}))
C.check("a closed run keeps its result", s.get_run(run_id)["result"], "completed")
C.raises("an unknown run", "not_found", lambda: s.close_run(request_id=rid(), run_id="nope", result="partial"))
rec = create()["run_id"]
conn.execute("UPDATE runs SET state = 'recovery_required' WHERE run_id = ?", (rec,))
C.raises("a run in recovery is not closed by close_run", "invalid_transition",
         lambda: s.close_run(request_id=rid(), run_id=rec, result="escalated"))
empty = create()["run_id"]
C.check("an open run with no tasks closes", s.close_run(request_id=rid(), run_id=empty, result="escalated")["result"], "escalated")

# the table drives the behaviour: remove the row, the operation is refused
saved = dict(lifecycle.TRANSITIONS["run"])
try:
    del lifecycle.TRANSITIONS["run"][("open", "closed")]
    spare = create()["run_id"]
    C.raises("close_run follows the transition table", "invalid_transition",
             lambda: s.close_run(request_id=rid(), run_id=spare, result="partial"))
finally:
    lifecycle.TRANSITIONS["run"].clear()
    lifecycle.TRANSITIONS["run"].update(saved)

# ── record_fact ──────────────────────────────────────────────────────────────────────
fr = create()["run_id"]
before = snapshot()
for i, kind in enumerate(lifecycle.FACT_KINDS):
    out = s.record_fact(request_id=rid(), run_id=fr, kind=kind, data={"n": i, "kind": kind})
    C.check("fact %s recorded" % kind, (out["run_id"], out["kind"]), (fr, kind))
C.check("facts are journal events only", {k: v - before[k] for k, v in snapshot().items()},
        {"plans": 0, "runs": 0, "tasks": 0, "attempts": 0, "journal": len(lifecycle.FACT_KINDS)})
facts = [json.loads(d) for _, _, t, _, _, _, d in journal(fr) if t == "fact.recorded"]
C.check("facts keep order and content", [(f["kind"], f["data"]["n"]) for f in facts],
        [(k, i) for i, k in enumerate(lifecycle.FACT_KINDS)])
for name, kind, data, exc in (("an unknown kind", "vibes", {}, ValueError), ("a list", "verdict", [1], ValueError),
                              ("NaN", "verdict", {"x": float("nan")}, ValueError),
                              ("a non-serializable value", "verdict", {"x": object()}, ValueError)):
    try:
        s.record_fact(request_id=rid(), run_id=fr, kind=kind, data=data)
        got = "accepted"
    except exc:
        got = exc.__name__
    C.check("record_fact refuses %s" % name, got, exc.__name__)
C.raises("an oversized fact", "payload_too_large",
         lambda: s.record_fact(request_id=rid(), run_id=fr, kind="agent", data={"blob": "x" * 70000}))
C.raises("a fact for an unknown run", "not_found",
         lambda: s.record_fact(request_id=rid(), run_id="nope", kind="agent", data={}))
C.check("refused facts wrote nothing", snapshot()["journal"], before["journal"] + len(lifecycle.FACT_KINDS))

# ── AC-2.1: state change and journal event commit together ──────────────────────────
ar = create()["run_id"]
s.add_task(request_id=rid(), run_id=ar, ref="T1", ref_kind="task")
s.record_fact(request_id=rid(), run_id=ar, kind="verdict", data={"gate": "qe", "verdict": "PASS"})
conn.execute("UPDATE tasks SET state='succeeded' WHERE run_id=?", (ar,))  # so close_run is the only refusal left
ops = {
    "create_run": lambda: create(feature="atomic"),
    "add_task": lambda: s.add_task(request_id=rid(), run_id=ar, ref="T2", ref_kind="task"),
    "record_fact": lambda: s.record_fact(request_id=rid(), run_id=ar, kind="agent", data={"a": 1}),
    "close_run": lambda: s.close_run(request_id=rid(), run_id=ar, result="completed"),
}
points = {"create_run": ("mid_txn_after_state", "mid_txn_after_event"),
          "add_task": ("mid_txn_after_state", "mid_txn_after_event"),
          "record_fact": ("mid_txn_after_event",),
          "close_run": ("mid_txn_after_state", "mid_txn_after_event")}


class Boom(Exception):
    pass


def fail():
    raise Boom()


for op, pts in points.items():
    for pt in pts:
        before = snapshot()
        states = conn.execute("SELECT run_id, state FROM runs ORDER BY run_id").fetchall()
        hooks.install(pt, fail)
        try:
            ops[op]()
            got = "no crash"
        except Boom:
            got = "crashed"
        finally:
            hooks.clear()
        C.check("%s crashing at %s" % (op, pt), got, "crashed")
        C.check("%s at %s: neither state nor event survived" % (op, pt), snapshot(), before)
        C.check("%s at %s: run states unchanged" % (op, pt),
                conn.execute("SELECT run_id, state FROM runs ORDER BY run_id").fetchall(), states)
C.check("the store works after the injected failures", s.close_run(request_id=rid(), run_id=ar, result="completed")["state"], "closed")

# every state-changing call: its event, in order, with request id, time and canonical data
clock2 = FakeClock("2030-01-02T03:04:05.000000Z")
s2 = Store.open(T.make_repo(ROOT, "r2"), clock=clock2)
c2 = s2._conn
x = s2.create_run(request_id="rq-create", feature="feat", command="cmd", plan_bytes=PLAN_RAW)
clock2.advance(1)
tk = s2.add_task(request_id="rq-task", run_id=x["run_id"], ref=steps[1], ref_kind="step")
clock2.advance(1)
s2.record_fact(request_id="rq-fact", run_id=x["run_id"], kind="verdict", data={"gate": "qe", "verdict": "PASS"})
clock2.advance(1)
c2.execute("UPDATE tasks SET state='cancelled' WHERE task_id=?", (tk["task_id"],))
s2.close_run(request_id="rq-close", run_id=x["run_id"], result="partial")
rows = c2.execute("SELECT at, type, run_id, task_id, request_id, data FROM journal "
                  "WHERE type != 'request.recorded' ORDER BY id").fetchall()
C.check("journal: type, time, request id in order",
        [(a, t, q) for a, t, _, _, q, _ in rows],
        [("2030-01-02T03:04:05.000000Z", "plan.stored", "rq-create"),
         ("2030-01-02T03:04:05.000000Z", "run.created", "rq-create"),
         ("2030-01-02T03:04:06.000000Z", "task.added", "rq-task"),
         ("2030-01-02T03:04:07.000000Z", "fact.recorded", "rq-fact"),
         ("2030-01-02T03:04:08.000000Z", "run.closed", "rq-close")])
C.check("journal events carry the run id", {r[2] for r in rows}, {x["run_id"]})
C.check("the task event carries the task id", rows[2][3], tk["task_id"])
C.true("event data is canonical JSON", all(r[5] == json.dumps(json.loads(r[5]), sort_keys=True, separators=(",", ":"),
                                                              ensure_ascii=False) for r in rows))
created = json.loads(rows[1][5])
C.check("run.created carries what replay needs",
        {k: created[k] for k in ("run_id", "kind", "feature", "command", "plan_sha256", "state", "created_at")},
        {"run_id": x["run_id"], "kind": "native", "feature": "feat", "command": "cmd",
         "plan_sha256": PLAN["plan_sha256"], "state": "open", "created_at": "2030-01-02T03:04:05.000000Z"})
C.check("every timestamp is the injected clock's",
        sorted({s2.get_run(x["run_id"])[k] for k in ("created_at", "closed_at")}),
        ["2030-01-02T03:04:05.000000Z", "2030-01-02T03:04:08.000000Z"])
C.true("no module reads the system clock except clock.py",
       not [n for n in sorted(os.listdir(PKG)) if n.endswith(".py") and n != "clock.py" and
            re.search(r"datetime\.(now|utcnow)|time\.time\(|time\.strftime|time\.gmtime",
                      open(os.path.join(PKG, n), encoding="utf-8").read())])

# ── AC-3.5 / AC-2.3: the database refuses what the application would also refuse ────
tid = s.add_task(request_id=rid(), run_id=create()["run_id"], ref="T1", ref_kind="task")["task_id"]
conn.execute("INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, created_at) "
             "VALUES ('a-run', ?, 1, 1, 'running', '2026-01-01T00:00:00.000000Z')", (tid,))


def sql_error(sql, args=()):
    try:
        conn.execute(sql, args)
        return None
    except sqlite3.IntegrityError as exc:
        return str(exc)


C.check("a non-terminal attempt can advance",
        sql_error("UPDATE attempts SET state='failed', ended_at='2026-01-01T00:01:00.000000Z' WHERE attempt_id='a-run'"), None)
for col, val in (("state", "'succeeded'"), ("state_reason", "'x'"), ("ended_at", "'2027-01-01T00:00:00.000000Z'"),
                 ("fence_token", "9"), ("seq", "7")):
    C.check("a terminal attempt cannot change %s" % col,
            sql_error("UPDATE attempts SET %s = %s WHERE attempt_id='a-run'" % (col, val)), "terminal_immutable")
C.check("a terminal attempt cannot be deleted", sql_error("DELETE FROM attempts WHERE attempt_id='a-run'"), "terminal_immutable")
conn.execute("INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, created_at) "
             "VALUES ('a-live', ?, 2, 2, 'claimed', '2026-01-01T00:00:00.000000Z')", (tid,))
C.check("no attempt is ever deleted, terminal or not", sql_error("DELETE FROM attempts WHERE attempt_id='a-live'"), "terminal_immutable")
C.check("the earlier attempt is still there, unchanged", conn.execute(
    "SELECT state, ended_at FROM attempts WHERE attempt_id='a-run'").fetchone(), ("failed", "2026-01-01T00:01:00.000000Z"))
for n, st in enumerate(sorted(lifecycle.TERMINAL["attempt"])):
    conn.execute("INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, created_at) "
                 "VALUES (?, ?, ?, ?, 'running', 'x')", ("a-" + st, tid, 10 + n, 10 + n))
    conn.execute("UPDATE attempts SET state = ? WHERE attempt_id = ?", (st, "a-" + st))
    C.check("a %s attempt is immutable" % st,
            sql_error("UPDATE attempts SET ended_at = 'later' WHERE attempt_id = ?", ("a-" + st,)), "terminal_immutable")
trig = conn.execute("SELECT sql FROM sqlite_master WHERE name='attempts_terminal_immutable'").fetchone()[0]
C.check("the trigger guards exactly the lifecycle's terminal attempt states",
        set(re.findall(r"'(\w+)'", trig.split("WHEN", 1)[1].split("BEGIN")[0])), set(lifecycle.TERMINAL["attempt"]))
C.check("a stored run's plan binding cannot change (AC-1.2)",
        sql_error("UPDATE runs SET plan_sha256 = ? WHERE run_id = ?", ("0" * 64, run_id)) is not None, True)
conn.execute("INSERT INTO runs (run_id, kind, feature, command, state, result, repository_id, created_at, closed_at, provenance) "
             "VALUES ('hist-1', 'historical', 'f', 'c', 'closed', 'completed', 'r', 't', 't', '{}')")
for name, fn in (("add_task", lambda: s.add_task(request_id=rid(), run_id="hist-1", ref="a", ref_kind="task")),
                 ("record_fact", lambda: s.record_fact(request_id=rid(), run_id="hist-1", kind="agent", data={})),
                 ("close_run", lambda: s.close_run(request_id=rid(), run_id="hist-1", result="completed"))):
    C.raises("%s on a historical run" % name, "historical_readonly", fn)
C.check("v1 schema carries the new trigger in place of a v2 step", (migrations.SCHEMA_VERSION, s.info()["schema_version"]), (3, 3))

# ── request deduplication is the idempotency suite's (forgerun-idempotency.test.py) ──
C.true("each successful mutation here left its request on file", count("requests") > 0)

s.close()
s2.close()
T.cleanup(ROOT)
C.done()
