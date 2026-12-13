"""Staged cancellation (WF-008 T13; plan §8.4, §5.2, §14 I6; AC-7.1, AC-7.2, AC-10.7).

The states of one cancellation, each recorded durably under the attempt directory (`<attempt>/cancel/`):

    requested  -> `request()` (any trusted process: the CLI, the disk monitor, a timeout): `request.json`, written
                  once (the first request stands), never by signalling anything.
    signalled  -> the controller's `Canceller`: stage 1 asks (SIGTERM), a grace period, stage 2 forces (SIGKILL).
                  Every kill is a fenced mutation (journaled `may_execute`, refused once the attempt is sealed).
    verified   -> the backend's own verification (containers: inspect by recorded id on verified continuity; host:
                  the leader and its group gone) AND, on the host, none of the recorded (pid, start time) pairs of the
                  worker's tree alive. Anything else is `unverified`: `termination_unverified`, which BLOCKS release
                  (the run leaves its obligations `held`; nothing is removed, handed off or cleaned up; the attempt
                  is for `reconcile_attempt`). Uncertainty is a result, never a guess and never a retry loop.

Only the controller signals (it owns `ops.lock` and the worker handle); a requester never does. After the lease
expires, only `reconcile_attempt` acts (plan §8.4): a requester that finds no live controller learns that from the
journal and is told so.

The host worker's remainder (AC-7.2): before the signal the group's processes are recorded as (pid, start time)
pairs (Linux: a `/proc` scan for the worker's session; macOS has no such reader here and the host backend itself
reports `remainder_unverified`); after it every pair is re-checked through `procid.check_identity`. A survivor is
reported and blocks. A `setsid` escape is invisible to a session scan (stated, plan §15). There is no daemon on
the host, so there is no canary: the canary of plan §8.4 witnesses barriers of container runtimes (§8.7).
"""
from __future__ import annotations

import json
import os
import secrets
import signal as signal_mod

from . import fs, procid
from .clock import Deadline
from .errors import WorkerError

MAX_RECORD = 64 * 1024
DIR = "cancel"
REQUEST = "request.json"
PROGRESS = "progress.json"
TREE = "tree.json"
REASON_MAX = 300


def _unsafe(reason, message, **detail):
    return WorkerError("fs_unsafe_path", message, dict(detail, reason=reason))


def _text(name, value):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("%s must be a non-empty string" % name)
    return value.strip()[:REASON_MAX]


