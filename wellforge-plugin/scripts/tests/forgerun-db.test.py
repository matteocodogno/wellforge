#!/usr/bin/env python3
"""forgerun db layer: runtime gate, connection settings, transactions, schema v1 integrity.

Covers AC-2.2, 2.3, 2.9, 2.12, 3.1, 4.5, 10.13 (and the no-environment-crash rule of AC-10.x).
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-db.test.py
"""
import os
import re
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import db, hooks, migrations, Store, SystemClock, FakeClock  # noqa: E402
from forgerun.errors import StoreError  # noqa: E402

C = T.Checker("forgerun-db")
ROOT = T.make_tmp()
PKG = os.path.join(T.SCRIPTS, "forgerun")


def fresh(name):
    path = os.path.join(ROOT, name)
    conn = db.connect(path)
    migrations.ensure_schema(conn, {"common_dir": ROOT, "store_kind": "git",
                                    "created_by": "test", "now": "2026-01-01T00:00:00.000000Z"})
    return path, conn


# ── AC-2.12 / AC-10.13: runtime gate, before any file ───────────────────────────────
real_info, real_ver = sqlite3.sqlite_version_info, sqlite3.sqlite_version
try:
    sqlite3.sqlite_version_info, sqlite3.sqlite_version = (3, 51, 2), "3.51.2"
    probe = os.path.join(ROOT, "gated")
    os.makedirs(probe)
    e = C.raises("3.51.2 is refused by check_runtime", "sqlite_unsupported", db.check_runtime)
    C.true("the refusal names the linked version", e and "3.51.2" in e.message)
    C.raises("3.51.2 is refused by Store.open", "sqlite_unsupported",
             lambda: Store.open(probe))
    C.check("no store file or directory was created for a refused runtime",
            os.listdir(probe), [])
    sqlite3.sqlite_version_info, sqlite3.sqlite_version = (3, 51, 3), "3.51.3"
    C.check("3.51.3 is accepted", db.check_runtime(), None)
    sqlite3.sqlite_version_info, sqlite3.sqlite_version = (3, 54, 1), "3.54.1"
    C.check("3.54.1 is accepted", db.check_runtime(), None)
    sqlite3.sqlite_version_info, sqlite3.sqlite_version = (3, 9, 0), "3.9.0"
    C.raises("3.9.0 is refused", "sqlite_unsupported", db.check_runtime)
finally:
    sqlite3.sqlite_version_info, sqlite3.sqlite_version = real_info, real_ver
C.check("the verified-backport allowlist is empty in WF-007", set(db.VERIFIED_BACKPORTS), set())
C.check("the minimum is 3.51.3", db.MIN_SQLITE, (3, 51, 3))
C.true("the suite itself runs on a supported library", sqlite3.sqlite_version_info >= (3, 51, 3))

# ── AC-2.9: settings applied and read back ──────────────────────────────────────────
path, conn = fresh("settings.sqlite3")
s = db.read_settings(conn)
C.check("journal_mode is wal", s["journal_mode"], "wal")
C.check("synchronous is FULL (2)", s["synchronous"], 2)
C.check("foreign_keys is on", s["foreign_keys"], 1)
C.check("busy_timeout default is 5000", s["busy_timeout"], 5000)
if sys.platform == "darwin":
    C.check("macOS: fullfsync on", s["fullfsync"], 1)
    C.check("macOS: checkpoint_fullfsync on", s["checkpoint_fullfsync"], 1)
else:
    C.check("non-macOS: no fullfsync keys", "fullfsync" in s, False)
C.check("isolation_level is None (explicit transactions)", conn.isolation_level, None)
conn.close()

c2 = db.connect(os.path.join(ROOT, "bt.sqlite3"), busy_timeout_ms=100)
C.check("busy_timeout lower bound honoured", db.read_settings(c2)["busy_timeout"], 100)
c2.close()
for bad in (99, 60001, 0, -5):
    try:
        db.connect(os.path.join(ROOT, "bad.sqlite3"), busy_timeout_ms=bad)
        C.check("busy_timeout %d refused" % bad, "accepted", "ValueError")
    except ValueError:
        C.check("busy_timeout %d refused" % bad, True, True)
C.check("a refused busy_timeout created no file", os.path.exists(os.path.join(ROOT, "bad.sqlite3")), False)

# forced mismatch: the read-back disagrees with what was applied
real_read = db._read_pragma
db._read_pragma = lambda conn, name: ("delete" if name == "journal_mode" else real_read(conn, name))
try:
    C.raises("journal_mode read-back mismatch -> settings_unverified", "settings_unverified",
             lambda: db.connect(os.path.join(ROOT, "mismatch.sqlite3")))
