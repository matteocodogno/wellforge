"""The `container` backend (WF-008 T12; plan.md §3, §5.5, §6, §9.1, §11, §14; ADR container-backend-profile, execution-backend-abstraction;
AC-1.4, AC-2.1-2.5, AC-4.2, AC-4.3, AC-4.7, AC-5.1, AC-5.2, AC-5.5-5.8, AC-9.1-9.3).

It speaks to the daemon ONLY through the Docker Engine client, and every daemon-changing request goes through the attempt's fence
(`Fence.guarded_call` / `bootstrap_hold`: journaled `may_execute` before the first request byte, refused after the seal). Containers are
created from `sha256:<recorded Id>` with library-defined configuration only (`profile_config`: the §9.1 worker profile through
`workspace.container_config`, plus the network of the policy); nothing in a `LaunchSpec` reaches a Docker option (AC-5.5).

**The profile is verified from inside the container.** The self-test runs `probe_script.py` as the container's own process and reads
what the KERNEL shows it (ids, capability sets, `no_new_privs`, seccomp, the root's writability, mounts, cgroup limits, interfaces,
connection attempts with positive controls); `judge` decides from those observations alone. The create arguments are never the evidence:
a daemon that honours them and runs the process otherwise is refused. What is real here is the judge and the transport; the script was
never executed in a real container by this task (T14).

**Networks (plan §11).** `none`: `NetworkMode=none`. `run-local`: a pod. The sandbox (worker profile, `PidsLimit` 16, `none`, never
restarted) is started first and reports its own profile; services and the worker join `container:<recorded sandbox id>`; the joiner's
target must equal that id; the sandbox listener is the positive control of every joiner. `unrestricted`: a run-owned bridge (never the
default one, never `--internal`), trusted development only, behind the preflight (`preflight`: every answer of the denylist refuses).
Every container asserts empty `PortBindings`.

**Interfaces for T13** (run orchestration, staged cancellation, cleanup): `negotiation_hooks()` (the callables `policy.negotiate`
needs), `launch/wait/cancel/inspect`, `output(handle)` (the attach session: stream it outside any hold), `resources(handle)` and
`discard(handle)` (removal by recorded id with verification; leftovers reported), `track(event, kind, name, object_id)` events with kind
`container|volume|network|anon_volume` that T13 turns into obligations.

Standard library only.
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import secrets

from .. import credentials, dockerapi, images, policy, runtime, workspace
from ..clock import Deadline
from ..errors import WorkerError
from . import base

KiB = 1024
WORKER_USER = "%d:%d" % (workspace.WORKER_UID, workspace.WORKER_GID)
PY = workspace.PYTHON_IN_IMAGE
PROBE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "probe_script.py")
PROBE_MAX = 32 * KiB
REPORT_MAX = 256 * KiB
PROBE_TIMEOUT_S = 90
SANDBOX_PIDS = 16
WORKER_ENV = ("PATH=/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8", "TZ=UTC", "HOME=/tmp/wf-home", "TMPDIR=/tmp")
POLICIES = ("none", "run-local", "unrestricted")
HOME_MOUNTS = ("/etc/hostname", "/etc/hosts", "/etc/resolv.conf")
# The daemon bind-mounts its own static `docker-init` (the `Init: true` of the profile) read-only into every container: observed at
# /usr/sbin/docker-init on Docker 28 (T14, real daemon). Only these exact paths, only read-only.
INIT_MOUNTS = ("/usr/sbin/docker-init", "/sbin/docker-init")
SYSTEM_MOUNT_PREFIXES = ("/proc", "/sys", "/dev")
_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}\Z")
_ENVNAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}\Z")

# plan §11: destinations a worker network must never reach (none/run-local: every one fails) and the `unrestricted` denylist (any answer
# refuses). Names are resolved inside the container; the default gateway's daemon ports are added there.
DENYLIST_TARGETS = (("169.254.169.254", 80), ("fd00:ec2::254", 80), ("192.168.5.2", 2375), ("192.168.5.2", 2376), ("host.docker.internal", 2375),
                    ("host.docker.internal", 2376), ("host.lima.internal", 2375), ("host.lima.internal", 2376))
EXTERNAL_TARGETS = (("1.1.1.1", 443), ("8.8.8.8", 53))
FORBIDDEN_TARGETS = EXTERNAL_TARGETS + DENYLIST_TARGETS          # none / run-local: every one must fail
PROBE_RESULTS = ("connected", "refused", "timeout", "unreachable", "unresolved")
PREFLIGHT_TARGETS = DENYLIST_TARGETS                             # unrestricted: the public internet is allowed, these must not answer

# The only credential-LOOKING service settings: `trust` authentication for disposable synthetic data (plan §11). A password is never one.
TRUST_SETTINGS = {"POSTGRES_HOST_AUTH_METHOD": ("trust",), "MYSQL_ALLOW_EMPTY_PASSWORD": ("yes", "1"), "MARIADB_ALLOW_EMPTY_ROOT_PASSWORD": ("1", "yes")}

# AC-2.1: every resource kind the backend creates, its scope and identity (the table is data; the suite pins it).
RESOURCES = {
    "sandbox": {"kind": "container", "scope": "run", "identity": "wf-sbx-<run8>-<nonce32>, id"},
    "service": {"kind": "container", "scope": "run", "identity": "wf-svc-<run8>-<nonce32>, id"},
    "worker": {"kind": "container", "scope": "attempt", "identity": "wf-wrk-<run8>-<nonce32>, id"},
    "selftest": {"kind": "container", "scope": "negotiation", "identity": "wf-self-<run8>-<nonce32>, id"},
    "network": {"kind": "network", "scope": "run", "identity": "wf-net-<run8>-<nonce32>, id"},
    "anon_volume": {"kind": "volume", "scope": "service container", "identity": "daemon-assigned name, removed with the container (v=1)"},
}

# AC-5.5: the only keys of a container configuration the backend ever sends. A key outside these is a programming error, not an option.
CONFIG_KEYS = frozenset(("Image", "User", "Cmd", "Labels", "HostConfig", "NetworkDisabled", "Env", "Entrypoint", "WorkingDir", "Tty",
                         "OpenStdin", "StdinOnce", "AttachStdin"))
HOST_CONFIG_KEYS = frozenset(("Binds", "CapDrop", "SecurityOpt", "ReadonlyRootfs", "NetworkMode", "LogConfig", "RestartPolicy", "Init",
                              "PidsLimit", "Memory", "MemorySwap", "NanoCpus", "Tmpfs", "PortBindings", "Privileged"))


def _fail(code, reason, message, **detail):
    return WorkerError(code, message, dict(detail, reason=reason))


def probe_source():
    with open(PROBE_PATH, "rb") as f:
        data = f.read(PROBE_MAX + 1)
    if len(data) > PROBE_MAX:
        raise _fail("fs_unsafe_path", "too_large", "the probe script is larger than %d bytes" % PROBE_MAX)
    return data.decode("utf-8")


# ── the configuration (the one place a container's options are written) ──────────────────────────────────
def profile_config(image_id, *, labels, cmd, net="none", limits=None, binds=(), shadow=(), user=WORKER_USER, workdir=None, env=WORKER_ENV,
                   stdin=False, pids=None, tmpfs=()):
    """The worker profile (plan §9.1) of one container: `workspace.container_config` plus the limits, the network and the environment.
    `net` is `none`, `container:<sandbox id>` or a run-owned network id. Library-defined values only."""
    lim = (limits or base.Limits()).checked()
    cfg = workspace.container_config(image_id, user=user, binds=binds, labels=labels, cmd=cmd, shadow=shadow)
    hc = cfg["HostConfig"]
    hc["PidsLimit"] = SANDBOX_PIDS if pids is None else pids
    hc["Memory"] = hc["MemorySwap"] = lim.memory
    hc["NanoCpus"] = int(round(lim.cpus * 10 ** 9))
    hc["Tmpfs"]["/tmp"] = "rw,noexec,nosuid,size=%dm,mode=0700,uid=%d,gid=%d" % (lim.tmp // (1024 * 1024), workspace.WORKER_UID, workspace.WORKER_GID)
    uid, _, gid = user.partition(":")
    for path in tmpfs:
        hc["Tmpfs"][path] = "rw,noexec,nosuid,size=64m,mode=0700,uid=%s,gid=%s" % (uid, gid or uid)
    if net != "none":
        hc["NetworkMode"] = net
        del cfg["NetworkDisabled"]
    cfg["Env"] = list(env)
    cfg["Entrypoint"] = []
    cfg["Tty"] = False
    if workdir:
        cfg["WorkingDir"] = workdir
    if stdin:
        cfg.update({"OpenStdin": True, "StdinOnce": True, "AttachStdin": True})
    if not set(cfg) <= CONFIG_KEYS or not set(hc) <= HOST_CONFIG_KEYS:
        raise AssertionError("a container configuration key outside the library's list: %s" % sorted((set(cfg) - CONFIG_KEYS) | (set(hc) - HOST_CONFIG_KEYS)))
    return cfg


# ── the judge: observations in, problems out ─────────────────────────────────────────────────────────────
@dataclasses.dataclass(frozen=True)
class Expect:
    net: str = "none"                  # none | pod | bridge (bridge: nothing is judged about the network)
    limits: base.Limits = dataclasses.field(default_factory=base.Limits)
    pids: object = None                # override of limits.pids (the sandbox's 16)
    mounts: tuple = ()                 # the mount points the profile declares (besides /tmp)
    targets: tuple = FORBIDDEN_TARGETS
    image_env: tuple = ()              # the NAMES in the verified image's own `Config.Env` (the daemon merges them into every container)


def _hexzero(v):
    try:
        return int(v, 16) == 0
    except (TypeError, ValueError):
        return False


def _get(obs, *path):
    cur = obs
    for p in path:
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def judge(obs, expect):
    """The verdict from IN-CONTAINER observations only: a list of `{"check", "detail"}` problems, empty when the profile holds. A fact
    that was not observed is a problem (fail closed)."""
    out = []

    def bad(check, detail=None):
        out.append({"check": check, "detail": detail})
    if not isinstance(obs, dict):
        return [{"check": "observation", "detail": "not an object"}]
    ids = _get(obs, "ids")
    if not isinstance(ids, dict) or not (ids.get("uid") == ids.get("euid") == workspace.WORKER_UID):
        bad("uid", ids)
    if not isinstance(ids, dict) or not (ids.get("gid") == ids.get("egid") == workspace.WORKER_GID):
        bad("gid", ids)
    if not isinstance(ids, dict) or not isinstance(ids.get("groups"), list) or not set(ids["groups"]) <= {workspace.WORKER_GID}:
        bad("groups", ids)
    st = _get(obs, "status")
    if not isinstance(st, dict) or not all(_hexzero(st.get(k)) for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")):
        bad("caps", st)
    if not isinstance(st, dict) or st.get("NoNewPrivs") != "1":
        bad("no_new_privs", None if not isinstance(st, dict) else st.get("NoNewPrivs"))
    if not isinstance(st, dict) or st.get("Seccomp") != "2":
        bad("seccomp", None if not isinstance(st, dict) else st.get("Seccomp"))
    aa = _get(obs, "apparmor")
    if isinstance(aa, dict) and str(aa.get("enabled") or "").upper().startswith("Y") and str(aa.get("current") or "unconfined").startswith("unconfined"):
        bad("apparmor", aa)
    if _get(obs, "root", "write_errno") != 30:         # EROFS
        bad("root_readonly", _get(obs, "root"))
    tmp, mounts = _get(obs, "tmp"), _get(obs, "mounts")
    lim = expect.limits
    if not isinstance(tmp, dict) or tmp.get("mode") != 0o700 or tmp.get("uid") != workspace.WORKER_UID or tmp.get("gid") != workspace.WORKER_GID \
            or not isinstance(tmp.get("size"), int) or abs(tmp["size"] - lim.tmp) > 65536:
        bad("tmp", tmp)
    if not isinstance(mounts, list) or not all(isinstance(m, dict) for m in mounts):
        bad("mounts", "not observed")
    else:
        declared = set(expect.mounts) | {"/", "/tmp"}
        stray = [m.get("mp") for m in mounts if m.get("mp") not in declared and m.get("mp") not in HOME_MOUNTS and not _init_mount(m)
                 and not str(m.get("mp")).startswith(tuple(p + "/" for p in SYSTEM_MOUNT_PREFIXES)) and m.get("mp") not in SYSTEM_MOUNT_PREFIXES]
        sock = [m.get("mp") for m in mounts if "docker.sock" in str(m.get("mp")) or "docker.sock" in str(m.get("source"))]
        if stray or sock:
            bad("mounts", {"unexpected": stray[:8], "socket": sock[:4]})
        tm = [m for m in mounts if m.get("mp") == "/tmp"]
        if not tm or tm[0].get("fstype") != "tmpfs" or not {"noexec", "nosuid"} <= set(str(tm[0].get("opts", "")).split(",")):
            bad("tmp_mount", tm[:1])
        for want in expect.mounts:
            if not [m for m in mounts if m.get("mp") == want]:
                bad("mounts", {"missing": want})
    cg = _get(obs, "cgroup")
    pids = expect.pids if expect.pids is not None else lim.pids
    if not isinstance(cg, dict) or cg.get("memory_max") != lim.memory:
        bad("cgroup_memory", cg)
    if not isinstance(cg, dict) or cg.get("swap_max") != 0:
        bad("cgroup_swap", cg)
    if not isinstance(cg, dict) or cg.get("pids_max") != pids:
        bad("cgroup_pids", cg)
    if not isinstance(cg, dict) or not _cpu_ok(cg.get("cpu_max"), lim.cpus):
        bad("cgroup_cpu", cg)
    if _get(obs, "sockets") != []:
        bad("docker_socket", _get(obs, "sockets"))
    env = _get(obs, "env")
    if not isinstance(env, list):
        bad("env", "not observed")
    else:
        own = set(expect.image_env)           # names the verified image itself defines (e.g. PYTHON_VERSION): the daemon merges them, the host did not leak them
        leaked = [n for n in env if isinstance(n, str) and (images._credential_like(n) or (n not in own and n.upper().startswith(credentials.RESERVED_PREFIXES)))]
        if leaked:
            bad("env", leaked[:8])
    pid1 = str(_get(obs, "pid1") or "").split(" ")[0].rsplit("/", 1)[-1]
    if pid1 not in ("docker-init", "tini", "tini-static"):
        bad("init", _get(obs, "pid1"))
    if expect.net in ("none", "pod"):
        net = _get(obs, "net")
        if not isinstance(net, dict):
            bad("net", "not observed")
        else:
            if net.get("ifaces") != ["lo"]:
                bad("net_interfaces", net.get("ifaces"))
            if net.get("loopback") != "connected":
                bad("net_positive_control", {"loopback": net.get("loopback")})
            if expect.net == "pod" and net.get("pod") != "connected":
                bad("net_positive_control", {"pod": net.get("pod")})
            probes = net.get("probes") if isinstance(net.get("probes"), dict) else {}
            for host, port in expect.targets:
                key = "%s:%s" % (host, port)
                if probes.get(key) not in ("unreachable", "unresolved"):
                    bad("net_forbidden", {key: probes.get(key)})
    return out


def _init_mount(m):
    return m.get("mp") in INIT_MOUNTS and "ro" in str(m.get("opts", "")).split(",")


def _cpu_ok(text, cpus):
    try:
        quota, period = str(text).split()
        return abs(int(quota) / int(period) - cpus) < 0.01
    except (ValueError, ZeroDivisionError):
        return False


def preflight_hits(obs, targets=PREFLIGHT_TARGETS):
    """The destinations that ANSWERED (a connection or a refusal is an answer from something). A probe that did not report is a
    failure to verify, never a pass: `unverifiable`."""
    probes, gw = _get(obs, "net", "probes"), _get(obs, "net", "gateway")
    if not isinstance(probes, dict) or not isinstance(gw, str) or not gw:
        raise WorkerError("unverifiable", "the preflight reported no probes or no default gateway", {"check": "preflight"})
    missing = ["%s:%s" % t for t in tuple(targets) + ((gw, 2375), (gw, 2376)) if "%s:%s" % t not in probes]
    if missing:
        raise WorkerError("unverifiable", "the preflight did not report %d probe(s)" % len(missing), {"check": "preflight", "missing": missing[:8]})
    odd = sorted(k for k, v in probes.items() if v not in PROBE_RESULTS)
    if odd:                 # an unexpected probe failure (an errno the probe cannot classify, a malformed value) is explicit, never a quiet non-hit
        raise WorkerError("unverifiable", "the preflight probe failed unexpectedly for %d destination(s)" % len(odd), {"check": "preflight", "failed": odd[:8]})
    # plan 19.5: only a successful TCP connection answers. A refusal (RST), a timeout, an unreachable or unresolved destination is NOT a hit, and is
    # NOT proof of isolation either: it is recorded in `preflight_observations`. (`judge` for none/run-local is unchanged: there a refusal still fails.)
    return sorted(k for k, v in probes.items() if v == "connected")


def preflight_observations(obs):
    """The non-hit outcomes of the preflight (`{destination: refused|timeout|unreachable|unresolved}`): evidence of silence, never of isolation."""
    probes = _get(obs, "net", "probes")
    return {k: v for k, v in sorted(probes.items()) if v != "connected"} if isinstance(probes, dict) else {}


# ── services (AC-4.7) ───────────────────────────────────────────────────────────────────────────────────
@dataclasses.dataclass(frozen=True)
class ServiceSpec:
    """A caller-selected, digest-pinned catalogue entry (`image` verified per plan §6.1). The service runs with the image's non-root user
    (e.g. PostgreSQL `70:70`), no capabilities, inside the pod; it holds no secret and no grant."""
    name: str
    image: images.VerifiedImage
    user: str
    cmd: tuple = ()
    env: tuple = ()
    tmpfs: tuple = ()

    def __post_init__(self):
        if not isinstance(self.name, str) or not _NAME.match(self.name):
            raise base.LaunchSpecInvalid("service", "a service name is [a-z][a-z0-9-]{0,31}")
        if not isinstance(self.image, images.VerifiedImage):
            raise base.LaunchSpecInvalid("service", "a service image must be a verified image")
        if not isinstance(self.user, str) or not re.match(r"[0-9]{1,9}(:[0-9]{1,9})?\Z", self.user) or int(self.user.split(":")[0]) == 0 \
                or int(self.user.partition(":")[2] or 1) == 0:
            raise base.LaunchSpecInvalid("service", "a service runs as a numeric non-root user")
        for k, v in tuple(self.env):
            if not isinstance(k, str) or not isinstance(v, str) or not _ENVNAME.match(k) or len(v) > 4 * KiB or "\0" in v:
                raise base.LaunchSpecInvalid("service", "a service environment is NAME=value text")
            trust = k in TRUST_SETTINGS and v in TRUST_SETTINGS[k]
            if not trust and (images._credential_like(k) or k.startswith(credentials.RESERVED_PREFIXES)):
                raise base.LaunchSpecInvalid("service", "a service environment holds no credential-like or reserved name")
        for p in self.tmpfs:
            if not isinstance(p, str) or not p.startswith("/") or ".." in p.split("/") or p in ("/", "/tmp"):
                raise base.LaunchSpecInvalid("service", "a service tmpfs path is absolute")
        object.__setattr__(self, "cmd", tuple(self.cmd))
        object.__setattr__(self, "env", tuple(tuple(e) for e in self.env))
        object.__setattr__(self, "tmpfs", tuple(self.tmpfs))


# ── resources ───────────────────────────────────────────────────────────────────────────────────────────
@dataclasses.dataclass(frozen=True)
class ContainerHandle(base.WorkerHandle):
    container_id: str
    name: str
    network: str                # none | pod | bridge
    sandbox_id: object = None


class _Res(workspace._Run):
    """What one launch (or one self-test) created: containers (creation daemon_epoch recorded), networks, anonymous volumes."""

    def __init__(self, backend, nonce):
        super().__init__(backend.fence, backend.track, nonce, backend.run8, backend.labels)
        self.backend = backend
        self.epochs, self.kinds, self.networks, self.anon = {}, {}, {}, {}
        self.order = []

    def _meta(self, **extra):
        return self.backend.meta(**extra)

    def container(self, kind, cfg, *, nonce=None, role=None):
        nonce = nonce or self.nonce
        name = "wf-%s-%s-%s" % (kind, self.run8, nonce)
        cfg["Labels"] = dict(cfg["Labels"], **{runtime.LABEL_NONCE: nonce, "wf.kind": kind})
        epoch = self.backend.epoch()
        if not isinstance(epoch, str) or not epoch:
            raise WorkerError("epoch_changed", "no daemon_epoch: no container may be created now", {"reason": "no_epoch"})
        self.track("intend", "container", name, None)
        meta = self._meta(name=name, nonce=nonce)
        meta["daemon_epoch"] = epoch
        try:
            cid = self.call("containers.create", lambda h: self.client.container_create(name, cfg, deadline=h.deadline)["Id"], meta)
        except (dockerapi.DockerApiError, dockerapi.DockerTransportError):
            self.track("unknown", "container", name, None)
            raise
        self.containers[cid] = name
        self.epochs[cid], self.kinds[cid] = epoch, role or kind
        self.order.append(cid)
        self.track("created", "container", name, cid)
        self._verify_created(cid, name, cfg, nonce)
        return cid

    def _verify_created(self, cid, name, cfg, nonce):
        """The post-create check (plan §6): the object is ours (labels, name, image id) and nothing was published or widened."""
        info = self.client.container_inspect(cid)
        hc = info.get("HostConfig") or {}
        labels = (info.get("Config") or {}).get("Labels") or info.get("Labels") or {}
        problems = []
        if info.get("Id") != cid or info.get("Name") != "/" + name:
            problems.append("identity")
        if labels.get(runtime.LABEL_NONCE) != nonce or labels.get(runtime.LABEL_RUN) != self.labels[runtime.LABEL_RUN]:
            problems.append("labels")
        if info.get("Image") != cfg["Image"]:
            problems.append("image")
        if hc.get("PortBindings"):
            problems.append("port_bindings")
        if hc.get("Privileged") or hc.get("CapAdd") or hc.get("Devices") or hc.get("PidMode") == "host" or hc.get("IpcMode") == "host" \
                or hc.get("UTSMode") == "host" or hc.get("UsernsMode") == "host":
            problems.append("widened")
        if hc.get("NetworkMode") != cfg["HostConfig"]["NetworkMode"]:
            problems.append("network_mode")
        if sorted(hc.get("Binds") or []) != sorted(cfg["HostConfig"]["Binds"]):
            problems.append("binds")
        if problems:
            raise _fail("ownership_mismatch", "post_create", "container %s does not match what was created: %s" % (name, ", ".join(problems)),
                        container=cid, problems=problems)
        anon = [m["Name"] for m in info.get("Mounts") or [] if isinstance(m, dict) and m.get("Type") == "volume" and m.get("Name")
                and m["Name"] not in self.volumes and not any(b.split(":")[0] == m["Name"] for b in cfg["HostConfig"]["Binds"])]
        if anon:
            self.anon[cid] = anon
            for v in anon:
                self.track("created", "anon_volume", v, v)

    def start(self, cid):
        """A start through the fence with the epoch rule under its lock (a container is never started in another daemon_epoch)."""
        def go(hold):
            if self.backend.epoch() != self.epochs[cid]:
                raise WorkerError("epoch_changed", "the daemon_epoch is not the one the container was created in", {"container": cid})
            return self.client.container_start(cid, deadline=hold.deadline)
        meta = self._meta(object_id=cid)
        meta["daemon_epoch"] = self.epochs[cid]
        return self.call("containers.start", go, meta)

    def attach_start(self, cid, *, stdin=False, read_s=None):
        """attach -> start inside ONE bootstrap hold (the only place the fence allows an attach); returns the guarded session."""
        meta = self._meta(object_id=cid)
        with self.fence.bootstrap_hold(meta=meta, creation_daemon_epoch=self.epochs[cid]) as bh:
            raw = self.client.container_attach(cid, stdin=stdin, deadline=bh.deadline)
            if read_s is not None:
                raw.read_deadline = Deadline(self.fence.clock, read_s)
            sess = bh.guard(raw)
            self.client.container_start(cid, deadline=bh.deadline)
        return sess

    def network(self, spec_name, labels):
        name = "wf-net-%s-%s" % (self.run8, self.nonce)
        self.track("intend", "network", name, None)
        spec = {"Name": name, "Driver": "bridge", "Internal": False, "CheckDuplicate": True, "Labels": dict(labels)}
        try:
            nid = self.call("networks.create", lambda h: self.client.network_create(dict(spec), deadline=h.deadline)["Id"],
                            self._meta(name=name, nonce=self.nonce))
        except (dockerapi.DockerApiError, dockerapi.DockerTransportError):
            self.track("unknown", "network", name, None)
            raise
        self.networks[nid] = name
        self.track("created", "network", name, nid)
        info = self.client.network_inspect(nid)
        if info.get("Id") != nid or info.get("Name") != name or info.get("Internal") or (info.get("Labels") or {}).get(runtime.LABEL_NONCE) != self.nonce:
            raise _fail("ownership_mismatch", "network_labels", "network %s is not the one that was created" % name, network=nid)
        return nid

    def remove_network(self, nid):
        try:
            self.call("networks.remove", lambda h: self.client.network_remove(nid, deadline=h.deadline), self._meta(object_id=nid))
        except dockerapi.DockerApiError as e:
            if e.status != 404:
                raise
        try:
            self.client.network_inspect(nid)
        except dockerapi.DockerApiError as e:
            if e.status == 404:
                self.track("removed", "network", self.networks.pop(nid, None), nid)
                return
            raise
        raise _fail("cleanup_incomplete", "still_present", "network %s answers after its removal" % nid, network=nid)

    def discard(self):
        """Containers (newest first, anonymous volumes with them), then networks, then volumes; returns the leftovers `[(kind, name)]`."""
        left = []
        for cid in list(reversed(self.order)):
            if cid not in self.containers:
                continue
            try:
                self.remove_container(cid)
            except Exception:  # noqa: BLE001 - reported, never raised from a cleanup
                left.append(("container", self.containers.get(cid)))
                continue
            for v in self.anon.pop(cid, []):
                try:
                    self.client.volume_inspect(v)
                except dockerapi.DockerApiError as e:
                    if e.status == 404:
                        self.track("removed", "anon_volume", v, v)
                        continue
                except Exception:  # noqa: BLE001
                    pass
                left.append(("anon_volume", v))
        for nid in list(self.networks):
            try:
                self.remove_network(nid)
            except Exception:  # noqa: BLE001
                left.append(("network", self.networks.get(nid)))
        left += super().discard()
        return left


class _ProbeExecutor:
    """The attempt-bound fenced executor `policy.probe_duplicate_network_name` needs (T8): the probe's network create/remove each run in
    their own fence hold (journaled `may_execute`, refused after the seal); the listing is a read."""
    fenced = True

    def __init__(self, backend):
        self._b = backend

    def network_create(self, spec, *, deadline=None):
        b = self._b
        return b.fence.guarded_call("networks.create", lambda h: b.client.network_create(spec, deadline=deadline or h.deadline), meta=b.meta(name=spec["Name"]))

    def network_remove(self, nid, *, deadline=None):
        b = self._b
        return b.fence.guarded_call("networks.remove", lambda h: b.client.network_remove(nid, deadline=deadline or h.deadline), meta=b.meta(object_id=nid))

    def network_list(self, *, filters=None, deadline=None):
        return self._b.client.network_list(filters=filters, deadline=deadline)


class _Launched:
    """The record behind a handle."""

    def __init__(self, res, worker, sandbox, services, session, bridge):
        self.res, self.worker, self.sandbox, self.services, self.session, self.bridge = res, worker, sandbox, services, session, bridge


# ── the backend ─────────────────────────────────────────────────────────────────────────────────────────
class ContainerBackend(base.ExecutionBackend):
    name = "container"

    def __init__(self, fence, *, image, epoch, label, lease_budget=None, runtime_id=None, track=None, meta=None, closure_check=None,
                 continuity_check=None, probe_timeout_s=PROBE_TIMEOUT_S, host_cpus=None):
        super().__init__()
        if label not in policy.PROFILES:
            raise ValueError("label is the node's profile: %s" % ", ".join(policy.PROFILES))
        if getattr(fence, "client", None) is None:
            raise ValueError("the fence must carry its fenced client (`fence.client`)")
        if not isinstance(image, images.VerifiedImage):
            raise _fail("image_unverified", "not_verified", "the worker image must be a verified image")
        self.fence, self.client, self.image, self.epoch, self.label = fence, fence.client, image, epoch, label
        self.run8 = workspace.run8_of(fence.run_id)
        self.labels = {runtime.LABEL_RUN: fence.run_id, runtime.LABEL_ATTEMPT: fence.attempt_id}
        if runtime_id:
            self.labels[runtime.LABEL_RUNTIME] = runtime_id
        self.track = track or (lambda *a: None)
        self.meta = meta or (lambda **extra: dict(extra))
        self._budget = lease_budget
        self._closure, self._continuity = closure_check, continuity_check
        self.probe_timeout_s = probe_timeout_s
        self.host_cpus = host_cpus
        self._launched = {}
        self._bridge = None
        self.preflight_observed = {}

    # ── what policy.negotiate needs (T8) ─────────────────────────────────────────────────────────────
    def negotiation_hooks(self):
        """Keyword arguments for `policy.negotiate`: the fenced client and probe executor (the mandatory duplicate-name probe mutates, so
        it is journaled), the closure and continuity checks the caller injected (missing: `unverifiable`, fail closed), and the
        container backend's own self-test, pod self-test and `unrestricted` preflight."""
        def track(event, kind, ident, name):          # policy's probe order (event, kind, id, name) -> ours (event, kind, name, id)
            self.track(event, kind, name, ident)
        return {"client": self.client, "probe_executor": _ProbeExecutor(self), "closure_check": self._closure, "continuity_check": self._continuity,
                "selftest": self.selftest, "pod_selftest": self.pod_selftest, "preflight": self.preflight, "track": track}

    # ── in-container verification ────────────────────────────────────────────────────────────────────
    def _probe_cmd(self, mode, challenge, params):
        return [PY, "-I", "-S", "-c", probe_source(), mode, challenge, json.dumps(params, sort_keys=True, separators=(",", ":"))]

    def _read_report(self, sess, mode, challenge):
        buf, err = bytearray(), bytearray()
        try:
            for stream, data in sess.iter_frames():
                if stream == "stdout":
                    buf += data
                else:
                    err = (err + data)[-2048:]
                if len(buf) > REPORT_MAX:
                    raise _fail("backend_unavailable", "report_too_large", "the probe report exceeds %d bytes" % REPORT_MAX)
                if mode == "sandbox" and b"\n" in buf:
                    break
        finally:
            sess.close()
        line = bytes(buf).split(b"\n", 1)[0]
        try:
            rep = json.loads(line.decode("utf-8"))
        except ValueError:
            raise _fail("backend_unavailable", "report_invalid", "the probe printed no JSON report", stderr=bytes(err).decode("utf-8", "replace")[:500]) from None
        if not isinstance(rep, dict) or rep.get("challenge") != challenge or rep.get("mode") != mode or not isinstance(rep.get("obs"), dict):
            raise _fail("backend_unavailable", "report_invalid", "the probe report is not the one asked for (challenge or mode)")
        return rep["obs"]

    def _probe(self, res, cid, mode, challenge):
        """attach -> start (one hold) -> read the report; a one-shot probe is then waited for and its exit confirmed by inspect."""
        sess = res.attach_start(cid, read_s=self.probe_timeout_s)
        obs = self._read_report(sess, mode, challenge)
        if mode != "sandbox":
            dl = Deadline(self.fence.clock, self.probe_timeout_s)
            code = self.client.container_wait(cid, deadline=dl)["StatusCode"]
            state = self.client.container_inspect(cid).get("State") or {}
            if state.get("Running") or state.get("ExitCode") != code:
                raise _fail("termination_unverified", "exit_not_confirmed", "the probe's exit was not confirmed by inspect", container=cid)
            if code != 0:
                raise _fail("backend_unavailable", "probe_failed", "the probe exited %d" % code, exit_code=code)
        return obs

    def _expect(self, **kw):
        """What the profile declares: the image's `Config.Volumes` are shadowed by tmpfs mounts, so they are expected mount points."""
        return Expect(mounts=tuple(self.image.volumes), image_env=tuple(getattr(self.image, "env_names", ())), **kw)

    def _new_res(self, nonce=None):
        return _Res(self, nonce or secrets.token_hex(16))

    def _finish(self, res, problems, code, what):
        """Discard what the check created; a failed check wins over a cleanup problem (reported in `detail`), a clean check over a leak."""
        left = res.discard()
        if problems:
            raise WorkerError(code, "%s: the profile is not verified from inside the container (%s)" % (what, ", ".join(p["check"] for p in problems)),
                              {"reason": "profile_unverified", "problems": problems, "cleanup": {"leftover": left}})
        if left:
            raise _fail("cleanup_incomplete", "selftest_leftover", "%s left %d resource(s)" % (what, len(left)), leftover=left)
        return True

    def selftest(self):
        """The runtime self-test (plan §3, §14): a container with the worker profile and `none` network observes itself; the verdict is
        `judge`'s. True, or `backend_unavailable` (the profile does not hold) / the transport's error."""
        res = self._new_res()
        problems = None
        try:
            challenge = secrets.token_hex(8)
            cfg = profile_config(self.image.image_id, labels=self.labels, cmd=self._probe_cmd("profile", challenge, {"targets": FORBIDDEN_TARGETS}),
                                 shadow=self.image.volumes, limits=base.Limits(), pids=base.Limits().pids)
            cid = res.container("self", cfg, role="selftest")
            obs = self._probe(res, cid, "profile", challenge)
            problems = judge(obs, self._expect(net="none"))
        except BaseException as e:
            left = res.discard()
            if isinstance(e, WorkerError):
                e.detail.setdefault("cleanup", {"leftover": left})
            raise
        return self._finish(res, problems, "backend_unavailable", "the runtime self-test")

    def _sandbox(self, res, port):
        challenge = secrets.token_hex(8)
        cfg = profile_config(self.image.image_id, labels=self.labels, cmd=self._probe_cmd("sandbox", challenge, {"port": port}),
                             shadow=self.image.volumes, pids=SANDBOX_PIDS)
        sid = res.container("sbx", cfg, role="sandbox")
        obs = self._probe(res, sid, "sandbox", challenge)
        return sid, judge(obs, self._expect(net="none", pids=SANDBOX_PIDS, targets=()))

    def pod_selftest(self):
        """The pod self-test (plan §11): the sandbox reports its own profile and listens on loopback; a joiner in its network namespace
        must reach that listener (positive control), see only `lo`, and reach none of the forbidden destinations. True, or
        `network_policy_unsupported` naming the failed checks."""
        res = self._new_res()
        problems = None
        try:
            port = 20000 + secrets.randbelow(20000)
            sid, problems = self._sandbox(res, port)
            if not problems:
                challenge = secrets.token_hex(8)
                cfg = profile_config(self.image.image_id, labels=self.labels, net="container:" + sid, shadow=self.image.volumes,
                                     cmd=self._probe_cmd("profile", challenge, {"targets": FORBIDDEN_TARGETS, "pod_port": port}),
                                     pids=base.Limits().pids)
                cid = res.container("self", cfg, role="selftest")
                obs = self._probe(res, cid, "profile", challenge)
                problems = judge(obs, self._expect(net="pod"))
        except BaseException as e:
            left = res.discard()
            if isinstance(e, WorkerError):
                e.detail.setdefault("cleanup", {"leftover": left})
            raise
        return self._finish(res, problems, "network_policy_unsupported", "the pod self-test")

    def preflight(self):
        """The `unrestricted` preflight (plan §11): a run-owned bridge, a probe container on it, every denylisted destination tried. Returns
        the destinations that answered (non-empty refuses). With no answer the bridge stays for `launch`; with one it is removed."""
        if self._bridge is not None:
            self.release_bridge()
        res = self._new_res()
        try:
            nid = res.network("bridge", dict(self.labels, **{runtime.LABEL_NONCE: res.nonce}))
            challenge = secrets.token_hex(8)
            cfg = profile_config(self.image.image_id, labels=self.labels, net=nid, shadow=self.image.volumes, pids=base.Limits().pids,
                                 cmd=self._probe_cmd("preflight", challenge, {"targets": PREFLIGHT_TARGETS, "gateway": True}))
            cid = res.container("pre", cfg, role="preflight")
            report = self._probe(res, cid, "preflight", challenge)
            hits = preflight_hits(report)
            self.preflight_observed = preflight_observations(report)
        except BaseException as e:
            left = res.discard()
            if isinstance(e, WorkerError):
                e.detail.setdefault("cleanup", {"leftover": left})
            raise
        left = _remove_probe_containers(res)
        if hits or left:
            left += res.discard()
            if left:
                raise _fail("cleanup_incomplete", "preflight_leftover", "the preflight left %d resource(s)" % len(left), leftover=left)
            return hits
        self._bridge = {"res": res, "id": nid}
        return []

    def release_bridge(self):
        """Remove the preflighted run bridge that no worker took (T13's cleanup after an abandoned negotiation); returns leftovers."""
        b, self._bridge = self._bridge, None
        if b is None:
            return []
        left = b["res"].discard()
        if left:
            raise _fail("cleanup_incomplete", "bridge_leftover", "the run bridge could not be removed", leftover=left)
        return left

    def pending(self):
        """`[(kind, name, id)]` created by a preflight and not yet owned by a worker handle."""
        b = self._bridge
        return [("network", n, i) for i, n in b["res"].networks.items()] if b else []

    # ── launch ───────────────────────────────────────────────────────────────────────────────────────
    def _check_workspace(self, ws):
        if not isinstance(ws, workspace.Workspace) or ws.run8 != self.run8 or set(ws.volumes) != {"ws", "in", "out"}:
            raise WorkerError("ownership_mismatch", "that is not this run's workspace", {"reason": "foreign_workspace"})
        rec = ws.volumes["ws"]
        try:
            vol = self.client.volume_inspect(rec["name"])
        except dockerapi.DockerApiError as e:
            raise WorkerError("ownership_mismatch", "the workspace volume does not answer (%s)" % e.status, {"reason": "foreign_workspace"}) from None
        labels = vol.get("Labels") or {}
        if (vol.get("Name") != rec["name"] or vol.get("CreatedAt") != rec["created_at"] or labels.get(runtime.LABEL_NONCE) != ws.nonce
                or labels.get(runtime.LABEL_RUN) != self.labels[runtime.LABEL_RUN] or labels.get(runtime.LABEL_ATTEMPT) != self.labels[runtime.LABEL_ATTEMPT]
                or labels.get("wf.kind") != "ws"):
            raise WorkerError("ownership_mismatch", "the workspace volume is not this attempt's", {"reason": "foreign_workspace"})

    def launch(self, spec, workspace_, grants, policy_name, limits=None, *, services=()):
        if getattr(spec, "harness_config", None) is not None:       # WF-009 A2: a harness config directory is a host-backend delivery only
            raise WorkerError("capability_unavailable", "a harness config directory is available on the host backend only",
                              {"reason": "harness_config_host_only"})
        if policy_name not in POLICIES:
            raise WorkerError("network_policy_unsupported", "the container backend runs none, run-local or unrestricted (not %r)" % (policy_name,),
                              {"policy": policy_name})
        budget = self._budget() if callable(self._budget) else self._budget
        lim = base.check_launch(spec, grants, budget, limits)
        lim.checked(self.host_cpus)
        services = tuple(services)
        if services and policy_name != "run-local":
            raise WorkerError("network_policy_unsupported", "services live in the pod: they need `run-local`", {"policy": policy_name, "reason": "services_need_pod"})
        if not all(isinstance(s, ServiceSpec) for s in services) or len({s.name for s in services}) != len(services):
            raise base.LaunchSpecInvalid("service", "services are distinct ServiceSpec values")
        if policy_name == "unrestricted" and self.label != "trusted_development":
            raise WorkerError("capability_unavailable", "`unrestricted` is never available on an autonomous node (M7)", {"reason": "unrestricted_on_autonomous"})
        if policy_name == "unrestricted" and self._bridge is None:
            raise WorkerError("unverifiable", "`unrestricted` needs a clean preflight first", {"check": "preflight"})
        self._check_workspace(workspace_)
        for rec in self._launched.values():
            if rec.worker["ws"] == workspace_.volumes["ws"]["name"] and self._running(rec.worker["id"]):
                raise WorkerError("capability_unavailable", "this workspace already has an active worker", {"reason": "workspace_busy"})
        res = self._bridge["res"] if policy_name == "unrestricted" else self._new_res()
        bridge_id = self._bridge["id"] if policy_name == "unrestricted" else None
        try:
            return self._launch(res, spec, workspace_, grants, policy_name, lim, services, bridge_id)
        except BaseException as e:
            left = res.discard()
            if policy_name == "unrestricted":
                self._bridge = None
            if isinstance(e, WorkerError):
                e.detail.setdefault("cleanup", {"leftover": left})
            raise

    def _launch(self, res, spec, ws, grants, policy_name, lim, services, bridge_id):
        session = []
        try:
            return self._launch_in(res, spec, ws, grants, policy_name, lim, services, bridge_id, session)
        except BaseException:
            for sess in session:
                try:
                    sess.close()
                except Exception:  # noqa: BLE001
                    pass
            raise

    def _launch_in(self, res, spec, ws, grants, policy_name, lim, services, bridge_id, sessions):
        sandbox_id, net = None, "none"
        if policy_name == "run-local":
            port = 20000 + secrets.randbelow(20000)
            sandbox_id, problems = self._sandbox(res, port)
            if problems:
                raise WorkerError("network_policy_unsupported", "the pod sandbox does not hold the worker profile",
                                  {"reason": "profile_unverified", "problems": problems})
            net = "container:" + sandbox_id
        elif policy_name == "unrestricted":
            net = bridge_id
        svc_ids = []
        for s in services:
            cfg = profile_config(s.image.image_id, labels=self.labels, net=net, user=s.user, cmd=s.cmd, pids=lim.pids, limits=lim, tmpfs=s.tmpfs,
                                 env=tuple("%s=%s" % kv for kv in s.env))
            svc_ids.append(res.container("svc", cfg, nonce=secrets.token_hex(16), role="service:" + s.name))
        for sid in svc_ids:
            res.start(sid)
        cmd = credentials.bootstrap_command(spec.argv, grants) if spec.stdin_protocol == "bootstrap" else list(spec.argv)
        workdir = "/ws" if spec.workdir == "." else "/ws/" + spec.workdir
        cfg = profile_config(self.image.image_id, labels=self.labels, net=net, cmd=cmd, limits=lim, pids=lim.pids, shadow=self.image.volumes,
                             binds=["%s:/ws" % ws.volumes["ws"]["name"]], workdir=workdir, stdin=spec.stdin_protocol == "bootstrap")
        wid = res.container("wrk", cfg, role="worker")
        if sandbox_id is not None and cfg["HostConfig"]["NetworkMode"] != "container:" + sandbox_id:
            raise _fail("ownership_mismatch", "pod_target", "the worker does not join the recorded sandbox")
        if spec.stdin_protocol == "bootstrap":
            session = credentials.deliver(self.fence, grants, container_id=wid, creation_daemon_epoch=res.epochs[wid])
        else:
            session = res.attach_start(wid)
        sessions.append(session)
        if sandbox_id is not None and not self._running(sandbox_id):
            raise _fail("backend_unavailable", "sandbox_not_running", "the pod sandbox is not running: the run fails (cancel and cleanup)")
        handle = self._issue(ContainerHandle, run=self.fence.run_id, attempt=self.fence.attempt_id, label=self.label, container_id=wid,
                             name=res.containers[wid], network="pod" if sandbox_id else ("bridge" if bridge_id else "none"), sandbox_id=sandbox_id)
        self._launched[handle.token] = _Launched(res, {"id": wid, "ws": ws.volumes["ws"]["name"]}, sandbox_id, svc_ids, session, bridge_id)
        if bridge_id is not None:
            self._bridge = None
        return handle

    def _running(self, cid):
        try:
            return bool((self.client.container_inspect(cid).get("State") or {}).get("Running"))
        except (dockerapi.DockerApiError, WorkerError):
            return False

    # ── contract: wait / inspect / cancel ────────────────────────────────────────────────────────────
    def _rec(self, handle):
        return self._launched[self._own(handle).token]

    def close(self):
        """Close every output session this backend holds (resources are NOT touched: cleanup is `discard`)."""
        for rec in self._launched.values():
            try:
                rec.session.close()
            except Exception:  # noqa: BLE001
                pass

    def output(self, handle):
        """The worker's attach session (stdout/stderr frames): stream it outside any hold; its write side is closed."""
        return self._rec(handle).session

    def resources(self, handle):
        """`[(kind, name, id)]` of everything recorded for the handle, for T13's cleanup obligations."""
        res = self._rec(handle).res
        return ([("container", n, c) for c, n in res.containers.items()] + [("network", n, i) for i, n in res.networks.items()]
                + [("anon_volume", v, v) for vs in res.anon.values() for v in vs])

    def discard(self, handle):
        """Remove every recorded resource by id, verified; returns the leftovers (never raises for one)."""
        rec = self._rec(handle)
        try:
            rec.session.close()
        except Exception:  # noqa: BLE001 - the stream may already be gone
            pass
        return rec.res.discard()

    def wait(self, handle, timeout_s):
        rec = self._rec(handle)
        wid = rec.worker["id"]
        code = self.client.container_wait(wid, deadline=Deadline(self.fence.clock, timeout_s))["StatusCode"]
        state = self.client.container_inspect(wid).get("State") or {}
        if state.get("Running") or state.get("ExitCode") != code:
            raise _fail("termination_unverified", "exit_not_confirmed", "the worker's exit was not confirmed by inspect", container=wid)
        return base.ExitInfo(exit_code=code, oom_killed=bool(state.get("OOMKilled")), signaled=code > 128, finished_at=state.get("FinishedAt"))

    def inspect(self, handle):
        rec = self._rec(handle)
        detail = {}
        if rec.sandbox:
            detail["sandbox_running"] = self._running(rec.sandbox)
        try:
            state = self.client.container_inspect(rec.worker["id"]).get("State") or {}
        except dockerapi.DockerApiError as e:
            return base.WorkerState("gone" if e.status == 404 else "unknown", detail=detail)
        except WorkerError:
            return base.WorkerState("unknown", detail=detail)
        if state.get("Running"):
            return base.WorkerState("running", detail=detail)
        return base.WorkerState("exited", exit_code=state.get("ExitCode"), oom_killed=bool(state.get("OOMKilled")), detail=detail)

    def cancel(self, handle, signal="SIGKILL"):
        """Kill the worker, its services and the sandbox by recorded id (fenced), then verify each by inspect. Verified only when every
        one is gone or not running and no kill failed for a reason other than 'not running / not found'; otherwise
        `termination_unverified` with the reasons (never a guess, I6). Staging (TERM then KILL) is the caller's: pass `signal`."""
        rec = self._rec(handle)
        ids = [rec.worker["id"]] + list(reversed(rec.services)) + ([rec.sandbox] if rec.sandbox else [])
        errors, states = {}, {}
        for cid in ids:
            try:
                rec.res.call("containers.kill", lambda h, c=cid: self.client.container_kill(c, signal, deadline=h.deadline), self.meta(object_id=cid))
            except dockerapi.DockerApiError as e:
                if e.status not in (404, 409):
                    errors[cid] = "status_%s" % e.status
            except Exception as e:  # noqa: BLE001 - a refused kill (sealed, lease, continuity, transport) is a reason, never a pass
                errors[cid] = getattr(e, "code", type(e).__name__)
        for cid in ids:
            try:
                state = self.client.container_inspect(cid).get("State") or {}
                states[cid] = "running" if state.get("Running") else "stopped"
            except dockerapi.DockerApiError as e:
                states[cid] = "gone" if e.status == 404 else "unknown"
            except WorkerError:
                states[cid] = "unknown"
        detail = {"states": states, "errors": errors}
        if errors or any(s in ("running", "unknown") for s in states.values()):
            return base.CancelReport(False, "termination_unverified", detail)
        return base.CancelReport(True, None, detail)


def _remove_probe_containers(res):
    """Remove the preflight's probe container(s), keeping the run bridge; returns leftovers."""
    left = []
    for cid in list(res.containers):
        try:
            res.remove_container(cid)
        except Exception:  # noqa: BLE001
            left.append(("container", res.containers.get(cid)))
    return left
