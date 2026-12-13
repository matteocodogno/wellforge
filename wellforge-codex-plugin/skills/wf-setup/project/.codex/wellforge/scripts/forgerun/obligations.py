"""Managed-resource obligations (WF-008 T2; plan.md 7, ADR managed-resource-obligations).

An obligation says "this resource may exist and must be verified released before its task is
reassigned or its run closed". It is not an ordinary effect: a caller never supplies its outcome.
Only a registered inspector's observation moves it, committed under revalidation (`observe`),
and the schema's triggers re-check every move for every other writer.
"""
from __future__ import annotations

import dataclasses
import re
import time
import uuid

from . import canonical, hooks, lifecycle, migrations
from . import clock as clock_mod
from . import store as store_mod
from .errors import StoreError

MODES = ("confirm", "reconcile")
EVIDENCE_CLASSES = ("decommissioned_by_control_plane", "state_destroyed_observed", "attested_loss")
LIFETIMES = ("static", "expiring")
# plan 19 / security #14: the exposure record's descriptive fields are closed, never free text. `source_kind` is
# where the grant came from (plan 10.1: `env:VAR`, `fd:N`; keychain and command sources are named by the plan and
# unsupported in WF-008 - a later amendment widens what a node can deliver, not what a record may say).
SOURCE_KINDS = ("env", "fd", "keychain", "command")
# `declared_revocation` is `<kind>` or `<kind>:<reference>`: how the grant is revoked, and an opaque reference
# (a ticket, a console path) of at most 128 safe characters - never a value, never a URL with a query.
REVOCATION_PATHS = ("provider_console", "provider_api", "expiry", "manual", "none")
_REVOCATION_REF = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")
_GRANT = re.compile(r"[A-Z][A-Z0-9_]{0,63}\Z")
MAX_SCOPE_NOTE = 256

# What looks like a secret value (best effort, never a guarantee): refused in a record, redacted in a message.
_SECRET_SHAPES = tuple(re.compile(p) for p in (
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"\bAKIA[0-9A-Z]{16}\b",
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})",
    r"\bsk-[A-Za-z0-9_-]{16,}",
    r"\bxox[baprs]-[A-Za-z0-9-]{10,}",
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
    r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}",
    r"(?i)\b(?:api[_-]?key|token|secret|passw(?:or)?d|authorization)\b\s*[:=]\s*\S{6,}",
    r"://[^/\s:@]+:[^/\s@]+@",
    r"[A-Za-z0-9+/_=-]{40,}",
))
MAX_ERROR_MESSAGE = 200


def _has_secret_shape(text):
    return any(p.search(text) for p in _SECRET_SHAPES)


def _bounded_message(text, limit=MAX_ERROR_MESSAGE):
    """Text that is safe to hand back to a caller: secret shapes redacted first (so one cut by the bound is not
    half-leaked), every non-printable character a space, runs of whitespace collapsed, at most `limit` characters."""
    if not isinstance(text, str):
        return ""
    for p in _SECRET_SHAPES:
        text = p.sub("[redacted]", text)
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "..."


def _type_name(value):
    return re.sub(r"[^A-Za-z0-9_.]", "_", type(value).__name__)[:80]

OB_COLUMNS = ("obligation_id", "run_id", "task_id", "attempt_id", "node_id", "runtime_id", "daemon_id",
              "endpoint", "kind", "role", "name", "nonce", "guards", "object_id", "ever_held", "state",
              "barrier_ref", "revision", "evidence", "opened_at", "updated_at")


# ── authority: who is committing an observation ─────────────────────────────────────────────
@dataclasses.dataclass(frozen=True)
class Controller:
    """The attempt's controller: the lease `(holder, token)`. Read-only Docker calls (`confirm`)."""
    holder: str
    token: int

    def describe(self):
        return {"kind": "controller", "holder": self.holder, "token": self.token}


@dataclasses.dataclass(frozen=True)
class Verifier:
    """The verifier of a sealed attempt: the `seal_id` it holds and who authorized it (`reconcile`)."""
    seal_id: str
    authorized_by: str

    def describe(self):
        return {"kind": "verifier", "seal_id": self.seal_id, "authorized_by": self.authorized_by}


@dataclasses.dataclass
class Observation:
    """What an inspector saw (plan 7.4). `finding` is `(name, argument)`: created(id), present(id),
    removed(id), never_sent(journal_pos), tombstone_established(tombstone_obligation_id),
    contained(consumers), absent_after_barrier(ref), inconclusive(reason). The inspector never names a
    state; the store maps the finding (see `_target`). `barrier_ref` accompanies the removal of a
    tombstone (plan 8.7: released only with a barrier)."""
    obligation_id: str
    based_on_revision: int
    node_binding_digest: str
    runtime_id: str
    daemon_id: str
    endpoint: str
    daemon_epoch: str
    finding: tuple
    journal_pos: object = None
    barrier_ref: object = None


# ── the inspector registry: once per process ────────────────────────────────────────────────
_INSPECTOR = [None]


def register_inspector(inspector):
    """Register the process's inspector, once. A later call (the same object or another) is refused:
    the inspector is part of the trusted computing base (M2), not something a caller swaps."""
    if not callable(getattr(inspector, "observe", None)):
        raise ValueError("an inspector has an observe(snapshot, *, mode, authority, deadline) method")
    if _INSPECTOR[0] is not None:
        raise StoreError("conflict", "an inspector is already registered in this process")
    _INSPECTOR[0] = inspector


def _unregister_for_tests():
    """Test scaffolding only: no production code calls this (the registry is once per process)."""
    _INSPECTOR[0] = None


# ── shared reads ────────────────────────────────────────────────────────────────────────────
def _attempt(c, attempt_id):
    store_mod._text("attempt_id", attempt_id)
    a = store_mod._one(c, "SELECT a.attempt_id, a.task_id, a.fence_token, a.state, t.run_id "
                          "FROM attempts a JOIN tasks t ON t.task_id = a.task_id WHERE a.attempt_id = ?",
                       (attempt_id,))
    if a is None:
        raise StoreError("not_found", "no attempt %r" % attempt_id, {"attempt_id": attempt_id})
    return a


def _controller_attempt(store, c, attempt_id, holder, token, operation, now, request_id):
    """The attempt, once `(holder, token)` is the task's current lease and the attempt's own."""
    a = _attempt(c, attempt_id)
    store._holder_check(c, a["task_id"], holder, token, operation, now, request_id)
    if a["fence_token"] != token:
        raise StoreError("stale_lease", "%s refused: attempt %s is not the holder's current attempt"
                         % (operation, attempt_id), {"attempt_id": attempt_id, "operation": operation})
    return a


