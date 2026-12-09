"""Docker Engine API client over a validated unix socket (WF-008 T4; plan §5, §6, §6.1, §8.6).

Standard library only: `socket.AF_UNIX` + an `http.client.HTTPConnection` subclass. The socket
path is passed in explicitly; the caller validated its chain with `fs.check_socket_path` and this
module additionally refuses anything that is not a socket (at construction and at every connect).

**The endpoint is verified, not assumed (plan §19 A1).** A client is built with a mandatory `EndpointPolicy`:
the ancestor chain, owner and permissions of the socket (`fs.check_socket_path`) are checked at construction
and AGAIN at every connect; the socket's identity is compared across the `connect`; and right after the
connect, before any byte is sent, the kernel's peer credentials (macOS `LOCAL_PEERCRED` + `LOCAL_PEERPID`,
Linux `SO_PEERCRED`) must match one entry of the policy's explicit peer allowlist (`TrustedPeer`: the
peer's uid, optionally its executable). There is no "root or the daemon" rule: Docker Desktop's
`com.docker.backend` and Lima's forwarded socket are user-owned proxies and are admitted only because
they are listed (and recorded by the runtime ledger at registration). A refusal is `DockerEndpointRefused`
(`backend_unavailable`, `sent=False`) and an unreadable credential is a refusal, never a skip.

**Nothing ambient is ever consulted**: no environment variables (`DOCKER_HOST`, `DOCKER_CONTEXT`,
`DOCKER_CONFIG`, proxies), no contexts, no `~/.docker/config.json`, no CLI, no plugins, no
redirects, no TCP/TLS. A test greps this source for the words that would betray otherwise.

**Operations.** Exactly the plan §6 table (`OPERATIONS`) and nothing else; there is no generic
`request()`. Not used anywhere: exec, build, pull, push, tag, image removal, logs, commit, events,
plugins, swarm.

**Outcomes** (plan §6 journal rule). Every call ends `ok` (a 2xx whose body parsed and passed its
shape check), `error` (the daemon answered with a status outside the expected set:
`DockerApiError`; settled by §8.6, never read as "not created") or `unknown` (everything else:
no response, disconnect, timeout, oversize or malformed reply: `DockerTransportError`). Neither a
response nor its absence is ever a conclusive negative (S-D1). Each exception carries `.outcome`
and `.sent` (whether a request byte may have left). T5 journals `may_execute` from the
`before_send` hook, which runs after connect and **before the first request byte**, and the outcome
from `on_outcome`.

**Bounds.** One request per connection (`Connection: close`, `SOCK_CLOEXEC`), a per-call
`Deadline` (T1 clock) enforced before every read and write (a slow drip cannot outlive it),
response byte caps per endpoint, strict JSON (UTF-8, no NaN/Infinity, no duplicate keys, depth
<= 64, expected top-level type and keys), duplicate/contradictory length headers refused.
Archive bodies are raw tar streams with size caps; the tar policy itself is T10.
"""
from __future__ import annotations

import base64
import binascii
import collections
import dataclasses
import errno
import http.client
import json
import os
import re
import socket
import stat
import struct
import sys
import urllib.parse

from . import fs, procid
from .clock import Deadline, MonotonicClock, Timeouts
from .errors import WorkerError

API_VERSION = "1.43"          # the pinned request prefix (plan §6)
_API = (1, 43)
MAX_JSON_DEPTH = 64
KiB = 1024
MiB = 1024 * 1024
CAP_4K, CAP_64K, CAP_1M, CAP_8M = 4 * KiB, 64 * KiB, MiB, 8 * MiB
ARCHIVE_PUT_MAX = 512 * MiB   # plan §6: client-built tar only (<= 512 MiB, §9.2)
ARCHIVE_GET_MAX = 512 * MiB   # default; the tar policy (T10) sets its own caps
ATTACH_STDIN_MAX = 64 * KiB   # plan §8.3: one JSON object <= 64 KiB
ATTACH_OUTPUT_MAX = 64 * MiB  # plan §6: run-owned file cap, default 64 MiB
ATTACH_FRAME_MAX = MiB
SUN_PATH_MAX = 103            # macOS sun_path is 104 incl. NUL (Linux 108): the lower bound

_ID = re.compile(r"[0-9a-f]{64}\Z")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,254}\Z")
_VER = re.compile(r"([0-9]{1,3})\.([0-9]{1,3})\Z")           # ASCII digits only: `\d` accepts Unicode digits
_DIGITS = re.compile(r"[0-9]{1,18}\Z")
_CHUNK = re.compile(rb"([0-9A-Fa-f]{1,16})[ \t]*(?:;[^\r\n]*)?\r?\n\Z")
_SIGNAL = re.compile(r"(?:SIG)?[A-Z0-9]{1,12}\Z")
_CONFLICT_ID = re.compile(r'already in use by container "([0-9a-f]{64})"')


# ── errors ──────────────────────────────────────────────────────────────────────────────
class DockerApiError(Exception):
    """The daemon answered with a status outside the operation's expected set. Not a
    conclusive negative for anything: the caller settles it (plan §8.6). `message` <= 4 KiB."""

    outcome = "error"
    sent = True

    def __init__(self, status, message, body=None, op=None):
        super().__init__("docker api %s: %s" % (status, message[:200]))
        self.status = status
        self.message = message
        self.body = body
        self.op = op

    @property
    def conflicting_id(self):
        """The id named by a 409 name conflict ('... already in use by container "<id>"')."""
        m = _CONFLICT_ID.search(self.message or "")
        return m.group(1) if m else None


class DockerTransportError(WorkerError):
    """No usable answer: the outcome of the request is `unknown`. `reason` distinguishes the
    cases; `sent` says whether a request byte may have left the process."""

    outcome = "unknown"
    CODE = "backend_unavailable"
    REASON = "transport"

    def __init__(self, message, *, reason=None, sent=True, detail=None, code=None):
        self.reason = reason or self.REASON
        self.sent = sent
        d = {"reason": self.reason, "sent": sent}
        d.update(detail or {})
        super().__init__(code or self.CODE, message, d)


class DockerConnectError(DockerTransportError):
    REASON = "connect_failed"

    def __init__(self, message, **kw):
        kw.setdefault("sent", False)
        super().__init__(message, **kw)


class DockerTimeout(DockerTransportError):
    CODE = "timeout"
    REASON = "timeout"


class DockerDisconnected(DockerTransportError):
    REASON = "disconnected"


class DockerResponseTooLarge(DockerTransportError):
    REASON = "response_too_large"


class DockerMalformedResponse(DockerTransportError):
    REASON = "malformed_response"


class DockerVersionError(DockerTransportError):
    REASON = "version_out_of_range"


class DockerBackendUnavailable(DockerTransportError):
    REASON = "backend_unavailable"


class DockerEndpointRefused(DockerTransportError):
    """The endpoint failed verification (plan §19 A1): the peer behind the socket is not one the policy lists, its
    credentials could not be read, or the socket was replaced while connecting. Nothing was sent (`sent=False`).
    NOT a `connect_failed`: a refused endpoint is not evidence that the daemon is gone. `detail["why"]`:
    `peer_uid_not_allowed`, `peer_exe_mismatch`, `peer_unverifiable`, `socket_replaced`."""
    REASON = "endpoint_refused"

    def __init__(self, message, *, why, **kw):
        kw.setdefault("sent", False)
        d = dict(kw.pop("detail", None) or {})
        d["why"] = why
        super().__init__(message, detail=d, **kw)


