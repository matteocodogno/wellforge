# 20261207 — External Operations Are Fenced by the Attempt's Lock and Seal, Not by a Token Checked Beforehand

**Date:** 2026-12-07  
**Status:** Proposed (WF-008 plan revision 2 in review)  
**Deciders:** WellForge maintainers (WF-008 owner; plan revision 2 awaits maintainer review and the independent re-review of F1–F5 that it requests)  
**Project:** wellforge (`specs/20261207-workspace-isolation/`, WF-008 worker library over the WF-007 store in `wellforge-plugin/scripts/forgerun/`; not yet built)

---

## Context

WF-007 fences only store operations: every holder mutation checks holder, token and an unexpired lease inside its own transaction (`wellforge-plugin/scripts/forgerun/store.py:675-718`, `_holder_check`). WF-008 creates Docker objects for a run (containers, volumes, networks, helper containers), and a stale controller can still issue those calls after its lease has lapsed. A paused controller can `create` and `start` after recovery has declared the create `not_done`, which yields two workers for one task (`specs/20261207-workspace-isolation/design-review.md` F3); WF-007 has no notion of a held resource, so a confirmed create never blocks reassignment (F4). Invariants I6, I8 and I10 require that no resource is reassigned while a previous controller may still act, and that an uncertain outcome is never read as termination or success (`specs/20261207-workspace-isolation/spec.md:165-175`). The decision is scoped to one host under one service identity; a daemon restart or a changed daemon must not be read as verified termination (plan revision 2, R3, AC-7.6).

## Decision

We will perform every external operation on run resources under a per-attempt operation lock (`flock` on `ops.lock`), after checking, under that same lock, for an owner-only `seal` file. Each operation is bracketed by fsynced lines in an append-only `ops.journal`. Recovery takes the same lock and writes the seal before it reconciles anything, so once the seal exists no controller of that attempt can perform a further external operation. No SQLite transaction is held during a Docker call, and a resource effect is confirmed in WF-007 only after its verified removal.

Concretely, every external operation is, in order:

1. a WF-007 effect intent (`record_effect_intent`, a short transaction in which holder, token and lease are checked);
2. acquisition of `ops.lock` with a bounded timeout (timeout: nothing is performed, and the intent stays `intended`);
3. under the lock, a refusal if `seal` exists;
4. under the lock, a read-only check of the WF-007 lease (no write, no expiry commit): holder and token must match, and the remaining lease must be at least the operation's bounded timeout, so that the later WF-007 confirmation has a live lease to be written under;
5. an fsynced `started` line (operation, resource, nonce, recorded daemon ID and endpoint);
6. the Docker call, with an explicit `-H unix://<endpoint>` and a bounded timeout, after the daemon ID has been verified against the recorded one;
7. an fsynced outcome line: `ok` with the returned id, `failed` (a definitive error, nothing created), or `unknown` (timeout, lost reply, crash ambiguity);
8. release of `ops.lock`;
9. the WF-007 write that follows the outcome: `not_done` on a `failed` create (the journal line is the evidence); no write on `ok` (the effect stays `intended` for the lifetime of the object, AC-2.6); no write on `unknown` (recovery decides). Removal is an operation of the same shape, and its effect is confirmed `done` only after absence has been verified by recorded id and endpoint, under the lock.

**Held-resource semantics.** A resource effect means "this object exists until verified removed". While it is `intended`, WF-007's `claim` gate refuses a new attempt for the task (`store.py:765-776`, `effect_unresolved`) and `complete` refuses to finish it (`store.py:923-933`). WF-007's contract is unchanged; the held resource is expressed with the effects it already has.

**Recovery's verifier** (the caller-supplied `verifier` of `wellforge-plugin/scripts/forgerun/recovery.py:19-20`, implemented by WF-008 and invoked only after WF-007 `recover` has found the lease expired):

