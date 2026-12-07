# 20261207 — Two Backends and Deployment Profiles; Isolated Requests Fail Closed; Daemon Objects Are Owned by Recorded Identity

**Date:** 2026-12-07  
**Status:** Proposed (WF-008 plan revision 3 in review)  
**Deciders:** WellForge maintainers (WF-008 owner; spec decisions D1–D9 at `specs/20261207-workspace-isolation/spec.md:479-549`; deployment profiles and platforms at `spec.md:88-119`; plan revision 3 at `specs/20261207-workspace-isolation/plan.md:554-695` awaits maintainer review)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/` `policy.py`, `dockerapi.py`, `resources.py`, `backends/container.py`, `backends/host.py`; `wellforge-plugin/scripts/forge-worker.py`; `adapters/worker-image/`; not yet built)

---

## Context

Today a worker inherits the operator's environment, `HOME`, network and Docker daemon, and WF-007 fences only store operations (`specs/20261207-workspace-isolation/spec.md:15-34`). The spec requires two backends: a trusted `host` backend that claims no isolation, and a Docker `container` backend that is the first isolated one, with a measured minimum profile and no fallback to `host` (`spec.md:194-204`, AC-1.1–AC-1.3; D1 at `spec.md:479-486`). The container guarantees hold only in the **autonomous isolated profile**, where no untrusted process runs under the control plane's identity. The reference runtime proposed in plan R1 is a Docker-compatible daemon in a Lima VM owned by a dedicated service identity (`spec.md:88-119`; `plan.md:324-365`, R1). The evidence is Docker Desktop, a nested Linux `dockerd`, and Lima on macOS (`feasibility.md:9-24`; E1–E11 at `feasibility.md:31-999`).

The second review showed that the Docker CLI cannot be the trusted path. `docker --config <empty> -H unix:///nonexistent info` executed a planted CLI plugin, so every CLI call, including the daemon-ID check, runs plugin directories (`specs/20261207-workspace-isolation/design-rereview.md:9-10`). A `/usr/local/bin/docker` symlink into an operator-writable tree passes an `lstat` check on the named path (`design-rereview.md:7-8`). Plan revision 3 therefore replaces the CLI with a minimal Engine API client (`plan.md:560-581`, Q1; D1 at `spec.md:479-486`), defines daemon and node continuity (`plan.md:663-676`, Q4), and defines the trusted invocation boundary (`plan.md:678-686`, Q5).

## Decision

We will ship exactly two execution backends. `host` is trusted, requires an explicit `trusted_host=True`, claims no isolation property, and is available only in the trusted-development profile. `container` (Docker) is the only isolated backend. Its trusted path is a minimal standard-library Docker Engine API client over an explicit, validated Unix socket, with no Docker CLI, no CLI plugins, and no contexts, environment or configuration files. It applies a fixed, library-defined security profile and a per-run network policy that is enforced or refused, and it owns run-created daemon objects by recorded object id, nonce, node identity and daemon continuity evidence. An isolated request that cannot be fully satisfied fails closed with a distinct error before any object is created, and never falls back to `host`.

### Deployment profiles and backends (spec `88-119`; R1; AC-1.1–AC-1.3)

- **Autonomous isolated profile** (`spec.md:93-100`): a dedicated service identity (`_wellforge` on macOS, a system user on Linux) owns the control plane, its state, its repository clones and the container runtime. No untrusted host workload runs under that identity. Before every run, every executable, configuration, state and runtime-socket path and every parent directory is `lstat`-checked: owned by the service identity or root, not group- or other-writable. A failure is `backend_unavailable` naming the path (`plan.md:334-338`, Q6 at `plan.md:688-695`). Each node has a durable node id (Q4). Concurrent host and container runs under one identity are refused. That is necessary, not sufficient.
- **Trusted-development profile** (`spec.md:90-92`): the operator's own account, with `host` and/or any local container runtime. No claim that untrusted host processes cannot tamper with the control plane. A container run in this profile is recorded as having no container guarantees.
- **The container columns of the guarantee matrix hold only in the autonomous isolated profile** (`spec.md:133-135`). An isolated request (AC-1.2) is accepted only when the autonomous preconditions hold: the protected-path chain, an explicit endpoint with a recorded daemon ID and continuity evidence, and every required capability.
- **`host`** requires `trusted_host=True` (AC-1.3), labels every record as trusted-host, and is refused while the same identity runs autonomous work (`plan.md:486`). It acquires only run-scoped resources (workspace, temp dir, socket dir) and manages no project databases or ports (`plan.md:26`, P11; AC-2.4 revised). Its termination is verified only for observable processes; on macOS an unverified termination blocks cleanup and reassignment (AC-7.2 revised, `plan.md:500`).
- **Reference runtime** (`plan.md:339-352`, R1; architecture (1), `feasibility.md:937-952`): the native control plane, as the service user, drives workers in a Lima ≥ 2.2 VM owned by that user, with `vz`, rootless Docker, `--mount-none`, and a boot-time autostart. The control plane reaches the VM's socket through the explicit, validated socket path (Q1, Q6), never through a Docker context. On Linux, the reference is the service user's rootless Docker under lingering systemd. Rootful Docker, with the service user in the `docker` group, is accepted only on a dedicated host, and it is root-equivalent (`plan.md:349-352`).
- **Docker Desktop** is a trusted-development runtime only. Its engine runs inside the GUI session and is not available before login (`plan.md:353-354`; B7, `feasibility.md:977-979`).
- **Negotiation first** (I5, `spec.md:163-164`; `plan.md:119-120`): every refusal is decided before any side effect.
- **Provisioning belongs to WF-008B.** Installing the service identity, the protected installation, the node-id file, and the Lima boot autostart belong to WF-008B (provisional), as D2 states (`spec.md:488-494`) and as `docs/adr/20261207-reference-deployment.md` describes. WF-008 only verifies the result, through `doctor` (Q6).

### Trusted invocation boundary (D4; plan Q5, `plan.md:678-686`)

- The trusted caller is a process running as the control-plane identity on the node. The library and the CLI refuse to run as root. In the autonomous profile they refuse unless the effective uid is the configured service identity.
- Grants and `unrestricted` require a caller-side authorization record (who authorized, when, and for what scope). WF-008 records that record but does not treat it as proof: a caller-supplied flag is not proof of trust (D4, `spec.md:504-510`).
- No privileged interface is exposed. There is no listening socket; only the library and the CLI are entry points.
- Remote request authentication, caller authorization and transport are WF-009; policy and governance are WF-010. Until they exist, the autonomous production profile is unavailable (`spec.md:504-510`).

### Docker Engine API client (D1; plan Q1, `plan.md:560-581`)

