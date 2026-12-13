#!/usr/bin/env python3
"""forgerun schema v4: one-shot attempt authorizations (WF-008C A1, specs/20261211-controlled-egress integration.md 7.3).

A root-owned authorization record is consumed by exactly one attempt, inside the transaction that binds the attempt
(`obligations.bind_attempt(authorization=...)`). Shown here, against the real store:
* the consumption row and its journal event are written with the binding, and replay to the same rows;
* the record's request digest, procedure and attempt sequence must be what the store says the attempt is
  (`authorization_mismatch`: execute/review cross-use, a retry needing a new record);
* an expired record is `authorization_expired`;
* a record (by id or by digest) binds one attempt only (`authorization_consumed`);
* every refusal writes nothing at all - not the consumption, not the binding;
* a crash inside the transaction leaves nothing; a crash after it (between consume and launch) leaves the row,
  visible to reconcile, and the same request id replays the binding without a second consumption;
* the table is append-only by direct SQL.
Run: python wellforge-plugin/scripts/tests/forgerun-a1.test.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import canonical, hooks, lifecycle, migrations  # noqa: E402
from forgerun import obligations as OB  # noqa: E402
from forgerun.errors import CODES  # noqa: E402

C = T.Checker("forgerun-a1")
ROOT = T.make_tmp()
REQUEST = {"request_id": "rq-1", "objective": "write hello.txt", "envelope": {"backend": "container"}}
REQ_SHA = canonical.fingerprint(REQUEST)
_n = [0]


def rid(tag="a1"):
    _n[0] += 1
    return "%s-%d" % (tag, _n[0])


def snap(w):
    c = w.raw()
    try:
        return T.v3_snapshot(c)
    finally:
        c.close()


def world(name):
    w = T.World(ROOT, name)
    w.s.record_run_request(request_id=rid(), run_id=w.run_id, request=REQUEST, request_sha256=REQ_SHA, caller_uid=1000,
                           profile="native", base_sha="a" * 40, effective_risk=lifecycle.RISKS[0])
    return w


def task(w, procedure="native-execute", max_attempts=2):
    t = w.task()
    w.s.add_task_spec(request_id=rid(), task_id=t, kind="harness", procedure=procedure,
                      footprint={"paths": ["**"], "resources": []}, retry_class=["harness_transient"],
                      max_attempts=max_attempts)
    return t


def record(n, **over):
    a = {"record_id": ("%032x" % n), "record_digest": ("%064x" % (n + 7)), "request_sha256": REQ_SHA,
         "procedure": "native-execute", "attempt_seq": 1, "expires_at": "2026-01-01T01:00:00.000000Z"}
    a.update(over)
    return a


def bind(w, k, auth, request_id=None):
    return OB.bind_attempt(w.s, attempt_id=k["attempt_id"], holder=k["holder"], token=k["token"], node_id=T.NODE,
                           node_binding_digest=T.DIGEST, runtime_id=T.RUNTIME, profile="autonomous_isolated",
                           request_id=request_id or rid("bind"), authorization=auth)


def rows(w, table):
    c = w.raw()
    try:
        return [tuple(r) for r in c.execute("SELECT * FROM %s ORDER BY rowid" % table)]
    finally:
        c.close()


def refused(w, desc, code, fn):
    before = snap(w)
    C.raises(desc, code, fn)
    C.check("%s: nothing written (no consumption, no binding)" % desc, snap(w) == before, True)


def replay_ok(w, desc):
    r = w.s.replay(None)
    C.check(desc, (r["identical"], r["differences"], r["problems"]), (True, [], []))


# ══ 1. the schema ════════════════════════════════════════════════════════════════════════════════
w = world("schema")
C.check("the store is at schema version 4", w.s.info()["schema_version"], 4)
C.check("v4 adds exactly attempt_authorizations", sorted(n for t, n in migrations.V4_OBJECTS if t == "table"),
        ["attempt_authorizations"])
c = w.raw()
meta = dict(c.execute("SELECT key, value FROM meta").fetchall())
C.check("meta records the v4 contract", meta.get("schema_contract_v4"), migrations.contract_v4(c))
c.close()
raw = w.raw()
for trig in ("attempt_authorization_no_update", "attempt_authorization_no_delete"):
    sql = [x for x in migrations.V4 if "TRIGGER %s " % trig in x][0]
    raw.execute("DROP TRIGGER %s" % trig)
    C.raises("a dropped v4 guard (%s) is store_corrupted at the next write" % trig, "store_corrupted", lambda: w.task())
    raw.execute(sql)
    C.check("restoring %s makes the store whole again" % trig, bool(w.task()), True)
raw.execute("DROP TRIGGER attempt_authorization_no_delete")      # the schema cookie moves: the next write re-verifies
raw.execute([x for x in migrations.V4 if "TRIGGER attempt_authorization_no_delete " in x][0])
raw.execute("UPDATE meta SET value = 'x' WHERE key = 'schema_contract_v4'")
C.raises("a wrong recorded v4 contract is store_corrupted", "store_corrupted", lambda: w.task())
raw.execute("UPDATE meta SET value = ? WHERE key = 'schema_contract_v4'", (migrations.contract_v4(raw),))
C.check("the right v4 contract makes the store whole again", bool(w.task()), True)
raw.close()
C.check("the A1 codes are store codes", {"authorization_mismatch", "authorization_consumed", "authorization_expired"} <= CODES, True)
C.check("the A1 procedures are execute and review only", migrations.A1_PROCEDURES, ("native-execute", "native-review"))

# ══ 2. consumption with the binding ══════════════════════════════════════════════════════════════
w = world("consume")
t = task(w)
k = w.lease(t)
r = bind(w, k, record(1), request_id="bind-1")
C.check("bind_attempt with an authorization returns the binding", r["attempt_id"], k["attempt_id"])
row = OB.attempt_authorization(w.s, k["attempt_id"])
C.check("the consumption row binds the record to this attempt and run",
        (row["record_id"], row["record_digest"], row["run_id"], row["procedure"], row["attempt_seq"]),
        (record(1)["record_id"], record(1)["record_digest"], w.run_id, "native-execute", 1))
C.check("consumed_at is the store clock", row["consumed_at"], w.clock.now())
c = w.raw()
ev = c.execute("SELECT type FROM journal WHERE attempt_id = ? ORDER BY id", (k["attempt_id"],)).fetchall()
c.close()
C.check("the journal records the consumption before the binding",
        [e[0] for e in ev if e[0] in ("attempt.authorization_consumed", "attempt.bound")],
        ["attempt.authorization_consumed", "attempt.bound"])
C.check("an attempt bound without authorization has no consumption row",
        (lambda k2: (bind(w, k2, None), OB.attempt_authorization(w.s, k2["attempt_id"]))[1])(w.lease(task(w))), None)
replay_ok(w, "the consumption replays to the same rows")
C.check("the same request id replays the binding, never a second consumption",
        (bind(w, k, record(1), request_id="bind-1")["attempt_id"], len(rows(w, "attempt_authorizations"))),
        (k["attempt_id"], 1))

# ══ 3. one record, one attempt ═══════════════════════════════════════════════════════════════════
k2 = w.lease(task(w))
refused(w, "the same record for a second attempt", "authorization_consumed", lambda: bind(w, k2, record(1)))
refused(w, "another id with the consumed digest", "authorization_consumed",
        lambda: bind(w, k2, record(2, record_digest=record(1)["record_digest"])))
refused(w, "the consumed id with another digest", "authorization_consumed",
        lambda: bind(w, k2, record(1, record_digest="f" * 64)))
C.check("a fresh record then binds that attempt", bind(w, k2, record(3))["attempt_id"], k2["attempt_id"])
k3 = w.lease(task(w))
bind(w, k3, None)
refused(w, "an attempt that is already bound cannot consume a record afterwards", "conflict", lambda: bind(w, k3, record(4)))

# ══ 4. the binding must be the store's: request, procedure, sequence ═════════════════════════════
w = world("mismatch")
t = task(w)
k = w.lease(t)
refused(w, "another request digest", "authorization_mismatch", lambda: bind(w, k, record(10, request_sha256="e" * 64)))
refused(w, "an execute attempt with a review record", "authorization_mismatch",
        lambda: bind(w, k, record(11, procedure="native-review")))
refused(w, "attempt seq 1 with a record for seq 2", "authorization_mismatch", lambda: bind(w, k, record(12, attempt_seq=2)))
tr = task(w, procedure="native-review")
kr = w.lease(tr)
refused(w, "a review attempt with an execute record", "authorization_mismatch", lambda: bind(w, kr, record(13)))
C.check("a review attempt with its own review record", bind(w, kr, record(14, procedure="native-review"))["attempt_id"],
        kr["attempt_id"])
# a retried attempt is a new attempt (seq 2): the first attempt's record never covers it
w.s.complete(request_id=rid(), task_id=t, holder=k["holder"], token=k["token"], outcome="failed")
w.s.requeue(request_id=rid(), task_id=t, eligible=True, policy_reason="harness_transient")
k_2 = w.lease(t)
c = w.raw()
seq = c.execute("SELECT seq FROM attempts WHERE attempt_id = ?", (k_2["attempt_id"],)).fetchone()[0]
c.close()
C.check("the retry is attempt seq 2", seq, 2)
refused(w, "the retry with a seq-1 record", "authorization_mismatch", lambda: bind(w, k_2, record(15)))
C.check("the retry with its own seq-2 record", bind(w, k_2, record(16, attempt_seq=2))["attempt_id"], k_2["attempt_id"])
refused(w, "a record whose run has no request at all", "authorization_mismatch",
        lambda: (lambda w2: bind(w2, w2.lease(task(w2)), record(17)))(T.World(ROOT, "norequest")))
replay_ok(w, "refusals leave a replayable history")

# ══ 5. expiry ════════════════════════════════════════════════════════════════════════════════════
w = world("expiry")
k = w.lease(task(w))
refused(w, "a record that expired before consumption", "authorization_expired",
        lambda: bind(w, k, record(20, expires_at="2025-12-31T23:59:59.000000Z")))
refused(w, "a record expiring exactly now", "authorization_expired", lambda: bind(w, k, record(21, expires_at=w.clock.now())))
w.clock.advance(30)
C.check("a record expiring after now is consumed", bind(w, k, record(22))["attempt_id"], k["attempt_id"])
w.clock.advance(7200)
C.check("expiry after consumption does not erase the consumption", OB.attempt_authorization(w.s, k["attempt_id"])["record_id"],
        record(22)["record_id"])

# ══ 6. malformed identities are programming errors, never a pass ═════════════════════════════════
w = world("shape")
k = w.lease(task(w))
for desc, bad in (("a missing field", {x: v for x, v in record(30).items() if x != "expires_at"}),
                  ("an extra field", dict(record(30), slot="X")),
                  ("a short record id", record(30, record_id="abc")),
                  ("an upper-case digest", record(30, record_digest="A" * 64)),
                  ("another procedure", record(30, procedure="gate:verify")),
                  ("a boolean sequence", record(30, attempt_seq=True)),
                  ("sequence 0", record(30, attempt_seq=0)),
                  ("an unparseable expiry", record(30, expires_at="tomorrow"))):
    before = snap(w)
    try:
        bind(w, k, bad)
        C.check("%s is refused" % desc, "accepted", "ValueError")
    except ValueError:
        C.check("%s is refused" % desc, "ValueError", "ValueError")
    C.check("%s: nothing written" % desc, snap(w) == before, True)

# ══ 7. crash: inside the transaction nothing; after it the row stays for reconcile ══════════════
w = world("crash")
k = w.lease(task(w))


class Crash(Exception):
    pass


def boom():
    raise Crash()


hooks.install("mid_txn_after_authorization", boom)
before = snap(w)
try:
    bind(w, k, record(40))
    C.check("the crash point fired", False, True)
except Crash:
    C.check("the crash point fired", True, True)
finally:
    hooks.clear()
C.check("a crash inside the transaction leaves no consumption and no binding", snap(w) == before, True)
C.check("after the crash the same record is still consumable", bind(w, k, record(40), request_id="bind-c")["attempt_id"],
        k["attempt_id"])
# the controller dies after the commit and before launch: a new controller (same attempt) re-binds with the same
# request id - idempotent - and a different one is refused; the row is visible to inspect/reconcile throughout
C.check("the consumption is visible to a reader after the crash", OB.attempt_authorization(w.s, k["attempt_id"])["record_id"],
        record(40)["record_id"])
C.check("the same bind request replays without a second row",
        (bind(w, k, record(40), request_id="bind-c")["attempt_id"], len(rows(w, "attempt_authorizations"))), (k["attempt_id"], 1))
insp = OB.inspect_attempt(w.s, w.run_id, k["attempt_id"])
C.check("inspect_attempt still sees the binding of the authorized attempt", insp["binding"] is not None, True)

# ══ 8. append-only by direct SQL ═════════════════════════════════════════════════════════════════
c = w.raw()
for sql in ("UPDATE attempt_authorizations SET expires_at = '2099-01-01T00:00:00.000000Z'",
            "UPDATE attempt_authorizations SET attempt_id = attempt_id",
            "DELETE FROM attempt_authorizations"):
    try:
        c.execute(sql)
        C.check("%s aborts" % sql.split(" SET")[0], "written", "aborted")
    except Exception as e:  # noqa: BLE001
        C.check("%s aborts" % sql.split(" SET")[0], "invalid_transition" in str(e), True)
try:
    c.execute("INSERT INTO attempt_authorizations (attempt_id, run_id, record_id, record_digest, request_sha256, procedure, "
              "attempt_seq, expires_at, consumed_at) VALUES (?, ?, ?, ?, ?, 'native-execute', 1, '2026-01-01T00:00:00.000000Z', "
              "'2026-01-01T00:00:01.000000Z')", (k["attempt_id"], w.run_id, "9" * 32, "9" * 64, REQ_SHA))
    C.check("a row consumed after its expiry is refused by the schema", "written", "aborted")
except Exception:  # noqa: BLE001
    C.check("a row consumed after its expiry is refused by the schema", "aborted", "aborted")
c.close()
C.check("the row is unchanged", OB.attempt_authorization(w.s, k["attempt_id"])["record_id"], record(40)["record_id"])

T.cleanup(ROOT)
C.done()
