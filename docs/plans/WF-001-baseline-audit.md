# WF-001 — Repository audit and baseline (2026-11-30)

Audit only: nothing here changes behaviour, thresholds or generated packages. It records what
the code does today, reconciles the roadmap (`docs/plans/PLAN.md`, `AGENTS.md` → *Open work*)
with it, and proposes a de-duplicated backlog. No backlog item has been started: each needs a
human decision, and the feature-sized ones a spec through `/wellforge:spec` → approval.

## Baseline

| | |
|---|---|
| HEAD | `5be31e184621092e088d82c13befc564d55c8913` (= `origin/main`) |
| Tags at HEAD / latest per series | `plugin-v2.72.0` · template `v0.17.0` · `gates-v19` · `cli-v1.5.2` (`AGENTS.md:31-33`) |
| Surface | 23 commands · 27 skills · 11 agents · 7 hook events / 11 hook scripts · 2 MCP servers · 6 presets · 16 workflows (8 reusable gates) · 3 adapters (Codex, Copilot, OpenCode) · CLI + Homebrew formula |
| Open specs | `specs/20260920-ts-stack-migration` — `status: draft` since 2026-09-20, never approved (`specs/20260920-ts-stack-migration/spec.md:4`) |
| Central thresholds (unchanged by this audit) | coverage lines 80 in every `quality-*.yml` (`quality-node.yml:75`, `quality-jvm.yml:68`, `quality-rust.yml:47`, `quality-python.yml:48`, `quality-go.yml:50`); branches 70 (`quality-node.yml:76`, JVM reported only `quality-jvm.yml:69`); mutation 60 on changed lines, provisional (`quality-mutation.yml:83`); eval pass ≥ 80 (`gates/configs/eval-rubric.yml`, `default-v4` at line 9) |

Machine: macOS arm64, mise 2026.2.21, Python 3.14 (system) / 3.13 (mise), Docker 28.5.1, `jq`
and `gh` present; **`uv`, `uvx`, `shellcheck`, `pnpm`, `mvn`, `cargo`, `go` not on PATH** (mise
installs the per-project ones).

## Check log

| # | Command | Result |
|---|---|---|
| 1 | `mise run check -- --quick` (fresh worktree, no `mise run setup`, no `uv`) | **rc=1** — 2 FAILED (`post-spec-guard.test.sh` 13/43, `release.test.sh` 8/45), 21 skipped ("no python3+pyyaml and no uv") |
| 2 | `mise run setup` then `mise run check -- --quick` | **rc=1** — 1 FAILED: `release.test.sh` 8/45 (`scripts/release.sh:209` calls `uv run --with pyyaml` with no fallback) |
| 3 | same, with a temporary `/tmp/wfshim/uv` that strips `run -q --with X` (no `uv` here) | **rc=0** — 68 ok, 2 skipped by design (`generated-gates` under `--quick`; prompt evals are paid) |
| 4 | `scripts/check-all.sh --preset <p>` × 6, with the shim and `copier` pip-installed in `.venv` | 3 green, 3 red from a trust bug in the check — see *Preset checks*; all six green when re-run by hand |
| 5 | `python3 adapters/smoke-test.py --adapter {copilot,opencode,codex}` | 6/6, 6/6, 7/7 — 23 commands · 11 agents · 29 / 27 / 27 skills |
| 6 | `forge-state.py --specs-dir specs --root .` | terse-mode `done` / gate *blocked* (QE/eval unreadable: `.forge/runs/` deliberately unversioned, `AGENTS.md:58`); ts-stack-migration `draft`, blocked on every gate condition |
| 7 | `scripts/check-evals-fresh.sh` | **STALE** — last recorded pass `50dcada` 2026-10-06 (`wellforge-plugin/evals/LAST-RUN:3`); the whole prompt layer changed since. Not run: paid, needs approval |
| 8 | coverage.py 7.18 (`patch = subprocess`) over every `*.test.py`, the three adapter smokes and the three drift checks | **85% of 3,611 Python statements** — per file below |
| 9 | `gh api …/branches/main/protection` (read-only) | linear history on; **no required reviews; `enforce_admins: false`**; required checks list 3 of 6 scaffolds and no mutation/generated-gates job |

