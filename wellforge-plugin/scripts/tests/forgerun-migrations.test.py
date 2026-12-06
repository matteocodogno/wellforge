#!/usr/bin/env python3
"""forgerun migrations: ordered, transactional, concurrent-safe, forward-only.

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

# ── schema v1: every table exists from the first release ─────────────────────────────
repo = T.make_repo(ROOT, "r1")
s = Store.open(repo)
C.check("a new store is at schema version 1", s.info()["schema_version"], 1)
C.check("a new store reports it migrated", s.migrated, True)
C.check("schema v1 creates every table", tables(s.info()["path"]), V1_TABLES)
meta = dict(s._conn.execute("SELECT key, value FROM meta").fetchall())
C.check("meta records the identity keys", sorted(meta), ["common_dir", "created_at", "created_by", "repository_id", "store_kind"])
C.check("store_kind meta is git", meta["store_kind"], "git")
rid = s.repository_id
s.close()
s = Store.open(repo)
C.check("reopening does not migrate", s.migrated, False)
C.check("reopening keeps the repository id", s.repository_id, rid)
s.close()

# ── older store: ordered steps, idempotent, state preserved ──────────────────────────
code, out, err = run(["v2", "open", repo])
C.check("a v2-aware client migrates the v1 store", (code, json.loads(out)["migrated"], json.loads(out)["schema_version"]), (0, True, 2))
C.check("the v2 step ran", raw_version(store_path(repo)), 2)
C.check("the v2 table exists and v1 data is intact", ("synthetic_v2" in tables(store_path(repo)),
        sqlite3.connect(store_path(repo)).execute("SELECT value FROM meta WHERE key='repository_id'").fetchone()[0]), (True, rid))
code, out, err = run(["v2", "open", repo])
C.check("a second open at v2 migrates nothing", (code, json.loads(out)["migrated"]), (0, False))

# ── AC-2.4: an older client refuses a newer store and writes nothing ─────────────────
before = open(store_path(repo), "rb").read()
code, out, err = run(["open", repo])   # this client only knows v1
C.check("an older client gets schema_unsupported", (code, json.loads(out).get("error")), (3, "schema_unsupported"))
C.check("the newer store is byte-identical afterwards", open(store_path(repo), "rb").read(), before)
C.check("and still at version 2", raw_version(store_path(repo)), 2)

# ── crash mid-migration: the old version stays, the next open migrates ───────────────
r2 = T.make_repo(ROOT, "r2")
code, out, err = run(["crash-open", "mid_migration", r2])
C.check("the driver died at mid_migration (exit 137)", code, 137)
p2 = store_path(r2)
C.check("a crash during the first migration leaves version 0", raw_version(p2), 0)
C.check("and no tables", tables(p2), [])
code, out, err = run(["open", r2])
C.check("the next open migrates", (code, json.loads(out)["migrated"], json.loads(out)["schema_version"]), (0, True, 1))
C.check("and the schema is complete", tables(p2), V1_TABLES)
rid2 = json.loads(out)["repository_id"]

code, out, err = run(["v2", "crash-open", "mid_migration", r2])
C.check("a crash during v1->v2 (exit 137)", code, 137)
C.check("leaves the previous version intact", raw_version(p2), 1)
C.check("and none of the v2 step", "synthetic_v2" in tables(p2), False)
C.check("and the data intact", sqlite3.connect(p2).execute("SELECT value FROM meta WHERE key='repository_id'").fetchone()[0], rid2)
code, out, err = run(["v2", "open", r2])
C.check("the next open completes the migration", (code, json.loads(out)["migrated"], raw_version(p2)), (0, True, 2))

# ── two concurrent openers migrate once ──────────────────────────────────────────────
for label, args in (("fresh store", ["open-wait"]), ("v1 store to v2", ["v2", "open-wait"])):
    if label == "fresh store":
        repo3 = T.make_repo(ROOT, "r3")
    else:
        repo3 = T.make_repo(ROOT, "r4")
        run(["open", repo3])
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
    C.check("%s: both report the final version" % label, len({r[1]["schema_version"] for r in results}), 1)
    pth = store_path(repo3)
    c = sqlite3.connect(pth)
    C.check("%s: one meta row set" % label, c.execute("SELECT count(*) FROM meta").fetchone()[0], 5)
    c.close()

T.cleanup(ROOT)
C.done()
