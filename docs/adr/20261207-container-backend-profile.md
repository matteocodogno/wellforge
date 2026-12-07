# 20261207 — Two Backends and Deployment Profiles; Isolated Requests Fail Closed; Daemon Objects Are Owned by Recorded Identity

**Date:** 2026-12-07  
**Status:** Proposed (consolidated WF-008 plan in review)  
**Deciders:** WellForge maintainers (WF-008 owner). Binding decisions M1–M9 are restated in the normative plan at `specs/20261207-workspace-isolation/plan.md:13-22` and §1–§2.  
**Project:** wellforge (`wellforge-plugin/scripts/forgeworker/`: `policy.py`, `dockerapi.py`, `node.py`, `runtime.py`, `closure.py`, `backends/container.py`, `backends/host.py`; `wellforge-plugin/scripts/forge-worker.py`; `adapters/worker-image/`; not yet built)

**Normative source.** `specs/20261207-workspace-isolation/plan.md` is the consolidated, normative plan. It supersedes `plan-history.md`. Every section reference in this ADR (`plan.md §n`, with line ranges) points there. Earlier decisions are summarised in *History* only.

---

## Context

A worker today inherits the operator's environment, `HOME`, network and Docker daemon, and WF-007 fences only store operations (`plan.md §2`, assets at `plan.md:61-64`). The spec requires a trusted `host` backend that claims no isolation and an isolated `container` backend, with no fallback between them (`plan.md §1`, `plan.md:49-57`; `plan.md §3`, `plan.md:89-101`). Container guarantees hold only on an **autonomous** node, where no untrusted process runs under the control-plane identity (`plan.md §2` trusted computing base, `plan.md:70-76`). The reference runtime is a Docker-compatible daemon in a Lima VM on macOS, or rootless `dockerd` on Linux, owned by a dedicated identity (`plan.md §4`, `plan.md:122-133`). Provisioning that identity is WF-008B, not WF-008.

## Decision

We will ship exactly two execution backends: `host`, trusted-development only, which requires `trusted_host=True` and claims no isolation; and `container`, the only isolated backend. The `container` backend talks to the daemon through a standard-library Docker Engine API client over an explicit, closure-checked Unix socket, with no Docker CLI, plugins, contexts, `DOCKER_*` variables or configuration files (`plan.md §5`, `plan.md §6`, `plan.md:219-227`). An isolated request that cannot be fully satisfied fails with a distinct error before any side effect, and never falls back to `host` (`plan.md §3`, `plan.md:89-101`; AC 1.2, `plan.md:670`).

### Backends and guarantee matrix (§1, §3)

Profile is a **node property**, read from the protected node configuration (`node.json`, `plan.md §8.9`), never a request parameter (M7). Cells are **E** (enforced and tested by behaviour), **N** (not enforced, stated, never claimed) or **U** (unavailable, refused before any side effect, nothing launched).

| Backend × policy | Trusted-development node | Autonomous isolated node | Code-level gate (`policy.negotiate`) |
|---|---|---|---|
| `host` × `unrestricted` | available; env construction only; needs `trusted_host=True` and caller authorization | **U** | `capability_unavailable`, `host_not_trusted`, `unrestricted_not_authorized` |
| `host` × `none` / `run-local` / `allowlist` | **U** | **U** | `network_policy_unsupported` (AC 4.6) |
| `container` × `none` | available; E against the worker, N against same-uid host processes; labelled `trusted_development` | **E** when closure (§5.3), endpoint and continuity (§8.9) and runtime self-test pass | `backend_unavailable`, `closure_unverified`, `continuity_lost` |
| `container` × `run-local` (pod) | as above | **E** when the pod self-test also passes, else **U** | `network_policy_unsupported` (AC 4.3) |
| `container` × `unrestricted` | available, reduced; caller authorization plus preflight refusal (§11) | **U** until WF-008C (authorization never substitutes for an isolation mechanism) | `capability_unavailable`, `unrestricted_not_authorized`, `unrestricted_unsafe_host` |
| `container` × `allowlist` | **U** | **U** (WF-008C) | `network_policy_unsupported` (AC 4.4) |

Guarantee matrix (`plan.md §3`, `plan.md:105-114`): on autonomous nodes the container columns hold as follows.

