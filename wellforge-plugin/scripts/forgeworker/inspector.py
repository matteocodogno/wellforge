"""The inspector callback of WF-007 obligations (WF-008 T7; plan §7.4, §8.6, §8.10). Standard library only
(`forgerun` is imported lazily, by `install` and `is_registered`).

`forgerun.obligations.observe` has no argument by which a caller supplies an outcome: it hands the registered
inspector a snapshot, outside every SQLite transaction, and commits what the inspector's findings justify.
This is that inspector - part of the trusted computing base, registered once per process (`install`).

* **confirm mode** (the controller): read-only Docker calls. `open`/`unknown` -> `created(id)` when exactly one
  object carries the obligation's nonce, run and attempt labels; `held` -> `present(id)` while it is there,
  `removed(id)` on a 404 by id (the controller's own removal, confirmed); anything unreadable, replaced,
  missing or not ours -> `inconclusive`. A controller never reports a settling finding (the store refuses it).
* **reconcile mode** (the verifier of a sealed attempt): `quiesce.Quiescer.settle`, under the verifier's
  fence (it mutates only through `Fence.guarded_call`: lock, seal, `may_execute`, deadline D_v).

The inspector runs in the store's guarded worker thread, so it never touches the caller's `Store`
connection: the one store write it needs (opening a tombstone obligation) goes through the context's
`tombstone_opener`, which owns its own connection. Per-attempt context is bound by the caller of
`observe` (`reconcile.reconcile_attempt`, T10's controller) with `Inspector.bind`; with no context the
inspector raises and `observe` changes nothing.
"""
from __future__ import annotations

import contextlib
import dataclasses
import threading

from . import dockerapi
from .errors import WorkerError
from .quiesce import HOST_KIND, Quiescer, Settlement, _inconclusive, settle_host_group, _labels_of, _ours, adopt, volume_object_id


@dataclasses.dataclass
class Context:
    """Everything the inspector needs for ONE attempt. `client` is a negotiated `DockerClient` (reconcile mode:
    built with the verifier fence's hooks); `fence` the verifier's sealed `Fence` and `seal_id` its seal."""
    runtime: object
    client: object
    journal: object = None
    fence: object = None
    seal_id: object = None
    image: object = None
    tombstone_opener: object = None
    controller_status: object = None
    host: object = None                  # `quiesce.HostEvidence` (host process groups); None = none can be settled
    hooks: object = None
    deadline: object = None
    results: dict = dataclasses.field(default_factory=dict)       # obligation_id -> Settlement (last reconcile pass)


