"""Owned-only, idempotent cleanup of one attempt's managed resources (WF-008 T13; plan §7.6, §8.4, §14 I7; AC-7.3, AC-7.4,
AC-10.9, AC-10.10, AC-10.11).

* **Refuses before the outputs are collected** (AC-10.10): `handoff.Ledger.check_cleanup()` first; nothing is inspected or
  removed until every required output is collected or explicitly declared absent (`required_output_missing`).
* **Owned only** (AC-7.3): the work list is the store's obligations of THIS attempt, never a daemon listing, so there is no
  list to truncate and no object it does not name (AC-7.4, AC-10.11: any number of resources). A resource is acted on by its
  recorded id (a nonce-adopted id for an obligation whose create answer was lost, found by the nonce, run and attempt labels
  together) and only after its labels still say it is ours; a look-alike (same name, other labels), a replaced object or an
  ambiguous adoption is left untouched and reported (`foreign_untouched`).
* **Never over a running worker**: a container that still runs is not removed; cleanup does not conclude termination
  (`still_running`, blocks).
* **Idempotent**: terminal obligations are not work; a second run finds nothing to do and says so. A crash between any two
  steps converges on the next run (every step is by recorded id; removal of a gone object is `already_gone`).
* Every removal is a fenced mutation (journaled `may_execute`, refused after the seal) and is verified gone by an inspect that
  answers 404; the obligation reaches `released` only through the registered inspector's confirm observation (`observe`).
  `cleaned` is marked in the handoff ledger only when everything this attempt owned is gone.
* Tombstones and `host_process_group` obligations are not this controller's: they are reported as `not_ours` and stay as
  they are (the verifier's `reconcile_attempt` settles tombstones; host groups stay blocking, plan §8.4).
"""
from __future__ import annotations

from . import dockerapi
from .errors import WorkerError
from .quiesce import _labels_of, _ours, adopt, volume_object_id

_ORDER = {"container": 0, "network": 1, "volume": 2}
_TERMINAL = frozenset({"released", "never_created", "retired", "unused"})


def _lookup(client, kind, ident):
    return {"container": client.container_inspect, "network": client.network_inspect, "volume": client.volume_inspect}[kind](ident)


def _remover(fence, kind, ident, meta):
    c = fence.client
    if kind == "container":
        return fence.guarded_call("containers.remove", lambda h: c.container_remove(ident, deadline=h.deadline), meta=meta(object_id=ident))
    if kind == "network":
        return fence.guarded_call("networks.remove", lambda h: c.network_remove(ident, deadline=h.deadline), meta=meta(object_id=ident))
    return fence.guarded_call("volumes.remove", lambda h: c.volume_remove(ident, deadline=h.deadline), meta=meta(name=ident))


def _gone(client, kind, ident):
    try:
        _lookup(client, kind, ident)
    except dockerapi.DockerApiError as e:
        if e.status == 404:
            return True
        raise
    return False


def _one(fence, row, meta):
    """The outcome of one obligation row: `{outcome, ...}`; never raises for the resource itself."""
    kind, client = row["kind"], fence.client
    name = row["name"]
    ident = name if kind == "volume" else row["object_id"]
    try:
        if ident is None:                                    # open/unknown with no id: a create whose answer may have been lost
            a = adopt(client, row)
            if a.state == "none":
                return {"outcome": "unsettled", "reason": "no_object_found"}
            if a.state != "one":
                return {"outcome": "foreign_untouched" if a.state == "mismatch" else "unsettled", "reason": a.detail or a.state}
            ident = name if kind == "volume" else a.object_id
        try:
            info = _lookup(client, kind, ident)
        except dockerapi.DockerApiError as e:
            if e.status == 404:
                return {"outcome": "already_gone"}
            return {"outcome": "failed", "reason": "status_%s" % e.status}
        if not _ours(_labels_of(kind, info), row) or (kind == "volume" and info.get("Name") != name):
            return {"outcome": "foreign_untouched", "reason": "labels_not_ours", "object_id": ident}
        if kind == "volume" and row["object_id"] is not None and volume_object_id(info) != row["object_id"]:
            return {"outcome": "foreign_untouched", "reason": "volume_replaced", "object_id": ident}
        if kind == "container" and (info.get("State") or {}).get("Running"):
            return {"outcome": "still_running", "object_id": ident}
        try:
            _remover(fence, kind, ident, meta)
        except dockerapi.DockerApiError as e:
            if e.status != 404:
                return {"outcome": "failed", "reason": "status_%s" % e.status, "object_id": ident}
        if not _gone(client, kind, ident):
            return {"outcome": "failed", "reason": "still_present", "object_id": ident}
        return {"outcome": "removed", "object_id": ident}
    except WorkerError as e:                                   # sealed, lease, continuity, transport: uncertainty, never a pass
        return {"outcome": "failed", "reason": e.code, "object_id": ident}
    except dockerapi.DockerApiError as e:
        return {"outcome": "failed", "reason": "status_%s" % e.status, "object_id": ident}


def cleanup_attempt(fence, *, rows, observe, ledger, meta=None):
    """Clean up what this attempt owns. `rows()` -> the store's obligation rows of the attempt (`obligations.inspect_attempt`);
    `observe()` runs the controller's confirm observation (the registered inspector) and returns nothing the caller must trust;
    `ledger` is the attempt's `handoff.Ledger`; `meta(**extra)` supplies the journal's runtime identity fields. Returns the
    report `{"complete", "outcomes", "remaining"}`; raises `required_output_missing` before touching anything."""
    ledger.check_cleanup()
    meta = meta or (lambda **extra: dict(extra))
    observe()                                                  # open -> held for what the daemon already shows is ours
    todo = [r for r in rows() if r["state"] not in _TERMINAL]
    work = sorted((r for r in todo if r["kind"] in _ORDER), key=lambda r: (_ORDER[r["kind"]], -todo.index(r)))
    outcomes = [{"obligation_id": r["obligation_id"], "kind": r["kind"], "name": r["name"], "state": r["state"], "outcome": "not_ours"}
                for r in todo if r["kind"] not in _ORDER]
    for r in work:
        out = _one(fence, r, meta)
        outcomes.append(dict({"obligation_id": r["obligation_id"], "kind": r["kind"], "name": r["name"], "state": r["state"]}, **out))
    observe()                                                  # held -> released for what is verifiably gone
    remaining = [r["obligation_id"] for r in rows() if r["state"] not in _TERMINAL and r["kind"] != "tombstone"]
    complete = not remaining and all(o["outcome"] in ("removed", "already_gone", "not_ours") for o in outcomes)
    if complete:
        ledger.mark_cleaned()
    return {"complete": complete, "outcomes": outcomes, "remaining": remaining}
