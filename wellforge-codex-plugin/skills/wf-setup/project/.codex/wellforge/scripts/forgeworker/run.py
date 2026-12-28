"""One attempt, end to end, in a dedicated controller process (WF-008 T13; plan §5.1, §5.2, §7.6, §8.4, §8.6, §9, §10, §12, §14).

`run_attempt(request)` is the library entry (and what `forge-worker run` calls): it spawns the **dedicated controller
process** of the attempt - the protected interpreter, `-I -S`, the first stage, a constructed environment, `close_fds`,
stdin `/dev/null`, its own session (plan §5.2) - and returns its result. `controller_main(request, env)` is what runs inside
that process (and what the tests drive with injected wiring):

    harden (RLIMIT_CORE 0, PR_SET_DUMPABLE 0 on Linux) -> own group (setsid) -> node binding -> store, runtime, fence
    (`become_controller`) -> bind the attempt -> negotiate (the mandatory 409 probe included, plan §19 B2) -> source ->
    provision -> declare the required outputs -> credentials (resolve, exposure records BEFORE the bootstrap hold) ->
    launch -> stream -> wait / staged cancellation -> verified termination -> remove the worker -> handoff ->
    quarantine -> cleanup (owned-only, refuses before the outputs are collected).

**Obligations.** Every Docker resource of the attempt is an obligation opened by the `Tracker` on the backend's `intend`
event - before the first `may_execute` of its create - and advanced only by the registered inspector's confirm
observation (`created`, `removed`); nothing here names a state. A request whose answer was lost is `unknown` and left to
`reconcile_attempt`. Anonymous volumes (created by the daemon from an image's `VOLUME`) are not obligations: the profile
shadows image volumes with tmpfs, and a container's removal takes its anonymous volumes with it (`v=1`, verified by the
backend, a leftover is reported and blocks).

**What blocks.** `termination_unverified` (a cancellation that cannot be verified) stops the run there: nothing is removed,
collected or cleaned up, the obligations stay `held`, and the attempt is for `reconcile_attempt`. A failed or refused step
leaves its obligations as they are; the result says which obligations still block. The task itself is never completed here:
that, and the lease, belong to the caller (WF-009); this returns what a caller needs to decide.

**The host backend** (T13a; trusted development, `unrestricted`, authorized only - the matrix refuses every other cell): the worker is a
child process group of the controller (`backends/host.py`). Its `host_process_group` obligation is opened by the `Tracker` on the
backend's `intend` event, before the leader starts; the leader's identity (pid, start time, boot session) and the (pid, start time)
pairs of its tree are recorded durably (`<attempt>/cancel/tree.json`) and confirmed through the inspector's `created` finding. The
obligation is `released` only when the inspector can prove the group gone (`quiesce.host_group_verdict`: Linux, same boot - the
leader, every recorded pair and the session are gone; macOS - never, except across a boot, because its remainder cannot be scanned,
plan §3); anything else is `unknown` and the run reports `termination_unverified`. The host has no handoff: a run that requires
outputs is refused. Its workspace is a checkout of the authorized commit under the scratch root, left in place.
**It needs no Docker** (plan §4: runtime registration n/a): the request carries no `runtime_id` and no `image`, no runtime is opened, the
attempt is bound to `host.HOST_IDENTITY` where a container attempt is bound to its runtime, and its fence (node binding, `ops.lock`, seal,
journal, controller registration) holds no continuity or epoch source, so it can never send a Docker mutation.

**WF-009 amendments** (specs/20261211-headless-runner plan §9, §17): `RunRequest.lease_s` (A3) sets the controller's
`Timeouts(lease=...)`, so a launch's `timeout_s` may reach it; `RunRequest.harness_config_root` bounds a host launch's
`LaunchSpec.harness_config` (A2); the worker output keeps its head and its tail around one truncation marker (A4). None of them
widens a refusal: without them every check is what it was.

**Not done here** (stated): `unrestricted` bridge cleanup beyond the backend's own, and real-Docker verification (T14).
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import resource
import secrets
import subprocess
import sys
import threading
import time

from . import attempt_auth
from . import cancel as cancel_mod
from . import cleanup as cleanup_mod
from . import credentials, dockerapi, fs, handoff, images, node as node_mod, policy, quarantine, runtime as runtime_mod, workspace
from . import fence as fence_mod
from . import egress as egress_mod
from . import inspector as INS
from . import quiesce
from .backends import base, container, host
from .clock import Deadline, MonotonicClock, Timeouts
from .errors import WorkerError

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "forge-worker.py")
OUTPUT_MAX = 8 * 1024 * 1024          # A4: what is kept is the first half and the last half of this, plus one marker line between them
LEASE_S_MAX = 14400                     # A3: the longest lease a request may ask for (4 h)
REDACT_MARGIN = 64 * 1024               # A4: raw bytes read past each kept window so a value straddling the cut is redacted whole
POINTS = ("after_negotiate", "after_provision", "before_launch", "after_launch", "before_wait", "after_exit", "after_cancel",
          "after_discard", "after_collect", "after_admit", "before_cleanup", "after_cleanup")


def _fail(code, reason, message, **detail):
    return WorkerError(code, message, dict(detail, reason=reason))


# ── the request (plain data, never a credential value) ─────────────────────────────────────────────
_FIELDS = {
    "run_id": str, "task_id": str, "attempt_id": str, "holder": str, "token": int, "repo": str, "sha": str, "state_dir": str,
    "spec": dict,
}
_OPTIONAL = {
    "runtime_id": (str, type(None)), "image": (dict, type(None)),           # the container backend's (required there); a host run carries neither
    "runs_root": str, "scratch_root": str, "depth": (int, type(None)), "backend": str, "network_policy": str, "trusted_host": bool,
    "authorization": (dict, type(None)), "authorized_by": (str, type(None)), "grants": list, "grant_notes": dict, "required": list,
    "limits": (dict, type(None)), "unattended": bool, "grace_s": (int, float), "disk_threshold": (int, type(None)),
    "lease_s": (int, float, type(None)), "harness_config_root": (str, type(None)),          # WF-009 A3, A2
    "egress_profile": (str, type(None)), "egress_image": (dict, type(None)),   # WF-008C: a catalogue profile NAME and the enforcement image
}


def check_lease_s(lease_s):
    """A3: None, or a finite number with `3 x (T_boot + T_op) <= lease_s <= 14400` (default `Timeouts`); otherwise `ValueError`."""
    if lease_s is None:
        return None
    import math
    if isinstance(lease_s, bool) or not isinstance(lease_s, (int, float)) or not math.isfinite(lease_s):
        raise ValueError("request field lease_s is a finite number of seconds")
    d = Timeouts()
    low = 3 * (d.t_boot + d.t_op)
    if not low <= lease_s <= LEASE_S_MAX:
        raise ValueError("request field lease_s must be in [%s, %s] seconds" % (low, LEASE_S_MAX))
    return lease_s


@dataclasses.dataclass(frozen=True)
class RunRequest:
    run_id: str
    task_id: str
    attempt_id: str
    holder: str
    token: int
    repo: str
    sha: str
    state_dir: str
    spec: dict
    runtime_id: object = None
    image: object = None
    runs_root: object = None
    scratch_root: object = None
    depth: object = 1
    backend: str = "container"
    network_policy: str = "none"
    trusted_host: bool = False
    authorization: object = None
    authorized_by: object = None
    grants: tuple = ()
    grant_notes: dict = dataclasses.field(default_factory=dict)
    required: tuple = ()
    limits: object = None
    unattended: bool = False
    grace_s: float = 10.0
    disk_threshold: object = None
    lease_s: object = None                # A3: the controller's lease budget (None: the default `Timeouts().lease`)
    harness_config_root: object = None    # A2: where a host launch's harness config directory must live (owner-only directory)

    def __post_init__(self):
        check_lease_s(self.lease_s)
        if self.harness_config_root is not None and (not isinstance(self.harness_config_root, str) or not self.harness_config_root.startswith("/")):
            raise ValueError("request field harness_config_root is an absolute path")
    egress_profile: object = None
    egress_image: object = None

    @classmethod
    def from_data(cls, data):
        """Strict: exactly the fields above, right types; anything else (a Docker option, an env, a value) is refused."""
        if not isinstance(data, dict):
            raise ValueError("a run request is an object")
        extra = sorted(set(data) - set(_FIELDS) - set(_OPTIONAL))
        if extra:
            raise ValueError("unknown request field(s): %s" % ", ".join(str(k)[:40] for k in extra))
        for k, t in _FIELDS.items():
            if k not in data or isinstance(data[k], bool) or not isinstance(data[k], t):
                raise ValueError("request field %s is required (%s)" % (k, t.__name__))
        for k, t in _OPTIONAL.items():
            if k in data and not isinstance(data[k], t):
                raise ValueError("request field %s has the wrong type" % k)
        kw = dict(data)
        if kw.get("backend", "container") == "host":
            if kw.get("runtime_id") is not None or kw.get("image") is not None:
                raise ValueError("a host run carries no runtime_id and no image: it uses no Docker runtime (plan §4)")
        else:
            for k, t in (("runtime_id", str), ("image", dict)):
                if not isinstance(kw.get(k), t):
                    raise ValueError("request field %s is required (%s)" % (k, t.__name__))
        egress = kw.get("network_policy") == "controlled-egress"
        if egress != (kw.get("egress_profile") is not None) or egress != (kw.get("egress_image") is not None):
            raise ValueError("egress_profile and egress_image are carried by, and only by, a controlled-egress run (WF-008C)")
        if egress and kw.get("backend", "container") != "container":
            raise ValueError("controlled-egress is a container run")
        for k in ("grants", "required"):
            if k in kw:
                if not all(isinstance(x, str) for x in kw[k]):
                    raise ValueError("%s is a list of strings" % k)
                kw[k] = tuple(kw[k])
        return cls(**kw)

    def to_data(self):
        out = {}
        for f in dataclasses.fields(self):
            v = getattr(self, f.name)
            out[f.name] = list(v) if isinstance(v, tuple) else v
        return out

    def launch_spec(self):
        return base.LaunchSpec.from_data(self.spec)

    def runs(self):
        return self.runs_root or os.path.join(self.state_dir, "runs")

    def scratch(self):
        return self.scratch_root or os.path.join(self.state_dir, "scratch")


# ── what a process is wired to (production: defaults; tests: injected) ────────────────────────────
@dataclasses.dataclass
class Env:
    clock: object = None
    timeouts: object = None
    sleeper: object = None
    roles: object = None
    reader: object = None
    owners: object = None
    allow_sticky: bool = False
    layers: object = None                 # node identity readers (`node.default_layers()` when None)
    accounts: object = None
    console: object = None
    euid: object = None
    data_root_reader: object = None
    # the runtime's data-root PATH (node wiring only, never a request field): when no reader is injected, the evidence reader
    # is `node.identity_reader(data_root)`. It crosses to the dedicated controller and verifier processes as their trusted
    # `--data-root` argument, so the continuity check of every attempt reads the same evidence `runtime register` recorded
    data_root: object = None
    environ: object = None                # where `env:` grants are read (default: os.environ)
    store_open: object = None             # (repo) -> forgerun.Store
    inspector: object = None
    image_verify: object = None           # (client, request) -> images.VerifiedImage
    egress_image_verify: object = None    # (client, request) -> images.VerifiedImage of the enforcement image (WF-008C)
    closure_check: object = None
    authz_registry: object = None         # tests: an injected registry (no A1 consumption); None: `attempt_auth.production_registry`
    attempt_auth_dir: object = None       # A1 record directory (None: attempt_auth.DIRECTORY) - test seam
    attempt_auth_owners: object = None    # its trusted owners (None: root only) - test seam
    attempt_auth_now: object = None       # () -> aware UTC datetime for record expiry (None: the system clock) - test seam
    catalogue_dir: object = None          # I1: the egress catalogue's directory (None: egress.CATALOGUE_DIR) - test seam
    catalogue_owners: object = None       # its trusted owners (None: root only) - test seam
    fence_hooks: object = None
    points: object = None                 # .point(name): crash/pause injection (tests only)
    slice_s: float = 5.0                  # how long one wait on the worker blocks before the loop looks at cancellation again
    disk_interval_s: float = 30.0
    harden: bool = True
    own_group: bool = True               # False only for a test that plays the controller inside its own process
    host_platform: object = None          # `sys.platform` as far as host process groups go (tests model Linux on macOS)
    host_lister: object = None            # `leader pid -> [pid]`: the tree scan of the host worker (None: the platform's own)
    host_members: object = None           # `sid -> [pid]`: the session scan of a host process group (None: the platform's own)
    runtime_kw: dict = dataclasses.field(default_factory=dict)

    def point(self, name):
        if self.points is not None:
            self.points.point(name)


_PROCESS_INSPECTOR = []


def process_inspector(env):
    """The process's registered inspector: the caller's (`env.inspector`), else ours, installed on first use and reused (the registry is
    once per process, the inspector holds no per-attempt state outside `bind`). One registered by anything else is a conflict, as ever."""
    if env.inspector is not None:
        return env.inspector
    if not _PROCESS_INSPECTOR or not INS.is_registered(_PROCESS_INSPECTOR[0]):
        _PROCESS_INSPECTOR[:] = [INS.install()]
    return _PROCESS_INSPECTOR[0]


def harden():
    """plan §5.1: before any credential is resolved - no core dump, and on Linux not dumpable (ptrace/proc reads by a
    same-uid process). macOS has no equivalent of the latter (stated)."""
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if sys.platform.startswith("linux"):
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(4, 0, 0, 0, 0) != 0:                    # PR_SET_DUMPABLE
            raise _fail("unverifiable", "prctl_failed", "PR_SET_DUMPABLE could not be cleared")


def ensure_own_group():
    """The controller leads its own session and process group (plan §5.2: a verifier signals it only as its group's leader)."""
    if os.getpgrp() != os.getpid():
        try:
            os.setsid()
        except OSError as e:
            raise _fail("capability_unavailable", "not_group_leader", "the controller cannot lead its own process group: %s" % e) from None


# ── obligations: the tracker ──────────────────────────────────────────────────────────────────────
_ROLES = {"wrk": "worker", "svc": "service", "sbx": "sandbox", "prov": "provisioner", "chown": "chown", "hand": "handoff",
          "self": "selftest", "pre": "preflight", "ws": "workspace", "in": "input", "out": "output", "net": "pod", "probe": "probe"}


class Tracker:
    """`(event, kind, name, id)` -> obligations. `intend` opens the obligation (an exception here aborts the create that follows:
    no resource without its obligation); `created` and `removed` run the confirm observation; the rest change nothing."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.opened = {}
        self.on_worker = None
        self.observe_errors = []
        self.events = []

    @staticmethod
    def _split(kind, name):
        parts = name.split("-")
        return _ROLES.get(parts[1], parts[1]) if len(parts) > 1 else kind, parts[-1]

    def __call__(self, event, kind, name, ident):
        self.events.append((event, kind, name, ident))
        if kind == host.HOST_KIND:
            return self._host(event, name, ident)
        if kind not in ("volume", "container", "network"):
            return
        if event == "intend":
            self.open(kind, name)
        elif event in ("created", "removed"):
            self.observe()

    def _host(self, event, name, ident):
        """`intend` opens the obligation (before the leader starts); `created` records the leader's identity durably (the tree record the
        verifier reads), starts the tree witness, and confirms through the inspector."""
        if event == "intend":
            self.open(host.HOST_KIND, name)
        elif event == "created":
            c = self.ctx
            c.host_live[name] = ident
            c.cancels.write_tree(name, ident, [(ident.pid, ident.start_time)])
            c.witness = cancel_mod.TreeWitness(ident, lister=c.env.host_lister, sink=lambda pairs: c.cancels.write_tree(name, ident, pairs))
            c.witness.snapshot()
            self.observe()
        elif event == "removed":
            self.observe()

    def open(self, kind, name):
        from forgerun import obligations as OB
        key = (kind, name)
        if key in self.opened:
            return self.opened[key]
        c = self.ctx
        role, nonce = self._split(kind, name)
        r = OB.open(c.store, holder=c.req.holder, token=c.req.token, attempt_id=c.req.attempt_id, kind=kind, role=role, name=name,
                    nonce=nonce, runtime_id=c.runtime.runtime_id, daemon_id=c.runtime.daemon_id, endpoint=c.runtime.endpoint,
                    request_id="open:%s:%s:%s" % (c.req.attempt_id, kind, name))
        self.opened[key] = r["obligation_id"]
        if role == "worker" and self.on_worker is not None:
            self.on_worker(r["obligation_id"])
        return r["obligation_id"]

    def observe(self):
        from forgerun import obligations as OB
        c = self.ctx
        try:
            return OB.observe(c.store, c.req.attempt_id, mode="confirm", authority=OB.Controller(c.req.holder, c.req.token),
                              request_id="obs:%s:%s" % (c.req.attempt_id, secrets.token_hex(8)))
        except Exception as e:  # noqa: BLE001 - an observation that fails changes nothing; the obligation stays, the run says so
            self.observe_errors.append(getattr(e, "code", type(e).__name__))
            return None


class _LabelledProbe:
    """The probe's fenced executor with the attempt's labels on its temporary network, so the probe's obligation is observable
    (nonce, run, attempt labels): the daemon would otherwise hold an object no confirm could ever attribute to this attempt."""

    fenced = True

    def __init__(self, inner, labels):
        self._inner, self._labels = inner, labels

    def network_create(self, spec, *, deadline=None):
        spec = dict(spec)
        spec["Labels"] = dict(spec.get("Labels") or {}, **self._labels, **{runtime_mod.LABEL_NONCE: spec["Name"].rsplit("-", 1)[1]})
        return self._inner.network_create(spec, deadline=deadline)

    def network_remove(self, nid, *, deadline=None):
        return self._inner.network_remove(nid, deadline=deadline)

    def network_list(self, *, filters=None, deadline=None):
        return self._inner.network_list(filters=filters, deadline=deadline)


# ── the session: everything one controller process opens ───────────────────────────────────────────
class Ctx:
    pass


def _client(runtime, clock, timeouts, **hooks):
    c = dockerapi.DockerClient(runtime.endpoint[len("unix://"):], endpoint=runtime.endpoint_policy(), clock=clock, timeouts=timeouts, **hooks)
    c.negotiate()
    return c


def controller_timeouts(req, env):
    """The controller's `Timeouts`: the injected ones (tests) or the defaults; with `req.lease_s` (A3) the lease is that value."""
    t = env.timeouts or Timeouts()
    if req.lease_s is not None:
        t = Timeouts(connect=t.connect, t_op=t.t_op, t_boot=t.t_boot, t_v=t.t_v, d_v=t.d_v, lease=check_lease_s(req.lease_s))
    return t.validate()


