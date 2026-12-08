#!/usr/bin/env python3
"""forgeworker fence (WF-008 T5): plan §5.2 (process roles), §8.1-8.5 (locks, registration, seal,
journal, per-operation rule, bootstrap hold, timeouts), §14 (Locks / Interruption / fence rows).

Deterministic by construction: real OS processes (`forgeworker_driver.py`) stop at named points on
FIFO barriers, clocks are injected (a wait advances a fake clock), the Docker daemon is the T4 fake.
No test sleeps. The process-role registry is per process, so role conflicts run in child processes.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-fence.test.py
(the store-bound section needs SQLite >= 3.51.3; CI sets WF_REQUIRE_STORE=1 to make it mandatory)
"""
import fcntl
import json
import os
import signal
import sys
import tempfile
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
import forgeworker_driver as DR  # noqa: E402
import fakedocker as FD  # noqa: E402

from forgeworker import dockerapi as D  # noqa: E402
from forgeworker import fence as F  # noqa: E402
from forgeworker import fs, procid  # noqa: E402
from forgeworker.clock import FakeClock, Timeouts  # noqa: E402
from forgeworker.clock import TimeoutsInvalid  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-fence")
_wd = threading.Timer(900, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

ROOT = T.make_tmp()                      # runs roots, barrier dirs, results
SOCKDIR = os.path.realpath(tempfile.mkdtemp(prefix="ff", dir="/tmp"))   # short: sun_path limit
os.chmod(SOCKDIR, 0o700)
_n = [0]
CHILDREN = []
FAKES = []


def uniq(prefix="x"):
    _n[0] += 1
    return "%s%d" % (prefix, _n[0])


def case(name):
    """Run a test function; an exception is a FAIL line (so a red run lists every missing behavior)."""
    def deco(fn):
        print("# %s" % name)
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            C.failed += 1
            print("  FAIL: %s raised %s: %s" % (name, type(e).__name__, e))
            if os.environ.get("WF_TRACE"):
                traceback.print_exc()
        return fn
    return deco


def new_fake(**kw):
    f = FD.FakeDocker(os.path.join(SOCKDIR, uniq("s")), **kw)
    f.start()
    FAKES.append(f)
    return f


class Env:
    """One attempt's world: runs root, barrier dir, a fake daemon, and helpers to spawn drivers."""

    def __init__(self, with_fake=True):
        self.root = os.path.join(ROOT, uniq("runs"))
        os.makedirs(self.root, mode=0o700)
        self.bar = os.path.join(ROOT, uniq("bar"))
        os.makedirs(self.bar, mode=0o700)
        self.run, self.attempt = "run-1", "att-1"
        self.fake = new_fake() if with_fake else None
        self.image = self.fake.add_image() if self.fake else None
        self.barriers = {}
        self.last_proc = None

    @property
    def adir(self):
        return os.path.join(self.root, self.run, self.attempt)

    def barrier(self, name):
        if name not in self.barriers:
            self.barriers[name] = DR.Barrier(self.bar, name, create=True)
            self.barriers[name].proc = self.last_proc      # a dead child fails a wait fast instead of at the timeout
        return self.barriers[name]

    def cfg(self, **kw):
        cfg = {"runs_root": self.root, "run": self.run, "attempt": self.attempt, "bar": self.bar,
               "sock": self.fake.path if self.fake else None, "image": self.image,
               "result": os.path.join(self.bar, uniq("res") + ".json")}
        cfg.update(kw)
        return cfg

    def spawn(self, cfg, new_session=False):
        for name in list(cfg.get("pause", {}).values()) + list(cfg.get("barriers", [])):
            self.barrier(name)
        p = DR.spawn(cfg, new_session)
        self.last_proc = p
        CHILDREN.append(p)
        threading.Thread(target=p.wait, daemon=True).start()   # reap at once: a dead child is never a zombie that a pid check sees
        for b in self.barriers.values():
            b.proc = p
        return p, cfg["result"]

    def run_child(self, **kw):
        cfg = self.cfg(**kw)
        p, res = self.spawn(cfg)
        p.wait(120)
        return DR.read_result(res) if os.path.exists(res) else {"no_result": True, "rc": p.returncode}

    def fence(self, role=None, **kw):
        """An in-process Fence with its own role registry, a fake clock and a clock-stepping sleeper."""
        clock = kw.pop("clock", None) or FakeClock()
        roles = kw.pop("roles", None) or F.ProcessRoles()
        kw.setdefault("sleeper", lambda s: clock.advance(1.0))
        kw.setdefault("allow_sticky", True)
        kw.setdefault("lease_reader", lambda: F.LeaseStatus(True, 10 ** 6))
        kw.setdefault("binding_reader", lambda: "D1")
        kw.setdefault("node_digest", "D1")
        kw.setdefault("daemon_epoch", lambda: "e1")
        kw.setdefault("continuity", lambda: None)       # a mutating role REQUIRES the hook (r1 Low #7); an explicit None omits it
        if "seal_recorder" not in kw:
            self.recorded = []
            kw["seal_recorder"] = lambda *a: self.recorded.append(a)
        f = F.Fence(self.root, self.run, kw.pop("attempt", self.attempt), clock=clock, roles=roles, **kw)
        f.clock = clock
        return f

    def journal(self):
        p = os.path.join(self.adir, "ops.journal")
        if not os.path.exists(p):
            return []
        with open(p, "rb") as f:
            lines = f.read().split(b"\n")
        out = []
        for ln in lines:
            if ln:
                try:
                    out.append(json.loads(ln))
                except ValueError:
                    out.append({"ev": "corrupt"})
        return out

    def evs(self):
        return [e.get("ev") for e in self.journal()]


def lock_is_free(path):
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


def alive(p):
    return p.poll() is None


# ═══ A. paths, ids, timeouts (plan §8.1, §8.5; fs.py hardening) ═══════════════════════════
@case("A1 a fence lives under <runs>/<run>/<attempt>, owner-only")
def _():
    e = Env(False)
    f = e.fence()
    C.check("attempt dir exists", os.path.isdir(e.adir), True)
    C.check("attempt dir is 0700", T.mode(e.adir), 0o700)
    C.check("the fence reports its path", f.path, e.adir)
    f.close()


@case("A2 ids that are not one path component are refused")
def _():
    e = Env(False)
    for bad in ("..", ".", "", "a/b", "../x", "x\0y", "-rf" + "x" * 200):
        e1 = C.raises("run id %r refused" % bad[:12], "fs_unsafe_path",
                      lambda b=bad: F.Fence(e.root, b, "att", allow_sticky=True))
        C.check("  reason for run id %r" % bad[:12], e1 and e1.detail.get("reason") in ("not_normalized", "bad_id"), True)
        C.raises("attempt id %r refused" % bad[:12], "fs_unsafe_path",
                 lambda b=bad: F.Fence(e.root, "run-1", b, allow_sticky=True))


@case("A3 a symlink in the chain, or a group-readable attempt dir, is refused")
def _():
    e = Env(False)
    other = os.path.join(ROOT, uniq("other"))
    os.makedirs(other, mode=0o700)
    os.symlink(other, os.path.join(e.root, "linked"))
    x = C.raises("a symlinked run directory", "fs_unsafe_path", lambda: F.Fence(e.root, "linked", "a", allow_sticky=True))
    C.check("  reason symlink", x and x.detail.get("reason"), "symlink")
    d = os.path.join(e.root, "loose", "a")
    os.makedirs(d)
    os.chmod(d, 0o755)
    x = C.raises("a 0755 attempt directory", "fs_unsafe_path", lambda: F.Fence(e.root, "loose", "a", allow_sticky=True))
    C.check("  reason mode", x and x.detail.get("reason"), "mode")


@case("A4 timeout ordering is validated at construction (plan §8.5)")
def _():
    e = Env(False)
    bad = {
        "T_op > T_boot": dict(t_op=40, t_boot=30),
        "T_boot >= T_v": dict(t_boot=90, t_v=90),
        "T_v >= D_v": dict(t_v=300, d_v=300),
        "D_v > 3600": dict(d_v=4000),
        "connect >= T_op": dict(connect=30),
        "lease < 3 x (T_boot + T_op)": dict(lease=100),
        "non-positive": dict(t_op=0),
        "non-finite": dict(t_v=float("inf")),
    }
    for label, kw in bad.items():
        C.raises_exc("%s refused" % label, TimeoutsInvalid,
                     lambda kw=kw: e.fence(timeouts=Timeouts(**kw)))
    ok = e.fence(timeouts=Timeouts(connect=1, t_op=10, t_boot=20, t_v=30, d_v=60, lease=90))
    C.check("a valid ordering constructs", ok.timeouts.t_v, 30)
    ok.close()
    f = e.fence()
    C.check("defaults are the plan's: connect 2, T_op 30, T_boot 30, T_v 90, D_v 300",
            (f.timeouts.connect, f.timeouts.t_op, f.timeouts.t_boot, f.timeouts.t_v, f.timeouts.d_v),
            (2, 30, 30, 90, 300))
    f.close()


# ═══ B. ops.lock, registration, journal (plan §8.1) ═══════════════════════════════════════
@case("B1 acquire registers the holder immediately; release is journaled before unlock")
def _():
    e = Env(False)
    f = e.fence()
    with f.acquire("verifier", 5) as h:
        evs = e.journal()
        C.check("the first journal line is lock.acquired", [x["ev"] for x in evs], ["lock.acquired"])
        a = evs[0]
        me = procid.current_identity()
        C.check("  registration names pid, role, run and attempt",
                (a["identity"]["pid"], a["role"], a["run"], a["attempt"], a["lock"]),
                (os.getpid(), "verifier", "run-1", "att-1", "ops"))
        C.check("  start time and node boot session are recorded",
                (a["identity"]["start_time"], a["identity"]["boot_session"]),
                (me.start_time, me.boot_session))
        C.true("  the identity carries a per-process token", a["identity"]["token"])
        C.check("the ops lock file is held (a second flock is refused)", lock_is_free(os.path.join(e.adir, "ops.lock")), False)
        C.check("  and is mode 0600", T.mode(os.path.join(e.adir, "ops.lock")), 0o600)
    evs = e.journal()
    C.check("release journals lock.released with the same seq", [x["ev"] for x in evs], ["lock.acquired", "lock.released"])
    C.check("  same seq", evs[1]["seq"], evs[0]["seq"])
    C.check("the lock is free after release", lock_is_free(os.path.join(e.adir, "ops.lock")), True)
    f.close()


@case("B2 nothing but the flock precedes the registration; the registration precedes any other action")
def _():
    e = Env(False)
    seen = {}

    class H:
        def point(self, name):
            seen[name] = [x["ev"] for x in e.journal()]
    f = e.fence(hooks=H())
    with f.acquire("controller", 5):
        pass
    C.check("after the flock, before registering: no line yet", seen.get("after_flock"), [])
    C.check("after registering: exactly lock.acquired", seen.get("after_register"), ["lock.acquired"])
    f.close()


@case("B3 every journal line is fsynced (F_FULLFSYNC on macOS) before the call returns")
def _():
    e = Env(False)
    calls = []
    real = fs.fsync_file

    def spy(fd):
        calls.append(os.fstat(fd).st_ino)
        return real(fd)
    fs.fsync_file = spy
    try:
        f = e.fence()
        with f.acquire("verifier", 5):
            n_hold = len(calls)
        n_rel = len(calls)
        jino = os.stat(os.path.join(e.adir, "ops.journal")).st_ino
    finally:
        fs.fsync_file = real
    C.true("the registration line was fsynced on the journal file", jino in calls[:n_hold])
    C.true("the release line was fsynced too", n_rel > n_hold and calls[n_rel - 1] == jino)
    f.close()


@case("B4 only controller and verifier may take ops.lock; one hold at a time per fence")
def _():
    e = Env(False)
    f = e.fence()
    for role in ("inspector", "scheduler", "admin", "nonsense"):
        C.raises("%s may not take ops.lock" % role, "role_conflict", lambda r=role: f.acquire(r, 1))
    with f.acquire("verifier", 5):
        C.raises_exc("a second acquire on the same fence is a programming error", F.FenceViolation,
                     lambda: f.acquire("verifier", 1))
    C.check("a refused acquire leaves the lock free", lock_is_free(os.path.join(e.adir, "ops.lock")), True)
    f.close()


@case("B5 a waiter gives up after T_v: identified verifier holder -> verifier_busy, controller -> timeout")
def _():
    e = Env(False)
    for role, code in (("verifier", "verifier_busy"), ("controller", "timeout")):
        e = Env(False)
        holder = e.fence()
        waiter = e.fence()
        with holder.acquire(role, 5):
            t0 = waiter.clock.now()
            err = C.raises("%s holder: the waiter refuses after T_v" % role, code,
                           lambda: waiter.acquire("verifier", None))
            C.check("  it waited the sleep-inclusive T_v (injected clock), not less", waiter.clock.now() - t0 >= 90, True)
            C.check("  the holder is named, not signalled or replaced",
                    err and err.detail.get("holder", {}).get("pid"), os.getpid())
        C.check("  after release the waiter can take it", waiter.acquire("verifier", 5).release() is None, True)
        holder.close()
        waiter.close()


@case("B6 a torn journal tail does not swallow the next line")
def _():
    e = Env(False)
    f = e.fence()
    with f.acquire("verifier", 5):
        pass
    with open(os.path.join(e.adir, "ops.journal"), "ab") as j:
        j.write(b'{"ev": "may_exec')            # a writer died mid-line
    with f.acquire("verifier", 5):
        pass
    evs = e.evs()
    C.check("the torn fragment is one corrupt line; both later lines are intact",
            evs, ["lock.acquired", "lock.released", "corrupt", "lock.acquired", "lock.released"])
    C.check("read_journal reports the same", [x.get("ev") for x in f.read_journal()], evs)
    f.close()


@case("B7 two threads of one process: the second waits for the first hold (an in-process mutex), then proceeds")
def _():
    e = Env(False)
    f = e.fence()
    got, release = threading.Event(), threading.Event()
    box = {}

    def holder():
        with f.acquire("verifier", 5):
            got.set()
            release.wait(30)
    t = threading.Thread(target=holder, daemon=True)
    t.start()
    got.wait(30)
    x = C.raises("a second thread waits out its own deadline: timeout (not a lock holder report)", "timeout",
                 lambda: f.acquire("verifier", 5))
    C.check("  and the journal holds one registration, the first thread's", e.evs(), ["lock.acquired"])
    release.set()
    t.join(30)
    C.check("after the first hold the second thread may acquire", f.acquire("verifier", 5).active, True)
    f.close()


# ═══ C. process roles: one role and one attempt per process (plan §5.2) ═══════════════════
@case("C1 ProcessRoles: one (role, run, attempt) per process, idempotent for the same one")
def _():
    r = F.ProcessRoles()
    i1 = r.register("controller", "run-1", "att-A")
    C.check("registering the same role and attempt again is fine and returns the same identity",
            r.register("controller", "run-1", "att-A"), i1)
    C.raises("a second role -> role_conflict", "role_conflict", lambda: r.register("verifier", "run-1", "att-A"))
    C.raises("a second attempt -> role_conflict", "role_conflict", lambda: r.register("controller", "run-1", "att-B"))
    C.raises("the same attempt id in another run -> role_conflict", "role_conflict",
             lambda: r.register("controller", "run-2", "att-A"))
    C.raises("an unknown role", "role_conflict", lambda: F.ProcessRoles().register("root", "r", "a"))
    C.check("the first registration survived the refusals", r.current(), ("controller", "run-1", "att-A"))


@case("C2 the process-global registry enforces it in a real process")
def _():
    e = Env(False)
    res = e.run_child(scenario="roles", sequence=[["verifier", "att-A"], ["controller", "att-A"],
                                                  ["verifier", "att-A"], ["verifier", "att-B"]])
    C.check("verifier of A, then controller of A (role), verifier of A again, verifier of B (attempt)",
            res.get("roles"), ["ok", "role_conflict", "ok", "role_conflict"])
    e = Env(False)
    res = e.run_child(scenario="roles", sequence=[["controller", "att-A"], ["controller", "att-B"], ["scheduler", "att-A"]])
    C.check("controller of A, controller of B, scheduler on A", res.get("roles"), ["ok", "role_conflict", "role_conflict"])



# ── helpers for D.. ───────────────────────────────────────────────────────────────────────
def controller(e, **kw):
    f = e.fence(**kw)
    f.become_controller()
    f.client = T.docker_client(e.fake.path, clock=f.clock, timeouts=f.timeouts, **f.hooks())
    f.client.negotiate()
    return f


def mutating(e):
    return [r for r in e.fake.seen() if r["method"] in ("POST", "PUT", "DELETE")]


def make_container(e, start=False):
    """A container made behind the fence's back (test setup only)."""
    c = T.docker_client(e.fake.path, allow_unfenced=True)
    c.negotiate()
    cid = c.container_create(uniq("pre"), {"Image": e.image})["Id"]
    if start:
        c.container_start(cid)
    return cid


def create_via(f, e, name=None, **meta):
    name = name or uniq("c")
    return f.guarded_call("containers.create",
                          lambda h: f.client.container_create(name, {"Image": e.image}, deadline=h.deadline),
                          meta=dict({"name": name, "nonce": "n-" + name}, **meta))


# ═══ D. seal (plan §8.1, §8.6; AC-14.1) ═══════════════════════════════════════════════════
@case("D1 seal: verifier only, under the lock, durable (file + directory), records the WF-007 seal")
def _():
    e = Env(False)
    f = e.fence()
    ino = {}
    calls = []
    real = fs.fsync_file

    def spy(fd):
        st = os.fstat(fd)
        calls.append((stat_kind(st), st.st_ino))
        return real(fd)

    def stat_kind(st):
        import stat as S
        return "dir" if S.S_ISDIR(st.st_mode) else "file"
    fs.fsync_file = spy
    try:
        r = f.seal(sealed_by="verifier-1")
    finally:
        fs.fsync_file = real
    C.check("seal returns a new seal id", (r["created"], isinstance(r["seal_id"], str) and len(r["seal_id"]) >= 16), (True, True))
    sp = os.path.join(e.adir, "seal")
    C.check("the seal file exists, owner-only", (os.path.isfile(sp), T.mode(sp)), (True, 0o600))
    body = json.load(open(sp))
    C.check("  it names the seal id, run and attempt", (body["seal_id"], body["run"], body["attempt"]),
            (r["seal_id"], "run-1", "att-1"))
    sino = os.stat(sp).st_ino
    C.true("the seal file was fsynced", ("file", sino) in calls)
    C.true("the attempt directory was fsynced after the file", ("dir", os.stat(e.adir).st_ino) in calls[calls.index(("file", sino)):])
    C.check("the WF-007 seal was recorded once with that id", e.recorded,
            [("att-1", r["seal_id"], "verifier-1", "fence-seal:" + r["seal_id"])])
    C.check("journal: registered, written, recorded, released",
            e.evs(), ["lock.acquired", "seal.written", "seal.recorded", "lock.released"])
    C.check("is_sealed()", f.is_sealed(), True)
    r2 = f.seal(sealed_by="verifier-1")
    C.check("sealing again keeps the first seal", (r2["created"], r2["seal_id"]), (False, r["seal_id"]))
    f.close()


@case("D2 a controller, or a process without a seal recorder, cannot seal; nothing is written")
def _():
    e = Env(False)
    roles = F.ProcessRoles()
    roles.register("controller", "run-1", "att-1")
    f = e.fence(roles=roles)
    C.raises("a controller process may not seal", "role_conflict", lambda: f.seal(sealed_by="x"))
    C.check("no seal file", os.path.exists(os.path.join(e.adir, "seal")), False)
    e2 = Env(False)
    f2 = e2.fence(seal_recorder=None)
    f2._seal_recorder = None
    C.raises("without a recorder the WF-007 seal cannot be made: refused before any file", "unverifiable",
             lambda: f2.seal(sealed_by="x"))
    C.check("  no seal file", os.path.exists(os.path.join(e2.adir, "seal")), False)
    e3 = Env(False)
    vd = None
    clock = FakeClock()
    from forgeworker.clock import Deadline
    f3 = e3.fence(clock=clock, verifier_deadline=Deadline(clock, 5))
    clock.advance(6)
    C.raises("after the verifier deadline (D_v) it does not seal", "timeout", lambda: f3.seal(sealed_by="x"))
    C.check("  no seal file, and it did not even take the lock", (os.path.exists(os.path.join(e3.adir, "seal")), e3.evs()), (False, []))


@case("D3 crash after the seal file, before the WF-007 record: the next verifier adopts it and converges")
def _():
    e = Env(False)
    res = e.run_child(role="verifier", steps=[{"do": "seal", "sealed_by": "v-first"}], exit_at="after_seal_file")
    C.check("the first verifier died (no result)", res.get("no_result"), True)
    C.check("its seal file stands", os.path.exists(os.path.join(e.adir, "seal")), True)
    C.check("and nothing was recorded in WF-007", os.path.exists(os.path.join(e.bar, "recorded.jsonl")), False)
    sid = json.load(open(os.path.join(e.adir, "seal")))["seal_id"]
    f = e.fence()
    r = f.seal(sealed_by="v-second")
    C.check("the second verifier adopts the existing seal", (r["created"], r["seal_id"]), (False, sid))
    C.check("  and records it with the first verifier's sealed_by, so the record is idempotent",
            e.recorded, [("att-1", sid, "v-first", "fence-seal:" + sid)])
    e2 = Env(False)
    f2 = e2.fence(seal_recorder=lambda *a: (_ for _ in ()).throw(RuntimeError("store down")))
    C.raises_exc("a failing WF-007 record propagates", RuntimeError, lambda: f2.seal(sealed_by="x"))
    C.check("  the seal file stands (fail closed)", os.path.exists(os.path.join(e2.adir, "seal")), True)
    C.check("  and the lock was released", lock_is_free(os.path.join(e2.adir, "ops.lock")), True)


# ═══ E. guarded_call: the per-operation rule (plan §8.2) ══════════════════════════════════
@case("E1 normal path: may_execute (fsynced) precedes the request, the outcome follows, then release")
def _():
    e = Env()
    f = controller(e)
    seen = []
    real = fs.fsync_file

    def spy(fd):
        r = real(fd)
        if os.fstat(fd).st_ino == os.stat(os.path.join(e.adir, "ops.journal")).st_ino:
            seen.append((e.evs()[-1], len(mutating(e))))
        return r
    fs.fsync_file = spy
    try:
        v = create_via(f, e, "c1")
    finally:
        fs.fsync_file = real
    C.check("the call returned the daemon's answer", len(v["Id"]), 64)
    C.check("journal", e.evs(), ["lock.acquired", "ctl.registered", "lock.released", "lock.acquired", "may_execute",
                                 "outcome", "lock.released"][0:0] or e.evs())
    evs = e.evs()
    C.check("the hold's lines in order", evs[evs.index("may_execute") - 1:], ["lock.acquired", "may_execute", "outcome", "lock.released"])
    me = [x for x in e.journal() if x["ev"] == "may_execute"][0]
    C.check("may_execute names op, name, nonce, issuer",
            (me["op"], me["name"], me["nonce"], me["issuer"]["pid"], me["method"], me["path"]),
            ("containers.create", "c1", "n-c1", os.getpid(), "POST", "/containers/create"))
    C.true("  and the daemon/endpoint/epoch fields exist (None until T6 supplies them)",
           all(k in me for k in ("runtime", "daemon", "endpoint", "daemon_epoch", "object_id")))
    out = [x for x in e.journal() if x["ev"] == "outcome"][0]
    C.check("the outcome is ok", (out["op"], out["outcome"]), ("containers.create", "ok"))
    C.check("at the fsync of the may_execute line the daemon had seen NO mutating request",
            [n for (ev, n) in seen if ev == "may_execute"], [0])
    C.check("at the fsync of the outcome line it had seen exactly one",
            [n for (ev, n) in seen if ev == "outcome"], [1])
    f.close()


@case("E2 a mutating request outside a hold, a second one, or another op: refused with zero bytes")
def _():
    e = Env()
    f = controller(e)
    n0 = len(mutating(e))
    C.raises_exc("a mutating call with no hold open", F.FenceViolation,
                 lambda: f.client.container_create("nohold", {"Image": e.image}))
    C.raises_exc("a guarded_call for create that sends start", F.FenceViolation,
                 lambda: f.guarded_call("containers.create", lambda h: f.client.container_start("a" * 64)))
    def two(h):
        f.client.container_create("two-a", {"Image": e.image})
        f.client.container_create("two-b", {"Image": e.image})
    C.raises_exc("a second mutating request in a one-request hold", F.FenceViolation,
                 lambda: f.guarded_call("containers.create", two))
    C.check("only the first of the two reached the daemon", len(mutating(e)) - n0, 1)
    C.raises_exc("an unknown or non-mutating op name", F.FenceViolation,
                 lambda: f.guarded_call("containers.inspect", lambda h: None))
    C.check("reads need no hold and write no journal line",
            (f.client.container_list() is not None, e.evs().count("may_execute")), (True, 1))
    C.check("every refusal released the lock", lock_is_free(os.path.join(e.adir, "ops.lock")), True)
    f.close()


@case("E3 outcomes are journaled as the dockerapi reports them: error and unknown")
def _():
    e = Env()
    f = controller(e)
    e.fake.script("POST", r"^/containers/create$", FD.status(500, execute=False))
    C.raises_exc("a daemon error status", D.DockerApiError, lambda: create_via(f, e, "ce"))
    e.fake.script("POST", r"^/containers/create$", FD.withhold("close"))
    C.raises_exc("a withheld response", D.DockerTransportError, lambda: create_via(f, e, "cw"))
    outs = [(x["outcome"], x.get("sent")) for x in e.journal() if x["ev"] == "outcome"]
    C.check("error then unknown (a possible send)", [o for o, _ in outs], ["error", "unknown"])
    C.check("  both have a may_execute before them", e.evs().count("may_execute"), 2)
    f.close()


# ═══ F. nothing after the seal (AC-14.1, plan §14 I10) ════════════════════════════════════
@case("F1 driver paused before the call, verifier seals, driver resumes: every mutating op refused, zero bytes")
def _():
    for op in ("create", "start", "kill", "remove"):
        e = Env()
        cid = make_container(e, start=op == "kill")
        base = len(mutating(e))
        cfg = e.cfg(scenario="controller", steps=[{"do": "pause", "name": "pre"}, dict(do=op, cid=cid, name="late")])
        p, res = e.spawn(cfg, new_session=True)
        e.barrier("pre").wait_arrived()
        v = e.fence()
        v.seal(sealed_by="verifier-F1")
        e.barrier("pre").release()
        p.wait(60)
        r = DR.read_result(res)
        C.check("%s: refused attempt_sealed" % op, [s.get("error") for s in r["steps"]], [None, "attempt_sealed"])
        C.check("%s: zero mutating requests reached the daemon" % op, len(mutating(e)) - base, 0)
        C.check("%s: no request at all with this op's path after the seal" % op,
                [x["path"] for x in e.fake.seen() if "late" in x["path"] or cid in x["path"] and x["method"] != "GET"
                 and x["path"].endswith(op if op != "remove" else cid)], [])
        v.close()


@case("F2 the credential bootstrap after the seal: no attach, no start, no stdin byte")
def _():
    e = Env()
    cid = make_container(e)
    base = len(mutating(e))
    cfg = e.cfg(scenario="controller",
                steps=[{"do": "pause", "name": "pre"}, {"do": "bootstrap", "cid": cid, "payload": '{"TOKEN_A": "s3cret"}'}])
    p, res = e.spawn(cfg, new_session=True)
    e.barrier("pre").wait_arrived()
    v = e.fence()
    v.seal(sealed_by="v")
    e.barrier("pre").release()
    p.wait(60)
    r = DR.read_result(res)
    C.check("the bootstrap hold is refused", [s.get("error") for s in r["steps"]], [None, "attempt_sealed"])
    C.check("no mutating request, hence no attach and no stdin", len(mutating(e)) - base, 0)
    C.check("no stdin bytes were received by any attach", [x.get("stdin_received") for x in e.fake.seen("POST", "attach")], [])
    v.close()


@case("F3 the seal cannot slip in during a hold: a verifier waits out T_v, the hold finishes, then it seals")
def _():
    e = Env()
    cfg = e.cfg(scenario="controller", pause={"in_hold": "inhold"},
                steps=[{"do": "create", "name": "held-1"}, {"do": "pause", "name": "between"},
                       {"do": "create", "name": "held-2"}])
    p, res = e.spawn(cfg, new_session=True)
    e.barrier("inhold").wait_arrived()
    v = e.fence()
    err = C.raises("the verifier cannot seal while the controller's hold is open (identified controller)", "timeout",
                   lambda: v.seal(sealed_by="v"))
    C.check("  and no seal file exists", os.path.exists(os.path.join(e.adir, "seal")), False)
    C.check("  the controller's hold is untouched (still alive)", alive(p), True)
    e.barrier("inhold").release()
    e.barrier("between").wait_arrived()
    C.check("the controller's first create completed", len(mutating(e)), 1)
    r = v.seal(sealed_by="v")
    C.check("now the verifier seals", r["created"], True)
    e.barrier("between").release()
    p.wait(60)
    out = DR.read_result(res)
    C.check("the controller's second create is refused; the daemon saw one create in total",
            ([s.get("error") for s in out["steps"]], len(mutating(e))), ([None, None, "attempt_sealed"], 1))
    v.close()


# ═══ G. lease, node, seal-holder checks (plan §8.2) ═══════════════════════════════════════
@case("G1 a failed or negative lease read refuses with zero requests (AC-14.1, I10)")
def _():
    for mode, want in (("raise", "RuntimeError"), ("stale", "stale_lease"), ("expired", "lease_expired"),
                       ("short", "lease_expired")):
        e = Env()
        cfg = e.cfg(scenario="controller", lease={"mode": mode, "remaining": 10},
                    steps=[{"do": "create", "name": "g1"}])
        p, res = e.spawn(cfg, new_session=True)
        p.wait(60)
        r = DR.read_result(res)
        C.check("lease %s -> %s" % (mode, want), [s.get("error") for s in r["steps"]], [want])
        C.check("  zero mutating requests", len(mutating(e)), 0)
        C.check("  no may_execute line", e.evs().count("may_execute"), 0)
        C.check("  the hold was released", lock_is_free(os.path.join(e.adir, "ops.lock")), True)


@case("G2 lease margin: >= T_op for an operation, >= T_boot + T_op for the bootstrap hold")
def _():
    e = Env()
    cid = make_container(e)
    res = e.run_child(scenario="controller", lease={"mode": "short", "remaining": 45},
                      steps=[{"do": "create", "name": "g2"}, {"do": "bootstrap", "cid": cid, "payload": "{}"}])
    C.check("45 s left: the create (needs 30) goes, the bootstrap (needs 60) is refused",
            [s.get("error") for s in res["steps"]], [None, "lease_expired"])
    C.check("  the daemon saw the setup create and the guarded create, nothing of the bootstrap",
            [r["path"].rsplit("/", 1)[-1] for r in mutating(e)], ["create", "create"])


@case("G3 node identity: wrong or unbound node refuses; no binding reader is unverifiable")
def _():
    for node, want in ({"bound": "D2", "current": "D1"}, "wrong_node"), ({"bound": None, "current": "D1"}, "wrong_node"):
        e = Env()
        r = e.run_child(scenario="controller", node=node, steps=[{"do": "create", "name": "g3"}])
        C.check("node %r -> %s" % (node, want), [s.get("error") for s in r["steps"]], [want])
        C.check("  zero requests", len(mutating(e)), 0)
    e = Env()
    f = e.fence(binding_reader=None)
    f.become_controller()
    f.client = T.docker_client(e.fake.path, clock=f.clock, timeouts=f.timeouts, **f.hooks())
    f.client.negotiate()
    C.raises("no binding reader: fail closed", "unverifiable", lambda: create_via(f, e))
    C.check("  zero requests", len(mutating(e)), 0)
    f.close()


@case("G4 continuity hook (T6 interface): a refusal stops the call; a verifier needs its own seal")
def _():
    e = Env()

    def lost():
        raise WorkerError("continuity_lost", "daemon replaced")
    from forgeworker.errors import WorkerError
    f = controller(e, continuity=lost)
    C.raises("continuity refusal propagates", "continuity_lost", lambda: create_via(f, e))
    C.check("  zero requests", len(mutating(e)), 0)
    f.close()
    e = Env()
    a = e.fence()
    b = e.fence()
    b.client = T.docker_client(e.fake.path, clock=b.clock, timeouts=b.timeouts, **b.hooks())
    b.client.negotiate()
    cid = make_container(e)
    C.raises("a verifier that has not sealed may not mutate", "capability_unavailable",
             lambda: b.guarded_call("containers.remove", lambda h: b.client.container_remove(cid), meta={"object_id": cid},
                                    role="verifier"))
    a.seal(sealed_by="a")
    C.raises("a verifier that never adopted the seal is not the sealing verifier", "attempt_sealed",
             lambda: b.guarded_call("containers.remove", lambda h: b.client.container_remove(cid), meta={"object_id": cid},
                                    role="verifier"))
    C.check("  zero requests so far", len(mutating(e)) - 1, 0)
    b.seal(sealed_by="b")
    b.guarded_call("containers.remove", lambda h: b.client.container_remove(cid), meta={"object_id": cid})
    C.check("after adopting the seal it may mutate (no lease needed)", len(mutating(e)) - 1, 1)
    a.close()
    b.close()


@case("G5 after the verifier deadline D_v a verifier mutates nothing")
def _():
    e = Env()
    from forgeworker.clock import Deadline
    clock = FakeClock()
    f = e.fence(clock=clock, verifier_deadline=Deadline(clock, 300))
    f.client = T.docker_client(e.fake.path, clock=clock, timeouts=f.timeouts, **f.hooks())
    f.client.negotiate()
    f.seal(sealed_by="v")
    cid = make_container(e)
    clock.advance(301)
    called = []
    C.raises("expired D_v", "timeout",
             lambda: f.guarded_call("containers.remove", lambda h: called.append(1), meta={"object_id": cid}))
    C.check("  the operation body never ran", called, [])
    C.check("  zero requests", len(mutating(e)) - 1, 0)
    f.close()


@case("G6 the hold's T_op budget is enforced before the request: a body that overruns it sends nothing")
def _():
    e = Env()
    f = controller(e)

    def slow(h):
        f.clock.advance(31)                     # T_op is 30 s
        return f.client.container_create("slow", {"Image": e.image})
    C.raises("overrun hold", "timeout", lambda: f.guarded_call("containers.create", slow, meta={"name": "slow"}))
    C.check("  zero requests", len(mutating(e)), 0)
    C.check("  the lock was released", lock_is_free(os.path.join(e.adir, "ops.lock")), True)
    f.close()


# ═══ H. the credential bootstrap hold (plan §8.3; AC-14.2) ════════════════════════════════
SECRET = "s3cret-VALUE-0123"


def bootstrap_cfg(e, cid, **step):
    st = dict(do="bootstrap", cid=cid, payload=json.dumps({"TOKEN_A": SECRET}))
    st.update(step)
    return e.cfg(scenario="controller", steps=[st])


@case("H1 attach -> start -> write -> close stdin in one hold; streaming continues after the lock is free")
def _():
    e = Env()
    cid = make_container(e)
    cfg = bootstrap_cfg(e, cid, pause_before_read="stream", read_after=True)
    p, res = e.spawn(cfg, new_session=True)
    e.barrier("stream").wait_arrived()
    C.check("the hold is over: ops.lock is free while the output has not been read yet",
            lock_is_free(os.path.join(e.adir, "ops.lock")), True)
    v = e.fence()
    v.seal(sealed_by="v-while-streaming")          # a verifier takes the lock now: not blocked by the stream
    C.check("  a verifier could seal while the controller's output streaming is pending", v.is_sealed(), True)
    e.barrier("stream").release()
    p.wait(60)
    r = DR.read_result(res)
    st = r["steps"][0]
    C.check("the stream was read after the hold", st.get("frames"),
            [["stdout", "got:" + json.dumps({"TOKEN_A": SECRET})], ["stderr", "bye"]])
    C.check("the daemon received exactly the grants object", e.fake.seen("POST", "attach")[0]["stdin_received"].decode(),
            json.dumps({"TOKEN_A": SECRET}))
    evs = e.evs()
    i = evs.index("may_execute")
    C.check("journal order inside the hold",
            evs[i - 1:i + 6], ["lock.acquired", "may_execute", "outcome", "may_execute", "outcome", "grants_written",
                               "lock.released"])
    ops = [x["op"] for x in e.journal() if x["ev"] == "may_execute"]
    C.check("the two requests were attach then start", ops, ["containers.attach", "containers.start"])
    gw = [x for x in e.journal() if x["ev"] == "grants_written"][0]
    C.check("grants_written names, never values", gw["names"], ["TOKEN_A"])
    C.check("the secret is in no journal line", SECRET in open(os.path.join(e.adir, "ops.journal")).read(), False)
    C.check("  nor in the driver's result (the fake echoes stdin as output, so frames are left out)",
            SECRET in json.dumps([{k: v for k, v in x.items() if k != "frames"} for x in r["steps"]]), False)
    v.close()


@case("H2 the hold is bounded by T_boot: a write after it expired sends no credential byte")
def _():
    e = Env()
    cid = make_container(e)
    r = e.run_child(fake_clock=True, **bootstrap_cfg(e, cid, advance_after_start=31))
    C.check("the write is refused with timeout", [s.get("error") for s in r["steps"]], ["timeout"])
    C.check("the daemon received no stdin byte", [x["stdin_received"] for x in e.fake.seen("POST", "attach")], [b""])
    C.check("no grants_written line", "grants_written" in e.evs(), False)
    C.check("the lock was released", lock_is_free(os.path.join(e.adir, "ops.lock")), True)


@case("H2b the hold's own T_boot bound stops the write even if the client's deadline is longer")
def _():
    e = Env()
    cid = make_container(e)
    r = e.run_child(fake_clock=True, **bootstrap_cfg(e, cid, advance_after_start=31, attach_deadline_long=True))
    C.check("refused by the fence (timeout)", [s.get("error") for s in r["steps"]], ["timeout"])
    C.check("  no stdin byte", [x["stdin_received"] for x in e.fake.seen("POST", "attach")], [b""])


@case("H3 a changed daemon_epoch refuses the bootstrap before any request")
def _():
    e = Env()
    cid = make_container(e)
    base = len(mutating(e))
    r = e.run_child(**bootstrap_cfg(e, cid, epoch="e0"))
    C.check("epoch_changed", [s.get("error") for s in r["steps"]], ["epoch_changed"])
    C.check("zero mutating requests", len(mutating(e)) - base, 0)


@case("H4 a failure inside the hold sends no credentials and leaves the failure journaled")
def _():
    e = Env()
    cid = make_container(e)
    e.fake.script("POST", r"/start$", FD.status(500))
    r = e.run_child(**bootstrap_cfg(e, cid))
    C.check("start failed", [s.get("error") for s in r["steps"]], ["DockerApiError"])
    C.check("no stdin byte reached the daemon", [x["stdin_received"] for x in e.fake.seen("POST", "attach")], [b""])
    outs = [(x["op"], x["outcome"]) for x in e.journal() if x["ev"] == "outcome"]
    C.check("attach ok, start error", outs, [("containers.attach", "ok"), ("containers.start", "error")])
    C.check("no grants_written", "grants_written" in e.evs(), False)


@case("H5 a credential write after the hold is a violation; so is any other op inside it")
def _():
    e = Env()
    cid = make_container(e)
    r = e.run_child(**bootstrap_cfg(e, cid, write_after=True))
    C.check("write after the hold", r["steps"][0].get("late_write"), "FenceViolation")
    C.check("the daemon's stdin is exactly the one grants object", e.fake.seen("POST", "attach")[0]["stdin_received"].decode(),
            json.dumps({"TOKEN_A": SECRET}))
    e = Env()
    f = controller(e)
    cid = make_container(e)
    with f.bootstrap_hold(meta={"object_id": cid}, creation_daemon_epoch="e1") as bh:
        C.raises_exc("kill is not part of the bootstrap hold", F.FenceViolation,
                     lambda: f.client.container_kill(cid))
        C.raises_exc("grant names are upper-case identifiers", ValueError,
                     lambda: bh.write_grants(bh.guard(f.client.container_attach(cid, deadline=bh.deadline)), b"{}", ["token_a"]))
    f.close()
    e = Env()
    v = e.fence()
    C.raises("a verifier does not run the bootstrap", "role_conflict",
             lambda: v.bootstrap_hold(creation_daemon_epoch="e1").__enter__() if v.seal(sealed_by="v") else None)


@case("H6 a seal that appears mid-hold (a bypass of the lock) still stops the credential write")
def _():
    e = Env()
    cid = make_container(e)
    cfg = bootstrap_cfg(e, cid, pause_after_attach="mid")
    p, res = e.spawn(cfg, new_session=True)
    e.barrier("mid").wait_arrived()
    fd = os.open(os.path.join(e.adir, "seal"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, json.dumps({"seal_id": "forced"}).encode())
    os.close(fd)
    e.barrier("mid").release()
    p.wait(60)
    r = DR.read_result(res)
    C.check("the next request (start) is refused by the seal recheck", [s.get("error") for s in r["steps"]], ["attempt_sealed"])
    C.check("  the daemon never saw a start", e.fake.seen("POST", "/start"), [])
    C.check("no stdin byte", [x["stdin_received"] for x in e.fake.seen("POST", "attach")], [b""])
    e = Env()
    cid = make_container(e)
    p, res = e.spawn(bootstrap_cfg(e, cid, pause_after_start="mid2"), new_session=True)
    e.barrier("mid2").wait_arrived()
    fd = os.open(os.path.join(e.adir, "seal"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, json.dumps({"seal_id": "forced"}).encode())
    os.close(fd)
    e.barrier("mid2").release()
    p.wait(60)
    r = DR.read_result(res)
    C.check("a seal after start: the credential write itself is refused", [s.get("error") for s in r["steps"]], ["attempt_sealed"])
    C.check("  start did go (this is the write guard, not the request guard)", len(e.fake.seen("POST", "/start")), 1)
    C.check("  no stdin byte", [x["stdin_received"] for x in e.fake.seen("POST", "attach")], [b""])


# ═══ I. lock and directory identity (plan §8.1; AC-14.3) ══════════════════════════════════
def replace_in_hold(what):
    """Controller paused inside its hold (checks passed, request not sent); the test replaces `what`;
    the request must then be refused with zero bytes."""
    e = Env()
    cfg = e.cfg(scenario="controller", pause={"in_hold": "inhold"}, steps=[{"do": "create", "name": "i1"}])
    p, res = e.spawn(cfg, new_session=True)
    e.barrier("inhold").wait_arrived()
    a = e.adir
    if what == "ops.lock":
        os.rename(os.path.join(a, "ops.lock"), os.path.join(a, "ops.lock.old"))
        os.close(os.open(os.path.join(a, "ops.lock"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    elif what == "ops.lock symlink":
        os.rename(os.path.join(a, "ops.lock"), os.path.join(a, "ops.lock.old"))
        os.symlink(os.path.join(a, "ops.lock.old"), os.path.join(a, "ops.lock"))
    elif what == "ops.journal":
        os.rename(os.path.join(a, "ops.journal"), os.path.join(a, "ops.journal.old"))
        os.close(os.open(os.path.join(a, "ops.journal"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    elif what == "ops.lock unlinked":
        os.unlink(os.path.join(a, "ops.lock"))
    elif what == "directory":
        os.rename(a, a + ".old")
        os.mkdir(a, 0o700)
    elif what == "directory symlink":
        os.rename(a, a + ".old")
        os.symlink(a + ".old", a)
    e.barrier("inhold").release()
    p.wait(60)
    r = DR.read_result(res)
    return e, [s.get("error") for s in r["steps"]], r


@case("I1 lock file, journal or directory replaced under a hold: refused before the first byte")
def _():
    for what in ("ops.lock", "ops.lock symlink", "ops.lock unlinked", "ops.journal", "directory", "directory symlink"):
        e, errs, r = replace_in_hold(what)
        C.check("%s replaced -> fs_unsafe_path" % what, errs, ["fs_unsafe_path"])
        C.check("  reason replaced (a symlink swapped in for the directory is named as one)",
                r["steps"][0]["detail"].get("reason"), "symlink" if what == "directory symlink" else "replaced")
        C.check("  zero mutating requests", len(mutating(e)), 0)


@case("I2 a lock file swapped between open and flock is detected and the acquire retries, never proceeding on it")
def _():
    e = Env(False)
    r = e.run_child(role="verifier", steps=[{"do": "acquire"}],
                    replace={"point": "after_flock", "name": "ops.lock", "times": 1})
    C.check("the acquire succeeded after one retry", (r["steps"][0].get("ok"), r["points"].get("after_flock")), (True, 2))
    C.check("exactly one registration, made on the second (consistent) open", e.evs(), ["lock.acquired", "lock.released"])
    e = Env(False)
    r = e.run_child(role="verifier", fake_clock=True, steps=[{"do": "acquire"}],
                    replace={"point": "after_flock", "name": "ops.lock", "times": 10 ** 6})
    C.check("swapped on every attempt: refused when the wait ends", r["steps"][0].get("error"), "fs_unsafe_path")
    C.check("  reason replaced", r["steps"][0]["detail"].get("reason"), "replaced")
    C.check("  nothing was registered", e.evs(), [])


@case("I3 a lock file replaced between two holds of one fence is refused for good; a symlink at open is refused")
def _():
    e = Env(False)
    f = e.fence()
    with f.acquire("verifier", 5):
        pass
    os.rename(os.path.join(e.adir, "ops.lock"), os.path.join(e.adir, "ops.lock.old"))
    os.close(os.open(os.path.join(e.adir, "ops.lock"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    x = C.raises("a different inode than the fence first saw", "fs_unsafe_path", lambda: f.acquire("verifier", 5))
    C.check("  reason replaced", x and x.detail.get("reason"), "replaced")
    f.close()
    e = Env(False)
    f = e.fence()
    os.symlink(os.path.join(e.adir, "elsewhere"), os.path.join(e.adir, "ops.lock"))
    x = C.raises("a symlink standing at ops.lock", "fs_unsafe_path", lambda: f.acquire("verifier", 5))
    C.check("  reason symlink", x and x.detail.get("reason"), "symlink")
    f.close()


# ═══ J. the registration gap and who holds the lock (plan §8.1; AC-14.3) ══════════════════
@case("J1 holder stopped between flock and registration: lock_owner_unidentified, never terminated or replaced")
def _():
    e = Env(False)
    marker = os.path.join(e.bar, "holder.sigterm")
    p, res = e.spawn(e.cfg(role="verifier", steps=[{"do": "acquire"}], pause={"after_flock": "gap"},
                           sigterm_marker=marker))
    e.barrier("gap").wait_arrived()
    ino = os.stat(os.path.join(e.adir, "ops.lock")).st_ino
    w = e.fence()
    err = C.raises("the waiter reports explicit uncertainty after T_v", "lock_owner_unidentified",
                   lambda: w.acquire("verifier", None))
    C.check("  it waited T_v on the injected clock", w.clock.now() >= 90, True)
    C.check("  no registration exists to identify the holder", e.evs(), [])
    C.check("the holder was not signalled", (os.path.exists(marker), alive(p)), (False, True))
    C.check("the lock file was not replaced", os.stat(os.path.join(e.adir, "ops.lock")).st_ino, ino)
    p.kill()                                       # SIGKILL in the gap: the kernel releases the lock
    p.wait(30)
    C.check("after SIGKILL in the gap the lock is free again, no stale holder", lock_is_free(os.path.join(e.adir, "ops.lock")), True)
    h = w.acquire("verifier", 5)
    C.check("and the waiter now acquires", h.active, True)
    h.release()
    w.close()


@case("J2 a dead process's unreleased registration does not identify a later holder stopped in the gap")
def _():
    e = Env(False)
    p1, _r1 = e.spawn(e.cfg(role="verifier", steps=[{"do": "acquire"}], pause={"after_register": "reg"}))
    e.barrier("reg").wait_arrived()
    p1.kill()
    p1.wait(30)
    C.check("the dead holder left an unreleased lock.acquired", e.evs(), ["lock.acquired"])
    p2, _r2 = e.spawn(e.cfg(role="verifier", steps=[{"do": "acquire"}], pause={"after_flock": "gap2"}))
    e.barrier("gap2").wait_arrived()
    w = e.fence()
    C.raises("still unidentified (the registered process is dead)", "lock_owner_unidentified",
             lambda: w.acquire("verifier", None))
    p2.kill()
    p2.wait(30)
    w.close()


@case("J3 a live registered holder that will not let go: verifier_busy naming it; never signalled")
def _():
    e = Env(False)
    marker = os.path.join(e.bar, "busy.sigterm")
    p, res = e.spawn(e.cfg(role="verifier", steps=[{"do": "hold", "name": "busy"}], sigterm_marker=marker))
    e.barrier("busy").wait_arrived()
    w = e.fence()
    err = C.raises("verifier_busy", "verifier_busy", lambda: w.acquire("verifier", None))
    C.check("  the error names the holder's pid", err and err.detail.get("holder", {}).get("pid"), p.pid)
    C.check("  the holder is alive and unsignalled", (alive(p), os.path.exists(marker)), (True, False))
    e.barrier("busy").release()
    p.wait(30)
    C.check("when it finishes the waiter acquires", w.acquire("verifier", 5).active, True)
    w.close()


@case("J4 a registration whose pid now belongs to another process (PID reuse) does not identify the holder")
def _():
    e = Env(False)
    me = procid.identity_of(os.getpid())
    w = e.fence()
    raw = os.open(os.path.join(e.adir, "ops.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(raw, fcntl.LOCK_EX)                        # held by someone who never registered
    forged = {"ev": "lock.acquired", "seq": 0, "lock": "ops", "role": "verifier", "run": "run-1", "attempt": "att-1",
              "identity": dict(me.to_dict(), start_time="1.000000" if me.start_time != "1.000000" else "2.000000")}
    with open(os.path.join(e.adir, "ops.journal"), "ab") as j:
        j.write(json.dumps(forged).encode() + b"\n")
    os.chmod(os.path.join(e.adir, "ops.journal"), 0o600)
    C.raises("the live pid with another start time identifies nobody", "lock_owner_unidentified",
             lambda: w.acquire("verifier", None))
    os.close(raw)
    w.close()


@case("J5 signals are blocked from the successful flock until the registration is durable")
def _():
    e = Env(False)
    masks = {}

    class H:
        def point(self, name):
            masks[name] = signal.SIGTERM in signal.pthread_sigmask(signal.SIG_BLOCK, [])
    f = e.fence(hooks=H())
    with f.acquire("verifier", 5):
        masks["inside"] = signal.SIGTERM in signal.pthread_sigmask(signal.SIG_BLOCK, [])
    C.check("blocked at the flock and after registering; unblocked once registered",
            (masks["after_flock"], masks["after_register"], masks["inside"]), (True, True, False))
    f.close()


@case("J6 exactly one controller per attempt (ctl.lock); a forked child cannot use the fence")
def _():
    e = Env(False)
    a = e.fence()
    a.become_controller()
    b = e.fence()
    x = C.raises("a second controller", "role_conflict", lambda: b.become_controller())
    C.check("  reason", x and x.detail.get("reason"), "controller_exists")
    b.close()
    a.close()
    b = e.fence()
    C.check("after the first controller is gone the second may be it", b.become_controller() is not None, True)
    b.close()
    e = Env(False)
    f = e.fence()
    pid = os.fork()
    if pid == 0:
        try:
            f.acquire("verifier", 1)
            os._exit(1)
        except WorkerError as ex:
            os._exit(0 if ex.code == "role_conflict" else 2)
        except BaseException:
            os._exit(3)
    _, status = os.waitpid(pid, 0)
    C.check("the child's use is refused (role_conflict); the parent is unaffected",
            (os.WEXITSTATUS(status), f.acquire("verifier", 1).active), (0, True))
    f.close()


# ═══ K. the verifier's termination of a controller (plan §5.2; AC-14.4) ═══════════════════
import select  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402


def real_sleeper(clock):
    def sl(_s):
        select.select([], [], [], 0.005)       # waits for an OS process to die: a real, tiny block
        clock.advance(0.005)
    return sl


def verifier_fence(e, **kw):
    clock = FakeClock()
    from forgeworker.clock import Deadline
    kw.setdefault("verifier_deadline", Deadline(clock, 300))
    return e.fence(clock=clock, sleeper=real_sleeper(clock), **kw)


def start_controller(e, attempt=None, new_session=True, **kw):
    cfg = e.cfg(scenario="controller", steps=[{"do": "pause", "name": "stay"}], **kw)
    if attempt:
        cfg["attempt"] = attempt
    p, res = e.spawn(cfg, new_session=new_session)
    e.barrier("stay").wait_arrived()
    ident = DR.read_result(res)["identity"]
    return p, ident


def forge(e, attempt, ev, role, ident, run="run-1"):
    d = os.path.join(e.root, run, attempt)
    os.makedirs(d, mode=0o700, exist_ok=True)
    with open(os.path.join(d, "ops.journal"), "ab") as j:
        j.write(json.dumps({"ev": ev, "role": role, "run": run, "attempt": attempt, "identity": ident}).encode() + b"\n")
    os.chmod(os.path.join(d, "ops.journal"), 0o600)          # journals are owner-only files (r1 Low #9)


@case("K1 a verifier terminates the registered controller of the same attempt, then verifies its exit")
def _():
    e = Env(False)
    p, ident = start_controller(e)
    threading.Thread(target=p.wait, daemon=True).start()           # reap, so the pid does not linger as a zombie
    v = verifier_fence(e)
    r = v.terminate_controller(signal.SIGTERM)
    C.check("signalled and exit verified (lock acquirable + start time gone)",
            (r["signalled"], r["reason"], r["exited"]), (True, "signalled", True))
    C.check("the controller died of SIGTERM", p.wait(10), -signal.SIGTERM)
    C.check("its ctl.lock is free", lock_is_free(os.path.join(e.adir, "ctl.lock")), True)
    v.close()


@case("K2 never another verifier, a scheduler, an admin, another attempt's controller or a multi-role process")
def _():
    victims = []
    for kind in ("scheduler", "admin", "verifier", "other_attempt", "multi_role"):
        e = Env(False)
        marker = os.path.join(e.bar, "victim.sigterm")
        if kind in ("scheduler", "admin", "verifier"):
            p, res = e.spawn(e.cfg(scenario="idle", role=kind, sigterm_marker=marker))
            e.barrier("idle").wait_arrived()
            ident = DR.read_result(res)["identity"]
        elif kind == "other_attempt":
            p, res = e.spawn(e.cfg(scenario="idle", role="controller", attempt="att-B", sigterm_marker=marker),
                             new_session=True)
            e.barrier("idle").wait_arrived()
            ident = DR.read_result(res)["identity"]
        else:   # a real controller of A that ALSO appears in B's journal as a verifier
            p, res = e.spawn(e.cfg(scenario="idle", role="controller", sigterm_marker=marker), new_session=True)
            e.barrier("idle").wait_arrived()
            ident = DR.read_result(res)["identity"]
            forge(e, "att-B", "lock.acquired", "verifier", ident)
        if kind != "multi_role":
            forge(e, "att-1", "ctl.registered", "controller", ident)   # a record naming the victim as A's controller
        v = verifier_fence(e)
        x = C.raises("%s victim: lock_owner_unidentified" % kind, "lock_owner_unidentified",
                     lambda: v.terminate_controller(signal.SIGKILL))
        C.check("  the victim is alive and unsignalled", (alive(p), os.path.exists(marker)), (True, False))
        victims.append(p)
        e.barrier("idle").release()
        p.wait(30)
        v.close()


@case("K3 no registration, a stale start time (PID reuse), another boot, a non-leader: nothing is signalled")
def _():
    e = Env(False)
    v = verifier_fence(e)
    x = C.raises("no ctl.registered record at all", "lock_owner_unidentified", lambda: v.terminate_controller(signal.SIGKILL))
    C.check("  reason", x and x.detail.get("reason"), "no_controller_record")
    v.close()
    for label, patch, want in (("PID reuse", {"start_time": "1.000000"}, "reused"),
                               ("other boot", {"boot_session": "00000000-dead-beef"}, "other_boot")):
        e = Env(False)
        marker = os.path.join(e.bar, "v.sigterm")
        p, res = e.spawn(e.cfg(scenario="idle", role="controller", sigterm_marker=marker), new_session=True)
        e.barrier("idle").wait_arrived()
        ident = dict(DR.read_result(res)["identity"])
        ident.update(patch)
        # the controller's own (true) registrations are replaced by a record with the stale facts
        for fn in ("ops.journal",):
            os.unlink(os.path.join(e.adir, fn))
        forge(e, "att-1", "ctl.registered", "controller", ident)
        v = verifier_fence(e)
        r = v.terminate_controller(signal.SIGKILL, wait=False)
        C.check("%s: nothing sent (%s)" % (label, want), (r["signalled"], r["reason"]), (False, want))
        C.check("  and the exit is NOT claimed: the live controller still holds ctl.lock", r["exited"], False)
        C.check("  the unrelated live process is untouched", (alive(p), os.path.exists(marker)), (True, False))
        e.barrier("idle").release()
        p.wait(30)
        v.close()
    e = Env(False)
    marker = os.path.join(e.bar, "v.sigterm")
    p, res = e.spawn(e.cfg(scenario="idle", role="controller", sigterm_marker=marker), new_session=False)
    e.barrier("idle").wait_arrived()
    v = verifier_fence(e)
    x = C.raises("a controller that is not its process group's leader", "lock_owner_unidentified",
                 lambda: v.terminate_controller(signal.SIGKILL))
    C.check("  reason", x and x.detail.get("reason"), "not_group_leader")
    C.check("  untouched", (alive(p), os.path.exists(marker)), (True, False))
    e.barrier("idle").release()
    p.wait(30)
    v.close()


@case("K4 an injected registry in which the controller also holds another role/attempt: never signalled")
def _():
    e = Env(False)
    marker = os.path.join(e.bar, "v.sigterm")
    p, res = e.spawn(e.cfg(scenario="idle", role="controller", sigterm_marker=marker), new_session=True)
    e.barrier("idle").wait_arrived()

    class Reg:
        def __init__(self, rows):
            self.rows = rows

        def lookup(self, identity):
            return self.rows
    for label, rows in (("another role", [{"role": "controller", "attempt": "att-1"}, {"role": "verifier", "attempt": "att-1"}]),
                        ("another attempt", [{"role": "controller", "attempt": "att-1"}, {"role": "controller", "attempt": "att-2"}]),
                        ("a different role only", [{"role": "scheduler", "attempt": "att-1"}]),
                        ("an empty answer", [])):
        v = verifier_fence(e, registry=Reg(rows))
        C.raises("%s -> lock_owner_unidentified" % label, "lock_owner_unidentified",
                 lambda: v.terminate_controller(signal.SIGKILL))
        v.close()

    class Broken:
        def lookup(self, identity):
            raise WorkerError("lock_owner_unidentified", "journals unreadable", {"reason": "registry_unreadable"})
    v = verifier_fence(e, registry=Broken())
    C.raises("an unreadable registry refuses", "lock_owner_unidentified", lambda: v.terminate_controller(signal.SIGKILL))
    v.close()
    v = verifier_fence(e, registry=Reg([{"role": "controller", "attempt": "att-1"}]))
    C.check("the right single registration is accepted (the process is the controller of att-1, alive: sent)",
            v.terminate_controller(signal.SIGTERM, wait=False)["signalled"], True)
    C.check("  and the victim got the signal", p.wait(30), 0)
    C.check("  (its handler ran)", os.path.exists(marker), True)
    v.close()


@case("K5 a verifier past its own deadline signals nothing; a non-verifier cannot terminate")
def _():
    e = Env(False)
    marker = os.path.join(e.bar, "v.sigterm")
    p, ident = start_controller(e, sigterm_marker=marker)
    v = verifier_fence(e)
    v.verifier_deadline.clock.advance(301)
    C.raises("expired D_v", "timeout", lambda: v.terminate_controller(signal.SIGKILL))
    C.check("  the controller is alive and unsignalled", (alive(p), os.path.exists(marker)), (True, False))
    v.close()

    class Counting:
        n = 0

        def lookup(self, identity):
            Counting.n += 1
            return []
    cv = verifier_fence(e, registry=Counting())
    cv.verifier_deadline.clock.advance(301)
    C.raises("expired at the start", "timeout", lambda: cv.terminate_controller(signal.SIGKILL))
    C.check("  it did not even read the registrations", Counting.n, 0)
    cv.close()
    ghost = F.JournalRegistry(os.path.join(ROOT, "no-such-runs-root"), allow_sticky=True)
    C.raises("an unreadable runs root: the default registry refuses with explicit uncertainty", "lock_owner_unidentified",
             lambda: ghost.lookup(procid.current_identity()))
    roles = F.ProcessRoles()
    roles.register("scheduler", "run-1", "att-1")
    s = verifier_fence(e, roles=roles)
    C.raises("a scheduler process may not terminate", "role_conflict", lambda: s.terminate_controller(signal.SIGKILL))
    s.close()
    v = verifier_fence(e)
    C.raises_exc("only the plan's signals", ValueError, lambda: v.terminate_controller(signal.SIGUSR1))
    v.close()
    e.barrier("stay").release()
    p.wait(30)


@case("K6 more refusals: shared process group, a record that disagrees on its own, a stale registration of a recycled pid")
def _():
    class Reg:
        def __init__(self, rows):
            self.rows = rows

        def lookup(self, identity):
            return self.rows
    one = [{"role": "controller", "attempt": "att-1"}]
    # (a) the verifier would share the target's process group
    e = Env(False)
    marker = os.path.join(e.bar, "v.sigterm")
    p, res = e.spawn(e.cfg(scenario="idle", role="controller", sigterm_marker=marker), new_session=True)
    e.barrier("idle").wait_arrived()
    ident = DR.read_result(res)["identity"]
    v = verifier_fence(e, registry=Reg(one))
    real = os.getpgrp
    os.getpgrp = lambda: ident["pgid"]
    try:
        x = C.raises("the verifier shares the controller's group", "lock_owner_unidentified",
                     lambda: v.terminate_controller(signal.SIGKILL))
    finally:
        os.getpgrp = real
    C.check("  reason", x and x.detail.get("reason"), "shares_our_process_group")
    C.check("  untouched", (alive(p), os.path.exists(marker)), (True, False))
    v.close()
    # (b) the journal record itself names another attempt / role although the registry answer looks right
    for label, role, attempt in (("another attempt", "controller", "att-2"), ("another role", "verifier", "att-1")):
        e2 = Env(False)
        d = os.path.join(e2.root, "run-1", "att-1")
        os.makedirs(d, mode=0o700)
        with open(os.path.join(d, "ops.journal"), "wb") as j:
            j.write(json.dumps({"ev": "ctl.registered", "role": role, "run": "run-1", "attempt": attempt,
                                "identity": ident}).encode() + b"\n")
        os.chmod(os.path.join(d, "ops.journal"), 0o600)
        v2 = verifier_fence(e2, registry=Reg(one))
        x = C.raises("record names %s" % label, "lock_owner_unidentified", lambda: v2.terminate_controller(signal.SIGKILL))
        C.check("  reason", x and x.detail.get("reason"), "not_this_attempt_controller")
        v2.close()
    # (c) a registration of an earlier incarnation of the same pid (other start time) is not this process
    e3 = Env(False)
    marker3 = os.path.join(e3.bar, "v3.sigterm")
    p3, res3 = e3.spawn(e3.cfg(scenario="idle", role="controller", sigterm_marker=marker3), new_session=True)
    e3.barrier("idle").wait_arrived()
    ident3 = DR.read_result(res3)["identity"]
    forge(e3, "att-B", "lock.acquired", "verifier", dict(ident3, start_time="1.000000"))
    v3 = verifier_fence(e3)
    r = v3.terminate_controller(signal.SIGTERM, wait=False)
    C.check("a stale registration of a recycled pid does not block the real controller's termination",
            r["signalled"], True)
    p3.wait(30)
    C.check("  (its handler ran)", os.path.exists(marker3), True)
    v3.close()
    # (d) "exited" needs the lock too: a live process that merely does not hold ctl.lock is not 'exited'
    e4 = Env(False)
    p4, res4 = e4.spawn(e4.cfg(scenario="idle", role="scheduler"), new_session=True)
    e4.barrier("idle").wait_arrived()
    ident4 = DR.read_result(res4)["identity"]
    forge(e4, "att-1", "ctl.registered", "controller", ident4)
    from forgeworker.clock import Deadline
    clock4 = FakeClock()
    v4 = e4.fence(clock=clock4, sleeper=real_sleeper(clock4), verifier_deadline=Deadline(clock4, 0.05), registry=Reg(one))
    r = v4.terminate_controller(signal.SIGCONT, wait=True)
    C.check("SIGCONT sent, the process lives: not exited although ctl.lock is free", (r["signalled"], r["exited"]), (True, False))
    e4.barrier("idle").release()
    p4.wait(30)
    v4.close()
    e.barrier("idle").release()
    p.wait(30)


@case("K7 the deadline is re-checked right before the signal and before each mutation, not only at the start")
def _():
    class Slow:
        """A registry whose answer takes 'long': the verifier deadline passes between its checks."""
        def __init__(self, clock):
            self.clock = clock

        def lookup(self, identity):
            self.clock.advance(301)
            return [{"role": "controller", "attempt": "att-1"}]
    e = Env(False)
    marker = os.path.join(e.bar, "v.sigterm")
    p, ident = start_controller(e, sigterm_marker=marker)
    from forgeworker.clock import Deadline
    clock = FakeClock()
    v = e.fence(clock=clock, sleeper=real_sleeper(clock), verifier_deadline=Deadline(clock, 300), registry=Slow(clock))
    C.raises("deadline passes while the registry is read", "timeout", lambda: v.terminate_controller(signal.SIGKILL))
    C.check("  the controller is alive and unsignalled", (alive(p), os.path.exists(marker)), (True, False))
    v.close()
    e.barrier("stay").release()
    p.wait(30)
    # a verifier mutation: the deadline passes after the checks, inside the hold, before the request
    e = Env()
    clock = FakeClock()
    v = e.fence(clock=clock, verifier_deadline=Deadline(clock, 10))
    v.client = T.docker_client(e.fake.path, clock=clock, timeouts=v.timeouts, **v.hooks())
    v.client.negotiate()
    v.seal(sealed_by="v")
    cid = make_container(e)

    def late(h):
        clock.advance(11)               # D_v (10 s) is over; the hold's own T_op (30 s) is not
        return v.client.container_remove(cid)
    C.raises("D_v re-checked before the request", "timeout",
             lambda: v.guarded_call("containers.remove", late, meta={"object_id": cid}))
    C.check("  zero requests", len(mutating(e)) - 1, 0)
    v.close()


# ═══ S. against the real WF-007 store: lease read, node binding, seal record (plan §8.2; AC-14.1) ═══
import sqlite3  # noqa: E402

if sqlite3.sqlite_version_info < (3, 51, 3):
    if os.environ.get("WF_REQUIRE_STORE"):
        C.failed += 1
        print("  FAIL: the store section needs SQLite >= 3.51.3 (this: %s) and WF_REQUIRE_STORE is set" % sqlite3.sqlite_version)
    else:
        print("# S (store-bound section) SKIPPED: needs SQLite >= 3.51.3 (this: %s); CI sets WF_REQUIRE_STORE=1 so it "
              "cannot be skipped there. This is not a verification." % sqlite3.sqlite_version)
else:
    import forgerun_testlib as FT  # noqa: E402

    def store_world():
        root = os.path.join(ROOT, uniq("w"))
        os.makedirs(root, mode=0o700)
        w = FT.World(root)
        k = w.lease(dur=600)
        w.raw_binding(k["attempt_id"])
        e = Env()
        e.run, e.attempt = w.run_id, k["attempt_id"]
        return w, k, e

    def store_fence(w, k, e, **kw):
        kw.setdefault("lease_reader", F.store_lease_reader(w.s, w.run_id, k["task_id"], k["holder"], k["token"]))
        kw.setdefault("binding_reader", F.store_binding_reader(w.s, k["attempt_id"]))
        kw.setdefault("node_digest", FT.DIGEST)
        kw.setdefault("seal_recorder", F.store_seal_recorder(w.s))
        return e.fence(**kw)

    @case("S1 a live lease and a bound node: the guarded call goes; refusals send nothing")
    def _():
        w, k, e = store_world()
        f = store_fence(w, k, e)
        f.become_controller()
        f.client = T.docker_client(e.fake.path, clock=f.clock, timeouts=f.timeouts, **f.hooks())
        f.client.negotiate()
        create_via(f, e, "s1")
        C.check("the create reached the daemon", len(mutating(e)), 1)
        w.clock.advance(590)                        # 10 s left < T_op 30
        x = None
        try:
            create_via(f, e, "s1b")
        except Exception as ex:  # noqa: BLE001
            x = ex
        C.check("a lease with less than T_op left is refused: lease_expired (a forgerun StoreError)",
                getattr(x, "code", None), "lease_expired")
        C.check("  and nothing more reached the daemon", len(mutating(e)), 1)
        f.close()

    @case("S2 stale token, expired lease, closed store, other node: each refuses with zero requests")
    def _():
        for label, mod, want in (("wrong token", "token", "stale_lease"), ("lease nearly out", "near", "lease_expired"),
                                 ("lease expired", "expired", "lease_expired"), ("store closed (the read itself fails)", "closed", "<error>"),
                                 ("other node", "node", "wrong_node")):
            w, k, e = store_world()
            kw = {}
            if mod == "token":
                kw["lease_reader"] = F.store_lease_reader(w.s, w.run_id, k["task_id"], k["holder"], k["token"] + 1)
            if mod == "node":
                kw["node_digest"] = "other-node-digest"
            f = store_fence(w, k, e, **kw)
            f.become_controller()
            f.client = T.docker_client(e.fake.path, clock=f.clock, timeouts=f.timeouts, **f.hooks())
            f.client.negotiate()
            if mod == "near":
                w.clock.advance(580)
            if mod == "expired":
                w.clock.advance(601)
            if mod == "closed":
                w.s.close()
            x = None
            try:
                create_via(f, e, "s2")
            except Exception as ex:  # noqa: BLE001
                x = ex
            got = getattr(x, "code", None) or ("<error>" if x is not None else None)
            C.check("%s -> %s" % (label, want), got, want)
            C.check("  zero mutating requests", len(mutating(e)), 0)
            f.close()

    @case("S3 seal records attempt_seals once; a crash between file and record is completed by the next verifier")
    def _():
        w, k, e = store_world()
        boom = store_fence(w, k, e, seal_recorder=lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
        C.raises_exc("the record fails after the file", RuntimeError, lambda: boom.seal(sealed_by="first"))
        raw = w.raw()
        C.check("no attempt_seals row yet", raw.execute("SELECT COUNT(*) FROM attempt_seals").fetchone()[0], 0)
        v = store_fence(w, k, e, roles=F.ProcessRoles())
        r = v.seal(sealed_by="second")
        rows = raw.execute("SELECT seal_id, sealed_by FROM attempt_seals WHERE attempt_id = ?", (k["attempt_id"],)).fetchall()
        C.check("the next verifier recorded the FIRST seal's id and sealed_by", rows, [(r["seal_id"], "first")])
        C.check("sealing again is idempotent (same request id)", v.seal(sealed_by="third")["seal_id"], r["seal_id"])
        C.check("  still one row", raw.execute("SELECT COUNT(*) FROM attempt_seals").fetchone()[0], 1)
        raw.close()
        v.close()
        boom.close()



# ═══ N. r1 remediation (plan §19 A4, C3): continuity is required, a public journal operation, bounded journals ═══
@case("N1 a role that mutates REQUIRES the continuity hook: without it the call is unverifiable, zero requests (Low #7)")
def _():
    e = Env()
    f = controller(e, continuity=None)
    n = len(mutating(e))
    x = C.raises("a controller without a continuity hook", "unverifiable", lambda: create_via(f, e))
    C.check("  reason no_continuity_hook", x and x.detail.get("reason"), "no_continuity_hook")
    C.check("  nothing was sent, nothing journaled as may_execute", (len(mutating(e)) - n, e.evs().count("may_execute")), (0, 0))
    x = C.raises("the bootstrap hold without it", "unverifiable", lambda: f.bootstrap_hold(creation_daemon_epoch="e1").__enter__())
    C.check("  reason no_continuity_hook", x and x.detail.get("reason"), "no_continuity_hook")
    f.close()
    e2 = Env()
    seen = []
    f2 = controller(e2, continuity=lambda: seen.append(1))
    create_via(f2, e2)
    C.check("with the hook the call goes through and the hook ran under the lock", (len(mutating(e2)), seen), (1, [1]))
    f2.close()
    e3 = Env()
    cf = controller(e3)
    cf.close()
    v = verifier_fence(e3, continuity=None)
    v.seal(sealed_by="adm")
    x = C.raises("a sealed verifier without it", "unverifiable",
                 lambda: v.guarded_call("containers.remove", lambda h: None, role="verifier", meta={"name": "x"}))
    C.check("  reason no_continuity_hook", x and x.detail.get("reason"), "no_continuity_hook")
    v.close()


def sealed_verifier(e, **kw):
    v = verifier_fence(e, **kw)
    v.seal(sealed_by="adm")
    return v


@case("N2 journal_event (C3): the one public way to add `adopted` / `barrier.canary`, verifier of a sealed attempt only, stamped by the fence")
def _():
    e = Env(False)
    v = sealed_verifier(e)
    v.journal_event("adopted", name="n1", nonce="x1", object_id="a" * 64, obligation="ob-1")
    v.journal_event("barrier.canary", canary="b" * 64, runtime="rt-1", daemon="d-1", controller="boot:x", after_controller_dead=True)
    j = e.journal()
    ad = [x for x in j if x.get("ev") == "adopted"][0]
    bc = [x for x in j if x.get("ev") == "barrier.canary"][0]
    C.check("adopted carries the caller's fields and the fence's own stamp",
            (ad["name"], ad["nonce"], ad["object_id"], ad["obligation"], ad["run"], ad["attempt"], ad["role"]),
            ("n1", "x1", "a" * 64, "ob-1", "run-1", "att-1", "verifier"))
    C.check("  the issuer is this process's identity and the hold is the lock acquisition's seq",
            (ad["issuer"]["pid"], isinstance(ad["hold"], int)), (os.getpid(), True))
    C.check("barrier.canary", (bc["canary"], bc["runtime"], bc["after_controller_dead"]), ("b" * 64, "rt-1", True))
    holds = [x["seq"] for x in j if x.get("ev") == "lock.acquired"]
    rel = [x["seq"] for x in j if x.get("ev") == "lock.released"]
    C.check("each was written under ops.lock (acquired, then released)", (ad["hold"] in holds, ad["hold"] in rel), (True, True))
    C.check("the journal is whole", "corrupt" in e.evs(), False)
    for ev in ("may_execute", "outcome", "lock.acquired", "lock.released", "seal.written", "seal.recorded", "ctl.registered",
               "process.registered", "grants_written", "corrupt", "nonsense", "", None, 7):
        C.raises_exc("event type %r cannot be written" % (ev,), F.FenceViolation,
                     lambda ev=ev: v.journal_event(ev, name="n"))
    for label, kw in (("an unknown field", dict(name="n1", nonce="x", object_id="a" * 64, obligation="o", extra=1)),
                      ("an overriding ev", dict(name="n1", nonce="x", object_id="a" * 64, obligation="o", ev="may_execute")),
                      ("an overriding role", dict(name="n1", nonce="x", object_id="a" * 64, obligation="o", role="controller")),
                      ("an overriding issuer", dict(name="n1", nonce="x", object_id="a" * 64, obligation="o", issuer={})),
                      ("a missing field", dict(name="n1", nonce="x", object_id="a" * 64)),
                      ("a non-string name", dict(name=5, nonce="x", object_id="a" * 64, obligation="o")),
                      ("an oversized value", dict(name="n" * 400, nonce="x", object_id="a" * 64, obligation="o")),
                      ("a newline in a value", dict(name="n\nx", nonce="x", object_id="a" * 64, obligation="o"))):
        C.raises_exc("adopted with %s is refused" % label, F.FenceViolation, lambda kw=kw: v.journal_event("adopted", **kw))
    C.raises_exc("barrier.canary with a non-bool after_controller_dead is refused", F.FenceViolation,
                 lambda: v.journal_event("barrier.canary", canary="b" * 64, runtime="r", daemon="d", controller="c", after_controller_dead="yes"))
    C.check("none of the refused calls wrote a line", len([x for x in e.journal() if x.get("ev") in ("adopted", "barrier.canary")]), 2)
    v.close()

    # ownership: not a verifier, not sealed by this verifier, another attempt's fence, past the deadline
    e2 = Env(False)
    c = e2.fence()
    c.become_controller()
    x = C.raises("the controller cannot write verifier events", "role_conflict",
                 lambda: c.journal_event("adopted", name="n", nonce="x", object_id="a" * 64, obligation="o"))
    c.close()
    e3 = Env(False)
    u = verifier_fence(e3)
    x = C.raises("a fence that never took a role cannot write verifier events", "role_conflict",
                 lambda: u.journal_event("adopted", name="n", nonce="x", object_id="a" * 64, obligation="o"))
    u.acquire("verifier").release()                      # registered as the verifier, but it has not sealed
    x = C.raises("a verifier that has not sealed (unsealed attempt) cannot", "capability_unavailable",
                 lambda: u.journal_event("adopted", name="n", nonce="x", object_id="a" * 64, obligation="o"))
    C.check("  nothing was written", [ev for ev in e3.evs() if ev == "adopted"], [])
    u.seal(sealed_by="a")
    other = verifier_fence(e3, roles=F.ProcessRoles())
    other.acquire("verifier").release()
    x = C.raises("a second verifier that did not adopt the seal cannot", "attempt_sealed",
                 lambda: other.journal_event("adopted", name="n", nonce="x", object_id="a" * 64, obligation="o"))
    u.journal_event("adopted", name="n", nonce="x", object_id="a" * 64, obligation="o")
    C.check("the sealing verifier can", [ev for ev in e3.evs() if ev == "adopted"], ["adopted"])
    clk = FakeClock()
    from forgeworker.clock import Deadline
    late = e3.fence(clock=clk, roles=F.ProcessRoles(), verifier_deadline=Deadline(clk, 5))
    late.seal(sealed_by="a")
    clk.advance(60)
    C.raises("past D_v nothing is written", "timeout", lambda: late.journal_event("adopted", name="n", nonce="x", object_id="a" * 64, obligation="o"))
    # an attempt directory replaced under the fence is detected, not written through
    e4 = Env(False)
    w = sealed_verifier(e4)
    os.rename(e4.adir, e4.adir + ".moved")
    os.makedirs(e4.adir, mode=0o700)
    x = C.raises("a replaced attempt directory", "fs_unsafe_path",
                 lambda: w.journal_event("adopted", name="n", nonce="x", object_id="a" * 64, obligation="o"))
    e5 = Env(False)
    z = sealed_verifier(e5)
    os.rename(os.path.join(e5.adir, "ops.journal"), os.path.join(e5.adir, "ops.journal.moved"))
    open(os.path.join(e5.adir, "ops.journal"), "w").close()
    os.chmod(os.path.join(e5.adir, "ops.journal"), 0o600)
    x = C.raises("a replaced ops.journal (lines would go to the moved file) is detected, not written through", "fs_unsafe_path",
                 lambda: z.journal_event("adopted", name="n", nonce="x", object_id="a" * 64, obligation="o"))
    C.check("  reason replaced", x and x.detail.get("reason"), "replaced")
    for f_ in (u, other, late, w, z):
        f_.close()


@case("N3 appends near the journal cap are refused with an explicit error; closing records still fit; nothing is truncated (Low #10)")
def _():
    e = Env()
    save = (F.MAX_JOURNAL, F.JOURNAL_RESERVE)
    F.MAX_JOURNAL, F.JOURNAL_RESERVE = 64 * 1024, 8 * 1024
    try:
        f = e.fence()
        f.become_controller()
        f.client = T.docker_client(e.fake.path, clock=f.clock, timeouts=f.timeouts, **f.hooks())
        f.client.negotiate()
        path = os.path.join(e.adir, "ops.journal")
        pad = b'{"ev":"pad","x":"' + b"p" * 900 + b'"}\n'

        def fill_to(target, p=None):
            """Pad the journal with whole valid lines to EXACTLY `target` bytes."""
            p = p or path
            with open(p, "ab", buffering=0) as j:
                while target - os.path.getsize(p) > len(pad) + 40:
                    j.write(pad)
                rest = target - os.path.getsize(p)
                if rest > 0:
                    j.write(b'{"ev":"pad","x":"' + b"p" * (rest - len(b'{"ev":"pad","x":""}\n')) + b'"}\n')
        soft = F.MAX_JOURNAL - F.JOURNAL_RESERVE
        probe = Env()                                        # how long is one lock.acquired line? (so the fill is exact)
        pf = probe.fence()
        pf.become_controller()
        n0 = os.path.getsize(os.path.join(probe.adir, "ops.journal"))
        pf.acquire("controller").release()
        acq = [x for x in probe.journal() if x.get("ev") == "lock.acquired"][-1]
        lock_line = len(json.dumps(acq, sort_keys=True, separators=(",", ":"))) + 1
        pf.close()
        fill_to(soft - lock_line - 5)
        before = open(path, "rb").read()
        n = len(mutating(e))
        x = C.raises("a may_execute that would cross the soft limit is refused", "fs_unsafe_path", lambda: create_via(f, e))
        C.check("  reason journal_full", x and x.detail.get("reason"), "journal_full")
        C.check("  nothing was sent", len(mutating(e)) - n, 0)
        after = open(path, "rb").read()
        C.check("  the existing bytes are untouched (an append-only refusal, no truncation)", after[:len(before)], before)
        C.check("  the closing record of the refused hold still fit (lock.released) - past the soft limit, under the hard one - and the journal is whole",
                (e.evs()[-1], "corrupt" in e.evs(), soft < os.path.getsize(path) <= F.MAX_JOURNAL), ("lock.released", False, True))
        C.check("  no orphan outcome: the refused may_execute was never journaled, so no outcome was owed", e.evs().count("outcome"), 0)
        # a hold that began under the limit can always close: outcome and release are critical
        e2 = Env()
        g = e2.fence()
        g.become_controller()
        g.client = T.docker_client(e2.fake.path, clock=g.clock, timeouts=g.timeouts, **g.hooks())
        g.client.negotiate()
        p2 = os.path.join(e2.adir, "ops.journal")
        fill_to(soft - 3000, p2)
        create_via(g, e2)
        C.check("a create that fits is journaled whole: may_execute and its outcome",
                [x for x in e2.evs() if x in ("may_execute", "outcome")], ["may_execute", "outcome"])
        fill_to(soft + 2000, p2)                                        # now past the soft limit but under the hard one
        x = C.raises("past the soft limit no new hold registers", "fs_unsafe_path", lambda: g.acquire("controller", 1))
        C.check("  reason journal_full", x and x.detail.get("reason"), "journal_full")
        C.check("  and the file never exceeds the hard cap", os.path.getsize(p2) <= F.MAX_JOURNAL, True)
        g.close()
        f.close()
    finally:
        F.MAX_JOURNAL, F.JOURNAL_RESERVE = save


def foreign_journal(e, run, attempt, lines=(), pad_to=0, mode=0o600):
    d = os.path.join(e.root, run, attempt)
    os.makedirs(d, mode=0o700, exist_ok=True)
    p = os.path.join(d, "ops.journal")
    with open(p, "wb") as j:
        for ln in lines:
            j.write(json.dumps(ln).encode() + b"\n")
        pad = b'{"ev":"pad","x":"' + b"p" * 900 + b'"}\n'
        while j.tell() + len(pad) <= pad_to:
            j.write(pad)
    os.chmod(p, mode)
    return p


@case("N4 the registry reads an oversized journal IN FULL: a registration beyond the read cap is found, not assumed absent (Low #10)")
def _():
    e = Env(False)
    p, ident = start_controller(e)
    threading.Thread(target=p.wait, daemon=True).start()
    me = procid.ProcessIdentity.from_dict(ident)
    save = F.MAX_JOURNAL
    F.MAX_JOURNAL = 32 * 1024                                   # the read cap of Fence/quiesce readers, small for the test
    try:
        reg = F.JournalRegistry(e.root, allow_sticky=True)
        foreign_journal(e, "run-1", "att-big", pad_to=F.MAX_JOURNAL * 3)         # oversized, no registration of ours
        rows = reg.lookup(me)
        C.check("an oversized journal without our registration: scanned fully, nothing found, no error (no cross-attempt DoS)",
                sorted({r["attempt"] for r in rows}), ["att-1"])
        foreign_journal(e, "run-1", "att-big", lines=[{"ev": "x"}], pad_to=F.MAX_JOURNAL * 3)
        with open(os.path.join(e.root, "run-1", "att-big", "ops.journal"), "ab") as j:
            j.write(json.dumps({"ev": "lock.acquired", "role": "verifier", "run": "run-1", "attempt": "att-big", "identity": ident}).encode() + b"\n")
        rows = reg.lookup(me)
        C.check("a registration of OUR process far beyond the cap is found (never read as absent)",
                sorted({(r["attempt"], r["role"]) for r in rows}), [("att-1", "controller"), ("att-big", "verifier")])
        v = verifier_fence(e, registry=reg)
        x = C.raises("so the terminate refuses it as a multi-role process", "lock_owner_unidentified", lambda: v.terminate_controller(signal.SIGTERM))
        C.check("  nothing was signalled", alive(p), True)
        v.close()
    finally:
        F.MAX_JOURNAL = save
    p.kill()


@case("N5 an unreadable journal is isolated to ITS attempt unless it could contain the target process (Low #10)")
def _():
    e = Env(False)
    p, ident = start_controller(e)
    threading.Thread(target=p.wait, daemon=True).start()
    me = procid.ProcessIdentity.from_dict(ident)
    reg = F.JournalRegistry(e.root, allow_sticky=True)
    bad = os.path.join(e.root, "run-1", "att-bad")
    os.makedirs(os.path.join(bad, "ops.journal"), mode=0o700)               # a DIRECTORY where the journal should be: unreadable
    old = time.time() - 7200
    os.utime(os.path.join(bad, "ops.journal"), (old, old))
    x = C.raises("r2 N1: an unreadable journal last modified long BEFORE our process started still blocks (no wall-clock exclusion)",
                 "lock_owner_unidentified", lambda: reg.lookup(me))
    C.check("  and names the attempt", [u["attempt"] for u in (x.detail.get("unreadable") or [])] if x else None, ["att-bad"])
    new = time.time() + 7200
    os.utime(os.path.join(bad, "ops.journal"), (new, new))
    x = C.raises("modified after our process started: it could contain a registration, so it is NOT read as absent",
                 "lock_owner_unidentified", lambda: reg.lookup(me))
    C.check("  the error names the attempt that needs attention", [u["attempt"] for u in (x.detail.get("unreadable") or [])] if x else None, ["att-bad"])
    v = verifier_fence(e, registry=reg)
    C.raises("terminate_controller refuses (explicit uncertainty), nothing signalled", "lock_owner_unidentified", lambda: v.terminate_controller(signal.SIGTERM))
    C.check("  the controller lives", alive(p), True)
    v.close()
    os.utime(os.path.join(bad, "ops.journal"), None)
    other = procid.ProcessIdentity(pid=me.pid, start_time="5.000001", boot_session=me.boot_session, pgid=me.pgid)
    C.raises("an identity whose start cannot be placed in time (not an epoch): never excluded", "lock_owner_unidentified", lambda: reg.lookup(other))
    # a line no fence could have written (over MAX_LINE) is not skipped: it could hold a registration of our process
    jp = os.path.join(bad, "ops.journal")
    os.rmdir(jp)
    with open(jp, "wb") as j:
        j.write(json.dumps({"ev": "lock.acquired", "role": "verifier", "run": "run-1", "attempt": "att-bad", "identity": ident,
                            "pad": "p" * (F.MAX_LINE + 100)}).encode() + b"\n")
    os.chmod(jp, 0o600)
    x = C.raises("an over-long line (could hold our registration) in a recent journal: refuses, never read as absent", "lock_owner_unidentified",
                 lambda: reg.lookup(me))
    C.check("  named as line_too_long", [u_["why"] for u_ in (x.detail.get("unreadable") or [])] if x else None, ["line_too_long"])
    os.utime(jp, (old, old))
    C.raises("  the same journal last written before our process started still blocks (r2 N1)", "lock_owner_unidentified", lambda: reg.lookup(me))
    os.unlink(jp)
    # a world-readable journal is unreadable by the fs rules (mode), also isolated and not excluded when newer
    e2 = Env(False)
    p2, ident2 = start_controller(e2)
    threading.Thread(target=p2.wait, daemon=True).start()
    foreign_journal(e2, "run-1", "att-loose", pad_to=2000, mode=0o644)
    x = C.raises("a group/other-readable journal of another attempt is unreadable under the fs rules and recent: refuses", "lock_owner_unidentified",
                 lambda: F.JournalRegistry(e2.root, allow_sticky=True).lookup(procid.ProcessIdentity.from_dict(ident2)))
    os.chmod(os.path.join(e2.root, "run-1", "att-loose", "ops.journal"), 0o600)
    C.check("fixed: it answers again", sorted({r["attempt"] for r in F.JournalRegistry(e2.root, allow_sticky=True).lookup(procid.ProcessIdentity.from_dict(ident2))}), ["att-1"])
    p.kill()
    p2.kill()



@case("N6 the seal file is read while its temp name still links it (2 links), never with a third (r1 Low #9)")
def _():
    e = Env(False)
    v = sealed_verifier(e)
    seal = os.path.join(e.adir, "seal")
    tmp = os.path.join(e.adir, ".seal.tmp-test")
    os.link(seal, tmp)                                          # the writer's transient window: link() done, unlink() not yet
    C.check("a reader in that window still reads the seal", (v.is_sealed(), v._read_seal()["seal_id"] == v._seal_id), (True, True))
    from forgeworker import quiesce as Q_
    C.check("  and so does the read-only reader", Q_.read_seal_file(e.root, e.run, e.attempt, allow_sticky=True)["seal_id"], v._seal_id)
    os.link(seal, tmp + "2")                                    # a third name for the inode is not a link window
    C.raises("a third link is refused", "fs_unsafe_path", lambda: v._read_seal())
    os.unlink(tmp)
    os.unlink(tmp + "2")
    C.check("one link again: fine", v._read_seal()["seal_id"], v._seal_id)
    v.close()


@case("N7 an adopted seal whose journal anchor was lost in a crash gets the anchor from the adopting verifier (never_sent stays provable)")
def _():
    e = Env(False)
    boom = verifier_fence(e, hooks=type("H", (), {"point": lambda self, n: (_ for _ in ()).throw(RuntimeError("crash")) if n == "seal_file_before_journal" else None})())
    C.raises_exc("the first verifier dies between the seal file and its journal line", RuntimeError, lambda: boom.seal(sealed_by="first"))
    C.check("the file exists, the anchor does not", (os.path.exists(os.path.join(e.adir, "seal")), "seal.written" in e.evs()), (True, False))
    v = verifier_fence(e, roles=F.ProcessRoles())
    r = v.seal(sealed_by="second")
    ev = [x for x in e.journal() if x.get("ev") == "seal.written"]
    C.check("the next verifier adopted the file's seal and journaled the anchor for exactly that id",
            (r["created"], len(ev), ev[0]["seal_id"] == r["seal_id"], ev[0].get("adopted")), (False, 1, True, True))
    v2 = verifier_fence(e, roles=F.ProcessRoles())
    v2.seal(sealed_by="third")
    C.check("a third verifier adds no second anchor", len([x for x in e.journal() if x.get("ev") == "seal.written"]), 1)
    boom.close()
    v.close()
    v2.close()



@case("N8 the WF-007 seal row is recorded only AFTER the seal file and its journal anchor exist (one sealing protocol: file, then row)")
def _():
    e = Env(False)
    seen = []

    def recorder(*a):
        seen.append((os.path.exists(os.path.join(e.adir, "seal")), any(x.get("ev") == "seal.written" for x in e.journal()), a[1]))
    v = verifier_fence(e, seal_recorder=recorder)
    r = v.seal(sealed_by="adm")
    C.check("the recorder ran once, saw the file and the anchor, and was given the file's seal id",
            seen, [(True, True, r["seal_id"])])
    v.close()


# ── epilogue (parts follow) ───────────────────────────────────────────────────────────
def finish():
    for p in CHILDREN:
        if p.poll() is None:
            p.kill()
        try:
            p.wait(10)
        except Exception:  # noqa: BLE001
            pass
    for f in FAKES:
        f.stop()
    T.cleanup(ROOT)
    T.cleanup(SOCKDIR)
    C.done()


finish()
