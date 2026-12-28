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
* K  the host backend end to end (T13a): `host_process_group` obligation opened before the leader starts, cancellation per plan §8.4, verified-gone settlement, crashes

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
import forgeworker_kernel as KM  # noqa: E402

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


def _ps(*cols):
    out = subprocess.run(["ps", "-A", "-o", ",".join(c + "=" for c in cols)], capture_output=True, text=True).stdout
    return [tuple(int(x) for x in line.split()) for line in out.splitlines() if line.strip()]


def sim_lister(leader):
    """Linux semantics on a host without /proc (macOS): the leader, its process group and every descendant, by `ps` - what `cancel._linux_tree_members` reads from /proc."""
    table = {pid: (ppid, pgid) for pid, ppid, pgid in _ps("pid", "ppid", "pgid")}
    found = {pid for pid, (_pp, pg) in table.items() if pg == leader} | ({leader} if leader in table else set())
    grew = True
    while grew:
        grew = False
        for pid, (pp, _pg) in table.items():
            if pid not in found and pp in found:
                found.add(pid)
                grew = True
    return sorted(found)


def sim_members(sid):
    """The processes of the leader's session (its group, for a worker that leads both)."""
    return sorted(pid for pid, _pp, pg in _ps("pid", "ppid", "pgid") if pg == sid)


SIM = dict(host_platform="linux", host_lister=sim_lister, host_members=sim_members)
LINUX_REAL = sys.platform.startswith("linux")
MODES = ("real",) if LINUX_REAL else ("real", "sim")       # `sim`: Linux semantics on macOS through `ps`; `real`: this platform as it is


def child_env(cfg):
    class Die:
        def __init__(self):
            self.n = {}
            self.seen_ready = False

        def point(self, name):
            self.n[name] = self.n.get(name, 0) + 1
            rel = cfg.get("release")
            if rel and name == "wait_slice":          # release the worker only once a snapshot taken AFTER it started its child has seen that child
                if self.seen_ready:
                    with open(rel["go"], "w") as f:
                        f.write("go")
                    cfg["release"] = None
                elif os.path.exists(rel["ready"]):
                    self.seen_ready = True
            if cfg.get("crash_at") == name and self.n[name] > cfg.get("after", 0):
                if cfg.get("kill"):
                    os.kill(os.getpid(), signal.SIGKILL)
                os._exit(77)
    img = cfg["image"]
    die = Die()
    extra = {}
    if cfg.get("egress_image"):                # WF-008C: the enforcement image, verified by the test wiring exactly as `image_verify` above
        from forgeworker import egress as _EG
        _pin = _EG.ENFORCEMENT_IMAGE
        extra["egress_image_verify"] = lambda client, req: IM.VerifiedImage(
            image_id=cfg["egress_image"], user="10002:10002", volumes=(),
            provenance={"dockerfile_sha256": _pin["dockerfile_sha256"], "base_image_digest": _pin["base_image_digest"],
                        "packages": ["ca-certificates=20250419+deb13u1"], "build_time": "t", "builder_node_id": "n"})
    sim = SIM if cfg.get("sim") else {}
    extra.update(catalogue_dir=cfg.get("catalogue_dir"), catalogue_owners=(EUID, 0))   # I1: the rig's state stands in for the root-owned <etc>
    for k in ("attempt_auth_dir",):
        if cfg.get(k):
            extra[k] = cfg[k]
    if cfg.get("attempt_auth_dir"):
        extra["attempt_auth_owners"] = (EUID, 0)
        extra["attempt_auth_now"] = lambda: __import__("datetime").datetime(2026, 1, 1, 0, 30, tzinfo=__import__("datetime").timezone.utc)
    return RUN.Env(fence_hooks=die, owners=None, allow_sticky=True, layers=Layers(), accounts=Accts(), console=Console(), euid=EUID, **sim,
                   data_root_reader=lambda: cfg["dr"], store_open=lambda repo: Store.open(repo, clock=StoreClock()),
                   image_verify=lambda client, req: IM.VerifiedImage(image_id=img, user="10001:10001", volumes=(), provenance={}),
                   closure_check=lambda: True, environ=cfg.get("environ") or {}, slice_s=cfg.get("slice", 0.2),
                   disk_interval_s=cfg.get("disk_interval", 3600.0), points=die, runtime_kw={"trusted_peers": None}, **extra)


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


class XFake(KM.ProbeHijack, EFake):
    """WF-008C: EFake whose shipped-code containers (pod sandbox, self-tests, relay, forwarder) answer through the kernel model of the backends
    suite, so a controlled-egress attempt runs through a REAL controller process. `loss_on_wait`: the next `/wait` on the worker first stops
    the relay, then lets the worker exit with that code (the plane is lost INSIDE the slice in which the worker exits)."""

    def __init__(self, path, **kw):
        super().__init__(path, **kw)
        self.kernel = KM.Kernel()
        self.loss_on_wait = None
        self.created = []                       # (shipped-code mode or None, Image) of every container created

    def _container_create(self, name, cfg):
        res = super()._container_create(name, cfg)
        if res[0] == 201:
            self.created.append((KM.cmode(cfg), cfg.get("Image")))
        return res

    def plane(self, mode):
        return [c for c in self.containers.values() if KM.cmode(c["Config"]) == mode]

    def stop_relay(self):
        with self.cond:
            for c in self.plane("relay"):
                if c["State"]["Running"]:
                    self._exit(c, 137)
            self.cond.notify_all()

    def _route(self, method, path, version, query, headers, body, entry):
        m = re.fullmatch(r"/containers/([0-9a-f]{12,64})/wait", path) if method == "POST" else None
        if m and self.loss_on_wait is not None:
            c = self._find_container(m.group(1))
            if c is not None and c["Name"].lstrip("/").startswith("wf-wrk-"):
                with self.cond:
                    for r in self.plane("relay"):
                        self._exit(r, 137)
                    self._exit(c, self.loss_on_wait)
                    self.loss_on_wait = None
                    self.cond.notify_all()
        return super()._route(method, path, version, query, headers, body, entry)


