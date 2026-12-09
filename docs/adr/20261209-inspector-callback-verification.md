# 20261209 - Obligation State Changes Only Through a Registered In-Process Inspector, Revalidated at Commit

**Date:** 2026-12-09  
**Status:** Accepted (implemented 2026-12-09 for WF-008; real-runtime CI verification of T14 is pending and is not claimed here)  
**Deciders:** WellForge maintainer (WF-008 owner; plan `specs/20261207-workspace-isolation/plan.md`, approved 2026-12-07, amended 2026-12-08 and 2026-12-09)  
**Project:** wellforge (`wellforge-plugin/scripts/forgerun/obligations.py`, `forgeworker/inspector.py`)

---

## Context

An obligation moves to `released` or `never_created` only when someone has looked at the daemon. A first design let the caller pass the result of its inspection (`verify(..., inspection result)`). That is forgeable data: any caller, or any bug, can state a result.

## Decision

There is **no API that accepts a caller-supplied outcome**. `forgerun.obligations.observe(store, attempt_id, *, mode, authority, request_id)` takes a snapshot, hands it to the one **registered inspector** (`register_inspector`, once per process, later calls refused) outside every SQLite transaction, and commits what the returned findings justify. The inspector is part of the trusted computing base (`forgeworker/inspector.py`).

- **Modes.** `confirm` (the controller, read-only Docker calls: `open`/`unknown` to created, `held` to present or removed) and `reconcile` (the verifier, which may seal, settle and remove). A controller never reports a settling finding.
- **Findings** are a closed set (`created`, `present`, `removed`, `never_sent`, `tombstone_established`, `tombstone_unused`, `contained`, `absent_after_barrier`, `inconclusive`); the inspector never names a state. The **store** maps a finding to a target state through the transition table and the trigger re-validates it.
- **Commit revalidation.** In one write transaction the rows are re-read and the observation is rejected as `observation_stale` (journaled `obligation.rejected`, no state change) if the revision, node binding, daemon id, endpoint or runtime differ, the controller's holder check fails or the attempt is sealed, the verifier's seal id differs from the `attempt_seals` row, a reported object id is not a recorded one, or the runtime is retired. No registered inspector is `inspector_unregistered` and nothing changes.
- **Authority.** The controller proves itself by holder and token, the verifier by the seal id; the inspector's error messages are redacted (class and at most 200 characters).
- **The sealing protocol is separate** (plan 19 A2): the store reports `requires_worker_reconciliation` and the worker's `reconcile_attempt` is the only sealer for attempts with obligations.

## Failure shape

A component that performs or observes an effect also supplies the evidence that releases the next step. Whoever writes the evidence decides the outcome; a check keyed on it is decorative. Recognise it wherever a result parameter, a flag or a free-text reason is accepted as the reason a resource is "gone".

## Options considered

### Option A - Registered inspector, store-owned mapping, commit revalidation (chosen)

The only write path takes no outcome from outside the trusted process; staleness is rejected where the rows are read again.

### Option B - Caller-supplied outcomes (rejected)

**Rejected.** `verify(..., result)` took forgeable data (DR3 F4): a caller could release an obligation for a container that still ran. Human decisions may authorize reconciliation or cleanup but never fabricate evidence of removal.

## Consequences

**Positive:** no data a caller types can release an obligation; stale or replayed observations are rejected.

**Negative:** the inspector must be registered in every process that settles; tests register a fake only through the same API inside the test process.

**Limitations:** the inspector shares the control plane's trust; a compromised control-plane identity can forge everything (M2).

## History

- **2026-12-09.** Written from plan.md section 7.4, 8.6, 19 A2, C3 and the final code (T15). The store never accepts a caller's description of an outcome.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
