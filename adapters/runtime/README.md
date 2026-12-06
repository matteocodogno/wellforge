# Runtime adapters: the interface, the conformance suite and the test double

The Python binding of the [harness capability contract](../contract/CONTRACT.md). The contract
(schemas, declarations, `CONTRACT.md`) is language-agnostic data; this package, `wellforge_harness`,
is one binding of it. It imports nothing outside the standard library.

**Status.** Contract `0.x`: not stable. No runtime adapter for a real harness exists yet.
WF-005B (Claude Code) and WF-005C (Codex) are planned; the contract is declared `1.0` only after
both pass the same conformance suite. What exists is the interface, the suite and a test double
that the suite is tested against.

## The interface

`RuntimeAdapter` (in `wellforge_harness/interface.py`) has exactly seven operations, and a test
pins that number:

| Operation | What it does |
|---|---|
| `declaration()` | the adapter's declaration (`kind: runtime`) |
| `start(request)` | open a session; returns an `Execution` only after the session exists |
| `events(execution_id)` | the ordered event stream, one consumer per execution |
| `cancel(execution_id)` | stop an existing execution; idempotent, returns a `CancelOutcome` |
| `resume(session_id, prompt)` | continue a session with its history; a new execution |
| `usage(execution_id)` | tokens and cost, cumulative for the session |
| `result(execution_id)` | the terminal state, timings and artifacts |

A capability the adapter does not support raises `Unsupported(<capability>)`; it never does
nothing quietly and never fakes an event. The lifecycle (transition table, operations per state),
the error codes and what `retryable` means are in `CONTRACT.md`. Three rules to keep in mind:

- the runtime reports **process success** only. `Result` has no verdict field; whether the work
  is correct is decided by independent verification (QE, the gates, the eval);
- an adapter reports a terminal it **observed**, exactly once, as a `source: adapter`
  `session_ended` with a reason; the first terminal wins;
- an adapter never retries. `retryable: true` means the same call may succeed after a state
  transition, and the caller decides.

## The conformance suite

`wellforge_harness/conformance/runtime_suite.py` is reusable and imports no adapter. An adapter
supplies a `RuntimeFixture`: a factory for a fresh adapter, its declaration, a set of probes
(`StartRequest`s for the scenarios it can stage), a resume prompt and the other hooks listed in the
dataclass. Then:

```python
from wellforge_harness.conformance import format_report, run_runtime_suite

report = run_runtime_suite(my_fixture())      # no network; a connect attempt fails the case
print(format_report(report))
assert report.ok                              # no case failed
assert report.complete, report.lacking_coverage   # every supported capability has a passing behaviour case
```

`complete` means exactly this: every capability the declaration puts at `native`, `emulated` or
`partial` that has an operation in this contract version has a passing behaviour case that checks
that capability, and none has a failing one. It does not mean the adapter is correct beyond those
cases, and it never makes a declaration `verified`. `artifacts` is credited only when the fixture
declares the expected artifacts (`expected_artifacts`) and `result()` matches them; `isolation`
only when `session_started` reports the isolation that was requested.

Three outcomes, never merged: `pass`, `fail` and `not_exercised`. A case that could not run
(no operation in this contract version exercises the capability, a probe is missing, a capability
it needs is `unsupported`) is `not_exercised`, named in the report with its reason, and never
counted as a pass. `report.ok` means no case failed. It does **not** mean the declaration is
verified: `declared` becomes `verified` only by a human edit that carries evidence (see
[the ADR](../../docs/adr/20261204-conformance-not-exercised-outcome.md)).

`report.complete` is separate: it is true only when every capability the declaration supports
(`native`, `emulated` or `partial`) and that has an operation in this contract version has a
passing behaviour case, and `report.lacking_coverage` lists the rest. `ok` with `complete: false`
means "nothing failed, but not everything ran" (for example only the `basic` probe was supplied);
`format_report` prints that on its own line and never as a pass. **A real runtime adapter
(WF-005B, WF-005C) must reach `complete: true`**, so its fixture must supply every probe the
suite needs (`long_running`, `timeout`, `resume_seed`, `denied_tool` and the others).