@contextlib.contextmanager
def open_session(req, env, mode="run"):
    """Node binding, store, runtime, fence (the process becomes the attempt's controller), clients, tracker, the inspector's
    context. Everything is closed on exit; resources are never touched by closing. In `run` mode the binding consumes the
    attempt's A1 authorization record when one is required (`_bind`); `cleanup` never consumes one."""
    if env.harden:
        harden()
    if env.own_group:
        ensure_own_group()
    c = Ctx()
    c.req, c.env = req, env
    c.clock = env.clock or MonotonicClock()
    c.timeouts = controller_timeouts(req, env)
    c.sleeper = env.sleeper or (lambda s: time.sleep(s))
    kw = dict(owners=env.owners, allow_sticky=env.allow_sticky)
    c.node = node_mod.load(req.state_dir, **kw)
    c.digest = c.node.check_binding(env.layers)
    c.store = (env.store_open or _open_store)(req.repo)
    c.mode = mode
    c.a1_dir = env.attempt_auth_dir or attempt_auth.DIRECTORY
    c.a1_owners = tuple(env.attempt_auth_owners) if env.attempt_auth_owners is not None else attempt_auth.OWNERS
    c.registry = env.authz_registry if env.authz_registry is not None else attempt_auth.production_registry(
        c.node, c.store, directory=c.a1_dir, owners=c.a1_owners, now=env.attempt_auth_now)
    c.a1_record = None
    stack = contextlib.ExitStack()
    try:
        stack.callback(c.store.close)
        c.inspector = process_inspector(env)
        hosted = req.backend == "host"
        if hosted:       # a host attempt has no runtime, daemon or endpoint (plan §4): the fence still binds, locks, seals and journals, but it
            # holds no continuity or epoch source, so it refuses (`no_continuity_hook`) any Docker mutation a host attempt could ever attempt
            c.runtime, c.read_client, continuity, epoch = host.HOST_IDENTITY, None, None, None
        else:
            c.runtime = runtime_mod.Runtime.open(req.state_dir, req.runtime_id, clock=c.clock, timeouts=c.timeouts, sleeper=c.sleeper,
                                                 data_root_reader=data_root_reader(env), **kw, **env.runtime_kw)
            stack.callback(c.runtime.close)
            c.read_client = _client(c.runtime, c.clock, c.timeouts)
            continuity, epoch = (lambda: c.runtime.require_continuity(c.read_client)), (lambda: c.runtime.current_epoch(c.read_client))
        c.fence = fence_mod.Fence(
            req.runs(), req.run_id, req.attempt_id, clock=c.clock, timeouts=c.timeouts, roles=env.roles, reader=env.reader,
            sleeper=c.sleeper, hooks=env.fence_hooks, lease_reader=fence_mod.store_lease_reader(c.store, req.run_id, req.task_id, req.holder, req.token),
            binding_reader=fence_mod.store_binding_reader(c.store, req.attempt_id), node_digest=c.digest,
            continuity=continuity, daemon_epoch=epoch, **kw)
        stack.callback(c.fence.close)
        c.fence.become_controller()
        c.fence.client = None if hosted else _client(c.runtime, c.clock, c.timeouts, **c.fence.hooks())
        c.ledger = handoff.Ledger(c.fence.path, **kw)
        c.cancels = cancel_mod.CancelLedger(c.fence.path, **kw)
        _bind(c)
        c.tracker = Tracker(c)
        c.host_live, c.witness = {}, None
        c.host = quiesce.HostEvidence(reader=env.reader, platform=env.host_platform, session_members=env.host_members, tree=c.cancels.tree, live=c.host_live)
        stack.enter_context(c.inspector.bind(req.attempt_id, INS.Context(runtime=None if hosted else c.runtime, client=c.read_client, host=c.host)))
        yield c
    finally:
        stack.close()


