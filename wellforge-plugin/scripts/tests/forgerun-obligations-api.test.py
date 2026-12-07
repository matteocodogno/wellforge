#!/usr/bin/env python3
"""forgerun schema v2 - the obligations API (WF-008 T2; plan.md 7.3 per-write revalidation, 7.4
inspector protocol, 7.5 recovery, 7.1 events and replay, 10.5 exposures).

The inspector here is a registered callback driven by a script (a fake): WF-008's Docker-backed
inspector is T7. No Docker, no network.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-obligations-api.test.py
"""
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import Store, hooks, migrations, obligations as OB  # noqa: E402
from forgerun.errors import StoreError  # noqa: E402

C = T.Checker("forgerun-obligations-api")
ROOT = T.make_tmp()


def refusal(fn):
    try:
        fn()
    except StoreError as exc:
        return exc
    return None


def code_of(fn):
    try:
        fn()
    except StoreError as exc:
        return exc.code
    return None


# ══ 7.3: schema compatibility is revalidated inside every write transaction ══════════════════
W = T.World(ROOT, "reval")
before = W.s.info()["schema_version"]
W.task()  # a write: verifies the contract once (first write) - nothing wrong yet
C.check("an unmodified v2 store writes", W.s.get_run(W.run_id)["state"], "open")

ext = W.raw()
ext.execute("DROP TRIGGER g5_close")  # another connection alters the schema after this client verified
C.check("a dropped trigger is detected by the next write (schema_version changed): store_corrupted",
        code_of(lambda: W.task()), "store_corrupted")
n_tasks = len(W.s.get_run(W.run_id)["tasks"])
C.check("and that write changed nothing", n_tasks, 1)
W.s.close()

W = T.World(ROOT, "reval2")
W.task()
ext = W.raw()
sql = ext.execute("SELECT sql FROM sqlite_master WHERE name = 'g2_task_end'").fetchone()[0]
ext.execute("DROP TRIGGER g2_task_end")
ext.execute(sql.replace("OLD.state IS NOT NEW.state", "0"))  # altered in place: same name, weaker body
C.check("a trigger altered in place (same name) is detected: store_corrupted", code_of(lambda: W.task()), "store_corrupted")

W = T.World(ROOT, "reval3")
W.task()
ext = W.raw()
ext.execute("PRAGMA user_version = 3")
C.check("a store whose user_version is no longer 2 is refused by the next write: schema_unsupported",
        code_of(lambda: W.task()), "schema_unsupported")
ext.execute("PRAGMA user_version = 1")
C.check("... and a downgraded user_version too", code_of(lambda: W.task()), "schema_unsupported")
ext.execute("PRAGMA user_version = 2")
C.check("restored, writes work again", code_of(lambda: W.task()), None)

W = T.World(ROOT, "reval4")
W.task()
ext = W.raw()
ext.execute("DELETE FROM meta WHERE key = 'schema_contract'")
ext.execute("CREATE TABLE stray (k TEXT)")  # schema change: the cookie moves, the contract is checked
C.check("a missing contract record is store_corrupted", code_of(lambda: W.task()), "store_corrupted")

W = T.World(ROOT, "reval5")
W.task()
ext = W.raw()
ext.execute("DROP INDEX resource_obligations_tombstone_guard")
C.check("a dropped v2 index is store_corrupted too (the contract covers every v2 table, index and trigger)",
        code_of(lambda: W.task()), "store_corrupted")
W7 = T.World(ROOT, "reval7")
W7.task()
ext = W7.raw()
ext.execute("CREATE INDEX someone_elses_idx ON tasks (ref)")
ext.execute("DROP TRIGGER plans_no_update")  # WF-007's own guards are WF-007's business, not the v2 contract's
C.check("an object outside the v2 set (an index, a v1 trigger) is not the contract's concern",
        code_of(lambda: W7.task()), None)
doc = W.s.doctor()
sch = [c for c in doc["checks"] if c["name"] == "schema"][0]
C.check("doctor reports it on the schema check", (sch["ok"], sch.get("code")), (False, "store_corrupted"))
W2 = T.World(ROOT, "reval6")
sch = [c for c in W2.s.doctor()["checks"] if c["name"] == "schema"][0]
C.check("doctor is green on an unmodified store", (sch["ok"], sch.get("code")), (True, None))


# ══ 7.4: the inspector registry is once per process; nothing observes without it ═══════════
W = T.World(ROOT, "reg")
K = W.lease()
C.check("observing with no registered inspector is inspector_unregistered",
        code_of(lambda: OB.observe(W.s, K["attempt_id"], mode="confirm",
                                   authority=OB.Controller(K["holder"], K["token"]), request_id="o-1")),
        "inspector_unregistered")
try:
    OB.register_inspector(object())
    C.check("an object without observe() is refused", "accepted", "ValueError")
except ValueError:
    C.check("an object without observe() is refused", "ValueError", "ValueError")


class Fake:
    """A scripted inspector. `plan(snapshot, mode, authority)` returns the observations; `calls`
    keeps what the store handed over (snapshot, mode, authority, deadline)."""

    def __init__(self):
        self.calls = []
        self.plan = lambda snap, mode, authority: []

    def observe(self, snapshot, *, mode, authority, deadline):
        self.calls.append({"snapshot": snapshot, "mode": mode, "authority": authority, "deadline": deadline})
        return self.plan(snapshot, mode, authority)


FAKE = Fake()
OB.register_inspector(FAKE)
C.check("a second registration is refused (once per process)", code_of(lambda: OB.register_inspector(Fake())), "conflict")
C.check("registering the same inspector again is refused too", code_of(lambda: OB.register_inspector(FAKE)), "conflict")

# ══ attempt_bindings: written once, by the holder, before the first obligation ═════════════
DIG = T.DIGEST
Wb = T.World(ROOT, "bind")
Kb = Wb.lease()
BIND = dict(attempt_id=Kb["attempt_id"], holder=Kb["holder"], token=Kb["token"], node_id=T.NODE,
            node_binding_digest=DIG, runtime_id=T.RUNTIME, profile="autonomous")
C.check("a binding by a stale holder is stale_lease",
        code_of(lambda: OB.bind_attempt(Wb.s, **dict(BIND, holder="mallory"))), "stale_lease")
C.check("a binding with a wrong token is stale_lease",
        code_of(lambda: OB.bind_attempt(Wb.s, **dict(BIND, token=BIND["token"] + 1))), "stale_lease")
C.check("a binding for an attempt that does not exist is not_found",
        code_of(lambda: OB.bind_attempt(Wb.s, **dict(BIND, attempt_id="nope"))), "not_found")
C.check("a binding for an attempt of another lease is stale_lease",
        code_of(lambda: OB.bind_attempt(Wb.s, **dict(BIND, attempt_id=Wb.lease(holder="w2")["attempt_id"]))), "stale_lease")
r = OB.bind_attempt(Wb.s, request_id="b-1", **BIND)
C.check("the holder binds the attempt", (r["attempt_id"], r["runtime_id"], r["profile"]),
        (Kb["attempt_id"], T.RUNTIME, "autonomous"))
C.check("the same request again returns the recorded result and writes nothing",
        OB.bind_attempt(Wb.s, request_id="b-1", **BIND), r)
C.check("a second binding of the attempt (another request) is conflict (written once)",
        code_of(lambda: OB.bind_attempt(Wb.s, request_id="b-2", **dict(BIND, runtime_id="rt-9"))), "conflict")
ev = [e for e in Wb.s._conn.execute("SELECT type, run_id, task_id, attempt_id, data FROM journal WHERE type = 'attempt.bound'")]
C.check("attempt.bound is journaled with the run, task and attempt", [(e[0], e[1], e[2], e[3]) for e in ev],
        [("attempt.bound", Wb.run_id, Kb["task_id"], Kb["attempt_id"])])
C.check("... carrying every column", sorted(json.loads(ev[0][4])), sorted(
    ["attempt_id", "node_id", "node_binding_digest", "runtime_id", "profile", "bound_at"]))

# ══ open: controller holder check, binding, seal, uniqueness, idempotency ═════════════════
OPEN = dict(holder=Kb["holder"], token=Kb["token"], attempt_id=Kb["attempt_id"], kind="container", role="worker",
            name="wf-run-1-worker", nonce="n" * 32, runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT)
Wu = T.World(ROOT, "unbound")
Ku = Wu.lease()
C.check("an obligation on an attempt with no binding is invalid_transition",
        code_of(lambda: OB.open(Wu.s, **dict(OPEN, holder=Ku["holder"], token=Ku["token"], attempt_id=Ku["attempt_id"]))),
        "invalid_transition")
C.check("a stale holder cannot open an obligation", code_of(lambda: OB.open(Wb.s, **dict(OPEN, holder="x"))), "stale_lease")
e = refusal(lambda: OB.open(Wb.s, **dict(OPEN, runtime_id="rt-other")))
C.check("a runtime other than the binding's is invalid_transition, refused by the API (binding_mismatch)",
        (e.code, e.detail.get("reason")), ("invalid_transition", "binding_mismatch"))
try:
    OB.open(Wb.s, **dict(OPEN, kind="pod"))
    C.check("an unknown kind is a ValueError", "accepted", "ValueError")
except ValueError:
    C.check("an unknown kind is a ValueError", "ValueError", "ValueError")
try:
    OB.open(Wb.s, **dict(OPEN, kind="tombstone"))
    C.check("a tombstone needs guards and a verifier authority (ValueError)", "accepted", "ValueError")
except ValueError:
    C.check("a tombstone needs guards and a verifier authority (ValueError)", "ValueError", "ValueError")
o1 = OB.open(Wb.s, request_id="open-1", **OPEN)
C.check("open returns the obligation, state open, revision 0",
        (o1["state"], o1["revision"], o1["obligation_id"].startswith("obl-")), ("open", 0, True))