1. acquires `ops.lock` with a timeout; a timeout answers `unknown`, so the task goes to `needs_human`;
2. writes `seal` (fsynced, with the reason and the recovery request id); from this point no controller can perform an operation for this attempt, because every operation checks the seal under the same lock;
3. reads `ops.journal` and reconciles every journaled or intended resource against the **recorded daemon ID and endpoint** (a mismatch, or a daemon that does not answer, is `unknown`), first by recorded id, then by nonce label, where exactly one object carrying that nonce, the run and the attempt, created after the intent, is adopted; zero objects with a `started` line and no outcome is `unknown`, and `not_done` is given only when the recorded daemon answers with its recorded ID and the journal proves the request was never written (a `sent` line is journaled immediately before the socket write; its absence proves non-delivery);
4. removes what exists (`rm -fv` by recorded id) and verifies absence by inspection under the recorded daemon ID;
5. answers `done` or `not_done` only when every resource is verified removed or proven never created, and `unknown` otherwise.

WF-007's `recover` then writes `ready` only if every effect of every attempt is decided (`recovery.py:375`). Reassignment therefore happens only after the seal and full verification.

**Pauses and crashes.** A controller paused while holding the lock blocks recovery until the lock timeout, and recovery then answers `unknown` and the task goes to `needs_human`. A controller that dies releases the lock with the process (`flock` is released by the kernel), leaving a `started` line with no outcome, which is `unknown` until reconciled. A controller that resumes after the seal is refused by the seal check and any identifier it still holds is reported, never used.

**Restarts** are detected from container state (`State.StartedAt` later than the recorded start, `Exited (255)`), not from a restart policy. Containers are created without one. A container found exited after a runtime restart is verified terminated; a daemon that is unavailable, or whose ID has changed, yields `unknown`.

**Scope.** Every controller of an attempt runs on one host under the service identity, because the lock is a local file. The runs root is service-owned, owner-only and outside `.git` (plan F7). Multi-host control is unsupported; it is not approximated.

### Why a token check immediately before the Docker call is not enough

Take a controller that checks the WF-007 token and lease at 10:00:00 and has 2 minutes of lease left. The check passes, and the controller then stops: a debugger pause, a suspended VM, a laptop lid closed, a long garbage collection. At 10:02:00 the lease expires. WF-007 `recover` moves the task to `recovery_required`; the verifier finds no object with the nonce and answers `not_done`; the task becomes `ready`; WF-009 claims attempt 2 with a higher token. At 10:20:00 the first controller wakes and sends `create`. Its check happened at 10:00:00 and the store never sees the call, so the store cannot refuse it. Re-checking the token at 10:20:00 just before the send does not close the gap, because the pause can fall between the check and the send: a time-of-check/time-of-use gap whose length is set by the scheduler, not by the code.

What closes it is ordering, not a fresher check. The controller's operation and recovery's decision are placed under one lock, and the seal is the state recovery writes under that lock. The controller tests the seal under the same lock, immediately before the call, and holds the lock until the outcome is journaled. The call therefore happens either before the seal, in which case its `started` line is journaled and recovery sees it under the lock and reconciles it (and the operation is never presented as absent), or after the seal, in which case it is refused. No interleaving puts the call after the seal, because the call is made while the lock on which the seal depends is held. The lease check is then only a liveness aid (refuse early when the lease is already gone) and is not what prevents the duplicate.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a permission is checked at one moment and exercised at a later one, and the fact that made the check true (the lease, the owner's identity, the object's absence) has ended in between, with nothing that orders the act after the end. The check looks current because it was current when it ran. Two variants recur: the check is separated from the act by a pause of unbounded length, and an observation that something is absent ("not found", "no such name") is taken as proof that it will stay absent while the observer still holds the power to create it.

