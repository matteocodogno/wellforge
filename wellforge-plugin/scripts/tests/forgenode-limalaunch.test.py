#!/usr/bin/env python3
"""forgenode limalaunch (WF-008B decision A18): the root entry point of dev.wellforge.lima - verified drop, exec limactl.

Every OS effect goes through a recording fake (`FakeSeams`): no setuid, no exec. Covered: the exact order (refusals
before the drop, the shared A16 drop, the service log opened only AFTER the drop, every other descriptor closed, a fixed
execve); each refusal exits 0 without exec (no launchd restart loop); a failed or unverifiable drop never execs Lima;
argv and environment are fixed whatever the caller's; no credential is retrieved and nothing outside the import set is
loaded. Real descriptors: a forked child runs `drop_and_exec` with a faked drop and the REAL descriptor handling and
execve, and the exec'd program reports what it inherited. The restricted-import harness runs the post-drop path with
every import blocked after setuid."""
import errno
import json
import os
import stat
import subprocess
import sys
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import limalaunch as LL  # noqa: E402
from forgenode import privdrop as PD  # noqa: E402
from forgenode import services as SV  # noqa: E402
T.exercise_deferred_autonomous()   # A19: this suite exercises autonomous nodes and the deferred macOS paths on any host; the default refusal is pinned by its A19 cases
from forgenode.errors import NodeError  # noqa: E402
from forgenode.layout import EXIT_INTERNAL, EXIT_STOPPED, LIMA_INSTANCE, Layout  # noqa: E402

C = T.Checker("forgenode-limalaunch")
ROOT = T.make_tmp()
LAY = Layout("darwin", root=ROOT)
PROD = Layout("darwin")
PYV = "3.13.18+20261208"
PY = LAY.python(PYV)
LIMAV = "2.3.0"
UID, GID = 401, 401
CFG_ARGV = ["--config", LAY.node_config]
LIMACTL = PROD.limactl(LIMAV)
WANT_ARGV = [LIMACTL, "start", "--foreground", "--tty=false", LIMA_INSTANCE]
WANT_ENV = {"LIMA_HOME": "/Library/Application Support/WellForge/lima",
            "HOME": "/Library/Application Support/WellForge/home",
            "PATH": "/Library/WellForge/lima/2.3.0/bin:/usr/bin:/bin:/usr/sbin:/sbin"}


