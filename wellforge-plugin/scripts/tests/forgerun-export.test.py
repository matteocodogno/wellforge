#!/usr/bin/env python3
"""forgerun exports: derived files, never state (AC-7.2, AC-7.3, AC-7.4).

  JSONL    one canonical JSON object per line from ONE read snapshot: a header (format, schema
           version, run, plan, kind), the run's journal events in id order, then its runtime
           events in (execution_id, seq) order. No export time, no host data: the same state
           exported twice is the same bytes. During writes by another process the file is a
           consistent prefix of the journal and replays to exactly the state as of that prefix.
  trace    a `wellforge-run/v3` trace built from the run row and its recorded facts; absent stays
           absent; an open run is `run_open`; accepted by run-report.py's `load_runs` and read by
           forge-state.py to the same verdicts and done gate as a hand-written trace (both
           loaded by path - nothing of their rules is restated here).
  publish  temp file in the target directory, fsync, rename, fsync the directory; an exception
           before the rename leaves the previous file or none and touches no operational state.

Run: python wellforge-plugin/scripts/tests/forgerun-export.test.py  (a SQLite >= 3.51.3 Python)
"""
import importlib.util
import json
import os
import stat
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
try:
    import yaml  # noqa: F401
except ImportError:
    sys.stderr.write(
        "forgerun-export needs pyyaml: forge-state.py reads spec frontmatter with it, and without it\n"
        "the done gate this suite asserts silently reads as production tier. Run it with\n"
        "`uv run --managed-python --python 3.13 --with pyyaml python <suite>` (or a venv with pyyaml).\n")
    sys.exit(2)
from forgerun import FakeClock, Store, canonical, export, hooks, replay  # noqa: E402

C = T.Checker("forgerun-export")
ROOT = T.make_tmp()
T0 = "2026-12-06T10:00:00.000000Z"
OUT = os.path.join(ROOT, "out")
os.makedirs(OUT)


