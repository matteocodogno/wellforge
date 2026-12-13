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
Every client command takes `--socket PATH` instead of `--state DIR`: on an autonomous node (WF-008B) the scheduler is the
node service's `scheduler` session and operators reach `/run/wellforge/sched.sock` through the ops group.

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


from forgesched.serve import check_private_state, ensure_run_repo  # noqa: E402,F401 - the CLI's names, kept
from forgesched.serve import open_store as _open_store  # noqa: E402,F401
from forgesched.serve import spec_reader as _spec_reader  # noqa: E402,F401


def cmd_serve(args):
    return serve(_state(args), concurrency=args.concurrency, allow_sticky=args.allow_sticky)


def serve(state, *, concurrency=None, allow_sticky=False, adapters=None, contracts=None, supervisor_factory=None):
    """The `serve` command (the `runner` session). The command line never passes `adapters`: they come from runner.json,
    and a test double is refused there. A test suite that runs a real `serve` process with the fake adapter injects it
    here, in its own process (`adapters`, `contracts`), together with its supervisor wiring (`supervisor_factory(**kw)`,
    which receives exactly the arguments the default `Supervisor(...)` would). The serving sequence itself is
    `forgesched.serve.run`, shared with the autonomous node's `scheduler` session (WF-008B T12)."""
    from forgerun.errors import StoreError
    from forgeworker import node as N
    from forgesched import scheduler as SC   # T6
    from forgesched import serve as SV
    try:
        cfg = CF.load(state, allow_sticky=allow_sticky)
        check_private_state(state)        # before anything is created or dispatched: unsafe state is refused, never repaired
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
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_a: stop.set())
    signal.signal(signal.SIGINT, lambda *_a: stop.set())
    try:
        if adapters is None:
            adapters, contracts, refused = CF.load_adapters(cfg)
        else:
            refused = {}
        SV.run(cfg, nd, own, stop, state=state, adapters=adapters, contracts=contracts, refused=refused,
               supervisor_factory=supervisor_factory, emit=lambda line: out(line, line=True))
        return EXIT_OK
    except SchedError as e:
        out(e.to_reply(), line=True)
        return EXIT_REFUSED
    except StoreError as e:
        out({"ok": False, "error": e.code, "detail": {"message": e.message}}, line=True)
        return EXIT_REFUSED
    finally:
        own.release()


def _client(args, command, payload):
    sock = os.path.abspath(args.socket) if getattr(args, "socket", None) else os.path.join(_state(args), CF.SOCKET_NAME)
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


HOST_TERMINATION_LIMIT = ("macOS: the host backend cannot prove that a worker's process group has terminated (WF-008A); "
                          "a host attempt here ends termination_unverified and its task waits for a person (needs_human), "
                          "so use the container backend for runs that must conclude unattended")