def _open_store(repo):
    from forgerun import Store
    return Store.open(repo)


def grant_pairs(req):
    """The request's grants as `(name, slot)`: an `env:` grant's slot is the variable (the vault slot) it is read from; any
    other source has no slot (None), which no A1 record can name."""
    out = []
    for g in req.grants:
        name, _, src = g.partition("=")
        kind, _, ref = src.partition(":")
        out.append((name, ref if kind == "env" else None))
    return tuple(sorted(out))


def a1_required(c):
    """An A1 registry is active and the attempt is credential-bearing or controlled-egress (integration.md §7.3)."""
    return getattr(c.registry, "a1", None) is not None and bool(c.req.grants or c.req.network_policy == "controlled-egress")


def _a1_record(c):
    """The attempt's ONE record, found by what the store says the attempt is, pre-checked against the request (profile,
    grants) so an obviously wrong record is refused before it is consumed."""
    ident = attempt_auth.store_identity(c.store, c.req.attempt_id)
    if ident is None or None in ident:
        raise WorkerError("grant_not_authorized", "the attempt has no recorded request, procedure or sequence to authorize",
                          {"reason": "authorization_missing"})
    rec = attempt_auth.find(*ident, directory=c.a1_dir, owners=c.a1_owners)
    want_profile = c.req.egress_profile if c.req.network_policy == "controlled-egress" else None
    if rec.egress_profile != want_profile:
        raise WorkerError("egress_not_authorized", "the attempt authorization record names another egress profile",
                          {"reason": "authorization_mismatch", "record_id": rec.record_id})
    if rec.grants != grant_pairs(c.req):
        raise WorkerError("grant_not_authorized", "the attempt authorization record names other grants or slots",
                          {"reason": "authorization_mismatch", "record_id": rec.record_id})
    return rec


