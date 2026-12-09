"""`reconcile_attempt` (the verifier) and read-only inspection (WF-008 T7; plan §7.5, §8.10).

**`reconcile_attempt`** is explicit, authorized and mutating. For one attempt of a native run (open, waiting or
closed: the run is never reopened or changed) it:

0. asks the store for its READ-ONLY report (`forgerun.obligations.reconcile_attempt`, plan §19 A2): an attempt with no
   non-terminal obligation "requires no worker reconciliation" and nothing is sealed; this module is the ONLY sealer
   of an attempt that has managed-resource obligations (the store and `recover` only report);
1. checks the node binding, that the runtime is not retired (a host attempt, bound to `backends.host.HOST_IDENTITY`, has no runtime: none
   is opened, retired or continued, and it is settled from process identity alone), that a registered inspector exists, the verifier
   deadline D_v and the task's lease (an ACTIVE lease - `lifecycle.lease_active`: no expiry is active - is refused
   unless the caller took it over explicitly, `Env.take_over_active_lease`) - all BEFORE anything is sealed;
2. seals the attempt (`Fence.seal`: under `ops.lock`, the lease RE-READ inside the step, durable file, then the WF-007
   `attempt_seals` row; a crash between them is adopted by the next verifier, one seal id). An identified
   *controller* that still holds `ops.lock` after T_v is terminated (SIGTERM, identity-verified; never escalated,
   so a frozen controller stays alive and its tombstones stay retained) and the seal is tried again; an
   unidentified owner or another verifier is explicit uncertainty (`lock_owner_unidentified`, `verifier_busy`);
3. verifies the controller(s) of the attempt dead (or their boot session gone): the barrier's precondition;
4. settles in rounds through the registered inspector in `reconcile` mode (`obligations.observe`): the store maps
   findings to states under revalidation; a `present` adoption is committed first and its removal is the next
   round; it stops when a round changes nothing.

It never concludes `never_created` from a timeout, a disconnect or absence, and it never reassigns anything: the
WF-007 gates (G1-G5) decide that from the obligation states it leaves. One (role, attempt) per process (plan §5.2):
a process reconciles ONE attempt (`role_conflict` otherwise); batch work runs one verifier child per attempt.

**`inspect_attempt`** is read-only (M9): no store write, no lock, no seal, no tombstone, no Docker mutation (its
client has no fence hooks: a mutating request raises before any I/O). It reports what the daemon holds, the flags
`tombstone_lost` and `untracked:<id>`, and the barrier as the journal shows it.
"""
from __future__ import annotations

import dataclasses
import signal

from . import cancel as cancel_mod
from . import fence as fence_mod
from . import inspector as INS
from . import procid, quiesce
from .backends import host as host_backend
from .clock import Deadline, MonotonicClock, Timeouts
from .dockerapi import DockerClient
from .errors import WorkerError

@dataclasses.dataclass
class Env:
    """What a verifier process is wired to (production: T9/T13; tests: injected). `open_runtime(runtime_id)` returns
    the T6 `Runtime`; `node_digest` the node's CURRENT binding digest; `store_factory()` a NEW `Store` for the
    one write the inspector makes from its own thread (a tombstone obligation); `image(runtime)` the pinned local
    image tombstone containers are created from (default: the runtime's canary image)."""
    runs_root: str
    open_runtime: object
    node_digest: str
    store_factory: object = None
    clock: object = None
    timeouts: object = None
    sleeper: object = None
    roles: object = None
    owners: object = None
    allow_sticky: bool = False
    reader: object = None
    registry: object = None
    signal_ops: object = None
    fence_hooks: object = None
    hooks: object = None
    deadline_s: object = None
    image: object = None
    observe_timeout_s: object = None
    timer: object = None
    rounds: int = 6
    host_platform: object = None          # `sys.platform` as far as host process groups are concerned (tests model macOS on Linux)
    host_members: object = None           # `sid -> [pid]` session scan for host process groups (None: the platform's own)
    take_over_active_lease: bool = False


def _socket_of(runtime):
    ep = runtime.endpoint
    return ep[len("unix://"):]


def _client(env, runtime, clock, timeouts, **hooks):
    c = DockerClient(_socket_of(runtime), endpoint=runtime.endpoint_policy(), clock=clock, timeouts=timeouts, **hooks)
    c.negotiate()
    return c


def _is_host(binding):
    """A host attempt (plan §4: no runtime registration): bound to the host marker, not to a registered Docker runtime."""
    return binding["runtime_id"] == host_backend.HOST_IDENTITY.runtime_id


