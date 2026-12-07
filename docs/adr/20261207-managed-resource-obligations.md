# 20261207 — Managed-Resource Obligations Are Not Effects; Only Verified State Releases Them

**Date:** 2026-12-07  
**Status:** Proposed — WF-007 contract amendment v1→v2, approved in principle by the maintainer (D5, 2026-12-07); final approval with the WF-008 plan  
**Deciders:** WellForge maintainer (approver of D5); WF-007 store owner; WF-008 plan owner  
**Project:** wellforge (`specs/20261207-workspace-isolation/`, `wellforge-plugin/scripts/forgerun/`)

---

## Context

WF-008 creates Docker resources (containers, volumes, helpers) that may hold credentials and keep running after the controller that made them has died. Ordinary WF-007 effects (`effects`, states `intended|done|not_done|unknown`) record that an action was performed or not, and that is the wrong fact for a resource: what recovery needs is that the resource is verifiably gone, and that no stale controller can still act on it (I6, I8, I10 at `specs/20261207-workspace-isolation/spec.md:165-175`). The second review showed that reusing `effects.done` for "verified removed" fails: a human `resolve(ready)` accepts `done` for any effect, `needs_human` is never revisited by the scan (`wellforge-plugin/scripts/forgerun/recovery.py:160` selects only `claimed`, `running`, `recovery_required`), and `close_run` refuses only non-terminal tasks (`store.py:607-661`), so a run could close over a live, credential-holding container (`specs/20261207-workspace-isolation/design-rereview.md:29-33`, F4). Decision D5 (`spec.md:512-524`) approved a narrow, versioned extension of the WF-007 contract. Related: `docs/adr/20261207-external-operation-fencing.md`, `docs/adr/20261206-leases-with-fencing-tokens.md`, `docs/adr/20261206-three-idempotency-mechanisms.md`.

## Decision

We will keep ordinary effects exactly as they are, and record each managed run resource as a separate **resource obligation** ("this resource may exist and must be verified released before its task is reassigned or its run closed") in its own table, `resource_obligations`, with states `open | held | released | never_created | unknown`:

1. **Who may change an obligation's state:** only the trusted verification API (`forgerun.obligations.verify(...)`, called by the WF-008 library). Every state change carries a verification record: daemon id, endpoint, node id, inspection result and journal position. A human can never set an obligation state, and no `resolve` path accepts one.
2. **Who may authorize work:** a human (or WF-009 without a human present) may call `reconcile_attempt(run_id, attempt_id, authorized_by, request_id)`. It is mutating (seal → verify → remove → record) and it performs the real verification itself; it does not record a decision.
3. **Read-only operations:** `inspect_attempt(...)` and `doctor` (including `doctor --obligations`) never mutate.
4. **Gates, all inside the existing WF-007 write transactions** (`plan.md:605-613`): `claim` refuses while any obligation of the task, on any attempt, is not `released` or `never_created` (`resource_obligation_open`); `complete` refuses while the attempt has non-terminal obligations; lease release on recovery is not performed while obligations are non-terminal (the lease stays as evidence and the task stays in its waiting state); human `resolve` to `ready`, administrative task end, `close_run` and `resolve(run, closed)` refuse while non-terminal obligations exist (`resource_obligation_open`).
5. **Recovery:** `recover` also scans `needs_human` tasks and terminal tasks or closed runs that still have non-terminal obligations, and invokes the WF-008 verifier for them. Recovery may seal, kill and remove run resources; it never resumes and never dispatches.
6. **Transitions** (`plan.md:595-599`): `open` → `held` (object id observed) → `released` (verified removed) or `never_created` (verified absent on the recorded daemon, with no unresolved `may_execute` left); any non-terminal state → `unknown` when verification is inconclusive; `unknown` → `held`, `released` or `never_created` only by a later verification. `released` and `never_created` are terminal.
7. **Journal:** obligation changes are journal events `obligation.opened|held|released|never_created|unknown`, with replay handlers. The journal stays append-only.
8. **Legacy:** v1 stores gain an empty table; no existing row is rewritten.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a fact about the world that only an observation can establish — "this thing is gone", "nothing is still acting on it" — gets written by something that never looked at the world: a status word that was meant for a different question, a human's decision, or the absence of a record. Once written, every gate that checks the word treats the thing as settled, and the thing keeps running. The mistake is treating a decision or a missing record as evidence about a resource.