- **Standard library only.** `socket.AF_UNIX` with `http.client` (a `UnixHTTPConnection` subclass), over the explicit socket path. The path is validated by the closure check (Q6) and by the `lstat` chain in the daemon-trust section below.
- **Version negotiation.** `GET /_ping` and `/version` negotiate an API version inside a pinned supported range (the pinned minimum is e.g. 1.43). Outside the range the result is `backend_unavailable`.
- **Endpoint allow-list.** Only these endpoints exist in the client: `_ping`, `version`, `info`, `containers/create`, `containers/{id}/attach` (hijacked stream), `containers/{id}/start`, `containers/{id}/kill`, `containers/{id}/wait`, `containers/{id}/json`, `DELETE containers/{id}` (`v=1&force=1`), `containers/json` (label filter), `volumes/create`, `volumes/{name}` (inspect and delete), the volume listing without any prune call, and `images/{ref}/json`. Network create and remove for `unrestricted` are not in the plan's list; see Open points.
- **Not in the run path.** Build, pull, exec into a worker, archive copy and any general SDK surface are absent. Image build is a provisioning step outside the trusted run path (plan Q1).
- **Bounded.** Connect and read timeouts on every call; response bodies capped (1 MiB for JSON), parsed strictly with a depth limit; no redirects; an unexpected status is a distinct error; the hijacked attach is used only on the attach endpoint.
- **Nothing else is read.** No environment variable, context, configuration directory, client plugin or CLI binary is consulted. Only the validated socket path and the request bytes leave the process.
- **Mutating requests** follow the conservative journal of the fencing ADR (`docs/adr/20261207-external-operation-fencing.md`): `may_execute` is fsynced before the request bytes are written, and the outcome is `ok`, `error` or `unknown`. A socket write is never read as execution.

Flag names used below (`--network`, `--cap-drop`, `--mount`, `--log-driver`, and so on) name the create-body fields the client sends (`HostConfig`, `Config`). No CLI is invoked.

### Container security profile (fixed; E5, E10, E11)

Every worker, helper and joined member is created with this profile and no other option (AC-5.1, AC-5.5; `plan.md:22`, P7). The caller supplies only resource limit values and the name of a library-defined profile.

- `User` `10001:10001`, fixed. The image check `uid ≠ 0` applies at negotiation. The image's `worker` user supplies a passwd entry only (`feasibility.md:656-657`, E11 profile).
- `--cap-drop ALL`, no `--cap-add`. The documented minimum in AC-5.1 is the empty set; the verified result is `CapEff 0`, `NoNewPrivs 1` (`feasibility.md:172`, `:557`).
- `--security-opt no-new-privileges`; no `--privileged`; no `--device`.
- No host PID, IPC or network namespace. Network is set only by the network policy below.
- Read-only root filesystem. `/tmp` and a run-owned `HOME` are tmpfs mounts at mode `0700`, owned by the worker uid, size-capped, `noexec,nosuid` (`feasibility.md:169`).
- PID, memory (with swap equal to memory) and CPU limits. The E5 values were 64 PIDs, 256 MiB and 1 CPU (`feasibility.md:169`). The limits must be verified from the container inspect result and from the container's own cgroup files at start-up, not from the requested values alone (`feasibility.md:931`).
- **Mounts: `HostConfig.Mounts` only, never binds from `-v`-style short syntax.** The only mount is the workspace volume (`type=volume`, `source` = recorded name, `target` = `/workspace`). A bind on a missing source creates it as root, while a typed mount fails closed (E9-B, `feasibility.md:441-448`). No Docker socket, host `HOME`, original git common directory or WF-007 store is ever present (AC-5.2, `spec.md:299-300`).
- `Init` true, so the bootstrap is not PID 1 and can `exec` its child without owning reaping (`feasibility.md:121`).
- No TTY. Grant values go to the bootstrap over the attach stream's stdin only (P4), inside the bootstrap hold of the fencing ADR. A TTY is never requested (E11-A6).
- Image reference: the container is created from `sha256:<recorded Id>` with no pull (F11, R8, `plan.md:299`, `:474-479`).
- Log driver `none`. Output is streamed through the attach into run-owned, owner-only files with a size cap. With `none`, the daemon's log read path returns nothing (E11-A5, `feasibility.md:810`).
- No restart policy on any object (see Daemon trust).
- Labels are for discovery only and never grant ownership (D6, `spec.md:492`).
- **Post-create assertion** (AC-5.6; `feasibility.md:180`, `:559`). After create and before start, the runner reads the container inspect result (`GET containers/{id}/json`) and fails closed on any difference from: `User`, `Privileged` false, `CapAdd` empty, `CapDrop` exactly `ALL`, `SecurityOpt`, private PID and IPC mode, exactly one mount (the workspace volume), no devices, `PortBindings` empty and `Ports` empty, `ReadonlyRootfs` true, memory, swap and CPU limits, `NetworkMode` (see Network policies), no restart policy, and `Config.Env` equal to the declared environment. Image `Config.Env` extras are refused (`feasibility.md:124`).
- Every joined member (sandbox, service, worker) carries this same profile (E10 check 4, `feasibility.md:555-560`).

### Network policies (per run, recorded; enforced or refused)

| Policy | Container backend | Host backend |
|---|---|---|
| `none` | network mode `none`. Enforced by **effective reachability**, not interface enumeration: positive controls succeed, and outbound, host, gateway, daemon endpoint, metadata, other-run and internet destinations all fail (AC-4.2 revised, `plan.md:491`; E4, E9-4, E10 check 2). | refused (`network_policy_unsupported`) |
| `run-local` | pod network namespace, described below (AC-4.3 revised, `plan.md:492`) | refused |
| `unrestricted` | run-owned, non-internal bridge network created by the run, **never the default bridge**. Requires an authorization from a trusted caller (Q5, D4); recorded as authorized. Reduced-guarantee profile (AC-4.5 revised, `plan.md:493`). | only with explicit authorization |
| `allowlist` | refused (`network_policy_unsupported`). Controlled egress is a **mandatory WF-009 prerequisite** before autonomous cloud-connected execution (`spec.md:114-119`; AC-4.4). | refused |

**`run-local` is a pod network namespace** (P6 revised; E10, `feasibility.md:480-636`):

- A run-owned **sandbox** container with network mode `none`, the profile above, `Init` true, `PidsLimit` 16 (4 broke `docker exec` on Linux, `feasibility.md:619-620`), and a non-exiting command. Its full id is recorded.
- The run's declared service containers and the worker join it with `NetworkMode` `container:<recorded sandbox full id>`. Members talk to each other on `127.0.0.1`. There is no gateway, no route, no DNS and no published port.
- The daemon refuses port publication, `dns`, `add-host` and `hostname` on joiners (`feasibility.md:590-599`). The backend still asserts `PortBindings` empty, because a rootless Lima VM forwards published ports to the macOS loopback (E11-B2, `feasibility.md:929`).
- **Joiner target check.** A joiner's `NetworkMode` must equal `container:<recorded sandbox id>`. A joiner pointing at any other container, which could be a bridge container, is refused (`feasibility.md:623-625`).
- **Negotiation probe.** The daemon must accept `container:` joins, the pod must show only `lo` with no route, and the internet, host, gateway and daemon endpoints must be unreachable from a member. Otherwise the policy is refused (`network_policy_unsupported`; AC-4.3 revised; `plan.md:56`).
- **Shared fate (intended).** Every pod member reaches every port of every other member, and two services cannot bind the same port (E10 check 3, `feasibility.md:550-551`). Services are run-owned, so this is accepted. A service that must be shielded from the worker cannot live in the pod.
- **Sandbox lifecycle.** A joiner cannot start while the sandbox is stopped (`feasibility.md:565`). A stopped and restarted sandbox gives a new namespace, while the old joiners keep the old loopback, and a fresh worker cannot reach them. This is a silent split with no external reach (`feasibility.md:566-568`). The backend therefore treats a sandbox that is not running as **run failure**: cancel and clean up, never restart it. Members carry no restart policy.
- **Teardown** removes joiners first, then the sandbox, each by recorded id (`feasibility.md:575-586`). If the sandbox disappears first, the joiners still need removal by their recorded ids.

