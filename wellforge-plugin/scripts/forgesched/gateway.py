"""The local gateway (plan §5, the trust boundary): an `AF_UNIX` stream socket at `<state>/sched.sock`.

* **Where.** The state dir must be owner-only (0700) on a trusted chain, the socket 0600 and ours; both are
  verified when the socket is bound and again before every accepted connection is served. A failed
  re-check refuses that connection (`gateway_unsafe`, journaled) and serves nothing.
* **Who.** The caller is the kernel's peer uid - `SO_PEERCRED` on Linux; on macOS
  `getsockopt(SOL_LOCAL=0, LOCAL_PEERCRED=1)` returning a `struct xucred` (`cr_version` must be
  `XUCRED_VERSION` 0, then `cr_uid`), with libc `getpeereid` through ctypes as the fallback. A peer uid
  that cannot be read is refused. A `uid` / `user` / `caller` field in a body is ignored.
* **Who may speak.** A peer uid that is not in operators.json is refused (`caller_unknown`, journaled) BEFORE its
  frame is read: an unlisted uid cannot make the gateway wait for, size or parse anything.
* **What.** One frame in, one frame out: a 4-byte big-endian length, then that many bytes of JSON
  (`{"command": ..., "args": {...}}`), at most 256 KiB, read within 5 s. The command set is closed
  (`request.COMMANDS`); none of them executes an argument. `cancel` and `reconcile` only record the
  intent and wake the scheduler through the callbacks it registers: the gateway performs no worker action.
* **Trust.** The socket's mode keeps other uids out, nothing more: every process running as an operator
  uid, including a host-backend worker and the harness it runs, can connect and is authorized by its
  uid's roles alone. Protected separation requires WF-008B (`TRUST_STATEMENT`).

The gateway is a thread. It opens its own store handle in that thread (SQLite handles are per thread)
and serves one connection at a time; no store transaction is open while it waits for a connection or
for a client's bytes.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import errno
import json
import os
import select
import socket
import stat
import struct
import sys
import threading
import time
import uuid

from . import SchedError, TRUST_STATEMENT, request as R

_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from forgerun import canonical  # noqa: E402
from forgerun.errors import StoreError  # noqa: E402
from forgeworker import fs as _fs  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

MAX_FRAME = 256 * 1024
READ_DEADLINE_S = 5.0
ACCEPT_POLL_S = 0.5
SOL_LOCAL, LOCAL_PEERCRED, XUCRED_VERSION = 0, 1, 0
_XUCRED = struct.Struct("=IIh2x16I")   # cr_version, cr_uid, cr_ngroups, (pad), cr_groups[16]
_UCRED = struct.Struct("=iII")         # pid, uid, gid
_NO_UID = 0xFFFFFFFF                   # (uid_t)-1: the kernel's "no such user", never a real peer


# ── the peer uid ───────────────────────────────────────────────────────────────────────────────
def _darwin_xucred(sock):
    raw = sock.getsockopt(SOL_LOCAL, LOCAL_PEERCRED, _XUCRED.size)
    if len(raw) < 10:
        raise OSError(errno.EINVAL, "short xucred (%d bytes)" % len(raw))
    version, uid, _ngroups = struct.unpack_from("=IIh", raw)
    if version != XUCRED_VERSION:
        raise OSError(errno.EINVAL, "xucred version %d is not %d" % (version, XUCRED_VERSION))
    return uid


def _getpeereid(sock):
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    uid, gid = ctypes.c_uint32(), ctypes.c_uint32()
    if libc.getpeereid(sock.fileno(), ctypes.byref(uid), ctypes.byref(gid)) != 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e))
    return uid.value


def peer_uid(sock, *, platform=None):
    """The connected peer's uid from the kernel, or `SchedError("peer_unknown")`. Returns (uid, method)."""
    plat = platform or sys.platform
    errors = []
    if plat.startswith("linux"):
        try:
            raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size)
            pid, uid, _gid = _UCRED.unpack(raw)
            # Linux does not fail on a socket with no peer (never connected): it answers pid 0 and uid/gid
            # (uid_t)-1. A pid that is 0 or a uid that is -1 is not a credential, whatever the call's status:
            # refusing is the only safe reading (a peer in another PID namespace also reads pid 0 and is refused).
            if pid <= 0 or uid == _NO_UID:
                errors.append("SO_PEERCRED: no real credentials (pid %d, uid %d)" % (pid, uid))
            else:
                return uid, "SO_PEERCRED"
        except (OSError, AttributeError, struct.error) as e:
            errors.append("SO_PEERCRED: %s" % e)
    elif plat == "darwin":
        try:
            uid = _darwin_xucred(sock)
            if uid != _NO_UID:
                return uid, "LOCAL_PEERCRED"
            errors.append("LOCAL_PEERCRED: no real credentials (uid -1)")
        except (OSError, struct.error) as e:
            errors.append("LOCAL_PEERCRED: %s" % e)
        try:
            uid = _getpeereid(sock)
            if uid != _NO_UID:
                return uid, "getpeereid"
            errors.append("getpeereid: no real credentials (uid -1)")
        except (OSError, AttributeError, TypeError) as e:
            errors.append("getpeereid: %s" % e)
    else:
        errors.append("platform %s has no supported peer-credential call" % plat)
    raise SchedError("peer_unknown", "the peer uid cannot be read; the connection is refused", {"errors": errors})