row = dict(zip(("state", "revision", "object_id", "ever_held", "node_id", "runtime_id", "daemon_id", "endpoint",
                "kind", "role", "name", "nonce", "run_id", "task_id", "attempt_id"),
               Wb.s._conn.execute("SELECT state, revision, object_id, ever_held, node_id, runtime_id, daemon_id, "
                                  "endpoint, kind, role, name, nonce, run_id, task_id, attempt_id "
                                  "FROM resource_obligations WHERE obligation_id = ?", (o1["obligation_id"],)).fetchone()))
C.check("the row records the identity and starts open/0/no object",
        row, {"state": "open", "revision": 0, "object_id": None, "ever_held": 0, "node_id": T.NODE,
              "runtime_id": T.RUNTIME, "daemon_id": T.DAEMON, "endpoint": T.ENDPOINT, "kind": "container",
              "role": "worker", "name": "wf-run-1-worker", "nonce": "n" * 32, "run_id": Wb.run_id,
              "task_id": Kb["task_id"], "attempt_id": Kb["attempt_id"]})
C.check("the same request again returns the recorded result", OB.open(Wb.s, request_id="open-1", **OPEN), o1)
C.check("the same request id with other arguments is conflict",
        code_of(lambda: OB.open(Wb.s, request_id="open-1", **dict(OPEN, name="other"))), "conflict")
C.check("a second obligation with the same (runtime, name) is conflict",
        code_of(lambda: OB.open(Wb.s, request_id="open-dup", **OPEN)), "conflict")
ev = Wb.s._conn.execute("SELECT run_id, task_id, attempt_id, request_id, data FROM journal WHERE type = 'obligation.opened'").fetchall()
C.check("obligation.opened is journaled once, tagged run/task/attempt/request",
        [tuple(e[:4]) for e in ev], [(Wb.run_id, Kb["task_id"], Kb["attempt_id"], "open-1")])
C.check("... with the whole row in the event", json.loads(ev[0][4])["obligation_id"], o1["obligation_id"])
# expiry found by the holder: committed, refused
Wb.clock.advance(601)
from forgerun import replay as RP  # noqa: E402
Wn = T.World(ROOT, "noobligations")
Wn.lease()
C.check("a store that never opened an obligation replays and reads back in exactly the v1 shape (AC-13.7)",
        (sorted(RP.stored(Wn.s._conn)), sorted(RP.rebuild(Wn.s._conn)["tables"])),
        (sorted(RP.V1_MATERIALIZED), sorted(RP.V1_MATERIALIZED)))
C.check("an expired lease cannot open an obligation (lease_expired)",
        code_of(lambda: OB.open(Wb.s, **dict(OPEN, name="late"))), "lease_expired")
Wb.clock.set("2026-01-01T00:00:00.000000Z")

# ══ seal: insert-only; after it no non-tombstone obligation ════════════════════════════════
Ws = T.World(ROOT, "seal")
Ks = Ws.lease()
OPENs = dict(OPEN, holder=Ks["holder"], token=Ks["token"], attempt_id=Ks["attempt_id"])
OB.bind_attempt(Ws.s, attempt_id=Ks["attempt_id"], holder=Ks["holder"], token=Ks["token"], node_id=T.NODE,
                node_binding_digest=DIG, runtime_id=T.RUNTIME, profile="autonomous", request_id="bs")
g = OB.open(Ws.s, request_id="og", **OPENs)
sealed = OB.seal_attempt(Ws.s, attempt_id=Ks["attempt_id"], seal_id="seal-A", sealed_by="verifier-1", request_id="s-1")
C.check("sealing records the seal", (sealed["attempt_id"], sealed["seal_id"]), (Ks["attempt_id"], "seal-A"))
C.check("the same request seals again idempotently", OB.seal_attempt(
    Ws.s, attempt_id=Ks["attempt_id"], seal_id="seal-A", sealed_by="verifier-1", request_id="s-1"), sealed)
C.check("another seal for the attempt is conflict (insert-only)", code_of(lambda: OB.seal_attempt(
    Ws.s, attempt_id=Ks["attempt_id"], seal_id="seal-B", sealed_by="v2", request_id="s-2")), "conflict")
e = refusal(lambda: OB.open(Ws.s, **dict(OPENs, name="after-seal")))
C.check("after the seal a non-tombstone obligation is attempt_sealed, refused by the API (not only the trigger)",
        (e.code, "rule" in e.detail), ("attempt_sealed", False))
C.check("sealing a missing attempt is not_found", code_of(lambda: OB.seal_attempt(
    Ws.s, attempt_id="nope", seal_id="s", sealed_by="v", request_id="s-3")), "not_found")
V = OB.Verifier("seal-A", "ops")
tb = OB.open(Ws.s, kind="tombstone", role="tombstone", name="wf-run-1-worker", nonce="t" * 32, guards=g["obligation_id"],
             attempt_id=Ks["attempt_id"], runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT,
             holder=None, token=None, authority=V, request_id="open-tomb")
C.check("a tombstone is opened by the verifier on a sealed attempt", (tb["state"], tb["revision"]), ("open", 0))
C.check("a tombstone with a verifier of another seal is refused",
        code_of(lambda: OB.open(Ws.s, kind="tombstone", role="tombstone", name="t2", nonce="u" * 32,
                                guards=g["obligation_id"], attempt_id=Ks["attempt_id"], runtime_id=T.RUNTIME,
                                daemon_id=T.DAEMON, endpoint=T.ENDPOINT, holder=None, token=None,
                                authority=OB.Verifier("wrong", "ops"))), "invalid_transition")
Wt = T.World(ROOT, "tomb-unsealed")
Kt = Wt.lease()
OB.bind_attempt(Wt.s, attempt_id=Kt["attempt_id"], holder=Kt["holder"], token=Kt["token"], node_id=T.NODE,
                node_binding_digest=DIG, runtime_id=T.RUNTIME, profile="autonomous")
gt = OB.open(Wt.s, **dict(OPEN, holder=Kt["holder"], token=Kt["token"], attempt_id=Kt["attempt_id"]))
C.check("a tombstone on an unsealed attempt is refused", code_of(lambda: OB.open(
    Wt.s, kind="tombstone", role="tombstone", name="t", nonce="t" * 32, guards=gt["obligation_id"],
    attempt_id=Kt["attempt_id"], runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT, holder=None,
    token=None, authority=OB.Verifier("x", "ops"))), "invalid_transition")


# ══ 7.4 / 7.2: findings map to states in the store; the commit revalidates ═════════════════
_n = [0]


def setup(kind="container", name=None, runtime=T.RUNTIME):
    """A fresh store with a leased, bound attempt and one open obligation of `kind`."""
    _n[0] += 1
    w = T.World(ROOT, "obs%d" % _n[0])
    k = w.lease()
    OB.bind_attempt(w.s, attempt_id=k["attempt_id"], holder=k["holder"], token=k["token"], node_id=T.NODE,
                    node_binding_digest=DIG, runtime_id=runtime, profile="autonomous")
    o = OB.open(w.s, holder=k["holder"], token=k["token"], attempt_id=k["attempt_id"], kind=kind, role="r",
                name=name or "res-%d" % _n[0], nonce="n" * 32, runtime_id=runtime, daemon_id=T.DAEMON,
                endpoint=T.ENDPOINT)
    return w, k, o["obligation_id"]


def row(w, oid):
    cur = w.s._conn.execute("SELECT * FROM resource_obligations WHERE obligation_id = ?", (oid,))
    return dict(zip([d[0] for d in cur.description], cur.fetchone()))


def counter(prefix="q"):
    _n[0] += 1
    return "%s-%d" % (prefix, _n[0])


def observe_with(w, k, oid, finding, *, mode="confirm", authority=None, between=None, drop=(), extra=(), **over):
    """Run observe() with the fake inspector reporting `finding` for `oid`; `between(w)` runs in the
    inspection phase (outside any write transaction). Returns (report entry for oid, report)."""
    def plan(snap, m, a):
        r = [x for x in snap["obligations"] if x["obligation_id"] == oid][0]
        if between:
            between(w)
        base = dict(obligation_id=oid, based_on_revision=r["revision"], node_binding_digest=DIG,
                    runtime_id=r["runtime_id"], daemon_id=r["daemon_id"], endpoint=r["endpoint"],
                    daemon_epoch="epoch-1", finding=finding)
        base.update(over)
        return [OB.Observation(**base)] + list(extra)
    FAKE.plan = plan
    if authority is None:
        authority = OB.Controller(k["holder"], k["token"]) if mode == "confirm" else OB.Verifier("seal-%s" % k["attempt_id"], "ops")
    rep = OB.observe(w.s, k["attempt_id"], mode=mode, authority=authority, request_id=counter(),
                     current_node_binding_digest=None)
    ent = [e for e in rep["obligations"] if e["obligation_id"] == oid]
    return (ent[0] if ent else None), rep


def seal(w, k):
    OB.seal_attempt(w.s, attempt_id=k["attempt_id"], seal_id="seal-%s" % k["attempt_id"], sealed_by="ops",
                    request_id=counter("seal"))


def cols(w, oid):
    r = row(w, oid)
    return (r["state"], r["revision"], r["object_id"], r["ever_held"], r["barrier_ref"])


def steps(w, k, oid, *path):
    """Bring the obligation to a start state through legal observations, controller steps first."""
    for mode, finding, over in path:
        if mode == "reconcile" and _seal_missing(w, k):
            seal(w, k)
        e, _ = observe_with(w, k, oid, finding, mode=mode, **over)
        assert e["outcome"] == "applied", (finding, e)


def _seal_missing(w, k):
    return w.s._conn.execute("SELECT 1 FROM attempt_seals WHERE attempt_id = ?", (k["attempt_id"],)).fetchone() is None


