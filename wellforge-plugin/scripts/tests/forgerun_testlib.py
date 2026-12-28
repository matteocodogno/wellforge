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


# ── schema v2 (WF-008 T2): a store with a claimed attempt, and raw SQL beside the API ────
V2_TABLES = ("resource_obligations", "attempt_bindings", "attempt_seals", "runtime_retirements",
             "credential_exposures")
NODE, RUNTIME, DAEMON, ENDPOINT = "node-1", "rt-1", "dm-1", "unix:///run/forge/docker.sock"
DIGEST = "d" * 64


def raw_conn(store_or_path):
    """A plain sqlite3 connection to the store file: autocommit, foreign keys OFF (the sqlite3
    default) - what a script, a debugger or a hostile writer has. No forgerun code is involved."""
    import sqlite3
    path = store_or_path if isinstance(store_or_path, str) else store_or_path.location.path
    c = sqlite3.connect(path, isolation_level=None, timeout=10)
    c.execute("PRAGMA busy_timeout=10000")
    return c


class World:
    """One native run in a fresh git repo's store with `Store` handles and raw access. `task()`
    adds a task, `lease()` claims it (holder "w") and returns the ids the obligation calls need."""

    def __init__(self, root, name="w", clock=None):
        from forgerun import FakeClock, Store
        self.repo = make_repo(root, name)
        self.clock = clock or FakeClock()
        self.s = Store.open(self.repo, clock=self.clock)
        with open(PLAN_FILE, "rb") as f:
            self.plan = f.read()
        self.run_id = self.s.create_run(request_id="w-run", feature="wf008", command="implement",
                                        plan_bytes=self.plan)["run_id"]
        self.n = 0

    def rid(self):
        self.n += 1
        return "w-%d" % self.n

    def raw(self):
        return raw_conn(self.s)

    def task(self, run_id=None):
        return self.s.add_task(request_id=self.rid(), run_id=run_id or self.run_id,
                               ref="t%d" % self.n, ref_kind="task")["task_id"]

    def lease(self, task_id=None, holder="w", dur=600, bind=True):
        task_id = task_id or self.task()
        c = self.s.claim(request_id=self.rid(), task_id=task_id, holder=holder, duration_s=dur)
        k = {"task_id": task_id, "holder": holder, "token": c["token"], "attempt_id": c["attempt_id"],
             "run_id": self.run_id}
        if bind:
            self.s.bind_execution(request_id=self.rid(), task_id=task_id, holder=holder,
                                  token=c["token"], execution_id="x-" + c["attempt_id"])
        return k

    def raw_binding(self, attempt_id, node=NODE, runtime=RUNTIME, digest=DIGEST):
        c = self.raw()
        c.execute("INSERT INTO attempt_bindings (attempt_id, node_id, node_binding_digest, runtime_id, "
                  "profile, bound_at) VALUES (?, ?, ?, ?, 'autonomous', ?)",
                  (attempt_id, node, digest, runtime, self.clock.now()))
        c.close()

    def raw_seal(self, attempt_id, seal_id="seal-1"):
        c = self.raw()
        c.execute("INSERT INTO attempt_seals (attempt_id, seal_id, sealed_at, sealed_by, request_id) "
                  "VALUES (?, ?, ?, 'verifier', 'r')", (attempt_id, seal_id, self.clock.now()))
        c.close()

    def raw_retirement(self, runtime=RUNTIME):
        c = self.raw()
        c.execute("INSERT INTO runtime_retirements (runtime_id, retirement_id, evidence_class, "
                  "authorized_by, record, at) VALUES (?, 'ret-1', 'attested_loss', 'admin', '{}', ?)",
                  (runtime, self.clock.now()))
        c.close()


OB_COLS = ("obligation_id", "run_id", "task_id", "attempt_id", "node_id", "runtime_id", "daemon_id",
           "endpoint", "kind", "role", "name", "nonce", "guards", "object_id", "ever_held", "state",
           "barrier_ref", "revision", "evidence", "opened_at", "updated_at")


def ob_insert(raw, k, obligation_id, verb="INSERT", suffix="", **over):
    """Insert one obligation row for the lease `k` (World.lease), `open` unless overridden. `verb` is the
    statement's head (`INSERT`, `INSERT OR REPLACE`, `REPLACE`): the replacement paths of plan 19 A4."""
    row = {"obligation_id": obligation_id, "run_id": k["run_id"], "task_id": k["task_id"],
           "attempt_id": k["attempt_id"], "node_id": NODE, "runtime_id": RUNTIME, "daemon_id": DAEMON,
           "endpoint": ENDPOINT, "kind": "container", "role": "worker", "name": "n-" + obligation_id,
           "nonce": "nonce-" + obligation_id, "guards": None, "object_id": None, "ever_held": 0,
           "state": "open", "barrier_ref": None, "revision": 0, "evidence": None,
           "opened_at": "2026-01-01T00:00:00.000000Z", "updated_at": "2026-01-01T00:00:00.000000Z"}
    row.update(over)
    raw.execute("%s INTO resource_obligations (%s) VALUES (%s)%s" % (
        verb, ", ".join(OB_COLS), ", ".join("?" * len(OB_COLS)), suffix), [row[c] for c in OB_COLS])
    return row


def ob_state(raw, obligation_id):
    r = raw.execute("SELECT state, revision, object_id, ever_held, barrier_ref FROM resource_obligations "
                    "WHERE obligation_id = ?", (obligation_id,)).fetchone()
    return None if r is None else tuple(r)




# ── the released v1 client (plugin-v2.80.0), as a separate process ───────────────────────
V1_ROOT = os.path.join(HERE, "fixtures", "forgerun-v1")
V2_ROOT = os.path.join(HERE, "fixtures", "forgerun-v2")  # the last schema-v2 client (WF-009 base 2391cc9)


