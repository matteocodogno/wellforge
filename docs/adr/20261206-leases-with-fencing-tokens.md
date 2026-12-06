# 20261206 — Leases Are Renewable and Fenced; Expiry Asks Reconciliation, Never Grants a New Attempt

**Date:** 2026-12-06  
**Status:** Accepted (WF-007 spec, plan and this ADR approved by the maintainer 2026-12-06)  
**Deciders:** WellForge maintainers (WF-007 owner; the maintainer approved the spec and its open questions on 2026-12-06)  
**Project:** wellforge (`wellforge-plugin/scripts/forgerun/` store and `recovery.py`, not yet built; WF-009 is the first consumer)

---

## Context

Today nothing in WellForge records that a task is owned. A crashed session and a live one look identical, and two processes can both believe they hold the same work (`specs/20261206-durable-run-state/spec.md:25-28`). WF-007 must let a scheduler (WF-009) hand a task to one worker at a time, and must let a restarted or competing process tell an abandoned claim from a live one without guessing. The spec fixes the default lease at 15 minutes, a heartbeat of one third of the duration, and the runner, not the store, as the owner of heartbeat timing (`spec.md:160-164`, `spec.md:387-388`). Lease expiry is a persisted UTC timestamp compared across process restarts on one host (`spec.md:174-176`).

## Decision

We will grant each task a renewable lease (holder, UTC acquisition and expiry, default 15 minutes, configurable per claim) with a per-task fencing token that strictly increases with every claim. Every holder mutation, renewal included, must present holder, token and an unexpired lease, all checked in the same transaction as the mutation. An expired lease is never renewed, not even by its previous holder; the task moves to `recovery_required` with reason `lease_expired`, and only reconciliation can make it `ready` (`spec.md:169-170`; `plan.md:263-264`, `plan.md:343-347`). The store schedules no heartbeat; the runner does.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** an authority granted at one moment is honoured after the evidence that it is still valid has lapsed. The right to act is not re-established when the act happens, so an old grant, or one already superseded by someone else, is treated as current. Two versions are the same error: extending a grant that nobody can still vouch for (renewal after expiry, by the very party whose grant lapsed), and reading "this record is old" as "this work is free to take" (expiry as permission to start again). Both look reasonable, because the earlier owner seems gone; but a timestamp cannot show whether the work it timed out is still running.

The symmetric cases are the ones that get missed. **Renew and claim are both writes that grant authority**, and each needs the same currency check as a completion. **Read and act:** a listing or status query that shows an expired lease is evidence for recovery, not a licence for a new claim. **Inside and outside the store:** a current-token check guards what goes through the store, and nothing at all guards what a stale worker still does on its own: a file write, a commit, an outbound call. **Signal and decision:** any "timed out, so take it over" path is this shape, whether it lives in a queue, a lock, a cache or a heartbeat monitor. Recognise it wherever a field named `expires_at`, `lease`, `heartbeat`, `owner` or `locked_by` is read by code that then starts, retries or overwrites work; and wherever a mutation checks who is calling but not whether that caller's grant is still current.

## Options considered

### Option A — Renewable leases with per-task fencing tokens; expiry triggers recovery, not reassignment (chosen)

Claim issues `token = last issued token + 1` for the task; holder, token and expiry are validated in the same transaction as every mutation; expiry sends the task to `recovery_required(lease_expired)`; only `recover` can make it `ready`, and only `claim` can start an attempt from `ready` (`plan.md:222-229`).

**Pros:**
- A worker that was slow, not dead, cannot overwrite the state of the one that replaced it; its next write is refused with `stale_lease` or `lease_expired` (`spec.md:165-173`, AC-10.6).
- The decision to resume work rests on evidence (a session probe, a verified effect), not on a clock.
- Renewal after expiry cannot quietly revive a grant, so the failure appears as an explicit `lease_expired` (AC-10.11).

**Cons:**
- After a crash or a stall, progress waits for a recovery pass; a task whose evidence is missing becomes `needs_human`, and a person must resolve it (`spec.md:218-219`, AC-6.6).
- Every mutation pays a token and expiry comparison, and every claim pays a counter update inside the transaction.

### Option B — Expiry triggers immediate reassignment (rejected)

**Pros:**
- Work continues without a recovery pass or human involvement.
- The simplest model: the lease is the only state a scheduler reads.

**Cons:**
- The original worker may still be alive and still writing, so two owners act on one task.
- The failure becomes invisible: a reassignment looks like normal progress.

**Rejected** because the original worker may be alive (`spec.md:344`, decision D5). Reassignment would also make the new attempt a scheduling decision that WF-007 deliberately leaves to WF-009 (`spec.md:376`).

### Option C — Leases without fencing tokens (rejected)

Holder identity checked when the lease is granted or renewed, with no counter that a later writer must present.

**Pros:**
- No per-task counter and no ordering to maintain.

**Cons:**
- A holder whose lease expired while it was paused can still write after a successor has claimed the task, and nothing distinguishes the two writers. The stale write overwrites the successor's state.

**Rejected** because the holder check is evaluated against identity, not against the currency of the grant. A stale writer is exactly the case this decision exists to refuse (AC-4.4, AC-10.6).

### Option D — The store schedules heartbeats (rejected)

**Pros:**
- One component owns both liveness and state.

**Cons:**
- The store has no process, thread or timer to run it. Adding one would require a daemon, which AC-2.1 excludes, and would make the library host the scheduler's job.

**Rejected** because the store schedules nothing: the runner owns heartbeat timing and calls `renew` (`spec.md:163-164`, AC-4.1, AC-2.1).