HELD = [("confirm", ("created", "ctr-1"), {})]
UNK = [("confirm", ("inconclusive", "timeout"), {})]
UNK_HELD = HELD + [("confirm", ("inconclusive", "timeout"), {})]
QUAR = [("reconcile", ("contained", ["c1"]), {})]
# (description, kind, start path, mode, finding, over, expected: ("applied", columns) | ("unchanged",) | ("rejected", reason))
SCENARIOS = [
    ("open + created(id) -> held (object id, ever_held)", "container", [], "confirm", ("created", "ctr-1"), {},
     ("applied", ("held", 1, "ctr-1", 1, None))),
    ("open + present(id) -> held", "container", [], "confirm", ("present", "ctr-1"), {},
     ("applied", ("held", 1, "ctr-1", 1, None))),
    ("held + removed(recorded id) -> released", "container", HELD, "confirm", ("removed", "ctr-1"), {},
     ("applied", ("released", 2, "ctr-1", 1, None))),
    ("held + removed(another id) is stale", "container", HELD, "confirm", ("removed", "other"), {},
     ("rejected", "object_id_mismatch")),
    ("held + created(another id) is stale", "container", HELD, "confirm", ("created", "ctr-2"), {},
     ("rejected", "object_id_mismatch")),
    ("unknown (was held) + present(another id) is stale", "container", UNK_HELD, "confirm", ("present", "other"), {},
     ("rejected", "object_id_mismatch")),
    ("a finding the store does not know is stale", "container", [], "confirm", ("teleported", "x"), {},
     ("rejected", "finding_unknown")),
    ("a finding that is not a (name, argument) pair is stale", "container", [], "confirm", "created", {},
     ("rejected", "finding_unknown")),
    ("a finding argument that is not JSON is stale", "container", [], "confirm", ("created", object()), {},
     ("rejected", "finding_invalid")),
    ("created with an empty id is stale", "container", [], "confirm", ("created", ""), {},
     ("rejected", "finding_invalid")),
    ("created with a non-string id is stale", "container", [], "confirm", ("created", 5), {},
     ("rejected", "finding_invalid")),
    ("unknown (was held) + removed(another id) is stale", "container", UNK_HELD, "confirm", ("removed", "other"), {},
     ("rejected", "object_id_mismatch")),
    ("a quarantined volume has no present(id) (it settles by removed or absent_after_barrier)", "volume", QUAR,
     "reconcile", ("present", "vol-1"), {}, ("rejected", "finding_inapplicable")),
    ("a volume has no tombstone_established", "volume", [], "reconcile", ("tombstone_established", "t"), {},
     ("rejected", "finding_inapplicable")),
    ("a contained finding whose argument is not JSON is stale", "volume", [], "reconcile", ("contained", object()), {},
     ("rejected", "finding_invalid")),
    ("a volume that was held cannot be settled as never created (never_sent)", "container", UNK_HELD, "reconcile",
     ("never_sent", 1), {}, ("rejected", "finding_inapplicable")),
    ("a volume that was held cannot be settled as absent_after_barrier", "volume", UNK_HELD, "reconcile",
     ("absent_after_barrier", "b"), {}, ("rejected", "finding_inapplicable")),
    ("held + present(recorded id) changes nothing", "container", HELD, "confirm", ("present", "ctr-1"), {},
     ("unchanged",)),
    ("open + removed(id) citing the create's 2xx -> released with object_id and ever_held (crash after a 201)",
     "container", [], "confirm", ("removed", "ctr-9"), {"journal_pos": 7},
     ("applied", ("released", 1, "ctr-9", 1, None))),
    ("open + removed(id) without the create citation is stale", "container", [], "confirm", ("removed", "ctr-9"), {},
     ("rejected", "removed_without_citation")),
    ("unknown + removed(id) citing the create is released", "container", UNK, "confirm", ("removed", "ctr-9"),
     {"journal_pos": 7}, ("applied", ("released", 2, "ctr-9", 1, None))),
    ("open + inconclusive -> unknown", "container", [], "confirm", ("inconclusive", "timeout"), {},
     ("applied", ("unknown", 1, None, 0, None))),
    ("held + inconclusive -> unknown (ever_held stays)", "container", HELD, "confirm", ("inconclusive", "lost"), {},
     ("applied", ("unknown", 2, "ctr-1", 1, None))),
    ("unknown + inconclusive changes nothing", "container", UNK, "confirm", ("inconclusive", "again"), {},
     ("unchanged",)),
    ("unknown + present(id) -> held", "container", UNK, "confirm", ("present", "ctr-1"), {},
     ("applied", ("held", 2, "ctr-1", 1, None))),
    ("unknown (was held) + removed(recorded id) -> released", "container", UNK_HELD, "confirm", ("removed", "ctr-1"), {},
     ("applied", ("released", 3, "ctr-1", 1, None))),
    ("a controller may not report contained", "volume", [], "confirm", ("contained", ["c1"]), {},
     ("rejected", "finding_not_allowed")),
    ("a controller may not report never_sent", "container", [], "confirm", ("never_sent", 3), {},
     ("rejected", "finding_not_allowed")),
    ("volume open + contained -> quarantined", "volume", [], "reconcile", ("contained", ["c1"]), {},
     ("applied", ("quarantined", 1, None, 0, None))),
    ("container + contained is inapplicable (volume only)", "container", [], "reconcile", ("contained", ["c1"]), {},
     ("rejected", "finding_inapplicable")),
    ("held volume + contained is inapplicable (ever held)", "volume", HELD, "reconcile", ("contained", []), {},
     ("rejected", "finding_inapplicable")),
    ("quarantined + absent_after_barrier(ref) -> never_created with the barrier", "volume", QUAR, "reconcile",
     ("absent_after_barrier", "bar-1"), {}, ("applied", ("never_created", 2, None, 0, "bar-1"))),
    ("volume open + absent_after_barrier -> never_created", "volume", [], "reconcile",
     ("absent_after_barrier", "bar-2"), {}, ("applied", ("never_created", 1, None, 0, "bar-2"))),
    ("volume unknown + absent_after_barrier -> never_created", "volume", UNK, "reconcile",
     ("absent_after_barrier", "bar-3"), {}, ("applied", ("never_created", 2, None, 0, "bar-3"))),
    ("a container has no absent_after_barrier", "container", [], "reconcile", ("absent_after_barrier", "b"), {},
     ("rejected", "finding_inapplicable")),
    ("quarantined + removed(id) (present + removed in one observation) -> released", "volume", QUAR, "reconcile",
     ("removed", "vol-1"), {}, ("applied", ("released", 2, "vol-1", 1, None))),
    ("quarantined + inconclusive -> unknown", "volume", QUAR, "reconcile", ("inconclusive", "x"), {},
     ("applied", ("unknown", 2, None, 0, None))),
    ("container open + never_sent(pos) on a sealed attempt -> never_created", "container", [], "reconcile",
     ("never_sent", 5), {}, ("applied", ("never_created", 1, None, 0, None))),
    ("a volume has no never_sent", "volume", [], "reconcile", ("never_sent", 5), {},
     ("rejected", "finding_inapplicable")),
    ("held + never_sent is inapplicable", "container", HELD, "reconcile", ("never_sent", 5), {},
     ("rejected", "finding_inapplicable")),
]
for desc, kind, path, mode, finding, over, want in SCENARIOS:
    w, k, oid = setup(kind)
    steps(w, k, oid, *[p for p in path if p[0] == "confirm"])
    if mode == "reconcile" or any(p[0] == "reconcile" for p in path):
        seal(w, k)
        steps(w, k, oid, *[p for p in path if p[0] == "reconcile"])
    before = cols(w, oid)
    n_ev = w.s._conn.execute("SELECT COUNT(*) FROM journal").fetchone()[0]
    ent, rep = observe_with(w, k, oid, finding, mode=mode, **over)
    if want[0] == "applied":
        C.check("%s" % desc, (ent["outcome"], cols(w, oid)), ("applied", want[1]))
        C.check("%s: observed event journaled, replay identical" % desc,
                (w.s._conn.execute("SELECT COUNT(*) FROM journal WHERE type = 'obligation.observed' AND attempt_id = ?",
                                   (k["attempt_id"],)).fetchone()[0] >= 1, w.s.replay()["identical"]), (True, True))
    elif want[0] == "unchanged":
        C.check("%s" % desc, (ent["outcome"], cols(w, oid)), ("unchanged", before))
    else:
        C.check("%s" % desc, (ent["outcome"], ent.get("code"), ent.get("reason"), cols(w, oid)),
                ("rejected", "observation_stale", want[1], before))
        C.check("%s: journaled as obligation.rejected" % desc,
                w.s._conn.execute("SELECT COUNT(*) FROM journal WHERE type = 'obligation.rejected' AND attempt_id = ?",
                                  (k["attempt_id"],)).fetchone()[0], 1)

# a container made `never_created` because a held tombstone guards it
w, k, oid = setup("container")
seal(w, k)
tomb = OB.open(w.s, kind="tombstone", role="tombstone", name="res-tomb", nonce="t" * 32, guards=oid,
               attempt_id=k["attempt_id"], runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT,
               holder=None, token=None, authority=OB.Verifier("seal-%s" % k["attempt_id"], "ops"))["obligation_id"]
e, _ = observe_with(w, k, oid, ("tombstone_established", tomb), mode="reconcile")
C.check("tombstone_established(an OPEN tombstone) is not proof", (e["outcome"], e.get("reason")), ("rejected", "tombstone_unproven"))
e, _ = observe_with(w, k, tomb, ("created", "tomb-c"), mode="reconcile")
C.check("a tombstone: open + created(id) by the verifier -> held", (e["outcome"], cols(w, tomb)),
        ("applied", ("held", 1, "tomb-c", 1, None)))
e, _ = observe_with(w, k, oid, ("tombstone_established", "no-such"), mode="reconcile")
C.check("tombstone_established(an unknown obligation) is not proof", (e["outcome"], e.get("reason")),
        ("rejected", "tombstone_unproven"))
e, _ = observe_with(w, k, oid, ("tombstone_established", tomb), mode="reconcile")
C.check("container open + tombstone_established(held tombstone that guards it) -> never_created",
        (e["outcome"], cols(w, oid)), ("applied", ("never_created", 1, None, 0, None)))
