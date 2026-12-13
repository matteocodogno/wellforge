#!/usr/bin/env python3
"""forgenode bootstrap (WF-008B T5): the macOS privileged credential bootstrap of plan §5.2 and the exits of §6.

Every OS effect goes through a recording fake (`FakeSeams`): no `security`, no setuid, no fork of a root writer, no exec.
Covered: each `security` outcome class (success, not_found, interaction_not_allowed, other, timeout/hang, oversized,
empty) -> the exact exit code and next action; the drop pre-check failing BEFORE any keychain read (B4); the drop order
setgroups -> setgid -> setuid and every verification failure; the writer's N1 ordering; the descriptors kept; no value in
any argv, environment or stderr line; no write under a service-owned path (B3); the import set. The real double fork is
exercised unprivileged with a synthetic payload. As root (Linux CI) ONE real drop to `nobody` runs in a forked child;
otherwise it prints SKIPPED (not a verification)."""
import errno
import os
import subprocess
import sys
import time
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import bootstrap as B  # noqa: E402
from forgenode import secrets as S  # noqa: E402
from forgenode import privdrop as PD  # noqa: E402
from forgenode.errors import NodeError  # noqa: E402
T.exercise_deferred_autonomous()   # A19: this suite exercises autonomous nodes and the deferred macOS paths on any host; the default refusal is pinned by its A19 cases
from forgenode.layout import Layout  # noqa: E402

C = T.Checker("forgenode-bootstrap")
ROOT = T.make_tmp()
LAY = Layout("darwin", root=ROOT)
PY = LAY.python("3.13.18+20261208")
SLOT, SLOT2 = "ANTHROPIC_API_KEY", "CODEX_API_KEY"
VAL = "wf-synthetic-" + os.urandom(16).hex()
VAL2 = "wf-synthetic-" + os.urandom(16).hex()
UID, GID = 401, 401


class Exited(BaseException):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def ok(out):
    return S.Result(0, out, b"", False, False)


SECURITY = {
    "success": lambda name: ok((VAL if name == SLOT else VAL2).encode() + b"\n"),
    "not_found": lambda name: S.Result(44, b"", b"security: SecKeychainSearchCopyNext: The specified item could not be found in the keychain.\n", False, False),
    "interaction_not_allowed": lambda name: S.Result(36, b"", b"security: User interaction is not allowed.\n", False, False),
    "other": lambda name: S.Result(1, b"", b"security: SecKeychainCopyDefault: securityd not ready\n", False, False),
    "hang": None,                                    # a real hanging child under the real bounded runner
    "oversized": lambda name: S.Result(None, b"x" * (S.MAX_VALUE + 3), b"", False, True),
    "too_large_exact": lambda name: ok(b"y" * (S.MAX_VALUE + 1) + b"\n"),
    "empty": lambda name: ok(b"\n"),
    "not_utf8": lambda name: ok(b"\xff\xfe\n"),
    "nul": lambda name: ok(b"a\0b\n"),
    "spawn_failed": lambda name: S.Result(None, b"", b"", False, False),
}


