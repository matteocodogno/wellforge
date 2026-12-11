#!/usr/bin/env python3
"""forgerun schema v2 against the RELEASED v1 client (WF-008 T2; plan.md section 13, AC-13.6).

The client is the `forgerun` package of the tag `plugin-v2.80.0`, committed under
fixtures/forgerun-v1 (see its SOURCE.md for why it is a fixture and not read from git at test
time) and run as its own process with `python3 -I`, holding ONE connection. The scenario the plan
names: the v1 client opens its store (and exercises the statements it will use again), the store
is migrated to v2 underneath it, v2 opens obligations, and the v1 client - whose connection and
cached prepared statements pre-date the migration - tries to get past them. SQLite re-prepares a
statement whose schema changed, so the triggers apply to it; this suite proves that, per gate.

Triggers are tamper-evident guards for writers that do not know about obligations, not protection
against a principal who may alter the schema (M1).
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-v1client.test.py
"""
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import FakeClock, Store, obligations as OB  # noqa: E402
from forgerun.errors import StoreError  # noqa: E402

C = T.Checker("forgerun-v1client")
ROOT = T.make_tmp()
DIG = T.DIGEST
_n = [0]


def rid(tag="q"):
    _n[0] += 1
    return "%s-%d" % (tag, _n[0])


def refused(reply, rule=None):
    """The v1 client was refused: any error (StoreError or the raw sqlite error), naming `rule`."""
    failed = "error" in reply or "exception" in reply
    return failed and (rule is None or rule in reply.get("message", ""))


def lease_v1(v1, run, name, effect=False):
    t = v1.ok("add_task", request_id=rid(), run_id=run, ref=name, ref_kind="task")["task_id"]
    c = v1.ok("claim", request_id=rid(), task_id=t, holder="w", duration_s=600)
    k = {"task_id": t, "holder": "w", "token": c["token"]}
    v1.ok("bind_execution", request_id=rid(), execution_id="x-" + name, session_id="s-" + name, **k)
    if effect:
        v1.ok("record_effect_intent", request_id=rid(), effect_id="eff-" + name, kind="commit",
              intent={"m": name}, verification={"id": name}, **k)
    return dict(k, attempt_id=c["attempt_id"], execution_id="x-" + name)


def warm(v1, run):
    """Exercise on a sacrificial task every statement shape the checks below reuse, so they are in
    the connection's prepared-statement cache BEFORE the migration."""
    k = lease_v1(v1, run, "warm", effect=True)
    v1.ok("renew", request_id=rid(), **{x: k[x] for x in ("task_id", "holder", "token")})
    kk = {x: k[x] for x in ("task_id", "holder", "token")}
    v1.ok("confirm_effect", request_id=rid(), effect_id="eff-warm", outcome="done", evidence={"ok": 1}, **kk)
    v1.ok("complete", request_id=rid(), outcome="succeeded", **kk)
    v1.ok("record_fact", request_id=rid(), run_id=run, kind="verdict", data={"v": 1})
    v1.ok("recover", request_id=rid(), probe={})


def blocked_world(name, tasks=("a",), effects=(), kinds=None):
    """A v1 store created and warmed by the released client, migrated to v2 by a v2 client, with a
    blocking (`open`) obligation on each task's attempt. Returns the pieces."""
    repo = T.make_repo(ROOT, name)
    v1 = T.V1Client()
    v1.open(repo)
    run = v1.ok("create_run", request_id=rid(), feature="wf008-" + name, command="implement",
                plan_path=T.PLAN_FILE)["run_id"]
    warm(v1, run)
    ks = {t: lease_v1(v1, run, t, effect=t in effects) for t in tasks}
    s = Store.open(repo, clock=FakeClock())  # the migration, under the v1 client's open connection
    assert s.migrated and s.info()["schema_version"] == 3
    obs = {}
    for t, k in ks.items():
        OB.bind_attempt(s, attempt_id=k["attempt_id"], holder="w", token=k["token"], node_id=T.NODE,
                        node_binding_digest=DIG, runtime_id=T.RUNTIME, profile="autonomous")
        obs[t] = OB.open(s, holder="w", token=k["token"], attempt_id=k["attempt_id"],
                         kind=(kinds or {}).get(t, "container"), role="worker", name="res-%s-%s" % (name, t),
                         nonce="n" * 32, runtime_id=T.RUNTIME, daemon_id=T.DAEMON,
                         endpoint=T.ENDPOINT)["obligation_id"]
    return {"repo": repo, "v1": v1, "s": s, "run": run, "k": ks, "ob": obs}


