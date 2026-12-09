"""Process identity and verified signalling (plan §5.2, §8.9; AC-14.4). Standard library only.

A process identity is (pid, kernel start time, `node_boot_session`, pgid, random token). The
pid alone proves nothing (pids are reused); a signal is sent only after the live process's start
time and the boot session equal the recorded ones, and never to a pid that could address more
than one process (0, 1, negative, ourselves).

Where the facts come from (no executed binary — nothing on the trusted path is spawned):

* Linux: start time = `/proc/<pid>/stat` field 22 (clock ticks since boot, a string), boot
  session = `/proc/sys/kernel/random/boot_id`. Signals go through `pidfd_open` ->
  verify -> `pidfd_send_signal` where the kernel and Python (>= 3.9) provide them, so the pid
  cannot be recycled between the check and the signal; otherwise as macOS.
* macOS: start time = `kinfo_proc.kp_proc.p_starttime` via `sysctl({CTL_KERN, KERN_PROC,
  KERN_PROC_PID, pid})` through ctypes (rendered "sec.usec"); boot session =
  `sysctl kern.bootsessionuuid`, which is the ONLY boot identity (plan §19 B1). `kern.boottime` is
  diagnostic metadata (`boot_diagnostic`) and never establishes a new boot epoch: it moves when the
  wall clock is stepped, and a false "the node rebooted" would be a false barrier (plan §8.7 (a)). The structure
  offsets (p_starttime at 0, p_pid at 40, size 648) are checked on every read and any
  disagreement is `unverifiable`: verified on Apple Silicon (macOS 26) against `ps -o lstart=`
  by the suite; Intel macs share the LP64 layout but are UNVERIFIED. macOS has no pidfd: the
  signal is `kill` after verifying, then a re-verify reports a recycled pid (`race_detected`);
  that residual race is stated in plan §15.
* Any other platform: `UnverifiableReader` — every read is `unverifiable` (fail closed).
"""
from __future__ import annotations

import errno
import os
import secrets
import select
import signal
import struct
import sys

from .errors import WorkerError

# ── identity record ──────────────────────────────────────────────────────────────────────


def _nonempty_str(v):
    return isinstance(v, str) and v != ""


class ProcessIdentity:
    __slots__ = ("pid", "start_time", "boot_session", "pgid", "token")

    def __init__(self, pid, start_time, boot_session, pgid=None, token=None):
        if isinstance(pid, bool) or not isinstance(pid, int):
            raise ValueError("pid must be an int")
        if not _nonempty_str(start_time) or not _nonempty_str(boot_session):
            raise ValueError("start_time and boot_session must be non-empty strings")
        if pgid is not None and (isinstance(pgid, bool) or not isinstance(pgid, int)):
            raise ValueError("pgid must be an int or None")
        if token is not None and not _nonempty_str(token):
            raise ValueError("token must be a non-empty string or None")
        object.__setattr__(self, "pid", pid)
        object.__setattr__(self, "start_time", start_time)
        object.__setattr__(self, "boot_session", boot_session)
        object.__setattr__(self, "pgid", pgid)
        object.__setattr__(self, "token", token)

    def __setattr__(self, name, value):
        raise AttributeError("ProcessIdentity is immutable")

    def _key(self):
        return (self.pid, self.start_time, self.boot_session, self.pgid, self.token)

    def __eq__(self, other):
        return isinstance(other, ProcessIdentity) and self._key() == other._key()

    def __hash__(self):
        return hash(self._key())

    def __repr__(self):
        return "ProcessIdentity(pid=%r, start_time=%r, boot_session=%r, pgid=%r)" % (
            self.pid, self.start_time, self.boot_session, self.pgid)

    def to_dict(self):
        return {"pid": self.pid, "start_time": self.start_time, "boot_session": self.boot_session,
                "pgid": self.pgid, "token": self.token}

    @classmethod
    def from_dict(cls, d):
        if not isinstance(d, dict):
            raise ValueError("identity must be an object")
        for k in ("pid", "start_time", "boot_session"):
            if k not in d:
                raise ValueError("identity lacks %r" % k)
        return cls(d["pid"], d["start_time"], d["boot_session"], d.get("pgid"), d.get("token"))


# ── readers ──────────────────────────────────────────────────────────────────────────────


