#!/usr/bin/env python3
"""forgeworker base modules (WF-008 T1): errors, clock, fs, procid.

Covers AC-8.1, AC-8.2 (fs), AC-14.4 (process identity / PID reuse), plan §5.2, §5.4, §8.5, §8.9.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-base.test.py
"""
import errno
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402

from forgeworker import errors  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-base")
ROOT = T.make_tmp()

# ── errors: the closed set, pinned to plan §5.4 ───────────────────────────────────────
PLAN = os.path.join(T.repo_root(), "specs", "20261207-workspace-isolation", "plan.md")


def plan_codes():
    """The WF-008 code list of plan §5.4: first backticked token of each top-level item."""
    text = open(PLAN, encoding="utf-8").read()
    sec = text.split("### 5.4 Error codes (closed set)", 1)[1].split("### 5.5", 1)[0]
    sec = " ".join(sec.split())
    body = sec.split("WF-008: ", 1)[1].split(". WF-007 codes used", 1)[0]
    items, depth, cur = [], 0, ""
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            items.append(cur)
            cur = ""
        else:
            cur += ch
    items.append(cur)
    out = []
    for it in items:
        m = re.search(r"`([a-z_]+)`", it)
        out.append(m.group(1))
    return out


want = plan_codes()
C.check("plan §5.4 yields a list of the expected size (parser sanity)", len(want), 45)
C.check("plan §5.4 has no duplicate codes", len(set(want)), len(want))
C.check("CODES equals the plan §5.4 WF-008 set exactly", sorted(errors.CODES), sorted(want))
C.check("CODES is immutable", type(errors.CODES), frozenset)
for stray in ("untracked", "tombstone_lost", "invalid_transition", "stale_lease", "store_corrupted",
              "resource_obligation_open"):
    C.check("%s is a finding or a WF-007 code, not a WorkerError code" % stray,
            stray in errors.CODES, False)
e = WorkerError("timeout", "too slow", {"op": "x"})
C.check("WorkerError carries code", e.code, "timeout")
C.check("WorkerError carries message", e.message, "too slow")
C.check("WorkerError carries detail", e.detail, {"op": "x"})
C.check("WorkerError to_dict", e.to_dict(), {"code": "timeout", "message": "too slow", "detail": {"op": "x"}})
C.check("WorkerError detail defaults to {}", WorkerError("timeout", "m").detail, {})
C.check("WorkerError str names the code", str(e), "timeout: too slow")
C.raises_exc("an unknown code is a programming error", ValueError, lambda: WorkerError("nope", "m"))
d = {"a": 1}
e2 = WorkerError("timeout", "m", d)
d["a"] = 2
C.check("detail is copied, not aliased", e2.detail, {"a": 1})

# ── clock: sleep-inclusive deadlines, injectable (plan §8.5) ──────────────────────────
import math  # noqa: E402
import time  # noqa: E402
from forgeworker import clock as wclock  # noqa: E402


class FakeTime:
    """A stand-in for the `time` module: exactly the attributes a platform exposes."""
    def __init__(self, **ids):
        for k, v in ids.items():
            setattr(self, k, v)


FULL = dict(CLOCK_MONOTONIC=1, CLOCK_BOOTTIME=7, CLOCK_UPTIME_RAW=8)
C.check("macOS uses CLOCK_MONOTONIC (sleep-inclusive there)",
        wclock.select_source("darwin", FakeTime(**FULL)), ("CLOCK_MONOTONIC", 1, True))
C.check("Linux uses CLOCK_BOOTTIME when available",
        wclock.select_source("linux", FakeTime(**FULL)), ("CLOCK_BOOTTIME", 7, True))
C.check("Linux without CLOCK_BOOTTIME falls back to CLOCK_MONOTONIC, flagged sleep-EXCLUDING",
        wclock.select_source("linux", FakeTime(CLOCK_MONOTONIC=1)), ("CLOCK_MONOTONIC", 1, False))
C.check("an unknown platform falls back to CLOCK_MONOTONIC, flagged unverified (not sleep-inclusive)",
        wclock.select_source("freebsd14", FakeTime(**FULL)), ("CLOCK_MONOTONIC", 1, False))
C.check("macOS never selects CLOCK_UPTIME_RAW (sleep-excluding)",
        wclock.select_source("darwin", FakeTime(**FULL))[0] != "CLOCK_UPTIME_RAW", True)
import ast  # noqa: E402
tree = ast.parse(open(wclock.__file__, encoding="utf-8").read())
banned = []
for node in ast.walk(tree):
    if isinstance(node, ast.Attribute) and node.attr in ("monotonic", "monotonic_ns", "CLOCK_UPTIME_RAW",
                                                          "CLOCK_MONOTONIC_RAW", "process_time"):
        banned.append(node.attr)
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "getattr":
        for arg in node.args[1:2]:
            if isinstance(arg, ast.Constant) and arg.value in ("CLOCK_UPTIME_RAW", "CLOCK_MONOTONIC_RAW"):
                banned.append(arg.value)
C.check("clock.py code never uses time.monotonic(), UPTIME_RAW or MONOTONIC_RAW for a deadline", banned, [])

sysclock = wclock.MonotonicClock()
a = sysclock.now()
b = sysclock.now()
C.true("the system clock is monotonic non-decreasing", b >= a)
C.check("the system clock reports its source", sysclock.source, wclock.select_source(sys.platform, time)[0])
C.check("the system clock reports sleep inclusion as selected", sysclock.sleep_inclusive,
        wclock.select_source(sys.platform, time)[2])
C.true("the system clock returns a finite float", isinstance(a, float) and math.isfinite(a))
if sys.platform == "darwin":
    C.check("on this macOS host the source is CLOCK_MONOTONIC", sysclock.source, "CLOCK_MONOTONIC")
elif sys.platform.startswith("linux"):
    C.check("on this Linux host the source is CLOCK_BOOTTIME", sysclock.source, "CLOCK_BOOTTIME")

fc = wclock.FakeClock(10.0)
C.check("FakeClock starts where told", fc.now(), 10.0)
C.check("FakeClock does not move by itself", fc.now(), 10.0)
C.check("FakeClock.advance returns the new time", fc.advance(5), 15.0)
C.raises_exc("FakeClock cannot go backwards", ValueError, lambda: fc.advance(-1))
C.check("FakeClock is sleep-inclusive by construction", fc.sleep_inclusive, True)