class Rig:
    """One attempt: a fake daemon, a registered runtime, a node, a real store with a claimed task, a source repository with one commit."""

    def __init__(self, profile="trusted_development", fake=None, slice_s=0.2, docker=True, **fk):
        self.dir = os.path.join(ROOT, uniq("r"))
        os.makedirs(self.dir, mode=0o700)
        self.state, self.runs = os.path.join(self.dir, "state"), os.path.join(self.dir, "runs")
        os.makedirs(self.state, mode=0o700)
        os.makedirs(self.runs, mode=0o700)
        self.dr = "dr-1"
        self.kw = dict(clock=FakeClock(), sleeper=lambda s: None, allow_sticky=True, data_root_reader=lambda: self.dr, trusted_peers=T.trusted_peers())
        if docker:
            self.fake = fake or EFake(os.path.join(SOCKDIR, uniq("s")), daemon_id=uniq("daemon-"), **fk)
            if fake is None:
                self.fake.start()
                FAKES.append(self.fake)
            self.image = self.fake.add_image()
            self.rid = uniq("rt-")
            self.rt = R.Runtime.register(self.state, self.rid, self.fake.path, canary_image=self.image, authorized_by="admin", **self.kw)
        else:                                  # a Docker-less node: no daemon, no socket, no registered runtime (plan §4, "host backend: n/a")
            self.fake = self.image = self.rid = self.rt = None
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
        if getattr(req, "egress_image", None):      # WF-008C: the test wiring verifies the request's enforcement image (child_env)
            cfg.setdefault("egress_image", req.egress_image["image_id"])
        cfg.setdefault("catalogue_dir", self.state)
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
        if f is None:
            return {}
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
    C.check("NEG no data root in the env -> no --data-root argument", "--data-root" in argv, False)
    spied.clear()
    RUN.run_attempt(req, popen=Spy, env=RUN.Env(allow_sticky=True, data_root="/srv/docker-root"), environ={"SRC_TOKEN": "x"})
    C.check("NEG the env's data root crosses to the dedicated controller as its --data-root argument (rehearsal 2026-12-16: "
            "without it every container attempt was refused continuity_lost: data_root_unverifiable)",
            spied[0][0][-2:], ["--data-root", "/srv/docker-root"])
    _dr = os.path.join(rig.root if hasattr(rig, "root") else os.path.dirname(req.scratch()), "dr-probe")
    os.makedirs(_dr, exist_ok=True)
    C.check("data_root_reader: none injected, no path -> None (continuity unknown, fail closed)", RUN.data_root_reader(RUN.Env()), None)
    C.check("data_root_reader: a path -> the node identity reader of that path (dir:<dev>:<ino>)",
            RUN.data_root_reader(RUN.Env(data_root=_dr))().split(":")[0], "dir")
    _inj = lambda: "injected"  # noqa: E731
    C.check("data_root_reader: an injected reader wins over the path", RUN.data_root_reader(RUN.Env(data_root=_dr, data_root_reader=_inj)), _inj)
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
    r = RUN.request_cancel(rig.state, rig.runs, rig.k["run_id"], rig.k["attempt_id"], by="operator", reason="user asked", env=RUN.Env(allow_sticky=True))
    C.check("the request is recorded, first, and the controller is alive", (r["state"], r["first"], r["controller_alive"], r["request"]["by"]), ("requested", True, True, "operator"))
    again = RUN.request_cancel(rig.state, rig.runs, rig.k["run_id"], rig.k["attempt_id"], by="someone else", reason="again", env=RUN.Env(allow_sticky=True))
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
    RUN.request_cancel(rig.state, rig.runs, rig.k["run_id"], rig.k["attempt_id"], by="operator", reason="stop", env=RUN.Env(allow_sticky=True))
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


@case("C3a I11a Canceller.observe: a loss seen before termination is verified is recorded once in the progress, next to the first request")
def _():
    d = os.path.join(ROOT, uniq("cl"))
    os.makedirs(d, mode=0o700)
    led = CN.CancelLedger(d, allow_sticky=True)
    led.request("operator", "user asked")
    calls = []
    seq = [None, ["relay"], ["relay", "forwarder"]]

    def obs():
        calls.append(1)
        return seq[min(len(calls) - 1, len(seq) - 1)]
    be = StubBackend([bad_report(states={"x": "running"}), ok_report()], ["running"])
    clock = FakeClock()
    prog = CN.Canceller(be, None, led, clock=clock, sleeper=lambda s: clock.advance(s), grace_s=4, poll_s=2, observe=obs).execute()
    C.check("observed before TERM, then on each grace poll until a loss; the first loss is kept", (prog["egress_lost"], len(calls), prog["verified"]),
            (["relay"], 2, True))
    C.check("the loss is durable in the ledger's progress; the first request is unchanged", (led.progress().get("egress_lost"), led.requested()["by"], led.requested()["reason"]),
            (["relay"], "operator", "user asked"))
    led2 = CN.CancelLedger(os.path.join(d, "b"), allow_sticky=True)
    os.makedirs(os.path.join(d, "b"), mode=0o700)
    led2.request("operator", "user asked")
    prog = CN.Canceller(StubBackend([ok_report()], ["exited"]), None, led2, clock=FakeClock(), sleeper=lambda s: None, observe=lambda: None).execute()
    C.check("an intact plane: nothing recorded", ("egress_lost" in prog, "egress_lost" in led2.progress()), (False, False))
    led3 = CN.CancelLedger(os.path.join(d, "c"), allow_sticky=True)
    os.makedirs(os.path.join(d, "c"), mode=0o700)
    led3.request("operator", "user asked")
    prog = CN.Canceller(StubBackend([ok_report()], ["exited"]), None, led3, clock=FakeClock(), sleeper=lambda s: None, observe=lambda: ["sandbox"]).execute()
    C.check("a loss before the first signal is recorded even when TERM verifies at once", prog["egress_lost"], ["sandbox"])


@case("C3b I11a outcome: another first request stands; a loss observed before verification makes the attempt never ok, error egress_enforcement_lost")
def _():
    class Ctx:
        pass

    def ctx(first, lost=None):
        c = Ctx()
        d = os.path.join(ROOT, uniq("eo"))
        os.makedirs(d, mode=0o700)
        c.cancels = CN.CancelLedger(d, allow_sticky=True)
        c.cancels.request(*first)
        if lost is not None:
            c.egress_lost = lost
        return c
    c = ctx(("operator", "user asked"))
    C.check("operator cancel, plane intact: unchanged (ok, no error)", RUN._egress_outcome(c, True, None), (True, None))
    c = ctx(("operator", "user asked"), ["relay"])
    ok, err = RUN._egress_outcome(c, True, None)
    C.check("operator cancel then loss: not ok, egress_enforcement_lost, the first request named, the loss listed",
            (ok, err["code"], err["detail"]["first_request"], err["detail"]["lost"]),
            (False, "egress_enforcement_lost", {"by": "operator", "reason": "user asked"}, ["relay"]))
    c = ctx(("controller", "timeout"), ["unobservable"])
    ok, err = RUN._egress_outcome(c, True, {"code": "x", "message": "m"})
    C.check("timeout then an unobservable plane: not ok, the other error kept in the detail", (ok, err["code"], err["detail"]["also"]["code"]),
            (False, "egress_enforcement_lost", "x"))
    c = ctx(("egress-health", "egress_enforcement_lost"), ["relay"])
    ok, err = RUN._egress_outcome(c, True, None)
    C.check("the loss itself first: the I11 outcome (by egress-health)", (ok, err["code"], err["detail"]["by"], "first_request" in err["detail"]),
            (False, "egress_enforcement_lost", "egress-health", False))
    # _egress_observe: once, fail closed, never for the loss's own request, nothing without a health probe
    class _EgBackend:
        def __init__(self, health):
            self._health = health

        def health(self, handle):
            if isinstance(self._health, Exception):
                raise self._health
            return self._health
    c = ctx(("operator", "user asked"))
    be = _EgBackend(["forwarder"])
    C.check("observe: the backend's lost roles", (RUN._egress_observe(c, be, None), c.egress_lost), (["forwarder"], ["forwarder"]))
    be._health = []
    C.check("observe: a remembered loss is not forgotten", RUN._egress_observe(c, be, None), ["forwarder"])
    c = ctx(("operator", "user asked"))
    C.check("observe: an unobservable plane is a lost one", RUN._egress_observe(c, _EgBackend(RuntimeError("gone")), None), ["unobservable"])
    c = ctx(("operator", "user asked"))
    C.check("observe: an intact plane -> nothing", (RUN._egress_observe(c, _EgBackend([]), None), getattr(c, "egress_lost", None)), (None, None))
    c = ctx(("egress-health", "egress_enforcement_lost"))
    C.check("observe: not again when the loss is the first request", RUN._egress_observe(c, _EgBackend(["relay"]), None), None)
    c = ctx(("operator", "user asked"))
    C.check("observe: no health probe (not a controlled-egress backend) -> nothing", RUN._egress_observe(c, object(), None), None)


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
    C.check("a request for an attempt that does not exist is refused, never created", (reason_of(lambda: RUN.request_cancel(os.path.join(ROOT, "no-node"), os.path.join(ROOT, "nope"), "r", "a", by="x", reason="y", env=RUN.Env(allow_sticky=True)))[0]), "fs_unsafe_path")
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


