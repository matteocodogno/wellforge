# 20261207 — Two Backends and Deployment Profiles; Isolated Requests Fail Closed; Daemon Objects Are Owned by Recorded Identity

**Date:** 2026-12-07  
**Status:** Proposed (WF-008 plan revision 2 in review)  
**Deciders:** WellForge maintainers (WF-008 owner; spec decisions D1–D8 at `specs/20261207-workspace-isolation/spec.md:483-494`; deployment profiles and platforms as decided after the design review at `spec.md:88-119`; plan revision 2 awaiting approval)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/` `policy.py`, `docker.py`, `resources.py`, `backends/container.py`, `backends/host.py`; `wellforge-plugin/scripts/forge-worker.py`; `adapters/worker-image/`; not yet built)

---

## Context

Today a worker inherits the operator's environment, `HOME`, network and Docker daemon, and WF-007 fences only store operations (`specs/20261207-workspace-isolation/spec.md:15-34`). The spec requires two backends: a trusted `host` backend that claims no isolation, and a Docker `container` backend that is the first isolated one, with a measured minimum profile and no fallback to `host` (`spec.md:194-204`, AC-1.1–AC-1.3; D1 at `spec.md:487`). The container guarantees hold only in the **autonomous isolated profile**, where no untrusted process runs under the control plane's identity. The reference runtime proposed in plan R1 is a Docker-compatible daemon in a Lima VM owned by a dedicated service identity (`spec.md:88-119`; `plan.md:324-365`, R1). The evidence is Docker Desktop, a nested Linux `dockerd`, and Lima on macOS (`feasibility.md:9-24`; E1–E11 at `feasibility.md:31-999`).

## Decision

We will ship exactly two execution backends. `host` is trusted, requires an explicit `trusted_host=True`, claims no isolation property, and is available only in the trusted-development profile. `container` (Docker) is the only isolated backend: it applies a fixed, library-defined security profile, a per-run network policy that is enforced or refused, and run-owned daemon objects identified by recorded id, nonce and daemon identity. An isolated request that cannot be fully satisfied fails closed with a distinct error before any object is created, and never falls back to `host`.

### Deployment profiles and backends (spec `88-119`; R1; AC-1.1–AC-1.3)

- **Autonomous isolated profile** (`spec.md:93-100`): a dedicated service identity (`_wellforge` on macOS, a system user on Linux) owns the control plane, its state, its repository clones and the container runtime. No untrusted host workload runs under that identity. Before every run, every executable, configuration, state and runtime-socket path and every parent directory is `lstat`-checked: owned by the service identity or root, not group- or other-writable. A failure is `backend_unavailable` naming the path (`plan.md:334-338`). Concurrent host and container runs under one identity are refused. That is necessary, not sufficient.
- **Trusted-development profile** (`spec.md:90-92`): the operator's own account, with `host` and/or any local container runtime. No claim that untrusted host processes cannot tamper with the control plane. A container run in this profile is recorded as having no container guarantees.
- **The container columns of the guarantee matrix hold only in the autonomous profile** (`spec.md:133-135`). An isolated request (AC-1.2) is accepted only when the autonomous preconditions hold: the protected-path chain, an explicit endpoint with a recorded daemon ID, and every required capability.
- **`host`** requires `trusted_host=True` (AC-1.3), labels every record as trusted-host, and is refused while the same identity runs autonomous work (`plan.md:486`). It acquires only run-scoped resources (workspace, temp dir, socket dir) and manages no project databases or ports (`plan.md:26`, P11; AC-2.4 revised). Its termination is verified only for observable processes; on macOS an unverified termination blocks cleanup and reassignment (AC-7.2 revised, `plan.md:500`).
- **Reference runtime** (`plan.md:339-352`, R1; architecture (1), `feasibility.md:937-952`): the native control plane, as the service user, drives workers in a Lima ≥ 2.2 VM owned by that user, with `vz`, rootless Docker, `--mount-none`, and a boot-time autostart installed once at provisioning (`limactl autostart --condition=boot --user <service>`). The control plane reaches the VM's socket with an explicit `-H unix://…`. On Linux, the reference is the service user's rootless Docker under lingering systemd. Rootful Docker, with the service user in the `docker` group, is accepted only on a dedicated host, and it is root-equivalent (`plan.md:349-352`).
- **Docker Desktop** is a trusted-development runtime only. Its engine runs inside the GUI session and is not available before login (`plan.md:353-354`; B7, `feasibility.md:977-979`).
- **Negotiation first** (I5, `spec.md:163-164`; `plan.md:119-120`): every refusal is decided before any side effect.

### Container security profile (fixed; E5, E10, E11)

Every worker, helper and joined member is created with this profile and no other Docker option (AC-5.1, AC-5.5; `plan.md:22`, P7). The caller supplies only resource limit values and the name of a library-defined profile.

