# 20261207 — Execution Backends Own Process Launch; Adapters Produce a LaunchSpec

**Date:** 2026-12-07  
**Status:** Proposed (WF-008 plan revision 3 in review) — requires explicit maintainer approval (touches the WF-005 boundary)  
**Deciders:** WellForge maintainers (WF-008 owner; WF-005 owner must concur, because the change sits beside the runtime interface)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/backends/`, beside `adapters/runtime/wellforge_harness/`; the WF-005 contract files are not changed). Citations below without a path refer to `specs/20261207-workspace-isolation/`.

---

## Context

Today a runtime adapter's `start()` is the only launch path. The adapter itself decides argv, environment, working directory and, implicitly, network. `StartRequest` carries `prompt`, `cwd`, `agent`/`command`, `permissions`, `isolation`, `timeout_s` and an opaque `metadata` bag, and has no field for an environment, a network policy or a backend (`adapters/runtime/wellforge_harness/interface.py:98-107`). The `RuntimeAdapter.start` docstring says that `start` creates the execution and will "launch the harness" (`interface.py:234`). A real adapter (WF-005B Claude Code, WF-005C Codex) that launches on the host with the controller's inherited environment would bypass any execution backend that WF-008 builds, by construction (E7, `feasibility.md:206-211`). US-9 requires that the backend, not the adapter, starts the process (AC-9.1, AC-9.3; `spec.md:378-385`). The deployment profiles add a second constraint: isolated work runs only in the autonomous isolated profile, under the control-plane identity, and the `host` backend exists only in the trusted-development profile (`spec.md:88-102`; `docs/adr/20261207-reference-deployment.md`). WF-005 stays unchanged unless enforcement needs a minimal, approved extension (D8, `spec.md:585`). Plan revision 3 also replaces the Docker CLI with a minimal Engine API client (Q1, `plan.md:560-580`), because the CLI executes plugins, contexts and configuration that the closure check cannot see (`design-rereview.md:9-10`).

## Decision

We will add, beside the unchanged `RuntimeAdapter`, a small `LaunchSpec` value (argv, required credential **names**, workdir relative to the workspace, timeout, expected outputs) that an adapter may produce from a `StartRequest` through a pure `plan_launch` call. We will add an `ExecutionBackend` protocol — `launch(spec, workspace, grants, policy, limits) -> WorkerHandle`, `cancel`, `wait`, `inspect` — implemented by `HostBackend` and `ContainerBackend` in the WF-008 worker package (`forgeworker/backends/base.py`, `host.py`, `container.py`; plan P10). Launch, environment, filesystem, network and cancellation belong to the backend. The worker library accepts only `LaunchSpec`s and never calls an adapter's `start()`.

`ContainerBackend` speaks to the Docker daemon only through the minimal stdlib Docker Engine API client (`forgeworker/dockerapi.py`; Q1, `plan.md:560-580`) over an explicit socket path that the closure check validates (Q6, `plan.md:690-695`). It runs no Docker CLI, no CLI plugin, no context and no CLI configuration (`design-rereview.md:9-10`). Every `ContainerBackend` operation that mutates run resources is fenced per operation under the attempt lock, seal and journal (`docs/adr/20261207-external-operation-fencing.md`; Q3, `plan.md:626-661`); launch goes through that per-operation rule, including the one bounded credential-bootstrap hold. The backend records and checks node identity, daemon identity and the guest `boot_id` on every operation (Q4, `plan.md:663-676`). The backend accepts launch and cancel calls only from the trusted caller, which is a process running as the control-plane identity on the node (Q5, `plan.md:678-686`). The deployment profile decides which backend may run (`docs/adr/20261207-reference-deployment.md`). The WF-005 files `interface.py`, `runtime.schema.json` and `CONTRACT.md` are not modified by this decision.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a component that performs an effect also describes that effect, and the rest of the system trusts the description. The adapter says what it launched, with which environment, and which isolation it applied. A check then passes because the report says so, not because a separate mechanism observed the effect. Any control keyed on the description is only as strong as the party writing it, and when that party is the one the control is meant to constrain, the control is decorative. A test that inspects the performing component's own code for a launch primitive has the same shape: it reads the component's account of itself. It detects a mistake on the paths it can see, and it says nothing about an effect routed through a path it does not list. The error is invisible in a passing test, because the test reads the same report.

The same shape appears when the effect is delegated to an intermediary. A backend that hands the operation to a tool it invokes by name (a CLI, or a client that resolves endpoints, contexts, plugins and configuration for itself) inherits everything that intermediary discovers and loads, and the claim about the effect is only as good as the intermediary's own lookup. The trusted check names one executable and the tool executes another (`design-rereview.md:7-10`).

This shape is symmetric, and each mirror case is a place it can reappear:

- **Launch (outbound) and environment (inbound).** The launcher is the effect; the environment it inherits is an input the adapter reads from the host. An adapter that reads the host environment to build its argv has moved host credentials into the launch even if the launch itself goes through a backend. Recognise it wherever a value is read from `os.environ`, a home directory, a credential helper or an agent socket and then passed onward.
- **Produce (adapter, write side) and consume (backend, read side).** A `LaunchSpec` is authored by the adapter, so from the backend's point of view it is untrusted data. Its argv, workdir and credential names must be validated against the workspace and the caller's grants, not executed or honoured as given. A declared credential name is a request, and the grant decides. The same holds for any structure an adapter returns and a backend acts on.
- **Self-reported isolation and self-reported cleanup.** `session_started.data.isolation` is a report written by the adapter (`CONTRACT.md`, Events; the addendum of `docs/adr/20261204-harness-capability-contract.md`). The mirror is teardown: a component that claims it stopped a process by signalling a pid it recorded itself, rather than by the backend's verified termination. Recognise it wherever the party that claims an effect is also the party whose claim gates the next step: release of a resource, a success record, a "no survivors" statement.
- **Create and destroy.** A launch verified by its own return value, and a cancel verified by the same adapter that launched, are the same shape as above. The verifier must be a component that did not perform the effect, or must observe it through a channel the performer does not write. For containers, the channel is the daemon state of the recorded id, read through the fenced journal.
- **Delegated tool and its own lookups.** A client or CLI the backend calls to perform an effect loads plugins, contexts, configuration and environment-defined endpoints that the backend never named. Recognise it wherever a trusted path invokes a tool by name, or a client that resolves its own endpoint or extensions, rather than speaking the protocol it is responsible for.
- **Absent report read as absent effect.** A timeout, a reset or a missing response is an absence of evidence, not evidence that the effect did not happen: a daemon may have executed a request whose response never arrived. Recognise it wherever a failed or unanswered call is read as "nothing happened" in a retry, a reassignment or a cleanup decision, and wherever the absence of a daemon object is read as proof that the object was never created.
- **Detection presented as prevention.** A check that catches a regression on the supported path (a tripwire) and a boundary that stops an effect are different things. Recognise the shape wherever a passing check is cited as proof that an effect cannot happen.

Any future interface where a call creates an effect and returns a description of it, which a later gate then trusts, has this shape.

## Options considered

### Option A — `LaunchSpec` produced by the adapter; `ExecutionBackend` in the worker package; WF-005 unchanged (chosen)

The adapter describes what to launch. The worker's backend launches it, owns the environment, filesystem, network and cancellation, and hands the adapter the streams to parse. The adapter's `start()` is not used by WF-008 at all.

**Pros:**
- The launch path is owned by code that the isolation claim rests on, so an isolated worker cannot be started by an adapter that did not go through a backend.
- No change to the seven operations, `StartRequest`, the wire schema or the conformance suite. WF-005 and its 0.1.0 ledger are untouched.
- Credential values never appear in the spec: only names. The spec can therefore be validated, logged and stored before any grant is resolved (I2, AC-3.7).
- Container operations that change daemon state are journaled and fenced, so a stale controller cannot create or start a resource after recovery has declared the attempt sealed (I10; Q3).
- The Docker Engine API client removes the CLI from the trusted path, so no plugin or client configuration is executed on it (Q1).

**Cons:**
- Real adapters (WF-005B/C) must expose a second path, `plan_launch`, plus a stream parser, to be usable by isolated workers. An adapter that offers only `start()` cannot run isolated.
- Two launch paths exist: the adapter's own `start()` for the existing non-isolated use, and the backend path. The non-isolated path can still launch on the host, and that must be stated, not hidden.
- The worker needs its own parser composition, so an adapter's event logic is exercised in two places unless the parser is shared.
- Each container mutation takes the attempt lock for a bounded step and writes journal lines, which adds latency and a recovery path to every resource change.
- The Engine API client is code this project maintains. It must pin a supported API range and reject other versions (Q1, `plan.md:564-566`).

### Option B — Extend `StartRequest` with `env`, `network` and `backend` now (rejected)

**Pros:** one entry point; the adapter receives the policy it must honour.

**Cons:** a change to the WF-005 wire-adjacent contract at 0.x, which needs approval and a conformance update. It would be designed around one adapter, because no real adapter exists yet and `interface.py` is the fake's shape. It also keeps launch inside `start()`, so the bypass remains a matter of the adapter's own code.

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

**Cons:** it is a seventh-operation change to the WF-005 contract, which changes the interface count pinned by a test and the conformance surface. It is a 0.x change the maintainer has not approved.

**Rejected** for this step. It is the subject of open question 1.

## Composition: how a parser and a backend fit together

The worker never calls `start()`. It drives the following sequence.

1. `adapter.plan_launch(request) -> LaunchSpec`. This is pure: it reads no process state and no environment. The spec holds `argv`, `required_credential_names`, `workdir` (relative to the workspace), `timeout_s` and `expected_outputs`.
2. The worker validates the spec against the workspace, the grants and the policy, before anything is launched. The workdir is confined to the workspace. The argv is executed directly, with no shell. Every grant name must be in `required_credential_names`, and a name that is not granted is refused (AC-3.1, AC-3.2; F15, `plan.md:303`). Grant values are supplied to `launch()` separately and never appear in the spec. The grants and any `unrestricted` policy must carry a caller-side authorization record from the trusted caller; the record is stored, and it is not treated as proof (Q5, `plan.md:683-685`).
3. `backend.launch(spec, workspace, grants, policy, limits) -> WorkerHandle`. The handle exposes the worker's stdout and stderr as byte streams, a stdin writer used for the credential bootstrap (E3), the applied isolation, and an execution identifier.
   - `HostBackend` builds the child environment explicitly from the allowlist and grants, starts the child in its own process group, and acquires only run-scoped resources (workspace directory, temp directory, socket directory; P11, `plan.md:26`). It makes no isolation claim, and it runs only in the trusted-development profile (AC-1.3, `plan.md:486`).
   - `ContainerBackend` talks to one explicit endpoint through the Engine API client (Q1). The socket path is validated by the closure check. Before each operation the daemon ID, the node identity and the recorded guest `boot_id` are checked (Q4, `plan.md:663-676`). No CLI, plugin, context, configuration file or `DOCKER_*` variable is consulted (`plan.md:572-574`). Launch is the fenced sequence of `plan.md:635-643`: `containers/create`, then an attach (hijacked stream), then `containers/{id}/start`, then the grants JSON written to stdin and stdin closed, all within one bounded credential-bootstrap hold under the attempt lock. The lock is then released, and output streaming continues outside it (reading is not an external effect). Each create, start, kill or removal is an effect intent recorded under WF-007, with a `may_execute` journal line that is fsynced before the request bytes are written and an outcome line after the response (Q1, `plan.md:575-580`; Q3). Confirmation follows verified removal (`docs/adr/20261207-external-operation-fencing.md`; AC-2.6, `plan.md:488`). It runs only in the autonomous isolated profile (AC-1.2, `plan.md:485`).
4. The adapter's **parser** reads the handle's stdout line by line and turns it into WF-005 `Event`s, with the same strict reader rules the fake already follows (`fake/adapter.py:80-107`: line limit, one object with exactly `type` and `data`, validation against `runtime.schema.json`). Parsing is not launching: the parser is the adapter's, and `source` stays as the WF-005 rules say (`harness` for lines read, `adapter` for EOF, deadline or cancel).
5. The applied isolation for `session_started.data.isolation` is taken from the backend's `inspect()` record, **not** from the adapter. For a container, the record is checked against the recorded image `Id`, the labels and the endpoint's daemon ID. The adapter reports the harness's init event; the backend reports what it enforced. This closes the self-report gap for isolated runs without a wire change.
6. `cancel` routes to `backend.cancel(handle)`. Termination is verified by the backend, never by the adapter:
   - For `ContainerBackend`: a kill request by recorded id (`containers/{id}/kill`), then polling the container state (`containers/{id}/json`), then removal by recorded id (`DELETE containers/{id}` with `v=1&force=1`) (Q1, `plan.md:566-571`; Q3, `plan.md:641-642`). A daemon that is unavailable, whose ID changed, or whose continuity evidence is missing yields `unknown`, never verified termination (Q4, `plan.md:670-676`; AC-7.6, `plan.md:507`). Containers never have a restart policy (`plan.md:659-661`).
   - For `HostBackend`: the process group, with recorded (pid, start time) pairs and a canary process. On macOS, where process environments may be unreadable, an unverified termination is reported as `termination_unverified` and blocks cleanup and reassignment (F9, `plan.md:297`; AC-7.2, `plan.md:500`).
   - The parser then observes the stream's end and emits the `cancel_requested` terminal only after the stream closes.

This is the same split as E7's `plan_launch` / `attach` (`feasibility.md:211`), with the stream handed over as the parser's input. Event semantics, the transition table and the terminal rules are unchanged, and they are the adapter's to implement.

## Consequences

**Positive:**
- An isolated worker can only be started through a backend that the worker library owns. An adapter cannot obtain an isolated handle by calling its own launch code.
- The WF-005 contract, the conformance suite and the matrix are unchanged, so no existing declaration or test is affected.
- The spec carries names only, so it can be validated, logged and stored without credential exposure (I2).
- The isolation value in `session_started` for an isolated run is evidence from the backend, not a claim from the adapter.
- Container resource changes are fenced: a stale controller cannot create or start after recovery has sealed the attempt (I10; Q3).
- No CLI, plugin, context or CLI configuration is executed on the trusted path (Q1; `design-rereview.md:9-10`).
- Launch and cancel are accepted only from the trusted caller, the control-plane identity (Q5, `plan.md:680-682`).

**Negative / trade-offs:**
- WF-005B and WF-005C must provide `plan_launch` and a stream parser before WF-009 can use them for isolated work. Until they do, isolated execution has no real harness to run.
- The adapter's own `start()` still launches on the host with the inherited-environment behaviour. This ADR does not remove it. It only ensures isolated workers never take it. WF-009 must not use `start()` for isolated or unattended untrusted work, and the documentation must say so (open question 2).
- Every container mutation pays for a bounded lock hold, a `may_execute` journal line before the request and an outcome line after it, and a daemon, node and `boot_id` continuity check (Q3, Q4). The lock is local to one host. Nodes are independent, there is no shared or synchronized SQLite, and recovery from a different host is refused (D7, `spec.md:537-542`; Q4).
- The Engine API client is project code that must be maintained, tested against the pinned API range, and reviewed for its bounded-response and timeout rules (Q1, `plan.md:572-574`).
- A new protocol and two backend types are added to the worker package, and each needs its own tests.

**Risks:**
- **An adapter bypasses the backend in-process.** The tripwire test (below) cannot prevent this, and the adapter is trusted code in the control plane's own package, so this is a regression risk, not an attacker model. Mitigation: the worker library never accepts a handle it did not create, and an isolated worker reports only what its backend enforced. A run that bypasses the backend is unisolated, and it is labelled as such, not reported as isolated.
- **The conformance test is a tripwire, not a proof.** It can assert, at test time, that the `plan_launch` path calls no launch primitive (for example by patching `subprocess.Popen`, `os.posix_spawn`, `os.fork`, `os.exec*` and `os.environ` reads to fail), and that no adapter module imports a process or environment primitive (an AST scan). Both are bypassable by `ctypes`, or by a child that an adapter starts through another route. The test is a regression check for the supported path. The isolation claim rests on the backend, not on the test (AC-9.3, `plan.md:501`).
- **`plan_launch` returns argv the backend trusts too far.** Mitigation: the backend executes argv directly (no shell), confines `workdir` to the workspace, and refuses any credential name not granted.
- **Two parsers.** If the worker's parser and the adapter's `start()` parser drift apart, a stream is read differently on each path. Mitigation: one parser module, called from both.
- **Daemon restart, VM restart or daemon replacement.** A legitimate daemon or VM restart keeps the daemon ID and changes the guest `boot_id`: containers that are not running are terminated, none is restarted, and a `start` refuses when the `boot_id` recorded at `create` has changed (Q3, `plan.md:659-661`; Q4, `plan.md:670-676`). A replaced daemon (ID changed, sentinel volume missing, endpoint changed, or a restored or cloned data root with the same ID) yields `unknown` for every resource obligation, never verified termination (Q4; `design-rereview.md:35-37`, F5). A restarted daemon whose state cannot be read also yields `unknown` (E11-B4).
- **A timed-out mutating request may have executed.** A `may_execute` line without a conclusive outcome leaves the obligation `unknown`. The next verification inspects the daemon under the recorded ID. Reassignment is concluded safe only when every obligation is released or never created, on the recorded daemon with continuity intact, and never from a disconnect or from current invisibility alone (Q1, `plan.md:575-580`; Q3, `plan.md:655-658`; D6, `spec.md:532-534`).

## Tripwire: the "adapter never launches" test (detection, not prevention)

A test in the WF-008 suite, not in the WF-005 conformance suite. It is labelled a tripwire in its docstring and in the test name.

- For each adapter that declares a `LaunchSpec` path, run `plan_launch` with process and environment primitives patched to fail, and assert that the result is a `LaunchSpec` and that no primitive was called.
- Run the same adapter through the `HostBackend` with a recording backend, and assert that the recorded launch is the only process started and that the parser's events match the scripted stream.
- Scan the adapter's modules (AST) for imports of `subprocess`, `multiprocessing`, `pty`, `ctypes`, and `os.exec*`, `os.spawn*` or `os.fork`, and for reads of `os.environ`.

A passing tripwire is evidence that the supported path has not regressed. It is not evidence that an adapter cannot launch. The prevention rests on the backend owning launch and on the worker library refusing handles it did not create (AC-9.3 as revised, `plan.md:501`).

## Open questions for the maintainer

1. **Promote `LaunchSpec` into the WF-005 contract.** Should `plan_launch` (and the `LaunchSpec` shape) become a 0.x minor addition to the contract once WF-005B exists, so that every runtime adapter exposes it on the wire of the contract rather than only in the WF-008 package? The trade-off is a contract change on the strength of one real adapter, which the stability gate in `CONTRACT.md` is designed to prevent. This ADR does not decide it.
2. **Whether the non-isolated `start()` path remains supported** for trusted host execution once the backend path exists, or is deprecated for WF-009 use. The isolated path cannot use it under the deployment profiles in any case.

## History

- **2026-12-07 — rewritten for WF-008 plan revision 2 (status unchanged: proposed, requires maintainer approval).** Sources: `plan.md:281-511`, `design-review.md`, `spec.md:88-102`.
  - The "adapter never launches" test is now described as a tripwire (detection, not prevention), with its limits stated (AC-9.3 as revised, `plan.md:501`; F1, `design-review.md:10`).
  - Launch is owned by `HostBackend` and `ContainerBackend`. The `host` backend is trusted-development only, with environment construction only (AC-1.3, `plan.md:486`).
  - `ContainerBackend` operations go through the attempt lock, seal and journal, and are fenced (R2; I10).
  - The container endpoint is bound explicitly, by path and recorded daemon ID (R3; AC-5.4).
  - Deployment profiles are referenced (R1; `docs/adr/20261207-reference-deployment.md`).
  - Citations were corrected to the current line numbers. The quotation of the `RuntimeAdapter.start` docstring was not exact and now reads "launch the harness" (`interface.py:234`).
- **2026-12-07 — revised for WF-008 plan revision 3 (status: Proposed (WF-008 plan revision 3 in review) — requires explicit maintainer approval (touches the WF-005 boundary)).** Sources: `spec.md:460-549` (D1–D9), `plan.md:554-744` (Q1–Q6, AC → deliverable), `design-rereview.md:7-17`.
  - `ContainerBackend` speaks the minimal stdlib Docker Engine API client (`forgeworker/dockerapi.py`), not the CLI, over a socket path validated by the closure check (Q1, `plan.md:560-580`; Q6, `plan.md:690-695`; `design-rereview.md:9-10`). The Decision, Composition step 3, step 6 and Consequences were updated; the `-H unix://` plus `--config` form was removed.
  - Launch goes through the per-operation fencing rules: the single bounded credential-bootstrap hold, `may_execute` before each mutating request and an outcome after it, and no lock held for the worker's lifetime (Q3, `plan.md:635-661`; D6, `spec.md:526-535`). Composition step 3 and the Consequences were updated.
  - Node and daemon continuity: durable node identity, daemon ID, sentinel volume and `boot_id`, with the interpretation of restart versus replacement (Q4, `plan.md:663-676`; D7, `spec.md:537-542`). Composition step 3 and the Risks were updated.
  - The trusted invocation boundary: launch and cancel are accepted only from the control-plane identity, and authorization records are stored, not treated as proof (Q5, `plan.md:678-686`; D4, `spec.md:504-510`). The Decision and Composition step 2 were updated.
  - Failure shape: two symmetric cases were added, a delegated tool with its own lookups and an absent report read as an absent effect (`design-rereview.md:7-10`; `plan.md:575-580`).
  - Citation corrections: the `D8` citation was moved to `spec.md:585`; the Q-section citations are now to revision 3.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