# ── framing ────────────────────────────────────────────────────────────────────────────────────
def _recv_exact(conn, n, deadline):
    buf = bytearray()
    while len(buf) < n:
        left = deadline - time.monotonic()
        if left <= 0:
            raise SchedError("read_timeout", "the request was not received within %.0f s" % READ_DEADLINE_S, {})
        conn.settimeout(left)
        try:
            chunk = conn.recv(min(65536, n - len(buf)))
        except socket.timeout:
            raise SchedError("read_timeout", "the request was not received within %.0f s" % READ_DEADLINE_S,
                             {}) from None
        if not chunk:
            raise SchedError("frame_invalid", "the connection closed before a whole frame arrived",
                             {"received": len(buf), "expected": n})
        buf += chunk
    return bytes(buf)


def read_frame(conn, *, deadline_s=READ_DEADLINE_S, max_frame=MAX_FRAME):
    """One length-prefixed JSON object; `frame_too_large` before the body is read, `read_timeout`."""
    deadline = time.monotonic() + deadline_s
    (n,) = struct.unpack(">I", _recv_exact(conn, 4, deadline))
    if n > max_frame:
        raise SchedError("frame_too_large", "a frame is at most %d bytes (got a length of %d)" % (max_frame, n),
                         {"limit": max_frame, "length": n})
    if n == 0:
        raise SchedError("frame_invalid", "an empty frame", {})
    body = _recv_exact(conn, n, deadline)
    try:
        obj = canonical.loads_strict(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise SchedError("frame_invalid", "the frame is not UTF-8 JSON: %s" % str(e)[:200], {}) from None
    if not isinstance(obj, dict):
        raise SchedError("frame_invalid", "the frame must be a JSON object", {})
    return obj


def encode_frame(obj):
    body = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return struct.pack(">I", len(body)) + body


def send_frame(conn, obj, *, timeout=READ_DEADLINE_S):
    conn.settimeout(timeout)
    conn.sendall(encode_frame(obj))


# ── the socket's place ─────────────────────────────────────────────────────────────────────────
def verify_place(state_dir, sock_path, *, allow_sticky=False, expect=None):
    """The state dir is owner-only on a trusted chain; the socket is ours, not a link, mode 0600 exactly
    (no group/other bit); with `expect` = (dev, ino), still the socket we bound."""
    try:
        os.close(_fs.open_dir_chain(state_dir, private_leaf=True, allow_sticky=allow_sticky))
        _fs.check_socket_path(sock_path, allow_sticky=allow_sticky)
    except WorkerError as e:
        raise SchedError("gateway_unsafe", "the gateway's place cannot be trusted: %s" % e.message,
                         dict(e.detail, path=sock_path)) from None
    st = os.lstat(sock_path)
    if st.st_mode & 0o077:
        raise SchedError("gateway_unsafe", "the socket must be 0600 (mode %04o)" % (st.st_mode & 0o7777),
                         {"reason": "mode", "path": sock_path})
    if expect is not None and (st.st_dev, st.st_ino) != expect:
        raise SchedError("gateway_unsafe", "the socket at %s is not the one the gateway bound" % sock_path,
                         {"reason": "replaced", "path": sock_path})
    return st


def bind_socket(state_dir, sock_path, *, allow_sticky=False):
    """Bind the gateway socket (0600) in the verified state dir. A stale socket of ours is replaced; anything
    else at that name is refused."""
    try:
        os.close(_fs.open_dir_chain(state_dir, private_leaf=True, allow_sticky=allow_sticky))
    except WorkerError as e:
        raise SchedError("gateway_unsafe", "the state dir cannot be trusted: %s" % e.message,
                         dict(e.detail, path=state_dir)) from None
    if os.path.dirname(sock_path) != state_dir:
        raise SchedError("gateway_unsafe", "the socket must live directly in the state dir", {"path": sock_path})
    try:
        st = os.lstat(sock_path)
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.geteuid():
            raise SchedError("gateway_unsafe", "%s exists and is not a socket of ours" % sock_path,
                             {"reason": "occupied", "path": sock_path})
        os.unlink(sock_path)
    except FileNotFoundError:
        pass
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        s.bind(sock_path)
    except OSError:
        s.close()
        raise
    finally:
        os.umask(old)
    os.chmod(sock_path, 0o600)
    s.listen(16)
    st = verify_place(state_dir, sock_path, allow_sticky=allow_sticky)
    return s, (st.st_dev, st.st_ino)


# ── the gateway ────────────────────────────────────────────────────────────────────────────────
class Gateway:
    """Serve the closed command set on `<state>/sched.sock` in a thread.

    `open_store()` returns a fresh `forgerun.Store` (called in the gateway thread). `adapters` maps adapter
    names to execution adapters; `spec_reader(sha, path)` reads the spec at base, after `fetch_base(repo, sha)` (when
    given) brought the base into the run repository. The scheduler registers
    `on_cancel(run_id)`, `on_reconcile(run_id or None)` and `wake()`; without them the intent is still
    recorded and simply waits for a scheduler."""

    def __init__(self, cfg, open_store, adapters, *, spec_reader=None, on_cancel=None, on_reconcile=None,
                 wake=None, peer=peer_uid, clock=None, fetch_base=None, node_profile=None):
        self.cfg = cfg
        self.node_profile = node_profile     # the WF-008A node profile submit checks the envelope against (AC-5.1)
        self.open_store = open_store
        self.adapters = adapters or {}
        self.spec_reader = spec_reader
        self.fetch_base = fetch_base
        self.on_cancel, self.on_reconcile, self.wake = on_cancel, on_reconcile, wake
        self.peer = peer
        self.clock = clock
        self._sock = None
        self._ident = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._open_error = None
        self._thread = None
        self._store = None
        self.served = 0
        self.last_peer_method = None

    def register(self, *, on_cancel=None, on_reconcile=None, wake=None):
        self.on_cancel = on_cancel or self.on_cancel
        self.on_reconcile = on_reconcile or self.on_reconcile
        self.wake = wake or self.wake

    @property
    def socket_path(self):
        return self.cfg.socket_path

    def bind(self):
        self._sock, self._ident = bind_socket(self.cfg.state_dir, self.socket_path, allow_sticky=self.cfg.allow_sticky)
        return self

    def start(self):
        if self._sock is None:
            self.bind()
        self._ready.clear()
        self._open_error = None
        self._thread = threading.Thread(target=self._serve, name="forgesched-gateway", daemon=True)
        self._thread.start()
        self._ready.wait(60)       # the thread's own store is open (or failed) before start returns
        if self._open_error is not None:
            err, self._open_error = self._open_error, None
            self.stop()
            raise err
        return self

    def stop(self, timeout=10.0):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None
                try:
                    st = os.lstat(self.socket_path)
                    if self._ident == (st.st_dev, st.st_ino):
                        os.unlink(self.socket_path)
                except OSError:
                    pass

    def _serve(self):
        try:
            try:
                self._store = self.open_store()
            except BaseException as e:  # noqa: BLE001 - reported to start(), which raises it
                self._open_error = e
                return
            finally:
                self._ready.set()
            while not self._stop.is_set():
                r, _, _ = select.select([self._sock], [], [], ACCEPT_POLL_S)
                if not r:
                    continue
                try:
                    conn, _addr = self._sock.accept()
                except OSError:
                    continue
                try:
                    self.handle(conn)
                except Exception as e:  # noqa: BLE001 - one bad connection never stops the gateway
                    self._journal_refusal(SchedError("internal_error", "%s: %s" % (type(e).__name__, str(e)[:200])),
                                          "?", None)
                finally:
                    try:
                        conn.close()
                    except OSError:
                        pass
                    self.served += 1
        finally:
            if self._store is not None:
                self._store.close()

    def _journal_refusal(self, err, command, uid, **kw):
        return R.refuse(self._store, err, command=command, caller_uid=uid, **kw)

    def handle(self, conn):
        """One connection: re-verify the place, read the peer uid, read one frame, reply once."""
        uid, command = None, "?"
        try:
            verify_place(self.cfg.state_dir, self.socket_path, allow_sticky=self.cfg.allow_sticky, expect=self._ident)
            uid, self.last_peer_method = self.peer(conn)
            if self.cfg.roles_of(uid) is None:     # L4: an unlisted uid is refused before a byte of its frame is read
                raise SchedError("caller_unknown", "uid %s is not listed in the operators file" % uid, {"uid": uid})
            frame = read_frame(conn)
            command = frame.get("command")
            if not isinstance(command, str):
                raise SchedError("frame_invalid", "the frame has no command", {})
            reply = self.dispatch(command, frame.get("args"), uid)
        except SchedError as e:
            reply = self._journal_refusal(e, command if isinstance(command, str) else "?", uid)
        try:
            send_frame(conn, reply)
        except OSError:
            pass
        return reply

    def dispatch(self, command, args, uid):
        """A command from a verified peer uid. Returns the reply (refusals journaled)."""
        store = self._store
        try:
            if self.cfg.roles_of(uid) is None:   # an unknown uid is refused before anything else is looked at
                raise SchedError("caller_unknown", "uid %s is not listed in the operators file" % uid, {"uid": uid})
            args = R.check_command_args(command, args)
            if command == "submit":
                return R.submit(store, self.cfg, args, uid, self.adapters, spec_reader=self.spec_reader,
                                clock=self.clock, fetch_base=self.fetch_base,
                                node_profile=self.node_profile)
            if command in ("approve", "reject"):
                return R.decide(store, self.cfg, args, uid, "granted" if command == "approve" else "rejected")
            roles = R.check_role(self.cfg, uid, command)
            if command == "ping":
                return {"ok": True, "command": "ping", "uid": uid, "roles": sorted(roles), "trust": TRUST_STATEMENT}
            if command == "list":
                return {"ok": True, "command": "list", "runs": list_runs(store)}
            if command == "status":
                return status(store, _need(args, "run_id"))
            if command == "cancel":
                return self._cancel(store, args, uid)
            if command == "reconcile":
                return self._reconcile(store, args, uid)
            raise SchedError("command_unknown", "%r is not served" % command, {"command": command})
        except SchedError as e:
            return self._journal_refusal(e, command, uid, run_id=(args or {}).get("run_id") if isinstance(args, dict) else None)
        except StoreError as e:
            return self._journal_refusal(SchedError(e.code, e.message, e.detail), command, uid,
                                         run_id=(args or {}).get("run_id") if isinstance(args, dict) else None)

    def _cancel(self, store, args, uid):
        run_id = _need(args, "run_id")
        rid = args.get("request_id") or uuid.uuid4().hex
        store.get_run(run_id)  # not_found before anything is recorded
        fact = store.record_fact(request_id="cancel:%s" % rid, run_id=run_id, kind="cancel_requested",
                                 data={"run_id": run_id, "requested_by_uid": uid, "request_id": rid})
        if self.on_cancel:
            self.on_cancel(run_id)
        if self.wake:
            self.wake()
        return {"ok": True, "command": "cancel", "run_id": run_id, "state": "cancel_requested",
                "journal_id": fact["journal_id"], "scheduler": bool(self.on_cancel)}

    def _reconcile(self, store, args, uid):
        run_id = args.get("run_id")
        if run_id is not None:
            store.get_run(_need(args, "run_id"))
        rid = args.get("request_id") or uuid.uuid4().hex
        entry = store.journal_node(request_id="reconcile:%s" % rid, kind="node",
                                   data={"event": "reconcile_requested", "run_id": run_id, "requested_by_uid": uid})
        if self.on_reconcile:
            self.on_reconcile(run_id)
        if self.wake:
            self.wake()
        return {"ok": True, "command": "reconcile", "run_id": run_id, "state": "reconcile_requested",
                "entry_id": entry["entry_id"], "scheduler": bool(self.on_reconcile)}


def _need(args, key):
    v = (args or {}).get(key)
    if not isinstance(v, str) or not v or len(v) > 200:
        raise SchedError("request_invalid", "%s is required" % key, {"field": key})
    return v


def list_runs(store, limit=200):
    return R._query(store, "SELECT r.run_id, r.state, r.created_at, q.profile, q.effective_risk, "
                           "json_extract(q.request_json, '$.request_id') AS request_id, h.head_sha "
                           "FROM run_requests q JOIN runs r ON r.run_id = q.run_id "
                           "LEFT JOIN run_heads h ON h.run_id = q.run_id "
                           "ORDER BY r.created_at, r.run_id LIMIT ?", (limit,))


def status(store, run_id):
    v = store.run_view(run_id)
    tasks = []
    for t in v["tasks"]:
        pending = [a for a in t["approvals"] if a["state"] == "pending"]
        tasks.append({"ref": t["ref"], "task_id": t["task_id"], "state": t["state"],
                      "kind": (t["spec"] or {}).get("kind"), "attempts": len(t["attempts"]),
                      "approval": None if not t["approvals"] else {
                          k: t["approvals"][-1][k] for k in ("approval_id", "state", "gate", "request_sha256",
                                                              "scope_sha256", "revision")},
                      "pending_approval": bool(pending)})
    return {"ok": True, "command": "status", "run_id": run_id, "state": v["state"], "result": v.get("result"),
            "profile": (v["request"] or {}).get("profile"), "head": (v["head"] or {}).get("head_sha"),
            "budget": v["budget"], "tasks": tasks}


# ── the client ─────────────────────────────────────────────────────────────────────────────────
def call(sock_path, command, args=None, *, timeout=30.0):
    """Send one frame, return the reply (the CLI and the tests use this)."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        s.sendall(encode_frame({"command": command, "args": args or {}}))
        return read_frame(s, deadline_s=timeout, max_frame=16 * 1024 * 1024)
    finally:
        s.close()