class FakeSeams:
    """Records every OS effect in `calls` (in order), with the uid current at the time; behaviour is set per test."""
    root = ROOT
    platform = "darwin"

    def __init__(self, *, cfg=None, pw=None, euid=0, executable=PY, release=None, release_error=None, exec_error=None,
                 groups_after=None, setuid0="eperm", drop_raises=None, config_error=None, log_error=None,
                 exec_raises=None, admin_members=()):
        self.calls, self.uid, self.gid, self.dropped = [], 0, 0, False
        self.cfg = cfg if cfg is not None else T.sample_config("darwin")
        self.cfg["service"].update({"uid": UID, "gid": GID})
        self.pw = pw if pw is not None else SimpleNamespace(pw_uid=UID, pw_gid=GID, pw_name="_wellforge")
        self._euid, self.executable = euid, executable
        self.release = release if release is not None else {"platform": "darwin", "lima_version": LIMAV}
        self.release_error, self.exec_error, self.exec_raises = release_error, exec_error, exec_raises
        self.groups_after, self.setuid0, self.drop_raises = groups_after, setuid0, drop_raises
        self.config_error, self.log_error, self.admin_members = config_error, log_error, admin_members
        self.lines = []

    def _rec(self, name, *args):
        self.calls.append((name, self.uid) + args)

    def names(self):
        return [c[0] for c in self.calls]

    def realpath(self, p):
        return p

    def geteuid(self):
        return self.uid if self.dropped else self._euid

    def chdir(self, p):
        self._rec("chdir", p)

    def load_config(self, path):
        self._rec("load_config", path)
        if self.config_error:
            raise self.config_error
        return self.cfg

    def getpwnam(self, name):
        if self.pw == "missing":
            raise KeyError(name)
        return self.pw

    def getgrnam(self, name):
        if name == "admin":
            return SimpleNamespace(gr_gid=80, gr_mem=list(self.admin_members))
        raise KeyError(name)

    def getgrgid(self, gid):
        return SimpleNamespace(gr_gid=gid, gr_mem=[] if gid else ["root"])

    def read_release(self, path):
        self._rec("read_release", path)
        if self.release_error:
            raise self.release_error
        return self.release

    def check_exec(self, path):
        self._rec("check_exec", path)
        if self.exec_error:
            raise LL.Unsafe(self.exec_error)

    def prepare_groups(self):
        self._rec("prepare_groups")
        if self.groups_after == "prepare_fails":
            raise PD.Unverifiable("libSystem getgroups unavailable: fake")

    def kernel_groups(self):
        if self.groups_after == "unverifiable":
            raise PD.Unverifiable("fake")
        return sorted(self.groups_after) if isinstance(self.groups_after, (list, set)) else [self.gid]

    def setgroups(self, groups):
        self._rec("setgroups", list(groups))
        if self.drop_raises == "setgroups":
            raise OSError(errno.EPERM, "fake")

    def setgid(self, gid):
        self._rec("setgid", gid)
        self.gid = gid

    def setuid(self, uid):
        self._rec("setuid", uid)
        if uid == 0 and self.dropped:
            if self.setuid0 == "eperm":
                raise OSError(errno.EPERM, "Operation not permitted")
            self.uid = 0
            return
        if self.drop_raises == "setuid":
            raise OSError(errno.EPERM, "fake")
        self.uid, self.dropped = uid, True

    def getuid(self):
        return self.uid

    def getgid(self):
        return self.gid

    getegid = getgid

    def open_devnull(self):
        self._rec("open_devnull")
        return 9

    def open_service_log(self, logs_dir):
        self._rec("open_service_log", logs_dir)
        if self.log_error:
            raise self.log_error
        return 11

    def dup2(self, a, b):
        self._rec("dup2", a, b)

    def close(self, fd):
        self._rec("close", fd)

    def fd_bound(self):
        return 256

    def closerange(self, a, b):
        self._rec("closerange", a, b)

    def set_inheritable(self, fd, flag):
        self._rec("set_inheritable", fd, flag)

    def execve(self, path, argv, env):
        self._rec("execve", path, list(argv), dict(env))
        if self.exec_raises:
            raise OSError(errno.ENOEXEC, "fake")

    def stderr(self, text):
        self.lines.append((self.uid, text))
        self._rec("stderr", text)

    # anything a credential path would need: never present, so a call would raise AttributeError (-> exit 70)


def run(argv=None, **kw):
    sx = FakeSeams(**kw)
    return LL.main(CFG_ARGV if argv is None else argv, seams=sx), sx


# ── the happy path: order, fixed command, descriptors ───────────────────────────────────────────────────
rc, sx = run()
C.check("launch: exit only after a (fake) exec", rc, EXIT_STOPPED)
C.check("launch: the exact order", [n for n in sx.names() if n != "stderr"],
        ["chdir", "load_config", "read_release", "check_exec", "prepare_groups", "setgroups", "setgid", "setuid", "setuid",
         "open_devnull", "dup2", "close", "open_service_log", "dup2", "dup2", "close", "set_inheritable", "set_inheritable",
         "set_inheritable", "closerange", "execve"])
C.check("launch: 0, 1 and 2 made inheritable for the exec",
        [c[2:] for c in sx.calls if c[0] == "set_inheritable"], [(0, True), (1, True), (2, True)])
calls = {c[0]: c for c in sx.calls}
C.check("launch: chdir('/') first, while root", sx.calls[0], ("chdir", 0, "/"))
C.check("launch: the release record of the configured release", calls["read_release"][2],
        LAY.release_dir(sx.cfg["release_id"]) + "/release.json")
C.check("launch: limactl checked at the release's Lima version", calls["check_exec"][2], LAY.p(LIMACTL))
C.check("launch: setgroups([]) -> setgid -> setuid (the A16 sequence)",
        [c[:3] for c in sx.calls if c[0] in ("setgroups", "setgid", "setuid")][:3],
        [("setgroups", 0, []), ("setgid", 0, GID), ("setuid", 0, UID)])
C.check("launch: setuid(0) attempted after the drop and refused (verify)", [c for c in sx.calls if c[0] == "setuid"][1][2], 0)
C.check("launch: the service log is opened only as the service uid", calls["open_service_log"][1], UID)
C.check("launch: ... at <logs>", calls["open_service_log"][2], LAY.logs_dir)
C.check("launch: stdin /dev/null, stdout/stderr onto the service log",
        [c[2:] for c in sx.calls if c[0] == "dup2"], [(9, 0), (11, 1), (11, 2)])