Not run: prompt evals (paid), the Codex live pass (needs a Codex session), any CI-side action,
`groma` (CLI not installed; its files are Groma-owned and not edited by hand).

### Python coverage (run 8)

| File | Cover | File | Cover |
|---|---|---|---|
| `mutation-report.py` | 99% | `forge-state.py` | 85% |
| `slop-check.py` | 97% | `migrate-ids.py` | 85% |
| `adapters/codex/generate.py` | 95% | `check-routing.py` | 84% |
| `adapters/deterministic.py` | 98% | `check-budget.py` | 82% |
| `otel-sink.py` | 92% | `smoke-test.py` | 79% |
| `adapters/opencode/generate.py` | 92% | `run-report.py` | 72% |
| `security-triggers.py` | 89% | `check-docs.py` | 70% |
| `adapters/copilot/generate.py` | 89% | **`gates/scripts/check-commit-msg.py`** | **33%** |
| `gates/scripts/run-eval.py` | 86% | `gates/scripts/check-jacoco.py` | 100% |

Shell is not measured. Hook scripts **without** a suite: `notify.sh`, `post-lint.sh`,
`pre-compact-backup.sh` (`wellforge-plugin/hooks/scripts/tests/` has the other eight).
`run-mutation.sh` is exercised only by the five `mutation-selftest*` CI jobs.

### Preset checks (run 4)

| Preset | `check-all.sh --preset` | Tasks | Result |
|---|---|---|---|
| `go-service` | rc=0 (205 s) | install, lint, test, build, coverage, audit | all ok |
| `python-django` | rc=0 (205 s) | install, lint, test, build, coverage, audit | all ok |
| `rust-axum` | rc=0 (275 s) | install, lint, test, build, coverage, audit | all ok |
| `hono-react` | **rc=1** (200 s) | install, lint, test, build | all FAILED: `backend/mise.toml`, `frontend/mise.toml` "not trusted" |
| `pulumi-gcp-ts` | **rc=1** (201 s) | install, lint, test, build | all FAILED: `infra/mise.toml` "not trusted" |
| `spring-kotlin-react` | **rc=1** (196 s) | frontend:/backend: install, lint, test, build | all FAILED: nested `mise.toml` "not trusted" |

**Root cause of the three reds: the check, not the templates.** `scripts/check-all.sh:299` runs
`mise trust --all` in the scaffold root, which trusts that directory and its parents — not the
nested `backend/`, `frontend/`, `infra/` configs of the three multi-service presets. CI's
`generated-gates` makes the same call (`ci.yml:532`) and is green, so the outcome depends on the
mise version/environment (here 2026.2.21; CI installs the current one). Re-run by hand with the
same scaffold command and task list, trusting every `mise.toml`
(`find . -name mise.toml -exec mise trust -q {} \;`): **hono-react 4/4, pulumi-gcp-ts 4/4,
spring-kotlin-react 8/8 green.** All six presets build, lint and test from HEAD.

## Evidence matrix

Status: **shipped** = code + an automated check that exercises it · **partial** = code exists but
a claimed property is unproven, a doc states something the code no longer does, or a path is
untested · **missing** = claimed or planned, not in the code.

### Plugin — workflow, agents, state

| Capability | Evidence | Status |
|---|---|---|
| spec → plan → tasks with structural gates | `post-spec-guard.sh:35-39`; `post-spec-guard.test.sh` (43 cases) | shipped |
| Drift rule (Stop hook) | `stop-verify.sh:56`; `stop-verify.test.sh` | shipped |
| Tier-aware done gate, one definition | `forge-state.py:642` (`--explain-gate`); `forge-state.test.py` | shipped |
| Done gate when `pyyaml` **and** `uv` are absent | `post-spec-guard.sh:219-221` exits 0 (advisory) — the gate opens | partial (fails open; not in `SECURITY.md:55-62`, which names only `jq`) |
| Guards without `jq` | `pre-bash-guard.sh:3-4` — empty command → allow; documented `SECURITY.md:55-62`; decision open `PLAN.md:19` | partial |
| DECISIONS block enforced on dev/devops agents | `subagent-decisions-guard.sh:2,46`; suite present | shipped |
| Test-silencing guard | `post-test-silencer-guard.sh:3-4`; suite present | shipped |
| Run traces + cost (estimate / OTel measured) | `trace-subagent.sh:2`, `run-report.py:576`, `otel-sink.py:201`; suites present (72% / 92%) | shipped |
| Model routing policy + drift guard | `config/model-routing.yml:14`, `check-routing.py`; `check-routing.test.py` | shipped |
| Session-injection budget ratchet | `config/budget.yml:102` (21,376); `check-budget.py` run by check-all | shipped |
| Rigor budgets | `config/rigor-budgets.yml:24` "CALIBRATION STATUS: first values" | partial (uncalibrated, `PLAN.md:1376`) |
| Prompt evals (19 cases) | `scripts/check-all.sh:234`; `ci.yml:1422` (`plugin-evals`, optional) | partial (stale since 2026-10-06; `route-rust/django/go` never run) |
| Chaos / debugging-discipline cases | built, not shipped (`PLAN.md:1334`) | partial |
| Agents: count in docs | 11 files in `wellforge-plugin/agents/`; `docs/FEATURES.md:141-143` says ten / two specialists | partial (doc drift) |

