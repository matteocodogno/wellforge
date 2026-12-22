"""The runtime ledger (WF-008 T6): plan §7.7 (retirement and administrative cleanup), §8.9 (daemon
continuity and `daemon_epoch`), §8.1 (`rt.lock`, `rt.journal`), §5.2 (the `admin` role: `node.lock`).
Standard library only (`forgerun` is imported lazily, by retirement and cleanup, and never otherwise).

A **runtime** is one Docker daemon the control plane uses. Its ledger lives under the node state dir:

    <state>/node.lock                      admin commands (register, retire, cleanup): one at a time
    <state>/runtimes/<id>/runtime.json     the identity record (atomically replaced, fsynced)
    <state>/runtimes/<id>/rt.lock          every ledger mutation, a bounded hold, identity-checked
    <state>/runtimes/<id>/rt.journal       append-only JSON lines, each fsynced: may_execute before the
                                           first request byte, the outcome, ledger events

**Endpoint and peer** (plan §19 A1). Registration takes the explicit allowlist of trusted socket peers
(`trusted_peers`: the peer's uid, optionally its executable - Docker Desktop's `com.docker.backend`, Lima's
forwarded socket and a rootless or rootful `dockerd` are all just entries, never "root or the daemon"), resolves
the socket path ONCE (`realpath`: a Docker Desktop link, macOS `/var` -> `/private/var`), verifies the
chain, ownership, permissions and the peer the kernel reports on that very connection, and records the resolved
endpoint, the allowlist and the observed peer. Every later connection of this ledger (its own clients, the
retirement probe, continuity) uses the RECORDED allowlist and re-verifies chain and peer on each connect; a
client built with another allowlist is not this endpoint (`endpoint_changed`).

**Identity** (registration): the daemon ID (`/info`), the endpoint (`unix://<resolved socket>`), a *sentinel
volume* whose random nonce is in its labels, evidence about the daemon's data root (an injected
reader: e.g. the (dev, ino) of the data root, a Lima instance disk), and an *epoch canary*: a container
that only sleeps, has no restart policy and runs for as long as the daemon process does. `daemon_epoch`
is the canary's container id while it runs.

**Continuity** (`check_continuity`) is a definite answer: `continuous` (same daemon ID, same endpoint,
sentinel intact, data-root evidence unchanged) or `unknown` with the reasons. A graceful restart or a
daemon kill with the same identity is continuous: the canary exits, `daemon_epoch` changes (no container
created in an earlier epoch is started), and the exit code is *reported* for the quiescence layer (T7);
nothing here treats it as a barrier (plan §8.7 owns that). A replaced daemon, a missing or different
sentinel, a changed endpoint, a daemon that does not answer, or restored/cloned data-root evidence is
`unknown`; the fence refuses (`continuity_lost`). **Stated limit** (plan §8.9): a faithful block-level
clone of a data root whose evidence the reader cannot tell apart is not distinguishable.

**Retirement** (§7.7) needs an evidence class the control plane verifies itself; `attested_loss` is
refused while the recorded endpoint answers with the recorded daemon ID (even with its sentinel missing,
§19 C1) and unless the answer is a DEFINITE non-answer (ENOENT / ECONNREFUSED at connect, or another daemon ID):
permission denied, a timeout, a 5xx, an endpoint or peer that fails verification are never evidence of loss. It
discharges only the "may still exist" release (the store's `retire_runtime`); it never authorizes a
new attempt, resolves an effect or erases an exposure. `cleanup` of a retired runtime that still answers
removes only objects of recorded obligations, journals `admin_cleanup`, and changes no obligation.

**Interfaces for T7** (`quiesce.py`): `LABEL_*` (the label scheme of containers, networks, volumes),
`canary_state`, `rotate_epoch` (a fresh epoch canary under `rt.lock`), `meta`, `read_journal`. Nothing about
tombstones, settlement, barriers or quarantine is here.
"""
from __future__ import annotations

import contextlib
import dataclasses
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import threading
import time

from . import dockerapi, fs, procid
from .clock import Deadline, MonotonicClock, Timeouts
from .errors import WorkerError
from .fence import FenceViolation, parse_journal

LABEL_ROLE = "wf.role"
LABEL_RUN = "wf.run"
LABEL_ATTEMPT = "wf.attempt"
LABEL_NONCE = "wf.nonce"
LABEL_RUNTIME = "wf.runtime"
ROLE_SENTINEL = "sentinel"
ROLE_CANARY = "canary"
SENTINEL_PREFIX = "wf-sentinel-"
CANARY_PREFIX = "wf-canary-"
CANARY_CMD = ["sleep", "1000000"]

EVIDENCE_CLASSES = ("decommissioned_by_control_plane", "state_destroyed_observed", "attested_loss")
UNCERTAINTIES = (
    "copies of the runtime (clones, backups, snapshots) may still run resources",
    "workers' external operations with granted credentials may continue or have happened",
    "credentials remain valid until they are revoked at their source",
)

STATES = ("registering", "active", "retired")
MAX_RECORD = 64 * 1024
MAX_JOURNAL = 16 * 1024 * 1024
JOURNAL_RESERVE = 1024 * 1024      # kept for the records that close what is open (an outcome)
MAX_LINE = 16 * 1024
EPOCH_HISTORY = 16
POLL = 0.01
_DEFINITE_NO_ERRNO = frozenset((errno.ENOENT, errno.ECONNREFUSED))
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_IMAGE = re.compile(r"sha256:[0-9a-f]{64}\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")


# ── results ─────────────────────────────────────────────────────────────────────────────────────
@dataclasses.dataclass(frozen=True)
class Continuity:
    """A definite answer. `state` is `continuous` or `unknown`; `reasons` say why not. `epoch` is the
    running canary's id (None: it is not running); `epoch_changed` is None when it could not be
    determined (the daemon is not the recorded one or does not answer); `canary_exit_code` is the
    exit code of an exited canary, reported only."""
    state: str
    reasons: tuple = ()
    daemon_id: object = None
    epoch: object = None
    epoch_changed: object = None
    canary_exit_code: object = None

    @property
    def continuous(self):
        return self.state == "continuous"


@dataclasses.dataclass(frozen=True)
class CanaryState:
    exists: bool
    running: bool = False
    exit_code: object = None


@dataclasses.dataclass(frozen=True)
class Observers:
    """What the control plane observes itself for retirement classes 1 and 2 (plan §7.7): `processes()`
    lists the runtime's processes (process table by uid and executable realpath; empty = none),
    `persistent_state()` returns the recorded persistent-state identity if it still exists (VM disk or
    data root dev+inode) else None, `decommission()` returns the record of the decommission the control
    plane performed itself (class 1 only) else None. All three are needed by class 1, the first two by 2."""
    processes: object = None
    persistent_state: object = None
    decommission: object = None


def _unsafe(reason, message, **detail):
    return WorkerError("fs_unsafe_path", message, dict(detail, reason=reason))


def _canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


class _Hold:
    def __init__(self, runtime, ops, budget, allow, purpose):
        self.deadline = Deadline(runtime.clock, budget)
        self.expected = list(ops)
        self.sent = []
        self.allow = allow
        self.purpose = purpose
        self.meta = {}
        self.active = True
        self.thread = threading.get_ident()

    def remaining(self):
        return self.deadline.remaining()


