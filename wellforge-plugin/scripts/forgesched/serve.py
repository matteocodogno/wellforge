"""The serving core shared by both sessions (WF-009 `forge-sched.py serve`, the `runner` session; WF-008B T12, the
autonomous node's `scheduler` session through `forgesched.autonomous`). One sequence, so the two can never drift:

1. the caller has already checked its session and taken `<state>/sched.lock` (`scheduler.take_lock`);
2. open the store in `<state>/repo.git` and journal the ownership;
3. build the attempt supervisor and the scheduler;
4. recovery and reconcile (`Supervisor.reconcile`, R4) BEFORE the gateway serves and before any dispatch (AC-8);
5. the gateway (its place is the config's: `<state>` 0600, or `<ipc>` 0660 ops on an autonomous node);
6. the scheduler loop until `stop`; every dispatch first passes `before_dispatch` when one is given (the autonomous node's
   kernel-credential check, WF-008B A20). A refusal there dispatches nothing more: the loop stops and the refusal is
   re-raised to the caller after the gateway and the store are closed.
"""
from __future__ import annotations

import os
import threading

from . import SchedError, trust_statement
from . import config as CF
from . import request as R


def ensure_run_repo(path):
    """`<state>/repo.git`: the runner's own bare repository, where the store lives (R11). Created once, owner-only whatever the
    operator's umask: git runs with a private umask in the child only (`privstate`), and the store's parent directory
    (`repo.git/wellforge`, which forgerun would otherwise create with the process umask) is made 0700 before the store opens."""
    from . import privstate as PS
    if not os.path.isdir(path):
        import subprocess
        env = R._git_env()
        subprocess.run(["git", "init", "-q", "--bare", path], check=True, capture_output=True, env=env, umask=PS.PRIVATE_UMASK)
        os.chmod(path, 0o700)
    PS.mkdir_private(os.path.join(path, "wellforge"))
    return path


def open_store(cfg):
    from forgerun import Store
    ensure_run_repo(cfg.run_repo)
    return Store.open(cfg.run_repo)


def check_private_state(state):
    """Refuse runner state that is group/other-writable or not ours (`privstate.check_state`); never repaired here."""
    from . import privstate as PS
    findings, count = PS.check_state(state)
    if count:
        raise SchedError("state_unsafe", "%d runner-owned path(s) under %s are group/other-writable or not owned by this uid"
                         % (count, state), {"count": count, "findings": findings, "action": PS.ACTION})


def spec_reader(cfg):
    # the hardened reader over the run repository; submit fetches the base into it first (`fetch_base`)
    return R.git_blob_reader(cfg.run_repo)


class DispatchRefused(Exception):
    """Raised by `run` after the loop stopped because `before_dispatch` refused: `.cause` is the refusal."""

    def __init__(self, cause):
        super().__init__(str(cause))
        self.cause = cause


def guarded(dispatch, before_dispatch, stop, wake):
    """`dispatch(task) -> bool` behind `before_dispatch()`: when that raises, nothing is dispatched (the task is declined,
    so the scheduler records no attempt), `stop` is set and the refusal is kept for `run` to re-raise. Once refused, every
    later call declines without checking again."""
    refused = []

    def dispatch_checked(task):
        if refused:
            return False
        try:
            before_dispatch()
        except Exception as e:  # noqa: BLE001 - any refusal or failure of the check stops dispatching
            refused.append(e)
            stop.set()
            wake()
            return False
        return dispatch(task)
    return dispatch_checked, refused


def run(cfg, nd, own, stop, *, state, adapters, contracts=None, refused=None, supervisor_factory=None,
        before_dispatch=None, emit=None):
    """Steps 2-6 above. `stop` is a `threading.Event` or anything with `is_set()`, `set()` and `wait(seconds)`.
    `emit(dict)` receives the one `serving` line. Returns None when stopped; raises `DispatchRefused` after a
    `before_dispatch` refusal, `SchedError` / `StoreError` otherwise. Always closes what it opened; the caller releases
    `own`."""
    from forgesched import delivery as DL
    from forgesched import scheduler as SC
    from forgesched import supervisor as SV
    store = gw = None
    try:
        store = open_store(cfg)
        store.journal_node(request_id="ownership:" + own.token, kind="ownership",
                           data=dict(own.record(), event="acquired", state_dir=state, session=cfg.session))
        problems = {name: p["action"] for name, p in (refused or {}).items()}
        sup = (supervisor_factory or SV.Supervisor)(
            store, cfg, adapters, contracts=contracts, run_repo=DL.RunRepo(state, allow_sticky=cfg.allow_sticky),
            threaded=True, open_store=lambda: open_store(cfg))
        held = []
        sched = SC.Scheduler(store, cfg, dispatch=None, before_tick=sup.maintain, **sup.scheduler_kwargs())
        if before_dispatch is None:
            sched.dispatch = sup.dispatch
        else:
            sched.dispatch, held = guarded(sup.dispatch, before_dispatch, stop, sched.wake)
        sup.wake = sched.wake
        recovered = sup.reconcile(store, request_id="serve-start:" + own.token)     # R4 / AC-8: before any dispatch
        gw = _gateway(cfg, adapters, sup, sched, state, nd)
        gw.start()
        watcher = threading.Thread(target=_wake_on_stop, args=(stop, sched), name="forgesched-stop", daemon=True)
        watcher.start()
        if emit is not None:
            emit({"ok": True, "command": "serve", "state": "serving", "session": cfg.session, "socket": cfg.socket_path,
                  "pid": own.pid, "holder_token": own.token, "adapters": sorted(adapters), "adapter_problems": problems,
                  "recovered": {"reconciled": [r["attempt_id"] for r in recovered["reconciled"]],
                                "reopened": recovered["reopened"]},
                  "dispatch": "attempt supervisor", "trust": trust_statement(cfg)})
        sched.run_forever(stop)
        sup.join(5)
        if held:
            raise DispatchRefused(held[0])
        return None
    finally:
        if gw is not None:
            gw.stop()
        if store is not None:
            try:
                store.journal_node(request_id="ownership:%s:released" % own.token, kind="ownership",
                                   data=dict(own.record(), event="released", state_dir=state, session=cfg.session))
            except Exception:  # noqa: BLE001
                pass
            store.close()


def _gateway(cfg, adapters, sup, sched, state, nd):
    from forgesched import delivery as DL
    from forgesched import gateway as GW
    return GW.Gateway(cfg, lambda: open_store(cfg), adapters, spec_reader=spec_reader(cfg),
                      on_cancel=sup.request_cancel, on_reconcile=sup.request_reconcile, wake=sched.wake,
                      fetch_base=DL.RunRepo(state, allow_sticky=cfg.allow_sticky).fetch_base,
                      node_profile=nd.profile)


def _wake_on_stop(stop, sched):
    """A `stop` set from outside (a signal handler, the node service) wakes the loop at once instead of after its idle tick."""
    while not stop.is_set():
        stop.wait(1.0)
    sched.wake()