finally:
    db._read_pragma = real_read
db._read_pragma = lambda conn, name: (0 if name == "synchronous" else real_read(conn, name))
try:
    C.raises("synchronous read-back mismatch -> settings_unverified", "settings_unverified",
             lambda: db.connect(os.path.join(ROOT, "mismatch2.sqlite3")))
finally:
    db._read_pragma = real_read

# ── transactions: BEGIN IMMEDIATE writes, snapshot reads, busy at BEGIN ──────────────
path, a = fresh("txn.sqlite3")
b = db.connect(path, busy_timeout_ms=100)
with db.write(a) as w:
    w.execute("INSERT INTO meta VALUES ('k1','v1')")
    C.check("write txn is open", a.in_transaction, True)
    C.raises("a second writer gets busy at BEGIN (not mid-transaction)", "busy",
             lambda: db.write(b).__enter__())
    with db.read(b) as r:
        C.check("a reader still sees the committed snapshot during a write",
                r.execute("SELECT value FROM meta WHERE key='k1'").fetchone(), None)
C.check("commit made the write visible",
        b.execute("SELECT value FROM meta WHERE key='k1'").fetchone()[0], "v1")
try:
    with db.write(a) as w:
        w.execute("INSERT INTO meta VALUES ('k2','v2')")
        raise RuntimeError("boom")
except RuntimeError:
    pass
C.check("an exception rolls the write back",
        a.execute("SELECT value FROM meta WHERE key='k2'").fetchone(), None)
C.check("no transaction is left open after rollback", a.in_transaction, False)
with db.read(a) as r:
    C.check("a read transaction is open inside read()", a.in_transaction, True)
C.check("and closed after it", a.in_transaction, False)
b.close()

# ── integrity check on open ──────────────────────────────────────────────────────────
C.check("quick_check passes on a good store", db.verify_integrity(a), None)
a.close()

# ── AC-2.2: append-only / immutability triggers ──────────────────────────────────────
path, conn = fresh("triggers.sqlite3")
T0 = "2026-01-01T00:00:00.000000Z"
conn.execute("INSERT INTO plans VALUES ('p1','workflow-plan/0.1','production',x'7b7d','{}',?)", (T0,))
conn.execute("INSERT INTO runs (run_id,kind,feature,command,plan_sha256,state,repository_id,created_at)"
             " VALUES ('r1','native','f','c','p1','open','rid',?)", (T0,))
conn.execute("INSERT INTO journal (at,type,run_id,data) VALUES (?,'run_created','r1','{}')", (T0,))
conn.execute("INSERT INTO tasks (task_id,run_id,ref,ref_kind,state) VALUES ('t1','r1','s','step','pending')")
conn.execute("INSERT INTO attempts (attempt_id,task_id,seq,fence_token,state,created_at)"
             " VALUES ('a1','t1',1,1,'claimed',?)", (T0,))
conn.execute("INSERT INTO executions (execution_id,attempt_id,bound_at) VALUES ('e1','a1',?)", (T0,))
conn.execute("INSERT INTO runtime_events VALUES ('e1',0,'fp','{}',1)")


def raw(sql, params=()):
    try:
        conn.execute(sql, params)
        return "no error"
    except sqlite3.IntegrityError as exc:
        return str(exc)
    except sqlite3.DatabaseError as exc:
        return "DatabaseError: %s" % exc


for table, upd in (("journal", "UPDATE journal SET type='x'"),
                   ("plans", "UPDATE plans SET tier='mvp'"),
                   ("runtime_events", "UPDATE runtime_events SET payload='{\"a\":1}'")):
    C.check("UPDATE %s aborts" % table, raw(upd), "append_only")
    C.check("DELETE %s aborts" % table, raw("DELETE FROM %s" % table), "append_only")
C.check("journal row survived", conn.execute("SELECT count(*) FROM journal").fetchone()[0], 1)
C.check("plans row survived", conn.execute("SELECT count(*) FROM plans").fetchone()[0], 1)

# ── AC-2.3: uniqueness and foreign keys are database constraints ─────────────────────
C.check("duplicate run_id", raw("INSERT INTO runs (run_id,kind,feature,command,plan_sha256,state,repository_id,created_at)"
                                " VALUES ('r1','native','f','c','p1','open','rid',?)", (T0,)),
        "UNIQUE constraint failed: runs.run_id")
C.check("runs.kind CHECK", raw("INSERT INTO runs (run_id,kind,feature,command,plan_sha256,state,repository_id,created_at)"
                               " VALUES ('r2','weird','f','c','p1','open','rid',?)", (T0,)).startswith("CHECK constraint failed"), True)
