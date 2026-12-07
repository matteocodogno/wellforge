---
spec: 20261207
status: draft
---

# Plan: Workspace and credential isolation for unattended workers (WF-008)

Baseline: `main` at `303562b` (plugin 2.80.0). Feasibility evidence: `feasibility.md` (E1–E8 on
Docker Desktop 4.49.0 / engine 28.5.1, linux/arm64; E9 Linux classic dockerd parity — appended
by a follow-up experiment). Harness authentication evidence: `auth-research.md`.

## Decisions this plan asks the maintainer to approve

| # | Decision | Alternatives rejected | Evidence |
|---|---|---|---|
| P1 | **Workspace = independent private git checkout** created by `git init --template=<empty>` + `git fetch <source> <authorized sha>` into a run-owned directory; hooks disabled (`core.hooksPath` → empty run-owned dir), sanitized config, no remotes, no alternates, no hardlinks, only the authorized ref; the container mounts only this checkout | mounting the linked worktree (breaks git) or the common dir (exposes shared metadata and the WF-007 store); exported tree (loses normal git operations); `git clone --shared/--reference` (alternates) | E1 FEASIBLE: inode overlap 0, no hooks/helpers/rewrites/remotes, git status/add/commit/branch/log/diff work non-root inside, original `.git` and store not visible |
| P2 | **Dirty source worktree is refused** unless the caller passes `snapshot=True`, which commits the dirty state to a run-owned snapshot ref in the private checkout (never in the source repo) and records it | silently ignoring dirty state | E1 |
| P3 | **Artifact handoff = git bundle + named reports.** Commits come back as a bundle relative to the authorized base; the control plane runs `git bundle verify`, fetches into `refs/wf-quarantine/<run>/<attempt>/…` of a separate bare quarantine repo with `core.hooksPath=/dev/null` and `fetch.fsckObjects=true`, checks base ancestry, path confinement, no symlinks / `.gitmodules` / `.gitattributes` / filters, size caps, and deletes the quarantine ref on any rejection. Named report files are collected with `O_NOFOLLOW` + `dir_fd` traversal, regular files only, size-capped. Nothing is merged or pushed | patches applied by the control plane (executes no hooks but still interprets content); copying the worker's `.git` | E2 FEASIBLE (malicious bundle rejected; quarantine ref must be deleted on rejection) |
| P4 | **Credential delivery = stdin bootstrap.** A trusted bootstrap shipped in the reference image reads one JSON object `{name: value}` from stdin within a deadline, closes stdin, builds the child environment from the runner's allowlist plus the grants, refuses reserved names, and `exec`s the child. No tmpfs file (adds nothing on a read-only root fs) | Docker `-e/--env-file` (lands in `docker inspect`), secret files in the workspace, tmpfs file | E3 FEASIBLE WITH CAVEATS: no value in inspect/logs/top/cmdline/diff; the worker's own uid can read its environment (`/proc/1/environ`) — inherent: a worker can read what it is granted |
| P5 | **Credential resolver v1 sources: `env` (the trusted caller's environment) and `fd` (an inherited file descriptor / stdin hand-off from the trusted caller) only.** Keychain and command resolvers are `credential_source_unsupported` in WF-008 | OS keychain now (risk of GUI prompts on a locked keychain; `security create-keychain` alters the user's search list) | E8b: env/fd fail explicitly with distinct codes, no fallback, 0 value occurrences; keychain deliberately not run (GUI-dialog risk) |
| P6 | **Network policies:** `none` → `--network none`; `run-local` → a **pod network namespace**: a run-owned sandbox container (`--network none`, E5 profile, `--init`, `--pids-limit 16`) whose namespace the run's declared service containers and the worker join with `--network container:<recorded sandbox id>`; members talk over `127.0.0.1`; no gateway, no route, no published ports (the daemon refuses `-p/-P/--expose/--dns/--add-host` with `container:`); `unrestricted` → a run-owned non-internal bridge network, only with explicit caller authorization; `allowlist` → refused (`network_policy_unsupported`); `host` backend → only `unrestricted` with authorization. `--internal` networks are not used (E9: gateway reaches daemon-host services) | silent downgrade; `--internal` networks; the default bridge for `unrestricted` | E4 (`none`), E9 (`--internal` gap), E10 FEASIBLE on Desktop and Linux dockerd: pod members reach each other on loopback only; host, gateways, dind API, internet, other pods unreachable; joiners keep the E5 profile |
| P7 | **Container security profile (fixed, not caller-tunable):** `--user <non-root uid>:<gid>`, `--cap-drop ALL`, `--security-opt no-new-privileges`, no `--privileged`, no host PID/IPC/network namespace, `--read-only` root fs + `--tmpfs` for `/tmp` and the run `HOME` (mode 0700, size-capped), `--pids-limit`, `--memory`, `--cpus`, explicit bind mounts only (the private checkout rw; nothing else), `--init`, labels for discovery only; containers removed with `-v` | caller-supplied Docker flags | E5 FEASIBLE (CapEff 0, NoNewPrivs 1, fork bomb capped, setuid blocked, no socket) |
| P8 | **Daemon trust:** only a local daemon reached through the default local context's unix socket (`/var/run/docker.sock` on Linux, the Docker Desktop socket on macOS); `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CERT_PATH`, `DOCKER_TLS_VERIFY` and non-default contexts in the caller's environment are refused (`docker_untrusted_context`); the CLI is invoked with a constructed environment and `--config <run-owned empty dir>` so no `~/.docker/config.json` credential helper or registry auth is read | honouring arbitrary contexts | E8d/E5 prototype accepted `desktop-linux`, refused tcp/unix-override/`DOCKER_CONTEXT` |
| P9 | **Image:** a WellForge reference worker image built from a digest-pinned base (`python:3.13-slim@sha256:…`) adding git, a non-root `worker` user and the bootstrap; built locally/CI from `adapters/worker-image/Dockerfile`; identified by its image ID (content-addressed) recorded at build, verified before every run; registry digests (`RepoDigests`) used when pulled from a registry (Docker Desktop containerd store: `Id` equals the manifest digest; classic overlay2: compare `RepoDigests` — E9). No registry publication in WF-008. Project images follow a documented contract (base, tools, non-root, no credentials, digest pin, runner compatibility check: `/opt/wellforge/bootstrap` present, uid ≠ 0, no credential files in known locations) | a universal multi-language image; unpinned tags | E1/E3/E5 used digest-pinned images; Id/RepoDigests caveat |
| P10 | **Execution-backend abstraction (needs approval — WF-005 boundary):** adapters today own process launch (argv, env, cwd, network) inside `start()` (E7), so an adapter could bypass a backend. Add, beside the unchanged `RuntimeAdapter`, a small `LaunchSpec` (argv, required credential names, workdir, timeout) that an adapter can produce, and an `ExecutionBackend` protocol (`launch(spec, workspace, grants, policy, limits) → WorkerHandle`, `cancel`, `wait`, `inspect`) implemented by `HostBackend` and `ContainerBackend`; the worker library accepts only `LaunchSpec`s and never calls an adapter's `start()`. The WF-005 contract files (`interface.py`, `runtime.schema.json`, CONTRACT.md) are NOT changed; the new types live in the worker package. A test proves that a LaunchSpec-producing adapter never launches a process itself | changing `StartRequest`/`RuntimeAdapter` now; trusting adapters to honour a backend | E7 analysis |
| P11 | **Resource scopes** (see table below): Docker objects are daemon-scoped and get a name `wf-<kind>-<run8>-<nonce16>` plus labels; ownership evidence is the **object id returned by create** plus the creation nonce, recorded as a WF-007 effect intent *before* create (intended name + nonce) and confirmed *after* (id); cleanup acts only on a recorded id whose labels still carry the recorded nonce and run/attempt. Host ports are never published. The host backend acquires only run-scoped resources (workspace dir, temp dir, socket dir) and does not manage project databases or ports — the template derivation stays project tooling and the guarantee matrix states the host backend gives no I4 guarantee beyond run-scoped dirs | a repository-scoped allocator for host/daemon resources; label-based deletion | spec D2, AC-2.x |

Everything else in this plan follows from the approved spec.

## Points raised while writing the ADRs (folded into this plan)

- **Adoption after a crash between create and confirm.** An intent records the intended name
  and a 64-bit nonce *generated by the control plane before* create; if the process dies before
  the id is confirmed, recovery queries the daemon with a filter on the nonce label: exactly one
  object whose labels carry that nonce, run and attempt, and whose creation time is after the
  intent → adopted (id confirmed, recorded as `adopted`); zero → the create never happened
  (intent resolved `not_done`); more than one, or any mismatch → `ownership_mismatch`,
  `cleanup_incomplete`, `needs_human` — never deletion. The nonce is unguessable and recorded
  before the object exists, which is what distinguishes it from a run-id label (spec D6: no
  deletion by name or run-id label alone).