- **Explicit environment, no inherited credentials** (I1/I2): E for `none` and `run-local`.
- **Filesystem isolation** from host `HOME`, git metadata, the WF-007 store and other runs (I3): E for `none`, `run-local`.
- **Process isolation** from other runs: E for `none`, `run-local`.
- **No access to other runs' services:** E for `none`; E for `run-local`, own pod only.
- **No outbound network / exfiltration path:** E for `none`; E for `run-local` (no external route).
- **Resource limits** (CPU, memory, PIDs): E.
- **Disk:** hard caps for tmpfs, logs and read-only root; volumes monitored only (AC 11.4). E/monitored.
- **Verified termination on cancel** (I6): E.

The `host` backend has N for every isolation row, and its verified-termination row is limited to a process group, with the macOS remainder unverified (blocks release).

### Deployment profiles and platforms (§4)

- **macOS Lima rootless** (autonomous reference). Identity: `_wellforge`, non-admin, no GUI (008B); the 008 check is euid == configured uid and refusal of root. Runtime: Lima ≥ 2.2, `vz`, `--mount-none`, socket-only forward (008B installs; 008 verifies the instance config statically and by self-test, AC 5.8). Boot start: Lima `autostart --condition=boot --user`, **UNVERIFIED** (`plan.md §15` (12)).
- **Linux rootless** (autonomous reference). System user with linger; rootless `dockerd` with cgroup delegation; limits read from cgroup files in self-test.
- **Linux rootful, dedicated host** (accepted, root-equivalent). `docker`-group membership is labelled root-equivalent in the record.
- **Docker Desktop** and **`host`**: trusted-development only. Docker Desktop is not a boot-time autonomous runtime (no socket before login).

Controlled egress is WF-008C. The Linux rootless and rootful profiles are the only autonomous Linux profiles; no other runtime is supported (`plan.md §15` (11)).

### Trusted client and invocation boundary (§5, §5.1, §6)

- **Client.** `http.client` over `AF_UNIX`, `SOCK_CLOEXEC`, explicit socket path checked by the closure rule (`plan.md:201`, §5.3 item 7). No contexts, environment, configuration, CLI, plugins or redirects (`plan.md:219-221`).
- **Parsing.** Strict JSON (`json.loads`), a size cap per endpoint and a depth limit of 64. A status outside the expected set raises `DockerApiError(status, message ≤ 4 KiB)` (`plan.md:221-222`).
- **Version negotiation.** `GET /_ping` and `GET /version`. Requests use the pinned prefix `/v1.43/`. The daemon must report `ApiVersion ≥ 1.43` and `MinAPIVersion ≤ 1.43`. A start-up probe must show that a duplicate network name returns 409. Otherwise `backend_unavailable` (`plan.md:222-224`).
- **Journal.** Every mutating row appends `may_execute` (fsynced) before the first request byte and an outcome (`ok` | `error` | `unknown`) after. Only a 2xx with a parsed id or body is a conclusive positive. **No response, error or disconnect is ever a conclusive negative** (`plan.md:224-226`, §8.2 at `plan.md:437-444`).
- **Timeouts.** Connect 2 s; T_op 30 s; T_boot 30 s; T_v 90 s (§8.5, `plan.md:462-473`).
- **Not used anywhere:** exec, build, pull, logs, commit, events, plugins, swarm and the Docker CLI (`plan.md:250`). Containers are created from `sha256:<recorded Id>`; the API never pulls (`plan.md:250-252`). The mechanism for image build and pull is not in the plan (see *Not specified in plan.md*).
- **Trusted invocation boundary** (`plan.md §5.1`, `plan.md:161-165`). The caller is a process running as the control-plane identity on the node. The library and CLI refuse euid 0. On autonomous nodes they refuse unless euid equals the configured service uid (`host_not_trusted`). No listening socket, spool or privileged interface is exposed. Caller-side authorization records (`authorized_by`, scope, time) are evidence, never proof. The interpreter runs as `-I -S` from the protected installation with `PYTHON*`, `DYLD_*` and `LD_*` absent.

#### Complete operation table (`plan.md §6`, `plan.md:229-248`)

Unless stated, timeout is T_op. "Fenced" means the row is mutating and appends `may_execute` under `ops.lock` (§8.2).