e, _ = observe_with(w, k, tomb, ("removed", "tomb-c"), mode="reconcile")
C.check("a tombstone removed without a barrier is stale (barrier_required)", (e["outcome"], e.get("reason")),
        ("rejected", "barrier_required"))
e, _ = observe_with(w, k, tomb, ("removed", "tomb-c"), mode="reconcile", barrier_ref="barrier-7")
C.check("a tombstone removed with a barrier -> released, barrier recorded", (e["outcome"], cols(w, tomb)),
        ("applied", ("released", 2, "tomb-c", 1, "barrier-7")))

# ══ the commit revalidates what the inspection saw (plan 7.4 item 3) ═══════════════════════
def stale(desc, reason, kind="container", mode="confirm", between=None, path=(), **kw):
    w, k, oid = setup(kind)
    if path:
        steps(w, k, oid, *path)
    if mode == "reconcile":
        seal(w, k)
    before = cols(w, oid)
    ent, rep = observe_with(w, k, oid, kw.pop("finding", ("created", "ctr-1")), mode=mode, between=between, **kw)
    C.check(desc, (ent["outcome"], ent.get("code"), ent.get("reason"), cols(w, oid)),
            ("rejected", "observation_stale", reason, before if reason != "revision_changed" else cols(w, oid)))
    return w, k, oid, ent


def bump_revision(w):
    """A competing, legal write while the inspector is looking: held -> unknown (revision + 1). It runs
    in the inspection phase - it would block for the whole busy timeout were a write transaction open."""
    c = w.raw()
    c.execute("UPDATE resource_obligations SET state = 'unknown', revision = revision + 1")
    c.close()


w, k, oid, ent = stale("a revision that moved during inspection is observation_stale", "revision_changed", between=bump_revision)
C.check("... and the competing write stands", cols(w, oid)[:2], ("unknown", 1))
stale("a node binding that is neither current nor the attempt's is stale", "node_binding_changed",
      node_binding_digest="e" * 64)
stale("another runtime in the observation is stale", "runtime_mismatch", runtime_id="rt-other")
stale("another daemon in the observation is stale", "daemon_mismatch", daemon_id="dm-other")
stale("another endpoint in the observation is stale", "endpoint_mismatch", endpoint="unix:///other.sock")


def seal_now(w):
    """A verifier seals the attempt while the controller's observation is being made. (The inspection
    runs in a worker thread, so it writes through its own connection, as a separate process would.)"""
    c = w.raw()
    c.execute("INSERT INTO attempt_seals (attempt_id, seal_id, sealed_at, sealed_by, request_id) "
              "SELECT attempt_id, 'late', 'now', 'ops', 'r' FROM attempts")
    c.close()


stale("a controller observation committed after the attempt was sealed is stale", "attempt_sealed", between=seal_now)


def lease_lapses(w):
    w.clock.advance(601)


stale("a controller whose lease lapsed during inspection is stale", "lease_not_held", between=lease_lapses)
w, k, oid, ent = stale("a verifier holding another seal than the attempt's is stale", "seal_mismatch", mode="reconcile",
                       authority=OB.Verifier("not-the-seal", "ops"))


def retire_rt(w):
    c = w.raw()
    c.execute("INSERT INTO runtime_retirements (runtime_id, retirement_id, evidence_class, authorized_by, record, at) "
              "VALUES (?, 'r1', 'attested_loss', 'admin', '{}', 'now')", (T.RUNTIME,))
    c.close()


stale("an observation on a runtime retired meanwhile is stale", "runtime_retired", between=retire_rt)
w, k, oid = setup("container")
steps(w, k, oid, ("confirm", ("created", "c"), {}))


def release_meanwhile(w):
    c = w.raw()
    c.execute("UPDATE resource_obligations SET state = 'released', revision = revision + 1")
    c.close()


ent, _ = observe_with(w, k, oid, ("present", "c"), between=release_meanwhile)
C.check("an observation of an obligation that became terminal meanwhile is stale", (ent["outcome"], ent["reason"]),
        ("rejected", "obligation_terminal"))
w, k, oid = setup("container")
ent, rep = observe_with(w, k, oid, ("created", "c"), extra=[OB.Observation(
    obligation_id="obl-ghost", based_on_revision=0, node_binding_digest=DIG, runtime_id=T.RUNTIME,
    daemon_id=T.DAEMON, endpoint=T.ENDPOINT, daemon_epoch="e", finding=("created", "g"))])
ghost = [e for e in rep["obligations"] if e["obligation_id"] == "obl-ghost"]
C.check("an observation naming an obligation outside the attempt is rejected (unknown_obligation)",
        [(e["outcome"], e["reason"]) for e in ghost], [("rejected", "unknown_obligation")])
w, k, oid = setup("container")
dup = OB.Observation(obligation_id=oid, based_on_revision=0, node_binding_digest=DIG, runtime_id=T.RUNTIME,
                     daemon_id=T.DAEMON, endpoint=T.ENDPOINT, daemon_epoch="e", finding=("created", "c"))
ent, rep = observe_with(w, k, oid, ("created", "c"), extra=[dup])
C.check("a second observation of the same obligation is rejected (duplicate_observation)",
        sorted((e["outcome"], e.get("reason")) for e in rep["obligations"] if e["obligation_id"] == oid),
        sorted([("applied", None), ("rejected", "duplicate_observation")]))
# the Controller's own lease check accepts the node binding the node is on now
w, k, oid = setup("container")
FAKE.plan = lambda snap, m, a: [OB.Observation(
    obligation_id=oid, based_on_revision=0, node_binding_digest="f" * 64, runtime_id=T.RUNTIME, daemon_id=T.DAEMON,
    endpoint=T.ENDPOINT, daemon_epoch="e", finding=("created", "c"))]
rep = OB.observe(w.s, k["attempt_id"], mode="confirm", authority=OB.Controller(k["holder"], k["token"]),
                 request_id=counter(), current_node_binding_digest="f" * 64)
C.check("the node's current binding digest (when the caller names it) is accepted",
        rep["obligations"][0]["outcome"], "applied")

# the controller's authority is the lease, exactly: holder, token, and the attempt's own fence token
w, k, oid = setup("container")
for desc, auth in (("a controller with another holder", OB.Controller("mallory", k["token"])),
                   ("a controller with another token", OB.Controller(k["holder"], k["token"] + 1))):
    ent, _ = observe_with(w, k, oid, ("created", "c"), authority=auth)
    C.check("%s is stale (lease_not_held)" % desc, (ent["outcome"], ent.get("reason"), cols(w, oid)[0]),
            ("rejected", "lease_not_held", "open"))
w, k, oid = setup("container")
steps(w, k, oid, ("confirm", ("created", "c"), {}), ("confirm", ("removed", "c"), {}))
c = w.raw()
c.execute("UPDATE attempts SET state = 'lost', state_reason = 'session_not_found' WHERE attempt_id = ?", (k["attempt_id"],))
c.execute("UPDATE tasks SET state = 'pending' WHERE task_id = ?", (k["task_id"],))
second = w.s.claim(request_id=counter(), task_id=k["task_id"], holder="w", duration_s=600)
late = "late-%d" % _n[0]
T.without_trigger(c, "ob_insert_live", lambda: T.ob_insert(c, k, late, name="late-res"))  # an earlier attempt's, found late
c.close()
C.check("the lease of a LATER attempt does not open obligations on an earlier attempt (stale_lease)",
        code_of(lambda: OB.open(w.s, holder="w", token=second["token"], attempt_id=k["attempt_id"], kind="container",
                                role="r", name="old-attempt", nonce="n" * 32, runtime_id=T.RUNTIME,
                                daemon_id=T.DAEMON, endpoint=T.ENDPOINT)), "stale_lease")
ent, _ = observe_with(w, k, late, ("created", "c2"), authority=OB.Controller("w", second["token"]))
C.check("the lease of a LATER attempt of the task is not the authority of an earlier attempt's obligations",
        (ent["outcome"], ent.get("reason")), ("rejected", "lease_not_held"))
ent, _ = observe_with(w, k, late, ("created", "c2"), authority=OB.Controller("w", k["token"]))
C.check("... and the earlier attempt's own token is no longer the task's lease",
        (ent["outcome"], ent.get("reason")), ("rejected", "lease_not_held"))
w, k, oid = setup("container")
ent, _ = observe_with(w, k, oid, ("never_sent", 1), mode="reconcile", authority=OB.Verifier("seal-x", "ops"))
C.check("a verifier on an attempt nobody sealed is stale (seal_mismatch)", (ent["outcome"], ent.get("reason")),
        ("rejected", "seal_mismatch"))
w, k, oid = setup("container")
w.s._conn.execute("SELECT 1")
c = w.raw()
c.execute("UPDATE tasks SET state = 'recovery_required', state_reason = 'lease_expired'")
c.close()
ent, _ = observe_with(w, k, oid, ("created", "c"))
C.check("a controller whose task is no longer claimed/running is stale (lease_not_held)", (ent["outcome"], ent.get("reason")),
        ("rejected", "lease_not_held"))

# ── what the inspector is handed; what the caller can and cannot say ────────────────────────
w, k, oid = setup("container")
FAKE.calls.clear()
observe_with(w, k, oid, ("created", "c"))
call = FAKE.calls[-1]
C.check("the inspector gets a snapshot, the mode, the authority and a deadline",
        (sorted(call["snapshot"]), call["mode"], call["authority"], isinstance(call["deadline"], float)),
        (["attempt_id", "binding", "fence_counter", "holder", "obligations", "run_id", "seal", "task_id"],
         "confirm", OB.Controller(k["holder"], k["token"]), True))
