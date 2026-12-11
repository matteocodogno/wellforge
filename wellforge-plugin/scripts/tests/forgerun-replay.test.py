#!/usr/bin/env python3
"""forgerun replay: the journal is the history, the materialized tables are its projection (AC-7.1).

`replay.rebuild` re-applies a run's journal (+ the stored plans and the runtime events) to an empty
in-memory database with the same schema; `replay.verify` compares every materialized table
(runs, tasks, attempts, executions, effects, requests) row by row against the store.

  * a store driven through every API path - including recovery and resolve, repeats, refusals,
    a lease found expired by its holder - replays identically, whole and run by run;
  * every journal event type the package can write has a replay handler, and the scenario writes
    every one of them (so a new event without a handler fails here, by name);
  * corrupting the materialized tables of a COPY (wiped, edited, extra, missing rows) is reported
    column by column, and `rebuild` gives the original back exactly;
  * a journal that cannot be replayed is a reported problem, never a silent difference.

Run: python wellforge-plugin/scripts/tests/forgerun-replay.test.py  (a SQLite >= 3.51.3 Python)
"""
import json
import os
import re
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import FakeClock, Store, replay  # noqa: E402

C = T.Checker("forgerun-replay")
ROOT = T.make_tmp()
PKG = os.path.join(T.SCRIPTS, "forgerun")
T0 = "2026-12-06T10:00:00.000000Z"
MATERIALIZED = ("runs", "tasks", "attempts", "executions", "effects", "requests")
PK = {"runs": "run_id", "tasks": "task_id", "attempts": "attempt_id", "executions": "execution_id",
      "effects": "effect_id", "requests": "request_id"}

repo = T.make_repo(ROOT, "r")
clock = FakeClock(T0)
s = Store.open(repo, clock=clock)
sc = T.build_scenario(s, clock)
conn = s._conn


def tables(c):
    """The stored materialized tables, whole, independent of the replay module."""
    out = {}
    for t in MATERIALIZED:
        cur = c.execute("SELECT * FROM %s ORDER BY %s" % (t, PK[t]))
        names = [d[0] for d in cur.description]
        out[t] = [dict(zip(names, r)) for r in cur.fetchall()]
    return out


def copy_db(name):
    """A byte-faithful copy of the store (online backup), opened raw, triggers dropped so the
    test can corrupt what the store itself would refuse to let anyone touch."""
    path = os.path.join(ROOT, name)
    dst = sqlite3.connect(path, isolation_level=None)
    conn.backup(dst)
    for (trg,) in dst.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
        dst.execute("DROP TRIGGER %s" % trg)
    return dst


# ══ what the scenario wrote ══════════════════════════════════════════════════════════════════
ORIGINAL = tables(conn)
C.check("precondition: every materialized table has rows",
        {t: bool(ORIGINAL[t]) for t in MATERIALIZED}, {t: True for t in MATERIALIZED})
C.check("precondition: the scenario drove the paths it claims",
        (sc["expired_error"], sc["dry_changed"], sc["recover_changed"]), ("lease_expired", False, True))
states = {(r["state"], r["state_reason"]) for r in ORIGINAL["attempts"]}
C.true("precondition: attempts ended in every closed way",
       {("succeeded", None), ("failed", None), ("cancelled", None), ("abandoned", "session_ended_without_outcome"),
        ("lost", "session_not_found"), ("lost", "execution_unobservable")} <= states)

# ══ every event type has a handler, and the scenario writes every type (AC-7.1) ═══════════════
emitted = set()
for fname in ("store.py", "recovery.py", "importer.py"):
    with open(os.path.join(PKG, fname), encoding="utf-8") as f:
        emitted |= set(re.findall(r"_journal\(\s*c\s*,[^\"]*?\"([a-z_]+\.[a-z_]+)\"", f.read()))
C.true("the scan finds the producers' event types", len(emitted) >= 20)
written = {r[0] for r in conn.execute("SELECT DISTINCT type FROM journal")}
# schema v3's events (WF-009) are written and replayed by forgerun-v3.test.py, not by this scenario
C.check("the scenario writes every event type the package can write", sorted(emitted - written - set(replay.V3_HANDLERS)), [])
C.check("every event type has a replay handler", sorted(emitted - set(replay.HANDLERS) - set(replay.V3_HANDLERS)), [])
C.check("no handler for an event nobody writes", sorted(set(replay.HANDLERS) - emitted), [])

