#!/usr/bin/env python3
"""forgerun migrations: ordered, transactional, concurrent-safe, forward-only.

Schema v1 is exercised through the RELEASED v1 client (fixtures/forgerun-v1, plugin-v2.80.0) and schema v2
through the last v2 client (fixtures/forgerun-v2, the WF-009 base); schemas v3 (WF-009 T1) and v4 (WF-008C A1) are
the real ones - there is no synthetic migration any more.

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
V3_ALL = sorted(V2_ALL + list(T.V3_TABLES))
V4_ALL = sorted(V3_ALL + list(T.V4_TABLES))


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

# ── schema v3: a new store, every table, both contracts in meta ──────────────────────────
r0 = T.make_repo(ROOT, "r0")
s = Store.open(r0)
C.check("a new store is at schema version 4", s.info()["schema_version"], 4)
C.check("a new store reports it migrated", s.migrated, True)
C.check("schema v4 creates every v1, v2, v3 and v4 table", tables(s.info()["path"]), V4_ALL)
meta = dict(s._conn.execute("SELECT key, value FROM meta").fetchall())
C.check("meta records the identity keys and the schema contracts", sorted(meta),
        ["common_dir", "created_at", "created_by", "repository_id", "schema_contract", "schema_contract_v3", "schema_contract_v4", "store_kind"])
C.check("store_kind meta is git", meta["store_kind"], "git")
C.check("the recorded contract is the schema's digest", meta["schema_contract"], migrations.contract(s._conn))
C.check("the recorded v3 contract is the v3 schema's digest", meta["schema_contract_v3"], migrations.contract_v3(s._conn))
C.check("the recorded v4 contract is the v4 schema's digest", meta["schema_contract_v4"], migrations.contract_v4(s._conn))
C.check("the migrations are v1, v2, v3, v4 in order", [v for v, _ in migrations.MIGRATIONS], [1, 2, 3, 4])
rid0 = s.repository_id
s.close()
s = Store.open(r0)
C.check("reopening does not migrate", s.migrated, False)
C.check("reopening keeps the repository id", s.repository_id, rid0)
s.close()

# ── older store: ordered steps, state preserved ──────────────────────────────────────────
code, out, err = run(["open", repo])
C.check("a v4 client migrates the v1 store", (code, json.loads(out)["migrated"], json.loads(out)["schema_version"]), (0, True, 4))
C.check("the v2, v3 and v4 steps ran", raw_version(store_path(repo)), 4)
C.check("the v2, v3 and v4 tables exist and v1 data is intact", (tables(store_path(repo)),
        sqlite3.connect(store_path(repo)).execute("SELECT value FROM meta WHERE key='repository_id'").fetchone()[0]), (V4_ALL, rid))
code, out, err = run(["open", repo])
C.check("a second open at v4 migrates nothing", (code, json.loads(out)["migrated"]), (0, False))

# ── AC-2.4: an older client (the released v1, the last v2) refuses a newer store and writes nothing ──
before = open(store_path(repo), "rb").read()
for label, client, n in (("the released v1 client", T.V1Client, 1), ("the last v2 client", T.V2Client, 2)):
    old = client()
    r = old.open(repo)
    C.check("%s gets schema_unsupported" % label, r, {"error": "schema_unsupported",
            "message": "the store is at schema version 4, newer than this client (%d); upgrade the plugin - there is "
                       "no automatic downgrade" % n})
    old.close()
    C.check("%s: the newer store is byte-identical afterwards" % label, open(store_path(repo), "rb").read(), before)
    C.check("%s: and still at version 4" % label, raw_version(store_path(repo)), 4)

# ── v2 -> v3: a store the v2 client created and used migrates, its rows untouched ─────────
r6 = T.make_repo(ROOT, "r6")
v2 = T.V2Client()
C.check("the v2 client creates a schema v2 store", v2.open(r6).get("ok"), {"schema_version": 2, "migrated": True})
pop = T.v1_populate(v2, "v2m")
v2.close()
p6 = store_path(r6)


def rows_of(path, names):
    c = sqlite3.connect(path)
    try:
        return {t: [tuple(r) for r in c.execute("SELECT * FROM %s%s ORDER BY rowid" % (
            t, " WHERE key NOT IN ('schema_contract_v3', 'schema_contract_v4')" if t == "meta" else ""))] for t in names}
    finally:
        c.close()


v2_rows = rows_of(p6, V2_ALL)
code, out, err = run(["crash-open", "mid_migration", r6])
C.check("a crash during v2->v3 (exit 137)", code, 137)
C.check("leaves version 2", raw_version(p6), 2)
C.check("and none of the v3 step", sorted(set(tables(p6)) & set(T.V3_TABLES)), [])
C.check("and every v2 row intact", rows_of(p6, V2_ALL) == v2_rows, True)
v2 = T.V2Client()
C.check("and the v2 client still opens it", v2.open(r6).get("ok"), {"schema_version": 2, "migrated": False})
v2.close()
code, out, err = run(["open", r6])
C.check("the next open migrates v2 -> v4", (code, json.loads(out)["migrated"], raw_version(p6)), (0, True, 4))
C.check("every v2 row is untouched by the v3 and v4 steps", rows_of(p6, V2_ALL) == v2_rows, True)
C.check("the v3 and v4 tables start empty", [t for t in T.V3_TABLES + T.V4_TABLES if rows_of(p6, [t])[t]], [])
s6 = Store.open(r6)
C.check("the migrated store replays identically", s6.replay()["identical"], True)
C.check("and the v2 history is still usable: the run takes a v3 request", s6.cas_run_head(
    request_id="m6-head", run_id=pop["run_id"], expected_sha=None, new_sha="a" * 40)["head_sha"], "a" * 40)
s6.close()

# ── crash mid-migration: the old version stays, the next open migrates ───────────────────
r2 = T.make_repo(ROOT, "r2")
code, out, err = run(["crash-open", "mid_migration", r2])
C.check("the driver died at mid_migration (exit 137)", code, 137)
p2 = store_path(r2)
C.check("a crash during the first migration leaves version 0", raw_version(p2), 0)
C.check("and no tables", tables(p2), [])
code, out, err = run(["open", r2])
C.check("the next open migrates", (code, json.loads(out)["migrated"], json.loads(out)["schema_version"]), (0, True, 4))
C.check("and the schema is complete", tables(p2), V4_ALL)

r5, v1 = v1_store("r5")
v1.close()
p5 = store_path(r5)
rid5 = sqlite3.connect(p5).execute("SELECT value FROM meta WHERE key='repository_id'").fetchone()[0]
code, out, err = run(["crash-open", "mid_migration", r5])
C.check("a crash during v1->v3 (exit 137)", code, 137)
C.check("leaves the previous version intact", raw_version(p5), 1)
C.check("and none of the v2 or v3 steps", sorted(set(tables(p5)) & set(T.V2_TABLES + T.V3_TABLES + T.V4_TABLES)), [])
C.check("and the data intact", sqlite3.connect(p5).execute("SELECT value FROM meta WHERE key='repository_id'").fetchone()[0], rid5)
v1 = T.V1Client()
C.check("and the released client still opens it", v1.open(r5)["ok"]["schema_version"], 1)
v1.close()
code, out, err = run(["open", r5])
C.check("the next open completes the migration", (code, json.loads(out)["migrated"], raw_version(p5)), (0, True, 4))

# ── two concurrent openers migrate once ──────────────────────────────────────────────────
for label, args in (("fresh store", ["open-wait"]), ("v1 store to v3", ["open-wait"])):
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
    C.check("%s: both report the final version" % label, {r[1]["schema_version"] for r in results}, {4})
    pth = store_path(repo3)
    c = sqlite3.connect(pth)
    C.check("%s: one meta row set" % label, c.execute("SELECT count(*) FROM meta").fetchone()[0], 8)
    c.close()

T.cleanup(ROOT)
C.done()
