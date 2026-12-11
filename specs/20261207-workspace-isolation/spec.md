---
id: 20261207
slug: workspace-isolation
status: done
done: 2026-12-09
approved: 2026-12-07
approved_by: maintainer (subject to the clarifications incorporated below)
rigor: production
created: 2026-12-07
---

# Workspace and worker isolation (WF-008)

## Problem

WellForge isolates parallel work at the level of the **checkout** only. A git worktree gives an
agent its own files, and the templates derive a per-worktree database name, port and compose
project from `sha256(checkout path)` (`docs/adr/20260920-per-worktree-databases.md`), but
everything else a worker can reach is shared: the user's environment and credentials, `HOME`,
SSH agent, credential helpers, MCP configuration, the network, the Docker daemon, the shared git
metadata — and, since WF-007, the canonical run-state store under the git common directory.
Secrets are copied on purpose: the `worktree-isolation` skill relies on `.worktreeinclude`,
which in every template lists `.env`, `.env.local`, `.env.*` and `.mise.local.toml`, and states
that the copy "adds no exposure" (`skills/worktree-isolation/SKILL.md:158-166`). That is
acceptable for an interactive session the user is watching; it is not acceptable for an
unattended worker that runs model-generated actions.

There is no cleanup or cancellation code (the "prune" step exists only as prose), no network
policy, no way to give a worker a bounded set of credentials (`StartRequest` has no env or
network field, `adapters/runtime/wellforge_harness/interface.py:98-107`), no container runner,
and the per-checkout resource key can collide (`base + hash mod 1000` ports; two clones both
resolve as "primary"). WF-007 records which worktree a run used but fences only store
operations; a stale worker can still touch files, branches and services (PLAN.md:997-998), and
WF-007 deferred descriptor-based filesystem hardening and stronger worker isolation here
(`specs/20261206-durable-run-state/decisions.md`, "Deferred follow-ups").

WF-008 builds the isolation layer that WF-009's scheduler will consume: a workspace and worker
library with a thin CLI that provisions a run-owned workspace and resources, launches a worker
with an explicitly constructed environment, an explicit network policy and enforced resource
limits, cancels it with verified termination, and cleans up only what the run demonstrably owns
— with a trusted host backend that is never presented as a security boundary and a Docker
backend that is the first isolated one.

## Identities and terms

| Term | Meaning |
|---|---|
| run, task, attempt | as in WF-007 (`run_id`, `task_id`, `attempt_id`); a worker executes one attempt |
| worker | the process tree (host) or container (Docker) that executes one attempt |
| backend | how a worker is launched: `host` (trusted, no isolation claim) or `container` (isolated) |
| workspace | the run-owned file tree the worker sees; for `container`, a private representation that does not expose the original git common directory |
| resource | anything the run acquires: workspace, branch, temp dir, socket, network, container, database, service container, port reservation |
| resource identity | a stable identity with a stated **scope** (run, repository, host, Docker daemon) and ownership evidence recorded before use |
| grant | an explicit, caller-supplied permission for the worker to receive one named credential |
| network policy | `none`, `run-local`, `allowlist`, `unrestricted` |
| artifact handoff | the contract by which a worker's outputs (commits, patches, reports, evidence) leave the workspace before cleanup |

## Threat model

**Assets:** credentials granted to a run; credentials and configuration of the operator's host
(HOME, SSH agent, git credential helpers, cloud/MCP configuration, secret-manager sessions); the
original repository and its shared git metadata (common dir, refs, hooks, config); the canonical
WF-007 store; other runs' workspaces, credentials, processes, services and artifacts; host
resources (ports, Docker daemon, disk); the integrity of the artifacts accepted back.

**Untrusted:** the worker and everything it runs (model-generated actions, the harness inside
it); repository contents (code, scripts, hooks, `.gitattributes`, configuration files,
dependencies); worker-produced output and artifacts; other workers.

**Trusted computing base:** the control plane (the WF-008 library and CLI and the trusted
caller that invokes them — WF-009 or an operator), the credential resolver, the trusted
operator, the host administrator, the kernel, and the Docker daemon with its trusted local
context.

**Unattended execution (maintainer requirement, 2026-12-07):** routine execution happens with no
human at the host — no TTY, no active GUI session, possibly a locked login keychain. A credential
source that needs interaction (Keychain unlock, password or GUI dialog, interactive sudo, SSH
passphrase, browser login, interactive Docker authorization, manual refresh) is unavailable by
definition, and the attacker-relevant failure modes are a hang, an unsafe fallback (another
source, inherited host environment, unrestricted policy) and a value leaking into an error
message — all treated as violations. Initial provisioning and explicit human governance
decisions may involve a human; routine execution may not.

**Out of scope (no protection claimed):** a malicious or compromised host administrator, Docker
daemon or kernel; container escape via kernel or runtime vulnerabilities; side channels;
disclosure of a credential the worker was intentionally granted; exfiltration over a network
the policy allows.

### Deployment profiles and platforms (maintainer decisions 2026-12-07, after the design review)

- **Trusted development execution** — limited guarantees: the operator's own account; the
  `host` backend and/or a container runtime; no claim that untrusted host processes cannot
  tamper with the control plane.
