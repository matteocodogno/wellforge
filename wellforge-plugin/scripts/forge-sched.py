#!/usr/bin/env python3
"""forge-sched.py - the WF-009 headless runner: `serve` and its local client (specs/20261211-headless-runner).

  forge-sched.py serve     --state DIR [--concurrency N]
  forge-sched.py submit    --state DIR <request.json>
  forge-sched.py status    --state DIR <run>
  forge-sched.py list      --state DIR
  forge-sched.py cancel    --state DIR <run>
  forge-sched.py approve   --state DIR <run> <task> --revision SHA --request-sha256 HEX --scope-sha256 HEX --gate G
  forge-sched.py reject    --state DIR <run> <task> --revision SHA --request-sha256 HEX --scope-sha256 HEX --gate G
  forge-sched.py reconcile --state DIR [<run>]
  forge-sched.py ping      --state DIR
  forge-sched.py doctor    --state DIR

`serve` is a foreground process the operator starts (it never daemonizes): the runner session check, the
ownership lock, the gateway thread and the scheduler loop, until SIGINT/SIGTERM. Every client command sends
one frame to `<state>/sched.sock` and prints the JSON reply; the exit code is 0 for `ok`, 1 otherwise.

Trust: the gateway authenticates the caller's uid; every process running as an operator uid, including
host-backend workers, can connect; protected separation requires WF-008B.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from forgesched import SchedError, TRUST_STATEMENT  # noqa: E402
from forgesched import config as CF  # noqa: E402
from forgesched import gateway as GW  # noqa: E402
from forgesched import request as R  # noqa: E402

EXIT_OK, EXIT_REFUSED, EXIT_USAGE = 0, 1, 2


def out(obj, *, line=False):
    sys.stdout.write((json.dumps(obj, sort_keys=True) if line else json.dumps(obj, indent=1, sort_keys=True)) + "\n")
    sys.stdout.flush()


def _state(args):
    return os.path.realpath(os.path.abspath(args.state))


def _open_store(cfg):
    from forgerun import Store
    ensure_run_repo(cfg.run_repo)
    return Store.open(cfg.run_repo)


def ensure_run_repo(path):
    """`<state>/repo.git`: the runner's own bare repository, where the store lives (R11). Created once."""
    if not os.path.isdir(path):
        import subprocess
        env = R._git_env()
        subprocess.run(["git", "init", "-q", "--bare", path], check=True, capture_output=True, env=env)
        os.chmod(path, 0o700)
    return path


def _spec_reader(cfg):
    # the hardened reader over the run repository; submit fetches the base into it first (`fetch_base`)
    return R.git_blob_reader(cfg.run_repo)


def cmd_serve(args):
    return serve(_state(args), concurrency=args.concurrency, allow_sticky=args.allow_sticky)