## Consequences

**Positive:**
- A stale holder cannot change store state after its lease has lapsed or been superseded. Every refusal is a distinct, named error.
- Expiry always produces a visible `recovery_required` with a reason, never a silent handover.

**Negative / trade-offs:**
- A worker that stalls longer than the lease must be recovered before its task can move on, which adds latency after a stall.
- Two recovery outcomes (`abandoned` on evidence, `lost` when the session cannot be observed or resumed) must be kept distinct and recorded with a reason (`plan.md:231-240`).
- The clock is a dependency: lease tests inject a `FakeClock` and never sleep (AC-4.5, AC-10.12).

**Risks:**
- **Clock step.** Wall-clock UTC on one host means a backward step extends leases and a forward step expires them early. Mitigation: stated as a limitation (AC-4.5); no distributed clock coordination is added; the plan records clock steps as a documented risk (`plan.md:429`).
- **Heartbeat too slow.** A runner that renews late is treated as dead and its task is sent to recovery. Mitigation: with the default duration and a heartbeat every one-third of it, a single missed heartbeat is survivable with a full interval to spare; two consecutive misses let the lease expire. A missed lease costs a recovery pass, not correctness.
- **Fencing read as file protection.** A reader may assume a token stops a stale worker from writing files or committing. Mitigation: fencing protects store operations only; stronger worker isolation is WF-008 (AC-4.6, `spec.md:354-355`). A worker's external effects are recorded as intents before they happen, and their outcome is settled by a verifier (AC-5.3, AC-6.3), not by the token.
- **A stale worker keeps performing external effects after expiry.** The store cannot stop it. Mitigation: the intent is recorded before the effect, and recovery sends an unverifiable intent to `needs_human` (`effect_outcome_unknown`).

## Amended 2026-12-06 (implementation)

What the built store (`store.py`, `recovery.py`; tests `forgerun-leases.test.py`, `forgerun-recovery.test.py`) does where the plan was narrower or silent. The decision (renewable, fenced, expiry asks reconciliation) is unchanged.

- **Holder is required on every holder mutation.** `renew`, `bind_execution`, `complete`, `record_effect_intent` and `confirm_effect` each take holder, token and the lease, checked together in the mutation's own transaction. The plan's first signatures had dropped `holder` from all but `renew`; AC-4.2 says all three are checked, so `holder` was added (plan amendment, T3).
- **Expiry detection is committed while the mutation is refused.** A holder mutation that finds its lease expired (`now >= lease_expires_at`: the instant itself is expired) is not applied and the lease is not extended, but the move to `recovery_required(lease_expired)` is committed, with a journal event, before `lease_expired` is raised. Otherwise the next reader would still see a live lease. A non-holder never records an expiry (it has no authority to write), and a repeat by the same holder and token raises `lease_expired` again with no write. Once the task is `ready`, `needs_human` or terminal, the old holder gets `stale_lease`. `claim` of a task that is still `claimed` or `running` is `invalid_transition` (`detail.lease_expired` says whether it has lapsed), never a takeover.
- **Recovery resolves only on observations.** `recover` asks a caller-supplied session probe about each unresolved attempt. Only `active`, `ended` and `not_found` are observations (`ended` resolves the attempt as `abandoned` with evidence, `not_found` as `lost`; `active` leaves the task in `recovery_required(execution_unresolved)` and it is asked again on the next pass). `unknown`, `unsupported` and `inconclusive` are not observations and resolve nothing. An exception, a timeout (default 30 s, bounded) or an answer outside the vocabulary is `inconclusive`. An attempt that never bound an execution has nothing to ask about: `needs_human(execution_status_unknown)`. An ingested `session_ended` counts as the `ended` observation without calling the probe. Recovery never writes a task `ready` from a clock, and a `not_done` effect verdict is recorded only once the attempt is resolved, because a session that may still be running could still perform the effect.
- **Recovery writes are compare-and-set.** Each decision is applied only if the task still matches the state recovery read; otherwise the outcome is `raced`, nothing is written for that task, and the next pass re-reads it. All probes finish before any record is written, so no write transaction waits on a probe.
- **`resolve` is the human exit from `needs_human` and from `recovery_required`.** A person's decision moves a task to `failed` or `cancelled`, or to `ready` only when its attempt is resolved (an open one is closed `lost(execution_unobservable)` with the person as evidence) and every unresolved effect is decided explicitly (`done` or `not_done`); a run goes to `closed`, or back to `open` after its stored plan is re-verified. The plan had only `needs_human`; an unusable stored plan or a session that never ends would otherwise leave no exit but waiting (plan amendment, T5).
- **Known limit (QE O1, for WF-009).** `resolve --decision failed` on a task whose effect is `unknown` leaves that effect unresolved; a later `recover` lists it under `scanned.intended_effects` with no candidate task. It is visible, never hidden; only `ready` requires every effect decided (AC-6.4).
- **Plan switch requests are never honoured.** `recover(requested_plans={run_id: plan_sha256})` with a hash that differs from the run's stored plan is reported as `plan_mismatch`; the stored plan stays the plan. A missing, corrupted or unsupported stored plan rests the run and its expired tasks at `recovery_required(plan_*)`, not `needs_human`.
- **Fencing scope is unchanged:** store operations only (AC-4.6). Stronger worker isolation is WF-008; policy enforcement is WF-010. `forge-run.py recover` runs with no probe and no verifier, so what needs one is reported as unverifiable and, when applied, goes to `needs_human`.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