- **Autonomous isolated execution** — the profile for unattended untrusted workers: a
  **dedicated trusted control-plane identity** (a service user) or an equivalent OS-enforced
  separation (e.g. a dedicated Linux VM), with **no untrusted host workloads under that
  identity**; the control plane's executables, configuration and container-runtime socket
  paths — including every parent directory — are not modifiable by untrusted principals;
  no particular package manager or root installation is mandated if equivalent separation is
  achieved. Concurrent host and container runs under one identity are refused (necessary,
  not sufficient).
- **Platforms:** macOS Apple Silicon (Mac Studio, Mac mini — already used as remote unattended
  execution machines) and Linux are first-class host platforms. Native trusted macOS execution
  is preserved; isolated Linux container workers on macOS run through a compatible container
  runtime (no separate Linux machine); Docker is not mandatory for interactive or trusted
  modes; the architecture is not tied to Docker Desktop or a specific virtualization product
  (Docker Desktop is not assumed available before login; Lima ≥ 2.2 is a candidate for
  start-at-boot). The reference configuration — (1) a native macOS control plane driving
  isolated container workers, or (2) control plane and workers inside a dedicated Linux VM on
  the Mac — is chosen by an ADR. Operating-system availability (e.g. FileVault pre-boot
  authentication) is distinguished from WellForge availability and documented honestly;
  OS security is never weakened. Service installation, complete unattended boot recovery and
  autonomous real-harness verification are WF-009 deliverables and mandatory prerequisites
  before the macOS autonomous profile is declared production-ready.
- **Controlled egress:** `unrestricted` is a reduced-guarantee profile and is **not approved as
  the production isolation profile for untrusted autonomous cloud-connected workers**;
  connectivity probes are diagnostics, never an isolation boundary. Controlled egress (a
  follow-up evaluating existing networking/proxy primitives, preventing bypass via host
  services, daemon endpoints, other runs, private networks, cloud metadata, IPv4/IPv6 and DNS)
  is a **mandatory prerequisite for enabling autonomous cloud-harness execution under WF-009**.

### Guarantee matrix (what each backend and policy enforces)

| Property | `host` (trusted) | `container`, network `none` | `container`, `run-local` | `container`, `unrestricted` |
|---|---|---|---|---|
| explicit environment, no inherited host credentials (I1, I2 delivery) | environment variables only — the worker can read every file and socket the operator's uid can | yes, in the autonomous profile | yes, in the autonomous profile | environment only; ambient network credentials (metadata services, host services) are NOT excluded |
| filesystem isolation from host HOME, original git metadata, WF-007 store, other runs (I3) | **no** | yes | yes | yes |
| process isolation from other runs (I3) | **no** (same-user processes can inspect each other) | yes | yes | yes |
| no access to other runs' services (I3) | **no** | yes | yes (own pod namespace only) | **not guaranteed** — anything reachable on the network, incl. daemon/host endpoints, is reachable |
| no outbound network / no exfiltration path | **no** | yes | no external route; run-owned services only | **no** — external services reachable, exfiltration possible |
| resource limits (CPU, memory, PIDs) | no | yes | yes | yes |
| verified termination on cancel (I6) | process group; escapees detected and reported, not guaranteed | yes (container) | yes | yes |

Container columns hold only in the **autonomous isolated profile** (dedicated control-plane
identity, no untrusted processes under it). `allowlist` is not supported in WF-008 (refused). `run-local` is implemented only if the plan's
feasibility check shows it reliable with native Docker networking; otherwise it is refused.

## Security and lifecycle invariants (to be proven by tests)

- **I1 (credential inheritance and delivery)** The runner delivers no credential to a worker
  unless a trusted caller granted it for that run, and the worker inherits none from the host
  environment, `HOME`, SSH agent, credential helpers, MCP, cloud configuration or the image. This
  is a guarantee about what the runner delivers; it is not a claim that repository contents or
  external dependencies contain no secrets.
- **I2 (control-plane non-persistence)** The trusted delivery mechanism and the control plane
  never place credential values in command-line arguments, logs, traces, the WF-007 store,
  exports or container configuration/metadata. This does not cover an untrusted worker after it
  received an authorized credential: such a worker can disclose it through its output,
  artifacts or network access. Worker output and artifacts are treated as untrusted and
  potentially secret-bearing: the control plane stores them only in run-owned locations with
  owner-only permissions, never echoes them into its own logs or traces, and may apply
  best-effort redaction of granted values — documented as not a guarantee (encoded, split or
  transformed values evade it).
- **I3 (isolation, per backend and policy)** As stated by the guarantee matrix: the `container`
  backend isolates the worker's filesystem and processes from other runs, the original git
  metadata, the canonical WF-007 store and the host's credentials; network reachability is
  governed separately by the policy. `unrestricted` network access never implies protection
  against reaching external services or exfiltration. The `host` backend isolates nothing.
- **I4 (resource exclusivity)** No mutable, private or exclusively reserved resource is shared
  between concurrent runs within the scope where it actually lives (run, repository, host,
  Docker daemon). Explicitly permitted immutable or read-only shared resources (e.g. a
  digest-pinned image, read-only tool caches if the plan allows them) are acceptable and
  listed.
- **I5** A requested isolation property that the backend cannot enforce is refused, never
  silently downgraded; the host backend never claims isolation.
- **I6** No resource is released or reassigned while its previous worker may still be active.
- **I7** Cleanup removes only resources the run demonstrably owns, is idempotent, is complete
  regardless of how many resources exist, and never destroys required artifacts.
