#!/usr/bin/env python3
"""forgesched ownership (WF-009 T6; specs/20261211-headless-runner plan §2, AC-4.5; amendment A1).

Real `forge-sched.py serve` processes on a real state dir with a real node record (`forgeworker.node.provision`):
the runner session check first, then `flock(LOCK_EX|LOCK_NB)` on `<state>/sched.lock`, then the ownership
record in the store's node journal. A second `serve` is refused `scheduler_active` while the first lives;
after SIGKILL of the first (the kernel drops the lock) a new `serve` takes ownership over. On an autonomous
node fixture the runner session is refused (`capability_unavailable` / `runner_on_autonomous`) before any lock,
socket or store exists. The in-process functions are checked too.
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgesched-ownership.test.py
"""
import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402  (the node test helpers: make_tmp, Checker, mode, cleanup)

from forgeworker import node as N  # noqa: E402
from forgesched import SchedError  # noqa: E402
from forgesched import config as CF  # noqa: E402
from forgesched import gateway as GW  # noqa: E402
from forgesched import scheduler as S  # noqa: E402

if sqlite3.sqlite_version_info < (3, 51, 3):
    sys.stderr.write("this suite needs a Python linking SQLite >= 3.51.3 (the store); this one: %s\n" % sqlite3.sqlite_version)
    sys.exit(2)