def _binding(c, attempt_id):
    return store_mod._one(c, "SELECT * FROM attempt_bindings WHERE attempt_id = ?", (attempt_id,))


def _seal(c, attempt_id):
    return store_mod._one(c, "SELECT * FROM attempt_seals WHERE attempt_id = ?", (attempt_id,))


def _ev(a):
    return dict(run_id=a["run_id"], task_id=a["task_id"], attempt_id=a["attempt_id"])


def _remember_if_written(store, c, request_id, operation, fp, result):
    return store._remember(c, request_id, operation, fp, result) if request_id is not None else result


def _optional_request(request_id):
    if request_id is not None:
        store_mod._text("request_id", request_id)


# ── attempt_bindings ────────────────────────────────────────────────────────────────────────
def bind_attempt(store, *, attempt_id, holder, token, node_id, node_binding_digest, runtime_id, profile,
                 request_id=None, authorization=None):
    """Record which node and runtime an attempt runs on, once, before its first obligation (plan
    7.1). `profile` is the node's, read from `node.json` by the caller. Holder, token and expiry are
    checked in this transaction; a second binding of the attempt is `conflict`.

    `authorization` (WF-008C A1, integration.md 7.3): the verified identity of a root-owned one-shot
    attempt authorization record (`AUTHORIZATION_FIELDS`). It is consumed in THIS transaction, before
    the binding row: the record must name this attempt's request digest, procedure and sequence, must
    not have expired, and must never have been consumed (by id or by digest); anything else rolls the
    whole binding back (`authorization_mismatch` / `authorization_expired` / `authorization_consumed`)."""
    _optional_request(request_id)
    for name, v in (("node_id", node_id), ("node_binding_digest", node_binding_digest),
                    ("runtime_id", runtime_id), ("profile", profile)):
        store_mod._text(name, v)
    auth = _authorization_shape(authorization)
    payload = {"attempt_id": attempt_id, "holder": holder, "token": token, "node_id": node_id,
               "node_binding_digest": node_binding_digest, "runtime_id": runtime_id, "profile": profile}
    if auth is not None:
        payload["authorization"] = auth
    with store._write() as c:
        fp = None
        if request_id is not None:
            fp, seen = store._seen(c, request_id, "bind_attempt", payload)
            if seen is not None:
                return seen
        now = store.clock.now()
        a = _controller_attempt(store, c, attempt_id, holder, token, "bind_attempt", now, request_id)
        if auth is not None:
            _consume_authorization(store, c, a, auth, now, request_id)
        c.execute("INSERT INTO attempt_bindings (attempt_id, node_id, node_binding_digest, runtime_id, "
                  "profile, bound_at) VALUES (?, ?, ?, ?, ?, ?)",
                  (attempt_id, node_id, node_binding_digest, runtime_id, profile, now))
        data = {"attempt_id": attempt_id, "node_id": node_id, "node_binding_digest": node_binding_digest,
                "runtime_id": runtime_id, "profile": profile, "bound_at": now}
        store._journal(c, now, "attempt.bound", data, request_id=request_id, **_ev(a))
        hooks.point("mid_txn_after_event")
        return _remember_if_written(store, c, request_id, "bind_attempt", fp, data)


# ── one-shot attempt authorizations (WF-008C A1, schema v4) ─────────────────────────────────────
AUTHORIZATION_FIELDS = ("record_id", "record_digest", "request_sha256", "procedure", "attempt_seq", "expires_at")
_HEX32, _HEX64 = re.compile(r"^[0-9a-f]{32}$"), re.compile(r"^[0-9a-f]{64}$")


def _authorization_shape(auth):
    """The consumption identity, exactly `AUTHORIZATION_FIELDS`, well formed (a ValueError otherwise: a programming error
    of the caller, never a refusal of the record, which the caller has already parsed and verified)."""
    if auth is None:
        return None
    if not isinstance(auth, dict) or set(auth) != set(AUTHORIZATION_FIELDS):
        raise ValueError("authorization is exactly %s" % ", ".join(AUTHORIZATION_FIELDS))
    if not (isinstance(auth["record_id"], str) and _HEX32.match(auth["record_id"])):
        raise ValueError("authorization.record_id is 32 lowercase hex characters")
    for k in ("record_digest", "request_sha256"):
        if not (isinstance(auth[k], str) and _HEX64.match(auth[k])):
            raise ValueError("authorization.%s is 64 lowercase hex characters" % k)
    if auth["procedure"] not in migrations.A1_PROCEDURES:
        raise ValueError("authorization.procedure is one of %s" % ", ".join(migrations.A1_PROCEDURES))
    if isinstance(auth["attempt_seq"], bool) or not isinstance(auth["attempt_seq"], int) or auth["attempt_seq"] < 1:
        raise ValueError("authorization.attempt_seq is a positive integer")
    try:
        clock_mod.parse_ts(auth["expires_at"])
    except (TypeError, ValueError):
        raise ValueError("authorization.expires_at is a store timestamp") from None
    return dict(auth)


def _consume_authorization(store, c, a, auth, now, request_id):
    """Inside bind_attempt's transaction: compare the record's binding with what the store says this attempt is, then
    insert the consumption row. Every refusal raises, so the binding (and this row) roll back together."""
    row = store_mod._one(c, "SELECT a.seq, q.request_sha256, s.procedure FROM attempts a "
                            "JOIN tasks t ON t.task_id = a.task_id "
                            "LEFT JOIN run_requests q ON q.run_id = t.run_id "
                            "LEFT JOIN task_specs s ON s.task_id = a.task_id WHERE a.attempt_id = ?", (a["attempt_id"],))
    have = {"request_sha256": row["request_sha256"], "procedure": row["procedure"], "attempt_seq": row["seq"]}
    wrong = sorted(k for k, v in have.items() if auth[k] != v)
    if wrong:
        raise StoreError("authorization_mismatch", "the attempt authorization record %s is bound to another %s"
                         % (auth["record_id"], ", ".join(wrong)), {"attempt_id": a["attempt_id"], "fields": wrong,
                                                                     "record_id": auth["record_id"]})
    if not now < auth["expires_at"]:
        raise StoreError("authorization_expired", "the attempt authorization record %s expired at %s"
                         % (auth["record_id"], auth["expires_at"]), {"attempt_id": a["attempt_id"], "record_id": auth["record_id"]})
    used = store_mod._one(c, "SELECT attempt_id FROM attempt_authorizations WHERE record_id = ? OR record_digest = ? "
                             "OR attempt_id = ?", (auth["record_id"], auth["record_digest"], a["attempt_id"]))
    if used is not None:
        raise StoreError("authorization_consumed", "the attempt authorization record %s, or this attempt's authorization, "
                         "was already consumed" % auth["record_id"],
                         {"attempt_id": a["attempt_id"], "record_id": auth["record_id"], "consumed_by": used["attempt_id"]})
    data = dict(auth, attempt_id=a["attempt_id"], run_id=a["run_id"], consumed_at=now)
    c.execute("INSERT INTO attempt_authorizations (attempt_id, run_id, record_id, record_digest, request_sha256, "
              "procedure, attempt_seq, expires_at, consumed_at) VALUES (:attempt_id, :run_id, :record_id, "
              ":record_digest, :request_sha256, :procedure, :attempt_seq, :expires_at, :consumed_at)", data)
    store._journal(c, now, "attempt.authorization_consumed", data, request_id=request_id, **_ev(a))
    hooks.point("mid_txn_after_authorization")