- `--user 10001:10001`, fixed. The image check `uid ≠ 0` applies at negotiation. The image's `worker` user supplies a passwd entry only (`feasibility.md:656-657`, E11 profile).
- `--cap-drop ALL`, no `--cap-add`. The documented minimum in AC-5.1 is the empty set; the verified result is `CapEff 0`, `NoNewPrivs 1` (`feasibility.md:172`, `:557`).
- `--security-opt no-new-privileges`; no `--privileged`; no `--device`.
- No host PID, IPC or network namespace. Network is set only by the network policy below.
- `--read-only` root filesystem. `--tmpfs /tmp` and a run-owned `HOME` as tmpfs at mode `0700`, owned by the worker uid, size-capped, `noexec,nosuid` (`feasibility.md:169`).
- `--pids-limit`, `--memory` with `--memory-swap` equal to it, and `--cpus`. The E5 values were 64 PIDs, 256 MiB and 1 CPU (`feasibility.md:169`). The limits must be verified from `docker inspect` and from the container's own cgroup files at start-up, not from the flags alone (`feasibility.md:931`).
- **Mounts: `--mount` only, never `-v`.** The only mount is the workspace volume (`--mount type=volume,src=<recorded name>,dst=/workspace`). `-v` on a missing source creates it as root, while `--mount` fails closed (E9-B, `feasibility.md:441-448`). No Docker socket, host `HOME`, original git common directory or WF-007 store is ever present (AC-5.2, `spec.md:299-300`).
- `--init` as PID 1, so that the bootstrap can `exec` its child without owning reaping (`feasibility.md:121`).
- No TTY. Grant values go to the bootstrap over stdin only (P4). `-it` is never used; it fails on a non-TTY input (E11-A6).
- `--pull never`; the container is created from `sha256:<recorded Id>` (F11, R8, `plan.md:299`, `:474-479`).
- `--log-driver none`. Output is streamed through an attach into run-owned, owner-only files with a size cap. With `none`, `docker logs` cannot read anything (E11-A5, `feasibility.md:810`).
- No restart policy on any object (see Daemon trust).
- Labels are for discovery only and never grant ownership (D6, `spec.md:492`).
- **Post-create assertion** (AC-5.6; `feasibility.md:180`, `:559`). After create and before start, the runner reads `docker inspect` and fails closed on any difference from: `User`, `Privileged=false`, `CapAdd` empty, `CapDrop=[ALL]`, `SecurityOpt`, private PID and IPC mode, exactly one mount (the workspace volume), no devices, `PortBindings` empty and `Ports` empty, `ReadonlyRootfs=true`, memory, swap and CPU limits, `NetworkMode` (see Network policies), no restart policy, and `Config.Env` equal to the declared environment. Image `Config.Env` extras are refused (`feasibility.md:124`).
- Every joined member (sandbox, service, worker) carries this same profile (E10 check 4, `feasibility.md:555-560`).

### Network policies (per run, recorded; enforced or refused)

| Policy | Container backend | Host backend |
|---|---|---|
| `none` | `--network none`. Enforced by **effective reachability**, not interface enumeration: positive controls succeed, and outbound, host, gateway, daemon endpoint, metadata, other-run and internet destinations all fail (AC-4.2 revised, `plan.md:491`; E4, E9-4, E10 check 2). | refused (`network_policy_unsupported`) |
| `run-local` | pod network namespace, described below (AC-4.3 revised, `plan.md:492`) | refused |
| `unrestricted` | run-owned, non-internal bridge network created by the run, **never the default bridge**. Requires `unrestricted_authorized=True` from the caller; recorded as authorized. Reduced-guarantee profile (AC-4.5 revised, `plan.md:493`). | only with explicit authorization |
| `allowlist` | refused (`network_policy_unsupported`). Controlled egress is a **mandatory WF-009 prerequisite** before autonomous cloud-connected execution (`spec.md:114-119`; AC-4.4). | refused |

**`run-local` is a pod network namespace** (P6 revised; E10, `feasibility.md:480-636`):

