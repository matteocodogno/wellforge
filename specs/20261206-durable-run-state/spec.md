---
id: 20261206
slug: durable-run-state
status: done
approved: 2026-12-06
approved_by: maintainer
rigor: production
created: 2026-12-06
done: 2026-12-06
---

# Durable run state and recovery (WF-007)

> **Amendment (2026-12-11, WF-009 T1):** schema v3 extends this store additively - new tables, three new guarded transitions (task `failed -> ready` by `requeue`, task `ready -> cancelled` by `cancel_queued`, run `recovery_required -> open` by `reopen_run`) and new fact kinds. The transitions and guards defined here are unchanged. See `specs/20261211-headless-runner` (plan 3).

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
  `config/workflows/compiled/<tier>.plan.json`); the store persists the plan's exact bytes
  together with its `plan_sha256`, tier and definition provenance, and refuses a plan that fails
  validation or whose recorded hash does not match its content.
- AC-1.2: The plan binding is immutable: no operation changes a run's stored plan or hash.
  Recovery always uses the run's own stored plan, re-verified against its hash. A change to the
  current workflow definitions or compiled plans on disk after the run started does not, by
  itself, block recovery while the stored plan is present, intact and of a supported plan
  schema. A stored plan that is missing, corrupted (hash mismatch) or of an unsupported plan
  schema, and any request to continue a run under a different plan, move the run to
  `recovery_required` with a distinct reason (`plan_missing`, `plan_corrupted`,
  `plan_unsupported`, `plan_mismatch`); recovery never adopts a different plan.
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
- AC-2.4: The database carries a schema version. Opening an older store runs ordered,
  idempotent migrations inside one write transaction, safe against a second process migrating
  concurrently (one migrates, the other waits and then sees the new version) and against
  interruption (a crash mid-migration leaves the previous version intact and the next open
  migrates again). A store at a newer version than the client knows — e.g. an older plugin in
  another worktree — is refused with `schema_unsupported` and no write; there is no automatic
  downgrade.
- AC-2.5: Location (decided 2026-12-06): one repository-scoped store under the canonical git
  common directory (`<git-common-dir>/wellforge/run-state/`, amended 2026-12-06 by the maintainer: a
  dedicated private subdirectory, because `<git-common-dir>/wellforge/` is shared with `stop-verify.sh`), resolved as an absolute, symlink-resolved
  path independent of the current working directory (any subdirectory or worktree of one
  repository resolves the same file), shared by all worktrees. Runs and leases record the
  repository identity and the worktree they came from. The gitignored `.forge/state/` fallback
  applies only when genuinely outside a git repository.
- AC-2.6: No silent fallback: when the canonical store is inaccessible (permissions, missing
  directory that cannot be created), incompatible (`schema_unsupported`) or corrupted
  (`integrity_check` fails or the file is not a database), every operation fails with a
  distinct error and no other database is opened or created.
- AC-2.7: The store's own directory (`wellforge/run-state/`) is created `0700` and the database
  files `0600` (owner only); the shared parent `wellforge/` keeps whatever mode `stop-verify.sh`
  gives it; looser permissions on the store's own directory or files are reported, not silently
  changed. A database left at the pre-amendment location `<git-common-dir>/wellforge/runstate.sqlite3`
  is detected and reported (`store_relocated`-style refusal), never silently replaced by a second
  store (amended 2026-12-06).
- AC-2.8 (amended 2026-12-06): The database and its temporary files (`-wal`, `-shm`,
  `-journal`, backups) are never committed: under the git common directory they are outside
  every work tree; the `.forge/state/` fallback directory is self-excluding — its
  `.gitignore` containing `*` is created and verified (git reports the path ignored) **before**
  the database is initialized, and a database file already tracked by git is refused
  (`store_tracked`). Templates are not modified. The database, WAL, SHM and backup files get
  owner-only permissions. Tests assert all of it.
- AC-2.9: Every connection applies and then reads back the same settings — WAL journal mode,
  `synchronous=FULL` (and full-fsync where the platform needs it for the same guarantee),
  foreign keys on, a bounded configurable busy timeout — and refuses to proceed if one does not
  hold.
- AC-2.10: No write transaction is held open across an external process, harness call, git
  operation or external effect; the API's shape enforces it (callbacks that perform effects
  run outside transactions) and a test asserts the store is writable by another process while
  a caller performs an effect.