def _unverifiable(message, **detail):
    return WorkerError("unverifiable", message, detail)


def parse_proc_stat(text):
    """Field 22 (`starttime`) of /proc/<pid>/stat. `comm` (field 2) may hold spaces and
    parentheses, so fields are counted after the LAST ')'."""
    i = text.rfind(")")
    if i < 0:
        raise _unverifiable("malformed /proc stat")
    rest = text[i + 1:].split()
    # rest[0] is field 3 (state); field 22 is rest[19]
    if len(rest) < 20 or not rest[19].isdigit():
        raise _unverifiable("malformed /proc stat")
    return rest[19]


class LinuxReader:
    def __init__(self, proc="/proc"):
        self.proc = proc

    def start_time(self, pid):
        try:
            with open("%s/%d/stat" % (self.proc, pid), "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except (FileNotFoundError, ProcessLookupError):
            raise ProcessLookupError(pid) from None
        except OSError as e:
            raise _unverifiable("cannot read /proc/%d/stat: %s" % (pid, e)) from None
        return parse_proc_stat(text)

    def boot_session(self):
        try:
            with open("%s/sys/kernel/random/boot_id" % self.proc, "r", encoding="ascii") as f:
                v = f.read().strip()
        except (OSError, UnicodeDecodeError) as e:
            raise _unverifiable("cannot read boot_id: %s" % e) from None
        if not v:
            raise _unverifiable("empty boot_id")
        return v

    def pgid(self, pid):
        try:
            return os.getpgid(pid)
        except ProcessLookupError:
            raise ProcessLookupError(pid) from None


_KINFO_SIZE = 648       # sizeof(struct kinfo_proc), LP64 macOS (arm64 and x86_64)
_KINFO_PID_OFFSET = 40  # offsetof(struct kinfo_proc, kp_proc.p_pid)


def parse_kinfo_proc(buf, pid):
    """`p_starttime` ("sec.usec") from a `kinfo_proc` buffer, after checking the structure looks
    like the one we know: right size, and `p_pid` equal to the pid asked about."""
    if len(buf) != _KINFO_SIZE:
        raise _unverifiable("unexpected kinfo_proc size %d" % len(buf))
    got_pid = struct.unpack_from("@i", buf, _KINFO_PID_OFFSET)[0]
    if got_pid != pid:
        raise _unverifiable("kinfo_proc names pid %d, asked %d" % (got_pid, pid))
    sec, usec = struct.unpack_from("@qi", buf, 0)
    if sec <= 0 or not 0 <= usec < 1000000:
        raise _unverifiable("implausible p_starttime")
    return "%d.%06d" % (sec, usec)


def _libc():
    import ctypes
    return ctypes, ctypes.CDLL(None, use_errno=True)


def _darwin_sysctl_kinfo(pid):
    """Raw kinfo_proc bytes for `pid`, b"" when no such process."""
    ctypes, libc = _libc()
    mib = (ctypes.c_int * 4)(1, 14, 1, pid)  # CTL_KERN, KERN_PROC, KERN_PROC_PID
    size = ctypes.c_size_t(0)
    if libc.sysctl(mib, 4, None, ctypes.byref(size), None, 0) != 0:
        raise _unverifiable("sysctl kern.proc.pid size query failed (errno %d)" % ctypes.get_errno())
    if size.value == 0:
        return b""
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 4, buf, ctypes.byref(size), None, 0) != 0:
        if ctypes.get_errno() == errno.ENOMEM:
            raise _unverifiable("kinfo_proc changed size under us")
        raise _unverifiable("sysctl kern.proc.pid failed (errno %d)" % ctypes.get_errno())
    return buf.raw[:size.value]


def _darwin_sysctl_bootsession():
    ctypes, libc = _libc()
    size = ctypes.c_size_t(0)
    if libc.sysctlbyname(b"kern.bootsessionuuid", None, ctypes.byref(size), None, 0) != 0:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctlbyname(b"kern.bootsessionuuid", buf, ctypes.byref(size), None, 0) != 0:
        return None
    return buf.value.decode("ascii", "replace")