def attempt_authorization(store, attempt_id):
    """The consumption row of the attempt (a dict), or None. Read-only."""
    with store._read() as c:
        return store_mod._one(c, "SELECT * FROM attempt_authorizations WHERE attempt_id = ?", (attempt_id,))


# ── seals ───────────────────────────────────────────────────────────────────────────────────
def seal_attempt(store, *, attempt_id, seal_id, sealed_by, request_id):
    """Record that the attempt is sealed: no controller acts for it any more and no non-tombstone
    obligation opens on it. Insert-only; the first seal stands (`conflict` for another). The fence
    layer (T5) decides *when* to seal; this is the record."""
    store_mod._text("request_id", request_id)
    store_mod._text("seal_id", seal_id)
    store_mod._text("sealed_by", sealed_by)
    payload = {"attempt_id": attempt_id, "seal_id": seal_id, "sealed_by": sealed_by}
    with store._write() as c:
        fp, seen = store._seen(c, request_id, "seal_attempt", payload)
        if seen is not None:
            return seen
        now = store.clock.now()
        a = _attempt(c, attempt_id)
        c.execute("INSERT INTO attempt_seals (attempt_id, seal_id, sealed_at, sealed_by, request_id) "
                  "VALUES (?, ?, ?, ?, ?)", (attempt_id, seal_id, now, sealed_by, request_id))
        data = {"attempt_id": attempt_id, "seal_id": seal_id, "sealed_at": now, "sealed_by": sealed_by,
                "request_id": request_id}
        store._journal(c, now, "attempt.sealed", data, request_id=request_id, **_ev(a))
        hooks.point("mid_txn_after_event")
        return store._remember(c, request_id, "seal_attempt", fp, data)


# ── open ────────────────────────────────────────────────────────────────────────────────────
def open(store, *, holder, token, attempt_id, kind, role, name, nonce, runtime_id, daemon_id, endpoint,
         guards=None, authority=None, request_id=None):  # noqa: A001 - the plan's name (7.4)
    """Open an obligation for a resource that may come to exist. It is `open`, revision 0, no object
    id, and exists BEFORE the first request that could create the resource (plan 7.6).

    A controller opens it: `holder`/`token` are the lease, checked in this transaction, and the
    attempt must be bound to `runtime_id` and unsealed (`attempt_sealed`). A `tombstone` is opened by
    the verifier of a sealed attempt (`holder=None, token=None, authority=Verifier(seal_id, ...)`,
    `guards` = the obligation it protects). `daemon_id` and `endpoint` are recorded because every
    later observation is revalidated against them (plan 7.4). Not a plan-listed argument: the table
    requires them; recorded as a decision."""
    if kind not in lifecycle.OB_KINDS:
        raise ValueError("kind must be one of %s" % ", ".join(lifecycle.OB_KINDS))
    for n, v in (("role", role), ("name", name), ("nonce", nonce), ("runtime_id", runtime_id),
                 ("daemon_id", daemon_id), ("endpoint", endpoint)):
        store_mod._text(n, v)
    _optional_request(request_id)
    tomb = kind == "tombstone"
    if tomb:
        if not isinstance(authority, Verifier) or guards is None or holder is not None or token is not None:
            raise ValueError("a tombstone is opened by a verifier: guards=<obligation id>, "
                             "authority=Verifier(...), holder=None, token=None")
    else:
        if guards is not None or authority is not None:
            raise ValueError("guards and authority are for tombstones only")
        store_mod._text("holder", holder)
    payload = {"holder": holder, "token": token, "attempt_id": attempt_id, "kind": kind, "role": role,
               "name": name, "nonce": nonce, "runtime_id": runtime_id, "daemon_id": daemon_id,
               "endpoint": endpoint, "guards": guards,
               "authority": None if authority is None else authority.describe()}
    with store._write() as c:
        fp = None
        if request_id is not None:
            fp, seen = store._seen(c, request_id, "open_obligation", payload)
            if seen is not None:
                return seen
        now = store.clock.now()
        if tomb:
            a = _attempt(c, attempt_id)
        else:
            a = _controller_attempt(store, c, attempt_id, holder, token, "open_obligation", now, request_id)
        binding = _binding(c, attempt_id)
        if binding is None:
            raise StoreError("invalid_transition", "attempt %s has no binding: bind it to a node and runtime "
                             "before its first obligation" % attempt_id,
                             {"attempt_id": attempt_id, "reason": "attempt_unbound"})
        if binding["runtime_id"] != runtime_id:
            raise StoreError("invalid_transition", "attempt %s is bound to runtime %r, not %r"
                             % (attempt_id, binding["runtime_id"], runtime_id),
                             {"attempt_id": attempt_id, "reason": "binding_mismatch"})
        seal = _seal(c, attempt_id)
        if tomb:
            if seal is None or seal["seal_id"] != authority.seal_id:
                raise StoreError("invalid_transition", "a tombstone is opened by the verifier holding the "
                                 "attempt's seal", {"attempt_id": attempt_id, "reason": "seal_mismatch"})
        elif seal is not None:
            raise StoreError("attempt_sealed", "attempt %s is sealed: no obligation is opened on it" % attempt_id,
                             {"attempt_id": attempt_id})
        obligation_id = "obl-" + uuid.uuid4().hex
        row = {"obligation_id": obligation_id, "run_id": a["run_id"], "task_id": a["task_id"],
               "attempt_id": attempt_id, "node_id": binding["node_id"], "runtime_id": runtime_id,
               "daemon_id": daemon_id, "endpoint": endpoint, "kind": kind, "role": role, "name": name,
               "nonce": nonce, "guards": guards, "object_id": None, "ever_held": 0, "state": "open",
               "barrier_ref": None, "revision": 0, "evidence": None, "opened_at": now, "updated_at": now}
        c.execute("INSERT INTO resource_obligations (%s) VALUES (%s)" % (
            ", ".join(OB_COLUMNS), ", ".join("?" * len(OB_COLUMNS))), [row[k] for k in OB_COLUMNS])
        hooks.point("mid_txn_after_state")
        store._journal(c, now, "obligation.opened", row, request_id=request_id, **_ev(a))
        hooks.point("mid_txn_after_event")
        return _remember_if_written(store, c, request_id, "open_obligation", fp,
                                    {"obligation_id": obligation_id, "attempt_id": attempt_id,
                                     "state": "open", "revision": 0})