### Templates and lifecycle

| Capability | Evidence | Status |
|---|---|---|
| Six presets from one root `copier.yml` | `copier.yml:32`, `ci.yml:318` (`scaffold` matrix) | shipped |
| Per-preset `gates_ref` floor | `copier.yml:89` (default `gates-v19`), `copier.yml:96` (validator) | shipped |
| Scaffolds pass their own gate commands | `ci.yml:502` (`generated-gates`); all six green by hand (run 4) | shipped — but `check-all.sh --preset` is red locally for the three multi-service presets (`check-all.sh:299`) → B-10 |
| Per-worktree DB isolation | `ci.yml:399` (5 DB presets) | shipped; `AGENTS.md:101` still names only spring-kotlin-react and hono-react (doc drift) |
| hono-react on current majors | pins unchanged since the draft spec (`templates/hono-react/template/backend/package.json.jinja:24-40`); deferral note `hono-ts-backend/references/project-setup.md:78` | missing (spec `draft`) |
| `copier update` across template versions | one manual run on 2026-06-05, v0.1.0 → v0.1.1 (`PLAN.md:201`); no CI job runs `copier update` | partial — `docs/FEATURES.md:406` "The whole loop is E2E-tested" overstates it after 17 template releases |
| `/wellforge:upgrade` raise-only `gates_ref` | `commands/upgrade.md:99` | shipped (prose; exercised only by the 2026-06 run) |
| Template drift heartbeat | `.github/workflows/template-drift.yml:9` | shipped (reusable; no project has run it — pilot) |
| Fleet status | `scripts/fleet-status.sh:4` | shipped (no test) |

### Gates

| Capability | Evidence | Status |
|---|---|---|
| Node / JVM gates | `quality-node.yml:75`, `quality-jvm.yml:68`; the Node gate has run in a pilot project (`ci.yml:987`, `ci.yml:338`) | shipped |
| Rust / Python / Go gates | `quality-rust.yml:47`, `quality-python.yml:48`, `quality-go.yml:50` | partial — never run as a gate in any project; `generated-gates` runs the same commands (`PLAN.md`, Phases 45–47 "Not proven here") |
| Mutation testing, five stacks | `run-mutation.sh:100` (Go), `:174` (Python), `:296` (Rust), `:351` (JVM), Stryker below; `ci.yml:923` + four sibling self-tests | shipped; threshold provisional (`quality-mutation.yml:83`) |
| Mutation docs | `docs/FEATURES.md:321-322` lists Stryker / PIT / cargo-mutants only (table at `:291` has all five) | partial (doc drift) |
| Security floor | `security-floor.yml:32` (betterleaks), called unconditionally by every rendered `quality.yml` (`ci.yml:190` asserts it) | shipped |
| UI slop check (advisory) | `ui-slop.yml:76`; 20 signs (`config/slop-signs.yml`) | shipped |
| LM-judge eval gate | `quality-eval.yml:11` (needs `ANTHROPIC_API_KEY`); rubric mirror identical (`cmp`, `ci.yml:142`) | shipped (opt-in) |
| Conventional Commits validator | `gates/scripts/check-commit-msg.py`; only real commits fed to it (`ci.yml:74`) | partial — 33% covered, no negative test, yet it blocks every generated project |
| Workflow files valid (duplicate keys) | `check-docs.py:175` | shipped |
| Branch protection matches the gates | required checks: 3 scaffolds + 4 others; no reviews; admins bypass | partial (see run 9) |

