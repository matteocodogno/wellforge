# Quality gates

Centralized, measurable quality thresholds. Projects **reference** these (reusable
workflow calls pinned to a `gates-v*` tag), never copy them — a threshold bump here
propagates on the next ref bump, no re-scaffold needed.

> The reusable workflows themselves live in `/.github/workflows/` (GitHub only resolves
> `workflow_call` targets from that path). This directory holds their configs, scripts,
> and policy documentation.

## What's enforced

| Check | Node (`quality-node.yml`) | JVM (`quality-jvm.yml`) | Rust (`quality-rust.yml`) | Python (`quality-python.yml`) | Go (`quality-go.yml`) |
|---|---|---|---|---|---|
| Lint | `pnpm run lint` (zero warnings) | ktlint via `com.github.gantsign.maven:ktlint-maven-plugin:3.2.0:check` | `cargo fmt --check` + `cargo clippy --all-targets --all-features -- -D warnings` | ruff check + ruff format --check | `golangci-lint fmt --diff` (gofmt + goimports) + `golangci-lint run` 2.15.0 (the project's `.golangci.yml`; default and `integration` build tags); `go mod tidy -diff` |
| Types | `pnpm run typecheck` | Kotlin compiler (via tests) | the compiler (via clippy and tests) | mypy (the project's config — strict + django-stubs in the preset) | the compiler (via lint and tests) |
| Coverage | Vitest: lines ≥ **80%**, branches ≥ **70%** (CLI-enforced) | JaCoCo: lines ≥ **80%** enforced, branches reported (`scripts/check-jacoco.py`) | cargo-llvm-cov 0.9.2: lines ≥ **80%** (`--fail-under-lines`; `src/main.rs` excluded — process wiring) | pytest-cov: lines ≥ **80%** (`--cov-fail-under`) | `go test -race -coverprofile`: statements ≥ **80%** (`package main` and generated files — the `Code generated … DO NOT EDIT.` header — excluded) |
| Dependency audit | `pnpm audit --prod --audit-level high` | `osv-scanner v2.5.1` (fails on any known vuln) | cargo-deny 0.22.2 `check advisories` (RustSec; fails on any advisory) | pip-audit 2.10.1 on the production dependencies (`uv export --no-dev`, hashes required) | govulncheck v1.10.0 — only vulnerabilities the code can reach (source mode); fails on any |
| SAST | semgrep 1.173.0: `configs/semgrep/wellforge.yml` + `p/typescript` | semgrep 1.173.0: `configs/semgrep/wellforge.yml` + `p/kotlin` | semgrep 1.173.0: `configs/semgrep/wellforge.yml` + `p/rust` (a small registry ruleset — 3 rules when measured; clippy carries most of the Rust-specific weight) | semgrep 1.173.0: `configs/semgrep/wellforge.yml` + `p/python` + `p/django` (56 rules when measured) | semgrep 1.173.0: `configs/semgrep/wellforge.yml` + `p/golang` (42 rules when measured) |
| Reproducibility | `pnpm-lock.yaml` required, `--frozen-lockfile` | mise-pinned toolchain | `Cargo.lock` required, `--locked`; mise-pinned toolchain | `uv.lock` required, `uv sync --locked`; Python pinned by `.python-version`, uv-managed | `go.sum` required when `go.mod` has dependencies; `go mod tidy -diff`; sqlc 1.31.1 `sqlc diff` when `sqlc.yaml` exists (generated code matches its SQL); Go pinned by the project's mise |

Coverage enforcement skips modules under **50 total lines** (fresh scaffolds must not
fail their own gate); the skip is printed as a CI notice, never silent.

## Layout

| Path | What |
|---|---|
| `/.github/workflows/quality-node.yml` | reusable Node/TS gate (`workflow_call`, input: `working-directory`) |
| `/.github/workflows/quality-jvm.yml` | reusable JVM gate (same interface) |
| `/.github/workflows/quality-rust.yml` | reusable Rust (Cargo) gate — inputs `working-directory` (default `.`), `rigor`, `coverage-lines-baseline`. Tools as prebuilt binaries through mise's `github:` backend, pinned in its `env` |
| `/.github/workflows/quality-python.yml` | reusable Python (uv) gate — inputs `working-directory` (default `.`), `rigor`, `coverage-lines-baseline`. Every command runs through `mise exec`, so the project's `[env]` (Django's settings at import time) applies |
| `/.github/workflows/quality-go.yml` | reusable Go gate — inputs `working-directory` (default `.`), `rigor`, `coverage-lines-baseline`. golangci-lint and sqlc as prebuilt binaries through mise's `github:` backend, govulncheck through `go run`, all pinned in its `env`; Go itself comes from the project's mise |
| `configs/semgrep/wellforge.yml` | org-specific SAST rules (secrets, println, debugger) |
| `configs/betterleaks.toml` | security-floor betterleaks config: default rules + allowlist for 1Password `op://` references (pointers, not secrets). `security-floor.yml` checks out the gates and passes it explicitly — it used to read the path from the *caller's* checkout, where no generated project has one, so downstream every scan silently fell back to pure defaults. Point a local pre-commit betterleaks hook at it too |
| `scripts/check-jacoco.py` | JaCoCo threshold enforcement (tested: pass/fail/floor) |
| `scripts/check-commit-msg.py` | Conventional Commits validator — shared by the local hook and both CI gates |
| `hooks/commit-msg`, `hooks/pre-merge-commit` | local fast-feedback hooks; installed by `/scripts/setup-git-policy.sh` |
| `/.github/workflows/commit-lint.yml` | reusable Conventional Commits gate (`workflow_call`) |
| `/.github/workflows/linear-history.yml` | reusable linear-history gate (`workflow_call`) — no merge commits in the PR range |
| `/.github/workflows/heartbeat-report.yml` | reusable heartbeat reporter (`workflow_call`) — dedup-issue manager (see below) |
| `/.github/workflows/ui-slop.yml` | reusable **advisory** UI-slop gate (`workflow_call`, inputs: `working-directory`, `changed-only`) — see below |
| `/.github/workflows/quality-mutation.yml` | reusable mutation-testing gate for a Vitest (Stryker), Maven (PIT), Cargo (cargo-mutants), uv (mutmut) or Go (gremlins) package — threshold on changed lines at `production`, advisory otherwise (`workflow_call`, inputs: `working-directory`, `changed-only`, `rigor`, `mutation-score-baseline`, `env-file`) — see below |

## UI slop gate (advisory)

The tells that make an interface read as generated rather than designed — off-grid spacing
(`mt-[13px]`), hue gradients, glows, gradient text, emoji icons, hype copy, 800–900 weights,
tracked uppercase labels, idle `animate-pulse`, `transition-all`. Twenty signs, each paired
with its fix and grouped by the pass that fixes it (spacing → color → icons → copy → type →
motion).

| Path | What |
|---|---|
| `wellforge-plugin/config/slop-signs.yml` | the catalogue — single source of truth |
| `wellforge-plugin/scripts/slop-check.py` | the scanner (tested: every sign fires on a sloppy fixture, none on a clean one built from near misses) |
| `/.github/workflows/ui-slop.yml` | reusable workflow: warning annotations on the PR diff + a summary table |

- **Advisory, at every tier.** Every sign has a legitimate use somewhere (a loading skeleton
  pulses, a brand may own a gradient), so findings never fail the job. It fails only when the
  check cannot run — an unreadable catalogue or a git error is not a clean screen. A
  deliberate choice is kept with a `slop-ok: <reason>` comment on its line.
- **The catalogue lives in the plugin, not here** — the one gate that does. The designer and
  frontend-dev run the same scanner in-session (`$WF/scripts/slop-check.py`), and a
  scaffolded project has no `gates/`; keeping one file in the plugin and having the workflow
  read it from the gates checkout avoids a second, mirrored copy (the rubric's cost).
- Changes like a threshold: by PR, with the false positive or miss that motivated it, and a
  fixture line pinning it in `slop-check.test.py`.
- It scans `.tsx .jsx .vue .svelte .astro .html .htm .css .scss` (and their `.jinja`
  templates); HTML and single-file components get the style rules too, since they carry
  their own `<style>` — which is also what makes a saved snapshot of a live site checkable.
- This repo's CI also runs it `--strict` over `templates/`: a preset that ships slop puts it
  in every project.
- Not yet wired into the generated `quality.yml`: that waits for the first `gates-v*` tag
  that contains the workflow.
- **It is also eval evidence.** The rubric's conditional `ui_craft` dimension (`default-v3`)
  applies when a feature's diff touches UI files; `run-eval.py` then adds `slop-check` over
  those files to the judge's materials, and the in-session evaluator runs it itself. The
  gate stays advisory; the eval is where a feature that ships the generated look wholesale
  (score 1, floor 2) can fail.

## Mutation gate

Coverage says a line **ran** under a test. Mutation testing changes the line — `===` into
`!==`, a string into `""`, a branch into `true` — and asks whether any test noticed. A mutant
that survives is a test nobody has written yet. A freshly scaffolded hono-react backend, its
one test checking only the HTTP status, catches **11 of 108**.

| Path | What |
|---|---|
| `/.github/workflows/quality-mutation.yml` | the gate: one call per package (`backend`, `frontend`); `package.json` → Stryker, `pom.xml` → PIT, `Cargo.toml` → cargo-mutants, `pyproject.toml` + `uv.lock` → mutmut, `go.mod` → gremlins |
| `wellforge-plugin/scripts/run-mutation.sh` | Stryker `STRYKER_VERSION` (10.1.1), PIT `PIT_VERSION` (1.30.2, + `pitest-junit5-plugin` 1.2.3) cargo-mutants `CARGO_MUTANTS_VERSION` (27.1.0, fetched by mise — no project change at all) mutmut `MUTMUT_VERSION` (3.9.0, a uv tool; its config written into `pyproject.toml` for the run and restored) or gremlins `GREMLINS_VERSION` (0.6.0, a prebuilt binary fetched by mise — no project change), added to the package for the run only if the project lacks it (`package.json`/lockfile/`pom.xml` restored byte for byte); config generated, never committed. In the plugin, not here, because QE runs it in-session in projects that have no `gates/` |
| `wellforge-plugin/scripts/mutation-report.py` | reads any of the three reports (Stryker JSON — which mutmut's and gremlins' results are converted to —, PIT XML, cargo-mutants `outcomes.json`): score, covered score, the undetected mutants by file and line; Kotlin's compiler-inserted null checks counted apart |

- **Threshold: 60% on changed lines, at `production`** (`MUTATION_SCORE`, central, in the
  workflow's `env`). The score is taken over the mutants on the lines the change **added or
  modified** (`changed-lines.json`, written by `run-mutation.sh --diff-base`), not over the
  whole files mutated: a PR that edits one line of a file nobody ever tested is judged on
  that line. Measured on the hono-react scaffold: a one-line change to `health.ts` scores
  44.4% on its line (the unhealthy path is untested — a real gap) where the file scores
  28.6%. Everything else is advisory: `mvp`, and every full run (`changed-only: false`, a
  first push, the heartbeat). **Provisional** — set 2026-11-29 without calibration data, by
  decision; the Phase 7 pilot calibrates it, by PR here. `check-docs.py` fails if this
  README or the quality-gates skill quote a different number than the workflow.
- **Per-project ratchet:** `mutation-score-baseline` in the project's `quality.yml` (raise-only,
  reviewed like the coverage baseline) for a team that needs a lower floor while it catches up.
- The job also fails when mutation testing could not run (no lockfile, Stryker/PIT/cargo-mutants would not
  start, a red suite, no report): a broken run is not a clean one.
- **Only what changed.** On a PR, only the source files the PR changed are mutated (a full
  run multiplies the suite by the mutant count); `changed-only: false` for a full run, which
  belongs in the scheduled heartbeat. A change to tests alone mutates nothing.
- **Score, as Stryker counts it:** detected (Killed + Timeout) over detected + undetected
  (Survived + NoCoverage); errors excluded. The *covered* score leaves out code no test ran.
- **Output:** one warning annotation per file (the ten worst — GitHub shows at most ten per
  step), every undetected mutant in the job summary, the JSON report as an artifact.
- Two things that would otherwise break it, both handled in `run-mutation.sh` and proven by
  `ci.yml`'s `mutation-selftest` (and `mutation-selftest-jvm`) on a real scaffold: pnpm's isolated `node_modules` hides
  the Vitest runner from Stryker's plugin discovery (it is named explicitly), and Vitest's
  `related` mode fails the run when a PR adds a file no test imports (turned off, so that
  file reads as what it is: no coverage).
- **In-session too.** The quality-engineer runs `run-mutation.sh` on what a feature changed
  (`--install` adds Stryker for that run only and restores `package.json` and the lockfile
  byte for byte), writes the test that fails on each surviving mutant an AC covers, accepts
  the rest with a reason, and saves `specs/NNN-slug/mutation.json`. The rubric (`default-v4`)
  makes that file the measured evidence for `test_quality`, and `run-eval.py` hands it to
  the judge.
- **JVM (PIT), measured on the spring-kotlin-react scaffold.** Kotlin's data-class methods
  (`equals`, `hashCode`, `copy`, `componentN`) and default-argument bridges produced **no**
  mutants under PIT's default mutators. The noise is elsewhere: the `Intrinsics` null checks
  the compiler inserts — 11 of 87 mutants, one a false "survivor" inside a `when` on a
  nullable value. PIT's `avoidCallsTo` would skip those whole lines, real mutants with them,
  so `mutation-report.py` counts them as *compiler-generated*, out of the score and shown.
  Diff mode reads each changed Kotlin file's top-level declarations (several classes per
  file, none named after it, plus the `<File>Kt` facade) to build PIT's `targetClasses`;
  every test in the root package runs against them. `*IT` (Docker) is excluded. PIT refuses
  a red suite, which is reported as a broken run. ~7 s on the scaffold.
- **Rust (cargo-mutants), measured on the rust-axum scaffold.** It mutates whole functions
  (a body replaced with a default value, a binary operator swapped) and builds each mutant,
  so it produces fewer mutants than Stryker or PIT and many do not compile — those are
  *unviable* and excluded from the score (12 of 19 on the scaffold). Its operator set is
  narrower: it does not remove a method call such as `.to_lowercase()`. `--in-diff` limits a
  run to the functions a change touched; `src/main.rs` is excluded, as for coverage. Full run
  on the scaffold ~60 s, 85.7% (the one survivor, `telemetry::init`, is not behavior); a new
  untested function scores 0% on its changed lines. Prebuilt for Linux x86_64 (CI); mise
  builds it once on Apple Silicon.
- **Python (mutmut), measured on the python-django scaffold.** mutmut 3 **skips decorated
  functions** by design — every Django Ninja route and exception handler. With the logic in
  the routes it found 3 mutants on the prototype; the preset therefore keeps routes thin and
  the logic in plain functions (`core/health.py`, `core/errors.py`), and then it finds 60.
  `config/` is not mutated (settings and wiring: Django runs settings at startup, before mutmut
  records anything, which made it record nothing at all). mutmut reports per-function exit
  codes with spans in its own working copy; `run-mutation.sh` turns them into the
  mutation-testing-elements JSON with **source** line numbers, then removes `mutants/` (which
  mypy and ruff would otherwise read — the preset excludes it anyway). Scaffold: 60 mutants,
  83.3%; a new untested function: 0% on its changed lines.
- **Go (gremlins), measured on the go-service scaffold.** gremlins runs the suite once for
  coverage, then each covered mutant (conditionals, boundaries, arithmetic, increments);
  `--diff` limits it to the changed code. Generated files (sqlc's `internal/db`) and
  `package main` are excluded, as for coverage. **`--timeout-coefficient 10`**: gremlins
  derives its timeout from the coverage run, and with every core busy 5 of 14 mutants "timed
  out" on the scaffold — fast failures that overran a tight budget, counted as detected. Its
  first run also found two real gaps in the template's tests (the port bounds 1 and 65535 were
  never accepted in a test; the request log's `duration_ms` was never checked), both fixed.
  A constant expression (`2 * time.Second`) shows as not covered — Go's coverage does not
  instrument constants. Scaffold: 14 mutants, 92.9% in ~7 s; a new untested function: 0% on
  its changed lines; a test-only change mutates nothing. Its JSON is converted to the
  mutation-testing-elements format.
- **Wired into the presets** (`hono-react`: backend + frontend; `spring-kotlin-react`: backend
  PIT + frontend Stryker; `rust-axum`, `python-django` and `go-service`: the service; not
  `pulumi-gcp-ts`), next to `ui-slop` on a frontend — rendered only when the project's
  `gates_ref` carries the gate (`gates-v16`, or `gates-v17` for `rust-axum`, `gates-v18` for
  `python-django`, `gates-v19` for `go-service`, which copier enforces), so a project never calls a workflow its
  tag does not contain.

## Eval gate (LM-judge — opt-in)

The deterministic gates above (tests, coverage, lint, SAST) can't verify the
non-deterministic half: spec fidelity, test *quality* (not just pass/fail), idiomatic
code, trajectory. The **eval gate** scores a feature against a central rubric using an
LM-judge — "set the bar at the eval, not the demo."

| Path | What |
|---|---|
| `configs/eval-rubric.yml` | the central rubric (dimensions, weights, floors, pass score) — single source of truth |
| `scripts/run-eval.py` | headless LM-judge: scores via the Anthropic API, fails on verdict FAIL (tested: pass / fail-by-total / fail-by-floor) |
| `/.github/workflows/quality-eval.yml` | reusable opt-in workflow (`@gates-v2`) — needs an `ANTHROPIC_API_KEY` secret |

- **Opt-in** because it costs API tokens (the paper's "high CapEx, low OpEx" economics):
  wire it on agent-facing or high-stakes changes, not every PR.
- Pass = weighted total ≥ `pass_score` (80) AND every dimension ≥ its floor — a single
  sub-floor dimension fails, so an unmet AC can't be rescued by a high total.
- Same governance as thresholds: the rubric changes only via PR to `gates/`. Per-feature
  `eval.md` overrides may add dimensions or raise floors, never lower them.
- In-session, `/wellforge:eval` + the `evaluator` agent use the same rubric, writing
  `specs/NNN-slug/eval-report.md`. CI reads `configs/eval-rubric.yml` from the gates
  checkout, so CI and in-session score against the same standard.
- **The rubric is the one gate config that is mirrored, not just referenced.** A scaffolded
  project has no `gates/` on disk (gates are *called* by CI, never copied), so an in-session
  eval there had nothing to read and `/wellforge:eval` could not run at all — which also
  blocked `done` for every `production` feature, since that gate requires an eval PASS. The
  plugin therefore ships a byte-identical copy at `wellforge-plugin/config/eval-rubric.yml`
  (and the adapters emit it at `.github/wf-skills/eval-rubric.yml` / `.opencode/eval-rubric.yml`),
  which the evaluator falls back to. This file stays the single source of truth: change it
  here by PR as usual, refresh the mirror with
  `cp gates/configs/eval-rubric.yml wellforge-plugin/config/eval-rubric.yml`, and CI's
  `rubric-sync` job fails the build if the two ever drift.

## Conventional Commits gate

Commit messages must follow [Conventional Commits](https://www.conventionalcommits.org)
(`type(scope)!: description`). Two layers, same validator (`scripts/check-commit-msg.py`):

| Layer | What |
|---|---|
| Local `commit-msg` hook | `gates/hooks/commit-msg` — fast feedback. Install: `./scripts/setup-git-policy.sh` (or by hand: `ln -sf ../../gates/hooks/commit-msg .git/hooks/commit-msg`; co-exists with a pre-commit betterleaks hook). Skippable with `--no-verify`. |
| CI gate (`/.github/workflows/commit-lint.yml`) | the enforcement point — lints every commit in a PR, can't be skipped. Consume `@gates-v4`. |

Types: `feat fix docs style refactor perf test build ci chore revert`. Merge/revert/
fixup/squash commits are exempt. The WellForge dev agents already commit in this format;
this gate enforces it for everyone (humans included — it would have caught a stray `harden:`).

## Linear history gate

**Every WellForge repository keeps a strictly linear history — no merge commits.** Branches
are rebased onto `main` and integrated **fast-forward**; a PR merges as squash or rebase,
never "create a merge commit". Rationale: `git log --oneline` *is* the changelog (release-it
derives it from Conventional Commits), `git bisect` stays meaningful, and a revert is one
commit rather than a merge-parent puzzle.

| Layer | What |
|---|---|
| Local config | `merge.ff = only`, `pull.rebase = true`, `rebase.autoStash = true` — `git merge`/`git pull` can then only fast-forward. Per-clone, so it ships as a script, not a file: **`scripts/setup-git-policy.sh`** (run once per clone; also installs the hooks below) |
| Local `pre-merge-commit` hook | `gates/hooks/pre-merge-commit` — git runs it only when a merge *would* create a merge commit; it refuses. Skippable with `--no-verify` |
| CI gate (`/.github/workflows/linear-history.yml`) | the enforcement point — fails on any merge commit in the PR range (this also catches a backmerge of `main` into the branch). Consume `@gates-v8` |
| Branch protection | `required_linear_history: true` + `allow_merge_commit: false` on the repo — set by the `connections` skill (`references/github.md`), verified via the API |

The four layers cover different bypasses: config is the ergonomic default, the hook catches a
`git merge` in a clone that never ran the setup script, CI catches `--no-verify`, and branch
protection catches the GitHub merge button. Parallel worktree integration in
`/wellforge:implement` follows the same rule (rebase each branch, then `merge --ff-only`).

## Required checks on the wellforge repo's own `main`

Everything above is what a GENERATED project enforces. The wellforge repo runs its own CI
(`.github/workflows/ci.yml`) and these are the jobs branch protection requires — the ones
whose failure must block a merge:

| Job | Why it blocks |
|---|---|
| `commits`, `linear` | Conventional Commits + no merge commits, the policy above applied to this repo |
| `routing` | model-routing / docs / session-budget drift guards |
| `rubric-sync` | the eval-rubric mirror is byte-identical to the central copy |
| `gate-callable`, `sast-selftest` | a reusable gate is callable with its default ref, and the pinned semgrep still runs AND fires |
| `scaffold` | every preset still produces a contract-complete project |
| **`generated-gates`** | **every preset's OWN lint / typecheck / test / build pass in the generated project** |
| `worktree-isolation` | two worktrees of a scaffold derive different databases and cannot reach each other's |
| `root-render-unchanged`, `subdir-render`, `subdir-release`, `subdir-isolation`, `skill-examples` | a root-level render is unchanged since the last template tag unless a commit declares otherwise; several projects in one repository get their own CI paths, check names, release tags, databases and update (template v0.18.0); every TypeScript example in the Node skills compiles against the preset pins |
| `services-selftest` | the generated compose file's healthcheck does not lie |
| `hook-fixtures`, `terse-mode-fixtures`, `adapter-smoke`, `cli` | the plugin's hooks, the terse fixtures, both adapters, and the CLI |

**Advisory, deliberately not required:**

| Job | Why not |
|---|---|
| `formula` (macos-latest) | a macOS runner is billed at 10×, and the Homebrew formula only has to be right at release time, where `scripts/release-cli.sh` runs the same install+test ([RELEASING-CLI.md](../docs/RELEASING-CLI.md)) |
| ~~the Maven half of `generated-gates (spring-kotlin-react)`~~ | **required since 2026-11-30**: the B-01 pilot showed Maven Central resolving on a GitHub runner, the condition the advisory flag was waiting for |

`generated-gates` is the one that was missing. Since 2026-11-30 it also enforces coverage at the gates' own thresholds for every preset: the B-01 pilot found the Node and JVM scaffolds born red against 80%, which lint/test/build alone could not show.

`generated-gates` is the one that was missing. `scaffold` proved the CONTRACT files existed
and `worktree-isolation` proved the checkouts differed, but nothing ever RAN what a preset
ships, so a preset whose lint or build was broken passed CI and the first person to find out
was whoever scaffolded it.

## Scheduled heartbeat (opt-in, Phase 14a)

PR-time gates only run when someone pushes. But two findings change *without* a commit:
CVEs **newly disclosed** against already-merged dependencies (the advisory DB moves on its
own), and updated **SAST** rules. The heartbeat catches those on a cadence.

A scaffold generated with `heartbeat: true` (default; `ci == github`, `rigor != spike`) ships
`.github/workflows/heartbeat.yml`: a `schedule`d (default weekly, `heartbeat_cron`) +
`workflow_dispatch` caller that **re-uses the same `quality-<stack>.yml` gates** — no gate
logic is duplicated — then calls `heartbeat-report.yml`.

| Path | What |
|---|---|
| `/.github/workflows/heartbeat-report.yml` | given a pass/fail (and an optional `body` + `issue-label`), manages **one deduplicated tracking issue**: opens on first failure, **updates it in place** each failing run (never a new issue per cycle), closes it with a comment when it clears. Generic — reused by both the gate and template-drift heartbeats. Needs `issues: write` (the caller declares it) |
| `/.github/workflows/template-drift.yml` | the **template-drift heartbeat** (Phase 14b, Pillar 6): reads `.forge/manifest.json`, resolves the latest `vX.Y.Z` release of the template source, and if the project is behind files a separate deduplicated "N releases behind → `/wellforge:upgrade`" issue (label `template-drift`) via `heartbeat-report.yml`; closes it when the project catches up |

- **Surface, never auto-ship** (loop-engineering principle): a heartbeat only files/updates an
  issue — it never merges, deploys, upgrades, or self-approves. A human triages.
- **Dedup is the point.** A weekly job that opened a fresh issue each run would train people to
  ignore it; one-issue-updated-in-place (per concern label) keeps signal high.
- **Off for `spike`** — a spike has no enforced gates or lifecycle guarantees to watch (rigor-tiers skill).
- Ships in the gate series (`heartbeat-report.yml` v1 landed at `gates-v6`; the `body` input +
  `template-drift.yml` land at **`gates-v7`**); consumers pin `@gates-v*` like every other gate.
- The **agentic** heartbeats (fleet, spec-health) live outside CI — see the `heartbeat` skill,
  `scripts/fleet-triage.sh`, and `/wellforge:triage`.

## Service containers (integration tests)

Integration tests need real backing services — Postgres, Mailhog, Redis — and a *shared* gate
can't declare them: GitHub's `services:` block is static, `workflow_call` inputs are scalars
only, and hardcoding Postgres would serve one stack and no other.

So the gate starts **the project's own compose file**. Whatever a developer runs locally is
what CI gets, and adding a service never requires a gate change:

| Input | What |
|---|---|
| `compose-file` | compose file brought up with `docker compose up -d --wait` before tests (empty = no services). `--wait` blocks until every service *that declares a healthcheck* is healthy — so tests never race a booting database |
| `env-file` | `KEY=VALUE` file exported into the job env before tests (single-line values). Lets tests read `DATABASE_URL` without a dotenv loader |
| `pretest-command` | shell command run in `working-directory` once services are healthy — migrations, seed |

On failure the gate dumps `docker compose logs --tail 200` (a red integration test is usually
explained by the container, not the assertion), and always tears down with `down -v`.

- **Add a healthcheck to every service you depend on.** Without one, `--wait` only guarantees
  the container is *running*, and a slow starter becomes a flaky test. `ci.yml`'s
  `services-selftest` job proves the shipped compose file's healthcheck is honest by
  connecting to the database after `--wait` returns.
- The JVM gate takes the same three inputs, though the Spring preset's tests use
  testcontainers (they start their own containers, and Docker is available on the runner).
- Generated `hono-react` projects wire `compose-file` + `env-file` automatically when
  `db == postgres`; `pretest-command` ships commented out, since a fresh scaffold has no
  migrations to run yet.

## Brownfield ratchet (adopted projects)

Legacy codebases can't start at 80% — and a permanently red gate teaches people to
ignore gates. Both workflows accept an optional `coverage-lines-baseline` (node also
`coverage-branches-baseline`): a **measured** per-project minimum set by
`/wellforge:adopt` at adoption time.

- `0` (default) = central thresholds apply — scaffolded projects never set these.
- Non-zero = that project's enforced minimum, with a CI notice showing the gap to the
  central target on every run.
- **Raise-only**: lowering a baseline must be rejected in PR review — it lives in the
  project's `quality.yml`, so the change is always visible. When the baseline reaches
  the central target, drop the input.

## Rules

- CI is the enforcement point; plugin hooks (`post-lint.sh`, `stop-verify.sh`) run the
  same project tasks locally for fast feedback; the QE agent runs the full gate set.
- Threshold changes happen only via PR to this directory — review is the single
  discretion point.
- **Every gate works from its `working-directory`, toolchain included** (since `gates-v20`):
  the mise-action step receives the same directory, so a project generated into a
  subdirectory of its repository (`repo_path`) gets the tools its own `mise.toml` pins, not
  the repository root's. Before v20 mise read only the root's config; a root-level project
  sees no difference beyond its service directories' configs being read too.
- Consumers pin `@gates-v*` tags; bumping is a one-line PR per project. That series is
  **separate from the template's `vX.Y.Z` tags on purpose** — a threshold change must reach
  projects without re-templating them, and `gates-v*` is deliberately not PEP440-parseable
  so copier ignores it. A template release does NOT carry a gate bump: `gates_ref` is a
  recorded answer that `copier update --skip-answered` preserves. Full explanation:
  [`docs/VERSIONING.md`](../docs/VERSIONING.md).
- **Pinned tool versions are refreshed, not frozen.** A pin buys reproducibility, not
  immortality: a security tool packaged in Python (semgrep, osv-scanner) eventually stops
  starting on a newer runner image, and the failure lands in *downstream* CI, where it reads
  as "the project is broken" — semgrep `1.96.0` did exactly that (its
  `opentelemetry-instrumentation` imports `pkg_resources`, removed from setuptools ≥ 81).
  When bumping, re-verify the rules still parse AND still fire; `ci.yml`'s `sast-selftest`
  job does this on every push so the breakage surfaces here first.

## Known deviations / future work

- **ESLint/ktlint/Prettier configs are template-shipped**, not centrally referenced —
  central refs need a package registry (npm + maven). They still propagate via template
  upgrades (Phase 6). Revisit when a registry exists.
- **detekt** not yet wired (not in the template pom) — candidate for template v0.2 +
  gate addition.
- **Audit asymmetry**: node uses pnpm audit (native high+ threshold), JVM uses
  osv-scanner (no severity filter → any vuln fails). Unify on osv-scanner with a
  severity policy when stabilized.
- Branch coverage on JVM is report-only until the pilot calibrates a realistic floor.