class FakeSeams:
    """Records every OS effect in `calls` (in order); behaviour is set per test."""
    root = ROOT
    platform = "darwin"

    def __init__(self, *, security="success", cfg=None, pw=None, admin_members=(), admin_gid=80, euid=0, executable=PY,
                 after_drop=None, groups_after=None, setuid0="eperm", drop_raises=None, config_error=None,
                 a_status=0, hang_timeout=0.5):
        self.calls, self.lines, self.uid, self.gid = [], [], 0, 0
        self.security, self.cfg = security, cfg if cfg is not None else T.sample_config("darwin", credentials=[
            {"name": SLOT, "purpose": "harness:claude-code"}, {"name": SLOT2, "purpose": "harness:codex"}])
        self.pw = pw if pw is not None else SimpleNamespace(pw_uid=UID, pw_gid=GID, pw_name="_wellforge")
        self.admin_members, self.admin_gid, self._euid = admin_members, admin_gid, euid
        self.executable, self.after_drop, self.groups_after = executable, after_drop, groups_after
        self.setuid0, self.drop_raises, self.config_error = setuid0, drop_raises, config_error
        self.a_status, self.hang_timeout = a_status, hang_timeout
        self.dropped = False

    def _rec(self, name, *args):
        self.calls.append((name,) + args)

    def realpath(self, p):
        return p

    def geteuid(self):
        self._rec("geteuid")
        return self.uid if self.dropped else self._euid

    def load_config(self, path):
        self._rec("load_config", path)
        if self.config_error:
            raise self.config_error
        return self.cfg

    def getpwnam(self, name):
        self._rec("getpwnam", name)
        if self.pw == "missing":
            raise KeyError(name)
        return self.pw

    def getgrnam(self, name):
        self._rec("getgrnam", name)
        if name == "admin":
            return SimpleNamespace(gr_gid=self.admin_gid, gr_mem=list(self.admin_members))
        raise KeyError(name)

    def getgrgid(self, gid):
        self._rec("getgrgid", gid)
        return SimpleNamespace(gr_gid=gid, gr_mem=[] if gid else ["root"])

    def run_security(self, argv, *, timeout):
        self._rec("security", list(argv), timeout)
        if self.security == "hang":
            return S.run_bounded(["/bin/sh", "-c", "sleep 30"], timeout=self.hang_timeout)
        return SECURITY[self.security](argv[5])

    def pipe(self):
        self._rec("pipe")
        return (7, 8)

    def set_inheritable(self, fd, flag):
        self._rec("set_inheritable", fd, flag)

    def fork(self):
        self._rec("fork")
        return 4242

    def waitpid(self, pid, opts):
        self._rec("waitpid", pid, opts)
        return pid, self.a_status

    def close(self, fd):
        self._rec("close", fd)

    def write(self, fd, data):
        self._rec("write", fd, bytes(data))
        return len(data)

    def alarm(self, s):
        self._rec("alarm", s)

    def _exit(self, code):
        self._rec("_exit", code)
        raise Exited(code)

    def setgroups(self, groups):
        self._rec("setgroups", list(groups))
        if self.drop_raises == "setgroups":
            raise OSError(errno.EPERM, "fake")

    def setgid(self, gid):
        self._rec("setgid", gid)
        if self.drop_raises == "setgid":
            raise OSError(errno.EPERM, "fake")
        self.gid = gid

    def setuid(self, uid):
        self._rec("setuid", uid)
        if uid == 0 and self.dropped:
            if self.setuid0 == "eperm":
                raise OSError(errno.EPERM, "Operation not permitted")
            if self.setuid0 == "eacces":
                raise OSError(errno.EACCES, "fake")
            self.uid = 0                               # "succeeds": the drop was not real
            return
        if self.drop_raises == "setuid":
            raise OSError(errno.EPERM, "fake")
        self.uid, self.dropped = uid, True

    def getuid(self):
        return (self.after_drop or {}).get("uid", self.uid)

    def getgid(self):
        return (self.after_drop or {}).get("gid", self.gid)

    def getegid(self):
        return (self.after_drop or {}).get("egid", self.gid)

    def prepare_groups(self):                      # the binding, before any identity call (A16)
        self._rec("prepare_groups")
        if self.groups_after == "prepare_fails":
            raise PD.Unverifiable("libSystem getgroups unavailable: fake")

    def kernel_groups(self):                       # the process credential's list (A16)
        if self.groups_after == "unverifiable":
            raise PD.Unverifiable("fake")
        return sorted(self.groups_after) if self.groups_after is not None else [self.gid]

    def getgroups(self):                           # the macOS DIRECTORY list (nested groups), as observed on the host
        return sorted({self.gid, 12, 61, 100, 701})  # (D4); never a verification input: reading it would refuse

    def open_devnull(self):
        self._rec("open", "/dev/null")
        return 9

    def dup2(self, a, b):
        self._rec("dup2", a, b)

    def fd_bound(self):
        return 256

    def closerange(self, lo, hi):
        self._rec("closerange", lo, hi)

    def execve(self, path, argv, env):
        self._rec("execve", path, list(argv), dict(env))

    def stderr(self, text):
        self.lines.append(text)

    # helpers for assertions
    def names(self):
        return [c[0] for c in self.calls]

    def first(self, name):
        return next((c for c in self.calls if c[0] == name), None)


