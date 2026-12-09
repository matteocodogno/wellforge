# 20261207 — External Operations Are Fenced by the Attempt's Lock and Seal, Not by a Token Checked Beforehand

**Date:** 2026-12-07  
**Status:** Accepted (implemented 2026-12-09 for WF-008, T1-T13a; T14 real-Docker CI green, run 48285329759)  
**Deciders:** WellForge maintainers (WF-008 owner; approver of M4 and M5 in `spec.md` L551–579)  
**Project:** wellforge (`specs/20261207-workspace-isolation/`, WF-008 worker library over the WF-007 store in `wellforge-plugin/scripts/forgerun/`; not yet built)

Normative source: `specs/20261207-workspace-isolation/plan.md` §8, with §5.1–§5.2 (trusted invocation boundary and process roles), §6 (Docker Engine operation table), §7.4 and §7.6 (where observations and lifecycle attach) and §13–§15. Section numbers are cited, line numbers are not. Where this ADR and `plan.md` differ, `plan.md` wins and this ADR must be amended. Gates and the WF-007 state table are in `docs/adr/20261207-managed-resource-obligations.md`, not here.

---

## Context

WF-008 issues mutating requests to the Docker Engine API for each run: creates, starts, kills, removals, volume and network operations, helper runs, and credential delivery. A controller that has lost its lease can still send them, and a controller that paused after checking its lease can send them after recovery has decided the attempt's resources. A check that happens before the act is separated from it by a scheduler-controlled gap, so the check cannot be the fence (`design-rereview.md`, F3). Invariants I6, I8 and I10 require that no resource is reassigned while a previous controller may still act, and that an uncertain outcome is never read as termination, success or absence (`spec.md`, "Security and lifecycle invariants").

## Decision

We will run every mutating operation on a run resource under a per-attempt lock, after checking under that same lock for an owner-only `seal` file. The worker's `reconcile_attempt` (the verifier) takes the same lock and writes the seal before it reconciles anything; the store's `recover` never seals an attempt that has managed-resource obligations (plan 19 A2). Every potentially mutating request is preceded by an fsynced `may_execute` line in the attempt's journal, and an outcome line follows it. A WF-007 lease read is a refusal gate: a failed or negative read refuses the operation. The seal is the fence against a controller that passed the lease read before recovery sealed the attempt. A tombstone or a barrier, never elapsed time, is what ends uncertainty about an earlier request. We claim no atomicity between SQLite and Docker and no exactly-once execution of any external request.

