---
id: 20261211
slug: headless-runner
status: done
done: 2026-12-13
approved: 2026-12-11
approved_by: maintainer (WF-009 design approval and implementation authorization, decisions D1-D7)
reapproved: 2026-12-13
reapproved_by: operator (formal re-approval of the current amended specification, including D-AUTH-1, D-NATCONT-1 and D-SETTINGS-1; WF-009 final evaluation remediation D2; the original 2026-12-11 approval and the dated in-body amendments are kept as recorded)
rigor: production
risk: critical
created: 2026-12-11
envelope:
  preauthorized:
    - local commits on branch wf009-headless-runner
    - push of branch wf009-headless-runner to origin and reading its CI, after a secret and sensitive-artifact check
    - at most three real Claude Code smoke runs on this node, using confirmed included personal usage or a strictly bounded spend of at most USD 6
---

# WF-009: headless runner and minimal scheduler

## Goal

Build a node-local execution control plane for one repository. It accepts an authorized run request, executes it through a supported harness adapter under the WF-008A worker lifecycle, records everything in the WF-007 store, and recovers safely after a restart. Normal execution needs no continuous human interaction: approvals and cancels arrive through a local gateway, and nothing in the run waits on a terminal. The design brief accepted on 2026-12-11 is the source of the architecture.

## Problem

Today every execution path needs a person at a terminal:
- WF-006 compiled plans are not executable.
- WF-007 schedules nothing and has no dependencies, approvals or retry.
- WF-008A refuses a scheduler on a trusted-development node.
- WF-005 declares every harness capability, but verifies none of them.

WF-024 left this debt to WF-009: runner telemetry, recorded model and effort, budgets checked before dispatch, and per-task traces.

## Definitions

- **Trusted automated execution** (this feature). The `runner` session runs on a `trusted_development` node.
  - The operator starts it, and it runs under the operator's uid.
  - It uses an execution envelope the operator authorizes.
  - It needs no interaction during normal execution.
  - It is **not** protected autonomous operation.
- **Protected autonomous operation.** A service identity is separated from the operator, a protected installation exists, and egress is controlled. That is WF-008B and WF-008C, and it remains unavailable.
- **Same-UID assumption.** In trusted mode, every process running as the operator uid, including a host-backend worker, can reach the gateway socket. The gateway does not stop such a process. What protects it here is the trust the operator places in their own processes, and nothing more.

## User stories and acceptance criteria

### US-1: Submit and run headless

As the operator, I want to submit a run request and have it execute to a verified outcome without a terminal.

- AC-1.1: The client submits a request through the gateway (`forge-sched.py submit`), and the run executes on the fake harness through to a terminal outcome.
  - No step reads a TTY, the GUI, the Keychain or a password.
  - Every run, task and attempt transition is in the WF-007 journal.
- AC-1.2: The harness outcome and the delivery outcome are recorded separately. A harness `success` whose verification fails ends the run `incomplete`, never `accepted`.
- AC-1.3: The runner never writes spec `status`.

### US-2: Profile dispatch without downgrade

- AC-2.1: `full` is the default profile. `native` is used only when requested and only when `native_assessment` allows it.
  - A `native` request at critical effective risk is refused at submit with `profile_not_permitted`, and no attempt is created.
  - No code path changes a run's profile after submit.
- AC-2.2: A native run goes through prepare, approval, execute, review and verify. The native gate's exit code decides its outcome.
  - *Amended 2026-12-12 (D-NATCONT-1).* The native gate judges the authorized base's whole history, so a native run needs a backend whose workers receive it. In this milestone that is the host backend. A native request on the container backend (whose workers receive a depth-1 history, deliberately not widened) is refused at submit (AC-5.1); it never runs there.
- AC-2.3: A full run creates one task per compiled-plan step and an edge for each plan dependency.
  - The submit check refuses the request with `plan_not_executable`, before any model call, in either case:
    - a step's procedure has no executable capability in the selected adapter;
    - a gate producer cannot be resolved.
  - Unsupported stages are never skipped silently.

### US-3: Concurrency, dependencies, resources

- AC-3.1: The number of live attempts never exceeds the node bound (default 2) or the run bound.
- AC-3.2: A `start` edge stops the dependent task from starting until its prerequisite has succeeded. A `completion` edge lets the dependent start, but stops it from being accepted until the prerequisite has succeeded. If the prerequisite fails, the dependent becomes `incomplete`.
- AC-3.3: Two attempts whose `scope.paths` globs or `scope.resources` overlap never run at the same time. A task that declares no footprint runs alone.
- AC-3.4: Dispatch order is deterministic: the same store state gives the same dispatch sequence.