- A run-owned **sandbox** container with `--network none`, the profile above, `--init`, `--pids-limit 16` (4 broke `docker exec` on Linux, `feasibility.md:619-620`), and a non-exiting command. Its id is recorded.
- The run's declared service containers and the worker join it with `--network container:<recorded sandbox full id>`. Members talk to each other on `127.0.0.1`. There is no gateway, no route, no DNS and no published port.
- The daemon itself refuses `-p`, `-P`, `--expose`, `--dns`, `--add-host` and `--hostname` on joiners (`feasibility.md:590-599`). The backend still asserts `PortBindings` empty, because a rootless Lima VM forwards published ports to the macOS loopback (E11-B2, `feasibility.md:929`).
- **Joiner target check.** A joiner's `NetworkMode` must equal `container:<recorded sandbox id>`. A joiner pointing at any other container, which could be a bridge container, is refused (`feasibility.md:623-625`).
- **Negotiation probe.** The daemon must accept `container:` joins, the pod must show only `lo` with no route, and the internet, host, gateway and daemon endpoints must be unreachable from a member. Otherwise the policy is refused (`network_policy_unsupported`; AC-4.3 revised; `plan.md:56`).
- **Shared fate (intended).** Every pod member reaches every port of every other member, and two services cannot bind the same port (E10 check 3, `feasibility.md:550-551`). Services are run-owned, so this is accepted. A service that must be shielded from the worker cannot live in the pod.
- **Sandbox lifecycle.** A joiner cannot start while the sandbox is stopped (`feasibility.md:565`). A stopped and restarted sandbox gives a new namespace, while the old joiners keep the old loopback, and a fresh worker cannot reach them. This is a silent split with no external reach (`feasibility.md:566-568`). The backend therefore treats a sandbox that is not running as **run failure**: cancel and clean up, never restart. Members carry no restart policy.
- **Teardown** removes joiners first, then the sandbox, each by recorded id (`feasibility.md:575-586`). If the sandbox disappears first, the joiners still need removal by their recorded ids.

**`--internal` is rejected for `run-local`** (E9-4, `feasibility.md:352-366`). A worker on an `--internal` network reached the daemon host's listeners through the network's gateway IP, including the daemon's own TCP API. The same result was reproduced on Linux (E10 controls, `feasibility.md:519`) and on Lima rootful (`feasibility.md:922`). The Lima rootless result was different, because its bridge lives in rootlesskit's own namespace (`feasibility.md:922`). That difference is not a reason to re-admit `--internal` on rootless evidence alone. A host firewall rule on the bridge was considered and rejected, because the pod has no bridge to filter (E10, `feasibility.md:485-486`).

**`unrestricted` is a reduced-guarantee profile** (`spec.md:114-119`):

- It requires the caller's explicit authorization and is recorded as such. Its record states that it does not prevent exfiltration (AC-4.5 revised).
- It is **not approved as the production isolation profile for untrusted autonomous cloud-connected workers**. Cloud-connected harnesses need egress, so they can run here only as a documented reduced-guarantee, and controlled egress is a WF-009 prerequisite.
- Its network is never the default bridge. A service on the default bridge was reachable from another container there (E10 control, `feasibility.md:513`), so a run's network on that bridge would include other runs' containers.
- At negotiation, the backend probes the bridge gateway, the daemon's TCP listeners reported by `docker info`, the Docker API ports 2375 and 2376, `host.docker.internal`, and the link-local metadata addresses (`169.254.169.254`, `fd00:ec2::254`) (F2, `plan.md:290`). **Probe results are diagnostics.** They never establish isolation, and a clean result does not make `unrestricted` safe. F2 also proposed refusing the policy when the daemon API or a metadata address answers (`unrestricted_unsafe_host`). The revised AC-4.5 does not restate that refusal, so it is an **open point for the maintainer** (see History).

### Daemon trust and endpoint binding (R3; F1, F5; AC-1.2, AC-5.4 revised)

- **Explicit endpoint on every call.** Every `docker` invocation passes `-H unix://<socket path>`, runs with a constructed environment and `--config <run-owned empty directory>`, and never consults a context. Without `-H`, `--config` alone falls back to the `default` context, which can point at a different socket (F5; `feasibility.md:819`).
- **Refused ambient configuration.** `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_TLS_VERIFY`, `DOCKER_CERT_PATH` and `DOCKER_CONFIG`, and any non-default context in the caller's environment, are refused with `docker_untrusted_context` (`spec.md:267-268`; `feasibility.md:184-191`).
- **Protected socket chain.** The socket path and every parent directory are `lstat`-checked: owned by the service identity or root, owner-only directories, and the socket owned by the service identity (`feasibility.md:907-908`, `:913`).
- **Daemon ID as continuity evidence.** `docker info --format {{.ID}}` is recorded at the trust check and with every resource. It is continuity evidence, not authentication (R3). A socket path does not prove that the daemon behind it is local (`feasibility.md:191`).
- **Negative observations require the same ID.** Every "not found", "gone" or "not running" conclusion needs the current daemon ID to match the recorded one. Otherwise the result is `unknown` (F5; AC-7.6).
- **Restarts are read from container state.** A VM or daemon restart keeps the daemon ID (B4, `feasibility.md:958`). Restarts are therefore detected from state: `State.StartedAt` later than the recorded start, `Exited (255)` with `FinishedAt` at the stop, or a missing run-owned sentinel object recorded at run start (optional, `feasibility.md:959`). A container found exited after a runtime restart is verified terminated, since its processes cannot survive the restart. The run is still marked `failed` or `held`, never resumed. A daemon that is unavailable or whose ID changed yields `unknown` and never verified termination (R3; AC-7.6).
- **No restart policy on any object.** `--restart unless-stopped` containers were restarted by the daemon after a VM stop (`feasibility.md:958`). No worker, helper, sandbox or service carries a restart policy (E10, `feasibility.md:573`).
- **Unavailability fails explicitly.** A missing socket or an unreachable daemon is `backend_unavailable`, returned within a timeout. It never waits, never uses `sudo`, and never falls back to `host` (E8d, `feasibility.md:253-256`; B4, `feasibility.md:957`; AC-12.5).
- **Every probe is bounded.** Every call has a timeout, `stdin=/dev/null`, no TTY, and an argument list rather than a shell string (E8a, `feasibility.md:215-225`; E1 note, `feasibility.md:26-27`).
- **Docker Desktop's `desktop-linux` context is not used** in the autonomous profile (B7).