def snap(w):
    c = T.raw_conn(w["s"])
    try:
        return T.v2_snapshot(c)
    finally:
        c.close()


def unchanged_after(w, desc, reply, rule):
    """The v1 operation failed, naming `rule`, and not one row of any table moved."""
    before = w["snap_before"]
    C.check("%s: fails closed (%s)" % (desc, rule), refused(reply, rule), True)
    C.check("%s: no row of any table changed" % desc, snap(w) == before, True)
    w["snap_before"] = snap(w)


# ══ 1. a v1 connection opened before the migration cannot get past a blocking obligation ═════════
w = blocked_world("g", tasks=("a", "c", "b", "e"))
v1, s = w["v1"], w["s"]
w["snap_before"] = snap(w)
ka, kc, kb, ke = (w["k"][x] for x in "acbe")

# G2 - complete (the first thing after the migration: the clock has not moved, the lease is live)
r = v1.call("complete", request_id=rid(), outcome="succeeded", **{x: ka[x] for x in ("task_id", "holder", "token")})
unchanged_after(w, "v1 complete over a blocking obligation", r, "resource_obligation_open/g2_attempt_end")
C.check("the v2 store still replays identically after the refused complete", s.replay()["identical"], True)

# G1 - claim: the task a script put back to pending
c = T.raw_conn(s)
c.execute("UPDATE tasks SET state = 'pending' WHERE task_id = ?", (kc["task_id"],))
c.close()
w["snap_before"] = snap(w)
r = v1.call("claim", request_id=rid(), task_id=kc["task_id"], holder="w2", duration_s=600)
unchanged_after(w, "v1 claim of a task with a blocking obligation", r, "resource_obligation_open/g1_claim_attempt")

# from here on the leases are past: the v1 client's clock moves (it sleeps nowhere)
v1.advance(1000)
# G4 - resolve(ready) from needs_human
c = T.raw_conn(s)
c.execute("UPDATE tasks SET state = 'needs_human', state_reason = 'effect_outcome_unknown' WHERE task_id = ?",
          (kb["task_id"],))
c.close()
w["snap_before"] = snap(w)
r = v1.call("resolve", request_id=rid(), task_id=kb["task_id"], decision="ready", resolved_by="alice", attempt="lost")
unchanged_after(w, "v1 resolve(ready) over a blocking obligation", r, "resource_obligation_open/")
# G2 - an administrative end
c = T.raw_conn(s)
c.execute("UPDATE tasks SET state = 'recovery_required', state_reason = 'lease_expired' WHERE task_id = ?",
          (ke["task_id"],))
c.close()
w["snap_before"] = snap(w)
for decision in ("failed", "cancelled"):
    r = v1.call("resolve", request_id=rid(), task_id=ke["task_id"], decision=decision, resolved_by="alice")
    unchanged_after(w, "v1 administrative end (%s) over a blocking obligation" % decision, r, "resource_obligation_open/")

# G3 - releasing the lease by hand through the v1 client's own connection
r = v1.sql("UPDATE tasks SET lease_holder = NULL WHERE task_id = ?", ke["task_id"])
unchanged_after(w, "a v1 statement releasing the lease of a task with a blocking obligation", r,
                "resource_obligation_open/g3_lease")
v1.close()