- AC-2.12 (added 2026-12-06): The SQLite library linked into the running Python
  (`sqlite3.sqlite_version`, not the `sqlite3` executable) must be **3.51.3 or later**, the first
  release fixing the WAL-reset corruption bug that affects 3.7.0–3.51.2 with concurrent writers or
  checkpoints (https://www.sqlite.org/wal.html#walreset,
  https://sqlite.org/releaselog/3_51_3.html). An older library fails with `sqlite_unsupported`
  before any file of the store is opened or created; durability settings and journal mode are
  never relaxed to accommodate it. A build with a verified backport is accepted only through an
  explicit, reviewed allowlist entry in code (empty in WF-007).
- AC-2.11: The ADR documents repository and worktree identity, location, local concurrency,
  filesystem assumptions (local disk; network filesystems unsupported), durability (what
  survives a process crash vs power loss, per platform), the measured cost of the chosen
  settings, and safe backup and restore with WAL (SQLite backup API or a checkpointed copy
  with no writer; never copying the main file alone). No backup service is implemented.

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
    reconciliation); `succeeded`, `failed` and `cancelled` are terminal in WF-007 (amended
    2026-12-06) — WF-009 may add an explicit, policy-controlled re-queue transition that creates
    a new attempt; WF-007 implements no retry;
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
  and keeps the token. The recommended heartbeat interval is one third of the duration; the
  future runner owns heartbeat scheduling, the store does not schedule anything.
- AC-4.2: Every mutation by a holder, renewal included, carries its token; the store checks
  holder, token and expiry in the same transaction as the mutation and refuses a stale or wrong
  token with `stale_lease`, and a renewal of an already expired lease with `lease_expired` —
  an expired lease is never silently renewed, even by its previous owner — with no change.
- AC-4.3: Expiry does **not** authorize a new attempt. An expired lease moves the task to
  `recovery_required` (reason `lease_expired`); only reconciliation (US-6) can make it `ready`.
- AC-4.4: A worker whose lease expired while it was still alive is refused on its next
  mutation (heartbeat, completion, effect confirmation) once ownership has changed; tested with
  two live processes.
- AC-4.5: Time comes from an injectable clock; tests do not sleep. Leases use the local wall
  clock in UTC; the ADR states the assumption (one host, one clock; a clock step changes expiry)
  and adds no distributed clock coordination.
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
- AC-6.2 (amended 2026-12-06): For an execution, recovery calls a caller-supplied, read-only
  session probe (the WF-005 interface is unchanged: it has no read-only status query, and
  `resume`/`cancel` are actions). The probe's answer is one of: an observation (`active`,
  `ended`, `not_found`), `unknown`, `unsupported` or `inconclusive`, plus evidence; a probe
  exception or timeout counts as `inconclusive`. Only an observation can resolve an attempt, and
  `not_found` is never by itself proof that the execution terminated safely or produced no
  external effects: effect intents are still resolved separately. Probes run outside database
  transactions; before recording a result, recovery re-verifies in the write transaction that
  the attempt's state, the execution binding and the lease generation are unchanged, and skips
  (reports) the task otherwise. Recovery never resumes, cancels or dispatches anything — it only
  classifies and records.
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
- AC-6.7 (added 2026-12-06 by the maintainer, after eval 2): Recovery may record an expired
  lease on a task of a run that is not `open` (task → `recovery_required(lease_expired)`); this
  records an operational fact only — it never reopens the run, never makes a task eligible for
  dispatch and never creates an attempt. A human may make a task `ready` only while its run is
  `open`; administrative ends (`failed`/`cancelled`) are allowed in any non-closed run; nothing is
  resolved in a closed run.
- AC-6.8 (added 2026-12-06 by the maintainer, after eval 2): Administrative closure of a run in
  `recovery_required` or `needs_human` is allowed only when every task is terminal, `pending` with
  no attempt ever created, or `ready`. Never-executed `pending` tasks are explicitly abandoned by
  the closure (task → `cancelled`, administrative, reason `abandoned_unstarted`). `ready` tasks are
  not changed and are accounted for separately in the closure record with their full attempt
  history. Classification is by actual execution history (a task with any attempt is never
  "unstarted"). Administrative closure never records result `completed` (only `escalated` or
  `partial`), fabricates no harness terminal, erases no attempt, discards no unresolved effect
  intent (they stay recorded and are listed), does not imply a worker stopped, and makes no task
  eligible for execution. Tasks in `claimed`, `running`, `recovery_required` or `needs_human`
  still block it.

### US-7: Deterministic replay and exports
As a maintainer, I want the journal to be the history and every file view of it to be derived
and reproducible, so that audit artifacts can be committed without becoming a second source
of truth.

**Acceptance criteria:**
- AC-7.1: Replaying a run's journal from empty reproduces its materialized state exactly
  (compared field by field); a test corrupts the materialized tables, replays, and gets the
  original back.
- AC-7.2: `export` writes a deterministic JSONL journal for a run (stable key order, stable
  event order, no wall-clock or host data not already in the events), read from one consistent
  database snapshot (a single read transaction), so concurrent writes never produce a torn
  export: exporting the same state twice gives identical bytes.