### Image identity and build provenance (P9, F12, R8; AC-5.3, AC-5.7 revised)

- **Reference image.** Built from a digest-pinned base (`python:3.13-slim@sha256:…`), with pinned package versions. It adds git, a non-root `worker` user and the bootstrap at `/opt/wellforge/bootstrap.py`, run as `python3 -I -S` from the image and never from the workspace (F16, `plan.md:304`). It carries no credentials or credential configuration (AC-5.3).
- **Identity of a locally built reference image** is the image `Id` recorded at build, together with build provenance: the Dockerfile hash, the base digest and the pinned package versions (AC-5.3 revised, `plan.md:494`). Verification checks both. This is "trust on recorded build", and it is stated as such. Reproducible builds are a separate follow-up (F12).
- **Pulled images** (services, or any registry image) must have their pinned `repo@sha256:<digest>` present in `RepoDigests` (per platform for an index digest). The resolved `Id` is recorded, and an empty `RepoDigests` is rejected (E9-D, `feasibility.md:411-415`).
- **Never compare `Id` with the pinned digest.** On the classic overlay2 store, `Id` is the config digest and differs from the manifest digest. On the containerd store, `Id` equals the index digest (E5, `feasibility.md:182`; E9-D, `feasibility.md:410-411`). The check is store-agnostic: `RepoDigests` membership, the recorded `Id`, and each container's `.Image` equal to the recorded `Id` (E9-D, `feasibility.md:412-414`).
- **Architecture.** The `linux/arm64` manifest is verified for each pinned digest. An amd64-only image fails closed (`exec format error`), and emulation is never requested implicitly (B5, `feasibility.md:963-965`).
- **Image `VOLUME`s.** Helper and worker containers shadow every declared `VOLUME` path with a `--tmpfs` at the same path (E11-A1, `feasibility.md:707`). An unshadowed `VOLUME` refuses the image. Service containers record anonymous volumes from `.Mounts` after create and remove them with `rm -fv` (E9-V, `feasibility.md:417-430`; E11-A3, `feasibility.md:781`).
- **Project-image contract** (AC-5.7, documented, not built): digest-pinned base, declared tools, non-root user, no embedded credentials, `/opt/wellforge/bootstrap.py` present, the uid check, and no credential files in known locations.

### Resource scopes, ownership and held-resource semantics (P11, R2, F4; AC-2.1, AC-2.6–AC-2.8)

| Resource | Scope | Identity | Acquisition = reservation | Released when |
|---|---|---|---|---|
| workspace volume | daemon | id, recorded name and nonce; labels and `CreatedAt` verified after create (AC-2.8) | create succeeds **and** the post-create check passes | by recorded name after collection; stopped containers pin it, so they go first |
| worker, helper and service containers | daemon | id returned by create; name `wf-<kind>-<run8>-<nonce16>`; labels carry run, attempt and nonce | create succeeds | `rm -fv` by recorded id, after verified termination |
| pod sandbox (`run-local`) / bridge network (`unrestricted`) | daemon | id returned by create; same name and nonce scheme | create succeeds | removed by recorded id after members are gone |
| host process group (`host`) | host | pgid, and (pid, start time) pairs | spawn | verified termination (observable processes only) |
| run directories (runs root, quarantine, staging) | host | path under the service-owned state directory | `mkdir` with owner and symlink checks | cleanup after handoff |
| host ports | host | — | **never acquired**; no published ports | — |

