---
id: 20261206
slug: durable-run-state
status: draft
rigor: production
created: 2026-12-06
---

# Durable run state and recovery (WF-007)

## Problem

Nothing in WellForge holds run state that survives the process that produced it. A run trace
(`.forge/runs/<run_id>.json`, `wellforge-run/v3`) is written once, by the model following prose
in a command, at the end of the run; there is no schema file, no atomic write, no lock, and no
record of a run that is still going (`skills/observability/SKILL.md:42-89`; no `flock`/temp+rename
anywhere in the repo). The SubagentStop hook appends to `.forge/runs/.events.jsonl` with a bare
`>>` and no dedupe (`hooks/scripts/trace-subagent.sh:136-149`). `run_id` is a convention with no
generator. There are no execution task ids, leases, idempotency keys or "in flight" state; the
WF-005 runtime lifecycle (`pending → running → terminal`) exists only in the in-memory fake
adapter.

So a crash between "an agent was dispatched" and "the trace was written" loses the fact that
anything ran; a restarted session cannot tell a finished task from an abandoned one; two
processes can both believe they own the same work; and a retried step can repeat an effect
(a commit, a dispatch) that already happened. WF-005 named the missing pieces and fixed where
they attach — persistence keyed by (`execution_id`, `seq`), and a control plane that reconciles
an execution with a `session_started` and no `session_ended` without inventing a terminal
(`adapters/runtime/README.md:97-112`, `adapters/contract/CONTRACT.md:482-487`) — and built none
of them. WF-009 (the scheduler) needs them to exist before it can be built safely.

WF-007 builds the durable state and recovery **primitives** — a local, transactional store, the
identities and lifecycles it records, leases with fencing, idempotency, reconciliation, and
deterministic exports — as a library with a thin CLI. It schedules nothing, retries nothing and
integrates with no existing command.

## Identities (used throughout)

| Identity | What it names | Issued by | Form (finalized in the plan) |
|---|---|---|---|
| feature | a spec directory | `/wellforge:spec` (existing) | `<YYYYMMDD>-<slug>` — unchanged |
| run | one invocation working on one feature against one compiled plan | the store | today's `<UTC ts>-<command>-<feature>` plus a random suffix |
| task | one unit of work inside a run | the caller (WF-009), validated by the store | `<run_id>/<step-or-task ref>` — a compiled-plan step id or a `tasks.md` T-id |
| attempt | one try at a task | the store | a stable opaque id **and** a per-task sequence number |
| execution | one harness execution | the runtime adapter (WF-005) | `execution_id`, bound to exactly one attempt |
| harness session | the harness conversation an execution ran in | the runtime adapter | `session_id` (WF-005) |
| event | one journal entry | the store; runtime events keep their WF-005 identity | store: monotonically increasing per store; runtime: (`execution_id`, `seq`) |
| external effect | one intended action outside the store (a commit, a dispatch, a file write) | the caller | a stable `effect_id`, distinct from every other identity |
| request | one state-changing call to the store | the caller | a stable `request_id` plus a canonical payload fingerprint |

## User stories

### US-1: Every native run is bound to one immutable plan
As a scheduler author, I want each run tied to the exact compiled plan it was started from, so
that recovery can never continue a run under a different pipeline.

**Acceptance criteria:**
- AC-1.1: Creating a native run requires a compiled plan (`workflow-plan/0.1`,
  `config/workflows/compiled/<tier>.plan.json`); the store records its `plan_sha256`, tier and
  definition provenance, and refuses a plan that fails `workflow.py` validation or whose
  recorded hash does not match its content.
- AC-1.2: The plan binding is immutable: no operation changes a run's plan or hash. Recovery
  of a run whose plan file now hashes differently (or is missing) reports
  `plan_mismatch` and moves the run to `recovery_required`; it never silently adopts the new
  plan.
- AC-1.3: A task whose reference is a plan step id must name a step that exists in the bound
  plan; an unknown step is refused.
- AC-1.4: Run ids keep today's `<UTC ts>-<command>-<feature>` shape so existing readers and
  filenames keep working, plus enough randomness that two runs created in the same second for
  the same feature and command do not collide (tested by creating them concurrently).