def _pre_checks(snap, env, clock, timeouts):
    """`(runtime, binding)`; the runtime is None for a host attempt, which has none to open, retire or continue."""
    binding = snap["binding"]
    if binding is None:
        raise WorkerError("unverifiable", "the attempt has obligations but no node binding", {"reason": "attempt_unbound"})
    if _is_host(binding):
        if env.node_digest != binding["node_binding_digest"]:
            raise WorkerError("wrong_node", "the attempt is bound to another node binding", {"bound": binding["node_binding_digest"]})
        return None, binding
    runtime = env.open_runtime(binding["runtime_id"])
    try:
        rec = runtime.record
        if rec["state"] == "retired":
            raise WorkerError("runtime_retired", "runtime %s is retired: its attempts are not reconciled from here (plan §7.7)"
                              % rec["runtime_id"], {"runtime": rec["runtime_id"]})
        if env.node_digest != binding["node_binding_digest"]:
            raise WorkerError("wrong_node", "the attempt is bound to another node binding", {"bound": binding["node_binding_digest"]})
        return runtime, binding
    except BaseException:
        runtime.close()
        raise


def reconcile_attempt(store, run_id, attempt_id, *, authorized_by, request_id, env, inspector):
    """The verifier (see the module docstring). Returns the report: per obligation its state, the last
    finding, the code and flags, and what remains uncertain."""
    from forgerun import obligations as OB
    from forgerun.errors import StoreError
    if not isinstance(authorized_by, str) or not authorized_by.strip():
        raise ValueError("authorized_by is the identity that authorized this reconciliation")
    if not isinstance(request_id, str) or not request_id:
        raise ValueError("request_id is required")
    # the store's own READ-ONLY report (plan §19 A2): does this attempt need the worker at all, and what is its lease?
    need = OB.reconcile_attempt(store, run_id, attempt_id, authorized_by=authorized_by, request_id=request_id)
    snap = OB.inspect_attempt(store, run_id, attempt_id)           # a native run and a known attempt, read-only
    clock = env.clock or MonotonicClock()
    timeouts = (env.timeouts or Timeouts()).validate()
    if not need["requires_worker_reconciliation"]:
        return _report(run_id, attempt_id, snap, None, None, None, 0, None, {})
    runtime, binding = _pre_checks(snap, env, clock, timeouts)
    try:
        if not INS.is_registered(inspector):
            raise StoreError("inspector_unregistered", "this process has no registered inspector: nothing was sealed "
                             "or observed")
        deadline = Deadline(clock, timeouts.d_v if env.deadline_s is None else env.deadline_s)
        deadline.check("reconcile_attempt")
        if need["lease"]["state"] == "active" and not env.take_over_active_lease:
            raise _lease_active(need["lease"])          # the cheap refusal; the seal step re-reads it under the lock
        store_seal = snap["seal"]
        if store_seal is not None:                         # sealed in the store: only a seal file that says the same is adopted
            have = quiesce.read_seal_file(env.runs_root, run_id, attempt_id, owners=env.owners, allow_sticky=env.allow_sticky)
            if have is None or have.get("seal_id") != store_seal["seal_id"]:
                raise WorkerError("attempt_sealed", "the attempt is sealed in the store (%s) without a matching seal file: it "
                                  "was sealed by a pass that did not hold the attempt's lock, and is not adopted"
                                  % store_seal["seal_id"], {"reason": "seal_not_adoptable", "store_seal": store_seal["seal_id"]})
        read_client = None if runtime is None else _client(env, runtime, clock, timeouts)
        fence = fence_mod.Fence(
            env.runs_root, run_id, attempt_id, clock=clock, timeouts=timeouts, roles=env.roles, reader=env.reader,
            registry=env.registry, sleeper=env.sleeper, hooks=env.fence_hooks, owners=env.owners,
            allow_sticky=env.allow_sticky, verifier_deadline=deadline,
            seal_recorder=fence_mod.store_seal_recorder(store),
            binding_reader=lambda: binding["node_binding_digest"], node_digest=env.node_digest,
            continuity=None if runtime is None else (lambda: runtime.require_continuity(read_client)))
        try:
            return _settle(store, snap, binding, env, runtime, fence, deadline, clock, timeouts, authorized_by,
                           request_id, inspector, _lease_guard(store, run_id, attempt_id, authorized_by, request_id,
                                                               env.take_over_active_lease))
        finally:
            fence.close()
    finally:
        if runtime is not None:
            runtime.close()


def _lease_active(lease):
    return WorkerError("capability_unavailable", "the task's lease is still in force (a lease without an expiry never lapses): "
                       "its controller keeps its authority; reconcile after the lease lapses, or take it over explicitly "
                       "(Env.take_over_active_lease)", {"reason": "lease_active", "lease": dict(lease)})