- **Nonce.** 64 random bits per object, generated by the control plane before create. Names are not reused. A deterministic name derived from the run id is rejected, because the name then becomes the ownership key (`plan.md:32-40`).
- **Ownership sequence** (AC-2.6 revised): (1) record a WF-007 effect intent with kind, scope, intended name and nonce **before** create; (2) native create; (3) verify the returned object (for volumes, labels and `CreatedAt`); (4) confirm with the verified id. Acquisition is the reservation, never a preflight check (AC-2.2).
- **Held-resource semantics** (F4, R2): a resource effect means "this object exists until verified removed". It is confirmed `done` only after verified removal, or `not_done` when the journal and the daemon prove it never existed. Until then it is `intended`, which blocks a new claim on the attempt and refuses completion. A live container therefore blocks reassignment (I6, I10).
- **Operation lock, seal and recovery.** Every external operation runs under a per-attempt lock with a seal and an operation journal, and recovery reconciles resources against the recorded daemon ID and endpoint before reassignment (AC-2.7, AC-7.1 revised). The protocol is specified in `docs/adr/20261207-external-operation-fencing.md` (plan R2). That file is currently an uncommitted draft in the working tree, so this ADR depends on it for I10 until it is committed.
- **Ownership evidence for deletion.** A recorded id, the nonce label, run and attempt, and the connected daemon's ID must all match. A name or a label alone never authorizes deletion (D6, AC-7.3). Look-alike or foreign objects are left untouched and reported (AC-10.9).
- **Pre-existing objects.** A create that returns an existing object (a volume squat) or a name collision is `ownership_mismatch`. Nothing is deleted on the strength of it (E11-A4, `feasibility.md:796-798`).
- **Crash between intent and confirmation.** Adoption of an object found by its nonce, or a `not_done` answer, is decided only by the recovery verifier in the fencing ADR. Deletion by name is never the answer (AC-10.8).

### Cancellation and termination (AC-7.1, AC-7.6; I6, I8)

- **Container lifecycle.** Each container is created, inspected and started detached. The `docker` client process is never the lifecycle owner, and cancellation is always by recorded id (`feasibility.md:195`, `:213-226`). Killing the client does not stop the container.
- **Staged protocol** (each step a fenced WF-007 fact; F14, `plan.md:302`): `cancel_requested` → `termination_signalled` (`docker kill <recorded id>`) → `termination_verified` (`docker inspect` shows not running, or the object is gone, with the daemon ID matching) → effects reconciled → cleanup.
- **Verification.** Killing a container ends its PID namespace, so `setsid` and double-forked descendants do not survive (E6, E9-6; `feasibility.md:193-196`, `:388-397`). This is observed through the daemon's view.
- **Unverified termination** (I6, I8; AC-7.1): a daemon that does not answer, a changed daemon ID, or an uncertain state leaves the attempt unresolved. Resources are not released and the run is reported `needs_human` with the evidence.
- **Host termination** (trusted-development profile only; F9, `plan.md:297`): (pid, start time) pairs are recorded, and a canary process carrying a known marker must be observed by the scan. Otherwise termination is `termination_unverified`. On macOS, where `ps` cannot read process environments (`design-review.md` F9), a non-empty group or an unobserved survivor blocks cleanup and reassignment (AC-7.2 revised). Markers are never ownership.

### Disk: hard limits and monitoring (R7; AC-11.4)

- **Hard limits (enforced):** the read-only root filesystem (no writable-layer growth); tmpfs mounts with `size=`, charged to `--memory`, so `--memory` is the real ceiling (a 48 MiB write under `--memory 32m` into a 64 MiB tmpfs volume was OOM-killed, `feasibility.md:805-806`); an optional tmpfs-backed workspace volume with `o=size=`, for small repositories, RAM-charged and non-persistent; logs with `--log-driver none`.
- **Monitoring only:** disk-backed workspace volumes, the writable layer and the daemon's storage. `--storage-opt size=` is silently not enforced on Docker Desktop and refused on overlay2 without xfs with `pquota` (`feasibility.md:804`). A loop-device volume gives a hard quota, but it needs root on the daemon host and is impractical (`feasibility.md:807`). A burst writer overshot a 64 MiB threshold by 355–480 MiB before the kill (`feasibility.md:808`).
- **Statement.** Monitoring with cancellation on a threshold is monitoring that can overshoot. It is never prevention of disk exhaustion, and the WF-007 store on the same disk is not protected by any mechanism here (`feasibility.md:813`).

### Services (R5, F10; AC-4.7)

- Services are selected only by the trusted caller from a **catalogue of digest-pinned images**. They are never taken from repository files (F10, `plan.md:298`).
- **Default service profile.** The image's own non-root user (PostgreSQL `--user 70:70`), `--cap-drop ALL` with no `--cap-add`, `no-new-privileges`, read-only root where the image allows, tmpfs for runtime paths owned by the service uid, membership of the run's pod, no published ports, `--log-driver none`, and anonymous volumes recorded and removed with `rm -fv`. The non-root start needed no capability (`feasibility.md:775`; B2, `:923`). Root-started variants needed `CHOWN`, `SETUID`, `SETGID` and `DAC_OVERRIDE` or `FOWNER` in combinations (`feasibility.md:766-774`), and are not used.
- **PostgreSQL trust authentication** (`POSTGRES_HOST_AUTH_METHOD=trust`) is used only for disposable, run-owned databases holding synthetic or explicitly authorized disposable data. No service password is needed or appears in `docker inspect` (`feasibility.md:778-779`).
- **Caveat: the worker is a database superuser.** Under `trust`, the worker connects as the superuser role. `COPY … PROGRAM` ran as uid 70 inside the service container (`feasibility.md:782`). The service is therefore inside the worker's blast radius. It holds no grants and no credentials, has no Docker access, is never shared across runs, and never connects to production databases (R5). Anything stored in the service container or its volume is readable by the worker. A non-superuser role with init SQL would reduce this. It is not built.