### Adapters and CLI

| Capability | Evidence | Status |
|---|---|---|
| Codex package generated, diffed in CI | `adapters/codex/generate.py:641`; `ci.yml:1117`; `codex-plugin.test.py`, `codex-hooks.test.py` | shipped |
| Codex in a live session | `adapters/codex/README.md:145` "Not yet done"; `PLAN.md:1436` | missing |
| Copilot / OpenCode generators | `adapters/copilot/generate.py:485`, `adapters/opencode/generate.py:249`; smoke 6/6 each | shipped |
| Adapter README status counts | `adapters/copilot/README.md:90-91`, `adapters/opencode/README.md:73` say 10 agents · 24 skills · 4 MCP servers; measured 11 · 27–29 · 2 | partial (doc drift) |
| Release tooling, four series | `scripts/release.sh`, `release-cli.sh`; `release.test.sh`, `release-guard.test.py` | shipped; `release.sh:209` hard-requires `uv` (run 2) |
| CLI + Formula | `scripts/wellforge:34`, `Formula/wellforge.rb:14`; `wellforge.test.sh` | shipped |
| `/wellforge:adopt` gates for Rust/Python/Go | `commands/adopt.md:131-154` | partial — prose, no adoption run on a real repo |

### Architecture map (groma)

| Capability | Evidence | Status |
|---|---|---|
| `groma/` map current | last change `a8647a8` 2026-11-12; `groma/project.md:11` says "three presets"; no Codex adapter, no Rust/Python/Go preset anywhere in `groma/` | partial (stale; rescan needs the `groma` CLI, not installed) |

## Roadmap reconciliation

| Roadmap item | Where | Code says | Disposition |
|---|---|---|---|
| ☐ Plugin evals | `PLAN.md:14` | shipped: `check-all.sh:234`, 19 cases, CI job `ci.yml:1422` | **close** in PLAN; the live gap is freshness → B-04 |
| ☐ `jq` / AskUserQuestion notice | `PLAN.md:19` | still open; and pyyaml/uv is a second fail-open | merge → B-03 |
| ☐ Phase 7 pilot, friction, v1.0.0, onboarding doc | `PLAN.md:234-237`, `AGENTS.md:94-95` | not done; Rust/Python/Go gates never run in a project | merge → B-01 |
| ☐ Ownership: required review, changelog | `PLAN.md:238` | no `CODEOWNERS`, no required reviews | → B-08 |
| ☐ Brownfield pilot | `PLAN.md:257` | adopt now spans five stacks, still unpiloted | merge → B-01 |
| ◐ Chaos eval cases / ☐ committed test env rule | `PLAN.md:1334,1345` | rule decision first, cases second | merge → B-09 |
| ☐ Calibrate `rigor-budgets.yml` | `PLAN.md:1376` | needs OTel runs from real features | merge → B-01 |
| ☐ Codex live pass | `PLAN.md:1436`, `AGENTS.md:96` | not done | → B-05 |
| Spec `ts-stack-migration` (draft) | `specs/20260920-ts-stack-migration/spec.md:4` | debt still real, pins unchanged | → B-06 (needs approval) |

## Revised backlog (de-duplicated)

Ordered by risk to users, not by effort. Each line names what decides it.