- **Reserved grant names** extended: anything that redirects or reconfigures the harness or the
  runner — `PATH`, `LD_*`, `DYLD_*`, `PYTHON*`, `HTTP(S)_PROXY`/`NO_PROXY`/`ALL_PROXY` (any
  case), `DOCKER_*`, `GIT_*`, `SSH_*`, `HOME`, `TMPDIR`, `*_BASE_URL` (e.g.
  `ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL`), `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `NODE_OPTIONS`,
  `BASH_ENV`, `ENV` — are refused (`grant_reserved`); the runner sets the run-owned `HOME`,
  `CLAUDE_CONFIG_DIR` and `CODEX_HOME` itself (tmpfs, 0700). Whether each harness honours those
  relocation variables is verified in T6 with a harmless local run (no API call); UNVERIFIED
  until then.
- **Capabilities:** the "documented minimum" (AC-5.1) is the empty set — E5 ran with
  `CapEff 0`; any addition needs a recorded reason.
- **Image user vs `--user`:** the container runs with the workspace owner's uid:gid (Linux bind
  ownership); the image's `worker` user only provides a passwd entry and a home skeleton;
  verified in T6 that `--user` overrides it and stays non-root (uid 0 refused at negotiation).
- **`run-local`** uses the pod namespace (P6); negotiation checks that the daemon supports
  `--network container:` joins and the Linux CI job proves the isolation by connection attempts;
  otherwise refused (`network_policy_unsupported`).
- **E9 results (Linux classic dockerd via docker:dind, overlay2)** change the design:
  - `--internal` networks are NOT run-local: a worker reaches any daemon-host service bound to
    `0.0.0.0` through the network's gateway IP (dind API and a test listener were reachable;
    Docker Desktop hid this). P6 revised to the **pod network namespace**, proven by E10 on both
    daemons. Pod caveats: every member can reach every service port in its pod (services are
    run-owned, so this is intended); if the sandbox restarts, members keep the old loopback-only
    namespace and a split is silent — the backend treats a sandbox that is not running as a
    failed run (cancel + cleanup), never restarts it; teardown removes every member by recorded
    id (no network/veth objects exist); sandbox `--pids-limit 16` (4 broke `docker exec` on
    Linux).
  - Image identity: require the pinned digest in `RepoDigests`, record the resolved `Id`, and
    require each container's `.Image` to equal that `Id`; reject an empty `RepoDigests` for
    pulled images (overlay2 `Id` ≠ manifest digest; containerd store equal). Locally built
    reference images are identified by `Id` alone, recorded at build.
  - Mounts with `--mount type=bind,src=…,dst=…` only (`-v` on a missing path silently creates
    it as root); bind ownership is numeric and verbatim (no remapping) — the worker runs with
    the workspace owner's uid:gid.
  - Anonymous volumes carry no labels: record volume names from `.Mounts` after create and
    remove containers with `rm -fv`; images must declare no `VOLUME` (checked at verify).
  - Assert empty `PortBindings`/`docker port` for every run container.
  - dind runs on the Desktop VM kernel: kernel-specific behaviour (AppArmor, cgroup kill) is
    proven only by the Linux CI job.

## Architecture

```
wellforge-plugin/scripts/
├── forge-worker.py              # thin CLI → forgeworker API, JSON out, exit codes
└── forgeworker/
    ├── __init__.py              # public API, API_VERSION
    ├── errors.py                # WorkerError(code, message, detail) — closed code set
    ├── fs.py                    # owner-only dirs, O_NOFOLLOW/dir_fd helpers, ownership + symlink checks (US-8)
    ├── timeouts.py              # bounded subprocess runner (no TTY, stdin=/dev/null, hard timeout, process group)
    ├── policy.py                # backends, network policies, guarantee matrix as data, capability negotiation (I5)
    ├── credentials.py           # grants, resolver (env, fd), reserved names, redaction helper (best effort)
    ├── workspace.py             # private checkout (P1, P2), sanitized config, authorized revision binding
    ├── handoff.py               # bundle verify + quarantine import, report collection (P3)
    ├── docker.py                # daemon trust (P8), image verify (P9), constructed docker CLI env, create/run/kill/inspect/rm
    ├── resources.py             # resource kinds/scopes, intents → create → confirm via forgerun (P11)
    ├── backends/
    │   ├── base.py              # LaunchSpec, ExecutionBackend, WorkerHandle (P10)
    │   ├── host.py              # trusted host backend: constructed env, own session/process group, run marker
    │   └── container.py         # Docker backend: profile (P7), network (P6), bootstrap stdin (P4)
    ├── cancel.py                # staged cancellation (US-7) and termination verification
    ├── cleanup.py               # owned-only, idempotent, artifacts-first cleanup (I7)
    └── run.py                   # orchestration of one attempt: prepare → acquire → launch → wait/cancel → handoff → cleanup
