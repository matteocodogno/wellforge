#!/usr/bin/env python3
"""forgeworker attempt_auth: the WF-008C A1 production verifier (integration.md §7.3).

The record format is strict; only a root-owned (here: the test's "root" = this euid, through the same owners seam the
production code uses with uid 0), non-writable-by-others, single-link regular file in a trusted directory counts; `find`
returns exactly one record or refuses; the verifier approves only an attempt whose consumption row (WF-007 schema v4)
binds that exact record, unexpired, with every field equal - profile, policy digest, both image Ids, the full grant set and
this grant's slot - and refuses any call without the binding; `production_registry` registers it only on an autonomous
node whose record directory exists. `authz.check_grants`/`check_egress` pass the binding through.
Run: python wellforge-plugin/scripts/tests/forgeworker-a1.test.py
"""
import datetime
import hashlib
import json
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import canonical  # noqa: E402
from forgerun import obligations as OB  # noqa: E402
from forgerun.errors import StoreError  # noqa: E402
from forgeworker import attempt_auth as A  # noqa: E402
from forgeworker import authz as Z  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-a1")
ROOT = T.make_tmp()
# The record directory is the root-owned <etc> (attempt_auth admits no sticky or group/other-writable ancestor: it has no
# allow_sticky seam, by design). The temporary tree must therefore sit in a protected chain; a world-writable TMPDIR (Linux
# /tmp, 1777) cannot host this suite. That is a precondition, reported as such - never a reason to loosen the product check.
try:
    from forgeworker import fs as _FS
    _FS.check_path_chain(ROOT, owners=(os.geteuid(), 0))
except WorkerError as _e:
    print("  FAIL: precondition: the temporary root %s is not in a protected chain (%s). Run this suite with TMPDIR set to a "
          "directory whose every ancestor is owned by root or this user and is not group/other-writable (CI: /usr/local/wf-tmp)."
          % (ROOT, _e))
    T.cleanup(ROOT)
    sys.exit(1)
ME = (os.geteuid(), 0)      # this euid plays root (the ancestors of the temporary tree are root-owned)
REQUEST = {"request_id": "rq-a1", "objective": "hello", "envelope": {"backend": "container"}}
REQ = canonical.fingerprint(REQUEST)
W_IMG, E_IMG, PD = "sha256:" + "a" * 64, "sha256:" + "b" * 64, "c" * 64
NOW = datetime.datetime(2026, 1, 1, 0, 30, tzinfo=datetime.timezone.utc)
_n = [0]


def code(fn):
    try:
        fn()
        return None, None
    except WorkerError as e:
        return e.code, e.detail.get("reason")


def doc(n=1, **over):
    d = {"schema": A.SCHEMA, "record_id": "%032x" % n, "request_digest": REQ, "procedure": "native-execute", "attempt_seq": 1,
         "egress_profile": "anthropic-api", "policy_digest": PD, "worker_image_id": W_IMG, "enforcement_image_id": E_IMG,
         "grants": [{"name": "ANTHROPIC_API_KEY", "slot": "ANTHROPIC_API_KEY"}],
         "issued_at": "2026-01-01T00:00:00Z", "expires_at": "2026-01-01T01:00:00Z"}
    d.update(over)
    return d


def raw(d):
    return canonical.dumps_bytes(d)      # what the node writer puts on disk (forgenode.authorizations.canonical_bytes)


def newdir(tag):
    _n[0] += 1
    d = os.path.join(ROOT, "%s-%d" % (tag, _n[0]), "attempt-authorizations")
    os.makedirs(d, 0o755)
    os.chmod(os.path.dirname(d), 0o755)
    return d


def put(d, rec, name=None, mode=0o644):
    p = os.path.join(d, name or rec["record_id"] + ".json")
    with open(p, "wb") as f:
        f.write(raw(rec))
    os.chmod(p, mode)
    return p


