#!/usr/bin/env python3
"""forgeworker quiesce (WF-008 T7): plan §8.6 (settlement: nonce adoption, tombstones, removal by id, volume
quarantine), §8.7 (barriers: node reboot, the barrier canary observed after the controller's death; tombstone
retention; `tombstone_lost`), §8.8 (quarantine), §12 ACs 14.5 / 14.7 / 10.8 / 10.9 / 10.11, §14 (Nonce adoption,
Tombstone races, Volumes, Barriers, Sleep/wake, Interruption rows).

The unit under test is `Quiescer`: obligation rows go in (plain dicts shaped like the WF-007 rows), Settlements
come out (a finding per obligation, never a state). The Docker daemon is the T4 fake, the fence and the runtime
ledger are the real T5/T6 code, the controller is a real `Fence` in controller role whose requests the fake
withholds, delays or resets. The store-bound end-to-end protocol is the reconcile suite.

Deterministic by construction: clocks are injected (a lock wait advances a fake clock), faults are scripted on the
fake daemon and held on barriers (events), the data-root evidence is an injected reader. No test sleeps.
Standard library only (no SQLite needed). Run:
  uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-quiesce.test.py
"""
import json
import os
import sys
import tempfile
import threading
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
import fakedocker as FD  # noqa: E402

