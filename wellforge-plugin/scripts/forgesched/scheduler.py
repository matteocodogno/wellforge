"""Scheduler core (plan §2, §6; §17 R4): ownership of a state directory and the dispatch tick.

**Ownership** (`acquire`), at `serve`, in this order:
1. `forgeworker.authz.check_session(node, session="runner")` - trusted-development only, attended,
   never euid 0 (`capability_unavailable` / `runner_on_autonomous` otherwise);
2. `fcntl.flock(LOCK_EX | LOCK_NB)` on `<state>/sched.lock`; a held lock is `scheduler_active`. The kernel
   drops the lock when the holder dies, so a restart after a crash (SIGKILL included) takes ownership over;
3. `journal_node(kind="ownership")` with the pid, the start time and a fresh holder token.

**The tick** (`Scheduler.tick`) reads the open runs, their views and the live attempts in short read
snapshots, computes `policy.ready_set`, and hands each chosen task to the injected `dispatch(task)`
callback (the supervisor runs the attempt). A task that already has an attempt is dispatched only when the
prior-attempt hook (`retry_eligible(task=..., run=...)`; the runner wires `Supervisor.retry_verdict`, which applies
`policy.retry_eligible` to what the store holds, and the default `policy.no_retry_context` always says no) allows it; otherwise `on_prior_attempt(task, reason)` is called so the runner moves
it to `needs_human` or `failed` (R4a). Tasks handed to `dispatch` are tracked as in-flight until the store
shows them claimed or finished, so they count against the bounds and footprints and are never handed out
twice. The loop wakes on `wake()` or every 2 s; no store transaction or lock is held across a wait.
"""
from __future__ import annotations

import fcntl
import json
import os
import secrets
import sys
import threading
import time

from . import SchedError, policy
from . import request as R
from .request import _query

_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from forgerun.errors import StoreError  # noqa: E402
from forgeworker import authz as _authz  # noqa: E402
from forgeworker import fs as _fs  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

IDLE_TICK_S = 2.0
LOCK_NAME = "sched.lock"


# ── ownership ──────────────────────────────────────────────────────────────────────────────────
class Ownership:
    """The held `sched.lock` (an open fd with an exclusive flock) and who holds it."""

    def __init__(self, fd, token, pid, started_at):
        self.fd, self.token, self.pid, self.started_at = fd, token, pid, started_at

    def record(self):
        return {"pid": self.pid, "started_at": self.started_at, "holder_token": self.token}

    def release(self):
        if self.fd is not None:
            os.close(self.fd)     # closing the fd drops the flock
            self.fd = None


def check_runner_session(node, **kw):
    """`authz.check_session(node, session="runner")`; a refusal is re-raised as a `SchedError` with its code."""
    try:
        _authz.check_session(node, session="runner", **kw)
    except WorkerError as e:
        raise SchedError(e.code, e.message, e.detail) from None