**`--internal` is rejected for `run-local`** (E9-4, `feasibility.md:352-366`). A worker on an `--internal` network reached the daemon host's listeners through the network's gateway IP, including the daemon's own TCP API. The same result was reproduced on Linux (E10 controls, `feasibility.md:519`) and on Lima rootful (`feasibility.md:922`). The Lima rootless result was different, because its bridge lives in rootlesskit's own namespace (`feasibility.md:922`). That difference is not a reason to re-admit `--internal` on rootless evidence alone. A host firewall rule on the bridge was considered and rejected, because the pod has no bridge to filter (E10, `feasibility.md:485-486`).

**`unrestricted` is a reduced-guarantee profile** (`spec.md:114-119`):

- It requires an authorization from a trusted caller and is recorded as such. Its record states that it does not prevent exfiltration (AC-4.5 revised).
- It is **not approved as the production isolation profile for untrusted autonomous cloud-connected workers**. Cloud-connected harnesses need egress, so they can run here only as a documented reduced-guarantee profile, and controlled egress is a WF-009 prerequisite.
- Its network is never the default bridge. A service on the default bridge was reachable from another container there (E10 control, `feasibility.md:513`), so a run's network on that bridge would include other runs' containers.
- **Preflight.** At negotiation the backend probes the bridge gateway, the daemon's TCP listeners reported by `info`, the Docker API ports 2375 and 2376, `host.docker.internal`, and the link-local metadata addresses `169.254.169.254` and `fd00:ec2::254` (F2, `plan.md:290`). **A positive response refuses the run with `unrestricted_unsafe_host`. The absence of responses is never taken as isolation.** This is the decided rule (AC-4.5, `plan.md:493`). The probe list is a non-exhaustive denylist, used only to refuse; a clean result does not make `unrestricted` safe, and probe results are diagnostics.
- **Lima's host address.** Under the reference runtime, Lima maps `192.168.5.2` to the Mac's loopback-bound services (`design-rereview.md:20-21`; reported by the second review, not yet measured here). A worker on an `unrestricted` network can therefore reach whatever the Mac listens on at `127.0.0.1` at run time: the operator's local development servers, local database or tool servers, and listeners that operator tooling started. The set is not enumerated, because it depends on what runs at run time. The Lima host agent's own forwards are one such listener to be checked, not assumed. The probe list above does not yet include `192.168.5.2` (open point below).

**Daemon-side objects under `unrestricted`** are created on a run-owned bridge network. The network endpoints for that are not in the plan's Q1 allow-list (open point below); until they are added or the policy is refused in WF-008, the policy cannot be fully provisioned through the client.

### Daemon trust and endpoint binding (plan Q1, Q4, Q6; R3; F5; AC-1.2, AC-5.4 revised)

