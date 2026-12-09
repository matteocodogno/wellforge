# 20261207 — Execution Backends Own Process Launch; Adapters Produce a LaunchSpec

**Date:** 2026-12-07  
**Status:** Accepted (implemented 2026-12-09 for WF-008, T1-T13a; T14 real-Docker CI green, run 48285329759)  
**Deciders:** WellForge maintainers (WF-008 owner; WF-005 owner must concur, because the change sits beside the runtime interface)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/backends/`, beside `adapters/runtime/wellforge_harness/`; the WF-005 contract files are not changed)

---

## Context

Citations of the form `plan.md §N` refer to `specs/20261207-workspace-isolation/plan.md`, section N. Line numbers are not cited, because they change with each revision. This ADR cites the plan and restates it only where a reader needs the rule to recognise the situation. WF-008 must make the backend, not the adapter, the owner of process launch, because isolation claims rest on that ownership (`plan.md §12`, AC 9.1). The adapter's `LaunchSpec` is data, and it is validated before use (`plan.md §2`, `plan.md §5.5`). WF-005 stays unchanged (`plan.md §12`, AC 9.1). Two backends exist, `host` and `container` (`plan.md §12`, AC 1.1), and each declares its enforced properties as data (`plan.md §3`).

## Decision

We will add, beside the unchanged WF-005 `RuntimeAdapter`, a `LaunchSpec` value that an adapter produces, and an `ExecutionBackend` that owns launch, environment, filesystem, network and cancellation. Both live in `forgeworker/backends/{base,host,container}.py` (`plan.md §5`). The backend is the only component that starts a worker process, and it refuses any handle it did not create (`ownership_mismatch`). The `container` backend speaks to the daemon only through the Docker Engine API client over a validated endpoint, and every daemon-changing operation is fenced (`plan.md §6`, `plan.md §8.2`). The `host` backend runs only on trusted-development nodes and makes no isolation claim (`plan.md §12`, AC 1.3).

The field list and method signatures are fixed in `plan.md §5.5`. Section 3 of this ADR restates them.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a component that performs an effect also describes that effect, and the rest of the system trusts the description. The party that launches reports what it launched, with which environment, and which isolation it applied. A check then passes because the report says so, not because a separate mechanism observed the effect. Any control keyed on the description is only as strong as the party writing it, and when that party is the one the control constrains, the control is decorative. A test that inspects the performing component's own code for a launch primitive reads that component's account of itself. It detects a mistake on the paths it can see, and it says nothing about an effect routed through a path it does not list. The error is invisible in a passing test, because the test reads the same report.

The same shape appears when the effect is delegated to an intermediary. A backend that hands an operation to a tool it invokes by name (a CLI, or a client that resolves endpoints, contexts, plugins and configuration for itself) inherits everything that intermediary discovers and loads. The claim about the effect is only as good as the intermediary's own lookup, and the trusted check names one executable while another one runs.

This shape is symmetric, and each mirror case is a place it can reappear:

- **Launch (outbound) and environment (inbound).** The launcher is the effect, and the environment it inherits is an input read from the host. An adapter that reads the host environment, a home directory, a credential helper or an agent socket, and passes the result onward has moved host state into the launch even when the launch goes through a backend. Recognise it wherever a value is read from `os.environ`, a home directory or an agent socket and then passed onward.
- **Produce (adapter, write side) and consume (backend, read side).** A `LaunchSpec` is authored by the adapter, so the backend treats it as untrusted data. Its argv, workdir and credential names are validated against the workspace and the grants, and never executed or honoured as given (`plan.md §2`). A declared credential name is a request, and the grant decides (`plan.md §10.1`). The same holds for any structure an adapter returns and a backend acts on.
- **Handle issued and handle presented.** A handle that a backend issues is an authority over a process or a workspace. A caller that presents a handle the library did not issue, or that a different run issued, has the same shape: the library acts on a description rather than on its own record. Recognise it wherever an opaque reference is accepted from a caller and used to act on a resource.
- **Self-reported isolation and self-reported cleanup.** An isolation value written by the party whose launch it describes is a report. The mirror is teardown: a component that claims it stopped a process by signalling a pid it recorded itself, rather than by verified termination. Recognise it wherever the party that claims an effect is also the party whose claim gates the next step: release of a resource, a success record, a "no survivors" statement.
- **Create and destroy.** A launch verified by its own return value, and a cancel verified by the same component that launched, are the same shape. The verifier must be a component that did not perform the effect, or must observe it through a channel the performer does not write. For containers, that channel is the daemon state of the recorded id, read through the fenced journal (`plan.md §8.4`, `plan.md §7.2`).
- **Delegated tool and its own lookups.** A client or CLI the backend calls to perform an effect loads plugins, contexts, configuration and environment-defined endpoints that the backend never named. Recognise it wherever a trusted path invokes a tool by name, or a client that resolves its own endpoint or extensions, rather than speaking the protocol it is responsible for (`plan.md §6`).
- **Absent report read as absent effect.** A timeout, a reset or a missing response is an absence of evidence. A daemon may have executed a request whose response never arrived. Recognise it wherever a failed or unanswered call is read as "nothing happened" in a retry, a reassignment or a cleanup decision, and wherever the absence of a daemon object is read as proof that the object was never created (`plan.md §6`, `plan.md §8.5`, `plan.md §8.6`).
- **Detection presented as prevention.** A check that catches a regression on the supported path (a tripwire) and a boundary that stops an effect are different things. Recognise the shape wherever a passing check is cited as proof that an effect cannot happen (`plan.md §12`, AC 9.3).

Any future interface where a call creates an effect and returns a description of it, which a later gate then trusts, has this shape.

## 1. Trusted invocation boundary (`plan.md §5.1`)

The trusted caller is a process running as the control-plane identity on the node. The library and CLI refuse euid 0. On autonomous nodes they refuse unless the euid equals the configured service uid, and that refusal is `identity_mismatch`. They also refuse (`identity_mismatch`) when the service uid is in an admin group, owns a console or GUI session, or equals `node.json` `operator_uid`; unreadable session state is `unverifiable`. On trusted-development nodes a `scheduler` session and every unattended entry point are refused (`capability_unavailable`). `host_not_trusted` is a different refusal: it is the missing `trusted_host=True` flag of the `host` backend. No listening socket, spool or privileged interface is exposed. Caller-side authorization records are recorded as evidence, never as proof. Launch and cancel are accepted only from the trusted caller (`plan.md §12`, AC 16.3).

The process is launched from the protected installation by its service definition: absolute interpreter path, `-I -S`, and an empty constructed environment. The first stage of the entry point refuses to start if `PYTHON*`, `DYLD_*` or `LD_*` are present in the environment, or if a path fails the ownership rule. The refusal is `closure_unverified`, exit 3, before any forgeworker import (`plan.md §5.3`). Before any credential is resolved, the process sets `RLIMIT_CORE=0` and, on Linux, `PR_SET_DUMPABLE=0`; macOS has no equivalent of the latter, and this is stated (`plan.md §5.1`).

## 2. Process-role model (M5, `plan.md §5.2`)

| Role | Count | May take `ops.lock` | May terminate |
|---|---|---|---|
| `controller` | exactly one per attempt per node, enforced by `ctl.lock` (flock held for the process lifetime) | yes, bounded holds only | nothing but its own children |
| `verifier` (`reconcile_attempt`, recovery inspector in reconcile mode) | any number; one holds the lock at a time | yes, bounded per step | only a registered `controller` of the **same attempt**, whose identity is verified |
| `inspector` (read-only: `inspect_attempt`, `doctor`) | any | **no** | nothing |
| `scheduler` (WF-009) | — | no | nothing via WF-008; refused on trusted-development nodes (`capability_unavailable`) |
| `admin` (retire, reprovision, runtime register) | one per node at a time (`node.lock`) | runtime lock only | nothing |

- **Process identity** is (pid, kernel process start time, `node_boot_session`, pgid, random per-process token), recorded at registration (`plan.md §5.2`).
- **Termination rule.** A verifier signals a controller only if its registration record names role `controller` and this attempt, the recorded `node_boot_session` is current, the live process's start time equals the record, pgid equals pid, and no registration names that process with another role or attempt (else `lock_owner_unidentified`). Linux uses `pidfd_open`, re-verification and `pidfd_send_signal`. macOS uses verify, `kill`, then re-verify, and the residual pid-reuse race is stated (`plan.md §15`). A group kill happens only while the verified leader is alive (`plan.md §5.2`).
- A verifier never signals another verifier, the scheduler, an admin, an unregistered or unidentifiable process, or anything after its own deadline. Exit is verified by successful lock acquisition plus a start-time mismatch or the absence of the pid (`plan.md §5.2`).
- **One role and one attempt per process.** Registration refuses a second role or attempt in a process's lifetime (`role_conflict`). `run.py` spawns a dedicated controller process per attempt (protected interpreter, first stage, `close_fds`); a batch verifier runs one verifier child per attempt (`plan.md §5.2`). A verifier that cannot verify a registered process's role and attempt reports `lock_owner_unidentified` and signals nothing.

## 3. `LaunchSpec` and `ExecutionBackend` (`plan.md §5.5`; `plan.md §3`, AC 1.1, 1.2, 1.3, 9.1)

- **`LaunchSpec`** is adapter-produced data, validated before use, and never holds a credential value (`plan.md §5.5`, `plan.md §2`). Its fields are: `argv` (1–256 items, each ≤ 32 KiB, no NUL); `required_credential_names` (each matching `^[A-Z][A-Z0-9_]{0,63}$`; grants must be a subset of it, `plan.md §10.1`); `workdir` (relative to the workspace root; no absolute path, no `..`); `timeout_s` (≤ the lease budget); `stdin_protocol` (`none` or `bootstrap`); `expected_artifacts` (declared report paths, `plan.md §9.3`).
- **`ExecutionBackend`** (`HostBackend`, `ContainerBackend`) has `name`, `enforced: frozenset[Property]` (the `plan.md §3` matrix as data), and four operations: `launch(spec, workspace, grants, policy, limits) -> WorkerHandle`, where `limits` are checked against the bounds of `plan.md §9.1`; `wait(handle, timeout_s) -> ExitInfo`; `cancel(handle) -> CancelReport`, which is either verified or `termination_unverified` (`plan.md §8.4`); and `inspect(handle) -> WorkerState`, which is read-only.
- **Handles.** `WorkerHandle` and `Workspace` are opaque, library-issued and journaled. The library never accepts a handle it did not create: the call is refused with `ownership_mismatch` before any side effect (`plan.md §5.5`).
- **The backend is the only launcher.** The library never calls an adapter's `start()`. The WF-005 contract files are unchanged.
- `host` requires `trusted_host=True`, exists only on trusted-development nodes, is labelled in every record, builds the environment explicitly, and is refused on autonomous nodes (`plan.md §3`, AC 1.3).
- `container` is available for an autonomous isolated request only when closure, endpoint and continuity, and the runtime self-test all pass. Otherwise it refuses with a distinct error and launches nothing. It never falls back to `host` (`plan.md §3`, AC 1.2).
- Credential values never appear in the `LaunchSpec`. Grants are supplied separately and delivered only inside the bootstrap hold (`plan.md §8.3`, `plan.md §10.3`).

## 4. Docker Engine API client (`plan.md §6`)

The client uses `http.client` over `AF_UNIX`, with `SOCK_CLOEXEC`, an explicit socket path that the closure check validates, and no contexts, environment, configuration, CLI or plugins. It uses the pinned prefix `/v1.43/`, and the daemon must report `ApiVersion ≥ 1.43` and `MinAPIVersion ≤ 1.43` (`plan.md §6`). Responses are parsed strictly, with a size cap and a depth limit. The coverage table in `plan.md §6` is the complete list of endpoints. Exec, build, pull, push, tag, image removal, logs, commit, events, plugins, swarm and the Docker CLI are not used anywhere (`plan.md §6`). Containers are created from `sha256:<recorded Id>`, and the API never pulls (`plan.md §6`).

## 5. Fencing reference (`plan.md §8.1`–`§8.6`, `plan.md §8.9`)

- **Files and locks.** Per attempt: `ctl.lock`, `ops.lock`, `seal` and `ops.journal`, under the service-owned runs root. Per runtime: `rt.lock` and `rt.journal`. None is unlinked or replaced while the attempt has a non-terminal obligation (`plan.md §8.1`).
- **Per-operation rule.** Every mutating operation takes `ops.lock`, checks the seal, the node binding, runtime and daemon continuity and the `daemon_epoch` rule, appends `may_execute` and fsyncs it **before** the first request byte, sends the request, and appends the outcome. Reads take no lock (`plan.md §8.2`).
- **Outcomes.** Only a 2xx response with a parsed id or body is a conclusive positive. No response, error or disconnect is ever a conclusive negative (`plan.md §6`).
- **Time.** No elapsed-time window on any clock establishes that an earlier Docker mutation completed or cannot execute (`plan.md §8.5`). Deadlines use a sleep-inclusive clock: `CLOCK_BOOTTIME` on Linux, `clock_gettime(CLOCK_MONOTONIC)` on macOS (`plan.md §8.5`).
- **Settlement.** A name is used by exactly one create request, and a missing `may_execute` line is proof that the request was never sent. Settlement of unknown outcomes uses nonce adoption, tombstones, removal by id and barriers (`plan.md §8.6`, `plan.md §8.7`).
- **Epoch.** The current epoch is `daemon_epoch`, the id of the running epoch canary (`plan.md §8.9`). A container whose `creation_daemon_epoch` differs from the current `daemon_epoch` is never started: the start is refused with `epoch_changed`, and the container is removed instead (`plan.md §6`, `plan.md §8.9`).
- **ADR reference.** The full fencing rule is in `docs/adr/20261207-external-operation-fencing.md`.

## 6. Cancellation and termination (`plan.md §8.4`, `plan.md §3`)

- **Container.** The kill is sent by recorded id (`containers/{id}/kill`). Termination is then verified by inspecting the state by id on verified continuity. The container is removed by id with `DELETE ?force=1&v=1`, and the removal is verified by a 404 by id (`plan.md §6`).
- **Host.** `killpg` is applied to the recorded leader after its identity is verified. The verification uses (pid, start time) pairs and a canary. On macOS, an unverified remainder makes the obligation `unknown`, which blocks release (`plan.md §8.4`, AC 7.2).
- A daemon that is unavailable, changed its ID, or lost its continuity evidence yields `unknown`, never verified termination (`plan.md §8.9`, AC 7.6).

## Tripwire: the "adapter never launches" test (detection, not prevention)

A test in the WF-008 suite, not in the WF-005 conformance suite. It is labelled a tripwire in its name and docstring (`plan.md §12`, AC 9.3).

- It verifies, for each adapter that declares a `LaunchSpec` path, that the code producing the `LaunchSpec` runs with process and environment primitives patched to fail, and that it produces a `LaunchSpec` without calling any of them. The plan does not name that method; the test identifies it by the adapter's declared `LaunchSpec` path.
- It scans the adapter's modules for imports of process-creation and environment primitives.

A passing tripwire is evidence that the supported path has not regressed. It is not evidence that an adapter cannot launch. Prevention rests on the backend owning launch (`plan.md §12`, AC 9.1 and AC 9.3). The tripwire is bypassable by a native call that does not go through the patched primitives, and by a child that an adapter starts by another route. Neither is covered by the test.

## Consequences

**Positive:**
- An isolated worker is launched only through a backend that the worker package owns (`plan.md §5`, `plan.md §12`, AC 9.1).
- The WF-005 contract, the conformance suite and the fake adapter are unchanged (`plan.md §12`, AC 9.1).
- The Docker client removes the CLI from the trusted path, so no plugin, context or client configuration runs on it (`plan.md §6`).
- Every daemon-changing call is fenced, so a stale controller cannot create or start after recovery has sealed the attempt (`plan.md §8.2`, AC 14.1).
- Launch and cancel are accepted only from the trusted caller (`plan.md §5.1`).

**Negative / trade-offs:**
- Isolated execution of a real harness is gated by AC 3.9: the stand-in harness is verified in WF-008, and real unattended authentication is verified before WF-009 rollout (`plan.md §12`, AC 3.9; WF-008B gate).
- An adapter's own `start()` still launches on the host with the inherited environment. This ADR does not remove it. It ensures only that isolated workers never take that path (see open questions).
- Every container mutation pays for a bounded lock hold, a journal line before and after the request, and a continuity check (`plan.md §8.2`, `plan.md §8.9`).
- The Engine API client is project code that must be maintained, tested against the pinned API range, and checked for its bounded-response and timeout rules (`plan.md §6`).

**Risks:**
- **Adapter bypass in-process.** The tripwire cannot prevent this, and an adapter is trusted code in the control plane's package. This is a regression risk, not an attacker model (`plan.md §12`, AC 9.3). Mitigation in the plan is backend-owned launch and the trusted-caller boundary (`plan.md §5.1`).
- **`LaunchSpec` output trusted too far.** Mitigation: the backend validates the `LaunchSpec` against the workspace and the grants before anything launches (`plan.md §2`, `plan.md §5.5`, `plan.md §10.1`).
- **Daemon restart, VM restart or daemon replacement.** A daemon restart changes `daemon_epoch` (the canary exits) and blocks starts. A node reboot changes `node_boot_session`, which is a barrier. A replaced daemon (changed ID, missing sentinel, changed endpoint) yields `continuity_lost`, and every affected obligation becomes or stays `unknown` (`plan.md §8.7`, `plan.md §8.9`).
- **Timed-out mutating request may have executed.** A `may_execute` line without a conclusive outcome leaves the obligation `unknown`. The next verification inspects the daemon under the recorded id. A task can be released from its lease or marked ready only when none of its obligations is blocking (G3, G4), and a claim or ready is also refused for retired obligations (G1, G4) (`plan.md §7.3`, `plan.md §8.6`, AC 14.4).

## Open questions (not decided by `plan.md`)

1. **Promotion of `LaunchSpec` into the WF-005 contract.** `plan.md` keeps WF-005 unchanged (AC 9.1) and says nothing about promoting it. Whether to do so is for the maintainer and the WF-005 owner.
2. **The adapter's `start()` path.** `plan.md` does not say whether the non-isolated `start()` path remains supported for trusted host execution. The isolated path cannot use it under the profiles in `plan.md §3` and `plan.md §4`.
3. **How the isolation value in the session record is obtained.** `plan.md` does not state whether `session_started` isolation is taken from the backend's inspection record. The WF-005 owner must concur before this is decided.

## Amended 2026-12-09 (final implementation)

- **Code.** `forgeworker/backends/base.py` (`LaunchSpec`, `Limits`, `ExecutionBackend`, `WorkerHandle`), `host.py`, `container.py`. A `LaunchSpec` never names a Docker option, an image, an environment or a mount; nothing a worker, a task or an agent writes reaches the daemon as an option. A handle the backend did not issue is refused with `ownership_mismatch` before any side effect.
- **One attempt, one controller process.** `run.run_attempt` spawns a dedicated controller (protected interpreter, `-I -S`, the first stage, a constructed environment, `close_fds`, stdin `/dev/null`, its own session). Inside it: harden (`RLIMIT_CORE=0`, `PR_SET_DUMPABLE=0` on Linux), node binding, store, runtime and fence, negotiate, source, provision, credentials, launch, wait, handoff, cleanup. The wiring seam `run.Env` exists for library callers and tests only; the command line never supplies one.
- **Command line.** `forge-worker.py` maps 1:1 to library calls: `check`, `doctor`, `run --request FILE`, `cleanup --request FILE`, `cancel`, `reconcile`, `inspect`, the administrative `runtime register|retire|cleanup`, `image verify`, `node provision` and `node reprovision`, and the internal `controller`. Output is one JSON object; exit codes 0 ok, 1 refused or not ok, 2 usage, 3 closure not verified. The request file carries no credential values: `env` grants are named, `fd` grants are refused across the process boundary. Runtime registration, retirement and cleanup, image verification and node reprovisioning are commands too (`Runtime.register`, `Runtime.retire`, `Runtime.cleanup`, `images.verify`, `node.provision(replace=True)`): each runs the trusted-invocation and node binding checks, then one library call, argument mapping only. `inspect` is the read-only `inspector` role (`reconcile.inspect_attempt`: no lock, no seal, no write, no mutating request) and is gated like `reconcile` and `cancel`; `node provision` is `node.provision` for a `trusted_development` node (a node is provisioned once; an `autonomous_isolated` profile is refused with `capability_unavailable`, reason `autonomous_provisioning_is_wf008b`, because WF-008B provisions autonomous nodes through the library). The CLI and the library expose the same operations (AC-1.4). The observers of retirement classes 1 and 2 are a library seam the command line does not supply, so there only `attested_loss` is reachable and the others are refused as `evidence_unverifiable`.
- **Cancellation** is a durable request ledger (`<attempt>/cancel/request.json`, `progress.json`): the first request stands, a requester never signals, the controller polls each wait slice (at most 5 s latency) and acts: SIGTERM, a 10 s grace, SIGKILL, then verification. Verified termination is required before any removal, handoff or cleanup; otherwise the run ends `termination_unverified` with everything left for `reconcile_attempt`.
- **The `host` backend** (trusted development only, no isolation claim) runs through `run._drive_host` with a `host_process_group` obligation. It has no artifact handoff: a run with `required` or `expected_artifacts` is refused (`capability_unavailable`, reason `host_handoff_unsupported`) before anything is created, and its workspace is a `git checkout` of the authorized commit under the scratch root. Termination is verified on Linux by the group and the recorded (pid, start time) pairs; **on macOS a host run ends `termination_unverified` (obligation `unknown`) except across a reboot**, and that blocks release. A host run needs no Docker runtime, socket or image (plan section 4: runtime registration is n/a for `host`), so a trusted-development node with none registered runs, cancels, cleans up and reconciles it. It is still bound to the node (the WF-007 attempt binding and the node binding check), and it still runs under the attempt's `ops.lock`, seal and journal; what differs is only what the store records where a container attempt records its runtime. The NOT NULL runtime columns of the approved schema hold the node-local marker `host:local` / `host:none` / `host:` (`backends.host.HOST_IDENTITY`; the colon makes it impossible to register as a runtime id), the attempt's fence holds no continuity or epoch source (a Docker mutation through it is refused with `no_continuity_hook`), and `reconcile_attempt` and `inspect_attempt` open no runtime for an attempt bound to the marker. A run request for the host carries no `runtime_id` and no `image`; a container request must carry both. Container attempts are unchanged.
- **Tripwire.** The "adapter never launches" test remains detection, not prevention, as above.

**Real-runtime verification status (2026-12-09).** The library suites run against a fake Engine API server, real `git` and real processes. Real-daemon evidence so far: the T14 suite (`wellforge-plugin/scripts/tests/forgeworker-docker.test.py`) ran 193 passed / 0 failed on a macOS Lima rootless instance, ran against Docker Desktop (development-only; it proves nothing about the reference profiles) and ran against local Docker-in-Docker stand-ins. The two mandatory CI jobs `forgeworker-docker-rootful` and `forgeworker-docker-rootless` passed in GitHub Actions run 48285329759 (commit a6bb2fb): rootless dockerd as the runner user, Docker 29.10.1, 193 passed / 0 failed; rootful dockerd, Docker 28.0.4, 193 passed / 0 failed, its socket accepted through the plan 19.2 trusted group (peer uid 0, pid 1: systemd socket activation); the epoch canary exits 137 on a graceful stop and 255 on a hard stop on both. Docker Desktop is development-only and the Docker-in-Docker runs are local stand-ins; neither is CI evidence. There is no macOS CI run (the Lima rootless 193/0 run is the per-release checklist), and no CI run covers WF-008B provisioning. The macOS Lima checklist (`docs/WORKER-ISOLATION-MACOS-CHECKLIST.md`) is run per release.

## History

- **2026-12-09 - rewritten to the final code (T15).** Added the final code layout, the controller-process model, the real command line and the host-backend limits; the Open questions are unchanged.
- **2026-12-07 — aligned to the fourth-review amendments.** One role and one attempt per process (`role_conflict`) and a dedicated controller process per attempt added to the role model and termination rule; `admin`, console and `operator_uid` refusals added to the trusted boundary; the scheduler is refused on trusted-development nodes; line citations unchanged.
- **2026-12-07 — aligned to the consistency-pass plan.** `LaunchSpec` and `ExecutionBackend` fields and the handle rule taken from `plan.md §5.5` (former open question 3 closed); `identity_mismatch` separated from `host_not_trusted`; epoch terms changed to `node_boot_session`, `daemon_epoch` and `creation_daemon_epoch`; `epoch_changed` start refusal added; line citations removed; the unsupported claim that WF-005B and WF-005C were prerequisites was removed (AC 3.9 is the stated gate).
- **2026-12-07 — consolidated into `specs/20261207-workspace-isolation/plan.md` (normative; status Proposed, consolidated WF-008 plan in review, requires explicit maintainer approval for the WF-005 boundary).** The body now cites the plan for each rule. Superseded text was removed:
  - The "boot_id" continuity checks were replaced by the daemon ID, sentinel nonce and epoch canary of `plan.md §8.9`.
  - The detailed composition steps and the field list of `LaunchSpec` were removed because `plan.md` does not state them (see Open questions 3 and 4).
  - The claim that the backend records and checks node identity on every operation was narrowed to the binding check of `plan.md §8.9`.
  - The "two parsers" risk was removed because `plan.md` does not state a shared parser.
- **Earlier revisions (historical evidence, not normative):**
  - Plan revision 2 (`plan-history.md`, P10): `ExecutionBackend` and `LaunchSpec` introduced beside the unchanged WF-005 contract; the bypass analysis of E7 (`feasibility.md`, E7).
  - Plan revision 3 (status "Proposed (WF-008 plan revision 3 in review) — requires explicit maintainer approval"): Docker CLI replaced by the Engine API client (Q1); fencing per operation (Q3); node and daemon continuity (Q4); trusted invocation boundary (Q5). Sources: `spec.md:460-549`, `plan.md` of that revision, `design-rereview.md:7-10` (DR2 F1).
  - The first and second reviews (`design-review.md`, DR1 F1; `design-rereview.md`) recorded that the CLI and its plugins were on the trusted path, which led to the Engine API client.
  - The third review (`design-review-3.md`, DR3 F4) recorded that caller-supplied outcomes were forgeable, which led to the inspector protocol in `plan.md §7.4`, not in this ADR.
  - Full superseded text and the revision responses are in `specs/20261207-workspace-isolation/plan-history.md`.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
