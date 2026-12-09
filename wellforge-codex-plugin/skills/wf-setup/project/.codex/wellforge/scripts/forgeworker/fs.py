"""Filesystem hardening for paths the worker creates and trusts (AC-8.1, AC-8.2; plan §9.1).

Descriptor-based: a path is walked component by component from `/` with `O_NOFOLLOW` and
`dir_fd`, each directory `fstat`-ed on the descriptor that will be used next, so a link planted
after the check cannot redirect what follows (the returned fd keeps addressing the verified
directory). Every violation is `WorkerError("fs_unsafe_path")` with `detail["reason"]`:
`symlink`, `not_directory`, `not_regular`, `not_socket`, `owner`, `mode`, `missing`,
`not_normalized`, `too_large`, `nlink`, `fullfsync_failed`.

Platform limits (stated, AC-8.1): POSIX only (`O_NOFOLLOW`, `dir_fd`, `openat` semantics —
Python >= 3.9 on macOS/Linux). ACLs and extended attributes are NOT inspected here (macOS ACL
checks need a native API; the closure checks of plan §5.3 ("ACLs refused") belong to T3). A path
is trusted only while every ancestor is owned by the service identity or root and is not
group/other-writable; a sticky ancestor (`/tmp`, mode 1777) is accepted only with
`allow_sticky=True`, because a sticky directory stops others renaming or removing our entries
but is still not a place to anchor a chain of trust on its own. Network and FUSE filesystems
are not detected here (`doctor`, T3).
"""
from __future__ import annotations

import errno
import fcntl
import os
import secrets
import stat
import sys

from .errors import WorkerError

# On macOS fsync(2) only reaches the drive cache; F_FULLFSYNC asks the drive to flush
# (plan §8.1: every journal line is fsynced, F_FULLFSYNC on macOS).
FULLFSYNC = sys.platform == "darwin"

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _unsafe(reason, message, path=None, component=None):
    return WorkerError("fs_unsafe_path", message,
                       {"reason": reason, "path": path, "component": component})


def _default_owners():
    return frozenset((os.geteuid(), 0))


def _split(path):
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
        raise _unsafe("not_normalized", "path must be absolute, without NUL", path)
    if path == "/":
        return []
    parts = path[1:].split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise _unsafe("not_normalized", "path must be normalized (no '', '.', '..', '//', trailing '/')", path)
    return parts


