#!/usr/bin/env python3
"""forgerun migrations: ordered, transactional, concurrent-safe, forward-only.

Schema v1 is exercised through the RELEASED v1 client (fixtures/forgerun-v1, plugin-v2.80.0); schema v2
is the real one (WF-008 T2) - there is no synthetic migration any more.

Covers AC-2.4 and AC-10.9. Crashes come from a driver *process* that installs a crash hook
(forgerun_testlib.py); production code reads no environment variable for it.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-migrations.test.py
"""
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import migrations, Store  # noqa: E402

C = T.Checker("forgerun-migrations")
ROOT = T.make_tmp()


def store_path(repo):
    return os.path.join(os.path.realpath(os.path.join(repo, ".git")), "wellforge", "run-state", "runstate.sqlite3")


def raw_version(path):
    c = sqlite3.connect(path)
    try:
        return c.execute("PRAGMA user_version").fetchone()[0]
    finally:
        c.close()


def tables(path):
    c = sqlite3.connect(path)
    try:
        return sorted(r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
    finally:
        c.close()


def run(args):
    p = T.spawn(args)
    out, err = p.communicate()
    return p.returncode, out, err


V1_TABLES = sorted(["meta", "plans", "runs", "tasks", "attempts", "executions", "journal",
                    "runtime_events", "effects", "requests"])
V2_ALL = sorted(V1_TABLES + list(T.V2_TABLES))


def v1_store(name):
    """A repository whose store was created by the released v1 client (schema 1)."""
    repo = T.make_repo(ROOT, name)
    v1 = T.V1Client()
    r = v1.open(repo)
    C.check("the released client creates a schema v1 store (%s)" % name, r.get("ok", r), {"schema_version": 1, "migrated": True})
    return repo, v1


# ── schema v1 (created by the released client): every table exists from the first release ─
repo, v1 = v1_store("r1")
C.check("schema v1 creates every table", tables(store_path(repo)), V1_TABLES)
meta = dict(sqlite3.connect(store_path(repo)).execute("SELECT key, value FROM meta").fetchall())
C.check("v1 meta records the identity keys", sorted(meta), ["common_dir", "created_at", "created_by", "repository_id", "store_kind"])
rid = meta["repository_id"]
v1.close()

# ── schema v2: a new store, every table, the contract in meta ────────────────────────────
r0 = T.make_repo(ROOT, "r0")
s = Store.open(r0)
C.check("a new store is at schema version 2", s.info()["schema_version"], 2)
C.check("a new store reports it migrated", s.migrated, True)
C.check("schema v2 creates every v1 and v2 table", tables(s.info()["path"]), V2_ALL)
meta = dict(s._conn.execute("SELECT key, value FROM meta").fetchall())
C.check("meta records the identity keys and the schema contract", sorted(meta),
        ["common_dir", "created_at", "created_by", "repository_id", "schema_contract", "store_kind"])
C.check("store_kind meta is git", meta["store_kind"], "git")
C.check("the recorded contract is the schema's digest", meta["schema_contract"], migrations.contract(s._conn))
rid0 = s.repository_id
s.close()
s = Store.open(r0)
C.check("reopening does not migrate", s.migrated, False)
C.check("reopening keeps the repository id", s.repository_id, rid0)
s.close()

# ── older store: ordered steps, state preserved ──────────────────────────────────────────
code, out, err = run(["open", repo])
C.check("a v2 client migrates the v1 store", (code, json.loads(out)["migrated"], json.loads(out)["schema_version"]), (0, True, 2))
C.check("the v2 step ran", raw_version(store_path(repo)), 2)
C.check("the v2 tables exist and v1 data is intact", (tables(store_path(repo)),
        sqlite3.connect(store_path(repo)).execute("SELECT value FROM meta WHERE key='repository_id'").fetchone()[0]), (V2_ALL, rid))
code, out, err = run(["open", repo])
C.check("a second open at v2 migrates nothing", (code, json.loads(out)["migrated"]), (0, False))

# ── AC-2.4: an older client (the released one) refuses a newer store and writes nothing ──
before = open(store_path(repo), "rb").read()
v1 = T.V1Client()
r = v1.open(repo)
C.check("the released v1 client gets schema_unsupported", r, {"error": "schema_unsupported",
        "message": "the store is at schema version 2, newer than this client (1); upgrade the plugin - there is no automatic downgrade"})
v1.close()
C.check("the newer store is byte-identical afterwards", open(store_path(repo), "rb").read(), before)
C.check("and still at version 2", raw_version(store_path(repo)), 2)

# ── crash mid-migration: the old version stays, the next open migrates ───────────────────
r2 = T.make_repo(ROOT, "r2")
code, out, err = run(["crash-open", "mid_migration", r2])
C.check("the driver died at mid_migration (exit 137)", code, 137)
p2 = store_path(r2)
C.check("a crash during the first migration leaves version 0", raw_version(p2), 0)
C.check("and no tables", tables(p2), [])
code, out, err = run(["open", r2])
C.check("the next open migrates", (code, json.loads(out)["migrated"], json.loads(out)["schema_version"]), (0, True, 2))
C.check("and the schema is complete", tables(p2), V2_ALL)

r5, v1 = v1_store("r5")
v1.close()
p5 = store_path(r5)
rid5 = sqlite3.connect(p5).execute("SELECT value FROM meta WHERE key='repository_id'").fetchone()[0]
code, out, err = run(["crash-open", "mid_migration", r5])
C.check("a crash during v1->v2 (exit 137)", code, 137)
C.check("leaves the previous version intact", raw_version(p5), 1)
C.check("and none of the v2 step", sorted(set(tables(p5)) & set(T.V2_TABLES)), [])
C.check("and the data intact", sqlite3.connect(p5).execute("SELECT value FROM meta WHERE key='repository_id'").fetchone()[0], rid5)
v1 = T.V1Client()
C.check("and the released client still opens it", v1.open(r5)["ok"]["schema_version"], 1)
v1.close()
code, out, err = run(["open", r5])
C.check("the next open completes the migration", (code, json.loads(out)["migrated"], raw_version(p5)), (0, True, 2))

# ── two concurrent openers migrate once ──────────────────────────────────────────────────
for label, args in (("fresh store", ["open-wait"]), ("v1 store to v2", ["open-wait"])):
    if label == "fresh store":
        repo3 = T.make_repo(ROOT, "r3")
    else:
        repo3, v1 = v1_store("r4")
        v1.close()
    procs = [T.spawn(args + [repo3], stdin=True) for _ in range(2)]
    for p in procs:
        p.stdin.write("go\n")
        p.stdin.flush()
    results = []
    for p in procs:
        out, err = p.communicate()
        results.append((p.returncode, json.loads(out) if out.strip() else err))
    C.check("%s: both openers succeed" % label, [(r[0], r[1] if r[0] else "") for r in results], [(0, ""), (0, "")])
    C.check("%s: exactly one migrated" % label, sorted(r[1]["migrated"] for r in results), [False, True])
    C.check("%s: both see one repository id" % label, len({r[1]["repository_id"] for r in results}), 1)
    C.check("%s: both report the final version" % label, {r[1]["schema_version"] for r in results}, {2})
    pth = store_path(repo3)
    c = sqlite3.connect(pth)
    C.check("%s: one meta row set" % label, c.execute("SELECT count(*) FROM meta").fetchone()[0], 6)
    c.close()

T.cleanup(ROOT)
C.done()
