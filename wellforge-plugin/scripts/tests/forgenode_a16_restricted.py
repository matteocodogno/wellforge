"""A16 regression harness: the service-identity child with NOTHING importable after the drop.

On the host, install runs from the root-only staging directory (`incoming/`, 0700): once a child has dropped to the
service uid, no module can be loaded from the interpreter's or the release's tree. Here, the moment `setuid(<service
uid>)` happens, a meta-path finder that refuses every import goes first; modules already in `sys.modules` stay usable,
exactly as in the forked child. Identity calls are faked (no privilege is needed); the group reading, the drop, the
child plumbing and the step-25 provisioning are the product's own code.

Run in a FRESH interpreter (so `ctypes` is loaded only if the code under test loads it):
    python -I -S -B forgenode_a16_restricted.py <scripts dir> lifecycle|bootstrap|lima <work dir>
Prints one JSON object. The libSystem symbol is a stand-in (CI is Linux); `import ctypes`, the declaration and the
buffer are real. The parent imports are the installer's before step 25 (the CLI, install, lifecycle; `CF.validate`'s
slot check imports forgeworker.credentials and with it the forgeworker package, forgeworker.node included)."""
import errno
import importlib.abc
import json
import os
import sys

scripts, mode, work = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, scripts)
from forgenode import privdrop as PD  # noqa: E402
if mode == "lima":                                   # what `forge-node.py lima-launch` loads: the CLI, then limalaunch
    from forgenode import cli  # noqa: F401
    from forgenode import limalaunch as LL
else:
    from forgenode import bootstrap as B
    from forgenode import cli  # noqa: F401,F811
    from forgenode import install as IN
    from forgenode import lifecycle as LC
    import forgeworker.credentials  # noqa: F401

SVC = 309
pre = {m: m in sys.modules for m in ("ctypes", "forgeworker.node")}


class Blocked(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        raise ModuleNotFoundError("No module named %r (unreachable after the drop)" % name, name=name)


class StandIn:
    """libSystem's getgroups: fills [SVC]. Holds no import of its own."""
    def __init__(self):
        self.argtypes = self.restype = None

    def __call__(self, size, buf):
        buf[0] = SVC
        return 1


class Lib:
    def __init__(self):
        self.getgroups = StandIn()


PD._libsystem = lambda: Lib()                       # the symbol only; everything else is the product's path


class Ident:
    """Fake identity calls; prepares and reads the groups through `src` (the product's real seams)."""
    def __init__(self, src):
        self.src, self.uid, self.gid = src, 0, 0

    def prepare_groups(self):
        f = getattr(self.src, "prepare_groups", None)
        if f is not None:
            f()

    def kernel_groups(self):
        return self.src.kernel_groups()

    def setgroups(self, g):
        pass

    def setgid(self, g):
        self.gid = g

    def setuid(self, u):
        if u == 0 and self.uid != 0:
            raise OSError(errno.EPERM, "Operation not permitted")
        self.uid = u
        if u != 0:
            sys.meta_path.insert(0, Blocked())      # the transition: nothing new is loadable from here on

    def getuid(self):
        return self.uid

    geteuid = getuid

    def getgid(self):
        return self.gid

    getegid = getgid

    # bootstrap's post-drop calls
    def open_devnull(self):
        return 0

    def fd_bound(self):
        return 64

    def closerange(self, a, b):
        pass

    def dup2(self, a, b):
        pass

    def close(self, fd):
        pass

    def execve(self, path, argv, env):
        self.execed = path

    def stderr(self, text):
        self.line = text


def darwin_reader(seams):
    if hasattr(PD, "GroupReader"):                   # the drop's reader, on the macOS branch on every platform
        seams.group_reader = PD.GroupReader(platform="darwin")
    return seams


class Layers:                                        # Linux has no DarwinLayers; the macOS run uses the real ones
    def physical_host(self):
        return "STAND-IN-HOST"

    def os_install(self):
        return "STAND-IN-OS"


out = {"parent_loaded": pre}
if mode == "lifecycle":
    state = os.path.join(work, "state")
    os.mkdir(state, 0o700)
    disk = os.path.join(work, "disk")
    open(disk, "wb").close()
    args = {"state_dir": state, "service_uid": SVC, "service_gid": SVC, "operator_uid": 501, "interpreter": sys.executable,
            "git": "/usr/bin/git", "git_exec_path": None, "vm_disk": disk, "authorized_by": "a16 regression"}
    reader = None if sys.platform == "darwin" else Layers()
    os.geteuid = lambda: 0                           # lifecycle.drop_to takes the root branch
    PD.REAL = Ident(darwin_reader(PD.REAL))
    try:
        kw = {"reader": reader, "owners": {0, os.getuid()}, "allow_sticky": True}   # test-root ownership only
        if hasattr(IN, "provision_in_child"):        # the composition RealExecutor._do_provision_node runs
            IN.provision_in_child(args, **kw)
        else:                                        # the pre-A16 executor's composition
            LC.call_as_service(SVC, SVC, lambda: IN.provision_or_match(args, **kw))
        out["result"] = "provisioned"
    except Exception as e:  # noqa: BLE001
        d = getattr(e, "detail", None) or {}
        out["result"] = {"code": getattr(e, "code", type(e).__name__), "message": str(e)[:300],
                         "reason": d.get("reason"), "why": d.get("why"), "child": d.get("child")}
    out["node_json"] = os.path.exists(os.path.join(state, "node.json"))
elif mode == "bootstrap":
    sx = Ident(darwin_reader(B.RealSeams()))
    rc = B._drop_and_exec(sx, SVC, SVC, ["/x"], None)
    out["result"] = "exec" if getattr(sx, "execed", None) else "refused rc=%s %s" % (rc, getattr(sx, "line", "").strip())
elif mode == "lima":
    # The launcher's post-drop path with its REAL service-log opening (forgeworker.fs) and the real group reader; the
    # descriptors and exec are recorded (Ident). Nothing is importable once setuid(<service uid>) has happened.
    logs = os.path.join(work, "logs")
    os.mkdir(logs, 0o700)

    class LimaIdent(Ident):
        open_service_log = staticmethod(LL.RealSeams.open_service_log)
        fd_bound = staticmethod(LL.RealSeams.fd_bound)        # the real bound: no import after the drop (review)

        def set_inheritable(self, fd, flag):
            pass

        def open_devnull(self):
            return 9

    sx = LimaIdent(darwin_reader(LL.RealSeams()))   # the test tree is the test user's: fs's default owners {0, euid}
    try:
        rc = LL.drop_and_exec(sx, SVC, SVC, ["/x", "start"], {"HOME": "/h"}, logs)
        out["result"] = "exec" if getattr(sx, "execed", None) else "refused rc=%s %s" % (rc, getattr(sx, "line", "").strip())
    except Exception as e:  # noqa: BLE001
        out["result"] = "%s: %s" % (type(e).__name__, str(e)[:300])
print(json.dumps(out, sort_keys=True))