- **One explicit endpoint.** The socket path is the only endpoint. It is validated by the closure check (Q6): the socket path and every parent directory are `lstat`-checked, owned by the service identity or root, not group- or other-writable, and the socket is owned by the service identity (`feasibility.md:907-908`, `:913`).
- **No ambient configuration is read.** No environment variable, context, configuration directory or client plugin is consulted (Q1). Every object records the endpoint path it was created through.
- **Refused ambient configuration.** `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_TLS_VERIFY`, `DOCKER_CERT_PATH` and `DOCKER_CONFIG`, and any non-default context in the caller's environment, are refused with `docker_untrusted_context` at negotiation (`spec.md:267-268`; `feasibility.md:184-191`). The client never reads them, so the refusal is a tripwire: the caller's environment is not the one the operator intended.
- **Continuity evidence** (Q4, `plan.md:670-676`). Recorded at negotiation and with every resource: the daemon `ID` (from `info`), the endpoint path, a per-daemon **sentinel volume** created at first use (its name and label carry a random nonce recorded in the node's state), and the guest `boot_id` (read through a tiny read-only helper container at negotiation). It is continuity evidence, not authentication (R3). A socket path does not prove that the daemon behind it is local (`feasibility.md:191`).

| Observed | Interpretation | Consequence |
|---|---|---|
| same ID, sentinel present, same `boot_id` | continuity | normal verification |
| same ID, sentinel present, new `boot_id` | legitimate restart (a VM or daemon restart keeps the ID, B4, `feasibility.md:958`) | containers not running are verified terminated by state; none is restarted; the run is `failed` or `held` |
| same ID, sentinel missing, or sentinel nonce differs from the node's record (for example a restored data root taken before the sentinel existed) | loss of continuity | `unknown` for every obligation |
| ID changed, or endpoint changed | replacement | `unknown` for every obligation |
| daemon unavailable | — | `unknown`; new work fails with `backend_unavailable` |

- **Negative observations require continuity.** Every "not found", "gone" or "not running" conclusion counts only under continuity; otherwise the result is `unknown` (F5; AC-7.6).
- **Node identity.** The node id (Q4) is recorded on every run, attempt, obligation and journal line. A mismatch refuses the operation or recovery before any call (`wrong_node`; `spec.md:537-542`, D7).
- **Restart policy.** None on any object. A container is started only if its creation `boot_id` equals the current one; otherwise it is removed, not started (Q3, `plan.md:659-661`).
- **Unavailability fails explicitly.** A missing socket or an unreachable daemon is `backend_unavailable`, returned within a timeout. It never waits, never escalates privilege, and never falls back to `host` (E8d, `feasibility.md:253-256`; B4, `feasibility.md:957`; AC-12.5).
- **Every call is bounded**: a timeout, no redirects, strict parsing, and an argument structure rather than a shell string (E8a, `feasibility.md:215-225`).
- **Docker Desktop's `desktop-linux` context is not used** in the autonomous profile (B7).

### Image identity and build provenance (P9, F12, R8; AC-5.3, AC-5.7 revised)

- **Reference image.** Built from a digest-pinned base (`python:3.13-slim@sha256:…`), with pinned package versions. It adds git, a non-root `worker` user and the bootstrap at `/opt/wellforge/bootstrap.py`, run as `python3 -I -S` from the image and never from the workspace (F16, `plan.md:304`). It carries no credentials or credential configuration (AC-5.3).
- **Identity of a locally built reference image** is the image `Id` recorded at build, together with build provenance: the Dockerfile hash, the base digest and the pinned package versions (AC-5.3 revised, `plan.md:494`). Verification checks both. This is "trust on recorded build", and it is stated as such. Reproducible builds are a separate follow-up (F12).
- **Build and pull are provisioning**, outside the run path (Q1). The run path creates containers only from `sha256:<recorded Id>` and never pulls.
- **Pulled images** (services, or any registry image) must have their pinned `repo@sha256:<digest>` present in `RepoDigests` (per platform for an index digest). The resolved `Id` is recorded, and an empty `RepoDigests` is rejected (E9-D, `feasibility.md:411-415`).
- **Never compare `Id` with the pinned digest.** On the classic overlay2 store, `Id` is the config digest and differs from the manifest digest. On the containerd store, `Id` equals the index digest (E5, `feasibility.md:182`; E9-D, `feasibility.md:410-411`). The check is store-agnostic: `RepoDigests` membership, the recorded `Id`, and each container's image equal to the recorded `Id` (E9-D, `feasibility.md:412-414`).
- **Architecture.** The `linux/arm64` manifest is verified for each pinned digest. An amd64-only image fails closed (`exec format error`), and emulation is never requested implicitly (B5, `feasibility.md:963-965`).
- **Image `VOLUME`s.** Helper and worker containers shadow every declared `VOLUME` path with a tmpfs at the same path (E11-A1, `feasibility.md:707`). An unshadowed `VOLUME` refuses the image. Service containers record anonymous volumes from the inspect result after create and remove them with the volume-removing delete (E9-V, `feasibility.md:417-430`; E11-A3, `feasibility.md:781`).
- **Project-image contract** (AC-5.7, documented, not built): digest-pinned base, declared tools, non-root user, no embedded credentials, `/opt/wellforge/bootstrap.py` present, the uid check, and no credential files in known locations.

### Resource scopes, ownership and obligations (P11, R2, F4; AC-2.1, AC-2.6–AC-2.8)

| Resource | Scope | Identity | Acquisition = reservation | Released when |
|---|---|---|---|---|
| workspace volume | daemon | id, recorded name and nonce; labels and `CreatedAt` verified after create (AC-2.8) | create succeeds **and** the post-create check passes | by recorded name after collection; stopped containers pin it, so they go first |
| worker, helper and service containers | daemon | id returned by create; name `wf-<kind>-<run8>-<nonce16>`; labels carry run, attempt and nonce | create succeeds | removed by recorded id after verified termination |
| pod sandbox (`run-local`) / bridge network (`unrestricted`) | daemon | id returned by create; same name and nonce scheme | create succeeds | removed by recorded id after members are gone |
| host process group (`host`) | host | pgid, and (pid, start time) pairs | spawn | verified termination (observable processes only) |
| run directories (runs root, quarantine, staging) | host | path under the service-owned state directory | `mkdir` with owner and symlink checks | cleanup after handoff |
| host ports | host | — | **never acquired**; no published ports | — |

- **Nonce.** 64 random bits per object, generated by the control plane before create. Names are not reused. A deterministic name derived from the run id is rejected, because the name would then become the ownership key (`plan.md:32-40`).
- **Ownership sequence** (AC-2.6 revised): (1) record a WF-007 obligation with kind, scope, intended name and nonce **before** any mutating request; (2) create through the API under the fencing ADR's lock; (3) verify the returned object (for volumes, labels and `CreatedAt`); (4) record the verified id. Acquisition is the reservation, never a preflight check (AC-2.2).
- **Obligations, not confirmation.** A daemon object is a WF-007 **resource obligation**: it stays open, held, unknown, released or never created, and only trusted verification of actual state changes it. Claim, complete, close and human resolve are gated by it. The states, the gates and the verification API are in `docs/adr/20261207-managed-resource-obligations.md` (plan Q2, `plan.md:582-624`); that ADR is a Proposed, uncommitted draft in this worktree. A live container therefore blocks reassignment (I6, I10).
- **Operation lock, seal and recovery.** Every mutating operation runs under the per-attempt lock with a seal and an operation journal. Recovery reconciles resources against the recorded daemon ID, endpoint and continuity before reassignment (AC-2.7, AC-7.1 revised). The protocol is in `docs/adr/20261207-external-operation-fencing.md` (plan R2, Q3).
- **Ownership evidence for deletion.** A recorded id, the nonce label, run and attempt, and the connected daemon's continuity must all match. A name or a label alone never authorizes deletion (D6, AC-7.3). Look-alike or foreign objects are left untouched and reported (AC-10.9).
- **Pre-existing objects.** A create that returns an existing object (a volume squat) or a name collision is `ownership_mismatch`. Nothing is deleted on the strength of it (E11-A4, `feasibility.md:796-798`).
- **Crash between intent and confirmation.** Adoption of an object found by its nonce, or a `not_done` answer, is decided only by the recovery verifier in the fencing ADR. Deletion by name is never the answer (AC-10.8).

### Cancellation and termination (AC-7.1, AC-7.6; I6, I8)

- **Container lifecycle.** Each container is created, attached and started through the API. There is no client process that owns the lifecycle. A dropped connection neither stops a container nor counts as termination. Cancellation is always by recorded id (`feasibility.md:195`, `:213-226`).
- **Staged protocol** (each step a fenced WF-007 fact; F14, `plan.md:302`): `cancel_requested` → `termination_signalled` (`POST containers/{recorded id}/kill`) → `termination_verified` (container inspect shows not running, or the object is gone, under continuity) → effects reconciled → cleanup.
- **Verification.** Killing a container ends its PID namespace, so `setsid` and double-forked descendants do not survive (E6, E9-6; `feasibility.md:193-196`, `:388-397`). This is observed through the daemon's view.
- **Unverified termination** (I6, I8; AC-7.1): a daemon that does not answer, continuity that is not shown, or an uncertain state leaves the attempt unresolved. Resources are not released, obligations stay `unknown`, and the run is reported `needs_human` with the evidence.
- **Host termination** (trusted-development profile only; F9, `plan.md:297`): (pid, start time) pairs are recorded, and a canary process carrying a known marker must be observed by the scan. Otherwise termination is `termination_unverified`. On macOS, where `ps` cannot read process environments (`design-review.md` F9), a non-empty group or an unobserved survivor blocks cleanup and reassignment (AC-7.2 revised). Markers are never ownership.

### Disk: hard limits and monitoring (R7; AC-11.4)

- **Hard limits (enforced):** the read-only root filesystem (no writable-layer growth); tmpfs mounts with a size, charged to `--memory`, so memory is the real ceiling (a 48 MiB write under a 32 MiB memory limit into a 64 MiB tmpfs was OOM-killed, `feasibility.md:805-806`); an optional tmpfs-backed workspace volume with a size option, for small repositories, RAM-charged and non-persistent; logs with the `none` driver.
- **Monitoring only:** disk-backed workspace volumes, the writable layer and the daemon's storage. The storage-size option is silently not enforced on Docker Desktop and refused on overlay2 without xfs with `pquota` (`feasibility.md:804`). A loop-device volume gives a hard quota, but it needs root on the daemon host and is impractical (`feasibility.md:807`). A burst writer overshot a 64 MiB threshold by 355–480 MiB before the kill (`feasibility.md:808`).
- **Statement.** Monitoring with cancellation on a threshold is monitoring that can overshoot. It is never prevention of disk exhaustion, and the WF-007 store on the same disk is not protected by any mechanism here (`feasibility.md:813`).

### Services (R5, F10; AC-4.7)

- Services are selected only by the trusted caller from a **catalogue of digest-pinned images**. They are never taken from repository files (F10, `plan.md:298`).
- **Default service profile.** The image's own non-root user (PostgreSQL `70:70`), `--cap-drop ALL` with no `--cap-add`, `no-new-privileges`, read-only root where the image allows, tmpfs for runtime paths owned by the service uid, membership of the run's pod, no published ports, log driver `none`, and anonymous volumes recorded and removed with the volume-removing delete. The non-root start needed no capability (`feasibility.md:775`; B2, `:923`). Root-started variants needed `CHOWN`, `SETUID`, `SETGID` and `DAC_OVERRIDE` or `FOWNER` in combinations (`feasibility.md:766-774`), and are not used.
- **PostgreSQL trust authentication** (`POSTGRES_HOST_AUTH_METHOD=trust`) is used only for disposable, run-owned databases holding synthetic or explicitly authorized disposable data. No service password is needed or appears in the inspect result (`feasibility.md:778-779`).
- **Caveat: the worker is a database superuser.** Under `trust`, the worker connects as the superuser role. `COPY … PROGRAM` ran as uid 70 inside the service container (`feasibility.md:782`). The service is therefore inside the worker's blast radius. It holds no grants and no credentials, has no Docker access, is never shared across runs, and never connects to production databases (R5). Anything stored in the service container or its volume is readable by the worker. A non-superuser role with init SQL would reduce this. It is not built.

### Guarantee matrix (as in the spec; `spec.md:121-135`)

| Property | `host` (trusted) | `container`, network `none` | `container`, `run-local` | `container`, `unrestricted` |
|---|---|---|---|---|
| explicit environment, no inherited host credentials (I1, I2 delivery) | environment variables only — the worker can read every file and socket the operator's uid can | yes, in the autonomous profile | yes, in the autonomous profile | environment only; ambient network credentials (metadata services, host services, Mac loopback services reached through Lima's host address) are NOT excluded |
| filesystem isolation from host HOME, original git metadata, WF-007 store, other runs (I3) | **no** | yes | yes | yes |
| process isolation from other runs (I3) | **no** (same-user processes can inspect each other) | yes | yes | yes |
| no access to other runs' services (I3) | **no** | yes | yes (own pod namespace only) | **not guaranteed** — anything reachable on the network, incl. daemon and host endpoints and Mac loopback services through `192.168.5.2` (unmeasured), is reachable |
| no outbound network / no exfiltration path | **no** | yes | no external route; run-owned services only | **no** — external services reachable, exfiltration possible |
| resource limits (CPU, memory, PIDs) | no | yes | yes | yes |
| verified termination on cancel (I6) | process group; escapees detected and reported, not guaranteed | yes (container) | yes | yes |