@case("C5b the witness accumulates across snapshots (a child that escaped its session is still a recorded pair), reports growth to its sink, and the ledger keeps the tree record (AC-7.2)")
def _():
    class Reader:
        def __init__(self):
            self.alive = {10: "100", 11: "110"}

        def start_time(self, pid):
            if pid not in self.alive:
                raise ProcessLookupError(pid)
            return self.alive[pid]
    rd, seen = Reader(), []
    listed = [[10, 11]]
    w = CN.TreeWitness(procid.ProcessIdentity(10, "100", "b", 10), lister=lambda sid: list(listed[0]), reader=rd, sink=lambda pairs: seen.append(list(pairs)))
    w.snapshot()
    rd.alive[12] = "120"
    listed[0] = [10, 12]                      # 11 left the listing (it escaped the session / exited); 12 is new
    w.snapshot()
    w.snapshot()                              # nothing new: the sink is not called again
    C.check("the pairs are the union of every snapshot; the sink saw each growth once", (w.pairs, len(seen)), ([(10, "100"), (11, "110"), (12, "120")], 2))
    del rd.alive[10], rd.alive[12]
    C.check("11 escaped the listing and is still recorded: it is a survivor", w.survivors(), [{"pid": 11, "start_time": "110"}])
    base = os.path.join(ROOT, uniq("cl"))
    os.makedirs(base, mode=0o700)
    led = CN.CancelLedger(base, allow_sticky=True)
    C.check("no tree record yet", led.tree(), None)
    leader = procid.ProcessIdentity(10, "100", "b", 10)
    led.write_tree("wf-wrk-x-1", leader, [(10, "100"), (11, "110")])
    t = led.tree()
    C.check("the tree record keeps the name, the leader identity and the pairs (owner-only file)", (t["name"], procid.ProcessIdentity.from_dict(t["leader"]), t["pairs"], T.mode(os.path.join(base, "cancel", "tree.json"))),
            ("wf-wrk-x-1", leader, [[10, "100"], [11, "110"]], 0o600))
    C.check("a tree record does not make a cancellation: the state stays none", led.state(), "none")
    with open(os.path.join(base, "cancel", "tree.json"), "w") as f:
        f.write("{torn")
    C.check("a torn tree record is refused, never read as empty", reason_of(led.tree), ("fs_unsafe_path", "bad_cancel_record"))


@case("C5c the Linux tree listing finds the session AND the descendants of the leader (a child that called setsid is still a descendant)")
def _():
    proc = os.path.join(ROOT, uniq("proc"))
    os.makedirs(proc)
    table = {100: (1, 100), 101: (100, 100), 102: (101, 102), 103: (1, 103), 104: (103, 103), 105: (1, 100)}   # pid: (ppid, sid)
    for pid, (ppid, sid) in table.items():
        os.makedirs(os.path.join(proc, str(pid)))
        with open(os.path.join(proc, str(pid), "stat"), "w") as f:
            f.write("%d (a b) c) S %d %d %d 0 0 0 0 0 0 0 0 0 0 0 0 0 0 5 0\n" % (pid, ppid, sid, sid))
    C.check("session members of 100: the leader, its child, and the orphan that kept the session (105)", sorted(CN._linux_session_members(100, proc)), [100, 101, 105])
    C.check("tree of 100: session members plus the descendant that left the session (102 via 101); 103/104 are unrelated", sorted(CN._linux_tree_members(100, proc)), [100, 101, 102, 105])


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


@case("B9 a launch refused before any worker was created (limits outside the bounds) leaves nothing behind: no worker obligation exists, so the controller cleans up")
def _():
    rig = Rig()
    rc, res = rig.run_child(rig.request(limits={"pids": 10 ** 9}))
    C.check("failed with the launch refusal, cleaned up, nothing blocks", (res["status"], res["error"]["code"], res["cleanup"]["complete"], rig.empty(), rig.blocking()),
            ("failed", "LaunchSpecInvalid", True, {}, []))
    rig.close()


# ═══ X. controlled egress in the controller (WF-008C T5; AC-1.1, AC-5.2, review findings 1 and 4) ══════════════════════════
@case("X1 the request: egress_profile and egress_image travel together, only under controlled-egress, only on the container backend")
def _():
    rig = Rig()
    good = rig.request().to_data()
    eimg = {"image_id": "sha256:" + "e" * 64}
    ok_ = dict(good, network_policy="controlled-egress", egress_profile="anthropic", egress_image=eimg)
    C.check("a controlled-egress request round-trips", RUN.RunRequest.from_data(ok_).to_data(), ok_)
    for desc, bad in (("no profile", dict(ok_, egress_profile=None)), ("no enforcement image", dict(ok_, egress_image=None)),
                      ("a profile under none", dict(good, egress_profile="anthropic")), ("an image under run-local", dict(good, network_policy="run-local", egress_image=eimg)),
                      ("a destination list instead of a profile name", dict(ok_, egress_profile=["api.anthropic.com"])),
                      ("the host backend", dict(ok_, backend="host", runtime_id=None, image=None, trusted_host=True))):
        C.raises_exc("refused: %s" % desc, ValueError, lambda: RUN.RunRequest.from_data(bad))
    rig.close()


class _EgCtx:
    """The parts of a controller context `_wait` reads: env, clock, cancellation ledger."""

    def __init__(self):
        d = os.path.join(ROOT, uniq("eg"))
        os.makedirs(d, mode=0o700)
        self.cancels = CN.CancelLedger(d, allow_sticky=True)
        self.clock = FakeClock()
        self.env = RUN.Env(slice_s=0.01, disk_interval_s=3600.0)
        self.env.point = lambda name: None


class _EgBackend:
    def __init__(self, health):
        self._health, self.waits = health, 0

    def health(self, handle):
        if isinstance(self._health, Exception):
            raise self._health
        return self._health

    def wait(self, handle, timeout_s):
        self.waits += 1
        if self.waits > 3:
            return "exited"
        raise WorkerError("timeout", "slice", {})


@case("X2 the wait loop: a lost (or unobservable) enforcement plane requests cancellation egress_enforcement_lost; it never keeps waiting on a degraded run")
def _():
    spec_ = B.LaunchSpec.from_data({"argv": ["x"], "timeout_s": 100})
    for desc, health in (("the relay stopped", ["relay"]), ("the forwarder and sandbox stopped", ["forwarder", "sandbox"]),
                         ("health cannot be observed", RuntimeError("daemon gone"))):
        c, be = _EgCtx(), _EgBackend(health)
        got = RUN._wait(c, be, None, spec_, None)
        C.check("%s -> cancelled before any wait, reason egress_enforcement_lost" % desc, (got, be.waits, c.cancels.requested()["reason"], c.cancels.requested()["by"]),
                ((None, True), 0, "egress_enforcement_lost", "egress-health"))
    c, be = _EgCtx(), _EgBackend([])
    C.check("an intact plane: the worker is waited on as before", (RUN._wait(c, be, None, spec_, None), c.cancels.requested()), (("exited", False), None))


