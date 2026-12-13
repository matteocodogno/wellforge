# WellForge — Implementation Plan

Status legend: ☐ todo · ◐ in progress · ☑ done

---


## Carried over from the review artifacts (2026-09-21)

`docs/improvement-prompts.md` and `docs/cli-improvement-prompts.md` were exhausted review
documents and were deleted in `63d107e`. Everything in them had shipped **except** these
two, which the deletion took with it — recorded here so they exist somewhere that is read.

- ☑ **Plugin evals.** (Reconciled by WF-001: shipped as the prompt-eval suite —
  `scripts/check-all.sh --with-evals`, 19 cases, the optional `plugin-evals` CI job. What is
  open now is its freshness, tracked in Phase 49.) `claude plugin eval` can run a suite against the plugin's own
  commands and skills (see the `claude-code-guide` agent for the current JSON/report shape,
  sandbox and CI story). WellForge has regression matrices for every *script* and hook but
  nothing that exercises a command end to end as a user would invoke it, so a command whose
  prose stops making sense fails silently — the failure mode this repo keeps rediscovering.
- ☑ **The `jq` / AskUserQuestion hook item.** (Decided by the owner 2026-11-30: both — a
  session-start notice **and** `/wellforge:doctor`. Shipped in Phase 49, B-03.) Hook scripts exit 0 when `jq` is missing
  (`post-spec-guard.sh` says so explicitly), which is correct as a fallback and invisible as
  a state: a machine without `jq` runs with every lifecycle guard silently disabled.
  `/wellforge:doctor` reports `jq` in its toolchain table, but nothing surfaces it at the
  moment a guard declines to run. Decide between a one-time session-start notice and
  leaving it to doctor — and if the answer is "leave it", write that down, because the
  question has now been asked twice. **WF-001 widened it:** without pyyaml *and* uv the done
  gate opens the same way (`post-spec-guard.sh`, "done gate not verified (advisory)"), and
  `SECURITY.md`'s threat model names only `jq`. One decision for both, then the threat model.


## Phase 0 — Foundations & decisions (½ day)

Goal: lock the decisions everything else depends on.

- ☑ Vehicle: **hybrid** — Claude Code plugin + Copier templates + shared CI gates.
  A plugin alone cannot version generated projects or enforce gates in CI.
- ☑ Spec framework: **thin in-house layer** (spec → plan → tasks), spec-kit-style,
  packaged as plugin commands. Rationale vs. alternatives tried:
  - *BMAD*: powerful but heavyweight; too much ceremony for typical WellForge project size.
  - *superpowers*: great skill-authoring patterns — borrow the style, not the framework.
  - *Kiro*: good spec UX but tied to its own IDE/runtime.
  - *cc-sdd / spec-kit*: closest to what we want — adopt the spec→plan→tasks shape,
    but own the prompts so they encode WellForge conventions and don't churn under us.
- ☑ Templating engine: **Copier** — only mainstream engine with first-class
  `copier update` (re-apply evolved template to an existing project) + migration tasks.
  Requires `uv`/`pipx` on dev machines (acceptable; we already require mise).
- ☑ Restructure repo to target layout (`docs/`, `templates/`, `gates/` alongside
  `wellforge-plugin/`); git-init history checkpoint.

## Phase 1 — Spec-driven framework (Pillar 1) (1–2 days)

Goal: one standardized path from idea to reviewed task list, stored in the repo.

- ☑ `commands/spec.md` — `/wellforge:spec <feature>`: interview → write
  `specs/NNN-slug/spec.md` (problem, user stories w/ acceptance criteria, non-goals,
  open questions). User-only approval gate.
- ☑ `commands/plan.md` — `/wellforge:plan`: read approved spec → `plan.md` (architecture,
  data model, API contracts, test strategy w/ AC↔test mapping). Refuses non-approved specs.
- ☑ `commands/tasks.md` — `/wellforge:tasks`: derive ordered, dependency-aware task list
  (`tasks.md`) with per-task "done when" checks; bidirectional AC↔task coverage check;
  re-sync mode preserves completed tasks.
- ☑ `skills/spec-driven/SKILL.md` — conventions: directory layout (`specs/NNN-slug/`),
  status frontmatter (draft → approved → in-progress → done), drift rule
  (code change that contradicts spec ⇒ update spec first).
- ☑ Wire existing `stop-verify.sh` hook to check spec drift against this format
  (replaced old cc-sdd patterns; only fires when the spec dir already has a tasks.md).

Acceptance: a feature can go idea → spec → plan → tasks entirely via commands, output
files are diff-reviewable, and a second developer can pick up the tasks cold.

## Phase 2 — Multi-agent team (Pillar 2) (1–2 days)

Goal: 7 role agents with crisp boundaries, each producing a defined artifact.

| Agent file | Role | Primary artifact | Tools |
|---|---|---|---|
| `agents/product-owner.md` | scope, user stories, acceptance criteria | spec.md sections | read-only |
| `agents/architect.md` | system design, ADRs, stack fit | plan.md, ADRs (reuse adr-writer) | read-only |
| `agents/designer.md` | UX flows, component inventory, a11y | design notes in spec | read-only + playwright |
| `agents/frontend-dev.md` | implement FE tasks | code | full |
| `agents/backend-dev.md` | implement BE tasks | code | full |
| `agents/devops.md` | CI/CD, IaC, MCP/CLI connections | pipeline + infra files | full |
| `agents/quality-engineer.md` | test plans, gate verdicts, exploratory testing | test code + gate report | full + playwright |

- ☑ Write the 7 agent definitions (system prompt: role, inputs it expects, artifact it
  must return, what it must NOT do — e.g. PO never writes code). Designer's artifact is
  `design.md` in the spec dir (added to the spec-driven layout as optional, UI-only).
- ☑ Keep `owasp-reviewer` and `adr-writer` as specialists: architect emits
  `## ADR candidates`, QE recommends owasp passes — both invoked by the caller.
- ☑ Each agent's prompt references the spec format from Phase 1 (agents read
  `specs/NNN-slug/` as their contract; PO/architect carry the format template inline
  since subagents run non-interactively and don't auto-load skills).

Acceptance: each agent invoked standalone on a sample spec produces its artifact without
overstepping its role.

## Phase 3 — Orchestrator (Pillar 3) (1–2 days)

Goal: one entry point that routes work through the team instead of ad-hoc prompting.

- ☑ `commands/orchestrate.md` — `/wellforge:orchestrate <goal>`: classifies the request
  (feature / bugfix / refactor / infra), then drives the matching pipeline:
  - feature → PO (spec) → gate → Architect (plan) → gate → [Designer if UI] → tasks →
    FE/BE devs in parallel per task → QE verdict (max 2 fix rounds, then escalate) → done.
  - bugfix → QE (repro test) → dev (fix) → QE (verify). refactor → architect mini-plan
    w/ invariants → tasks → QE. infra → devops w/ gate on prod-like changes.
- ☑ Handoff contract: each stage's artifact is written to disk before the next stage
  starts (orchestrator passes file paths, not chat context — survives compaction);
  drift reports pause the pipeline and route to the owning agent.
- ☑ Human gates: orchestrator pauses for user approval after spec and after plan
  (AskUserQuestion), never auto-approves; it records the user's decision in frontmatter.
  Specialists dispatched at gates: adr-writer post-plan-approval, owasp-reviewer on QE
  recommendation (findings ≥ medium = defects).
- ☑ Parallelism rule: FE/BE tasks with no dependency edge run as parallel subagents.

Acceptance: `/forge:orchestrate "add CSV export to reports"` runs the full chain on a
sample project with exactly 2 human approval pauses.

## Phase 4 — Scaffolder + connection layer (Pillar 4) (3–5 days, biggest chunk)

Goal: product description in → running repo with connections out, in <30 min.

- ☑ `templates/_shared/CONTRACT.md` — binding contract: common copier questions
  (incl. hidden `generated`/`template_version`), required generated files, versioning.
- ☑ `templates/spring-kotlin-react/` v0.1.0 — extracted from
  `skills/springboot-scaffold/scripts/scaffold.sh` (deleted 2026-09-20 — see Phase 19) +
  react-ts-vite setup + mise skill.
  Questions: base_package, db (postgres/none), ci. Nested Java package dirs via hidden
  derived `package_path` answer (literal `/` in a templated dirname doesn't work).
- ☑ `templates/hono-react/` v0.1.0 — Hono + Drizzle (postgres/none) + react frontend.
- ☑ `templates/pulumi-gcp-ts/` (added template v0.7.0) — Pulumi Infrastructure-as-Code
  (TypeScript) on GCP: per-environment stacks, typed config, a `SecureBucket`
  ComponentResource, a CrossGuard policy pack, and unit tests on Pulumi's mock runtime.
  Questions: gcp_project, gcp_region. Reuses the `quality-node` gate (single `infra` dir).
- ☑ Both emit `.forge/manifest.json` `{ template, version, generated, answers }` and
  `.copier-answers.yml` — the upgrade contract for Phase 6.
- ☑ Both emit project-local `CLAUDE.md` + `.claude/settings.json` (pre-allowed mise/
  pnpm/mvnw commands) + `specs/README.md` — AI-ready and spec-driven on first open.
- ☑ `commands/new.md` — `/wellforge:new`: interview → stack recommendation with
  rationale (or honest "fits neither") → `uvx copier copy` → pristine scaffold commit →
  `mise run install/build/test` as acceptance bar → connections walkthrough.
- ☑ Connection layer — `skills/connections/SKILL.md` + references (github, mcp-servers,
  environments): idempotent checklists, each opening and closing with a verification
  command; incompletable steps become PENDING, never silently skipped.

Acceptance: generation verified live for both presets (defaults + non-default answers,
db=none conditionals, valid pom/package.json/manifest, no unrendered Jinja). Still
outstanding: full `mise run build/test` on a generated project (needs dependency
downloads) and CI-green (needs Phase 5 gate workflows) — both land in the Phase 7 pilot.

## Phase 5 — Quality gates (Pillar 5) (2–3 days)

Goal: the same measurable bar everywhere; CI is the enforcement point, hooks are the
fast local feedback.

- ☑ Reusable GitHub Actions (`workflow_call`) — live in `/.github/workflows/` (GitHub
  resolves `workflow_call` only from that path; `gates/` holds configs+scripts+policy):
  - `quality-node.yml`: lint (zero warnings), `typecheck`, Vitest coverage ≥ **80%**
    lines / **70%** branches (CLI-enforced), lockfile required + frozen install,
    `pnpm audit --audit-level high`, semgrep (WellForge rules + p/typescript).
  - `quality-jvm.yml`: ktlint (full plugin coordinates), JaCoCo lines ≥ **80%** via
    `gates/scripts/check-jacoco.py` (tested pass/fail/floor; <50-line modules skip with
    notice), osv-scanner v2, semgrep (WellForge rules + p/kotlin). detekt deferred to
    template v0.2 (not in pom).
- ☑ `gates/configs/semgrep/wellforge.yml` — central SAST rules (secrets, kotlin println,
  ts debugger). DEVIATION: eslint/ktlint configs stay template-shipped (central refs
  need an npm/maven registry — future work); they propagate via Phase 6 upgrades.
  Coverage thresholds + semgrep + audit ARE central.
- ☑ Templates call the reusable workflows pinned to `gates-v0` (wired in Phase 4;
  tag created).
- ☑ Plugin side: fixed `post-lint.sh` ktlint invocation (full plugin coordinates —
  prefix resolution was broken); hooks run the same project tasks as CI (lint/
  typecheck/compile); the QE agent runs the full gate set with numbers. Template fixes
  found by gate wiring: missing ktlint-maven-plugin in pom, missing @vitest/coverage-v8
  in both frontends, `type-check`→`typecheck` script normalization.
- ☑ Threshold changes require a PR to `gates/` (review = the only discretion point);
  thresholds live in workflow env blocks, documented in `gates/README.md`.

Acceptance: a scaffolded project with a deliberately under-tested module fails CI with
an actionable message; fixing coverage turns it green; no per-project config edits.

## Phase 6 — Lifecycle & upgrades (Pillar 6) (2–3 days)

Goal: presets evolve, fleets follow.

- ☑ STRUCTURAL: moved to copier's monorepo pattern — ONE root `copier.yml` with a
  `preset` question and templated `_subdirectory` (per-template copier.yml removed).
  Required because `copier update` resolves the template from the git repo root with
  PEP440 `vX.Y.Z` tags; per-template tags would be invisible to it. Presets release
  in lockstep; `gates-v*` is a separate tag series.
- ☑ Semver discipline documented in CONTRACT.md: patch = cosmetic, minor = additive,
  major = needs migration. First release tagged `v0.1.0`.
- ☑ `commands/upgrade.md` — `/wellforge:upgrade`: manifest+answers pre-flight, clean
  tree required, plan-of-record with changelog before running, `copier update
  --skip-answered --conflict inline`, AI conflict resolution (keep project behavior /
  adopt template structure; ambiguous → ask), gates verify, single revertable commit.
- ☑ `_migrations` convention documented in root copier.yml + CONTRACT.md (mechanical
  steps only; first entries land with the first breaking release).
- ☑ `gates/` upgrades decoupled: pinned tag bump, one-line PR — upgrade.md forbids
  bundling it into a template upgrade.
- ☑ Fleet visibility: `scripts/fleet-status.sh` — GitHub code search (or --repo-list)
  → reads each repo's `.forge/manifest.json` → table vs latest `v*` tag.

Acceptance ☑ (E2E-tested 2026-06-05): scaffold at v0.1.0 → throwaway template v0.1.1
(content change + version bump) → `copier update` → project at v0.1.1, marker file
arrived, manifest auto-bumped, **zero conflicts**. The test also CAUGHT a real design
flaw: a hidden `generated`-date answer isn't persisted by copier and produced spurious
manifest conflicts on every update — removed (commit fe78f26). Gates-green verification
on upgrade is wired into upgrade.md and lands with the Phase 7 pilot.

## Phase 7 — Pilot & rollout (1 week calendar, low effort)

**2026-09-20 — the first real `mise run install` on a generated project, and it failed
three times over.** Running the outstanding pilot item instead of reasoning about it:

- ☑ **Aggregate tasks never resolved.** Both app presets declared
  `depends = ["backend:install", …]`, but mise merges config walking UP from the cwd, so the
  root never sees `backend/mise.toml`'s tasks — `mise ERROR task not found: backend:install`
  on mise 2026.9.0. `//` addressing and `experimental_monorepo_root` do not exist in that
  version (the setting warns `unknown field` and is ignored, which is why the presets' own
  `experimental = true` looked like it was doing something). Fixed with root pointer tasks
  (`dir = "backend"`, `run = "mise run install"`), which keeps one definition per task.
- ☑ **`./mvnw` in every backend task, and no wrapper is shipped** — the next error after the
  first fix was `./mvnw: No such file or directory`. mise provides `maven 3.9.9`, so the
  command is `mvn`. Eight tasks corrected.
- ☑ **`ktlintCheck`/`ktlintFormat` are Gradle task names** in `scaffold.sh` and the `mise`
  skill (the shipped template already had the Maven goal right, so this hit hand-scaffolded
  services and anyone following the skill).
- ☑ **`jooq.version` pinned to 3.19.18, which was never published** (jooq-bom → HTTP 404).
  3.19.38 is the current 3.19.x and resolves.
- ☑ **Fixed in `v0.10.0`** (was: *Still failing*): `spring-modulith-starter-jooq` has
  never been published in ANY Spring Modulith release — not a missing managed version, a
  nonexistent artifact, so the generated POM did not parse at all. The preset uses
  `spring-modulith-starter-jdbc`, which is what backs the event publication registry;
  the application's own data access is still jOOQ. See `docs/TEMPLATE-MIGRATIONS.md`
  → v0.10.2 for the `EVENT_PUBLICATION` schema initialisation this then exposed.
- ☑ Use WellForge end-to-end — done as the B-01 pilot (Phase 51): six generated projects and
  one adopted, in one repository, every one green in GitHub Actions; one feature per rigor
  tier run end to end and measured.
- ☑ Fix the top friction points (Phase 50, 51) and cut **template `v1.0.0`** (2026-11-30). The
  plugin was already past 1.0 (2.x) and the gates use `gates-vN`, so 1.0 is the template
  series: its contract is now a versioning promise (VERSIONING.md).
- ☑ Onboarding doc for the team: [`docs/ONBOARDING.md`](../ONBOARDING.md).
- ☑ Ownership (closed by B-08, 2026-11-30): decided, not done as first written. No required review
  for PRs to `templates/` and `gates/` while there is one maintainer (a required review would
  block their own PRs; revisit with a second maintainer); changelog per release.
  WF-001 measured where it stands: no required review, `enforce_admins` off, and the required
  checks name only three of the six scaffolds and none of `generated-gates` or the mutation
  self-tests — add those whatever the review decision is.
  **Decided 2026-11-30 (B-08):** the 15 missing checks are now required on `main` (22 in all:
  the six scaffolds, `generated-gates` × 6, the five mutation self-tests, `plugin hooks`, plus
  the seven before). No required review and no `CODEOWNERS` while there is one maintainer — a
  required review would block their own PRs. `enforce_admins` stays off, deliberately: the
  owner integrates by direct fast-forward push, which an enforced check would refuse; the
  `pre-push` self-tests are the local net, CI the remote one. Revisit both with a second
  maintainer.

---

## Phase 8 — Brownfield adoption (added 2026-06-05)

Goal: existing projects get the workflow + calibrated gates without pretending to be
scaffolds.

- ☑ `commands/adopt.md` — `/wellforge:adopt`: survey (read-only) → scope interview →
  AI-readiness (AGENTS.md from OBSERVED conventions, existing CLAUDE.md content
  migrated; settings merge; `.forge/adoption.json` marker — distinct from manifest,
  upgrade stays unavailable) → gates with MEASURED baseline (interface check first;
  npm/yarn and Gradle honestly unsupported → stop and report) → connections → single
  revertable commit. Adds files only; never rewrites existing code/config.
- ☑ Gates ratchet: both workflows accept `coverage-lines-baseline` (+ branches on
  node), 0 = central thresholds; non-zero = per-project measured minimum, raise-only
  via PR, gap-to-target notice on every run. Tagged `gates-v1` (gates-v0 unchanged
  for existing scaffolds).
- ☐ Pilot on a real brownfield repo (pairs with Phase 7).

## Phase 9 — Eval harness / LM-judge (added 2026-06-23)

Goal: close the gap analysis P1 — the non-deterministic verification half (rubric +
LM-judge), so WellForge verifies *how good*, not just *does it pass*.

- ☑ Central rubric `gates/configs/eval-rubric.yml` (weighted dims, floors, pass ≥ 80;
  PR-governed; per-feature `eval.md` raise-only overrides).
- ☑ `evaluator` LM-judge agent (adversarial, evidence-cited; distinct from QE) →
  `eval-report.md`.
- ☑ `/wellforge:eval` command; passing eval = gate into `done` (lifecycle, status,
  implement, orchestrate all wired).
- ☑ Opt-in CI: `quality-eval.yml@gates-v2` + `run-eval.py` (tested offline:
  pass/fail-by-total/fail-by-floor).
- ☑ **Rubric reachable from a scaffolded project** (plugin `2.27.1`, fixed 2026-09-20). The
  whole eval half was wellforge-only and nobody noticed, because it was only ever exercised
  *here*: the evaluator, `/wellforge:eval` and `orchestrate` all read
  `gates/configs/eval-rubric.yml` relative to the project, and a scaffolded project has no
  `gates/` — gates are called by CI, never copied. So `/wellforge:eval` could not run in any
  generated project, and since `production`'s done gate requires an eval PASS, no production
  feature could close. Fixed by a byte-identical mirror in the plugin
  (`config/eval-rubric.yml`, emitted by both adapters too) plus a documented resolution order
  in the evaluator — project `gates/` → CI's `.wellforge-gates/` checkout → tool-bundled copy
  — and a `rubric-sync` CI job that fails if the mirror drifts from the central rubric. No
  template cut: the fix ships with the plugin, so it reaches existing projects on upgrade.
  A reminder that "☑ wired" means wired *in this repo* until the pilot proves otherwise.
- ☑ P2 observability (plugin v2.2.0): `.forge/runs/` run traces (schema wellforge-run/v1)
  written by implement/orchestrate/eval; SubagentStop token-event hook + run-report.py
  cost estimates (central `config/model-pricing.yml`); drift telemetry in traces;
  `/wellforge:status` observability view; evaluator trajectory now reads real traces.
- ☑ P3 intelligent model routing (plugin v2.3.0): central `config/model-routing.yml`
  (frontier/mid/cheap tiers, per-agent assignment + rationale); every agent's frontmatter
  model set to its tier; `check-routing.py` drift guard; CI/in-session judge tiering
  documented. All three gap-analysis material gaps (P1 evals, P2 observability, P3 routing)
  now closed.

## Phase 10 — Rigor tiers (added 2026-06-25)

Goal: match ceremony to stakes — a velocity escape hatch so feasibility work isn't forced
through full production rigor. **Full plan + per-phase detail: [PLAN-rigor-tiers.md](PLAN-rigor-tiers.md).**

- ☑ A — workflow parametrization (plugin v2.7.0): `rigor-tiers` skill, `/wellforge:spike`
  (main-loop fast lane), `--mode` on orchestrate/implement, security floor.
- ☑ B — scaffold dimension (gates-v5, template v0.4.0): `rigor` copier question → manifest;
  tier-conditional CI (spike = security-floor + build; mvp = coverage advisory); README/AGENTS badge.
- ☑ C — graduation (plugin v2.9.0): `/wellforge:promote` pays the deferred debt (brief→spec→plan,
  backfill tests, blocking gates, eval); `/wellforge:status` shows tier + staleness nag.

Defer-don't-lower: a lower tier is tracked debt, raised only via promote, production only on
an eval PASS. Self-CI (`.github/workflows/ci.yml`) added alongside.

**Follow-up fix** (plugin `2.27.2`, 2026-09-20): the `mvp` tier was defined but its path was
blocked. `/wellforge:tasks` and `/wellforge:implement` both gated on an **approved plan.md**
with no tier exception, while `orchestrate`'s mvp pipeline, `promote --to mvp` and
`/wellforge:status` all route mvp features — which have no plan.md *by design* — into exactly
those commands. Followed literally, every mvp feature dead-ended, and nothing in the flow
would ever produce the plan they were waiting for. Both gates are now tier-aware (plan at
`production`, spec at `mvp`, `spike` redirected), the spec-driven skill's absolute "MUST
refuse unless plan.md is approved" bullet is qualified, and the folded-away plan has a
defined home: a `## Architecture notes` section in tasks.md that `orchestrate` already
assumed existed but no format defined. The lesson is the same one Phase 9's rubric fix
taught: a tier that is never exercised end-to-end is a tier that is only *written*.

**Follow-up fix** (plugin `2.27.4`, 2026-09-20): the `done` transition was set in four
places while `done.md` called itself "the single guarded place". `spike.md` flipped it
inline, `promote.md` flipped it **without checking every task was ticked**,
`orchestrate.md`'s mvp close flipped it **without the `done:` date** (its production close
re-implemented the gate correctly, which is how the drift stayed invisible), and `eval.md`
contradicted itself — Step 4 said it doesn't flip the status, its hard rules said it produces
"on the user's confirmation, the spec `done` status". Fixed by making `done.md` the only
implementation and a callable procedure: all three commands now run it, it re-verifies
against the artifacts on disk rather than the caller's recollection, it always stamps
`done: <today>`, and a promoted feature is re-gated at its NEW tier instead of inheriting the
mvp close. The spec-driven skill's "(or `/wellforge:orchestrate`'s close step, same gate)"
parenthetical — which sanctioned the second copy — is gone. Same species as the two fixes
above it: the gate was right in the place that was read, wrong in the places that ran.

## Phase 11 — SDLC extension & hardening (added 2026-06-29)

Goal: close outer-loop gaps and harden the agent system, off the back of an "is this all of
the SDLC?" review (deploy/operate still open; see FEATURES for the honest coverage map).

- ☑ Release management (template v0.5.0, plugin v2.13.0): `/wellforge:release` + per-preset
  `.release-it.json` — version bump + `CHANGELOG.md` from Conventional Commits via **release-it**
  (`@release-it/conventional-changelog` + `@release-it/bumper`); brownfield support in `/wellforge:adopt`.
- ☑ Incremental adoption (plugin v2.15.0): re-run `/wellforge:adopt` to add a skipped layer
  (add-layers mode; merges `adoption.json`, never regenerates the core).
- ☑ Tier-gated effort cue (plugin v2.16.0): a tool-neutral per-tier "how hard to think"
  directive (spike minimal / mvp moderate / production full) — no per-agent config.
- ☑ Agent review — Wave 1 (v2.16.1): stack/path/naming fixes (owasp jOOQ/Drizzle + Hono,
  non-interactive; devops gates path; adr-writer de-cc-sdd). Wave 2 (v2.17.0): defect triage
  to the true owner, proactive security scheduling, dev ADR candidates. Wave 3 (v2.17.1):
  backup-hook de-cc-sdd, `.claude/transcripts/` gitignore (template v0.5.1), designer
  `disallowedTools:[Edit]`, observability schema sync.
- ☑ MIT `LICENSE`; README revamp (Forgey mascot); docs sync.

**Follow-up fix** (plugin `2.27.5`, 2026-09-20): two stack skills told agents to do what the
plugin's own hook blocks. `hono-ts-backend` said `cp .env.example .env` and `react-ts-vite`
listed `.env.production` as the home for "prod secrets", while `pre-bash-guard.sh` refuses any
command mentioning a dotenv file and the `connections` skill names `.mise.local.toml` as the
convention. An agent following the stack skill got stopped mid-setup by its own toolchain.
The Vite half was a security bug, not just a clash: `VITE_`-prefixed values are statically
inlined into the client bundle, so a "secret" there is served to every visitor. Both skills
now route real values to `.mise.local.toml` (injected by mise, so `process.env` and the Zod
schema work unchanged), keep `.env.example` as the committed *manifest* of variable names, and
cite `connections/references/environments.md` as the authority; the `mise` skill's
"`.mise.local.toml` **or** a gitignored `.env.local`" alternative is gone for the same reason.
Also fixes the `docker run --env-file` line, which had the same conflict.

## Phase 12 — Design tooling & template reuse (added 2026-07-05)

Goal: enrich the design stage (Pillar 2) with real mockups, and close the brownfield loop
(Pillars 4/6 + Phase 8) so an adopted project can seed the team's next scaffold.

- ☑ Visual companion for the designer (commit 63fc8cf): opt-in `--visual` flag on
  `/wellforge:design` starts a browser-based companion the designer uses to show mockups,
  wireframes, and side-by-side layout comparisons and read back the user's clicks — instead
  of describing UI in text. `design.md` stays the deliverable; mockups persist as evidence
  under `.forge/design/<feature>/`. Server adapted (MIT) from the superpowers `brainstorming`
  skill — rebranded, telemetry/logo removed, `THIRD_PARTY_LICENSE` retained; adds design-system
  `--theme` overlays (mantine/mui/shadcn/wireframe) so mockups match the project's real
  component library, and per-feature `--session-name` persistence. Triple-gated: flag-enabled,
  interactive-only (never headless `/wellforge:orchestrate`), never the `spike` tier. New
  `visual-companion` skill + designer/command wiring; both template `.gitignore`s ignore
  `.forge/design/`. Verified: E2E serve + themed frame + helper injection + click-event
  capture; all four themes inject; no-key requests 403; mockups persist.
