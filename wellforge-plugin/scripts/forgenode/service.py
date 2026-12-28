"""The service entrypoint, run as the service identity (WF-008B specs/20261211-autonomous-deployment/plan.md §6, §5.4,
§8, §10; spec AC-4, AC-6, AC-8, AC-10; decisions A1, review B3/B4, N2/N4).

`forge-node.py service --config <deployment.json> [--credentials-fd N | --refused <code>]` calls `main(argv)` after the
CLI's first stage. In order:

0. `--refused <code>` (from the macOS bootstrap, B3): write `phase: refused` and exit 0. Nothing else runs, and nothing is
   written to stderr (it is still the root-only bootstrap log, N2).
1. macOS: reopen stdout/stderr onto `<logs>/service.log` (service-owned) before any output (N2); Linux keeps journald.
   Read the root-owned configuration and `<rel>/release.json`; run the WF-008A second-stage closure with the recorded
   paths (the release's pinned interpreter, the layout's git, the release, state, IPC and, on macOS, Lima).
2. The `Vault` (§5.4): the bootstrap's pipe on macOS (`--credentials-fd`), systemd's `$CREDENTIALS_DIRECTORY` on Linux.
   `CREDENTIALS_DIRECTORY` is the ONLY environment variable read (the closure check scans the environment for forbidden
   loader variables, WF-008A, and reads no value). On Linux a declared slot that is not stored (never set, or removed with
   `credential remove`) is NOT a refusal (WF-008C, installed-node integration closure): the service starts with the slots
   that are loaded, the status file names the missing ones (`credentials_missing`), and only an attempt that needs a
   missing slot is refused `credential_unavailable`. A value that is present but unusable still refuses the service.
3. WF-008A `node.load`; the profile must be `autonomous_isolated` (`profile_mismatch`); `check_invocation(session=
   "scheduler", unattended=True)`; `node.json` must name the configured identities and interpreter; the binding check.
4. The bounded runtime wait: the runtime recorded in `node.json` for the configured socket, opened through the WF-008A ledger
   (`runtime.Runtime.open`), probed with `check_continuity` (endpoint policy and peer, daemon ID, sentinel, data-root
   evidence) until `continuous` or `runtime.wait_s` passes. `waiting_runtime` first; on timeout `runtime_unavailable` with
   the consecutive-failure count kept in the status file (N4), exit 75. WF-008C §7.58: a continuous runtime whose epoch
   canary no longer runs (the daemon restarted with the same identity: a guard restart, a host reboot) gets its next
   epoch here (`Runtime.rotate_epoch`, under rt.lock with continuity) before `ready`; a transient failure keeps waiting, a
   definite one refuses `runtime_unavailable`. The same check runs before every dispatch: a daemon not back yet, or an
   epoch that cannot be started yet, is exit 75 (`runtime_unavailable`), never a dispatch.
4b. Linux (A20): the KERNEL credentials of the node, not its configuration. At start, before the release is read, this
   process's own `/proc/self/status` must be exactly the service uid/gid, no supplementary group but the service gid, no
   capability, initial user namespace (`identity_conflict` `service_credential`). Once the runtime is continuous and before
   `ready`, `forgenode.runtimeid` must find the node service, the user manager, rootlesskit, dockerd and containerd present
   and every in-scope process clean - user-namespace processes only within the account's subordinate ranges - else
   `identity_conflict` `runtime_identity` (`identity_unverifiable` when /proc cannot be read). Both are permanent refusals:
   a membership or a PAM change needs an administrator, not a restart. The target gets the same check as
   `NodeContext.verify_identity` (WF-009 T12: before every dispatch).
4c. Linux (WF-008C amendment, 2026-12-14): the runtime's EFFECTIVE image store, from its daemon's own `/info`
   (`forgenode.imagestore.require`): only the classic store (overlay2, no containerd snapshotter), else
   `image_store_unsupported` with the closed reason (an unreachable daemon gets one re-check). Run after 4b, before
   `ready`, and again before every dispatch inside `verify_identity`; `capabilities.runtime_image_store` names it.
5. `phase: ready`, then the configured target (`NodeContext`, the WF-009 hook, §10):
   * `scheduler` (WF-008B T12): WF-009's scheduler in the `scheduler` session (`forgesched.autonomous`): recovery before
     any dispatch, the gateway at `<ipc>/sched.sock` (ops group, 0660) authorizing the kernel peer uid against the
     root-owned `operators.json`, and `verify_identity` before EVERY dispatch. Its refusals are permanent (`phase:
     refused`); a held `sched.lock` (an administrator's upgrade child) is transient (`scheduler_unavailable`, exit 75).
     WF-008C (G-A): the scheduler gets the node's production wiring (`forgenode.wiring.build`): the container execution
     config, the controlled-egress probe, the vault reader, the A1 record reader and the execution adapters, each from
     root-owned deployment state; a missing or invalid piece refuses that capability only, is logged with its fix and
     named in the status file (`capabilities`), and `doctor` prints the action;
   * `none`: an idle node (no dispatch, no recovery, no scheduling) until SIGTERM.
   Either way SIGTERM ends it: `stopping`, exit 0. The dispatch path is imported only inside the `scheduler` target.

Exit codes (layout): 0 stopped or permanently refused (`phase: refused`, A1), 75 transient (runtime wait timed out), 70
internal (an unexpected exception: one classified line, never a traceback, which could quote data).

The status file `<ipc>/status.json` (`wellforge-node-status/1`) is replaced atomically, mode 0640, by this process only. It
holds names and closed words, never a value; with the synthetic proof slot `WELLFORGE_PROOF_TOKEN` declared it also holds
that value's sha256 (the D2 proof, §5.3, reads it). Every OS effect goes through a `seams` object (`RealSeams` in
production; the suite passes fakes in-process). There is no flag, variable or configuration key that changes behaviour.
"""
from __future__ import annotations