adapters/worker-image/
├── Dockerfile                   # FROM python:3.13-slim@sha256:… ; git; user worker; /opt/wellforge/bootstrap
└── bootstrap.py                 # stdin JSON → env → exec (P4); stdin deadline; reserved names refused
```

Standard library only on the control plane (subprocess calls to `git` and `docker` with list
arguments, constructed environments, `stdin=DEVNULL` unless delivering grants, hard timeouts).
The control plane imports `forgerun` (WF-007) for run/attempt binding, leases and effect
intents; it never opens the WF-007 store from inside a worker (the store is not mounted).

### Run lifecycle (one attempt)

1. **Bind** — the trusted caller passes `run_id`, `task_id`, the WF-007 lease `holder`/`token`
   for a `claimed` attempt, the source repository path, the authorized commit id, the backend,
   the network policy (+ authorization flag for `unrestricted`), resource limits, grants
   (`{name: source}`), declared service containers (image + non-secret env + healthcheck) and the
   required outputs. Capability negotiation (`policy.py`) refuses anything the backend cannot
   enforce (I5) before any side effect.
2. **Resolve credentials** — each grant resolved by its source with a timeout; failure →
   distinct error naming grant and source, nothing launched (I9).
3. **Prepare workspace** — run-owned directory tree under the WF-008 runs root (owner-only, see
   Data model); private checkout of the authorized commit; dirty-source refusal or snapshot;
   forbidden secret-file scan (existing plugin patterns; `.env.example`-style placeholders
   allowed); symlink escape scan.
4. **Acquire resources** — for each resource: WF-007 effect intent (kind, scope, intended name,
   nonce) → native create → confirm with the returned id; order: network, services, worker
   container (container backend) or process (host backend).
5. **Launch** — the backend starts the `LaunchSpec`; grants are written to the bootstrap's stdin
   (container) or placed into the constructed child environment (host); the WF-007 execution is
   bound (`bind_execution`).
6. **Wait / heartbeat / cancel** — the caller renews the lease; cancellation follows the staged
   protocol (below).
7. **Handoff** — after the worker exits (or after verified termination on cancel), collect the
   bundle and named reports into the run-owned handoff directory and validate (P3); record
   accepted refs.
8. **Cleanup** — only after required outputs are collected (or explicitly declared absent with
   the reason); owned-only, idempotent, per-resource outcome recorded; then `complete` the
   attempt in WF-007.

### Staged cancellation (US-7)

States recorded as WF-007 facts: `cancel_requested` → `termination_signalled` (container:
`docker kill <id>`; host: `killpg(SIGTERM)`, grace, `killpg(SIGKILL)`) →
`termination_verified` (container: `docker inspect <id>` shows not running / gone; host: no
process in the group and no process carrying the run marker in its environment, scanned via
`ps -E`/`/proc` where readable) → effects reconciled (WF-007 recover semantics) → cleanup.
Killing the `docker run` client does not stop the container (feasibility), so the backend
always runs containers detached and cancels by id. An unverified termination (e.g. a host child
that called `setsid` and escaped the group, or a daemon that does not answer) leaves the
attempt unresolved: resources are not released (I6), the run is reported `needs_human` with the
evidence (I8).

## Data model

- **Runs root:** `<git-common-dir>/wellforge/worker-runs/<run_id>/<attempt_id>/` (0700, owner,
  symlink-checked with `O_NOFOLLOW`/`dir_fd`): `workspace/` (private checkout), `home/` (host
  backend's run HOME), `tmp/`, `sock/`, `handoff/`, `quarantine.git/`. It sits beside, not
  inside, the WF-007 `run-state/` directory and is never mounted into a container except
  `workspace/`. Outside git: `.forge/state/worker-runs/…` with the same self-excluding rule as
  WF-007's fallback. (Placing the runs root under the common dir keeps it out of every work tree
  and shared by worktrees; the container never sees the common dir itself.)
- **WF-007 records (no schema change):** effect intents/confirmations for every resource
  (`kind`, `scope`, `name`, `nonce`, `id` on confirm), cancellation state facts, grant names and
  sources (never values), image id/digest, policy and backend, verification provenance. Uses
  the existing `record_effect_intent` / `confirm_effect` / `record_fact` APIs.

### Resource scopes

| Resource | Scope | Identity | Acquisition = reservation | Released when |
|---|---|---|---|---|
| runs-root dirs, workspace, tmp, sock, handoff | run | path under the runs root | `mkdir` (O_EXCL semantics), owner check | cleanup after handoff |
| private checkout ref/snapshot | run | refs inside the private checkout | created there | with the workspace |
| quarantine refs | repository (quarantine repo is per attempt) | `refs/wf-quarantine/<run>/<attempt>/…` | fetch | deleted on rejection; kept until the caller consumes them |
| pod sandbox container (`run-local`) / bridge network (`unrestricted`) | daemon | id from `create` + nonce label | create succeeds (names are daemon-unique) | cleanup by recorded id |
| service container | daemon | id from `create` + nonce label | create succeeds | cleanup by recorded id (`rm -fv`) |
| worker container | daemon | id from `create` + nonce label | create succeeds | cleanup by recorded id after verified termination |
| host process group | host | pgid + run marker | spawn | verified termination |
| host ports | host | — | **never acquired** (no published ports) | — |

Cross-repository safety: daemon-scoped names carry a 64-bit random nonce, so two repositories
sharing a daemon cannot collide; ownership is the recorded id, never the name.

## API contracts (`forgeworker`)

```python
negotiate(backend, network, *, unrestricted_authorized=False, trusted_host=False) -> Capabilities  # raises unsupported_*
prepare(run, *, source_repo, commit, snapshot=False, required_outputs=[...]) -> Workspace
resolve(grants: {name: Source}) -> ResolvedGrants        # values held in memory only; repr redacted
start(run, workspace, launch: LaunchSpec, *, backend, network, limits, services=[], grants) -> WorkerHandle
wait(handle, timeout) -> ExitInfo
cancel(handle, *, grace_s) -> CancelReport               # staged states, verified or not
handoff(run, handle) -> HandoffReport                    # accepted refs, collected files, rejections
cleanup(run, *, force_without_artifacts=False) -> CleanupReport   # per-resource outcomes
doctor() -> {docker: ..., image: ..., context: ..., git: ..., platform_limits: [...]}
```

`run` carries `run_id`, `task_id`, `holder`, `token` (WF-007 lease); every mutating step checks
the lease through WF-007 (fencing). Error codes (closed set): `backend_unavailable`,
`docker_untrusted_context`, `image_unverified`, `network_policy_unsupported`,
`unrestricted_not_authorized`, `host_not_trusted`, `credential_unavailable`,
`credential_locked`, `credential_timeout`, `credential_source_unsupported`, `grant_reserved`,
`workspace_dirty`, `workspace_secret_file`, `workspace_symlink_escape`, `revision_unauthorized`,
`handoff_rejected`, `required_output_missing`, `termination_unverified`, `ownership_mismatch`,
`cleanup_incomplete`, `fs_unsafe_path`, `timeout`, `grant_not_declared` (a grant outside `LaunchSpec.required_credential_names`), `unrestricted_unsafe_host`, `disk_quota_exceeded`, `ownership_mismatch`, plus WF-007's lease/idempotency codes.

CLI `forge-worker.py`: `doctor`, `negotiate`, `prepare`, `start`, `wait`, `cancel`, `handoff`,
`cleanup`, `image build|verify`; grants passed as `--grant NAME=env:VAR` or `--grant NAME=fd:N`
(never values on the command line); exit codes 0 ok / 1 refused / 2 usage / 3 backend or store
unavailable.

## Guarantee matrix

As in the spec (Threat model). The implementation encodes it as data in `policy.py`; `doctor`
prints it; tests assert each "yes" by behaviour and each "no" is stated, not claimed.

## Test strategy

Two layers, both mandatory where they apply:
- **Unit/integration (no Docker):** `forgeworker-*.test.py` — fs hardening, resolver, grants,
  workspace, handoff validation, negotiation, cancellation state machine, cleanup ownership,
  host backend, CLI ≡ API, crash injection (WF-007 driver pattern).
- **Docker integration (`forgeworker-docker.test.py`):** real containers; **mandatory in CI**
  (Linux runner, a dedicated `worker-isolation` job that fails — never skips — if Docker is
  missing); locally runs when Docker is available and prints "SKIPPED: not a verification"
  otherwise. Records provenance (OS, kernel, Docker version, storage driver, context, image
  id/digest, Python, SQLite, `PYTHONDONTWRITEBYTECODE` state). Runs with bytecode writing on.

### Invariant → tests

| Invariant | Positive | Negative | Adversarial |
|---|---|---|---|
| I1 | granted name visible in the child | ungranted host variable (synthetic) absent; host HOME/SSH_AUTH_SOCK/git helper/`~/.docker`/MCP config absent | grant of `PATH`/`LD_PRELOAD`/`HTTP_PROXY`/`DOCKER_HOST`/`GIT_*` refused; grant from task content refused |
| I2 | — | synthetic value absent from argv, `docker inspect`, logs, WF-007 store, exports, CLI output, error messages | resolver failures, timeouts and crashes mid-delivery leak nothing (grep every artifact) |
| I3 | worker reads/writes its workspace | other run's workspace, common dir, WF-007 store, host HOME not visible | worker tries `/proc` of other run, mounts, docker socket, `host.docker.internal` reachability, symlink planted in workspace pointing out |
| I4 | two concurrent runs each get their network/services/containers | forced name collision → second create fails, nothing shared | two repositories on one daemon; misleadingly named foreign objects |
| I5 | supported combos launch | `allowlist`, `run-local` on host, `none` on host, missing Docker, untrusted context, unverified image → refused, nothing launched | env tampering (`DOCKER_HOST`), image tag swap |
| I6 | verified termination releases | unverified termination blocks release | host child escaping via `setsid`; killed `docker run` client; daemon timeout |
| I7 | cleanup removes all owned resources (0, 1, 20, 21, 100+) | foreign/look-alike resources untouched; refuses before required outputs collected | crash mid-cleanup converges; repeated cleanup is a no-op |
| I8 | — | every uncertain path reports `termination_unverified` / `cleanup_incomplete` / `needs_human` | — |
| I9 | no-TTY runs complete | missing/locked/hanging source → distinct error, no fallback, no launch | resolver that never returns → `credential_timeout` within bound |

Every spec AC maps to at least one row above or to a named test in the per-AC table appended to
`tasks.md`.

## Risks

| Risk | Early check / mitigation |
|---|---|
| Docker Desktop vs Linux dockerd differences (digest check, networking, ownership) | E9 dind parity before ADR; CI Linux job mandatory |
| Bind-mount uid/permission mismatch on Linux | run the worker with the invoking user's uid:gid on Linux; E9 checks it |
| Harness inside the image (Claude Code / Codex CLIs) not available in a slim image | WF-008 proves isolation with a test harness (python) and documents the project-image contract; packaging real CLIs into an image is a follow-up |
| `run-local` reliability (embedded DNS, internal networks) | E4/E9; refuse if a check fails at negotiation (probe) |
| Host backend escapees (`setsid`) | detection by run marker scan; never claimed as isolation |
| macOS Keychain sources | unsupported in v1 (P5) |
| Runs-root under the common dir grows | cleanup + `doctor` reports orphaned attempts |

## Security

**YES** — the feature is a security boundary. owasp-reviewer pass beside QE; independent
adversarial design review before this plan is submitted (spec "Design review gate").

## ADRs (written with this plan)

1. `20261207-private-checkout-workspace.md` — P1–P3 (workspace + handoff).
2. `20261207-credential-delivery-and-resolver.md` — P4, P5, I1/I2/I9, unattended semantics,
   supported harness credentials.
3. `20261207-container-backend-profile.md` — P6–P9, P11 (network, profile, daemon trust, image,
   resource scopes, guarantee matrix).
4. `20261207-execution-backend-abstraction.md` — P10 (proposed; WF-005 boundary).

## Implementation order (for /wellforge:tasks, after approval)

T1 fs + timeouts + errors → T2 policy/negotiation + guarantee matrix → T3 credentials/resolver
→ T4 workspace (private checkout) → T5 handoff → T6 docker trust + image build/verify + worker
image → T7 resources (intents/ownership) → T8 backends (base, host, container) → T9 cancel →
T10 cleanup → T11 run orchestration + CLI → T12 Docker integration suite + CI job → T13
distribution (deterministic layer, Codex) → T14 docs, ADR pins, Groma, skill text → T15 closing.

## Design review response (2026-12-07) — see `design-review.md`

Proposed changes; items marked **[M]** change the approved spec or the guarantee matrix and need
the maintainer's decision before this plan can be approved. Every finding is either addressed
by a design change or recorded as a stated limitation — none is dismissed.

| F | Response |
|---|---|
| F1 **[M]** | Threat model and matrix corrected: any untrusted process running with the operator's uid — including every `host`-backend run — is inside the attack surface of the container backend (Docker socket, toolchain dirs, SSH agent socket, `docker` group on Linux). Proposal: (a) the `host` backend's I1 cell becomes "environment variables only — the worker can read every file the operator's uid can read"; (b) **container guarantees are claimed only when no untrusted process runs with the control plane's uid**: the control plane refuses to start a `container` run while a `host` run is active under the same uid on the same host, and vice versa (recorded mutual exclusion in the run-state store, host-scoped via a lock file in the runs root); (c) the control plane invokes absolute, ownership-checked binaries (`git`, `docker`, `python3` must resolve to paths whose every directory component is not writable by the operator's uid, else `backend_unavailable` with an actionable message — on this Mac `/opt/homebrew/bin` would fail and must be fixed by provisioning, e.g. root-owned install or a dedicated service user), passes `-H unix://<socket>` explicitly and `lstat`-checks the socket's directory chain. A dedicated service uid for the control plane is documented as the recommended deployment (provisioning, not built here). |
| F2 **[M]** | Matrix corrected: `unrestricted` gives no I3 guarantee for services reachable on the network and no protection from ambient network credentials. Negotiation for `unrestricted` probes the bridge gateway (Docker API ports 2375/2376, the daemon's own TCP listeners from `docker info`), `host.docker.internal`, and link-local metadata (169.254.169.254, fd00:ec2::254) and **refuses** if any answers (`unrestricted_unsafe_host`). The spec states plainly that the strong columns (`none`, `run-local`) do not cover cloud-harness workloads; egress allowlisting through a filtering proxy is the follow-up that would. |
| F3 | Before `start`, the control plane re-checks the lease with a safety margin (remaining lease ≥ max start latency); any `stale_lease`/`lease_expired` after a create triggers an immediate `rm -fv <returned id>` and an `ownership_mismatch` record. The adoption verifier answers `not_done` only if the holder is provably dead (holder pid + process start time + host id recorded with the intent; on another host or pid alive/unknown → `unknown` → `needs_human`). Cleanup re-sweeps every recorded nonce. Client-side create timeout → `unknown`, never `not_done`. |
| F4 | Resources are modelled as WF-007 effects whose intent is "this object exists until verified removed": the intent is recorded before create and **confirmed `done` only after verified removal** (or `not_done` if it never existed). Until then the effect is `intended`, so WF-007's existing `claim` gate (unresolved effects block a new attempt) and `complete` gate enforce I6/I7 — no WF-007 change. Creation success is recorded as a fenced fact-free journal detail inside the effect's evidence on removal. |
| F5 | Every resource records the daemon `ID` (`docker info --format {{.ID}}`) and the socket path; every negative observation (`not found`) requires the current daemon `ID` to match, otherwise `unknown`. Trust check and use go through the same explicit `-H unix://<path>`; contexts are not consulted at all. |
| F6 **[M]** | AC-6.4 amended: provisioning fetches the authorized commit by sha only, which ignores the source's uncommitted state by construction; the dirty check and the snapshot option are dropped (no git command that reads the source worktree runs). Every git command against the source runs with `-c core.fsmonitor=false -c core.hooksPath=/dev/null -c protocol.file.allow=always` and a constructed environment (`GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0`, `GIT_ASKPASS=/bin/false`); repo-local config of the source is treated as untrusted. |
| F7 **[M]** | Runs root moves out of the repository: `$XDG_STATE_HOME/wellforge/worker-runs/<repo-id>/…` (macOS: `~/Library/Application Support/wellforge/worker-runs/…`), owner-only, never under `.git`. The worker's workspace is a **per-run Docker volume** (not a host bind mount) for the `container` backend: the private checkout is created and the handoff collected by short-lived **trusted helper containers** (pinned helper image, no network, no grants) that mount the volume, so no worker-written `.git` or file is ever interpreted on the host. Disk: the worker volume's growth is watched; above a configured threshold the worker is cancelled (`disk_quota_exceeded`); the WF-007 store's disk is reported in `doctor` (a hard quota needs filesystem support — documented limitation on overlay2/Docker Desktop). |
| F8 | Handoff runs in the trusted helper container: it produces (a) a bundle of commits reachable from the worker's branch and not from the base, (b) a binary diff of uncommitted changes, (c) the declared report files — written to an output volume as regular files; the host then copies them with `O_NOFOLLOW|O_NONBLOCK`, regular-file and size checks. Quarantine is repository-scoped under the runs root, seeded from the **source** (authorized base), never from the private checkout; accepted refs and their consumption are recorded as WF-007 effects so cleanup cannot delete unconsumed accepted work. AC-6.3 becomes satisfiable. |
| F9 | Host termination: record (pid, start time) pairs; a canary process with a known marker is spawned in the group and must be observed by the scan, otherwise `termination_unverified` (on this Mac `ps eww` hides environments → host verification reports `termination_unverified` unless the group is empty by pgid and no recorded pid with matching start time survives); on Linux, a cgroup v2 per run when delegated, else the same rule. Markers are not trusted as ownership (forgeable). |
| F10 **[M]** | A separate, documented **service profile**: services may run as their image's user (including root) inside the pod with `no-new-privileges`, `cap-drop ALL` + a per-service minimal `cap-add` set from a reviewed catalogue (e.g. postgres: CHOWN, SETUID, SETGID, FOWNER, DAC_OVERRIDE), read-only root where the image allows, anonymous volumes allowed and recorded; services are declared only by the trusted caller from a catalogue of digest-pinned images, never from repository files; database services use loopback-trust authentication inside the pod (e.g. `POSTGRES_HOST_AUTH_METHOD=trust`, reachable only by pod members) so no service password is needed or appears in `docker inspect`. |
| F11 | `--log-driver none` for worker and services (output streamed via attach into run-owned owner-only files with a size cap); `--pull never`; containers created from `sha256:<recorded Id>`. |
| F12 **[M]** | AC-5.3 wording: the reference image is built from a digest-pinned base with pinned package versions; its identity is the `Id` recorded at build together with build provenance (Dockerfile hash, base digest, package versions); verification = recorded `Id` + provenance check ("trust on recorded build", stated as such); registry `RepoDigests` apply only to pulled images. Reproducible builds are a follow-up. |
| F13 | A per-attempt advisory lock (`flock` on a descriptor in the attempt directory, held for the duration of cancel/handoff/cleanup) serializes control-plane operations on one attempt. |
| F14 | Cancellation states are recorded through fenced effects (a `cancel` effect intent per attempt, confirmed when termination is verified); after lease expiry, cancel/cleanup run only through WF-007 `recover` (which owns reconciliation) or a human `resolve` — the worker library exposes a recovery-side `reconcile_attempt()` used by `recover`'s probe/verifier, never a fenced-out write. No new `FACT_KINDS`. |
| F15 | Grants must be a subset of `LaunchSpec.required_credential_names` (allowlist); the denylist remains as defence in depth with the reviewer's additions. |
| F16 | Control plane sets `RLIMIT_CORE=0` (and on Linux `PR_SET_DUMPABLE=0` via ctypes if available); the bootstrap runs as `/usr/local/bin/python3 -I -S /opt/wellforge/bootstrap.py` from the image (never from the workspace). Docker Desktop host logs are grepped for the synthetic secret in the test suite. |
| F17 | ADR bodies are rewritten (not only appended) after the maintainer's decisions; AC-2.4 is either amended (host backend does not manage project ports/DBs) **[M]** or implemented — proposal: amend, since the host backend makes no isolation claim. |
| F18 | Source path must be absolute and is passed as `file://<realpath>`; `--` before positional arguments; sha validated `^[0-9a-f]{40}$|^[0-9a-f]{64}$`; git environment as in F6. |

Acceptance criteria to amend **[M]** (unverifiable as written): AC-12.3 "locked store" (no v1
source can be locked — the code `credential_locked` is reserved for future sources and tested via
a mock source), AC-3.9 (no harness in the image — prove env-only auth compatibility with a
documented harness invocation inside a project image in a follow-up; WF-008 tests a stand-in),
AC-4.2 ("only loopback is configured; unconfigured kernel tunnel devices may exist"),
AC-1.2/AC-5.4 (trust = explicit socket path + ownership chain + recorded daemon ID, not
"local"), AC-7.2/AC-10.7 on macOS (host termination may be reported unverified — by design),
AC-12.5 macOS rows (no CI on macOS: manual verification checklist), AC-9.3 (tripwire, stated as
such).

## Plan revision 2 (2026-12-07) — after E11, the maintainer's decisions and the design review

This section supersedes earlier plan text where they differ. Evidence: feasibility.md E1–E11
(part A: volumes, helpers, run-local PostgreSQL, ownership, disk, non-interactive; part B: macOS
Apple Silicon with Lima), design-review.md.

### R1 Deployment profiles and the reference configuration (new ADR `20261207-reference-deployment.md`)

- **Trusted development** (operator's account; `host` backend and/or any local container
  runtime incl. Docker Desktop): no claim that untrusted host processes cannot tamper with the
  control plane; the guarantee matrix's container columns do not apply in full.
- **Autonomous isolated** (the only profile for unattended untrusted workers):
  - a dedicated service identity (`_wellforge` on macOS, a system user on Linux) created at
    provisioning by an administrator; it owns the control-plane installation (a copy of the
    plugin scripts and a pinned interpreter), its state directory (runs root, quarantine), the
    repository clones it works on (the WF-007 store therefore lives in a service-owned common
    dir) and the container runtime; no untrusted workload ever runs under it;
  - **protected paths:** before every run `doctor`/negotiation `lstat`-checks the executable,
    configuration, state and runtime-socket paths and every parent directory: owned by the
    service identity or root, not group/other-writable; any failure → `backend_unavailable`
    with the offending path — no package manager or root install mandated;
  - **macOS reference = architecture (1)**: a native macOS control plane running as the service
    user drives isolated workers inside a **Lima ≥ 2.2 VM owned by the service user**
    (`vz`, **rootless Docker**, created with `--mount-none`, started at boot by Lima's
    `autostart --condition=boot --user _wellforge` LaunchDaemon installed once at provisioning);
    the control plane reaches the VM's Docker socket (`srw-------`, owner-only directories) with
    an explicit `-H unix://…`. Rationale (E11-B3): only a different macOS uid is an OS-enforced
    boundary; architecture (2) (control plane inside the VM) places the WF-007 store and the
    credential resolver inside the blast radius of the workers' daemon. Rootless is preferred:
    the daemon is not root in the guest and an `--internal` gateway did not reach VM listeners
    (E11-B2), while cpu/memory/pids limits are enforced via systemd delegation.
  - **Linux reference:** the control plane as the service user with that user's **rootless
    Docker** (systemd user service with linger) — the same separation without a VM; rootful
    Docker with the service user in the `docker` group is accepted only on a dedicated host
    (root-equivalent, stated).
  - **Docker Desktop** is a trusted-development runtime only: its engine starts in the GUI
    session (E11-A6/B7) and cannot be assumed before login.
  - **Availability vs OS security:** with FileVault on, an unattended reboot stops at pre-boot
    authentication; WellForge availability is then bounded by OS availability — documented, never
    bypassed. Service installation, boot recovery and real-harness verification are WF-009
    prerequisites before the macOS autonomous profile is production-ready.
- **Platform compatibility matrix** (E11-B): native macOS execution VERIFIED (no isolation by
  design); Docker Desktop VERIFIED logged-in only, NOT SUPPORTED pre-login; Lima rootless
  VERIFIED with `--mount-none` (PARTIAL as shipped: `$HOME` mounted read-only → `~/.ssh`
  visible); Lima rootful VERIFIED; no-TTY VERIFIED; no-GUI/boot-before-login UNVERIFIED
  (needs provisioning, WF-009); dedicated service identity UNVERIFIED (provisioning); runtime
  restart/recovery PARTIAL (R3); non-interactive credential provisioning PARTIAL (R6); arm64
  images VERIFIED (amd64-only images fail closed with `exec format error`).

### R2 External-operation fencing (I10; F3, F4, F5) — "attempt operation lock + seal" (new ADR `20261207-external-operation-fencing.md`)

No WF-007 contract change. Per attempt, under the runs root (service-owned, 0700):
`ops.lock` (a file locked with `flock`), `seal` (written once, fsynced) and `ops.journal`
(append-only, fsynced lines `{op, resource, nonce, daemon_id, started_at, outcome}`; a `sent` line is written immediately before the request is written to the Docker socket, so a `started` entry without `sent` proves the call never reached the daemon — see the fencing ADR).

1. **Every external operation** on run resources (create/start/kill/rm of containers,
   volumes, networks; helper runs) executes as: WF-007 effect intent (short transaction,
   lease checked) → acquire `ops.lock` (bounded timeout) → **under the lock**: refuse if `seal`
   exists; re-read the WF-007 lease read-only and refuse unless it is held by this
   holder/token with at least a safety margin left; append `started` to the journal (fsync) →
   perform the Docker call with a bounded timeout → append the outcome (`ok` with the
   returned id, `failed`, or `unknown` on timeout/crash ambiguity) → release the lock → WF-007
   confirmation (short transaction). No SQLite transaction is held during a Docker call.
2. **Held-resource semantics (F4):** a resource effect is the claim "this object exists until
   verified removed"; it is confirmed `done` only after verified removal (or `not_done` if the
   journal and the daemon prove it never existed). Until then it is `intended`, so WF-007's
   existing `claim` gate refuses a new attempt and `complete` refuses to finish.
