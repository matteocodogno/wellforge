#!/usr/bin/env python3
"""forgesched end-to-end scenarios on the REAL components (WF-009 T11; specs/20261211-headless-runner plan §13, §17 R2;
AC-1.1-AC-10.1, AC-12.2).

What is real: a `serve` PROCESS (forge-sched.py's own `serve()`), the gateway socket (every submit, approve, cancel and
status is a `forge-sched.py` client process or `gateway.call`), the scheduler and the attempt supervisor, WF-008A
`run_attempt` with real controller and verifier processes, real git, the WF-007 store. The fake execution adapter
(`exec_worker.py`) is the harness; the native gates run a committed stand-in (the real ones need the project's check
toolchain, R14), and `record-review` runs for real. No `run_attempt` double. `forgesched_scenlib.py` holds the wiring.

Backends (parametrized):
  container  runs where WF_DOCKER_SOCKET is set. macOS: Docker Desktop (~/.docker/run/docker.sock, WF_DOCKER_PROFILE=
             docker-desktop, a DEVELOPMENT profile); Linux CI: rootful dockerd (linux-rootful). The worker image is built as
             test setup exactly as forgeworker-docker.test.py builds it, then reused by every attempt.
  host       Linux: every scenario (host termination is verifiable there). macOS: exactly one scenario,
             s11_macos_host_unverified: a host process group is never proven gone (R2), so the attempt ends
             termination_unverified, recovery runs, the task waits for a person (needs_human).

Environment: WF_DOCKER_SOCKET (the daemon), WF_DOCKER_PROFILE (docker-desktop | linux-rootful | ...), WF_REQUIRE_DOCKER=1
(CI: no socket FAILS the suite; without it the container backend prints "not a verification" and is skipped),
WF_DOCKER_KEEP_IMAGE=1 / WF_SCEN_IMAGE_TAG (a developer loop), WF_SCEN_ONLY=s01,s05 (a subset), WF_SCEN_BACKENDS=container.
WF_S13_EXPECT=refused (CI only, environment remediation round 5): run s13 as the refusal demonstration - the `unrestricted` workload must be
REFUSED by WF-008A (unrestricted_unsafe_host, a hit on the metadata endpoint) because this runner's containers can reach it.

Run: .venv/bin/python scripts/tests/forgesched-scenarios.test.py
"""
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import forgesched_scenlib as S  # noqa: E402
import forgerun_testlib as T  # noqa: E402

S.prune_checkout_paths()        # staged mode: forgerun_testlib put the checkout's scripts dir first on sys.path; the staged one must win
T.need_supported_sqlite()
C = T.Checker("forgesched-scenarios")
SOCK = os.environ.get("WF_DOCKER_SOCKET")
REQUIRE = os.environ.get("WF_REQUIRE_DOCKER") == "1"
PROFILE = os.environ.get("WF_DOCKER_PROFILE", "")
S13_EXPECT = os.environ.get("WF_S13_EXPECT", "")
ONLY = tuple(x for x in os.environ.get("WF_SCEN_ONLY", "").split(",") if x)
WANT = tuple(x for x in os.environ.get("WF_SCEN_BACKENDS", "").split(",") if x)
SUITE = secrets.token_hex(4)
LINUX, DARWIN = sys.platform.startswith("linux"), sys.platform == "darwin"
RESULTS = []                                   # (backend, scenario, "pass" | "FAIL", seconds)

