#!/usr/bin/env python3
"""The forgerun child-process driver (WF-007 T9): the only place a crash hook is installed.

Production code calls `hooks.point("name")`; nothing happens unless a *test process* installed an
action for that name. This module is that test process. It never reads an environment variable
to decide anything: a crash comes from the command's own argument (`crash`), so no deployment
can be made to crash by configuration, and the suites assert that.

Two ways to drive it:

  python forgerun_driver.py run '<json spec>'    the general form (below)
  python forgerun_driver.py <legacy command> ...  the small commands the T1-T5 suites use:

    open <start_dir>                     open the store, print {"repository_id", "migrated"}
    open-wait <start_dir>                same, but block on stdin ("go") first
    crash-open <point> <start_dir>       open the store, exiting 137 at the named crash point
    v2 ...                               prefix: install the synthetic v2 migration first
    effect-caller <start_dir> <json>     record_effect_intent, print "intended", block on stdin
                                         (the effect "runs"), then confirm_effect
    export-writer <start_dir> <json>     on "go", write n rounds of one event + one fact
    write-meanwhile <start_dir> <json>   open with the shortest busy timeout, record one fact

The `run` spec (all keys optional but `start` and `calls`):

  start          directory the store is resolved from
  clock_file     a FileClock path shared with other processes (else the system clock)
  busy_timeout_ms
  v2             install the synthetic v2 migration first
  crash          {"point": name, "after": n}: os._exit(137) on the (n+1)th pass of that point
  barrier        a FIFO path: print {"stage": "ready"}, then block until one byte can be read
                 (a file barrier: no sleeping, no polling; all waiters wake together)
  calls          [{"method": name, "kwargs": {...}}, ...] run in order; each is a Store method or
                 one of the driver's own (`effect_file`, `signal`, `wait_stdin`, `recover`,
                 `export_jsonl`, `export_trace`). A StoreError is recorded and the next call runs.

It prints one line `{"results": [...]}` at the end: `{"ok": value}` or `{"error": code, ...}` per
call. A process killed at its crash point prints nothing; its exit status is 137.
"""
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402  (also puts the scripts directory on sys.path)

CRASH_STATUS = 137


# ── a clock two processes share ──────────────────────────────────────────────────────────
def _clock_class():
    from forgerun.clock import Clock, format_ts, parse_ts
    import datetime

    class FileClock(Clock):
        """`now()` reads one timestamp from a file; `set`/`advance` replace it atomically. Time
        moves only when a process says so, and every process sees the same instant."""

        def __init__(self, path):
            self.path = path

        def now(self):
            with open(self.path, encoding="ascii") as f:
                return f.read().strip()

        def set(self, ts):
            tmp = "%s.%d" % (self.path, os.getpid())
            with open(tmp, "w", encoding="ascii") as f:
                f.write(ts)
            os.replace(tmp, self.path)
            return ts

        def advance(self, seconds):
            return self.set(format_ts(parse_ts(self.now()) + datetime.timedelta(seconds=seconds)))

    return FileClock


def file_clock(path, start=None):
    """A FileClock at `path`; `start` (a timestamp) creates or resets it."""
    clock = _clock_class()(path)
    if start is not None:
        clock.set(start)
    return clock


# ── what an external effect looks like to a test: one real file write ─────────────────────
def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_verifier(effect):
    """The verifier recovery is given in the crash suites: it looks at the file the effect was to
    write. Matching bytes -> done; no file -> not_done; any other content -> unknown (it cannot
    tell whether this effect or another wrote it)."""
    want = effect["verification"]
    path = want["path"]
    if not os.path.exists(path):
        return "not_done", {"path": path, "exists": False}
    with open(path, "rb") as f:
        got = hashlib.sha256(f.read()).hexdigest()
    if got == want["sha256"]:
        return "done", {"path": path, "sha256": got}
    return "unknown", {"path": path, "sha256": got, "want": want["sha256"]}