3. **Recovery (fenced-out path):** WF-007 `recover` calls the worker library's probe/verifier.
   The verifier acquires `ops.lock` (timeout → `unknown` → `needs_human`), writes `seal`
   (fsync) — from this moment no controller can perform any external operation for that attempt,
   because every operation checks the seal under the same lock — then reconciles every
   journaled or intended resource: against the **recorded daemon ID and endpoint** (mismatch or
   daemon unavailable → `unknown`), by recorded id, else by nonce label (exactly one object with
   that nonce, run and attempt created after the intent → adopted; zero with a journal
   `started` and no outcome → `unknown` unless the daemon is the recorded one and the journal
   shows the call never reached it); removes what exists (`rm -fv`, verified); answers
   `done/not_done` only when every resource is verified removed or never created, otherwise
   `unknown`. Reassignment (task `ready`) therefore happens only after the seal and full
   verification.
4. **Pauses and crashes:** a controller paused while holding the lock blocks recovery until the
   lock timeout → `unknown` → `needs_human` (never reassignment); a crash releases the lock
   (kernel) and leaves a `started` entry without outcome → `unknown` until reconciled; a
   controller that resumes after the seal refuses its operation (seal check) and any id it
   still holds is reported, not used.
5. **Scope:** all controllers of an attempt run on one host under the service identity (the lock
   is a local file); multi-host control is unsupported (stated). Deterministic adversarial
   tests: delayed create, delayed start, expired lease during a call, uncertain Docker
   responses (an injected Docker client with scripted delays/timeouts/lost replies), surviving
   containers, seal races — no timing-based assertions (barriers as in WF-007's driver).

### R3 Daemon identity, endpoint binding and runtime restarts (F5, E11-B4)

Every resource records the endpoint path and daemon ID; trust checks, provisioning, inspection,
cancellation and cleanup use that one explicit endpoint (`-H unix://…`, empty `--config`, no
contexts, no ambient `DOCKER_*`). The daemon ID is continuity evidence, not authentication. A
VM or daemon restart keeps the daemon ID (E11-B4) — restarts are detected from container
state (`State.StartedAt` later than recorded, `Exited (255)`); containers never use a restart
policy. A container found exited after a runtime restart is verified terminated (its processes
cannot survive the restart); a daemon that is unavailable or whose ID changed yields `unknown`,
never verified termination.

### R4 Workspace and handoff (P1–P3 revised by E11-A1/A2)

- Workspace = a run-owned **Docker volume** with a nonce name; `docker volume create` on an
  existing name is idempotent and ignores labels (E11-A4), so after create the backend
  inspects labels and `CreatedAt` and refuses a pre-existing volume (`ownership_mismatch`).
- The authorized commit is exported on the host as a `git bundle` with the hardened git
  environment (F6/F18; verified not to execute planted fsmonitor/filters/hooks) and given to a
  **trusted provisioning helper** container (digest-pinned, no network, no grants, cap-drop ALL
  except a CHOWN-only one-shot step that chowns the fresh volume to the fixed worker uid:gid
  10001:10001; image `VOLUME`s shadowed by tmpfs) which initializes the private checkout in the
  volume.
- **Handoff helper:** git configuration in the worker's repository is never read by git — the
  E2/F6 flags were insufficient (`filter.*`, `diff.external`, alternates still fired, E11-A2).
  The helper copies loose/packed objects as bytes (hex-name regex, size caps) and the worker
  ref as text into its own git dir, builds the bundle and a binary diff of uncommitted changes
  there, and writes declared report files as regular files after plain-file checks; gitfiles,
  alternates, symlinked refs and oversize objects are refused. The host collects outputs with
  `O_NOFOLLOW|O_NONBLOCK`, regular-file and size checks, and verifies the bundle in a
  quarantine repository seeded from the **source**; the quarantine ref is deleted on rejection;
  accepted refs and their consumption are WF-007 effects (cleanup cannot drop unconsumed work).
  The handoff helper starts only after the worker's termination is verified.

### R5 Services (P-service profile, F10, E11-A3)

Catalogue of trusted, digest-pinned service images selected by the trusted caller only. Default
service profile: the image's non-root user (PostgreSQL `--user 70:70`, no `--cap-add` needed),
cap-drop ALL, no-new-privileges, joins the run's pod namespace, no published ports, anonymous
volumes recorded from `.Mounts` and removed with `rm -fv`, `--log-driver none`. PostgreSQL
`trust` authentication only for disposable run-owned test databases with synthetic or explicitly
authorized disposable data; the worker is then a database superuser and `COPY … PROGRAM` executes
inside the service container (E11-A3) — the service is inside the run's untrusted blast radius:
no grants, no credentials, no Docker access, never shared across runs, never connected to
production databases.

### R6 Credentials in the autonomous profile (B6)

v1 sources stay `env` and `fd` (P5). In the autonomous profile the trusted caller (WF-009 or an
operator) supplies values per run from a non-interactive source it controls; the plan records
the tension honestly: a provisioning-time credential the service must use unattended has to be
stored somewhere the service can read without a human — options (OS keychain item readable
non-interactively by the service user; a root/service-owned 0600 file; an external secret
manager reached with a machine identity) are evaluated in WF-009, not built here; none weakens
OS protections or persists plaintext in WellForge's own state.

### R7 Disk (A5)

Hard limits where enforced: read-only root filesystem (no writable-layer growth), tmpfs mounts
with `size=` (charged to `--memory`), optional tmpfs-backed workspace volumes with `o=size=` (a
hard quota, memory-charged — for small repositories), logs `--log-driver none` (or `local` with
`max-size`/`max-file`). Disk-backed workspace volumes and the daemon's storage have **no hard
quota** on these platforms (`--storage-opt size=` silently ignored on Docker Desktop, refused on
overlay2 without xfs+pquota) — they are monitored by periodic usage checks with cancellation
on threshold, documented as monitoring that can overshoot (hundreds of MiB for a burst writer),
never as prevention.

### R8 Other changes from E11

`--mount` only (never `-v`); assert empty `PortBindings` for every run container (rootless
Lima forwards published ports to the macOS loopback, E11-B2); image `VOLUME`s shadowed or
refused; never `docker run -it`; all `limactl`/`docker` calls non-interactive with timeouts;
`--pull never`, create from `sha256:<recorded Id>`.

### Revised acceptance criteria (exact text and rationale)

| AC | Revised text | Rationale |
|---|---|---|
| AC-1.2 | An isolated request selects `container` only in the autonomous profile with a verified protected-path chain, an explicit endpoint whose daemon ID is recorded, and every required capability; otherwise it fails with a distinct error and nothing is launched — never a fallback to `host`. | F1, F5: trust is bound to the endpoint used and to the deployment profile, not to "local". |
| AC-1.3 | (add) `host` execution is available only in the trusted-development profile and is refused while the same identity runs autonomous isolated work; its guarantees are environment construction only. | F1. |
| AC-2.4 | The host backend does not manage project databases or ports and makes no I4 claim for them; preset derivation stays project tooling (documented). | P11/F17: the host backend claims no isolation. |
| AC-2.6 | Every resource is an effect intent recorded before acquisition and confirmed only after verified removal (or proven non-existence); creation is journaled under the attempt operation lock (R2). | F4: a live resource must block reassignment. |
| AC-2.7 | An expired lease never permits reassignment until the attempt is sealed and every resource and pending operation is reconciled (R2). | F3, I10. |
| AC-3.9 | The stdin bootstrap and env-only authentication are verified with a stand-in harness in WF-008; actual unattended authentication and execution of Claude Code and Codex inside a project worker image are verified before WF-009 rollout (blocking prerequisite). | Reviewer: no harness in the reference image; maintainer: the requirement stays. |
| AC-4.2 | `none` and `run-local` are verified by effective-reachability tests (positive controls succeed, every forbidden destination incl. host, gateways, daemon endpoints, metadata, other runs and the internet fails); interface enumeration is supporting evidence only. | Kernel tunnel devices exist; reachability is the property. |
| AC-4.3 | `run-local` = pod network namespace (E10, E11-A3/B2); refused when negotiation cannot establish it. | E9 (`--internal` reaches the daemon host). |
| AC-4.5 | `unrestricted` is a reduced-guarantee profile requiring explicit authorization; probes of gateway/metadata/daemon endpoints run as a preflight: a positive response refuses the run (`unrestricted_unsafe_host`), but the absence of responses is never taken as isolation; it is not an approved production profile for untrusted autonomous cloud-connected workers; controlled egress is a mandatory WF-009 prerequisite. | F2, maintainer decision. |
| AC-5.3 | The reference image's identity is the image `Id` recorded at build plus build provenance (Dockerfile hash, base digest, pinned package versions); verification checks both ("trust on recorded build"); reproducible builds are a separate follow-up; pulled images additionally require the pinned digest in `RepoDigests`. | F12. |
| AC-5.4 | Daemon trust = explicit endpoint path + protected ownership chain + recorded daemon ID continuity; ambient contexts and `DOCKER_*` variables are never consulted. | F5. |
| AC-6.1 | Workspace = run-owned Docker volume with a private checkout created by a trusted helper (R4). | F7, E11-A1. |
| AC-6.3 | Required outputs (commits, uncommitted diff, declared reports) are produced by the handoff helper without git reading worker configuration (R4) and collected before cleanup; otherwise cleanup refuses. | F8, E11-A2. |
| AC-6.4 | Provisioning uses an explicitly authorized committed revision only; uncommitted changes in the source are intentionally excluded; no dirty check or snapshot (no git command reads the source worktree). | F6. |
| AC-7.1 | (add) Cancellation states are recorded through fenced effects; after lease expiry cancellation and cleanup run only through WF-007 recovery or a human resolve (R2). | F14. |
| AC-7.2 | Host termination: recorded (pid, start time) pairs and a canary; on macOS, where process environments may be unreadable, an unverified termination is reported as such and blocks cleanup and reassignment. | F9, maintainer. |
| AC-9.3 | The "adapter never launches" test is a tripwire (detection), not proof of prevention; prevention rests on the backend owning launch. | Reviewer, maintainer. |
| AC-10.13 | Mandatory real-Docker suite on Linux CI (rootless and rootful where available); a macOS verification checklist (Lima rootless, `--mount-none`) recorded per release until macOS CI exists. | Platform requirements. |
| AC-12.3 | Negative tests for unavailable, locked, expired and interactive-only sources run through injected resolver behaviour (mock sources), since v1 sources cannot naturally enter every state. | Reviewer, maintainer. |
| AC-12.5 | The isolated backend never depends on Docker Desktop being up before login; in the autonomous profile the runtime is a boot-started service (Lima LaunchDaemon on macOS, systemd on Linux) installed at provisioning (WF-009). | B1/B7. |
| (new) AC-2.8 | Daemon-scoped objects are created with unique nonce names and verified after create (labels, CreatedAt); a pre-existing object is `ownership_mismatch`. | E11-A4. |
| (new) AC-5.8 | Lima VMs used by the backend are created with `--mount-none`; the backend verifies no host directory is mounted into the VM. | E11-B2. |
| (new) AC-7.6 | Runtime restarts are detected from container state, containers never have a restart policy, and an unavailable or changed daemon yields `unknown`, never verified termination. | E11-B4, F5. |
| (new) AC-11.4 | Disk: hard limits (read-only root, tmpfs sizes, optional tmpfs-backed volume, log driver) are distinguished from monitoring (disk-backed volumes); no prevention of disk exhaustion is claimed where only monitoring exists. | A5, maintainer. |

No invariant is removed or weakened; I1, I3 and the matrix are corrected to state what is
actually enforced.

### Remaining verification before implementation approval

An independent reviewer re-examines F1–F5 against this revision (requested by the maintainer).

## Response to the second review (proposed, 2026-12-07) — see `design-rereview.md`

| Item | Proposed change | Needs maintainer decision |
|---|---|---|
| Docker CLI plugins, symlinked binaries, `sent` line, attach | **Replace the Docker CLI with a minimal stdlib Docker Engine API client** over the explicit unix socket (`http.client` on an `AF_UNIX` socket): no plugins or CLI config executed; the control plane writes each request itself, so `sent` is journaled immediately before the socket write; attach/start/stdin are explicit API calls whose fencing is designed per call (below). | yes (design) |
| Closure of trusted code (F1) | `doctor`/negotiation verify the **closure**: `realpath` of every executable and of its interpreter/exec-path/library trees (Python stdlib + the control plane's package dir, git exec-path, Lima install tree incl. `share/lima`, the LaunchDaemon's `ProgramArguments`), each component owned by root or the service identity and not writable by others; the service's repository clone (`.git`, incl. the WF-007 store) and runs root are in the protected set. | yes (install ownership: root-owned *or* service-owned, both accepted if not operator-writable) |
| Operator account (F1) | Autonomous machines: the operator account that can reach the machine must not run untrusted code with admin rights — either a non-admin operator account, or no untrusted host/agent work on that machine. Stated as a deployment precondition, checked where possible (`doctor` reports admin group membership of the operator who installed). | yes |
| Request channel (F1) | WF-008's "trusted caller" = a process running as the service identity. How operators submit runs, grants and `unrestricted` authorizations to it (authentication, authorization policy, no `NOPASSWD sudo` / group-writable spool) is designed in WF-009 and is a prerequisite of the autonomous profile. | yes (confirm it is WF-009) |
| Quarantine parsing (F1) | Bundle verification and `fsck` run in the handoff helper container; the host imports only pack data that passed there, with `fetch.fsckObjects` again — residual risk of git's pack parser on the host stated. | no |
| F2 text | ADR contradictions fixed; Mac loopback services via Lima's host address named explicitly; I1 qualified for `unrestricted`; metadata probes documented as a non-exhaustive denylist used only to refuse. | no |
| Start / stdin / attach (F3) | Under `ops.lock`: `create` → attach (hijacked stream) → `start` → write the grants JSON → close stdin, all bounded; release the lock; output streaming continues outside the lock (reading is not an external effect); `kill`/`rm` take the lock briefly. | no |
| Lock identity (F3) | After `flock`, compare `fstat` with `stat` of the path (retry on mismatch); lock/seal/journal never removed before the task is terminal and cleanup done; seal written with file + directory fsync (`F_FULLFSYNC` on macOS). | no |
| Fenced operation set (F3) | Every daemon-side operation (create/start/attach-write/kill/rm/cp/exec/volume ops) and the host-side quarantine import go through the fence. | no |
| Timeouts (F3) | Stated together: max normal lock hold (bounded helper run) < verifier lock-acquire timeout < WF-007 `probe_timeout_s` (raised for the WF-008 verifier); the verifier never acts after its deadline (checks a deadline before sealing and before each removal). | no |
| Lock holder (F3) | The lock holder records pid + process start time + host id in the journal; recovery on the same host may terminate a recorded holder (same identity) and verify its exit before sealing. | no |
| Multi-host (F3) | Attempts record the host id; operations and recovery from another host are refused (`wrong_host`). Two Macs = two independent hosts, each with its own runtime; an attempt never moves between hosts. | no |
| Session probe (F3) | WF-008 provides the WF-007 session probe: container state via the API (running → active; exited/removed on the recorded daemon → ended/not_found; daemon unavailable or ID/boot mismatch → unknown). | no |
| `done` semantics and human resolve (F4) | **WF-007 change proposed:** resource effects get a reserved `kind` prefix (`resource:`), and (1) a human `resolve` cannot decide a resource effect — only the WF-008 verifier can (after seal + verified removal); (2) `recover` re-scans `needs_human` tasks that still have unresolved resource effects and retries verification (liveness after daemon/VM restarts); (3) administrative task end and run close refuse while resource effects are unresolved, so a live container can never be left orphaned; an operator-runnable `reconcile_attempt` (seal → verify → remove) is the way out. | **yes — WF-007 contract change** |
| Accepted refs (F4) | Not modelled as attempt effects: accepted refs are recorded in a repository-scoped quarantine registry with retention independent of the attempt; attempt cleanup never touches it; `complete` is not blocked. | no |
| Recovery acts (F4) | WF-007 docs amended: with the WF-008 verifier, recovery may seal, kill and remove run resources (never resume, never dispatch). | yes (part of the WF-007 change) |
| Daemon continuity (F5) | Record daemon ID + guest `boot_id` + a per-daemon sentinel volume with a nonce created at first use; any mismatch → `unknown`; a `start` refuses if the recorded `boot_id` changed since `create` (no resuming across restarts). | no |

## Scope note (proposed)

WF-008 has grown from "strengthen worktree preflight" into a security subsystem. Proposed
decomposition, keeping every approved requirement:
- **WF-008** — the isolation mechanisms and their verification: worker library + thin CLI,
  stdlib Docker API client, container backend (profiles, pod networking, endpoint/daemon
  continuity), private volume workspace + helpers, credential delivery + resolver, external-
  operation fencing (incl. the WF-007 change above), host backend for trusted development,
  `doctor` closure checks, Linux CI (rootless + rootful) and a macOS Lima verification
  checklist.
- **WF-008b** (or part of WF-009) — the autonomous deployment profile: service-identity
  provisioning on macOS/Linux, protected install, Lima boot autostart, the operator→service
  request channel with authentication and grant authorization, non-interactive credential
  provisioning, boot recovery, real-harness verification, controlled egress.

## Plan revision 3 (2026-12-07) — maintainer decisions D1–D9 after the second review

Supersedes earlier plan text where they differ. Scope: **WF-008 — Workspace and Worker
Isolation** (D8). WF-008B (autonomous deployment) and WF-008C (controlled egress) are separate
provisional features; their items below are requirements handed over, not built here.

### Q1 Minimal Docker Engine API client (D1) — `forgeworker/dockerapi.py`

- Standard library only: `socket.AF_UNIX` + `http.client` (a `UnixHTTPConnection` subclass);
  explicit socket path validated by the closure check (Q6); `GET /_ping` and `/version`
  negotiate an API version inside a supported range (pinned minimum, e.g. 1.43) — outside it
  → `backend_unavailable`.
- Only the endpoints WF-008 needs: `_ping`, `version`, `info`, `containers/create`,
  `containers/{id}/attach` (hijacked), `containers/{id}/start`, `containers/{id}/kill`,
  `containers/{id}/wait`, `containers/{id}/json`, `containers/{id}` DELETE (`v=1&force=1`),
  `containers/json` (label filter), `volumes/create|{name}|DELETE|prune-free list`,
  `images/{ref}/json`. No build, pull, exec-into-worker or general SDK surface (image build is a
  provisioning step outside the trusted run path).
- Bounded everything: connect/read timeouts per call; response bodies capped (e.g. 1 MiB JSON,
  strict `json.loads` with depth limit); unexpected status → distinct error; no redirects; no
  environment, contexts, config files or plugins consulted.
- **Journal semantics (conservative):** for every potentially mutating request the control plane
  appends `may_execute` (fsync) **before** the request bytes are written; after a response,
  `outcome=ok|error` with the status; on timeout/reset/partial response `outcome=unknown`. A
  write that succeeded is not evidence of execution; an error or missing response is not evidence
  of non-execution. Reconciliation treats `may_execute` without a conclusive outcome as "may
  have happened" — resolved only by inspecting the daemon (Q4), never by assumption.

### Q2 Managed-resource obligations — WF-007 contract amendment v1→v2 (D5) (new ADR `20261207-managed-resource-obligations.md`)

Ordinary effects (`effects` table, states `intended|done|not_done|unknown`) are unchanged.
A new, separate concept: a **resource obligation** — "this run resource may exist and must be
verified released before the attempt's task can be reassigned or its run closed".

- **Schema v2 (forward-only migration, `PRAGMA user_version` 1→2, transactional, safe against
  concurrent openers as in WF-007):** new table `resource_obligations(obligation_id PK,
  run_id, task_id, attempt_id, node_id, daemon_id, endpoint, kind, scope, nonce, object_id NULL,
  state CHECK IN ('open','held','released','never_created','unknown'), evidence, opened_at,
  updated_at)` + journal events `obligation.opened|held|released|never_created|unknown`; replay
  handlers; append-only journal unchanged. No existing row is rewritten; v1 stores gain an empty
  table. Older clients refuse a v2 store (`schema_unsupported`) — existing WF-007 rule.
- **Lifecycle** (complete transition table; anything else is `invalid_transition`; only the
  trusted verification API performs any of them):

  | from \ to | held | released | never_created | unknown |
  |---|---|---|---|---|
  | `open` (recorded before any mutating request) | create response observed with an object id, or inspection finds the nonce object | — (must be observed first) | verified absent on the recorded daemon with continuity intact and no `may_execute` lacking a conclusive outcome | inspection inconclusive (daemon unavailable, continuity lost, `may_execute` unresolved) |
  | `held` | — | removal verified on the recorded daemon with continuity intact | — | inspection inconclusive |
  | `unknown` | inspection finds the object | removal verified (object previously held or found) | verified absent, continuity intact, no unresolved `may_execute` | (re-verification inconclusive: stays, journal records the attempt) |
  | `released`, `never_created` | terminal | terminal | terminal | terminal |

- **Who may change state:** only the trusted verification API (`forgerun.obligations.verify(...)`
  called by the WF-008 library with a verification record: daemon id, endpoint, node id,
  inspection result, journal position). Human `resolve` **cannot** set any obligation state; a
  human may only *authorize* reconciliation (`reconcile_attempt(..., authorized_by=…)`), which
  then performs the verification.
- **Gates (all inside the existing WF-007 transactions):**
  - `claim` refuses while any obligation of the task (any attempt) is not `released` or
    `never_created` (`resource_obligation_open`);
  - `complete` refuses while the attempt has non-terminal obligations;
  - lease release on recovery is not performed while obligations are non-terminal (the lease
    record is kept as evidence; the task stays in `recovery_required`/`needs_human`);
  - human `resolve` to `ready`, administrative task end and run close (`close_run`,
    `resolve(run, closed)`) refuse while non-terminal obligations exist
    (`resource_obligation_open`) — nothing can be orphaned;
  - `recover` scans `needs_human` tasks **and** terminal tasks / closed runs that still have
    non-terminal obligations, and invokes the WF-008 verifier for them (liveness after daemon/VM
    restarts; no human presence needed).
- **Operations:** `reconcile_attempt(run_id, attempt_id, authorized_by, request_id)` — explicit,
  authorized, mutating (seal → verify → remove → record), callable by WF-009 automatically;
  `inspect_attempt(...)` and `doctor` — read-only, never mutate.
- **Legacy:** v1 stores have no obligations; runs closed before v2 cannot have WF-008 resources
  (WF-008 ships with v2). `doctor --obligations` lists non-terminal obligations across runs,
  including closed ones, for reconciliation.
- Documented semantic change: with the WF-008 verifier, recovery may seal, kill and remove run
  resources (never resume, never dispatch).

### Q3 External-operation fencing, per operation (D6) — fencing ADR updated

Per attempt (service-owned runs root, directory 0700, protected chain): `ops.lock` (created once,
never unlinked or replaced while the attempt has non-terminal obligations; after `flock`, the
holder compares `fstat` of the descriptor with `stat` of the path and of the parent directory
and refuses on mismatch), `seal` (written once with file + directory fsync, `F_FULLFSYNC` on
macOS), `ops.journal` (append-only, fsync per line; holder pid + process start time + node id
recorded per acquisition).

| Operation | Under `ops.lock` | Checks before the request | Journal | Notes |
|---|---|---|---|---|
| open obligation | no (WF-007 txn) | lease (WF-007) | — | before any mutation |
| volume create, helper/sandbox/service/worker create | yes | no seal; lease held by holder/token with margin ≥ T_op; node id; daemon id + continuity (Q4) | `may_execute` → outcome | names carry nonce; verify labels/CreatedAt after create |
| **credential bootstrap**: attach (stdin+stdout/stderr) → start → write grants JSON → close stdin | yes, one bounded hold ≤ T_boot | as above + container's recorded `boot_id` equals current | `may_execute(start)` → outcome; `grants_written` (names only) | credentials are written only inside this hold, after the seal check; after release no credential is ever sent again |
| output streaming (read from the attach stream opened above) | **no** | — | — | reading is not an external effect; lasts for the worker's lifetime |
| kill / stop | yes (short) | no seal **or** caller is the sealing verifier | `may_execute` → outcome | |
| remove container/volume, helper runs for handoff | yes | as for create, or sealing verifier | `may_execute` → outcome | handoff helper only after verified termination |
| inspect / list / wait | no | — | — | read-only |

- **No lifetime hold:** the lock is held only for bounded steps (T_op for single calls, T_boot for
  the bootstrap); cancellation and recovery therefore never wait on a running worker.
- **Stale controllers:** every mutating request and every credential write happens under the lock
  after the seal check; once recovery has sealed, a resumed controller cannot mutate or send
  credentials. A controller that was mid-hold when it paused keeps the lock; recovery waits up to
  T_v, then answers `unknown` and **may terminate the recorded holder** (same node, same identity;
  verified by pid + start time) and retry — never proceeds while a holder may act.
- **Timeouts aligned:** T_op, T_boot < T_v (verifier lock wait) < WF-007 `probe_timeout_s` used
  for the WF-008 verifier; the verifier re-checks its own deadline before sealing and before
  each removal and stops acting after it.
- **Timed-out operations:** a `may_execute` without conclusive outcome keeps the obligation
  `unknown`; the next verification inspects the daemon; reassignment is concluded safe only when
  every obligation is `released`/`never_created` on the recorded daemon with continuity intact —
  never from a disconnect or from current invisibility alone.
- **Restart policies** are never set; a container is never started unless its creation
  `boot_id` equals the daemon's current one and a fresh lease-valid authorization holds the lock
  (otherwise it is removed, not started).

### Q4 Node and daemon continuity (D7, F5)

- **Node identity:** a durable `node-id` (random UUID) created at provisioning in the protected
  state directory; recorded on every run, attempt, obligation and journal entry; every
  operation and every recovery refuses when the current node id differs (`wrong_node`). Two
  Macs are two nodes with separate stores and runtimes; no shared/synchronized SQLite; an
  attempt never moves between nodes (WF-016 for migration).
- **Daemon continuity evidence:** daemon `ID` (from `info`), the endpoint path, a per-daemon
  **sentinel volume** created at first use (name and label carry a random nonce recorded in the
  node's state), and the guest `boot_id` (read through a tiny read-only helper container at
  negotiation, recorded per resource). Interpretation: same ID + sentinel present + same boot_id →
  continuity; same ID + sentinel present + new boot_id → legitimate restart (containers not
  running are terminated; none is restarted); sentinel missing or ID changed or endpoint changed →
  replacement / loss of continuity → `unknown` for every obligation (never verified release).

### Q5 Trusted invocation boundary (D4)

The trusted caller is a process running as the control-plane identity on the node; WF-008's CLI
and library refuse to run as root and, in the autonomous profile, refuse unless the effective uid
is the configured service identity. Grants and `unrestricted` require a caller-side
authorization record (who authorized, when, scope) that WF-008 records but does not treat as
proof — authentication/authorization of remote requests is WF-009/WF-010; until they exist, the
autonomous production profile is unavailable. No privileged interface is exposed (no listening
socket; CLI and library only).

### Q6 Doctor and capability checks (D2 verification part)

`doctor` (read-only) verifies the closure: `realpath` targets and every parent of the Python
interpreter and its stdlib/imported package dirs, the control-plane package, git and its
`--exec-path`, Lima binaries and `share/lima`, LaunchDaemon/systemd unit definitions when
present, the Docker socket path and its parents, the runs root and repository `.git`; reports
owner/mode per component; no Docker CLI is used at all (Q1). Provisioning to make it pass is
WF-008B.

### AC → deliverable

| AC | WF-008 | WF-008B | WF-008C | WF-009/010 | Note |
|---|---|---|---|---|---|
| AC-1.1–1.4 | ✓ | | | | autonomous profile check enforced, provisioning in 008B |
| AC-2.1–2.8 | ✓ | | | | |
| AC-3.1–3.8 | ✓ | | | | |
| AC-3.9 | stand-in harness | real harness unattended auth ✓ (release gate) | | | |
| AC-4.1–4.3, 4.6, 4.7 | ✓ | | | | |
| AC-4.4 (allowlist) | refusal ✓ | | enforcement ✓ | | |
| AC-4.5 (unrestricted) | classification + preflight refusal ✓ | | production approval gate ✓ | | |
| AC-4.8 | ✓ (docs) | | ✓ (egress docs) | | |
| AC-5.1–5.8 | ✓ | | | | image build/provenance tooling ✓ in 008; registry publication later |
| AC-6.1–6.5 | ✓ | | | | |
| AC-7.1–7.6 | ✓ | | | | |
| AC-8.1–8.2 | ✓ | | | | |
| AC-9.1–9.3 | ✓ | | | | |
| AC-10.1–10.14 | ✓ (Linux CI mandatory + macOS Apple Silicon backend verification on Lima/Docker Desktop) | | | | |
| AC-11.1–11.4 | ✓ | | | | |
| AC-12.1–12.4 | ✓ | | | | |
| AC-12.5 | `doctor` + fail-closed ✓ | boot-started runtime ✓ | | | |
| AC-12.6 | | ✓ | | ✓ | |
| D2 provisioning | verification only | ✓ | | | |
| D4 remote channel | boundary ✓ | | | ✓ | |
| D5 WF-007 v2 | ✓ | | | automatic reconcile invocation ✓ (009) | |

Dependencies: WF-008B and WF-008C depend on WF-008's library; WF-009 depends on WF-008 (and on
008B/008C for the autonomous cloud profile); release gate as in the spec.