# ══ a store produced by every API path replays identically (AC-7.1) ═══════════════════════════
res = replay.verify(conn)
C.check("whole store: identical", (res["identical"], res["differences"], res["problems"]),
        (True, [], []))
C.true("whole store: the whole journal was applied",
       res["events"] == conn.execute("SELECT COUNT(*) FROM journal").fetchone()[0])
for name in ("run_a", "run_b", "run_c", "run_d"):
    r = replay.verify(conn, sc[name])
    C.check("%s: identical on its own" % name, (r["identical"], r["differences"], r["problems"]),
            (True, [], []))
rb = replay.rebuild(conn)
C.check("rebuild reproduces every materialized table exactly", rb["tables"], ORIGINAL)
C.check("rebuild applies no event it cannot explain", rb["problems"], [])
C.check("the same input rebuilds the same output (deterministic)", replay.rebuild(conn)["tables"],
        rb["tables"])
C.check("Store.replay is the same verdict", (s.replay()["identical"], s.replay(sc["run_b"])["identical"]),
        (True, True))
C.check("a read through the store leaves no transaction open", conn.in_transaction, False)
C.raises("a run that does not exist", "not_found", lambda: s.replay("nope"))

# the replayed rows are the stored rows, field by field (a few the recovery paths set)
by_state = {(t["state"], t["state_reason"]) for t in rb["tables"]["tasks"]}
C.true("replayed tasks carry the recovery states", {("succeeded", None), ("cancelled", None)} <= by_state)

# ══ corrupted materialized rows in a copy: reported exactly, and rebuilt (AC-7.1) ═════════════
bad = copy_db("wiped.db")
for t in MATERIALIZED:
    bad.execute("DELETE FROM %s" % t)
r = replay.verify(bad)
C.check("wiped tables: not identical", r["identical"], False)
C.check("wiped tables: every stored row is reported missing",
        {t: sum(1 for d in r["differences"] if d["table"] == t and d["kind"] == "missing")
         for t in MATERIALIZED}, {t: len(ORIGINAL[t]) for t in MATERIALIZED})
C.check("wiped tables: rebuild restores them exactly", replay.rebuild(bad)["tables"], ORIGINAL)
bad.close()

bad = copy_db("edited.db")
bad.execute("UPDATE runs SET state = 'open', result = NULL, closed_at = NULL WHERE run_id = ?", (sc["run_a"],))
bad.execute("UPDATE tasks SET lease_token = 99, fence_counter = 0 WHERE task_id = ?", (sc["task_a"],))
bad.execute("UPDATE attempts SET state = 'running', ended_at = NULL WHERE state = 'abandoned'")
bad.execute("UPDATE executions SET harness_state = 'failed' WHERE harness_state = 'succeeded'")
bad.execute("UPDATE effects SET state = 'intended', evidence = NULL WHERE effect_id = 'eff-a1'")
bad.execute("UPDATE requests SET result = '{}' WHERE operation = 'complete'")
bad.execute("INSERT INTO runs (run_id, kind, feature, command, plan_sha256, state, repository_id, created_at) "
            "SELECT 'ghost', kind, feature, command, plan_sha256, state, repository_id, created_at "
            "FROM runs LIMIT 1")
bad.execute("DELETE FROM effects WHERE effect_id = 'eff-e1'")
r = replay.verify(bad)
kinds = {(d["table"], d["kind"]) for d in r["differences"]}
C.true("edited copy: differing rows are named", {("runs", "differs"), ("tasks", "differs"),
                                                  ("attempts", "differs"), ("executions", "differs"),
                                                  ("effects", "differs"), ("requests", "differs")} <= kinds)
C.true("edited copy: the extra row and the missing row are named",
       ("runs", "unexpected") in kinds and ("effects", "missing") in kinds)
d = next(x for x in r["differences"] if x["table"] == "runs" and x["key"] == sc["run_a"])
C.check("a difference names the column, what is stored and what replay says",
        (d["kind"], d["columns"]["state"], d["columns"]["result"]),
        ("differs", {"stored": "open", "replayed": "closed"},
         {"stored": None, "replayed": "completed"}))