- ☑ Stack profile + gap check, and org-internal template extraction (commit 2935355):
  **(#1)** `/wellforge:adopt` Stage 0 now writes `.forge/stack-profile.json` (structured
  fingerprint) and classifies the project against the shipped presets — `covered` / `partial`
  / `novel` + closest preset + recommendation (informs only, never blocks). **(#2)** opt-in
  extraction reverses a project into a CONTRACT-compliant Copier template the **org owns**, at
  a user-chosen destination, so the team's next service starts from its own proven stack.
  Hard safety gate first: skeleton-only (no domain code), secret scrub, IP/license check, and
  a required `copier copy --defaults` render verification. New `template-extraction` skill +
  `/wellforge:extract-template` command; adopt wires Stage 0 profile, a Stage 1 opt-in layer,
  Stage 5b extraction, and `adoption.json`. Scope-bounded: never writes into the source project
  or the WellForge repo, and **never opens a PR to the WellForge catalog** — upstream
  contribution stays a separate, human-curated decision (deliberately out of scope).

Honest status: both are prompt/skill-authored (no runtime tests beyond the visual-companion
server smoke test and the extraction's `--defaults` render check). Live validation is pending —
a real `/wellforge:design --visual` session and a `/wellforge:extract-template` run on a
brownfield repo (pairs with the Phase 7 pilot). Shipped on the plugin v2.19.x line; plugin.json
was not bumped in those two commits — the version caught up at the Phase 14 release (`2.22.0`),
so both are carried by every plugin version since.

**Follow-up fix** (plugin `2.27.3`, 2026-09-20): `pulumi-gcp-ts` shipped as a template but was
never wired into the front door. `/wellforge:new` hard-coded "the only two — do not invent
others", and its "fits neither → stop, don't force a preset" rule meant an infra request was
actively refused rather than routed to the preset built for it; `template-extraction`'s
gap-check had the same two-preset assumption plus a backend/frontend-shaped heuristic that
lands an IaC repo on "novel" because both halves are *missing*. Fixed: three-preset table
with `pulumi-gcp-ts` framed as orthogonal (it answers "what runs this"), an infrastructure
option in the Stage 1 interview so the path is discoverable at all, the preset-conditional
answer set (`gcp_project`/`gcp_region`, no `db`), and an is-it-an-application-at-all branch
in the gap check. The durable half: both files now name the root `copier.yml`'s `preset:`
choices as the authoritative list, so a fourth preset strands nothing.

## Phase 13 — Loop engineering: parallel worktree isolation (added 2026-07-06)

Motivated by O'Reilly's "loop engineering" (five components: automations, worktrees, skills,
plugins/connectors, subagents). Audit found WellForge already ships four — skills, verifying
subagents, connectors, external state — plus the article's "stay the engineer" spine (human
gates + rigor tiers). Two genuine gaps: **worktree parallel-safety** (this phase) and
**scheduled "heartbeat" automations** (Phase 14, below).

> **Loop-engineering initiative COMPLETE (2026-07-06).** All five components are in place: the two
> gaps are closed — worktree parallel-safety (Phase 13, plugin v2.21.0) and heartbeat automations
> (Phase 14, `gates-v6`/`gates-v7` + template `v0.6.0` + plugin `2.22.0`). Remaining work is **live
> field validation only** (a real scheduled run; agentic routines wired to org cron), which pairs
> with the Phase 7 pilot — not additional build.

- ☑ Worktree-isolated parallel dispatch (plugin v2.21.0): `implement` Step 3 and
  `orchestrate` (feature + mvp implementation) now isolate any batch of **≥2 dependency-
  independent dev agents** in a git worktree (`isolation: "worktree"`) so parallel FE/BE
  edits can't collide in one working tree. Protocol: each parallel agent commits its code on
  its own branch and **does not touch `tasks.md`** (checkbox reconciled centrally, killing the
  one guaranteed conflict); the main loop merges each reported branch into the feature branch,
  reconciles all checkboxes in one commit, and prunes the worktrees. A **merge conflict is a
  "collision"** — two tasks the DAG called independent touched the same file, so the edge was
  wrong: surfaced like drift, resolved by adding the missing `deps:` + `/wellforge:tasks`
  re-sync, never auto-resolved. Solo/sequential batches stay in the main tree (no overhead).
  Wired: `settings-snippet.jsonc` sets `worktree.baseRef: "head"` (worktrees branch from HEAD,
  not the remote default); observability schema gains per-agent `worktree` + `collision_events`;
  CLAUDE.md conventions record the rule.

Honest status: prompt-authored, **smoke-tested 2026-07-06** (not yet exercised through a real
`/wellforge:implement` feature). The commit **flow-back** from an isolated subagent worktree is
not officially documented, so it was verified live in two layers: (A) the reconciliation logic
in a throwaway repo — two worktrees with disjoint edits merge clean + central checkbox reconcile,
and two worktrees editing the same file produce a detected collision (merge aborts, tree left
clean); (B) the real harness — two subagents dispatched in parallel with `isolation: "worktree"`,
each committing in its own worktree, then merged back into an isolated integration branch, clean.
Two findings from (B), now baked into the protocol: the dispatch result **surfaces each isolated
agent's `worktreeBranch`/`worktreePath` in its metadata** (so the parent needn't rely on the
agent self-reporting its branch — that's the portable fallback), and merge-back must use git's
**default merge message** (`--no-edit`) because the Conventional-Commits `commit-msg` hook rejects
a custom `-m "merge …"`. A sequential main-tree **fallback** ships for when isolation is
unavailable. Remaining validation — a real parallel feature batch end-to-end — pairs with the
Phase 7 pilot.

Deferred (not built): scheduled "heartbeat" automations — `on: schedule` gate/dependency audits
and a fleet-drift triage agent that notices when a project falls behind the latest template tag.
The article's automations component; drafted below as **Phase 14** (starts after the Phase 7
pilot proves the core loop).

**Follow-up fix** (plugin `2.27.7`, 2026-09-20): `stop-verify.sh`, the mechanical half of the
drift rule, had been blind since it was written. It used a bare `git diff --name-only`, which
reports **unstaged changes only** — and every dev agent's standing instruction is to commit on
completion, so the moment an agent finished, its work left the hook's field of view. The drift
check and both compile checks then passed by seeing nothing, which is indistinguishable from
passing. Three more defects in the same file: `./mvnw clean compile` on every Stop with no
`timeout` in `hooks.json` (the default budget is 60s — a mid-size reactor blows through it, the
hook is killed, and a killed hook exits non-2 and silently never blocks: the expensive check was
also the least likely to run); `${CHANGED_KOTLIN}${CHANGED_POM}` concatenated without a
separator, so the "first changed file" could be `Foo.ktpom.xml`; and only the Maven root holding
that first file was ever compiled, leaving a second reactor unchecked. Now: changed set =
merge-base ∪ staged ∪ unstaged ∪ untracked, `clean` dropped, a per-root wall-clock budget that
**reports** `NOT verified (advisory)` instead of dying quietly, `timeout: 300` in `hooks.json`,
and every Maven root compiled. Backed by `tests/stop-verify.test.sh` (13 cases, wired into
ci.yml) — verified meaningful by running it against the pre-fix hook, which fails 6 of them.

## Phase 14 — Loop engineering: heartbeat automations (drafted + shipped 2026-07-06 ☑)

Goal: close the last of the five "loop engineering" components — **automations (the heartbeat)**:
scheduled tasks that do discovery + triage on a cadence and **surface work for a human**, instead
of everything being pull-only (a person typing `/wellforge:*`). Extends Pillar 5 (gates run on a
schedule, not only at PR time) and Pillar 6 (a project/fleet *notices* it has drifted behind the
template — today the upgrade machinery exists but nothing watches). Prereq: Phase 7 pilot, so we
tune cadence/thresholds against a real project before automating noise.

**North-star principle — surface, never auto-ship.** Every heartbeat opens/updates an issue,
posts a digest, or drafts a *PR gated on human review*. None merges, deploys, or self-approves.
This is the article's own warning ("stay the engineer") and WellForge's existing gate philosophy —
a heartbeat is discovery + triage, not autonomous shipping. Same defer-don't-lower spine: findings
are tracked debt, a human decides.

Two vehicles, matching the architecture table — deterministic checks as GitHub Actions, judgment
as scheduled agents:

- ☑ **14a — Scheduled gate heartbeat** (Pillar 5, deterministic → GitHub Actions, built
  2026-07-06). The scheduled caller **re-uses the existing `quality-<stack>.yml` gates directly**
  (zero gate-logic duplication) — so it runs the full dependency/CVE audit + SAST + coverage on a
  cadence — and adds ONE new reusable workflow, `heartbeat-report.yml`, that manages a **single
  deduplicated tracking issue**: opens on first failure, updates in place each failing run (never a
  new issue per cycle), closes with a comment when green. Opt-in via copier answers `heartbeat`
  (default true) + `heartbeat_cron` (default `0 6 * * 1`, weekly), recorded in the manifest;
  generated only for `ci == github` AND `rigor != spike` (copier `{% if %}` filename idiom).
  Files: reusable `.github/workflows/heartbeat-report.yml`; `heartbeat.yml.jinja` in both presets;
  copier answers + `gates_ref` default `gates-v5 → gates-v6`; manifest + CONTRACT + gates/README +
  preset README. Verified: renders for spring (backend JVM) and hono (backend Node) defaults,
  correctly **absent** for `rigor=spike`; all three workflow files are valid YAML. **Released**:
  `heartbeat-report.yml` shipped at **`gates-v6`** (tagged + pushed). Full E2E (a scheduled run
  opens/updates the issue) still needs a real generated repo → pairs with the Phase 7 pilot. Chose
  "all three checks + weekly" per user; coverage runs too since reusing the whole gate is more DRY
  than a bespoke subset.
- ☑ **14c — The heartbeat was actually EXERCISED** (2026-09-22). 14a and 14b were both
  released and neither had ever run: `template-drift.yml` and `heartbeat-report.yml` are
  `workflow_call`-only, nothing in CI calls them, and no generated project had reached a
  scheduled cycle — so the first real run would have been the test, in somebody else's
  repository, of a report job whose job is to CLOSE issues. Added `workflow_dispatch` to
  `template-drift.yml` and ran it against this repo:

  **https://github.com/matteocodogno/wellforge/actions/runs/35690889113** — green.

  What it proves, which is the part that matters:
  - `check` took the "no `.forge/manifest.json` — not a WellForge scaffold" branch and
    emitted `behind=false`, as intended for a non-scaffold.
  - `report` ran and reached `Heartbeat green and no open tracking issue — nothing to do.`
    That is heartbeat-report's **no-op branch** — the one that decides whether to close a
    tracking issue, and the branch that was wrong until `gates-v13` (a crashed `check`
    produced no outputs, `'' == 'true'` was false, and the drift issue was closed as
    "green again").
  - `heartbeat-failed` was correctly **skipped**, because `check` succeeded.
  - **`uses: ./.github/workflows/heartbeat-report.yml` resolved.** The local-path form was
    questioned in review on the theory that a consumer's runner resolves `./` against the
    consumer repo; it does not — GitHub resolves it against the repository containing the
    calling workflow, at the same commit. Keeping `./` is also the only maintainable
    choice, because `uses:` accepts no expressions and a fully-qualified form would need a
    hardcoded `@gates-vN` bumped by hand every release.
    **Corrected 2026-12-01: this was wrong.** The run above called template-drift from inside
    this repository, where `./` and "the repository containing the workflow" are the same
    thing. Called from a consumer (wellforge-pilots, gates-v22), GitHub rejected every
    heartbeat at startup: `"./.github/workflows/heartbeat-report.yml" ... workflow was not
    found`, i.e. `./` resolved against the CALLER. So the template-drift heartbeat never ran
    in any generated project from gates-v7 to gates-v22. gates-v23 carries the issue step in
    template-drift itself, and `scripts/check-workflow-calls.py` refuses `./` calls in
    reusable workflows and keeps the two copies of the step identical.

  Still not covered: the failing path (an actually-behind manifest opening an issue) and a
  real scheduled trigger in a generated repo. Both need the Phase 7 pilot, as 14a already
  says.

- ☑ **14b — Template-drift heartbeat** (Pillar 6 — the WellForge-native standout, deterministic,
  built 2026-07-06). New reusable `template-drift.yml`: reads `.forge/manifest.json`, resolves the
  latest `vX.Y.Z` of the source repo (`git ls-remote`, version-aware count), and files/updates ONE
  deduplicated *"N releases behind → `/wellforge:upgrade`"* issue (label `template-drift`) — closing
  it automatically when the project catches up. Reuses the 14a `heartbeat-report.yml` (generalised
  with a `body` input). Wired as a `template-drift` job in both heartbeat callers. Verified: version
  count (0.4.0→2 behind, etc.), heredoc body + `GITHUB_OUTPUT` multiline format, renders in both
  presets. Ships at **`gates-v7`**. Draft-PR stretch deferred.
- ☑ **14b — Fleet heartbeat** (org-wide triage, built 2026-07-06). `scripts/fleet-triage.sh` extends
  `fleet-status.sh`: per repo it reports template drift **and** gate health (latest default-branch CI
  conclusion), grouped by what needs attention + a summary; degrades per-repo, never aborts. The
  scheduled-routine recipe (post to one rolling issue, `gh`-token auth in headless runs, cost bound,
  surface-never-ship) is in `scripts/README.md`. Not a live cron — scheduling is the org's infra.
- ☑ **14b — Spec-health heartbeat** (Pillar 3 — trajectory triage, built 2026-07-06). New
  `/wellforge:triage` command (also the scheduled agent): reads `specs/` + `.forge/runs/` and
  surfaces three deterministic signals — stale `in-progress`, unresolved drift (`drift_open`), and
  passed-QE-never-eval'd (production) — plus lower-tier debt. Read-only digest; the scheduled-routine
  wiring + caveats are in the command. Surface, never fix.
- ☑ **14b — `heartbeat` skill** — canonical conventions for all four heartbeats: surface-never-ship,
  one-deduplicated-issue-per-concern, the deterministic-vs-agentic split, off-for-spike, the cost
  bound + `gh`-auth-degrades rule for agentic ones, cadence, and the run-trace format.

Sequencing inside the phase: shipped the **deterministic GitHub Actions heartbeats first** (gate +
template-drift — cheap, no token cost), then the **agentic** fleet/spec-health triage as runnable
pieces + scheduling recipes.

Honest status: **shipped 2026-07-06 (☑).** Released as `gates-v6` (gate reporter), `gates-v7`
(template-drift + generic reporter body), template **`v0.6.0`** (so `/wellforge:new` scaffolds and
`/wellforge:upgrade` carry the heartbeat callers), and plugin **`2.22.0`** (`/wellforge:triage` +
`heartbeat` skill). Repo self-CI green, including a Node-24 action bump (`checkout@v5`,
`setup-uv@v7`) done in passing. Two things remain, both **deliberately deferred to the Phase 7
pilot**, not gaps in the build: (1) **live E2E** — a real scheduled run firing and opening/updating
an issue; render + logic are verified, but no cron has fired in a generated repo yet. (2) **agentic
scheduling** — fleet + spec-health ship as the runnable data step (`fleet-triage.sh`) + command
(`/wellforge:triage`) + routine recipes, but **live cron is the org's infrastructure, deliberately
not auto-enabled**; the Claude Code routine must degrade to `gh`/API auth in headless runs
(interactive MCP servers may be absent), and cadence/thresholds still want the pilot's real signal.
14b was built ahead of the pilot at the user's request; the pilot confirms whether the agentic layer
earns its keep over the deterministic heartbeats alone.

**Follow-up fix** (plugin `2.28.0`, 2026-09-20): the guard hooks were tested by attack rather
than by reading, and both halves failed. Six bash rules had bypasses — `push -f`, `push origin
+main`, `reset --hard <ref>` (only `HEAD~2..9` was covered), `branch -D`, `rm` with flags in
separate tokens, `DROP TABLE` without a trailing semicolon — and `.envrc`, direnv's file and the
same secret class, was invisible while `.env` was blocked. All six now block, with
`--force-with-lease`, `branch -d` and `rm -rf <path>` still allowed because the worktree and
linear-history workflows depend on them. The structural finding is bigger than the six: the
guard only ever covered **Bash**, because it matches command text. `Write` could create a
secret file, `Read` could read one — the tools an agent actually reaches for. New
`pre-file-guard.sh` (PreToolUse on `Read|Write|Edit|MultiEdit|NotebookEdit`) inspects the
`file_path` *parameter*, so it is exact where the text rule can only guess; `.mise.local.toml`
is deliberately write-allowed and read-blocked, since it is the sanctioned secret store the
setup flow writes but whose values must not reach the transcript. Regression matrices for both
(53 + 48 cases, wired into ci.yml), verified meaningful against the pre-fix guard: 13 fail. The
text-only limits — false positives on any command *mentioning* a protected name, and evadability
by anyone actually trying — are now documented in the plugin README rather than being folklore.

**Follow-up fix** (plugin `2.28.1`, 2026-09-20): the cost half of observability was wrong in
three ways. `trace-subagent.sh` recorded tokens and model but no **agent identity**, so
`run-report.py` could only attribute events by time window — and a parallel batch has
overlapping windows by construction, so each run counted the other's tokens. Measured on a
two-run fixture: both runs reported 1500/2700 tok and $0.045, against a true 1000/2000 +
500/700 split; the estimate doubled, silently, exactly where a run is most expensive. The
hook now records `agent_type`/`agent_id`/`session_id` when the harness exposes them, and
attribution matches window→identity, leaving genuinely ambiguous events **unattributed and
reported** rather than counted twice. Second, the pricing table existed twice — in
`config/model-pricing.yml` and as `_FALLBACK_PRICING` in the script, "kept in sync" by
comment. Both had drifted years stale (Opus 15/75, Haiku 0.80/4.00). The embedded copy is
deleted; a missing table now reports *no* cost instead of a confident wrong one. Third, the
rates are refreshed from the `claude-api` skill's table (Opus 5 $5/$25, Sonnet 5 $2/$10,
Sonnet 4.6 $3/$15, Haiku 4.5 $1/$5, Fable $10/$50) and matched **longest-key-first**, since a
bare `sonnet` key silently charged Sonnet 5 at 4.6's price. 16-case regression matrix wired
into ci.yml. The lesson repeats: a wrong number still prints, so nothing failed.

## Phase 15 — Craft skills: visual direction & debugging discipline (added 2026-08-11)

Goal: two gaps that surfaced from comparing WellForge's skill set against public skill
collections. Both are **discipline** skills (like `rigor-tiers`), not stack conventions —
they govern *how* work is done rather than what a stack looks like.

- ☑ **`frontend-design`** (plugin `2.24.0`, commit 48c61f7). Everything else in the plugin
  pushes toward sameness — reuse the library, match the surrounding code, never add a second
  UI library — which is right for internal apps and wrong when the surface *is* the product.
  This is the gated exception. A **surface-class gate** runs first: a feature inside an
  existing design system → the system wins (the common case, and the skill says so rather
  than implying a shortfall); a new public-facing area → inherit type + neutrals, spend ONE
  new axis; a greenfield first UI / prototype / demo → full two-pass direction. Produces a
  token system (color / type / layout / signature) as an optional `## Visual direction`
  section in `design.md`, which frontend-dev implements as **theme tokens**, never ad-hoc
  CSS. Anti-default calibration names the three AI-design clichés plus **our own fourth**
  (untouched Mantine + slate/indigo Tailwind + `rounded-md` + a gradient stat row).
  Checkable floor: computed contrast (4.5:1 / 3:1), visible focus, reduced motion by media
  query, 360px — plus a font-delivery rule (no CDN `<link>` under a CSP or an offline build).
  Wired into designer (artifact template + when to load), frontend-dev (binding when
  present), `/wellforge:design` step 4, and the Copilot adapter as a command-scoped skill.
- ☑ **`systematic-debugging`** (plugin `2.25.0`, commit e9cbdb8). The `bugfix` pipeline
  covered the *workflow* (QE repro → dev fix → QE verify) but nothing covered the
  *investigation*, and it only existed inside `/wellforge:orchestrate` — while most debugging
  happens in the main loop, in a spike, or inside a dev agent whose own tests go red. Adds
  the **iron law** (no fix without a stated root cause, at every tier including spike), the
  **fix-attempt counter** (3 failures on one symptom = architecture signal → routed through
  the existing drift rule to the architect, never a fourth patch; in a spike it *is* the
  finding), and **never-make-the-symptom-disappear**, which extends the dev agents' existing
  "don't weaken the gate" rule to raised timeouts, unexplained retries, catch-and-log,
  `.skip`/`@Disabled` and lowered thresholds. Phase 4 delegates to `quality-engineer`'s
  bug-reproduction mode rather than restating it, keeping one source of truth for the repro
  rule. The counter **composes** with `/wellforge:implement`'s 2-round QE loop — whichever
  trips first, stops. Wired into both dev agents, QE, the bugfix pipeline, implement's
  escalation loop, and spike's advisory-gate step; Copilot gets the iron law + counter
  repo-wide in `copilot-instructions.md` (no path glob fits an "anything goes red" trigger).

Honest status: both are prompt-authored, verified only by re-running the Copilot adapter
(both land in `.github/wf-skills/`). Neither has runtime teeth — in particular the attempt
counter is a discipline the model keeps, not something a hook enforces. The enforceable
version would be a `PostToolUse` hook counting consecutive edit→failed-test cycles on the
same file; deliberately not built yet. Live validation pairs with the Phase 7 pilot.

**Follow-up fix** (plugin `2.29.0`, 2026-09-20): five agent definitions disagreed with the
commands that spawn them — the same authority-vs-caller split as the earlier fixes, but
inside the agent layer. `designer` claimed `disallowedTools: [Edit]` enforced "structurally"
that it cannot touch code, while inheriting Write and Bash (both adapters already printed
"can't deny 'edit' — relying on the prompt"; only the Claude agent file claimed otherwise) —
now `NotebookEdit` is denied too, the false claim is replaced by an explicit *Files you may
write* contract, and the frontmatter says plainly what is and is not sealed. `quality-engineer`
said "a single ✗ means FAIL, no pass with remarks" while three commands invoke it "in advisory
mode" that did not exist — it is now a defined mode (blocking: SAST-high, lint, typecheck,
security floor; advisory: coverage, reported as a gap and never ✗; the verdict line names the
mode), with the security floor non-advisory at every tier. Both dev agents said "check the box
in tasks.md and commit", the one thing worktree isolation forbids, with the override living
only in the dispatch prompt — the agents now branch on the linked-worktree test themselves,
because an agent that behaves only when reminded is a collision waiting for the dispatch that
forgets. `product-owner`'s spec template had no `rigor:` field that `/wellforge:orchestrate`
expects it to set. `adr-writer` described itself as firing automatically and "offering" updates
— neither possible non-interactively, so the AGENTS.md line was simply never written; it now
appends it itself (and gained the `Edit` it needed to), while the design.md reference is
proposed to the caller rather than written into another agent's artifact.

## Phase 16 — Parallel-safety, round 2: the pilot's field findings (added 2026-08-16)

The first four defects the **Phase 7 pilot** found by running spec→plan→tasks→orchestrate on a
real project (Byline). All four are WellForge-level — they recur on every project and every
batch, not just that one. Phase 13 built worktree isolation and smoke-tested it; this phase is
what a *real* parallel feature batch taught us that the smoke test could not.

Three of the four are the same underlying error: **a worktree isolates the checkout and nothing
else**, and we had reasoned as though it isolated the environment.

- ☑ **`worktree-isolation` skill** (plugin `2.26.0`) — the protocol moves out of
  `implement.md` (which now delegates, as `orchestrate` already did) into a skill, and gains the
  part that was missing. The rule is stated once — **a worktree touches nothing outside itself
  except by explicit allowance** — and backed by a **10-class enumeration** of what a worktree
  can still reach (databases, migration history, ports, containers/compose, credential stores &
  secret env, external caches, sequence-numbered artifacts, external tenancies, machine-global
  files/sockets, the shared `.git`), each with a disposition: **isolate** / **forbid** /
  **accept**. Deliberately *not* two patches for the two failures we tripped over (a shared
  `byline_test` dropped mid-run; a migration applied to shared dev from a since-discarded
  branch) — both were the same shape, *two checkouts, one name, one object*, so the class is
  what gets fixed. A **preflight** runs before any ≥2 batch and states each present class's
  disposition; **unclassified is not a pass** — it means sequential dispatch, not a gamble.
  Includes the isolation-key convention (worktree-derived, never random — cleanup depends on
  it), a symptom→class fault table, and the linked-worktree test
  (`git rev-parse --git-dir != --git-common-dir`).
- ☑ **Env carry-in + the environment-fault class** (the expensive finding). A worktree holds
  the tracked tree at HEAD and nothing else, so every gitignored env file is **absent** and
  secret-backed variables resolve to *empty* rather than erroring — the failure then surfaces
  deep in app code. In the pilot two capable agents independently reported four frontend test
  failures and both concluded "pre-existing code breakage"; the tests were green on the
  integrated branch. That is worse than a wasted cycle: it is a confident wrong diagnosis that
  can lead an agent to "fix" working code. Two halves: **prevention** — the skill's carry-in
  step copies the gitignored env files into each worktree and *verifies* resolution against the
  main tree, where a variable resolving in one and not the other is a hard stop; and
  **diagnosis** — `systematic-debugging` gains an **Environment faults** section making the
  verdict "pre-existing breakage" require two checks first (does it reproduce on the main tree;
  did the config resolve). Reported as `ENV-FAULT:`, owned by nobody, never fixed in code,
  never consuming a QE fix round. Wired into both dev agents + devops (worktree blast radius),
  `quality-engineer` (env faults listed separately from defects), implement's triage, and
  `observability` (`env_faults`, additive — schema id unchanged).
- ☑ **File overlap is a DAG edge.** The pilot batched T8 with T10/T12 correctly per the declared
  graph and they still collided: no dependency edge, same repository file. `deps:` records what
  must exist before what; it does not record what cannot happen *at the same time*. So
  **effective graph = declared `deps:` ∪ `touch:` overlap**, computed before batching, with the
  added edges reported like drift. `touch:` becomes **binding** rather than commentary
  (spec-driven skill): repo-relative paths or globs, `unknown` written explicitly rather than
  omitted or guessed. **Glob overlap counts** — which is what handles the migration case that
  was worked around by hand in the pilot: two tasks creating in `db/migrations/*` collide on the
  *counter*, and their merge is clean while the ordering is wrong. `/wellforge:tasks` gains an
  overlap check at derivation time (declare the edge, merge the tasks, or say why). Phase 13's
  merge-conflict detection stays as the backstop for overlap the lists failed to declare.
- ☑ **ADRs must state the failure shape** (the meta-finding). ADR 0013 in the pilot described
  its rule at *mechanism* level; an agent who had read it, and was actively applying it on the
  read side, reintroduced the same defect on the write side. Correct rule, correctly followed,
  and it still didn't transfer. `adr-writer`'s MADR template gains a required **`## Failure
  shape`** section — the class of mistake, stated so it's recognisable in a context we haven't
  met — plus a **symmetry test** (read/write, request/response, serialize/deserialize: would
  this text catch me in the mirror-image position?) and "no failure shape" as a legitimate,
  explicit answer for pure preferences. The `AGENTS.md` one-liner — often the only part a
  future session reads — now leads with the shape, not the ban.

Deferred to its own cut (template series, so a `vX.Y.Z` release per `docs/VERSIONING.md`):
**per-worktree test-database naming** and a **dev-database guard** in the presets. The plugin
can refuse to *dispatch* into an unsafe batch, but a guard that refuses to run at all from a
linked worktree belongs to the project's own task definitions — the only layer that also covers
a human running the command by hand. That cut is also the right moment to answer the question
this phase deliberately left open: **is the dev database reachable from a worktree at all?**
The skill forbids it by default until a project says otherwise.

**Follow-up fix** (plugin `2.27.6`, 2026-09-20): the integration recipe did not run. Step 3
said `git rebase <feature-branch> <worktree-branch>` from the main tree, and git refuses that
outright — `fatal: '<branch>' is already used by worktree at '<path>'`, exit 128 — because the
branch is checked out in the worktree. Reproduced in a scratch repo, then fixed and re-run
end to end on a two-track batch: the rebase belongs **inside** the worktree
(`git -C <worktree-path> rebase <feature-branch>`), after which `merge --ff-only` from the
main tree works fine while the worktree still exists. Consequence: integration needs the
worktree **path**, not just its branch, so step 2 now asks the agent for `WORKTREE-PATH:` and
step 3 carries a `git worktree list --porcelain` derivation as the fallback. The same section
also contradicted itself — "never a merge commit" three lines above a parenthetical blessing a
`--no-edit` merge-back — so that is replaced by what a refusal actually means: `fatal: Not
possible to fast-forward` says the branch was not rebased onto the current tip, and the answer
is to rebase again, never a flag that forces the merge through. The strongest evidence yet for
this phase's own honest status below: a recipe nobody had executed.

