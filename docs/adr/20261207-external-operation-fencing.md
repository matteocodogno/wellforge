# 20261207 — External Operations Are Fenced by the Attempt's Lock and Seal, Not by a Token Checked Beforehand

**Date:** 2026-12-07  
**Status:** Proposed (WF-008 plan revision 3 in review)  
**Deciders:** WellForge maintainers (WF-008 owner; plan revision 3 at `specs/20261207-workspace-isolation/plan.md:554-744` awaits maintainer review and the independent re-review it requests)  
**Project:** wellforge (`specs/20261207-workspace-isolation/`, WF-008 worker library over the WF-007 store in `wellforge-plugin/scripts/forgerun/`; not yet built)

---

## Context

WF-007 fences only store operations: every holder mutation passes `_holder_check`, which checks holder, token and an unexpired lease inside its own transaction (`wellforge-plugin/scripts/forgerun/store.py:675-718`). WF-008 issues mutating Docker Engine requests for a run (create, start, kill, remove, volume operations, helper runs, and credential delivery), and a stale controller can still issue them after its lease has lapsed. A paused controller that writes a create after recovery has decided the attempt's resources would produce a second worker for one task (`specs/20261207-workspace-isolation/design-rereview.md:22-28`, F3). WF-007 has no notion of a held resource, so a confirmed create does not block reassignment by itself (`design-rereview.md:29-34`, F4); the gates that do block it are defined in `docs/adr/20261207-managed-resource-obligations.md`. Invariants I6, I8 and I10 require that no resource is reassigned while a previous controller may still act, and that an uncertain outcome is never read as termination or success (`specs/20261207-workspace-isolation/spec.md:165-176`).

The second review also showed three defects in revision 2 of this design: a `sent` journal line cannot be written around the Docker CLI and was read as proof of non-delivery (`design-rereview.md:24`); a lock on a path can be replaced while a controller holds an inode (`design-rereview.md:24-25`); and the verifier is abandoned after 30 s while it may still seal or remove later (`design-rereview.md:25-26`; `wellforge-plugin/scripts/forgerun/recovery.py:17,67`). Plan revision 3 (`specs/20261207-workspace-isolation/plan.md:560-686`, Q1, Q3, Q4, Q5; decisions D1, D6, D7 at `spec.md:479-486`, `spec.md:526-535` and `spec.md:537-542`) replaces those rules, and this ADR records them.

## Decision

We will perform every mutating external operation on run resources under a per-attempt operation lock (`flock` on `ops.lock`), after checking, under that same lock, for an owner-only `seal` file. Before the bytes of each potentially mutating request are written to the daemon socket, the control plane appends and fsyncs a `may_execute` line to `ops.journal`; after the response, or its absence, it appends an outcome line. The lock is held only for bounded steps (a single call, or one bounded credential bootstrap) and never for the worker's lifetime. Recovery takes the same lock and writes the seal before it reconciles anything, so that no controller of the attempt can perform a further mutating operation once the seal exists. We claim no atomicity between SQLite and Docker and no exactly-once execution of any external request. The gates on resource state (claim, complete, close, human resolve) are defined in `docs/adr/20261207-managed-resource-obligations.md`, not here.

### Conservative journal (plan Q1, `plan.md:575-581`)

