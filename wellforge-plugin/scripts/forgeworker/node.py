"""The node: identity layers, `node.json`, the binding check, the trusted invocation boundary and the real
data-root evidence reader (WF-008 T3; plan §8.9, §5.1, §8.5). Standard library only.

**`node.json`** (protected state dir, owner-only, `fs`-checked) is the ONLY source of the §3 profile
(`trusted_development` | `autonomous_isolated`), of `service_uid` and `operator_uid`, of the recorded identity layers and of
the absolute interpreter/git paths of the protected installation. Layers:

| layer | macOS | Linux |
|---|---|---|
| state file | (dev, ino, birthtime) of `node.json` | (dev, ino) |
| physical host | `gethostuuid(2)` = IOPlatformUUID (verified equal to `ioreg` on Apple Silicon, macOS 26.3) | root-owned copy of DMI `product_uuid` (`/etc/wellforge/product_uuid`, written by WF-008B); absent -> `unverifiable` |
| OS installation | `getattrlist(/, ATTR_VOL_UUID)` = the APFS volume UUID (verified equal to `diskutil info /`) | `/etc/machine-id` (copyable, stated) |
| boot session | `kern.bootsessionuuid` only; `kern.boottime` is diagnostic (§19 B1) | `boot_id` |
| VM (Lima) | (dev, ino) of the instance disk | n/a |

None is read by executing a program (no `ioreg`, `diskutil`, `sysctl` binary): the macOS values come from libc
through `ctypes` on the already-loaded libc. The boot session is NOT a binding layer: its change is a barrier (§8.7 a), never
a mismatch, and nothing here compares `boot_time`.

The state-file layer is stamped on the very file that becomes `node.json` (a temp file's `fstat` before it is written and
renamed: rename keeps the inode), so a copy by any tool (new inode), or a replacement under the same name, is
`node_identity_mismatch`. Rewrites by the control plane itself (`register_runtime`, reprovisioning) re-stamp it. The
**binding digest** names node uuid + physical host + OS installation + VM disk, not the state file (which a legitimate
rewrite changes) and never the boot data.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import time
import uuid

from . import fs
from . import support as _support
from .errors import WorkerError

PROFILES = ("trusted_development", "autonomous_isolated")
NODE_FILE = "node.json"
VERSION = 1
MAX_NODE_JSON = 64 * 1024
LINUX_HOST_UUID_FILE = "/etc/wellforge/product_uuid"
LINUX_MACHINE_ID_FILE = "/etc/machine-id"
LOGIND_SESSIONS = "/run/systemd/sessions"
ADMIN_GROUPS = ("admin", "wheel", "sudo")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


def _unverifiable(message, **detail):
    return WorkerError("unverifiable", message, detail)


def _bad(message, **detail):
    detail["reason"] = "bad_record"
    return WorkerError("node_identity_mismatch", message, detail)


# ── layer readers ────────────────────────────────────────────────────────────────────────

_LIBC = []


def _libc():
    """The already-loaded libc (`dlopen(NULL)`): no file named by anything else is ever loaded."""
    if not _LIBC:
        import ctypes
        _LIBC.append(ctypes.CDLL(None, use_errno=True))
    return _LIBC[0]


class DarwinLayers:
    platform = "darwin"

    def __init__(self, procid_reader=None):
        from . import procid
        self._proc = procid_reader or procid.DarwinReader()

    def physical_host(self):
        import ctypes
        import struct
        libc = _libc()
        out = (ctypes.c_ubyte * 16)()
        wait = ctypes.create_string_buffer(16)
        struct.pack_into("@qq", wait, 0, 5, 0)
        if libc.gethostuuid(out, wait) != 0:
            raise _unverifiable("gethostuuid failed (errno %d)" % ctypes.get_errno())
        return str(uuid.UUID(bytes=bytes(out))).upper()

    def os_install(self):
        import ctypes
        import struct

        class AttrList(ctypes.Structure):
            _fields_ = [("bitmapcount", ctypes.c_ushort), ("reserved", ctypes.c_ushort), ("commonattr", ctypes.c_uint32),
                        ("volattr", ctypes.c_uint32), ("dirattr", ctypes.c_uint32), ("fileattr", ctypes.c_uint32),
                        ("forkattr", ctypes.c_uint32)]
        libc = _libc()
        libc.getattrlist.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong]
        al = AttrList(5, 0, 0, 0x80000000 | 0x00040000, 0, 0, 0)      # ATTR_VOL_INFO | ATTR_VOL_UUID
        buf = ctypes.create_string_buffer(64)
        if libc.getattrlist(b"/", ctypes.byref(al), buf, 64, 0) != 0:
            raise _unverifiable("getattrlist(/, ATTR_VOL_UUID) failed (errno %d)" % ctypes.get_errno())
        if struct.unpack_from("@I", buf, 0)[0] != 20:
            raise _unverifiable("unexpected getattrlist reply length")
        return str(uuid.UUID(bytes=buf.raw[4:20])).upper()

    def boot_session(self):
        return self._proc.boot_session()

    def boot_time(self):
        return self._proc.boot_time()


def _read_trusted(path, owners, allow_sticky, max_bytes=256):
    """A root-or-service-owned, not group/other-writable regular file (readable by others: a DMI copy and
    `/etc/machine-id` are 0644 root files), reached through a checked parent chain. Absent -> `unverifiable`."""
    parent, name = os.path.split(path)
    try:
        dfd = fs.open_dir_chain(parent, owners=owners, allow_sticky=allow_sticky)
    except WorkerError as e:
        if e.detail.get("reason") == "missing":
            raise _unverifiable("%s does not exist" % path, path=path) from None
        raise
    try:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)
        except FileNotFoundError:
            raise _unverifiable("%s does not exist" % path, path=path) from None
        except OSError as e:
            raise WorkerError("fs_unsafe_path", "cannot open %s: %s" % (path, e), {"reason": "symlink", "path": path}) from None
        try:
            st = os.fstat(fd)
            own = frozenset((0, os.geteuid())) if owners is None else frozenset(owners)
            if not stat.S_ISREG(st.st_mode) or st.st_uid not in own or st.st_mode & 0o022:
                raise WorkerError("fs_unsafe_path", "%s is not a root/service-owned, non-writable regular file" % path,
                                  {"reason": "mode", "path": path})
            data = os.read(fd, max_bytes + 1)
        finally:
            os.close(fd)
    finally:
        os.close(dfd)
    text = data[:max_bytes].decode("ascii", "replace").strip()
    if len(data) > max_bytes or not text:
        raise _unverifiable("%s is empty or oversized" % path, path=path)
    return text


class LinuxLayers:
    platform = "linux"

    def __init__(self, proc="/proc", host_uuid_file=LINUX_HOST_UUID_FILE, machine_id_file=LINUX_MACHINE_ID_FILE, owners=None,
                 allow_sticky=False):
        self.proc, self.host_uuid_file, self.machine_id_file = proc, host_uuid_file, machine_id_file
        self.owners, self.allow_sticky = owners, allow_sticky

    def physical_host(self):
        return _read_trusted(self.host_uuid_file, self.owners, self.allow_sticky)

    def os_install(self):
        return _read_trusted(self.machine_id_file, self.owners, self.allow_sticky)

    def boot_session(self):
        from . import procid
        return procid.LinuxReader(self.proc).boot_session()

    def boot_time(self):
        return None


class UnverifiableLayers:
    def __init__(self, platform=None):
        self.platform = platform

    def _no(self):
        raise _unverifiable("node identity layers are not implemented for platform %r" % (self.platform,))

    physical_host = os_install = boot_session = _no

    def boot_time(self):
        return None


def default_layers(platform=None):
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        return DarwinLayers()
    if platform.startswith("linux"):
        return LinuxLayers()
    return UnverifiableLayers(platform)


def file_identity(path):
    """(dev, ino, birthtime) of what `path` names, without following a final symlink. `birthtime` is the macOS
    `st_birthtime` rendered with `repr` (exact round trip), else None."""
    st = os.lstat(path)
    return _stat_identity(st)


def _stat_identity(st):
    bt = getattr(st, "st_birthtime", None) if sys.platform == "darwin" else None
    return {"dev": st.st_dev, "ino": st.st_ino, "birthtime": repr(bt) if bt is not None else None}


def identity_reader(path):
    """The data-root evidence reader T6 injects (`Runtime.register(data_root_reader=...)`): a callable returning a
    non-empty string that changes when the path names another file system object - a restored, cloned-by-copy or
    recreated data root, a replaced Lima instance disk. It is `<kind>:<dev>:<ino>[:<birthtime>]` of the object itself (a
    symlink, a relative path, a missing path cannot be read: `unverifiable`). A faithful block-level clone keeps all of
    it and is not distinguishable (plan §8.9, stated)."""
    def read():
        if not isinstance(path, str) or not path.startswith("/") or "\0" in path or \
                any(p in ("", ".", "..") for p in path[1:].split("/")) and path != "/":
            raise _unverifiable("data-root path must be absolute and normalized", path=path)
        try:
            st = os.lstat(path)
        except OSError as e:
            raise _unverifiable("data root %s cannot be read: %s" % (path, e), path=path) from None
        if stat.S_ISLNK(st.st_mode):
            raise _unverifiable("data root %s is a symlink" % path, path=path)
        ident = _stat_identity(st)
        kind = "dir" if stat.S_ISDIR(st.st_mode) else "file" if stat.S_ISREG(st.st_mode) else "other"
        return ":".join(str(x) for x in (kind, ident["dev"], ident["ino"], ident["birthtime"]) if x is not None)
    return read


# ── the record ───────────────────────────────────────────────────────────────────────────

def binding_digest(record):
    """SHA-256 over what an attempt is bound to: node uuid, physical host, OS installation, VM disk identity. Not the
    state file (a legitimate rewrite changes it) and never the boot session or boot time."""
    lay = record["layers"]
    vm = lay.get("vm")
    blob = {"node_uuid": record["node_uuid"], "physical_host": lay["physical_host"], "os_install": lay["os_install"],
            "vm": None if not vm else {"dev": vm["dev"], "ino": vm["ino"]}}
    return hashlib.sha256(json.dumps(blob, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _uid(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _abs(v):
    return isinstance(v, str) and v.startswith("/") and "\0" not in v


def validate(rec):
    """The record's shape; anything else is `node_identity_mismatch/bad_record`."""
    if not isinstance(rec, dict) or rec.get("version") != VERSION:
        raise _bad("not a version-%d node record" % VERSION)
    if not (isinstance(rec.get("node_uuid"), str) and _UUID.match(rec["node_uuid"])):
        raise _bad("node_uuid is not a UUID")
    if rec.get("profile") not in PROFILES:
        raise _bad("unknown profile %r" % (rec.get("profile"),))
    if not _uid(rec.get("service_uid")):
        raise _bad("service_uid must be a non-negative integer")
    op = rec.get("operator_uid")
    if not (op is None or _uid(op)) or (rec["profile"] == "autonomous_isolated" and op is None):
        raise _bad("operator_uid must be an integer (required on autonomous nodes)")
    lay = rec.get("layers")
    if not isinstance(lay, dict) or not isinstance(lay.get("state_file"), dict) \
            or not all(isinstance(lay.get(k), str) and lay[k] for k in ("physical_host", "os_install")):
        raise _bad("layers are incomplete")
    sf = lay["state_file"]
    if not (isinstance(sf.get("dev"), int) and isinstance(sf.get("ino"), int)):
        raise _bad("state_file identity is incomplete")
    vm = lay.get("vm")
    if vm is not None and not (isinstance(vm, dict) and _abs(vm.get("path")) and isinstance(vm.get("dev"), int)
                               and isinstance(vm.get("ino"), int)):
        raise _bad("vm layer is malformed")
    if not _abs(rec.get("interpreter")):
        raise _bad("interpreter must be an absolute path")
    for k in ("git", "git_exec_path"):
        if rec.get(k) is not None and not _abs(rec[k]):
            raise _bad("%s must be an absolute path or null" % k)
    rts = rec.get("runtimes")
    if not isinstance(rts, list) or not all(isinstance(r, dict) and isinstance(r.get("runtime_id"), str) for r in rts):
        raise _bad("runtimes must be a list of records")
    prev = rec.get("previous_node_uuids")
    if not isinstance(prev, list) or not all(isinstance(p, str) for p in prev):
        raise _bad("previous_node_uuids must be a list")
    return rec