### US-2: A local, transactional state store
As a maintainer, I want run state in one local SQLite database whose every state change and the
event recording it commit together, so that a crash can never leave state and journal
disagreeing.

**Acceptance criteria:**
- AC-2.1: The store is standard-library `sqlite3`; no server, daemon or network component.
  Every state-changing operation runs in one transaction that writes the materialized state and
  appends its journal event(s); either both are durable or neither is.
- AC-2.2: The journal is append-only: no operation updates or deletes a journal row (enforced in
  the database, e.g. triggers, and tested by attempting it).
- AC-2.3: Uniqueness and integrity are database constraints, not application checks only:
  run id, attempt id, (`task`, attempt sequence), (`execution_id`, `seq`), `request_id`,
  `effect_id`, and foreign keys between run → task → attempt → execution.
- AC-2.4: The database carries a schema version; opening a store with an older version runs
  ordered, idempotent migrations in a transaction; a newer version than the code knows is
  refused with a clear error and no write.
- AC-2.5: Location and identity (decided in the plan's ADR, see "Decisions"): the ADR states
  repository identity, workspace (worktree) identity, where the store lives, how git worktrees
  of one repository share or separate it, how two repositories are isolated, local concurrency
  (several processes on one host), and the filesystem assumptions (local disk; behaviour on
  network filesystems). Tests prove the chosen worktree behaviour and cross-repository
  isolation.
- AC-2.6: The database and its temporary files (`-wal`, `-shm`, `-journal`) are never committed:
  they are outside the work tree or excluded by `.gitignore`, in this repo and in what the
  template ships; a test asserts it.
- AC-2.7: The ADR documents durability (synchronous mode and what survives power loss vs process
  crash), concurrency (what is serialized, timeouts), backup (a consistent copy while in use)
  and recovery guarantees, and their limitations.

### US-3: Separate, validated lifecycles
As a maintainer, I want feature, run, task and attempt states kept apart and every transition
validated, so that no execution fact can masquerade as a feature fact or vice versa.

**Acceptance criteria:**
- AC-3.1: The store never reads or writes spec frontmatter. Feature status stays in `spec.md`
  and `done` stays with `/wellforge:done`; a test asserts no code path in the subsystem writes
  under `specs/`.
- AC-3.2: Run, task and attempt each have a closed state set with an explicit transition table;
  an illegal transition is refused with `invalid_transition` and changes nothing. The plan fixes
  the sets; at minimum:
  - task (logical): `pending`, `claimed`, `running`, `succeeded`, `failed`, `cancelled`,
    `recovery_required`, `needs_human`, `ready` (eligible for a new attempt after
    reconciliation);
  - attempt (one try): `claimed`, `running`, `succeeded`, `failed`, `cancelled`, `abandoned`,
    `lost`;
  - run: `open`, `recovery_required`, `needs_human`, `closed` (with a result).
- AC-3.3: `recovery_required` and `needs_human` are states with entry reasons from a closed
  set, and their exits are transitions — never free-text annotations on another state.
- AC-3.4: An attempt's terminal from the harness is recorded only from an adapter-sourced
  `session_ended` (WF-005). `lost` is a reconciliation outcome with a reason, meaning the
  execution can neither be observed to completion nor recovered; the store never writes a
  harness terminal it did not receive.
- AC-3.5: A failed attempt is never deleted or overwritten by a later one; the task keeps every
  attempt in order.

### US-4: Leases with fencing
As a scheduler author, I want ownership of a task to be a renewable lease checked with a
fencing token, so that a slow or stale worker cannot overwrite the state of the one that
replaced it.

**Acceptance criteria:**
- AC-4.1: Claiming a task grants a lease: holder identity, UTC acquisition and expiry
  timestamps, and a fencing token strictly greater than every token previously issued for that
  task. Default duration 15 minutes, configurable per claim; renewal (heartbeat) extends expiry
  and keeps the token.
- AC-4.2: Every mutation by a holder carries its token; the store checks holder and token in the
  same transaction as the mutation and refuses a stale or wrong token with `stale_lease` and no
  change.
- AC-4.3: Expiry does **not** authorize a new attempt. An expired lease moves the task to
  `recovery_required` (reason `lease_expired`); only reconciliation (US-6) can make it `ready`.
- AC-4.4: A worker whose lease expired while it was still alive is refused on its next
  mutation (heartbeat, completion, effect confirmation) once ownership has changed; tested with
  two live processes.
- AC-4.5: Time comes from an injectable clock; tests do not sleep.
- AC-4.6: The ADR states that fencing protects store operations only — not filesystem writes,
  commits or other external effects a stale worker may still perform — and that stronger worker
  isolation is WF-008.

### US-5: Three kinds of idempotency, kept apart
As a scheduler author, I want duplicate deliveries to be harmless and conflicting reuse to be
loud, so that a retry after a crash never duplicates an effect.

**Acceptance criteria:**
- AC-5.1 (runtime events): an event is identified by WF-005's (`execution_id`, `seq`).
  Ingesting the same event twice records it once; the same key with a different payload is
  `conflict`; `seq` must be strictly increasing per execution, and nothing after a recorded
  terminal is accepted as a terminal (WF-005 "first terminal wins").
- AC-5.2 (requests): every state-changing call carries a `request_id`; the store keeps it with a
  canonical fingerprint of the payload and the recorded result. A repeat with the same id and
  payload returns the recorded result and changes nothing; the same id with a different
  payload is `conflict`.
- AC-5.3 (external effects): before performing an external effect, the caller records an
  intent with a stable `effect_id`, the attempt, the effect kind and a verification descriptor
  (how to tell later whether it happened). Confirmation records the outcome. An `effect_id`
  reused with a different intent is `conflict`.
- AC-5.4: No universal hash of (run, task, attempt, type) is used as an idempotency key; two
  legitimate effects of the same kind in the same attempt are distinct.
- AC-5.5: The documentation claims no exactly-once guarantee for external effects: the store
  guarantees at-most-once *recording* and makes an unresolved intent visible; whether the effect
  itself happened is established only by its verification.

### US-6: Reconciliation after a crash or an expired lease
As a maintainer, I want a recovery pass that looks at what was in flight and decides, from
evidence, what is safe — and hands the rest to a human — so that recovery never guesses.

**Acceptance criteria:**
- AC-6.1: Recovery finds every task in `claimed`/`running` with an expired lease, every attempt
  whose execution has a `session_started` and no `session_ended`, and every effect intent with
  no confirmation.
- AC-6.2: For an execution, recovery asks the caller-supplied runtime adapter (WF-005
  interface; tests use the fake) whether the session is still active or resumable; it records
  the answer as evidence. It never calls `cancel()` on its own initiative and never resumes
  anything — it only classifies and records.
- AC-6.3: For an effect intent, recovery runs its verification descriptor through a
  caller-supplied verifier: confirmed happened → recorded; confirmed not happened → recorded;
  unverifiable or inconclusive → the task moves to `needs_human` (reason
  `effect_outcome_unknown`) and is not made `ready`.
- AC-6.4: A task becomes `ready` only when its previous attempt is resolved (terminal observed,
  or `lost`/`abandoned` with evidence) and it has no unresolved effect intent. Recovery never
  creates an attempt; WF-009 decides whether and when to retry.
- AC-6.5: Recovery is idempotent: running it twice over the same state produces no further
  changes and no duplicate events.
- AC-6.6: Human resolution of `needs_human` is an explicit transition carrying who resolved it
  and the decision; there is no automatic exit.

### US-7: Deterministic replay and exports
As a maintainer, I want the journal to be the history and every file view of it to be derived
and reproducible, so that audit artifacts can be committed without becoming a second source
of truth.

**Acceptance criteria:**
- AC-7.1: Replaying a run's journal from empty reproduces its materialized state exactly
  (compared field by field); a test corrupts the materialized tables, replays, and gets the
  original back.
- AC-7.2: `export` writes a deterministic JSONL journal for a run (stable key order, stable
  event order, no wall-clock or host data not already in the events): exporting twice gives
  identical bytes.
- AC-7.3: `export --trace` writes a `wellforge-run/v3` trace that today's `run-report.py`
  accepts and `forge-state.py` reads with unchanged behaviour (same verdicts, same done gate)
  — tested by feeding the export to both.
- AC-7.4: Exports are derived: the store never reads them back as state; editing an export
  changes nothing; the export header names the store schema version and the run.
- AC-7.5: The v3 export preserves failed-evaluation history and human-authorized fix-round
  extensions (who, when, scope) without collapsing them into the latest verdict — the WF-006
  history (5 rounds against a cap of 2, eval attempts FAIL 72.7 → PASS 84.5 → PASS 88.2 →
  PASS 86.4, a reopen by revert) is a regression fixture. The store records rounds and
  extensions; it does not enforce the cap (WF-010).

### US-8: Historical traces are imported, never reinvented
As a maintainer, I want existing v1/v2/v3 traces brought into the store as clearly historical,
read-only records, so that history is queryable without fabricating what was never recorded.

**Acceptance criteria:**
- AC-8.1: Existing traces keep working exactly as today: `run-report.py` and `forge-state.py`
  behaviour on v1, v2 and v3 traces is unchanged (existing tests stay green, untouched).
- AC-8.2: `import` records a trace as a historical run with provenance: source path, its
  sha256, schema version and import time. It creates no execution events, approvals,
  timestamps or transitions the trace does not contain; absent fields stay absent.
- AC-8.3: Historical runs are distinguishable from native ones in every query and export, and
  refuse every lifecycle mutation.
- AC-8.4: Importing the same file twice is a no-op; importing a different file with the same
  run id is `conflict`. The source file is never modified.
- AC-8.5: Tests cover v1, v2 and v3 fixtures (the existing ones), a malformed trace (refused,
  nothing written) and an unknown schema (refused).
- AC-8.6: Exporting a historical run is not required to reproduce the input byte for byte; it
  carries the original hash so the original can be checked.

### US-9: A library first, a thin CLI, shipped with the plugin
As the WF-009 author, I want to call the store directly from Python, so that a scheduler does
not spawn a process for every transition.

**Acceptance criteria:**
- AC-9.1: The functionality is a Python package inside the plugin with a public API; the CLI
  `forge-run.py` only parses arguments, calls the API and prints JSON; no logic lives only in
  the CLI (a test drives every CLI verb through the API with identical results).
- AC-9.2: Standard library only (plus nothing new); runs on the plugin's supported Python.
- AC-9.3: No existing command, hook or agent changes behaviour; prose commands still write
  their traces as today.
- AC-9.4: The Codex package is regenerated by `adapters/codex/generate.py` (never by hand) and
  its install/drift checks pass.
- AC-9.5: The Groma architecture map covers the new components (via the Groma tool, never by
  editing Groma-owned files).
- AC-9.6: AGENTS.md, docs/FEATURES.md, README, docs/plans/PLAN.md, the site and
  PLUGIN-MIGRATIONS.md are updated; the observability skill points at the store as the durable
  form without changing what commands write today.

### US-10: Crash and concurrency behaviour is proven
As a maintainer, I want the failure cases exercised by real process termination, so that the
guarantees are measured, not asserted.

**Acceptance criteria (deterministic; each in the test suite):**
- AC-10.1: Process killed at the **dispatch** boundary (lease granted, before the execution is
  bound): after restart, state and journal agree, the attempt is resolvable by recovery, and no
  second attempt exists.
- AC-10.2: Process killed at the **completion** boundary (effect performed, confirmation not
  committed): recovery identifies the specific intent, the verifier settles it, and no effect is
  recorded twice; with an inconclusive verifier the task is `needs_human`.
- AC-10.3: Process killed at the **handoff** boundary (task succeeded, next task not yet
  claimed): the succeeded state is durable and the next claim succeeds exactly once.
- AC-10.4: Killed mid-transaction at injected points: never a state row without its event or an
  event without its state.
- AC-10.5: N processes claim the same task concurrently: exactly one lease, the others refused.
- AC-10.6: Duplicate runtime-event ingestion, request-id reuse with a conflicting payload, a
  stale holder completing after ownership changed, and lease expiry with the original worker
  alive — each has a test with the outcomes in US-4/US-5.
- AC-10.7: Recovery of a run whose plan changed on disk reports `plan_mismatch` (US-1).
- AC-10.8: Two git worktrees of one repository, and two separate repositories, behave as the
  ADR states (US-2).
- AC-10.9: The crash tests are deterministic: crash points are injected by name, not by
  timing, and the suite passes repeatedly (run 20 times in the QE pass).

## Decisions (maintainer, 2026-12-06)

| # | Decision | Rejected alternatives | Why |
|---|---|---|---|
| D1 | Primitives only: store, lifecycles, leases, idempotency, reconciliation, exports; library + thin CLI | wiring orchestrate/implement now | a behaviour change to the commands needs its own approved migration; WF-009 is the first real consumer |
| D2 | SQLite (stdlib) as the canonical operational store; git-versioned artifacts are derived exports | append-only JSONL with file locks as the source of truth | transactions, constraints and uniqueness in the database; JSONL kept as a deterministic export |
| D3 | Distinct identities (table above); runs bound to the plan hash; WF-005 (`execution_id`, `seq`) kept | one hash-based id for everything | each identity has a different issuer and lifetime |
| D4 | Feature / run / task / attempt lifecycles separate; `recovery_required` and `needs_human` are states | status annotations | an annotation cannot be validated or queried |
| D5 | Renewable leases + monotonic fencing tokens; expiry → reconciliation, never an automatic new attempt | expiry → immediate reassignment | the original worker may still be alive |
| D6 | Runtime-event dedupe, request idempotency, effect reconciliation as three mechanisms | one hash key | legitimate distinct events share those attributes |
| D7 | Historical imports read-only with provenance; native exports deterministic; v1–v3 behaviour unchanged | rewriting old traces; byte-identical round trips of arbitrary input | never fabricate history |
| D8 | Production rigor, shipped in the plugin, Codex regenerated, Groma updated | adapters/-only package | projects get the plugin, not `adapters/` |

## Guarantees and limitations (stated now, proven by the ACs)

- **Guaranteed:** state and journal commit atomically; constraints hold under concurrent local
  processes; a stale holder cannot mutate store state; duplicate requests and runtime events are
  harmless; recovery never invents a terminal, never creates an attempt and never retries.
- **Not guaranteed:** exactly-once external effects (only recorded intents with verification);
  protection of filesystem writes or commits by a stale worker (WF-008); multi-host or network
  filesystem use (SQLite locking on network filesystems is unreliable — the ADR states what is
  refused or warned); durability beyond what the chosen SQLite synchronous mode provides.

## Follow-ups (backlog, created by this feature)

- WF-009 consumes the library: claims, attempts, retry policy, dispatch, queued-task
  cancellation.
- Integrating the prose commands (orchestrate, implement, eval, promote, spike) with the store,
  replacing hand-written traces by exports — needs its own approved migration.
- WF-008: worker isolation beyond store fencing.
- WF-010: enforcement of the fix-round cap from recorded rounds.

## Non-goals

- Scheduling, queues, concurrency limits, automatic retries, agent selection (WF-009).
- A runtime policy engine, worker isolation, a verification engine (WF-008/WF-010/WF-011).
- A real Claude or Codex runtime adapter (WF-005B/C); tests use the fake adapter.
- A database server, multi-host or distributed execution.
- Changing spec status, the done gate, gate thresholds or what existing commands write.

## Open questions

- [ ] Store location — owner: maintainer. Recommendation for the ADR: one store per
  repository in the git common directory (`$(git rev-parse --git-common-dir)/wellforge/`),
  shared by all worktrees (parallel batches already use worktrees and must see one state),
  each lease and run recording the worktree it came from; a non-git project falls back to a
  gitignored `.forge/state/`. Alternatives for the ADR: per-worktree store; user-level store
  keyed by repository identity.
- [ ] Heartbeat cadence vs the 15-minute default (recommendation: holders renew at a third of
  the duration; documented, not enforced by the store) — owner: maintainer.
- [ ] SQLite synchronous mode (recommendation: WAL + `synchronous=FULL` for the store; the cost
  is measured in the plan) — owner: architect.