class UnfencedMutation(RuntimeError):
    """A mutating call on a client built without a `before_send` hook (a programming error:
    the fence must journal `may_execute`). `allow_unfenced=True` is the explicit opt-out."""


def conflict_id(err):
    return err.conflicting_id if isinstance(err, DockerApiError) else None


# ── the endpoint policy and the peer (plan §19 A1) ──────────────────────────────────────
def _ascii_int(text):
    """A non-negative integer from ASCII digits only (at most 18), else None. `str.isdigit()` and `int()` accept
    Unicode digits and superscripts (`"\xb2".isdigit()` is true, `int("\xb2")` raises): never used on protocol fields."""
    if not isinstance(text, str) or not _DIGITS.match(text):
        return None
    return int(text)


@dataclasses.dataclass(frozen=True)
class PeerInfo:
    """What the kernel says about the process behind a connected unix socket. `uid` is authoritative; `pid` and
    `exe` are best-effort (a pid may be recycled between the kernel's answer and the lookup of its executable)."""
    uid: int
    pid: object = None
    exe: object = None

    def to_dict(self):
        return {"uid": self.uid, "pid": self.pid, "exe": self.exe}


@dataclasses.dataclass(frozen=True)
class TrustedPeer:
    """One entry of the explicit peer allowlist: the peer's uid, and optionally the resolved path of its executable
    (Docker Desktop: `/Applications/Docker.app/Contents/MacOS/com.docker.backend`, uid of the user). An entry with
    an `exe` needs the exe to be obtainable AND equal; an entry without one admits that uid."""
    uid: int
    exe: object = None

    def __post_init__(self):
        if isinstance(self.uid, bool) or not isinstance(self.uid, int) or self.uid < 0:
            raise ValueError("a trusted peer needs a non-negative integer uid: %r" % (self.uid,))
        if self.exe is not None and (not isinstance(self.exe, str) or not self.exe.startswith("/") or "\0" in self.exe):
            raise ValueError("a trusted peer's exe is an absolute path: %r" % (self.exe,))

    def to_dict(self):
        return {"uid": self.uid, "exe": self.exe}

    @classmethod
    def from_dict(cls, d):
        if not isinstance(d, dict) or set(d) - {"uid", "exe"} or "uid" not in d:
            raise ValueError("a trusted peer is {uid, exe?}: %r" % (d,))
        return cls(d["uid"], d.get("exe"))


def peer_credentials(sock):
    """The kernel-reported credentials of the peer of a connected `AF_UNIX` socket: macOS `LOCAL_PEERCRED` (an
    `xucred`) and `LOCAL_PEERPID`; Linux `SO_PEERCRED` (`struct ucred`). The executable comes from `procid.exe_path`.
    Anything unreadable or an unsupported platform is `unverifiable`."""
    try:
        if sys.platform == "darwin":
            raw = sock.getsockopt(0, 1, 76)                         # SOL_LOCAL, LOCAL_PEERCRED, sizeof(struct xucred)
            version, uid = struct.unpack_from("=II", raw)
            if version != 0:
                raise WorkerError("unverifiable", "unknown xucred version %d" % version, {"reason": "peer_credentials"})
            try:
                pid = struct.unpack("=i", sock.getsockopt(0, 2, 4))[0]   # LOCAL_PEERPID
            except OSError:
                pid = None
        elif sys.platform.startswith("linux"):
            raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            pid, uid, _gid = struct.unpack("3i", raw)
        else:
            raise WorkerError("unverifiable", "no peer credentials on platform %r" % sys.platform,
                              {"reason": "peer_credentials"})
    except (OSError, struct.error, AttributeError) as e:
        raise WorkerError("unverifiable", "peer credentials cannot be read: %s" % e, {"reason": "peer_credentials"}) from None
    pid = pid if isinstance(pid, int) and pid > 0 else None
    return PeerInfo(uid, pid, procid.exe_path(pid) if pid else None)


@dataclasses.dataclass(frozen=True)
class TrustedGroup:
    """The group an administrator trusts to reach a root-owned 0660 socket (Linux rootful, plan 19.2): its gid and the uids
    (`uids`, the trusted computing base) that may be its members. Group membership grants root-equivalent access."""
    gid: int
    uids: tuple

    def __post_init__(self):
        ok = lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0  # noqa: E731
        if not ok(self.gid) or not isinstance(self.uids, (tuple, list, frozenset, set)) or not all(ok(u) for u in self.uids):
            raise ValueError("a trusted group needs a gid and integer uids: %r %r" % (self.gid, self.uids))
        object.__setattr__(self, "uids", tuple(sorted(set(self.uids))))

    def to_dict(self):
        return {"gid": self.gid, "uids": list(self.uids)}

    @classmethod
    def from_dict(cls, d):
        if not isinstance(d, dict) or set(d) != {"gid", "uids"} or not isinstance(d["uids"], list):
            raise ValueError("a trusted group is {gid, uids}: %r" % (d,))
        return cls(d["gid"], d["uids"])


class EndpointPolicy:
    """What a connection to the Docker socket must satisfy before a byte is sent (plan §19 A1):

    * `peers`: the explicit allowlist (`TrustedPeer`s, at least one). The runtime ledger records it at registration.
    * `owners`: uids allowed to own the socket and its ancestors (default: the effective uid and root: the
      descriptor-walk rules of `fs.check_socket_path`); `allow_sticky`: a sticky world-writable ancestor (`/tmp`).
    * `peer_reader(sock) -> PeerInfo`: the kernel's answer (default `peer_credentials`; tests inject).
    * `trusted_group` (`TrustedGroup`, default none: the socket must be owner-only): plan 19.2. With it, a root-owned
      0660 socket of that gid is accepted (see `fs.check_socket_path`) and the connected peer must then be uid 0.
      `group_reader`, `xattr_lister`, `platform` are test seams of that check.
    """

    def __init__(self, peers, *, owners=None, allow_sticky=False, peer_reader=None, trusted_group=None,
                 group_reader=None, xattr_lister=None, platform=None):
        peers = [p if isinstance(p, TrustedPeer) else TrustedPeer.from_dict(p) for p in (peers or ())]
        if not peers:
            raise ValueError("an endpoint policy needs at least one trusted peer")
        self.peers = tuple(peers)
        self.owners = None if owners is None else frozenset(owners)
        self.allow_sticky = bool(allow_sticky)
        self.peer_reader = peer_reader or peer_credentials
        if isinstance(trusted_group, dict):
            trusted_group = TrustedGroup.from_dict(trusted_group)
        if trusted_group is not None and not isinstance(trusted_group, TrustedGroup):
            raise ValueError("trusted_group is a TrustedGroup: %r" % (trusted_group,))
        self.trusted_group = trusted_group
        self._seams = {"group_reader": group_reader, "xattr_lister": xattr_lister, "platform": platform}

    def group_record(self):
        return None if self.trusted_group is None else self.trusted_group.to_dict()

    def check_socket(self, path):
        """`fs.check_socket_path` under this policy; True when the trusted-group exception was used."""
        g = self.trusted_group
        return fs.check_socket_path(path, owners=self.owners, allow_sticky=self.allow_sticky,
                                    trusted_gid=g and g.gid, tcb_uids=g.uids if g else (), **self._seams)

    def peer_records(self):
        """The allowlist as plain data, sorted: what the ledger records and compares."""
        return sorted((p.to_dict() for p in self.peers), key=lambda d: (d["uid"], d["exe"] or ""))

    def admits(self, peer):
        """(True, None) or (False, why)."""
        uid_ok = [p for p in self.peers if p.uid == peer.uid]
        if not uid_ok:
            return False, "peer_uid_not_allowed"
        for p in uid_ok:
            if p.exe is None:
                return True, None
        if peer.exe is None:
            return False, "peer_unverifiable"           # the entry needs an executable we could not read
        if any(p.exe == peer.exe for p in uid_ok):
            return True, None
        return False, "peer_exe_mismatch"