import hashlib
import json
import os
import signal
import stat
import sys
import threading
import time
from dataclasses import dataclass, field

from . import config as CF
from .errors import CODES, NodeError
from .layout import (CLOUD_CONNECTED, EXIT_INTERNAL, EXIT_STOPPED, EXIT_TRANSIENT, LIMA_INSTANCE, STATUS_SCHEMA,
                     Layout)

PROFILE = "autonomous_isolated"
PROOF_SLOT = "WELLFORGE_PROOF_TOKEN"       # proof.PROOF_SLOT; not imported (proof.py pulls in more than the service needs)
CREDENTIALS_ENV = "CREDENTIALS_DIRECTORY"
POLL_S = 2.0                               # runtime probe interval inside the bounded wait
STOP_SLICE_S = 1.0
MAX_STATUS = 64 * 1024
MAX_RELEASE = 1 << 20
STATUS_NAME = "status.json"
LOG_NAME = "service.log"
# Continuity reasons that a restarting runtime can show (the VM or the rootless daemon is still coming up): keep polling.
# Anything else (another daemon ID, a missing or changed sentinel, changed data-root evidence, another endpoint) means the
# socket does not lead to the registered runtime: a restart cannot fix it, an administrator must (WF-008A retire/register).
TRANSIENT_REASONS = frozenset({"daemon_unavailable", "canary_unverified", "sentinel_unverified", "data_root_unverifiable"})
_WORKER_TO_NODE = {"identity_mismatch": "identity_conflict", "node_identity_mismatch": "identity_conflict",
                   "unverifiable": "identity_unverifiable", "fs_unsafe_path": "install_unsafe",
                   "closure_unverified": "closure_unverified", "capability_unavailable": "profile_mismatch",
                   "runtime_retired": "runtime_unavailable"}


class Refusal(Exception):
    """A permanent refusal: `phase: refused`, exit 0 (A1). `reason` is a closed word (doctor prints `[a-z][a-z0-9_]*`)."""

    def __init__(self, code, reason):
        super().__init__("%s (%s)" % (code, reason))
        self.code = code if code in CODES else "config_invalid"
        self.reason = reason


def _from_node_error(e, default_reason):
    reason = e.detail.get("reason") if isinstance(e.detail.get("reason"), str) else default_reason
    return Refusal(e.code, reason)


def _from_worker(e, *, default="install_unsafe", reason=None):
    d = getattr(e, "detail", None) or {}
    r = reason or d.get("reason") or d.get("layer") or getattr(e, "code", None) or "unexpected"
    return Refusal(_WORKER_TO_NODE.get(getattr(e, "code", None), default), str(r))


def data_root_path(layout):
    return layout.runtime_data_root          # layout.py: the one definition install.py registers


def utc_stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


# ── the stop flag (SIGTERM) ──────────────────────────────────────────────────────────────────────────
class StopFlag:
    """Set by SIGTERM. `wait(t)` sleeps at most `t` seconds and returns True once stopping."""

    def __init__(self):
        self._ev = threading.Event()
        self._prev = None

    def install(self):
        self._prev = signal.signal(signal.SIGTERM, lambda signum, frame: self._ev.set())

    def restore(self):
        if self._prev is not None:
            signal.signal(signal.SIGTERM, self._prev)
            self._prev = None

    def is_set(self):
        return self._ev.is_set()

    def set(self):
        """Stop from inside (the scheduler target after an identity refusal), as SIGTERM would."""
        self._ev.set()

    def wait(self, seconds):
        return self._ev.wait(max(0.0, seconds))


