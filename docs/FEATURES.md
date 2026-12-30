# WellForge — Features

WellForge is an open platform for **reproducible, standard, fast AI-assisted
project setup**: from product idea to a building, CI-gated, spec-driven, AI-ready
repository in minutes — and a fleet that stays upgradeable as standards evolve.

It is built as three layers, because no single mechanism covers everything:

| Layer | Vehicle | Covers |
|---|---|---|
| `wellforge-plugin/` | Claude Code plugin (commands, agents, skills, hooks, MCP) | spec workflow, agent team, orchestration, local enforcement |
| `copier.yml` + `templates/` | [Copier](https://copier.readthedocs.io) monorepo template, semver-tagged | scaffolding, project lifecycle/upgrades |
| `.github/workflows/` + `gates/` | Reusable GitHub Actions + central configs | quality gates (CI enforcement) |

---

## 1. Spec-driven framework

One standardized path from idea to reviewed task list — a command per stage, two human
approval gates, plus an optional **design** stage for UI features:

```
idea ─/wellforge:spec→ spec.md ─[approve]─/wellforge:plan→ plan.md ─[approve]─/wellforge:tasks→ tasks.md ─/wellforge:implement→ code
                                                  └─(UI)─/wellforge:design→ design.md ─┘
```

| Artifact | Content | Author |
|---|---|---|
| `spec.md` | problem, user stories with Given/When/Then acceptance criteria, non-goals, open questions | Product Owner |
| `plan.md` | architecture, data model, API contracts, AC→test mapping, risks | Architect |
| `design.md` (UI features) | flows, screens & states, component reuse map, a11y, and — for a new product surface only — a `## Visual direction` token system (`frontend-design` skill) | Designer (ungated by default; `/wellforge:design --gate` adds an approve/iterate checkpoint) |
| `tasks.md` | DAG-ordered tasks, each with AC refs, deps, touched files, objective "done when" | derived |

Key properties:
- **Status lifecycle** `draft → approved → in-progress → done`; only the human user
  approves — no command or agent can self-approve.
- **Gates are structural**: `/wellforge:plan` refuses a non-approved spec; `/wellforge:tasks`
  refuses a non-approved plan — and since plugin 2.60.0 not only by prompt: `post-spec-guard`
  refuses to let a NEW `tasks.md` stand unless its upstream is approved (plan at
  `production`, spec at `mvp`, never at `spike`), whoever writes it.
- **Bidirectional coverage**: every AC covered by ≥1 task, every task serves ≥1 AC
  (taskless work = scope creep, flagged).
- **Grilling, on request** (`grilling` skill, `/wellforge:grill-me`, `/wellforge:spec
  --grill`): the default interview is batched and bounded; grilling is the opt-in deep one.
  It reads the repo before asking, maps the decision tree, then asks one question at a
  time — parents before children, each with a recommendation — until no remaining question
  could change the artifact or the user stops. It ends in a decision ledger (Decided /
  Delegated / Found / Assumed / Open). Main loop only; it approves nothing, and against an
  approved artifact it yields proposed amendments rather than edits. The ledger is a file,
  written as the interview goes (`.forge/grill/<slug>.md`, then `specs/NNN-slug/ledger.md`),
  so `/wellforge:spec --ledger <path>` or `/wellforge:orchestrate --ledger <path>` can pick
  it up in this session or another — and the product-owner agent, which cannot see the
  conversation, gets the user's answers instead of re-deriving them.
- **What the agents decided for you** (`specs/NNN-slug/decisions.md`): the ledger's other
  half. Every `backend-dev`, `frontend-dev` and `devops` report ends with a `DECISIONS:`
  block — each default it picked, scope it left out, requirement it reinterpreted and
  assumption it did not check, with why and where — or `none` and the reason. A
  `SubagentStop` hook sends an agent back once if the block is missing; the main loop
  appends it verbatim, quotes every reinterpretation in its relay, and `/wellforge:done`
  prints the whole list when it closes the feature. The green checks say the work meets the
  spec; this list is the part of it nobody asked for, so the person closing the feature
  knows what they are accepting.
- **Authorize once, ask only what is material (WF-024).** `spec.md` may carry `risk:`
  (`low | standard | critical`, absent = standard; the post-spec guard refuses lowering it)
  and an `envelope:` (`preauthorized` operations, `budgets`; an edit may only narrow it).
  `forge-state.py` derives risk from `touch:` (a security trigger or a
  `config/risk-policy.yml` critical path makes it critical; unknown touch forbids anything
  below standard) and reports declared, derived and effective. Agents ask the operator only
  about four fixed material classes; everything else is decided and recorded under the
  compact `decisions.md` rule (reinterpretation, assumption and scope always; a default only
  when consequential; routine defaults as one summary line). `tasks.md` gains
  `completes-after:` (start allowed, tick blocked) and `## Pending decisions` (`Qn (open)`
  blocks only the tasks that name it); `forge-state` reports startable and blocked tasks and
  the done gate fails on an open question or an unsatisfied `completes-after:`. Design review
  runs by risk: none at low/standard, one at critical, more only when authorized.
- **Evidence reused only when it provably applies (WF-024).** QE and security traces carry an
  `evidence` record (revision, environment, policy, `scope: targeted|full`); `eval-report.md`
  carries the same in frontmatter. The gate reuses a verdict only if the sha resolves, policy
  and environment match, and every path changed since is a declared non-input of that kind in
  `config/evidence-policy.yml` (or a checkbox/lifecycle-only edit); anything undecidable is
  stale, only full-scope evidence closes a feature, and a newer FAIL is never hidden behind an
  older PASS. The rule shipped in shadow mode and was enabled only after a replay proved it never
  laxer than the legacy rule outside the declared classes. Decision:
  `docs/adr/20261210-revision-bound-evidence.md`.
- **Native execution profile (WF-024, opt-in).** A third axis beside rigor and risk:
  `profile: full | native` (spec frontmatter > `.forge/manifest.json` > `full`). Native runs
  PREPARE → EXECUTE → VERIFY → DELIVER with the main loop as the only builder and
  `scripts/native-gate.py` as the judge: `prepare` (refuses a critical or unknown footprint,
  records `base:`, outputs the goal and the effective (policy-derived) risk, readiness of every mandatory check — reported once, never auto-installed; a footprint directory such as `docs/**` is the documentation tree, so a documentation-only feature has no stack check to run, while code that no stack owns still blocks them all),
  `record-review` (one `reviewer` pass in a separate context: AC → proof, blocking findings,
  OWASP coverage for HTTP surfaces) and `verify` (risk from the diff's paths and changed lines,
  scope, authorization, mandatory checks run or reused by revision/environment/policy/toolchain;
  outcome accepted / remediation-required / incomplete). The LM-judge eval is replaced at
  low/standard risk by those deterministic guarantees and stays mandatory in the full profile.
  Mutation is advisory at native unless the repository's CI or the project's
  `.forge/verification-policy.yml` (`required: [...]`, add-only) requires it. SAST runs CI's
  exact rulesets (WellForge rules + `p/typescript`) and records them; an unfetchable pack is
  `blocked`, so the outcome is incomplete. An unreadable risk policy is incomplete, never
  "standard". The spec is committed on its own before `prepare`; work committed with it or between it and `base:` is refused, and lowering `rigor:` is
  an authorization change. Changes to the gate's own definition (native-gate, verification
  commands, workflow definitions, gate configs, CI workflows, `.forge/` policies) are critical.
  A run ends at its outcome: follow-ups are suggestions, a new objective is a new
  invocation. Trust boundary: a forged narrative PASS is ignored, but the gate's own records
  are worker-writable, so the assurance assumes trusted execution; untrusted autonomous runs
  need a trusted CI or independent verifier (attestation is WF-010/WF-011). Native definitions
  (`config/workflows/native/`) are validated against the full ones — a weaker mode without a
  declared substitution is rejected. Decision: `docs/adr/20261210-native-profile-and-risk-v2.md`.
- **risk-v2 (WF-024).** Ordinary routes, handlers, middleware and controllers are STANDARD with
  security obligations; every other security trigger, every critical path and any changed line
  matching `critical_content` (auth, secrets, sessions, permissions, crypto, payments, DDL,
  process execution — added or removed) is CRITICAL and wins. Projects may only add critical
  entries; unknown or binary impact is never low.