# G5 - close_run and resolve(run, closed) over a run whose tasks are all finished but one holds an obligation
for label, op in (("close_run", "close"), ("resolve(run, closed)", "resolve")):
    w5 = blocked_world("g5" + op, tasks=("a",))
    k5, s5 = w5["k"]["a"], w5["s"]
    c = T.raw_conn(s5)
    # a state the schema forbids, built once with the gate dropped in this throwaway store: the task is
    # finished while its obligation still blocks - exactly what G5 must still refuse to close over
    T.without_trigger(c, "g2_task_end", lambda: c.execute(
        "UPDATE tasks SET state = 'succeeded' WHERE task_id = ?", (k5["task_id"],)))
    if op == "resolve":
        c.execute("UPDATE runs SET state = 'recovery_required', state_reason = 'plan_mismatch' WHERE run_id = ?",
                  (w5["run"],))
    c.close()
    w5["snap_before"] = snap(w5)
    w5["v1"].advance(1000)
    if op == "close":
        r = w5["v1"].call("close_run", request_id=rid(), run_id=w5["run"], result="partial")
    else:
        r = w5["v1"].call("resolve", request_id=rid(), run_id=w5["run"], decision="closed", result="partial",
                          resolved_by="alice")
    unchanged_after(w5, "v1 %s over a blocking obligation" % label, r, "resource_obligation_open/g5_close")
    w5["v1"].close()

# G6 and G1/G4 - the v1 recover: it may resolve an attempt, never an obligation, never make a task ready
w6 = blocked_world("rec-effect", tasks=("a",), effects=("a",))
w6["v1"].advance(1000)
before = snap(w6)
r = w6["v1"].call("recover", request_id=rid(), probe={w6["k"]["a"]["execution_id"]: ["ended", {"state": "failed"}]})
C.check("v1 recover over a task with an unresolved effect and an obligation succeeds", "ok" in r, True)
after = snap(w6)
C.check("... it resolved the attempt (an observation about the session, G6)", (
    [a for a in after["attempts"] if a[0] == w6["k"]["a"]["attempt_id"]][0][4]), "abandoned")
C.check("... changed no obligation", after["resource_obligations"], before["resource_obligations"])
C.check("... and made no task ready or claimable", sorted(t[4] for t in after["tasks"] if t[4] in ("ready", "pending")),
        sorted(t[4] for t in before["tasks"] if t[4] in ("ready", "pending")))
C.check("... the task waits for a human, as WF-007 decided", [t[4] for t in after["tasks"]
                                                          if t[0] == w6["k"]["a"]["task_id"]], ["needs_human"])
C.check("... and the v2 store replays identically after it", w6["s"].replay()["identical"], True)
r = w6["v1"].call("claim", request_id=rid(), task_id=w6["k"]["a"]["task_id"], holder="w2", duration_s=600)
C.check("... and the task still cannot be claimed", refused(r), True)
w6["v1"].close()

w7 = blocked_world("rec-plain", tasks=("a",))
w7["v1"].advance(1000)
w7["snap_before"] = snap(w7)
r = w7["v1"].call("recover", request_id=rid(), probe={w7["k"]["a"]["execution_id"]: ["ended", {"state": "failed"}]})
unchanged_after(w7, "v1 recover that would make a task with a blocking obligation ready (G4)", r,
                "resource_obligation_open/g4_ready")
w7["v1"].close()

# ══ the same client, the same connection, operations that touch no obligation ═══════════════════
# a v2 store with no obligation at all: a fresh v1 store migrated under an open v1 connection
repo = T.make_repo(ROOT, "compat2")
v1 = T.V1Client()
v1.open(repo)
run = v1.ok("create_run", request_id=rid(), feature="wf008-compat", command="implement", plan_path=T.PLAN_FILE)["run_id"]
warm(v1, run)
k = lease_v1(v1, run, "live")
kk = {x: k[x] for x in ("task_id", "holder", "token")}
s = Store.open(repo, clock=FakeClock())
C.check("the open v1 connection survives the migration: renew still works", "ok" in v1.call("renew", request_id=rid(), **kk), True)
C.check("... ordinary effects", "ok" in v1.call("record_effect_intent", request_id=rid(), effect_id="eff-late", kind="push",
        intent={"x": 1}, verification={"y": 1}, **kk), True)