def serve(state, *, concurrency=None, allow_sticky=False, adapters=None, contracts=None, supervisor_factory=None):
    """The `serve` command. The command line never passes `adapters`: they come from runner.json, and a test double
    is refused there. A test suite that runs a real `serve` process with the fake adapter injects it here, in its
    own process (`adapters`, `contracts`), together with its supervisor wiring (`supervisor_factory(**kw)`, which
    receives exactly the arguments the default `Supervisor(...)` would)."""
    from forgerun.errors import StoreError
    from forgeworker import node as N
    from forgesched import scheduler as SC   # T6
    try:
        cfg = CF.load(state, allow_sticky=allow_sticky)
        if concurrency:
            cfg = CF.Config(**dict(cfg.__dict__, concurrency=concurrency,
                                   run_concurrency=min(cfg.run_concurrency, concurrency)))
        try:
            nd = N.load(cfg.node_state, allow_sticky=cfg.allow_sticky)
        except Exception as e:  # noqa: BLE001 - a node that cannot be read refuses the runner
            code = getattr(e, "code", "node_unavailable")
            raise SchedError(code, "the node record cannot be read: %s" % getattr(e, "message", e),
                             getattr(e, "detail", {})) from None
        SC.check_runner_session(nd)
        own = SC.take_lock(state, allow_sticky=cfg.allow_sticky)
    except SchedError as e:
        out(e.to_reply(), line=True)
        return EXIT_REFUSED
    store = None
    gw = None
    try:
        store = _open_store(cfg)
        store.journal_node(request_id="ownership:" + own.token, kind="ownership",
                           data=dict(own.record(), event="acquired", state_dir=state))
        from forgesched import delivery as DL
        from forgesched import supervisor as SV  # T8
        if adapters is None:
            adapters, contracts, refused = CF.load_adapters(cfg)
        else:
            refused = {}
        problems = {name: p["action"] for name, p in refused.items()}
        sup = (supervisor_factory or SV.Supervisor)(
            store, cfg, adapters, contracts=contracts, run_repo=DL.RunRepo(state, allow_sticky=cfg.allow_sticky),
            threaded=True, open_store=lambda: _open_store(cfg))
        sched = SC.Scheduler(store, cfg, dispatch=sup.dispatch, before_tick=sup.maintain, **sup.scheduler_kwargs())
        sup.wake = sched.wake
        recovered = sup.reconcile(store, request_id="serve-start:" + own.token)     # R4: before any dispatch
        gw = GW.Gateway(cfg, lambda: _open_store(cfg), adapters, spec_reader=_spec_reader(cfg),
                        on_cancel=sup.request_cancel, on_reconcile=sup.request_reconcile, wake=sched.wake,
                        fetch_base=DL.RunRepo(state, allow_sticky=cfg.allow_sticky).fetch_base)
        gw.start()
        stop = threading.Event()

        def _stop(*_a):
            stop.set()
            sched.wake()
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        out({"ok": True, "command": "serve", "state": "serving", "socket": cfg.socket_path, "pid": own.pid,
             "holder_token": own.token, "adapters": sorted(adapters), "adapter_problems": problems,
             "recovered": {"reconciled": [r["attempt_id"] for r in recovered["reconciled"]],
                           "reopened": recovered["reopened"]},
             "dispatch": "attempt supervisor", "trust": TRUST_STATEMENT}, line=True)
        sched.run_forever(stop)
        sup.join(5)
        return EXIT_OK
    except SchedError as e:
        out(e.to_reply(), line=True)
        return EXIT_REFUSED
    except StoreError as e:
        out({"ok": False, "error": e.code, "detail": {"message": e.message}}, line=True)
        return EXIT_REFUSED
    finally:
        if gw is not None:
            gw.stop()
        if store is not None:
            try:
                store.journal_node(request_id="ownership:%s:released" % own.token, kind="ownership",
                                   data=dict(own.record(), event="released", state_dir=state))
            except Exception:  # noqa: BLE001
                pass
            store.close()
        own.release()


def _client(args, command, payload):
    sock = os.path.join(_state(args), CF.SOCKET_NAME)
    try:
        reply = GW.call(sock, command, payload)
    except SchedError as e:
        reply = e.to_reply()
    except OSError as e:
        reply = {"ok": False, "error": "gateway_unavailable", "detail": {"socket": sock, "message": str(e)}}
    out(reply)
    return EXIT_OK if reply.get("ok") else EXIT_REFUSED


def cmd_submit(args):
    try:
        with open(args.file, encoding="utf-8") as f:
            body = json.load(f)
    except (OSError, ValueError) as e:
        out({"ok": False, "error": "request_invalid", "detail": {"message": "cannot read %s: %s" % (args.file, e)}})
        return EXIT_USAGE
    return _client(args, "submit", body)


def _decision(args, command):
    return _client(args, command, {"run_id": args.run, "task_id": args.task, "revision": args.revision,
                                   "request_sha256": args.request_sha256, "scope_sha256": args.scope_sha256,
                                   "gate": args.gate, "request_id": args.request_id or uuid.uuid4().hex})