- **I8** Every uncertainty (termination not verified, effect not reconciled, cleanup failed) is
  recorded and reported, never reported as success.
- **I10 (external-operation fencing)** A controller whose lease has expired, or that recovery
  has fenced out, cannot create, start or otherwise act on run resources after recovery has
  concluded that reassignment is safe; reassignment is impossible while a previous controller
  may still issue relevant external operations, a previous container may be alive, or an
  external operation has an uncertain outcome. Daemon identity and endpoint are continuity
  evidence bound to every resource; a changed or unavailable daemon, an endpoint mismatch or an
  uncertain resource state is never read as verified termination.
- **I9 (unattended, fail explicit)** No step of routine execution waits for human interaction:
  every credential or capability that cannot be obtained non-interactively fails promptly (bounded
  by a timeout) with an explicit, actionable diagnostic that names the source and the grant but
  never the value, and never falls back to another source, the host environment, a weaker
  backend or a weaker policy. Operating-system protections (Keychain, file permissions) are not
  weakened and no plaintext credential is persisted to achieve unattended execution.

Each invariant is mapped in the plan to positive, negative and adversarial tests that establish
the guarantee by behaviour, not by inspecting generated configuration or Docker arguments.

## User stories

### US-1: Two explicit backends, failing closed
As a scheduler author, I want to choose between a trusted host backend and an isolated
container backend, so that nobody mistakes host execution for a security boundary.

**Acceptance criteria:**
- AC-1.1: The library exposes exactly two backends in WF-008: `host` and `container`
  (Docker). Each declares the isolation properties it enforces (filesystem, credentials,
  processes, network, resource limits); `host` declares none of them as enforced.
- AC-1.2: A request for isolated (unattended) execution selects `container`; if Docker is
  missing, unreachable, not a trusted local context, or lacks a required capability, the
  request fails with a distinct error and nothing is launched — it never falls back to `host`.
- AC-1.3: `host` execution requires an explicit `trusted_host=True` from the caller and is
  labelled as such in every record; it still applies the explicit environment construction
  (US-3) but makes no isolation claim.
- AC-1.4: The library and the thin `forge-worker.py` CLI expose the same operations; WF-009
  can consume the library without spawning the CLI.

### US-2: Run-owned resources with real ownership
As a maintainer, I want every resource a run uses to be owned by that run at the scope where
the resource lives, so that concurrent runs — in one repository or several — never collide.

**Acceptance criteria:**
- AC-2.1: Each resource kind has a declared scope (run, repository, host, Docker daemon) and an
  identity that is unique at that scope; the WF-007 repository-scoped store is used only for
  resources whose scope is the repository or narrower. Host- and daemon-scoped resources use
  a reservation that is itself host- or daemon-scoped (e.g. the OS port bind, Docker object
  creation with a unique name) — documented per kind in the ADR.
- AC-2.2: Acquisition is the reservation: a resource is owned only once the native acquisition
  succeeded (bind, create, lock), never on the strength of a preflight availability check.
- AC-2.3: Host ports are not published unless the caller explicitly needs one; run-owned
  databases and services are reached over the run's own network (US-5) where possible.
- AC-2.4: Existing preset derivation (worktree-hash DB name, port, compose project) is reused
  where compatible for the host backend; a collision with another active run is detected and
  refused, not surfaced as a later bind failure.
- AC-2.5: One active run per worktree/workspace; temp directories and sockets are per run.
- AC-2.6: Every acquisition records, before use, a WF-007 effect intent with the stable
  resource identity and ownership evidence (e.g. container id + creation labels + creating
  run/attempt), and a confirmation after.
- AC-2.7: An expired resource lease does not permit reassignment: ownership and worker
  termination are reconciled first (WF-007 semantics).

### US-3: Credentials by explicit grant only
As a maintainer, I want unattended workers to start with no credentials and receive only the
named ones a trusted caller granted, so that a worker can never use what it was not given.

**Acceptance criteria:**
- AC-3.1: The worker environment is constructed from an explicit allowlist of non-secret
  variables with run-specific values (`PATH` built from trusted executable locations, `LANG`,
  `TZ`, a run-owned `HOME`, run temp dir) — nothing else from the host environment.