C.check("... confirm", "ok" in v1.call("confirm_effect", request_id=rid(), effect_id="eff-late", outcome="done",
        evidence={"e": 1}, **kk), True)
C.check("... facts", "ok" in v1.call("record_fact", request_id=rid(), run_id=run, kind="verdict", data={"v": 2}), True)
C.check("... and a completion with no obligation", "ok" in v1.call("complete", request_id=rid(), outcome="succeeded", **kk), True)
C.check("... close_run", "ok" in v1.call("close_run", request_id=rid(), run_id=run, result="completed"), True)
C.check("everything the v1 client wrote replays identically under v2", s.replay()["identical"], True)
v1.close()
s.close()

# ══ 2. v1 and v2 around the migration, with barriers and no sleeps ══════════════════════════════
repo = T.make_repo(ROOT, "conc")
v1 = T.V1Client()
v1.open(repo)
run = v1.ok("create_run", request_id=rid(), feature="wf008-conc", command="implement", plan_path=T.PLAN_FILE)["run_id"]
k = lease_v1(v1, run, "t1")
kk = {x: k[x] for x in ("task_id", "holder", "token")}
# (a) v1 holds the write lock: the migration waits for it (here: gives up at its shortest busy timeout)
C.check("v1 takes the write lock", "ok" in v1.sql("BEGIN IMMEDIATE"), True)
err = None
try:
    Store.open(repo, busy_timeout_ms=100)
except StoreError as exc:
    err = exc.code
C.check("the migration waits on v1's write lock (busy), and migrates nothing", (err, v1.version()["ok"]), ("busy", 1))
C.check("v1 writes inside its transaction and commits", ("ok" in v1.sql(
    "INSERT INTO meta (key, value) VALUES ('probe', 'v1-wrote-this')"), "ok" in v1.sql("COMMIT")), (True, True))
# (b) a v1 read snapshot stays consistent while v2 migrates
C.check("v1 opens a read snapshot", "ok" in v1.sql("BEGIN"), True)
rows = v1.sql("SELECT COUNT(*) FROM runs")["ok"][0][0]
s = Store.open(repo, clock=FakeClock())
C.check("the migration commits while v1's snapshot is open", s.migrated, True)
C.check("the snapshot still sees schema 1 and no v2 table",
        (v1.version()["ok"], v1.sql("SELECT COUNT(*) FROM sqlite_master WHERE name = 'resource_obligations'")["ok"][0][0],
         v1.sql("SELECT COUNT(*) FROM runs")["ok"][0][0]), (1, 0, rows))
C.check("after the snapshot ends v1 sees the current schema (3)", ("ok" in v1.sql("COMMIT"), v1.version()["ok"],
        v1.sql("SELECT COUNT(*) FROM sqlite_master WHERE name = 'resource_obligations'")["ok"][0][0]), (True, 3, 1))
C.check("v1's own write from (a) survived the migration", v1.sql("SELECT value FROM meta WHERE key = 'probe'")["ok"],
        [["v1-wrote-this"]])
# (c) interleaved write transactions after the migration: v1 and v2 each commit, neither loses a row
OB.bind_attempt(s, attempt_id=k["attempt_id"], holder="w", token=k["token"], node_id=T.NODE, node_binding_digest=DIG,
                runtime_id=T.RUNTIME, profile="autonomous")
ob = OB.open(s, holder="w", token=k["token"], attempt_id=k["attempt_id"], kind="container", role="worker",
             name="res-conc", nonce="n" * 32, runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT)["obligation_id"]
C.check("v1 renews while v2 holds obligations", "ok" in v1.call("renew", request_id=rid(), **kk), True)
C.check("v2 writes between two v1 writes", s.record_fact(request_id=rid(), run_id=run, kind="verdict",
                                                          data={"v": 3})["kind"], "verdict")