class Node:
    """A loaded `node.json`: the record plus the path it was read from."""

    def __init__(self, state_dir, record, owners=None, allow_sticky=False):
        self.state_dir, self.record = state_dir, record
        self._owners, self._allow_sticky = owners, allow_sticky

    path = property(lambda self: os.path.join(self.state_dir, NODE_FILE))
    uuid = property(lambda self: self.record["node_uuid"])
    profile = property(lambda self: self.record["profile"])
    service_uid = property(lambda self: self.record["service_uid"])
    operator_uid = property(lambda self: self.record["operator_uid"])
    interpreter = property(lambda self: self.record["interpreter"])
    git = property(lambda self: self.record.get("git"))
    git_exec_path = property(lambda self: self.record.get("git_exec_path"))

    def binding_digest(self):
        return binding_digest(self.record)

    def check_binding(self, reader=None):
        """Node UUID's file, state-file identity, physical host, OS installation (and VM disk) must be what `node.json`
        recorded (§8.9): `node_identity_mismatch` naming the layer; a layer that cannot be read is `unverifiable`. A
        boot-session change is not a mismatch. Returns the binding digest."""
        reader = default_layers() if reader is None else reader
        lay = self.record["layers"]
        try:
            live_file = file_identity(self.path)
        except OSError as e:
            raise _unverifiable("node.json cannot be examined: %s" % e) from None
        want = lay["state_file"]
        got = (live_file["dev"], live_file["ino"], live_file["birthtime"])
        if got != (want["dev"], want["ino"], want["birthtime"]):
            raise WorkerError("node_identity_mismatch", "node.json is not the file recorded at provisioning (a copy or a replacement)",
                              {"layer": "state_file", "reason": "state_file"})
        for layer, read in (("physical_host", reader.physical_host), ("os_install", reader.os_install)):
            try:
                live = read()
            except WorkerError:
                raise
            except Exception as e:  # noqa: BLE001
                raise _unverifiable("the %s layer cannot be read: %s" % (layer, e), layer=layer) from None
            if live != lay[layer]:
                raise WorkerError("node_identity_mismatch", "the %s layer differs from the recorded one" % layer,
                                  {"layer": layer, "reason": layer})
        vm = lay.get("vm")
        if vm:
            try:
                live = file_identity(vm["path"])
            except OSError:
                live = None
            if live is None or (live["dev"], live["ino"]) != (vm["dev"], vm["ino"]):
                raise WorkerError("node_identity_mismatch", "the VM instance disk is not the recorded one",
                                  {"layer": "vm", "reason": "vm"})
        return binding_digest(self.record)

    def require_attempt_node(self, node_id):
        """`wrong_node` for an attempt bound to another node uuid (reprovisioning never transfers ownership)."""
        if node_id != self.uuid:
            raise WorkerError("wrong_node", "the attempt is bound to node %s, this node is %s" % (node_id, self.uuid),
                              {"bound": node_id, "node": self.uuid})

    def register_runtime(self, runtime_id, *, daemon_id, endpoint):
        """Record a registered runtime in `node.json` (rewritten atomically and re-stamped)."""
        with _locked(self.state_dir, self._owners, self._allow_sticky) as dfd:
            cur = _read(dfd, self.state_dir, self._owners)
            if any(r["runtime_id"] == runtime_id for r in cur["runtimes"]):
                raise WorkerError("ownership_mismatch", "runtime %s is already registered on this node" % runtime_id,
                                  {"runtime_id": runtime_id})
            cur["runtimes"].append({"runtime_id": runtime_id, "daemon_id": daemon_id, "endpoint": endpoint})
            self.record = _write(dfd, cur)