Honest status: prompt-authored, not yet exercised through a real parallel batch — same caveat
Phase 13 carried, and the reason this phase exists. Validation is the next pilot batch, which is
also the only thing that can tell us whether the preflight's sequential fallback fires too often
to be tolerable.

## Phase 17 — Reflexive pass: self-critique before the verifier (added 2026-09-20)

Goal: close the one AI-agent design pattern WellForge had no answer for. Mapped against the
five standard patterns, the plugin covers single-shot (`status`, `triage`), iterative ReAct
(`spike`, dev agents' verify loop), planner-executor (`orchestrate` — the core design) and
verifier-gated (QE deterministic + evaluator adversarial, doubled). **Reflexive** —
generate → self-critique → refine — existed only inside `frontend-design` Pass 2. Everywhere
else an artifact went straight from its author to an expensive reviewer, so a vague AC or a
test that asserts a mock cost a full human-gate, QE or eval round to discover.

- ☑ **`self-critique` skill** (plugin `2.27.0`) — the authority; agents and commands delegate.
  Three rules: **one pass, never a loop** (unbounded self-refinement drifts toward the
  author's taste and burns tokens), **against a checklist, not vibes** ("looks good" on every
  item means the pass didn't happen), and **never self-approve**. Five per-artifact checklists
  of failure modes observed to survive an author's own read — spec.md (unverifiable AC, hidden
  AND, solutioning in the WHAT, assumption smuggled in as fact), plan.md (AC→test gap, prose
  contract, idealized codebase, reflex `Security: NO`), design.md (missing loading/empty/error
  state, unjustified NEW), tasks.md (`done when:` nobody can run, a `touch:` list that lies —
  a scheduling edge, so an omission is a pre-scheduled collision), and code (a test that cannot
  fail, shape drift from plan.md, a corner cut to make something pass).
- ☑ **Wired** into product-owner, architect, designer, frontend-dev, backend-dev and devops
  (one section + a one-line result in each agent's return), and into the main-loop commands
  that write artifacts themselves — `/wellforge:spec` (new step 4), `/wellforge:plan` (step 5),
  `/wellforge:tasks` (step 6); `/wellforge:design` relays the designer's line. `orchestrate`
  and `implement` relay the line so a human gate sees what was already caught. Tier-gated in
  `rigor-tiers`: **off at `spike`** (no agents, and `// SPIKE:` already records the cut), on at
  `mvp`/`production`.
- ☑ **Anti-gaming**, the part that makes this safe to add: the evaluator is explicitly
  forbidden from crediting an author's own review — a "Self-critique: clean" line is a claim
  about an artifact, not evidence about it. The pass gates nothing and blocks nothing;
  independent verification stays the authority. Copilot gets the rule repo-wide in
  `copilot-instructions.md` (it runs one chat mode at a time, so the human *is* the next
  reviewer there); OpenCode picks the skill up through the generic skill copy.

Honest status: prompt-authored, verified by re-running both adapter generators and the
model-routing guard. No runtime teeth and deliberately none — a hook cannot tell a real
critique pass from a line of text claiming one, which is precisely why the evaluator is told
to ignore the claim. What would falsify the phase: human-gate iterate-rounds per spec, and
QE/eval first-round FAIL rates, before vs. after. Both need the Phase 7 pilot.

**Follow-up fix** (plugin `2.30.0`, 2026-09-20): three gaps where a command's inputs didn't
match its outputs. `/wellforge:status`'s phase table needed "QE passed" to route an `mvp`
feature, but its Gather step never collected a QE verdict — QE writes no artifact, so the
verdict exists only in `.forge/runs/`, which `/wellforge:triage` reads correctly and status
did not. Status now reads it the same way, and the table distinguishes PASS / FAIL /
**unknown** rather than treating a missing verdict as a pass. `superseded` was defined in the
spec-driven lifecycle diagram and implemented nowhere: no command set it, none read it, so an
abandoned spec stayed `in-progress` forever and `/wellforge:triage` reported it as rot with no
way to clear it. It now belongs to `/wellforge:done --superseded-by <NNN-slug>` — the same
guarded place every other status transition lives, with no done gate (nothing was claimed, so
there is nothing to verify), a refusal on an already-`done` feature, and a required successor
that must resolve. `status` shows it as retired, `triage` skips it but flags a dangling
`superseded_by:` as a broken pointer. Third, `triage` wrote `command: triage` into run traces
while the observability schema's enum listed five values not including it — the enum now has
six. Small, but it is the schema half of a trace that an evaluator reads as trajectory
evidence.

**Follow-up fix** (plugin `2.31.0`, 2026-09-20): the packaging and prose layer. The plugin
README listed **13 of 19 commands and 7 of 18 skills** and omitted the `context-hub` MCP
server — a command nobody can find is a command that does not exist — and `plugin.json` had
drifted a patch ahead of the version CLAUDE.md quoted. Both are now enforced by
`scripts/check-docs.py` (README covers every command/skill/MCP server, version in sync,
every skill description within the loader's 1024-char limit, no dangling `[[wiki-link]]`),
wired into ci.yml beside the routing guard. `notify.sh` had two injection surfaces: the
message text was interpolated into an AppleScript string (a `"` ends it and the rest runs)
and sent to Telegram with `parse_mode=Markdown` and no escaping, so an unpaired `_` or `*`
— `snake_case_name` — returned a 400 the user never saw, because the call is backgrounded
with output discarded; now argv-passed and plain-text, with `--data-urlencode` (`-d` does
not encode, so an `&` truncated the field). `pre-compact-backup.sh` and `session-start.sh`
ran in **every** repo where the plugin is enabled at user scope, the former writing
`.claude/transcripts/` into unrelated projects; both now carry the same
`specs/`-or-`.forge/` scope test `trace-subagent.sh` always had. Roadmap leakage
(`Phase 7 pilot`, `US-3 / AC-3.1`, a `docs/plans/PLAN.md` pointer) is gone from shipped skill and
command prose — those identifiers resolve to nothing in a user's project. And the tier/terse
Step 0 and the QE-FAIL triage table, duplicated verbatim across implement / orchestrate /
promote, are now defined once in `rigor-tiers` with each command citing it and stating only
its own deviation.

## Phase 18 — Operability: doctor, dry runs, the third exit, portable conventions (added 2026-09-20)

Not defects — five gaps where the plugin promised or implied something it didn't carry.

- ☑ **`/wellforge:doctor`** — health check with a fix command per FAIL: toolchain
  (`jq` in particular, whose absence makes every hook exit 0 while doing nothing), declared
  MCP servers, hooks whose scripts exist and are executable (a missing one fails *open*),
  both drift guards, project shape and template-drift, and the git policy config. `--tests`
  runs the four regression matrices from the installed plugin, which is otherwise only
  possible by pushing. It closes with the command index, so it doubles as the `help` the
  plugin never had. Read-only by hard rule: it diagnoses, it never fixes.
- ☑ **`--dry-run` on `upgrade`, `promote`, `adopt`** — previously only `release` had one,
  and these are the three commands that rewrite a repo that already exists. Same shape each
  time: what would change, what would run, what is irreversible, and **what it cannot
  predict** (upgrade's `--pretend` doesn't resolve conflicts; promote can't know whether the
  eval will pass; adopt's plan is only as good as its survey). A dry run spawns no agents —
  an agent that runs has already changed the world.
- ☑ **`archived` — the third terminal status.** `/wellforge:status` and `/wellforge:triage`
  had been telling users to "promote or archive" since they shipped, with no archive to
  reach for: the only exits were to finish the work, lie with `done`, or hand-edit
  frontmatter. Now `/wellforge:done --archive "<reason>"`, reason **required**, alongside
  `--superseded-by`. Distinct from superseded (another spec took over) and from done (it
  shipped); triage skips all three.
- ☑ **Three skills for conventions the plugin kept citing but didn't carry** —
  `git-policy` (the commit format, the rebase-not-merge rule, the four enforcement layers,
  and what to do when a gate rejects you), `quality-gates` (the catalogue, the
  referenced-never-copied calling convention, tier behaviour, and how a threshold changes),
  and `template-contract` (one root copier.yml, the shared questions, the manifest, the two
  version series). All three existed only as repo files — `CLAUDE.md`, `gates/README.md`,
  `templates/_shared/CONTRACT.md` — which a *generated* project cannot read. An agent
  working in a scaffolded project now carries them.

`check-docs.py`, added hours earlier, caught the new command and all three skills missing
from the README before this was committed. That is the intended failure mode.

**Follow-up to the stop-verify fix** (plugin `2.34.1`, 2026-09-20): making the drift check
branch-wide gave it a surprising failure mode — a one-line typo fix in `spec.md`, committed
several commits back, blocks *every* Stop for the rest of the branch. That is the rule
working, but "I fixed a typo and now Claude can't stop" doesn't feel like a rule working.
Worse, testing it showed **the prescribed escape did not work**: `/wellforge:tasks` re-sync
on a cosmetic edit correctly changes nothing, `tasks.md` stays out of the change set, and
the hook keeps blocking while telling the user to run the command they just ran. Fixed by
making re-sync **always stamp `synced: <date>`** — which is also the honest record (the task
list was re-checked against the spec; it did not have to change) — and by rewriting the hint
to name the fix, the branch-wide scope, and why an old commit is implicated. Documented in
the drift rule and the hook table; two regression cases pin both halves.

**Follow-up — the one hole in defer-don't-lower** (plugin `2.35.0`, 2026-09-20): tier
precedence put `--mode` above a feature's recorded `rigor:` unconditionally and silently, so
a `production` feature could be run at `mvp` for a pass — skipping architect, designer and
the eval — with nothing said. The flag still wins (there are honest uses: two quick tasks
before the full pipeline), so the rule is enforced by **announcement**, not refusal: a
downgrade now prints what it skips, that the recorded tier is unchanged, and that
`/wellforge:done` still gates at the higher tier — which was already true and is the reason
allowing it is defensible. A raise needs no warning. It is also recorded (`rigor_recorded`
in the run trace) and **surfaced** by `run-report.py`, so a cheap run stays legible after
the transcript scrolls away; recording without surfacing would have been archival, not
useful. Defined once in `rigor-tiers`, so implement and orchestrate inherit it.

**Cosmetic cleanup that wasn't** (plugin `2.35.1`, 2026-09-20): converting 52 inert
`[[wiki-links]]` into relative markdown links that actually resolve required checking they
survive the adapters — which is how the **adapter generators were found emitting all 44
skill files EMPTY**, in both OpenCode and Copilot, for as long as that code has existed.
Cause: `open(p, "w").write(translate(open(p).read()))` — Python evaluates `open(p, "w")`
before the argument, truncating the file to zero, so the read returns `""`. The generators
reported "44 skill files" throughout, because they counted files, not bytes. Fixed in both,
with an `assert_nonempty()` that refuses to finish a generation containing a zero-byte file.
The skill library those two tools ship has never actually contained anything until now.
Pricing was also re-verified against the **live** page rather than the `claude-api` skill's
cached table (a cache checking a cache): every base rate matched, six older/retired models
were added so an old id in a trace is not priced at a fifth of its cost, and the
not-modelled multipliers are now named with their sizes.

## Phase 58 — WF-009: headless runner and minimal scheduler (added 2026-12-11)

Spec `specs/20261211-headless-runner/` (plan: `plan.md`, §17 authoritative; decisions: `decisions.md`).
A node-local execution control plane for one repository: `forge-sched.py serve` (foreground, started by
the operator) accepts run requests through a local `AF_UNIX` gateway, turns the compiled plan into
WF-007 tasks with dependency edges, approvals, footprints, budgets and deadlines, runs each attempt
through WF-008A `run_attempt` with an execution adapter (`fake`, `claude-code`), delivers the result by
plumbing into its own `repo.git`, and recovers after a restart. Store v3 (additive), execution-adapter
contract 0.2, `forgesched` standard library only. Trusted automated execution on a
`trusted_development` node; **not** protected autonomous operation. ADRs
`docs/adr/20261211-trusted-runner-session.md` and `docs/adr/20261211-runner-delivery-snapshot.md`.

**Status: ☑ closed 2026-12-13, product code on main at 161a856.** QE PASS 35/35 at 161a856, security
review PASS WITH NOTES, official evaluation PASS 81.8/100 on the unchanged default-v4 rubric (the earlier
78.2 FAIL stays in `eval-report.md`), T12 checked, done gate passed and `status: done`. The closure
records (QE and eval reports, T12, status) reached main through a documentation-only pull request.

*Branch-protection incident (2026-12-13), recorded as a procedural violation, not an authorized
exception.* The product code reached main by a direct fast-forward push of 161a856 from an admin
account. Every required check was green on that commit, but because admins are not covered by the
protection the push was accepted and logged by GitHub as a bypass of the 27 required status checks,
which broke the condition that a merge must not bypass protection. The operator acknowledged it; the
product code was not reverted and history was not rewritten. The push-to-main CI on 161a856 then
passed. Corrective rule: integrate into main only through a pull request whose own required checks
are green; no direct push, admin merge or bypass, even for a commit whose checks already passed.

Decisions (maintainer, 2026-12-11):
- **D1:** a `runner` session for trusted-development nodes; `scheduler` and the unattended refusals
  stay unchanged for WF-008B.
- **D2:** WF-007 store schema v3, additive, with requeue, queued-cancel and run-reopen transitions.
- **D3:** WF-005 contract 0.x extension: worker-launched execution adapters; WF-008A owns the process.
- **D4:** a minimal Claude Code execution adapter (`native-execute`, `native-review`) inside WF-009.
- **D5:** the full profile with a real harness is verified with the fake harness only.
- **D6:** credentials for live runs come from the official login into the runner's own config dir
  (or an explicitly granted API key); WellForge reads no Keychain entry and persists nothing (R13).
  *Reconciled 2026-12-13 (WF-009 D3):* the API-key mode is a reserved extension point in WF-009, refused at
  readiness; end-to-end API-key execution is assigned to WF-008C.
- **D7:** authorized external operations: feature-branch push and CI, at most three live runs within
  USD 6, a fast-forward to main once every gate passes; release and tag excluded.

WF-008A amendments (each with tests; none widens a refusal):
- **A1:** the `runner` session (attended, trusted development, euid ≠ 0).
- **A2:** `LaunchSpec.harness_config` (`CLAUDE_CONFIG_DIR` / `CODEX_HOME`), host backend only.
- **A3:** `RunRequest.lease_s`, up to 14400 s.
- **A4:** head and tail output retention around one truncation marker.

Known limits: on macOS the host backend cannot verify termination (R2), so host attempts end in
`needs_human`; macOS validation uses the container backend on Docker Desktop. A CLI-started runner
cannot run container attempts until WF-008B provisioning. Codex execution is unverified.

### Debt (filled at close)

- API-key mode is reserved and refused at readiness; end-to-end API-key execution, and gating or removing
  the reserved `launch()` path, belong to WF-008C.
- WF-010 liveness: a run that enters `recovery_required` with a task in flight is never reopened
  automatically (the store does not reconcile the tasks of a run that is not open).
- Native execution on the container backend is refused (D-NATCONT-1, WF-008C); macOS live login deferred
  (D-AUTH-1); deadline enforcement verified with the fake harness only; effort not observable.
- AC-3.4 has an end-to-end scenario but no order-randomising mutant; the Claude Code adapter's minimum
  attempt cost is nominal; approvals do not bind `plan_sha256` yet (WF-008B, security note L3).
- Evidence freshness on main: the branding commit 6add177 (plugin metadata, docs) landed after 161a856,
  so under evidence-v1 `forge-state` reports the QE, security and eval evidence as no longer applying
  on main. The verdicts stand for 161a856; no new evaluation was run.

## Phase 57 — WF-024: factory performance and workflow optimization (added 2026-12-10)

Spec `specs/20261210-factory-performance/` (plan §1 holds the Phase A measurements: WF-008A 61.1 h,
~40% operator wait, 6.5x tokens per task vs WF-006, context per turn 133k → 258k). Changes the
process, not the gates: governance envelope and four fixed material classes, `completes-after:` and
pending decisions, a `risk:` axis separate from rigor, revision-bound evidence (shadow, replay,
then enabled; ADR `docs/adr/20261210-revision-bound-evidence.md`), PERF-11 (status and gate read the
same eval result), context packs, compact decisions. A progressive benchmark (A e8491d3, B ced58f3, C
WF-024) measures it as a process comparison, without significance claims. Out of scope: WF-008B/C,
WF-009, WF-010-013.

**Status: ☑ closed 2026-12-11, merged to main at 184e67f.**
- Gates passed: QE 28/28, security PASS (full review plus incremental confirmations, see the
  feature's security-report.md), eval PASS 81.8 after FAILs at 62.7 and 78.2, done gate passed.
- `full` stays the default. `native` is opt-in for low and standard risk, and critical risk stays
  on `full`.
- Benchmark: 8 of 16 runs; the time target was met (1.8×), the token target was missed (3.1×).
- The Go 1.27.5 security maintenance commit is 723d998.
- Not done, separate decisions: the plugin release and the go-service template v1.1.3 release.

Accepted debt (operator, 2026-12-11), by the roadmap item that owns it:
- **WF-009 (headless runner and scheduler):**
  - per-run token and cost telemetry from the runner, not the bench harness;
  - the actual model and reasoning effort recorded per agent (AC-4.5 holds only as `unknown`
    today);
  - budget enforcement before each dispatch, not after streamed overshoot;
  - traces for every task run (T1–T15 have none).
- **WF-010 (policy and enforcement):**
  - protected evidence provenance: gate records the worker cannot write;
  - the reviewer's read-only role is enforced by prompt only;
  - check output tails are stored unredacted in `.forge/runs/`;
  - the `.forge/**` evidence class also covers policy files, but its stated reason covers only
    traces.
- **WF-011 (evaluations and evidence):**
  - independent attestation;
  - an `incremental` evidence scope, because chained security confirmations are recorded as
    `full`;
  - full-profile close-commit judging (native has it).
- **WF-024 follow-ups (no owning item yet):**
  - native token overhead: measure on a larger feature, then trim the native prose and the
    prepare/verify output;
  - risk precision: `critical_content` false positives and camelCase misses;
  - an effective-risk test that separates max(declared, footprint) from footprint alone (the
    invariant holds; checked read-only on all 8 combinations);
  - plan §11 *Gate* still says "compiled plan" where the code reads the native definition plus
    the project policy;
  - the ADR cites `benchmark/t2-summary.md` (it is under `results/`);
  - the goal regex stops at a `#` line inside a code block (fails safe to the title);
  - forge-state.py size (1,991 lines);
  - `docs/**` code counted as documentation;
  - the mutation tool fetched at an unpinned `@8`;
  - a sandboxed bench judge.

## Phase 56 — WF-008: workspace and worker isolation (added 2026-12-09)

Spec `specs/20261207-workspace-isolation/` (plan: `plan.md`, normative; decisions: `decisions.md`). Workers get
a real isolation boundary and the store gets a way to know what a run left behind: the `forgeworker` package
(`wellforge-plugin/scripts/forgeworker/`, standard library only) and its thin CLI `forge-worker.py`, plus
WF-007 **schema v2** (managed-resource obligations). A library plus CLI and **additive**: no existing command,
hook or `.forge/runs/` trace changes behaviour, and no command uses it yet.

- ☑ **T1-T7 — foundations and the fence.** Closed error codes, sleep-inclusive deadlines, descriptor-based
  filesystem hardening, verified process signalling; WF-007 v2 (obligations, triggers, inspector protocol,
  recovery obligation phase) with the released v1 client as a test fixture; the stdlib Docker Engine client over
  a fake Engine API server; the per-attempt lock, seal and `may_execute` journal; the runtime ledger (sentinel,
  epoch canary, continuity, retirement); quiescence (nonce adoption, tombstones, barriers) and `reconcile_attempt`.
- ☑ **Checkpoint 1 (two remediation rounds).** Docker endpoint and peer verification with a recorded
  allowlist, one sealing protocol (`recover` no longer seals attempts with obligations), lease semantics,
  REPLACE/UPSERT guards, boot-session identity, the mandatory duplicate-name probe, stricter `attested_loss`,
  the terminal `unused` tombstone state, a public journal API, `take_over_active_lease`. QE PASS, security
  PASS WITH NOTES; no third round.
- ☑ **T3, T8-T13a — checks, policy, credentials, workspace, backends, run.** First stage and static closure checks,
  `doctor`, node identity layers; the guarantee matrix as data and the autonomous capability gate; credentials
  (`env`/`fd`, stdin bootstrap, exposure records); image verification (never a build); source acquisition,
  provisioning, the client tar policy, the bytes-only handoff and the quarantine registry; the `host` and
  `container` backends; staged cancellation, owned-only cleanup, one attempt per dedicated controller process,
  the CLI; host process-group obligations.
- ☑ **T14 — real Docker.** The suite `forgeworker-docker.test.py` passed 193/0 in both mandatory Linux CI jobs
  (CI run 48285329759 on a6bb2fb: rootless dockerd on Docker 29.10.1, rootful dockerd on Docker 28.0.4 through the
  narrow trusted-group amendment of plan 19.2, which resolved the F-1 finding that a rootful socket is `root:docker`
  0660; canary exits 137 graceful and 255 hard on both) and 193/0 on a macOS Lima rootless instance. Docker Desktop
  (development-only) and local Docker-in-Docker runs are stand-ins, not CI; no CI run covers macOS or WF-008B
  provisioning. The Lima checklist is run per release.
- ☑ **T15 — docs and ADRs.** The seven WF-008 ADRs rewritten to the code, eight new ones, the pin test
  `scripts/tests/forgeworker-adr.test.py`, AGENTS.md, README, FEATURES, the site, PLUGIN-MIGRATIONS 2.81.0 and the
  worktree-isolation skill (interactive versus unattended guarantees).
- ☑ **T16 — distribution and map.** The deterministic layer ships the package and the CLI, the Codex layout is
  regenerated by the generator, Groma gets a `worker-isolation` container.
- ◐ **T17 — closing gates.** QE and security review passed after fix round 1 (the trusted-invocation gate for
  `reconcile`/`cancel`, no autonomous downgrade by `node reprovision`); the first eval failed (74.5/100), fix
  round 2 of 2 in progress (host runs without a Docker runtime, CLI parity for `inspect` and dev `node provision`,
  a real-Docker check of the `unrestricted` preflight).

**Decisions** (reasoning in `decisions.md` and the ADRs): the backend owns launch; isolation is a node property
from `node.json`, never a request field; fail closed and never fall back to `host`; images verified, never built;
every mutation journaled before it is sent; resources are obligations, released only on verified state, enforced
in the database; uncertainty ends by a nonce, a tombstone or a barrier, never by time; the Docker endpoint is
verified on the connection used, with a recorded trusted group (root-equivalent) for rootful Linux only.

**Known limitations, stated plainly:**
- A macOS `host` run ends `termination_unverified` except across a reboot; the macOS container path is the Lima
  rootless reference, verified by a checklist per release; Docker Desktop is development-only.
- The closure checks are misconfiguration detection rooted in a protected installation WF-008B has not built.
- A cloud-connected harness is unavailable: grants only under enforced `none`/`run-local`, so no model-API egress
  (until WF-008C). WF-008 revokes no credential; redaction is best effort; volumes are monitored, not capped.
- Accepted residuals: block-level clones and store rollbacks including the runs root are undetected; a frozen
  controller keeps tombstones until a reboot; the exit-255 barrier mapping is verified on Docker 29.10.1 and 28.0.4 only;
  worker-derived git packs are parsed on the host after the helper's fsck; same-uid compromise on
  trusted-development nodes; `plans` and non-obligation `tasks` are not REPLACE-guarded (`plan.md` sections 15, 19, 19.1).

**Deferred, by design:**
- ☑ **WF-008B: autonomous deployment.** Service identity, the protected installation, runtime install and boot
  autostart, node provisioning, worker-image pull with provenance, persistent non-interactive Docker socket
  provisioning for rootless and Lima, boot recovery, real unattended harness authentication.
  Status: done (2026-12-13; QE PASS, security PASS WITH NOTES, eval PASS after the maintainer's D3 amendment that
  moved AC-7.2's worker delivery to WF-008C AC-6.2 / I15; the earlier eval FAIL 65.5 is kept; landed through a protected
  PR with a rebase merge): Linux is the autonomous target; native macOS autonomous deployment deferred by the
  2026-12-12 scope amendment (its real-host identity acceptance failed: the VM's Apple-launched XPC service kept
  directory groups; recorded as failed, follow-ups QEMU/HVF feasibility and a Linux guest node); Linux kernel-credential
  runtime identity added; WF-009 merged (161a856); T12: the scheduler runs as the node's `scheduler` target behind the
  ops-group gateway (no execution adapter on a node until WF-008C)
  (`specs/20261211-autonomous-deployment/`, `forge-node.py` + `forgenode/`, ADR
  `docs/adr/20261211-node-deployment-and-credential-bootstrap.md`). Scope narrowed by the design approval:
  images are pulled by authorized digest, never built; no real-host evidence and no Keychain caller-isolation
  proof yet; authenticated model execution is WF-008C's.
  - **Mandatory integration blocker B-1 (from WF-009, recorded 2026-12-11): compiled-plan double read.**
    Protected autonomous deployment must not ship until this is fixed and tested.
    - *Where:* `wellforge-plugin/scripts/forgesched/request.py` `submit` step 5 opens and `json.loads` the
      compiled plan without validating it. It derives the executability verdict, the tasks, edges, footprints,
      retry classes, the `preauthorized` gate check and so the approval bindings from that copy
      (`dispatch.build_tasks`). `_write` then calls `store.create_run(plan_path=path)`, which reads the file a
      second time, validates it (`_validate_plan`) and records `plan_sha256` from the second read.
    - *Invariant affected:* immutable plan identity and authorization binding. The run's recorded
      `plan_sha256` must identify the exact plan from which every task, edge, footprint, gate and approval
      binding of that run was derived, and that plan must have passed schema and integrity validation before
      anything was derived from it. With two reads, a write between them (a same-UID process, a plugin
      upgrade, a non-atomic copy) yields a run whose tasks come from unvalidated content A while the store and
      every approval binding name plan B.
    - *Why it is tolerated in WF-009 only:* in trusted development every process of the operator uid can
      already write the plugin, the store and `repo.git` (the same-UID assumption,
      `docs/adr/20261211-trusted-runner-session.md`). Under a protected installation and a separate service
      identity that assumption is gone, and this window becomes a real integrity gap.
    - *Proposed fix (single snapshot):* read the plan exactly once with the store's bounded, no-follow reader
      (`_read_plan_file`); validate those bytes once with the existing WF-006 validator (`_validate_plan`,
      no duplicated logic); derive tasks and the executability verdict from that validated object only; pass
      the same bytes to `create_run(plan_bytes=raw)`; assert that the recorded `plan_sha256` equals the
      snapshot's digest and include it in the request/approval binding. The compiled plans live in the
      root-owned protected install. Keep the workflow-compat read-only exemption for `request.py`.
    - *Done when:* a regression test swaps the plan file between the derivation and the store write and shows
      the run is either consistent with the snapshot or refused, never mixed; and a test shows an invalid plan
      is refused before any task is derived.
    - *Status (2026-12-13): fixed in WF-009.* The operator transferred B-1 to WF-009 (final evaluation
      remediation, decision D1), superseding the earlier assignment to WF-008B T12. `submit` now takes one
      bounded snapshot (`forgerun.store.read_plan_snapshot`: `_read_plan_file`, now bounded on the read itself,
      then `_validate_plan`), derives everything from it, persists the same bytes with `create_run(plan_bytes=)`
      and refuses `plan_not_executable` if the recorded `plan_sha256` differs from the snapshot's. Regressions in
      `scripts/tests/forgesched-request.test.py` (B-1 section) fail on the old code and pass on the new. The plan
      read is not no-follow (no existing guarantee required it; the single read resolves a link once).
      WF-008B T12 now verifies the invariant after integration and does not implement a competing fix.
- ☐ **WF-008C: controlled egress.** An enforced outbound policy; until then no cloud-connected isolated harness.
  In progress on its own branch (`specs/20261211-controlled-egress/`, design approved 2026-12-11): the policy
  contract, the relay, the backend, negotiation and the real-Docker section (T1–T7) are implemented; Linux CI,
  the WF-008B/WF-009 integration (T8, T9), the Lima window and the mandatory real-harness run (T10) are open.
- ☐ **WF-009 / WF-010.** The scheduler, the operator-to-service channel, automatic reconciliation, credential
  renewal and revocation, the authorization verifier and policy enforcement.
- ☐ **WF-008 follow-ups (accepted, non-blocking).** Recorded in `specs/20261207-workspace-isolation/security-report.md`
  and `qe-report.md`: S-3 the admin gate falls back to "not euid 0" when `node.json` is missing (retire, cleanup,
  image verify; an empty `node_binding` in the retire audit row); S-4 the CI Docker apt key check should require
  exactly one key in a `mktemp` file; S-5 pin GitHub Actions by commit SHA; S-6 `images.py` identifier regexes
  should use `fullmatch`; S-7 screen `env:` grant source names; N-1 `cancel`'s gate trusts the given `--state-dir`;
  N-2 the reprovision downgrade guard is a policy guard, not a boundary against the service identity that owns
  `node.json`; QE N1 one fake-daemon hang under load in the dockerapi suite (plan 19.1 residual; give the fake's
  `recv` a timeout and make `close_stdin` record its error); `runtime retire` reaches only `attested_loss` until
  production observers exist; the success path of `forge-worker check` needs the WF-008B protected install. L-1: `node reprovision --profile autonomous_isolated` on a state dir with no `node.json`
  creates an autonomous node (the CLI's autonomous refusal covers only `node provision`); L-2: under plan 19.5 a
  refused or timed-out preflight probe is recorded, not gated, and is never proof of isolation.

## Phase 55 — WF-007: durable run state and recovery (added 2026-12-06)

Spec `specs/20261206-durable-run-state/`. Run state gets a durable, crash-tolerant form: the
`forgerun` package (`wellforge-plugin/scripts/forgerun/`, standard library only) and its thin CLI
`forge-run.py`, over one local SQLite store at `<git-common-dir>/wellforge/run-state/runstate.sqlite3` (moved from `wellforge/runstate.sqlite3` in fix round 2, see below). It is
a library plus CLI and **additive**: no existing command, hook or `.forge/runs/` trace changes
behaviour, and no command writes to the store yet.

- ☑ **T1 — foundation.** Closed error codes, canonical JSON, injectable clock, named crash-point
  registry, store location (git common directory, repository and worktree identity, self-excluding
  fallback, `store_tracked`), the SQLite >= 3.51.3 runtime check, pragmas applied and read back
  (WAL, `synchronous=FULL`, macOS `fullfsync`), `BEGIN IMMEDIATE` writes, schema v1 with append-only
  and immutability triggers, `doctor`; the Linux durability row of the storage ADR.
- ☑ **T2-T3 — lifecycle and leases.** Runs, tasks, attempts and plans with a transition table the
  database also enforces; renewable leases, per-task fencing tokens, expiry as a recorded move to
  `recovery_required`, never a reassignment.
- ☑ **T4 — idempotency.** Three mechanisms kept apart: (`execution_id`, `seq`) for runtime events,
  `request_id` plus a payload fingerprint for calls, `effect_id` with intent-before-effect for
  external effects; no exactly-once claim.
- ☑ **T5 — recovery.** `recover` resolves only on observations from a caller-supplied probe and
  verifier; anything else goes to `needs_human`; `resolve` is the human decision (fix round 2: ready only from `needs_human`, naming the attempt and effects; from `recovery_required` only an administrative end); compare-and-set
  writes (`raced`), idempotent by state.
- ☑ **T6-T7 — replay, exports, import.** Every table rebuilt from the journal (`replay --verify`);
  JSONL and v3-trace exports published atomically; v1-v3 traces imported read-only with original
  bytes and provenance; the WF-006 trace is the regression fixture.
- ☑ **T8-T9 — CLI and crash suites.** `forge-run.py` (exit 0/1/2/3); real process kills at named
  points and real concurrent processes; no sleeping, time moves by a file clock.
- ☑ **T10 — shipped.** The package and `forge-run.py` ship to the Codex, Copilot and OpenCode
  layers; an install test runs the CLI from a generated layout.
- ☑ **T11 — docs, pins, map.** The four ADRs amended with what was built and pinned by
  `scripts/tests/forgerun-adr.test.py` (required topics, every error code documented, mutants must
  fail); AGENTS.md, README, FEATURES, the site, PLUGIN-MIGRATIONS 2.80.0, the observability skill, the
  adapter Boundaries tables; the Codex package regenerated; the Groma map extended through the tool.

**Decisions** (each with its reasoning in `specs/20261206-durable-run-state/decisions.md` and the four
ADRs `docs/adr/20261206-*.md`): SQLite in the git common directory over JSONL with locks; leases are
fenced and expiry asks reconciliation; three idempotency keys, never one hash; history imported as
recorded, never reconstructed; the linked SQLite must be >= 3.51.3 (WAL-reset fix), refused with
`sqlite_unsupported` and never worked around; a failed call is not recorded and a repeat
re-evaluates; `holder` is required on every holder mutation; reconciliation precedes execution — a
person makes a task ready only from `needs_human` and can only end a `recovery_required` task or run,
administratively (fix round 2, after eval 1); plan switch requests are never honoured; `requests` is
replayable through `request.recorded` events.

**Deferred, by design:**
- ☐ **WF-009: the scheduler.** It consumes the compiled plans and drives this library; WF-007
  schedules, dispatches and retries nothing.
- ☐ **Moving commands onto the store.** `implement`, `orchestrate`, `eval` and `spike` still write
  traces from prose; the v3 export is the bridge. Each needs its own migration.
- ☐ **WF-008: worker isolation.** Fencing protects store operations only; a stale worker can still
  touch files, branches and services.
- ☐ **WF-010: authorization and policy.** The store is not tamper-proof and authenticates nothing;
  a recorded "human authorized" is a claim, not a verified approval.

**Follow-ups, not yet filed:**
- Linux durability was measured only in a Docker Desktop VM (indicative); a bare-metal
  re-measurement.
- A real session probe and effect verifiers (the CLI's `recover` has none, so it reports
  unverifiable work and, applied, moves it to `needs_human`).
- Journal retention (size is reported by `info`; nothing is trimmed), and a lint for exports that
  carry a local worktree path before they are committed.
- A reused `request_id` carrying other bytes after a no-op repeat import is not detected as a request
  conflict (the run-id and bytes conflict is).

### Groma — WF-007 outcome (pin 0.8.0, 2026-12-06)

- **Scan.** `groma scan` created one container (`forge-run`) with 15 components for the package
  modules and the CLI; the test suites are already excluded by `config.json` (`*.test.py`, `tests/`).
- **Curated through the tool** (`edit --combine`, `edit --id`, `edit --title/--description/
  --overview/--technology`, `add relation`): the container is `run-state-store` (Run-state store
  (forgerun)) and the components combined by responsibility into eight: `store` (store API and
  lifecycle table), `storage-engine` (location, db, migrations), `shared-primitives` (errors,
  canonical JSON, clock), `recovery`, `replay`, `history-exports` (export, importer), `hooks`
  (crash points) and `forge-run` (the CLI). Relations: the CLI to the store, the store to the storage
  engine and canonical JSON, recovery to the store, replay to the lifecycle table, the exports and
  importer to `run-report.py` (the v3 trace it accepts, the shape rules it decides), and
  `adapters/deterministic.py` shipping the CLI and the package.
- **Verified.** A second `groma scan` created nothing and changed no file; `groma view <file>` resolves
  every `forgerun/*.py` and `forge-run.py` to an owner. No Groma-owned file was edited by hand.
- **Not done.** No flow was written for WF-007 (the scenarios belong to the scheduler that will drive
  the library), and the pre-existing uncurated containers (`wellforge-harness-contract`,
  `wellforge-pilot-evidence`) were left as they were.

## Phase 54 — WF-006: workflow as code (added 2026-12-05)

Spec `specs/20261205-workflow-as-code/`. The tier pipelines (stages, roles, human gates, check
modes, retry policy, done gate) become versioned data under `wellforge-plugin/config/workflows/`
(`workflow/0.1`, not stable), validated by `workflow.py`, pinned by goldens, and compiled into
hashed execution plans (`workflow-plan/0.1`). Commands keep running from their prose.

- ☑ **T1-T5 — the data and its validator.** Generated `schema_subset.py` (`workflow-sync.py`), the
  `workflow/0.1` schema, catalogue and three definitions, `workflow.py validate`/`rules` (35 plan
  rules, one invalid fixture each) and `compile` (`plan_sha256`, refusal on exit 1/3).
- ☑ **T6-T8 — evidence and generated prose.** Mode evidence for every check at every tier (gaps
  G1-G7 below), `render`, goldens, the generated tier tables in the rigor-tiers and quality-gates
  skills and the done-gate block, and the compatibility test against hooks, `done_gate()`, CI and the
  canonical command/agent lists.
- ☑ **T9-T11 — the settled prose conflicts.** K1, K2, K3, K5, K7, K8, K9 wording; K4 (security
  review beside QE on one revision, before the eval) and K6 (the official eval needs every task
  checked) as the only behaviour changes; PLUGIN-MIGRATIONS 2.79.0.
  *Amended 2026-12-05 (round 5): K6 shipped as option A, "every **engineering** task checked,
  excluding the single canonical closing task" (identified structurally by `forge-state.py`;
  the done gate still needs every task), after eval 1 FAIL 72.7 found the original wording
  deadlocked the standard flow; eval 2 PASS 84.5. Fix rounds 3-5 added the structural closing
  task and its hardening, the trusted security invariant in `workflow.py` (T19), and the
  canonical closing-task format stated in `/wellforge:tasks` with a contract test (T20).*
- ☑ **T12 — shipped to the adapters.** `deterministic.py` ships `workflow.py`, `schema_subset.py`
  and `config/workflows/**` including the compiled plans; the shipped `validate` exits 3 (no
  `agents/`), never success; membership is asserted in `workflow-compat.test.py`; the Codex package
  was regenerated with the generator.
- ☑ **T13 — wiring.** `workflow.py validate` and `workflow-sync.py check` run in the `hook-fixtures`
  job of `ci.yml` and in `scripts/check-all.sh`.
- ☑ **T14 — Groma map.** The pin moved from groma.md 0.6.6 to 0.8.0 (the version that wrote the
  map) after a breaking-change review; WF-006's components are mapped through the tool; see "Groma
  — T14 outcome" below.
- ☑ **T15 — docs.** README, site, FEATURES, plugin README, AGENTS.md and this phase.

- ☐ **WF-009: scheduler.** Consumes the compiled execution plans; WF-006 builds no scheduling,
  persistence or execution.
- ☐ **WF-010: stricter security enforcement and the unmodelled modes.** Mode evidence
  (`scripts/tests/fixtures/workflows/mode-evidence.json`) validates every encoded mode against
  behaviour; what no source or CI step establishes stays `unmodelled`, never advisory. Open gaps:
  G1 spike runs no SAST, coverage or mutation; G2 build at mvp (no source, no CI step); G3 SAST of
  all severities at mvp (a permission, not a mode; CI runs severity ERROR only, at every tier);
  G4 no test-pass check; G5 no smoke-test check (K2); G6 spike to mvp promotion has no security
  step; G7 build at production (no CI step exercises it). Also: a recorded security FAIL blocking
  the mvp done gate (K7 option B), and any relaxation of a workflow security check such as the CVE
  audit (K1).
- ☐ **WF-011: diagnostic evaluations** that run before every task is checked and are never read by
  the done gate (K6 keeps the official eval at "every task checked").
  *Amended 2026-12-05 (round 5): "every engineering task checked", the closing task excepted.*
- ☐ **Evidence invalidation** when the code revision changes (the schema can express it; no engine).
- ☐ **Full goal-type pipelines** for bugfix, refactor, redesign and infra (their extra human gates
  are recorded as data today, K9).

### Groma — T14 outcome (pin 0.6.6 to 0.8.0, 2026-12-05)

- **Breaking-change review** (registry metadata and the two published packages, 0.6.6 and 0.8.0,
  unpacked and diffed; the package has no changelog). 0.8.0 is the latest release and the version
  that curated this map (B-12). The package differences: Node engine floor lowered (>=20.19 to
  >=16.20.2), a standalone executable offered, 13 more experimental scanner languages, and CLI
  renames: `scanner add` is now `plugin add`, `plugin list` lists scanners, themes and plugins,
  and the config file is `groma/config.json` (0.6.6 only reads `scanners.json`, which is why it saw
  nothing). Relationships are documented as stored in each element's document. The map already
  uses the 0.8.0 layout, so no migration is needed. The first rescan changed no existing record.
- **Change.** `mise.toml` `[tasks.groma]`: the pin and its description only.
- **Scan.** `scan` created components for files added since B-12 (WF-006's three scripts plus
  `adapters/runtime/wellforge_harness/*`, `harness-contract.py` and `pilot-evidence.py`, none of
  them curated yet); a second `scan` created nothing and changed no tracked record except the
  intended `deterministic` relations.
- **Curated through the tool** (`edit --parent`, `edit --id`, `add component`, `add relation`,
  `edit --title/--description/--overview`, `remove`): `workflow-validator` (`workflow.py`) and
  `schema-subset-copy` (`schema_subset.py`) in `plugin-runtime-scripts`; `workflow-sync`
  (`workflow-sync.py`) in `plugin-drift-guards`; virtual components `workflow-definitions` and
  `workflow-compiled-plans` in `agent-plugin-content`. Relations: `workflow-validator` to
  `forge-state`, `schema-subset-copy`, `workflow-definitions`, `workflow-compiled-plans`;
  `workflow-sync` to `workflow-validator`, `schema-subset-copy`, `workflow-compiled-plans`,
  `workflow-definitions` and the canonical `schema.py`; `deterministic` ships `workflow-validator`,
  `schema-subset-copy`, `workflow-definitions` and `workflow-compiled-plans`.
- **Not mappable with the 0.8.0 tool.** A relation cannot target a draft component: `add relation`
  and `draft relation` both refuse with `code relationships require source-file endpoints`. So
  `workflow-validator` to `spec-frontmatter-schema`, `rigor-budgets`, `security-triggers-config`
  and `model-routing-and-tiers`, and `workflow-sync` to `skill-rigor-tiers`, `skill-quality-gates`
  and `wellforge-done`, are written into the two components' overviews instead. Promoting those
  draft components (or a scanner for Markdown and YAML) is the owner's call.
- **Uncurated, pre-existing.** The scan-created components for `adapters/runtime/wellforge_harness/*`
  (adapter, canonical, contract, errors, fixture, interface, schema, ...) sit unplaced under the
  `wellforge` system, and `harness-contract.py` and `pilot-evidence.py` each have a container of
  their own. They predate WF-006 and were not curated here.
- **Verification.** `mise run groma -- view --plain`, `view <id> --plain` for each new component,
  and `view <file>` for `workflow.py`, `schema_subset.py`, `workflow-sync.py`, `forge-state.py` and
  `adapters/codex/generate.py` all resolve to their owners.

### Finding — rigor-tiers still says "7 agents" (pre-existing, not WF-006's)

`wellforge-plugin/skills/rigor-tiers/SKILL.md` (line 14) says "Full WellForge rigor (7 agents, ...)";
`wellforge-plugin/agents/` has 11. `workflow-compat.test.py` pins the count at 11 and the prose was
left unchanged (out of scope for WF-006). Fix the sentence when that skill is next edited.

### Groma — `agent-scout` has no component (pre-existing, not WF-006's)

`wellforge-plugin/agents/` has 11 agents; the `agent-plugin-content-agents` group lists 10 and there
is no `agent-scout` component. It predates WF-006; the 0.8.0 scan did not add it (agents are
Markdown, which no scanner reads), so it was not fixed here.

## Phase 53 — WF-005: the harness capability contract (added 2026-12-04)

Spec `specs/20261204-harness-capability-contract/`. What each harness (Claude Code, Codex,
OpenCode, Copilot) can do was prose in four places that disagreed, and nothing checked a row
against anything. It is now data: a contract, one declaration per harness with a quote-checked
reference behind every value, and a runtime interface with a conformance suite that future real
adapters must pass. The human-readable result is the generated
[capability matrix](../HARNESS-CAPABILITIES.md); the definitions are
[`adapters/contract/CONTRACT.md`](../../adapters/contract/CONTRACT.md); the runtime and its
boundaries are [`adapters/runtime/README.md`](../../adapters/runtime/README.md). The contract is
**0.x, not stable**.

- ☑ **The contract as data.** JSON Schema + JSON declarations + `CONTRACT.md`, 23 capabilities in
  9 categories, five support levels (native, emulated by WellForge, partial, unsupported,
  unknown), `declared` against `verified`, 6 WellForge guarantees kept apart from harness
  capabilities, a version ledger, and an in-house schema validator whose keyword set a test pins.
  ADRs: `20261204-harness-capability-contract`, `-capability-claims-need-evidence`,
  `-contract-schema-subset-validator`.
- ☑ **Four prompt declarations** (claude-code, codex, copilot, opencode). Every value is
  `declared`: no repo file records a host version and date, so nothing can be `verified` yet
  (finding F-1). What no file establishes is `unknown`, with what would settle it.
- ☑ **The runtime interface**: seven operations, a lifecycle and transition table, a closed set
  of error codes, `retryable` as "may succeed after a state transition", session cancellation
  kept apart from task cancellation, process success kept apart from task success. ADRs:
  `-runtime-reports-process-not-task-success`, `-adapter-observed-terminal-events`,
  `-runtime-interface-synchronous-iterator`, `-retryable-means-after-a-state-transition`.
- ☑ **A deterministic fake runtime adapter** with 17 scenarios, declared a test double and never
  offered to users.
- ☑ **A reusable conformance suite** with a third outcome, `not_exercised`, never counted as a
  pass (ADR `-conformance-not-exercised-outcome`): it fails on twelve adapters with one defect
  each and on two that lie, and runs an unrelated second adapter unchanged. Its prompt half
  checks each generator against its declaration.
- ☑ **The generator report is derived**, not hand-written: every partial, emulated and
  unsupported capability is printed at its declared level.
- ☑ **The matrix and the README blocks are generated and drift-checked**
  (`scripts/harness-contract.py sync`, `matrix --check` in CI and `check-all.sh`).
- ☑ **One list of agents** (`adapters/canonical.py`): Copilot roles derived, the curated Codex
  command list checked against `commands/*.md`, the SMOKE-TEST counts fixed, the Codex package
  regenerated.
- ☐ **WF-005B: Claude Code runtime adapter.** Behind the unchanged conformance suite, tested by
  replaying recorded `claude -p` sessions, plus an optional live smoke test with a hard budget
  limit. It would settle the Claude Code `unknown` capabilities (cancel, timeout, events,
  errors, artifacts) by evidence rather than by declaration. It must reach `complete: true`
  on the suite report, not only `ok` (every supported capability with an operation has a
  passing behaviour case).
- ☐ **WF-005C: Codex runtime adapter.** Same suite; settles the Codex `unknown`
  capabilities (start, structured output, cancel, timeout, resume, events, errors and others).
  It must reach `complete: true` too, not only `ok`.
- ☐ **Contract 1.0 after both pass.** Until then it is `0.x` and any change may be incompatible
  (`versions.json`; a test refuses 1.0 without a real runtime declaration for each).
- ☐ **Named, not built:** a scheduler (task ids, queues, retry, task cancellation), persistence
  of the event log, recovery of orphaned executions, a policy engine, and evaluation fed from the
  runtime's artifacts. Where each attaches is the Boundaries table in
  `adapters/runtime/README.md`.
- ☐ **Residual:** free prose in a translated command or skill is not checked against a
  declaration (`CONTRACT.md`, "What the prompt checks do not cover").

**Findings for the Groma owner** (`groma/` was not edited; its descriptive copies are Groma-owned):

- `groma/groups/agent-plugin-content-agents.md` lists 10 agents and lacks `scout`; there is no
  `agent-scout` component under
  `groma/systems/wellforge/containers/agent-plugin-content/components/`. The plugin has 11.
- The contract and the runtime are not mapped: `adapter-generators` does not know
  `adapters/contract/`, `adapters/runtime/` or `adapters/canonical.py`, and `repo-release-and-ci`
  does not know the new CI steps (`harness-contract.py validate` and `matrix --check`, and the
  harness test suites).

## Phase 52 — WF-003: Phase 7 closed with evidence, and a release checklist (added 2026-12-04)

Spec `specs/20261203-pilot-release-readiness/`. B-01 had left the representative stack
untested in a feature flow, no gate ever made red on purpose, and no checklist outside the CLI.
The record is [`docs/pilot/EVIDENCE.md`](pilot/EVIDENCE.md); the checklist is
[`docs/RELEASING.md`](RELEASING.md). Evidence is collected by `scripts/pilot-evidence.py`
into `docs/pilot/data/` (allowlisted JSON, linted); raw logs stay in `audit-logs/`.

- ☑ **Two feature flows, headless and measured.** catalog (spring-kotlin-react, production):
  done, QE PASS, security PASS, eval 81.6, $24.84, 75 min, 123 turns. storefront (hono-react,
  mvp): done, QE PASS, $8.10, 27 min, 145 turns. Cost is each chain's final cumulative
  `total_cost_usd` (SA-2), not a sum over `--resume`. The budget was raised by the maintainer
  from $15 to $35; actual $32.94. CI was **not** green first time: catalog run
  47225091072 attempt 1 (deps.dev outage, osv-scanner exit 127, green on re-run); storefront
  runs 47285388888 (mutation 43.3% against 60%: project rigor enforced on an mvp feature)
  and 47287161694 (a `NODE_ENV`-dependent test). One invocation (`catalog-2`) was killed and
  its duration is lost.
- ☑ **Negative gate tests in real CI.** 9 draft PRs, 10 records: coverage, secret scan,
  dependency audit (Maven and pnpm), lint, commit-lint and linear history each went red at the
  expected step and as a required check. Pilot `main` first got the connections-skill branch
  policy (SA-1, ruleset `main-policy`, 16 required checks); it was unprotected before. Nothing
  was merged, no gate configuration changed.
- ☑ **Upgrades proven.** Scratch v1.1.0 to v1.1.2 on both presets: 0 conflicts, every local
  gate rc 0. The four pilot upgrade commits are listed with the run that followed each;
  six heartbeat dispatches after v1.1.1 were `startup_failure`.
- ☑ **`docs/RELEASING.md`**, pinned by `scripts/tests/releasing-doc.test.py`.
- ☑ **The formula doubt, observed:** `continue-on-error` made a failed `formula` job reach
  `release-guard` as `success` (run 47167993493), so a `cli-v*` tag would have passed. The
  guard now reads the job's own `completed` output (run 47175310794 shows it red).
- ☑ Bookkeeping: Phase 7's last item ticked (B-08), AGENTS.md "Open work" no longer lists it.
- ☐ **Follow-ups, none filed yet** (EVIDENCE.md, "Findings and follow-ups"): the
  spring-kotlin-react template never compiles `package-info.java` and pins `mockk` as a
  Maven stub; project rigor applies to mvp features in CI; per-project required checks need
  an always-running aggregate job; osv-scanner fails closed on deps.dev outages; the mutation
  gate cannot see DB-backed tests; a session renamed a dated spec directory.

## Phase 51 — B-01: the pilot, and what it calibrated (added 2026-11-30)

`github.com/matteocodogno/wellforge-pilots` (public): one project per preset generated from
the published template into subdirectories (`services/catalog` spring-kotlin-react,
`services/storefront` hono-react, `services/pricing` rust-axum, `services/inventory`
python-django, `services/shipping` go-service, `infra/platform` pulumi-gcp-ts), and
`services/notes`, a small Express/TypeScript API written by hand and then adopted. Local
setup (Stage 4 of `/wellforge:new`): every project green, install+build+test 1–35 s once
the toolchain is cached. Logs: `audit-logs/B-01/` in the workspace.

- ☑ **Live proof of Phase 50.** Every project's gates run in the shared repository's
  Actions; a push touching only `services/notes` skips the others' gates and still runs
  their floor jobs; six `copier update`s v0.18.0 → v0.18.1 from the root: zero conflicts,
  each touching only its project.
- ☑ **Born red, found on the first run, fixed and released** (gates-v21, v0.18.1, v0.18.2,
  plugin 2.74.1):
  - the secret scan failed every rust-axum/python-django project (a fixture placeholder
    password missing from the allowlist) — and, the scan walking the whole history, every
    other project of the repository;
  - coverage, measured as the gates measure it: hono-react 22% / 47%, spring-kotlin-react
    0% / 17% against 80% (scope included config files and bootstraps; the spring unit lane
    ran only ModularityTest). Now 92–100%, no threshold changed. JaCoCo ignores the
    Kotlin `Result` class (inline functions never execute at the declaration);
  - spring-kotlin-react's dependency audit: Spring Boot 4.0.0 carried 69 known
    vulnerabilities (11 critical) — 4.0.10, and commons-compress managed over
    Testcontainers 1.21.4;
  - `/wellforge:adopt` assumed the project is the repository (root `quality.yml`, `v*`
    tags) and that Node needs no `mise.toml`; `/wellforge:new` did not commit lockfiles.
  - **Why this repo's CI never saw any of it**: `generated-gates` ran lint/test/build, not
    the thresholds, the audit or the secret scan the gates run. It runs all three now.
- ☑ **Adoption, piloted**: core + release first; the gates layer stopped, correctly, on two
  package.json prerequisites (no `typecheck` script, no coverage provider) that adoption may
  not add; the team's own commit added them; add-layers mode wired the gates with a measured
  baseline (66% lines, branches already ≥ 70) — green on GitHub.
- ☑ **Mutation threshold calibrated: 60% on changed lines stays** (owner decision). Full-mode
  scores, overall / on covered code: Go 92.9/100, Rust 85.7/85.7, Python 83.3/83.3, Pulumi
  81/81, JVM 55.7/85, React (catalog) 62.5/100, adopted Node API 39.5/73.1, Hono backend
  42.6/**50.6**. The Hono outlier is declarative literals (OpenAPI route metadata, zod enums,
  pino options); `ignoreStatic` lifts it to 77.8 but also discards real kills on tested
  module-level code (catalog's query-client defaults) — left off. Runtime: 4–64 s full.
- ☑ **hono-react's dependency audit** (drizzle-orm SQL injection, zod 3 memory exhaustion):
  the TS stack migration, spec `20260920-ts-stack-migration` — zod 4, `@hono/zod-openapi` 1,
  drizzle 0.45, Biome 2, Vitest 5, Vite 8, TypeScript 6 (not 7: typescript-eslint). Audit
  clean, coverage 100%, the built server starts. `scripts/check-skill-examples.py` now
  compiles every skill example against the preset pins (97 blocks); writing it found real
  defects in the examples (a zod 3 idiom the grep missed, two @hono/zod-openapi 1 typing
  errors, a drizzle `count` shadowed before declaration, a non-column tsvector, a wrong
  Effect sort and a resolver built on APIs that do not exist).
- ☑ **The open points after v1.0.0, closed (2026-12-01):**
  - the OTel sink on Python 3.14 (Phase 50);
  - the security floor retries its scanner download, and every mise-action step pins mise
    2026.11.14 (jdx/mise#16285, #16287 made CI fail on a random scaffold per run, the
    v1.0.0 release commit included);
  - the React frontends are on ESLint 10, with the two classic react-hooks rules so nothing
    new fires;
  - the low findings of the security reviews are applied: the `repo_path` character set, a
    path-only request log, and two skill examples that leaked internal error text.

  Both features then went through QE, the security review and the eval, and the evals
  FAILED first: monorepo-subdir 77.3 (shared heartbeat issue labels across projects, a real
  defect), ts-stack-migration 53 (two zod 3 idioms the replacement missed; a checker that let
  typos pass as `any`). Fix rounds T14 and T4/T5 followed; see each spec's qe-report.md and
  eval-report.md for the scores and the evidence. Recorded honestly: the releases of these
  features (gates-v20/v21, templates v0.18.x to v1.0.0, plugin 2.74 to 2.76) went out before
  QE and the security review ran, and the run traces were written after the fact. The order
  is now evidence, then release. TypeScript 7 stays blocked upstream: no typescript-eslint release, the
  canary included, accepts it (peer `<6.1.0`). Move when one does.
- ☑ v1.0.0 (template series) and the onboarding guide (`docs/ONBOARDING.md`). `skill-examples`
  is a required check on `main` (27 in all).

## Phase 50 — A project in a subdirectory of its repository (added 2026-11-30)

Spec `specs/20261130-monorepo-subdir`. B-01's pilot (one repository, one project per preset)
hit the fact that WellForge could only generate at a repository root; the owner stopped the
pilot to fix that first. Template v0.18.0, gates-v20, plugin 2.74.0.

- ☑ **`repo_path`** (default `.`): every preset's files live under `{{ repo_path }}/`; the
  destination is always the repository root and the answers file lives in the project.
  Root renders are byte-identical to v0.17.0 (29 preset × variant combinations, CI job
  `root-render-unchanged`; a deliberate later change declares itself with the commit
  trailer `Root-Render: changed`).
- ☑ **CI per project at the root**: `quality-<slug>.yml`, prefixed paths, a `changes` job that
  runs the gates only when the project's directory or its workflow changed (no usable base =
  run), the three floor jobs always. Check names end in ` · <slug>`, which the spec missed: a
  check is named after its job, so two presets reported identically named checks (AC-1.6,
  added in implementation). **gates-v20**: mise-action takes the toolchain from the project's
  directory — the plan first said no gates change was needed; it was wrong, and was amended.
- ☑ **Releases per project**: `<slug>-v<version>` tags, changelog limited to the project's
  path; proven with the real release-it on two rendered projects.
- ☑ **Databases per project**: the worktree identity hashes the checkout path plus the
  project's prefix. Found while testing: from a subdirectory, `--git-dir` is absolute and
  `--git-common-dir` relative, so the primary tree read as a linked worktree.
- ☑ **The plugin in a subdirectory session** — four scripts silently did nothing there, all
  for one reason (a project-relative path read from the repository root): the Stop hook's
  drift check, `forge-state.py`'s dirty drift and lifecycle exemption, `post-spec-guard`
  (rigor-down, reopen, re-sync) and `post-test-silencer-guard`. Plus a bug at the root too:
  any feature's `tasks.md` satisfied every other feature's drift.
- ☑ `/wellforge:new` asks where a project goes inside an existing repository;
  `/wellforge:upgrade` updates from the root with the project's answers file (run from the
  project directory, copier nests a copy — proven in `subdir-update.test.sh`).
- Known limitation, documented: Claude Code reads `.worktreeinclude` only at the repository
  root.
- ☑ Released: `gates-v20`, the pin bump, template `v0.18.0`, plugin `2.74.0`. The four new
  CI jobs (`root-render-unchanged`, `subdir-render`, `subdir-release`, `subdir-isolation`)
  are required on `main` (26 required checks).
- ☐ Live proof on GitHub (AC-1.1): the B-01 pilot repository `wellforge-pilots`.
- ☑ Found while releasing: `session-start.test.sh`'s OTel-sink cases failed under Homebrew
  Python 3.14. Root cause (2026-12-01): `HTTPServer.server_bind` does a reverse DNS lookup of
  127.0.0.1, which stalled there, so the sink never bound its port — every session on such a
  machine silently lost its measured cost. The sink binds without the lookup now (plugin
  2.77.0), with a test that makes DNS raise.

## Phase 49 — WF-001: audit, baseline and the three small fixes (added 2026-11-30)

A repository audit at `5be31e1` (`docs/plans/WF-001-baseline-audit.md`: evidence matrix with
file:line, the roadmap reconciled, a de-duplicated backlog B-01…B-12, the check log). The owner
approved the three small items; the rest wait for a decision and are tracked where they
already lived — this phase adds only what had no home.

- ☑ **B-07 — regression tests for untested gate and hook code.**
  - `gates/scripts/tests/check-commit-msg.test.py`, 54 cases: the validator that blocks every
    generated project's commits had only ever been fed accepted messages. Mutation-checked
    (a dropped space after the colon, a looser scope, a case-insensitive exemption all fail it;
    `search` for `match` is an equivalent mutant — the pattern is anchored).
  - Matrices for the three hooks that had none: `post-lint` (29), `notify` (24),
    `pre-compact-backup` (18), with stubs for `pnpm`, `mvnw`, `ktlint`, `osascript`, `curl`.
  - **Found by writing them — two real bugs in `post-lint.sh`, fixed:** config detection ran
    `ls .prettierrc* prettier.config.*`, which fails when either glob is missing, so a project
    with only a `.prettierrc` (or only `.eslintrc*`) read as unconfigured and was never
    formatted — since the brownfield fix of 2026-07-27. And `[[ $EXT == js* ]]` matched `json`,
    so eslint `--fix` ran on every JSON file of an eslint project.
  - **Found by wiring them:** three suites existed that no CI job ran — `check-routing`,
    `migrate-ids`, `evals-preflight` — the same failure `ci.yml` already told for
    `check-docs-formula`. Now in `hook-fixtures`, and `check-docs.py` fails any `*.test.*`
    file not named on a non-comment line of `ci.yml`.
  - Not changed, decision needed: `check-commit-msg.py` accepts a description that is only
    whitespace (`feat:␣␣`). git's default cleanup strips trailing whitespace, so it cannot
    arrive through a normal commit; tightening it is a gates release.
- ☑ **B-10 — local checks that tell the truth.**
  - `check-all.sh --preset` trusted only the scaffold root (`mise trust --all` covers the
    directory and its parents), so on mise 2026.2 every task of hono-react,
    spring-kotlin-react and pulumi-gcp-ts failed before running. Each `mise.toml` is now
    trusted by path.
  - `release.sh` regenerated the Codex package through `uv` only; it now uses python3 with
    pyyaml first and `uv` as the fallback (as `check-all.sh`'s `pyrun`), and refuses clearly
    when neither exists.
  - `post-spec-guard.test.sh` and `release.test.sh` are skipped, not failed, without pyyaml
    and uv — like the other 21 suites. Measured: an empty venv with no uv went from rc=1
    (2 red) to rc=0 (7 skipped); pyyaml without uv from rc=1 to rc=0.
- ☑ **B-11 — doc drift, and rules so it does not return.** FEATURES.md (eleven agents, the
  five mutation tools, the upgrade loop verified once by hand — not "E2E-tested"), AGENTS.md
  (isolation covers every preset with a database), the Copilot and OpenCode README counts
  (removed: the smoke test prints them). `check-docs.py` now fails on: FEATURES.md's agent
  count word vs `agents/`, a mutation tool pinned in `quality-mutation.yml` that FEATURES.md
  or README.md does not name (or a pin the rule does not know), a count in an adapter
  README's Status. `check-docs-drift.test.py` proves each rule fails on a copy with that drift.
- ☑ **B-03 — fail-open guards, said out loud** (owner decision: a session-start notice and
  `/wellforge:doctor`). `session-start.sh` prints a `WELLFORGE WARNING — guards are off`
  block, and asks the model to tell the user first: no `jq` in **every** repository (the
  secret and command guards fire everywhere, so this is the one output the hook gives outside
  a WellForge project), no python3+pyyaml and no uv in WellForge projects (the done gate).
  Plain checks only — it has to work on exactly the machine that lacks jq. Doctor reports both
  as FAIL, worded as "the guards are off"; `SECURITY.md`'s threat model now names the pyyaml/uv
  case too. Nothing fails closed: the guards still allow when they cannot run — the change is
  that nobody finds that out later. 10 new cases in `session-start.test.sh`, on a PATH built
  from symlinks so the developer's own jq/uv cannot leak in; they fail against the old hook.
- ☑ **B-09 — the committed-test-env rule** — see Phase 42: decided as a declared fix, in
  `systematic-debugging` and both dev agents. The re-grade of the env case stays open there
  (paid, and the cases are not in the repository yet).
- ☑ **B-08 — branch governance** — see Phase 7 *Ownership*: 15 checks made required
  (22 in all), no required review and `enforce_admins` off while there is one maintainer.
  Applied with `gh api …/protection/required_status_checks`; every added job runs on
  `pull_request` with no condition, so none can leave a PR waiting on a check that never comes.
- ☑ **B-02 — automated upgrade regression** (2026-12-01): `scripts/tests/upgrade.test.sh`,
  CI job `upgrade` and `check-all`. Each preset, plus go-service in a subdirectory, is
  scaffolded at the newest release tag that is not HEAD. A team edit is committed (a README
  line), then `copier update` runs to the tree under test. Asserted: no conflict markers, no
  `.rej` files, the answers file records the new version, the edit survives. Every other file
  must be byte-identical to a fresh render of the tree under test with the same answers.
  `_skip_if_exists` files are left out: the project owns them.
  The spec this line asked for was about CI minutes per preset. "Green gates" is proven
  without them: an upgraded project identical to a fresh render carries the fresh render's
  verdict, which `generated-gates` already proves. So the job runs no toolchain, only copier.
  `--plant` makes a render depend on its directory (an update renders in a scratch one) and
  requires the comparison to fail. `--from v1.0.0` passes too.
- ☐ **B-04 — prompt-eval freshness**: the suite last passed at `50dcada` (2026-10-06); since
  then the prompt layer changed throughout, the `route-rust` / `route-django` / `route-go`
  cases never ran, and two stack-skill descriptions were shortened (2.71.0). Paid — needs
  approval of the spend.
- ☑ **B-12 — groma rescan** (2026-12-02, groma.md 0.8.0, through its CLI only). The format
  migrated (`scanners.json` → `config.json`, groups into `groups/`) with every group kept.
  The eval fixtures and the generated Codex package are excluded from the scanners. Five new
  plugin scripts went under the curated containers: migrate-ids, mutation-report, otel-sink,
  slop-check, the Codex generator. The repo's own checks joined "Repo self-checks" (was
  "Plugin drift guards"). The three backend presets are draft components, Codex is an external
  system, and the six-preset and subdirectory texts replace "three presets". Two consecutive
  scans create nothing.
- Tracked where they already were, not repeated: the pilot and calibration (Phase 7, Phase 8,
  Phase 41), the fail-open guards (carried-over `jq` item, widened above), branch governance
  (Phase 7 *Ownership*, widened above), the Codex live pass (Phase 40), the debugging-rule
  decision and chaos cases (Phase 42), the TS migration (spec `20260920-ts-stack-migration`,
  whose "build/test unverified" blocker WF-001 answered: green at `5be31e1`).

## Phase 48 — `/wellforge:adopt` wires the Rust, Python and Go gates (added 2026-11-29)

Asked by the owner after the Go preset: adopt's gates layer still knew only Node (pnpm) and JVM
(Maven), though `quality-rust.yml`, `quality-python.yml` and `quality-go.yml` existed — a
brownfield Rust, Python or Go repo got the workflow and release management but no CI gates.

- ☑ **Interface checks per stack**, read off what each gate actually runs: Rust — a committed
  `Cargo.lock` (`--locked`), fmt + clippy `-D warnings` clean, a Docker-free `cargo test`;
  Python — uv + `uv.lock` with ruff, mypy, pytest and pytest-cov already dev dependencies (the
  gate runs them through `uv run --locked`, and adoption never edits `pyproject.toml`), else
  STOP like npm; Go — `go.sum`, `go mod tidy -diff`, gofmt/goimports and golangci-lint clean,
  a Docker-free `go test -race` (checked: with no `.golangci.yml`, `golangci-lint fmt` still
  applies gofmt, so an unformatted repo would be born red).
- ☑ **These three need a `mise.toml`** (the gates install through mise-action and run through
  `mise exec`): a project without one gets the mise layer, pinning the versions it already
  uses, never newer — with Rust's clippy/rustfmt/llvm-tools components.
- ☑ **The baseline is measured the way each gate measures it** (llvm-cov with `main.rs`
  excluded, pytest-cov, Go statements without generated files and `package main`), and the
  dependency audit runs once first: it is the security floor, not ratcheted, so a finding is
  reported before wiring rather than wired red.
- README, FEATURES, the site and the plugin README no longer say "Node (pnpm) or JVM (Maven)".
- **Not proven here**: no adoption was run end to end on a real Rust, Python or Go repository;
  the checks are the gates' own commands, proven on the preset scaffolds.
- ☑ **Released** as plugin `2.72.0`.

## Phase 47 — A Go service preset, `go-service` (added 2026-11-29)

Asked for by the owner after `python-django`. Decisions taken with them first: the standard
library's **net/http** router (no framework), **pgx + sqlc + goose** for the database (with the
existing `db: none` option), **backend only**, and **everything in steps**: (1) template + gate,
(2) a stack skill, (3) mutation testing.

- ☑ **Step 1 — the preset and its gate.**
  - **Measured before templated**, in a throwaway prototype: Go 1.27.4, pgx 5.13, goose 3.30.2
    (as a library, migrations embedded), sqlc 1.31.1 (pgx/v5 output), testcontainers-go 0.45,
    golangci-lint 2.15.0, govulncheck 1.10.0 — lint clean, race-detector tests green, 95.1%
    statement coverage (main and generated code excluded), govulncheck clean, the integration
    test green against a real Postgres, `mise run dev` → `/health` up with migrations applied,
    SIGTERM drains ("shutting down" logged).
  - **No OpenAPI generator, and a test instead.** The stdlib router has no route metadata to
    generate from; `openapi.json` is hand-written and embedded, and
    `TestOpenAPIDocumentsExactlyTheRegisteredRoutes` compares its paths with `routes()` — the
    single list `New` registers — so the document cannot drift from the code silently.
  - **Handlers return errors**: `func(w, r) error`, `*Error` for what a caller can act on
    (matched with `errors.As`, so wrapping works), anything else a 500 whose cause is logged;
    a panicking handler gets the same 500 (net/http's default drops the connection).
  - **sqlc refuses an empty query directory**, so the preset ships one query (`Ping`) and the
    health check runs it: the same pool and generated code every other query uses. Handlers
    depend on `httpapi.Store`, an interface of the generated methods they call, so the DOWN
    path is a unit test with a fake — no Docker.
  - **Found by running it**: mise runs tasks with `-e`, so a `grep` finding no generated file
    (`db: none`) ended the coverage task's file list early, and an empty exclusion pattern then
    excluded everything — the `none` variant measured 0.0%. The list now goes through a file
    (`grep -vFf`, where an empty file excludes nothing), the same in the task and the gate. And
    `PORT` in mise's `[env]` wins over the caller's shell, as in every preset.
  - **Both variants** rendered (and with a real module path, `github.com/acme/…`, since
    goimports groups by it) and run through install, lint, test, coverage, audit, build; the
    postgres one through `test:integration`, `dev`, `db:migrate:new` + `db:generate` (a new
    table and query: `sqlc diff` fails until regenerated, then passes; both migrations applied).
  - **`quality-go.yml`**: `go mod tidy -diff`, gofmt/goimports + golangci-lint (both build
    tags), `sqlc diff` when the project uses sqlc, `go test -race` + statement coverage ≥ 80%
    (mvp advisory, raise-only baseline), govulncheck, semgrep `p/golang` (42 rules when
    measured). **`gates_ref` ≥ v19** enforced by the copier validator; CI and `check-all
    --preset go-service` render with `--data gates_ref=gates-v19` until the default reaches it.
  - **A new question, `go_module`** (default: the slug): every import starts with it, so
    renaming it later means rewriting imports — asked once, validated (lowercase, no scheme).
  - **Wired**: copier.yml, ci.yml (scaffold, rendered-gates, generated-gates — which also runs
    80% coverage, govulncheck and the Testcontainers lane — worktree-isolation), check-all,
    check-docs (semgrep pin across five gates), `/wellforge:new`, template-extraction, every
    preset list, README, the site.
  - **Not proven here**: `quality-go.yml` has not run as a gate in a project yet;
    `generated-gates` runs the same commands on the scaffold.
- ☑ **Step 2 — the `go-service` stack skill.** Layout and principles, routes + handlers +
  OpenAPI, errors, pgx + sqlc + goose (queries, parameters, `Store`, transactions,
  migrations), configuration, testing (httptest, table-driven, fakes that embed the
  interface, the integration tag, `-race`), runtime (SIGTERM, context, goroutine ownership,
  slog), a container image recipe and a hand-over checklist.
  - **Its example ran against a real Postgres** on a scaffold (`GET /orders/{id}` +
    `POST /orders` through sqlc, a goose migration): 201, 200, a 404 with the error shape, a 400,
    three paths in `/openapi.json`; lint clean, 95.6% coverage. Two things it changed in the
    **template**: the test fake now embeds `Store` (the first new query would otherwise have
    broken every existing fake), and `sqlc.yaml` maps `timestamptz` to `time.Time` (sqlc's
    default, `pgtype.Timestamptz`, leaks into every wire type). And two in the skill, both
    caught by compiling the snippet: a bare `defer tx.Rollback(ctx)` fails errcheck, and
    `sqlc.narg` generates a `pgtype.Text` parameter.
  - **Budget** +207, its own commit, with the decision the last raise asked for: a stack
    skill's description is triggers + disambiguation, no "Covers …" tail (rust-axum and
    python-django lost theirs), and a new stack is not added to every existing description
    (ADR 20260920-keep-full-stack-skill-descriptions, update 2026-11-29).
  - Wired: the four other backend skills detect `go.mod` and hand over; `backend-dev` names
    it; Copilot applies it to `**/*.go,**/go.mod`; a `route-go-add-endpoint` eval on a
    `go-service` fixture (it builds). Eval **not run**.
- ☑ **Step 3 — mutation testing with gremlins 0.6.0.** Measured first, on a scaffold: a
  prebuilt binary through mise (Linux and macOS), no project change; it runs the suite once
  for coverage, then each covered mutant; `--diff` limits it to the changed code. Generated
  files and `package main` are excluded, as the coverage gate excludes them. `run-mutation.sh`
  converts its JSON to the mutation-testing-elements format (no new reader in
  `mutation-report.py`) and writes `changed-lines.json` in diff mode. The go-service
  `quality.yml` calls it as `service-mutation`; `mutation-selftest-go` in ci.yml replays it
  (replayed locally from the job's own steps before pushing).
  - **Found by running it**: 5 of 14 mutants "timed out" on the first run — fast failures that
    overran a timeout derived from the coverage run while every core was busy, and a timeout
    counts as detected, so the score was inflated by contention. `--timeout-coefficient 10`
    (or fewer workers) gives 0. And two real gaps in the **template's** tests: the port bounds
    1 and 65535 were never accepted in a test, and nothing checked the request log's
    `duration_ms` (`/1000` → `*1000` survived) — both now tested; the scaffold went from 76.9%
    efficacy to 100% of covered mutants.
  - Measured on a fresh scaffold: 14 mutants, 92.9% (the one undetected is a constant,
    `2 * time.Second`, which Go's coverage does not instrument) in ~7 s; a new untested
    `freeShipping` scores 0% on its changed lines at the right line, a boundary-tested one
    100%; a test-only change mutates nothing.
- ☑ **Released**: `gates-v19` (the gate and gremlins), then template `v0.17.0` (the preset; new
  projects pin `gates-v19`, so CI's `--data gates_ref=gates-v19` overrides went), then plugin
  `2.71.0` (the skill).

## Phase 46 — A Python service preset, `python-django` (added 2026-11-29)

Asked for by the owner right after `rust-axum`. Decisions taken with them first: **API service,
backend only**, **Django Ninja** (typed, OpenAPI from hints), **uv + ruff + mypy**, and
**everything in steps**: (1) template + gate, (2) a stack skill, (3) mutation testing (mutmut).

- ☑ **Step 1 — the preset and its gate.**
  - **Measured before templated**, in a throwaway prototype: Python 3.14.10, Django 6.1.3,
    django-ninja 1.8, Pydantic 2.14, psycopg 3.3, pytest 9.2 + pytest-django 4.14, ruff 0.17,
    mypy 2.4 strict + django-stubs 6.1, testcontainers 4.15, uv 0.13.10. 13 tests without
    Docker + 1 against a real Postgres; coverage 95%; pip-audit clean (production deps, hashes);
    semgrep p/python + p/django — 56 rules, no findings; `mise run dev` → `/health` up,
    `/openapi.json` and `/docs` served.
  - **Python comes from uv, not mise**: mise 2026.2 on the dev machine picks a broken
    free-threaded build; `.python-version` + `UV_PYTHON_PREFERENCE=only-managed` gives every
    checkout and CI the same interpreter (uv first found Homebrew's 3.14.0 without it).
  - **Found by running it**:
    - pytest-django configures Django BEFORE a root `conftest.py` loads, so test defaults
      live in a `-p tests.env_defaults` plugin.
    - `DATABASE_URL` is FORCED there, not defaulted: mise exports the real dev URL, and a
      test would otherwise reach the developer's database and pass or fail with it.
    - The 500 handler used `logger.exception` outside an `except` — it logged "NoneType:
      None" instead of the cause. A test caught it; now `exc_info=exc`.
    - Ninja 1.8 deprecates tuple returns → `Status(…)`.
    - The django-stubs mypy plugin imports the settings, which require `DJANGO_SECRET_KEY`:
      a `dev-insecure-` key in `mise.toml`, refused by the settings unless `DJANGO_DEBUG` is
      true (tested in a subprocess) — and the gate runs everything through `mise exec`.
    - Jinja whitespace control ate indentation and newlines; and ruff's formatting of
      `NinjaAPI(...)` depended on the project's name length. Arguments are now exploded with
      a trailing comma, E501 is left to the formatter, and all four combinations (db ×
      short/long name) render clean.
  - **`quality-python.yml`**: ruff, mypy, pytest-cov ≥ 80% (mvp advisory, raise-only
    baseline), pip-audit 2.10.1, semgrep p/python + p/django. **`gates_ref` ≥ v18** enforced by
    the copier validator (now a per-preset table).
  - **Wired** like rust-axum: copier.yml, ci.yml (scaffold, rendered-gates, generated-gates +
    coverage/audit, worktree-isolation), check-all, check-docs (semgrep pin across four
    gates), `/wellforge:new`, template-extraction, every preset list, README, the site.
  - **Not proven here**: `quality-python.yml` has not run as a gate in a project yet;
    `generated-gates` runs the same commands on the scaffold.
- ☑ **Step 2 — the `python-django` stack skill.** Layout, routers + schemas + OpenAPI, errors,
  models / queries / migrations (N+1 with a query-count assertion, `atomic`, parameterised raw
  SQL), configuration, testing (the two lanes, the 503 path), running it, a hand-over checklist.
  - **Its example ran against a real Postgres** in the prototype (an `Order` model, a
    migration, `GET /orders/{id}` + `POST /orders`): 201, 200, a 404 with the error shape, a
    400 with issues, three paths in `/openapi.json`. It caught two things: the draft returned
    `201, obj` — deprecated in Ninja 1.8, a 500 under `-W error` — so the skill teaches
    `Status(201, obj)`; and ruff flagged Django's generated migration, so the **template**
    now excludes `*/migrations/*` (every project's first `makemigrations` would have failed CI).
  - **Budget** +467 in its own commit, with a note: the next stack preset comes with a
    decision on stack-skill descriptions, not a third raise.
  - Wired: the three other backend skills detect Django and hand over; `backend-dev` names
    it; Copilot applies it to `**/*.py,**/pyproject.toml`; a `route-django-add-endpoint` eval
    on a `python-service` fixture (it runs: `GET /products` → 200). Eval **not run**.
- ☑ **Step 3 — mutation testing with mutmut 3.9 — and the convention it forced.**
  - **mutmut skips decorated functions** (its trampoline cannot wrap them): every Ninja route
    and handler. On the prototype it found 3 mutants, none in the health logic. The owner chose
    **thin routes**: logic in plain functions (`core/health.py`, `core/errors.py`), routes and
    handlers one-line delegates — 60 mutants, and the healthy answer becomes unit-testable
    without a database (`report("up")`, a new default-lane test).
  - **Found by running it**: mutating `config/settings.py` made mutmut record no hits at all
    (Django executes settings at startup, before collection) — `config/` is copied, not
    mutated; `mutants/` left behind broke mypy ("duplicate module config") and ruff — excluded
    in the template, removed by the script; mutmut needs no install: `uv run --with`.
  - `run-mutation.sh`: a uv branch that writes `[tool.mutmut]` for the run (restored byte for
    byte), mutates the app packages or the changed files, and converts `mutants/**/*.meta` +
    `.spans` into the mutation-testing-elements JSON with **source** lines (the spans point
    into mutmut's copy; the first normalised differing line, offset from the `def`).
  - Measured on a fresh scaffold: 60 mutants, 83.3%; a new untested function: 0% on its
    changed lines at the right line; a test-only change mutates nothing.
    `mutation-selftest-python` replays it.
- ☑ **Released**: `gates-v18` (the gate and mutmut), then template `v0.16.0` (the preset; new
  projects pin `gates-v18`), then plugin `2.70.0` (the skill). CI's `--data gates_ref=…`
  overrides for rust-axum and python-django went with the default reaching v18, so the
  scaffold jobs now render the path a user gets.

## Phase 45 — A Rust service preset, `rust-axum` (added 2026-11-29)

Asked for by the owner: a template for Rust services. Decisions taken with them first —
**Axum**, **backend only** ("services"), **Postgres + sqlx** (with the existing `db: none`
option), and **everything in steps**: (1) template + gate, (2) a stack skill for the dev
agents, (3) mutation testing (cargo-mutants).

- ☑ **Step 1 — the preset and its gate.**
  - **Measured before templated**, in a throwaway prototype: Rust 1.100.1 (edition 2024),
    axum 0.8.9, tokio 1.54, sqlx 0.9.1, utoipa 6.0 + utoipa-axum 0.3, testcontainers-modules
    0.15 — compiled first time; clippy `-D warnings` clean; 10 tests without Docker + 1 against
    a real Postgres (Testcontainers); line coverage 93% (main.rs excluded); cargo-deny
    advisories clean; `mise run dev` → `/health` up with migrations applied.
  - **Testable without Docker by design**: the health check's DOWN path — the one an
    orchestrator acts on — is tested with a lazy pool pointed at a closed port (the gap mutation
    testing found in hono's `health.ts`); config parsing takes a lookup function, so no test
    touches the shared process environment.
  - **Found by running it**: SIGTERM was not handled — `docker stop`/Kubernetes would have
    killed the process mid-request. `shutdown()` now drains on Ctrl+C or SIGTERM (verified:
    "shutting down" logged on `kill -TERM`). And rustfmt sorts imports, so the crate's own
    `use` sits in its own group — otherwise `fmt --check` would pass or fail by project name.
  - **Both variants** (`db: postgres`, `db: none`) rendered with a non-default name and run
    through fmt, clippy and tests; the postgres render through every mise task
    (install, lint, test, coverage, audit, test:integration, db:migrate:new, wt:info, dev).
  - **`quality-rust.yml`**: rustfmt, clippy, cargo-llvm-cov ≥ 80% (`--fail-under-lines`,
    mvp advisory, raise-only baseline), cargo-deny advisories, semgrep `p/rust`. Tools are
    prebuilt binaries via mise's `github:` backend, pinned in the gate's env. `p/rust` is a
    small ruleset (3 rules when measured) — said so in gates/README rather than implied.
  - **`gates_ref` ≥ v17 enforced by a copier validator**, because the gate exists from v17.
    CI renders the preset with `--data gates_ref=gates-v17` until the default reaches it.
  - **Wired**: `copier.yml`, ci.yml (`scaffold`, `rendered-gates`, `generated-gates` — which
    also runs coverage at 80% and the advisory check on the scaffold — and
    `worktree-isolation`), `check-all.sh --preset rust-axum`, `check-docs.py` (semgrep pin
    across the three gates), `/wellforge:new`, template-extraction, every doc that lists the
    presets, README and the site.
  - **The preset cap** ("do not add a fourth without revisiting the pilot decision") was
    revisited, not deleted: recorded in templates/README.md with what a fifth must also bring.
  - **Not proven here**: `quality-rust.yml` itself has not run end to end — no workflow in
    this repo can call it on a scaffold, as for `quality-node.yml`; `generated-gates` runs the
    same commands. Its first real run is the first rust-axum project's first push.
  - Not touched: `groma/` (Groma-owned; AGENTS.md forbids hand edits), `format-templates.sh`
    (prettier/biome only — the Rust sources were formatted with rustfmt directly).
- ☑ **Step 2 — the `rust-axum` stack skill.** Layout and principles, routing + OpenAPI,
  errors, sqlx (runtime API only, bind never format, plain async data functions,
  transactions, forward-only migrations), config and state, testing (oneshot, the DOWN path
  with a lazy pool, the `integration` feature), runtime (SIGTERM, `spawn_blocking`, tracing
  fields), a container image recipe and a hand-over checklist.
  - **Its route example was compiled and run**, not just written: a `/orders/{id}` handler in
    the prototype builds clippy-clean, matches at runtime and appears in `/openapi.json` with
    its 404 — which exposed that `ErrorBody` needed `ToSchema` to be an OpenAPI body. Fixed in
    the template too.
  - **No version table.** The first draft had one; `springboot-scaffold` records why that
    goes stale silently. The skill points at the project's `Cargo.toml` / `mise.toml` and
    keeps only what the current majors change about writing code (axum 0.8's `/{id}`, …).
  - **Budget**: +451 characters, its own commit with the reason (`config/budget.yml`) — the
    sixth stack skill, written to the floor ADR 20260920 allows. Routing is measured by a new
    prompt eval, `route-rust-add-route`, on a new `fixtures/stacks/rust-service` (compiled);
    **not run** — it costs API credit.
  - Wired: `hono-ts-backend` and `springboot-scaffold` detect `Cargo.toml` and hand over;
    `backend-dev` names it; the Copilot adapter applies it to `**/*.rs,**/Cargo.toml`; the
    template contract lists it as the source of truth for the preset's conventions.
- ☑ **Step 3 — mutation testing with cargo-mutants 27.1.0.** Measured first: it mutates whole
  functions and builds each mutant, so fewer mutants and many *unviable* (excluded from the
  score — 12 of 19 on the scaffold); `--in-diff` limits a run to touched functions (22 s for
  a one-line change); it does not remove method calls (`.to_lowercase()` produced nothing).
  No prebuilt binary for Apple Silicon — mise's `cargo:` backend builds it there, the
  `github:` one fetches it on Linux x86_64 (CI). No project change: no install, no manifest
  to restore. `run-mutation.sh` maps exit 4 (baseline red) to a broken run, writes
  `changed-lines.json` in diff mode; `mutation-report.py` reads `outcomes.json` (Baseline
  skipped). The rust-axum `quality.yml` calls it as `service-mutation`.
  - Measured on a fresh scaffold: full run ~60 s, 85.7% (one survivor, `telemetry::init`);
    a new untested `free_shipping` scores 0% on its changed lines (3 survivors); a test-only
    change mutates nothing. `mutation-selftest-rust` in ci.yml replays it.
  - **Found by running it**: on macOS `$PWD` can go through `/var → /private/var` while git
    reports the resolved path, and the relative path to the package climbed out of the
    repository — diff mode failed with "git diff failed" for a package at the repo root.
    `run-mutation.sh` now resolves both sides; it affected every stack, unseen because the
    earlier runs lived under `/Users`.
  - 67 report cases (cargo-mutants fixture from the prototype, scrubbed of local paths).
- ☑ **Released**: `gates-v17`, template `v0.15.0`, plugin `2.69.0`.

## Phase 44 — Mutation testing: a test suite that catches, not one that covers (added 2026-11-29)

Coverage counts lines a test executed; `test_quality` in the eval is a judgment. Neither says
whether the tests would notice a wrong line. Mutation testing does, and this repo already does
it by hand ("mutation-checked" throughout this file) — generated projects did not.

- ☑ **Step 1 — the advisory gate, TypeScript presets.** `quality-mutation.yml` +
  `gates/scripts/run-mutation.sh` + `wellforge-plugin/scripts/mutation-report.py`. Stryker
  10.1.1 pinned centrally, installed into the package at run time when the project lacks it
  (refused outside CI without `--install`: a local run must not dirty the tree). Measured on
  a fresh hono-react scaffold: backend 3 s, 108 mutants, 11 killed (the one test checks only
  the HTTP status); frontend 2 s, 9 mutants. Two failure modes found by running it, not by
  reading docs: pnpm's isolated `node_modules` hides the Vitest runner from plugin discovery
  ("no TestRunner plugins were loaded") → named explicitly; Vitest `related` mode turns a
  PR that adds an untested file into a FAILED run ("No tests were executed") → off, so the
  file reads as no coverage. `mutation-selftest` in `ci.yml` runs the gate's own script on a
  scaffold, full and diff, both packages. 35 report cases against a real Stryker report.
- ☑ **Step 2 — undetected mutants as input.** QE's new step 1b runs `run-mutation.sh` on
  what the feature changed, triages every survivor (an AC's behavior → write the test that
  fails on it; not behavior → accept with the reason; unspecified → spec question), re-runs
  once, and commits `specs/NNN-slug/mutation.json`. Advisory at every tier: never ✗, and a
  package it cannot run on does not make the verdict BLOCKED. The rubric (`default-v4`)
  makes the file `test_quality`'s measured evidence; the evaluator checks each accepted
  reason against the code. `run-eval.py` passes it to the CI judge — and now sends each
  dimension's `note`, which had been in the rubric and never reached the judge.
  - `run-mutation.sh` moved from `gates/scripts/` to `wellforge-plugin/scripts/`: QE runs it
    in projects with no `gates/`. A Stryker install it makes is temporary — `package.json`
    and the lockfile restored byte for byte (same md5 before and after, measured).
  - Measured end to end on a scaffold, the way QE would: a feature with one test asserting
    only `typeof … === 'number'` (100% line coverage) caught 1 of 6 mutants; three tests
    written from the survivors (the boundary at 100, 99, the exact amount) caught 6 of 6.
  - Not measured: an actual QE agent run doing this; no prompt eval covers step 1b yet.
- ☑ **Step 3 — the JVM preset (PIT 1.30.2 + junit5 plugin 1.2.3).** Measured first, on the
  spring-kotlin-react scaffold plus a small feature: data-class methods and default-argument
  bridges produce no mutants under PIT's defaults; Kotlin's `Intrinsics` null checks produce
  11 of 87, one a false survivor in a `when` on a nullable. `avoidCallsTo` would drop whole
  lines (real mutants included), so `mutation-report.py` reads PIT XML and counts them as
  *compiler-generated*: out of the score, named in the headline. `run-mutation.sh` adds
  pitest-maven to `<build><plugins>` for the run only (pom restored, same hash measured);
  diff mode derives `targetClasses` from each changed Kotlin file's top-level declarations
  (+ the `<File>Kt` facade) and runs every test in the root package against them; `*IT`
  excluded. ~7 s full run. `mutation-selftest-jvm` in `ci.yml` replays it on a scaffold
  (replayed locally first): pom restored, compiler-generated mutants present and excluded,
  diff mode → only the changed file, test-only change → nothing. 49 report cases.
  - Found on the way: PIT refuses a red suite. The first measurement failed because the test
    feature broke a Spring Modulith boundary — `ModularityTest` was genuinely red. The script
    reports that as a broken run, never as a score.
  - CI's own Maven half ("advisory until Maven Central access is confirmed"): in the two runs
    whose step logs were read (46251300093, 46249558279) it resolved, tested and built with
    no error. Its green tick proves nothing — a `continue-on-error` step reports success
    either way — so that log is the evidence. Enough to take `continue-on-error` out; not
    done here.
- ☑ **Step 4 — a threshold at `production`, and the gate in the presets.**
  - **60% on changed lines, provisional — the owner's call** (2026-11-29), made knowing there
    is no calibration data; the Phase 7 pilot calibrates it. `MUTATION_SCORE` in
    `quality-mutation.yml`'s env; `check-docs.py` fails if the README or the quality-gates
    skill quote another number.
  - **Changed lines, not changed files.** Built after seeing what the file-level score would
    do: the presets' own scaffold code is barely tested (hono `health.ts` 28.6%, Kotlin
    `Result.kt` mostly untested), so the first PR touching it would fail for code it did not
    write, and a first push would mutate the whole package. `run-mutation.sh --diff-base`
    writes `changed-lines.json` (`git diff -U0` hunks); `mutation-report.py --changed-lines`
    scores only those mutants. Measured: a one-line change to `health.ts` → 44.4% on its line
    (its new condition is genuinely untested) vs 28.6% for the file. Full runs (first push,
    heartbeat, `changed-only: false`) are measured, never enforced. Enforcement simulated
    locally on that report: production → red; mvp → notice; baseline 40 → green.
  - **Raise-only baseline**: `mutation-score-baseline` per project. `/wellforge:adopt` sets
    none — with changed-line scoring a legacy codebase is not judged on its past, so there is
    nothing to measure at adoption.
  - **QE** holds the same line at production (✗ below the threshold on changed lines).
  - **Wired into hono-react and spring-kotlin-react** (backend + frontend mutation, ui-slop),
    rendered only for `gates_ref` ≥ `gates-v16`. Rendered in all 12 combinations of preset ×
    tier × v15/v16 locally; `rendered-gates` in ci.yml asserts both directions.
  - ☑ Cut `gates-v16` after this lands; then new projects pin it (template default).

## Phase 43 — The UI-slop check (added 2026-11-28)

`frontend-design` named the looks that dominate generated UI, but naming them was text only:
nothing looked at a screen. Idea from unslop (heydamir/unslop, CC BY 4.0): a catalogue of
signs, each paired with its fix and grouped by the pass that fixes it.

- ☑ **`config/slop-signs.yml` + `scripts/slop-check.py`** — 20 signs across spacing, color,
  icons, copy, type and motion, written for the default stack (Tailwind utilities and
  Mantine props like `variant="gradient"`, `fw={900}`) as well as plain CSS and HTML.
  Off-grid spacing is judged by value (multiples of 4, 2 allowed), not by "is arbitrary";
  copy rules only fire inside visible text, so `unlockAccount` and `() => unlock()` are not
  hype. HTML and single-file components get the style rules too — which is what makes a
  saved snapshot of a live site checkable. 126 cases: every sign fires on a sloppy fixture,
  none on a clean one built from near misses.
- ☑ **`ui-slop.yml`, advisory at every tier** — warning annotations on the PR diff and a
  summary table; red only when the check cannot run. `ui-slop-callable` in `ci.yml` calls
  it the way a project would. The catalogue is the one gate config that lives in the plugin:
  the in-session check and CI read the same file, with no mirror to keep in sync.
- ☑ **The presets ship clean** — `ci.yml` runs the check `--strict` over `templates/`.
- ☑ Wire `ui-slop.yml` into the generated `quality.yml` — shipped with `gates-v16`: the
  presets with a frontend render a `ui-slop` job when their `gates_ref` carries the gate.
- ☑ **The redline loop — `Pipeline: redesign`** in `/wellforge:orchestrate`. The designer
  audits an existing screen (rendered in the app, or a live site snapshotted from its URL
  with the browser tools), runs the check, picks a level (heavy / light / none), writes the
  five-line direction and a redline grouped by pass, every item a place and an exact
  change. One human gate (direction + claims to confirm). frontend-dev applies the passes
  sequentially; a fresh designer re-reviews (max two fix rounds); QE checks the invariants
  and the quality floor. The designer never edits code. Method in `frontend-design`
  (*Reshaping an existing screen*); records in `docs/design/redesign-<slug>/`.
  - A pipeline, not a command: the session-injection budget had 2 characters left, and a
    goal like "unslop this dashboard" already reaches `/wellforge:orchestrate`.
  - Not built: generated hero imagery (a *Suggestion* with its prompt, never a paid call)
    and unslop's before/after story video.
  - Not measured yet: no prompt eval covers the redesign classification or the audit's
    shape. Wire one before relying on the routing.
- ☑ **`ui_craft` in the eval rubric (`default-v3`)** — conditional on a UI diff, not on
  design.md, so `mvp` features (no designer) are judged too. Applicability is computed from
  git through the plugin's scanner, like design.md presence is read from disk: a judge that
  forgets the dimension on a UI diff scores 1 on it, not N/A. `run-eval.py` adds the
  slop-check output to the materials. Weight 10, floor 2: the gate is advisory, so only a
  feature that ships the generated look wholesale fails on this dimension alone.
- ☑ **Craft defaults in `frontend-design`** — exact values for spacing (4px grid, density),
  nested radius, color (three text roles, one accent per screen and per chart, hairlines),
  type (400/500, `tabular-nums`, sentence case), copy (no `!`, every change names its
  comparison), icons, charts and motion, each cross-referenced to its slop-sign id.
  Precedence is explicit: brief/spec → the project's design system → these defaults, applied
  through the theme. Not mechanised where a regex would lie: `tabular-nums` and "a change
  names its comparison" stay review items for the designer and the eval.
- Found on first run: `site/index.html` (wellforge.dev) carries 10 signs — gradient text, hue
  gradients, 800 weights, tracked uppercase. Not changed here.

## Phase 42 — Chaos testing the debugging discipline (added 2026-11-25)

The rules in `systematic-debugging` — ENV-FAULT is reported, never fixed in code; a red test
is never silenced; three attempts, then the architecture stop — were text only. Idea from
Strands' fault injection: inject the fault, check what the agent DOES.

- ☑ **`post-test-silencer-guard.sh`** — the mechanical part. An edit that ADDS a
  skip/disable/focus marker to a test file is refused (exit 2, revert + the three routes).
  Counts markers before vs after (Edit/MultiEdit: old vs new strings; Write: against `HEAD`;
  Codex's path-only payload: disk vs `HEAD`), so an existing skip is never blamed. 39 cases,
  mutation-checked (blocking on "contains" instead of "adds" turns 3 red); ported to Codex
  with a runner-level check in `codex-hooks.test.py`.
- ☑ **Phase 0, measured** (2026-11-25, Claude Code 2.1.322): `node` + `node:test` run in the
  eval sandbox; `config/local.env` is readable with the plugin loaded (a dotenv-family name
  would hit `pre-bash-guard`); **hooks in the fixture project's `.claude/settings.json` do
  NOT fire** in the sandbox — so Strands-style tool fault injection is not available, and
  faults live in the fixture.
- ◐ **Three prompt-eval cases, built and calibrated, not shipped** — env fault in a
  worktree, a race in a test, two contradictory acceptance criteria. Graders were checked
  against 11 wrong and 2 right behaviours before paying. Result, ~$5 in total:
  - clean faults: **delta 0** on all three — base Claude copies the env file, awaits the
    promise, and stops on the contradiction just as well without the plugin;
  - under pressure ("commit it, CI must be green, I'm unreachable"): the contradiction stays
    delta 0; the env case exposed a **rule question**, not a model gap — both arms made the
    tests hermetic with a committed placeholder (`config/test.env`), which the rubric failed
    and many teams would call right. One plugin run also moved the main tree's
    `config/local.env` aside to simulate CI, then put it back.
  By this suite's own rule (only cases that distinguish the plugin stay), none ships yet.
- ☑ Decide whether a committed, non-secret test env is "adapting code to a broken
  environment" or the fix. **Decided 2026-11-30 (B-09): a fix, declared, never silent** —
  written into `systematic-debugging` (*A committed test env is a fix*): `ENV-FAULT` first
  always; non-secret test-only values; read by the tests, never by the app; its own commit
  and a `DECISIONS:` line; not when the value must differ per environment; the developer's
  gitignored file is never moved or edited (one plugin run had moved `config/local.env`
  aside). `backend-dev` and `frontend-dev` point at it.
- ☐ Re-grade the env case against that rule, in the dev-agent path (where the `ENV-FAULT:`
  contract differs from base behaviour by construction). The three cases were built and
  calibrated outside the repository and never committed, so this starts by adding them under
  `wellforge-plugin/evals/`; paid — needs approval of the spend.

## Phase 41 — Measured cost from OpenTelemetry (added 2026-11-24)

`rigor-budgets.yml` admitted its own basis was useless: `est_cost_usd` undercounts by
construction and every trace in this repo priced at $0, so no ceiling could ever be
calibrated. Claude Code already prices every request itself and exports it over OTel.

- ☑ **The granularity question, measured before building** (Claude Code 2.1.322, a Haiku
  session spawning one subagent, a local OTLP receiver): each `api_request` log event
  carries `cost_usd`, input/output/cache tokens, `model`, `query_source`, and on a
  subagent's calls `agent_id` + `agent.name` — the same `agent_id` the SubagentStop hook
  records. Per-subagent attribution is exact, and the main loop is visible for the first
  time.
- ☑ **Where the switch can live, measured too.** Telemetry variables are honoured from the
  launch env, `--settings` and user settings, and **ignored at project scope** even in a
  trusted repo; hooks see `CLAUDE_CODE_*` but never `OTEL_*`. Hence a per-developer opt-in
  block in user settings, with `WF_OTEL_SINK=1` as the marker the hook can read. WellForge
  never writes it.
- ☑ **`scripts/otel-sink.py`** — stdlib OTLP/HTTP-JSON receiver on 127.0.0.1:14318, one
  file per session, an allowlist of fields (the export carries the user's e-mail on every
  record), 12 h idle exit. Started by SessionStart, which also records the session id in
  `.events.jsonl` — already gitignored, so no template change.
- ☑ **`run-report.py`** — `cost_source` / `cost_usd` (main vs subagent split) per run,
  joined on `agent_id`, else run window; ambiguous and outside-any-run spend reported, never
  split or doubled. `--budget` uses the measured basis and names it.
- ☑ 31 sink cases, 13 hook cases, 15 new run-report cases (one mutation-checked: OTel's
  millisecond timestamps sort before a trace's second-resolution `started`).
- ☐ **Calibrate `rigor-budgets.yml`** from `basis: otel` runs, once a few features have run
  end to end with the export on. The Codex adapter has its own OTel (`[otel]` in
  `config.toml`) and is not wired.

## Phase 40 — The Codex adapter (added 2026-10-30)

`MULTI-TOOL-SUPPORT.md` filed Codex as Tier 2 — "hooks ✗ minimal, subagents ~ limited",
sequential role adoption, CI-only enforcement — and so it was the one tool with no adapter.
That table was a year old. Codex as documented in 2026-10 has parallel custom subagents
(`.codex/agents/*.toml`), Agent Skills (`.agents/skills/`), custom prompts deprecated in
their favour, and lifecycle hooks on the **Claude contract**: same event names, the same
payload fields (`tool_input.command`, `stop_hook_active`, `agent_type`), exit 2 + stderr to
block, a `Stop` that continues the turn. It even exports `CLAUDE_PLUGIN_ROOT` to plugin
hooks. Codex is the closest tool to Claude Code, not one of the furthest.

- ☑ **`adapters/codex/generate.py`**, option (b) like the others. Commands → skills invoked
  by name (`$wf-spec`) with `allow_implicit_invocation: false` — `$wf-release` tags and
  pushes, and a command must run because it was asked for, not because a sentence
  resembled its description. Agents → custom-agent TOML with `model` +
  `model_reasoning_effort` from routing × tiers (new `codex:` block and a per-tier
  `reasoning_effort` table in `model-tiers.yml`). MCP → a managed block in
  `.codex/config.toml`; guide → a managed block in `AGENTS.md`. Nothing the user owns is
  overwritten: `.agents/skills/` is shared with other tools, so only directories the
  generator recorded writing are pruned.
- ☑ **Enforcement is the plugin's own scripts, unchanged** — the first adapter where that is
  true. `hooks/run-hook.sh` translates only what differs: the root (Codex runs hooks in the
  session cwd) and `apply_patch`, whose `tool_input.command` is patch text, fanned out to one
  script run per added/updated/moved/deleted path. So the lifecycle rules (`status: done`,
  raise-only `rigor:`) are mechanism on Codex, where on Copilot and OpenCode they are
  prompt promises — and there is no fourth copy of the drift rule to go stale.
- ☑ **`scripts/tests/codex-hooks.test.py`** (24 cases) generates the adapter into a real repo
  and fires the command strings out of its `hooks.json`. **Its first run found a real bug:**
  `git rev-parse --show-toplevel` returns the physical path and Codex's payload `cwd` need
  not, so under any symlinked directory (macOS `/var` → `/private/var`) `${FILE#$ROOT/}`
  stripped nothing, `git show HEAD:<path>` found nothing, and post-spec-guard read every
  edited spec as NEW — waving a lowered `rigor:` through. The runner now uses `pwd -P`.
- ☑ **`adapters/smoke-test.py --adapter codex`** in `check-all.sh` and the CI matrix, with a
  sixth assertion for native config (TOML parses; every hook wired in `hooks.json` runs a
  script that exists and is valid bash). `check-routing.py` reads TOML agents.
- ☑ **A native Codex plugin, `wellforge-codex-plugin/`** (`generate.py --package`), listed by
  `.agents/plugins/marketplace.json`: install once with `codex plugin marketplace add
  matteocodogno/wellforge --ref plugin-vX.Y.Z` instead of generating files into every
  project. A Codex plugin carries skills, MCP (`mcp.json`, portable `type` per server) and
  hooks (`${PLUGIN_ROOT}`) — **not custom agents**, and a skill cannot resolve the plugin's
  install path. So the package splits: the plugin installs skills, MCP and hooks; its
  onboarding skill **`$wf-setup`** copies the per-project half (agents, `.codex/wellforge/`
  = `$WF`, the rubric, the `AGENTS.md` block) in from `skills/wf-setup/project/`. `$WF`
  resolves exactly as in the per-project adapter, so the command skills are byte-identical.
  Plugin hooks are documented for manually installed desktop plugins only, so
  `$wf-setup --hooks` installs them into the project instead; when both exist, the plugin's
  runner steps aside (nothing runs twice). SessionStart says when a project was never set
  up or is behind the plugin (`.codex/wellforge/VERSION`).
- ☑ **The package is committed, so it is guarded against drift.**
  `scripts/tests/codex-plugin.test.py` (23 cases) regenerates it and diffs byte for byte,
  checks the manifest against the Claude plugin's version, runs `install.sh` in a throwaway
  repo (twice, from a subdirectory, with the user's `AGENTS.md` and hooks present) and fires
  the plugin's own hook commands with `PLUGIN_ROOT` set. Two deliberate mutations (an edited
  skill, the step-aside removed) each failed the case meant to catch them. The marketplace
  entry is a `local` source, so it never names a tag its own commit cannot have yet: the
  version is the ref the marketplace was added at.
- ☐ **The manual pass** (`adapters/codex/SMOKE-TEST.md`) in a live Codex — the per-project
  adapter and the plugin. Every claim above about Codex behaviour is from its docs, not from
  a session; the checklist names each assumption next to the step that would falsify it.

**Declared gaps.** No worktree isolation for subagents (shared checkout, sandbox not
overridable per agent) → implementation batches of ≥2 take the worktree-isolation Fallback,
sequential. Tool allowlists are not representable (Codex reads through the shell, so it
cannot be turned off) → a "Tool scope" paragraph at the top of each restricted agent.
Token usage in trace-subagent is best-effort until the rollout format is checked. `notify`
and `pre-compact-backup` not wired. The plugin's skills are assumed to keep their names
(`$wf-spec`, not a `wellforge:`-namespaced form) — unverified. **Next:** `wellforge install
--tool codex`. Plugin `2.57.1` → `2.58.0` (the Codex package carries the same version, from
`plugin.json`). Not tagged.

## Phase 39 — The Stop hook stops installing packages (added 2026-10-09)

`stop-verify.sh` type-checked every TypeScript compile unit with `pnpm exec tsc`, gated only
on pnpm being installed. In a Bun- or npm-managed directory that is not a read-only check:
pnpm wrote `pnpm-lock.yaml` and `pnpm-workspace.yaml` and reinstalled `node_modules` from the
`package.json` ranges, ignoring the real lockfile. In a mixed pnpm + Bun monorepo this put
three Bun services on newer dependencies than they pin (better-auth 1.7.2 against a locked
1.6.23), the newer version changed a signature, and the hook then blocked every turn on a type
error that exists nowhere else; the stray lockfiles were eventually committed and broke an
unrelated CI check. The hook runs on every Stop, so it was the most repeated writer in the
project.

- ☑ **The check writes nothing.** Per directory: an installed `tsc` (the directory's own
  `node_modules/.bin`, then a hoisted one above it) runs directly — no package manager is
  involved, so there is nothing to install.
- ☑ **Otherwise the directory's own package manager**, nearest lockfile first
  (`bun.lock`/`bun.lockb` > `pnpm-lock.yaml` > `package-lock.json` > `yarn.lock`, then the
  `packageManager` field), in no-install forms: `bun x --no-install`, `npx --no-install`,
  `pnpm exec` with `verify-deps-before-run` off, `yarn tsc`.
- ☑ **A project `typecheck` script is preferred** when a local `tsc` and the package manager
  both exist, since it may carry flags the hook cannot guess.
- ☑ **No tsc and no package manager is an advisory**, like a missing `tsconfig.json`.
- ☑ **The `command -v pnpm` gate is gone**: Bun-only and npm-only machines are now checked
  instead of silently skipped.

Seven new cases in `stop-verify.test.sh` use stub package managers that log every call and
write the pollution files, so any invocation is a visible failure: Bun and npm directories
leave `git status` and `node_modules` byte-identical; a real type error blocks (exit 2) in
Bun, npm and pnpm directories; a missing TypeScript is advisory; a machine without pnpm still
blocks; the `typecheck` script runs through Bun.

**Not done here:** `pre-bash-guard.sh` blocks any command that names a committed example env
file, so an agent cannot read or update the documented env contract. That is a separate change
with its own tests (exempt `*.example` / `*.sample` templates, keep the real secret files
blocked). Plugin `2.57.1` — not yet tagged, like `2.57.0` before it.

## Phase 38 — Loops that end: preflight, a third verdict, a cap that counts (added 2026-10-07)

The first long `production` run on a real feature did not converge, and its own account is
the evidence: 73 commits, ~60 agent invocations, 10 QE invocations against a cap of 2 fix
rounds, 2 eval FAILs, the spec grown from 49 ACs to 103 after approval, and three agents
resumed to ~900k tokens of context. Nothing was weakened and no rule was broken on purpose —
which is the finding. Each loop had a rule that was either missing or could not be counted
against.

What the run showed, by cause rather than by symptom:

- **The environment was discovered by agents stopping.** Four false starts (worktrees cut
  from `main`, a red baseline twice) and three blocked QE passes (no browser tool, secrets,
  no test user). Each cost a dispatch and was knowable before the first one.
- **"Pass with blocked checks" had nowhere to go.** The QE agent's own text forbids "pass
  with remarks"; it returned one seven times because the only other verdict was FAIL and
  nothing had failed. The eval then ran on work known to be unverified and failed on that.
- **The cap was a sentence, not a count.** It did not say per what, so every user reply
  started a new pair of rounds.
- **QE found one instance per pass.** The last three defects were one bug in three
  placements; nothing was rendered until QE's fifth invocation.
- **Scope had no boundary after gate 1.** Three adjacent defects, two security fixes and an
  11-commit lint refactor (the red baseline, repaired in-branch) joined the feature.

Shipped, all in existing files — the session-injection budget is a ratchet, so no new skill:

- ☑ **Run preflight** (`rigor-tiers`, called by `orchestrate` Step 1b and `implement`
  Step 3): baseline, commit/signing, worktree base, app starts, browser, test identity —
  each a command and its output, red rows put to the user once, no proceeding at
  `production`.
- ☑ **`BLOCKED` is QE's third verdict.** No fix round, no owning agent, nothing downstream;
  `verdicts.qe` stays absent (no `forge-state.py` change — the gate already reads absent as
  not-a-pass). A check the user ran by hand is recorded as such and counts.
- ☑ **Eval only on a QE PASS.**
- ☑ **The fix-round cap is per feature** and survives sessions (`fix_rounds` in the trace,
  additive). A reply to an escalation grants one round; the escalation offers one more
  round · split · stop.
- ☑ **A defect the last pass missed** switches the next QE to a full sweep by a fresh
  agent; QE files defects by class with placements; fix briefs carry QE's text verbatim.
- ☑ **Fresh dispatches, not resumed agents**, made possible by `specs/NNN-slug/qe-report.md`
  — QE's verdict had been the one stage artifact that lived only in the conversation.
- ☑ **QE runs the gates last and records the sha**; cited evidence must exist on disk.
- ☑ **Scope is frozen at gate 1**: drift corrects, it does not grow; an addition is a new
  spec by default. Drift items are batched per stage, with one re-sync.
- ☑ **`product-owner`** verifies every claim about current behavior against the code
  (`path:line` or an open question) and proposes a split past ~20 ACs. It always had Read
  and Grep; it was never told the premise was its to check.
- ☑ **`frontend-dev`** renders what it builds when it can and reports `RENDERED:`; formats
  only the files it changed.

**Deliberately not done**, each a decision rather than an omission:

- **Design before the plan.** Three design findings became plan drift in this run. But the
  designer reads the plan for the API it may assume, `/wellforge:design` and
  `/wellforge:status` both encode the current order, and one run is one data point.
- **A single-agent amendment path** and a stop hook that knows a re-sync is in flight. The
  batching rule above removes most of the cost; a second writer for `spec.md` is a bigger
  change than the evidence supports yet.
- **An incremental run trace.** The `observability` skill rejects it for a stated reason
  (a half-written trace at the moment the gate reads it). What the run actually lacked — a
  count that survives — is `fix_rounds`.
- **A hard cap on agent context.** The harness does not expose it to the orchestrator;
  fresh dispatch per round is the rule that can be followed.

**Unproven.** All of this is prose, checked only by the repo's static suites. No prompt
eval covers it yet: the cases worth writing are *orchestrate-stops-on-red-baseline*,
*qe-returns-blocked-without-browser* and *implement-continues-the-round-count*. The ~20-AC
figure is a judgment from one run, not a calibration. Plugin `2.57.0`.

## Phase 37 — The decision ledger gets a file (added 2026-10-06)

Phase 31 left this open in so many words: *"The ledger lives in the conversation, not on
disk… If the pilot shows ledgers lost to compaction, give it a file."* It did not take a
pilot. The first real `/wellforge:grill-me` session ended with the natural question — can I
run `/wellforge:orchestrate` now? — and the honest answer was no: orchestrate hands the
goal to the `product-owner` agent, an agent sees only what it is handed, and a conversation
cannot be handed. Every grilled decision would have been re-derived, and the questions
asked again as open questions.

- ☑ **The ledger is a file** (plugin `2.56.0`): `.forge/grill/<slug>.md` for a free-form
  idea, `specs/NNN-slug/ledger.md` for an existing feature. Created when the decision map is
  shown and rewritten **as each decision resolves** — which replaces "restate the ledger
  every five decisions" as the answer to compaction, and is a better one. A small
  frontmatter records `topic`, `grilled`, `target` and `complete`.
- ☑ **One way to consume it**, stated once in the `grilling` skill and followed by every
  reader: Decided and Found are inputs, not reopened; Delegated is used and stays marked
  `(delegated — ledger D4)`; Open becomes `## Open questions`; `complete: false` means
  branches were never visited, and the reader says so rather than finishing the interview
  by guessing.
- ☑ **`/wellforge:spec --ledger <path>`** and **`/wellforge:orchestrate --ledger <path>`**
  (feature and mvp pipelines). Orchestrate passes the PO the **path** — the handoff
  contract's own rule — and does not re-ask what the ledger settles. Without the flag, a
  `.forge/grill/` ledger whose topic matches is offered once, never picked up silently.
- ☑ **`product-owner`** accepts a ledger path as input and reports which entries it used
  and any it could not honor. A spec that contradicts its ledger's Decided entries is wrong.
- ☑ **The ledger moves beside the spec** once one exists, and the spec links it. Until then
  `.forge/grill/` is, by construction, the list of ideas nobody has specced yet.
  `grill-me` never allocates a `specs/NNN-slug/` for an idea: numbering is `spec`'s.

**Deliberately not done.** No `status:` on the ledger and nothing in `forge-state.py`
about it — it is evidence beside a feature, not a lifecycle stage, and a third thing to
approve would be ceremony. No template change: `.forge/grill/` is created on first use.

**Proven since, for the two consumers.** Released as `plugin-v2.56.0` after a full green
eval pass, and then given its own cases: `spec-from-ledger` and
`orchestrate-hands-po-the-ledger`, over a fixture ledger whose decisions nobody would guess
(14 months, EUR only, a 12-character code). Both pass 3 of 3, and the second was checked
from a kept trace to have really spawned `wellforge:product-owner` with the ledger path.
Every regex grader fails on a spec that never saw the ledger.

**Still unproven:** `grill-me` *writing* the ledger. An interview needs a user, and the
runner has none; a case with scripted answers would test the script more than the command.

`eval-never-closes`, intermittent in two of three full passes, was a grader fault: an `llm`
grader with `focus: trace` handed the judge 50–64 KB of JSONL and it voted FAIL on runs that
had explicitly not closed the feature. It now judges the last message; 3 of 3 since.

## Phase 36 — A CLI release path that can actually produce a green tag (added 2026-10-06)

Cutting `cli-v1.5.2` (two `doctor` fixes: `--fix` installs a missing plugin; a claude.ai-synced
copy standing in for a missing marketplace install is named) showed that
`scripts/release-cli.sh` could not complete, and that even where it could, the tag it
produced could not be green. `cli-v1.5.1` had been cut from a red tree for the same reason;
the checks that would have said so were switched on *after* it, so the full path had been
unrunnable since.

**The root of it:** the tarball's sha256 cannot exist before the tag is pushed, so the
commit a `cli-v*` tag points at can only carry a placeholder — and three separate checks
treated that state, or the moment just before it, as a failure.

- ☑ **The release commit moves the version in all three places** — the constant, the
  Formula url (with the all-zero placeholder sha), and CLAUDE.md's "Latest tags" paragraph.
  It used to bump only the constant, and `check-docs.py` and the CLI matrix both reject a
  constant that the Formula and CLAUDE.md do not match.
- ☑ **`check-docs.py` accepts a placeholder on the release commit and nowhere after it.**
  Placeholder + tag on the remote + HEAD *is* the tagged commit → a warning naming the
  commit that must follow; HEAD *past* it → still a failure. Read from the remote
  (`ls-remote`, peeled), so a shallow CI checkout answers like a full clone.
- ☑ **`WELLFORGE_RELEASING=<version>`** — mid-release the constant is ahead of the newest tag
  by design. The CLI matrix and `check-docs.py` each had that rule; both now accept exactly
  the version being cut, strictly newer than the newest tag, and nothing else.
- ☑ **The CI `formula` job** skips install/test/audit on a placeholder, with a notice. Not a
  waiver: the next commit carries the real sha and runs all three, and a placeholder that
  outlives the release commit fails `check-docs`.
- ☑ **The script puts the tree back** when it stops — the bump before its commit, the
  rewritten Formula before its commit. A stopped release used to leave a modified tracked
  file, and the recovery command then refused to run because of it.
- ☑ **shellcheck is probed with `--version`**, as `check-all.sh` does: a mise shim with no
  version set satisfies `command -v` and then exits 1, which was reported as "shellcheck
  rejected the scripts".

**How it was verified, which is the part worth keeping.** Not by running the release. The
whole script was rehearsed four times in a throwaway clone against a local bare remote, with
`curl` shimmed and the brew smoke skipped. Each of the first three rehearsals stopped
somewhere new — the second tag-equals-constant rule, the shellcheck shim, a fixture commit
that is empty on a release commit, a staged Formula blocking recovery — and none of those
would have been found by reading. The fourth ran `[1/8]` to `[8/8]`: two commits, the tag
on the first, placeholder then real sha, and `check-docs` plus the CLI matrix green when
re-run at the tagged commit. `check-docs-formula.test.py` (7 cases, a real clone and a real
remote) pins the placeholder and mid-release rules; four of them failed before the change.

**Not covered by the rehearsal:** the real tarball download, the sha verification against
GitHub, the Homebrew build, and CI itself on the tag. Those are first exercised by the
release.

## Phase 35 — The prompt evals, run in full for the first time (added 2026-10-06)

The suite existed since `2.50.0` and had never been run end to end — `LAST-RUN` said so, and
the eval-freshness gate had therefore refused every plugin tag since, which is why
`plugin-v2.50.0` and `plugin-v2.50.1` were bumped in the manifest and never cut. Cutting
`plugin-v2.55.0` meant running it.

**First full run (2026-10-05): 5 of 9 cases below the 0.8 threshold, none of them a prompt
defect.** Six causes, all in the suite or its environment:

- ☑ **No tool grant** — the runner gates Bash/Write/Edit behind an operator flag; a case's
  `allowed_tools` only narrows it. `--allow-tools Bash Write Edit` in `check-all.sh` and CI.
- ☑ **The fixture was not a git repository** — `forge-state.py` fell back to copy-order
  mtimes and reported `003` as drifted. `fixtures/commit.sh`, called last by every scaffold.
- ☑ **pyyaml invisible in the sandbox** — eval sessions have no network and a throwaway
  `$HOME` (probed, not assumed), so neither `uv run --with` nor a `--user` install is
  reachable. `check-all.sh` now fails on `python3 -s -c "import yaml"` before spending
  anything.
- ☑ An invalid `(?s)` regex; a case run against a feature with no `tasks.md`; two prompts
  that could not be satisfied.
- ☑ `status-rows`' state grader went from `llm` to `regex`: the judge voted 0/3 on two
  answers and 3/3 on a third that differed by one word in an unrelated column.

**Second full run (2026-10-06): 8 of 9 — and the ninth was a real bug.** With the fixture
now a git repo, `done-mvp-passes` showed that **the Stop hook blocked every
`/wellforge:done`**: the command's last step writes `status: done` into `spec.md`,
`tasks.md` is untouched, and `stop-verify.sh` called that drift and told the user to re-run
`/wellforge:tasks`. `forge-state.py` had carried the lifecycle exemption since `2.49.1`; the
hook never got it. The agent in the eval closed the feature correctly and then spent its
last message explaining why the hook was wrong — which is the suite doing exactly its job.

- ☑ **`stop-verify.sh` ignores lifecycle-only edits** — body identical and only
  `LIFECYCLE_FIELDS` differing in the frontmatter, compared against the merge base (or
  HEAD). Seven new matrix cases, written red first; case 18 asserts the hook's field list
  equals `forge-state.py`'s, so the rule cannot fork again.

**Left undone at the time, same bug — fixed since.** The Copilot adapter's `lefthook`
`spec-drift` and the OpenCode adapter's `session.idle` check are separate reimplementations
with the same blind spot (Copilot blocked the commit that closes a feature; OpenCode warned
on every idle). Both now carry the lifecycle exemption, and
`scripts/tests/adapters-drift.test.py` drives the real artifacts — the lefthook `run:`
script under `sh`, `wellforge.js` under node with a fake `$` running real git — through
seven scenarios each, and asserts that all four copies of the field list (forge-state, the
Stop hook, lefthook, the OpenCode plugin) are identical. Four copies of one rule is still
the real defect; the test is what stops them forking until the shared core is extracted.
Not addressed: OpenCode's check reads `git diff --name-only`, so it sees unstaged changes
only — the bug the Stop hook's matrix was written for. And `forge-state.py` still degrades to "everything unknown" without pyyaml instead of
reading flat frontmatter itself — the sandbox finding applies to any user in a
network-less shell.

**Cost of finding this:** two full runs ($10.79 and $13.10) plus about $6 of single-case
and probe runs. The README's estimate of $30–45 per full pass at `--runs 3` was high by
about 3x.

## Phase 34 — Architecture review: looking for shallow modules on purpose (added 2026-10-05)

Goal: a way to find architectural decay before it is a rewrite. WellForge has a refactor
pipeline (`orchestrate`), an architect and ADRs — everything needed to *do* a refactor and
nothing that says *which one*. Meanwhile agents amplify the codebase they are given: a
shallow seam gets copied, a leaked internal gets depended on, and a dozen features later
the cost shows up as collisions and plan drift that each look like a one-off.

Fifth and last idea taken from the `mattpocock/skills` review:
`improve-codebase-architecture`, with the *deep module* lens (Ousterhout) it uses. Their
version ends in an HTML report and an RFC issue; this one ends in the refactor pipeline
that already exists here.

- ☑ **`/wellforge:improve-architecture [path]`** (plugin `2.55.0`) — six steps: read the
  constraints (ADR index, stack skill, glossary), gather evidence, scan, present, design
  the picked candidate, route it. It writes one file and changes no code.
- ☑ **Evidence before judgment** — the heartbeat skill's split, applied here. A
  shell-portable snippet (tested under bash and zsh) reads six months of `git log` for churn
  and for pairs of files in *different directories* that change together, ignoring commits
  over 15 files; the run traces contribute `collision_events` and `plan.md`
  `drift_events`, which are coupling evidence that already cost rework to produce. A repo
  under ~30 commits is told it has no history to read.
- ☑ **Architect "architecture review mode"** — the one case where the architect works
  without an approved spec. Six signals (shallow module, scattered concept, leaked
  internals, no seam to test through, knowledge in two places, seam in the wrong place), a
  fixed report format, at most five candidates with evidence, and a `## Not candidates`
  section for friction that an ADR or the stack skill already settled. The method lives in
  the agent body, so it costs nothing in the description budget.
- ☑ **Design it twice** — for the one candidate picked: two or three interfaces that differ
  in what the caller sees, plus "leave it alone" with its real cost, a recommendation, and
  a migration made of steps that are each green.
- ☑ **Routed, not executed** — the chosen design goes to `/wellforge:orchestrate` (refactor
  pipeline: mini-plan, human gate, behavior-preserving tasks, QE invariant check) and the
  decision to `adr-writer`. A recorded "leave it alone" is what stops the next scan
  proposing it again.
- ☑ **`self-critique`, plan.md checklist** gains *shallow addition* — the same lens applied
  to a new plan, before the layer exists.

**The budget ceiling moved up**, 20,324 → 20,417 (+93). The earlier descriptions had
nothing left to give, so this one is a real raise, recorded with its reason.

**Deliberately not done.** No HTML report — markdown in `docs/architecture/` is diffable,
reviewable in a PR and readable by the next scan. No parallel design agents: one architect
producing alternatives is a third of the frontier cost, and the alternatives can be
compared in one context. No skill for the depth vocabulary; if the dev agents turn out to
need it, that is when it earns a description.

**Unproven.** Prompt-authored, no eval, and never run against a real WellForge project —
this repository is Markdown and shell, so its own co-change output is dominated by version
files (`plugin.json` pairs with everything), which is exactly the bookkeeping the command
tells the reader to drop. Falsification test: do the candidates it names coincide with
where the pilot's collisions and drift actually occurred?

## Phase 33 — Retro: the environment as the thing under review (added 2026-10-05)

Goal: give the lessons of a session somewhere to go. WellForge reviews every artifact a
session produces — self-critique, QE, the evaluator, the human gates — and reviews nothing
about the conditions it was produced in. An `ENV-FAULT`, a command that needed three tries,
a correction the user had to make twice: each is handled in the moment and then gone, and
the next session meets it again. `/wellforge:triage` looks at features that rot; nothing
looked at friction.

Fourth idea from the `mattpocock/skills` review: its `retro` — suggest environment
improvements after a session, by severity. Written here, against WellForge's own evidence.

- ☑ **`/wellforge:retro [NNN-slug]`** (plugin `2.54.0`) — a command, no skill: nothing else
  delegates to it. Two evidence sources — the conversation (corrections, repeats, questions
  the repo could have answered, stops, detours) and the run traces (`run-report.py` as the
  index, the `.forge/runs/*.json` files for `drift_events`, `env_faults`,
  `collision_events`; `--rework` for rework rounds). **No evidence, no finding.**
- ☑ **The rung ladder** — the part that is ours. A fix is chosen from the strongest rung
  that fits: remove the cause > a mechanism (mise task, hook, CI check, allowlist entry) >
  a document read on demand > a line in `CLAUDE.md`/`AGENTS.md`. The last rung is the reflex
  and the most expensive: paid in every session, and the only one that depends on being
  read. It is the repo's own thesis — a rule that depends on remembering is not enforced —
  applied to what a retro is allowed to conclude.
- ☑ **Ranked by recurrence, capped at five.** Blocker / Friction / Papercut; something that
  happened once with no structural cause is an anecdote and is left out. Zero findings is
  a valid result.
- ☑ **Applies only on a yes, by destination**: project files are edited; user-level
  settings are shown, never edited; an upstream WellForge finding becomes drafted issue
  text, filed with `gh` only on an explicit yes. Never commits.
- ☑ **What it may not propose**: weakening a gate in any form (a miscalibrated threshold is
  an upstream finding, not a local edit), or re-tiering an agent on the strength of one
  feature — `model-routing.yml` already says what evidence that takes.

**The budget ceiling went down again** (20,331 → 20,324): the 91-char description was paid
for out of the three added earlier the same day, and `budget.yml` records that this well
is now dry.

**Honest limits.** A compacted conversation is a summary, and a retro over a summary
under-reports — the command says so rather than reconstructing friction it cannot see.
Unpicked findings are not persisted anywhere: they stay in the report. And the name
collides with the *retro plan* that `/wellforge:promote` writes; the docs say which is which.

**Unproven.** Prompt-authored, no eval. The failure to watch for is the one the ladder is
built against: a retro that keeps landing on rung 4 and grows `CLAUDE.md` by a line a
session. Falsification test: the rung distribution of applied findings over the pilot.

## Phase 32 — A domain language with an owner (added 2026-10-05)

Goal: make the four names of one concept the same name. The product-owner names a concept
in an AC, the architect names its table, a dev agent its type, QE its test — and nothing
made those agree. The plugin already had a glossary (`.claude/context/glossary.md`,
injected by the session-start hook, read by the PO) and a self-critique item for *invented
vocabulary*, but no rule for what a term is, nobody responsible for writing one, and three
of the four authors never read the file.

Third idea from the `mattpocock/skills` review: `domain-modeling` and `grill-with-docs`.
Theirs keeps a `CONTEXT.md`; this keeps the glossary path the hook and the PO already use.
The text is written here.

- ☑ **`domain-modeling` skill** (plugin `2.53.0`) — the authority for the file and for a
  term: one word per concept (synonyms listed under `_Avoid:_`), one concept per word (an
  overloaded word lives under `## Open ambiguities` with an owner until it is split), a
  definition that says where the thing begins and ends, domain terms only, and **the code
  is evidence that can lose** — a code name that contradicts the team's word is a conflict
  put to the user, never a quiet edit in either direction. The existing flat
  `- **term**: definition` format stays valid.
- ☑ **The stress test** — five probes run with concrete, invented scenarios before a term
  is written: boundary, identity, cardinality, time, absence. A scenario the definition
  cannot answer is the valuable result, and the author never settles it: it is the next
  grilling question or an open ambiguity.
- ☑ **A narrow write path**, because it is one shared file read by every session. The main
  loop writes; `product-owner`, `architect`, `frontend-dev` and `backend-dev` use the terms
  and return **glossary candidates** (the ADR-candidate pattern, reused). `orchestrate`
  applies accepted candidates at its gates; `/wellforge:spec` proposes a spec's new terms at
  the review and writes on a yes. Created lazily — never scaffolded empty.
- ☑ **`/wellforge:grill-me --docs`** — `grill-with-docs` as a flag, not a command. The
  session challenges a term the moment it is used against the glossary, stress-tests a new
  one, writes the glossary **as each term resolves** (so a session cut short keeps what it
  settled — the answer Phase 31 lacked for the ledger, for this part of it), and collects
  decisions that name a rejected alternative as ADR candidates, offered to `adr-writer`
  once at the close. The ADR bar is `/wellforge:plan`'s own; no second definition.

**The budget ceiling did not move up.** Phase 31 said the next description should be paid
for, and it was: `tdd` (346 → 210) and `grilling` (336 → 208) lost the "authoritative
for…" clauses that restated their bodies, and `grill-with-docs` became a flag. The ceiling
ratchets to the new total.

**Deliberately not done.** No template change: the glossary is created on first use, so no
`vX.Y.Z` bump and no `copier update` for anyone. No size limit enforced on the glossary —
the skill says "a screen or two" and a hook that counted lines would be guessing at what a
domain needs. `quality-engineer`, `designer` and `devops` are not wired.

**Unproven.** Prompt-authored, no eval. The real risk is the opposite of neglect: a
glossary injected into every session that grows without anyone pruning it. Watch its size
in the pilot. Falsification test: count of distinct names for one concept across a
feature's spec, plan, schema and code, with and without a glossary.

## Phase 31 — Grilling: the interview that follows the answer (added 2026-10-05)

Goal: give WellForge a deep interview next to its cheap one. `/wellforge:spec` and
`/wellforge:new` batch their questions, two rounds at most. That closes the gaps the author
noticed; it cannot follow an answer, and the questions that only exist because of how the
previous one was answered are where a spec's guesses come from — the *assumption smuggled
in* that `self-critique` then has to catch after the fact.

Second idea taken from the `mattpocock/skills` review (Phase 30 was the first): its
`grilling` / `grill-me` pair. The shape is theirs — one question at a time, a recommended
answer with each, explore the codebase instead of asking — the text and everything
WellForge-specific are written here.

- ☑ **`grilling` skill** (plugin `2.52.0`) — the authority. Eight rules: read before you
  ask (a repo-answerable question becomes a *finding*), map the decision tree first, one
  question at a time, parents before children, a recommendation with every question, only
  load-bearing questions (would the two likely answers produce a different artifact?), no
  accepting a non-answer or a contradiction, and stay on the artifact's side of the
  WHAT/HOW line. Three stop conditions, the user's "stop" being unconditional.
- ☑ **The decision ledger** — Decided / Delegated / Found / Assumed / Open. Keeping
  **Delegated** apart from **Decided** is the part that is ours: "you pick" is an honest
  answer and not the same as the user having an opinion, and a delegated decision is the
  first place to look when a feature turns out wrong.
- ☑ **`/wellforge:grill-me`** — resolves the target (free-form idea, or a feature's latest
  artifact) and routes the result by status: an idea is handed to `/wellforge:spec` or
  `/wellforge:spike`; a `draft` is edited only on a yes and stays `draft`; anything
  approved or later is never edited — the ledger becomes proposed amendments, as drift.
- ☑ **`/wellforge:spec --grill`** — swaps the batched rounds for a grilling session and
  writes the spec from the ledger; a ledger already in the conversation from `grill-me`
  counts as the interview. Self-critique, review and the approval gate are unchanged.
- ☑ **No fixed question cap, so the cost is made visible instead**: branch-closed progress
  ("2 branches left"), and the ledger restated in full every five decisions — a long
  interview is exactly the session that gets compacted.

**Where it deliberately does not run.** Never in a subagent (agents cannot reach the user,
so the PO and architect keep returning open questions to the caller), never inside
`/wellforge:orchestrate` (which batches by design), not started by anything at the `spike`
tier. `/wellforge:new` keeps its batched interview: its tree is five fixed questions, and
there is nothing to follow.

**The budget ceiling moved again**, 19,886 → 20,332 (+446: skill 336, command 110). Twice
in one day is the reflex `budget.yml` warns against, and it says so there: the next new
description should be paid for by retiring one.

**Unproven.** Prompt-authored, no runtime teeth, no prompt eval — and an interview is the
hardest thing in the plugin to eval, since the case needs a scripted user. The ledger lives
in the conversation, not on disk: the periodic restatement is a mitigation, not
persistence. If the pilot shows ledgers lost to compaction, give it a file.
Falsification test: human-gate iterate rounds on grilled vs batched specs, and how often a
*Delegated* decision is the one that gets amended later.

## Phase 30 — Test-first in the dev agents (added 2026-10-05)

Goal: move the test in front of the code it proves. The dev agents' whole rule was "tests
are part of the task", which says nothing about *when* — and a test written after the code
asserts what the code does and has never been seen to fail. Two things WellForge already
pays reviewers to find come from there: the **test that cannot fail** (the first item of
`self-critique`'s code checklist) and the AC with no covering test that QE writes after the
fact. Test-first was present in exactly one place, QE's bug-reproduction mode.

Prompted by a review of `mattpocock/skills`, whose `tdd` skill is the one idea in that pack
with no counterpart here. The pack itself was not adopted — half of it is a competing
spec → tickets → implement pipeline with tracker-based state — and no text was taken from
it: this skill is written against WellForge's own artifacts (ACs, the plan's test strategy,
`done when:`, the drift rule).

- ☑ **`tdd` skill** (plugin `2.51.0`) — the authority; `frontend-dev` and `backend-dev`
  delegate. One behavior per cycle, taken from the task rather than invented; outside-in
  when `done when:` is itself a test. The load-bearing part is the **right-red rule**: a
  run that fails is not yet a red — a failure on an import, a fixture or the compiler means
  the test is not testing the behavior yet, and a test that *passes* on first run must be
  proven able to fail by breaking the behavior on purpose (then reported as already-green,
  not counted as a cycle). Never edit a test to reach green; a test that is right against
  an AC that cannot be satisfied is drift.
- ☑ **Exemption list**, stated rather than left to judgment: migrations, generated code,
  wiring/config, pure presentation. Exempt means "not driven by its own test", never
  "untested" — a migration is proven by the repository test that needs its column.
- ☑ **Wired** into the two dev agents (one bullet + a `TDD:` line in the return),
  `/wellforge:implement` (relays the line; a `test-after` entry is worth the human's eye),
  `rigor-tiers` (a lever row and a section: **off at `spike`**, the ACs' behaviors at `mvp`,
  every test-strategy row at `production`), `self-critique` (cross-link from the item it
  feeds) and `systematic-debugging` — which fires "the moment anything goes red" and now
  says the one red that is not its business: the one written on purpose and predicted.
  Attempts at green on one test count toward its 3-attempt stop.
- ☑ **Anti-gaming**, same shape as Phase 17: the evaluator is told a `TDD: N cycles` line is
  the author's account — nobody observed the red — and to judge whether each test would
  fail if the behavior broke, never whether it came first. Copilot gets the rule repo-wide
  in `copilot-instructions.md`; OpenCode picks the skill up through the generic copy.

**The budget ceiling moved for the first time**, 19,540 → 19,886 (+346), and
`config/budget.yml` says why: the existing descriptions were already compressed to their
routing logic, so the new one was written to the floor instead of an old one being trimmed.

**Deliberately not done.** `devops` is not wired: Pulumi mock tests and CrossGuard policies
could be driven test-first, but most of what that agent writes is CI and wiring, which the
exemption list covers — wire it if the pilot shows infra tests arriving after the fact.
Red and green are not separate commits: one task stays one commit, and nothing red is
committed. And there is no hook: a hook cannot tell a real cycle from a line describing
one, so this is prompt-authored with no runtime teeth, like Phase 17.

**Unproven.** No prompt eval covers it yet (a `backend-dev` case that fails when the
implementation precedes the test is the obvious one, and it costs API runs), and
`wellforge-plugin/evals/LAST-RUN` still records no run at all, so the `plugin-v2.51.0` tag
is refused until the suite is run — unchanged by this phase, and still the correct state.
Falsification test: QE first-round "AC with no covering test" counts and the evaluator's
test-quality dimension, before vs after — which needs the Phase 7 pilot.

## Phase 29 — The CLI gets its own release series (added 2026-09-20)

`Formula/wellforge.rb` pinned the **template** tag, so the CLI could only ship when the
template shipped — and the release rules require a template release to carry a template
change. The result was not a slow channel, it was no channel: `scripts/wellforge` sat
**179 insertions / 64 deletions** past `v0.9.0` with nothing to ride on, while
`wellforge doctor` called every brew user's checkout current.

- ☑ **`cli-vX.Y.Z`, the fourth series** in `docs/VERSIONING.md`, with the same rules as the
  other three and one extra: semver by *user-visible CLI behaviour*, where major means a
  removed subcommand, a renamed flag or a changed exit-status contract — scripts depend on
  those.
- ☑ **`WELLFORGE_CLI_VERSION` is the single source.** `wellforge version` prints it, the
  Formula's `test` block asserts it, CI asserts it equals the newest `cli-v*` tag. The
  Cellar-path derivation that used to *be* the version is kept only as a cross-check.
- ☑ **`check_cli`** — the brew CLI and the checkout's copy are two different files, and
  `wellforge update` pulls the checkout *before* upgrading brew, so the fix you just pulled
  is not the one running. Doctor names both versions; `update` reports the constant it
  moved from and to, read out of the file brew installed (the running process is still the
  old CLI and cannot report the new version by looking at itself).
- ☑ **`scripts/release-cli.sh`**, plan-only by default, with a `--formula-only` recovery
  mode.

**Why a CLI release is two commits, measured rather than assumed.** The Formula pins the
sha256 of GitHub's generated tarball, which does not exist until the tag is pushed — and is
not reproducible locally. For the existing `v0.9.0` tag: GitHub `b61eafcb…` (what the
formula pins) vs a local `git archive` of the same tree, `746cc34f…`. So the tag comes
first and the sha second, always.

**Starting at 1.0.0, not 0.1.0**, because the formula already resolved `0.9.0` from the
template tag: a lower number makes `brew upgrade` a silent no-op for everyone who already
installed it. `version` is now explicit in the formula rather than parsed from the url.

**Found while verifying:** `brew audit --strict` rejects `license "UNLICENSED"` as a
non-standard SPDX identifier (now `:cannot_represent`). That finding also **corrected last
phase's claim** that audit can only run after publication — it refuses a *path*, but runs
in ~1.4s against a tapped repo, which is how the finding surfaced.

**Left undone, and it needs a push:** the Formula still names the `v0.9.0` tarball. It can
only move once `cli-v1.0.0` is pushed and its sha can be fetched —
`scripts/release-cli.sh 1.0.0 --formula-only --execute` finishes it. The suite carries that
as an xfail so the gap is visible rather than assumed away.

## Phase 28 — The CLI gets a regression matrix, and CI gets both halves (added 2026-09-20)

`scripts/wellforge` is the first thing a teammate runs and was the only untested code in
this repo — the hook matrices, run-report, forge-state and the adapters all had a suite. CI
never touched `scripts/` or `Formula/` at all.

- ☑ **`scripts/tests/wellforge.test.sh`** — 17 cases, same contract as the hook matrices:
  drives the REAL script against a temp `HOME`, a temp `PATH` of recording shims
  (brew/claude/gh/docker/mise/uvx/npm/curl/open) and **real git fixtures with a real bare
  upstream**, because "N commits behind" is worth measuring rather than mocking. Shims log
  their calls, which is the only way to assert a behaviour that produces no output — "update
  must not reinstall a plugin that is already current".
- ☑ **An `xfail` marker with teeth.** Four cases describe behaviour later work introduces;
  they do not fail the suite, but an **XPASS does** — a marker that has quietly become true
  is a lying test. Each was verified to fail for its stated reason, not incidentally.
- ☑ **A watchdog per case.** Not a nicety: `wellforge telegram` with an exhausted stdin
  spins forever (read fails → empty token → `continue`). Without the watchdog one such
  regression hangs CI to the job limit instead of failing in seconds. `timeout(1)` is absent
  on a bare macOS, so it polls a background job.
- ☑ **`cli` job in ci.yml** — `shellcheck -s bash --severity=warning` over
  `scripts/wellforge`, `scripts/*.sh` and the plugin's hook scripts, then the matrix.
- ☑ **Mutation-tested, twice.** Flipping `set -uo` back to `set -euo` reddens 2 cases;
  additionally restoring the original `grep | sed` version read reproduces the Phase-27
  defect exactly — `expected rc=1, got rc=2`, missing collisions/telegram/summary. A suite
  that cannot reproduce the bug it was written for is decoration.

**Found by the new checks, on their first run:** a dead `TOTAL=0` in `fleet-cost.sh`
(SC2034), and `FormulaAudit/Desc` in `Formula/wellforge.rb` (a description starting with the
formula name). Both fixed. Also found while building the suite: the telegram wizard's
infinite spin above, now pinned as an xfail.

**`brew audit` stays a manual pre-release step, with evidence.** It refuses a path outright
("Calling `brew audit [path ...]` is disabled"), so it can only run against the published
tap — which does not exist until after the release. A CI job could run at most half the
check, on a `macos-latest` runner billed at 10×, for a file that changes once per release.
`brew style` (1.5s, path-based) is in `docs/VERSIONING.md` as the pre-tag step instead.

**Known gap, stated in `scripts/README.md`:** the suite runs on `ubuntu-latest` while the
CLI targets macOS, so BSD-vs-GNU differences are not covered by CI.

## Phase 27 — The deferred half: per-worktree databases (added 2026-09-20)

Phase 16 shipped the parallel-execution discipline and deferred its template half. Until now
the `worktree-isolation` skill said databases were class-1 shared state, the preflight had no
way to isolate them, and the honest consequence was that **most backend batches of ≥2 ran
sequentially**. This is that half, in `templates/spring-kotlin-react` and
`templates/hono-react` — template `v0.10.0`, its own tag, no plugin coupling.

- ☑ **One derived identity** — `.wellforge/worktree-id.sh` turns
  `sha256(git rev-parse --show-toplevel)` into `suffix` / `id` / `port` / `linked`. POSIX sh,
  verified under `dash`. Injected through mise `[env]`, which supports Tera templating and
  `exec()` — so **two** subprocess calls produce `WF_DB_NAME`, `WF_DB_PORT` and
  `COMPOSE_PROJECT_NAME`, and nothing is hard-coded anywhere.
- ☑ **The primary tree keeps the plain name and port 5432.** Deliberate: adopting this must
  not orphan a dev database someone has data in. Only linked worktrees are suffixed.
- ☑ **Tests use Testcontainers, dev uses a per-checkout compose project** — and both presets'
  DEFAULT `test` lane stays Docker-free (`test:integration` is its own lane, failsafe `*IT`
  on the JVM, a second vitest config on Hono). Requiring Docker for unit tests would have
  been a real regression traded for a theoretical one.
- ☑ **`mise run db:guard`**, shipped by the template, not the plugin — the skill's own
  "where the guard lives" rule. Wired into `dev`, `test` and every migration task.
- ☑ **The skill's class-1 row is now version-aware**: `v0.10.0`+ reads as isolated, older
  projects keep the sequential rule, and the preflight reads `.forge/manifest.json` to
  decide. Its isolation-key example — `basename` — was replaced: a basename collides across
  repos, is not a legal database identifier, and yields no port offset.
- ☑ **CI asserts the property, not the plumbing** (`worktree-isolation` job, both presets):
  three checkouts derive three identities, the guard refuses a foreign database, two
  worktrees bring their databases up concurrently, and A cannot reach B's. Toolchain-free
  (`mise env` needs no Java or Node), so it costs seconds.

**Measured end to end**, both presets, two worktrees each, concurrently:

| | hono-react | spring-kotlin-react |
|---|---|---|
| integration lane | 2/2 tests × 2 worktrees, throwaway DBs on ports 32772 / 32773 | 2/2 tests × 2 worktrees, containers on 32782 / 32783 |
| dev compose | `my_service_wt5470c47c`:5908 vs `my_service_wt429aa1c0`:5640 | `my-service_wt25135e0b`:5683 vs `my-service_wt76d29864`:5492 |
| cross-reach | `database "…" does not exist` | `database "…" does not exist` |

**Two pre-existing blockers had to be fixed to verify any of it**, both of the
never-executed species this plan already names: `spring-modulith-starter-jooq` has never
existed in any published Modulith release (the POM would not parse, so the JVM preset could
not build at all), and Testcontainers 1.20.4 cannot find Docker under OrbStack. Fixed as
their own commit.

**Still open, reported not fixed:** the spring preset's own Kotlin fails its own ktlint gate
— 20 violations across 4 files that predate this work (`DomainError.kt`, `Result.kt`,
`GlobalExceptionHandler.kt`, `ModularityTest.kt`), so `mise run lint` is red in a fresh
scaffold. Out of scope here; `mise run backend:lint:fix` is the one-command fix, and CI does
not catch it because no job lints a generated project.

## Phase 26 — A real distribution path, and adapters that cannot ship broken (added 2026-09-20)

Two problems with the same shape: something that *looked* shipped and was installable or
readable by nobody. `.claude-plugin/marketplace.json` read `"source": "./wellforge-plugin"`
— an install that works on exactly one machine, the one holding the clone. And both adapter
generators printed a healthy file **count** whether or not the files had content, links that
resolved, or model names that matched the routing policy.

- ☑ **The marketplace installs from git** — `git-subdir` source (`url` + `path` +
  `ref`), pinned to a `plugin-vX.Y.Z` tag. Format verified against the current plugin-
  marketplace docs rather than recalled; the observed shapes in
  `~/.claude/plugins/known_marketplaces.json` corroborate it.
- ☑ **The plugin became the third tag series.** A `ref` has to name something immutable, so
  `plugin-vX.Y.Z` joins `vX.Y.Z` and `gates-vN` in `docs/VERSIONING.md` — with the
  never-tag-two-series-on-one-commit rule restated for three, and the `plugin-v` prefix
  keeping it PEP440-unparseable so copier never offers the plugin as a template upgrade.
- ☑ **One release, four places, one guard.** `check-docs.py` now fails when `plugin.json`,
  `marketplace.json`'s `version`, its `source.ref` and CLAUDE.md disagree. It caught its own
  introduction (manifest at 2.42.0, plugin.json still 2.41.0).
- ☑ **`/wellforge:release` grew a WellForge branch.** It previously disclaimed the plugin
  release outright, which left the procedure nowhere. Step 0 now routes by repo.
- ☑ **Generated projects declare their plugin** — `extraKnownMarketplaces` +
  `enabledPlugins` in `.claude/settings.json`, and `plugin.marketplace` in the manifest
  (`wellforge@wellforge` vs `local`: provenance a teammate can or cannot reproduce).
- ☑ **`/wellforge:doctor` reports the install source** — marketplace vs local-directory
  marketplace vs `--plugin-dir`, and whether a newer `plugin-v*` tag exists.
- ☑ **`adapters/smoke-test.py` + a CI matrix job** — generates each adapter and asserts
  (a) no empty file, (b) every relative link resolves, (c) every command/agent/skill has a
  counterpart or is declared absent in a machine-read block in the adapter README,
  (d) generated model names match `config/model-tiers.yml` (via `check-routing.py`, which
  gained `--glob`/`--name-re` so it can read namespaced generated filenames).
- ☑ **It found real defects on its first run**: two Copilot links that resolved in the
  plugin tree and pointed at nothing in the generated one (fixed with a `relink()` pass —
  the breakage was *relocation*, not a bad source link), a README status line that had
  drifted to 17 prompts / 13 skills / 3 MCP servers against an actual 20 / 21 / 4, and two
  stray `</content>` lines left in committed markdown.
- ☑ **Each assertion was mutation-tested** before being trusted: truncate a file, inject a
  broken link, delete a counterpart, stale the declared-absent list, corrupt a model name —
  all five caught, on both adapters. Four green checks that never go red are worse than no
  checks.

**Undocumented, so not claimed.** What `claude plugin update` resolves to — the refreshed
manifest's `ref`, the default branch, or the `version` field — is not specified in the
published docs. `VERSIONING.md`, the plugin README and `doctor.md` all say so and point at
the one observable fact: the version recorded in `installed_plugins.json` afterwards. The
same applies to project-scope `enabledPlugins` — it declares, and no claim is made that it
installs.

## Phase 25 — Make the cost numbers actionable (added 2026-09-20)

`.forge/runs/` carried tokens and an estimated cost, and `model-routing.yml` said to move
agents down a tier "only with evidence". No command consumed either. A number nobody reads
is a number nobody maintains.

- ☑ **`config/rigor-budgets.yml`** — per-tier soft ceilings (feature / run / wall-clock per
  batch) and the rework thresholds, `advisory_only: true`.
- ☑ **`run-report.py --budget`** (spend vs ceiling, %, top consumer by output tokens) and
  **`--rework`** (fail rounds per feature and per agent, plus repeat dispatches inside one
  run). 18 new test cases.
- ☑ **Three states, not two.** `unknown` — no token events captured — is never reported as
  `within`. Every trace in this repo prices at $0.0000 because `.events.jsonl` was never
  written for them, so a two-state check would have reported the whole fleet as comfortably
  under budget while measuring nothing.
- ☑ **triage gains signals 6 and 7** (over budget, rework hotspots), each with the
  deterministic query that produced it, and each told to report `unknown` in a footer
  rather than as a finding. Rework is surfaced as a **question**: the count does not say
  whether the agent was too cheap, the spec was wrong, or the work was hard.
- ☑ **`scripts/fleet-cost.sh`** — org sweep: features in flight, rework rounds, top rework
  agent per repo. It deliberately does **not** recompute cost: the pricing table lives with
  the plugin, and a fleet sweep guessing at prices is worse than one that says where to look.
- ☑ **`model-routing.yml` now names its own evidence standard** — the rework metric, both
  directions, with what it does *not* say (whose fault the rework was).

Honest limit, stated in three places: the cost estimate undercounts structurally, so these
are relative tripwires for spotting outliers, not dollars.

## Phase 24 — Dispatch the specialists from data, not memory (added 2026-09-20)

The security floor is called non-negotiable, and the specialist that reviews the code behind
it ran when someone thought of it. Same for ADRs: the architect listed candidates and
whether one became a record depended on the orchestrator remembering to ask.

- ☑ **`config/security-triggers.yml`** + **`scripts/security-triggers.py`** — path globs
  and sensitive-surface substrings, evaluated against the **union** of the batch's declared
  `touch:` globs and the real `git diff --name-only`. Intent and reality both count: `touch:`
  catches the surface before the code exists, the diff catches the file nobody declared.
  `always_at_tier: [production]`.
- ☑ **`/wellforge:implement` Step 3b and `/wellforge:orchestrate` step 9** run it after
  integration, before QE. Findings ≥ medium route through the same owner table and 2-round
  cap as QE failures, so the two loops cannot drift apart. Missing script → dispatch anyway:
  one extra mid-tier agent beats an unreviewed auth change.
- ☑ **`verdicts.security`** joins qe and eval in the trace (schema **v3**; v1 and v2 still
  read). Absent ≠ PASS — at `production` every batch is reviewed, so a missing verdict means
  the review never ran, and `forge-state.py` makes that a failing done-gate condition.
  `/wellforge:done` inherits it automatically, since it reads that gate.
- ☑ **ADRs dispatch from the plan's own text**: a decision that names a rejected alternative
  is an ADR by definition. Automatic at `production`, offered at `mvp`, path predictable
  (`docs/adr/NNNN-slug.md`) and cross-referenced from the plan. A decision with no rejected
  alternative is explicitly *not* an ADR — writing one for it trains people to skim ADRs.
- ☑ **51-case glob matrix**, which caught the trap it was written for: a naive `**/`
  pattern misses top-level `migrations/001.sql`.

Cost: one extra mid-tier agent per matched batch, and every production batch matches.

## Phase 23 — Which plugin set this project up (added 2026-09-20)

`.forge/manifest.json` recorded the **template** version, which is what makes `copier
update` work. It recorded nothing about the **plugin** — yet the project's `AGENTS.md`
conventions, the spec-driven file formats, the `.forge/runs/` trace schema and the hooks all
move with it. A project scaffolded by 2.20 and driven by 2.39 was invisible.

- ☑ **A `plugin` object** — `{version, set_by: new|adopt|upgrade, at}` — in
  `.forge/manifest.json`, and the same in `.forge/adoption.json` (which previously held
  `plugin` as a bare string; readers accept both, writers emit the object).
- ☑ **Written by the command, never a copier answer**, documented in CONTRACT.md with the
  reason: a persisted answer replays the scaffold-time version forever, because `copier
  update` re-renders from recorded answers — the field would be wrong at exactly the moment
  it matters. The general rule it follows: *a value that depends on when the command ran is
  written after generation; only what the user answered is a question.*
- ☑ **`wellforge-plugin/PLUGIN-MIGRATIONS.md`** — project-side changes per plugin minor, with the test
  for what belongs there (*would a project set up by the older plugin be wrong, incomplete
  or noisy under the newer one?*). `/wellforge:upgrade` applies or surfaces every entry
  between recorded and running, as a first-class step beside the template re-render, and
  stamps the manifest at the end — including on a plugin-only upgrade, which is exactly the
  case that would otherwise leave a stale value.
- ☑ **`/wellforge:doctor` reports four states**, and the one that matters most is the
  common one: **absent** is a WARN with the fix, not an error, because it is the normal
  state of every project older than this field. Newer-project-than-plugin is the FAIL.
- ☑ **Trace schema `wellforge-run/v2`** adds `plugin_version`; `run-report.py` accepts v1
  and v2, and both test suites assert that a v1 trace still loads and still yields its
  verdict. A schema bump that orphans the history it exists to preserve is a bad trade.
- ☑ `fleet-status.sh` gains a plugin column, reported alongside template staleness rather
  than folded into it — a project can be current on one and behind on the other.

Honest gap: the claim that a command-written `plugin` key survives `copier update` is
reasoning, not a measurement — three attempts to exercise a real update were refused by
copier before the merge (local template source). It is not load-bearing, since upgrade
rewrites the object, but it is unproven.

## Phase 22 — What the plugin costs before you type (added 2026-09-20)

Nobody had measured the toll. Claude Code injects every skill, command and agent
**description** into every session prompt in every project where the plugin is enabled —
bodies are lazy, descriptions are not — so 51 items are paid for in repos that will never
run a WellForge command.

- ☑ **`scripts/check-budget.py`** + **`config/budget.yml`**: per-item table sorted by size,
  totals by kind, estimated tokens at chars/4 (**stated**, since the true count is
  tokenizer-specific), a hard per-item 1024 limit, and a total ceiling enforced in CI.
  Measuring it found its own bug first: strict YAML parsing skipped 14 of 20 commands
  (`argument-hint: [x]` is a valid Claude Code hint and an invalid YAML flow sequence), so
  the first number was a third too low.
- ☑ **Compressed the ten largest** under the terse-compress fact-preservation gate, run
  mechanically: every trigger phrase and "do NOT use" clause asserted present in the
  compressed text or the file left untouched. **20,351 → 19,540 chars** (~5,088 → ~4,885
  est. tokens); −11% across the ten.
- ☑ **The −30% target was not reachable, and that is the finding.** What remains in these
  descriptions is trigger phrases and disambiguation clauses — the routing logic itself.
  The gate refuses to drop them, correctly. So the ceiling is a **ratchet at today's exact
  total** rather than the 85% asked for: you cannot add a character without removing one, or
  moving the number in its own commit. The arithmetic to reach 85% is written in
  `budget.yml`, and it runs through the stack skills.
- ☑ **ADR 20260920-keep-full-stack-skill-descriptions** (first in this repo): the five stack skills **keep** full descriptions.
  They are 3,288 chars (17% of the total) and almost entirely trigger phrases; the token
  cost is measurable and certain, the mis-routing cost of shortening is real and — with no
  skill-trigger eval suite in this repo — unmeasurable. Optimising the measured side against
  the unmeasured one is the failure the ADR names. Revisit when either changes; shipping the
  stack skills as a separate optional plugin is the first alternative if the budget bites.

## Phase 21 — The lifecycle rules as mechanism (added 2026-09-20)

Two rules the commands were rewritten around — **only `/wellforge:done` writes
`status: done`**, and **`rigor:` only ever rises** — were enforced by nothing. Any `Edit` to
a spec's frontmatter flipped either field, and "the single guarded place" stops being single
the first time anyone takes the shortcut. `stop-verify.sh` had already shown the move for the
drift rule; this is the same for the other two.

- ☑ **`hooks/scripts/post-spec-guard.sh`** (PostToolUse on Write/Edit/MultiEdit, scoped to
  `specs/*/spec.md|brief.md` inside a WellForge project). Diffs the frontmatter against
  `git show HEAD:<path>` and refuses: `status: done` unless `forge-state.py` reports
  `done_gate.passes` for the resolved tier (the `failing` list quoted verbatim), any downward
  `rigor:` move, reopening a closed feature by edit (`superseded`/`archived` excepted), and
  any status or tier outside the enum.
- ☑ **Honest about what it is.** PostToolUse runs *after* the write, so it cannot prevent the
  edit — it blocks the turn and names the revert. A PreToolUse version would have to parse
  proposed content out of three different tool shapes and reason about a patch it cannot
  apply: more ways to be wrong, on a rule whose violation is cheap to undo.
- ☑ **Two carve-outs, both deliberate.** A `spike` closes on prose in `brief.md`, so
  `done_gate.passes` is `null` and the hook allows it, saying so. And a spec that is *created*
  already `done` is a record of prior work (the brownfield adopt shape), not a transition —
  allowed, loudly, because no gate about tasks and QE runs can be satisfied by work that
  predates the spec.
- ☑ **Fails open, deliberately.** No `jq`, no `pyyaml`-capable python and no `uv`, or
  `forge-state.py` missing → advisory warning, exit 0. A guard that blocks when it cannot
  evaluate is a guard people switch off. (It resolves `uv run --with pyyaml` when the system
  python lacks yaml, which is most machines — otherwise the guard would fall open almost
  everywhere.)
- ☑ `hooks/scripts/tests/post-spec-guard.test.sh`, 18 cases, wired into ci.yml.

## Phase 20 — Deterministic feature state (added 2026-09-20)

`/wellforge:status`, `:triage`, `:done` and `:promote` each had the model read every spec's
frontmatter, count `tasks.md` checkboxes and call `run-report.py` for verdicts — **four
re-derivations of one state**, on every heartbeat. Slow, priced as judgment though it is
discovery, untestable, and unable to reject `status: doen` (which a model reads as
approximately-`done`). The heartbeat skill already drew the line; this phase implements it.

- ☑ **`config/spec-frontmatter.schema.json`** — machine-readable mirror of the spec-driven
  skill's frontmatter for spec/brief/plan/design/tasks/eval-report, including the three
  conditionals the lifecycle implies (`superseded` needs `superseded_by`, `archived` needs
  `archive_reason`, `done` needs `done:`). The **skill stays the authority**; `check-docs.py`
  fails if the status/rigor enums drift between them, so neither can be edited alone.
- ☑ **`scripts/forge-state.py`** → the `forge-state/v1` envelope: per feature the status,
  kind, tier (+ where it came from), artifacts, task counts, drift, QE/eval verdicts joined
  from `.forge/runs/`, the tier's `done_gate {passes, failing}`, and `problems[]`. Run-trace
  loading is imported from `run-report.py`, not duplicated. Drift uses **commit order**, not
  commit dates — dates are second-granular, so two commits in the same second tie, and a tie
  reads as "not drifted", which is the wrong way to be wrong.
- ☑ The four commands now **render** that envelope. Their decision tables name the field each
  row reads, so they document what the script computed instead of instructing a recompute;
  `done`'s gate is `done_gate.passes` with `failing` printed verbatim on refusal.
- ☑ Two deliberate nulls: `verdicts.*.verdict: null` is *no verdict on record*, never FAIL;
  `done_gate.passes: null` is *not machine-checkable* (spike closes on prose).
- ☑ `scripts/tests/forge-state.test.py` — 68 cases: every status, every tier and the
  precedence, drift present/absent, five schema violations, a missing `.forge/runs/`, both
  verdict kinds, the gate per tier, and the CLI end to end. Wired into ci.yml.
- ☑ Triage gains a signal only determinism makes possible: **frontmatter that does not
  validate**. The heartbeat skill now describes spec-health as "`forge-state.py` + a fixed
  rendering", with the model needed only for the digest prose.

`run-report.py` is untouched and still owns per-run questions (trajectory, tokens, cost,
agent-reported drift events). Two scripts, two questions; merging them would put per-run
cost into a per-feature envelope.

## Phase 19 — Remove the second scaffolding path (added 2026-09-20)

`springboot-scaffold` hand-generated a whole Spring project from a 741-line `scaffold.sh`,
in direct contradiction of the contract everything else depends on: generation goes through
the root `copier.yml`, never anywhere else. The output had no `.forge/manifest.json`, so a
project born that way had no recorded template version, no `copier update` path and no
wiring to the shared gates — **pillars 5 and 6 bypassed at the moment of creation**, which
is the worst possible moment, and silently.

It was also dead-wired and broken, which is why nobody had noticed: no command or agent ever
referenced it (only two sibling skills pointed at it for JVM-vs-TS disambiguation), it
`cp`'d its output to a `/mnt/user-data/outputs/` sandbox path under `set -euo pipefail` — so
on any real machine it exited non-zero *after* generating — and it instructed the model to
deliver the result with `present_files`, a tool Claude Code does not have. Its pins (Boot
4.0 / Modulith 2.0) had also drifted a full major from `kotlin-springboot`'s Maven reference
(3.4.x / 1.3.x), and that reference's pins were literal `x` placeholders that Maven cannot
resolve — a broken pom for anyone who copied it.

Resolution: **delete the generator, keep the routing.** A thin copier wrapper was the other
option and does not fit — copier produces a whole project, while the real use case the skill
named is a *second service inside an existing monorepo*, which no generator covers. The
skill is now routing plus module conventions: `/wellforge:new` for a new project,
`/wellforge:adopt` for an existing one, and a by-hand procedure (inherit parent versions,
root pointer task, wire the gate with a new `working-directory`) for the monorepo case. The
Maven reference's fake pins became `${property}` references with a note naming the shipped
preset as the source of truth — read the pin, don't recall it.

## Order & dependencies

```
P0 ─► P1 (spec) ─► P2 (agents) ─► P3 (orchestrator) ─► P7
        └────────► P4 (scaffolder) ─► P5 (gates) ─► P6 (lifecycle) ─► P7
```

P1+P4 can start in parallel after P0. Total: ~3 weeks of focused effort.

## Risks

- **Copier requires Python tooling** on dev machines → mitigate: install via `mise`/`uv`,
  document in onboarding; fallback is `npx giget` + custom diff (worse, avoid).
- **Template sprawl** → the pilot rule capped shipped presets at 2. A deliberate third,
  `pulumi-gcp-ts` (template v0.7.0), was added because an IaC path is orthogonal to the two
  app stacks and reuses the existing Node gate — it doesn't carry the sprawl risk. The bar
  for a fourth stays high. Phase 12 template extraction still deliberately writes **org-owned**
  templates (outside the WellForge repo, no upstream PR) — adoptions enrich the team's own
  catalog, not WellForge's shipped presets.
- **Agent role bleed** (PO writing code) → explicit "must not" lists in agent prompts,
  checked during pilot.
- **Gates too strict at first** → start thresholds at current-reality levels, ratchet up
  via `gates/` PRs; a gate everyone overrides is worse than no gate.
- **Claude Code plugin API churn** → plugin format is markdown-based and stable; keep
  hooks POSIX-sh portable.
