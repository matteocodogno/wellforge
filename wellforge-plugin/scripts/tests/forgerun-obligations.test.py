#!/usr/bin/env python3
"""forgerun schema v2 - managed-resource obligations (WF-008 T2; plan.md section 7, ADR-ob).

Part 1: the database itself. A plain sqlite3 connection with foreign keys OFF (what a script, a
debugger or the released v1 client's SQL reaches) attempts every violation of plan 7.3 and every
gate G1-G5 (AC-13.2, AC-13.3). The triggers are tamper-evident, not protection against a
principal who may alter the schema (M1): nothing here pretends otherwise.
Later parts: the API and inspector protocol, recovery, replay, exposures.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-obligations.test.py
"""
import itertools
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()

C = T.Checker("forgerun-obligations")
ROOT = T.make_tmp()


def rule(code, name):
    return "%s/%s" % (code, name)


def aborts(desc, raw, sql, args, want):
    """The statement must abort with exactly `want` (code/rule) and change nothing."""
    raw.execute("BEGIN")
    try:
        raw.execute(sql, args)
    except sqlite3.DatabaseError as exc:
        C.check(desc, str(exc), want)
    else:
        C.check(desc, "no error", want)
    finally:
        raw.execute("ROLLBACK")


def aborts_any(desc, raw, sql, args, family):
    """Aborts with some rule of the `family` code (several rules rightly refuse the same statement)."""
    raw.execute("BEGIN")
    try:
        raw.execute(sql, args)
    except sqlite3.DatabaseError as exc:
        C.check(desc, str(exc).split("/")[0], family)
    else:
        C.check(desc, "no error", family)
    finally:
        raw.execute("ROLLBACK")


def passes(desc, raw, sql, args):
    """The statement succeeds (it is rolled back: the world stays as it was)."""
    raw.execute("BEGIN")
    try:
        raw.execute(sql, args)
        C.check(desc, "ok", "ok")
    except sqlite3.DatabaseError as exc:
        C.check(desc, str(exc), "ok")
    finally:
        raw.execute("ROLLBACK")