### Guarantee matrix (as in the spec; `spec.md:121-135`)

| Property | `host` (trusted) | `container`, network `none` | `container`, `run-local` | `container`, `unrestricted` |
|---|---|---|---|---|
| explicit environment, no inherited host credentials (I1, I2 delivery) | environment variables only — the worker can read every file and socket the operator's uid can | yes, in the autonomous profile | yes, in the autonomous profile | environment only; ambient network credentials (metadata services, host services) are NOT excluded |
| filesystem isolation from host HOME, original git metadata, WF-007 store, other runs (I3) | **no** | yes | yes | yes |
| process isolation from other runs (I3) | **no** (same-user processes can inspect each other) | yes | yes | yes |
| no access to other runs' services (I3) | **no** | yes | yes (own pod namespace only) | **not guaranteed** — anything reachable on the network, incl. daemon/host endpoints, is reachable |
| no outbound network / no exfiltration path | **no** | yes | no external route; run-owned services only | **no** — external services reachable, exfiltration possible |
| resource limits (CPU, memory, PIDs) | no | yes | yes | yes |
| verified termination on cancel (I6) | process group; escapees detected and reported, not guaranteed | yes (container) | yes | yes |

Container columns hold only in the autonomous isolated profile (`spec.md:133-135`). `allowlist` is refused. The `host` column is "no" for filesystem and process isolation in every case. The matrix is encoded as data in `policy.py` and printed by `doctor`, and each "yes" is asserted by behaviour in tests, not by configuration.

**Limits that are not guarantees, under every row:** the trusted computing base is the control plane, the credential resolver, the trusted operator, the host administrator, the kernel and the Docker daemon with its trusted endpoint (`spec.md:69-72`). A worker can read and disclose any credential it was granted (I2, AC-3.8). Repository contents and dependencies may contain secrets (I1). A worker may escape through a kernel or runtime vulnerability (`spec.md:83-86`). Any untrusted process running under the control plane's uid, including every `host` run, is inside the attack surface: it can use a Docker socket under the operator's home, the SSH agent socket, and on Linux the `docker` group, which is root-equivalent (F1, `design-review.md` F1). The autonomous profile exists to prevent that, not to accept it.

## Failure shape

**What class of mistake does this prevent, stated so it is recognisable somewhere we have not been yet:** a control or a check reports that something is *pinned* — to an endpoint, an identity, an object, an absence or a requested mechanism — when the thing it actually touched was a different one, or the observation that established the claim could not have shown otherwise. The record then reads as verified. Four forms share it. The endpoint used is not the endpoint that was named: an explicit flag names one daemon while a default, an ambient variable or a configuration file quietly picks another. An identifier that survives a change is read as continuity: an identifier that persists across a restart says nothing about the state of what ran on it. Absence is read as evidence of absence: an empty listing, a "not found", an empty process or port table, or a probe that failed because its target was never reachable from the observer, is taken as "gone", "closed" or "isolated". An object that already exists is taken as one's own: a create that returns a pre-existing object, or a name that another party can predict, is treated as a fresh resource. A fifth form is the request-versus-effect gap that the spec's guarantee matrix guards against: a policy or flag named in the record while the mechanism that would make it true was not reached, or was replaced by a weaker one.

The symmetric cases are where this recurs:

- **Positive and negative observations.** A "verified gone" and a "not found" need the same identity evidence as the positive case. A probe that can only fail proves nothing without a positive control in the same network, which is why E4 and E10 ran controls.
- **Inbound and outbound reachability.** A published port (inbound) and a route to the host or internet (outbound) are both reachability. "No `PortBindings`" and "no route" are claims that must be tested by connection from the inside, not read from configuration.
- **Create and delete.** Creation records identity; deletion must match identity. A name or label that a foreign object may also carry is not identity.
- **Start and restart.** A restart preserves identifiers, so a changed daemon ID is not the only signal of change. A restart policy, or a restarted sandbox, gives a new namespace under an old name.
- **Read and write of configuration.** The client reads endpoints from places the caller did not intend: contexts, a config directory, the environment. The same configuration can be read in either direction, so a refused key must be refused on read as well as on write.
- **Stored and reloaded identity.** An image's tag, config digest, manifest digest and `Id` mean different things in different image stores. A comparison must use the identity the store actually reports for that store.

Recognise it wherever: a trust or identity check is run against a name rather than the endpoint actually used; a "gone", "isolated" or "unreachable" conclusion is drawn from an empty or failed observation without a positive control; a restart or reconnect is treated as the same state; a create succeeds and its returned object is not checked against what was requested; or a stated policy is recorded without the effect being observed.