C.check("launch: every other descriptor closed before exec", calls["closerange"][2:], (3, 256))
C.check("launch: execve as the service uid", calls["execve"][1], UID)
C.check("launch: the fixed argv", calls["execve"][3], WANT_ARGV)
C.check("launch: the fixed environment (nothing inherited)", calls["execve"][4], WANT_ENV)
C.check("launch: path == argv[0]", calls["execve"][2], LIMACTL)
C.check("launch: one root line before the drop, no value",
        [(u, t) for u, t in sx.lines], [(0, "wellforge-lima launch: drop code=ok reason=lima_version=2.3.0\n")])
C.check("lima_command is the production layout's", LL.lima_command(PROD, LIMAV), (WANT_ARGV, WANT_ENV))

# the caller's environment changes nothing
saved = dict(os.environ)
os.environ.update({"LIMA_HOME": "/tmp/evil", "PATH": "/tmp/evil", "HOME": "/tmp/evil", "DYLD_INSERT_LIBRARIES": "/x"})
try:
    rc, sx = run()
    ex = [c for c in sx.calls if c[0] == "execve"][0]
    C.check("env: an inherited LIMA_HOME/PATH/HOME/DYLD_* never reaches Lima", (ex[3], ex[4]), (WANT_ARGV, WANT_ENV))
finally:
    os.environ.clear()
    os.environ.update(saved)


# ── the shared drop (A16): the launcher has no drop of its own ───────────────────────────────────────────
seen = []
real_drop = PD.drop


def spy(sx, uid, gid):
    seen.append((uid, gid))
    return real_drop(sx, uid, gid)


PD.drop = spy
try:
    run()
finally:
    PD.drop = real_drop
C.check("shared drop: limalaunch calls forgenode.privdrop.drop with the configured ids", seen, [(UID, GID)])
src = open(LL.__file__, encoding="utf-8").read()
C.true("shared drop: no direct identity call in limalaunch (only through the seams and PD.drop)",
       not any(s in src for s in ("os.setuid", "os.setgid", "os.setgroups", "os.initgroups")))


# ── refusals: exit 0 (no launchd restart: KeepAlive SuccessfulExit=false), never an exec ──────────────────
def refused(desc, want_reason, *, argv=None, drop_called=False, **kw):
    rc, sx = run(argv, **kw)
    C.check("%s: exit 0 (deterministic, no restart loop)" % desc, rc, EXIT_STOPPED)
    C.true("%s: no exec" % desc, "execve" not in sx.names())
    if "log_error" not in kw:
        C.true("%s: no service log opened" % desc, "open_service_log" not in sx.names())
    if not drop_called:
        C.true("%s: no identity change" % desc, not {"setgroups", "setgid", "setuid"} & set(sx.names()))
    text = "".join(t for _, t in sx.lines)
    C.true("%s: one refusal line naming %s" % (desc, want_reason),
           text.count("refused") == 1 and ("reason=%s\n" % want_reason) in text)
    return sx


sx = FakeSeams()
sx.platform = "linux"
C.check("linux: refused, exit 0", LL.main(CFG_ARGV, seams=sx), EXIT_STOPPED)
C.true("linux: nothing done", not {"execve", "setuid", "load_config"} & set(sx.names()))

# A19 (platform scope amendment 2026-12-12): with the production table (Linux only) the launcher refuses on macOS before it
# reads anything; the deferred path above stays exercised under `T.exercise_deferred_autonomous()`.
for env in ({}, {"WELLFORGE_AUTONOMOUS_MACOS": "1", "WELLFORGE_PLATFORM": "linux"}):
    saved = dict(os.environ)
    os.environ.update(env)
    try:
        with T.autonomous_platforms("linux"):
            rc, sx = run()
    finally:
        os.environ.clear()
        os.environ.update(saved)
    tag = "A19%s" % (" (environment cannot re-enable)" if env else "")
    C.check("%s: macOS refused, exit 0 (not restarted)" % tag, rc, EXIT_STOPPED)
    C.check("%s: nothing done (no chdir, config, release, drop, log, exec)" % tag, sx.names(), ["stderr"])
    C.check("%s: one line: unsupported_platform autonomous_deferred" % tag, [t for _, t in sx.lines],
            ["wellforge-lima launch: refused code=unsupported_platform reason=autonomous_deferred\n"])
