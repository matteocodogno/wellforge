#!/usr/bin/env python3
"""forge-run.py: the thin CLI over forgerun (AC-9.1, AC-9.2).

  equivalence  every verb run through the CLI (a subprocess) and through the API, on two stores
               built the same way, prints the same result JSON (ids, timestamps and paths masked)
  exit codes   0 ok | 1 refused | 2 usage (argparse, bad JSON input) | 3 store unavailable
               (unsupported SQLite - simulated by a shim module that only this test puts on
               PYTHONPATH, and refused before any file exists -, newer schema, corrupted file,
               inaccessible location)
  thin         the CLI file imports only the standard library and `forgerun`, holds no SQL, never
               touches a private name, and the package and CLI import nothing outside the stdlib
  located      the CLI finds the package next to itself: it runs from a copy in another directory
  help         --help states the fencing scope, that nothing is scheduled or retried, and that an
               applied `recover` without a probe moves the unverifiable to needs_human

Run: python wellforge-plugin/scripts/tests/forgerun-cli.test.py  (a SQLite >= 3.51.3 Python)
"""
import ast
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
import forgerun  # noqa: E402
from forgerun import FakeClock, Store, StoreError, canonical  # noqa: E402

C = T.Checker("forgerun-cli")
CLI = os.path.join(T.SCRIPTS, "forge-run.py")
PKG = os.path.join(T.SCRIPTS, "forgerun")
PLAN = T.PLAN_FILE
FIXTURE = os.path.join(HERE, "fixtures", "forgerun", "wf006-trace.json")
STEPS = [s["id"] for s in json.load(open(PLAN))["steps"]]


def cli(start, *args, stdin=None, env=None, cwd=None, script=CLI):
    e = dict(os.environ)
    e.update(env or {})
    p = subprocess.run([sys.executable, script, "--start-dir", start] + list(args), input=stdin,
                       capture_output=True, text=True, env=e, cwd=cwd)
    return p.returncode, p.stdout, p.stderr