def _darwin_sysctl_boottime():
    """`kern.boottime` as "sec.usec" (a struct timeval): wall-clock based, so DIAGNOSTIC ONLY."""
    ctypes, libc = _libc()
    size = ctypes.c_size_t(0)
    if libc.sysctlbyname(b"kern.boottime", None, ctypes.byref(size), None, 0) != 0 or size.value != 16:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctlbyname(b"kern.boottime", buf, ctypes.byref(size), None, 0) != 0:
        return None
    sec, usec = struct.unpack("@qi", buf.raw[:12])
    return "%d.%06d" % (sec, usec)


class DarwinReader:
    def __init__(self, sysctl_kinfo=_darwin_sysctl_kinfo, sysctl_bootsession=_darwin_sysctl_bootsession,
                 sysctl_boottime=_darwin_sysctl_boottime):
        self._kinfo = sysctl_kinfo
        self._boot = sysctl_bootsession
        self._boottime = sysctl_boottime

    def boot_time(self):
        """Diagnostic only (plan §19 B1): the wall-clock boot time, or None when it cannot be read. It is
        never part of any identity and never compared: a stepped system clock moves it without a reboot."""
        try:
            v = self._boottime() if self._boottime is not None else None
        except Exception:  # noqa: BLE001 - a diagnostic never fails an identity check
            return None
        return v if isinstance(v, str) and v else None

    def start_time(self, pid):
        buf = self._kinfo(pid)
        if not buf:
            raise ProcessLookupError(pid)
        return parse_kinfo_proc(buf, pid)

    def boot_session(self):
        v = self._boot()
        if not v:
            raise _unverifiable("kern.bootsessionuuid unavailable")
        return v

    def pgid(self, pid):
        try:
            return os.getpgid(pid)
        except ProcessLookupError:
            raise ProcessLookupError(pid) from None


class UnverifiableReader:
    """Fail closed where start times and boot sessions cannot be read reliably."""

    def __init__(self, platform=None):
        self.platform = platform

    def _no(self):
        raise _unverifiable("process identity is not implemented for platform %r" % (self.platform,))

    def start_time(self, pid):
        self._no()

    def boot_session(self):
        self._no()

    def pgid(self, pid):
        self._no()


def default_reader(platform=None):
    platform = sys.platform if platform is None else platform
    if platform.startswith("linux"):
        return LinuxReader()
    if platform == "darwin":
        return DarwinReader()
    return UnverifiableReader(platform)


def start_epoch(start_time, reader=None):
    """The wall-clock instant (epoch seconds, +/- a second or two) at which a process with this recorded `start_time`
    started, or None when it cannot be placed in time (an injected or unknown format, an unreadable boot time).
    macOS records "sec.usec" (already an epoch instant); Linux records clock ticks since boot (`/proc/<pid>/stat`
    field 22): epoch = `btime` of `/proc/stat` + ticks / `SC_CLK_TCK`. Used only to ask "could a file last modified at
    T hold a registration of this process?" (`fence.JournalRegistry`): None always means "assume it could"."""
    if not isinstance(start_time, str):
        return None
    try:
        if "." in start_time:
            v = float(start_time)
            return v if v > 86400 * 365 else None
        ticks = int(start_time)
        proc = getattr(reader, "proc", "/proc") if reader is not None else "/proc"
        with open("%s/stat" % proc, "r", encoding="ascii") as f:
            for line in f:
                if line.startswith("btime "):
                    return int(line.split()[1]) + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return None


