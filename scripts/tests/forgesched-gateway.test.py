#!/usr/bin/env python3
"""forgesched gateway (WF-009 T5; specs/20261211-headless-runner plan §4, §5, AC-8.1-8.4, AC-7.2).

A REAL `AF_UNIX` socket in a real owner-only state dir, a real store, real git, and the kernel's peer uid
(`LOCAL_PEERCRED` / `getpeereid` on macOS, `SO_PEERCRED` on Linux): nothing about the caller's identity is
mocked. Covers: the real peer uid on this machine; an unknown uid refused (an operators.json without it);
a role refusal; a forged body uid ignored; an oversize frame; a slow client hitting the 5 s read deadline;
the closed command set; a socket or state dir with the wrong mode refused; the same-uid trust assumption;
submit / status / list / approve / cancel / reconcile through the socket; every refusal journaled; the CLI.
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgesched-gateway.test.py
"""
import json
import os
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time

# Lives in scripts/tests (not shipped): it drives the execution adapters in adapters/runtime, which the
# shipped plugin never references (harness-runtime.test.py `fake_is_never_offered_to_users`).
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.join(REPO_ROOT, "wellforge-plugin", "scripts")
HERE = os.path.join(SCRIPTS, "tests")
for p in (SCRIPTS, HERE, os.path.join(REPO_ROOT, "adapters", "runtime")):
    if p not in sys.path:
        sys.path.insert(0, p)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import Store  # noqa: E402
from forgesched import SchedError, TRUST_STATEMENT  # noqa: E402
from forgesched import config as CF  # noqa: E402
from forgesched import gateway as GW  # noqa: E402
from forgesched import request as R  # noqa: E402
from wellforge_harness.fake import FakeExecutionAdapter  # noqa: E402

C = T.Checker("forgesched-gateway")
# short: a Unix socket path is at most 104 bytes on macOS
ROOT = os.path.realpath(tempfile.mkdtemp(prefix="fsg-"))
os.chmod(ROOT, 0o700)
ME = os.geteuid()
def _sticky_ancestor(path):
    """Linux CI's temp root is under /tmp (mode 1777): the owner-only checks then need allow_sticky, as the
    forgeworker suites pass it. On macOS the per-user temp dir has no sticky ancestor and this is False."""
    import stat as _st
    d = path
    while True:
        if os.stat(d).st_mode & _st.S_ISVTX:
            return True
        parent = os.path.dirname(d)
        if parent == d:
            return False
        d = parent


STICKY = _sticky_ancestor(ROOT)
STICKY_FLAG = ["--allow-sticky"] if STICKY else []
GITENV = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
              GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd] + list(args), check=True, capture_output=True, text=True,
                          env=GITENV).stdout.strip()


REPO = os.path.join(ROOT, "repo")
os.makedirs(os.path.join(REPO, "specs", "0001-demo"))
git(REPO, "init", "-q", "-b", "main")
git(REPO, "config", "user.email", "t@t")
git(REPO, "config", "user.name", "T")
with open(os.path.join(REPO, "specs", "0001-demo", "spec.md"), "w") as f:
    f.write("---\nid: 1\nrisk: low\nrigor: production\nfootprint:\n  - src/demo/**\n---\n\n# Demo\n\n## Goal\n\n"
            "Do one thing.\n\n- AC-1: it does\n")
git(REPO, "add", "-A")
git(REPO, "commit", "-q", "-m", "init")
BASE = git(REPO, "rev-parse", "HEAD")


def write_private(path, obj):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, json.dumps(obj).encode())
    os.close(fd)


def make_state(name, operators):
    st = os.path.join(ROOT, name)
    os.makedirs(st, 0o700)
    os.chmod(st, 0o700)
    write_private(os.path.join(st, "runner.json"), {"schema": CF.SCHEMA, "adapters": {"fake": {"import_dir": os.path.join(REPO_ROOT, "adapters", "runtime"), "module": "wellforge_harness.fake.exec_adapter", "class": "FakeExecutionAdapter", "settings": {"python": sys.executable}}},
                                                    "verification": ["native-gate"]})
    write_private(os.path.join(st, "operators.json"), {"operators": operators})
    subprocess.run(["git", "init", "-q", "--bare", os.path.join(st, "repo.git")], check=True, env=GITENV)
    return st