def _bind(c):
    from forgerun import obligations as OB
    if OB.inspect_attempt(c.store, c.req.run_id, c.req.attempt_id)["binding"] is None:
        auth = None
        if getattr(c, "mode", "run") == "run" and a1_required(c):
            c.a1_record = _a1_record(c)
            auth = c.a1_record.identity()
        OB.bind_attempt(c.store, attempt_id=c.req.attempt_id, holder=c.req.holder, token=c.req.token, node_id=c.node.uuid,
                        node_binding_digest=c.digest, runtime_id=c.runtime.runtime_id, profile=c.node.profile,
                        request_id="bind:%s" % c.req.attempt_id, authorization=auth)


def _a1_binding(c, worker_img, egress_img):
    """The A1 binding the verifiers check (None without an active A1 registry: injected test verifiers see the old call)."""
    if getattr(c.registry, "a1", None) is None:
        return None
    return {"worker_image_id": worker_img.image_id, "enforcement_image_id": egress_img.image_id if egress_img is not None else None,
            "grants": grant_pairs(c.req)}


def _rows(c):
    from forgerun import obligations as OB
    return OB.inspect_attempt(c.store, c.req.run_id, c.req.attempt_id)["obligations"]


def _blocking(c):
    from forgerun import lifecycle
    return [r["obligation_id"] for r in _rows(c) if r["state"] in lifecycle.OB_BLOCKING and r["kind"] != "tombstone"]


# ── the output pump ───────────────────────────────────────────────────────────────────────────────
def truncation_marker(omitted):
    return b"\n[wellforge: output truncated: %d bytes omitted]\n" % omitted


class HeadTail:
    """A4: the head and tail retention of a capped stream. `feed(data)` returns the part to write now (the stream while it fits under
    `cap`); the last `cap - cap // 2` bytes past the head are kept in memory. `finish()` is None when everything fit, else
    `(head_len, marker + tail)`: the caller cuts what it wrote back to the head and appends that."""

    def __init__(self, cap):
        self.cap, self.head_max = cap, cap // 2
        self.tail_max = cap - self.head_max
        self.total = 0
        self._tail, self._tail_len = [], 0

    def feed(self, data):
        start, self.total = self.total, self.total + len(data)
        now = data[:max(0, self.cap - start)]
        past = data[max(0, self.head_max - start):]
        if past:
            self._tail.append(bytes(past))
            self._tail_len += len(past)
            while self._tail and self._tail_len - len(self._tail[0]) >= self.tail_max:
                self._tail_len -= len(self._tail.pop(0))
        return now

    def finish(self):
        if self.total <= self.cap:
            return None
        tail = b"".join(self._tail)[-self.tail_max:]
        return self.head_max, truncation_marker(self.total - self.head_max - len(tail)) + tail


class OutputPump:
    """Streams the worker's attach output (outside any hold) to `<attempt dir>/output.log`, owner-only, capped, with the granted
    values redacted (best effort, plan §10.8). Over the cap (A4) the file keeps the first half and the last half of `OUTPUT_MAX`
    around one marker line: while the stream runs the file holds its first `OUTPUT_MAX` bytes (so a controller that dies keeps what it
    had before A4); at the end it is cut back to the head and the tail is appended. `bytes` is what the file holds; `omitted` what was cut."""

    def __init__(self, session, path, redactor=None):
        self.session, self.path, self.redactor = session, path, redactor
        self.error = None
        self.bytes = 0
        self.omitted = 0
        self._t = threading.Thread(target=self._run, name="wf-output", daemon=True)

    def start(self):
        self._t.start()
        return self

    def _run(self):
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        ht = HeadTail(OUTPUT_MAX)
        try:
            start = os.fstat(fd).st_size
            try:
                for stream, data in self.session.iter_frames():
                    data = self.redactor.redact(data) if self.redactor is not None else data
                    now = ht.feed(data)
                    if now:
                        os.write(fd, now)
                        self.bytes += len(now)
            except Exception as e:  # noqa: BLE001 - the stream ending in an error is not the worker's result
                self.error = getattr(e, "code", type(e).__name__)
            fin = ht.finish()
            if fin is not None:
                head, rest = fin
                os.ftruncate(fd, start + head)
                os.write(fd, rest)
                self.bytes = head + len(rest)
                self.omitted = ht.total - OUTPUT_MAX
        except Exception as e:  # noqa: BLE001
            self.error = self.error or getattr(e, "code", type(e).__name__)
        finally:
            os.close(fd)

    def join(self, timeout=10):
        self._t.join(timeout)
        return not self._t.is_alive()


# ── the controller ────────────────────────────────────────────────────────────────────────────────
def _closure_check(c):
    from . import closure
    node = c.node
    pol = closure.Policy(owners=c.env.owners)
    closure.require(closure.second_stage(pol, interpreter=node.interpreter, git=node.git, git_exec_path=node.git_exec_path,
                                         paths={k: v for k, v in {"node_state_dir": c.req.state_dir, "runs_root": c.req.runs()}.items()
                                                if os.path.lexists(v)}))
    return True


def _verify_image(c):
    if c.env.image_verify is not None:
        return c.env.image_verify(c.fence.client, c.req)
    im = c.req.image
    return images.verify(c.fence.client, im["image_id"], definition=images.load_definition(im["definition"]), state_dir=c.req.state_dir,
                         platform=tuple(im["platform"]), repo_digest=im.get("repo_digest"), owners=c.env.owners,
                         allow_sticky=c.env.allow_sticky,
                         # WF-008C I13-P1: a gate-runtime image is admitted only when its protected record and label equal the
                         # closure digest the CALLER computed from its own plugin (never the image's own claim)
                         gate_runtime_sha256=im.get("gate_runtime_sha256"))


EGRESS_LOST = "egress_enforcement_lost"


def _verify_egress_image(c, worker_img):
    """The enforcement image (relay and forwarder), verified exactly as the worker image, never the same image (review finding 1), and
    built from the enforcement definition the LIBRARY pins (`egress.ENFORCEMENT_IMAGE`), whatever definition the request names."""
    if c.req.network_policy != "controlled-egress":
        return None
    if c.env.egress_image_verify is not None:
        img = c.env.egress_image_verify(c.fence.client, c.req)
    else:
        im, pin = c.req.egress_image, egress_mod.ENFORCEMENT_IMAGE
        # the definition is the LIBRARY's pin, never one the request names (a request `definition` is ignored): the request selects
        # which provisioned build to use (its Id), never what makes an image the trusted enforcement image
        defn = images.Definition(dockerfile_sha256=pin["dockerfile_sha256"], base_image=pin["base_image"],
                                 base_image_digest=pin["base_image_digest"], packages=tuple(pin["packages"]))
        img = images.verify(c.fence.client, im["image_id"], definition=defn, state_dir=c.req.state_dir,
                            platform=tuple(im["platform"]), repo_digest=im.get("repo_digest"), owners=c.env.owners,
                            allow_sticky=c.env.allow_sticky)
    if img.image_id == worker_img.image_id:
        raise _fail("unverifiable", "egress_image_is_worker_image", "the enforcement image must not be the worker image")
    if not egress_mod.enforcement_provenance_ok(img.provenance):
        raise _fail("unverifiable", "egress_image_not_enforcement", "the enforcement image was not built from the pinned enforcement definition")
    return img