| Endpoint | Purpose | Fenced | Response cap | Error and ambiguity handling |
|---|---|---|---|---|
| `GET /_ping`, `GET /version` | reachability, API negotiation | no | 4 KiB | any failure → `backend_unavailable` |
| `GET /info` | daemon ID, rootless, cgroup, driver | no | 1 MiB | ID ≠ record → `continuity_lost` |
| `GET /images/{id}/json` | image identity: `Id`, `RepoDigests`, `Config.Volumes`/`Env`/`User`, platform | no | 1 MiB | mismatch → `image_unverified` |
| `POST /containers/create?name=` | sandbox, service, worker, helpers, tombstone, canary | yes (`ops.lock`; runtime lock for canary) | 64 KiB | 201 → id, then post-create inspect assertions; 409, 404 or other → `error`, settled by §8.6, never "not created" |
| `GET /containers/{id}/json` | profile assertions, state, termination evidence | no | 1 MiB | 404 **by id** on verified continuity = removal evidence; inspect **by name** is never an existence check |
| `GET /containers/json?all=1&filters=` | nonce adoption, census | no | 8 MiB | oversize or parse failure → not authoritative (`unknown`, AC 7.4) |
| `POST /containers/{id}/attach?stream=1&stdin=1&stdout=1&stderr=1` | bootstrap stdin and output stream (hijacked) | yes when opening stdin, inside the bootstrap hold; T_boot for setup | output to run-owned file, default cap 64 MiB | write side closed inside the hold; read side outside the lock |
| `POST /containers/{id}/start` | start | yes | 4 KiB | refused unless creation epoch == current epoch (§8.9) |
| `POST /containers/{id}/wait?condition=not-running` | exit notification | no | 4 KiB | never evidence alone; confirmed by inspect |
| `POST /containers/{id}/kill` | cancellation | yes (short) | 4 KiB | `unknown` → settled by removal by id |
| `DELETE /containers/{id}?force=1&v=1` | removal, including anonymous volumes | yes | 4 KiB | verified by `GET …/json` 404 by id |
| `HEAD /containers/{id}/archive?path=` | stat of the exact recorded mount point | no | 4 KiB header | non-empty `linkTarget`, not a directory, or path ≠ recorded mount point → `archive_rejected` |
| `PUT /containers/{id}/archive?path=` | upload provisioning input into a created, never-started helper | yes | 4 KiB | client-built tar only, same tar policy as §9.3; non-2xx is **partial** (not atomic; FE E12 T6) → discard volume, reprovision with fresh names |
| `GET /containers/{id}/archive?path=` | collect handoff outputs from an exited helper | read; host import is fenced | tar caps (§9.3) | own tar reader; any violation → `handoff_rejected` |
| `POST /volumes/create` | workspace, input, output volumes; runtime sentinel | yes | 64 KiB | idempotent on name (FE E11-A4): verify labels, `CreatedAt` and driver options after; mismatch → `ownership_mismatch` |
| `GET /volumes/{name}` | inspection | no | 64 KiB | 404 is never `never_created` (M5) |
| `DELETE /volumes/{name}` | removal | yes | 4 KiB | 409 in use → remove consumers by id first |
| `POST /networks/create`, `GET /networks/{id}`, `DELETE /networks/{id}` | run-owned bridge for `unrestricted` (trusted-development only) | create and delete yes | 64 KiB | names unique (FE E12 T3); tombstone-able |

**Tombstones** (`plan.md §8.6`, `plan.md:485`). A container or network whose create outcome is unknown is settled by a **tombstone**: a create with the same name, `Cmd [true]`, `NetworkMode none`, no mounts, no capabilities, labels `wf.role=tombstone`, from the pinned image inspected just before (FE E12: the image must be local). 201 means the original can never be created while the tombstone exists. 409 means the 409 body names the id: our tombstone label is the same as 201; an original is `present` and is removed by id. Any other result (404 image, daemon unavailable, other status) is `tombstone_not_established`, and the obligation stays `unknown`. A volume cannot be tombstoned (FE E12 T2); it is `quarantined` (§8.8).

### Network policies (§11, `plan.md:645-658`)