Test any proposal against this shape by asking: if the observation came back empty, or the identifier survived unchanged, does the code conclude without a check that could have failed?

## Options considered

### Option A — Two backends, container guarantees gated by deployment profile, fixed profile, pod namespace for `run-local`, failing closed (chosen)

See Decision.

**Pros:**
- A caller cannot mistake host execution for isolation: `host` declares nothing and must be asked for by name (AC-1.1, AC-1.3).
- The profile is fixed and asserted from `docker inspect` after create and before start (AC-5.6).
- Every refusal is distinct and happens before any side effect (AC-10.5).
- The `run-local` pod was verified on both Docker Desktop and Linux `dockerd` (E10), and on Lima rootless and rootful (B2).

**Cons:**
- Isolated work requires a working local daemon, which on macOS in the reference runtime is a VM owned by a dedicated identity that must be provisioned by an administrator (B6, UNVERIFIED).
- A fixed profile does not fit every workload. A new need is a reviewed library change, not a flag.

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

**Rejected** (D6, `spec.md:492`; AC-7.3, AC-10.9). Ownership is the recorded id, nonce, run, attempt and daemon ID.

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

## Consequences

**Positive:**
- A host fallback or a weaker policy cannot happen silently. Each is a named refusal before any side effect (AC-1.2, AC-4.6, AC-10.5).
- Isolation claims are measured. The profile is asserted from `docker inspect`, limits from cgroup files, and network policy by connection attempts (AC-5.6, AC-10.6).
- Daemon objects are cleaned up completely and safely across repositories, because ownership is the recorded id, nonce, run, attempt and daemon ID (AC-10.4, AC-10.8, AC-10.9).
- Termination uncertainty blocks release instead of being reported as success (I6, I8).
- Once the runtime is provisioned as a boot-time service, Docker no longer depends on a logged-in GUI session (AC-12.5 revised, `plan.md:504`; boot behaviour UNVERIFIED).

**Negative / trade-offs:**
- Each daemon object has two WF-007 writes around it (intent and confirmation, plus the held-resource check), which adds latency and store load.
- Unattended isolated execution needs a provisioned service identity and a Lima VM or rootless daemon. Provisioning needs an administrator once (`sudo limactl autostart enable --condition=boot`).
- On macOS with FileVault on, an unplanned reboot stops at pre-boot authentication. WellForge availability is then bounded by OS availability, and that is documented, not bypassed (R1; B1, `feasibility.md:901`).
- A fixed profile means new workloads need a reviewed library change.
- Pod members share fate: a service is reachable by the worker and by every other member.
- Host verification is partial by nature. The host backend reports the unverified remainder, and it is not used for isolated work.

**Risks:**
- **Same-uid compromise.** Any untrusted process under the uid that owns the VM or the daemon can use the socket, and on rootless or rootful daemons can reach the operator's files (F1; B2, B3). Mitigation: the autonomous profile, with a dedicated service identity that owns the runtime; concurrent host and container runs under one identity are refused. The dedicated identity is **UNVERIFIED** until provisioned (B6).
- **Linux parity is partly proven.** E9 and E10 ran on a nested Linux `dockerd` on the Desktop VM kernel. E11-A1 and A3 also ran on Lima (Ubuntu 26.04, kernel 7.0). Native Linux CI runners are not yet exercised. Kernel-specific behaviour (AppArmor, cgroup kill) is proven only by the Linux CI job (AC-10.13; `feasibility.md:314-315`).
- **Boot and login behaviour is unverified.** Boot-before-login, a LaunchDaemon running Virtualization.framework for a hidden user, and survival across logout are UNVERIFIED (B1, B6, `feasibility.md:899`). Until they are verified, unattended macOS operation is documented as best-effort with a logged-in user.
- **Image-store differences.** A comparison of `Id` with a manifest digest passes on one store and fails on another. Mitigation: the check above, which uses `RepoDigests` membership and the recorded `Id`.
- **Daemon restart with unchanged identity.** A restart keeps the daemon ID. Mitigation: restart detection from container state and an optional sentinel object, and a `failed` or `held` run (R3).
- **Disk exhaustion by a worker.** Volumes and the daemon's storage have no hard quota on these platforms. Mitigation: hard limits where they exist, and monitoring with cancellation; never claimed as prevention (R7).
- **`unrestricted` is exfiltration-capable by design.** Documented, authorized and recorded (AC-4.5); not a protection.
- **Services are inside the worker's blast radius.** A database service under `trust` is controlled by the worker (E11-A3). Mitigation: services hold no secrets and no grants, are never shared, and never touch production data.
- **Probe results read as isolation.** A clean probe on `unrestricted` says nothing about isolation. Mitigation: probes are recorded as diagnostics only (AC-4.5 revised).
- **Open point on the F2 refusal.** Whether a reachable Docker API port or metadata address refuses `unrestricted` is not restated in the revised AC-4.5. Mitigation: confirmed by the maintainer before the plan is approved (see History).
- **Dependency on an uncommitted ADR.** I10 depends on `docs/adr/20261207-external-operation-fencing.md`, which exists only as an uncommitted draft. Mitigation: commit it with this ADR, and review the two together.

