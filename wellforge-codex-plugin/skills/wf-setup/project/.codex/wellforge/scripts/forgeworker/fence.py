"""The attempt fence (WF-008 T5; plan §5.2, §8.1-8.5): the code that makes "no Docker mutation and no
credential byte after the seal" true. Standard library only (forgerun is imported lazily by the
store adapters, never by the fence itself).

Per (run, attempt), under the service-owned runs root (every path through `fs.py`: owner-only,
`O_NOFOLLOW`, descriptor-relative):

* `ctl.lock`   held by the one controller process for its lifetime (`become_controller`);
* `ops.lock`   bounded holds around every Docker mutation (`acquire`, `guarded_call`,
               `bootstrap_hold`, `seal`);
* `seal`       insert-only file, created atomically (temp + `link`), fsynced with its directory;
* `ops.journal` append-only JSON lines, each fsynced (`F_FULLFSYNC` on macOS): registrations,
               `may_execute` before the first request byte, outcomes, seal, grants.

**Identity.** After `flock`, `fstat(fd)` must equal `lstat(name)` under the attempt directory, and
the directory's `(dev, ino)` recorded at open must equal a fresh walk of the path from `/`. A
mismatch is never proceeded on: the lock is dropped and re-tried until the deadline, then
`fs_unsafe_path/replaced`. A lock file whose identity differs from the one this fence first saw is
a mismatch forever. The files are never unlinked or replaced by this module.

**Registration.** Signals that Python would turn into exceptions are blocked from the successful
`flock` until the `lock.acquired` line (pid, start time, boot session, role, attempt) is durable.
A holder that is alive but has no unreleased matching `lock.acquired` is *unidentified*: waiters
wait at most T_v and report `lock_owner_unidentified`; nothing is ever terminated, replaced or
reassigned on that evidence. An identified holder that does not let go in T_v is reported
(`verifier_busy`, or `timeout` for a controller), never terminated.

**Roles.** One (role, run, attempt) per process (`ProcessRoles`, `role_conflict`). A verifier may
signal only the registered controller of the same attempt, through `procid`'s verified signalling,
and never after its own deadline (`terminate_controller`).

**Not here (interfaces for later tasks):** tombstones, settlement and barriers (T7); runtime
registration, daemon continuity and `daemon_epoch` (T6: the `continuity` and `daemon_epoch`
callables); the controller process wrapper (T13).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import secrets
import signal
import stat
import threading
import time
import weakref

from . import fs, procid
from .clock import Deadline, MonotonicClock, Timeouts
from .errors import WorkerError

ROLES = ("controller", "verifier", "inspector", "scheduler", "admin")
LOCK_ROLES = ("controller", "verifier")
MAX_JOURNAL = 16 * 1024 * 1024
JOURNAL_RESERVE = 1024 * 1024        # room kept for the records that CLOSE what is already open (outcome, release, seal)
MAX_LINE = 16 * 1024
SCAN_MAX = 256 * 1024 * 1024         # the registry reads a journal this far (streaming); beyond it the journal is unreadable
_CRITICAL_EVENTS = frozenset(("outcome", "lock.released", "seal.written", "seal.recorded"))
MAX_SEAL = 4096
POLL = 0.01
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_GRANT = re.compile(r"[A-Z][A-Z0-9_]{0,63}\Z")
_META_KEYS = ("name", "nonce", "object_id", "runtime", "daemon", "endpoint", "daemon_epoch")
_REG_EVENTS = ("ctl.registered", "lock.acquired", "process.registered")


class FenceViolation(RuntimeError):
    """A programming error against the fence's contract (a request outside a hold, a second hold,
    an operation the hold was not opened for). Not a worker error code: it must never be handled."""


class LeaseStatus:
    """What a WF-007 lease read answers: does this holder and token still own the task, and for how
    many more seconds (store clock). `held=False` or `remaining <= 0` refuses (plan §8.2)."""

    def __init__(self, held, remaining):
        self.held, self.remaining = bool(held), float(remaining)


# ── WF-007 adapters (lazy: the fence itself never imports forgerun at module load) ────────
def store_lease_reader(store, run_id, task_id, holder, token):
    """A `lease_reader` over a `forgerun.Store`: READ-ONLY (it never moves a task to
    `recovery_required` the way a holder's own mutation would). `held` is False unless the task still
    carries exactly this (holder, token) in state claimed/running; `remaining` is store-clock seconds."""
    def read():
        from forgerun.clock import parse_ts
        run = store.get_run(run_id)
        task = next((t for t in run["tasks"] if t["task_id"] == task_id), None)
        if (task is None or task["lease_holder"] != holder or task["lease_token"] != token
                or task["state"] not in ("claimed", "running") or task["lease_expires_at"] is None):
            return LeaseStatus(False, 0.0)
        left = (parse_ts(task["lease_expires_at"]) - parse_ts(store.clock.now())).total_seconds()
        return LeaseStatus(True, left)
    return read


def store_binding_reader(store, attempt_id):
    """A `binding_reader`: the `node_binding_digest` the attempt was bound with (None if unbound)."""
    def read():
        from forgerun import store as store_mod
        with store._read() as c:
            row = store_mod._one(c, "SELECT node_binding_digest FROM attempt_bindings WHERE attempt_id = ?",
                                 (attempt_id,))
        return None if row is None else row["node_binding_digest"]
    return read


def store_seal_recorder(store):
    """A `seal_recorder`: `forgerun.obligations.seal_attempt` (insert-only; the first seal stands)."""
    def record(attempt_id, seal_id, sealed_by, request_id):
        from forgerun import obligations
        return obligations.seal_attempt(store, attempt_id=attempt_id, seal_id=seal_id, sealed_by=sealed_by,
                                        request_id=request_id)
    return record


# ── process roles ─────────────────────────────────────────────────────────────────────────
class ProcessRoles:
    """One role and one attempt per process (plan §5.2). The module-level default is what
    production uses; tests inject their own to exercise several roles in one test process."""

    def __init__(self, reader=None):
        self._lock = threading.Lock()
        self._reader = reader
        self._entry = None
        self._identity = None

    def register(self, role, run_id, attempt_id):
        if role not in ROLES:
            raise WorkerError("role_conflict", "unknown role %r" % (role,), {"reason": "unknown_role"})
        with self._lock:
            want = (role, run_id, attempt_id)
            if self._entry is None:
                self._identity = procid.current_identity(self._reader)
                self._entry = want
            elif self._entry != want:
                raise WorkerError("role_conflict",
                                  "this process is already %s of %s/%s; it cannot be %s of %s/%s"
                                  % (self._entry + want), {"registered": list(self._entry), "wanted": list(want)})
            return self._identity

    def current(self):
        return self._entry

    def identity(self):
        return self._identity

    def _reset_in_child(self):
        self._lock = threading.Lock()
        self._entry = None
        self._identity = None


PROCESS_ROLES = ProcessRoles()
_FENCES = weakref.WeakSet()


def _after_fork_in_child():
    PROCESS_ROLES._reset_in_child()
    for f in list(_FENCES):
        f._abandon()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_in_child)


def _identity_dict(fence):
    ident = fence._roles.identity()
    return ident.to_dict() if ident is not None else None


class _NoHooks:
    def point(self, name):
        return None


# ── journal parsing and the node-wide registry ────────────────────────────────────────────
def parse_journal(data):
    """Lines of a journal. A line that is not a JSON object with a string `ev` (a torn tail, a
    tampered line) is reported as `{"ev": "corrupt"}`, never dropped silently."""
    out = []
    for raw in data.split(b"\n"):
        if not raw:
            continue
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            out.append({"ev": "corrupt"})
            continue
        out.append(obj if isinstance(obj, dict) and isinstance(obj.get("ev"), str) else {"ev": "corrupt"})
    return out


def _identity_of(entry):
    try:
        return procid.ProcessIdentity.from_dict(entry.get("identity"))
    except (ValueError, TypeError, AttributeError):
        return None


def _same_process(a, b):
    return (a.pid, a.start_time, a.boot_session) == (b.pid, b.start_time, b.boot_session)


class JournalRegistry:
    """Which (role, run, attempt) registrations name a process identity, from every attempt journal
    under the runs root.

    Every journal is read IN FULL, streaming and line by line (bounded memory), whatever its size up to `SCAN_MAX`: a
    journal larger than the readers' cap is not "unreadable", and a registration far beyond that cap is found, never
    assumed absent (plan §19 A4, Low #10). A journal that cannot be read at all (not a regular owner-only file, an I/O
    error, over `SCAN_MAX`, a line no fence could have written) is isolated to ITS attempt: it is skipped when it could
    not have held a registration of the process asked about - its last modification precedes that process's start - and
    otherwise the lookup is `lock_owner_unidentified`, naming the attempts that need attention (`detail["unreadable"]`).
    Nothing is ever read as "absent" from a journal that was not read, and an unreadable runs root answers
    `lock_owner_unidentified` for everyone: a process that cannot be shown to have exactly one role is never signalled."""

    MAX_ATTEMPTS = 20000

    def __init__(self, runs_root, *, owners=None, allow_sticky=False, reader=None):
        self.runs_root, self.owners, self.allow_sticky = runs_root, owners, allow_sticky
        self._reader = reader

    def lookup(self, identity):
        found, unreadable, count = [], [], 0
        try:
            rfd = fs.open_dir_chain(self.runs_root, owners=self.owners, allow_sticky=self.allow_sticky)
        except WorkerError as e:
            raise WorkerError("lock_owner_unidentified", "the registrations cannot be read: %s" % e.message,
                              {"reason": "registry_unreadable"}) from None
        try:
            for run in sorted(os.listdir(rfd)):
                if not _ID.match(run):
                    continue
                try:
                    run_fd = os.open(run, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=rfd)
                except OSError:
                    continue
                try:
                    for att in sorted(os.listdir(run_fd)):
                        if not _ID.match(att):
                            continue
                        count += 1
                        if count > self.MAX_ATTEMPTS:
                            raise WorkerError("lock_owner_unidentified", "too many attempts to scan",
                                              {"reason": "registry_too_large"})
                        rows, bad = self._scan(run_fd, run, att, identity)
                        found.extend(rows)
                        if bad is not None:
                            unreadable.append(bad)
                finally:
                    os.close(run_fd)
        except WorkerError as e:
            if e.code == "lock_owner_unidentified":
                raise
            raise WorkerError("lock_owner_unidentified", "the registrations cannot be read: %s" % e.message,
                              {"reason": "registry_unreadable"}) from None
        finally:
            os.close(rfd)
        blocking = unreadable                    # an unreadable journal always blocks: no wall-clock exclusion
        if blocking:
            raise WorkerError("lock_owner_unidentified",
                              "a journal that could not be read might hold a registration of this process: %s"
                              % ", ".join("%s/%s (%s)" % (u["run"], u["attempt"], u["why"]) for u in blocking),
                              {"reason": "registry_incomplete", "unreadable": [dict(u, mtime=None) for u in blocking]})
        return found

    @staticmethod
    def _scan(run_fd, run, att, identity):
        """([registration rows of `identity`], None) or ([], {"run", "attempt", "why", "mtime"}) when unreadable."""
        try:
            afd = os.open(att, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=run_fd)
        except OSError:
            return [], None
        mtime = None
        try:
            try:
                st = os.lstat("ops.journal", dir_fd=afd)
                mtime = st.st_mtime
            except FileNotFoundError:
                return [], None
            except OSError:
                return [], {"run": run, "attempt": att, "why": "unreadable", "mtime": None}

            def bad(why):
                return [], {"run": run, "attempt": att, "why": why, "mtime": mtime}
            try:
                fd = fs.open_file_at(afd, "ops.journal", os.O_RDONLY)
            except WorkerError as e:
                if e.detail.get("reason") == "missing":
                    return [], None
                return bad(e.detail.get("reason") or "unsafe")
            except OSError:
                return bad("io_error")
            try:
                mtime = os.fstat(fd).st_mtime
                out, total, tail, overlong = [], 0, b"", False
                while True:
                    try:
                        chunk = os.read(fd, 65536)
                    except OSError:
                        return bad("io_error")
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > SCAN_MAX:
                        return bad("too_large")
                    parts = (tail + chunk).split(b"\n")
                    tail = parts.pop()
                    for raw in parts:
                        if len(raw) > MAX_LINE:
                            overlong = True            # no fence wrote it: it proves nothing and cannot be skipped silently
                            continue
                        JournalRegistry._take(raw, out, run, att, identity)
                    if len(tail) > MAX_LINE:
                        overlong, tail = True, b""
                if tail:
                    if len(tail) > MAX_LINE:
                        overlong = True
                    else:
                        JournalRegistry._take(tail, out, run, att, identity)
                if overlong:
                    return bad("line_too_long")
                return out, None
            finally:
                os.close(fd)
        finally:
            os.close(afd)

    @staticmethod
    def _take(raw, out, run, att, identity):
        if not raw:
            return
        entry = parse_journal(raw)[0] if raw.strip() else None
        if entry is None or entry.get("ev") not in _REG_EVENTS:
            return
        ident = _identity_of(entry)
        if ident is not None and _same_process(ident, identity):
            out.append({"ev": entry["ev"], "role": entry.get("role"), "run": run, "attempt": att})


# ── the fence ─────────────────────────────────────────────────────────────────────────────
def _replaced(message, **detail):
    detail["reason"] = "replaced"
    return WorkerError("fs_unsafe_path", message, detail)


class Hold:
    """One bounded ownership of `ops.lock`. Context manager; `release()` is idempotent."""

    def __init__(self, fence, role, seq, budget, kind):
        self.fence, self.role, self.seq, self.kind = fence, role, seq, kind
        self.deadline = Deadline(fence.clock, budget)
        self.active = True
        self.meta = {}
        self.expected = []          # the mutating ops this hold may send, in order
        self.sent = []              # the mutating requests it did send (op names)
        self.thread = threading.get_ident()

    def remaining(self):
        return self.deadline.remaining()

    def release(self):
        if self.active:
            self.fence._release(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()


class Fence:
    def __init__(self, runs_root, run_id, attempt_id, *, clock=None, timeouts=None, reader=None, roles=None,
                 registry=None, lease_reader=None, binding_reader=None, node_digest=None, seal_recorder=None,
                 continuity=None, daemon_epoch=None, verifier_deadline=None, sleeper=None, hooks=None,
                 owners=None, allow_sticky=False):
        for what, v in (("run id", run_id), ("attempt id", attempt_id)):
            if not isinstance(v, str) or not _ID.match(v):
                raise WorkerError("fs_unsafe_path", "%s is not one safe path component: %r" % (what, v),
                                  {"reason": "bad_id", "component": v})
        self.timeouts = (timeouts or Timeouts()).validate()
        self.clock = clock or MonotonicClock()
        self.run_id, self.attempt_id = run_id, attempt_id
        self._reader = reader
        self._roles = roles or PROCESS_ROLES
        self._lease_reader, self._binding_reader = lease_reader, binding_reader
        self._node_digest, self._seal_recorder = node_digest, seal_recorder
        self._continuity, self._daemon_epoch = continuity, daemon_epoch
        self.verifier_deadline = verifier_deadline
        self._sleeper = sleeper or (lambda s: time.sleep(s))
        self._hooks = hooks or _NoHooks()
        self._owners, self._sticky = owners, allow_sticky
        self._registry = registry or JournalRegistry(runs_root, owners=owners, allow_sticky=allow_sticky)
        self.path = os.path.join(runs_root, run_id, attempt_id)
        self._pid = os.getpid()
        self._mutex = threading.Lock()
        self._hold = None
        self._fds = {}              # "ops" / "ctl" -> fd held with flock
        self._ids = {}              # lock file name -> (dev, ino) first seen by this fence
        self._jw = self._jr = None
        self._seal_id = None
        self._closed = False
        self._dirfd = fs.open_dir_chain(self.path, create_missing=True, private_leaf=True, owners=owners,
                                        allow_sticky=allow_sticky)
        st = os.fstat(self._dirfd)
        self._dir_id = (st.st_dev, st.st_ino)
        _FENCES.add(self)

    # ── lifecycle ─────────────────────────────────────────────────────────────────────
    def _check_usable(self):
        if os.getpid() != self._pid:
            raise WorkerError("role_conflict", "a fence is not usable in a forked child",
                              {"reason": "forked_child"})
        if self._closed:
            raise FenceViolation("fence is closed")

    def _abandon(self):
        """In a forked child: drop every descriptor WITHOUT unlocking (the parent owns the locks)."""
        self._closed = True
        for fd in list(self._fds.values()) + [self._dirfd, self._jw, self._jr]:
            if isinstance(fd, int):
                try:
                    os.close(fd)
                except OSError:
                    pass
        self._fds = {}

    def close(self):
        if self._closed or os.getpid() != self._pid:
            return
        if self._hold is not None:
            self._hold.release()
        self._closed = True
        for name, fd in list(self._fds.items()):
            self._drop(fd)
        self._fds = {}
        for fd in (self._jw, self._jr, self._dirfd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @staticmethod
    def _drop(fd):
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    # ── identity of the lock files and the directory ──────────────────────────────────
    def _open_lock_file(self, name):
        fd = fs.open_file_at(self._dirfd, name, os.O_RDWR | os.O_CREAT, 0o600, owners=self._owners)
        return fd

    def _verify_dir(self):
        """The attempt directory is still the one this fence opened (no rename, no symlink swap)."""
        fd = fs.open_dir_chain(self.path, private_leaf=True, owners=self._owners, allow_sticky=self._sticky)
        try:
            st = os.fstat(fd)
        finally:
            os.close(fd)
        if (st.st_dev, st.st_ino) != self._dir_id:
            raise _replaced("the attempt directory was replaced while the fence held it", path=self.path)

    def _file_matches(self, fd, name):
        """fstat(fd) == lstat(name) under the directory fd (and, once seen, the first identity)."""
        try:
            by_name = os.lstat(name, dir_fd=self._dirfd)
        except FileNotFoundError:
            return False
        by_fd = os.fstat(fd)
        same = (by_fd.st_dev, by_fd.st_ino) == (by_name.st_dev, by_name.st_ino) and stat.S_ISREG(by_name.st_mode)
        first = self._ids.get(name)
        return same and (first is None or first == (by_fd.st_dev, by_fd.st_ino))

    def verify_identity(self):
        """Raise `fs_unsafe_path/replaced` unless the directory, every held lock and the journal are
        still what they were when opened. Called before every mutation."""
        self._verify_dir()
        for name, fd in (("ops.lock", self._fds.get("ops")), ("ctl.lock", self._fds.get("ctl")),
                         ("ops.journal", self._jw)):
            if fd is not None and not self._file_matches(fd, name):
                raise _replaced("%s was replaced or unlinked while held" % name, path=self.path, name=name)

    # ── journal ───────────────────────────────────────────────────────────────────────
    def _journal_writer(self):
        if self._jw is None:
            existed = True
            try:
                os.lstat("ops.journal", dir_fd=self._dirfd)
            except FileNotFoundError:
                existed = False
            self._jw = fs.open_file_at(self._dirfd, "ops.journal", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600,
                                       owners=self._owners)
            if not existed:
                fs.fsync_dir(self._dirfd)       # the new name is durable before any line is
            st = os.fstat(self._jw)
            self._ids["ops.journal"] = (st.st_dev, st.st_ino)
        return self._jw

    def _append(self, entry, *, prefix=b""):
        line = json.dumps(entry, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
        if len(line) > MAX_LINE:
            raise WorkerError("fs_unsafe_path", "journal line too large", {"reason": "too_large"})
        jw = self._journal_writer()
        # Low #10: the journal is read whole by its verifiers (cap MAX_JOURNAL). Past MAX_JOURNAL - JOURNAL_RESERVE nothing
        # NEW is recorded (a registration, a may_execute, an adoption): the request is refused before a byte is sent and
        # nothing is truncated or dropped. The reserve keeps the records that close what is open (outcome, release, seal).
        limit = MAX_JOURNAL if entry.get("ev") in _CRITICAL_EVENTS else MAX_JOURNAL - JOURNAL_RESERVE
        size = os.fstat(jw).st_size
        if size + len(prefix) + len(line) > limit:
            raise WorkerError("fs_unsafe_path", "the attempt journal is full (%d bytes of %d): refused, not truncated"
                              % (size, limit), {"reason": "journal_full", "size": size, "limit": limit})
        fs.append_durable(jw, prefix + line)

    def read_journal(self):
        """Every journal line (corrupt ones as `{"ev": "corrupt"}`); `[]` when there is no journal."""
        self._check_usable()
        try:
            data = fs.read_file_at(self._dirfd, "ops.journal", MAX_JOURNAL, owners=self._owners)
        except WorkerError as e:
            if e.detail.get("reason") == "missing":
                return []
            raise
        return parse_journal(data)

    def read_journal_locked(self):
        """`read_journal()` inside an `ops.lock` hold (a fresh bounded one, or the one this thread already holds): no
        other writer appends while it is read, so what it returns is the journal as of that moment (r2 N2). Verifier only."""
        self._check_usable()
        cur = self._roles.current()
        if cur is None or cur != ("verifier", self.run_id, self.attempt_id):
            raise WorkerError("role_conflict", "only the verifier of %s/%s reads the journal under ops.lock"
                              % (self.run_id, self.attempt_id), {"reason": "not_verifier", "registered": cur})
        own = self._hold if self._hold is not None and self._hold.thread == threading.get_ident() else None
        hold = own or self.acquire("verifier", None, None, _kind="event")
        try:
            return self.read_journal()
        finally:
            if own is None:
                hold.release()

    def _tail_prefix(self):
        """b"\\n" when the journal ends in a torn line (a writer died mid-line), else b""."""
        jw = self._journal_writer()
        size = os.fstat(jw).st_size
        if size == 0:
            return b"", 0
        rfd = fs.open_file_at(self._dirfd, "ops.journal", os.O_RDONLY, owners=self._owners)
        try:
            last = os.pread(rfd, 1, size - 1)
        finally:
            os.close(rfd)
        return (b"" if last == b"\n" else b"\n"), size

    # ── identity of whoever holds ops.lock ────────────────────────────────────────────
    def _holder(self):
        """("identified", entry) for the last unreleased `lock.acquired` of a LIVE matching process,
        else ("unidentified", entry-or-None)."""
        last, released = None, set()
        for e in self.read_journal():
            if e.get("lock") == "ops" and e.get("ev") == "lock.acquired":
                last = e
            elif e.get("ev") == "lock.released":
                released.add(e.get("seq"))
        if last is None or last.get("seq") in released:
            return "unidentified", last
        ident = _identity_of(last)
        if ident is None:
            return "unidentified", last
        try:
            state = procid.check_identity(ident, self._reader)
        except WorkerError:
            return "unidentified", last
        return ("identified" if state == "match" else "unidentified"), last

    def _wait_or_expire(self, deadline, what, on_expire):
        if deadline.expired():
            on_expire()
        self._sleeper(min(POLL, max(deadline.remaining(), 0.0)))

    # ── acquire / release ─────────────────────────────────────────────────────────────
    def acquire(self, role, timeout=None, budget=None, *, _kind="hold"):
        """Take `ops.lock` for one bounded hold and register as its holder. `timeout` bounds the wait
        (default T_v), `budget` the hold (default T_op). Returns the `Hold` (a context manager)."""
        self._check_usable()
        if role not in LOCK_ROLES:
            raise WorkerError("role_conflict", "role %r may not take ops.lock" % (role,),
                              {"reason": "role_may_not_lock", "role": role})
        identity = self._roles.register(role, self.run_id, self.attempt_id)
        wait = Deadline(self.clock, self.timeouts.t_v if timeout is None else timeout)
        if self._hold is not None or not self._mutex.acquire(False):
            if self._hold is not None and self._hold.thread == threading.get_ident():
                raise FenceViolation("this fence already holds ops.lock")
            while not self._mutex.acquire(False):       # another thread of this process holds it
                self._wait_or_expire(wait, "ops.lock", lambda: self._expire_wait("timeout", None))
        try:
            fd, old = self._flock("ops.lock", wait, block_signals=True)
            try:
                with_seq = self._register_holder(role, identity)
            except BaseException:
                self._drop(fd)
                raise
            finally:
                self._unblock(old)
            self._fds["ops"] = fd
            hold = Hold(self, role, with_seq, self.timeouts.t_op if budget is None else budget, _kind)
            self._hold = hold
            return hold
        except BaseException:
            self._mutex.release()
            raise

    def _expire_wait(self, kind, holder):
        if kind == "timeout":
            raise WorkerError("timeout", "waited for ops.lock until the deadline", {"holder": None})
        state, entry = self._holder()
        if state == "unidentified":
            raise WorkerError("lock_owner_unidentified",
                              "ops.lock is held by a process with no matching registration; nothing is "
                              "terminated, replaced or reassigned on that evidence",
                              {"reason": "no_matching_registration", "last_registration": entry})
        role = entry.get("role")
        raise WorkerError("verifier_busy" if role == "verifier" else "timeout",
                          "ops.lock is held by a registered %s" % role,
                          {"holder": entry.get("identity"), "role": role})

    @staticmethod
    def _unblock(old):
        if old is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, old)

    def _flock(self, name, wait, *, exclusive_nb_only=False, block_signals=False):
        """Open + flock + identity check, retrying within `wait`. Returns `(fd, old_mask)`; with
        `block_signals` the signals stay blocked from the successful flock until the caller restores
        `old_mask` (after its registration is durable). `(None, None)` when `exclusive_nb_only` and held."""
        sigs = {signal.SIGTERM, signal.SIGINT, signal.SIGHUP}
        while True:
            fd = self._open_lock_file(name)
            old = signal.pthread_sigmask(signal.SIG_BLOCK, sigs) if block_signals else None
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self._unblock(old)
                os.close(fd)
                if exclusive_nb_only:
                    return None, None
                self._wait_or_expire(wait, name, lambda: self._expire_wait("holder", None))
                continue
            except BaseException:
                self._unblock(old)
                os.close(fd)
                raise
            try:
                self._hooks.point("after_flock")
                if self._file_matches(fd, name):
                    st = os.fstat(fd)
                    self._ids.setdefault(name, (st.st_dev, st.st_ino))
                    self._verify_dir()
                    return fd, old
            except BaseException:
                self._unblock(old)
                self._drop(fd)
                raise
            self._unblock(old)
            self._drop(fd)
            if wait.expired():
                raise _replaced("%s does not match its path: replaced under the fence" % name, name=name)
            self._sleeper(min(POLL, max(wait.remaining(), 0.0)))

    def _register_holder(self, role, identity):
        prefix, seq = self._tail_prefix()
        self._append({"ev": "lock.acquired", "seq": seq, "lock": "ops", "role": role, "run": self.run_id,
                      "attempt": self.attempt_id, "identity": identity.to_dict()}, prefix=prefix)
        self._hooks.point("after_register")
        return seq

    def _release(self, hold):
        if not hold.active:
            return
        hold.active = False
        try:
            if os.getpid() == self._pid and not self._closed:
                self._append({"ev": "lock.released", "seq": hold.seq})
        finally:
            fd = self._fds.pop("ops", None)
            if fd is not None:
                self._drop(fd)
            self._hold = None
            self._mutex.release()

    def register_process(self, role):
        """Register this process in this attempt's journal under any role (inspector, scheduler,
        admin, ...). It takes no lock; the line exists so a verifier's registry cross-check can see
        the process (plan §5.2: a process registered with another role is never signalled)."""
        self._check_usable()
        identity = self._roles.register(role, self.run_id, self.attempt_id)
        self._append({"ev": "process.registered", "role": role, "run": self.run_id,
                      "attempt": self.attempt_id, "identity": identity.to_dict()})
        return identity

    # ── the controller ────────────────────────────────────────────────────────────────
    def become_controller(self):
        """Take `ctl.lock` for the life of this process (exactly one controller per attempt per node)
        and register the process as that controller. A second controller is `role_conflict`."""
        self._check_usable()
        identity = self._roles.register("controller", self.run_id, self.attempt_id)
        if "ctl" in self._fds:
            return identity
        fd, _old = self._flock("ctl.lock", Deadline(self.clock, 0), exclusive_nb_only=True)
        if fd is None:
            raise WorkerError("role_conflict", "another process is the controller of this attempt",
                              {"reason": "controller_exists"})
        self._fds["ctl"] = fd
        try:
            with self.acquire("controller") as hold:
                self._append({"ev": "ctl.registered", "role": "controller", "run": self.run_id,
                              "attempt": self.attempt_id, "identity": identity.to_dict(), "hold": hold.seq})
        except BaseException:
            self._drop(self._fds.pop("ctl"))
            raise
        return identity

    # ── seal ──────────────────────────────────────────────────────────────────────────
    def _read_seal(self):
        """None when there is no seal; else its record. ANY entry named `seal` counts as sealed."""
        try:
            os.lstat("seal", dir_fd=self._dirfd)
        except FileNotFoundError:
            return None
        try:
            rec = json.loads(fs.read_file_at(self._dirfd, "seal", MAX_SEAL, owners=self._owners, max_nlink=2).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            rec = None
        if not isinstance(rec, dict) or not isinstance(rec.get("seal_id"), str):
            raise WorkerError("fs_unsafe_path", "the seal file is malformed", {"reason": "malformed_seal"})
        return rec

    def is_sealed(self):
        self._check_usable()
        try:
            os.lstat("seal", dir_fd=self._dirfd)
            return True
        except FileNotFoundError:
            return False

    def _check_verifier_deadline(self, what):
        if self.verifier_deadline is not None and self.verifier_deadline.expired():
            raise WorkerError("timeout", "the verifier deadline (D_v) expired before %s" % what, {"op": what})

    def seal(self, *, sealed_by, authorized_by=None, guard=None):
        """Seal the attempt (verifier only): under the lock, one bounded step, durable, insert-only
        (the first seal stands; a later verifier adopts it), then the WF-007 `attempt_seals` record.
        A crash between the file and the record leaves a sealed attempt the next verifier completes.

        `guard()` runs under `ops.lock`, inside this step, before the seal file is written and before an adopted
        seal is recorded: it re-reads whatever must still hold NOW (reconcile: the task's lease, plan §19 A3) and
        raises to refuse - nothing is written then. It returns None, or "lease_override" when the caller explicitly
        takes over an active lease: that is written into the seal file and its journal anchor.

        Crash points (named hooks): `before_seal_guard`, `before_seal_file`, `seal_file_before_journal`,
        `after_seal_file`, `after_seal_row`. Whatever the order they were cut in, the next verifier finds ONE
        seal id: the file's (a crash after the file adopts it, journaling the anchor `seal.written` if the crash
        lost it - sound, because from the file's creation on no controller can add a `may_execute`), recorded once
        (`seal.recorded` may then appear twice: harmless, the record request id is the seal's)."""
        self._check_usable()
        if not isinstance(sealed_by, str) or not sealed_by:
            raise ValueError("sealed_by must be a non-empty string")
        if self._seal_recorder is None:
            raise WorkerError("unverifiable", "no WF-007 seal recorder: the seal would not be recorded",
                              {"reason": "no_seal_recorder"})
        self._check_verifier_deadline("sealing")
        with self.acquire("verifier") as hold:
            self._check_verifier_deadline("sealing")
            self.verify_identity()
            self._hooks.point("before_seal_guard")
            note = guard() if guard is not None else None
            override = note == "lease_override"
            rec, created = self._read_seal(), False
            if rec is None:
                rec = {"seal_id": secrets.token_hex(16), "run": self.run_id, "attempt": self.attempt_id,
                       "sealed_by": sealed_by, "authorized_by": authorized_by,
                       "verifier": _identity_dict(self)}
                if override:
                    rec["lease_override"] = True
                self._hooks.point("before_seal_file")
                self._write_seal(rec)
                created = True
                self._hooks.point("seal_file_before_journal")
                anchor = {"ev": "seal.written", "seal_id": rec["seal_id"]}
                if override:
                    anchor["lease_override"] = True
                self._append(anchor)
                self._hooks.point("after_seal_file")
            elif not any(e.get("ev") == "seal.written" and e.get("seal_id") == rec["seal_id"] for e in self.read_journal()):
                self._append({"ev": "seal.written", "seal_id": rec["seal_id"], "adopted": True})   # the crash lost the anchor
            self._seal_id = rec["seal_id"]
            self._seal_recorder(self.attempt_id, rec["seal_id"], rec.get("sealed_by", sealed_by),
                                "fence-seal:" + rec["seal_id"])
            self._hooks.point("after_seal_row")
            self._append({"ev": "seal.recorded", "seal_id": rec["seal_id"]})
        return {"seal_id": rec["seal_id"], "created": created}

    def _write_seal(self, rec):
        tmp = ".seal.tmp-%s" % secrets.token_hex(8)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                     dir_fd=self._dirfd)
        try:
            try:
                os.fchmod(fd, 0o600)
                fs._write_all(fd, json.dumps(rec, sort_keys=True).encode("utf-8"))
                fs.fsync_file(fd)
            finally:
                os.close(fd)
            os.link(tmp, "seal", src_dir_fd=self._dirfd, dst_dir_fd=self._dirfd, follow_symlinks=False)
        finally:
            try:
                os.unlink(tmp, dir_fd=self._dirfd)
            except OSError:
                pass
        fs.fsync_dir(self._dirfd)

    # ── the public journal operation of the verifier (plan §19 C3) ────────────────────────
    _PUBLIC_EVENTS = {
        # event -> {field: validator}; every field is required, no other field is accepted
        "adopted": {"name": "str", "nonce": "str", "object_id": "str", "obligation": "str"},
        "barrier.canary": {"canary": "str", "runtime": "str", "daemon": "str", "controller": "str",
                           "after_controller_dead": "bool"},
    }

    def journal_event(self, ev, /, **fields):
        """Append ONE verifier observation to this attempt's journal: `adopted` (a nonce adoption of an object) or
        `barrier.canary` (the canary observed running after the controller was verified dead). Nothing else can be
        written through here - in particular no `may_execute`, `outcome`, lock, seal, registration or grant line,
        which only the fence's own protocol steps write. The call is refused unless this process is the VERIFIER of
        this attempt AND holds its seal (`seal()` ran here: `role_conflict`, `capability_unavailable`, `attempt_sealed`);
        it runs under `ops.lock` (a fresh bounded hold, or the one this thread already holds), after the verifier
        deadline and the identity of the attempt directory and files were checked; fields are validated (exactly the
        event's own, short strings/booleans, no control characters) and the fence stamps `run`, `attempt`, `role`,
        `issuer` and `hold` itself, so a caller cannot name another attempt or another process."""
        self._check_usable()
        schema = self._PUBLIC_EVENTS.get(ev) if isinstance(ev, str) else None
        if schema is None:
            raise FenceViolation("%r is not an event a verifier may write (allowed: %s)"
                                 % (ev, ", ".join(sorted(self._PUBLIC_EVENTS))))
        if set(fields) != set(schema):
            raise FenceViolation("%s takes exactly the fields %s (got %s)" % (ev, sorted(schema), sorted(fields)))
        for k, kind in schema.items():
            v = fields[k]
            if kind == "bool":
                if not isinstance(v, bool):
                    raise FenceViolation("%s.%s must be a boolean" % (ev, k))
            elif not (isinstance(v, str) and 0 < len(v) <= 256 and v.isprintable() and "\n" not in v):
                raise FenceViolation("%s.%s must be a short printable string" % (ev, k))
        cur = self._roles.current()
        if cur is None or cur != ("verifier", self.run_id, self.attempt_id):
            raise WorkerError("role_conflict", "only the verifier of %s/%s writes %s" % (self.run_id, self.attempt_id, ev),
                              {"reason": "not_verifier", "registered": cur})
        own = self._hold if self._hold is not None and self._hold.thread == threading.get_ident() else None
        hold = own or self.acquire("verifier", None, None, _kind="event")
        try:
            self._check_verifier_deadline(ev)
            self.verify_identity()
            seal = self._read_seal()
            if seal is None:
                raise WorkerError("capability_unavailable", "a verifier writes %s only into a sealed attempt" % ev,
                                  {"reason": "verifier_not_sealing"})
            if seal["seal_id"] != self._seal_id:
                raise WorkerError("attempt_sealed", "the attempt was sealed by another verifier (or this one has not "
                                  "sealed or adopted it): adopt the seal first", {"seal_id": seal["seal_id"]})
            entry = dict(fields)
            entry.update(ev=ev, run=self.run_id, attempt=self.attempt_id, role="verifier",
                         issuer=_identity_dict(self), hold=hold.seq)
            self._append(entry)
        finally:
            if own is None:
                hold.release()

    # ── the per-operation rule (plan §8.2) ────────────────────────────────────────────
    def hooks(self):
        """`before_send` / `on_outcome` for `dockerapi.DockerClient(..., **fence.hooks())`."""
        return {"before_send": self._before_send, "on_outcome": self._on_outcome}

    def _role_here(self):
        cur = self._roles.current()
        if cur is None or cur[1:] != (self.run_id, self.attempt_id) or cur[0] not in LOCK_ROLES:
            raise WorkerError("role_conflict", "this process is not a controller or verifier of %s/%s"
                              % (self.run_id, self.attempt_id), {"registered": cur})
        return cur[0]

    def _mutating_ops(self, ops):
        from . import dockerapi
        for o in ops:
            op = dockerapi._BY_NAME.get(o)
            if op is None or not op.mutating:
                raise FenceViolation("%r is not a mutating operation of plan §6" % (o,))
        return list(ops)

    def _lease_check(self, margin):
        if self._lease_reader is None:
            raise WorkerError("unverifiable", "no WF-007 lease reader: the lease cannot be checked",
                              {"reason": "no_lease_reader"})
        st = self._lease_reader()                 # any error of the read refuses, unchanged
        if not isinstance(st, LeaseStatus):
            raise WorkerError("unverifiable", "the lease read returned %r" % (st,), {"reason": "bad_lease_read"})
        from forgerun.errors import StoreError
        if not st.held:
            raise StoreError("stale_lease", "the lease is not held by this controller", {"remaining": st.remaining})
        if st.remaining < margin or st.remaining <= 0:
            raise StoreError("lease_expired", "the lease has %.1f s left; %.1f s are needed"
                             % (st.remaining, margin), {"remaining": st.remaining, "needed": margin})

    def _check_node(self):
        if self._binding_reader is None or self._node_digest is None:
            raise WorkerError("unverifiable", "no node binding to compare with", {"reason": "no_node_binding"})
        bound = self._binding_reader()
        if bound != self._node_digest:
            raise WorkerError("wrong_node", "the attempt is bound to another node", {"bound": bound})

    def _checks(self, role, lease_margin):
        """The checks of §8.2 under the lock; any refusal sends nothing."""
        self.verify_identity()
        seal = self._read_seal()
        if role == "controller":
            if seal is not None:
                raise WorkerError("attempt_sealed", "the attempt is sealed", {"seal_id": seal["seal_id"]})
        else:
            self._check_verifier_deadline("a mutation")
            if seal is None:
                raise WorkerError("capability_unavailable", "a verifier mutates only a sealed attempt",
                                  {"reason": "verifier_not_sealing"})
            if seal["seal_id"] != self._seal_id:
                raise WorkerError("attempt_sealed", "the attempt was sealed by another verifier; adopt the seal first",
                                  {"seal_id": seal["seal_id"]})
        self._check_node()
        if self._continuity is None:
            # Low #7: a role that is about to mutate the daemon never silently skips daemon continuity
            raise WorkerError("unverifiable", "no daemon-continuity hook: a mutating role must verify continuity "
                              "(plan §8.9) before it sends anything", {"reason": "no_continuity_hook"})
        self._continuity()
        if role == "controller":
            self._lease_check(lease_margin)

    @contextlib.contextmanager
    def _guarded(self, ops, meta, role, budget, margin, kind):
        self._check_usable()
        role = role or self._role_here()
        ops = self._mutating_ops(ops)
        hold = self._hold
        own = hold is None
        if own:
            hold = self.acquire(role, None, budget, _kind=kind)
        try:
            self._checks(role, margin)
            self._set_meta(hold, meta)
            hold.expected = list(ops)
            self._hooks.point("in_hold")
            yield hold
        finally:
            hold.expected = []
            if own:
                hold.release()

    @staticmethod
    def _set_meta(hold, meta):
        for k, v in (meta or {}).items():
            if k not in _META_KEYS or not (v is None or isinstance(v, (str, int))):
                raise FenceViolation("bad journal metadata %r" % (k,))
            hold.meta[k] = v

    def guarded_call(self, op, fn, *, meta=None, role=None):
        """Run `fn(hold)` under `ops.lock` with the checks of §8.2. `fn` may send exactly one
        mutating request, of operation `op` (or the sequence `op` when a list); it is journaled as
        `may_execute` (fsynced) before its first byte and its outcome after. Everything is refused
        before any byte when the attempt is sealed, the lease read fails or is negative, or the node
        differs. `fn` receives the hold, whose `.deadline` bounds each request (T_op)."""
        ops = [op] if isinstance(op, str) else list(op)
        with self._guarded(ops, meta, role, self.timeouts.t_op, self.timeouts.t_op, "op") as hold:
            return fn(hold)

    def _before_send(self, info):
        if not info.mutating:
            return                                   # reads take no lock (§8.2)
        hold = self._hold
        if hold is None or not hold.active or hold.thread != threading.get_ident() or os.getpid() != self._pid:
            raise FenceViolation("%s is a mutating request outside a fence hold" % info.op)
        if not hold.expected or hold.expected[0] != info.op:
            raise FenceViolation("%s was not the next operation this hold was opened for (%r)"
                                 % (info.op, hold.expected))
        if hold.deadline.expired():
            raise WorkerError("timeout", "the hold's budget expired before %s" % info.op, {"op": info.op})
        self._check_verifier_deadline(info.op)
        self.verify_identity()
        if self._read_seal() is not None and hold.role == "controller":
            raise WorkerError("attempt_sealed", "the attempt was sealed before %s" % info.op, {"op": info.op})
        entry = {"ev": "may_execute", "op": info.op, "method": info.method, "path": info.path,
                 "query": info.query, "hold": hold.seq, "issuer": self._roles.identity().to_dict(),
                 "role": hold.role}
        for k in _META_KEYS:
            entry[k] = hold.meta.get(k)
        self._append(entry)            # a refused or failed append raises HERE: nothing was sent, and no outcome is owed
        hold.expected.pop(0)
        hold.sent.append(info.op)

    def _on_outcome(self, info, outcome, exc):
        hold = self._hold
        if not info.mutating or hold is None or not hold.active or not hold.sent:
            return
        entry = {"ev": "outcome", "op": info.op, "outcome": outcome, "hold": hold.seq,
                 "sent": getattr(exc, "sent", None)}
        if exc is not None:
            entry["error"] = type(exc).__name__
            entry["status"] = getattr(exc, "status", None)
            entry["reason"] = getattr(exc, "reason", None)
            cid = getattr(exc, "conflicting_id", None)
            if cid:
                entry["conflict_id"] = cid           # the object a 409 named (what a later tombstone proof cites)
        self._append(entry)

    # ── the verifier's termination of the controller (plan §5.2) ──────────────────────
    def _controller_exited(self, ident):
        """Exit is verified by BOTH: the recorded process is gone (or another process, or another
        boot) AND `ctl.lock` can be taken."""
        if procid.check_identity(ident, self._reader) == "match":
            return False
        fd, _old = self._flock("ctl.lock", Deadline(self.clock, 0), exclusive_nb_only=True)
        if fd is None:
            return False
        self._drop(fd)
        return True

    def terminate_controller(self, sig=signal.SIGTERM, *, group=True, wait=True, ops=None, deadline=None):
        """Signal the registered controller of THIS attempt, only if every condition of plan §5.2
        holds: this process is a verifier; its own deadline has not passed; the attempt's last
        `ctl.registered` record names role controller and this attempt; no registration anywhere
        names that process with another role or attempt; the recorded start time and boot session
        are the live ones; it leads its own process group (and is not ours). Anything else is
        `lock_owner_unidentified` (explicit uncertainty) or a `signalled: False` result - never a
        signal. Returns {"signalled", "reason", "exited"}; with `wait` it then verifies the exit
        until the deadline. Never signals after the deadline."""
        self._check_usable()
        if isinstance(sig, bool) or not isinstance(sig, int) or sig not in procid.ALLOWED_SIGNALS:
            raise ValueError("signal %r is not allowed" % (sig,))
        self._roles.register("verifier", self.run_id, self.attempt_id)
        dl = deadline or self.verifier_deadline
        if dl is None:
            raise ValueError("a verifier termination needs a deadline (verifier_deadline or deadline=)")
        if dl.expired():
            raise WorkerError("timeout", "the verifier deadline expired before terminating", {})

        def unidentified(reason, **detail):
            detail["reason"] = reason
            return WorkerError("lock_owner_unidentified",
                               "the controller cannot be identified as signalable (%s); nothing was signalled" % reason,
                               detail)
        rec = None
        for entry in self.read_journal():
            if entry.get("ev") == "ctl.registered":
                rec = entry
        if rec is None:
            raise unidentified("no_controller_record")
        ident = _identity_of(rec)
        if ident is None:
            raise unidentified("malformed_record")
        if (rec.get("role"), rec.get("run"), rec.get("attempt")) != ("controller", self.run_id, self.attempt_id):
            raise unidentified("not_this_attempt_controller")
        rows = self._registry.lookup(ident)
        mine = [r for r in rows if r.get("role") == "controller" and r.get("attempt") == self.attempt_id
                and r.get("run", self.run_id) == self.run_id]
        if not mine or len(mine) != len(rows):
            raise unidentified("multi_role" if mine else "not_registered", registrations=rows)
        if ident.pgid != ident.pid:
            raise unidentified("not_group_leader")
        if os.getpgrp() == ident.pgid:
            raise unidentified("shares_our_process_group")
        if dl.expired():
            raise WorkerError("timeout", "the verifier deadline expired before terminating", {})
        send = procid.signal_group_verified if group else procid.signal_verified
        res = send(ident, sig, self._reader, ops=ops)
        out = {"signalled": res.sent, "reason": res.reason, "exited": None, "race_detected": res.race_detected}
        if wait or not res.sent:
            while True:
                out["exited"] = self._controller_exited(ident)
                if out["exited"] or not res.sent or not wait or dl.expired():
                    break
                self._sleeper(POLL)
        return out

    # ── the credential bootstrap hold (plan §8.3) ─────────────────────────────────────
    @contextlib.contextmanager
    def bootstrap_hold(self, *, meta=None, creation_daemon_epoch):
        """One bounded hold (<= T_boot) around attach -> start -> write -> close stdin, controller
        only. Checks as §8.2 with a lease margin of T_boot + T_op, plus the container's creation
        `daemon_epoch` equal to the current one (`epoch_changed`). Yields a `BootstrapHold`; only
        `containers.attach` then `containers.start` may be sent in it, and the only credential bytes
        are `write_grants`, inside it. Output streaming continues on the session AFTER the hold,
        outside the lock. On any failure the caller kills by id while `hold.remaining()` allows."""
        self._check_usable()
        if self._role_here() != "controller":
            raise WorkerError("role_conflict", "only the controller runs the credential bootstrap",
                              {"reason": "not_controller"})
        if self._daemon_epoch is None:
            raise WorkerError("unverifiable", "no daemon_epoch source: the epoch rule cannot be checked",
                              {"reason": "no_daemon_epoch"})
        t = self.timeouts
        with self._guarded(["containers.attach", "containers.start"], meta, "controller", t.t_boot,
                           t.t_boot + t.t_op, "bootstrap") as hold:
            current = self._daemon_epoch()
            if current != creation_daemon_epoch:
                raise WorkerError("epoch_changed", "the daemon_epoch changed since the container was created",
                                  {"creation": creation_daemon_epoch, "current": current})
            yield BootstrapHold(self, hold)


class GuardedSession:
    """An attach session whose WRITE side exists only inside the bootstrap hold; the read side
    (output streaming) works for as long as the connection does, after the hold, outside the lock."""

    def __init__(self, bh, inner):
        self._bh, self._inner = bh, inner

    def write(self, data):
        self._bh._check_write()
        self._inner.write(data)
        self._bh.credential_bytes += len(data)

    def close_stdin(self):
        self._inner.close_stdin()

    def read_frame(self):
        return self._inner.read_frame()

    def iter_frames(self):
        return self._inner.iter_frames()

    def read_raw(self, n):
        return self._inner.read_raw(n)

    def close(self):
        self._inner.close()


class BootstrapHold:
    def __init__(self, fence, hold):
        self._fence, self._hold = fence, hold
        self.deadline = hold.deadline
        self.credential_bytes = 0

    def remaining(self):
        return self._hold.remaining()

    def guard(self, session):
        return GuardedSession(self, session)

    def _check_write(self):
        f, h = self._fence, self._hold
        if not h.active or f._hold is not h:
            raise FenceViolation("a credential byte outside the bootstrap hold")
        if h.deadline.expired():
            raise WorkerError("timeout", "the bootstrap hold (T_boot) expired before a credential write", {})
        f.verify_identity()
        if f._read_seal() is not None:
            raise WorkerError("attempt_sealed", "the attempt was sealed before a credential write", {})

    def write_grants(self, session, data, names):
        """Write the one JSON object, shut stdin, then journal `grants_written {names}` (names only)."""
        if not isinstance(names, (list, tuple)) or not all(isinstance(n, str) and _GRANT.match(n) for n in names):
            raise ValueError("grant names must be upper-case identifiers")
        if not isinstance(session, GuardedSession) or session._bh is not self:
            raise FenceViolation("write_grants needs the session returned by this hold's guard()")
        session.write(data)
        session.close_stdin()
        self._fence._append({"ev": "grants_written", "names": sorted(names), "hold": self._hold.seq})