def run(**kw):
    argv = kw.pop("argv", ["--config", LAY.node_config])
    sx = FakeSeams(**kw)
    code = B.main(argv, seams=sx)
    return code, sx


def everything(sx):
    """Every argv, environment and stderr line the bootstrap produced, as one text."""
    parts = []
    for c in sx.calls:
        if c[0] in ("security", "execve"):
            parts.append(repr(c[1:]))
    return "".join(parts) + "".join(sx.lines)


SERVICE = [PY, "-I", "-S", "-B", LAY.entry_script(T.RELEASE_ID), "service", "--config", LAY.node_config]

# ── success ────────────────────────────────────────────────────────────────────────────────────────────
code, sx = run()
ex = sx.first("execve")
C.check("success: execs the service with the payload fd", ex and ex[2], SERVICE + ["--credentials-fd", "7"])
C.check("success: the environment is empty", ex and ex[3], {})
C.check("success: the binary is the pinned interpreter", ex and ex[1], PY)
C.check("success: exactly one stderr line", len(sx.lines), 1)
C.true("success: the line names slots, never values", SLOT in sx.lines[0] and VAL not in everything(sx))
sec = [c for c in sx.calls if c[0] == "security"]
C.check("success: one fixed security argv per declared slot", [c[1] for c in sec], [S.find_argv(SLOT), S.find_argv(SLOT2)])
C.check("success: each bounded at 10 s", [c[2] for c in sec], [10.0, 10.0])
C.check("success: the pipe's read end is inheritable, the write end is not",
        [c for c in sx.calls if c[0] == "set_inheritable"], [("set_inheritable", 7, True), ("set_inheritable", 8, False)])
n = sx.names()
C.true("success: the parent reaps child A and closes its write end before the drop",
       n.index("fork") < n.index("waitpid") < n.index("setgroups") and ("close", 8) in sx.calls
       and sx.calls.index(("close", 8)) < n.index("setgroups"))
C.check("success: drop order setgroups([]) -> setgid -> setuid",
        [c for c in sx.calls if c[0] in ("setgroups", "setgid", "setuid")][:3],
        [("setgroups", []), ("setgid", GID), ("setuid", UID)])
C.check("success: verified by setuid(0) failing with EPERM", [c for c in sx.calls if c[0] == "setuid"][-1], ("setuid", 0))
C.check("success: stdin becomes /dev/null", [c for c in sx.calls if c[0] in ("open", "dup2")], [("open", "/dev/null"), ("dup2", 9, 0)])
C.check("success: every descriptor but 0, 1, 2 and the payload fd is closed",
        [c for c in sx.calls if c[0] == "closerange"], [("closerange", 3, 7), ("closerange", 8, 256)])
C.true("success: the descriptors are handled after the drop and before the exec",
       n.index("setuid") < n.index("closerange") < n.index("execve"))
C.check("B3: the only path the bootstrap opens is /dev/null (it writes no file)",
        [c for c in sx.calls if c[0] in ("open", "load_config")], [("load_config", LAY.node_config), ("open", "/dev/null")])
code, sx = run(argv=[])
C.check("success without --config uses the fixed path", sx.first("execve") is not None, True)

# ── the writer (grandchild B) and child A ────────────────────────────────────────────────────────────
sx = FakeSeams()
try:
    B._writer(sx, 7, 8, b"PAYLOAD")
except Exited as e:
    C.check("writer: exits 0", e.code, 0)
C.check("writer: closes the read end FIRST (N1), then alarm(30), write, close, _exit",
        sx.calls, [("close", 7), ("alarm", 30), ("write", 8, b"PAYLOAD"), ("close", 8), ("_exit", 0)])