def cmd_doctor(args):
    """Report, never prompt and never change anything: the interpreter and its SQLite, the state dir, runner.json and
    the operators file, the gateway socket, the node (profile, interpreter) and whether a `runner` session is allowed
    on it, every configured adapter's readiness with the operator's action, the same-UID trust statement, and the
    platform's limitations (macOS: host termination is unverifiable)."""
    import platform
    import sqlite3
    state = _state(args)
    checks = []

    def check(name, fn):
        try:
            value = fn()
            detail = value if isinstance(value, (str, int, float, bool, type(None))) else "ok"
            checks.append({"check": name, "ok": True, "detail": detail})
            return value
        except SchedError as e:
            checks.append({"check": name, "ok": False, "error": e.code, "detail": e.message,
                           **({"action": e.detail["action"]} if e.detail.get("action") else {}),
                           **({"findings": e.detail["findings"]} if e.detail.get("findings") else {})})
        except Exception as e:  # noqa: BLE001 - doctor reports, it never raises
            checks.append({"check": name, "ok": False, "error": getattr(e, "code", type(e).__name__),
                           "detail": str(getattr(e, "message", e))[:300]})
        return None

    def sqlite_ok():
        from forgerun import db as DB
        DB.check_runtime()
        return "Python %s, SQLite %s" % (platform.python_version(), sqlite3.sqlite_version)
    interpreter = {"python": sys.executable, "version": platform.python_version(), "sqlite": sqlite3.sqlite_version}
    check("interpreter links SQLite >= 3.51.3 (the run store)", sqlite_ok)
    check("state dir owner-only (0700) on a trusted chain",
          lambda: CF.check_state_dir(state, allow_sticky=args.allow_sticky))
    cfg = check("runner.json and operators file", lambda: CF.load(state, allow_sticky=args.allow_sticky))
    check("runner-owned state owner-only (no group/other-writable entry, none of another uid)",
          lambda: check_private_state(state) or "ok")
    sock = os.path.join(state, CF.SOCKET_NAME)
    if os.path.lexists(sock):
        check("gateway socket 0600 and ours", lambda: GW.verify_place(state, sock, allow_sticky=args.allow_sticky))
    else:
        checks.append({"check": "gateway socket", "ok": True, "detail": "absent (no scheduler is serving)"})
    readiness, node = {}, None
    if cfg is not None:
        from forgeworker import authz as AZ
        from forgeworker import node as N
        nd = check("node record (node.json)", lambda: N.load(cfg.node_state, allow_sticky=cfg.allow_sticky))
        node = {"node_state": cfg.node_state, "backends": list(cfg.backends), "profile": None, "interpreter": None,
                "runner_session": "unknown (no node record)"}
        if nd is not None:
            node.update(profile=nd.profile, interpreter=nd.interpreter)
            if check("runner session on this node", lambda: AZ.check_session(nd, session="runner") or "allowed"):
                node["runner_session"] = "allowed"
            else:
                node["runner_session"] = "refused: %s" % checks[-1].get("error")
        else:
            checks.append({"check": "runner session on this node", "ok": False, "error": "node_unavailable",
                           "detail": "no readable node record at %s: provision the node first" % cfg.node_state})
        adapters, _contracts, refused = CF.load_adapters(cfg)
        for name, problem in refused.items():
            readiness[name] = {"ready": False, "code": problem["code"], "action": problem["action"]}
        for name, adapter in sorted(adapters.items()):
            try:
                r = adapter.readiness(None)    # binary and provisioning only: an adapter's readiness never prompts
                readiness[name] = {"ready": bool(r.ready), "code": r.code, "action": r.action}
            except Exception as e:  # noqa: BLE001
                readiness[name] = {"ready": False, "code": "harness_unavailable",
                                   "action": "adapter readiness failed (%s): check its runner.json settings"
                                             % type(e).__name__}
    limitations = [HOST_TERMINATION_LIMIT] if sys.platform == "darwin" else []
    ok = all(c["ok"] for c in checks)
    out({"ok": ok, "command": "doctor", "state": state, "platform": "%s %s" % (platform.system(), platform.machine()),
         "interpreter": interpreter, "node": node, "checks": checks, "readiness": readiness,
         "verification": sorted(cfg.verification) if cfg else [], "trust": TRUST_STATEMENT,
         "limitations": limitations})
    return EXIT_OK if ok else EXIT_REFUSED


def main(argv=None):
    p = argparse.ArgumentParser(prog="forge-sched.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, *, client=True, **kw):
        sp = sub.add_parser(name, **kw)
        if client:
            where = sp.add_mutually_exclusive_group(required=True)
            where.add_argument("--state", help="the runner's owner-only state directory (its socket is <state>/sched.sock)")
            where.add_argument("--socket", help="the gateway socket itself: an autonomous node's /run/wellforge/sched.sock, "
                                                "reached through the ops group (WF-008B)")
        else:
            sp.add_argument("--state", required=True, help="the runner's owner-only state directory")
        sp.add_argument("--allow-sticky", action="store_true", help=argparse.SUPPRESS)
        return sp
    s = add("serve", client=False)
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
    add("doctor", client=False)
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