| ID | Item | Merges | Kind | Needs |
|---|---|---|---|---|
| B-01 | **Pilot**: one greenfield project per new stack (Rust, Python, Go at least) and one brownfield adoption, gates green in *their* CI; then calibrate coverage/mutation/rigor budgets from what they measure; then the v1.0.0 cut and the onboarding doc | `PLAN.md:234-237,257,1376`; `AGENTS.md:94-95`; Phases 45–48 "not proven" | pilot | owner picks the projects |
| B-02 | **Automated upgrade regression**: scaffold each preset at the previous template tag, `copier update` to HEAD, assert zero conflicts + gates green — the property `FEATURES.md:406` claims | new | test (CI) | spec + approval (CI cost) |
| B-03 | **Fail-open guards, one decision**: no `jq` (`pre-bash-guard.sh:3-4`) and no pyyaml/uv (`post-spec-guard.sh:219-221`) both silently disable enforcement — decide session-start notice vs doctor-only, record it, and add pyyaml/uv to `SECURITY.md`'s threat model | `PLAN.md:19` + new | decision + doc | owner decision |
| B-04 | **Prompt evals**: re-run the suite (stale since 2026-10-06) including the three never-run routing cases and the two stack-skill descriptions shortened in 2.71.0 | `PLAN.md:14` (closed as shipped) | paid run | approval of spend |
| B-05 | **Codex live pass** (`adapters/codex/SMOKE-TEST.md`), both modes | `PLAN.md:1436`, `AGENTS.md:96` | manual | a Codex session |
| B-06 | **TS stack migration** (zod 4, `@hono/zod-openapi` 1, Biome 2, Vitest, TS) — the existing draft spec; its blocker ("hono-react build/test unverified", `spec.md:89`) is answered: install/lint/test/build green at HEAD (run 4, by hand) | spec `20260920` | feature | spec approval |
| B-07 | **Regression tests for untested gate code**: `check-commit-msg.py` negative matrix (33%, blocks every project); suites for `post-lint.sh`, `notify.sh`, `pre-compact-backup.sh` | new | test | approval (small) |
| B-08 | **Governance**: required checks to include the three new scaffolds, `generated-gates` and the mutation self-tests; decide required review / `CODEOWNERS` and whether admins bypass | `PLAN.md:238` + new | settings | owner (repo admin) |
| B-09 | **Debugging-discipline rule + chaos cases**: decide whether a committed non-secret test env is a fix or an adaptation, write it into `systematic-debugging`, then re-grade the env case | `PLAN.md:1334,1345` | decision + paid eval | owner decision |
| B-10 | **Local check robustness**: `check-all.sh:299` trusts only the scaffold root, so `--preset` is red for hono-react, spring-kotlin-react and pulumi-gcp-ts on this machine (trust every `mise.toml`, as `ci.yml:424` does per directory); `release.sh:209` without `uv` → fall back to python+pyyaml as `check-all.sh`'s `pyrun` does; `post-spec-guard.test.sh` / `release.test.sh` should skip, not fail, when their prerequisite is missing (as `check-all.sh:112,139` do) | new | fix | approval (small) |
| B-11 | **Doc drift sweep**: `FEATURES.md:141-143` (agent count), `:321-322` (mutation tools), `:406` (E2E claim, until B-02); `AGENTS.md:101` (isolation presets); adapter README counts (`copilot/README.md:90-91`, `opencode/README.md:73`) — and a `check-docs.py` rule for the counts, so they stop drifting | new | doc + check | approval (small) |
| B-12 | **Groma rescan** so the map shows six presets, the Codex adapter and the mutation stacks | new | tooling | `groma` CLI installed |

Not on the backlog, deliberately: `.forge/runs/` unversioned in this repo (by design,
`AGENTS.md:58`); historical counts in ADRs and `budget.yml` comments (dated records, correct as
history).

## Limitations of this audit

- The Python coverage is of this repository's tooling, measured locally; shell (hooks, gates,
  `run-mutation.sh`) is not measured, only enumerated.
- Run 3 and run 4 needed a `uv` shim and a pip-installed `copier`; a machine with `uv` would
  not, and CI has both. Run 2 is the honest "documented setup only" result.
- "Shipped" rests on local checks plus the last green CI (`5be31e1`); nothing was run inside a
  generated project's own GitHub CI — that is B-01.
- Prose-only behaviours (`upgrade.md`, `adopt.md`, agent prompts) are classified by whether a
  check exercises them; whether an agent follows them is what the stale evals (B-04) measure.

## Follow-up (2026-11-30)

The owner approved B-07, B-10 and B-11; they landed together and are recorded in
`docs/plans/PLAN.md` → Phase 49, which also carries the backlog items that had no home in the
plan (B-02, B-04, B-12) and widens the existing ones (the fail-open item, *Ownership*). The
matrix above is left as measured at `5be31e1`: it is the baseline, not a live status.
Writing the B-07 tests found two real bugs in `post-lint.sh` (lone `.prettierrc` / `.eslintrc*`
read as unconfigured; eslint run on `.json`) and three suites CI never ran (`check-routing`,
`migrate-ids`, `evals-preflight`) — all fixed in the same change.
