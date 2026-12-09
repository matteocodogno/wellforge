"""The client tar policy and the archive transfers of the worker (WF-008 T10; plan.md §6, §9.2, §9.3; AC-6.4, AC-6.6, AC-3.6).

Docker's archive endpoints move tar streams between the host and a container's volume. Neither end is trusted to
produce a safe tar, so every tar that crosses in EITHER direction goes through this module's own reader (never an
extractor of the platform: no `tarfile.extract`, no `tar` binary):

* **Entries.** Only regular files and directories. Hard links, symlinks, devices, FIFOs, contiguous and sparse files,
  GNU long-name records, global PAX headers and any other type are refused by type. PAX `x` records are accepted
  only for harmless keys (`path`, `size`, `uid`, `gid`, times, `uname`, `gname`); any other key (xattrs, ACLs,
  `linkpath`, ...) is a violation. Numeric fields must be plain octal (no base-256), the header checksum must match,
  setuid/setgid/sticky bits are refused, and the owner must be exactly the worker's (10001:10001).
* **Names.** `[A-Za-z0-9._@+=,-/]` only; no absolute, empty, `.` or `..` component; at most `max_depth` components
  *below the archive root* (the root component is the last component of the HEAD-checked mount point, which Docker
  prefixes to every entry of a GET). Duplicates are refused.
* **Caps.** Entries, per-file bytes (by name), total bytes, and the raw stream bytes (the client's own cap). A declared
  size over its cap is refused before one data byte is read.
* **Truncation.** The stream must end with the two zero blocks and nothing but zeros after them; an early end of the
  stream, a transport failure or the byte cap is a violation, never a shorter tar.
* **Extraction** writes through `openat(O_CREAT|O_EXCL|O_NOFOLLOW)` under a directory descriptor, files 0600 and
  directories 0700 whatever the tar says; on any violation the entries created so far are removed again (the caller
  discards the whole handoff directory regardless).

The transfers use only the exact recorded mount point after a `HEAD` whose stat is a directory with an empty
`linkTarget` (`head_checked`; anything else, including a path that is not the recorded mount point, is
`archive_rejected` before a request is sent). `upload` builds the provisioning tar on the client, checks it with the
same reader, and sends it only if it is within the cap (`archive_rejected` before any request otherwise).

Error codes: provisioning direction `archive_rejected`; the handoff direction `handoff_rejected`; `detail["reason"]` names
the rule. Standard library only.
"""
from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import tarfile
import tempfile
from dataclasses import dataclass

from . import dockerapi
from .errors import WorkerError

KiB = 1024
MiB = 1024 * KiB
BLOCK = 512
UID = GID = 10001
MODE_DIR = 0o20000000000        # Go's os.ModeDir in the archive stat header
MODE_SYMLINK = 0o1000000000     # Go's os.ModeSymlink (1 << 27)
TRAILER_ZEROS_MAX = MiB         # zeros tolerated after the end-of-archive marker
_NAME_OK = re.compile(r"[A-Za-z0-9._@+=,/-]{1,255}\Z")
_PAX_KEYS = frozenset(("path", "size", "uid", "gid", "mtime", "atime", "ctime", "uname", "gname"))
_FILE, _DIR = "file", "dir"
_REASON_BY_TYPE = {b"1": "hardlink", b"2": "symlink", b"3": "device", b"4": "device", b"6": "fifo", b"7": "contiguous",
                   b"S": "sparse", b"L": "gnu_longname", b"K": "gnu_longlink", b"g": "pax_global", b"V": "volume_label"}


def _violation(code, reason, message, **detail):
    return WorkerError(code, message, dict(detail, reason=reason))


@dataclass(frozen=True)
class Limits:
    """What one direction accepts. `file_cap(rel)` is the byte cap of the file named `rel` (relative to the root)."""
    max_total: int
    max_entries: int = 256
    max_depth: int = 3
    file_cap: object = None            # callable(rel) -> int; None means `max_total`
    uid: int = UID
    gid: int = GID
    max_stream: int = 0                # raw stream bytes (headers, padding, trailer); 0 -> derived

    def cap_of(self, rel):
        return self.max_total if self.file_cap is None else min(self.file_cap(rel), self.max_total)

    def stream_cap(self):
        return self.max_stream or self.max_total + self.max_entries * 2 * BLOCK + 2 * BLOCK + TRAILER_ZEROS_MAX