# ── observe: read -> inspect (outside any transaction) -> commit under revalidation ─────────
FINDINGS = ("created", "present", "removed", "never_sent", "tombstone_established", "contained",
            "absent_after_barrier", "inconclusive", "tombstone_unused")
# plan 19 C2: what a `tombstone_unused` finding must prove. Its argument is exactly these fields.
UNUSED_BASES = ("create_refused_name_taken", "create_never_sent")
# what a controller (read-only Docker calls, `confirm`) may report; settling findings are the verifier's
CONTROLLER_FINDINGS = frozenset({"created", "present", "removed", "inconclusive"})


class _Stale(Exception):
    """An observation that no longer applies at commit: journaled, nothing changes."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _rows(c, sql, args=()):
    return store_mod._all(c, sql, args)


def _snapshot(c, attempt_id):
    a = _attempt(c, attempt_id)
    task = store_mod._one(c, "SELECT fence_counter, lease_holder, lease_token FROM tasks WHERE task_id = ?",
                          (a["task_id"],))
    return {"attempt_id": attempt_id, "run_id": a["run_id"], "task_id": a["task_id"],
            "obligations": _rows(c, "SELECT * FROM resource_obligations WHERE attempt_id = ? ORDER BY rowid",
                                 (attempt_id,)),
            "binding": _binding(c, attempt_id), "seal": _seal(c, attempt_id),
            "fence_counter": task["fence_counter"], "holder": task["lease_holder"]}


def _finding(ob):
    f = ob.finding
    if not (isinstance(f, (tuple, list)) and len(f) == 2 and f[0] in FINDINGS):
        raise _Stale("finding_unknown")
    try:
        canonical.dumps(list(f))
    except (TypeError, ValueError, RecursionError):
        raise _Stale("finding_invalid")
    return f[0], f[1]


def _need_id(arg):
    if not isinstance(arg, str) or not arg:
        raise _Stale("finding_invalid")
    return arg


def _target(c, row, ob, name, arg, controller):
    """finding -> `(to_state, changes)`; the store, never the inspector, names the state (plan 7.2).
    `changes` are the columns that change besides state/revision/evidence/updated_at. A finding that
    does not apply to this obligation's kind, state or history is `_Stale`; one that confirms what is
    already recorded returns `(None, {})`."""
    if controller and name not in CONTROLLER_FINDINGS:
        raise _Stale("finding_not_allowed")
    st, kind, obj, held = row["state"], row["kind"], row["object_id"], row["ever_held"]
    if name in ("created", "present"):
        arg = _need_id(arg)
        if st in ("open", "unknown"):
            if obj and arg != obj:
                raise _Stale("object_id_mismatch")
            return "held", {"object_id": arg, "ever_held": 1}
        if st == "held":
            if arg != obj:
                raise _Stale("object_id_mismatch")
            return None, {}
        raise _Stale("finding_inapplicable")
    if name == "removed":
        arg = _need_id(arg)
        changes = {}
        if kind == "tombstone":
            if ob.barrier_ref is None:
                raise _Stale("barrier_required")
            changes["barrier_ref"] = ob.barrier_ref
        if st == "held":
            if obj and arg != obj:
                raise _Stale("object_id_mismatch")
            changes.update(object_id=obj or arg, ever_held=1)
            return "released", changes
        if st in ("open", "unknown"):
            if obj and arg != obj:
                raise _Stale("object_id_mismatch")
            if not obj and ob.journal_pos is None:
                raise _Stale("removed_without_citation")  # the create's 2xx journal position is the proof
            changes.update(object_id=obj or arg, ever_held=1)
            return "released", changes
        if st == "quarantined":  # present + removed in one observation: the id is recorded now
            changes.update(object_id=arg, ever_held=1)
            return "released", changes
        raise _Stale("finding_inapplicable")
    if name == "inconclusive":
        if st in ("open", "held", "quarantined"):
            return "unknown", {}
        return None, {}
    # the settling findings: only for something never held
    if held or st not in ("open", "unknown", "quarantined"):
        raise _Stale("finding_inapplicable")
    if name == "never_sent":
        if kind == "volume" or st == "quarantined":
            raise _Stale("finding_inapplicable")
        return "never_created", {}
    if name == "tombstone_unused":
        if kind != "tombstone" or st not in ("open", "unknown"):
            raise _Stale("finding_inapplicable")
        _unused_proof(c, row, arg)
        return "unused", {}
    if name == "tombstone_established":
        if kind not in ("container", "network") or st == "quarantined":
            raise _Stale("finding_inapplicable")
        t = store_mod._one(c, "SELECT state FROM resource_obligations WHERE obligation_id = ? AND kind = 'tombstone' "
                              "AND guards = ? AND attempt_id = ?", (arg, row["obligation_id"], row["attempt_id"]))
        if t is None or t["state"] not in ("held", "released"):
            raise _Stale("tombstone_unproven")
        return "never_created", {}
    if name == "contained":
        if kind != "volume" or st == "quarantined":
            raise _Stale("finding_inapplicable")
        return "quarantined", {}
    if name == "absent_after_barrier":
        if kind != "volume":
            raise _Stale("finding_inapplicable")
        return "never_created", {"barrier_ref": _need_id(arg)}
    raise _Stale("finding_unknown")


def _unused_proof(c, row, arg):
    """Plan 19 C2: the evidence that a tombstone was NOT acquired and cannot materialize through an outstanding
    operation, as the store can check it. `arg` is exactly

        {"basis": "create_refused_name_taken" | "create_never_sent", "guarded": <the guarded obligation's id>,
         "journal_pos": <int >= 0: the journal line that concluded the tombstone's create (the 409 outcome) or, for
         create_never_sent, the seal anchor after which no create of it was issued>,
         "operations_concluded": true,    # every may_execute the journal holds for the tombstone's create has an outcome
         "conflicting_id": <str>}         # create_refused_name_taken only: the object the 409 named

    `create_refused_name_taken`: the daemon answered the tombstone's create with 409 naming an object, and that
    object is the guarded obligation's own recorded one (held, or released since): the name was taken by the
    original, so the tombstone was refused, not created. `create_never_sent`: the guarded obligation is settled
    without a resource (never_created) or released, and no create of the tombstone was ever sent. Either way the
    verifier asserts `operations_concluded`: no request for the tombstone is still in flight that could create it
    after the original's name is free. A malformed or unproven argument is `observation_stale`; nothing changes."""
    keys = {"basis", "guarded", "journal_pos", "operations_concluded"}
    if not isinstance(arg, dict):
        raise _Stale("finding_invalid")
    if arg.get("basis") not in UNUSED_BASES:
        raise _Stale("finding_invalid")
    if set(arg) != keys | ({"conflicting_id"} if arg["basis"] == "create_refused_name_taken" else set()):
        raise _Stale("finding_invalid")
    pos = arg["journal_pos"]
    if isinstance(pos, bool) or not isinstance(pos, int) or pos < 0:
        raise _Stale("finding_invalid")
    if not isinstance(arg["guarded"], str) or not arg["guarded"]:
        raise _Stale("finding_invalid")
    if arg["operations_concluded"] is not True:
        if arg["operations_concluded"] is False:
            raise _Stale("operations_not_concluded")
        raise _Stale("finding_invalid")
    if arg["guarded"] != row["guards"]:
        raise _Stale("guard_mismatch")
    g = store_mod._one(c, "SELECT state, object_id, attempt_id FROM resource_obligations WHERE obligation_id = ?",
                       (row["guards"],))
    if g is None or g["attempt_id"] != row["attempt_id"]:
        raise _Stale("guard_mismatch")
    if arg["basis"] == "create_refused_name_taken":
        cid = arg["conflicting_id"]
        if not isinstance(cid, str) or not cid:
            raise _Stale("finding_invalid")
        if g["state"] != "released":                  # r2 N4: a `held` guarded obligation may still go unknown
            raise _Stale("guarded_not_settled")
        if g["object_id"] != cid:
            raise _Stale("conflicting_id_mismatch")
    elif g["state"] not in ("never_created", "released"):
        raise _Stale("guarded_not_settled")


