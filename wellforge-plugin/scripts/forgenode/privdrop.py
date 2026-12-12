"""The one privilege drop every forgenode path uses to become the service identity (decision A16).

`drop(sx, uid, gid)` prepares the group reading while still privileged (everything it loads is loaded then), runs
setgroups([]) -> setgid(gid) -> setuid(uid) and then proves the result: real and effective
ids are exactly uid:gid, the process credential carries no group but gid, and setuid(0) is refused with EPERM.
`forgenode.lifecycle.drop_to` (install's service-identity children) and `forgenode.bootstrap` (the LaunchDaemon's own
drop before exec) both call it, so the two paths cannot drift.

Why the order is part of the guarantee, on macOS (XNU bsd/kern/kern_prot.c, kern_credential.c):
  * setgroups() installs the list with gmuid KAUTH_UID_NONE, which sets CRF_NOMEMBERD: the credential opts out of
    the directory resolver. setgid() replaces cr_groups[0] with the egid; setuid() keeps the opt-out.
  * kauth_cred_ismember_gid() - used for mode bits, for ACL entries (via the GUID -> gid mapping) and for chown -
    then answers from cr_groups alone. Without the opt-out it asks the resolver, and a credential is granted groups
    its kernel list does not hold (observed on the host: a login credential, kernel list without 310, may chgrp 310).
  So the kernel list is only a complete bound AFTER setgroups(); that is why this function performs the whole
  sequence rather than only checking.
  * Python's os.getgroups() on macOS is getgroups$DARWIN_EXTSN: the account's DIRECTORY list (nested groups included,
    e.g. 12, 61, 100, 701 for _wellforge), unchanged by setgroups(). It is not the credential, and is never read here.
    The credential is read through libSystem's plain `getgroups` symbol, the system call.
Linux: os.getgroups() is the credential's list; that is what is read there, as before.
"""
from __future__ import annotations

import errno
import os
import sys

LIBSYSTEM = "/usr/lib/libSystem.B.dylib"
GROUPS_CAP = 16                  # XNU NGROUPS: a credential holds at most 16 groups; getgroups(16, buf) always fits


class Unverifiable(Exception):
    """The credential's group list could not be read: the drop is not verified (fail closed)."""


def _libsystem():
    import ctypes
    return ctypes.CDLL(LIBSYSTEM, use_errno=True)


class Binding:
    """libSystem's plain `getgroups`, loaded, declared and exercised once. Everything it needs (ctypes, _ctypes, the
    library) is in place once it exists; `groups()` imports and loads nothing."""

    def __init__(self, fn, ctypes_module):
        self.fn, self.ct = fn, ctypes_module
        self.buf_t = ctypes_module.c_uint32 * GROUPS_CAP

    def groups(self):
        buf = self.buf_t()
        try:
            self.ct.set_errno(0)
            n = self.fn(GROUPS_CAP, buf)
            err = self.ct.get_errno()
        except Exception as e:  # noqa: BLE001 - any failure of the call is "not verified"
            raise Unverifiable("getgroups failed: %s: %s" % (type(e).__name__, e)) from None
        if not isinstance(n, int) or n < 0 or n > GROUPS_CAP:
            raise Unverifiable("getgroups returned %r (errno %d)" % (n, err))
        return sorted(int(g) for g in buf[:n])


def bind(*, lib=None):
    """The Binding (macOS). Call it while privileged and BEFORE the drop: after it, the interpreter's own tree may be
    unreachable (a root-only staging directory), so nothing may be imported or loaded then (A16)."""
    try:
        import ctypes
        fn = (lib if lib is not None else _libsystem()).getgroups   # the plain symbol: the system call
        fn.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint32)]  # int getgroups(int, gid_t *); gid_t = uint32
        fn.restype = ctypes.c_int
        b = Binding(fn, ctypes)
    except (ImportError, OSError, AttributeError, TypeError) as e:
        raise Unverifiable("libSystem getgroups unavailable: %s: %s" % (type(e).__name__, e)) from None
    b.groups()                                   # exercised now, so its first real use needs nothing new
    return b


def kernel_groups(platform=None, *, lib=None, getgroups=os.getgroups):
    """The process credential's supplementary groups, sorted (binds on the spot; the drop uses GroupReader)."""
    platform = sys.platform if platform is None else platform
    if platform != "darwin":
        return sorted(getgroups())
    return bind(lib=lib).groups()


class GroupReader:
    """The credential's groups for `drop`: `prepare()` before the drop, `groups()` after it. On macOS `groups()` only
    calls the prepared Binding and refuses when there is none; Linux reads os.getgroups(), as before."""

    def __init__(self, platform=None, lib=None, getgroups=None):
        self.platform = sys.platform if platform is None else platform
        self.lib, self.getgroups, self.binding = lib, getgroups or os.getgroups, None

    def prepare(self):
        if self.platform == "darwin" and self.binding is None:
            self.binding = bind(lib=self.lib)

    def groups(self):
        if self.platform != "darwin":
            return sorted(self.getgroups())
        if self.binding is None:
            raise Unverifiable("the getgroups binding was not prepared before the drop")
        return self.binding.groups()


class GroupSeams:
    """`prepare_groups` / `kernel_groups` for a seams object (lifecycle's RealSeams, bootstrap's RealSeams)."""
    group_reader = None

    def _reader(self):
        if self.group_reader is None:
            self.group_reader = GroupReader()
        return self.group_reader

    def prepare_groups(self):
        self._reader().prepare()

    def kernel_groups(self):
        return self._reader().groups()


class RealSeams(GroupSeams):
    """The real calls `drop` needs (lifecycle uses these; bootstrap passes its own seams with the same names)."""
    setgroups = staticmethod(os.setgroups)
    setgid = staticmethod(os.setgid)
    setuid = staticmethod(os.setuid)
    getuid = staticmethod(os.getuid)
    geteuid = staticmethod(os.geteuid)
    getgid = staticmethod(os.getgid)
    getegid = staticmethod(os.getegid)

    def __init__(self, reader=None):
        self.group_reader = reader


REAL = RealSeams()


def drop(sx, uid, gid):
    """Prepare the group reading, then setgroups([]) -> setgid -> setuid, then `verify`. None when the drop is proven,
    else (reason, detail). A preparation failure is reported before any identity call."""
    try:
        sx.prepare_groups()
    except Unverifiable as e:
        return "groups_unverifiable", {"uid": uid, "gid": gid, "stage": "before_drop", "why": str(e)}
    try:
        sx.setgroups([])
        sx.setgid(gid)
        sx.setuid(uid)
    except OSError as e:
        return "drop_failed", {"uid": uid, "gid": gid, "errno": e.errno}
    return verify(sx, uid, gid)


def verify(sx, uid, gid):
    """Only meaningful right after setgroups([]) in the same process (see the module doc); `drop` guarantees that."""
    ids = [sx.getuid(), sx.geteuid(), sx.getgid(), sx.getegid()]
    detail = {"uid": uid, "gid": gid, "ids": ids}
    if ids != [uid, uid, gid, gid]:
        return "ids_after_drop", detail
    try:
        groups = sx.kernel_groups()
    except Unverifiable as e:
        detail["why"] = str(e)
        return "groups_unverifiable", detail
    detail["groups"] = groups
    if not set(groups) <= {gid}:
        return "groups_after_drop", detail
    try:
        sx.setuid(0)
    except OSError as e:
        if e.errno == errno.EPERM:
            return None
        detail["errno"] = e.errno
        return "setuid_root_errno", detail
    return "setuid_root_succeeded", detail