Container columns hold only in the autonomous isolated profile (`spec.md:133-135`). `allowlist` is refused. The `host` column is "no" for filesystem and process isolation in every case. The matrix is encoded as data in `policy.py` and printed by `doctor`, and each "yes" is asserted by behaviour in tests, not by configuration.

**Limits that are not guarantees, under every row:** the trusted computing base is the control plane, the credential resolver, the trusted operator, the host administrator, the kernel and the Docker daemon behind its trusted endpoint (`spec.md:69-72`). A caller-side authorization record is not proof of trust (Q5). A worker can read and disclose any credential it was granted (I2, AC-3.8). Repository contents and dependencies may contain secrets (I1). A worker may escape through a kernel or runtime vulnerability (`spec.md:83-86`). Any untrusted process running under the control plane's uid, including every `host` run, is inside the attack surface: it can use a Docker socket under the operator's home, the SSH agent socket, and on Linux the `docker` group, which is root-equivalent (F1, `design-review.md` F1). The autonomous profile exists to prevent that, not to accept it.

## Failure shape

**What class of mistake does this prevent, stated so it is recognisable somewhere we have not been yet:** a control or a check reports that something is *pinned* — to an endpoint, an identity, an object, an absence or a requested mechanism — when the thing it actually touched was a different one, or the observation that established the claim could not have shown otherwise. The record then reads as verified. Five forms share it. The endpoint used is not the endpoint that was named: an explicit flag names one daemon while a default, an ambient variable, a configuration file or a symlinked binary quietly picks another. An identifier that survives a change is read as continuity: an identifier that persists across a restart says nothing about what ran on it. Absence is read as evidence of absence: an empty listing, a "not found", an empty process or port table, or a probe that failed because its target was never reachable from the observer, is taken as "gone", "closed" or "isolated". An object that already exists is taken as one's own: a create that returns a pre-existing object, or a name that another party can predict, is treated as a fresh resource. A fifth form is the request-versus-effect gap: a policy, flag or authorization named in the record while the mechanism that would make it true was not reached, was replaced by a weaker one, or was never checked for its trust basis.

The symmetric cases are where this recurs:

- **Positive and negative observations.** A "verified gone" and a "not found" need the same identity evidence as the positive case. A probe that can only fail proves nothing without a positive control in the same network, which is why E4 and E10 ran controls.
- **Inbound and outbound reachability.** A published port (inbound) and a route to the host or internet (outbound) are both reachability. "No `PortBindings`" and "no route" are claims that must be tested by connection from the inside, not read from configuration. A host address such as Lima's `192.168.5.2` is an outbound route to the Mac's own services, whatever the bridge's configuration says.
- **Create and delete.** Creation records identity; deletion must match identity. A name or label that a foreign object may also carry is not identity.
- **Start and restart.** A restart preserves identifiers, so a changed daemon ID is not the only signal of change. A restart policy, or a restarted sandbox, gives a new namespace under an old name.
- **Read and write of configuration.** The client reads endpoints from places the caller did not intend: contexts, a config directory, the environment, a symlinked binary. The same configuration can be read in either direction, so a refused key must be refused on read as well as on write.
- **Stored and reloaded identity.** An image's tag, config digest, manifest digest and `Id` mean different things in different image stores. A comparison must use the identity the store actually reports for that store.
- **Granted and authorized.** A trust record, a flag or an authorization that the caller wrote is the same as a trust decision only if the trusted side verified it. The authorization being recorded does not make the caller trusted, and the write of the record does not make the authorization real.

Recognise it wherever: a trust or identity check is run against a name rather than the endpoint actually used; a "gone", "isolated" or "unreachable" conclusion is drawn from an empty or failed observation without a positive control; a restart or reconnect is treated as the same state; a create succeeds and its returned object is not checked against what was requested; a stated policy is recorded without the effect being observed; or an authorization is recorded and then used as if it were proof.

Test any proposal against this shape by asking: if the observation came back empty, or the identifier survived unchanged, does the code conclude without a check that could have failed?