class Inspector:
    def __init__(self, resolver=None):
        self.resolver = resolver
        self._ctx = {}
        self._lock = threading.Lock()

    @contextlib.contextmanager
    def bind(self, attempt_id, ctx):
        with self._lock:
            if attempt_id in self._ctx:
                raise RuntimeError("a context is already bound for attempt %r" % (attempt_id,))
            self._ctx[attempt_id] = ctx
        try:
            yield ctx
        finally:
            with self._lock:
                self._ctx.pop(attempt_id, None)

    def _context(self, snapshot, mode, authority):
        with self._lock:
            ctx = self._ctx.get(snapshot["attempt_id"])
        if ctx is None and self.resolver is not None:
            ctx = self.resolver(snapshot, mode, authority)
        if ctx is None:
            raise WorkerError("capability_unavailable", "no inspection context for attempt %s" % snapshot["attempt_id"],
                              {"reason": "no_context"})
        return ctx

    # ── the callback ─────────────────────────────────────────────────────────────────────────
    def observe(self, snapshot, *, mode, authority, deadline):
        from forgerun.obligations import Observation
        ctx = self._context(snapshot, mode, authority)
        if mode == "reconcile":
            if ctx.fence is None or ctx.seal_id is None or getattr(authority, "seal_id", None) != ctx.seal_id:
                raise WorkerError("attempt_sealed", "the verifier's seal is not the one this inspection holds",
                                  {"reason": "seal_mismatch"})
            q = Quiescer(ctx.runtime, ctx.client, fence=ctx.fence, journal=ctx.journal, seal_id=ctx.seal_id,
                         image=ctx.image, tombstone_opener=ctx.tombstone_opener, controller_status=ctx.controller_status,
                         hooks=ctx.hooks, deadline=ctx.deadline, host=ctx.host)
            settlements = q.settle(snapshot)
        else:
            settlements = self._confirm(snapshot, ctx)
        epoch = self._epoch(ctx)
        digest = (snapshot.get("binding") or {}).get("node_binding_digest")
        out = []
        for s in settlements:
            ctx.results[s.obligation_id] = s
            if s.finding is None:
                continue
            row = s.row
            out.append(Observation(obligation_id=s.obligation_id, based_on_revision=row["revision"],
                                   node_binding_digest=digest, runtime_id=row["runtime_id"], daemon_id=row["daemon_id"],
                                   endpoint=row["endpoint"], daemon_epoch=epoch, finding=tuple(s.finding),
                                   journal_pos=s.journal_pos, barrier_ref=s.barrier_ref))
        return out

    @staticmethod
    def _epoch(ctx):
        if ctx.runtime is None:                    # a host attempt: no daemon, no epoch
            return ""
        try:
            return ctx.runtime.current_epoch(ctx.client) or ""
        except WorkerError:
            return ""

    # ── confirm (controller) ─────────────────────────────────────────────────────────────────
    def _confirm(self, snapshot, ctx):
        live = [r for r in snapshot["obligations"] if r["state"] in ("open", "held", "unknown")]
        # a host process group is judged from process identity, never from the daemon: its continuity is not Docker's
        out = [settle_host_group(r, ctx.host, may_signal=False) if ctx.host is not None else _inconclusive(r, "no_host_evidence", "unverifiable")
               for r in live if r["kind"] == HOST_KIND]
        rows = [r for r in live if r["kind"] in ("container", "network", "volume")]
        if ctx.runtime is None:                    # a host attempt holds no daemon object: were one ever recorded, it is not confirmable
            return out + [_inconclusive(r, "no_runtime", "unverifiable") for r in rows]
        try:
            ctx.runtime.require_continuity(ctx.client)
        except WorkerError as e:
            return out + [_inconclusive(r, "continuity_lost", "continuity_lost") for r in rows]
        for r in rows:
            try:
                s = self._confirm_one(r, ctx.client)
                if s.finding is not None and s.finding[0] == "removed":
                    # a 404 is removal evidence only from the recorded daemon: the continuity checked at the start of
                    # the batch says nothing about THIS answer (plan §19 A4 / Low #5): check again, after the read
                    ctx.runtime.require_continuity(ctx.client)
                out.append(s)
            except (WorkerError, dockerapi.DockerApiError) as e:
                out.append(_inconclusive(r, getattr(e, "code", "docker_error"), getattr(e, "code", "backend_unavailable")))
        return out

    @staticmethod
    def _confirm_one(row, client):
        kind = row["kind"]
        if row["state"] == "held":
            oid = row["object_id"]
            name_or_id = row["name"] if kind == "volume" else oid
            try:
                info = {"container": client.container_inspect, "network": client.network_inspect,
                        "volume": client.volume_inspect}[kind](name_or_id)
            except dockerapi.DockerApiError as e:
                if e.status == 404:
                    return Settlement(row["obligation_id"], row, ("removed", oid))
                return _inconclusive(row, "status_%s" % e.status, "backend_unavailable")
            ident = volume_object_id(info) if kind == "volume" else oid
            if ident != oid or not _ours(_labels_of(kind, info), row):
                return _inconclusive(row, "ownership_mismatch", "ownership_mismatch")
            return Settlement(row["obligation_id"], row, ("present", oid))
        a = adopt(client, row)
        if a.state == "one":
            return Settlement(row["obligation_id"], row, ("created", a.object_id))
        if a.state == "mismatch":
            return _inconclusive(row, "ownership_mismatch", "ownership_mismatch")
        return _inconclusive(row, "not_found" if a.state == "none" else "list_unreadable")


def install(resolver=None):
    """Create the process's inspector and register it with `forgerun.obligations` (once per process)."""
    from forgerun import obligations
    ins = Inspector(resolver)
    obligations.register_inspector(ins)
    return ins


def is_registered(inspector):
    """True when `inspector` is the one registered in this process (a caller refuses to seal otherwise)."""
    from forgerun import obligations
    return obligations._INSPECTOR[0] is inspector       # noqa: SLF001 - the registry has no reader
