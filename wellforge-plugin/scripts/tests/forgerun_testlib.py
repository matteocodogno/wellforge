#!/usr/bin/env python3
"""Shared helpers for the forgerun suites (plain-Python style: check() counters, exit 1).

Also a tiny child-process driver (`python forgerun_testlib.py <command> ...`): crash hooks
are installed only here, in a test process, never by production code or an environment
variable. Commands:

  open <start_dir>                     open the store, print {"repository_id", "migrated"}
  open-wait <start_dir>                same, but block on stdin ("go") first - a barrier
                                       with no sleeping and no polling
  crash-open <point> <start_dir>       open the store, exiting 137 at the named crash point
  v2 ...                               prefix: install the synthetic v2 migration first
  effect-caller <start_dir> <json>     the caller of an external effect: record_effect_intent,
                                       print "intended", block on stdin (the effect "runs" while
                                       the parent drives another process), then confirm_effect,
                                       print "confirmed". The json holds task_id, holder, token,
                                       effect_id, kind, intent, verification, evidence.
  export-writer <start_dir> <json>     a second process that, on "go", writes n rounds of one
                                       runtime event + one fact to a run (export-during-writes test)
  write-meanwhile <start_dir> <json>   a second process: open with the shortest busy timeout, record
                                       one fact on run_id and print the result - or the error code

Run the suites with a SQLite >= 3.51.3 Python, e.g.
  uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-db.test.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)


class Checker:
    def __init__(self, name):
        self.name = name
        self.passed = 0
        self.failed = 0

    def check(self, desc, got, want):
        if got == want:
            self.passed += 1
        else:
            self.failed += 1
            print("  FAIL: %s\n        want %r\n        got  %r" % (desc, want, got))

    def true(self, desc, got):
        self.check(desc, bool(got), True)

    def raises(self, desc, code, fn):
        """fn() must raise StoreError with exactly this code."""
        from forgerun.errors import StoreError
        try:
            fn()
        except StoreError as e:
            self.check(desc, e.code, code)
            return e
        except Exception as e:  # noqa: BLE001 - report whatever came out
            self.check(desc, "%s: %s" % (type(e).__name__, e), code)
            return None
        self.check(desc, "no error", code)
        return None

    def done(self):
        print("\n%s: %d passed, %d failed" % (self.name, self.passed, self.failed))
        sys.exit(1 if self.failed else 0)


def need_supported_sqlite():
    import sqlite3
    if sqlite3.sqlite_version_info < (3, 51, 3):
        sys.stderr.write(
            "this suite needs a Python linking SQLite >= 3.51.3 (this one: %s). Run it with "
            "`uv run --managed-python --python 3.13 python <suite>`\n" % sqlite3.sqlite_version)
        sys.exit(2)


def git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    out = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True,
                         env=env)
    if out.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), out.stderr))
    return out.stdout


def make_tmp():
    """A temp root with symlinks resolved (macOS /var -> /private/var)."""
    return os.path.realpath(tempfile.mkdtemp(prefix="forgerun-test-"))


def make_repo(root, name="repo"):
    d = os.path.join(root, name)
    os.makedirs(d)
    git(d, "init", "-q", "-b", "main")
    for k, v in (("user.email", "t@t"), ("user.name", "T"), ("commit.gpgsign", "false")):
        git(d, "config", k, v)
    os.makedirs(os.path.join(d, "specs"))
    with open(os.path.join(d, "specs", "keep.md"), "w") as f:
        f.write("x\n")
    git(d, "add", "-A")
    git(d, "commit", "-q", "-m", "init")
    return d


def add_worktree(repo, name):
    wt = os.path.join(os.path.dirname(repo), name)
    git(repo, "worktree", "add", "-q", wt, "-b", name)
    return os.path.realpath(wt)


def tree_listing(root):
    """Every path under root (files, dirs, symlinks), relative and sorted."""
    out = []
    for dp, dns, fns in os.walk(root):
        for n in dns + fns:
            out.append(os.path.relpath(os.path.join(dp, n), root))
    return sorted(out)


def find_dbs(root):
    return [p for p in tree_listing(root) if os.path.basename(p).startswith("runstate")]


def mode(path):
    return os.stat(path).st_mode & 0o777


def cleanup(root):
    for dp, dns, _ in os.walk(root):
        for n in dns:
            try:
                os.chmod(os.path.join(dp, n), 0o700)
            except OSError:
                pass
    shutil.rmtree(root, ignore_errors=True)


def spawn(args, stdin=None):
    return subprocess.Popen([sys.executable, os.path.join(HERE, "forgerun_testlib.py")] + list(args),
                            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


# ── a store driven through every API path (replay and export suites) ──────────────────────
PLAN_FILE = os.path.join(os.path.dirname(SCRIPTS), "config", "workflows", "compiled", "mvp.plan.json")


def event(execution_id, seq, type_="message", source="harness", data=None, at=None):
    """A WF-005 event envelope (Event.to_json()) built by hand: no adapter needed."""
    return {"seq": seq, "type": type_, "execution_id": execution_id, "session_id": "sess-" + execution_id,
            "at": at or "2026-12-06T10:00:00.000000Z", "source": source, "data": data or {}}


def build_scenario(store, clock):
    """Drive `store` through every public operation and every recovery and resolve branch:
    all journal event types, every materialized table, repeats and refused calls. Returns the
    ids the suites assert on. Time moves only through `clock` (a FakeClock)."""
    n = [0]

    def rid():
        n[0] += 1
        return "sc-%d" % n[0]

    def task_in(run_id, ref=None, kind="task"):
        n[0] += 1
        return store.add_task(request_id=rid(), run_id=run_id, ref=ref or "t%d" % n[0],
                              ref_kind=kind)["task_id"]

    def lease(task_id, holder="w", dur=60, bind=None):
        c = store.claim(request_id=rid(), task_id=task_id, holder=holder, duration_s=dur)
        k = {"task_id": task_id, "holder": holder, "token": c["token"], "attempt_id": c["attempt_id"],
             "execution_id": bind}
        if bind:
            store.bind_execution(request_id=rid(), task_id=task_id, holder=holder, token=c["token"],
                                 execution_id=bind, session_id="sess-" + bind)
        return k

    def lk(k):
        return dict(task_id=k["task_id"], holder=k["holder"], token=k["token"])

    def intent(k, effect_id, kind="commit"):
        return store.record_effect_intent(request_id=rid(), effect_id=effect_id, kind=kind,
                                          intent={"message": "m-" + effect_id},
                                          verification={"id": effect_id}, **lk(k))

    def confirm(k, effect_id, outcome):
        return store.confirm_effect(request_id=rid(), effect_id=effect_id, outcome=outcome,
                                    evidence={"seen": outcome}, **lk(k))

    def done(k, outcome="succeeded", detail=None):
        return store.complete(request_id=rid(), outcome=outcome, detail=detail, **lk(k))

    with open(PLAN_FILE, "rb") as f:
        plan_bytes = f.read()
    step = json.loads(plan_bytes.decode("utf-8"))["steps"][0]["id"]

    def answers(table):
        return lambda ex: table.get(ex["execution_id"], ("unknown", {"why": "not scripted"}))

    out = {}
    run_a = store.create_run(request_id="sc-run-a", feature="001-replay", command="implement",
                             plan_bytes=plan_bytes)["run_id"]
    store.create_run(request_id="sc-run-a", feature="001-replay", command="implement",
                     plan_bytes=plan_bytes)  # a repeat: recorded result, nothing written
    out["run_a"] = run_a

    # 1 a step task: claim, renew twice, bind, events (terminal, late, duplicate), effects, complete
    ta = task_in(run_a, step, "step")
    ka = lease(ta, dur=60, bind="exec-a")
    clock.advance(10)
    store.renew(request_id=rid(), duration_s=120, **lk(ka))
    store.renew(request_id=rid(), **lk(ka))
    for i, (t, src, data) in enumerate([("session_started", "harness", {}), ("message", "harness", {"text": "hi"}),
                                        ("session_ended", "adapter", {"state": "succeeded"}),
                                        ("message", "harness", {"text": "late"})]):
        store.ingest_event(event=event("exec-a", i, t, src, data))
    store.ingest_event(event=event("exec-a", 1, "message", "harness", {"text": "hi"}))  # duplicate
    intent(ka, "eff-a1")
    confirm(ka, "eff-a1", "done")
    intent(ka, "eff-a2", "push")
    confirm(ka, "eff-a2", "not_done")
    done(ka, "succeeded", {"summary": "ok"})
    out["task_a"] = ta

    # 2 failed and cancelled outcomes
    kb = lease(task_in(run_a), bind="exec-b")
    store.ingest_event(event=event("exec-b", 0, "session_ended", "adapter", {"state": "failed"}))
    done(kb, "failed", {"reason": "x"})
    kc = lease(task_in(run_a), bind="exec-c")
    done(kc, "cancelled")

    # 3 the holder finds its own lease expired (committed, then refused)
    kd = lease(task_in(run_a), bind="exec-d", dur=30)
    clock.advance(31)
    try:
        store.renew(request_id=rid(), **lk(kd))
    except Exception as exc:  # noqa: BLE001 - lease_expired is the expected refusal
        out["expired_error"] = getattr(exc, "code", repr(exc))
    # a refused stale call and a conflicting reuse write nothing
    try:
        store.renew(request_id=rid(), task_id=kd["task_id"], holder="other", token=kd["token"])
    except Exception:  # noqa: BLE001
        pass

    # 4 recovery: ended + effect done -> ready, then a second attempt
    ke = lease(task_in(run_a), bind="exec-e", dur=30)
    intent(ke, "eff-e1")
    kf = lease(task_in(run_a), bind="exec-f", dur=30)
    intent(kf, "eff-f1")
    kg = lease(task_in(run_a), bind="exec-g", dur=30)
    kh = lease(task_in(run_a), bind="exec-h", dur=30)
    ki = lease(task_in(run_a), bind=None, dur=30)
    kj = lease(task_in(run_a), bind="exec-j", dur=30)
    intent(kj, "eff-j1")
    clock.advance(100)
    probe = answers({"exec-e": ("ended", {"state": "succeeded"}), "exec-f": ("not_found", {"code": "nf"}),
                     "exec-g": ("unknown", {}), "exec-h": ("active", {"pid": 1}),
                     "exec-d": ("ended", {"state": "failed"}), "exec-j": ("ended", {"state": "succeeded"})})
    verdicts = {"eff-e1": ("done", {"commit": "abc"}), "eff-f1": ("not_done", {"log": "none"}),
                "eff-j1": ("unknown", {"why": "cannot tell"})}
    dry = store.recover(request_id=rid(), session_probe=probe, verifier=lambda e: verdicts[e["effect_id"]],
                        apply=False)
    out["dry_changed"] = dry["changed"]
    rep = store.recover(request_id=rid(), session_probe=probe, verifier=lambda e: verdicts[e["effect_id"]])
    out["recover_changed"] = rep["changed"]
    store.recover(request_id=rid(), session_probe=probe, verifier=lambda e: verdicts[e["effect_id"]])  # idempotent
    for k in (ke, kf):
        k2 = lease(k["task_id"], bind="exec-%s2" % k["execution_id"][-1], dur=600)
        done(k2, "succeeded")
    kd2 = lease(kd["task_id"], bind="exec-d2", dur=600)
    done(kd2, "succeeded")

    # 5 resolve: a human decides - ready with effects, failed, cancelled
    store.resolve(request_id=rid(), task_id=kj["task_id"], decision="ready", resolved_by="alice",
                  note="verified by hand", effects={"eff-j1": "done"})
    kj2 = lease(kj["task_id"], bind="exec-j2", dur=600)
    done(kj2, "succeeded")
    store.resolve(request_id=rid(), task_id=kg["task_id"], decision="ready", resolved_by="alice")
    kg2 = lease(kg["task_id"], bind="exec-g2", dur=600)
    done(kg2, "cancelled")
    store.resolve(request_id=rid(), task_id=kh["task_id"], decision="failed", resolved_by="bob",
                  note="never ends")
    store.resolve(request_id=rid(), task_id=ki["task_id"], decision="cancelled", resolved_by="bob")

    # 6 every kind of fact, then close
    for i, kind in enumerate(("verdict", "fix_round", "extension", "eval_attempt", "agent", "revision",
                              "lifecycle", "drift_event", "env_fault")):
        store.record_fact(request_id=rid(), run_id=run_a, kind=kind, data={"i": i})
    store.close_run(request_id=rid(), run_id=run_a, result="completed")

    # 7 a run whose plan a human is asked about: recovery_required, then reopened, then closed
    run_b = store.create_run(request_id=rid(), feature="002-replay", command="orchestrate",
                             plan_bytes=plan_bytes)["run_id"]
    tb = task_in(run_b)
    store.recover(request_id=rid(), requested_plans={run_b: "0" * 64})
    store.resolve(request_id=rid(), run_id=run_b, decision="open", resolved_by="carol")
    kb2 = lease(tb, bind="exec-b2")
    done(kb2, "succeeded")
    store.close_run(request_id=rid(), run_id=run_b, result="partial")
    run_c = store.create_run(request_id=rid(), feature="003-replay", command="spike",
                             plan_bytes=plan_bytes)["run_id"]
    store.recover(request_id=rid(), requested_plans={run_c: "f" * 64})
    store.resolve(request_id=rid(), run_id=run_c, decision="closed", result="escalated", resolved_by="carol")
    out.update(run_b=run_b, run_c=run_c)

    # 8 a run left in flight: every non-terminal state, leases held, renewed, kept for a human
    run_d = store.create_run(request_id=rid(), feature="004-replay", command="implement",
                             plan_bytes=plan_bytes)["run_id"]
    d1 = lease(task_in(run_d), bind="exec-d1", dur=600)
    clock.advance(5)
    store.renew(request_id=rid(), duration_s=300, **lk(d1))
    store.ingest_event(event=event("exec-d1", 0, "session_started", "harness"))
    d2 = lease(task_in(run_d), bind="exec-d2x", dur=30)
    intent(d2, "eff-d2")
    d3 = lease(task_in(run_d), bind="exec-d3", dur=30)
    d6 = lease(task_in(run_d), bind="exec-d6", dur=30)
    clock.advance(100)
    store.recover(request_id=rid(), session_probe=answers({
        "exec-d2x": ("active", {"pid": 7}), "exec-d3": ("unknown", {}),
        "exec-d6": ("ended", {"state": "failed"})}), verifier=lambda e: ("unknown", {"why": "later"}))
    lease(task_in(run_d))  # claimed, no execution yet
    task_in(run_d)  # pending
    out["run_d"] = run_d

    # 9 a historical import (WF-007 T7): a recorded trace, read-only, no tasks or events of its own
    imported = store.import_trace(os.path.join(HERE, "fixtures", "forgerun", "v2-trace.json"),
                                  request_id=rid())
    out["historical"] = imported["run_id"]
    return out


# ── synthetic v2 migration: lets the suites exercise v1 -> v2 and mid-migration crashes ──
def install_synthetic_v2():
    from forgerun import migrations
    if migrations.SCHEMA_VERSION >= 2:
        return
    migrations.MIGRATIONS.append(
        (2, ["CREATE TABLE synthetic_v2 (k TEXT PRIMARY KEY)",
             "INSERT INTO synthetic_v2 VALUES ('applied')"]))
    migrations.SCHEMA_VERSION = 2


def _effect_caller(start, spec):
    from forgerun import Store
    s = Store.open(start)
    common = dict(task_id=spec["task_id"], holder=spec["holder"], token=spec["token"],
                  effect_id=spec["effect_id"])
    s.record_effect_intent(request_id="ec-intent", kind=spec["kind"], intent=spec["intent"],
                           verification=spec["verification"], **common)
    # no transaction may be open here: the "effect" happens between the two calls
    print(json.dumps({"stage": "intended", "in_transaction": s._conn.in_transaction}), flush=True)
    sys.stdin.readline()
    s.confirm_effect(request_id="ec-confirm", outcome="done", evidence=spec["evidence"], **common)
    print(json.dumps({"stage": "confirmed"}), flush=True)
    s.close()
    return 0


def _write_meanwhile(start, spec):
    from forgerun import Store
    from forgerun.errors import StoreError
    s = Store.open(start, busy_timeout_ms=100)  # the shortest: a held write lock fails fast
    try:
        out = s.record_fact(request_id=spec["request_id"], run_id=spec["run_id"], kind="agent",
                            data={"by": "second-process"})
        print(json.dumps({"ok": True, "journal_id": out["journal_id"]}))
        return 0
    except StoreError as e:
        print(json.dumps({"ok": False, "error": e.code}))
        return 1
    finally:
        s.close()


def _export_writer(start, spec):
    """A second process that keeps writing to one run while the parent exports it: ready ->
    (parent writes "go") -> `n` rounds of one runtime event and one fact, each its own commit."""
    from forgerun import Store
    s = Store.open(start)
    print("ready", flush=True)
    sys.stdin.readline()
    for i in range(spec["n"]):
        s.ingest_event(event=event(spec["execution_id"], spec["first_seq"] + i, "message", "harness",
                                   {"i": i}))
        s.record_fact(request_id="w-%d" % i, run_id=spec["run_id"], kind="agent", data={"i": i})
    print(json.dumps({"done": spec["n"]}), flush=True)
    s.close()
    return 0


def _driver(argv):
    from forgerun import hooks, Store
    from forgerun.errors import StoreError
    if argv and argv[0] == "effect-caller":
        return _effect_caller(argv[1], json.loads(argv[2]))
    if argv and argv[0] == "write-meanwhile":
        return _write_meanwhile(argv[1], json.loads(argv[2]))
    if argv and argv[0] == "export-writer":
        return _export_writer(argv[1], json.loads(argv[2]))
    if argv and argv[0] == "v2":
        install_synthetic_v2()
        argv = argv[1:]
    cmd = argv[0]
    migrated = []
    hooks.install("mid_migration", lambda: migrated.append(1))
    if cmd == "open-wait":
        sys.stdin.readline()
    elif cmd == "crash-open":
        point = argv[1]
        hooks.install(point, lambda: os._exit(137))
    start = argv[-1]
    try:
        s = Store.open(start)
    except StoreError as e:
        print(json.dumps({"error": e.code}))
        return 3
    info = s.info()
    print(json.dumps({"repository_id": info["repository_id"], "migrated": bool(migrated),
                      "schema_version": info["schema_version"]}))
    s.close()
    return 0


if __name__ == "__main__":
    sys.exit(_driver(sys.argv[1:]))