def take_lock(state_dir, *, allow_sticky=False, started_at=None):
    """`flock(LOCK_EX | LOCK_NB)` on `<state>/sched.lock` (owner-only, no link). Held -> `scheduler_active`."""
    try:
        dfd = _fs.open_dir_chain(state_dir, private_leaf=True, allow_sticky=allow_sticky)
    except WorkerError as e:
        raise SchedError("state_unsafe", "the state dir cannot be trusted: %s" % e.message, e.detail) from None
    try:
        try:
            fd = _fs.open_file_at(dfd, LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
        except WorkerError as e:
            raise SchedError("state_unsafe", "sched.lock cannot be trusted: %s" % e.message, e.detail) from None
    finally:
        os.close(dfd)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        holder = {}
        try:
            holder = json.loads(os.pread(fd, 4096, 0).decode("utf-8") or "{}")
        except (OSError, ValueError, UnicodeDecodeError):
            pass
        os.close(fd)
        raise SchedError("scheduler_active", "another scheduler owns this state dir", {"holder": holder}) from None
    own = Ownership(fd, secrets.token_hex(16), os.getpid(), started_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    os.ftruncate(fd, 0)
    os.pwrite(fd, json.dumps(own.record(), sort_keys=True).encode("utf-8"), 0)
    return own


def acquire(node, state_dir, store, *, allow_sticky=False, clock=None, **session_kw):
    """The three ownership steps, in order. Returns the `Ownership`; the caller releases it at exit."""
    check_runner_session(node, **session_kw)
    own = take_lock(state_dir, allow_sticky=allow_sticky, started_at=(clock or store.clock).now())
    try:
        store.journal_node(request_id="ownership:" + own.token, kind="ownership",
                           data=dict(own.record(), event="acquired", state_dir=state_dir))
    except BaseException:
        own.release()
        raise
    return own


# ── the scheduler ──────────────────────────────────────────────────────────────────────────────
class Scheduler:
    """`dispatch(task) -> bool` runs (or starts running) one task; False means it declined and the task is
    not in flight. `budget_ok(run_view) -> bool` is the ceiling check (the supervisor's, from the per-turn usage deltas).
    `on_prior_attempt(task, reason)` handles a ready task whose retry the policy did not allow."""

    def __init__(self, store, cfg, dispatch, clock=None, *, budget_ok=None, on_prior_attempt=None,
                 retry_eligible=None, idle_s=IDLE_TICK_S, before_tick=None):
        self.store, self.cfg, self.dispatch = store, cfg, dispatch
        self.clock = clock or store.clock
        self.budget_ok = budget_ok
        self.on_prior_attempt = on_prior_attempt
        self.retry_eligible = retry_eligible or policy.no_retry_context
        self.before_tick = before_tick          # the supervisor's upkeep (`Supervisor.maintain`), on this thread
        self.idle_s = idle_s
        self._event = threading.Event()
        self._inflight = {}            # task_id -> {run_id, task_id, footprint}
        self._plans = {}               # plan_sha256 -> dag.order
        self.cancel_requests = []
        self.reconcile_requests = []
        self.ticks = 0

    @property
    def bounds(self):
        return {"node": self.cfg.concurrency, "run": self.cfg.run_concurrency}

    def wake(self):
        self._event.set()

    def request_cancel(self, run_id):
        """Registered with the gateway when no supervisor is wired: the intent is recorded and only queued here."""
        self.cancel_requests.append(run_id)
        self.wake()

    def request_reconcile(self, run_id):
        self.reconcile_requests.append(run_id)
        self.wake()

    def _dag_order(self, plan_sha256):
        if plan_sha256 not in self._plans:
            try:
                plan = json.loads(self.store.get_plan(plan_sha256).decode("utf-8"))
                self._plans[plan_sha256] = list((plan.get("dag") or {}).get("order") or [])
            except (StoreError, ValueError):
                self._plans[plan_sha256] = []
        return self._plans[plan_sha256]

    def open_runs(self):
        """Open runs whose submit is complete. Submit writes the run, its request, tasks, specs, edges, budget and
        approvals one by one and the run head LAST (request.py step 9): a run without a head is still being written,
        and a tick inside that window saw tasks with no edges yet (every one start-clear, the close task included) or
        no spec at all, and could dispatch them out of order. Such a run is invisible until its head exists."""
        return [r["run_id"] for r in _query(
            self.store, "SELECT r.run_id FROM runs r JOIN run_requests q ON q.run_id = r.run_id "
                        "JOIN run_heads h ON h.run_id = r.run_id "
                        "WHERE r.state = 'open' ORDER BY r.created_at, r.run_id")]

    def views(self):
        out = []
        for run_id in self.open_runs():
            v = self.store.run_view(run_id)
            v["dag_order"] = self._dag_order(v["plan_sha256"])
            out.append(v)
        return out

    def _settle_inflight(self, views, live):
        """Forget in-flight tasks the store now shows claimed, running or finished (or gone), or with an attempt
        newer than the one dispatched (an attempt that ended and was requeued between two ticks is `ready` again:
        without this it would stay in flight, and never be offered again)."""
        state = {t["task_id"]: t["state"] for v in views for t in v["tasks"]}
        seen = {t["task_id"]: len(t.get("attempts") or []) for v in views for t in v["tasks"]}
        live_ids = {a["task_id"] for a in live}
        for tid in list(self._inflight):
            if tid in live_ids or state.get(tid) not in policy.RUNNABLE \
                    or seen.get(tid, 0) > self._inflight[tid].get("attempts", 0):
                del self._inflight[tid]

    def plan(self):
        """(views, live, ready): one consistent pass over the store, nothing dispatched."""
        views = self.views()
        # an approval task whose prerequisites succeeded gets its pending approval now, bound to the current head
        if any(R.open_reachable_approvals(self.store, v) for v in views):
            views = self.views()
        live = self.store.live_attempts()
        self._settle_inflight(views, live)
        ready = policy.ready_set(views, live, self.bounds, now=self.clock.now(), budget_ok=self.budget_ok,
                                 inflight=list(self._inflight.values()))
        return views, live, ready

    def tick(self):
        """Compute the ready set and dispatch it (up to the bounds). Returns the dispatched tasks."""
        self.ticks += 1
        if self.before_tick is not None:
            self.before_tick()
        views, _live, ready = self.plan()
        by_run = {v["run_id"]: v for v in views}
        sent = []
        for t in ready:
            if t.get("attempts"):
                verdict = self.retry_eligible(task=t, run=by_run.get(t["run_id"]))
                ok, why = verdict if isinstance(verdict, tuple) else (bool(verdict), None)
                if not ok:
                    if self.on_prior_attempt is not None:
                        self.on_prior_attempt(t, why)
                    continue
            if self.dispatch is None:
                continue
            fp = (t.get("spec") or {}).get("footprint")
            self._inflight[t["task_id"]] = {"run_id": t["run_id"], "task_id": t["task_id"], "footprint": fp,
                                            "attempts": len(t.get("attempts") or [])}
            try:
                accepted = self.dispatch(t)
            except Exception:
                self._inflight.pop(t["task_id"], None)
                raise
            if accepted is False:
                self._inflight.pop(t["task_id"], None)
                continue
            sent.append(t)
        return sent

    def run_forever(self, stop):
        """Tick, then wait for `wake()` or the idle timeout, until `stop` (a threading.Event) is set."""
        while not stop.is_set():
            try:
                self.tick()
            except StoreError:
                pass            # a busy or briefly unavailable store: the next tick retries
            self._event.wait(self.idle_s)
            self._event.clear()