def _revalidate(store, c, now, a, task, binding, seal, retired, row, ob, authority, mode, current_digest):
    """Everything plan 7.4 item 3 lists, read in the commit transaction."""
    if row["state"] in lifecycle.OB_TERMINAL:
        raise _Stale("obligation_terminal")
    if row["revision"] != ob.based_on_revision:
        raise _Stale("revision_changed")
    # a digest is a non-empty string on every side: `None in {x, None}` must never be an answer (security #6)
    for digest in (ob.node_binding_digest, binding["node_binding_digest"]):
        if not isinstance(digest, str) or not digest:
            raise _Stale("node_binding_missing")
    if ob.node_binding_digest not in {binding["node_binding_digest"], current_digest}:
        raise _Stale("node_binding_changed")
    if ob.runtime_id != row["runtime_id"]:
        raise _Stale("runtime_mismatch")
    if ob.daemon_id != row["daemon_id"]:
        raise _Stale("daemon_mismatch")
    if ob.endpoint != row["endpoint"]:
        raise _Stale("endpoint_mismatch")
    if row["runtime_id"] in retired:
        raise _Stale("runtime_retired")
    if isinstance(authority, Controller):
        if seal is not None:
            raise _Stale("attempt_sealed")
        live = (task["lease_holder"] == authority.holder and task["lease_token"] == authority.token
                and a["fence_token"] == authority.token and task["state"] in ("claimed", "running")
                and lifecycle.lease_active(task, now))
        if not live:
            raise _Stale("lease_not_held")
    elif seal is None or seal["seal_id"] != authority.seal_id:
        raise _Stale("seal_mismatch")