def inconclusive_verifier(effect):
    return "unknown", {"why": "the verifier cannot tell"}


VERIFIERS = {"file": file_verifier, "inconclusive": inconclusive_verifier, None: None}


def table_probe(answers):
    """A session probe from a plain dict {execution_id: answer}; anything unlisted is unknown."""
    if answers is None:
        return None
    return lambda ex: (answers.get(ex["execution_id"], "unknown"), {"source": "driver"})


def _write_effect(path, content, log):
    """The effect itself: write the file (durably) and note that it was performed. The log has
    one line per performance, so a test can prove the effect was never performed twice."""
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    with open(log, "a", encoding="utf-8") as f:
        f.write(path + "\n")
        f.flush()
        os.fsync(f.fileno())


# ── the general `run` form ───────────────────────────────────────────────────────────────
def _install_crash(spec):
    from forgerun import hooks
    crash = spec.get("crash")
    if not crash:
        return
    seen = [0]
    skip = crash.get("after", 0)

    def action():
        seen[0] += 1
        if seen[0] > skip:
            os._exit(CRASH_STATUS)

    hooks.install(crash["point"], action)


def _wait_barrier(path):
    print(json.dumps({"stage": "ready"}), flush=True)
    fd = os.open(path, os.O_RDONLY)  # blocks until the parent opens the write end
    try:
        os.read(fd, 1)  # blocks until the parent releases this waiter
    finally:
        os.close(fd)


def _call(store, hooks, call):
    from forgerun.errors import StoreError
    method, kw = call["method"], dict(call.get("kwargs") or {})
    try:
        if method == "signal":
            print(json.dumps({"stage": kw["label"]}), flush=True)
            return {"ok": None}
        if method == "wait_stdin":
            sys.stdin.readline()
            return {"ok": None}
        if method == "effect_file":
            ids = dict(task_id=kw["task_id"], holder=kw["holder"], token=kw["token"],
                       effect_id=kw["effect_id"])
            store.record_effect_intent(
                request_id=kw["effect_id"] + ":intent", kind=kw.get("kind", "write_file"),
                intent={"path": kw["path"]},
                verification={"path": kw["path"], "sha256": sha256_text(kw["content"])}, **ids)
            hooks.point("after_intent_before_effect")  # the caller's own crash point
            _write_effect(kw["path"], kw["content"], kw["log"])
            hooks.point("after_effect_before_confirm")  # the caller's own crash point
            store.confirm_effect(request_id=kw["effect_id"] + ":confirm", outcome="done",
                                 evidence={"path": kw["path"]}, **ids)
            return {"ok": None}
        if method == "recover":
            return {"ok": store.recover(
                request_id=kw["request_id"], apply=kw.get("apply", True),
                session_probe=table_probe(kw.get("probe")),
                verifier=VERIFIERS[kw.get("verifier")])}
        return {"ok": getattr(store, method)(**kw)}
    except StoreError as exc:
        return {"error": exc.code, "detail": exc.detail, "message": str(exc)}


def run_spec(spec):
    from forgerun import hooks, Store
    from forgerun.errors import StoreError
    if spec.get("v2"):
        T.install_synthetic_v2()
    migrated = []
    hooks.install("mid_migration", lambda: migrated.append(1))
    _install_crash(spec)
    if spec.get("barrier"):
        _wait_barrier(spec["barrier"])
    clock = file_clock(spec["clock_file"]) if spec.get("clock_file") else None
    kwargs = {"clock": clock}
    if spec.get("busy_timeout_ms"):
        kwargs["busy_timeout_ms"] = spec["busy_timeout_ms"]
    try:
        store = Store.open(spec["start"], **kwargs)
    except StoreError as exc:
        print(json.dumps({"results": [], "open_error": exc.code}))
        return 3
    results = [_call(store, hooks, c) for c in spec["calls"]]
    store.close()
    print(json.dumps({"results": results, "migrated": bool(migrated)}, default=str))
    return 0