class FailingWrite(FakeSeams):
    def write(self, fd, data):
        raise BrokenPipeError(errno.EPIPE, "fake")


sx = FailingWrite()
try:
    B._writer(sx, 7, 8, b"PAYLOAD")
except Exited as e:
    C.check("writer: a dead reader (EPIPE) exits 1, silently", (e.code, sx.lines), (1, []))
code, sx = run(a_status=256)
C.check("handoff: child A failing is transient (75), nothing is exec'd", (code, sx.first("execve"), sx.first("setuid")), (75, None, None))

# ── security outcome classes ────────────────────────────────────────────────────────────────────────────
REFUSED = SERVICE + ["--refused", "credential_unavailable"]
for cls, want_reason in (("not_found", "not_found"), ("interaction_not_allowed", "interaction_not_allowed"),
                         ("oversized", "too_large"), ("too_large_exact", "too_large"), ("empty", "empty"),
                         ("not_utf8", "not_utf8"), ("nul", "nul")):
    code, sx = run(security=cls)
    ex = sx.first("execve")
    C.check("%s: permanent -> drop and exec service --refused credential_unavailable" % cls, ex and ex[2], REFUSED)
    C.check("%s: no payload pipe, no writer" % cls, (sx.first("pipe"), sx.first("fork")), (None, None))
    C.check("%s: no descriptor kept beyond 0-2" % cls, [c for c in sx.calls if c[0] == "closerange"], [("closerange", 3, 256)])
    C.check("%s: drop order before the exec" % cls, [c[0] for c in sx.calls if c[0] in ("setgroups", "setgid", "setuid", "execve")],
            ["setgroups", "setgid", "setuid", "setuid", "execve"])
    C.true("%s: one line with the slot and reason" % cls,
           len(sx.lines) == 1 and "reason=%s" % want_reason in sx.lines[0] and "slot=%s" % SLOT in sx.lines[0])
    C.check("%s: the first slot's failure stops the retrieval" % cls, len([c for c in sx.calls if c[0] == "security"]), 1)
for cls in ("other", "spawn_failed"):
    code, sx = run(security=cls)
    C.check("%s: transient -> exit 75, no drop, no exec" % cls, (code, sx.first("setgroups"), sx.first("execve")), (75, None, None))
    C.true("%s: one transient line" % cls, len(sx.lines) == 1 and sx.lines[0].startswith("wellforge-node bootstrap: transient"))
t0 = time.monotonic()
code, sx = run(security="hang")
C.check("hang: a security that never answers is transient (75) within its bound", (code, sx.first("execve")), (75, None))
C.true("hang: bounded", time.monotonic() - t0 < 5)
C.true("hang: reason timeout", "reason=timeout" in sx.lines[0])
C.check("the production bound is 10 s", B.SECURITY_TIMEOUT, 10.0)

# ── drop pre-check (B4): before any keychain read, exit 0, one line ────────────────────────────────────
prechecks = {
    "account missing": dict(pw="missing"),
    "uid differs from the config": dict(pw=SimpleNamespace(pw_uid=499, pw_gid=GID)),
    "gid differs from the config": dict(pw=SimpleNamespace(pw_uid=UID, pw_gid=20)),
    "member of admin": dict(admin_members=("_wellforge",)),
    "primary group admin": dict(admin_gid=GID),
    "not root": dict(euid=501),
    "interpreter outside the layout": dict(executable="/usr/bin/python3"),
    "interpreter not the pinned real file": dict(executable=LAY.install_root + "/python/3.13.18+20261208/bin/python3"),
    "config refused": dict(config_error=NodeError("install_unsafe", "fake", detail={"reason": "owner"})),
    "config for another platform": dict(cfg=T.sample_config("linux")),
    "wrong argv": dict(argv=["--config", "/tmp/evil.json"]),
}
for desc, kw in prechecks.items():
    code, sx = run(**kw)
    C.check("pre-check %s: exit 0" % desc, code, 0)
    C.check("pre-check %s: no keychain read, no drop, no exec" % desc,
            [c[0] for c in sx.calls if c[0] in ("security", "setgroups", "setuid", "execve", "pipe", "fork")], [])
    C.check("pre-check %s: exactly one stderr line" % desc, len(sx.lines), 1)