C.check("v1 writes after v2's", "ok" in v1.call("record_fact", request_id=rid(), run_id=run, kind="verdict", data={"v": 4}), True)
C.check("both writers' facts are in the journal", s._conn.execute(
    "SELECT COUNT(*) FROM journal WHERE type = 'fact.recorded'").fetchone()[0], 2)
v1.close()

# ══ 3. an interrupted migration leaves the open v1 connection, and v1, fully usable ═════════════
repo = T.make_repo(ROOT, "intr")
v1 = T.V1Client()
v1.open(repo)
run = v1.ok("create_run", request_id=rid(), feature="wf008-intr", command="implement", plan_path=T.PLAN_FILE)["run_id"]
k = lease_v1(v1, run, "t1")
kk = {x: k[x] for x in ("task_id", "holder", "token")}
p = T.spawn(["crash-open", "mid_migration", repo])
out, err = p.communicate()
C.check("the migrating v2 process is killed at mid_migration", p.returncode, 137)
C.check("the store is still v1 and its v1 connection still works",
        (v1.version()["ok"], "ok" in v1.call("renew", request_id=rid(), **kk),
         "ok" in v1.call("record_fact", request_id=rid(), run_id=run, kind="verdict", data={"v": 1})), (1, True, True))
raw = sqlite3.connect(os.path.join(repo, ".git", "wellforge", "run-state", "runstate.sqlite3"))
C.check("no v2 object leaked out of the aborted migration", raw.execute(
    "SELECT COUNT(*) FROM sqlite_master WHERE name IN ('resource_obligations', 'ob_graph', 'g5_close')").fetchone()[0], 0)
raw.close()
s = Store.open(repo, clock=FakeClock())
C.check("the next v2 open migrates and replays", (s.migrated, s.replay()["identical"]), (True, True))
v1.close()

# ══ 4. the released client reopening a v2 store ═════════════════════════════════════════════════
v1 = T.V1Client()
r = v1.open(repo)
C.check("v1 reopening a v2 store is schema_unsupported", r.get("error"), "schema_unsupported")
v1.close()
C.check("... and the store is untouched by it", s.replay()["identical"], True)
s.close()

# ══ 5. replacement paths through the released client's own connection (plan 19 A4, security #12) ══
# INSERT OR REPLACE / REPLACE INTO / UPSERT delete a conflicting row without DELETE triggers unless the
# connection set `recursive_triggers`, which the v1 client does not. Each statement text is executed on the
# v1 connection BEFORE the migration (so it sits in the connection's statement cache, harmlessly: no
# obligation exists yet) and again afterwards: the re-prepared statement must hit the BEFORE INSERT guards.
repo = T.make_repo(ROOT, "replace")
v1 = T.V1Client()
v1.open(repo)
run = v1.ok("create_run", request_id=rid(), feature="wf008-replace", command="implement", plan_path=T.PLAN_FILE)["run_id"]
warm(v1, run)
ka = lease_v1(v1, run, "a")
REPLACEMENTS = (
    ("INSERT OR REPLACE INTO tasks SELECT * FROM tasks WHERE task_id = ?", [ka["task_id"]], "conflict/tasks_no_replace_ob"),
    ("REPLACE INTO tasks SELECT * FROM tasks WHERE task_id = ?", [ka["task_id"]], "conflict/tasks_no_replace_ob"),
    ("INSERT OR REPLACE INTO attempts SELECT * FROM attempts WHERE attempt_id = ?", [ka["attempt_id"]], None),
    ("INSERT OR REPLACE INTO runs SELECT * FROM runs WHERE run_id = ?", [run], "conflict/runs_no_replace_ob"),
    ("INSERT INTO tasks (task_id, run_id, ref, ref_kind, state) VALUES (?, ?, 'a', 'task', 'pending') "
     "ON CONFLICT DO UPDATE SET state = state", ["t-forged", run], "conflict/tasks_no_replace_ob"),
)
for text, args, _ in REPLACEMENTS:
    C.check("before the migration the statement runs on the v1 connection: " + text[:48], "ok" in v1.sql(text, *args), True)
