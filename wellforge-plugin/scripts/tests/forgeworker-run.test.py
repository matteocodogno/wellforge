#!/usr/bin/env python3
"""forgeworker run, cancel, cleanup (WF-008 T13): plan §5.1, §5.2, §7.6, §8.4, §8.6, §10, §14 (I6, I7, I8, I9); AC-7.1-7.5, AC-10.7, AC-10.12, AC-1.4, AC-12.1;
plan §19 B2 (the mandatory duplicate-network-name probe at initialization).

Everything runs against the T4 fake Docker daemon (a stdlib server in THIS process), a REAL WF-007 store (schema v2), the real fence, runtime ledger and
inspector, and REAL controller processes: a child process of this very file (`--ctl`) calls `run.controller_main` with injected wiring and dies at a
named point when told to. Deterministic: barriers on the fake daemon, injected clocks where a clock matters, crash points by name, no test sleeps (the
fake's container driver waits on a condition variable, never on a timer the test depends on).

* A  the request and the dedicated controller process (spawn spy: protected interpreter, -I -S, constructed environment, close_fds, stdin /dev/null, own session)
* B  one attempt end to end in a real controller process: the order, the obligations (opened before the first create), the probe, the artifacts, no leaks
* C  staged cancellation (request -> signalled -> verified), uncertainty blocks release, the disk monitor cancels
* D  cleanup: owned-only, idempotent, complete for 0/1/20/21/100+, refuses before the outputs are collected
* E  crashes of the controller at named points converge through the verifier's `reconcile_attempt`
* F  the CLI is the library: same results and codes for each subcommand, and it never prompts or hangs

Verified against a REAL Docker daemon: nothing (T14).
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgeworker-run.test.py   (WF_REQUIRE_STORE=1 in CI)
"""
import hashlib
import io
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
import fakedocker as FD  # noqa: E402