C.check("... the snapshot's rows carry their revision", call["snapshot"]["obligations"][0]["revision"], 0)
import inspect  # noqa: E402
C.check("observe() takes no state, outcome or finding argument from the caller",
        sorted(inspect.signature(OB.observe).parameters),
        sorted(["store", "attempt_id", "mode", "authority", "request_id", "timeout_s", "timer",
                "current_node_binding_digest"]))
C.check("there is no public function that writes an obligation state",
        sorted(n for n in dir(OB) if not n.startswith("_") and callable(getattr(OB, n))
               and getattr(getattr(OB, n), "__module__", "") == OB.__name__ and n[0].islower()),
        sorted(["bind_attempt", "inspect_attempt", "list_obligations", "observe", "open", "reconcile_attempt",
                "record_credential_exposure", "register_inspector", "retire_runtime", "seal_attempt"]))
for bad_mode, bad_auth in (("confirm", None), ("reconcile", OB.Controller("w", 1)), ("bogus", OB.Controller("w", 1)),
                           ("bogus", OB.Verifier("s", "ops")), ("confirm", OB.Verifier("s", "ops"))):
    try:
        OB.observe(w.s, k["attempt_id"], mode=bad_mode, authority=bad_auth, request_id="x")
        C.check("mode %s with authority %r is a usage error" % (bad_mode, bad_auth), "accepted", "ValueError")
    except ValueError:
        C.check("mode %s with authority %r is a usage error" % (bad_mode, bad_auth), "ValueError", "ValueError")

# ── a failing, raising or hanging inspector changes nothing ─────────────────────────────────
w, k, oid = setup("container")
before = cols(w, oid)


def boom(snap, m, a):
    raise RuntimeError("docker unreachable")


FAKE.plan = boom
rep = OB.observe(w.s, k["attempt_id"], mode="confirm", authority=OB.Controller(k["holder"], k["token"]), request_id="boom-1")
C.check("an inspector that raises leaves the obligation as it was and says so",
        (cols(w, oid), rep["obligations"][0]["outcome"], rep["inspector"]["error"]), (before, "no_observation", "RuntimeError"))
FAKE.plan = lambda snap, m, a: [OB.Observation(oid, 0, DIG, T.RUNTIME, T.DAEMON, T.ENDPOINT, "e", ("created", "c"))]
rep = OB.observe(w.s, k["attempt_id"], mode="confirm", authority=OB.Controller(k["holder"], k["token"]),
                 request_id="hang-1", timer=lambda done, t: False)
C.check("an inspector that does not answer in time leaves it as it was",
        (cols(w, oid), rep["inspector"]["error"]), (before, "timeout"))
FAKE.plan = lambda snap, m, a: "not a list"
rep = OB.observe(w.s, k["attempt_id"], mode="confirm", authority=OB.Controller(k["holder"], k["token"]), request_id="bad-1")
C.check("an inspector answer that is not a list of observations changes nothing",
        (cols(w, oid), rep["inspector"]["error"]), (before, "invalid_answer"))
FAKE.plan = lambda snap, m, a: ["x"]
rep = OB.observe(w.s, k["attempt_id"], mode="confirm", authority=OB.Controller(k["holder"], k["token"]), request_id="bad-2")
C.check("... nor does one holding something else", (cols(w, oid), rep["inspector"]["error"]), (before, "invalid_answer"))
n_requests = w.s._conn.execute("SELECT COUNT(*) FROM requests WHERE operation = 'observe'").fetchone()[0]
C.check("a failed observation is not recorded as a request (a repeat is evaluated afresh)", n_requests, 0)

# ── idempotent by request id ────────────────────────────────────────────────────────────────
w, k, oid = setup("container")
FAKE.plan = lambda snap, m, a: [OB.Observation(oid, 0, DIG, T.RUNTIME, T.DAEMON, T.ENDPOINT, "e", ("created", "c"))]
auth = OB.Controller(k["holder"], k["token"])
r1 = OB.observe(w.s, k["attempt_id"], mode="confirm", authority=auth, request_id="idem-1")
calls = len(FAKE.calls)
r2 = OB.observe(w.s, k["attempt_id"], mode="confirm", authority=auth, request_id="idem-1")
C.check("the same request returns the recorded report; the inspector is not asked again",
        (r2, len(FAKE.calls)), (r1, calls))
C.check("the same request id with another mode/authority is conflict", code_of(lambda: OB.observe(
    w.s, k["attempt_id"], mode="confirm", authority=OB.Controller("w", 99), request_id="idem-1")), "conflict")
C.check("observing an attempt that does not exist is not_found", code_of(lambda: OB.observe(
    w.s, "nope", mode="confirm", authority=auth, request_id="idem-2")), "not_found")


# ══ G1-G5 in the API: the same refusal, with the obligations named (the triggers are the backstop) ══
def gate_case(state_path, kind="container"):
    """A claimed+running task with one obligation brought to the end of `state_path`."""
    w, k, oid = setup(kind)
    controller = [p for p in state_path if p[0] == "confirm"]
    steps(w, k, oid, *controller)
    return w, k, oid


def ids(exc):
    return sorted(o["obligation_id"] for o in exc.detail.get("obligations", []))


for label, path in (("an open", []), ("a held", HELD), ("an unknown", UNK)):
    w, k, oid = gate_case(path)
    e = refusal(lambda: w.s.complete(request_id=counter(), task_id=k["task_id"], holder=k["holder"], token=k["token"],
                                     outcome="succeeded"))
    C.check("complete with %s obligation: resource_obligation_open naming it" % label,
            (e.code if e else None, ids(e) if e else None), ("resource_obligation_open", [oid]))
    C.check("... with the exact total", e.detail["total"] if e else None, 1)
    C.check("... and nothing changed", (w.s.get_run(w.run_id)["tasks"][0]["state"], cols(w, oid)[0]),
            ("running", row(w, oid)["state"]))
    # the task is not claimed again (G1): put it back to pending the way a script could
    c = w.raw()
    c.execute("UPDATE tasks SET state = 'pending' WHERE task_id = ?", (k["task_id"],))
    c.close()
    e = refusal(lambda: w.s.claim(request_id=counter(), task_id=k["task_id"], holder="w2"))
    C.check("claim with %s obligation: resource_obligation_open naming it" % label,
            (e.code if e else None, ids(e) if e else None), ("resource_obligation_open", [oid]))

w, k, oid = gate_case(HELD + [("confirm", ("removed", "ctr-1"), {})])
r = w.s.complete(request_id=counter(), task_id=k["task_id"], holder=k["holder"], token=k["token"], outcome="succeeded")
C.check("complete passes once the obligation is released (the lifecycle of one attempt, plan 7.6)",
        r["outcome"], "succeeded")
C.check("... and replay is identical", w.s.replay()["identical"], True)

# non-blocking states do not gate
for label, kind, steps_ in (("a never_created", "container", [("reconcile", ("never_sent", 1), {})]),
                            ("a quarantined", "volume", [("reconcile", ("contained", []), {})])):
    w, k, oid = setup(kind)
    seal(w, k)
    steps(w, k, oid, *steps_)
    c = w.raw()
    c.execute("UPDATE tasks SET state = 'pending' WHERE task_id = ?", (k["task_id"],))
    c.close()
    C.check("claim passes with %s obligation" % label,
            code_of(lambda: w.s.claim(request_id=counter(), task_id=k["task_id"], holder="w2")), None)

# administrative end and resolve(ready) of a waiting task
def waiting(w, k, state, reason):
    c = w.raw()
    c.execute("UPDATE tasks SET state = ?, state_reason = ? WHERE task_id = ?", (state, reason, k["task_id"]))
    c.close()
    w.clock.advance(601)


w, k, oid = gate_case(HELD)
waiting(w, k, "recovery_required", "lease_expired")
for decision in ("failed", "cancelled"):
    e = refusal(lambda: w.s.resolve(request_id=counter(), task_id=k["task_id"], decision=decision, resolved_by="alice"))
    C.check("administrative end (%s) with a held obligation: resource_obligation_open naming it" % decision,
            (e.code if e else None, ids(e) if e else None), ("resource_obligation_open", [oid]))
w, k, oid = gate_case(HELD)
waiting(w, k, "needs_human", "effect_outcome_unknown")
e = refusal(lambda: w.s.resolve(request_id=counter(), task_id=k["task_id"], decision="ready", resolved_by="alice",
                                attempt="lost"))
C.check("resolve(ready) with a held obligation: resource_obligation_open naming it (a human cannot discharge it)",
        (e.code if e else None, ids(e) if e else None), ("resource_obligation_open", [oid]))
C.check("... and the attempt was not declared lost", w.s._conn.execute(
    "SELECT state FROM attempts WHERE attempt_id = ?", (k["attempt_id"],)).fetchone()[0], "running")

# close_run and resolve(run, closed)
w, k, oid = gate_case(HELD)
e = refusal(lambda: w.s.close_run(request_id=counter(), run_id=w.run_id, result="partial"))
C.check("close_run with a held obligation in the run: resource_obligation_open naming it",
        (e.code if e else None, ids(e) if e else None), ("resource_obligation_open", [oid]))
c = w.raw()
c.execute("UPDATE runs SET state = 'recovery_required', state_reason = 'plan_mismatch' WHERE run_id = ?", (w.run_id,))
c.close()
e = refusal(lambda: w.s.resolve(request_id=counter(), run_id=w.run_id, decision="closed", result="partial",
                                resolved_by="alice"))
C.check("resolve(run, closed) with a held obligation: resource_obligation_open naming it",
        (e.code if e else None, ids(e) if e else None), ("resource_obligation_open", [oid]))
w, k, oid = gate_case(HELD + [("confirm", ("removed", "ctr-1"), {})])
e = refusal(lambda: w.s.close_run(request_id=counter(), run_id=w.run_id, result="partial"))
C.check("close_run after the release is the ordinary refusal for a still-running task", e.code if e else None,
        "invalid_transition")

# the detail is bounded, the total exact
w, k, oid = setup("container")
for i in range(25):
    OB.open(w.s, holder=k["holder"], token=k["token"], attempt_id=k["attempt_id"], kind="container", role="r",
            name="bulk-%d" % i, nonce="n" * 32, runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT)