def cmd_doctor(args):
    state = _state(args)
    checks = []

    def check(name, fn):
        try:
            value = fn()
            detail = value if isinstance(value, (str, int, float, bool, type(None))) else "ok"
            checks.append({"check": name, "ok": True, "detail": detail})
            return value
        except SchedError as e:
            checks.append({"check": name, "ok": False, "error": e.code, "detail": e.message})
        except Exception as e:  # noqa: BLE001 - doctor reports, it never raises
            checks.append({"check": name, "ok": False, "error": type(e).__name__, "detail": str(e)[:300]})
        return None

    check("state dir owner-only (0700) on a trusted chain",
          lambda: CF.check_state_dir(state, allow_sticky=args.allow_sticky))
    cfg = check("runner.json and operators file", lambda: CF.load(state, allow_sticky=args.allow_sticky))
    sock = os.path.join(state, CF.SOCKET_NAME)
    if os.path.lexists(sock):
        check("gateway socket 0600 and ours", lambda: GW.verify_place(state, sock, allow_sticky=args.allow_sticky))
    else:
        checks.append({"check": "gateway socket", "ok": True, "detail": "absent (no scheduler is serving)"})
    readiness = {}
    if cfg is not None:
        from forgeworker import authz as AZ
        from forgeworker import node as N
        check("runner session on this node", lambda: AZ.check_session(
            N.load(cfg.node_state, allow_sticky=cfg.allow_sticky), session="runner") or "allowed")
        for name, problem in CF.adapter_wiring_problems(cfg).items():
            readiness[name] = {"ready": False, "code": "harness_unavailable", "action": problem}
    ok = all(c["ok"] for c in checks)
    out({"ok": ok, "command": "doctor", "state": state, "checks": checks, "readiness": readiness,
         "verification": sorted(cfg.verification) if cfg else [], "trust": TRUST_STATEMENT})
    return EXIT_OK if ok else EXIT_REFUSED


def main(argv=None):
    p = argparse.ArgumentParser(prog="forge-sched.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, **kw):
        sp = sub.add_parser(name, **kw)
        sp.add_argument("--state", required=True, help="the runner's owner-only state directory")
        sp.add_argument("--allow-sticky", action="store_true", help=argparse.SUPPRESS)
        return sp
    s = add("serve")
    s.add_argument("--concurrency", type=int, choices=range(1, CF.MAX_CONCURRENCY + 1), metavar="N")
    add("submit").add_argument("file")
    add("status").add_argument("run")
    add("list")
    add("cancel").add_argument("run")
    for name in ("approve", "reject"):
        d = add(name)
        d.add_argument("run")
        d.add_argument("task")
        for opt in ("--revision", "--request-sha256", "--scope-sha256", "--gate"):
            d.add_argument(opt, required=True)
        d.add_argument("--request-id")
    add("reconcile").add_argument("run", nargs="?")
    add("ping")
    add("doctor")
    a = p.parse_args(argv)
    if a.cmd == "serve":
        return cmd_serve(a)
    if a.cmd == "doctor":
        return cmd_doctor(a)
    if a.cmd == "submit":
        return cmd_submit(a)
    if a.cmd in ("approve", "reject"):
        return _decision(a, a.cmd)
    if a.cmd == "status":
        return _client(a, "status", {"run_id": a.run})
    if a.cmd == "cancel":
        return _client(a, "cancel", {"run_id": a.run, "request_id": uuid.uuid4().hex})
    if a.cmd == "reconcile":
        return _client(a, "reconcile", {"run_id": a.run, "request_id": uuid.uuid4().hex} if a.run
                       else {"request_id": uuid.uuid4().hex})
    return _client(a, a.cmd, {})


if __name__ == "__main__":
    sys.exit(main())