dl = wclock.Deadline(fc, 90)
C.check("a fresh deadline has its full budget", dl.remaining(), 90)
C.check("not expired at start", dl.expired(), False)
fc.advance(89.5)
C.check("remaining shrinks with the clock", dl.remaining(), 0.5)
fc.advance(0.5)
C.check("a deadline is expired exactly at its limit", dl.expired(), True)
C.check("remaining never goes negative", dl.remaining(), 0.0)
C.raises("check() on an expired deadline is `timeout`", "timeout", lambda: dl.check("seal"))
e = C.raises("timeout names the operation", "timeout", lambda: dl.check("seal"))
C.check("timeout detail op", e.detail.get("op") if e else None, "seal")
dl2 = wclock.Deadline(fc, 90)
dl2.check("fine")
fc.advance(10000)  # the machine slept: no code ran, the deadline crossed
C.check("a deadline crossed during sleep is expired on wake", dl2.expired(), True)
C.raises("... and refuses the next step", "timeout", lambda: dl2.check("mutation"))
dl3 = wclock.Deadline(fc, 100)
C.check("child() caps at the parent's remaining", dl3.child(500).remaining(), 100)
C.check("child() caps at its own budget", dl3.child(30).remaining(), 30)
fc.advance(90)
C.check("child of a nearly-spent parent has what the parent has", dl3.child(30).remaining(), 10)
C.raises_exc("negative budget refused", ValueError, lambda: wclock.Deadline(fc, -1))
C.raises_exc("NaN budget refused", ValueError, lambda: wclock.Deadline(fc, float("nan")))
C.raises_exc("infinite budget refused", ValueError, lambda: wclock.Deadline(fc, float("inf")))
C.check("zero budget is already expired", wclock.Deadline(fc, 0).expired(), True)

# defaults of plan §8.5 and their validation
tm = wclock.Timeouts()
C.check("default connect", tm.connect, 2)
C.check("default T_op", tm.t_op, 30)
C.check("default T_boot", tm.t_boot, 30)
C.check("default T_v", tm.t_v, 90)
C.check("default D_v", tm.d_v, 300)
C.true("default lease >= 3 x (T_boot + T_op)", tm.lease >= 3 * (tm.t_boot + tm.t_op))
tm.validate()
for label, kw in (("connect >= T_op", dict(connect=30)), ("T_op > T_boot", dict(t_op=31)),
                  ("T_boot >= T_v", dict(t_boot=90)), ("T_v >= D_v", dict(t_v=300)),
                  ("D_v > 3600", dict(d_v=3601)), ("lease too short", dict(lease=179)),
                  ("non-positive", dict(connect=0)), ("NaN", dict(t_op=float("nan")))):
    C.raises_exc("timeouts refused: %s" % label, wclock.TimeoutsInvalid, lambda kw=kw: wclock.Timeouts(**kw).validate())
wclock.Timeouts(connect=1, t_op=10, t_boot=10, t_v=30, d_v=3600, lease=60).validate()
C.check("TimeoutsInvalid is a ValueError (a configuration fault, not a worker code)",
        issubclass(wclock.TimeoutsInvalid, ValueError), True)

# ── fs: owner-only dirs, O_NOFOLLOW / dir_fd traversal, chain checks, fsync (AC-8.1, AC-8.2) ──
import socket  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
from forgeworker import fs  # noqa: E402

UID = os.geteuid()
old_umask = os.umask(0)  # permissive umask: owner-only must not depend on the caller's umask
try:
    p = os.path.join(ROOT, "a", "b", "c")
    C.check("ensure_private_dir returns the path", fs.ensure_private_dir(p, allow_sticky=True), p)
    for sub in ("a", "a/b", "a/b/c"):
        C.check("created dir %s is 0700 under umask 0" % sub, T.mode(os.path.join(ROOT, sub)), 0o700)
    C.check("ensure_private_dir is idempotent", fs.ensure_private_dir(p, allow_sticky=True), p)
finally:
    os.umask(old_umask)


def reason(err):
    return err.detail.get("reason") if err else None


def mk(*parts, **kw):
    path = os.path.join(ROOT, *parts)
    os.makedirs(path, mode=kw.get("mode", 0o700), exist_ok=True)
    os.chmod(path, kw.get("mode", 0o700))
    return path


# leaf that exists with a loose mode is refused, never silently chmod-ed
loose = mk("loose", mode=0o755)
e = C.raises("an existing 0755 leaf is refused as a private dir", "fs_unsafe_path",
             lambda: fs.ensure_private_dir(loose, allow_sticky=True))
C.check("... reason mode", reason(e), "mode")
C.check("... and it was not chmod-ed", T.mode(loose), 0o755)
grp = mk("grp", mode=0o770)
e = C.raises("an existing 0770 leaf is refused as a private dir", "fs_unsafe_path",
             lambda: fs.ensure_private_dir(grp, allow_sticky=True))

# symlinks: leaf and parent
real = mk("real")
os.symlink(real, os.path.join(ROOT, "leaflink"))
e = C.raises("a symlink leaf is refused even when it points at a safe dir", "fs_unsafe_path",
             lambda: fs.ensure_private_dir(os.path.join(ROOT, "leaflink"), allow_sticky=True))
C.check("... reason symlink", reason(e), "symlink")
e = C.raises("a symlink in the parent chain is refused (check_path_chain)", "fs_unsafe_path",
             lambda: fs.check_path_chain(os.path.join(ROOT, "leaflink", "x"), allow_sticky=True))
C.check("... reason symlink", reason(e), "symlink")
e = C.raises("a symlink in the parent chain is refused (create)", "fs_unsafe_path",
             lambda: fs.ensure_private_dir(os.path.join(ROOT, "leaflink", "x"), allow_sticky=True))
C.check("... nothing was created through the link", os.path.exists(os.path.join(real, "x")), False)
dangling = os.path.join(ROOT, "dangling")
os.symlink(os.path.join(ROOT, "nowhere"), dangling)
C.raises("a dangling symlink is refused, not followed to create its target", "fs_unsafe_path",
         lambda: fs.ensure_private_dir(dangling, allow_sticky=True))
C.check("... the target was not created", os.path.exists(os.path.join(ROOT, "nowhere")), False)

# a file where a dir is expected, a missing leaf
open(os.path.join(ROOT, "afile"), "w").close()
e = C.raises("a regular file in place of a dir is refused", "fs_unsafe_path",
             lambda: fs.check_path_chain(os.path.join(ROOT, "afile"), allow_sticky=True))
C.check("... reason not_directory", reason(e), "not_directory")
e = C.raises("a missing path is refused without create", "fs_unsafe_path",
             lambda: fs.check_path_chain(os.path.join(ROOT, "missing"), allow_sticky=True))
C.check("... reason missing", reason(e), "missing")
fs.check_path_chain(real, allow_sticky=True)
C.check("a sound chain passes", True, True)

# parent-chain checks: group/other-writable ancestors, sticky exception, ownership
gw = mk("gw", mode=0o770)
os.mkdir(os.path.join(gw, "inner"), 0o700)
e = C.raises("a group-writable ancestor refuses the chain", "fs_unsafe_path",
             lambda: fs.check_path_chain(os.path.join(gw, "inner"), allow_sticky=True))