1. **Files and lock identity** (`plan.md §8.1`). Per attempt, under the service-owned runs root (0700 chain, local filesystem checked by `doctor`): `ctl.lock` (controller lifetime), `ops.lock` (bounded mutation holds), `seal`, `ops.journal` (append-only; each line fsynced, `F_FULLFSYNC` on macOS). Per runtime, under the node state directory: `rt.lock` and `rt.journal` (sentinel, canaries, `daemon_epoch` history). None is ever unlinked or replaced while the attempt has a non-terminal obligation.
2. **Identity check after `flock`** (`plan.md §8.1`). Open with `O_NOFOLLOW|O_CLOEXEC`. After the lock is taken, `fstat(fd)` must equal `stat(path)`, and the parent directory's recorded (dev, ino) must match. On a mismatch the holder releases and retries within its deadline; it never proceeds on a replaced file.
3. **Registration immediately after acquisition** (`plan.md §8.1`). With SIGTERM, SIGINT and SIGHUP blocked (`pthread_sigmask`) across acquire-then-register, the holder appends `lock.acquired {seq, role, attempt, process identity}` (fsync) before any other action, and `lock.released {seq}` before it unlocks. The process identity is `(pid, kernel process start time, node_boot_session, pgid, random per-process token)` (`plan.md §5.2`).
4. **Registration gap** (`plan.md §8.1`). A SIGKILL in the gap kills the process, and the kernel releases the lock; no stale holder remains. A live holder with no matching unreleased `lock.acquired` is **unidentified**. Waiters wait at most T_v and then report `lock_owner_unidentified`. They never terminate it, never replace the lock file and never reassign the lock. On Linux, `/proc/locks` is supporting evidence only.
5. **Process roles** (`plan.md §5.2`). Exactly one `controller` per attempt per node, enforced by `ctl.lock`. A `verifier` (`reconcile_attempt`, and the recovery inspector in reconcile mode) may take `ops.lock` in bounded steps, one holder at a time, and may terminate only a registered `controller` of the **same attempt**, whose record names the role, the attempt, the recorded `node_boot_session` (current), a live start time equal to the record, and pgid equal to pid. A verifier never signals another verifier, the scheduler, an admin, an unregistered or unidentifiable process, or anything after its own deadline. A read-only `inspector` (`inspect_attempt`, `doctor`) takes no lock and terminates nothing. Termination on Linux uses `pidfd_open`, re-verification and `pidfd_send_signal`; on macOS, verification then `kill`, then re-verification. The residual pid-reuse race on macOS is stated (`plan.md §15`). Group kill (`killpg`) is used only while the verified leader is alive. Exit is verified by successful lock acquisition plus a start-time mismatch or the absence of the pid. One role and one attempt per process: registration refuses a second role or attempt in a process's lifetime (`role_conflict`); `run.py` spawns a dedicated controller process per attempt, and a batch verifier runs one verifier child per attempt (`plan.md §5.2`). A verifier never signals a process whose registration names another role or attempt, or whose identity it cannot verify (`lock_owner_unidentified`).
6. **Bounded verifier ownership** (`plan.md §8.1`). A verifier holds `ops.lock` for one bounded step (at most T_op) at a time and releases between steps; the seal persists. A hung verifier is never terminated or bypassed; other verifiers report `verifier_busy` after T_v, which is an explicit uncertainty.
7. **Per-operation rule** (`plan.md §8.2`). Each mutating operation of the `plan.md §6` table runs as follows, with no SQLite transaction open: take `ops.lock` (at most T_v); check that no `seal` exists (or that the caller is the sealing verifier), that the node binding equals the attempt binding, that the runtime is active, the daemon ID, endpoint and sentinel continuity, and the `daemon_epoch` rule (item 14); for a controller, perform a **lease read** from WF-007 requiring holder and token match and remaining lease ≥ T_op. A failed read (error, busy store, timeout) or a negative result **refuses** the operation (`stale_lease`, `lease_expired`, or the read's own error), and nothing is sent. The seal, checked under the same lock, is the fence against a controller that passed the lease read before the attempt was sealed. Then append `may_execute {op, name, nonce, object id, runtime, daemon, endpoint, daemon_epoch, issuer identity}` (fsync), send the request, append the outcome, and release. Host-side quarantine import takes the same lock and makes no Docker call. Reads (inspect, list, wait, archive `HEAD`/`GET`, output streaming, `GET /system/df`, `GET /networks?filters=`) take no lock.
8. **Mutating and read-only operations** (`plan.md §6`). Mutating: container create, start, bootstrap attach (write side), kill, delete; volume create and delete; network create and delete (the run bridge for trusted-development `unrestricted`, and network tombstones wherever a network create is unsettled); archive `PUT` for provisioning input; host quarantine import. Read-only: `GET` of ping, version, info, image, container, volume and network; container list; `GET /networks?filters=`; `GET /system/df?type=volume`; `wait`; archive `HEAD` and `GET`; output streaming. Exec, build, pull, logs, commit, events, plugins, swarm and the Docker CLI are not used anywhere (`plan.md §6`).
9. **Journal discipline** (`plan.md §6`, `plan.md §8.2`). `may_execute` is fsynced before the first byte of the request is written. An outcome is `ok` (with status and returned id), `error` (with status and error code), or `unknown` (timeout, reset, partial or no response). Only a 2xx with a parsed id or body is a conclusive positive. **No response, error or disconnect is ever a conclusive negative.** A `may_execute` without a conclusive outcome means "may have happened" and is resolved only by settlement (item 15), never by assumption.
10. **Credential bootstrap hold** (`plan.md §8.3`; ADR-cred). One bounded hold of at most T_boot under `ops.lock`: the checks of item 7, plus the container's `creation_daemon_epoch` equal to the current `daemon_epoch` and lease margin at least T_boot + T_op. `credential_exposures` rows are written **before** the hold (a short holder-checked transaction, names only). Then `may_execute(attach)`, attach (hijacked), `may_execute(start)`, start, write one JSON object of at most 64 KiB, `shutdown(SHUT_WR)`, journal `grants_written {names}`, release. No credential byte is sent after the hold. A failure inside the hold kills the container by id within the hold if time remains, otherwise under a new hold; the obligation stays `held` for cleanup.
11. **Output streaming outside the lock** (`plan.md §6`, `plan.md §8.2`). The read side of the attach stream is consumed for the worker's lifetime without `ops.lock`. Reading is not an external effect. The output is capped in bytes (run-owned file, default 64 MiB).
12. **Cancellation** (`plan.md §8.4`). `cancel_requested` → under the lock, `kill` by id → `termination_verified` (inspect: not running, by id, on verified continuity) → worker removed by id (`plan.md §9.3`) → handoff → helpers and volumes removed → `released`. Host backend: `killpg` of the recorded leader after identity verification, then verification by (pid, start time) pairs and the canary; an unverified remainder on macOS leaves the obligation `unknown`, which blocks release. After lease expiry only `reconcile_attempt` acts.
13. **Clocks and timeouts** (`plan.md §8.5`). Wall clock is used for WF-007 leases only; a clock step affects liveness, never safety. Every deadline (T_v waits, T_op and T_boot budgets, verifier deadline D_v) uses a sleep-inclusive monotonic clock: `CLOCK_BOOTTIME` on Linux; `clock_gettime(CLOCK_MONOTONIC)` on macOS, which is continuous time and includes sleep. The sleep-excluding `CLOCK_UPTIME_RAW` is never used for deadlines, and neither is `time.monotonic()`. Whether `CLOCK_MONOTONIC` includes sleep on the reference Mac is a T3 check that must pass before any macOS deadline is relied on (`plan.md §15`, open verification below). A deadline crossed during sleep is expired on wake: the verifier re-checks D_v before sealing, before each mutation and before acting on any response. Defaults, validated at start-up: connect 2 s < T_op 30 s ≤ T_boot 30 s < T_v 90 s < D_v = WF-007 `probe_timeout_s` 300 s ≤ 3600 s; lease duration ≥ 3 × (T_boot + T_op). Clocks are injectable (`clock.py`), and tests drive sleep and wake jumps deterministically.
14. **Epoch rule** (`plan.md §8.9`, `plan.md §6`). The current epoch is `daemon_epoch`, the id of the running **epoch canary**: a container started with `sleep`, with no restart policy, recorded in the runtime ledger under `rt.lock`. A start is refused with `epoch_changed` unless the container's `creation_daemon_epoch` equals the current `daemon_epoch`. A container whose `creation_daemon_epoch` is earlier is never started; it is removed instead. Containers observed not running are verified terminated and then removed by id.
15. **Settlement of uncertain operations** (`plan.md §8.6`). Each name is used by exactly one create request ever; a retry uses a fresh nonce. The journal-before-send discipline plus the seal makes "no `may_execute` line" proof that a request was never sent. The first step for any create whose outcome is `unknown` or `error` is **nonce adoption**: list by label (`GET /containers/json?all=1&filters=`, `GET /networks?filters=`; volume: `GET /volumes/{name}`). Exactly one object carrying the obligation's nonce, run and attempt labels is adopted as `present(id)`, held, and removed by id in reconcile mode. Zero objects is **no conclusion**, which leads to the tombstone path (container or network) or to quarantine (volume). More than one object, or a name match with other labels, is `ownership_mismatch` and the obligation stays `unknown`. A truncated, oversize or unparsable list is no conclusion. Settlement, under a sealed attempt:
    - no `may_execute`, container or network → `never_sent` → `never_created`;
    - no `may_execute`, volume → `never_sent` does **not** apply to volumes: consumers are settled first, because a consumer create may have created the volume implicitly; then the volume is handled as "unknown or error, volume" below (`contained` → `quarantined`, or `present`);
    - 201 with id, container or network → delete by id, verify 404 by id → `removed` → `released`;
    - 201, volume → consumers removed by id, delete by name, verify 404 → `released`;
    - unknown or error, container or network → nonce adoption; if no conclusion, open a **tombstone** obligation and create a tombstone with the same name, labelled `wf.role=tombstone` with the run, attempt and nonce. A container tombstone is `Cmd [true]`, no mounts, no capabilities, never started, from the pinned image inspected just before. A network tombstone is `Internal: true` and never connected to any container. A 201 means the original can never be created while the tombstone exists (`tombstone_established` → `never_created`). A 409 is resolved by the existing object's labels (container: the id from the 409 body; network: the exact-name match from `GET /networks?filters=name=`): our tombstone means an earlier tombstone, handled as 201; the original means `present`, removed by id → `released`; anything else (foreign labels, image missing, daemon unavailable, other status) is `tombstone_not_established`, and the obligation stays `unknown`;
    - unknown or error, volume → volumes cannot be tombstoned. Settle every consumer container first (removed by id, tombstoned, or never sent); then nonce adoption by name: present with our labels → delete → `released`; absent → `contained` → `quarantined`. Absence is never `never_created` here; a volume becomes `never_created` only with a `barrier_ref` (item 16);
    - start, attach, kill or archive `PUT` unknown, container-scoped → remove the container by id, verify 404 by id → `released`;
    - delete unknown → re-inspect by id (container or network) or by name (volume, after its single create concluded); present → delete again; 404 → `released`.
    - held tombstone answers 404 by id before a barrier (pruned) → finding `tombstone_lost`: flagged by `doctor`, inspect and reconcile; blocking-neutral; stays `held` until a barrier, and is then released with `barrier_ref`; the guarded name is re-checked by nonce adoption, and an object that appears is `untracked`. `docker … prune` and manual removal of WellForge-labelled objects are forbidden on WellForge runtimes (documented; checked by `doctor`).
16. **Barriers** (`plan.md §8.7`; FE E12). A **barrier** for a runtime and an issuing controller holds, after that controller's last unconcluded `may_execute`, in either of two cases, and only these:
    - **(a)** the `node_boot_session` changed. A node reboot ended every node process, controller and daemon included. This alone is a barrier.
    - **(b)** the issuing controller is verified dead (its recorded (pid, start time, `node_boot_session`) is not alive) **and** a hard daemon stop happened: the **barrier canary** is observed, from a later daemon process, exited with code **255** (daemon SIGKILL, VM stop). The barrier canary is the epoch canary that the verifier observes running after it has verified the controller dead (journaled `barrier.canary` in `ops.journal`; if none runs, the next canary started). Only that canary counts: the canary current at the `may_execute` does not, because a daemon restart between the controller's checks and its send leaves the request in a daemon that canary does not witness.

    Any other canary exit code is not a barrier. A graceful daemon stop, or a canary exit of 137, is a **soft** `daemon_epoch` change. It blocks starts (item 14) but is **not** a barrier, because requests that were already connected can complete in the drain window (`feasibility.md` E12 T5). The exit-code mapping 255 is verified per runtime in CI and on the macOS checklist. A runtime where it is not observed yields barriers only by (a). Tombstones are retained, never timed out, until a barrier; then they are removed by id and become `released` with `barrier_ref`. A quarantined volume that is present after a barrier is removed and becomes `released`; absent after a barrier it becomes `never_created` with `barrier_ref`, justified by the barrier and not by absence alone.
17. **Quarantine** (`plan.md §8.8`). When completion cannot be demonstrated, the verifier never invents an outcome: the unresolved `may_execute` line stays in the journal and is never rewritten; the attempt stays sealed; consumers are fenced; and the obligation becomes `quarantined` (volumes) or stays `unknown` (anything else, which blocks). Uncertainty stays scoped: gates are per task (G1–G4) and per run (G5), and `quarantined` and tombstone obligations block nothing. An `unknown` on runtime X blocks only the tasks and runs that hold obligations on X.
18. **Node, runtime and daemon identity** (`plan.md §8.9`; M4). Every operation and recovery checks the binding layers, and any mismatch is refused with `node_identity_mismatch` (or `wrong_node` for an attempt bound to another node UUID):

| Layer | macOS (native control plane) | Linux | Copyable? |
|---|---|---|---|
| node UUID | random, `node.json` in the protected state directory | same | yes (file) |
| state-file identity | (dev, ino, birthtime) of `node.json`, recorded at provisioning; detects file-level copies | (dev, ino) | survives block-level clones |
| physical host | IOPlatformUUID (`ioreg`, read-only) | DMI `product_uuid`, copied by WF-008B into a root-owned readable file; absent → `unverifiable` | VM-assigned on Linux VMs |
| OS installation | APFS volume UUID of `/` (read-only query; tool choice UNVERIFIED, T3) | `/etc/machine-id` (copyable, stated) | yes on Linux |
| `node_boot_session` | `kern.bootsessionuuid` only (`kern.boottime` moves when the wall clock is stepped and never establishes a boot epoch; plan 19 B1) | `/proc/sys/kernel/random/boot_id` | no |
| VM (Lima) | instance disk identity (dev, ino under `LIMA_HOME`) bound to the host layer | n/a | block clone keeps it |
| daemon | daemon ID, endpoint and sentinel volume nonce (per runtime) | same | data-root clone keeps all three |
| `daemon_epoch` | id of the running epoch canary (item 14) | same | not applicable |

   A `node_boot_session` change is not a mismatch: it is barrier input (item 16a). The `node_boot_session` is one source of process identity and barrier input; it is **not** a start gate or a continuity signal. **Reprovisioning** (`forge-worker node reprovision --authorized-by`, non-interactive) creates a new node UUID and binding and **never transfers** attempts or obligations: those bound to the old binding can only be retired (`docs/adr/20261207-managed-resource-obligations.md`), never reconciled from the new node.
19. **Continuity** (`plan.md §8.9`). Same daemon ID, endpoint and sentinel nonce: continuity. Recorded canary running: same `daemon_epoch`. Canary exited: `daemon_epoch` changed (soft or hard, item 16), so no container from an earlier epoch is started. Sentinel missing or different, ID or endpoint changed, or daemon unavailable → `continuity_lost`: every affected obligation becomes or stays `unknown` and is never released. The way out is restored continuity or retirement. The canary and sentinel are runtime-ledger objects under `rt.lock`, with the same journal discipline.
20. **Stated limits** (`plan.md §8.9`, `plan.md §15`). A faithful block-level clone of a Linux node or VM, or of a daemon data root taken after the sentinel existed, cannot be distinguished. A store rolled back from a backup is **detected**, not prevented: `doctor` and every negotiation refuse with `store_corrupted` when an `ops.journal` names an attempt or obligation the store lacks, and a new attempt on a runtime is refused while WellForge-labelled running containers on it are untracked (they are never deleted; the refusal lifts when they exit). A rollback that includes the runs root is undetected. No central identity service, TPM or distributed lease is used. A frozen controller is not dead, so its tombstones and quarantined volumes are retained until a reboot (a liveness cost). Request bytes held by an untracked process, or by a snapshot-restored host, can arrive after a barrier. Mitigation: `SOCK_CLOEXEC`, no fork with an open Docker connection, `close_fds` on every subprocess.
21. **Reconcile algorithm** (`plan.md §8.10`). See the "`reconcile_attempt` algorithm" section below.
22. **Trusted invocation** (`plan.md §5.1`, `plan.md §2`). The caller is a process running as the control-plane identity on the node. The library and CLI refuse euid 0, and on autonomous nodes refuse unless euid equals the configured service uid (`identity_mismatch`; `host_not_trusted` is only the missing `trusted_host=True` flag). No listening socket, spool or privileged interface is exposed. A caller-side authorization record is evidence, never proof. A compromised control-plane identity is outside the claim (`plan.md §2`).

## Failure shape

**What class of mistake this prevents:** an act is exercised at a later moment than the one at which its permission was decided, and the fact that made the decision true (a lease, an owner, an object's absence, a file's identity, a process's identity) ends in between, with nothing ordering the act after that end. A second failure rides on the first. A request whose outcome the sender cannot observe is recorded as settled ("failed", "not sent", "gone") because the sender's own observation (a write that succeeded, a reply that never came, a listing that came back empty) was read as evidence about the far side. The record then looks decided while the far side may still act.

A third variant is elapsed time or a lost event read as evidence. A time window that the sender can hear pass, or a clock that stops during sleep, is read as proof that an earlier request has been dealt with or that a holder is gone. A graceful event that still lets in-flight work complete is read as the end of that work.

The symmetric cases are the ones that get missed:

- **Check and act.** A lease, seal or ownership check followed by an external call that is outside the exclusion that ends the check's validity is the same gap as a "not done" written while a paused holder still holds the create. The check and the act must sit inside one exclusion.
- **Create and remove.** A cleanup that lists objects and then deletes them races a controller that creates after the list. Both must sit under the same exclusion.
- **Outbound and inbound.** A socket write that succeeded is no more proof of execution than a timed-out reply is proof of non-execution. A request the daemon accepted can complete after the client gave up.
- **Elapsed time, both directions.** A deadline that does not count sleep can make an earlier request look settled. The same clock makes a holder look dead when it is merely suspended.
- **Graceful and hard.** A graceful end of the daemon or of a process does not end its in-flight work; only death does. Recognising the difference is a precondition for any barrier.
- **Identity over time.** A process id, an object name, an inode or a path can be re-bound to a different thing after the record was made. A lock held on a file that the path no longer names holds nothing.
- **Read and act.** A label, a name, or a single match in a listing is evidence about an object, not proof of who created it. Adopting or removing on that basis is an ownership decision and needs the recorded identity.
- **Store and daemon.** WF-007 can be right that a lease is valid while the daemon the controller acts on is a different one (a restored data root, a changed ID). An authority verified against one system and exercised against another is the same error with two systems.

Recognise it wherever: a check on ownership, validity or a seal is followed by an external call outside the exclusion that ends its validity; a local failure or an unanswered request is written as `failed` or `not sent`; "absent" or "not found" is taken as permission to create, adopt or report success; a listing is taken and then acted on; a lock or seal is referenced by path rather than by an open descriptor; a stream opened under a lock is used to send after the lock is released; an elapsed interval or a sleeping clock decides that an earlier request is over; a process is signalled by a recorded pid without re-verifying its start time; a lease read that failed is treated as a pass.

## Options considered

### Option A — Per-attempt lock and seal; `may_execute` before each request; bounded holds (chosen)

The lock orders a controller's mutating steps against recovery's decision. The seal is the state recovery writes under the lock. The journal lets recovery reconcile what a paused or crashed controller left, and bounded holds keep one slow call from blocking recovery indefinitely.

**Pros:**
- Closes the check-then-act gap: a request either precedes the seal (and is reconciled) or is refused.
- Uses only local primitives (`flock`, fsync, append-only files) and a stdlib Docker Engine client; no CLI in the path.
- Every uncertain outcome is recorded and stays `unknown` until settled, consistent with I8.

**Cons:**
- Operations on one attempt are serialized. A stalled holder delays recovery by up to T_v and then produces `needs_human`.
- Each mutating call pays an fsync before the request and one after the outcome.
- Single node only: the lock is a local file and is not valid on network filesystems.
- The timeout ordering must be enforced in code and tested.

### Option B — Lease token check only, immediately before each Docker call, with no seal (rejected)

Re-validate the holder and token in WF-007 just before the request, as WF-007 does for store writes.

**Pros:** reuses the existing gate; no new file, lock or journal.

**Cons:** leaves the check-to-act gap: a pause between the check and the daemon's processing lets a successor act first. It evaluates identity and expiry, not whether recovery has already decided the attempt's resources.

**Rejected:** it checks the past at a point a pause can separate from the act. The lease read is kept (item 7) as a refusal gate, but it is not the fence.

### Option C — A long-running coordinator that owns all Docker calls (rejected for WF-008)

One process performs every external operation for every attempt and serializes them without a lock file.

**Cons:** adds a process with its own lifecycle and crash modes; it needs the same journal to be safe, because its in-flight request must be journaled and reconciled.

**Rejected for WF-008:** it adds a moving part without removing the need for the journal. It may be revisited for multi-node control, where a local lock cannot order controllers.

### Option D — Hold SQLite transactions across Docker calls (rejected)

Run each operation inside the WF-007 write transaction, so that the lease check and the call are atomic with respect to the store.

**Cons:** a Docker call can take seconds to minutes and holds the single writer, stalling every run on the repository, including lease renewal. The transaction does not cover the daemon: a request the daemon accepted before a rollback still exists.

**Rejected:** it converts a daemon-side delay into a store-wide stall and still does not cover the daemon's view.

### Option E — Trust daemon-side labels as ownership (rejected)

Treat a label such as `wellforge.run=<id>` as proof that the run created an object, and adopt or remove on that basis.

**Cons:** labels are writable by any client of the daemon, and by any object created with the same labels by another tool. A copied object carries its origin's labels.

**Rejected as the sole basis.** A nonce label is only a lookup key for adoption, always combined with the run, the attempt, creation after the intent, and the journal. Removal is by recorded id under the recorded daemon.

### Option F — Hold the lock for the worker's lifetime (rejected)

One exclusion for the whole run, with credential delivery and output streaming inside it.

**Cons:** cancellation and recovery wait on a running worker, and a wedged worker blocks every operation on the attempt.

**Rejected:** the mutation lock is held only for bounded steps (item 7, item 10).

### Option G — A `sent` journal line, with absence read as non-delivery (rejected)

Journal `sent` immediately before the socket write, and read a `started` line without `sent` as proof that the request never reached the daemon.

**Cons:** a successful write is not proof of execution, and the absence of a record is not proof of non-delivery. The second review also found that the `sent` line could not be written reliably around the Docker CLI (`design-rereview.md`, F3).

**Rejected:** replaced by `may_execute` before the write, with outcomes that are never read as proof of the far side.

### Option H — Elapsed-time settlement window (rejected)

After a fixed window with the lock held by the verifier and no request observed, treat an absent object as `never_created`. The window was originally derived as 2 × T_op.

**Cons:** the window is elapsed time, and a sleeping host or a paused controller can let it pass while an earlier request is still able to execute. The result is a false `never_created` and an untracked orphan.

**Rejected:** no time window proves that an earlier mutation completed or cannot execute. Only a tombstone (for a name that can be reserved) or a barrier ends the uncertainty.

### Option I — Boot identifier as the restart detector, with a helper container (rejected)

Record the guest boot identifier at each create, refuse to start a container whose recorded identifier differs from the current one, and use a read-only helper container to read it.

**Cons:** a daemon restart without a VM or host reboot leaves the boot identifier unchanged (`design-review-3.md`, F5), so it cannot see the restart that matters. The helper container was a created object with no obligation.

**Rejected:** the epoch canary (item 14) and the barrier (item 16) replace it. The boot identifier remains only as the `node_boot_session` layer (item 18).

## Consequences

**Positive:**
- A stale controller cannot create, start, kill or remove a run resource, and cannot send credentials, after recovery has written the seal. The refusal is a visible seal check, not a silent overwrite.
- A failed or negative lease read refuses the operation before anything is sent.
- Uncertain outcomes (timeouts, lost replies, crashes, daemon replacement) stay `unknown` in the journal and in WF-007. None is read as termination, success or non-existence.
- Credentials are sent only inside one bounded hold, after the seal check, and never after the lock is released.
- A tombstone or a barrier, not elapsed time, is the only thing that ends uncertainty.

**Negative / trade-offs:**
- Recovery is delayed by a paused holder for up to T_v, then produces `needs_human` rather than reassignment. This is a liveness cost accepted for safety.
- Each mutating call costs an fsynced journal line before the request and one after the outcome.
- Tombstones are retained while a controller is frozen, and `unknown` persists until a reboot or a barrier. Tombstones are cheap but visible in the container and network lists.
- The timeout ordering is a set of constants that must be tested, not a property that holds by itself.

**Risks:**
- **Lock on an unsuitable filesystem.** `flock` is not reliable on network or some FUSE filesystems. Mitigation: the runs root must be a local, service-owned filesystem, and `doctor` refuses otherwise.
- **A request in flight after the client gave up.** It can complete after the client's timeout. Mitigation: the timeout is journaled as `unknown` and settled by recorded id and nonce, never as a definitive failure.
- **A wedged holder** blocks recovery. Mitigation: T_v turns this into `needs_human`; recovery terminates a recorded holder only when its pid and start time match.
- **Holder identity without a readable start time** is not identified, and the outcome is `unknown`. Pid alone is never sufficient.
- **Clock steps.** Lease expiry is wall-clock. A backward step extends the margin check; a forward step expires leases early. The seal, not the clock, decides safety.
- **Fencing read as containment.** The seal stops controllers from performing operations for an attempt. It does not stop processes already running inside a container; those are stopped and verified by the cancellation path (item 12), not by the seal.
- **Barrier depends on the runtime's hard-stop exit mapping** (`plan.md §15`). Mitigation: the mapping is verified per runtime. A runtime without it yields barrier (a) only; barrier (b) is never assumed.
- **macOS pid-reuse race** between verification and `kill` (`plan.md §15`). Stated, not claimed away.
- **macOS sleep inclusion of `CLOCK_MONOTONIC`** is unverified until the T3 test. Until it passes, no macOS deadline is relied on for safety; deadlines affect liveness only (item 13).

## Open verification (not design questions)

The plan's inconsistencies that bore on this ADR are resolved (see History). Three checks remain before a claim depends on them:

1. **T3 sleep test.** `CLOCK_MONOTONIC` on macOS is continuous and includes sleep, per `plan.md §8.5`; the T3 test must establish it on Apple Silicon (`plan.md §15`, `plan.md §16`).
2. **macOS identity API names** (`sysctl` boot session, APFS volume UUID query) are UNVERIFIED until T3 (`plan.md §8.9`).
3. **Barrier (b) exit mapping.** The canary exit code 255 is verified per runtime in CI and on the macOS checklist (`plan.md §8.7`, `plan.md §14`).

## Tests that establish the decision (`plan.md §14`)

- **Stale controller** (F): delayed create, start and credential write, each after the seal, are refused and nothing reaches the fake daemon. A failed or negative lease read refuses with zero requests sent. A pause mid-hold makes recovery wait for T_v, terminate the recorded holder, verify its exit, and then proceed.
- **Interruption** (U, F): crash after `may_execute`; crash after the seal file but before `attempt_seals`; crash mid-settlement. The next verifier converges.
- **Lock registration gap** (U): a holder stopped between flock and registration yields `lock_owner_unidentified` and is never terminated; SIGKILL in the gap frees the lock.
- **Process identity reuse** (U): a recorded pid reused by an unrelated process is never signalled; verifiers and the scheduler are never signalled; both macOS and pidfd paths are covered.
- **Lock-file replacement** (U): unlinking or replacing `ops.lock` or its directory while held is refused.
- **Sleep, wake and clocks** (U; L on macOS `CLOCK_MONOTONIC` across sleep): injected sleep-inclusive jumps across T_v and D_v make the verifier stop before sealing or mutating; wall-clock steps change liveness only.
- **Nonce adoption** (F): an uncertain create with exactly one labelled object → `held`; zero objects → tombstone path; two objects, or a name match with foreign labels → `ownership_mismatch`; a truncated list → no conclusion.
- **Tombstone races** (F, D, L): withheld container create with tombstone 201 or 409; concurrent original and tombstone; a stalled body completed after the tombstone gives 409; image missing gives `tombstone_not_established`; a delayed operation on a removed id gives 404; network tombstone (`Internal: true`, unattached) 201 and 409 cases.
- **Barriers** (F, D, L): a soft `daemon_epoch` change (graceful stop, canary 137) is never a barrier; a `node_boot_session` change alone is a barrier; the barrier canary (observed running after the controller was verified dead) exiting 255 releases tombstones; a daemon restart between the controller's checks and its send (the pre-restart canary exits 255 and the new daemon withholds the request) gives no barrier until the barrier canary exits 255; a SIGSTOPped controller keeps them without a reboot. D runs graceful and SIGKILL daemon restarts; L runs a VM stop and a reboot.
- **Volumes** (F, D): an unknown create with the volume absent → `quarantined`; a volume with no `may_execute` but an unknown consumer create → `quarantined`; late appearance → removed → `released`; `never_created` only with `barrier_ref` (a direct-SQL write without it is aborted).
- **Credential bootstrap races** (F): seal during the bootstrap; kill during the bootstrap; a second bootstrap attempt; no credential bytes are sent after release.
- **Daemon replacement and continuity** (F, U): a changed ID, a missing or different sentinel, a changed endpoint, and a restored data root each give `unknown`, never release. A faithful clone that carries the sentinel is a stated limit, not a passing case.
- **Node identity** (U, injected layers): a copied `node.json` (new inode), another host UUID or another OS installation is refused; reprovisioning leaves old attempts bound to the old binding.
- **Seal race** (F): two processes released together by a barrier; exactly one seal is written and the other operation is refused.
- **Roles and identity** (U): a second role or attempt registered in one process → `role_conflict`; a process registered as controller that is also registered as verifier, or for another attempt, is never signalled (`lock_owner_unidentified`); `run.py` spawns one controller process per attempt (process spy).
- **Store rollback** (U, F): a store restored from a backup while `ops.journal` remains → `store_corrupted` naming the journal entry; untracked running labelled containers refuse new attempts on the runtime, accepted only after they exit, and nothing is deleted.
- **Tombstone loss** (F): a held tombstone removed externally before a barrier → `tombstone_lost`, neither blocking nor unblocking; after a barrier it is released with `barrier_ref`.
- **Crash after a 201** (U, F): a create whose `confirm` never ran → `removed(id)` citing the journal's 2xx id → `released`, never `never_created`, never stuck `open`.
- **No release or reassignment while an earlier controller or worker may still act**, asserted across all of the above, on the fake daemon and on real Docker (Linux CI and macOS Lima).

## `reconcile_attempt` algorithm (`plan.md §8.10`)

Runs as the verifier role, under the verifier deadline D_v:

1. Check the node binding and that the runtime is not retired; check D_v (sleep-inclusive).
2. Take `ops.lock` (at most T_v). An identified holder that is the attempt's verified `controller` may be terminated (item 5) and the lock re-acquired. An unidentified holder, or one with any other role, gives `lock_owner_unidentified` or `verifier_busy`: stop, and report the uncertainty.
3. Write `seal` (file and directory fsync) if absent, and record `attempt_seals` in a short transaction.
4. For each obligation, settle per item 15 in bounded steps: the lock is released between steps, and D_v is checked before each mutation. Reconcile host process groups per item 12.
5. Commit the observations through the inspector protocol (`docs/adr/20261207-managed-resource-obligations.md`). Retire tombstones and quarantined volumes only on barriers (item 16).
6. Report per obligation: finding, new state and remaining uncertainty.

`inspect_attempt` and `doctor` run the same observations read-only: they take no lock, write no seal, create no tombstone and make no Docker mutation.

## Amended 2026-12-09 (final implementation)

- **One sealing protocol (plan 19 A2).** For an attempt with managed-resource obligations the only sealer is `reconcile.reconcile_attempt`: seal file under `ops.lock`, then the `attempt_seals` row. Store `recover` and store `reconcile_attempt` return a read-only `requires_worker_reconciliation` report and seal nothing. A crash between the seal file and the row is recovered: an adopted seal file with a lost anchor gets `seal.written{adopted:true}`; a legacy store-only seal with no seal file stays refused (`seal_not_adoptable`).
- **Leases.** The lease is re-read inside the state-transition transaction and again, through the store's read-only report, under `ops.lock` at the seal step (the two are separate transactions). A lease with no expiry counts as active, and missing or incomplete lease evidence never authorizes reassignment. An active lease is refused (`capability_unavailable`, reason `lease_active`) unless the caller passes `take_over_active_lease`; the override is recorded in the seal file and the journal anchor, fencing, verified termination and reconciliation still apply, it never permits immediate reassignment, and recovery never falls back to it. WF-009 and WF-010 provide the authorization.
- **Journal.** Every `may_execute` is fsynced before the first request byte (`F_FULLFSYNC` on macOS) and a failed append marks nothing as sent. Journals refuse new records past `MAX_JOURNAL - 1 MiB` (`fs_unsafe_path`, reason `journal_full`; closing records may use the reserve); an own-attempt journal grown externally fails explicitly (`too_large`), nothing is truncated. An unreadable journal always blocks the affected attempt (`lock_owner_unidentified` names it); no mtime-based exclusion remains. The public `Fence.journal_event` accepts only `adopted` and `barrier.canary` with exact fields stamped by the fence, and `read_journal_locked` is the verifier's read; a guarded call with no continuity hook is `unverifiable` (`no_continuity_hook`).
- **Staged cancellation and host groups.** Cancellation is a durable request ledger acted on by the controller (see `20261207-execution-backend-abstraction.md`). For the `host` backend the recorded object id is `hpg1/<boot>/<pid>/<start>` and the leader identity and (pid, start time) pairs are in an owner-only `<attempt>/cancel/tree.json` that the verifier adopts after a crash. The verifier signals a live group once with an identity-verified SIGKILL of the group and re-verifies; a survivor is `unknown`, with no retry loop. A host obligation open with no recorded identity is `inconclusive`, never `never_sent`. There is no host canary: the pairs witness plus a session scan are the verification, and a changed boot session is the barrier. A child that escapes and a worker that exits within one 5 s snapshot slice are missed; a crash before the first snapshot leaves only the leader and the session scan (an undetected `setsid` escape, stated).
- **Epoch and continuity** are as in `20261207-container-backend-profile.md` and `docs/adr/20261209-tombstone-quiescence-and-barriers.md`; `Runtime.check_continuity` also treats a client whose endpoint allowlist or trusted group differs from the recorded one as `endpoint_changed`.
- **Residuals added by the implementation** (plan 15, 19): volume DELETE has no conditional form (labels are re-read just before it; a swap in that window remains); `killpg` takes a number (with a pidfd the window is two syscalls, without one, on macOS, it runs from the identity re-read to `killpg`); a crash between a tombstone create's `may_execute` and its outcome leaves that tombstone `open` forever, non-blocking and never wrongly `unused`; one unexplained ~36-minute hang of the dockerapi suite under heavy parallel load was seen once and not reproduced in ~1000 runs (a 900 s watchdog dumps all threads if it recurs).

**Real-runtime verification status (2026-12-09).** The library suites run against a fake Engine API server, real `git` and real processes. Real-daemon evidence so far: the T14 suite (`wellforge-plugin/scripts/tests/forgeworker-docker.test.py`) ran 193 passed / 0 failed on a macOS Lima rootless instance, ran against Docker Desktop (development-only; it proves nothing about the reference profiles) and ran against local Docker-in-Docker stand-ins. The two mandatory CI jobs `forgeworker-docker-rootful` and `forgeworker-docker-rootless` passed in GitHub Actions run 48285329759 (commit a6bb2fb): rootless dockerd as the runner user, Docker 29.10.1, 193 passed / 0 failed; rootful dockerd, Docker 28.0.4, 193 passed / 0 failed, its socket accepted through the plan 19.2 trusted group (peer uid 0, pid 1: systemd socket activation); the epoch canary exits 137 on a graceful stop and 255 on a hard stop on both. Docker Desktop is development-only and the Docker-in-Docker runs are local stand-ins; neither is CI evidence. There is no macOS CI run (the Lima rootless 193/0 run is the per-release checklist), and no CI run covers WF-008B provisioning. The macOS Lima checklist (`docs/WORKER-ISOLATION-MACOS-CHECKLIST.md`) is run per release.

## History

- **2026-12-09 - rewritten to the final code (T15).** Aligned to plan 19: the single sealing protocol, lease semantics, the takeover override, journal limits, host-group verification and the macOS boot-session source.
- **2026-12-07 — aligned to the fourth-review amendments.** Barrier (b) uses the barrier canary observed after the controller is verified dead (journaled `barrier.canary`), not the canary current at the `may_execute`; one role and one attempt per process (`role_conflict`), a dedicated controller process per attempt, and a verifier that never signals a process registered with another role or attempt; `tombstone_lost` and the no-prune rule added to settlement; store-rollback detection and the untracked-container refusal added; tests added for each.
- **2026-12-07 — aligned to the consistency-pass plan.** Lease read changed to a refusal gate (a failed or negative read refuses; the seal is the fence); `node_boot_session` and `daemon_epoch` terms, `creation_daemon_epoch` and the `epoch_changed` start refusal; macOS deadlines on `CLOCK_MONOTONIC` (`CLOCK_MONOTONIC_RAW` removed); network tombstone defined (`Internal: true`, unattached, 409 by `GET /networks?filters=name=`); nonce adoption added as the first settlement step; `never_sent` excludes volumes; barrier (a) reboot and barrier (b) dead controller plus canary 255 restated, with 143 and 137 removed as barriers; read operations extended with `GET /system/df` and `GET /networks?filters=`; the four open points closed by the plan (network tombstone, macOS clock, exit code 143, barrier for volume `never_created`) and removed; line citations removed.
- **2026-12-07, plan revision 2, R2** (`specs/20261207-workspace-isolation/plan-history.md` L367–407; first version of this ADR). Lock and seal, with `started` and outcome lines around each Docker call; a `sent` line to record non-delivery; a verifier that answered `unknown` on lock timeout; a lease check under the lock. Superseded by the entries below.
- **2026-12-07, first review** (`specs/20261207-workspace-isolation/design-review.md`, F3: a stale holder can create and start after recovery decided the create `not_done`; F13: nothing serializes cancel, handoff and cleanup on one attempt). These are the reasons for the lock and seal.
- **2026-12-07, second review** (`specs/20261207-workspace-isolation/design-rereview.md`, F3, `:22-28`): a `sent` line is unimplementable with the Docker CLI and is not proof of non-delivery (Option G); `ops.lock` is replaceable by path (item 2); a stdin and attach stream held for the worker's lifetime or released before the write (items 10, 11); `docker cp`, exec and quarantine import not fenced (item 7); the verifier abandoned at 30 s by `_guarded` (`recovery.py:17,67,192`), which is the reason for the T_v and D_v ordering (item 13); no session probe. The daemon ID is a copyable file (F5, `:35-37`).
- **2026-12-07, plan revision 3, Q3** (`plan-history.md` L631–667; decisions D6, `spec.md` L526–535). The per-operation table; `may_execute` before each request; outcomes `ok|error|unknown`; no lifetime hold; the bootstrap as one bounded hold; lock identity with `fstat` against `stat`; the holder's pid, start time and node id journaled per acquisition; timeouts ordered T_op, T_boot < T_v < `probe_timeout_s`. The Q3 wording that a container starts only if its recorded `boot_id` equals the current one is withdrawn (Option I).
- **2026-12-07, plan revision 3, Q4** (`plan-history.md` L668–682; D7, `spec.md` L537–542). Node and daemon continuity with a guest `boot_id`, read through a helper container, and a sentinel. The helper container had no obligation and the `boot_id` gate was wrong (Option I). Replaced by the epoch canary (item 14) and the identity layers (item 18).
- **2026-12-07, third review** (`specs/20261207-workspace-isolation/design-review-3.md`, F3 and F5). F3: the wall-clock settlement window `T_settle` lets a sleep or wake produce a false `never_created` and an untracked orphan; a verifier can kill a verifier; children survive a pid kill, so process groups are needed; a frozen controller is not dead. F5: a daemon restart without a VM reboot keeps `boot_id`; the daemon ID is copyable; a helper container was created without an obligation; `T_boot` was not validated against the lease margin. Option H is rejected and the barrier rule (item 16) replaces it; Option I is rejected; roles (item 5) and process identity (item 5) are added; timeouts are validated (item 13).
- **2026-12-07, decisions M1–M9** (`spec.md` L551–579). M4 (node identity) and M5 (process model and quiescence) are the decisions this ADR's items 5, 14–20 implement; the tombstone and barrier rules are M5. E12 evidence is `feasibility.md` L1015–1091.
- **2026-12-07, consolidation** (this revision, from `plan.md` §8). The `T_settle` settlement window, the `boot_id` start gate, the helper container, the `sent` line and the "verified removed by time" phrasing are withdrawn from the body. Earlier versions and the superseded text are in `plan-history.md`; the review files above are historical evidence and are not normative.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