def load_by_path(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(T.SCRIPTS, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


RUN_REPORT = load_by_path("run_report_oracle", "run-report.py")
FORGE_STATE = load_by_path("forge_state_oracle", "forge-state.py")

repo = T.make_repo(ROOT, "r")
clock = FakeClock(T0)
s = Store.open(repo, clock=clock)
conn = s._conn
sc = T.build_scenario(s, clock)
RUN = sc["run_a"]


def read(path):
    with open(path, "rb") as f:
        return f.read()


def lines(path):
    return [json.loads(x) for x in read(path).decode("utf-8").splitlines()]


def dump(c):
    """Every row of every table: what an export must leave exactly as it found it."""
    out = {}
    for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"):
        out[t] = [tuple(r) for r in c.execute("SELECT * FROM %s ORDER BY rowid" % t)]
    return out


# ══ JSONL: shape and determinism (AC-7.2) ═════════════════════════════════════════════════════
before = dump(conn)
p1 = os.path.join(OUT, "a.jsonl")
res = s.export_jsonl(RUN, p1)
C.check("exporting changes no row of the store", dump(conn), before)
raw = read(p1)
rows = lines(p1)
plan_sha = conn.execute("SELECT plan_sha256 FROM runs WHERE run_id = ?", (RUN,)).fetchone()[0]
C.check("the header names the format, the store schema, the run, its plan and its kind", rows[0],
        {"format": "wellforge-runlog/0.1", "schema_version": 1, "run_id": RUN, "plan_sha256": plan_sha,
         "kind": "native"})
C.check("every line is canonical JSON", [x.decode("utf-8") == canonical.dumps(json.loads(x))
                                          for x in raw.splitlines()].count(False), 0)
C.true("the file ends with exactly one newline", raw.endswith(b"\n") and not raw.endswith(b"\n\n"))
kinds = [r.get("record") for r in rows[1:]]
n_j = kinds.count("journal")
C.check("after the header: all journal events, then all runtime events",
        kinds, ["journal"] * n_j + ["runtime_event"] * (len(kinds) - n_j))
jr = [r for r in rows if r.get("record") == "journal"]
want_ids = [r[0] for r in conn.execute("SELECT id FROM journal WHERE run_id = ? ORDER BY id", (RUN,))]
C.check("the run's journal events, in id order, and no other run's", [r["id"] for r in jr], want_ids)
C.check("a journal line carries the whole event",
        sorted(jr[0]), ["at", "attempt_id", "data", "id", "record", "request_id", "run_id", "task_id", "type"])
C.check("event data is the event's own JSON, parsed", jr[0]["data"],
        json.loads(conn.execute("SELECT data FROM journal WHERE id = ?", (jr[0]["id"],)).fetchone()[0]))
rt = [r for r in rows if r.get("record") == "runtime_event"]
C.check("runtime events in (execution_id, seq) order", [(r["execution_id"], r["seq"]) for r in rt],
        sorted((r["execution_id"], r["seq"]) for r in rt))
C.check("the run's runtime events are all there", len(rt), conn.execute(
    "SELECT COUNT(*) FROM runtime_events WHERE execution_id IN (SELECT e.execution_id FROM executions e "
    "JOIN attempts a ON a.attempt_id = e.attempt_id JOIN tasks t ON t.task_id = a.task_id "
    "WHERE t.run_id = ?)", (RUN,)).fetchone()[0])
C.check("a runtime event line: key, fingerprint, journal event, payload",
        sorted(rt[0]), ["execution_id", "fingerprint", "journal_id", "payload", "record", "seq"])
C.check("the result names what was written",
        (res["run_id"], res["path"], res["bytes"], res["sha256"], res["events"], res["runtime_events"],
         res["last_journal_id"]),
        (RUN, p1, len(raw), canonical.digest(raw), n_j, len(rt), want_ids[-1]))
text = raw.decode("utf-8")
for forbidden in ("exported", "hostname", "export_at", "generated"):
    C.check("no export time or host data (%s)" % forbidden, forbidden in text, False)
C.check("every timestamp in the file is one the events recorded (the fake clock's days)",
        sorted({m for m in __import__("re").findall(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", text)}),
        ["2026-12-06"])

clock.advance(86400)  # the export does not read the clock
p2 = os.path.join(OUT, "sub", "deeper", "b.jsonl")
s.export_jsonl(RUN, p2)
C.check("the same state exported twice is the same bytes (another day, another directory)",
        read(p2), raw)
s2 = Store.open(repo, clock=FakeClock("2031-01-01T00:00:00.000000Z"))
p3 = os.path.join(OUT, "c.jsonl")
s2.export_jsonl(RUN, p3)
C.check("...from another connection and another clock", read(p3), raw)
s2.close()
pb = os.path.join(OUT, "d.jsonl")
s.export_jsonl(sc["run_b"], pb)
C.check("an export of another run is another file", read(pb) != raw, True)
C.check("a run with no runtime events exports its journal only",
        [r.get("record") for r in lines(pb)[1:]].count("runtime_event"), 0)
C.raises("an unknown run", "not_found", lambda: s.export_jsonl("nope", os.path.join(OUT, "nope.jsonl")))
C.check("a refused export published nothing", os.path.exists(os.path.join(OUT, "nope.jsonl")), False)
C.check("an open run exports its journal (only the v3 trace refuses it)",
        s.export_jsonl(sc["run_d"], os.path.join(OUT, "open.jsonl"))["events"] > 0, True)

# ── an export replays to the store's own state (a consistent prefix, nothing torn) ───────────
def records(path):
    rows_ = lines(path)
    jr_ = [{k: v for k, v in r.items() if k != "record"} for r in rows_ if r.get("record") == "journal"]
    rt_ = [{k: v for k, v in r.items() if k != "record"} for r in rows_ if r.get("record") == "runtime_event"]
    return {"journal": jr_, "runtime_events": rt_, "plans": None}


from_export = replay.apply(records(p1))
C.check("replaying the export gives the store's rows for the run (no problems)",
        (from_export["problems"], from_export["tables"]),
        ([], replay.rebuild(conn, RUN)["tables"]))

# ── editing an export changes nothing; nothing reads it back (AC-7.4) ────────────────────────
tampered = os.path.join(OUT, "tampered.jsonl")
with open(tampered, "wb") as f:
    f.write(raw.replace(b'"state":"closed"', b'"state":"open"'))
C.check("an edited export is just a file: the store still replays identically",
        (s.replay()["identical"], dump(conn) == before), (True, True))
src = "".join(open(os.path.join(T.SCRIPTS, "forgerun", n_), encoding="utf-8").read()
              for n_ in sorted(os.listdir(os.path.join(T.SCRIPTS, "forgerun"))) if n_.endswith(".py"))
C.true("the package has no import-from-export path", "def import_jsonl" not in src and "read_export" not in src)

# ══ the concurrent writer: the export is a consistent prefix (AC-7.2) ═════════════════════════
crun = s.create_run(request_id="cw-run", feature="005-export", command="implement",
                    plan_bytes=read(T.PLAN_FILE))["run_id"]
ctask = s.add_task(request_id="cw-task", run_id=crun, ref="t", ref_kind="task")["task_id"]
cc = s.claim(request_id="cw-claim", task_id=ctask, holder="w", duration_s=86400)
s.bind_execution(request_id="cw-bind", task_id=ctask, holder="w", token=cc["token"],
                 execution_id="exec-live", session_id="sess-live")
N = 150
child = T.spawn(["export-writer", repo, json.dumps({"n": N, "run_id": crun, "execution_id": "exec-live",
                                                     "first_seq": 0})], stdin=True)
C.check("the writer is ready", child.stdout.readline().strip(), "ready")
child.stdin.write("go\n")
child.stdin.flush()
seen_prefixes = set()
bad = []
exports = 0
path = os.path.join(OUT, "live.jsonl")
while True:
    finished = child.poll() is not None  # decided BEFORE exporting: one more export after it ends
    s.export_jsonl(crun, path)
    exports += 1
    rows_ = lines(path)
    ids = [r["id"] for r in rows_ if r.get("record") == "journal"]
    last = ids[-1]
    seen_prefixes.add(last)
    all_ids = [r[0] for r in conn.execute("SELECT id FROM journal WHERE run_id = ? AND id <= ? ORDER BY id",
                                          (crun, last))]
    got = replay.apply(records(path))
    want = replay.rebuild(conn, crun, upto=last)
    if ids != all_ids or got["problems"] or got["tables"] != want["tables"] or want["problems"]:
        bad.append((last, ids == all_ids, got["problems"][:2], got["tables"] == want["tables"]))
    if finished:
        break
C.check("every export taken during writes is a contiguous prefix that replays to the state as of "
        "that prefix", bad, [])
out, err = child.communicate()
C.check("the writer finished", (child.returncode, json.loads(out.strip().splitlines()[-1])), (0, {"done": N}))
final = lines(path)
C.check("the last export holds every write", sum(1 for r in final if r.get("record") == "runtime_event"), N)
C.true("the export ran while the other process wrote (more than one prefix seen)",
       len(seen_prefixes) > 1)
C.check("the finished store replays identically", s.replay(crun)["identical"], True)

# ══ atomic publish (AC-7.4) ═══════════════════════════════════════════════════════════════════
calls = []
real_fsync, real_replace = os.fsync, os.replace


def spy_fsync(fd):
    calls.append("fsync:dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "fsync:file")
    return real_fsync(fd)


def spy_replace(a, b):
    calls.append("replace")
    return real_replace(a, b)


os.fsync, os.replace = spy_fsync, spy_replace
try:
    s.export_jsonl(RUN, os.path.join(OUT, "ordered.jsonl"))
finally:
    os.fsync, os.replace = real_fsync, real_replace
C.check("publish: fsync the temp file, rename it into place, fsync the directory, in that order",
        calls[-3:], ["fsync:file", "replace", "fsync:dir"])
C.check("...with one rename", calls.count("replace"), 1)

target = os.path.join(OUT, "atomic.jsonl")
s.export_jsonl(RUN, target)
previous = read(target)
snap = dump(conn)
seen = {}


def boom():
    seen["names"] = sorted(os.listdir(OUT))
    seen["target"] = read(target) if os.path.exists(target) else None
    raise OSError("disk fell over")


hooks.install("mid_export_before_rename", boom)
try:
    try:
        s.export_jsonl(sc["run_b"], target)
        failure = None
    except OSError as exc:
        failure = str(exc)
finally:
    hooks.clear()
C.check("the failure reached the caller", failure, "disk fell over")
tmp = [n_ for n_ in seen["names"] if n_.startswith("atomic.jsonl.tmp-")]
C.check("while publishing, the new bytes sit in a temp file in the target's directory (one)", len(tmp), 1)
C.check("...and the target still holds the previous export", seen["target"], previous)
C.check("afterwards the previous file is untouched", read(target), previous)
C.check("...the temp file is gone", [n_ for n_ in os.listdir(OUT) if ".tmp-" in n_], [])
C.check("...and no operational state changed", dump(conn), snap)

fresh = os.path.join(OUT, "never-written.jsonl")
hooks.install("mid_export_before_rename", boom)
try:
    try:
        s.export_jsonl(RUN, fresh)
    except OSError:
        pass
finally:
    hooks.clear()
C.check("an interrupted first export leaves no file at all", (os.path.exists(fresh),
        [n_ for n_ in os.listdir(OUT) if ".tmp-" in n_]), (False, []))
s.export_jsonl(RUN, fresh)
C.check("regenerating after an interruption works", read(fresh), raw)
with open(fresh, "wb") as f:
    f.write(b"half a file")
s.export_jsonl(RUN, fresh)
C.check("an existing file is replaced whole", read(fresh), raw)
C.true("a published file is not executable", not os.stat(fresh).st_mode & 0o111)
for guarded in (s.location.path, s.location.path + "-wal"):
    try:
        s.export_jsonl(RUN, guarded)
        got = "written"
    except ValueError:
        got = "refused"
    C.check("an export never overwrites the store's own file (%s)" % os.path.basename(guarded), got, "refused")
C.check("...and the store still opens", Store.open(repo).replay()["identical"], True)

# ══ the v3 trace (AC-7.3) ═════════════════════════════════════════════════════════════════════
tclock = FakeClock("2026-12-06T12:00:00.123456Z")
ts = Store.open(repo, clock=tclock)
PLAN = read(T.PLAN_FILE)
RR = {"n": 0}


def rid():
    RR["n"] += 1
    return "tr-%d" % RR["n"]


def finish_run(feature, command, facts, result="completed", tasks=1):
    """A native run with finished tasks and the given (kind, data) facts, closed."""
    run_id = ts.create_run(request_id=rid(), feature=feature, command=command, plan_bytes=PLAN)["run_id"]
    for i in range(tasks):
        t = ts.add_task(request_id=rid(), run_id=run_id, ref="t%d" % i, ref_kind="task")["task_id"]
        c = ts.claim(request_id=rid(), task_id=t, holder="w")
        ts.bind_execution(request_id=rid(), task_id=t, holder="w", token=c["token"],
                          execution_id="x-%s-%d" % (run_id, i))
        ts.complete(request_id=rid(), task_id=t, holder="w", token=c["token"], outcome="succeeded")
    for kind, data in facts:
        tclock.advance(1)
        ts.record_fact(request_id=rid(), run_id=run_id, kind=kind, data=data)
    tclock.advance(2.5)
    ts.close_run(request_id=rid(), run_id=run_id, result=result)
    return run_id


def run_row(run_id):
    cur = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,))
    return dict(zip([d[0] for d in cur.description], cur.fetchone()))


def secs(ts_):
    return ts_[:19] + "Z"


FACTS = [
    ("lifecycle", {"plugin_version": "2.80.0", "rigor": "production", "terse": False}),
    ("lifecycle", {"security": {"matched_rules": ["always_at_tier:production"], "dispatched": True}}),
    ("agent", {"agent": "backend-dev", "tasks": ["T1"], "outcome": "completed", "commits": ["abc1234"]}),
    ("agent", {"agent": "quality-engineer", "outcome": "FAIL"}),
    ("verdict", {"gate": "qe", "verdict": "FAIL"}),
    ("fix_round", {"used": 1, "cap": 2}),
    ("agent", {"agent": "quality-engineer", "outcome": "PASS"}),
    ("verdict", {"gate": "qe", "verdict": "PASS"}),
    ("verdict", {"gate": "security", "verdict": "PASS"}),
    ("eval_attempt", {"round": 1, "verdict": "FAIL", "score": 72.7}),
    ("fix_round", {"used": 5, "cap": 2}),
    ("extension", {"round": 3, "granted": "2026-12-05", "who": "maintainer", "scope": "qe+eval",
                   "defects": ["a"]}),
    ("extension", {"round": 4, "granted": "2026-12-06", "who": "maintainer", "scope": "eval",
                   "defects": ["b", "c"]}),
    ("eval_attempt", {"round": 2, "verdict": "PASS", "score": 84.5}),
    ("eval_attempt", {"round": 3, "verdict": "PASS", "score": 88.2}),
    ("eval_attempt", {"round": 4, "verdict": "PASS", "score": 86.4}),
    ("agent", {"agent": "evaluator", "outcome": "PASS", "score": 86.4}),
    ("verdict", {"gate": "eval", "verdict": "PASS"}),
    ("revision", {"gate": "qe", "sha": "9f2c1ab"}),
    ("revision", {"gate": "security", "sha": "9f2c1ab"}),
    ("revision", {"gate": "eval", "sha": "77aa0cd"}),
    ("drift_event", {"agent": "backend-dev", "artifact": "plan.md", "summary": "x", "resolved": True}),
    ("env_fault", {"agent": "frontend-dev", "class": "secret env", "detail": "empty", "resolved_by": "re-ran"}),
]
FEATURE = "001-trace"
full = finish_run(FEATURE, "implement", FACTS)
tp = os.path.join(OUT, "trace-full.json")
before = dump(conn)
tres = ts.export_trace(full, tp)
C.check("the trace export changes no row of the store", dump(conn), before)
row = run_row(full)
EXPECTED = {
    "schema": "wellforge-run/v3", "run_id": full, "command": "implement", "feature": FEATURE,
    "started": secs(row["created_at"]), "finished": secs(row["closed_at"]), "result": "completed",
    "plugin_version": "2.80.0", "rigor": "production", "terse": False,
    "security": {"matched_rules": ["always_at_tier:production"], "dispatched": True},
    "agents": [{"agent": "backend-dev", "tasks": ["T1"], "outcome": "completed", "commits": ["abc1234"]},
               {"agent": "quality-engineer", "outcome": "FAIL"},
               {"agent": "quality-engineer", "outcome": "PASS"},
               {"agent": "evaluator", "outcome": "PASS", "score": 86.4}],
    "verdicts": {"qe": "PASS", "security": "PASS", "eval": "PASS"},
    "fix_rounds": {"used": 5, "cap": 2, "extensions": [
        {"round": 3, "granted": "2026-12-05", "who": "maintainer", "scope": "qe+eval", "defects": ["a"]},
        {"round": 4, "granted": "2026-12-06", "who": "maintainer", "scope": "eval", "defects": ["b", "c"]}]},
    "revisions": {"qe": "9f2c1ab", "security": "9f2c1ab", "eval": "77aa0cd"},
    "eval_history": [{"round": 1, "verdict": "FAIL", "score": 72.7}, {"round": 2, "verdict": "PASS", "score": 84.5},
                     {"round": 3, "verdict": "PASS", "score": 88.2}, {"round": 4, "verdict": "PASS", "score": 86.4}],
    "drift_events": [{"agent": "backend-dev", "artifact": "plan.md", "summary": "x", "resolved": True}],
    "env_faults": [{"agent": "frontend-dev", "class": "secret env", "detail": "empty", "resolved_by": "re-ran"}],
}
got = json.loads(read(tp))
C.check("the trace maps each recorded fact to its v3 field", got, EXPECTED)
C.check("failed rounds and the extensions (who, when, scope) are kept, not collapsed to the latest",
        (len(got["eval_history"]), got["eval_history"][0]["verdict"], got["fix_rounds"]["extensions"][0]["who"]),
        (4, "FAIL", "maintainer"))
C.check("timestamps are the recorded ones at the trace's one-second resolution",
        (got["started"], got["finished"]), ("2026-12-06T12:00:00Z", "2026-12-06T12:00:25Z"))
C.check("the result names the path, size, hash and skipped facts",
        (tres["run_id"], tres["path"], tres["bytes"], tres["sha256"], tres["skipped"]),
        (full, tp, len(read(tp)), canonical.digest(read(tp)), []))
tp2 = os.path.join(OUT, "trace-full-2.json")
tclock.advance(99999)
ts.export_trace(full, tp2)
C.check("the same state exported twice is the same bytes", read(tp2), read(tp))
C.true("the trace file is stable: sorted keys, one trailing newline",
       read(tp).decode("utf-8") == json.dumps(got, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
for bad_key in ("tokens", "cost_usd", "rigor_recorded", "control_run_id", "collision_events", "plan_sha256"):
    C.check("nothing is invented: %s stays absent" % bad_key, bad_key in got, False)

# absent stays absent: a run with nothing recorded but its agents
lean = finish_run("002-lean", "spike", [("agent", {"agent": "main", "outcome": "completed"})], "partial")
lp = os.path.join(OUT, "trace-lean.json")
ts.export_trace(lean, lp)
lrow = run_row(lean)
C.check("a run that recorded little exports little (no verdicts, rounds, revisions, history)",
        json.loads(read(lp)),
        {"schema": "wellforge-run/v3", "run_id": lean, "command": "spike", "feature": "002-lean",
         "started": secs(lrow["created_at"]), "finished": secs(lrow["closed_at"]), "result": "partial",
         "agents": [{"agent": "main", "outcome": "completed"}]})
bare = finish_run("003-bare", "triage", [])
bp = os.path.join(OUT, "trace-bare.json")
ts.export_trace(bare, bp)
C.check("a run with no facts has no `agents` either (an empty list would claim none ran)",
        sorted(json.loads(read(bp))), ["command", "feature", "finished", "result", "run_id", "schema", "started"])
ext_only = finish_run("004-ext", "implement", [("extension", {"round": 3, "granted": "2026-12-05"})])
ep = os.path.join(OUT, "trace-ext.json")
ts.export_trace(ext_only, ep)
C.check("an extension with no recorded counts exports the extension and no counts",
        json.loads(read(ep))["fix_rounds"], {"extensions": [{"round": 3, "granted": "2026-12-05"}]})

# facts the mapping cannot use are reported, not guessed at, and stay in the JSONL export
odd = finish_run("005-odd", "implement", [
    ("verdict", {"gate": "vibes", "verdict": "PASS"}), ("verdict", {"gate": "qe"}),
    ("revision", {"gate": "qe", "sha": 5}), ("fix_round", {"used": "five", "cap": True}),
    ("lifecycle", {"mood": "fine", "rigor": "mvp"}), ("verdict", {"gate": "qe", "verdict": "PASS"})])
op = os.path.join(OUT, "trace-odd.json")
ores = ts.export_trace(odd, op)
oj = json.loads(read(op))
C.check("only the usable facts are mapped", (oj["verdicts"], oj["rigor"], "revisions" in oj, "fix_rounds" in oj),
        ({"qe": "PASS"}, "mvp", False, False))
C.check("each unusable fact is named in the result",
        sorted((x["kind"], x["reason"].split(":")[0]) for x in ores["skipped"]),
        [("fix_round", "cap"), ("fix_round", "used"), ("lifecycle", "mood"), ("revision", "sha"),
         ("verdict", "gate"), ("verdict", "verdict")])
ojl = os.path.join(OUT, "odd.jsonl")
ts.export_jsonl(odd, ojl)
C.check("...and every one of them is still in the journal export",
        sum(1 for r in lines(ojl) if r.get("type") == "fact.recorded"), 6)

# an open run is never presented as a finished trace
open_run = ts.create_run(request_id=rid(), feature="006-open", command="implement", plan_bytes=PLAN)["run_id"]
opath = os.path.join(OUT, "trace-open.json")
e = C.raises("an open run is run_open", "run_open", lambda: ts.export_trace(open_run, opath))
C.check("...with its state in the detail", e.detail.get("state") if e else None, "open")
C.check("...and nothing written", [n_ for n_ in os.listdir(OUT) if "trace-open" in n_], [])
waiting = ts.create_run(request_id=rid(), feature="007-wait", command="implement", plan_bytes=PLAN)["run_id"]
ts.recover(request_id=rid(), requested_plans={waiting: "0" * 64})
C.raises("a run waiting in recovery is run_open too", "run_open", lambda: ts.export_trace(waiting, opath))
ts.resolve(request_id=rid(), run_id=waiting, decision="closed", result="escalated", resolved_by="h")
C.check("...and exportable once a human has closed it",
        json.loads((ts.export_trace(waiting, opath), read(opath))[1])["result"], "escalated")
C.raises("an unknown run", "not_found", lambda: ts.export_trace("nope", opath))

# ── the oracles: today's readers accept it and read it as they read a hand-written trace ─────
def forge_state_view(root, runs):
    """forge-state.py's own build(): the verdicts, done gate and run count for the feature."""
    runs_dir = os.path.join(root, ".forge", "runs")
    os.makedirs(runs_dir, exist_ok=True)
    for name, body in runs.items():
        with open(os.path.join(runs_dir, name), "wb") as f:
            f.write(body)
    env = FORGE_STATE.build(os.path.join(root, "specs"), runs_dir, "", root)
    return env["problems"], [{k: f[k] for k in ("slug", "verdicts", "done_gate", "runs")}
                             for f in env["features"] if f["slug"] == FEATURE]


def feature_repo(name, tasks_done=True):
    d = T.make_repo(ROOT, name)
    fdir = os.path.join(d, "specs", FEATURE)
    os.makedirs(fdir)
    with open(os.path.join(fdir, "spec.md"), "w") as f:
        f.write("---\nstatus: in-progress\nrigor: mvp\n---\n\n# spec\n")
    with open(os.path.join(fdir, "tasks.md"), "w") as f:
        f.write("---\nspec: 1\n---\n\n- [%s] T1: one\n" % ("x" if tasks_done else " "))
    return d


loaded, rejected = None, []
rd = os.path.join(ROOT, "runs-dir")
os.makedirs(rd)
with open(os.path.join(rd, full + ".json"), "wb") as f:
    f.write(read(tp))
loaded = RUN_REPORT.load_runs(rd, "", rejected)
C.check("run-report.load_runs accepts the export (nothing rejected, one run)", (rejected, len(loaded)), ([], 1))
C.check("...and returns it as exported (it kept every field)", loaded[0], EXPECTED)
for name in (lean, bare, ext_only):
    d_ = os.path.join(ROOT, "rd-" + name[-8:])
    os.makedirs(d_)
    with open(os.path.join(d_, "x.json"), "wb") as f:
        f.write(read(os.path.join(OUT, {lean: "trace-lean.json", bare: "trace-bare.json",
                                         ext_only: "trace-ext.json"}[name])))
    rej = []
    C.check("run-report accepts the lean traces too (%s)" % name[-8:], (len(RUN_REPORT.load_runs(d_, "", rej)), rej), (1, []))

hand = json.dumps(EXPECTED, indent=2).encode("utf-8")  # the equivalent trace a command would write
exported_view = forge_state_view(feature_repo("fs-export"), {full + ".json": read(tp)})
hand_view = forge_state_view(feature_repo("fs-hand"), {full + ".json": hand})
C.check("forge-state reads the export exactly as it reads the hand-written trace (verdicts, done gate)",
        exported_view, hand_view)
C.check("...and the verdicts are the ones recorded", exported_view[1][0]["verdicts"]["qe"]["verdict"], "PASS")
C.check("...the gate is decided by them (QE PASS, tasks done: it passes)",
        exported_view[1][0]["done_gate"]["passes"], True)
C.check("...and no trace was reported unreadable", exported_view[0], [])

failing = finish_run(FEATURE, "implement", [("verdict", {"gate": "qe", "verdict": "FAIL"}),
                                            ("agent", {"agent": "quality-engineer", "outcome": "FAIL"})],
                     "escalated")
fp_ = os.path.join(OUT, "trace-failing.json")
ts.export_trace(failing, fp_)
fexp = json.loads(read(fp_))
a_view = forge_state_view(feature_repo("fs-export2"), {failing + ".json": read(fp_)})
b_view = forge_state_view(feature_repo("fs-hand2"), {failing + ".json": json.dumps(fexp, indent=2).encode()})
C.check("a FAIL verdict gives the same blocked gate either way", a_view, b_view)
C.check("...and it is blocked", (a_view[1][0]["verdicts"]["qe"]["verdict"], a_view[1][0]["done_gate"]["passes"]),
        ("FAIL", False))

# ── security L1: an export is private to its owner (0600), whatever the umask ───────────────────
old_umask = os.umask(0)
try:
    mode_path = os.path.join(OUT, "mode.jsonl")
    s.export_jsonl(RUN, mode_path)
    C.check("a JSONL export is created 0600 even under umask 0", stat.S_IMODE(os.stat(mode_path).st_mode), 0o600)
    mode_trace = os.path.join(OUT, "mode-trace.json")
    ts.export_trace(failing, mode_trace)
    C.check("a v3 trace export is created 0600 too", stat.S_IMODE(os.stat(mode_trace).st_mode), 0o600)
finally:
    os.umask(old_umask)

# ── security L2 / AC-7.2 "no host data": an absolute source path never leaves the store ─────────
FIX = os.path.join(T.SCRIPTS, "tests", "fixtures", "forgerun")
outside_dir = os.path.join(ROOT, "somewhere", "private-user-dir")
os.makedirs(outside_dir)
out_src = os.path.join(outside_dir, "outside-v2.json")
with open(out_src, "wb") as f:
    f.write(read(os.path.join(FIX, "v2-trace.json")).replace(b"002-export", b"006-outside").replace(b"09-00-00Z", b"09-00-08Z"))
imp = s.import_trace(out_src, request_id="imp-outside")
stored = json.loads(s.get_run(imp["run_id"])["provenance"])
C.check("the store keeps the full path of an outside source", stored["source"], os.path.abspath(out_src))
leak = os.path.join(OUT, "outside.jsonl")
s.export_jsonl(imp["run_id"], leak)
blob = read(leak).decode("utf-8")
C.check("the JSONL export names no directory of the outside source",
        [ln[:300] for ln in blob.splitlines() if outside_dir in ln or "private-user-dir" in ln], [])
hdr = json.loads(blob.splitlines()[0])
C.check("...the header keeps the basename and flags it",
        (hdr["provenance"]["source"], hdr["provenance"]["source_outside_worktree"]), ("outside-v2.json", True))
hist = next(json.loads(ln) for ln in blob.splitlines() if '"history.imported"' in ln)
C.check("...and so does the history.imported event",
        (hist["data"]["provenance"]["source"], hist["data"]["provenance"]["source_outside_worktree"]),
        ("outside-v2.json", True))
C.check("...the hash and schema are untouched",
        (hdr["provenance"]["sha256"], hdr["provenance"]["schema"]), (stored["sha256"], stored["schema"]))
C.check("exporting changed nothing in the store (the full path is still there)",
        json.loads(s.get_run(imp["run_id"])["provenance"])["source"], os.path.abspath(out_src))
res = s.export_trace(imp["run_id"], os.path.join(OUT, "outside-trace.json"))
C.check("the trace export's result names no directory either",
        (outside_dir in json.dumps(res), res["provenance"]["source"], res["provenance"]["source_outside_worktree"]),
        (False, "outside-v2.json", True))
C.check("...and the exported trace bytes are still the original, unchanged",
        read(os.path.join(OUT, "outside-trace.json")), read(out_src))
inside_dir = os.path.join(repo, ".forge", "runs")
os.makedirs(inside_dir)
in_src = os.path.join(inside_dir, "inside-v2.json")
with open(in_src, "wb") as f:
    f.write(read(os.path.join(FIX, "v2-trace.json")).replace(b"002-export", b"005-inside").replace(b"09-00-00Z", b"09-00-09Z"))
imp2 = s.import_trace(in_src, request_id="imp-inside")
inside_out = os.path.join(OUT, "inside.jsonl")
s.export_jsonl(imp2["run_id"], inside_out)
hdr2 = json.loads(read(inside_out).decode("utf-8").splitlines()[0])
C.check("a repository-relative source is exported unchanged, with no flag",
        (hdr2["provenance"]["source"], "source_outside_worktree" in hdr2["provenance"]),
        (".forge/runs/inside-v2.json", False))

ts.close()
s.close()
T.cleanup(ROOT)
C.done()
