# 20261207 — Two Backends and Deployment Profiles; Isolated Requests Fail Closed; Daemon Objects Are Owned by Recorded Identity

**Date:** 2026-12-07  
**Status:** Accepted (implemented 2026-12-09 for WF-008, T1-T13a; T14 real-Docker CI green, run 48285329759)  
**Deciders:** WellForge maintainers (WF-008 owner). Binding decisions M1–M9 are restated in the normative plan's header and in `plan.md §1`–`§2`.  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/`: `policy.py`, `dockerapi.py`, `node.py`, `runtime.py`, `closure.py`, `backends/container.py`, `backends/host.py`; `wellforge-plugin/scripts/forge-worker.py`; `adapters/worker-image/`; not yet built)

**Normative source.** `specs/20261207-workspace-isolation/plan.md` is the consolidated, normative plan. It supersedes `plan-history.md`. Every section reference in this ADR (`plan.md §n`) points there, and line numbers are not cited. Earlier decisions are summarised in *History* only.

---

## Context

A worker today inherits the operator's environment, `HOME`, network and Docker daemon, and WF-007 fences only store operations (`plan.md §2`). The spec requires a trusted `host` backend that claims no isolation and an isolated `container` backend, with no fallback between them (`plan.md §1`, `plan.md §3`). Container guarantees hold only on an **autonomous** node, where no untrusted process runs under the control-plane identity (`plan.md §2`, trusted computing base). The reference runtime is a Docker-compatible daemon in a Lima VM on macOS, or rootless `dockerd` on Linux, owned by a dedicated identity (`plan.md §4`). Provisioning that identity is WF-008B, not WF-008.

## Decision

We will ship exactly two execution backends: `host`, trusted-development only, which requires `trusted_host=True` and claims no isolation; and `container`, the only isolated backend. The `container` backend talks to the daemon through a standard-library Docker Engine API client over an explicit, closure-checked Unix socket, with no Docker CLI, plugins, contexts, `DOCKER_*` variables or configuration files (`plan.md §5`, `plan.md §6`). An isolated request that cannot be fully satisfied fails with a distinct error before any side effect, and never falls back to `host` (`plan.md §3`; AC 1.2).

### Backends and guarantee matrix (`plan.md §1`, `plan.md §3`)

Profile is a **node property**, read from the `profile` field of the protected node configuration (`node.json`, `plan.md §8.9`), never a request parameter (M7). The profile is recorded in `attempt_bindings` and in each `credential_exposures` row (`plan.md §7.1`). Cells are **E** (enforced and tested by behaviour), **N** (not enforced, stated, never claimed) or **U** (unavailable, refused before any side effect, nothing launched).

| Backend × policy | Trusted-development node | Autonomous isolated node | Code-level gate (`policy.negotiate`) |
|---|---|---|---|
| `host` × `unrestricted` | available; env construction only; needs `trusted_host=True` and caller authorization | **U** | `capability_unavailable` (profile), `host_not_trusted`, `unrestricted_not_authorized` |
| `host` × `none` / `run-local` / `allowlist` | **U** | **U** | `network_policy_unsupported` (AC 4.6) |
| `container` × `none` | available; E against the worker, N against same-uid host processes; labelled `trusted_development` | **E** when closure (`plan.md §5.3`), endpoint and continuity (`plan.md §8.9`) and runtime self-test pass | `identity_mismatch`, `backend_unavailable`, `closure_unverified`, `unverifiable`, `continuity_lost` |
| `container` × `run-local` (pod) | as above | **E** when the pod self-test also passes, else **U** | `network_policy_unsupported` (AC 4.3) |
| `container` × `unrestricted` | available, reduced; caller authorization plus preflight refusal on a successful connection only (`plan.md §11`, `§19.5`) | **U** until WF-008C (authorization never substitutes for an isolation mechanism) | `capability_unavailable`, `unrestricted_not_authorized`, `unrestricted_unsafe_host` |
| `container` × `allowlist` | **U** | **U** (WF-008C) | `network_policy_unsupported` (AC 4.4) |
| credential grants | allowed: declared names + caller authorization record (recorded, not proof) | allowed only if a registered authorization verifier approves, prerequisites are verified and the policy is `none` or `run-local` (enforced); otherwise **U** (`plan.md §10.4`) | `grant_not_declared`, `grant_reserved`, `grant_not_authorized`, `capability_unavailable` |
| `scheduler` role, unattended entry points (`plan.md §5.1`) | **U** (interactive operator use only) | available to the service identity only, after the `plan.md §5.1` identity checks | `capability_unavailable`, `identity_mismatch` |

Guarantee matrix (`plan.md §3`): on autonomous nodes the container columns hold as follows.

- **Explicit environment, no inherited credentials** (I1/I2): E for `none` and `run-local`.
- **Filesystem isolation** from host `HOME`, git metadata, the WF-007 store and other runs (I3): E for `none`, `run-local`.
- **Process isolation** from other runs: E for `none`, `run-local`.
- **No access to other runs' services:** E for `none`; E for `run-local`, own pod only.
- **No network path** (the artifact handoff is a deliberate outbound channel; redaction is best effort, `plan.md §10.8`): E for `none`, with no network path and artifact channel N for granted values; E for `run-local`, with no external route and artifact channel N as for `none`.
- **Resource limits** (CPU, memory, PIDs): E.
- **Disk:** hard caps for tmpfs, logs and read-only root; volumes monitored only (AC 11.4). E/monitored.
- **Verified termination on cancel** (I6): E.

The `host` backend has N for every isolation row, and its verified-termination row is limited to a process group, with the macOS remainder unverified (blocks release).

### Deployment profiles and platforms (`plan.md §4`)