For a future adapter (WF-005B, WF-005C):

1. write `<harness>.runtime.json` in `adapters/contract/declarations/` (every capability stated,
   each with a reference), `test_double: false`;
2. write the adapter and a fixture for it, and run the unchanged suite over it;
3. make the suite pass with the cases it cannot exercise listed, not hidden, and reach
   `complete: true` (no supported capability without a passing behaviour case);
4. run `python3 scripts/harness-contract.py sync`, which adds the adapter to the matrix.

The prompt half of the suite (`prompt_suite.py`) checks a generator against its own declaration:
the report it prints lists every gap at the declared level, and every declared notice is in the
generated files. Free prose inside a translated command is not checked (see `CONTRACT.md`).

## The test double

`wellforge_harness/fake/` is a deterministic, offline runtime adapter that replays 17 scripted
scenarios (success, failure, interruption, a malformed terminal, a cancel race, ...). It exists to
test the contract and the suite: the suite must fail on twelve adapters with one defect each and on
two that lie about a capability. It is declared `test_double: true`, is never offered to a user, and
appears neither in the matrix nor in any generated tree.

## Boundaries: named, not built

WF-005 ships **none** of these components. This table only fixes where each attaches, so a future
author does not have to guess. **Update 2026-12-06:** persistence and recovery have since been built by
WF-007 as the `forgerun` library (`wellforge-plugin/scripts/forgerun/`, `forge-run.py`); the scheduler and
the policy engine are still not built. The rows below keep their original wording; the library
consumes these interface terms and does not change them. It repeats the table in `CONTRACT.md`, with the interface terms.

| Future component | Attaches to (consumes) | Owns (never the runtime's job) |
|---|---|---|
| **Scheduler / factory** | `StartRequest`, `RuntimeAdapter.start/resume/cancel`, `Execution.execution_id`, `CancelOutcome`, `ErrorInfo.retryable` | **task ids**, queues, concurrency limits, retry policy (when and whether to retry a retryable error), and **cancelling queued tasks before any harness session exists**. That is *task cancellation*, which never calls `cancel()`; the runtime's `cancel()` is *session cancellation*, on an execution that exists. The scheduler maps task id to execution id once `start()` returns |
| **Persistence / event log** — *built by WF-007 in `forgerun`* | `Event.to_json()` keyed by (`execution_id`, `seq`), `Result.to_json()`, `session_id` | durable, append-only storage and retention; it never rewrites `source` or a terminal. Retention is still not built |
| **Control plane / recovery** — *built by WF-007 in `forgerun`; no live session probe yet* | the persisted log: a `session_started` with no `session_ended` is unresolved; `session_id` for resume | detecting orphaned executions after an adapter crash and reconciling them (resume, or mark lost). This is not a runtime state, and the runtime never invents a terminal it did not observe |
| **Policy engine** | the declaration (levels, `provided_by`), `PermissionProfile` (input), `permission_decision{enforced_by}` (output) | deciding profiles and approval modes; enforcing WellForge-side denies, reported as `enforced_by: wellforge` |
| **Evaluation (QE, gates, eval)** | `Result.artifacts`, the event stream as evidence, `Result.state` as an execution fact | **task success**: a separate engineering evaluation outcome that is never written into `Result` |

A crash of the adapter process can leave an execution with no terminal event. That limitation is
accepted and documented (`CONTRACT.md`, "Crash limitation"); reconciling such executions is the
control plane's job.

## Tests

```bash
python3 scripts/tests/harness-runtime.test.py      # interface, lifecycle, the fake's 17 scenarios
uv run --with pyyaml python scripts/tests/harness-conformance.test.py  # the suite, its meta-fakes, the prompt cases (pyyaml: the generators)
python3 scripts/tests/harness-contract.test.py     # schemas, validator, catalogue, declarations
```
