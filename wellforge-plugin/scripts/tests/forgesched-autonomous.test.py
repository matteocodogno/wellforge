#!/usr/bin/env python3
"""forgesched on an autonomous node (WF-008B T12; specs/20261211-autonomous-deployment plan §10, spec AC-8, AC-11).

In-process, on a real state dir, a real node record (`forgeworker.node.provision`), a real store and a real gateway socket:
* the autonomous configuration (`config.autonomous`): root-owned operators file shape, ops gid, container backend, no
  adapter;
* the gateway's shared place (`<ipc>/sched.sock`, owner this euid, ops group, 0660, in a 0750/2750 directory of that
  group), verified at bind AND before every accepted connection; the peer uid still decides (`caller_unknown`);
* `serve.guarded`: the node's identity check before EVERY dispatch; a refusal dispatches nothing more and stops the loop;
* `autonomous.serve`: the `scheduler` session check (WF-008A seams for the account and console lookups), the lock,
  recovery before the gateway serves, the identity check wired as `before_dispatch`, a refusal re-raised as
  `DispatchRefused`, and everything closed and released afterwards.
The real cross-uid boundary (an operator in the ops group reaches the service's socket; an unlisted uid and a non-member
do not; a container cannot) is the Linux e2e's (scripts/tests/forgenode-linux-e2e.sh, step 13b).
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgesched-autonomous.test.py
"""
import json
import os
import socket
import sqlite3
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, SCRIPTS)
import forgeworker_testlib as T  # noqa: E402

from forgeworker import node as N  # noqa: E402
from forgesched import SchedError  # noqa: E402
from forgesched import autonomous as AU  # noqa: E402
from forgesched import config as CF  # noqa: E402
from forgesched import gateway as GW  # noqa: E402
from forgesched import scheduler as SC  # noqa: E402
from forgesched import serve as SSV  # noqa: E402

if sqlite3.sqlite_version_info < (3, 51, 3):
    sys.stderr.write("this suite needs a Python linking SQLite >= 3.51.3 (the store); this one: %s\n" % sqlite3.sqlite_version)
    sys.exit(2)