- **macOS Lima rootless** (autonomous reference). Identity: `_wellforge`, non-admin, no GUI (WF-008B); the WF-008 check is euid == configured uid and refusal of root. Runtime: Lima ≥ 2.2, `vz`, `--mount-none`, socket-only forward (WF-008B installs; WF-008 verifies the instance configuration statically and by self-test, AC 5.8). Boot start: Lima `autostart --condition=boot --user`, **UNVERIFIED** (`plan.md §15`).
- **Linux rootless** (autonomous reference). System user with linger; rootless `dockerd` with cgroup delegation; limits read from cgroup files in the self-test.
- **Linux rootful, dedicated host** (accepted, root-equivalent). `docker`-group membership is labelled root-equivalent in the record.
- **Docker Desktop** and **`host`**: trusted-development only. Docker Desktop is not a boot-time autonomous runtime (no socket before login).

Controlled egress is WF-008C. The Linux rootless and rootful profiles are the only autonomous Linux profiles; Podman, userns-remap, gVisor and Docker below 29 are untested and unsupported (`plan.md §15`).

### Trusted client and invocation boundary (`plan.md §5`, `plan.md §5.1`, `plan.md §6`)

- **Client.** `http.client` over `AF_UNIX`, `SOCK_CLOEXEC`, explicit socket path checked by the closure rule (`plan.md §5.3`, item 7). No contexts, environment, configuration, CLI, plugins or redirects (`plan.md §6`).
- **Parsing.** Strict JSON (`json.loads`), a size cap per endpoint and a depth limit of 64. A status outside the expected set raises `DockerApiError(status, message ≤ 4 KiB)` (`plan.md §6`).
- **Version negotiation.** `GET /_ping` and `GET /version`. Requests use the pinned prefix `/v1.43/`. The daemon must report `ApiVersion ≥ 1.43` and `MinAPIVersion ≤ 1.43`, and a start-up probe must show that a duplicate network name returns 409. Otherwise `backend_unavailable` (`plan.md §6`).
- **Journal.** Every mutating row appends `may_execute` (fsynced) before the first request byte and an outcome (`ok` | `error` | `unknown`) after. Only a 2xx with a parsed id or body is a conclusive positive. **No response, error or disconnect is ever a conclusive negative** (`plan.md §6`, `plan.md §8.2`).
- **Timeouts.** Connect 2 s; T_op 30 s; T_boot 30 s; T_v 90 s; D_v (verifier deadline) equal to WF-007 `probe_timeout_s`, 300 s by default. Timeouts are sleep-inclusive monotonic deadlines (`plan.md §8.5`). On macOS the source is `clock_gettime(CLOCK_MONOTONIC)`; the sleep-excluding `CLOCK_UPTIME_RAW` and `time.monotonic()` are never used for deadlines.
- **Not used anywhere:** exec, build, pull, push, tag, image removal, logs, commit, events, plugins, swarm and the Docker CLI (`plan.md §6`). Containers are created from `sha256:<recorded Id>`; the API never pulls (`plan.md §6`). Image build and pull are provisioning by WF-008B, outside the Engine API client (`plan.md §6.1`).
- **Trusted invocation boundary** (`plan.md §5.1`). The caller is a process running as the control-plane identity on the node. The library and CLI refuse euid 0. On autonomous nodes they refuse unless the euid equals the configured service uid, and that refusal is `identity_mismatch`. They also refuse with `identity_mismatch` when the service uid is in an admin group (`admin`, `wheel`, `sudo`, gid 0), owns a console or GUI session, or equals the recorded `operator_uid` (unreadable session state is `unverifiable`). On trusted-development nodes a `scheduler` session and every unattended entry point are refused (`capability_unavailable`). `host_not_trusted` is only the missing `trusted_host=True` flag of the `host` backend. No listening socket, spool or privileged interface is exposed. Caller-side authorization records (`authorized_by`, scope, time) are evidence, never proof. The process is launched from the protected installation by its service definition (absolute interpreter, `-I -S`, empty constructed environment), and the first stage refuses if `PYTHON*`, `DYLD_*` or `LD_*` are present (`plan.md §5.3`). Before any credential is resolved it sets `RLIMIT_CORE=0` and, on Linux, `PR_SET_DUMPABLE=0`.

#### Complete operation table (`plan.md §6`)

Unless stated, timeout is T_op. "Fenced" means the row is mutating and appends `may_execute` under `ops.lock` (`plan.md §8.2`).

| Endpoint | Purpose | Fenced | Response cap | Error and ambiguity handling |
|---|---|---|---|---|
| `GET /_ping`, `GET /version` | reachability, API negotiation | no | 4 KiB | any failure → `backend_unavailable` |
| `GET /info` | daemon ID, rootless, cgroup, driver | no | 1 MiB | ID ≠ record → `continuity_lost` |
| `GET /images/{id}/json` | image verification (`plan.md §6.1`): `Id`, `RepoDigests`, `Labels`, `Config.Volumes`/`Env`/`User`, platform | no | 1 MiB | mismatch → `image_unverified` |
| `POST /containers/create?name=` | sandbox, service, worker, helpers, tombstone, canary | yes (`ops.lock`; runtime lock for canary) | 64 KiB | 201 → id, then post-create inspect assertions; 409, 404 or other → `error`, settled by nonce adoption and tombstone (`plan.md §8.6`), never "not created" |
| `GET /containers/{id}/json` | profile assertions, state, termination evidence | no | 1 MiB | 404 **by id** on verified continuity = removal evidence; inspect **by name** is never an existence check |
| `GET /containers/json?all=1&filters=` | nonce adoption, census | no | 8 MiB | oversize or parse failure → not authoritative (`unknown`, AC 7.4) |
| `POST /containers/{id}/attach?stream=1&stdin=1&stdout=1&stderr=1` | bootstrap stdin and output stream (hijacked) | yes when opening stdin, inside the bootstrap hold; T_boot for setup | output to run-owned file, default cap 64 MiB | write side closed inside the hold; read side outside the lock |
| `POST /containers/{id}/start` | start | yes | 4 KiB | refused with `epoch_changed` unless `creation_daemon_epoch` == current `daemon_epoch` (`plan.md §8.9`) |
| `POST /containers/{id}/wait?condition=not-running` | exit notification | no | 4 KiB | never evidence alone; confirmed by inspect |
| `POST /containers/{id}/kill` | cancellation | yes (short) | 4 KiB | outcome `unknown` → settled by removal by id |
| `DELETE /containers/{id}?force=1&v=1` | removal, including anonymous volumes | yes | 4 KiB | verified by `GET …/json` 404 by id |
| `HEAD /containers/{id}/archive?path=` | stat of the exact recorded mount point | no | 4 KiB header | non-empty `linkTarget`, not a directory, or path ≠ recorded mount point → `archive_rejected` |
| `PUT /containers/{id}/archive?path=` | upload provisioning input into a created, never-started helper | yes | 4 KiB | client-built tar only, same tar policy as `plan.md §9.3`; non-2xx is **partial** (not atomic) → discard volume, reprovision with fresh names |
| `GET /containers/{id}/archive?path=` | collect handoff outputs from an exited helper | read; host import is fenced | tar caps (`plan.md §9.3`) | own tar reader; any violation → `handoff_rejected` |
| `POST /volumes/create` | workspace, input, output volumes; runtime sentinel | yes | 64 KiB | idempotent on name: verify labels, `CreatedAt` and driver options after; mismatch → `ownership_mismatch` |
| `GET /volumes/{name}` | inspection, nonce adoption | no | 64 KiB | 404 is never `never_created` (M5) |
| `DELETE /volumes/{name}` | removal | yes | 4 KiB | 409 in use → remove consumers by id first |
| `GET /system/df?type=volume` | volume-usage monitoring (`plan.md §9.1`, AC 11.4) | no | 8 MiB | failure or `UsageData.Size` −1 → monitoring unavailable, reported |
| `POST /networks/create`, `GET /networks/{id}`, `DELETE /networks/{id}` | run bridge for `unrestricted` (trusted-development only); network tombstones (`plan.md §8.6`) | create and delete yes | 64 KiB | names unique; tombstone-able |
| `GET /networks?filters=` | nonce adoption, 409 lookup (`plan.md §8.6`) | no | 1 MiB | oversize or parse failure → not authoritative |