# ═══ the runtime ═══════════════════════════════════════════════════════════════════════════════════
class Runtime:
    def __init__(self, state_dir, runtime_id, *, create=False, clock=None, timeouts=None, wall=None, sleeper=None,
                 owners=None, allow_sticky=False, data_root_reader=None, token=None, trusted_peers=None, trusted_group=None):
        if not isinstance(runtime_id, str) or not _ID.match(runtime_id):
            raise _unsafe("bad_id", "runtime id is not one safe path component: %r" % (runtime_id,), component=runtime_id)
        self.state_dir, self.runtime_id = state_dir, runtime_id
        self.timeouts = (timeouts or Timeouts()).validate()
        self.clock = clock or MonotonicClock()
        self._wall = wall or time.time
        self._sleeper = sleeper or (lambda s: time.sleep(s))
        self._owners, self._sticky = owners, allow_sticky
        self._reader = data_root_reader
        self._register_peers = trusted_peers      # used by `register` only; an opened runtime uses the RECORDED allowlist
        self._token = token or (lambda: secrets.token_hex(16))
        self._mutex = threading.Lock()
        self._h = None
        self._ids = {}               # lock file -> (dev, ino) first seen
        self._jw = None
        self._node_fd = None
        self._client_cache = None
        self._closed = False
        self._statefd = fs.open_dir_chain(state_dir, create_missing=False, private_leaf=True, owners=owners,
                                          allow_sticky=allow_sticky)
        self._path = os.path.join(state_dir, "runtimes", runtime_id)
        try:
            if create:
                for sub in (os.path.join(state_dir, "runtimes"), self._path):
                    os.close(fs.open_dir_chain(sub, create_missing=True, private_leaf=True, owners=owners,
                                               allow_sticky=allow_sticky))
            self._dirfd = fs.open_dir_chain(self._path, create_missing=False, private_leaf=True, owners=owners,
                                            allow_sticky=allow_sticky)
        except BaseException:
            os.close(self._statefd)
            raise
        try:
            st = os.fstat(self._dirfd)
            self._dir_id = (st.st_dev, st.st_ino)
            if create:
                self._touch(self._dirfd, "rt.lock")
                self._touch(self._dirfd, "rt.journal")
                self._touch(self._statefd, "node.lock")
            self._remember_lock("rt.lock", self._dirfd)
            self._remember_lock("node.lock", self._statefd)
        except BaseException:
            os.close(self._dirfd)
            os.close(self._statefd)
            raise

    # ── construction ─────────────────────────────────────────────────────────────────────────────
    @classmethod
    def open(cls, state_dir, runtime_id, **kw):
        """An active or retired runtime. Unknown: `fs_unsafe_path/missing`; half-registered: `capability_unavailable`."""
        rt = cls(state_dir, runtime_id, **kw)
        try:
            rec = rt._read_record()
            if rec["state"] == "registering":
                raise WorkerError("capability_unavailable", "runtime %s is not registered completely" % runtime_id,
                                  {"reason": "registering"})
        except BaseException:
            rt.close()
            raise
        return rt

    @classmethod
    def register(cls, state_dir, runtime_id, socket_path, *, canary_image, authorized_by, **kw):
        """`forge-worker runtime register` (admin): record the identity of the daemon behind `socket_path`,
        create its sentinel volume and start its epoch canary, through the ledger's hooked client. A
        registration that failed half-way is resumed by the same call (same daemon and endpoint), never
        restarted. Refused: a runtime id that exists (`ownership_mismatch`), a daemon ID already registered
        here (a clone or a double registration: `ownership_mismatch`), no data-root evidence (`unverifiable`)."""
        if not isinstance(authorized_by, str) or not authorized_by.strip():
            raise WorkerError("capability_unavailable", "registration needs an authorizing identity",
                              {"reason": "no_authority"})
        if not isinstance(canary_image, str) or not _IMAGE.match(canary_image):
            raise ValueError("the canary image is addressed by 'sha256:<Id>' only: %r" % (canary_image,))
        if not isinstance(runtime_id, str) or not _ID.match(runtime_id):
            raise _unsafe("bad_id", "runtime id is not one safe path component: %r" % (runtime_id,), component=runtime_id)
        cls._check_unique(state_dir, runtime_id, None, kw)           # an existing runtime id, before any probe
        evidence = cls._read_evidence(kw.get("data_root_reader"))
        clock, timeouts = kw.get("clock") or MonotonicClock(), (kw.get("timeouts") or Timeouts()).validate()
        if not kw.get("trusted_peers"):
            raise WorkerError("unverifiable", "registration needs the explicit allowlist of trusted socket peers "
                              "(plan §19 A1): the verification is never skipped", {"reason": "no_trusted_peers"})
        # the endpoint is the RESOLVED path (a Docker Desktop link, macOS /var -> /private/var): resolved once, here,
        # by the administrator's own call; every later connection verifies the real path and never follows a link
        real = os.path.realpath(socket_path)
        policy = dockerapi.EndpointPolicy(kw["trusted_peers"], owners=kw.get("owners"),
                                          allow_sticky=kw.get("allow_sticky", False), trusted_group=kw.get("trusted_group"))
        probe = dockerapi.DockerClient(real, endpoint=policy, clock=clock, timeouts=timeouts)
        daemon_id = cls._probe_daemon_id(probe)
        observed = probe.last_peer
        with cls._node_lock(state_dir, kw, clock, timeouts) as node_fd:
            # under node.lock: two registrations of one daemon cannot both pass
            cls._check_unique(state_dir, runtime_id, daemon_id, kw)  # a daemon ID registered under another id
            rt = cls(state_dir, runtime_id, create=True, **kw)
            rt._node_fd = node_fd
            try:
                rt._register("unix://" + real, real, daemon_id, evidence, canary_image, authorized_by,
                             peers=policy.peer_records(), observed_peer=observed.to_dict(), requested=socket_path,
                             trusted_group=policy.group_record())
            except BaseException:
                rt.close()
                raise
            finally:
                rt._node_fd = None
        return rt

    @staticmethod
    @contextlib.contextmanager
    def _node_lock(state_dir, kw, clock, timeouts):
        """`node.lock` before the runtime's own directory exists (registration): same identity rule."""
        owners, sticky = kw.get("owners"), kw.get("allow_sticky", False)
        sfd = fs.open_dir_chain(state_dir, create_missing=False, private_leaf=True, owners=owners, allow_sticky=sticky)
        try:
            wait = Deadline(clock, timeouts.t_v)
            sleeper = kw.get("sleeper") or (lambda s: time.sleep(s))
            fd = None
            while fd is None:
                f = fs.open_file_at(sfd, "node.lock", os.O_RDWR | os.O_CREAT, 0o600, owners=owners)
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(f)
                    if wait.expired():
                        raise WorkerError("timeout", "waited for node.lock until the deadline", {"lock": "node.lock"}) from None
                    sleeper(min(POLL, max(wait.remaining(), 0.0)))
                    continue
                except BaseException:
                    os.close(f)
                    raise
                a, b = os.fstat(f), os.lstat("node.lock", dir_fd=sfd)
                if (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino):
                    fd = f
                else:
                    os.close(f)
                    if wait.expired():
                        raise _unsafe("replaced", "node.lock does not match its path: replaced under the ledger")
                    sleeper(min(POLL, max(wait.remaining(), 0.0)))
            try:
                yield fd
            finally:
                os.close(fd)
        finally:
            os.close(sfd)

    @staticmethod
    def _read_evidence(reader):
        if reader is None:
            raise WorkerError("unverifiable", "no data-root evidence reader: a restored data root could not be told apart",
                              {"reason": "no_data_root_reader"})
        try:
            value = reader()
        except Exception as e:  # noqa: BLE001
            raise WorkerError("unverifiable", "the data-root evidence cannot be read: %s" % e,
                              {"reason": "data_root_unreadable"}) from None
        if not isinstance(value, str) or not value:
            raise WorkerError("unverifiable", "the data-root evidence is empty", {"reason": "no_data_root_evidence"})
        return value

    @staticmethod
    def _probe_daemon_id(client):
        client.negotiate()
        try:
            info = client.info()
        except dockerapi.DockerApiError as e:
            raise WorkerError("backend_unavailable", "/info failed: %s" % e, {"status": e.status}) from None
        did = info.get("ID")
        if not isinstance(did, str) or not did:
            raise WorkerError("backend_unavailable", "/info has no daemon ID", {"reason": "no_daemon_id"})
        return did

    @classmethod
    def _check_unique(cls, state_dir, runtime_id, daemon_id, kw):
        base = os.path.join(state_dir, "runtimes")
        if not os.path.isdir(base):
            return
        owners, sticky = kw.get("owners"), kw.get("allow_sticky", False)
        dfd = fs.open_dir_chain(base, owners=owners, allow_sticky=sticky)
        try:
            names = sorted(os.listdir(dfd))
        finally:
            os.close(dfd)
        for name in names:
            if not _ID.match(name):
                continue
            sub = fs.open_dir_chain(os.path.join(base, name), owners=owners, allow_sticky=sticky, private_leaf=True)
            try:
                try:
                    rec = _parse_record(fs.read_file_at(sub, "runtime.json", MAX_RECORD, owners=owners))
                except WorkerError as e:
                    if e.detail.get("reason") == "missing":
                        continue
                    raise
            finally:
                os.close(sub)
            if name == runtime_id:
                if rec["state"] == "registering" and daemon_id in (None, rec["daemon_id"]):
                    continue                       # a half-done registration of this very daemon: resumed
                raise WorkerError("ownership_mismatch", "runtime %s already exists (%s)" % (runtime_id, rec["state"]),
                                  {"reason": "runtime_exists", "state": rec["state"]})
            if daemon_id is not None and rec["daemon_id"] == daemon_id:
                raise WorkerError("ownership_mismatch", "daemon %s is already registered as runtime %s (a clone, a "
                                  "double registration, or a retired runtime that came back)" % (daemon_id, name),
                                  {"reason": "daemon_already_registered", "runtime": name})

    # ── files ────────────────────────────────────────────────────────────────────────────────────
    def _touch(self, dirfd, name):
        existed = True
        try:
            os.lstat(name, dir_fd=dirfd)
        except FileNotFoundError:
            existed = False
        fd = fs.open_file_at(dirfd, name, os.O_RDWR | os.O_CREAT, 0o600, owners=self._owners)
        os.close(fd)
        if not existed:
            fs.fsync_dir(dirfd)

    def _remember_lock(self, name, dirfd):
        fd = fs.open_file_at(dirfd, name, os.O_RDWR, owners=self._owners)
        try:
            st = os.fstat(fd)
            self._ids.setdefault(name, (st.st_dev, st.st_ino))
        finally:
            os.close(fd)

    def _verify_dir(self):
        fd = fs.open_dir_chain(self._path, create_missing=False, private_leaf=True, owners=self._owners,
                               allow_sticky=self._sticky)
        try:
            st = os.fstat(fd)
        finally:
            os.close(fd)
        if (st.st_dev, st.st_ino) != self._dir_id:
            raise _unsafe("replaced", "the runtime directory was replaced under the ledger", path=self._path)

    def _file_matches(self, fd, name, dirfd):
        try:
            a, b = os.fstat(fd), os.lstat(name, dir_fd=dirfd)
        except OSError:
            return False
        ident = (a.st_dev, a.st_ino)
        return ident == (b.st_dev, b.st_ino) and ident == self._ids.get(name, ident)

    def _lock(self, name, dirfd, wait):
        while True:
            fd = fs.open_file_at(dirfd, name, os.O_RDWR | os.O_CREAT, 0o600, owners=self._owners)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                if wait.expired():
                    raise WorkerError("timeout", "waited for %s until the deadline" % name, {"lock": name}) from None
                self._sleeper(min(POLL, max(wait.remaining(), 0.0)))
                continue
            except BaseException:
                os.close(fd)
                raise
            if self._file_matches(fd, name, dirfd):
                return fd
            os.close(fd)                       # never proceed on a lock file that is not the one first seen
            if wait.expired():
                raise _unsafe("replaced", "%s does not match its path: replaced under the ledger" % name, name=name)
            self._sleeper(min(POLL, max(wait.remaining(), 0.0)))

    @contextlib.contextmanager
    def _admin(self):
        """`node.lock`: one admin command per node at a time (plan §5.2)."""
        if self._node_fd is not None:
            raise FenceViolation("this ledger already holds node.lock")
        fd = self._lock("node.lock", self._statefd, Deadline(self.clock, self.timeouts.t_v))
        self._node_fd = fd
        try:
            yield
        finally:
            self._node_fd = None
            os.close(fd)

    def _read_record(self):
        self._verify_dir()
        return _parse_record(fs.read_file_at(self._dirfd, "runtime.json", MAX_RECORD, owners=self._owners))

    def _write_record(self, rec):
        h = self._h
        if h is None or not h.active or h.thread != threading.get_ident():
            raise FenceViolation("the runtime record is written only under rt.lock")
        fs.write_file_durable(self._dirfd, "runtime.json", _canon(rec))

    def _journal_writer(self):
        if self._jw is None:
            self._jw = fs.open_file_at(self._dirfd, "rt.journal", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600,
                                       owners=self._owners)
        return self._jw

    def _append(self, entry):
        entry = dict(entry, at=self._wall())
        line = _canon(entry) + b"\n"
        if len(line) > MAX_LINE:
            raise _unsafe("too_large", "journal line too large")
        jw = self._journal_writer()
        # Low #10, as for the attempt journal: past MAX_JOURNAL - JOURNAL_RESERVE nothing new is recorded (the request
        # is refused before a byte is sent); the outcome of what is open still fits; nothing is ever truncated
        limit = MAX_JOURNAL if entry.get("ev") == "outcome" else MAX_JOURNAL - JOURNAL_RESERVE
        size = os.fstat(jw).st_size
        if size + len(line) > limit:
            raise _unsafe("journal_full", "the ledger journal is full (%d of %d bytes): refused, not truncated" % (size, limit),
                          size=size, limit=limit)
        fs.append_durable(jw, line)

    def read_journal(self):
        self._verify_dir()
        try:
            data = fs.read_file_at(self._dirfd, "rt.journal", MAX_JOURNAL, owners=self._owners)
        except WorkerError as e:
            if e.detail.get("reason") == "missing":
                return []
            raise
        return parse_journal(data)

    def close(self):
        if self._closed:
            return
        self._closed = True
        for fd in (self._jw, self._dirfd, self._statefd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self._jw = None

    # ── the ledger hold: rt.lock, journal-before-send, the hooks of the fenced client ─────────────
    @contextlib.contextmanager
    def _hold(self, ops=(), *, allow=("active",), purpose="ledger", meta=None):
        ops = list(ops)
        for o in ops:
            op = dockerapi._BY_NAME.get(o)
            if op is None or not op.mutating:
                raise FenceViolation("%r is not a mutating operation of plan §6" % (o,))
        with self._mutex:
            fd = self._lock("rt.lock", self._dirfd, Deadline(self.clock, self.timeouts.t_v))
            hold = None
            try:
                hold = _Hold(self, ops, self.timeouts.t_op * max(1, len(ops)), allow, purpose)
                hold.meta.update(meta or {})
                self._h = hold
                self._check_state(allow)
                yield hold
            finally:
                if hold is not None:
                    hold.active = False
                self._h = None
                os.close(fd)

    def _check_state(self, allow):
        if allow is None:
            return None
        try:
            rec = self._read_record()
        except WorkerError as e:
            if e.detail.get("reason") == "missing" and "registering" in allow:
                return None
            raise
        _need_state(rec, allow)
        return rec

    def _before_send(self, info):
        if not info.mutating:
            return                                       # reads take no lock
        h = self._h
        if h is None or not h.active or h.thread != threading.get_ident():
            raise FenceViolation("%s is a mutating request outside a ledger hold" % info.op)
        if not h.expected or h.expected[0] != info.op:
            raise FenceViolation("%s was not the next operation this hold was opened for (%r)" % (info.op, h.expected))
        if h.deadline.expired():
            raise WorkerError("timeout", "the hold's budget expired before %s" % info.op, {"op": info.op})
        self._verify_dir()
        fd = fs.open_file_at(self._dirfd, "rt.lock", os.O_RDWR, owners=self._owners)
        try:
            if not self._file_matches(fd, "rt.lock", self._dirfd):
                raise _unsafe("replaced", "rt.lock was replaced under the hold")
        finally:
            os.close(fd)
        rec = self._check_state(h.allow)
        entry = {"ev": "may_execute", "op": info.op, "method": info.method, "path": info.path, "query": info.query,
                 "runtime": self.runtime_id, "daemon": (rec or {}).get("daemon_id"),
                 "endpoint": (rec or {}).get("endpoint"), "purpose": h.purpose,
                 "daemon_epoch": ((rec or {}).get("canary") or {}).get("id")}
        for k in ("name", "nonce", "object_id"):
            entry[k] = h.meta.get(k)
        self._append(entry)               # a failed append raises HERE: nothing was sent and no outcome is owed
        h.expected.pop(0)
        h.sent.append(info.op)

    def _on_outcome(self, info, outcome, exc):
        h = self._h
        if not info.mutating or h is None or not h.active or not h.sent:
            return
        entry = {"ev": "outcome", "op": info.op, "outcome": outcome, "sent": getattr(exc, "sent", None)}
        if exc is not None:
            entry["error"] = type(exc).__name__
            entry["status"] = getattr(exc, "status", None)
            entry["reason"] = getattr(exc, "reason", None)
        self._append(entry)

    def endpoint_policy(self, rec=None):
        """The endpoint policy this runtime's connections obey: the allowlist RECORDED at registration (never a
        caller's argument), with this ledger's owners and sticky rule for the chain (plan §19 A1)."""
        rec = rec or self._read_record()
        return dockerapi.EndpointPolicy(rec["peers"], owners=self._owners, allow_sticky=self._sticky,
                                        trusted_group=rec.get("trusted_group"))

    def client(self):
        """The ledger's own Docker client for its recorded endpoint: every mutation goes through the hold
        and is journaled. Created and negotiated once."""
        if self._client_cache is None:
            rec = self._read_record()
            self._client_cache = self._make_client(_socket_of(rec["endpoint"]), hooked=True, rec=rec)
        return self._client_cache

    def _make_client(self, socket_path, hooked, rec=None):
        kw = {"before_send": self._before_send, "on_outcome": self._on_outcome} if hooked else {}
        try:
            c = dockerapi.DockerClient(socket_path, endpoint=self.endpoint_policy(rec), clock=self.clock,
                                       timeouts=self.timeouts, **kw)
        except WorkerError as e:
            raise WorkerError("backend_unavailable", "the runtime's socket cannot be used: %s" % e.message,
                              dict(e.detail, cause=e.code)) from None
        c.negotiate()
        return c

    def _read_client(self, rec):
        return self._make_client(_socket_of(rec["endpoint"]), hooked=False, rec=rec)

    # ── registration ─────────────────────────────────────────────────────────────────────────────
    def _register(self, endpoint, socket_path, daemon_id, evidence, canary_image, authorized_by, *, peers, observed_peer,
                  requested, trusted_group=None):
        with self._hold([], allow=None, purpose="register") as h:
            try:
                rec = _parse_record(fs.read_file_at(self._dirfd, "runtime.json", MAX_RECORD, owners=self._owners))
            except WorkerError as e:
                if e.detail.get("reason") != "missing":
                    raise
                nonce = self._token()
                rec = {"v": 1, "runtime_id": self.runtime_id, "state": "registering", "endpoint": endpoint,
                       "daemon_id": daemon_id, "data_root": evidence, "authorized_by": authorized_by,
                       "peers": peers, "trusted_group": trusted_group, "observed_peer": observed_peer,
                       "requested_socket": requested,
                       "sentinel": {"name": SENTINEL_PREFIX + nonce, "nonce": nonce, "created_at": None, "driver": None},
                       "canary": None, "epochs": [], "pending_canary": None, "retirement": None,
                       "registered_at": self._wall()}
                self._write_record(rec)
                self._append({"ev": "registering", "runtime": self.runtime_id, "daemon": daemon_id,
                              "endpoint": endpoint, "authorized_by": authorized_by, "peers": peers,
                              "peer": observed_peer})
            else:
                if (rec["state"] != "registering" or rec["daemon_id"] != daemon_id or rec["endpoint"] != endpoint
                        or rec["data_root"] != evidence or rec["peers"] != peers
                        or rec.get("trusted_group") != trusted_group):
                    raise WorkerError("ownership_mismatch", "the half-done registration is for another daemon or endpoint",
                                      {"reason": "registration_mismatch"})
        client = self.client()
        with self._hold(["volumes.create"], allow=("registering",), purpose="sentinel",
                        meta={"name": rec["sentinel"]["name"], "nonce": rec["sentinel"]["nonce"]}) as h:
            s = rec["sentinel"]
            vol = client.volume_create({"Name": s["name"], "Driver": "local", "Labels": {
                LABEL_ROLE: ROLE_SENTINEL, LABEL_RUNTIME: self.runtime_id, LABEL_NONCE: s["nonce"]}}, deadline=h.deadline)
            bad = _sentinel_problem(vol, s, self.runtime_id, check_created=s["created_at"] is not None)
            if bad:
                raise WorkerError("ownership_mismatch", "the sentinel volume is not ours: %s" % bad,
                                  {"reason": "sentinel_squatted", "problem": bad})
            s["created_at"], s["driver"] = vol.get("CreatedAt"), vol.get("Driver")
            self._write_record(rec)
        self._start_canary(rec, canary_image=canary_image, previous=None)
        with self._hold([], allow=("registering",), purpose="register") as h:
            rec = self._read_record()
            rec["state"] = "active"
            self._write_record(rec)
            self._append({"ev": "registered", "runtime": self.runtime_id, "daemon": rec["daemon_id"],
                          "endpoint": rec["endpoint"], "peer": rec["observed_peer"], "authorized_by": authorized_by,
                          "sentinel": rec["sentinel"]["name"], "canary": rec["canary"]["id"]})

    def _start_canary(self, rec, *, canary_image, previous, _reallocated=False):
        """Create (or adopt) and start the next canary: ONE name, one nonce, persisted before the create so
        a crash after the daemon created it is adopted, never doubled. `previous` is the old canary's
        `CanaryState` (journaled with the change). Returns the new canary id."""
        client = self.client()
        image = canary_image
        with self._hold(["containers.create", "containers.start"], allow=("registering", "active"), purpose="canary") as h:
            rec = self._read_record()
            pend = rec.get("pending_canary")
            if previous is not None and pend is None:
                # WF-008C §7.58 (security review L1): `rotate_epoch` read the canary before this hold; another rotation
                # (the node's, or quiesce's barrier canary) may have completed since. Re-checked under the hold: a
                # running recorded canary is the epoch, and no second canary is started.
                now = self._canary_state(client, rec["canary"]["id"], h.deadline)
                if now.running:
                    return rec["canary"]["id"]
            if pend is None:
                pend = self._allocate_canary(rec, image)
            h.meta.update(name=pend["name"], nonce=pend["nonce"])
            cfg = {"Image": pend["image"], "Cmd": list(CANARY_CMD), "Labels": {
                LABEL_ROLE: ROLE_CANARY, LABEL_RUNTIME: self.runtime_id, LABEL_NONCE: pend["nonce"]},
                "HostConfig": {"RestartPolicy": {"Name": "no"}}}
            reallocate = False
            try:
                cid = client.container_create(pend["name"], cfg, deadline=h.deadline)["Id"]
            except dockerapi.DockerApiError as e:
                if e.status != 409 or not e.conflicting_id:
                    raise
                owner = _recorded_canary(rec, e.conflicting_id)
                if owner is not None and owner.get("name") == pend["name"]:
                    # WF-008C §7.61: a pending allocation whose name is already held by a canary THIS record owns (by
                    # its recorded id): a sequence reused by the old `len(epochs) + 1` rule, capped at EPOCH_HISTORY.
                    # Its create collided, so no object carries its nonce. Discarded; the recorded canary is neither
                    # adopted again nor stopped nor removed. A fresh sequence is allocated, and created in a new hold.
                    if _reallocated:
                        raise WorkerError("ownership_mismatch", "a freshly allocated canary name is held by a recorded "
                                          "canary", {"reason": "canary_name_taken", "object_id": e.conflicting_id}) from None
                    self._append({"ev": "canary.pending_discarded", "runtime": self.runtime_id,
                                  "name": pend["name"], "seq": pend["seq"], "held_by": e.conflicting_id,
                                  "reason": "name_held_by_recorded_canary"})
                    self._allocate_canary(self._read_record(), image)
                    reallocate = True
                else:
                    cid = self._adopt_canary(client, e.conflicting_id, pend)
            if not reallocate:
                h.meta["object_id"] = cid
                st = self._canary_state(client, cid, h.deadline)
                if not st.running:
                    client.container_start(cid, deadline=h.deadline)
                rec = self._read_record()
                rec["canary"] = {"id": cid, "name": pend["name"], "nonce": pend["nonce"], "seq": pend["seq"]}
                rec["canary_image"] = pend["image"]
                rec["epochs"] = (rec["epochs"] + [{"id": cid, "seq": pend["seq"], "name": pend["name"], "at": self._wall()}])[-EPOCH_HISTORY:]
                rec["pending_canary"] = None
                self._write_record(rec)
                if previous is not None:
                    self._append({"ev": "epoch.changed", "runtime": self.runtime_id, "from": previous[0], "to": cid,
                                  "from_exit_code": previous[1].exit_code, "from_exists": previous[1].exists})
                return cid
        # the discarded allocation's hold is closed; its replacement is created under a hold of its own (once)
        return self._start_canary(self._read_record(), canary_image=canary_image, previous=previous, _reallocated=True)

    def _allocate_canary(self, rec, image):
        """WF-008C §7.61: the next canary's sequence comes from the persisted, monotonic `canary_seq`, never from the
        length of the capped `epochs` history. A record written before §7.61 has no counter: it starts above every
        sequence the record still names (canary, history, pending), so no recorded name is ever reused. The counter
        and the pending allocation are written together, before any create (a crash re-uses the pending one)."""
        seq = _max_canary_seq(rec) + 1
        pend = {"name": "%s%s-%d" % (CANARY_PREFIX, self.runtime_id, seq), "nonce": self._token(), "seq": seq,
                "image": image}
        rec["pending_canary"] = pend
        rec["canary_seq"] = seq
        self._write_record(rec)
        return pend

    def _adopt_canary(self, client, cid, pend):
        try:
            info = client.container_inspect(cid)
        except dockerapi.DockerApiError:
            raise WorkerError("ownership_mismatch", "the canary name is taken by an object that cannot be read",
                              {"reason": "canary_name_taken"}) from None
        labels = (info.get("Config") or {}).get("Labels") or info.get("Labels") or {}
        if (labels.get(LABEL_NONCE) != pend["nonce"] or labels.get(LABEL_ROLE) != ROLE_CANARY
                or labels.get(LABEL_RUNTIME) != self.runtime_id):
            raise WorkerError("ownership_mismatch", "the canary name is taken by a container that is not ours",
                              {"reason": "canary_name_taken", "object_id": cid})
        return cid

    # ── identity accessors ───────────────────────────────────────────────────────────────────────
    @property
    def record(self):
        return self._read_record()

    @property
    def daemon_id(self):
        return self._read_record()["daemon_id"]

    @property
    def endpoint(self):
        return self._read_record()["endpoint"]

    # ── continuity (plan §8.9) ───────────────────────────────────────────────────────────────────
    def _canary_state(self, client, cid, deadline=None):
        try:
            info = client.container_inspect(cid, deadline=deadline)
        except dockerapi.DockerApiError as e:
            if e.status == 404:
                return CanaryState(False)
            raise WorkerError("continuity_lost", "the canary cannot be read: %s" % e,
                              {"reasons": ["canary_unverified"], "status": e.status}) from None
        st = info.get("State") or {}
        if st.get("Running") is True:
            return CanaryState(True, True)
        code = st.get("ExitCode")
        return CanaryState(True, False, code if isinstance(code, int) and not isinstance(code, bool) else None)

    def canary_state(self, client, canary_id):
        """Whether a canary container exists, runs, and how it exited (for the quiescence layer)."""
        if not isinstance(canary_id, str) or not _HEX64.match(canary_id):
            raise ValueError("a canary is addressed by its 64-hex container id")
        return self._canary_state(client, canary_id)

    def check_continuity(self, client=None):
        """The definite answer of §8.9 for `client`'s daemon (default: the recorded endpoint, read-only).
        A retired runtime is `runtime_retired`, never an answer."""
        rec = self._read_record()
        _need_state(rec, ("active",))
        reasons = []
        if client is None:
            try:
                client = self._read_client(rec)
            except WorkerError:
                return Continuity("unknown", ("daemon_unavailable",))
        policy = getattr(client, "endpoint", None)
        if ("unix://" + getattr(client, "socket_path", "") != rec["endpoint"]
                or not isinstance(policy, dockerapi.EndpointPolicy)
                or policy.peer_records() != sorted(rec["peers"], key=lambda d: (d["uid"], d["exe"] or ""))
                or policy.group_record() != rec.get("trusted_group")):
            return Continuity("unknown", ("endpoint_changed",))      # a client that is not THE recorded endpoint
        daemon_ok = False
        daemon_id = None
        try:
            if client.daemon is None:
                client.negotiate()
            info = client.info()
            daemon_id = info.get("ID")
            daemon_ok = True
        except (WorkerError, dockerapi.DockerApiError, OSError):
            reasons.append("daemon_unavailable")
        if daemon_ok:
            if daemon_id != rec["daemon_id"]:
                reasons.append("daemon_id_changed")
            reasons.extend(self._sentinel_reasons(client, rec))
        reasons.extend(self._data_root_reasons(rec))
        epoch = changed = code = None
        if daemon_ok and daemon_id == rec["daemon_id"]:
            try:
                st = self._canary_state(client, rec["canary"]["id"])
                epoch = rec["canary"]["id"] if st.running else None
                changed = not st.running
                code = st.exit_code
            except WorkerError:
                reasons.append("canary_unverified")        # an unreadable canary is never "continuous"
        return Continuity("unknown" if reasons else "continuous", tuple(reasons), daemon_id, epoch, changed, code)

    def _sentinel_reasons(self, client, rec):
        s = rec["sentinel"]
        try:
            vol = client.volume_inspect(s["name"])
        except dockerapi.DockerApiError as e:
            return ["sentinel_missing"] if e.status == 404 else ["sentinel_unverified"]
        except (WorkerError, OSError):
            return ["sentinel_unverified"]
        return ["sentinel_changed"] if _sentinel_problem(vol, s, self.runtime_id, check_created=True) else []

    def _data_root_reasons(self, rec):
        if self._reader is None:
            return ["data_root_unverifiable"]
        try:
            value = self._reader()
        except Exception:  # noqa: BLE001
            return ["data_root_unverifiable"]
        if not isinstance(value, str) or not value:
            return ["data_root_unverifiable"]
        return [] if value == rec["data_root"] else ["data_root_changed"]

    def require_continuity(self, client=None):
        """The fence's `continuity` hook: nothing when continuous, else `continuity_lost` naming the
        reasons (every affected obligation stays or becomes `unknown`, never released)."""
        r = self.check_continuity(client)
        if not r.continuous:
            raise WorkerError("continuity_lost", "daemon continuity of runtime %s is unknown: %s"
                              % (self.runtime_id, ", ".join(r.reasons)),
                              {"runtime": self.runtime_id, "reasons": list(r.reasons)})

    def current_epoch(self, client=None):
        """`daemon_epoch`: the canary's container id while it runs, None once it exited or is gone (the
        epoch changed and no container created earlier may be started). A daemon that cannot be asked is
        `continuity_lost`."""
        rec = self._read_record()
        _need_state(rec, ("active",))
        try:
            c = client or self._read_client(rec)
            st = self._canary_state(c, rec["canary"]["id"])
        except WorkerError as e:
            if e.code == "continuity_lost":
                raise
            raise WorkerError("continuity_lost", "the daemon_epoch cannot be read: %s" % e.message,
                              {"runtime": self.runtime_id, "reasons": ["daemon_unavailable"], "cause": e.code}) from None
        return rec["canary"]["id"] if st.running else None

    def creation_epoch(self, client=None):
        """The `daemon_epoch` to record with a container at its create. No running canary means the epoch
        is undefined (`epoch_changed`: `rotate_epoch` first): a container created then could never start."""
        cur = self.current_epoch(client)
        if cur is None:
            raise WorkerError("epoch_changed", "no epoch canary is running: start a new epoch before creating containers",
                              {"reason": "no_running_canary"})
        return cur

    def meta(self, client=None, **extra):
        """The identity fields of a `may_execute` line (`fence.guarded_call(meta=...)`): runtime, daemon,
        endpoint and the current `daemon_epoch`."""
        rec = self._read_record()
        out = {"runtime": self.runtime_id, "daemon": rec["daemon_id"], "endpoint": rec["endpoint"],
               "daemon_epoch": self.current_epoch(client)}          # (refuses a retired runtime)
        out.update(extra)
        return out

    def fence_kwargs(self, client=None):
        """`Fence(..., **runtime.fence_kwargs(read_client))`: the `continuity` and `daemon_epoch` hooks."""
        return {"continuity": lambda: self.require_continuity(client),
                "daemon_epoch": lambda: self.current_epoch(client)}

    # ── the epoch rule for starts (AC-7.6) ───────────────────────────────────────────────────────
    def guard_start(self, client, creation_daemon_epoch):
        """No container is started in a `daemon_epoch` other than its `creation_daemon_epoch`."""
        cur = self.current_epoch(client)
        if cur is None or cur != creation_daemon_epoch:
            raise WorkerError("epoch_changed", "the daemon_epoch is not the one the container was created in",
                              {"creation": creation_daemon_epoch, "current": cur})

    def start_container(self, fence, client, cid, *, creation_daemon_epoch, meta=None):
        """A container start through the fence with the epoch rule checked under its lock, before any byte."""
        m = self.meta(client, object_id=cid)
        m.update(meta or {})

        def start(hold):
            self.guard_start(client, creation_daemon_epoch)
            return client.container_start(cid, deadline=hold.deadline)
        return fence.guarded_call("containers.start", start, meta=m)

    def rotate_epoch(self):
        """Under `rt.lock`, with continuity: when the canary no longer runs, start a new one (a new
        `daemon_epoch`; the old canary is kept - T7 reads its exit code) and journal `epoch.changed`.
        Returns the running canary's id."""
        rec = self._read_record()
        _need_state(rec, ("active",))
        client = self.client()
        self.require_continuity(self._read_client(rec))
        old = rec["canary"]
        st = self._canary_state(client, old["id"])
        if st.running:
            return old["id"]
        return self._start_canary(rec, canary_image=rec["canary_image"], previous=(old["id"], st))

    # ── retirement (plan §7.7) ───────────────────────────────────────────────────────────────────
    def retire(self, *, authorized_by, evidence_class, evidence_ref, confirm_runtime, stores=(), observers=None,
               node_binding="", uid=None):
        """`forge-worker runtime retire`: verify the evidence class, mark the ledger `retired`, and give each
        known store its audit row (every non-terminal obligation bound to the runtime becomes `retired`).
        Rerunning the same retirement completes the stores that failed. Never authorizes a new attempt,
        never resolves an effect, never erases an exposure (that is the store's `retire_runtime`)."""
        def refuse(reason, message, **detail):
            return WorkerError("retirement_refused", message, dict(detail, reason=reason))

        if evidence_class not in EVIDENCE_CLASSES:
            raise refuse("no_evidence_class", "retirement needs an evidence class of %s" % ", ".join(EVIDENCE_CLASSES))
        for what, v in (("authorized_by", authorized_by), ("evidence_ref", evidence_ref)):
            if not isinstance(v, str) or not v.strip():
                raise refuse("missing_" + what, "retirement needs %s" % what)
        if confirm_runtime != self.runtime_id:
            raise refuse("confirmation_mismatch", "--confirm-runtime must repeat the runtime id")
        uid = os.geteuid() if uid is None else uid
        with self._admin():
            rec = self._read_record()
            if rec["state"] == "registering":
                raise refuse("not_registered", "the runtime's registration is not complete")
            if rec["state"] == "retired":
                ret = rec["retirement"]
                if (ret["authorized_by"], ret["evidence_class"], ret["evidence_ref"]) != (authorized_by, evidence_class, evidence_ref):
                    raise refuse("already_retired", "the runtime is already retired with other evidence",
                                 retirement_id=ret["retirement_id"])
            else:
                ret = self._verified_retirement(rec, authorized_by, evidence_class, evidence_ref, observers, node_binding, uid, refuse)
                with self._hold([], allow=("active",), purpose="retire"):
                    rec = self._read_record()
                    rec["state"] = "retired"
                    rec["retirement"] = ret
                    self._write_record(rec)
                    self._append({"ev": "retired", "runtime": self.runtime_id, "retirement_id": ret["retirement_id"],
                                  "evidence_class": evidence_class, "authorized_by": authorized_by,
                                  "evidence_ref": evidence_ref, "evidence_digest": ret["evidence_digest"]})
            return self._apply_retirement(ret, stores)

    def _verified_retirement(self, rec, authorized_by, evidence_class, evidence_ref, observers, node_binding, uid, refuse):
        observed = {}
        if evidence_class == "attested_loss":
            answer = self._endpoint_answers(rec)
            if answer != "no":
                raise refuse("runtime_answers" if answer == "yes" else "answer_unverified",
                             "a runtime that answers (or whose answer cannot be judged) is reconciled or decommissioned, "
                             "not attested lost", answer=answer)
            observed["endpoint_answers"] = "no"
        else:
            observed = self._observe(evidence_class, observers, refuse)
        digest = hashlib.sha256(_canon({"runtime_id": self.runtime_id, "daemon_id": rec["daemon_id"],
                                        "evidence_class": evidence_class, "evidence_ref": evidence_ref,
                                        "observed": observed})).hexdigest()
        return {"retirement_id": "ret-" + self._token(), "evidence_class": evidence_class, "authorized_by": authorized_by,
                "evidence_ref": evidence_ref, "evidence_digest": digest, "uid": uid, "node_binding": node_binding,
                "observed": observed, "at": self._wall()}

    @staticmethod
    def _observe(evidence_class, observers, refuse):
        need = ("processes", "persistent_state") + (("decommission",) if evidence_class == "decommissioned_by_control_plane" else ())
        if observers is None or any(not callable(getattr(observers, n, None)) for n in need):
            raise refuse("evidence_unverifiable", "the control plane must observe %s itself" % ", ".join(need))
        try:
            procs = list(observers.processes())
            state = observers.persistent_state()
            dec = observers.decommission() if "decommission" in need else None
        except Exception as e:  # noqa: BLE001
            raise refuse("observer_failed", "an observation failed: %s" % e) from None
        if procs:
            raise refuse("process_present", "a runtime process is still running", processes=[str(p) for p in procs][:8])
        if state is not None:
            raise refuse("state_present", "the recorded persistent state still exists", state=str(state))
        if "decommission" in need and not dec:
            raise refuse("not_decommissioned_by_control_plane", "the control plane did not perform a decommission")
        out = {"processes": 0, "persistent_state": None}
        if "decommission" in need:
            out["decommission"] = json.loads(json.dumps(dec, default=str))
        return out

    def _endpoint_answers(self, rec):
        """'yes' (the recorded daemon ID answers: the sentinel is not consulted, plan §19 C1), 'no' (a DEFINITE
        non-answer: the socket is gone or nobody listens - ENOENT / ECONNREFUSED - or ANOTHER daemon ID answers
        through a verified peer), 'unverified' (everything else: permission denied, a timeout, a 5xx, an endpoint
        or peer that fails verification, an unsafe path, an unreadable answer - never evidence of loss)."""
        try:
            c = dockerapi.DockerClient(_socket_of(rec["endpoint"]), endpoint=self.endpoint_policy(rec), clock=self.clock,
                                       timeouts=self.timeouts)
        except WorkerError as e:
            return "no" if e.detail.get("reason") == "missing" else "unverified"
        try:
            c.ping()
        except WorkerError as e:
            gone = e.detail.get("cause_reason") == "connect_failed" and e.detail.get("errno") in _DEFINITE_NO_ERRNO
            return "no" if gone else "unverified"
        try:
            c.negotiate()
            info = c.info()
        except (WorkerError, dockerapi.DockerApiError, OSError):
            return "unverified"
        return "yes" if info.get("ID") == rec["daemon_id"] else "no"

    def _apply_retirement(self, ret, stores):
        from forgerun import obligations
        rid = "retire:" + ret["retirement_id"]
        record = {k: ret[k] for k in ("uid", "node_binding", "authorized_by", "evidence_class", "evidence_ref",
                                      "evidence_digest")}
        record["request_id"] = rid
        results, first = [], None
        for store in stores:
            try:
                results.append(obligations.retire_runtime(
                    store, self.runtime_id, retirement_id=ret["retirement_id"], evidence_class=ret["evidence_class"],
                    authorized_by=ret["authorized_by"], record=record, request_id=rid))
            except Exception as e:  # noqa: BLE001
                first = first or e
        if first is not None:
            raise first
        return {"runtime_id": self.runtime_id, "retirement_id": ret["retirement_id"],
                "evidence_class": ret["evidence_class"], "evidence_digest": ret["evidence_digest"],
                "stores": results, "remaining_uncertainties": list(UNCERTAINTIES)}

    # ── administrative cleanup of a retired runtime that still answers (plan §7.7) ─────────────────
    def cleanup(self, *, authorized_by, stores):
        """`forge-worker runtime cleanup`: only objects of recorded obligations of this runtime that the
        retirement relinquished (state `retired`): by the recorded id, else by the nonce label with the
        run and attempt labels (exactly one object; ambiguity is reported and left alone). Each result is a
        journaled `admin_cleanup`. No obligation changes and no store is written: this is administrative
        cleanup, never an observation or release evidence."""
        from forgerun import obligations
        if not isinstance(authorized_by, str) or not authorized_by.strip():
            raise WorkerError("retirement_refused", "cleanup needs an authorizing identity", {"reason": "missing_authorized_by"})
        with self._admin():
            rec = self._read_record()
            if rec["state"] != "retired":
                raise WorkerError("retirement_refused", "only a retired runtime is cleaned up", {"reason": "not_retired"})
            client = self.client()
            try:
                info = client.info()
            except dockerapi.DockerApiError as e:
                raise WorkerError("backend_unavailable", "/info failed: %s" % e, {"status": e.status}) from None
            if info.get("ID") != rec["daemon_id"]:
                raise WorkerError("ownership_mismatch", "another daemon answers on the recorded endpoint",
                                  {"reason": "daemon_id_changed", "found": info.get("ID")})
            todo = []
            for store in stores:
                rows = obligations.list_obligations(store, include_terminal=True)
                kinds = {r["obligation_id"]: r["kind"] for r in rows}
                for r in rows:
                    if r["runtime_id"] == self.runtime_id and r["state"] == "retired":
                        kind = r["kind"]
                        if kind == "tombstone":
                            kind = kinds.get(r["guards"], "container")
                        if kind in ("container", "network", "volume"):
                            todo.append((kind, r))
            order = {"container": 0, "network": 1, "volume": 2}
            todo.sort(key=lambda t: order[t[0]])
            entries = []
            for kind, ob in todo:
                entry = self._clean_one(client, kind, ob)
                entry["authorized_by"] = authorized_by
                self._append(dict(entry, ev="admin_cleanup", runtime=self.runtime_id))
                entries.append(entry)
            report = {"runtime_id": self.runtime_id, "daemon_id": rec["daemon_id"], "entries": entries,
                      "complete": all(e["outcome"] in ("removed", "absent") for e in entries)}
            if not report["complete"]:
                raise WorkerError("cleanup_incomplete", "some objects were left alone or could not be removed",
                                  {"report": report})
            return report

    def _clean_one(self, client, kind, ob):
        entry = {"obligation_id": ob["obligation_id"], "kind": ob["kind"], "object_kind": kind,
                 "by": "id" if ob["object_id"] else "nonce", "object_id": None, "outcome": "inconclusive"}
        want = {LABEL_NONCE: ob["nonce"], LABEL_RUN: ob["run_id"], LABEL_ATTEMPT: ob["attempt_id"]}
        try:
            if kind == "volume":
                target = ob["name"]
            elif ob["object_id"]:
                target = ob["object_id"]
                if not _HEX64.match(target):
                    entry["outcome"] = "mismatch"
                    return entry
            else:
                found = self._find_by_nonce(client, kind, want)
                if len(found) > 1:
                    entry["outcome"] = "ambiguous"
                    return entry
                if not found:
                    entry["outcome"] = "absent"
                    return entry
                target = found[0]
            entry["object_id"] = target
            labels = self._labels_of(client, kind, target)
            if labels is None:
                entry["outcome"] = "absent"
                return entry
            if any(labels.get(k) != v for k, v in want.items()):
                entry["outcome"] = "mismatch"
                return entry
            op = {"container": "containers.remove", "network": "networks.remove", "volume": "volumes.remove"}[kind]
            with self._hold([op], allow=("retired",), purpose="admin_cleanup",
                            meta={"name": ob["name"], "nonce": ob["nonce"], "object_id": target}) as h:
                # Low #13: the check above and the DELETE are two requests, and Docker has no conditional delete.
                # Re-read the labels INSIDE the hold, immediately before the request (nothing was journaled yet),
                # so only a swap between this read and the DELETE itself remains: a stated residual, never a
                # window as wide as the whole census.
                again = self._labels_of(client, kind, target)
                if again is None:
                    entry["outcome"] = "absent"
                    return entry
                if any(again.get(k) != v for k, v in want.items()):
                    entry["outcome"] = "mismatch"
                    return entry
                rm = {"container": client.container_remove, "network": client.network_remove, "volume": client.volume_remove}[kind]
                try:
                    rm(target, deadline=h.deadline)
                except dockerapi.DockerApiError as e:
                    if e.status != 404:
                        raise
            entry["outcome"] = "removed" if self._labels_of(client, kind, target) is None else "inconclusive"
        except (WorkerError, dockerapi.DockerApiError) as e:
            entry["outcome"] = "inconclusive"
            entry["error"] = getattr(e, "code", type(e).__name__)
        return entry

    @staticmethod
    def _find_by_nonce(client, kind, want):
        filt = {"label": ["%s=%s" % kv for kv in sorted(want.items())]}
        rows = client.container_list(all=True, filters=filt) if kind == "container" else client.network_list(filters=filt)
        out = []
        for r in rows:
            labels = r.get("Labels") or {}
            if all(labels.get(k) == v for k, v in want.items()):
                out.append(r["Id"])
        return out

    @staticmethod
    def _labels_of(client, kind, ident):
        """The labels of an object read by id (volume: by name); None when it is gone."""
        try:
            if kind == "container":
                info = client.container_inspect(ident)
                return (info.get("Config") or {}).get("Labels") or info.get("Labels") or {}
            if kind == "network":
                return client.network_inspect(ident).get("Labels") or {}
            return client.volume_inspect(ident).get("Labels") or {}
        except dockerapi.DockerApiError as e:
            if e.status == 404:
                return None
            raise


# ── helpers ─────────────────────────────────────────────────────────────────────────────────────
def _socket_of(endpoint):
    return endpoint[len("unix://"):]


def _need_state(rec, allow):
    if rec["state"] in allow:
        return
    if rec["state"] == "retired":
        raise WorkerError("runtime_retired", "runtime %s is retired" % rec["runtime_id"],
                          {"runtime": rec["runtime_id"], "retirement_id": (rec.get("retirement") or {}).get("retirement_id")})
    raise WorkerError("capability_unavailable", "runtime %s is %s" % (rec["runtime_id"], rec["state"]),
                      {"reason": rec["state"]})


def _sentinel_problem(vol, s, runtime_id, *, check_created):
    labels = vol.get("Labels") or {}
    if labels.get(LABEL_NONCE) != s["nonce"] or labels.get(LABEL_ROLE) != ROLE_SENTINEL \
            or labels.get(LABEL_RUNTIME) != runtime_id:
        return "labels"
    if vol.get("Name") != s["name"]:
        return "name"
    if vol.get("Driver") != "local":
        return "driver"
    if check_created and (vol.get("CreatedAt") != s["created_at"] or vol.get("Driver") != s["driver"]):
        return "created_at"
    return None


MAX_CANARY_SEQ = 10 ** 9      # far above any real rotation count; keeps the canary name short (security review L3)


def _seq_of(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_CANARY_SEQ else None


def _max_canary_seq(rec):
    """The highest canary sequence the record names: the persisted counter, the current canary, the retained history
    and a pending allocation (WF-008C §7.61; the counter alone once every record carries it)."""
    seqs = [_seq_of(rec.get("canary_seq"))]
    for e in [rec.get("canary"), rec.get("pending_canary")] + list(rec.get("epochs") or []):
        if isinstance(e, dict):
            seqs.append(_seq_of(e.get("seq")))
    return max([s for s in seqs if s is not None] or [0])


def _recorded_canary(rec, cid):
    """The canary entry (current or retained history) this record holds under container id `cid`, else None."""
    for e in [rec.get("canary")] + list(rec.get("epochs") or []):
        if isinstance(e, dict) and e.get("id") == cid:
            return e
    return None


def _parse_record(data):
    try:
        rec = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise _unsafe("bad_record", "runtime.json is not JSON") from None
    need = ("runtime_id", "state", "endpoint", "daemon_id", "data_root", "sentinel")
    if (not isinstance(rec, dict) or any(k not in rec for k in need) or rec["state"] not in STATES
            or not isinstance(rec["endpoint"], str) or not rec["endpoint"].startswith("unix://")
            or not isinstance(rec["sentinel"], dict)):
        raise _unsafe("bad_record", "runtime.json is not a runtime record")
    peers = rec.get("peers")
    if not isinstance(peers, list) or not peers or any(
            not isinstance(p, dict) or set(p) != {"uid", "exe"} or isinstance(p["uid"], bool) or not isinstance(p["uid"], int)
            or not (p["exe"] is None or isinstance(p["exe"], str)) for p in peers):
        raise _unsafe("bad_record", "runtime.json records no valid trusted-peer allowlist (plan §19 A1): re-register")
    tg = rec.get("trusted_group")
    if tg is not None:
        try:
            dockerapi.TrustedGroup.from_dict(tg)
        except ValueError:
            raise _unsafe("bad_record", "runtime.json records an invalid trusted group (plan 19.2): re-register") from None
    if rec["state"] != "registering" and not isinstance(rec.get("canary"), dict):
        raise _unsafe("bad_record", "an active runtime has a canary")
    if "canary_seq" in rec and _seq_of(rec["canary_seq"]) is None:
        raise _unsafe("bad_record", "runtime.json records an invalid canary sequence counter")
    if "canary_seq" in rec and _max_canary_seq(dict(rec, canary_seq=0)) > rec["canary_seq"]:
        raise _unsafe("bad_record", "runtime.json names a canary sequence above its counter")
    if rec["state"] == "retired" and not isinstance(rec.get("retirement"), dict):
        raise _unsafe("bad_record", "a retired runtime records its retirement")
    return rec
