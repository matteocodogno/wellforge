# Plugin migrations — project-side changes, per plugin minor

`.forge/manifest.json` (or `.forge/adoption.json`) records which **plugin** version last set
a project up. This file records what changed on the *project* side since — the things a
newer plugin expects to find that an older one never created.

**Read by `/wellforge:upgrade`**, which compares the recorded `plugin.version` against the
running one and applies or surfaces every entry in between. `/wellforge:doctor` reports the
gap without acting on it.

**It ships inside the plugin** (`<plugin root>/PLUGIN-MIGRATIONS.md`), so the plugin that
runs always carries exactly the notes up to its own version — in a project, with no
wellforge checkout and no network. It lived in the repo's `docs/` until 2.62.1, and a
marketplace install (which ships only `wellforge-plugin/`) could not read it: an upgrade
from 1.6 reported the notes unreachable and, correctly, refused to call the project migrated.

## What belongs here

Only changes a **project** must absorb: a `.forge/` schema bump, a new hook that needs a
`.gitignore` entry, a renamed frontmatter field, a file the plugin now expects. Plugin-internal
changes — a reworded skill, a new command, a tighter guard — do **not** belong here: they
travel with the plugin and need nothing from the project.

The test: *would a project set up by the older plugin be wrong, incomplete, or noisy under
the newer one?* If no, it is not a migration.

## Format

Each entry: the minor it landed in, whether it is automatic or needs a human, and what to do.
An entry with no project-side action still gets a line saying so — silence is ambiguous
between "nothing to do" and "nobody wrote it down".

---

## 2.84.1 — stabilization: hook isolation and the Codex guard handoff

**Codex projects: re-run `$wf-setup`, and trust the plugin's hooks again. Claude Code projects: nothing.**
- **Codex — re-run `$wf-setup`** (add `--hooks` where the project already has project hooks; they are refreshed
  either way). It adds `.codex/wellforge/scripts/codex-hooks.py`, which `$wf-doctor`'s preflight now uses to ask the
  Codex runtime which guards it runs, and, with project hooks, `.codex/wellforge/hooks/codex-hooks.py` plus the
  handoff record (outside the repository). Commit what it writes. Until then the 2.84.0 project files stay
  consistent: an older project copy never steps aside, so plugin and project guards both run.
- **Codex — trust the plugin's hooks again in `/hooks`.** Its hook files changed, so Codex lists them as modified
  and does not run them until they are reviewed. The preflight says so (`hook delivery` FAIL; refused unattended),
  and it now requires all five guards delivered, `post-test-silencer-guard` and `subagent-decisions-guard` included.
- **Codex — behaviour change.** The plugin's hooks no longer step aside because `.codex/hooks.json` mentions the
  project runner. With plugin and project hooks both installed, every guard now runs in both copies (a refusal can
  be reported twice); only the informational hooks (session start, lint, subagent trace) step aside in
  the project's copy, on a verified handoff (`$wf-setup --hooks`, or the next session start).
- **Codex native — the done gate runs.** The native package's post-spec-guard now finds a verified `forge-state.py`;
  on 2.84.0 every `status: done` edit was reported "not verified" (advisory interactively). Nothing to do.