## Options considered

### Option A — Two backends, container guarantees gated by deployment profile, fixed profile, pod namespace for `run-local`, failing closed (chosen)

See Decision.

**Pros:**
- A caller cannot mistake host execution for isolation: `host` declares nothing and must be asked for by name (AC-1.1, AC-1.3).
- The profile is fixed and asserted from the inspect result after create and before start (AC-5.6).
- Every refusal is distinct and happens before any side effect (AC-10.5).
- The `run-local` pod was verified on both Docker Desktop and Linux `dockerd` (E10), and on Lima rootless and rootful (B2).
- The Engine API client removes the CLI's plugin, context and symlink surfaces from the trusted path (`design-rereview.md:7-10`).

**Cons:**
- Isolated work requires a working local daemon, which on macOS in the reference runtime is a VM owned by a dedicated identity that must be provisioned by an administrator. Provisioning is WF-008B (B6, UNVERIFIED).
- The API surface is hand-written and fixed to the endpoint list. A new endpoint is a reviewed change, not a flag.
- A fixed profile does not fit every workload. A new need is a reviewed library change.

### Option B — Fall back to `host` when the container backend is unavailable (rejected)

**Pros:** work continues when Docker is down.

**Cons:** a worker meant to be isolated runs with the operator's environment and filesystem reach. The record shows the request, not the outcome.

**Rejected** (D1, `spec.md:487`; AC-1.2, AC-12.5).

### Option C — Caller-supplied Docker flags or a tunable profile (rejected)

**Pros:** a workload can receive what it needs without a library change.

**Cons:** each flag is a possible downgrade, the verified profile cannot be stated as one fixed set, and flags can come from worker or task content.

**Rejected** (AC-5.5, `spec.md:310-311`; P7, `plan.md:22`).

### Option D — The default bridge for `unrestricted` (rejected)

**Pros:** no network creation step.

**Cons:** every container on the default bridge shares one network. A service on the default bridge was reachable from another container there (E10 controls, `feasibility.md:513`). A run's `unrestricted` network would include other runs' containers.

**Rejected** (P6, `plan.md:21`).

### Option E — `--internal` network for `run-local` (rejected)

**Pros:** a named network with DNS, so services are reached by name; no per-run pod.

**Cons:** a worker reaches daemon-host listeners through the gateway IP, including the daemon's TCP API (E9-4, `feasibility.md:352-366`; E10 control, `feasibility.md:519`; Lima rootful, `feasibility.md:922`).

**Rejected** (E9; AC-4.3 revised). Only a rootless result differed (`feasibility.md:922`), and it is not sufficient.

### Option F — Host firewall rule on the bridge for `--internal` (rejected)

**Pros:** keeps `--internal` and its DNS.

**Cons:** depends on each host's firewall, which varies by distribution and is not proven; a rule must be installed by root (`feasibility.md:365`).

**Rejected.** The pod needs no bridge and no rule (E10, `feasibility.md:485-486`).

### Option G — Label-based cleanup (rejected)

**Pros:** one query finds everything a run created.

**Cons:** labels and names are writable by anyone who can create containers on the daemon. A look-alike or foreign object is deleted as if owned. Anonymous volumes carry no labels at all (E9-V).

**Rejected** (D6, `spec.md:492`; AC-7.3, AC-10.9). Ownership is the recorded id, nonce, run, attempt, node and daemon continuity.

### Option H — Remote daemons or non-default contexts (rejected)

**Pros:** a shared build or CI daemon needs no local setup.

**Cons:** a remote daemon is outside the trusted base (`spec.md:69-72`). An unauthenticated TCP daemon selected by `DOCKER_HOST` is root on the daemon host (E9, `feasibility.md:326-328`).

**Rejected** (AC-5.4, `spec.md:308-309`; P8). A future trusted remote daemon would be a new decision.

### Option I — Docker Desktop as the autonomous runtime (rejected)

**Pros:** easy to install; the context is set up by the GUI.

**Cons:** the engine and the socket exist only while a user session is running Docker Desktop. Before login, the socket is a dangling symlink (B7, `feasibility.md:977-979`; A6, `:816-830`).

**Rejected for the autonomous profile** (`plan.md:353-354`). It stays a trusted-development runtime.

### Option J — Lima with the default template (rejected)

**Pros:** the template works without edits.

**Cons:** it mounts the macOS home read-only into the VM, so a container bind mount reads `~/.ssh` and the Lima key (B2, `feasibility.md:927-928`). It also forwards published ports to the macOS loopback (rootless, `feasibility.md:929`).

**Rejected.** The reference VM is created with `--mount-none` (AC-5.8 revised, `plan.md:506`) and exposes only the Docker socket.

### Option K — Control plane inside the VM (architecture 2) (rejected as the reference)

**Pros:** hides the control plane, the WF-007 store and the resolver from other macOS processes.

**Cons:** a runtime escape from a worker reaches the control plane, the store and the resolver, because they share the VM. The same-uid trust gap remains: the operator's uid can `limactl shell` into the VM and has passwordless sudo (B3, `feasibility.md:941-952`).

**Rejected as the reference** (`plan.md:339-346`); architecture (1) with a dedicated macOS uid is the reference.

### Option L — Rootful Docker on Linux with the service user in the `docker` group (accepted only on a dedicated host)

**Pros:** no VM and no rootless setup.

**Cons:** group membership is root-equivalent on the host (`plan.md:351-352`).

**Accepted only** on a dedicated host, with that stated. The Linux reference is rootless (`plan.md:349-351`).

### Option M — gVisor or a custom container runtime (out of scope)

**Pros:** a stronger kernel boundary than a shared kernel.

**Cons:** a new runtime to install, verify and operate.

**Out of scope** (`spec.md:500`). Not ruled out for a later decision.

### Option N — Refuse `run-local` in WF-008 (not chosen; the fallback outcome)

**Pros:** nothing to prove on Linux before release.

**Cons:** no same-run service access; each project database needs another route.

**Not chosen** because the pod passed on both platforms (E10). It becomes the outcome if the negotiation probe or the Linux CI job fails (AC-4.3).

### Option O — Network allowlist now (refused in WF-008)

**Pros:** cloud-connected harnesses could run with restricted egress.

**Cons:** needs an egress proxy and its own verification, which has not been done (`feasibility.md:165`).

**Refused** (AC-4.4, `spec.md:281`). Controlled egress is a WF-009 prerequisite (`spec.md:114-119`).

### Option P — Docker CLI as the trusted path, with an explicit `-H` and an empty `--config` (rejected)

**Pros:** the CLI is the documented client, with a wide feature set and well-known behaviour.

**Cons:** the CLI runs client plugins from its configuration directory even when the endpoint does not exist (`design-rereview.md:9-10`). A `docker` path that resolves through a symlink into an operator-writable tree is not caught by checking only the named path (`design-rereview.md:7-8`). An ambient context or `DOCKER_*` variable can change the endpoint without an `-H` flag. Its feature set is larger than the endpoint list the backend needs.