# ── operation table (plan §6) ───────────────────────────────────────────────────────────
Op = collections.namedtuple("Op", "name method http path mutating timeout cap expect kind")
# timeout: connect | op | boot | caller ; kind: json-object | json-list | none | text | tar | hijack

OPERATIONS = (
    Op("ping", "ping", "GET", "/_ping", False, "connect", CAP_4K, (200,), "text"),
    Op("version", "version", "GET", "/version", False, "connect", CAP_4K, (200,), "json-object"),
    Op("info", "info", "GET", "/info", False, "op", CAP_1M, (200,), "json-object"),
    Op("images.inspect", "image_inspect", "GET", "/images/{id}/json", False, "op", CAP_1M, (200,), "json-object"),
    Op("containers.create", "container_create", "POST", "/containers/create", True, "op", CAP_64K, (201,), "json-object"),
    Op("containers.inspect", "container_inspect", "GET", "/containers/{id}/json", False, "op", CAP_1M, (200,), "json-object"),
    Op("containers.list", "container_list", "GET", "/containers/json", False, "op", CAP_8M, (200,), "json-list"),
    Op("containers.attach", "container_attach", "POST", "/containers/{id}/attach", True, "boot", 0, (101, 200), "hijack"),
    Op("containers.start", "container_start", "POST", "/containers/{id}/start", True, "op", CAP_4K, (204,), "none"),
    Op("containers.wait", "container_wait", "POST", "/containers/{id}/wait", False, "caller", CAP_4K, (200,), "json-object"),
    Op("containers.kill", "container_kill", "POST", "/containers/{id}/kill", True, "op", CAP_4K, (204,), "none"),
    Op("containers.remove", "container_remove", "DELETE", "/containers/{id}", True, "op", CAP_4K, (204,), "none"),
    Op("archive.head", "archive_head", "HEAD", "/containers/{id}/archive", False, "op", CAP_4K, (200,), "none"),
    Op("archive.put", "archive_put", "PUT", "/containers/{id}/archive", True, "op", CAP_4K, (200,), "none"),
    Op("archive.get", "archive_get", "GET", "/containers/{id}/archive", False, "op", ARCHIVE_GET_MAX, (200,), "tar"),
    Op("volumes.create", "volume_create", "POST", "/volumes/create", True, "op", CAP_64K, (201,), "json-object"),
    Op("volumes.inspect", "volume_inspect", "GET", "/volumes/{name}", False, "op", CAP_64K, (200,), "json-object"),
    Op("volumes.remove", "volume_remove", "DELETE", "/volumes/{name}", True, "op", CAP_4K, (204,), "none"),
    Op("system.df", "system_df_volumes", "GET", "/system/df", False, "op", CAP_8M, (200,), "json-object"),
    Op("networks.create", "network_create", "POST", "/networks/create", True, "op", CAP_64K, (201,), "json-object"),
    Op("networks.inspect", "network_inspect", "GET", "/networks/{id}", False, "op", CAP_64K, (200,), "json-object"),
    Op("networks.remove", "network_remove", "DELETE", "/networks/{id}", True, "op", CAP_4K, (204,), "none"),
    Op("networks.list", "network_list", "GET", "/networks", False, "op", CAP_1M, (200,), "json-list"),
)
_BY_NAME = {o.name: o for o in OPERATIONS}


class RequestInfo:
    """What `before_send` and `on_outcome` see; `mutating` is the §6 column."""

    def __init__(self, op, method, path, query, mutating):
        self.op, self.method, self.path, self.query, self.mutating = op, method, path, query, mutating

    def __repr__(self):
        return "RequestInfo(%s %s%s)" % (self.method, self.path, "?" + self.query if self.query else "")


# ── transport ───────────────────────────────────────────────────────────────────────────
class _Sock(socket.socket):
    """A unix socket whose every blocking call is bounded by the call's `Deadline`."""

    deadline = None

    def _arm(self):
        dl = self.deadline
        if dl is None:
            self.settimeout(None)
        else:
            if dl.expired():
                raise socket.timeout("deadline expired")
            self.settimeout(max(dl.remaining(), 0.001))

    def recv_into(self, buffer, nbytes=0, flags=0):
        self._arm()
        return super().recv_into(buffer, nbytes, flags)

    def recv(self, bufsize, flags=0):
        self._arm()
        return super().recv(bufsize, flags)

    def sendall(self, data, flags=0):
        self._arm()
        return super().sendall(data, flags)


def check_socket(path):
    """Refuse anything that is not a socket (symlinks included); no chain check (the caller's
    `fs.check_socket_path` did that)."""
    def bad(reason, msg):
        return WorkerError("fs_unsafe_path", msg, {"reason": reason, "path": path})
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
        raise bad("not_normalized", "docker socket path must be absolute, without NUL")
    if len(path.encode()) > SUN_PATH_MAX:
        raise bad("too_large", "docker socket path longer than sun_path")
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise bad("missing", "no such socket") from None
    except OSError as e:
        raise bad("missing", "cannot stat the socket: %s" % e) from None
    if stat.S_ISLNK(st.st_mode):
        raise bad("symlink", "symlink where a socket is expected")
    if not stat.S_ISSOCK(st.st_mode):
        raise bad("not_socket", "not a socket")


class _StrictResponse(http.client.HTTPResponse):
    """`http.client`'s chunk-size parser is `int(line, 16)`, which tolerates a sign, underscores, `0x`, leading
    whitespace and an empty field's neighbours. A chunk size here is 1-16 ASCII hex digits, optionally followed by
    blanks and one `;extension`, nothing else (plan §19 A4)."""

    def _read_next_chunk_size(self):
        line = self.fp.readline(http.client._MAXLINE + 1)
        if len(line) > http.client._MAXLINE:
            raise http.client.LineTooLong("chunk size")
        m = _CHUNK.match(line)
        if m is None:
            # not a ValueError: `http.client` turns that into IncompleteRead, which would read as a dropped connection
            raise http.client.HTTPException("malformed chunk size")
        return int(m.group(1), 16)


