"""One-shot attempt authorizations (WF-008C A1; specs/20261211-controlled-egress integration.md §1 "A1 bounds", §7.3).

The production verifier of `authz` on an autonomous node. Everything here is derived from two trusted sources and nothing
else: a ROOT-OWNED record in `<etc>/attempt-authorizations/` (written by an administrator with `forge-node`, never by the
service), and the WF-007 store row that consumed it (`obligations.bind_attempt(authorization=...)`, schema v4).

* **The record** (`parse`, `load`, `find`): `wellforge.attempt-authorization/v1`, exactly the §7.3 fields. It names the
  exact request (`request_digest`), procedure (`native-execute` / `native-review`) and attempt sequence - what an
  administrator knows before the attempt exists - plus the egress profile and its `policy_digest`, the worker and
  enforcement image Ids, the grants as `(name, slot)` pairs, and an expiry at most 24 h after issue. Its digest is the
  SHA-256 of the file, whose bytes must be exactly the record's canonical JSON (WF-007 `forgerun.canonical`).
* **Consumption** happens in the controller, in the transaction that binds the attempt (`identity()` is what the store
  checks and records). The store refuses a mismatch, an expired record and any second use.
* **The verifier** (`Verifier`): one object, registered for both `authz.register_egress` and `authz.register`. It approves
  only when the attempt's consumption row exists, the record file (re-read, still root-owned) has exactly the consumed
  digest, has not expired, and every field matches what is asked: profile, policy digest, both image Ids, the full grant
  set and this grant's slot. A call without the binding (`worker_image_id`, ...) is refused: there is no partial check.
* **Registration** (`production_registry`): only on an `autonomous_isolated` node and only when the root-owned record
  directory exists. Otherwise nothing is registered and grants / controlled egress stay unavailable (`no_verifier`).
  There is no flag, variable or configuration key that registers it, and no unconditional callback.

No credential value is ever seen here: names and slots only.
"""
from __future__ import annotations

import datetime
import errno
import json
import os
import re
import stat
from dataclasses import dataclass

from . import credentials, fs
from .errors import WorkerError

SCHEMA = "wellforge.attempt-authorization/v1"
DIRECTORY = "/etc/wellforge/attempt-authorizations"     # Linux: the forge-node layout row (root 0755, files root 0644)
OWNERS = (0,)                                            # root only: the service identity can never author a record
PROCEDURES = ("native-execute", "native-review")
FIELDS = ("schema", "record_id", "request_digest", "procedure", "attempt_seq", "egress_profile", "policy_digest",
          "worker_image_id", "enforcement_image_id", "grants", "issued_at", "expires_at")
MAX_RECORD = 16 * 1024
MAX_RECORDS = 256
MAX_GRANTS = 16
MAX_LIFETIME_S = 24 * 3600
MAX_ATTEMPT_SEQ = 1000          # the node writer's bound (forgenode.authorizations); the store bounds it further
_HEX32 = re.compile(r"\A[0-9a-f]{32}\Z")
_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")
_IMAGE_ID = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
_PROFILE = re.compile(r"\A[a-z][a-z0-9-]{0,47}\Z")
_TS = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z\Z")
_STORE_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"


def _bad(message, **detail):
    return WorkerError("grant_not_authorized", "attempt authorization record: %s" % message,
                       dict({"reason": "authorization_invalid"}, **detail))