code, sx = run()
C.true("the account check happens before the first keychain read",
       sx.names().index("getpwnam") < sx.names().index("security"))
sx = FakeSeams()
sx.platform = "linux"
C.check("not macOS: exit 0, nothing else", (B.main([], seams=sx), sx.calls), (0, []))
# A19: with the production table (Linux only) the macOS bootstrap refuses before any account, keychain or drop call
for env in ({}, {"WELLFORGE_AUTONOMOUS_MACOS": "1", "WELLFORGE_PLATFORM": "linux"}):
    saved = dict(os.environ)
    os.environ.update(env)
    try:
        with T.autonomous_platforms("linux"):
            code, sx = run()
    finally:
        os.environ.clear()
        os.environ.update(saved)
    tag = "A19%s" % (" (environment cannot re-enable)" if env else "")
    C.check("%s: macOS refused, exit 0, no call at all" % tag, (code, sx.calls), (0, []))
    C.check("%s: one line: unsupported_platform autonomous_deferred" % tag, sx.lines,
            ["wellforge-node bootstrap: refused code=unsupported_platform reason=autonomous_deferred\n"])

# ── drop failures and verification (exit 0, a line, never an exec) ──────────────────────────────────────
drops = {
    "setgroups fails": dict(drop_raises="setgroups"),
    "setgid fails": dict(drop_raises="setgid"),
    "setuid fails": dict(drop_raises="setuid"),
    "uid not dropped": dict(after_drop={"uid": 0}),
    "gid not dropped": dict(after_drop={"gid": 0}),
    "egid not dropped": dict(after_drop={"egid": 0}),
    "a supplementary group remains (admin)": dict(groups_after=[GID, 80]),
    "setuid(0) succeeds": dict(setuid0="succeeds"),
    "setuid(0) fails with another errno": dict(setuid0="eacces"),
    "the credential's groups cannot be read": dict(groups_after="unverifiable"),
    "the getgroups binding cannot be prepared": dict(groups_after="prepare_fails"),
    "a directory-only group is in the credential (701)": dict(groups_after=[GID, 701]),
    "everyone is in the credential (12)": dict(groups_after=[GID, 12]),
}
for desc, kw in drops.items():
    for path in ("success", "not_found"):
        code, sx = run(security=path, **kw)
        C.check("drop %s (%s path): exit 0, no exec" % (desc, path), (code, sx.first("execve")), (0, None))
        C.true("drop %s (%s path): a refusal line" % (desc, path), sx.lines[-1].startswith("wellforge-node bootstrap: refused"))
code, sx = run(groups_after=[])
C.check("an empty group list after the drop is accepted", sx.first("execve") is not None, True)
code, sx = run()
C.check("A16 host regression: directory list [12,61,100,701,gid], credential [gid] -> exec", sx.first("execve") is not None, True)
C.true("A16: setgroups([]) precedes setgid and setuid (the resolver opt-out comes first)",
       sx.names().index("setgroups") < sx.names().index("setgid") < sx.names().index("setuid"))
C.true("A16: the binding is prepared before any identity call", sx.names().index("prepare_groups") < sx.names().index("setgroups"))
code, sx = run(groups_after="prepare_fails")
C.check("A16: a binding that cannot be prepared refuses with no identity call and no exec",
        ("setgroups" in sx.names(), "setgid" in sx.names(), "setuid" in sx.names(), sx.first("execve")), (False, False, False, None))
C.true("... one refusal line naming groups_unverifiable", sx.lines[-1].rstrip().endswith("code=identity_conflict reason=groups_unverifiable"))


class ExecFails(FakeSeams):
    def execve(self, path, argv, env):
        raise OSError(errno.ENOENT, "fake")