| Policy | Mechanism | Status |
|---|---|---|
| `none` | `NetworkMode=none`; reachability tests with positive controls | enforced |
| `run-local` | **Pod.** Sandbox (`none`, E5 profile, `--init`, pids 16, never restarted). Services and worker join `container:<recorded sandbox id>`. Loopback only. The daemon refuses `-p`, `-P`, `--expose`, `--dns` and `--add-host` for joiners. A joiner target must equal the recorded sandbox id. A sandbox that is not running fails the run (cancel and cleanup). | enforced if the start-up pod self-test passes, else refused |
| `unrestricted` | Run-owned bridge, never the default bridge. Trusted-development only. Explicit authorization. Preflight probes of gateway `:2375` and `:2376`, daemon TCP listeners, `host.docker.internal`, `host.lima.internal`, `192.168.5.2` (Lima host address, which reaches Mac loopback), `169.254.169.254`, `fd00:ec2::254`. **Any** positive answer refuses with `unrestricted_unsafe_host`. Absence is never isolation: the list is a non-exhaustive denylist, used only to refuse. | reduced; refused on autonomous nodes regardless of authorization (M7) |
| `allowlist` | — | refused (WF-008C) |

Rules that apply to every container: `--internal` networks are never used (the gateway reaches daemon-host listeners); every container asserts empty `PortBindings` (rootless Lima forwards published ports to macOS loopback); no host port is published (AC 2.3).

### Worker and service profiles

- **Worker** (AC 5.1, 5.2, 3.1, 6.1; `plan.md:698-706`). Non-root, unprivileged user; `no-new-privileges`; capabilities empty; no host namespaces; CPU, memory and PID limits; explicit mounts only. Inside: no Docker socket or API, no host `HOME`, no git common directory, no WF-007 store. The worker's environment is an allowlist (`PATH` from trusted locations, `LANG`, `TZ`, run-owned `HOME`, run temp) plus grants. The worker has no bind mount and no host path; its workspace is a run-owned volume (§9).
- **Service** (§11, `plan.md:655-658`). Caller-selected digest-pinned catalogue. The image's non-root user (PostgreSQL `--user 70:70`), no capabilities, loopback inside the pod. Anonymous volumes are recorded and removed with `v=1`. `trust` authentication is used only for disposable synthetic data. Services hold no secrets and no grants, are never shared between runs, and are inside the worker's blast radius (the worker is a database superuser under `trust`; FE E11-A3).

### Image identity and build provenance (AC 5.3, `plan.md:700`; §6)

- An image is identified by its **recorded `Id`**. `GET /images/{id}/json` must match `Id`, `Config.Volumes`, `Config.Env`, `Config.User` and platform.
- A pulled image also needs its pinned digest in `RepoDigests`. The container's `.Image` must equal the recorded `Id`.
- Every `Config.Volumes` path is shadowed by a `--tmpfs` at the same path, or the image is refused (`plan.md:562-563`).
- No credentials in the image.
- Build and verify are provisioning commands (`forge-worker image build|verify`), outside the run path. Build provenance is required by AC 5.3 and by T9 (`plan.md:864`). The plan does not define its fields (see *Not specified in plan.md*).

### Daemon continuity and object ownership (§8.9, §8.2, §8.6, §8.7)