### US-4: Restart, worker death, cancel, timeout

- AC-4.1: If the runner process is killed during an attempt, a restart reconciles it through WF-008A.
  - If termination and effects are established, the task follows the retry policy.
  - Otherwise the task goes to `needs_human`.
  - A task is never dispatched twice. An expired lease or a timeout is never treated as proof of termination.
- AC-4.2: A worker that dies or is killed leads to reconcile. A task becomes eligible again only once the attempt is reconciled.
- AC-4.3: A silent process that produces no output is killed when its attempt deadline passes. The deadline survives a runner restart (stored as an absolute time), and the run's wall-clock limit caps every attempt.
- AC-4.4: `cancel` reports `cancel_requested` until WF-008A verifies termination. Only then does it report `cancelled`, followed by `reconciled`.
  - A queued task is cancelled directly.
  - Cancellation requested, termination verified, resource reconciliation, harness outcome and delivery outcome are five separate recorded facts.
- AC-4.5: Only one scheduler process can own a repository's store at a time. A second start is refused with `scheduler_active`, and restarting after a crash takes ownership over.
- AC-4.6: A run moves from `recovery_required` back to `open` only after reconciliation has succeeded and every obligation is settled. A human `resolve` alone never makes that move.

### US-5: Readiness before spend

- AC-5.1: A request is refused at submit with `verification_unavailable` or `harness_unavailable` when any of these is unavailable on this node:
  - a capability listed in `verification.required`;
  - the harness binary;
  - the adapter;
  - the envelope;
  - *(amended 2026-12-12, D-NATCONT-1)* the history the native profile needs on the envelope's backend: `profile: native` with `envelope.backend: container` is refused with `verification_unavailable`, reason `native_history_unavailable`. This is checked first, from the request alone: before the base is fetched, before any row, readiness probe or credential lookup. Dispatch keeps its own refusals as a second layer.

  No attempt is created. An unavailable mandatory check is never recorded as "not applicable".

### US-6: Bounded retry

- AC-6.1: A retry creates a new attempt with a new seq and fence token. A terminal attempt is never modified.
- AC-6.2: A retry is allowed only when every one of these holds:
  - the policy allows the failure class: harness transient, worker failure with verified termination, or timeout with verified termination;
  - the previous attempt is reconciled and its obligations are settled;
  - every effect is `done` or `not_done`, and each `done` effect is declared repeatable;
  - the attempt count is below `max_attempts` (default 2, at most 3);
  - budget remains.
- AC-6.3: Authorization rejections, missing credentials and policy violations are never retried.

### US-7: Approvals without blocking unrelated work

- AC-7.1: An approval gate pauses only the task it guards and that task's dependents. Independent tasks and other runs continue.
- AC-7.2: An approval is accepted only when it matches every one of these:
  - the run;
  - the request digest;
  - the gate (the decision);
  - the authorized scope;
  - the revision.

  A mismatched, stale, conflicting or replayed approval is refused. Repeating an identical request with the same `request_id` returns the original result.
- AC-7.3: A gate whose approval is already in the request (`preauthorized`) is not asked again.

### US-8: Unauthorized requests

- AC-8.1: The gateway takes the caller's identity from the kernel (the socket peer uid). Identity claims inside a request are ignored.
  - An unknown uid is refused.
  - A role that is not allowed the command is refused.
- AC-8.2: Changing scope, envelope, budget, profile or objective on a run that already exists is refused with `scope_change_refused`. A new objective needs a new run.
- AC-8.3: The gateway exposes no command that executes an arbitrary command line.
- AC-8.4: Every refusal is journaled and leaves the run unchanged.

### US-9: Explicit prerequisites

- AC-9.1: A missing credential, a missing harness binary or an adapter whose login is not provisioned each fails immediately, with a named error and an action the operator can take.
  - Nothing hangs or prompts.
  - Execution never falls back to the host backend or to another credential source.
  - *Amended 2026-12-12 (D-AUTH-1, D-SETTINGS-1).* These also fail immediately, before dispatch, with `harness_unavailable` and the action:
    - the subscription login on a platform where it is not supported (macOS in this milestone, see AC-12.1);
    - a Claude Code CLI that lacks a control the adapter's configuration boundary needs.

    A login that `auth status` reports with any method other than the subscription login (a key, a key helper) is `credential_unavailable`: it is a different credential, never accepted in its place.

