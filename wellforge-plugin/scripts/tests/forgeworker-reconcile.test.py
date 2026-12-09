#!/usr/bin/env python3
"""forgeworker reconcile (WF-008 T7): plan §7.4 (the inspector-callback protocol), §7.5 (`reconcile_attempt`, the
verifier, vs read-only inspection), §8.6-§8.8 end to end (settlement, tombstones, quarantine, barriers), §8.10
(the algorithm), §12 ACs 14.5 / 14.7 / 13.4 / 13.5 / 10.8 / 10.9 / 10.11, §14 (Nonce adoption, Tombstone races,
Volumes, Barriers, Sleep/wake, Interruption, Non-open runs rows).

Everything here runs against REAL WF-007 stores (schema v2: the obligations, their triggers and the gates), the real
fence (T5) and runtime ledger (T6), and the T4 fake Docker daemon. The controller is a real `Fence` in controller
role (in this process, or a real child process of the T5 driver where its death, its freeze or a held request
matter). Deterministic by construction: injected clocks (a lock wait advances a fake clock), faults scripted on the
fake daemon and held on barriers, crashes injected in a child process at named points. No test sleeps.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-reconcile.test.py
(needs SQLite >= 3.51.3; CI sets WF_REQUIRE_STORE=1 to make that a failure instead of a skip)
"""
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
import fakedocker as FD  # noqa: E402
import forgeworker_driver as DR  # noqa: E402