def _lease_guard(store, run_id, attempt_id, authorized_by, request_id, take_over):
    """The seal step's own read of the lease (plan §19 A3): `forgerun.lifecycle.lease_active` evaluated in a fresh store
    read, so a lease that became active after the caller's report is never sealed over. Runs under `ops.lock`."""
    from forgerun import obligations as OB

    def guard():
        lease = OB.reconcile_attempt(store, run_id, attempt_id, authorized_by=authorized_by,
                                     request_id=request_id + ":lease")["lease"]
        if lease["state"] == "active":
            if not take_over:
                raise _lease_active(lease)
            return "lease_override"
        return None
    return guard


def _seal(fence, env, deadline, timeouts, authorized_by, guard):
    try:
        return fence.seal(sealed_by=authorized_by, authorized_by=authorized_by, guard=guard)
    except WorkerError as e:
        if e.code != "timeout" or e.detail.get("role") != "controller":
            raise
    # an identified controller holds ops.lock and did not let go in T_v: terminate it (identity-verified), then once more
    res = fence.terminate_controller(signal.SIGTERM, wait=True, deadline=deadline.child(timeouts.t_op), ops=env.signal_ops)
    if not res.get("exited"):
        raise WorkerError("timeout", "the controller holds ops.lock and did not exit after SIGTERM: nothing was sealed",
                          {"reason": "controller_not_exited", "terminate": res})
    return fence.seal(sealed_by=authorized_by, authorized_by=authorized_by, guard=guard)


def verify_controller(fence, env, deadline, timeouts):
    """The barrier's precondition: every controller that issued a request of this attempt is verified dead (or its
    boot session is gone). An alive controller is terminated with SIGTERM only (never SIGKILL: a SIGSTOPped
    controller keeps its pending signal, stays alive, and its tombstones stay retained)."""
    entries = fence.read_journal()
    issuers = quiesce.controller_issuers(entries)
    CS = quiesce.ControllerStatus
    if issuers is None:
        return CS(None, False, "issuer_unparsable")
    try:
        states = [procid.check_identity(i, env.reader) for i in issuers]
    except WorkerError:
        return CS(None, False, "identity_unverifiable")
    desc = tuple("%s:%s" % (i.pid, i.start_time) for i in issuers)
    if issuers and all(st == "other_boot" for st in states):
        return CS(True, True, "boot:" + ",".join(sorted({i.boot_session for i in issuers})), desc)
    try:
        res = fence.terminate_controller(signal.SIGTERM, wait=True, deadline=deadline.child(timeouts.t_op), ops=env.signal_ops)
    except WorkerError as e:
        reason = e.detail.get("reason")
        if reason == "no_controller_record" and not issuers:
            return CS(True, False, "no_controller", desc)
        return CS(None, False, "unverified:%s" % (reason or e.code), desc)
    try:
        after = [procid.check_identity(i, env.reader) for i in issuers]
    except WorkerError:
        return CS(None, False, "identity_unverifiable", desc)
    if res.get("exited") and all(st != "match" for st in after):
        return CS(True, False, "exited:%s" % res.get("reason"), desc)
    return CS(False, False, "alive:%s" % res.get("reason"), desc)


def _tombstone_opener(env, authority):
    from forgerun import obligations as OB

    def opener(guarded, nonce):
        s = env.store_factory()
        try:
            r = OB.open(s, holder=None, token=None, attempt_id=guarded["attempt_id"], kind="tombstone", role=quiesce.ROLE_TOMBSTONE,
                        name=guarded["name"], nonce=nonce, runtime_id=guarded["runtime_id"], daemon_id=guarded["daemon_id"],
                        endpoint=guarded["endpoint"], guards=guarded["obligation_id"], authority=authority,
                        request_id="tombstone:" + guarded["obligation_id"])
        finally:
            s.close()
        row = dict(guarded)
        row.update(obligation_id=r["obligation_id"], kind="tombstone", role=quiesce.ROLE_TOMBSTONE, name=guarded["name"],
                   nonce=nonce, guards=guarded["obligation_id"], object_id=None, ever_held=0, state="open", barrier_ref=None,
                   revision=0, evidence=None)
        return row
    return opener


def _host_evidence(env, fence):
    """What the verifier may know of a host worker (plan §8.10 step 4): the attempt's durable tree record (leader identity and
    (pid, start time) pairs), the node's process reader, and the signalling syscalls it is wired with."""
    ledger = cancel_mod.CancelLedger(fence.path, owners=env.owners, allow_sticky=env.allow_sticky)
    return quiesce.HostEvidence(reader=env.reader, platform=env.host_platform, session_members=env.host_members, tree=ledger.tree,
                                signal_ops=env.signal_ops)


