<p align="center">
  <img src="site/brand/forgey-440.webp" width="240" alt="Forgey, the WellForge mascot: a friendly robot-octopus holding a hammer and a green check mark">
</p>

<h1 align="center">WellForge</h1>

<p align="center"><b>idea → a building, CI-gated, AI-ready repo → in minutes, not hours</b></p>

<p align="center"><b><a href="https://wellforge.dev">🌐 wellforge.dev</a></b>
&nbsp;·&nbsp; <a href="docs/QUICKSTART.md">Quickstart</a>
&nbsp;·&nbsp; <a href="docs/INSTALLATION.md">Install</a>
&nbsp;·&nbsp; <a href="docs/FEATURES.md">Features</a></p>

<p align="center"><i>Hi, I'm Forgey, your AI blacksmith. I forge the boring part (scaffold, gates, CI,
the spec workflow, releases) so you get straight to building what actually matters.</i></p>

<!-- LIVE badges, resolved by shields.io at render time — the same sources site/index.html
     uses. The hard-coded versions that were here said template v0.9.0 and plugin v2.32.0,
     sixteen plugin releases behind, because a badge is exactly the kind of number nobody
     remembers to bump. A badge that can go stale should not exist. -->
[![template](https://img.shields.io/github/v/release/matteocodogno/wellforge?label=template&color=1f6feb)](https://github.com/matteocodogno/wellforge/releases)
[![plugin](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Fmatteocodogno%2Fwellforge%2Fmain%2Fwellforge-plugin%2F.claude-plugin%2Fplugin.json&query=%24.version&prefix=v&label=plugin&color=8957e5)](wellforge-plugin/)
[![gates](https://img.shields.io/github/v/tag/matteocodogno/wellforge?filter=gates-v*&label=gates&color=2da44e)](docs/VERSIONING.md)
[![cli](https://img.shields.io/github/v/tag/matteocodogno/wellforge?filter=cli-v*&label=cli&color=d29922)](docs/RELEASING-CLI.md)
![works with](https://img.shields.io/badge/works%20with-Claude%20Code%20%2B%20Codex%20%2B%20OpenCode%20%2B%20Copilot-111)
![license](https://img.shields.io/badge/license-MIT-green)

> **WellForge turns a week of AI-infra setup into one command.** An open platform for
> **reproducible, standard, fast** AI-assisted project setup — for any team.

## The problem

Every new project starts the same way: wire up the AI agents, the spec workflow, the
scaffold, the quality gates, the CI, the tool connections. Hours of it, every time. Everyone
does it a little differently — and it quietly rots the moment your standards move on.

## What Forgey forges for you

One interview, and you get a **building, CI-gated, spec-driven, AI-ready repository** — with a
team of AI agents already wired in, quality gates that can't be silently weakened, and a
lifecycle that keeps your whole fleet upgradeable.

- 🏗️ **Scaffold** from a versioned template — pick a stack, get a working monorepo, at the root of a new repository or as one of several projects in an existing one (its own CI, releases and database).
- 🤝 **A spec-driven agent team** — idea → spec → plan → design → tasks → code → QE → LM-judge eval.
- ✅ **Quality gates as law** — coverage, lint, types, SAST, secret-scan, and mutation testing so the tests have to *catch* wrong code, not just run it; enforced in CI, not by vibes. Plus an advisory check for UI that looks generated.
- 🚀 **Rigor tiers** — `spike` a PoC in minutes, or run full `production` rigor. Your call, per feature.
- 📦 **Release & lifecycle** — Conventional-Commit releases (release-it), `copier`-based upgrades (tested from the last release on every commit), fleet view.
- 🧩 **Brownfield-friendly** — adopt an existing repo incrementally, one layer at a time.

## Is it for you?

WellForge is a plugin on top of an AI coding CLI, and it's opinionated about stack + platform.
It fits best if you have:

- **Claude Code**, **Codex**, **OpenCode**, or **GitHub Copilot** (VS Code) — the last three via a generated adapter + model access — it's a plugin/adapter, not a standalone tool
- **macOS or Linux** with Homebrew (Windows isn't supported yet)
- **GitHub** — the quality gates are GitHub Actions; connections & releases assume `gh`
- **Greenfield**: one of six presets — **Spring-Kotlin + React**, **Hono + React**, a **Rust
  service** (Axum), a **Python service** (Django + Ninja), a **Go service** (net/http + sqlc) —
  the last three backend only — or **Pulumi GCP (TypeScript)** for infrastructure
- **Brownfield**: any repo on GitHub via `/wellforge:adopt` for the workflow and release
  management; the CI quality gates for **Node (pnpm)**, **JVM (Maven)**, **Rust (Cargo)**,
  **Python (uv)** and **Go** projects

Outside that (other stacks, other CIs, Windows) the fit drops off — broadening is on
[the roadmap](docs/plans/PLAN.md).

## See it work

```bash
brew tap matteocodogno/wellforge https://github.com/matteocodogno/wellforge
brew install matteocodogno/wellforge/wellforge
wellforge setup            # toolchain + repo + plugin, verified
```

Keeping it current is two steps at two levels — the **machine**, then each **project**:

```bash
wellforge update           # machine: checkout + pinned tools + Claude Code plugin + the CLI itself
                           # then /reload-plugins (or a new session)
/wellforge:upgrade         # project, inside the harness: template, gate pin, migrations — one commit
```

`wellforge update` touches no project. `/wellforge:upgrade` reads the migration notes from the
checkout the first step pulled — skip that step and it cannot see what changed. `wellforge
version` says which CLI you are running; `wellforge doctor` says what is behind.

Then, in Claude Code (or OpenCode):

```
/wellforge:new a portal where external contractors manage their work orders
```

Forgey interviews you, recommends a stack, generates the repo, verifies it builds, and walks
you through connecting GitHub / CI / MCP. ~30 minutes to a repo you'd be happy to inherit.
In a hurry? **`/wellforge:spike <idea>`** gets a working prototype in minutes.

## The commands

```
/wellforge:new          idea → interview → stack pick → scaffold → verified build → connections
/wellforge:spike        fast lane — main-loop build from a brief, advisory gates (PoC in minutes)
/wellforge:spec|plan|design|tasks   the spec-driven feature workflow (2 human gates)
/wellforge:grill-me     one question at a time until an idea, spec or plan is decided  ·  --docs
/wellforge:orchestrate  the full agent team on a goal: feature, bugfix, refactor, infra, redesign  ·  --mode spike|mvp|production
/wellforge:implement    build a feature's tasks — parallel dev agents, QE-verified
/wellforge:eval         LM-judge score against the central rubric (the gate into "done")
/wellforge:done         close a feature — verifies the tier's done gate (tasks + QE + eval)
/wellforge:promote      graduate a feature/project up a rigor tier — pays the deferred debt
/wellforge:release      version + CHANGELOG from Conventional Commits, tag, GitHub release
/wellforge:adopt        onboard an existing (brownfield) repo — incrementally
/wellforge:upgrade      bring a project to the current template + plugin: re-template, gate pin, migrations
/wellforge:status       where every feature stands + the exact next command to run
/wellforge:triage       spec-health digest — what's rotting (stale, drifted, never eval'd)
/wellforge:retro        after a session or feature: ranked, evidence-backed fixes to the environment
/wellforge:improve-architecture   find shallow modules → refactor candidates (changes no code)
/wellforge:doctor       health check: tools, MCP, hooks, guards — and the command index
```

The security guards no longer fail open: with no `jq` they read the payload with `python3`,
and with no parser at all they **ask** you per call (interactive) or **deny** (unattended:
`WELLFORGE_UNATTENDED=1`, `CI=true`/`CI=1`, `dontAsk`/`bypassPermissions`). Launchers run
`wellforge-plugin/scripts/guard-preflight.sh --unattended` first; `/wellforge:doctor` prints
the verdict; the fix is to install `jq` and restart. On Codex the preflight checks the guards
the Codex runtime reports enabled and trusted, and with plugin and project hooks both
installed every guard runs in both copies (it never hands off to the other). A Codex
ALLOW holds only for the launch it checked: run the preflight from the session's working
directory, and start Codex without flags that change hooks or plugins (`--disable hooks`,
`--disable plugins`, `--ignore-user-config`, hook or plugin `-c` overrides), which the
preflight cannot see (WF-010). See [SECURITY.md](SECURITY.md).

`/wellforge:grill-me` saves its decisions to a ledger file; pass it on with
`/wellforge:spec --ledger <path>` or `/wellforge:orchestrate --ledger <path>`.
`/wellforge:spec --grill` swaps the batched interview for the one-at-a-time one, and
`/wellforge:grill-me --docs` also builds the project glossary
(`.claude/context/glossary.md` — one word per concept) and offers ADRs for the decisions it
turns up. The dev agents implement **test-first**: one behavior per cycle, the test seen to
fail before the code exists.

Coverage only says a line *ran* under a test. **Mutation testing** changes the line — `>=`
into `>`, a value into `""` — and asks whether any test noticed. CI runs it on what a PR
changed (Stryker for TypeScript, PIT for Kotlin/Java, cargo-mutants for Rust, mutmut for Python, gremlins for Go); at `production` the lines the PR added
or modified must score at least 60% (calibrated by the B-01 pilot, which kept it; see [PLAN.md](docs/plans/PLAN.md) Phase 51). In-session,
QE writes the missing test for every surviving mutant an acceptance criterion covers, and the
evaluator reads the result as evidence for test quality.

A screen that looks AI-generated — in the repo, or a live site you only have the URL of —
has its own pipeline: `/wellforge:orchestrate "unslop the billing dashboard"` (or
`"redesign https://…"`). The designer audits it (an advisory `slop-check` plus a render),
picks how much to change, and writes a redline per pass; you approve it once; frontend-dev
applies it; QE checks that nothing the product *does* changed. The designer never edits
code. The same check runs in CI as the advisory `ui-slop` gate and feeds the eval's
`ui_craft` score.

`--dry-run` on `upgrade`, `promote`, `adopt` and `release` shows the plan of record —
files, commands, what's irreversible, and what it honestly cannot predict — and changes
nothing. A feature that stops without shipping gets a real exit, not a hand-edit:
`/wellforge:done <feature> --archive "<reason>"`, or `--superseded-by <other>` when another
spec took the work over.

## Rigor tiers — as fast or as careful as the work deserves

Match ceremony to stakes. A lower tier is *tracked debt*, raised only via `/wellforge:promote`
— never lowered silently. A **security floor** (a secret scan over the full git history — also the
no-hardcoded-credentials check) blocks in **every** tier: fast never means leaky. The
dependency CVE audit is a workflow check that blocks in every tier's workflow, not part of the floor.

| Tier | Pipeline | Gates | For |
|---|---|---|---|
| `spike` | main loop, no agents, no approval | lint/typecheck/build advisory; secret-scan floor and local CVE audit block | PoC / feasibility / experiments |
| `mvp` | collapsed team, 1 gate | SAST blocks, coverage + mutation advisory | first release to validate with users |
| `production` | full agent team, 2 gates | full 80% + 60% on changed lines (mutation) + SAST + eval | long-lived products |

The pipelines themselves are data: one closed JSON definition per tier (stages, roles, human
gates, check modes, the done gate) in `wellforge-plugin/config/workflows/` (`workflow/0.1`, not
yet stable). `workflow.py validate` enforces the plan rules, golden renders pin the output, the
tier table is generated from the definitions (`python3 scripts/workflow-sync.py sync`), and
`workflow.py compile` turns a fully validated definition into a hashed execution plan
(`config/workflows/compiled/<tier>.plan.json`, `workflow-plan/0.1`). The commands still run from
their prose: no command, agent, hook or skill reads a definition or a plan at run time; the WF-009 runner's
`forgesched/request.py` is the one authorized read-only consumer of a compiled plan.

**Durable run state (WF-007).** `forgerun`, a standard-library Python package with the CLI
`wellforge-plugin/scripts/forge-run.py`, keeps run state in one local SQLite store per repository
(`<git-common-dir>/wellforge/run-state/runstate.sqlite3`, a private directory shared by worktrees, never committed): fenced
leases on tasks, three separate idempotency keys (runtime events, requests, external effects),
crash recovery that resolves only on an observation and hands the rest to a person (who can make a task ready only from `needs_human`, naming the open attempt and every effect; otherwise only end it, administratively), an append-only
journal every table can be replayed from, deterministic JSONL and v3-trace exports, and read-only
import of old traces. It is additive: no existing command, hook or trace changes, and the store
itself schedules and retries nothing (the WF-009 runner below does). Schema v3 (WF-009 T1) adds, additively, the store side of the
headless runner: task specs and acyclic edges, revision-bound approvals, budgets, usage and deliveries, and
guarded `requeue`, `cancel_queued` and `reopen_run` moves; a v2 client refuses a v3 store. It needs a Python whose linked SQLite is **3.51.3 or later**; the
macOS system Python and distro Pythons are refused with `sqlite_unsupported`. Design and limits:
`docs/adr/20261206-*.md`, [Features](docs/FEATURES.md).

**Worker isolation (WF-008).** `forgeworker`, a standard-library Python package with the CLI
`wellforge-plugin/scripts/forge-worker.py`, runs a worker either on the host (trusted development only,
no isolation claim; it needs no Docker runtime, socket or image) or in a container over a verified Docker socket: a private run-owned volume from
one authorized commit, a fixed worker profile, the `none` or `run-local` network policy, credentials only as
named grants on a bootstrap's stdin, outputs through a bytes-only helper and a quarantine, every Docker
mutation journaled before it is sent, resources tracked as WF-007 obligations and released only on
verified state. Unavailable combinations are refused before anything is created. It is additive:
nothing existing changes. Honest limits: the container guarantees hold only on an autonomous node
that WF-008B provisions (WF-008 checks and fails closed), Docker Desktop is development-only, a macOS
`host` run ends `termination_unverified` except across a reboot, a cloud-connected harness is
unavailable until WF-008C, and the real-Docker suite passed 193/0 in both mandatory Linux CI jobs (CI run 48285329759: rootless on Docker 29.10.1, rootful on Docker 28.0.4) and on a macOS Lima rootless run; Docker Desktop and Docker-in-Docker stand-ins are not CI, and no CI run covers WF-008B provisioning or macOS. Design and limits: `docs/adr/20261207-*.md`, `docs/adr/20261209-*.md`,
[Features](docs/FEATURES.md).

**Node deployment (WF-008B).** `wellforge-plugin/scripts/forge-node.py` builds the node WF-008
checks for: a deterministic release bundle verified against the CI digest for its commit, carrying every
repository file the installed control plane reads at runtime, plus the pure-Python PyYAML of the pinned gate-runtime
wheel (install and `verify` refuse a release that lacks one, or that carries a harness test double: see
`docs/NODE-DEPLOYMENT.md`), an
administrator-run install (service identity, protected trees, launchd/systemd definitions), read-only
`verify` and `doctor`, and credential slots stored in the macOS System Keychain or systemd encrypted
credentials, never in argv or a plaintext file. It is opt-in: nothing existing changes. **Linux is the
autonomous target**; on Linux the node checks the real kernel credentials of its service and rootless Docker
processes (not unit settings) and refuses to start on an unexpected group or process. Its rootless Docker runs the
**classic image store** (amendment 2026-12-14). The reason: image Ids and pins are config digests, and Docker 29's default
containerd store reports manifest digests instead. A root-owned daemon configuration, passed with `--config-file`, sets
the store. Install, `doctor` and the service check the store the daemon actually reports, before every dispatch too. An
existing node that holds resources under another store is refused with an explicit migration procedure, never switched
silently. Docker Desktop and every other daemon are untouched. Containerd-aware image identity is a recorded future
requirement. **Native macOS autonomous
deployment is deferred** (scope amendment 2026-12-12): on the real Mac the VM's Apple-launched helper kept the
account's directory groups, so that acceptance failed and is recorded as failed; every autonomous `forge-node`
entry point refuses on macOS, while trusted development on macOS is unchanged. A Linux node runs the WF-009
scheduler as its service (recovery before any dispatch, the kernel-credential check again before every dispatch),
behind a gateway socket that only the ops group can connect to and that authorizes only the uids listed in a
root-owned operators file (never the service identity; a change takes effect on restart); the scheduler,
its state and its store belong to the service identity. Honest limits: what a node dispatches is its WF-008C
production wiring (below), not yet evidenced on an installed node; no cloud-connected execution before WF-008C is done; the runtime shares the service identity (a VM escape is a control-plane
compromise). Every attempt's controller and every reconcile verifier re-read the identity of the runtime's data root
(handed over by the node, never by a request), so a restored or replaced Docker data root is never taken for the registered
daemon. Decision: `docs/adr/20261211-node-deployment-and-credential-bootstrap.md`.

**Controlled egress (WF-008C, in progress).** A `controlled-egress` network policy: the worker keeps a
loopback-only pod, and a trusted per-run CONNECT relay on its own image is the only component with an
external interface. It allows exactly the hosts of a named node profile, port 443, SNI bound to the
host, global addresses only. Losing the relay cancels the attempt, which is then never reported as `ok`
(error `egress_enforcement_lost`). Only the connection target is authorized: data sent to an allowed host and
domain fronting are not prevented. The node side is integrated:
- a root-owned profile catalogue (`/etc/wellforge/egress.json`), with a doctor `egress` check;
- on Linux, a root-owned egress guard (nftables, installed with the node): the service identity's sockets, which carry
  every container's traffic (including its subordinate uids), cannot reach the node's own addresses or any non-global
  address (the hypervisor's gateway, private networks, metadata), except the verified local stub resolver over UDP
  (with LLMNR and mDNS off). It is independent of the relay, proven every 5 s by refusals each counted by its own rule
  (and at apply by probes as the service uid itself), its boot wiring checked too, and fails closed: the node refuses to dispatch
  (`egress_guard_unverified`) without a fresh status. A loss stays failed closed, across restarts and reboots, until root
  runs `forge-node egress-guard recover`, which verifies enforcement again before re-arming. Containers cannot open `AF_VSOCK` to the hypervisor (Docker's
  default seccomp profile);
- a new daemon epoch after every same-identity Docker restart, started by the node before it dispatches; epoch canaries
  are numbered by a stored, only-increasing counter, so any number of restarts never reuses a name;
  every guard restart gives the service user a fresh runtime directory, and the node stops with its user manager
  instead of waiting without one;
- one root-owned, single-use authorization per credential-bearing attempt (`forge-node authorize-attempt`), consumed
  once in the run store;
- delivery of an authorized credential into the isolated worker, with an in-worker digest check;
- a distinct container API-key mode for Claude Code under the same configuration boundary, with required limits measured on
  the pinned CLI (`--max-turns` per procedure, which bounds tool rounds: a response with parallel tool calls counts several, so
  model responses stay at or under it plus one; a per-request output cap);
- a trusted history verifier, so isolated native runs keep grafted workers with no walkable history; the in-worker gate leaves
  the history checks and their tools to it (the verify gate's container also holds the reviewed head under its evidence commit,
  and a container review holds the run's base through the reviewed head, both grafted, no ancestry). The review objective
  states the runner's own preparation commit (the spec's `base:` line), verified from the runner's delivery records, so
  the review judges the implementation from it; nothing else is exempted, and the gate and verifier decide independently;
- a dedicated workflow that publishes the worker (gate runtime, no harness), egress and history-verifier images to
  operator-created private GHCR packages for linux/arm64, after a pre-flight that refuses any anonymously readable
  package; nodes pull them by platform-manifest digest. The Claude Code binary is never published;
- the Claude Code worker image is derived on each node (`forge-node image derive-harness`, root): the official release's
  signed manifest and binary are verified against the pinned key fingerprint and digests outside any container, then
  installed unmodified, with updates disabled, on top of the exact published worker. The image is never pushed or
  exported, and the API-key mode runs only that image;
- the node's production wiring: the service builds the scheduler's runtime, images, controlled-egress probe, credential
  vault, authorization reader and execution adapters (`forge-node adapters set`) from root-owned state; a missing piece
  refuses only its own capability, with its fix in the log, the status file and `forge-node doctor`. A synthetic
  acceptance adapter (no model, no provider) is offered only on a node installed with `--acceptance-profile synthetic`,
  and a removed credential no longer stops the node: only the attempts that need it are refused. A run request names
  the adapter by its kind (`claude-code` or `synthetic-acceptance`), so an `adapters.json` entry's name must be its kind.
- installed-artifact coverage: a check-all suite stages the real bundle with `forge-node stage`, installs it into a
  staging root and runs the installed release's own service, which admits a synthetic submit from the installed client
  and refuses each missing piece with its diagnostic; it stops before any container, so it is not a run on a node.
  The CI job `forgenode-installed-acceptance` (added, not yet run) installs that bundle on an arm64 runner and runs
  synthetic runs through the installed service: acceptance, restart, cancel, relay loss, a worker tamper probe,
  wiring faults and credential revocation.

It is not done: the integration CI, the protected Linux guest run and the real-harness run are pending, so the
limit above still holds.
Design: `docs/adr/20261211-controlled-egress-relay.md`.

**Factory performance (WF-024).** A feature is authorized once: `spec.md` may carry `risk:`
(`low | standard | critical`, separate from `rigor:`, never lowered by edit) and an `envelope:`
of preauthorized operations and budgets, and the agents ask the operator only about four fixed
material classes (contract/AC change, security exception, external effect outside the envelope,
budget extension). `tasks.md` gains `completes-after:` next to `deps:` and a `## Pending
decisions` section whose open questions block only the tasks they name. Verification evidence
records revision, environment, policy and scope; the done gate reuses it only when every path
changed since is a declared non-input of that kind (`config/evidence-policy.yml`), and only
full-scope evidence closes a feature. `scripts/context-pack.py` gives each dev agent its task,
ACs, cited plan sections, dependencies, security invariants and file scope instead of the whole
corpus. Mandatory gates are unchanged at every tier. Design and limits:
`docs/adr/20261210-revision-bound-evidence.md`, `specs/20261210-factory-performance/`.

**Native execution profile (WF-024, opt-in).** `profile: native` (or `/wellforge:orchestrate
--profile native`) lets the coding agent plan and build on its own between two deterministic
steps: `scripts/native-gate.py prepare` refuses critical or unknown footprints before any code
and checks the mandatory tools can run; `verify` recomputes risk from the actual diff, checks
scope and authorization, validates one independent `reviewer` pass bound to the delivered
revision, runs or reuses (only while its inputs are unchanged) every mandatory check, and
returns exactly one outcome: accepted, remediation required, or incomplete. No PO/architect/QE/
eval stages or plan/tasks artefacts; the guarantees are the same checks. Low/standard risk only;
risk-v2 keeps ordinary routes at standard (with SAST, secret scan, audit and an OWASP-aware
review) and auth, secrets, payments, crypto, migrations and critical paths at critical, by path
and by changed line. `full` stays the default. Mandatory checks include a mutation workflow CI requires and the
project's own policy (`.forge/verification-policy.yml`); SAST runs CI's exact rulesets or
is blocked. The gate ignores a narrative PASS; it does not resist deliberate edits to
its own worker-writable records, so its assurance assumes trusted execution, and untrusted
autonomous runs need a trusted CI or independent verifier. Design and limits:
`docs/adr/20261210-native-profile-and-risk-v2.md`.

**Headless runner (WF-009, trusted development only).** `wellforge-plugin/scripts/forge-sched.py`
runs WF-007 runs through WF-008A workers with nobody at a terminal. `serve --state <dir>` is a
foreground process you start yourself (no daemon, no boot unit); `submit <request.json>`,
`status <run>`, `list`, `cancel <run>`, `approve`/`reject <run> <task> ...` and `reconcile` talk to it
over a local socket, and `doctor` reports readiness, never prompting. The state dir (0700) holds
`runner.json` (`wellforge-runner/1`: adapters, concurrency, backends, the node record) and
`operators.json` (uids and their `operator`/`approver` roles). It needs a `trusted_development` node
record (`forge-worker.py node provision`), a Python linking SQLite 3.51.3+, an envelope the node can run
(checked at submit against the worker layer's own matrix, before any run row or credential check: on a
trusted-development node the host backend takes only `network_policy: unrestricted`), runner-owned state that is
owner-only (created so whatever the operator's umask; state found group/other-writable or foreign is refused with
`state_unsafe` by `serve` and `doctor`, never repaired), for a `native` request a source repository with
complete history (the base's whole ancestry is fetched and checked; a shallow clone is refused at submit with
`history_incomplete`, and the gate never judges truncated history; a `native` request on the container backend
is accepted only where the node runs the trusted history verifier, the published verifier image named in the node's
container config (WF-008C), and is otherwise refused at submit with `verification_unavailable` /
`native_history_unavailable`, since its workers get a depth-1 history), and, for the `claude-code` adapter, a one-time official login into the runner's own config dir,
on **Linux** (on macOS the login sits in the Keychain, out of the isolated HOME's reach, so headless subscription
authentication there is deferred and readiness refuses it with the reason; the subscription login is the only
supported credential mode, and `api-key` is a reserved mode that readiness refuses until a later feature wires it)
([Installation](docs/INSTALLATION.md#headless-runner-on-a-trusted-development-node)). The adapter never loads a
repository's Claude Code settings (`--setting-sources user`: no repository permission rule, hook, key helper,
endpoint, model or MCP server; AGENTS.md and CLAUDE.md are still read as instructions), verified against the
pinned CLI with a hostile fixture; these are Claude Code's controls, not an OS sandbox. **Trust model:**
the gateway authenticates the kernel peer uid and offers a closed command set, but every process
running as your uid, host workers included, can reach it and write the run store and `repo.git`,
approvals included; on a WF-008B Linux node the same scheduler runs as a separate service identity instead (see
above). This is trusted automated execution, not autonomous operation. **Limits:** on macOS the host backend cannot prove a worker's process group has ended, so a
host attempt there ends `needs_human` and its native verdict stays unverified, while a CLI-started
runner cannot yet run container attempts (image and runtime provisioning is WF-008B), so on macOS no
CLI-started run reaches a verified verdict unattended yet; the full profile is verified with the fake harness only; one
live Linux acceptance of the real Claude Code adapter, with its current launch configuration, closed `accepted`
on a disposable VM (trusted development, host backend, subscription login; an earlier window closed `incomplete`
because its fixture's criterion had no proof); macOS live login, the container backend and Codex execution are
unverified.
Design: `docs/adr/20261211-trusted-runner-session.md`, `docs/adr/20261211-runner-delivery-snapshot.md`.

## Documentation

| Doc | For |
|---|---|
| **[Features](docs/FEATURES.md)** | what WellForge does — the 6 pillars in detail |
| **[Installation](docs/INSTALLATION.md)** | machine setup — brew fast path or manual |
| **[Quick start](docs/QUICKSTART.md)** | idea → running project in ~30 minutes |
| **[Team onboarding](docs/ONBOARDING.md)** | rolling WellForge out to a team: what the lead sets up, day one, one feature end to end, what to do when something is red |
| **[Versioning](docs/VERSIONING.md)** | why there are four tag series (`vX.Y.Z` templates, `gates-vN` gates, `plugin-vX.Y.Z`, `cli-vX.Y.Z`) and how each reaches a project |
| **[Releasing](docs/RELEASING.md)** | the release-candidate checklist for each of the four series: the commands to run and the evidence to keep, pinned to the code by a test |
| **[Pilot evidence](docs/pilot/EVIDENCE.md)** | what the pilot proved: two measured feature flows, six blocking gate categories shown red in real CI (9 negative cases on draft PRs), with the gates not exercised listed, upgrade runs, the findings and the known limitations |
| [PLAN.md](docs/plans/PLAN.md) · [rigor tiers](docs/plans/PLAN-rigor-tiers.md) | build roadmap, per-phase status, honest deviations |

## Under the hood

Three layers, because no single mechanism covers everything:

| Layer | Vehicle | Covers |
|---|---|---|
| [`wellforge-plugin/`](wellforge-plugin/) | Claude Code / OpenCode plugin — commands, agents, skills, hooks, MCP | spec workflow, agent team, orchestration, local enforcement |
| [`copier.yml`](copier.yml) + [`templates/`](templates/) | [Copier](https://copier.readthedocs.io) monorepo template, semver-tagged ([contract](templates/_shared/CONTRACT.md)) | scaffolding, releases, lifecycle upgrades |
| [`.github/workflows/`](.github/workflows/) + [`gates/`](gates/) | reusable GitHub Actions + central thresholds | quality gates (CI enforcement) |

Fleet view across all your generated projects: [`scripts/fleet-status.sh`](scripts/fleet-status.sh).

**Other AI tools:** the plugin is the source of truth; [`adapters/`](adapters/) *generates*
tool-native files from it — [Codex](adapters/codex/) (`.agents/skills/`, `.codex/agents/`,
hooks + MCP, invoked as `$wf-*`; or the native Codex plugin: `codex plugin marketplace add
matteocodogno/wellforge`, then `$wf-setup` in each project), [OpenCode](adapters/opencode/) (`.opencode/`) and
[GitHub Copilot](adapters/copilot/) for VS Code (`.github/` prompts, chat modes, instructions
+ MCP, invoked as `/wf-*`). Codex is the closest to Claude Code: parallel subagents and the
plugin's own hook scripts, unchanged — but no worktree isolation, so implementation batches
run sequentially. Copilot reaches the workflow + agents + skills + MCP and leans on CI gates +
a generated `lefthook.yml` instead of local hooks. What each tool can and cannot do — per
capability: native, emulated by WellForge, partial, unsupported or still unknown, and whether
that is declared or verified — is the generated [capability matrix](docs/HARNESS-CAPABILITIES.md),
rendered from one declaration per tool (the [harness contract](adapters/contract/CONTRACT.md)).
These adapters generate files and never run a session; a runtime adapter that drives one is
planned for Claude Code and Codex. See [multi-tool support](docs/plans/MULTI-TOOL-SUPPORT.md).

## Status

All 6 pillars built and E2E-tested, plus rigor tiers and release management. Works with
**Claude Code, Codex, OpenCode, and GitHub Copilot** (VS Code) — the last three via adapter. There are
four independent series that move independently (template, gates, plugin, CLI), see
[versioning](docs/VERSIONING.md); a release candidate follows the [checklist](docs/RELEASING.md).
The Phase 7 pilot is closed: seven projects green in CI, a feature flow measured on the two
application presets, six blocking gate categories shown red in real CI (coverage, secret scan, dependency
audit, lint, commit-lint, linear history), and the upgrades proven — including what went wrong
along the way and the blocking gates that were not exercised. See [pilot evidence](docs/pilot/EVIDENCE.md).

Built for any team. **[MIT licensed](LICENSE).**

**Contributing:** start with [CONTRIBUTING.md](CONTRIBUTING.md) — setup, where each kind of
change goes, which of the four tag series it bumps, and what a PR must show. PRs to
`templates/` and gate thresholds are especially welcome: that review is the single discretion
point of the quality system.

**Security:** [SECURITY.md](SECURITY.md) — how to report a vulnerability privately, and the
threat model for the plugin as installed on a developer's machine (what the hooks run, what
the MCP servers are, and what the plugin does and does not do about prompt injection).

<p align="center">
  <img src="site/brand/icon-192.png" width="72" alt="Forgey"><br>
  <i>"Now go build something. I've got the setup."</i><br>
  <sub>Forgey</sub>
</p>