C.check("run -> plan foreign key", raw("INSERT INTO runs (run_id,kind,feature,command,plan_sha256,state,repository_id,created_at)"
                                       " VALUES ('r3','native','f','c','nope','open','rid',?)", (T0,)),
        "FOREIGN KEY constraint failed")
C.check("task -> run foreign key", raw("INSERT INTO tasks (task_id,run_id,ref,ref_kind,state) VALUES ('t9','nope','s','step','pending')"),
        "FOREIGN KEY constraint failed")
C.check("duplicate (run, ref) task", raw("INSERT INTO tasks (task_id,run_id,ref,ref_kind,state) VALUES ('t2','r1','s','step','pending')"),
        "UNIQUE constraint failed: tasks.run_id, tasks.ref")
C.check("tasks.ref_kind CHECK", raw("INSERT INTO tasks (task_id,run_id,ref,ref_kind,state) VALUES ('t3','r1','s3','bogus','pending')").startswith("CHECK constraint failed"), True)
C.check("duplicate attempt id", raw("INSERT INTO attempts (attempt_id,task_id,seq,fence_token,state,created_at) VALUES ('a1','t1',2,2,'claimed',?)", (T0,)),
        "UNIQUE constraint failed: attempts.attempt_id")
C.check("duplicate (task, attempt seq)", raw("INSERT INTO attempts (attempt_id,task_id,seq,fence_token,state,created_at) VALUES ('a2','t1',1,2,'claimed',?)", (T0,)),
        "UNIQUE constraint failed: attempts.task_id, attempts.seq")
C.check("attempt -> task foreign key", raw("INSERT INTO attempts (attempt_id,task_id,seq,fence_token,state,created_at) VALUES ('a3','nope',1,1,'claimed',?)", (T0,)),
        "FOREIGN KEY constraint failed")
C.check("one execution per attempt", raw("INSERT INTO executions (execution_id,attempt_id,bound_at) VALUES ('e2','a1',?)", (T0,)),
        "UNIQUE constraint failed: executions.attempt_id")
C.check("duplicate (execution_id, seq)", raw("INSERT INTO runtime_events VALUES ('e1',0,'fp2','{}',1)"),
        "UNIQUE constraint failed: runtime_events.execution_id, runtime_events.seq")
C.check("runtime event -> execution foreign key", raw("INSERT INTO runtime_events VALUES ('nope',0,'fp','{}',1)"),
        "FOREIGN KEY constraint failed")
C.check("runtime event -> journal foreign key", raw("INSERT INTO runtime_events VALUES ('e1',1,'fp','{}',999)"),
        "FOREIGN KEY constraint failed")
conn.execute("INSERT INTO effects VALUES ('ef1','a1','file','{}','{}','fp','intended',NULL,?,NULL)", (T0,))
C.check("duplicate effect_id", raw("INSERT INTO effects VALUES ('ef1','a1','file','{}','{}','fp','intended',NULL,?,NULL)", (T0,)),
        "UNIQUE constraint failed: effects.effect_id")
C.check("effects.state CHECK", raw("INSERT INTO effects VALUES ('ef2','a1','file','{}','{}','fp','weird',NULL,?,NULL)", (T0,)).startswith("CHECK constraint failed"), True)
C.check("effect -> attempt foreign key", raw("INSERT INTO effects VALUES ('ef3','nope','file','{}','{}','fp','intended',NULL,?,NULL)", (T0,)),
        "FOREIGN KEY constraint failed")
conn.execute("INSERT INTO requests VALUES ('q1','op','fp','{}',1)")
C.check("duplicate request_id", raw("INSERT INTO requests VALUES ('q1','op','fp','{}',1)"),
        "UNIQUE constraint failed: requests.request_id")
C.check("request -> journal foreign key", raw("INSERT INTO requests VALUES ('q2','op','fp','{}',999)"),
        "FOREIGN KEY constraint failed")

# native runs need a plan; historical runs are read-only
C.check("a native run without a plan is refused",
        raw("INSERT INTO runs (run_id,kind,feature,command,state,repository_id,created_at) VALUES ('r4','native','f','c','open','rid',?)", (T0,)),
        "plan_required")
C.check("a native run's plan binding cannot be removed",
        raw("UPDATE runs SET plan_sha256=NULL WHERE run_id='r1'"), "immutable")
C.check("a run's kind cannot change", raw("UPDATE runs SET kind='historical' WHERE run_id='r1'"), "immutable")
conn.execute("INSERT INTO runs (run_id,kind,feature,command,state,result,repository_id,created_at,closed_at,provenance)"
             " VALUES ('h1','historical','f','c','closed','completed','rid',?,?,'{}')", (T0, T0))