e = refusal(lambda: w.s.complete(request_id=counter(), task_id=k["task_id"], holder=k["holder"], token=k["token"],
                                 outcome="succeeded"))
C.check("a refusal lists at most 20 obligations and says how many there are",
        (len(e.detail["obligations"]), e.detail["total"], e.detail["truncated"]), (20, 26, True))

# ══ retirement (7.7, store side): a runtime retired -> its non-terminal obligations retired ═══════
w, k, oid = setup("container")
held = oid
steps(w, k, held, ("confirm", ("created", "ctr-1"), {}))
vol = OB.open(w.s, holder=k["holder"], token=k["token"], attempt_id=k["attempt_id"], kind="volume", role="ws",
              name="vol-r", nonce="v" * 32, runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT)["obligation_id"]
released = OB.open(w.s, holder=k["holder"], token=k["token"], attempt_id=k["attempt_id"], kind="network", role="net",
                   name="net-r", nonce="w" * 32, runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT)["obligation_id"]
steps(w, k, released, ("confirm", ("created", "net-1"), {}), ("confirm", ("removed", "net-1"), {}))
RET = dict(runtime_id=T.RUNTIME, retirement_id="ret-1", evidence_class="state_destroyed_observed",
           authorized_by="admin", record={"uid": 501, "evidence_ref": "ticket-9"}, request_id="ret-req")
try:
    OB.retire_runtime(w.s, **dict(RET, evidence_class="a_human_said_so"))
    C.check("an unknown evidence class is refused (closed set)", "accepted", "ValueError")
except ValueError:
    C.check("an unknown evidence class is refused (closed set)", "ValueError", "ValueError")
res = OB.retire_runtime(w.s, **RET)
C.check("retirement reports the obligations it retired (non-terminal only)", sorted(res["retired"]), sorted([held, vol]))
C.check("those are retired, the released one is untouched",
        (row(w, held)["state"], row(w, vol)["state"], row(w, released)["state"]), ("retired", "retired", "released"))
C.check("each retirement is one revision", (row(w, held)["revision"], row(w, vol)["revision"]), (2, 1))
C.check("the audit row records class, authority and record", [tuple(r) for r in w.s._conn.execute(
    "SELECT runtime_id, retirement_id, evidence_class, authorized_by FROM runtime_retirements")],
    [(T.RUNTIME, "ret-1", "state_destroyed_observed", "admin")])
C.check("runtime.retired and the per-obligation events are journaled", sorted(set(r[0] for r in w.s._conn.execute(
    "SELECT type FROM journal WHERE type IN ('runtime.retired', 'obligation.observed')"))),
    ["obligation.observed", "runtime.retired"])
C.check("the same request again returns the recorded result", OB.retire_runtime(w.s, **RET), res)
C.check("retiring the same runtime again (another request) is conflict",
        code_of(lambda: OB.retire_runtime(w.s, **dict(RET, request_id="ret-2"))), "conflict")
C.check("retired obligations are not blocking: complete passes (discharges the 'may still exist' release only)",
        w.s.complete(request_id=counter(), task_id=k["task_id"], holder=k["holder"], token=k["token"],
                     outcome="failed")["outcome"], "failed")
w2, k2, oid2 = setup("container")
OB.retire_runtime(w2.s, **dict(RET, request_id="ret-w2"))
c = w2.raw()
c.execute("UPDATE tasks SET state = 'pending' WHERE task_id = ?", (k2["task_id"],))
c.close()
e = refusal(lambda: w2.s.claim(request_id=counter(), task_id=k2["task_id"], holder="w2"))
C.check("... but retirement never authorizes a new attempt (claim: resource_obligation_open)",
        (e.code if e else None, ids(e) if e else None), ("resource_obligation_open", [oid2]))
C.check("... and the detail says it is retired", [o["state"] for o in e.detail["obligations"]] if e else None, ["retired"])
w3, k3, oid3 = setup("container")
OB.retire_runtime(w3.s, **dict(RET, request_id="ret-w3"))
waiting(w3, k3, "needs_human", "effect_outcome_unknown")
e = refusal(lambda: w3.s.resolve(request_id=counter(), task_id=k3["task_id"], decision="ready", resolved_by="alice",
                                 attempt="lost"))
C.check("... nor does it let a human make the task ready", (e.code if e else None, ids(e) if e else None),
        ("resource_obligation_open", [oid3]))
e = w3.s.resolve(request_id=counter(), task_id=k3["task_id"], decision="failed", resolved_by="alice")
C.check("... the task can be ended administratively (the work is re-planned in a new run)", e["to"], "failed")
C.check("an observation after retirement has nothing left to observe", OB.observe(
    w3.s, k3["attempt_id"], mode="confirm", authority=OB.Controller(k3["holder"], k3["token"]),
    request_id=counter())["obligations"], [])
C.check("replay is identical after retirement, whole store and run by run",
        (w.s.replay()["identical"], w.s.replay(w.run_id)["identical"]), (True, True))

# ══ credential exposures (10.5, AC-17.1): insert-only, non-blocking, never discharged ═══════════
w, k, oid = setup("container")
EXP = dict(holder=k["holder"], token=k["token"], attempt_id=k["attempt_id"], worker_obligation_id=oid,
           grant_name="ANTHROPIC_API_KEY", source_kind="env", declared_lifetime="expiring",
           declared_revocation="rotate in the provider console", scope_note="repo contents, read-only",
           request_id="exp-1")
x = OB.record_credential_exposure(w.s, **EXP)
C.check("an exposure is recorded with the attempt's profile (from the binding, not the caller)",
        [tuple(r) for r in w.s._conn.execute(
            "SELECT exposure_id, attempt_id, worker_obligation_id, grant_name, source_kind, declared_lifetime, "
            "declared_revocation, scope_note, profile FROM credential_exposures")],
        [(x["exposure_id"], k["attempt_id"], oid, "ANTHROPIC_API_KEY", "env", "expiring",
          "rotate in the provider console", "repo contents, read-only", "autonomous")])
C.check("the same request again returns the recorded result", OB.record_credential_exposure(w.s, **EXP), x)
ev = w.s._conn.execute("SELECT run_id, task_id, attempt_id, data FROM journal WHERE type = 'credential.exposed'").fetchall()
C.check("credential.exposed is journaled with the whole row and no value",
        (len(ev), sorted(json.loads(ev[0][3]))), (1, sorted(
            ["exposure_id", "attempt_id", "worker_obligation_id", "grant_name", "source_kind", "declared_lifetime",
             "declared_revocation", "scope_note", "profile", "recorded_at"])))
wp = T.World(ROOT, "exp-profile")
kp = wp.lease()
OB.bind_attempt(wp.s, attempt_id=kp["attempt_id"], holder=kp["holder"], token=kp["token"], node_id=T.NODE,
                node_binding_digest=DIG, runtime_id=T.RUNTIME, profile="trusted_development")
xp = OB.record_credential_exposure(wp.s, **dict(EXP, holder=kp["holder"], token=kp["token"], attempt_id=kp["attempt_id"],
                                                worker_obligation_id=None, request_id=counter()))
C.check("the exposure's profile (in the row and the journal event) is the binding's, whatever it is",
        (xp["profile"], wp.s._conn.execute("SELECT profile FROM credential_exposures").fetchone()[0],
         json.loads(wp.s._conn.execute("SELECT data FROM journal WHERE type = 'credential.exposed'").fetchone()[0])["profile"]),
        ("trusted_development",) * 3)
for desc, over, kind_ in (("a grant name that is not an env name", {"grant_name": "lowercase"}, ValueError),
                          ("a lifetime outside static|expiring", {"declared_lifetime": "forever"}, ValueError),
                          ("a scope note over 256 characters", {"scope_note": "x" * 257}, ValueError),
                          ("an empty revocation path", {"declared_revocation": ""}, ValueError)):
    try:
        OB.record_credential_exposure(w.s, **dict(EXP, request_id=counter(), **over))
        C.check("%s is refused" % desc, "accepted", kind_.__name__)
    except kind_:
        C.check("%s is refused" % desc, kind_.__name__, kind_.__name__)
C.check("a stale holder cannot record an exposure", code_of(lambda: OB.record_credential_exposure(
    w.s, **dict(EXP, request_id=counter(), holder="mallory"))), "stale_lease")
C.check("a worker obligation of another attempt is not_found", code_of(lambda: OB.record_credential_exposure(
    w.s, **dict(EXP, request_id=counter(), worker_obligation_id="obl-other"))), "not_found")
w9 = T.World(ROOT, "exp-unbound")
k9 = w9.lease()
C.check("an exposure before the attempt is bound is invalid_transition", code_of(lambda: OB.record_credential_exposure(
    w9.s, **dict(EXP, request_id=counter(), holder=k9["holder"], token=k9["token"], attempt_id=k9["attempt_id"],
                 worker_obligation_id=None))), "invalid_transition")
steps(w, k, oid, ("confirm", ("created", "c"), {}), ("confirm", ("removed", "c"), {}))
C.check("an exposure never blocks: complete passes with it recorded", w.s.complete(
    request_id=counter(), task_id=k["task_id"], holder=k["holder"], token=k["token"], outcome="succeeded")["outcome"],
    "succeeded")
OB.retire_runtime(w.s, **dict(RET, request_id="ret-exp"))
C.check("completion and retirement leave the exposure in place (never erased)",
        w.s._conn.execute("SELECT COUNT(*) FROM credential_exposures").fetchone()[0], 1)
C.check("replay rebuilds the exposure", w.s.replay()["identical"], True)


# ══ the schema's own refusals reach API callers with the same codes (store._map_sql) ═══════════
w, k, oid = setup("container")


def raw_in_txn(w, sql, *args):
    """A statement through the store's own write transaction: whatever the schema refuses arrives mapped."""
    def go():
        with w.s._write() as c:
            c.execute(sql, args)
    return refusal(go)


