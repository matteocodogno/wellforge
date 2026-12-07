#!/usr/bin/env python3
"""forgerun historical import (AC-8.1 - AC-8.6, AC-7.5): old traces come in as recorded, read-only,
never reconstructed.

  provenance   a trace is stored as `kind='historical'`, state `closed`, with its ORIGINAL bytes,
               sha256, schema, source path (repository-relative inside the repo) and import time
  no invention no task, attempt, execution, effect or runtime event; no timestamp, state, result,
               approval or field the trace does not carry; absent stays absent
  facts        the trace's own verdicts, rounds, extensions, evals and agents are copied as recorded
               facts flagged `historical`
  idempotent   the same bytes again is a no-op returning the existing run; the same run id with
               other bytes is `conflict`; the source file is never modified
  refusals     too large, not JSON, nested too deeply (on either kind of Python), NaN, not an
               object, unknown schema, shape run-report.py rejects - each `trace_invalid`, nothing
               written
  read-only    every lifecycle mutation of a historical run is `historical_readonly`
  replay       a store holding historical runs replays to exactly its rows
  exports      the original bytes come back unchanged after their hash is checked (corruption is
               `store_corrupted`); the JSONL export lists provenance
  WF-006       the real WF-006 trace is imported and exported byte for byte; a native run recording
               the same rounds/extensions/evals/lifecycle exports them all as a v3 trace

Run: python wellforge-plugin/scripts/tests/forgerun-import.test.py  (a SQLite >= 3.51.3 Python)
"""
import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import FakeClock, Store, canonical, replay  # noqa: E402

C = T.Checker("forgerun-import")
ROOT = T.make_tmp()
T0 = "2026-12-06T10:00:00.000000Z"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
FIX = os.path.join(HERE, "fixtures", "forgerun")
V1_FILES = [os.path.join(REPO_ROOT, "specs", "20260716-terse-mode", "fixtures", "t12", "runs", n)
            for n in ("control-run.json", "terse-run.json", "orphan-run.json")]
V3_FILES = [os.path.join(REPO_ROOT, "scripts", "tests", "fixtures", "pilot-evidence", "feature",
                         "production-ok", ".forge", "runs", "001-search.json"),
            os.path.join(SCRIPTS := os.path.dirname(HERE), "..", "evals", "fixtures", "project",
                         ".forge", "runs", "003-order-history.json")]
V2_FILE = os.path.join(FIX, "v2-trace.json")
WF006 = os.path.join(FIX, "wf006-trace.json")