def _settle(store, snap, binding, env, runtime, fence, deadline, clock, timeouts, authorized_by, request_id, inspector,
            lease_guard):
    from forgerun import obligations as OB
    seal = _seal(fence, env, deadline, timeouts, authorized_by, lease_guard)
    cs = verify_controller(fence, env, deadline, timeouts)
    client = None if runtime is None else _client(env, runtime, clock, timeouts, **fence.hooks())
    authority = OB.Verifier(seal["seal_id"], authorized_by)
    image = None if runtime is None else (env.image(runtime) if env.image else runtime.record.get("canary_image"))
    ctx = INS.Context(runtime=runtime, client=client, journal=fence.read_journal, fence=fence, seal_id=seal["seal_id"],
                      image=image, tombstone_opener=_tombstone_opener(env, authority) if env.store_factory else None,
                      controller_status=lambda: cs, hooks=env.hooks, deadline=deadline, host=_host_evidence(env, fence))
    rounds, inspector_error = 0, None
    timeout_s = env.observe_timeout_s or max(1.0, min(deadline.remaining(), 3600.0))
    with inspector.bind(snap["attempt_id"], ctx):
        for i in range(env.rounds):
            rep = OB.observe(store, snap["attempt_id"], mode="reconcile", authority=authority,
                             request_id="%s:r%d" % (request_id, i), timeout_s=timeout_s, timer=env.timer)
            rounds += 1
            if rep.get("inspector"):
                inspector_error = rep["inspector"]
                break
            # something changed (applied) or the world moved under an observation (rejected as stale): look again
            if not any(o.get("outcome") in ("applied", "rejected") for o in rep["obligations"]):
                break
    after = OB.inspect_attempt(store, snap["run_id"], snap["attempt_id"])
    return _report(snap["run_id"], snap["attempt_id"], after, seal["seal_id"], cs, authorized_by, rounds, inspector_error,
                   ctx.results)


def _report(run_id, attempt_id, snap, seal_id, cs, authorized_by, rounds, inspector_error, results):
    out, blocking = [], []
    for r in snap["obligations"]:
        s = results.get(r["obligation_id"])
        entry = {"obligation_id": r["obligation_id"], "kind": r["kind"], "name": r["name"], "state": r["state"],
                 "revision": r["revision"], "object_id": r["object_id"], "barrier_ref": r["barrier_ref"],
                 "finding": None if s is None or s.finding is None else list(s.finding),
                 "code": None if s is None else s.code, "flags": [] if s is None else list(s.flags)}
        if r["state"] in ("open", "held", "unknown") and r["kind"] != "tombstone":
            blocking.append(r["obligation_id"])
            entry["remaining"] = (s.code or s.reason) if s is not None and (s.code or s.reason) else "no_observation"
        elif r["state"] == "quarantined":
            entry["remaining"] = "awaiting_barrier"
        elif r["kind"] == "tombstone" and r["state"] in ("open", "held", "unknown"):
            entry["remaining"] = "retained_until_barrier"
        out.append(entry)
    return {"run_id": run_id, "attempt_id": attempt_id, "seal_id": seal_id, "authorized_by": authorized_by,
            "controller": None if cs is None else {"dead": cs.dead, "boot_changed": cs.boot_changed, "detail": cs.detail},
            "rounds": rounds, "inspector": inspector_error, "obligations": out, "blocking": blocking,
            "complete": not blocking}


def inspect_attempt(store, run_id, attempt_id, *, env):
    """Read-only inspection (plan §7.5, M9). Never writes the store, takes no lock, writes no seal or journal line,
    creates no tombstone and sends no mutating request (the client carries no fence hooks)."""
    from forgerun import obligations as OB
    snap = OB.inspect_attempt(store, run_id, attempt_id)
    clock = env.clock or MonotonicClock()
    timeouts = (env.timeouts or Timeouts()).validate()
    binding = snap["binding"]
    if binding is None or not [r for r in snap["obligations"]]:
        return {"run_id": run_id, "attempt_id": attempt_id, "sealed": snap["seal"] is not None, "obligations": [],
                "barrier": None, "continuity": None}
    runtime = None if _is_host(binding) else env.open_runtime(binding["runtime_id"])
    try:
        client = None if runtime is None else _client(env, runtime, clock, timeouts)
        entries_fn = lambda: quiesce.read_attempt_journal(env.runs_root, run_id, attempt_id, owners=env.owners,  # noqa: E731
                                                           allow_sticky=env.allow_sticky)
        q = quiesce.Quiescer(runtime, client, fence=None, journal=entries_fn,
                             seal_id=(snap["seal"] or {}).get("seal_id"),
                             controller_status=lambda: quiesce.identity_status(entries_fn(), env.reader))
        try:
            cont = None if runtime is None else runtime.check_continuity(client)
            continuity = None if cont is None else {"state": cont.state, "reasons": list(cont.reasons)}
        except WorkerError as e:
            continuity = {"state": "unknown", "reasons": [e.code]}
        res = q.inspect(snap)
        res.update(run_id=run_id, attempt_id=attempt_id, sealed=snap["seal"] is not None, continuity=continuity)
        return res
    finally:
        if runtime is not None:
            runtime.close()