e = raw_in_txn(w, "UPDATE tasks SET state = 'succeeded' WHERE task_id = ?", k["task_id"])
C.check("a gate trigger arrives as resource_obligation_open, naming the rule", (e.code, e.detail.get("rule")),
        ("resource_obligation_open", "g2_task_end"))
e = raw_in_txn(w, "UPDATE resource_obligations SET state = 'open', revision = revision + 1")  # same-state: only the graph refuses
C.check("a graph trigger arrives as invalid_transition, naming the rule", (e.code, e.detail.get("rule")),
        ("invalid_transition", "ob_graph"))
seal(w, k)
e = raw_in_txn(w, "INSERT INTO resource_obligations (obligation_id, run_id, task_id, attempt_id, node_id, runtime_id, "
                  "daemon_id, endpoint, kind, role, name, nonce, ever_held, state, revision, opened_at, updated_at) "
                  "VALUES ('x', ?, ?, ?, ?, ?, 'd', 'e', 'container', 'r', 'n-x', 'n', 0, 'open', 0, 'now', 'now')",
                  w.run_id, k["task_id"], k["attempt_id"], T.NODE, T.RUNTIME)
C.check("the sealed-attempt trigger arrives as attempt_sealed", (e.code, e.detail.get("rule")),
        ("attempt_sealed", "ob_insert_sealed"))

# ══ every operation is one transaction: a failure after its row and its event leaves nothing ═══
class Boom(Exception):
    pass


def explode():
    raise Boom()


def atomic(desc, w, fn):
    """fn() dies after writing its rows and events (before COMMIT): the store is exactly as it was, and the
    same call afterwards succeeds."""
    before = T.v2_snapshot(w.s._conn)
    hooks.install("mid_txn_after_event", explode)
    try:
        fn()
        died = False
    except Boom:
        died = True
    finally:
        hooks.clear()
    C.check("%s: dies before commit and writes nothing" % desc, (died, T.v2_snapshot(w.s._conn) == before), (True, True))
    C.check("%s: the same call afterwards succeeds" % desc, bool(fn()), True)


w, k, oid = setup("container")
w2 = T.World(ROOT, "atomic")
k2 = w2.lease()
ba = dict(attempt_id=k2["attempt_id"], holder=k2["holder"], token=k2["token"], node_id=T.NODE, node_binding_digest=DIG,
          runtime_id=T.RUNTIME, profile="autonomous", request_id="at-bind")
atomic("bind_attempt", w2, lambda: OB.bind_attempt(w2.s, **ba))
oa = dict(holder=k2["holder"], token=k2["token"], attempt_id=k2["attempt_id"], kind="container", role="r", name="at-1",
          nonce="n" * 32, runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT, request_id="at-open")
atomic("open", w2, lambda: OB.open(w2.s, **oa))
ob_at = w2.s._conn.execute("SELECT obligation_id FROM resource_obligations").fetchone()[0]
FAKE.plan = lambda snap, m, a: [OB.Observation(ob_at, snap["obligations"][0]["revision"], DIG, T.RUNTIME, T.DAEMON,
                                               T.ENDPOINT, "e", ("created", "c"))]
atomic("observe", w2, lambda: OB.observe(w2.s, k2["attempt_id"], mode="confirm",
                                         authority=OB.Controller(k2["holder"], k2["token"]), request_id="at-obs"))
atomic("record_credential_exposure", w2, lambda: OB.record_credential_exposure(
    w2.s, holder=k2["holder"], token=k2["token"], attempt_id=k2["attempt_id"], worker_obligation_id=ob_at,
    grant_name="CODEX_API_KEY", source_kind="env", declared_lifetime="static", declared_revocation="revoke in console",
    scope_note="read-only", request_id="at-exp"))
atomic("seal_attempt", w2, lambda: OB.seal_attempt(w2.s, attempt_id=k2["attempt_id"], seal_id="at-seal",
                                                    sealed_by="ops", request_id="at-seal"))
atomic("retire_runtime", w2, lambda: OB.retire_runtime(w2.s, **dict(RET, request_id="at-ret")))

# ══ recovery (7.5): a blocking obligation is an unresolved effect; every native run is scanned ═══
def lapsed(dur=60, kind="container", path=()):
    """A task whose lease has lapsed, holding an obligation (brought through `path`)."""
    w, k, oid = setup(kind)
    steps(w, k, oid, *path)
    w.clock.advance(dur + 600)
    return w, k, oid


def recover(w, **kw):
    kw.setdefault("session_probe", lambda ex: ("ended", {"state": "failed"}))
    return w.s.recover(request_id=counter("rec"), **kw)


def task_state(w, k):
    t = w.s.get_run(w.run_id)["tasks"]
    t = [x for x in t if x["task_id"] == k["task_id"]][0]
    return (t["state"], t["state_reason"])


w, k, oid = lapsed(path=HELD)
rep = recover(w)
C.check("an expired task with a held obligation is NOT made ready: recovery_required(resource_unreconciled)",
        task_state(w, k), ("recovery_required", "resource_unreconciled"))
C.check("its attempt is resolved (an observation about the session, G6)", w.s._conn.execute(
    "SELECT state FROM attempts WHERE attempt_id = ?", (k["attempt_id"],)).fetchone()[0], "abandoned")
C.check("the obligation itself is untouched", cols(w, oid)[:2], ("held", 1))
rep2 = recover(w)
C.check("a second pass leaves it where it is (unchanged)", (task_state(w, k), [t["outcome"] for t in rep2["tasks"]]),
        (("recovery_required", "resource_unreconciled"), ["unchanged"]))
C.check("the pass reports the obligation it found", [(o["obligation_id"], o["state"], o["blocking"], o["run_state"])
                                                     for o in rep2["obligations"]["scanned"]], [(oid, "held", True, "open")])
C.check("it did not reconcile (no authorization): nothing observed, no inspector call", (
    rep2["obligations"]["reconciled"], rep2["obligations"]["reconcile_resources"]), ([], False))
steps_calls = len(FAKE.calls)
seal(w, k)
FAKE.plan = lambda snap, m, a: [OB.Observation(oid, snap["obligations"][0]["revision"], DIG, T.RUNTIME, T.DAEMON,
                                               T.ENDPOINT, "e", ("removed", "ctr-1"))]
OB.observe(w.s, k["attempt_id"], mode="reconcile", authority=OB.Verifier("seal-%s" % k["attempt_id"], "ops"),
           request_id=counter())
rep3 = recover(w)
C.check("once the obligation is released the next pass makes the task ready (G4 agrees)",
        (task_state(w, k), [t["to"] for t in rep3["tasks"]]), (("ready", None), ["ready"]))
C.check("... and the store replays identically", w.s.replay()["identical"], True)

w, k, oid = lapsed(path=UNK)
rep = recover(w)
C.check("an unknown obligation blocks the same way", task_state(w, k), ("recovery_required", "resource_unreconciled"))
w, k, oid = lapsed(kind="volume", path=[])
seal(w, k)
steps(w, k, oid, ("reconcile", ("contained", []), {}))
rep = recover(w)
C.check("a quarantined volume blocks nothing: the task becomes ready", task_state(w, k), ("ready", None))

w, k, oid = lapsed(kind="container")
seal(w, k)
tomb = OB.open(w.s, kind="tombstone", role="t", name="tomb-rec", nonce="t" * 32, guards=oid, attempt_id=k["attempt_id"],
               runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT, holder=None, token=None,
               authority=OB.Verifier("seal-%s" % k["attempt_id"], "ops"))["obligation_id"]
steps(w, k, tomb, ("reconcile", ("created", "tomb-c"), {}))
steps(w, k, oid, ("reconcile", ("tombstone_established", tomb), {}))
rep = recover(w)
C.check("a held tombstone (and the container it settled) blocks nothing: the task becomes ready", task_state(w, k), ("ready", None))

w, k, oid = lapsed(path=HELD)
OB.retire_runtime(w.s, **dict(RET, request_id=counter("ret")))
rep = recover(w)
C.check("a retired obligation sends the task to needs_human(resource_unreconciled), never ready",
        task_state(w, k), ("needs_human", "resource_unreconciled"))

# an obligation that appears between the scan and the record is a race, not a crash
w = T.World(ROOT, "race")
k = w.lease(dur=60)
w.raw_binding(k["attempt_id"])
w.clock.advance(1000)


def appear():
    """A script (the lease has lapsed, so no API opens it) opens an obligation after the scan found none."""
    c = w.raw()
    T.ob_insert(c, k, "late-obl", name="late-res")
    c.close()
    hooks.clear()


hooks.install("recovery_before_record", appear)
rep = recover(w)
hooks.clear()
C.check("an obligation that appears between the scan and the record: the task is raced, nothing is recorded",
        ([(t["outcome"], t.get("changed")) for t in rep["tasks"]], task_state(w, k)),
        ([("raced", ["obligations"])], ("running", None)))
rep = recover(w)
C.check("the next pass sees it and keeps the task waiting for the resource", task_state(w, k),
        ("recovery_required", "resource_unreconciled"))

w, k, oid = setup("container")
steps(w, k, oid, ("confirm", ("created", "c"), {}), ("confirm", ("removed", "c"), {}))
try:
    recover(w, reconcile_resources=True)
    C.check("reconcile_resources without authorized_by is a usage error even with nothing to reconcile", "accepted", "ValueError")
except ValueError:
    C.check("reconcile_resources without authorized_by is a usage error even with nothing to reconcile", "ValueError", "ValueError")

# the obligation scan covers open, waiting and closed native runs, every task state
w, k, oid = lapsed(path=HELD)
recover(w)  # task -> recovery_required
c = w.raw()
c.execute("UPDATE runs SET state = 'recovery_required', state_reason = 'plan_mismatch'")
rep = recover(w)
C.check("a waiting run's obligation is scanned (run_recovery_required)",
        [(o["run_state"], o["task_state"]) for o in rep["obligations"]["scanned"]], [("recovery_required", "recovery_required")])