refused("not root", "euid", euid=501)
refused("no argv", "argv", argv=[])
refused("another config path", "argv", argv=["--config", "/tmp/deployment.json"])
refused("an extra argument", "argv", argv=CFG_ARGV + ["--", "/bin/sh"])
refused("a command instead", "argv", argv=["/bin/sh", "-c", "id"])
refused("config unreadable", "symlink",
        config_error=NodeError("install_unsafe", "symlink", "x", {"reason": "symlink"}))
refused("config for linux", "platform", cfg=T.sample_config("linux"))
refused("account missing", "account_missing", pw="missing")
refused("ids differ from the config", "ids_mismatch", pw=SimpleNamespace(pw_uid=UID + 1, pw_gid=GID, pw_name="_wellforge"))
refused("service account is an admin", "admin_identity", admin_members=("_wellforge",))
refused("not the pinned interpreter", "interpreter", executable="/opt/homebrew/bin/python3")
refused("release record unsafe", "release_json",
        release_error=NodeError("install_unsafe", "owner", "x", {"reason": "owner"}))
refused("release record not JSON", "release_json", release_error=ValueError("bad json"))
refused("release for linux", "release_json", release={"platform": "linux", "lima_version": LIMAV})
refused("lima version traversal", "lima_version", release={"platform": "darwin", "lima_version": "../../tmp"})
refused("lima version missing", "lima_version", release={"platform": "darwin"})
refused("limactl not root-owned", "limactl_unsafe", exec_error="limactl_unsafe")
refused("limactl chain unsafe", "limactl_chain", exec_error="limactl_chain")
sx = refused("prepare fails: before any identity call", "groups_unverifiable", groups_after="prepare_fails")
C.check("prepare fails: the binding was attempted, nothing else", [n for n in sx.names() if n != "stderr"][-1], "prepare_groups")
refused("setgroups fails", "drop_failed", drop_raises="setgroups", drop_called=True)
refused("extra kernel groups after the drop (the A18 defect)", "groups_after_drop",
        groups_after=[GID, 12, 61, 100, 701], drop_called=True)
refused("kernel groups unreadable after the drop", "groups_unverifiable", groups_after="unverifiable", drop_called=True)
refused("setuid(0) succeeds after the drop", "setuid_root_succeeded", setuid0="succeeds", drop_called=True)
sx = refused("service log unsafe (after the drop)", "service_log", drop_called=True,
             log_error=OSError(errno.ELOOP, "symlink"))
C.check("service log unsafe: the line is written as the service uid (the still-open root log fd)",
        [u for u, t in sx.lines if "refused" in t], [UID])
C.true("service log unsafe: the path's text is not echoed", "lima.log" not in "".join(t for _, t in sx.lines))
class LowLog(FakeSeams):
    def open_service_log(self, logs_dir):
        self._rec("open_service_log", logs_dir)
        return 2


sx = LowLog()
C.check("service log on fd <= 2: refused, exit 0", LL.main(CFG_ARGV, seams=sx), EXIT_STOPPED)
C.true("service log on fd <= 2: no exec", "execve" not in sx.names())


class Transient(FakeSeams):
    def execve(self, path, argv, env):
        raise OSError(errno.EAGAIN, "fake")


C.check("exec failure EAGAIN: exit 70 (transient, restarted)", LL.main(CFG_ARGV, seams=Transient()), EXIT_INTERNAL)
rc, sx = run(exec_raises=True)
C.check("exec failure: exit 0", rc, EXIT_STOPPED)
C.true("exec failure: one line, as the service uid, onto the service log",
       [(u, t) for u, t in sx.lines if "exec_failed" in t] == [(UID, "wellforge-lima launch: refused code=install_unsafe reason=exec_failed\n")])


class Boom(FakeSeams):
    def read_release(self, path):
        raise RuntimeError("unexpected")


sx = Boom()
C.check("unexpected exception: exit 70 (restart after the throttle)", LL.main(CFG_ARGV, seams=sx), EXIT_INTERNAL)
C.true("unexpected exception: no exec", "execve" not in sx.names())
C.true("unexpected exception: no traceback text", all("Traceback" not in t for _, t in sx.lines))