- Before any potentially mutating request, a `may_execute` line is appended and fsynced. It records the operation, the intended object name, the nonce, the node id, the daemon ID, the endpoint, the creation `boot_id` where one applies, the holder's pid and process start time, and a timestamp. The request bytes are written only after that fsync.
- After a response, the outcome is `ok` (with the status and the returned object id) or `error` (with the status and the daemon's error code). After a timeout, a reset, a partial response or no response, the outcome is `unknown`.
- A successful socket write is not evidence that the daemon executed the request. An `error` outcome and a missing response are not evidence that it did not. A `may_execute` without a conclusive outcome therefore means "may have happened". It is resolved only by inspecting the daemon under the recorded identity (Q4 below), never by assumption.
- No inference is drawn from the write itself. The earlier draft's `sent` line, which was read as proof that a request never reached the daemon when it was absent, is withdrawn.

### Per-operation rules (plan Q3, `plan.md:626-661`)

| Operation | Under `ops.lock` | Checks before the request | Journal | Notes |
|---|---|---|---|---|
| Open an obligation | no (WF-007 transaction) | WF-007 lease, holder and token | — | recorded before any mutating request (obligations ADR) |
| Volume create; helper, sandbox, service and worker create | yes | seal absent; holder and token match with lease margin ≥ T_op; node id; daemon ID and endpoint; continuity (Q4) | `may_execute` → outcome | names carry the nonce; labels and `CreatedAt` are verified after create; no restart policy |
| **Credential bootstrap**: attach (stdin, stdout, stderr) → start → write grants JSON → close stdin | yes, one bounded hold ≤ T_boot | as above, plus the container's creation `boot_id` equals the current one | `may_execute` (start) → outcome; `grants_written` (names only, never values) | grants are written only inside this hold, after the seal check; after release no credential is sent again |
| Output streaming (reads from the attach stream opened in the row above) | **no** | — | — | reading is not an external effect; it lasts for the worker's lifetime and holds no lock |
| Kill / stop | yes, short | seal absent, **or** the caller is the sealing verifier | `may_execute` → outcome | |
| Remove container or volume; helper runs for handoff | yes | as for create, **or** the caller is the sealing verifier | `may_execute` → outcome | a handoff helper starts only after verified termination |
| Network create or remove (`unrestricted`) | yes | as for create | `may_execute` → outcome | the endpoints are not in the plan Q1 list; see the container ADR, open points |
| Host-side quarantine import | yes | seal absent | journal line | no Docker call; fenced because the verifier reads attempt state it writes (`plan.md:528-529`) |
| Inspect, list, wait | no | — | — | read-only; a result is evidence only under continuity (Q4), never by absence alone |

Exec and archive copy (`docker cp`) are not in the API surface (plan Q1). If either is ever added, it is a mutating operation under this table.

- **No lifetime hold.** The lock is held only for bounded steps: T_op for a single call, T_boot for the credential bootstrap. Cancellation and recovery never wait on a running worker.
- **Credentials.** Credential bytes are written only inside the bootstrap hold, after the seal check. Once the lock is released, no credential is sent again to that container, by any controller.
- **Lock identity** (plan Q3, `plan.md:628-631`). `ops.lock` is created once. It is never unlinked or replaced while the attempt has non-terminal obligations, and neither are `seal` and `ops.journal`. After `flock`, the holder compares `fstat` of its descriptor with `stat` of the path and of the parent directory. On a mismatch it releases the lock and retries within its deadline, and it never proceeds on a replaced file. The lock file identity is an inode fact; the path that names it is not.
- **Seal** (`plan.md:630-631`). Written once, with the reason and the recovery request id. The file is fsynced and so is its directory. On macOS the flush is `F_FULLFSYNC`. The journal's per-line flush uses the same full flush on macOS, because a plain `fsync` does not reach the disk cache there. The plan states the rule for the seal only, so this extension is for plan review.
- **Holder record** (plan Q3, `plan.md:631-633`). Each lock acquisition journals the holder's pid, process start time and node id.
- **Timeouts** (plan Q3, `plan.md:652-654`). T_op (single call), T_boot (bootstrap hold), and T_v (the verifier's lock wait) are ordered T_op, T_boot < T_v < the WF-007 `probe_timeout_s` raised for the WF-008 verifier. The default of 30 s in `recovery.py:17` is abandoned, not cancelled (`recovery.py:67`), so a verifier that outlives its probe timeout can still act. The verifier therefore checks its own deadline before sealing and before each removal, and stops acting after it. Plan revision 3 does not set numeric values; they are constants to be chosen and tested.

### Timed-out operations

A `may_execute` without a conclusive outcome keeps the affected obligation `unknown`. The next verification inspects the daemon under the recorded identity. Reassignment is concluded safe only when every obligation is released or never created on the recorded daemon with continuity intact (obligations ADR). It is never concluded from a disconnect, from current invisibility, or from a missing response.

### Recovery's verifier (plan Q3, `plan.md:645-651`; `recovery.py:19-20`)

The verifier is the caller-supplied `verifier` of `wellforge-plugin/scripts/forgerun/recovery.py:19-20`. WF-008 implements it, and WF-007 `recover` invokes it through `_guarded` (`recovery.py:192`) after the lease has expired. Each step runs under the verifier's deadline:

1. **Acquire `ops.lock`** within T_v, with the lock identity checks above. If another holder is recorded on the same node and its identity (pid plus start time) is verified, the verifier terminates it, verifies its exit, and retries within the deadline. If the holder cannot be identified or terminated, or the deadline passes, the verifier answers `unknown`: obligations stay open and the task goes to `needs_human`. The verifier never proceeds while a holder may still act.
2. **Write `seal`** (reason and recovery request id; file and directory fsync). From this point no controller can perform an operation in rows 2 to 7 of the table above for this attempt, because each operation checks the seal under the same lock.
3. **Reconcile** every journaled `may_execute` and every open obligation against the recorded node id, daemon ID, endpoint and continuity (Q4). A mismatch, or a daemon that does not answer, is `unknown`. Objects are found first by recorded object id. Otherwise, by nonce label: exactly one object carrying the nonce, the run and the attempt, created after the intent, is adopted. Zero objects with an unconcluded `may_execute` is `unknown`. Two or more objects, or any mismatch, is `ownership_mismatch`.
4. **Remove** what exists by recorded id (`DELETE containers/{id}` with `v=1&force=1`, or the volume delete), checking the deadline before each removal, and **verify absence** by inspection under the recorded continuity.
5. **Report** per-obligation outcomes. Obligation states change only through the verification API of the obligations ADR. The verifier does not answer released or never-created for an object whose absence it has not verified, and it never does so on the strength of a timed-out or unanswered request.

*Open point:* plan Q2 defines `never_created` as "verified absent on the recorded daemon and no `may_execute` without conclusive outcome remains" (`plan.md:597`), but neither plan nor this ADR says how a dangling `may_execute` is closed. The obligations ADR (`docs/adr/20261207-managed-resource-obligations.md`, Transitions) repeats the condition and its Limitations do not resolve it. Until it is defined, a dangling `may_execute` keeps its obligation `unknown`.

WF-007 `recover` writes `ready` only when every effect of every attempt is decided (`recovery.py:375`). The claim gate (`store.py:764-776`) and the complete gate (`store.py:918-933`) are unchanged by this ADR; the obligations ADR adds the gates for open resources.

### Pauses, crashes and stale controllers

- **A controller paused while holding the lock** blocks recovery for at most T_v. Recovery then terminates the recorded holder (same node, same identity), verifies its exit, and proceeds. If the holder cannot be identified, the outcome is `unknown` and the task goes to `needs_human`, never to `ready`.
- **A controller that dies** releases the lock with the process, because `flock` is released by the kernel. Its `may_execute` stays without an outcome, and step 3 reconciles it as `unknown` until it is resolved.
- **A controller that resumes after the seal** is refused at the seal check under the lock, before any byte is written. Any object identifier it still holds is reported, not used.
- **A controller that resumes before the seal, after its lease has expired**: its operation is ordered before the seal, under the lock, and its `may_execute` is visible to step 3. The lease check is a liveness aid that refuses early, not the fence.

### Restarts and continuity (plan Q4, `plan.md:670-676`)

Interpretation of the continuity evidence (daemon ID, endpoint, per-daemon sentinel volume, guest `boot_id`) is in the container ADR. For fencing it means:

- same ID, sentinel present, same `boot_id`: continuity; normal verification applies;
- same ID, sentinel present, new `boot_id`: a legitimate restart; containers not running are verified terminated by state, and none is restarted;
- sentinel missing or carrying a nonce other than the one the node recorded, ID changed or endpoint changed: loss of continuity; every obligation is `unknown`, never released. A faithful clone of the data root carries the sentinel and its nonce, so this check does not detect it; that limit is recorded in the container ADR (open point 5).

A start is refused unless the container's creation `boot_id` equals the current one. In that case the container is removed, not started (`plan.md:659-661`). No object carries a restart policy.

### Scope: node identity and the trusted caller (plan Q4, `plan.md:665-669`; plan Q5, `plan.md:678-686`; D7 at `spec.md:537-542`)

- A durable node id (random UUID, created at provisioning in the protected state directory) is recorded on every run, attempt, obligation and journal line. Every operation and every recovery refuses when the current node id differs (`wrong_node`).
- Two Macs are two nodes, each with its own store and runtime. No SQLite file is shared or synchronized between them, and an attempt never moves between nodes. Migration is WF-016. WF-008 is not a distributed coordinator.
- The controllers are the trusted caller: a process running as the control-plane identity on the node, with no listening socket (Q5). A caller-side authorization record is not proof of trust (D4, `spec.md:504-510`).

### Why a token check immediately before the Docker call is not enough

Take a controller that checks the WF-007 token and lease at 10:00:00 and has 2 minutes of lease left. The check passes, and the controller then stops: a debugger pause, a suspended VM, a laptop lid closed, a long garbage collection. At 10:02:00 the lease expires. WF-007 `recover` moves the task to `recovery_required`; the verifier finds no object with the nonce and answers `not_done`; the task becomes `ready`; WF-009 claims attempt 2 with a higher token. At 10:20:00 the first controller wakes and sends `create`. Its check happened at 10:00:00 and the store never sees the call, so the store cannot refuse it. Re-checking the token at 10:20:00 just before the send does not close the gap, because the pause can fall between the check and the send: a time-of-check/time-of-use gap whose length is set by the scheduler, not by the code.

What closes it is ordering, not a fresher check. The controller's mutating step and recovery's decision are placed under one lock, and the seal is the state recovery writes under that lock. The controller tests the seal under the same lock immediately before it writes the request, and it holds the lock until the outcome is journaled, within T_op. The request therefore either precedes the seal, in which case its `may_execute` is journaled and step 3 reconciles it, or follows the seal, in which case it is refused. No interleaving puts the request after the seal, because the request is written while the lock on which the seal depends is held. The lease check is then only a liveness aid, and it is not what prevents the duplicate.

## Failure shape

**What class of mistake does this prevent, stated so it is recognisable somewhere we have not been yet:** an act is exercised at a later moment than the one at which its permission was decided, and the fact that made the decision true (a lease, an owner, an object's absence, a file's identity) ends in between with nothing ordering the act after that end. A second failure rides on the first: a request whose outcome the sender cannot observe is recorded as settled ("failed", "not sent", "gone") because the sender's own observation (a write that succeeded, a reply that never came, a listing that came back empty) was read as evidence about the far side. The record then looks decided while the far side may still act.

The symmetric cases are the ones that get missed:

- **Check and act on the same side.** A lease or seal check before a create is the same gap as a `not_done` written while a paused holder still holds the create. The check and the act sit inside one exclusion.
- **Create and remove.** A cleanup that lists objects and then deletes them races a controller that creates after the list. Both sit under the same exclusion.
- **Outbound and inbound.** A socket write that succeeded is no more proof of execution than a timed-out reply is proof of non-execution. A request the daemon accepted, which completes after the client gave up, is the same error as the request itself, seen from the other end.
- **Read and act.** A label, a name or a single match in a listing is evidence about an object, not proof of who created it. Adopting or removing on that basis is an ownership decision and needs the recorded identity.
- **Store and daemon.** WF-007 can be right that a lease is valid while the daemon the controller acts on is a different one (a restored data root, a changed ID). An authority verified against one system and exercised against another is the same error with two systems.
- **Path and inode.** The lock is an inode, and the path that names it can be replaced. A process holding a lock on a file that the path no longer names holds nothing.

Recognise it wherever: a check on ownership or validity is followed by an external call that is not inside the exclusion that ends the validity; a local failure, or an unanswered request, is written as `failed` or `not sent`; "absent" or "not found" is taken as permission to create, adopt or report success; a listing is taken and then acted on; a lock or seal is referenced by path rather than by the open descriptor; a stream or attach opened under the lock is used to send after the lock has been released.

## Options considered

### Option A — Per-attempt lock and seal; `may_execute` before each request; bounded lock holds (chosen)

The lock orders a controller's mutating steps against recovery's decision. The seal is the state recovery writes under the lock. The journal lets recovery reconcile what a paused or crashed controller left behind, and the bounded holds keep one slow call from blocking recovery indefinitely.

**Pros:**
- Closes the pause-between-check-and-act gap: a request either precedes the seal (and is reconciled) or is refused.
- Needs no change to WF-007 in this ADR; resource gates come from the obligations ADR.
- Uses only local primitives (`flock`, fsync, append-only files) and the stdlib Docker Engine API client; no CLI is in the path.
- Every uncertain outcome is recorded and visible as `unknown`, consistent with I8.

**Cons:**
- Operations on one attempt are serialised; a stalled holder delays recovery until T_v, and then produces `needs_human`.
- Each mutating call pays an fsync before the request and an fsync for the outcome.
- Single node only: the lock is a local file, and it is not valid on network filesystems.
- The timeout ordering (T_op, T_boot < T_v < `probe_timeout_s`) must be enforced in code and tested.

### Option B — Token check only, immediately before each Docker call (rejected)

Re-validate holder and token in WF-007 right before the request, as WF-007 does for store writes.

**Pros:** reuses the existing gate; no new file, lock or journal; a short code path.

**Cons:**
- Leaves the time-of-check/time-of-use gap described above: a pause between the check and the daemon's processing lets a successor act first.
- Evaluates identity and expiry, not whether recovery has already decided the attempt's resources.

**Rejected** because it checks the past at a point that a pause can separate from the act. It leaves exactly the failure of F3.

### Option C — A long-running coordinator daemon that owns all Docker calls (rejected for now)

A single process performs every external operation for every attempt, and so serialises them without a lock file.

**Pros:** one place where ordering and the seal are enforced; could simplify recovery.

**Cons:** adds a process with its own lifecycle and crash modes, which needs the same journal to be safe. A coordinator that pauses or crashes has the same problem: its in-flight request must be journaled and reconciled.

**Rejected for WF-008** because it adds a moving part without removing the need for the journal. It may be revisited for multi-node control, where a local lock cannot order controllers at all.

### Option D — Hold SQLite transactions across Docker calls (rejected)

Run each operation inside the WF-007 write transaction so that the lease check and the call are atomic with respect to the store.

**Cons:**
- A Docker call can take seconds to minutes, which holds the database's write lock and stalls every other run on the repository, including lease renewal (the store has one writer).
- The transaction does not cover the daemon: a request that the daemon accepted before a rollback still exists, and the rollback is invisible to the daemon.

**Rejected** because it converts a daemon-side delay into a store-wide stall, and it still does not cover the daemon's view of the call. No atomicity between SQLite and Docker is claimed.

### Option E — Trust daemon-side labels as ownership (rejected)

Treat a label such as `wellforge.run=<id>` as proof that the run created the object, and adopt or remove on that basis.

**Cons:** labels are writable by any client of the daemon, and by any object created with the same labels by another tool. A restored or copied object carries the labels of its origin.

**Rejected** as the sole ownership basis. A nonce label is only a lookup key for adoption, always combined with the run, the attempt, creation after the intent, and the journal. Removal is by recorded id under the recorded daemon.

### Option F — Hold the lock for the worker's lifetime (rejected)

One exclusion for the whole run, with credential delivery and output streaming inside it.

**Cons:** cancellation and recovery wait on a running worker, and a wedged worker blocks every operation on the attempt. Credential delivery and output streaming would share one hold (D6, `spec.md:526-529`).

**Rejected.** D6 requires that the mutation lock is never held for the worker's lifetime (`spec.md:526-529`; `plan.md:645-646`).

### Option G — A `sent` journal line, with absence read as non-delivery (rejected)

Journal `sent` immediately before the socket write; treat a `started` line without `sent` as proof that the request never reached the daemon.

**Cons:** a successful write is not proof that the daemon executed the request, and the absence of a record is not proof that it did not reach the daemon. The inference is the defect (`design-rereview.md:24`; `plan.md:575-581`).

**Rejected.** Replaced by `may_execute` before the write, with outcomes that are never read as proof of the far side.

## Consequences

**Positive:**
- A stale controller cannot create, start, kill or remove a run resource, and cannot send credentials, after recovery has written the seal. The refusal is a visible seal check, not a silent overwrite.
- Uncertain outcomes (timeouts, lost replies, crashes, daemon replacement) stay `unknown` in the journal and in WF-007, and the task goes to `needs_human`. None is read as termination, success or non-existence.
- Credentials are sent only inside one bounded hold, after the seal check, and never after the lock is released.
- This ADR does not change WF-007. The WF-007 change is in the obligations ADR.

**Negative / trade-offs:**
- Recovery is delayed by a paused holder until T_v, and then produces `needs_human` rather than reassignment. This is a liveness cost accepted for safety.
- Every mutating call costs an fsynced journal line before the request and one after the outcome.
- The timeout ordering is a set of constants that must be tested, not a property that holds by itself.
- The closure rule for a dangling `may_execute` is not yet defined (see the open point under the verifier).

**Risks:**
- **Lock on an unsuitable filesystem.** `flock` is not reliable on network or some FUSE filesystems. Mitigation: the runs root must be a local filesystem owned by the service identity; `doctor` checks this and refuses otherwise (plan Q6, `plan.md:688-695`).
- **Request in flight after the client gave up.** A request the daemon accepted can complete after the client's timeout. Mitigation: the timeout is journaled as `unknown` and reconciled by recorded id and nonce. It is never journaled as a definitive failure.
- **Wedged holder.** A controller that is alive but never releases the lock blocks recovery. Mitigation: T_v turns this into `needs_human`; recovery terminates a recorded holder only when its pid and start time match.
- **Holder identity without a start time.** If the process start time of a recorded holder cannot be read, the holder is not identified and the outcome is `unknown`. Mitigation: pid alone is never sufficient, because pids are reused.
- **Clock steps.** Lease expiry is wall-clock, inherited from WF-007 (`docs/adr/20261206-leases-with-fencing-tokens.md`). A backward step extends the margin check; a forward step expires leases early. Mitigation: the seal, not the clock, decides safety; a clock step affects only liveness.
- **Fencing read as containment.** The seal stops controllers from performing operations for an attempt. It does not stop processes already running inside a container. Those are stopped and verified by the cancellation path (I6, AC-7.1), not by the seal.

**Tests that establish the decision** (deterministic; an injected stdlib Unix-socket fake daemon that executes but withholds responses, responds late, resets mid-response, or executes a retried request twice; barriers as in the WF-007 driver; no timing-based assertions; `plan.md:726-744`):
- **Stale controller:** delayed create, delayed start and delayed credential write, each after the seal, are refused and nothing reaches the fake daemon. A pause mid-hold makes recovery wait for T_v, terminate the recorded holder, verify its exit, and then proceed.
- **Delayed daemon operations:** a request that executes but whose response is withheld, a late response, a reset mid-response, and a retried request executed twice each leave obligations `unknown` until inspection, and no reassignment happens.
- **Credential bootstrap races:** seal during the bootstrap; kill during the bootstrap; a second bootstrap attempt; no credential bytes are sent after release.
- **Daemon replacement:** a changed ID, a missing sentinel, a changed endpoint, and a restored data root whose sentinel is absent or differs from the node's record each yield `unknown`, never release. A faithful clone that carries the sentinel is a documented limit (container ADR, open point 5), not a passing case.
- **Lock-file replacement:** unlinking or replacing `ops.lock`, or its directory, while held causes an `fstat`/`stat` mismatch refusal; there are never two holders.
- **Seal race:** two processes released together by a barrier; exactly one seal is written and the other operation is refused.
- **Lock timeout:** a held lock yields `unknown` and `needs_human`, never `ready`.
- **Crash after `may_execute`:** the journal has no outcome; the kernel releases the lock; reconciliation answers `unknown`.
- **Nonce adoption:** exactly one match is adopted; zero with an unconcluded `may_execute` is `unknown`; two or more is `ownership_mismatch`; an object with the nonce but a different run or attempt is not adopted.
- **Restart and continuity:** a restart with a new `boot_id` terminates containers by state and starts none; a start is refused when the creation `boot_id` differs from the current one; no created object has a restart policy.
- **Wrong node:** operations and recovery with a different node id are refused.
- **Human bypass:** `resolve(ready)`, administrative end, `close_run` and `resolve(run, closed)` with open obligations are refused (the obligations ADR owns these tests; they are listed here because D9 requires them, `plan.md:739-741`).
- **No release or reassignment while an earlier controller or worker may still act**, asserted across all of the above, on the fake daemon and on real Docker (Linux CI and Lima on macOS).

## History

- **2026-12-07, plan revision 2 (first version of this ADR).** Lock and seal, with `started` and outcome lines journaled around each Docker call, a `sent` line for non-delivery, a verifier that answered `unknown` on lock timeout, and a lease check under the lock. Superseded by the entries below.
- **2026-12-07, second independent review (`specs/20261207-workspace-isolation/design-rereview.md:22-28`, F3; `:29-34`, F4; `:35-37`, F5).** Counterexamples: a stdin and attach stream held either across the lock's lifetime or released before the write; the `sent` line unimplementable with the Docker CLI and not proof of non-delivery; `ops.lock` replaceable by path; `docker cp`, exec and quarantine import not fenced; the verifier abandoned at 30 s (`recovery.py:17,67`); multi-host not enforced; no session probe.
- **2026-12-07, plan revision 3 (`specs/20261207-workspace-isolation/plan.md:554-744`, Q1, Q3, Q4, Q5; decisions D1, D6, D7, D9 at `spec.md:479-549`).** Changes made in this revision:
  1. The `sent` line and the inference from it are withdrawn. Mutating requests are preceded by `may_execute` (Q1, `plan.md:575-581`); outcomes are `ok`, `error` or `unknown`; no inference is drawn from a socket write or from a missing response.
  2. The per-operation table (`plan.md:635-643`) replaces the per-step list. The credential bootstrap is one bounded hold (T_boot); output streaming runs outside the lock; there is no lifetime hold.
  3. Lock identity: `fstat` against `stat` of the path and of the parent directory; `ops.lock`, `seal` and `ops.journal` are never unlinked or replaced while the attempt has non-terminal obligations; seal and directory fsync, with `F_FULLFSYNC` on macOS (`plan.md:628-631`).
  4. The holder's pid, process start time and node id are journaled per acquisition; recovery may terminate a recorded holder on the same node, and verify its exit, before sealing (`plan.md:631-633`, `:649-651`).
  5. Timeouts are ordered T_op, T_boot < T_v < `probe_timeout_s`; the verifier checks its deadline before sealing and before each removal (`plan.md:652-654`).
  6. A timed-out operation keeps its obligation `unknown`; reassignment is never concluded from a disconnect or from invisibility (`plan.md:655-658`).
  7. No restart policy; a start is refused unless the creation `boot_id` equals the current one (`plan.md:659-661`).
  8. Node identity: `wrong_node` on mismatch; no shared SQLite; an attempt never moves between nodes (`plan.md:665-669`; `spec.md:537-542`).
  9. The wording "confirmed `done` only after verified removal" is withdrawn. The gates are in the obligations ADR, and the WF-007 gate citations are corrected to `store.py:764-776` (claim) and `store.py:918-933` (complete). The earlier citations `765-776` and `923-933` were off by a few lines.
  10. The verifier is invoked through `_guarded` (`recovery.py:192`) and must therefore honour its own deadline (`recovery.py:17,67`).
  11. The fence is extended to host-side quarantine import (`plan.md:528-529`).
- **Open for reviewers.** (a) The closure rule for a dangling `may_execute` is not defined by plan Q2's `never_created` condition (`plan.md:597`). (b) The full-flush extension for journal lines on macOS is this ADR's, not the plan's. (c) `docs/adr/20261207-managed-resource-obligations.md` exists as a Proposed, uncommitted draft in this worktree; it must be committed and reviewed together with this ADR before approval. (d) The numeric values of T_op, T_boot, T_v and the WF-007 `probe_timeout_s` are not set.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