from forgeworker import cancel as CN  # noqa: E402
from forgeworker import dockerapi as D  # noqa: E402
from forgeworker import fence as F  # noqa: E402
from forgeworker import inspector as INS  # noqa: E402
from forgeworker import quiesce as Q  # noqa: E402
from forgeworker import reconcile as RC  # noqa: E402
from forgeworker import procid  # noqa: E402
from forgeworker import runtime as R  # noqa: E402
from forgeworker.backends import host as HB  # noqa: E402
from forgeworker.clock import FakeClock  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-reconcile")
_wd = threading.Timer(1200, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

if sqlite3.sqlite_version_info < (3, 51, 3):
    if os.environ.get("WF_REQUIRE_STORE"):
        C.failed += 1
        print("  FAIL: this suite needs SQLite >= 3.51.3 (this: %s) and WF_REQUIRE_STORE is set" % sqlite3.sqlite_version)
        C.done()
    print("# SKIPPED: needs SQLite >= 3.51.3 (this: %s); CI sets WF_REQUIRE_STORE=1 so it cannot be skipped there. "
          "This is not a verification." % sqlite3.sqlite_version)
    sys.exit(0)

import forgerun_testlib as FT  # noqa: E402
from forgerun import Store  # noqa: E402
from forgerun import obligations as OB  # noqa: E402
from forgerun.errors import StoreError  # noqa: E402
from forgerun import hooks as STORE_HOOKS  # noqa: E402
from forgerun import FakeClock as StoreClock  # noqa: E402


# ── the crash child: this file doubles as a driver, so a real process can die at a named point ─────────
def child_main(cfg):
    """`python forgeworker-reconcile.test.py --child '<json>'`: one `reconcile_attempt` that dies (`os._exit(77)`)
    at the named point: a fence hook, a quiescer hook, or a store-transaction hook. Test scaffolding only."""
    clock = FakeClock()
    kw = dict(clock=clock, sleeper=lambda s: clock.advance(1.0), allow_sticky=True, data_root_reader=lambda: cfg["dr"])
    count = {"n": 0}

    class Die:
        def point(self, name):
            if name == cfg["crash_at"]:
                count["n"] += 1
                if count["n"] > cfg.get("after", 0):
                    os._exit(77)
    if cfg.get("store_hook"):
        n = {"n": 0}

        def boom():
            n["n"] += 1
            if n["n"] > cfg.get("after", 0):
                os._exit(77)
        STORE_HOOKS.install(cfg["store_hook"], boom)
    store = Store.open(cfg["repo"], clock=StoreClock())
    OB._unregister_for_tests()
    ins = INS.install()
    hk = Die()
    env = RC.Env(runs_root=cfg["runs"], open_runtime=lambda rid: R.Runtime.open(cfg["state"], rid, **kw), node_digest=FT.DIGEST,
                 store_factory=lambda: Store.open(cfg["repo"], clock=StoreClock()), clock=clock,
                 sleeper=lambda s: clock.advance(1.0), allow_sticky=True, fence_hooks=hk, hooks=hk, deadline_s=300,
                 image=lambda rt: cfg["image"], take_over_active_lease=cfg.get("take_over", True))
    try:
        rep = RC.reconcile_attempt(store, cfg["run"], cfg["attempt"], authorized_by="admin", request_id=cfg["request_id"],
                                   env=env, inspector=ins)
        out = {"ok": True, "complete": rep["complete"]}
    except Exception as e:  # noqa: BLE001
        out = {"error": getattr(e, "code", type(e).__name__), "msg": str(e)[:200]}
    with open(cfg["result"], "w") as f:
        json.dump(out, f)


if len(sys.argv) > 2 and sys.argv[1] == "--child":
    child_main(json.loads(sys.argv[2]))
    sys.exit(0)

if len(sys.argv) > 2 and sys.argv[1] == "--ctl":
    # a controller (the T5 driver's scenario) that cannot be asked to stop: SIGTERM is ignored. A SIGSTOPped
    # process is the same for the verifier on Linux (SIGTERM stays pending), but macOS terminates a stopped
    # process on SIGTERM - an ignoring process is the platform-independent "frozen controller".
    if json.loads(sys.argv[2]).get("ignore_sigterm"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    DR.main(json.loads(sys.argv[2]))
    sys.exit(0)

ROOT = T.make_tmp()
SOCKDIR = os.path.realpath(tempfile.mkdtemp(prefix="fx", dir="/tmp"))   # short: sun_path limit
os.chmod(SOCKDIR, 0o700)
_n = [0]
FAKES = []
FENCES = []
CHILDREN = []


def uniq(prefix="x"):
    _n[0] += 1
    return "%s%d" % (prefix, _n[0])


def case(name):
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


def mutating(fake):
    return [r for r in fake.seen() if r["method"] in ("POST", "PUT", "DELETE")]


def deletes(fake):
    return fake.seen("DELETE")


class RW:
    """One attempt in a real WF-007 store, bound to a registered runtime on a fake daemon. `register=True`
    installs a fresh inspector (the registry is once per process: tests reset it, never production code)."""

    def __init__(self, dv=300, host=False):
        self.host = host                       # a host attempt on a node with no registered runtime and no daemon (plan §4: host registration n/a)
        self.dir = os.path.join(ROOT, uniq("r"))
        os.makedirs(self.dir, mode=0o700)
        self.state_dir = os.path.join(self.dir, "state")
        self.runs = os.path.join(self.dir, "runs")
        os.makedirs(self.state_dir, mode=0o700)
        os.makedirs(self.runs, mode=0o700)
        self.clock = FakeClock()
        self.t = [1_800_000_000.0]
        self.dr = ["dr-1"]
        self.boot = [None]
        self.kw = dict(clock=self.clock, sleeper=lambda s: self.clock.advance(1.0), wall=self._wall,
                       allow_sticky=True, data_root_reader=lambda: self.dr[0], trusted_peers=T.trusted_peers())
        if host:
            self.fake, self.image, self.rt = None, None, HB.HOST_IDENTITY
            self.rid = self.rt.runtime_id
        else:
            self.rid = uniq("rt-")
            self.fake = new_fake(daemon_id=uniq("daemon-"))
            self.image = self.fake.add_image()
            self.rt = R.Runtime.register(self.state_dir, self.rid, self.fake.path, canary_image=self.image,
                                         authorized_by="admin", **self.kw)
        self.sw = FT.World(os.path.join(self.dir, "store"), "w")
        self.s = self.sw.s
        self.k = self.sw.lease(dur=86400)
        self.run, self.attempt = self.k["run_id"], self.k["attempt_id"]
        OB.bind_attempt(self.s, attempt_id=self.attempt, holder=self.k["holder"], token=self.k["token"], node_id="node-1",
                        node_binding_digest=FT.DIGEST, runtime_id=self.rid, profile="trusted_development" if host else "autonomous_isolated",
                        request_id=uniq("bind"))
        self.ctl = None
        self.dv = dv
        self.read_client = None
        if not host:
            self.read_client = T.docker_client(self.fake.path, clock=self.clock)
            self.read_client.negotiate()
        self.stores = []
        self.procs = {}                      # pid -> (Popen, dies_of_SIGTERM)
        self.signal_ops = KillOps(self)
        self.fence_hooks = None
        self.quiesce_hooks = None
        self.roles = F.ProcessRoles()
        self.ins = None
        self.install()

    def _wall(self):
        self.t[0] += 1.0
        return self.t[0]

    def install(self):
        OB._unregister_for_tests()
        self.ins = INS.install()
        return self.ins

    # ── the controller ────────────────────────────────────────────────────────────────────────
    def controller(self):
        f = F.Fence(self.runs, self.run, self.attempt, clock=self.clock, roles=F.ProcessRoles(),
                    sleeper=lambda s: self.clock.advance(1.0), allow_sticky=True,
                    lease_reader=F.store_lease_reader(self.s, self.run, self.k["task_id"], self.k["holder"], self.k["token"]),
                    binding_reader=F.store_binding_reader(self.s, self.attempt), node_digest=FT.DIGEST,
                    daemon_epoch=lambda: "e1", continuity=lambda: self.rt.require_continuity(self.read_client))
        FENCES.append(f)
        f.become_controller()
        f.client = T.docker_client(self.fake.path, clock=self.clock, timeouts=f.timeouts, **f.hooks())
        f.client.negotiate()
        self.ctl = f
        return f

    def labels(self, nonce, role="worker", **over):
        d = {"wf.role": role, "wf.run": self.run, "wf.attempt": self.attempt, "wf.nonce": nonce, "wf.runtime": self.rid}
        d.update(over)
        return d

    def open(self, kind, name, nonce=None, role="worker"):
        """An obligation, opened before the first request (the controller, lease checked by the store)."""
        r = OB.open(self.s, holder=self.k["holder"], token=self.k["token"], attempt_id=self.attempt, kind=kind, role=role,
                    name=name, nonce=nonce or "n-" + name, runtime_id=self.rid, daemon_id=self.rt.daemon_id,
                    endpoint=self.rt.endpoint, request_id=uniq("open"))
        return r["obligation_id"]

    def create(self, kind, name, nonce=None, labels=None):
        f = self.ctl or self.controller()
        nonce = nonce or "n-" + name
        lab = self.labels(nonce) if labels is None else labels
        if kind == "container":
            fn = lambda h: f.client.container_create(name, {"Image": self.image, "Labels": lab}, deadline=h.deadline)  # noqa: E731
            op = "containers.create"
        elif kind == "network":
            fn = lambda h: f.client.network_create({"Name": name, "Labels": lab}, deadline=h.deadline)  # noqa: E731
            op = "networks.create"
        else:
            fn = lambda h: f.client.volume_create({"Name": name, "Labels": lab}, deadline=h.deadline)  # noqa: E731
            op = "volumes.create"
        return f.guarded_call(op, fn, meta={"name": name, "nonce": nonce})

    def lose(self, kind, name, nonce=None, how="reset"):
        """A create whose outcome the controller never learns: `reset` = nothing executed, `withhold` = executed."""
        path = {"container": r"/containers/create", "network": r"/networks/create", "volume": r"/volumes/create"}[kind]
        self.fake.script("POST", path, FD.reset_before_request_body() if how == "reset" else FD.withhold("close"))
        try:
            self.create(kind, name, nonce)
        except WorkerError:
            pass

    def foreign(self, name, labels=None):
        c = T.docker_client(self.fake.path, allow_unfenced=True)
        c.negotiate()
        return c.container_create(name, {"Image": self.image, "Labels": labels or {}})["Id"]

    def get(self, kind, ident):
        try:
            return {"container": self.read_client.container_inspect, "network": self.read_client.network_inspect,
                    "volume": self.read_client.volume_inspect}[kind](ident)
        except D.DockerApiError as e:
            if e.status == 404:
                return None
            raise

    # ── the verifier ──────────────────────────────────────────────────────────────────────────
    def store_factory(self):
        s = Store.open(self.sw.repo, clock=self.sw.clock)
        self.stores.append(s)
        return s

    def env(self, **over):
        kw = dict(runs_root=self.runs, open_runtime=lambda rid: R.Runtime.open(self.state_dir, rid, **self.kw) if not self.host else self._no_runtime(rid),
                  node_digest=FT.DIGEST, store_factory=self.store_factory, clock=self.clock, sleeper=lambda s: self.clock.advance(1.0),
                  roles=F.ProcessRoles(), allow_sticky=True, fence_hooks=self.fence_hooks, hooks=self.quiesce_hooks,
                  deadline_s=self.dv, image=lambda rt: self.image, reader=None, signal_ops=self.signal_ops,
                  take_over_active_lease=True)
        kw.update(over)
        return RC.Env(**kw)

    @staticmethod
    def _no_runtime(rid):
        raise AssertionError("a host attempt opened runtime %r" % (rid,))

    def reconcile(self, request_id=None, authorized_by="admin", env=None, **over):
        return RC.reconcile_attempt(self.s, self.run, self.attempt, authorized_by=authorized_by,
                                    request_id=request_id or uniq("rec"), env=env or self.env(**over), inspector=self.ins)

    def state(self, oid):
        return FT.ob_state(self.sw.raw(), oid)

    def states(self, *oids):
        return [self.state(o)[0] for o in oids]

    def obligations(self):
        return {r["obligation_id"]: r for r in OB.list_obligations(self.s, include_terminal=True)}

    def tombstones(self):
        return [r for r in self.obligations().values() if r["kind"] == "tombstone"]

    def ctl_journal(self):
        return Q.read_attempt_journal(self.runs, self.run, self.attempt, allow_sticky=True)

    def close(self):
        for s in self.stores:
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass


class KillOps(procid.SignalOps):
    """The signalling syscalls of the verifier, with one addition for determinism: after it signals the process
    group of a child that is expected to die of it, the test BLOCKS until that child is reaped. The verifier's
    exit wait runs on a fake clock that advances per poll, so without this the wait would be over before the
    kernel had even delivered the signal (a race, not a clock)."""

    def __init__(self, w):
        self.w = w
        self.sent = []
        self.killpg = self._killpg

    def _killpg(self, pgid, sig):
        self.sent.append(int(sig))
        os.killpg(pgid, sig)
        entry = self.w.procs.get(pgid)
        if entry is not None and entry[1]:
            entry[0].wait(30)


class BootReader:
    """The real process reader with another node boot session (a reboot, as the verifier sees it)."""

    def __init__(self):
        from forgeworker import procid
        self._real = procid.default_reader()
        self.boot = None

    def boot_session(self):
        return self.boot or self._real.boot_session()

    def start_time(self, pid):
        return self._real.start_time(pid)

    def pgid(self, pid):
        return self._real.pgid(pid)


def final(rep):
    """{obligation_id: state} from a reconcile report."""
    return {o["obligation_id"]: o["state"] for o in rep["obligations"]}


# ═══ A. the inspector's confirm mode (the controller; read-only) ═════════════════════════════════════
def confirm(w, request_id=None):
    ctx = INS.Context(runtime=w.rt, client=w.read_client)
    with w.ins.bind(w.attempt, ctx):
        return OB.observe(w.s, w.attempt, mode="confirm", authority=OB.Controller(w.k["holder"], w.k["token"]),
                          request_id=request_id or uniq("conf"))


@case("A1 confirm: open -> held after the create (container, network, volume), object ids recorded; the daemon is only read")
def _():
    w = RW()
    ids = {k: w.open(k, "a1-" + k) for k in ("container", "network", "volume")}
    made = {k: w.create(k, "a1-" + k) for k in ids}
    before = len(mutating(w.fake))
    rep = confirm(w)
    C.check("all applied", sorted(o["outcome"] for o in rep["obligations"]), ["applied"] * 3)
    C.check("held with ever_held = 1", sorted((w.state(v)[0], w.state(v)[3]) for v in ids.values()), [("held", 1)] * 3)
    C.check("container id", w.state(ids["container"])[2], made["container"]["Id"])
    C.check("network id", w.state(ids["network"])[2], made["network"]["Id"])
    C.check("volume id is name@CreatedAt", w.state(ids["volume"])[2], "a1-volume@" + made["volume"]["CreatedAt"])
    C.check("confirm sent nothing", len(mutating(w.fake)), before)
    w.close()


@case("A2 confirm: a controller removal is confirmed by a 404 by id (held -> released); a missing object is inconclusive (unknown), never released")
def _():
    w = RW()
    oid = w.open("container", "a2")
    made = w.create("container", "a2")
    confirm(w)
    f = w.ctl
    f.guarded_call("containers.remove", lambda h: f.client.container_remove(made["Id"], deadline=h.deadline), meta={"object_id": made["Id"], "name": "a2", "nonce": "n-a2"})
    confirm(w)
    C.check("released", w.state(oid)[0], "released")
    w2 = RW()
    o2 = w2.open("container", "a2b")
    rep = confirm(w2)
    C.check("nothing was created: inconclusive -> unknown", w2.state(o2)[0], "unknown")
    w.close()
    w2.close()


@case("A2b confirm re-checks continuity AFTER each 404 before reporting `removed` (r1 Low #5): a daemon swapped mid-batch releases nothing")
def _():
    w = RW()
    ids = [w.open("container", "a2b-%d" % i) for i in range(3)]
    made = [w.create("container", "a2b-%d" % i) for i in range(3)]
    confirm(w)                                   # all three held
    f = w.ctl
    for m, i in zip(made, range(3)):
        f.guarded_call("containers.remove", lambda h, m=m: f.client.container_remove(m["Id"], deadline=h.deadline),
                       meta={"object_id": m["Id"], "name": "a2b-%d" % i, "nonce": "n-a2b-%d" % i})
    # the batch-start continuity check passes; then the daemon behind the socket is replaced (same path, new ID) while
    # the second object is read: the second and third 404 come from ANOTHER daemon and prove nothing
    seen = {"n": 0}
    orig_inspect = w.read_client.container_inspect

    def counting(cid, **kw):
        try:
            return orig_inspect(cid, **kw)
        except D.DockerApiError:
            seen["n"] += 1
            if seen["n"] == 2:
                w.fake.daemon_id = "another-daemon"          # the 404 just read was the real daemon's; it is replaced right after
            raise
    w.read_client.container_inspect = counting
    try:
        confirm(w)
    finally:
        w.read_client.container_inspect = orig_inspect
        w.fake.daemon_id = w.rt.daemon_id
    C.check("the first 404 (before the swap, continuity re-verified after it) released; the two read from the swapped daemon did not",
            sorted(w.states(*ids)), sorted(["released", "unknown", "unknown"]))
    C.check("  the released one is the first", w.states(*ids)[0], "released")
    w.close()


@case("A3 confirm: a held object that is no longer the recorded one (the volume has another lifetime) is inconclusive, not 'present'")
def _():
    w = RW()
    v = w.open("volume", "a3-vol")
    w.create("volume", "a3-vol")
    confirm(w)
    C.check("held", w.state(v)[0], "held")
    cc = T.docker_client(w.fake.path, allow_unfenced=True)
    cc.negotiate()
    cc.volume_remove("a3-vol")
    cc.volume_create({"Name": "x1"})
    cc.volume_create({"Name": "x2"})
    cc.volume_create({"Name": "a3-vol", "Labels": w.labels("n-a3-vol")})        # the same name, another CreatedAt
    confirm(w)
    C.check("unknown (ownership_mismatch), never a quiet 'present'", w.state(v)[0], "unknown")
    w.close()


@case("A4 confirm with the daemon replaced: nothing is reported present or removed, the held obligation becomes unknown")
def _():
    w = RW()
    c = w.open("container", "a4")
    w.create("container", "a4")
    confirm(w)
    w.fake.daemon_id = "another-daemon"
    confirm(w)
    C.check("unknown", w.state(c)[0], "unknown")
    w.close()


# ═══ B. reconcile_attempt: seal, settle, commit under revalidation (plan §7.5, §8.10) ══════════════════
def seal_rows(w):
    return [tuple(r) for r in w.sw.raw().execute("SELECT attempt_id, seal_id, sealed_by FROM attempt_seals")]


def seal_file(w):
    return os.path.exists(os.path.join(w.runs, w.run, w.attempt, "seal"))


def seal_file_id(w):
    try:
        return json.load(open(os.path.join(w.runs, w.run, w.attempt, "seal")))["seal_id"]
    except OSError:
        return None


def refused(fn):
    try:
        fn()
    except (WorkerError, StoreError) as e:
        return e.code
    return None


@case("B1 held container + network + volume: sealed (file and record, one seal id), all released; the gates open")
def _():
    w = RW()
    ids = {k: w.open(k, "b1-" + k) for k in ("container", "network", "volume")}
    for k in ids:
        w.create(k, "b1-" + k)
    confirm(w)
    C.check("held first", w.states(*ids.values()), ["held"] * 3)
    C.check("complete refused while blocking (G2)", refused(lambda: w.s.complete(request_id="c0", task_id=w.k["task_id"], holder="w",
            token=w.k["token"], outcome="failed")), "resource_obligation_open")
    rep = w.reconcile()
    C.check("all released", w.states(*ids.values()), ["released"] * 3)
    C.check("one seal: the file and the WF-007 record agree", (len(seal_rows(w)), seal_file(w), rep["seal_id"] == seal_rows(w)[0][1]), (1, True, True))
    C.check("the daemon is empty of our objects", ([c["Name"] for c in w.fake.containers.values() if c["Name"].startswith("/b1-")],
            [n for n in w.fake.networks.values() if n["Name"].startswith("b1-")], "b1-volume" in w.fake.volumes), ([], [], False))
    C.check("the run was not touched", w.sw.raw().execute("SELECT state FROM runs WHERE run_id = ?", (w.run,)).fetchone()[0], "open")
    C.check("complete now allowed (G2)", refused(lambda: w.s.complete(request_id="c1", task_id=w.k["task_id"], holder="w",
            token=w.k["token"], outcome="failed")), None)
    w.close()


@case("B2 crash after the 201 and before confirm: open obligations end released (object_id, ever_held), never never_created")
def _():
    w = RW()
    ids = {k: w.open(k, "b2-" + k) for k in ("container", "network", "volume")}
    made = {k: w.create(k, "b2-" + k) for k in ids}                   # 2xx, journal ok, no confirm
    rep = w.reconcile()
    C.check("released", w.states(*ids.values()), ["released"] * 3)
    C.check("with their object ids and ever_held", [w.state(ids[k])[2:4] for k in ("container", "network", "volume")],
            [(made["container"]["Id"], 1), (made["network"]["Id"], 1), ("b2-volume@" + made["volume"]["CreatedAt"], 1)])
    w.close()


@case("B3 never sent: container/network -> never_created; a volume is contained -> quarantined (non-blocking), never never_created")
def _():
    w = RW()
    c = w.open("container", "b3-c")
    n = w.open("network", "b3-n")
    v = w.open("volume", "b3-v")
    w.reconcile()
    C.check("states", w.states(c, n, v), ["never_created", "never_created", "quarantined"])
    C.check("complete allowed: a quarantined volume blocks nothing", refused(lambda: w.s.complete(request_id="c3", task_id=w.k["task_id"],
            holder="w", token=w.k["token"], outcome="failed")), None)
    w.close()


@case("B4 unknown create, nothing found: a tombstone (held, opened by the verifier) and never_created; the original can never land")
def _():
    w = RW()
    c = w.open("container", "b4")
    w.lose("container", "b4")
    rep = w.reconcile()
    t = w.tombstones()
    C.check("one tombstone obligation, held, guarding the original, with an object id", [(x["state"], x["guards"], x["name"], bool(x["object_id"])) for x in t],
            [("held", c, "b4", True)])
    C.check("the original is never_created, cited to the tombstone", (w.state(c)[0], w.sw.raw().execute(
            "SELECT evidence FROM resource_obligations WHERE obligation_id = ?", (c,)).fetchone()[0].count(t[0]["obligation_id"]) > 0), ("never_created", True))
    C.check("the tombstone blocks nothing: complete allowed", refused(lambda: w.s.complete(request_id="c4", task_id=w.k["task_id"],
            holder="w", token=w.k["token"], outcome="failed")), None)
    late = T.docker_client(w.fake.path, allow_unfenced=True)
    late.negotiate()
    e = None
    try:
        late.container_create("b4", {"Image": w.image, "Labels": w.labels("n-b4")})
    except D.DockerApiError as ex:
        e = ex
    C.check("the delayed original request is a 409", e.status if e else None, 409)
    w.close()


@case("B5 response lost (executed): adopted as held in round 1, removed in round 2: released, two observations")
def _():
    w = RW()
    c = w.open("container", "b5")
    w.lose("container", "b5", how="withhold")
    rep = w.reconcile()
    C.check("released", w.state(c)[0], "released")
    C.check("two committed observations: present, then removed", [(e["from"], e["to"]) for e in
            [json.loads(r[0]) for r in w.sw.raw().execute(
             "SELECT data FROM journal WHERE type = 'obligation.observed' ORDER BY id")]], [("open", "held"), ("held", "released")])
    C.check("rounds: two that changed something, a third that found nothing more to do", rep["rounds"], 3)
    w.close()


@case("B6 a foreign / look-alike object keeps the obligation unknown (blocking), is never removed; reassignment stays refused")
def _():
    w = RW()
    c = w.open("container", "b6")
    w.fake.script("POST", r"/containers/create", FD.status(500))
    try:
        w.create("container", "b6")
    except Exception:  # noqa: BLE001
        pass
    fid = w.foreign("b6", {"owner": "somebody"})
    rep = w.reconcile()
    C.check("unknown", w.state(c)[0], "unknown")
    C.check("reported with ownership_mismatch", [(o["state"], o.get("code")) for o in rep["obligations"] if o["obligation_id"] == c], [("unknown", "ownership_mismatch")])
    C.check("untouched", (w.get("container", fid) is not None, deletes(w.fake)), (True, []))
    C.check("complete refused (blocking)", refused(lambda: w.s.complete(request_id="c6", task_id=w.k["task_id"], holder="w",
            token=w.k["token"], outcome="failed")), "resource_obligation_open")
    w.close()


@case("B7 refusals happen BEFORE anything is sealed: no inspector, retired runtime, wrong node, expired D_v")
def _():
    w = RW()
    w.open("container", "b7")
    OB._unregister_for_tests()
    C.check("no inspector registered", refused(lambda: w.reconcile()), "inspector_unregistered")
    C.check("  nothing sealed", (seal_file(w), seal_rows(w)), (False, []))
    w.install()
    C.check("another node's binding", refused(lambda: w.reconcile(node_digest="e" * 64)), "wrong_node")
    C.check("D_v already over (a sleep/wake jump)", refused(lambda: w.reconcile(deadline_s=0)), "timeout")
    C.check("  still nothing sealed", (seal_file(w), seal_rows(w)), (False, []))
    w.rt.retire(authorized_by="admin", evidence_class="state_destroyed_observed", evidence_ref="t", confirm_runtime=w.rid, stores=[],
                observers=R.Observers(processes=lambda: [], persistent_state=lambda: None, decommission=lambda: None))
    C.check("a retired runtime", refused(lambda: w.reconcile()), "runtime_retired")
    C.check("  nothing sealed, nothing sent", (seal_file(w), seal_rows(w), len(deletes(w.fake))), (False, [], 0))
    w.close()


@case("B9 a verifier whose D_v is already over creates nothing at all: not even the attempt directory")
def _():
    w = RW()
    w.open("container", "b9")
    adir = os.path.join(w.runs, w.run, w.attempt)
    C.check("no controller ever ran: no attempt directory", os.path.exists(adir), False)
    C.check("timeout", refused(lambda: w.reconcile(deadline_s=0)), "timeout")
    C.check("and still no attempt directory, no seal", (os.path.exists(adir), seal_rows(w)), (False, []))
    w.close()


@case("B10 a converged attempt reconciles to a no-op: no seal, no pass, no request")
def _():
    w = RW()
    c = w.open("container", "b10")
    w.create("container", "b10")
    w.reconcile()
    C.check("released", w.state(c)[0], "released")
    before = (len(w.fake.seen()), len(seal_rows(w)))
    rep = w.reconcile()
    C.check("nothing to do: no seal id, zero rounds, no daemon request", (rep["seal_id"], rep["rounds"], len(w.fake.seen()) - before[0]), (None, 0, 0))
    w.close()


@case("B8 an attempt with no obligations (0 resources) reconciles to an empty report, no daemon request is needed")
def _():
    w = RW()
    before = len(mutating(w.fake))
    rep = w.reconcile()
    C.check("empty", (rep["obligations"], len(mutating(w.fake)) - before), ([], 0))
    w.close()


# ═══ C. read-only inspection vs reconcile (plan §7.5, M9; AC-13.5) ════════════════════════════════
def tree(path):
    out = {}
    for dp, dns, fns in os.walk(path):
        for n in dns + fns:
            full = os.path.join(dp, n)
            st = os.lstat(full)
            out[os.path.relpath(full, path)] = (st.st_size, st.st_mtime_ns, st.st_ino)
    return out


def store_dump(w):
    raw = w.sw.raw()
    out = {}
    for t in ("resource_obligations", "attempt_seals", "attempt_bindings", "journal", "tasks", "attempts", "runs"):
        out[t] = [tuple(r) for r in raw.execute("SELECT * FROM %s ORDER BY rowid" % t)]
    raw.close()
    return out


@case("C1 inspection is read-only: no store write, no lock, no seal, no journal line, no Docker mutation; it reports the facts")
def _():
    w = RW()
    held = w.open("container", "c1-held")
    w.create("container", "c1-held")
    confirm(w)
    unk = w.open("container", "c1-unk")
    w.lose("container", "c1-unk")
    vol = w.open("volume", "c1-vol")
    w.lose("volume", "c1-vol")
    before_store, before_tree, before_req = store_dump(w), tree(os.path.join(w.runs, w.run, w.attempt)), len(w.fake.seen())
    rep = RC.inspect_attempt(w.s, w.run, w.attempt, env=w.env())
    f = {o["obligation_id"]: o for o in rep["obligations"]}
    C.check("held container is present, the unknown one absent, the volume absent", (f[held]["object"], f[unk]["object"], f[vol]["object"]),
            ("present", "absent", "absent"))
    C.check("the create record is reported", (f[unk]["create"], f[held]["create"]["sent"]), ({"sent": True, "outcome": "unknown"}, True))
    C.check("not sealed", rep["sealed"], False)
    C.check("the store is byte-for-byte what it was", store_dump(w), before_store)
    C.check("the attempt directory is untouched (no seal, no new journal line, same locks)", tree(os.path.join(w.runs, w.run, w.attempt)), before_tree)
    C.check("the daemon got reads only", [r["method"] for r in w.fake.seen()[before_req:] if r["method"] not in ("GET", "HEAD")], [])
    w.close()


@case("C2 inspection reports tombstone_lost and untracked (a late original), blocking and unblocking nothing")
def _():
    w = RW()
    c = w.open("container", "c2")
    w.lose("container", "c2")
    w.reconcile()
    t = w.tombstones()[0]
    cc = T.docker_client(w.fake.path, allow_unfenced=True)
    cc.negotiate()
    cc.container_remove(t["object_id"])                                       # prune: forbidden on WellForge runtimes
    orig = cc.container_create("c2", {"Image": w.image, "Labels": w.labels("n-c2")})["Id"]
    before = store_dump(w)
    rep = RC.inspect_attempt(w.s, w.run, w.attempt, env=w.env())
    f = {o["obligation_id"]: o for o in rep["obligations"]}
    C.check("flags", sorted(f[t["obligation_id"]]["flags"]), sorted(["tombstone_lost", "untracked:" + orig]))
    C.check("nothing changed, the original untouched", (store_dump(w), w.get("container", orig) is not None), (before, True))
    w2 = w.reconcile()
    C.check("a reconcile reports the same flags and releases nothing without a barrier",
            ([o["state"] for o in w2["obligations"] if o["obligation_id"] == t["obligation_id"]],
             sorted(sum([o["flags"] for o in w2["obligations"] if o["obligation_id"] == t["obligation_id"]], []))),
            (["held"], sorted(["awaiting_barrier", "tombstone_lost", "untracked:" + orig])))
    w.close()


@case("C5 inspection reports the barrier as the journal shows it (a reboot) without acting on it")
def _():
    w = RW()
    c = w.open("container", "c5")
    w.lose("container", "c5")
    w.reconcile()
    before = store_dump(w)
    rd = BootReader()
    rd.boot = "boot-after-reboot"
    rep = RC.inspect_attempt(w.s, w.run, w.attempt, env=w.env(reader=rd))
    C.check("barrier proven (a), reported only", (rep["barrier"]["proven"], rep["barrier"]["kind"]), (True, "node_reboot"))
    C.check("no tombstone was touched", ([x["state"] for x in w.tombstones()], store_dump(w), deletes(w.fake)), (["held"], before, []))
    rep = RC.inspect_attempt(w.s, w.run, w.attempt, env=w.env())
    C.check("without a reboot or a recorded canary: not proven, and inspection records no canary", (rep["barrier"]["proven"],
            len([e for e in w.ctl_journal() if e.get("ev") == "barrier.canary"])), (False, 0))
    w.close()


@case("C6 inspection of a NETWORK tombstone reads the network (present), not a container: no false tombstone_lost")
def _():
    w = RW()
    c = w.open("network", "c6-net")
    w.lose("network", "c6-net")
    w.reconcile()
    t = w.tombstones()[0]
    rep = RC.inspect_attempt(w.s, w.run, w.attempt, env=w.env())
    f = {o["obligation_id"]: o for o in rep["obligations"]}
    C.check("present, no flags", (f[t["obligation_id"]]["object"], f[t["obligation_id"]]["flags"]), ("present", []))
    w.close()


@case("C7 a host_process_group is settled from process identity (T13a), not from the daemon: with no identity recorded it is unknown and blocking; inspection asks the daemon nothing about it")
def _():
    w = RW()
    h = w.open("host_process_group", "c7-hpg")
    before = len(w.fake.seen())
    rep = w.reconcile()
    C.check("unknown (the inspector could not conclude), remaining: unverifiable", ([o["state"] for o in rep["obligations"]], [o.get("remaining") for o in rep["obligations"]]),
            (["unknown"], ["unverifiable"]))
    ins = RC.inspect_attempt(w.s, w.run, w.attempt, env=w.env())
    C.check("inspection reports nothing about it and asked the daemon nothing about it", ([o["object"] for o in ins["obligations"]],
            [r["path"] for r in w.fake.seen()[before:] if "containers/json" in r["path"] or "networks" in r["path"]]), ([None], []))
    w.close()


@case("C3 inspection of an attempt in a historical run is refused; reconcile never touches one")
def _():
    w = RW()
    path = os.path.join(HERE, "fixtures", "forgerun", "v2-trace.json")
    rid = w.s.import_trace(path, request_id="imp-1")
    run_id = rid.get("run_id") or rid["runs"][0]
    C.check("inspect: historical_readonly", refused(lambda: RC.inspect_attempt(w.s, run_id, "att-x", env=w.env())), "historical_readonly")
    C.check("reconcile: historical_readonly", refused(lambda: RC.reconcile_attempt(w.s, run_id, "att-x", authorized_by="admin",
            request_id="h1", env=w.env(), inspector=w.ins)), "historical_readonly")
    w.close()


@case("C4 an attempt of a CLOSED run is reconciled without reopening it (blocking obligations built with the G5 trigger dropped once)")
def _():
    w = RW()
    c = w.open("container", "c4")
    w.create("container", "c4")
    raw = w.sw.raw()
    FT.without_trigger(raw, "g5_close", lambda: raw.execute("UPDATE runs SET state = 'closed' WHERE run_id = ?", (w.run,)))
    raw.close()
    w.reconcile()
    C.check("released", w.state(c)[0], "released")
    C.check("the run is still closed, untouched otherwise", w.sw.raw().execute("SELECT state FROM runs WHERE run_id = ?", (w.run,)).fetchone()[0], "closed")
    w.close()


# ═══ D. a real controller process: its death, its freeze, a held request (plan §5.2, §8.7) ════════════
def spawn_ctl(w, steps, bar=None, ignore_term=False):
    """A real driver process as the attempt's controller (its own session: a process-group leader)."""
    bdir = os.path.join(w.dir, uniq("bar"))
    os.makedirs(bdir, mode=0o700)
    barriers = {n: DR.Barrier(bdir, n, create=True) for n in (bar or [])}
    cfg = {"runs_root": w.runs, "run": w.run, "attempt": w.attempt, "bar": bdir, "sock": w.fake.path, "image": w.image,
           "result": os.path.join(bdir, "res.json"), "scenario": "controller", "fake_clock": True, "steps": steps}
    cfg["ignore_sigterm"] = ignore_term
    p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--ctl", json.dumps(cfg)], start_new_session=True,
                         close_fds=True)
    CHILDREN.append(p)
    w.procs[p.pid] = (p, not ignore_term)
    for b in barriers.values():
        b.proc = p
    return p, barriers


@case("D1 a controller stuck in a held create: reconcile terminates it (verified), seals, tombstones the name; the late original is a 409")
def _():
    w = RW()
    c = w.open("container", "d1")
    gate = FD.Barrier()
    w.fake.script("POST", r"/containers/create", FD.delay(gate))
    p, _b = spawn_ctl(w, [{"do": "create", "name": "d1", "nonce": "n-d1"}])
    C.true("the controller's create is held at the daemon", gate.wait_arrived(30))
    rep = w.reconcile()
    C.true("the controller process is gone (terminated by the verifier, not by us)", p.poll() is not None)
    C.check("with SIGTERM, never SIGKILL", sorted(set(w.signal_ops.sent)), [int(signal.SIGTERM)])
    C.check("the verifier verified it dead", rep["controller"]["dead"], True)
    C.check("sealed once; the original never_created behind a tombstone", (len(seal_rows(w)), w.state(c)[0], [t["state"] for t in w.tombstones()]),
            (1, "never_created", ["held"]))
    gate.release()                                                     # the held original now reaches the daemon
    C.check("the original lost the name: 409, no object of its nonce", ([x for x in w.fake.containers.values() if x["Labels"].get("wf.nonce") == "n-d1"],
            w.fake.names.get("d1") == w.tombstones()[0]["object_id"]), ([], True))
    w.close()


@case("D2 the barrier canary: retained at first, a kill of the daemon (255) after the controller's death releases the tombstone")
def _():
    w = RW()
    c = w.open("container", "d2")
    gate = FD.Barrier()
    w.fake.script("POST", r"/containers/create", FD.delay(gate))
    p, _b = spawn_ctl(w, [{"do": "create", "name": "d2", "nonce": "n-d2"}])
    gate.wait_arrived(30)
    w.reconcile()
    t = w.tombstones()[0]
    gate.release()
    rep = w.reconcile()
    C.check("second pass: still held; a barrier canary is journaled", ([x["state"] for x in w.tombstones()],
            len([e for e in w.ctl_journal() if e.get("ev") == "barrier.canary"])), (["held"], 1))
    w.fake.restart("kill")
    rep = w.reconcile()
    row = [x for x in w.tombstones()][0]
    C.check("third pass: released with a barrier_ref naming the canary's 255", (row["state"], (row["barrier_ref"] or "").startswith("canary:")), ("released", True))
    C.check("the tombstone object is gone, by id", (w.get("container", t["object_id"]), t["object_id"] in [x["path"].rsplit("/", 1)[-1] for x in deletes(w.fake)]), (None, True))
    C.check("the original stays never_created", w.state(c)[0], "never_created")
    w.close()


@case("D3 a frozen controller (SIGSTOP, SIGTERM unanswered) is not dead: the tombstone is retained however the daemon behaves")
def _():
    w = RW()
    c = w.open("container", "d3")
    w.fake.script("POST", r"/containers/create", FD.reset_before_request_body())
    p, bars = spawn_ctl(w, [{"do": "create", "name": "d3", "nonce": "n-d3"}, {"do": "pause", "name": "stay"}], bar=["stay"],
                        ignore_term=True)
    bars["stay"].wait_arrived(30)
    os.kill(p.pid, signal.SIGSTOP)
    rep = w.reconcile()
    C.check("the controller is not verified dead", rep["controller"]["dead"], False)
    C.check("it was asked with SIGTERM and never escalated to SIGKILL", sorted(set(w.signal_ops.sent)), [int(signal.SIGTERM)])
    C.check("a tombstone was still established; retained", ([x["state"] for x in w.tombstones()], w.state(c)[0]), (["held"], "never_created"))
    w.fake.restart("kill")
    w.reconcile()
    w.fake.restart("kill")
    w.reconcile()
    C.check("no canary was ever recorded, the tombstone is still held and present", (len([e for e in w.ctl_journal() if e.get("ev") == "barrier.canary"]),
            [x["state"] for x in w.tombstones()], w.get("container", w.tombstones()[0]["object_id"]) is not None), (0, ["held"], True))
    os.kill(p.pid, signal.SIGKILL)                                     # an operator's kill -9 (a stopped process dies of it)
    p.wait(30)
    w.reconcile()
    w.fake.restart("kill")
    w.reconcile()
    C.check("once it is dead, a canary observed after its death and then killed releases the tombstone", [x["state"] for x in w.tombstones()], ["released"])
    w.close()


@case("D4 barrier (a): the node's boot session changed - every issuing controller's boot is gone: released on the next pass, no canary needed")
def _():
    w = RW()
    c = w.open("container", "d4")
    w.lose("container", "d4")
    w.reconcile()
    t = w.tombstones()[0]
    rd = BootReader()
    rd.boot = "boot-after-reboot"
    rep = w.reconcile(reader=rd, roles=F.ProcessRoles(rd))
    C.check("barrier (a): the tombstone is released", (rep["controller"]["boot_changed"], [x["state"] for x in w.tombstones()]), (True, ["released"]))
    C.check("with a node_reboot barrier_ref, no canary journaled", ((w.tombstones()[0]["barrier_ref"] or "").startswith("node_reboot:"),
            len([e for e in w.ctl_journal() if e.get("ev") == "barrier.canary"])), (True, 0))
    w.close()


@case("D5 a delayed START of a container that reconcile removes: the daemon answers 404 on the removed id, nothing starts (FE E12 T4)")
def _():
    w = RW()
    c = w.open("container", "d5")
    cid = w.foreign("d5", w.labels("n-d5"))                 # created (as the controller would), then confirmed
    confirm(w)
    C.check("held", w.state(c)[0], "held")
    gate = FD.Barrier()
    w.fake.script("POST", r"/containers/" + cid + r"/start", FD.delay(gate))
    p, _b = spawn_ctl(w, [{"do": "start", "cid": cid}])
    C.true("the controller's start is held at the daemon", gate.wait_arrived(30))
    rep = w.reconcile()
    C.check("the container was removed by id and released; the controller is gone", (w.state(c)[0], w.get("container", cid), p.poll() is not None),
            ("released", None, True))
    gate.release()
    C.check("the late start reached nothing: no start was executed, no container exists", (w.fake.executed("POST", r"/containers/%s/start" % cid), cid in w.fake.containers),
            ([], False))
    w.close()


# ═══ E. no reassignment while anything may still act (G1/G4 + recovery; plan §7.2, §7.5) ═════════════
def task_state(w):
    t = [x for x in w.s.get_run(w.run)["tasks"] if x["task_id"] == w.k["task_id"]][0]
    return (t["state"], t["state_reason"])


def recover(w, **kw):
    return w.s.recover(request_id=uniq("recov"), session_probe=lambda ex: ("ended", {"state": "failed"}), **kw)


@case("E1 an unsettleable obligation keeps the task from ready; once reconcile settles it, recovery makes it ready (the gates agree)")
def _():
    w = RW()
    c = w.open("container", "e1")
    w.fake.script("POST", r"/containers/create", FD.status(500))
    try:
        w.create("container", "e1")
    except Exception:  # noqa: BLE001
        pass
    fid = w.foreign("e1", {"owner": "x"})
    w.reconcile()
    w.sw.clock.advance(86400 + 600)
    recover(w)
    C.check("expired lease, an unknown obligation: recovery_required(resource_unreconciled)", task_state(w), ("recovery_required", "resource_unreconciled"))
    cc = T.docker_client(w.fake.path, allow_unfenced=True)
    cc.negotiate()
    cc.container_remove(fid)                                     # the squatter is removed by its owner
    w.reconcile()
    C.check("the name is free: tombstoned, never_created", (w.state(c)[0], [t["state"] for t in w.tombstones()]), ("never_created", ["held"]))
    recover(w)
    C.check("now ready (a tombstone blocks nothing)", task_state(w), ("ready", None))
    w.close()


@case("E2 recover(reconcile_resources=True) without a bound inspection context observes nothing and sends nothing (explicit uncertainty)")
def _():
    w = RW()
    c = w.open("container", "e2")
    w.create("container", "e2")
    confirm(w)
    w.sw.clock.advance(86400 + 600)
    before = len(mutating(w.fake))
    rep = recover(w, reconcile_resources=True, authorized_by="ops")
    C.check("held stays held, no Docker request, the task waits", (w.state(c)[0], len(mutating(w.fake)) - before, task_state(w)),
            ("held", 0, ("recovery_required", "resource_unreconciled")))
    w.close()


@case("E3 an attempt sealed in the store without a seal file (a recovery pass) is not adopted: refused before any file or request")
def _():
    w = RW()
    c = w.open("container", "e3")
    w.create("container", "e3")
    OB.seal_attempt(w.s, attempt_id=w.attempt, seal_id="store-only-seal", sealed_by="ops", request_id="so-1")
    before = (seal_file(w), len(mutating(w.fake)))
    C.check("attempt_sealed, reason seal_not_adoptable", (refused(lambda: w.reconcile()), seal_file(w), len(mutating(w.fake)) - before[1]),
            ("attempt_sealed", False, 0))
    w.close()


# ═══ F. completeness: 0 / 1 / 20 / 21 / 100+ resources (AC-10.11, AC-10.9) ════════════════════════════
@case("F1 N crash-after-201 containers + foreign look-alikes: every one released with its id, foreigns untouched, one seal")
def _():
    for n in (0, 1, 20, 21, 100, 103):
        w = RW()
        ids = [w.open("container", "f1-%d" % i) for i in range(n)]
        made = [w.create("container", "f1-%d" % i)["Id"] for i in range(n)]
        look = [w.foreign("f1-look-%d" % i, w.labels("nope-%d" % i)) for i in range(3)] + [w.foreign("plain")]
        rep = w.reconcile()
        C.check("n=%d: all released" % n, sorted(set(w.states(*ids))) if ids else [], ["released"] if ids else [])
        C.check("n=%d: each with its own object id" % n, [w.state(o)[2] for o in ids], made)
        C.check("n=%d: exactly the n objects were deleted, by id; foreigns untouched" % n,
                (sorted(x["path"].rsplit("/", 1)[-1] for x in deletes(w.fake)), [i for i in look if w.get("container", i)]),
                (sorted(made), look))
        C.check("n=%d: sealed once (none for an empty attempt)" % n, len(seal_rows(w)), 1 if n else 0)
        w.close()


@case("F2 a mix at 21: containers, networks, volumes, in every state a crash can leave")
def _():
    w = RW()
    held, openc, lostc, nets, vols = [], [], [], [], []
    for i in range(5):
        held.append(w.open("container", "f2-h%d" % i))
        w.create("container", "f2-h%d" % i)
    confirm(w)
    for i in range(5):
        openc.append(w.open("container", "f2-o%d" % i))
        w.create("container", "f2-o%d" % i)
    for i in range(3):
        lostc.append(w.open("container", "f2-l%d" % i))
        w.lose("container", "f2-l%d" % i)
    for i in range(4):
        nets.append(w.open("network", "f2-n%d" % i))
        w.create("network", "f2-n%d" % i)
    for i in range(4):
        vols.append(w.open("volume", "f2-v%d" % i))
        w.create("volume", "f2-v%d" % i)
    rep = w.reconcile()
    C.check("held/open/created/net/vol released; the lost ones never_created behind a tombstone each",
            (set(w.states(*(held + openc + nets + vols))), w.states(*lostc), len(w.tombstones())), ({"released"}, ["never_created"] * 3, 3))
    C.check("nothing blocks: complete allowed", refused(lambda: w.s.complete(request_id="c-f2", task_id=w.k["task_id"], holder="w", token=w.k["token"], outcome="failed")), None)
    w.close()


@case("F3 a list that cannot be read concludes nothing for ITS obligation only; the rest converge; the next reconcile finishes")
def _():
    w = RW()
    ids = []
    for i in range(4):
        ids.append(w.open("container", "f3-%d" % i))
        w.lose("container", "f3-%d" % i, how="withhold")
    w.fake.script("GET", r"/containers/json", FD.oversize_body(9 * 1024 * 1024), times=1)
    rep = w.reconcile(rounds=1)
    states = w.states(*ids)
    C.check("one round: exactly one is still unknown, the other three are adopted (held)", (sorted(states).count("unknown"), sorted(states).count("held")), (1, 3))
    C.check("nothing was tombstoned or never_created on an unreadable list", (len(w.tombstones()), "never_created" in states), (0, False))
    w.reconcile()
    C.check("the next reconcile settles it", set(w.states(*ids)), {"released"})
    w.close()


# ═══ G. real crashes at named points: every one converges (AC-10.8; plan §14 Interruption) ═══════════════
def crash_world():
    w = RW()
    o = {}
    o["lost"] = w.open("container", "g-lost")
    w.lose("container", "g-lost")
    o["held"] = w.open("container", "g-held")
    w.create("container", "g-held")
    confirm(w)
    o["open"] = w.open("container", "g-open")
    w.create("container", "g-open")
    o["net"] = w.open("network", "g-net")
    w.create("network", "g-net")
    o["vol"] = w.open("volume", "g-vol")
    w.create("volume", "g-vol")
    o["foreign"] = w.foreign("g-look-alike", w.labels("nope"))
    return w, o


def run_child(w, crash_at=None, after=0, store_hook=None):
    cfg = {"repo": w.sw.repo, "state": w.state_dir, "runs": w.runs, "dr": "dr-1", "image": w.image, "run": w.run,
           "attempt": w.attempt, "request_id": uniq("child"), "crash_at": crash_at, "after": after, "store_hook": store_hook,
           "result": os.path.join(w.dir, uniq("child") + ".json")}
    p = subprocess.run([sys.executable, os.path.abspath(__file__), "--child", json.dumps(cfg)], timeout=300)
    return p.returncode


CRASHES = [("fence", "after_flock", 0), ("fence", "after_register", 0), ("fence", "before_seal_guard", 0),
           ("fence", "before_seal_file", 0), ("fence", "seal_file_before_journal", 0), ("fence", "after_seal_file", 0),
           ("fence", "after_seal_row", 0), ("store", "mid_txn_after_event", 0), ("fence", "in_hold", 0),
           ("fence", "in_hold", 3), ("quiesce", "tombstone.opened", 0), ("quiesce", "tombstone.created", 0),
           ("quiesce", "removed.before_verify", 0), ("quiesce", "removed.before_verify", 2),
           ("store", "mid_txn_after_state", 0), ("store", "mid_txn_after_state", 1), ("store", "mid_txn_after_state", 2),
           ("store", "mid_txn_after_event", 3)]


@case("G1 a verifier killed at each named point (fence, quiescer, store transaction): the next verifier converges, no duplicates, no foreign deletion")
def _():
    for layer, point, after in CRASHES:
        w, o = crash_world()
        rc = run_child(w, crash_at=None if layer == "store" else point, after=after, store_hook=point if layer == "store" else None)
        C.check("%s %s#%d: the child really died there" % (layer, point, after), rc, 77)
        rep = w.reconcile()
        C.check("%s %s#%d: converged" % (layer, point, after), (w.states(o["held"], o["open"], o["net"], o["vol"]), w.state(o["lost"])[0],
                [t["state"] for t in w.tombstones()]), (["released"] * 4, "never_created", ["held"]))
        C.check("  one seal (file and record), one tombstone object, the look-alike untouched", (len(seal_rows(w)), seal_file(w),
                len([x for x in w.fake.containers.values() if x["Name"] == "/g-lost"]), w.get("container", o["foreign"]) is not None),
                (1, True, 1, True))
        jr = w.ctl_journal()
        sid = seal_rows(w)[0][1]
        C.check("  r1 A2: ONE seal id everywhere - file, row, and the journal's anchor (adopted when the crash lost it); no corrupt line",
                (seal_file_id(w), sid, any(e.get("ev") == "seal.written" and e.get("seal_id") == sid for e in jr), "corrupt" in [e.get("ev") for e in jr]),
                (sid, sid, True, False))
        again = len(mutating(w.fake))
        w.reconcile()
        C.check("  r1 A2: a further reconcile is a no-op (idempotent: no second seal, no request)", (len(seal_rows(w)), len(mutating(w.fake)) - again), (1, 0))
        C.check("  complete is allowed", refused(lambda: w.s.complete(request_id=uniq("cg"), task_id=w.k["task_id"], holder="w",
                token=w.k["token"], outcome="failed")), None)
        w.close()


# ═══ I. r1 (plan §19 A2/A3): ONE sealing protocol, the worker's; the lease is re-read in the seal step ═════════
def lapse(w):
    """The task's lease has expired on the STORE's clock."""
    w.sw.clock.advance(10 * 86400)


def set_lease(w, expires):
    raw = w.sw.raw()
    raw.execute("UPDATE tasks SET lease_expires_at = ? WHERE task_id = ?", (expires, w.k["task_id"]))
    raw.commit()
    raw.close()


@case("I1 an ACTIVE lease is not sealed over: refused before anything is written or sent (a lease without an expiry is active)")
def _():
    w = RW()
    c = w.open("container", "i1")
    w.create("container", "i1")
    confirm(w)
    n = len(mutating(w.fake))
    x = None
    try:
        w.reconcile(take_over_active_lease=False)
    except WorkerError as e:
        x = e
    C.check("capability_unavailable, reason lease_active, the lease state reported",
            (x and x.code, x and x.detail.get("reason"), x and x.detail.get("lease", {}).get("state")), ("capability_unavailable", "lease_active", "active"))
    C.check("no seal file, no seal row, nothing sent, the obligation untouched", (seal_file(w), seal_rows(w), len(mutating(w.fake)) - n, w.state(c)[0]),
            (False, [], 0, "held"))
    C.check("the cheap pre-check refused before ANY fence activity: the verifier never took ops.lock",
            [e for e in w.ctl_journal() if e.get("ev") == "lock.acquired" and e.get("role") == "verifier"], [])
    # no expiry at all: ACTIVE
    w2 = RW()
    c2 = w2.open("container", "i1b")
    w2.create("container", "i1b")
    confirm(w2)
    set_lease(w2, None)
    x = None
    try:
        w2.reconcile(take_over_active_lease=False)
    except WorkerError as e:
        x = e
    C.check("a NULL lease expiry is active (it never lapses by itself)", (x and x.code, x and x.detail.get("reason")), ("capability_unavailable", "lease_active"))
    C.check("  nothing sealed", (seal_file(w2), seal_rows(w2)), (False, []))
    w.close()
    w2.close()


@case("I2 a LAPSED lease reconciles without any override; the explicit take-over is journaled")
def _():
    w = RW()
    c = w.open("container", "i2")
    w.create("container", "i2")
    confirm(w)
    lapse(w)
    rep = w.reconcile(take_over_active_lease=False)
    C.check("sealed once and settled", (len(seal_rows(w)), seal_file(w), w.state(c)[0], rep["complete"]), (1, True, "released", True))
    C.check("no lease override was recorded", [e for e in w.ctl_journal() if e.get("ev") == "seal.written"][0].get("lease_override"), None)
    w3 = RW()
    c3 = w3.open("container", "i2c")
    w3.create("container", "i2c")
    confirm(w3)
    rep3 = w3.reconcile()                                  # RW's env takes over the (active) lease explicitly
    sw3 = [e for e in w3.ctl_journal() if e.get("ev") == "seal.written"][0]
    C.check("the explicit take-over of an active lease works and is recorded in the seal anchor and the seal file",
            (w3.state(c3)[0], sw3.get("lease_override"), json.load(open(os.path.join(w3.runs, w3.run, w3.attempt, "seal"))).get("lease_override")),
            ("released", True, True))
    w.close()
    w3.close()


@case("I3 the lease is RE-READ inside the seal step, under ops.lock: a lease that became active after the pre-check is not sealed over")
def _():
    w = RW()
    c = w.open("container", "i3")
    w.create("container", "i3")
    confirm(w)
    lapse(w)

    class Reclaim:
        def point(self, name):
            if name == "before_seal_guard":            # after the pre-check said "lapsed", before the seal step reads it
                set_lease(w, "2099-01-01T00:00:00Z")
    w.fence_hooks = Reclaim()
    x = None
    try:
        w.reconcile(take_over_active_lease=False)
    except WorkerError as e:
        x = e
    C.check("refused in the seal step", (x and x.code, x and x.detail.get("reason")), ("capability_unavailable", "lease_active"))
    C.check("nothing was sealed (no file, no row, no seal line) and nothing was sent",
            (seal_file(w), seal_rows(w), [e for e in w.ctl_journal() if e.get("ev", "").startswith("seal")], len(deletes(w.fake))), (False, [], [], 0))
    C.check("the lock was released (a later verifier is not blocked)", w.ctl_journal()[-1].get("ev"), "lock.released")
    w.fence_hooks = None
    lapse(w)
    set_lease(w, "2000-01-01T00:00:00Z")
    w.reconcile(take_over_active_lease=False)
    C.check("once the lease has lapsed for real the next reconcile seals and converges", (len(seal_rows(w)), w.state(c)[0]), (1, "released"))
    w.close()


@case("I4 the worker consumes the store's READ-ONLY report: nothing to reconcile seals nothing; recover only reports; the worker is the one sealer")
def _():
    w = RW()
    c = w.open("container", "i4")
    w.create("container", "i4")
    confirm(w)
    lapse(w)
    rep = recover(w, reconcile_resources=True, authorized_by="admin")
    C.check("recover(reconcile_resources=True) names the attempt as requiring the worker and drops its old `reconciled` key",
            ("reconciled" in rep["obligations"], [x["attempt_id"] for x in rep["obligations"]["requires_worker_reconciliation"]]),
            (False, [w.attempt]))
    store_rep = OB.reconcile_attempt(w.s, w.run, w.attempt, authorized_by="admin", request_id=uniq("rep"))
    C.check("the store's report says the worker must reconcile, and sealed nothing",
            (store_rep["requires_worker_reconciliation"], store_rep["protocol"], store_rep["lease"]["state"], seal_rows(w), seal_file(w)),
            (True, "forgeworker.reconcile_attempt", "lapsed", [], False))
    out = w.reconcile(take_over_active_lease=False)
    after = OB.reconcile_attempt(w.s, w.run, w.attempt, authorized_by="admin", request_id=uniq("rep"))
    C.check("the worker's seal file and the store's seal row are one seal (the report shows it)",
            (seal_file_id(w), after["seal"]["seal_id"], out["seal_id"]), (seal_file_id(w), seal_file_id(w), seal_file_id(w)))
    C.check("and the attempt no longer requires reconciliation", (after["requires_worker_reconciliation"], after["outcome"]),
            (False, "nothing_to_reconcile"))
    n_files, n_rows = seal_file(w), len(seal_rows(w))
    out2 = w.reconcile(take_over_active_lease=False)
    C.check("an attempt with nothing left to reconcile seals nothing more and sends nothing", (out2["seal_id"], out2["rounds"], len(seal_rows(w)), n_rows, n_files),
            (None, 0, 1, 1, True))
    w.close()


@case("I5 reconcile_attempt is non-interactive: no TTY, no prompt, no stdin (WF-009 invokes it unattended)")
def _():
    import re as _re
    src_dir = os.path.join(T.SCRIPTS, "forgeworker")
    hits = []
    for fn in sorted(os.listdir(src_dir)):
        if fn.endswith(".py"):
            for i, ln in enumerate(open(os.path.join(src_dir, fn), encoding="utf-8"), 1):
                code = ln.split("#", 1)[0]
                if _re.search(r"\binput\s*\(|getpass|isatty|/dev/tty|termios|ttyname|sys\.stdin|readline\(\)", code) and "self.fp.readline" not in code:
                    hits.append((fn, i, ln.strip()[:60]))
    C.check("no forgeworker module reads a terminal or stdin", hits, [])
    w = RW()
    c = w.open("container", "i5")
    w.create("container", "i5")
    confirm(w)
    cfg = {"repo": w.sw.repo, "state": w.state_dir, "runs": w.runs, "dr": "dr-1", "image": w.image, "run": w.run,
           "attempt": w.attempt, "request_id": uniq("nt"), "crash_at": None, "after": 0, "store_hook": None,
           "result": os.path.join(w.dir, uniq("nt") + ".json")}
    env = {k: v for k, v in os.environ.items() if k not in ("TERM", "SSH_TTY", "TTY")}
    p = subprocess.run([sys.executable, os.path.abspath(__file__), "--child", json.dumps(cfg)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, env=env, timeout=300)
    res = json.load(open(cfg["result"])) if os.path.exists(cfg["result"]) else {"no_result": True}
    C.check("a detached child (no controlling terminal, stdin /dev/null, no TERM) reconciles to completion",
            (p.returncode, res.get("ok"), res.get("complete"), w.state(c)[0], len(seal_rows(w))), (0, True, True, "released", 1))
    w.close()


@case("I6 C2 end to end through the real store: a tombstone whose create the daemon refused (the original landed) ends `unused`, the original released")
def _():
    w = RW()
    c = w.open("container", "i6")
    w.lose("container", "i6", how="reset")                           # an unknown create, nothing executed
    box = {}

    class Land:
        def point(self, name):
            if name == "tombstone.before_create":
                cc = T.docker_client(w.fake.path, allow_unfenced=True)
                cc.negotiate()
                box["id"] = cc.container_create("i6", {"Image": w.image, "Labels": w.labels("n-i6")})["Id"]
    w.quiesce_hooks = Land()
    rep = w.reconcile()
    tombs = w.tombstones()
    C.check("the original was adopted (round 1) and removed by id (round 2): released", (w.state(c)[0], w.state(c)[2] == box["id"]), ("released", True))
    C.check("the tombstone obligation is terminal `unused`, with the closed evidence recorded; it is not `removed`/`released`",
            [(t["state"], t["barrier_ref"], t["object_id"]) for t in tombs], [("unused", None, None)])
    ev = json.loads(tombs[0]["evidence"])
    C.check("  evidence: tombstone_unused / create_refused_name_taken / the original's id / operations_concluded",
            (ev["finding"][0], ev["finding"][1]["basis"], ev["finding"][1]["conflicting_id"], ev["finding"][1]["operations_concluded"]),
            ("tombstone_unused", "create_refused_name_taken", box["id"], True))
    C.check("  no tombstone object ever existed on the daemon, nothing but the original was deleted",
            ([x for x in w.fake.containers.values() if (x.get("Labels") or {}).get("wf.role") == "tombstone"], [d["path"].split("/")[-1] for d in deletes(w.fake)][-1:]),
            ([], [box["id"]]))
    C.check("  the report is complete and lists no remaining tombstone", (rep["complete"], [o for o in rep["obligations"] if o.get("remaining")]), (True, []))
    C.check("  a later reconcile finds nothing to do", (w.reconcile()["rounds"], len(seal_rows(w))), (0, 1))
    w.close()


# ═══ H. the inspector protocol, sleep/wake, continuity (plan §7.4, §8.5, §8.9) ═══════════════════════
class Other:
    def observe(self, snapshot, *, mode, authority, deadline):
        return []


@case("H1 the inspector is the registered one, once: another registered inspector (or none) refuses before sealing")
def _():
    w = RW()
    w.open("container", "h1")
    OB._unregister_for_tests()
    OB.register_inspector(Other())
    C.check("someone else's inspector is registered", (refused(lambda: w.reconcile()), seal_file(w), seal_rows(w)), ("inspector_unregistered", False, []))
    C.check("a second registration is refused (once per process)", refused(lambda: OB.register_inspector(Other())), "conflict")
    w.close()


@case("H2 an inspection holding another seal, or no bound context, observes nothing: nothing changes, nothing is sent")
def _():
    w = RW()
    c = w.open("container", "h2")
    w.create("container", "h2")
    confirm(w)
    snap = OB.inspect_attempt(w.s, w.run, w.attempt)
    ctx = INS.Context(runtime=w.rt, client=w.read_client, seal_id="mine", fence=object())
    with w.ins.bind(w.attempt, ctx):
        C.check("a verifier authority with another seal id", refused(lambda: w.ins.observe(snap, mode="reconcile",
                authority=OB.Verifier("someone-elses", "x"), deadline=0)), "attempt_sealed")
    C.check("no context bound", refused(lambda: w.ins.observe(snap, mode="reconcile", authority=OB.Verifier("s", "x"), deadline=0)),
            "capability_unavailable")
    OB.seal_attempt(w.s, attempt_id=w.attempt, seal_id="s", sealed_by="x", request_id="h2-s")
    before = (w.state(c), len(mutating(w.fake)))
    rep = OB.observe(w.s, w.attempt, mode="reconcile", authority=OB.Verifier("s", "x"), request_id="h2-o")
    C.check("observe reports the inspector's failure; the obligation is untouched and nothing was sent", (rep["inspector"]["error"],
            (w.state(c), len(mutating(w.fake)))), ("WorkerError", before))
    w.close()


@case("H3 a jump of the sleep-inclusive clock past D_v after the seal and before a mutation: the fence refuses, nothing is sent; the next verifier converges")
def _():
    w = RW()
    ids = [w.open("container", "h3-%d" % i) for i in range(3)]
    for i in range(3):
        w.create("container", "h3-%d" % i)
    confirm(w)

    class Jump:
        def point(self, name):
            if name == "in_hold":
                w.clock.advance(100000)               # the machine slept
    w.fence_hooks = Jump()
    rep = w.reconcile()
    C.check("sealed, but no removal was sent and nothing was concluded: the obligation that met the jump is unknown, the rest untouched",
            (len(seal_rows(w)), len(deletes(w.fake)), sorted(w.states(*ids))), (1, 0, ["held", "held", "unknown"]))
    w.fence_hooks = None
    w.reconcile()
    C.check("the next verifier (fresh D_v) adopts the seal and converges", (w.states(*ids), len(seal_rows(w))), (["released"] * 3, 1))
    w.close()


@case("H4 continuity lost (another daemon behind the endpoint): nothing is concluded or sent; restored, the obligations converge")
def _():
    w = RW()
    ids = [w.open("container", "h4-%d" % i) for i in range(2)]
    for i in range(2):
        w.create("container", "h4-%d" % i)
    confirm(w)
    real = w.fake.daemon_id
    w.fake.daemon_id = "another-daemon"
    before = len(mutating(w.fake))
    rep = w.reconcile()
    C.check("unknown (continuity_lost), nothing removed", (w.states(*ids), len(mutating(w.fake)) - before,
            sorted(set(o.get("code") for o in rep["obligations"]))), (["unknown"] * 2, 0, ["continuity_lost"]))
    w.fake.daemon_id = real
    w.reconcile()
    C.check("restored: released", w.states(*ids), ["released"] * 2)
    w.close()


@case("H5 elapsed time is never evidence: a clock jump of days between passes concludes nothing about an unknown create")
def _():
    w = RW()
    c = w.open("container", "h5")
    w.fake.script("GET", r"/containers/json", FD.oversize_body(9 * 1024 * 1024), times=50)
    w.lose("container", "h5", how="withhold")
    w.clock.advance(10 ** 7)
    w.t[0] += 10 ** 7
    w.reconcile(rounds=1)
    C.check("still unknown: no never_created from a timeout, a gap or absence", (w.state(c)[0], len(w.tombstones())), ("unknown", 0))
    w.close()


@case("H6 authorization is required and recorded; a blank one is refused before anything is read")
def _():
    w = RW()
    w.open("container", "h6")
    C.raises_exc("blank authorized_by", ValueError, lambda: RC.reconcile_attempt(w.s, w.run, w.attempt, authorized_by=" ",
                 request_id="h6", env=w.env(), inspector=w.ins))
    w.reconcile(authorized_by="alice")
    C.check("the seal row records who", seal_rows(w)[0][2], "alice")
    w.close()


@case("H7 uncertainty is scoped: an unknown obligation blocks ITS task only; another task of the run completes (AC-14.7)")
def _():
    w = RW()
    c = w.open("container", "h7")
    w.fake.script("POST", r"/containers/create", FD.status(500))
    try:
        w.create("container", "h7")
    except Exception:  # noqa: BLE001
        pass
    w.foreign("h7", {"owner": "x"})
    w.reconcile()
    k2 = w.sw.lease()                                         # a second task of the same run, no obligations
    C.check("unknown on the first task", w.state(c)[0], "unknown")
    C.check("the first task cannot complete", refused(lambda: w.s.complete(request_id="h7a", task_id=w.k["task_id"], holder="w",
            token=w.k["token"], outcome="failed")), "resource_obligation_open")
    C.check("the second task completes", refused(lambda: w.s.complete(request_id="h7b", task_id=k2["task_id"], holder="w",
            token=k2["token"], outcome="failed")), None)
    w.close()


@case("H8 an observation is revalidated at commit: an obligation that moved under the inspector is rejected (journaled), then converges")
def _():
    w = RW()
    c = w.open("container", "h8")
    w.create("container", "h8")
    confirm(w)
    raw_path = w.s.location.path

    class Move:
        def point(self, name):
            if name == "removed.before_verify" and not getattr(self, "done", False):
                self.done = True
                conn = FT.raw_conn(raw_path)
                conn.execute("UPDATE resource_obligations SET state = 'unknown', revision = revision + 1 WHERE obligation_id = ?", (c,))
                conn.close()
    w.quiesce_hooks = Move()
    rep = w.reconcile()
    rejected = [json.loads(r[0]) for r in w.sw.raw().execute("SELECT data FROM journal WHERE type = 'obligation.rejected'")]
    C.check("the stale observation was rejected and journaled", [(x["obligation_id"], x["reason"]) for x in rejected], [(c, "revision_changed")])
    C.check("and the next round converged to released", w.state(c)[0], "released")
    w.close()


# ═══ J. host process groups (T13a; plan §7.2, §8.4, §8.10, AC-7.2): the verifier from process identity, never from absence ═══
HOST_NAME = "wf-wrk-hhhhhhhh-n"
LEAD_SRC = "import subprocess,sys\nc=subprocess.Popen([sys.executable,'-c','import sys;sys.stdin.read()'],stdin=%d,start_new_session=True)\nprint(c.pid,flush=True)\nsys.stdin.read()\n"
LEAD_PLAIN = "import sys\nprint(0,flush=True)\nsys.stdin.read()\n"
HOST_FDS = []
HOST_PROCS = []


def host_signals(w):
    w.signal_ops = KillOps(w)
    return w.signal_ops


def host_worker(w, escape=False):
    """A REAL worker: a leader of its own session and group that blocks on its stdin (no timer). With `escape`, it first starts a child that
    calls setsid (its own session and group) and prints its pid. Returns (popen, leader identity, escaped child's pid or None)."""
    # the escaped child reads a pipe whose write end THIS process holds, so it does not see EOF when its leader dies
    host_signals(w)
    r, wfd = os.pipe()
    HOST_FDS.append(wfd)
    src = LEAD_SRC % r if escape else LEAD_PLAIN
    p = subprocess.Popen([sys.executable, "-c", src], stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True, close_fds=True, pass_fds=(r,))
    os.close(r)
    HOST_PROCS.append(p)
    child = int(p.stdout.readline())              # blocks until the leader has started its child: deterministic
    w.procs[p.pid] = (p, True)                    # KillOps blocks until a signalled group leader is reaped
    return p, procid.identity_of(p.pid), child


def host_tree(w, ident, pairs=None, name=HOST_NAME):
    CN.CancelLedger(os.path.join(w.runs, w.run, w.attempt), allow_sticky=True).write_tree(name, ident, pairs or [(ident.pid, ident.start_time)])


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_gone(pid, limit=30.0):
    """The pid is not a process any more (an orphan is reaped by init/launchd, not by us): poll on an Event, bounded."""
    import time
    end, ev = time.monotonic() + limit, threading.Event()
    while alive(pid):
        if time.monotonic() > end:
            return False
        ev.wait(0.01)
    return True


def host_confirm(w, live):
    ctx = INS.Context(runtime=w.rt, client=w.read_client, host=Q.HostEvidence(live=live, tree=lambda: None))
    with w.ins.bind(w.attempt, ctx):
        return OB.observe(w.s, w.attempt, mode="confirm", authority=OB.Controller(w.k["holder"], w.k["token"]), request_id=uniq("conf"))


@case("J1 confirm (the controller): created(id) from the leader it started -> held; present while it runs; removed only when the group is proven gone -> released")
def _():
    w = RW()
    oid = w.open("host_process_group", HOST_NAME)
    p, ident, _c = host_worker(w)
    host_confirm(w, {HOST_NAME: ident})
    C.check("held, the identity (boot, pid, start time) recorded as the object id", (w.state(oid)[0], w.obligations()[oid]["object_id"]), ("held", Q.host_group_id(ident)))
    host_confirm(w, {HOST_NAME: ident})
    C.check("the leader is running: present, still held, still blocking", (w.state(oid)[0], oid in [r for r in w.obligations() if w.state(r)[0] in ("open", "held", "unknown")]), ("held", True))
    os.killpg(p.pid, signal.SIGKILL)
    p.wait(30)
    host_confirm(w, {HOST_NAME: ident})
    expect = "released" if sys.platform.startswith("linux") else "unknown"
    C.check("the leader reaped: released where the group can be proven gone (Linux), unknown on macOS (the remainder cannot be scanned)", w.state(oid)[0], expect)
    w.close()


@case("J2 confirm never settles from nothing: an open obligation with no recorded identity is unknown (not released, not never_created); a held one never leaves `held` for `released` while a recorded child lives")
def _():
    w = RW()
    oid = w.open("host_process_group", HOST_NAME)
    host_confirm(w, {})
    C.check("no identity recorded: unknown", w.state(oid)[0], "unknown")
    w.close()


@case("J3 reconcile_attempt kills a live host group (verified killpg of the recorded leader) and releases it; the second round settles what the first adopted")
def _():
    w = RW()
    oid = w.open("host_process_group", HOST_NAME)
    p, ident, _c = host_worker(w)
    host_tree(w, ident)                              # the controller died after the launch was recorded and before `confirm`
    rep = w.reconcile(host_platform=sys.platform)
    C.check("the inspector answered (no error)", rep["inspector"], None)
    expect = "released" if sys.platform.startswith("linux") else "unknown"
    C.check("the worker is dead (the signal was verified-killpg of its group, the leader reaped)", (p.poll() is not None, w.state(oid)[0], rep["rounds"] >= 2), (True, expect, True))
    C.check("the obligation's identity is the one recorded", w.obligations()[oid]["object_id"], Q.host_group_id(ident))
    C.check("complete only where released", (rep["complete"], rep["blocking"]), (expect == "released", [] if expect == "released" else [oid]))
    w.close()


@case("J4 a recorded child that outlives the group kill (it escaped via setsid) keeps the obligation unknown and blocking; once it is gone the next reconcile releases (Linux)")
def _():
    w = RW()
    oid = w.open("host_process_group", HOST_NAME)
    p, ident, child = host_worker(w, escape=True)
    host_tree(w, ident, [(ident.pid, ident.start_time), (child, procid.default_reader().start_time(child))])
    rep = w.reconcile(host_platform=sys.platform)
    C.check("the escaped child is alive: unknown, blocking, never released, whatever the platform", (alive(child), w.state(oid)[0], rep["complete"], rep["blocking"]), (True, "unknown", False, [oid]))
    C.check("the report says why", [o["remaining"] for o in rep["obligations"] if o["obligation_id"] == oid], ["termination_unverified"])
    os.kill(child, signal.SIGKILL)
    C.true("its (foreign) parent reaps it: wait for the pid to be free (bounded poll on the init process, not a timing assumption)", wait_gone(child))
    rep2 = w.reconcile(host_platform=sys.platform)
    expect = "released" if sys.platform.startswith("linux") else "unknown"
    C.check("the child gone: released where the remainder can be scanned (Linux); macOS stays unknown", (alive(child), w.state(oid)[0]), (False, expect))
    w.close()


@case("J5 macOS remainder: with the leader gone and no recorded survivor the platform cannot prove the group gone - unknown, blocks; a changed boot session is the barrier that releases")
def _():
    w = RW()
    oid = w.open("host_process_group", HOST_NAME)
    p, ident, _c = host_worker(w)
    os.killpg(p.pid, signal.SIGKILL)
    p.wait(30)
    host_tree(w, ident)
    rep = w.reconcile(host_platform="darwin")
    C.check("platform darwin: unknown, blocking", (w.state(oid)[0], rep["blocking"]), ("unknown", [oid]))
    br = BootReader()
    br.boot = "another-boot-session"
    rep = w.reconcile(host_platform="darwin", reader=br)
    C.check("another boot session: every process of the old boot is dead - released", w.state(oid)[0], "released")
    w.close()


@case("J6 no identity, no release: a host obligation the controller never recorded (no tree record) stays unknown and blocking - absence proves nothing")
def _():
    w = RW()
    oid = w.open("host_process_group", HOST_NAME)
    rep = w.reconcile(host_platform=sys.platform)
    C.check("unknown, blocking, not never_created, not released", (w.state(oid)[0], rep["complete"], rep["blocking"]), ("unknown", False, [oid]))
    w.close()


@case("J7 PID reuse: a recorded leader whose pid now belongs to ANOTHER process (another start time) is neither present nor signalled; the unrelated process is untouched")
def _():
    w = RW()
    oid = w.open("host_process_group", HOST_NAME)
    host_signals(w)
    other = subprocess.Popen([sys.executable, "-c", "import sys;sys.stdin.read()"], stdin=subprocess.PIPE, start_new_session=True)
    HOST_PROCS.append(other)
    real = procid.identity_of(other.pid)
    stale = procid.ProcessIdentity(real.pid, real.start_time + "0", real.boot_session, real.pid)       # the recorded process had another start time
    host_tree(w, stale)
    w.signal_ops.sent.clear()
    rep = w.reconcile(host_platform=sys.platform)
    expect = "released" if sys.platform.startswith("linux") else "unknown"
    C.check("nothing was signalled, the unrelated process lives; the group of the stale identity is gone (Linux) or unverifiable (macOS)", (w.signal_ops.sent, other.poll() is None, w.state(oid)[0]), ([], True, expect))
    other.kill()
    other.wait(30)
    w.close()


@case("J8 settlement is for host rows only: the verifier does not touch Docker objects for a host-only attempt, and a Docker row beside a host row keeps its own settlement")
def _():
    w = RW()
    h = w.open("host_process_group", HOST_NAME)
    c = w.open("container", "i8c")
    w.create("container", "i8c")
    p, ident, _c = host_worker(w)
    host_tree(w, ident)
    w.reconcile(host_platform=sys.platform)
    C.check("the container was removed by id as always", (w.state(c)[0], [x for x in w.fake.containers.values() if x["Name"] == "/i8c"]), ("released", []))
    C.check("the host group was settled on the same pass", (p.poll() is not None, w.state(h)[0] in ("released", "unknown")), (True, True))
    w.close()


@case("J9 a host attempt is reconciled with NO runtime: no runtime is opened, no daemon is asked; the seal, the controller check and the group settlement are the same (plan §4 host n/a, §8.10, AC-7.2)")
def _():
    w = RW(host=True)
    oid = w.open("host_process_group", HOST_NAME)
    p, ident, _c = host_worker(w)
    host_tree(w, ident)
    rep = w.reconcile(host_platform=sys.platform)             # `open_runtime` of this world fails the test if it is called
    expect = "released" if sys.platform.startswith("linux") else "unknown"
    C.check("sealed (one seal, in the store and in the report), the worker group killed and settled", (rep["seal_id"] is not None, FT.ob_state(w.sw.raw(), oid)[0], p.poll() is not None, rep["inspector"]), (True, expect, True, None))
    C.check("complete only where released", (rep["complete"], rep["blocking"]), (expect == "released", [] if expect == "released" else [oid]))
    C.check("the obligation carries the host marker, not a runtime", (w.obligations()[oid]["runtime_id"], w.obligations()[oid]["daemon_id"], w.obligations()[oid]["endpoint"]), (HB.HOST_IDENTITY.runtime_id, HB.HOST_IDENTITY.daemon_id, HB.HOST_IDENTITY.endpoint))
    w.close()


@case("J10 a host attempt is still bound to ITS node: another node binding is refused (wrong_node) before anything is sealed; an unregistered inspector seals nothing")
def _():
    w = RW(host=True)
    w.open("host_process_group", HOST_NAME)
    e = C.raises("wrong_node", "wrong_node", lambda: w.reconcile(node_digest="another-node-binding"))
    C.check("nothing was sealed", OB.inspect_attempt(w.s, w.run, w.attempt)["seal"], None)
    code = None
    try:
        RC.reconcile_attempt(w.s, w.run, w.attempt, authorized_by="admin", request_id=uniq("rec"), env=w.env(), inspector=INS.Inspector())
    except Exception as ex:  # noqa: BLE001
        code = getattr(ex, "code", type(ex).__name__)
    C.check("an inspector that is not the registered one is refused", code, "inspector_unregistered")
    C.check("still nothing sealed", OB.inspect_attempt(w.s, w.run, w.attempt)["seal"], None)
    w.close()


@case("J11 inspect_attempt of a host attempt needs no runtime either and stays read-only: no seal, no store write, no lock file, continuity not applicable")
def _():
    w = RW(host=True)
    oid = w.open("host_process_group", HOST_NAME)
    before = FT.raw_conn(w.s).execute("SELECT count(*) FROM journal").fetchone()[0]
    rep = RC.inspect_attempt(w.s, w.run, w.attempt, env=w.env())
    after = FT.raw_conn(w.s).execute("SELECT count(*) FROM journal").fetchone()[0]
    C.check("the obligation is reported, the daemon is not applicable", ([(o["obligation_id"], o["kind"], o["object"]) for o in rep["obligations"]], rep["continuity"], rep["sealed"]), ([(oid, "host_process_group", None)], None, False))
    C.check("no store write, no seal row, no attempt directory created", (before, OB.inspect_attempt(w.s, w.run, w.attempt)["seal"], os.path.lexists(os.path.join(w.runs, w.run, w.attempt))), (after, None, False))
    w.close()


# ── epilogue ──────────────────────────────────────────────────────────────────────────────────────
def finish():
    for fd in HOST_FDS:
        os.close(fd)
    for p in CHILDREN + HOST_PROCS:
        if p.poll() is None:
            p.kill()
        try:
            p.wait(10)
        except Exception:  # noqa: BLE001
            pass
    for f in FENCES:
        try:
            f.close()
        except Exception:  # noqa: BLE001
            pass
    for f in FAKES:
        f.stop()
    T.cleanup(ROOT)
    T.cleanup(SOCKDIR)
    C.done()


finish()