# the definition's restart contract
lima_def = __import__("plistlib").loads(SV.render(PROD, T.sample_config("darwin"), python_version=PYV, lima_version=LIMAV)[
    PROD.service_definitions["lima_plist"]])
C.check("plist: launchd restarts only a non-zero exit", lima_def["KeepAlive"], {"SuccessfulExit": False})
C.check("plist: runs the launcher", lima_def["ProgramArguments"][5:], ["lima-launch", "--config", PROD.node_config])


# ── no credential path: the import set ──────────────────────────────────────────────────────────────────
SCRIPTS = os.path.dirname(HERE)
probe = ("import sys; sys.path.insert(0, %r); import forgenode.limalaunch; "
         "print(' '.join(sorted(m for m in sys.modules if m.split('.')[0] in ('forgenode', 'forgeworker', 'forgerun'))))" % SCRIPTS)
out = subprocess.run([sys.executable, "-I", "-S", "-c", probe], capture_output=True, text=True, timeout=60)
mods = out.stdout.split()
C.true("import: resource is loaded with rootjob (fd_bound runs after the drop)", "resource" in subprocess.run(
    [sys.executable, "-I", "-S", "-c", "import sys; sys.path.insert(0, %r); import forgenode.limalaunch; print(' '.join(sys.modules))"
     % SCRIPTS], capture_output=True, text=True, timeout=60).stdout.split())
C.check("import: limalaunch's own forgenode set", [m for m in mods if m.startswith("forgenode")],
        ["forgenode", "forgenode.config", "forgenode.errors", "forgenode.layout", "forgenode.limalaunch",
         "forgenode.privdrop", "forgenode.rootjob", "forgenode.scope"])
C.true("import: no credential code (forgenode.secrets, forgenode.bootstrap, forgeworker.credentials) and no forgerun",
       "forgeworker.fs" in mods and not {"forgenode.secrets", "forgenode.bootstrap", "forgeworker.credentials"} & set(mods)
       and not any(m.startswith("forgerun") for m in mods))


# ── real seams, unprivileged ─────────────────────────────────────────────────────────────────────────────
def unsafe_reason(fn, *a):
    try:
        fn(*a)
    except LL.Unsafe as u:
        return u.reason
    return None


work = T.make_tmp()
f = os.path.join(work, "limactl")
with open(f, "w") as h:
    h.write("#!/bin/sh\n")
os.chmod(f, 0o755)
C.check("check_exec: a chain not owned by root is refused", unsafe_reason(LL.RealSeams.check_exec, f), "limactl_chain")