- **Continuity layers** (`plan.md:514-525`). Daemon ID (from `GET /info`), endpoint, and a per-runtime **sentinel volume** nonce together identify a daemon. Epoch is carried by a **canary**: a running `sleep` container with no restart policy, recorded in the runtime ledger. The node boot epoch (`boot_id` on Linux, `kern.boottime` plus session on macOS) is barrier input, not a mismatch.
- **Rules** (`plan.md:534-540`). Same ID, endpoint and sentinel nonce with a running canary → same epoch. Canary exited → epoch change: no container created in an earlier epoch is ever started; it is removed instead, and containers observed not running are verified terminated, then removed by id. Sentinel missing or different, ID or endpoint changed, or daemon unavailable → `continuity_lost`: every affected obligation becomes or stays `unknown`, never released. The only ways out are restored continuity or runtime retirement (§7.7).
- **Restart policy: none** on every object. A start is refused unless the creation epoch equals the current epoch (§6, `plan.md:238`; AC 7.6, `plan.md:717`). The earlier `boot_id` check on containers is replaced by the canary epoch.
- **Barriers** (`plan.md §8.7`, `plan.md:492-498`). A soft epoch change (graceful stop, canary exit `137` or `143`) blocks starts but is **not** a barrier. A barrier requires a dead issuing controller and a hard epoch change (canary `ExitCode 255`, as seen from the new daemon process), or a node reboot. The exit-code mapping is verified per runtime in CI and on the macOS checklist.
- **Ownership** (AC 2.8, `plan.md:680`; §9.1, `plan.md:560`). Daemon objects carry a ≥128-bit nonce in their name, with one create request per name. A retry uses a fresh nonce (§8.6, `plan.md:477`). Post-create inspection verifies labels, config and `CreatedAt`. A pre-existing object is `ownership_mismatch`. Cleanup acts only on recorded ids (containers and networks) or recorded name plus nonce (volumes), on a continuity-verified daemon. Foreign and look-alike objects are untouched and reported (AC 7.3, 10.9). **Labels and names are never ownership.**
- **Limits** (`plan.md §8.9`, `plan.md:541-543`; §15 (3)). A faithful block-level clone of a Linux node or VM, or a clone of the daemon's data root taken after the sentinel existed, is not distinguishable from the original. A store rolled back from backup forgets newer obligations; their objects appear in the census as `untracked` and are never deleted. This is a **stated limit**, not a mitigated risk.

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
- The trusted path has no CLI, plugin, context or environment surface to misread (`plan.md §5.1`, `plan.md:219-221`).
- Isolation claims are measured: profile from the inspect result, limits from cgroup files, network policy by connection attempts (AC 5.6).
- Cleanup is complete and safe across repositories, because ownership is recorded id, nonce and continuity.

**Cons:**
- Isolated work needs a provisioned service identity and a Lima VM or rootless daemon (WF-008B).
- The client is hand-written and fixed to the endpoint table; a new endpoint is a reviewed change.
- A fixed profile means a new workload needs a reviewed library change.

### Option B — Fall back to `host` when the container backend is unavailable (rejected)

**Pros:** work continues when Docker is down.

**Cons:** an isolated worker runs with the operator's environment and filesystem reach. The record shows the request, not the outcome.

**Rejected** (AC 1.2, `plan.md:670`; §1 gates).

### Option C — Caller-supplied Docker flags or a tunable profile (rejected)

**Pros:** a workload can receive what it needs without a library change.

**Cons:** each flag is a possible downgrade; the verified profile cannot be stated as one fixed set; flags can come from worker or task content.

**Rejected** (AC 5.5, `plan.md:702`).

### Option D — Default bridge for `unrestricted` (rejected)

**Pros:** no network creation step.

**Cons:** every container on the default bridge shares one network, so a run's `unrestricted` network would include other runs' containers.

**Rejected** (§11: run-owned bridge, never the default bridge).

### Option E — `--internal` network for `run-local` (rejected)

**Pros:** named network with DNS; services reached by name.

**Cons:** a worker reaches daemon-host listeners through the gateway address, including the daemon's TCP API (FE E9-4).

**Rejected** (§11). The pod has no bridge and needs no host firewall rule.

### Option F — Host firewall rule on the bridge for `--internal` (rejected)

**Pros:** keeps `--internal` and its DNS.

**Cons:** depends on each host's firewall, which varies by distribution and is not proven; the rule must be installed by root.

**Rejected** (§11).

### Option G — Label-based cleanup (rejected)

**Pros:** one query finds everything a run created.

**Cons:** labels and names are writable by anyone who can create containers on the daemon. A look-alike or foreign object is deleted as if owned. Anonymous volumes carry no labels (FE E9-V).

**Rejected** (AC 7.3, 10.9). Ownership is recorded id, nonce, run, attempt, node and continuity (§8.9).

### Option H — Remote daemons or non-default contexts (rejected)

**Pros:** a shared build or CI daemon needs no local setup.

**Cons:** a remote daemon is outside the trusted base (`plan.md:70-74`). An unauthenticated TCP daemon selected by `DOCKER_HOST` is root on the daemon host.

**Rejected** (AC 5.4). A future trusted remote daemon would be a new decision.

