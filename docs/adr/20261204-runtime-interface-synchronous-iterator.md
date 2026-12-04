# 20261204 — The 0.x Runtime Interface Is Synchronous: Id-Based Methods and a Single-Consumer Event Iterator

**Date:** 2026-12-04  
**Status:** Accepted (WF-005 plan approved 2026-12-04; lifecycle settled as SI-3 on the same day)  
**Deciders:** WellForge maintainers (WF-005 owner; SI-3 settled by the maintainer on 2026-12-04)  
**Project:** wellforge (`adapters/runtime/wellforge_harness/interface.py`, `adapters/contract/CONTRACT.md`)

---

## Context

The runtime interface is the seven-method surface that a runtime adapter implements: `declaration`, `start`, `events`, `cancel`, `resume`, `usage` and `result`. A runtime adapter for a real harness launches a process, reads its stream, and may need to stop it. The interface must say exactly when each call is valid, so that a test can assert it deterministically. A `start()` that returns before the session exists would make every later call depend on a state the API does not describe, and a failure before session creation would have to be reported as a lifecycle state rather than an error. The WF-005 plan's settled issue SI-3 requires the lifecycle to be strict and fully specified.

## Decision

We will make the 0.x runtime interface synchronous and id-based. `start()` and `resume()` return an `Execution` in state `running` only after the adapter has observed session creation, and a failure before that point raises a structured `AdapterError`, after which no execution survives. `events(execution_id)` is a single-consumer iterator, and `cancel(execution_id)` takes effect between iterations. The transition table (`pending → running → terminal`), the operations per state and the cancellation semantics are stated in `CONTRACT.md` and pinned by deterministic tests.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** an operation returns a handle before the state the handle names exists, and the rest of the API is written as though that state were already there. The caller then acts on a handle whose validity depends on something the API does not say. It cancels a thing that has not started, reads a result before the stream has finished, or resumes a session that is still running. The error arrives at a later call than the one that caused it, and it is often reported as a different failure.

This shape is symmetric. On the **create and tear-down paths**, `start` and `resume` must obey the same rules, and `cancel` must be valid or explicitly invalid in every state, not only the states the author had in mind. On the **producer and consumer sides**, a result read before the producer has drained its events is the write-side version of the same gap. On the **concurrency boundary**, an API that is single-threaded by design must not be called from another thread as if it were thread-safe; a caller that assumes concurrency where the interface offers none is the inbound version. Recognise it by finding any call that returns an id, and asking whether the next call's validity depends on a state that the return value does not guarantee. If it does, and that state is not in a table, the interface has this shape.

## Options considered

### Option A — Synchronous, id-based methods; `start()` returns after session creation; single-consumer event iterator; cancel between iterations (chosen)

**Pros:**
- Every operation has a deterministic outcome per state, and the fake can drive it on a virtual clock with an `on_pending` hook, without threads.
- Pre-session failures are raised errors, so a caller never holds a handle to something that did not start.

**Cons:**
- Cancellation from another thread is not part of 0.x. A subprocess-based adapter must signal and then read to end-of-file.
- A harness whose init event arrives late makes `start()` block until `timeout_s`, which raises `timeout`.

### Option B — asyncio (rejected)

**Pros:** natural for streaming and for concurrent cancellation.

**Cons:** forces every adapter to be asynchronous, which is heavier than 0.1 needs.

**Rejected** because 0.x does not need concurrency, and the cost would fall on every implementer.

### Option C — Callbacks or observer APIs (rejected)

**Pros:** events are pushed to the caller as they arrive.

**Cons:** ordering is harder to assert, and a test cannot easily check "no events after the terminal".

**Rejected** because the contract's guarantees are about ordering.

### Option D — `start()` returns at launch, with a `pending → terminal` edge (rejected)

**Pros:** `start()` returns quickly, and the caller can observe the failure through the state.

**Cons:** pre-session failures become a lifecycle state instead of a raised error, so a caller must poll to learn that nothing started.

**Rejected** because it turns a failure to start into a state every caller must handle.

## Consequences

**Positive:**
- Lifecycle, cancellation and resume behaviour can be asserted cell by cell, with no timing-dependent tests.
- A caller always holds a handle to a session that exists.

**Negative / trade-offs:**
- A caller that wants to stop a session from another thread must add its own coordination around the adapter.
- A harness with a slow or absent initial event needs `timeout_s` to be set, or `start()` waits without bound.

**Risks:**
- **The synchronous iterator does not fit a real harness.** It is 0.x, and it is an ADR candidate for revision. `CONTRACT.md` records the mapping notes that are unverified, and `claude -p --output-format stream-json` must be checked for an init event before the start contract is relied on.
- **`start()` blocks on a harness that never emits an init event.** Mitigation: `timeout_s` bounds session creation, and the timeout raises `timeout`, which is retryable.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