s = Store.open(repo, clock=FakeClock())
OB.bind_attempt(s, attempt_id=ka["attempt_id"], holder="w", token=ka["token"], node_id=T.NODE, node_binding_digest=DIG,
                runtime_id=T.RUNTIME, profile="autonomous")
ob = OB.open(s, holder="w", token=ka["token"], attempt_id=ka["attempt_id"], kind="container", role="worker",
             name="res-replace", nonce="n" * 32, runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT)["obligation_id"]
w = {"s": s}
w["snap_before"] = snap(w)
for text, args, want in REPLACEMENTS:
    unchanged_after(w, "v1 (cached statement) " + text[:52], v1.sql(text, *args), want)
FORGE = ("INSERT OR REPLACE INTO resource_obligations SELECT obligation_id, run_id, task_id, attempt_id, node_id, runtime_id, "
         "daemon_id, endpoint, kind, role, name, nonce, guards, 'ctr-forged', 1, 'released', barrier_ref, revision + 1, "
         "evidence, opened_at, updated_at FROM resource_obligations WHERE obligation_id = ?")
unchanged_after(w, "v1 forging a release of a blocking obligation with INSERT OR REPLACE", v1.sql(FORGE, ob),
                "conflict/ob_no_replace")
r = v1.call("complete", request_id=rid(), outcome="succeeded", **{x: ka[x] for x in ("task_id", "holder", "token")})
unchanged_after(w, "... so the v1 complete is still refused by the gate", r, "resource_obligation_open/g2_attempt_end")
C.check("the store still replays identically", s.replay()["identical"], True)
v1.close()
s.close()

# a plain sqlite3 connection opened before the migration, with a statement cached from the v1 days
repo = T.make_repo(ROOT, "replace-raw")
v1 = T.V1Client()
v1.open(repo)
run = v1.ok("create_run", request_id=rid(), feature="wf008-replace2", command="implement", plan_path=T.PLAN_FILE)["run_id"]
kb = lease_v1(v1, run, "b")
legacy = sqlite3.connect(os.path.join(repo, ".git", "wellforge", "run-state", "runstate.sqlite3"), isolation_level=None)
legacy.execute("PRAGMA recursive_triggers = OFF")
STMT = "INSERT OR REPLACE INTO tasks SELECT * FROM tasks WHERE task_id = ?"
legacy.execute(STMT, (kb["task_id"],))
s = Store.open(repo, clock=FakeClock())
OB.bind_attempt(s, attempt_id=kb["attempt_id"], holder="w", token=kb["token"], node_id=T.NODE, node_binding_digest=DIG,
                runtime_id=T.RUNTIME, profile="autonomous")
OB.open(s, holder="w", token=kb["token"], attempt_id=kb["attempt_id"], kind="container", role="worker",
        name="res-replace-raw", nonce="n" * 32, runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT)
try:
    legacy.execute(STMT, (kb["task_id"],))
    got = "no error"
except sqlite3.DatabaseError as exc:
    got = str(exc)
C.check("a legacy connection opened before the migration, same cached statement text, is refused by the guard",
        got, "conflict/tasks_no_replace_ob")
legacy.close()
v1.close()
s.close()