def observe(store, attempt_id, *, mode, authority, request_id, timeout_s=30, timer=None,
            current_node_binding_digest=None):
    """The inspector-callback protocol (plan 7.4). There is no argument by which a caller supplies an
    outcome: the store hands the inspector a snapshot and commits what its findings justify.

    1. read   one read transaction: the snapshot (rows with their revision, binding, seal, fence);
    2. inspect NO transaction is open: the registered inspector observes under a deadline
       (`recovery._guarded`; a raise, a timeout or a malformed answer changes nothing);
    3. commit one write transaction: every observation is revalidated against the rows as they are
       NOW (revision, node binding, runtime/daemon/endpoint, authority, seal, retirement, recorded
       object id); a failing one is journaled `obligation.rejected` (`observation_stale`) and changes
       nothing; the store maps finding -> state (`_target`) and the schema's triggers re-check it.

    `mode='confirm'` takes a `Controller` (read-only Docker calls), `mode='reconcile'` a `Verifier`.
    Returns a report per obligation: applied, unchanged, rejected (code, reason) or no_observation."""
    from . import recovery
    if mode not in MODES:
        raise ValueError("mode is one of %s" % ", ".join(MODES))
    if not isinstance(authority, Controller if mode == "confirm" else Verifier):
        raise ValueError("mode %r takes a %s authority" % (mode, "Controller" if mode == "confirm" else "Verifier"))
    store_mod._text("request_id", request_id)
    inspector = _INSPECTOR[0]
    if inspector is None:
        raise StoreError("inspector_unregistered", "no inspector is registered in this process; nothing "
                         "was observed and nothing changed")
    payload = {"attempt_id": attempt_id, "mode": mode, "authority": authority.describe()}
    with store._read() as c:  # 1. read
        fp, seen = store._seen(c, request_id, "observe", payload)
        if seen is not None:
            return seen
        snap = _snapshot(c, attempt_id)
    live = [o for o in snap["obligations"] if o["state"] not in lifecycle.OB_TERMINAL]
    report = {"attempt_id": attempt_id, "mode": mode, "inspector": None, "obligations": []}
    if not live:
        return report
    deadline = time.monotonic() + timeout_s  # 2. inspect: outside every SQLite transaction
    how, value = recovery._guarded(
        lambda snapshot: inspector.observe(snapshot, mode=mode, authority=authority, deadline=deadline),
        snap, timeout_s, timer)
    error = None
    if how == "timeout":
        error = {"error": "timeout", "timeout_s": timeout_s}
    elif how == "raised":
        # the class and a bounded, sanitized message only (security #6): an inspector's exception text is
        # whatever a Docker response, a path or a library put in it - it is never handed back raw
        try:
            text = str(value)
        except Exception:  # noqa: BLE001 - an exception that cannot describe itself is still an error
            text = ""
        error = {"error": _type_name(value), "message": _bounded_message(text)}
    elif not (isinstance(value, (list, tuple)) and all(isinstance(x, Observation) for x in value)):
        error = {"error": "invalid_answer", "got": _type_name(value)}
    if error is not None:
        report["inspector"] = error
        report["obligations"] = [{"obligation_id": o["obligation_id"], "outcome": "no_observation"} for o in live]
        return report
    with store._write() as c:  # 3. commit
        fp, seen = store._seen(c, request_id, "observe", payload)
        if seen is not None:
            return seen
        now = store.clock.now()
        a = _attempt(c, attempt_id)
        task = store_mod._one(c, "SELECT * FROM tasks WHERE task_id = ?", (a["task_id"],))
        binding, seal = _binding(c, attempt_id), _seal(c, attempt_id)
        retired = {r[0] for r in c.execute("SELECT runtime_id FROM runtime_retirements")}
        rows = {r["obligation_id"]: r for r in _rows(c, "SELECT * FROM resource_obligations WHERE attempt_id = ?",
                                                     (attempt_id,))}
        done, written = set(), False
        for ob in value:
            entry = {"obligation_id": ob.obligation_id}
            who = authority.describe()
            try:
                if ob.obligation_id in done:
                    raise _Stale("duplicate_observation")
                done.add(ob.obligation_id)
                row = rows.get(ob.obligation_id)
                if row is None:
                    raise _Stale("unknown_obligation")
                _revalidate(store, c, now, a, task, binding, seal, retired, row, ob, authority, mode,
                            current_node_binding_digest)
                name, arg = _finding(ob)
                to, changes = _target(c, row, ob, name, arg, isinstance(authority, Controller))
                if to is None:
                    entry.update(outcome="unchanged", state=row["state"], revision=row["revision"])
                else:
                    lifecycle.ob_check(row["state"], to)
                    evidence = {"finding": [name, arg], "journal_pos": ob.journal_pos,
                                "daemon_epoch": ob.daemon_epoch, "mode": mode, "authority": who}
                    new = dict(row, state=to, revision=row["revision"] + 1, updated_at=now,
                               evidence=canonical.dumps(evidence), **changes)
                    moved = c.execute(
                        "UPDATE resource_obligations SET state = ?, revision = ?, object_id = ?, ever_held = ?, "
                        "barrier_ref = ?, evidence = ?, updated_at = ? WHERE obligation_id = ? AND state = ? "
                        "AND revision = ?",
                        (to, new["revision"], new["object_id"], new["ever_held"], new["barrier_ref"],
                         new["evidence"], now, row["obligation_id"], row["state"], row["revision"])).rowcount
                    if moved != 1:  # cannot happen under BEGIN IMMEDIATE
                        raise _Stale("revision_changed")
                    hooks.point("mid_txn_after_state")
                    store._journal(c, now, "obligation.observed",
                                   {"obligation_id": row["obligation_id"], "from": row["state"], "to": to,
                                    "from_revision": row["revision"], "revision": new["revision"],
                                    "object_id": new["object_id"], "ever_held": new["ever_held"],
                                    "barrier_ref": new["barrier_ref"], "evidence": evidence, "at": now},
                                   request_id=request_id, **_ev(a))
                    written = True
                    entry.update(outcome="applied", **{"from": row["state"], "to": to, "revision": new["revision"]})
            except _Stale as stale:
                try:
                    finding = list(ob.finding) if isinstance(ob.finding, (tuple, list)) else None
                    canonical.dumps(finding)
                except (TypeError, ValueError, RecursionError):
                    finding = None
                store._journal(c, now, "obligation.rejected",
                               {"obligation_id": ob.obligation_id, "based_on_revision": ob.based_on_revision,
                                "reason": stale.reason, "finding": finding, "mode": mode, "authority": who,
                                "at": now}, request_id=request_id, **_ev(a))
                written = True
                entry.update(outcome="rejected", code="observation_stale", reason=stale.reason)
            report["obligations"].append(entry)
        for o in live:
            if o["obligation_id"] not in done:
                report["obligations"].append({"obligation_id": o["obligation_id"], "outcome": "no_observation"})
        hooks.point("mid_txn_after_event")
        if not written:
            return report
        return store._remember(c, request_id, "observe", fp, report)