class Recorder:
    def __init__(self):
        self.cancels, self.reconciles, self.wakes = [], [], 0

    def cancel(self, run_id):
        self.cancels.append(run_id)

    def reconcile(self, run_id):
        self.reconciles.append(run_id)

    def wake(self):
        self.wakes += 1


GATEWAYS = []


def start(st):
    cfg = CF.load(st, allow_sticky=STICKY)
    rec = Recorder()
    gw = GW.Gateway(cfg, lambda: Store.open(os.path.join(st, "repo.git")),
                    {"fake": FakeExecutionAdapter(python=sys.executable)},
                    spec_reader=R.git_blob_reader(os.path.join(REPO, ".git")),
                    on_cancel=rec.cancel, on_reconcile=rec.reconcile, wake=rec.wake,
                    node_profile="trusted_development").start()
    GATEWAYS.append(gw)
    return gw, rec


def call(gw, command, args=None):
    return GW.call(gw.socket_path, command, args)


def refusals(st):
    c = sqlite3.connect(os.path.join(st, "repo.git", "wellforge", "run-state", "runstate.sqlite3"), timeout=10)
    try:
        return [json.loads(d) for (d,) in c.execute("SELECT data FROM node_journal WHERE kind='refusal' ORDER BY rowid")]
    finally:
        c.close()


def refused(desc, st, code, fn):
    n = len(refusals(st))
    rep = fn()
    C.check("%s: refused %s" % (desc, code), (rep.get("ok"), rep.get("error")), (False, code))
    C.check("%s: journaled" % desc, (rep.get("journaled"), len(refusals(st)) - n), (True, 1))
    return rep