# ══ 6. r2 N3: replacement paths on the WF-007 v1 tables (journal, runtime_events, requests, executions, effects,
#       meta, historical runs, terminal attempts), through the released client's connection and a raw connection, both
#       opened BEFORE the migration, with recursive_triggers off ═══════════════════════════════════════════════════════
repo = T.make_repo(ROOT, "n3")
v1 = T.V1Client()
v1.open(repo)
pop = T.v1_populate(v1, "n3")
legacy = sqlite3.connect(os.path.join(repo, ".git", "wellforge", "run-state", "runstate.sqlite3"), isolation_level=None)
legacy.execute("PRAGMA recursive_triggers = OFF")
q = lambda sql, *a: legacy.execute(sql, a).fetchall()  # noqa: E731
C.check("recursive_triggers is off on the raw connection", q("PRAGMA recursive_triggers")[0][0], 0)
PLAN = q("SELECT plan_sha256 FROM plans")[0][0]
M1, M2 = [r[0] for r in q("SELECT key FROM meta ORDER BY key LIMIT 2")]
R1, R2 = [r[0] for r in q("SELECT request_id FROM requests ORDER BY rowid LIMIT 2")]
A0, A1 = pop["claims"][0]["attempt_id"], pop["claims"][1]["attempt_id"]
T0 = pop["claims"][0]["task_id"]
X0, X1, E0, E1 = "n3-x0", "n3-x1", "n3-eff0", "n3-eff1"
C.check("the fixture has a terminal attempt, three executions, two effects",
        (q("SELECT state FROM attempts WHERE attempt_id = ?", A0)[0][0], len(q("SELECT 1 FROM executions")),
         len(q("SELECT 1 FROM effects"))), ("succeeded", 3, 2))

SEL = "INSERT OR REPLACE INTO %s SELECT * FROM %s WHERE %s"
UPS = "INSERT INTO %s SELECT * FROM %s WHERE %s ON CONFLICT DO UPDATE SET %s = %s"
# (table, label, sql, args that collide, args that match no row); `hist` is the historical run, imported after the migration
def build_n3(hist):
    N3 = []
    for table, where, col, bad, nop in (
            ("meta", "key = ?", "value", (M1,), ("nope",)),
            ("journal", "id = ?", "type", (1,), (-5,)),
            ("runtime_events", "execution_id = ? AND seq = ?", "fingerprint", (X0, 0), ("nope", 0)),
            ("requests", "request_id = ?", "operation", (R1,), ("nope",)),
            ("executions", "execution_id = ?", "session_id", (X0,), ("nope",)),
            ("effects", "effect_id = ?", "kind", (E0,), ("nope",)),
            ("runs", "run_id = ?", "feature", (hist,), ("nope",)),
            ("attempts", "attempt_id = ?", "state_reason", (A0,), ("nope",))):
        N3.append((table, "INSERT OR REPLACE", SEL % (table, table, where), bad, nop))
        N3.append((table, "UPSERT", UPS % (table, table, where, col, col), bad, nop))
    for table, label, text, bad, nop in (
            ("meta", "key", "UPDATE OR REPLACE meta SET key = ? WHERE key = ?", (M1, M2), ("nope", "nope")),
            ("requests", "request_id", "UPDATE OR REPLACE requests SET request_id = ? WHERE request_id = ?", (R1, R2), ("nope", "nope")),
            ("executions", "execution_id", "UPDATE OR REPLACE executions SET execution_id = ? WHERE execution_id = ?", (X0, X1),
             ("nope", "nope")),
            ("executions", "attempt_id", "UPDATE OR REPLACE executions SET attempt_id = ? WHERE execution_id = ?", (A0, X1),
             ("nope", "nope")),
            ("effects", "effect_id", "UPDATE OR REPLACE effects SET effect_id = ? WHERE effect_id = ?", (E0, E1), ("nope", "nope")),
            ("runs", "run_id", "UPDATE OR REPLACE runs SET run_id = ? WHERE run_id = ?", (hist, pop["run_id"]), ("nope", "nope")),
            ("attempts", "attempt_id", "UPDATE OR REPLACE attempts SET attempt_id = ? WHERE attempt_id = ?", (A0, A1), ("nope", "nope")),
            ("attempts", "task_id, seq", "UPDATE OR REPLACE attempts SET task_id = ? WHERE attempt_id = ?", (T0, A1), ("nope", "nope"))):
        N3.append((table, "UPDATE OR REPLACE (%s)" % label, text, bad, nop))
    return N3