class _Conn(http.client.HTTPConnection):
    response_class = _StrictResponse

    def __init__(self, path, deadline, connect_timeout, policy, owner):
        super().__init__("localhost")
        self._path, self._deadline, self._ct = path, deadline, connect_timeout
        self._policy, self._owner = policy, owner

    def connect(self):
        pol = self._policy
        try:
            group_access = pol.check_socket(self._path)   # ancestors, owner, mode (plan 19.2: or the trusted group)
            check_socket(self._path)
        except WorkerError as e:
            if e.detail.get("reason") == "missing":      # the daemon is down: its socket is gone
                raise DockerConnectError("the docker socket does not exist", detail={"errno": errno.ENOENT}) from None
            raise
        before = _identity(self._path)
        s = _Sock(socket.AF_UNIX, socket.SOCK_STREAM | getattr(socket, "SOCK_CLOEXEC", 0))
        s.set_inheritable(False)
        s.deadline = None
        try:
            s.settimeout(max(min(self._ct, self._deadline.remaining()), 0.001))
            if self._deadline.expired():
                raise socket.timeout("deadline expired")
            s.connect(self._path)
        except (socket.timeout, TimeoutError):
            s.close()
            raise DockerTimeout("connect timed out", reason="connect_timeout", sent=False) from None
        except OSError as e:
            s.close()
            raise DockerConnectError("cannot connect to the docker socket: %s" % e.strerror,
                                     detail={"errno": e.errno}) from None
        try:
            # bound to THIS connection: the path must still be the socket we checked, and the kernel must name
            # a peer the policy lists - both before a single byte (and the `before_send` hook) can follow
            if _identity(self._path) != before or before is None:
                raise DockerEndpointRefused("the socket was replaced while connecting", why="socket_replaced")
            try:
                peer = pol.peer_reader(s)
            except (WorkerError, OSError) as e:
                raise DockerEndpointRefused("the peer of the docker socket cannot be verified: %s" % getattr(e, "message", e),
                                            why="peer_unverifiable") from None
            if not isinstance(peer, PeerInfo):
                raise DockerEndpointRefused("no peer credentials were returned", why="peer_unverifiable")
            ok, why = pol.admits(peer)
            if not ok:
                raise DockerEndpointRefused("the docker socket's peer is not on the trusted-peer list (%s)" % why,
                                            why=why, detail={"peer": peer.to_dict()})
            if group_access and peer.uid != 0:       # plan 19.2: group access is root-equivalent only if root answers
                raise DockerEndpointRefused("a group-accessible socket must be answered by uid 0", why="peer_uid_not_root",
                                            detail={"peer": peer.to_dict()})
        except BaseException:
            s.close()
            raise
        s.deadline = self._deadline
        self._owner.last_peer = peer
        self.sock = s


def _identity(path):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _parse_version(text):
    m = _VER.match(text) if isinstance(text, str) else None
    return (int(m.group(1)), int(m.group(2))) if m else None


_TOKEN = re.compile(rb'"(?:[^"\\]+|\\.)*"|[\[\]{}]')


def _depth_ok(data):
    depth = 0
    for m in _TOKEN.finditer(data):
        t = m.group(0)
        if t in (b"[", b"{"):
            depth += 1
            if depth > MAX_JSON_DEPTH:
                return False
        elif t in (b"]", b"}"):
            depth -= 1
    return True


def _no_dups(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate key %r" % k)
        out[k] = v
    return out


def _no_const(name):
    raise ValueError("non-standard JSON constant %s" % name)


def parse_json(data, want, *, sent=True):
    """Strict JSON: UTF-8, depth <= 64, no NaN/Infinity/duplicate keys, top level `want`."""
    if not _depth_ok(data):
        raise DockerMalformedResponse("JSON nested deeper than %d" % MAX_JSON_DEPTH, reason="json_too_deep", sent=sent)
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_no_dups, parse_constant=_no_const)
    except (ValueError, RecursionError) as e:
        raise DockerMalformedResponse("response is not strict JSON: %s" % str(e)[:100], reason="malformed_json",
                                      sent=sent) from None
    if not isinstance(obj, want):
        raise DockerMalformedResponse("unexpected JSON top level %s" % type(obj).__name__, reason="wrong_shape",
                                      sent=sent)
    return obj


def _declared_length(headers):
    """The declared Content-Length as an int (ASCII digits only) or None when absent. A value that is not is
    `DockerMalformedResponse` (`_check_headers` has refused it already; this never lets a bare ValueError out)."""
    raw = headers.get("Content-Length")
    if raw is None:
        return None
    n = _ascii_int(raw.strip(" \t"))
    if n is None:
        raise DockerMalformedResponse("invalid Content-Length", reason="bad_content_length")
    return n


class _Reply:
    def __init__(self, conn, resp, info, op, sock=None):
        self.conn, self.resp, self.info, self.op, self.sock = conn, resp, info, op, sock
        self.status = resp.status
        self.headers = resp.headers

    def close(self):
        for x in (self.resp, self.conn):
            try:
                x.close()
            except Exception:  # noqa: BLE001
                pass


def _map_io(exc, what, sent=True):
    """Turn a socket/http.client failure into the distinct transport error."""
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return DockerTimeout("timed out %s" % what, reason="read_timeout", sent=sent)
    if isinstance(exc, http.client.IncompleteRead):
        return DockerDisconnected("connection closed before the body was complete (%s)" % what,
                                  reason="incomplete_body", sent=sent)
    if isinstance(exc, (http.client.RemoteDisconnected, ConnectionError, BrokenPipeError)):
        return DockerDisconnected("connection closed %s" % what, reason="disconnected", sent=sent)
    if isinstance(exc, (http.client.HTTPException, ValueError)):
        return DockerMalformedResponse("malformed HTTP %s: %s" % (what, str(exc)[:100]), reason="malformed_http",
                                       sent=sent)
    if isinstance(exc, OSError):
        return DockerDisconnected("I/O error %s: %s" % (what, exc.strerror or exc), reason="io_error", sent=sent)
    return None


