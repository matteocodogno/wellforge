# WellForge harness capability contract

Contract version: 0.2.0

Status: **0.x, not stable.** The contract may change incompatibly between 0.x versions (each
change is recorded in `versions.json`). It is declared `1.0` only after two real runtime
adapters (WF-005B for Claude Code, WF-005C for Codex) pass the same conformance suite.

This document is the human authority. The machine-readable parts are the JSON Schemas next to
it. Nothing here depends on the language of any implementation.

## Purpose and scope

WellForge runs on several **harnesses**: the host tools that run agent sessions (Claude Code,
Codex, OpenCode, GitHub Copilot). What each harness can and cannot do used to be known only as
prose. This contract defines:

- the **capabilities** a harness may provide, with one precise meaning each (23 in this
  version);
- the **support level** and **verification status** a declaration states for each capability,
  and the rules that stop a claim from outrunning its evidence;
- the **WellForge guarantees**: what WellForge enforces on top of a harness;
- the wire shapes (events, errors, usage, result) and the lifecycle of a **runtime adapter**.

It does not define a scheduler, persistence, a recovery mechanism or a policy engine. Those are
components that attach to this contract (see Boundaries below); persistence and recovery have been
built by WF-007 as the `forgerun` library, outside this contract, and the scheduler and the policy
engine have not.

## Files

| File | What it is |
|---|---|
| `harness-declaration.schema.json` | JSON Schema of a declaration. Its `capabilities` property is the capability catalogue. |
| `runtime.schema.json` | Wire shapes: event, error, usage, artifact, end reason, result; since 0.2.0 also `launch_plan`, `decoded` and their parts (execution adapters). |
| `versions.json` | The version ledger: each version and the capability ids it defines. |
| `declarations/<harness>.<kind>.json` | One declaration per harness and kind. |
| `../../docs/HARNESS-CAPABILITIES.md` | The capability matrix, generated from the declarations by `scripts/harness-contract.py sync` and checked for drift (`matrix --check`). The capability block in each adapter README is generated the same way. |

## Kinds of adapter

- **`kind: prompt`**: a generator that translates WellForge's agents, commands, skills, hooks
  and MCP configuration into the files a host tool reads. It never runs a session. Its
  declaration describes the host *as reached through those files*.
- **`kind: runtime`**: executable code that drives a host session: it starts it, streams its
  events, cancels it, resumes it and reads its usage. Its declaration describes the adapter,
  and its behaviour is checked by the runtime conformance suite.
- **`kind: execution`** (since 0.2.0): executable code that a worker launches. It plans the argv
  of one attempt and decodes the attempt's captured output; it never starts, signals or waits on
  the attempt's process (its `readiness()` may run one bounded, read-only probe of the harness
  binary). See "Execution adapters (worker-launched)".

A **test double** (`test_double: true`) is a runtime or execution adapter that exists only to
test the contract. It is never offered to users and is not a harness.

## Support levels

Each capability in a declaration has exactly one level.

| Level | Meaning |
|---|---|
| `native` | The harness provides it. |
| `emulated` | WellForge provides it on top of the harness (for example a guard hook, or sequential dispatch). Requires a limitation and the fallback applied. |
| `partial` | Provided, with a stated gap. Requires a limitation and the fallback applied. |
| `unsupported` | Not available. Requires a limitation and the fallback applied. |
| `unknown` | Nobody has established it. Requires `settle`: what would decide it. |

No level other than `unknown` may be inferred without evidence: every capability carries at
least one reference, and the schema rejects a declaration without one.

## Verification status

Separately from the level, each capability is `declared` or `verified`.

- `declared`: the value comes from documentation or from reading code.
- `verified`: the value is backed by **evidence**: a `test`, a `recorded_session`, or a
  `live_pass`. A `live_pass` carries the date and the harness version. Host documentation is a
  reference, never evidence, so it can only ever back a `declared` value.

An `unknown` capability is always `declared`.

## Harness capability or WellForge guarantee