This shape is symmetric. **Decision and observation:** a human's "resolve" and a verifier's "released" are two writers of the same field; only one of them looked. **Create and release:** an obligation opened before a mutating request and released after verification is a pair; a release written without the matching inspection is the same fault as a create that was never recorded. **Read and write:** a status query, a doctor check or an inspection that writes state is a mutation in disguise; it must be read-only, and a read that finds nothing must not be recorded as "gone". **Inbound and outbound:** an evidence record accepted from a caller is as weak as the caller; the record must name the node, daemon and endpoint it came from, or it proves nothing about which daemon is holding the resource. **Absence:** an empty table in an old store, a missing row, or a daemon that is unavailable all read as "no resource" and must not; the same error appears wherever a missing record is read as nothing to clean up. **Reused status words:** one value (`done`) answering "the action happened" and "the resource is removed" is the same fault as two keys answering one question; a finished-looking state must not gate reassignment unless it was observed. **Close and reopen:** ending a task or run administratively, or closing a run, is a second writer of the same state and must check the obligations the same way a claim does.

Recognise it wherever a gate reads a caller-writable status to decide that a resource can be reassigned, removed or forgotten; wherever a "resolve", "end", "close" or "ignore" can change a field that a verifier is supposed to set; wherever a scan skips a state that can still hold a live resource; and wherever an unavailable or unidentified daemon is read as "not there".

## Options rejected

The chosen option is the one in Decision: a separate obligation table, observation-only transitions, and gates inside the existing WF-007 transactions.

### Option B — Overload `effects.done` to mean "verified removed" (rejected)

**Pros:** no new table; one gate and one state machine for all external work.

**Cons:** `done` answers "did the action happen?" for ordinary effects, and `resolve(ready)` accepts `done` for any effect. The truthful answer to "did the create happen?" is `done`, so a human reassigns the task while the container still runs (F4, `design-rereview.md:29-33`).

**Rejected** because one status word cannot carry two meanings, and the second meaning would be set by the same human path that already sets the first.

### Option C — Let a human decide resource effects (`resolve` sets `released` or `never_created`) (rejected)

**Pros:** a person can always unblock a stuck task; no verifier is needed for the common case.

**Cons:** the decision is not evidence that the resource is gone. A person who believes a container was removed, but was not, produces a release that later reassigns a live container.

**Rejected** by D5 (`spec.md:512-524`): human decisions may authorize reconciliation, termination or cleanup, but cannot fabricate evidence of removal or termination.

### Option D — A procedure-only rule ("do not resolve or close while resources exist") (rejected)

**Pros:** no code change; the rule is cheap to state in a runbook.

**Cons:** the store accepts the transitions today (F4), so the rule holds only while people follow it. The failure is exactly a procedure assumed to be followed under pressure, after a crash.

**Rejected** because the gate must be enforced in the same transaction as the transition it guards, not in a document.

### Option E — A global coordinator that tracks all obligations (rejected)

**Pros:** one place to see every resource across runs and nodes.

**Cons:** the gates must read the same rows, in the same transaction, as `claim`, `complete` and `close_run` (`plan.md:605`). A coordinator outside the store is a second writer that can disagree with the store about whether a task may be claimed. Each Mac is a separate node with its own store (`plan.md:663-672`); cross-node coordination is WF-016.

**Rejected** because it moves the gate out of the transaction it must share, and it adds a writer the store cannot order.

## Consequences

**Positive:**
- A task cannot be reassigned, and a run cannot be closed, while a resource it created may still be running and holding credentials. The gate is in the same transaction as the decision.
- A person can see exactly which resource blocks progress (`resource_obligation_open`, with the obligation ids) and can ask for reconciliation, but cannot make the store believe the resource is gone.
- Ordinary effect semantics and history are unchanged; existing journals, traces and tests for effects keep their meaning.