C = T.Checker("forgesched-ownership")
_wd = threading.Timer(600, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()
import tempfile  # noqa: E402
ROOT = os.path.realpath(tempfile.mkdtemp(prefix="fso-"))  # short: socket paths are at most 104 bytes on macOS
os.chmod(ROOT, 0o700)
ME, SVC = os.geteuid(), 4242
CLI = os.path.join(SCRIPTS, "forge-sched.py")
PROCS = []


def sticky(path):
    while True:
        if os.stat(path).st_mode & 0o1000:
            return True
        if os.path.dirname(path) == path:
            return False
        path = os.path.dirname(path)


STICKY = sticky(ROOT)
FLAG = ["--allow-sticky"] if STICKY else []


class Layers:
    """The node-layer reader of the forgeworker suites: fixed identities, no host probing."""
    platform = "fake"

    def physical_host(self):
        return "h"

    def os_install(self):
        return "o"

    def boot_session(self):
        return "b"

    def boot_time(self):
        return "1.0"


def make_state(name, profile):
    st = os.path.join(ROOT, name)
    os.makedirs(st, 0o700)
    os.chmod(st, 0o700)
    for fn, obj in (("runner.json", {"schema": CF.SCHEMA, "adapters": {"fake": {"import_dir": "/nonexistent", "module": "x", "class": "X"}}}),
                    ("operators.json", {"operators": [{"uid": ME, "roles": ["operator", "approver"]}]})):
        fd = os.open(os.path.join(st, fn), os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, json.dumps(obj).encode())
        os.close(fd)
    auto = profile == "autonomous_isolated"
    N.provision(st, profile=profile, service_uid=SVC if auto else ME, operator_uid=ME if auto else None,
                interpreter=sys.executable, reader=Layers(), owners={0, ME}, allow_sticky=STICKY)
    return st


def serve(st, *extra):
    p = subprocess.Popen([sys.executable, CLI, "serve", "--state", st] + FLAG + list(extra), stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    PROCS.append(p)
    return p


def first_line(p, timeout=60):
    """The first stdout line of a serve process, parsed (its ready or refusal message)."""
    box = []
    th = threading.Thread(target=lambda: box.append(p.stdout.readline()), daemon=True)
    th.start()
    th.join(timeout)
    if not box or not box[0]:
        return {"_none": True, "stderr": p.stderr.read() if p.poll() is not None else ""}
    return json.loads(box[0])


def ownership_entries(st):
    path = os.path.join(st, "repo.git", "wellforge", "run-state", "runstate.sqlite3")
    if not os.path.exists(path):
        return []
    c = sqlite3.connect(path, timeout=10)
    try:
        return [json.loads(d) for (d,) in c.execute("SELECT data FROM node_journal WHERE kind='ownership' ORDER BY rowid")]
    finally:
        c.close()


try:
    # ══ 1. a second serve is refused while the first lives ═════════════════════════════════════
    print("# 1. scheduler_active")
    ST = make_state("t", "trusted_development")
    p1 = serve(ST)
    m1 = first_line(p1)
    C.check("the first serve owns the state dir and serves", (m1.get("ok"), m1.get("state"), m1.get("pid")),
            (True, "serving", p1.pid))
    C.check("... sched.lock is owner-only", T.mode(os.path.join(ST, "sched.lock")), 0o600)
    C.check("... the gateway answers", GW.call(os.path.join(ST, "sched.sock"), "ping").get("uid"), ME)
    own = ownership_entries(ST)
    C.check("... its ownership is a node-journal fact with pid, start time and holder token",
            [(e["event"], e["pid"], e["holder_token"], bool(e["started_at"])) for e in own],
            [("acquired", p1.pid, m1["holder_token"], True)])
    t0 = time.monotonic()
    p2 = serve(ST)
    m2 = first_line(p2)
    rc2 = p2.wait(30)
    C.check("a second serve (a real process): refused scheduler_active, exit 1", (m2.get("error"), rc2),
            ("scheduler_active", 1))
    C.check("... at once (non-blocking)", time.monotonic() - t0 < 20, True)
    C.check("... naming the holder", (m2["detail"]["holder"].get("pid"), m2["detail"]["holder"].get("holder_token")),
            (p1.pid, m1["holder_token"]))
    C.check("... and the first still serves", GW.call(os.path.join(ST, "sched.sock"), "ping").get("ok"), True)
    C.check("... no second ownership fact", len(ownership_entries(ST)), 1)
    try:
        S.take_lock(ST, allow_sticky=STICKY)
        e = None
    except SchedError as ex:
        e = ex.code
    C.check("in-process take_lock: scheduler_active too", e, "scheduler_active")

    # ══ 2. SIGKILL of the owner: the next serve takes ownership over ═══════════════════════════
    print("# 2. takeover after SIGKILL")
    os.kill(p1.pid, signal.SIGKILL)
    p1.wait(30)
    C.check("the killed owner left its socket behind (stale)", os.path.exists(os.path.join(ST, "sched.sock")), True)
    p3 = serve(ST)
    m3 = first_line(p3)
    C.check("after SIGKILL a new serve succeeds", (m3.get("ok"), m3.get("state"), m3.get("pid")), (True, "serving", p3.pid))
    C.check("... with a new holder token", m3["holder_token"] != m1["holder_token"], True)
    C.check("... and serves on the replaced socket", GW.call(os.path.join(ST, "sched.sock"), "ping").get("ok"), True)
    C.check("... recorded as a second ownership fact", [e["pid"] for e in ownership_entries(ST)], [p1.pid, p3.pid])
    p3.send_signal(signal.SIGTERM)
    rc3 = p3.wait(30)
    C.check("SIGTERM: a clean exit (0), the release recorded, the socket removed",
            (rc3, ownership_entries(ST)[-1]["event"], os.path.exists(os.path.join(ST, "sched.sock"))),
            (0, "released", False))
    p4 = serve(ST)
    m4 = first_line(p4)
    C.check("after a clean exit the next serve owns it again", m4.get("state"), "serving")
    p4.send_signal(signal.SIGINT)
    C.check("SIGINT stops it cleanly too", p4.wait(30), 0)

    # ══ 3. the runner session is refused on an autonomous node ═════════════════════════════════
    print("# 3. runner on an autonomous node")
    AU = make_state("a", "autonomous_isolated")
    p5 = serve(AU)
    m5 = first_line(p5)
    rc5 = p5.wait(30)
    C.check("serve on an autonomous node fixture: capability_unavailable / runner_on_autonomous, exit 1",
            (m5.get("error"), m5.get("detail", {}).get("reason"), rc5),
            ("capability_unavailable", "runner_on_autonomous", 1))
    C.check("... refused before the lock, the socket or the store exist",
            [os.path.exists(os.path.join(AU, n)) for n in ("sched.lock", "sched.sock", "repo.git")], [False, False, False])
    try:
        S.check_runner_session(N.load(AU, allow_sticky=STICKY))
        e = None
    except SchedError as ex:
        e = (ex.code, ex.detail.get("reason"))
    C.check("in-process: check_runner_session refuses the autonomous node", e,
            ("capability_unavailable", "runner_on_autonomous"))
    C.check("in-process: the trusted-development node passes",
            S.check_runner_session(N.load(ST, allow_sticky=STICKY)), None)
    try:
        S.check_runner_session(N.load(ST, allow_sticky=STICKY), unattended=True)
        e = None
    except SchedError as ex:
        e = ex.detail.get("reason")
    C.check("in-process: an unattended runner is refused", e, "runner_unattended")
    NOSTATE = os.path.join(ROOT, "x")
    os.makedirs(NOSTATE, 0o700)
    p6 = serve(NOSTATE)
    m6 = first_line(p6)
    C.check("serve without runner.json: refused, exit 1", (m6.get("error"), p6.wait(30)), ("config_missing", 1))
    LOOSE = make_state("l", "trusted_development")
    os.chmod(LOOSE, 0o750)
    p7 = serve(LOOSE)
    m7 = first_line(p7)
    os.chmod(LOOSE, 0o700)
    C.check("serve on a state dir that is not 0700: refused", (m7.get("error"), p7.wait(30)), ("state_unsafe", 1))

    # ══ 4. acquire(): the three steps in order, in process ═════════════════════════════════════
    print("# 4. acquire in process")
    if True:
        from forgerun import Store  # noqa: E402
        IP = make_state("i", "trusted_development")
        subprocess.run(["git", "init", "-q", "--bare", os.path.join(IP, "repo.git")], check=True,
                       env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"))
        with Store.open(os.path.join(IP, "repo.git")) as store:
            o = S.acquire(N.load(IP, allow_sticky=STICKY), IP, store, allow_sticky=STICKY)
            C.check("acquire: lock held, ownership journaled", [e["holder_token"] for e in ownership_entries(IP)], [o.token])
            try:
                S.acquire(N.load(IP, allow_sticky=STICKY), IP, store, allow_sticky=STICKY)
                e = None
            except SchedError as ex:
                e = ex.code
            C.check("a second acquire in process: scheduler_active", e, "scheduler_active")
            o.release()
            o2 = S.acquire(N.load(IP, allow_sticky=STICKY), IP, store, allow_sticky=STICKY)
            C.check("released: acquired again", len(ownership_entries(IP)), 2)
            o2.release()
            try:
                S.acquire(N.load(AU, allow_sticky=STICKY), IP, store, allow_sticky=STICKY)
                e = None
            except SchedError as ex:
                e = ex.detail.get("reason")
            C.check("acquire with an autonomous node: refused before the lock", (e, len(ownership_entries(IP))),
                    ("runner_on_autonomous", 2))
finally:
    for p in PROCS:
        if p.poll() is None:
            p.kill()
            p.wait(10)
    T.cleanup(ROOT)
C.done()