# ── parent-side helpers the suites share ─────────────────────────────────────────────────
def spawn_run(spec, stdin=False):
    return subprocess.Popen([sys.executable, os.path.abspath(__file__), "run", json.dumps(spec)],
                            stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def parse(out):
    """The `results` line a finished driver printed, or None (it was killed or crashed)."""
    for line in reversed(out.strip().splitlines()):
        if line.startswith('{"results"'):
            return json.loads(line)
    return None


def run(spec):
    """Run a spec to the end: (exit status, parsed output or None, stderr)."""
    p = spawn_run(spec)
    out, err = p.communicate()
    return p.returncode, parse(out), err


def stages(p, n=1):
    """Read `n` stage lines the driver printed (its own progress signals)."""
    return [json.loads(p.stdout.readline())["stage"] for _ in range(n)]


def run_barrier(specs, fifo):
    """Start every spec behind one file barrier, release them together, collect them all.
    Returns [(exit status, parsed output, stderr)] in spec order."""
    os.mkfifo(fifo)
    procs = [spawn_run(dict(s, barrier=fifo)) for s in specs]
    for p in procs:
        assert stages(p)[0] == "ready"
    wfd = os.open(fifo, os.O_WRONLY)  # opens once a waiter has opened the read end
    try:
        os.write(wfd, b"g" * len(procs))
        outs = []
        for p in procs:
            out, err = p.communicate()
            outs.append((p.returncode, parse(out), err))
    finally:
        os.close(wfd)
    return outs


# ── the legacy commands (T1-T5 suites) ───────────────────────────────────────────────────
# The suites that start these children hold leases issued by a FakeClock at 2026-12-06T10:00Z.
# A child on the real clock would find those leases expired as soon as the wall clock passed
# them (and any lease taken today is long gone tomorrow), so every legacy child that touches a
# lease reads the same frozen instant unless its spec names another (`clock`).
FROZEN = "2026-12-06T10:00:00.000000Z"


def _frozen(spec):
    from forgerun import FakeClock
    return FakeClock(spec.get("clock", FROZEN))


def _effect_caller(start, spec):
    from forgerun import Store
    s = Store.open(start, clock=_frozen(spec))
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
    s = Store.open(start, busy_timeout_ms=100, clock=_frozen(spec))  # the shortest: a held write lock fails fast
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
    s = Store.open(start, clock=_frozen(spec))
    print("ready", flush=True)
    sys.stdin.readline()
    for i in range(spec["n"]):
        s.ingest_event(event=T.event(spec["execution_id"], spec["first_seq"] + i, "message",
                                     "harness", {"i": i}))
        s.record_fact(request_id="w-%s-%d" % (spec["run_id"], i), run_id=spec["run_id"], kind="agent", data={"i": i})
    print(json.dumps({"done": spec["n"]}), flush=True)
    s.close()
    return 0


def _legacy(argv):
    from forgerun import hooks, Store
    from forgerun.errors import StoreError
    if argv[0] == "effect-caller":
        return _effect_caller(argv[1], json.loads(argv[2]))
    if argv[0] == "write-meanwhile":
        return _write_meanwhile(argv[1], json.loads(argv[2]))
    if argv[0] == "export-writer":
        return _export_writer(argv[1], json.loads(argv[2]))
    if argv[0] == "v2":
        T.install_synthetic_v2()
        argv = argv[1:]
    cmd = argv[0]
    migrated = []
    hooks.install("mid_migration", lambda: migrated.append(1))
    if cmd == "open-wait":
        sys.stdin.readline()
    elif cmd == "crash-open":
        hooks.install(argv[1], lambda: os._exit(CRASH_STATUS))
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


def main(argv):
    if argv and argv[0] == "run":
        return run_spec(json.loads(argv[1]))
    return _legacy(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