**Rejected** for the trusted path (D1, `spec.md:479-486`; `plan.md:560-581`). The CLI is not invoked by the run path.

## Consequences

**Positive:**
- A host fallback or a weaker policy cannot happen silently. Each is a named refusal before any side effect (AC-1.2, AC-4.6, AC-10.5).
- Isolation claims are measured. The profile is asserted from the inspect result, limits from cgroup files, and network policy by connection attempts (AC-5.6, AC-10.6).
- The trusted path has no CLI, plugin, context or environment surface to attack or misread (Q1).
- Daemon objects are cleaned up completely and safely across repositories, because ownership is the recorded id, nonce, run, attempt, node and continuity (AC-10.4, AC-10.8, AC-10.9).
- Termination uncertainty blocks release instead of being reported as success (I6, I8).
- Once the runtime is provisioned as a boot-time service (WF-008B), Docker no longer depends on a logged-in GUI session (AC-12.5 revised, `plan.md:504`; boot behaviour UNVERIFIED).

**Negative / trade-offs:**
- Each daemon object carries WF-007 obligation records and the journal lines of the fencing ADR around it, which adds latency and store load.
- Unattended isolated execution needs a provisioned service identity and a Lima VM or rootless daemon. Provisioning is WF-008B and needs an administrator once.
- The hand-written client must be kept to the endpoint list; any gap is a reviewed change.
- On macOS with FileVault on, an unplanned reboot stops at pre-boot authentication. WellForge availability is then bounded by OS availability, and that is documented, not bypassed (R1; B1, `feasibility.md:901`).
- A fixed profile means new workloads need a reviewed library change.
- Pod members share fate: a service is reachable by the worker and by every other member.
- Host verification is partial by nature. The host backend reports the unverified remainder, and it is not used for isolated work.

