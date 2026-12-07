---
id: 20261207
slug: workspace-isolation
status: draft
rigor: production
created: 2026-12-07
---

# Workspace and credential isolation for unattended workers (WF-008)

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

## Security and lifecycle invariants (to be proven by tests)

- **I1** A worker receives no credential unless a trusted caller granted it for that run; it
  inherits nothing from the host environment, `HOME`, SSH agent, credential helpers, MCP or
  cloud configuration.
- **I2** Credential values never appear in command lines, logs, traces, the WF-007 store,
  exports, or persistent container configuration.
- **I3** An isolated worker cannot read or modify another run's workspace, credentials,
  processes or services, the original git common directory, or the canonical WF-007 store.
- **I4** Two concurrent runs never hold the same mutable resource (database, port, compose
  project, network, temp dir, socket), within or across repositories, at the scope where that
  resource actually lives.
- **I5** A requested isolation property that the backend cannot enforce is refused, never
  silently downgraded; the host backend never claims isolation.
- **I6** No resource is released or reassigned while its previous worker may still be active.
- **I7** Cleanup removes only resources the run demonstrably owns, is idempotent, is complete
  regardless of how many resources exist, and never destroys required artifacts.
- **I8** Every uncertainty (termination not verified, effect not reconciled, cleanup failed) is
  recorded and reported, never reported as success.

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
  store (only grant names and sources), exports, or persistent container configuration
  (inspect output); the delivery mechanism for the container backend is ephemeral and is
  chosen in the plan/ADR (e.g. a run-owned tmpfs file or stdin hand-off), and verified.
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
- AC-4.3: `run-local` (access only to the run's own database/service containers) is either
  implemented with a run-owned isolated network with no external route, verified, or declared
  unsupported and refused — decided in the plan.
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
- AC-5.3: The image is identified by a versioned reference and verified digest; a digest
  mismatch is refused.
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
- AC-6.1: The container worker never receives the original git common directory. The workspace
  representation (e.g. a private clone or an exported tree at the attempt's base revision) is
  chosen in an ADR, after a feasibility check reported in the plan, before the plan is approved.
- AC-6.2: The artifact handoff contract defines what a worker may return (commits as a bundle or
  patch series against the base revision, named report/evidence files), how it is validated
  (base revision, path confinement, no symlink escape, size caps) and when it is collected
  (before any destructive cleanup).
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
  the interface prevents enforcement, the plan proposes the smallest launch abstraction or
  contract extension for maintainer approval before implementation.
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

## Open questions

- [ ] Workspace representation for the container backend (private clone vs exported tree vs
  other) — decided by an ADR after a feasibility check, before plan approval (AC-6.1).
- [ ] Ephemeral credential delivery for Docker (tmpfs file vs stdin hand-off vs other) —
  plan/ADR (AC-3.7).
- [ ] `run-local` networking implemented or declared unsupported — plan (AC-4.3).
- [ ] Whether the WF-005 interface suffices or needs a minimal launch extension — plan (AC-9.1).
- [ ] Base image (minimal, digest-pinned) and which tools the worker needs inside it — plan.