def handoff_file_cap(rel):
    """Plan §9.3: bundle 8 MiB, patch 4 MiB, every other file (reports, the manifest) 1 MiB."""
    if rel == "commits.bundle":
        return 8 * MiB
    if rel == "uncommitted.patch":
        return 4 * MiB
    return MiB


HANDOFF_LIMITS = Limits(max_total=16 * MiB, max_entries=256, max_depth=3, file_cap=handoff_file_cap)
PROVISION_MAX = dockerapi.ARCHIVE_PUT_MAX      # 512 MiB: the largest tar the client sends (plan §9.2)


def provision_limits(max_total=PROVISION_MAX):
    """The provisioning tar: `base.bundle`, `base.sha`, `declared.txt` (a few files, nothing nested)."""
    return Limits(max_total=min(max_total, PROVISION_MAX), max_entries=16, max_depth=1)


# ── the tar reader ──────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Entry:
    rel: str                 # name relative to the archive root ("" is the root directory itself)
    kind: str                # "file" | "dir"
    size: int
    mode: int


def _octal(field, what):
    if field[:1] and field[0] & 0x80:
        raise ValueError("%s uses a base-256 encoding" % what)
    text = field.split(b"\0", 1)[0].strip(b" ")
    if not text:
        return 0
    if not re.fullmatch(rb"[0-7]{1,22}", text):
        raise ValueError("%s is not octal" % what)
    return int(text, 8)


def _cstr(field):
    return field.split(b"\0", 1)[0]