def load_by_path(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(T.SCRIPTS, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


RUN_REPORT = load_by_path("run_report_oracle", "run-report.py")


def read(path):
    with open(path, "rb") as f:
        return f.read()


def sha(path):
    return hashlib.sha256(read(path)).hexdigest()


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


def dump(c):
    out = {}
    for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"):
        out[t] = [tuple(r) for r in c.execute("SELECT * FROM %s ORDER BY rowid" % t)]
    return out


def counts(c):
    return {t: c.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
            for t in ("runs", "tasks", "attempts", "executions", "effects", "runtime_events",
                      "journal", "requests")}


def facts_of(c, run_id):
    return [json.loads(d) for (d,) in c.execute(
        "SELECT data FROM journal WHERE run_id = ? AND type = 'fact.recorded' ORDER BY id", (run_id,))]


def types_of(c, run_id):
    return [t for (t,) in c.execute("SELECT type FROM journal WHERE run_id = ? ORDER BY id", (run_id,))]


repo = T.make_repo(ROOT, "r")
clock = FakeClock(T0)
s = Store.open(repo, clock=clock)
conn = s._conn
N = [0]


def rid():
    N[0] += 1
    return "imp-%d" % N[0]


# ══ a v3 trace: provenance, original bytes, no invention (AC-8.2) ═════════════════════════════
ORDER = V3_FILES[1]
src_before = read(ORDER)
r = s.import_trace(ORDER, request_id=rid())
run_id = r["run_id"]
row = s.get_run(run_id)
prov = json.loads(row["provenance"])
C.check("a trace without a run_id is named by its file (the .forge/runs/<run_id>.json convention)",
        run_id, "003-order-history")
C.check("recorded as a historical, closed run", (row["kind"], row["state"]), ("historical", "closed"))
C.check("provenance: the sha256 of the original bytes", prov["sha256"], hashlib.sha256(src_before).hexdigest())
C.check("provenance: the trace's schema", prov["schema"], "wellforge-run/v3")
C.check("provenance: the source path (outside the repository: absolute)", prov["source"],
        os.path.abspath(ORDER))
C.check("provenance: the import time from the injected clock", prov["imported_at"], T0)
C.check("the result carries the provenance and says it imported", (r["imported"], r["sha256"], r["schema"]),
        (True, prov["sha256"], "wellforge-run/v3"))
C.check("no plan, no worktree, no close time is invented",
        (row["plan_sha256"], row["worktree"], row["closed_at"]), (None, None, None))
C.check("created_at is the import time, not a start time the row never had", row["created_at"], T0)
C.check("the trace's feature is kept", row["feature"], "003-order-history")
C.check("no result in the trace, none in the row", row["result"], None)
C.check("no tasks", row["tasks"], [])
for table in ("tasks", "attempts", "executions", "effects", "runtime_events"):
    C.check("no %s created by an import" % table, conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0], 0)
C.check("the source file is untouched", read(ORDER), src_before)
ev = types_of(conn, run_id)
C.check("the journal holds the import, its facts and the request record, nothing else",
        sorted(set(ev)), ["fact.recorded", "history.imported", "request.recorded"])
C.check("agents are copied as recorded facts flagged historical",
        [f["data"]["agent"] for f in facts_of(conn, run_id) if f["kind"] == "agent"],
        [a["agent"] for a in json.loads(src_before)["agents"]])
C.true("every fact is flagged historical", all(f.get("historical") is True for f in facts_of(conn, run_id)))
C.check("verdicts are copied per gate",
        sorted((f["data"]["gate"], f["data"]["verdict"]) for f in facts_of(conn, run_id) if f["kind"] == "verdict"),
        sorted(json.loads(src_before)["verdicts"].items()))

# absent fields stay absent: the smallest trace the reader accepts
MIN = write(os.path.join(ROOT, "in", "minimal.json"), '{"schema": "wellforge-run/v1", "run_id": "min-1"}\n')
r = s.import_trace(MIN, request_id=rid())
row = s.get_run("min-1")
C.check("a bare trace: empty feature and command, no result, no times other than the import",
        (row["feature"], row["command"], row["result"], row["closed_at"]), ("", "", None, None))
C.check("a bare trace produces no facts at all", facts_of(conn, "min-1"), [])
C.check("a bare trace's events are the import and the request record",
        types_of(conn, "min-1"), ["history.imported", "request.recorded"])

# ══ v1, v2 and v3 fixtures all import (AC-8.5); a source inside the repository is relative ═════
for label, files in (("v1", V1_FILES), ("v2", [V2_FILE]), ("v3", V3_FILES)):
    for f in files:
        want = json.loads(read(f))
        before = read(f)
        r = s.import_trace(f, request_id=rid())
        row = s.get_run(r["run_id"])
        C.check("%s fixture %s: imported as a closed historical run" % (label, os.path.basename(f)),
                (r["imported"] or f == ORDER, row["kind"], row["state"], r["schema"]),
                (True, "historical", "closed", want["schema"]))
        C.check("%s fixture %s: run id is the trace's own, or its file name" % (label, os.path.basename(f)),
                r["run_id"], want.get("run_id", os.path.splitext(os.path.basename(f))[0]))
        C.check("%s fixture %s: source untouched" % (label, os.path.basename(f)), read(f), before)
v2row = s.get_run(json.loads(read(V2_FILE))["run_id"])
C.check("a trace's own result is the run's result", v2row["result"], "completed")
C.check("a trace's own command and feature are kept", (v2row["command"], v2row["feature"]), ("implement", "002-export"))
C.check("v2 run-level fields are copied as one lifecycle fact",
        [f["data"] for f in facts_of(conn, v2row["run_id"]) if f["kind"] == "lifecycle"],
        [{"plugin_version": "2.40.0", "rigor": "mvp"}])

inside = write(os.path.join(repo, ".forge", "runs", "inside.json"), read(V2_FILE).replace(b"002-export", b"003-inside").replace(b"09-00-00Z-implement-003", b"09-00-01Z-implement-003"))
r = s.import_trace(inside, request_id=rid())
C.check("a source inside the work tree is stored repository-relative", r["source"], ".forge/runs/inside.json")

# ══ importing again (AC-8.4) ═══════════════════════════════════════════════════════════════════
before = dump(conn)
again = s.import_trace(ORDER, request_id=rid())
C.check("the same bytes again return the existing run, imported False", (again["run_id"], again["imported"]),
        ("003-order-history", False))
C.check("...and write nothing at all", dump(conn), before)
C.check("...with the same provenance (first import time kept)", again["imported_at"], T0)
FRESH = write(os.path.join(ROOT, "in", "fresh.json"), '{"schema": "wellforge-run/v1", "run_id": "fresh-1"}\n')
r1 = s.import_trace(FRESH, request_id="imp-fixed")
r2 = s.import_trace(FRESH, request_id="imp-fixed")
C.check("the same request id repeats its recorded result", r1, r2)
C.raises("the request id used with other bytes is a conflict", "conflict",
         lambda: s.import_trace(ORDER, request_id="imp-fixed"))
copy = write(os.path.join(ROOT, "in", "003-order-history.json"), read(ORDER).replace(b"PASS", b"FAIL", 1))
before = dump(conn)
e = C.raises("the same run id with different bytes is a conflict", "conflict",
             lambda: s.import_trace(copy, request_id=rid()))
C.check("...naming both hashes", (e.detail["recorded_sha256"], e.detail["sha256"]), (sha(ORDER), sha(copy)))
C.check("...and the first record is untouched, nothing written", dump(conn), before)
C.check("the conflicting source is unmodified too", read(copy), read(ORDER).replace(b"PASS", b"FAIL", 1))

# ══ refusals: nothing is written (AC-8.5) ══════════════════════════════════════════════════════
def refuse(desc, reason, data, name="bad.json"):
    path = write(os.path.join(ROOT, "bad", name), data)
    snap = dump(conn)
    e = C.raises(desc, "trace_invalid", lambda: s.import_trace(path, request_id=rid()))
    C.check(desc + ": reason", e.detail.get("reason") if e else None, reason)
    C.check(desc + ": nothing written", dump(conn), snap)


refuse("not JSON", "not_json", b"{not json")
refuse("empty file", "not_json", b"")
refuse("not UTF-8", "not_utf8", b'{"schema": "wellforge-run/v1", "run_id": "\xff"}'.replace(b"\\xff", b"\xff"))
refuse("a UTF-8 byte order mark", "not_json", b'\xef\xbb\xbf{"schema": "wellforge-run/v1", "run_id": "x"}')
refuse("a JSON array", "not_an_object", b'[{"schema": "wellforge-run/v1"}]')
refuse("a JSON string", "not_an_object", b'"wellforge-run/v1"')
refuse("NaN in a trace", "not_json", b'{"schema": "wellforge-run/v1", "run_id": "n", "score": NaN}')
refuse("Infinity in a trace", "not_json", b'{"schema": "wellforge-run/v1", "run_id": "n", "score": Infinity}')
refuse("an unknown schema", "unknown_schema", b'{"schema": "wellforge-run/v99", "run_id": "v99"}', "v99.json")
refuse("no schema", "unknown_schema", b'{"run_id": "noschema"}')
refuse("a run id that is not a string", "bad_run_id", b'{"schema": "wellforge-run/v1", "run_id": 7}')
refuse("a run id with a control character", "bad_run_id", b'{"schema": "wellforge-run/v1", "run_id": "a\\nb"}')
snap = dump(conn)
e = C.raises("a path that does not exist", "trace_invalid",
             lambda: s.import_trace(os.path.join(ROOT, "bad", "absent.json"), request_id=rid()))
C.check("...reason unreadable, nothing written", (e.detail["reason"], dump(conn)), ("unreadable", snap))
C.raises("a directory", "trace_invalid", lambda: s.import_trace(ROOT, request_id=rid()))

big = write(os.path.join(ROOT, "bad", "big.json"), b'{"schema": "wellforge-run/v1", "run_id": "big", "pad": "' + b"x" * (4 * 1024 * 1024) + b'"}')
snap = dump(conn)
e = C.raises("a trace over 4 MiB", "trace_invalid", lambda: s.import_trace(big, request_id=rid()))
C.check("...reason too_large, nothing written", (e.detail["reason"], dump(conn)), ("too_large", snap))
edge = b'{"schema": "wellforge-run/v1", "run_id": "edge", "pad": "'
edge = edge + b"x" * (4 * 1024 * 1024 - len(edge) - 2) + b'"}'
C.check("a trace of exactly 4 MiB is accepted", len(edge), 4 * 1024 * 1024)
C.check("...and imported", s.import_trace(write(os.path.join(ROOT, "bad", "edge.json"), edge), request_id=rid())["imported"], True)

# deep nesting: refused the same way whether the parser would have raised RecursionError or, with a
# big thread stack, returned the 100,000-level structure (the answer is ours, decided before parsing)
DEEP = 100000
refuse("100k-deep arrays under the root", "too_deep",
       b'{"schema": "wellforge-run/v1", "run_id": "deep", "x": ' + b"[" * DEEP + b"]" * DEEP + b"}")
refuse("100k-deep objects under the root", "too_deep",
       b'{"schema": "wellforge-run/v1", "run_id": "deep", "x": ' + b'{"a":' * DEEP + b"1" + b"}" * DEEP + b"}")
refuse("a 100k-deep bare array", "too_deep", b"[" * DEEP + b"]" * DEEP)
refuse("unterminated 100k-deep nesting", "too_deep", b"[" * DEEP)
OK_DEEP = b'{"schema": "wellforge-run/v1", "run_id": "ok-deep", "x": ' + b"[" * 40 + b"]" * 40 + b"}"
C.check("brackets inside strings do not count as nesting",
        s.import_trace(write(os.path.join(ROOT, "bad", "strs.json"),
                             b'{"schema": "wellforge-run/v1", "run_id": "strs", "x": "' + b"[" * 5000 + b'"}'),
                       request_id=rid())["imported"], True)
# a depth every parser handles is still refused beyond OUR limit - the same answer on every build
refuse("200 levels (any parser accepts it, the importer's limit does not)", "too_deep",
       b'{"schema": "wellforge-run/v1", "run_id": "d200", "x": ' + b"[" * 200 + b"]" * 200 + b"}")
refuse("one level over the limit (root + 64 arrays)", "too_deep",
       b'{"schema": "wellforge-run/v1", "run_id": "d65", "x": ' + b"[" * 64 + b"]" * 64 + b"}")
C.check("exactly at the limit (root + 63 arrays) is accepted",
        s.import_trace(write(os.path.join(ROOT, "bad", "d64.json"),
                             b'{"schema": "wellforge-run/v1", "run_id": "d64", "x": ' + b"[" * 63 + b"]" * 63 + b"}"),
                       request_id=rid())["imported"], True)
C.check("a trace nested within the limit is accepted",
        s.import_trace(write(os.path.join(ROOT, "bad", "okdeep.json"), OK_DEEP), request_id=rid())["imported"], True)

# a shape run-report.py would drop is refused by ITS rules (loaded by path, not restated here)
rejected = []
tmp_runs = os.path.join(ROOT, "shape")
write(os.path.join(tmp_runs, "x.json"), b'{"schema": "wellforge-run/v1", "run_id": "shape", "agents": "x"}')
kept = RUN_REPORT.load_runs(tmp_runs, "", rejected)
C.check("(oracle) run-report keeps a trace with bad `agents` and notes it", (len(kept), len(rejected)), (1, 1))
r = s.import_trace(os.path.join(tmp_runs, "x.json"), request_id=rid())
C.check("...so the import accepts it, carries run-report's note as a warning, and copies no agents",
        (r["imported"], r["warnings"], [f for f in facts_of(conn, "shape") if f["kind"] == "agent"]),
        (True, ["`agents` is str, not a list \u2014 ignored"], []))

# ══ historical runs refuse every lifecycle mutation (AC-8.3) ═══════════════════════════════════
HID = "003-order-history"
snap = dump(conn)
for desc, call in (
        ("add_task", lambda: s.add_task(request_id=rid(), run_id=HID, ref="T1", ref_kind="task")),
        ("record_fact", lambda: s.record_fact(request_id=rid(), run_id=HID, kind="verdict",
                                              data={"gate": "qe", "verdict": "PASS"})),
        ("close_run", lambda: s.close_run(request_id=rid(), run_id=HID, result="completed")),
        ("resolve to open", lambda: s.resolve(request_id=rid(), run_id=HID, decision="open",
                                              resolved_by="m")),
        ("resolve to closed", lambda: s.resolve(request_id=rid(), run_id=HID, decision="closed",
                                                resolved_by="m", result="completed"))):
    C.raises("%s on a historical run is refused" % desc, "historical_readonly", call)
C.check("...and nothing was written", dump(conn), snap)
for desc, sql in (("UPDATE", "UPDATE runs SET state = 'open' WHERE run_id = '%s'" % HID),
                  ("DELETE", "DELETE FROM runs WHERE run_id = '%s'" % HID)):
    try:
        conn.execute(sql)
        res = "no error"
    except sqlite3.Error as exc:
        res = str(exc)
    C.check("the database itself refuses a raw %s of a historical run" % desc, res, "historical_readonly")
C.check("recovery leaves historical runs alone: nothing to scan, nothing written",
        (s.recover(request_id=rid())["changed"], dump(conn)), (False, snap))
C.raises("a task cannot be claimed on a historical run (it has none)", "not_found",
         lambda: s.claim(request_id=rid(), task_id="task-x", holder="h"))

# ══ replay: a store with historical runs rebuilds to exactly its rows (AC-7.1) ═════════════════
rep = s.replay()
C.check("replay of a store holding historical runs is identical", (rep["identical"], rep["problems"], rep["differences"]),
        (True, [], []))
C.check("replay of one historical run is identical", s.replay(HID)["identical"], True)
rebuilt = replay.rebuild(conn, HID)["tables"]["runs"]
C.check("the rebuilt run row is the stored one (provenance included)",
        rebuilt, [dict(zip([d[1] for d in conn.execute("PRAGMA table_info(runs)")], r)) for r in
                  conn.execute("SELECT * FROM runs WHERE run_id = ?", (HID,))])
# tamper (in a copy, triggers dropped): the stored original no longer matches its hash
bad = os.path.join(ROOT, "tampered.db")
shutil.copy(s.location.path, bad)
tc = sqlite3.connect(bad)
for (name,) in tc.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
    tc.execute("DROP TRIGGER %s" % name)
ev_id, ev_data = tc.execute("SELECT id, data FROM journal WHERE run_id = ? AND type = 'history.imported'", (HID,)).fetchone()
d = json.loads(ev_data)
d["content"] = d["content"].replace("PASS", "FAIL", 1)
tc.execute("UPDATE journal SET data = ? WHERE id = ?", (canonical.dumps(d), ev_id))
tc.commit()
res = replay.verify(tc, HID)
C.check("replay reports an original that no longer matches its hash",
        (res["identical"], [p["kind"] for p in res["problems"]]), (False, ["history_content_mismatch"]))
tc.close()

# ══ exports of a historical run (AC-8.6) ═══════════════════════════════════════════════════════
OUT = os.path.join(ROOT, "out")
os.makedirs(OUT)
for f, run in ((ORDER, "003-order-history"), (V2_FILE, "2026-08-01T09-00-00Z-implement-002-export"),
               (V1_FILES[0], "2026-07-20T10-00-00Z-implement-001-terse-mode"), (V3_FILES[0], "001-search")):
    out = os.path.join(OUT, run + ".json")
    res = s.export_trace(run, out)
    C.check("%s: the export is the original bytes, unchanged" % run, read(out), read(f))
    C.check("%s: it says so, with the recorded hash" % run, (res["original"], res["sha256"], res["bytes"]),
            (True, sha(f), len(read(f))))
    C.check("%s: no temp file left behind" % run, [n for n in os.listdir(OUT) if ".tmp-" in n], [])
    rep_dir = os.path.join(ROOT, "rr-" + run)
    os.makedirs(rep_dir)
    shutil.copy(out, rep_dir)
    C.check("%s: the exported file is read by run-report as before" % run,
            len(RUN_REPORT.load_runs(rep_dir, "", [])), 1)

before = dump(conn)
twice = os.path.join(OUT, "twice.json")
s.export_trace("003-order-history", twice)
C.check("exporting twice gives the same bytes", read(twice), read(ORDER))
C.check("an export changes no row", dump(conn), before)

jp = os.path.join(OUT, "h.jsonl")
s.export_jsonl("003-order-history", jp)
rows = [json.loads(x) for x in read(jp).decode("utf-8").splitlines()]
want_prov = json.loads(s.get_run("003-order-history")["provenance"])
# the store keeps the absolute source path; an export shows the basename and the flag (AC-7.2, L2)
want_prov = dict(want_prov, source=os.path.basename(want_prov["source"]), source_outside_worktree=True)
C.check("the JSONL header marks the run historical and carries its provenance (outside source: basename + flag)",
        rows[0], {"format": "wellforge-runlog/0.1", "schema_version": 2, "run_id": "003-order-history",
                  "plan_sha256": None, "kind": "historical", "provenance": want_prov})
imp = [r for r in rows if r.get("type") == "history.imported"]
C.check("the import event is a record of the export, with the original text", imp[0]["data"]["content"],
        read(ORDER).decode("utf-8"))
C.check("no runtime event lines for a historical run", [r for r in rows if r.get("record") == "runtime_event"], [])
jp2 = os.path.join(OUT, "h2.jsonl")
s.export_jsonl("003-order-history", jp2)
C.check("the JSONL export is deterministic", read(jp), read(jp2))
# the export is a view: replaying its records (not the store) rebuilds the run
records = {"journal": [dict(r, id=r["id"], data=r["data"]) for r in rows[1:] if r.get("record") == "journal"],
           "runtime_events": [], "plans": None}
for r in records["journal"]:
    r.pop("record", None)
rebuilt = replay.apply(records)
C.check("replaying the exported records alone rebuilds the historical run row",
        ([r["run_id"] for r in rebuilt["tables"]["runs"]], rebuilt["problems"]), (["003-order-history"], []))

# corrupted store: the original no longer matches its hash -> store_corrupted, nothing published
s2dir = T.make_repo(ROOT, "r2")
s2 = Store.open(s2dir, clock=FakeClock(T0))
s2.import_trace(ORDER, request_id="c-1")
s2.close()
dbp = Store.open(s2dir, clock=FakeClock(T0))
path = dbp.location.path
dbp.close()
raw = sqlite3.connect(path)
for (name,) in raw.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
    raw.execute("DROP TRIGGER %s" % name)
eid, edata = raw.execute("SELECT id, data FROM journal WHERE type = 'history.imported'").fetchone()
d = json.loads(edata)
d["content"] = d["content"].replace("PASS", "FAIL", 1)
raw.execute("UPDATE journal SET data = ? WHERE id = ?", (canonical.dumps(d), eid))
raw.commit()
raw.close()
s2 = Store.open(s2dir, clock=FakeClock(T0))
pre = os.path.join(OUT, "corrupt.json")
write(pre, b"previous export\n")
e = C.raises("a stored original that no longer matches its hash is store_corrupted", "store_corrupted",
             lambda: s2.export_trace("003-order-history", pre))
C.check("...and the previous file is left as it was", read(pre), b"previous export\n")
C.check("...naming the recorded and the actual hash",
        (e.detail["actual"] != sha(ORDER), sha(ORDER) in e.detail["recorded"]), (True, True))
s2.close()

# an export never lands on the file it was imported from
src_copy = write(os.path.join(repo, ".forge", "runs", "guard.json"), read(V2_FILE).replace(b"002-export", b"004-guard").replace(b"09-00-00Z", b"09-00-02Z"))
s.import_trace(src_copy, request_id=rid())
g_before = read(src_copy)
st_before = os.stat(src_copy)
try:
    s.export_trace("2026-08-01T09-00-02Z-implement-004-guard", src_copy)
    guard = "no error"
except ValueError as exc:
    guard = "ValueError"
C.check("exporting onto the imported source file is refused", guard, "ValueError")
C.check("...and the source is the same file with the same bytes",
        (read(src_copy), os.stat(src_copy).st_ino), (g_before, st_before.st_ino))

# ══ the WF-006 trace (AC-7.5): history kept, not normalized ═════════════════════════════════════
W = json.loads(read(WF006))
WID = W["run_id"]
_wd = os.path.join(ROOT, "wf006-oracle")
os.makedirs(_wd)
shutil.copy(WF006, _wd)
_notes = []
C.check("(fixture) run-report reads the real trace as it is, with nothing ignored or rejected",
        (len(RUN_REPORT.load_runs(_wd, "", _notes)), _notes), (1, []))
C.check("(fixture) no local path or personal address in it", [m for m in (b"/Users/", b"/home/", b"@") if m in read(WF006)], [])
C.check("(fixture) the history is intact: 5 rounds against a cap of 2, 3 extensions, 4 evals, 5 lifecycle events",
        (W["fix_rounds"]["used"], W["fix_rounds"]["cap"], len(W["fix_rounds"]["extensions"]),
         [(e["verdict"], e["score"]) for e in W["eval_history"]], [e["event"] for e in W["lifecycle"]]),
        (5, 2, 3, [("FAIL", 72.7), ("PASS", 84.5), ("PASS", 88.2), ("PASS", 86.4)],
         ["closed", "reopened by revert (guard's sanctioned path)", "closed",
          "reopened by revert (guard's sanctioned path) for the post-close CI correction", "closed"]))
src_w = read(WF006)
r = s.import_trace(WF006, request_id=rid())
C.check("imported", (r["run_id"], r["imported"], r["schema"]), (WID, True, "wellforge-run/v3"))
row = s.get_run(WID)
C.check("the recorded result and no invented state", (row["kind"], row["state"], row["result"], row["closed_at"]),
        ("historical", "closed", "completed", None))
fw = facts_of(conn, WID)
by = {}
for f in fw:
    by.setdefault(f["kind"], []).append(f["data"])
C.check("the five fix rounds against the cap of two are one recorded fact", by["fix_round"], [{"cap": 2, "used": 5}])
C.check("every extension is copied whole: who, when, scope, provenance, ratification",
        by["extension"], W["fix_rounds"]["extensions"])
C.check("the failed evaluation is kept, in order, with its score",
        [(e["attempt"], e["verdict"], e["score"]) for e in by["eval_attempt"]],
        [(1, "FAIL", 72.7), (2, "PASS", 84.5), (3, "PASS", 88.2), (4, "PASS", 86.4)])
C.check("the lifecycle (closed / reopened by revert / closed ...) is copied in order",
        [e for d in by["lifecycle"] if "events" in d for e in d["events"]], W["lifecycle"])
C.check("every agent entry is copied", len(by["agent"]), len(W["agents"]))
C.check("an entry that is not an object (a string env fault) is not copied and is listed as skipped",
        (r["skipped"], "env_fault" in by), ([{"field": "env_faults[0]", "reason": "not an object"}], False))
C.true("every fact is flagged historical", all(f.get("historical") is True for f in fw))
C.check("nothing the trace lacks was made: no task, attempt, execution, effect or runtime event",
        [conn.execute("SELECT COUNT(*) FROM %s WHERE %s IN (SELECT task_id FROM tasks WHERE run_id = ?)"
                      % ("attempts", "task_id"), (WID,)).fetchone()[0], len(s.get_run(WID)["tasks"])], [0, 0])
w_out = os.path.join(OUT, "wf006.json")
res = s.export_trace(WID, w_out)
C.check("its export is the original, byte for byte, not normalized or rewritten", read(w_out), src_w)
C.check("...and the source file never changed", read(WF006), src_w)
C.check("...the hash in the result is the original's", res["sha256"], hashlib.sha256(src_w).hexdigest())
C.check("replay still identical", s.replay()["identical"], True)

# ══ a NATIVE run recording the same history exports it all as a v3 trace (AC-7.5) ═══════════════
plan_file = T.PLAN_FILE
clock.advance(60)
run = s.create_run(request_id=rid(), feature=W["feature"], command=W["command"], plan_path=plan_file)["run_id"]
fact = lambda kind, data: s.record_fact(request_id=rid(), run_id=run, kind=kind, data=data)  # noqa: E731
fact("lifecycle", {"plugin_version": W["plugin_version"], "rigor": W["rigor"], "terse": W["terse"],
                   "rigor_recorded": W["rigor_recorded"], "control_run_id": W["control_run_id"],
                   "security": W["security"], "collision_events": W["collision_events"]})
for a in W["agents"]:
    fact("agent", a)
fact("fix_round", {"used": W["fix_rounds"]["used"], "cap": W["fix_rounds"]["cap"]})
for x in W["fix_rounds"]["extensions"]:
    fact("extension", x)
for e in W["eval_history"]:
    fact("eval_attempt", e)
for e in W["lifecycle"]:
    fact("lifecycle", {"events": [e]})
for gate, v in W["verdicts"].items():
    fact("verdict", {"gate": gate, "verdict": v})
for gate, v in W["revisions"].items():
    fact("revision", {"gate": gate, "sha": v})
for d in W["drift_events"]:
    fact("drift_event", d)
C.raises("the open native run is not exported as a trace", "run_open",
         lambda: s.export_trace(run, os.path.join(OUT, "native-open.json")))
s.close_run(request_id=rid(), run_id=run, result=W["result"])
n_out = os.path.join(OUT, "native.json")
nres = s.export_trace(run, n_out)
N_TRACE = json.loads(read(n_out))
C.check("nothing was skipped", nres["skipped"], [])
C.check("5 fix rounds against the cap of 2 and the 3 extensions (who, when, scope) are all there",
        N_TRACE["fix_rounds"], W["fix_rounds"])
C.check("the failed evaluation and every later attempt are kept, not collapsed into the latest verdict",
        N_TRACE["eval_history"], W["eval_history"])
C.check("the latest verdict is also there, beside the history", (N_TRACE["verdicts"], N_TRACE["revisions"]),
        (W["verdicts"], W["revisions"]))
C.check("closed, reopened-by-revert, closed, reopened-by-revert, closed - in order", N_TRACE["lifecycle"], W["lifecycle"])
C.check("agents, drift events and run-level fields", ([N_TRACE[k] for k in ("agents", "drift_events", "plugin_version", "rigor", "terse")]),
        [W["agents"], W["drift_events"], W["plugin_version"], W["rigor"], W["terse"]])
C.check("an authorization is a recorded claim: the extension carries its who, not a verification",
        [(x["granted_by"], x["granted"]) for x in N_TRACE["fix_rounds"]["extensions"]],
        [("maintainer", "2026-12-05")] * 3)
nd = os.path.join(ROOT, "rr-native")
os.makedirs(nd)
shutil.copy(n_out, nd)
C.check("run-report accepts the native export", len(RUN_REPORT.load_runs(nd, "", [])), 1)
C.check("replay identical with native and historical runs together", s.replay()["identical"], True)

C.done()