def _egress_resolve(c, req):
    """The snapshot of the request's profile, read from the ROOT-OWNED node catalogue (I1; never from the request or service state)
    and bound to this attempt."""
    return lambda: egress_mod.resolve(c.env.catalogue_dir or egress_mod.CATALOGUE_DIR, req.egress_profile, run_id=req.run_id,
                                      attempt_id=req.attempt_id, runtime_id=req.runtime_id,
                                      owners=c.env.catalogue_owners if c.env.catalogue_owners is not None else egress_mod.CATALOGUE_OWNERS,
                                      allow_sticky=c.env.allow_sticky)


def _negotiate(c, backend, req, binding=None):
    hooks = backend.negotiation_hooks()
    if req.network_policy == "controlled-egress":
        hooks["egress_resolve"] = _egress_resolve(c, req)
    labels = {runtime_mod.LABEL_RUN: req.run_id, runtime_mod.LABEL_ATTEMPT: req.attempt_id, runtime_mod.LABEL_RUNTIME: req.runtime_id}
    hooks["probe_executor"] = _LabelledProbe(hooks["probe_executor"], labels)
    conn = _store_conn(c.store)
    try:
        return policy.negotiate(c.node, policy.Request(backend=req.backend, network_policy=req.network_policy, trusted_host=req.trusted_host,
                                                       authorization=req.authorization, grants=tuple(g.partition("=")[0] for g in req.grants),
                                                       egress_profile=req.egress_profile),
                                store=conn, registry=c.registry, run_id=req.run_id, attempt_id=req.attempt_id, session="controller",
                                unattended=req.unattended, euid=c.env.euid, accounts=c.env.accounts, console=c.env.console, binding=binding,
                                **hooks)
    finally:
        conn.close()


def _store_conn(store):
    from forgerun import db
    return db.connect(store.location.path)


def _notes(req):
    out = {}
    for name, n in req.grant_notes.items():
        if not isinstance(n, dict) or set(n) != {"declared_lifetime", "declared_revocation", "scope_note"}:
            raise ValueError("grant note %s has exactly declared_lifetime, declared_revocation and scope_note" % name)
        out[name] = credentials.ExposureNote(n["declared_lifetime"], n["declared_revocation"], n["scope_note"])
    return out


def _result(c, status, **extra):
    out = {"ok": False, "status": status, "run_id": c.req.run_id, "attempt_id": c.req.attempt_id, "blocking": [],
           "process": {"pid": os.getpid(), "pgid": os.getpgrp(), "sid": os.getsid(0), "core_limit": resource.getrlimit(resource.RLIMIT_CORE)[0]}}
    out.update(extra)
    try:
        out["blocking"] = _blocking(c)
    except Exception as e:  # noqa: BLE001
        out["blocking_error"] = getattr(e, "code", type(e).__name__)
    return out


def _error(e):
    return {"code": getattr(e, "code", type(e).__name__), "message": str(getattr(e, "message", e))[:300], "detail": getattr(e, "detail", None)}


def controller_main(req, env=None, *, mode="run"):
    """Run the attempt in THIS process (the dedicated controller). Returns the result dict; library and CLI share it. `mode`
    `cleanup` opens the same session and only cleans up what the attempt owns (a controller with a live lease). A failure
    before the session exists is `refused` (nothing was touched); a failure after it is `failed` with what still blocks."""
    env = env or Env()
    try:
        with open_session(req, env, mode=mode) as c:
            c.launched = False
            if mode == "cleanup":
                return _cleanup_only(c)
            try:
                return _drive(c)
            except Exception as e:  # noqa: BLE001 - worker codes and the store's own (stale_lease, attempt_sealed, ...) are reported as they are
                out = _result(c, "failed", error=_error(e))
                if not (c.launched and any(r["role"] == "worker" for r in _rows(c))):     # no worker was ever intended: nothing can be running
                    out["cleanup"] = _abort_cleanup(c, getattr(e, "code", type(e).__name__))
                    out["blocking"] = _blocking(c)
                return out
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "status": "refused", "run_id": req.run_id, "attempt_id": req.attempt_id, "error": _error(e), "blocking": None}


def _abort_cleanup(c, why):
    """A run that failed BEFORE its worker was launched produced nothing: the controller records that for every required output (an
    explicit, recorded decision, never a silent one) and cleans up what it created. A worker that was launched is never treated so."""
    try:
        for name in c.ledger.missing():
            c.ledger.declare_absent(name, "the run failed before the worker was launched: %s" % why)
        return cleanup_mod.cleanup_attempt(c.fence, rows=lambda: _rows(c), observe=c.tracker.observe, ledger=c.ledger, meta=_meta(c))
    except Exception as e:  # noqa: BLE001
        return {"complete": False, "error": _error(e)}


def _cleanup_only(c):
    rep = cleanup_mod.cleanup_attempt(c.fence, rows=lambda: _rows(c), observe=c.tracker.observe, ledger=c.ledger, meta=_meta(c))
    return _result(c, "completed" if rep["complete"] else "cleanup_incomplete", ok=rep["complete"], cleanup=rep)


def _meta(c):
    return lambda **extra: c.runtime.meta(c.read_client, **extra)