# The positive control needs a file that meets the contract on THIS host. It is chosen by an independent lstat walk
# (never by calling check_exec until something passes): every component from "/" a real directory (no symlink) owned
# by root and not group/other-writable; the leaf a regular file, owned by root, not group/other-writable, one link,
# no setuid/setgid, owner-executable. Bounded scan of the standard system binary directories, sorted.
def _meets_contract(path):
    parts = path.strip("/").split("/")
    cur = ""
    for i, part in enumerate(parts):
        cur += "/" + part
        st = os.lstat(cur)
        last = i == len(parts) - 1
        if stat.S_ISLNK(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            return False
        if not last and not stat.S_ISDIR(st.st_mode):
            return False
    st0 = os.lstat("/")
    return (stat.S_ISDIR(st0.st_mode) and st0.st_uid == 0 and not st0.st_mode & 0o022
            and stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and not st.st_mode & (stat.S_ISUID | stat.S_ISGID)
            and bool(st.st_mode & stat.S_IXUSR))


def _first_meeting(dirs, limit=4000):
    seen = 0
    for d in dirs:
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            seen += 1
            if seen > limit:
                return None
            p = os.path.join(d, n)
            try:
                if _meets_contract(p):
                    return p
            except OSError:
                continue
    return None


def _describe(path):
    """lstat facts of `path` and its chain, for the record (the cause of a host-specific result)."""
    out, cur = [], ""
    for part in path.strip("/").split("/"):
        cur += "/" + part
        try:
            st = os.lstat(cur)
        except OSError as e:
            out.append("%s: %s" % (cur, e.strerror))
            break
        kind = "link->%s" % os.readlink(cur) if stat.S_ISLNK(st.st_mode) else "dir" if stat.S_ISDIR(st.st_mode) else \
            "file" if stat.S_ISREG(st.st_mode) else "other"
        out.append("%s: %s uid %d mode %04o nlink %d" % (cur, kind, st.st_uid, st.st_mode & 0o7777, st.st_nlink))
    return "; ".join(out)


# Recorded, not asserted: what /usr/bin/true is on this host (CI run 48971642637 got limactl_missing for it on
# ubuntu-latest; the metadata here is how that cause becomes observable).
print("host note: /usr/bin/true = %s" % _describe("/usr/bin/true"))
GOOD = _first_meeting(["/usr/bin", "/bin", "/usr/sbin", "/sbin"])
print("host note: positive-control executable = %s (%s)" % (GOOD, _describe(GOOD) if GOOD else "none"))
C.true("check_exec positive control: a file meeting the contract exists on this host (independent lstat walk)",
       GOOD is not None)
if GOOD is not None:
    C.check("check_exec: a root-owned, single-link, non-setid executable under a root chain passes",
            unsafe_reason(LL.RealSeams.check_exec, GOOD), None)
    # discriminating: the same real file, reached through a component that breaks the contract, is refused
    hop = os.path.join(work, "hop")
    os.symlink(os.path.dirname(GOOD), hop)
    C.check("check_exec: the same file through a symlinked directory is refused",
            unsafe_reason(LL.RealSeams.check_exec, os.path.join(hop, os.path.basename(GOOD))), "limactl_chain")


# Negative: a root-owned SYMLINK leaf under a root chain (found the same independent way; optional per host).
def _root_symlink(dirs, limit=4000):
    seen = 0
    for d in dirs:
        try:
            if not _meets_dir_chain(d):
                continue
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            seen += 1
            if seen > limit:
                return None
            p = os.path.join(d, n)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode) and st.st_uid == 0:
                return p
    return None


def _meets_dir_chain(d):
    cur = ""
    for part in d.strip("/").split("/"):
        cur += "/" + part
        st = os.lstat(cur)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            return False
    return True


LEAF_LINK = _root_symlink(["/usr/bin", "/usr/sbin", "/usr/lib"])
if LEAF_LINK is None:
    print("SKIPPED: not a verification (no root-owned symlink under a protected directory on this host)")
else:
    C.check("check_exec: a root-owned symlink in the limactl position is refused (%s)" % LEAF_LINK,
            unsafe_reason(LL.RealSeams.check_exec, LEAF_LINK), "limactl_missing")
C.check("check_exec: a missing file", unsafe_reason(LL.RealSeams.check_exec, "/usr/bin/wf-no-such-limactl"), "limactl_missing")
C.check("check_exec: a directory is not an executable", unsafe_reason(LL.RealSeams.check_exec, "/usr/bin"), "limactl_unsafe")
# a symlink in the place of limactl (real symlink under a root chain exists on every host: /etc on macOS is one)
if os.path.islink("/etc"):
    C.check("check_exec: a symlinked component is refused", unsafe_reason(LL.RealSeams.check_exec, "/etc/hosts"), "limactl_chain")

logs = os.path.join(work, "logs")
os.mkdir(logs, 0o700)
fd = LL.RealSeams.open_service_log(logs)
try:
    st = os.fstat(fd)
    C.true("service log: created owner-only, regular", stat.S_ISREG(st.st_mode) and st.st_mode & 0o777 == 0o600)
    fl = __import__("fcntl").fcntl(fd, __import__("fcntl").F_GETFL)
    C.true("service log: append, close-on-exec until dup2, blocking", os.get_inheritable(fd) is False
           and fl & os.O_APPEND and not fl & os.O_NONBLOCK)
finally:
    os.close(fd)
os.remove(os.path.join(logs, LL.LIMA_LOG))
os.symlink("/etc/passwd", os.path.join(logs, LL.LIMA_LOG))
C.raises("service log: a symlink is refused", "fs_unsafe_path", lambda: LL.RealSeams.open_service_log(logs))
os.remove(os.path.join(logs, LL.LIMA_LOG))
other = os.path.join(work, "other")
open(other, "w").close()
os.chmod(other, 0o600)
os.link(other, os.path.join(logs, LL.LIMA_LOG))
C.raises("service log: a second hard link is refused", "fs_unsafe_path", lambda: LL.RealSeams.open_service_log(logs))
os.remove(os.path.join(logs, LL.LIMA_LOG))
os.chmod(logs, 0o750)
C.raises("service log: a logs dir that is not owner-only is refused", "fs_unsafe_path", lambda: LL.RealSeams.open_service_log(logs))
os.chmod(logs, 0o700)