### Option I — Docker Desktop as the autonomous runtime (rejected for autonomous)

**Pros:** easy to install; the context is set up by the GUI.

**Cons:** the engine and socket exist only while a user session runs Docker Desktop. Before login the socket is a dangling symlink (FE B7).

**Rejected for the autonomous profile** (§4, `plan.md:127`; AC 12.5). It remains a trusted-development runtime.

### Option J — Lima with the default template (rejected)

**Pros:** works without edits.

**Cons:** mounts the macOS home read-only into the VM, so a container bind mount reads `~/.ssh` and the Lima key; forwards published ports to macOS loopback (rootless; FE B2).

**Rejected.** The reference VM is created with `--mount-none` and forwards only the Docker socket (§4, `plan.md:122-124`; AC 5.8).

### Option K — Control plane inside the VM (rejected as reference)

**Pros:** hides the control plane, the store and the resolver from other macOS processes.

**Cons:** a runtime escape from a worker reaches the control plane, the store and the resolver, because they share the VM. The operator's uid can still `limactl shell` into the VM.

**Rejected as the reference.** Architecture (1), a dedicated macOS uid, is the reference (§2, §4).

### Option L — Rootful Docker on Linux with the service user in the `docker` group (accepted only on a dedicated host)

**Pros:** no VM and no rootless setup.

**Cons:** group membership is root-equivalent on the host.

**Accepted only** on a dedicated host, labelled root-equivalent (§4, `plan.md:124`). The Linux reference is rootless.

### Option M — gVisor or a custom container runtime (out of scope)

**Pros:** a stronger kernel boundary than a shared kernel.

**Cons:** a new runtime to install, verify and operate.

**Out of scope** (`plan.md:78-81`). Not ruled out for a later decision.

### Option N — Refuse `run-local` in WF-008 (not chosen; the fallback outcome)

**Pros:** nothing to prove on Linux before release.

**Cons:** no same-run service access; each project database needs another route.

**Not chosen.** The pod passed on both platforms (FE E10). It becomes the outcome when the start-up pod self-test fails (§11, AC 4.3).

### Option O — Network allowlist now (refused in WF-008)

**Pros:** cloud-connected harnesses could run with restricted egress.

**Cons:** needs an egress proxy and its own verification, which has not been done.

**Refused** (AC 4.4). Controlled egress is WF-008C.

### Option P — Docker CLI as the trusted path, with explicit `-H` and empty `--config` (rejected)

**Pros:** the documented client, with a wide feature set.

**Cons:** the CLI runs client plugins from its configuration directory even when the endpoint does not exist. A `docker` path that resolves through a symlink into an operator-writable tree is not caught by checking only the named path. An ambient context or `DOCKER_*` variable changes the endpoint without a flag. Its feature set is far larger than the endpoint table.

**Rejected** for the trusted path (`plan.md §5.1`, `plan.md:219-221`; §6, `plan.md:250`). The run path does not invoke the CLI.

### Option Q — Caller authorization as sufficient for `unrestricted` on autonomous nodes (rejected)

**Pros:** one flag unlocks the reduced profile.

**Cons:** authorization is recorded as evidence, not proof (`plan.md §5.1`). It does not establish an isolation mechanism (M7).

**Rejected** (§3, `plan.md:99`; §10.4, `plan.md:624-631`). `unrestricted` is refused on autonomous nodes regardless of authorization, and there is no bypass.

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
- On macOS with FileVault on, an unplanned reboot stops at pre-boot authentication. Availability is bounded by OS availability; this is documented, not bypassed (§15 (12)).
- A fixed profile means new workloads need a reviewed library change.
- Pod members share fate: a service is reachable by the worker and by every other pod member.
- Host verification is partial by nature. The `host` backend reports the unverified remainder and is not used for isolated work.