# ── retirement of a runtime (plan 7.7), the store's part ────────────────────────────────────
def retire_runtime(store, runtime_id, *, retirement_id, evidence_class, authorized_by, record, request_id):
    """Record that a runtime is retired and move every non-terminal obligation bound to it to
    `retired`, in one transaction. The control plane verifies the evidence (T6/T7: the three classes
    of plan 7.7, `forge-worker runtime retire`); this is the audit row and its effect, nothing more.

    Retired obligations no longer block `complete`, an administrative end or a run close (G2, G5);
    they still refuse a new attempt and `ready` (G1, G4): the work is re-planned in a new run. It
    resolves no ordinary effect and erases no credential exposure."""
    store_mod._text("request_id", request_id)
    store_mod._text("runtime_id", runtime_id)
    store_mod._text("retirement_id", retirement_id)
    store_mod._text("authorized_by", authorized_by)
    if evidence_class not in EVIDENCE_CLASSES:
        raise ValueError("evidence_class is one of %s" % ", ".join(EVIDENCE_CLASSES))
    record_json = store_mod._object("record", record)
    payload = {"runtime_id": runtime_id, "retirement_id": retirement_id, "evidence_class": evidence_class,
               "authorized_by": authorized_by, "record": record}
    with store._write() as c:
        fp, seen = store._seen(c, request_id, "retire_runtime", payload)
        if seen is not None:
            return seen
        now = store.clock.now()
        c.execute("INSERT INTO runtime_retirements (runtime_id, retirement_id, evidence_class, authorized_by, "
                  "record, at) VALUES (?, ?, ?, ?, ?, ?)",
                  (runtime_id, retirement_id, evidence_class, authorized_by, record_json, now))
        affected = _rows(c, "SELECT * FROM resource_obligations WHERE runtime_id = ? AND state NOT IN "
                            "('released','never_created','retired','unused') ORDER BY rowid", (runtime_id,))
        hooks.point("mid_txn_after_state")
        store._journal(c, now, "runtime.retired",
                       {"runtime_id": runtime_id, "retirement_id": retirement_id, "evidence_class": evidence_class,
                        "authorized_by": authorized_by, "record": record, "at": now,
                        "obligations": [r["obligation_id"] for r in affected]}, request_id=request_id)
        for r in affected:
            evidence = {"finding": ["runtime_retired", runtime_id], "retirement_id": retirement_id,
                        "authority": {"kind": "admin", "authorized_by": authorized_by}}
            lifecycle.ob_check(r["state"], "retired")
            c.execute("UPDATE resource_obligations SET state = 'retired', revision = ?, evidence = ?, updated_at = ? "
                      "WHERE obligation_id = ? AND state = ? AND revision = ?",
                      (r["revision"] + 1, canonical.dumps(evidence), now, r["obligation_id"], r["state"],
                       r["revision"]))
            store._journal(c, now, "obligation.observed",
                           {"obligation_id": r["obligation_id"], "from": r["state"], "to": "retired",
                            "from_revision": r["revision"], "revision": r["revision"] + 1,
                            "object_id": r["object_id"], "ever_held": r["ever_held"],
                            "barrier_ref": r["barrier_ref"], "evidence": evidence, "at": now},
                           request_id=request_id, run_id=r["run_id"], task_id=r["task_id"],
                           attempt_id=r["attempt_id"])
        hooks.point("mid_txn_after_event")
        return store._remember(c, request_id, "retire_runtime", fp,
                               {"runtime_id": runtime_id, "retirement_id": retirement_id,
                                "retired": [r["obligation_id"] for r in affected]})


# ── credential exposures (plan 10.5, AC-17.1) ───────────────────────────────────────────────
def record_credential_exposure(store, *, holder, token, attempt_id, worker_obligation_id, grant_name,
                               source_kind, declared_lifetime, declared_revocation, scope_note, request_id):
    """Record, before a grant is delivered, that this attempt's worker was given `grant_name`: names,
    the source kind, the caller-declared lifetime class (`static|expiring`), the declared revocation
    path and scope (free text, at most 256 characters), and the node `profile` - read from the
    attempt's binding, never from the caller. Never a value: `scope_note` is free text for the SCOPE of the grant
    ("repository contents, read-only") and must not contain a value - a note that looks like a secret (private
    key, provider token shapes, JWT, bearer, `key=value`, credentials in a URL, a long opaque string) is refused
    and nothing is recorded; the screen is best effort, not a guarantee, so callers never put a value there.
    `source_kind` and `declared_revocation` are closed (`SOURCE_KINDS`, `REVOCATION_PATHS` with an optional
    `:<reference>`), journaled as given. Insert-only and non-blocking: it
    describes a delivery, not an uncertain outcome; completion, cancellation, cleanup and retirement
    never resolve or erase it."""
    store_mod._text("request_id", request_id)
    if not isinstance(grant_name, str) or not _GRANT.match(grant_name):
        raise ValueError("grant_name matches ^[A-Z][A-Z0-9_]{0,63}$")
    if declared_lifetime not in LIFETIMES:
        raise ValueError("declared_lifetime is one of %s" % ", ".join(LIFETIMES))
    if source_kind not in SOURCE_KINDS:
        raise ValueError("source_kind is one of %s" % ", ".join(SOURCE_KINDS))
    kind_, _, ref = declared_revocation.partition(":") if isinstance(declared_revocation, str) else (None, "", "")
    if kind_ not in REVOCATION_PATHS or (":" in declared_revocation
                                         and (not _REVOCATION_REF.match(ref) or _has_secret_shape(ref))):
        raise ValueError("declared_revocation is one of %s, optionally followed by :<reference> of at most 128 "
                         "characters from [A-Za-z0-9._/-]" % ", ".join(REVOCATION_PATHS))
    if not isinstance(scope_note, str) or not scope_note.strip() or len(scope_note) > MAX_SCOPE_NOTE:
        raise ValueError("scope_note is a non-empty string of at most %d characters" % MAX_SCOPE_NOTE)
    if _has_secret_shape(scope_note):
        raise ValueError("scope_note looks like it contains a secret value; it describes the scope of a grant and "
                         "never contains a value (nothing was recorded)")
    payload = {"holder": holder, "token": token, "attempt_id": attempt_id,
               "worker_obligation_id": worker_obligation_id, "grant_name": grant_name,
               "source_kind": source_kind, "declared_lifetime": declared_lifetime,
               "declared_revocation": declared_revocation, "scope_note": scope_note}
    with store._write() as c:
        fp, seen = store._seen(c, request_id, "record_credential_exposure", payload)
        if seen is not None:
            return seen
        now = store.clock.now()
        a = _controller_attempt(store, c, attempt_id, holder, token, "record_credential_exposure", now, request_id)
        binding = _binding(c, attempt_id)
        if binding is None:
            raise StoreError("invalid_transition", "attempt %s has no binding: its node profile is unknown"
                             % attempt_id, {"attempt_id": attempt_id, "reason": "attempt_unbound"})
        if worker_obligation_id is not None and store_mod._one(
                c, "SELECT 1 AS n FROM resource_obligations WHERE obligation_id = ? AND attempt_id = ?",
                (worker_obligation_id, attempt_id)) is None:
            raise StoreError("not_found", "no obligation %r on attempt %s" % (worker_obligation_id, attempt_id),
                             {"obligation_id": worker_obligation_id, "attempt_id": attempt_id})
        data = {"exposure_id": "exp-" + uuid.uuid4().hex, "attempt_id": attempt_id,
                "worker_obligation_id": worker_obligation_id, "grant_name": grant_name,
                "source_kind": source_kind, "declared_lifetime": declared_lifetime,
                "declared_revocation": declared_revocation, "scope_note": scope_note,
                "profile": binding["profile"], "recorded_at": now}
        c.execute("INSERT INTO credential_exposures (exposure_id, attempt_id, worker_obligation_id, grant_name, "
                  "source_kind, declared_lifetime, declared_revocation, scope_note, profile, recorded_at) "
                  "VALUES (:exposure_id, :attempt_id, :worker_obligation_id, :grant_name, :source_kind, "
                  ":declared_lifetime, :declared_revocation, :scope_note, :profile, :recorded_at)", data)
        hooks.point("mid_txn_after_state")
        store._journal(c, now, "credential.exposed", data, request_id=request_id, **_ev(a))
        hooks.point("mid_txn_after_event")
        return store._remember(c, request_id, "record_credential_exposure", fp,
                               {"exposure_id": data["exposure_id"], "attempt_id": attempt_id,
                                "grant_name": grant_name, "profile": binding["profile"]})