LIB = bool(os.environ.get("WF_RUN_LIB"))      # `forgeworker-cli.test.py` imports this file for its rig (Rig, EFake, the child) and runs none of its cases
C = T.Checker("forgeworker-run")
if not LIB:
    _wd = threading.Timer(1500, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
    _wd.daemon = True
    _wd.start()

if sqlite3.sqlite_version_info < (3, 51, 3):
    if os.environ.get("WF_REQUIRE_STORE"):
        C.failed += 1
        print("  FAIL: this suite needs SQLite >= 3.51.3 (this: %s) and WF_REQUIRE_STORE is set" % sqlite3.sqlite_version)
        C.done()
    print("# SKIPPED: needs SQLite >= 3.51.3 (this: %s); CI sets WF_REQUIRE_STORE=1 so it cannot be skipped there. This is not a verification."
          % sqlite3.sqlite_version)
    sys.exit(0)

import forgerun_testlib as FT  # noqa: E402
from forgerun import FakeClock as StoreClock  # noqa: E402
from forgerun import Store  # noqa: E402
from forgerun import obligations as OB  # noqa: E402

from forgeworker import cancel as CN  # noqa: E402
from forgeworker import cleanup as CL  # noqa: E402
from forgeworker import fence as F  # noqa: E402
from forgeworker import handoff as H  # noqa: E402
from forgeworker import images as IM  # noqa: E402
from forgeworker import node as N  # noqa: E402
from forgeworker import procid  # noqa: E402
from forgeworker import run as RUN  # noqa: E402
from forgeworker import runtime as R  # noqa: E402
from forgeworker.backends import base as B  # noqa: E402
from forgeworker.clock import FakeClock  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

GIT = next((p for p in ("/usr/bin/git", "/usr/local/bin/git", "/opt/homebrew/bin/git") if os.path.exists(p)), None)
EUID, SVC, OP = os.geteuid(), 4242, 4243
WHO = {"authorized_by": "maintainer", "scope": "run r1", "time": "2026-12-08T10:00:00Z"}


class Layers:
    platform = "fake"

    def physical_host(self):
        return "h"

    def os_install(self):
        return "o"

    def boot_session(self):
        return "b"

    def boot_time(self):
        return "1.0"


class Accts:
    def groups(self, uid):
        return ({"svc"}, {uid})


class Console:
    def owners(self):
        return set()


# ── the child: a real controller process that can die at a named point ───────────────────────────────
def tar_of(files, root="out"):
    """What Docker's archive GET returns for the handoff `out` volume: the root directory, then every file (owner 10001)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        d = tarfile.TarInfo(root)
        d.type, d.mode, d.uid, d.gid, d.mtime = tarfile.DIRTYPE, 0o755, 10001, 10001, 0
        tf.addfile(d)
        for name, data in sorted(files.items()):
            parent = os.path.dirname(name)
            if parent and ("%s/%s" % (root, parent)) not in tf.getnames():
                p = tarfile.TarInfo("%s/%s" % (root, parent))
                p.type, p.mode, p.uid, p.gid, p.mtime = tarfile.DIRTYPE, 0o755, 10001, 10001, 0
                tf.addfile(p)
            ti = tarfile.TarInfo("%s/%s" % (root, name))
            ti.size, ti.mode, ti.uid, ti.gid, ti.mtime = len(data), 0o644, 10001, 10001, 0
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def good_out(report=b"qe ok\n"):
    files = {"reports/qe.md": report}
    manifest = "".join("%s  %s\n" % (hashlib.sha256(v).hexdigest(), k) for k, v in sorted(files.items()))
    files["MANIFEST.sha256"] = manifest.encode()
    return tar_of(files)


def child_env(cfg):
    class Die:
        def __init__(self):
            self.n = {}

        def point(self, name):
            self.n[name] = self.n.get(name, 0) + 1
            if cfg.get("crash_at") == name and self.n[name] > cfg.get("after", 0):
                if cfg.get("kill"):
                    os.kill(os.getpid(), signal.SIGKILL)
                os._exit(77)
    img = cfg["image"]
    die = Die()
    return RUN.Env(fence_hooks=die, owners=None, allow_sticky=True, layers=Layers(), accounts=Accts(), console=Console(), euid=EUID,
                   data_root_reader=lambda: cfg["dr"], store_open=lambda repo: Store.open(repo, clock=StoreClock()),
                   image_verify=lambda client, req: IM.VerifiedImage(image_id=img, user="10001:10001", volumes=(), provenance={}),
                   closure_check=lambda: True, environ=cfg.get("environ") or {}, slice_s=cfg.get("slice", 0.2),
                   disk_interval_s=cfg.get("disk_interval", 3600.0), points=die, runtime_kw={"trusted_peers": None})


if len(sys.argv) > 2 and sys.argv[1] == "--ctl":
    cfg = json.loads(sys.argv[2])
    req = RUN.RunRequest.from_data(cfg["request"])
    env = child_env(cfg)
    env.runtime_kw = {}
    res = RUN.controller_main(req, env, mode=cfg.get("mode", "run"))
    with open(cfg["result"] + ".tmp", "w") as f:
        json.dump(res, f, default=str)
    os.rename(cfg["result"] + ".tmp", cfg["result"])
    sys.exit(0)

ROOT = T.make_tmp()
SOCKDIR = os.path.realpath(tempfile.mkdtemp(prefix="fr", dir="/tmp"))
os.chmod(SOCKDIR, 0o700)
_n = [0]
FAKES, CHILDREN = [], []


def uniq(p="x"):
    _n[0] += 1
    return "%s%d" % (p, _n[0])


ONLY = tuple(x for x in os.environ.get("WF_ONLY", "").split(",") if x)      # debugging aid: run the cases whose number starts with one of these


def case(name):
    def deco(fn):
        if LIB or (ONLY and not name.startswith(ONLY)):
            return fn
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


class EFake(FD.FakeDocker):
    """The T4 fake daemon plus a driver: every container but a worker exits 0 as soon as it runs (helpers, probes); a worker runs until the test lets
    it exit (`worker_code`) or something kills it; the handoff helper's `/out` answers the registered tar."""

    def __init__(self, path, **kw):
        super().__init__(path, **kw)
        self.worker_code = None
        self.out_tar = good_out()
        self.stop_driver = threading.Event()
        self.driver = threading.Thread(target=self._drive, daemon=True)

    def start(self):
        super().start()
        self.driver.start()
        return self

    def stop(self):
        self.stop_driver.set()
        with self.cond:
            self.cond.notify_all()
        super().stop()

    def _drive(self):
        while not self.stop_driver.is_set():
            with self.cond:
                for c in list(self.containers.values()):
                    if c["State"]["Running"] and not c.get("_probe") and not c["Name"].lstrip("/").startswith("wf-canary"):
                        worker = c["Name"].lstrip("/").startswith("wf-wrk-")
                        if not worker:
                            self._exit(c, 0)
                        elif self.worker_code is not None:
                            self._exit(c, self.worker_code)
                self.cond.wait(0.02)

    def _archive(self, method, ident, path, body, entry):
        r = super()._archive(method, ident, path, body, entry)
        if method == "GET":
            c = self._find_container(ident)
            vol, dest, _ro = self._mount_for(c, path) if c else (None, None, None)
            if vol is not None and path == dest and (vol.get("Labels") or {}).get("wf.kind") == "out":
                return 200, "application/x-tar", self.out_tar, r[3]
        return r

    def _j(self, code, obj, *extra):
        def clean(o):
            if isinstance(o, dict):
                return {k: clean(v) for k, v in o.items() if not str(k).startswith("_")}
            if isinstance(o, list):
                return [clean(v) for v in o]
            return o
        return super()._j(code, clean(obj), *extra)

    def kill_signals(self):
        return [r["path"] for r in self.seen("POST", r"/kill")]


class Rig:
    """One attempt: a fake daemon, a registered runtime, a node, a real store with a claimed task, a source repository with one commit."""

    def __init__(self, profile="trusted_development", fake=None, slice_s=0.2, **fk):
        self.dir = os.path.join(ROOT, uniq("r"))
        os.makedirs(self.dir, mode=0o700)
        self.state, self.runs = os.path.join(self.dir, "state"), os.path.join(self.dir, "runs")
        os.makedirs(self.state, mode=0o700)
        os.makedirs(self.runs, mode=0o700)
        self.fake = fake or EFake(os.path.join(SOCKDIR, uniq("s")), daemon_id=uniq("daemon-"), **fk)
        if fake is None:
            self.fake.start()
            FAKES.append(self.fake)
        self.image = self.fake.add_image()
        self.rid = uniq("rt-")
        self.dr = "dr-1"
        self.kw = dict(clock=FakeClock(), sleeper=lambda s: None, allow_sticky=True, data_root_reader=lambda: self.dr, trusted_peers=T.trusted_peers())
        self.rt = R.Runtime.register(self.state, self.rid, self.fake.path, canary_image=self.image, authorized_by="admin", **self.kw)
        self.node = N.provision(self.state, profile=profile, service_uid=EUID, operator_uid=None, interpreter="/opt/wf/bin/python3", reader=Layers(),
                                owners={0, EUID}, allow_sticky=True)
        self.world = FT.World(os.path.join(self.dir, "store"), "w")
        self.store = self.world.s
        self.k = self.world.lease(dur=86400)
        self.repo = self.world.repo
        self.sha = subprocess.run([GIT, "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.slice = slice_s
        self.procs = []

    def spec(self, **kw):
        s = {"argv": ["/usr/local/bin/python3", "-c", "print(1)"], "timeout_s": 120}
        s.update(kw)
        return s

    def request(self, **kw):
        d = dict(run_id=self.k["run_id"], task_id=self.k["task_id"], attempt_id=self.k["attempt_id"], holder=self.k["holder"], token=self.k["token"],
                 repo=self.repo, sha=self.sha, state_dir=self.state, runtime_id=self.rid, runs_root=self.runs, scratch_root=os.path.join(self.dir, "scratch"),
                 image={"image_id": self.image}, spec=self.spec(), required=[], backend="container", network_policy="none")
        d.update(kw)
        return RUN.RunRequest.from_data(d)

    def spawn(self, req, **cfg):
        cfg.update(request=req.to_data(), image=self.image, dr=self.dr, slice=self.slice,
                   result=os.path.join(self.dir, uniq("res") + ".json"))
        p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--ctl", json.dumps(cfg)], start_new_session=True, close_fds=True, stdin=subprocess.DEVNULL)
        CHILDREN.append(p)
        return p, cfg["result"]

    def run_child(self, req, timeout=120, **cfg):
        p, res = self.spawn(req, **cfg)
        rc = p.wait(timeout)
        try:
            with open(res) as f:
                return rc, json.load(f)
        except OSError:
            return rc, None

    # ── what the store and the daemon hold ─────────────────────────────────────────────────────
    def obligations(self):
        return OB.inspect_attempt(self.store, self.k["run_id"], self.k["attempt_id"])["obligations"]

    def states(self):
        return sorted((r["role"] if r["kind"] != "volume" else "vol-" + r["role"], r["state"]) for r in self.obligations())

    def blocking(self):
        return [r for r in self.obligations() if r["state"] in ("open", "held", "unknown") and r["kind"] != "tombstone"]

    def empty(self):
        f = self.fake
        return {n: v for n, v in (("containers", {k: x for k, x in f.containers.items() if not x["Name"].startswith("/wf-canary")}), ("volumes", {k: x for k, x in f.volumes.items() if not k.startswith("wf-sentinel")}),
                                  ("networks", f.networks)) if v}

    def journal(self):
        from forgeworker import quiesce as Q
        return Q.read_attempt_journal(self.runs, self.k["run_id"], self.k["attempt_id"], allow_sticky=True)

    def reconcile(self, advance=100000, **kw):
        """The verifier, after the lease lapsed: `run.reconcile` in this process (one verifier, one attempt)."""
        self.world.clock.advance(advance)
        OB._unregister_for_tests()
        env = RUN.Env(allow_sticky=True, layers=Layers(), clock=FakeClock(), sleeper=lambda s: None, data_root_reader=lambda: self.dr,
                      store_open=lambda repo: Store.open(repo, clock=self.world.clock), roles=F.ProcessRoles(), runtime_kw={}, **kw)
        return RUN.reconcile(self.state, self.runs, self.repo, self.k["run_id"], self.k["attempt_id"], authorized_by="admin",
                             request_id=uniq("rec"), env=env)

    def wait_worker_running(self, limit=60):
        """Block (on the daemon's condition, never on a timer the test depends on) until the worker container runs."""
        end = __import__("time").monotonic() + limit
        with self.fake.cond:
            while not [c for c in self.fake.containers.values() if c["Name"].lstrip("/").startswith("wf-wrk-") and c["State"]["Running"]]:
                if __import__("time").monotonic() > end:
                    raise TimeoutError("the worker never ran")
                self.fake.cond.wait(0.5)

    def close(self):
        for p in self.procs:
            try:
                p.kill()
            except OSError:
                pass


def reason_of(fn):
    try:
        fn()
    except WorkerError as e:
        return (e.code, e.detail.get("reason"))
    except Exception as e:  # noqa: BLE001
        return ("%s: %s" % (type(e).__name__, e), None)
    return ("no error", None)


# ═══ A. the request and the dedicated controller process ═════════════════════════════════════════════════
@case("A1 the request is strict: exactly the declared fields, the right types, no Docker option and no credential value")
def _():
    rig = Rig()
    good = rig.request().to_data()
    C.check("round trip", RUN.RunRequest.from_data(good).to_data(), good)
    for bad, why in (({"privileged": True}, "unknown field"), ({"token": "7"}, "token type"), ({"holder": None}, "required"), ({"grants": "A=env:B"}, "grants type"),
                     ({"trusted_host": 1}, "bool type")):
        d = dict(good, **bad)
        try:
            RUN.RunRequest.from_data(d)
            C.check("refused: %s" % why, "accepted", "refused")
        except ValueError:
            C.check("refused: %s" % why, True, True)
    d = dict(good)
    del d["sha"]
    C.raises_exc("a missing field", ValueError, lambda: RUN.RunRequest.from_data(d))
    C.raises_exc("the LaunchSpec inside is as strict as T12's", B.LaunchSpecInvalid, lambda: RUN.RunRequest.from_data(dict(good, spec={"argv": ["x"], "timeout_s": 5, "image": "evil"})).launch_spec())
    rig.close()


@case("A2 run_attempt starts ONE dedicated controller process: protected interpreter, -I -S, the script, constructed environment, close_fds, stdin /dev/null, own session")
def _():
    rig = Rig()
    spied = []

    class Spy:
        def __init__(self, argv, **kw):
            spied.append((argv, kw))
            with open(argv[argv.index("--result") + 1], "w") as f:
                json.dump({"ok": True, "status": "completed", "spied": True}, f)
            self.pid = 4242

        def wait(self, timeout=None):
            return 0
    req = rig.request(grants=["API_TOKEN=env:SRC_TOKEN"], spec=rig.spec(required_credential_names=["API_TOKEN"], stdin_protocol="bootstrap"))
    res = RUN.run_attempt(req, popen=Spy, env=RUN.Env(allow_sticky=True), environ={"SRC_TOKEN": "synthetic-secret-A2", "OTHER": "no", "PYTHONPATH": "/evil", "HOME": "/h"})
    C.check("exactly one controller spawned, its result returned", (len(spied), res.get("spied")), (1, True))
    argv, kw = spied[0]
    C.check("interpreter, isolated and no-site, the script, the internal command", (argv[0], argv[1:3], os.path.basename(argv[3]), argv[4]),
            (sys.executable, ["-I", "-S"], "forge-worker.py", "controller"))
    C.check("close_fds, its own session, stdin /dev/null", (kw["close_fds"], kw["start_new_session"], kw["stdin"] == subprocess.DEVNULL), (True, True, True))
    C.check("a constructed environment: PATH and the one variable the grant names - nothing else", kw["env"], {"PATH": "/usr/bin:/bin", "SRC_TOKEN": "synthetic-secret-A2"})
    C.check("no credential value in argv", any("synthetic-secret-A2" in a for a in argv), False)
    C.check("the request and result files are gone afterwards", sorted(os.listdir(req.scratch())), [])
    C.raises("an fd source cannot cross to the dedicated process", "credential_source_unsupported",
             lambda: RUN.spawn_controller(rig.request(grants=["API_TOKEN=fd:5"], spec=rig.spec(required_credential_names=["API_TOKEN"], stdin_protocol="bootstrap")), popen=Spy, env=RUN.Env(allow_sticky=True)))

    class Dies(Spy):
        def __init__(self, argv, **kw):
            spied.append((argv, kw))
            self.pid = 1

        def wait(self, timeout=None):
            return -9
    res = RUN.run_attempt(req, popen=Dies, env=RUN.Env(allow_sticky=True), environ={"SRC_TOKEN": "x"})
    C.check("a controller that died without a result concludes nothing: controller_died, the attempt is for reconcile_attempt",
            (res["ok"], res["status"], res["returncode"], res["blocking"]), (False, "controller_died", -9, None))
    rig.close()


@case("A3 the controller leads its own session before it registers (plan 5.2) and hardens the process before any credential (plan 5.1)")
def _():
    code = ("import os, sys, resource, json; sys.path.insert(0, %r); from forgeworker import run; "
            "h = resource.getrlimit(resource.RLIMIT_CORE)[1]; resource.setrlimit(resource.RLIMIT_CORE, (min(1 << 20, h) if h >= 0 else 1 << 20, h)); "
            "run.ensure_own_group(); run.harden(); print(json.dumps([os.getpid() == os.getpgrp() == os.getsid(0), resource.getrlimit(resource.RLIMIT_CORE)[0], "
            "(__import__('ctypes').CDLL(None).prctl(3, 0, 0, 0, 0) if sys.platform.startswith('linux') else 0)]))" % T.SCRIPTS)
    # NOT a new session: the process starts inside ours, as a service manager's child would, and must make itself the leader
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    C.check("a child that starts in someone else's session becomes its own session and group leader, core dumps off", (p.returncode, json.loads(p.stdout) if p.stdout else p.stderr[-300:]),
            (0, [True, 0, 0]))   # the third: PR_GET_DUMPABLE is 0 on Linux (macOS has no equivalent, stated in plan 5.1)
    code2 = ("import os, sys; sys.path.insert(0, %r); from forgeworker import run; os.setsid(); run.ensure_own_group(); print('ok')" % T.SCRIPTS)
    p = subprocess.run([sys.executable, "-c", code2], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    C.check("already a leader (a spawned controller): nothing to do", (p.returncode, p.stdout.strip()), (0, "ok"))


# ═══ B. one attempt end to end, in a real controller process ═════════════════════════════════════════════
def finish(rig, req, **cfg):
    """Run the controller child; the worker exits `code` once the worker container is running."""
    return rig.run_child(req, **cfg)


@case("B1 end to end in a real controller process: every step, in order, no leak, every obligation released, the outputs collected")
def _():
    rig = Rig()
    rig.fake.worker_code = 0
    req = rig.request(spec=rig.spec(expected_artifacts=["reports/qe.md"]), required=["reports/qe.md"])
    rc, res = finish(rig, req)
    C.check("the controller exited normally with a result", (rc, res is not None), (0, True))
    C.check("ok, completed, nothing blocks", (res["ok"], res["status"], res["blocking"], res.get("error")), (True, "completed", [], None))
    p = res["process"]
    C.check("the controller leads its own session and process group (plan 5.2: setsid before become_controller)", (p["pid"] == p["pgid"] == p["sid"], p["pid"] != os.getpid()), (True, True))
    C.check("RLIMIT_CORE is 0 before any credential is resolved (plan 5.1)", p["core_limit"], 0)
    C.check("the worker's exit", (res["exit"] or {}).get("exit_code"), 0)
    C.check("negotiated with the 409 probe (plan 19 B2: mandatory at initialization)", ("network_probe" in res["negotiated"]["checks"], res["negotiated"]["network_policy"]), (True, "none"))
    ops = [(e["op"]) for e in rig.journal() if e.get("ev") == "may_execute"]
    C.check("the probe's two creates and its removal went through the fence before anything of the run", ops[:3], ["networks.create", "networks.create", "networks.remove"])
    C.check("provisioning, launch, handoff in order", [o for o in ops if o in ("volumes.create", "containers.start")][:1] + [ops.index("volumes.create") < ops.index("containers.create")],
            ["volumes.create", True])
    C.check("the daemon holds nothing of the attempt afterwards", rig.empty(), {})
    C.check("every obligation is terminal (released) and none blocks", (rig.blocking(), sorted({r["state"] for r in rig.obligations()})), ([], ["released"]))
    roles = sorted({r["role"] for r in rig.obligations()})
    C.check("each kind of resource had its obligation (workspace volumes, helpers, worker, the probe network)",
            [x in roles for x in ("workspace", "input", "output", "chown", "provisioner", "worker", "handoff", "probe")], [True] * 8)
    C.check("collected outputs are named", res["collected"], ["MANIFEST.sha256", "reports/qe.md"])
    led = H.Ledger(os.path.join(rig.runs, req.run_id, req.attempt_id), allow_sticky=True).read()
    C.check("the handoff ledger: required collected, cleaned", (led["required"], sorted(led["collected"]), led["cleaned"]), (["reports/qe.md"], ["MANIFEST.sha256", "reports/qe.md"], True))
    C.check("one controller registered for the attempt", len([e for e in rig.journal() if e.get("ev") == "ctl.registered"]), 1)
    rig.close()


@case("B2 every obligation is opened BEFORE the first request that could create its resource (the create is held on a barrier; the store already has the row)")
def _():
    rig = Rig()
    rig.fake.worker_code = 0
    b = FD.Barrier()
    rig.fake.script("POST", r"/volumes/create", FD.delay(b))
    p, resf = rig.spawn(rig.request())
    arrived = b.wait_arrived(60)
    rows = [(r["kind"], r["state"], r["role"]) for r in rig.obligations()]
    C.check("the first volume create reached the daemon", arrived, True)
    C.check("its obligation exists, open, and nothing was created yet", (("volume", "open", "workspace") in rows, rig.fake.volumes.keys() & {k for k in rig.fake.volumes if k.startswith("wf-ws")}),
            (True, set()))
    b.release()
    C.check("the run finishes", p.wait(120), 0)
    rig.close()


@case("B3 the probe fails closed: a daemon that allows duplicate network names refuses the run before anything is provisioned (plan 19 B2), probe network removed")
def _():
    rig = Rig()
    rig.fake.allow_duplicate_networks = True
    rc, res = rig.run_child(rig.request())
    C.check("refused, distinct code", (res["ok"], res["status"], res["error"]["code"], res["error"]["detail"].get("reason")), (False, "failed", "backend_unavailable", "duplicate_network_names_allowed"))
    C.check("nothing was provisioned or launched (the journal has no volume or container create of the attempt)",
            [e["op"] for e in rig.journal() if e.get("ev") == "may_execute" and e["op"] in ("volumes.create", "containers.create")], [])
    C.check("the probe's networks are gone and their obligations settled", (rig.fake.networks, rig.blocking()), ({}, []))
    rig.close()


@case("B4 a worker that outlives its budget is cancelled by the controller (reason timeout), terminated, verified, the run cleaned up")
def _():
    rig = Rig()
    req = rig.request(spec=rig.spec(timeout_s=1))
    rc, res = rig.run_child(req, slice=0.2)
    C.check("cancelled for the timeout, verified, clean", (res["status"], res["cancel"]["request"]["reason"], res["cancel"]["verified"], res["ok"], rig.empty()),
            ("cancelled", "timeout", True, True, {}))
    rig.close()


# ═══ C. staged cancellation ══════════════════════════════════════════════════════════════════════════════
@case("C1 a cancellation REQUESTED from another process: requested -> signalled (TERM, then KILL) -> verified; each state recorded; the release follows")
def _():
    rig = Rig()
    p, resf = rig.spawn(rig.request(grace_s=0.2), slice=0.1)
    # wait for the worker to be running: the first poll of /wait by the controller
    rig.fake.script("POST", r"/containers/[0-9a-f]+/kill", FD.status(204), times=1)          # the daemon acknowledges the TERM and the worker ignores it
    rig.wait_worker_running()
    r = RUN.request_cancel(rig.runs, rig.k["run_id"], rig.k["attempt_id"], by="operator", reason="user asked", env=RUN.Env(allow_sticky=True))
    C.check("the request is recorded, first, and the controller is alive", (r["state"], r["first"], r["controller_alive"], r["request"]["by"]), ("requested", True, True, "operator"))
    again = RUN.request_cancel(rig.runs, rig.k["run_id"], rig.k["attempt_id"], by="someone else", reason="again", env=RUN.Env(allow_sticky=True))
    C.check("the first request stands", (again["first"], again["request"]["by"]), (False, "operator"))
    C.check("the controller finishes", p.wait(120), 0)
    res = json.load(open(resf))
    led = CN.CancelLedger(os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"]), allow_sticky=True)
    prog = led.progress()
    C.check("recorded: requested, signalled (TERM then KILL), verified", (led.state(), [s["stage"] for s in prog["stages"]], prog["verified"]), ("verified", ["term", "kill"], True))
    C.check("both kills were fenced mutations (journaled before they were sent)", len([e for e in rig.journal() if e.get("ev") == "may_execute" and e["op"] == "containers.kill"]), 2)
    C.check("terminated -> removed -> clean: status cancelled, ok, nothing left, nothing blocks", (res["status"], res["ok"], rig.empty(), rig.blocking()), ("cancelled", True, {}, []))
    rig.close()


@case("C2 termination uncertainty BLOCKS release: a kill the daemon refuses leaves the worker, every obligation and the daemon exactly as they are")
def _():
    rig = Rig()
    rig.fake.script("POST", r"/containers/[0-9a-f]+/kill", FD.status(500), times=1000)
    p, resf = rig.spawn(rig.request(), slice=0.1)
    rig.wait_worker_running()
    RUN.request_cancel(rig.runs, rig.k["run_id"], rig.k["attempt_id"], by="operator", reason="stop", env=RUN.Env(allow_sticky=True))
    C.check("the controller finishes with a result (it does not hang, it does not guess)", p.wait(120), 0)
    res = json.load(open(resf))
    C.check("termination_unverified, not ok", (res["ok"], res["status"], res["error"]["code"]), (False, "termination_unverified", "termination_unverified"))
    workers = [r for r in rig.obligations() if r["role"] == "worker"]
    C.check("the worker's obligation stays held: blocking, never released", ([w["state"] for w in workers], bool(res["blocking"])), (["held"], True))
    wid = [c["Id"] for c in rig.fake.containers.values() if c["Name"].startswith("/wf-wrk-")]
    C.check("the worker was not removed, no handoff helper was created, nothing was cleaned up", ([r["path"] for r in rig.fake.seen("DELETE") if wid and wid[0] in r["path"]],
            [c["Name"] for c in rig.fake.containers.values() if c["Name"].startswith("/wf-hand-")], [r["state"] for r in rig.obligations() if r["kind"] == "volume"]),
            ([], [], ["held", "held", "held"]))
    C.check("the worker container still exists on the daemon", [c["Name"] for c in rig.fake.containers.values() if "wf-wrk" in c["Name"]] != [], True)
    led = CN.CancelLedger(os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"]), allow_sticky=True)
    C.check("the ledger says unverified", (led.state(), led.progress()["code"]), ("unverified", "termination_unverified"))
    rig.close()


class StubBackend:
    """A backend whose answers the test scripts: `cancel(handle, sig)` returns the next report; `inspect` the next state."""
    name = "container"

    def __init__(self, reports, states):
        self.reports, self.states, self.sigs = list(reports), list(states), []

    def cancel(self, handle, sig):
        self.sigs.append(sig)
        r = self.reports.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def inspect(self, handle):
        return B.WorkerState(self.states.pop(0) if len(self.states) > 1 else self.states[0])


def ok_report():
    return B.CancelReport(True, None, {})


def bad_report(**d):
    return B.CancelReport(False, "termination_unverified", d)


@case("C3 Canceller: TERM first; a worker that stops within the grace is not killed again; one that does not is killed after the grace, on the injected clock")
def _():
    d = os.path.join(ROOT, uniq("cl"))
    os.makedirs(d, mode=0o700)
    led = CN.CancelLedger(d, allow_sticky=True)
    C.raises_exc("no request, no cancellation", ValueError, lambda: CN.Canceller(StubBackend([], []), None, led, clock=FakeClock(), sleeper=lambda s: None).execute())
    led.request("op", "why")
    clock = FakeClock()
    slept = []
    be = StubBackend([ok_report()], ["exited"])
    prog = CN.Canceller(be, None, led, clock=clock, sleeper=lambda s: (slept.append(s), clock.advance(s)), grace_s=10).execute()
    C.check("verified on TERM: one signal, no grace wait", (be.sigs, slept, prog["verified"], [s["stage"] for s in prog["stages"]]), (["SIGTERM"], [], True, ["term"]))
    be = StubBackend([bad_report(states={"x": "running"}), ok_report()], ["running"])
    clock = FakeClock()
    prog = CN.Canceller(be, None, led, clock=clock, sleeper=lambda s: clock.advance(s), grace_s=10, poll_s=2).execute()
    C.check("a worker that keeps running: TERM, the whole grace (10 s on the fake clock), then KILL", (be.sigs, clock.now(), prog["verified"], [s["stage"] for s in prog["stages"]]),
            (["SIGTERM", "SIGKILL"], 10.0, True, ["term", "kill"]))
    be = StubBackend([bad_report(), bad_report(reason="x")], ["running"])
    clock = FakeClock()
    prog = CN.Canceller(be, None, led, clock=clock, sleeper=lambda s: clock.advance(s), grace_s=4, poll_s=2).execute()
    C.check("KILL not verified: the state is unverified with the code that blocks release", (prog["verified"], prog["state"], prog["code"], led.state()), (False, "unverified", "termination_unverified", "unverified"))
    be = StubBackend([bad_report(), WorkerError("attempt_sealed", "sealed", {})], ["exited"])
    prog = CN.Canceller(be, None, led, clock=FakeClock(), sleeper=lambda s: None, grace_s=1).execute()
    C.check("a kill the fence refuses (sealed) is uncertainty, never a pass", (prog["verified"], prog["stages"][-1]["detail"]["refused"]), (False, "attempt_sealed"))
    be = StubBackend([bad_report(), ok_report()], ["exited"])
    prog = CN.Canceller(be, None, led, clock=FakeClock(), sleeper=lambda s: None, grace_s=1, witness=type("W", (), {
        "snapshot": lambda s: None, "survivors": lambda s: [{"pid": 7, "start_time": "1"}]})()).execute()
    C.check("a surviving (pid, start time) pair of the worker's tree blocks even a verified backend (AC-7.2, AC-10.7)", (prog["verified"], prog["survivors"]), (False, [{"pid": 7, "start_time": "1"}]))


@case("C4 the ledger: owner-only, the first request stands, a symlinked directory is refused, a missing attempt is refused, a torn record is refused (AC-10.12)")
def _():
    base = os.path.join(ROOT, uniq("cl"))
    os.makedirs(base, mode=0o700)
    led = CN.CancelLedger(base, allow_sticky=True)
    r = led.request("a", "r")
    C.check("first", (r["first"], T.mode(os.path.join(base, "cancel")), T.mode(os.path.join(base, "cancel", "request.json"))), (True, 0o700, 0o600))
    outside = os.path.join(ROOT, uniq("outside"))
    os.makedirs(outside, mode=0o700)
    base2 = os.path.join(ROOT, uniq("cl"))
    os.makedirs(base2, mode=0o700)
    os.symlink(outside, os.path.join(base2, "cancel"))
    C.check("a symlink where the ledger directory belongs is refused, nothing written through it", (reason_of(lambda: CN.CancelLedger(base2, allow_sticky=True).request("a", "r"))[0], os.listdir(outside)),
            ("fs_unsafe_path", []))
    with open(os.path.join(base, "cancel", "request.json"), "w") as f:
        f.write("{torn")
    C.check("a torn record is refused, not read as a request", reason_of(led.requested), ("fs_unsafe_path", "bad_cancel_record"))
    C.check("a request for an attempt that does not exist is refused, never created", (reason_of(lambda: RUN.request_cancel(os.path.join(ROOT, "nope"), "r", "a", by="x", reason="y", env=RUN.Env(allow_sticky=True)))[0]), "fs_unsafe_path")
    C.raises_exc("by is required", ValueError, lambda: led.request("", "r"))


@case("C5 the host worker's remainder: the (pid, start time) pairs of its session are recorded before the signal and re-checked after (AC-7.2)")
def _():
    class Reader:
        def __init__(self):
            self.alive = {10: "100", 11: "110"}

        def start_time(self, pid):
            if pid not in self.alive:
                raise ProcessLookupError(pid)
            return self.alive[pid]
    rd = Reader()
    w = CN.TreeWitness(procid.ProcessIdentity(10, "100", "b", 10), lister=lambda sid: [10, 11, 12], reader=rd)
    C.check("snapshot: the live members of the session (12 is already gone)", w.snapshot(), [(10, "100"), (11, "110")])
    del rd.alive[10]
    C.check("one survivor, identified by pid AND start time", w.survivors(), [{"pid": 11, "start_time": "110"}])
    rd.alive[11] = "999"
    C.check("a reused pid (another start time) is not a survivor", w.survivors(), [])
    C.check("no snapshot, no claim: unknowable", CN.TreeWitness(procid.ProcessIdentity(10, "100", "b", 10), lister=lambda s: [], reader=rd).survivors(), None)


@case("C6 the disk monitor cancels: a volume over its threshold records the request (reason disk_quota_exceeded) and the controller cancels, verified")
def _():
    rig = Rig()
    # the fake's df answers a size per volume: make every volume huge once the worker runs
    orig = rig.fake._route

    def route(method, path, version, query, headers, body, entry):
        if method == "GET" and path.startswith("/system/df"):
            return 200, "application/json", json.dumps({"Volumes": [{"Name": n, "UsageData": {"Size": 10 ** 12}} for n in rig.fake.volumes]}).encode(), {}
        return orig(method, path, version, query, headers, body, entry)
    rig.fake._route = route
    rc, res = rig.run_child(rig.request(disk_threshold=1000, grace_s=0.2), slice=0.1, disk_interval=0.001)
    C.check("(diagnostic) the controller's own account", (res or {}).get("error"), None) if (res or {}).get("status") != "cancelled" else None
    C.check("cancelled for the disk quota, verified, clean", (res["status"], res["cancel"]["request"]["reason"], res["cancel"]["verified"], res["ok"], rig.empty()),
            ("cancelled", "disk_quota_exceeded", True, True, {}))
    rig.close()




# ═══ B (cont.) outputs, credentials ═════════════════════════════════════════════════════════════════════
@case("B5 a required output that was not produced: the handoff refuses, cleanup REFUSES to destroy the volumes (AC-10.10), nothing is lost; declared absent, cleanup proceeds")
def _():
    rig = Rig()
    rig.fake.worker_code = 0
    req = rig.request(spec=rig.spec(expected_artifacts=["reports/qe.md"]), required=["reports/qe.md", "reports/other.md"])
    rc, res = rig.run_child(req)
    C.check("not ok: required_output_missing, cleanup did not run to completion", (res["ok"], res["error"]["code"], res["status"]), (False, "required_output_missing", "failed"))
    vols = sorted(r["role"] for r in rig.blocking() if r["kind"] == "volume")
    C.check("the workspace volumes (the worker's results) are still there and still held", (vols, sorted(v for v in rig.fake.volumes if v.startswith("wf-")) != []), (["input", "output", "workspace"], True))
    # the operator gives the output up, explicitly and with a reason; then a controller session cleans up
    led = H.Ledger(os.path.join(rig.runs, req.run_id, req.attempt_id), allow_sticky=True)
    led.declare_absent("reports/other.md", "the worker was never asked to write it")
    rc, res2 = rig.run_child(req, mode="cleanup")
    C.check("cleanup runs once the missing output is declared absent: complete, nothing left", (res2["ok"], res2["status"], rig.empty(), rig.blocking()), (True, "completed", {}, []))
    rig.close()


@case("B6 credentials: exposure records BEFORE the bootstrap hold, the value only on stdin inside the hold, never in the store, journal, requests, output or result")
def _():
    rig = Rig()
    rig.fake.worker_code = 0
    secret = "synthetic-credential-%s" % uniq("v")
    req = rig.request(spec=rig.spec(required_credential_names=["API_TOKEN"], stdin_protocol="bootstrap"), grants=["API_TOKEN=env:SRC_TOKEN"], authorization=WHO,
                      grant_notes={"API_TOKEN": {"declared_lifetime": "static", "declared_revocation": "manual", "scope_note": "synthetic test credential"}})
    rc, res = rig.run_child(req, environ={"SRC_TOKEN": secret})
    C.check("the run completed", (res["ok"], res["status"], res.get("error")), (True, "completed", None))
    ex = FT.raw_conn(rig.store).execute("SELECT grant_name, source_kind, profile FROM credential_exposures").fetchall()
    C.check("one exposure row for the grant (names only), the node's profile recorded", [tuple(r) for r in ex], [("API_TOKEN", "env", "trusted_development")])
    ops = [e for e in rig.journal() if e.get("ev") in ("may_execute", "grants_written")]
    names = [e.get("op") or e["ev"] for e in ops]
    C.check("grants were written inside the bootstrap hold, after the attach and the start", names[names.index("containers.attach"):names.index("containers.attach") + 3], ["containers.attach", "containers.start", "grants_written"])
    blobs = {"journal": open(os.path.join(rig.runs, req.run_id, req.attempt_id, "ops.journal")).read(), "requests": json.dumps([{k: v for k, v in r.items() if k != "stdin_received"} for r in rig.fake.requests], default=str),
             "store": json.dumps([dict(r) for r in rig.obligations()], default=str) + "".join(str(r) for r in FT.raw_conn(rig.store).execute("SELECT data FROM journal").fetchall()),
             "result": json.dumps(res)}
    C.check("the value appears in none of them", [k for k, v in blobs.items() if secret in v], [])
    C.check("it was delivered exactly once, on the attach stdin (what the fake worker received), as one JSON object",
            [json.loads(r["stdin_received"].decode()) for r in rig.fake.requests if r.get("stdin_received")], [{"API_TOKEN": secret}])
    out = open(os.path.join(rig.runs, req.run_id, req.attempt_id, "output.log"), "rb").read().decode("utf-8", "replace")
    C.check("the worker's output (the fake echoes stdin) is redacted: the value is not there, its mark is", (secret in out, "[REDACTED:API_TOKEN]" in out), (False, True))
    rig.close()


@case("B7 a declared credential that is not granted is refused before anything is launched (T9 left this check to T13)")
def _():
    rig = Rig()
    req = rig.request(spec=rig.spec(required_credential_names=["API_TOKEN", "OTHER"], stdin_protocol="bootstrap"), grants=["API_TOKEN=env:SRC_TOKEN"], authorization=WHO,
                      grant_notes={"API_TOKEN": {"declared_lifetime": "static", "declared_revocation": "manual", "scope_note": "synthetic"}})
    rc, res = rig.run_child(req, environ={"SRC_TOKEN": "x"})
    C.check("credential_unavailable / required_not_granted, no worker created", (res["status"], res["error"]["code"], res["error"]["detail"]["reason"],
            [e for e in rig.journal() if e.get("ev") == "may_execute" and e["op"] == "containers.create" and "wrk" in str(e.get("name"))]), ("failed", "credential_unavailable", "required_not_granted", []))
    C.check("a run that failed BEFORE its worker was launched cleans up after itself (the missing outputs recorded as absent, with the reason): nothing left, nothing blocks",
            (rig.empty(), rig.blocking(), res["cleanup"]["complete"], H.Ledger(os.path.join(rig.runs, req.run_id, req.attempt_id), allow_sticky=True).read()["cleaned"]), ({}, [], True, True))
    rig.close()


@case("B8 the host backend is not wired into run.py (scope): refused before anything is created, distinct code, nothing leaks")
def _():
    rig = Rig()
    rc, res = rig.run_child(rig.request(backend="host", network_policy="unrestricted", trusted_host=True))
    C.check("capability_unavailable / backend_not_wired, no mutating request of the attempt", (res["status"], res["error"]["code"], res["error"]["detail"]["reason"],
            [e["op"] for e in rig.journal() if e.get("ev") == "may_execute"]), ("failed", "capability_unavailable", "backend_not_wired", []))
    rig.close()


@case("B9 a launch refused before any worker was created (limits outside the bounds) leaves nothing behind: no worker obligation exists, so the controller cleans up")
def _():
    rig = Rig()
    rc, res = rig.run_child(rig.request(limits={"pids": 10 ** 9}))
    C.check("failed with the launch refusal, cleaned up, nothing blocks", (res["status"], res["error"]["code"], res["cleanup"]["complete"], rig.empty(), rig.blocking()),
            ("failed", "LaunchSpecInvalid", True, {}, []))
    rig.close()


# ═══ D. cleanup: owned-only, idempotent, complete, refuses before the outputs ═════════════════════════════
def session(rig, **kw):
    OB._unregister_for_tests()
    env = RUN.Env(allow_sticky=True, layers=Layers(), accounts=Accts(), console=Console(), euid=EUID, data_root_reader=lambda: rig.dr, roles=F.ProcessRoles(),
                  store_open=lambda repo: Store.open(repo, clock=rig.world.clock), harden=False, own_group=False, runtime_kw={}, **kw)
    return RUN.open_session(rig.request(), env), env


def mk_volume(c, rig, nonce=None, labels=True, track=True):
    nonce = nonce or os.urandom(16).hex()
    name = "wf-ws-%s-%s" % (__import__("forgeworker.workspace", fromlist=["x"]).run8_of(rig.k["run_id"]), nonce)
    lab = {"wf.run": rig.k["run_id"], "wf.attempt": rig.k["attempt_id"], "wf.nonce": nonce, "wf.kind": "ws"} if labels is True else (labels or {})
    if track:
        c.tracker("intend", "volume", name, None)
    c.fence.guarded_call("volumes.create", lambda h: c.fence.client.volume_create({"Name": name, "Driver": "local", "Labels": lab}, deadline=h.deadline),
                         meta=c.runtime.meta(c.read_client, name=name, nonce=nonce))
    return name


def run_cleanup(c):
    return CL.cleanup_attempt(c.fence, rows=lambda: RUN._rows(c), observe=c.tracker.observe, ledger=c.ledger, meta=RUN._meta(c))


@case("D1 cleanup REFUSES before the required outputs are collected, before any inspection or removal; with them declared absent it proceeds")
def _():
    rig = Rig()
    cm, _env = session(rig)
    with cm as c:
        name = mk_volume(c, rig)
        c.ledger.declare_required(["reports/qe.md"])
        before = len(rig.fake.requests)
        e = C.raises("required_output_missing", "required_output_missing", lambda: run_cleanup(c))
        C.check("it named the missing output and sent nothing: no request at all", (e.detail["missing"] if e else None, len(rig.fake.requests) - before), (["reports/qe.md"], 0))
        C.check("the volume is untouched", name in rig.fake.volumes, True)
        c.ledger.declare_absent("reports/qe.md", "the worker failed before writing it")
        rep = run_cleanup(c)
        C.check("complete once the output is declared absent", (rep["complete"], [o["outcome"] for o in rep["outcomes"]], name in rig.fake.volumes), (True, ["removed"], False))
    rig.close()


@case("D2 cleanup is complete for 0, 1, 20, 21 and 100 resources, idempotent, never from a daemon listing; foreign objects are untouched (AC-7.3, AC-7.4, AC-10.11)")
def _():
    for n in (0, 1, 20, 21, 100):
        rig = Rig()
        cm, _env = session(rig)
        with cm as c:
            ours = [mk_volume(c, rig) for _i in range(n)]
            # foreign: a labelled-like volume that is not in any obligation; a squatter: OUR obligation's name taken by foreign labels
            rig.fake._volume_create({"Name": "wf-ws-%s-%s" % ("ffffffff", "0" * 32), "Labels": {"wf.run": "somebody-else"}})
            rig.fake._volume_create({"Name": "plain-user-volume", "Labels": {}})
            sq = "wf-ws-%s-%s" % ("abcdef12", "1" * 32)
            rig.fake._volume_create({"Name": sq, "Labels": {"wf.run": "squatter"}})
            c.tracker("intend", "volume", sq, None)
            rep = run_cleanup(c)
            removed = [o for o in rep["outcomes"] if o["outcome"] == "removed"]
            foreign = [o for o in rep["outcomes"] if o["outcome"] == "foreign_untouched"]
            C.check("n=%d: every owned volume removed" % n, (len(removed), [v for v in ours if v in rig.fake.volumes]), (n, []))
            C.check("n=%d: the squatted name is left alone and reported; not complete (it still blocks)" % n, (len(foreign), rep["complete"], sq in rig.fake.volumes), (1, False, True))
            C.check("n=%d: foreign and unrelated volumes untouched" % n, ("plain-user-volume" in rig.fake.volumes, "wf-ws-ffffffff-%s" % ("0" * 32) in rig.fake.volumes), (True, True))
            C.check("n=%d: the daemon's volume list was never consulted" % n, [r for r in rig.fake.seen("GET") if re.fullmatch(r"/volumes", r["path"])], [])
            deletes = len(rig.fake.seen("DELETE"))
            rep2 = run_cleanup(c)
            C.check("n=%d: a second run does nothing new to what it owns (idempotent)" % n, (len(rig.fake.seen("DELETE")) - deletes, [o["outcome"] for o in rep2["outcomes"]]), (0, ["foreign_untouched"]))
        rig.close()


@case("D3 owned-only by identity: a held container whose id now carries foreign labels is untouched; a running worker is never removed by cleanup")
def _():
    rig = Rig()
    cm, _env = session(rig)
    with cm as c:
        nonce = os.urandom(16).hex()
        run8 = __import__("forgeworker.workspace", fromlist=["x"]).run8_of(rig.k["run_id"])
        ids = {}
        for kind in ("prov", "wrk"):
            name = "wf-%s-%s-%s" % (kind, run8, nonce if kind == "prov" else os.urandom(16).hex())
            nn = name.rsplit("-", 1)[1]
            c.tracker("intend", "container", name, None)
            cid = c.fence.guarded_call("containers.create", lambda h: c.fence.client.container_create(name, {"Image": rig.image, "Labels": {
                "wf.run": rig.k["run_id"], "wf.attempt": rig.k["attempt_id"], "wf.nonce": nn}}, deadline=h.deadline)["Id"], meta=c.runtime.meta(c.read_client, name=name, nonce=nn))
            c.tracker("created", "container", name, cid)
            ids[kind] = cid
        C.check("both are held", sorted(r["state"] for r in rig.obligations() if r["kind"] == "container"), ["held", "held"])
        rig.fake.containers[ids["prov"]]["Config"]["Labels"]["wf.nonce"] = "someone-elses"
        rig.fake.containers[ids["wrk"]]["State"]["Running"] = True
        rep = run_cleanup(c)
        by = {o["name"].split("-")[1]: o["outcome"] for o in rep["outcomes"]}
        C.check("the replaced one is untouched and reported; the running one is not removed", (by, rep["complete"]), ({"prov": "foreign_untouched", "wrk": "still_running"}, False))
        C.check("both still exist, no DELETE was sent", (sorted(c_["Id"] for c_ in rig.fake.containers.values() if not c_["Name"].startswith("/wf-canary")), rig.fake.seen("DELETE")), (sorted(ids.values()), []))
    rig.close()


@case("D4 a crash or a refusal in the middle of cleanup converges: the next run finishes what is left, by recorded id")
def _():
    rig = Rig()
    cm, _env = session(rig)
    with cm as c:
        names = [mk_volume(c, rig) for _i in range(5)]
        rig.fake.script("DELETE", r"/volumes/", FD.status(500), times=2, skip=1)
        rep = run_cleanup(c)
        C.check("two removals failed (the daemon answered 500), three succeeded; not complete", (sorted(o["outcome"] for o in rep["outcomes"]), rep["complete"]), (["failed", "failed", "removed", "removed", "removed"], False))
        rep = run_cleanup(c)
        C.check("the next run finishes the two", (sorted(o["outcome"] for o in rep["outcomes"]), rep["complete"], [v for v in names if v in rig.fake.volumes]), (["removed", "removed"], True, []))
        C.check("everything is released", sorted({r["state"] for r in rig.obligations()}), ["released"])
    rig.close()


# ═══ E. crashes of the controller converge through the verifier ═══════════════════════════════════════════
@case("E1 the controller dies at each named point (a real process, os._exit / SIGKILL): the verifier's reconcile_attempt converges, nothing leaks, nothing foreign is deleted")
def _():
    for point, after, kill in (("after_negotiate", 0, False), ("after_provision", 0, False), ("after_launch", 0, False), ("after_exit", 0, False), ("after_discard", 0, False),
                               ("after_collect", 0, False), ("before_cleanup", 0, False), ("after_launch", 0, True), ("in_hold", 3, False), ("in_hold", 7, False), ("in_hold", 12, True)):
        rig = Rig()
        foreign = rig.fake.seed_canary(name="somebody-elses-container", labels={"app": "theirs"})
        rig.fake.worker_code = None if point in ("after_launch",) else 0
        rc, res = rig.run_child(rig.request(), crash_at=point, after=after, kill=kill)
        want = -signal.SIGKILL if kill else 77
        C.check("%s#%d%s: the controller died at the point (no result)" % (point, after, " (SIGKILL)" if kill else ""), (rc, res), (want, None))
        had = len(rig.obligations())
        rep = rig.reconcile()
        C.check("  reconcile converged: nothing blocks, report complete (%d obligation(s) existed)" % had, (rep["complete"], rig.blocking()), (True, []))
        left = rig.empty()
        left.get("containers", {}).pop(foreign, None)
        C.check("  nothing of the attempt left on the daemon", {k: v for k, v in left.items() if k != "containers" or v}, {})
        C.check("  the foreign container was never touched", (foreign in rig.fake.containers, [r for r in rig.fake.seen("DELETE") if foreign in r["path"]]), (True, []))
        rig.close()


@case("E2 the controller dies INSIDE cleanup (a hold of one of its own removals): the next pass converges - by the verifier, and by a fresh controller's cleanup (AC-7.5, AC-10.8)")
def _():
    rig = Rig()
    rig.fake.worker_code = 0
    rc, res = rig.run_child(rig.request())
    holds = len({e["hold"] for e in rig.journal() if e.get("ev") == "may_execute"})
    C.check("a complete run: the number of fenced holds it takes", (res["ok"], holds > 10), (True, True))
    rig.close()
    for via in ("verifier", "controller"):
        for back in (4, 1):
            rig = Rig()
            rig.fake.worker_code = 0
            rc, res = rig.run_child(rig.request(), crash_at="in_hold", after=holds - back)
            C.check("%s/%d: died inside cleanup (the last holds are its removals)" % (via, back), (rc, res), (77, None))
            left = len(rig.blocking())
            if via == "verifier":
                rep = rig.reconcile()
                done = rep["complete"]
            else:
                # the lease is still the controller's (it has not lapsed): a fresh controller process finishes the cleanup
                rc2, res2 = rig.run_child(rig.request(), mode="cleanup")
                done = res2["ok"]
            C.check("  %s converged (%d obligation(s) were still open)" % (via, left), (done, rig.blocking(), rig.empty()), (True, [], {}))
            rig.close()


if not LIB:
    for f in FAKES:
        f.stop()
    for p_ in CHILDREN:
        if p_.poll() is None:
            p_.kill()
    T.cleanup(ROOT)
    C.done()
