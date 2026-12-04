# WellForge harness capability contract

Contract version: 0.1.0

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
future components that attach to this contract (see the runtime README, "Boundaries").

## Files

| File | What it is |
|---|---|
| `harness-declaration.schema.json` | JSON Schema of a declaration. Its `capabilities` property is the capability catalogue. |
| `runtime.schema.json` | Wire shapes: event, error, usage, artifact, end reason, result. |
| `versions.json` | The version ledger: each version and the capability ids it defines. |
| `declarations/<harness>.<kind>.json` | One declaration per harness and kind. |

## Two kinds of adapter

- **`kind: prompt`**: a generator that translates WellForge's agents, commands, skills, hooks
  and MCP configuration into the files a host tool reads. It never runs a session. Its
  declaration describes the host *as reached through those files*.
- **`kind: runtime`**: executable code that drives a host session: it starts it, streams its
  events, cancels it, resumes it and reads its usage. Its declaration describes the adapter,
  and its behaviour is checked by the runtime conformance suite.

A **test double** (`test_double: true`) is a runtime adapter that exists only to test the
contract. It is never offered to users and is not a harness.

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

A guard hook that cannot run (a missing interpreter, a missing module) blocks the action instead
of letting it through. Source: `docs/adr/20261202-guard-degraded-mode.md`.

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
| `session_started` | `session_id`, `resumed` |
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

## Versioning and stability

The version is semver and starts at `0.x`. While it is `0.x` any change may be incompatible;
each version is recorded in `versions.json` with the capability ids it defines. The schema
rejects a declaration of a version it does not know.

`1.0` is declared only when two non-test-double `kind: runtime` declarations (`claude-code` and
`codex`) pass the same runtime conformance suite. From `1.0` on, removing or redefining a
capability bumps the major version and adding one bumps the minor version.