class CancelLedger:
    """`<attempt dir>/cancel/{request.json, progress.json}` under owner-only, descriptor-checked directories."""

    def __init__(self, attempt_dir, *, owners=None, allow_sticky=False):
        self.path = os.path.join(attempt_dir, DIR)
        self._owners, self._sticky = owners, allow_sticky

    def _dir(self, create):
        return fs.open_dir_chain(self.path, create_missing=create, private_leaf=True, owners=self._owners, allow_sticky=self._sticky)

    def _read(self, name):
        try:
            fd = self._dir(False)
        except WorkerError as e:
            if e.detail.get("reason") == "missing":
                return None
            raise
        try:
            try:
                raw = fs.read_file_at(fd, name, MAX_RECORD, owners=self._owners)
            except WorkerError as e:
                if e.detail.get("reason") == "missing":
                    return None
                raise
        finally:
            os.close(fd)
        try:
            rec = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise _unsafe("bad_cancel_record", "the cancellation record %s is not readable" % name) from None
        if not isinstance(rec, dict):
            raise _unsafe("bad_cancel_record", "the cancellation record %s is not an object" % name)
        return rec

    def requested(self):
        """The recorded request, or None."""
        return self._read(REQUEST)

    def progress(self):
        return self._read(PROGRESS)

    def request(self, by, reason, *, at=None):
        """Record the request once; the FIRST one stands (a later request, from another process, returns it unchanged).
        Returns `{"state": "requested", "request": {...}, "first": bool}`. Signals nothing."""
        rec = {"by": _text("by", by), "reason": _text("reason", reason), "at": at}
        if at is None:
            import time
            rec["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        fd = self._dir(True)
        try:
            tmp = ".%s.tmp-%s" % (REQUEST, secrets.token_hex(8))
            fs.write_file_durable(fd, tmp, json.dumps(rec, sort_keys=True).encode())
            first = True
            try:
                os.link(tmp, REQUEST, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)     # atomic, exclusive: never torn
            except FileExistsError:
                first = False
            finally:
                try:
                    os.unlink(tmp, dir_fd=fd)
                except OSError:
                    pass
            fs.fsync_dir(fd)
        finally:
            os.close(fd)
        return {"state": "requested", "request": self.requested(), "first": first}

    def write_progress(self, prog):
        fd = self._dir(True)
        try:
            fs.write_file_durable(fd, PROGRESS, json.dumps(prog, sort_keys=True, default=str).encode())
        finally:
            os.close(fd)

    def write_tree(self, name, leader, pairs):
        """The host worker's tree record (`tree.json`, replaced atomically): the obligation `name`, the leader's `ProcessIdentity` and
        the (pid, start time) pairs of every process seen in its tree. The verifier of a sealed attempt reads it; it is evidence for
        `host_process_group` settlement, not a cancellation (`state()` ignores it)."""
        rec = {"name": name, "leader": leader.to_dict(), "pairs": [[int(p), str(t)] for p, t in pairs]}
        fd = self._dir(True)
        try:
            fs.write_file_durable(fd, TREE, json.dumps(rec, sort_keys=True).encode())
        finally:
            os.close(fd)

    def tree(self):
        return self._read(TREE)

    def state(self):
        """`none | requested | signalled | verified | unverified` from what is on disk."""
        if self.requested() is None:
            return "none"
        prog = self.progress()
        if prog is None:
            return "requested"
        return prog.get("state", "requested")


def controller_alive(entries, reader=None):
    """Whether the attempt's last registered controller is still the live process (journal entries as `Fence.read_journal`).
    Used by a requester to tell the caller that nobody will act on the request (then only `reconcile_attempt` can)."""
    rec = None
    for e in entries:
        if e.get("ev") == "ctl.registered":
            rec = e
    if rec is None:
        return False
    try:
        ident = procid.ProcessIdentity.from_dict(rec["identity"])
        return procid.check_identity(ident, reader) == "match"
    except (ValueError, KeyError, WorkerError):
        return False


# ── the host worker's remainder (AC-7.2) ──────────────────────────────────────────────────────────
def _linux_session_members(session, proc="/proc"):
    out = []
    for name in os.listdir(proc):
        if not name.isdigit():
            continue
        try:
            with open("%s/%s/stat" % (proc, name), "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        i = text.rfind(")")
        rest = text[i + 1:].split() if i >= 0 else []
        if len(rest) >= 4 and rest[3].lstrip("-").isdigit() and int(rest[3]) == session:
            out.append(int(name))
    return out


def _linux_tree_members(leader, proc="/proc"):
    """The leader's session AND every descendant of the leader (by parent pid): a child that called `setsid` left the session but is
    still its descendant until its parent dies, which is when this must be recorded."""
    table = {}
    for name in os.listdir(proc):
        if not name.isdigit():
            continue
        try:
            with open("%s/%s/stat" % (proc, name), "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        i = text.rfind(")")
        rest = text[i + 1:].split() if i >= 0 else []
        if len(rest) >= 4 and rest[1].isdigit() and rest[3].lstrip("-").isdigit():
            table[int(name)] = (int(rest[1]), int(rest[3]))
    found = {pid for pid, (_pp, sid) in table.items() if sid == leader}
    if leader in table:
        found.add(leader)
    grew = True
    while grew:
        grew = False
        for pid, (ppid, _sid) in table.items():
            if pid not in found and ppid in found:
                found.add(pid)
                grew = True
    return sorted(found)


class TreeWitness:
    """(pid, start time) pairs of the host worker's tree, accumulated over every snapshot (a child that later escaped the session
    stays recorded) and re-checked after the signal. `sink(pairs)` is called with the full list whenever it grew (the controller
    persists it so a verifier can use it after a crash)."""

    def __init__(self, leader, *, lister=None, reader=None, sink=None):
        self.leader = leader
        self._lister = lister
        self._reader = reader
        self._sink = sink
        self.pairs = None

    def snapshot(self):
        lister = self._lister
        if lister is None:
            import sys
            if not sys.platform.startswith("linux"):
                return None if self.pairs is None else list(self.pairs)
            lister = _linux_tree_members
        reader = self._reader or procid.default_reader()
        pairs = list(self.pairs or ())
        grew = self.pairs is None
        for pid in lister(self.leader.pid):
            try:
                pair = (pid, reader.start_time(pid))
            except ProcessLookupError:
                continue
            if pair not in pairs:
                pairs.append(pair)
                grew = True
        self.pairs = pairs
        if grew and self._sink is not None:
            self._sink(list(pairs))
        return list(pairs)

    def survivors(self):
        """The recorded pairs still alive as the same process; None when no snapshot could be taken (unknowable)."""
        if self.pairs is None:
            return None
        reader = self._reader or procid.default_reader()
        alive = []
        for pid, start in self.pairs:
            try:
                if reader.start_time(pid) == start:
                    alive.append({"pid": pid, "start_time": start})
            except ProcessLookupError:
                continue
        return alive


# ── the staged cancellation ───────────────────────────────────────────────────────────────────────
def _summary(report):
    return {"verified": report.verified, "code": report.code, "detail": report.detail}


class Canceller:
    """Runs the controller's half of a cancellation for ONE worker handle. `grace_s` is on `clock`; `sleeper(seconds)` advances it
    in tests (production sleeps). `witness` is a `TreeWitness` for a host worker. `observe()` (WF-008C I11a), when given, is called
    while termination is not yet verified - before the first signal and on every grace poll - and returns a non-empty list when the
    run's egress enforcement plane is lost: the list is recorded once, in the progress (`egress_lost`), NEXT TO the first request,
    which still stands."""

    def __init__(self, backend, handle, ledger, *, clock, sleeper, grace_s=10.0, poll_s=0.5, witness=None, observe=None):
        self.backend, self.handle, self.ledger = backend, handle, ledger
        self.clock, self.sleeper, self.grace_s, self.poll_s, self.witness = clock, sleeper, grace_s, poll_s, witness
        self.observe = observe

    def _observe(self, prog):
        if self.observe is None or prog.get("egress_lost"):
            return
        lost = self.observe()
        if lost:
            prog["egress_lost"] = list(lost)
            self.ledger.write_progress(prog)

    def _sig(self, which):
        if getattr(self.backend, "name", "") == "container":
            return "SIG" + which
        return getattr(signal_mod, "SIG" + which)

    def _cancel(self, which):
        try:
            return self.backend.cancel(self.handle, self._sig(which))
        except WorkerError as e:                      # a refused kill (sealed, lease, continuity) is uncertainty, never a pass
            from .backends.base import CancelReport
            return CancelReport(False, "termination_unverified", {"refused": e.code, "message": e.message})

    def _running(self):
        try:
            return self.backend.inspect(self.handle).state in ("running", "unknown")
        except WorkerError:
            return True

    def execute(self):
        req = self.ledger.requested()
        if req is None:
            raise ValueError("no cancellation was requested (record it with CancelLedger.request first)")
        prog = {"state": "signalled", "request": req, "stages": [], "survivors": None, "verified": False}
        if self.witness is not None:
            self.witness.snapshot()
        self.ledger.write_progress(prog)
        self._observe(prog)
        term = self._cancel("TERM")
        prog["stages"].append({"stage": "term", **_summary(term)})
        self.ledger.write_progress(prog)
        final = term
        if not term.verified:
            deadline = Deadline(self.clock, self.grace_s)
            while self._running() and not deadline.expired():
                self._observe(prog)
                self.sleeper(self.poll_s)
            self._observe(prog)
            final = self._cancel("KILL")
            prog["stages"].append({"stage": "kill", **_summary(final)})
        verified = bool(final.verified)
        survivors = self.witness.survivors() if self.witness is not None else None
        prog["survivors"] = survivors
        if survivors:
            verified = False
        prog["verified"] = verified
        prog["state"] = "verified" if verified else "unverified"
        prog["code"] = None if verified else "termination_unverified"
        self.ledger.write_progress(prog)
        return prog