**Tombstones** (`plan.md §8.6`). A name is used by exactly one create request, so a create whose outcome is unknown is settled by a **tombstone** with the same name. For a container: `Cmd [true]`, no mounts, no capabilities, never started, labels `wf.role=tombstone` with the run, attempt and nonce, from the pinned image inspected just before (the image must be local). For a network: `Internal: true`, never connected to any container. A network tombstone is therefore the only `Internal: true` network the plan creates; the rule that `--internal` networks are never attached applies to worker and service networks. A 201 means the original can never be created while the tombstone exists. A 409 names the existing object: for a container, the id from the body; for a network, the exact-name match from `GET /networks?filters=`. Our tombstone label means an earlier tombstone, handled as 201; an original object means `present`, removed by id. Any other result (404 image, daemon unavailable, other status, foreign labels) is `tombstone_not_established`, and the obligation stays `unknown`. A volume cannot be tombstoned (FE E12 T2); it is `quarantined` (`plan.md §8.8`). A tombstone found pruned before a barrier is `tombstone_lost`: flagged by `doctor`, inspect and reconcile, neither blocking nor unblocking. `docker … prune` and manual removal of WellForge-labelled objects are forbidden on WellForge runtimes (`plan.md §8.6`).

### Network policies (`plan.md §11`)

| Policy | Mechanism | Status |
|---|---|---|
| `none` | `NetworkMode=none`; reachability tests with positive controls | enforced |
| `run-local` | **Pod.** Sandbox (`none`, worker profile with `PidsLimit` 16, never restarted). Services and worker join `container:<recorded sandbox id>`. Loopback only. The daemon refuses `-p`, `-P`, `--expose`, `--dns` and `--add-host` for joiners. A joiner target must equal the recorded sandbox id. A sandbox that is not running fails the run (cancel and cleanup). | enforced if the start-up pod self-test passes, else refused |
| `unrestricted` | Run-owned bridge, never the default bridge. Trusted-development only. Explicit authorization. Preflight probes of gateway `:2375` and `:2376`, daemon TCP listeners, `host.docker.internal`, `host.lima.internal`, `192.168.5.2` (Lima host address, which reaches Mac loopback), `169.254.169.254`, `fd00:ec2::254`. A successful TCP connection (or an HTTP response) refuses with `unrestricted_unsafe_host`; a refusal (RST), a timeout, an unreachable or unresolved destination is not a hit and is not proof of isolation (`plan.md §19.5`). Absence is never isolation: the list is a non-exhaustive denylist, used only to refuse. | reduced; refused on autonomous nodes regardless of authorization (M7) |
| `allowlist` | — | refused (WF-008C) |

Rules that apply to every container: `--internal` networks are never attached to any container, because the gateway reaches daemon-host listeners; the only `Internal: true` networks are unattached network tombstones (`plan.md §8.6`). Every container asserts empty `PortBindings`, because rootless Lima forwards published ports to macOS loopback. No host port is published (AC 2.3).

### Worker and service profiles (`plan.md §9.1`, `plan.md §11`)

- **Worker profile** (every WF-008 container unless stated; defaults configurable within the bounds below, from library-defined values only, AC 5.5): `User 10001:10001`; `CapDrop [ALL]`; `no-new-privileges`; `ReadonlyRootfs`; `Tmpfs /tmp` 256 MiB, mode 0700, owned by uid/gid 10001 (bounds 16 MiB–4 GiB); `PidsLimit` 512 (bounds 16–4096); `Memory` 4 GiB with swap equal to memory (bounds 256 MiB–64 GiB); 2 CPUs (bounds 0.25–host CPU count); `Init`; restart policy `no`; log driver `none`; no `Privileged`, devices or host namespaces; empty `PortBindings`.
- **Exceptions:** the one-shot chown step (`CapAdd=[CHOWN]` only, no network, read-only root); the `run-local` sandbox (`PidsLimit` 16); services (below).
- **Worker contents.** Non-root; no Docker socket or API, no host `HOME`, no git common directory, no WF-007 store. The worker's environment is an allowlist (`PATH` from trusted locations, `LANG`, `TZ`, run-owned `HOME`, run temp) plus grants. The worker has no bind mount and no host path; its workspace is a run-owned volume (`plan.md §9`).
- **Disk monitoring** (AC 11.4). Every 30 s, `GET /system/df?type=volume` for the run's volumes. Above the threshold (default 20 GiB per run) the run is cancelled with `disk_quota_exceeded`. Usage unavailable → reported. Volumes are never capped.
- **Service** (`plan.md §11`). Caller-selected digest-pinned catalogue, verified per `plan.md §6.1`. The image's non-root user (PostgreSQL `--user 70:70`), no capabilities, loopback inside the pod. Anonymous volumes are recorded and removed with `v=1`. `trust` authentication is used only for disposable synthetic data. Services hold no secrets and no grants, are never shared between runs, and are inside the worker's blast radius (the worker is a database superuser under `trust`; FE E11-A3).