_wd = threading.Timer(int(os.environ.get("WF_SCEN_WATCHDOG", "2700")),
                      lambda: (print("WATCHDOG: the scenario suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()


def fail(msg):
    C.failed += 1
    print("  FAIL: %s" % msg)


# ═══ which backends run here ═════════════════════════════════════════════════════════════════════════════════════
BACKENDS = []
if SOCK and os.path.exists(SOCK):
    BACKENDS.append("container")
elif REQUIRE:
    fail("WF_REQUIRE_DOCKER is set and there is no Docker endpoint (WF_DOCKER_SOCKET %s): the container backend must "
         "run here" % (SOCK or "is not set"))
else:
    print("# SKIPPED container backend: not a verification - WF_DOCKER_SOCKET %s. Set it to a daemon's socket "
          "(macOS: ~/.docker/run/docker.sock with WF_DOCKER_PROFILE=docker-desktop); CI sets WF_REQUIRE_DOCKER=1 so it "
          "cannot be skipped there." % ("is not set" if not SOCK else "names %s, which does not exist" % SOCK))
if LINUX or DARWIN:
    BACKENDS.append("host")
if WANT:
    BACKENDS = [b for b in BACKENDS if b in WANT]
if PROFILE == "docker-desktop" and "container" in BACKENDS:
    print("# NOTE: Docker Desktop is DEVELOPMENT-ONLY: these container results are labelled so and never stand for an "
          "autonomous profile.")

ok_, why_ = S.assert_runtime_isolated("test process, before the rigs")
if not ok_:
    fail("the test process resolved runtime code from the checkout, not the staged installation: %s" % why_)
    C.done()
PY = S.protected_interpreter()
if PY is None:
    fail("no interpreter on this machine passes WF-008A's first-stage closure check with SQLite >= 3.51.3: the node "
         "cannot be provisioned")
    C.done()


# ═══ scenario plumbing ═══════════════════════════════════════════════════════════════════════════════════════════
class Ctx:
    """One backend: the rig, the main serve (concurrency 2) and a store reader on its state."""


def scenario(fn):
    fn.scenario = fn.__name__
    return fn


class NotApplicable(Exception):
    """A scenario whose subject does not exist on this backend. Reported `n/a` with the reason - never `pass`, never counted as
    evidence (TD-SCEN-NA)."""


def need_native(ctx):
    """D-NATCONT-1/I13: submit refuses `profile: native` on the container backend unless the trusted history verifier is usable
    (verification_unavailable / native_history_unavailable; s16 asserts it; this rig configures none), so a scenario whose subject
    is a native run does not apply there. Its subject is
    covered on the host backend; the refusal itself is the container's evidence."""
    if ctx.backend == "container":
        raise NotApplicable("native runs are refused on the container backend at submit (D-NATCONT-1, asserted by s16)")


def run_scenario(ctx, fn):
    name = fn.__name__
    if ONLY and not any(name.startswith(o) for o in ONLY):
        return
    print("# [%s] %s: %s" % (ctx.backend, name, (fn.__doc__ or "").strip().splitlines()[0]))
    before = C.failed
    t0 = time.monotonic()
    try:
        fn(ctx)
    except NotApplicable as e:
        dt = time.monotonic() - t0
        if C.failed != before:
            fail("%s raised NotApplicable after a check had failed" % name)
        RESULTS.append((ctx.backend, name, "n/a", dt))
        print("#   [%s] %s: NOT APPLICABLE - %s (not a verification, not counted)" % (ctx.backend, name, e))
        return
    except Exception as e:  # noqa: BLE001
        fail("%s raised %s: %s" % (name, type(e).__name__, e))
        traceback.print_exc()
        for s in ctx.rig.serves:
            if s.proc is not None and s.proc.poll() is not None:
                print("#   serve %s exited %s; log tail:\n%s" % (s.state, s.proc.returncode, s.tail(1500)))
    dt = time.monotonic() - t0
    RESULTS.append((ctx.backend, name, "pass" if C.failed == before else "FAIL", dt))
    print("#   [%s] %s: %s in %.1fs" % (ctx.backend, name, "pass" if C.failed == before else "FAIL", dt))


def submit(ctx, req, state=None):
    """`forge-sched.py submit` through the socket: (exit code, reply)."""
    rc, rep = S.cli(state or ctx.main, "submit", payload=req)
    if rc != 0 or not rep.get("ok"):
        print("#   submit refused (exit %s): %s" % (rc, json.dumps(rep, sort_keys=True)[:1500]))      # the reply names why
    return rc, rep


def closed(ctx, run_id, timeout=None, reader=None):
    r = reader or ctx.R
    return S.wait_for(lambda: (lambda v: v if v["state"] != "open" else None)(r.view(run_id)), timeout or ctx.slow,
                      what="run %s closed" % run_id)


def task(view, ref):
    return next(t for t in view["tasks"] if t["ref"] == ref)


def attempt_detail(r, attempt_id):
    import json
    rows = r.query("SELECT data FROM journal WHERE attempt_id = ? AND type = 'task.completed' ORDER BY id", (attempt_id,))
    return json.loads(rows[-1]["data"]).get("detail") if rows else None


def refusals(r):
    return [e.get("code") for e in r.node_journal("refusal")]


def wait_live(ctx, run_id, ref, seq=None, timeout=None, reader=None):
    r = reader or ctx.R

    def got():
        for a in r.live():
            if a["run_id"] == run_id and a["ref"] == ref and (seq is None or a["seq"] == seq) and a["state"] == "running":
                return a
        return None
    return S.wait_for(got, timeout or ctx.slow, what="%s attempt running" % ref)


def run_view_digest(v):
    return (v["state"], sorted((t["ref"], t["state"], len(t["attempts"]),
                                tuple(a["state"] for a in t["approvals"])) for t in v["tasks"]),
            (v.get("head") or {}).get("head_sha"))


# ═══ the scenarios ═══════════════════════════════════════════════════════════════════════════════════════════════
@scenario
def s01_fake_end_to_end(ctx):
    """AC-1.1, AC-1.2, AC-1.3: a native run submitted through the socket executes headless to `accepted`; harness success
    with a failing verify is `incomplete`."""
    need_native(ctx)
    L = ctx.serve.launcher()
    print("#   serve launcher: %s" % L)
    C.check("s01 no TTY: serve's stdin is /dev/null (not a tty), it leads its own session, it has no controlling terminal",
            (L["stdin_isatty"], L["sid_is_pid"], L["controlling_terminal"]), (False, True, False))
    rc, rep = submit(ctx, ctx.rig.request("s01 happy path", paths=("src/s01/**",)))
    C.check("s01 forge-sched.py submit through the gateway socket is accepted", (rc, rep.get("ok")), (0, True))
    run = rep["run_id"]
    ctx.s01_accepted = run
    v = closed(ctx, run)
    verdict = S.close_verdict(ctx.R, run)
    print("#   s01 run %s: %s %s, tasks %s" % (run, v["state"], verdict, S.task_states(v)))
    C.check("s01 every task succeeded and the run closed accepted (result completed)",
            (S.task_states(v), v["state"], v["result"], verdict),
            ({"prepare": "succeeded", "spec-approval": "succeeded", "execute": "succeeded", "review": "succeeded",
              "verify": "succeeded", "close": "succeeded"}, "closed", "completed", "accepted"))
    ex = task(v, "execute")["attempts"][-1]
    C.check("s01 execute: harness outcome and delivery outcome recorded apart (success / accepted), head moved to it",
            (ex["delivery"]["harness_outcome"], ex["delivery"]["delivery_outcome"],
             ex["delivery"]["output_sha"] == (v["head"] or {}).get("head_sha")), ("success", "accepted", True))
    attempts = [a["attempt_id"] for t in v["tasks"] for a in t["attempts"]]
    journaled = {r["attempt_id"] for r in ctx.R.query(
        "SELECT DISTINCT attempt_id FROM journal WHERE run_id = ? AND attempt_id IS NOT NULL", (run,))}
    kinds = {r["type"] for r in ctx.R.query("SELECT DISTINCT type FROM journal WHERE run_id = ?", (run,))}
    C.check("s01 every attempt transition is in the WF-007 journal (run, task and attempt events)",
            (set(attempts) <= journaled, {"run.created", "task.claimed", "task.completed", "run.closed"} <= kinds),
            (True, True))
    head = (v["head"] or {}).get("head_sha")
    spec_base = S.git(ctx.rig.src, "show", "%s:specs/0001-demo/spec.md" % ctx.rig.base)
    spec_head = S.git(os.path.join(ctx.main, "repo.git"), "show", "refs/heads/wf/%s:specs/0001-demo/spec.md" % run)
    C.check("s01 AC-1.3: the run never wrote spec status (the spec at the published head is the spec at base)",
            (spec_head == spec_base, "status:" in spec_head, S.git(os.path.join(ctx.main, "repo.git"), "rev-parse",
                                                                 "refs/heads/wf/%s" % run) == head), (True, False, True))
    # AC-1.2: harness success, verify fails -> incomplete, never accepted
    rc, rep = submit(ctx, ctx.rig.request("s01 verify fails", tag="verify-fail", paths=("src/s01b/**",),
                                          budgets={"max_remediation": 0}))
    run2 = rep["run_id"]
    ctx.s01_incomplete = run2
    v = closed(ctx, run2)
    ex = task(v, "execute")["attempts"][-1]["delivery"]
    print("#   s01 verify-fail run %s: %s %s, tasks %s" % (run2, v["state"], S.close_verdict(ctx.R, run2), S.task_states(v)))
    C.check("s01 AC-1.2: harness success + accepted delivery, verify exit 2 -> the run is incomplete (result partial)",
            (ex["harness_outcome"], ex["delivery_outcome"], task(v, "verify")["state"], S.close_verdict(ctx.R, run2),
             v["result"]), ("success", "accepted", "failed", "incomplete", "partial"))


@scenario
def s02_dispatch_profiles(ctx):
    """AC-2.1, AC-2.3, AC-3.2: full runs every step including gate:ci; native at critical risk is refused at submit with
    zero attempts; full on the Claude Code capabilities is plan_not_executable with no rows written."""
    rc, rep = submit(ctx, ctx.rig.request("s02 full", profile="full", rigor="mvp", paths=("src/s02/**",)))
    C.check("s02 a full-profile submit is accepted", (rc, rep.get("ok")), (0, True))
    run = rep["run_id"]
    v = closed(ctx, run)
    st = S.task_states(v)
    print("#   s02 full run %s: %s %s, tasks %s" % (run, v["state"], S.close_verdict(ctx.R, run), st))
    C.check("s02 full: one task per plan step plus gate:ci, every one succeeded, the run accepted",
            (sorted(st), set(st.values()), S.close_verdict(ctx.R, run)),
            (sorted(["specify", "spec-approval", "tasks", "implement", "security-review", "verify", "record", "close",
                     "gate:ci"]), {"succeeded"}, "accepted"))
    procs = sorted({(t["spec"] or {}).get("procedure") for t in v["tasks"] if (t["spec"] or {}).get("kind") in
                    ("harness", "gate")})
    C.check("s02 full: every stage ran its own procedure, gate:ci ran procedure ci", procs, ["ci", "implement", "spec", "tasks"])
    gci, cl = task(v, "gate:ci"), task(v, "close")
    C.check("s02 AC-3.2 completion edge: close started only after gate:ci succeeded",
            cl["attempts"][0]["created_at"] >= gci["attempts"][-1]["ended_at"], True)
    runs0, attempts0 = len(ctx.R.runs()), ctx.R.query("SELECT count(*) AS n FROM attempts")[0]["n"]
    rc, rep = submit(ctx, ctx.rig.request("s02 native critical", risk="critical"))
    first = "verification_unavailable" if ctx.backend == "container" else "profile_not_permitted"   # D-NATCONT-1 is checked first
    C.check("s02 native at critical effective risk: refused at submit (%s)" % first,
            (rc, rep.get("error"), rep.get("journaled")), (1, first, True))
    rc, rep = submit(ctx, ctx.rig.request("s02 full on claude code", profile="full", rigor="mvp", adapter="claude-code"))
    print("#   s02 full on claude-code: %s %s" % (rep.get("error"), [m.get("step") or m.get("task") for m in
                                                                   (rep.get("detail") or {}).get("missing", [])]))
    C.check("s02 full on the Claude Code capabilities: plan_not_executable naming the missing steps",
            (rc, rep.get("error"), len((rep.get("detail") or {}).get("missing") or []) > 0), (1, "plan_not_executable", True))
    C.check("s02 neither refusal wrote a run or an attempt", (len(ctx.R.runs()), ctx.R.query(
        "SELECT count(*) AS n FROM attempts")[0]["n"]), (runs0, attempts0))
    C.check("s02 both refusals are journaled", refusals(ctx.R)[-2:], [first, "plan_not_executable"])


@scenario
def s03_concurrency_and_edges(ctx):
    """AC-3.1, AC-3.2, AC-3.3: the node bound (2) is never exceeded (sampled live and from the attempt intervals); start
    edges order each run; overlapping footprints never run together."""
    need_native(ctx)
    samples, both, stop = [], [], threading.Event()
    runs = {}

    def sampler():
        while not stop.is_set():
            try:
                live = ctx.R.live()
            except Exception:  # noqa: BLE001 - a busy store: sample again
                time.sleep(0.05)
                continue
            samples.append(len(live))
            ids = {a["run_id"] for a in live}
            if runs.get("A") in ids and runs.get("C") in ids:
                both.append([a["ref"] for a in live])
            time.sleep(0.1)
    th = threading.Thread(target=sampler, daemon=True)
    th.start()
    try:
        for key, paths in (("A", ("src/s03a/**",)), ("B", ("src/s03b/**",)), ("C", ("src/s03a/deep/**",))):
            rc, rep = submit(ctx, ctx.rig.request("s03 %s" % key, tag="slow", paths=paths))
            runs[key] = rep["run_id"]
        views = {k: closed(ctx, r) for k, r in runs.items()}
    finally:
        stop.set()
        th.join(5)
    print("#   s03 runs %s; live samples: %d, max %d" % ({k: S.close_verdict(ctx.R, r) for k, r in runs.items()},
                                                         len(samples), max(samples or [0])))
    C.check("s03 all three runs accepted", [S.close_verdict(ctx.R, r) for r in runs.values()], ["accepted"] * 3)
    C.check("s03 AC-3.1 sampled: the live attempts never exceeded the node bound 2", (len(samples) > 20, max(samples or [9]) <= 2),
            (True, True))
    iv = [(a["created_at"], a["ended_at"], k) for k, v in views.items() for t in v["tasks"] for a in t["attempts"]
          if (t["spec"] or {}).get("kind") in ("harness", "gate")]
    peak = max(sum(1 for s, e, _k in iv if s <= x[0] < e) for x in iv)
    C.check("s03 AC-3.1 from the store's attempt intervals: at most 2 overlap at any start", peak <= 2, True)
    ac = [(s, e) for s, e, k in iv if k == "A"], [(s, e) for s, e, k in iv if k == "C"]
    overlap = [(a, c) for a in ac[0] for c in ac[1] if a[0] < c[1] and c[0] < a[1]]
    C.check("s03 AC-3.3 runs A (src/s03a/**) and C (src/s03a/deep/**) overlap: none of their attempts ran together "
            "(sampled and from the intervals)", (both, overlap), ([], []))
    B = views["B"]
    with_b = [(s, e) for s, e, k in iv if k == "B"]
    C.check("s03 the disjoint run B did run alongside A or C (the bound, not serialization, is what limits)",
            any(b[0] < x[1] and x[0] < b[1] for b in with_b for x in ac[0] + ac[1]), True)
    for k, v in views.items():
        seq = [task(v, r) for r in ("prepare", "spec-approval", "execute", "review", "verify", "close")]
        ok = all(seq[i + 1]["attempts"][0]["created_at"] >= seq[i]["attempts"][-1]["ended_at"] for i in range(len(seq) - 1))
        C.check("s03 AC-3.2 start edges (run %s): each step started only after its prerequisite ended" % k, ok, True)
    del B


@scenario
def s04_restart(ctx):
    """AC-4.1, AC-4.3, AC-4.5: SIGKILL the serve process mid-attempt and restart it: recovery and reconcile run, the task is
    never dispatched twice, it continues by policy (or waits for a person), and the stored deadline survives."""
    need_native(ctx)
    rig = ctx.rig
    st = rig.new_state("restart")
    R = S.Reader(st)
    # a short store lease, so the dead serve's lease lapses soon; a container controller needs T_boot + T_op (60 s) of
    # lease left before every daemon mutation, so its lease is longer there
    claim_s, renew_s = (90, 10) if ctx.backend == "container" else (12, 3)
    srv = rig.serve(st, claim_s=claim_s, renew_s=renew_s)
    ln = srv.start()
    C.check("s04 serve started", ln.get("state"), "serving")
    rc, rep = submit(ctx, rig.request("s04 restart", tag="restart", paths=("src/s04/**",),
                                      budgets={"run_wall_s": 900, "attempt_timeout_s": 300}), state=st)
    run = rep["run_id"]
    a1 = wait_live(ctx, run, "execute", seq=1, reader=R)
    v0 = R.view(run)
    d1, run_deadline = a1["deadline_utc"], v0["budget"]["run_deadline_utc"]
    time.sleep(1.0)
    srv.kill(signal.SIGKILL)
    C.check("s04 the serve process was SIGKILLed mid-attempt", (srv.proc.returncode, R.view(run)["state"],
                                                                task(R.view(run), "execute")["state"]),
            (-signal.SIGKILL, "open", "running"))
    from forgerun.clock import format_ts
    import datetime
    S.wait_for(lambda: all(a["lease_expires_at"] < format_ts(datetime.datetime.now(datetime.timezone.utc))
                           for a in R.live() if a["run_id"] == run) or None, claim_s + 60, what="the dead serve's lease lapsed")
    srv2 = rig.serve(st, claim_s=claim_s, renew_s=renew_s)
    ln = srv2.start(timeout=180)
    print("#   s04 restart: %s" % {k: ln.get(k) for k in ("state", "recovered")})
    C.check("s04 restart takes ownership over (the kernel dropped the dead process's lock)", ln.get("state"), "serving")
    # recovery runs before any dispatch; the verifier settles the orphan's obligations itself, so the store may refuse
    # that first decision as raced and the next tick's pass records it (forgesched/recovery.py, step 1)
    at_start = a1["attempt_id"] in ((ln.get("recovered") or {}).get("reconciled") or [])
    rec0 = S.wait_for(lambda: [f for f in R.facts(run, "reconciled") if f.get("attempt_id") == a1["attempt_id"]], 60,
                      what="the orphan's reconcile record")
    rows = R.query("SELECT at FROM journal WHERE id = ?", (rec0[0]["_id"],))
    restarted_ids = [f for f in R.node_journal("ownership") if f.get("event") == "acquired"]
    print("#   s04 orphan reconciled %s (fact %s at %s)" % ("in the start-up pass" if at_start else "on the pass after a "
                                                         "raced start-up pass", rec0[0]["_id"], rows[0]["at"]))
    C.check("s04 recovery and reconcile ran after the restart, before the task was dispatched again: the orphaned attempt "
            "was reconciled by the restarted serve (lost, termination verified by the verifier)",
            (len(restarted_ids), rec0[0].get("attempt_state"), rec0[0].get("class")), (2, "lost", "worker_failed_verified"))
    peak, stop = [], threading.Event()

    def sampler():
        while not stop.is_set():
            try:
                peak.append(sum(1 for a in R.live() if a["run_id"] == run and a["ref"] == "execute"))
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.1)
    th = threading.Thread(target=sampler, daemon=True)
    th.start()
    try:
        v = closed(ctx, run, reader=R)
    finally:
        stop.set()
        th.join(5)
    ex = task(v, "execute")
    print("#   s04 run %s: %s; execute attempts %s" % (S.close_verdict(R, run), v["state"],
                                                     [(a["seq"], a["state"]) for a in ex["attempts"]]))
    rec = [f for f in R.facts(run, "reconciled") if f.get("attempt_id") == a1["attempt_id"]]
    C.check("s04 the orphan attempt is lost with a reconcile record (termination verified), then exactly one retry",
            ([a["state"] for a in ex["attempts"]], bool(rec), max(peak or [9]) <= 1),
            (["lost", "succeeded"], True, True))
    C.check("s04 the task continued by the retry policy and the run was accepted", S.close_verdict(R, run), "accepted")
    dl = R.query("SELECT deadline_utc FROM attempt_deadlines WHERE attempt_id = ?", (a1["attempt_id"],))
    C.check("s04 AC-4.3 the deadline survived the restart: the stored absolute deadline and the run deadline are unchanged; "
            "the retry's deadline is within the run deadline",
            (dl[0]["deadline_utc"] if dl else None, v["budget"]["run_deadline_utc"],
             ex["attempts"][-1]["deadline_utc"] <= run_deadline), (d1, run_deadline, True))
    srv2.stop()


@scenario
def s05_worker_death_timeout_cancel(ctx):
    """AC-4.2, AC-4.3, AC-4.4: a worker crash and a killed controller lead to reconcile, then retry; a silent sleeper is
    killed at its deadline (timeout_verified), then retried; an operator cancel reports cancel_requested before cancelled,
    then reconciled."""
    need_native(ctx)
    rig = ctx.rig
    # (a) attempt 1: the worker crashes (exit 70, no terminal event); attempt 2: its controller is SIGKILLed
    rc, rep = submit(ctx, rig.request("s05 crash", tag="crash-kill", paths=("src/s05a/**",),
                                      budgets={"max_attempts": 3}))
    run = rep["run_id"]
    a2 = wait_live(ctx, run, "execute", seq=2)
    pid = S.wait_for(lambda: S.controller_pid(ctx.main, run, a2["attempt_id"]), 60, what="controller registered")
    time.sleep(1.0)
    os.kill(pid, signal.SIGKILL)
    print("#   s05a killed controller pid %d of attempt 2 (%s)" % (pid, a2["attempt_id"]))
    v = closed(ctx, run)
    ex = task(v, "execute")
    states = [a["state"] for a in ex["attempts"]]
    print("#   s05a run %s: execute attempts %s" % (S.close_verdict(ctx.R, run), states))
    d1 = attempt_detail(ctx.R, ex["attempts"][0]["attempt_id"]) or {}
    rec = [f for f in ctx.R.facts(run, "reconciled") if f.get("attempt_id") == a2["attempt_id"]]
    C.check("s05a the crashed worker: termination verified by WF-008A, harness outcome interrupted, failed and retried",
            (states[0], d1.get("class"), d1.get("harness_outcome")), ("failed", "harness_transient", "interrupted"))
    C.check("s05a the killed controller: reconciled by the verifier (lost, a reconcile record of class "
            "worker_failed_verified), then retried and accepted",
            (states[1:], [f.get("class") for f in rec], S.close_verdict(ctx.R, run)),
            (["lost", "succeeded"], ["worker_failed_verified"], "accepted"))
    # (b) the silent sleeper
    tmo = ctx.attempt_timeout
    rc, rep = submit(ctx, rig.request("s05 sleeper", tag="sleeper", paths=("src/s05b/**",),
                                      budgets={"attempt_timeout_s": tmo, "run_wall_s": 900}))
    run = rep["run_id"]
    v = closed(ctx, run)
    ex = task(v, "execute")
    a1 = ex["attempts"][0]
    d = attempt_detail(ctx.R, a1["attempt_id"]) or {}
    print("#   s05b run %s: execute attempts %s, first ended %s (deadline %s)" % (
        S.close_verdict(ctx.R, run), [(a["state"], (attempt_detail(ctx.R, a["attempt_id"]) or {}).get("class"))
                                     for a in ex["attempts"]], a1["ended_at"], a1["deadline_utc"]))
    C.check("s05b a silent worker past its deadline is killed: failed timeout_verified (never cancelled), then retried, "
            "accepted", ([a["state"] for a in ex["attempts"]], d.get("class"), S.close_verdict(ctx.R, run)),
            (["failed", "succeeded"], "timeout_verified", "accepted"))
    C.check("s05b it ended at its stored absolute deadline, not before", a1["ended_at"] >= a1["deadline_utc"], True)
    # (c) operator cancel
    before = S.raw_outputs(ctx.main)
    rc, rep = submit(ctx, rig.request("s05 cancel", tag="cancel", paths=("src/s05c/**",)))
    run = rep["run_id"]
    wait_live(ctx, run, "execute")
    S.wait_for(lambda: S.live_worker_output(ctx.main, rig.backend, run, wait_live(ctx, run, "execute")["attempt_id"], before), 60,
               what="worker output")
    rc, rep = S.cli(ctx.main, "cancel", run)
    mid = ctx.R.view(run)
    C.check("s05c forge-sched.py cancel answers cancel_requested while the attempt is still running",
            (rc, rep.get("state"), mid["state"], task(mid, "execute")["state"]), (0, "cancel_requested", "open", "running"))
    v = closed(ctx, run)
    ex = task(v, "execute")["attempts"][-1]
    req_ = ctx.R.facts(run, "cancel_requested")
    term = [f for f in ctx.R.facts(run, "termination_verified") if f.get("attempt_id") == ex["attempt_id"]]
    recs = ctx.R.facts(run, "reconciled")
    print("#   s05c cancel: facts cancel_requested %s, termination_verified %s, reconciled %s; run %s"
          % ([f["_id"] for f in req_], [f["_id"] for f in term], [f["_id"] for f in recs], S.close_verdict(ctx.R, run)))
    C.check("s05c then cancelled: the attempt cancelled, the run closed cancelled; facts in order cancel_requested < "
            "termination_verified < reconciled",
            (ex["state"], S.close_verdict(ctx.R, run), bool(req_ and term and recs) and
             req_[0]["_id"] < term[0]["_id"] < recs[-1]["_id"]), ("cancelled", "cancelled", True))


@scenario
def s05b_verification_unavailable(ctx):
    """AC-5.1: a verification capability the node does not have is refused verification_unavailable, with no attempt."""
    runs0 = len(ctx.R.runs())
    shape = dict(profile="full", rigor="mvp") if ctx.backend == "container" else {}     # D-NATCONT-1
    rc, rep = submit(ctx, ctx.rig.request("s05b", verification=["native-gate", "sast-premium"], **shape))
    C.check("s05b refused verification_unavailable naming the missing capability, journaled",
            (rc, rep.get("error"), (rep.get("detail") or {}).get("missing"), rep.get("journaled")),
            (1, "verification_unavailable", ["sast-premium"], True))
    C.check("s05b no run and no attempt was created", len(ctx.R.runs()), runs0)


@scenario
def s06_bounded_retry(ctx):
    """AC-6.1, AC-6.2, AC-6.3: a non-repeatable effect runs exactly once; no retry while an effect is unknown;
    max_attempts is respected."""
    need_native(ctx)
    rig = ctx.rig

    def executions(run, eid):
        if rig.backend == "host":
            try:
                with open(rig.counter) as f:
                    return sum(1 for ln in f if ln.startswith(eid + " "))
            except OSError:
                return 0
        v = ctx.R.view(run)
        return sum(S.output_of(ctx.main, run, a["attempt_id"]).count('"effect_id": "%s", "phase": "intent"' % eid)
                   for t in v["tasks"] for a in t["attempts"])
    rc, rep = submit(ctx, rig.request("s06 effect unknown", tag="effect-unknown", paths=("src/s06a/**",)))
    run = rep["run_id"]
    v = S.wait_for(lambda: (lambda x: x if task(x, "execute")["state"] == "needs_human" else None)(ctx.R.view(run)),
                   ctx.slow, what="execute needs_human")
    ex = task(v, "execute")
    eff = ctx.R.query("SELECT e.effect_id, e.state FROM effects e JOIN attempts a ON a.attempt_id = e.attempt_id "
                      "WHERE a.task_id = ?", (ex["task_id"],))
    print("#   s06a execute %s (%s), attempts %d, effects %s" % (ex["state"], ex["state_reason"], len(ex["attempts"]),
                                                               [(e["effect_id"], e["state"]) for e in eff]))
    C.check("s06a an unconfirmed effect: never retried while unknown - one attempt, the effect unknown, the task waits for "
            "a person", (len(ex["attempts"]), [e["state"] for e in eff], ex["state"], ex["state_reason"]),
            (1, ["unknown"], "needs_human", "effect_outcome_unknown"))
    C.check("s06a the effect ran exactly once", executions(run, "deploy-u"), 1)
    rc, rep = submit(ctx, rig.request("s06 effect once", tag="effect-once", paths=("src/s06b/**",)))
    run = rep["run_id"]
    v = closed(ctx, run)
    ex = task(v, "execute")
    C.check("s06b a confirmed non-repeatable effect then a transient error: the retry is refused (effect not repeatable), "
            "one attempt, the run incomplete", (len(ex["attempts"]), ex["state"], S.close_verdict(ctx.R, run)),
            (1, "failed", "incomplete"))
    C.check("s06b the non-repeatable effect ran exactly once (the counter)", executions(run, "deploy-o"), 1)
    rc, rep = submit(ctx, rig.request("s06 always errors", tag="error-always", paths=("src/s06c/**",),
                                      budgets={"max_attempts": 2}))
    run = rep["run_id"]
    v = closed(ctx, run)
    ex = task(v, "execute")
    seqs = [a["seq"] for a in ex["attempts"]]
    C.check("s06c harness_transient every time: retried up to max_attempts=2 (new seq and fence each), then incomplete",
            (len(ex["attempts"]), seqs, [a["state"] for a in ex["attempts"]], S.close_verdict(ctx.R, run)),
            (2, [1, 2], ["failed", "failed"], "incomplete"))


def s08_refusals(ctx, run_a, run_b, binding):
    """AC-8.1, AC-8.2, AC-8.4, AC-7.2: each refused and journaled, with every run unchanged."""
    before = run_view_digest(ctx.R.view(run_a))
    n0 = len(refusals(ctx.R))
    # unknown uid: a serve whose operators file does not list this uid; a body claiming a listed uid is ignored
    other = S.EUID + 4242
    st = ctx.rig.new_state("unknown-uid", operators=[{"uid": other, "roles": ["operator", "approver"]}])
    srv = ctx.rig.serve(st)
    srv.start()
    RU = S.Reader(st)
    req = ctx.rig.request("s08 unknown uid")
    rc1, r1 = S.cli(st, "submit", payload=req)
    forged = dict(ctx.rig.request("s08 forged"), uid=other, user="root", caller=other)
    r2 = S.call(st, "submit", forged)
    r3 = S.call(st, "status", {"run_id": run_a, "uid": other})
    C.check("s08 an unknown uid is refused caller_unknown (submit and status), and a body claiming a listed uid is "
            "ignored: still caller_unknown", (rc1, r1.get("error"), r2.get("error"), r3.get("error")),
            (1, "caller_unknown", "caller_unknown", "caller_unknown"))
    C.check("s08 ... all three journaled in that state's node journal, no run created",
            (refusals(RU).count("caller_unknown"), RU.runs()), (3, []))
    srv.stop()
    # scope change, approval for another run, stale revision: on the main serve, against run A's pending approval
    r4 = S.call(ctx.main, "cancel", {"run_id": run_a, "scope": {"paths": ["**"]}})
    r5 = S.call(ctx.main, "approve", dict(binding, profile="full", request_id="s08-scope"))
    r6 = S.call(ctx.main, "approve", dict(binding, run_id=run_b, request_id="s08-other-run"))
    r7 = S.call(ctx.main, "approve", dict(binding, revision=ctx.rig.older, request_id="s08-stale"))
    print("#   s08 refusals: %s" % [r.get("error") for r in (r4, r5, r6, r7)])
    C.check("s08 a scope change on an existing run is refused scope_change_refused (cancel with scope, approve with "
            "profile)", (r4.get("error"), r5.get("error")), ("scope_change_refused", "scope_change_refused"))
    C.check("s08 an approval naming another run is refused", (r6.get("ok"), r6.get("error") is not None), (False, True))
    C.check("s08 an approval naming a stale revision is refused approval_stale", r7.get("error"), "approval_stale")
    got = refusals(ctx.R)[n0:]
    C.check("s08 each refusal is journaled in the node journal", got, [r4.get("error"), r5.get("error"), r6.get("error"),
                                                                       r7.get("error")])
    C.check("s08 run A is unchanged by all of them (state, tasks, attempts, approvals, head)",
            run_view_digest(ctx.R.view(run_a)), before)


@scenario
def s07_approvals(ctx):
    """AC-7.1, AC-7.2, AC-7.3: an approval pending on run A pauses only A's gated work while run B completes; it is granted
    through the socket and A resumes; B's preauthorized gate is never asked. (s08's refusals run against A's pending
    approval.)"""
    need_native(ctx)
    rig = ctx.rig
    rc, rep = submit(ctx, rig.request("s07 A", paths=("src/s07a/**",), preauth=()))
    run_a = rep["run_id"]
    S.wait_for(lambda: (lambda v: v if task(v, "prepare")["state"] == "succeeded" else None)(ctx.R.view(run_a)),
               ctx.slow, what="A prepared")
    rc, rep = submit(ctx, rig.request("s07 B", paths=("src/s07b/**",)))
    run_b = rep["run_id"]
    vb = closed(ctx, run_b)
    va = ctx.R.view(run_a)
    rc, st = S.cli(ctx.main, "status", run_a)
    gate = next(t for t in st["tasks"] if t["ref"] == "spec-approval")
    print("#   s07 B %s while A: %s (approval %s)" % (S.close_verdict(ctx.R, run_b), S.task_states(va),
                                                     (gate["approval"] or {}).get("state")))
    C.check("s07 AC-7.1 while A's approval is pending: A's independent task (prepare) completed, its gated tasks did not "
            "start, and run B ran to accepted",
            (task(va, "prepare")["state"], gate["pending_approval"], len(task(va, "execute")["attempts"]),
             S.close_verdict(ctx.R, run_b)), ("succeeded", True, 0, "accepted"))
    bap = task(vb, "spec-approval")["approvals"]
    C.check("s07 AC-7.3 B's preauthorized gate was granted at submit (by the submitter) and never asked",
            [(a["state"], a["decided_by_uid"]) for a in bap], [("granted", S.EUID)])
    ap = gate["approval"]
    binding = {"run_id": run_a, "task_id": gate["task_id"], "request_sha256": ap["request_sha256"],
               "scope_sha256": ap["scope_sha256"], "revision": ap["revision"], "gate": ap["gate"]}
    s08_refusals(ctx, run_a, run_b, binding)
    rc, rep = S.cli(ctx.main, "approve", run_a, gate["task_id"], "--revision", ap["revision"], "--request-sha256",
                    ap["request_sha256"], "--scope-sha256", ap["scope_sha256"], "--gate", ap["gate"])
    C.check("s07 AC-7.2 forge-sched.py approve with the full binding is granted", (rc, rep.get("state")), (0, "granted"))
    rep2 = S.call(ctx.main, "approve", dict(binding, request_id="s07-replay-x"))
    C.check("s07 a second decision on a decided approval is refused", rep2.get("ok"), False)
    va = closed(ctx, run_a)
    decided = task(va, "spec-approval")["approvals"][-1]["decided_at"]
    C.check("s07 A resumed after the approval and was accepted",
            (S.close_verdict(ctx.R, run_a), task(va, "execute")["attempts"][0]["created_at"] >= decided), ("accepted", True))


@scenario
def s07b_approval_after_head_moves(ctx):
    """AC-7.2, AC-7.3: a gate that is not preauthorized is asked when it becomes reachable, bound to the head of that
    moment: here prepare records `base:` in the spec as the real native prepare does, so the head moves before the gate.
    The approval is granted through the socket at that revision and the run is accepted; an approve naming the old
    revision (the base) is refused approval_stale and changes nothing."""
    need_native(ctx)
    rig = ctx.rig
    rc, rep = submit(ctx, rig.request("s07b head moves", tag="moves-head", paths=("src/s07c/**",), preauth=()))
    run = rep["run_id"]
    C.check("s07b submit wrote no approval for the gate (it is not preauthorized)", rep.get("approvals"), {})

    def pending():
        rc_, st_ = S.cli(ctx.main, "status", run)
        g = next(t for t in st_.get("tasks") or [] if t["ref"] == "spec-approval")
        return (st_, g) if (g["approval"] or {}).get("state") == "pending" else None
    st, gate = S.wait_for(pending, ctx.slow, what="the pending approval")
    ap = gate["approval"]
    v = ctx.R.view(run)
    print("#   s07b prepare %s; head %s -> %s; approval pending at %s"
          % (task(v, "prepare")["state"], rig.base[:12], (st["head"] or "")[:12], ap["revision"][:12]))
    C.check("s07b prepare moved the head off the base, and the approval opened then is bound to that head",
            (task(v, "prepare")["state"], st["head"] != rig.base, ap["revision"]), ("succeeded", True, st["head"]))
    stale = S.call(ctx.main, "approve", {"run_id": run, "task_id": gate["task_id"], "request_sha256": ap["request_sha256"],
                                         "scope_sha256": ap["scope_sha256"], "gate": ap["gate"], "revision": rig.base,
                                         "request_id": "s07b-stale"})
    still = pending()
    C.check("s07b an approve naming the old revision (the base) is refused approval_stale; the approval stays pending",
            (stale.get("error"), still is not None and still[1]["approval"]["approval_id"] == ap["approval_id"]),
            ("approval_stale", True))
    rc, got = S.cli(ctx.main, "approve", run, gate["task_id"], "--revision", ap["revision"], "--request-sha256",
                    ap["request_sha256"], "--scope-sha256", ap["scope_sha256"], "--gate", ap["gate"])
    C.check("s07b forge-sched.py approve at the reachable revision is granted", (rc, got.get("state")), (0, "granted"))
    v = closed(ctx, run)
    print("#   s07b run %s: %s" % (S.close_verdict(ctx.R, run), S.task_states(v)))
    C.check("s07b the run proceeds after the grant and is accepted", S.close_verdict(ctx.R, run), "accepted")


@scenario
def s09_prerequisites(ctx):
    """AC-9.1, AC-5.1: a missing harness binary, an unprovisioned Claude config dir and a missing credential grant each fail
    immediately with a named error and an operator action; nothing hangs, prompts or falls back."""
    need_native(ctx)
    rig = ctx.rig
    st = rig.new_state("prereq")
    fake_claude = os.path.join(rig.root, "bin", "claude")
    os.makedirs(os.path.dirname(fake_claude), exist_ok=True)
    from wellforge_harness.claude_code.adapter import REQUIRED_CONTROLS
    with open(fake_claude, "w") as f:           # a stand-in binary: `--help` lists the D-SETTINGS-1 controls, `auth status`
        f.write("#!/bin/sh\nif [ \"$1\" = \"--help\" ]; then echo 'Usage: claude [options]  Options: %s'; exit 0; fi\n"   # reports not logged in
                "if [ \"$1 $2\" = \"auth status\" ]; then echo '{\"loggedIn\": false}'; exit 1; fi\nexit 97\n"
                % " ".join(REQUIRED_CONTROLS))
    login_platform = sys.platform.startswith("linux")   # D-AUTH-1: off Linux the login mode is refused before the config dir
    os.chmod(fake_claude, 0o755)
    srv = rig.serve(st, fake_python="/nonexistent/python3",
                    claude_code={"claude": fake_claude, "plugin_dir": S.PLUGIN_DIR,
                                 "config_dir": os.path.join(rig.root, "never-provisioned")})
    srv.start()
    t0 = time.monotonic()
    rc, r1 = S.cli(st, "submit", payload=rig.request("s09 missing binary"))
    rc2, r2 = S.cli(st, "submit", payload=rig.request("s09 unprovisioned", adapter="claude-code"))
    dt = time.monotonic() - t0
    print("#   s09 %s: %s | %s: %s (%.1fs)" % (r1.get("error"), (r1.get("detail") or {}).get("action"), r2.get("error"),
                                               (r2.get("detail") or {}).get("action"), dt))
    C.check("s09 missing harness binary: harness_unavailable at submit, with the operator action",
            (rc, r1.get("error"), "install" in ((r1.get("detail") or {}).get("action") or "")), (1, "harness_unavailable", True))
    C.check("s09 unprovisioned Claude config dir: credential_unavailable at submit, the action is the official login",
            (rc2, r2.get("error"), ("claude auth login" if login_platform else "D-AUTH-1")
                                   in ((r2.get("detail") or {}).get("action") or "")),
            (1, "credential_unavailable" if login_platform else "harness_unavailable", True))
    C.check("s09 ... both answered immediately (no hang, no prompt), no run created", (dt < 30, S.Reader(st).runs()), (True, []))
    srv.stop()
    from wellforge_harness.claude_code import ClaudeCodeExecutionAdapter
    empty = os.path.join(rig.root, "empty-config")
    os.makedirs(empty, 0o700)
    t0 = time.monotonic()
    # platform="linux": the credential checks themselves, on every host (the D-AUTH-1 platform refusal is checked above)
    rd = ClaudeCodeExecutionAdapter(claude=fake_claude, plugin_dir=S.PLUGIN_DIR, config_dir=empty,
                                    platform="linux").readiness()
    rk = ClaudeCodeExecutionAdapter(claude=fake_claude, plugin_dir=S.PLUGIN_DIR, config_dir=empty,
                                    credential_mode="api-key", platform="linux").readiness()
    rb = ClaudeCodeExecutionAdapter(claude=os.path.join(rig.root, "missing", "claude"), plugin_dir=S.PLUGIN_DIR,
                                    config_dir=empty, platform="linux").readiness()
    print("#   s09 readiness: empty dir %s (%s); api-key without grant %s; missing binary %s (%.1fs)"
          % (rd.code, rd.action, rk.code, rb.code, time.monotonic() - t0))
    C.check("s09 the real Claude Code readiness: an empty (never logged-in) config dir is credential_unavailable, an "
            "api-key mode without its grant is credential_unavailable, a missing binary harness_unavailable",
            (rd.ready, rd.code, rk.code, rb.code), (False, "credential_unavailable", "credential_unavailable",
                                                    "harness_unavailable"))
    # a launch that needs a credential the runner never granted: WF-008A refuses it; never retried, no fallback
    rc, rep = submit(ctx, rig.request("s09 needs a grant", tag="needs-grant", paths=("src/s09/**",)))
    run = rep["run_id"]
    v = closed(ctx, run)
    ex = task(v, "execute")
    if not ex["attempts"]:
        fail("s09 needs-grant: the run closed %s before execute ran: %s" % (S.close_verdict(ctx.R, run), {
            t["ref"]: (t["state"], t["state_reason"], [(attempt_detail(ctx.R, a["attempt_id"]) or {}).get("class")
                                                        for a in t["attempts"]]) for t in v["tasks"]}))
        return
    d = attempt_detail(ctx.R, ex["attempts"][0]["attempt_id"]) or {}
    print("#   s09 needs-grant: %s %s %s" % ([a["state"] for a in ex["attempts"]], d.get("class"), d.get("refusal_code")))
    C.check("s09 a declared credential nobody granted: refused credential_unavailable before launch, one attempt, never "
            "retried, the run incomplete", (len(ex["attempts"]), d.get("class"), d.get("launched"),
                                            S.close_verdict(ctx.R, run)), (1, "credential_unavailable", False, "incomplete"))


@scenario
def s10_terminal_outcomes(ctx):
    """AC-10.1, AC-8.2: after accepted and after incomplete the store refuses any claim and the run stays closed; a follow-up
    objective is a new run."""
    need_native(ctx)
    acc, inc = getattr(ctx, "s01_accepted", None), getattr(ctx, "s01_incomplete", None)
    if not (acc and inc):
        fail("s10 needs s01's accepted and incomplete runs")
        return
    for label, run in (("accepted", acc), ("incomplete", inc)):
        v = ctx.R.view(run)
        tid = task(v, "execute")["task_id"]
        got = ctx.R.claim(tid)
        C.check("s10 after %s: a claim on its task is refused, the run stays closed" % label,
                (bool(got.get("refused")), ctx.R.view(run)["state"]), (True, "closed"))
    rc, rep = submit(ctx, ctx.rig.request("s10 a follow-up objective", paths=("src/s10/**",)))
    C.check("s10 a follow-up objective is a new run", (rc, rep.get("run_id") not in (acc, inc, None)), (0, True))
    S.cli(ctx.main, "cancel", rep["run_id"])
    closed(ctx, rep["run_id"])


@scenario
def s11_macos_host_unverified(ctx):
    """AC-12.1, AC-12.2 (R2): on macOS the host backend cannot prove a process group gone: the attempt ends
    termination_unverified, recovery reconciles, and the task waits for a person (needs_human)."""
    rc, rep = submit(ctx, ctx.rig.request("s11 host on macOS", paths=("src/s11/**",)))
    C.check("s11 submit accepted", (rc, rep.get("ok")), (0, True))
    run = rep["run_id"]
    v = S.wait_for(lambda: (lambda x: x if task(x, "prepare")["state"] == "needs_human" else None)(ctx.R.view(run)),
                   ctx.slow, what="prepare needs_human")
    pr = task(v, "prepare")
    summ = [s for s in ctx.R.facts(run, "attempt_summary") if s.get("ref") == "prepare"]
    print("#   s11 prepare: %s (%s); attempt status %s; run %s" % (pr["state"], pr["state_reason"],
                                                                 [s.get("status") for s in summ], v["state"]))
    C.check("s11 the host attempt ended termination_unverified (handed to recovery, never completed)",
            [s.get("status") for s in summ], ["termination_unverified"])
    C.check("s11 D-NET-1: the host gate attempt is recorded as wanting `none`, asking `unrestricted` (the envelope's, the only one the "
            "host accepts) and NOT isolated: no isolation is claimed",
            [(s["network"]["wanted"], s["network"]["requested"], s["network"]["isolated"]) for s in summ],
            [("none", "unrestricted", False)])
    C.check("s11 recovery reconciled it and could not prove the end: the task is needs_human, never retried",
            (pr["state"], pr["state_reason"], len(pr["attempts"])), ("needs_human", "execution_status_unknown", 1))


def _s13_shape(ctx):
    """D-NATCONT-1: the native profile is refused on the container backend at submit, so s13 runs there on the FULL profile (its
    gate is gate:ci, run through the adapter path; its workload the harness steps). On the host it stays native."""
    if ctx.backend == "container":
        return dict(profile="full", rigor="mvp"), ("gate:ci",), ("specify", "tasks", "implement", "security-review", "verify",
                                                                 "record")
    return {}, ("prepare", "verify"), ("execute", "review")


def _s13_accepted(ctx):
    """D-NET-1 (plan §6): a run whose envelope is `network_policy: unrestricted` still runs its gate and verification attempts
    network-isolated where the backend can enforce that; where it cannot (host), the attempt is recorded as not isolated."""
    container = ctx.backend == "container"
    watch = ctx.rig.docker.watch_workers() if container else None
    try:
        shape, GATES, WORKLOAD = _s13_shape(ctx)
        rc, rep = submit(ctx, ctx.rig.request("s13 gate network", tag="net-probe", paths=("src/s13/**",),
                                              network_policy="unrestricted", **shape))
        C.check("s13 a run whose envelope is network_policy unrestricted is accepted by submit", (rc, rep.get("ok")), (0, True))
        run = ctx.s13_run = rep["run_id"]
        v = closed(ctx, run)
    finally:
        if watch is not None:
            watch.stop()
    print("#   s13 run %s: %s %s, tasks %s" % (run, v["state"], S.close_verdict(ctx.R, run), S.task_states(v)))
    C.check("s13 the run still executes and verifies to accepted", (v["state"], v["result"], S.close_verdict(ctx.R, run)),
            ("closed", "completed", "accepted"))
    ids = {t["ref"]: t["attempts"][-1]["attempt_id"] for t in v["tasks"] if t["attempts"]}
    rec = {s["ref"]: s["network"] for s in ctx.R.facts(run, "attempt_summary") if s.get("network")}
    print("#   s13 attempt network records: %s" % json.dumps(rec, sort_keys=True))
    kinds = {t["ref"]: (t["spec"] or {}).get("kind") for t in v["tasks"]}
    C.check("s13 the run's launching tasks are exactly the gates and the workload this shape names",
            (sorted(r for r, k in kinds.items() if k == "gate"), sorted(r for r, k in kinds.items() if k == "harness")),
            (sorted(GATES), sorted(WORKLOAD)))
    C.check("s13 every attempt that reaches a backend has a network record; the record keeps the envelope's policy apart from "
            "what the attempt asked for", (sorted(rec), {r: rec[r]["envelope"] for r in rec}),
            (sorted(GATES + WORKLOAD), {r: "unrestricted" for r in GATES + WORKLOAD}))
    C.check("s13 the workload (%s) asked for the envelope's `unrestricted`, and claims no isolation" % ", ".join(WORKLOAD),
            [(rec[r]["requested"], rec[r]["isolated"]) for r in WORKLOAD], [("unrestricted", False)] * len(WORKLOAD))
    C.check("s13 every gate attempt WANTS `none` whatever the envelope says", [rec[r]["wanted"] for r in GATES],
            ["none"] * len(GATES))
    if not container:
        # the host backend enforces no network isolation (WF-008A ENFORCED["host"] is empty): the gate runs `unrestricted`
        # because the envelope chose that and the host accepts nothing else, and the record says so instead of claiming `none`
        C.check("s13 host: the gates ran `unrestricted`, are recorded NOT isolated, with the reason, and claim nothing",
                [(rec[r]["requested"], rec[r]["isolated"], "cannot isolate" in rec[r].get("why", "")) for r in GATES],
                [("unrestricted", False, True)] * len(GATES))
        return
    C.check("s13 container: every gate attempt asked WF-008A for `none` and is recorded isolated",
            [(rec[r]["requested"], rec[r]["isolated"], "why" in rec[r]) for r in GATES], [("none", True, False)] * len(GATES))
    # the EFFECTIVE configuration: what the daemon says each worker container was created with (not the policy string)
    seen = watch.by_attempt
    print("#   s13 daemon view per attempt: %s (watch errors: %s)"
          % (json.dumps({r: seen.get(ids[r]) for r in GATES + WORKLOAD}, sort_keys=True), watch.errors[:3]))
    C.check("s13 the daemon saw a worker container for every launching attempt",
            sorted(ids[r] for r in GATES + WORKLOAD if ids[r] in seen), sorted(ids[r] for r in GATES + WORKLOAD))
    C.check("s13 EFFECTIVE (docker inspect): each gate worker container was created with NetworkMode `none` and is attached "
            "to no network at all", [(seen[ids[r]]["network_mode"], seen[ids[r]]["networks"]) for r in GATES],
            [("none", [])] * len(GATES))
    C.check("s13 EFFECTIVE (docker inspect): the unrestricted workload worker is attached to exactly one run-owned bridge network "
            "(wf-net-*) and its NetworkMode is not `none`",
            [(seen[ids[r]]["network_mode"] != "none", [n.startswith("wf-net-") for n in seen[ids[r]]["networks"]]) for r in WORKLOAD],
            [(True, [True])] * len(WORKLOAD))
    C.check("s13 the records agree with the daemon: isolated is true exactly where the container has no network",
            {r: rec[r]["isolated"] for r in GATES + WORKLOAD}, {r: seen[ids[r]]["network_mode"] == "none" for r in GATES + WORKLOAD})
    # the same fact from inside the gate attempts: no route, loopback only
    # (gate:ci runs through the adapter path, so its probe is the workload probe's TCP connect, made from inside the gate's own
    # container: with no network it can only be `unreachable`)
    probes = {r: _wl_probe(ctx, run, ids[r]) for r in GATES}
    print("#   s13 probes from inside the gate attempts: %s" % json.dumps(probes, sort_keys=True))
    # (Docker Desktop's kernel lists unconfigured tunnel devices (tunl0, gre0, sit0 ...) in every namespace: what matters is a route
    # and an ethernet device, and neither exists in a `none` container)
    C.check("s13 INSIDE each gate attempt: no route to an outside address (the metadata endpoint is unreachable), loopback "
            "present, no ethernet device",
            [(probes.get(r, {}).get("result"), "lo" in (probes.get(r, {}).get("interfaces") or []),
              [i for i in probes.get(r, {}).get("interfaces") or [] if i.startswith(("eth", "en", "veth"))]) for r in GATES],
            [("unreachable", True, [])] * len(GATES))
    # the workload side, from INSIDE its own container on its run-owned bridge: one TCP connect to the metadata endpoint (no byte sent, nothing read)
    wl = {r: _wl_probe(ctx, run, ids[r]) for r in WORKLOAD}
    print("#   s13 probes from inside the workload attempts (TCP connect only): %s" % json.dumps(wl, sort_keys=True))
    C.check("s13 INSIDE each workload attempt, on its wf-net-* bridge: the metadata endpoint 169.254.169.254:80 is NOT reachable "
            "(the runner's block holds from the actual workload network) - refused or unreachable, never connected",
            [(wl.get(r, {}).get("target"), wl.get(r, {}).get("result") in ("refused", "unreachable", "timeout")) for r in WORKLOAD],
            [("169.254.169.254:80", True)] * len(WORKLOAD))
    print("#   s13 WF-008A preflight on the same bridge PASSED for both workload attempts (each was launched after it: exit codes %s, "
          "classes %s)" % ({r: s.get("exit_code") for s in ctx.R.facts(run, "attempt_summary") for r in WORKLOAD if s.get("ref") == r},
                           {s.get("ref"): s.get("class") for s in ctx.R.facts(run, "attempt_summary") if s.get("ref") in WORKLOAD}))
    # no credential grants, from the request WF-008A was handed for every attempt (names only; there is never a value in it)
    reqs = _s13_diag_rows(ctx, "request")
    mine = {d["data"]["attempt_id"]: d["data"] for d in reqs}
    print("#   s13 WF-008A requests per attempt: %s" % json.dumps({r: mine.get(ids[r]) for r in GATES + WORKLOAD}, sort_keys=True))
    C.check("s13 NO credential grants: every attempt's WF-008A request has an empty grants list and no required credential name",
            {r: ((mine.get(ids[r]) or {}).get("grants"), (mine.get(ids[r]) or {}).get("required_credential_names")) for r in GATES + WORKLOAD},
            {r: ([], []) for r in GATES + WORKLOAD})
    C.check("s13 the requests carry the policies the records claim: gates `none`, workload `unrestricted`",
            {r: (mine.get(ids[r]) or {}).get("network_policy") for r in GATES + WORKLOAD},
            dict({r: "none" for r in GATES}, **{r: "unrestricted" for r in WORKLOAD}))
    envs = {r: probes.get(r, {}).get("env_names") or [] for r in GATES}
    C.check("s13 INSIDE each gate attempt: the probe reported its environment names, and none looks like a credential (names only)",
            {r: (bool(envs[r]), [n for n in envs[r] if any(k in n.upper() for k in ("TOKEN", "SECRET", "PASSWORD", "CREDENTIAL",
                                                                                     "APIKEY", "API_KEY"))]) for r in GATES},
            {r: (True, []) for r in GATES})


def _s13_diag_path(ctx):
    return os.path.join(os.path.dirname(ctx.main), "diag-%s.jsonl" % os.path.basename(ctx.main))


def _s13_diag_rows(ctx, what):
    rows = []
    try:
        with open(_s13_diag_path(ctx)) as f:
            for ln in f:
                try:
                    d = json.loads(ln)
                except ValueError:
                    continue
                if d.get("what") == what:
                    rows.append(d)
    except OSError:
        pass
    return rows


def _s13_output(ctx, run, attempt_id):
    try:
        with open(os.path.join(ctx.main, "attempts", run, attempt_id, "output.log"), errors="replace") as f:
            return f.read()
    except OSError as e:
        return "<unreadable: %s>" % e


def _wl_probe(ctx, run, attempt_id):
    """The WF_WL_NETPROBE record an attempt printed from inside its own container ({} when none)."""
    for ln in _s13_output(ctx, run, attempt_id).splitlines():
        if "WF_WL_NETPROBE " in ln:
            try:
                return json.loads(json.loads(ln)["text"].split("WF_WL_NETPROBE ", 1)[1])
            except (ValueError, KeyError, IndexError):
                pass
    return {}


def _s13_print_diag(ctx):
    """On any s13 failure: every attempt's error code and detail (and its summary and output tail), so a CI-only failure names its
    cause in the log (QE, 6145da9: the Linux `unrestricted` execute attempt failed and the log held no cause)."""
    run = getattr(ctx, "s13_run", None)
    if run is None:
        print("#   s13 DIAG: no run was submitted")
        return
    ref_of = {}
    for s in ctx.R.facts(run, "attempt_summary"):
        ref_of[s.get("attempt_id")] = s.get("ref")
        print("#   s13 DIAG attempt_summary %s" % json.dumps({k: s.get(k) for k in sorted(s) if k not in ("output", "transcript")},
                                                           sort_keys=True, default=str)[:1500])
    for d in _s13_diag_rows(ctx, "result"):
        res = d["data"].get("res") or {}
        err = res.get("error") or {}
        print("#   s13 DIAG attempt %s (%s): status=%s ERROR CODE=%s message=%s DETAIL=%s" % (
            d["data"].get("attempt_id"), ref_of.get(d["data"].get("attempt_id"), "?"), res.get("status"), err.get("code"),
            str(err.get("message"))[:300], json.dumps(err.get("detail"), sort_keys=True, default=str)[:600]))
    for aid, ref in sorted(ref_of.items(), key=lambda kv: str(kv[1])):
        print("#   s13 DIAG output.log tail (%s): %s" % (ref, _s13_output(ctx, run, aid)[-1500:].replace("\n", " | ")))


def _s13_refused(ctx):
    """Round-5 refusal demonstration: where this runner's containers CAN reach the metadata endpoint, WF-008A's `unrestricted`
    preflight must refuse the unrestricted workload (unrestricted_unsafe_host, a hit on 169.254.169.254:80). Container backend
    only, so on the FULL profile (D-NATCONT-1: native is refused there at submit); its first workload attempt is `specify`."""
    shape, GATES, WORKLOAD = _s13_shape(ctx)
    first, later = WORKLOAD[0], [r for r in WORKLOAD[1:]] + list(GATES)
    watch = ctx.rig.docker.watch_workers()
    try:
        rc, rep = submit(ctx, ctx.rig.request("s13 gate network", tag="net-probe", paths=("src/s13/**",), network_policy="unrestricted",
                                              **shape))
        C.check("s13 refusal demo: the unrestricted run is accepted by submit", (rc, rep.get("ok")), (0, True))
        run = ctx.s13_run = rep["run_id"]
        v = closed(ctx, run)
    finally:
        watch.stop()
    print("#   s13 refusal demo run %s: %s %s, tasks %s" % (run, v["state"], v["result"], S.task_states(v)))
    sums = ctx.R.facts(run, "attempt_summary")
    by_ref = {}
    for s in sums:
        by_ref.setdefault(s.get("ref"), []).append(s)
    res_of = {d["data"].get("attempt_id"): (d["data"].get("res") or {}) for d in _s13_diag_rows(ctx, "result")}
    exe = by_ref.get(first, [])
    errs = [(res_of.get(s["attempt_id"], {}).get("error") or {}) for s in exe]
    print("#   s13 refusal demo: %s attempts %s" % (first, json.dumps([{"attempt_id": s.get("attempt_id"), "class": s.get("class"),
                                                                       "outcome": s.get("outcome"), "error": e} for s, e in zip(exe, errs)],
                                                                      sort_keys=True, default=str)[:1500]))
    # AC-6.3 / D-RETRY-1: the preflight refusal surfaces from the controller as a `failed` result whose worker never launched; it is a
    # policy refusal and is NEVER retried: exactly one refused attempt of class policy_violation, the refusal code kept as evidence,
    # then the task stays failed and the rest of the run is cancelled.
    C.check("s13 refusal demo: the %s task made exactly ONE attempt (a policy refusal is never retried, AC-6.3)" % first, len(exe), 1)
    C.check("s13 refusal demo: the attempt was refused with code `unrestricted_unsafe_host`",
            [e.get("code") for e in errs], ["unrestricted_unsafe_host"] * len(exe))
    C.check("s13 refusal demo: the refusal detail names a hit on the metadata endpoint 169.254.169.254:80",
            ["169.254.169.254:80" in ((e.get("detail") or {}).get("hits") or []) for e in errs], [True] * len(exe))
    C.check("s13 refusal demo: the worker never launched (no exit code), nothing was delivered, the workload asked `unrestricted`",
            [(s.get("exit_code"), s.get("delivery_outcome"), (s.get("network") or {}).get("requested"), (s.get("network") or {}).get("isolated"))
             for s in exe], [(None, "discarded", "unrestricted", False)] * len(exe))
    dets = [attempt_detail(ctx.R, s["attempt_id"]) or {} for s in exe]
    C.check("s13 refusal demo: the attempt is class policy_violation, refused and never launched; the original refusal code is in "
            "the durable attempt record (task.completed detail)",
            [(s.get("class"), s.get("outcome"), d.get("harness_outcome"), d.get("launched"), d.get("refusal_code"))
             for s, d in zip(exe, dets)], [("policy_violation", "failed", "refused", False, "unrestricted_unsafe_host")])
    st = S.task_states(v)
    C.check("s13 refusal demo: the run did not proceed past the refusal: %s failed, every later launching task cancelled, result "
            "partial" % first, (v["state"], v["result"], st.get(first), [st.get(r) for r in later]),
            ("closed", "partial", "failed", ["cancelled"] * len(later)))
    C.check("s13 refusal demo: no later attempt (workload or gate) ran past the refusal", sorted(r for r in by_ref if r in later), [])
    docker = ctx.rig.docker
    nets = [n.get("Name") for n in docker.list("networks", "wf.run=%s" % run)]
    left = [n.get("Name") for n in docker.json("GET", "/networks") if str(n.get("Name")).startswith("wf-net-")
            and (n.get("Labels") or {}).get("wf.runtime") == docker.rt_id]
    C.check("s13 refusal demo: no wf-net-* network is left over (by run label and by name)", (nets, left), ([], []))

@scenario
def s13_gate_network_isolation(ctx):
    """D-NET-1 (plan §6): a run whose envelope is `network_policy: unrestricted` still runs its gate and verification attempts
    network-isolated where the backend can enforce that; where it cannot (host), the attempt is recorded as not isolated.
    (WF_S13_EXPECT=refused: the CI refusal demonstration where the runner's containers can reach the metadata endpoint.)"""
    before = C.failed
    ctx.s13_run = None
    try:
        if S13_EXPECT == "refused":
            if ctx.backend != "container":
                fail("WF_S13_EXPECT=refused is the container backend's demonstration; this is %s" % ctx.backend)
                return
            return _s13_refused(ctx)
        return _s13_accepted(ctx)
    except BaseException:
        ctx.s13_diag_done = True
        _s13_print_diag(ctx)
        raise
    finally:
        if C.failed > before and not getattr(ctx, "s13_diag_done", False):
            _s13_print_diag(ctx)
        ctx.s13_diag_done = False


@scenario
def s12_doctor(ctx):
    """AC-9.1, plan §5 (the stated trust limit), R2: `forge-sched.py doctor` on a real node, stdin closed (it never
    prompts): the interpreter and its SQLite, the state dir, the node profile and the runner session, each configured
    adapter's readiness with the operator's action (the real Claude Code adapter on an unprovisioned config dir; the
    fake adapter refused as a test double), the same-UID trust statement and, on macOS, the host-termination limit."""
    rig = ctx.rig
    st = rig.new_state("doctor")
    fake_claude = os.path.join(rig.root, "bin", "claude")
    os.makedirs(os.path.dirname(fake_claude), exist_ok=True)
    from wellforge_harness.claude_code.adapter import REQUIRED_CONTROLS
    with open(fake_claude, "w") as f:           # a stand-in binary: `--help` lists the D-SETTINGS-1 controls, `auth status`
        f.write("#!/bin/sh\nif [ \"$1\" = \"--help\" ]; then echo 'Usage: claude [options]  Options: %s'; exit 0; fi\n"   # reports not logged in
                "if [ \"$1 $2\" = \"auth status\" ]; then echo '{\"loggedIn\": false}'; exit 1; fi\nexit 97\n"
                % " ".join(REQUIRED_CONTROLS))
    login_platform = sys.platform.startswith("linux")   # D-AUTH-1: off Linux the login mode is refused before the config dir
    os.chmod(fake_claude, 0o755)
    unprov = os.path.join(rig.root, "doctor-unprovisioned")
    cfg = json.load(open(os.path.join(st, "runner.json")))
    cfg["adapters"] = {
        "claude-code": {"import_dir": S.RUNTIME, "module": "wellforge_harness.claude_code",
                        "class": "ClaudeCodeExecutionAdapter",
                        "settings": {"claude": fake_claude, "plugin_dir": S.PLUGIN_DIR, "config_dir": unprov}},
        "fake": {"import_dir": S.RUNTIME, "module": "wellforge_harness.fake.exec_adapter", "class": "FakeExecutionAdapter",
                 "settings": {"python": sys.executable}}}
    os.unlink(os.path.join(st, "runner.json"))
    S.write_private(os.path.join(st, "runner.json"), cfg)
    t0 = time.monotonic()
    # the state dir sits under a sticky /tmp on Linux: the doctor, like serve (which the rig starts with allow_sticky), is told so
    rc, d = S.cli(st, "doctor", *(["--allow-sticky"] if rig.allow_sticky else []))
    dt = time.monotonic() - t0
    by = {c["check"]: c for c in d.get("checks") or []}
    cc, fk = d.get("readiness", {}).get("claude-code") or {}, d.get("readiness", {}).get("fake") or {}
    print("#   s12 doctor (%.1fs, exit %s): interpreter %s; node %s; claude-code %s (%s); fake %s; limitations %s"
          % (dt, rc, d.get("interpreter"), d.get("node"), cc.get("code"), cc.get("action"), fk.get("code"),
             d.get("limitations")))
    C.check("s12 doctor answers at once with stdin closed, every check green on this node (exit 0)",
            (dt < 30, rc, [c["check"] for c in d.get("checks") or [] if not c["ok"]]), (True, 0, []))
    import sqlite3
    C.check("s12 doctor reports the interpreter and its SQLite (>= 3.51.3 checked)",
            ((d.get("interpreter") or {}).get("sqlite"), by.get("interpreter links SQLite >= 3.51.3 (the run store)",
                                                                {}).get("ok")), (sqlite3.sqlite_version, True))
    C.check("s12 doctor reports the state dir check and the node: profile, interpreter, runner session allowed",
            (by.get("state dir owner-only (0700) on a trusted chain", {}).get("ok"),
             {k: (d.get("node") or {}).get(k) for k in ("profile", "interpreter", "runner_session")}),
            (True, {"profile": "trusted_development", "interpreter": PY, "runner_session": "allowed"}))
    if LINUX:
        C.check("s12 doctor reports adapter readiness with the operator action: Claude Code on an unprovisioned config dir is "
                "credential_unavailable (the official login), the fake adapter is refused as a test double",
                (cc.get("ready"), cc.get("code"), "claude auth login" in (cc.get("action") or ""), fk.get("ready"),
                 fk.get("code")), (False, "credential_unavailable", True, False, "harness_unavailable"))
    else:   # D-AUTH-1: the subscription login is Linux-only; refused at once, with the reason and the way forward
        C.check("s12 doctor reports adapter readiness with the operator action: off Linux, Claude Code's subscription login is "
                "harness_unavailable (D-AUTH-1, naming the Keychain and a Linux node), the fake adapter is refused as a test double",
                (cc.get("ready"), cc.get("code"), all(w in (cc.get("action") or "") for w in ("D-AUTH-1", "Keychain", "Linux")),
                 fk.get("ready"), fk.get("code")), (False, "harness_unavailable", True, False, "harness_unavailable"))
    from forgesched import TRUST_STATEMENT
    C.check("s12 doctor states the same-UID trust assumption", d.get("trust"), TRUST_STATEMENT)
    C.check("s12 doctor states the macOS host-termination limit on darwin only",
            any("termination_unverified" in x for x in d.get("limitations") or []), sys.platform == "darwin")
    C.check("s12 doctor created nothing in the unprovisioned config dir", os.path.exists(unprov), False)


@scenario
def s14_operator_umask(ctx):
    """D-UMASK-1 (AC-5.1 readiness, AC-12.2): the runner's own state is owner-only whatever the operator's umask, a run executes
    end to end under umask 0002, 0022 and 0077, and unsafe pre-existing state is refused, never repaired."""
    need_native(ctx)
    from forgesched import privstate as PS
    from forgeworker import fs as WFS
    for um in (0o002, 0o022, 0o077):
        st = ctx.rig.new_state("um%03o" % um)
        srv = ctx.rig.serve(st, umask=um)
        ln = srv.start()
        C.check("s14 umask %04o: serve starts" % um, ln.get("state"), "serving")
        if ln.get("state") != "serving":
            print(srv.tail())
            continue
        rc, rep = submit(ctx, ctx.rig.request("s14 umask %04o" % um, paths=("src/s14-%03o/**" % um,)), state=st)
        C.check("s14 umask %04o: submit accepted" % um, (rc, rep.get("ok")), (0, True))
        if rep.get("ok"):
            rd = S.Reader(st)
            v = closed(ctx, rep["run_id"], reader=rd)
            C.check("s14 umask %04o: the run executes end to end and closes accepted" % um,
                    (v["state"], v["result"], S.close_verdict(rd, rep["run_id"])), ("closed", "completed", "accepted"))
        srv.stop()
        findings, count = PS.check_state(st)
        C.check("s14 umask %04o: after init, store, delivery and close, no runner-owned entry is group/other-writable" % um,
                (count, findings[:3]), (0, []))
        repo = os.path.join(st, "repo.git")
        try:
            WFS.check_path_chain(os.path.join(repo, "objects"), allow_sticky=ctx.rig.allow_sticky)
            chain = "ok"
        except Exception as e:  # noqa: BLE001
            chain = getattr(e, "code", type(e).__name__)
        C.check("s14 umask %04o: WF-008A's own path rule accepts repo.git/objects" % um, chain, "ok")
        again = ctx.rig.serve(st, umask=um)
        C.check("s14 umask %04o: a second serve on the same state starts (subsequent operations kept it private)" % um,
                again.start().get("state"), "serving")
        again.stop()
    # unsafe pre-existing state: one group-writable directory inside repo.git is refused by serve and by doctor, and left as is
    st = ctx.rig.new_state("um-unsafe")
    srv = ctx.rig.serve(st, umask=0o077)
    C.check("s14 unsafe: a fresh state serves first", srv.start().get("state"), "serving")
    srv.stop()
    bad = os.path.join(st, "repo.git", "refs", "tags")
    os.chmod(bad, 0o775)
    srv = ctx.rig.serve(st, umask=0o077)
    ln = srv.start()
    C.check("s14 unsafe: serve refuses state_unsafe before dispatching, naming the path",
            (ln.get("ok"), ln.get("error"), any(f["path"] == "repo.git/refs/tags" for f in (ln.get("detail") or {}).get("findings") or [])),
            (False, "state_unsafe", True))
    rc, d = S.cli(st, "doctor")
    row = next((c for c in d.get("checks") or [] if c["check"].startswith("runner-owned state")), {})
    C.check("s14 unsafe: doctor reports the same check failed with the action", (d.get("ok"), row.get("ok"), row.get("error"),
                                                                                 bool(row.get("action"))),
            (False, False, "state_unsafe", True))
    C.check("s14 unsafe: nothing was repaired (the mode is still 0775)", os.stat(bad).st_mode & 0o777, 0o775)



REQUIRE_REAL = os.environ.get("WF_REQUIRE_REAL_GATE") == "1"
REAL_MANDATORY = ("lint", "typecheck", "tests", "coverage", "cve-audit", "sast", "sast-high", "secret-scan", "linear-history",
                  "commit-lint")


def _s15_submit(ctx, st, tag, src, base, **kw):
    req = ctx.rig.request("s15 %s" % tag, tag=tag, paths=("src/%s/**" % tag,), budgets={"max_remediation": 0}, **kw)
    req["repo"], req["base"] = src, base
    return submit(ctx, req, state=st)


def _s15_commands(checks, cid):
    return " ".join(str(p.get("command") or "") for p in ((checks.get(cid) or {}).get("places") or {}).values())


def _s15_verify(st, run):
    t = (S.gate_traces(st, run).get("verify") or [None])[-1]
    return (t or {}).get("native") or {}


def _s15_accepted(ctx, st, rd, run, base, tag):
    """The real gates accepted `run`: every task succeeded, the verify trace ran every mandatory check for real and passed, the
    prepared base is exactly the authorized revision, and the verify revision is the run head plus the evidence overlay."""
    v = closed(ctx, run, timeout=1800, reader=rd)
    print("#   s15 %s run %s: %s %s, tasks %s" % (tag, run, v["state"], S.close_verdict(rd, run), S.task_states(v)))
    C.check("s15 %s: the real prepare and verify gates accept the fake-harness run" % tag,
            (S.task_states(v), v["state"], S.close_verdict(rd, run)),
            ({"prepare": "succeeded", "spec-approval": "succeeded", "execute": "succeeded", "review": "succeeded",
              "verify": "succeeded", "close": "succeeded"}, "closed", "accepted"))
    nv = _s15_verify(st, run)
    checks = nv.get("checks") or {}
    got = {c: (checks.get(c) or {}).get("result") for c in REAL_MANDATORY}
    C.check("s15 %s: verify ran every mandatory production check for real and each passed (no stub, no reuse)" % tag,
            (nv.get("outcome"), got, sorted(c for c in REAL_MANDATORY
                                            if any(p.get("reused_from") for p in ((checks.get(c) or {}).get("places") or {}).values()))),
            ("accepted", {c: "pass" for c in REAL_MANDATORY}, []))
    print("#   s15 %s verify checks: %s" % (tag, {c: (checks.get(c) or {}).get("summary", "")[:60] for c in REAL_MANDATORY}))
    print("#   s15 %s verify failing: %s; stopped: %s" % (tag, nv.get("failing"), nv.get("stopped")))
    C.check("s15 %s: the real commands ran (secret-scan is betterleaks over the history, tests are vitest)" % tag,
            ("betterleaks git ." in _s15_commands(checks, "secret-scan"), "vitest run" in _s15_commands(checks, "tests")), (True, True))
    repo = os.path.join(st, "repo.git")
    head = (v["head"] or {}).get("head_sha")
    rev = str(nv.get("revision") or "").strip()
    spec_head = S.git(repo, "show", "refs/heads/wf/%s:specs/0001-demo/spec.md" % run)
    print("#   s15 %s spec frontmatter at the head: %r" % (tag, spec_head.split("\n---", 1)[0][:400]))
    C.check("s15 %s: exact revision binding - prepare recorded the authorized revision as base, verify judged the run head" % tag,
            (any(ln.strip() in ("base: %s" % base, 'base: "%s"' % base) for ln in spec_head.split("\n---", 1)[0].splitlines()), S.git(repo, "rev-parse", "%s^" % rev) if rev else None),
            (True, head))
    return v, head


@scenario
def s15_real_native_gate(ctx):
    """D-SHALLOW-1 (AC-1.1, AC-12.2 readiness): the SHIPPED native-gate.py, not the stand-in, prepares and verifies fake-harness runs
    over the validated node-pnpm acceptance fixture through the real scheduler, Git acquisition, worker and delivery; the base's
    whole ancestry is preserved, and truncated or predating history is refused explicitly."""
    if ctx.backend != "host" or not LINUX:
        raise NotApplicable("the real native gate runs on the Linux host backend only: native runs are refused on the container "
                            "backend at submit (D-NATCONT-1), whose workers receive a depth-1 history; widening that is a separate "
                            "design decision (WF-008C)")
    found, missing = S.realgate_tools()
    if missing:
        msg = ("the real gate's tools are missing from the worker PATH %s: %s (CI installs pinned node, pnpm, semgrep and "
               "betterleaks into /usr/local/bin)" % (S.WORKER_PATH, ", ".join(missing)))
        if REQUIRE_REAL:
            fail("s15: " + msg)
        else:
            print("#   SKIPPED s15: not a verification - " + msg)
        return
    print("#   s15 tools: %s" % found)
    root = ctx.rig.root
    t0 = time.monotonic()
    tpl = S.make_node_template(root)
    print("#   s15 template (frozen-lockfile install, vendored) in %.0fs" % (time.monotonic() - t0))
    spec = "specs/0001-demo/spec.md"
    notes = "specs/0001-demo/notes.md"
    a_src, a_sha = S.node_case(tpl, root, "a", [("docs(spec): 0001-demo (case a)", {spec: S.REALGATE_SPEC})])
    b_src, b_sha = S.node_case(tpl, root, "b", [("docs(spec): 0001-demo (case b)", {spec: S.REALGATE_SPEC}),
                                                ("docs(spec): notes", {notes: "context\n"}),
                                                ("docs(spec): clarify the goal", {spec: S.REALGATE_SPEC + "\nClarified.\n"}),
                                                ("docs(spec): more notes", {notes: "more context\n"})])
    c_src, c_sha = S.node_case(tpl, root, "c", [("docs(spec): 0001-demo (case c)", {spec: S.REALGATE_SPEC}),
                                                ("feat: early work", {"src/early.ts": "export const early = 1;\n"})])
    token = S.synthetic_token()
    f_src, f_sha = S.node_case(tpl, root, "f", [("chore: add settings", {"docs/settings.txt": "github_token = %s\n" % token}),
                                                ("chore: remove settings", {"docs/settings.txt": None}),
                                                ("docs(spec): 0001-demo (case f)", {spec: S.REALGATE_SPEC})])
    d_src = os.path.join(root, "rg-d-shallow")
    old_umask = os.umask(0o077)         # an owner-only source (TD-SRC-PERM): the refusal must be the history's, not the mode's
    try:
        subprocess.run(["git", "clone", "-q", "--no-local", "--depth", "1", "file://" + a_src, d_src], check=True,
                       capture_output=True, env=S.GITENV)
    finally:
        os.umask(old_umask)
    st = ctx.rig.new_state("realgate")
    srv = ctx.rig.serve(st, real_gate=True)
    ln = srv.start()
    C.check("s15 serve with the real native gate starts", ln.get("state"), "serving")
    if ln.get("state") != "serving":
        print(srv.tail())
        return
    rd = S.Reader(st)
    repo = os.path.join(st, "repo.git")
    # (a) the ORIGINAL failure: the run repository already holds the base as a depth-1 boundary - exactly what 7ca1a88's submit
    #     fetched - and the worker, prepare and verify then saw one parentless commit holding the whole tree ("work predates")
    from forgesched import delivery as DL
    DL.RunRepo(st, allow_sticky=ctx.rig.allow_sticky).fetch_base(a_src, a_sha)
    C.check("s15 a: setup - the run repository holds the base shallow (the pre-fix state)",
            (os.path.exists(os.path.join(repo, "shallow")), S.git(repo, "rev-list", "--count", a_sha)), (True, "1"))
    rc, rep_a = _s15_submit(ctx, st, "s15a", a_src, a_sha)
    C.check("s15 a: submit accepted", (rc, rep_a.get("ok")), (0, True))
    C.check("s15 a: submit deepened the boundary - the base's whole ancestry is in the run repository, nothing shallow",
            (os.path.exists(os.path.join(repo, "shallow")), S.git(repo, "rev-list", "--count", a_sha)), (False, "2"))
    runs = {}
    for tag, src, sha in (("s15b", b_src, b_sha), ("s15c", c_src, c_sha), ("s15f", f_src, f_sha)):
        rc, rep = _s15_submit(ctx, st, tag, src, sha)
        C.check("s15 %s: submit accepted" % tag[3:], (rc, rep.get("ok")), (0, True))
        runs[tag] = rep.get("run_id")
    # (d) missing required ancestry: the source is itself a shallow clone - refused at submit, actionable, no run
    rc, rep_d = _s15_submit(ctx, st, "s15d", d_src, a_sha)
    det = rep_d.get("detail") or {}
    C.check("s15 d: a shallow source is refused at submit (base_invalid / history_incomplete), with the remedy, and no run",
            (rep_d.get("ok"), rep_d.get("error"), det.get("reason"), "--unshallow" in str(det.get("message") or rep_d.get("message")),
             rep_d.get("run_id")), (False, "base_invalid", "history_incomplete", True, None))
    if rep_a.get("ok"):
        v, head = _s15_accepted(ctx, st, rd, rep_a["run_id"], a_sha, "a")
        # history preserved across successive task inputs and delivery snapshots: every run commit carries the whole ancestry
        commits = [r for r in S.git(repo, "for-each-ref", "--format=%(objectname)", "refs/wf/commits").split() if r]
        counts = {c: int(S.git(repo, "rev-list", "--count", c)) for c in commits + ([head] if head else [])}
        C.check("s15 a: every delivery snapshot and the published head descend from the complete base (no boundary anywhere)",
                (os.path.exists(os.path.join(repo, "shallow")), bool(commits), all(n >= 3 for n in counts.values()),
                 S.git(repo, "merge-base", "--is-ancestor", a_sha, head) == "" if head else None), (False, True, True, True))
    if runs.get("s15b"):
        _s15_accepted(ctx, st, rd, runs["s15b"], b_sha, "b")
    if runs.get("s15c"):
        v = closed(ctx, runs["s15c"], timeout=900, reader=rd)
        pt = (S.gate_traces(st, runs["s15c"]).get("prepare") or [{}])[-1]
        refs = ((pt.get("native") or {}).get("prepare") or {}).get("refusals") or []
        print("#   s15 c run %s: %s %s, tasks %s; refusals %s" % (runs["s15c"], v["state"], S.close_verdict(rd, runs["s15c"]),
                                                              S.task_states(v), refs))
        C.check("s15 c: genuine work after the spec, before prepare, is still refused - on complete history, never as truncated",
                (task(v, "prepare")["state"] != "succeeded", S.close_verdict(rd, runs["s15c"]) == "accepted",
                 any("predates the prepared base" in r and "src/early.ts" in r for r in refs),
                 any("history incomplete" in r for r in refs), "verify" in S.gate_traces(st, runs["s15c"])),
                (True, False, True, False, False))
    if runs.get("s15f"):
        v = closed(ctx, runs["s15f"], timeout=1800, reader=rd)
        nv = _s15_verify(st, runs["s15f"])
        checks = nv.get("checks") or {}
        print("#   s15 f run %s: %s %s, tasks %s; secret-scan %s" % (runs["s15f"], v["state"], S.close_verdict(rd, runs["s15f"]),
                                                                  S.task_states(v), (checks.get("secret-scan") or {}).get("summary")))
        C.check("s15 f: a secret in the base's HISTORY (added, then deleted before the spec) fails the real secret scan; the run "
                "is not accepted and every other mandatory check passed (the failure is the history's)",
                ((checks.get("secret-scan") or {}).get("result"), S.close_verdict(rd, runs["s15f"]) == "accepted",
                 sorted(c for c in REAL_MANDATORY if c != "secret-scan" and (checks.get(c) or {}).get("result") != "pass")),
                ("fail", False, []))
    srv.stop()
    # positive control: the value IS in the history the run repository holds (compressed in git objects, where the scan must find
    # it), so the absence below is the redaction's, not a scan that never saw the secret
    C.check("s15 f: control - the run repository holds the secret in the base's history (the scan had it to find)",
            token in S.git(repo, "log", "-p", "--format=", f_sha, "--", "docs/settings.txt"), True)
    import base64
    hits = {form: S.tree_contains(root, needle) for form, needle in (("plain", token.encode()),
                                                                       ("base64", base64.b64encode(token.encode())),
                                                                       ("body", token[4:].encode()))}
    C.check("s15 f: the synthetic secret's value (plain, base64, or without its prefix) is in no log, trace, journal, store or "
            "evidence file of this rig (redacted); git objects hold it compressed only", hits,
            {"plain": [], "base64": [], "body": []})


@scenario
def s16_native_container_refused(ctx):
    """D-NATCONT-1 / I13 (AC-5.1, AC-2.2): without a usable trusted history verifier (this rig configures none; the published image
    is required) a native request on the container backend is refused at submit with verification_unavailable /
    native_history_unavailable, journaled, before anything exists: no run, task or attempt, no worker container, no network; full on
    the container backend and native on the host backend are unaffected."""
    if ctx.backend != "container":
        raise NotApplicable("the refusal is the container backend's; native on the host backend is accepted (s01, s15)")
    runs0, att0 = len(ctx.R.runs()), ctx.R.query("SELECT count(*) AS n FROM attempts")[0]["n"]
    docker = ctx.rig.docker
    cont0 = len(docker.list("containers", "wf.runtime=%s" % docker.rt_id))
    for pol in ("none", "run-local", "unrestricted"):
        rc, rep = submit(ctx, ctx.rig.request("s16 native on container", paths=("src/s16/**",), network_policy=pol))
        d = rep.get("detail") or {}
        C.check("s16 native + container + %s: refused verification_unavailable / native_history_unavailable, journaled, the "
                "missing verifier named" % pol,
                (rc, rep.get("ok"), rep.get("error"), d.get("reason"), d.get("backend"), rep.get("journaled"),
                 d.get("verifier") in ("history_verifier_unpublished", "history_verifier_not_configured")),
                (1, False, "verification_unavailable", "native_history_unavailable", "container", True, True))
    C.check("s16 the three refusals are journaled", refusals(ctx.R)[-3:], ["verification_unavailable"] * 3)
    C.check("s16 nothing was created: no run, no attempt, no worker container",
            (len(ctx.R.runs()), ctx.R.query("SELECT count(*) AS n FROM attempts")[0]["n"],
             len(docker.list("containers", "wf.runtime=%s" % docker.rt_id))), (runs0, att0, cont0))
    rc, rep = submit(ctx, ctx.rig.request("s16 full on container", profile="full", rigor="mvp", paths=("src/s16f/**",)))
    C.check("s16 the full profile on the container backend is still accepted (the refusal is native-only)", (rc, rep.get("ok")),
            (0, True))
    S.cli(ctx.main, "cancel", rep["run_id"])
    closed(ctx, rep["run_id"])


def _durable(R, labels):
    """The durable state of the labelled runs, free of ids and timestamps: per label, run state and per task (ref, state,
    attempt states, approval states). Two worlds with equal `_durable` hold equivalent store state."""
    out = {}
    for run_id, lab in labels.items():
        v = R.view(run_id)
        out[lab] = (v["state"], sorted((t["ref"], t["state"], tuple(a["state"] for a in t["attempts"]),
                                        tuple(a["state"] for a in t["approvals"])) for t in v["tasks"]))
    return out


def _s17_world(ctx, name):
    """One world for s17: three runs submitted through the socket wait at their (not preauthorized) spec approval with no
    attempt live; the serve is stopped; the three approvals are decided by `request.decide` (the gateway's own code) in a
    fixed order while no scheduler runs; then a NEW serve starts and drives the runs to the end on a node bound of 1.
    Returns (durable state before the restart, the restarted scheduler's dispatch sequence, the verdicts)."""
    from forgerun import Store
    from forgesched import config as CF
    from forgesched import request as RQ
    rig = ctx.rig
    st = rig.new_state(name, concurrency=1)
    R = S.Reader(st)
    srv = rig.serve(st)
    C.check("s17 %s: serve started" % name, srv.start().get("state"), "serving")
    labels = {}
    for lab in ("R1", "R2", "R3"):
        rc, rep = submit(ctx, rig.request("s17 %s" % lab, paths=("src/s17/%s/**" % lab.lower(),), preauth=()), state=st)
        labels[rep["run_id"]] = lab
    gates = {}
    for run_id, lab in labels.items():
        def pending(run_id=run_id):
            rc, stt = S.cli(st, "status", run_id)
            g = next((t for t in stt.get("tasks") or [] if t["ref"] == "spec-approval"), None)
            return g if g and g.get("pending_approval") else None
        gates[lab] = (run_id, S.wait_for(pending, ctx.slow, what="%s %s waits at its approval" % (name, lab)))
    srv.stop()
    C.check("s17 %s: the serve is stopped and no attempt is live (nothing to reconcile at the restart)" % name,
            (srv.proc.poll() is not None, R.live()), (True, []))
    cfg = CF.load(st, allow_sticky=rig.allow_sticky)
    store = Store.open(os.path.join(st, "repo.git"))
    try:
        for lab in ("R2", "R3", "R1"):                     # not the submit order, the same in every world
            run_id, g = gates[lab]
            ap = g["approval"]
            rep = RQ.decide(store, cfg, {"run_id": run_id, "task_id": g["task_id"], "request_sha256": ap["request_sha256"],
                                         "scope_sha256": ap["scope_sha256"], "revision": ap["revision"], "gate": ap["gate"],
                                         "request_id": "%s-approve-%s" % (name, lab)}, S.EUID, "granted")
            C.check("s17 %s: %s's approval granted while no scheduler runs" % (name, lab), rep.get("state"), "granted")
    finally:
        store.close()
    before = _durable(R, labels)
    cut = R.query("SELECT max(id) AS n FROM journal")[0]["n"]
    srv2 = rig.serve(st)
    C.check("s17 %s: a new serve started on the same state" % name, srv2.start().get("state"), "serving")
    try:
        for run_id in labels:
            closed(ctx, run_id, reader=R)
    finally:
        srv2.stop()
    seq = [(labels.get(r["run_id"], "?"), r["ref"]) for r in R.query(
        "SELECT j.run_id, t.ref FROM journal j JOIN tasks t ON t.task_id = j.task_id "
        "WHERE j.type = 'task.claimed' AND j.id > ? ORDER BY j.id", (cut,))]
    return before, seq, {lab: S.close_verdict(R, r) for r, lab in labels.items()}


@scenario
def s17_deterministic_dispatch_across_restarts(ctx):
    """AC-3.4: equivalent durable state gives the same dispatch sequence. Two independent worlds reach the same store state
    through the socket (three runs held at an approval, nothing live), each scheduler is stopped, the same decisions are
    recorded, and a NEW serve process in each drives the runs to the end on a node bound of 1: the restarted schedulers
    dispatch the same tasks in the same order."""
    need_native(ctx)
    b1, q1, v1 = _s17_world(ctx, "s17a")
    b2, q2, v2 = _s17_world(ctx, "s17b")
    print("#   s17 dispatch sequence after the restart (%d claims): %s" % (len(q1), q1))
    C.check("s17 the two worlds hold equivalent durable state before the restart", b1, b2)
    C.check("s17 every run of both worlds was accepted", (v1, v2), ({k: "accepted" for k in v1}, {k: "accepted" for k in v1}))
    C.check("s17 the restarted schedulers dispatched work of all three runs, serially (node bound 1)",
            ({lab for lab, _ref in q1} == {"R1", "R2", "R3"}, len(q1) >= 9), (True, True))
    C.check("s17 AC-3.4: the same durable state gave the same dispatch sequence across scheduler restarts", q2, q1)


def _damage_plan(state, run_id, content=None):
    """Replace a run's STORED plan bytes (fault injection: storage damage, the append-only guard lifted and restored around
    the one write) and return the original. `content=None` writes bytes that are not a plan."""
    from forgerun import Store
    s = Store.open(os.path.join(state, "repo.git"))
    try:
        c = s._conn
        sha = c.execute("SELECT plan_sha256 FROM runs WHERE run_id = ?", (run_id,)).fetchone()[0]
        orig = c.execute("SELECT content FROM plans WHERE plan_sha256 = ?", (sha,)).fetchone()[0]
        trig = c.execute("SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'plans_no_update'").fetchone()[0]
        new = content if content is not None else (b"not a plan" if isinstance(orig, bytes) else "not a plan")
        c.execute("BEGIN IMMEDIATE")
        c.execute("DROP TRIGGER plans_no_update")
        c.execute("UPDATE plans SET content = ? WHERE plan_sha256 = ?", (new, sha))
        c.execute(trig)
        c.execute("COMMIT")
        return orig
    finally:
        s.close()


@scenario
def s18_recovery_required_reopens_only_after_reconcile(ctx):
    """AC-4.6: a run in `recovery_required` returns to `open` only after reconciliation succeeded and every blocking
    obligation is settled; a person's resolve never makes that move. Through the real serve: run B waits at an approval
    (nothing in flight), run A's attempt is orphaned by a SIGKILL; their stored plan is damaged and a restart moves both to
    `recovery_required`. A resolve to open, a task resolve to ready and socket reconciles leave both there. With the plan
    restored, a new serve's recovery reopens B (nothing unreconciled, nothing blocking), after its last obligation
    observation, and B completes; A, whose task still waits for reconciliation and holds a blocking obligation, is never
    reopened."""
    need_native(ctx)
    from forgerun import Store
    from forgerun.errors import StoreError
    from forgerun.clock import format_ts
    import datetime
    rig = ctx.rig
    st = rig.new_state("s18")
    R = S.Reader(st)
    claim_s, renew_s = (90, 10) if ctx.backend == "container" else (12, 3)
    srv = rig.serve(st, claim_s=claim_s, renew_s=renew_s)
    C.check("s18 serve started", srv.start().get("state"), "serving")
    rc, rep = submit(ctx, rig.request("s18 B", paths=("src/s18b/**",), preauth=()), state=st)
    run_b = rep["run_id"]

    def pending_gate():
        rc_, stt = S.cli(st, "status", run_b)
        g = next((t for t in stt.get("tasks") or [] if t["ref"] == "spec-approval"), None)
        return g if g and g.get("pending_approval") else None
    S.wait_for(pending_gate, ctx.slow, what="B waits at its approval")
    rc, rep = submit(ctx, rig.request("s18 A", tag="restart", paths=("src/s18a/**",),
                                      budgets={"run_wall_s": 900, "attempt_timeout_s": 300}), state=st)
    run_a = rep["run_id"]
    a1 = wait_live(ctx, run_a, "execute", seq=1, reader=R)
    time.sleep(1.0)
    srv.kill(signal.SIGKILL)
    S.wait_for(lambda: all(a["lease_expires_at"] < format_ts(datetime.datetime.now(datetime.timezone.utc))
                           for a in R.live() if a["run_id"] == run_a) or None, claim_s + 60, what="the dead serve's lease lapsed")
    orig = _damage_plan(st, run_a)                     # A and B share the production plan: one damaged record
    srv2 = rig.serve(st, claim_s=claim_s, renew_s=renew_s)
    C.check("s18 a new serve started over the damaged store", srv2.start(timeout=180).get("state"), "serving")
    S.wait_for(lambda: all(R.view(r)["state"] == "recovery_required" for r in (run_a, run_b)) or None, 60,
               what="both runs recovery_required")

    def blocking(run_id):
        return R.query("SELECT count(*) AS n FROM resource_obligations WHERE run_id = ? AND state IN ('open','held','unknown') "
                       "AND kind <> 'tombstone'", (run_id,))[0]["n"]

    def reopened(run_id):
        return R.query("SELECT id, data FROM journal WHERE run_id = ? AND type = 'run.reopened' ORDER BY id", (run_id,))
    ex = task(R.view(run_a), "execute")
    print("#   s18 damaged plan: A %s, A.execute %s(%s), orphan %s, blocking A %d B %d" % (
        R.view(run_a)["state"], ex["state"], ex.get("state_reason"), ex["attempts"][0]["state"], blocking(run_a), blocking(run_b)))
    C.check("s18 with the stored plan unusable both runs are recovery_required and A's orphan is not reconciled",
            (ex["state"], [f for f in R.facts(run_a, "reconciled") if f.get("attempt_id") == a1["attempt_id"]]),
            ("recovery_required", []))
    s = Store.open(os.path.join(st, "repo.git"))
    try:
        refused = []
        for kw in ({"run_id": run_a, "decision": "open"}, {"run_id": run_b, "decision": "open"},
                   {"task_id": ex["task_id"], "decision": "ready"}):
            try:
                s.resolve(request_id="s18-resolve-%d" % len(refused), resolved_by="human:s18", note="try to reopen", **kw)
                refused.append(None)
            except (StoreError, ValueError) as e:
                refused.append(getattr(e, "code", type(e).__name__))
    finally:
        s.close()
    rcs = [S.cli(st, "reconcile", r)[0] for r in (run_a, run_b)]
    time.sleep(3.0)
    C.check("s18 AC-4.6 a person's resolve (runs to open, task to ready) is refused, and a socket reconcile cannot reopen a "
            "run whose stored plan is unusable: both still recovery_required, never reopened",
            (refused, rcs, [R.view(r)["state"] for r in (run_a, run_b)], [len(reopened(r)) for r in (run_a, run_b)]),
            (["invalid_transition"] * 3, [0, 0], ["recovery_required"] * 2, [0, 0]))
    srv2.stop()
    _damage_plan(st, run_a, content=orig)               # the operator restores the stored plan
    srv3 = rig.serve(st, claim_s=claim_s, renew_s=renew_s)
    ln3 = srv3.start(timeout=180)
    print("#   s18 restart over the restored store: %s" % {k: ln3.get(k) for k in ("state", "recovered")})
    C.check("s18 a new serve started over the restored store", ln3.get("state"), "serving")
    try:
        how = "the serve's start-up recovery pass"
        for _round in range(3):
            try:
                S.wait_for(lambda: R.view(run_b)["state"] == "open" or None, 30, what="B reopened")
                break
            except TimeoutError:
                S.cli(st, "reconcile", run_b)
                how = "a reconcile request"
        reo_b = reopened(run_b)
        obs_b = R.query("SELECT max(id) AS n FROM journal WHERE run_id = ? AND type = 'obligation.observed'", (run_b,))[0]["n"]
        print("#   s18 B reopened via %s (journal %s; last obligation observation %s); A %s, blocking A %d" % (
            how, [r["id"] for r in reo_b], obs_b, R.view(run_a)["state"], blocking(run_a)))
        C.check("s18 AC-4.6 B (nothing unreconciled, nothing blocking) was reopened exactly once by the recovery, reason "
                "reconciled, after its last obligation observation",
                (len(reo_b), json.loads(reo_b[0]["data"]).get("reason") if reo_b else None, blocking(run_b),
                 not obs_b or (bool(reo_b) and reo_b[0]["id"] > obs_b)), (1, "reconciled", 0, True))
        C.check("s18 AC-4.6 A, whose task still waits for reconciliation and holds a blocking obligation, was NOT reopened "
                "(the store refuses tasks_unreconciled; only a person's administrative end is left)",
                (R.view(run_a)["state"], task(R.view(run_a), "execute")["state"], blocking(run_a) > 0, len(reopened(run_a))),
                ("recovery_required", "recovery_required", True, 0))
        g = pending_gate()
        ap = g["approval"]
        rc, rep = S.cli(st, "approve", run_b, g["task_id"], "--revision", ap["revision"], "--request-sha256",
                        ap["request_sha256"], "--scope-sha256", ap["scope_sha256"], "--gate", ap["gate"])
        C.check("s18 B's approval is granted after the reopen", (rc, rep.get("state")), (0, "granted"))
        S.wait_for(lambda: (lambda x: x if x["state"] == "closed" else None)(R.view(run_b)), ctx.slow,
                   what="B closed")
        C.check("s18 the reopened run B continued and was accepted", S.close_verdict(R, run_b), "accepted")
    except TimeoutError as e:
        print("#   s18 %s; serve log tail:\n%s" % (e, srv3.tail(3000)))
        raise
    finally:
        srv3.stop()


ORDER = [s01_fake_end_to_end, s02_dispatch_profiles, s03_concurrency_and_edges, s05_worker_death_timeout_cancel,
         s05b_verification_unavailable, s06_bounded_retry, s07_approvals, s07b_approval_after_head_moves, s09_prerequisites, s10_terminal_outcomes,
         s13_gate_network_isolation, s14_operator_umask, s15_real_native_gate, s16_native_container_refused, s12_doctor,
         s04_restart, s17_deterministic_dispatch_across_restarts, s18_recovery_required_reopens_only_after_reconcile]


# ═══ per backend ════════════════════════════════════════════════════════════════════════════════════════════════
def backend_run(backend):
    docker = None
    if backend == "container":
        docker = S.Docker(SOCK, profile=PROFILE, suite=SUITE)
    print(S.provenance_line(backend, docker))
    if docker is not None:
        if docker.desktop and PROFILE not in ("docker-desktop", ""):
            fail("this daemon is Docker Desktop: it is development-only (declared %s)" % PROFILE)
        if PROFILE == "linux-rootful" and docker.rootless:
            fail("declared linux-rootful but the daemon reports rootless")
        t0 = time.monotonic()
        try:
            docker.build_image()
        except Exception as e:  # noqa: BLE001
            fail("the worker image could not be provisioned: %s" % e)
            docker.teardown()
            return
        print("#   worker image %s (%s) in %.0fs" % (docker.image["id"][:19], docker.image["how"], time.monotonic() - t0))
    rig = S.Rig(backend, python=PY, docker=docker)
    ctx = Ctx()
    ctx.backend, ctx.rig = backend, rig
    ctx.slow = 240 if backend == "container" else 120
    ctx.attempt_timeout = 40 if backend == "container" else 12
    try:
        try:
            rig.provision_node()
        except Exception as e:  # noqa: BLE001
            fail("[%s] the node could not be provisioned: %s: %s" % (backend, type(e).__name__, getattr(e, "message", e)))
            return
        print("#   node: trusted_development, interpreter %s; root %s" % (PY, rig.root))
        ctx.main = rig.new_state("main")
        ctx.R = S.Reader(ctx.main)
        ctx.serve = rig.serve(ctx.main)
        ln = ctx.serve.start()
        print("#   serve: %s" % {k: ln.get(k) for k in ("state", "pid", "adapters", "adapter_problems", "error")})
        if ln.get("state") != "serving":
            fail("[%s] serve did not start: %s\n%s" % (backend, ln, ctx.serve.tail()))
            return
        if backend == "host" and not LINUX:
            run_scenario(ctx, s11_macos_host_unverified)
            run_scenario(ctx, s12_doctor)
        else:
            for fn in ORDER:
                run_scenario(ctx, fn)
    finally:
        for s in rig.serves:
            s.stop()
        if S.RUNTIME_ROOT is not None:
            recs = [(os.path.basename(s.state), r) for s in rig.serves for r in s.guard()]
            who = sorted({r.get("who", "?").split(":")[0] for _n, r in recs})
            print("#   runtime guard [%s]: %d record(s) from %s" % (backend, len(recs), who))
            C.check("[%s] every serve process reported the runtime guard clean (nothing resolved from the checkout)" % backend,
                    [(n, r) for n, r in recs if r.get("violations")], [])
            C.check("[%s] the guard was reported by the serve process and by controller/verifier processes" % backend,
                    ("serve" in who, "ctl" in who), (True, True))
            ok2, why2 = S.assert_runtime_isolated("test process, end of %s" % backend)
            C.check("[%s] the test process still resolves the runtime only from the staged installation" % backend, (ok2, why2), (True, ""))
        if docker is not None:
            for st in [s.state for s in rig.serves]:
                try:
                    docker.run_ids.update(S.Reader(st).runs())
                except Exception:  # noqa: BLE001
                    pass
            left, img = docker.teardown(keep_image=bool(os.environ.get("WF_DOCKER_KEEP_IMAGE")))
            print("# teardown (%s): left on the daemon by this suite: %s; built image still present: %s" % (backend, left, img))
            C.check("teardown: nothing of this suite is left on the daemon (containers, networks, volumes, the built image)",
                    (left, img), ({}, False))
        if os.environ.get("WF_SCEN_KEEP"):
            print("#   kept %s" % rig.root)
        else:
            rig.cleanup()


T0 = time.monotonic()
for b in BACKENDS:
    backend_run(b)
print("# summary (%.0fs):" % (time.monotonic() - T0))
for b, n, r, dt in RESULTS:
    print("#   %-9s %-34s %-4s %6.1fs" % (b, n, r, dt))
na = [(b, n) for b, n, r, _ in RESULTS if r == "n/a"]
print("# verified: %d pass, %d FAIL; not applicable (not counted): %d%s" % (
    sum(1 for *_x, r, _d in RESULTS if r == "pass"), sum(1 for *_x, r, _d in RESULTS if r == "FAIL"), len(na),
    "".join("\n#   n/a %s %s" % x for x in na)))
C.done()