class _Reader:
    """A strict one-pass reader of a tar stream with the policy applied to every header."""

    def __init__(self, stream, limits, *, root, code):
        self.stream, self.lim, self.root, self.code = stream, limits, root, code
        self.total = 0
        self.count = 0
        self.seen = set()
        self._root_seen = False

    def bad(self, reason, message, **detail):
        return _violation(self.code, reason, message, **detail)

    def read_exact(self, n):
        out = []
        left = n
        while left:
            try:
                chunk = self.stream.read(left)
            except dockerapi.DockerTransportError as e:
                raise self.bad("transport", "the archive stream failed: %s" % e, cause=getattr(e, "reason", None)) from e
            if not chunk:
                raise self.bad("truncated", "the archive stream ended %d bytes short" % left)
            out.append(chunk)
            left -= len(chunk)
        return b"".join(out)

    def skip(self, n):
        while n:
            n -= len(self.read_exact(min(n, 65536)))

    # -- headers
    def _header(self):
        block = self.read_exact(BLOCK)
        if block == b"\0" * BLOCK:
            return None
        try:
            want = _octal(block[148:156], "checksum")
        except ValueError as e:
            raise self.bad("bad_header", str(e)) from None
        have = sum(block[:148]) + 8 * 0x20 + sum(block[156:])
        if want != have:
            raise self.bad("bad_header", "header checksum mismatch")
        if not block[257:262] == b"ustar":
            raise self.bad("bad_header", "not a ustar header")
        return block

    def _fields(self, block):
        try:
            return {"name": _cstr(block[0:100]), "mode": _octal(block[100:108], "mode"), "uid": _octal(block[108:116], "uid"),
                    "gid": _octal(block[116:124], "gid"), "size": _octal(block[124:136], "size"), "type": block[156:157],
                    "prefix": _cstr(block[345:500])}
        except ValueError as e:
            raise self.bad("bad_header", str(e)) from None

    def _pax(self, size):
        if size > 8 * KiB:
            raise self.bad("pax_too_large", "PAX header of %d bytes" % size)
        data = self.read_exact(size)
        self.skip((-size) % BLOCK)
        out, i = {}, 0
        while i < len(data):
            m = re.match(rb"([0-9]{1,5}) ", data[i:])
            if not m:
                raise self.bad("bad_pax", "malformed PAX record")
            n = int(m.group(1))
            rec = data[i:i + n]
            if n < len(m.group(0)) + 2 or len(rec) != n or not rec.endswith(b"\n") or b"=" not in rec:
                raise self.bad("bad_pax", "malformed PAX record")
            key, _, val = rec[len(m.group(0)):-1].partition(b"=")
            key = key.decode("ascii", "replace")
            if key not in _PAX_KEYS:
                raise self.bad("pax_key", "PAX key %r is not accepted" % key[:40])
            out[key] = val
            i += n
        return out

    def entries(self):
        """Yield `(Entry, read_data)` for every accepted entry; `read_data()` yields the body (the caller may skip it)."""
        pax = {}
        while True:
            block = self._header()
            if block is None:
                break
            f = self._fields(block)
            typ = f["type"]
            if typ == b"x":
                if pax:
                    raise self.bad("bad_pax", "two PAX headers in a row")
                pax = self._pax(f["size"])
                continue
            if typ in _REASON_BY_TYPE:
                raise self.bad(_REASON_BY_TYPE[typ], "entry type %r is not accepted" % typ)
            if typ not in (b"0", b"\0", b"5"):
                raise self.bad("type", "entry type %r is not accepted" % typ)
            try:
                for k in ("size", "uid", "gid"):
                    if k in pax:
                        f[k] = int(pax[k].decode("ascii"))
                        if f[k] < 0 or not re.fullmatch(rb"[0-9]{1,18}", pax[k]):
                            raise ValueError(k)
            except ValueError:
                raise self.bad("bad_pax", "unusable PAX numeric value") from None
            try:
                name = (pax["path"] if "path" in pax else (f["prefix"] + b"/" if f["prefix"] else b"") + f["name"]).decode("ascii")
            except UnicodeDecodeError:
                raise self.bad("name", "a non-ASCII entry name") from None
            pax = {}
            entry = self._admit(name, typ, f)
            yield entry, self._data_reader(entry)
        pax_left = pax
        if pax_left:
            raise self.bad("bad_pax", "a PAX header without an entry")
        self._trailer()

    def _admit(self, name, typ, f):
        is_dir = typ == b"5"
        if (f["uid"], f["gid"]) != (self.lim.uid, self.lim.gid):
            raise self.bad("owner", "owner %d:%d is not %d:%d" % (f["uid"], f["gid"], self.lim.uid, self.lim.gid), name=name[:80])
        if f["mode"] & 0o7000:
            raise self.bad("mode", "setuid/setgid/sticky bits (mode %o)" % f["mode"], name=name[:80])
        rel = self._relative(name, is_dir)
        if rel in self.seen:
            raise self.bad("duplicate", "duplicate entry", name=name[:80])
        self.seen.add(rel)
        size = 0 if is_dir else f["size"]
        if is_dir and f["size"]:
            raise self.bad("dir_size", "a directory with a size", name=name[:80])
        self.count += 1
        if self.count > self.lim.max_entries:
            raise self.bad("entries", "more than %d entries" % self.lim.max_entries)
        if size > self.lim.cap_of(rel):
            raise self.bad("file_size", "%s declares %d bytes (cap %d)" % (rel, size, self.lim.cap_of(rel)))
        self.total += size
        if self.total > self.lim.max_total:
            raise self.bad("total_size", "more than %d bytes in total" % self.lim.max_total)
        return Entry(rel, _DIR if is_dir else _FILE, size, f["mode"] & 0o777)

    def _relative(self, name, is_dir):
        if not _NAME_OK.match(name):
            raise self.bad("name", "entry name has characters outside [A-Za-z0-9._@+=,-/]", name=name[:80])
        if name.startswith("/"):
            raise self.bad("absolute", "absolute entry name", name=name[:80])
        if is_dir and name.endswith("/"):
            name = name[:-1]
        parts = name.split("/")
        if any(p in ("", ".", "..") for p in parts):
            raise self.bad("dotdot", "empty, '.' or '..' component", name=name[:80])
        if self.root is not None:
            if parts[0] != self.root:
                raise self.bad("outside_root", "entry outside the archive root %r" % self.root, name=name[:80])
            parts = parts[1:]
            if not parts and not is_dir:
                raise self.bad("root_not_dir", "the archive root is not a directory", name=name[:80])
        if len(parts) > self.lim.max_depth:
            raise self.bad("depth", "more than %d path components" % self.lim.max_depth, name=name[:80])
        return "/".join(parts)

    def _data_reader(self, entry):
        size = entry.size

        def gen():
            left = size
            while left:
                chunk = self.read_exact(min(left, 65536))
                left -= len(chunk)
                yield chunk
            self.skip((-size) % BLOCK)
        return gen

    def _trailer(self):
        if self.read_exact(BLOCK) != b"\0" * BLOCK:
            raise self.bad("bad_trailer", "the end-of-archive marker is not two zero blocks")
        extra = 0
        while True:
            try:
                chunk = self.stream.read(65536)
            except dockerapi.DockerTransportError as e:
                raise self.bad("transport", "the archive stream failed: %s" % e, cause=getattr(e, "reason", None)) from e
            if not chunk:
                return
            extra += len(chunk)
            if extra > TRAILER_ZEROS_MAX or chunk.strip(b"\0"):
                raise self.bad("trailing_data", "data after the end-of-archive marker")