A declaration says which applies, in `provided_by`:

- `harness`: what the harness itself does (`native`, or `partial` on the harness's side);
- `wellforge`: what WellForge's own runtime or hooks enforce on top (`emulated`, or `partial`
  on WellForge's side);
- `none`: `unsupported` and `unknown`.

`native` requires `harness`, `emulated` requires `wellforge`, `unsupported` and `unknown`
require `none`; `partial` may be either. A capability may also list the **guarantees** it
relies on (next sections).

## References and evidence

A **reference** says where a value comes from: a `file` (path, line range and a quote that
must occur in those lines, checked by `scripts/harness-contract.py refs`) or a `doc` (a URL and
the date it was read). An **evidence** entry says how a value was verified. A reference a
reader cannot resolve is a fault, not a style issue.

## Representability, level, verification, outcome

Four things are kept apart:

1. **Representability**: the capability exists in the catalogue. `x-exercised-in` in the
   schema names the operation of this contract version that can exercise it, or `null`.
2. **Level**: `level` in a declaration.
3. **Verification status**: `verification` in a declaration, `declared` or `verified`.
4. **Verification outcome**: what a conformance case reports, `pass`, `fail` or
   `not_exercised`. A capability with no operation in this version is `not_exercised` at every
   level. `not_exercised` is never counted, printed or summarised as a pass, and it never
   changes a declaration: verification changes only by a human edit that carries evidence.

Nothing is inferred from representability. There are no default levels: every capability must
be stated in every declaration, so a silent cell is a schema failure.

### Completeness: `ok` is not `complete`

`SuiteReport.ok` means no case failed. It is silent about a capability nobody exercised, so a
runtime adapter whose fixture supplies only the `basic` probe is `ok` while `cancel`, `timeout`,
`resume` and `tool_permissions` were never run. The report therefore carries a separate
`complete` flag and the `lacking_coverage` list. `complete` is true exactly when every capability
the declaration puts at `native`, `emulated` or `partial` **and** that has an operation in this
contract version has a passing behaviour case (an `R`, `T` or `L` case; the per-capability `U`,
`S`, `N` and `K` cases check the declaration only and cover nothing) and no failing one. Cancel
after the terminal (`L2`) does not count as covering `cancel`. `complete` is never a pass, never
changes a declaration, and is not assessed for a prompt adapter (`None`). A real runtime adapter
(WF-005B, WF-005C) must reach `complete: true`; `ok` alone does not qualify it.

A capability is credited only for what a case checks. `artifacts` is covered by `R11`, which
compares `result().artifacts` with the artifacts the fixture declares for its `basic` probe
(`expected_artifacts`); with none declared `R11` is not exercised and `artifacts` stays in
`lacking_coverage`. `isolation` is covered by `R9`, which requests `worktree` and `sandbox` and
requires `session_started` to report the isolation actually applied; an adapter that accepts the
request and runs with `none` fails it. What the suite cannot see is the isolation itself: it
trusts the adapter's report, which a reviewer of the adapter checks against the code.

## What the prompt checks do not cover

A prompt adapter's conformance (the `P` cases) checks exactly two things about what a
generator emits: that the **report** it prints states every capability at exactly the declared
level (and no more), and that every `notice` a declaration lists is present in the generated
output. It does not check the rest of the generated tree. **Free prose in a translated command,
skill or guide is not checked**: a sentence in a command body that promises behaviour the host
lacks passes these cases. So no generated file other than the report and the declared notices is
proved to claim no more than the declaration, and the declaration, the report and the matrix are
the record to trust over a sentence in a generated file. This is a known residual, not a decision that prose is acceptable.

## Capability categories

The catalogue covers nine categories. Each capability below names its category.

### Headless execution and structured output

Capabilities: `start`, `structured_output`.

### Execution lifecycle, cancellation and timeouts

Capabilities: `cancel`, `timeout`.

### Session identity, checkpointing and resume

Capabilities: `resume`, `checkpoint`.

### Streaming events and structured errors

Capabilities: `events`, `errors`.

### Workspace and execution isolation

Capabilities: `isolation`.

### Permissions, credentials and approval modes

Capabilities: `tool_permissions`, `hooks.block`, `hooks.ask`, `approval_modes`, `credentials`.

### Token usage, cost reporting and budget enforcement

Capabilities: `usage`, `budget`.

### Context injection, skills, MCP and artifacts

Capabilities: `context_injection`, `skills`, `mcp`, `subagents.parallel`, `artifacts`.

### Execution results and evaluation evidence

Capabilities: `result`, `evaluation_evidence`.

## Capabilities

Every declaration states all of these. "Exercised by" is the operation of the 0.1 runtime
interface that can exercise the capability (representability); `none` means the contract can
represent the capability but this version has no operation for it.

### `start`

Open a session for an agent or a command, given a prompt, a working directory and a permission profile, and return once the harness has created the session.

Category: `headless-execution`. Exercised by: `start`.

### `structured_output`

The harness can emit its output as typed, machine-readable records instead of free text only, so an adapter maps it to events without parsing prose.

Category: `headless-execution`. Exercised by: `events`.

### `cancel`

Stop a running session. The execution reaches the terminal state `cancelled`, unless the harness's own terminal event was already read (see Lifecycle).

Category: `lifecycle`. Exercised by: `cancel`.

### `timeout`

Bound the duration of an execution, session creation included. On expiry the execution ends `timed_out`.

Category: `lifecycle`. Exercised by: `start`.

### `resume`

Continue a previous session by its id, with its history. The session id stays the same.

Category: `session`. Exercised by: `resume`.

### `checkpoint`

Capture and later restore the state of a session or its workspace at a chosen point, beyond resuming the conversation.

Category: `session`. Exercised by: none.

### `events`

An ordered stream of typed events: session started, message, tool call, tool result, permission decision, usage, error, session ended.

Category: `streaming-errors`. Exercised by: `events`.

### `errors`

Failures reported as structured errors: a code from a closed set, a message, whether the call is retryable, and the raw cause where available.

Category: `streaming-errors`. Exercised by: `events`.

### `isolation`

Run an agent in its own worktree or sandbox, so that concurrent agents do not edit one tree.

Category: `isolation`. Exercised by: `start`.

### `tool_permissions`

Restrict the tools of a single agent (an allow-list or a deny-list per agent). A capability declaration, not an enforcement policy.

Category: `permissions`. Exercised by: `start`.

### `hooks.block`

A hook can block a tool call before it runs, so that a guard refuses an action instead of only reporting it.

Category: `permissions`. Exercised by: none.

### `hooks.ask`

A hook can pause a tool call and ask the person to confirm it before it runs.

Category: `permissions`. Exercised by: none.

### `approval_modes`

The harness offers modes in which tool use needs, or does not need, human approval (for example plan, ask, auto).

Category: `permissions`. Exercised by: none.

### `credentials`

How the harness obtains and scopes credentials (login, API key, token), and whether it keeps them out of the agent's reach.

Category: `permissions`. Exercised by: none.

### `usage`

Report tokens and cost for a session. Cumulative for the session, per the cost ADR 20261203.

Category: `usage-cost`. Exercised by: `usage`.

### `budget`

Enforce a token or cost ceiling that stops a session before it exceeds the ceiling.

Category: `usage-cost`. Exercised by: none.

### `context_injection`

Place project instructions and context (AGENTS.md, CLAUDE.md, rules files) into a session automatically.

Category: `context-extensions`. Exercised by: none.

### `skills`

Load WellForge skills: instruction bundles that are disclosed to the agent on demand.

Category: `context-extensions`. Exercised by: none.

### `mcp`

Connect MCP servers and their tools to a session.

Category: `context-extensions`. Exercised by: none.

### `subagents.parallel`

Run several subagents at the same time within one session.

Category: `context-extensions`. Exercised by: none.

### `artifacts`

Report the files or logs that a session produced.

Category: `context-extensions`. Exercised by: `result`.

### `result`

Report the outcome of an execution: terminal state, exit status, timings, usage, artifacts and error. Process success only, never task success.

Category: `results-evidence`. Exercised by: `result`.

### `evaluation_evidence`

Provide material an independent verifier can use (the event stream, produced artifacts, test output), kept apart from any verdict.

Category: `results-evidence`. Exercised by: none.

## WellForge guarantees

A guarantee is something WellForge enforces **on top of** a harness. It is never a harness
property. The ids are a closed set in the schema.

### `guards-fail-closed`

The PreToolUse guards (`pre-bash-guard`, `pre-file-guard`) ask the person, or deny when
unattended, instead of letting the call through when they cannot read their input (a missing
parser, a missing module). Scope: the operator can turn that deny or ask back into a pass with
`WELLFORGE_ALLOW_DEGRADED=1` (`SECURITY.md`); the post-tool, `Stop` and `SubagentStop` guards do
not use the degraded-mode contract; and the guard rules are command-text approximations, not a
proof that a call is safe. Source: `docs/adr/20261202-guard-degraded-mode.md`.

### `usage-cumulative`

A runtime adapter reports usage as cumulative for the session, converting any increments the
harness sends. Source: `docs/adr/20261203-headless-session-cost-accounting.md`.

### `sequential-dispatch-fallback`

Where a harness cannot isolate parallel agents, a batch of two or more implementation agents
runs one after another. Source: the `worktree-isolation` skill, Fallback.

### `lifecycle-gates`

A spec cannot reach `done` without the tasks, QE and eval it requires. Source: the
post-spec-guard hook and the done command.

### `ci-gates-backstop`

The reusable CI gates enforce, at merge, what a local hook may not. Source: `gates/`.

### `process-not-task-success`

The runtime reports whether the process ended normally, never whether the work is correct. Task
success is decided by independent verification (QE, the gates, the eval).

## Events

A runtime adapter's `events` capability is an ordered stream of typed events. The eight types
and their `data` keys are defined in `runtime.schema.json`:

| Type | Data |
|---|---|
| `session_started` | `session_id`, `resumed`, `isolation` (optional on the wire: `none`, `worktree` or `sandbox`, the isolation actually applied; the isolation case requires it) |
| `message` | `role`, `text` |
| `tool_call` | `call_id`, `tool`, `input` |
| `tool_result` | `call_id`, `ok` |
| `permission_decision` | `call_id`, `tool`, `decision` (`allow`, `deny`, `ask`), `enforced_by` (`harness` or `wellforge`) |
| `usage` | `usage` (cumulative) |
| `error` | `error` (code, message, retryable, capability, cause) |
| `session_ended` | `state` (terminal), `exit_status`, `reason` |

Every event carries `source`: `harness` (the harness produced it) or `adapter` (the adapter
observed or produced it). Only `error` and `session_ended` may be adapter-sourced: an adapter
never fabricates an event the harness did not send.

A denial that WellForge enforces is reported with `enforced_by: wellforge`, never as the
harness's.

## Usage

`usage` reports tokens and cost for a session, **cumulative** for the session: the figure at any
point is the total so far, and it never decreases within a session, including across a resume.
This is the rule of `docs/adr/20261203-headless-session-cost-accounting.md`: a resumed session
reports its cumulative cost, and summing such reports counts the same spend several times. A
harness that sends increments is converted by the adapter (the `usage-cumulative` guarantee).

A figure the harness did not report is absent (`null`), never `0`.

## Runtime adapter interface

A runtime adapter implements exactly seven operations and nothing else: `declaration`, `start`,
`events`, `cancel`, `resume`, `usage` and `result`. It contains no scheduler, no persistence, no
recovery and no policy (see Boundaries). A capability the adapter does not support raises
`Unsupported(<capability>)`, an error that names it. It never silently does nothing and never
fakes an event it did not observe.

Identifiers are explicit: an **execution id** (one `start` or `resume`) and, where the harness
has sessions, a **session id** (the harness's conversation, which `resume` continues). One
session can have many executions, one at a time.

## Lifecycle

An execution is in exactly one state: `pending`, `running`, or one terminal state of
`succeeded`, `failed`, `cancelled`, `timed_out` or `interrupted`. These are **execution
outcomes**. They are not evaluation outcomes: see "Process success and task success".

`start` and `resume` return only after the adapter has **observed session creation**. A failure
before that point raises a structured error, and no execution survives: later calls on its id
answer `execution_not_found`.

### Transitions

| From | To | Trigger | Event emitted | Source |
|---|---|---|---|---|
| none | `pending` | `start` or `resume` accepted the request | none | none |
| `pending` | `running` | the adapter observed session creation (before `start` returns) | `session_started` (event 0) | harness |
| `pending` | discarded | a failure before session creation (launch error, EOF, deadline) | none: `start` raises | none |
| `running` | `succeeded`, `failed` | the harness's own terminal | `session_ended` | harness |
| `running` | `cancelled` | the stream ended after a `cancel` and no harness terminal was read first | `session_ended` with reason `cancel_requested` (or the harness's own cancelled end) | adapter, or harness |
| `running` | `timed_out` | the deadline passed | `error` (`timeout`), then `session_ended` with reason `deadline` | adapter |
| `running` | `interrupted` | the stream closed without a terminal event | `error` (`interrupted`), then `session_ended` with reason `stream_closed` | adapter |
| `running` | `interrupted` | the final event was unparseable or invalid | `error` (`malformed_result`), then `session_ended` with reason `malformed_terminal` | adapter |
| any terminal | none | nothing: a terminal state is final and is never rewritten | none | none |

### Terminal events

- **First terminal wins.** The adapter reads the harness stream to its close before it yields the
  terminal event.
- Anything read after the first harness terminal is never yielded: a second `session_ended` or
  any other event. It is reported as **one** `error` event with code `protocol_violation`
  (`source: adapter`, the first such line as its cause), placed immediately before the terminal.
  So exactly one terminal is yielded, nothing follows it, and nothing is dropped silently.
- **Interrupted is never success.** `interrupted` has `process_succeeded: false`. No adapter maps
  an end of stream, a malformed terminal or a crash to `succeeded`.
- An adapter reports what it **observed**. It observes four things: the end of the stream before a
  terminal event, an unparseable final event, a deadline, and its own cancel request.
- Every event carries `source`. Only `error` and `session_ended` may be adapter-sourced, and an
  adapter-sourced `session_ended` always carries a `reason`.

### Operations per state

| Operation | `pending` | `running` | terminal | unknown id |
|---|---|---|---|---|
| `cancel` | raises `invalid_state`, retryable: it becomes valid once the execution is running | first call: `requested`; later calls: `already_requested` (idempotent, one stop) | `already_terminal`: the state and the result are unchanged | raises `execution_not_found` |
| `events` | raises `invalid_state`, retryable | first call: the iterator; second call: raises `invalid_state`, not retryable | first call: the full buffered stream; second call: raises `invalid_state`, not retryable | raises `execution_not_found` |
| `result` | raises `invalid_state`, retryable | raises `invalid_state`, retryable | the result, stable across calls | raises `execution_not_found` |
| `usage` | none (nothing reported yet) | cumulative so far | final cumulative | raises `execution_not_found` |
| `resume` (by session) | not applicable | raises `invalid_state`, retryable: one running execution per session | a new execution on the same session | raises `session_not_found` |

`pending` is reachable only while `start` or `resume` is in progress (a test double exposes it
through a hook), so a `pending` column describes a concurrent caller.

### Cancellation

- **Cancel twice:** one stop and one terminal state. The second call returns `already_requested`.
- **Cancel on a terminal execution:** `already_terminal`. It is never an error and never changes
  the state.
- **Cancel racing a natural end:** `cancel` returns `requested`. If the harness's own terminal was
  read before the stream ended, that terminal stands (for example `succeeded`) and the result has
  `cancel_requested: true`. It is never relabelled `cancelled`.
- **Cancel on a pending execution:** raises `invalid_state` with `retryable: true`, because the
  same call is valid after the transition to running. It is raised, like every other error of the
  interface, and not returned as a value.

There are two kinds of cancellation, and they never share an operation:

- **Runtime session cancellation** is `cancel(execution_id)`. It acts only on an execution that
  exists; the earliest point is `pending`, where it is not yet valid.
- **Task cancellation** is done by a future scheduler or factory on queued work that has no
  execution yet. It never calls the runtime.

### Crash limitation

If the adapter process itself dies, no terminal event may ever be delivered. A consumer must treat
a `session_started` with no `session_ended` as **unresolved**, never as any terminal state.
Detecting and reconciling such orphaned executions is the job of a future control plane. The
runtime never invents a terminal state it did not observe, and it has no recovery of its own.

## Errors

Every failure is a structured error: a `code` from the closed set below, a `message`, `retryable`,
the `capability` it concerns (for `unsupported`) and the raw `cause` where there is one. The
`cause` is truncated to 4096 characters, can hold paths or tokens, and is never copied into
committed evidence.

**`retryable` means: the same call may succeed after a relevant state transition**: of the
execution (pending to running), of the harness (installed, authenticated) or of time (a rate
window, a new launch). It never means "retry immediately" or "retry indefinitely". **No adapter
retries on its own**: a retryable error ends the call or the stream, and the caller decides
whether and when to retry.

**A reader limits the size of what it reads.** An adapter that reads harness output line by line
refuses a line longer than 1,048,576 characters before it parses it, and treats a line that nests
too deeply to parse as unreadable. Both are a `malformed_event` (or `malformed_result` for the
final line), never a crash and never silently dropped. The fake enforces exactly this limit.

| Code | Retryable | Meaning |
|---|---|---|
| `unsupported` | no | the capability is not supported; `capability` names it |
| `invalid_request` | no | the request is malformed |
| `invalid_state` | per case | the call is not valid in the current state; retryable only where a transition of this execution or session can make it valid |
| `execution_not_found` | no | no such execution, or it did not survive a failure before session creation |
| `session_not_found` | no | no such session |
| `harness_unavailable` | yes | the harness could not be launched |
| `harness_failed` | no | the harness reported a failure |
| `timeout` | yes | the deadline passed |
| `cancelled` | no | the execution was cancelled |
| `interrupted` | yes | the stream ended without a terminal event |
| `malformed_event` | no | an event could not be parsed; reported as an event, never dropped |
| `malformed_result` | no | the final event could not be parsed |
| `protocol_violation` | no | a duplicate terminal event, or events after the terminal |
| `permission_denied` | no | the harness refused on permissions |
| `rate_limited` | yes | the harness is rate limited |
| `internal` | no | a defect in the adapter |

## Process success and task success

The result of an execution reports **process success**: the harness session ended normally
(`process_succeeded` is true only for the state `succeeded`). It never reports **task success**:
whether the engineering work is correct. Task success is decided by independent verification:
QE, the quality gates and the eval. The result schema has no verdict field and rejects any
property it does not define, so an adapter cannot report one.

The result also carries `cancel_requested`, the exit status where there is one, the timings, the
cumulative usage (absent when the harness reported none) and the artifacts produced.

## Permissions in a runtime adapter

A start request may carry a permission profile (the only tools the agent may call). A call to a
tool outside it ends in a `permission_decision` event with `decision: deny`. The event says who
decided in `enforced_by`: `harness` when the harness refused, `wellforge` when WellForge's own
layer did. A denial WellForge enforced is never reported as the harness's. This is a capability
declaration, not an enforcement policy.

## Boundaries

This contract ships none of the following. It only fixes where they attach to it. Persistence and
recovery have since been built outside it by WF-007 (`wellforge-plugin/scripts/forgerun/`); the
scheduler and the policy engine are not built:

| Future component | Consumes | Owns |
|---|---|---|
| Scheduler or factory | the start request, `start`, `resume`, `cancel`, the execution id, the cancel outcome, `retryable` | task ids, queues, concurrency limits, retry policy, and cancelling queued tasks before any session exists |
| Persistence or event log (built by WF-007) | events keyed by (execution id, `seq`), results, the session id | durable append-only storage and retention; it never rewrites `source` or a terminal |
| Control plane or recovery (built by WF-007) | the persisted log: a `session_started` with no `session_ended` is unresolved | detecting orphaned executions after an adapter crash and reconciling them |
| Policy engine | the declaration, the permission profile, `permission_decision` | deciding profiles and approval modes, and enforcing WellForge-side denials |
| Evaluation (QE, gates, eval) | the artifacts, the event stream as evidence, the state as an execution fact | task success, which is never written into a result |

## Execution adapters (worker-launched)

Added in 0.2.0 (WF-009, the headless runner). A runtime adapter drives a session from inside the
caller's process. An **execution adapter** does not: a scheduler hands one task attempt to the
WF-008A worker, the worker runs the argv the adapter planned, and the adapter decodes what the
process wrote. The runtime adapter interface above, its lifecycle, its conformance suite and the
23 capabilities are unchanged by this section.

### Ownership: one supervisor

**WF-008A owns process launch, termination, the workspace and its resources.** It starts the
argv, enforces the deadline, terminates the process group and verifies the termination, delivers
credentials through its grants, and captures the output. **There is no second supervisor**: an
execution adapter never launches, signals or waits on the **attempt's** process, and holds no
handle to one. What the adapter cannot observe (a hang, a kill, a crash) reaches it only as a
capture that is not `complete`.

The one process an execution adapter may start is a **readiness probe**, from `readiness()` only,
before any attempt exists. It must be bounded (a hard timeout, after which its whole process group
is killed), read-only (it queries the harness, for example `claude auth status`, and changes no
login, configuration or file), non-interactive (stdin is `/dev/null`, nothing prompts) and run in
an environment the adapter builds from nothing (no operator HOME, no inherited secret). It reads
only the fields readiness needs. `launch()` and `decode()` start nothing.

### Interface

| Operation | Does | Never |
|---|---|---|
| `capabilities()` | `{"procedures": {name: level}, "resume": level, "usage": level, "cap_kind": "soft" or "strict"}` | infers a level it did not declare |
| `readiness(ctx)` | binary: ready, or a code (`harness_unavailable`, `credential_unavailable`) and the exact operator action; may run one bounded, read-only, non-interactive probe of the harness binary | prompts, reads a secret, changes the harness's own authentication, or leaves a process running |
| `launch(ctx)` | a `launch_plan`: `argv` (argv[0] absolute), `timeout_s`, `required_credential_names` (names only), `harness_config_dir` (`CLAUDE_CONFIG_DIR` or `CODEX_HOME` and an absolute path, or null), `session_id` (requested, or null) | starts anything; an unknown procedure is refused |
| `decode(chunks, complete)` | a `decoded`: the ordered `events`, `session_id`, `outcome`, `terminal_seen`, `usage` snapshots, `model` and `effort` (as reported, or `unknown`), `final_text`, `effects` | pattern-matches log text |

The launch context carries the run, task and attempt ids, the procedure, the objective and its
acceptance criteria, the workdir, the session to resume (or none), the requested model, effort
and tools, and the budget. It carries no secret. `launch_plan` and `decoded` are defined in
`runtime.schema.json`.

### Decode rules

These are shared by every execution adapter; an adapter only maps its harness's lines to typed
events.

- **The outcome comes only from a typed terminal event** (`terminal`, status `success` or
  `error`). Log text, a message or any other event that says "success" decides nothing.
- **No terminal event:** `interrupted` when the stream ended early or the capture is not
  `complete`; `malformed` when a line could not be parsed.
- **Exactly one terminal event, and it is the last event.** A second terminal, or any event after
  the terminal, makes the outcome `malformed`.
- **An unreadable line** (not UTF-8, not a JSON object, over 1,048,576 characters, nested too
  deeply, or not a known event shape) is recorded as an adapter-sourced `decode_error` event at its
  place in the order, and makes the outcome `malformed`, terminal or not. The line itself is never
  copied: it can hold secrets.
- **A capture that is not `complete`** never yields `success` or `error`: the outcome is
  `interrupted` (or `malformed` / `resume_failed` by the rules above), and a fragment after the
  last newline is dropped instead of parsed.
- **Resume:** when the launch asked to resume a session and the harness answers under another
  session id, or confirms none, the outcome is `resume_failed`, and nothing in the attempt is
  accepted.
- **Order is preserved:** `seq` is 0..n-1 in the order the process wrote the lines.

| Outcome | When |
|---|---|
| `success` | exactly one terminal event, last, status `success`; the capture is complete; no decode error; no failed resume |
| `error` | the same, with terminal status `error` |
| `interrupted` | no terminal event, or the capture is not complete |
| `malformed` | a decode error, a second terminal, or an event after the terminal |
| `resume_failed` | a requested resume answered under another session id, or not confirmed |

The outcome is a **harness outcome**, a process fact. Like a runtime result, it is never a verdict
on the work (`process-not-task-success`).

### Usage

A `usage` event is a **cumulative snapshot** for one (session, model), with a `scope` (`main`,
`subagent` or `unknown`), the token figures, `cost_usd` and `cost_kind` (`estimate` or `actual`,
never summed together). A figure the harness did not report is null, never 0. The per-turn amount
is the difference between successive snapshots of the same (session, model), across attempts;
a run total is the sum of those differences, never of snapshots. A snapshot flagged
`cumulative_across_resume` keeps counting across a resume, so a resumed turn is counted once; one
that is not restarts with the new process, and its first figure is the turn's amount. A figure
that goes down is not subtracted: the delta is null with a note.

### Effects

An effect is something outside the workspace the harness says it did. The harness announces an
`intent` (with `repeatable`) before it acts and a `confirm` after. The decoded effect is `intended`
(intent, no confirm), `done` (intent then confirm) or `unknown` (a confirm with no intent before
it). A scheduler retries an attempt only when no effect is `intended` or `unknown` and every `done`
effect is `repeatable`.

### Declaring an execution adapter

An execution adapter has a declaration of `kind: execution` (`<harness>.execution.json`), with
every capability stated as for any declaration, plus an `execution` block: `procedures` (name to
level), `resume`, `usage`, `cap_kind` (`soft`, `strict` or `unknown`), `verification`, a `note`,
references and, when verified, evidence. A procedure is executable only at `native` or `emulated`;
one that is not listed is not executable, and a run that needs it is refused, never skipped. Any
other declaration may carry an `execution` block to state its harness's execution status.

**Codex:** no Codex execution adapter exists in WF-009, and Codex is not installed on the validation node. The Codex declaration therefore records execution as `unknown`, `declared`, with no procedure.

## Versioning and stability

The version is semver and starts at `0.x`. While it is `0.x` any change may be incompatible;
each version is recorded in `versions.json` with the capability ids it defines. The schema
rejects a declaration of a version it does not know.

`1.0` is declared only when two non-test-double `kind: runtime` declarations (`claude-code` and
`codex`) pass the same runtime conformance suite with `complete: true`. `check_stability`
enforces what a declaration can record: each of the two must carry a `conformance` block
(`suite: runtime`, `complete`, `date`, `path`) whose `complete` is `true`. The block is a record
of a run, not a proof of it; the run itself is the suite, and the reviewer checks the record
against it. From `1.0` on, removing or redefining a
capability bumps the major version and adding one bumps the minor version.