def _drive(c):
    req, env = c.req, c.env
    spec = req.launch_spec()
    if req.backend == "host":
        return _drive_host(c, spec)
    if req.backend != "container":
        raise _fail("capability_unavailable", "backend_not_wired", "run.py drives the container and host backends only")
    img = _verify_image(c)
    egress_img = _verify_egress_image(c, img)
    backend = container.ContainerBackend(
        c.fence, image=img, epoch=lambda: c.runtime.current_epoch(c.read_client), label=c.node.profile, lease_budget=c.timeouts.lease,
        runtime_id=req.runtime_id, track=c.tracker, meta=_meta(c), closure_check=env.closure_check or (lambda: _closure_check(c)),
        continuity_check=lambda: c.runtime.require_continuity(c.read_client), egress_image=egress_img)
    c.backend = backend
    binding = _a1_binding(c, img, egress_img)
    neg = _negotiate(c, backend, req, binding)
    env.point("after_negotiate")
    out = {"negotiated": {"backend": neg.backend, "network_policy": neg.network_policy, "status": neg.status, "checks": list(neg.checks)}}
    if neg.egress is not None:
        out["negotiated"]["egress"] = {"profile": neg.egress.profile, "policy_digest": neg.egress.policy_digest,
                                       "binding_digest": neg.egress.binding_digest, "hosts": list(neg.egress.hosts),
                                       "enforcement_image": {"image_id": egress_img.image_id,
                                                             "dockerfile_sha256": egress_img.provenance.get("dockerfile_sha256")}}
    os.close(fs.open_dir_chain(req.scratch(), create_missing=True, private_leaf=True, owners=env.owners, allow_sticky=env.allow_sticky))
    source = workspace.acquire_source(req.repo, req.sha, req.scratch(), depth=req.depth, owners=env.owners, allow_sticky=env.allow_sticky)
    try:
        ws = workspace.provision(c.fence, source, image=img, runtime_id=req.runtime_id, track=c.tracker)
    finally:
        source.close()
    env.point("after_provision")
    c.ledger.declare_required(list(req.required))
    prepared = None
    if req.grants:
        prepared = credentials.prepare(list(req.grants), declared=spec.required_credential_names, profile=c.node.profile,
                                       network_policy=req.network_policy, run_id=req.run_id, attempt_id=req.attempt_id,
                                       environ=env.environ if env.environ is not None else os.environ, authorization=req.authorization,
                                       registry=c.registry, prerequisites_verified=True,
                                       enforcement_verified=neg.status == "enforced", egress=neg.egress,
                                       egress_verified=policy.egress_verified(neg), binding=binding)
        notes = _notes(req)
        c.tracker.on_worker = lambda oid: credentials.record_exposures(
            c.store, prepared, holder=req.holder, token=req.token, attempt_id=req.attempt_id, worker_obligation_id=oid, notes=notes,
            request_prefix="exp:%s" % req.attempt_id)
    missing = sorted(set(spec.required_credential_names) - set(prepared.names if prepared else ()))
    if missing:
        raise _fail("credential_unavailable", "required_not_granted", "declared credential(s) not granted: %s" % ", ".join(missing), missing=missing)
    env.point("before_launch")
    c.launched = True
    limits = base.Limits(**req.limits) if req.limits else None
    handle = backend.launch(spec, ws, prepared, neg.network_policy, limits, egress=neg.egress)    # only the negotiated snapshot (finding 4)
    env.point("after_launch")
    pump = OutputPump(backend.output(handle), os.path.join(c.fence.path, "output.log"), prepared.redactor() if prepared else None).start()
    elog = backend.egress_log(handle) if neg.egress is not None else None
    epump = OutputPump(elog, os.path.join(c.fence.path, "egress.log"), prepared.redactor() if prepared else None).start() if elog else None
    if epump is not None:
        out["egress_log"] = "egress.log"
    monitor = workspace.DiskMonitor(c.read_client, ws.volume_names(), cancel=lambda err: c.cancels.request("disk-monitor", "disk_quota_exceeded"),
                                    **({"threshold": req.disk_threshold} if req.disk_threshold else {}), interval=env.disk_interval_s)
    exit_info, cancelled = _wait(c, backend, handle, spec, monitor)
    env.point("after_exit")
    out["exit"] = None if exit_info is None else dataclasses.asdict(exit_info)
    if cancelled:
        prog = cancel_mod.Canceller(backend, handle, c.cancels, clock=c.clock, sleeper=c.sleeper, grace_s=req.grace_s,
                                    poll_s=min(0.5, max(0.01, req.grace_s / 4)),
                                    observe=(lambda: _egress_observe(c, backend, handle)) if neg.egress is not None else None).execute()
        out["cancel"] = prog
        env.point("after_cancel")
        if not prog["verified"]:
            backend.close()
            return _result(c, "termination_unverified", error={"code": "termination_unverified", "message": "the worker's termination was not verified: "
                           "nothing is removed, collected or cleaned up", "detail": {"stages": prog["stages"], "cancel_reason": prog["request"].get("reason")}}, **out)
    pump.join()
    if epump is not None:
        epump.join(timeout=2)
    backend.close()
    left = backend.discard(handle)
    env.point("after_discard")
    if left:
        return _result(c, "cleanup_incomplete", error={"code": "cleanup_incomplete", "message": "the worker's resources were not all removed",
                       "detail": {"leftover": [list(x) for x in left]}}, **out)
    error = None
    try:
        collected = handoff.collect(c.fence, ws, image=img, worker_id=handle.container_id, reports=list(spec.expected_artifacts), required=list(req.required),
                                    runtime_id=req.runtime_id, track=c.tracker, owners=env.owners, allow_sticky=env.allow_sticky)
        env.point("after_collect")
        q = quarantine.Quarantine.open(req.runs(), req.repo, service_uid=c.node.service_uid, owners=env.owners, allow_sticky=env.allow_sticky)
        acc = q.admit(collected, run_id=req.run_id, attempt_id=req.attempt_id, base_sha=req.sha, depth=req.depth or 1, guard=c.fence.guarded_call)
        out["accepted"] = None if acc is None else dataclasses.asdict(acc)
        out["collected"] = sorted(collected.files)
        env.point("after_admit")
    except WorkerError as e:
        error = _error(e)
    env.point("before_cleanup")
    try:
        rep = cleanup_mod.cleanup_attempt(c.fence, rows=lambda: _rows(c), observe=c.tracker.observe, ledger=c.ledger, meta=_meta(c))
    except WorkerError as e:
        rep = None
        error = error or _error(e)
    env.point("after_cleanup")
    done = rep is not None and rep["complete"]
    status = "cancelled" if cancelled else ("completed" if done and error is None else ("cleanup_incomplete" if rep is not None and not done else "failed"))
    ok = done and error is None
    if cancelled:
        ok, error = _egress_outcome(c, ok, error)
    return _result(c, status, ok=ok, cleanup=rep, error=error, output_bytes=pump.bytes, **out)


# ── the host backend (T13a) ───────────────────────────────────────────────────────────────────────
def _negotiate_host(c, req):
    conn = _store_conn(c.store)
    try:
        return policy.negotiate(c.node, policy.Request(backend=req.backend, network_policy=req.network_policy, trusted_host=req.trusted_host,
                                                       authorization=req.authorization, grants=tuple(g.partition("=")[0] for g in req.grants)),
                                store=conn, registry=c.registry, run_id=req.run_id, attempt_id=req.attempt_id, session="controller",
                                unattended=req.unattended, euid=c.env.euid, accounts=c.env.accounts, console=c.env.console)
    finally:
        conn.close()


def _host_checkout(c, source, workspace_root):
    """The authorized commit as a working tree in an owner-only directory: `git checkout` of `refs/wf/base` from the scratch repository
    (hardened environment, no hook, filter or config of the source). The directory outlives the run (the host has no handoff)."""
    req, env = c.req, c.env
    kw = dict(owners=env.owners, allow_sticky=env.allow_sticky)
    path = os.path.join(workspace_root, "ws-%s" % secrets.token_hex(8))
    os.close(fs.open_dir_chain(path, create_missing=True, private_leaf=True, **kw))
    git = workspace.git_executable(None, **kw)
    # `repo.git` is the scratch repository `workspace.acquire_source` creates inside `source.scratch`
    workspace._git(git, ["--git-dir", os.path.join(source.scratch, "repo.git"), "--work-tree", path, "checkout", "-q", "-f", "refs/wf/base", "--", "."],
                   cwd=path)
    return path