def walk(stream, limits, *, root=None, code="handoff_rejected"):
    """Validate a whole tar stream; yield `(Entry, data_generator_factory)`. The policy is applied as entries are read; a
    consumer that does not read an entry's data still pays for it (it is skipped and counted)."""
    rd = _Reader(stream, limits, root=root, code=code)
    for entry, data in rd.entries():
        done = [False]

        def once(data=data, done=done):
            done[0] = True
            return data()
        yield entry, once
        if not done[0]:
            for _ in data():
                pass


def verify(stream, limits, *, root=None, code="handoff_rejected"):
    """Read a whole tar through the policy, discarding the data; return the accepted entries."""
    out = []
    for entry, data in walk(stream, limits, root=root, code=code):
        for _ in data():
            pass
        out.append(entry)
    return out


# ── extraction (handoff direction) ──────────────────────────────────────────────────────────────────────
_DIRFLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _walk_parent(dest_fd, parts, created, code):
    """Open (creating, 0700) the directory chain `parts` under `dest_fd` without following links; returns an fd."""
    fd = os.dup(dest_fd)
    path = []
    try:
        for p in parts:
            path.append(p)
            try:
                nfd = os.open(p, _DIRFLAGS, dir_fd=fd)
            except FileNotFoundError:
                os.mkdir(p, 0o700, dir_fd=fd)
                created.append(("dir", "/".join(path)))
                nfd = os.open(p, _DIRFLAGS, dir_fd=fd)
            except OSError as e:
                raise _violation(code, "path_conflict", "cannot enter %s: %s" % ("/".join(path), e.strerror)) from None
            os.close(fd)
            fd = nfd
        out, fd = fd, -1
        return out
    finally:
        if fd >= 0:
            os.close(fd)


def _undo(dest_fd, created):
    for kind, rel in reversed(created):
        parts = rel.split("/")
        try:
            pfd = os.open(parts[0], _DIRFLAGS, dir_fd=dest_fd) if len(parts) > 1 else os.dup(dest_fd)
        except OSError:
            continue
        fd = pfd
        try:
            for p in parts[1:-1]:
                nfd = os.open(p, _DIRFLAGS, dir_fd=fd)
                os.close(fd)
                fd = nfd
            if kind == "file":
                os.unlink(parts[-1], dir_fd=fd)
            else:
                os.rmdir(parts[-1], dir_fd=fd)
        except OSError:
            pass
        finally:
            os.close(fd)