C = T.Checker("forgesched-autonomous")
_wd = threading.Timer(600, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()
ROOT = os.path.realpath(tempfile.mkdtemp(prefix="fsa-"))   # short: socket paths are at most 104 bytes on macOS
os.chmod(ROOT, 0o700)
ME, GID, OTHER = os.geteuid(), os.getegid(), os.geteuid() + 1


def sticky(path):
    while True:
        if os.stat(path).st_mode & 0o1000:
            return True
        if os.path.dirname(path) == path:
            return False
        path = os.path.dirname(path)


STICKY = sticky(ROOT)


class Layers:
    platform = "fake"

    def physical_host(self):
        return "h"

    def os_install(self):
        return "o"

    def boot_session(self):
        return "b"

    def boot_time(self):
        return "1.0"


class Accounts:
    def __init__(self, names=(), gids=()):
        self.names, self.gids = list(names), list(gids)

    def groups(self, uid):
        return self.names, self.gids


class Console:
    def __init__(self, owners=()):
        self._o = set(owners)

    def owners(self):
        return self._o


SEAMS = {"accounts": Accounts(), "console": Console()}
N_ = [0]


def fresh(name):
    N_[0] += 1
    d = os.path.join(ROOT, "%s%d" % (name, N_[0]))
    return d


def make_node(profile="autonomous_isolated", service_uid=ME):
    st = fresh("s")
    os.makedirs(st, 0o700)
    os.chmod(st, 0o700)
    auto = profile == "autonomous_isolated"
    N.provision(st, profile=profile, service_uid=service_uid if auto else ME, operator_uid=OTHER if auto else None,
                interpreter=sys.executable, reader=Layers(), owners={0, ME}, allow_sticky=STICKY)
    return st, N.load(st, allow_sticky=STICKY)


SVC_UID = ME + 1000      # the node's service identity in these cases: never the operator (S-1)


def make_ipc(mode=0o2750):
    d = fresh("i")
    os.mkdir(d)
    os.chmod(d, mode)
    return d


def ops_raw(uids=(ME,), **extra):
    entries = [dict({"uid": u, "roles": ["operator", "approver"]}, **extra) for u in uids]
    return json.dumps({"operators": entries}).encode()


def config(st, ipc, *, uids=(ME,), gid=GID):
    cfg = CF.autonomous(st, ipc_dir=ipc, ops_gid=gid, operators_raw=ops_raw(uids), operators_file="/etc/wellforge/operators.json",
                        node_state=st, service_uid=SVC_UID)
    return CF.Config(**dict(cfg.__dict__, allow_sticky=STICKY))


def mode(path):
    return os.lstat(path).st_mode & 0o7777


try:
    # ══ 1. the autonomous configuration ══════════════════════════════════════════════════════════
    print("# 1. config.autonomous")
    st, _nd = make_node()
    ipc = make_ipc()
    cfg = config(st, ipc)
    C.check("session scheduler, socket <ipc>/sched.sock, ops gid, container backend, no adapter, state in <state>",
            (cfg.session, cfg.socket_path, cfg.socket_gid, cfg.backends, cfg.adapters, cfg.run_repo),
            ("scheduler", os.path.join(ipc, "sched.sock"), GID, ("container",), {}, os.path.join(st, "repo.git")))
    C.check("the operators file: uid -> roles (WF-009's shape)", dict(cfg.operators),
            {ME: frozenset({"operator", "approver"})})
    for desc, kw, code in (
            ("the pre-T12 shape (uid + user)", {"operators_raw": ops_raw(user="op")}, "config_invalid"),
            ("root as an operator", {"operators_raw": ops_raw((0,))}, "config_invalid"),
            ("not JSON", {"operators_raw": b"{"}, "config_invalid"),
            ("an empty list", {"operators_raw": b'{"operators": []}'}, "config_invalid"),
            ("a gid of 0", {"ops_gid": 0}, "config_invalid"),
            ("a boolean gid", {"ops_gid": True}, "config_invalid"),
            ("a relative ipc dir", {"ipc_dir": "run/wellforge"}, "config_invalid"),
            ("the service uid as an operator (S-1)", {"service_uid": ME}, "config_invalid"),
            ("the service uid among several operators (S-1)", {"operators_raw": ops_raw((ME, SVC_UID))}, "config_invalid"),
            ("a missing service uid", {"service_uid": None}, "config_invalid"),
            ("a boolean service uid", {"service_uid": True}, "config_invalid")):
        args = dict(ipc_dir=ipc, ops_gid=GID, operators_raw=ops_raw(), operators_file="/etc/wellforge/operators.json",
                    node_state=st, service_uid=SVC_UID)
        args.update(kw)
        try:
            CF.autonomous(st, **args)
            got = "accepted"
        except SchedError as e:
            got = e.code
        C.check("config.autonomous refuses %s" % desc, got, code)
    # WF-008C: the execution config, the egress capability probe, the vault reader and the A1 reader are injected by the node
    # service (never read from a service-writable file; forgesched never imports forgenode, AC-9); absent = refused capability
    W_ID, E_ID = "sha256:" + "a" * 64, "sha256:" + "e" * 64
    CONT = {"runtime_id": "rt-1", "image": {"image_id": W_ID}, "egress_image": {"image_id": E_ID}}
    C.check("nothing injected: no container config, no egress probe, no vault, no A1 reader",
            (cfg.container, cfg.egress, cfg.credentials, cfg.authorizations), (None, None, None, None))
    probe, vault, reader = (lambda: {}), (lambda slots: {}), (lambda **kw: ([], []))
    base_args = dict(ipc_dir=ipc, ops_gid=GID, operators_raw=ops_raw(), operators_file="/etc/wellforge/operators.json",
                     node_state=st, service_uid=SVC_UID)
    got = CF.autonomous(st, container=CONT, egress=probe, credentials=vault, authorizations=reader, **base_args)
    C.check("injected: kept as given (the container config validated and copied)",
            (got.container, got.egress is probe, got.credentials is vault, got.authorizations is reader), (CONT, True, True, True))
    C.check("an injected callable never takes part in Config equality", got == CF.autonomous(st, container=CONT, **base_args), True)
    HCONT = dict(CONT, harness_image={"image_id": "sha256:" + "d" * 64, "definition": "/r/worker-image-claude/definition.json"})
    C.check("WF-008C §7.7: a derived harness image with its definition is kept as given",
            CF.autonomous(st, container=HCONT, **base_args).container, HCONT)
    for desc, kw in (("an unknown container key", {"container": dict(CONT, network="host")}),
                     ("no worker image", {"container": {"runtime_id": "rt-1"}}),
                     ("a worker image by tag", {"container": dict(CONT, image={"image_id": "alpine:latest"})}),
                     ("a bad runtime id", {"container": dict(CONT, runtime_id="")}),
                     ("the worker image as the enforcement image", {"container": dict(CONT, egress_image={"image_id": W_ID})}),
                     # WF-008C §7.7: the node-derived harness image is its own image and names its definition
                     ("a harness image without its definition", {"container": dict(CONT, harness_image={"image_id": "sha256:" + "d" * 64})}),
                     ("the published worker as the harness image",
                      {"container": dict(CONT, harness_image={"image_id": W_ID, "definition": "/r/worker-image-claude/definition.json"})}),
                     ("the enforcement image as the harness image",
                      {"container": dict(CONT, harness_image={"image_id": E_ID, "definition": "/r/worker-image-claude/definition.json"})}),
                     ("a harness image by tag",
                      {"container": dict(CONT, harness_image={"image_id": "claude:latest", "definition": "/r/d.json"})}),
                     ("a non-callable egress probe", {"egress": {"available": True}}),
                     ("a non-callable vault", {"credentials": "env"}),
                     ("a non-callable A1 reader", {"authorizations": "/etc/wellforge/attempt-authorizations"})):
        try:
            CF.autonomous(st, **dict(base_args, **kw))
            r = "accepted"
        except SchedError as e:
            r = e.code
        C.check("config.autonomous refuses %s" % desc, r, "config_invalid")
    calls = []

    def rp(path):
        calls.append(path)
        return ops_raw()
    got = AU.configure(state_dir=st, ipc_dir=ipc, ops_gid=GID, service_uid=SVC_UID, operators_file="/etc/wellforge/operators.json",
                       read_protected=rp, container=CONT, egress=probe, credentials=vault, authorizations=reader)
    C.check("autonomous.configure passes the injections through", (got.container, got.egress is probe, got.credentials is vault,
                                                                   got.authorizations is reader, calls),
            (CONT, True, True, True, ["/etc/wellforge/operators.json"]))
    import re as _re
    _src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "forgesched")
    C.check("no forgesched module imports forgenode (AC-9)", sorted(
        f for f in os.listdir(_src) if f.endswith(".py") and _re.search(r"^\s*(from|import)\s+forgenode\b",
                                                                         open(os.path.join(_src, f)).read(), _re.M)), [])
    C.check("the runner configuration keeps its place: <state>/sched.sock, no group",
            (CF.Config(state_dir=st).socket_path, CF.Config(state_dir=st).socket_gid), (os.path.join(st, "sched.sock"), None))

    # ══ 2. the gateway's shared place ═══════════════════════════════════════════════════════════
    print("# 2. the shared gateway place")
    ipc = make_ipc()
    sock = os.path.join(ipc, "sched.sock")
    s, ident = GW.bind_socket(ipc, sock, allow_sticky=STICKY, group=GID)
    st_ = os.lstat(sock)
    C.check("bind: a socket of ours, of the ops group (inherited from the directory, never chown'd), mode 0660",
            (st_.st_uid, st_.st_gid, mode(sock)), (ME, GID, 0o660))
    C.check("verify_place accepts it", GW.verify_place(ipc, sock, allow_sticky=STICKY, expect=ident, group=GID).st_ino, ident[1])

    def refused(fn):
        try:
            fn()
            return "accepted"
        except SchedError as e:
            return (e.code, e.detail.get("reason"))
    os.chmod(sock, 0o666)
    C.check("a socket opened to other (0666) is refused", refused(lambda: GW.verify_place(ipc, sock, allow_sticky=STICKY,
                                                                                          group=GID)), ("gateway_unsafe", "mode"))
    os.chmod(sock, 0o600)
    C.check("a socket closed to the ops group (0600) is refused: operators could not connect, and the place is not the "
            "declared one", refused(lambda: GW.verify_place(ipc, sock, allow_sticky=STICKY, group=GID)), ("gateway_unsafe", "mode"))
    os.chmod(sock, 0o660)
    C.check("another group than the ops gid is refused", refused(lambda: GW.verify_place(ipc, sock, allow_sticky=STICKY,
                                                                                         group=GID + 7)),
            ("gateway_unsafe", "dir_group"))
    # a writable directory is refused by WF-008A's chain walk itself ("mode"); one readable by other by the place check
    for m, why in ((0o2770, "mode"), (0o2755, "dir_mode"), (0o2757, "mode")):
        os.chmod(ipc, m)
        C.check("an IPC directory of mode %04o is refused (%s)" % (m, why),
                refused(lambda: GW.verify_place(ipc, sock, allow_sticky=STICKY, group=GID)), ("gateway_unsafe", why))
    os.chmod(ipc, 0o2750)
    # the bound socket is moved aside, not unlinked, so its inode stays allocated: an unlinked inode number may be reused
    # at once by the next bind (Linux does), which would make the replacement indistinguishable by (dev, ino)
    aside = os.path.join(ipc, "bound.sock")
    os.rename(sock, aside)
    s2, ident2 = GW.bind_socket(ipc, sock, allow_sticky=STICKY, group=GID)
    C.check("the replacement really is another inode", ident2 != ident, True)
    C.check("a replaced socket (another inode at the name) is refused against the bound identity",
            refused(lambda: GW.verify_place(ipc, sock, allow_sticky=STICKY, group=GID, expect=ident)), ("gateway_unsafe", "replaced"))
    s.close()
    s2.close()
    os.unlink(aside)
    os.unlink(sock)
    os.symlink("/nonexistent", sock)
    C.check("a symlink at the socket's name is refused at bind", refused(lambda: GW.bind_socket(ipc, sock, allow_sticky=STICKY,
                                                                                                group=GID)),
            ("gateway_unsafe", "occupied"))
    os.unlink(sock)
    bad = make_ipc(0o2770)
    C.check("bind refuses a group-writable IPC directory before creating anything",
            (refused(lambda: GW.bind_socket(bad, os.path.join(bad, "sched.sock"), allow_sticky=STICKY, group=GID)),
             os.listdir(bad)), (("gateway_unsafe", "mode"), []))
    C.check("bind refuses a socket path outside the IPC directory",
            refused(lambda: GW.bind_socket(ipc, os.path.join(ROOT, "sched.sock"), allow_sticky=STICKY, group=GID))[0],
            "gateway_unsafe")

    # the Gateway itself: verified again before every accepted connection; the peer uid decides who may speak
    st, nd = make_node()
    ipc = make_ipc()
    cfg = config(st, ipc)
    gw = GW.Gateway(cfg, lambda: SSV.open_store(cfg), {}, node_profile=nd.profile)
    gw.start()
    try:
        C.check("the gateway serves on <ipc>/sched.sock (0660, ops group)",
                (gw.socket_path, mode(gw.socket_path), os.lstat(gw.socket_path).st_gid), (cfg.socket_path, 0o660, GID))
        r = GW.call(cfg.socket_path, "ping")
        C.check("a listed operator uid: ping answered with its roles", (r.get("ok"), r.get("uid"), r.get("roles")),
                (True, ME, ["approver", "operator"]))
        from forgesched import AUTONOMOUS_TRUST_STATEMENT
        C.check("... and the autonomous trust statement (not the trusted-development one)", r.get("trust"),
                AUTONOMOUS_TRUST_STATEMENT)
        os.chmod(cfg.socket_path, 0o666)
        r = GW.call(cfg.socket_path, "ping")
        C.check("the place is re-verified per connection: a socket widened to 0666 is refused gateway_unsafe and serves "
                "nothing", (r.get("ok"), r.get("error")), (False, "gateway_unsafe"))
        os.chmod(cfg.socket_path, 0o660)
        os.chmod(ipc, 0o2770)
        r = GW.call(cfg.socket_path, "ping")
        C.check("... and a directory made group-writable likewise", (r.get("ok"), r.get("error")), (False, "gateway_unsafe"))
        os.chmod(ipc, 0o2750)
        C.check("restored: served again", GW.call(cfg.socket_path, "ping").get("ok"), True)

        def body(profile, n):
            return {"schema": "wellforge-run-request/1", "request_id": "au-%d" % n, "repo": "/nonexistent/src.git",
                    "base": "a" * 40, "feature": "specs/0001-demo", "objective": "x", "acceptance": ["AC-1"],
                    "profile": profile, "rigor": "production", "declared_risk": "low",
                    "harness": {"adapter": "claude-code"}, "scope": {"paths": ["src/**"]},
                    "envelope": {"backend": "container", "network_policy": "none"}}
        r = GW.call(cfg.socket_path, "submit", body("native", 1))
        C.check("D-NATCONT-1 under the scheduler session: a native request on the container backend is refused first "
                "(verification_unavailable / native_history_unavailable)",
                (r.get("ok"), r.get("error"), (r.get("detail") or {}).get("reason")),
                (False, "verification_unavailable", "native_history_unavailable"))
        r = GW.call(cfg.socket_path, "submit", body("full", 2))
        C.check("a full-profile request whose base cannot be fetched is refused before anything is created (the adapter "
                "check comes later in WF-009's order; with no adapter configured it can never pass: AC-7.4, WF-008C)",
                r.get("ok"), False)
        print("#   full-profile submit refusal on the autonomous node: %s" % r.get("error"))
        C.check("... and no run exists", GW.call(cfg.socket_path, "list").get("runs"), [])
    finally:
        gw.stop()
    C.check("the gateway removed its socket on stop", os.path.lexists(cfg.socket_path), False)
    cfg2 = config(st, ipc, uids=(OTHER,))
    gw = GW.Gateway(cfg2, lambda: SSV.open_store(cfg2), {}, node_profile=nd.profile)
    gw.start()
    try:
        r = GW.call(cfg2.socket_path, "ping")
        C.check("an unlisted uid that can connect (an ops member that is not an operator) is refused caller_unknown",
                (r.get("ok"), r.get("error")), (False, "caller_unknown"))
    finally:
        gw.stop()

    # ══ 3. the identity check before every dispatch ════════════════════════════════════════════
    print("# 3. serve.guarded")
    order, wakes = [], []
    verdicts = [None, None, RuntimeError("identity_conflict")]

    def verify():
        order.append("verify")
        v = verdicts.pop(0) if verdicts else None
        if v is not None:
            raise v

    def dispatch(task):
        order.append(("dispatch", task))
        return True
    stop = threading.Event()
    checked, held = SSV.guarded(dispatch, verify, stop, lambda: wakes.append(1))
    results = [checked("t1"), checked("t2"), checked("t3"), checked("t4")]
    C.check("verify runs before each dispatch; the refused one and every later one dispatch nothing",
            order, ["verify", ("dispatch", "t1"), "verify", ("dispatch", "t2"), "verify"])
    C.check("... declined (False), so the scheduler records no attempt for them", results, [True, True, False, False])
    C.check("... the loop is stopped and woken, and the refusal is kept", (stop.is_set(), len(wakes), type(held[0]).__name__),
            (True, 1, "RuntimeError"))

    # ══ 4. autonomous.serve ═════════════════════════════════════════════════════════════════════
    print("# 4. autonomous.serve")

    class FakeSupervisor:
        instances = []

        def __init__(self, store, cfg, adapters, **kw):
            self.cfg, self.adapters, self.kw = cfg, adapters, kw
            self.events, self.wake = [], None
            FakeSupervisor.instances.append(self)

        def scheduler_kwargs(self):
            return {}

        def maintain(self):
            pass

        def reconcile(self, store, request_id):
            self.events.append(("reconcile", os.path.lexists(self.cfg.socket_path)))
            return {"reconciled": [], "reopened": []}

        def dispatch(self, task):
            self.events.append(("dispatch", task.get("task_id")))
            return True

        request_cancel = request_reconcile = lambda self, *a: None

        def join(self, t):
            self.events.append("join")

    def run_in_thread(nd, cfg, verify, **kw):
        box, stop = {}, threading.Event()

        def body():
            try:
                box["ret"] = AU.serve(nd, cfg, stop, verify_identity=verify, supervisor_factory=FakeSupervisor,
                                      session_kw=SEAMS, emit=lambda line: box.setdefault("line", line), **kw)
            except BaseException as e:  # noqa: BLE001
                box["exc"] = e
        th = threading.Thread(target=body, daemon=True)
        th.start()
        return th, stop, box

    with T.autonomous_platforms("linux", "darwin"):
        st, nd = make_node()
        ipc = make_ipc()
        cfg = config(st, ipc)
        verified = []
        th, stop, box = run_in_thread(nd, cfg, lambda: verified.append(1))
        deadline = time.monotonic() + 60
        while "line" not in box and "exc" not in box and time.monotonic() < deadline:
            time.sleep(0.05)
        line = box.get("line") or {}
        sup = FakeSupervisor.instances[-1] if FakeSupervisor.instances else None
        C.check("serving: session scheduler, the socket in <ipc>, no adapter", (line.get("state"), line.get("session"),
                                                                                 line.get("socket"), line.get("adapters")),
                ("serving", "scheduler", cfg.socket_path, []))
        C.check("AC-8: recovery ran first, before the gateway's socket existed", sup.events[:1] if sup else None,
                [("reconcile", False)])
        C.check("the gateway answers the operator uid", GW.call(cfg.socket_path, "ping").get("uid"), ME)
        try:
            SC.take_lock(st, allow_sticky=STICKY).release()
            lock = "taken"
        except SchedError as e:
            lock = e.code
        C.check("sched.lock is held while serving: another scheduler is refused scheduler_active", lock, "scheduler_active")
        stop.set()
        th.join(30)
        C.check("stop: serve returns None, the gateway's socket is gone and the lock is released",
                (th.is_alive(), box.get("ret", "?"), "exc" in box, os.path.lexists(cfg.socket_path)), (False, None, False, False))
        own = SC.take_lock(st, allow_sticky=STICKY)
        own.release()
        db = os.path.join(st, "repo.git", "wellforge", "run-state", "runstate.sqlite3")
        c = sqlite3.connect(db, timeout=10)
        try:
            events = [json.loads(d) for (d,) in c.execute("SELECT data FROM node_journal WHERE kind='ownership' ORDER BY rowid")]
        finally:
            c.close()
        C.check("the ownership journal records the scheduler session acquired, then released",
                [(e["event"], e.get("session")) for e in events], [("acquired", "scheduler"), ("released", "scheduler")])

        # the identity check refuses while serving: nothing is dispatched, the loop stops, the refusal is re-raised
        class OneTaskScheduler(SC.Scheduler):
            def run_forever(self, stop):
                self.dispatch({"task_id": "t-1", "run_id": "r-1"})
                while not stop.is_set():
                    stop.wait(0.05)
        real = SC.Scheduler
        SC.Scheduler = OneTaskScheduler
        try:
            st, nd = make_node()
            ipc = make_ipc()
            cfg = config(st, ipc)

            def refuse():
                raise RuntimeError("identity_conflict runtime_identity")
            FakeSupervisor.instances.clear()
            th, stop, box = run_in_thread(nd, cfg, refuse)
            th.join(60)
        finally:
            SC.Scheduler = real
        sup = FakeSupervisor.instances[-1]
        exc = box.get("exc")
        C.check("A20 before dispatch: a refused identity dispatches nothing, stops the loop and is re-raised as "
                "DispatchRefused carrying the refusal",
                (th.is_alive(), type(exc).__name__, str(getattr(exc, "cause", "")), [e for e in sup.events if e[0] == "dispatch"],
                 os.path.lexists(cfg.socket_path)),
                (False, "DispatchRefused", "identity_conflict runtime_identity", [], False))
        try:
            SC.take_lock(st, allow_sticky=STICKY).release()
            lock = "released"
        except SchedError as e:
            lock = e.code
        C.check("... and the lock was released", lock, "released")

        # refusals before anything is served
        def outcome(nd, cfg, verify=lambda: None, **kw):
            # a refusal must happen before serving; if a regression lets it serve, a bounded stop turns the would-be
            # hang into a named failure ("served") instead of a CI job timeout (QE observation O2)
            stop = threading.Event()
            timer = threading.Timer(5.0, stop.set)
            timer.daemon = True
            timer.start()
            try:
                AU.serve(nd, cfg, stop, verify_identity=verify, supervisor_factory=FakeSupervisor,
                         session_kw=kw.pop("session_kw", SEAMS), **kw)
                return "served"
            except SchedError as e:
                return (e.code, e.detail.get("reason"))
            finally:
                timer.cancel()
        st, nd = make_node(profile="trusted_development")
        ipc = make_ipc()
        C.check("a trusted-development node: the scheduler session is refused (scheduler_on_trusted_development)",
                outcome(nd, config(st, ipc)), ("capability_unavailable", "scheduler_on_trusted_development"))
        st, nd = make_node(service_uid=OTHER + 5)
        ipc = make_ipc()
        C.check("an autonomous node whose service uid is not this euid: identity_mismatch",
                outcome(nd, config(st, ipc)), ("identity_mismatch", "not_service_uid"))
        st, nd = make_node()
        ipc = make_ipc()
        C.check("a service identity in an admin group: identity_mismatch",
                outcome(nd, config(st, ipc), session_kw={"accounts": Accounts(["sudo"], [27]), "console": Console()}),
                ("identity_mismatch", "service_uid_admin"))
        C.check("the runner's configuration is not the autonomous one: config_invalid",
                outcome(nd, CF.Config(state_dir=st, allow_sticky=STICKY))[0], "config_invalid")
        C.check("no identity check given: config_invalid (the node never serves without A20)",
                outcome(nd, config(st, ipc), verify=None)[0], "config_invalid")
        own = SC.take_lock(st, allow_sticky=STICKY)
        try:
            C.check("a held sched.lock: scheduler_active (the node service maps it to a transient exit)",
                    outcome(nd, config(st, ipc))[0], "scheduler_active")
        finally:
            own.release()
        C.check("nothing was bound by a refused start", os.listdir(ipc), [])

    with T.autonomous_platforms("linux"):
        st, nd = make_node()
        ipc = make_ipc()
        want = "served" if sys.platform.startswith("linux") else ("capability_unavailable", "autonomous_deferred")
        stop = threading.Event()
        stop.set()
        try:
            AU.serve(nd, config(st, ipc), stop, verify_identity=lambda: None, supervisor_factory=FakeSupervisor,
                     session_kw=SEAMS)
            got = "served"
        except SchedError as e:
            got = (e.code, e.detail.get("reason"))
        C.check("A19 with the production table: the scheduler session %s on %s" % ("serves" if want == "served" else
                                                                                   "is refused", sys.platform), got, want)
finally:
    T.cleanup(ROOT)
C.done()