# ── the status file (plan §6 step 5) ─────────────────────────────────────────────────────────────────
class StatusWriter:
    """`<ipc>/status.json`. `failures` is the consecutive `runtime_unavailable` count carried over from the previous file
    (N4); `credentials` are the LOADED slot names; `proof` is the proof slot's sha256 when that slot is declared."""

    def __init__(self, ipc_dir, *, pid, wall, owners=None, allow_sticky=False):
        self.ipc_dir, self.pid, self.wall = ipc_dir, pid, wall
        self.owners, self.allow_sticky = owners, allow_sticky
        self.release_id = None
        self.credentials = ()
        self.credentials_missing = ()          # declared slots the service manager did not load (WF-008C: not a refusal)
        self.capabilities = None               # the scheduler's wiring summary {capability: "ok" | "<state>:<reason>"}
        self.proof_sha256 = None
        self.failures = self._previous_failures()
        self.last = None

    def _open_dir(self):
        from forgeworker import fs
        return fs.open_dir_chain(self.ipc_dir, owners=self.owners, allow_sticky=self.allow_sticky)

    def _previous_failures(self):
        """The previous file's count, or 0. A file that is not ours, malformed or absent counts as 0: the count is a
        report for `doctor`, never a decision input."""
        try:
            dfd = self._open_dir()
        except Exception:  # noqa: BLE001
            return 0
        try:
            fd = os.open(STATUS_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
        except OSError:
            os.close(dfd)
            return 0
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_size > MAX_STATUS:
                return 0
            rec = json.loads(os.read(fd, MAX_STATUS + 1).decode("utf-8"))
            f = rec.get("failures") if isinstance(rec, dict) and rec.get("schema") == STATUS_SCHEMA else None
            return f if isinstance(f, int) and not isinstance(f, bool) and 0 <= f < 2 ** 31 else 0
        except (OSError, ValueError, UnicodeDecodeError):
            return 0
        finally:
            os.close(fd)
            os.close(dfd)

    def record(self, phase, code=None, reason=None):
        rec = {"schema": STATUS_SCHEMA, "phase": phase, "code": code, "reason": reason, "since": utc_stamp(self.wall()),
               "release_id": self.release_id, "pid": self.pid, "credentials": sorted(self.credentials),
               "cloud_connected": CLOUD_CONNECTED, "failures": self.failures}
        if self.proof_sha256 is not None:
            rec["proof"] = {"sha256": self.proof_sha256}
        if self.credentials_missing:
            rec["credentials_missing"] = sorted(self.credentials_missing)
        if self.capabilities is not None:
            rec["capabilities"] = dict(sorted(self.capabilities.items()))
        return rec

    def write(self, phase, code=None, reason=None):
        from forgeworker import fs
        rec = self.record(phase, code, reason)
        data = (json.dumps(rec, sort_keys=True, indent=1) + "\n").encode("utf-8")
        try:
            dfd = self._open_dir()
        except Exception as e:  # noqa: BLE001 - WorkerError(fs_unsafe_path) or OSError: one refusal
            raise NodeError("install_unsafe", "the IPC directory %s is not usable: %s" % (self.ipc_dir, e),
                            "run as root: forge-node verify", {"reason": "ipc_unusable"}) from None
        try:
            fs.write_file_durable(dfd, STATUS_NAME, data, 0o640)
        except OSError as e:
            raise NodeError("install_unsafe", "the status file cannot be written: %s" % e.strerror,
                            "run as root: forge-node verify", {"reason": "status_unwritable"}) from None
        finally:
            os.close(dfd)
        self.last = rec
        return rec


# ── the WF-009 hook (plan §10) ───────────────────────────────────────────────────────────────────────
@dataclass
class NodeContext:
    """What a target gets. WF-009's scheduler (after integration) takes credentials from `vault`, never from a login."""
    node: object
    vault: object = field(repr=False)
    ipc_dir: str
    status: StatusWriter = field(repr=False)
    runtime: object                         # the opened WF-008A `Runtime` (its recorded endpoint and continuity)
    layout: Layout = field(repr=False)
    config: dict = field(repr=False)
    stop: object = field(repr=False)
    verify_identity: object = field(default=None, repr=False)   # Linux: () -> None or raises Refusal (A20; T12 calls it)
    log: object = field(default=None, repr=False)               # (outcome, code, reason) -> one service log line


def target_none(ctx):
    """An idle node: stay up, dispatch nothing, recover nothing, until SIGTERM."""
    while not ctx.stop.wait(STOP_SLICE_S):
        pass
    return EXIT_STOPPED


# WF-009 scheduler refusals -> the node's closed codes. A held `sched.lock` (an administrator's upgrade child) is transient.
_SCHED_TO_NODE = {"config_invalid": "config_invalid", "config_missing": "config_invalid", "state_unsafe": "install_unsafe",
                  "gateway_unsafe": "install_unsafe", "identity_mismatch": "identity_conflict",
                  "unverifiable": "identity_unverifiable", "capability_unavailable": "profile_mismatch",
                  "schema_incompatible": "schema_incompatible", "node_identity_mismatch": "identity_conflict",
                  "store_unavailable": "install_unsafe"}
TRANSIENT_SCHED = frozenset({"scheduler_active"})


class Transient(Exception):
    """The target cannot serve yet; the service exits 75 so the service manager retries (bounded by its own limits).
    `phase`/`code` are what the status file records (default: the scheduler's `scheduler_unavailable`/`not_quiescent`;
    the runtime's epoch check before a dispatch records `runtime_unavailable`)."""

    def __init__(self, reason, phase="scheduler_unavailable", code="not_quiescent"):
        super().__init__(reason)
        self.reason = reason
        self.phase = phase
        self.code = code


def runtime_id_of(ctx):
    """The registered runtime the service opened (its WF-008A ledger id), else the one `node.json` records for the socket."""
    rid = getattr(ctx.runtime, "runtime_id", None)
    if isinstance(rid, str) and rid:
        return rid
    from .wiring import registered_runtime
    return registered_runtime(getattr(ctx.node, "record", None), ctx.config)


def target_scheduler(ctx, *, read_protected=None, serve=None, owners=(0,), state_owners=None, allow_sticky=False,
                     wiring=None):
    """WF-009's scheduler in the `scheduler` session (WF-008B T12, plan §10, AC-8, AC-11): `forgesched.autonomous`, with the
    gateway at `<ipc>/sched.sock` (ops group, 0660), the root-owned `operators.json`, recovery before any dispatch and the
    A20 identity check (`ctx.verify_identity`) before every dispatch. Imported here, lazily: the service reaches the
    dispatch path only through this target. Refusals map to the node's closed codes (`Refusal`).
    WF-008C (G-A): the node's production wiring (`forgenode.wiring.build`) is injected into the configuration and the
    adapters it refused are offered as refusals. `owners`/`state_owners`/`allow_sticky`/`wiring` are test seams (a
    staging root's owners); production passes none of them."""
    from forgesched import SchedError
    from forgesched import autonomous as AU
    from forgesched import serve as SV
    from . import config as CF
    from . import wiring as WR
    lay = ctx.layout
    try:
        w = (wiring or WR.build)(lay, ctx.config, runtime_id=runtime_id_of(ctx), vault=ctx.vault, owners=owners,
                                 state_owners=state_owners, allow_sticky=allow_sticky)
        _report_wiring(ctx, w)
        cfg = AU.configure(state_dir=lay.state_dir, ipc_dir=lay.ipc_dir, ops_gid=ctx.config["ops"]["gid"],
                           service_uid=ctx.config["service"]["uid"], operators_file=lay.operators_config,
                           read_protected=read_protected or CF.read_protected, **w.configure_kwargs())
        (serve or AU.serve)(ctx.node, cfg, ctx.stop, verify_identity=ctx.verify_identity, refused=dict(w.refused))
    except SV.DispatchRefused as e:
        cause = e.cause
        if isinstance(cause, (Refusal, Transient)):     # a Transient: the runtime's epoch check (§7.58), exit 75
            raise cause from None
        raise Refusal("identity_unverifiable", "runtime_identity") from None
    except SchedError as e:
        if e.code in TRANSIENT_SCHED:
            raise Transient(e.code) from None
        raise Refusal(_SCHED_TO_NODE.get(e.code, "config_invalid"), e.code) from None
    return EXIT_STOPPED


def _report_wiring(ctx, w):
    """Each capability that is not ready: one log line with its fix (closed words and the fixed action text, never a value),
    and the closed summary in the status file (`capabilities`), rewritten while `ready`."""
    log = getattr(ctx, "log", None)
    for p in w.problems():
        if log is not None:
            log("capability", p["name"], "%s:%s -> %s" % (p["state"], p["reason"], p.get("action") or "see forge-node doctor"))
    # merged: the service's own pieces (WF-008C amendment: `runtime_image_store`, checked before `ready`) stay named
    ctx.status.capabilities = dict(ctx.status.capabilities or {}, **w.summary())
    ctx.status.write("ready")


TARGETS = {"none": target_none, "scheduler": target_scheduler}
assert set(TARGETS) == set(CF.TARGETS), "every configurable target has exactly one implementation"


# ── the real OS ──────────────────────────────────────────────────────────────────────────────────────
class RealSeams:
    """The real OS and the real WF-008A calls. Nothing here decides anything."""
    root = ""

    @property
    def platform(self):
        return "linux" if sys.platform.startswith("linux") else sys.platform

    @property
    def environ(self):
        return os.environ

    getpid = staticmethod(os.getpid)
    monotonic = staticmethod(time.monotonic)
    wall = staticmethod(time.time)
    status_owners = None                     # fs default: root and the effective uid
    status_allow_sticky = False

    @staticmethod
    def new_stop():
        return StopFlag()

    @staticmethod
    def load_config(path):
        return CF.load(path, owners=(0,))

    @staticmethod
    def read_release(path):
        return json.loads(CF.read_protected(path, owners=(0,), max_bytes=MAX_RELEASE).decode("utf-8"))

    @staticmethod
    def reopen_logs(logs_dir):
        """stdout and stderr onto `<logs>/service.log`: owner-only, regular, one link, in the owner-only logs directory."""
        from forgeworker import fs
        dfd = fs.open_dir_chain(logs_dir, private_leaf=True)
        try:
            fd = fs.open_file_at(dfd, LOG_NAME, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        finally:
            os.close(dfd)
        try:
            for target in (1, 2):
                os.dup2(fd, target)
        finally:
            os.close(fd)

    def closure(self, layout, release, paths, lima):
        from forgeworker import closure as CL
        return CL.second_stage(CL.Policy(), interpreter=layout.python(release["python_version"]), git=layout.git,
                               git_exec_path=layout.git_exec_path, env=self.environ, paths=paths, lima=lima)

    @staticmethod
    def vault_from_fd(fd, names):
        from .secrets import Vault
        return Vault.from_fd(fd, names=names)

    @staticmethod
    def vault_from_directory(path, names):
        from .secrets import Vault
        return Vault.from_credentials_directory(path, names=names, missing_ok=True)

    @staticmethod
    def self_credential():
        from . import runtimeid as RI
        return RI.self_credential()

    @staticmethod
    def target(name):
        return TARGETS[name]

    @staticmethod
    def runtime_identity(uid, gid, user):
        from . import runtimeid as RI
        from .services import NODE_UNIT
        return RI.verify(uid=uid, gid=gid, user=user, node_unit=NODE_UNIT)

    @staticmethod
    def egress_guard(uid):
        from . import egressguard as EG
        return EG.read_status(time.time(), uid)

    @staticmethod
    def image_store(runtime):
        """What the registered runtime's daemon reports on /info (forgenode.imagestore.observe; read-only, no lock)."""
        from . import imagestore as IS
        try:
            client = runtime.client()
        except Exception as e:  # noqa: BLE001 - the recorded endpoint cannot be used: not verified
            return {"reachable": False, "error": IS._error_word(e)}
        return IS.observe(client)

    @staticmethod
    def autonomous_refusal(platform):
        from forgeworker import support as SUP
        return SUP.autonomous_refusal(platform)

    @staticmethod
    def load_node(state_dir):
        from forgeworker import node as N
        return N.load(state_dir)

    @staticmethod
    def check_invocation(node):
        from forgeworker import node as N
        return N.check_invocation(node, session="scheduler", unattended=True)

    @staticmethod
    def check_binding(node):
        return node.check_binding()

    @staticmethod
    def open_runtime(state_dir, runtime_id, data_root_reader):
        from forgeworker import runtime as R
        return R.Runtime.open(state_dir, runtime_id, data_root_reader=data_root_reader)

    @staticmethod
    def probe_runtime(runtime):
        return runtime.check_continuity()

    @staticmethod
    def rotate_epoch(runtime):
        return runtime.rotate_epoch()

    @staticmethod
    def stderr(text):
        try:
            os.write(2, text.encode("utf-8", "replace"))
        except OSError:
            pass


# ── the entrypoint ───────────────────────────────────────────────────────────────────────────────────
class _Run:
    """One service run: the seams, the layout, the status writer and whether stderr is ours yet (N2)."""

    def __init__(self, sx, layout):
        self.sx, self.layout = sx, layout
        self.logging = layout.platform == "linux"     # journald from the start; macOS only after the reopen
        self.status = StatusWriter(layout.ipc_dir, pid=sx.getpid(), wall=sx.wall, owners=sx.status_owners,
                                   allow_sticky=sx.status_allow_sticky)

    def line(self, outcome, code, reason):
        if self.logging:
            self.sx.stderr("wellforge-node service: %s code=%s reason=%s\n" % (outcome, code, reason))

    def refuse(self, r):
        """`phase: refused`, exit 0. If even the status file cannot be written, the refusal still exits 0 (a restart
        would only repeat it); the log line says why."""
        try:
            self.status.write("refused", r.code, r.reason)
        except NodeError as e:
            self.line("refused", r.code, "%s;status_%s" % (r.reason, e.detail.get("reason", "unwritable")))
            return EXIT_STOPPED
        self.line("refused", r.code, r.reason)
        return EXIT_STOPPED


def _parse(argv, layout):
    """{"fd": int|None, "refused": code|None}. `--config` must name the layout's deployment.json (the path is fixed)."""
    args = list(argv or ())
    if len(args) % 2:
        raise Refusal("config_invalid", "argv")
    pairs = {}
    for k, v in zip(args[::2], args[1::2]):
        if k not in ("--config", "--credentials-fd", "--refused") or k in pairs:
            raise Refusal("config_invalid", "argv")
        pairs[k] = v
    if pairs.get("--config") != layout.node_config or ("--credentials-fd" in pairs and "--refused" in pairs):
        raise Refusal("config_invalid", "argv")
    fd = None
    if "--credentials-fd" in pairs:
        raw = pairs["--credentials-fd"]
        if layout.platform != "darwin" or not raw.isdigit() or len(raw) > 6 or int(raw) < 3 or raw != str(int(raw)):
            raise Refusal("config_invalid", "credentials_fd")
        fd = int(raw)
    refused = pairs.get("--refused")
    if refused is not None and refused not in CODES:
        refused = "config_invalid"
    return {"fd": fd, "refused": refused}


def main(argv, *, seams=None):
    """The exit code: 0 stopped or refused, 75 transient, 70 internal."""
    sx = seams if seams is not None else RealSeams()
    run = None
    try:
        try:
            layout = Layout(sx.platform, root=sx.root)
        except NodeError:
            return EXIT_STOPPED                        # unsupported platform: deterministic, nothing to write to
        run = _Run(sx, layout)
        return _main(argv, run)
    except Exception:  # noqa: BLE001 - an unexpected bug: no traceback (it could quote data), one line, restartable
        if run is not None:
            run.line("internal", "internal", "unexpected")
        return EXIT_INTERNAL


def _main(argv, run):
    sx, lay = run.sx, run.layout
    try:
        args = _parse(argv, lay)
    except Refusal as r:
        return run.refuse(r)

    # 0. the bootstrap's refusal (B3): record it, nothing else
    if args["refused"] is not None:
        try:
            run.status.release_id = sx.load_config(lay.node_config)["release_id"]
        except NodeError:
            pass
        return run.refuse(Refusal(args["refused"], "bootstrap"))

    # 1. our own log (N2), the configuration, the release, the closure
    if lay.platform == "darwin":
        try:
            sx.reopen_logs(lay.logs_dir)
        except Exception as e:  # noqa: BLE001 - WorkerError/OSError: nothing may reach the bootstrap log
            return run.refuse(_from_worker(e, reason="service_log"))
        run.logging = True
    try:
        cfg = sx.load_config(lay.node_config)
    except NodeError as e:
        return run.refuse(_from_node_error(e, "config"))
    if cfg["platform"] != lay.platform:
        return run.refuse(Refusal("config_invalid", "platform"))
    why = sx.autonomous_refusal(lay.platform)       # A19: no autonomous service where it is not supported (macOS: deferred)
    if why is not None:
        return run.refuse(Refusal("unsupported_platform", why["reason"]))
    run.status.release_id = cfg["release_id"]
    stop = sx.new_stop()
    stop.install()
    try:
        return _start(args, run, cfg, stop)
    finally:
        stop.restore()


def _start(args, run, cfg, stop):
    sx, lay = run.sx, run.layout
    try:
        run.status.write("starting")
    except NodeError as e:
        return run.refuse(_from_node_error(e, "status"))
    vault = rt = None
    try:
        try:
            if lay.platform == "linux":
                _check_self(sx, cfg)
            release = _release(sx, lay, cfg)
            findings = sx.closure(lay, release, _closure_paths(lay, cfg), _lima(lay, release))
            if findings:
                run.line("closure", "closure_unverified", "%d_findings" % len(findings))
                raise Refusal("closure_unverified", "findings")
            vault = _vault(sx, lay, cfg, args["fd"])
            run.status.credentials = vault.names()
            run.status.credentials_missing = tuple(n for n in CF.slot_names(cfg) if n not in vault)
            for name in run.status.credentials_missing:
                run.line("credential", "credential_unavailable", "slot_%s_not_loaded" % name)
            if PROOF_SLOT in vault:
                run.status.proof_sha256 = hashlib.sha256(
                    vault.environ([PROOF_SLOT]).get(PROOF_SLOT).encode("utf-8")).hexdigest()
            node = _node(sx, lay, cfg, release)
            rt = _open_runtime(sx, lay, cfg, node)
        except Refusal as r:
            return run.refuse(r)
        except NodeError as e:
            return run.refuse(_from_node_error(e, "refused"))

        # 4. the bounded runtime wait (N4)
        run.status.write("waiting_runtime")
        try:
            ok = _wait_runtime(sx, rt, cfg["runtime"]["wait_s"], stop, run)
        except Refusal as r:
            return run.refuse(r)
        if stop.is_set():
            return _stopping(run)
        if not ok:
            run.status.failures += 1
            run.status.write("runtime_unavailable", "runtime_unavailable", "timeout")
            run.line("transient", "runtime_unavailable", "timeout")
            return EXIT_TRANSIENT

        # 4b. the runtime's kernel credentials (A20), then its EFFECTIVE image store (WF-008C amendment): both before
        # `ready` and both again before every dispatch
        verify_identity = None
        if lay.platform == "linux":
            def verify_identity():
                _check_egress_guard(sx, cfg, run, stop)
                _check_runtime(sx, cfg, run, stop)
                _check_image_store(sx, rt, run, stop)
                _check_epoch(sx, rt, run)
            try:
                verify_identity()
            except Refusal as r:
                return run.refuse(r)
            except Transient as t:
                run.status.failures += 1
                run.status.write(t.phase, t.code, t.reason)
                run.line("transient", t.code, t.reason)
                return EXIT_TRANSIENT
            run.status.capabilities = dict(run.status.capabilities or {}, runtime_image_store="ok")

        # 5./6. ready, then the target
        run.status.failures = 0
        run.status.write("ready")
        run.line("ready", "ok", "target_%s" % cfg["target"])
        ctx = NodeContext(node=node, vault=vault, ipc_dir=lay.ipc_dir, status=run.status, runtime=rt, layout=lay,
                          config=cfg, stop=stop, verify_identity=verify_identity, log=run.line)
        try:
            sx.target(cfg["target"])(ctx)
        except Refusal as r:
            return run.refuse(r)
        except Transient as t:
            run.status.write(t.phase, t.code, t.reason)
            run.line("transient", t.code, t.reason)
            return EXIT_TRANSIENT
        return _stopping(run)
    except NodeError as e:                         # a status write failed mid-way: the IPC directory is not ours
        return run.refuse(_from_node_error(e, "status"))
    finally:
        if rt is not None:
            try:
                rt.close()
            except Exception:  # noqa: BLE001
                pass


def _check_self(sx, cfg):
    from . import runtimeid as RI
    svc = cfg["service"]
    try:
        why = RI.check_self(sx.self_credential(), uid=svc["uid"], gid=svc["gid"])
    except RI.Unverifiable:
        raise Refusal("identity_unverifiable", "service_credential") from None
    if why is not None:
        raise Refusal("identity_conflict", "service_credential")


IDENTITY_RECHECK_S = 3


def _check_runtime(sx, cfg, run, stop):
    """A20. A finding is confirmed by a second snapshot IDENTITY_RECHECK_S later before refusing: a short-lived setuid or
    file-capability helper of the runtime (newuidmap during setup, a runc at that instant) must not turn into a refusal that
    is never restarted. Anything still wrong in the second snapshot, including a new finding, refuses."""
    from . import runtimeid as RI
    svc = cfg["service"]
    try:
        res = sx.runtime_identity(svc["uid"], svc["gid"], svc["user"])
        if not res["ok"]:
            stop.wait(IDENTITY_RECHECK_S)
            res = sx.runtime_identity(svc["uid"], svc["gid"], svc["user"])
    except RI.Unverifiable:
        run.line("refused", "identity_unverifiable", "runtime_identity")
        raise Refusal("identity_unverifiable", "runtime_identity") from None
    if not res["ok"]:
        for row in res["bad"][:20]:                 # pids, kinds, process names and ids: no value can be among them
            run.line("refused", "identity_conflict", "runtime_identity " + RI.summary(row))
        for name in res["missing"]:
            run.line("refused", "identity_conflict", "runtime_identity missing_%s" % name)
        raise Refusal("identity_conflict", "runtime_identity")


GUARD_RECHECK_S = 6                              # longer than one check interval: a late tick is re-read, not fatal
GUARD_RECHECK_REASONS = ("status_missing", "status_stale")


def _check_egress_guard(sx, cfg, run, stop=None):
    """WF-008C D1 amendment (2026-12-22): the guest-local egress guard (forgenode/egressguard.py) must be proven enforced
    for this service uid, with this policy, by a root-owned status fresher than STATUS_MAX_AGE_S. Before `ready` and before
    every dispatch; never assumed. A missing or stale status is re-read once after GUARD_RECHECK_S (a late timer tick or a
    status being replaced, security re-review L3); it, and any other reason (foreign, other policy, not enforced), then
    refuses."""
    reason = sx.egress_guard(cfg["service"]["uid"])
    if reason in GUARD_RECHECK_REASONS and stop is not None:
        stop.wait(GUARD_RECHECK_S)
        reason = sx.egress_guard(cfg["service"]["uid"])
    if reason is not None:
        run.line("refused", "egress_guard_unverified", "%s -> see forge-node doctor (egress_guard)" % reason)
        raise Refusal("egress_guard_unverified", reason)


def _check_image_store(sx, rt, run, stop):
    """The runtime must run the classic image store (forgenode.imagestore.require, through /info). An unreachable daemon is
    re-asked once after DISPATCH_RECHECK_S (a restarting dockerd); any other answer refuses at once: never assumed."""
    from . import imagestore as IS
    obs = sx.image_store(rt)
    if isinstance(obs, dict) and obs.get("reachable") is False:
        stop.wait(IS.DISPATCH_RECHECK_S)
        obs = sx.image_store(rt)
    try:
        IS.require(obs)
    except NodeError as e:
        reason = e.detail.get("reason") or "unexpected"
        run.line("refused", e.code, "runtime_image_store_%s -> %s" % (reason, "see forge-node doctor (runtime_image_store)"))
        raise Refusal(e.code, reason) from None


def _stopping(run):
    run.status.write("stopping")
    run.line("stopping", "ok", "sigterm")
    return EXIT_STOPPED


def _release(sx, lay, cfg):
    path = lay.release_dir(cfg["release_id"]) + "/release.json"
    try:
        rec = sx.read_release(path)
    except NodeError as e:
        raise _from_node_error(e, "release_json")
    except (ValueError, UnicodeDecodeError):
        raise Refusal("install_unsafe", "release_json") from None
    if not isinstance(rec, dict) or rec.get("platform") != lay.platform:
        raise Refusal("install_unsafe", "release_json")
    try:
        lay.python(rec.get("python_version"))
        if lay.platform == "darwin":
            lay.lima_dir(rec.get("lima_version"))
    except (ValueError, TypeError):
        raise Refusal("install_unsafe", "release_versions") from None
    return rec


def _closure_paths(lay, cfg):
    paths = {"release": lay.release_dir(cfg["release_id"]), "node_state_dir": lay.state_dir, "ipc": lay.ipc_dir}
    if lay.platform == "darwin":
        paths["logs"] = lay.logs_dir
    return paths


def _lima(lay, release):
    if lay.platform != "darwin":
        return None
    v = release["lima_version"]
    return {"limactl": lay.limactl(v), "share": lay.lima_dir(v) + "/share/lima", "home": lay.lima_home,
            "instance_config": "%s/%s/lima.yaml" % (lay.lima_home, LIMA_INSTANCE)}


def _vault(sx, lay, cfg, fd):
    names = CF.slot_names(cfg)
    if lay.platform == "darwin":
        if fd is None:
            if names:
                raise Refusal("credential_unavailable", "no_handoff")
            from .secrets import Vault
            return Vault.empty()
        return sx.vault_from_fd(fd, names)
    # The only environment read: systemd sets it when the unit loads credentials (LoadCredentialEncrypted=). A declared slot
    # that is not stored is simply not loaded (WF-008C): only the attempts that need it are refused.
    return sx.vault_from_directory(sx.environ.get(CREDENTIALS_ENV), names)


def _node(sx, lay, cfg, release):
    try:
        node = sx.load_node(lay.state_dir)
    except Exception as e:  # noqa: BLE001 - WorkerError or OSError: the node record is unusable
        raise _from_worker(e, default="identity_unverifiable") from None
    if node.profile != PROFILE:
        raise Refusal("profile_mismatch", "profile")
    try:
        sx.check_invocation(node)
    except Exception as e:  # noqa: BLE001
        raise _from_worker(e, default="identity_conflict") from None
    if node.service_uid != cfg["service"]["uid"] or node.operator_uid != cfg["operator"]["uid"]:
        raise Refusal("identity_conflict", "node_identities")
    if node.interpreter != lay.python(release["python_version"]):
        raise Refusal("closure_unverified", "interpreter_not_recorded")
    try:
        sx.check_binding(node)
    except Exception as e:  # noqa: BLE001
        raise _from_worker(e, default="identity_conflict") from None
    return node


def _open_runtime(sx, lay, cfg, node):
    """The runtime `node.json` records for the configured socket; opened through the WF-008A ledger."""
    want = "unix://" + cfg["runtime"]["socket"]
    matches = [r for r in node.record.get("runtimes", ()) if r.get("endpoint") == want]
    if len(matches) != 1:
        raise Refusal("runtime_unavailable", "not_registered")
    from forgeworker import node as N
    try:
        return sx.open_runtime(lay.state_dir, matches[0]["runtime_id"], N.identity_reader(data_root_path(lay)))
    except Exception as e:  # noqa: BLE001 - a retired, half-registered or unreadable ledger
        raise _from_worker(e, default="runtime_unavailable") from None


def _wait_runtime(sx, rt, wait_s, stop, run):
    """True once continuity is `continuous`; False when `wait_s` passed (or a stop was requested). A definite identity
    failure is a permanent refusal. Bounded: every probe is itself bounded by the WF-008A timeouts."""
    end = sx.monotonic() + wait_s
    while not stop.is_set():
        try:
            cont = sx.probe_runtime(rt)
        except Exception as e:  # noqa: BLE001
            if getattr(e, "code", None) == "runtime_retired":
                raise Refusal("runtime_unavailable", "retired") from None
            cont = None                            # any other probe failure: not available yet
        if cont is not None and cont.state == "continuous":
            if _ensure_epoch(sx, rt, cont, run):
                return True
            cont = None                            # the epoch could not be started yet: keep waiting (bounded)
        if cont is not None and set(cont.reasons) - TRANSIENT_REASONS:
            run.line("refused", "runtime_unavailable", "continuity_" + "_".join(sorted(set(cont.reasons) - TRANSIENT_REASONS)))
            raise Refusal("runtime_unavailable", "continuity_lost")
        left = end - sx.monotonic()
        if left <= 0:
            return False
        stop.wait(min(POLL_S, left))
    return False


# WF-008C §7.58: a daemon restarted with the same identity (the guard's restart restarts the user manager; a host reboot)
# is `continuous` with its epoch canary exited, and nothing on the idle path ever started a new epoch: every later
# create was refused `epoch_changed` while the node reported ready. The node now starts the next epoch itself, through the
# WF-008A primitive (`Runtime.rotate_epoch`: under rt.lock, continuity required, the old canary kept, `epoch.changed`
# journaled). Nothing created in an earlier epoch can start in the new one (`guard_start` compares the creation epoch),
# and the quiesce barriers are unchanged (barrier (b) only counts canaries journaled `barrier.canary`).
EPOCH_TRANSIENT = frozenset({"continuity_lost", "timeout", "daemon_unavailable", "unavailable", "connection_failed"})


def _ensure_epoch(sx, rt, cont, run):
    """True when the continuous runtime has a running epoch canary (started now if it had none); False when one cannot be
    started yet (a transient daemon or lock answer: the caller keeps waiting); a definite failure refuses."""
    from forgeworker import dockerapi
    if cont.epoch is not None:
        return True
    try:
        sx.rotate_epoch(rt)
    except dockerapi.DockerApiError as e:
        if isinstance(e.status, int) and e.status >= 500:
            run.line("transient", "runtime_unavailable", "epoch_daemon_%d" % e.status)
            return False
        run.line("refused", "runtime_unavailable", "epoch_start_refused_%s" % e.status)
        raise Refusal("runtime_unavailable", "epoch_start_refused") from None
    except OSError:
        run.line("transient", "runtime_unavailable", "epoch_daemon_unreachable")
        return False
    except Exception as e:  # noqa: BLE001 - WorkerError and anything else: only the known transient codes wait
        code = getattr(e, "code", None)
        if code == "runtime_retired":
            raise Refusal("runtime_unavailable", "retired") from None
        if code in EPOCH_TRANSIENT:
            run.line("transient", "runtime_unavailable", "epoch_%s" % code)
            return False
        word = code if isinstance(code, str) and code.replace("_", "").isalnum() else "error"
        run.line("refused", "runtime_unavailable", "epoch_%s" % word)
        raise Refusal("runtime_unavailable", "epoch_unavailable") from None
    run.line("epoch", "ok", "new_epoch_started")
    return True


def _check_epoch(sx, rt, run):
    """Before every dispatch (and before `ready`): the runtime is continuous and an epoch canary runs, started now if the
    daemon restarted. A runtime that is not continuous for a transient reason, or an epoch that cannot be started yet, is
    `Transient` (exit 75: the service manager restarts the node, which waits for the runtime again); a definite
    continuity loss refuses as at start."""
    try:
        cont = sx.probe_runtime(rt)
    except Exception as e:  # noqa: BLE001
        if getattr(e, "code", None) == "runtime_retired":
            raise Refusal("runtime_unavailable", "retired") from None
        raise Transient("runtime_unverified", "runtime_unavailable", "runtime_unavailable") from None
    if cont.state != "continuous":
        lost = set(cont.reasons) - TRANSIENT_REASONS
        if lost:
            run.line("refused", "runtime_unavailable", "continuity_" + "_".join(sorted(lost)))
            raise Refusal("runtime_unavailable", "continuity_lost")
        raise Transient("runtime_waiting", "runtime_unavailable", "runtime_unavailable")
    if not _ensure_epoch(sx, rt, cont, run):
        raise Transient("epoch_unavailable", "runtime_unavailable", "runtime_unavailable")