C.check("UPDATE of a historical run aborts", raw("UPDATE runs SET result='partial' WHERE run_id='h1'"), "historical_readonly")
C.check("DELETE of a historical run aborts", raw("DELETE FROM runs WHERE run_id='h1'"), "historical_readonly")
C.check("a native run can still change state", raw("UPDATE runs SET state='closed', result='completed' WHERE run_id='r1'"), "no error")
conn.close()

# ── AC-3.1: the package never reads or writes specs/ ─────────────────────────────────
src = {n: open(os.path.join(PKG, n), encoding="utf-8").read() for n in sorted(os.listdir(PKG)) if n.endswith(".py")}
C.check("no forgerun module mentions specs/", [n for n, t in src.items() if re.search(r"\bspecs\b", t)], [])
repo = T.make_repo(ROOT, "specrepo")
before = T.tree_listing(os.path.join(repo, "specs"))
before_bytes = open(os.path.join(repo, "specs", "keep.md"), "rb").read()
s = Store.open(repo)
s.close()
C.check("opening a store leaves specs/ unchanged",
        (T.tree_listing(os.path.join(repo, "specs")), open(os.path.join(repo, "specs", "keep.md"), "rb").read()),
        (before, before_bytes))
C.check("git status is clean after use", T.git(repo, "status", "--porcelain"), "")

# ── no sleeping (AC-4.5), no environment-triggered crash ─────────────────────────────
for name in ("forgerun-db.test.py", "forgerun-location.test.py", "forgerun-migrations.test.py", "forgerun_testlib.py",
             "forgerun_driver.py", "forgerun-crash.test.py", "forgerun-concurrency.test.py"):
    p = os.path.join(HERE, name)
    if os.path.exists(p):
        C.check("%s has no time.sleep" % name,
                re.findall(r"\btime\s*\.\s*sleep\s*\(", open(p, encoding="utf-8").read()), [])
C.check("only db.py (the first-open WAL lock retry) sleeps; clocks and leases never do",
        [n for n, t in src.items() if re.search(r"\btime\s*\.\s*sleep\s*\(", t)], ["db.py"])
C.check("hooks.py reads no environment and never exits",
        [w for w in ("environ", "getenv", "_exit", "sys.exit") if w in src["hooks.py"]], [])
C.check("no other module can crash on purpose", [n for n, t in src.items() if "_exit(" in t], [])
hooks.clear()
C.check("hooks.point is a no-op with nothing installed", hooks.point("anything"), None)
fired = []
hooks.install("x", lambda: fired.append(1))
hooks.point("x")
hooks.point("y")
hooks.clear()
C.check("an installed hook fires only at its own point", fired, [1])
C.check("FakeClock is deterministic", (FakeClock().now(), FakeClock().advance(1.5)),
        ("2026-01-01T00:00:00.000000Z", "2026-01-01T00:00:01.500000Z"))
C.true("SystemClock yields fixed-width UTC", re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$", SystemClock().now()))

# ── canonical JSON, info() and doctor() of an open store ─────────────────────────────
from forgerun import canonical  # noqa: E402
C.check("canonical JSON sorts keys, is compact and keeps non-ASCII",
        canonical.dumps({"b": 1, "a": [1, {"z": "\u00e9", "y": None}]}), '{"a":[1,{"y":null,"z":"\u00e9"}],"b":1}')
C.check("equal values fingerprint equal", canonical.fingerprint({"a": 1, "b": 2}), canonical.fingerprint({"b": 2, "a": 1}))
C.check("different values fingerprint differently", canonical.fingerprint({"a": 1}) != canonical.fingerprint({"a": 2}), True)
try:
    canonical.dumps({"x": float("nan")})
    C.check("NaN is refused", "accepted", "ValueError")
except ValueError:
    C.check("NaN is refused", True, True)
repo = T.make_repo(ROOT, "inforepo")
with Store.open(repo) as s:
    info = s.info()
    C.check("info() keys", sorted(info)[:6], ["common_dir", "created_by", "path", "permissions", "repository_id", "schema_version"])
    C.check("info() schema version and kind", (info["schema_version"], info["store_kind"]), (3, "git"))
    rep = s.doctor()
    C.check("doctor on an open healthy store is ok", rep["ok"], True)
    C.check("doctor names every check", [c["name"] for c in rep["checks"]],
            ["sqlite_runtime", "settings", "integrity", "permissions", "schema", "location"])
for bad in (50, 70000):
    try:
        Store.open(repo, busy_timeout_ms=bad)
        C.check("Store.open busy_timeout %d refused" % bad, "accepted", "ValueError")
    except ValueError:
        C.check("Store.open busy_timeout %d refused" % bad, True, True)

T.cleanup(ROOT)
C.done()