The symmetric cases are the ones that get missed. **Check and act on the same side:** a lease or token check before a create is the same gap as a `not_done` written while a paused holder still holds the create. **Create and remove:** a cleanup that lists the objects and then deletes them races a controller that creates after the list; both must sit under the same exclusion. **Inbound and outbound:** a reply that arrives after the caller has declared the call failed (a client-side timeout that later materialises an object, F3) is the same error as the call itself, seen from the other end. **Read and act:** a label, a name or a single match in a listing is evidence about an object, not proof of who created it; adopting or removing on that basis is an ownership decision and needs the recorded identity. **Store and daemon:** WF-007 can be right that a lease is valid while the daemon it is acting on is a different one (a re-pointed socket, a restarted VM that changed its ID); an authority verified against one system and exercised against another is the same error with two systems.

Recognise it wherever code runs "check some fact about ownership or validity, then make a call to an external system" and the call is not inside the exclusion that ends the validity; wherever "not found" or "absent" is read as permission to create, adopt or report success; wherever a list is taken and then acted on; and wherever a reconciliation or cancellation path reads the lease without reading the seal.

## Options considered

### Option A — Per-attempt operation lock and seal; journal around each Docker call; no SQLite transaction across a call (chosen)

The lock orders controller operations and recovery's decision, the seal is the state recovery writes under the lock, and the journal lets recovery reconcile what a paused or crashed controller left behind.

**Pros:**
- Closes the pause-between-check-and-act gap: a call either precedes the seal (and is reconciled) or is refused.
- Needs no WF-007 contract change; held resources use the existing `intended` effect state.
- Uses only local primitives (`flock`, fsync, an append-only file) that are available on macOS and Linux without a service.
- Every uncertain outcome is recorded and visible as `unknown`, consistent with I8.

**Cons:**
- Operations on one attempt are serialised; a stalled lock holder delays recovery until the lock timeout.
- Each operation pays an fsync-ed journal write before and after the call.
- Single host only; the lock is a local file and is not valid on network filesystems.

### Option B — Token check only, immediately before each Docker call (rejected)

Re-validate holder and token in WF-007 right before the call, as WF-007 does for store writes.

**Pros:**
- Reuses the existing gate with no new file, lock or journal.
- Short code path.

**Cons:**
- Leaves the time-of-check/time-of-use gap described above: a pause between the check and the daemon's processing lets a successor act first.
- The check is evaluated against identity and expiry, not against whether recovery has already decided the attempt's resources.

**Rejected** because it checks the past at a point the pause can separate from the act. The failure it leaves is exactly F3.

### Option C — A long-running coordinator daemon that owns all Docker calls (rejected for now)

A single process performs every external operation for every attempt, and so serialises them without a lock file.

**Pros:**
- One place where ordering and the seal are enforced, with no per-attempt lock.
- Could simplify recovery, which would ask the daemon instead of taking a lock.

**Cons:**
- Adds a process with its own lifecycle, supervision and crash modes, which then needs the same journal to be safe, so the moving parts grow rather than shrink.
- A coordinator that pauses or crashes has the same problem: its in-flight call must be journaled and reconciled.

**Rejected for WF-008** because it adds a moving part without removing the need for the journal. It may be revisited for multi-host control, where a local lock cannot order controllers at all.

### Option D — Hold SQLite transactions across Docker calls (rejected)

Run each operation inside the WF-007 write transaction so that the lease check and the call are atomic with respect to the store.

**Pros:**
- Uses the store's own serialisation; no new lock.

**Cons:**
- A Docker call can take seconds to minutes, which holds the database's write lock and stalls every other run on the repository, including lease renewal (the store has one writer).
- The transaction does not cover the daemon: a call that succeeds after the transaction is rolled back still exists, and the rollback is invisible to the daemon.
- Lease renewal for other tasks would wait behind a stalled Docker call, turning one slow call into lease expiries across the repository.

**Rejected** because it converts a daemon-side delay into a store-wide stall and still does not cover the daemon's view of the call.

### Option E — Trust daemon-side labels as ownership (rejected)

Treat a label such as `wellforge.run=<id>` on a container as proof that the run created it, and adopt or remove on that basis.

**Pros:**
- Simple to query; no journal needed to find objects.