# ── masking: what legitimately differs between two equivalent stores ────────────────────
class Mask:
    PATTERNS = [
        (re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z"), "ts"),
        (re.compile(r"\d{4}-\d\d-\d\dT\d\d-\d\d-\d\dZ-[A-Za-z0-9_.-]*-[0-9a-f]{8}"), "run"),
        (re.compile(r"(?<=:)[0-9a-f]{16}\b"), "fingerprint"),  # recover's state-derived request ids
        (re.compile(r"task-[0-9a-f]{32}"), "task"),
        (re.compile(r"attempt-[0-9a-f]{32}"), "attempt"),
        (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"), "uuid"),
    ]

    def __init__(self, root, repo_id=None):
        self.root = root
        self.seen = {}
        self.repo_id = repo_id

    def text(self, s):
        s = s.replace(self.root, "<root>")
        if self.repo_id:
            s = s.replace(self.repo_id, "<repository_id>")
        for rx, kind in self.PATTERNS:
            def sub(m, kind=kind):
                key = (kind, m.group(0))
                if key not in self.seen:
                    self.seen[key] = "<%s:%d>" % (kind, 1 + sum(1 for k in self.seen if k[0] == kind))
                return self.seen[key]
            s = rx.sub(sub, s)
        return s

    def value(self, v, key=None):
        if key in ("sha256", "size", "bytes", "fingerprint") and isinstance(v, (int, str)):
            return "<content-dependent>"  # exported bytes and request fingerprints carry timestamps and ids
        if isinstance(v, dict):
            return {self.text(k): self.value(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(x) for x in v]
        if isinstance(v, str):
            return self.text(v)
        return v


def differences(a, b, path="$"):
    """Where two JSON values differ (for a readable failure)."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            out += differences(a.get(k, "<absent>"), b.get(k, "<absent>"), "%s.%s" % (path, k))
        return out
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in differences(x, y, "%s[%d]" % (path, i))]
    return [] if a == b else ["%s: cli %r != api %r" % (path, a, b)]


def as_api(fn):
    try:
        return 0, fn()
    except StoreError as e:
        return 1, {"error": e.to_dict()}


class Side:
    def __init__(self, root, name):
        self.root = root
        self.repo = T.make_repo(root, name)
        self.ids = {}
        self.out = []


def drive():
    """Two repos, the same steps: A through the CLI, B through the API; returns (name, a, b)."""
    root = T.make_tmp()
    a, b = Side(root, "cli-repo"), Side(root, "api-repo")
    rows = []
    try:
        # identical prior state, built with a clock in the past so its leases are long expired
        for s in (a, b):
            clock = FakeClock()
            with Store.open(s.repo, clock=clock) as st:
                run = st.create_run(request_id="p-run", feature="stale", command="implement",
                                    plan_path=PLAN)["run_id"]
                tid = st.add_task(request_id="p-t", run_id=run, ref=STEPS[2], ref_kind="step")["task_id"]
                c = st.claim(request_id="p-c", task_id=tid, holder="old", duration_s=30)
                st.bind_execution(request_id="p-b", task_id=tid, holder="old", token=c["token"],
                                  execution_id="exec-old")
                st.record_effect_intent(request_id="p-e", task_id=tid, holder="old", token=c["token"],
                                        effect_id="eff-old", kind="push", intent={"x": 1},
                                        verification={"y": 2})
            s.ids.update(stale_run=run, stale_task=tid)
        b_store = Store.open(b.repo)

        def run_step(name, argv, api, stdin=None, after=None):
            """argv/api take the side's ids; `after(result, ids)` records new ids."""
            rc_a, out_a, err_a = cli(a.repo, *argv(a.ids), stdin=stdin)
            res_a = json.loads(out_a) if out_a.strip() else None
            rc_b, res_b = as_api(lambda: api(b_store, b.ids))
            if after and rc_a == 0 and rc_b == 0:
                after(res_a, a.ids)
                after(res_b, b.ids)
            rows.append((name, rc_a, res_a, rc_b, res_b, err_a))

        def ids(key):
            return lambda r, i: i.update({key: r[key]})

        def both_ids(r, i):
            i.update(task=r["task_id"]) if "task_id" in r and "state" in r and "attempt_id" not in r else None

        # doctor before the store is opened by the CLI side is not comparable (the setup above
        # created both), so doctor runs on the live stores
        run_step("doctor", lambda i: ["doctor"], lambda st, i: forgerun.doctor(st.location.worktree or b.repo))
        run_step("info", lambda i: ["info"], lambda st, i: st.info())
        run_step("run create", lambda i: ["run", "create", "--feature", "f", "--command", "implement",
                                          "--plan", PLAN, "--request-id", "c-run"],
                 lambda st, i: st.create_run(request_id="c-run", feature="f", command="implement",
                                             plan_path=PLAN), after=ids("run_id"))
        for ref, key in ((STEPS[0], "t1"), (STEPS[1], "t2")):
            run_step("task add " + key,
                     lambda i, ref=ref, key=key: ["task", "add", i["run_id"], "--ref", ref, "--ref-kind",
                                                  "step", "--request-id", "c-add-" + key],
                     lambda st, i, ref=ref, key=key: st.add_task(request_id="c-add-" + key,
                                                                 run_id=i["run_id"], ref=ref,
                                                                 ref_kind="step"),
                     after=lambda r, i, key=key: i.update({key: r["task_id"]}))
        run_step("task claim", lambda i: ["task", "claim", i["t1"], "--holder", "w1", "--duration", "300",
                                          "--request-id", "c-claim"],
                 lambda st, i: st.claim(request_id="c-claim", task_id=i["t1"], holder="w1", duration_s=300),
                 after=lambda r, i: i.update(tok=r["token"]))
        run_step("task renew", lambda i: ["task", "renew", i["t1"], "--holder", "w1", "--token",
                                          str(i["tok"]), "--request-id", "c-renew"],
                 lambda st, i: st.renew(request_id="c-renew", task_id=i["t1"], holder="w1", token=i["tok"],
                                        duration_s=None))
        run_step("task renew stale token", lambda i: ["task", "renew", i["t1"], "--holder", "w1", "--token",
                                                      "99", "--request-id", "c-renew-bad"],
                 lambda st, i: st.renew(request_id="c-renew-bad", task_id=i["t1"], holder="w1", token=99,
                                        duration_s=None))
        run_step("task bind", lambda i: ["task", "bind", i["t1"], "--holder", "w1", "--token", str(i["tok"]),
                                         "--execution-id", "exec-1", "--session-id", "sess-1",
                                         "--request-id", "c-bind"],
                 lambda st, i: st.bind_execution(request_id="c-bind", task_id=i["t1"], holder="w1",
                                                 token=i["tok"], execution_id="exec-1",
                                                 session_id="sess-1"))
        ev = T.event("exec-1", 0, "session_started")
        run_step("event ingest", lambda i: ["event", "ingest"], lambda st, i: st.ingest_event(event=ev),
                 stdin=json.dumps(ev))
        run_step("event ingest repeat", lambda i: ["event", "ingest"], lambda st, i: st.ingest_event(event=ev),
                 stdin=json.dumps(ev))
        run_step("effect intent", lambda i: ["effect", "intent", i["t1"], "--holder", "w1", "--token",
                                             str(i["tok"]), "--effect-id", "eff-1", "--kind", "commit",
                                             "--intent", '{"message":"m"}', "--verification",
                                             '{"sha":"abc"}', "--request-id", "c-int"],
                 lambda st, i: st.record_effect_intent(request_id="c-int", task_id=i["t1"], holder="w1",
                                                       token=i["tok"], effect_id="eff-1", kind="commit",
                                                       intent={"message": "m"}, verification={"sha": "abc"}))
        run_step("effect confirm", lambda i: ["effect", "confirm", i["t1"], "--holder", "w1", "--token",
                                              str(i["tok"]), "--effect-id", "eff-1", "--outcome", "done",
                                              "--evidence", '{"seen":true}', "--request-id", "c-conf"],
                 lambda st, i: st.confirm_effect(request_id="c-conf", task_id=i["t1"], holder="w1",
                                                 token=i["tok"], effect_id="eff-1", outcome="done",
                                                 evidence={"seen": True}))
        run_step("fact record", lambda i: ["fact", "record", i["run_id"], "--kind", "verdict", "--data",
                                           '{"gate":"qe","verdict":"PASS"}', "--request-id", "c-fact"],
                 lambda st, i: st.record_fact(request_id="c-fact", run_id=i["run_id"], kind="verdict",
                                              data={"gate": "qe", "verdict": "PASS"}))
        run_step("task complete", lambda i: ["task", "complete", i["t1"], "--holder", "w1", "--token",
                                             str(i["tok"]), "--outcome", "succeeded", "--detail",
                                             '{"summary":"ok"}', "--request-id", "c-done"],
                 lambda st, i: st.complete(request_id="c-done", task_id=i["t1"], holder="w1",
                                           token=i["tok"], outcome="succeeded", detail={"summary": "ok"}))
        run_step("run show", lambda i: ["run", "show", i["run_id"]], lambda st, i: st.get_run(i["run_id"]))
        run_step("recover --dry-run", lambda i: ["recover", "--dry-run", "--request-id", "c-rec-dry"],
                 lambda st, i: st.recover(request_id="c-rec-dry", apply=False))
        run_step("recover", lambda i: ["recover", "--request-id", "c-rec"],
                 lambda st, i: st.recover(request_id="c-rec"))
        run_step("task resolve", lambda i: ["task", "resolve", i["stale_task"], "--decision", "failed",
                                            "--resolved-by", "alice", "--note", "gone",
                                            "--request-id", "c-tres"],
                 lambda st, i: st.resolve(request_id="c-tres", resolved_by="alice", decision="failed",
                                          note="gone", task_id=i["stale_task"]))
        run_step("resolve run", lambda i: ["resolve", "--run-id", i["stale_run"], "--decision", "closed",
                                           "--resolved-by", "alice", "--result", "partial",
                                           "--request-id", "c-rres"],
                 lambda st, i: st.resolve(request_id="c-rres", resolved_by="alice", decision="closed",
                                          result="partial", run_id=i["stale_run"]))
        run_step("task add t2 claim+complete cancel",
                 lambda i: ["task", "claim", i["t2"], "--holder", "w2", "--request-id", "c-claim2"],
                 lambda st, i: st.claim(request_id="c-claim2", task_id=i["t2"], holder="w2"),
                 after=lambda r, i: i.update(tok2=r["token"]))
        run_step("task complete cancelled",
                 lambda i: ["task", "complete", i["t2"], "--holder", "w2", "--token", str(i["tok2"]),
                            "--outcome", "cancelled", "--request-id", "c-done2"],
                 lambda st, i: st.complete(request_id="c-done2", task_id=i["t2"], holder="w2",
                                           token=i["tok2"], outcome="cancelled", detail=None))
        run_step("run close", lambda i: ["run", "close", i["run_id"], "--result", "completed",
                                         "--request-id", "c-close"],
                 lambda st, i: st.close_run(request_id="c-close", run_id=i["run_id"], result="completed"))
        run_step("export jsonl",
                 lambda i: ["export", "jsonl", i["run_id"], os.path.join(a.repo, "out", "run.jsonl")],
                 lambda st, i: st.export_jsonl(i["run_id"], os.path.join(b.repo, "out", "run.jsonl")))
        run_step("export trace",
                 lambda i: ["export", "trace", i["run_id"], os.path.join(a.repo, "out", "run.json")],
                 lambda st, i: st.export_trace(i["run_id"], os.path.join(b.repo, "out", "run.json")))
        run_step("export trace of open run refused",
                 lambda i: ["export", "trace", i["stale_run"] + "x", os.path.join(a.repo, "out", "n.json")],
                 lambda st, i: st.export_trace(i["stale_run"] + "x", os.path.join(b.repo, "out", "n.json")))
        run_step("import", lambda i: ["import", FIXTURE, "--request-id", "c-imp"],
                 lambda st, i: st.import_trace(FIXTURE, request_id="c-imp"))
        run_step("import repeat", lambda i: ["import", FIXTURE, "--request-id", "c-imp2"],
                 lambda st, i: st.import_trace(FIXTURE, request_id="c-imp2"))
        run_step("replay --verify", lambda i: ["replay", "--verify"], lambda st, i: st.replay(None))
        run_step("replay --verify one run", lambda i: ["replay", "--verify", "--run-id", i["run_id"]],
                 lambda st, i: st.replay(i["run_id"]))
        # equivalence of the stores themselves: the same journal, event for event
        b_store.close()
        return a, b, rows, root
    except BaseException:
        T.cleanup(root)
        raise


def journal(repo):
    with Store.open(repo) as st:
        with st._read() as c:
            return [(r[0], r[1]) for r in c.execute("SELECT type, data FROM journal ORDER BY id")]


# ── 1. every verb: CLI == API ───────────────────────────────────────────────────────────
a, b, rows, root = drive()
try:
    verbs = {r[0] for r in rows}
    ma, mb = Mask(a.repo), Mask(b.repo)
    for m, side in ((ma, a), (mb, b)):  # number the known ids first: map iteration order differs
        for key in ("stale_run", "run_id", "stale_task", "t1", "t2"):
            m.text(side.ids[key])
    for name, rc_a, res_a, rc_b, res_b, err_a in rows:
        C.check("%s: same exit class (cli %s, api %s)" % (name, rc_a, rc_b), rc_a, rc_b)
        C.check("%s: same result JSON" % name, differences(ma.value(res_a), mb.value(res_b)), [])
        if rc_a != 0:
            C.true("%s: refusal says why on stderr" % name, err_a.strip() != "")
    codes = {r[0]: (r[1], (r[2] or {}).get("error", {}).get("code")) for r in rows}
    C.check("a stale token is refused with exit 1 and its code", codes["task renew stale token"],
            (1, "stale_lease"))
    C.check("a trace of an unknown run is refused with exit 1", codes["export trace of open run refused"],
            (1, "not_found"))
    C.true("every CLI verb is driven", {"doctor", "info", "run create", "run close", "run show", "task add t1",
                                        "task add t2", "task claim", "task renew", "task bind", "task complete",
                                        "task resolve", "event ingest", "effect intent", "effect confirm",
                                        "fact record", "recover", "resolve run", "export jsonl",
                                        "export trace", "import", "replay --verify"} <= verbs)
    # the two stores ended up with the same journal (type sequence and masked payloads)
    ja = [(t, json.dumps(ma.value(json.loads(d)), sort_keys=True)) for t, d in journal(a.repo)]
    jb = [(t, json.dumps(mb.value(json.loads(d)), sort_keys=True)) for t, d in journal(b.repo)]
    C.check("the CLI and API stores have the same journal length", len(ja), len(jb))
    C.check("the CLI and API stores have the same journal, event for event",
            [(x[0], differences(json.loads(x[1]), json.loads(y[1]))) for x, y in zip(ja, jb)],
            [(x[0], []) for x in ja])
    C.true("the journal has more than a handful of events", len(ja) > 40)
    # recover applied from the CLI (no probe) moved the unverifiable task to needs_human
    rec = next(r for r in rows if r[0] == "recover")
    C.true("recover from the CLI reports the stale task as needs_human",
           any(t.get("to_state") == "needs_human" or t.get("state") == "needs_human" or "needs_human" in json.dumps(t)
               for t in rec[2]["tasks"]))
    C.check("recover --dry-run wrote nothing (applied false)",
            next(r for r in rows if r[0] == "recover --dry-run")[2]["applied"], False)
    C.check("replay --verify through the CLI says identical",
            next(r for r in rows if r[0] == "replay --verify")[2]["identical"], True)
finally:
    T.cleanup(root)

# ── 2. exit codes ────────────────────────────────────────────────────────────────────────
root = T.make_tmp()
try:
    repo = T.make_repo(root, "codes")
    rc, out, err = cli(repo, "info")
    C.check("info: exit 0", rc, 0)
    C.true("info: JSON on stdout", json.loads(out)["store_kind"] in ("git", "fallback"))
    C.check("stdout is canonical JSON (one line)", out, canonical.dumps(json.loads(out)) + "\n")
    rc, out, err = cli(repo, "run", "show", "no-such-run")
    C.check("refused: exit 1", rc, 1)
    C.check("refused: error code on stdout", json.loads(out)["error"]["code"], "not_found")
    C.true("refused: message on stderr", "not_found" in err)
    rc, out, err = cli(repo, "task", "claim")
    C.check("usage (argparse): exit 2", rc, 2)
    C.check("usage: nothing on stdout", out, "")
    rc, out, err = cli(repo, "fact", "record", "r", "--kind", "verdict", "--data", "{not json")
    C.check("usage (bad JSON input): exit 2", rc, 2)
    rc, out, err = cli(repo, "fact", "record", "r", "--kind", "nonsense", "--data", "{}")
    C.check("usage (library ValueError): exit 2", rc, 2)
    rc, out, err = cli(repo, "fact", "record", "r", "--kind", "verdict", "--data", "@/no/such/file")
    C.check("usage (unreadable @file): exit 2", rc, 2)
    rc, out, err = cli(repo, "event", "ingest", stdin="[]")
    C.check("usage (event is not an object): exit 2", rc, 2)
    rc, out, err = cli(repo, "replay")
    C.check("replay without --verify: exit 2", rc, 2)
    rc, out, err = cli(repo, "resolve", "--decision", "failed", "--resolved-by", "x")
    C.check("resolve with no target: exit 2", rc, 2)
    import importlib.util
    from forgerun import errors as _errors
    _spec = importlib.util.spec_from_file_location("forge_run_module", CLI)
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    C.check("the CLI's exit-3 codes are the package's STORE_UNAVAILABLE set, store_relocated included",
            (set(_mod.UNAVAILABLE) == set(_errors.STORE_UNAVAILABLE), "store_relocated" in _mod.UNAVAILABLE),
            (True, True))

    # reconciliation precedes execution: the CLI offers no way around it (fix round 2)
    rg = T.make_repo(root, "resolve-guard")
    with Store.open(rg, clock=FakeClock()) as st:
        grun = st.create_run(request_id="g-run", feature="g", command="implement", plan_path=PLAN)["run_id"]
        gtasks = []
        for i in range(3):
            tid = st.add_task(request_id="g-t%d" % i, run_id=grun, ref=STEPS[i], ref_kind="step")["task_id"]
            c = st.claim(request_id="g-c%d" % i, task_id=tid, holder="old", duration_s=30)
            st.bind_execution(request_id="g-b%d" % i, task_id=tid, holder="old", token=c["token"],
                              execution_id="exec-g%d" % i)
            gtasks.append(tid)
    rc, out, err = cli(rg, "recover")
    C.check("guard: recover (no probe) hands the expired tasks to a person", rc, 0)
    rc, out, err = cli(rg, "task", "resolve", gtasks[0], "--decision", "ready", "--resolved-by", "alice")
    C.check("needs_human -> ready without naming the open attempt: exit 1, attempt_unresolved",
            (rc, json.loads(out)["error"]["code"], json.loads(out)["error"]["detail"]["reason"]),
            (1, "invalid_transition", "attempt_unresolved"))
    rc, out, err = cli(rg, "task", "resolve", gtasks[0], "--decision", "ready", "--resolved-by", "alice",
                       "--attempt", "abandoned")
    C.check("--attempt takes only `lost`: usage error, exit 2", rc, 2)
    rc, out, err = cli(rg, "task", "resolve", gtasks[0], "--decision", "failed", "--resolved-by", "alice",
                       "--attempt", "lost")
    C.check("--attempt with an administrative end: usage error, exit 2", rc, 2)
    rc, out, err = cli(rg, "task", "resolve", gtasks[0], "--decision", "ready", "--resolved-by", "alice",
                       "--attempt", "lost", "--note", "host checked")
    C.check("needs_human -> ready naming the attempt: exit 0", (rc, json.loads(out)["attempt"]["to"]), (0, "lost"))
    dbg = json.loads(cli(rg, "info")[1])["path"]
    gc = sqlite3.connect(dbg)
    gc.execute("UPDATE tasks SET state = 'recovery_required', state_reason = 'execution_unresolved' "
               "WHERE task_id = ?", (gtasks[1],))
    gc.commit()
    gc.close()
    rc, out, err = cli(rg, "task", "resolve", gtasks[1], "--decision", "ready", "--resolved-by", "alice",
                       "--attempt", "lost")
    C.check("recovery_required -> ready by a person: exit 1, reconciliation_required",
            (rc, json.loads(out)["error"]["code"], json.loads(out)["error"]["detail"]["reason"]),
            (1, "invalid_transition", "reconciliation_required"))
    gc = sqlite3.connect(dbg)
    gc.execute("UPDATE tasks SET state = 'needs_human', state_reason = 'execution_status_unknown' "
               "WHERE task_id = ?", (gtasks[1],))
    gc.execute("UPDATE runs SET state = 'recovery_required', state_reason = 'plan_mismatch' WHERE run_id = ?",
               (grun,))
    gc.commit()
    gc.close()
    rc, out, err = cli(rg, "task", "resolve", gtasks[1], "--decision", "ready", "--resolved-by", "alice",
                       "--attempt", "lost")
    C.check("needs_human -> ready while its run waits (recovery_required): exit 1, run_not_open (AC-6.7)",
            (rc, json.loads(out)["error"]["code"], json.loads(out)["error"]["detail"]["reason"]),
            (1, "invalid_transition", "run_not_open"))
    rc, out, err = cli(rg, "resolve", "--run-id", grun, "--decision", "closed", "--resolved-by", "alice",
                       "--result", "completed")
    C.check("an administrative run close with result completed: exit 1, refused (AC-6.8)",
            (rc, json.loads(out)["error"]["code"], json.loads(out)["error"]["detail"]["reason"]),
            (1, "invalid_transition", "completed_not_administrative"))
    rc, out, err = cli(rg, "resolve", "--run-id", grun, "--decision", "open", "--resolved-by", "alice")
    C.check("recovery_required run -> open by a person: exit 1, reconciliation_required",
            (rc, json.loads(out)["error"]["code"], json.loads(out)["error"]["detail"]["reason"]),
            (1, "invalid_transition", "reconciliation_required"))
    rc, out, err = cli(rg, "task", "resolve", gtasks[1], "--decision", "cancelled", "--resolved-by", "alice")
    C.check("recovery_required -> cancelled: exit 0, reported as administrative with the open attempt",
            (rc, json.loads(out)["administrative"], len(json.loads(out)["unreconciled"]["attempts"])),
            (0, True, 1))
    rc, out, err = cli(rg, "task", "resolve", gtasks[2], "--decision", "failed", "--resolved-by", "alice")
    rc2, out2, err2 = cli(rg, "resolve", "--run-id", grun, "--decision", "closed", "--resolved-by", "alice",
                          "--result", "partial")
    C.check("the run is closed administratively once nothing waits",
            (rc, rc2, json.loads(out2)["administrative"]), (0, 0, True))

    # a refused doctor
    rc, out, err = cli(os.path.join(root, "empty-nongit"), "doctor")
    C.check("doctor on a missing directory is not exit 0", rc != 0, True)

    # D4: the exit codes a failed check and a successful close map to
    ex = T.make_repo(root, "exits")
    created = json.loads(cli(ex, "run", "create", "--feature", "f", "--command", "implement", "--plan", PLAN)[1])
    rc, out, err = cli(ex, "replay", "--verify")
    C.check("replay --verify on a consistent store: exit 0", rc, 0)
    rc, out, err = cli(ex, "doctor")
    C.check("doctor on a healthy store: exit 0", rc, 0)
    rc, out, err = cli(ex, "run", "close", created["run_id"], "--result", "completed")
    C.check("run close on a run with no open tasks: exit 0 and the run is closed",
            (rc, json.loads(out)["state"]), (0, "closed"))
    ex_db = json.loads(cli(ex, "info")[1])["path"]
    conn = sqlite3.connect(ex_db)
    conn.execute("UPDATE runs SET feature = 'tampered'")
    conn.commit()
    conn.close()
    rc, out, err = cli(ex, "replay", "--verify")
    C.check("replay --verify with differences: exit 1, report on stdout",
            (rc, json.loads(out)["identical"]), (1, False))
    os.chmod(ex_db, 0o644)
    rc, out, err = cli(ex, "doctor")
    C.check("doctor with a failed check (loose permissions): exit 1",
            (rc, json.loads(out)["ok"]), (1, False))
    os.chmod(ex_db, 0o600)

    # D3: doctor says what every other verb would say
    for label, setup in (("a foreign database (tables, user_version 0)",
                          lambda c: c.execute("CREATE TABLE somebody_elses (x)")),
                         ("our tables with user_version 0", lambda c: c.execute("PRAGMA user_version = 0"))):
        dr = T.make_repo(root, "doctor-" + str(abs(hash(label)) % 10000))
        dpath = json.loads(cli(dr, "info")[1])["path"]
        if label.startswith("a foreign"):
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(dpath + suffix):
                    os.remove(dpath + suffix)
        conn = sqlite3.connect(dpath)
        setup(conn)
        conn.commit()
        conn.close()
        rc_i, out_i, _ = cli(dr, "info")
        rc, out, err = cli(dr, "doctor")
        codes = [c.get("code") for c in json.loads(out)["checks"] if not c["ok"]]
        C.check("%s: info says store_corrupted (exit 3)" % label,
                (rc_i, json.loads(out_i)["error"]["code"]), (3, "store_corrupted"))
        C.check("%s: doctor says the same, exit 3, not migration_pending" % label,
                (rc, "store_corrupted" in codes, "migration_pending" in codes), (3, True, False))
    if os.geteuid() != 0:  # root reads a mode-0 directory anyway
        dl = T.make_repo(root, "doctor-locked")
        dlp = json.loads(cli(dl, "info")[1])["path"]
        os.chmod(os.path.dirname(dlp), 0)
        try:
            rc, out, err = cli(dl, "doctor")
            codes = [c.get("code") for c in json.loads(out)["checks"] if not c["ok"]]
            C.check("an unreadable store directory: doctor says store_inaccessible (exit 3), not store_absent",
                    (rc, "store_inaccessible" in codes, "store_absent" in codes), (3, True, False))
        finally:
            os.chmod(os.path.dirname(dlp), 0o700)
    dn = T.make_repo(root, "doctor-fresh")
    rc, out, err = cli(dn, "doctor")
    C.check("a store that does not exist yet is still store_absent (exit 1)",
            (rc, [c.get("code") for c in json.loads(out)["checks"] if not c["ok"]]), (1, ["store_absent"]))

    # L3: JSON inputs are bounded, strict and never a traceback
    ij = T.make_repo(root, "inputs")
    big = '{"k":"' + "x" * (256 * 1024) + '"}'
    rc, out, err = cli(ij, "event", "ingest", stdin=big)
    C.check("an event over 256 KiB on stdin: refused, payload_too_large, no traceback",
            (rc, json.loads(out)["error"]["code"], "Traceback" in err), (1, "payload_too_large", False))
    small_big = '{"k":"' + "x" * (64 * 1024) + '"}'
    rc, out, err = cli(ij, "fact", "record", "r", "--kind", "verdict", "--data", "-", stdin=small_big)
    C.check("a --data input over 64 KiB: refused, payload_too_large",
            (rc, json.loads(out)["error"]["code"]), (1, "payload_too_large"))
    p = subprocess.run([sys.executable, CLI, "--start-dir", ij, "fact", "record", "r", "--kind", "verdict",
                        "--data", "@/dev/zero"], capture_output=True, text=True, timeout=30)
    C.check("@/dev/zero (an endless file) is cut at the cap, not read to the end",
            (p.returncode, json.loads(p.stdout)["error"]["code"]), (1, "payload_too_large"))
    for const in ("NaN", "Infinity", "-Infinity"):
        rc, out, err = cli(ij, "fact", "record", "r", "--kind", "verdict", "--data", '{"x": %s}' % const)
        C.check("%s in a JSON input: usage error (exit 2), not a stored non-number" % const, (rc, "Traceback" in err), (2, False))
    for label, deep in (("30,000 levels", "[" * 30000 + "]" * 30000), ("70 levels", "[" * 70 + "]" * 70)):
        rc, out, err = cli(ij, "fact", "record", "r", "--kind", "verdict", "--data", "-", stdin=deep)
        C.check("%s of nesting: usage error (exit 2), never a traceback" % label, (rc, "Traceback" in err), (2, False))
        rc, out, err = cli(ij, "event", "ingest", stdin=deep)
        C.check("%s of nesting on event ingest: exit 2, never a traceback" % label, (rc, "Traceback" in err), (2, False))
    rc, out, err = cli(ij, "fact", "record", "r", "--kind", "verdict", "--data", "-", stdin='{"a":' * 20 + "1" + "}" * 20)
    C.check("a shallow input still reaches the library (no such run there, not an input error): exit 1", rc, 1)

    # unavailable: newer schema
    conn = sqlite3.connect(json.loads(cli(repo, "info")[1])["path"])
    conn.execute("PRAGMA user_version = 99")
    conn.commit()
    conn.close()
    rc, out, err = cli(repo, "info")
    C.check("newer schema: exit 3", rc, 3)
    C.check("newer schema: code", json.loads(out)["error"]["code"], "schema_unsupported")
    rc, out, err = cli(repo, "doctor")
    C.check("doctor on a newer schema: exit 3", rc, 3)
    rc, out, err = cli(repo, "run", "show", "x")
    C.check("a verb on a newer schema: exit 3, not 1", rc, 3)

    # unavailable: corrupted file
    repo2 = T.make_repo(root, "corrupt")
    path = json.loads(cli(repo2, "info")[1])["path"]
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(path + suffix):
            os.remove(path + suffix)
    with open(path, "wb") as f:
        f.write(b"this is not a database" * 100)
    rc, out, err = cli(repo2, "info")
    C.check("corrupted store: exit 3", rc, 3)
    C.check("corrupted store: code", json.loads(out)["error"]["code"], "store_corrupted")

    # unavailable: inaccessible store directory
    repo3 = T.make_repo(root, "locked")
    path3 = json.loads(cli(repo3, "info")[1])["path"]
    os.chmod(os.path.dirname(path3), 0)
    try:
        rc, out, err = cli(repo3, "info")
        if os.geteuid() != 0:
            C.check("inaccessible location: exit 3", rc, 3)
    finally:
        os.chmod(os.path.dirname(path3), 0o700)

    # unavailable: an unsupported SQLite, simulated by a shim module only this test puts on
    # PYTHONPATH; it must be refused before any file exists
    shim = os.path.join(root, "shim")
    os.makedirs(os.path.join(shim, "sqlite3"))
    with open(os.path.join(shim, "sqlite3", "__init__.py"), "w") as f:
        f.write(
            "import os, sys\n"
            "here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))\n"
            "sys.path[:] = [p for p in sys.path if os.path.abspath(p or '.') != here]\n"
            "del sys.modules['sqlite3']\n"
            "import sqlite3 as real\n"
            "real.sqlite_version_info = (3, 46, 1)\n"
            "real.sqlite_version = '3.46.1'\n")
    fresh = T.make_repo(root, "fresh")

    # Python may cache the shim's own bytecode (CI does not set PYTHONDONTWRITEBYTECODE). Only that
    # one directory and the .pyc files directly in it are ignored; anything else under root counts.
    shim_cache = os.path.join("shim", "sqlite3", "__pycache__")

    def listing_without_shim_bytecode(r):
        return [p for p in T.tree_listing(r)
                if not (p == shim_cache
                        or (os.path.dirname(p) == shim_cache and p.endswith(".pyc")))]

    before = listing_without_shim_bytecode(root)
    for argv in (["info"], ["run", "show", "x"], ["recover"], ["doctor"]):
        rc, out, err = cli(fresh, *argv, env={"PYTHONPATH": shim})
        C.check("unsupported SQLite (%s): exit 3" % argv[0], rc, 3)
        text = out + err
        C.true("unsupported SQLite (%s): says so" % argv[0], "sqlite_unsupported" in text)
    C.check("unsupported SQLite: no file or directory created", listing_without_shim_bytecode(root), before)

    # self-check: the filter hides only the shim's own bytecode cache and still sees any other file
    cache_dir = os.path.join(root, shim_cache)
    os.makedirs(cache_dir, exist_ok=True)
    planted = [os.path.join(cache_dir, "__init__.cpython-0.pyc"),      # expected artifact: ignored
               os.path.join(cache_dir, "stray.txt"),                   # not bytecode: seen
               os.path.join(root, "shim", "stray.txt"),                # next to the shim: seen
               os.path.join(root, "shim", "sqlite3", "stray.txt"),     # beside the module: seen
               os.path.join(root, "shim", "__pycache__", "x.pyc"),     # cache elsewhere in shim: seen
               os.path.join(fresh, "__pycache__", "x.pyc"),            # cache inside the fake repo: seen
               os.path.join(fresh, ".git", "wellforge", "runstate.db")]  # a store file: seen
    for pth in planted:
        os.makedirs(os.path.dirname(pth), exist_ok=True)
        open(pth, "w").close()
    seen = sorted(set(listing_without_shim_bytecode(root)) - set(before))
    C.check("planted bytecode of the shim is ignored", os.path.relpath(planted[0], root) in seen, False)
    for pth in planted[1:]:
        C.true("planted file is still detected: " + os.path.relpath(pth, root),
               os.path.relpath(pth, root) in seen)
    C.true("planted __pycache__ elsewhere is still detected",
           os.path.join("shim", "__pycache__") in seen and os.path.relpath(os.path.join(fresh, "__pycache__"), root) in seen)
    for pth in planted:       # leave root as it was for the checks below
        os.remove(pth)
    for d in (os.path.join(root, "shim", "__pycache__"), os.path.join(fresh, "__pycache__"),
              os.path.join(fresh, ".git", "wellforge")):
        os.rmdir(d)
    C.check("planted files removed again", listing_without_shim_bytecode(root), before)
    C.check("the shim really changes the version the CLI sees",
            subprocess.run([sys.executable, "-c", "import sqlite3;print(sqlite3.sqlite_version)"],
                           env=dict(os.environ, PYTHONPATH=shim), capture_output=True, text=True).stdout.strip(),
            "3.46.1")

    # the lease length given on the command line reaches the store (the masked comparison above
    # cannot see a timestamp)
    import datetime
    dur = T.make_repo(root, "duration")
    run_id = json.loads(cli(dur, "run", "create", "--feature", "f", "--command", "implement", "--plan",
                            PLAN)[1])["run_id"]
    tid = json.loads(cli(dur, "task", "add", run_id, "--ref", STEPS[0], "--ref-kind", "step")[1])["task_id"]
    claim = json.loads(cli(dur, "task", "claim", tid, "--holder", "w", "--duration", "300")[1])
    left = (forgerun.clock.parse_ts(claim["expires_at"]) - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
    C.true("--duration reaches the lease (about 300 s left, got %.0f)" % left, 280 < left <= 300)
    rc, out, err = cli(dur, "task", "claim", tid, "--holder", "w", "--duration", "abc")
    C.check("a non-integer --duration is a usage error", rc, 2)
    rc, out, err = cli(dur, "task", "renew", tid, "--holder", "w", "--token", "1", "--duration", "0")
    C.check("a lease length outside 1..86400 is a usage error (ValueError)", rc, 2)

    # located from the CLI's own directory: a copy in another place, run from elsewhere
    copy = os.path.join(root, "copy")
    os.makedirs(copy)
    shutil.copy(CLI, copy)
    shutil.copytree(PKG, os.path.join(copy, "forgerun"), ignore=shutil.ignore_patterns("__pycache__"))
    other = os.path.join(root, "elsewhere")
    os.makedirs(other)
    rc, out, err = cli(repo2.replace("corrupt", "fresh"), "info", cwd=other, script=os.path.join(copy, "forge-run.py"))
    C.check("the package is found next to the CLI (plugin cache / Codex layout): exit 0", rc, 0)

    # --start-dir defaults to the cwd
    p = subprocess.run([sys.executable, CLI, "info"], cwd=fresh, capture_output=True, text=True)
    C.check("--start-dir defaults to the current directory", (p.returncode, json.loads(p.stdout)["worktree"]),
            (0, fresh))
    # the other import path: a stdin event
    rc, out, err = cli(fresh, "event", "ingest", "--file", os.path.join(root, "nope.json"))
    C.check("event ingest --file with a missing file: exit 2", rc, 2)

    # --help
    h = subprocess.run([sys.executable, CLI, "--help"], capture_output=True, text=True).stdout
    flat = " ".join(h.split())
    C.true("help states the fencing scope", "Fencing protects the store, not the world" in flat)
    C.true("help states that nothing is scheduled or retried", "schedules and retries nothing" in flat)
    C.true("help states what an applied recover does without a probe",
           "moves such tasks to needs_human" in flat and "unverifiable" in flat)
    hr = subprocess.run([sys.executable, CLI, "recover", "--help"], capture_output=True, text=True).stdout
    C.true("recover --help says unverifiable is reported and applying moves it to needs_human",
           "needs_human" in hr and "unverifiable" in hr)
    for verb in ("doctor", "info", "run", "task", "event", "effect", "fact", "recover", "resolve", "export",
                 "import", "replay"):
        C.true("help lists %s" % verb, verb in h)
finally:
    T.cleanup(root)

# ── 3. the CLI is thin; the package and CLI are standard library only ───────────────────
STDLIB = set(sys.stdlib_module_names)


def imports(path):
    tree = ast.parse(open(path, encoding="utf-8").read())
    mods = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods.update(a.name.split(".")[0] for a in n.names)
        elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
            mods.add(n.module.split(".")[0])
    return mods


files = [CLI] + [os.path.join(PKG, f) for f in sorted(os.listdir(PKG)) if f.endswith(".py")]
C.true("the package and the CLI were found", len(files) > 10)
for f in files:
    extra = imports(f) - STDLIB - {"forgerun"}
    C.check("%s imports only the standard library" % os.path.relpath(f, T.SCRIPTS), sorted(extra), [])
# the package reaches workflow.py (the plan validator) by path, not as a dependency
C.check("the CLI imports only the standard library and forgerun",
        sorted(imports(CLI) - STDLIB), ["forgerun"])

src = open(CLI, encoding="utf-8").read()
tree = ast.parse(src)
C.true("the CLI never imports sqlite3", "sqlite3" not in imports(CLI))
strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
sql = re.compile(r"\b(SELECT\b.*\bFROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|CREATE\s+(TABLE|TRIGGER|INDEX)|"
                 r"PRAGMA|BEGIN\s+IMMEDIATE|COMMIT)\b", re.S | re.I)
C.check("the CLI holds no SQL", [s[:40] for s in strings if sql.search(s) and "Exit codes" not in s], [])
private = [n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr.startswith("_")
           and not n.attr.startswith("__")]
C.check("the CLI touches no private name of the package", private, [])
C.check("the CLI reaches the store only through public Store methods",
        sorted({n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                and isinstance(n.value, ast.Name) and n.value.id in ("st", "store")}),
        sorted({"info", "create_run", "close_run", "get_run", "add_task", "claim", "renew", "bind_execution",
                "complete", "ingest_event", "record_effect_intent", "confirm_effect", "record_fact",
                "recover", "export_jsonl", "export_trace", "import_trace", "replay", "resolve"}))
C.true("the CLI has no loop over rows, no sleep and no clock",
       not any(isinstance(n, ast.Name) and n.id in ("sleep", "time", "datetime") for n in ast.walk(tree)))

C.done()