def _check_name(name):
    if (not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\0" in name):
        raise _unsafe("not_normalized", "not a single path component: %r" % (name,), None, name)


def _classify_open_failure(err, parent_fd, name, path, component):
    """Why an O_NOFOLLOW|O_DIRECTORY open failed: a symlink, a non-directory, or absent."""
    try:
        st = os.lstat(name, dir_fd=parent_fd)
    except FileNotFoundError:
        return _unsafe("missing", "no such directory", path, component)
    if stat.S_ISLNK(st.st_mode):
        return _unsafe("symlink", "symlink in a trusted path", path, component)
    if not stat.S_ISDIR(st.st_mode):
        return _unsafe("not_directory", "not a directory", path, component)
    return _unsafe("not_directory", "cannot open directory: %s" % err, path, component)


def _check_dir_stat(st, owners, allow_sticky, path, component, private):
    if not stat.S_ISDIR(st.st_mode):
        raise _unsafe("not_directory", "not a directory", path, component)
    if st.st_uid not in owners:
        raise _unsafe("owner", "directory owned by uid %d" % st.st_uid, path, component)
    if private:
        if st.st_mode & 0o077:
            raise _unsafe("mode", "directory must be owner-only (mode %04o)" % (st.st_mode & 0o7777),
                          path, component)
        return
    writable = st.st_mode & 0o022
    if writable and not (allow_sticky and st.st_mode & stat.S_ISVTX):
        raise _unsafe("mode", "directory is group/other-writable (mode %04o)" % (st.st_mode & 0o7777),
                      path, component)


def open_dir_chain(path, *, create_missing=False, private_leaf=False, owners=None, allow_sticky=False):
    """Walk `path` from `/`, checking every directory, and return an fd for the leaf.

    Each ancestor must be a directory (never a symlink) owned by `owners` (default: the
    effective uid and root) and not group/other-writable. With `create_missing`, absent
    components are created 0700 (umask-independent). With `private_leaf` the final directory
    must be owner-only. The caller closes the fd.
    """
    parts = _split(path)
    owners = _default_owners() if owners is None else frozenset(owners)
    fd = os.open("/", _DIR_FLAGS)
    try:
        _check_dir_stat(os.fstat(fd), owners, allow_sticky, path, "/", False)
        so_far = ""
        for i, name in enumerate(parts):
            so_far += "/" + name
            last = i == len(parts) - 1
            created = False
            try:
                nfd = os.open(name, _DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if not create_missing:
                    raise _unsafe("missing", "no such directory", path, so_far) from None
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                    created = True
                except FileExistsError:
                    pass  # raced with another creator: it is verified below like any existing dir
                try:
                    nfd = os.open(name, _DIR_FLAGS, dir_fd=fd)
                except OSError as err:
                    raise _classify_open_failure(err, fd, name, path, so_far) from None
            except OSError as err:
                raise _classify_open_failure(err, fd, name, path, so_far) from None
            os.close(fd)
            fd = nfd
            if created:
                os.fchmod(fd, 0o700)
            _check_dir_stat(os.fstat(fd), owners, allow_sticky, path, so_far, private_leaf and last)
        out, fd = fd, -1
        return out
    finally:
        if fd >= 0:
            os.close(fd)


def check_path_chain(path, *, owners=None, allow_sticky=False):
    """Verify `path` and every ancestor (see `open_dir_chain`); no creation, no fd kept."""
    os.close(open_dir_chain(path, owners=owners, allow_sticky=allow_sticky))


def ensure_private_dir(path, *, owners=None, allow_sticky=False):
    """Create `path` (and missing parents) owner-only, or verify it already is; return `path`.
    An existing directory that is not owner-only is refused, never chmod-ed."""
    os.close(open_dir_chain(path, create_missing=True, private_leaf=True, owners=owners,
                            allow_sticky=allow_sticky))
    return path


def open_file_at(dir_fd, name, flags=os.O_RDONLY, mode=0o600, *, owners=None, max_nlink=1):
    """Open a regular file by single-component `name` under `dir_fd`: `O_NOFOLLOW|O_CLOEXEC|
    O_NONBLOCK` (a FIFO cannot block the open), then require a regular file owned by `owners`,
    with NO group/other permission bit at all (`st_mode & 0o077 == 0`: these are files under private
    directories, never shared) and at most `max_nlink` hard links (default 1: a second name for the
    inode, planted or not, is refused). `max_nlink=2` exists for the one file that is created by
    `link()` from a temp name (the seal: its transient window). `O_CREAT` creates it with `mode`."""
    _check_name(name)
    owners = _default_owners() if owners is None else frozenset(owners)
    try:
        fd = os.open(name, flags | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, mode, dir_fd=dir_fd)
    except OSError as err:
        if err.errno in (errno.ELOOP, errno.EMLINK):
            raise _unsafe("symlink", "symlink where a file is expected", None, name) from None
        if err.errno == errno.ENOENT:
            raise _unsafe("missing", "no such file", None, name) from None
        if err.errno == errno.ENXIO:  # O_WRONLY|O_NONBLOCK on a FIFO with no reader
            raise _unsafe("not_regular", "not a regular file", None, name) from None
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _unsafe("not_regular", "not a regular file", None, name)
        if st.st_uid not in owners:
            raise _unsafe("owner", "file owned by uid %d" % st.st_uid, None, name)
        if st.st_mode & 0o077:
            raise _unsafe("mode", "file must be owner-only (mode %04o)" % (st.st_mode & 0o7777), None, name)
        if st.st_nlink > max_nlink:
            raise _unsafe("nlink", "file has %d hard links (at most %d)" % (st.st_nlink, max_nlink), None, name)
        out, fd = fd, -1
        return out
    finally:
        if fd >= 0:
            os.close(fd)


def read_file_at(dir_fd, name, max_bytes, *, owners=None, max_nlink=1):
    """Read a whole regular file (checked as `open_file_at`); more than `max_bytes` is refused."""
    fd = open_file_at(dir_fd, name, os.O_RDONLY, owners=owners, max_nlink=max_nlink)
    try:
        chunks, total = [], 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes + 1 - total))
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise _unsafe("too_large", "file larger than %d bytes" % max_bytes, None, name)
    finally:
        os.close(fd)


def fsync_file(fd):
    """Flush a file to stable storage. Returns "fullfsync" (macOS F_FULLFSYNC) or "fsync".
    A failing F_FULLFSYNC is an error, never silently downgraded to a weaker flush."""
    if FULLFSYNC:
        try:
            fcntl.fcntl(fd, getattr(fcntl, "F_FULLFSYNC", 51))
        except OSError as err:
            raise WorkerError("fs_unsafe_path", "F_FULLFSYNC failed: %s" % err,
                              {"reason": "fullfsync_failed", "errno": err.errno}) from None
        return "fullfsync"
    os.fsync(fd)
    return "fsync"


def fsync_dir(dir_fd):
    """Flush a directory (new names, renames) to stable storage; the fd must be a directory."""
    if not stat.S_ISDIR(os.fstat(dir_fd).st_mode):
        raise _unsafe("not_directory", "fsync_dir needs a directory descriptor")
    return fsync_file(dir_fd)


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