def raw_exchange(gw, payload, *, close_write=False, timeout=15):
    """Send raw bytes, return the reply frame (or None when the gateway closed without one)."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(gw.socket_path)
    try:
        if payload:
            s.sendall(payload)
        if close_write:
            s.shutdown(socket.SHUT_WR)
        try:
            return GW.read_frame(s, deadline_s=timeout, max_frame=1 << 24)
        except SchedError:
            return None
    finally:
        s.close()


def req(**over):
    r = {"schema": R.SCHEMA, "request_id": "gw-%d" % time.monotonic_ns(), "repo": REPO, "base": BASE,
         "feature": "specs/0001-demo", "objective": "do one thing", "acceptance": ["AC-1"], "profile": "full",
         "rigor": "production", "declared_risk": "low", "harness": {"adapter": "fake"},
         "scope": {"paths": ["src/demo/**"]}, "envelope": {"backend": "host", "network_policy": "unrestricted"}}
    r.update(over)
    return r


try:
    # ══ 1. the real peer uid on this machine ═══════════════════════════════════════════════════
    print("# 1. peer uid")
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    uid, method = GW.peer_uid(a)
    C.check("socketpair: the kernel's peer uid is this euid", uid, ME)
    C.check("the method is the platform's", method, "LOCAL_PEERCRED" if sys.platform == "darwin" else "SO_PEERCRED")
    if sys.platform == "darwin":
        C.check("macOS: struct xucred parsed (cr_version 0, cr_uid)", GW._darwin_xucred(a), ME)
        C.check("macOS: the getpeereid fallback agrees", GW._getpeereid(a), ME)
    a.close()
    b.close()
    e = None
    try:
        GW.peer_uid(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM), platform="sunos5")
    except SchedError as ex:
        e = ex.code
    C.check("a platform with no peer-credential call refuses (peer_unknown)", e, "peer_unknown")
    lone = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        GW.peer_uid(lone)
        e = None
    except SchedError as ex:
        e = ex.code
    lone.close()
    C.check("an unconnected socket has no readable peer: refused", e, "peer_unknown")

    # What Linux answers on a socket with no peer is not an error: SO_PEERCRED returns pid 0 and uid/gid (uid_t)-1. The
    # platform-neutral half of that case runs on every host with a fake socket that returns the kernel's bytes.
    class _Cred:
        def __init__(self, pid, uid, gid):
            self.raw = struct.pack("=iII", pid, uid, gid)

        def getsockopt(self, *_a):
            return self.raw

    _had = hasattr(socket, "SO_PEERCRED")
    if not _had:
        socket.SO_PEERCRED = 17                                  # Linux's value; macOS has no such constant
    for label, cred in (("pid 0 and uid -1 (a never-connected socket)", (0, 0xFFFFFFFF, 0xFFFFFFFF)),
                        ("a real uid but pid 0 (no pid is not a credential)", (0, ME, 20)),
                        ("a real pid but uid -1", (4242, 0xFFFFFFFF, 20))):
        try:
            GW.peer_uid(_Cred(*cred), platform="linux")
            e = None
        except SchedError as ex:
            e = ex.code
        C.check("linux kernel credentials %s: refused" % label, e, "peer_unknown")
    C.check("linux kernel credentials of a real peer are accepted", GW.peer_uid(_Cred(4242, ME, 20), platform="linux"),
            (ME, "SO_PEERCRED"))
    if not _had:
        del socket.SO_PEERCRED

    STATE = make_state("a", [{"uid": ME, "roles": ["operator", "approver"]}])
    GA, REC = start(STATE)
    C.check("the socket is 0600 and the dir 0700", (T.mode(GA.socket_path), T.mode(STATE)), (0o600, 0o700))
    rep = call(GA, "ping")
    C.check("ping over the real socket: the peer uid is this euid", (rep.get("ok"), rep.get("uid")), (True, ME))
    C.check("... read by the platform's call", GA.last_peer_method,
            "LOCAL_PEERCRED" if sys.platform == "darwin" else "SO_PEERCRED")
    C.check("... and the reply states the trust boundary", rep.get("trust"), TRUST_STATEMENT)

    # ══ 2. identity: unknown uid, role, forged body uid ════════════════════════════════════════
    print("# 2. identity")
    ST_NONE = make_state("n", [{"uid": 60001, "roles": ["operator", "approver"]}])
    GN, _ = start(ST_NONE)
    refused("an operators.json without this uid: ping", ST_NONE, "caller_unknown", lambda: call(GN, "ping"))
    refused("... and submit", ST_NONE, "caller_unknown", lambda: call(GN, "submit", req()))
    refused("... and an unknown command is still caller_unknown first", ST_NONE, "caller_unknown",
            lambda: call(GN, "exec", {"argv": ["/bin/sh"]}))
    # L4: an unlisted uid is refused BEFORE its frame is read: nothing it sends is parsed, and it cannot hold the
    # gateway for the 5 s read deadline
    n = len(refusals(ST_NONE))
    t0 = time.monotonic()
    rep = raw_exchange(GN, b"", timeout=20)
    C.check("an unlisted uid that sends nothing: caller_unknown at once, not read_timeout",
            ((rep or {}).get("error"), time.monotonic() - t0 < 3), ("caller_unknown", True))
    rep = raw_exchange(GN, struct.pack(">I", GW.MAX_FRAME + 1))
    C.check("an unlisted uid with an oversize header: caller_unknown, not frame_too_large", (rep or {}).get("error"), "caller_unknown")
    rep = raw_exchange(GN, struct.pack(">I", 5) + b"nojso")
    C.check("an unlisted uid with a body that is not JSON: caller_unknown, not frame_invalid", (rep or {}).get("error"), "caller_unknown")
    C.check("... each refusal is journaled once, with the kernel's uid and no command parsed",
            [(r["code"], r["caller_uid"], r["command"]) for r in refusals(ST_NONE)[n:]],
            [("caller_unknown", ME, "?")] * 3)
    ST_APPR = make_state("p", [{"uid": ME, "roles": ["approver"]}, {"uid": 60001, "roles": ["operator"]}])
    GP, RECP = start(ST_APPR)
    refused("an approver-only uid cannot submit", ST_APPR, "role_refused", lambda: call(GP, "submit", req()))
    refused("... or cancel", ST_APPR, "role_refused", lambda: call(GP, "cancel", {"run_id": "x"}))
    rep = refused("a body claiming the operator uid 60001 is ignored", ST_APPR, "role_refused",
                  lambda: call(GP, "submit", dict(req(), uid=60001, user="op", caller=60001)))
    C.check("... the refusal names the kernel's uid", rep["detail"].get("uid"), ME)
    rep = GW.call(GP.socket_path, "cancel", {"run_id": "x", "uid": 60001})
    C.check("a forged uid in cancel args is ignored too", (rep.get("error"), rep["detail"].get("uid")), ("role_refused", ME))
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(GA.socket_path)
    s.sendall(GW.encode_frame({"command": "ping", "args": {}, "uid": 0, "caller": "root"}))
    rep = GW.read_frame(s)
    s.close()
    C.check("a top-level uid in the frame is ignored: the reply is the kernel's uid", rep.get("uid"), ME)
    C.check("an approver-only uid may still ping", call(GP, "ping").get("roles"), ["approver"])

    # ══ 3. framing ═════════════════════════════════════════════════════════════════════════════
    print("# 3. framing")
    n = len(refusals(STATE))
    rep = raw_exchange(GA, struct.pack(">I", GW.MAX_FRAME + 1))
    C.check("a frame header over 256 KiB: frame_too_large, before the body is read",
            (rep or {}).get("error"), "frame_too_large")
    rep = raw_exchange(GA, struct.pack(">I", GW.MAX_FRAME + 10) + b"x" * 1024)
    C.check("... with bytes following: the same", (rep or {}).get("error"), "frame_too_large")
    rep = raw_exchange(GA, struct.pack(">I", 5) + b"nojso")
    C.check("not JSON: frame_invalid", (rep or {}).get("error"), "frame_invalid")
    rep = raw_exchange(GA, struct.pack(">I", 4) + b"[1] ")
    C.check("a JSON array: frame_invalid", (rep or {}).get("error"), "frame_invalid")
    rep = raw_exchange(GA, struct.pack(">I", 100) + b"{}", close_write=True)
    C.check("a frame cut short: frame_invalid", (rep or {}).get("error"), "frame_invalid")
    C.check("every framing refusal is journaled", len(refusals(STATE)) - n, 5)
    body = json.dumps({"command": "ping", "args": {"pad": "x" * (GW.MAX_FRAME - 100)}}).encode()
    rep = raw_exchange(GA, struct.pack(">I", len(body)) + body)
    C.check("a frame just under the cap is read (and ping's unknown field refused)",
            (rep or {}).get("error"), "request_invalid")
    t0 = time.monotonic()
    rep = raw_exchange(GA, struct.pack(">I", 50) + b'{"comm', timeout=20)
    took = time.monotonic() - t0
    C.check("a slow client: read_timeout", (rep or {}).get("error"), "read_timeout")
    C.check("... after the 5 s read deadline (not before, not much after)", 4.5 <= took < 9, True)
    t0 = time.monotonic()
    rep = raw_exchange(GA, b"", timeout=20)
    C.check("a client that sends nothing: read_timeout too", ((rep or {}).get("error"), time.monotonic() - t0 < 9),
            ("read_timeout", True))
    C.check("the gateway still serves afterwards", call(GA, "ping").get("ok"), True)

    # ══ 4. the closed command set ══════════════════════════════════════════════════════════════
    print("# 4. commands")
    for cmd in ("exec", "shell", "run", "update", "approve_all", "submit;rm"):
        refused("command %r" % cmd, STATE, "command_unknown", lambda cmd=cmd: call(GA, cmd, {"argv": ["/bin/sh", "-c", "id"]}))
    refused("a frame with no command", STATE, "frame_invalid",
            lambda: raw_exchange(GA, GW.encode_frame({"args": {}})))
    refused("cancel with a scope change", STATE, "scope_change_refused",
            lambda: call(GA, "cancel", {"run_id": "x", "scope": {"paths": ["**"]}}))
    refused("status with a profile change", STATE, "scope_change_refused",
            lambda: call(GA, "status", {"run_id": "x", "profile": "native"}))
    refused("status of an unknown run", STATE, "not_found", lambda: call(GA, "status", {"run_id": "nope"}))

    # ══ 5. same uid: the stated trust assumption ═══════════════════════════════════════════════
    print("# 5. same-uid trust")
    # TRUST ASSUMPTION (plan §5, spec "Same-UID assumption"): the gateway authenticates the caller's UID, not the
    # process. Any process running as an operator uid - this test, a host-backend worker, the harness it runs - can
    # connect and is authorized by that uid's roles alone. This case pins that limitation; it is NOT a claim that
    # workers are excluded. Protected separation requires WF-008B.
    rep = call(GA, "submit", req())
    C.check("a same-uid client (this test process) is accepted and authorized by its role alone", rep.get("ok"), True)
    RUN = rep["run_id"]
    C.check("the gateway's own statement says so", ("every process running as an operator uid" in TRUST_STATEMENT,
                                                     "WF-008B" in TRUST_STATEMENT), (True, True))

    # ══ 6. the commands through the socket ═════════════════════════════════════════════════════
    print("# 6. flow")
    st = call(GA, "status", {"run_id": RUN})
    C.check("status: the run, its head and its tasks", (st.get("ok"), st.get("state"), st.get("head"), len(st["tasks"])),
            (True, "open", BASE, 15))
    C.check("list: the run", [r["run_id"] for r in call(GA, "list")["runs"]], [RUN])
    again = call(GA, "submit", json.loads(json.dumps(req(request_id=rep["request_id"]))))
    C.check("a replayed submit through the socket returns the original reply", again, rep)
    # no approval row at submit (neither gate is preauthorized): the scheduler opens each when its gate becomes
    # reachable, at the head of that moment. Here the store call it makes opens both at the head (base), with no
    # task run, and `status` is where the operator reads the binding back.
    with Store.open(os.path.join(STATE, "repo.git")) as s:
        v0 = s.run_view(RUN)
        for ref in ("spec-approval", "plan-approval"):
            s.open_approval(request_id="open-" + ref, run_id=RUN, task_id=rep["tasks"][ref]["task_id"],
                            request_sha256=rep["request_sha256"], gate=ref,
                            scope_sha256=R.scope_digest(v0["request"]["request"]), revision=v0["head"]["head_sha"])
    st_ap = {t["ref"]: t["approval"] for t in call(GA, "status", {"run_id": RUN})["tasks"] if t["approval"]}
    C.check("status shows each pending approval's binding (request digest, scope digest, revision)",
            sorted((r, a["state"], a["revision"]) for r, a in st_ap.items()),
            [("plan-approval", "pending", BASE), ("spec-approval", "pending", BASE)])
    appr = dict(st_ap["spec-approval"], task_id=rep["tasks"]["spec-approval"]["task_id"])
    binding = {"run_id": RUN, "task_id": appr["task_id"], "request_sha256": appr["request_sha256"], "gate": appr["gate"],
               "scope_sha256": appr["scope_sha256"], "revision": appr["revision"], "request_id": "ap-1"}
    refused("approve with a mismatched scope digest", STATE, "approval_mismatch",
            lambda: call(GA, "approve", dict(binding, scope_sha256="0" * 64, request_id="ap-0")))
    ok = call(GA, "approve", binding)
    C.check("approve with the full binding", (ok.get("ok"), ok.get("state")), (True, "granted"))
    refused("reject after the grant", STATE, "approval_conflict",
            lambda: call(GA, "reject", dict(binding, request_id="ap-2")))
    pa = dict(st_ap["plan-approval"], task_id=rep["tasks"]["plan-approval"]["task_id"])
    rj = call(GA, "reject", {"run_id": RUN, "task_id": pa["task_id"], "request_sha256": pa["request_sha256"],
                             "gate": pa["gate"], "scope_sha256": pa["scope_sha256"], "revision": pa["revision"],
                             "request_id": "rj-1"})
    C.check("reject with the full binding", (rj.get("ok"), rj.get("state")), (True, "rejected"))
    cn = call(GA, "cancel", {"run_id": RUN, "request_id": "c-1"})
    C.check("cancel records the intent only", (cn.get("ok"), cn.get("state")), (True, "cancel_requested"))
    C.check("... and calls the scheduler's callbacks (no worker action here)", (REC.cancels, REC.wakes >= 1), ([RUN], True))
    with Store.open(os.path.join(STATE, "repo.git")) as s:
        v = s.run_view(RUN)
    C.check("... the run itself is unchanged (still open, no task cancelled)",
            (v["state"], sorted({t["state"] for t in v["tasks"]})), ("open", ["pending"]))
    rc = call(GA, "reconcile", {"run_id": RUN, "request_id": "r-1"})
    C.check("reconcile records the intent and wakes the scheduler", (rc.get("ok"), REC.reconciles), (True, [RUN]))
    C.check("reconcile without a run", call(GA, "reconcile", {"request_id": "r-2"}).get("ok"), True)
    refused("cancel of an unknown run", STATE, "not_found", lambda: call(GA, "cancel", {"run_id": "nope", "request_id": "c-2"}))
    refused("cancel with no run", STATE, "request_invalid", lambda: call(GA, "cancel", {}))
    # L4: request_id is validated (the request's own pattern) for cancel and reconcile too: it is a journal key
    for bad_rid in ("has space", "new\nline", "ok\n", "x" * 129, "../etc", "-lead", "", 7, ["a"]):
        for cmd in ("cancel", "reconcile"):
            n_cb = (len(REC.cancels), len(REC.reconciles))
            refused("%s with request_id %r" % (cmd, bad_rid), STATE, "request_invalid",
                    lambda c=cmd, b=bad_rid: call(GA, c, {"run_id": RUN, "request_id": b}))
            C.check("... and nothing was recorded or woken", (len(REC.cancels), len(REC.reconciles)), n_cb)
    C.check("a well-formed request_id still works", call(GA, "cancel", {"run_id": RUN, "request_id": "c.1:ok_2-x"}).get("ok"), True)

    # ══ 7. the socket's place: wrong modes are refused ═════════════════════════════════════════
    print("# 7. modes")
    os.chmod(GA.socket_path, 0o660)
    refused("a socket that became 0660: the connection is refused", STATE, "gateway_unsafe", lambda: call(GA, "ping"))
    os.chmod(GA.socket_path, 0o600)
    C.check("restored to 0600: served again", call(GA, "ping").get("ok"), True)
    os.chmod(STATE, 0o750)
    rep = call(GA, "ping")
    os.chmod(STATE, 0o700)
    C.check("a state dir that became 0750: refused", rep.get("error"), "gateway_unsafe")
    os.chmod(STATE, 0o711)
    rep = call(GA, "ping")
    os.chmod(STATE, 0o700)
    C.check("a state dir that became 0711: refused", rep.get("error"), "gateway_unsafe")
    C.check("restored: served again", call(GA, "ping").get("ok"), True)
    loose = os.path.join(ROOT, "l")
    os.makedirs(loose, 0o755)
    os.chmod(loose, 0o755)
    try:
        GW.bind_socket(loose, os.path.join(loose, "sched.sock"), allow_sticky=STICKY)
        e = None
    except SchedError as ex:
        e = ex.code
    C.check("binding in a 0755 state dir is refused", (e, os.path.exists(os.path.join(loose, "sched.sock"))),
            ("gateway_unsafe", False))
    occ = os.path.join(ROOT, "o")
    os.makedirs(occ, 0o700)
    with open(os.path.join(occ, "sched.sock"), "w") as f:
        f.write("not a socket")
    try:
        GW.bind_socket(occ, os.path.join(occ, "sched.sock"), allow_sticky=STICKY)
        e = None
    except SchedError as ex:
        e = ex.code
    C.check("a regular file at the socket name is not replaced", (e, open(os.path.join(occ, "sched.sock")).read()),
            ("gateway_unsafe", "not a socket"))
    stale = os.path.join(ROOT, "s")
    os.makedirs(stale, 0o700)
    s1, _ = GW.bind_socket(stale, os.path.join(stale, "sched.sock"), allow_sticky=STICKY)
    s1.close()
    s2, _ = GW.bind_socket(stale, os.path.join(stale, "sched.sock"), allow_sticky=STICKY)
    C.check("a stale socket of ours is replaced", T.mode(os.path.join(stale, "sched.sock")), 0o600)
    s2.close()
    with tempfile.TemporaryDirectory(dir=ROOT) as other:
        os.chmod(other, 0o700)
        moved = os.path.join(other, "x.sock")
        sx, _ = GW.bind_socket(other, moved, allow_sticky=STICKY)
        real_now = os.path.join(STATE, "old.sock")
        os.rename(GA.socket_path, real_now)        # the gateway's socket moved away ...
        os.rename(moved, GA.socket_path)           # ... and another socket put at its name
        rep = GW.call(real_now, "ping", timeout=10)
        C.check("a socket replaced under the gateway: the gateway refuses to serve (replaced)",
                (rep.get("error"), rep["detail"].get("reason")), ("gateway_unsafe", "replaced"))
        os.rename(GA.socket_path, moved)
        os.rename(real_now, GA.socket_path)
        sx.close()
    C.check("the original socket back: served", call(GA, "ping").get("ok"), True)

    # ══ 8. the CLI client ══════════════════════════════════════════════════════════════════════
    print("# 8. cli")
    cli = os.path.join(SCRIPTS, "forge-sched.py")
    r = subprocess.run([sys.executable, cli, "ping", "--state", STATE] + STICKY_FLAG, capture_output=True, text=True, timeout=60)
    C.check("forge-sched.py ping: one frame, the JSON reply, exit 0", (r.returncode, json.loads(r.stdout).get("uid")), (0, ME))
    r = subprocess.run([sys.executable, cli, "status", "--state", STATE, "nope"] + STICKY_FLAG, capture_output=True, text=True, timeout=60)
    C.check("forge-sched.py status of an unknown run: exit 1, not_found", (r.returncode, json.loads(r.stdout).get("error")),
            (1, "not_found"))
    fn = os.path.join(ROOT, "req.json")
    with open(fn, "w") as f:
        json.dump(req(), f)
    r = subprocess.run([sys.executable, cli, "submit", "--state", STATE, fn] + STICKY_FLAG, capture_output=True, text=True, timeout=60)
    C.check("forge-sched.py submit <file>", (r.returncode, json.loads(r.stdout).get("ok")), (0, True))
    r = subprocess.run([sys.executable, cli, "doctor", "--state", STATE] + STICKY_FLAG, capture_output=True, text=True, timeout=60)
    d = json.loads(r.stdout)
    C.check("doctor prints the explicit same-UID trust statement", d.get("trust"), TRUST_STATEMENT)
    C.check("doctor checks the state dir and the socket",
            [c["ok"] for c in d["checks"] if c["check"].startswith(("state dir", "gateway socket"))], [True, True])
    C.check("doctor reports adapter readiness: the configured fake adapter is not wired into serve yet",
            (d["readiness"].get("fake", {}).get("ready"), d["readiness"].get("fake", {}).get("code")),
            (False, "harness_unavailable"))
    C.check("doctor: no node record, so the runner session check fails (and doctor exits 1)",
            ([c["ok"] for c in d["checks"] if c["check"].startswith("runner session")], r.returncode), ([False], 1))
    r = subprocess.run([sys.executable, cli, "ping", "--state", os.path.join(ROOT, "nowhere")] + STICKY_FLAG, capture_output=True,
                       text=True, timeout=60)
    C.check("no gateway: gateway_unavailable, exit 1", (r.returncode, json.loads(r.stdout).get("error")),
            (1, "gateway_unavailable"))
    C.check("every refusal in this suite is in the node journal with its code",
            all(isinstance(x.get("code"), str) for x in refusals(STATE)), True)
finally:
    for g in GATEWAYS:
        g.stop()
    shutil.rmtree(ROOT, ignore_errors=True)
C.done()