@case("X3 the enforcement image is verified separately and is never the worker image; the snapshot comes from the PROTECTED node catalogue, bound to the attempt")
def _():
    from forgeworker import egress as EG
    rig = Rig()
    req = rig.request(network_policy="controlled-egress", egress_profile="anthropic", egress_image={"image_id": rig.image})
    wimg = IM.VerifiedImage(image_id=rig.image, user="10001:10001", volumes=(), provenance={})
    eprov = {"dockerfile_sha256": EG.ENFORCEMENT_IMAGE["dockerfile_sha256"], "base_image_digest": EG.ENFORCEMENT_IMAGE["base_image_digest"],
             "packages": ["ca-certificates=20250419+deb13u1"], "build_time": "t", "builder_node_id": "n"}
    eimg = IM.VerifiedImage(image_id="sha256:" + "e" * 64, user="10002:10002", volumes=(), provenance=eprov)
    ctx = type("Ctx", (), {})()
    ctx.req, ctx.fence = req, type("Fe", (), {"client": None})()
    ctx.env = RUN.Env(egress_image_verify=lambda client, r: wimg, allow_sticky=True)
    C.check("the worker image offered as the enforcement image -> unverifiable", reason_of(lambda: RUN._verify_egress_image(ctx, wimg)), ("unverifiable", "egress_image_is_worker_image"))
    ctx.env = RUN.Env(egress_image_verify=lambda client, r: eimg, allow_sticky=True)
    C.check("a distinct verified image is the enforcement image", RUN._verify_egress_image(ctx, wimg), eimg)
    for desc, bad in (("a worker-image Dockerfile", dict(eprov, dockerfile_sha256="a" * 64)), ("another base", dict(eprov, base_image_digest="sha256:" + "b" * 64)),
                      ("an extra package (git)", dict(eprov, packages=["ca-certificates=1", "git=1"])), ("no packages", dict(eprov, packages=[])),
                      ("no provenance", {})):
        other = IM.VerifiedImage(image_id="sha256:" + "f" * 64, user="10002:10002", volumes=(), provenance=bad)
        ctx.env = RUN.Env(egress_image_verify=lambda client, r, o=other: o, allow_sticky=True)
        C.check("a distinct verified image from %s is not an enforcement image -> unverifiable" % desc,
                reason_of(lambda: RUN._verify_egress_image(ctx, wimg)), ("unverifiable", "egress_image_not_enforcement"))
    ctx.env = RUN.Env(egress_image_verify=lambda client, r: eimg, allow_sticky=True)
    ctx.req = rig.request()
    C.check("no enforcement image outside controlled-egress", RUN._verify_egress_image(ctx, wimg), None)
    ctx.req = req
    ctx.env = RUN.Env(egress_image_verify=lambda client, r: eimg, allow_sticky=True, catalogue_dir=rig.state, catalogue_owners=(EUID, 0))
    C.check("no catalogue in the node configuration directory -> egress_catalogue_missing", reason_of(RUN._egress_resolve(ctx, req)), ("network_policy_unsupported", "egress_catalogue_missing"))
    fd = os.open(os.path.join(rig.state, EG.CATALOGUE_FILE), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, json.dumps({"schema": EG.CATALOGUE_SCHEMA, "profiles": {"anthropic": {"destinations": [{"host": "api.anthropic.com", "class": "model_provider"}]}}}).encode())
    os.close(fd)
    snap = RUN._egress_resolve(ctx, req)()
    C.check("the snapshot: the catalogue's hosts, bound to this run, attempt and runtime", (snap.hosts, snap.run_id, snap.attempt_id, snap.runtime_id),
            (("api.anthropic.com",), req.run_id, req.attempt_id, req.runtime_id))
    C.check("an unknown profile -> egress_profile_unknown", reason_of(RUN._egress_resolve(ctx, rig.request(network_policy="controlled-egress", egress_profile="other",
                                                                                                            egress_image={"image_id": rig.image}))),
            ("network_policy_unsupported", "egress_profile_unknown"))
    os.chmod(os.path.join(rig.state, EG.CATALOGUE_FILE), 0o666)
    C.check("a catalogue others can write is refused (fs checks as node.json)", reason_of(RUN._egress_resolve(ctx, req))[0], "fs_unsafe_path")
    rig.close()


# ═══ X (continued). controlled-egress through a REAL controller process on the kernel-model fake (WF-008C I11, I12) ═══════════════
EG_AUTH = {"authorized_by": "operator", "scope": "wf008c run-level tests", "time": "2026-12-12T00:00:00Z"}


def egress_rig(hosts=("api.anthropic.com",)):
    """A Rig on the kernel-model fake, a protected catalogue with profile `anthropic`, and a distinct enforcement image."""
    fake = XFake(os.path.join(SOCKDIR, uniq("x")), daemon_id=uniq("daemon-")).start()
    FAKES.append(fake)
    rig = Rig(fake=fake)
    rig.eimg = rig.fake.add_image()
    write_catalogue(rig, hosts)
    return rig


def write_catalogue(rig, hosts):
    from forgeworker import egress as EG
    path = os.path.join(rig.state, EG.CATALOGUE_FILE)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, json.dumps({"schema": EG.CATALOGUE_SCHEMA, "profiles": {"anthropic": {"destinations": [
        {"host": h, "class": "model_provider"} for h in hosts]}}}).encode())
    os.close(fd)
    os.replace(tmp, path)


def egress_request(rig, **kw):
    return rig.request(network_policy="controlled-egress", egress_profile="anthropic", egress_image={"image_id": rig.eimg}, authorization=EG_AUTH, **kw)


def plane_left(rig):
    """What of the enforcement plane (sandbox, relay, forwarder, socket volume, bridge) the daemon still holds."""
    f = rig.fake
    cs = sorted(KM.cmode(c["Config"]) or c["Name"] for c in f.containers.values() if not c["Name"].startswith("/wf-canary") and KM.cmode(c["Config"]) in ("sandbox", "relay", "forward"))
    return {"containers": cs, "egress_volumes": sorted(v for v, x in f.volumes.items() if (x.get("Labels") or {}).get("wf.kind") == "egv"),
            "networks": sorted(f.networks)}


