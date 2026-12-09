# 20261207 — Managed-Resource Obligations Are Not Effects; Only Verified State Releases Them

**Date:** 2026-12-07  
**Status:** Accepted (implemented 2026-12-09 for WF-008, T1-T13a; real-runtime CI verification of T14 is pending and is not claimed here)  
**Deciders:** WellForge maintainer (approver of D5 and of the M1–M9 decisions); WF-007 store owner; WF-008 plan owner  
**Project:** wellforge (`specs/20261207-workspace-isolation/`, `wellforge-plugin/scripts/forgerun/`)

---

## Context

WF-008 creates Docker resources (containers, volumes, networks, helper containers) that may hold granted credentials and keep running after the controller that created them has died. An ordinary WF-007 effect records only that an action was performed or not, which is the wrong fact for a resource: recovery needs to know that the resource is verifiably gone and that no stale controller can still act on it (invariants I6, I8, I10 in `spec.md`). The second review showed that a verified-removed flag reusing `effects.done` is defeated by a human `resolve(ready)`, that `needs_human` runs are not revisited by the scan (`wellforge-plugin/scripts/forgerun/recovery.py:160`), and that `close_run` refuses only non-terminal tasks (`store.py:607`), so a run could close over a live, credential-holding container (`design-rereview.md`, F4).

## Decision

We will keep ordinary effects unchanged and record each managed run resource as a **resource obligation** — "this resource may exist and must be verified released before its task is reassigned or its run closed" — in a separate table, `resource_obligations`, added by the WF-007 schema v2 migration (`plan.md §7.1`). The obligation state is changed only by a registered inspector's verified observation, committed under revalidation. It is enforced by SQLite triggers and by five gates (G1–G5) inside the WF-007 write transactions (`plan.md §7.3`, `plan.md §7.4`).

1. **States and legal transitions.** Blocking states: `open`, `held`, `unknown` (for every kind except `tombstone`). Non-blocking, non-terminal: `quarantined` and any `tombstone` obligation. Terminal: `released`, `never_created`, `retired`. The table below is the complete set of legal transitions; every other pair, and every same-state update, is refused by the application and aborted by a trigger.
2. **Who may change state.** No caller ever supplies an outcome, and no `resolve`, administrative end, close or CLI path accepts a state. A WF-008 inspector is registered once per process (`forgerun.obligations.register_inspector`, later calls refused). It observes the daemon and returns **findings**; the store maps a finding to a target state (`plan.md §7.2`), and the trigger re-validates the transition. The inspector never names a state (`plan.md §7.4`).
3. **Commit revalidation.** The observation is committed in one write transaction only if it still applies. It is rejected with `observation_stale` (journaled as `obligation.rejected`, no state change) when: the obligation's revision differs from `based_on_revision`; the node binding is neither current nor the attempt binding; the daemon ID, endpoint or runtime differs from the obligation's; a `Controller` authority fails `_holder_check` or the attempt is sealed; a `Verifier` authority's `seal_id` differs from the `attempt_seals` row; a `created`, `present` or `removed` id differs from a recorded id (where none is recorded, `removed(id)` must cite the create's 2xx `journal_pos`); or the runtime is retired (`plan.md §7.4`). A finding without a registered inspector gives `inspector_unregistered` and changes nothing.
4. **Gates G1–G5** (`plan.md §7.3`, item 4). The API checks them first and returns `resource_obligation_open` with the obligation ids; the triggers are the backstop for every other writer. G6 is not a gate: it is an explicit allowance (below).
   - **G1 claim:** `BEFORE INSERT ON attempts` and `tasks.state → 'claimed'` abort if the task has a blocking **or retired** obligation. Retirement never authorizes a new attempt.
   - **G2 complete:** `attempts.state → succeeded|failed|cancelled` aborts on blocking obligations of the attempt; `tasks.state → succeeded|failed|cancelled` aborts on blocking obligations of the task (covers `complete` and administrative end).
   - **G3 lease release:** a change of `tasks.lease_holder` or `lease_token` aborts on blocking obligations.
   - **G4 ready:** `tasks.state → 'ready'` aborts on blocking **or retired** obligations (covers `recover` and human `resolve(ready)`).
   - **G5 run close:** `runs.state → 'closed'` aborts on blocking obligations in the run (covers `close_run` and `resolve(run, closed)`).
   - **G6 attempt resolution by recovery** (`abandoned`/`lost`) stays allowed. It is an observation about the session, not about resources: it changes no obligation, and it makes no task claimable (G1, G4 still apply).