**Risks:**
- **Same-uid compromise.** Any untrusted process under the uid that owns the VM or the daemon can use the socket and, on rootless or rootful daemons, reach the operator's files (§2; §15 (1)). Mitigation: the autonomous profile with a dedicated service identity; a concurrent host and container run under one identity is refused. The dedicated identity is UNVERIFIED until WF-008B provisions it.
- **Linux parity is partly proven.** E9 and E10 ran on a nested Linux `dockerd` on the Desktop VM kernel; E11-A1 and A3 also ran on Lima (Ubuntu 26.04, kernel 7.0). Native Linux CI runners are mandatory (AC 10.13). Kernel-specific behaviour (AppArmor, cgroup kill) is proven only by that job.
- **Boot and login behaviour is UNVERIFIED** (§4; §15 (12)). Until verified, unattended macOS operation is documented as best-effort with a logged-in user.
- **Image-store differences.** Comparing `Id` with a manifest digest passes on one store and fails on another. Mitigation: `RepoDigests` membership plus the recorded `Id` (AC 5.3).
- **Daemon restart with unchanged identity.** The daemon ID survives a restart. Mitigation: canary-epoch continuity (§8.9); starts refused across epochs; `continuity_lost` → `unknown`.
- **Cloned or restored data root.** A faithful clone keeps the daemon ID, endpoint and sentinel. Mitigation: none. This is a stated limit (§8.9; §15 (3)).
- **Hard-stop mapping only on Docker 29.10.1.** Barriers depend on the exit mapping observed on that version; a runtime where it is not observed never yields a barrier (§8.7; §15 (5)).
- **Disk exhaustion by a worker.** Volumes and daemon storage have no hard quota on these platforms. Mitigation: hard limits where they exist and monitoring with cancellation, never claimed as prevention (AC 11.4; §15 (10)).
- **`unrestricted` is exfiltration-capable by design.** Documented, authorized and recorded (AC 4.5). It is not a protection.
- **Lima host address exposes Mac loopback services under `unrestricted`.** The address `192.168.5.2` is in the preflight list (§11). Whether the probe answers on a given host is not yet measured; any positive answer refuses.
- **Services are inside the worker's blast radius** (§11; §15 (9)). Mitigation: services hold no secrets or grants, are never shared, and never touch production data.
- **Probe results read as isolation.** Mitigation: probes are diagnostics; absence of a response is never isolation (AC 4.5).
- **Frozen controller.** A stopped or suspended controller is not dead; its tombstones and quarantined volumes are retained indefinitely (§8.7; §15 (4)).
- **Credentials and external operations outlive containers.** Container termination revokes no credential and reverses no external operation (§10.5; §15 (8)).
- **macOS pid reuse** between verification and `kill` is a stated residual (§5.2; §15 (6)).
- **Static closure inspection is not complete proof** (no dlopen tracing, no code-signature check; §5.3; §15 (2)).

**Open items** (stated in the plan as limits or UNVERIFIED; none decided here):
1. Measurement of whether `192.168.5.2` answers on the reference Lima configuration (§11).
2. Faithful clones of the daemon data root or the Linux node (§8.9 limits; stated, not decided).
3. UNVERIFIED items: `CLOCK_MONOTONIC_RAW` sleep semantics on macOS, macOS boot-session and identity API names, Lima boot autostart, FileVault (`plan.md §8.5`, §8.9, §15 (12)–(13)).

**Not specified in plan.md** (this ADR records the gap; it does not invent the design):
- How `forge-worker image build|verify` builds and pulls images without the Docker CLI or a `build`/`pull` endpoint (`plan.md:250-252`).
- The fields of build provenance (AC 5.3).
- Numeric values of the worker and helper profile: the "E5 profile" is referenced at `plan.md:564` and `plan.md:650` but not restated; AC 5.1 lists categories only.
- Which digests and images the tombstone and sandbox use beyond "the pinned image".

---

## History