# ── reconcile_attempt, inspect_attempt, list_obligations (plan 7.5) ──────────────────────────
def _native_attempt(c, run_id, attempt_id):
    store_mod._text("run_id", run_id)
    run = store_mod._one(c, "SELECT run_id, kind, state FROM runs WHERE run_id = ?", (run_id,))
    if run is None:
        raise StoreError("not_found", "no run %r" % run_id, {"run_id": run_id})
    if run["kind"] == "historical":
        raise StoreError("historical_readonly", "run %r is an imported record; its resources are never "
                         "reconciled" % run_id, {"run_id": run_id})
    a = _attempt(c, attempt_id) if store_mod._one(c, "SELECT 1 AS n FROM attempts WHERE attempt_id = ?",
                                                  (attempt_id,)) else None
    if a is None or a["run_id"] != run_id:
        raise StoreError("not_found", "run %r has no attempt %r" % (run_id, attempt_id),
                         {"run_id": run_id, "attempt_id": attempt_id})
    return run, a


WORKER_PROTOCOL = "forgeworker.reconcile_attempt"
REQUIRES_WORKER_REASON = "managed_resource_obligations"


def _worker_report(c, attempt_id, *, authorized_by, now):
    """What the database side can say about one attempt's need for the worker's reconciliation (plan 19 A2), read in
    the caller's transaction and never written. The machine-readable shape WF-009 acts on automatically:

        {"run_id", "task_id", "attempt_id", "run_state", "task_state",
         "outcome": "worker_reconciliation_required" | "nothing_to_reconcile",
         "requires_worker_reconciliation": bool, "protocol": "forgeworker.reconcile_attempt",
         "reason": "managed_resource_obligations",
         "authorized_by": who asked (None: not asked under resource authorization),
         "lease": {"state": "active" | "lapsed" | "none", "expires_at": ...},   # lifecycle.lease_active, now
         "seal": None | {"seal_id", "sealed_by", "sealed_at"},     # a seal row exists only after the worker's seal file
         "node_id", "runtime_id": the attempt binding's (None if unbound),
         "obligations": [{"obligation_id", "kind", "state", "blocking"}]   # every non-terminal one
         "blocking": [obligation ids that block complete/close]}

    Sealing an attempt that has managed-resource obligations is the worker's: the seal file under `ops.lock`
    first, then the seal row (`seal_attempt`), so the fence and the store agree on who may still act. This side
    never seals, never observes, never settles."""
    a = _attempt(c, attempt_id)
    task = store_mod._one(c, "SELECT * FROM tasks WHERE task_id = ?", (a["task_id"],))
    run = store_mod._one(c, "SELECT state FROM runs WHERE run_id = ?", (a["run_id"],))
    binding, seal = _binding(c, attempt_id), _seal(c, attempt_id)
    live = [r for r in _rows(c, "SELECT obligation_id, kind, state FROM resource_obligations WHERE attempt_id = ? "
                                "ORDER BY rowid", (attempt_id,)) if r["state"] not in lifecycle.OB_TERMINAL]
    evidence = any(task[col] is not None for col in ("lease_holder", "lease_token", "lease_expires_at"))
    lease = "active" if lifecycle.lease_active(task, now) else ("lapsed" if evidence else "none")
    rows = [{"obligation_id": r["obligation_id"], "kind": r["kind"], "state": r["state"],
             "blocking": r["state"] in lifecycle.OB_BLOCKING and r["kind"] != "tombstone"} for r in live]
    return {"run_id": a["run_id"], "task_id": a["task_id"], "attempt_id": attempt_id, "run_state": run["state"],
            "task_state": task["state"],
            "outcome": "worker_reconciliation_required" if rows else "nothing_to_reconcile",
            "requires_worker_reconciliation": bool(rows), "protocol": WORKER_PROTOCOL,
            "reason": REQUIRES_WORKER_REASON, "authorized_by": authorized_by,
            "lease": {"state": lease, "expires_at": task["lease_expires_at"]},
            "seal": None if seal is None else {"seal_id": seal["seal_id"], "sealed_by": seal["sealed_by"],
                                               "sealed_at": seal["sealed_at"]},
            "node_id": None if binding is None else binding["node_id"],
            "runtime_id": None if binding is None else binding["runtime_id"],
            "obligations": rows, "blocking": [r["obligation_id"] for r in rows if r["blocking"]]}


def reconcile_attempt(store, run_id, attempt_id, *, authorized_by, request_id):
    """Explicit and authorized, and read-only (plan 19 A2): the store NEVER seals an attempt that has managed-resource
    obligations and never settles one. There is one sealing protocol - the worker's `reconcile_attempt` (seal file
    under `ops.lock`, then `seal_attempt`) - and this reports what it must reconcile, in the shape
    `_worker_report` documents, so an operator or WF-009 can invoke it. An attempt with no
    non-terminal obligation reports `nothing_to_reconcile` (ordinary WF-007 attempts and effects are not touched).
    Works for attempts of open, waiting and closed native runs (M9); an imported historical run is
    `historical_readonly`. `request_id` is accepted for the caller's correlation; nothing is recorded under it."""
    store_mod._text("request_id", request_id)
    store_mod._text("authorized_by", authorized_by)
    with store._read() as c:
        _native_attempt(c, run_id, attempt_id)
        return _worker_report(c, attempt_id, authorized_by=authorized_by, now=store.clock.now())


def inspect_attempt(store, run_id, attempt_id):
    """Read-only (plan 7.5, M9): the attempt's obligations, binding and seal as the store has them.
    No store write, no lock, no seal, no inspector call."""
    with store._read() as c:
        _native_attempt(c, run_id, attempt_id)
        return _snapshot(c, attempt_id)


def list_obligations(store, *, include_terminal=False):
    """Read-only (`doctor --obligations`): the non-terminal obligations of every run, closed ones
    included (terminal ones too with `include_terminal`), oldest first."""
    with store._read() as c:
        where = "" if include_terminal else " WHERE state NOT IN ('released','never_created','retired','unused')"
        return _rows(c, "SELECT * FROM resource_obligations" + where + " ORDER BY rowid")