5. **Schema and triggers** (`plan.md §7.3`, items 1–3, 5). `BEFORE UPDATE` aborts unless `(OLD.state, NEW.state)` is a row of the table below, `NEW.revision = OLD.revision + 1`, and the identity columns are unchanged. `object_id` is set only from NULL (towards `held`, or towards `released` with `ever_held = 1`) and never changed afterwards; `ever_held` never decreases and is 1 whenever `object_id` is set; `released` requires `object_id`; `never_created` and `quarantined` require `ever_held = 0`; `quarantined` requires `kind = 'volume'`; `retired` requires a `runtime_retirements` row; a tombstone `released` requires `barrier_ref`. **Every transition to `never_created` with `kind = 'volume'`, from `open`, `unknown` or `quarantined`, requires `barrier_ref`.** `BEFORE INSERT` requires state `open`, revision 0, no object id, and an `attempt_bindings` row with the same node and runtime; a non-tombstone insert also requires the attempt in `claimed`/`running`, the task in `claimed`/`running`, the run `open` and no `attempt_seals` row for the attempt (`attempt_sealed`); a tombstone insert requires an `attempt_seals` row and `guards` in the same attempt. The five new tables take no deletes, and `BEFORE DELETE` on `tasks`, `runs` and `attempts` aborts while an obligation references them, independent of `PRAGMA foreign_keys`. The journal stays append-only.
6. **Per-write schema revalidation** (`plan.md §7.3`). `_write` reads `PRAGMA user_version` after `BEGIN IMMEDIATE`; a value other than 2 rolls back with `schema_unsupported`. It also reads `PRAGMA schema_version`; if that changed since the last verification, the trigger and table set is re-verified in the same transaction before any write. `doctor` checks the trigger set by name and SQL hash and reports `store_corrupted` if one is missing or altered.
7. **Recovery** (`plan.md §7.5`). `recover` gains an **obligation phase** before its task phases. One read scans every non-terminal obligation of every **native** run (open, waiting and closed) and every task state, including `needs_human` and terminal tasks. Historical runs are reported only. The phase **identifies** the attempts that need worker reconciliation and returns them in a read-only `requires_worker_reconciliation` report; it never seals, kills or removes anything (plan 19 A2): only the worker's `reconcile_attempt` does. Recovery never reopens a run, never changes a run's state or `result`, never mutates a historical run, never resumes and never dispatches. A blocking obligation makes a task `needs_human(resource_unreconciled)` or keeps it `recovery_required(resource_unreconciled)`; `ready` is reached only when G4 agrees.
8. **Verifier and read-only operations** (`plan.md §7.5`). `reconcile_attempt(run_id, attempt_id, *, authorized_by, request_id)` is explicit, authorized and mutating (verifier role): lock, seal, settle, commit observations (`plan.md §8.10`). It works for attempts of open, waiting and closed native runs without reopening them. `inspect_attempt(...)`, `doctor` and `doctor --obligations` are read-only everywhere: no store write, no lock, no seal, no tombstone, no Docker mutation. `doctor --obligations` lists non-terminal obligations across all native runs, closed ones included, and a daemon census of WellForge-labelled objects not known to any store (`untracked`, never deleted).
9. **Runtime retirement** (`plan.md §7.7`). The "Runtime retirement" section below states the mechanism.
10. **Credential exposure records** (`plan.md §7.1`, `plan.md §10.5`). The "Credential exposure records" section below states the mechanism.
11. **Journal.** Events `obligation.opened|observed|rejected`, `attempt.bound`, `attempt.sealed`, `runtime.retired`, `credential.exposed`, each with a replay handler; replay's `MATERIALIZED` view includes the new tables (`plan.md §7.1`).

### Run-state vocabulary (`plan.md`, header "Terms")

- **Waiting** runs are `recovery_required` or `needs_human`.
- **Historical** runs are imported read-only runs only (`historical_readonly`).
- **Native** runs are all others: `open`, waiting and `closed`.

Recovery scans native runs; it reports historical runs and never mutates them.

### State and transition table (`plan.md §7.2`)

`quarantined` is new and minimal: the existence of a resource cannot be decided yet, but it is contained — the attempt is sealed, no controller can act, and every consumer name is tombstoned or its object removed by id, so nothing can run in or mount it. Only a volume whose create outcome is unconcluded can be here (see the quarantine rule, `plan.md §8.8`). A tombstone obligation needs no extra state: it is `held` while the tombstone exists, and `released` only with a barrier.