C.check("... reason mode, naming the ancestor", (reason(e), e.detail.get("component") if e else None), ("mode", gw))
ow = mk("ow", mode=0o707)
os.mkdir(os.path.join(ow, "inner"), 0o700)
C.raises("an other-writable ancestor refuses the chain", "fs_unsafe_path",
         lambda: fs.check_path_chain(os.path.join(ow, "inner"), allow_sticky=True))
C.raises("... and creation below it", "fs_unsafe_path",
         lambda: fs.ensure_private_dir(os.path.join(ow, "inner", "new"), allow_sticky=True))
st = mk("sticky", mode=0o1777)
os.chmod(st, 0o1777)
os.mkdir(os.path.join(st, "inner"), 0o700)
C.raises("a sticky world-writable ancestor is refused by default", "fs_unsafe_path",
         lambda: fs.check_path_chain(os.path.join(st, "inner")))
fs.check_path_chain(os.path.join(st, "inner"), allow_sticky=True)
C.check("... and accepted with allow_sticky (like /tmp)", True, True)
if UID == 0:
    own = mk("own")
    os.mkdir(os.path.join(own, "inner"), 0o700)
    os.chown(own, 12345, 12345)
    e = C.raises("a foreign-owned ancestor refuses the chain (root host)", "fs_unsafe_path",
                 lambda: fs.check_path_chain(os.path.join(own, "inner"), allow_sticky=True))
    C.check("... reason owner", reason(e), "owner")
else:
    e = C.raises("with a different trusted-owner set the chain is refused", "fs_unsafe_path",
                 lambda: fs.check_path_chain(real, owners=frozenset([UID + 1]), allow_sticky=True))
    C.check("... reason owner", reason(e), "owner")
fs.check_path_chain(real, owners=frozenset([UID, 0]), allow_sticky=True)

for label, bad in (("relative", "a/b"), ("dot-dot", ROOT + "/real/../real"), ("double slash", ROOT + "//real"),
                   ("trailing slash", ROOT + "/real/"), ("empty", ""), ("NUL", ROOT + "/re\0al"),
                   ("dot", ROOT + "/./real")):
    e = C.raises("a non-normalized path is refused: %s" % label, "fs_unsafe_path",
                 lambda bad=bad: fs.check_path_chain(bad, allow_sticky=True))
    C.check("... reason not_normalized: %s" % label, reason(e), "not_normalized")

# descriptor-based traversal: the fd keeps addressing the verified directory after a swap
swap = mk("swap")
fd = fs.open_dir_chain(swap, allow_sticky=True)
fs.write_file_durable(fd, "f", b"inside")
os.rename(swap, swap + ".moved")
os.mkdir(swap, 0o700)
os.rmdir(swap)
os.symlink(real, swap)  # a planted link now stands where the verified directory was
fs.write_file_durable(fd, "g", b"still inside")
C.check("writes through the held fd land in the verified directory, not the planted link",
        sorted(os.listdir(swap + ".moved")), ["f", "g"])
C.check("... and nothing reached the link's target", os.listdir(real), [])
os.close(fd)

# files at a dir_fd
files = mk("files")
dfd = fs.open_dir_chain(files, allow_sticky=True)
old_umask = os.umask(0)
try:
    fs.write_file_durable(dfd, "j.json", b"{}")
finally:
    os.umask(old_umask)
C.check("write_file_durable stores the bytes", open(os.path.join(files, "j.json"), "rb").read(), b"{}")
C.check("... with mode 0600 under umask 0", T.mode(os.path.join(files, "j.json")), 0o600)
fs.write_file_durable(dfd, "j.json", b"{\"v\":2}")
C.check("write_file_durable replaces atomically", open(os.path.join(files, "j.json"), "rb").read(), b"{\"v\":2}")
C.check("... leaving no temp file behind", sorted(os.listdir(files)), ["j.json"])
os.symlink(os.path.join(ROOT, "victim"), os.path.join(files, "lnk"))
open(os.path.join(ROOT, "victim"), "w").write("keep")
fs.write_file_durable(dfd, "lnk", b"new")
C.check("a symlink at the target name is replaced, never followed", open(os.path.join(ROOT, "victim")).read(), "keep")
C.check("... the name is now a regular file", stat.S_ISREG(os.lstat(os.path.join(files, "lnk")).st_mode), True)
C.check("read_file_at returns the bytes", fs.read_file_at(dfd, "j.json", 100), b"{\"v\":2}")
C.raises("read_file_at refuses an oversize file", "fs_unsafe_path", lambda: fs.read_file_at(dfd, "j.json", 3))
os.symlink(os.path.join(files, "j.json"), os.path.join(files, "rl"))
e = C.raises("read_file_at refuses a symlink leaf", "fs_unsafe_path", lambda: fs.read_file_at(dfd, "rl", 100))
C.check("... reason symlink", reason(e), "symlink")
os.mkfifo(os.path.join(files, "fifo"), 0o600)
signal.alarm(20)  # a FIFO must be refused without blocking; the alarm turns a hang into a failure
e = C.raises("read_file_at refuses a FIFO without blocking", "fs_unsafe_path", lambda: fs.read_file_at(dfd, "fifo", 100))
signal.alarm(0)
C.check("... reason not_regular", reason(e), "not_regular")
os.mkdir(os.path.join(files, "adir"), 0o700)
C.raises("read_file_at refuses a directory", "fs_unsafe_path", lambda: fs.read_file_at(dfd, "adir", 100))
gwf = os.path.join(files, "gwfile")
open(gwf, "w").close()
os.chmod(gwf, 0o666)
e = C.raises("read_file_at refuses a group/other-writable file", "fs_unsafe_path", lambda: fs.read_file_at(dfd, "gwfile", 100))
C.check("... reason mode", reason(e), "mode")
for bad in ("a/b", "..", ".", "", "x\0y"):
    C.raises("a non-component name is refused: %r" % bad, "fs_unsafe_path", lambda bad=bad: fs.read_file_at(dfd, bad, 10))
# r1 Low #9: a file under a private directory is owner-only (no group/other bit at all) and has ONE link
for bits, label in ((0o640, "group-readable"), (0o604, "other-readable"), (0o610, "group-executable"), (0o644, "world-readable")):
    pf = os.path.join(files, "perm%o" % bits)
    open(pf, "w").write("x")
    os.chmod(pf, bits)
    e = C.raises("a %s file (%04o) is refused" % (label, bits), "fs_unsafe_path",
                 lambda n=os.path.basename(pf): fs.read_file_at(dfd, n, 10))
    C.check("  reason mode", reason(e), "mode")
okf = os.path.join(files, "ownerrw")
open(okf, "w").write("x")
os.chmod(okf, 0o600)
C.check("an owner-only file is read", fs.read_file_at(dfd, "ownerrw", 10), b"x")
os.link(okf, os.path.join(files, "ownerrw-twin"))
e = C.raises("a file with a second hard link is refused (open_file_at)", "fs_unsafe_path",
             lambda: fs.open_file_at(dfd, "ownerrw", os.O_RDONLY))
