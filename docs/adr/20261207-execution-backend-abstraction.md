# 20261207 — Execution Backends Own Process Launch; Adapters Produce a LaunchSpec

**Date:** 2026-12-07  
**Status:** Proposed (consolidated WF-008 plan in review) — requires explicit maintainer approval (touches the WF-005 boundary)  
**Deciders:** WellForge maintainers (WF-008 owner; WF-005 owner must concur, because the change sits beside the runtime interface)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/backends/`, beside `adapters/runtime/wellforge_harness/`; the WF-005 contract files are not changed)

---

## Context

Citations of the form `plan.md §N :L` refer to `specs/20261207-workspace-isolation/plan.md` (commit `94df951`), section N, lines L. This ADR cites the plan and restates it only where a reader needs the rule to recognise the situation (`plan.md §18 :881-883`: ADR-eb is "citations only"). WF-008 must make the backend, not the adapter, the owner of process launch, because isolation claims rest on that ownership (`plan.md §12` AC-9.1 `plan.md:720`). The adapter's `LaunchSpec` is data, and it is validated before use (`plan.md §2 :66-68`). WF-005 stays unchanged (`plan.md §12` AC-9.1 `plan.md:720`). Two backends exist, `host` and `container` (`plan.md §12` AC-1.1 `plan.md:669`), and each declares its enforced properties as data (`plan.md §3 :93-114`).

## Decision

We will add, beside the unchanged WF-005 `RuntimeAdapter`, a `LaunchSpec` value that an adapter produces, and an `ExecutionBackend` that owns launch, environment, filesystem, network and cancellation. Both live in the WF-008 worker package: `forgeworker/backends/{base,host,container}.py` (`plan.md §5 :151`). The backend is the only component that starts a worker process. Its `ContainerBackend` speaks to the daemon only through the Docker Engine API client over a validated endpoint, and every daemon-changing operation is fenced (`plan.md §6 :219-227`, `plan.md §8.2 :437-444`). The `host` backend runs only on trusted-development nodes and makes no isolation claim (`plan.md §12` AC-1.3 `plan.md:671`).

The field list and method signatures of `LaunchSpec` and `ExecutionBackend` are not fixed in `plan.md`. They are left to T12 (`plan.md §16 :858-868`). Open points are listed at the end of this ADR.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a component that performs an effect also describes that effect, and the rest of the system trusts the description. The party that launches reports what it launched, with which environment, and which isolation it applied. A check then passes because the report says so, not because a separate mechanism observed the effect. Any control keyed on the description is only as strong as the party writing it, and when that party is the one the control constrains, the control is decorative. A test that inspects the performing component's own code for a launch primitive reads that component's account of itself. It detects a mistake on the paths it can see, and it says nothing about an effect routed through a path it does not list. The error is invisible in a passing test, because the test reads the same report.

The same shape appears when the effect is delegated to an intermediary. A backend that hands an operation to a tool it invokes by name (a CLI, or a client that resolves endpoints, contexts, plugins and configuration for itself) inherits everything that intermediary discovers and loads. The claim about the effect is only as good as the intermediary's own lookup, and the trusted check names one executable while another one runs.

This shape is symmetric, and each mirror case is a place it can reappear:

- **Launch (outbound) and environment (inbound).** The launcher is the effect, and the environment it inherits is an input read from the host. An adapter that reads the host environment, a home directory, a credential helper or an agent socket, and passes the result onward has moved host state into the launch even when the launch goes through a backend. Recognise it wherever a value is read from `os.environ`, a home directory or an agent socket and then passed onward.
- **Produce (adapter, write side) and consume (backend, read side).** A `LaunchSpec` is authored by the adapter, so the backend treats it as untrusted data. Its argv, workdir and credential names are validated against the workspace and the grants, and never executed or honoured as given (`plan.md §2 :68`). A declared credential name is a request, and the grant decides (`plan.md §10.1 :612`). The same holds for any structure an adapter returns and a backend acts on.
- **Self-reported isolation and self-reported cleanup.** An isolation value written by the party whose launch it describes is a report. The mirror is teardown: a component that claims it stopped a process by signalling a pid it recorded itself, rather than by verified termination. Recognise it wherever the party that claims an effect is also the party whose claim gates the next step: release of a resource, a success record, a "no survivors" statement.
- **Create and destroy.** A launch verified by its own return value, and a cancel verified by the same component that launched, are the same shape. The verifier must be a component that did not perform the effect, or must observe it through a channel the performer does not write. For containers, that channel is the daemon state of the recorded id, read through the fenced journal (`plan.md §8.4 :455-460`, `plan.md §7.2`).
- **Delegated tool and its own lookups.** A client or CLI the backend calls to perform an effect loads plugins, contexts, configuration and environment-defined endpoints that the backend never named. Recognise it wherever a trusted path invokes a tool by name, or a client that resolves its own endpoint or extensions, rather than speaking the protocol it is responsible for (`plan.md §6 :219-222`).
- **Absent report read as absent effect.** A timeout, a reset or a missing response is an absence of evidence. A daemon may have executed a request whose response never arrived. Recognise it wherever a failed or unanswered call is read as "nothing happened" in a retry, a reassignment or a cleanup decision, and wherever the absence of a daemon object is read as proof that the object was never created (`plan.md §6 :224-227`, `plan.md §8.5 :471-472`, `plan.md §8.6 :478-487`).
- **Detection presented as prevention.** A check that catches a regression on the supported path (a tripwire) and a boundary that stops an effect are different things. Recognise the shape wherever a passing check is cited as proof that an effect cannot happen (`plan.md §12` AC-9.3 `plan.md:722`).

Any future interface where a call creates an effect and returns a description of it, which a later gate then trusts, has this shape.

## 1. Trusted invocation boundary (`plan.md §5.1 :159-165`)

The trusted caller is a process running as the control-plane identity on the node. The library and CLI refuse euid 0. On autonomous nodes they refuse unless the euid equals the configured service uid (`host_not_trusted`). No listening socket, spool or privileged interface is exposed. Caller-side authorization records are recorded as evidence, never as proof. Launch and cancel are accepted only from the trusted caller (`plan.md §12` AC-16.3 `plan.md:752`). The interpreter runs `-I -S` from the protected installation, with `PYTHON*`, `DYLD_*` and `LD_*` absent. Its presence is refused at start (`plan.md §5.1 :164-165`, `plan.md §5.3`).

## 2. Process-role model (M5, `plan.md §5.2 :167-185`)

| Role | Count | May take `ops.lock` | May terminate |
|---|---|---|---|
| `controller` | exactly one per attempt per node, enforced by `ctl.lock` (flock held for the process lifetime) | yes, bounded holds only | nothing but its own children |
| `verifier` (`reconcile_attempt`, recovery inspector in reconcile mode) | any number; one holds the lock at a time | yes, bounded per step | only a registered `controller` of the **same attempt**, whose identity is verified |
| `inspector` (read-only: `inspect_attempt`, `doctor`) | any | **no** | nothing |
| `scheduler` (WF-009) | — | no | nothing via WF-008 |
| `admin` (retire, reprovision, runtime register) | one per node at a time (`node.lock`) | runtime lock only | nothing |

- **Process identity** is (pid, kernel process start time, node boot epoch, pgid, random per-process token), recorded at registration (`plan.md §5.2 :177-179`).
- **Termination rule.** A verifier signals a controller only if its registration record names role `controller` and this attempt, the boot epoch is current, the live process's start time equals the record, and pgid equals pid. Linux uses `pidfd_open`, re-verification and `pidfd_send_signal`. macOS uses verify, `kill`, then re-verify, and the residual pid-reuse race is stated (`plan.md §15 :831`). A group kill happens only while the verified leader is alive (`plan.md §5.2 :179-184`).
- A verifier never signals another verifier, the scheduler, an admin, an unregistered or unidentifiable process, or anything after its own deadline. Exit is verified by lock acquisition plus start-time mismatch or absence of the pid (`plan.md §5.2 :184-185`).

## 3. `LaunchSpec` and `ExecutionBackend` (`plan.md §2 :68`, `plan.md §3 :93-114`, `plan.md §5 :151`, `plan.md §12` AC-1.1, AC-1.3, AC-9.1)

- The adapter's `LaunchSpec` is untrusted data and is validated before use (`plan.md §2 :68`).
- The backend is the only launcher. `host` and `container` are the two backends, and each declares its enforced properties as data (AC-1.1 `plan.md:669`, `plan.md §3`).
- `host` requires `trusted_host=True`, exists only on trusted-development nodes, is labelled in every record, builds the environment explicitly, and is refused on autonomous nodes (AC-1.3 `plan.md:671`, `plan.md §3 :95`).
- `container` is available for an autonomous isolated request only when closure, endpoint and continuity, and the runtime self-test all pass. Otherwise it refuses with a distinct error and launches nothing. It never falls back to `host` (`plan.md §3 :97`, AC-1.2 `plan.md:670`).
- Credential values never appear in the `LaunchSpec`. Grants are supplied separately and delivered only by the bootstrap hold (`plan.md §8.3 :446-453`, `plan.md §10.3 :620-623`).

## 4. Docker Engine API client (`plan.md §6 :219-252`)

The client uses `http.client` over `AF_UNIX`, with `SOCK_CLOEXEC`, an explicit socket path that the closure check validates, and no contexts, environment, configuration, CLI or plugins. It uses the pinned prefix `/v1.43/`, and the daemon must report `ApiVersion ≥ 1.43` and `MinAPIVersion ≤ 1.43` (`plan.md §6 :219-224`). Responses are parsed strictly, with a size cap and a depth limit. The coverage table (`plan.md §6 :229-248`) is the complete list of endpoints. Exec, build, pull, logs, commit, events, plugins, swarm and the Docker CLI are not used anywhere (`plan.md §6 :250`). Containers are created from `sha256:<recorded Id>`, and the API never pulls (`plan.md §6 :251-252`).

## 5. Fencing reference (`plan.md §8.1–8.6`, `plan.md §8.9`)

- **Files and locks.** Per attempt: `ctl.lock`, `ops.lock`, `seal` and `ops.journal`, under the service-owned runs root. Per runtime: `rt.lock` and `rt.journal`. None is unlinked or replaced while the attempt has a non-terminal obligation (`plan.md §8.1 :417-422`).
- **Per-operation rule.** Every mutating operation takes `ops.lock`, checks the seal, the node binding, runtime and daemon continuity and the epoch, appends `may_execute` and fsyncs it **before** the first request byte, sends the request, and appends the outcome. Reads take no lock (`plan.md §8.2 :437-444`).
- **Outcomes.** Only a 2xx response with a parsed id or body is a conclusive positive. No response, error or disconnect is ever a conclusive negative (`plan.md §6 :224-227`).
- **Time.** No elapsed-time window on any clock establishes that an earlier Docker mutation completed or cannot execute (`plan.md §8.5 :471-472`). Deadlines use a sleep-inclusive clock (`plan.md §8.5 :464-468`).
- **Settlement.** A name is used by exactly one create request, and a missing `may_execute` line is proof that the request was never sent. Settlement of unknown outcomes uses tombstones, removal by id and barriers (`plan.md §8.6 :475-488`, `plan.md §8.7 :490-504`).
- **Epoch.** No container created in an earlier daemon epoch is started. It is removed instead (`plan.md §8.9 :535`, `plan.md §6 :238`).
- **ADR reference.** The full fencing rule is in `docs/adr/20261207-external-operation-fencing.md`, which is rewritten separately (`plan.md §18 :881-883`).

## 6. Cancellation and termination (`plan.md §8.4 :455-460`, `plan.md §3 :114`)

- **Container.** The kill is sent by recorded id (`containers/{id}/kill`). Termination is then verified by inspecting the state by id on verified continuity. The container is removed by id with `DELETE ?force=1&v=1`, and the removal is verified by a 404 by id (`plan.md §6 :240-241`).
- **Host.** `killpg` is applied to the recorded leader after its identity is verified. The verification uses (pid, start time) pairs and a canary. On macOS, an unverified remainder makes the obligation `unknown`, which blocks release and reassignment (`plan.md §8.4 :458-460`, AC-7.2 `plan.md:713`).
- A daemon that is unavailable, changed its ID, or lost its continuity evidence yields `unknown`, never verified termination (`plan.md §8.9 :537-538`, AC-7.6 `plan.md:717`).

## Tripwire: the "adapter never launches" test (detection, not prevention)

A test in the WF-008 suite, not in the WF-005 conformance suite. It is labelled a tripwire in its name and docstring (`plan.md §12` AC-9.3 `plan.md:722`).

- It verifies, for each adapter that declares a `LaunchSpec` path, that `plan_launch`-style code runs with process and environment primitives patched to fail, and that it produces a `LaunchSpec` without calling any of them.
- It scans the adapter's modules for imports of process-creation and environment primitives.

A passing tripwire is evidence that the supported path has not regressed. It is not evidence that an adapter cannot launch. Prevention rests on the backend owning launch (AC-9.3 `plan.md:722`, `plan.md §12` AC-9.1 `plan.md:720`). The tripwire is bypassable by a native call that does not go through the patched primitives, and by a child that an adapter starts by another route. Neither is covered by the test.

## Consequences

**Positive:**
- An isolated worker is launched only through a backend that the worker package owns (`plan.md §5 :151`, `plan.md §12` AC-9.1 `plan.md:720`).
- The WF-005 contract, the conformance suite and the fake adapter are unchanged (`plan.md §12` AC-9.1 `plan.md:720`).
- The Docker client removes the CLI from the trusted path, so no plugin, context or client configuration runs on it (`plan.md §6 :219-222`).
- Every daemon-changing call is fenced, so a stale controller cannot create or start after recovery has sealed the attempt (`plan.md §8.2 :437-444`, AC-14.1 `plan.md:740`).
- Launch and cancel are accepted only from the trusted caller (`plan.md §5.1 :161-165`).

**Negative / trade-offs:**
- WF-005B and WF-005C must provide a launch description and a stream parser before WF-009 can use them for isolated work. Until then isolated execution has no real harness to run (`plan.md §12` AC-3.9 `plan.md:689`).
- An adapter's own `start()` still launches on the host with the inherited environment. This ADR does not remove it. It ensures only that isolated workers never take that path (see open questions).
- Every container mutation pays for a bounded lock hold, a journal line before and after the request, and a continuity check (`plan.md §8.2`, `plan.md §8.9`).
- The Engine API client is project code that must be maintained, tested against the pinned API range, and checked for its bounded-response and timeout rules (`plan.md §6 :219-227`).

**Risks:**
- **Adapter bypass in-process.** The tripwire cannot prevent this, and an adapter is trusted code in the control plane's package. This is a regression risk, not an attacker model (`plan.md §12` AC-9.3 `plan.md:722`). Mitigation in the plan is backend-owned launch and the trusted-caller boundary (`plan.md §5.1`).
- **`plan_launch` output trusted too far.** Mitigation: the backend validates the `LaunchSpec` against the workspace and the grants before anything launches (`plan.md §2 :68`, `plan.md §10.1 :612`).
- **Daemon restart, VM restart or daemon replacement.** A restart keeps the daemon ID and changes the boot epoch. Containers not running are terminated and none is restarted. A replaced daemon (changed ID, missing sentinel, changed endpoint) yields `unknown` for every obligation (`plan.md §8.9 :534-540`, `plan.md §15 :830`).
- **Timed-out mutating request may have executed.** A `may_execute` line without a conclusive outcome leaves the obligation `unknown`. The next verification inspects the daemon under the recorded id. Reassignment is allowed only when every obligation is released or never created (`plan.md §8.6`, `plan.md §7.2`, AC-14.4 `plan.md:743`).

## Open questions (not decided by `plan.md`)

1. **Promotion of `LaunchSpec` into the WF-005 contract.** `plan.md` keeps WF-005 unchanged (AC-9.1 `plan.md:720`). Whether to add `plan_launch` to the contract after WF-005B exists is for the maintainer and the WF-005 owner.
2. **The adapter's `start()` path.** `plan.md` does not say whether the non-isolated `start()` path remains supported for trusted host execution. The isolated path cannot use it under the profiles in `plan.md §3` and `plan.md §4`.
3. **Field shape and method signatures** of `LaunchSpec` and `ExecutionBackend` (`plan.md §16 :858-868`, T12).
4. **How the isolation value in the session record is obtained.** `plan.md` does not state whether `session_started` isolation is taken from the backend's inspection record. This must be decided with WF-005B.

## History

- **2026-12-07 — consolidated into `specs/20261207-workspace-isolation/plan.md` (normative; status Proposed, consolidated WF-008 plan in review, requires explicit maintainer approval for the WF-005 boundary).** The body now cites the plan for each rule. Superseded text was removed:
  - The "boot_id" continuity checks were replaced by the daemon ID, sentinel nonce and epoch canary of `plan.md §8.9`.
  - The detailed composition steps and the field list of `LaunchSpec` were removed because `plan.md` does not state them (see Open questions 3 and 4).
  - The claim that the backend records and checks node identity on every operation was narrowed to the binding check of `plan.md §8.9 :527-530`.
  - The "two parsers" risk was removed because `plan.md` does not state a shared parser.
- **Earlier revisions (historical evidence, not normative):**
  - Plan revision 2 (`plan-history.md`, P10): `ExecutionBackend` and `LaunchSpec` introduced beside the unchanged WF-005 contract; the bypass analysis of E7 (`feasibility.md`, E7).
  - Plan revision 3 (status "Proposed (WF-008 plan revision 3 in review) — requires explicit maintainer approval"): Docker CLI replaced by the Engine API client (Q1); fencing per operation (Q3); node and daemon continuity (Q4); trusted invocation boundary (Q5). Sources: `spec.md:460-549`, `plan.md` of that revision, `design-rereview.md:7-10` (DR2 F1).
  - The first and second reviews (`design-review.md`, DR1 F1; `design-rereview.md`) recorded that the CLI and its plugins were on the trusted path, which led to the Engine API client.
  - The third review (`design-review-3.md`, DR3 F4) recorded that caller-supplied outcomes were forgeable, which led to the inspector protocol in `plan.md §7.4`, not in this ADR.
  - Full superseded text and the revision responses are in `specs/20261207-workspace-isolation/plan-history.md`.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
