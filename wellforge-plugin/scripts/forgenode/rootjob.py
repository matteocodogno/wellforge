"""What the two macOS root LaunchDaemon entry points share (decisions A6, A16, A18): `bootstrap` (dev.wellforge.node:
credential hand-off, drop, exec the service) and `lima-launch` (dev.wellforge.lima: drop, exec limactl).

Both start as root from the protected release, decide everything from root-owned inputs (the configuration, the account
database, the release record), drop through `forgenode.privdrop.drop` and exec a fixed argv with a fixed environment.
This module holds the identity pre-check, the interpreter check and the real OS calls both use; it imports nothing that
retrieves a credential (bootstrap adds that itself).
"""
from __future__ import annotations

import grp
import os
import pwd
import resource                           # imported as root: fd_bound runs after the drop, when nothing may be loaded
import sys

from . import config as CF
from . import privdrop as PD

ADMIN_GROUP = "admin"
_FD_FALLBACK_BOUND = 65536


class RootSeams(PD.GroupSeams):
    """The real OS calls a root entry point needs. Every method is the plain call; nothing here decides anything."""
    root = ""
    platform = sys.platform

    @property
    def executable(self):
        return sys.executable

    realpath = staticmethod(os.path.realpath)
    geteuid = staticmethod(os.geteuid)
    getuid = staticmethod(os.getuid)
    getgid = staticmethod(os.getgid)
    getegid = staticmethod(os.getegid)
    # prepare_groups / kernel_groups: PD.GroupSeams, prepared before the drop and read after it (A16)
    setgroups = staticmethod(os.setgroups)
    setgid = staticmethod(os.setgid)
    setuid = staticmethod(os.setuid)
    getpwnam = staticmethod(pwd.getpwnam)
    getgrnam = staticmethod(grp.getgrnam)
    getgrgid = staticmethod(grp.getgrgid)
    close = staticmethod(os.close)
    dup2 = staticmethod(os.dup2)
    set_inheritable = staticmethod(os.set_inheritable)
    closerange = staticmethod(os.closerange)
    execve = staticmethod(os.execve)
    _exit = staticmethod(os._exit)

    @staticmethod
    def load_config(path):
        return CF.load(path, owners=(0,))

    @staticmethod
    def open_devnull():
        return os.open("/dev/null", os.O_RDWR)

    @staticmethod
    def fd_bound():
        # macOS closerange needs a real upper bound: the soft RLIMIT_NOFILE (RLIM_INFINITY is not a usable number).
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        for v in (soft, hard):
            if v != resource.RLIM_INFINITY and 0 < v <= 1 << 20:
                return int(v)
        return _FD_FALLBACK_BOUND

    @staticmethod
    def stderr(text):
        try:
            os.write(2, text.encode("utf-8", "replace"))
        except OSError:
            pass


def precheck(sx, cfg):
    """None, or why dropping to the configured identity cannot work (B4: decided before anything else is done). The ids
    come from the account database and must equal the root-owned configuration's; never from service-owned state (B3)."""
    svc = cfg["service"]
    try:
        pw = sx.getpwnam(svc["user"])
    except KeyError:
        return "account_missing"
    if (pw.pw_uid, pw.pw_gid) != (svc["uid"], svc["gid"]):
        return "ids_mismatch"
    if 0 in (pw.pw_uid, pw.pw_gid):
        return "root_identity"
    try:
        sx.getgrgid(svc["gid"])
    except KeyError:
        return "group_missing"
    for gname in (ADMIN_GROUP, None):
        try:
            g = sx.getgrnam(gname) if gname else sx.getgrgid(0)
        except KeyError:
            continue
        if pw.pw_gid == g.gr_gid or svc["user"] in g.gr_mem:
            return "admin_identity"
    return None


def interpreter(sx, lay):
    """The running interpreter, if it is the layout's pinned one (a real file, not a link); else None."""
    exe = sx.executable
    prefix = lay.install_root + "/python/"
    if not isinstance(exe, str) or not exe.startswith(prefix):
        return None
    version = exe[len(prefix):].split("/", 1)[0]
    try:
        want = lay.python(version)
    except ValueError:
        return None
    return exe if exe == want and sx.realpath(exe) == exe else None