from forgeworker import dockerapi as D  # noqa: E402
from forgeworker import procid  # noqa: E402
from forgeworker import fence as F  # noqa: E402
from forgeworker import quiesce as Q  # noqa: E402
from forgeworker import runtime as R  # noqa: E402
from forgeworker.clock import Deadline, FakeClock  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-quiesce")
_wd = threading.Timer(900, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

ROOT = T.make_tmp()
SOCKDIR = os.path.realpath(tempfile.mkdtemp(prefix="fq", dir="/tmp"))   # short: sun_path limit
os.chmod(SOCKDIR, 0o700)
_n = [0]
FAKES = []
FENCES = []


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


def new_fake(**kw):
    f = FD.FakeDocker(os.path.join(SOCKDIR, uniq("s")), **kw)
    f.start()
    FAKES.append(f)
    return f


def mutating(fake):
    return [r for r in fake.seen() if r["method"] in ("POST", "PUT", "DELETE")]


def deletes(fake):
    return [r for r in fake.seen("DELETE")]


class QW:
    """One attempt's world: a fake daemon with a registered runtime, a controller fence, and a sealed verifier
    fence. Obligation rows are plain dicts (no store); the tombstone opener appends to `self.rows`."""

    def __init__(self):
        self.dir = os.path.join(ROOT, uniq("q"))
        os.makedirs(self.dir, mode=0o700)
        self.state = os.path.join(self.dir, "state")
        self.runs = os.path.join(self.dir, "runs")
        os.makedirs(self.state, mode=0o700)
        os.makedirs(self.runs, mode=0o700)
        self.rid = uniq("rt-")
        self.fake = new_fake(daemon_id=uniq("daemon-"))
        self.image = self.fake.add_image()
        self.clock = FakeClock()
        self.t = [1_800_000_000.0]
        self.dr = ["dr-1"]
        self.kw = dict(clock=self.clock, sleeper=lambda s: self.clock.advance(1.0), wall=self._wall,
                       allow_sticky=True, data_root_reader=lambda: self.dr[0], trusted_peers=T.trusted_peers())
        self.rt = R.Runtime.register(self.state, self.rid, self.fake.path, canary_image=self.image,
                                     authorized_by="admin", **self.kw)
        self.run, self.attempt = "run-1", "att-1"
        self.records = []
        self.rows = []
        self.ctl = None
        self.vf = None
        self.vc = None
        self.seal_id = None
        self.read_client = T.docker_client(self.fake.path, clock=self.clock)
        self.read_client.negotiate()
        self.opened = []

    def _wall(self):
        self.t[0] += 1.0
        return self.t[0]

    # ── the controller (an in-process Fence in controller role) ───────────────────────────────
    def controller(self):
        f = F.Fence(self.runs, self.run, self.attempt, clock=self.clock, roles=F.ProcessRoles(),
                    sleeper=lambda s: self.clock.advance(1.0), allow_sticky=True,
                    lease_reader=lambda: F.LeaseStatus(True, 10 ** 6), binding_reader=lambda: "D1",
                    node_digest="D1", daemon_epoch=lambda: "e1", continuity=lambda: self.rt.require_continuity(self.read_client))
        FENCES.append(f)
        f.become_controller()
        f.client = T.docker_client(self.fake.path, clock=self.clock, timeouts=f.timeouts, **f.hooks())
        f.client.negotiate()
        self.ctl = f
        return f

    def labels(self, nonce, role="worker", **over):
        d = {"wf.role": role, "wf.run": self.run, "wf.attempt": self.attempt, "wf.nonce": nonce,
             "wf.runtime": self.rid}
        d.update(over)
        return d

    def ctl_create(self, kind, name, nonce, labels=None):
        """The controller's create under the fence (journal: may_execute with name and nonce, then the outcome)."""
        f = self.ctl or self.controller()
        lab = self.labels(nonce) if labels is None else labels
        if kind == "container":
            fn = lambda h: f.client.container_create(name, {"Image": self.image, "Labels": lab}, deadline=h.deadline)  # noqa: E731
            op = "containers.create"
        elif kind == "network":
            fn = lambda h: f.client.network_create({"Name": name, "Labels": lab}, deadline=h.deadline)  # noqa: E731
            op = "networks.create"
        else:
            fn = lambda h: f.client.volume_create({"Name": name, "Labels": lab}, deadline=h.deadline)  # noqa: E731
            op = "volumes.create"
        return f.guarded_call(op, fn, meta={"name": name, "nonce": nonce})

    def foreign(self, name=None, labels=None):
        """An object made behind everyone's back (test setup only)."""
        c = T.docker_client(self.fake.path, allow_unfenced=True)
        c.negotiate()
        return c.container_create(name or uniq("foreign"), {"Image": self.image, "Labels": labels or {}})["Id"]

    # ── rows ──────────────────────────────────────────────────────────────────────────────────
    def row(self, kind="container", name=None, nonce=None, state="open", object_id=None, ever_held=0, role="worker",
            guards=None, revision=0):
        name = name or uniq("n-")
        r = {"obligation_id": uniq("o-"), "run_id": self.run, "task_id": "t-1", "attempt_id": self.attempt,
             "node_id": "node-1", "runtime_id": self.rid, "daemon_id": self.fake.daemon_id,
             "endpoint": "unix://" + self.fake.path, "kind": kind, "role": role, "name": name,
             "nonce": nonce or "nonce-" + name, "guards": guards, "object_id": object_id, "ever_held": ever_held,
             "state": state, "barrier_ref": None, "revision": revision, "evidence": None,
             "opened_at": "2026-12-07T09:00:00Z", "updated_at": "2026-12-07T09:00:00Z"}
        self.rows.append(r)
        return r

    def open_tomb(self, guarded, nonce):
        """The tombstone opener: what `obligations.open(kind="tombstone", guards=...)` would insert."""
        for r in self.rows:
            if r["kind"] == "tombstone" and r["guards"] == guarded["obligation_id"]:
                return r
        t = self.row("tombstone", guarded["name"], nonce, role="tombstone", guards=guarded["obligation_id"])
        self.opened.append(t["obligation_id"])
        return t

    def snapshot(self):
        return {"attempt_id": self.attempt, "run_id": self.run, "task_id": "t-1",
                "obligations": [dict(r) for r in self.rows],
                "binding": {"node_binding_digest": "D1", "runtime_id": self.rid}, "seal": {"seal_id": self.seal_id},
                "fence_counter": 1, "holder": "w"}

    # ── the verifier ──────────────────────────────────────────────────────────────────────────
    def verifier(self, dv=300, hooks=None, **fkw):
        f = F.Fence(self.runs, self.run, self.attempt, clock=self.clock, roles=F.ProcessRoles(),
                    sleeper=lambda s: self.clock.advance(1.0), allow_sticky=True,
                    verifier_deadline=Deadline(self.clock, dv), seal_recorder=lambda *a: self.records.append(a),
                    binding_reader=lambda: "D1", node_digest="D1",
                    continuity=lambda: self.rt.require_continuity(self.read_client), hooks=hooks, **fkw)
        FENCES.append(f)
        self.seal_id = f.seal(sealed_by="v", authorized_by="admin")["seal_id"]
        f.client = T.docker_client(self.fake.path, clock=self.clock, timeouts=f.timeouts, **f.hooks())
        f.client.negotiate()
        self.vf = f
        return f

    def quiescer(self, controller=None, hooks=None, opener=None, **kw):
        vf = self.vf or self.verifier()
        return Q.Quiescer(self.rt, vf.client, fence=vf, journal=vf.read_journal, seal_id=self.seal_id,
                          image=self.image, tombstone_opener=opener or self.open_tomb,
                          controller_status=controller or (lambda: Q.ControllerStatus(dead=False, detail="alive")),
                          hooks=hooks, deadline=vf.verifier_deadline, **kw)

    def settle(self, **kw):
        q = self.quiescer(**kw)
        return {s.obligation_id: s for s in q.settle(self.snapshot())}

    def get(self, kind, ident):
        """A fresh read of one daemon object; None when the daemon answers 404."""
        try:
            return {"container": self.read_client.container_inspect, "network": self.read_client.network_inspect,
                    "volume": self.read_client.volume_inspect}[kind](ident)
        except D.DockerApiError as e:
            if e.status == 404:
                return None
            raise


def finding(s):
    return None if s is None or s.finding is None else (s.finding[0], s.finding[1])


# ═══ A. nonce adoption, removal by id, never_sent (plan §8.6) ════════════════════════════════════════
@case("A1 uncertain create (executed, response withheld) + exactly one labelled object: adopted as present(id)")
def _():
    w = QW()
    w.fake.script("POST", r"/containers/create", FD.withhold("close"))
    c = w.row(name="a1", nonce="n-a1")
    e = None
    try:
        w.ctl_create("container", "a1", "n-a1")
    except WorkerError as ex:
        e = ex
    C.true("the controller saw an unknown outcome", e is not None)
    cid = w.fake.names["a1"]
    before = len(mutating(w.fake))
    r = w.settle()
    C.check("adopted: present(id) - the removal is the next round, after the store recorded the adoption",
            finding(r[c["obligation_id"]]), ("present", cid))
    C.check("nothing was removed or created by the adoption", len(mutating(w.fake)), before)
    C.true("the object is still there", w.get("container", cid) is not None)
    adopted = [x for x in w.vf.read_journal() if x.get("ev") == "adopted"]
    C.check("the adoption is journaled with the id before anything acts on it",
            [(x["name"], x["nonce"], x["object_id"]) for x in adopted], [("a1", "n-a1", cid)])


@case("A2 a held obligation: removed by its recorded id (DELETE by id, never by name), verified 404 by id")
def _():
    w = QW()
    w.ctl_create("container", "a2", "n-a2")
    cid = w.fake.names["a2"]
    c = w.row(name="a2", nonce="n-a2", state="held", object_id=cid, ever_held=1)
    r = w.settle()
    C.check("removed(id)", finding(r[c["obligation_id"]]), ("removed", cid))
    C.check("the container is gone", w.get("container", cid), None)
    d = deletes(w.fake)
    C.check("one DELETE, addressed by the 64-hex id", [x["path"].rsplit("/", 1)[-1] for x in d], [cid])
    C.check("the removal is a journaled may_execute with the object id and nonce",
            [(x["op"], x["object_id"], x["nonce"], x["role"]) for x in w.vf.read_journal()
             if x.get("ev") == "may_execute" and x.get("op") == "containers.remove"],
            [("containers.remove", cid, "n-a2", "verifier")])
    uc = T.docker_client(w.fake.path, allow_unfenced=True)
    uc.negotiate()
    C.raises_exc("a delayed start of the removed id is a 404 (FE E12 T4)", D.DockerApiError,
                 lambda: uc.container_start(cid))


@case("A3 crash after the 201 and before confirm: the open obligation is removed by that object, ends released-able (removed(id) citing the 2xx)")
def _():
    w = QW()
    c = w.row(name="a3", nonce="n-a3")          # still `open`: the controller crashed before `confirm`
    w.ctl_create("container", "a3", "n-a3")
    cid = w.fake.names["a3"]
    r = w.settle()
    s = r[c["obligation_id"]]
    C.check("removed(id)", finding(s), ("removed", cid))
    C.true("it cites the journal position of the create's 2xx outcome", isinstance(s.journal_pos, int))
    j = w.vf.read_journal()
    C.check("  the position is that outcome line", (j[s.journal_pos]["ev"], j[s.journal_pos]["op"], j[s.journal_pos]["outcome"]),
            ("outcome", "containers.create", "ok"))
    C.check("not never_sent / never_created", s.finding[0] in ("never_sent", "tombstone_established"), False)
    C.check("the object is gone", w.get("container", cid), None)


@case("A4 the same for a network")
def _():
    w = QW()
    c = w.row("network", name="a4-net", nonce="n-a4")
    nid = w.ctl_create("network", "a4-net", "n-a4")["Id"]
    r = w.settle()
    C.check("removed(id)", finding(r[c["obligation_id"]]), ("removed", nid))
    C.check("gone by id", w.get("network", nid), None)
    C.check("DELETE /networks/<id>", [x["path"].rsplit("/", 1)[-1] for x in deletes(w.fake)], [nid])


@case("A5 never_sent: no may_execute and an anchored journal (never_created), for containers and networks, never for volumes")
def _():
    w = QW()
    c = w.row(name="a5", nonce="n-a5")
    n = w.row("network", name="a5-net", nonce="n-a5n")
    before = len(mutating(w.fake))
    r = w.settle()
    C.check("container: never_sent", finding(r[c["obligation_id"]])[0], "never_sent")
    C.check("network: never_sent", finding(r[n["obligation_id"]])[0], "never_sent")
    C.true("with a journal position", isinstance(r[c["obligation_id"]].journal_pos, int))
    C.check("no Docker request was made for them", len(mutating(w.fake)), before)


@case("A6 never_sent needs a journal that can prove it: with a torn/corrupt line or no seal anchor the create is settled as unknown (tombstone), never never_sent")
def _():
    w = QW()
    c = w.row(name="a6", nonce="n-a6")
    w.ctl_create("container", "other", "n-other")
    vf = w.verifier()
    with open(os.path.join(w.runs, w.run, w.attempt, "ops.journal"), "ab") as f:
        f.write(b'{"ev":"may_execute","op":"containers.cr')          # a torn tail: it could have been this create
    res = w.quiescer().settle(w.snapshot())
    C.check("a corrupt line: a tombstone, not never_sent", sorted((s.row["kind"], s.finding[0]) for s in res),
            [("container", "tombstone_established"), ("tombstone", "created")])
    w2 = QW()
    c2 = w2.row(name="a6b", nonce="n-a6b")
    w2.verifier()
    jp = os.path.join(w2.runs, w2.run, w2.attempt, "ops.journal")
    with open(jp, "wb") as f:
        f.write(b"")                                                 # a journal with the seal lines gone
    res2 = w2.quiescer().settle(w2.snapshot())
    C.check("no seal anchor: a tombstone, not never_sent", sorted((s.row["kind"], s.finding[0]) for s in res2),
            [("container", "tombstone_established"), ("tombstone", "created")])
    C.check("no never_sent anywhere", [s.finding[0] for s in res + res2 if s.finding[0] == "never_sent"], [])
    vf.close()


@case("A7 foreign and look-alike objects: untouched, ownership_mismatch, never removed")
def _():
    # one world per case keeps the journal evidence exact: the controller's create FAILED (500, nothing executed)
    # and a look-alike holds the name or carries the nonce
    for label, mk in (("same name, no labels", lambda ww, r: ww.foreign(r["name"])),
                      ("same name, other labels", lambda ww, r: ww.foreign(r["name"], {"wf.role": "worker", "wf.nonce": "zzz", "wf.run": "x"})),
                      ("our nonce, other run", lambda ww, r: ww.foreign("else-1", ww.labels(r["nonce"], **{"wf.run": "other-run"}))),
                      ("our nonce, other attempt", lambda ww, r: ww.foreign("else-2", ww.labels(r["nonce"], **{"wf.attempt": "other"})))):
        ww = QW()
        ww.fake.script("POST", r"/containers/create", FD.status(500))
        row = ww.row(name="look-alike", nonce="n-look")
        try:
            ww.ctl_create("container", "look-alike", "n-look")
        except Exception:  # noqa: BLE001
            pass
        fid = mk(ww, row)
        before = len(mutating(ww.fake))
        s = ww.settle()[row["obligation_id"]]
        C.check("%s: inconclusive" % label, finding(s), ("inconclusive", "ownership_mismatch"))
        C.check("  code", s.code, "ownership_mismatch")
        C.check("  nothing sent to the daemon", len(mutating(ww.fake)), before)
        C.true("  the foreign object is still there", ww.get("container", fid) is not None)


@case("A12 an unknown obligation whose object id is recorded (continuity was lost) is removed by that id like a held one")
def _():
    w = QW()
    w.ctl_create("container", "a12", "n-a12")
    cid = w.fake.names["a12"]
    r = w.row(name="a12", nonce="n-a12", state="unknown", object_id=cid, ever_held=1, revision=2)
    s = w.settle()[r["obligation_id"]]
    C.check("removed(id), cited by the recorded id", (finding(s), w.get("container", cid)), (("removed", cid), None))


@case("A13 the post-removal read decides: an unreadable answer (500) is no conclusion, never 'gone'")
def _():
    w = QW()
    w.ctl_create("container", "a13", "n-a13")
    cid = w.fake.names["a13"]
    r = w.row(name="a13", nonce="n-a13", state="held", object_id=cid, ever_held=1)
    w.verifier()
    w.fake.script("GET", r"/containers/" + cid + r"/json", FD.status(500), times=1, skip=1)    # the 1st read is the pre-check
    s = w.quiescer().settle(w.snapshot())[0]
    C.check("inconclusive", finding(s)[0], "inconclusive")
    w.fake.script("GET", r"/containers/" + cid + r"/json", FD.status(500), times=20)
    C.true("still not concluded while it cannot be read", w.quiescer().settle(w.snapshot())[0].finding[0] == "inconclusive")


@case("A14 a create is matched by op, name AND nonce: another obligation's create of the same name does not make this one 'sent'")
def _():
    w = QW()
    w.ctl_create("container", "shared-name", "n-other")               # somebody else's request, same name, other nonce
    r = w.row(name="shared-name", nonce="n-mine")                     # this obligation never sent anything
    s = w.settle()[r["obligation_id"]]
    C.check("never_sent: the journal has no create of ITS nonce, whatever happened to the name", finding(s)[0], "never_sent")


@case("A15 a same-run, same-attempt object under our name but another nonce is a look-alike, not ours; and a second object carrying our nonce in another run makes adoption ambiguous")
def _():
    w = QW()
    w.fake.script("POST", r"/containers/create", FD.withhold("close"))
    r = w.row(name="a15", nonce="n-a15")
    try:
        w.ctl_create("container", "a15", "n-a15")
    except WorkerError:
        pass
    w.foreign("a15-twin", w.labels("n-a15", **{"wf.run": "other-run"}))      # carries OUR nonce, another run
    s = w.settle()[r["obligation_id"]]
    C.check("ambiguous: ownership_mismatch, nothing removed or adopted", (finding(s), deletes(w.fake)), (("inconclusive", "ownership_mismatch"), []))
    w = QW()
    r = w.row(name="a15b", nonce="n-a15b")
    w.fake.script("POST", r"/containers/create", FD.status(500))
    try:
        w.ctl_create("container", "a15b", "n-a15b")
    except Exception:  # noqa: BLE001
        pass
    w.foreign("a15b", w.labels("another-nonce"))                       # our run, our attempt, our name, OTHER nonce
    s = w.settle()[r["obligation_id"]]
    C.check("same run and attempt but another nonce: not ours", (finding(s), deletes(w.fake)), (("inconclusive", "ownership_mismatch"), []))


@case("A15c I12b legacy shared nonce: a create whose answer was lost, and a SECOND container of the same run and attempt on the same nonce (a pre-fix pod) -> ownership_mismatch, blocks; nothing adopted or removed")
def _():
    for other_role in ("sandbox", "worker"):
        w = QW()
        w.fake.script("POST", r"/containers/create", FD.withhold("close"))
        r = w.row(name="a15c-%s" % other_role, nonce="n-shared-%s" % other_role)
        try:
            w.ctl_create("container", "a15c-%s" % other_role, "n-shared-%s" % other_role)
        except WorkerError:
            pass
        twin = w.foreign("a15c-%s-twin" % other_role, w.labels("n-shared-%s" % other_role, role=other_role))   # same run, attempt, nonce
        s_ = w.settle()[r["obligation_id"]]
        C.check("legacy pod (twin role %s): ownership_mismatch, inconclusive - the obligation blocks" % other_role,
                (finding(s_), s_.code), (("inconclusive", "ownership_mismatch"), "ownership_mismatch"))
        C.check("legacy pod (twin role %s): nothing adopted, nothing removed, the twin untouched" % other_role,
                (deletes(w.fake), w.get("container", twin) is not None), ([], True))


@case("A12b an unknown obligation with a recorded id whose create the journal never saw (made behind the controller's back) is removed, never never_sent")
def _():
    w = QW()
    cid = w.foreign("a12b", w.labels("n-a12b"))                       # ours by labels, but no may_execute in any journal
    r = w.row(name="a12b", nonce="n-a12b", state="unknown", object_id=cid, ever_held=1, revision=2)
    s = w.settle()[r["obligation_id"]]
    C.check("removed(id): a recorded id outranks the journal's silence", (finding(s), w.get("container", cid)), (("removed", cid), None))


@case("A8 a recorded id whose object is not ours (labels differ) is left alone")
def _():
    w = QW()
    fid = w.foreign("not-ours", {"wf.role": "worker"})
    c = w.row(name="a8", nonce="n-a8", state="held", object_id=fid, ever_held=1)
    s = w.settle()[c["obligation_id"]]
    C.check("inconclusive ownership_mismatch", (finding(s), s.code), (("inconclusive", "ownership_mismatch"), "ownership_mismatch"))
    C.check("no DELETE", deletes(w.fake), [])
    C.true("still there", w.get("container", fid) is not None)


@case("A9 a list that cannot be trusted (malformed, oversize, reset) is no conclusion: no tombstone, no never_sent, nothing sent")
def _():
    for label, fault in (("malformed", FD.malformed_json()), ("oversize", FD.oversize_body(9 * 1024 * 1024)),
                         ("reset", FD.reset_mid_response())):
        w = QW()
        w.fake.script("POST", r"/containers/create", FD.withhold("close"))
        c = w.row(name="a9", nonce="n-a9")
        try:
            w.ctl_create("container", "a9", "n-a9")
        except WorkerError:
            pass
        w.vf = None
        w.verifier()
        w.fake.script("GET", r"/containers/json", fault, times=2)
        before = len(mutating(w.fake))
        s = w.settle()[c["obligation_id"]]
        C.check("%s list: inconclusive" % label, s.finding[0] if s.finding else None, "inconclusive")
        C.check("  nothing sent (no tombstone from an unreadable list)", len(mutating(w.fake)), before)
        C.check("  no tombstone obligation opened", w.opened, [])


@case("A10 removal with an unknown outcome is settled by reading, then retried once; a daemon that keeps failing is no conclusion")
def _():
    w = QW()
    w.ctl_create("container", "a10", "n-a10")
    cid = w.fake.names["a10"]
    c = w.row(name="a10", nonce="n-a10", state="held", object_id=cid, ever_held=1)
    w.fake.script("DELETE", r"/containers/" + cid, FD.withhold("close"))      # executed, response lost
    s = w.settle()[c["obligation_id"]]
    C.check("executed + lost response: re-read shows 404 -> removed", finding(s), ("removed", cid))
    C.check("exactly one DELETE was needed", len(deletes(w.fake)), 1)
    w = QW()
    w.ctl_create("container", "a10b", "n-a10b")
    cid = w.fake.names["a10b"]
    c = w.row(name="a10b", nonce="n-a10b", state="held", object_id=cid, ever_held=1)
    w.fake.script("DELETE", r"/containers/" + cid, FD.status(500), times=1)    # error, not executed
    s = w.settle()[c["obligation_id"]]
    C.check("a 500 then a retry that works", finding(s), ("removed", cid))
    C.check("two DELETEs", len(deletes(w.fake)), 2)
    w = QW()
    w.ctl_create("container", "a10c", "n-a10c")
    cid = w.fake.names["a10c"]
    c = w.row(name="a10c", nonce="n-a10c", state="held", object_id=cid, ever_held=1)
    w.fake.script("DELETE", r"/containers/" + cid, FD.status(500), times=5)
    s = w.settle()[c["obligation_id"]]
    C.check("it keeps failing: inconclusive, the object is still there", (finding(s), w.get("container", cid) is not None),
            (("inconclusive", "removal_unverified"), True))


@case("A11 a 404 is not enough on its own: the daemon must still be the recorded one when the verification is concluded")
def _():
    w = QW()
    w.ctl_create("container", "a11", "n-a11")
    cid = w.fake.names["a11"]
    c = w.row(name="a11", nonce="n-a11", state="held", object_id=cid, ever_held=1)

    class Swap:
        def point(self, name):
            if name == "removed.before_verify":
                w.fake.daemon_id = "another-daemon"          # the daemon was replaced between the DELETE and the read
    s = w.settle(hooks=Swap())[c["obligation_id"]]
    C.check("no conclusion from a 404 of another daemon", (finding(s)[0], s.code), ("inconclusive", "continuity_lost"))


# ═══ B. tombstones: container and network (plan §8.6 table, FE E12) ═════════════════════════════════
def lost_create(w, kind, name, nonce):
    """The controller's create reached the daemon as bytes the daemon never executed (reset before the body):
    an `unknown` outcome and nothing created."""
    if kind == "container":
        w.fake.script("POST", r"/containers/create", FD.reset_before_request_body())
    else:
        w.fake.script("POST", r"/networks/create", FD.reset_before_request_body())
    try:
        w.ctl_create(kind, name, nonce)
    except WorkerError:
        pass


def late_original(w, kind, name, nonce):
    """The original request, delivered late: the same create, once the tombstone exists."""
    c = T.docker_client(w.fake.path, allow_unfenced=True)
    c.negotiate()
    if kind == "container":
        return c.container_create(name, {"Image": w.image, "Labels": w.labels(nonce)})
    return c.network_create({"Name": name, "Labels": w.labels(nonce)})


@case("B1 unknown create, nothing found: a tombstone with the same name; the original can never be created (409)")
def _():
    w = QW()
    c = w.row(name="b1", nonce="n-b1")
    lost_create(w, "container", "b1", "n-b1")
    w.verifier()
    res = w.quiescer().settle(w.snapshot())
    C.check("two findings, the tombstone's first", [(s.row["kind"], s.finding[0]) for s in res],
            [("tombstone", "created"), ("container", "tombstone_established")])
    t = w.rows[-1]
    tid = res[0].finding[1]
    C.check("the tombstone obligation was opened by the verifier, guarding the original",
            (t["kind"], t["guards"], t["name"], t["role"]), ("tombstone", c["obligation_id"], "b1", "tombstone"))
    C.check("the guarded obligation cites that tombstone", res[1].finding, ("tombstone_established", t["obligation_id"]))
    info = w.get("container", tid)
    C.check("the tombstone holds the original's name", w.fake.names.get("b1"), tid)
    C.check("labels: role tombstone, run, attempt and ITS OWN nonce",
            {k: info["Config"]["Labels"].get(k) for k in ("wf.role", "wf.run", "wf.attempt", "wf.nonce")},
            {"wf.role": "tombstone", "wf.run": w.run, "wf.attempt": w.attempt, "wf.nonce": t["nonce"]})
    C.check("Cmd [true], pinned image, never started", (info["Config"]["Cmd"], info["Image"], info["State"]["Running"]),
            (["true"], w.image, False))
    hc = info["HostConfig"]
    C.check("no mounts, no caps, no network", (hc.get("Binds"), hc.get("CapAdd"), hc.get("NetworkMode")), (None, None, "none"))
    C.check("the pinned image was inspected just before the create",
            [r["path"] for r in w.fake.seen("GET", r"/images/")][-1].endswith(w.image + "/json"), True)
    e = None
    try:
        late_original(w, "container", "b1", "n-b1")
    except D.DockerApiError as ex:
        e = ex
    C.check("the delayed original request is a 409", e.status if e else None, 409)
    C.check("and no object of the original's nonce exists", [x for x in w.fake.containers.values()
            if x["Labels"].get("wf.nonce") == "n-b1"], [])


@case("B2 a network tombstone is Internal, labelled, never connected to any container; the original is a 409 too")
def _():
    w = QW()
    c = w.row("network", name="b2-net", nonce="n-b2")
    lost_create(w, "network", "b2-net", "n-b2")
    w.verifier()
    res = w.quiescer().settle(w.snapshot())
    C.check("findings", [(s.row["kind"], s.finding[0]) for s in res],
            [("tombstone", "created"), ("network", "tombstone_established")])
    n = w.fake.networks[res[0].finding[1]]
    C.check("Internal, role tombstone, no containers", (n["Internal"], n["Labels"]["wf.role"], n["Containers"], n["Name"]),
            (True, "tombstone", {}, "b2-net"))
    e = None
    try:
        late_original(w, "network", "b2-net", "n-b2")
    except D.DockerApiError as ex:
        e = ex
    C.check("the delayed original network create is a 409", e.status if e else None, 409)


@case("B3 a tombstone create whose answer is lost is found again by ITS nonce, never created twice")
def _():
    w = QW()
    c = w.row(name="b3", nonce="n-b3")
    lost_create(w, "container", "b3", "n-b3")
    w.verifier()
    w.fake.script("POST", r"/containers/create", FD.withhold("close"))
    res = w.quiescer().settle(w.snapshot())
    C.check("still established", [(s.row["kind"], s.finding[0]) for s in res],
            [("tombstone", "created"), ("container", "tombstone_established")])
    C.check("one container on the name", [x["Name"] for x in w.fake.containers.values() if x["Name"] == "/b3"], ["/b3"])


@case("B4 an earlier tombstone (its obligation open, the create already done): the 409 is read by labels and adopted")
def _():
    w = QW()
    c = w.row(name="b4", nonce="n-b4")
    lost_create(w, "container", "b4", "n-b4")
    w.verifier()
    q = w.quiescer()
    first = q.settle(w.snapshot())
    tid = first[0].finding[1]
    # the commit was rejected: both rows are still open
    again = w.quiescer().settle(w.snapshot())
    C.check("the same tombstone object is the answer", [(s.row["kind"], s.finding) for s in again],
            [("tombstone", ("created", tid)), ("container", ("tombstone_established", w.rows[-1]["obligation_id"]))])
    C.check("still exactly one tombstone obligation and one container", (len([r for r in w.rows if r["kind"] == "tombstone"]),
            len([x for x in w.fake.containers.values() if x["Name"] == "/b4"])), (1, 1))


@case("B5 the original appears between the adoption and the tombstone create: the 409 names the ORIGINAL, adopted for removal by id")
def _():
    w = QW()
    c = w.row(name="b5", nonce="n-b5")
    lost_create(w, "container", "b5", "n-b5")
    w.verifier()
    box = {}

    class Land:
        def point(self, name):
            if name == "tombstone.before_create":
                box["id"] = late_original(w, "container", "b5", "n-b5")["Id"]
    res = w.quiescer(hooks=Land()).settle(w.snapshot())
    guarded = [s for s in res if s.row["kind"] == "container"]
    C.check("present(original id): adopted, removed in the next round", [s.finding for s in guarded], [("present", box["id"])])
    C.check("no tombstone finding (the tombstone was never created)", [s for s in res if s.row["kind"] == "tombstone"], [])
    C.check("the original is untouched", w.get("container", box["id"]) is not None, True)


def commit_held(c, oid):
    """What the store does with `present(oid)`: the guarded obligation is held with its object id."""
    c.update(state="held", object_id=oid, ever_held=1, revision=c["revision"] + 1)


def tomb_of(w, c):
    return [r for r in w.rows if r["kind"] == "tombstone" and r["guards"] == c["obligation_id"]][0]


def unused_world(kind="container", name="u1"):
    """B5's world, committed after round 1: the 409 named the original, which is now `held`; the tombstone row is `open`."""
    w = QW()
    c = w.row(kind=kind, name=name, nonce="n-" + name)
    lost_create(w, kind, name, "n-" + name)
    w.verifier()
    box = {}

    class Land:
        def point(self, hp):
            if hp == "tombstone.before_create":
                box["id"] = late_original(w, kind, name, "n-" + name)["Id"]
    res = w.quiescer(hooks=Land()).settle(w.snapshot())
    assert [s.finding for s in res if s.row["kind"] == kind] == [("present", box["id"])], res
    commit_held(c, box["id"])
    return w, c, box["id"]


def released_unused_world(kind="container", name="u1"):
    """unused_world, one pass later (r2 N4): the guarded original was removed and committed `released`; only then
    may its tombstone be `unused`."""
    w, c, oid = unused_world(kind, name)
    res = w.quiescer().settle(w.snapshot())
    assert [finding(s) for s in res if s.row["kind"] == kind] == [("removed", oid)], res
    c.update(state="released", revision=c["revision"] + 1)
    return w, c, oid


@case("B5b C2: round 2 - the tombstone whose create the 409 refused is `unused` (create_refused_name_taken), proven from the journal, never `removed`")
def _():
    for kind in ("container", "network"):
        w, c, oid = released_unused_world(kind, "u-" + kind)
        tomb = tomb_of(w, c)
        j = w.vf.read_journal()
        pos409 = [i for i, e in enumerate(j) if e.get("ev") == "outcome" and e.get("status") == 409]
        res = w.quiescer().settle(w.snapshot())
        ts = [s for s in res if s.row["obligation_id"] == tomb["obligation_id"]]
        C.check("%s: exactly one finding for the tombstone, tombstone_unused" % kind, [finding(s)[0] for s in ts], ["tombstone_unused"])
        arg = ts[0].finding[1] if ts else {}
        C.check("  the closed argument: basis, guarded, journal_pos (the 409 outcome line), operations_concluded, conflicting_id",
                (sorted(arg), arg.get("basis"), arg.get("guarded"), arg.get("operations_concluded"), arg.get("conflicting_id"),
                 arg.get("journal_pos") == pos409[-1]),
                (["basis", "conflicting_id", "guarded", "journal_pos", "operations_concluded"], "create_refused_name_taken",
                 c["obligation_id"], True, oid, True))
        C.check("  journal_pos is also the settlement's", ts[0].journal_pos, arg.get("journal_pos"))
        C.check("  (a container 409 carries the object it named on its outcome line)", j[pos409[-1]].get("conflict_id") if kind == "container" else None,
                oid if kind == "container" else None)
        C.check("  the guarded original is already released: no further finding for it", [finding(s) for s in res if s.row["kind"] == kind], [])
        C.check("  no tombstone object was ever created: nothing to remove, no barrier needed",
                [x for x in list(w.fake.containers.values()) + list(w.fake.networks.values())
                 if (x.get("Labels") or {}).get("wf.role") == "tombstone"], [])


@case("B5c C2: `unused` needs EVERY operation of the tombstone's create concluded as a refusal - anything else keeps the tombstone open")
def _():
    # (a) a may_execute of the tombstone's create with no outcome at all (a crash after journaling it)
    w, c, oid = released_unused_world()
    tomb = tomb_of(w, c)
    jp = os.path.join(w.runs, w.run, w.attempt, "ops.journal")
    with open(jp, "ab") as j:
        j.write(json.dumps({"ev": "may_execute", "op": "containers.create", "name": c["name"], "nonce": tomb["nonce"], "hold": 99999,
                            "role": "verifier"}).encode() + b"\n")
    res = w.quiescer().settle(w.snapshot())
    C.check("an unconcluded create (may_execute without an outcome): no tombstone_unused",
            [finding(s) for s in res if s.row["obligation_id"] == tomb["obligation_id"]], [])
    # (b) an outcome that is `unknown` (the answer was lost: the create may have executed)
    w, c, oid = released_unused_world()
    tomb = tomb_of(w, c)
    with open(os.path.join(w.runs, w.run, w.attempt, "ops.journal"), "ab") as j:
        j.write(json.dumps({"ev": "may_execute", "op": "containers.create", "name": c["name"], "nonce": tomb["nonce"], "hold": 99998,
                            "role": "verifier"}).encode() + b"\n")
        j.write(json.dumps({"ev": "outcome", "op": "containers.create", "outcome": "unknown", "hold": 99998, "sent": True}).encode() + b"\n")
    res = w.quiescer().settle(w.snapshot())
    C.check("a create whose outcome is unknown could still have been executed: no tombstone_unused",
            [finding(s) for s in res if s.row["obligation_id"] == tomb["obligation_id"] and finding(s) and finding(s)[0] == "tombstone_unused"], [])
    # (c) a 2xx for the tombstone's create: the tombstone exists (or existed), it is not unused
    w, c, oid = released_unused_world()
    tomb = tomb_of(w, c)
    with open(os.path.join(w.runs, w.run, w.attempt, "ops.journal"), "ab") as j:
        j.write(json.dumps({"ev": "may_execute", "op": "containers.create", "name": c["name"], "nonce": tomb["nonce"], "hold": 99997,
                            "role": "verifier"}).encode() + b"\n")
        j.write(json.dumps({"ev": "outcome", "op": "containers.create", "outcome": "ok", "hold": 99997, "sent": True}).encode() + b"\n")
    res = w.quiescer().settle(w.snapshot())
    C.check("a 2xx for the tombstone's create: not unused",
            [finding(s) for s in res if s.row["obligation_id"] == tomb["obligation_id"] and finding(s) and finding(s)[0] == "tombstone_unused"], [])
    # (d) the guarded obligation is not (yet) held or released in the store: the evidence is not there
    w, c, oid = released_unused_world()
    c.update(state="unknown", object_id=None, ever_held=0)
    res = w.quiescer().settle(w.snapshot())
    C.check("the guarded obligation is not settled in the store: no tombstone_unused",
            [finding(s) for s in res if s.row["obligation_id"] == tomb_of(w, c)["obligation_id"] and finding(s) and finding(s)[0] == "tombstone_unused"], [])
    # (e) the 409 names ANOTHER object than the guarded obligation's recorded one
    w, c, oid = released_unused_world()
    c["object_id"] = "f" * 64
    res = w.quiescer().settle(w.snapshot())
    C.check("the recorded object is not the one the refusal named: no tombstone_unused",
            [finding(s) for s in res if s.row["obligation_id"] == tomb_of(w, c)["obligation_id"] and finding(s) and finding(s)[0] == "tombstone_unused"], [])
    # (f) a torn / corrupt journal proves nothing
    w, c, oid = released_unused_world()
    with open(os.path.join(w.runs, w.run, w.attempt, "ops.journal"), "ab") as j:
        j.write(b'{"ev": "may_exe')
    res = w.quiescer().settle(w.snapshot())
    C.check("a journal with a corrupt line: operations_concluded cannot be established, no tombstone_unused",
            [finding(s) for s in res if s.row["obligation_id"] == tomb_of(w, c)["obligation_id"] and finding(s) and finding(s)[0] == "tombstone_unused"], [])


@case("B5c2 r2 N2: the `unused` proof is read under ops.lock immediately before it is emitted, never from the pass's earlier snapshot")
def _():
    w, c, oid = released_unused_world()
    tomb = tomb_of(w, c)
    jp = os.path.join(w.runs, w.run, w.attempt, "ops.journal")
    reads = {"n": 0, "held": []}
    inner = w.vf.read_journal

    def stale_then_race():
        """The pass's own read (no lock) returns a journal that proves `unused`; then a second verifier appends a create of
        the tombstone with no outcome (it may still be in flight)."""
        reads["n"] += 1
        reads["held"].append(w.vf._hold is not None)
        out = inner()
        if reads["n"] == 1:
            with open(jp, "ab") as j:
                j.write(json.dumps({"ev": "may_execute", "op": "containers.create", "name": c["name"], "nonce": tomb["nonce"],
                                    "hold": 77777, "role": "verifier"}).encode() + b"\n")
        return out
    q = Q.Quiescer(w.rt, w.vf.client, fence=w.vf, journal=stale_then_race, seal_id=w.seal_id, image=w.image,
                   tombstone_opener=w.open_tomb, controller_status=lambda: Q.ControllerStatus(dead=False, detail="alive"),
                   deadline=w.vf.verifier_deadline)
    w.vf.read_journal = stale_then_race
    res = q.settle(w.snapshot())
    C.check("a create appended after the pass's first read but before the proof: no tombstone_unused",
            [finding(s) for s in res if s.row["obligation_id"] == tomb["obligation_id"] and finding(s)], [])
    C.check("  the proof's read happened inside an ops.lock hold (the pass's first read did not)", reads["held"][:2], [False, True])


@case("B5d C2: create_never_sent - the guarded create was never sent and no create of the tombstone ever was: the opened tombstone is `unused`")
def _():
    w = QW()
    c = w.row(name="u2", nonce="n-u2", state="never_created")
    w.verifier()
    t = w.row("tombstone", "u2", "tomb-nonce", role="tombstone", guards=c["obligation_id"])      # opened by an earlier pass that died
    res = w.quiescer().settle(w.snapshot())
    ts = [s for s in res if s.row["obligation_id"] == t["obligation_id"]]
    arg = ts[0].finding[1] if ts and ts[0].finding else {}
    anchor = [i for i, e in enumerate(w.vf.read_journal()) if e.get("ev") == "seal.written" and e.get("seal_id") == w.seal_id]
    C.check("tombstone_unused with the never-sent basis, anchored at the seal line",
            (finding(ts[0])[0] if ts and ts[0].finding else None, sorted(arg), arg.get("basis"), arg.get("guarded"), arg.get("operations_concluded"),
             arg.get("journal_pos") == anchor[0]),
            ("tombstone_unused", ["basis", "guarded", "journal_pos", "operations_concluded"], "create_never_sent", c["obligation_id"], True, True))
    C.check("a guarded `released` obligation qualifies as well", True, True)
    w2 = QW()
    c2 = w2.row(name="u3", nonce="n-u3", state="released", object_id="a" * 64, ever_held=1)
    w2.verifier()
    t2 = w2.row("tombstone", "u3", "tomb-nonce-3", role="tombstone", guards=c2["obligation_id"])
    r2 = [s for s in w2.quiescer().settle(w2.snapshot()) if s.row["obligation_id"] == t2["obligation_id"]]
    C.check("  released guarded + no tombstone create ever sent: unused", [finding(s)[0] for s in r2 if s.finding], ["tombstone_unused"])
    # negatives
    w3 = QW()
    c3 = w3.row(name="u4", nonce="n-u4", state="unknown")
    w3.verifier()
    t3 = w3.row("tombstone", "u4", "tomb-nonce-4", role="tombstone", guards=c3["obligation_id"])
    res = w3.quiescer().settle(w3.snapshot())
    C.check("the guarded obligation is still unknown: the tombstone is NOT unused (it may be needed)",
            [finding(s) for s in res if s.row["obligation_id"] == t3["obligation_id"] and finding(s) and finding(s)[0] == "tombstone_unused"], [])
    w4 = QW()
    c4 = w4.row(name="u5", nonce="n-u5", state="never_created")
    w4.verifier()
    t4 = w4.row("tombstone", "u5", "tomb-nonce-5", role="tombstone", guards=c4["obligation_id"])
    with open(os.path.join(w4.runs, w4.run, w4.attempt, "ops.journal"), "ab") as j:
        j.write(json.dumps({"ev": "may_execute", "op": "containers.create", "name": "u5", "nonce": "tomb-nonce-5", "hold": 5,
                            "role": "verifier"}).encode() + b"\n")
    res = w4.quiescer().settle(w4.snapshot())
    C.check("a create of the tombstone WAS issued (may_execute, no outcome): never_sent cannot be claimed",
            [finding(s) for s in res if s.row["obligation_id"] == t4["obligation_id"] and finding(s) and finding(s)[0] == "tombstone_unused"], [])
    w5 = QW()
    c5 = w5.row(name="u6", nonce="n-u6", state="never_created")
    w5.verifier()
    t5 = w5.row("tombstone", "u6", "tomb-nonce-6", role="tombstone", guards=c5["obligation_id"])
    with open(os.path.join(w5.runs, w5.run, w5.attempt, "ops.journal"), "ab") as j:
        j.write(b'{"ev": "may_exe')
    res = w5.quiescer().settle(w5.snapshot())
    C.check("a torn journal: the anchor proves nothing, not unused",
            [finding(s) for s in res if s.row["obligation_id"] == t5["obligation_id"] and finding(s) and finding(s)[0] == "tombstone_unused"], [])
    w6 = QW()
    c6 = w6.row(name="u7", nonce="n-u7", state="never_created")
    w6.verifier()
    t6 = w6.row("tombstone", "u7", "tomb-nonce-7", role="tombstone", guards=c6["obligation_id"], state="unknown")
    res = w6.quiescer().settle(w6.snapshot())
    C.check("an `unknown` tombstone with the same proof is also unused",
            [finding(s)[0] for s in res if s.row["obligation_id"] == t6["obligation_id"] and finding(s)], ["tombstone_unused"])


def forged_world(outcome, *, adopted="after", gstate="held", conflict="same", anchor_ok=True):
    """The tombstone proof in isolation: a journal written line by line (the fence's own appends where it can be, raw lines where the
    scenario needs a refusal the daemon would not give), so each requirement of `_unused_proof` can fail ON ITS OWN."""
    w = QW()
    oid = "e" * 64
    c = w.row(name="fw", nonce="n-fw", state=gstate, object_id=oid,         # the id is recorded in EVERY state: only the state differs
              ever_held=1 if gstate in ("held", "released") else 0)
    t = w.row("tombstone", "fw", "tomb-nonce-fw", role="tombstone", guards=c["obligation_id"])
    w.verifier()
    jp = os.path.join(w.runs, w.run, w.attempt, "ops.journal")

    def adopt_line():
        w.vf.journal_event("adopted", name="fw", nonce="n-fw", object_id=oid, obligation=c["obligation_id"])

    def raw_lines():
        with open(jp, "ab") as j:
            j.write(json.dumps({"ev": "may_execute", "op": "containers.create", "name": "fw", "nonce": "tomb-nonce-fw", "hold": 4242,
                                "role": "verifier"}).encode() + b"\n")
            if outcome is not None:
                o = dict(outcome, ev="outcome", op="containers.create", hold=4242)
                if conflict == "other":
                    o["conflict_id"] = "d" * 64
                elif conflict == "same":
                    o["conflict_id"] = oid
                j.write(json.dumps(o).encode() + b"\n")
    if adopted == "before":
        adopt_line()
    raw_lines()
    if adopted == "after":
        adopt_line()
    q = w.quiescer()
    if not anchor_ok:
        q.seal_id = "some-other-seal"
    res = q.settle(w.snapshot())
    return [s for s in res if s.row["obligation_id"] == t["obligation_id"] and finding(s) and finding(s)[0] == "tombstone_unused"]


@case("B5e C2 each requirement of the proof fails ON ITS OWN (forged journal, one fact wrong at a time)")
def _():
    ok = {"outcome": "error", "status": 409}
    C.check("control: a refused create (409 naming the original), the original adopted after it, the guarded released: unused",
            len(forged_world(ok, gstate="released")), 1)
    C.check("control: the guarded released (the only settled state with a resource)", len(forged_world(ok, gstate="released")), 1)
    C.check("r2 N4: the guarded obligation still `held` (it may yet go unknown): not unused", len(forged_world(ok, gstate="held")), 0)
    for label, kw in (("an outcome that is `unknown`", dict(outcome={"outcome": "unknown"})),
                      ("an outcome that is `ok` (2xx)", dict(outcome={"outcome": "ok"})),
                      ("an error that is not a 409 (a 500)", dict(outcome={"outcome": "error", "status": 500})),
                      ("a 409 that names ANOTHER object than the recorded one", dict(outcome=ok, conflict="other")),
                      ("no outcome line at all", dict(outcome=None)),
                      ("the original adopted BEFORE the refusal, not after it", dict(outcome=ok, adopted="before")),
                      ("the original never adopted", dict(outcome=ok, adopted="none")),
                      ("the guarded obligation `unknown` (nothing recorded)", dict(outcome=ok, gstate="unknown")),
                      ("the guarded obligation `open`", dict(outcome=ok, gstate="open"))):
        C.check("%s: not unused" % label, len(forged_world(**kw)), 0)
    C.check("a 409 without a conflict id (a network) is judged by the adopted line: unused", len(forged_world(ok, gstate="released", conflict="none")), 1)
    w = QW()
    c = w.row(name="u8", nonce="n-u8", state="never_created")
    w.verifier()
    t = w.row("tombstone", "u8", "tomb-nonce-8", role="tombstone", guards=c["obligation_id"])
    q = w.quiescer()
    q.seal_id = "some-other-seal"
    C.check("never-sent without THIS seal's anchor in the journal proves nothing: not unused",
            [s for s in q.settle(w.snapshot()) if s.row["obligation_id"] == t["obligation_id"] and finding(s)], [])


@case("B5f an `unused` tombstone is terminal: a snapshot holding one has no live tombstone, no barrier is computed for it")
def _():
    w = QW()
    c = w.row(name="u9", nonce="n-u9", state="released", object_id="a" * 64, ever_held=1)
    w.verifier()
    t = w.row("tombstone", "u9", "tomb-nonce-9", role="tombstone", guards=c["obligation_id"], state="unused")
    q = w.quiescer()
    C.check("inspection: nothing live, so no barrier is evaluated", q.inspect(w.snapshot())["barrier"], None)
    C.check("settlement: no finding for the terminal tombstone", [s for s in q.settle(w.snapshot()) if s.row["obligation_id"] == t["obligation_id"]], [])


@case("B6 a foreign object that took the name after the check: tombstone_not_established, stays unknown, nothing removed")
def _():
    w = QW()
    c = w.row(name="b6", nonce="n-b6")
    lost_create(w, "container", "b6", "n-b6")
    w.verifier()
    box = {}

    class Squat:
        def point(self, name):
            if name == "tombstone.before_create":
                box["id"] = w.foreign("b6", {"owner": "somebody-else"})
    res = w.quiescer(hooks=Squat()).settle(w.snapshot())
    s = [x for x in res if x.row["kind"] == "container"][0]
    C.check("inconclusive, code tombstone_not_established", (s.finding, s.code),
            (("inconclusive", "tombstone_not_established"), "tombstone_not_established"))
    C.check("the squatter is untouched, no DELETE", (w.get("container", box["id"]) is not None, deletes(w.fake)), (True, []))


@case("B7 a missing pinned image (FE E12: the image must be local) and a failing daemon: tombstone_not_established, never never_created")
def _():
    w = QW()
    c = w.row(name="b7", nonce="n-b7")
    lost_create(w, "container", "b7", "n-b7")
    w.verifier()
    q = w.quiescer()
    q.image = "sha256:" + "e" * 64
    before = len(mutating(w.fake))
    res = q.settle(w.snapshot())
    s = [x for x in res if x.row["kind"] == "container"][0]
    C.check("image missing", (s.finding, s.code), (("inconclusive", "tombstone_not_established"), "tombstone_not_established"))
    C.check("no create was attempted", len(mutating(w.fake)), before)
    w = QW()
    c = w.row(name="b7b", nonce="n-b7b")
    lost_create(w, "container", "b7b", "n-b7b")
    w.verifier()
    w.fake.script("POST", r"/containers/create", FD.status(500))
    s = [x for x in w.quiescer().settle(w.snapshot()) if x.row["kind"] == "container"][0]
    C.check("a daemon error: not established, stays unknown", (s.finding, s.code),
            (("inconclusive", "tombstone_not_established"), "tombstone_not_established"))


@case("B8 an existing held tombstone is re-verified, not re-created: the guarded obligation cites it")
def _():
    w = QW()
    c = w.row(name="b8", nonce="n-b8")
    lost_create(w, "container", "b8", "n-b8")
    w.verifier()
    first = w.quiescer().settle(w.snapshot())
    t = w.rows[-1]
    t.update(state="held", object_id=first[0].finding[1], ever_held=1, revision=1)
    posts = len(w.fake.seen("POST"))
    res = w.quiescer().settle(w.snapshot())
    C.check("tombstone_established(tombstone), nothing created", ([(s.row["kind"], s.finding[0]) for s in res if s.row["kind"] == "container"],
            len(w.fake.seen("POST")) - posts), ([("container", "tombstone_established")], 0))


@case("B10 a tombstone that is held in the store but gone from the daemon is not cited as established: tombstone_lost, still unknown")
def _():
    w = QW()
    c = w.row(name="b10", nonce="n-b10")
    lost_create(w, "container", "b10", "n-b10")
    w.verifier()
    first = w.quiescer().settle(w.snapshot())
    t = w.rows[-1]
    t.update(state="held", object_id=first[0].finding[1], ever_held=1, revision=1)
    cc = T.docker_client(w.fake.path, allow_unfenced=True)
    cc.negotiate()
    cc.container_remove(t["object_id"])
    res = w.quiescer().settle(w.snapshot())
    g = [s for s in res if s.row["kind"] == "container"][0]
    C.check("the guarded obligation stays unknown, flagged", (g.finding, "tombstone_lost" in g.flags), (("inconclusive", "tombstone_lost"), True))


@case("B9 a tombstone whose guarded name is not the obligation's name: the tombstone is for the exact obligation only (nonce is its own)")
def _():
    w = QW()
    a = w.row(name="b9", nonce="n-b9")
    lost_create(w, "container", "b9", "n-b9")
    w.verifier()
    res = w.quiescer().settle(w.snapshot())
    t = w.rows[-1]
    C.check("the tombstone nonce is not the original's and is deterministic per obligation",
            (t["nonce"] != "n-b9", t["nonce"] == Q.tombstone_nonce(a)), (True, True))


# ═══ C. volumes: never tombstoned, quarantined, removed only once their create concluded (plan §8.6, §8.8) ═══
def lost_volume_create(w, name, nonce):
    w.fake.script("POST", r"/volumes/create", FD.reset_before_request_body())
    try:
        w.ctl_create("volume", name, nonce)
    except WorkerError:
        pass


@case("C1 unknown volume create and nothing found: contained -> quarantined, never never_sent, never a tombstone")
def _():
    w = QW()
    v = w.row("volume", name="c1-vol", nonce="n-c1")
    lost_volume_create(w, "c1-vol", "n-c1")
    s = w.settle()[v["obligation_id"]]
    C.check("contained (no consumers)", finding(s), ("contained", []))
    C.check("no tombstone obligation, nothing created", (w.opened, [r for r in w.fake.seen("POST") if "volumes" in r["path"]][-1:] and
            len(w.fake.volumes)), ([], 1))   # only the runtime's sentinel exists


@case("C2 a volume that was never sent but has an unknown consumer create: the consumer is settled first, then contained")
def _():
    w = QW()
    v = w.row("volume", name="c2-vol", nonce="n-c2")
    c = w.row(name="c2-consumer", nonce="n-c2c")
    lost_create(w, "container", "c2-consumer", "n-c2c")
    res = w.quiescer if False else None
    s = w.settle()
    C.check("the consumer got its tombstone", [x.finding[0] for x in s.values() if x.row["kind"] == "tombstone"], ["created"])
    C.check("the volume is contained, naming its consumer, not never_sent", finding(s[v["obligation_id"]]),
            ("contained", [c["obligation_id"]]))


@case("C3 a consumer that cannot be settled keeps the volume blocking: no containment while something may mount it")
def _():
    w = QW()
    v = w.row("volume", name="c3-vol", nonce="n-c3")
    c = w.row(name="c3-consumer", nonce="n-c3c")
    w.fake.script("POST", r"/containers/create", FD.status(500))
    try:
        w.ctl_create("container", "c3-consumer", "n-c3c")
    except Exception:  # noqa: BLE001
        pass
    w.foreign("c3-consumer", {"owner": "x"})                       # a squatter holds the consumer's name
    s = w.settle()
    C.check("consumer: ownership_mismatch", finding(s[c["obligation_id"]]), ("inconclusive", "ownership_mismatch"))
    C.check("volume: inconclusive consumers_unsettled", finding(s[v["obligation_id"]]), ("inconclusive", "consumers_unsettled"))


@case("C4 the create landed (response lost): present(name@CreatedAt) adopted; once held, DELETE by name, verified 404")
def _():
    w = QW()
    w.fake.script("POST", r"/volumes/create", FD.withhold("close"))
    v = w.row("volume", name="c4-vol", nonce="n-c4")
    try:
        w.ctl_create("volume", "c4-vol", "n-c4")
    except WorkerError:
        pass
    vol = w.fake.volumes["c4-vol"]
    oid = "c4-vol@" + vol["CreatedAt"]
    s = w.settle()[v["obligation_id"]]
    C.check("present(id) first (the store records the adoption)", finding(s), ("present", oid))
    C.check("not removed yet", "c4-vol" in w.fake.volumes, True)
    v.update(state="held", object_id=oid, ever_held=1, revision=1)
    s = w.settle()[v["obligation_id"]]
    C.check("then removed(id)", finding(s), ("removed", oid))
    C.check("gone, by a DELETE on the name", ("c4-vol" in w.fake.volumes, [x["path"].rsplit("/", 1)[-1] for x in deletes(w.fake)]), (False, ["c4-vol"]))


@case("C5 a 2xx create (journal ok) with the volume present: removed(id) citing that outcome, even though the confirm never came")
def _():
    w = QW()
    v = w.row("volume", name="c5-vol", nonce="n-c5")
    w.ctl_create("volume", "c5-vol", "n-c5")
    oid = "c5-vol@" + w.fake.volumes["c5-vol"]["CreatedAt"]
    s = w.settle()[v["obligation_id"]]
    C.check("removed(id)", finding(s), ("removed", oid))
    j = w.vf.read_journal()
    C.check("citing the create's 2xx outcome", (j[s.journal_pos]["ev"], j[s.journal_pos]["op"], j[s.journal_pos]["outcome"]),
            ("outcome", "volumes.create", "ok"))


@case("C6 a squatted volume name (not ours) is never removed; a recorded volume whose CreatedAt changed is not ours either")
def _():
    w = QW()
    v = w.row("volume", name="c6-vol", nonce="n-c6")
    lost_volume_create(w, "c6-vol", "n-c6")
    c = T.docker_client(w.fake.path, allow_unfenced=True)
    c.negotiate()
    c.volume_create({"Name": "c6-vol", "Labels": {"owner": "x"}})
    s = w.settle()[v["obligation_id"]]
    C.check("ownership_mismatch", (finding(s), deletes(w.fake)), (("inconclusive", "ownership_mismatch"), []))
    w = QW()
    w.ctl_create("volume", "c6b", "n-c6b")
    held = w.row("volume", name="c6b", nonce="n-c6b", state="held", object_id="c6b@1999-01-01T00:00:00Z", ever_held=1)
    s = w.settle()[held["obligation_id"]]
    C.check("another lifetime of the name", (finding(s), deletes(w.fake)), (("inconclusive", "ownership_mismatch"), []))


@case("C4b the volume is re-read INSIDE the guarded call, immediately before the DELETE (r1 Low #13): a swap in between is never deleted")
def _():
    w = QW()
    w.ctl_create("volume", "c4b", "n-c4b")
    oid = "c4b@" + w.fake.volumes["c4b"]["CreatedAt"]
    v = w.row("volume", name="c4b", nonce="n-c4b", state="held", object_id=oid, ever_held=1)
    q = w.quiescer()
    orig = Q.Quiescer._probe
    seen = {"n": 0}

    def swapping(self, kind, ident):
        out = orig(self, kind, ident)
        if kind == "volume" and ident == "c4b":
            seen["n"] += 1
            if seen["n"] == 1:                            # the first read said "ours"; then someone replaces the volume
                w.fake.volumes["c4b"]["Labels"] = {"wf.role": "ws", "wf.nonce": "someone-elses"}
        return out
    Q.Quiescer._probe = swapping
    try:
        res = {s.obligation_id: s for s in q.settle(w.snapshot())}
    finally:
        Q.Quiescer._probe = orig
    s = res[v["obligation_id"]]
    C.check("the volume that changed identity under the verifier is ownership_mismatch, not removed",
            (finding(s), s.code, "c4b" in w.fake.volumes), (("inconclusive", "ownership_mismatch"), "ownership_mismatch", True))
    C.check("no volumes.remove was journaled (the re-read precedes may_execute) and none was sent",
            ([e for e in w.vf.read_journal() if e.get("op") == "volumes.remove"], [r for r in w.fake.seen("DELETE") if "/volumes/c4b" in r["path"]]),
            ([], []))


@case("C7 DELETE of a volume that is still in use is a 409: no conclusion")
def _():
    w = QW()
    w.ctl_create("volume", "c7", "n-c7")
    oid = "c7@" + w.fake.volumes["c7"]["CreatedAt"]
    cc = T.docker_client(w.fake.path, allow_unfenced=True)
    cc.negotiate()
    cc.container_create("user", {"Image": w.image, "HostConfig": {"Binds": ["c7:/data"]}})
    held = w.row("volume", name="c7", nonce="n-c7", state="held", object_id=oid, ever_held=1)
    s = w.settle()[held["obligation_id"]]
    C.check("inconclusive volume_in_use", (finding(s), "c7" in w.fake.volumes), (("inconclusive", "removal_unverified"), True))


@case("C8 a quarantined volume that appears late is removed (present + removed in one observation), no barrier needed")
def _():
    w = QW()
    v = w.row("volume", name="c8", nonce="n-c8", state="quarantined", revision=1)
    w.ctl_create("volume", "c8", "n-c8")                       # the delayed create finally landed
    oid = "c8@" + w.fake.volumes["c8"]["CreatedAt"]
    s = w.settle()[v["obligation_id"]]
    C.check("removed(id)", finding(s), ("removed", oid))
    C.check("gone", "c8" in w.fake.volumes, False)


@case("C9 a quarantined volume that is absent stays quarantined until a barrier: no finding, no never_created from absence")
def _():
    w = QW()
    v = w.row("volume", name="c9", nonce="n-c9", state="quarantined", revision=1)
    w.ctl_create("container", "something", "n-s")              # a controller request exists in the journal
    s = w.settle()[v["obligation_id"]]
    C.check("no finding", s.finding, None)
    C.check("awaiting a barrier", "awaiting_barrier" in s.flags, True)


@case("C12 a HELD volume is not removed while a consumer may still mount it (unsettled), nor deleted on a 409")
def _():
    w = QW()
    w.ctl_create("volume", "c12", "n-c12")
    oid = "c12@" + w.fake.volumes["c12"]["CreatedAt"]
    v = w.row("volume", name="c12", nonce="n-c12", state="held", object_id=oid, ever_held=1)
    c = w.row(name="c12-consumer", nonce="n-c12c")
    w.fake.script("POST", r"/containers/create", FD.status(500))
    try:
        w.ctl_create("container", "c12-consumer", "n-c12c")
    except Exception:  # noqa: BLE001
        pass
    w.foreign("c12-consumer", {"owner": "x"})
    s = w.settle()
    C.check("the volume waits", (finding(s[v["obligation_id"]]), "c12" in w.fake.volumes), (("inconclusive", "consumers_unsettled"), True))


# ═══ D. barriers and tombstone retention (plan §8.7) ═════════════════════════════════════════════════
def held_tombstone(w, name="d"):
    """A guarded container whose tombstone is `held` (as after the commit), the tombstone being a real object."""
    g = w.row(name=name, nonce="n-" + name)
    lost_create(w, "container", name, "n-" + name)
    w.verifier()
    res = w.quiescer().settle(w.snapshot())
    t = w.rows[-1]
    tid = res[0].finding[1]
    t.update(state="held", object_id=tid, ever_held=1, revision=1)
    g.update(state="never_created", revision=1)
    return g, t, tid


DEAD = lambda: Q.ControllerStatus(dead=True, detail="verified-dead")          # noqa: E731
ALIVE = lambda: Q.ControllerStatus(dead=False, detail="alive")                # noqa: E731
FROZEN = lambda: Q.ControllerStatus(dead=None, detail="unverifiable")         # noqa: E731


def canary_lines(w):
    return [e for e in w.vf.read_journal() if e.get("ev") == "barrier.canary"]


@case("D1 a tombstone is retained (never timed out) until a proven barrier: nothing removed, however long it waits")
def _():
    w = QW()
    g, t, tid = held_tombstone(w, "d1")
    for status in (ALIVE, FROZEN):
        w.clock.advance(100000)                                  # a long time passes: elapsed time proves nothing
        w.vf = None
        w.verifier()                                             # (a new verifier, with its own D_v, adopts the seal)
        s = w.settle(controller=status)[t["obligation_id"]]
        C.check("retained (no finding)", (s.finding, "awaiting_barrier" in s.flags), (None, True))
    C.check("the tombstone object is still there; no DELETE", (w.get("container", tid) is not None, deletes(w.fake)), (True, []))
    C.check("no barrier canary was recorded for a controller that is not verified dead", canary_lines(w), [])


@case("D2 barrier (a): the node rebooted - every issuing controller's boot session is gone: the tombstone is removed by id with a barrier_ref")
def _():
    w = QW()
    g, t, tid = held_tombstone(w, "d2")
    s = w.settle(controller=lambda: Q.ControllerStatus(dead=True, boot_changed=True, detail="boot-old"))[t["obligation_id"]]
    C.check("removed(tombstone id)", finding(s), ("removed", tid))
    C.check("with a barrier_ref naming the reboot", (s.barrier_ref or "").startswith("node_reboot:"), True)
    C.check("removed by id", ([x["path"].rsplit("/", 1)[-1] for x in deletes(w.fake)], w.get("container", tid)), ([tid], None))
    C.check("the name is free again", "d2" in w.fake.names, False)


@case("D3 barrier (b): the barrier canary, observed running after the controller was verified dead, exits 255 (daemon killed)")
def _():
    w = QW()
    g, t, tid = held_tombstone(w, "d3")
    s = w.settle(controller=DEAD)[t["obligation_id"]]
    C.check("pass 1: no barrier yet", (s.finding, "awaiting_barrier" in s.flags), (None, True))
    cur = w.rt.record["canary"]["id"]
    C.check("the running epoch canary was journaled as the barrier canary", [e["canary"] for e in canary_lines(w)], [cur])
    w.fake.restart("kill")                                     # the daemon is killed: the canary exits 255
    s = w.settle(controller=DEAD)[t["obligation_id"]]
    C.check("pass 2: barrier proven, tombstone removed by id", (finding(s), (s.barrier_ref or "").startswith("canary:")), (("removed", tid), True))
    C.check("the tombstone is gone", w.get("container", tid), None)


@case("D4 a graceful stop (exit 137) is not a barrier: requests may complete in the drain window; a fresh barrier canary is needed")
def _():
    w = QW()
    g, t, tid = held_tombstone(w, "d4")
    w.settle(controller=DEAD)
    first = w.rt.record["canary"]["id"]
    w.fake.restart("graceful")                                 # exit 137
    s = w.settle(controller=DEAD)[t["obligation_id"]]
    C.check("137: no barrier, tombstone retained", (s.finding, w.get("container", tid) is not None), (None, True))
    ids = [e["canary"] for e in canary_lines(w)]
    C.check("a NEW barrier canary was recorded (after the epoch change)", (len(ids), ids[0], ids[1] != first), (2, first, True))
    w.fake.restart("kill")
    s = w.settle(controller=DEAD)[t["obligation_id"]]
    C.check("the new canary's 255 is a barrier", finding(s), ("removed", tid))


@case("D5 a daemon restart between the controller's checks and its send: the pre-restart canary's 255 is NOT the barrier canary")
def _():
    w = QW()
    g, t, tid = held_tombstone(w, "d5")
    pre = w.rt.record["canary"]["id"]
    w.fake.restart("kill")                                     # pre-restart canary exits 255 BEFORE the verifier looks
    C.check("the pre-restart canary did exit 255", w.rt.canary_state(w.read_client, pre).exit_code, 255)
    s = w.settle(controller=DEAD)[t["obligation_id"]]
    C.check("no barrier from a canary the verifier never observed running", (s.finding, w.get("container", tid) is not None), (None, True))
    ids = [e["canary"] for e in canary_lines(w)]
    C.check("a fresh epoch was started and journaled as the barrier canary", (len(ids), ids[0] != pre), (1, True))
    w.fake.restart("kill")
    C.check("its own 255 is the barrier", finding(w.settle(controller=DEAD)[t["obligation_id"]]), ("removed", tid))


@case("D6 a controller that is not verified dead (alive, SIGSTOPped, unverifiable) never yields a barrier, whatever the canary did")
def _():
    for status in (ALIVE, FROZEN):
        w = QW()
        g, t, tid = held_tombstone(w, "d6")
        w.settle(controller=DEAD)                              # a barrier canary was recorded once the controller was dead...
        w.fake.restart("kill")                                 # ...and exited 255
        s = w.settle(controller=status)[t["obligation_id"]]    # ...but now the controller is not provably dead
        C.check("retained", (s.finding, w.get("container", tid) is not None), (None, True))


@case("D7 the canary must be observed running AFTER the controller's death: a 255 seen first, while it was alive, does not count")
def _():
    w = QW()
    g, t, tid = held_tombstone(w, "d7")
    w.settle(controller=ALIVE)                                 # controller alive: no canary is recorded
    w.fake.restart("kill")
    s = w.settle(controller=DEAD)[t["obligation_id"]]          # now dead; the current canary already exited 255 -> not recorded
    C.check("no barrier", (s.finding, len(canary_lines(w))), (None, 1))
    C.check("the recorded barrier canary is the NEW epoch's, not the one that exited", canary_lines(w)[0]["canary"] != None and
            w.rt.canary_state(w.read_client, canary_lines(w)[0]["canary"]).running, True)


@case("D8 tombstone_lost: pruned before a barrier -> flagged, stays held, blocks and unblocks nothing; an appearing original is untracked, never deleted")
def _():
    w = QW()
    g, t, tid = held_tombstone(w, "d8")
    cc = T.docker_client(w.fake.path, allow_unfenced=True)
    cc.negotiate()
    cc.container_remove(tid)                                   # `docker prune`, forbidden on WellForge runtimes
    s = w.settle(controller=ALIVE)[t["obligation_id"]]
    C.check("flag tombstone_lost, no finding", (s.finding, "tombstone_lost" in s.flags), (None, True))
    orig = cc.container_create("d8", {"Image": w.image, "Labels": w.labels("n-d8")})["Id"]   # the late original
    s = w.settle(controller=ALIVE)[t["obligation_id"]]
    C.check("untracked: reported, untouched", ("untracked:" + orig in s.flags, w.get("container", orig) is not None, deletes(w.fake)[-1:] and
            [x["path"].rsplit("/", 1)[-1] for x in deletes(w.fake)] == [tid]), (True, True, True))
    C.check("still no finding: nothing is released without a barrier", s.finding, None)


@case("D9 a pruned tombstone after a barrier: the 404 by id plus the barrier releases it")
def _():
    w = QW()
    g, t, tid = held_tombstone(w, "d9")
    cc = T.docker_client(w.fake.path, allow_unfenced=True)
    cc.negotiate()
    cc.container_remove(tid)
    s = w.settle(controller=lambda: Q.ControllerStatus(dead=True, boot_changed=True, detail="b"))[t["obligation_id"]]
    C.check("removed(id) with the barrier ref", (finding(s), bool(s.barrier_ref)), (("removed", tid), True))


@case("D12 a NETWORK tombstone is released by id with the barrier too")
def _():
    w = QW()
    g = w.row("network", name="d12", nonce="n-d12")
    lost_create(w, "network", "d12", "n-d12")
    w.verifier()
    res = w.quiescer().settle(w.snapshot())
    t = w.rows[-1]
    tid = res[0].finding[1]
    t.update(state="held", object_id=tid, ever_held=1, revision=1)
    g.update(state="never_created", revision=1)
    s = w.settle(controller=lambda: Q.ControllerStatus(dead=True, boot_changed=True, detail="b"))[t["obligation_id"]]
    C.check("removed(id), network gone", (finding(s), w.get("network", tid), [x["path"].rsplit("/", 1)[-1] for x in deletes(w.fake)]), (("removed", tid), None, [tid]))


@case("D10 quarantined volumes after a barrier: present -> removed; absent -> absent_after_barrier(ref), justified by the barrier, not by absence")
def _():
    w = QW()
    va = w.row("volume", name="d10-absent", nonce="n-d10a", state="quarantined", revision=1)
    vp = w.row("volume", name="d10-present", nonce="n-d10p", state="quarantined", revision=1)
    w.ctl_create("volume", "d10-present", "n-d10p")
    res = w.settle(controller=lambda: Q.ControllerStatus(dead=True, boot_changed=True, detail="boot-x"))
    C.check("absent: absent_after_barrier(ref)", (res[va["obligation_id"]].finding[0], (res[va["obligation_id"]].finding[1] or "").startswith("node_reboot:")),
            ("absent_after_barrier", True))
    C.check("present: removed(id)", res[vp["obligation_id"]].finding[0], "removed")
    w2 = QW()
    v2 = w2.row("volume", name="d10b", nonce="n-d10b", state="quarantined", revision=1)
    s = w2.settle(controller=ALIVE)[v2["obligation_id"]]
    C.check("without a barrier: nothing", s.finding, None)


@case("D11 a quarantined volume under barrier (b): it waits for the canary's 255, then resolves")
def _():
    w = QW()
    v = w.row("volume", name="d11", nonce="n-d11", state="quarantined", revision=1)
    w.settle(controller=DEAD)
    s = w.settle(controller=DEAD)[v["obligation_id"]]
    C.check("not yet", s.finding, None)
    w.fake.restart("kill")
    s = w.settle(controller=DEAD)[v["obligation_id"]]
    C.check("absent_after_barrier", (s.finding[0], (s.finding[1] or "").startswith("canary:")), ("absent_after_barrier", True))


# ═══ E. continuity, deadlines, sleep/wake, restarts and crashes (plan §8.5, §8.9; AC-10.8) ══════════════
class Crash(BaseException):
    """A process crash at a named point (nothing catches it; the hold and the lock are released as the kernel would)."""


class At:
    def __init__(self, name, action=None, after=0):
        self.name, self.action, self.n, self.after = name, action or (lambda: (_ for _ in ()).throw(Crash(name))), 0, after

    def point(self, name):
        if name == self.name:
            self.n += 1
            if self.n > self.after:
                self.action()


def crash_then(w, hook_name, then, rows_fn=None):
    """Pass 1 crashes at `hook_name`; returns pass 2's settlements (a fresh verifier on the same attempt)."""
    q = w.quiescer(hooks=At(hook_name))
    try:
        q.settle(w.snapshot())
    except Crash:
        pass
    w.vf = None
    w.verifier()
    return w.settle()


@case("E1 continuity lost (another daemon behind the endpoint): every blocking obligation is inconclusive, nothing is sent or concluded")
def _():
    w = QW()
    w.ctl_create("container", "e1", "n-e1")
    cid = w.fake.names["e1"]
    held = w.row(name="e1", nonce="n-e1", state="held", object_id=cid, ever_held=1)
    v = w.row("volume", name="e1v", nonce="n-e1v", state="quarantined", revision=1)
    w.verifier()
    before = len(mutating(w.fake))
    w.fake.daemon_id = "someone-else"
    res = w.quiescer().settle(w.snapshot())
    C.check("inconclusive continuity_lost for both", sorted((s.row["kind"], s.finding, s.code) for s in res),
            [("container", ("inconclusive", "continuity_lost"), "continuity_lost"), ("volume", ("inconclusive", "continuity_lost"), "continuity_lost")])
    C.check("not a single mutating request", len(mutating(w.fake)), before)


@case("E2 a deadline D_v crossed (sleep/wake jump of the injected clock): the verifier stops BEFORE mutating, now and mid-pass")
def _():
    w = QW()
    w.ctl_create("container", "e2a", "n-e2a")
    w.ctl_create("container", "e2b", "n-e2b")
    a = w.row(name="e2a", nonce="n-e2a", state="held", object_id=w.fake.names["e2a"], ever_held=1)
    b = w.row(name="e2b", nonce="n-e2b", state="held", object_id=w.fake.names["e2b"], ever_held=1)
    w.verifier(dv=100)
    w.clock.advance(5000)                                       # the machine slept through D_v
    before = len(mutating(w.fake))
    res = w.quiescer().settle(w.snapshot())
    C.check("no finding, no request", (res, len(mutating(w.fake)) - before), ([], 0))
    w = QW()
    w.ctl_create("container", "e2c", "n-e2c")
    w.ctl_create("container", "e2d", "n-e2d")
    a = w.row(name="e2c", nonce="n-e2c", state="held", object_id=w.fake.names["e2c"], ever_held=1)
    b = w.row(name="e2d", nonce="n-e2d", state="held", object_id=w.fake.names["e2d"], ever_held=1)
    w.verifier(dv=100)
    res = w.quiescer(hooks=At("removed.before_verify", lambda: w.clock.advance(5000))).settle(w.snapshot())
    C.check("the first obligation is judged, the second is not touched", ([s.row["obligation_id"] for s in res if s.finding and s.finding[0] == "removed"],
            len(deletes(w.fake))), ([a["obligation_id"]], 1))
    C.true("the second container is still there", w.get("container", w.fake.names["e2d"]) is not None)


@case("E3 a jump inside the hold (after the checks, before the request): the fence refuses the request, nothing is sent")
def _():
    w = QW()
    w.ctl_create("container", "e3", "n-e3")
    cid = w.fake.names["e3"]
    r = w.row(name="e3", nonce="n-e3", state="held", object_id=cid, ever_held=1)
    w.verifier(dv=100, hooks=At("in_hold", lambda: w.clock.advance(5000)))
    s = w.settle()[r["obligation_id"]]
    C.check("inconclusive with code timeout, no DELETE", (finding(s)[0], s.code, len(deletes(w.fake))), ("inconclusive", "timeout", 0))


@case("E4 the daemon is killed and restarted between the checks and the send: the removal still goes to the same daemon and is verified")
def _():
    w = QW()
    w.ctl_create("container", "e4", "n-e4")
    cid = w.fake.names["e4"]
    r = w.row(name="e4", nonce="n-e4", state="held", object_id=cid, ever_held=1)
    w.verifier(hooks=At("in_hold", lambda: w.fake.restart("kill")))
    s = w.settle()[r["obligation_id"]]
    C.check("removed(id) (same daemon ID and sentinel: continuity holds, only the epoch changed)", (finding(s), w.get("container", cid)), (("removed", cid), None))


@case("E5 a crash after the tombstone obligation was opened but before its create: the next verifier reuses the obligation, makes ONE tombstone")
def _():
    w = QW()
    g = w.row(name="e5", nonce="n-e5")
    lost_create(w, "container", "e5", "n-e5")
    w.verifier()
    res = crash_then(w, "tombstone.opened", None)
    C.check("converged: tombstone created, guarded established", sorted((s.row["kind"], s.finding[0]) for s in res.values()),
            [("container", "tombstone_established"), ("tombstone", "created")])
    C.check("one tombstone obligation, one container on the name", (len([r for r in w.rows if r["kind"] == "tombstone"]),
            len([x for x in w.fake.containers.values() if x["Name"] == "/e5"])), (1, 1))


@case("E6 a crash after the tombstone create and before the commit: the next verifier adopts the same tombstone (409), no second object")
def _():
    w = QW()
    g = w.row(name="e6", nonce="n-e6")
    lost_create(w, "container", "e6", "n-e6")
    w.verifier()
    res = crash_then(w, "tombstone.created", None)
    tid = [s.finding[1] for s in res.values() if s.row["kind"] == "tombstone"][0]
    C.check("the same single tombstone object", ([x["Id"] for x in w.fake.containers.values() if x["Name"] == "/e6"], ), ([tid],))
    C.check("guarded established", [s.finding[0] for s in res.values() if s.row["kind"] == "container"], ["tombstone_established"])


@case("E7 a crash after a removal (executed) and before the commit: the next verifier finds the id in the journal, sees 404, cites the 2xx")
def _():
    w = QW()
    r = w.row(name="e7", nonce="n-e7")                         # open: the controller never confirmed
    w.ctl_create("container", "e7", "n-e7")
    cid = w.fake.names["e7"]
    res = crash_then(w, "removed.before_verify", None)
    s = res[r["obligation_id"]]
    C.check("removed(id) with the create's 2xx cited, the object gone", (finding(s), isinstance(s.journal_pos, int), w.get("container", cid)),
            (("removed", cid), True, None))


@case("E8 the same crash for a volume (the DELETE executed, nothing committed)")
def _():
    w = QW()
    v = w.row("volume", name="e8", nonce="n-e8")
    w.ctl_create("volume", "e8", "n-e8")
    oid = "e8@" + w.fake.volumes["e8"]["CreatedAt"]
    res = crash_then(w, "removed.before_verify", None)
    s = res[v["obligation_id"]]
    C.check("the volume is gone; no id left on the daemon, but the journal names it: removed(id)", (finding(s), "e8" in w.fake.volumes),
            (("removed", oid), False))


@case("E9 adopted by an earlier verifier (journal names the id), unknown outcome, the object is gone now: created(id), removed the next round")
def _():
    w = QW()
    w.fake.script("POST", r"/containers/create", FD.withhold("close"))
    r = w.row(name="e9", nonce="n-e9")
    try:
        w.ctl_create("container", "e9", "n-e9")
    except WorkerError:
        pass
    cid = w.fake.names["e9"]
    first = w.settle()[r["obligation_id"]]
    C.check("round 1: present(id)", finding(first), ("present", cid))
    uc = T.docker_client(w.fake.path, allow_unfenced=True)
    uc.negotiate()
    uc.container_remove(cid)                                    # the earlier verifier's removal that was never committed
    w.vf = None
    w.verifier()
    s = w.settle()[r["obligation_id"]]
    C.check("round 2: created(id) from the journal, not a tombstone", (finding(s), w.opened), (("created", cid), []))
    r.update(state="held", object_id=cid, ever_held=1, revision=1)
    C.check("round 3: removed(id) (404 by id)", finding(w.settle()[r["obligation_id"]]), ("removed", cid))


# ═══ F. completeness for 0 / 1 / 20 / 21 / 100+ resources (AC-10.11, AC-10.9) ═════════════════════════
@case("F1 N held containers + foreign look-alikes: every one removed by id, foreigns untouched, no truncated list ever concludes anything")
def _():
    for n in (0, 1, 20, 21, 100, 103):
        w = QW()
        ids = []
        for i in range(n):
            w.ctl_create("container", "f1-%d" % i, "n-f1-%d" % i)
            ids.append(w.fake.names["f1-%d" % i])
            w.row(name="f1-%d" % i, nonce="n-f1-%d" % i, state="held", object_id=ids[-1], ever_held=1)
        look = [w.foreign("f1-look-%d" % i, w.labels("not-ours-%d" % i)) for i in range(3)]
        look.append(w.foreign("plain", {}))
        res = w.settle()
        C.check("n=%d: one removed(id) per obligation" % n, sorted(s.finding[1] for s in res.values() if s.finding and s.finding[0] == "removed"), sorted(ids))
        C.check("n=%d: all gone, foreign untouched" % n, ([i for i in ids if w.get("container", i)], [i for i in look if w.get("container", i)]), ([], look))
        C.check("n=%d: exactly n DELETEs, each by an id of ours" % n, sorted(x["path"].rsplit("/", 1)[-1] for x in deletes(w.fake)), sorted(ids))


@case("F2 N unknown creates (nothing found): N tombstones, one per obligation, converging on a second pass without duplicates")
def _():
    for n in (1, 21, 103):
        w = QW()
        for i in range(n):
            w.row(name="f2-%d" % i, nonce="n-f2-%d" % i)
        w.fake.script("POST", r"/containers/create", FD.reset_before_request_body(), times=n)
        for i in range(n):
            try:
                w.ctl_create("container", "f2-%d" % i, "n-f2-%d" % i)
            except WorkerError:
                pass
        w.verifier()
        res = w.quiescer().settle(w.snapshot())
        C.check("n=%d: a tombstone and an established finding each" % n, (len([s for s in res if s.finding[0] == "created"]),
                len([s for s in res if s.finding[0] == "tombstone_established"])), (n, n))
        again = w.quiescer().settle(w.snapshot())
        C.check("n=%d: a second pass makes no second tombstone (409 -> adopted)" % n, (len([x for x in w.fake.containers.values() if x["Name"].startswith("/f2-")]),
                len([r for r in w.rows if r["kind"] == "tombstone"])), (n, n))


@case("F3 an unreadable list affects only its own obligation: the others converge, the unreadable one concludes nothing")
def _():
    w = QW()
    for i in range(5):
        w.fake.script("POST", r"/containers/create", FD.withhold("close"))
        w.row(name="f3-%d" % i, nonce="n-f3-%d" % i)
        try:
            w.ctl_create("container", "f3-%d" % i, "n-f3-%d" % i)
        except WorkerError:
            pass
    w.verifier()
    w.fake.script("GET", r"/containers/json", FD.oversize_body(9 * 1024 * 1024), times=1)
    res = w.quiescer().settle(w.snapshot())
    kinds = sorted(s.finding[0] for s in res)
    C.check("one inconclusive, four adopted", kinds, ["inconclusive"] + ["present"] * 4)


# ═══ H. host process groups (plan §3, §7.2, §8.4, §8.10; AC-7.2) ═══════════════════════════════════════
class HReader:
    """A process table: pid -> (start time, pgid); one boot session. `boot` changes to model a reboot."""

    def __init__(self, boot="boot-1", **procs):
        self.boot, self.procs = boot, {int(k[1:]): v for k, v in procs.items()}

    def boot_session(self):
        return self.boot

    def start_time(self, pid):
        if pid not in self.procs:
            raise ProcessLookupError(pid)
        return self.procs[pid][0]

    def pgid(self, pid):
        if pid not in self.procs:
            raise ProcessLookupError(pid)
        return self.procs[pid][1]


class HOps:
    """The signalling syscalls for `procid.signal_group_verified`: a killpg removes the group's members from the table (those in `survive` stay)."""
    pidfd_open = None
    pidfd_send_signal = None

    def __init__(self, rd, survive=()):
        self.rd, self.survive, self.sent = rd, set(survive), []

    @staticmethod
    def getpgrp():
        return 1

    @staticmethod
    def close(fd):
        pass

    @staticmethod
    def pidfd_exited(fd):
        return False

    def killpg(self, pgid, sig):
        self.sent.append((pgid, int(sig)))
        for pid in [p for p, (_s, g) in self.rd.procs.items() if g == pgid and p not in self.survive]:
            del self.rd.procs[pid]

    kill = killpg


LEAD = procid.ProcessIdentity(500, "5000", "boot-1", 500)


def hrow(state="held", oid=None, name="wf-wrk-abcd1234-n1"):
    return {"obligation_id": "o-h", "run_id": "run-1", "attempt_id": "att-1", "kind": "host_process_group", "role": "worker", "name": name,
            "nonce": "n1", "state": state, "object_id": oid, "revision": 1, "runtime_id": "rt", "daemon_id": "d", "endpoint": "e", "ever_held": int(bool(oid))}


def hev(rd, members=(), platform="linux", tree=None, live=None, ops=None):
    return Q.HostEvidence(reader=rd, session_members=lambda sid: list(members), platform=platform, tree=lambda: tree, live=live or {}, signal_ops=ops,
                          sleeper=lambda s: None)


@case("H1 the identity of a host process group is recorded as `hpg1/<boot>/<pid>/<start>` and parsed back exactly; anything else is refused")
def _():
    oid = Q.host_group_id(LEAD)
    C.check("the recorded id", oid, "hpg1/boot-1/500/5000")
    C.check("it parses to the same leader identity (its own group)", Q.parse_host_group_id(oid), LEAD)
    for bad in (None, "", "hpg1/b/5/6/7", "hpg2/b/5/6", "hpg1/b/x/6", "hpg1/b/0/6", "hpg1/b/-4/6", "hpg1//5/6", "hpg1/b/5/", "abc"):
        C.check("refused: %r" % (bad,), Q.parse_host_group_id(bad), None)


@case("H2 the verdict: gone only on proof - a changed boot session, or (Linux) the leader gone AND every recorded pair gone AND no session member left")
def _():
    v = lambda rd, ev=None, **k: Q.host_group_verdict(LEAD, k.get("pairs"), hev(rd, k.get("members", ()), k.get("platform", "linux")))[:2]  # noqa: E731
    C.check("leader alive: alive", v(HReader(p500=("5000", 500))), ("alive", "leader_alive"))
    C.check("everything gone on this boot (Linux): gone", v(HReader()), ("gone", "gone"))
    C.check("the leader's pid reused by another process: that process is NOT the leader, not alive; the group is gone", v(HReader(p500=("9999", 500))), ("gone", "reused"))
    C.check("a recorded child still alive (same pid AND start time): alive, even though the leader is gone", v(HReader(p501=("5010", 500)), pairs=[[501, "5010"]]), ("alive", "member_alive"))
    C.check("a recorded child whose pid was reused (another start time) is not alive", v(HReader(p501=("7777", 501)), pairs=[[501, "5010"]]), ("gone", "gone"))
    C.check("an escaped child (own session) that was recorded is alive: keeps the group from being gone", v(HReader(p502=("5020", 502)), pairs=[[502, "5020"]]), ("alive", "member_alive"))
    C.check("a session member the pairs never saw (Linux scan) is alive", v(HReader(p503=("5030", 500)), members=[503]), ("alive", "session_member_alive"))
    C.check("the leader's own pid in the session scan after a reuse is not a member", v(HReader(p500=("9999", 500)), members=[500]), ("gone", "reused"))
    C.check("macOS: the leader gone proves nothing about the rest: unverifiable (remainder_unverified)", v(HReader(), platform="darwin"), ("unverifiable", "remainder_unverified"))
    C.check("macOS, a recorded child alive is still reported alive", v(HReader(p501=("5010", 500)), pairs=[[501, "5010"]], platform="darwin"), ("alive", "member_alive"))
    C.check("a platform the scan does not exist for: unverifiable", v(HReader(), platform="plan9"), ("unverifiable", "remainder_unverified"))
    C.check("a changed boot session is a barrier: gone (every process of that boot is dead), whatever the platform", v(HReader(boot="boot-2", p500=("5000", 500)), platform="darwin"), ("gone", "other_boot"))
    C.check("... and the pids of the other boot are not even looked at", v(HReader(boot="boot-2", p501=("5010", 500)), pairs=[[501, "5010"]]), ("gone", "other_boot"))

    class Broken(HReader):
        def start_time(self, pid):
            raise WorkerError("unverifiable", "cannot read", {})
    C.check("an unreadable process fact is unverifiable, never gone", v(Broken()), ("unverifiable", "identity_unverifiable"))
    ev = Q.HostEvidence(reader=HReader(), session_members=lambda sid: (_ for _ in ()).throw(OSError("proc")), platform="linux", tree=lambda: None)
    C.check("a session scan that fails is unverifiable, never gone", Q.host_group_verdict(LEAD, None, ev)[:2], ("unverifiable", "scan_failed"))


@case("H3 settlement findings: created(id) from what the launch recorded, removed only on a proven-gone group, present while the leader runs, inconclusive otherwise - never never_sent")
def _():
    oid = Q.host_group_id(LEAD)
    s = lambda row, ev, **k: Q.settle_host_group(row, ev, **k)  # noqa: E731
    r = s(hrow("open"), hev(HReader(), live={"wf-wrk-abcd1234-n1": LEAD}))
    C.check("open + the identity of the started leader: created(id)", r.finding, ("created", oid))
    tree = {"name": "wf-wrk-abcd1234-n1", "leader": LEAD.to_dict(), "pairs": [[500, "5000"]]}
    C.check("open + only the durable tree record (the controller died before confirm): created(id) from the record", s(hrow("open"), hev(HReader(), tree=tree)).finding, ("created", oid))
    C.check("a tree record of another worker is not this obligation's", s(hrow("open"), hev(HReader(), tree=dict(tree, name="other"))).finding[0], "inconclusive")
    C.check("open and nothing recorded: inconclusive (the launch may or may not have happened) - never never_sent, never removed", (s(hrow("open"), hev(HReader())).finding, s(hrow("unknown"), hev(HReader())).code),
            (("inconclusive", "identity_unrecorded"), "unverifiable"))
    C.check("held, everything gone on this boot: removed(id)", s(hrow(oid=oid), hev(HReader(), tree=tree)).finding, ("removed", oid))
    C.check("held, the leader runs, a controller (no signalling): present(id)", s(hrow(oid=oid), hev(HReader(p500=("5000", 500)))).finding, ("present", oid))
    C.check("held, a recorded child survives: inconclusive(member_alive) - unknown, blocks", s(hrow(oid=oid), hev(HReader(p501=("5010", 500)), tree=dict(tree, pairs=[[501, "5010"]]))).finding, ("inconclusive", "member_alive"))
    C.check("held, macOS, leader gone: inconclusive(remainder_unverified)", s(hrow(oid=oid), hev(HReader(), platform="darwin")).finding, ("inconclusive", "remainder_unverified"))
    C.check("held, another boot: removed(id) (the barrier)", s(hrow(oid=oid), hev(HReader(boot="boot-2"), platform="darwin")).finding, ("removed", oid))
    C.check("an unknown row with a recorded id is settled like a held one", s(hrow("unknown", oid), hev(HReader())).finding, ("removed", oid))
    C.check("a malformed recorded id is no conclusion", s(hrow(oid="junk"), hev(HReader())).finding, ("inconclusive", "bad_object_id"))
    names = set()
    for st, o in (("open", None), ("held", oid), ("unknown", oid)):
        for rd in (HReader(), HReader(p500=("5000", 500)), HReader(boot="b2"), HReader(p501=("1", 500))):
            names.add(s(hrow(st, o), hev(rd, platform="darwin", live={"wf-wrk-abcd1234-n1": LEAD})).finding[0])
    C.check("whatever the world: the findings are only created / present / removed / inconclusive", sorted(names), ["created", "inconclusive", "present", "removed"])


@case("H4 the verifier signals a live leader's group (identity-verified killpg, SIGKILL) and re-verifies; what survives the signal is unknown; a controller never signals")
def _():
    oid = Q.host_group_id(LEAD)
    rd = HReader(p500=("5000", 500), p501=("5010", 500))
    ops = HOps(rd)
    r = Q.settle_host_group(hrow(oid=oid), hev(rd, ops=ops), may_signal=True)
    C.check("one killpg to the leader's group, then everything is gone: removed(id)", (ops.sent, r.finding), ([(500, int(__import__("signal").SIGKILL))], ("removed", oid)))
    rd = HReader(p500=("5000", 500))
    ops = HOps(rd)
    Q.settle_host_group(hrow(oid=oid), hev(rd, ops=ops), may_signal=False)
    C.check("a controller's confirm never signals", ops.sent, [])
    rd = HReader(p500=("5000", 500), p501=("5010", 500))
    ops = HOps(rd, survive=[500])
    r = Q.settle_host_group(hrow(oid=oid), hev(rd, ops=ops), may_signal=True)
    C.check("a leader that survives the signal: inconclusive (leader_alive_after_signal), not gone, not retried in a loop", (r.finding, len(ops.sent)), (("inconclusive", "leader_alive_after_signal"), 1))
    rd = HReader(p500=("9999", 500))                   # the pid was reused: the recorded leader is gone, the reused process is NOT signalled
    ops = HOps(rd)
    r = Q.settle_host_group(hrow(oid=oid), hev(rd, ops=ops), may_signal=True)
    C.check("a reused leader pid is never signalled (identity mismatch sends nothing)", (ops.sent, r.finding), ([], ("removed", oid)))
    rd = HReader(p500=("5000", 500), p777=("7770", 777))
    ops = HOps(rd)
    tree = {"name": "wf-wrk-abcd1234-n1", "leader": LEAD.to_dict(), "pairs": [[500, "5000"], [777, "7770"]]}
    r = Q.settle_host_group(hrow(oid=oid), hev(rd, ops=ops, tree=tree), may_signal=True)
    C.check("an escaped child (its own session) outlives the group kill: unknown with the member named, never released", (r.finding, r.flags), (("inconclusive", "member_alive"), ("members:777",)))


@case("H4b a signal that cannot be sent (EPERM, an unusable descriptor) concludes nothing: inconclusive(signal_failed), the verifier does not crash")
def _():
    oid = Q.host_group_id(LEAD)
    rd = HReader(p500=("5000", 500))

    class Refusing(HOps):
        def killpg(self, pgid, sig):
            raise PermissionError(1, "not permitted")
    r = Q.settle_host_group(hrow(oid=oid), hev(rd, ops=Refusing(rd)), may_signal=True)
    C.check("inconclusive(signal_failed)", (r.finding, r.code), (("inconclusive", "signal_failed"), "termination_unverified"))


@case("H5 Quiescer.settle: host rows settle without the daemon (a lost continuity does not touch them) and next to Docker rows; a quiescer with no host evidence is inconclusive")
def _():
    w = QW()
    h = w.row(kind="host_process_group", name="wf-wrk-abcd1234-n1", nonce="n1", state="held", object_id=Q.host_group_id(LEAD), ever_held=1)
    c = w.row(name="h5c", nonce="n-h5c")
    w.verifier()
    w.dr[0] = "dr-other"                               # the daemon's data root changed: continuity is lost for every Docker object
    before = len(mutating(w.fake))
    r = w.settle(host=hev(HReader()))
    C.check("the host group is released-able (removed) although the daemon's continuity is lost", finding(r[h["obligation_id"]]), ("removed", Q.host_group_id(LEAD)))
    C.check("the container obligation is inconclusive on the same pass", finding(r[c["obligation_id"]])[0], "inconclusive")
    C.check("no Docker mutation happened on that pass", len(mutating(w.fake)) - before, 0)
    r = w.settle()
    C.check("no host evidence wired: inconclusive, never a guess", finding(r[h["obligation_id"]]), ("inconclusive", "no_host_evidence"))


# ── epilogue ──────────────────────────────────────────────────────────────────────────────────────
def finish():
    for f in FENCES:
        try:
            f.close()
        except Exception:  # noqa: BLE001
            pass
    for f in FAKES:
        f.stop()
    T.cleanup(ROOT)
    T.cleanup(SOCKDIR)
    C.done()


finish()