def _ts(name, value):
    if not isinstance(value, str) or not _TS.match(value):
        raise _bad("%s is a UTC timestamp (YYYY-MM-DDTHH:MM:SS[.ffffff]Z)" % name)
    base, _, frac = value[:-1].partition(".")
    dt = datetime.datetime.strptime(base, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    return dt + datetime.timedelta(microseconds=int((frac + "000000")[:6]) if frac else 0)


def _store_ts(dt):
    return dt.astimezone(datetime.timezone.utc).strftime(_STORE_FMT)


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


@dataclass(frozen=True)
class Record:
    record_id: str
    request_digest: str
    procedure: str
    attempt_seq: int
    egress_profile: object          # str, or None for an attempt without controlled egress
    policy_digest: object
    worker_image_id: str
    enforcement_image_id: object
    grants: tuple                   # ((name, slot), ...) sorted by name
    issued_at: datetime.datetime
    expires_at: datetime.datetime
    digest: str

    def identity(self):
        """What `obligations.bind_attempt(authorization=...)` consumes and checks against the store."""
        return {"record_id": self.record_id, "record_digest": self.digest, "request_sha256": self.request_digest,
                "procedure": self.procedure, "attempt_seq": self.attempt_seq, "expires_at": _store_ts(self.expires_at)}

    def expired(self, now):
        return not now < self.expires_at


def _no_duplicates(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate key %r" % k)
        out[k] = v
    return out


def parse(data, *, name=None):
    """Bytes of one record -> `Record`. Strict: any deviation is `grant_not_authorized` / `authorization_invalid`."""
    import hashlib
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_RECORD:
        raise _bad("larger than %d bytes" % MAX_RECORD)
    try:
        doc = json.loads(bytes(data).decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (ValueError, UnicodeDecodeError):
        raise _bad("not valid JSON") from None
    if not isinstance(doc, dict) or set(doc) != set(FIELDS):
        raise _bad("exactly the fields %s" % ", ".join(FIELDS))
    if doc["schema"] != SCHEMA:
        raise _bad("schema is %s" % SCHEMA)
    rid = doc["record_id"]
    if not isinstance(rid, str) or not _HEX32.match(rid):
        raise _bad("record_id is 32 lowercase hex characters")
    if name is not None and name != rid + ".json":
        raise _bad("the file name is <record_id>.json", record_id=rid)
    if not isinstance(doc["request_digest"], str) or not _HEX64.match(doc["request_digest"]):
        raise _bad("request_digest is 64 lowercase hex characters")
    if doc["procedure"] not in PROCEDURES:
        raise _bad("procedure is one of %s" % ", ".join(PROCEDURES))
    seq = doc["attempt_seq"]
    if isinstance(seq, bool) or not isinstance(seq, int) or not 1 <= seq <= MAX_ATTEMPT_SEQ:
        raise _bad("attempt_seq is an integer 1..%d" % MAX_ATTEMPT_SEQ)
    prof, pd, enf = doc["egress_profile"], doc["policy_digest"], doc["enforcement_image_id"]
    if prof is None:
        if pd is not None or enf is not None:
            raise _bad("policy_digest and enforcement_image_id are named by, and only by, an egress profile")
    else:
        if not isinstance(prof, str) or not _PROFILE.match(prof):
            raise _bad("egress_profile is a catalogue profile name")
        if not isinstance(pd, str) or not _HEX64.match(pd):
            raise _bad("policy_digest is 64 lowercase hex characters")
        if not isinstance(enf, str) or not _IMAGE_ID.match(enf):
            raise _bad("enforcement_image_id is sha256:<64 hex>")
    if not isinstance(doc["worker_image_id"], str) or not _IMAGE_ID.match(doc["worker_image_id"]):
        raise _bad("worker_image_id is sha256:<64 hex>")
    if enf is not None and enf == doc["worker_image_id"]:
        raise _bad("the enforcement image is never the worker image")
    grants = doc["grants"]
    if not isinstance(grants, list) or len(grants) > MAX_GRANTS or (not grants and prof is None):
        raise _bad("grants is a list of at most %d {name, slot} objects; empty only for an egress-only attempt" % MAX_GRANTS)
    pairs = []
    for g in grants:
        if not isinstance(g, dict) or set(g) != {"name", "slot"}:
            raise _bad("each grant is exactly {name, slot}")
        if not all(isinstance(g[k], str) and credentials.name_problem(g[k]) is None for k in ("name", "slot")):
            raise _bad("grant names and slots follow the WF-008A credential name rules")
        pairs.append((g["name"], g["slot"]))
    if [p[0] for p in pairs] != sorted({p[0] for p in pairs}):
        raise _bad("grants are sorted by name, each name once")
    issued, expires = _ts("issued_at", doc["issued_at"]), _ts("expires_at", doc["expires_at"])
    if not issued < expires or (expires - issued).total_seconds() > MAX_LIFETIME_S:
        raise _bad("expires_at is after issued_at, at most %d hours later" % (MAX_LIFETIME_S // 3600))
    if bytes(data) != _canonical(doc):
        raise _bad("the file is not the record's canonical JSON (records are written once, never edited)",
                   reason="record_not_canonical")
    return Record(record_id=rid, request_digest=doc["request_digest"], procedure=doc["procedure"], attempt_seq=seq,
                  egress_profile=prof, policy_digest=pd, worker_image_id=doc["worker_image_id"], enforcement_image_id=enf,
                  grants=tuple(pairs), issued_at=issued, expires_at=expires, digest=hashlib.sha256(bytes(data)).hexdigest())


def _open_dir(directory, owners):
    """The record directory: every component a real directory owned by `owners` (root), never group/other-writable."""
    return fs.open_dir_chain(directory, owners=owners)


def _read(dfd, name, owners):
    """One record file under `dfd`: no symlink, regular, owned by `owners`, not group/other-WRITABLE (it is world-readable
    by design: root writes, the service reads), one link, bounded."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)
    except OSError as e:
        if e.errno == errno.ENOENT:
            raise WorkerError("grant_not_authorized", "no attempt authorization record %s" % name[:40],
                              {"reason": "authorization_missing"}) from None
        raise _bad("cannot open %s: %s" % (name[:40], errno.errorcode.get(e.errno, e.errno))) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _bad("%s is not a regular file" % name[:40])
        if st.st_uid not in owners:
            raise _bad("%s is not owned by root" % name[:40], reason="authorization_untrusted")
        if st.st_mode & 0o022:
            raise _bad("%s is group- or world-writable" % name[:40], reason="authorization_untrusted")
        if st.st_nlink != 1:
            raise _bad("%s has %d links" % (name[:40], st.st_nlink), reason="authorization_untrusted")
        data = os.read(fd, MAX_RECORD + 1)
    finally:
        os.close(fd)
    return parse(data, name=name)


def load(record_id, *, directory=DIRECTORY, owners=OWNERS):
    if not isinstance(record_id, str) or not _HEX32.match(record_id):
        raise _bad("record_id is 32 lowercase hex characters")
    dfd = _open_dir(directory, owners)
    try:
        return _read(dfd, record_id + ".json", owners)
    finally:
        os.close(dfd)


def find(request_digest, procedure, attempt_seq, *, directory=DIRECTORY, owners=OWNERS):
    """The ONE record for this request, procedure and attempt sequence (`grant_not_authorized` / `authorization_missing`
    when there is none, `authorization_ambiguous` when there are several). Malformed or untrusted files never match."""
    dfd = _open_dir(directory, owners)
    try:
        names = sorted(n for n in os.listdir(dfd) if n.endswith(".json") and _HEX32.match(n[:-5]))
        if len(names) > MAX_RECORDS:
            raise _bad("more than %d records in the directory" % MAX_RECORDS)
        hits = []
        for n in names:
            try:
                r = _read(dfd, n, owners)
            except WorkerError:
                continue
            if (r.request_digest, r.procedure, r.attempt_seq) == (request_digest, procedure, attempt_seq):
                hits.append(r)
    finally:
        os.close(dfd)
    if not hits:
        raise WorkerError("grant_not_authorized", "no attempt authorization record names this request, procedure and attempt",
                          {"reason": "authorization_missing", "procedure": procedure, "attempt_seq": attempt_seq})
    if len(hits) > 1:
        raise WorkerError("grant_not_authorized", "%d attempt authorization records name this attempt" % len(hits),
                          {"reason": "authorization_ambiguous", "records": [h.record_id for h in hits]})
    return hits[0]


def store_identity(store, attempt_id):
    """What the store says the attempt is: `(request_sha256, procedure, seq)` (None parts when the run has no request)."""
    with store._read() as c:
        row = c.execute("SELECT q.request_sha256, s.procedure, a.seq FROM attempts a JOIN tasks t ON t.task_id = a.task_id "
                        "LEFT JOIN run_requests q ON q.run_id = t.run_id LEFT JOIN task_specs s ON s.task_id = a.task_id "
                        "WHERE a.attempt_id = ?", (attempt_id,)).fetchone()
    return None if row is None else tuple(row)


def _utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


class Verifier:
    """The A1 verifier. `store` is the attempt's WF-007 store; `now()` an aware UTC datetime (tests inject)."""
    a1 = True                       # marks a registry whose verifiers need a consumed record (run.py consumes one)

    def __init__(self, store, *, directory=DIRECTORY, owners=OWNERS, now=None):
        self.store, self.directory, self.owners, self.now = store, directory, tuple(owners), now or _utcnow

    def _record(self, run_id, attempt_id):
        from forgerun import obligations as OB
        row = OB.attempt_authorization(self.store, attempt_id)
        if row is None or row["run_id"] != run_id:
            return None
        r = load(row["record_id"], directory=self.directory, owners=self.owners)
        if r.digest != row["record_digest"] or r.expired(self.now()):
            return None
        return r

    @staticmethod
    def _binding_ok(r, kw):
        if set(kw) - {"worker_image_id", "enforcement_image_id", "grants", "egress_profile", "policy_digest", "slot"}:
            return False
        if "worker_image_id" not in kw or "grants" not in kw:
            return False                                   # no partial check: the caller must pass the whole binding
        grants = tuple(sorted(tuple(p) for p in kw["grants"]))
        return (kw["worker_image_id"] == r.worker_image_id and kw.get("enforcement_image_id") == r.enforcement_image_id
                and grants == r.grants)

    def egress(self, **kw):
        try:
            profile, policy_digest = kw.pop("profile"), kw.pop("policy_digest")
            run_id, attempt_id = kw.pop("run_id"), kw.pop("attempt_id")
            r = self._record(run_id, attempt_id)
            return bool(r is not None and r.egress_profile is not None and profile == r.egress_profile
                        and policy_digest == r.policy_digest and self._binding_ok(r, kw))
        except (KeyError, WorkerError):
            return False

    def grant(self, **kw):
        try:
            name, run_id, attempt_id = kw.pop("name"), kw.pop("run_id"), kw.pop("attempt_id")
            r = self._record(run_id, attempt_id)
            if r is None or not self._binding_ok(r, {k: v for k, v in kw.items() if k not in ("egress_profile", "policy_digest")}):
                return False
            if (kw.get("egress_profile"), kw.get("policy_digest")) != (r.egress_profile, r.policy_digest):
                return False
            return (name, kw.get("slot")) in r.grants
        except (KeyError, WorkerError):
            return False


def directory_present(directory=DIRECTORY, owners=OWNERS):
    """True when the root-owned record directory exists and is trusted (the A1 opt-in, created by `forge-node install`)."""
    try:
        os.close(_open_dir(directory, owners))
        return True
    except (WorkerError, OSError):
        return False


def production_registry(node, store, *, directory=DIRECTORY, owners=OWNERS, now=None):
    """A registry with the A1 verifier for both slots on an autonomous node whose record directory exists; otherwise an
    empty registry (nothing approves). Never the process default: one controller process, one attempt, one store."""
    from . import authz
    reg = authz.Registry()
    if getattr(node, "profile", None) == authz.AUTONOMOUS and directory_present(directory, owners):
        v = Verifier(store, directory=directory, owners=owners, now=now)
        reg.register_egress(v.egress)
        reg.register(v.grant)
        reg.a1 = v
    return reg
