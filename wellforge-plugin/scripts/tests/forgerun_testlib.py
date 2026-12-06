#!/usr/bin/env python3
"""Shared helpers for the forgerun suites (plain-Python style: check() counters, exit 1).

The child-process driver (crash hooks, file clock, barriers, the per-command table) lives in
`forgerun_driver.py`; `spawn()` here starts it. Crash hooks are installed only there, in a test
process, never by production code or an environment variable.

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
    # maintenance.auto/gc.auto off: git's detached post-commit maintenance drops a transient
    # .git/objects/maintenance.lock that tree-listing assertions would see (a 1-in-30 flake)
    for k, v in (("user.email", "t@t"), ("user.name", "T"), ("commit.gpgsign", "false"),
                 ("maintenance.auto", "false"), ("gc.auto", "0")):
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
    return subprocess.Popen([sys.executable, os.path.join(HERE, "forgerun_driver.py")] + list(args),
                            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


TABLES = ("meta", "plans", "runs", "tasks", "attempts", "executions", "journal", "runtime_events",
          "effects", "requests")


def snapshot(conn):
    """Every table, whole, as comparable rows (ordered by rowid). What a killed transaction must
    have left exactly as it was."""
    out = {}
    for t in TABLES:
        cur = conn.execute("SELECT * FROM %s ORDER BY rowid" % t)
        out[t] = [tuple(r) for r in cur.fetchall()]
    return out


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
    # (needs_human -> ready names the open attempt and decides every effect; from recovery_required
    # a person can only end a task, administratively)
    store.resolve(request_id=rid(), task_id=kj["task_id"], decision="ready", resolved_by="alice",
                  note="verified by hand", effects={"eff-j1": "done"})
    kj2 = lease(kj["task_id"], bind="exec-j2", dur=600)
    done(kj2, "succeeded")
    store.resolve(request_id=rid(), task_id=kg["task_id"], decision="ready", resolved_by="alice",
                  attempt="lost")
    kg2 = lease(kg["task_id"], bind="exec-g2", dur=600)
    done(kg2, "cancelled")
    store.resolve(request_id=rid(), task_id=kh["task_id"], decision="failed", resolved_by="bob",
                  note="never ends")  # administrative: its attempt stays running
    store.resolve(request_id=rid(), task_id=ki["task_id"], decision="cancelled", resolved_by="bob")

    # 6 every kind of fact, then close
    for i, kind in enumerate(("verdict", "fix_round", "extension", "eval_attempt", "agent", "revision",
                              "lifecycle", "drift_event", "env_fault")):
        store.record_fact(request_id=rid(), run_id=run_a, kind=kind, data={"i": i})
    store.close_run(request_id=rid(), run_id=run_a, result="completed")

    # 7 a run whose plan a human is asked about: recovery_required, then ended administratively
    run_b = store.create_run(request_id=rid(), feature="002-replay", command="orchestrate",
                             plan_bytes=plan_bytes)["run_id"]
    tb = task_in(run_b)
    kb2 = lease(tb, bind="exec-b2")
    done(kb2, "succeeded")
    store.recover(request_id=rid(), requested_plans={run_b: "0" * 64})
    store.resolve(request_id=rid(), run_id=run_b, decision="closed", result="partial", resolved_by="carol")
    run_c = store.create_run(request_id=rid(), feature="003-replay", command="spike",
                             plan_bytes=plan_bytes)["run_id"]
    store.recover(request_id=rid(), requested_plans={run_c: "f" * 64})
    store.resolve(request_id=rid(), run_id=run_c, decision="closed", result="escalated", resolved_by="carol")
    out.update(run_b=run_b, run_c=run_c)

    # 7b an administrative close that abandons a never-started task and lists a ready one (AC-6.8)
    run_e = store.create_run(request_id=rid(), feature="005-replay", command="implement",
                             plan_bytes=plan_bytes)["run_id"]
    lease(task_in(run_e), bind="exec-e1", dur=30)
    task_in(run_e)  # never started: pending, no attempt
    clock.advance(100)
    store.recover(request_id=rid(), session_probe=answers({"exec-e1": ("ended", {})}))  # -> ready
    store.recover(request_id=rid(), requested_plans={run_e: "0" * 64})
    store.resolve(request_id=rid(), run_id=run_e, decision="closed", result="partial", resolved_by="carol")
    out["run_e"] = run_e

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