**Negative / trade-offs:**
- Two concepts now exist in WF-007 (effects and obligations) with different gates. Reviewers must check which one a new external operation belongs to.
- Liveness depends on the verifier and on a reachable daemon. An unavailable daemon keeps the task blocked; it is not released by time or by a human.
- Every obligation-bearing task needs WF-008 installed to be unblocked automatically.

**Risks:**
- **A verifier that answers `unknown` for a long time** keeps tasks and runs blocked. This is deliberate and visible (`resource_obligation_open`); mitigation is `doctor --obligations` and reconciliation with a repaired daemon.
- **A verification record that is copied from another node or daemon** could mark the wrong resource released. Mitigation: the store checks the node id and daemon id recorded on the obligation match the current node and continuity evidence, and refuses otherwise (`wrong_node`).
- **Obligation transitions are not fully specified** (see Limitations); an implementation that adds an unlisted transition would weaken the gate. Mitigation: transitions are enumerated in one table and tested for every unlisted pair.

## Migration and compatibility

- **Schema v2:** a forward-only migration, `PRAGMA user_version` 1→2, inside one `BEGIN IMMEDIATE` (`wellforge-plugin/scripts/forgerun/migrations.py:116-118` for the ladder; `migrations.py:130-160` for `ensure_schema`). Two openers serialize on the write lock, as in WF-007.
- **New table** `resource_obligations(obligation_id PK, run_id, task_id, attempt_id, node_id, daemon_id, endpoint, kind, scope, nonce, object_id NULL, state CHECK IN ('open','held','released','never_created','unknown'), evidence, opened_at, updated_at)`, plus the journal events above. No existing row is rewritten. A v1 store gains an empty table.
- **Legacy runs:** runs closed before v2 cannot hold WF-008 resources, because WF-008 ships with v2; their obligation set is empty by construction. `doctor --obligations` still lists non-terminal obligations across all runs, closed ones included, so any that exist are identifiable and reconcilable.
- **Old clients refuse v2 stores** with `schema_unsupported` (`store.py:1367-1370`). The migration is one-way: `migrations.py:177-181` states there is no automatic downgrade. Operators upgrade the plugin on every node before a v2 store is written.
- **Replay and export:** obligation events rebuild the table through replay handlers; export reads the schema version from the store (`store.py:1179`), so a v2 export carries its version.
- **Recovery's behaviour changes:** `recover` may seal, kill and remove run resources once the WF-008 verifier is installed. This is a documented semantic change to WF-007, which previously only classified and recorded. Recovery still never resumes a worker and never dispatches an attempt.

## Limitations

- **Status is Proposed.** No code in this repository implements obligations yet. The transitions and gates are approved in principle; the final approval comes with the WF-008 plan.
- **The transition list is incomplete in the source.** `plan.md:595-599` lists `open → held → released|never_created`, "any → unknown", and "unknown → held|released|never_created", but does not state whether `open → released` or `held → never_created` is legal. This ADR takes the list literally: `open` → `held|never_created|unknown`; `held` → `released|unknown`; `unknown` → `held|released|never_created`. Any other pair is refused. The WF-008 plan must confirm this before implementation.
- **The store does not verify daemons.** It checks that a verification record names the current node, daemon and endpoint, and that its journal position is consistent. It cannot establish that the daemon answered truthfully. That trust belongs to the trusted-invocation boundary (D4, `specs/20261207-workspace-isolation/spec.md:504-511`), not to this store.
- **`authorized_by` is a string supplied by the caller.** Proof of authority is WF-009 and WF-010 work; this ADR only ensures that an authorization cannot set state.
- **Ordinary effects are unchanged.** `close_run` can still close over unresolved ordinary effects, as it does today; only obligations are gated. The F4 counterexample about `needs_human` for ordinary effects, and the accepted-ref deadlock on `complete`, are not addressed here.
- **No verifier, no action.** This ADR reads "recovery invokes the WF-008 verifier" as meaning that without a verifier recovery does nothing to an obligation. The plan does not state this explicitly.
- **Unrelated WF-007 decisions are not reopened.** Lease, fencing, idempotency and state-machine decisions stand as recorded in their ADRs.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