- **Context packs (WF-024).** `scripts/context-pack.py <feature> <task>` prints what a dev
  agent needs for one task — the task, the full text of its ACs, the plan sections naming them,
  dependency state, security invariants, `touch:` scope — and lists everything else to retrieve
  on demand; nothing referenced is dropped (unresolved references are listed). Files marked
  `normative: false` are history, not loaded by default. Traces record each agent's model and
  effort.
- **A shared domain language** (`domain-modeling` skill, `/wellforge:grill-me --docs`): the
  project glossary (`.claude/context/glossary.md`, injected into every session) is where a
  concept gets exactly one word. A new term is stress-tested against concrete edge cases —
  boundary, identity, cardinality, time, absence — before it is written, and a case the
  definition cannot answer goes to the user, not to the author's best guess. The main loop
  writes the file; the PO, architect and dev agents use its terms and return **glossary
  candidates** instead of editing it. `--docs` on a grilling session also collects
  decisions with a rejected alternative and offers them to `adr-writer`.
- **Retro** (`/wellforge:retro`): after a session or a feature, look for what in the
  *environment* — `CLAUDE.md`, the glossary, mise tasks, hooks, permissions, docs, the
  template, the plugin — made the work slower or more wrong, from evidence only (user
  corrections, repeated failures, `ENV-FAULT`s, drift, rework rounds in `.forge/runs/`).
  At most five findings, ranked by recurrence, each fixed at the strongest rung that fits:
  remove the cause, add a mechanism, write an on-demand doc, and only then a line every
  session has to read. Nothing is applied without a yes; nothing weakens a gate.
- **Architecture review** (`/wellforge:improve-architecture`): agents amplify whatever the
  codebase already is, so decay is worth looking for on purpose. Evidence comes first and
  from scripts — which files change together across directories, which tasks collided,
  where a plan drifted — then the architect reads the code for *shallow modules*:
  pass-through layers, one concept scattered over many files, callers reaching past an
  interface, tests that have to mock internals. At most five ranked candidates in
  `docs/architecture/review-<date>.md`; the one you pick is designed two or three ways,
  and the refactor runs through the normal refactor pipeline with its gate and invariant
  check. The command itself changes no code.
- **Self-critique before the gate** (`self-critique` skill): whoever writes an artifact
  runs **one** bounded pass over it — against a per-artifact checklist of known failure
  modes (an AC a QE couldn't test, a contract written as prose, a `touch:` list that lies,
  a test that cannot fail) — before the human gate, dispatch, or QE sees it. It raises the
  floor of what reaches a reviewer; it approves nothing, blocks nothing, and is never
  evidence in a verdict. Off at the `spike` tier, where `// SPIKE:` markers do that job.
- **Drift rule**, mechanically enforced by a Stop hook: if `spec.md`/`plan.md` change
  without re-syncing `tasks.md`, the session cannot finish cleanly.
- Re-running `/wellforge:tasks` preserves completed tasks (re-sync mode).
- `/wellforge:implement [feature] [tasks]` implements tasks of a feature folder —
  e.g. `001-user-auth T3,T5`, `user-auth next`, or just `all` (feature inferred from the
  in-progress spec). Dep-free tasks dispatch to FE/BE/devops agents in parallel, then a
  scoped QE verdict — the implementation slice of the orchestrator, callable directly.
- **Parallel work is isolated, and the isolation is checked** (`worktree-isolation` skill).
  Two tasks count as independent only on the *effective* graph — declared `deps:` **plus**
  overlap of their `touch:` lists, globs included, so two tasks both adding a numbered
  migration get serialized instead of colliding. Each parallel agent then runs in its own git
  worktree, integrated back by rebase + fast-forward. Because a worktree isolates the
  *checkout* and not the database, ports, containers or credentials the project also reaches,
  a **shared-state preflight** runs first and states what is isolated, forbidden or accepted
  for that batch — anything it can't classify means the batch runs sequentially rather than
  gambling. Gitignored env files are carried into each worktree and verified: a variable that
  resolves in your tree and not in the worktree is an **environment fault**, reported as one
  and never "fixed" in code.
- `/wellforge:status` recaps every feature's position in the flow (spec/plan/tasks/
  implement/done) with task progress and the exact next command to run — read-only,
  derived from a deterministic state table so the "next step" never drifts.
- `/wellforge:done [feature]` is the single **guarded** way to close a feature: it verifies
  the **tier-aware done gate** (production = tasks checked + QE PASS + eval PASS; mvp =
  tasks + QE-light; spike = brief findings) and refuses if any condition is unmet. The
  transition is the calling session's — **never** an agent's (the evaluator judges, it
  doesn't close). `/wellforge:orchestrate` applies the same gate to self-close.

Why in-house instead of BMAD/Kiro/cc-sdd: we keep the proven spec→plan→tasks *shape*
but own the prompts, so they encode WellForge conventions and don't churn under us.

**Rigor tiers — match ceremony to stakes.** Full rigor is right for production, wasteful for
a feasibility spike that may be thrown away. A feature's `rigor:` (default `production`)
selects how much pipeline runs:

| Tier | Pipeline | Gates | For |
|---|---|---|---|
| `spike` | `/wellforge:spike` — main loop, `brief.md` → code, **no agents, no approval gate** | lint/typecheck/build advisory | PoC / feasibility / business-model experiments |
| `mvp` | `--mode mvp` — PO → 1 gate → tasks → dev agents → light QE (no architect/designer/eval) | SAST-high blocks, coverage and mutation advisory | first release to validate with users |
| `production` | the full flow above (unchanged) | full 80% + 60% on changed lines (mutation) + SAST + eval | long-lived products |

The principle is **defer, don't lower**: a lower tier is a *declared, recorded* debt (the
`rigor:` frontmatter), promoted to full rigor only via `/wellforge:promote` — never silently.
A **non-negotiable security floor** (a secret scan over the full git history — also the
no-hardcoded-credentials check) blocks in *every* tier, and the dependency CVE audit blocks
as a workflow check in every tier's workflow (it is not part of the floor); "fast" never means "leaks credentials." Canonical reference: the
`rigor-tiers` skill.

**Workflow as code.** The three tier pipelines are closed JSON data under
`wellforge-plugin/config/workflows/` (`workflow/0.1`, not stable): stages, roles, human gates,
verification checks with a mode per tier, retry policy and the done gate. Every value points at its
canonical source (agent frontmatter, `rigor-budgets.yml`, `security-triggers.yml`, `forge-state.py`'s
`GATE_CONDITIONS`) instead of restating it. `workflow.py validate` applies the plan rules, each with
one invalid fixture and an exact message; the rendered tier tables are goldens and the generated
blocks in the rigor-tiers and quality-gates skills; `workflow.py compile` writes a hashed
execution plan (`workflow-plan/0.1`) only from a fully validated set (exit 3 refuses, never a
partial plan). A check's outcome (pass, fail) is kept apart from its policy (blocking, advisory), and
a mode no source or CI step establishes is `unmodelled`, never advisory. Provenance (source hashes) is
recorded in each plan. No command, agent, hook or skill reads a definition or plan at run time: the commands
still run from prose, and the WF-009 runner's `forgesched/request.py` is the one authorized read-only
consumer of a compiled plan (operator-approved 2026-12-11; `workflow-compat.test.py` allows exactly that path and checks it never writes one). The validator, the
schemas and the compiled plans ship to the Copilot, OpenCode and Codex layers, where `validate` exits 3
(no `agents/`) and the compiled plans are the execution-ready artifacts.

## 2. Multi-agent team