**Risks:**
- **Same-uid compromise.** Any untrusted process under the uid that owns the VM or the daemon can use the socket, and on rootless or rootful daemons can reach the operator's files (F1; B2, B3). Mitigation: the autonomous profile, with a dedicated service identity that owns the runtime; concurrent host and container runs under one identity are refused. The dedicated identity is **UNVERIFIED** until provisioned (B6).
- **Linux parity is partly proven.** E9 and E10 ran on a nested Linux `dockerd` on the Desktop VM kernel. E11-A1 and A3 also ran on Lima (Ubuntu 26.04, kernel 7.0). Native Linux CI runners are not yet exercised. Kernel-specific behaviour (AppArmor, cgroup kill) is proven only by the Linux CI job (AC-10.13; `feasibility.md:314-315`).
- **Boot and login behaviour is unverified.** Boot-before-login, a LaunchDaemon running Virtualization.framework for a hidden user, and survival across logout are UNVERIFIED (B1, B6, `feasibility.md:899`). Until they are verified, unattended macOS operation is documented as best-effort with a logged-in user.
- **Image-store differences.** A comparison of `Id` with a manifest digest passes on one store and fails on another. Mitigation: the check above, which uses `RepoDigests` membership and the recorded `Id`.
- **Daemon restart with unchanged identity.** A restart keeps the daemon ID. Mitigation: continuity by sentinel and `boot_id` (Q4); a `failed` or `held` run; no restart and no resumption.
- **Cloned or restored data root.** A copy of the daemon's state keeps the daemon ID. A copy taken before the sentinel existed, or one whose sentinel differs from the node's record, is read as loss of continuity and every obligation is `unknown`. A faithful clone taken after the sentinel was created carries the same sentinel and nonce, so the check does not detect it. Mitigation: none in plan revision 3; this is open point 5 (`design-rereview.md:35-37`, F5, SPECULATIVE, and the plan's test at `plan.md:735-736` assumes a missing nonce).
- **Disk exhaustion by a worker.** Volumes and the daemon's storage have no hard quota on these platforms. Mitigation: hard limits where they exist, and monitoring with cancellation; never claimed as prevention (R7).
- **`unrestricted` is exfiltration-capable by design.** Documented, authorized and recorded (AC-4.5); not a protection.
- **Lima host address exposes Mac loopback services under `unrestricted`.** Reported by the second review (`design-rereview.md:20-21`), not yet measured. Mitigation: `unrestricted` is a reduced-guarantee profile that is not approved for untrusted autonomous workers; the preflight refuses on a positive answer, and the address is an open point for the probe list.
- **Services are inside the worker's blast radius.** A database service under `trust` is controlled by the worker (E11-A3). Mitigation: services hold no secrets and no grants, are never shared, and never touch production data.
- **Probe results read as isolation.** A clean preflight says nothing about isolation. Mitigation: probes are diagnostics; the absence of a response is never taken as isolation (AC-4.5, `plan.md:493`).
- **Dependency on uncommitted ADRs.** I10 depends on `docs/adr/20261207-external-operation-fencing.md`, the reference-deployment ADR, and `docs/adr/20261207-managed-resource-obligations.md`, all uncommitted drafts in this worktree. Mitigation: commit and review them together before approval.

**Open points** (for the maintainer and the plan owner):
1. **Network endpoints.** `unrestricted` needs a run-owned bridge network, and the sandbox needs no network create. The Q1 endpoint list (`plan.md:566-571`) has no `networks` endpoints. Either add create and remove to the allow-list in a reviewed change, or refuse `unrestricted` in WF-008 until they are added.
2. **Probe list.** Whether `192.168.5.2` (Lima's host address) joins the `unrestricted` preflight probes. Plan revision 3 does not list it.
3. **Dangling `may_execute` closure.** The `never_created` condition in plan Q2 (`plan.md:597`) needs a closure rule for a `may_execute` without a conclusive outcome. The fencing ADR keeps such an obligation `unknown` until this is defined.
4. **Controlled egress.** Whether `unrestricted` may ever be used for an autonomous worker before controlled egress exists: this ADR says no, per `spec.md:114-119`.
5. **Faithful clones of the daemon's data root.** The sentinel does not separate a faithful clone from the original, because the clone carries the same sentinel volume and nonce. A continuity mechanism the daemon cannot copy is needed, or the limit is stated and the policy refuses restored data roots for autonomous work. Plan revision 3 does not decide this.

---

## History

- **2026-12-07, plan revision 1 (first ADR).** `run-local` was an `--internal` Docker network. Each container ran as the workspace owner's uid, and the workspace was a host bind mount. Image identity was the recorded `Id`, with registry digests compared for pulled images only. Linux parity was listed as unverified because E9 was missing from the evidence. Superseded by the entries below.
- **2026-12-07, E9 (Linux dockerd parity, `feasibility.md:293-478`).** A worker on an `--internal` network reached daemon-host listeners through the gateway IP (E9-4). Image `Id` differs from `RepoDigests` on overlay2 (E9-D). Anonymous volumes leak without `rm -v` (E9-V). Bind-mount ownership is numeric and `-v` creates root-owned sources (E9-B). `run-local` changed to the pod namespace; `--internal` rejected; mounts restricted to `--mount`; `PortBindings` asserted empty.
- **2026-12-07, E10 (pod network namespace, `feasibility.md:480-636`).** The pod passed on Docker Desktop and Linux `dockerd`: members reach each other on loopback only, with no gateway, no daemon endpoint, no internet and no other pod. Joiners keep the profile. A stopped sandbox must not be restarted. Adopted as `run-local`.
- **2026-12-07, E11 part A (`feasibility.md:638-854`).** Workspace as a run-owned volume (A1, see the workspace ADR). The handoff helper must not let git read worker configuration (A2). A PostgreSQL service runs non-root with no capabilities; the worker is a superuser under `trust` (A3). Daemon-scoped volumes are idempotent on name and ignore labels, so a post-create check is required (A4). Hard disk limits are tmpfs, memory-charged volumes, and logs; volumes and the writable layer are monitored only (A5). Docker Desktop works only with a logged-in session (A6).
- **2026-12-07, E11 part B (`feasibility.md:855-1014`).** Lima rootless and rootful pass the same checks. The default Lima template mounts the macOS home, so `--mount-none` is required (B2). A rootless VM forwards published ports to macOS loopback, so `PortBindings` is asserted empty (B2). Rootful `--internal` networks reach VM listeners (B2). Restarts are detected from container state, since the daemon ID survives them (B4). ARM64 images run natively; amd64-only images fail closed (B5). A dedicated service uid, boot-before-login and FileVault are analysis only (B1, B6). Architecture (1) is the reference (B3).
- **2026-12-07, design review (`design-review.md` F1–F18).** Container guarantees apply only in the autonomous profile; trusted-development runs are labelled (F1). `unrestricted` is probed, with an open point on refusal (F2). The lease is re-checked before each start and held-resource semantics apply (F3, F4). The daemon ID and endpoint are bound to every resource (F5). Logs are not stored (F11). Images are identified by recorded `Id` with build provenance, and "trust on recorded build" is stated as such (F12). Services are restricted to a catalogue (F10). *Annotation, plan revision 3: the per-start lease re-check named here is withdrawn. A lease check is a liveness aid; the fence is the lock and seal (`docs/adr/20261207-external-operation-fencing.md`).*
- **2026-12-07, maintainer decisions after the design review (`spec.md:88-119`, `spec.md:114-119`, `spec.md:460-472`).** Deployment profiles and platforms adopted. `unrestricted` is a reduced-guarantee profile and not an approved production profile for untrusted autonomous cloud-connected workers. Controlled egress is a WF-009 prerequisite. Probes are diagnostics only. AC-4.5 was revised accordingly.
- **2026-12-07, plan revision 2 (`plan.md:318-515`, R1–R8 and revised acceptance criteria).** Adopted R1 (profiles and reference runtime; see `docs/adr/20261207-reference-deployment.md`, an uncommitted draft), R2 (fencing; `docs/adr/20261207-external-operation-fencing.md`, an uncommitted draft), R3 (daemon identity and restarts), R4 (volume workspace, see workspace ADR), R5 (services), R7 (disk) and R8 (`--mount` only, `--pull never`, `PortBindings` assertion, `--mount-none`). Superseded plan P11's intent-then-confirm wording with held-resource semantics (R2, F4), and P9's image-identity wording with recorded `Id` plus build provenance (AC-5.3 revised).
- **Citation corrections in this revision.** The decisions table is at `spec.md:483-494`; the earlier citations `430-439` and `436` pointed at unrelated text. The earlier statement that E9 was absent from the evidence is withdrawn.
- **Open for the maintainer (revision 2).** (1) Whether a reachable Docker API port or metadata address refuses `unrestricted` (F2 versus the revised AC-4.5). (2) Whether `unrestricted` may ever be used for an autonomous worker before controlled egress exists: this ADR says no, per `spec.md:114-119`. (3) The reference-deployment and fencing ADRs are uncommitted drafts; their wording is not reviewed here and must agree with this ADR before approval.
- **2026-12-07, second independent review (`specs/20261207-workspace-isolation/design-rereview.md`).** Counterexamples recorded: the Docker CLI executes a planted client plugin even with a nonexistent endpoint (F1, `:9-10`); a symlinked `docker` binary passes a check on the named path (F1, `:7-8`); the lease-check wording was superseded (F2, `:18-21`); the Lima host address reaches Mac loopback services (F2, `:20-21`, unmeasured); the daemon ID is copyable (F5, `:35-37`); and a `needs_human` dead end with reversed `done` (F4, `:29-34`).
- **2026-12-07, plan revision 3 (`specs/20261207-workspace-isolation/plan.md:554-695`, Q1, Q3–Q6; decisions D1, D2, D4, D7 at `spec.md:479-542`).** Changes made in this revision:
  1. The trusted path is a stdlib Docker Engine API client over an explicit validated socket. No CLI, plugin, context, environment or configuration file is consulted; endpoints are an allow-list; responses are bounded (Q1, `plan.md:560-581`; D1, `spec.md:479-486`). The CLI alternative is Option P (rejected).
  2. Daemon continuity is defined by daemon ID, endpoint, a per-daemon sentinel volume and the guest `boot_id`. Restart, replacement and loss of continuity are distinguished; a changed or unavailable daemon yields `unknown` (Q4, `plan.md:670-676`; D7, `spec.md:537-542`).
  3. The trusted invocation boundary is defined: a process running as the control-plane identity, no root, no listening socket, and a caller-side record that is not proof of trust (Q5, `plan.md:678-686`; D4, `spec.md:504-510`).
  4. The `unrestricted` preflight decision is recorded: a positive response refuses with `unrestricted_unsafe_host`, and the absence of a response is never isolation (AC-4.5, `plan.md:493`). The open point (1) of revision 2 is closed on that point. The probe list is a non-exhaustive denylist, used only to refuse.
  5. The stale line "lease re-checked before each start" is no longer in the body. The design-review history entry above carries an annotation that withdraws it (Q3, `plan.md:647-661`).
  6. Under `unrestricted`, Mac loopback services reachable through Lima's host address (`192.168.5.2`, `design-rereview.md:20-21`) are named. The matrix and the risks are updated; the measurement is open.
  7. Deployment-profile provisioning (service identity, protected installation, node id, Lima autostart) belongs to WF-008B, as D2 states (`spec.md:488-494`); see `docs/adr/20261207-reference-deployment.md`.
  8. Restart policy: none on any object; a start is refused unless the creation `boot_id` equals the current one (Q3, `plan.md:659-661`).
  9. Post-create assertions and the rest of the profile now refer to the inspect result, not to the CLI.
  10. The `unrestricted` network endpoints are not in the Q1 allow-list (open point 1).
  11. Continuity against a faithful clone of the data root is not decided (open point 5). The plan's test at `plan.md:735-736` assumes a missing nonce, which a faithful clone does not produce.
- **Open for the maintainer (after revision 3).** The five points under Consequences > Open points. Revision 2's point (1) is closed on the refusal rule; point (2) remains open. The obligations ADR (`docs/adr/20261207-managed-resource-obligations.md`) now exists as a Proposed, uncommitted draft and must be reviewed with this ADR.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