def ledger_request(rig):
    return CN.CancelLedger(os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"]), allow_sticky=True).requested()


@case("X4 I11 outcome: a lost enforcement plane is a cancelled attempt that is NEVER ok, distinct from completion, an operator cancel and a harness failure")
def _():
    from forgeworker import egress as EG
    # (a) intact plane, the worker exits 0: completed, ok, the snapshot and the enforcement image identity in the evidence
    rig = egress_rig()
    rig.fake.worker_code = 0
    rc, res = rig.run_child(egress_request(rig))
    eg = (res.get("negotiated") or {}).get("egress") or {}
    C.check("(a) intact: completed, ok, no error, nothing blocks, nothing left", (res["status"], res["ok"], res.get("error"), res["blocking"], rig.empty()),
            ("completed", True, None, [], {}))
    C.check("(a) the evidence binds the snapshot and the enforcement image (its Id and the library-pinned Dockerfile)",
            (eg.get("hosts"), (eg.get("enforcement_image") or {}).get("image_id"), (eg.get("enforcement_image") or {}).get("dockerfile_sha256"),
             len(eg.get("binding_digest") or "")), (["api.anthropic.com"], rig.eimg, EG.ENFORCEMENT_IMAGE["dockerfile_sha256"], 64))
    C.check("(a) the relay and forwarder ran the verified enforcement image, never the worker image",
            sorted({img for mode, img in rig.fake.created if mode in ("relay", "forward")}), [rig.eimg])
    rig.close()

    # (b) the relay dies while the worker runs: the controller cancels; the attempt is cancelled, NOT ok, error egress_enforcement_lost
    rig = egress_rig()
    p, resf = rig.spawn(egress_request(rig, grace_s=0.2), slice=0.1)
    rig.wait_worker_running()
    rig.fake.stop_relay()
    C.check("(b) the controller finishes", p.wait(120), 0)
    res = json.load(open(resf))
    err = res.get("error") or {}
    C.check("(b) cancelled, not ok, error egress_enforcement_lost naming the lost relay", (res["status"], res["ok"], err.get("code"), (err.get("detail") or {}).get("lost"),
                                                                                         (err.get("detail") or {}).get("by")),
            ("cancelled", False, "egress_enforcement_lost", ["relay"], "egress-health"))
    C.check("(b) termination verified; the durable cancel ledger names the loss", (res["cancel"]["verified"], (ledger_request(rig) or {}).get("reason"),
                                                                                   (ledger_request(rig) or {}).get("by")), (True, "egress_enforcement_lost", "egress-health"))
    C.check("(b) cleanup complete: nothing blocks, nothing of the attempt (plane included) is left", (res["cleanup"]["complete"], res["blocking"], rig.empty()), (True, [], {}))
    C.check("(b) no retry: one controller registration, one attempt", (len([e for e in rig.journal() if e.get("ev") == "ctl.registered"]),
                                                                        len({r["attempt_id"] for r in rig.obligations()})), (1, 1))
    rig.close()

    # (c) the plane is lost inside the slice in which the worker exits 0: still never reported as a successful execution
    rig = egress_rig()
    rig.fake.loss_on_wait = 0
    rc, res = rig.run_child(egress_request(rig, grace_s=0.2), slice=0.1)
    err = res.get("error") or {}
    C.check("(c) lost at exit: the exit is recorded, but cancelled, not ok, egress_enforcement_lost", ((res.get("exit") or {}).get("exit_code"), res["status"], res["ok"],
                                                                                                    err.get("code")), (0, "cancelled", False, "egress_enforcement_lost"))
    C.check("(c) cleanup complete, nothing left", (res["cleanup"]["complete"], res["blocking"], rig.empty()), (True, [], {}))
    rig.close()

    # (d) an operator cancel stays an operator cancel (the existing WF-008A outcome, unchanged)
    rig = egress_rig()
    p, resf = rig.spawn(egress_request(rig, grace_s=0.2), slice=0.1)
    rig.wait_worker_running()
    RUN.request_cancel(rig.state, rig.runs, rig.k["run_id"], rig.k["attempt_id"], by="operator", reason="user asked", env=RUN.Env(allow_sticky=True))
    C.check("(d) the controller finishes", p.wait(120), 0)
    res = json.load(open(resf))
    C.check("(d) operator cancel: cancelled, ok, no error, the ledger names the operator", (res["status"], res["ok"], res.get("error"), (ledger_request(rig) or {}).get("by")),
            ("cancelled", True, None, "operator"))
    rig.close()

    # (e) the operator cancel came FIRST and the plane is then lost: the first request stands, it is not re-labelled
    rig = egress_rig()
    rig.fake.script("POST", r"/containers/[0-9a-f]+/kill", FD.status(204), times=1)       # the worker ignores the TERM: the relay can die meanwhile
    p, resf = rig.spawn(egress_request(rig, grace_s=2.0), slice=0.1)
    rig.wait_worker_running()
    RUN.request_cancel(rig.state, rig.runs, rig.k["run_id"], rig.k["attempt_id"], by="operator", reason="user asked", env=RUN.Env(allow_sticky=True))
    rig.fake.stop_relay()
    p.wait(120)
    res = json.load(open(resf))
    C.check("(e) operator first: the ledger keeps the operator's request", ((ledger_request(rig) or {}).get("by"), res["status"]), ("operator", "cancelled"))
    err = res.get("error") or {}
    prog = CN.CancelLedger(os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"]), allow_sticky=True).progress() or {}
    C.check("(e) I11a: the later loss is NOT hidden - never ok, error egress_enforcement_lost naming the operator's first request",
            (res["ok"], err.get("code"), ((err.get("detail") or {}).get("first_request") or {}).get("by"), "relay" in ((err.get("detail") or {}).get("lost") or [])),
            (False, "egress_enforcement_lost", "operator", True))
    C.check("(e) I11a: the loss is durable in the ledger's progress, next to the first request", "relay" in (prog.get("egress_lost") or []), True)
    rig.close()

    # (f) an ordinary harness failure (exit 3) with the plane intact: completed with the exit code, no egress error
    rig = egress_rig()
    rig.fake.worker_code = 3
    rc, res = rig.run_child(egress_request(rig))
    C.check("(f) harness failure: completed, the exit code 3, no egress_enforcement_lost", (res["status"], (res.get("exit") or {}).get("exit_code"), res.get("error")),
            ("completed", 3, None))
    rig.close()


@case("X5 I12 crash recovery: the controller dies with the relay running; nothing is assumed dead, authorization is not widened, the task is not reassigned, reconcile removes the plane")
def _():
    for point, kill in (("after_launch", True), ("after_launch", False), ("before_wait", True)):
        rig = egress_rig()
        foreign = rig.fake.seed_canary(name="somebody-elses-relay", labels={"app": "theirs"})
        rc, res = rig.run_child(egress_request(rig), crash_at=point, kill=kill)
        tag = "%s%s" % (point, " (SIGKILL)" if kill else "")
        C.check("%s: the controller died (no result)" % tag, (rc, res), (-signal.SIGKILL if kill else 77, None))
        running = {m: [c["State"]["Running"] for c in rig.fake.plane(m)] for m in ("relay", "forward", "sandbox")}
        C.check("  the crash proved nothing: relay, forwarder and pod sandbox are still running", running, {"relay": [True], "forward": [True], "sandbox": [True]})
        relay_cfg = rig.fake.plane("relay")[0]["Config"]
        before = json.loads(relay_cfg["Cmd"][7])
        rows = {(r["kind"], r["role"]): r["state"] for r in rig.blocking()}
        plane = {k: rows.get(k) for k in (("container", "egr"), ("container", "fwd"), ("container", "sandbox"), ("container", "worker"),
                                          ("volume", "egv"), ("network", "pod"))}
        C.check("  every plane resource is an open obligation, HELD by identity (one nonce per container: never ambiguous)",
                plane, {k: "held" for k in plane})
        write_catalogue(rig, ("api.anthropic.com", "evil.example.com"))       # the catalogue grows after the crash
        creates = len([r for r in rig.fake.seen("POST") if r["path"].endswith("/containers/create")])
        rig.world.clock.advance(100000)
        try:
            rig.store.claim(request_id=uniq("re"), task_id=rig.k["task_id"], holder="w2", duration_s=600)
            claimed = "claimed"
        except Exception as e:  # noqa: BLE001
            claimed = getattr(e, "code", type(e).__name__)
        C.check("  no reassignment while the attempt is unreconciled (a second owner is refused)", claimed != "claimed", True)
        C.check("  the running relay's authorization is the bound snapshot, unchanged by the catalogue", (before["hosts"], before["binding_digest"] == (
            relay_cfg.get("Labels") or {}).get("wf.egress.binding")), (["api.anthropic.com"], True))
        rep = rig.reconcile(advance=0)
        C.check("  reconcile converged: complete, nothing blocks", (rep["complete"], rig.blocking()), (True, []))
        C.check("  reconcile created nothing (no new relay, no widened plane)", len([r for r in rig.fake.seen("POST") if r["path"].endswith("/containers/create")]), creates)
        left = rig.empty()
        left.get("containers", {}).pop(foreign, None)
        C.check("  no unmanaged egress resource and nothing of the attempt is left", ({k: v for k, v in left.items() if k != "containers" or v}, plane_left(rig)),
                ({}, {"containers": [], "egress_volumes": [], "networks": []}))
        C.check("  the foreign container was never touched", (foreign in rig.fake.containers, [r for r in rig.fake.seen("DELETE") if foreign in r["path"]]), (True, []))
        rig.close()


@case("X5b I12a run-local crash recovery (WF-008A pods): the controller dies after launch; every pod container has its OWN nonce, is held, and reconcile removes the pod")
def _():
    for point, kill in (("after_launch", True), ("before_wait", False)):
        fake = XFake(os.path.join(SOCKDIR, uniq("x")), daemon_id=uniq("daemon-")).start()
        FAKES.append(fake)
        rig = Rig(fake=fake)
        foreign = rig.fake.seed_canary(name="somebody-elses-pod", labels={"app": "theirs"})
        rc, res = rig.run_child(rig.request(network_policy="run-local"), crash_at=point, kill=kill)
        tag = "%s%s" % (point, " (SIGKILL)" if kill else "")
        C.check("run-local %s: the controller died (no result)" % tag, (rc, res), (-signal.SIGKILL if kill else 77, None))
        ours = [c for c in rig.fake.containers.values() if c["Id"] != foreign and not c["Name"].startswith("/wf-canary")]
        nonces = [(c.get("Config", {}).get("Labels") or {}).get("wf.nonce") for c in ours]
        C.check("run-local %s: a sandbox and a worker, still running (the crash proved nothing)" % tag,
                (len(ours) >= 2, all(c["State"]["Running"] for c in ours)), (True, True))
        C.check("run-local %s: one nonce per container (the shared-nonce defect stays fixed)" % tag,
                (None in nonces, len(set(nonces)) == len(nonces)), (False, True))
        C.check("run-local %s: every pod resource is HELD by identity (never ambiguous)" % tag,
                sorted({r["state"] for r in rig.blocking()}), ["held"])
        rep = rig.reconcile(advance=100000)
        C.check("run-local %s: reconcile converged, nothing blocks" % tag, (rep["complete"], rig.blocking()), (True, []))
        left = rig.empty()
        left.get("containers", {}).pop(foreign, None)
        C.check("run-local %s: nothing of the attempt is left" % tag, {k: v for k, v in left.items() if v}, {})
        C.check("run-local %s: the foreign container was never touched" % tag, foreign in rig.fake.containers, True)
        rig.close()


@case("X6 the enforcement image is verified against the LIBRARY pin: a request cannot redefine it (its `definition` is ignored); the verified Id is the one run")
def _():
    from forgeworker import egress as EG
    rig = Rig()
    repo = T.repo_root()
    pin = EG.ENFORCEMENT_IMAGE
    claude = IM.load_definition(os.path.join(repo, "adapters", "worker-image-claude", "definition.json"))
    os.makedirs(os.path.join(rig.state, "images"), mode=0o700, exist_ok=True)

    def provisioned(dockerfile_sha256, base_image_digest, packages, user):
        prov = {"dockerfile_sha256": dockerfile_sha256, "base_image_digest": base_image_digest, "packages": packages,
                "build_time": "2026-12-12T00:00:00Z", "builder_node_id": "node-t"}
        iid = rig.fake.add_image(**{"Config": {"User": user, "Env": ["PATH=/usr/bin"], "Volumes": None, "Labels": IM.labels_for(prov)}})
        fd = os.open(IM.provenance_path(rig.state, iid), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, json.dumps(dict(prov, image_id=iid)).encode())
        os.close(fd)
        return iid
    eid = provisioned(pin["dockerfile_sha256"], pin["base_image_digest"], ["ca-certificates=20250419+deb13u1"], "10002:10002")
    # the harness definition's base is the published worker's pin (null until it is published): a synthetic one stands in
    cid = provisioned(claude.dockerfile_sha256, claude.base_image_digest or "sha256:" + "c" * 64,
                      ["%s=1" % p for p in claude.packages], "10001:10001")
    client = type("Cl", (), {"image_inspect": lambda self, iid, deadline=None: json.loads(json.dumps(rig.fake.images[iid]))})()
    wimg = IM.VerifiedImage(image_id=rig.image, user="10001:10001", volumes=(), provenance={})
    claude_def = os.path.join(repo, "adapters", "worker-image-claude", "definition.json")

    def verify(image_id, definition):
        ctx = type("Ctx", (), {})()
        ctx.req = rig.request(network_policy="controlled-egress", egress_profile="anthropic", authorization=EG_AUTH,
                              egress_image={"image_id": image_id, "definition": definition, "platform": ["linux", "arm64"]})
        ctx.fence = type("Fe", (), {"client": client})()
        ctx.env = RUN.Env(allow_sticky=True)
        return ctx
    got = RUN._verify_egress_image(verify(eid, claude_def), wimg)
    C.check("the pinned build verifies even when the request names another definition (ignored), and the verified Id is the requested build",
            (got.image_id, got.provenance["dockerfile_sha256"]), (eid, pin["dockerfile_sha256"]))
    C.check("a provisioned harness image whose request names ITS OWN definition is refused (the pin decides): image_unverified/definition_mismatch",
            reason_of(lambda: RUN._verify_egress_image(verify(cid, claude_def), wimg)), ("image_unverified", "definition_mismatch"))
    rig.close()


# ═══ K. the host backend end to end (T13a; plan §3, §7.2, §8.4, §8.10; AC-7.2, AC-2.5, AC-9.1, AC-1.4) ═══════════════════════
HOST_SRC = r"""
import os, subprocess, sys
mode = sys.argv[1]
if mode == "plain":
    print("hello from the host worker")
    sys.exit(0)
if mode == "env":
    print("token=" + os.environ["API_TOKEN"])
    sys.exit(0)
if mode == "obligation":
    import sqlite3
    c = sqlite3.connect("file:%s?mode=ro" % sys.argv[2], uri=True)
    print("OBLIGATIONS", sorted(r[0] for r in c.execute("SELECT state FROM resource_obligations WHERE kind = 'host_process_group'")))
    sys.exit(0)
ready, go, hold, pidf = sys.argv[2:6]
if mode in ("escape", "hold_escape"):
    child = subprocess.Popen([sys.executable, "-c", "import sys;open(sys.argv[1]).read()", hold], start_new_session=True)
    open(pidf, "w").write(str(child.pid))
open(ready, "w").write("ready")
open(go).read()                        # blocks until released (escape) or until the controller kills this worker (hold, hold_escape)
sys.exit(0)
"""


class HostRig(Rig):
    """A `Rig` whose attempt runs on the host backend: a real worker process, FIFOs for every synchronization (a blocking open, never a timer)."""

    def __init__(self, sim=False, **kw):
        super().__init__(**kw)
        self.sim = sim
        self.sync = os.path.join(self.dir, "sync")
        os.makedirs(self.sync, mode=0o700)
        self.paths = {n: os.path.join(self.sync, n) for n in ("ready", "go", "hold", "pid", "ran")}
        for n in ("go", "hold"):
            os.mkfifo(self.paths[n], 0o600)

    def host_request(self, mode="plain", **kw):
        args = [mode]
        if mode == "obligation":
            args.append(self.store.location.path)
        elif mode != "plain":
            args += [self.paths[n] for n in ("ready", "go", "hold", "pid")]
        spec = self.spec(argv=[sys.executable, "-c", HOST_SRC] + args, timeout_s=120)
        spec.update(kw.pop("spec", {}))
        d = dict(backend="host", network_policy="unrestricted", trusted_host=True, authorization=WHO, spec=spec, runtime_id=None, image=None)   # a host run carries no runtime and no image
        d.update(kw)
        return self.request(**d)

    def release_hold(self):
        """Let the escaped child (blocked on `hold`) finish: open its FIFO for writing and close it (the reader sees EOF)."""
        fd = os.open(self.paths["hold"], os.O_WRONLY)
        os.close(fd)

    def child_pid(self):
        with open(self.paths["pid"]) as f:
            return int(f.read())

    def wait_ready(self):
        """Block until the worker says it runs (and has started its child): a blocking read of a file the worker creates after the FIFO handshake."""
        import time
        end = time.monotonic() + 60
        ev = threading.Event()
        while not os.path.exists(self.paths["ready"]):
            if time.monotonic() > end:
                raise TimeoutError("the worker never reported ready")
            ev.wait(0.01)

    def host_rows(self):
        return [r for r in self.obligations() if r["kind"] == "host_process_group"]

    def reconcile_host(self, **kw):
        return self.reconcile(**(SIM if self.sim else {}), **kw)

    def close(self):
        for n in ("pid",):
            try:
                os.kill(self.child_pid(), signal.SIGKILL)
            except (OSError, ValueError):
                pass
        super().close()


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_gone(pid, limit=30.0):
    import time
    end, ev = time.monotonic() + limit, threading.Event()
    while alive(pid):
        if time.monotonic() > end:
            return False
        ev.wait(0.01)
    return True


def settles(sim):
    """Whether this platform (or the simulation) can prove a host group gone: Linux, or the Linux semantics simulated through `ps`."""
    return LINUX_REAL or sim


@case("K1 a host run completes through run.py: the obligation exists before the worker runs, the exit is reported, the output is captured; released ONLY where the group is proven gone")
def _():
    for sim in MODES:
        rig = HostRig(sim=sim == "sim")
        rc, res = rig.run_child(rig.host_request("obligation"), sim=rig.sim)
        out = open(os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"], "output.log"), "rb").read().decode()
        C.check("[%s] the worker (a real process) saw its own obligation in the store, state open or held, before it ran its first line" % sim, re.search(r"OBLIGATIONS \['(open|held)'\]", out) is not None, True)
        rows = rig.host_rows()
        C.check("[%s] exactly one host_process_group obligation, role worker, identity recorded as boot/pid/start" % sim, ([(r["role"], bool(re.fullmatch(r"hpg1/[^/]+/\d+/[^/]+", r["object_id"] or ""))) for r in rows]), [("worker", True)])
        want = "released" if settles(rig.sim) else "unknown"
        C.check("[%s] the obligation is %s (released only on a verified-gone group)" % (sim, want), (rows[0]["state"], res["exit"]["exit_code"]), (want, 0))
        C.check("[%s] result: %s" % (sim, "completed, ok, nothing blocks" if want == "released" else "termination_unverified, blocking"), (res["ok"], res["status"], bool(res["blocking"])),
                (True, "completed", False) if want == "released" else (False, "termination_unverified", True))
        C.check("[%s] no Docker object was created for a host run (no worker container, no volume, no probe)" % sim, rig.empty(), {})
        rig.close()


@case("K2 a run completing while an escaped child (own session) lives: unknown and blocking, never released; once the child is gone the verifier releases")
def _():
    for sim in MODES:
        rig = HostRig(sim=sim == "sim")
        rc, res = rig.run_child(rig.host_request("escape"), sim=rig.sim, release={"ready": rig.paths["ready"], "go": rig.paths["go"]}, slice=0.05)
        child = rig.child_pid()
        C.check("[%s] the worker exited 0 and its child lives" % sim, (res["exit"]["exit_code"], alive(child)), (0, True))
        rows = rig.host_rows()
        C.check("[%s] unknown (the recorded child survives), the run reports it and blocks" % sim, (rows[0]["state"], res["status"], res["ok"], res["blocking"] == [rows[0]["obligation_id"]]),
                ("unknown", "termination_unverified", False, True))
        rep = rig.reconcile_host()
        C.check("[%s] the verifier cannot release it either while the child lives" % sim, (rig.host_rows()[0]["state"], rep["complete"], alive(child)), ("unknown", False, True))
        os.kill(child, signal.SIGKILL)
        C.true("the child is reaped", wait_gone(child))
        rep = rig.reconcile_host()
        want = "released" if settles(rig.sim) else "unknown"
        C.check("[%s] the child gone: %s" % (sim, want), (rig.host_rows()[0]["state"], rep["complete"]), (want, want == "released"))
        rig.close()


@case("K3 cancellation (plan §8.4): TERM, KILL of the verified leader group, (pid, start time) pairs re-checked: an escaped child keeps it unknown; no escape = verified where the group is provable")
def _():
    for sim in MODES:
        for escape in (False, True):
            rig = HostRig(sim=sim == "sim")
            p, resf = rig.spawn(rig.host_request("hold_escape" if escape else "hold", grace_s=0.2), sim=rig.sim, slice=0.05)
            rig.wait_ready()
            RUN.request_cancel(rig.state, rig.runs, rig.k["run_id"], rig.k["attempt_id"], by="operator", reason="stop", env=RUN.Env(allow_sticky=True))
            C.check("[%s/escape=%s] the controller finishes" % (sim, escape), p.wait(120), 0)
            res = json.load(open(resf))
            led = CN.CancelLedger(os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"]), allow_sticky=True)
            row = rig.host_rows()[0]
            tree = led.tree()
            C.check("[%s/escape=%s] the tree record names the obligation and holds the leader and the pairs" % (sim, escape), (tree["name"], tree["leader"]["pid"], len(tree["pairs"]) >= 1), (row["name"], tree["leader"]["pid"], True))
            if escape:
                child = rig.child_pid()
                C.check("[%s/escape] the child is a recorded pair and survives the group kill" % sim, ([pp for pp in tree["pairs"] if pp[0] == child] != [] or not settles(rig.sim), alive(child)), (True, True))
                if settles(rig.sim):
                    C.check("[%s/escape] unverified: survivors named, obligation unknown, blocking" % sim, (res["status"], res["ok"], [x["pid"] for x in res["cancel"]["survivors"]], row["state"], bool(res["blocking"])),
                            ("termination_unverified", False, [child], "unknown", True))
                else:
                    C.check("[real/escape] macOS cannot see the child: the remainder is unverified: unknown, blocking", (res["status"], row["state"]), ("termination_unverified", "unknown"))
            elif settles(rig.sim):
                C.check("[%s] verified: cancelled, ok, released, nothing blocks" % sim, (res["status"], res["ok"], res["cancel"]["verified"], row["state"], res["blocking"]), ("cancelled", True, True, "released", []))
            else:
                C.check("[real] macOS: the signal was verified but the remainder is not: unverified, unknown, blocks release", (res["status"], res["cancel"]["verified"], row["state"], bool(res["blocking"])),
                        ("termination_unverified", False, "unknown", True))
            C.check("[%s/escape=%s] the leader is dead in every case (a verified group kill)" % (sim, escape), alive(tree["leader"]["pid"]), False)
            rig.close()


@case("K4 the controller dies at named points (a real process): reconcile_attempt converges - the worker group is killed and verified, released only where provable; nothing runs afterwards")
def _():
    for sim in MODES:
        for point, kill in (("after_negotiate", False), ("before_launch", False), ("after_launch", False), ("after_launch", True), ("before_wait", False), ("after_exit", False)):
            rig = HostRig(sim=sim == "sim")
            mode = "plain" if point == "after_exit" else "hold"
            rc, res = rig.run_child(rig.host_request(mode), sim=rig.sim, crash_at=point, kill=kill)
            C.check("[%s] %s%s: the controller died there" % (sim, point, " (SIGKILL)" if kill else ""), (rc, res), (-signal.SIGKILL if kill else 77, None))
            rows = rig.host_rows()
            rep = rig.reconcile_host()
            rows = rig.host_rows()
            if not rows:
                C.check("[%s] %s: no obligation was ever opened: nothing to settle, nothing blocks" % (sim, point), (rep["complete"], rig.blocking()), (True, []))
            else:
                want = "released" if settles(rig.sim) else "unknown"
                C.check("[%s] %s: converged to %s" % (sim, point, want), (rows[0]["state"], rep["complete"]), (want, want == "released"))
                tree = CN.CancelLedger(os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"]), allow_sticky=True).tree()
                C.check("[%s] %s: the recorded leader is dead" % (sim, point), (tree is not None and alive(tree["leader"]["pid"])), False)
            rig.close()


@case("K6 a host worker's grant travels as an environment value only: it is redacted from the captured output and is in no store row, journal line or result; its exposure is recorded against the worker obligation")
def _():
    rig = HostRig()
    secret = "synthetic-host-credential-%s" % uniq("v")
    req = rig.host_request("env", spec={"required_credential_names": ["API_TOKEN"], "stdin_protocol": "bootstrap"}, grants=["API_TOKEN=env:SRC_TOKEN"],
                           grant_notes={"API_TOKEN": {"declared_lifetime": "static", "declared_revocation": "manual", "scope_note": "synthetic test credential"}})
    rc, res = rig.run_child(req, environ={"SRC_TOKEN": secret}, sim=False)
    C.check("the worker ran and exited 0", (res["exit"]["exit_code"], res["error"]["code"] if res["status"] != "completed" else None), (0, "termination_unverified") if not settles(False) else (0, None))
    out = open(os.path.join(rig.runs, req.run_id, req.attempt_id, "output.log"), "rb").read().decode("utf-8", "replace")
    C.check("the worker saw the value (it printed it); the captured output has the mark, not the value", (secret in out, "token=[REDACTED:API_TOKEN]" in out), (False, True))
    blobs = {"journal": open(os.path.join(rig.runs, req.run_id, req.attempt_id, "ops.journal")).read(), "result": json.dumps(res),
             "store": json.dumps([dict(r) for r in rig.obligations()], default=str) + "".join(str(r) for r in FT.raw_conn(rig.store).execute("SELECT data FROM journal").fetchall()),
             "tree": open(os.path.join(rig.runs, req.run_id, req.attempt_id, "cancel", "tree.json")).read()}
    C.check("the value is in none of the control plane's records", [k for k, v in blobs.items() if secret in v], [])
    ex = FT.raw_conn(rig.store).execute("SELECT grant_name, worker_obligation_id FROM credential_exposures").fetchall()
    C.check("one exposure record, bound to the host worker obligation", [(r[0], r[1]) for r in ex], [("API_TOKEN", rig.host_rows()[0]["obligation_id"])])
    rig.close()


@case("K5 refusals happen before anything is created or launched: no handoff on the host, a Docker network policy, a missing authorization - no obligation, no process")
def _():
    rig = HostRig()
    for why, kw, code in (("outputs required (the host has no handoff)", {"required": ["reports/qe.md"]}, "host_handoff_unsupported"),
                          ("declared artifacts (the host has no handoff)", {"spec": {"expected_artifacts": ["reports/qe.md"]}}, "host_handoff_unsupported"),
                          ("network policy none is a container policy", {"network_policy": "none"}, "network_policy_unsupported"),
                          ("`unrestricted` without the authorization record", {"authorization": None}, "unrestricted_not_authorized"),
                          ("trusted_host false", {"trusted_host": False}, "host_not_trusted")):
        rc, res = rig.run_child(rig.host_request("plain", **kw))
        got = (res["error"]["code"], res["error"]["detail"].get("reason") if res["error"]["code"] == "capability_unavailable" else None)
        C.check("%s: refused (%s), no host obligation, nothing launched" % (why, code), (res["error"]["code"] == code or got[1] == code, rig.host_rows(), res["status"] in ("failed", "refused")), (True, [], True))
    rig.close()


HOST_ID = ("host:local", "host:none", "host:")      # `backends.host.HOST_IDENTITY`: what the store's NOT NULL runtime columns hold for a host attempt


def no_runtime_state(rig):
    """The node of a Docker-less rig holds no runtime ledger at all (nothing was ever registered, nothing was created by a run)."""
    return not os.path.lexists(os.path.join(rig.state, "runtimes"))


@case("K7 a host run needs no Docker: a trusted-development node with NO registered runtime and NO daemon runs, binds, settles and reconciles (plan §4 'host: n/a', spec 'Docker is not mandatory for trusted modes')")
def _():
    for sim in MODES:
        rig = HostRig(sim=sim == "sim", docker=False)
        rc, res = rig.run_child(rig.host_request("obligation"), sim=rig.sim)
        want = "released" if settles(rig.sim) else "unknown"
        C.check("[%s] the run reached the worker and reported its exit (no refusal for a missing runtime)" % sim, (res["status"] in ("completed", "termination_unverified"), res["exit"]["exit_code"]), (True, 0))
        b = OB.inspect_attempt(rig.store, rig.k["run_id"], rig.k["attempt_id"])["binding"]
        C.check("[%s] the attempt is bound to the node binding, with the host marker where a container attempt records its runtime" % sim, (b["runtime_id"], b["profile"]), (HOST_ID[0], "trusted_development"))
        rows = rig.host_rows()
        C.check("[%s] one host_process_group obligation carrying the host marker, %s" % (sim, want), ([(r["runtime_id"], r["daemon_id"], r["endpoint"]) for r in rows], rows[0]["state"]), ([HOST_ID], want))
        C.check("[%s] nothing of a runtime exists on the node and no Docker object could have been touched" % sim, (no_runtime_state(rig), rig.empty()), (True, {}))
        rep = rig.reconcile_host()
        C.check("[%s] the verifier reconciles it with no runtime: complete only where the group is provable gone" % sim, (rep["complete"], rig.host_rows()[0]["state"]), (want == "released", want))
        rig.close()


@case("K8 cancellation and cleanup of a host attempt on a Docker-less node: the cancel request reaches the controller, the group is killed and verified, cleanup converges")
def _():
    for sim in MODES:
        rig = HostRig(sim=sim == "sim", docker=False)
        p, resf = rig.spawn(rig.host_request("hold", grace_s=0.2), sim=rig.sim, slice=0.05)
        rig.wait_ready()
        r = RUN.request_cancel(rig.state, rig.runs, rig.k["run_id"], rig.k["attempt_id"], by="operator", reason="stop", env=RUN.Env(allow_sticky=True, layers=Layers(), accounts=Accts(), console=Console(), euid=EUID))
        C.check("[%s] the request is recorded and the controller is alive" % sim, (r["state"] is not None, r["controller_alive"]), (True, True))
        C.check("[%s] the controller finishes" % sim, p.wait(120), 0)
        res = json.load(open(resf))
        want = "released" if settles(rig.sim) else "unknown"
        C.check("[%s] cancelled through the verified group kill; %s" % (sim, want), (res["cancel"]["stages"] != [], rig.host_rows()[0]["state"]), (True, want))
        rc, cres = rig.run_child(rig.host_request("plain"), mode="cleanup", sim=rig.sim)
        C.check("[%s] cleanup of the attempt opens no runtime and is %s" % (sim, "complete" if want == "released" else "incomplete: the group still blocks"), (cres["status"], cres["ok"], no_runtime_state(rig)),
                ("completed", True, True) if want == "released" else ("cleanup_incomplete", False, True))
        rig.close()


@case("K9 a host controller that dies is reconciled with no runtime registered: sealed under the ops lock, the group verified, the store's seal recorded (AC-7.2, plan §8.10)")
def _():
    for sim in MODES:
        for point, kill in (("after_launch", True), ("before_wait", False)):
            rig = HostRig(sim=sim == "sim", docker=False)
            rc, res = rig.run_child(rig.host_request("hold"), sim=rig.sim, crash_at=point, kill=kill)
            rep = rig.reconcile_host()
            want = "released" if settles(rig.sim) else "unknown"
            C.check("[%s] %s: sealed (one seal id, in the store), the group %s" % (sim, point, want), (rep["seal_id"] is not None, OB.inspect_attempt(rig.store, rig.k["run_id"], rig.k["attempt_id"])["seal"]["seal_id"] == rep["seal_id"], rig.host_rows()[0]["state"]),
                    (True, True, want))
            rig.close()


@case("K10 a host request carries no runtime and no image; a container request must carry both (the request names the backend's world, never a Docker option for the host)")
def _():
    rig = HostRig(docker=False)
    host = rig.host_request("plain").to_data()
    C.check("a host request with neither is valid and round-trips", RUN.RunRequest.from_data(host).to_data(), host)
    for field, value in (("runtime_id", "rt-1"), ("image", {"image_id": "sha256:" + "a" * 64})):
        bad = dict(host, **{field: value})
        e = None
        try:
            RUN.RunRequest.from_data(bad)
        except ValueError as ex:
            e = str(ex)
        C.check("a host request naming %s is refused" % field, e is not None and "host" in e, True)
    rig2 = Rig()
    cont = rig2.request().to_data()
    for field in ("runtime_id", "image"):
        bad = dict(cont)
        bad.pop(field)
        e = None
        try:
            RUN.RunRequest.from_data(bad)
        except ValueError as ex:
            e = str(ex)
        C.check("a container request without %s is refused" % field, e is not None and field in e, True)
    rig.close()
    rig2.close()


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