Twelve agents with crisp role boundaries — each has explicit inputs, one artifact, and a
"must NOT" list that prevents role bleed (seven role agents, the LM-judge evaluator, three
specialists, and the native profile's independent reviewer):

| Agent | Produces | Hard boundary |
|---|---|---|
| `product-owner` | spec.md (draft) | no solutioning; user tech input recorded verbatim as constraints |
| `architect` | plan.md (draft) + ADR candidates | never edits the spec; proposes amendments instead |
| `designer` | design.md | no production code; flags UI no AC asks for |
| `frontend-dev` | code + checked tasks | task `touch:` list = blast radius; contract mismatch → report, never adapt silently |
| `backend-dev` | code + checked tasks | API contract in plan.md is law; migrations only, never edit generated sources |
| `devops` | pipelines, infra, connections | calls central gates, never inlines copies; cannot change thresholds |
| `quality-engineer` | evidence-based verdict table | never fixes production code; single ✗ = FAIL, no "pass with remarks" |
| `evaluator` (LM-judge) | `eval-report.md` scored verdict | judges only, never fixes; distinct from QE — the gate into `done` (§5) |
| `owasp-reviewer` (specialist) | OWASP Top 10 review (jOOQ/Drizzle/React-aware) | scheduled in parallel with QE when the plan flags the feature security-sensitive, or on QE recommendation |
| `adr-writer` (specialist) | MADR-format ADRs | invoked by caller on architect's OR a dev agent's ADR candidates |
| `scout` (specialist) | cited codebase map, read-only, cheap tier | spawned before the architect (plan, orchestrate, improve-architecture); its map is leads the architect verifies |
| `reviewer` (native profile) | one `REVIEW:` block: verdict, AC → proof, blocking findings, OWASP coverage | read-only, separate context from the implementer, one revision; never fixes — `native-gate.py record-review` records it (§ native profile) |

Agents run non-interactively: they cannot ask the user anything (questions become
`## Open questions`) and can never set `approved` — approval physically lives in the
calling session.

When anything goes red, every agent (and the main loop) debugs under the
`systematic-debugging` skill: no fix without a stated root cause, one change at a time, no
silencing a symptom with a raised timeout / retry / skipped test / lowered threshold, and a
**3-failed-attempts stop** that treats the fourth try as an architecture question — routed as
drift to the architect, not patched.

The two dev agents implement **test-first** (`tdd` skill): one behavior per cycle, taken
from the task's ACs and the plan's test strategy; a red that fails *on the assertion* before
any implementation; the least code to green; refactor on green. A test that passes on its
first run has proven nothing until the behavior is broken on purpose. Migrations, generated
code and wiring are exempt from their own test, never from being exercised by one. Each
agent reports one `TDD:` line — cycles by behavior, exempt, already-green, test-after —
which is its own account and never evidence in a verdict. Off at the `spike` tier.

Before returning, every artifact-producing agent runs one self-critique pass over its own
output (`self-critique` skill) and reports in one line what it fixed or deliberately kept —
so a human gate sees what was already caught. The pass is deliberately *not* a verifier: the
author is not independent, one pass never becomes a loop, and QE, the evaluator and the human
gates judge exactly as before. The evaluator is explicitly told never to credit it.

## 3. AI orchestrator

`/wellforge:orchestrate <goal>` classifies the request and drives the team:

- **feature** — PO → *gate 1* → Architect → *gate 2* (+ adr-writer) → Designer (UI only)
  → tasks → dev agents in parallel where the task DAG allows → QE verdict → done
- **bugfix** — QE writes the smallest failing repro test first → dev fixes → QE verifies
- **refactor** — architect mini-plan with explicit behavior invariants → gate → tasks → QE
- **infra** — devops, with a gate before prod-like changes
- **redesign** — an existing screen, or a live site from its URL, that looks generated:
  designer audit (`slop-check` + a render) → level, direction and a redline per pass →
  *gate* → frontend-dev applies the passes → designer re-review → QE against the
  invariants. The designer directs and never edits code

Agent commands are **one-shot, not a sticky mode.** Each `/wellforge:orchestrate` (or
`/wellforge:implement`) invocation runs the pipeline once; plain follow-up messages only drive
the main loop. To keep iterating through the agent team — e.g. after a partial bug fix —
re-invoke the command with the remaining broken behavior:

```
/wellforge:orchestrate "the reset fix is incomplete — it works for email users but SSO users still get no token"
```

For multi-round work, scope it as a feature so `/wellforge:implement <feature> <tasks>` can
iterate task-by-task against a persistent `tasks.md`.

Mechanics that make it reliable:
- **Disk-based handoffs**: every stage's artifact is verified on disk before the next
  stage starts; agents receive file paths, not chat summaries — survives context
  compaction and makes pipelines resumable (spec status frontmatter = resume point).
- **Exactly 2 human gates** on the feature flow — never auto-approved, never more
  approval theater than that.
- **Bounded loops**: QE fix loop max 2 rounds, then escalation with the verdict table.
- **Defect triage, not blind dev-routing**: a QE/eval failure is routed to its *true* owner
  — a code bug to the dev, but a wrong/untestable AC to the PO, a wrong contract to the
  architect, a missing designed state to the designer (each a drift amendment + tasks re-sync).
- **Proactive security**: the architect flags security-sensitive features in `plan.md`, so
  the owasp review is *scheduled* in parallel with QE — not discovered late.
- **Drift pauses the pipeline** and routes to the owning agent (PO for spec, architect
  for plan), tasks re-sync, then resume.

## 4. Scaffolder + connection layer

`/wellforge:new` goes from product description to a working repo:

1. **Interview** — product type, scale/lifetime, domain complexity, team constraints.
2. **Stack recommendation** with rationale (and an honest "fits neither → stop"):

| Preset | Sweet spot |
|---|---|
| `spring-kotlin-react` | rich domain logic, transactions, long-lived products, JVM ecosystem (Spring Boot 4, Kotlin, jOOQ, Liquibase, Modulith / React TS Vite) |
| `hono-react` | lightweight APIs, fast iteration, all-TypeScript teams (Hono, Drizzle / React TS Vite) |
| `python-django` | a Python API service (backend only): the Django ORM, admin-grade data modelling and the Python ecosystem (data, ML, integrations) behind a typed API (Django, Django Ninja, uv, mypy strict) |
| `rust-axum` | a single Rust service (API, no frontend): performance-sensitive or long-running, small memory footprint, a team that wants the compiler to catch what tests miss (Axum, Tokio, sqlx, utoipa) |
| `go-service` | a single Go service (API, no frontend): simple to operate and to read, one static binary, the standard library over frameworks (net/http, pgx + sqlc, goose, golangci-lint) |
| `pulumi-gcp-ts` | infrastructure-as-code, not an app — provisioning Google Cloud with Pulumi + TypeScript (per-env stacks, ComponentResources, CrossGuard policy, mock-runtime tests) |

3. **Generation** via the root `copier.yml` (one entry point, `--data preset=<name>`).
   Every generated project ships **AI-ready**: project `AGENTS.md` (with a one-line
   `CLAUDE.md` importing it), a `.claude/settings.json` that pre-allows the stack's routine
   commands and **denies the secret files** (`.env*`, keys, `secrets.yml`; read-only denial
   for `.mise.local.toml`) in every permission mode, a `.worktreeinclude` so parallel agents'
   worktrees start with the env they need, `specs/` directory, mise toolchain (pinned
   versions, standard task names), CI calling the central gates, `.forge/manifest.json` (the
   upgrade contract).

   **At the root, or one of several in a repository** (template v0.18.0). Run inside an
   existing git repository, `/wellforge:new` puts the project in a subdirectory
   (`repo_path`, e.g. `services/orders`): copier's destination is the repository root and the
   answers file lives in the project, so `copier update` keeps working per project. What a
   monorepo needs per project is generated per project:
   - CI at the root, as GitHub requires: `quality-<slug>.yml` (named `quality · <slug>`, every
     check name suffixed ` · <slug>`), whose gates run only when the project's directory or
     its workflow changed. Linear history, commit messages and the secret scan run on every
     push.
   - Releases tagged `<slug>-v<version>`, with a changelog holding only the project's commits.
   - A local database identity that includes the project's place in the repository, so two
     projects never share a database, and share a port only on a 1-in-1,000 hash collision
     (set another `WF_DB_BASE_PORT` in one of them's `.wellforge/local.env`), in the primary tree or a worktree.
   - Hooks, specs and run traces per project (open the session in the project directory).

   A root-level render is unchanged byte for byte; CI diffs every preset against the last
   release. A subdirectory project needs gates-v20.
4. **Build verification** — `mise run install/build/test` is the acceptance bar; failures
   are template bugs to report, not things to patch around.
5. **Connections** — standardized checklists (GitHub repo + branch protection, CI
   secrets, MCP servers, environments/DB, and the opt-out [groma.md](https://github.com/MrLesk/Groma.md)
   architecture map the architect reads as as-built evidence). Every checklist opens and closes with an
   executed **verification command**: "connected" is an observed fact. Incompletable
   steps become explicit PENDING items, never silent skips.

**The stack skills' examples compile.** Agents copy the `hono-ts-backend` and `react-ts-vite`
examples, so CI type-checks every one of them against the versions the presets pin
(`scripts/check-skill-examples.py`). A version bump that leaves an example on an old idiom
fails the build instead of reaching a project.

Preset count: the pilot rule originally capped this at 2 (template sprawl is how platforms
like this die). `pulumi-gcp-ts` was added as a deliberate third — an infrastructure-as-code
path is orthogonal to the two application stacks and reuses the existing Node quality gate,
so it doesn't carry the sprawl risk the cap guarded against. `rust-axum` is the fourth, added
on request with that risk named: it brings a new gate (`quality-rust.yml`), so it also brings
a scaffold that must pass that gate in this repo's own CI on every push. `python-django` is the
fifth, on the same terms (`quality-python.yml`), and `go-service` the sixth (`quality-go.yml`).

**Brownfield:** existing projects onboard with `/wellforge:adopt` — AI-readiness files
generated from *observed* conventions, the spec workflow, and optional layers: the central
gates with a **measured coverage baseline** (ratchet: raise-only, gap-to-target reported in
CI) instead of the born-clean 80% bar — for Node (pnpm), JVM (Maven), Rust (Cargo, with a
committed `Cargo.lock`), Python (uv, with ruff/mypy/pytest-cov already dev dependencies) and
Go; npm/yarn, Gradle and Poetry stop with what a migration would involve — and **release management** (a stack-detected
`.release-it.json` — bumper targets its actual version files, git-tag-based, paired with
commit-lint; skipped if the project already has a release tool). Adoption also records a
**default rigor tier** in `.forge/adoption.json` — the brownfield equivalent of a scaffold's
manifest rigor, so features resolve a project default (not always `production`). Adoption adds
files, never rewrites code. It's **incremental** — re-run `/wellforge:adopt` on an already-adopted project
to add a layer you skipped (it detects `.forge/adoption.json`, offers only the missing layers,
and merges the record); the core is never regenerated. `/wellforge:upgrade` remains
scaffold-only (no template ancestry to re-apply).

## 5. Quality gates

Objective, central, enforceable. CI is the enforcement point; thresholds live in the
reusable workflows' `env` blocks and change **only via PR** to this repo:

| Check | Node (`quality-node.yml`) | JVM (`quality-jvm.yml`) | Rust (`quality-rust.yml`) | Python (`quality-python.yml`) | Go (`quality-go.yml`) |
|---|---|---|---|---|---|
| Lint | `pnpm run lint`, zero warnings | ktlint | rustfmt `--check` + clippy, warnings are errors | ruff check + format check | gofmt + goimports + golangci-lint (both build tags), `go mod tidy -diff` |
| Types | `pnpm run typecheck` | Kotlin compiler | the compiler (clippy + tests) | mypy strict + django-stubs | the compiler |
| Coverage | Vitest lines ≥ 80% / branches ≥ 70% (CLI-enforced — project config can't weaken it) | JaCoCo lines ≥ 80% (branches reported) | cargo-llvm-cov lines ≥ 80% (`main.rs` excluded) | pytest-cov lines ≥ 80% | `go test -race` statements ≥ 80% (`package main` + generated code excluded) |
| Dependency audit | `pnpm audit --audit-level high` + lockfile required | osv-scanner | cargo-deny advisories (RustSec) + `Cargo.lock` required | pip-audit (production deps, hashes) + `uv.lock` required | govulncheck (reachable vulnerabilities only) + `go.sum` required; `sqlc diff` keeps generated queries in step |
| SAST | semgrep: WellForge rules + p/typescript | semgrep: WellForge rules + p/kotlin | semgrep: WellForge rules + p/rust (a small ruleset; clippy carries more) | semgrep: WellForge rules + p/python + p/django | semgrep: WellForge rules + p/golang |
| Mutation (`quality-mutation.yml`) | Stryker on the PR's changed files; ≥ 60% on changed lines at `production` | PIT on the PR's changed classes; same threshold, Kotlin null checks excluded | cargo-mutants on the PR's changed functions; same threshold, mutants that do not compile excluded | mutmut on the PR's changed functions; same threshold — routes stay thin, since mutmut skips decorated functions | gremlins on the PR's changed Go files; same threshold — generated code and `package main` excluded |

- **Conventional Commits gate** — generated `quality.yml` also calls `commit-lint.yml`,
  which validates every PR commit against `type(scope)!: description`. CI is the
  enforcement point; a local `commit-msg` hook gives fast feedback. Shared validator
  (`gates/scripts/check-commit-msg.py`); the dev agents already commit in this format.
- **Release management** — that enforced commit history is also the release engine.
  `/wellforge:release` (and `mise run release`) run **release-it** with
  `@release-it/conventional-changelog` (computes the semver bump + writes `CHANGELOG.md` from
  the commits) and `@release-it/bumper` (syncs the per-service version files; the JVM preset
  bumps `pom.xml` via a Maven hook). Every scaffold ships `.release-it.json` pre-wired:
  dry-run preview → confirm → version bump, `CHANGELOG.md`, `chore(release)` commit, `vX.Y.Z`
  tag, and a GitHub Release with generated notes — one reviewable, revertable release.
  What is specific to one project lives in its own **`RELEASING.md`**: checks before, steps
  after the tag (deploy, publish, announce), and rules — owned by the team, never
  overwritten by `copier update`, created by the scaffold or by `/wellforge:adopt`, and
  loaded by `/wellforge:release` in every supported harness. It can tighten the procedure,
  never loosen it; a step that is just a command is pointed at a release-it hook, where it
  runs for everyone who releases.
- Projects call the workflows pinned to a `gates-v*` tag — a threshold bump propagates
  by a one-line ref bump, no re-scaffold.
- Fresh scaffolds don't fail their own gate: modules under 50 lines skip coverage
  enforcement *with a visible CI notice*.
- Locally, plugin hooks run the same project tasks (lint/typecheck/compile) for fast
  feedback; the QE agent runs the full gate set and reports numbers.
- **Mutation testing** — `quality-mutation.yml` mutates the source files a PR changed and
  reports which changes to the code no test noticed — the half of test quality coverage
  cannot see (a fresh scaffold's backend, whose one test checks only the HTTP status: 11 of
  108 mutants caught). One annotation per file, every undetected mutant in the job summary.
  At `production` the score on the **lines the PR added or modified** must reach 60%
  (provisional until the pilot calibrates it); `mvp` and full runs are advisory. Vitest
  packages run Stryker; Maven packages (Kotlin or Java) run PIT, with Kotlin's
  compiler-inserted null checks counted apart so they never read as missing tests; Cargo
  packages run cargo-mutants; uv packages run mutmut; Go modules run gremlins.
  In-session, QE runs the same script on what a feature changed, writes the test that fails
  on each surviving mutant an AC covers, accepts the rest with a reason, and leaves
  `specs/NNN-slug/mutation.json` for the evaluator's `test_quality` score.
- **UI slop check (advisory)** — `ui-slop.yml` scans the UI files a PR changes for the
  tells of a generated interface: off-grid spacing (`mt-[13px]`), hue gradients, glows,
  gradient text, emoji icons, hype copy, 800–900 weights, tracked uppercase labels, idle
  `animate-pulse`, `transition-all`. Twenty signs, each with its fix
  (`config/slop-signs.yml`), shown as warnings on the diff and a summary table — never a red
  build, since every sign has a legitimate use somewhere; a deliberate one is kept with a
  `slop-ok: <reason>` comment. The same scanner (`scripts/slop-check.py`) is what the
  designer and frontend-dev run in-session, the evidence for the eval's `ui_craft`
  dimension, and the first step of the **redesign** pipeline.

**Eval gate (LM-judge).** Tests + the gates above cover the *deterministic* half. The
**eval** covers what only judgment can: spec fidelity, test *quality* (not just pass),
idiomatic code free of "looks-right" failures, trajectory, and — for UI features —
**design fidelity** (a conditional rubric dimension, scored only when `design.md` exists:
are the flows/states/a11y complete and did the build honor them; the total re-normalises
when it doesn't apply). `/wellforge:eval <feature>` spawns the `evaluator` LM-judge, which
scores against the central rubric (`gates/configs/eval-rubric.yml`: weighted dimensions,
per-dimension floors, pass ≥ 80) and writes a verdict to `specs/NNN/eval-report.md`. A **passing eval is the gate into
`done`** — QE alone isn't enough ("set the bar at the eval, not the demo"). An unmet AC
fails regardless of the total (floor rule). Also available as an opt-in CI gate
(`quality-eval.yml@gates-v2`, needs `ANTHROPIC_API_KEY`) — note that pinned tag still carries
the `default-v1` rubric (pre-`design_fidelity`); bump the `gates-ref` to pick up the current
rubric. The in-session evaluator always reads the repo's current rubric (`default-v4`: a
conditional `ui_craft` dimension, scored from `slop-check` whenever the feature's diff touches UI
files, and QE's mutation report as the measured evidence for `test_quality`). The rubric is central and
PR-governed like every threshold; per-feature `eval.md` may raise floors, never lower.

**Model routing (economics).** Agents don't all run the frontier model. A central
PR-governed policy (`config/model-routing.yml`) assigns each agent a tier — **frontier**
(opus) for the highest judgment (architect, the LM-judge evaluator), **mid** (sonnet) for
structured writing and implementation (PO, designer, FE/BE dev, devops, QE), and **cheap**
(haiku) for genuinely mechanical surfaces — today `adr-writer` and `scout` (the read-only
code map the architect verifies instead of re-reading files), each a recorded trial with
its revert criterion in the policy file. This drives OpEx down without lowering
quality where it counts — the paper's "intelligent model routing." A drift guard
(`check-routing.py`) keeps each agent's frontmatter in sync with the policy; tiers are
calibrated by the pilot (too cheap causes rework loops — the OpEx trap). Security reviews
escalate to frontier for regulated projects. A complex feature escalates through the
**advisor** first, where the tool has one: the dev agents stay on mid and consult a frontier
advisor at decision points (`claude --advisor opus`); re-running them at frontier is the
fallback. Each advisor call re-reads the whole transcript. `run-report.py` prices a
subagent's advisor tokens at the advisor's rate and lists the advised agents under
`--rework`. A main-loop advisor shows only in `/usage`.

**Observability (run traces).** Every multi-agent run (`implement`/`orchestrate`/`eval`)
writes an auditable trace to `.forge/runs/<run_id>.json` — which agents ran, for which
tasks, their outcomes, drift events, and verdicts. A `SubagentStop` hook adds best-effort
token telemetry; `run-report.py` joins them and estimates cost from a central price table.
`/wellforge:status` surfaces recent runs + cost; the `evaluator` reads traces for real
**trajectory** evidence (closing the eval harness's blind spot). The audit trail (who/what/
verdict/drift) is exact; the cost layer is an estimate, honestly labelled — unless the
developer turns on Claude Code's OpenTelemetry export (a user-settings block): then a local
sink records Claude Code's own per-request cost, and `run-report.py` reports **measured**
cost per run — main loop and cache included, subagents joined on `agent_id` — and budgets
compare against it.

**Durable run state (WF-007).** The run trace above is written once, at the end, from prose.
`wellforge-plugin/scripts/forgerun/` (a standard-library Python package) and its thin CLI
`forge-run.py` add the operational form: one local SQLite store per repository, at
`<git-common-dir>/wellforge/run-state/runstate.sqlite3` (a private `0700` directory; the `wellforge/` parent is shared with the stop hook and left alone; a database at the earlier path is refused as `store_relocated`), shared by every worktree and never committed (a
repository with no git uses `.forge/state/`, which excludes itself). A run is opened on a compiled
workflow plan; its tasks are claimed under **renewable, fenced leases** (holder, token, expiry
checked together in the mutation's own transaction); runtime events are keyed by
(`execution_id`, `seq`), state-changing calls by a caller-supplied `request_id`, external effects by
an `effect_id` with the intent recorded before the effect. After a crash or an expired lease,
`recover` asks a caller-supplied session probe and effect verifier and resolves **only on an
observation**: whatever cannot be verified goes to `needs_human`, and a person decides with
`resolve` — making a task ready only from `needs_human`, naming the open attempt and every effect; from `recovery_required` only ending it, administratively, which leaves attempts and effects unresolved and recorded; only while its run is open (a closed run resolves nothing). A waiting run is closed administratively only over terminal, never-started (abandoned as `abandoned_unstarted`) or ready tasks (listed with their attempt history, unchanged), and never as `completed`. Every table can be rebuilt from the append-only journal (`replay --verify`); JSONL and
the `wellforge-run/v3` trace are deterministic **exports**, never read back as state; old v1-v3
traces are imported read-only with their original bytes and nothing reconstructed. Crash and
concurrency behaviour is tested with real process kills at named points and real concurrent
processes. Limits, stated plainly: fencing protects store operations, not files, branches or
services (that is WF-008); effects are recorded at-most-once, never claimed exactly-once; the store
is not tamper-proof audit storage (WF-010 owns authorization); no scheduling, dispatching or
retrying happens (WF-009). Schema v3 (WF-009 T1, additive) adds the store side the runner will use: the run request, task specs and acyclic edges with a `ready_tasks` query, revision-bound approvals (`approval_stale`, `approval_conflict`), budgets, attempt deadlines, append-only usage snapshots and node journal, deliveries and a compare-and-set run head, plus three guarded moves - `requeue` (failed to ready, only with every attempt terminal, no unresolved effect or obligation and attempts left), `cancel_queued` and `reopen_run` (recovery_required to open, only once reconciled; `resolve` never does it); a v2 client refuses a v3 store. **Nothing existing changes:** the commands, hooks and `.forge/runs/`
traces behave as before and no command writes to the store yet. It needs a Python whose linked
SQLite is **3.51.3 or later** (macOS system and distro Pythons are refused with
`sqlite_unsupported`; managed Python 3.12-3.14 links 3.54.1), and local disk only. Decisions:
`docs/adr/20261206-*.md` (four ADRs); phase record: `docs/plans/PLAN.md` Phase 55. It ships to the
Codex, Copilot and OpenCode layers beside the other scripts.

**Worker isolation (WF-008).** WF-007's fencing protects store operations only; this is the layer
that stops a stale or hostile worker from touching files, branches, credentials and services.
`wellforge-plugin/scripts/forgeworker/` (standard library only) and its thin CLI `forge-worker.py`
(`check`, `doctor`, `run`, `cleanup`, `cancel`, `reconcile`, `inspect`, `runtime register|retire|cleanup`, `image verify`, `node provision|reprovision`; every command is one library call, output
is one JSON object, exit 0/1/2/3) add two execution backends: **`container`**, over a stdlib Docker
Engine API client whose endpoint is verified on the connection actually used (socket chain, identity
across the connect, kernel peer credentials against a recorded allowlist), and **`host`**, for trusted
development only with no isolation claim, which needs no Docker runtime, socket or image (a
trusted-development node with no runtime registered runs, cancels, cleans up and reconciles it). A container worker gets a private run-owned volume
provisioned from one authorized commit (no bind mount, no worktree, no `.git` of yours), a fixed worker
profile verified from inside the container (non-root, no capabilities, read-only root, resource
limits), the `none` or `run-local` (pod) network policy, and nothing inherited from your environment;
credentials reach it only as named grants resolved from `env` or `fd` and written once to the image
bootstrap's stdin. Its outputs return through a bytes-only helper, a client tar policy and a quarantine
repository seeded from the source: nothing is merged, pushed or checked out. Every Docker mutation is
journaled before it is sent, under a per-attempt lock and seal; a lost reply is settled by nonce
adoption, a same-name tombstone and barriers (a reboot, or a dead controller plus the epoch canary
exiting 255), never by elapsed time. Resources a run created are **obligations** in a WF-007 schema-v2
store (database triggers hold against the released v1 client), released only on verified state.
Cancellation is staged (request, SIGTERM, grace, SIGKILL, verification) and removal waits for verified
termination. Guarantees are a matrix of enforced, not-enforced and unavailable cells; an unavailable
request is refused before anything is created. **Limits, stated plainly:** the container guarantees hold
only on an *autonomous* node profile (`node.json`), which WF-008B provisions: WF-008 checks and fails
closed, it installs nothing. Docker Desktop is development-only. On macOS a `host` run ends
`termination_unverified` (and blocks release) except across a reboot. Credential grants are accepted
only under enforced `none`/`run-local`, so a cloud-connected harness (model-API egress) is unavailable
until WF-008C; WF-008 revokes no credential, worker-output redaction is best effort, and volumes are
monitored, not capped. A rootful Linux Docker socket (`root:docker` 0660) is accepted only for a
trusted group recorded in the node's endpoint policy, whose members are root-equivalent (the rootful
profile is for a dedicated host); persistent socket provisioning for rootless and Lima is WF-008B. The
closure checks are misconfiguration detection rooted in a protected installation that does not exist
until WF-008B; block-level clones of a node and store rollbacks that include the runs root are
undetected. Verification so far: library suites against a fake Engine API server, real `git` and real
processes; the real-Docker suite passed 193/0 in both mandatory Linux CI jobs (CI run 48285329759:
rootless dockerd on Docker 29.10.1, rootful dockerd on Docker 28.0.4 through the trusted group; exit-255 hard-stop
mapping observed on both) and 193/0 on a macOS Lima rootless instance. Docker Desktop (development-only) and local
Docker-in-Docker runs are stand-ins, not CI; there is no macOS CI run and none covers WF-008B provisioning. The Lima
checklist is run per release. **Nothing existing changes:** no command,
hook or trace uses it, and the new store contract (schema v2) only adds to WF-007. Decisions:
`docs/adr/20261207-*.md` (seven, rewritten to the code) and `docs/adr/20261209-*.md` (eight); phase
record: `docs/plans/PLAN.md` Phase 56.

**Headless runner and minimal scheduler (WF-009, trusted development only).**
`wellforge-plugin/scripts/forgesched/` (standard library only) and its CLI `forge-sched.py` (`serve`,
`submit`, `status`, `list`, `cancel`, `approve`, `reject`, `reconcile`, `ping`, `doctor`) execute an
authorized run request with nobody at a terminal. `serve` is a foreground process the operator starts
under their own uid on a `trusted_development` node (the WF-008A `runner` session; it refuses an
autonomous node and never daemonizes); it takes an exclusive lock on its state dir, so a second
`serve` is refused `scheduler_active`. Requests (`wellforge-run-request/1`, unknown fields refused)
arrive over a local socket whose caller is the kernel peer uid, mapped to `operator`/`approver` roles
in `operators.json`; the command set is closed and nothing in a request executes. At submit, before any
model call, the runner checks the profile (`native` only where `native_assessment` allows it, never at
critical risk), binds the compiled plan, refuses a plan step the adapter cannot execute
(`plan_not_executable`, never a silent skip) and checks adapter readiness. It then dispatches tasks
deterministically under node and run bounds, dependency edges, footprint exclusion, approvals bound to
run, request digest, gate, scope and revision, budgets checked before each dispatch (reported `soft`,
since the harness checks its cap after each turn) and absolute deadlines that survive a restart. Each
attempt is a WF-008A `run_attempt`; retries happen only after a verified termination with every effect
known, and anything uncertain goes to `needs_human`. Deliveries are built by git plumbing in a fresh
temporary git dir (never the worker's `.git`) and published as `refs/heads/wf/<run>` in the runner's
own `repo.git`; a review's tree changes are discarded. Usage is stored as cumulative snapshots per
(session, model), with estimates and actual spend kept apart, and each attempt writes one summary fact
with no transcript text. Execution adapters: `fake` (tests only, refused in `runner.json`) and
`claude-code` (`native-execute`, `native-review`; official login into a dedicated config dir that
WellForge never reads). **Limits, stated plainly:** any process running as the operator's uid, host
workers included, can reach the gateway and write the store and `repo.git`, approvals included
(on a WF-008B Linux node the scheduler runs as the separate service identity instead); on macOS the host backend cannot verify termination, so a host attempt ends
`needs_human`; a CLI-started runner cannot run container attempts until WF-008B provisioning; the
`full` profile is verified with the fake harness only; the real Claude Code adapter is verified only by
an opt-in live test (`scripts/tests/forgesched-live.test.py`, `WF009_LIVE=1`), never in CI; Codex
execution is unverified (WF-005C). Verification: unit, gateway, policy and mutation suites, and an
end-to-end scenario suite on the real `serve`, socket, store, `run_attempt` and git with the fake
harness (host backend locally, host and container in the Linux CI job). **Configuration and platform boundaries
(2026-12-12).** The `claude-code` adapter loads no repository-controlled Claude Code settings: every attempt
(execute, review, resume) passes `--setting-sources user`, so only the dedicated config dir's settings and the
adapter's own overrides apply. A CI job runs the pinned CLI 2.1.334 against a fake API in a hostile repository and
shows the old `project` source letting the repository run its key helper, redirect the endpoint, override the model
and, in a trusted workspace, give the reviewer Bash, and the new source letting it do none of these. AGENTS.md and
CLAUDE.md are read as instructions. Readiness refuses a CLI missing a required control, accepts only the
subscription login (`authMethod: claude.ai`), and refuses the login mode on macOS (the login sits in the Keychain;
deferred, Linux is the supported live platform). A `native` request on the container backend is refused at submit
(`verification_unavailable`, `native_history_unavailable`) before the base is fetched, unless the node runs WF-008C's
trusted history verifier (the published verifier image, configured on the node), which then decides every
history-dependent check; without it the scenario suite reports native scenarios on that backend as not applicable,
never as passed. Decisions:
`docs/adr/20261211-trusted-runner-session.md`, `docs/adr/20261211-runner-delivery-snapshot.md`; phase
record: `docs/plans/PLAN.md` Phase 58.
**Node deployment (WF-008B).** WF-008 checks a node; this is the code that builds one, on
a single Linux host. **Platform support** (scope amendment 2026-12-12, decision A19):

| Platform | Autonomous node | Trusted development |
|---|---|---|
| Linux (systemd, rootless Docker) | supported (the milestone target) | supported |
| macOS (Apple silicon) | deferred: outstanding, its real-host acceptance failed | supported |

One table (`forgeworker/support.py`) refuses every autonomous entry point on macOS (`forge-node`
plan/install/register-runtime/image/credential/proof, the root bootstrap and launcher, the node service and
WF-008A `check_invocation`), with no flag or variable to re-enable it; `doctor`, `verify` and `uninstall`
still work there. On Linux the service checks the kernel credentials of itself and of every runtime
process (uids, gids, supplementary groups, capabilities, user-namespace maps against the account's
subordinate ranges) before it reports ready, because systemd's `SupplementaryGroups=` does not remove the
groups the account database gives; an unexpected group or process refuses (A20). `wellforge-plugin/scripts/forgenode/` (standard library only)
and its CLI `forge-node.py` (same `-I -S` first stage as `forge-worker.py`): `stage` builds a deterministic
release bundle from committed sources and pinned upstream artifacts (standalone Python, Lima), whose
digest must equal the one CI publishes for the same commit; `plan` prints the privileged commands and
install steps and performs nothing; `install` (root, from a copy verified with system binaries) creates
the service identity and ops group, the protected trees, `deployment.json` and the launchd/systemd
definitions; `verify` and `doctor` are read-only (`doctor` reports readiness, boot-recovery class and
the limits below); `uninstall` keeps state unless `--purge-state`; `credential set|remove|status` stores
a slot (`ANTHROPIC_API_KEY` is the reference; personal OAuth tokens are refused) from a pipe or a no-echo
prompt, never argv, in the macOS System Keychain or a systemd encrypted credential. On macOS a root
`bootstrap` hands the slots to the `service` over a pipe and drops privileges; the service holds them in
memory, verifies the WF-008A closure and node, waits (bounded) for its runtime and writes a status file.
A permanent refusal exits 0 with `phase: refused`, a transient failure 75, so a service manager never
restarts a refusal in a loop. **Limits, stated plainly:** native macOS autonomous deployment is
deferred — on the real Mac the Lima launcher held the identity boundary but the VM's Apple-launched XPC
service kept the account's directory groups, so that acceptance failed and stays recorded as failed; the
macOS code (launcher, bootstrap, Keychain) is kept but gated off, and Keychain caller isolation was never
proven. Follow-ups, not started: a QEMU/HVF identity feasibility experiment and a Linux guest on a Mac as
an externally managed node. No cloud-connected execution (WF-008C). **Scheduler (T12, WF-009 integrated).**
The service's target is `scheduler`: WF-009's scheduler in the `scheduler` session, as the service identity, with
the serving sequence `forge-sched.py serve` uses (`forgesched/serve.py`: recovery and reconcile before the gateway
and any dispatch). The A20 kernel-credential check runs again before every dispatch; a refusal dispatches nothing
more and ends in `phase: refused`. The gateway is `/run/wellforge/sched.sock` (service-owned, group
`wellforge-ops`, 0660, owner/group/mode/inode checked at bind and before every connection); the ops group grants the
connection only, and the kernel peer uid must be listed in the root-owned `/etc/wellforge/operators.json` (`uid` +
`roles`). Operators use `forge-sched.py ... --socket`. What a node can dispatch is its production wiring (WF-008C,
below); restart-when-idle and upgrade draining stay manual. There is no
published worker image to pull by digest yet. The runtime shares the service identity (D1): a VM or
rootlesskit escape is a control-plane compromise, a residual stated in the ADR and by `doctor`. FileVault
is never changed. **Nothing existing changes:** it is opt-in and run by an administrator. Decision:
`docs/adr/20261211-node-deployment-and-credential-bootstrap.md`; spec
`specs/20261211-autonomous-deployment/`.

**Controlled egress (WF-008C, in progress: not done).** A new network policy, `controlled-egress`, for a
cloud-connected harness that needs its model API. The worker stays in the WF-008A pod (loopback only, no
interface); a trusted forwarder in the pod hands bytes over a private Unix socket to a per-run CONNECT relay,
the only component with an external interface, on its own run bridge. The relay allows exactly the hosts of a
named profile from the node's protected catalogue (`/etc/wellforge/egress.json`, root-owned 0644, read and never written by the service): exact FQDNs,
port 443, the TLS ClientHello SNI equal to the CONNECT host (missing SNI and ECH refused), one resolution, and
a connection only to global addresses. It runs on a separate verified enforcement image, whose identity the library pins, with a hard lifetime.
The policy is authorized by a trusted component: on an autonomous node, an attempt that uses controlled egress or receives a credential needs its own root-owned authorization record (`forge-node authorize-attempt`). The record binds the exact request, procedure and attempt number, the profile's policy digest, the worker and enforcement image Ids, and the grants. It expires within 24 hours and is consumed once, in the same store transaction that binds it to the attempt. A replay, another attempt (execute and review never share one), a mismatch or an expired record is refused before any credential is read and verified from inside the run's own pod before any service, worker
or credential exists; losing the relay cancels the run, it never falls back: the attempt ends `cancelled`, never
`ok`, with error `egress_enforcement_lost` (also when the loss happens in the slice in which the worker exits),
the reason in the durable cancel ledger, and no retry of its own; an operator cancel keeps its own outcome. `allowlist` stays refused and
is never reinterpreted. **Limits:** only the connection target is authorized: data sent to an allowed host,
misuse of a granted credential and domain fronting through the HTTP `Host` header are not prevented, and
there is no TLS interception or DLP. **Also integrated on the WF-008C branch:**
- **Credential delivery.** An authorized grant reaches only the granted worker, over the bootstrap's stdin. A fixed probe checks its digest in the worker and prints only `match`, `mismatch` or `absent`.
- **API-key mode.** Claude Code has a distinct `api-key-container` mode: container backend, controlled egress, the pinned model only, no fallback. Its limits are required and measured on the pinned CLI: `--max-turns` per procedure (it bounds tool rounds; one response with parallel tool calls counts several, so model responses stay at or under the limit plus one) and a per-request output cap. It keeps the `--setting-sources user` / strict-MCP / no-hooks boundary.
- **Trusted history verifier** for isolated native runs. It is a pinned container with network `none` and no grants. It receives a data-only bundle and decides every history-dependent check. A repository's own scanner exclusions are reported as findings, never honoured. Workers stay at depth 1, with two exceptions, both grafted at their input with no walkable history: the container `verify` gate gets depth 2 (its review-evidence commit plus the reviewed head) so the recorded review can be matched to the revision it names, and a container review gets the run's base through the reviewed head (at most 32 commits; otherwise depth 1) so it can diff the delivered revision against the base it is asked about.
- **Runner preparation provenance for reviews.** The native review's objective names the runner's own preparation commit, taken from the run's accepted `prepare` delivery record and checked in the run repository: its input is the request's base, it is the only commit after the base, and it adds exactly the spec line `base: "<base>"` and nothing else. The review checks that commit and judges the implementation from it to the reviewed revision. A missing or invalid record exempts nothing (every change from the base is the implementation's), any implementation change to the spec stays the implementation's, and the gate and the trusted verifier decide independently of the review. Known limit: the deterministic gate guards the spec's authorization fields, not its prose, so an acceptance-criterion rewrite is caught by the review alone.
- **Native gate.** It runs from a pinned runtime inside the worker image, in a fresh gate container. The runtime's digest must match the build provenance and the control plane's own copy. Its delegated `prepare` treats the history checks (secret scan, linear history, commit lint) as the verifier's: their tools live in the verifier image, not the worker's, so their absence in the worker never makes prepare not-ready. On the host, prepare still requires them.
- **Images.** Built and published to private GHCR for linux/arm64 by a dedicated workflow, and pulled by platform-manifest digest (`forge-node image pull --kind`).
- **Harness image, derived on the node.** No image carrying Claude Code is ever published. `forge-node image derive-harness --harness claude-code` (root) downloads the official release's `manifest.json`, its signature and the linux-arm64 binary outside any container, verifies the signing key's fingerprint, the signature (gpg), the manifest and the binary against a pinned lock, then builds the image as the service identity `FROM` the exact published worker: the binary unmodified at `/usr/local/bin/claude`, `DISABLE_AUTOUPDATER` and `DISABLE_UPDATES` set, and a protected provenance record with the harness version and digests. It never pushes, saves, exports or tags the image, and the `api-key-container` mode runs only this image.
- **Node hardening.** The node unit is sandboxed.
- **Production wiring of the node's scheduler.** The node service builds every capability the scheduler needs from
  root-owned deployment state and its own protected records, and injects it: the registered runtime, the release's
  published worker and history-verifier images (checked against their protected records), the derived harness image,
  the controlled-egress probe, the credential vault, the attempt-authorization reader and the execution adapters
  (`/etc/wellforge/adapters.json`, `forge-node adapters set`). A missing or invalid piece refuses only its own
  capability, never falls back, and is reported with its fix in the service log, the status file and `forge-node doctor`
  (`capability:<name>` checks). Production adapter: Claude Code in its `api-key-container` mode on the derived image.
- **Synthetic acceptance adapter.** Shipped in the release, offered only on a node installed with
  `--acceptance-profile synthetic` (doctor then reports the profile first). It replaces only the model: it writes a
  configured deliverable, answers the review, runs the in-worker credential digest probe and optionally an egress probe;
  submit, A1 authorization, grants, container, egress, gates and state are the production ones, and it never reaches a
  provider. A production node refuses it at start and at every submit; the in-process test double stays refused.
- **Credential removal keeps the node up.** On Linux the unit loads the credentials directory as a whole, so
  `credential remove` and a restart leave the service `ready`: the slot is named missing (status, log, doctor) and only
  the attempts that need it are refused `credential_unavailable`.

**Pending:**
- the integration CI;
- the credential-free run on a protected Linux guest;
- the mandatory real-harness run.

Native runs on the container backend stay refused until the history scenarios pass end to end. The statement above
stands: a cloud-connected harness is unavailable until WF-008C is done. Decision:
`docs/adr/20261211-controlled-egress-relay.md`; spec `specs/20261211-controlled-egress/`.

## 6. Project lifecycle

Generated projects are not snapshots — they follow the template:

- `.forge/manifest.json` + `.copier-answers.yml` record template, version, and answers.
- **`/wellforge:upgrade`** (per project, inside the harness — distinct from `wellforge
  update`, which updates the machine and touches no project): pre-flight (clean tree,
  plan-of-record with the template changelog and the template + plugin migrations in
  between) → `copier update --skip-answered --conflict inline` → raise-only `gates_ref`
  bump offered → `TEMPLATE-MIGRATIONS` / `PLUGIN-MIGRATIONS` entries applied (automatic) or
  offered (human) → AI conflict resolution (default stance: *keep project behavior, adopt
  template structure*; genuinely ambiguous → ask) → manifest stamped → gates verify → one
  revertable commit. Run it after a plugin-only release too: migrations ride the plugin.
- **Migrations**: mechanical version-boundary steps live in `copier.yml` `_migrations`;
  judgment calls are the upgrade command's job.
- **Releases**: repo-wide `vX.Y.Z` tags (patch cosmetic / minor additive / major needs
  migration). The `gates-v*` series is independent — gate bumps are never bundled into
  template upgrades. WellForge cuts each of its four series with
  `mise run release:<plugin|template|gates|cli>`: it bumps every place a version lives,
  refuses a release with no migration note (or, for gates, with nothing a project pins
  changed), proves the bumped tree, and tags one series per commit. What a release candidate
  must show before its tag is the [release checklist](RELEASING.md), pinned to the code by
  `scripts/tests/releasing-doc.test.py`.
- **Fleet visibility**: `scripts/fleet-status.sh <org>` prints every generated project
  with its template version vs the latest release.

The loop is checked on every commit (`scripts/tests/upgrade.test.sh`, the CI job "every preset
upgrades from the last release"). Each of the six presets, plus one project in a subdirectory,
is generated at the last released template, gets a committed team edit, and is brought to the
tree under test with `copier update`. It must end with no conflict, the edit kept, and every
other file byte-identical to a fresh render of that tree. `--plant` proves the comparison
fails when a render depends on where it runs. `--from vX.Y.Z` runs the same check from any
older release (v1.0.0 passes too).

- **`--dry-run`** on `upgrade`, `promote`, `adopt` and `release`: the plan of record —
  every file that would change, the exact commands, what is **irreversible**, and what the
  preview honestly **cannot** predict (copier's `--pretend` doesn't resolve conflicts; a
  promotion can't know whether the eval will pass). It writes nothing and spawns no agents.
- **Three terminal statuses, one guarded command.** `/wellforge:done` closes a feature that
  met its gate; `--superseded-by <NNN-slug>` retires one another spec took over;
  `--archive "<reason>"` retires one that was deliberately stopped (reason required). No
  other command may write a terminal status, so the gate cannot be routed around.

## 7. Operability

- **`/wellforge:doctor`** — the health check: toolchain, declared MCP servers, hooks whose
  scripts exist and are executable, both drift guards, project shape and template drift,
  git policy config. Every FAIL carries its fix command; `--tests` additionally runs the
  plugin's own regression matrices (guards, Stop hook, cost attribution). Read-only by
  rule, and it never reports a check it couldn't make — live MCP connections are shown as
  *declared*, with `/mcp` named as what actually proves them. It closes with the command
  index, so it doubles as `help`. It also prints the **unattended verdict** from
  `guard-preflight.sh --unattended`: "an unattended launch on this machine would be
  allowed/refused, because …". On Codex (2.84.1) the preflight checks the guards the Codex
  runtime itself reports enabled and trusted for the project (`codex app-server` →
  `hooks/list`), from the plugin or the project, and refuses unattended when a security
  guard is not delivered, the runtime cannot be asked, or the done gate's `forge-state.py`
  does not resolve and verify.
- **Guards that degrade instead of failing open** (plugin 2.78.0) — the security guards
  (`pre-bash-guard`, `pre-file-guard`, and the done gate in `post-spec-guard`) used to let a
  call through when they could not read their input (no `jq`, a malformed payload, no
  pyyaml/uv). Now: `jq` missing but `python3` present → the same rules through `python3`;
  no parser at all → **ask** you per call when interactive, **deny** when unattended (and on
  Codex, which cannot ask), with a reason that names the missing prerequisite, the install
  command and "restart". A valid payload whose covered
  tool lacks its required field (`command` for Bash, `file_path` for Read/Write/Edit/MultiEdit,
  `notebook_path` for NotebookEdit; absent, empty or not a string) degrades the same way; Grep
  without `path` and uncovered tools stay allowed. Each tool is checked on its own field, never on another one the payload carries. *Unattended* = `WELLFORGE_UNATTENDED=1`, `CI=true` (or `CI=1`), or a
  `permission_mode` of `dontAsk` / `bypassPermissions` (`auto` stays interactive). A
  launcher runs `wellforge-plugin/scripts/guard-preflight.sh --unattended` before `claude -p`
  and stops on exit 1 (a SessionStart hook cannot refuse a session; it reports). Recovery:
  install the prerequisite, then restart the session. The operator's override, `WELLFORGE_ALLOW_DEGRADED=1`,
  is unsafe and announced on every call it lets through ([SECURITY.md](../SECURITY.md)).
- **Drift guards in CI** — `check-routing.py` (agent models match the routing policy),
  `check-docs.py` (the README lists every command, skill and MCP server; AGENTS.md's quoted
  version matches `plugin.json`; skill descriptions stay under the loader's limit; no
  dangling `[[wiki-link]]`), and `rubric-sync` (the plugin's eval-rubric mirror is
  byte-identical to the central one). Each exists because the corresponding failure is
  silent — a command nobody can find, a cost estimate that still prints a number.
- **User-only commands** — `release`, `new`, `upgrade`, `promote`, `adopt`,
  `extract-template` and `terse-compress` do something hard to undo, so Claude may suggest
  them but only you start them (`disable-model-invocation`).
- **Lean sessions** — the plugin starts two MCP servers (`playwright`, `context-hub`); GitHub
  is reached through the `gh` CLI. The prompt evals that cover the plugin run with-plugin
  only, four at a time and cost-capped, and can be targeted at what changed
  (`--eval-case`); a stale eval run is reported at a plugin tag, not used to block it.
- **Portable conventions** — `git-policy`, `quality-gates` and `template-contract` ship as
  skills, not just repo files, so an agent working inside a *generated* project can load
  the rules it is being held to.

---

## See also

- [Installation](INSTALLATION.md) — set up WellForge on your machine
- [Quick start](QUICKSTART.md) — greenfield project in ~30 minutes
- [PLAN.md](plans/PLAN.md) — build phases, status, honest deviations
- [Multi-tool support](plans/MULTI-TOOL-SUPPORT.md) — run WellForge on Codex, OpenCode or GitHub Copilot (VS Code) via generated [adapters](../adapters/); on Codex also as a native plugin (`wellforge-codex-plugin/`, then `$wf-setup` per project — [install](INSTALLATION.md#6-other-ai-tools))
- [Harness capability matrix](HARNESS-CAPABILITIES.md) — what each tool does natively, what WellForge adds, what is partial, unsupported or unknown, declared or verified; generated from the [harness contract](../adapters/contract/CONTRACT.md) and checked in CI
- [Release checklist](RELEASING.md) · [Pilot evidence](pilot/EVIDENCE.md) — what the pilot proved (feature flows, negative gate cases, upgrades) and what it did not
- [Template contract](../templates/_shared/CONTRACT.md) · [Gates policy](../gates/README.md)