sx = ExecFails()
C.check("exec failure: internal (70)", B.main([], seams=sx), 70)

# ── no value anywhere ───────────────────────────────────────────────────────────────────────────────────
for cls in SECURITY:
    if cls != "hang":
        code, sx = run(security=cls)
        C.true("%s: no value in any argv, environment or stderr line" % cls,
               VAL not in everything(sx) and VAL2 not in everything(sx))


class Boom(FakeSeams):
    def getgrgid(self, gid):
        raise RuntimeError("unexpected " + VAL)


sx = Boom()
C.check("an unexpected exception: internal (70), no traceback, no message echoed", (B.main([], seams=sx), len(sx.lines)), (70, 1))
C.true("  the line does not quote the exception", VAL not in sx.lines[0])

# ── the real double fork, unprivileged (synthetic payload) ──────────────────────────────────────────────
payload = S.encode_payload({SLOT: VAL})
r = B._handoff(B.RealSeams(), payload)
C.true("real handoff: returns an inheritable read end", r is not None and os.get_inheritable(r))
v = S.Vault.from_fd(r, names=[SLOT], timeout=5.0)
C.check("real handoff: the grandchild wrote the exact payload", v.environ([SLOT]).get(SLOT), VAL)
try:
    os.waitpid(-1, os.WNOHANG)
    C.check("real handoff: child A was reaped (no zombie child left)", "a child remains", "no child")
except ChildProcessError:
    C.check("real handoff: child A was reaped (no zombie child left)", "no child", "no child")

# ── import discipline: the root bootstrap loads only what it needs ───────────────────────────────────────
SCRIPTS = os.path.dirname(HERE)
probe = ("import sys; sys.path.insert(0, %r); import forgenode.bootstrap; "
         "print(' '.join(sorted(m for m in sys.modules if m.split('.')[0] in ('forgenode', 'forgeworker', 'forgerun'))))" % SCRIPTS)
out = subprocess.run([sys.executable, "-I", "-S", "-c", probe], capture_output=True, text=True, timeout=60)
C.check("import: bootstrap loads only forgenode.{config,errors,layout,privdrop,rootjob,scope,secrets} and the one "
        "forgeworker.support file (A19, without the forgeworker package)", out.stdout.split(),
        ["forgenode", "forgenode.bootstrap", "forgenode.config", "forgenode.errors", "forgenode.layout", "forgenode.privdrop",
         "forgenode.rootjob", "forgenode.scope", "forgenode.secrets", "forgeworker.support"])

# ── ONE real drop, as root only (Linux CI) ─────────────────────────────────────────────────────────────
if os.geteuid() == 0:
    import pwd
    nobody = pwd.getpwnam("nobody")
    rr, ww = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(rr)
        res = "error"
        try:
            sx = B.RealSeams()
            why = PD.drop(sx, nobody.pw_uid, nobody.pw_gid)
            res = "%s|%d,%d,%d,%d|%s" % (why, os.getuid(), os.geteuid(), os.getgid(), os.getegid(),
                                         ",".join(str(g) for g in PD.kernel_groups()))
        except BaseException as e:  # noqa: BLE001
            res = "exception:%s" % type(e).__name__
        os.write(ww, res.encode())
        os._exit(0)
    os.close(ww)
    data = b""
    while True:
        chunk = os.read(rr, 4096)
        if not chunk:
            break
        data += chunk
    os.close(rr)
    os.waitpid(pid, 0)
    why, ids, groups = (data.decode().split("|") + ["", ""])[:3]
    C.check("REAL drop as root: verification passes (setuid(0) -> EPERM)", why, "None")
    C.check("REAL drop as root: uid/euid/gid/egid", ids, "%d,%d,%d,%d" % (nobody.pw_uid, nobody.pw_uid, nobody.pw_gid, nobody.pw_gid))
    C.true("REAL drop as root: groups within {gid}", set(filter(None, groups.split(","))) <= {str(nobody.pw_gid)})
else:
    print("SKIPPED: not a verification (the real privilege drop needs euid 0; it runs in Linux CI as root)")