- **2026-12-07, first ADR (plan revision 1).** Recorded `run-local` as an `--internal` Docker network, containers running as the workspace owner's uid, and image identity as the recorded `Id` with registry digests for pulled images. Superseded.
- **2026-12-07, E9 (Linux `dockerd` parity, `feasibility.md:293-478`).** A worker on an `--internal` network reached daemon-host listeners through the gateway (E9-4). `Id` differs from `RepoDigests` on overlay2 (E9-D). Anonymous volumes leak without `rm -v` (E9-V). `run-local` moved to the pod namespace; `--internal` was rejected; mounts restricted to `--mount`; `PortBindings` asserted empty.
- **2026-12-07, E10 (pod network namespace, `feasibility.md:480-636`).** The pod passed on Docker Desktop and Linux `dockerd`. Adopted as `run-local`. A stopped sandbox must not be restarted.
- **2026-12-07, E11 parts A and B (`feasibility.md:638-1014`).** Volume workspace (A1). The handoff helper must not let git read worker configuration (A2). PostgreSQL service non-root; worker is superuser under `trust` (A3). Daemon-scoped volumes are idempotent on name and ignore labels, so a post-create check is required (A4). Hard disk limits are tmpfs, memory-charged volumes and logs; disk volumes are monitored only (A5). Docker Desktop works only with a logged-in session (A6). Lima rootless and rootful both pass; the default Lima template mounts the macOS home, so `--mount-none` is required (B2). Restarts are detected from container state (B4). ARM64 native; amd64-only images fail closed (B5). Dedicated service uid, boot-before-login and FileVault are analysis only (B1, B6).
- **2026-12-07, design review (`specs/20261207-workspace-isolation/design-review.md`, F1–F18).** Container guarantees apply only in the autonomous profile; trusted-development runs are labelled (F1). `unrestricted` is probed (F2). Daemon ID and endpoint are bound to every resource (F5). Logs are not stored (F11). Image identity is recorded `Id` plus build provenance, and "trust on recorded build" is stated as such (F12). Services are restricted to a catalogue (F10).
- **2026-12-07, maintainer decisions after the design review (`spec.md`, deployment profiles and platforms).** Autonomous and trusted-development profiles adopted. `unrestricted` is a reduced-guarantee profile and not an approved production profile for untrusted autonomous cloud-connected workers. Controlled egress is a WF-009 prerequisite. Probes are diagnostics only.
- **2026-12-07, plan revision 2 (R1–R8, superseded).** Adopted profiles and reference runtime, fencing, daemon identity and restarts, volume workspace, services, disk, and `--mount`-only with `--pull never`, `PortBindings` assertion and `--mount-none`. Superseded P11's intent-then-confirm wording with held-resource semantics.
- **2026-12-07, second independent review (`specs/20261207-workspace-isolation/design-rereview.md`).** Counterexamples recorded: the Docker CLI executes a planted client plugin even with a nonexistent endpoint (`design-rereview.md:9-10`); a symlinked `docker` binary passes a check on the named path (`:7-8`); the lease-check wording was superseded (`:18-21`); the Lima host address reaches Mac loopback services, unmeasured (`:20-21`); the daemon ID is copyable (`:35-37`); a `needs_human` dead end with reversed `done` (`:29-34`).
- **2026-12-07, plan revision 3 (superseded by the consolidated plan).** Replaced the CLI with a stdlib client (earlier Q1, now `plan.md §6`), defined daemon continuity (earlier Q4, now `plan.md §8.9`), defined the trusted invocation boundary (earlier Q5, now `plan.md §5.1`), decided the `unrestricted` preflight refusal (`plan.md §11`), withdrew the per-start lease re-check as a safety condition (earlier Q3; `plan.md §8.2` keeps it as a liveness aid only), and restarted policy `none` with a creation-epoch check on starts. The earlier `boot_id` check on containers is replaced by the canary epoch.
- **2026-12-07, third independent review (`specs/20261207-workspace-isolation/design-review-3.md`, DR3).** Produced the maintainer decisions M1–M9 (restated as `plan.md:13-22`): obligation gates in SQLite (M1), trusted computing base and inspector (M2), runtime retirement (M3), node identity (M4), process model and quiescence (M5), closure verification (M6), autonomous capability gate (M7), credentials (M8), non-open runs (M9). M2 and M7 are reflected here: the autonomous gate refuses `unrestricted`, and authorization is necessary but never sufficient.
- **2026-12-07, consolidation (this revision).** Body rewritten to `plan.md` as the single normative source; the Failure shape section (absent in earlier revisions) added; tombstones, barriers, the canary epoch and the complete operation table adopted from `plan.md §6` and `plan.md §8`; `unrestricted` refused on autonomous nodes; the open points of plan revision 3 are closed or restated as limits (see *Open items*). Earlier decisions are historical evidence in `plan-history.md`, `design-review.md`, `design-rereview.md`, `design-review-3.md` and `feasibility.md`.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