### Image identity and build provenance (AC 5.3; `plan.md §6.1`)

- **Build and pull are not WF-008.** Image build and pull are a provisioning operation performed by WF-008B, with any tool, by an administrator, never on the run path. The provisioning step writes a **build-provenance record** (Dockerfile sha256, base image digest, pinned package list, build time, builder node id) as image labels `org.wellforge.provenance.*` and in a protected file `<node state dir>/images/<Id>.json`.
- **WF-008 only verifies.** `forge-worker image verify <Id>`, and every negotiation, checks: `Id` equals the recorded Id; for pulled images, the pinned digest is in `RepoDigests`; the labels equal the provenance file; `Config.User` is non-root; `Config.Env` contains no credential-like names; every `Config.Volumes` path is shadowable (`plan.md §9.1`); the platform equals the daemon's. Any failure is `image_unverified`.
- The container's `.Image` must equal the recorded `Id`, and no credentials may be present in the image (AC 5.3).
- Identity plus provenance is not a reproducible build; this is stated (`plan.md §6.1`; amendments in the plan's "Acceptance-criteria amendments" section, §ACam).

### Daemon continuity and object ownership (`plan.md §8.2`, `plan.md §8.6`, `plan.md §8.7`, `plan.md §8.9`)

- **Continuity layers** (`plan.md §8.9`). Daemon ID (from `GET /info`), endpoint, and a per-runtime **sentinel volume** nonce together identify a daemon. The **`daemon_epoch`** is the id of the running epoch canary: a `sleep` container with no restart policy, recorded in the runtime ledger. The **`node_boot_session`** (`boot_id` on Linux, `kern.boottime` plus session UUID on macOS) changes only by reboot; it is barrier input, not a continuity signal.
- **Rules** (`plan.md §8.9`). Same ID, endpoint and sentinel nonce with a running canary → same `daemon_epoch`. Canary exited → `daemon_epoch` changed: no container whose `creation_daemon_epoch` is earlier is ever started (removed instead), and containers observed not running are verified terminated, then removed by id. Sentinel missing or different, ID or endpoint changed, or daemon unavailable → `continuity_lost`: every affected obligation becomes or stays `unknown`, never released. The only ways out are restored continuity or runtime retirement (`plan.md §7.7`).
- **Restart policy: none** on every object. A start is refused with `epoch_changed` unless `creation_daemon_epoch` equals the current `daemon_epoch` (`plan.md §6`; AC 7.6). The earlier `boot_id` check on containers is replaced by the canary epoch.
- **Barriers** (`plan.md §8.7`). A barrier for a runtime and an issuing controller holds in either of two cases, and only these:
  - **(a)** the `node_boot_session` changed. A node reboot ended every node process, controller and daemon included. This alone is a barrier.
  - **(b)** the issuing controller is verified dead, **and** a hard daemon stop happened: the **barrier canary** (the epoch canary the verifier observes running after verifying the controller dead; journaled `barrier.canary`; if none runs, the next canary started) is observed from a later daemon process, exited with code **255** (daemon SIGKILL, VM stop). The canary current at the controller's last `may_execute` does not count.
  A **soft** `daemon_epoch` change (a graceful stop, or any canary exit code other than 255, for example 137) blocks starts but is **not** a barrier, because requests that were already connected can complete in the drain window. The exit-code mapping 255 is verified per runtime in CI and on the macOS checklist. A runtime where it is not observed yields barriers only by (a).
- **Ownership** (AC 2.8; `plan.md §9.1`). Daemon objects carry a ≥128-bit nonce in their name, with one create request per name. A retry uses a fresh nonce (`plan.md §8.6`). Post-create inspection verifies labels, config and `CreatedAt`. A pre-existing object is `ownership_mismatch`. Cleanup acts only on recorded ids (containers and networks) or recorded name plus nonce (volumes), on a continuity-verified daemon. Foreign and look-alike objects are untouched and reported (AC 7.3, 10.9). **Labels and names are never ownership.** The one exception is runtime cleanup of a retired runtime that still answers (`plan.md §7.7`): the nonce label of a recorded obligation is a lookup key, and only a single object carrying the full run, attempt and nonce labels is removed, by its id; anything ambiguous or untracked is left untouched.
- **Limits** (`plan.md §8.9`, `plan.md §15`). A faithful block-level clone of a Linux node or VM, or a clone of the daemon's data root taken after the sentinel existed, is not distinguishable from the original. A store rolled back from backup is **detected** when an `ops.journal` names an attempt or obligation the store lacks (`store_corrupted`, from `doctor` and every negotiation), and a new attempt on a runtime is refused while untracked WellForge-labelled containers run on it. A rollback that includes the runs root is undetected: that is a **stated limit**, not a mitigated risk.

## Failure shape

**What class of mistake does this prevent:** a guarantee for a party is decided by a name, a pointer, an ambient setting, a default, or the absence of an answer, rather than by the thing that actually holds the resource or the authority. The request then reaches a different endpoint, profile or policy than the one recorded; an object is taken to be ours because it carries our label or name; or an unanswered request is taken to mean the far side did not act. Nothing fails at the moment of the mistake: the request succeeds, the object exists, the probe is silent, and the record says the isolation held.

The symmetric cases are where this recurs:

- **Read and write.** An inspect or list by name finds a look-alike; a read treats "not found" as "not created"; a write treats "already exists" as "ours".
- **Create and delete.** A create that is idempotent on a name returns an object that was not created by this request; a cleanup selects by label or name rather than by recorded id.
- **Outbound and inbound.** A worker reaches the daemon or host services through a gateway address; a daemon endpoint is taken from ambient configuration; a mount or a published port moves host state into the worker.
- **Request and response.** No response, an error or a disconnect is read as "did not execute"; a 2xx is accepted without parsing the object it claims to have created.
- **Fallback.** A degraded or unavailable path is selected quietly: a different backend, a weaker network policy, or another daemon.
- **Copy and restore.** A copied data root or node file keeps the identity the record uses.
- **Probe.** The absence of a probe answer is read as isolation.

Recognise it anywhere the target of a request is chosen by name, label, environment or context; anywhere ownership is established by a name or label; anywhere "not found" or "no error" is read as termination or absence; anywhere a branch quietly selects a different backend, policy or profile; and anywhere an identity survives a copy or restore that the record does not expect.

## Options considered

### Option A — Stdlib Engine API client, two backends, fail-closed isolation, recorded-identity ownership (chosen)

See *Decision*.

**Pros:**
- The trusted path has no CLI, plugin, context or environment surface to misread (`plan.md §5.1`, `plan.md §6`).
- Isolation claims are measured: profile from the inspect result, limits from cgroup files, network policy by connection attempts (AC 5.6).
- Cleanup is complete and safe across repositories, because ownership is recorded id, nonce and continuity.

**Cons:**
- Isolated work needs a provisioned service identity and a Lima VM or rootless daemon (WF-008B).
- The client is hand-written and fixed to the endpoint table; a new endpoint is a reviewed change.
- A fixed profile means a new workload needs a reviewed library change.

### Option B — Fall back to `host` when the container backend is unavailable (rejected)

**Pros:** work continues when Docker is down.

**Cons:** an isolated worker runs with the operator's environment and filesystem reach. The record shows the request, not the outcome.

**Rejected** (AC 1.2; `plan.md §1`, `plan.md §3`).

### Option C — Caller-supplied Docker flags or a tunable profile (rejected)

**Pros:** a workload can receive what it needs without a library change.

**Cons:** each flag is a possible downgrade; the verified profile cannot be stated as one fixed set; flags can come from worker or task content.

**Rejected** (AC 5.5; `plan.md §9.1`).

### Option D — Default bridge for `unrestricted` (rejected)

**Pros:** no network creation step.

**Cons:** every container on the default bridge shares one network, so a run's `unrestricted` network would include other runs' containers.

**Rejected** (`plan.md §11`: run-owned bridge, never the default bridge).

### Option E — `--internal` network for `run-local` (rejected)

**Pros:** named network with DNS; services reached by name.

**Cons:** a worker reaches daemon-host listeners through the gateway address, including the daemon's TCP API (FE E9-4).

**Rejected** (`plan.md §11`). The pod has no bridge and needs no host firewall rule.

### Option F — Host firewall rule on the bridge for `--internal` (rejected)

**Pros:** keeps `--internal` and its DNS.

**Cons:** depends on each host's firewall, which varies by distribution and is not proven; the rule must be installed by root.

**Rejected** (`plan.md §11`).

### Option G — Label-based cleanup (rejected)

**Pros:** one query finds everything a run created.

**Cons:** labels and names are writable by anyone who can create containers on the daemon. A look-alike or foreign object is deleted as if owned. Anonymous volumes carry no labels (FE E9-V).

**Rejected** (AC 7.3, 10.9). Ownership is recorded id, nonce, run, attempt, node and continuity (`plan.md §8.9`).

### Option H — Remote daemons or non-default contexts (rejected)

**Pros:** a shared build or CI daemon needs no local setup.

**Cons:** a remote daemon is outside the trusted base (`plan.md §2`). An unauthenticated TCP daemon selected by `DOCKER_HOST` is root on the daemon host.

**Rejected** (AC 5.4). A future trusted remote daemon would be a new decision.

### Option I — Docker Desktop as the autonomous runtime (rejected for autonomous)

**Pros:** easy to install; the context is set up by the GUI.

**Cons:** the engine and socket exist only while a user session runs Docker Desktop. Before login the socket is a dangling symlink (FE B7).

**Rejected for the autonomous profile** (`plan.md §4`; AC 12.5). It remains a trusted-development runtime.

### Option J — Lima with the default template (rejected)

**Pros:** works without edits.

**Cons:** mounts the macOS home read-only into the VM, so a container bind mount reads `~/.ssh` and the Lima key; forwards published ports to macOS loopback (rootless; FE B2).

**Rejected.** The reference VM is created with `--mount-none` and forwards only the Docker socket (`plan.md §4`; AC 5.8).

### Option K — Control plane inside the VM (rejected as reference)

**Pros:** hides the control plane, the store and the resolver from other macOS processes.

**Cons:** a runtime escape from a worker reaches the control plane, the store and the resolver, because they share the VM. The operator's uid can still `limactl shell` into the VM.

**Rejected as the reference.** Architecture (1), a dedicated macOS uid, is the reference (`plan.md §2`, `plan.md §4`).

### Option L — Rootful Docker on Linux with the service user in the `docker` group (accepted only on a dedicated host)

**Pros:** no VM and no rootless setup.

**Cons:** group membership is root-equivalent on the host.

**Accepted only** on a dedicated host, labelled root-equivalent (`plan.md §4`). The Linux reference is rootless.

### Option M — gVisor or a custom container runtime (out of scope)

**Pros:** a stronger kernel boundary than a shared kernel.

**Cons:** a new runtime to install, verify and operate.

**Out of scope** (`plan.md §1`, non-goal "no custom hypervisor or runtime"; gVisor is untested, `plan.md §15`). Not ruled out for a later decision.

### Option N — Refuse `run-local` in WF-008 (not chosen; the fallback outcome)

**Pros:** nothing to prove on Linux before release.

**Cons:** no same-run service access; each project database needs another route.

**Not chosen.** The pod passed on both platforms (FE E10). It becomes the outcome when the start-up pod self-test fails (`plan.md §11`, AC 4.3).

### Option O — Network allowlist now (refused in WF-008)

**Pros:** cloud-connected harnesses could run with restricted egress.

**Cons:** needs an egress proxy and its own verification, which has not been done.

**Refused** (AC 4.4). Controlled egress is WF-008C.

### Option P — Docker CLI as the trusted path, with explicit `-H` and empty `--config` (rejected)

**Pros:** the documented client, with a wide feature set.

**Cons:** the CLI runs client plugins from its configuration directory even when the endpoint does not exist. A `docker` path that resolves through a symlink into an operator-writable tree is not caught by checking only the named path. An ambient context or `DOCKER_*` variable changes the endpoint without a flag. Its feature set is far larger than the endpoint table.

**Rejected** for the trusted path (`plan.md §5.1`, `plan.md §6`). The run path does not invoke the CLI.

### Option Q — Caller authorization as sufficient for `unrestricted` on autonomous nodes (rejected)

**Pros:** one flag unlocks the reduced profile.

**Cons:** authorization is recorded as evidence, not proof (`plan.md §5.1`). It does not establish an isolation mechanism (M7).

**Rejected** (`plan.md §3`; `plan.md §10.4`). `unrestricted` is refused on autonomous nodes regardless of authorization, and there is no bypass.

## Consequences

**Positive:**
- A host fallback or a weaker policy cannot happen silently. Each is a named refusal before any side effect (AC 1.2, 4.6, 10.5).
- The trusted path has no CLI, plugin, context or environment surface.
- Daemon objects are cleaned up completely and safely, because ownership is recorded id, nonce, run, attempt, node and continuity (AC 7.3, 10.4, 10.8, 10.9).
- Termination uncertainty blocks release (I6, I8), and is never reported as success.
- Once the runtime is a boot-time service (WF-008B), Docker no longer depends on a logged-in GUI session (AC 12.5; boot behaviour UNVERIFIED).

**Negative / trade-offs:**
- Each daemon object carries WF-007 obligation records and journal lines (`plan.md §7`), which adds latency and store load.
- Unattended isolated execution needs a provisioned service identity and a Lima VM or rootless daemon. Provisioning is WF-008B and needs an administrator once.
- The client must be kept to the endpoint table; any gap is a reviewed change.
- On macOS with FileVault on, an unplanned reboot stops at pre-boot authentication. Availability is bounded by OS availability; this is documented, not bypassed (`plan.md §15`).
- A fixed profile means new workloads need a reviewed library change.
- Pod members share fate: a service is reachable by the worker and by every other pod member.
- Host verification is partial by nature. The `host` backend reports the unverified remainder and is refused on autonomous nodes (`plan.md §3`), so it is never used for isolated work.

**Risks:**
- **Same-uid compromise.** Any untrusted process under the uid that owns the VM or the daemon can use the socket and, on rootless or rootful daemons, reach the operator's files (`plan.md §2`, `plan.md §15`). Mitigation: the autonomous profile with a dedicated service identity, and an operator who is not an administrator or a dedicated VM (`plan.md §4`, S-D3). The dedicated identity is UNVERIFIED until WF-008B provisions it.
- **Linux parity is partly proven.** E9 and E10 ran on a nested Linux `dockerd` on the Desktop VM kernel; E11-A1 and A3 also ran on Lima (Ubuntu 26.04, kernel 7.0). Native Linux CI runners are mandatory (AC 10.13). Kernel-specific behaviour (AppArmor, cgroup kill) is proven only by that job.
- **Boot and login behaviour is UNVERIFIED** (`plan.md §4`, `plan.md §15`). Until verified, unattended macOS operation is documented as best-effort with a logged-in user.
- **Image-store differences.** Comparing `Id` with a manifest digest passes on one store and fails on another. Mitigation: `RepoDigests` membership plus the recorded `Id` (AC 5.3, `plan.md §6.1`).
- **Daemon restart with unchanged identity.** The daemon ID survives a restart, and a restart changes `daemon_epoch`. Mitigation: canary-epoch continuity (`plan.md §8.9`); starts refused across epochs with `epoch_changed`; `continuity_lost` → `unknown`.
- **Cloned or restored data root.** A faithful clone keeps the daemon ID, endpoint and sentinel. Mitigation: none. This is a stated limit (`plan.md §8.9`, `plan.md §15`).
- **Hard-stop mapping observed on Docker 29.10.1 and 28.0.4 only.** Barrier (b) depends on the exit mapping (255) observed on those versions (Lima and rootless CI; rootful CI); a runtime where it is not observed yields barriers only by (a) (`plan.md §8.7`, `plan.md §15`).
- **Disk exhaustion by a worker.** Volumes and daemon storage have no hard quota on these platforms. Mitigation: hard limits where they exist and monitoring with cancellation, never claimed as prevention (AC 11.4; `plan.md §15`).
- **`unrestricted` is exfiltration-capable by design.** Documented, authorized and recorded (AC 4.5). It is not a protection.
- **Lima host address exposes Mac loopback services under `unrestricted`.** The address `192.168.5.2` is in the preflight list (`plan.md §11`). Whether the probe answers on a given host is not yet measured; an answer means a successful connection, which refuses. A refusal or a timeout is not proof of isolation (`plan.md §19.5`).
- **Services are inside the worker's blast radius** (`plan.md §11`, `plan.md §15`). Mitigation: services hold no secrets or grants, are never shared, and never touch production data.
- **Probe results read as isolation.** Mitigation: probes are diagnostics; absence of a response is never isolation (AC 4.5).
- **Frozen controller.** A stopped or suspended controller is not dead; its tombstones and quarantined volumes are retained until a reboot (`plan.md §8.7`, `plan.md §15`).
- **Credentials and external operations outlive containers.** Container termination revokes no credential and reverses no external operation (`plan.md §10.5`, `plan.md §15`).
- **macOS pid reuse** between verification and `kill` is a stated residual (`plan.md §5.2`, `plan.md §15`).
- **Static closure inspection is not complete proof** (no dlopen tracing, no code-signature check; `plan.md §5.3`, `plan.md §15`).

**Open items** (stated in the plan as limits or UNVERIFIED; none decided here):
1. Measurement of whether `192.168.5.2` answers on the reference Lima configuration (`plan.md §11`).
2. Faithful clones of the daemon data root or the Linux node (`plan.md §8.9` limits; stated, not decided).
3. UNVERIFIED or pending checks (`plan.md §8.5`, `plan.md §8.9`, `plan.md §15`, `plan.md §16`): whether `CLOCK_MONOTONIC` includes sleep on macOS (T3, first check; it affects liveness only); the macOS boot-session and identity API names (T3); the Lima boot autostart and FileVault behaviour (WF-008B); the first-stage module set per CPython version (T3).

**Not specified in plan.md** (this ADR records the gap; it does not invent the design):
- Which digest the tombstone and sandbox images are pinned to beyond "the pinned image" (`plan.md §8.6`, `plan.md §11`).

---

## Amended 2026-12-09 (final implementation)

This section records what the code does where it refines or amends the plan text above. `plan.md` section 19 (amendments A1-C3, 19.1, 19.2) is normative where the body above conflicts.

- **The endpoint is verified, not assumed.** `DockerClient` requires an `EndpointPolicy` (no default; `endpoint=None` is `unverifiable` with reason `no_endpoint_policy`). The socket chain, owner and mode are checked at construction and at every connect, the socket identity is compared across the `connect`, and the kernel's peer credentials (`LOCAL_PEERCRED` on macOS, `SO_PEERCRED` on Linux) are matched to an explicit, recorded peer allowlist before any byte is sent. A refusal is `backend_unavailable` with reason `endpoint_refused`. A rootful `dockerd` socket (`root:docker` 0660) is accepted only through the recorded trusted group of plan 19.2. The full rule is `docs/adr/20261209-docker-endpoint-verification.md`.
- **Negotiation order** (`policy.negotiate`): the matrix cell (pure, no I/O: a U cell sends nothing), the trusted invocation boundary, the store schema, the profile's capability checks (closure, continuity, runtime and pod self-tests; a missing or crashing check is `unverifiable`), the daemon API version, the `unrestricted` and grant gates, and last the **mandatory duplicate-network-name probe** (plan 19 B2): a fenced executor creates two networks with one name, expects 409, and removes both. The probe's networks are created through a labelled wrapper so they are obligations that are confirmed and released like any other.
- **The worker profile is verified from inside the container.** `probe_script.py` runs as the container's own process and reports what the kernel shows it (ids, capability sets, `no_new_privs`, seccomp, root writability, mounts, cgroup limits, interfaces that are UP, connection attempts with positive controls); `judge` decides from those observations only. The create arguments are never the evidence.
- **Images are verified, never built.** `images.verify` makes one read (`GET /images/<Id>/json`) and compares the Id, the provenance file under `<state>/images/` and the pinned definition; it never calls a build, pull, create, tag, load or remove endpoint. A mismatch is `image_unverified` with a reason. A pass is identity plus provenance, not a reproducible-build claim.
- **Networks.** `none` is `NetworkMode=none`. `run-local` is a pod: a sandbox container is started first and reports its own profile, services and the worker join `container:<recorded sandbox id>`. `unrestricted` is a run-owned bridge (never the default one, never `--internal`), trusted development only, behind a preflight; on an autonomous node it is refused whatever the authorization. Every container asserts empty `PortBindings`. A preflight hit is a successful connection only; a refusal or a timeout is an observation, not a hit and not proof of isolation (`plan.md §19.5`). The `unrestricted` preflight ran against a real bridge on Docker Desktop (development-only): U1 21 passed / 0 failed, full suite 202 / 0. CI evidence is pending the next run.
- **Docker Desktop is development-only.** It runs under the trusted-development profile; it is never an autonomous runtime and a Desktop run is not evidence for the Linux or Lima profiles.
- **Not claimed.** Volumes are monitored (`/system/df`, 20 GiB per run by default), not capped. Podman, userns-remap, gVisor and Docker older than 29 are untested. The exit-255 canary mapping is verified on Docker 29.10.1 and 28.0.4 only.

**Real-runtime verification status (2026-12-09).** The library suites run against a fake Engine API server, real `git` and real processes. Real-daemon evidence so far: the T14 suite (`wellforge-plugin/scripts/tests/forgeworker-docker.test.py`) ran 193 passed / 0 failed on a macOS Lima rootless instance, ran against Docker Desktop (development-only; it proves nothing about the reference profiles) and ran against local Docker-in-Docker stand-ins. The two mandatory CI jobs `forgeworker-docker-rootful` and `forgeworker-docker-rootless` passed in GitHub Actions run 48285329759 (commit a6bb2fb): rootless dockerd as the runner user, Docker 29.10.1, 193 passed / 0 failed; rootful dockerd, Docker 28.0.4, 193 passed / 0 failed, its socket accepted through the plan 19.2 trusted group (peer uid 0, pid 1: systemd socket activation); the epoch canary exits 137 on a graceful stop and 255 on a hard stop on both. Docker Desktop is development-only and the Docker-in-Docker runs are local stand-ins; neither is CI evidence. There is no macOS CI run (the Lima rootless 193/0 run is the per-release checklist), and no CI run covers WF-008B provisioning. The macOS Lima checklist (`docs/WORKER-ISOLATION-MACOS-CHECKLIST.md`) is run per release.

## History

- **2026-12-09 - rewritten to the final code (T15).** The body keeps the plan's rationale; this revision adds the endpoint-verification amendments, the negotiation order and the real-runtime verification status. Status moved from Proposed to Accepted.
- **2026-12-07 — aligned to the fourth-review amendments.** `none` wording (no network path; artifact channel N for granted values); scheduler and unattended entry points refused on trusted-development nodes; `admin`, console and `operator_uid` refusals; `profile` recorded in bindings and exposures; barrier (b) uses the barrier canary observed after the controller is verified dead; `tombstone_lost` and the no-prune rule; store-rollback detection; cleanup of a retired answering runtime; credential-grants row added to the matrix.
- **2026-12-07 — aligned to the consistency-pass plan.** Terms changed to `node_boot_session`, `daemon_epoch` and `creation_daemon_epoch`; `identity_mismatch` separated from `host_not_trusted`; `epoch_changed` start refusal added; network tombstone (`Internal: true`, unattached) defined; `GET /networks?filters=` and `GET /system/df?type=volume` added; worker profile numbers and bounds taken from `plan.md §9.1` (former "E5 profile" gap closed); image build and pull restated as WF-008B provisioning with WF-008 verification only (`plan.md §6.1`); barrier rule restated per `plan.md §8.7` (143 removed; (a) reboot alone, (b) dead controller plus canary exit 255); macOS deadlines on `CLOCK_MONOTONIC`; `--internal` rule narrowed to worker and service networks; line citations removed.
- **2026-12-07, first ADR (plan revision 1).** Recorded `run-local` as an `--internal` Docker network, containers running as the workspace owner's uid, and image identity as the recorded `Id` with registry digests for pulled images. Superseded.
- **2026-12-07, E9 (Linux `dockerd` parity, `feasibility.md:293-478`).** A worker on an `--internal` network reached daemon-host listeners through the gateway (E9-4). `Id` differs from `RepoDigests` on overlay2 (E9-D). Anonymous volumes leak without `rm -v` (E9-V). `run-local` moved to the pod namespace; `--internal` was rejected; mounts restricted to `--mount`; `PortBindings` asserted empty.
- **2026-12-07, E10 (pod network namespace, `feasibility.md:480-636`).** The pod passed on Docker Desktop and Linux `dockerd`. Adopted as `run-local`. A stopped sandbox must not be restarted.
- **2026-12-07, E11 parts A and B (`feasibility.md:638-1014`).** Volume workspace (A1). The handoff helper must not let git read worker configuration (A2). PostgreSQL service non-root; worker is superuser under `trust` (A3). Daemon-scoped volumes are idempotent on name and ignore labels, so a post-create check is required (A4). Hard disk limits are tmpfs, memory-charged volumes and logs; disk volumes are monitored only (A5). Docker Desktop works only with a logged-in session (A6). Lima rootless and rootful both pass; the default Lima template mounts the macOS home, so `--mount-none` is required (B2). Restarts are detected from container state (B4). ARM64 native; amd64-only images fail closed (B5). Dedicated service uid, boot-before-login and FileVault are analysis only (B1, B6).
- **2026-12-07, design review (`specs/20261207-workspace-isolation/design-review.md`, F1–F18).** Container guarantees apply only in the autonomous profile; trusted-development runs are labelled (F1). `unrestricted` is probed (F2). Daemon ID and endpoint are bound to every resource (F5). Logs are not stored (F11). Image identity is recorded `Id` plus build provenance, and "trust on recorded build" is stated as such (F12). Services are restricted to a catalogue (F10).
- **2026-12-07, maintainer decisions after the design review (`spec.md`, deployment profiles and platforms).** Autonomous and trusted-development profiles adopted. `unrestricted` is a reduced-guarantee profile and not an approved production profile for untrusted autonomous cloud-connected workers. Controlled egress is a WF-009 prerequisite. Probes are diagnostics only.
- **2026-12-07, plan revision 2 (R1–R8, superseded).** Adopted profiles and reference runtime, fencing, daemon identity and restarts, volume workspace, services, disk, and `--mount`-only with `--pull never`, `PortBindings` assertion and `--mount-none`. Superseded P11's intent-then-confirm wording with held-resource semantics.
- **2026-12-07, second independent review (`specs/20261207-workspace-isolation/design-rereview.md`).** Counterexamples recorded: the Docker CLI executes a planted client plugin even with a nonexistent endpoint (`design-rereview.md:9-10`); a symlinked `docker` binary passes a check on the named path (`:7-8`); the lease-check wording was superseded (`:18-21`); the Lima host address reaches Mac loopback services, unmeasured (`:20-21`); the daemon ID is copyable (`:35-37`); a `needs_human` dead end with reversed `done` (`:29-34`).
- **2026-12-07, plan revision 3 (superseded by the consolidated plan).** Replaced the CLI with a stdlib client (earlier Q1, now `plan.md §6`), defined daemon continuity (earlier Q4, now `plan.md §8.9`), defined the trusted invocation boundary (earlier Q5, now `plan.md §5.1`), decided the `unrestricted` preflight refusal (`plan.md §11`), withdrew the per-start lease re-check as a safety condition (earlier Q3; `plan.md §8.2` keeps it as a liveness aid only), and restarted policy `none` with a creation-epoch check on starts. The earlier `boot_id` check on containers is replaced by the canary epoch.
- **2026-12-07, third independent review (`specs/20261207-workspace-isolation/design-review-3.md`, DR3).** Produced the maintainer decisions M1–M9 (restated as `plan.md`): obligation gates in SQLite (M1), trusted computing base and inspector (M2), runtime retirement (M3), node identity (M4), process model and quiescence (M5), closure verification (M6), autonomous capability gate (M7), credentials (M8), non-open runs (M9). M2 and M7 are reflected here: the autonomous gate refuses `unrestricted`, and authorization is necessary but never sufficient.
- **2026-12-07, consolidation (this revision).** Body rewritten to `plan.md` as the single normative source; the Failure shape section (absent in earlier revisions) added; tombstones, barriers, the canary epoch and the complete operation table adopted from `plan.md §6` and `plan.md §8`; `unrestricted` refused on autonomous nodes; the open points of plan revision 3 are closed or restated as limits (see *Open items*). Earlier decisions are historical evidence in `plan-history.md`, `design-review.md`, `design-rereview.md`, `design-review-3.md` and `feasibility.md`.
- **2026-12-09, plan §19.5 (preflight answer amendment).** For authorized `unrestricted` on trusted development, only a successful connection is a preflight hit; a refusal or a timeout is an observation and never proof of isolation; autonomous `unrestricted` stays refused until WF-008C.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
