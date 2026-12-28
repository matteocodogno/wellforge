#!/usr/bin/env python3
"""forgenode service (WF-008B T6): the service entrypoint of plan §6 - exits, status file, bounded runtime wait, target
`none` (AC-4, AC-6, AC-8, AC-10).

Every OS effect goes through `FakeSeams` (in-process): no log reopen onto the test's stdout, no real node or runtime unless a
case says so. The configuration, release.json, the status file and the credential hand-off pipe are REAL files and pipes in a
private staging root. One case wires the real WF-008A node record, runtime ledger and endpoint verification against the
fake Engine API server (fakedocker), one delivers a real SIGTERM. Covered: the refused passthrough, argv refusals, a closure
finding, missing credentials (macOS hand-off and Linux `$CREDENTIALS_DIRECTORY`), profile and identity mismatches, binding,
an unregistered runtime, lost continuity, the runtime timeout (75, failures counted across runs, reset on ready), ready ->
SIGTERM -> stopping, an internal error (70, no value, no traceback), the proof digest only when the proof slot is declared,
leak scans of the status file and log lines, the only environment variable read, and target `none` loading no recovery or
dispatch module.
Run: python3 wellforge-plugin/scripts/tests/forgenode-service.test.py
"""
import ast
import hashlib
import json
import os
import signal
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402
T.exercise_deferred_autonomous()   # A19: this suite exercises autonomous nodes and the deferred macOS paths on any host; the default refusal is pinned by its A19 cases

# Recorded BEFORE the service runs: none of these may be loaded by the service in target `none` (AC-8). (`forgeworker`'s
# package __init__ itself loads fence/quiesce/reconcile as modules; that they are never IMPORTED by service.py is the static
# check below, and that nothing mutates the daemon is the real-wiring case.)
FORBIDDEN_MODULES = ("forgerun", "forgeworker.run", "forgeworker.cleanup", "forgeworker.handoff", "forgeworker.workspace")
STATIC_FORBIDDEN = FORBIDDEN_MODULES + ("forgeworker.policy", "forgeworker.reconcile", "forgeworker.fence", "forgeworker.quiesce", "forgeworker.cancel")
PRELOADED = {m for m in sys.modules if m.split(".")[0] == "forgerun" or m in FORBIDDEN_MODULES}

from forgenode import config as CF  # noqa: E402
from forgenode import runtimeid as RI  # noqa: E402
from forgenode import doctor as DR  # noqa: E402
from forgenode import proof as P  # noqa: E402
from forgenode import secrets as S  # noqa: E402
from forgenode import service as SV  # noqa: E402
from forgenode.layout import EXIT_INTERNAL, EXIT_STOPPED, EXIT_TRANSIENT, Layout, staging_ids  # noqa: E402
from forgenode.layout import systemd_credential_id as CID  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402
from forgeworker.runtime import Continuity  # noqa: E402