### US-10: Terminal outcomes stop

- AC-10.1: Once a run is `accepted`, `incomplete`, `rejected` or `cancelled`, the store refuses any further claim on its tasks.
  - The number of remediation rounds is bounded: default 1, at most 2.
  - A follow-up suggestion never authorizes more work in the same run.

### US-11: Accounting

- AC-11.1: Usage is stored as cumulative snapshots per (session, model).
  - Per-turn amounts are the differences between successive snapshots.
  - A resumed turn is counted once.
  - The main session and subagents are recorded separately when the harness reports them, and as `unknown` when it does not.
  - Actual spend and list-price estimates are separate fields.
  - Missing telemetry is `null` with a reason.
- AC-11.2: Model and effort are recorded as the harness reports them, or as `unknown`.
- AC-11.3: A budget the harness can only check after each turn is reported at submit as `soft` and is never presented as a strict cap. Dispatch is refused once the remaining budget is below the minimum needed for one attempt.
- AC-11.4: Each attempt writes one concise event record. Exports contain no credentials and no transcript text.

### US-12: Real harness and platforms

- AC-12.1: The Claude Code execution adapter runs headless through WF-008A `run_attempt` with the host backend and the trusted envelope.
  - It uses a dedicated config directory that the operator provisioned through the official login flow.
  - WellForge reads no Keychain entry and does not import the operator's HOME.
  - No secret appears in argv, SQLite, logs or git.
  - *(amended 2026-12-12, D-SETTINGS-1)* No repository-controlled Claude Code configuration is loaded, for readiness, execute, review and resume alike. Only the dedicated config directory's settings are (`--setting-sources user`), plus the adapter's command-line overrides. So a repository cannot widen permissions, change authentication, redirect the provider endpoint, add a credential helper, enable hooks or start an MCP server or plugin. Repository instructions (AGENTS.md, CLAUDE.md) are still read, as text the agent reads; they grant nothing. Claude Code's flags are not OS isolation and are not claimed as such.

  *Platform scope (amended 2026-12-12, D-AUTH-1).* In this milestone the live headless subscription adapter is supported on **Linux**. Headless subscription authentication on macOS under the isolated-HOME contract is **deferred**: there the CLI keeps the login in the user's Keychain, which the runner cannot reach without importing the operator's HOME (D4/D6). On macOS, readiness refuses the subscription login before dispatch (AC-9.1). The observed macOS failure (decisions.md, 2026-12-11) stays the evidence, and no macOS authentication success is claimed. macOS remains supported for trusted-development execution with the fake harness.

  One live run verifies all of the following, and anything it cannot verify is reported unverified:
  - credential readiness;
  - launch;
  - stream decode;
  - session identity;
  - usage;
  - model;
  - the deadline.

  On macOS the host backend cannot prove that a process group has terminated (a WF-008A guarantee). So a live run through the scheduler on this node ends in `needs_human`, and the run's native verdict is reported unverified. That outcome is pinned by a scenario.
- AC-12.2: The fake scenario suite passes in two places:
  - on macOS arm64 locally, with the container backend on Docker Desktop (the development profile);
  - on Linux in CI, with the host backend, including real native-gate attempts, and the container backend on rootful dockerd.

  *Amended 2026-12-12 (D-NATCONT-1).* On the container backend, in both places, the suite verifies the full profile, the network isolation of gate attempts, the refusals, and the native refusal itself (s16). Scenarios whose subject is a native run are reported **not applicable** there, with the reason: never `pass`, and never counted as evidence. Their subjects are verified on the Linux host backend.

  Codex execution is recorded as unverified.

## Non-goals

- WF-008B (service identity, boot integration, image provisioning, credential renewal), WF-008C (egress), WF-010 (policy engine), WF-011 (attestation), WF-012, WF-013 (telemetry platform), WF-016.
- Distributed scheduling, priorities, a web UI, issue-tracker integration, a new database or queue, HTTP.
- A Codex execution adapter, and real full-profile execution. The full profile is verified with the fake harness only.
- Migrating `implement`, `orchestrate` or `eval` onto the store.
- *(added 2026-12-12)* Headless subscription authentication on macOS (D-AUTH-1, deferred), and the trusted history-verification architecture that would let a native run use isolated (container) workers (D-NATCONT-1; an integration decision with WF-008C).

## Open questions

None. D1-D7 were decided on 2026-12-11.