def extract(stream, dest_fd, limits=HANDOFF_LIMITS, *, root, code="handoff_rejected"):
    """Stream a tar into the directory `dest_fd` (the caller's owner-only handoff directory) through the policy.
    Returns `{rel: {"size", "sha256"}}` of the files written. Any violation removes what was created and raises `code`."""
    created, files = [], {}
    try:
        for entry, data in walk(stream, limits, root=root, code=code):
            if not entry.rel:
                continue
            parts = entry.rel.split("/")
            pfd = _walk_parent(dest_fd, parts[:-1], created, code)
            try:
                if entry.kind == _DIR:
                    try:
                        os.mkdir(parts[-1], 0o700, dir_fd=pfd)
                    except FileExistsError:
                        # an earlier file entry created this directory implicitly: allowed once, never a second time
                        pass
                    created.append(("dir", entry.rel))
                    continue
                try:
                    fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=pfd)
                except OSError as e:
                    raise _violation(code, "path_conflict", "cannot create %s: %s" % (entry.rel[:80], e.strerror)) from None
                created.append(("file", entry.rel))
                digest = hashlib.sha256()
                try:
                    for chunk in data():
                        digest.update(chunk)
                        view = memoryview(chunk)
                        while view:
                            view = view[os.write(fd, view):]
                finally:
                    os.close(fd)
                files[entry.rel] = {"size": entry.size, "sha256": digest.hexdigest()}
            finally:
                os.close(pfd)
    except BaseException:
        _undo(dest_fd, created)
        raise
    return files