def _host_output(c, backend, handle, prepared):
    """The worker's combined output, capped and redacted (best effort, plan §10.8), to `<attempt>/output.log` like the container's.
    Over `OUTPUT_MAX` (A4) it keeps the first half and the last half around one marker line; each part is read with `REDACT_MARGIN`
    extra raw bytes on its inner side and redacted before it is cut, so a granted value straddling a cut is not kept in part."""
    redactor = prepared.redactor() if prepared else None
    red = redactor.redact if redactor is not None else (lambda b: b)
    with open(backend.output_path(handle), "rb") as f:
        size = os.fstat(f.fileno()).st_size
        if size <= OUTPUT_MAX:
            data = red(f.read(OUTPUT_MAX))
        else:
            head_max = OUTPUT_MAX // 2
            tail_max = OUTPUT_MAX - head_max
            head = red(f.read(head_max + REDACT_MARGIN))[:head_max]
            f.seek(max(0, size - tail_max - REDACT_MARGIN))
            tail = red(f.read())
            tail = tail[-tail_max:] if tail_max else b""
            data = head + truncation_marker(size - OUTPUT_MAX) + tail
    fd = os.open(os.path.join(c.fence.path, "output.log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    return len(data)


def _drive_host(c, spec):
    req, env = c.req, c.env
    if req.required or spec.expected_artifacts:
        raise _fail("capability_unavailable", "host_handoff_unsupported", "the host backend has no artifact handoff: a run that requires outputs "
                    "needs the container backend")
    kw = dict(owners=env.owners, allow_sticky=env.allow_sticky)
    host_scratch = os.path.join(req.scratch(), "host")
    os.close(fs.open_dir_chain(host_scratch, create_missing=True, private_leaf=True, **kw))
    backend = host.HostBackend(run_id=req.run_id, attempt_id=req.attempt_id, scratch_root=host_scratch,
                               trusted_host=req.trusted_host, profile=c.node.profile, lease_budget=c.timeouts.lease, euid=env.euid,
                               track=c.tracker, platform=env.host_platform, harness_config_root=req.harness_config_root, **kw)
    c.backend = backend
    neg = _negotiate_host(c, req)
    env.point("after_negotiate")
    out = {"negotiated": {"backend": neg.backend, "network_policy": neg.network_policy, "status": neg.status, "checks": list(neg.checks)}}
    source = workspace.acquire_source(req.repo, req.sha, req.scratch(), depth=req.depth, **kw)
    try:
        ws_path = _host_checkout(c, source, req.scratch())
    finally:
        source.close()
    ws = backend.issue_workspace(ws_path)
    out["workspace"] = ws_path
    prepared = None
    if req.grants:
        prepared = credentials.prepare(list(req.grants), declared=spec.required_credential_names, profile=c.node.profile,
                                       network_policy=req.network_policy, run_id=req.run_id, attempt_id=req.attempt_id,
                                       environ=env.environ if env.environ is not None else os.environ, authorization=req.authorization,
                                       registry=c.registry, prerequisites_verified=True, enforcement_verified=False)
        notes = _notes(req)
        c.tracker.on_worker = lambda oid: credentials.record_exposures(
            c.store, prepared, holder=req.holder, token=req.token, attempt_id=req.attempt_id, worker_obligation_id=oid, notes=notes,
            request_prefix="exp:%s" % req.attempt_id)
    missing = sorted(set(spec.required_credential_names) - set(prepared.names if prepared else ()))
    if missing:
        raise _fail("credential_unavailable", "required_not_granted", "declared credential(s) not granted: %s" % ", ".join(missing), missing=missing)
    env.point("before_launch")
    c.launched = True
    handle = backend.launch(spec, ws, prepared, req.network_policy, base.Limits(**req.limits) if req.limits else None)
    if backend.harness_config is not None:            # A2: a launch fact like the workspace (no secret in either)
        out["harness_config"] = {"name": backend.harness_config[0], "path": backend.harness_config[1]}
    env.point("after_launch")
    exit_info, cancelled = _wait(c, backend, handle, spec, None)
    env.point("after_exit")
    out["exit"] = None if exit_info is None else dataclasses.asdict(exit_info)
    if cancelled:
        out["cancel"] = cancel_mod.Canceller(backend, handle, c.cancels, clock=c.clock, sleeper=c.sleeper, grace_s=req.grace_s,
                                             poll_s=min(0.5, max(0.01, req.grace_s / 4)), witness=c.witness).execute()
        env.point("after_cancel")
    try:
        out["output_bytes"] = _host_output(c, backend, handle, prepared)
    except OSError as e:
        out["output_error"] = type(e).__name__
    c.tracker.observe()                              # the inspector judges the group: released only on a verified-gone group
    blocking = _blocking(c)
    if blocking:
        return _result(c, "termination_unverified", error={"code": "termination_unverified", "message": "the host worker's process group is not verified "
                       "gone (a surviving member, or a remainder this platform cannot scan): its obligation blocks release", "detail": {
                           "cancel": out.get("cancel", {}).get("survivors")}}, **out)
    return _result(c, "cancelled" if cancelled else "completed", ok=True, **out)


def _wait(c, backend, handle, spec, monitor):
    """Wait on the worker in slices; between slices look for a cancellation request, the disk monitor and the lease budget.
    Returns `(ExitInfo or None, cancelled)`."""
    env = c.env
    budget = Deadline(c.clock, spec.timeout_s)
    nxt = Deadline(c.clock, 0)
    env.point("before_wait")
    while True:
        if c.cancels.requested() is not None:
            return None, True
        if budget.expired():
            c.cancels.request("controller", "timeout")
            return None, True
        if monitor is not None and nxt.expired():
            try:
                monitor.poll_once()
            except Exception:  # noqa: BLE001 - a failed poll is `unavailable`, never an answer
                pass
            nxt = Deadline(c.clock, env.disk_interval_s)
            if c.cancels.requested() is not None:
                return None, True
        if _egress_lost(c, backend, handle):      # WF-008C AC-5.2: a lost enforcement plane cancels the run; it never degrades to another path
            return None, True
        witness = getattr(c, "witness", None)
        if witness is not None:                    # a host worker's tree, recorded again each slice: a child that escapes later is still a pair
            witness.snapshot()
            env.point("wait_slice")
        try:
            exit_info = backend.wait(handle, env.slice_s)
        except WorkerError as e:
            if e.code != "timeout":
                raise
            continue
        # I11: the worker exited, but the plane may have been lost while it ran (inside the last slice). Checked once more, before
        # anything is collected: a run whose mandatory enforcement was lost is never reported as a successful execution.
        return exit_info, _egress_lost(c, backend, handle)


def _egress_lost(c, backend, handle):
    """WF-008C: the enforcement plane of a controlled-egress handle, checked. A lost (or unobservable: fail closed) plane records the
    cancellation request `egress-health` / `egress_enforcement_lost` in the attempt's durable cancel ledger (the first request stands)
    and returns True; the caller cancels, verifies termination and cleans up as for any cancellation. Other handles: False."""
    health = getattr(backend, "health", None)
    if health is None:
        return False
    try:
        lost = health(handle)
    except Exception:  # noqa: BLE001 - an unobservable plane is a lost one (fail closed)
        lost = ["unobservable"]
    if not lost:
        return False
    c.egress_lost = list(lost)
    c.cancels.request("egress-health", EGRESS_LOST)
    return True


def _egress_observe(c, backend, handle):
    """I11a: while a cancellation whose first request is NOT the enforcement loss (an operator's, a timeout) is still unverified, the
    plane is observed again; a loss (or an unobservable plane: fail closed) is remembered and returned, and `Canceller` records it in
    the ledger's progress next to the first request. It never re-labels that request."""
    if getattr(c, "egress_lost", None):
        return c.egress_lost
    if ((c.cancels.requested() or {}).get("reason")) == EGRESS_LOST:
        return None
    health = getattr(backend, "health", None)
    if health is None:
        return None
    try:
        lost = health(handle)
    except Exception:  # noqa: BLE001 - an unobservable plane is a lost one (fail closed)
        lost = ["unobservable"]
    if lost:
        c.egress_lost = list(lost)
        return c.egress_lost
    return None


def _egress_outcome(c, ok, error):
    """I11: the outcome of an attempt whose cancellation was requested because its enforcement plane was lost (the ledger's FIRST request
    names it, so an operator cancel that came first stays an operator cancel). Same status as any cancellation (WF-008A); never `ok`;
    the error names the loss, and an error the attempt also met is kept in its detail. Not a retry signal: nothing here retries."""
    first = c.cancels.requested() or {}
    if first.get("reason") != EGRESS_LOST:
        if not getattr(c, "egress_lost", None):
            return ok, error
        # I11a: another request came first (it stands: the ledger is not re-labelled), and the plane was lost before termination was
        # verified - the loss stays visible: never `ok`, the error names it, the first request is in its detail
        detail = {"by": "egress-health", "lost": c.egress_lost, "first_request": {"by": first.get("by"), "reason": first.get("reason")}}
        if error is not None:
            detail["also"] = error
        return False, {"code": EGRESS_LOST, "message": "the run's egress enforcement was lost while its cancellation (%s) was not yet verified"
                       % first.get("reason"), "detail": detail}
    detail = {"by": first.get("by"), "lost": getattr(c, "egress_lost", None)}
    if error is not None:
        detail["also"] = error
    return False, {"code": EGRESS_LOST, "message": "the run's egress enforcement was lost: the attempt was cancelled, not completed", "detail": detail}


# ── the dedicated controller process ──────────────────────────────────────────────────────────────
def _child_environ(req, environ):
    """The constructed environment of the controller process: PATH only, plus exactly the variables the `env:` grants name."""
    out = {"PATH": "/usr/bin:/bin"}
    for g in req.grants:
        kind, _, ref = g.partition("=")[2].partition(":")
        if kind == "fd":
            raise _fail("credential_source_unsupported", "fd_not_inheritable", "an fd source cannot cross to the dedicated controller process")
        if kind == "env" and ref in environ:
            out[ref] = environ[ref]
    return out


def data_root_reader(env):
    """The data-root evidence reader of a runtime opened by this process: the injected one, else the identity of the node's
    `data_root` path (`node.identity_reader`), else None (continuity is then `unknown`: `data_root_unverifiable`)."""
    if env.data_root_reader is not None:
        return env.data_root_reader
    return node_mod.identity_reader(env.data_root) if env.data_root else None


def spawn_controller(req, *, mode="run", popen=subprocess.Popen, script=SCRIPT, environ=None, interpreter=None, env=None):
    """Start the attempt's dedicated controller process (plan §5.2) and return `(process, request_path, result_path)`. Interpreter
    `-I -S`, the first stage (it is `forge-worker.py`'s first act), the constructed environment, stdin `/dev/null`, `close_fds`,
    its own session. The request file is owner-only and holds no credential value. `env` supplies only the filesystem rules
    (`owners`, `allow_sticky`) for the owner-only scratch directory that holds it."""
    base_dir = req.scratch()
    os.close(fs.open_dir_chain(base_dir, create_missing=True, private_leaf=True, owners=getattr(env, "owners", None),
                               allow_sticky=getattr(env, "allow_sticky", False)))
    d = os.path.join(base_dir, "ctl-%s" % secrets.token_hex(8))
    os.mkdir(d, 0o700)
    rp, resp = os.path.join(d, "request.json"), os.path.join(d, "result.json")
    fd = os.open(rp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        os.write(fd, json.dumps(req.to_data(), sort_keys=True).encode())
    finally:
        os.close(fd)
    argv = [interpreter or sys.executable, "-I", "-S", script, "controller", "--mode", mode, "--request", rp, "--result", resp]
    if getattr(env, "data_root", None):
        argv += ["--data-root", env.data_root]
    proc = popen(argv, env=_child_environ(req, os.environ if environ is None else environ), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 close_fds=True, start_new_session=True)
    return proc, rp, resp


def run_attempt(req, *, mode="run", timeout=None, env=None, **spawn_kw):
    """The library entry: spawn the dedicated controller, wait for it, return its result. A controller that died without a
    result (killed, crashed) is `controller_died`: nothing is concluded, the attempt is for `reconcile_attempt`."""
    proc, rp, resp = spawn_controller(req, mode=mode, env=env, **spawn_kw)
    try:
        rc = proc.wait(timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "status": "controller_timeout", "run_id": req.run_id, "attempt_id": req.attempt_id, "pid": proc.pid, "blocking": None}
    try:
        with open(resp, "r", encoding="utf-8") as f:
            res = json.load(f)
    except (OSError, ValueError):
        res = {"ok": False, "status": "controller_died", "run_id": req.run_id, "attempt_id": req.attempt_id, "returncode": rc, "blocking": None}
    finally:
        for p in (rp, resp):
            try:
                os.unlink(p)
            except OSError:
                pass
        try:
            os.rmdir(os.path.dirname(rp))
        except OSError:
            pass
    return res


def controller_entry(request_path, result_path, mode="run", env=None):
    """What `forge-worker.py controller` runs inside the dedicated process: read the request, drive, write the result atomically."""
    with open(request_path, "r", encoding="utf-8") as f:
        req = RunRequest.from_data(json.load(f))
    res = controller_main(req, env, mode=mode)
    tmp = result_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(res, f, sort_keys=True, default=str)
    os.rename(tmp, result_path)
    return res


# ── the verifier (library entry of `forge-worker reconcile`) ──────────────────────────────────────
def _gated(state_dir, env, kw):
    """The trusted-invocation and node binding checks (plan §5.1, §8.9) in front of an operation on an attempt: `(node, digest)`. An attempt
    operation needs a provisioned node (it is what authorizes a takeover and what the attempt is bound to): none is a refusal."""
    node, digest = node_mod.gate(state_dir, euid=env.euid, accounts=env.accounts, console=env.console, layers=env.layers, **kw)
    if node is None:
        node_mod.load(state_dir, **kw)
    return node, digest


def _verifier_env(state_dir, runs_root, repo, env, digest, kw, **extra):
    """The `reconcile.Env` of a verifier or an inspector process on this node."""
    from . import reconcile as rc
    clock = env.clock or MonotonicClock()
    return rc.Env(runs_root=runs_root, open_runtime=lambda rid: runtime_mod.Runtime.open(state_dir, rid, clock=clock, sleeper=env.sleeper,
                                                                                        data_root_reader=data_root_reader(env), **kw, **env.runtime_kw),
                  node_digest=digest, store_factory=lambda: (env.store_open or _open_store)(repo), clock=clock, timeouts=env.timeouts,
                  sleeper=env.sleeper, roles=env.roles, reader=env.reader, fence_hooks=env.fence_hooks, host_platform=env.host_platform,
                  host_members=env.host_members, **kw, **extra)


def reconcile(state_dir, runs_root, repo, run_id, attempt_id, *, authorized_by, request_id, take_over_active_lease=False, env=None):
    """`reconcile.reconcile_attempt` wired for this node: the process is the attempt's verifier (one attempt per process, plan §5.2).
    `take_over_active_lease` is the explicit, recorded override of an active lease (plan §19.1): never the default, never
    an automatic fallback."""
    from . import reconcile as rc
    env = env or Env()
    kw = dict(owners=env.owners, allow_sticky=env.allow_sticky)
    _node, digest = _gated(state_dir, env, kw)
    store = (env.store_open or _open_store)(repo)
    try:
        ins = process_inspector(env)
        renv = _verifier_env(state_dir, runs_root, repo, env, digest, kw, take_over_active_lease=take_over_active_lease)
        return rc.reconcile_attempt(store, run_id, attempt_id, authorized_by=authorized_by, request_id=request_id, env=renv, inspector=ins)
    finally:
        store.close()


def inspect_attempt(state_dir, runs_root, repo, run_id, attempt_id, *, env=None):
    """`reconcile.inspect_attempt` wired for this node (library entry of `forge-worker inspect`): the read-only `inspector` role of plan
    §5.2 - no lock, no seal, no tombstone, no store write, no mutating request. It is gated like every operation on an attempt (euid 0
    refused, the service identity on an autonomous node, the node binding: plan §5.1, §8.9)."""
    from . import reconcile as rc
    env = env or Env()
    kw = dict(owners=env.owners, allow_sticky=env.allow_sticky)
    _node, digest = _gated(state_dir, env, kw)
    store = (env.store_open or _open_store)(repo)
    try:
        return rc.inspect_attempt(store, run_id, attempt_id, env=_verifier_env(state_dir, runs_root, repo, env, digest, kw))
    finally:
        store.close()


def request_cancel(state_dir, runs_root, run_id, attempt_id, *, by, reason, env=None):
    """Record a cancellation request for an attempt (library entry of `forge-worker cancel`). Signals nothing. Reports whether the
    attempt's controller is alive: if it is not, only `reconcile_attempt` can act on the attempt."""
    env = env or Env()
    kw = dict(owners=env.owners, allow_sticky=env.allow_sticky)
    node_mod.gate(state_dir, euid=env.euid, accounts=env.accounts, console=env.console, binding=False, **kw)      # trusted invocation (§5.1)
    adir = os.path.join(runs_root, run_id, attempt_id)
    os.close(fs.open_dir_chain(adir, private_leaf=True, **kw))          # an attempt that does not exist is refused, never created
    led = cancel_mod.CancelLedger(adir, **kw)
    res = led.request(by, reason)
    entries = fence_mod.parse_journal(_read_journal_bytes(adir, kw))
    res["controller_alive"] = cancel_mod.controller_alive(entries, env.reader)
    res["state"] = led.state()
    return res


def _read_journal_bytes(adir, kw):
    fd = fs.open_dir_chain(adir, private_leaf=True, **kw)
    try:
        try:
            return fs.read_file_at(fd, "ops.journal", 256 * 1024 * 1024, owners=kw.get("owners"), max_nlink=2)
        except WorkerError as e:
            if e.detail.get("reason") == "missing":
                return b""
            raise
    finally:
        os.close(fd)