| From \ to | held | unknown | quarantined | released | never_created | retired |
|---|---|---|---|---|---|---|
| (insert) → `open` | controller (holder check), before the first `may_execute`; verifier for `tombstone` (attempt sealed) | | | | | |
| `open` | finding `created`/`present` (id observed) | `inconclusive` | `contained` (volume only, `plan.md §8.8`) | `removed(id)` citing the journal's 2xx create id (crash before `confirm`; sets `object_id`, `ever_held = 1`) | `never_sent` (no `may_execute` and a seal; kind ≠ volume), `tombstone_established` (container or network), `absent_after_barrier` (volume; `barrier_ref`) | runtime retired |
| `held` | — | `inconclusive` / continuity lost | — | `removed` (404 by id; volume: 404 by name after its single create concluded) | — (ever held) | runtime retired |
| `unknown` | `present` | — | `contained` (volume, never held) | `removed` (recorded object id, or the journal's 2xx id as from `open`) | as from `open` (only if never held; volume with `barrier_ref`) | runtime retired |
| `quarantined` | — | `inconclusive` | — | `present` + `removed` in one observation (object id recorded) | `absent_after_barrier` (`barrier_ref`) | runtime retired |
| terminal | — | — | — | — | — | — |

Every other pair, and every same-state update, is `invalid_transition` (API) and aborted (trigger).

- A volume reaches `never_created` **only with a `barrier_ref`** (`absent_after_barrier`), from `open`, `unknown` or `quarantined`. A consumer container create naming the volume makes Docker create it implicitly, so no journal state of the volume's own create proves absence.
- `never_sent` does not apply to volumes.
- A `removed(id)` from `open` or `unknown` without a recorded object id cites the journal's 2xx create `journal_pos` and sets `object_id` and `ever_held = 1` in the same write (`plan.md §7.2`, `plan.md §7.4`).
- `tombstone` obligations need no extra state: `held` while the tombstone exists; `released` only with a barrier (`plan.md §8.7`).

### Obligation kinds and identity

`resource_obligations(obligation_id PK, run_id, task_id, attempt_id NOT NULL REFERENCES …, node_id, runtime_id, daemon_id, endpoint, kind CHECK IN ('volume','container','network','tombstone','host_process_group'), role, name, nonce, guards NULL REFERENCES resource_obligations, object_id NULL, ever_held INTEGER CHECK IN (0,1), state CHECK IN ('open','held','unknown','quarantined','released','never_created','retired'), barrier_ref NULL, revision INTEGER, evidence TEXT, opened_at, updated_at)`. `object_id` is the container or network id; for a volume it is the name plus `CreatedAt`, recorded at post-create verification. Uniqueness: `UNIQUE(runtime_id, name) WHERE kind <> 'tombstone'`, and `UNIQUE(guards) WHERE kind = 'tombstone'`. The other new tables are `attempt_bindings(attempt_id PK, node_id, node_binding_digest, runtime_id, profile, bound_at)` (`profile` from `node.json`; written once, before the attempt's first obligation), `attempt_seals(attempt_id PK, seal_id, sealed_at, sealed_by, request_id)` (insert-only), `runtime_retirements` (`plan.md §7.7`) and `credential_exposures` (below).

### Credential exposure records (`plan.md §10.5`)

Before any grant is delivered, WF-008 writes one `credential_exposures(exposure_id PK, attempt_id, worker_obligation_id, grant_name, source_kind, declared_lifetime, declared_revocation, scope_note, profile, recorded_at)` row (insert-only). It records names, the source kind, the caller-declared lifetime class `static|expiring`, the declared revocation path, the caller-declared `scope_note` (free text, at most 256 characters, no value) and the node `profile`, and never a value. Exposure records describe delivery, not an uncertain outcome, so they are **non-blocking**. Cancellation, cleanup, retirement and reassignment never resolve, erase or reassign them. Container termination revokes no credential and reverses no external operation the worker performed; WF-008 performs no renewal or revocation (WF-008B/WF-009; governance WF-010).

### Runtime retirement (`plan.md §7.7`)

Retirement is an explicit, non-interactive administrative command run by the control-plane identity (`forge-worker runtime retire <runtime_id> --authorized-by <who> --evidence-class <c> --evidence-ref <ref> --confirm-runtime <runtime_id>`). It is runnable over SSH, with no GUI, TTY or sudo. It requires one of three closed evidence classes, each verified by the control plane itself:

| Evidence class | What the control plane verifies itself |
|---|---|
| `decommissioned_by_control_plane` | it performed the decommission (Lima: delete of the instance it owns; Linux rootless: stop and removal of the data root) and observed that no runtime process exists (process table by uid and executable realpath) and that the recorded persistent-state identity (VM disk, or data-root dev+inode from registration) is absent |
| `state_destroyed_observed` | the same two observations, with the decommission performed by someone else |
| `attested_loss` | nothing observable (lost or destroyed hardware); administrator attestation with a reference, recorded as the weakest class; refused (`retirement_refused`) while the recorded daemon is reachable with the same identity, even with its sentinel missing |

**Insufficient alone (refused):** daemon unreachable, socket missing, changed daemon ID, missing sentinel, elapsed time, a human statement without a class, or `attested_loss` while the recorded daemon is reachable with the same identity (`retirement_refused`). Permission denied, a timeout, socket unavailability, a missing sentinel and an identity mismatch never independently establish permanent loss; the administrative authorization and the decommissioning evidence stay required.

**Effects:** the node ledger marks the runtime `retired` (no further operations except the cleanup below; endpoints refuse `runtime_retired`); every known store gets a `runtime_retirements` row (audit: uid, node binding, `authorized_by`, class, evidence digest, request_id); every non-terminal obligation bound to the runtime moves to `retired`.

**Discharges only** the "may still exist" release requirement for G2 and G5 (administrative task end and run close). Retired obligations are not blocking, so G2 and G5 pass on them.
**Does not:** authorize a new attempt (G1 and G4 refuse retired obligations; the work is re-planned in a new run); resolve ordinary effects; erase credential exposures; count as observed termination.
**Printed in the retirement report and `doctor` as remaining uncertainty:** copies of the runtime (clones, backups, snapshots) may still run resources; workers' external operations with granted credentials may continue or have happened; credentials remain valid until revoked (WF-009/010).

**Cleanup of a retired runtime that still answers** (`plan.md §7.7`). `forge-worker runtime cleanup <runtime_id> --authorized-by <who>` runs as admin under `node.lock` and `rt.lock`. It takes a census of WellForge-labelled objects and removes only objects matched to a recorded obligation: by recorded id, else by that obligation's nonce label (exactly one object carrying the full run, attempt and nonce labels, removed by its id; an ambiguous match is reported and left untouched). Each action is journaled `admin_cleanup` in `rt.journal`. This is administrative cleanup, not observation: it changes no obligation, and it is never release evidence for a non-retired obligation. An `untracked` object, one matched to no recorded obligation, is never deleted by any command.

### Lifecycle of one attempt (`plan.md §7.6`)

bind (`attempt_bindings`) → open obligation → fenced create (`may_execute`) → `confirm` observation (`open → held`) → cancel or exit → termination verified → handoff → removal by id under the lock → `confirm` observation (`held → released`) → `complete` (G2 passes). Any failure leaves obligations blocking until `reconcile_attempt`.

### Inspector-callback verification protocol (`plan.md §7.4`)

```
forgerun.obligations.register_inspector(inspector)       # once per process; later calls refused
forgerun.obligations.open(store, *, holder, token, attempt_id, kind, role, name, nonce, runtime_id)
forgerun.obligations.observe(store, attempt_id, *, mode, authority, request_id)  # -> per-obligation report
inspector.observe(snapshot, *, mode, authority, deadline) -> [Observation]
  snapshot  : obligation rows (with revision), attempt binding, seal row, task fence_counter, holder
  mode      : "confirm" (controller, read-only Docker calls) | "reconcile" (verifier, may seal/settle/remove)
  authority : Controller(holder, token) | Verifier(seal_id, authorized_by)
Observation: obligation_id, based_on_revision, node_binding_digest, runtime_id, daemon_id,
  endpoint, daemon_epoch, finding in {created(id), present(id), removed(id), never_sent(journal_pos),
  tombstone_established(tombstone_obligation_id), contained(consumers), absent_after_barrier(ref),
  inconclusive(reason)}, journal_pos
```

The protocol has three phases: (1) a **read** transaction takes the snapshot; (2) the **inspect** phase runs outside any SQLite transaction, under the verifier deadline (`_guarded`), and in `reconcile` mode settles per `plan.md §8.10`; (3) a **commit** transaction re-reads the rows and applies the revalidation in Decision item 3. The store, not the inspector, maps finding to state, and the trigger re-validates the result.

### Migration and compatibility (`plan.md §13`)

- **Migration:** `MIGRATIONS = [(1, …), (2, V2)]`, `SCHEMA_VERSION = 2`. One `BEGIN IMMEDIATE`: DDL, triggers, `user_version = 2` and the `meta.schema_contract` hash. A crash injected at `mid_migration` rolls back entirely. A v2 client refuses a v3 store with `schema_unsupported`. Existing rows are not rewritten; a v1 store gains empty tables.
- **Released v1 client** (the `forgerun` tree of `plugin-v2.80.0`, run as a subprocess with `python3 -I` from a temporary directory):
  1. v1 opens a v1 store and keeps its connection open; v2 migrates; v1 then attempts claim, complete, `resolve(ready)`, administrative end, `close_run` and `resolve(run, closed)` on tasks and runs with blocking obligations. Each must fail closed (any error, zero state change verified by v2 replay). v1 `recover` may still resolve attempts (`lost`/`abandoned`, G6), but it changes no obligation and makes no task claimable (G1, G4). The test asserts exactly that split.
  2. v1 and v2 concurrent transactions around the migration (barriers, no sleeps): the migration waits on the write lock; v1 read snapshots stay consistent.
  3. Interrupted migration (crash injection): the store is still v1 and fully usable by v1.
  4. v1 reopening a v2 store: `schema_unsupported`.
  5. v1 operations that touch no obligations (ordinary effects, facts, renew) still succeed on a v2 store with no obligations.
- **Direct SQL** (a raw `sqlite3` connection, `foreign_keys` off) attempting every gate and graph violation of `plan.md §7.3`: aborted.
- **Historical runs and ordinary effects:** imported historical runs (read-only triggers) and every existing WF-007 test pass unchanged on v2; replay rebuilds v2 stores, including obligations.
- **Legacy:** v1 stores have no obligations; `doctor --obligations` works on any store.
- **Operational rule:** every node upgrades its plugin before a v2 store is written; nodes share no store (`plan.md §8.9`).

## Failure shape

**What class of mistake this prevents:** a fact about the world that only an observation can establish — "this resource is gone", "nothing is still acting on it" — gets written by a party that did not observe it, or observed it at a time that is no longer the time of the write. Every gate that reads the recorded fact then treats a live resource as settled, and it keeps running. Two variants recur. In the first, a decision (a person's `resolve`, an administrative end, a caller's claimed outcome, an attestation) is written into a field that is meant to hold evidence. In the second, an observation taken on a snapshot is committed after the snapshot stopped describing the world, so the write is true for a state that has already changed.

The symmetric cases are the ones that get missed:

- **Decision and observation:** a human's `resolve`, a caller's outcome, an attestation and an inspector's "released" are four writers of one field; only one of them looked.
- **Read and write:** a status query, a doctor check or an inspection that writes state is a mutation in disguise. A read that finds nothing must not be recorded as "gone".
- **Snapshot and commit:** an observation taken before a revision, a seal or a holder change must not be committed after it. The check belongs in the same transaction as the write.
- **Create and release:** an obligation opened before a mutating request and released after verification is a pair. A release written without the matching inspection has the same fault as a create that was never recorded.
- **Absence:** an empty table in an old store, a missing row, or an unreachable daemon all read as "no resource". None of them is evidence.
- **Administrative end and close:** ending a task, closing a run, or resolving a stuck one is a second writer of the same state. It must check the same obligations a claim checks.
- **Authority and subject:** an authorization or an evidence record names a node, daemon or runtime. Exercised against a different one, it proves nothing about the resource that is actually running.

Recognise it wherever: a gate reads a caller-writable status to decide that a resource can be reassigned, removed or forgotten; a `resolve`, `end`, `close`, `ignore` or retirement can set a field a verifier is supposed to set; a scan skips a state that can still hold a live resource; a commit does not re-check the revision or authority its observation was based on; an unavailable or unidentified daemon is read as "not there"; and a volume is read as absent because a lookup found nothing, rather than because a barrier has passed.

## Options considered

### Option A — Separate obligation table, inspector-observed transitions, gates and triggers in the WF-007 store (chosen; `plan.md §7`)

Obligations stay out of effect semantics. The store enforces the transition table and the gates in the same transaction as the decision they guard; the inspector supplies observations and never states.

**Pros:**
- A task cannot be reassigned, and a run cannot be closed, while a resource it created may still run and hold credentials.
- Released v1 clients and direct SQL are stopped by the database, not only by the API.
- Ordinary effect history, journals and tests keep their meaning.

**Cons:**
- Two concepts (effects and obligations) with different gates; reviewers must check which one a new external operation belongs to.
- Liveness depends on a reachable daemon and a verifier. An unavailable daemon keeps the task blocked.
- The trigger set is a backstop, not protection against a principal with unrestricted database or schema access (`plan.md §2`, M1).

### Option B — Overload `effects.done` to mean "verified removed" (rejected)

**Pros:** no new table; one gate and one state machine for all external work.

**Cons:** `done` answers "did the action happen?" for ordinary effects, and `resolve(ready)` accepts `done` for any effect. The truthful answer to "did the create happen?" is `done`, so a human reassigns the task while the container still runs.

**Rejected:** one status word cannot carry two meanings, and the second meaning would be written by the same human path that writes the first.

### Option C — A person decides resource state (`resolve` sets `released` or `never_created`) (rejected)

**Pros:** a person can always unblock a stuck task without a verifier.

**Cons:** a decision is not evidence that a resource is gone. A person who believes a container was removed, but was not, produces a release that later reassigns a live container.

**Rejected:** human decisions may authorize reconciliation, termination or cleanup, but never fabricate evidence of removal or termination (`plan.md §7.4`). Retirement is the only human-attested path, and it discharges only the G2/G5 release requirement (`plan.md §7.7`).

### Option D — Procedure-only rule ("do not resolve or close while resources exist") (rejected)

**Pros:** no code change.

**Cons:** the store accepts the transitions, so the rule holds only while people follow it. The failure occurs after a crash, under pressure.

**Rejected:** the gate must be enforced in the transaction that makes the transition, not in a runbook.

### Option E — A global coordinator tracks all obligations (rejected)

**Pros:** one place to see every resource across runs.

**Cons:** the gates must read the same rows, in the same transaction, as `claim`, `complete` and `close_run`. A coordinator outside the store is a second writer that can disagree about whether a task may be claimed. Each Mac is a separate node with its own store (`plan.md §8.9`); cross-node coordination is WF-016.

**Rejected:** it moves the gate out of the transaction it must share.

### Option F — API-only gates (rejected)

**Pros:** no triggers, no schema change beyond the table; simpler migration.

**Cons:** a long-lived v1 client, opened before the migration, bypasses every gate, because the schema version is checked only at open. Direct SQL bypasses the API entirely.

**Rejected** (`design-review-3.md`, F4, PROVEN). The triggers are the backstop for every writer, with a per-write schema check (Decision items 5 and 6).

### Option G — Caller-supplied outcomes (`verify(…, inspection result)`) (rejected)

**Pros:** one function call; the caller already has the inspection result.

**Cons:** the result is data, forgeable by any process running as the control-plane identity. It is evidence about nothing the store can check.

**Rejected** (`design-review-3.md`, F4, PROVEN). No API accepts an outcome; the store maps only findings that come from a registered inspector and are revalidated at commit (`plan.md §7.4`).

### Option H — Time-based settlement (rejected)

**Pros:** no verifier needed; a stuck obligation eventually clears.

**Cons:** elapsed time is not evidence about a resource. A sleeping host or a paused controller can make a wall-clock window elapse while the earlier request is still able to execute, which yields a false `never_created` and an untracked orphan (`design-review-3.md`, F3).

**Rejected:** no time window releases an obligation or proves `never_created`. Settlement is by observation, or by a barrier (`plan.md §8.7`, ADR-fence).

## Consequences

**Positive:**
- A task cannot be reassigned, and a run cannot be closed, while a resource it created may still hold credentials. The gate sits in the same transaction as the decision.
- A person can see which resource blocks progress (`resource_obligation_open` with the obligation ids) and can ask for reconciliation, but cannot make the store believe a resource is gone.
- Ordinary effect semantics and history are unchanged.
- Native runs in every state (open, waiting, closed) are scanned, and reconciled when authorized, without being reopened (M9). A `plan_corrupted` or closed run therefore cannot keep a live worker unverified.

**Negative / trade-offs:**
- Two concepts exist in WF-007 (effects and obligations) with different gates.
- Recovery changes behaviour (approved at checkpoint 1): for an attempt that has managed-resource obligations, `recover` no longer seals it; it reports `requires_worker_reconciliation`, and the worker's authorized `reconcile_attempt` seals, kills and removes. Historical runs and ordinary effects keep their WF-007 behaviour.
- An unavailable daemon, or an `unknown` that persists, keeps tasks and runs blocked. This is deliberate and visible; it is not released by time or by a human.
- Every obligation-bearing task needs WF-008 installed to be unblocked automatically.

**Risks:**
- **A verifier that answers `unknown` for a long time** keeps tasks and runs blocked. Mitigation: `doctor --obligations`, and reconciliation after the daemon is repaired.
- **An observation copied from another node or daemon** could mark the wrong resource released. Mitigation: revalidation at commit (Decision item 3) and `wrong_node`/`continuity_lost` refusals (`plan.md §8.9`).
- **A trigger-set change or drop** in a store opened by a raw connection. Mitigation: per-write schema check and `doctor` trigger verification (Decision item 6).
- **A retired runtime's copies** may still run resources. Mitigation: the retirement report states it; WF-008 does not claim to detect block-level clones (`plan.md §8.9`, limits).

## Open points

1. **Resolved by the fourth-review amendments.** `credential_exposures` carries `scope_note` and `profile` (`plan.md §7.1`); the exposure-records section above follows it.

The four inconsistencies this ADR carried at its previous revision are resolved by the consolidated plan and no longer open: a volume `never_created` requires `barrier_ref` from every source state; the v1 `recover` expectation is split (G6 allowed, no obligation changed, no task made claimable); "waiting" and "historical" are defined in the plan's terms; and historical runs are reported only while native runs are scanned.

## Tests that establish the decision (`plan.md §14`)

- **Released v1 client** (U): the `plan.md §13` list, including the split for `recover` (resolve-allowed attempts; no obligation change; no task made claimable).
- **Direct SQL** (U): every gate and graph violation of `plan.md §7.3` aborted, including a volume `never_created` without `barrier_ref` from `open`, `unknown` and `quarantined`.
- **Crash after a 201** (U, F): a create whose `confirm` never ran is settled by `removed(id)` citing the journal's 2xx id → `released` with `object_id` and `ever_held = 1`, never `never_created`, never stuck `open`.
- **Seal at insert** (U, direct SQL): a non-tombstone obligation insert on a sealed attempt → `attempt_sealed`.
- **Human bypass** (U): `resolve(ready)`, administrative end, `close_run`, `resolve(run, closed)`, direct SQL and the v1 client refused; no API accepts an outcome.
- **Inspector protocol** (U): stale revision, wrong node or daemon, controller authority on a sealed attempt, foreign seal id, unregistered or re-registered inspector.
- **Non-open runs** (U, F): obligations in `needs_human`, `recovery_required` and `closed` runs reconciled without reopening; historical runs reported, never mutated; `plan_corrupted` counterexample (`design-review-3.md`, F4).
- **Retirement** (U, F): each insufficient evidence refused; each class audited; claim and ready still refused; exposures and ordinary effects untouched. `attested_loss` while the endpoint answers with the recorded ID and sentinel is refused (`retirement_refused`) and accepted when it is unreachable; `runtime cleanup` on a retired answering runtime removes only matched objects, journals `admin_cleanup` and changes no obligation; an observation on that runtime for a non-retired obligation gives `observation_stale`.
- **Tombstone races, volumes, barriers** (F, D, L): see the ADR `20261207-external-operation-fencing.md` and `plan.md §8.6`–`§8.8`.

## Amended 2026-12-09 (final implementation)

- **Final state set.** Tombstone obligations gain the terminal state `unused` (plan 19 C2), reached from `open` or `unknown` (never from `held`: a held tombstone exists on the daemon, so it was acquired) only with proof, from the fence journal, that the tombstone was not acquired and cannot materialize through an outstanding operation. The evidence finding is `tombstone_unused` with a closed `basis` of `create_refused_name_taken` or `create_never_sent`, `guarded`, `journal_pos`, `operations_concluded: true` and, for the first basis, `conflicting_id`; the guarded obligation must be `released` or `never_created`, never `held` (plan 19.1 N4). The proof is re-read under `ops.lock` (plan 19.1 N2). `unused` is not `removed` and erases no other obligation.
- **Triggers.** Beyond plan 7.3, `ob_unused`, `ob_unused_evidence` and `ob_unused_guard` enforce the above, and BEFORE INSERT/UPDATE replacement guards (abort code `conflict`, SQLite's own `UNIQUE constraint failed` text so a plain duplicate keeps its mapping) hold against `INSERT OR REPLACE`, `UPDATE OR REPLACE` and UPSERT on the five v2 tables, on obligation-carrying `tasks`, `attempts` and `runs` rows, and (round 2, N3) on meta, journal, runtime events, requests, executions, effects, historical runs and terminal attempts, preserving the released v1 client's legitimate UPSERT. **Not guarded:** `plans` (the unchanged WF-007 recovery suite drops all `plans` triggers to damage a plan) and non-obligation `tasks`; a stored plan can still be rewritten with direct database write access, which is outside the M1/M2 threat model. This is an accepted, non-blocking residual.
- **Obligation kinds.** `container`, `volume`, `network`, `tombstone` and, from T13a, `host_process_group` (object id `hpg1/<boot>/<pid>/<start>`; settled only by the host group verdict of `quiesce`). Anonymous volumes are not obligations (no labels): they are removed with their container (`v=1`) and a leftover blocks as `cleanup_incomplete`.
- **Exposure records.** `source_kind` is `env` or `fd`; `declared_revocation` is `<kind>[:<ref>]` with kind in `provider_console|provider_api|expiry|manual|none` and a reference of at most 128 safe characters, screened for secret shapes (plan 19.1 N5): a record that fails screening is refused whole.
- **Development-only v2 databases.** WF-007 schema v2 was never released. A v2 database created before remediation round 2 carries an earlier recorded contract; it is **not** silently treated as upgraded and **not** destroyed: `doctor` and `negotiate` refuse it as `schema_unsupported` with reason `dev_schema_outdated` and leave it untouched. There is no migration machinery for unreleased development schemas; recreate such a store.
- **Lease rule** is `lifecycle.lease_active`: no expiry, or no lease evidence on a claimed or running task, counts as active; `resolve` and `recover` use the same rule.
- **Enforcement mechanism** is the subject of `docs/adr/20261209-obligation-gates-in-sqlite.md`, the inspector protocol of `docs/adr/20261209-inspector-callback-verification.md`, retirement of `docs/adr/20261209-runtime-retirement.md`.

## History

- **2026-12-09 - rewritten to the final code (T15).** Aligned to plan 19: the `unused` state, the replacement guards, the read-only recovery report, the stricter `attested_loss`, host process groups and the treatment of development-only v2 databases.
- **2026-12-07 — aligned to the fourth-review amendments.** `open` and `unknown` → `released` take `removed(id)` with the journal's 2xx create id (crash after 201; sets `object_id`, `ever_held`); the non-tombstone insert checks `attempt_seals`; `profile` added to `attempt_bindings` and `credential_exposures`; `scope_note` added to `credential_exposures` (open point closed); `attested_loss` refused while the runtime answers; cleanup of a retired answering runtime added; `untracked` objects never deleted by any command.
- **2026-12-07 — aligned to the consistency-pass plan.** Five gates (G1–G5) with G6 as an explicit allowance, not a sixth gate; every volume transition to `never_created` requires `barrier_ref` (trigger rule and table); `never_sent` excludes volumes; `absent_after_barrier` and `barrier_ref` added to the `open` and `unknown` rows; v1 `recover` split (may resolve attempts, changes no obligation, makes no task claimable); run-state vocabulary defined (waiting, historical, native); the scan covers native runs and reports historical ones; `daemon_epoch` term used in the observation; the four former open points closed by the plan and removed; the scope-note gap recorded as the remaining open point; line citations removed.
- **2026-12-07, D5 approval in principle** (`specs/20261207-workspace-isolation/spec.md` L512–524). The WF-007 contract extension was approved as a narrow, versioned change. The first version of this ADR recorded obligations with states `open | held | released | never_created | unknown`, and a `verify(...)` API that accepted an inspection result.
- **2026-12-07, first review** (`specs/20261207-workspace-isolation/design-review.md`, F4): WF-007 had no "held resource", so a confirmed create did not block reassignment. This is the reason for obligations.
- **2026-12-07, second review** (`specs/20261207-workspace-isolation/design-rereview.md`, F4, `:29-34`): reusing `done` for "verified removed" was reversed by a human `resolve(ready)`; `needs_human` was a dead end; `close_run` closed over a live container; recovery acted, which is a semantic change to WF-007. Option B and Option C above were rejected on this evidence.
- **2026-12-07, plan revision 3, Q2** (`specs/20261207-workspace-isolation/plan-history.md` L582–630): the transition list, the gates inside the WF-007 transactions and the `verify()` API. The earlier list left `open → released` and `held → never_created` undefined; the literal reading was adopted and is now superseded by §7.2 of the consolidated plan.
- **2026-12-07, third review** (`specs/20261207-workspace-isolation/design-review-3.md`, F4 and the WF-007 amendment row): API-only gates were bypassed by a pre-migration v1 client; `verify()` took forgeable data; non-open runs were never verified (`recovery.py:460-470`); `held → unknown → never_created` was legal and must not be. The third review's list of decisions led to the M1–M9 decisions (`spec.md` L551–579): SQLite enforcement (M1), TCB and inspector (M2), runtime retirement (M3), non-open runs (M9). Options F and G above and the trigger rules in Decision item 5 respond to it.
- **2026-12-07, consolidation** (this revision, from `plan.md` §7): the `verify()` API and the five-state set are withdrawn. Added: `quarantined`, `retired`, the complete transition table, the triggers and gates G1–G6, per-write schema revalidation, the inspector protocol with commit revalidation, recovery over all runs, `reconcile_attempt`, runtime retirement and credential exposures. Earlier versions are in `plan-history.md`; the review files above are historical evidence and are not normative.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
