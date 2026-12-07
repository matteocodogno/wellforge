# 20261207 — Execution Backends Own Process Launch; Adapters Produce a LaunchSpec

**Date:** 2026-12-07  
**Status:** Proposed — requires explicit maintainer approval (touches the WF-005 boundary)  
**Deciders:** WellForge maintainers (WF-008 owner; WF-005 owner must concur, because the change sits beside the runtime interface)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/backends/`, beside `adapters/runtime/wellforge_harness/`; the WF-005 contract files are not changed)

---

## Context

Today a runtime adapter's `start()` is the only launch path: the adapter itself decides argv, environment, working directory and, implicitly, network. `StartRequest` carries `prompt`, `cwd`, `agent`/`command`, `permissions`, `isolation`, `timeout_s` and an opaque `metadata` bag, and has no field for an environment, a network policy or a backend (`adapters/runtime/wellforge_harness/interface.py:98-107`). The `RuntimeAdapter.start` docstring describes the adapter as the component that "launch[es] the harness" (`interface.py:233-235`). A real adapter (WF-005B Claude Code, WF-005C Codex) that launches on the host with the controller's inherited environment would therefore bypass any execution backend WF-008 builds, by construction (feasibility E7, `specs/20261207-workspace-isolation/feasibility.md:206-211`). WF-008's maintainer decision D8 keeps WF-005 unchanged "unless enforcement needs a minimal, approved extension" (`spec.md:439`), and US-9 requires that the backend, not the adapter, starts the process (AC-9.1, AC-9.3; `spec.md:336-343`).

## Decision

We will add, beside the unchanged `RuntimeAdapter`, a small `LaunchSpec` value (argv, required credential **names**, workdir relative to the workspace, timeout, expected outputs) that an adapter may produce from a `StartRequest`, and an `ExecutionBackend` protocol — `launch(spec, workspace, grants, policy, limits) -> WorkerHandle`, `cancel`, `wait`, `inspect` — implemented by `HostBackend` and `ContainerBackend` inside the WF-008 worker package (`forgeworker/backends/base.py`, `host.py`, `container.py`; plan P10). The worker library accepts only `LaunchSpec`s and never calls an adapter's `start()`. Event parsing (backend stdout to WF-005 `Event`s) stays the adapter's responsibility, supplied as a parser over the backend's output streams (see "Composition" below). The WF-005 files `interface.py`, `runtime.schema.json` and `CONTRACT.md` are not modified by this decision.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a component that performs an effect also describes that effect, and the rest of the system trusts the description. The adapter says what it launched, with which environment, and which isolation it applied; a check then passes because the report says so, not because a separate mechanism observed the effect. Any control keyed on the description is only as strong as the party writing it, and when that party is the one the control is meant to constrain, the control is decorative. The error is invisible in a passing test, because the test reads the same report.

This shape is symmetric, and each mirror case is a place it can reappear:

- **Launch (outbound) and environment (inbound).** The launcher is the effect; the environment it inherits is an input the adapter reads from the host. An adapter that reads the host environment to build its argv has moved host credentials into the launch even if the launch itself goes through a backend. Recognise it wherever a value is read from `os.environ`, a home directory, a credential helper or an agent socket and then passed onward.
- **Produce (adapter, write side) and consume (backend, read side).** A `LaunchSpec` is authored by the adapter, so from the backend's point of view it is untrusted data: argv, workdir and credential names must be validated against the workspace and the grants, not executed or honoured as given. The same holds for any structure the adapter returns and a backend acts on.
- **Self-reported isolation and self-reported cleanup.** `session_started.data.isolation` is a report written by the adapter (`CONTRACT.md`, Events; the addendum of `docs/adr/20261204-harness-capability-contract.md`). The mirror is teardown: a component that claims it stopped a process by signalling a pid it recorded itself, rather than by the backend's verified termination. Recognise it wherever the party that claims an effect is also the party whose claim gates the next step (release of a resource, a success record, a "no survivors" statement).
- **Create and destroy.** A launch that is verified by its own return value, and a cancel that is verified by the same adapter that launched, are the same shape as above: the verifier must be a component that did not perform the effect, or must observe it through a channel the performer does not write.

Any future interface where a call creates an effect and returns a description of it, which a later gate then trusts, has this shape.

## Options considered

### Option A — `LaunchSpec` produced by the adapter; `ExecutionBackend` in the worker package; WF-005 unchanged (chosen)

The adapter describes what to launch; the worker's backend launches it, owns the environment, filesystem, network and cancellation, and hands the adapter the streams to parse. The adapter's `start()` is not used by WF-008 at all.

**Pros:**
- The launch path is owned by code that the isolation claim rests on, so an isolated worker cannot be started by an adapter that did not go through a backend.
- No change to the seven operations, `StartRequest`, the wire schema or the conformance suite. WF-005 and its 0.1.0 ledger are untouched.
- Credential values never appear in the spec: only names, so the spec can be logged, stored and validated before any grant is resolved (I2, AC-3.7).

**Cons:**
- Real adapters (WF-005B/C) must expose a second path, `plan_launch`, to be usable by isolated workers. An adapter that offers only `start()` cannot run isolated.
- Two launch paths exist (the adapter's own `start()` for the existing non-isolated use, and the backend path). The non-isolated path is still able to launch on the host, and that must be stated, not hidden.
- The worker needs its own parser composition, so an adapter's event logic is exercised in two places unless the parser is shared.

### Option B — Extend `StartRequest` with `env`, `network` and `backend` now (rejected)

**Pros:** one entry point; the adapter receives the policy it must honour.

**Cons:** a change to the WF-005 wire-adjacent contract at 0.x, which needs approval and a conformance update, and it would be designed around one adapter (no real adapter exists; `interface.py` is the fake's shape). It also keeps launch inside `start()`, so the bypass remains a matter of the adapter's own code.

**Rejected** because it changes the contract before a second real adapter has shown what the launch surface needs, and it still leaves the launch inside the adapter.

### Option C — Trust adapters to honour a backend they are handed (rejected)

**Pros:** no new types; least code.

**Cons:** the isolation claim then depends on each adapter's goodwill, which is the defect US-9 exists to remove. A reviewer would have to read every adapter to confirm the claim, and a new adapter could regress silently.

**Rejected** because it is the failure this ADR addresses.

### Option D — An in-process wrapper that intercepts `subprocess` inside adapter modules (rejected)

**Pros:** a single choke point without changing the interface; the existing guard for network egress in `conformance/runtime_suite.py` works the same way (lines 80-92).

**Cons:** monkeypatching is bypassable by construction: `ctypes`, `os.posix_spawn`, a direct `_posixsubprocess` call, a `from subprocess import Popen` taken before the patch, or a child process the adapter starts. The suite's own docstring says an in-process guard does not cover a subprocess the adapter spawns (`runtime_suite.py:87-92`). A wrapper that fails open under those cases gives a false claim.

**Rejected** because it is a detection aid, not a boundary, and it cannot be the basis of an isolation claim.

### Option E — Make `plan_launch` a required member of `RuntimeAdapter` now (rejected for this step)

**Pros:** every adapter would have to expose a launch description; the gap closes at the type level.

**Cons:** it is a seventh-operation change to the WF-005 contract, which changes the interface count pinned by a test and the conformance surface, and it is a 0.x change the maintainer has not approved.

**Rejected** for this step; it is the subject of the open question below.

## Composition: how a parser and a backend fit together

The worker never calls `start()`. It drives the following sequence:

1. `adapter.plan_launch(request) -> LaunchSpec` (pure; no process, no environment read). The spec holds `argv`, `required_credential_names`, `workdir` (relative to the workspace), `timeout_s` and `expected_outputs`.
2. The worker validates the spec against the workspace, the grants and the policy. Names that are not granted are refused before anything is launched (AC-3.1, AC-3.2). Grant values are supplied to `launch()` separately and are never in the spec.
3. `backend.launch(spec, workspace, grants, policy, limits) -> WorkerHandle`. The handle exposes the worker's stdout and stderr as byte streams, a stdin writer used for the credential bootstrap, the applied isolation, and an execution identifier.
4. The adapter's **parser** reads the handle's stdout line by line and turns it into WF-005 `Event`s, with the same strict reader rules the fake already follows (`fake/adapter.py:80-107`: line limit, one object with exactly `type` and `data`, validation against `runtime.schema.json`). Parsing is not launching: the parser is the adapter's, and `source` stays as the WF-005 rules say (`harness` for lines read, `adapter` for EOF, deadline or cancel).
5. The applied isolation for `session_started.data.isolation` is taken from the backend's `inspect()` record, **not** from the adapter. The adapter reports the harness's init event; the backend reports what it enforced. This closes the self-report gap for isolated runs without a wire change.
6. `cancel` routes to `backend.cancel(handle)`, and termination is verified by the backend (process group for `host`, container state for `container`), as in AC-7.1. The parser then observes the stream's end and emits the `cancel_requested` terminal only after the stream closes.

This is the same split as E7's `plan_launch` / `attach` (`feasibility.md:211`), with the stream handed over as the parser's input. Event semantics, the transition table and the terminal rules are unchanged, and they are the adapter's to implement.

## Consequences

**Positive:**
- An isolated worker can only be started through a backend that the worker library owns. An adapter cannot obtain an isolated handle by calling its own launch code.
- The WF-005 contract, the conformance suite and the matrix are unchanged, so no existing declaration or test is affected.
- The spec carries names only, so it can be validated, logged and stored without any credential exposure (I2).
- The isolation value in `session_started` for an isolated run is evidence from the backend, not a claim from the adapter.

**Negative / trade-offs:**
- WF-005B and WF-005C must provide `plan_launch` and a stream parser to be used by WF-009 for isolated work. Until they do, isolated execution has no real harness to run.
- The adapter's own `start()` still launches on the host, and the non-isolated path keeps the inherited-environment behaviour. This ADR does not remove it; it only ensures isolated workers never take it. Documentation must say so.
- A new protocol and two backend types are added to the worker package, and each needs its own tests.

**Risks:**
- **An adapter bypasses the backend in-process.** The conformance test (below) cannot prevent this. Mitigation: the worker library never accepts a handle it did not create, and an isolated worker reports only what its backend enforced. An adapter that bypasses the backend produces an unisolated run, which is labelled as such, not an isolated one.
- **The conformance test is a tripwire, not a proof.** It can assert, at test time, that the `plan_launch` path calls no launch primitive (for example by patching `subprocess.Popen`, `os.posix_spawn`, `os.fork`, `os.exec*` and `os.environ` reads to fail), and that no adapter module imports a process or environment primitive (an AST scan). Both are bypassable by `ctypes` or by a child that an adapter starts through another route. The test is claimed as a regression check for the supported path, and the isolation claim rests on the backend, not on the test.
- **`plan_launch` returns argv the backend trusts too far.** Mitigation: the backend executes argv directly (no shell), confines `workdir` to the workspace, and refuses any credential name not granted.
- **Two parsers.** If the worker's parser and the adapter's `start()` parser drift apart, a stream is read differently on each path. Mitigation: one parser module, called from both.

## Conformance test to add (the "adapter never launches" test)

A test in the WF-008 suite, not in the WF-005 conformance suite:

- For each adapter that declares a `LaunchSpec` path, run `plan_launch` with process and environment primitives patched to fail, and assert that the result is a `LaunchSpec` and that no primitive was called.
- Run the same adapter through the `HostBackend` with a recording backend and assert that the recorded launch is the only process started, and that the parser's events match the scripted stream.
- Scan the adapter's modules (AST) for imports of `subprocess`, `multiprocessing`, `pty`, `ctypes`, and `os.exec*`/`os.spawn*`/`os.fork`, and for reads of `os.environ`. This is a regression tripwire, labelled as such in the test's docstring.

## Open questions for the maintainer

1. **Promote `LaunchSpec` into the WF-005 contract.** Should `plan_launch` (and the `LaunchSpec` shape) become a 0.x minor addition to the contract once WF-005B exists, so that every runtime adapter exposes it on the wire of the contract rather than only in the WF-008 package? The trade-off is a contract change on the strength of one real adapter, which the stability gate in `CONTRACT.md` is designed to prevent. This ADR does not decide it.
2. **Whether the non-isolated `start()` path remains supported** for trusted host execution once the backend path exists, or is deprecated for WF-009 use.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