### Deterministic adversarial regression tests (D9) — each also mapped to I1–I10

- stale controller: delayed create, delayed start, delayed credential write, all after the seal
  → refused; mid-hold pause → recovery waits, terminates the recorded holder, then proceeds.
- delayed Docker operations: an injected API server (a stdlib Unix-socket fake daemon in the test
  suite) that executes but withholds the response, responds late, resets mid-response, executes
  twice-retried requests → obligations `unknown` until inspection; no reassignment.
- credential-bootstrap races: seal during bootstrap; kill during bootstrap; second bootstrap
  attempt; verifying no credential bytes after release.
- daemon replacement: changed ID, missing sentinel, changed endpoint, restored/cloned data root
  (same ID, missing sentinel nonce) → `unknown`, never release.
- lock-file replacement: unlink/replace `ops.lock` or its directory while held → `fstat/stat`
  mismatch refusal; never two holders.
- human bypass: `resolve(ready)`, admin end, `close_run`, `resolve(run, closed)` with open
  obligations → refused; human cannot set obligation states; `reconcile_attempt` performs the
  real verification.
- wrong node: operations and recovery with another node id → refused.
- no release or reassignment while an earlier controller or worker may still act — asserted
  across all of the above with the injected fake daemon and real Docker (Linux CI, macOS Lima).