C.check("  reason nlink", reason(e), "nlink")
e = C.raises("a file with a second hard link is refused (read_file_at)", "fs_unsafe_path",
             lambda: fs.read_file_at(dfd, "ownerrw-twin", 10))
C.check("  reason nlink on the other name too", reason(e), "nlink")
C.check("the explicit max_nlink=2 (the seal's transient link window) admits it",
        fs.read_file_at(dfd, "ownerrw", 10, max_nlink=2), b"x")
os.unlink(os.path.join(files, "ownerrw-twin"))
C.check("one link again: readable", fs.read_file_at(dfd, "ownerrw", 10), b"x")
fd2 = fs.open_file_at(dfd, "new.lock", os.O_RDWR | os.O_CREAT, 0o600)
C.check("open_file_at creates owner-only files with O_CREAT", T.mode(os.path.join(files, "new.lock")), 0o600)
import fcntl  # noqa: E402
C.check("... close-on-exec", bool(fcntl.fcntl(fd2, fcntl.F_GETFD) & fcntl.FD_CLOEXEC), True)
os.close(fd2)
os.symlink(os.path.join(ROOT, "victim"), os.path.join(files, "lock2"))
C.raises("O_CREAT through a planted symlink is refused", "fs_unsafe_path",
         lambda: fs.open_file_at(dfd, "lock2", os.O_RDWR | os.O_CREAT, 0o600))
C.check("... and the victim is untouched", open(os.path.join(ROOT, "victim")).read(), "keep")