# ══ 1. parse: strict ═════════════════════════════════════════════════════════════════════════════
r = A.parse(raw(doc()))
C.check("a well-formed record parses", (r.record_id, r.procedure, r.attempt_seq, r.grants),
        ("%032x" % 1, "native-execute", 1, (("ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),)))
C.check("its digest is the canonical fingerprint of the whole record", r.digest, canonical.fingerprint(doc()))
C.check("... which is the SHA-256 of the file bytes", r.digest, hashlib.sha256(raw(doc())).hexdigest())
for label, data in (("pretty-printed", json.dumps(doc(), indent=1).encode()),
                    ("default separators", json.dumps(doc(), sort_keys=True).encode()),
                    ("unsorted keys", json.dumps(dict(reversed(list(doc().items()))), separators=(",", ":")).encode()),
                    ("a trailing newline", raw(doc()) + b"\n"),
                    ("ASCII-escaped", json.dumps(doc(grants=[{"name": "ANTHROPIC_API_KEY", "slot": "ANTHROPIC_API_KEY"}]),
                                                 sort_keys=True, separators=(",", ":")).encode().replace(b"KEY", b"\\u004bEY", 1))):
    C.check("a record that is not canonical JSON is refused (%s)" % label, code(lambda: A.parse(data)),
            ("grant_not_authorized", "record_not_canonical"))
C.check("an attempt_seq above the node's bound is refused", code(lambda: A.parse(raw(doc(attempt_seq=A.MAX_ATTEMPT_SEQ + 1)))),
        ("grant_not_authorized", "authorization_invalid"))
C.check("an attempt_seq at the node's bound parses", A.parse(raw(doc(attempt_seq=A.MAX_ATTEMPT_SEQ))).attempt_seq, A.MAX_ATTEMPT_SEQ)
C.check("a profile with a trailing newline is refused", code(lambda: A.parse(raw(doc(egress_profile="anthropic-api\n")))),
        ("grant_not_authorized", "authorization_invalid"))
C.check("its identity is what the store consumes", r.identity(),
        {"record_id": "%032x" % 1, "record_digest": r.digest, "request_sha256": REQ, "procedure": "native-execute",
         "attempt_seq": 1, "expires_at": "2026-01-01T01:00:00.000000Z"})
C.check("an egress-only record (no grants) parses", A.parse(raw(doc(grants=[]))).grants, ())
BAD = {
    "not JSON": b"{",
    "a duplicate key": b'{"schema": "x", "schema": "y"}',
    "too large": b" " * (A.MAX_RECORD + 1),
    "an extra field": raw(dict(doc(), note="x")),
    "a missing field": raw({k: v for k, v in doc().items() if k != "expires_at"}),
    "another schema": raw(doc(schema="wellforge.attempt-authorization/v2")),
    "a short record id": raw(doc(record_id="abc")),
    "an upper-case digest": raw(doc(request_digest="A" * 64)),
    "another procedure": raw(doc(procedure="gate:verify")),
    "a boolean sequence": raw(doc(attempt_seq=True)),
    "sequence 0": raw(doc(attempt_seq=0)),
    "sequence 1001": raw(doc(attempt_seq=1001)),
    "a profile without policy digest": raw(doc(policy_digest=None)),
    "a policy digest without profile": raw(doc(egress_profile=None, enforcement_image_id=None)),
    "an enforcement image without profile": raw(doc(egress_profile=None, policy_digest=None)),
    "an image tag instead of an Id": raw(doc(worker_image_id="ghcr.io/x/worker:latest")),
    "the worker image as enforcement image": raw(doc(enforcement_image_id=W_IMG)),
    "no grants without egress": raw(doc(egress_profile=None, policy_digest=None, enforcement_image_id=None, grants=[])),
    "a grant with extra keys": raw(doc(grants=[{"name": "A", "slot": "A", "value": "x"}])),
    "a lower-case grant name": raw(doc(grants=[{"name": "api_key", "slot": "A"}])),
    "unsorted grants": raw(doc(grants=[{"name": "B", "slot": "B"}, {"name": "A", "slot": "A"}])),
    "a repeated grant": raw(doc(grants=[{"name": "A", "slot": "A"}, {"name": "A", "slot": "B"}])),
    "a local-time expiry": raw(doc(expires_at="2026-01-01T01:00:00+01:00")),
    "expiry before issue": raw(doc(expires_at="2025-12-31T00:00:00Z")),
    "a lifetime over 24 h": raw(doc(expires_at="2026-01-02T00:00:01Z")),
}
for desc, data in BAD.items():
    C.check("parse refuses %s" % desc, code(lambda data=data: A.parse(data))[0], "grant_not_authorized")
C.check("parse refuses a file name that is not <record_id>.json", code(lambda: A.parse(raw(doc()), name="x.json")),
        ("grant_not_authorized", "authorization_invalid"))

# ══ 2. load and find: trusted files only ═════════════════════════════════════════════════════════
d = newdir("load")
put(d, doc(1))
C.check("load reads a trusted record", A.load("%032x" % 1, directory=d, owners=ME).record_id, "%032x" % 1)
C.check("load of an absent record -> authorization_missing", code(lambda: A.load("%032x" % 9, directory=d, owners=ME)),
        ("grant_not_authorized", "authorization_missing"))
C.check("production owners are root only", A.OWNERS, (0,))
C.check("a record not owned by root (production owners) is untrusted",
        code(lambda: A.load("%032x" % 1, directory=d, owners=(0,)))[0] in ("grant_not_authorized", "fs_unsafe_path"), True)
put(d, doc(2), mode=0o666)
C.check("a world-writable record is untrusted", code(lambda: A.load("%032x" % 2, directory=d, owners=ME)),
        ("grant_not_authorized", "authorization_untrusted"))
put(d, doc(3), mode=0o664)
C.check("a group-writable record is untrusted", code(lambda: A.load("%032x" % 3, directory=d, owners=ME)),
        ("grant_not_authorized", "authorization_untrusted"))
os.symlink(os.path.join(d, "%032x.json" % 1), os.path.join(d, "%032x.json" % 4))
C.check("a symlinked record is refused", code(lambda: A.load("%032x" % 4, directory=d, owners=ME))[0], "grant_not_authorized")
os.link(os.path.join(d, "%032x.json" % 1), os.path.join(ROOT, "second-name"))
C.check("a record with a second hard link is untrusted", code(lambda: A.load("%032x" % 1, directory=d, owners=ME)),
        ("grant_not_authorized", "authorization_untrusted"))
os.unlink(os.path.join(ROOT, "second-name"))
os.mkdir(os.path.join(d, "%032x.json" % 5))
C.check("a directory in place of a record is refused", code(lambda: A.load("%032x" % 5, directory=d, owners=ME))[0], "grant_not_authorized")
os.chmod(d, 0o777)
C.check("a world-writable record directory is untrusted", code(lambda: A.load("%032x" % 1, directory=d, owners=ME))[0], "fs_unsafe_path")
C.check("... and the A1 opt-in is absent", A.directory_present(d, ME), False)
os.chmod(d, 0o755)
C.check("a trusted directory is the A1 opt-in", A.directory_present(d, ME), True)
C.check("a missing directory is no opt-in", A.directory_present(d + "-none", ME), False)

d = newdir("find")
put(d, doc(10))
put(d, doc(11, procedure="native-review"))
put(d, doc(12, attempt_seq=2))
put(d, doc(13, request_digest="e" * 64))
with open(os.path.join(d, "%032x.json" % 14), "wb") as f:
    f.write(b"{garbage")
os.chmod(os.path.join(d, "%032x.json" % 14), 0o644)
put(d, doc(15, procedure="native-review", attempt_seq=3), mode=0o666)
C.check("find returns the one record for request, procedure and sequence", A.find(REQ, "native-execute", 1, directory=d, owners=ME).record_id,
        "%032x" % 10)
C.check("find tells execute and review apart", A.find(REQ, "native-review", 1, directory=d, owners=ME).record_id, "%032x" % 11)
C.check("find tells attempt sequences apart", A.find(REQ, "native-execute", 2, directory=d, owners=ME).record_id, "%032x" % 12)
C.check("a malformed file never matches and never blocks", code(lambda: A.find(REQ, "native-execute", 3, directory=d, owners=ME)),
        ("grant_not_authorized", "authorization_missing"))
C.check("an untrusted file never matches", code(lambda: A.find(REQ, "native-review", 3, directory=d, owners=ME)),
        ("grant_not_authorized", "authorization_missing"))
put(d, doc(16))
C.check("two records for one attempt are ambiguous", code(lambda: A.find(REQ, "native-execute", 1, directory=d, owners=ME)),
        ("grant_not_authorized", "authorization_ambiguous"))

# ══ 3. the verifier, against a real store ════════════════════════════════════════════════════════
d = newdir("verify")
w = T.World(ROOT, "verify")
w.s.record_run_request(request_id="rr", run_id=w.run_id, request=REQUEST, request_sha256=REQ, caller_uid=1000, profile="native",
                       base_sha="a" * 40, effective_risk="standard")


def attempt(procedure="native-execute"):
    t = w.task()
    w.s.add_task_spec(request_id=w.rid(), task_id=t, kind="harness", procedure=procedure,
                      footprint={"paths": ["**"], "resources": []}, retry_class=["harness_transient"], max_attempts=2)
    return w.lease(t)


def consume(k, rec):
    OB.bind_attempt(w.s, attempt_id=k["attempt_id"], holder=k["holder"], token=k["token"], node_id=T.NODE,
                    node_binding_digest=T.DIGEST, runtime_id=T.RUNTIME, profile="autonomous_isolated",
                    request_id=w.rid(), authorization=rec.identity())


GRANTS = (("ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),)
B = {"worker_image_id": W_IMG, "enforcement_image_id": E_IMG, "grants": GRANTS}
v = A.Verifier(w.s, directory=d, owners=ME, now=lambda: NOW)
k = attempt()
put(d, doc(20))
rec = A.load("%032x" % 20, directory=d, owners=ME)
EG = dict(profile="anthropic-api", policy_digest=PD, run_id=w.run_id, attempt_id=k["attempt_id"])
GR = dict(name="ANTHROPIC_API_KEY", run_id=w.run_id, attempt_id=k["attempt_id"], egress_profile="anthropic-api", policy_digest=PD,
          slot="ANTHROPIC_API_KEY")
C.check("before consumption nothing is approved (egress)", v.egress(**EG, **B), False)
C.check("before consumption nothing is approved (grant)", v.grant(**GR, **B), False)
consume(k, rec)
C.check("the consumed record approves the egress policy with the full binding", v.egress(**EG, **B), True)
C.check("... and the grant with its slot", v.grant(**GR, **B), True)
C.check("a call without the binding is refused (egress)", v.egress(**EG), False)
C.check("a call without the binding is refused (grant)", v.grant(**GR), False)
for field, bad in (("profile", "other-profile"), ("policy_digest", "d" * 64), ("run_id", "run-x"), ("attempt_id", "att-x")):
    C.check("egress: another %s is refused" % field, v.egress(**dict(EG, **{field: bad}), **B), False)
for field, bad in (("worker_image_id", "sha256:" + "f" * 64), ("enforcement_image_id", "sha256:" + "e" * 64),
                   ("grants", GRANTS + (("GH_TOKEN", "GH_TOKEN"),)), ("grants", ()),
                   ("grants", (("ANTHROPIC_API_KEY", "OTHER_SLOT"),))):
    C.check("egress: another %s (%r) is refused" % (field, bad if field == "grants" else bad[:12]), v.egress(**EG, **dict(B, **{field: bad})), False)
    C.check("grant: another %s (%r) is refused" % (field, bad if field == "grants" else bad[:12]), v.grant(**GR, **dict(B, **{field: bad})), False)
for field, bad in (("name", "GH_TOKEN"), ("slot", "OTHER_SLOT"), ("egress_profile", None), ("policy_digest", "d" * 64),
                   ("run_id", "run-x"), ("attempt_id", "att-x")):
    C.check("grant: another %s is refused" % field, v.grant(**dict(GR, **{field: bad}), **B), False)
C.check("an unknown keyword is refused, never ignored", v.grant(**GR, **B, model="x"), False)
v_late = A.Verifier(w.s, directory=d, owners=ME, now=lambda: datetime.datetime(2026, 1, 1, 1, 0, tzinfo=datetime.timezone.utc))
C.check("at its expiry the consumed record approves nothing", (v_late.egress(**EG, **B), v_late.grant(**GR, **B)), (False, False))
# the record is replaced on disk after consumption (another digest): the consumption no longer matches
p = os.path.join(d, "%032x.json" % 20)
put(d, doc(20, expires_at="2026-01-01T02:00:00Z"))
C.check("a record rewritten after consumption approves nothing", (v.egress(**EG, **B), v.grant(**GR, **B)), (False, False))
put(d, doc(20))
C.check("the consumed bytes approve again", v.grant(**GR, **B), True)
os.unlink(p)
C.check("a removed record approves nothing", v.grant(**GR, **B), False)
put(d, doc(20))
# execute and review never share one record; a retry needs a new one (the store refuses; the verifier never sees a row)
kr = attempt("native-review")
C.raises("the execute record cannot be consumed by a review attempt", "authorization_mismatch", lambda: consume(kr, rec))
C.check("so the review attempt is approved for nothing", v.grant(**dict(GR, attempt_id=kr["attempt_id"]), **B), False)
k2 = attempt()
C.raises("nor reused by a second execute attempt", "authorization_consumed", lambda: consume(k2, rec))
C.check("the second attempt is approved for nothing", v.egress(**dict(EG, attempt_id=k2["attempt_id"]), **B), False)
# an egress-only record and a grant-only record
k3 = attempt()
put(d, doc(21, request_digest=REQ, grants=[]))
put(d, doc(22, request_digest=REQ, egress_profile=None, policy_digest=None, enforcement_image_id=None))
try:
    consume(k3, A.load("%032x" % 21, directory=d, owners=ME))
except StoreError as e:
    C.check("an egress-only record is consumable", e.code, None)
C.check("an egress-only record approves egress with no grants", v.egress(**dict(EG, attempt_id=k3["attempt_id"]),
                                                                          **dict(B, grants=())), True)
C.check("... and no grant", v.grant(**dict(GR, attempt_id=k3["attempt_id"]), **dict(B, grants=())), False)

# ══ 4. authz carries the binding; production_registry gates registration ═════════════════════════
node_auto, node_dev = types.SimpleNamespace(profile=Z.AUTONOMOUS), types.SimpleNamespace(profile=Z.TRUSTED_DEV)
C.check("a trusted-development node gets no A1 verifier", (lambda r: (r.verifier, r.egress_verifier))(A.production_registry(node_dev, w.s, directory=d, owners=ME)),
        (None, None))
C.check("an autonomous node without the record directory gets none", (lambda r: (r.verifier, r.egress_verifier))(
    A.production_registry(node_auto, w.s, directory=d + "-absent", owners=ME)), (None, None))
reg = A.production_registry(node_auto, w.s, directory=d, owners=ME, now=lambda: NOW)
C.check("an autonomous node with the directory gets both verifiers", (callable(reg.verifier), callable(reg.egress_verifier),
                                                                      reg.a1 is not None), (True, True, True))
C.check("they can never be replaced", code(lambda: reg.register(lambda **kw: True)), ("capability_unavailable", "verifier_already_registered"))
SNAP = types.SimpleNamespace(profile="anthropic-api", policy_digest=PD, run_id=w.run_id, attempt_id=k["attempt_id"])
C.check("check_egress approves through the A1 verifier with the binding",
        code(lambda: Z.check_egress(Z.AUTONOMOUS, SNAP, registry=reg, run_id=w.run_id, attempt_id=k["attempt_id"], binding=B)), (None, None))
C.check("check_egress without the binding is refused", code(lambda: Z.check_egress(Z.AUTONOMOUS, SNAP, registry=reg, run_id=w.run_id,
                                                                                   attempt_id=k["attempt_id"])), ("egress_not_authorized", "not_approved"))


def grants_gate(names=("ANTHROPIC_API_KEY",), binding=B, attempt_id=None):
    return Z.check_grants(Z.AUTONOMOUS, "controlled-egress", names, registry=reg, run_id=w.run_id, attempt_id=attempt_id or k["attempt_id"],
                          prerequisites_verified=True, enforcement_verified=True, egress=SNAP, egress_verified=True, binding=binding)


C.check("check_grants approves the bound grant", code(grants_gate), (None, None))
C.check("a grant outside the binding is refused before the verifier", code(lambda: grants_gate(("ANTHROPIC_API_KEY", "GH_TOKEN"))),
        ("grant_not_authorized", None))
C.check("a binding naming another slot is refused", code(lambda: grants_gate(binding=dict(B, grants=(("ANTHROPIC_API_KEY", "X"),)))),
        ("grant_not_authorized", None))
C.check("check_grants without the binding is refused", code(lambda: grants_gate(binding=None)), ("grant_not_authorized", None))
C.check("another attempt's grant is refused", code(lambda: grants_gate(attempt_id=k2["attempt_id"])), ("grant_not_authorized", None))
try:
    grants_gate(binding={"grants": ()})
    C.check("a malformed binding is a programming error", "accepted", "ValueError")
except ValueError:
    C.check("a malformed binding is a programming error", "ValueError", "ValueError")

T.cleanup(ROOT)
C.done()