- AC-3.2: Grants are accepted only from the trusted caller's API/CLI arguments, never from
  workflow, task or agent-generated content; a grant names a credential and its source (the
  caller's environment or a secret-store reference); a grant cannot set or override runner
  security configuration (e.g. `PATH`, loader variables, proxy or Docker variables) — refused.
- AC-3.3: The worker receives no SSH agent socket, credential helper, git credential
  configuration, MCP or cloud configuration, secret-manager session, or host `HOME` content.
- AC-3.4: `.worktreeinclude` secrets are never copied into an unattended workspace.
- AC-3.5: Workspace preparation refuses forbidden secret-bearing files (the plugin's existing
  secret-file patterns) and accepts only explicitly authorized placeholders (e.g.
  `.env.example`); documentation states that filename checks are not proof of absence of
  secrets.
- AC-3.6: Symlinks that resolve outside the workspace are refused during preparation and
  artifact handoff.
- AC-3.7: Credential values never appear in command-line arguments, logs, traces, the WF-007
  store (only grant names and sources), exports, Docker environment configuration, daemon
  metadata, persistent files or runner diagnostics. Preferred delivery: a trusted bootstrap
  inside the container receives the granted values over stdin, closes it, constructs the child
  environment from the allowlist plus the grants, and execs the child; a run-owned in-memory
  filesystem is evaluated as the alternative with its swap/persistence limits documented. The
  choice is made in the ADR from the feasibility experiment (synthetic credentials) and
  verified by inspecting daemon metadata, logs and the container filesystem.
- AC-3.9: The mechanism is shown compatible with the harness's real authentication
  requirements (e.g. an API key or token variable and a run-owned writable `HOME`) without
  importing the user's `HOME` or credential configuration; no paid call is needed to show it.
- AC-3.8: Documented limits: trusted host and Docker administrators can read anything; a worker
  can read and exfiltrate credentials it was granted; same-user host processes can read a host
  worker's environment.

### US-4: Explicit network policy, enforced or refused
As a maintainer, I want each run's network access declared and either enforced or refused, so
that "no network" means no network.

**Acceptance criteria:**
- AC-4.1: Policies `none`, `run-local`, `allowlist`, `unrestricted` are represented and
  recorded per run.
- AC-4.2: `none` is enforced by actual network isolation (the container has no network
  interface besides loopback) and verified by a test that attempts outbound and cross-run
  connections.
- AC-4.3: `run-local` (access only to the run's own database/service containers) is
  implemented with a run-owned internal Docker network with no external route and no published
  ports, verified by connectivity and cross-run tests — preferred; if the feasibility check shows
  it cannot be made reliable within scope, it is declared unsupported and refused (never
  replaced by `unrestricted`).
- AC-4.4: `allowlist` is refused as unsupported in WF-008 (follow-up).
- AC-4.5: `unrestricted` requires an explicit authorization flag from the caller and is
  recorded as such; documentation states it does not prevent exfiltration.
- AC-4.6: The host backend cannot enforce any policy: it accepts only `unrestricted` (with the
  authorization) and refuses the others.
- AC-4.7: No run's services are reachable from another run's worker; the ADR states where
  cross-run network isolation cannot be enforced.
- AC-4.8: Documentation covers implications for cloud-connected harnesses (a model API is
  egress) and dependency installation.

### US-5: A container backend with a verified minimum security profile
As a maintainer, I want the Docker backend to apply and prove a minimum security profile, so
that isolation is a measured property, not a set of flags.

**Acceptance criteria:**
- AC-5.1: Every worker container runs non-root, unprivileged, with `no-new-privileges`, all
  capabilities dropped except a documented minimum, no host PID/network/IPC namespace, CPU,
  memory and PID limits, and explicit mounts only.
- AC-5.2: No Docker socket or Docker API is reachable from inside; no host `HOME`, no original
  git common directory, no canonical WF-007 store is mounted or reachable.
- AC-5.3: The image is a minimal, trusted WellForge reference image identified by a versioned
  reference and verified digest; a digest mismatch is refused. The image carries no
  credentials or credential configuration (verified), runs as non-root, and declares its
  required tools and compatibility checks (e.g. git, Python, the bootstrap).
- AC-5.7: A contract for future project-specific worker images is documented (base, required
  tools, non-root user, no embedded credentials, digest pinning, compatibility checks the
  runner performs before use); no universal multi-language image is built.
- AC-5.4: Only a trusted local Docker context is used; remote or unexpected daemon
  configurations (e.g. `DOCKER_HOST` pointing elsewhere, unknown contexts) are refused.
- AC-5.5: No Docker option is taken from worker, task or agent content; the caller selects only
  from library-defined profiles.
- AC-5.6: Tests inspect the running container and attempt the forbidden actions from inside
  (verify behaviour, not generated arguments).

### US-6: A private workspace and an artifact handoff contract
As a maintainer, I want the isolated worker to work in a private workspace that does not expose
shared git metadata, and to hand its outputs back through a defined contract, so that
isolation does not break git and cleanup does not lose work.

**Acceptance criteria:**
- AC-6.1: The container worker never receives the original git common directory. Preferred
  representation: an independent private git checkout, with no shared object storage, no
  hardlinks, no alternates, no inherited credentials or credential helpers, no hooks, a
  sanitized configuration and only authorized refs — chosen by a feasibility experiment and an
  ADR before the plan is approved; normal git operations must work inside it.
- AC-6.4: Provisioning is bound to an explicitly authorized source revision (a commit id given by
  the trusted caller); a dirty source worktree is refused unless the caller explicitly requests
  a recorded snapshot (decided in the plan).
- AC-6.2: Artifact handoff is an untrusted-input boundary. The contract defines what a worker
  may return (commits as a bundle or patch series against the authorized base, named
  report/evidence files) and validates provenance (base revision ancestry, run/attempt
  binding), paths (confinement), symlinks, git metadata and required outputs before accepting
  anything; accepted commits land in a quarantine namespace; nothing is collected after a
  destructive cleanup.
- AC-6.5: The control plane never executes worker-provided hooks, scripts, filters or
  configuration while validating or importing artifacts, and never merges or pushes worker
  changes automatically.
- AC-6.3: Uncommitted changes, unique commits, evaluation evidence and declared outputs are
  collected or the cleanup refuses to delete the workspace and reports why.

### US-7: Cancellation with verified termination, and owned-only cleanup
As a scheduler author, I want cancellation and cleanup to state what actually happened, so that
nothing is reassigned while a worker may still run and nothing foreign is deleted.

**Acceptance criteria:**
- AC-7.1: Cancellation distinguishes: requested → termination signalled → termination verified
  (no process of the worker's tree / container remains) → effects reconciled (WF-007) →
  cleanup; each step is recorded; an unverified termination leaves the run in a
  reconciliation state and blocks release of its resources (I6).
- AC-7.2: Host workers run in their own process group/session; surviving child processes after
  termination are detected and reported.
- AC-7.3: Cleanup acts only on resources whose recorded identity and ownership evidence match
  (e.g. container id recorded at creation, not a name or label alone); misleadingly named or
  foreign resources are left untouched and reported.
- AC-7.4: Cleanup is idempotent, complete regardless of the number of resources (no truncated
  lists as authoritative input), and records per-resource outcomes including failures.
- AC-7.5: Crash recovery during acquisition and during cleanup converges (WF-007 effect
  reconciliation), with deterministic crash injection.

### US-8: Filesystem hardening (WF-007 follow-up)
As a maintainer, I want the paths the runner creates and trusts to be checked for ownership and
symlink safety, so that a planted link cannot redirect it.

**Acceptance criteria:**
- AC-8.1: Run-owned directories are created owner-only; ownership and symlink checks apply to
  workspace, temp dirs, sockets and handoff paths, descriptor-based (`O_NOFOLLOW`, `openat`-style
  traversal via `dir_fd`) where the platform supports it; platform limits documented.
- AC-8.2: The WF-007 deferred item ("descriptor-based filesystem hardening") is addressed for the
  paths WF-008 introduces; changes to WF-007's store paths are limited to what the plan
  justifies and the maintainer approves.

### US-9: WF-005 contract and consumption by WF-009
As the WF-009 author, I want the worker backend to own process launch, environment,
filesystem, network and cancellation, so that isolation does not depend on an adapter's
goodwill.

**Acceptance criteria:**
- AC-9.1: The plan demonstrates, per property (launch, environment, filesystem context,
  network, cancellation), whether the backend controls it with the current WF-005 interface; if
  the interface prevents enforcement, the plan proposes the smallest reusable process-launch /
  execution-backend abstraction for maintainer approval; the WF-005 contract is not changed
  without explicit approval.
- AC-9.3: A test shows that an adapter cannot bypass the selected execution backend through its
  supported launch path (the backend, not the adapter, starts the process).
- AC-9.2: The contracts WF-009 will consume (launch request, grants, policy, resource
  identities, cancellation states, handoff) are documented; no scheduling, retry or policy
  engine is built.

### US-10: Adversarial verification
As a maintainer, I want the guarantees proven against attempts to break them, so that the
documentation describes measured behaviour.

**Acceptance criteria (each a test; synthetic secrets; deterministic crash injection):**
- AC-10.1: Cross-run filesystem, credential, process and service access attempts fail (container).
- AC-10.2: A worker cannot read or modify the canonical WF-007 store or the original git common
  directory.
- AC-10.3: No Docker socket/API and no host metadata (HOME, ssh, git config, cloud config) is
  visible inside.
- AC-10.4: Forced resource collisions within one repository and across two repositories are
  refused.
- AC-10.5: Missing Docker and every unsupported policy are refused with distinct errors and
  nothing launched; missing Docker is never reported as a successful isolation verification.
- AC-10.6: Network policies are verified by connection attempts, not by flags.
- AC-10.7: Termination uncertainty and surviving children are detected and block release.
- AC-10.8: Crashes during acquisition and cleanup converge without leaks or foreign deletions.
- AC-10.9: Cleanup against foreign or misleadingly named resources leaves them untouched.
- AC-10.10: Required artifacts are collected before cleanup; cleanup refuses otherwise.
- AC-10.11: Cleanup completeness holds for 0, 1, 20, 21 and 100+ resources.
- AC-10.12: Symlink and path-ownership violations are refused.
- AC-10.14: Unsupported capabilities, ambiguous resource ownership, interrupted provisioning,
  artifact-handoff failures (malicious bundle, symlink escape, wrong base, missing required
  output) and cancellation uncertainty each have explicit tests.
- AC-10.13: A real Docker integration suite runs in CI on Linux and is mandatory there;
  verification records environment provenance (OS, Docker version, daemon context, image
  digest, Python and SQLite versions, `PYTHONDONTWRITEBYTECODE` state) and the suites pass with
  bytecode writing on (the WF-007 CI-parity lesson), without implementing WF-012.

### US-11: Documentation and packaging
**Acceptance criteria:**
- AC-11.1: The `worktree-isolation` skill and docs distinguish interactive worktree sessions
  (unchanged; `.worktreeinclude` still copies secrets there) from unattended worker isolation;
  templates and interactive commands are not changed.
- AC-11.2: Guarantees, assumptions, unsupported capabilities and limitations are recorded in the
  ADRs and docs (AGENTS.md, FEATURES, README, PLAN, site, PLUGIN-MIGRATIONS).
- AC-11.3: Library + thin CLI shipped in the plugin, Codex regenerated by the generator, Groma
  mapping via the tool, production rigor.

### US-12: Unattended execution, with no human at the host
As an operator, I want workers to run with nobody at the computer, so that autonomous execution
does not depend on a TTY, a GUI session or interactive authentication.

**Acceptance criteria:**
- AC-12.1: The execution path (resolver, provisioning, launch, bootstrap, cancellation, cleanup)
  runs with no TTY (stdin from `/dev/null`, no terminal), and on Linux CI with no GUI session;
  nothing prompts or waits; every external call has a bounded timeout.
- AC-12.2: A non-interactive credential resolver with explicit semantics: sources are named per
  grant (caller environment, an inherited file descriptor / stdin hand-off, an OS credential
  store queried in non-interactive mode, a command-based resolver configured by the trusted
  operator); each resolution either returns a value within its timeout or fails with a distinct,
  actionable error (`credential_unavailable`, `credential_locked`, `credential_timeout`,
  `credential_source_unsupported`) naming the grant and source, never the value; no source
  falls back to another, to the host environment or to an interactive method.
- AC-12.3: Tests cover: no TTY; unavailable source; locked credential store (a temporary,
  synthetic keychain or equivalent — never the user's own); a resolver that hangs (timeout);
  and assert no fallback, no launch, and no secret value in any output.
- AC-12.4: Harness authentication: supported unattended credentials are those deliverable
  without interaction or file write-back — for Claude Code `ANTHROPIC_API_KEY`,
  `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN` (one-year, no refresh — expiry is an
  explicit failure); for Codex `CODEX_API_KEY`. Credentials that refresh themselves into a file
  (Codex ChatGPT-plan `auth.json`, Claude `/login` file credentials) are refused for isolated
  workers in WF-008 (a trusted resolver owning refresh is a follow-up). Sources:
  `auth-research.md`.
- AC-12.5: Docker must be usable non-interactively (a daemon running as a service; no GUI
  login or interactive authorization); if the daemon is unreachable the isolated backend fails
  explicitly (AC-1.2) — never falls back to `host`.
- AC-12.6: Recorded for WF-009 (not built here): service-based execution and recovery after a
  host restart; human approval gates that do not require physical presence at the execution
  host.

## Decomposition and amendments after the second review (maintainer, 2026-12-07, D1–D9)

**Deliverables.** This spec now governs **WF-008 — Workspace and Worker Isolation**. Two
provisional follow-on features carry the rest of the approved requirements; none is discarded:
- **WF-008B (provisional) — Autonomous Deployment:** protected installation, dedicated service
  identity, macOS and Linux service provisioning, headless container-runtime startup,
  non-interactive machine credentials, runtime restart and boot recovery, real unattended harness
  compatibility.
- **WF-008C (provisional) — Controlled Egress:** an enforced outbound boundary with approved LLM
  provider and dependency access, preventing unauthorized host, daemon, metadata, private-network
  and cross-run access over IPv4/IPv6 and DNS, verified not bypassable.
- **WF-009** keeps the scheduler, the operator→service request channel (authentication, caller
  authorization, transport), automatic orchestration and recovery integration; **WF-010** keeps
  advanced policy and approval enforcement; **WF-016** cross-node migration and fleet coordination.
- **Release gate:** no autonomous cloud-connected untrusted execution profile may be declared
  production-ready before its deployment (WF-008B), authorization (WF-009/WF-010), isolation
  (WF-008) and controlled-egress (WF-008C) prerequisites have passed verification. The mapping of
  every acceptance criterion to a deliverable is in plan.md ("AC → deliverable").

**D1 Docker access.** The trusted execution path uses a narrowly scoped Docker Engine API client
(standard library where it can be implemented and verified reliably; not a general SDK) over an
explicit validated Unix socket, with supported API versions, bounded responses, timeouts and
strict errors; no contexts, environment configuration or CLI plugins. Before transmitting any
potentially mutating request, the control plane durably records that the operation may execute.
A successful socket write is not proof of daemon execution; a failed or missing response is not
proof that no effect occurred. No atomicity between SQLite and Docker and no exactly-once external
execution is claimed.

**D2 Protected installation** (verification in WF-008 `doctor`; provisioning in WF-008B). The
trusted execution chain — resolved executable targets, symlinks, parent directories, Python
interpreters and imported modules, git exec paths, Lima binaries and support files, service
definitions and configuration — must not be modifiable by untrusted principals; root-owned or
protected service-owned installations are both acceptable; no package manager or root-owned
Homebrew is imposed. Provisioning is separate from routine execution, which never needs sudo,
Keychain unlock, passwords or GUI authorization.

**D3 Operator identity.** Trusted personal and interactive execution on macOS and Linux is
preserved. In the autonomous isolated profile, untrusted host workloads never run under an
administrator identity or the control-plane identity; the operator may remain an administrator
for administration, but untrusted execution never inherits those privileges; a non-admin operator
identity is preferred for dedicated autonomous machines; the operator needs no direct access to
the privileged Docker socket; a dedicated VM is an accepted equivalent separation. Mac Studio and
Mac mini remain first-class autonomous targets.

**D4 Trusted invocation boundary.** WF-008 defines and enforces its trusted invocation boundary,
grant semantics and execution capabilities: the trusted caller is a process running as the
control-plane identity; a caller-supplied authorization flag is not proof of trust; unrestricted
networking and credential grants must originate from a trusted authorized caller; no
unauthenticated privileged execution interface is exposed. Remote request authentication,
caller authorization and transport are WF-009; policy and governance WF-010. The autonomous
production profile stays unavailable until that boundary is implemented and verified.

**D5 WF-007 contract extension (approved, versioned).** A narrowly scoped distinction between
ordinary external effects and **managed-resource lifecycle obligations**: human decisions may
authorize reconciliation, termination or cleanup but cannot fabricate evidence of removal or
termination; only trusted verification of actual resource state satisfies a release
obligation; dispatch, attempt reassignment and lease release are prevented while relevant
resources are live, unresolved or possibly affected by pending stale-controller operations;
`needs_human` tasks with outstanding obligations remain eligible for reconciliation;
administrative task end and run closure are refused when obligations would be orphaned; legacy
and already-closed runs with outstanding obligations are identifiable and reconcilable;
`reconcile_attempt` is an explicit authorized, mutating operation, distinct from read-only
observation and diagnostics, invocable by WF-009 without human presence; ordinary effect semantics
and historical records stay compatible; a versioned amendment, migration, lifecycle tables and
focused tests are delivered; unrelated WF-007 decisions are not reopened.

**D6 External-operation fencing.** Covers every relevant mutating operation (create, start, stop,
remove, volume and network operations, helpers, credential delivery); the mutation lock is never
held for the worker's lifetime; bounded credential bootstrap and mutation authorization are
separated from long-lived output streaming; stale controllers cannot send credentials or mutating
requests after losing authorization; lock-file identity and its parent directory are protected,
active lock files are never replaced or unlinked; verifier timeouts and lock acquisition are
aligned; a timed-out Docker operation may still execute — reassignment is never concluded safe
from a disconnect or from current invisibility alone; reconciliation is conservative when
completion cannot be proven; restart policies are disabled and a container is never started
after a daemon or VM restart without a fresh valid execution authorization.

**D7 Multiple hosts.** Multiple independent nodes (e.g. two Macs) are supported; WF-008 is not a
distributed coordinator. Runs, attempts, resource ownership and reconciliation are bound to a
durable node identity and the validated daemon identity; the single-owner-host assumption is
enforced; recovery from a different host is refused; no shared or synchronized SQLite files;
legitimate daemon restart is distinguished from daemon replacement and from loss of continuity
evidence.

**D9 Verification.** Deterministic adversarial regression tests for stale-controller races,
delayed Docker operations, credential-bootstrap races, daemon replacement, lock-file replacement
and attempted human bypass of resource verification; no resource is released or reassigned while
an earlier controller or worker may still act; a third independent review reports, for every high
finding, the original counterexample, the preventive mechanism, remaining assumptions and the
planned negative test — a documented mitigation alone does not resolve a finding.

## Decisions after the third review (maintainer, 2026-12-07) — labelled M1–M9 in plan.md

To avoid the D-label collision noted by the third review, these are cited as **M1–M9**:
M1 SQLite-level enforcement of managed-resource invariants (triggers/constraints over all
mutation paths; schema revalidated per write transaction; migration tested against the released
v1 client; not protection against unrestricted DB/schema access). M2 control-plane identity in
the TCB; a trusted registered inspector callback replaces caller-supplied outcomes; inspection
outside write transactions; revalidation of identity, ownership, state revision and fencing
before commit; stale observations rejected. M3 a distinct `retired` state with administrative
authorization, trusted decommissioning evidence and audit provenance; never treated as observed
termination, never authorizing a new attempt or erasing credential obligations; remote
administrative recovery. M4 layered node identity (node UUID, machine binding, OS installation,
VM, daemon, boot epoch); mismatch → reprovisioning without transferring active runs; clone limits
documented. M5 one controller process per attempt with role identities; no verifier terminates
another verifier, the scheduler or unrelated processes; PID/process-group reuse protection;
registration immediately after lock acquisition with the gap handled; bounded verifier ownership
(timeout → uncertainty); sleep/wake/boot handled; no elapsed-time window proves completion of an
earlier Docker mutation; a justified quiescence mechanism (E12 name tombstones + verified removal);
otherwise preserve and quarantine; never `never_created` from timeout or absence. M6 protected
standalone runtime / verified closure incl. native libraries (static inspection, never executing
untrusted binaries, not complete proof); provisioning in WF-008B. M7 autonomous capability gate in
code; a registered authorization verifier is necessary but not sufficient; authorization never
substitutes for isolation; scoped synthetic-credential tests without a production bypass. M8
credential lifetime/renewal/revocation in WF-008B/WF-009/WF-010; container termination neither
revokes credentials nor reverses external operations; unresolved obligations preserved. M9
obligations of non-open and closed runs discoverable and reconcilable without reopening; no
orphaned live resources; diagnostics never destructive. Scope freeze as stated by the maintainer.
plan.md AC-13.x–AC-17.x implement M1–M9; AC-1.3 and AC-4.5 are tightened for autonomous nodes.

## Acceptance-criteria amendments (maintainer, 2026-12-07, after the design review)

Applied in principle; exact texts and rationale are in plan.md ("Revised acceptance criteria"):
recorded image identity and build provenance are distinguished from reproducible builds;
negative tests for unavailable, locked, expired and interactive-only credential sources are
kept through injected resolver behaviour; the absence of a real harness in the WF-008 image does
not remove the requirement for actual unattended harness authentication and execution
verification before WF-009 rollout; network reachability is tested effectively, not by
interface enumeration; daemon trust is bound to the endpoint actually used; unverified macOS
process termination prevents cleanup and reassignment; the host backend's reduced
resource-management guarantees are documented; tripwire tests are detection, not proof of
prevention; the dirty-worktree check and snapshot option are removed (provisioning from an
authorized committed revision only; uncommitted changes intentionally excluded).

## Design review gate

Before the implementation plan is submitted for approval, an independent adversarial review of
the proposed design (trust-boundary violations, credential exposure paths, resource acquisition
and release races, git workspace escape paths, artifact handoff and cleanup safety, network
isolation guarantees, unsupported-capability handling, unverified assumptions in the acceptance
criteria) records concrete counterexamples, unresolved risks and recommended changes; reviewer
agreement is not treated as evidence of correctness.

## Decisions (maintainer, 2026-12-07)

| # | Decision | Rejected | Why |
|---|---|---|---|
| D1 | Library + thin CLI for WF-009; trusted `host` vs isolated `container`; fail closed, no host fallback | integrating commands/templates now; host as isolation | host is not a security boundary |
| D2 | Resource identity per actual scope; native acquisition is the reservation; no host ports unless needed; expired leases reconcile first | repository store as global allocator; preflight checks | the WF-007 store cannot see other repositories or the daemon |
| D3 | Zero credentials by default; trusted-caller grants; explicit env; no secret leaks into args/logs/store/config | `.worktreeinclude` carry-in; env inheritance | unattended workers run model-generated actions |
| D4 | `none`/`run-local`/`allowlist`/`unrestricted`; enforce or refuse; `unrestricted` authorized | silent downgrade | "no network" must be measurable |
| D5 | Docker as the first isolated backend with a verified minimum profile; private workspace, no common-dir mount; ADR + feasibility before plan approval | mounting the common dir; custom runtime | shared git metadata and the WF-007 store must stay out of reach |
| D6 | WF-007 intents for acquisition/cleanup; staged cancellation; owned-only cleanup; artifacts first | label-based deletion | names and labels are not ownership |
| D7 | Invariants first; adversarial tests; real Docker CI suite | flag-level tests | verify behaviour |
| D8 | Production; plugin package; WF-005 preserved unless enforcement needs a minimal, approved extension | preserving an interface over guarantees | isolation guarantees come first |

## Non-goals

- WF-009 scheduling, queues, automatic retries; WF-010 policy enforcement; WF-012.
- Network allowlist enforcement (egress proxy) — follow-up.
- A custom container runtime, distributed worker infrastructure, a secret-management service.
- Changing templates or interactive commands beyond documentation.

## Open questions — directions set by the maintainer 2026-12-07; final choices by feasibility experiment + ADR before plan approval

- [ ] Workspace: independent private git checkout preferred (AC-6.1, AC-6.4).
- [ ] Credential delivery: stdin bootstrap preferred, tmpfs as alternative (AC-3.7, AC-3.9).
- [ ] `run-local`: implement with native Docker internal networks if reliable, else refuse (AC-4.3).
- [ ] WF-005: smallest execution-backend abstraction if needed, approval required (AC-9.1, AC-9.3).
- [ ] Image: minimal, trusted, digest-pinned WellForge reference image + project-image contract (AC-5.3, AC-5.7).
- [ ] Unattended credential resolver sources and their non-interactive semantics, incl. macOS keychain behaviour without a GUI session (US-12) — feasibility E8.

> **WF-009 amendment note (2026-12-11, appended; the approved text above is unchanged).** WF-009 (`specs/20261211-headless-runner`, plan §9 and §17) amends WF-008A in four places, each with tests (`forgeworker-runner-session.test.py`):
> - **A1, the `runner` session.** `node.check_invocation` / `authz.check_session` accept `session="runner"` only on a `trusted_development` node, attended (`unattended=False`) and with euid ≠ 0. On an autonomous node it is refused (`capability_unavailable`, `runner_on_autonomous`); with `unattended=True` it is refused on every profile (`capability_unavailable`, `runner_unattended`). `scheduler` and `controller` are unchanged.
> - **A2, `LaunchSpec.harness_config`** (`CLAUDE_CONFIG_DIR` or `CODEX_HOME`, path), host backend only. The path must be absolute, an existing non-symlink directory owned by the euid with mode exactly 0700, strictly inside the request's owner-only `harness_config_root`, and neither equal to nor inside the operator's real `~/.claude` or `~/.codex` (home from the password database, never `$HOME`); otherwise `fs_unsafe_path` (`harness_config_*`). The container backend refuses it (`capability_unavailable`, `harness_config_host_only`). The name and path are reported as a launch fact; neither is a secret. The grant denylist is unchanged: both names still cannot be grants.
> - **A3, `RunRequest.lease_s`** (optional, `3·(T_boot+T_op) ≤ lease_s ≤ 14400`), forwarded to the controller's `Timeouts(lease=lease_s)`, so `check_budget` accepts `timeout_s` up to it. Without it the default 180 s lease applies as before.
> - **A4, head and tail output retention.** Over `OUTPUT_MAX`, both backends keep the first and the last half of the budget around one marker line (`[wellforge: output truncated: N bytes omitted]`), with redaction applied to both parts. Output under the cap is unchanged.
>
> The `runner` session is **trusted automated execution on a trusted-development node**: the operator starts it under the operator's uid. It is **not** protected autonomous operation, which still needs WF-008B and WF-008C. **None of A1–A4 widens a refusal**: every request refused before is still refused, and with none of the new fields set every check is what it was.
