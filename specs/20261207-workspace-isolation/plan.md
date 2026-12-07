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
`cleanup_incomplete`, `fs_unsafe_path`, `timeout`, plus WF-007's lease/idempotency codes.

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