class V1Client:
    """The `forgerun` package of the released plugin (fixtures/forgerun-v1, `python3 -I`) in its own
    process, holding ONE connection for as long as the test wants: open it before a migration and
    its prepared statements are the ones the migration must not outlive. Every request is one JSON
    line; a reply is `{"ok": v}`, `{"error": code}`, `{"exception": type}`, or `{"died": rc}`."""

    def __init__(self, root=V1_ROOT):
        self.p = subprocess.Popen([sys.executable, "-I", os.path.join(root, "driver.py"), root],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True)

    def send(self, **req):
        try:
            self.p.stdin.write(json.dumps(req) + "\n")
            self.p.stdin.flush()
        except BrokenPipeError:
            return {"died": self.p.wait()}
        line = self.p.stdout.readline()
        if not line:
            return {"died": self.p.wait(), "stderr": self.p.stderr.read()[-400:]}
        return json.loads(line)

    def open(self, start, clock="2026-01-01T00:00:00.000000Z", crash=None):
        return self.send(op="open", start=start, clock=clock, crash=crash)

    def call(self, method, probe=None, **kwargs):
        return self.send(op="call", method=method, kwargs=kwargs, probe=probe)

    def ok(self, method, **kwargs):
        r = self.call(method, **kwargs)
        assert "ok" in r, (method, r)
        return r["ok"]

    def sql(self, sql, *args):
        return self.send(op="sql", sql=sql, args=list(args))

    def version(self):
        return self.send(op="version")

    def advance(self, seconds):
        return self.send(op="clock", advance=seconds)

    def close(self):
        if self.p.poll() is None:
            self.send(op="close")
            self.p.wait()
        for f in (self.p.stdin, self.p.stdout, self.p.stderr):
            try:
                f.close()
            except OSError:
                pass


class V2Client(V1Client):
    """The same driver over the schema-v2 client (fixtures/forgerun-v2)."""

    def __init__(self):
        super().__init__(V2_ROOT)


def v1_populate(v1, tag="m"):
    """A modest history written through the v1 client: a run, claimed and renewed tasks, events,
    effects (done, not_done, unresolved), a completion, a recovery pass, facts and a close. Returns
    the ids. Enough for a migration to have something to preserve and replay to verify."""
    out = {}
    r = v1.ok("create_run", request_id=tag + "-run", feature="001-" + tag, command="implement",
              plan_path=PLAN_FILE)
    out["run_id"] = run = r["run_id"]
    tasks = [v1.ok("add_task", request_id="%s-t%d" % (tag, i), run_id=run, ref="t%d" % i,
                   ref_kind="task")["task_id"] for i in range(4)]
    out["tasks"] = tasks
    for i, t in enumerate(tasks[:3]):
        c = v1.ok("claim", request_id="%s-c%d" % (tag, i), task_id=t, holder="w", duration_s=600)
        k = {"task_id": t, "holder": "w", "token": c["token"]}
        out.setdefault("claims", []).append(dict(k, attempt_id=c["attempt_id"]))
        v1.ok("renew", request_id="%s-r%d" % (tag, i), **k)
        v1.ok("bind_execution", request_id="%s-b%d" % (tag, i), execution_id="%s-x%d" % (tag, i),
              session_id="s%d" % i, **k)
    k0, k1, k2 = out["claims"]
    k0 = {x: k0[x] for x in ("task_id", "holder", "token")}
    k1 = {x: k1[x] for x in ("task_id", "holder", "token")}
    v1.ok("ingest_event", event=event("%s-x0" % tag, 0, "session_started"))
    v1.ok("record_effect_intent", request_id=tag + "-e0", effect_id=tag + "-eff0", kind="commit",
          intent={"m": 1}, verification={"id": 1}, **k0)
    v1.ok("confirm_effect", request_id=tag + "-e0c", effect_id=tag + "-eff0", outcome="done",
          evidence={"seen": 1}, **k0)
    v1.ok("complete", request_id=tag + "-done0", outcome="succeeded", **k0)
    v1.ok("record_effect_intent", request_id=tag + "-e1", effect_id=tag + "-eff1", kind="push",
          intent={"m": 2}, verification={"id": 2}, **k1)  # left intended: unresolved
    v1.ok("record_fact", request_id=tag + "-f", run_id=run, kind="verdict", data={"v": 1})
    return out


def without_trigger(raw, name, fn):
    """Run fn() with trigger `name` dropped, then restore it from its own recorded SQL. For building a
    state the schema forbids (a blocking obligation under a finished task) in a throwaway store, so a
    gate can be shown to hold on its own. The schema is byte-identical afterwards."""
    sql = raw.execute("SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = ?", (name,)).fetchone()[0]
    raw.execute("DROP TRIGGER %s" % name)
    try:
        return fn()
    finally:
        raw.execute(sql)


def v2_snapshot(conn):
    """Every v1 table and every v2 table, whole (what a refused v1 operation must leave unchanged)."""
    out = snapshot(conn)
    for t in V2_TABLES:
        out[t] = [tuple(r) for r in conn.execute("SELECT * FROM %s ORDER BY rowid" % t)]
    return out


V3_TABLES = ("run_requests", "task_specs", "task_edges", "approvals", "budgets", "attempt_deadlines",
             "usage_snapshots", "deliveries", "run_heads", "node_journal")


V4_TABLES = ("attempt_authorizations",)


def v3_snapshot(conn):
    """Every v1, v2, v3 and v4 table, whole (meta included): what a refused write must leave unchanged."""
    out = v2_snapshot(conn)
    for t in V3_TABLES + V4_TABLES:
        out[t] = [tuple(r) for r in conn.execute("SELECT * FROM %s ORDER BY rowid" % t)]
    return out