def exe_path(pid):
    """The resolved executable path of `pid` (None when it cannot be read: not our process, gone, no
    permission). Best-effort identity evidence for a SOCKET PEER, never a proof of its own: a pid can be
    recycled between the kernel's answer and this read, so it only ever narrows an allowlist whose primary
    key is the kernel-reported uid. Linux: `/proc/<pid>/exe`; macOS: `proc_pidpath` (libproc)."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    try:
        if sys.platform.startswith("linux"):
            return os.path.realpath(os.readlink("/proc/%d/exe" % pid))
        if sys.platform == "darwin":
            ctypes, libc = _libc()
            buf = ctypes.create_string_buffer(4096)
            n = libc.proc_pidpath(pid, buf, 4096)
            if n <= 0:
                return None
            return os.path.realpath(buf.value.decode("utf-8", "surrogateescape"))
    except (OSError, ValueError, AttributeError):
        return None
    return None


def boot_diagnostic(reader=None, *, swallow=False):
    """`{"boot_session": <the authoritative boot identity>, "boot_time": <diagnostic or None>}`. The boot
    time exists only to help a human read a journal ("the clock was stepped, the boot UUID did not change");
    nothing compares it and nothing derives a boot epoch from it (plan §19 B1). With `swallow` an unreadable
    boot session is reported as None instead of raised."""
    reader = default_reader() if reader is None else reader
    try:
        session = reader.boot_session()
    except WorkerError:
        if not swallow:
            raise
        session = None
    bt = getattr(reader, "boot_time", None)
    return {"boot_session": session, "boot_time": bt() if callable(bt) else None}


# ── identities ───────────────────────────────────────────────────────────────────────────


def identity_of(pid, reader=None, token=None):
    """The live identity of `pid` (raises ProcessLookupError when it does not exist)."""
    reader = default_reader() if reader is None else reader
    boot = reader.boot_session()
    start = reader.start_time(pid)
    return ProcessIdentity(pid, start, boot, reader.pgid(pid), token)


def current_identity(reader=None):
    """This process, with a fresh random per-process token."""
    return identity_of(os.getpid(), reader, secrets.token_hex(16))


def check_identity(recorded, reader=None):
    """Compare a recorded identity with the live process on that pid:
    "match" | "gone" (no such process) | "reused" (another process, other start time) |
    "other_boot" (the node rebooted since: every process of that boot is dead).
    The boot session is compared first, so a recorded identity from another boot never
    touches the pid. An unreadable fact raises `unverifiable`."""
    reader = default_reader() if reader is None else reader
    if reader.boot_session() != recorded.boot_session:
        return "other_boot"
    try:
        start = reader.start_time(recorded.pid)
    except ProcessLookupError:
        return "gone"
    return "match" if start == recorded.start_time else "reused"


# ── verified signalling ──────────────────────────────────────────────────────────────────

ALLOWED_SIGNALS = frozenset((signal.SIGTERM, signal.SIGKILL, signal.SIGINT, signal.SIGHUP,
                             signal.SIGSTOP, signal.SIGCONT))


class SignalOps:
    """The signalling syscalls, injectable so tests assert exactly what would be sent. `pidfd_open`
    is None where the platform has none."""

    kill = staticmethod(os.kill)
    killpg = staticmethod(os.killpg)
    close = staticmethod(os.close)
    getpgrp = staticmethod(os.getpgrp)
    pidfd_open = staticmethod(os.pidfd_open) if hasattr(os, "pidfd_open") else None
    pidfd_send_signal = staticmethod(signal.pidfd_send_signal) if hasattr(signal, "pidfd_send_signal") else None

    @staticmethod
    def pidfd_exited(fd):
        """True once the process behind a pidfd has terminated (the descriptor turns readable)."""
        # `poll`, not `select`: select raises ValueError for descriptor numbers above FD_SETSIZE (1023), which a busy verifier reaches
        try:
            p = select.poll()
            p.register(fd, select.POLLIN)
            events = p.poll(0)
        except (OSError, ValueError, OverflowError, TypeError) as e:
            raise _unverifiable("cannot poll the pidfd: %s" % e) from None
        for _, ev in events:
            if ev & (select.POLLERR | select.POLLNVAL):
                raise _unverifiable("the pidfd is not pollable (revents 0x%x)" % ev)
            if ev & select.POLLIN:
                return True
        return False


class SignalResult:
    __slots__ = ("sent", "reason", "method", "race_detected")

    def __init__(self, sent, reason, method=None, race_detected=False):
        self.sent, self.reason, self.method, self.race_detected = sent, reason, method, race_detected

    def __repr__(self):
        return "SignalResult(sent=%r, reason=%r, method=%r, race_detected=%r)" % (
            self.sent, self.reason, self.method, self.race_detected)


def _check_signal(sig):
    if isinstance(sig, bool) or not isinstance(sig, int) or sig not in ALLOWED_SIGNALS:
        raise ValueError("signal %r is not one of %s" % (sig, sorted(int(s) for s in ALLOWED_SIGNALS)))


def _forbidden(pid):
    return isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1 or pid == os.getpid()


def _pin(ops, pid):
    """pidfd for `pid`, or None when unavailable. ProcessLookupError means it exited."""
    if ops.pidfd_open is None or ops.pidfd_send_signal is None:
        return None
    try:
        return ops.pidfd_open(pid)
    except OSError as e:
        if e.errno in (errno.ENOSYS, errno.EPERM, errno.EINVAL):
            return None
        raise


def signal_verified(recorded, sig, reader=None, *, ops=None):
    """Signal the process named by `recorded` only if it is still that process.

    Linux with pidfd: pidfd_open -> verify -> pidfd_send_signal (the pid cannot be recycled while
    the fd is open). Otherwise verify -> kill -> re-verify; a pid recycled between the signal and
    the re-verify is reported in `race_detected`. A forbidden target (pid <= 1, ourselves) or a
    mismatch sends nothing."""
    _check_signal(sig)
    reader = default_reader() if reader is None else reader
    ops = SignalOps if ops is None else ops
    if _forbidden(recorded.pid):
        return SignalResult(False, "forbidden_target")
    try:
        fd = _pin(ops, recorded.pid)
    except ProcessLookupError:
        return SignalResult(False, "gone", "pidfd")
    if fd is not None:
        try:
            state = check_identity(recorded, reader)
            if state != "match":
                return SignalResult(False, state, "pidfd")
            ops.pidfd_send_signal(fd, sig)
            return SignalResult(True, "signalled", "pidfd")
        finally:
            ops.close(fd)
    state = check_identity(recorded, reader)
    if state != "match":
        return SignalResult(False, state, "kill")
    try:
        ops.kill(recorded.pid, sig)
    except ProcessLookupError:
        return SignalResult(False, "gone", "kill")
    after = check_identity(recorded, reader)
    return SignalResult(True, "signalled", "kill", race_detected=after == "reused")


def signal_group_verified(recorded, sig, reader=None, *, ops=None):
    """Signal the process group of a verified, live group LEADER (recorded pgid == pid, and the
    live pgid still == pid). A live leader keeps its pgid from being reused; once it is gone the
    group id is nobody's to signal. Anything else sends nothing.

    Guards, in order: a forbidden pid (<= 1, ourselves); a leader whose group is OUR group
    (`getpgrp() == pid`: `killpg` would signal this very process: `own_group`); the identity
    (start time + boot session) and the live pgid; and, where the platform has pidfds, a liveness
    poll of the pinned pidfd IMMEDIATELY before `killpg` (a leader that exited since the identity
    reads is `gone`).

    **Residual race (stated, plan §15).** `killpg` takes a number, not a descriptor. Between the last
    check and the syscall the leader could exit; the group id is then free only once every member of
    the group has exited too, and a recycled pid must then become a new group leader before the signal
    lands. That needs the whole group to die, the pid counter to wrap and the kernel to hand the same
    number out again inside the window of two syscalls; it is not eliminated, only narrowed to that.
    Without a pidfd (macOS) the window is the span from the identity re-read to `killpg`; there is no
    descriptor to hold and no liveness poll, so the same recycling argument applies over a slightly
    longer span."""
    _check_signal(sig)
    reader = default_reader() if reader is None else reader
    ops = SignalOps if ops is None else ops
    if _forbidden(recorded.pid):
        return SignalResult(False, "forbidden_target")
    if recorded.pgid != recorded.pid:
        return SignalResult(False, "not_leader")
    own = getattr(ops, "getpgrp", os.getpgrp)()
    if own == recorded.pid:
        return SignalResult(False, "own_group", "killpg")
    try:
        fd = _pin(ops, recorded.pid)
    except ProcessLookupError:
        return SignalResult(False, "gone", "pidfd")
    try:
        state = check_identity(recorded, reader)
        if state != "match":
            return SignalResult(False, state, "killpg")
        try:
            live_pgid = reader.pgid(recorded.pid)
        except ProcessLookupError:
            return SignalResult(False, "gone", "killpg")
        if live_pgid != recorded.pid:
            return SignalResult(False, "not_leader", "killpg")
        if fd is not None and getattr(ops, "pidfd_exited", SignalOps.pidfd_exited)(fd):
            return SignalResult(False, "gone", "killpg")
        try:
            ops.killpg(recorded.pid, sig)
        except ProcessLookupError:
            return SignalResult(False, "gone", "killpg")
        return SignalResult(True, "signalled", "killpg")
    finally:
        if fd is not None:
            ops.close(fd)