def via_v1(text, args):
    r = v1.sql(text, *args)
    return None if "ok" in r else r.get("message", "?")


def via_legacy(text, args):
    try:
        legacy.execute(text, args)
        return None
    except sqlite3.DatabaseError as exc:
        return str(exc)


for table, label, text, bad, nop in build_n3("nope"):
    for name, run in (("v1", via_v1), ("raw", via_legacy)):
        got = run(text, nop)
        C.check("before the migration %s runs on the %s connection (no row matches)" % (label, name), got, None)
s = Store.open(repo, clock=FakeClock())
assert s.migrated
hist = s.import_trace(os.path.join(HERE, "fixtures", "forgerun", "v2-trace.json"), request_id=rid())["run_id"]
C.check("a historical run exists", q("SELECT kind FROM runs WHERE run_id = ?", hist)[0][0], "historical")
raw = T.raw_conn(s)
before = T.v2_snapshot(raw)
for table, label, text, bad, nop in build_n3(hist):
    for name, run in (("v1", via_v1), ("raw", via_legacy)):
        got = run(text, bad)
        C.check("r2 N3: %s on %s via the %s connection (opened before the migration) is refused as the UNIQUE failure"
                % (label, table, name), (got or "")[:len("UNIQUE constraint failed: " + table + ".")],
                "UNIQUE constraint failed: " + table + ".")
        C.check("  ... and not one row of any table moved", T.v2_snapshot(raw) == before, True)

# what legacy clients legitimately do keeps its result: a plan stored again (`INSERT OR IGNORE`) ignores; a replacement or
# upsert whose key names no row inserts; a plain duplicate fails with SQLite's own text; the store still replays identically
for name, run in (("v1", via_v1), ("raw", via_legacy)):
    got = run("INSERT OR IGNORE INTO plans SELECT plan_sha256, plan_schema, tier, content, 'other-provenance', 'later' "
              "FROM plans WHERE plan_sha256 = ?", (PLAN,))
    C.check("INSERT OR IGNORE of a stored plan (same bytes) still ignores on the %s connection" % name, got, None)
C.check("  the plan row is exactly what it was", raw.execute("SELECT * FROM plans").fetchall(),
        [r for r in before["plans"]])
again = v1.ok("create_run", request_id=rid(), feature="wf008-n3-again", command="implement", plan_path=T.PLAN_FILE)
C.check("the v1 client stores the same plan again (its own INSERT OR IGNORE) and creates the run",
        (again["plan_sha256"] == PLAN, raw.execute("SELECT COUNT(*) FROM plans").fetchone()[0]), (True, 1))
again2 = s.create_run(request_id=rid(), feature="wf008-n3-again2", command="implement", plan_path=T.PLAN_FILE)
C.check("... and so does the v2 client", (again2["plan_sha256"] == PLAN, raw.execute("SELECT COUNT(*) FROM plans").fetchone()[0]),
        (True, 1))
C.check("the store still replays identically (nothing above wrote outside the API)", s.replay()["identical"], True)
C.check("a replacement whose key names no row inserts", via_legacy(
    "INSERT OR REPLACE INTO requests (request_id, operation, fingerprint, result, journal_id) VALUES ('n3-new', 'op', 'fp', '{}', 1)",
    ()), None)
C.check("an upsert whose key names no row inserts", via_v1(
    "INSERT INTO requests (request_id, operation, fingerprint, result, journal_id) VALUES ('n3-new2', 'op', 'fp', '{}', 1) "
    "ON CONFLICT DO UPDATE SET operation = 'x'", ()), None)
C.check("a plain duplicate fails with SQLite's own text (the existing mapping)", via_v1(
    "INSERT INTO requests (request_id, operation, fingerprint, result, journal_id) VALUES (?, 'op', 'fp', '{}', 1)", (R1,)),
    "UNIQUE constraint failed: requests.request_id")
raw.close()
legacy.close()
v1.close()
s.close()

T.cleanup(ROOT)
C.done()