# ── reading and writing node.json ────────────────────────────────────────────────────────

def _open_state(state_dir, owners, allow_sticky):
    return fs.open_dir_chain(state_dir, private_leaf=True, owners=owners, allow_sticky=allow_sticky)


def _read(dfd, state_dir, owners):
    data = fs.read_file_at(dfd, NODE_FILE, MAX_NODE_JSON, owners=owners)
    try:
        rec = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _bad("node.json is not valid JSON") from None
    return validate(rec)


def load(state_dir, *, owners=None, allow_sticky=False):
    """Read and validate `node.json` (owner-only file in an owner-only directory, no symlink, bounded)."""
    dfd = _open_state(state_dir, owners, allow_sticky)
    try:
        return Node(state_dir, _read(dfd, state_dir, owners), owners, allow_sticky)
    finally:
        os.close(dfd)


def _write(dfd, record):
    """Write `record` atomically; its state-file layer is stamped from the temp file that becomes node.json."""
    tmp = ".%s.tmp-%s" % (NODE_FILE, secrets.token_hex(8))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
    try:
        try:
            os.fchmod(fd, 0o600)
            record = json.loads(json.dumps(record))
            record["layers"]["state_file"] = _stat_identity(os.fstat(fd))
            validate(record)
            fs.append_durable(fd, (json.dumps(record, sort_keys=True, indent=1) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        os.rename(tmp, NODE_FILE, src_dir_fd=dfd, dst_dir_fd=dfd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=dfd)
        raise
    fs.fsync_dir(dfd)
    return record


@contextlib.contextmanager
def _locked(state_dir, owners, allow_sticky, wait=10.0):
    """Serialize rewrites of node.json (`node.json.lock`, flock, bounded wait)."""
    dfd = _open_state(state_dir, owners, allow_sticky)
    try:
        fd = os.open("node.json.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
        try:
            end = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= end:
                        raise WorkerError("timeout", "node.json is being rewritten by another process", {"op": "node.lock"}) from None
                    time.sleep(0.01)
            yield dfd
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def provision(state_dir, *, profile, service_uid, operator_uid=None, interpreter, git=None, git_exec_path=None, reader=None,
              vm_disk=None, replace=False, authorized_by=None, owners=None, allow_sticky=False):
    """Create `node.json` (trusted-development nodes: WF-008; autonomous nodes: WF-008B calls this too). With `replace`
    (reprovisioning, `authorized_by` mandatory) a NEW node uuid is minted and the old one kept as history: attempts and
    obligations bound to the old binding can only be retired, never reconciled from the new node."""
    if profile not in PROFILES:
        raise ValueError("profile must be one of %r" % (PROFILES,))
    if profile == "autonomous_isolated" and operator_uid is None:
        raise ValueError("an autonomous node records the operator uid")
    if replace and not authorized_by:
        raise ValueError("reprovisioning needs authorized_by")
    reader = default_layers() if reader is None else reader
    layers = {"state_file": {"dev": 0, "ino": 0, "birthtime": None}, "physical_host": reader.physical_host(),
              "os_install": reader.os_install(), "vm": None}
    if vm_disk:
        ident = file_identity(vm_disk)
        layers["vm"] = {"path": vm_disk, "dev": ident["dev"], "ino": ident["ino"]}
    with _locked(state_dir, owners, allow_sticky) as dfd:
        previous = []
        exists = os.path.lexists(os.path.join(state_dir, NODE_FILE))
        if exists and not replace:
            raise WorkerError("fs_unsafe_path", "node.json already exists: a node is provisioned once (reprovision replaces it)",
                              {"reason": "exists", "path": os.path.join(state_dir, NODE_FILE)})
        if exists:
            try:
                old = _read(dfd, state_dir, owners)
                previous = [old["node_uuid"]] + list(old["previous_node_uuids"])
            except WorkerError:
                old, previous = None, []
            if old is not None and old["profile"] == "autonomous_isolated":
                # §19.4 T17 fix note: the identity that runs an autonomous node cannot reprovision it into another profile or
                # another identity; that is a WF-008B provisioning action outside the service identity (AC-16.2, AC-1.3).
                if profile != "autonomous_isolated":
                    raise WorkerError("capability_unavailable", "an autonomous node cannot be reprovisioned to another profile",
                                      {"reason": "autonomous_profile_downgrade", "from": old["profile"], "to": profile})
                if service_uid != old["service_uid"] or operator_uid != old["operator_uid"]:
                    raise WorkerError("identity_mismatch", "reprovisioning cannot change the service or operator uid of an autonomous node",
                                      {"reason": "autonomous_identity_change"})
        record = {"version": VERSION, "node_uuid": str(uuid.uuid4()), "profile": profile, "service_uid": service_uid,
                  "operator_uid": operator_uid, "layers": layers, "interpreter": interpreter, "git": git,
                  "git_exec_path": git_exec_path, "runtimes": [], "previous_node_uuids": previous}
        if replace:
            record["reprovisioned_by"] = authorized_by
        return Node(state_dir, _write(dfd, record), owners, allow_sticky)


# ── the trusted invocation boundary (§5.1) ───────────────────────────────────────────────

class SystemAccounts:
    """`groups(uid) -> (group names, gids)` from the account database (`getgrouplist` + membership lists)."""

    def groups(self, uid):
        import grp
        import pwd
        try:
            pw = pwd.getpwuid(uid)
        except KeyError:
            raise _unverifiable("uid %d has no account entry: its groups cannot be established" % uid, uid=uid) from None
        try:
            gids = set(os.getgrouplist(pw.pw_name, pw.pw_gid))
            names = set()
            for g in gids:
                with contextlib.suppress(KeyError):
                    names.add(grp.getgrgid(g).gr_name)
            for g in grp.getgrall():
                if pw.pw_name in g.gr_mem:
                    names.add(g.gr_name)
                    gids.add(g.gr_gid)
        except OSError as e:
            raise _unverifiable("groups of uid %d cannot be read: %s" % (uid, e), uid=uid) from None
        return names, gids


class SystemConsole:
    """`owners() -> set of uids` that own a console/GUI session: macOS `/dev/console`'s owner; Linux logind sessions with a
    `SEAT=` or `TYPE=x11|wayland`. No logind (directory absent) = no sessions known; unreadable or malformed is
    `unverifiable` (fails the autonomous gate)."""

    def __init__(self, platform=None, sessions_dir=LOGIND_SESSIONS):
        self.platform = sys.platform if platform is None else platform
        self.sessions_dir = sessions_dir

    def owners(self):
        if self.platform == "darwin":
            try:
                return {os.stat("/dev/console").st_uid}
            except OSError as e:
                raise _unverifiable("/dev/console cannot be examined: %s" % e) from None
        if self.platform.startswith("linux"):
            return self._logind()
        raise _unverifiable("console sessions are not readable on platform %r" % (self.platform,))

    def _logind(self):
        try:
            names = os.listdir(self.sessions_dir)
        except FileNotFoundError:
            return set()
        except OSError as e:
            raise _unverifiable("logind sessions cannot be listed: %s" % e) from None
        out = set()
        for name in names:
            p = os.path.join(self.sessions_dir, name)
            try:
                if not stat.S_ISREG(os.lstat(p).st_mode):
                    continue
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read(65536)
            except OSError as e:
                raise _unverifiable("session file %s cannot be read: %s" % (p, e)) from None
            kv = dict(ln.split("=", 1) for ln in text.splitlines() if "=" in ln)
            if not kv.get("UID", "").isdigit():
                raise _unverifiable("session file %s has no numeric UID" % p)
            if kv.get("SEAT") or kv.get("TYPE") in ("x11", "wayland"):
                out.add(int(kv["UID"]))
        return out


def check_invocation(node, *, euid=None, accounts=None, console=None, session="controller", unattended=False, platform=None):
    """Plan §5.1 / AC-16.3. euid 0 is refused everywhere. Autonomous nodes: only on a platform where autonomous execution
    is supported (`support.AUTONOMOUS_PLATFORMS`, WF-008B A19: Linux; macOS is deferred -> `capability_unavailable`
    `autonomous_deferred`, whatever node.json says); euid must be `service_uid`, which must be neither the recorded
    operator, nor in an admin group (`admin`, `wheel`, `sudo`, gid 0), nor own a console/GUI session (`identity_mismatch`;
    what cannot be established is `unverifiable`). Trusted-development nodes refuse a `scheduler` session and an
    unattended entry point (`capability_unavailable`). The profile is `node.json`'s - never an argument.

    The `runner` session (WF-009 amendment A1, specs/20261211-headless-runner plan §9): trusted automated execution, started
    by the operator under the operator's uid. It is allowed only on a trusted-development node, attended (`unattended=False`)
    and never as euid 0. On an autonomous node it is refused (`capability_unavailable`, `runner_on_autonomous`): it is NOT
    protected autonomous operation (that needs WF-008B/C). `runner` with `unattended=True` is refused on every profile
    (`capability_unavailable`, `runner_unattended`). `scheduler` and `controller` behave exactly as before."""
    rec = node.record if hasattr(node, "record") else node
    euid = os.geteuid() if euid is None else euid
    if euid == 0:
        raise WorkerError("identity_mismatch", "the library and CLI refuse euid 0", {"reason": "euid_0"})
    if session == "runner":
        if unattended:
            raise WorkerError("capability_unavailable", "a runner session is never unattended", {"reason": "runner_unattended"})
        if rec["profile"] != "trusted_development":
            raise WorkerError("capability_unavailable", "a runner session is available only on a trusted-development node",
                              {"reason": "runner_on_autonomous"})
    if rec["profile"] == "trusted_development":
        if session == "scheduler":
            raise WorkerError("capability_unavailable", "a scheduler session is not available on a trusted-development node",
                              {"reason": "scheduler_on_trusted_development"})
        if unattended:
            raise WorkerError("capability_unavailable", "an unattended entry point is not available on a trusted-development node",
                              {"reason": "unattended_on_trusted_development"})
        return None
    why = _support.autonomous_refusal(platform)       # A19: before anything else an autonomous node allows
    if why is not None:
        raise WorkerError("capability_unavailable", why["message"], {"reason": why["reason"], "platform": why["platform"]})
    svc = rec["service_uid"]
    if euid != svc:
        raise WorkerError("identity_mismatch", "euid %d is not the service uid %d" % (euid, svc), {"reason": "not_service_uid"})
    if svc == rec["operator_uid"]:
        raise WorkerError("identity_mismatch", "the service uid is the recorded operator uid", {"reason": "service_uid_is_operator"})
    names, gids = (accounts or SystemAccounts()).groups(svc)
    if 0 in gids or set(names) & set(ADMIN_GROUPS):
        raise WorkerError("identity_mismatch", "the service uid is in an admin group", {"reason": "service_uid_admin"})
    if svc in (console or SystemConsole()).owners():
        raise WorkerError("identity_mismatch", "the service uid owns a console or GUI session", {"reason": "service_uid_console"})
    return None


def gate(state_dir, *, euid=None, accounts=None, console=None, layers=None, owners=None, allow_sticky=False, binding=True):
    """The trusted-invocation check (plan §5.1) and, with `binding`, the node binding check (§8.9) in front of an operation that
    reaches the node's state: one gate for the administrative commands, `reconcile` and `cancel`, library and CLI alike (AC-16.3).
    A node that does not exist yet (the first registration) has only euid 0 to refuse; one that exists but cannot be read refuses.
    Returns `(node or None, binding digest or "")`."""
    if not os.path.lexists(os.path.join(state_dir, NODE_FILE)):
        check_invocation({"profile": "trusted_development"}, euid=euid)
        return None, ""
    node = load(state_dir, owners=owners, allow_sticky=allow_sticky)
    check_invocation(node, euid=euid, accounts=accounts, console=console, session="controller")
    return node, (node.check_binding(layers) if binding else "")


def check_clock(clock=None):
    """§8.5: deadlines need a sleep-inclusive clock; one that is not fails the autonomous gate (`unverifiable`)."""
    from .clock import MonotonicClock
    clock = MonotonicClock() if clock is None else clock
    if not getattr(clock, "sleep_inclusive", False):
        raise _unverifiable("the deadline clock %s does not include sleep" % getattr(clock, "source", "?"),
                            source=getattr(clock, "source", None))
    return None