# ── real descriptors: what Lima would inherit ────────────────────────────────────────────────────────────
# A forked child: a "root-only launch log" on 1 and 2 (as launchd sets it), an extra inheritable descriptor (as a leak
# would be), then drop_and_exec with the drop faked and EVERYTHING ELSE real (open_devnull, open_service_log, dup2,
# closerange, execve). The exec'd program reports every descriptor it has and where 0, 1 and 2 point.
launch_log = os.path.join(work, "launch.log")
report = ("import json, os, stat\n"
          "fds = {}\n"
          "for n in range(0, 256):\n"
          "    try:\n"
          "        st = os.fstat(n)\n"
          "    except OSError:\n"
          "        continue\n"
          "    fds[n] = [st.st_dev, st.st_ino, stat.S_ISCHR(st.st_mode)]\n"
          "print(json.dumps({'fds': fds, 'env': dict(os.environ)}))\n")


class FakeDrop(LL.RealSeams):
    def prepare_groups(self):
        pass

    def kernel_groups(self):
        return [os.getgid()]

    def setgroups(self, g):
        pass

    def setgid(self, g):
        pass

    def setuid(self, u):
        if u == 0:
            raise OSError(errno.EPERM, "fake: refused")

    getuid = staticmethod(os.getuid)
    geteuid = staticmethod(os.getuid)


pid = os.fork()
if pid == 0:
    try:
        lfd = os.open(launch_log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.dup2(lfd, 1)
        os.dup2(lfd, 2)
        leak = os.open(launch_log, os.O_RDONLY)            # an inheritable descriptor on the root-only log
        os.set_inheritable(leak, True)
        uid, gid = os.getuid(), os.getgid()
        LL.drop_and_exec(FakeDrop(), uid, gid, [sys.executable, "-I", "-S", "-c", report], {"ONLY": "this"}, logs)
    finally:
        os._exit(99)
_, status = os.waitpid(pid, 0)
C.check("real fds: the exec'd program ran and exited 0", status, 0)
with open(os.path.join(logs, LL.LIMA_LOG)) as h:
    rep = json.loads(h.read().strip().splitlines()[-1])
fds = {int(k): v for k, v in rep["fds"].items()}
lst = os.stat(os.path.join(logs, LL.LIMA_LOG))
nst = os.stat("/dev/null")
C.check("real fds: only 0, 1, 2 reach the program (the leaked root descriptor is closed)", sorted(fds), [0, 1, 2])
C.check("real fds: 0 is /dev/null", fds[0][:2], [nst.st_dev, nst.st_ino])
C.check("real fds: 1 and 2 are the service log, not the root launch log", [fds[1][:2], fds[2][:2]],
        [[lst.st_dev, lst.st_ino]] * 2)
# macOS adds two variables INSIDE the exec'd Python (CoreFoundation's __CF_USER_TEXT_ENCODING, PEP 538's LC_CTYPE);
# limactl is not Python, so only what execve passed matters.
C.check("real fds: the environment is exactly the given one",
        {k: v for k, v in rep["env"].items() if k not in ("__CF_USER_TEXT_ENCODING", "LC_CTYPE")}, {"ONLY": "this"})
C.check("real fds: nothing reached the root launch log", os.path.getsize(launch_log), 0)


# ── the post-drop path with nothing importable (A16 harness) ─────────────────────────────────────────────
res = subprocess.run([sys.executable, "-I", "-S", "-B", os.path.join(HERE, "forgenode_a16_restricted.py"), SCRIPTS, "lima",
                      T.make_tmp()], capture_output=True, text=True, timeout=120)
try:
    out = json.loads(res.stdout.strip().splitlines()[-1])
except (ValueError, IndexError):
    out = {"stdout": res.stdout[-400:], "stderr": res.stderr[-800:]}
C.check("restricted: lima-launch's post-drop path (service log, descriptors, exec) needs no import", out.get("result"), "exec")

T.cleanup(work)
T.cleanup(ROOT)
sys.exit(C.done())
