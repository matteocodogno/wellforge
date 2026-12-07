# 20261207 — Two Explicit Backends; Isolated Requests Fail Closed; Docker Objects Owned by Recorded Id

**Date:** 2026-12-07  
**Status:** Proposed (WF-008 spec approved 2026-12-07; plan in review)  
**Deciders:** WellForge maintainers (WF-008 owner; the maintainer approved the spec on 2026-12-07, decisions D1–D8 at `specs/20261207-workspace-isolation/spec.md:430-439`)  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/` and `wellforge-plugin/scripts/forge-worker.py`, not yet built; `adapters/worker-image/`, not yet built)

---

## Context

Unattended workers run model-generated actions, yet today a worker inherits the operator's environment, `HOME`, network and the Docker daemon; WF-007 fences only store operations (`specs/20261207-workspace-isolation/spec.md:15-34`, `spec.md:57-86`). The spec requires two backends: a trusted `host` backend that is never presented as a security boundary, and a Docker `container` backend as the first isolated one, with a measured minimum profile and no host fallback (`spec.md:432`, `spec.md:436`). The feasibility experiments E1–E8 ran only on Docker Desktop 4.49.0 / engine 28.5.1 on linux/arm64 (`specs/20261207-workspace-isolation/feasibility.md:9-24`); the plan cites a Linux classic-dockerd parity run, E9, that is not in the feasibility file (see Consequences).

## Decision

We will ship exactly two execution backends. `host` is a trusted backend that requires an explicit `trusted_host=True`, claims no isolation property, and runs only `unrestricted` network policy with explicit authorization. `container` (Docker) is the only isolated backend: it applies a fixed, library-defined security profile, a per-run network policy that is enforced or refused, and run-owned daemon objects identified by the id Docker returned. An isolated request that cannot be fully satisfied fails closed with a distinct error before any resource is created, and never falls back to `host`.

### Backends

- **`host`** (`spec.md:159-161`, AC-1.3): requires `trusted_host=True`; labels every record as trusted-host; applies the explicit environment construction (AC-3.1) but declares no enforced isolation property (AC-1.1). It acquires only run-scoped resources (workspace, temp dir, socket dir); it does not manage databases or ports (`plan.md:26`, P11).
- **`container`**: the only isolated backend. Docker missing, unreachable, not a trusted local context, an unverified image, an unsupported policy or a missing capability each fail with a distinct error (`backend_unavailable`, `docker_untrusted_context`, `image_unverified`, `network_policy_unsupported`, `unrestricted_not_authorized`; `plan.md:151-156`), and nothing is launched (AC-1.2, `spec.md:157-158`; AC-12.5, `spec.md:412-414`).
- **Negotiation first.** Capability negotiation refuses anything the selected backend cannot enforce before any side effect (I5, `spec.md:129-130`; `plan.md:69-70`).

### Container security profile (fixed; never caller-tunable)

Every worker container is created with this profile and no other Docker option (AC-5.1, AC-5.5; `plan.md:22`, P7):

- `--user <uid>:<gid>`, non-zero, set by the runner to the owner of the run-owned workspace (on Linux the invoking user; the image's `worker` user is only the default). The image check `uid ≠ 0` applies (`plan.md:24`).
- `--cap-drop ALL`, no `--cap-add`. The "documented minimum" that AC-5.1 allows is the empty set; the verified result is `CapEff` 0 (`feasibility.md:172`).
- `--security-opt no-new-privileges`; no `--privileged`; no `--device`.
- Private PID and IPC namespaces; no host network namespace. Network is set only by the network policy below.
- `--read-only` root filesystem; `--tmpfs /tmp` and a run-owned `HOME` as `tmpfs` at mode `0700` owned by the worker uid, size-capped, `noexec,nosuid` (`feasibility.md:169`).
- `--pids-limit`, `--memory` with `--memory-swap` equal to it, `--cpus` (`feasibility.md:169`, `feasibility.md:126`).
- Bind mounts: only the private checkout (`workspace/`), read-write. No Docker socket, no host `HOME`, no original git common directory, no WF-007 store (AC-5.2, `spec.md:258-259`; `plan.md:107-113`).
- `--init` as PID 1, so the bootstrap can exec the child without owning reaping (`feasibility.md:121`).
- No TTY. Grant values go to the bootstrap over stdin only (P4).
- Labels are for discovery only and never grant ownership (D6).
- Containers are removed with `rm -fv` by recorded id, so anonymous volumes from the image are removed too (`feasibility.md:68`).
- After create and before start, the runner asserts the exact `docker inspect` fields (user, privileged, capability sets, security options, PID/IPC mode, the single workspace bind, no devices, empty `PortBindings`, read-only root, memory and CPU limits, network mode) and fails closed on any extra bind, device, capability or port (`feasibility.md:180`, AC-5.6, `spec.md:271-272`).

### Network policies (per run, recorded; enforced or refused)

| Policy | Container backend | Host backend |
|---|---|---|
| `none` | `--network none`; verified by outbound and cross-run connection attempts (AC-4.2, AC-10.6) | refused (`network_policy_unsupported`) |
| `run-local` | run-owned network created with `--internal` (no external route, no published ports); joined only by the run's worker and its declared service containers; no host ports; empty `PortBindings` asserted; a negotiation probe refuses the policy if the internal network does not behave as required (`plan.md:204`) | refused |
| `unrestricted` | run-owned, non-internal bridge network created by the run, **never the default bridge**; requires `unrestricted_authorized=True` from the caller; recorded as authorized | only with explicit authorization |
| `allowlist` | refused (`network_policy_unsupported`); follow-up (AC-4.4, `spec.md:240`) | refused |

`run-local` is adopted only if the negotiation probe and the Linux CI job both pass. If either fails it is refused, never replaced by `unrestricted` (AC-4.3, `spec.md:235-239`). Its limits are in the table below.

### Daemon trust

- Only the default local context is used: the Docker Desktop socket on macOS, `/var/run/docker.sock` on Linux (`plan.md:23`, P8).
- `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CERT_PATH`, `DOCKER_TLS_VERIFY`, `DOCKER_CONFIG`, and any non-default context in the caller's environment are refused (`docker_untrusted_context`; AC-5.4, `spec.md:267-268`).
- The `docker` CLI is started with a constructed environment and `--config <run-owned empty directory>`, so no `~/.docker/config.json`, credential helper or registry auth is read.
- Docker commands are built as argument lists, never shell strings (`feasibility.md:26-27`).
- Every daemon probe runs under a timeout with `stdin=/dev/null`. A hang or a permission error is an explicit failure; `sudo` is never used and no prompt is shown (`feasibility.md:256`).

### Image

- A WellForge reference worker image built from a digest-pinned base (`python:3.13-slim@sha256:…`), adding git, a non-root `worker` user and `/opt/wellforge/bootstrap`, built from `adapters/worker-image/Dockerfile` locally or in CI. No registry publication in WF-008 (P9, `plan.md:24`).
- Identity is the image ID recorded at build. It is verified before every run: the reference must still resolve to the recorded ID, and the container's `.Image` must equal it (`feasibility.md:182`). Equality of `Id` with a manifest digest is **not** assumed; registry digests (`RepoDigests`, per platform for indexes) are compared only for images pulled from a registry.
- The image's configured environment is compared with its declared environment; extra variables are refused (`feasibility.md:124`).
- The image carries no credentials or credential configuration (verified by test, AC-5.3, `spec.md:260-266`).
- **Project-image contract** (documented, not built): digest-pinned base, declared tools, non-root user, no embedded credentials, and a runner compatibility check before use (`/opt/wellforge/bootstrap` present, uid ≠ 0, no credential files in known locations) (AC-5.7, `spec.md:264-266`).

### Resource scopes and ownership

| Resource | Scope | Identity | Acquisition = reservation | Released when |
|---|---|---|---|---|
| worker container, service containers | daemon | id returned by `create`; name `wf-<kind>-<run8>-<nonce16>`, labels carry run, attempt and nonce | `create` succeeds (the name is daemon-unique) | `rm -fv` by recorded id, after verified termination |
| run-local / unrestricted network | daemon | id returned by `network create`; same name and nonce scheme | `network create` succeeds | removed by recorded id after the containers attached to it are gone |
| host process group | host | pgid plus run marker | spawn | verified termination |
| run dirs (workspace, tmp, home, sock, handoff) | run | path under the runs root | `mkdir` with owner and symlink checks | cleanup after handoff |
| host ports | host | — | **never acquired**; no published ports | — |

- **Nonce:** 64 random bits per object, so two repositories on one daemon cannot collide (`plan.md:132-133`). Names are not reused.
- **Ownership sequence** (AC-2.6, `spec.md:183-185`): (1) `record_effect_intent` in WF-007 with kind, scope, intended name and nonce, **before** the create; (2) native create; (3) `confirm_effect` with the returned id. Acquisition is the reservation, never a preflight check (AC-2.2).
- **Cleanup** acts only on a recorded id whose labels still carry the recorded nonce and the run and attempt. A name or a label alone never authorizes deletion (D6, AC-7.3, `spec.md:311-313`). Look-alike or foreign objects are left untouched and reported (AC-10.9).
- **Deterministic names** derived from the run id (suggested in E4, `feasibility.md:164`) are rejected here: a name then becomes the ownership key.
- Expired leases reconcile before reassignment (AC-2.7, `spec.md:186-187`).

### Cancellation and termination

- **Container:** every container is created, inspected, then started; the `docker` client process is never the lifecycle owner, and cancellation is by container id. Killing the client does not stop the container (`plan.md:99`; `feasibility.md:195`).
- **Staged protocol, each step a WF-007 fact** (AC-7.1, `spec.md:305-308`; `plan.md:94-98`): `cancel_requested` → `termination_signalled` (`docker kill <id>`) → `termination_verified` (`docker inspect` shows not running, or the object is gone) → effects reconciled (WF-007 recover semantics) → cleanup.
- **Host:** own session and process group; `SIGTERM` to the group, a grace period, then `SIGKILL`. Termination is verified by an empty group and no process carrying the run marker in its environment, scanned where the platform allows it. Escapees that called `setsid` are detected and reported (AC-7.2). Verification on the host is only as complete as what is observable; a process that scrubs its environment is not seen (`feasibility.md:204`).
- **Unverified termination** (I6, I8; AC-7.1, AC-10.7): the attempt is left unresolved, its resources are not released, and the run is reported `needs_human` with the evidence (`plan.md:100-103`).

### Guarantees and limits

| Property | `host` (trusted) | `container`, `none` | `container`, `run-local` | `container`, `unrestricted` |
|---|---|---|---|---|
| Explicit environment, no inherited host credentials (I1, I2) | yes (environment construction only) | yes | yes | yes |
| Filesystem isolation from host HOME, original git metadata, WF-007 store, other runs (I3) | **no** | yes | yes | yes |
| Process isolation from other runs (I3) | **no**: same-user processes can inspect each other | yes | yes | yes |
| Access to other runs' services (I3, I4) | **no** | yes (no network) | yes (own network only) | only services not exposed outside their own run network |
| Outbound network / exfiltration path | **no** | **none** | **no external route**; run-owned services only | **no**: external services reachable, exfiltration possible |
| Resource limits (CPU, memory, PIDs) | no | yes | yes | yes |
| Termination verified on cancel (I6) | observable processes only; escapees reported and block release | yes (container inspected) | yes | yes |
| Daemon objects owned by recorded id (I4, I7) | n/a (run dirs only) | yes | yes | yes |
| Image identity verified before run (AC-5.3) | n/a | yes | yes | yes |
| Credentials | granted only (I1), same-user processes can read the environment | granted only; the granted value is readable by the worker's uid | same | same |

**Limits that are not guarantees, under every row:** trusted host and Docker administrators and the kernel are in the trusted base (`spec.md:69-72`); a worker can read and disclose any credential it was granted, through output, artifacts or network (I2, AC-3.8); repository contents and dependencies may contain secrets (I1); a worker may escape through a kernel or runtime vulnerability (`spec.md:83-86`).

### Docker Desktop vs Linux

- Every measured result here is Docker Desktop (a Linux VM, `feasibility.md:14-24`). Desktop's `fakeowner` mapping hides bind-mount uid mismatches; on Linux the workspace owner must equal the container uid (`feasibility.md:71`; `plan.md:202`).
- The image stores differ: the containerd store reports `Id` equal to the manifest digest; overlay2 reports the config digest (`feasibility.md:182`). The check is written for both, not for one.
- `host.docker.internal` is a Desktop name. On Linux, host reachability needs an explicit host-gateway, and "unreachable" must be asserted by a test on the Linux runner, not inferred from a Mac (`feasibility.md:163`).
- Rootless and user-namespace-remapped daemons change ownership and are untested (`feasibility.md:71`, `feasibility.md:255`).
- Docker Desktop is a per-user GUI app. With no user logged in, the daemon or its socket may be absent; the container backend must then fail explicitly within a timeout, never wait (`feasibility.md:249`). Unattended use on macOS is best-effort, with a logged-in user and Docker Desktop running; the Linux daemon as a system service is the unattended target (AC-12.5).
- Linux parity is **unproven** (see Consequences). The Linux CI job is mandatory (AC-10.13, `spec.md:372-375`; `plan.md:174-176`).

---

## Failure shape

**What class of mistake does this prevent, stated so it is recognisable somewhere we have not been yet:** a guarantee is recorded, reported or relied on in the terms of what was *requested, named or signalled*, while the mechanism that would make it true was never reached, or was replaced by a weaker one. The record reads as success. Three forms share it: a requested boundary quietly served by a weaker one (the isolated option is unavailable, so the weaker one runs); an object identified by a name or label that another party can also hold (the deletion matches the name and destroys something that was not created here); and a stop that was signalled to the wrong thing (the process that started the work is killed and the work is reported gone). In each the caller is told the wanted outcome, and nothing in the output shows the gap.

The symmetric cases are where it recurs:

- **Request versus fallback, in both directions.** A stronger backend replaced by a weaker one, and a stronger policy replaced by a weaker one when the stronger cannot be created (a missing isolation network becoming an ordinary network). The inbound form is the same downgrade: a published port that makes a service reachable from outside is a policy the record may not show.
- **Create versus delete.** Creation records an identity; deletion must match that identity, not the name or the label that a foreign object may also carry. Recognise it in any cleanup, garbage collection, "remove stale" or prune path, and in any read that finds an object by name and then acts on it.
- **Intent versus confirmation.** Recording that a resource is about to exist is not evidence that it exists, and a crash between the two leaves an intent that names something unknown. Recognise it wherever an intent is written before an external effect.
- **Signal versus verification.** A kill, a stop or a group signal says that a signal was sent, not that the work is gone. The verification read must be against the thing that was signalled, not against the handle that started it.
- **Grant versus delivery.** A credential recorded as granted is not a credential delivered, and a delivered credential is not a credential that is absent from the places it must not reach. The same mismatch appears in the other direction when a control plane trusts a worker's description of its own output (artifacts, reports, commit claims) instead of checking it.
- **Declared identity versus content.** A tag, a name or a label says what an object is meant to be; the content identity says what runs. Recognise it wherever an image, a ref or a file is checked by its name and then used.

Test any proposal against this shape by asking: when the stronger mechanism is unavailable, unverifiable or unrecognised, does the code stop with a named error and write nothing, or does it continue and write a record that describes the wanted outcome?

---

## Options considered

### Option A — Two explicit backends, a fixed container profile, failing closed (chosen)

See Decision.

**Pros:**
- The caller cannot mistake host execution for isolation: `host` declares nothing and must be asked for by name (AC-1.1, AC-1.3).
- A profile that the caller cannot change can be asserted after creation and before start (AC-5.6).
- Every refusal is distinct and happens before any side effect (AC-10.5).

**Cons:**
- Isolated work requires a working local Docker daemon, and on macOS a logged-in user (see Docker Desktop vs Linux).
- A fixed profile does not fit every workload; a new need is a library change reviewed as such, not a flag.

### Option B — Fall back to `host` when the container backend is unavailable (rejected)

**Pros:** work continues when Docker is down; no unattended failures.

**Cons:** a worker that was meant to be isolated runs with the operator's environment and filesystem reach. The record would show the request, not the outcome.

**Rejected** because host execution is not a security boundary (D1, `spec.md:432`; AC-1.2, `spec.md:157-158`; AC-12.5, `spec.md:412-414`).

### Option C — Caller-supplied Docker flags or a tunable profile (rejected)

**Pros:** a workload can be given what it needs without a library change.

**Cons:** each flag is a possible downgrade, and the verified profile (E5) can no longer be stated as one fixed set. Flags can also come from worker or task content.

**Rejected** (AC-5.5, `spec.md:269-270`; P7, `plan.md:22`).

### Option D — The default bridge for `unrestricted` (rejected)

**Pros:** no network creation step.

**Cons:** every container on the default bridge shares one network; the feasibility positive control showed a container's service on the default bridge reachable from another container there (`feasibility.md:156`). A run's `unrestricted` network would then include other runs' containers.

**Rejected** (P6, `plan.md:21`); `unrestricted` uses a run-owned network.

### Option E — Label-based cleanup (rejected)

**Pros:** one query finds everything a run made; no per-object bookkeeping.

**Cons:** labels and names are writable by anyone who can create containers on the daemon. A look-alike or foreign object is deleted as if it were owned.

**Rejected** (D6, `spec.md:437`; AC-7.3, AC-10.9). Ownership is the recorded id plus nonce.

### Option F — Remote daemons or non-default contexts (rejected)

**Pros:** a shared build or CI daemon can be used without local setup.

**Cons:** a remote daemon is outside the trusted base (`spec.md:69-72`), and a unix socket path does not prove the daemon is local (`feasibility.md:191`).

**Rejected** (AC-5.4, `spec.md:267-268`; P8, `plan.md:23`). A future trusted remote daemon would be a new decision.

### Option G — gVisor or a custom container runtime (out of scope)

**Pros:** a stronger kernel boundary than a shared kernel.

**Cons:** a new runtime to install, verify and operate; not in WF-008.

**Out of scope** (`spec.md:445`). It is not ruled out for a later decision.

### Option H — Refuse `run-local` in WF-008 (not chosen; the fallback outcome)

**Pros:** no internal-network behaviour to prove on Linux before release.

**Cons:** no same-run service access; each project database needs another route.

**Not chosen now** because E4 showed the internal network behaves as required on Docker Desktop (`feasibility.md:146-156`). It becomes the outcome if the negotiation probe or the Linux CI job fails (AC-4.3).

### Option I — Network allowlist now (refused in WF-008)

**Pros:** cloud-connected harnesses could run with restricted egress.

**Cons:** needs an egress proxy and its own verification. Not part of this decision.

**Refused** (AC-4.4, `spec.md:240`). A follow-up design would be `--internal` plus a filtering sidecar, not tested (`feasibility.md:165`).

---

## Consequences

**Positive:**
- A host fallback or a weaker policy cannot happen silently: each one is a named refusal before any side effect (AC-1.2, AC-4.6, AC-10.5).
- Isolation claims are measured, not flag-level: the profile is asserted from `docker inspect` and network behaviour is tested by connection attempts (AC-5.6, AC-10.6).
- Daemon objects can be cleaned up completely and safely across repositories, because ownership is the recorded id and nonce (AC-10.4, AC-10.8, AC-10.9).
- Termination uncertainty blocks release instead of being reported as success (I6, I8).

**Negative / trade-offs:**
- Two sequences of WF-007 writes (intent, confirm) surround every daemon object, adding latency and store load per resource.
- Docker must run as a service for unattended use, and on macOS a logged-in user with Docker Desktop is required (AC-12.5).
- A fixed profile means new workloads need a reviewed library change.
- Host verification is partial by nature; the host backend will always report an unverified remainder when processes scrub their environment.

**Risks:**
- **Linux parity is unproven.** The plan cites E9 (Linux classic dockerd) as appended, but `specs/20261207-workspace-isolation/feasibility.md` contains no E9 section (grep confirms it: E9 appears only in `plan.md`). Ownership, `RepoDigests` versus `Id`, host-gateway reachability, `run-local` DNS and bind-mount uid behaviour are therefore unverified on Linux. Mitigation: a mandatory Linux CI job with provenance (AC-10.13), and `run-local` refused if its probe fails. Until that job passes, every Linux statement in this ADR is a hypothesis.
- **Unconfirmed intent after a crash.** If the process dies between create and confirm, the intent holds an intended name and nonce but no id. The plan does not decide how such an intent is resolved. This ADR does not allow deletion by name in that case: the object is reported as `cleanup_incomplete`. Whether an object found by its intended name may be adopted (matching run, attempt and nonce labels) is a decision for the plan's crash-injection tests (AC-7.5, AC-10.8) and must be recorded in a follow-up.
- **Docker group membership on Linux is root-equivalent.** Anyone who can reach the socket can run containers as root on the host. This is accepted under the trusted base (`spec.md:69-72`) and is not mitigated by this ADR; the runner must not be run by a user who should not have that power.
- **Granted credentials are readable by the worker's uid** (`feasibility.md:120`). Inherent to environment delivery; limited by the grant policy (WF-008 credential ADR), not by this profile.
- **`unrestricted` is exfiltration-capable by design.** Documented, authorized and recorded (AC-4.5); not a protection.
- **`run-local` shares a network among the run's own containers.** Any member, including a service, is reachable by the worker. Mitigation: only declared service containers join, and the network is run-owned.
- **Host termination is partial.** A scrubbed, double-forked host process can evade verification on macOS. Mitigation: the host backend reports the unverified remainder and blocks release; it is not used for isolated work.
- **Image-store differences.** A check that compares `Id` with a manifest digest passes on one store and fails on another. Mitigation: compare the recorded ID and `RepoDigests` membership, as written above.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*

## Amended 2026-12-07 (before plan approval) — `run-local` uses a pod network namespace

Feasibility E9 (classic Linux dockerd via docker:dind) showed that a worker on an `--internal`
network reaches daemon-host services bound to `0.0.0.0` through the network's gateway IP
(including the dind API), which Docker Desktop hid. `--internal` networks are therefore not
used. `run-local` is a pod network namespace: a run-owned sandbox container with
`--network none` (E5 profile, `--init`, `--pids-limit 16`), joined by the run's service
containers and the worker with `--network container:<recorded sandbox id>`; members talk over
`127.0.0.1`; there is no gateway, no route and no published port (the daemon refuses
`-p/-P/--expose/--dns/--add-host` on joiners). E10 proved on both Docker Desktop and the Linux
dockerd that the host, every gateway, the daemon API, the internet and other pods are
unreachable, and that joiners keep the E5 profile. Caveats: all members of a pod reach each
other's ports (services are run-owned); a sandbox that stops leaves members on the old
loopback-only namespace — the backend treats it as a failed run (cancel + cleanup) and never
restarts it; teardown removes every member by recorded id. Image identity check updated per
E9: pinned digest must appear in `RepoDigests`, the resolved `Id` is recorded, and every
container's `.Image` must equal it; mounts use `--mount` only; anonymous volumes recorded from
`.Mounts` and removed with `rm -fv`; images declaring `VOLUME` are refused; `PortBindings` must
be empty. dind runs on the Docker Desktop VM kernel: kernel-specific behaviour (AppArmor,
cgroup kill) is proven only by the Linux CI job.