C = T.Checker("forgenode-service")
_wd = threading.Timer(300, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

ROOT = T.make_tmp()
EUID = os.geteuid()
PYV, LIMAV = "3.13.18+20261208", "2.3.0"
SLOT = "ANTHROPIC_API_KEY"
VAL = "wf-synthetic-" + os.urandom(16).hex()
PROOF_VAL = P.synthetic_value()
_n = [0]


def uniq(p="w"):
    _n[0] += 1
    return "%s%d" % (p, _n[0])


class Recorder(dict):
    """An environment mapping that records every key looked up (and refuses iteration listing nothing)."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.seen = []

    def get(self, key, default=None):
        self.seen.append(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.seen.append(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        self.seen.append(key)
        return super().__contains__(key)


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeStop:
    """SIGTERM stand-in: `wait` advances the fake clock; it sets itself after `after` waits (None: never), and calls
    `on_wait` first (used to look at the status file while the target runs)."""

    def __init__(self, clock, after=None, on_wait=None):
        self.clock, self.after, self.on_wait = clock, after, on_wait
        self.waits, self.flag, self.installed, self.restored = 0, False, False, False

    def install(self):
        self.installed = True

    def restore(self):
        self.restored = True

    def is_set(self):
        return self.flag

    def wait(self, seconds):
        if self.on_wait:
            self.on_wait(self)
        self.waits += 1
        self.clock.t += seconds
        if self.after is not None and self.waits >= self.after:
            self.flag = True
        return self.flag


class FakeNode:
    def __init__(self, lay, cfg, **over):
        self.profile = over.get("profile", "autonomous_isolated")
        self.service_uid = over.get("service_uid", cfg["service"]["uid"])
        self.operator_uid = over.get("operator_uid", cfg["operator"]["uid"])
        self.interpreter = over.get("interpreter", lay.python(PYV))
        rts = over.get("runtimes", [{"runtime_id": "wellforge-node", "daemon_id": "d", "endpoint": "unix://" + cfg["runtime"]["socket"]}])
        self.record = {"runtimes": rts}


class FakeRuntime:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def cont(state="continuous", *reasons, epoch="canary-epoch-1"):
    """A continuity answer; a continuous one has a running epoch canary unless `epoch=None` (WF-008C §7.58)."""
    return Continuity(state, tuple(reasons), epoch=epoch if state == "continuous" else None,
                      epoch_changed=(epoch is None) if state == "continuous" else None)


class World:
    """A staging install: configuration, release.json, IPC, logs and state directories, and the fake seams."""

    def __init__(self, platform="darwin", slots=(SLOT,), wait_s=6, root=None):
        self.root = root or os.path.join(ROOT, uniq())
        os.makedirs(self.root, exist_ok=True)
        self.lay = lay = Layout(platform, root=self.root)
        self.cfg = T.sample_config(platform, credentials=[{"name": n, "purpose": "harness:test"} for n in slots])
        self.cfg["runtime"]["wait_s"] = wait_s
        for d, m in ((lay.etc_dir, 0o755), (lay.release_dir(self.cfg["release_id"]), 0o755), (lay.state_dir, 0o700),
                     (lay.ipc_dir, 0o750 if platform == "darwin" else 0o2750)):
            os.makedirs(d, exist_ok=True)
            os.chmod(d, m)
        if platform == "darwin":
            os.makedirs(lay.logs_dir, mode=0o700, exist_ok=True)
        self.write_config()
        self.write_release()

    def write_config(self):
        with open(self.lay.node_config, "wb") as f:
            f.write(CF.dumps(self.cfg))
        os.chmod(self.lay.node_config, 0o644)

    def write_release(self, **over):
        rec = {"schema": "wellforge-node-release/1", "platform": self.lay.platform, "python_version": PYV,
               "lima_version": LIMAV if self.lay.platform == "darwin" else None}
        rec.update(over)
        path = self.lay.release_dir(self.cfg["release_id"]) + "/release.json"
        with open(path, "w") as f:
            json.dump(rec, f)
        os.chmod(path, 0o644)

    def argv(self, *extra):
        return ["--config", self.lay.node_config] + list(extra)

    def status(self):
        with open(self.lay.status_file) as f:
            return json.load(f)

    def seams(self, **kw):
        return FakeSeams(self, **kw)


def payload_fd(values):
    r, w = os.pipe()
    os.write(w, S.encode_payload(values))
    os.close(w)
    return r


STORE_CLASSIC = {"reachable": True, "Driver": "overlay2", "DriverStatus": [["Backing Filesystem", "extfs"]],
                 "ServerVersion": "29.10.2"}
STORE_CONTAINERD = {"reachable": True, "Driver": "overlayfs", "DriverStatus": [["driver-type", "io.containerd.snapshotter.v1"]],
                    "ServerVersion": "29.10.2"}
STORE_DOWN = {"reachable": False, "error": "connect_failed"}


class FakeSeams(SV.RealSeams):
    def __init__(self, world, *, env=None, findings=(), node=None, node_error=None, invocation_error=None,
                 binding_error=None, probes=None, stop_after=1, on_wait=None, closure_error=None, reopen_error=None,
                 runtime_error=None, self_cred=None, runtime_id=None, target_fn=None, store=None, guard=None,
                 rotations=None):
        self.w = world
        self.rotations = list(rotations) if rotations is not None else None   # WF-008C §7.58: rotate_epoch results
        # WF-008C D1 amendment: what egressguard.read_status answers (None = proven); a list is consumed in order, last kept
        self.guard = guard
        # the runtime's /info as forgenode.imagestore.observe returns it; a list is consumed in order, its last entry kept
        self.store = store if store is not None else STORE_CLASSIC
        self.target_fn = target_fn
        svc = world.cfg["service"]
        self.self_cred = self_cred if self_cred is not None else {
            "name": "python3", "uids": [svc["uid"]] * 4, "gids": [svc["gid"]] * 4, "groups": [], "capprm": 0, "capeff": 0,
            "uid_map": [(0, 0, 4294967295)], "gid_map": [(0, 0, 4294967295)], "cgroup": "/system.slice/wellforge-node.service"}
        self.runtime_id = runtime_id if runtime_id is not None else {"ok": True, "processes": [], "bad": [], "missing": []}
        self.root = world.root
        self._platform = world.lay.platform
        self._environ = Recorder(env or {})
        self.clock = FakeClock()
        self.findings, self.closure_error, self.reopen_error = list(findings), closure_error, reopen_error
        self.node = node if node is not None else FakeNode(world.lay, world.cfg)
        self.node_error, self.invocation_error, self.binding_error = node_error, invocation_error, binding_error
        self.runtime_error = runtime_error
        self.probes = list(probes) if probes is not None else [cont()]
        self.stop = FakeStop(self.clock, stop_after, on_wait)
        self.calls, self.lines, self.probe_times = [], [], []
        self.runtime = FakeRuntime()

    platform = property(lambda self: self._platform)
    environ = property(lambda self: self._environ)
    getpid = staticmethod(lambda: 4242)
    wall = staticmethod(lambda: 1_800_000_000.0)

    def monotonic(self):
        return self.clock()

    def new_stop(self):
        return self.stop

    def self_credential(self):
        self.calls.append("self_credential")
        if isinstance(self.self_cred, BaseException):
            raise self.self_cred
        return self.self_cred

    def runtime_identity(self, uid, gid, user):
        self.calls.append(("runtime_identity", uid, gid, user))
        cur = self.runtime_id.pop(0) if isinstance(self.runtime_id, list) and len(self.runtime_id) > 1 else (
            self.runtime_id[0] if isinstance(self.runtime_id, list) else self.runtime_id)
        if isinstance(cur, BaseException):
            raise cur
        return cur

    def egress_guard(self, uid):
        self.calls.append(("egress_guard", uid))
        self.guard_times = getattr(self, "guard_times", []) + [self.stop.clock.t]
        cur = self.guard
        if isinstance(cur, list):
            cur = cur.pop(0) if len(cur) > 1 else cur[0]
        return cur

    def image_store(self, runtime):
        self.calls.append(("image_store", runtime is self.runtime))
        cur = self.store.pop(0) if isinstance(self.store, list) and len(self.store) > 1 else (
            self.store[0] if isinstance(self.store, list) else self.store)
        return dict(cur)

    def load_config(self, path):
        self.calls.append("load_config")
        return CF.load(path, owners=(0, EUID))

    def read_release(self, path):
        self.calls.append("read_release")
        return json.loads(CF.read_protected(path, owners=(0, EUID)).decode("utf-8"))

    def reopen_logs(self, logs_dir):
        self.calls.append(("reopen_logs", logs_dir))
        if self.reopen_error:
            raise self.reopen_error

    def closure(self, layout, release, paths, lima):
        self.calls.append(("closure", layout.python(release["python_version"]), tuple(sorted(paths)), bool(lima)))
        if self.closure_error:
            raise self.closure_error
        return self.findings

    def vault_from_fd(self, fd, names):
        self.calls.append("vault_fd")
        return S.Vault.from_fd(fd, names=names)

    def vault_from_directory(self, path, names):
        self.calls.append("vault_dir")
        return SV.RealSeams.vault_from_directory(path, names)      # the real seam (WF-008C: missing_ok)

    def load_node(self, state_dir):
        self.calls.append("load_node")
        if self.node_error:
            raise self.node_error
        return self.node

    def check_invocation(self, node):
        self.calls.append("check_invocation")
        if self.invocation_error:
            raise self.invocation_error

    def check_binding(self, node):
        self.calls.append("check_binding")
        if self.binding_error:
            raise self.binding_error

    def open_runtime(self, state_dir, runtime_id, data_root_reader):
        self.calls.append(("open_runtime", runtime_id))
        if self.runtime_error:
            raise self.runtime_error
        return self.runtime

    def probe_runtime(self, runtime):
        self.probe_times.append(self.clock())
        cur = self.probes.pop(0) if len(self.probes) > 1 else self.probes[0]
        if isinstance(cur, BaseException):
            raise cur
        return cur

    def rotate_epoch(self, runtime):
        """WF-008C §7.58: `rotations` is a list of results (an exception is raised); default: a new epoch id."""
        self.calls.append(("rotate_epoch", runtime is self.runtime))
        rot = self.rotations or ["canary-epoch-2"]
        cur = rot.pop(0) if len(rot) > 1 else rot[0]
        if isinstance(cur, BaseException):
            raise cur
        return cur

    def stderr(self, text):
        self.lines.append(text)

    def target(self, name):
        self.calls.append(("target", name))
        return self.target_fn if self.target_fn is not None else SV.TARGETS[name]


def run(world, argv=None, **kw):
    sx = world.seams(**kw)
    code = SV.main(world.argv() if argv is None else argv, seams=sx)
    return code, sx


def called(sx, name):
    return any(c == name or (isinstance(c, tuple) and c[0] == name) for c in sx.calls)


def doctor_view(world, now=1_800_000_000.0):
    """The status file read back through the deployment doctor's own parser and judgement (the consumer contract)."""
    rec = DR._read_status(world.lay, staging_ids())
    return rec, DR._status(rec, None, world.lay, world.cfg, None, now)


# ── 0. the bootstrap's refusal passthrough ───────────────────────────────────────────────────────────
print("# step 0: --refused")
w = World()
code, sx = run(w, w.argv("--refused", "credential_unavailable"))
st = w.status()
C.check("--refused exits 0 (no restart)", code, EXIT_STOPPED)
C.check("--refused records the code", (st["phase"], st["code"], st["reason"]), ("refused", "credential_unavailable", "bootstrap"))
C.check("--refused names the configured release", st["release_id"], w.cfg["release_id"])
C.check("--refused runs nothing else (no log reopen, closure, vault, node)", [c for c in sx.calls if c != "load_config"], [])
C.check("--refused writes nothing to stderr (still the root-only bootstrap log, N2)", sx.lines, [])
C.check("the status file is 0640", T.mode(w.lay.status_file), 0o640)
rec, verdict = doctor_view(w)
C.check("doctor reads the refused status and reports its code", (verdict["outcome"], verdict.get("code")), ("fail", "credential_unavailable"))
code, sx = run(w, w.argv("--refused", "not_a_code"))
C.check("an unknown --refused code is recorded as config_invalid", (code, w.status()["code"]), (EXIT_STOPPED, "config_invalid"))

print("# argv")
for desc, argv in (("another config path", ["--config", "/etc/other.json"]), ("no --config", []),
                   ("an unknown flag", w.argv("--debug", "1")), ("fd and refused together", w.argv("--credentials-fd", "5", "--refused", "config_invalid")),
                   ("a low fd", w.argv("--credentials-fd", "2")), ("a non-numeric fd", w.argv("--credentials-fd", "x5")),
                   ("a repeated flag", w.argv("--config", w.lay.node_config))):
    code, sx = run(w, argv)
    C.check("argv refused: %s -> 0, config_invalid/argv" % desc, (code, w.status()["phase"], w.status()["code"]),
            (EXIT_STOPPED, "refused", "config_invalid"))
    C.check("argv refused: %s runs nothing" % desc, sx.calls, [])
wl = World("linux")
code, sx = run(wl, wl.argv("--credentials-fd", "5"))
C.check("Linux has no credentials fd: config_invalid", (code, wl.status()["code"], wl.status()["reason"]),
        (EXIT_STOPPED, "config_invalid", "credentials_fd"))

# ── 1. log reopen, configuration, closure ────────────────────────────────────────────────────────────
print("# step 1: log, configuration, closure")
w = World()
fd = payload_fd({SLOT: VAL})
code, sx = run(w, w.argv("--credentials-fd", str(fd)), findings=[{"path": "/x", "check": "module", "reason": "writable"}])
C.check("a closure finding is a permanent refusal", (code, w.status()["phase"], w.status()["code"]),
        (EXIT_STOPPED, "refused", "closure_unverified"))
C.check("the log is reopened onto <logs> before anything else (N2)", sx.calls[0], ("reopen_logs", w.lay.logs_dir))
C.check("the closure gets the release's pinned interpreter and the recorded paths, and Lima on macOS",
        [c for c in sx.calls if isinstance(c, tuple) and c[0] == "closure"],
        [("closure", w.lay.python(PYV), ("ipc", "logs", "node_state_dir", "release"), True)])
C.check("after a closure finding the credentials are not read", called(sx, "vault_fd"), False)
os.close(fd)
code, sx = run(w, reopen_error=WorkerError("fs_unsafe_path", "logs dir is group-writable", {"reason": "mode"}))
C.check("an unusable service log refuses install_unsafe without writing to stderr",
        (code, w.status()["code"], w.status()["reason"], sx.lines), (EXIT_STOPPED, "install_unsafe", "service_log", []))
w.write_release(python_version="../x")
code, sx = run(w)
C.check("a malformed release.json refuses install_unsafe", (code, w.status()["code"]), (EXIT_STOPPED, "install_unsafe"))
w.write_release()
os.chmod(w.lay.node_config, 0o666)
code, sx = run(w)
C.check("a writable configuration refuses install_unsafe", (code, w.status()["phase"], w.status()["code"]),
        (EXIT_STOPPED, "refused", "install_unsafe"))
os.chmod(w.lay.node_config, 0o644)

# ── 2. credentials ───────────────────────────────────────────────────────────────────────────────────
print("# step 2: credentials")
w = World()
code, sx = run(w)
C.check("macOS: declared slots without a hand-off refuse credential_unavailable",
        (code, w.status()["code"], w.status()["reason"]), (EXIT_STOPPED, "credential_unavailable", "no_handoff"))
fd = payload_fd({"OTHER_API_KEY": VAL})
code, sx = run(w, w.argv("--credentials-fd", str(fd)))
C.check("macOS: a hand-off without the declared slot refuses credential_unavailable", (code, w.status()["code"]),
        (EXIT_STOPPED, "credential_unavailable"))

wl = World("linux")
# WF-008C: a slot systemd did not load (never stored, or removed with `credential remove`) no longer stops the node: the
# service reaches ready, names the slot in `credentials_missing`, logs it, and only the attempts that need it are refused
# credential_unavailable (forgenode.wiring.vault_reader). Negative control: at dda62c7 both runs below end in phase
# refused (credential_unavailable no_credentials_directory / missing), so the node exited and nothing else worked.
code, sx = run(wl)
C.check("Linux: no $CREDENTIALS_DIRECTORY (nothing stored): the service stays up, ready then stopping",
        (code, wl.status()["phase"], wl.status()["code"]), (EXIT_STOPPED, "stopping", None))
C.check("Linux: ... and names every declared slot missing, none loaded",
        (wl.status()["credentials"], wl.status().get("credentials_missing")), ([], [SLOT]))
C.true("Linux: ... and the log names the missing slot (never a value)",
       any("credential" in ln and SLOT in ln for ln in sx.lines))
C.check("Linux: CREDENTIALS_DIRECTORY is the only variable looked up", set(sx.environ.seen), {"CREDENTIALS_DIRECTORY"})
creds = os.path.join(wl.root, "creds")
os.makedirs(creds, mode=0o700)
code, sx = run(wl, env={"CREDENTIALS_DIRECTORY": creds})
C.check("Linux: a declared slot the service manager did not load (credential removed): ready, then stopping",
        (code, wl.status()["phase"], wl.status().get("credentials_missing")), (EXIT_STOPPED, "stopping", [SLOT]))
with open(os.path.join(creds, CID(SLOT)), "w") as f:
    f.write("")
os.chmod(os.path.join(creds, CID(SLOT)), 0o400)
code, sx = run(wl, env={"CREDENTIALS_DIRECTORY": creds})
C.check("Linux: a loaded but unusable slot (empty) still refuses credential_unavailable",
        (code, wl.status()["phase"], wl.status()["code"]), (EXIT_STOPPED, "refused", "credential_unavailable"))
os.chmod(os.path.join(creds, CID(SLOT)), 0o600)
with open(os.path.join(creds, CID(SLOT)), "w") as f:
    f.write(VAL)
os.chmod(os.path.join(creds, CID(SLOT)), 0o400)
code, sx = run(wl, env={"CREDENTIALS_DIRECTORY": creds, "HOME": "/elsewhere", "PATH": "/bin"})
C.check("Linux: credentials loaded from the directory, ready, then stopping", (code, wl.status()["phase"]), (EXIT_STOPPED, "stopping"))
C.check("Linux: the status lists the loaded names only", wl.status()["credentials"], [SLOT])
C.check("Linux: nothing missing once the slot is stored (the key is absent)", "credentials_missing" in wl.status(), False)
C.check("Linux: still only CREDENTIALS_DIRECTORY was looked up", set(sx.environ.seen), {"CREDENTIALS_DIRECTORY"})
C.check("Linux: no service log reopen (journald)", called(sx, "reopen_logs"), False)

# A20: the kernel credentials, not the configuration. The own credential first (before the release is read); the runtime's
# after continuity and before `ready`; both permanent refusals, and nothing reaches `ready` on a failure.
print("# A20 Linux kernel credentials")
LENV = {"CREDENTIALS_DIRECTORY": creds}
C.true("A20: the clean run checked its own credential first and the runtime's once, with the configured identity",
       sx.calls.index("self_credential") < sx.calls.index("read_release")
       and [c for c in sx.calls if isinstance(c, tuple) and c[0] == "runtime_identity"]
       == [("runtime_identity", wl.cfg["service"]["uid"], wl.cfg["service"]["gid"], wl.cfg["service"]["user"])])
UIDV, GIDV = wl.cfg["service"]["uid"], wl.cfg["service"]["gid"]
HOSTMAP = [(0, 0, 4294967295)]


def own(**over):
    rec = {"name": "python3", "uids": [UIDV] * 4, "gids": [GIDV] * 4, "groups": [], "capprm": 0, "capeff": 0,
           "uid_map": HOSTMAP, "gid_map": HOSTMAP, "cgroup": "/system.slice/wellforge-node.service"}
    rec.update(over)
    return rec


for desc, rec, code_want in (
        ("an inherited supplementary group", own(groups=[GIDV, 4]), "identity_conflict"),
        ("the own gid only is fine as a group", own(groups=[GIDV]), None),
        ("a saved uid that is not the service's", own(uids=[UIDV, UIDV, 0, UIDV]), "identity_conflict"),
        ("an fs gid that is not the service's", own(gids=[GIDV, GIDV, GIDV, 0]), "identity_conflict"),
        ("a permitted capability", own(capprm=1 << 21), "identity_conflict"),
        ("a user namespace", own(uid_map=[(0, UIDV, 1)]), "identity_conflict"),
        ("an unreadable /proc", RI.Unverifiable("proc_unreadable", "x"), "identity_unverifiable")):
    code, sx = run(wl, env=LENV, self_cred=rec)
    st = wl.status()
    if code_want is None:
        C.check("A20 own credential: %s -> ready, then stopping" % desc, (code, st["phase"]), (EXIT_STOPPED, "stopping"))
        continue
    C.check("A20 own credential: %s -> refused %s service_credential, exit 0" % (desc, code_want),
            (code, st["phase"], st["code"], st["reason"]), (EXIT_STOPPED, "refused", code_want, "service_credential"))
    C.true("A20 own credential: %s -> nothing after it (no release, closure, vault, node, runtime)" % desc,
           not any(called(sx, n) for n in ("read_release", "closure", "vault_dir", "load_node", "open_runtime", "runtime_identity")))

BADROW = {"pid": 77, "ppid": 1, "name": "dockerd", "kind": "userns_runtime", "uids": [200000] * 4, "gids": [GIDV] * 4,
          "groups": [GIDV, 4], "capprm": 0, "capeff": 0, "userns": True, "cgroup": "/x", "clean": False, "why": "credential"}
for desc, res, want in (
        ("an unclean runtime process", {"ok": False, "processes": [BADROW], "bad": [BADROW], "missing": []},
         ("identity_conflict", "runtime_identity", "pid 77 userns_runtime dockerd")),
        ("a missing rootless dockerd", {"ok": False, "processes": [], "bad": [], "missing": ["dockerd"]},
         ("identity_conflict", "runtime_identity", "missing_dockerd")),
        ("an unreadable /proc", RI.Unverifiable("proc_unreadable", "x"), ("identity_unverifiable", "runtime_identity", None))):
    code, sx = run(wl, env=LENV, runtime_id=res)
    st = wl.status()
    C.check("A20 runtime: %s -> refused %s runtime_identity, exit 0 (not restarted)" % (desc, want[0]),
            (code, st["phase"], st["code"], st["reason"]), (EXIT_STOPPED, "refused", want[0], want[1]))
    C.true("A20 runtime: %s -> never ready" % desc, "ready" not in "".join(sx.lines))
    if want[2]:
        C.true("A20 runtime: %s -> the log line names it (%s)" % (desc, want[2]), any(want[2] in ln for ln in sx.lines))
    if isinstance(res, dict):
        C.check("A20 runtime: %s -> confirmed by a second snapshot before refusing" % desc,
                sum(1 for c in sx.calls if c[0] == "runtime_identity"), 2)
CLEAN = {"ok": True, "processes": [], "bad": [], "missing": []}
code, sx = run(wl, env=LENV, runtime_id=[{"ok": False, "processes": [BADROW], "bad": [BADROW], "missing": []}, CLEAN])
C.check("A20 runtime: a finding gone in the second snapshot (a transient helper) -> ready, not refused",
        (code, wl.status()["phase"]), (EXIT_STOPPED, "stopping"))
code, sx = run(wl, env=LENV, runtime_id=[{"ok": False, "processes": [BADROW], "bad": [BADROW], "missing": []},
                                         {"ok": False, "processes": [], "bad": [], "missing": ["containerd"]}])
C.check("A20 runtime: a different finding in the second snapshot still refuses",
        (code, wl.status()["phase"], wl.status()["reason"]), (EXIT_STOPPED, "refused", "runtime_identity"))
# WF-008C amendment: the runtime's EFFECTIVE image store, after A20 and before ready. Negative control: at 926cf07 the
# service never asks, so a containerd-store runtime reaches ready there and these refusals do not happen.
code, sx = run(wl, env=LENV)
C.check("image store: a classic runtime -> ready, the capability named in the status file",
        (code, wl.status()["phase"], (wl.status().get("capabilities") or {}).get("runtime_image_store")),
        (EXIT_STOPPED, "stopping", "ok"))
C.true("image store: asked of the OPENED registered runtime, after A20 and before ready",
       ("image_store", True) in sx.calls
       and max(i for i, c in enumerate(sx.calls) if isinstance(c, tuple) and c[0] == "runtime_identity")
       < sx.calls.index(("image_store", True)))
for desc, store, reason in (
        ("the containerd image store", STORE_CONTAINERD, "containerd_snapshotter"),
        ("a daemon that stays unreachable (re-asked once)", [STORE_DOWN, STORE_DOWN], "daemon_unreachable"),
        ("a malformed /info", {"reachable": True, "Driver": "overlay2"}, "driver_status_missing"),
        ("overlay2 whose DriverStatus names the snapshotter",
         dict(STORE_CLASSIC, DriverStatus=[["Storage", "io.containerd.snapshotter.v1.overlayfs"]]), "containerd_snapshotter")):
    code, sx = run(wl, env=LENV, store=list(store) if isinstance(store, list) else store)
    st = wl.status()
    C.check("image store: %s -> refused image_store_unsupported %s, exit 0" % (desc, reason),
            (code, st["phase"], st["code"], st["reason"]), (EXIT_STOPPED, "refused", "image_store_unsupported", reason))
    C.true("image store: %s -> never ready, the log line names the check" % desc,
           "ready" not in "".join(sx.lines) and any("runtime_image_store_" + reason in ln for ln in sx.lines))
    rec, verdict = doctor_view(wl)
    C.check("image store: %s -> doctor reads the refusal with its code" % desc, (verdict["outcome"], verdict.get("code")),
            ("fail", "image_store_unsupported"))
code, sx = run(wl, env=LENV, store=[STORE_DOWN, STORE_CLASSIC])
C.check("image store: a daemon unreachable once, classic on the re-check -> ready",
        (code, wl.status()["phase"], sum(1 for c in sx.calls if isinstance(c, tuple) and c[0] == "image_store")),
        (EXIT_STOPPED, "stopping", 2))
# WF-008C D1 amendment (2026-12-22): the guest-local egress guard must be proven (egressguard.read_status) for the service
# uid, FIRST of the identity checks, before ready. Negative control: at f34814e the service never asks, so a node whose
# guard status is missing, stale or foreign reaches ready there and none of these refusals happen.
UID = wl.cfg["service"]["uid"]
code, sx = run(wl, env=LENV)
C.true("egress guard: asked for the service uid, before A20 and the image store, then ready",
       ("egress_guard", UID) in sx.calls and wl.status()["phase"] == "stopping"
       and sx.calls.index(("egress_guard", UID)) < min(i for i, c in enumerate(sx.calls)
                                                      if isinstance(c, tuple) and c[0] in ("runtime_identity", "image_store")))
for reason in ("status_missing", "status_unsafe", "status_unreadable", "status_not_enforced", "status_other_uid",
               "policy_mismatch", "status_stale", "status_from_future"):
    code, sx = run(wl, env=LENV, guard=reason)
    st = wl.status()
    C.check("egress guard: %s -> refused egress_guard_unverified %s, exit 0" % (reason, reason),
            (code, st["phase"], st["code"], st["reason"]), (EXIT_STOPPED, "refused", "egress_guard_unverified", reason))
    C.true("egress guard: %s -> never ready, A20 and the image store not even asked, the line names doctor" % reason,
           "ready" not in "".join(sx.lines) and not called(sx, "runtime_identity") and not called(sx, "image_store")
           and any("egress_guard_unverified" in ln and reason in ln for ln in sx.lines))
    rec, verdict = doctor_view(wl)
    C.check("egress guard: %s -> doctor reads the refusal with its code" % reason, (verdict["outcome"], verdict.get("code")),
            ("fail", "egress_guard_unverified"))
# a missing or stale status is re-read once after GUARD_RECHECK_S (a late timer tick, security re-review L3); any other
# reason is never re-read. Negative control: at 3e88ceb a single stale read refuses at once.
for reason in ("status_stale", "status_missing"):
    code, sx = run(wl, env=LENV, guard=[reason, None])
    C.true("egress guard: one %s read, then a fresh one after the bounded wait -> ready (not refused)" % reason,
           wl.status()["phase"] == "stopping" and sum(1 for c in sx.calls if c == ("egress_guard", UID)) >= 2
           and sx.stop.waits >= 1 and any("ready" in ln for ln in sx.lines))
    C.true("egress guard: %s: the re-read comes GUARD_RECHECK_S (%ss) after the first read, not at once (QE re-review S-3)"
           % (reason, SV.GUARD_RECHECK_S), sx.guard_times[1] - sx.guard_times[0] >= SV.GUARD_RECHECK_S)
for reason in ("policy_mismatch", "status_other_uid", "status_not_enforced", "status_unsafe"):
    code, sx = run(wl, env=LENV, guard=[reason, None])
    C.check("egress guard: %s is never re-read: refused on the first answer" % reason,
            (wl.status()["phase"], sum(1 for c in sx.calls if c == ("egress_guard", UID))), ("refused", 1))
C.true("egress guard: the re-read waits longer than one check interval, less than the status's whole age",
       SV.GUARD_RECHECK_S > __import__("forgenode.egressguard", fromlist=["x"]).CHECK_INTERVAL_S
       and SV.GUARD_RECHECK_S < __import__("forgenode.egressguard", fromlist=["x"]).STATUS_MAX_AGE_S)
w = World()
fd = payload_fd({SLOT: VAL})
try:
    code, sx = run(w, w.argv("--credentials-fd", str(fd)))
finally:
    try:
        os.close(fd)                                # the service consumed it
    except OSError:
        pass
C.true("A20: the macOS (deferred) path does not read Linux /proc credentials",
       not called(sx, "self_credential") and not called(sx, "runtime_identity"))
C.true("image store: the macOS path never asks a node dockerd's image store", not called(sx, "image_store"))
C.true("egress guard: the macOS (deferred) path does not ask the Linux guard", not called(sx, "egress_guard"))

# ── 3. node, identity, binding ───────────────────────────────────────────────────────────────────────
print("# step 3: node, identity, binding")


def started(world, **kw):
    """One run with a valid hand-off."""
    fd = payload_fd({SLOT: VAL})
    try:
        return run(world, world.argv("--credentials-fd", str(fd)), **kw)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


w = World()
for desc, kw, want in (
        ("a trusted-development node", {"node": FakeNode(w.lay, w.cfg, profile="trusted_development")}, ("profile_mismatch", "profile")),
        ("an unreadable node.json", {"node_error": WorkerError("node_identity_mismatch", "bad", {"reason": "bad_record"})},
         ("identity_conflict", "bad_record")),
        ("a node.json in an unsafe directory", {"node_error": WorkerError("fs_unsafe_path", "x", {"reason": "mode"})}, ("install_unsafe", "mode")),
        ("the wrong euid", {"invocation_error": WorkerError("identity_mismatch", "x", {"reason": "not_service_uid"})},
         ("identity_conflict", "not_service_uid")),
        ("an admin service identity", {"invocation_error": WorkerError("identity_mismatch", "x", {"reason": "service_uid_admin"})},
         ("identity_conflict", "service_uid_admin")),
        ("groups that cannot be read", {"invocation_error": WorkerError("unverifiable", "x", {"uid": 1})}, ("identity_unverifiable", "unverifiable")),
        ("node.json naming another service uid", {"node": FakeNode(w.lay, w.cfg, service_uid=999)}, ("identity_conflict", "node_identities")),
        ("node.json naming another interpreter", {"node": FakeNode(w.lay, w.cfg, interpreter="/usr/bin/python3")},
         ("closure_unverified", "interpreter_not_recorded")),
        ("a different physical host", {"binding_error": WorkerError("node_identity_mismatch", "x", {"layer": "physical_host", "reason": "physical_host"})},
         ("identity_conflict", "physical_host")),
        ("a runtime not recorded in node.json", {"node": FakeNode(w.lay, w.cfg, runtimes=[])}, ("runtime_unavailable", "not_registered")),
        ("a runtime recorded for another socket", {"node": FakeNode(w.lay, w.cfg, runtimes=[{"runtime_id": "r", "endpoint": "unix:///tmp/x.sock"}])},
         ("runtime_unavailable", "not_registered")),
        ("a retired runtime", {"runtime_error": WorkerError("runtime_retired", "x", {"runtime": "r"})}, ("runtime_unavailable", "runtime_retired"))):
    code, sx = started(w, **kw)
    st = w.status()
    C.check("%s: refused (exit 0) with %s" % (desc, want), (code, st["phase"], st["code"], st["reason"]),
            (EXIT_STOPPED, "refused") + want)
    C.check("%s: no runtime probe" % desc, sx.probe_times, [])
code, sx = started(w)
C.check("the scheduler-session invocation check runs, then the binding check",
        [c for c in sx.calls if c in ("load_node", "check_invocation", "check_binding")], ["load_node", "check_invocation", "check_binding"])

# ── 4. the bounded runtime wait (N4) ─────────────────────────────────────────────────────────────────
print("# step 4: runtime wait")
w = World(wait_s=7)
seen_phases = []
code, sx = started(w, probes=[cont("unknown", "daemon_unavailable")], stop_after=None,
                   on_wait=lambda stop: seen_phases.append(w.status()["phase"]))
st = w.status()
C.check("a runtime that never comes up exits 75 (transient, throttled restart)", code, EXIT_TRANSIENT)
C.check("... with phase runtime_unavailable / timeout", (st["phase"], st["code"], st["reason"]),
        ("runtime_unavailable", "runtime_unavailable", "timeout"))
C.check("... failures 1 on the first timeout", st["failures"], 1)
C.check("waiting_runtime is the phase during the wait", set(seen_phases), {"waiting_runtime"})
C.check("the wait is bounded by runtime.wait_s (fake clock)", sx.clock() - 1000.0 <= 7 + 1e-9, True)
C.check("the probes are bounded (one per poll interval, plus the last)", len(sx.probe_times) <= int(7 / SV.POLL_S) + 2, True)
code, sx = started(w, probes=[cont("unknown", "daemon_unavailable")], stop_after=None)
C.check("a second consecutive timeout counts 2 (carried over in the status file)", (code, w.status()["failures"]), (EXIT_TRANSIENT, 2))
rec, verdict = doctor_view(w)
C.check("doctor reports the consecutive failures", (verdict["outcome"], verdict.get("code"), "2 consecutive" in verdict["detail"]),
        ("fail", "runtime_unavailable", True))
code, sx = started(w, probes=[cont("unknown", "daemon_unavailable"), cont("unknown", "data_root_unverifiable"), cont()], stop_after=3)
C.check("a runtime that comes up within the wait: ready (then stopping), failures reset to 0",
        (code, w.status()["phase"], w.status()["failures"]), (EXIT_STOPPED, "stopping", 0))
C.check("... after three probes", len(sx.probe_times), 3)
for reasons in (("daemon_id_changed",), ("sentinel_missing", "daemon_unavailable"), ("data_root_changed",), ("endpoint_changed",)):
    code, sx = started(w, probes=[cont("unknown", *reasons)])
    C.check("continuity lost (%s): a permanent refusal, no restart" % ",".join(reasons),
            (code, w.status()["phase"], w.status()["code"], w.status()["reason"]), (EXIT_STOPPED, "refused", "runtime_unavailable", "continuity_lost"))
code, sx = started(w, probes=[cont("unknown", "daemon_unavailable")], stop_after=1)
C.check("SIGTERM during the runtime wait: stopping, exit 0", (code, w.status()["phase"]), (EXIT_STOPPED, "stopping"))
C.check("the fake runtime ledger is closed on every exit", sx.runtime.closed, True)

# WF-008C §7.58: a daemon restarted with the same identity is continuous with its epoch canary exited; the node starts the
# next epoch itself before `ready` (through Runtime.rotate_epoch) instead of reporting ready and refusing every create.
# Negative control: before this fix no test rotated, and a continuous probe without an epoch reached `ready` unchanged.
print("# step 4: the epoch after a same-identity daemon restart (WF-008C §7.58)")
from forgeworker import dockerapi as DA


def rotations(sx):
    return [c for c in sx.calls if isinstance(c, tuple) and c[0] == "rotate_epoch"]


w = World(wait_s=7)
code, sx = started(w)
C.check("an epoch canary runs: no rotation (negative control)", (code, rotations(sx)), (EXIT_STOPPED, []))
phases = []
code, sx = started(w, probes=[cont(epoch=None)], on_wait=lambda stop: phases.append(w.status()["phase"]))
C.check("continuous without a running epoch canary: the node starts one (once, on its own runtime), then ready",
        (code, w.status()["phase"], rotations(sx)), (EXIT_STOPPED, "stopping", [("rotate_epoch", True)]))
C.check("... the rotation comes before the target (ready is never written without an epoch)",
        ("rotate_epoch", True) in sx.calls and ("target", "none") in sx.calls
        and sx.calls.index(("rotate_epoch", True)) < sx.calls.index(("target", "none")), True)
phases = []
code, sx = started(w, probes=[cont(epoch=None)], stop_after=4,     # 3 waits in the runtime wait, the 4th in the target
                   rotations=[WorkerError("continuity_lost", "lost", {}), WorkerError("timeout", "rt.lock held", {}),
                              DA.DockerApiError(503, "busy"), "canary-epoch-3"],
                   on_wait=lambda stop: phases.append(w.status()["phase"]))
C.check("a transient rotation failure (continuity_lost, lock timeout, daemon 5xx) keeps waiting; the next one succeeds -> ready",
        (code, w.status()["phase"], len(rotations(sx))), (EXIT_STOPPED, "stopping", 4))
C.check("... waiting_runtime while the epoch is being started, ready only after it runs", phases,
        ["waiting_runtime"] * 3 + ["ready"])
code, sx = started(w, probes=[cont(epoch=None)], stop_after=50, rotations=[WorkerError("timeout", "rt.lock held", {})])
C.check("an epoch that can never be started within runtime.wait_s: exit 75 runtime_unavailable/timeout (bounded, no ready)",
        (code, w.status()["phase"], w.status()["code"], w.status()["reason"]),
        (EXIT_TRANSIENT, "runtime_unavailable", "runtime_unavailable", "timeout"))
C.check("... the rotations are bounded by the poll interval", len(rotations(sx)) <= int(7 / SV.POLL_S) + 2, True)
for desc, err, want in (("ownership_mismatch (a look-alike canary)", WorkerError("ownership_mismatch", "nonce", {}), "epoch_unavailable"),
                        ("fs_unsafe_path (the ledger replaced)", WorkerError("fs_unsafe_path", "lock", {}), "epoch_unavailable"),
                        ("runtime_retired", WorkerError("runtime_retired", "retired", {}), "retired"),
                        ("a daemon 404 (the canary image is gone)", DA.DockerApiError(404, "no such image"), "epoch_start_refused")):
    code, sx = started(w, probes=[cont(epoch=None)], stop_after=50, rotations=[err])
    C.check("a definite rotation failure, %s: a permanent refusal (exit 0), never ready" % desc,
            (code, w.status()["phase"], w.status()["code"], w.status()["reason"], len(rotations(sx))),
            (EXIT_STOPPED, "refused", "runtime_unavailable", want, 1))
    C.check("... %s: the target never runs" % desc, called(sx, "target"), False)

# ── 5./6. ready, target none, SIGTERM; status contents ───────────────────────────────────────────────
print("# steps 5-6: ready, target none, stopping")
w = World(slots=(SLOT,))
at_ready = {}


def look(stop):
    if not at_ready:
        at_ready.update(w.status())
        at_ready["_doctor"] = doctor_view(w)[1]


code, sx = started(w, stop_after=3, on_wait=look)
C.check("ready -> SIGTERM -> exit 0", code, EXIT_STOPPED)
C.check("the target ran in phase ready", at_ready.get("phase"), "ready")
C.check("doctor accepts the ready status", at_ready["_doctor"]["outcome"], "ok")
C.check("ready status: schema, release, pid, names, cloud_connected, failures",
        {k: at_ready.get(k) for k in ("schema", "release_id", "pid", "credentials", "cloud_connected", "failures", "code")},
        {"schema": "wellforge-node-status/1", "release_id": w.cfg["release_id"], "pid": 4242, "credentials": [SLOT],
         "cloud_connected": "unavailable (WF-008C)", "failures": 0, "code": None})
C.check("since is an ISO UTC stamp", at_ready.get("since"), "2027-01-15T08:00:00Z")
C.check("no proof digest without the proof slot", "proof" in at_ready, False)
C.check("the final status is stopping", w.status()["phase"], "stopping")
C.check("SIGTERM handling installed and restored", (sx.stop.installed, sx.stop.restored), (True, True))
C.check("target none waited (stayed up) until the stop", sx.stop.waits, 3)
C.check("no value in the status file or the log lines", P.leak_scan(VAL, [w.lay.status_file, ("log", "".join(sx.lines))]), [])

print("# proof slot")
w = World(slots=(SLOT, P.PROOF_SLOT))
fd = payload_fd({SLOT: VAL, P.PROOF_SLOT: PROOF_VAL})
code, sx = run(w, w.argv("--credentials-fd", str(fd)), stop_after=1)
st = w.status()
C.check("with the proof slot declared the status carries its sha256", P.status_digest(st), P.sha256_hex(PROOF_VAL))
C.check("... and proof.py's reader agrees with hashlib", P.status_digest(st), hashlib.sha256(PROOF_VAL.encode()).hexdigest())
C.check("... both names loaded", st["credentials"], sorted([SLOT, P.PROOF_SLOT]))
C.check("neither synthetic value is in the status file or log lines",
        P.leak_scan(PROOF_VAL, [w.lay.status_file, ("log", "".join(sx.lines))]) + P.leak_scan(VAL, [w.lay.status_file, ("log", "".join(sx.lines))]), [])
code, sx = started(w, probes=[cont("unknown", "daemon_unavailable")], stop_after=None)
C.check("a declared proof slot missing from the hand-off refuses credential_unavailable", (code, w.status()["code"], "proof" in w.status()),
        (EXIT_STOPPED, "credential_unavailable", False))

# ── internal errors ──────────────────────────────────────────────────────────────────────────────────
print("# internal error")
w = World()
fd = payload_fd({SLOT: VAL})
code, sx = run(w, w.argv("--credentials-fd", str(fd)), closure_error=RuntimeError("boom " + VAL))
C.check("an unexpected exception exits 70", code, EXIT_INTERNAL)
C.check("one classified line, no traceback, no value", sx.lines, ["wellforge-node service: internal code=internal reason=unexpected\n"])
os.close(fd)
C.check("an unsupported platform exits 0 and writes nothing", SV.main([], seams=type("X", (FakeSeams,), {"platform": "sunos"})(w)), EXIT_STOPPED)

# A19 (platform scope amendment): with the production table the macOS node service refuses permanently after reading only
# its configuration - no closure, credential, node record or runtime - and an environment variable cannot re-enable it
print("# A19 platform scope")
for env in (None, {"WELLFORGE_AUTONOMOUS_MACOS": "1", "WELLFORGE_PLATFORM": "linux"}):
    w = World("darwin")
    fd = payload_fd({SLOT: VAL})
    try:
        with T.autonomous_platforms("linux"):
            code, sx = run(w, w.argv("--credentials-fd", str(fd)), **({"env": env} if env else {}))
    finally:
        os.close(fd)
    st = w.status()
    tag = "A19%s" % (" (environment cannot re-enable)" if env else "")
    C.check("%s: macOS service refused, exit 0 (not restarted)" % tag, code, EXIT_STOPPED)
    C.check("%s: status phase refused, unsupported_platform / autonomous_deferred" % tag,
            (st.get("phase"), st.get("code"), st.get("reason")), ("refused", "unsupported_platform", "autonomous_deferred"))
    C.true("%s: nothing after the configuration (no closure, vault, node, runtime)" % tag,
           not any(called(sx, n) for n in ("closure", "vault_fd", "vault_dir", "load_node", "check_invocation", "open_runtime")))
with T.autonomous_platforms("linux"):
    C.true("A19: Linux is supported by the production table", SV.RealSeams.autonomous_refusal("linux") is None)

# ── environment, imports ─────────────────────────────────────────────────────────────────────────────
print("# environment and imports")
w = World()
real_env = os.environ
rec_env = Recorder(dict(real_env))
os.environ = rec_env
try:
    code, sx = started(w, stop_after=1)
finally:
    os.environ = real_env
C.check("macOS: the service looks up no environment variable at all (its own seam or os.environ)",
        (code, sx.environ.seen, rec_env.seen), (EXIT_STOPPED, [], []))
loaded = {m for m in sys.modules if m.split(".")[0] == "forgerun" or m in FORBIDDEN_MODULES} - PRELOADED
C.check("target none loaded no recovery, dispatch or fence module", sorted(loaded), [])
tree = ast.parse(open(SV.__file__).read())
imported, sched_imports = set(), set()
for fn in ast.walk(tree):          # the one function allowed to reach the scheduler (T12): `target_scheduler`
    if isinstance(fn, ast.FunctionDef) and fn.name == "target_scheduler":
        sched_imports = {id(n) for n in ast.walk(fn) if isinstance(n, (ast.Import, ast.ImportFrom))}
outside_target = []
for node in ast.walk(tree):
    names = set()
    if isinstance(node, ast.Import):
        names = {a.name for a in node.names}
    elif isinstance(node, ast.ImportFrom):
        names = {(node.module or "") + "." + a.name for a in node.names} | {node.module or ""}
    imported |= names
    if id(node) not in sched_imports and any(n.split(".")[0] == "forgesched" for n in names):
        outside_target.append(sorted(names))
bad = sorted(m for m in imported if any(m == f or m.startswith(f + ".") for f in STATIC_FORBIDDEN))
C.check("service.py imports no forgerun, dispatch, fence or reconcile module (static)", bad, [])
C.check("T12: the scheduler (forgesched) is imported only inside target_scheduler, lazily (static)",
        (outside_target, bool(sched_imports)), ([], True))
C.check("the target registry is exactly the configurable targets", sorted(SV.TARGETS), sorted(CF.TARGETS))
src = open(SV.__file__).read()
C.check("service.py reads no environment variable by name other than CREDENTIALS_DIRECTORY",
        sorted(set(x for x in ("getenv(", "environ[", "environ.get(\"", "environ.get('") if x in src)), [])

# ── a real SIGTERM ───────────────────────────────────────────────────────────────────────────────────
print("# real SIGTERM")
w = World()


class SignalSeams(FakeSeams):
    def new_stop(self):
        return SV.StopFlag()


def killer():
    end = time.monotonic() + 20
    while time.monotonic() < end:
        try:
            if w.status()["phase"] == "ready":
                os.kill(os.getpid(), signal.SIGTERM)
                return
        except (OSError, ValueError):
            pass
        time.sleep(0.02)


prev = signal.getsignal(signal.SIGTERM)
fd = payload_fd({SLOT: VAL})
threading.Thread(target=killer, daemon=True).start()
t0 = time.monotonic()
code = SV.main(w.argv("--credentials-fd", str(fd)), seams=SignalSeams(w))
C.check("a real SIGTERM in target none: stopping, exit 0", (code, w.status()["phase"]), (EXIT_STOPPED, "stopping"))
C.check("... promptly (one stop slice)", time.monotonic() - t0 < 10, True)
C.check("the previous SIGTERM handler is restored", signal.getsignal(signal.SIGTERM), prev)

# ── real WF-008A wiring: node.json, runtime ledger, endpoint verification (fake Engine API) ────────────
print("# real node + runtime ledger against the fake daemon")
import fakedocker as FD  # noqa: E402
from forgeworker import node as N  # noqa: E402
from forgeworker import runtime as R  # noqa: E402


class FakeLayers:
    platform = "fake"

    def physical_host(self):
        return "host-1"

    def os_install(self):
        return "os-1"

    def boot_session(self):
        return "boot-1"

    def boot_time(self):
        return "1.0"


class Accounts:
    def groups(self, uid):
        return {"staff"}, {20}


class Console:
    def owners(self):
        return set()


sockdir = os.path.realpath(tempfile.mkdtemp(prefix="fns", dir="/tmp"))
os.chmod(sockdir, 0o700)
fake = FD.FakeDocker(os.path.join(sockdir, "d.sock"), daemon_id="daemon-svc")
fake.start()
try:
    w = World(wait_s=1)
    w.cfg["service"]["uid"], w.cfg["operator"]["uid"] = EUID, EUID + 1
    w.cfg["runtime"]["socket"] = fake.path
    w.write_config()
    disk = SV.data_root_path(w.lay)
    os.makedirs(os.path.dirname(disk), mode=0o700, exist_ok=True)
    open(disk, "w").close()
    nd = N.provision(w.lay.state_dir, profile="autonomous_isolated", service_uid=EUID, operator_uid=EUID + 1,
                     interpreter=w.lay.python(PYV), git=w.lay.git, git_exec_path=w.lay.git_exec_path, reader=FakeLayers())
    rt = R.Runtime.register(w.lay.state_dir, "wellforge-node", fake.path, canary_image=fake.add_image(), authorized_by="test",
                            data_root_reader=N.identity_reader(disk), trusted_peers=T.WT.trusted_peers(), allow_sticky=True)
    nd.register_runtime("wellforge-node", daemon_id=rt.daemon_id, endpoint=rt.endpoint)
    rt.close()

    class RealWiring(FakeSeams):
        load_node = staticmethod(SV.RealSeams.load_node)
        probe_runtime = staticmethod(SV.RealSeams.probe_runtime)
        rotate_epoch = staticmethod(SV.RealSeams.rotate_epoch)

        def check_invocation(self, node):
            N.check_invocation(node, session="scheduler", unattended=True, accounts=Accounts(), console=Console())

        def check_binding(self, node):
            node.check_binding(FakeLayers())

        def open_runtime(self, state_dir, runtime_id, data_root_reader):
            self.opened = R.Runtime.open(state_dir, runtime_id, data_root_reader=data_root_reader, allow_sticky=True)
            return self.opened

        def monotonic(self):
            return time.monotonic()

    sx = RealWiring(w, stop_after=1)
    before = len(fake.requests)
    code = SV.main(w.argv("--credentials-fd", str(payload_fd({SLOT: VAL}))), seams=sx)
    C.check("real node + ledger + verified endpoint: ready, then stopping", (code, w.status()["phase"]), (EXIT_STOPPED, "stopping"))
    C.check("the runtime ledger was opened through WF-008A and closed", sx.opened._closed, True)
    C.check("the daemon saw only reads (no mutation, no dispatch)", [r["method"] for r in fake.requests[before:] if r["method"] not in ("GET", "HEAD")], [])

    code = SV.main(w.argv("--credentials-fd", str(payload_fd({SLOT: VAL}))),
                   seams=type("Wrong", (RealWiring,), {"check_invocation": lambda self, node: N.check_invocation(
                       node, euid=EUID + 7, session="scheduler", unattended=True, accounts=Accounts(), console=Console())})(w))
    C.check("real check_invocation with another euid: identity_conflict, exit 0",
            (code, w.status()["code"], w.status()["reason"]), (EXIT_STOPPED, "identity_conflict", "not_service_uid"))

    # WF-008C §7.58, end to end through the real seams: the daemon restarts with the same identity (the epoch canary
    # exits), the real check_continuity answers continuous without an epoch, the real Runtime.rotate_epoch starts the
    # next canary before ready; the old canary is kept. Negative control: before the fix this reached ready with no
    # canary running (every later create refused epoch_changed).
    led = R.Runtime.open(w.lay.state_dir, "wellforge-node", data_root_reader=N.identity_reader(disk), allow_sticky=True)
    old = led._read_record()["canary"]["id"]
    led.close()
    fake.restart("graceful")
    C.check("after the graceful daemon restart the old canary no longer runs", fake.containers[old]["State"]["Running"], False)
    sx = RealWiring(w, stop_after=1)
    code = SV.main(w.argv("--credentials-fd", str(payload_fd({SLOT: VAL}))), seams=sx)
    led = R.Runtime.open(w.lay.state_dir, "wellforge-node", data_root_reader=N.identity_reader(disk), allow_sticky=True)
    new = led._read_record()["canary"]["id"]
    led.close()
    C.check("real seams: ready after a same-identity daemon restart (then stopping)", (code, w.status()["phase"]),
            (EXIT_STOPPED, "stopping"))
    C.check("... a new epoch canary was started and runs; the old one is kept (exited)",
            (new != old, fake.containers[new]["State"]["Running"], old in fake.containers), (True, True, True))
    before = len(fake.requests)
    sx = RealWiring(w, stop_after=1)
    code = SV.main(w.argv("--credentials-fd", str(payload_fd({SLOT: VAL}))), seams=sx)
    C.check("a second start with the epoch running: ready, and the daemon saw only reads (no second canary)",
            (code, [r["method"] for r in fake.requests[before:] if r["method"] not in ("GET", "HEAD")]), (EXIT_STOPPED, []))

    fake.stop()
    sx = RealWiring(w, stop_after=None)
    sx.stop = FakeStop(sx.clock, None)
    sx.stop.wait = lambda s: time.sleep(min(s, 0.5)) or False
    t0 = time.monotonic()
    code = SV.main(w.argv("--credentials-fd", str(payload_fd({SLOT: VAL}))), seams=sx)
    C.check("the daemon gone: the real probe answers unavailable until wait_s, exit 75",
            (code, w.status()["phase"], w.status()["failures"]), (EXIT_TRANSIENT, "runtime_unavailable", 1))
    C.check("... within the bound (wait_s=1 s plus one probe)", time.monotonic() - t0 < 15, True)
finally:
    fake.stop()
    T.cleanup(sockdir)

print("# RealSeams.closure wiring")
w = World()
findings = SV.RealSeams().closure(w.lay, {"python_version": PYV, "lima_version": LIMAV}, SV._closure_paths(w.lay, w.cfg),
                                  SV._lima(w.lay, {"lima_version": LIMAV}))
C.check("the real second stage refuses a staging interpreter that is not this one",
        any(f.get("reason") == "not_the_recorded_interpreter" for f in findings), True)


# ── T12: the scheduler target (WF-009 integration) ───────────────────────────────────────────────────
print("# T12 scheduler target")
from forgesched import SchedError  # noqa: E402
from forgesched import serve as SSV  # noqa: E402
C.check("the configuration accepts exactly the targets none and scheduler", CF.TARGETS, ("none", "scheduler"))
C.check("forge-node install configures the scheduler target by default", T.sample_config("linux") is not None and
        CF.build.__kwdefaults__["target"], "scheduler")


def sched_world(platform="linux"):
    w = World(platform=platform)
    w.cfg["target"] = "scheduler"
    w.write_config()
    with open(w.lay.operators_config, "w") as f:
        json.dump({"operators": [{"uid": w.cfg["operator"]["uid"], "roles": ["operator", "approver"]}]}, f)
    os.chmod(w.lay.operators_config, 0o644)
    creds = os.path.join(w.root, "creds")
    os.makedirs(creds, mode=0o700)
    with open(os.path.join(creds, CID(SLOT)), "w") as f:
        f.write(VAL)
    os.chmod(os.path.join(creds, CID(SLOT)), 0o400)
    w.creds = creds
    return w


def sched_run(w, **kw):
    return run(w, env={"CREDENTIALS_DIRECTORY": w.creds}, **kw)


def target_with(serve_fn):
    def tgt(ctx):
        return SV.target_scheduler(ctx, read_protected=lambda p: CF.read_protected(p, owners=(0, EUID)), serve=serve_fn)
    return tgt


seen = {}


def fake_serve(node, cfg, stop, *, verify_identity, **kw):
    seen.update(node=node, cfg=cfg, verify=verify_identity, phase=None, kw=kw)
    verify_identity()                      # the node's A20 check, as forgesched.serve calls it before a dispatch
    while not stop.wait(1.0):
        pass


w = sched_world()
code, sx = sched_run(w, stop_after=2, target_fn=target_with(fake_serve))
cfg = seen.get("cfg")
C.check("scheduler target: ready, served until SIGTERM, then stopping (exit 0)",
        (code, w.status()["phase"], ("target", "scheduler") in sx.calls), (EXIT_STOPPED, "stopping", True))
C.check("scheduler target: the autonomous configuration (session scheduler, gateway in <ipc> with the ops gid, container "
        "backend, no adapter, the root-owned operators file, state in <state>)",
        (cfg.session, cfg.socket_path, cfg.socket_gid, cfg.backends, cfg.adapters, cfg.operators_file, cfg.state_dir,
         dict(cfg.operators)),
        ("scheduler", w.lay.ipc_dir + "/sched.sock", w.cfg["ops"]["gid"], ("container",), {}, w.lay.operators_config,
         w.lay.state_dir, {w.cfg["operator"]["uid"]: frozenset({"operator", "approver"})}))
C.check("scheduler target: the node handed over is the service's checked node", seen["node"] is sx.node, True)
C.check("scheduler target: verify_identity is the A20 runtime check (one call at ready, one from the target)",
        sum(1 for c in sx.calls if isinstance(c, tuple) and c[0] == "runtime_identity"), 2)
C.check("scheduler target: ... and the image-store check (one at ready, one before the dispatch)",
        sum(1 for c in sx.calls if isinstance(c, tuple) and c[0] == "image_store"), 2)
C.check("scheduler target: the status capabilities keep runtime_image_store beside the wiring pieces",
        (w.status().get("capabilities") or {}).get("runtime_image_store"), "ok")
C.check("scheduler target: ... and the egress guard (one at ready, one before the dispatch)",
        sum(1 for c in sx.calls if isinstance(c, tuple) and c[0] == "egress_guard"), 2)
# the guard is lost after ready (its status removed by the root check, or gone stale): the next dispatch is refused
w = sched_world()
code, sx = sched_run(w, stop_after=2, target_fn=target_with(fake_serve), guard=[None, "status_missing"])
C.check("egress guard: a guard lost after ready -> the next dispatch is refused egress_guard_unverified, exit 0",
        (code, w.status()["phase"], w.status()["code"], w.status()["reason"]),
        (EXIT_STOPPED, "refused", "egress_guard_unverified", "status_missing"))
C.check("egress guard: ... before A20 is asked again (one A20 call, at ready)",
        sum(1 for c in sx.calls if isinstance(c, tuple) and c[0] == "runtime_identity"), 1)
# WF-008C §7.58: the daemon restarted while the node serves. Before every dispatch the runtime must be continuous with a
# running epoch canary: a restarted daemon with the same identity gets its new epoch there and the dispatch proceeds; one
# that is not back yet is Transient (exit 75, the service manager restarts the node into its runtime wait); a definite
# continuity loss refuses. Probes: the startup wait, the check at ready, then the one before the dispatch.
w = sched_world()
code, sx = sched_run(w, stop_after=2, target_fn=target_with(fake_serve), probes=[cont(), cont(), cont(epoch=None)])
C.check("dispatch after a same-identity daemon restart: one new epoch, then the dispatch proceeds (served until SIGTERM)",
        (code, w.status()["phase"], rotations(sx)), (EXIT_STOPPED, "stopping", [("rotate_epoch", True)]))
w = sched_world()
code, sx = sched_run(w, stop_after=2, target_fn=target_with(fake_serve), probes=[cont(), cont()])
C.check("dispatch with the epoch canary running: the runtime is probed, nothing rotated (negative control)",
        (code, rotations(sx), len(sx.probe_times)), (EXIT_STOPPED, [], 3))
for desc, probe, rot, want in (
        ("the daemon not back yet", cont("unknown", "daemon_unavailable"), None,
         (EXIT_TRANSIENT, "runtime_unavailable", "runtime_unavailable", "runtime_waiting")),
        ("the epoch cannot be started yet", cont(epoch=None), [WorkerError("timeout", "rt.lock held", {})],
         (EXIT_TRANSIENT, "runtime_unavailable", "runtime_unavailable", "epoch_unavailable")),
        ("another daemon on the socket", cont("unknown", "daemon_id_changed"), None,
         (EXIT_STOPPED, "refused", "runtime_unavailable", "continuity_lost")),
        ("a look-alike canary", cont(epoch=None), [WorkerError("ownership_mismatch", "nonce", {})],
         (EXIT_STOPPED, "refused", "runtime_unavailable", "epoch_unavailable"))):
    w = sched_world()
    served = []

    def serving(node, cfg, stop, *, verify_identity, **kw):
        verify_identity()
        served.append(1)                     # reached only when the check passed: the dispatch would proceed
    code, sx = sched_run(w, stop_after=None, target_fn=target_with(serving), probes=[cont(), cont(), probe], rotations=rot)
    st = w.status()
    C.check("dispatch, %s: %s" % (desc, "/".join(map(str, want[1:]))), (code, st["phase"], st["code"], st["reason"]), want)
    C.check("dispatch, %s: nothing dispatched" % desc, served, [])
# QE (4f2c559) item 1: the check at ready (the second probe) finds the daemon gone right after the wait: exit 75, the
# consecutive-failure count raised, never ready
w = sched_world()
code, sx = sched_run(w, stop_after=None, target_fn=target_with(fake_serve), probes=[cont(), cont("unknown", "daemon_unavailable")])
st = w.status()
C.check("the check at ready: the daemon gone after the wait -> exit 75 runtime_unavailable, failures 1, the target never runs",
        (code, st["phase"], st["code"], st["reason"], st["failures"], called(sx, "target")),
        (EXIT_TRANSIENT, "runtime_unavailable", "runtime_unavailable", "runtime_waiting", 1, False))
# QE item 4: the probe itself raises at dispatch (a transient error, or the runtime retired meanwhile)
for desc, exc, want in (("a probe error", WorkerError("unverifiable", "socket", {}),
                         (EXIT_TRANSIENT, "runtime_unavailable", "runtime_unavailable", "runtime_unverified")),
                        ("the runtime retired", WorkerError("runtime_retired", "retired", {}),
                         (EXIT_STOPPED, "refused", "runtime_unavailable", "retired"))):
    w = sched_world()
    code, sx = sched_run(w, stop_after=None, target_fn=target_with(fake_serve), probes=[cont(), cont(), exc])
    st = w.status()
    C.check("dispatch, %s from the probe: %s" % (desc, "/".join(map(str, want[1:]))),
            (code, st["phase"], st["code"], st["reason"]), want)
# ... through the real dispatch wrapper (forgesched.serve.guarded -> DispatchRefused), as production calls it: the epoch's
# Transient stays transient (exit 75), it is not turned into a permanent identity refusal.
from forgesched import serve as FSV


def guarded_serve(node, cfg, stop, *, verify_identity, **kw):
    import threading
    dispatch, refused = FSV.guarded(lambda task: True, verify_identity, threading.Event(), lambda: None)
    dispatch("task-1")
    if refused:
        raise FSV.DispatchRefused(refused[0])


w = sched_world()
code, sx = sched_run(w, stop_after=None, target_fn=target_with(guarded_serve),
                     probes=[cont(), cont(), cont("unknown", "daemon_unavailable")])
st = w.status()
C.check("through forgesched.serve.guarded: a daemon not back yet before a dispatch is exit 75 runtime_unavailable "
        "(not refused identity_unverifiable)", (code, st["phase"], st["code"], st["reason"]),
        (EXIT_TRANSIENT, "runtime_unavailable", "runtime_unavailable", "runtime_waiting"))
w = sched_world()
code, sx = sched_run(w, stop_after=None, target_fn=target_with(guarded_serve), probes=[cont(), cont(), cont(epoch=None)])
C.check("through forgesched.serve.guarded: a restarted daemon gets its epoch and the dispatch passes",
        (code, rotations(sx)), (EXIT_STOPPED, [("rotate_epoch", True)]))
# the store changes after ready (e.g. the runtime restarted with another configuration): the next dispatch is refused
w = sched_world()
code, sx = sched_run(w, stop_after=2, target_fn=target_with(fake_serve), store=[STORE_CLASSIC, STORE_CONTAINERD])
C.check("image store: a store that is no longer classic before a dispatch -> refused image_store_unsupported (nothing "
        "dispatched), exit 0", (code, w.status()["phase"], w.status()["code"], w.status()["reason"]),
        (EXIT_STOPPED, "refused", "image_store_unsupported", "containerd_snapshotter"))

for desc, exc, want in (
        ("the identity check refused while serving",
         SSV.DispatchRefused(SV.Refusal("identity_conflict", "runtime_identity")), ("identity_conflict", "runtime_identity")),
        ("an unexpected failure of the identity check", SSV.DispatchRefused(OSError("proc gone")),
         ("identity_unverifiable", "runtime_identity")),
        ("the runner session refused on this node",
         SchedError("capability_unavailable", "x", {}), ("profile_mismatch", "capability_unavailable")),
        ("the scheduler identity refused", SchedError("identity_mismatch", "x", {}), ("identity_conflict", "identity_mismatch")),
        ("unsafe scheduler state", SchedError("state_unsafe", "x", {}), ("install_unsafe", "state_unsafe")),
        ("an unsafe gateway place", SchedError("gateway_unsafe", "x", {}), ("install_unsafe", "gateway_unsafe")),
        ("an invalid operators file", SchedError("config_invalid", "x", {}), ("config_invalid", "config_invalid")),
        ("an unusable store", SchedError("store_unavailable", "x", {}), ("install_unsafe", "store_unavailable")),
        ("an unknown scheduler code", SchedError("internal_error", "x", {}), ("config_invalid", "internal_error"))):
    def boom(node, cfg, stop, *, verify_identity, _e=exc, **_kw):
        raise _e
    w = sched_world()
    code, sx = sched_run(w, stop_after=None, target_fn=target_with(boom))
    C.check("scheduler target: %s -> phase refused %s, exit 0 (permanent)" % (desc, want),
            (code, w.status()["phase"], w.status()["code"], w.status()["reason"]), (EXIT_STOPPED, "refused") + want)

w = sched_world()


def held(node, cfg, stop, *, verify_identity, **_kw):
    raise SchedError("scheduler_active", "another scheduler owns this state dir", {})


code, sx = sched_run(w, stop_after=None, target_fn=target_with(held))
C.check("scheduler target: a held sched.lock (an administrator's upgrade child) is transient: exit 75, "
        "phase scheduler_unavailable", (code, w.status()["phase"], w.status()["code"]),
        (EXIT_TRANSIENT, "scheduler_unavailable", "not_quiescent"))
C.check("doctor accepts the scheduler_unavailable phase", "scheduler_unavailable" in DR.PHASES, True)

w = sched_world()
os.chmod(w.lay.operators_config, 0o666)
code, sx = sched_run(w, stop_after=None, target_fn=target_with(fake_serve))
C.check("scheduler target: a group/other-writable operators.json is never read (refused before serving)",
        (code, w.status()["phase"], w.status()["code"]), (EXIT_STOPPED, "refused", "install_unsafe"))
w = sched_world()
os.unlink(w.lay.operators_config)
code, sx = sched_run(w, stop_after=None, target_fn=target_with(fake_serve))
C.check("scheduler target: a missing operators.json refuses config_invalid",
        (code, w.status()["phase"], w.status()["code"]), (EXIT_STOPPED, "refused", "config_invalid"))
w = sched_world()
with open(w.lay.operators_config, "w") as f:
    json.dump({"operators": [{"uid": w.cfg["operator"]["uid"], "user": "op"}]}, f)
code, sx = sched_run(w, stop_after=None, target_fn=target_with(fake_serve))
C.check("scheduler target: the pre-T12 operators.json shape (uid + user, no roles) is refused config_invalid",
        (code, w.status()["phase"], w.status()["code"]), (EXIT_STOPPED, "refused", "config_invalid"))
w = sched_world()
with open(w.lay.operators_config, "w") as f:
    json.dump({"operators": [{"uid": w.cfg["operator"]["uid"], "roles": ["operator"]},
                             {"uid": w.cfg["service"]["uid"], "roles": ["operator", "approver"]}]}, f)
served = []
code, sx = sched_run(w, stop_after=None, target_fn=target_with(lambda *a, **k: served.append(1)))
C.check("scheduler target: the service uid listed as an operator is refused config_invalid before serving (S-1)",
        (code, w.status()["phase"], w.status()["code"], served), (EXIT_STOPPED, "refused", "config_invalid", []))

T.cleanup(ROOT)
C.done()
