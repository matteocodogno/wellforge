# 20261204 — Retryable Means the Same Call May Succeed After a State Transition; Adapters Never Retry; Session Cancel Is Not Task Cancel

**Date:** 2026-12-04  
**Status:** Accepted (WF-005 plan approved 2026-12-04; SI-3 settled the definition of `retryable` on the same day)  
**Deciders:** WellForge maintainers (WF-005 owner; SI-3 settled by the maintainer on 2026-12-04)  
**Project:** wellforge (`adapters/runtime/wellforge_harness/errors.py`, `interface.py`; the future scheduler, not yet built)

---

## Context

`ErrorInfo.retryable` is set on every structured error the runtime raises, and a future scheduler will read it. Its natural reading, "safe to retry", invites callers to retry at once and as often as they like. A runtime adapter that retried on its own would hide failures and could spend money on a paid harness session twice. The same word "cancel" also applies to two different objects: a runtime execution that already exists, and a queued task that has no session yet. The spec requires that a runtime's `cancel()` never be used to cancel work that has not started, and that retry policy is owned by a component that does not yet exist.

## Decision

We define `retryable` as: the same call may succeed after a relevant state transition, of the execution, of the harness, or of time. It does not mean "retry immediately" or "retry indefinitely". No adapter retries on its own, and a retryable error ends the call or the stream, and the caller decides. The runtime's `cancel(execution_id)` acts only on an execution that exists, is idempotent (it returns `CancelOutcome`, never an error, for a repeat or a terminal execution), and never rewrites a terminal state. Cancelling queued work before any session exists is task cancellation, which a future scheduler performs without calling the runtime; retry policy belongs to that scheduler too.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a flag that names a remedy is read as an instruction. `retryable: true` becomes "retry now, and keep retrying", and whichever layer reads it first applies that reading. A transient condition is then hidden inside a loop, and the loop spends again each time. Separately, one verb with two objects gets routed to whichever layer handles that verb. A stop request for queued work reaches the runtime, which does not own a queue, or a stop request for a running session is applied by a layer that never started it.

This shape is symmetric. **Two layers reading one flag** is the fault in its plainest form: an adapter that retries and a scheduler that retries double the spend. **The producer and the consumer of the flag** must each keep their own job: the adapter says whether a retry could succeed, and the caller decides whether to make one. In the **cancel direction**, a request to stop (inbound) and an action that stops a process (outbound) are separate operations on separate objects, and a stop request that rewrites a record that has already ended is the write-side version of the same confusion. Recognise it by looking at any error field whose name suggests an action, and at any stop verb that could apply to more than one kind of object. A retry loop with no counter owned by the caller is the same shape.

## Options considered

### Option A — `retryable` as "may succeed after a state transition"; adapters never retry; runtime cancel acts only on an existing execution, idempotently (chosen)

**Pros:**
- A caller reading `retryable: true` is told a condition must change first, not that it should try again now.
- Retry spend is decided by the component that owns the budget.
- A repeated or late cancel is a normal outcome, not an error.

**Cons:**
- The runtime alone cannot retry anything. Until the scheduler exists, a caller that wants retries must write its own policy.
- `retryable` says nothing about how long to wait, so a caller that needs a delay must choose one.

### Option B — `retryable` as "safe to retry immediately" (rejected)

**Pros:** the simplest reading for a caller.

**Cons:** invites immediate retries of conditions that will not change in the next second, such as a rate window or a harness that is not installed.

**Rejected** because it describes an action the flag cannot justify.

### Option C — Retry loops inside adapters (rejected)

**Pros:** transient failures are absorbed without caller code.

**Cons:** the loop hides failures from the caller and can double-spend a paid session.

**Rejected** because the caller, not the adapter, must see each failure and decide.

### Option D — One cancel API for tasks and sessions (rejected)

**Pros:** a single verb for every stop request.

**Cons:** either a session must exist before a queued task can be cancelled, or the runtime must own a queue. Both put the wrong owner on the work.

**Rejected** because the runtime is defined to act only on executions.

## Consequences

**Positive:**
- A caller reading the error learns that a relevant state must change before a retry can succeed.
- Repeated cancellation is harmless, and a cancel after a natural end cannot relabel the result.

**Negative / trade-offs:**
- Until the scheduler is built, retry policy is a caller's responsibility, and there is no shared default.
- Two cancel concepts exist and must be named separately in every document that mentions one of them.

**Risks:**
- **A caller treats `retryable: true` as "retry now".** Mitigation: `CONTRACT.md` states the definition, and the runtime test that checks `retryable` against `RETRYABLE_DEFAULT` fails when a value disagrees with it. The `invalid_state` case is retryable only where a transition of that execution or session can make the call valid.
- **The scheduler is built with a cancel that reaches into the runtime.** Mitigation: the WF-005 plan's Boundaries table assigns queued-task cancellation to the scheduler, and it never calls `cancel()`.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