C.check("edited copy: rebuild restores every table exactly", replay.rebuild(bad)["tables"], ORIGINAL)
scoped = replay.verify(bad, sc["run_b"])
C.check("verifying one run ignores another run's corruption",
        [d["key"] for d in scoped["differences"] if d["table"] == "runs"], [])
scoped_a = replay.verify(bad, sc["run_a"])
C.check("...and still sees its own", ("runs", sc["run_a"]) in
        {(d["table"], d["key"]) for d in scoped_a["differences"]}, True)
bad.close()

# every materialized table, one column at a time: no column is outside the comparison
for t in MATERIALIZED:
    for (col,) in [(r_[1],) for r_ in conn.execute("PRAGMA table_info(%s)" % t)]:
        if col == PK[t]:
            continue
        one = copy_db("col.db")
        # a native row: the database refuses to touch a historical one (the import suite covers it)
        row_ = [r_ for r_ in ORIGINAL[t] if r_.get("kind") != "historical"][0]
        key = row_[PK[t]]
        now_ = row_[col]
        # a value the column's own CHECK accepts, different from what is stored
        for alt in ("zz-corrupt", "historical", "task", "step", "unknown"):
            if alt == now_:
                continue
            try:
                one.execute("UPDATE %s SET %s = ? WHERE %s = ?" % (t, col, PK[t]), (alt, key))
                break
            except sqlite3.IntegrityError:
                continue
        rr = replay.verify(one)
        C.check("%s.%s: a corrupted value is found" % (t, col),
                [(d["table"], d["key"], sorted(d["columns"])) for d in rr["differences"]],
                [(t, key, [col])])
        one.close()
        os.remove(os.path.join(ROOT, "col.db"))

# ══ a journal that cannot be replayed is a problem, not a difference ══════════════════════════
unk = copy_db("unknown-type.db")
unk.execute("INSERT INTO journal (at, type, run_id, data) VALUES (?, 'mystery.happened', ?, '{}')",
            (T0, sc["run_a"]))
r = replay.verify(unk)
C.check("an event type with no handler is a reported problem", [p["kind"] for p in r["problems"]],
        ["unreplayable_event"])
C.check("...and the verdict is not identical", r["identical"], False)
unk.close()

ghost = copy_db("ghost-update.db")
ghost.execute("INSERT INTO journal (at, type, run_id, task_id, data) VALUES (?, 'task.renewed', ?, 'task-none', ?)",
              (T0, sc["run_a"], json.dumps({"task_id": "task-none", "expires_at": T0})))
r = replay.verify(ghost)
C.check("an event that changes a row the history never created is a problem",
        [p["kind"] for p in r["problems"]], ["event_not_applicable"])
ghost.close()

orphan = copy_db("orphan.db")
orphan.execute("INSERT INTO runtime_events (execution_id, seq, fingerprint, payload, journal_id) "
               "VALUES ('exec-a', 99, 'ff', '{}', 1)")
r = replay.verify(orphan)
C.check("a runtime event no journal event explains is a problem", [p["kind"] for p in r["problems"]],
        ["runtime_event_unexplained"])
orphan.close()

tampered = copy_db("tampered-event.db")
tampered.execute("UPDATE runtime_events SET payload = replace(payload, 'hi', 'HI') WHERE seq = 1")
r = replay.verify(tampered)
C.check("a runtime event whose payload no longer matches its fingerprint is a problem",
        [p["kind"] for p in r["problems"]], ["runtime_event_mismatch"])
tampered.close()

noplan = copy_db("noplan.db")
noplan.execute("DELETE FROM plans")
r = replay.verify(noplan)
C.check("a run whose plan is not stored is a problem", sorted({p["kind"] for p in r["problems"]}),
        ["plan_missing"])
noplan.close()

# ══ a store written by other versions of the journal: the prefix replays too ══════════════════
last = conn.execute("SELECT MAX(id) FROM journal").fetchone()[0]
half = replay.rebuild(conn, upto=last // 2)
C.check("replaying a prefix applies exactly that prefix",
        (half["events"], half["problems"]),
        (conn.execute("SELECT COUNT(*) FROM journal WHERE id <= ?", (last // 2,)).fetchone()[0], []))
C.true("a prefix is a smaller state, not the whole one", half["tables"] != ORIGINAL)

T.cleanup(ROOT)
C.done()