c.execute("UPDATE runs SET state = 'needs_human', state_reason = 'plan_mismatch'")
rep = recover(w)
C.check("... and a needs_human run's", [o["run_state"] for o in rep["obligations"]["scanned"]], ["needs_human"])
c.close()

w, k, oid = setup("volume")
seal(w, k)
steps(w, k, oid, ("reconcile", ("contained", []), {}))
tomb = OB.open(w.s, kind="tombstone", role="t", name="tomb-closed", nonce="t" * 32, guards=oid, attempt_id=k["attempt_id"],
               runtime_id=T.RUNTIME, daemon_id=T.DAEMON, endpoint=T.ENDPOINT, holder=None, token=None,
               authority=OB.Verifier("seal-%s" % k["attempt_id"], "ops"))["obligation_id"]
w.s.complete(request_id=counter(), task_id=k["task_id"], holder=k["holder"], token=k["token"], outcome="succeeded")
w.s.close_run(request_id=counter(), run_id=w.run_id, result="completed")
before_run = w.s.get_run(w.run_id)
rep = recover(w)
C.check("a CLOSED run's quarantined volume and open tombstone are found",
        sorted((o["state"], o["kind"], o["run_state"], o["blocking"]) for o in rep["obligations"]["scanned"]),
        [("open", "tombstone", "closed", False), ("quarantined", "volume", "closed", False)])
C.check("recovery changed nothing of the closed run", w.s.get_run(w.run_id), before_run)

# reconcile only when authorized; never reopens a run
for bad in ({"reconcile_resources": True}, {"reconcile_resources": True, "authorized_by": ""}):
    try:
        recover(w, **bad)
        C.check("reconcile_resources without authorized_by is a usage error %r" % bad, "accepted", "ValueError")
    except ValueError:
        C.check("reconcile_resources without authorized_by is a usage error %r" % bad, "ValueError", "ValueError")
FAKE.plan = lambda snap, m, a: [OB.Observation(
    o["obligation_id"], o["revision"], DIG, T.RUNTIME, T.DAEMON, T.ENDPOINT, "e",
    ("absent_after_barrier", "barrier-closed")) for o in snap["obligations"]
    if o["state"] not in ("released", "never_created", "retired") and o["kind"] == "volume"] + [OB.Observation(
    o["obligation_id"], o["revision"], DIG, T.RUNTIME, T.DAEMON, T.ENDPOINT, "e", ("created", "tomb-c"))
    for o in snap["obligations"] if o["kind"] == "tombstone" and o["state"] == "open"]
dry = recover(w, reconcile_resources=True, authorized_by="ops", apply=False)
C.check("a dry run never reconciles", (dry["obligations"]["reconciled"], cols(w, oid)[0]), ([], "quarantined"))
rep = recover(w, reconcile_resources=True, authorized_by="ops")
rec = rep["obligations"]["reconciled"]
C.check("an authorized pass reconciles the closed run's attempt", [(r["run_id"], r["attempt_id"], r["outcome"]) for r in rec],
        [(w.run_id, k["attempt_id"], "reconciled")])
C.check("... the volume is never_created with its barrier, the tombstone held", (cols(w, oid), cols(w, tomb)[0]),
        (("never_created", 2, None, 0, "barrier-closed"), "held"))
C.check("... the run is still closed with the same result and closing time",
        (w.s.get_run(w.run_id)["state"], w.s.get_run(w.run_id)["result"], w.s.get_run(w.run_id)["closed_at"]),
        ("closed", before_run["result"], before_run["closed_at"]))
C.check("... the seal records who authorized it", w.s._conn.execute(
    "SELECT sealed_by FROM attempt_seals WHERE attempt_id = ?", (k["attempt_id"],)).fetchone()[0], "ops")
C.check("... and replay is identical", w.s.replay()["identical"], True)

# a live lease is never sealed by recovery
w, k, oid = setup("container")
rep = recover(w, reconcile_resources=True, authorized_by="ops")
C.check("an attempt whose lease is live is reported, not reconciled",
        ([r["outcome"] for r in rep["obligations"]["reconciled"]], rep["obligations"]["reconciled"][0].get("reason")),
        (["skipped"], "lease_live"))
C.check("... and it is not sealed", w.s._conn.execute("SELECT COUNT(*) FROM attempt_seals").fetchone()[0], 0)

# no inspector error is reported, not raised
w, k, oid = lapsed(path=HELD)
_inspector = OB._INSPECTOR[0]
OB._unregister_for_tests()
rep = recover(w, reconcile_resources=True, authorized_by="ops")
C.check("without a registered inspector the pass reports it and still classifies the task",
        ([(r["outcome"], r.get("code")) for r in rep["obligations"]["reconciled"]], task_state(w, k)),
        ([("error", "inspector_unregistered")], ("recovery_required", "resource_unreconciled")))
C.check("... and nothing was sealed", w.s._conn.execute("SELECT COUNT(*) FROM attempt_seals").fetchone()[0], 0)
OB._INSPECTOR[0] = _inspector

# a historical run's obligations are reported and never touched
Wh = T.World(ROOT, "hist")
imp = Wh.s.import_trace(os.path.join(HERE, "fixtures", "forgerun", "v2-trace.json"), request_id="imp-1")["run_id"]
kh = Wh.lease()
ch = Wh.raw()
for trg in ("ob_insert_live", "ob_insert_binding"):
    ch.execute("DROP TRIGGER %s" % trg)
ch.execute("INSERT INTO resource_obligations (obligation_id, run_id, task_id, attempt_id, node_id, runtime_id, "
           "daemon_id, endpoint, kind, role, name, nonce, ever_held, state, revision, opened_at, updated_at) "
           "VALUES ('h1', ?, 't', 'a', 'n', 'r', 'd', 'e', 'container', 'r', 'n', 'n', 0, 'open', 0, 'x', 'x')", (imp,))
ch.close()
repH = Wh.s.recover(request_id="rec-h", reconcile_resources=True, authorized_by="ops")
C.check("an obligation of an imported historical run is reported as historical, never reconciled",
        (repH["obligations"]["historical"], [r["run_id"] for r in repH["obligations"]["reconciled"]]), (["h1"], []))
C.check("... and reconcile_attempt refuses it (historical_readonly)", code_of(lambda: OB.reconcile_attempt(
    Wh.s, imp, "a", authorized_by="ops", request_id="ra-h")), "historical_readonly")

# ══ reconcile_attempt, inspect_attempt, list_obligations ═══════════════════════════════════
w, k, oid = setup("container")
w.clock.advance(1000)
FAKE.plan = lambda snap, m, a: [OB.Observation(oid, snap["obligations"][0]["revision"], DIG, T.RUNTIME, T.DAEMON,
                                               T.ENDPOINT, "e", ("never_sent", 4))]
C.check("reconcile_attempt of an attempt that is not in the run is not_found", code_of(lambda: OB.reconcile_attempt(
    w.s, w.run_id, "attempt-nope", authorized_by="ops", request_id="ra-0")), "not_found")
C.check("a run that does not exist is not_found", code_of(lambda: OB.reconcile_attempt(
    w.s, "run-nope", k["attempt_id"], authorized_by="ops", request_id="ra-0b")), "not_found")
try:
    OB.reconcile_attempt(w.s, w.run_id, k["attempt_id"], authorized_by="", request_id="ra-1")
    C.check("reconcile_attempt needs authorized_by", "accepted", "ValueError")
except ValueError:
    C.check("reconcile_attempt needs authorized_by", "ValueError", "ValueError")
snap_before = T.snapshot(w.s._conn)
n_calls = len(FAKE.calls)
info = OB.inspect_attempt(w.s, w.run_id, k["attempt_id"])
lst = OB.list_obligations(w.s)
doc = w.s.doctor()
C.check("inspect_attempt, list_obligations and doctor write nothing and never call the inspector",
        (T.snapshot(w.s._conn) == snap_before, len(FAKE.calls), w.s._conn.execute(
            "SELECT COUNT(*) FROM attempt_seals").fetchone()[0]), (True, n_calls, 0))
C.check("inspect_attempt returns the snapshot", (info["attempt_id"], [o["obligation_id"] for o in info["obligations"]]),
        (k["attempt_id"], [oid]))
C.check("list_obligations lists the non-terminal ones across runs", [o["obligation_id"] for o in lst], [oid])
run_other = w.s.create_run(request_id="ra-other", feature="wf008c", command="implement", plan_bytes=w.plan)["run_id"]
C.check("an attempt of another run is not_found for this run", code_of(lambda: OB.reconcile_attempt(
    w.s, run_other, k["attempt_id"], authorized_by="ops", request_id="ra-0c")), "not_found")
r = OB.reconcile_attempt(w.s, w.run_id, k["attempt_id"], authorized_by="ops-person", request_id="ra-2")
C.check("the seal it takes names who authorized it", w.s._conn.execute(
    "SELECT sealed_by FROM attempt_seals WHERE attempt_id = ?", (k["attempt_id"],)).fetchone()[0], "ops-person")
C.check("reconcile_attempt seals, settles and reports", (r["seal_id"].startswith("seal-"), cols(w, oid)[0],
        r["observation"]["obligations"][0]["outcome"]), (True, "never_created", "applied"))
C.check("the same request is idempotent", OB.reconcile_attempt(w.s, w.run_id, k["attempt_id"],
                                                               authorized_by="ops-person", request_id="ra-2"), r)
C.check("list_obligations no longer lists a terminal obligation; include_terminal does",
        ([o["obligation_id"] for o in OB.list_obligations(w.s)],
         [o["obligation_id"] for o in OB.list_obligations(w.s, include_terminal=True)]), ([], [oid]))
C.check("the run is still open and was never reopened or closed by reconciliation",
        w.s.get_run(w.run_id)["state"], "open")

T.cleanup(ROOT)
C.done()