class DockerClient:
    def __init__(self, socket_path, *, endpoint=None, clock=None, timeouts=None, before_send=None, on_outcome=None,
                 allow_unfenced=False):
        if not isinstance(endpoint, EndpointPolicy):
            raise WorkerError("unverifiable", "a docker client needs an EndpointPolicy: the endpoint and its peer are "
                              "always verified (plan §19 A1)", {"reason": "no_endpoint_policy"})
        check_socket(socket_path)
        endpoint.check_socket(socket_path)
        self.socket_path = socket_path
        self.endpoint = endpoint
        self.last_peer = None
        self._clock = clock or MonotonicClock()
        self._timeouts = (timeouts or Timeouts()).validate()
        self._before_send = before_send
        self._on_outcome = on_outcome
        self._allow_unfenced = allow_unfenced
        self.daemon = None

    # ── core ──────────────────────────────────────────────────────────────────────────
    def _deadline(self, op, deadline):
        if deadline is not None:
            return deadline
        t = op.timeout
        if t == "caller":
            raise ValueError("%s needs a caller deadline" % op.name)
        secs = {"connect": self._timeouts.connect, "op": self._timeouts.t_op, "boot": self._timeouts.t_boot}[t]
        return Deadline(self._clock, secs)

    def _send(self, opname, path_args=None, *, query=None, body=None, ctype=None, deadline=None, headers=None,
              versioned=True, body_len=None):
        """Connect, run the hook, send, read the status line and headers. Returns the reply
        (body unread) or raises; outcome reporting is the caller's (`_finish`)."""
        op = _BY_NAME[opname]
        if versioned and self.daemon is None:
            raise DockerBackendUnavailable("negotiate() has not run on this client", reason="not_negotiated",
                                           sent=False)
        if op.mutating and self._before_send is None and not self._allow_unfenced:
            raise UnfencedMutation("%s is mutating: a before_send hook (the fence) is required" % op.name)
        dl = self._deadline(op, deadline)
        path = op.path.format(**{k: urllib.parse.quote(v, safe=":") for k, v in (path_args or {}).items()})
        qs = urllib.parse.urlencode(query or {}, quote_via=urllib.parse.quote) if query else ""
        info = RequestInfo(op.name, op.http, path, qs, op.mutating)
        target = ("/v%s%s" % (API_VERSION, path) if versioned else path) + ("?" + qs if qs else "")
        conn = _Conn(self.socket_path, dl, self._timeouts.connect, self.endpoint, self)
        try:
            conn.connect()
            sock = conn.sock
            if self._before_send is not None:
                self._before_send(info)          # T5: journal may_execute, fsynced, before byte 1
            if dl.expired():
                raise DockerTimeout("deadline expired before the request was sent", reason="deadline_before_send",
                                    sent=False)
            hdrs = {"Connection": "close", "Accept": "application/json"}
            hdrs.update(headers or {})
            if ctype:
                hdrs["Content-Type"] = ctype
            if body_len is not None:
                hdrs["Content-Length"] = str(body_len)
            try:
                conn.request(op.http, target, body=body, headers=hdrs)
                resp = conn.getresponse()
            except (DockerTransportError, WorkerError):
                raise
            except Exception as e:  # noqa: BLE001
                m = _map_io(e, "during the request")
                if m is None:
                    raise
                raise m from None
            reply = _Reply(conn, resp, info, op, sock)
            self._check_headers(reply)
            return reply
        except BaseException:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            raise

    @staticmethod
    def _check_headers(reply):
        h = reply.headers
        cls = h.get_all("Content-Length") or []
        if len(cls) > 1 or (cls and _ascii_int(cls[0].strip(" \t")) is None):
            raise DockerMalformedResponse("duplicate or invalid Content-Length", reason="bad_content_length")
        if cls and (h.get("Transfer-Encoding") or "").strip():
            raise DockerMalformedResponse("both Content-Length and Transfer-Encoding", reason="bad_content_length")
        av = h.get("Api-Version")
        if av is not None:
            v = _parse_version(av.strip())
            if v is None or v < _API:
                raise DockerVersionError("daemon answered with API version %r (need >= %s)" % (av, API_VERSION),
                                         reason="version_out_of_range", detail={"api_version": av})

    @staticmethod
    def _read(reply, cap, *, sent=True):
        """The whole body, at most `cap` bytes; more (declared or actual) is refused unread."""
        cl = _declared_length(reply.headers)
        if cl is not None and cl > cap:
            raise DockerResponseTooLarge("response of %s bytes exceeds the %d byte cap" % (cl, cap),
                                         detail={"cap": cap, "declared": cl})
        out, total = [], 0
        try:
            while True:
                chunk = reply.resp.read(min(65536, cap + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                out.append(chunk)
                if total > cap:
                    raise DockerResponseTooLarge("response exceeds the %d byte cap" % cap, detail={"cap": cap})
        except DockerTransportError:
            raise
        except Exception as e:  # noqa: BLE001
            m = _map_io(e, "reading the response body")
            if m is None:
                raise
            raise m from None
        # http.client returns a short read (no error) when a Content-Length body ends early
        if cl is not None and total != cl:
            raise DockerDisconnected("body ended after %d of %s bytes" % (total, cl), reason="incomplete_body",
                                     sent=sent)
        return b"".join(out)

    def _api_error(self, reply):
        """Status outside the expected set: <= 4 KiB of message, never an exception of its own."""
        try:
            raw = reply.resp.read(CAP_4K)
        except Exception:  # noqa: BLE001
            raw = b""
        text = raw.decode("utf-8", "replace")
        parsed = None
        try:
            parsed = json.loads(text)
        except ValueError:
            pass
        msg = parsed.get("message") if isinstance(parsed, dict) and isinstance(parsed.get("message"), str) else text
        return DockerApiError(reply.status, msg[:CAP_4K], parsed if isinstance(parsed, dict) else None,
                              reply.op.name)

    def _call(self, opname, path_args=None, *, query=None, body=None, ctype=None, deadline=None,
              versioned=True, shape=None, body_len=None, headers_out=None):
        """One complete request/response; returns the parsed body (object/list/text/None)."""
        op = _BY_NAME[opname]
        reply = None
        outcome, exc = "unknown", None
        info = None
        try:
            reply = self._send(opname, path_args, query=query, body=body, ctype=ctype, deadline=deadline,
                               versioned=versioned, body_len=body_len)
            info = reply.info
            if reply.status not in op.expect:
                raise self._api_error(reply)
            if headers_out is not None:
                headers_out.update({k.lower(): v for k, v in reply.headers.items()})
            if op.kind == "json-object" or op.kind == "json-list":
                ct = (reply.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ct != "application/json":
                    raise DockerMalformedResponse("unexpected Content-Type %r" % ct, reason="wrong_content_type")
                data = self._read(reply, op.cap)
                result = parse_json(data, dict if op.kind == "json-object" else list)
                if shape is not None:
                    shape(result)
            elif op.kind == "text":
                result = self._read(reply, op.cap)
            else:
                data = self._read(reply, op.cap)
                if data:
                    raise DockerMalformedResponse("unexpected body on a bodiless response", reason="unexpected_body")
                result = None
            outcome = "ok"
            return result
        except DockerApiError as e:
            outcome, exc = "error", e
            raise
        except BaseException as e:
            exc = e
            if isinstance(e, DockerTransportError):
                outcome = "unknown"
            raise
        finally:
            if reply is not None:
                reply.close()
            if self._on_outcome is not None:
                self._on_outcome(info or RequestInfo(op.name, op.http, op.path, "", op.mutating), outcome, exc)

    # ── negotiation (plan §6) ─────────────────────────────────────────────────────────
    def ping(self, *, deadline=None):
        try:
            body = self._call("ping", deadline=deadline, versioned=False)
        except (DockerApiError, DockerTransportError) as e:
            raise self._unavailable("ping", e) from None
        if body != b"OK":
            raise DockerBackendUnavailable("/_ping did not answer OK", reason="ping_failed")
        return True

    def version(self, *, deadline=None):
        try:
            return self._call("version", deadline=deadline, versioned=False)
        except (DockerApiError, DockerTransportError) as e:
            raise self._unavailable("version", e) from None

    @staticmethod
    def _unavailable(what, e):
        if isinstance(e, DockerVersionError):
            return e
        reason = getattr(e, "reason", "http_status")
        cause = getattr(e, "detail", None) or {}
        return DockerBackendUnavailable("%s failed: %s" % (what, e), reason="%s_failed" % what,
                                        sent=getattr(e, "sent", True),
                                        detail={"cause_reason": reason, "cause_code": getattr(e, "code", None),
                                                "status": getattr(e, "status", None),
                                                "errno": cause.get("errno"), "why": cause.get("why")})

    def negotiate(self, *, deadline=None, probe_network_name=None):
        """`GET /_ping`, `GET /version`: require ApiVersion >= 1.43 and MinAPIVersion <= 1.43;
        requests then use the pinned `/v1.43/` prefix. Failure: `backend_unavailable`.

        `probe_network_name` additionally runs the start-up probe of plan §6 (a duplicate network
        name must answer 409): it creates, and removes, two networks with that name, so it is a
        mutation: the hook journals it like any other. Without it nothing is mutated."""
        self.ping(deadline=deadline)
        v = self.version(deadline=deadline)
        api, mn = _parse_version(v.get("ApiVersion")), _parse_version(v.get("MinAPIVersion"))
        if api is None or mn is None:
            raise DockerVersionError("daemon version document has no usable ApiVersion/MinAPIVersion",
                                     reason="version_unparsable", sent=True,
                                     detail={"api": v.get("ApiVersion"), "min": v.get("MinAPIVersion")})
        if api < _API or mn > _API:
            raise DockerVersionError("daemon API %d.%d (min %d.%d) does not cover %s" % (api + mn + (API_VERSION,)),
                                     reason="version_out_of_range", sent=True,
                                     detail={"api": v.get("ApiVersion"), "min": v.get("MinAPIVersion")})
        self.daemon = {"ApiVersion": v["ApiVersion"], "MinAPIVersion": v["MinAPIVersion"],
                       "Version": v.get("Version")}
        if probe_network_name is not None:
            self._probe_unique_network_names(probe_network_name)
        return dict(self.daemon)

    def _probe_unique_network_names(self, name):
        made = []
        try:
            made.append(self.network_create({"Name": name, "Internal": True})["Id"])
            try:
                second = self.network_create({"Name": name, "Internal": True})["Id"]
            except DockerApiError as e:
                if e.status == 409:
                    return
                raise DockerBackendUnavailable("duplicate network probe answered %s, not 409" % e.status,
                                               reason="probe_failed", detail={"status": e.status}) from None
            made.append(second)
            raise DockerBackendUnavailable("the daemon allows duplicate network names (no 409)",
                                           reason="duplicate_network_names_allowed")
        finally:
            for nid in made:
                try:
                    self.network_remove(nid)
                except (DockerApiError, DockerTransportError):
                    pass          # the probe object is labelled by name; doctor/census reports a leftover

    # ── reads ─────────────────────────────────────────────────────────────────────────
    def info(self, *, deadline=None):
        return self._call("info", deadline=deadline, shape=_need("ID", str))

    def image_inspect(self, image_id, *, deadline=None):
        return self._call("images.inspect", {"id": _image_ref(image_id)}, deadline=deadline,
                          shape=_need("Id", str))


def _need(key, typ):
    def check(obj):
        if not isinstance(obj.get(key), typ) or (typ is str and not obj[key]):
            raise DockerMalformedResponse("response lacks a valid %r" % key, reason="wrong_shape")
    return check


def _image_ref(value):
    if not isinstance(value, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise ValueError("images are addressed by 'sha256:<Id>' only: %r" % (value,))
    return value


# ── containers ──────────────────────────────────────────────────────────────────────────
def _cid(value, what="container id"):
    if not isinstance(value, str) or not _ID.match(value):
        raise ValueError("%s must be the full 64-hex id (never a name or prefix): %r" % (what, value))
    return value


def _name(value, what="name"):
    if not isinstance(value, str) or not _NAME.match(value):
        raise ValueError("invalid %s: %r" % (what, value))
    return value


def _filters(filters):
    if filters is None:
        return None
    if not isinstance(filters, dict) or not all(
            isinstance(k, str) and isinstance(v, (list, tuple)) and all(isinstance(x, str) for x in v)
            for k, v in filters.items()):
        raise ValueError("filters must be {str: [str]}")
    return json.dumps({k: list(v) for k, v in filters.items()}, separators=(",", ":"))


def _json_body(obj, limit=256 * KiB):
    data = json.dumps(obj, separators=(",", ":")).encode()
    if len(data) > limit:
        raise ValueError("request body of %d bytes exceeds %d" % (len(data), limit))
    return data


def _apath(path):
    if (not isinstance(path, str) or not path.startswith("/") or "\0" in path or len(path) > 4096
            or path == "/" or any(p in ("", ".", "..") for p in path[1:].split("/"))):
        raise ValueError("archive path must be the exact absolute mount point, normalized: %r" % (path,))
    return path


def _id_shape(obj):
    if not isinstance(obj.get("Id"), str) or not _ID.match(obj["Id"]):
        raise DockerMalformedResponse("response lacks a valid 64-hex 'Id'", reason="wrong_shape")


def _list_of_objects(key):
    def check(lst):
        for x in lst:
            if not isinstance(x, dict) or (key and not isinstance(x.get(key), str)):
                raise DockerMalformedResponse("list item is not an object with %r" % key, reason="wrong_shape")
    return check


def _status_code_shape(obj):
    if isinstance(obj.get("StatusCode"), bool) or not isinstance(obj.get("StatusCode"), int):
        raise DockerMalformedResponse("wait reply lacks an integer StatusCode", reason="wrong_shape")


def _container_methods():
    def container_create(self, name, config, *, deadline=None):
        _name(name, "container name")
        if not isinstance(config, dict) or not isinstance(config.get("Image"), str):
            raise ValueError("container config needs an Image")
        _image_ref(config["Image"])
        return self._call("containers.create", query={"name": name}, body=_json_body(config),
                          ctype="application/json", deadline=deadline, shape=_id_shape)

    def container_inspect(self, cid, *, deadline=None):
        return self._call("containers.inspect", {"id": _cid(cid)}, deadline=deadline, shape=_need("Id", str))

    def container_list(self, *, all=True, filters=None, deadline=None):
        q = {"all": "1" if all else "0"}
        f = _filters(filters)
        if f is not None:
            q["filters"] = f
        return self._call("containers.list", query=q, deadline=deadline, shape=_list_of_objects("Id"))

    def container_start(self, cid, *, deadline=None):
        return self._call("containers.start", {"id": _cid(cid)}, deadline=deadline)

    def container_wait(self, cid, deadline=None):
        if deadline is None:
            raise ValueError("container_wait needs a caller deadline")
        return self._call("containers.wait", {"id": _cid(cid)}, query={"condition": "not-running"},
                          deadline=deadline, shape=_status_code_shape)

    def container_kill(self, cid, signal="SIGKILL", *, deadline=None):
        if not isinstance(signal, str) or not _SIGNAL.match(signal):
            raise ValueError("invalid signal %r" % (signal,))
        return self._call("containers.kill", {"id": _cid(cid)}, query={"signal": signal}, deadline=deadline)

    def container_remove(self, cid, *, deadline=None):
        return self._call("containers.remove", {"id": _cid(cid)}, query={"force": "1", "v": "1"},
                          deadline=deadline)

    return (container_create, container_inspect, container_list, container_start, container_wait,
            container_kill, container_remove)


for _fn in _container_methods():
    setattr(DockerClient, _fn.__name__, _fn)


# ── volumes, df, networks ───────────────────────────────────────────────────────────────
def _volume_create(self, spec, *, deadline=None):
    if not isinstance(spec, dict):
        raise ValueError("volume spec must be an object")
    _name(spec.get("Name"), "volume name")
    return self._call("volumes.create", body=_json_body(spec), ctype="application/json", deadline=deadline,
                      shape=_need("Name", str))


def _volume_inspect(self, name, *, deadline=None):
    return self._call("volumes.inspect", {"name": _name(name, "volume name")}, deadline=deadline,
                      shape=_need("Name", str))


def _volume_remove(self, name, *, deadline=None):
    return self._call("volumes.remove", {"name": _name(name, "volume name")}, deadline=deadline)


def _system_df_volumes(self, *, deadline=None):
    return self._call("system.df", query={"type": "volume"}, deadline=deadline)


def _network_create(self, spec, *, deadline=None):
    if not isinstance(spec, dict):
        raise ValueError("network spec must be an object")
    _name(spec.get("Name"), "network name")
    return self._call("networks.create", body=_json_body(spec), ctype="application/json", deadline=deadline,
                      shape=_id_shape)


def _network_inspect(self, nid, *, deadline=None):
    return self._call("networks.inspect", {"id": _cid(nid, "network id")}, deadline=deadline,
                      shape=_need("Id", str))


def _network_remove(self, nid, *, deadline=None):
    return self._call("networks.remove", {"id": _cid(nid, "network id")}, deadline=deadline)


def _network_list(self, *, filters=None, deadline=None):
    q = {}
    f = _filters(filters)
    if f is not None:
        q["filters"] = f
    return self._call("networks.list", query=q, deadline=deadline, shape=_list_of_objects("Id"))


for _fn, _nm in ((_volume_create, "volume_create"), (_volume_inspect, "volume_inspect"),
                 (_volume_remove, "volume_remove"), (_system_df_volumes, "system_df_volumes"),
                 (_network_create, "network_create"), (_network_inspect, "network_inspect"),
                 (_network_remove, "network_remove"), (_network_list, "network_list")):
    _fn.__name__ = _nm
    setattr(DockerClient, _nm, _fn)


# ── archive: raw tar streams (the tar policy is T10's) ──────────────────────────────────
_STAT_HEADER = "X-Docker-Container-Path-Stat"


def _parse_stat(headers):
    raw = headers.get(_STAT_HEADER)
    bad = lambda why: DockerMalformedResponse("archive path-stat header %s" % why, reason="missing_stat")  # noqa: E731
    if raw is None or len(raw) > 8 * KiB:
        raise bad("missing or oversized")
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise bad("is not base64") from None
    if len(data) > CAP_4K:
        raise bad("exceeds 4 KiB")
    try:
        obj = parse_json(data, dict)
    except DockerMalformedResponse:
        raise bad("is not a strict JSON object") from None
    if (not isinstance(obj.get("name"), str) or isinstance(obj.get("size"), bool)
            or not isinstance(obj.get("size"), int) or isinstance(obj.get("mode"), bool)
            or not isinstance(obj.get("mode"), int) or not isinstance(obj.get("linkTarget", ""), str)):
        raise bad("lacks name/size/mode/linkTarget")
    obj.setdefault("linkTarget", "")
    return obj


class _Body:
    """A bounded request body from a file-like: exactly `length` bytes or a transport error."""

    def __init__(self, src, length):
        self._src, self._left = src, length

    def read(self, n=-1):
        if self._left <= 0:
            return b""
        n = self._left if n is None or n < 0 else min(n, self._left)
        chunk = self._src.read(n)
        if not chunk:
            raise DockerTransportError("the request body source ended %d bytes short" % self._left,
                                       reason="body_source_short")
        self._left -= len(chunk)
        return chunk


class ArchiveStream:
    """The tar stream of `GET .../archive`: a file-like (`read`), bounded by `max_bytes`."""

    def __init__(self, reply, stat, max_bytes, declared):
        self._reply, self.stat, self._max, self._declared = reply, stat, max_bytes, declared
        self.bytes_read = 0

    def read(self, n=-1):
        if self._reply is None:
            return b""
        room = self._max + 1 - self.bytes_read
        want = room if n is None or n < 0 else min(n, room)
        out = []
        try:
            while want > 0:
                chunk = self._reply.resp.read(min(65536, want))
                if not chunk:
                    break
                out.append(chunk)
                want -= len(chunk)
                self.bytes_read += len(chunk)
                if n is not None and 0 <= n and sum(map(len, out)) >= n:
                    break
        except Exception as e:  # noqa: BLE001
            m = _map_io(e, "reading the archive stream")
            if m is None:
                raise
            raise m from None
        data = b"".join(out)
        if self.bytes_read > self._max:
            raise DockerResponseTooLarge("archive exceeds the %d byte cap" % self._max, detail={"cap": self._max})
        if not data and self._declared is not None and self.bytes_read != self._declared:
            raise DockerDisconnected("archive ended after %d of %d bytes" % (self.bytes_read, self._declared),
                                     reason="incomplete_body")
        return data

    def iter_chunks(self, size=65536):
        while True:
            chunk = self.read(size)
            if not chunk:
                return
            yield chunk

    def close(self):
        if self._reply is not None:
            self._reply.close()
            self._reply = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _report(client, info, outcome, exc):
    if client._on_outcome is not None:
        client._on_outcome(info, outcome, exc)


def _archive_head(self, cid, path, *, deadline=None):
    ho = {}
    self._call("archive.head", {"id": _cid(cid)}, query={"path": _apath(path)}, deadline=deadline, headers_out=ho)
    return _parse_stat(_Hdr(ho))


class _Hdr:
    def __init__(self, d):
        self._d = d

    def get(self, name):
        return self._d.get(name.lower())


def _archive_put(self, cid, path, body, *, length=None, max_bytes=ARCHIVE_PUT_MAX, deadline=None):
    _cid(cid)
    _apath(path)
    if isinstance(body, (bytes, bytearray)):
        length = len(body)
        body = bytes(body)
    elif length is None or not hasattr(body, "read"):
        raise ValueError("a file-like tar body needs its length")
    else:
        body = _Body(body, length)
    if max_bytes > ARCHIVE_PUT_MAX or length > max_bytes:
        raise ValueError("tar of %d bytes exceeds the %d byte limit" % (length, min(max_bytes, ARCHIVE_PUT_MAX)))
    return self._call("archive.put", {"id": cid}, query={"path": path}, body=body, ctype="application/x-tar",
                      body_len=length, deadline=deadline)


def _archive_get(self, cid, path, *, max_bytes, deadline=None):
    _cid(cid)
    _apath(path)
    if not isinstance(max_bytes, int) or max_bytes <= 0 or max_bytes > ARCHIVE_GET_MAX:
        raise ValueError("max_bytes must be in 1..%d" % ARCHIVE_GET_MAX)
    reply, outcome, exc = None, "unknown", None
    try:
        reply = self._send("archive.get", {"id": cid}, query={"path": path}, deadline=deadline)
        if reply.status not in reply.op.expect:
            raise self._api_error(reply)
        ct = (reply.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ct not in ("application/x-tar", "application/octet-stream"):
            raise DockerMalformedResponse("archive reply is not a tar stream (%r)" % ct, reason="wrong_content_type")
        stat_ = _parse_stat(reply.headers)
        declared = _declared_length(reply.headers)
        if declared is not None and declared > max_bytes:
            raise DockerResponseTooLarge("archive of %d bytes exceeds the %d byte cap" % (declared, max_bytes),
                                         detail={"cap": max_bytes, "declared": declared})
        outcome = "ok"
        stream = ArchiveStream(reply, stat_, max_bytes, declared)
        reply = None
        return stream
    except DockerApiError as e:
        outcome, exc = "error", e
        raise
    except BaseException as e:
        exc = e
        raise
    finally:
        if reply is not None:
            reply.close()
        info = reply.info if reply is not None else RequestInfo("archive.get", "GET", "/containers/{id}/archive", "",
                                                                False)
        _report(self, info, outcome, exc)


# ── hijacked attach (bootstrap transport primitives; the fence/hold is T5) ──────────────
_STREAMS = {0: "stdin", 1: "stdout", 2: "stderr"}


class AttachSession:
    """The hijacked connection of `POST .../attach`. Write side: `write` (cumulative cap 64 KiB)
    and `close_stdin` (`shutdown(SHUT_WR)`). Read side: multiplexed frames (`read_frame`,
    `iter_frames`) or raw bytes for a tty container (`read_raw`), capped at `max_output`.
    `write_deadline` defaults to the call's (T_boot) deadline; `read_deadline` defaults to None:
    reads are unbounded in time, capped in bytes (plan §6). No credential byte is ever sent
    after the caller's hold: that discipline is the fence's (T5)."""

    def __init__(self, reply, tty, max_output, write_deadline):
        self._reply, self._sock, self._fp = reply, reply.sock, reply.resp.fp
        self.tty, self.max_output = tty, max_output
        self.write_deadline, self.read_deadline = write_deadline, None
        self.bytes_read = 0
        self.stdin_written = 0
        self._stdin_closed = False

    def _io(self, deadline, fn, what, sent=True):
        self._sock.deadline = deadline
        try:
            return fn()
        except DockerTransportError:
            raise
        except Exception as e:  # noqa: BLE001
            m = _map_io(e, what, sent)
            if m is None:
                raise
            raise m from None

    def write(self, data):
        if self._stdin_closed:
            raise ValueError("stdin is closed")
        if self.stdin_written + len(data) > ATTACH_STDIN_MAX:
            raise ValueError("stdin is capped at %d bytes in total" % ATTACH_STDIN_MAX)
        if self.write_deadline is not None and self.write_deadline.expired():
            raise DockerTimeout("write deadline expired", reason="write_deadline", sent=False)
        self._io(self.write_deadline, lambda: self._sock.sendall(data), "writing stdin")
        self.stdin_written += len(data)

    def close_stdin(self):
        if not self._stdin_closed:
            self._stdin_closed = True
            try:
                self._sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    def _read_exact(self, n):
        return self._io(self.read_deadline, lambda: self._fp.read(n), "reading the attach stream")

    def _count(self, n):
        self.bytes_read += n
        if self.bytes_read > self.max_output:
            raise DockerResponseTooLarge("attach output exceeds %d bytes" % self.max_output,
                                         reason="output_too_large", detail={"cap": self.max_output})

    def read_frame(self):
        """(stream name, payload) or None at a clean end of stream."""
        if self.tty:
            raise ValueError("a tty session has no frames: use read_raw")
        head = self._read_exact(8)
        if not head:
            return None
        if len(head) < 8:
            raise DockerMalformedResponse("stream ended inside a frame header", reason="truncated_frame")
        kind, pad, size = head[0], head[1:4], struct.unpack(">I", head[4:8])[0]
        if kind not in _STREAMS or pad != b"\0\0\0":
            raise DockerMalformedResponse("bad frame header %r" % head, reason="bad_frame")
        if size > ATTACH_FRAME_MAX:
            raise DockerMalformedResponse("frame of %d bytes exceeds %d" % (size, ATTACH_FRAME_MAX),
                                          reason="frame_too_large")
        self._count(size)
        payload = self._read_exact(size) if size else b""
        if len(payload) < size:
            raise DockerMalformedResponse("stream ended inside a frame payload", reason="truncated_frame")
        return _STREAMS[kind], payload

    def iter_frames(self):
        while True:
            fr = self.read_frame()
            if fr is None:
                return
            yield fr

    def read_raw(self, n):
        data = self._io(self.read_deadline, lambda: self._fp.read1(n), "reading the attach stream")
        self._count(len(data))
        return data

    def close(self):
        if self._reply is not None:
            # A reader thread blocked in recv holds the buffered reader's lock: closing the file object first would wait for it for as long as
            # the worker lives (real daemon, T14: a controller that gave up on an unverified termination never exited). Shutting the socket
            # down wakes the reader with EOF; then the objects are closed.
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except (OSError, AttributeError):
                pass
            self._reply.close()
            self._reply = None


def _container_attach(self, cid, *, stdin=True, stdout=True, stderr=True, tty=False,
                      max_output=ATTACH_OUTPUT_MAX, deadline=None):
    _cid(cid)
    dl = self._deadline(_BY_NAME["containers.attach"], deadline)
    q = {"stream": "1", "stdin": "1" if stdin else "0", "stdout": "1" if stdout else "0",
         "stderr": "1" if stderr else "0"}
    reply, outcome, exc = None, "unknown", None
    try:
        reply = self._send("containers.attach", {"id": cid}, query=q, deadline=dl,
                           headers={"Connection": "Upgrade", "Upgrade": "tcp"})
        if reply.status not in reply.op.expect:
            raise self._api_error(reply)
        ct = (reply.headers.get("Content-Type") or "").lower()
        if reply.status == 200 and not ct.startswith("application/vnd.docker."):
            raise DockerMalformedResponse("attach reply is not a stream (%r)" % ct, reason="wrong_content_type")
        outcome = "ok"
        session = AttachSession(reply, tty, max_output, dl)
        info, reply = reply.info, None
        _report(self, info, outcome, None)
        return session
    except DockerApiError as e:
        outcome, exc = "error", e
        raise
    except BaseException as e:
        exc = e
        raise
    finally:
        if reply is not None:
            info = reply.info
            reply.close()
            _report(self, info, outcome, exc)


for _fn in (_archive_head, _archive_put, _archive_get, _container_attach):
    _fn.__name__ = _fn.__name__.lstrip("_")
    setattr(DockerClient, _fn.__name__, _fn)
