"""The one privilege drop every forgenode path uses to become the service identity (decision A16).

`drop(sx, uid, gid)` runs setgroups([]) -> setgid(gid) -> setuid(uid) and then proves the result: real and effective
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


def kernel_groups(platform=None, *, lib=None, getgroups=os.getgroups):
    """The process credential's supplementary groups, sorted. Raises Unverifiable when they cannot be read."""
    platform = sys.platform if platform is None else platform
    if platform != "darwin":
        return sorted(getgroups())
    try:
        import ctypes
        fn = (lib if lib is not None else _libsystem()).getgroups   # the plain symbol: the system call
        fn.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint32)]  # int getgroups(int, gid_t *); gid_t = uint32
        fn.restype = ctypes.c_int
        buf = (ctypes.c_uint32 * GROUPS_CAP)()
        ctypes.set_errno(0)
        n = fn(GROUPS_CAP, buf)
        err = ctypes.get_errno()
    except (ImportError, OSError, AttributeError, TypeError) as e:
        raise Unverifiable("libSystem getgroups unavailable: %s" % type(e).__name__) from None
    if not isinstance(n, int) or n < 0 or n > GROUPS_CAP:
        raise Unverifiable("getgroups returned %r (errno %d)" % (n, err))
    return sorted(int(g) for g in buf[:n])


class RealSeams:
    """The real calls `drop` needs (lifecycle uses these; bootstrap passes its own seams with the same names)."""
    setgroups = staticmethod(os.setgroups)
    setgid = staticmethod(os.setgid)
    setuid = staticmethod(os.setuid)
    getuid = staticmethod(os.getuid)
    geteuid = staticmethod(os.geteuid)
    getgid = staticmethod(os.getgid)
    getegid = staticmethod(os.getegid)
    kernel_groups = staticmethod(kernel_groups)


REAL = RealSeams()


def drop(sx, uid, gid):
    """setgroups([]) -> setgid -> setuid, then `verify`. None when the drop is proven, else (reason, detail)."""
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