- **Repository contributors:** `gates/hooks/pre-push` and `scripts/check-all.sh` clear git's repo-local environment,
  so a release tag can be pushed from a linked worktree without the self-tests writing into the real repository
  (issue #11). `scripts/setup-git-policy.sh` links the hooks; nothing to re-run.

## 2.84.0 — controlled egress (WF-008C)

**Nothing to run in a project; one node-level change an administrator must absorb.** (specs/20261211-controlled-egress)
- **Project-side action:** none. No command, hook, guard, `.forge/` file or run-state store changes for a project;
  the controlled-egress relay, the synthetic acceptance profile and the Claude Code harness image are node features,
  used only on a node an administrator installed with `forge-node.py`.
- **Node: the classic Docker image store (WF-008B amendment).** The node's dedicated rootless dockerd now reads a
  root-owned `/etc/wellforge/docker-daemon.json` (`containerd-snapshotter` off, `overlay2`) through `--config-file`;
  `install`, `verify`, `doctor` and the service refuse any other effective store (`image_store_unsupported`). A fresh
  or empty node switches on reinstall. A node whose runtime already holds images, containers, volumes or networks
  under another store is refused `image_store_migration_required` and changes nothing: follow the migration procedure
  in docs/NODE-DEPLOYMENT.md ("Image store"), then reinstall, pull the pinned images again and re-register the runtime.
- **Node: harness images stay local.** `forge-node image derive-harness --harness claude-code` builds the Claude Code
  harness image on the node from the official pinned binary; it is never published, pushed or exported.

## 2.83.0 — headless runner (WF-009) and node deployment (WF-008B)

**One cumulative release.** `plugin-v2.83.0` is the first tag after `plugin-v2.80.0`: the 2.81.0 and 2.82.0
entries below were never published on their own and ship in this release. `/wellforge:upgrade` from 2.80.0
takes 2.81.0, 2.82.0 and 2.83.0 in order. The listing icon and metadata added to `plugin.json` (displayName,
icon, homepage, documentation and support URLs) are plugin-only: no project-side action.

### Headless runner (WF-009)

**Additive, operator-started; one automatic store migration.** (specs/20261211-headless-runner) The plugin gains
`scripts/forgesched/` and `scripts/forge-sched.py` (`serve`, `submit`, `status`, `list`, `cancel`,
`approve`/`reject`, `reconcile`, `doctor`): a runner you start yourself on a `trusted_development` node. Nothing in
`implement`, `orchestrate`, `eval` or `spike` calls it.
- **WF-007 store v3 (automatic, forward-only).** The first command that opens an existing v1 or v2 store
  (`forge-run.py`, `forge-worker.py`, `forge-sched.py`) migrates it to v3 in one transaction (the runner's tables;
  additive, every existing row kept). A v2 client — plugin 2.81.0/2.82.0 development builds, or a stale project-local
  copy — that opens a v3 store is refused with `schema_unsupported` and writes nothing; nothing is downgraded.
  Back the store up first if it matters (`sqlite3 .backup`).
- **Codex projects:** re-run `$wf-setup` after the update (as after every plugin update), so the project-local
  `.codex/wellforge/scripts/forge-run.py` is a v3 client.
- **Project-side action:** none beyond the Codex refresh above.

### Node deployment (WF-008B)

**Additive, opt-in, administrator-run; nothing to migrate.** (specs/20261211-autonomous-deployment.) The plugin gains `scripts/forgenode/` (a standard-library
Python package) and `scripts/forge-node.py` (its command line: `stage`, `plan`, `install`, `verify`, `uninstall`,
`credential set|remove|status`, `doctor`, and the service-manager modes `bootstrap` and `service`).
- **No existing behaviour changes.** No command, hook, guard, skill flow, `.forge/` file or run-state store is
  different; nothing in `implement`, `orchestrate`, `eval` or `spike` calls the new code, and `forge-worker.py`'s
  checks are unchanged. A project set up by an older plugin is neither wrong, incomplete nor noisier under this one.
- **Host-level, not project-level.** `forge-node.py` provisions a dedicated execution node (service identity,
  protected installation, launchd/systemd definitions, credential slots). Only an administrator runs it, on purpose;
  `install`, `uninstall` and `credential` refuse to run without root, and `plan`, `verify` and `doctor` change nothing.
- **Project-side action:** none.

## 2.82.0 — factory performance (WF-024)

**Nothing to run; one behaviour a feature in flight will notice.** (specs/20261210-factory-performance)
- **Additive frontmatter and task grammar.** `risk:` and `envelope:` in spec.md, `completes-after:`
  and `## Pending decisions` in tasks.md are optional; existing specs and `deps:` keep their meaning.
- **Evidence-bound done gate (automatic, conservative).** QE and security verdicts from traces
  started on or after 2026-12-10 need an `evidence` record (written by `/wellforge:implement` from
  this version on). A feature in flight across the upgrade whose last QE/security run came from an
  older plugin fails the gate with "has no evidence record" — **re-run QE (and the security
  review at production) once**. Eval reports without `revision:` keep the legacy staleness rule
  until the next `/wellforge:eval`.
- **Optional:** `.forge/risk-policy.yml` with `critical_paths:` (and `critical_content:` regexes)
  adds project paths or changed-line patterns that make a change critical risk.
- **risk-v2 (automatic).** A change touching only ordinary routes/handlers/middleware/controllers
  now derives `standard` (it was `critical` under risk-v1); every other security trigger, critical
  path and critical changed line stays `critical`. The full profile's mandatory gates are
  unchanged at every tier — risk changes ceremony and native eligibility only.
- **Native profile (opt-in, nothing to run).** `profile:`, `footprint:` and `base:` are new optional
  spec frontmatter fields; absent means the full profile, exactly as before.
- **Optional:** `.forge/verification-policy.yml` with `required: [<check ids>]` makes those checks
  mandatory for native runs (add-only; an invalid file refuses rather than being ignored). The
  native SAST check runs CI's rulesets including `p/typescript`, so it needs semgrep.dev; offline
  it is `blocked` and the native outcome is incomplete.
- **Native authorization is stricter.**
  - Commit the spec on its own, then run `native-gate.py prepare`. An uncommitted spec, and
    code committed with the spec or between it and `base:`, are refused at prepare and
    incomplete at verify.
  - Lowering `rigor:` after prepare is an authorization change.
  - Changes to `.forge/` (other than `runs/`) and to code under the feature's spec directory
    are no longer ignored as bookkeeping.
- **Evidence scope (R-B2, automatic).** A QE/security evidence record with no `scope` counts as a
  full run only when its trace started before the evidence policy's `enabled_since`; a newer one
  fails the gate until QE (or the security review) is re-run and records `scope: full`.
- **Run traces:** `agents[].effort` (optional, `unknown` when the harness did not report it) beside
  `agents[].model`; `run-report.py --json` lists both per agent as `agent_profiles`.
- **Security-trigger matching fix (automatic).** Path rules for dot-directories now match.
  Before, `.github/x` was normalised to `github/x`, so a project's `.forge/risk-policy.yml`
  entries or trigger patterns under a dot-directory never fired. A change under such a path
  can now dispatch the security review or derive `critical` where it did not before.

## 2.81.0 — worker and workspace isolation (WF-008)

**Additive library and CLI; nothing to migrate.** The plugin gains `scripts/forgeworker/` (a
standard-library Python package) and `scripts/forge-worker.py` (a command line over it), and the
WF-007 run-state store moves from schema v1 to **v2** (specs/20261207-workspace-isolation).
- **No existing behaviour changes.** No command, hook, guard, skill flow or `.forge/runs/` trace is
  different; nothing in `implement`, `orchestrate`, `eval` or `spike` calls the new code. A project
  set up by an older plugin is neither wrong, incomplete nor noisier under this one.
- **WF-007 store v2 (automatic, forward-only).** The first `forge-run.py` or `forge-worker.py`
  command that opens an existing v1 store migrates it to v2 in one transaction (new obligation tables,
  triggers; every v1 row and the released v1 client's behaviour are preserved, and an interrupted
  migration leaves a usable v1 store). Back the store up first if it matters (`sqlite3 .backup`).
  A store that is already newer is refused (`schema_unsupported`); nothing is downgraded.
- **Development-only v2 databases.** WF-007 schema v2 was never released. A v2 database created
  by an earlier development build (before remediation round 2) is **not** silently treated as upgraded
  and is **not** destroyed: `doctor` and the worker negotiation refuse it as `schema_unsupported`
  (reason `dev_schema_outdated`) and leave it untouched. There is no automatic repair; recreate that
  store. Stores created by 2.80.0 are v1 and migrate normally.
- **New CLI, nothing required.** `forge-worker.py` (`check`, `doctor`, `run`, `cleanup`, `cancel`,
  `reconcile`, `inspect`, `runtime register|retire|cleanup`, `image verify`, `node provision|reprovision`) only does anything when you run it. The container backend needs a Docker daemon and a
  node provisioned by the deployment feature (WF-008B); on a development machine the `host` backend
  runs with no isolation claim. Python >= 3.9 for `forgeworker`; the store it talks to keeps the
  SQLite >= 3.51.3 rule of 2.80.0.
- **Project-side action:** none.

## 2.80.0 — durable run state (WF-007)

**Additive library and CLI; nothing to migrate.** The plugin gains `scripts/forgerun/` (a
standard-library Python package) and `scripts/forge-run.py` (a command line over it), which keep
run state in a local SQLite store (WF-007, specs/20261206-durable-run-state).
- **No existing behaviour changes.** No command, hook, guard or `.forge/runs/` trace is different;
  `implement`, `orchestrate`, `eval` and `spike` still write traces exactly as before and none of
  them reads or writes the store. A project set up by an older plugin is neither wrong, incomplete
  nor noisier under this one.
- **Prerequisite, for `forge-run.py` only.** The SQLite linked into the running Python must be
  3.51.3 or later (the WAL-reset corruption fix). A macOS system Python, Homebrew's older builds and
  distribution Pythons are refused with `sqlite_unsupported` (exit 3) before anything is created;
  a mise/uv-managed Python 3.12-3.14 qualifies. Nothing else in the plugin has this requirement, so
  a project that never runs `forge-run.py` needs no change.
- **Store location.** `<git-common-dir>/wellforge/run-state/runstate.sqlite3`, inside `.git`, in a
  private `0700` directory (the `wellforge/` parent is shared with the stop hook and left alone),
  shared by every worktree of the repository and never committed. A database at the earlier path
  `wellforge/runstate.sqlite3` is refused with `store_relocated` (exit 3), not migrated: nothing was
  released with it. A directory that is not a git repository uses
  `.forge/state/` (it writes its own `.gitignore`). `doctor` creates nothing; the store appears only when a `forge-run.py` command opens it for work.
  Local disk only; back it up with `sqlite3`'s `.backup` or `Connection.backup()`, never by copying
  the main file alone while a `-wal` file exists.
- **Project-side action:** none.

## 2.79.0 — workflow as code: security review beside QE, official eval after the last task

**Behaviour change, no project file to edit.** The tier pipelines are now data
(`config/workflows/`, `workflow/0.1`, not stable) with a compiled plan per tier. Behaviours
change only where listed (WF-006, specs/20261205-workflow-as-code); every blocking check still
blocks.
- **Security review order (K4).** `/wellforge:promote … --to production` ran the security review
  after the eval, and implement and orchestrate's mvp pipeline ran it before or after QE. Every
  command now dispatches it in parallel with QE, both on one recorded revision (`revisions` in
  the run trace, additive), before the eval. A fix round triggered by a QE or security finding
  changes that revision, so QE (and the security review, when the fix touched its scope, always
  at production) re-runs on the new revision before the eval, and the recorded revision is the
  final one; a verdict on an older revision is stale. Why: one rule, and verdicts that name the
  code they judged. **To keep the old behaviour:** run the steps by hand in the old order — QE, then
  `/wellforge:eval`, then the security review as `/wellforge:implement`'s Step 3b — and record
  the trace yourself; the done gate reads the same verdicts either way.
- **`/wellforge:eval` precondition (K6).** The official eval — the report `/wellforge:done`
  reads — now refuses unless every engineering task is checked; it used to accept "all or
  nearly all". The one exempt task is the single canonical closing task `/wellforge:tasks`
  always appends ("all gates green, spec status → done"), which can only be ticked after the
  eval passes. `forge-state.py` identifies it structurally (the phrase in its title, `refs:
  all ACs`, a `touch:` inside the feature's own `specs/` directory), never by position; a
  missing, duplicate or ambiguous closing task exempts nothing, and the done gate still needs
  every task, the closing one included. Why: "nearly all" let an official report be written
  while engineering work was still open, and the report the done gate reads should describe
  finished work; ticking the closing task afterwards does not stale the report, because the
  done gate ignores changes under `specs/`. **If your existing closing task does not match**
  (its `touch:` also lists a path outside its own spec directory, such as `.forge/runs/*` or
  code, or its `refs:` is a list of ACs), `forge-state.py` reports `closing_status: malformed`
  with the offending field or path in `closing_reason`, exempts nothing, and the official eval
  refuses until that task is ticked. Before the eval, bring it to the canonical format shown in
  `/wellforge:tasks`: `refs: all ACs`, `touch:` `specs/<id>-<slug>/*` and nothing else (move
  any other path to an engineering task), the title phrase unchanged. **To keep the old
  behaviour:** stay on plugin
  2.78.x. An early diagnostic eval that no gate reads is planned as WF-011.

## 2.78.1 — guard follow-ups: exact fields, truthful messages, adapter doctors

**Action: none.** Follow-ups from WF-002's reviews (specs/20261203-guard-followups):
- `pre-file-guard` checks each tool's own field — a NotebookEdit on `notebook_path`, a Grep on
  `path` — never another field the payload carries; `pre-bash-guard` matches the tool name
  `Bash` in any case.
- The guards read their payload without `cat`; a missing base tool now says "restore the system
  directories (/usr/bin, /bin) on PATH, then restart the session" instead of naming a Homebrew
  formula; scripts started by bare name from their own directory still find their library;
  session-start also flags `BASH_FUNC_*` in a project's `.claude` settings.
- A test proves the six copies of the project-declared-override check agree.
- Codex: the doctor runs the guard preflight on a project with `$wf-setup --hooks` and prints
  the unattended verdict; OpenCode and Copilot doctors say it does not apply.
- Repo CI only: the Homebrew formula job runs on pull requests, main and `cli-v*` tags, so a
  missing macOS runner no longer blocks a plugin, template or gates release.

## 2.78.0 — the security guards no longer fail open when they cannot check a call

**Behaviour change, no project file to edit.** Until 2.77.x `pre-bash-guard`, `pre-file-guard`
and the `status: done` gate let a call through silently when they could not read their input
(no `jq`, a malformed payload, no pyyaml and no `uv`). From 2.78.0:

- **`jq` missing, `python3` present:** the guards read the payload with `python3` and apply the
  same rules. Nothing to do; `/wellforge:doctor` shows a WARN (a little slower per call).
- **No `jq` and no working `python3`:** a guarded call **asks** you (interactive) or is
  **denied** (unattended, and on Codex). The message names the missing prerequisite, the install
  command and "restart the session". **What to do: install `jq` (`brew install jq`) and restart
  the session.** The same split applies to the done gate without pyyaml/uv (`brew install uv` or
  `pip install pyyaml`): advisory interactively, a refused write when unattended.
- **Unattended** means `WELLFORGE_UNATTENDED=1`, `CI=true` (or `CI=1`), or a hook payload whose
  `permission_mode` is `dontAsk` or `bypassPermissions`. `auto` stays interactive. If you run
  Claude Code in CI or as a scheduled agent, make sure the runner has `jq` (or `python3`) and, in
  a WellForge project, pyyaml or `uv` (`/wellforge:doctor`, or the preflight, tells you).
- **Launchers** (a script or job that starts `claude -p`): run
  `wellforge-plugin/scripts/guard-preflight.sh --unattended` first and stop on a non-zero exit.
  A SessionStart hook cannot refuse a session, so the preflight is the only place the launch is
  refused before the agent starts. `/wellforge:doctor` prints the same verdict ("an unattended
  launch on this machine would be allowed/refused, because …").
- **Override, unsafe:** `WELLFORGE_ALLOW_DEGRADED=1` in the launching environment keeps the old
  behaviour (the call proceeds unchecked) and prints a WARNING on every call it lets through. Use
  it only on a machine where you accept running without these guards.

The OpenCode and Copilot adapters do not depend on `jq` and are unchanged; the Codex package
denies instead of skipping the guards when it has no parser. The advisory hooks
(`post-test-silencer-guard`, `subagent-decisions-guard`) stay advisory in every mode.

## 2.77.2 — mutation tools install with retries; new specs always get a date id

**Action: none.** The product-owner agent and `/wellforge:spec` numbered a new feature `007`
after a project's legacy 3-digit specs in 2 prompt-eval runs of 3; both now say the id is
today's date even there, taken from `date +%Y%m%d`. Also: `run-mutation.sh` installs cargo-mutants and gremlins with up to three
attempts before running them. mise occasionally fails a download's verification at random
(jdx/mise#16285, #16287), and the mutation step reported that as a failed run. The gates use
their own copy of the script, so projects on gates-v23 get this without a plugin update.

## 2.77.1 — one skill sentence fixed

**Action: none.** `hono-ts-backend/references/project-setup.md` had a garbled sentence about
how its version pins are checked against the hono-react preset; it now reads correctly. No
behaviour changes.

## 2.77.0 — measured cost works on more machines

- **Projects: nothing to do.** The OTel sink no longer asks DNS for its own name before
  binding (HTTPServer does a reverse lookup of 127.0.0.1 on start). Where the resolver
  stalled on that lookup, for example Homebrew Python 3.14 on macOS, the sink never opened
  its port, and sessions with the cost export on silently recorded no measured cost. The
  react-ts-vite skill's ESLint example matches template v1.1.0 (ESLint 10, the two classic
  react-hooks rules).

## 2.76.0 — the Node skills speak zod 4 and their examples compile

- **Projects: nothing to do.** `hono-ts-backend` and `react-ts-vite` teach the stack the
  hono-react preset pins since template v0.19.0: zod 4 idioms, `@hono/zod-openapi` 1 typed
  responses and the component registry, Biome 2, TypeScript 6. Every example that stands
  alone type-checks against those pins (the repository's CI checks it on every push). An
  agent writing code from the skills in a project still on the old pins will produce zod 4
  code there: take template v0.19.0 first.

## 2.75.0 — rigor budgets calibrated, and what the first measured features found

- **Projects: nothing required. Two optional actions for adopted projects.** If
  `.github/workflows/quality*.yml` has no `quality-mutation.yml` job, re-run `/wellforge:adopt`
  (or add the job as a generated project has it). Then add `.forge/runs/.events.jsonl` to
  `.gitignore`.
- **Budgets** (`config/rigor-budgets.yml`, advisory): calibrated from one measured feature
  per tier (OTel basis). Ceilings per feature / per run: spike $2 / $1.50, mvp $10 / $4,
  production $20 / $10, up from $1 / $0.50, $4 / $1.50 and $12 / $4. A feature that
  `/wellforge:triage` flagged as over budget under the old values may now read within.
- **Fixed:**
  - Closing a feature after ticking its last task no longer reads as drift.
  - QE finds the project's CI at the repository root, including `quality-<slug>.yml` in a
    monorepo, and reads a CI run as evidence for the scans it cannot run locally.
  - A spike and every orchestrate invocation record a run window, so measured cost reaches
    the run, the spec and plan phases included.

## 2.74.1 — what the pilot found in new, adopt and upgrade

- **Projects: nothing to do.** `/wellforge:new` now commits the lockfiles its first install
  creates, without which the gates' frozen installs fail on the first push. `/wellforge:adopt`
  works for a project in a subdirectory of its repository: CI at the root named and scoped
  per project, release tags `<slug>-v*`. It also pins a `mise.toml` for Node projects, whose
  gate installs pnpm through mise. An adopted Node project without one has a red gate:
  re-run `/wellforge:adopt` to add the **mise toolchain** layer.
  `/wellforge:upgrade` reads the subdirectory from `answers.repo_path`.

## 2.74.0 — projects in a subdirectory of their repository

- **Projects: nothing to do.** `/wellforge:new` inside an existing git repository now asks
  where the project goes and generates it in a subdirectory (template v0.18.0, `repo_path`);
  `/wellforge:upgrade` updates such a project from the repository root with its own answers
  file. Open the session in the project's directory.
- Fixed along the way, and they matter at the root too: the Stop hook's drift check accepted
  a `tasks.md` change in ANY feature as the re-sync for every changed spec. It now needs the
  tasks.md of the same feature, so a Stop that passed before may now block, correctly, until
  `/wellforge:tasks <slug>` re-syncs that feature. In a session opened in a subdirectory
  project, the drift check, `forge-state.py` (dirty drift, the lifecycle exemption),
  `post-spec-guard` (rigor-down, reopen, tasks re-sync) and `post-test-silencer-guard`
  resolved paths from the repository root and silently did nothing. They now work there.

## 2.73.0 — the session says when the guards are off

- **Projects: nothing to do.** When `jq` is missing (any repository) or neither python3 with
  pyyaml nor `uv` is available (WellForge projects), the session now starts with a
  `WELLFORGE WARNING — guards are off` block and `/wellforge:doctor` reports a FAIL: the guards
  still fail open, you are told. Also in this release: `post-lint` formats a project that has
  only a `.prettierrc` or `.eslintrc*` (it skipped them) and no longer runs eslint on `.json`.
  And the dev agents may now commit a non-secret, test-only env file when a suite depends on
  a gitignored local one — always after reporting the `ENV-FAULT`, as its own commit and a
  `DECISIONS:` line (`systematic-debugging`).

## 2.72.0 — `/wellforge:adopt` wires the Rust, Python and Go gates

- **Projects: nothing to do.** An adopted project keeps what it has. Re-running
  `/wellforge:adopt` on a Rust (Cargo), Python (uv) or Go repository adopted earlier now offers
  the **Quality gates** layer, which was missing for those stacks: interface checks first
  (`Cargo.lock`; `uv.lock` with ruff, mypy, pytest and pytest-cov as dev dependencies; `go.sum`
  and clean gofmt/golangci-lint), a `mise.toml` added when there is none (these gates install
  their toolchain through mise, pinned to the versions the project already uses), and a
  coverage baseline measured the way each gate measures it.

## 2.71.0 — `/wellforge:new` knows the Go preset

- **Projects: nothing to do.** `/wellforge:new` can now recommend `go-service` (a Go service,
  backend only, on the standard library's router), and the template-extraction gap check knows
  it. A new `go-service` skill carries the preset's conventions for `backend-dev`; the other
  backend skills hand a `go.mod` repository over to it. QE's mutation pass covers Go modules
  (gremlins, fetched for the run by mise; no project change). The `rust-axum` and
  `python-django` skill descriptions lost their "Covers …" tails (session budget; the bodies
  are unchanged).

## 2.70.0 — `/wellforge:new` knows the Django preset

- **Projects: nothing to do.** `/wellforge:new` can now recommend `python-django` (a Python API
  service, backend only), and the template-extraction gap check knows it. A new
  `python-django` skill carries the preset's conventions for `backend-dev`; the other backend
  skills hand a Django repository over to it. QE's mutation pass covers uv projects (mutmut,
  run as a uv tool; `pyproject.toml` restored after the run).

## 2.69.0 — `/wellforge:new` knows the Rust preset

- **Projects: nothing to do.** `/wellforge:new` can now recommend `rust-axum` (a Rust service,
  backend only) next to the other application presets, and the template-extraction gap check
  knows it. A new `rust-axum` skill carries the preset's conventions for `backend-dev`;
  `hono-ts-backend` and `springboot-scaffold` hand a `Cargo.toml` repository over to it.
  QE's mutation pass covers Cargo packages too (cargo-mutants, fetched for the run by mise;
  `mutation-report.py` reads its `outcomes.json`). Nothing changes in an existing project.

## 2.68.0 — mutation reports

- **Projects: nothing to do.** The plugin ships `scripts/mutation-report.py` and
  `scripts/run-mutation.sh` (so do the adapters' deterministic layers), the pair behind the
  new advisory `quality-mutation.yml` gate. The gate is not called by a generated
  `quality.yml` yet — that needs a `gates-v*` tag that contains it.
- **QE runs a mutation pass** on what a feature changed (Vitest packages with Stryker; Maven
  packages, Kotlin or Java, with PIT — added to `pom.xml` for the run only and restored): it writes tests
  from the surviving mutants and commits `specs/NNN-slug/mutation.json`, a new optional
  file in the spec dir. Stryker is added for that run only — `package.json` and the lockfile
  are restored — so no project dependency changes. Its row in `qe-report.md` is advisory at
  every tier and never makes a verdict FAIL or BLOCKED.
- **The mutation row in `qe-report.md` can now fail at `production`.** It is judged like the
  CI gate: on the lines the feature changed (`mutation-report.py --changed-lines`), against
  the gate's threshold (60%, provisional) or the project's `mutation-score-baseline`. `mvp`:
  still advisory. No project file changes.
- The eval rubric is now **`default-v4`**: `test_quality` reads `mutation.json` as its
  measured evidence, and every dimension's `note` now reaches the CI judge (it was in the
  rubric and never sent). Earlier `eval-report.md` files keep the version they were scored
  against.

## 2.67.0 — an advisory UI-slop check, and a redesign pipeline that uses it

- **Projects: nothing to do.** New `scripts/slop-check.py` + `config/slop-signs.yml` ship
  with the plugin (and with the Codex, Copilot and OpenCode adapters' deterministic layer);
  the `frontend-design` skill's quality floor now runs it. It reads UI files and writes
  nothing. A line that keeps a deliberate sign can carry a `slop-ok: <reason>` comment;
  nothing requires one.
- The matching CI gate, `ui-slop.yml`, is not called by a generated `quality.yml` yet — it
  becomes available to projects with the first `gates-v*` tag that contains it.
- The eval rubric is now **`default-v3`**: a conditional `ui_craft` dimension (weight 10,
  floor 2), scored from `slop-check` whenever a feature's diff touches UI files. Earlier
  `eval-report.md` files keep the version they were scored against — nothing to re-run. A
  project calling `quality-eval.yml` picks it up with the next `gates-ref` bump.
- `/wellforge:orchestrate` gains a **redesign** pipeline (designer audit → gate →
  frontend-dev passes → re-review → QE). Its records go in `docs/design/redesign-<slug>/`,
  created on first use; snapshots of a live site go under the already-ignored
  `.forge/design/`. Nothing to set up.

## 2.66.0 — a red test is never silenced, mechanically

- **Projects: nothing to do.** A new `PostToolUse` hook, `post-test-silencer-guard.sh`,
  refuses an edit to a test file that ADDS a skip / disable / focus marker (`it.skip`,
  `.only`, `xit`, `@Disabled`, `@Ignore`, `@pytest.mark.skip`, `t.Skip` …) and asks for the
  revert. It only fires in WellForge projects, and only on a rise in the count: a skip that
  was already there is never blamed on the edit next to it.
- **If you need a skip on purpose** (quarantining a known-broken test), make that edit
  yourself; the guard asks the agent to hand it back to you rather than do it.
- **Codex projects: nothing to do** beyond the usual plugin update — the hook is ported
  (`PostToolUse` `apply_patch`, compared on disk against `HEAD`).

## 2.65.0 — measured cost from Claude Code's OpenTelemetry export

- **Projects: nothing to do.** Without the opt-in, nothing changes: `run-report.py` reports
  the estimate as before, and every existing `--json` field keeps its meaning. New fields
  sit beside them (`cost_source`, `cost_usd`, `cost_measured`, `basis` under `--budget`).
- **Developers who want measured cost: add the env block** from the observability skill's
  "Measured cost" to their **user** settings (`~/.claude/settings.json`), once per machine.
  A project's `.claude/settings.json` cannot do it: Claude Code ignores telemetry variables
  at project scope.
- `.events.jsonl` gains `session_start` lines when the opt-in is on. It is already
  gitignored in every template; readers older than this release would count those lines as
  token events with no tokens, so update the plugin before turning the export on.
- **Codex projects: nothing to do.** The sink and the hook change are Claude Code only.

## 2.64.1 — stack skills load for small edits too

- **Claude Code and Codex projects: nothing to do.** The `hono-ts-backend` and
  `kotlin-springboot` skill descriptions now lead with small-task triggers ("add a route",
  "create a migration"). They ship with the plugin, and the Codex package is regenerated
  in the same release.
- The new `route-*` prompt evals live in the plugin repo only and ship nothing to a project.
- No `.forge/` schema change.

## 2.64.0 — a `scout` agent maps the code before the architect

- **Claude Code projects: nothing to do.** The `scout` agent ships with the plugin.
  `/wellforge:plan`, `/wellforge:orchestrate` and `/wellforge:improve-architecture` spawn it
  before the architect works on existing code.
- **Codex projects: re-run `$wf-setup`** (needs a human, once). It copies the agents into
  `.codex/agents/`, so a project set up before this release has no `wf-scout.toml`, and the
  three skills above would ask for an agent that isn't there. `$wf-setup` is idempotent.
- No `.forge/` schema change. The SubagentStop events gained optional advisor fields in
  the same release. Older events still read correctly and nothing needs rewriting.

## 2.63.2 — a committed close no longer reads as spec drift

- `forge-state.py` exempted a lifecycle-only edit to `spec.md` (`status: done`, `done:`,
  `rigor:` …) only while it was **uncommitted**. Once the closing commit landed,
  `git log -1 -- spec.md` was that commit, newer than `tasks.md`, so every closed feature
  showed as drifted in `/wellforge:status` and `/wellforge:triage`, and the done gate failed
  — inviting a `/wellforge:tasks` re-sync that `/wellforge:done` says not to run.
- The drift check now dates `spec.md` / `plan.md` by their last commit that changed
  **content** (the body, or a non-lifecycle frontmatter field), skipping bookkeeping-only
  commits — the same rule already applied to uncommitted edits. A real requirement change
  after a close is still drift.
- **Action:** none. Features that showed false drift after a close read correctly once the
  plugin is updated; do not re-sync their `tasks.md` for it.

---

## 2.63.1 — the `pulumi-gcp-ts` skill pins the Pulumi CLI exactly

- The skill's pinned-versions table now says Pulumi CLI `3.274.1 (exact)`, matching template
  `v0.13.1`: a floating `"3"` resolved to 3.275.0, whose re-uploaded asset failed mise's
  cached checksum and broke `mise install` in every pulumi project. Agents that scaffold or
  review a Pulumi project now propose the exact pin instead of the floating major.
- **Action:** none for the plugin. Pulumi projects take the pin with template `v0.13.1`
  (`/wellforge:upgrade`).

---

## 2.63.0 — `/wellforge:release` loads the project's `RELEASING.md`

- `/wellforge:release` reads `RELEASING.md` at the project root: `## Before` checks run
  before the dry-run, `## After` steps after the tag (each outward-facing one with its own
  go), `## Never` rules beside the hard ones, and an optional `## Release` section that
  drives a project's own release tool instead of release-it. The file can add steps and
  rules, never remove the dry-run, the confirmation or the clean-tree check. Command-only
  lines are named as candidates for `.release-it.json` hooks.
- `/wellforge:adopt` writes `RELEASING.md` in the Release management layer — from the team's
  answers, commands into hooks — and, for a project that already has a release tool, a
  runbook describing that tool instead of stopping. An adoption that already has the
  release layer is offered "Release runbook" alone.
- The same text reaches Codex, Copilot and OpenCode: their generated release commands are
  checked to still name the file (`adapters/smoke-test.py`, check g).
- **Action:** scaffolded projects get the file with template `v0.13.0` (`/wellforge:upgrade`);
  adopted ones with `/wellforge:adopt` → "Release runbook". Without the file, the command
  works as before and says so.
- **CI note:** the `plugin-v2.63.0` tag's CI is red in one job, `generated-gates
  (pulumi-gcp-ts)`, from a stale mise checksum for Pulumi 3.275.0 — outside the plugin, whose
  content is unaffected. Fixed in template `v0.13.1` (exact Pulumi pin); the tag was kept, not
  re-cut, because it was already published.

---

## 2.62.2 — the last prompts that still predicted a sequential ADR number

`/wellforge:plan` and the architect predicted an ADR path as "the next free 4-digit number",
the counter 2.62.0 retired; they now predict `docs/adr/YYYYMMDD-slug.md`. `/wellforge:grill-me`,
`/wellforge:improve-architecture` and the product-owner lose their last counter wording.
Prompt text only. **Nothing to do on upgrade.**

---

## 2.62.1 — the migration notes ship with the plugin

This file moved from the wellforge repo's `docs/` into the plugin, so `/wellforge:upgrade`
and `/wellforge:doctor` read it from the plugin root instead of needing a wellforge
checkout. `/wellforge:upgrade` also finds `docs/TEMPLATE-MIGRATIONS.md` on its own (checkout,
then `_src_path`, then a shallow clone at the target tag), and accepts the pre-2.42 string
form of `plugin` in the manifest. Projects are unaffected. **Nothing to do on upgrade** —
except that an upgrade which stopped earlier for want of these notes can now be re-run.

---

## 2.62.0 — feature and ADR ids are dates, not counters

New features are `specs/YYYYMMDD-slug/` and new ADRs `docs/adr/YYYYMMDD-title.md`: a
sequential `NNN` collided whenever two people created a feature or an ADR on parallel
branches. The frontmatter schema accepts both forms, so a project that does nothing keeps
working — legacy ids sort before the dated ones.

**Human — offer the rename, do not run it unasked.** It is one repo-wide commit that every
open branch has to rebase over, so the team picks the moment (ideally few open branches).

1. Dry run, and show the user the plan (old → new, and where each date came from):
   `wfpy "$WF/scripts/migrate-ids.py"` (the `$WF` / `wfpy` resolver from `/wellforge:done`
   Step 1). A non-zero exit lists what blocks it: two items mapping to the same
   `date-slug`, or a target that already exists — rename that slug by hand, then re-run.
2. On a yes, on a clean tree: `wfpy "$WF/scripts/migrate-ids.py" --apply`. It `git mv`s
   every legacy feature and ADR, rewrites the references (`NNN-slug` tokens, `specs/NNN`,
   `ADR NNNN`, the `[NNNN]` tags in `AGENTS.md`, `id:` / `spec:` frontmatter, `.forge/runs/`
   traces) and writes `.forge/id-migration.json` (old → new — commit messages keep the old
   ids, this is how they are read back). It refuses while a non-terminal feature has drift
   or a stale eval, because the rename commit would erase both signals: resolve them first
   (`--force` only if the user accepts losing them).
3. Show `git diff --cached -M --stat` and the "check by hand" lines (bare ADR numbers in
   prose, left alone because `0001` alone is ambiguous), then commit it alone:
   `refactor: date-based ids for features and ADRs`.
4. Teammates rebase onto it; git's rename detection carries their edits into the renamed
   directories. A feature created as `NNN-` on a branch that predates the rename is still
   valid — re-run step 1 after it lands; the script is idempotent.

---

## 2.61.1 — `/wellforge:release` names all four WellForge series

Wording only: inside the wellforge repo, `/wellforge:release` now lists the template,
gates, plugin and CLI series with their `mise run release:<series>` command. Projects are
unaffected. **Nothing to do on upgrade.**

---

## 2.61.0 — agents declare what they decided for you

- `backend-dev`, `frontend-dev` and `devops` end every report with a `DECISIONS:` block:
  the defaults, scope cuts, reinterpretations and unchecked assumptions the spec, plan and
  task did not dictate (or `DECISIONS: none — <why>`). A new `SubagentStop` hook,
  `subagent-decisions-guard.sh`, sends the agent back once when the block is missing; it
  never loops and fails open when it cannot read the report.
- `/wellforge:implement` and `/wellforge:orchestrate` append those blocks to
  `specs/NNN-slug/decisions.md` (format in the `spec-driven` skill); `/wellforge:done`
  prints them when it closes the feature.
- **Nothing to do on upgrade.** Features already in flight simply have no `decisions.md`
  until their next dispatch, and `done` says so in one line. The file is not a gate input.

---

## 2.60.0 — leaner sessions: two MCP servers gone, side-effect commands user-only

- The plugin no longer starts the `sequential-thinking` and `github` MCP servers.
  `sequential-thinking` did what the effort level does now, and its tool definitions sat in
  every session; `github` duplicated the `gh` CLI that every GitHub-touching command already
  fell back to. **Action, only if you used them:** run `gh auth login` (GitHub is reached
  through `gh`), or declare either server in the project's own `.mcp.json`.
- `release`, `new`, `upgrade`, `promote`, `adopt`, `extract-template` and `terse-compress`
  are user-only (`disable-model-invocation: true`): Claude suggests them, you type them.
  Nothing to do on upgrade.
- `adr-writer` runs on the `cheap` tier (haiku) as a trial — see `config/model-routing.yml`
  for when it reverts. Nothing to do on upgrade.

---

## 2.59.0 — a new `tasks.md` needs an approved upstream

`post-spec-guard` (PostToolUse) now refuses the **creation** of `specs/NNN-slug/tasks.md`
unless what it derives from is approved: `plan.md` at `production`, `spec.md` at `mvp`; at
`spike` a `tasks.md` is always refused. The tier resolves like `forge-state.py`: the spec's
`rigor:`, then `.forge/manifest.json` / `.forge/adoption.json`, then `production`. This was
already the rule in `/wellforge:tasks`; only the prompt kept it.

**Nothing to do on upgrade.** Existing `tasks.md` files are never gated (only a file with no
version at HEAD is), so re-syncing after drift works as before. A hand-written `tasks.md` on
a draft plan will now be refused — approve the plan, or set the feature's `rigor:` honestly.

---

## 2.50.0 — MCP servers are pinned to exact versions

`wellforge-plugin/.mcp.json` launched `@playwright/mcp@latest` and
`@modelcontextprotocol/server-sequential-thinking` (no version at all) through `npx`. Both
now name an exact version, checked against the npm registry on 2026-09-23:

| Server | Was | Now |
|---|---|---|
| `playwright` | `@playwright/mcp@latest` | `@playwright/mcp@0.0.82` |
| `sequential-thinking` | `@modelcontextprotocol/server-sequential-thinking` | `…@2026.8.31` |

**Nothing to do on upgrade.** `npx` fetches the pinned version on next use; no session
config changes and no project file is touched. If you had one of these cached at a newer
version, npx will fetch the pinned one instead — that is the point.

`check-docs.py` now fails CI if any npx-launched server in `.mcp.json` carries a moving tag
(`@latest`, `@next`, …) or no version. Bumping a pin is a plugin patch release; see
SECURITY.md for why the pin exists and CONTRIBUTING.md for how to bump one.


## 2.47.0 — the security review now actually runs where the gate demands it

**Action: none automatic. Expect more reviews to be dispatched, and one previously
impossible promotion to become possible.**

The production done gate has required `verdicts.security == PASS` since 2.4x, and two of the
three commands that close work never dispatched the review:

- **`/wellforge:promote`** ran no trigger check at all, then invoked the production gate.
  An `mvp → production` promotion could only pass if some earlier `/wellforge:implement`
  happened to have reviewed the same code; otherwise it refused with "security review is
  absent" and there was no way to satisfy that from inside promote. It now runs the check at
  the **target** tier before the close, which at `production` always dispatches.
- **`/wellforge:orchestrate`'s mvp pipeline** skipped the check entirely, so the same batch
  was reviewed under `/wellforge:implement` and not under `/wellforge:orchestrate`. The step
  is now in both pipelines.

**More batches will be reviewed than before**, at mvp especially. `config/security-triggers.yml`
gained `auth`, `jwt`, `crypto`, `rbac` and `permission` to `path_contains`, because the
`auth/**` globs need a *directory* called auth: measured at mvp, `src/Authorization.kt`,
`src/OAuthClient.ts`, `src/rbac/policy.ts`, `src/jwt/verify.ts`, `src/crypto/hash.ts` and
`src/permissions/check.ts` all reported "no trigger matched". Known and accepted: `auth`
also matches `author`, so a blog's `src/authors/` costs one unnecessary mid-tier agent.

**A `touch:` glob is now expanded against the working tree.** `--touch 'src/**'` covers
`src/auth/login.ts` but names no trigger, so a literal match missed it and a batch declaring
the broader glob was never reviewed. Declaring a trigger glob still dispatches before any
code exists — the intent half is unchanged.

**A bad `--diff-base` no longer reads as "nothing matched".** It returned `[]` with no note
and exit 0, so a typo'd ref silently turned every match into a miss — the exact failure the
function's own docstring forbade. It now dispatches, prints the git error, and exits 2.
**If you script around this, check for exit 2**: it means the answer rests on incomplete
input, not that something is broken.

**`verdicts.security` is two values, and the reviewer speaks three.** `PASS WITH NOTES` →
`"PASS"` with the low-severity findings in `security.notes[]`; `REVIEW REQUIRED` → `"FAIL"`.
Written through verbatim, `PASS WITH NOTES` failed the gate's `!= "PASS"` test — so a review
that found only low-severity issues blocked the close. `forge-state.py` now reports any
verdict outside `PASS`/`FAIL` under that feature's `problems[]`, so a producer writing the
wrong value is diagnosable instead of surfacing as an unexplained refusal.

**"Not dispatched" is an ABSENT key, never `null`.** `implement.md` said `null`, the
observability skill said absent, and both read identically to `forge-state.py` — which is
why the disagreement survived. Absent is the rule; `security.dispatched: false` records the
fact positively. Old traces containing `null` still read correctly.

`/wellforge:triage` gains a signal for the shape all of this produced: **"QE green, never
security-reviewed"** — a production feature with a QE PASS and no security verdict. It is
the most comfortable-looking failure in the set, because everything on the dashboard is
green.

---

## 2.46.0 — the done gate gained a condition it had always claimed

**Action: none automatic, but expect some closed features to report a blocked gate.**

`/wellforge:done` has always listed "eval is not stale (newer than the last code change)" as
a production condition, and nothing computed it — so an `eval-report.md` written before a
rewrite still counted as a PASS. `forge-state.py` now computes it (eval-report timestamp vs
the newest change outside `specs/` and `.forge/`, from git, falling back to mtime for files
with uncommitted changes) and includes it in `done_gate.failing`.

Consequences for an existing project:

- A feature already `status: done` may now show `GATE blocked` in `/wellforge:status`. That
  is reporting, not a reopening: nothing rewrites a closed feature's status, and the guard
  refuses any edit that would. It means the eval on record predates the current code.
- A feature you are about to close may now be refused where it previously passed. Re-run
  `/wellforge:eval <feature>` and close again. This is the condition doing its job.

Also in this release, and visible to a project:

- **Timestamps are UTC with a `Z`.** `last_activity` and the drift timestamps used to be
  printed in whatever zone the machine was in, unlabelled, so two people comparing the same
  feature read times an hour apart. Anything that parsed the old format needs the new one.
- **Drift now sees the working tree.** An uncommitted `spec.md` edit is drift; an
  uncommitted `tasks.md` re-sync clears it. Both were previously judged on last-commit time
  alone, which got each one backwards.
- **`.forge/runs/` tolerates a malformed trace.** One unreadable file used to raise
  `AttributeError` and exit 1 in `forge-state.py`/`run-report.py` — which the
  `post-spec-guard` hook read as "could not evaluate the done gate" and **allowed the edit
  unverified**. Bad files are now skipped and listed under the envelope's top-level
  `problems[]`; the hook refuses rather than falls open when the script actually crashes.
  If `/wellforge:triage` starts naming a trace file, that file has been silently ignored all
  along — fix or delete it.

---

## 2.43.1 — the notify hook documents where its token comes from

**Action: none.** A comment-only change to `hooks/scripts/notify.sh`, recorded because the
comment was asserting something that had become false: it said the Telegram env file is
"also sourced from ~/.zshrc". `wellforge` 1.3.0 removed that wiring — sourcing the file
from a shell exported `TELEGRAM_BOT_TOKEN` into every process the user starts, Claude
Code's children included, while this hook was already reading the file itself.

Nothing in a project changes. If your shell still has the old `source` line, `wellforge
telegram` offers to remove it.

## 2.43 — the preflight trusts the template for database isolation

**Action: none in the project — but the plugin now behaves differently, and it is worth
knowing which way.**

The `worktree-isolation` skill's shared-state class 1 (databases) used to be "test: isolate,
dev: forbid", which in practice meant a backend batch of ≥2 fell back to **sequential**
dispatch. From template `v0.10.0` the presets isolate the database themselves, so the
preflight now reads `.forge/manifest.json` and decides:

| Your template version | What changes |
|---|---|
| `v0.10.0` or later | class 1 counts as **isolated**; parallel dispatch is available for backend batches that were previously serialized |
| earlier, adopted, or no manifest | **nothing changes** — the old rule still applies and batches stay sequential. Take `docs/TEMPLATE-MIGRATIONS.md` (wellforge repo) `v0.10.0` to get the isolation |

The skill also stopped recommending `basename` as the isolation key (it collides across
repos, is not a legal database identifier, and yields no port offset) in favour of
`sha256(checkout path)`, which is what the presets ship.

`/wellforge:upgrade` additionally reads the new
`docs/TEMPLATE-MIGRATIONS.md` (wellforge repo) alongside this file, so template-side
notes reach a project the same way plugin-side ones already did.

## 2.42 — the plugin is installable, and projects declare it

**Action: automatic, one field + one settings block.**

Three things changed that a project can absorb:

1. **`.forge/manifest.json` → `plugin.marketplace`.** The `plugin` object gains a field
   recording where the plugin came from: `wellforge@wellforge` (a marketplace install,
   reproducible by a teammate) or `local` (a `--plugin-dir` checkout, reproducible by
   nobody). `/wellforge:upgrade` writes it; **absent means "recorded before 2.42, unknown"**
   and is reported as unknown, never as a mismatch.

2. **`.claude/settings.json` → the plugin declaration.** New scaffolds carry
   `extraKnownMarketplaces.wellforge` and `enabledPlugins["wellforge@wellforge"]`, so a
   clone states which plugin it expects instead of relying on onboarding lore. Existing
   projects: `/wellforge:upgrade` re-renders the file (**merge** — never drop a project's
   own `permissions.allow` entries or its other marketplaces). `/wellforge:doctor` WARNs
   when it is missing.

   What this does **not** do is install anything. Whether Claude Code installs, prompts, or
   merely enables-once-present from a project-scope setting is undocumented, so treat the
   block as a declaration a human and doctor can read, not as automation.

3. **The plugin is now installed from git, not a path.** `.claude-plugin/marketplace.json`
   points at a `git-subdir` source pinned to a `plugin-vX.Y.Z` tag. **If you installed
   WellForge by registering a local checkout as a marketplace, that install is
   machine-local** — `/wellforge:doctor` now says so. Re-point it once:

   ```bash
   claude plugin marketplace add matteocodogno/wellforge
   claude plugin install wellforge@wellforge --scope user
   ```

**Worth knowing:** the plugin cache is keyed by version
(`~/.claude/plugins/cache/<marketplace>/<plugin>/<version>/`), so an edit to an installed
plugin without a version bump takes effect for nobody, including the person who made it.

## 2.38 — session-injection budget

**Action: none.** `config/budget.yml` and `check-budget.py` govern the plugin's own
descriptions. Nothing in a project changes.

## 2.37 — lifecycle rules enforced by a hook

**Action: automatic, informational.** A new PostToolUse hook (`post-spec-guard.sh`) refuses
edits that write `status: done` without a passing gate, lower `rigor:`, or reopen a closed
feature. It ships with the plugin and needs nothing installed in the project.

**Worth knowing:** a project whose specs have frontmatter that predates the schema — a typo'd
status, a `superseded` with no `superseded_by` — will start seeing the hook refuse *edits to
those files*. Run `forge-state.py` (or `/wellforge:doctor`) to list them, and fix the
frontmatter; the guard is reporting real breakage, not new strictness.

## 2.36 — deterministic feature state

**Action: automatic.** `forge-state.py` reads `specs/` and `.forge/runs/` and validates
frontmatter against `config/spec-frontmatter.schema.json`. No project file changes.

**Worth knowing:** as above, pre-existing invalid frontmatter becomes *visible* for the first
time in `/wellforge:status` and `/wellforge:triage` (as `problems[]`). That is discovery, not
regression.

## 2.33 — `.forge/runs/` trace envelope gained `rigor_recorded`

**Action: automatic, backward compatible.** Traces written by older plugins have no
`rigor_recorded` field; `run-report.py` treats its absence as "the run matched the feature's
recorded tier", which is what it meant. Nothing to rewrite.

## 2.31 — `.forge/runs/.events.jsonl` should be gitignored

**Action: one line, applied by `/wellforge:upgrade`.** The raw token-event buffer is
transient and was never meant to be committed; scaffolds from 2.31 on ignore it. Older
projects may have it tracked.

```gitignore
.forge/runs/.events.jsonl
```

If the file is already tracked: `git rm --cached .forge/runs/.events.jsonl`. The semantic
`.forge/runs/*.json` traces stay committed — they are the audit trail.

---

## Adding an entry

Add it in the **same commit** as the plugin change that needs it, at the top, under the minor
being released. An entry written later is one an upgrade already skipped.