**Cons:**
- Labels are writable by any process with access to the daemon, and by any object created with the same labels by another tool; a label names a candidate, it does not prove creation.
- A restored or copied object carries the labels of its origin.

**Rejected** as the sole ownership basis. A nonce label is used only as a lookup key for adoption, always combined with the run, the attempt, creation after the intent, and the journal; removal is by the recorded id under the recorded daemon.

## Consequences

**Positive:**
- A stale controller cannot create, start or remove a run resource after recovery has written the seal, and the refusal is a visible seal check, not a silent overwrite.
- Uncertain outcomes (timeouts, crashes, daemon changes) stay as `unknown` in the journal and in WF-007, and go to `needs_human`; none is read as termination or as success.
- WF-007 is unchanged; a live resource blocks reassignment through the `intended` effect it already has.

**Negative / trade-offs:**
- Operations on one attempt are serialised, and a paused lock holder delays recovery until the lock timeout, which then produces `needs_human` rather than reassignment. That is a liveness cost accepted for safety.
- Every external operation costs an fsynced journal write before and after the call, and a `sent` line before any socket write.
- The lock timeout of recovery must be at least the longest normal hold, so that an ordinary operation does not produce `needs_human`; this is a constant that must be tested, not a property that holds by itself.
- The `sent` line is an addition to plan R2, which names `started` and the outcome only; the plan's "never reached the daemon" condition needs it to be provable. It needs reviewer attention.

**Risks:**
- **Lock on an unsuitable filesystem.** `flock` is not reliable on network or some FUSE filesystems. Mitigation: the runs root must be a local filesystem owned by the service identity; `doctor` checks this and refuses otherwise.
- **Operation in flight at the daemon after the client gave up.** A request accepted by the daemon can complete after the client's timeout. Mitigation: the timeout is journaled as `unknown` and reconciled by recorded id and nonce; it is never journaled as `failed`.
- **Wedged holder.** A controller that is alive but never releases the lock blocks recovery. Mitigation: the bounded lock timeout turns this into `needs_human`.
- **Clock steps.** Lease expiry is wall-clock, inherited from WF-007 (`docs/adr/20261206-leases-with-fencing-tokens.md`); a backward step extends the margin check, a forward step expires leases early. Mitigation: the seal, not the clock, decides safety; a clock step affects only liveness.
- **Fencing read as file protection.** The seal stops controllers from performing Docker operations for an attempt; it does not stop a worker's processes already running inside a container. Those are stopped and verified by the cancellation path (I6, AC-7.1), not by the seal.

**Tests that establish the decision** (deterministic; injected Docker client with scripted delays, timeouts and lost replies; barriers as in the WF-007 driver; no timing-based assertions):
- delayed create: controller paused after the lease check and before the call; recovery writes the seal; the resumed controller is refused by the seal check and nothing reaches the fake daemon;
- delayed start: a container created before the seal is started by a paused controller only if its `started` line precedes the seal, and is otherwise refused;
- expired lease during a call: the lease lapses while the call is in flight; recovery waits on the lock, the outcome is journaled, and reconciliation sees it;
- uncertain Docker responses: timeout, lost reply, and a response after the client gave up, each journaled as `unknown` and never as `failed`;
- surviving containers: an object left by a crashed controller is found by recorded id and removed with verified absence;
- seal race: two processes released together by a file barrier; exactly one seal is written and the other operation is refused;
- lock timeout: a held lock yields `unknown` and `needs_human`, never `ready`;
- crash after `started`: the journal has no outcome; the lock is released by the kernel; reconciliation answers `unknown`;
- daemon ID changed, or endpoint mismatch: `unknown`, and a `not found` answer is not accepted as absence;
- nonce adoption: exactly one match is adopted, zero with a `started` line is `unknown`, two or more is `ownership_mismatch`;
- a daemon label with the nonce but a different run or attempt is not adopted;
- restart detection: a container whose `StartedAt` is later than recorded is verified terminated only if it is exited; no container is created with a restart policy.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