# ── the v2 schema exists ─────────────────────────────────────────────────────────────────
W = T.World(ROOT, "base")
R = W.raw()
have = {r[0] for r in R.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
C.check("a new store has the five v2 tables", sorted(have & set(T.V2_TABLES)), sorted(T.V2_TABLES))
C.check("a new store is at schema version 2", R.execute("PRAGMA user_version").fetchone()[0], 2)
TRIGGERS = {r[0] for r in R.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}

K = W.lease()  # task running, attempt running
W.raw_binding(K["attempt_id"])
W.raw_retirement()

# ── 7.3 item 2: insert ───────────────────────────────────────────────────────────────────
n = itertools.count(1)


def oid():
    return "o%d" % next(n)


def try_insert(desc, want, k=K, **over):
    i = oid()
    R.execute("BEGIN")
    try:
        T.ob_insert(R, k, i, **over)
        C.check(desc, "ok", want)
    except sqlite3.DatabaseError as exc:
        C.check(desc, str(exc), want)
    finally:
        R.execute("ROLLBACK")


try_insert("a well-formed open obligation inserts", "ok")
try_insert("an insert in any state but open aborts", rule("invalid_transition", "ob_insert_initial"), state="held",
          object_id="x", ever_held=1)
try_insert("an insert with revision other than 0 aborts", rule("invalid_transition", "ob_insert_initial"), revision=1)
try_insert("an insert with an object id aborts", rule("invalid_transition", "ob_insert_initial"), object_id="x")
try_insert("an insert with ever_held set aborts", rule("invalid_transition", "ob_insert_initial"), ever_held=1)
try_insert("an insert with a barrier_ref aborts", rule("invalid_transition", "ob_insert_initial"), barrier_ref="b")
try_insert("an insert needs an attempt binding with the same node",
           rule("invalid_transition", "ob_insert_binding"), node_id="other-node")
try_insert("an insert needs an attempt binding with the same runtime",
           rule("invalid_transition", "ob_insert_binding"), runtime_id="rt-other")
K_unbound = W.lease()
try_insert("an insert without any binding aborts", rule("invalid_transition", "ob_insert_binding"), k=K_unbound)
try_insert("an unknown kind violates the table's CHECK", "CHECK constraint failed: kind IN ('volume','container','network','tombstone','host_process_group')",
           kind="pod")
try_insert("an unknown state is refused (the insert rule fires before the CHECK)",
           rule("invalid_transition", "ob_insert_initial"), state="gone")
try_insert("ever_held other than 0 is refused on insert", rule("invalid_transition", "ob_insert_initial"), ever_held=2)
oi = oid()
T.ob_insert(R, K, oi, kind="volume", name="vol-a")
R.execute("BEGIN")
try:
    T.ob_insert(R, K, oid(), kind="volume", name="vol-a")
    C.check("(runtime, name) is unique for non-tombstones", "ok", "UNIQUE constraint failed")
except sqlite3.IntegrityError as exc:
    C.check("(runtime, name) is unique for non-tombstones", "UNIQUE constraint failed" in str(exc), True)
finally:
    R.execute("ROLLBACK")

# the attempt must be live, in a live task, in an open run
Kx = W.lease()
W.raw_binding(Kx["attempt_id"])
R.execute("UPDATE attempts SET state = 'lost', state_reason = 'session_not_found' WHERE attempt_id = ?",
          (Kx["attempt_id"],))
try_insert("a non-tombstone insert on a finished attempt aborts", rule("invalid_transition", "ob_insert_live"), k=Kx)
Ky = W.lease()
W.raw_binding(Ky["attempt_id"])
R.execute("UPDATE tasks SET state = 'recovery_required', state_reason = 'lease_expired' WHERE task_id = ?",
          (Ky["task_id"],))
try_insert("a non-tombstone insert on a task that is not claimed/running aborts",
           rule("invalid_transition", "ob_insert_live"), k=Ky)
try_insert("an insert whose task does not belong to the attempt aborts",
           rule("invalid_transition", "ob_insert_live"), task_id=Kx["task_id"])
run_b = W.s.create_run(request_id="other-run", feature="wf008b", command="implement", plan_bytes=W.plan)["run_id"]
try_insert("an insert whose run is not the task's run aborts", rule("invalid_transition", "ob_insert_live"), run_id=run_b)

W2 = T.World(ROOT, "closedrun")
K2 = W2.lease()
W2.raw_binding(K2["attempt_id"])
R2 = W2.raw()
R2.execute("UPDATE runs SET state = 'recovery_required', state_reason = 'plan_mismatch' WHERE run_id = ?", (W2.run_id,))
R2.execute("BEGIN")
try:
    T.ob_insert(R2, K2, "z1")
    C.check("a non-tombstone insert in a run that is not open aborts", "ok", rule("invalid_transition", "ob_insert_live"))
except sqlite3.DatabaseError as exc:
    C.check("a non-tombstone insert in a run that is not open aborts", str(exc), rule("invalid_transition", "ob_insert_live"))
finally:
    R2.execute("ROLLBACK")

# a sealed attempt takes no non-tombstone obligation; a tombstone needs the seal and its guard
Ks = W.lease()
W.raw_binding(Ks["attempt_id"])
guard = oid()
T.ob_insert(R, Ks, guard, kind="container", name="c-guarded")
try_insert("a tombstone on an unsealed attempt aborts", rule("invalid_transition", "ob_insert_tombstone"), k=Ks,
           kind="tombstone", guards=guard, name="tomb-1")
W.raw_seal(Ks["attempt_id"])
try_insert("a non-tombstone insert on a sealed attempt is attempt_sealed", rule("attempt_sealed", "ob_insert_sealed"), k=Ks)
try_insert("a tombstone on a sealed attempt inserts", "ok", k=Ks, kind="tombstone", guards=guard, name="tomb-1")
try_insert("a tombstone without a guard aborts", rule("invalid_transition", "ob_insert_tombstone"), k=Ks,
           kind="tombstone", guards=None, name="tomb-2")
try_insert("a tombstone whose guard is another attempt's obligation aborts",
           rule("invalid_transition", "ob_insert_tombstone"), k=Ks, kind="tombstone", guards=oi, name="tomb-3")
try_insert("a tombstone whose guard does not exist aborts",
           rule("invalid_transition", "ob_insert_tombstone"), k=Ks, kind="tombstone", guards="nope", name="tomb-4")
T.ob_insert(R, Ks, "tomb-ok", kind="tombstone", guards=guard, name="tomb-ok")
R.execute("BEGIN")
try:
    T.ob_insert(R, Ks, oid(), kind="tombstone", guards=guard, name="tomb-dup")
    C.check("a guard has at most one tombstone", "ok", "UNIQUE constraint failed")
except sqlite3.IntegrityError as exc:
    C.check("a guard has at most one tombstone", "UNIQUE constraint failed" in str(exc), True)
finally:
    R.execute("ROLLBACK")


# ── 7.2 / 7.3 item 1: the transition table, every pair ───────────────────────────────────
STATES = ("open", "held", "unknown", "quarantined", "released", "never_created", "retired")
ALLOWED = {
    ("open", "held"), ("open", "unknown"), ("open", "quarantined"), ("open", "released"),
    ("open", "never_created"), ("open", "retired"),
    ("held", "unknown"), ("held", "released"), ("held", "retired"),
    ("unknown", "held"), ("unknown", "quarantined"), ("unknown", "released"),
    ("unknown", "never_created"), ("unknown", "retired"),
    ("quarantined", "unknown"), ("quarantined", "released"), ("quarantined", "never_created"),
    ("quarantined", "retired"),
}
UPD = ("UPDATE resource_obligations SET state = ?, revision = revision + 1, object_id = ?, ever_held = ?, "
       "barrier_ref = ? WHERE obligation_id = ?")


def row_of(i):
    return R.execute("SELECT state, object_id, ever_held, barrier_ref, kind FROM resource_obligations "
                     "WHERE obligation_id = ?", (i,)).fetchone()


def go(i, to):
    """The legal update to `to` carrying everything the target's rules need."""
    state, obj, held, bar, kind = row_of(i)
    if to == "held":
        obj, held = obj or "obj-" + i, 1
    elif to == "released":
        obj, held = obj or "obj-" + i, 1
    elif to == "never_created" and kind == "volume":
        bar = "barrier-1"
    R.execute(UPD, (to, obj, held, bar, i))


PATHS = {"open": [], "held": ["held"], "unknown": ["unknown"], "quarantined": ["quarantined"],
         "released": ["held", "released"], "never_created": ["never_created"], "retired": ["retired"]}


def fresh(state, kind="volume"):
    i = oid()
    T.ob_insert(R, K, i, kind=kind)
    for step in PATHS[state]:
        go(i, step)
    assert row_of(i)[0] == state, (state, row_of(i))
    return i


bad_family = 0
for frm, to in itertools.product(STATES, STATES):
    i = fresh(frm)
    state, obj, held, bar, kind = row_of(i)
    if to == "held":
        obj, held = obj or "obj-" + i, 1
    elif to == "released":
        obj, held = obj or "obj-" + i, 1
    elif to == "never_created":
        bar = "barrier-1"
    args = (to, obj, held, bar, i)
    if (frm, to) in ALLOWED:
        passes("%s -> %s is a row of the table" % (frm, to), R, UPD, args)
    else:
        # the target's other rules are satisfied (barrier, object id, ...), so the pair is the reason
        # whenever the aux columns are consistent with it; either way the statement aborts
        aborts_any("%s -> %s is not in the table: aborted" % (frm, to), R, UPD, args, "invalid_transition")
        if frm == to or to == "open" or (frm in ("released", "never_created", "retired")
                                         and to in ("held", "unknown", "released", "retired")):
            aborts("%s -> %s is refused by the graph rule itself" % (frm, to), R, UPD, args,
                   rule("invalid_transition", "ob_graph"))

# ── the other rules of 7.3 item 1, each alone ────────────────────────────────────────────
def upd_ok(i, **cols):
    """UPDATE `cols` + revision+1 (so the revision rule is satisfied)."""
    sets = ", ".join("%s = ?" % c for c in cols) + (", " if cols else "") + "revision = revision + 1"
    return "UPDATE resource_obligations SET %s WHERE obligation_id = ?" % sets, list(cols.values()) + [i]


i = fresh("open", "container")
aborts("a transition that does not add 1 to the revision aborts", R,
       "UPDATE resource_obligations SET state = 'unknown', revision = revision + 2 WHERE obligation_id = ?", (i,),
       rule("invalid_transition", "ob_revision"))
aborts("a transition that keeps the revision aborts", R,
       "UPDATE resource_obligations SET state = 'unknown' WHERE obligation_id = ?", (i,),
       rule("invalid_transition", "ob_revision"))
for col, val in (("obligation_id", "other"), ("run_id", "r"), ("task_id", "t"), ("attempt_id", "a"),
                 ("node_id", "n2"), ("runtime_id", "rt-2"), ("daemon_id", "dm-2"), ("endpoint", "unix:///x"),
                 ("kind", "volume"), ("role", "helper"), ("name", "renamed"), ("nonce", "n2"),
                 ("guards", oi), ("opened_at", "2027-01-01T00:00:00.000000Z")):
    sql, args = upd_ok(i, state="unknown", **{col: val})
    aborts("%s is immutable" % col, R, sql, args, rule("invalid_transition", "ob_identity"))

# object_id: only NULL -> value, towards held or released(ever_held=1); never changed
sql, args = upd_ok(i, state="unknown", object_id="x", ever_held=1)
aborts("object_id set while moving to unknown aborts", R, sql, args, rule("invalid_transition", "ob_object_id"))
h = fresh("held", "container")
sql, args = upd_ok(h, state="unknown", object_id="changed")
aborts("a recorded object_id is never changed", R, sql, args, rule("invalid_transition", "ob_object_id"))
sql, args = upd_ok(h, state="released", object_id="changed", ever_held=1)
aborts("a recorded object_id is not replaced on the way to released either", R, sql, args,
       rule("invalid_transition", "ob_object_id"))
sql, args = upd_ok(h, state="unknown", object_id=None)
aborts("a recorded object_id is never cleared", R, sql, args, rule("invalid_transition", "ob_object_id"))
sql, args = upd_ok(i, state="held", object_id="obj", ever_held=1)
passes("object_id NULL -> value is allowed towards held", R, sql, args)
sql, args = upd_ok(i, state="released", object_id="obj", ever_held=1)
passes("object_id NULL -> value is allowed towards released with ever_held 1 (crash after a 201)", R, sql, args)

# ever_held: never decreases; 1 whenever object_id is set; held implies 1
sql, args = upd_ok(h, state="unknown", ever_held=0)
aborts_any("ever_held never decreases (with an object id it is also refused by the id rule)", R, sql, args,
           "invalid_transition")
hn = fresh("open", "container")
R.execute(*upd_ok(hn, state="held", ever_held=1))  # held, observed without an id: ever_held 1, object_id NULL
sql, args = upd_ok(hn, state="unknown", ever_held=0)
aborts("ever_held never decreases (alone: no object id to blame)", R, sql, args, rule("invalid_transition", "ob_ever_held"))
sql, args = upd_ok(i, state="held", object_id="obj", ever_held=0)
aborts_any("object_id with ever_held 0 aborts (also refused by the held rule)", R, sql, args, "invalid_transition")
sql, args = upd_ok(i, state="held", ever_held=0)
aborts("held with ever_held 0 aborts", R, sql, args, rule("invalid_transition", "ob_held_ever_held"))

# released needs an object id
sql, args = upd_ok(i, state="released", ever_held=1)
aborts("released without an object id aborts", R, sql, args, rule("invalid_transition", "ob_released_object"))
# never_created / quarantined only for something never held
u1 = fresh("held", "volume")
go(u1, "unknown")
sql, args = upd_ok(u1, state="never_created", barrier_ref="b")
aborts("never_created after held aborts (ever_held = 1)", R, sql, args, rule("invalid_transition", "ob_never_created"))
sql, args = upd_ok(u1, state="quarantined")
aborts("quarantined after held aborts (ever_held = 1)", R, sql, args, rule("invalid_transition", "ob_quarantined"))
c0 = fresh("open", "container")
sql, args = upd_ok(c0, state="quarantined")
aborts("quarantined needs a volume", R, sql, args, rule("invalid_transition", "ob_quarantined"))
sql, args = upd_ok(c0, state="never_created")
passes("a container goes open -> never_created without a barrier", R, sql, args)
for frm in ("open", "unknown", "quarantined"):
    v = fresh(frm, "volume")
    sql, args = upd_ok(v, state="never_created")
    aborts("a volume %s -> never_created without barrier_ref aborts" % frm, R, sql, args,
           rule("invalid_transition", "ob_never_created_barrier"))
    sql, args = upd_ok(v, state="never_created", barrier_ref="barrier-1")
    passes("a volume %s -> never_created with barrier_ref passes" % frm, R, sql, args)
# barrier_ref is set only by the move to never_created / released, never changed after
v = fresh("open", "volume")
sql, args = upd_ok(v, state="unknown", barrier_ref="b1")
aborts("barrier_ref set on a move to unknown aborts", R, sql, args, rule("invalid_transition", "ob_barrier_target"))
sql, args = upd_ok(v, state="never_created", barrier_ref="b1")
passes("barrier_ref set on the move to never_created passes", R, sql, args)

# retired needs a retirement row for the obligation's runtime
Kr = W.lease()
W.raw_binding(Kr["attempt_id"], runtime="rt-2")
T.ob_insert(R, Kr, "nor", runtime_id="rt-2")
sql, args = upd_ok("nor", state="retired")
aborts("retired without a runtime_retirements row aborts", R, sql, args, rule("invalid_transition", "ob_retired"))
R.execute("INSERT INTO runtime_retirements (runtime_id, retirement_id, evidence_class, authorized_by, record, at) "
          "VALUES ('rt-2', 'ret-2', 'attested_loss', 'admin', '{}', 'now')")
passes("retired with the row passes", R, sql, args)

# a tombstone is released only with a barrier
t = "tomb-ok"
sql, args = upd_ok(t, state="held", object_id="tomb-container", ever_held=1)
R.execute(sql, args)
sql, args = upd_ok(t, state="released")
aborts("a tombstone released without barrier_ref aborts", R, sql, args, rule("invalid_transition", "ob_tombstone_release"))
sql, args = upd_ok(t, state="released", barrier_ref="barrier-9")
passes("a tombstone released with barrier_ref passes", R, sql, args)

# ── insert-only tables and deletes (7.3 items 3 and 5) ──────────────────────────────────
for table, key, kv in (("resource_obligations", "obligation_id", oi), ("attempt_bindings", "attempt_id", K["attempt_id"]),
                       ("attempt_seals", "attempt_id", Ks["attempt_id"]), ("runtime_retirements", "runtime_id", "rt-1"),):
    aborts_any("DELETE FROM %s aborts" % table, R, "DELETE FROM %s WHERE %s = ?" % (table, key), (kv,),
               "invalid_transition")
for table, key, kv, col in (("attempt_bindings", "attempt_id", K["attempt_id"], "profile"),
                            ("attempt_seals", "attempt_id", Ks["attempt_id"], "sealed_by"),
                            ("runtime_retirements", "runtime_id", "rt-1", "authorized_by")):
    aborts_any("UPDATE %s aborts (insert-only)" % table, R,
               "UPDATE %s SET %s = 'x' WHERE %s = ?" % (table, col, key), (kv,), "invalid_transition")
R.execute("INSERT INTO credential_exposures (exposure_id, attempt_id, worker_obligation_id, grant_name, source_kind, "
          "declared_lifetime, declared_revocation, scope_note, profile, recorded_at) "
          "VALUES ('e1', ?, 'o1', 'ANTHROPIC_API_KEY', 'env', 'static', 'manual', 'repo read', 'autonomous', 'now')",
          (K["attempt_id"],))
aborts_any("UPDATE credential_exposures aborts (insert-only)", R,
           "UPDATE credential_exposures SET scope_note = 'x' WHERE exposure_id = 'e1'", (), "invalid_transition")
aborts_any("DELETE FROM credential_exposures aborts", R, "DELETE FROM credential_exposures WHERE exposure_id = 'e1'",
           (), "invalid_transition")
aborts("DELETE of a task an obligation references aborts (foreign keys off)", R,
       "DELETE FROM tasks WHERE task_id = ?", (K["task_id"],), rule("invalid_transition", "tasks_no_delete_ob"))
aborts("DELETE of a run an obligation references aborts (foreign keys off)", R,
       "DELETE FROM runs WHERE run_id = ?", (W.run_id,), rule("invalid_transition", "runs_no_delete_ob"))
aborts_any("DELETE of an attempt an obligation references aborts (the v1 trigger and ours agree)", R,
           "DELETE FROM attempts WHERE attempt_id = ?", (K["attempt_id"],), "terminal_immutable")

# ── gates G1-G5 (7.3 item 4) ─────────────────────────────────────────────────────────────
OUTCOMES = ("succeeded", "failed", "cancelled")
BLOCKING = ("open", "held", "unknown")
NONBLOCKING = ("quarantined", "released", "never_created")


def gate_world(state, kind="volume", tombstone=False, bind=True):
    """A claimed+running task with one obligation in `state` (volume so quarantined exists); returns
    (world, raw, k, obligation id). Fresh world per call: the gates change task and run rows."""
    w = T.World(ROOT, "g%d" % next(n))
    r = w.raw()
    k = w.lease(bind=bind)
    w.raw_binding(k["attempt_id"])
    w.raw_retirement()
    i = oid()
    T.ob_insert(r, k, i, kind=kind)
    for step in PATHS[state]:
        state_, obj, held, bar, kd = r.execute(
            "SELECT state, object_id, ever_held, barrier_ref, kind FROM resource_obligations WHERE obligation_id = ?",
            (i,)).fetchone()
        if step in ("held", "released"):
            obj, held = obj or "obj", 1
        if step == "never_created" and kd == "volume":
            bar = "bar"
        r.execute(UPD, (step, obj, held, bar, i))
    return w, r, k, i


def set_task(r, k, state, reason=None):
    r.execute("UPDATE tasks SET state = ?, state_reason = ? WHERE task_id = ?", (state, reason, k["task_id"]))


ATTEMPT_INS = ("INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, created_at) "
               "VALUES ('att-new', ?, 99, 99, 'claimed', 'now')")
for state in BLOCKING + ("retired",):
    w, r, k, i = gate_world(state)
    aborts("G1: a new attempt on a task with a %s obligation aborts" % state, r, ATTEMPT_INS, (k["task_id"],),
           rule("resource_obligation_open", "g1_claim_attempt"))
    set_task(r, k, "pending")
    aborts("G1: task -> claimed with a %s obligation aborts" % state, r,
           "UPDATE tasks SET state = 'claimed' WHERE task_id = ?", (k["task_id"],),
           rule("resource_obligation_open", "g1_claim_task"))
    set_task(r, k, "recovery_required", "lease_expired")
    aborts("G4: task -> ready with a %s obligation aborts" % state, r,
           "UPDATE tasks SET state = 'ready' WHERE task_id = ?", (k["task_id"],),
           rule("resource_obligation_open", "g4_ready"))
    set_task(r, k, "needs_human", "effect_outcome_unknown")
    aborts_any("G4: resolve(ready)'s update (needs_human -> ready, lease cleared) with a %s obligation aborts" % state, r,
               "UPDATE tasks SET state = 'ready', lease_holder = NULL, lease_token = NULL WHERE task_id = ?",
               (k["task_id"],), "resource_obligation_open")
for state in NONBLOCKING:
    w, r, k, i = gate_world(state)
    passes("G1: a %s obligation does not block a new attempt" % state, r, ATTEMPT_INS, (k["task_id"],))
    set_task(r, k, "recovery_required", "lease_expired")
    passes("G4: a %s obligation does not block ready" % state, r,
           "UPDATE tasks SET state = 'ready' WHERE task_id = ?", (k["task_id"],))

for state in BLOCKING:
    w, r, k, i = gate_world(state)
    for out in OUTCOMES:
        aborts("G2: attempt -> %s with a %s obligation aborts" % (out, state), r,
               "UPDATE attempts SET state = ? WHERE attempt_id = ?", (out, k["attempt_id"]),
               rule("resource_obligation_open", "g2_attempt_end"))
        aborts("G2: task -> %s with a %s obligation aborts (complete, administrative end)" % (out, state), r,
               "UPDATE tasks SET state = ? WHERE task_id = ?", (out, k["task_id"]),
               rule("resource_obligation_open", "g2_task_end"))
    aborts("G3: releasing the lease holder with a %s obligation aborts" % state, r,
           "UPDATE tasks SET lease_holder = NULL WHERE task_id = ?", (k["task_id"],),
           rule("resource_obligation_open", "g3_lease"))
    aborts("G3: changing the lease token with a %s obligation aborts" % state, r,
           "UPDATE tasks SET lease_token = lease_token + 1 WHERE task_id = ?", (k["task_id"],),
           rule("resource_obligation_open", "g3_lease"))
    aborts_any("G2+G3: complete's own update (state and lease cleared) with a %s obligation aborts" % state, r,
               "UPDATE tasks SET state = 'succeeded', state_reason = NULL, lease_holder = NULL, lease_token = NULL "
               "WHERE task_id = ?", (k["task_id"],), "resource_obligation_open")
    aborts("G5: closing the run with a %s obligation aborts" % state, r,
           "UPDATE runs SET state = 'closed', result = 'partial' WHERE run_id = ?", (w.run_id,),
           rule("resource_obligation_open", "g5_close"))
    passes("G3: renewing (expiry only) is not a lease release", r,
           "UPDATE tasks SET lease_expires_at = '2099-01-01T00:00:00.000000Z' WHERE task_id = ?", (k["task_id"],))
    passes("G6: resolving the attempt lost (recovery's finding) stays allowed", r,
           "UPDATE attempts SET state = 'lost', state_reason = 'session_not_found' WHERE attempt_id = ?",
           (k["attempt_id"],))

for state in NONBLOCKING + ("retired",):
    w, r, k, i = gate_world(state)
    for out in OUTCOMES:
        passes("G2: attempt -> %s passes with a %s obligation" % (out, state), r,
               "UPDATE attempts SET state = ? WHERE attempt_id = ?", (out, k["attempt_id"]))
        passes("G2: task -> %s passes with a %s obligation" % (out, state), r,
               "UPDATE tasks SET state = ? WHERE task_id = ?", (out, k["task_id"]))
    passes("G3: releasing the lease passes with a %s obligation" % state, r,
           "UPDATE tasks SET lease_holder = NULL, lease_token = NULL WHERE task_id = ?", (k["task_id"],))
    passes("G5: closing the run passes with a %s obligation" % state, r,
           "UPDATE runs SET state = 'closed', result = 'partial' WHERE run_id = ?", (w.run_id,))

# a tombstone obligation blocks nothing (open or held)
for tstate in ("open", "held"):
    w, r, k, i = gate_world("held", kind="container")
    w.raw_seal(k["attempt_id"])
    # release the guard so only the tombstone remains
    r.execute(UPD, ("released", "obj", 1, None, i))
    T.ob_insert(r, k, "tb", kind="tombstone", guards=i, name="tomb")
    if tstate == "held":
        r.execute(UPD, ("held", "tomb-c", 1, None, "tb"))
    passes("G2: a %s tombstone does not block the attempt's end" % tstate, r,
           "UPDATE attempts SET state = 'succeeded' WHERE attempt_id = ?", (k["attempt_id"],))
    passes("G5: a %s tombstone does not block the run's close" % tstate, r,
           "UPDATE runs SET state = 'closed', result = 'partial' WHERE run_id = ?", (w.run_id,))
    passes("G1: a %s tombstone does not block a new attempt" % tstate, r, ATTEMPT_INS, (k["task_id"],))

# a later attempt of the task ends freely while an EARLIER attempt's obligation still blocks the task (G2 is per attempt)
w, r, k, i = gate_world("held")
r.execute("UPDATE attempts SET state = 'lost', state_reason = 'session_not_found' WHERE attempt_id = ?", (k["attempt_id"],))
T.without_trigger(r, "g1_claim_attempt", lambda: r.execute(
    "INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, created_at) VALUES ('att-2', ?, 2, 2, 'running', 'now')",
    (k["task_id"],)))
passes("G2: an attempt with no obligation of its own ends although an earlier attempt's still blocks the task", r,
       "UPDATE attempts SET state = 'succeeded' WHERE attempt_id = 'att-2'", ())
aborts("G2: ... while the task itself cannot end", r, "UPDATE tasks SET state = 'succeeded' WHERE task_id = ?",
       (k["task_id"],), rule("resource_obligation_open", "g2_task_end"))

# scoping: another task's, another run's obligations do not block
w, r, k, i = gate_world("held")
other = w.lease()
passes("G2: another task's obligation does not block this task's end", r,
       "UPDATE tasks SET state = 'succeeded' WHERE task_id = ?", (other["task_id"],))
passes("G2: another attempt's obligation does not block this attempt's end", r,
       "UPDATE attempts SET state = 'succeeded' WHERE attempt_id = ?", (other["attempt_id"],))
run_b = w.s.create_run(request_id="rb", feature="wf008b", command="implement", plan_bytes=w.plan)["run_id"]
passes("G5: another run's obligation does not block this run's close", r,
       "UPDATE runs SET state = 'closed', result = 'partial' WHERE run_id = ?", (run_b,))

# a gate fires on a TRANSITION, not on an update that leaves the state where it is
w, r, k, i = gate_world("held", bind=False)  # the task is `claimed`
passes("G1: setting state = 'claimed' on a task that is already claimed is not a claim", r,
       "UPDATE tasks SET state = 'claimed' WHERE task_id = ?", (k["task_id"],))
w, r, k, i = gate_world("held")
T.without_trigger(r, "g4_ready", lambda: r.execute("UPDATE tasks SET state = 'ready' WHERE task_id = ?", (k["task_id"],)))
passes("G4: setting state = 'ready' on a task that is already ready is not a readiness", r,
       "UPDATE tasks SET state = 'ready' WHERE task_id = ?", (k["task_id"],))
w, r, k, i = gate_world("held")
T.without_trigger(r, "g2_task_end", lambda: r.execute("UPDATE tasks SET state = 'succeeded' WHERE task_id = ?", (k["task_id"],)))
T.without_trigger(r, "g2_attempt_end", lambda: r.execute("UPDATE attempts SET state = 'succeeded' WHERE attempt_id = ?", (k["attempt_id"],)))
passes("G2: setting a finished task's state again is not an end", r,
       "UPDATE tasks SET state = 'succeeded' WHERE task_id = ?", (k["task_id"],))
T.without_trigger(r, "attempts_terminal_immutable", lambda: passes(
    "G2: setting a finished attempt's state again is not an end", r,
    "UPDATE attempts SET state = 'succeeded' WHERE attempt_id = ?", (k["attempt_id"],)))
w, r, k, i = gate_world("held")
T.without_trigger(r, "g5_close", lambda: r.execute("UPDATE runs SET state = 'closed', result = 'partial' WHERE run_id = ?", (w.run_id,)))
passes("G5: setting a closed run's state again is not a close", r,
       "UPDATE runs SET state = 'closed' WHERE run_id = ?", (w.run_id,))

V2_TRIGGERS = sorted([
    "ob_graph", "ob_revision", "ob_identity", "ob_object_id", "ob_ever_held", "ob_held_ever_held",
    "ob_released_object", "ob_never_created", "ob_never_created_barrier", "ob_quarantined", "ob_retired",
    "ob_tombstone_release", "ob_barrier_target", "ob_insert_initial", "ob_insert_binding", "ob_insert_live",
    "ob_insert_sealed", "ob_insert_tombstone", "ob_no_delete", "binding_no_delete", "binding_no_update",
    "seal_no_delete", "seal_no_update", "retirement_no_delete", "retirement_no_update", "exposure_no_delete",
    "exposure_no_update", "tasks_no_delete_ob", "runs_no_delete_ob", "g1_claim_attempt", "g1_claim_task",
    "g2_attempt_end", "g2_task_end", "g3_lease", "g4_ready", "g5_close"])
C.check("the store has exactly the v2 triggers (plan 7.3), by name", sorted(
    t for t in TRIGGERS if t not in ("journal_no_update", "journal_no_delete", "plans_no_update", "plans_no_delete",
                                     "runtime_events_no_update", "runtime_events_no_delete", "runs_native_needs_plan",
                                     "runs_binding_immutable", "runs_historical_no_update", "runs_historical_no_delete",
                                     "attempts_terminal_immutable", "attempts_no_delete")), V2_TRIGGERS)

T.cleanup(ROOT)
C.done()