# append_durable: whole buffer, then fsync
jfd = fs.open_file_at(dfd, "ops.journal", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
fs.append_durable(jfd, b"one\n")
fs.append_durable(jfd, b"two\n")
os.close(jfd)
C.check("append_durable appends whole lines", open(os.path.join(files, "ops.journal"), "rb").read(), b"one\ntwo\n")

# fsync helpers: F_FULLFSYNC on macOS, fsync elsewhere; directory fsync; failures are not swallowed
import fcntl as real_fcntl  # noqa: E402


class SpyFcntl:
    F_FULLFSYNC = 51

    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def fcntl(self, fd, cmd, *a):
        self.calls.append((fd, cmd))
        if self.fail:
            raise OSError(22, "not supported")
        return 0


class SpyFsync:
    def __init__(self):
        self.calls = []

    def __call__(self, fd):
        self.calls.append(fd)


real_fsync = os.fsync
save = (fs.FULLFSYNC, fs.fcntl)
try:
    fd = os.open(os.path.join(files, "j.json"), os.O_RDONLY)
    spy, sp_fs = SpyFcntl(), SpyFsync()
    fs.FULLFSYNC, fs.fcntl = True, spy
    os.fsync = sp_fs
    C.check("macOS mode: fsync_file returns 'fullfsync'", fs.fsync_file(fd), "fullfsync")
    C.check("macOS mode: F_FULLFSYNC was issued on the fd", spy.calls, [(fd, 51)])
    C.check("macOS mode: plain fsync was not used as a substitute", sp_fs.calls, [])
    spy, sp_fs = SpyFcntl(fail=True), SpyFsync()
    fs.fcntl = spy
    os.fsync = sp_fs
    e = C.raises("macOS mode: a failing F_FULLFSYNC is refused, not downgraded", "fs_unsafe_path", lambda: fs.fsync_file(fd))
    C.check("... reason fullfsync_failed", reason(e), "fullfsync_failed")
    C.check("... plain fsync was not tried as a silent downgrade", sp_fs.calls, [])
    spy, sp_fs = SpyFcntl(), SpyFsync()
    fs.FULLFSYNC, fs.fcntl = False, spy
    os.fsync = sp_fs
    C.check("Linux mode: fsync_file returns 'fsync'", fs.fsync_file(fd), "fsync")
    C.check("Linux mode: os.fsync was called on the fd, no fcntl", (sp_fs.calls, spy.calls), ([fd], []))
    sp_fs.calls[:] = []
    C.check("fsync_dir syncs a directory fd", fs.fsync_dir(dfd), "fsync")
    C.check("... via os.fsync on that fd", sp_fs.calls, [dfd])
    C.raises("fsync_dir refuses a non-directory fd", "fs_unsafe_path", lambda: fs.fsync_dir(fd))
    # the durable writer syncs the file, then renames, then syncs the directory
    order = []
    real_rename = os.rename
    os.fsync = lambda f: order.append(("fsync", "dir" if f == dfd else "file"))
    os.rename = lambda *a, **k: (order.append(("rename",)), real_rename(*a, **k))[1]
    fs.write_file_durable(dfd, "ordered", b"x")
    os.rename = real_rename
    C.check("write_file_durable: fsync(file) -> rename -> fsync(dir)",
            order, [("fsync", "file"), ("rename",), ("fsync", "dir")])
finally:
    os.fsync = real_fsync
    fs.FULLFSYNC, fs.fcntl = save
    os.close(fd)
# the real thing on this host
fd = os.open(os.path.join(files, "j.json"), os.O_RDONLY)
C.check("real fsync_file on this host", fs.fsync_file(fd), "fullfsync" if sys.platform == "darwin" else "fsync")
C.check("real fsync_dir on this host", fs.fsync_dir(dfd), "fullfsync" if sys.platform == "darwin" else "fsync")
os.close(fd)
os.close(dfd)

# sockets: leaf checks plus the parent chain
sdir = mk("sock")
spath = os.path.join(sdir, "s")
srv = socket.socket(socket.AF_UNIX)
srv.bind(spath)
os.chmod(spath, 0o600)
fs.check_socket_path(spath, allow_sticky=True)
C.check("an owner-only socket in a sound chain passes", True, True)
os.chmod(spath, 0o666)
C.raises("a world-writable socket is refused", "fs_unsafe_path", lambda: fs.check_socket_path(spath, allow_sticky=True))
os.chmod(spath, 0o600)
os.symlink(spath, os.path.join(sdir, "slink"))
e = C.raises("a symlink to a socket is refused", "fs_unsafe_path",
             lambda: fs.check_socket_path(os.path.join(sdir, "slink"), allow_sticky=True))
C.check("... reason symlink", reason(e), "symlink")
open(os.path.join(sdir, "plain"), "w").close()
e = C.raises("a regular file is not a socket", "fs_unsafe_path",
             lambda: fs.check_socket_path(os.path.join(sdir, "plain"), allow_sticky=True))
C.check("... reason not_socket", reason(e), "not_socket")
os.chmod(sdir, 0o777)
C.raises("a socket in a world-writable directory is refused", "fs_unsafe_path",
         lambda: fs.check_socket_path(spath, allow_sticky=True))
os.chmod(sdir, 0o700)

# plan 19.2 (F-1): a root-owned 0660 socket of a recorded trusted group, only under every condition
GID, TCB = 4242, (0, os.geteuid())
leaf = os.path.basename(spath)


def _eio(p):
    raise OSError(errno.EIO, "io")


def _enotsup(p):
    raise OSError(errno.ENOTSUP, "not supported")


def grp_check(lister=None, uid=0, gid=GID, mode=0o660, trusted=GID, tcb=TCB, members=(os.geteuid(),), xattrs=(), platform="linux", reader=None):
    def rd(g):
        if members is None:
            raise WorkerError("fs_unsafe_path", "no group db", {"reason": "group_db"})
        return set(members)
    with T.fake_leaf_stat(leaf, uid=uid, gid=gid, mode=mode):
        return fs.check_socket_path(spath, allow_sticky=True, trusted_gid=trusted, tcb_uids=tcb, group_reader=reader or rd,
                                    xattr_lister=lister or (lambda p: list(xattrs)), platform=platform)


C.check("19.2: root-owned 0660, trusted gid, members within the TCB, no ACL: accepted (group path used)", grp_check(), True)
C.check("19.2: members may be empty", grp_check(members=()), True)
C.check("19.2: an owner-only socket stays on the default path (False)", fs.check_socket_path(spath, allow_sticky=True, trusted_gid=GID, tcb_uids=TCB), False)
for label, kw, why in (
        ("no trusted group configured", dict(trusted=None), "mode"),
        ("gid is not the trusted one", dict(gid=GID + 1), "group_mismatch"),
        ("owned by a non-root user (0660)", dict(uid=os.geteuid()), "group_owner"),
        ("an untrusted supplementary member", dict(members=(os.geteuid(), 7777)), "group_member"),
        ("a primary-gid member outside the TCB", dict(members=(8888,)), "group_member"),
        ("the group database is unreadable", dict(members=None), "group_db"),
        ("a POSIX ACL (access)", dict(xattrs=["user.x", "system.posix_acl_access"]), "acl"),
        ("a POSIX ACL (default)", dict(xattrs=["system.posix_acl_default"]), "acl"),
        ("world-writable 0662", dict(mode=0o662), "mode"),
        ("world-writable 0666", dict(mode=0o666), "mode"),
        ("world-readable 0664", dict(mode=0o664), "group_mode"),
        ("0620", dict(mode=0o620), "group_mode"),
        ("macOS (the trusted group is Linux only)", dict(platform="darwin"), "group_unsupported")):
    e = C.raises("19.2 refused: " + label, "fs_unsafe_path", lambda kw=kw: grp_check(**kw))
    C.check("  reason %s" % why, reason(e), why)
e = C.raises("19.2 refused: xattrs unreadable", "fs_unsafe_path", lambda: grp_check(lister=_eio))
C.check("  reason acl", reason(e), "acl")
C.check("19.2: no xattr support (ENOTSUP) means no ACL", grp_check(lister=_enotsup), True)
srv.close()

# ── procid: process identity, PID-reuse protection, verified signalling (plan §5.2, AC-14.4) ──
import subprocess  # noqa: E402
import struct  # noqa: E402
import time as _time  # noqa: E402
from forgeworker import procid  # noqa: E402

PI = procid.ProcessIdentity
ident = PI(pid=4242, start_time="1000.000001", boot_session="boot-A", pgid=4242, token="t" * 32)
C.check("identity round-trips through its dict", PI.from_dict(ident.to_dict()), ident)
C.check("identity dict keys", sorted(ident.to_dict()), ["boot_session", "pgid", "pid", "start_time", "token"])
for label, bad in (("missing pid", {"start_time": "1", "boot_session": "b"}),
                   ("string pid", {"pid": "1", "start_time": "1", "boot_session": "b"}),
                   ("bool pid", {"pid": True, "start_time": "1", "boot_session": "b"}),
                   ("empty start_time", {"pid": 5, "start_time": "", "boot_session": "b"}),
                   ("empty boot", {"pid": 5, "start_time": "1", "boot_session": ""}),
                   ("not a dict", [1, 2])):
    C.raises_exc("from_dict refuses %s" % label, ValueError, lambda bad=bad: PI.from_dict(bad))


class FakeReader:
    """Reads identity facts from a table; logs every read so call order is assertable."""

    def __init__(self, procs=None, boot="boot-A", log=None):
        self.procs = dict(procs or {})  # pid -> (start_time, pgid)
        self.boot = boot
        self.log = log if log is not None else []

    def boot_session(self):
        self.log.append("boot")
        if isinstance(self.boot, Exception):
            raise self.boot
        return self.boot

    def start_time(self, pid):
        self.log.append("verify")
        if pid not in self.procs:
            raise ProcessLookupError(pid)
        return self.procs[pid][0]

    def pgid(self, pid):
        if pid not in self.procs:
            raise ProcessLookupError(pid)
        return self.procs[pid][1]


class SpyOps:
    """Records signalling syscalls instead of performing them."""

    def __init__(self, log, pidfd=False, kill_effect=None, own_pgrp=1, exited=False):
        self.log, self.pidfd, self.kill_effect = log, pidfd, kill_effect
        self.calls = []
        self.own_pgrp = own_pgrp          # what getpgrp() answers (never a real group in these tests)
        self.exited = exited              # what the pidfd liveness poll answers
        if not pidfd:
            self.pidfd_open = None

    def getpgrp(self):
        return self.own_pgrp

    def pidfd_exited(self, fd):
        self._rec("pidfd_exited", fd)
        return self.exited

    def _rec(self, *c):
        self.calls.append(c)
        self.log.append(c[0])

    def kill(self, pid, sig):
        self._rec("kill", pid, sig)
        if self.kill_effect:
            self.kill_effect()

    def killpg(self, pgid, sig):
        self._rec("killpg", pgid, sig)

    def pidfd_open(self, pid):  # replaced by None when pidfd is off
        self._rec("pidfd_open", pid)
        return 900

    def pidfd_send_signal(self, fd, sig):
        self._rec("pidfd_send_signal", fd, sig)

    def close(self, fd):
        self._rec("close", fd)


rec = PI(pid=4242, start_time="1000.000001", boot_session="boot-A", pgid=4242, token="t" * 32)
live = {4242: ("1000.000001", 4242)}
C.check("identity matches itself", procid.check_identity(rec, FakeReader(live)), "match")
C.check("PID reuse: same pid, different start time -> reused",
        procid.check_identity(rec, FakeReader({4242: ("2000.000002", 4242)})), "reused")
C.check("a pid with no process -> gone", procid.check_identity(rec, FakeReader({})), "gone")
C.check("a different boot session -> other_boot (no start time is even read)",
        procid.check_identity(rec, FakeReader(live, boot="boot-B", log=(lg := []))), "other_boot")
C.check("... the boot session was checked before the pid was touched", lg, ["boot"])
C.raises("an unreadable boot session is `unverifiable`", "unverifiable",
         lambda: procid.check_identity(rec, FakeReader(live, boot=WorkerError("unverifiable", "x"))))

# signalling without pidfd (macOS path): verify -> kill -> re-verify
log = []
ops = SpyOps(log)
res = procid.signal_verified(rec, 15, FakeReader(live, log=log), ops=ops)
C.check("matching identity is signalled", (res.sent, res.reason), (True, "signalled"))
C.check("... exactly one kill(pid, SIGTERM)", ops.calls, [("kill", 4242, 15)])
C.check("... verify happened before the kill and again after",
        [x for x in log if x in ("verify", "kill")], ["verify", "kill", "verify"])
C.check("... no race reported when the pid is unchanged", res.race_detected, False)
log = []
ops = SpyOps(log)
res = procid.signal_verified(rec, 15, FakeReader({4242: ("2000.000002", 4242)}, log=log), ops=ops)
C.check("PID reuse: an unrelated process on the recorded pid is NEVER signalled",
        (res.sent, res.reason, ops.calls), (False, "reused", []))
ops = SpyOps([])
res = procid.signal_verified(rec, 15, FakeReader({}), ops=ops)
C.check("a gone process is not signalled", (res.sent, res.reason, ops.calls), (False, "gone", []))
ops = SpyOps([])
res = procid.signal_verified(rec, 15, FakeReader(live, boot="boot-B"), ops=ops)
C.check("a different boot session is not signalled", (res.sent, res.reason, ops.calls), (False, "other_boot", []))
ops = SpyOps([])
C.raises("an unverifiable platform refuses and signals nothing", "unverifiable",
         lambda: procid.signal_verified(rec, 15, procid.UnverifiableReader("test"), ops=ops))
C.check("... zero syscalls", ops.calls, [])
# the residual race (macOS): the pid is recycled between the kill and the re-verify -> reported
reader = FakeReader(live)
ops = SpyOps(reader.log, kill_effect=lambda: reader.procs.update({4242: ("3000.000003", 4242)}))
res = procid.signal_verified(rec, 9, reader, ops=ops)
C.check("a pid recycled right after the kill is reported as a race, not hidden", (res.sent, res.race_detected), (True, True))

# signalling with pidfd (Linux path): pidfd_open -> verify -> pidfd_send_signal -> close
log = []
ops = SpyOps(log, pidfd=True)
res = procid.signal_verified(rec, 15, FakeReader(live, log=log), ops=ops)
C.check("pidfd: the process is pinned BEFORE it is verified, signalled through the fd, fd closed",
        [x for x in log if x != "boot"], ["pidfd_open", "verify", "pidfd_send_signal", "close"])
C.check("pidfd: signalled", (res.sent, res.method), (True, "pidfd"))
C.check("pidfd: plain kill() was never used", [c for c in ops.calls if c[0] == "kill"], [])
log = []
ops = SpyOps(log, pidfd=True)
res = procid.signal_verified(rec, 15, FakeReader({4242: ("2000.000002", 4242)}, log=log), ops=ops)
C.check("pidfd + reuse: no signal sent, fd still closed",
        (res.sent, res.reason, [c[0] for c in ops.calls]), (False, "reused", ["pidfd_open", "close"]))


class GoneOps(SpyOps):
    def pidfd_open(self, pid):
        raise ProcessLookupError(pid)


ops = GoneOps([], pidfd=True)
ops.pidfd_open = lambda pid: (_ for _ in ()).throw(ProcessLookupError(pid))
res = procid.signal_verified(rec, 15, FakeReader(live), ops=ops)
C.check("pidfd_open on an exited pid -> gone, nothing signalled", (res.sent, res.reason), (False, "gone"))

# never-signal targets and signal vocabulary
me = os.getpid()
for label, pid in (("pid 0 (own group)", 0), ("pid 1", 1), ("pid -1 (everyone)", -1), ("negative", -5), ("own process", me)):
    r2 = PI(pid=pid, start_time="1.000001", boot_session="boot-A", pgid=pid)
    ops = SpyOps([])
    res = procid.signal_verified(r2, 15, FakeReader({pid: ("1.000001", pid)}), ops=ops)
    C.check("never signals %s" % label, (res.sent, res.reason, ops.calls), (False, "forbidden_target", []))
C.raises_exc("signal 0 is not a termination signal", ValueError, lambda: procid.signal_verified(rec, 0, FakeReader(live), ops=SpyOps([])))
C.raises_exc("an arbitrary signal number is refused", ValueError, lambda: procid.signal_verified(rec, 99, FakeReader(live), ops=SpyOps([])))
C.raises_exc("a bool signal is refused", ValueError, lambda: procid.signal_verified(rec, True, FakeReader(live), ops=SpyOps([])))

# process groups: only a verified, live group LEADER
ops = SpyOps([])
res = procid.signal_group_verified(rec, 15, FakeReader(live), ops=ops)
C.check("a verified leader's group is signalled", (res.sent, res.reason, ops.calls), (True, "signalled", [("killpg", 4242, 15)]))
ops = SpyOps([])
res = procid.signal_group_verified(rec, 15, FakeReader({4242: ("2000.000002", 4242)}), ops=ops)
C.check("group: PID reuse -> no killpg", (res.sent, res.reason, ops.calls), (False, "reused", []))
nl = PI(pid=4242, start_time="1000.000001", boot_session="boot-A", pgid=77)
ops = SpyOps([])
res = procid.signal_group_verified(nl, 15, FakeReader(live), ops=ops)
C.check("group: a recorded non-leader (pgid != pid) is refused", (res.sent, res.reason, ops.calls), (False, "not_leader", []))
ops = SpyOps([])
res = procid.signal_group_verified(rec, 15, FakeReader({4242: ("1000.000001", 99)}), ops=ops)
C.check("group: a live process that is no longer the leader is refused", (res.sent, res.reason, ops.calls), (False, "not_leader", []))
nopg = PI(pid=4242, start_time="1000.000001", boot_session="boot-A")
ops = SpyOps([])
res = procid.signal_group_verified(nopg, 15, FakeReader(live), ops=ops)
C.check("group: an identity with no recorded pgid is refused", (res.sent, res.reason, ops.calls), (False, "not_leader", []))
ops = SpyOps([])
res = procid.signal_group_verified(rec, 15, FakeReader({}), ops=ops)
C.check("group: a gone leader -> no killpg (its pgid could be anyone's now)", (res.sent, res.reason, ops.calls), (False, "gone", []))

# r1 Low #4: the group signal is guarded against OUR OWN group, and (with a pidfd) against a leader that exited
ops = SpyOps([], own_pgrp=4242)
res = procid.signal_group_verified(rec, 15, FakeReader(live), ops=ops)
C.check("group: a leader whose pgid is OUR process group is never signalled (getpgrp == pid)",
        (res.sent, res.reason, ops.calls), (False, "own_group", []))
ops = SpyOps([], own_pgrp=1)
res = procid.signal_group_verified(rec, 15, FakeReader(live), ops=ops)
C.check("group: a different own group does not block a verified leader", (res.sent, res.reason), (True, "signalled"))
ops = SpyOps([], pidfd=True)
res = procid.signal_group_verified(rec, 15, FakeReader(live), ops=ops)
C.check("group + pidfd: the liveness poll runs IMMEDIATELY before killpg (after every identity read)",
        ([c[0] for c in ops.calls], res.sent), (["pidfd_open", "pidfd_exited", "killpg", "close"], True))
ops = SpyOps([], pidfd=True, exited=True)
res = procid.signal_group_verified(rec, 15, FakeReader(live), ops=ops)
C.check("group + pidfd: a leader that exited after the identity check -> no killpg, fd closed",
        (res.sent, res.reason, [c[0] for c in ops.calls]), (False, "gone", ["pidfd_open", "pidfd_exited", "close"]))
ops = SpyOps([], pidfd=True)
order = []
fr = FakeReader(live, log=order)
ops.log = order
procid.signal_group_verified(rec, 15, fr, ops=ops)
C.check("group + pidfd: the last read before the killpg is the liveness poll (not an identity read)",
        order[order.index("killpg") - 1], "pidfd_exited")
ops = SpyOps([])
res = procid.signal_group_verified(rec, 15, FakeReader(live), ops=ops)
C.check("group without pidfd (macOS): the residual is documented, the call is still identity + leader checked",
        (res.sent, [c[0] for c in ops.calls]), (True, ["killpg"]))
C.true("the docstring states the residual race honestly",
       "residual" in procid.signal_group_verified.__doc__.lower() and "recycl" in procid.signal_group_verified.__doc__.lower())
real_ops = procid.SignalOps
C.check("the real SignalOps knows the own-group and the liveness syscalls",
        (callable(real_ops.getpgrp), callable(real_ops.pidfd_exited)), (True, True))
_bad = os.open(os.devnull, os.O_RDONLY)
os.close(_bad)
C.raises_exc("a descriptor the poll cannot answer for (closed) is unverifiable, never 'exited' or 'alive'", WorkerError,
             lambda: procid.SignalOps.pidfd_exited(_bad))
if procid.SignalOps.pidfd_open is not None and sys.platform.startswith("linux"):
    import subprocess as _sp
    ch = _sp.Popen([sys.executable, "-c", "import os,time; os.setsid(); time.sleep(30)"])
    try:
        pfd = os.pidfd_open(ch.pid)
        C.check("real pidfd: a live process is not exited", procid.SignalOps.pidfd_exited(pfd), False)
        ch.kill()
        ch.wait()
        C.check("real pidfd: an exited process is", procid.SignalOps.pidfd_exited(pfd), True)
        os.close(pfd)
    finally:
        ch.kill()
    # descriptor numbers above FD_SETSIZE (1023): select() raises ValueError on them, poll() does not
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    want = 2100
    ch = _sp.Popen([sys.executable, "-c", "import os,time; os.setsid(); time.sleep(30)"])
    hi = None
    try:
        if hard != resource.RLIM_INFINITY and hard < want:
            print("  skip: high pidfd (hard RLIMIT_NOFILE %d < %d)" % (hard, want))
        else:
            if soft != resource.RLIM_INFINITY and soft < want:
                resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
            try:
                pfd = os.pidfd_open(ch.pid)
                hi = os.dup2(pfd, 1500)
                os.close(pfd)
                C.check("high pidfd: the descriptor number is above FD_SETSIZE", hi > 1023, True)
                C.check("high pidfd: a live process is not exited (select would raise ValueError)", procid.SignalOps.pidfd_exited(hi), False)
                ch.kill()
                ch.wait()
                C.check("high pidfd: an exited process is", procid.SignalOps.pidfd_exited(hi), True)
            finally:
                resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
    finally:
        ch.kill()
        ch.wait()
        if hi is not None:
            os.close(hi)
else:
    print("  skip: real pidfd cases (no pidfd_open on %s)" % sys.platform)

# readers: pure parsers first
def stat_line(comm, start="987654", state="S"):
    # fields 1..52; field 22 is starttime
    f = [str(7), "(%s)" % comm, state] + ["0"] * 18 + [start] + ["0"] * 30
    return " ".join(f)


C.check("proc stat: starttime is field 22", procid.parse_proc_stat(stat_line("sleep")), "987654")
C.check("proc stat: a comm with spaces and parens does not shift the fields",
        procid.parse_proc_stat(stat_line("a) b (c d")), "987654")
C.check("proc stat: a comm that looks like numbers", procid.parse_proc_stat(stat_line("1 2 3 4")), "987654")
for label, bad in (("empty", ""), ("no paren", "7 sleep S 1"), ("too short", "7 (x) S 1 2 3"),
                   ("non-numeric start", stat_line("x", start="abc"))):
    C.raises("proc stat parser: %s is unverifiable" % label, "unverifiable", lambda bad=bad: procid.parse_proc_stat(bad))


def kinfo(pid, sec, usec, size=648):
    b = bytearray(size)
    struct.pack_into("@qi", b, 0, sec, usec)
    struct.pack_into("@i", b, 40, pid)
    return bytes(b)


C.check("kinfo_proc: p_starttime parsed as sec.usec", procid.parse_kinfo_proc(kinfo(55, 1794832168, 95794), 55), "1794832168.095794")
C.raises("kinfo_proc: a pid that is not the one asked about is unverifiable", "unverifiable",
         lambda: procid.parse_kinfo_proc(kinfo(56, 1, 1), 55))
C.raises("kinfo_proc: an unexpected structure size is unverifiable", "unverifiable",
         lambda: procid.parse_kinfo_proc(kinfo(55, 1, 1, size=600), 55))
C.raises("kinfo_proc: a zero start time is unverifiable", "unverifiable",
         lambda: procid.parse_kinfo_proc(kinfo(55, 0, 0), 55))

dr = procid.DarwinReader(sysctl_kinfo=lambda pid: b"", sysctl_bootsession=lambda: "UUID-1")
C.raises_exc("darwin reader: an empty sysctl answer means the process is gone", ProcessLookupError, lambda: dr.start_time(55))
dr = procid.DarwinReader(sysctl_kinfo=lambda pid: kinfo(55, 10, 20), sysctl_bootsession=lambda: "UUID-1")
C.check("darwin reader: start time via the injected sysctl", dr.start_time(55), "10.000020")
C.check("darwin reader: boot session via the injected sysctl", dr.boot_session(), "UUID-1")
C.raises("darwin reader: a failing boot-session sysctl is unverifiable", "unverifiable",
         lambda: procid.DarwinReader(sysctl_kinfo=None, sysctl_bootsession=lambda: None).boot_session())
C.raises("darwin reader: an empty boot session is unverifiable", "unverifiable",
         lambda: procid.DarwinReader(sysctl_kinfo=None, sysctl_bootsession=lambda: "").boot_session())
ur = procid.default_reader("freebsd14")
C.check("an unsupported platform gets the fail-closed reader", type(ur).__name__, "UnverifiableReader")
C.raises("... start_time", "unverifiable", lambda: ur.start_time(1))
C.raises("... boot_session", "unverifiable", lambda: ur.boot_session())
C.check("darwin gets the DarwinReader", type(procid.default_reader("darwin")).__name__, "DarwinReader")
C.check("linux gets the LinuxReader", type(procid.default_reader("linux")).__name__, "LinuxReader")

# r1 B1: the boot UUID is the ONLY boot identity; boot time is diagnostic and never a boot epoch
bt = {"v": "1000.000000"}
rdr = procid.DarwinReader(sysctl_kinfo=lambda pid: kinfo(55, 10, 20), sysctl_bootsession=lambda: "UUID-1",
                          sysctl_boottime=lambda: bt["v"])
recorded = PI(pid=55, start_time="10.000020", boot_session=rdr.boot_session(), pgid=55)
C.check("macOS identity: the boot session is the UUID alone", rdr.boot_session(), "UUID-1")
C.check("macOS: boot time is exposed as a diagnostic", procid.boot_diagnostic(rdr), {"boot_session": "UUID-1", "boot_time": "1000.000000"})
bt["v"] = "1000.000000"
before = procid.check_identity(recorded, rdr)
bt["v"] = "5000.123456"              # the wall clock was STEPPED forward by NTP/a person: kern.boottime moves, no reboot
C.check("a wall-clock step (kern.boottime moved, same boot UUID) is NOT a new boot epoch",
        (before, procid.check_identity(recorded, rdr), rdr.boot_session()), ("match", "match", "UUID-1"))
bt["v"] = "-3.000000"
C.check("... nor a step backwards", procid.check_identity(recorded, rdr), "match")
rdr2 = procid.DarwinReader(sysctl_kinfo=lambda pid: kinfo(55, 10, 20), sysctl_bootsession=lambda: "UUID-2",
                           sysctl_boottime=lambda: "1000.000000")
C.check("a changed boot UUID IS a reboot even when boot time is identical",
        procid.check_identity(recorded, rdr2), "other_boot")
bad = procid.DarwinReader(sysctl_kinfo=lambda pid: kinfo(55, 10, 20), sysctl_bootsession=lambda: "UUID-1",
                          sysctl_boottime=lambda: (_ for _ in ()).throw(OSError("sysctl failed")))
C.check("an unreadable boot time never breaks identity (diagnostic only)",
        (bad.boot_session(), procid.boot_diagnostic(bad)["boot_time"]), ("UUID-1", None))
C.check("the Linux reader has no boot-time diagnostic and identity does not need one",
        procid.boot_diagnostic(procid.LinuxReader(proc="/nonexistent-proc-for-test"), swallow=True)["boot_session"], None)

# the real host
rd = procid.default_reader()
bs = rd.boot_session()
C.true("real boot session is a non-empty string", isinstance(bs, str) and bs)
C.check("real boot session is stable", rd.boot_session(), bs)
cur = procid.current_identity(rd)
C.check("current_identity names this process", (cur.pid, cur.pgid, cur.boot_session), (os.getpid(), os.getpgid(0), bs))
C.true("current_identity has a start time", isinstance(cur.start_time, str) and cur.start_time)
C.check("current_identity matches itself", procid.check_identity(cur, rd), "match")
C.check("two identities of one process differ only in the token", (procid.current_identity(rd).token != cur.token,
        procid.current_identity(rd).start_time == cur.start_time), (True, True))
C.check("the token is 32 hex chars", bool(re.fullmatch(r"[0-9a-f]{32}", cur.token)), True)
t0 = _time.time()
child = subprocess.Popen(["sleep", "60"])
t1 = _time.time()
try:
    ci = procid.identity_of(child.pid, rd)
    st_sec = float(ci.start_time) if sys.platform == "darwin" else None
    if st_sec is not None:
        C.true("macOS start time falls between just-before and just-after the spawn",
               t0 - 2 <= st_sec <= t1 + 2)
        env = dict(os.environ, LC_ALL="C")
        out = subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(child.pid)], capture_output=True,
                             text=True, env=env).stdout.strip()
        lt = _time.mktime(_time.strptime(out, "%a %b %d %H:%M:%S %Y"))
        C.check("macOS sysctl start time agrees with ps -o lstart= (oracle, test only)", int(st_sec), int(lt))
        C.check("macOS boot session equals `sysctl -n kern.bootsessionuuid` (oracle, test only)", bs,
                subprocess.run(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], capture_output=True,
                               text=True).stdout.strip())
    elif sys.platform.startswith("linux"):
        C.check("Linux boot session is /proc boot_id", bs,
                open("/proc/sys/kernel/random/boot_id").read().strip())
    C.check("a live child matches", procid.check_identity(ci, rd), "match")
    forged = PI(pid=ci.pid, start_time=ci.start_time + "1", boot_session=ci.boot_session)
    res = procid.signal_verified(forged, 15, rd)
    C.check("real PID reuse simulation: a forged start time is refused", (res.sent, res.reason), (False, "reused"))
    C.check("... and the real process is still alive", child.poll(), None)
    res = procid.signal_verified(ci, 15, rd)
    C.check("the verified child is signalled", (res.sent, res.reason), (True, "signalled"))
    C.check("... and dies of SIGTERM", child.wait(timeout=10), -15)
    C.check("a reaped child is gone", procid.check_identity(ci, rd), "gone")
    res = procid.signal_verified(ci, 15, rd)
    C.check("a reaped child is not signalled again", (res.sent, res.reason), (False, "gone"))
finally:
    if child.poll() is None:
        child.kill()
        child.wait()

leader = subprocess.Popen(["sh", "-c", "sleep 60 & sleep 60 & wait"], start_new_session=True)
try:
    li = procid.identity_of(leader.pid, rd)
    C.check("a session leader's pgid is its pid", li.pgid, leader.pid)
    res = procid.signal_group_verified(li, 15, rd)
    C.check("the real group is signalled", (res.sent, res.reason), (True, "signalled"))
    leader.wait(timeout=10)
    deadline = _time.time() + 10
    gone = False
    while _time.time() < deadline:
        try:
            os.killpg(li.pgid, 0)
        except ProcessLookupError:
            gone = True
            break
        _time.sleep(0.05)
    C.check("every member of the group died with it", gone, True)
finally:
    if leader.poll() is None:
        os.killpg(leader.pid, 9)
        leader.wait()
C.check("a nonexistent pid is gone for the real reader", procid.check_identity(
    PI(pid=2 ** 22 - 3, start_time="1.000001", boot_session=bs), rd), "gone")

T.cleanup(ROOT)
C.done()
