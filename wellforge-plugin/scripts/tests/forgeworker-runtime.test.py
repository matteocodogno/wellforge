#!/usr/bin/env python3
"""forgeworker runtime (WF-008 T6): plan §7.7 (retirement, administrative cleanup), §8.9 (node, runtime and
daemon continuity), §5.4 (closed error set), §12 ACs 15.2 / 15.3 / 7.6, §14 (Retirement, I10 rows).

Deterministic by construction: clocks are injected (a lock wait advances a fake clock), the Docker daemon
is the T4 fake (restart graceful / kill, replaced daemon, removed sentinel, a second socket, a cloned data
root), the data-root evidence is an injected reader. No test sleeps.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-runtime.test.py
(the store-bound section needs SQLite >= 3.51.3; CI sets WF_REQUIRE_STORE=1 to make it mandatory)
"""
import copy
import json
import os
import re
import sys
import tempfile
import threading
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
import fakedocker as FD  # noqa: E402

from forgeworker import dockerapi as D  # noqa: E402
from forgeworker import fence as F  # noqa: E402
from forgeworker import fs  # noqa: E402
from forgeworker import runtime as R  # noqa: E402
from forgeworker.clock import FakeClock  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-runtime")
_wd = threading.Timer(900, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

ROOT = T.make_tmp()
SOCKDIR = os.path.realpath(tempfile.mkdtemp(prefix="fr", dir="/tmp"))   # short: sun_path limit
os.chmod(SOCKDIR, 0o700)
_n = [0]
FAKES = []


def uniq(prefix="x"):
    _n[0] += 1
    return "%s%d" % (prefix, _n[0])


def case(name):
    def deco(fn):
        print("# %s" % name)
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            C.failed += 1
            print("  FAIL: %s raised %s: %s" % (name, type(e).__name__, e))
            if os.environ.get("WF_TRACE"):
                traceback.print_exc()
        return fn
    return deco


def new_fake(path=None, **kw):
    f = FD.FakeDocker(path or os.path.join(SOCKDIR, uniq("s")), **kw)
    f.start()
    FAKES.append(f)
    return f


def mutating(fake):
    return [r for r in fake.seen() if r["method"] in ("POST", "PUT", "DELETE")]


def code_of(fn):
    try:
        fn()
    except WorkerError as e:
        return e.code
    except Exception as e:  # noqa: BLE001
        return "%s: %s" % (type(e).__name__, e)
    return None


def refusal(fn):
    """(code, detail.reason) of the WorkerError fn raises, else (None, None)."""
    try:
        fn()
    except WorkerError as e:
        return e.code, e.detail.get("reason")
    except Exception as e:  # noqa: BLE001
        return "%s: %s" % (type(e).__name__, e), None
    return None, None


class W:
    """One registered runtime on one fake daemon, with an injected clock, wall time and data-root evidence."""

    def __init__(self, rid=None, fake=None, register=True, **kw):
        self.state = os.path.join(ROOT, uniq("state"))
        os.makedirs(self.state, mode=0o700)
        self.rid = rid or uniq("rt-")
        self.fake = fake or new_fake(daemon_id=uniq("daemon-"))
        self.image = self.fake.add_image()
        self.clock = FakeClock()
        self.dr = ["dr-1"]
        self.t = [1_800_000_000.0]
        self.kw = dict(clock=self.clock, sleeper=lambda s: self.clock.advance(1.0), wall=self._wall,
                       allow_sticky=True, data_root_reader=lambda: self.dr[0], trusted_peers=T.trusted_peers())
        self.rt = None
        if register:
            self.rt = R.Runtime.register(self.state, self.rid, self.fake.path, canary_image=self.image,
                                         authorized_by="admin", **dict(self.kw, **kw))

    def _wall(self):
        self.t[0] += 1.0
        return self.t[0]

    def open(self, **kw):
        return R.Runtime.open(self.state, self.rid, **dict(self.kw, **kw))

    def client(self):
        c = T.docker_client(self.fake.path, clock=self.clock)
        c.negotiate()
        return c

    @property
    def dir(self):
        return os.path.join(self.state, "runtimes", self.rid)

    def journal(self):
        with open(os.path.join(self.dir, "rt.journal"), "rb") as f:
            return F.parse_journal(f.read())

    def record(self):
        with open(os.path.join(self.dir, "runtime.json"), "rb") as f:
            return json.loads(f.read())


def evs(journal, ev):
    return [e for e in journal if e.get("ev") == ev]


def obs(processes=(), state=None, decommission=None):
    return R.Observers(processes=lambda: list(processes), persistent_state=lambda: state,
                       decommission=lambda: decommission)


def retire_now(w, stores=(), **kw):
    """Retire through the class that never consults the endpoint (the daemon may still answer)."""
    return w.rt.retire(authorized_by="admin", evidence_class="state_destroyed_observed", evidence_ref="t",
                       confirm_runtime=w.rid, stores=stores, observers=obs(), **kw)


# ═══ A. registration (plan §8.9 identity record; §6 volumes.create / containers.create) ═══════════════
@case("A1 register records daemon ID, endpoint, sentinel volume, data-root evidence and a running canary")
def _():
    w = W()
    rec = w.record()
    C.check("state active", rec["state"], "active")
    C.check("daemon id from /info", rec["daemon_id"], w.fake.daemon_id)
    C.check("endpoint recorded as unix://<socket>", rec["endpoint"], "unix://" + w.fake.path)
    C.check("data-root evidence recorded", rec["data_root"], "dr-1")
    s = rec["sentinel"]
    vol = w.fake.volumes.get(s["name"])
    C.true("the sentinel volume exists on the daemon", vol is not None)
    C.check("sentinel labels carry role, runtime and nonce",
            {k: vol["Labels"].get(k) for k in ("wf.role", "wf.runtime", "wf.nonce")} if vol else None,
            {"wf.role": "sentinel", "wf.runtime": w.rid, "wf.nonce": s["nonce"]})
    C.check("sentinel CreatedAt recorded from the daemon", s["created_at"], vol["CreatedAt"] if vol else None)
    C.check("the nonce is 32 hex characters", len(s["nonce"]), 32)
    cid = rec["canary"]["id"]
    c = w.fake.containers.get(cid)
    C.true("the canary exists and runs", c is not None and c["State"]["Running"])
    cfg = c["Config"] if c else {}
    C.check("canary: sleep, no restart policy, labels", (cfg.get("Cmd"), (c["HostConfig"].get("RestartPolicy") or {}).get("Name"),
                                                         cfg.get("Labels", {}).get("wf.role"), cfg.get("Labels", {}).get("wf.runtime")),
            (["sleep", "1000000"], "no", "canary", w.rid))
    C.check("the runtime's epoch is the canary id", w.rt.current_epoch(w.client()), cid)
    C.check("identity accessors", (w.rt.runtime_id, w.rt.daemon_id, w.rt.endpoint),
            (w.rid, w.fake.daemon_id, "unix://" + w.fake.path))
    C.check("files: dir 0700, record/lock/journal 0600",
            sorted(T.mode(os.path.join(w.dir, n)) for n in ("runtime.json", "rt.lock", "rt.journal")) + [T.mode(w.dir)],
            [0o600, 0o600, 0o600, 0o700])
    C.check("a node.lock exists in the state dir", os.path.exists(os.path.join(w.state, "node.lock")), True)


@case("A1b registration binds the endpoint (plan §19 A1): resolved real path, trusted-peer allowlist and the observed peer are recorded")
def _():
    w = W()
    rec = w.record()
    C.check("the explicit allowlist is recorded", rec["peers"], [{"uid": os.geteuid(), "exe": None}])
    obs_ = rec["observed_peer"]
    C.check("the peer the kernel named at registration is recorded (uid, this pid, exe)",
            (obs_["uid"], obs_["pid"], obs_["exe"]), (os.geteuid(), os.getpid(), R.procid.exe_path(os.getpid())))
    C.check("the endpoint is the RESOLVED socket path", rec["endpoint"], "unix://" + os.path.realpath(w.fake.path))
    C.check("the journal's registering/registered lines name the endpoint and the peer",
            [(e["endpoint"], e.get("peer", {}).get("uid")) for e in evs(w.journal(), "registered")],
            [(rec["endpoint"], os.geteuid())])
    # a path that is a symlink (Docker Desktop /var/run/docker.sock; macOS /var -> /private/var) is resolved ONCE, here
    fake = new_fake(daemon_id=uniq("daemon-"))
    img = fake.add_image()
    linkdir = os.path.join(ROOT, uniq("ln"))
    os.makedirs(linkdir, 0o700)
    link = os.path.join(linkdir, "docker.sock")
    os.symlink(fake.path, link)
    st = os.path.join(ROOT, uniq("state"))
    os.makedirs(st, 0o700)
    kw = dict(W().kw)
    rt = R.Runtime.register(st, "rt-link", link, canary_image=img, authorized_by="admin", **kw)
    r2 = rt.record
    C.check("registered through a link: the endpoint is the real path, the requested path is kept for the record",
            (r2["endpoint"], r2["requested_socket"]), ("unix://" + os.path.realpath(fake.path), link))
    C.check("  and later connections never follow the link (the client socket path is the real one)",
            rt.client().socket_path, os.path.realpath(fake.path))
    rt.close()


@case("A1c registration refuses an endpoint it cannot verify: no allowlist, a peer outside it, an unreadable credential; nothing is mutated")
def _():
    fake = new_fake(daemon_id=uniq("daemon-"))
    img = fake.add_image()
    base = dict(W().kw)

    def go(**over):
        st = os.path.join(ROOT, uniq("state"))
        os.makedirs(st, 0o700)
        kw = dict(base, **over)
        return refusal(lambda: R.Runtime.register(st, uniq("rt-"), fake.path, canary_image=img, authorized_by="admin", **kw))
    kw_no = {k: v for k, v in base.items() if k != "trusted_peers"}
    st = os.path.join(ROOT, uniq("state"))
    os.makedirs(st, 0o700)
    C.check("no allowlist: unverifiable (the verification is never skipped)",
            refusal(lambda: R.Runtime.register(st, "rt-na", fake.path, canary_image=img, authorized_by="admin", **kw_no)),
            ("unverifiable", "no_trusted_peers"))
    C.check("an empty allowlist: unverifiable", go(trusted_peers=[]), ("unverifiable", "no_trusted_peers"))
    C.check("a peer outside the allowlist: backend_unavailable (peer_uid_not_allowed), nothing mutated",
            go(trusted_peers=[{"uid": os.geteuid() + 1}]), ("backend_unavailable", "ping_failed"))
    C.check("  the daemon saw no mutating request", len(mutating(fake)), 0)
    C.check("an allowlist entry with the wrong executable: refused",
            go(trusted_peers=[{"uid": os.geteuid(), "exe": "/nonexistent/dockerd"}]), ("backend_unavailable", "ping_failed"))
    C.check("a malformed allowlist entry: a ValueError, not a skip",
            go(trusted_peers=[{"uid": "root"}])[0].startswith("ValueError"), True)
    C.check("  none of them left a daemon mutation", len(mutating(fake)), 0)


@case("A1g (plan 19.2) the trusted group is recorded with the allowlist, rebuilt into the ledger's policy, and part of the endpoint identity")
def _():
    tg = {"gid": 4242, "uids": [0, os.geteuid()]}
    w = W(trusted_group=tg)                                   # an owner-only fake socket: the default path, the group only recorded
    C.check("the record carries the trusted group", w.rt.record["trusted_group"], tg)
    C.check("the ledger's policy rebuilds it", w.rt.endpoint_policy().group_record(), tg)
    w.rt.close()
    w2 = W()
    C.check("no trusted group: recorded as none", (w2.rt.record["trusted_group"], w2.rt.endpoint_policy().trusted_group), (None, None))
    C.check("a client without the recorded group is not the recorded endpoint",
            (lambda r: (r.state, r.reasons))(w.open().check_continuity(w.client())), ("unknown", ("endpoint_changed",)))
    w2.rt.close()


@case("A1d the ledger's clients are bound to the recorded endpoint: another policy, a changed chain, a swapped socket")
def _():
    w = W()
    C.check("a client with the recorded peers is continuous", w.rt.check_continuity(w.client()).state, "continuous")
    other = T.docker_client(w.fake.path, clock=w.clock, endpoint=T.peer_policy(peers=[R.dockerapi.TrustedPeer(uid=os.geteuid()),
                                                                                       R.dockerapi.TrustedPeer(uid=os.geteuid() + 1)]))
    other.negotiate()
    r = w.rt.check_continuity(other)
    C.check("a client built with a DIFFERENT allowlist than the one recorded is not the ledger's endpoint",
            (r.state, r.reasons), ("unknown", ("endpoint_changed",)))
    parent = os.path.dirname(w.fake.path)
    mode0 = os.stat(parent).st_mode & 0o7777
    n = len(w.fake.requests)
    os.chmod(parent, 0o777)
    try:
        r = w.rt.check_continuity()
    finally:
        os.chmod(parent, mode0)
    C.check("an ancestor of the socket became world-writable: the daemon is not reachable through this endpoint",
            (r.state, "daemon_unavailable" in r.reasons, len(w.fake.requests) - n), ("unknown", True, 0))


@case("A1e the ledger journal is bounded like the attempt journal: nothing new near the cap, the closing outcome still fits, nothing truncated (Low #10)")
def _():
    w = W()
    save = (R.MAX_JOURNAL, R.JOURNAL_RESERVE)
    path = os.path.join(w.dir, "rt.journal")
    R.MAX_JOURNAL, R.JOURNAL_RESERVE = os.path.getsize(path) + 4000, 1500
    try:
        soft = R.MAX_JOURNAL - R.JOURNAL_RESERVE
        with open(path, "ab", buffering=0) as j:
            rest = soft - os.path.getsize(path) - 10
            j.write(b'{"ev":"pad","x":"' + b"p" * (rest - len(b'{"ev":"pad","x":""}\n')) + b'"}\n')
        before = open(path, "rb").read()
        x = None
        try:
            w.rt._append({"ev": "retired", "runtime": w.rid, "note": "x" * 300})
        except WorkerError as e:
            x = e
        C.check("a new ledger event past the soft limit is refused: fs_unsafe_path / journal_full", (x and x.code, x and x.detail.get("reason")),
                ("fs_unsafe_path", "journal_full"))
        C.check("  the existing bytes are untouched", open(path, "rb").read(), before)
        # a may_execute refused by the cap leaves NO outcome owed: the hold only counts a request as sent once it is journaled
        info = R.dockerapi.RequestInfo("volumes.remove", "DELETE", "/volumes/x", "", True)
        n_out = len(evs(w.journal(), "outcome"))
        with w.rt._hold(["volumes.remove"], allow=("active",), purpose="test") as h:
            x2 = None
            try:
                w.rt._before_send(info)
            except WorkerError as e:
                x2 = e
            w.rt._on_outcome(info, "unknown", None)
        C.check("a refused may_execute: journal_full, the hold sent nothing, and no outcome line was written for it",
                (x2 and x2.detail.get("reason"), h.sent, len(evs(w.journal(), "outcome")) - n_out), ("journal_full", [], 0))
        w.rt._append({"ev": "outcome", "op": "x", "outcome": "ok"})
        C.check("the outcome that closes an open request still fits (up to the hard cap)", (evs(w.journal(), "outcome")[-1].get("op"), os.path.getsize(path) <= R.MAX_JOURNAL),
                ("x", True))
        C.check("the journal is whole", "corrupt" in [e.get("ev") for e in w.journal()], False)
    finally:
        R.MAX_JOURNAL, R.JOURNAL_RESERVE = save


@case("A1f a ledger record without a valid trusted-peer allowlist is refused (never read as 'any peer')")
def _():
    base = W().record()
    for label, peers in (("missing", "__missing__"), ("empty", []), ("not a list", {"uid": 1}), ("a bool uid", [{"uid": True, "exe": None}]),
                         ("a string uid", [{"uid": "501", "exe": None}]), ("no exe key", [{"uid": 1}]), ("a numeric exe", [{"uid": 1, "exe": 5}]),
                         ("an extra key", [{"uid": 1, "exe": None, "x": 1}])):
        w = W()
        rec = w.record()
        if peers == "__missing__":
            rec.pop("peers")
        else:
            rec["peers"] = peers
        with open(os.path.join(w.dir, "runtime.json"), "wb") as f_:
            f_.write(json.dumps(rec, sort_keys=True).encode())
        os.chmod(os.path.join(w.dir, "runtime.json"), 0o600)
        C.check("a record whose allowlist is %s is bad_record" % label, refusal(lambda: w.open()), ("fs_unsafe_path", "bad_record"))


@case("A2 every daemon mutation was journaled as may_execute (fsynced) before it was sent")
def _():
    w = W()
    j = w.journal()
    mut = mutating(w.fake)
    me = evs(j, "may_execute")
    C.check("one may_execute per mutating request", [e["op"] for e in me], [
        "volumes.create", "containers.create", "containers.start"])
    C.check("  as many as the daemon saw", (len(me), len(mut)), (3, 3))
    C.check("each names the runtime and daemon", {(e["runtime"], e["daemon"]) for e in me}, {(w.rid, w.fake.daemon_id)})
    first_me = [i for i, e in enumerate(j) if e["ev"] == "may_execute"]
    outcomes = [i for i, e in enumerate(j) if e["ev"] == "outcome"]
    C.check("each outcome follows its may_execute", all(o > m for m, o in zip(first_me, outcomes)) and len(outcomes) == 3, True)
    C.check("a registered event closes the sequence", [e["ev"] for e in j][-1], "registered")
    C.check("  with who authorized it", evs(j, "registered")[0].get("authorized_by"), "admin")


@case("A3 a squatted sentinel name (foreign labels) is ownership_mismatch; nothing else is created")
def _():
    fake = new_fake(daemon_id=uniq("daemon-"))
    img = fake.add_image()
    fake.seed_sentinel(name="wf-sentinel-" + "a" * 32, labels={"wf.role": "sentinel", "wf.nonce": "other"})
    st = os.path.join(ROOT, uniq("state"))
    os.makedirs(st, 0o700)
    code = code_of(lambda: R.Runtime.register(st, "rt-sq", fake.path, canary_image=img, authorized_by="admin",
                                              data_root_reader=lambda: "dr", token=lambda: "a" * 32,
                                              clock=FakeClock(), allow_sticky=True, trusted_peers=T.trusted_peers()))
    C.check("squatted sentinel", code, "ownership_mismatch")
    C.check("no container was created", len(fake.executed("POST", r"/containers/create")), 0)


@case("A3b a squatter that knows the nonce but made the volume with another driver is ownership_mismatch")
def _():
    fake = new_fake(daemon_id=uniq("daemon-"))
    img = fake.add_image()
    name = "wf-sentinel-" + "b" * 32
    fake.seed_sentinel(name=name, labels={"wf.role": "sentinel", "wf.runtime": "rt-sq2", "wf.nonce": "b" * 32})
    fake.volumes[name]["Driver"] = "nfs"
    st = os.path.join(ROOT, uniq("state"))
    os.makedirs(st, 0o700)
    code = code_of(lambda: R.Runtime.register(st, "rt-sq2", fake.path, canary_image=img, authorized_by="admin",
                                              data_root_reader=lambda: "dr", token=lambda: "b" * 32,
                                              clock=FakeClock(), allow_sticky=True, trusted_peers=T.trusted_peers()))
    C.check("foreign driver", (code, len(fake.executed("POST", r"/containers/create"))), ("ownership_mismatch", 0))


@case("A4 no data-root evidence (reader missing, None or failing) is unverifiable; nothing is mutated")
def _():
    for label, reader in (("none given", None), ("returns None", lambda: None), ("empty", lambda: ""),
                          ("raises", lambda: (_ for _ in ()).throw(OSError("no")))):
        fake = new_fake(daemon_id=uniq("daemon-"))
        img = fake.add_image()
        st = os.path.join(ROOT, uniq("state"))
        os.makedirs(st, 0o700)
        e = C.raises("data root %s" % label, "unverifiable", lambda: R.Runtime.register(
            st, "rt-d", fake.path, canary_image=img, authorized_by="admin", data_root_reader=reader,
            clock=FakeClock(), allow_sticky=True))
        C.check("  nothing mutated, and the reason names the evidence", (len(mutating(fake)), bool(e and e.detail.get("reason"))), (0, True))
        if label == "none given":
            C.check("  no reader at all", e.detail["reason"] if e else None, "no_data_root_reader")


@case("A5 a second runtime for a daemon ID already registered here is ownership_mismatch (a clone or a double registration)")
def _():
    w = W()
    st_before = len(mutating(w.fake))
    code = code_of(lambda: R.Runtime.register(w.state, "rt-twin", w.fake.path, canary_image=w.image,
                                              authorized_by="admin", **w.kw))
    C.check("same daemon id", code, "ownership_mismatch")
    C.check("nothing was mutated", len(mutating(w.fake)), st_before)
    C.check("no runtime dir for the twin", os.path.exists(os.path.join(w.state, "runtimes", "rt-twin")), False)
    C.check("the same runtime id again is refused too", code_of(lambda: R.Runtime.register(
        w.state, w.rid, w.fake.path, canary_image=w.image, authorized_by="admin", **w.kw)), "ownership_mismatch")


@case("A5b registration takes node.lock first: with it held elsewhere, a bounded wait, then timeout, nothing created")
def _():
    import fcntl
    w = W(register=False)
    open(os.path.join(w.state, "node.lock"), "w").close()
    os.chmod(os.path.join(w.state, "node.lock"), 0o600)
    fd = os.open(os.path.join(w.state, "node.lock"), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    C.check("timeout", code_of(lambda: R.Runtime.register(w.state, w.rid, w.fake.path, canary_image=w.image,
                                                         authorized_by="admin", **w.kw)), "timeout")
    C.check("nothing created: no runtime dir, no mutation", (os.path.exists(w.dir), len(mutating(w.fake))), (False, 0))
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)
    C.true("free again: registers", R.Runtime.register(w.state, w.rid, w.fake.path, canary_image=w.image,
                                                      authorized_by="admin", **w.kw) is not None)


@case("A6 bad inputs: runtime id, authorized_by, canary image")
def _():
    w = W(register=False)
    for label, kw, want in (
            ("path-like runtime id", dict(rid="../x"), "fs_unsafe_path"),
            ("empty authorized_by", dict(authorized_by=""), "capability_unavailable"),
    ):
        args = dict(rid=w.rid, authorized_by="admin")
        args.update(kw)
        rid = args.pop("rid")
        code = code_of(lambda: R.Runtime.register(w.state, rid, w.fake.path, canary_image=w.image, **dict(w.kw, **args)))
        C.check(label, (code, len(mutating(w.fake))), (want, 0))
    try:
        R.Runtime.register(w.state, w.rid, w.fake.path, canary_image="busybox:latest", authorized_by="a", **w.kw)
        C.check("a tag is not an image id", "accepted", "ValueError")
    except ValueError:
        C.check("a tag is not an image id", "ValueError", "ValueError")
    C.check("  and it was refused before anything was created", (len(mutating(w.fake)), len(w.fake.volumes)), (0, 0))


@case("A7 a registration that failed half-way resumes: the sentinel is adopted, the canary created once")
def _():
    w = W(register=False)
    w.fake.script("POST", r"/containers/create", FD.status(500, execute=True))   # created, then the answer is an error
    x = None
    try:
        R.Runtime.register(w.state, w.rid, w.fake.path, canary_image=w.image, authorized_by="admin", **w.kw)
    except Exception as e:  # noqa: BLE001
        x = e
    C.true("the first attempt failed", x is not None)
    C.check("the ledger says registering", w.record()["state"], "registering")
    n_sentinels = len(w.fake.volumes)
    rt = R.Runtime.register(w.state, w.rid, w.fake.path, canary_image=w.image, authorized_by="admin", **w.kw)
    C.check("now active", w.record()["state"], "active")
    C.check("still one sentinel and one canary", (len(w.fake.volumes), len(w.fake.containers)), (n_sentinels, 1))
    C.check("the canary runs and is the epoch", rt.current_epoch(w.client()), w.record()["canary"]["id"])
    w2 = W(register=False)
    w2.fake.script("POST", r"/containers/create", FD.status(500))
    try:
        R.Runtime.register(w2.state, w2.rid, w2.fake.path, canary_image=w2.image, authorized_by="admin", **w2.kw)
    except Exception:  # noqa: BLE001
        pass
    w2.dr[0] = "dr-restored-meanwhile"
    C.check("resuming with other data-root evidence is refused", code_of(lambda: R.Runtime.register(
        w2.state, w2.rid, w2.fake.path, canary_image=w2.image, authorized_by="admin", **w2.kw)), "ownership_mismatch")
    w2.dr[0] = "dr-1"
    cl = new_fake(daemon_id=w2.fake.daemon_id)               # the same daemon, reached through another socket
    cl.add_image(image_id=w2.image)
    C.check("resuming through another endpoint is refused", code_of(lambda: R.Runtime.register(
        w2.state, w2.rid, cl.path, canary_image=w2.image, authorized_by="admin", **w2.kw)), "ownership_mismatch")
    other = new_fake(daemon_id="a-different-daemon")
    other_img = other.add_image()
    C.check("resuming against another daemon is refused", code_of(lambda: R.Runtime.register(
        w2.state, w2.rid, other.path, canary_image=other_img, authorized_by="admin", **w2.kw)), "ownership_mismatch")


@case("A8 open: a registering or unknown runtime is not usable")
def _():
    w = W(register=False)
    C.check("unknown runtime", code_of(lambda: w.open()), "fs_unsafe_path")
    w.fake.script("POST", r"/containers/create", FD.status(500))
    try:
        R.Runtime.register(w.state, w.rid, w.fake.path, canary_image=w.image, authorized_by="admin", **w.kw)
    except Exception:  # noqa: BLE001
        pass
    C.check("a registering runtime", code_of(lambda: w.open()), "capability_unavailable")


# ═══ B. continuity (plan §8.9; AC-15.2) ═══════════════════════════════════════════════════════════
@case("B1 untouched: continuous, epoch = canary id, nothing changed")
def _():
    w = W()
    r = w.rt.check_continuity(w.client())
    C.check("state", (r.state, r.reasons, r.epoch_changed, r.epoch), ("continuous", (), False, w.record()["canary"]["id"]))
    C.check("require passes", w.rt.require_continuity(w.client()) is None, True)


@case("B2 a graceful restart (same ID, endpoint, sentinel) is continuous; the epoch changed; it is not a barrier")
def _():
    w = W()
    old = w.rt.current_epoch(w.client())
    w.fake.restart("graceful")
    r = w.rt.check_continuity(w.client())
    C.check("still continuous", (r.state, r.reasons), ("continuous", ()))
    C.check("the epoch changed: the canary is gone from the running set", (r.epoch_changed, r.epoch), (True, None))
    C.check("the canary's exit code is reported for the quiescence layer", r.canary_exit_code, 137)
    C.check("require_continuity does not refuse", w.rt.require_continuity(w.client()) is None, True)
    C.check("a start in the old epoch is refused, the continuity is not",
            code_of(lambda: w.rt.guard_start(w.client(), old)), "epoch_changed")
    C.check("nothing in the result claims a barrier", [a for a in dir(r) if "barrier" in a], [])
    C.check("no recorded creation epoch is no permission to start (canary dead)", code_of(lambda: w.rt.guard_start(w.client(), None)), "epoch_changed")
    w.rt.rotate_epoch()
    C.check("... nor with a live canary", code_of(lambda: w.rt.guard_start(w.client(), None)), "epoch_changed")
    C.check("... nor an empty one", code_of(lambda: w.rt.guard_start(w.client(), "")), "epoch_changed")
    C.check("the current epoch is accepted", w.rt.guard_start(w.client(), w.rt.current_epoch(w.client())), None)


@case("B3 a killed daemon (exit 255) with the same identity is continuous as well; the code is only reported")
def _():
    w = W()
    w.fake.restart("kill")
    r = w.rt.check_continuity(w.client())
    C.check("continuous, epoch changed, 255 reported", (r.state, r.epoch_changed, r.canary_exit_code),
            ("continuous", True, 255))


@case("B4 a replaced daemon (another ID on the same socket) is unknown")
def _():
    w = W()
    path = w.fake.path
    w.fake.stop()
    new_fake(path=path, daemon_id="replacement-daemon")
    r = w.rt.check_continuity(w.client())
    C.check("unknown", r.state, "unknown")
    C.true("daemon_id_changed", "daemon_id_changed" in r.reasons)
    C.true("and the sentinel is missing", "sentinel_missing" in r.reasons)
    e = C.raises("require_continuity refuses", "continuity_lost", lambda: w.rt.require_continuity(w.client()))
    C.check("  with the reasons", sorted(e.detail["reasons"]) if e else None, sorted(r.reasons))


@case("B5 the sentinel removed: unknown (sentinel_missing); a recreated one with other labels / CreatedAt / driver: sentinel_changed")
def _():
    w = W()
    name = w.record()["sentinel"]["name"]
    saved = copy.deepcopy(w.fake.volumes[name])
    del w.fake.volumes[name]
    r = w.rt.check_continuity(w.client())
    C.check("removed", (r.state, r.reasons), ("unknown", ("sentinel_missing",)))
    for label, mut in (("other nonce label", lambda v: v["Labels"].update({"wf.nonce": "x" * 32})),
                       ("no labels", lambda v: v.update({"Labels": {}})),
                       ("other CreatedAt", lambda v: v.update({"CreatedAt": "2027-01-01T00:00:00Z"})),
                       ("other driver", lambda v: v.update({"Driver": "nfs"})),
                       ("other role label", lambda v: v["Labels"].update({"wf.role": "worker"})),
                       ("other runtime label", lambda v: v["Labels"].update({"wf.runtime": "rt-other"})),
                       ("other name", lambda v: v.update({"Name": "somebody-else"}))):
        v = copy.deepcopy(saved)
        mut(v)
        w.fake.volumes[name] = v
        r = w.rt.check_continuity(w.client())
        C.check("recreated: %s" % label, (r.state, r.reasons), ("unknown", ("sentinel_changed",)))
    w.fake.volumes[name] = saved
    C.check("restored exactly: continuous again", w.rt.check_continuity(w.client()).state, "continuous")


@case("B6 a changed endpoint (the same daemon state behind another socket) is unknown")
def _():
    w = W()
    other = new_fake(daemon_id=w.fake.daemon_id)
    other.volumes = copy.deepcopy(w.fake.volumes)
    other.containers = copy.deepcopy(w.fake.containers)
    c = T.docker_client(other.path, clock=w.clock)
    c.negotiate()
    r = w.rt.check_continuity(c)
    C.check("unknown, endpoint_changed", (r.state, r.reasons), ("unknown", ("endpoint_changed",)))
    C.check("the other socket was only read", len(mutating(other)), 0)
    C.check("require refuses", code_of(lambda: w.rt.require_continuity(c)), "continuity_lost")


@case("B7 a restored / cloned data root: changed evidence is unknown; unreadable evidence is unknown; identical evidence is the stated limit")
def _():
    w = W()
    w.dr[0] = "dr-restored"
    r = w.rt.check_continuity(w.client())
    C.check("restored root", (r.state, r.reasons), ("unknown", ("data_root_changed",)))
    w.dr[0] = "dr-1"
    C.check("back to the recorded evidence: continuous", w.rt.check_continuity(w.client()).state, "continuous")
    w2 = W()
    w2.rt = w2.open(data_root_reader=lambda: (_ for _ in ()).throw(OSError("gone")))
    r = w2.rt.check_continuity(w2.client())
    C.check("evidence unreadable", (r.state, r.reasons), ("unknown", ("data_root_unverifiable",)))
    for label, val in (("None", None), ("empty", ""), ("a number", 7)):
        wg = W()
        wg.rt = wg.open(data_root_reader=lambda val=val: val)
        r = wg.rt.check_continuity(wg.client())
        C.check("evidence %s" % label, (r.state, r.reasons), ("unknown", ("data_root_unverifiable",)))
    w3 = W()
    w3.rt = w3.open(data_root_reader=None)
    r = w3.rt.check_continuity(w3.client())
    C.check("no reader at all", (r.state, r.reasons), ("unknown", ("data_root_unverifiable",)))
    w4 = W()
    clone = new_fake(daemon_id=w4.fake.daemon_id, path=w4.fake.path + "c")
    clone.volumes, clone.containers = copy.deepcopy(w4.fake.volumes), copy.deepcopy(w4.fake.containers)
    c = T.docker_client(clone.path, clock=w4.clock)
    c.negotiate()
    C.check("a faithful block-level clone is not distinguishable locally, except by its endpoint (plan §8.9 limits)",
            w4.rt.check_continuity(c).reasons, ("endpoint_changed",))


class _Dead:
    """A client whose daemon is gone (the socket file is removed, so the constructor refuses)."""

    def __init__(self, path):
        self.socket_path = path
        self.daemon = {"ApiVersion": "1.57"}
        self.endpoint = T.peer_policy()

    def __getattr__(self, name):
        def f(*a, **k):
            raise D.DockerBackendUnavailable("gone", reason="connect_failed", sent=False)
        return f


@case("B8 daemon unavailable: unknown (a definite answer), never an exception from check; require_continuity refuses")
def _():
    w = W()
    w.fake.stop()
    c = T.docker_client(w.fake.path, clock=w.clock) if os.path.exists(w.fake.path) else None
    c = c or _Dead(w.fake.path)
    r = w.rt.check_continuity(c)
    C.check("unknown", (r.state, r.reasons), ("unknown", ("daemon_unavailable",)))
    C.check("require refuses", code_of(lambda: w.rt.require_continuity(c)), "continuity_lost")
    w2 = W()
    w2.fake.script("GET", r"/info", FD.status(500), times=5)
    r = w2.rt.check_continuity(w2.client())
    C.check("an erroring daemon is unavailable too", (r.state, r.reasons), ("unknown", ("daemon_unavailable",)))
    w4 = W()
    w4.fake.script("GET", r"/volumes/", FD.withhold("close"), times=5)
    r = w4.rt.check_continuity(w4.client())
    C.check("a sentinel read that gets no answer is unverified too", (r.state, r.reasons), ("unknown", ("sentinel_unverified",)))
    w3 = W()
    w3.fake.script("GET", r"/volumes/", FD.status(500), times=5)
    r = w3.rt.check_continuity(w3.client())
    C.check("an unverifiable sentinel is unknown, never 'missing'", (r.state, r.reasons), ("unknown", ("sentinel_unverified",)))


@case("B8b an unreadable canary is canary_unverified (unknown), never continuous (plan §19 / Low #8)")
def _():
    for label, fault in (("a 500", FD.status(500)), ("no answer", FD.withhold("close")), ("malformed JSON", FD.malformed_json(b'{"Id": "')),
                         ("a reset", FD.reset_mid_response())):
        w = W()
        cid = w.record()["canary"]["id"]
        w.fake.script("GET", r"^/containers/%s/json$" % cid, fault, times=3)
        r = w.rt.check_continuity(w.client())
        C.check("canary state unreadable (%s): unknown with canary_unverified" % label, (r.state, "canary_unverified" in r.reasons),
                ("unknown", True))
        C.check("  and the fence's hook refuses with continuity_lost", code_of(lambda: w.rt.require_continuity(w.client())), "continuity_lost")
    w = W()
    C.check("a readable canary adds no such reason", w.rt.check_continuity(w.client()).reasons, ())


@case("B9 a retired runtime: every continuity question is runtime_retired")
def _():
    w = W()
    retire_now(w)
    C.check("check", code_of(lambda: w.rt.check_continuity(w.client())), "runtime_retired")
    C.check("require", code_of(lambda: w.rt.require_continuity(w.client())), "runtime_retired")
    C.check("meta", code_of(lambda: w.rt.meta(w.client())), "runtime_retired")
    C.check("current_epoch", code_of(lambda: w.rt.current_epoch(w.client())), "runtime_retired")
    C.check("a fresh handle sees the retirement too", code_of(lambda: w.open().require_continuity(w.client())), "runtime_retired")


@case("B10 the ledger record is read through O_NOFOLLOW: a symlinked record or a tampered state is refused")
def _():
    w = W()
    p = os.path.join(w.dir, "runtime.json")
    os.rename(p, p + ".real")
    os.symlink(p + ".real", p)
    C.check("symlink", code_of(lambda: w.rt.check_continuity(w.client())), "fs_unsafe_path")
    os.unlink(p)
    os.rename(p + ".real", p)
    with open(p, "r+b") as f:
        data = json.loads(f.read())
        data["state"] = "sideways"
        f.seek(0)
        f.truncate()
        f.write(json.dumps(data).encode())
    C.check("an unknown state", code_of(lambda: w.rt.check_continuity(w.client())), "fs_unsafe_path")


# ═══ C. daemon_epoch (plan §8.9; AC-7.6) ═════════════════════════════════════════════════════════
@case("C1 rotate_epoch while the canary runs changes nothing and sends nothing")
def _():
    w = W()
    n = len(mutating(w.fake))
    C.check("same epoch", w.rt.rotate_epoch(), w.record()["canary"]["id"])
    C.check("no request", len(mutating(w.fake)), n)


@case("C2 after a graceful restart rotate_epoch starts a new canary; the old one is kept; the change is journaled")
def _():
    w = W()
    old = w.record()["canary"]["id"]
    w.fake.restart("graceful")
    C.check("no creation epoch while the canary is dead", code_of(lambda: w.rt.creation_epoch(w.client())), "epoch_changed")
    new = w.rt.rotate_epoch()
    C.true("a new id", new != old and new in w.fake.containers and w.fake.containers[new]["State"]["Running"])
    C.true("the old canary is not removed", old in w.fake.containers)
    ch = evs(w.journal(), "epoch.changed")
    C.check("epoch.changed names both and the old exit code", [(e["from"], e["to"], e["from_exit_code"]) for e in ch],
            [(old, new, 137)])
    C.check("the record has the new canary and keeps the history", (w.record()["canary"]["id"], [e["id"] for e in w.record()["epochs"]]),
            (new, [old, new]))
    C.check("the new epoch is current", w.rt.current_epoch(w.client()), new)
    C.check("creation_epoch is the new canary's id", w.rt.creation_epoch(w.client()), new)
    w.fake.restart("kill")
    new2 = w.rt.rotate_epoch()
    C.check("again after a kill; 255 journaled", ([e["from_exit_code"] for e in evs(w.journal(), "epoch.changed")], new2 != new),
            ([137, 255], True))
    C.check("canary_state reports the old canary's exit", (w.rt.canary_state(w.client(), old).running, w.rt.canary_state(w.client(), old).exit_code),
            (False, 137))
    C.check("canary_state of an unknown id: gone", w.rt.canary_state(w.client(), "f" * 64).exists, False)


@case("C3 rotate_epoch needs continuity: a replaced daemon gets no canary")
def _():
    w = W()
    path = w.fake.path
    w.fake.stop()
    f2 = new_fake(path=path, daemon_id="replacement")
    f2.add_image(image_id=w.image)
    C.check("refused", code_of(lambda: w.rt.rotate_epoch()), "continuity_lost")
    C.check("nothing created on the replacement", len(mutating(f2)), 0)


@case("C4 a canary removed externally is an epoch change too; rotate_epoch replaces it")
def _():
    w = W()
    old = w.record()["canary"]["id"]
    del w.fake.containers[old]
    r = w.rt.check_continuity(w.client())
    C.check("continuous, epoch changed, no exit code", (r.state, r.epoch_changed, r.epoch, r.canary_exit_code),
            ("continuous", True, None, None))
    new = w.rt.rotate_epoch()
    C.check("replaced", new != old and w.fake.containers[new]["State"]["Running"], True)


@case("C5 a crash after the canary create (the answer is lost): the next rotate adopts it by nonce label, no second canary")
def _():
    w = W()
    w.fake.restart("graceful")
    w.fake.script("POST", r"/containers/create", FD.status(500, execute=True))
    C.true("the first rotate fails", code_of(lambda: w.rt.rotate_epoch()) is not None)
    n = len(w.fake.containers)
    new = w.rt.rotate_epoch()
    C.check("no second container", len(w.fake.containers), n)
    C.true("the adopted canary is running and current", w.fake.containers[new]["State"]["Running"] and w.rt.current_epoch(w.client()) == new)


@case("C5b two rotations racing (both read 'not running' before the hold): the second starts no second canary")
def _():
    w = W()
    old = w.record()["canary"]["id"]
    w.fake.restart("graceful")
    st = w.rt.canary_state(w.client(), old)               # what the losing rotation read before the hold
    C.check("the old canary exited", st.running, False)
    won = w.rt.rotate_epoch()                             # the winner (e.g. quiesce's barrier canary)
    n = len(w.fake.containers)
    got = w.rt._start_canary(w.record(), canary_image=w.record()["canary_image"], previous=(old, st))
    C.check("the loser returns the winner's running canary", got, won)
    C.check("no second canary container", len(w.fake.containers), n)
    C.check("the ledger still names the winner; one epoch recorded per rotation", (w.record()["canary"]["id"],
            len(w.record()["epochs"])), (won, 2))


@case("C6 a canary name taken by a foreign container is ownership_mismatch")
def _():
    w = W()
    w.fake.restart("graceful")
    seq = len(w.record()["epochs"]) + 1
    cc = T.docker_client(w.fake.path, allow_unfenced=True)
    cc.negotiate()
    cc.container_create("wf-canary-%s-%d" % (w.rid, seq), {"Image": w.image, "Labels": {"wf.role": "canary", "wf.runtime": w.rid, "wf.nonce": "foreign"}})
    C.check("refused (only the nonce differs)", code_of(lambda: w.rt.rotate_epoch()), "ownership_mismatch")


@case("C6b a canary name taken by a container with OUR nonce but another role or runtime label is not adopted")
def _():
    for label, labels in (("another role", {"wf.role": "worker"}), ("another runtime", {"wf.runtime": "rt-other"})):
        w = W()
        w.fake.restart("graceful")
        w.fake.script("POST", r"/containers/create", FD.status(500))      # fails before anything is created
        C.true("the first rotate fails", code_of(lambda: w.rt.rotate_epoch()) is not None)
        pend = w.record()["pending_canary"]
        lab = {"wf.role": "canary", "wf.runtime": w.rid, "wf.nonce": pend["nonce"]}
        lab.update(labels)
        cc = T.docker_client(w.fake.path, allow_unfenced=True)
        cc.negotiate()
        cc.container_create(pend["name"], {"Image": w.image, "Labels": lab})
        C.check("not adopted: %s" % label, code_of(lambda: w.rt.rotate_epoch()), "ownership_mismatch")


def mkfence(w, **kw):
    root = os.path.join(ROOT, uniq("runs"))
    os.makedirs(root, mode=0o700)
    clock = FakeClock()
    rc = w.client()
    f = F.Fence(root, "run-1", "att-1", clock=clock, roles=F.ProcessRoles(), sleeper=lambda s: clock.advance(1.0),
                allow_sticky=True, lease_reader=lambda: F.LeaseStatus(True, 10 ** 6), binding_reader=lambda: "D1",
                node_digest="D1", seal_recorder=lambda *a: None, **dict(w.rt.fence_kwargs(rc), **kw))
    f.become_controller()
    f.client = T.docker_client(w.fake.path, clock=clock, timeouts=f.timeouts, **f.hooks())
    f.client.negotiate()
    f.rc = rc
    return f


def create_via(f, w, name, meta=None):
    return f.guarded_call("containers.create",
                          lambda h: f.client.container_create(name, {"Image": w.image}, deadline=h.deadline)["Id"],
                          meta=meta or w.rt.meta(f.rc, name=name, nonce="n-" + name))


@case("C7 start_container: refused as epoch_changed when the daemon_epoch is not the creation epoch; zero start requests")
def _():
    w = W()
    f = mkfence(w)
    epoch = w.rt.current_epoch(f.rc)
    cid = create_via(f, w, "c7")
    w.rt.start_container(f, f.client, cid, creation_daemon_epoch=epoch)
    C.check("a start in the creation epoch went", len(w.fake.executed("POST", r"/start")), 2)   # canary + this one
    cid2 = create_via(f, w, "c7b")
    w.fake.restart("graceful")
    n = len(w.fake.seen("POST", r"/containers/[0-9a-f]+/start"))
    C.check("after a graceful restart: epoch_changed", code_of(lambda: w.rt.start_container(
        f, f.client, cid2, creation_daemon_epoch=epoch)), "epoch_changed")
    C.check("  zero start requests", len(w.fake.seen("POST", r"/containers/[0-9a-f]+/start")), n)
    new = w.rt.rotate_epoch()
    C.check("a rotated canary is another epoch: the old creation epoch still refuses", code_of(lambda: w.rt.start_container(
        f, f.client, cid2, creation_daemon_epoch=epoch)), "epoch_changed")
    f.close()


# ═══ C-seq. durable epoch allocation (WF-008C §7.61) ════════════════════════════════════════════
def put_record(w, rec):
    """Rewrite runtime.json as the ledger would (same owner/mode), outside the API: a legacy or crashed state."""
    path = os.path.join(w.dir, "runtime.json")
    tmp = path + ".t"
    with open(tmp, "wb") as f:
        f.write(json.dumps(rec, sort_keys=True, separators=(",", ":")).encode())
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def canaries(w):
    return {c["Id"]: c for c in w.fake.containers.values() if (c.get("Labels") or c["Config"].get("Labels") or {}).get("wf.role") == "canary"}


def raw_create(w, name, labels, cmd=("sleep", "1")):
    """An object made on the daemon outside the ledger (another client, a crash window): the fake's own create."""
    with w.fake.cond:
        st, _, body = w.fake._container_create(name, {"Image": w.image, "Cmd": list(cmd), "Labels": dict(labels)})
    assert st == 201, body
    return json.loads(body)["Id"]


def rotate_after_restart(w, kind="graceful", rt=None):
    w.fake.restart(kind)
    return (rt or w.rt).rotate_epoch()


@case("C-seq1 60 rotations cross the history cap 3 times: sequences and names never repeat; history stays capped")
def _():
    w = W()
    seen_ids, seen_names, seqs = [w.record()["canary"]["id"]], [w.record()["canary"]["name"]], [w.record()["canary"]["seq"]]
    rt = w.rt
    for i in range(60):
        if i % 7 == 3:
            rt = w.open()                     # a node restart: a fresh Runtime over the same record
        cid = rotate_after_restart(w, "kill" if i % 5 == 0 else "graceful", rt)
        rec = w.record()
        seen_ids.append(cid)
        seen_names.append(rec["canary"]["name"])
        seqs.append(rec["canary"]["seq"])
        if not w.fake.containers[cid]["State"]["Running"]:
            C.check("rotation %d: the new canary runs" % i, False, True)
            break
    C.check("61 canaries, all distinct ids and names", (len(set(seen_ids)), len(set(seen_names))), (61, 61))
    C.check("sequences 1..61, strictly increasing", seqs, list(range(1, 62)))
    rec = w.record()
    C.check("the counter is persisted and equals the last sequence", rec.get("canary_seq"), 61)
    C.check("the history keeps the last EPOCH_HISTORY entries", [e["seq"] for e in rec["epochs"]], list(range(62 - R.EPOCH_HISTORY, 62)))
    C.check("no pending allocation left", rec.get("pending_canary"), None)
    C.check("every old canary is kept (none removed)", all(c in w.fake.containers for c in seen_ids), True)
    C.check("61 epoch.changed... (60 rotations journaled)", len(evs(w.journal(), "epoch.changed")), 60)
    C.check("the current epoch is the last canary", w.rt.current_epoch(w.client()), seen_ids[-1])


@case("C-seq2 migration: a pre-§7.61 record at the cap (no counter) allocates above every recorded sequence")
def _():
    w = W()
    for _ in range(R.EPOCH_HISTORY + 1):
        rotate_after_restart(w)
    rec = w.record()
    top = rec["canary"]["seq"]
    del rec["canary_seq"]
    put_record(w, rec)
    cid = rotate_after_restart(w, rt=w.open())
    rec = w.record()
    C.check("the next sequence is above the history, the counter written", (rec["canary"]["seq"], rec["canary_seq"]), (top + 1, top + 1))
    C.true("its name is new", sum(1 for c in canaries(w).values() if c["Name"].lstrip("/") == rec["canary"]["name"]) == 1)
    C.true("and it runs", w.fake.containers[cid]["State"]["Running"])


@case("C-seq3 the field state of §7.60: a pending allocation reusing the current canary's name is discarded, nothing adopted or removed")
def _():
    w = W()
    for _ in range(R.EPOCH_HISTORY + 1):
        rotate_after_restart(w)
    w.fake.restart("graceful")
    rec = w.record()
    old = rec["canary"]
    del rec["canary_seq"]
    rec["pending_canary"] = {"name": old["name"], "nonce": "a" * 32, "seq": old["seq"], "image": rec["canary_image"]}
    put_record(w, rec)
    before = set(w.fake.containers)
    cid = w.open().rotate_epoch()
    rec = w.record()
    d = evs(w.journal(), "canary.pending_discarded")
    C.check("journaled once, naming the recorded holder", [(e["name"], e["seq"], e["held_by"], e["reason"]) for e in d],
            [(old["name"], old["seq"], old["id"], "name_held_by_recorded_canary")])
    C.check("a fresh sequence above the stale one", (rec["canary"]["seq"], rec["canary_seq"]), (old["seq"] + 1, old["seq"] + 1))
    C.check("exactly one new container: the new canary", set(w.fake.containers) - before, {cid})
    C.true("the recorded old canary is kept, unchanged", old["id"] in w.fake.containers
           and w.fake.containers[old["id"]]["Config"]["Labels"]["wf.nonce"] == old["nonce"])
    C.check("no object carries the discarded nonce", [c for c in w.fake.containers.values() if c["Config"]["Labels"].get("wf.nonce") == "a" * 32], [])
    C.check("no pending left", rec["pending_canary"], None)


@case("C-seq4 negative controls: a name held by an object this record does not own is refused, never adopted or removed")
def _():
    w = W()
    rotate_after_restart(w)
    rec = w.record()
    nxt = "%s%s-%d" % (R.CANARY_PREFIX, w.rid, rec["canary_seq"] + 1)
    labels = {"wf.role": "canary", "wf.runtime": w.rid, "wf.nonce": "b" * 32}
    foreign = raw_create(w, nxt, labels)
    w.fake.restart("graceful")
    C.check("a fresh allocation colliding with a foreign canary-looking object: ownership_mismatch",
            refusal(lambda: w.rt.rotate_epoch()), ("ownership_mismatch", "canary_name_taken"))
    C.true("the foreign object is untouched", foreign in w.fake.containers and w.fake.containers[foreign]["Config"]["Labels"] == labels)
    rec = w.record()
    C.check("the pending allocation stays (the collision is not resolved by guessing)", (rec["pending_canary"] or {}).get("name"), nxt)
    C.check("... and a retry refuses the same way", refusal(lambda: w.rt.rotate_epoch()), ("ownership_mismatch", "canary_name_taken"))
    # a stale pending whose name is held by a NON-recorded object (same name as the current canary is impossible, so: a
    # pending naming a foreign object's name) is refused too: only a recorded holder allows the discard
    w2 = W()
    for _ in range(3):
        rotate_after_restart(w2)
    rec = w2.record()
    fname = "%s%s-stale" % (R.CANARY_PREFIX, w2.rid)
    f2 = raw_create(w2, fname, {"wf.role": "canary", "wf.runtime": w2.rid, "wf.nonce": "c" * 32})
    rec["pending_canary"] = {"name": fname, "nonce": "d" * 32, "seq": rec["canary_seq"], "image": rec["canary_image"]}
    put_record(w2, rec)
    w2.fake.restart("graceful")
    C.check("a pending held by an unrecorded object: ownership_mismatch", refusal(lambda: w2.open().rotate_epoch()),
            ("ownership_mismatch", "canary_name_taken"))
    C.check("no discard journaled", evs(w2.journal(), "canary.pending_discarded"), [])
    C.true("the unrecorded object is untouched", f2 in w2.fake.containers)


@case("C-seq3b a stale pending held by a canary in the retained history (not the current one) is discarded the same way")
def _():
    w = W()
    for _ in range(4):
        rotate_after_restart(w)
    w.fake.restart("graceful")
    rec = w.record()
    hist = rec["epochs"][1]
    assert hist["id"] != rec["canary"]["id"]
    top = rec["canary_seq"]
    del rec["canary_seq"]
    rec["pending_canary"] = {"name": hist["name"], "nonce": "7" * 32, "seq": hist["seq"], "image": rec["canary_image"]}
    put_record(w, rec)
    before = set(w.fake.containers)
    cid = w.open().rotate_epoch()
    rec = w.record()
    C.check("discarded, naming the history holder", [(e["name"], e["held_by"]) for e in evs(w.journal(), "canary.pending_discarded")],
            [(hist["name"], hist["id"])])
    C.check("a fresh sequence above every recorded one", rec["canary"]["seq"], top + 1)
    C.check("exactly one new container", set(w.fake.containers) - before, {cid})


@case("C-seq7b sequences inside the record's entries are validated by the same rule (a bool or negative seq is no sequence)")
def _():
    C.check("a bool is no sequence", R._seq_of(True), None)
    C.check("a negative is no sequence", R._seq_of(-1), None)
    C.check("the bound itself is a sequence", R._seq_of(R.MAX_CANARY_SEQ), R.MAX_CANARY_SEQ)
    C.check("a bool seq in the history does not count", R._max_canary_seq({"epochs": [{"seq": True}], "canary": {"seq": 0}}), 0)


@case("C-seq4b a discard whose replacement collides with a recorded canary again is refused; the recorded canaries untouched")
def _():
    w = W()
    for _ in range(3):
        rotate_after_restart(w)
    w.fake.restart("graceful")
    rec = w.record()
    old = rec["canary"]
    hist = rec["epochs"][0]
    # the stale pending names the current canary; the counter is set so the replacement lands on a recorded history
    # name too (crafted: only a damaged record can do this)
    rec["pending_canary"] = {"name": old["name"], "nonce": "9" * 32, "seq": old["seq"], "image": rec["canary_image"]}
    put_record(w, rec)
    real_alloc = R.Runtime._allocate_canary
    def alloc_onto_history(self, rec, image):
        pend = real_alloc(self, rec, image)
        pend.update(name=hist["name"])
        rec["pending_canary"] = pend
        self._write_record(rec)
        return pend
    R.Runtime._allocate_canary = alloc_onto_history
    try:
        before = {c: copy.deepcopy(v["Config"]["Labels"]) for c, v in w.fake.containers.items()}
        C.check("the second collision with a recorded name: ownership_mismatch", refusal(lambda: w.open().rotate_epoch()),
                ("ownership_mismatch", "canary_name_taken"))
    finally:
        R.Runtime._allocate_canary = real_alloc
    C.check("one discard journaled, not two", len(evs(w.journal(), "canary.pending_discarded")), 1)
    C.check("no container added, none changed or removed", {c: v["Config"]["Labels"] for c, v in w.fake.containers.items()}, before)


@case("C-seq5 interrupted allocation: the daemon created the pending canary, the record never saw it: adopted, no new sequence")
def _():
    w = W()
    rotate_after_restart(w)
    w.fake.restart("graceful")
    rec = w.record()
    seq = rec["canary_seq"] + 1
    pend = {"name": "%s%s-%d" % (R.CANARY_PREFIX, w.rid, seq), "nonce": "e" * 32, "seq": seq, "image": rec["canary_image"]}
    rec["pending_canary"], rec["canary_seq"] = pend, seq
    put_record(w, rec)
    made = raw_create(w, pend["name"], {"wf.role": "canary", "wf.runtime": w.rid, "wf.nonce": pend["nonce"]}, R.CANARY_CMD)
    cid = w.open().rotate_epoch()
    rec = w.record()
    C.check("the created canary is adopted and started", (cid, w.fake.containers[cid]["State"]["Running"]), (made, True))
    C.check("its sequence, the counter unchanged", (rec["canary"]["seq"], rec["canary_seq"]), (seq, seq))
    C.check("idempotent: rotating again changes nothing", w.rt.rotate_epoch(), made)
    # a crash before the create: the pending is reused by name and nonce, not reallocated
    w.fake.restart("graceful")
    rec = w.record()
    seq2 = rec["canary_seq"] + 1
    rec["pending_canary"] = {"name": "%s%s-%d" % (R.CANARY_PREFIX, w.rid, seq2), "nonce": "f" * 32, "seq": seq2, "image": rec["canary_image"]}
    rec["canary_seq"] = seq2
    put_record(w, rec)
    cid2 = w.open().rotate_epoch()
    rec = w.record()
    C.check("a pending never created is created as recorded", (rec["canary"]["seq"], w.fake.containers[cid2]["Config"]["Labels"]["wf.nonce"], rec["canary_seq"]),
            (seq2, "f" * 32, seq2))


@case("C-seq6 concurrent rotations (two Runtime objects, two threads) start exactly one canary")
def _():
    w = W()
    for _ in range(R.EPOCH_HISTORY):
        rotate_after_restart(w)
    w.fake.restart("graceful")
    before = set(canaries(w))
    import time as _time
    from forgeworker.clock import MonotonicClock
    real = dict(clock=MonotonicClock(), sleeper=_time.sleep)   # real waits: a contended rt.lock is waited for, not timed out
    a, b, c = w.open(**real), w.open(**real), w.open(**real)
    out, errs = [], []
    def go(rt):
        try:
            out.append(rt.rotate_epoch())
        except Exception as e:  # noqa: BLE001
            errs.append(repr(e))
    ts = [threading.Thread(target=go, args=(rt,)) for rt in (a, b, c)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    C.check("no error", errs, [])
    C.check("all three return the same epoch", len(set(out)), 1)
    C.check("exactly one new canary", len(set(canaries(w)) - before), 1)
    C.check("one epoch.changed for it", len([e for e in evs(w.journal(), "epoch.changed") if e["to"] == out[0]]), 1)


@case("C-seq7 the record's counter is validated: not an int, negative, or below a recorded sequence is a bad record")
def _():
    w = W()
    rotate_after_restart(w)
    good = w.record()
    for label, val in (("a bool", True), ("negative", -1), ("a string", "3"), ("below the canary", good["canary"]["seq"] - 1),
                       ("above the bound", R.MAX_CANARY_SEQ + 1)):
        rec = dict(good, canary_seq=val)
        put_record(w, rec)
        C.check("canary_seq %s: refused" % label, refusal(lambda: w.open().rotate_epoch()), ("fs_unsafe_path", "bad_record"))
    put_record(w, good)
    C.check("restored: accepted", w.open().rotate_epoch(), good["canary"]["id"])


# ═══ D. the fence hooks (plan §8.2; I10) ═════════════════════════════════════════════════════════
@case("D1 may_execute carries runtime, daemon, endpoint and daemon_epoch")
def _():
    w = W()
    f = mkfence(w)
    create_via(f, w, "d1")
    me = [e for e in f.read_journal() if e["ev"] == "may_execute"]
    C.check("fields", [(e["runtime"], e["daemon"], e["endpoint"], e["daemon_epoch"]) for e in me],
            [(w.rid, w.fake.daemon_id, "unix://" + w.fake.path, w.record()["canary"]["id"])])
    f.close()


@case("D2 continuity lost before a guarded call: refused with zero mutating requests, whatever the reason")
def _():
    for label, breaker in (
            ("sentinel removed", lambda w: w.fake.volumes.pop(w.record()["sentinel"]["name"])),
            ("data root restored", lambda w: w.dr.__setitem__(0, "dr-x")),
            ("daemon stopped", lambda w: w.fake.stop())):
        w = W()
        f = mkfence(w)
        n = len(mutating(w.fake))
        breaker(w)
        C.check(label, code_of(lambda: create_via(f, w, "d2")), "continuity_lost")
        C.check("  zero mutating requests", len(mutating(w.fake)) - n, 0)
        f.close()


@case("D3 a retired runtime refuses a guarded call as runtime_retired")
def _():
    w = W()
    f = mkfence(w)
    m = w.rt.meta(f.rc, name="d3", nonce="n-d3")          # taken while it was still active: the hook must refuse
    retire_now(w)
    n = len(mutating(w.fake))
    C.check("refused by the continuity hook", code_of(lambda: create_via(f, w, "d3", meta=m)), "runtime_retired")
    C.check("zero requests", len(mutating(w.fake)) - n, 0)
    f.close()


@case("D4 bootstrap_hold: the creation epoch passes; after a restart, epoch_changed")
def _():
    w = W()
    f = mkfence(w)
    epoch = w.rt.current_epoch(f.rc)
    with f.bootstrap_hold(meta=w.rt.meta(f.rc), creation_daemon_epoch=epoch) as bh:
        C.true("entered", bh is not None)
    w.fake.restart("graceful")
    C.check("after a graceful restart", code_of(lambda: f.bootstrap_hold(meta=w.rt.meta(f.rc), creation_daemon_epoch=epoch).__enter__()),
            "epoch_changed")
    w.fake.restart("kill")
    C.check("after a kill", code_of(lambda: f.bootstrap_hold(meta=w.rt.meta(f.rc), creation_daemon_epoch=epoch).__enter__()),
            "epoch_changed")
    f.close()


@case("D5 daemon_epoch hook: the canary id while it runs, None once it exited, continuity_lost when unverifiable")
def _():
    w = W()
    kw = w.rt.fence_kwargs(w.client())
    C.check("running", kw["daemon_epoch"](), w.record()["canary"]["id"])
    w.fake.restart("graceful")
    C.check("exited", kw["daemon_epoch"](), None)
    w.fake.stop()
    C.check("daemon gone", code_of(kw["daemon_epoch"]), "continuity_lost")


# ═══ E. retirement without a store (plan §7.7; AC-15.3) ══════════════════════════════════════════
GOOD = dict(authorized_by="admin", evidence_ref="ticket-7")


def retire(w, **kw):
    a = dict(GOOD, confirm_runtime=w.rid, stores=())
    a.update(kw)
    return w.rt.retire(**a)


@case("E1 insufficient evidence is refused (each by its own guard): no class, unknown class, a human statement, wrong confirmation, no authority, no reference")
def _():
    w = W()
    w.fake.stop()               # an unreachable daemon: nothing but the guard under test can refuse
    R_ = "retirement_refused"
    for label, kw, reason in (
            ("no class", dict(evidence_class=None), "no_evidence_class"),
            ("empty class", dict(evidence_class=""), "no_evidence_class"),
            ("a statement as class", dict(evidence_class="the daemon is unreachable", observers=obs()), "no_evidence_class"),
            ("elapsed time", dict(evidence_class="elapsed_time", observers=obs()), "no_evidence_class"),
            ("daemon unreachable as class", dict(evidence_class="daemon_unreachable", observers=obs()), "no_evidence_class"),
            ("wrong confirmation", dict(evidence_class="attested_loss", confirm_runtime="rt-other"), "confirmation_mismatch"),
            ("no confirmation", dict(evidence_class="attested_loss", confirm_runtime=None), "confirmation_mismatch"),
            ("no authority", dict(evidence_class="attested_loss", authorized_by=""), "missing_authorized_by"),
            ("blank authority", dict(evidence_class="attested_loss", authorized_by="  "), "missing_authorized_by"),
            ("no reference", dict(evidence_class="attested_loss", evidence_ref=""), "missing_evidence_ref")):
        C.check(label, refusal(lambda: retire(w, **kw)), (R_, reason))
        C.check("  the runtime is still active", w.record()["state"], "active")
    C.check("no retirement was journaled", evs(w.journal(), "retired"), [])
    wr = W(register=False)
    wr.fake.script("POST", r"/containers/create", FD.status(500))
    try:
        R.Runtime.register(wr.state, wr.rid, wr.fake.path, canary_image=wr.image, authorized_by="admin", **wr.kw)
    except Exception:  # noqa: BLE001
        pass
    half = R.Runtime(wr.state, wr.rid, **wr.kw)
    wr.fake.stop()
    C.check("a half-registered runtime is not retired", refusal(lambda: half.retire(
        authorized_by="admin", evidence_class="attested_loss", evidence_ref="t", confirm_runtime=wr.rid)), (R_, "not_registered"))


@case("E2 decommissioned_by_control_plane: needs the control plane's own decommission record, no process, no persistent state")
def _():
    rec = {"by": "control-plane", "what": "lima delete rt"}
    for label, o, want in (("everything observed", obs(decommission=rec), None),
                           ("a runtime process still runs", obs(processes=["dockerd pid 41"], decommission=rec), "process_present"),
                           ("the persistent state is still there", obs(state="dev1:ino9", decommission=rec), "state_present"),
                           ("the control plane did not decommission", obs(decommission=None), "not_decommissioned_by_control_plane"),
                           ("no observers", None, "evidence_unverifiable"),
                           ("an observer raising", R.Observers(processes=lambda: (_ for _ in ()).throw(OSError("x")),
                                                               persistent_state=lambda: None, decommission=lambda: rec),
                            "observer_failed"),
                           ("a partial observer set", R.Observers(processes=lambda: [], persistent_state=None, decommission=lambda: rec),
                            "evidence_unverifiable"),
                           ("a non-callable observer", R.Observers(processes=[], persistent_state=lambda: None, decommission=lambda: rec),
                            "evidence_unverifiable"),
                           ("no decommission observer for class 1", R.Observers(processes=lambda: [], persistent_state=lambda: None),
                            "evidence_unverifiable")):
        w = W()
        w.fake.stop()
        got = refusal(lambda: retire(w, evidence_class="decommissioned_by_control_plane", observers=o))
        C.check(label, got, (None, None) if want is None else ("retirement_refused", want))
        C.check("  state after", w.record()["state"], "retired" if want is None else "active")


@case("E3 state_destroyed_observed: the same two observations, performed by someone else")
def _():
    for label, o, want in (("observed", obs(), None), ("process present", obs(processes=["p"]), "process_present"),
                           ("state present", obs(state="x"), "state_present"),
                           ("no observers", None, "evidence_unverifiable"),
                           ("observers without a decommission (not needed)", R.Observers(
                               processes=lambda: [], persistent_state=lambda: None), None)):
        w = W()
        got = refusal(lambda: retire(w, evidence_class="state_destroyed_observed", observers=o))
        C.check(label, got, (None, None) if want is None else ("retirement_refused", want))
    # the digest is a function of the evidence alone: two ledgers with the same runtime id and daemon id
    def twin(**kw):
        f = new_fake(daemon_id="twin-daemon")
        w = W(rid="rt-twin-digest", fake=f)
        return retire(w, **dict(dict(evidence_class="state_destroyed_observed", observers=obs()), **kw)), w
    r1, w1 = twin()
    r2, _w2 = twin()
    r3, _w3 = twin(evidence_ref="another-ref")
    r4, _w4 = twin(evidence_class="decommissioned_by_control_plane", observers=obs(decommission={"by": "cp"}))
    r6, _w6 = twin(evidence_class="decommissioned_by_control_plane", observers=obs(decommission={"by": "someone-else"}))
    C.check("another decommission record, another digest", r6["evidence_digest"] != r4["evidence_digest"], True)
    C.check("same evidence, same digest", r1["evidence_digest"], r2["evidence_digest"])
    C.check("another reference, another digest", r3["evidence_digest"] != r1["evidence_digest"], True)
    C.check("another class, another digest", r4["evidence_digest"] != r1["evidence_digest"], True)
    fo = new_fake(daemon_id="twin-daemon-2")
    wo = W(rid="rt-twin-digest", fake=fo)
    r5 = retire(wo, evidence_class="state_destroyed_observed", observers=obs())
    C.check("another daemon under the same runtime id, another digest", r5["evidence_digest"] != r1["evidence_digest"], True)
    C.check("a SHA-256 hex digest", len(r1["evidence_digest"]), 64)
    C.check("the effective uid is recorded by default", w1.record()["retirement"]["uid"], os.geteuid())


@case("E4 attested_loss: refused while the endpoint answers with the recorded daemon ID and sentinel nonce")
def _():
    R_ = "retirement_refused"
    w = W()
    C.check("a live runtime", refusal(lambda: retire(w, evidence_class="attested_loss")), (R_, "runtime_answers"))
    C.check("  still active, nothing journaled", (w.record()["state"], evs(w.journal(), "retired")), ("active", []))
    w.fake.restart("graceful")
    C.check("also after a graceful restart (it answers)", refusal(lambda: retire(w, evidence_class="attested_loss")), (R_, "runtime_answers"))
    w.dr[0] = "dr-restored"
    C.check("also when the data root changed (the daemon and sentinel are still there)", refusal(
        lambda: retire(w, evidence_class="attested_loss")), (R_, "runtime_answers"))
    for label, script in (
            ("whose /info fails", ("GET", r"/info", FD.status(500))),
            ("that withholds the ping answer", ("GET", r"/_ping", FD.withhold("close"))),
            ("that resets mid-response", ("GET", r"/_ping", FD.reset_mid_response()))):
        wu = W()
        wu.fake.script(script[0], script[1], script[2], times=5)
        C.check("an answering daemon %s: fail closed" % label,
                (refusal(lambda: retire(wu, evidence_class="attested_loss")), wu.record()["state"]),
                ((R_, "answer_unverified"), "active"))
    w3 = W()
    w3.fake.stop()
    r = retire(w3, evidence_class="attested_loss")
    C.check("unreachable (no socket): accepted", (w3.record()["state"], r["evidence_class"]), ("retired", "attested_loss"))
    wn = W()
    wn.fake.stop()
    open(wn.fake.path, "w").close()
    os.chmod(wn.fake.path, 0o600)
    C.check("a regular file where the socket was is not a definite non-answer", refusal(
        lambda: retire(wn, evidence_class="attested_loss")), (R_, "answer_unverified"))
    wl = W()
    wl.fake.stop()
    import socket as _s
    srv = _s.socket(_s.AF_UNIX, _s.SOCK_STREAM)
    srv.bind(wl.fake.path)                                  # a socket nobody listens on: connection refused
    C.check("connection refused is a definite non-answer: accepted", (refusal(
        lambda: retire(wl, evidence_class="attested_loss")), wl.record()["state"]), ((None, None), "retired"))
    srv.close()
    w4 = W()
    path = w4.fake.path
    w4.fake.stop()
    new_fake(path=path, daemon_id="somebody-else")
    retire(w4, evidence_class="attested_loss")
    C.check("answering with another daemon ID: accepted", w4.record()["state"], "retired")
    w8 = W()
    path = w8.fake.path
    w8.fake.stop()
    f8 = new_fake(path=path, daemon_id="somebody-else-with-our-sentinel")
    f8.volumes = copy.deepcopy(w8.fake.volumes)           # another daemon ID that even carries a copy of the sentinel
    retire(w8, evidence_class="attested_loss")
    C.check("another daemon ID is another daemon, whatever it carries: accepted", w8.record()["state"], "retired")
    w6 = W()
    name = w6.record()["sentinel"]["name"]
    w6.fake.volumes[name]["Labels"]["wf.nonce"] = "someone-elses-nonce"
    C.check("answering with the recorded ID but another sentinel nonce: REFUSED (plan §19 C1: the daemon is reachable)",
            (refusal(lambda: retire(w6, evidence_class="attested_loss")), w6.record()["state"]), ((R_, "runtime_answers"), "active"))
    w5 = W()
    del w5.fake.volumes[w5.record()["sentinel"]["name"]]
    C.check("answering with the recorded ID but without its sentinel: REFUSED (C1: even with the sentinel missing)",
            (refusal(lambda: retire(w5, evidence_class="attested_loss")), w5.record()["state"]), ((R_, "runtime_answers"), "active"))
    w7 = W()
    w7.fake.script("GET", r"/volumes/", FD.status(500), times=5)
    C.check("... and the sentinel is not even consulted: an unreadable sentinel does not change the answer",
            refusal(lambda: retire(w7, evidence_class="attested_loss")), (R_, "runtime_answers"))


@case("E4b attested_loss (plan §19 C1, M3): only ENOENT / ECONNREFUSED or another daemon ID is a definite non-answer; everything else is unverified")
def _():
    import errno as _errno
    import socket as _s
    R_ = "retirement_refused"
    orig = D._Sock.connect

    def failing(exc):
        def connect(self, addr):
            raise exc
        return connect
    for label, exc in (("EACCES (permission denied)", OSError(_errno.EACCES, "Permission denied")),
                       ("EPERM", OSError(_errno.EPERM, "Operation not permitted")),
                       ("a connect timeout", _s.timeout("timed out")),
                       ("ETIMEDOUT", OSError(_errno.ETIMEDOUT, "Connection timed out")),
                       ("ENOTSOCK", OSError(_errno.ENOTSOCK, "not a socket")),
                       ("EIO", OSError(_errno.EIO, "I/O error"))):
        w = W()
        D._Sock.connect = failing(exc)
        try:
            got = refusal(lambda: retire(w, evidence_class="attested_loss"))
        finally:
            D._Sock.connect = orig
        C.check("%s: the endpoint cannot be judged: refused, runtime stays active" % label, (got, w.record()["state"]),
                ((R_, "answer_unverified"), "active"))
    w = W()
    D._Sock.connect = failing(OSError(_errno.ECONNREFUSED, "Connection refused"))
    try:
        got = refusal(lambda: retire(w, evidence_class="attested_loss"))
    finally:
        D._Sock.connect = orig
    C.check("ECONNREFUSED (nobody listens): a definite non-answer, accepted", (got, w.record()["state"]), ((None, None), "retired"))
    w = W()
    D._Sock.connect = failing(OSError(_errno.ENOENT, "No such file"))
    try:
        got = refusal(lambda: retire(w, evidence_class="attested_loss"))
    finally:
        D._Sock.connect = orig
    C.check("ENOENT at connect: a definite non-answer, accepted", (got, w.record()["state"]), ((None, None), "retired"))
    # a peer the recorded allowlist does not list is an endpoint that cannot be judged, never "gone"
    w = W()
    rec = w.record()
    rec["peers"] = [{"uid": os.geteuid() + 1, "exe": None}]
    with open(os.path.join(w.dir, "runtime.json"), "wb") as f_:
        f_.write(json.dumps(rec, sort_keys=True).encode())
    C.check("an endpoint whose peer fails verification is unverified, not a non-answer", (refusal(lambda: retire(w, evidence_class="attested_loss")), w.record()["state"]),
            ((R_, "answer_unverified"), "active"))
    # a 5xx / a timeout on a daemon that does answer
    wt = W()
    wt.fake.script("GET", r"/_ping", FD.status(503), times=5)
    C.check("a 5xx on /_ping is unverified", refusal(lambda: retire(wt, evidence_class="attested_loss")), (R_, "answer_unverified"))
    # administrative authorization and the evidence reference stay required even when the daemon is gone
    wg = W()
    wg.fake.stop()
    C.check("a vanished daemon + no authority is still refused", refusal(lambda: retire(wg, evidence_class="attested_loss", authorized_by="")),
            (R_, "missing_authorized_by"))
    C.check("a vanished daemon + no evidence reference is still refused", refusal(lambda: retire(wg, evidence_class="attested_loss", evidence_ref="")),
            (R_, "missing_evidence_ref"))
    C.check("a vanished daemon + no confirmation is still refused", refusal(lambda: retire(wg, evidence_class="attested_loss", confirm_runtime=None)),
            (R_, "confirmation_mismatch"))
    C.check("  and the runtime was never retired by any of them", wg.record()["state"], "active")
    C.check("the evidence class, once verified, is recorded as the weakest class, distinct from termination",
            retire(wg, evidence_class="attested_loss")["remaining_uncertainties"] != [], True)


@case("E5 the effects: ledger retired and audited; no further operation but the cleanup")
def _():
    w = W()
    w.fake.stop()
    r = retire(w, evidence_class="attested_loss", node_binding="nb-1", uid=501)
    rec = w.record()
    C.check("state and retirement record", (rec["state"], {k: rec["retirement"][k] for k in (
        "retirement_id", "evidence_class", "authorized_by", "evidence_ref", "evidence_digest", "uid", "node_binding")}),
            ("retired", {"retirement_id": r["retirement_id"], "evidence_class": "attested_loss", "authorized_by": "admin",
                         "evidence_ref": "ticket-7", "evidence_digest": r["evidence_digest"], "uid": 501, "node_binding": "nb-1"}))
    j = evs(w.journal(), "retired")
    C.check("journaled once with authority and class", [(e["authorized_by"], e["evidence_class"], e["retirement_id"]) for e in j],
            [("admin", "attested_loss", r["retirement_id"])])
    C.check("the report lists the remaining uncertainties", sorted(r["remaining_uncertainties"]) and len(r["remaining_uncertainties"]), 3)
    C.check("rotate_epoch refused", code_of(lambda: w.rt.rotate_epoch()), "runtime_retired")
    C.check("registering the retired runtime again refused", code_of(lambda: R.Runtime.register(
        w.state, w.rid, w.fake.path, canary_image=w.image, authorized_by="admin", **w.kw)), "ownership_mismatch")


@case("E6 retiring again: the same retirement resumes, another one is refused")
def _():
    w = W()
    w.fake.stop()
    r1 = retire(w, evidence_class="attested_loss")
    r2 = retire(w, evidence_class="attested_loss")
    C.check("same retirement id", r2["retirement_id"], r1["retirement_id"])
    C.check("one retired event", len(evs(w.journal(), "retired")), 1)
    C.check("another authority", code_of(lambda: retire(w, evidence_class="attested_loss", authorized_by="other")), "retirement_refused")
    C.check("another class", code_of(lambda: retire(w, evidence_class="state_destroyed_observed", observers=obs())), "retirement_refused")


@case("E7 a retired runtime's daemon ID is never registered again under another runtime id")
def _():
    w = W()
    retire_now(w)
    e = C.raises("a retired runtime that came back", "ownership_mismatch", lambda: R.Runtime.register(
        w.state, "rt-reborn", w.fake.path, canary_image=w.image, authorized_by="admin", **w.kw))
    C.check("  named as such", e.detail.get("reason") if e else None, "daemon_already_registered")
    C.check("  nothing was created", (os.path.exists(os.path.join(w.state, "runtimes", "rt-reborn")), len(w.fake.volumes)), (False, 1))


# ═══ F. locks (plan §8.1: rt.lock, node.lock) ════════════════════════════════════════════════════
@case("F1 rt.lock held by another handle: the wait is bounded, then timeout; nothing is sent")
def _():
    import fcntl
    w = W()
    w.fake.restart("graceful")
    fd = os.open(os.path.join(w.dir, "rt.lock"), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    n = len(mutating(w.fake))
    C.check("rotate while another process holds rt.lock", code_of(lambda: w.rt.rotate_epoch()), "timeout")
    C.check("  no request, and the waiting advanced the fake clock to T_v", (len(mutating(w.fake)) - n, w.clock.now() >= 90), (0, True))
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)
    C.true("free again: it works", w.rt.rotate_epoch() is not None)
    fd = os.open(os.path.join(w.state, "node.lock"), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    w.fake.stop()
    C.check("an admin command waits for node.lock too", code_of(lambda: retire(w, evidence_class="attested_loss")), "timeout")
    os.close(fd)


@case("F2 a replaced rt.lock is never proceeded on")
def _():
    w = W()
    w.fake.restart("graceful")
    p = os.path.join(w.dir, "rt.lock")
    os.rename(p, p + ".old")
    open(p, "w").close()
    os.chmod(p, 0o600)
    C.check("replaced lock file", code_of(lambda: w.rt.rotate_epoch()), "fs_unsafe_path")
    w2 = W()
    w2.fake.restart("graceful")
    d = w2.dir
    os.rename(d, d + ".old")
    os.makedirs(d, 0o700)
    open(os.path.join(d, "rt.lock"), "w").close()
    os.chmod(os.path.join(d, "rt.lock"), 0o600)
    C.check("replaced runtime directory", code_of(lambda: w2.rt.rotate_epoch()) in ("fs_unsafe_path",), True)


@case("F3 a mutation outside a hold (a hooked client used directly) is refused before any byte")
def _():
    w = W()
    n = len(mutating(w.fake))
    c = w.rt.client()
    C.raises_exc("create outside the ledger's hold", F.FenceViolation, lambda: c.container_create("zz", {"Image": w.image}))
    C.check("zero requests", len(mutating(w.fake)) - n, 0)


@case("F4 ledger holds: only the operation they were opened for, and the record is written only inside one")
def _():
    w = W()
    n = len(mutating(w.fake))
    c = w.rt.client()
    with w.rt._hold(["containers.create"], purpose="t"):
        C.raises_exc("another operation inside the hold", F.FenceViolation, lambda: c.container_remove("a" * 64))
    C.check("zero requests", len(mutating(w.fake)) - n, 0)
    C.raises_exc("the record outside a hold", F.FenceViolation, lambda: w.rt._write_record(w.record()))
    C.raises_exc("an operation that is not a mutating one of plan 6", F.FenceViolation, lambda: w.rt._hold(["images.inspect"]).__enter__())


# ═══ G. the store-bound section: retirement and cleanup against real WF-007 stores ═════════════════
import sqlite3  # noqa: E402

if sqlite3.sqlite_version_info < (3, 51, 3):
    if os.environ.get("WF_REQUIRE_STORE"):
        C.failed += 1
        print("  FAIL: the store section needs SQLite >= 3.51.3 (this: %s) and WF_REQUIRE_STORE is set" % sqlite3.sqlite_version)
    else:
        print("# G (store-bound section) SKIPPED: needs SQLite >= 3.51.3 (this: %s); CI sets WF_REQUIRE_STORE=1 so it "
              "cannot be skipped there. This is not a verification." % sqlite3.sqlite_version)
else:
    import forgerun_testlib as FT  # noqa: E402
    from forgerun import obligations as OB  # noqa: E402

    def store_world(w, n_stores=1):
        out = []
        for i in range(n_stores):
            sw = FT.World(os.path.join(ROOT, uniq("sw")), "w%d" % i)
            k = sw.lease()
            sw.raw_binding(k["attempt_id"], node="node-1", runtime=w.rid, digest=FT.DIGEST)
            out.append((sw, k))
        return out

    def ob(sw, k, oid, w, **over):
        raw = sw.raw()
        # a state the API only reaches through an inspector: built with the insert-state trigger dropped once
        row = FT.without_trigger(raw, "ob_insert_initial", lambda: FT.ob_insert(
            raw, k, oid, runtime_id=w.rid, daemon_id=w.rt.daemon_id, endpoint=w.rt.endpoint, **over))
        raw.close()
        return row

    def rows(sw):
        return sorted(tuple(r) for r in sw.raw().execute(
            "SELECT obligation_id, state, revision, object_id, ever_held FROM resource_obligations"))

    @case("G1 retire applies to every known store: audit row, non-terminal obligations retired, released ones untouched")
    def _():
        w = W()
        (s1, k1), (s2, k2) = store_world(w, 2)
        ob(s1, k1, "o-held", w, state="held", ever_held=1, object_id="c" * 64)
        ob(s1, k1, "o-done", w, kind="network", state="released", ever_held=1)
        ob(s2, k2, "o-open", w, kind="volume")
        w.fake.stop()
        r = w.rt.retire(authorized_by="admin", evidence_class="attested_loss", evidence_ref="t-1", confirm_runtime=w.rid,
                        stores=[s1.s, s2.s], node_binding=FT.DIGEST, uid=1000)
        C.check("both stores are in the report", sorted(sum((x["retired"] for x in r["stores"]), [])), ["o-held", "o-open"])
        C.check("states", [(a[0], a[1]) for a in rows(s1)] + [(a[0], a[1]) for a in rows(s2)],
                [("o-done", "released"), ("o-held", "retired"), ("o-open", "retired")])
        for sw in (s1, s2):
            row = sw.raw().execute("SELECT runtime_id, retirement_id, evidence_class, authorized_by, record FROM runtime_retirements").fetchall()
            C.check("one audit row per store", [(x[0], x[1], x[2], x[3]) for x in row],
                    [(w.rid, r["retirement_id"], "attested_loss", "admin")])
            rec = json.loads(row[0][4]) if row else {}
            C.check("  with uid, node binding, evidence digest and request id", (rec.get("uid"), rec.get("node_binding"),
                    rec.get("evidence_digest"), rec.get("request_id")), (1000, FT.DIGEST, r["evidence_digest"], "retire:" + r["retirement_id"]))

    @case("G2 retirement never authorizes a new attempt, resolves no effect, erases no exposure")
    def _():
        w = W()
        ((sw, k),) = store_world(w)
        ob(sw, k, "o1", w, state="held", ever_held=1, object_id="c" * 64)
        OB.record_credential_exposure(sw.s, holder=k["holder"], token=k["token"], attempt_id=k["attempt_id"],
                                      worker_obligation_id="o1", grant_name="API_KEY", source_kind="env",
                                      declared_lifetime="expiring", declared_revocation="manual",
                                      scope_note="repo, read-only", request_id="exp-1")
        raw = sw.raw()
        raw.execute("UPDATE tasks SET state = 'pending' WHERE task_id = ?", (k["task_id"],))
        effects_before = raw.execute("SELECT COUNT(*) FROM effects").fetchone()[0]
        exposures_before = raw.execute("SELECT COUNT(*) FROM credential_exposures").fetchone()[0]
        w.fake.stop()
        w.rt.retire(authorized_by="admin", evidence_class="attested_loss", evidence_ref="t", confirm_runtime=w.rid, stores=[sw.s])
        e = None
        try:
            sw.s.claim(request_id="c-new", task_id=k["task_id"], holder="w2")
        except Exception as ex:  # noqa: BLE001
            e = ex
        C.check("claim after retirement: resource_obligation_open", getattr(e, "code", None), "resource_obligation_open")
        C.check("  naming the retired obligation", [o["state"] for o in e.detail["obligations"]] if e else None, ["retired"])
        raw = sw.raw()
        C.check("the exposure is still there", raw.execute("SELECT COUNT(*) FROM credential_exposures").fetchone()[0], exposures_before)
        C.check("no effect was resolved or created", raw.execute("SELECT COUNT(*) FROM effects").fetchone()[0], effects_before)
        C.check("the retired obligation is not observed as released: state, no barrier_ref",
                raw.execute("SELECT state, barrier_ref FROM resource_obligations WHERE obligation_id='o1'").fetchone()[:], ("retired", None))

    @case("G3 a store failing mid-way: the ledger is retired, the rerun completes the rest idempotently")
    def _():
        w = W()
        (s1, k1), (s2, k2) = store_world(w, 2)
        ob(s1, k1, "o-a", w)
        ob(s2, k2, "o-b", w)
        w.fake.stop()
        s2.s.close()
        args = dict(authorized_by="admin", evidence_class="attested_loss", evidence_ref="t", confirm_runtime=w.rid)
        x = None
        try:
            w.rt.retire(stores=[s1.s, s2.s], **args)
        except Exception as ex:  # noqa: BLE001
            x = ex
        C.true("the closed store fails the command", x is not None)
        C.check("the ledger is retired anyway", w.record()["state"], "retired")
        C.check("the first store was applied", [r[1] for r in rows(s1)], ["retired"])
        from forgerun import Store
        s2b = Store.open(s2.repo, clock=s2.clock)
        r = w.rt.retire(stores=[s1.s, s2b], **args)
        C.check("the rerun applied the second and repeated the first", [r_[1] for r_ in rows(s2)], ["retired"])
        C.check("one audit row each", [sw.raw().execute("SELECT COUNT(*) FROM runtime_retirements").fetchone()[0] for sw in (s1, s2)], [1, 1])
        C.check("one ledger retirement", len(evs(w.journal(), "retired")), 1)
        s2b.close()

    # ── cleanup (plan §7.7) ──
    def census_world(fake=None, badid=False):
        w = W(fake=fake)
        (sw, k), = store_world(w)
        run, att = k["run_id"], k["attempt_id"]
        cc = T.docker_client(w.fake.path, allow_unfenced=True)
        cc.negotiate()

        def labels(role, nonce, **o):
            d = {"wf.role": role, "wf.run": run, "wf.attempt": att, "wf.nonce": nonce, "wf.runtime": w.rid}
            d.update(o)
            return d
        out = dict(w=w, sw=sw, k=k, cc=cc, labels=labels)
        out["c_id"] = cc.container_create("rec-by-id", {"Image": w.image, "Labels": labels("worker", "n-id")})["Id"]
        out["c_nonce"] = cc.container_create("rec-by-nonce", {"Image": w.image, "Labels": labels("worker", "n-nonce")})["Id"]
        out["net"] = cc.network_create({"Name": "rec-net", "Labels": labels("net", "n-net")})["Id"]
        cc.volume_create({"Name": "rec-vol", "Labels": labels("ws", "n-vol")})
        out["tomb"] = cc.container_create("tomb-1", {"Image": w.image, "Labels": labels("tombstone", "n-tomb")})["Id"]
        out["foreign"] = cc.container_create("foreign-wf", {"Image": w.image, "Labels": {"wf.role": "worker", "wf.run": "other", "wf.attempt": "x", "wf.nonce": "zzz"}})["Id"]
        out["plain"] = cc.container_create("plain", {"Image": w.image})["Id"]
        ob(sw, k, "o-id", w, state="held", ever_held=1, object_id=out["c_id"], name="rec-by-id", nonce="n-id")
        ob(sw, k, "o-nonce", w, state="unknown", ever_held=0, name="rec-by-nonce", nonce="n-nonce")
        ob(sw, k, "o-net", w, kind="network", state="unknown", name="rec-net", nonce="n-net")
        ob(sw, k, "o-vol", w, kind="volume", state="unknown", name="rec-vol", nonce="n-vol")
        ob(sw, k, "o-victim", w, kind="container", state="unknown", name="victim", nonce="n-victim")
        # objects of obligations that are NOT the retirement's to clean: another runtime's, and a released one
        out["other_rt"] = cc.container_create("other-rt", {"Image": w.image, "Labels": labels("worker", "n-other")})["Id"]
        k2 = sw.lease()
        sw.raw_binding(k2["attempt_id"], node="node-1", runtime="rt-other", digest=FT.DIGEST)
        raw = sw.raw()
        FT.without_trigger(raw, "ob_insert_initial", lambda: FT.ob_insert(
            raw, k2, "o-other", runtime_id="rt-other", daemon_id=w.rt.daemon_id, endpoint=w.rt.endpoint, state="unknown",
            name="other-rt", nonce="n-other"))
        raw.close()
        out["released"] = cc.container_create("released-ob", {"Image": w.image, "Labels": labels("worker", "n-released")})["Id"]
        # look-alikes of a recorded nonce: another run, another attempt (never this obligation's object)
        out["alike_run"] = cc.container_create("alike-run", {"Image": w.image, "Labels": labels("worker", "n-nonce", **{"wf.run": "other-run"})})["Id"]
        out["alike_att"] = cc.container_create("alike-att", {"Image": w.image, "Labels": labels("worker", "n-nonce", **{"wf.attempt": "other-att"})})["Id"]
        ob(sw, k, "o-released", w, state="released", ever_held=1, object_id=out["released"], name="released-ob", nonce="n-released")
        if badid:
            ob(sw, k, "o-badid", w, state="held", ever_held=1, object_id="not-a-hex-id", name="bad-id", nonce="n-bad")
        sw.raw_seal(k["attempt_id"])               # a tombstone exists only on a sealed attempt (plan 7.3)
        ob(sw, k, "o-tomb", w, kind="tombstone", role="tombstone", state="held", ever_held=1, name="tomb-1", nonce="n-tomb",
           guards="o-victim")
        return out

    def answer_again(x):
        """The retirement happened while the daemon was away; now it answers again (same ID). Another runtime is
        retired in the same store, so its obligation is `retired` as well - and still not this cleanup's."""
        w = x["w"]
        OB.retire_runtime(x["sw"].s, "rt-other", retirement_id="ret-other", evidence_class="attested_loss",
                          authorized_by="admin", record={}, request_id="ret-other-req")
        retire_now(w, stores=[x["sw"].s])

    @case("G4 cleanup of a retired, answering runtime removes exactly the recorded obligations' objects")
    def _():
        x = census_world()
        w, sw = x["w"], x["sw"]
        answer_again(x)
        before = rows(sw)
        ev_before = sw.raw().execute("SELECT COUNT(*) FROM journal").fetchone()[0]
        rep = w.rt.cleanup(authorized_by="admin", stores=[sw.s])
        C.check("complete", rep["complete"], True)
        gone = lambda cid: cid not in w.fake.containers  # noqa: E731
        C.check("by recorded id", gone(x["c_id"]), True)
        C.check("by nonce label", gone(x["c_nonce"]), True)
        C.check("the tombstone container (guarding a container) by its nonce label", gone(x["tomb"]), True)
        C.check("the network by nonce label", x["net"] not in w.fake.networks, True)
        C.check("the volume by name and labels", "rec-vol" not in w.fake.volumes, True)
        C.check("a WellForge-labelled object of no recorded obligation is untouched (never untracked-deleted)", x["foreign"] in w.fake.containers, True)
        C.check("an unlabelled container is untouched", x["plain"] in w.fake.containers, True)
        C.check("another runtime's retired obligation (same labels otherwise) and a released obligation are not this cleanup's",
                (x["other_rt"] in w.fake.containers, x["released"] in w.fake.containers), (True, True))
        C.check("objects with a recorded nonce but another run or attempt are not that obligation's: untouched, not ambiguity",
                (x["alike_run"] in w.fake.containers, x["alike_att"] in w.fake.containers), (True, True))
        C.check("the runtime's own sentinel and canary are untouched", (w.record()["sentinel"]["name"] in w.fake.volumes,
                w.record()["canary"]["id"] in w.fake.containers), (True, True))
        C.check("by: id for the recorded, nonce otherwise", {e["obligation_id"]: e["by"] for e in rep["entries"]},
                {"o-id": "id", "o-nonce": "nonce", "o-net": "nonce", "o-vol": "nonce", "o-tomb": "nonce", "o-victim": "nonce"})
        C.check("outcomes: removed, and absent where the object never came to exist",
                {e["obligation_id"]: e["outcome"] for e in rep["entries"]},
                {"o-id": "removed", "o-nonce": "removed", "o-net": "removed", "o-vol": "removed", "o-tomb": "removed", "o-victim": "absent"})
        C.check("each result is a recorded admin_cleanup in rt.journal", sorted((e["obligation_id"], e["outcome"]) for e in evs(w.journal(), "admin_cleanup")),
                sorted((e["obligation_id"], e["outcome"]) for e in rep["entries"]))
        C.check("it changed no obligation and wrote no store event: administrative, never an observation",
                (rows(sw), sw.raw().execute("SELECT COUNT(*) FROM journal").fetchone()[0]), (before, ev_before))
        C.check("the retired obligations are still retired (cleanup is no release evidence)",
                {r[0]: r[1] for r in rows(sw)}, dict({k_: "retired" for k_ in ("o-id", "o-nonce", "o-net", "o-vol", "o-tomb", "o-victim", "o-other")},
                     **{"o-released": "released"}))
        muts = [(r["method"], r["path"]) for r in mutating(w.fake)][-5:]
        C.check("only DELETEs by id or volume name after the registration", {m for m, _p in muts}, {"DELETE"})
        rep2 = w.rt.cleanup(authorized_by="admin", stores=[sw.s])
        C.check("a second run: everything absent, complete", (rep2["complete"], {e["outcome"] for e in rep2["entries"]}), (True, {"absent"}))

    @case("G5 cleanup refuses: not retired; another daemon ID; no authority")
    def _():
        x = census_world()
        w, sw = x["w"], x["sw"]
        n = len(mutating(w.fake))
        C.check("not retired", refusal(lambda: w.rt.cleanup(authorized_by="admin", stores=[sw.s])), ("retirement_refused", "not_retired"))
        C.check("zero mutations", len(mutating(w.fake)) - n, 0)
        answer_again(x)
        n = len(mutating(w.fake))
        C.check("a retired runtime: no authority", refusal(lambda: w.rt.cleanup(authorized_by="", stores=[sw.s])),
                ("retirement_refused", "missing_authorized_by"))
        C.check("  zero mutations", len(mutating(w.fake)) - n, 0)
        path = w.fake.path
        w.fake.stop()
        f2 = new_fake(path=path, daemon_id="somebody-else")
        C.check("another daemon behind the endpoint", code_of(lambda: w.rt.cleanup(authorized_by="admin", stores=[sw.s])), "ownership_mismatch")
        C.check("  nothing was touched", len(mutating(f2)), 0)
        f2.stop()
        C.check("daemon unreachable", code_of(lambda: w.rt.cleanup(authorized_by="admin", stores=[sw.s])), "backend_unavailable")

    @case("G6 cleanup: ambiguity and label mismatches are reported and left untouched (cleanup_incomplete)")
    def _():
        x = census_world()
        w, sw, cc = x["w"], x["sw"], x["cc"]
        dup = cc.container_create("rec-by-nonce-2", {"Image": w.image, "Labels": x["labels"]("worker", "n-nonce")})["Id"]
        w.fake.containers[x["c_id"]]["Labels"]["wf.nonce"] = "tampered"
        w.fake.containers[x["c_id"]]["Config"]["Labels"]["wf.nonce"] = "tampered"
        answer_again(x)
        e = C.raises("incomplete", "cleanup_incomplete", lambda: w.rt.cleanup(authorized_by="admin", stores=[sw.s]))
        rep = e.detail["report"] if e else {"entries": []}
        out = {en["obligation_id"]: en["outcome"] for en in rep["entries"]}
        C.check("the recorded id with foreign labels: mismatch, untouched", (out.get("o-id"), x["c_id"] in w.fake.containers), ("mismatch", True))
        C.check("two objects with the nonce: ambiguous, both untouched", (out.get("o-nonce"), x["c_nonce"] in w.fake.containers, dup in w.fake.containers),
                ("ambiguous", True, True))
        C.check("the rest was still cleaned", (out.get("o-net"), out.get("o-vol"), out.get("o-tomb")), ("removed", "removed", "removed"))
        C.check("the journal records the ambiguity too", sorted(e_["outcome"] for e_ in evs(w.journal(), "admin_cleanup") if e_["obligation_id"] in ("o-id", "o-nonce")),
                ["ambiguous", "mismatch"])

    @case("G7 cleanup: an unreadable list is no conclusion; a removal that fails is reported")
    def _():
        x = census_world()
        w, sw = x["w"], x["sw"]
        answer_again(x)
        w.fake.script("GET", r"/containers/json", FD.status(500), times=10)
        e = C.raises("incomplete", "cleanup_incomplete", lambda: w.rt.cleanup(authorized_by="admin", stores=[sw.s]))
        out = {en["obligation_id"]: en["outcome"] for en in (e.detail["report"]["entries"] if e else [])}
        C.check("the nonce lookups are inconclusive; nothing removed on a guess", (out.get("o-nonce"), x["c_nonce"] in w.fake.containers),
                ("inconclusive", True))
        C.check("the recorded id needs no list: removed", out.get("o-id"), "removed")

    class Sticky(FD.FakeDocker):
        """A daemon that answers 204 to a container removal and keeps the container."""

        def _route(self, method, path, version, query, headers, body, entry):
            if method == "DELETE" and re.fullmatch(r"/containers/[0-9a-f]{12,64}", path):
                entry["executed"] = True
                return 204, "application/json", b"", None
            return super()._route(method, path, version, query, headers, body, entry)

    @case("G8 cleanup trusts no 204: a removal the daemon only claims is verified by id and reported inconclusive")
    def _():
        sticky = Sticky(os.path.join(SOCKDIR, uniq("s")), daemon_id=uniq("daemon-"))
        sticky.start()
        FAKES.append(sticky)
        x = census_world(fake=sticky)
        w, sw = x["w"], x["sw"]
        answer_again(x)
        e = C.raises("incomplete", "cleanup_incomplete", lambda: w.rt.cleanup(authorized_by="admin", stores=[sw.s]))
        out = {en["obligation_id"]: en for en in (e.detail["report"]["entries"] if e else [])}
        C.check("the container removals were not confirmed", sorted(k_ for k_, v in out.items() if v["outcome"] == "inconclusive"),
                ["o-id", "o-nonce", "o-tomb"])
        C.check("the objects are still there", all(out[k_]["object_id"] in w.fake.containers for k_ in ("o-id", "o-nonce", "o-tomb")), True)
        C.check("the network and the volume were really removed", (out["o-net"]["outcome"], out["o-vol"]["outcome"]), ("removed", "removed"))

    @case("G9 cleanup: a recorded object id that is not a container id is a mismatch, not a request")
    def _():
        x = census_world(badid=True)
        w, sw = x["w"], x["sw"]
        answer_again(x)
        n = len(w.fake.seen())
        e = C.raises("incomplete", "cleanup_incomplete", lambda: w.rt.cleanup(authorized_by="admin", stores=[sw.s]))
        out = {en["obligation_id"]: en["outcome"] for en in (e.detail["report"]["entries"] if e else [])}
        C.check("mismatch, and the rest was cleaned", (out.get("o-badid"), out.get("o-id")), ("mismatch", "removed"))
        C.check("no request names the bad id", [r_ for r_ in w.fake.seen()[n:] if "not-a-hex-id" in r_["path"]], [])


    @case("G10 cleanup re-reads a volume's labels INSIDE the hold, immediately before the DELETE (Low #13): a swap in between is not deleted")
    def _():
        x = census_world()
        w, sw = x["w"], x["sw"]
        answer_again(x)
        orig = R.Runtime._labels_of
        calls = {"n": 0}

        def swapping(client, kind, ident):
            out = orig(client, kind, ident)
            if kind == "volume" and ident == "rec-vol":
                calls["n"] += 1
                if calls["n"] == 1:           # the first read said "ours"; now someone replaces the volume
                    w.fake.volumes["rec-vol"]["Labels"] = {"wf.role": "ws", "wf.nonce": "someone-elses"}
            return out
        R.Runtime._labels_of = staticmethod(swapping)
        try:
            e = C.raises("incomplete", "cleanup_incomplete", lambda: w.rt.cleanup(authorized_by="admin", stores=[sw.s]))
        finally:
            R.Runtime._labels_of = staticmethod(orig)
        out = {en["obligation_id"]: en["outcome"] for en in (e.detail["report"]["entries"] if e else [])}
        C.check("the volume that changed identity under the cleanup is a mismatch and was NOT deleted", (out.get("o-vol"), "rec-vol" in w.fake.volumes),
                ("mismatch", True))
        C.check("no DELETE /volumes request was sent for it", [r_ for r_ in mutating(w.fake) if r_["method"] == "DELETE" and "/volumes/rec-vol" in r_["path"]], [])
        C.check("the re-read happened inside the hold: the journal has no may_execute for the volume removal",
                [e_ for e_ in evs(w.journal(), "may_execute") if e_["op"] == "volumes.remove"], [])
        C.check("the other objects were still cleaned", (out.get("o-id"), out.get("o-net")), ("removed", "removed"))


# ── epilogue ──────────────────────────────────────────────────────────────────────────────────────
def finish():
    for f in FAKES:
        f.stop()
    T.cleanup(ROOT)
    T.cleanup(SOCKDIR)
    C.done()


finish()