### Revision 3 — closures of points raised while updating the ADRs

- **Q1 endpoints:** add `networks/create`, `networks/{id}` (inspect), `networks/{id}` DELETE for
  the run-owned bridge used only by `unrestricted`; nothing else.
- **Dangling `may_execute`:** a `may_execute` without conclusive outcome is resolved only after
  (a) the issuing controller is verified gone (recorded pid + start time on this node) or the
  lock is held by the verifier and (b) a settle window `T_settle` (default 2 × T_op) has elapsed
  since the entry — the daemon may still process a request whose connection was cut; then the
  object is inspected on the recorded daemon with continuity intact: create → found ⇒ `held`,
  absent ⇒ `never_created`; start/kill/remove → the observed state decides. `T_settle` is a
  stated assumption (an unbounded daemon backlog would violate it), documented in the fencing ADR.
- **Faithful data-root clone** (same daemon ID, same sentinel nonce) is not detectable by the
  continuity evidence; it requires an actor in the trusted computing base (host administrator /
  provisioning) — stated as a limitation, not claimed.
- **`unrestricted` preflight** probe list adds Lima's host address (192.168.5.2) and documents
  that it maps to the Mac's loopback services; probes stay a refusal-only diagnostic.
- **Durability:** journal lines and the seal use `fsync` and, on macOS, `F_FULLFSYNC`.
- **Default timeouts (configurable, validated ordering at start-up):** T_op = 30 s, T_boot = 30 s,
  T_v = 90 s, WF-008 verifier `probe_timeout_s` = 300 s, T_settle = 60 s; the WF-008 verifier is
  registered with WF-007 recovery using that probe timeout.