def append_durable(fd, data):
    """Append `data` completely, then fsync (journal lines; plan §8.1)."""
    _write_all(fd, data)
    return fsync_file(fd)


def write_file_durable(dir_fd, name, data, mode=0o600):
    """Atomically replace `name` under `dir_fd`: temp file (exclusive, owner-only), fsync(file),
    rename, fsync(dir). A symlink standing at `name` is replaced, never followed."""
    _check_name(name)
    tmp = ".%s.tmp-%s" % (name, secrets.token_hex(8))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode,
                 dir_fd=dir_fd)
    try:
        try:
            os.fchmod(fd, mode)  # umask-independent
            _write_all(fd, data)
            fsync_file(fd)
        finally:
            os.close(fd)
        os.rename(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=dir_fd)
        except OSError:
            pass
        raise
    fsync_dir(dir_fd)


def group_member_uids(gid):
    """Every uid with effective access through group `gid`: the supplementary members (`gr_mem`) plus the accounts
    whose primary gid it is. Any gap in the group database is an error, never a smaller set (plan 19.2)."""
    import grp
    import pwd
    try:
        grp.getgrgid(gid)
        uids = {pwd.getpwnam(n).pw_uid for n in grp.getgrgid(gid).gr_mem}
        uids.update(p.pw_uid for p in pwd.getpwall() if p.pw_gid == gid)
    except (KeyError, OSError, ImportError) as e:
        raise _unsafe("group_db", "the group database cannot be read for gid %d: %s" % (gid, e)) from None
    return uids


_ACL_XATTRS = ("system.posix_acl_access", "system.posix_acl_default")


def _acl_present(path, lister):
    try:
        names = (lister or (lambda p: os.listxattr(p, follow_symlinks=False)))(path)
    except OSError as e:
        if e.errno in (errno.ENOTSUP, errno.ENODATA):
            return False                      # no extended attributes on this filesystem: no ACL
        raise _unsafe("acl", "extended attributes of the socket cannot be read: %s" % e, path, path) from None
    return any(n in _ACL_XATTRS for n in names)


def check_socket_path(path, *, owners=None, allow_sticky=False, trusted_gid=None, tcb_uids=(), group_reader=None,
                      xattr_lister=None, platform=None):
    """A Unix socket path is trusted when its parent chain is (`open_dir_chain`) and the leaf is a
    socket (not a link) owned by `owners`, not group/other-writable.

    One exception (plan 19.2, F-1): a root-owned socket of group `trusted_gid` with mode 0660 (no other bits), no
    POSIX ACL, on Linux, whose group's every member (supplementary and primary-gid) is in `tcb_uids`. Returns True
    when that exception was used (the caller must then also verify the connected peer is uid 0), else False."""
    parts = _split(path)
    if not parts:
        raise _unsafe("not_socket", "not a socket", path)
    owners = _default_owners() if owners is None else frozenset(owners)
    parent = "/" + "/".join(parts[:-1])
    dfd = open_dir_chain(parent, owners=owners, allow_sticky=allow_sticky)
    try:
        try:
            st = os.lstat(parts[-1], dir_fd=dfd)
        except FileNotFoundError:
            raise _unsafe("missing", "no such socket", path, path) from None
    finally:
        os.close(dfd)
    if stat.S_ISLNK(st.st_mode):
        raise _unsafe("symlink", "symlink where a socket is expected", path, path)
    if not stat.S_ISSOCK(st.st_mode):
        raise _unsafe("not_socket", "not a socket", path, path)
    if st.st_uid not in owners:
        raise _unsafe("owner", "socket owned by uid %d" % st.st_uid, path, path)
    if not st.st_mode & 0o022:
        return False
    mode = "socket is group/other-writable (mode %04o)" % (st.st_mode & 0o7777)
    if st.st_mode & 0o002 or trusted_gid is None:
        raise _unsafe("mode", mode, path, path)
    if not (platform or sys.platform).startswith("linux"):
        raise _unsafe("group_unsupported", mode + "; a trusted group is Linux only", path, path)
    if st.st_uid != 0:
        raise _unsafe("group_owner", mode + "; the socket is not owned by root", path, path)
    if st.st_gid != trusted_gid:
        raise _unsafe("group_mismatch", mode + "; gid %d is not the trusted group" % st.st_gid, path, path)
    if st.st_mode & 0o7777 != 0o660:
        raise _unsafe("group_mode", mode + "; only 0660 is accepted for a trusted group", path, path)
    if _acl_present(path, xattr_lister):
        raise _unsafe("acl", "the socket carries a POSIX ACL", path, path)
    members = (group_reader or group_member_uids)(trusted_gid)
    extra = sorted(set(members) - set(tcb_uids))
    if extra:
        raise _unsafe("group_member", "uids %s have access through group %d but are not recorded as trusted" % (extra, trusted_gid),
                      path, path)
    return True