# ── building the provisioning tar (client side) ─────────────────────────────────────────────────────────
def tar_size(sizes):
    """Exact byte length of a tar of regular files with these sizes (header + padded data each, then two zero blocks)."""
    return sum(BLOCK + ((n + BLOCK - 1) // BLOCK) * BLOCK for n in sizes) + 2 * BLOCK


def build_tar(files, limits, *, tmpdir=None):
    """Build the provisioning tar of `files` = [(name, bytes | (dir_fd, filename))]: regular files, mode 0644, owner
    10001:10001, mtime 0, ustar. Refused (`archive_rejected`) before a byte is written when the data or the tar would exceed the cap.
    The result is checked with the same reader as everything else. Returns `(fileobj, length)` (an anonymous temp file)."""
    sizes, srcs = [], []
    for name, src in files:
        if isinstance(src, (bytes, bytearray)):
            size = len(src)
        else:
            dfd, fname = src
            fd = os.open(fname, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)
            try:
                st = os.fstat(fd)
            finally:
                os.close(fd)
            if not stat.S_ISREG(st.st_mode):
                raise _violation("archive_rejected", "not_regular", "%s is not a regular file" % fname)
            size = st.st_size
        sizes.append(size)
        srcs.append((name, src, size))
    if sum(sizes) > limits.max_total or tar_size(sizes) > min(limits.stream_cap(), PROVISION_MAX):
        raise _violation("archive_rejected", "too_large", "the provisioning tar (%d bytes of data) exceeds the %d byte cap"
                         % (sum(sizes), limits.max_total), data=sum(sizes), cap=limits.max_total)
    out = tempfile.TemporaryFile(dir=tmpdir)
    try:
        with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tf:
            for name, src, size in srcs:
                ti = tarfile.TarInfo(name)
                ti.size, ti.mode, ti.uid, ti.gid, ti.uname, ti.gname, ti.mtime = size, 0o644, UID, GID, "", "", 0
                if isinstance(src, (bytes, bytearray)):
                    tf.addfile(ti, io.BytesIO(bytes(src)))
                else:
                    fd = os.open(src[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=src[0])
                    with os.fdopen(fd, "rb") as fh:
                        tf.addfile(ti, fh)
        length = out.tell()
        if length > min(limits.stream_cap(), PROVISION_MAX):
            raise _violation("archive_rejected", "too_large", "the provisioning tar of %d bytes exceeds its cap" % length)
        out.seek(0)
        verify(out, limits, root=None, code="archive_rejected")      # the client's own tar passes its own policy
        out.seek(0)
        return out, length
    except BaseException:
        out.close()
        raise


# ── the HEAD-checked exact mount point ──────────────────────────────────────────────────────────────────
def _check_mount_point(path):
    if not isinstance(path, str) or not re.fullmatch(r"/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*", path) or ".." in path.split("/"):
        raise _violation("archive_rejected", "bad_mount_point", "not a normalized absolute mount point: %r" % (path,))


def head_checked(client, container_id, mount_point, path=None, *, recorded=None, deadline=None):
    """`HEAD /containers/<id>/archive?path=` of the exact recorded mount point; refuses (`archive_rejected`) any `path` that
    is not that mount point and any mount point outside `recorded` (both before a request), a non-directory, a non-empty
    `linkTarget` or a symlink mode."""
    _check_mount_point(mount_point)
    if recorded is not None and mount_point not in recorded:
        raise _violation("archive_rejected", "not_recorded", "%r is not a recorded mount point" % (mount_point,))
    if path is not None and path != mount_point:
        raise _violation("archive_rejected", "path_mismatch", "%r is not the recorded mount point %r" % (path, mount_point))
    try:
        st = client.archive_head(container_id, mount_point, deadline=deadline)
    except dockerapi.DockerApiError as e:
        raise _violation("archive_rejected", "head_failed", "HEAD of %s answered %s" % (mount_point, e.status), status=e.status) from e
    if st.get("linkTarget"):
        raise _violation("archive_rejected", "link_target", "the mount point %s is a link (%r)" % (mount_point, st["linkTarget"][:80]))
    if not st["mode"] & MODE_DIR or st["mode"] & MODE_SYMLINK:
        raise _violation("archive_rejected", "not_directory", "the mount point %s is not a directory" % mount_point)
    if st["name"] != mount_point.rsplit("/", 1)[1]:
        raise _violation("archive_rejected", "name_mismatch", "HEAD names %r for %s" % (st["name"][:80], mount_point))
    return st


def _direct(op, fn, meta=None):
    return fn(None)


def upload(client, container_id, mount_point, files, *, limits=None, guard=None, tmpdir=None, recorded=None, deadline=None):
    """Provisioning direction: build the tar (cap checked before any request), HEAD the exact mount point, `PUT` the tar under
    `guard(op, fn)` (the fence in production). A non-2xx answer is a PARTIAL write (the daemon's extraction is not atomic):
    `archive_rejected` with `detail["partial"] = True`; the caller discards the volume. Transport errors propagate unchanged."""
    limits = limits or provision_limits()
    guard = guard or _direct
    body, length = build_tar(files, limits, tmpdir=tmpdir)
    try:
        head_checked(client, container_id, mount_point, recorded=recorded, deadline=deadline)
        try:
            guard("archive.put", lambda hold: client.archive_put(
                container_id, mount_point, body, length=length, max_bytes=min(limits.stream_cap(), PROVISION_MAX),
                deadline=getattr(hold, "deadline", deadline)), {"object_id": container_id})
        except dockerapi.DockerApiError as e:
            raise _violation("archive_rejected", "put_failed", "PUT answered %s" % e.status, status=e.status, partial=True) from e
        return length
    finally:
        body.close()


def download(client, container_id, mount_point, dest_fd, limits=HANDOFF_LIMITS, *, recorded=None, deadline=None):
    """Handoff direction: HEAD the exact mount point, `GET` the tar from the exited helper and extract it through the policy.
    Any violation, truncation or transport failure is `handoff_rejected` (the read-only GET may be retried by the caller)."""
    head_checked(client, container_id, mount_point, recorded=recorded, deadline=deadline)
    root = mount_point.rsplit("/", 1)[1]
    try:
        stream = client.archive_get(container_id, mount_point, max_bytes=limits.stream_cap(), deadline=deadline)
    except dockerapi.DockerApiError as e:
        raise _violation("handoff_rejected", "get_failed", "GET answered %s" % e.status, status=e.status) from e
    except dockerapi.DockerTransportError as e:
        raise _violation("handoff_rejected", "transport", "GET failed: %s" % e, cause=getattr(e, "reason", None)) from e
    with stream:
        return extract(stream, dest_fd, limits, root=root, code="handoff_rejected")