---

## History

- **2026-12-07, plan revision 1 (first ADR).** `run-local` was an `--internal` Docker network. Each container ran as the workspace owner's uid, and the workspace was a host bind mount. Image identity was the recorded `Id`, with registry digests compared for pulled images only. Linux parity was listed as unverified because E9 was missing from the evidence. Superseded by the entries below.
- **2026-12-07, E9 (Linux dockerd parity, `feasibility.md:293-478`).** A worker on an `--internal` network reached daemon-host listeners through the gateway IP (E9-4). Image `Id` differs from `RepoDigests` on overlay2 (E9-D). Anonymous volumes leak without `rm -v` (E9-V). Bind-mount ownership is numeric and `-v` creates root-owned sources (E9-B). `run-local` changed to the pod namespace; `--internal` rejected; mounts restricted to `--mount`; `PortBindings` asserted empty.
- **2026-12-07, E10 (pod network namespace, `feasibility.md:480-636`).** The pod passed on Docker Desktop and Linux `dockerd`: members reach each other on loopback only, with no gateway, no daemon endpoint, no internet and no other pod. Joiners keep the profile. A stopped sandbox must not be restarted. Adopted as `run-local`.
- **2026-12-07, E11 part A (`feasibility.md:638-854`).** Workspace as a run-owned volume (A1, see the workspace ADR). The handoff helper must not let git read worker configuration (A2). A PostgreSQL service runs non-root with no capabilities; the worker is a superuser under `trust` (A3). Daemon-scoped volumes are idempotent on name and ignore labels, so a post-create check is required (A4). Hard disk limits are tmpfs, memory-charged volumes, and logs; volumes and the writable layer are monitored only (A5). Docker Desktop works only with a logged-in session (A6).
- **2026-12-07, E11 part B (`feasibility.md:855-1014`).** Lima rootless and rootful pass the same checks. The default Lima template mounts the macOS home, so `--mount-none` is required (B2). A rootless VM forwards published ports to macOS loopback, so `PortBindings` is asserted empty (B2). Rootful `--internal` networks reach VM listeners (B2). Restarts are detected from container state, since the daemon ID survives them (B4). ARM64 images run natively; amd64-only images fail closed (B5). A dedicated service uid, boot-before-login and FileVault are analysis only (B1, B6). Architecture (1) is the reference (B3).
- **2026-12-07, design review (`design-review.md` F1–F18).** Container guarantees apply only in the autonomous profile; trusted-development runs are labelled (F1). `unrestricted` is probed, with an open point on refusal (F2). The lease is re-checked before each start and held-resource semantics apply (F3, F4). The daemon ID and endpoint are bound to every resource (F5). Logs are not stored (F11). Images are identified by recorded `Id` with build provenance, and "trust on recorded build" is stated as such (F12). Services are restricted to a catalogue (F10).
- **2026-12-07, maintainer decisions after the design review (`spec.md:88-119`, `spec.md:114-119`, `spec.md:460-472`).** Deployment profiles and platforms adopted. `unrestricted` is a reduced-guarantee profile and not an approved production profile for untrusted autonomous cloud-connected workers. Controlled egress is a WF-009 prerequisite. Probes are diagnostics only. AC-4.5 was revised accordingly.
- **2026-12-07, plan revision 2 (`plan.md:318-515`, R1–R8 and revised acceptance criteria).** Adopted R1 (profiles and reference runtime; see `docs/adr/20261207-reference-deployment.md`, an uncommitted draft), R2 (fencing; `docs/adr/20261207-external-operation-fencing.md`, an uncommitted draft), R3 (daemon identity and restarts), R4 (volume workspace, see workspace ADR), R5 (services), R7 (disk) and R8 (`--mount` only, `--pull never`, `PortBindings` assertion, `--mount-none`). Superseded plan P11's intent-then-confirm wording with held-resource semantics (R2, F4), and P9's image-identity wording with recorded `Id` plus build provenance (AC-5.3 revised).
- **Citation corrections in this revision.** The decisions table is at `spec.md:483-494`; the earlier citations `430-439` and `436` pointed at unrelated text. The earlier statement that E9 was absent from the evidence is withdrawn.
- **Open for the maintainer.** (1) Whether a reachable Docker API port or metadata address refuses `unrestricted` (F2 versus the revised AC-4.5). (2) Whether `unrestricted` may ever be used for an autonomous worker before controlled egress exists: this ADR says no, per `spec.md:114-119`. (3) The reference-deployment and fencing ADRs are uncommitted drafts; their wording is not reviewed here and must agree with this ADR before approval.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