T.cleanup(ROOT)
# ── A16: the shared drop (forgenode.privdrop), used by bootstrap and lifecycle ──────────────────────────
import ctypes  # noqa: E402


class GG:
    """libSystem's plain getgroups, faked: fills the buffer with `groups`, or returns `ret`."""
    def __init__(self, groups=(), ret=None):
        self.groups, self.ret, self.argtypes, self.restype, self.size = list(groups), ret, None, None, None

    def __call__(self, size, buf):
        self.size = size
        if self.ret is not None:
            return self.ret
        for i, g in enumerate(self.groups):
            buf[i] = g
        return len(self.groups)


class Lib:
    def __init__(self, fn):
        self.getgroups = fn


fn = GG([309])
C.check("kernel_groups (darwin): the credential's list via libSystem getgroups", PD.kernel_groups("darwin", lib=Lib(fn)), [309])
C.check("kernel_groups: ABI declared (int, gid_t *) -> int, gid_t = uint32",
        (fn.argtypes, fn.restype), ([ctypes.c_int, ctypes.POINTER(ctypes.c_uint32)], ctypes.c_int))
C.check("kernel_groups: bounded buffer of NGROUPS (16)", fn.size, 16)
C.check("kernel_groups: sorted, full capacity", PD.kernel_groups("darwin", lib=Lib(GG(range(16, 0, -1)))), list(range(1, 17)))
for desc, lib in (("returns -1", Lib(GG(ret=-1))), ("returns more than the buffer", Lib(GG(ret=17))),
                  ("symbol missing", SimpleNamespace())):
    try:
        PD.kernel_groups("darwin", lib=lib)
        C.check("kernel_groups unverifiable: %s" % desc, "returned", "Unverifiable")
    except PD.Unverifiable:
        C.check("kernel_groups unverifiable: %s" % desc, "Unverifiable", "Unverifiable")
_saved = PD._libsystem
PD._libsystem = lambda: (_ for _ in ()).throw(OSError("no such library"))
try:
    PD.kernel_groups("darwin")
    C.check("kernel_groups unverifiable: libSystem cannot be loaded", "returned", "Unverifiable")
except PD.Unverifiable:
    C.check("kernel_groups unverifiable: libSystem cannot be loaded", "Unverifiable", "Unverifiable")
finally:
    PD._libsystem = _saved


class Untouched:
    def __getattr__(self, name):
        raise AssertionError("libSystem touched on linux")


C.check("linux unchanged: os.getgroups() is the credential's list, libSystem never loaded",
        PD.kernel_groups("linux", lib=Untouched(), getgroups=lambda: [5, 3]), [3, 5])
if sys.platform == "darwin":
    real = PD.kernel_groups()
    C.true("REAL darwin: the credential's list holds the egid (cr_groups[0]) and only ints",
           os.getegid() in real and all(isinstance(g, int) for g in real))


class Host:
    """The macOS host after the drop, as D4 observed it (window 2026-12-12): directory list [12,61,100,309,701]
    (what os.getgroups() returns), credential list [309], setuid(0) -> EPERM."""
    def __init__(self, uid=309, gid=309, kernel=(309,), ids=None, setuid0="eperm", fail=None):
        self.prepared = False
        self.uid0, self.gid0, self.kernel, self.ids, self.setuid0, self.fail = uid, gid, kernel, ids, setuid0, fail
        self.calls, self.uid, self.gid = [], 0, 0

    def prepare_groups(self):
        self.calls.append(("prepare_groups",))
        if self.fail == "prepare":
            raise PD.Unverifiable("libSystem getgroups unavailable: fake")
        self.prepared = True

    def setgroups(self, g):
        self.calls.append(("setgroups", list(g)))
        if self.fail == "setgroups":
            raise OSError(errno.EPERM, "fake")

    def setgid(self, g):
        self.calls.append(("setgid", g))
        self.gid = g

    def setuid(self, u):
        self.calls.append(("setuid", u))
        if u == 0 and self.uid != 0:
            if self.setuid0 == "eperm":
                raise OSError(errno.EPERM, "Operation not permitted")
            if self.setuid0 == "eacces":
                raise OSError(errno.EACCES, "fake")
        self.uid = u

    def getuid(self):
        return (self.ids or [self.uid] * 4)[0]

    def geteuid(self):
        return (self.ids or [self.uid] * 4)[1]

    def getgid(self):
        return (self.ids or [0, 0, self.gid, self.gid])[2]

    def getegid(self):
        return (self.ids or [0, 0, self.gid, self.gid])[3]

    def getgroups(self):
        return [12, 61, 100, 309, 701]

    def kernel_groups(self):
        if self.kernel is None:
            raise PD.Unverifiable("fake")
        return sorted(self.kernel)