- AC-7.3: `export --trace` writes a `wellforge-run/v3` trace that today's `run-report.py`
  accepts and `forge-state.py` reads with unchanged behaviour (same verdicts, same done gate)
  — tested by feeding the export to both. A run that is not closed is refused for v3 export
  (`run_open`): an incomplete native run is never presented as a finished trace, and no field
  the v3 format expects is fabricated to fill a gap (absent stays absent).
- AC-7.4: Exports are derived: the store never reads them back as state; editing an export
  changes nothing; the export header names the store schema version and the run. Exports are
  published atomically (temporary file in the target directory, fsync, rename); an interrupted
  export leaves either the previous file or none, never a partial one, never touches
  operational state, and is regenerated by running the export again.
- AC-7.5: The v3 export preserves failed-evaluation history and human-authorized fix-round
  extensions (who, when, scope) without collapsing them into the latest verdict — the WF-006
  history (5 rounds against a cap of 2, eval attempts FAIL 72.7 → PASS 84.5 → PASS 88.2 →
  PASS 86.4, a reopen by revert) is a regression fixture, imported and exported without being
  normalized or rewritten. The store records rounds and extensions as data; it does not enforce
  the cap (WF-010) and does not authenticate who authorized them (an authorization is a recorded
  claim, not a verified approval).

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
- AC-9.2: Standard library only, no new dependency; the effective runtime prerequisite is a
  Python whose linked SQLite satisfies AC-2.12 (measured 2026-12-06: mise/uv-managed Python
  ≥ 3.12 link 3.54.1; macOS system Python 3.9.6 links 3.51.0, Debian/Ubuntu distribution
  Pythons 3.46.1 — unsupported, refused explicitly). CI runs the suites on a managed Python.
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
- AC-10.7: Plan identity during recovery (US-1): after the workflow definitions and compiled
  plans on disk change, a run recovers using its stored original plan; a stored plan that is
  removed, corrupted or of an unsupported schema yields the matching `recovery_required`
  reason; a request to switch plans yields `plan_mismatch`.
- AC-10.8: Two git worktrees of one repository share one store, resolved from any
  subdirectory; two separate repositories never share one (US-2).
- AC-10.9: Schema and storage failures (US-2): an older client opening a newer store gets
  `schema_unsupported` and writes nothing; a process killed mid-migration leaves the old version
  intact and the next open completes it; two processes opening an old store concurrently
  migrate it once; an inaccessible or corrupted canonical store fails every operation and no
  fallback database is created.
- AC-10.10: Export failures (US-7): a process killed mid-export leaves no partial file and
  operational state unchanged, and re-running the export reproduces the expected bytes; an
  export taken while another process writes is internally consistent (matches replay of the
  journal prefix it contains).
- AC-10.13 (added 2026-12-06): An unsupported linked SQLite (simulated version below 3.51.3)
  is refused before any store file is created; a session probe that raises, times out, or
  answers `unknown`/`unsupported`/`inconclusive` never makes a task `ready`; a reconciliation
  race — the lease renewed, the attempt completed or the execution rebound between the probe and
  the record — is detected and nothing stale is recorded.
- AC-10.11: An expired lease's renewal by its previous owner is refused (`lease_expired`) and
  leaves the task in `recovery_required` (US-4).
- AC-10.12: The crash tests are deterministic: crash points are injected by name, not by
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
  filesystem use (SQLite locking on network filesystems is unreliable — unsupported, stated in
  the ADR); durability beyond what the chosen SQLite settings provide on the platform — power-loss
  durability is conditional on the default unix VFS, a local filesystem and a drive that honours
  flush/full-fsync requests; it is never claimed unconditionally.
- **Trust boundary:** append-only enforcement and constraints protect against invalid
  operations through the supported subsystem and against accidental modification. They are not
  tamper-proof audit storage: anyone with filesystem or direct database access can change the
  file. WF-007 claims no authenticated human approvals, no cryptographic audit integrity and no
  security isolation; preventing unauthorized direct database access and isolating workers is
  WF-008, verifiable authorization and policy enforcement are WF-010.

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

## Open questions — decided by the maintainer on 2026-12-06 (all three recommendations approved, with clarifications incorporated above)

- [x] Store location: one repository-scoped store under the canonical git common directory,
  shared by all worktrees; `.forge/state/` only outside git; no silent fallback (AC-2.5–2.8).
  Concurrent plugin versions across worktrees: older clients refuse newer schemas (AC-2.4).
- [x] Heartbeat: one third of the lease duration, 15-minute default, runner-owned; renewal
  validated atomically; expired leases not renewable (AC-4.1, AC-4.2).
- [x] SQLite: WAL + `synchronous=FULL`, foreign keys, bounded busy timeout, settings verified
  per connection, no write transaction across external work; trade-offs measured in the plan;
  backup/restore documented, no backup service (AC-2.9–2.11).