h = Host()
C.check("A16 host regression (D4): directory [12,61,100,309,701], credential [309] -> drop proven", PD.drop(h, 309, 309), None)
C.check("A16: the order is prepare -> setgroups([]) -> setgid -> setuid -> setuid(0) probe", h.calls,
        [("prepare_groups",), ("setgroups", []), ("setgid", 309), ("setuid", 309), ("setuid", 0)])
C.check("the directory list alone would have refused it (the pre-A16 check)", set(h.getgroups()) <= {309}, False)
for desc, host, reason in (
        ("an unexpected credential group (admin 80)", Host(kernel=(309, 80)), "groups_after_drop"),
        ("a directory-only group in the credential (701): no tolerance", Host(kernel=(309, 701)), "groups_after_drop"),
        ("everyone (12) in the credential: no tolerance (A7 retired)", Host(kernel=(309, 12)), "groups_after_drop"),
        ("the credential's groups cannot be read", Host(kernel=None), "groups_unverifiable"),
        ("ids not dropped (euid 0)", Host(ids=[309, 0, 309, 309]), "ids_after_drop"),
        ("egid not dropped", Host(ids=[309, 309, 309, 0]), "ids_after_drop"),
        ("setuid(0) succeeds: root regained", Host(setuid0="succeeds"), "setuid_root_succeeded"),
        ("setuid(0) fails with another errno", Host(setuid0="eacces"), "setuid_root_errno"),
        ("setgroups fails", Host(fail="setgroups"), "drop_failed")):
    why = PD.drop(host, 309, 309)
    C.check("A16 refuses: %s" % desc, why and why[0], reason)
why = PD.drop(Host(kernel=(309, 80)), 309, 309)
C.check("A16 refusal detail: safe ids and the credential's groups only", why[1],
        {"uid": 309, "gid": 309, "ids": [309, 309, 309, 309], "groups": [80, 309]})
h = Host(fail="setgroups")
PD.drop(h, 309, 309)
C.check("setgroups fails: setgid/setuid never run", h.calls, [("prepare_groups",), ("setgroups", [])])
h = Host(fail="prepare")
why = PD.drop(h, 309, 309)
C.check("A16 preparation failure: reported before any identity call", (why[0], why[1].get("stage"), h.calls),
        ("groups_unverifiable", "before_drop", [("prepare_groups",)]))
C.check("... with the safe message", why[1].get("why"), "libSystem getgroups unavailable: fake")
C.check("an empty credential list is accepted", PD.drop(Host(kernel=()), 309, 309), None)
C.true("bootstrap's real seams prepare and read through the shared reader", issubclass(B.RealSeams, PD.GroupSeams))
C.true("bootstrap no longer carries the A7 directory-list tolerance", not hasattr(B, "DARWIN_IMPLICIT_GROUPS"))

r = subprocess.run([sys.executable, "-I", "-S", "-B", os.path.join(HERE, "forgenode_a16_restricted.py"), os.path.dirname(HERE),
                    "bootstrap", HERE], capture_output=True, text=True, timeout=120)
C.check("A16: the bootstrap drop reaches exec with imports blocked after the drop (fresh interpreter)",
        (r.stdout.strip().endswith('"result": "exec"}'), r.stderr[-800:]), (True, ""))

C.done()
