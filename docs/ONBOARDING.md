# Onboarding a team onto WellForge

For a team starting to use WellForge: what the lead sets up once, what every developer does
on day one, and one feature walked from idea to "done". [QUICKSTART](QUICKSTART.md) is the
solo version of the same path; [INSTALLATION](INSTALLATION.md) has the per-machine details.

Everything below was run end to end on the [B-01 pilot](https://github.com/matteocodogno/wellforge-pilots):
one repository holding a project for each of the six presets plus a hand-written project that
was adopted, every one of them green on its own gates in GitHub Actions. Numbers quoted here
(times, costs) were measured there.

## What changes for the team

- **Work starts from a spec, not a prompt.** A feature is `spec.md` (what and why) → `plan.md`
  (how) → `tasks.md`, with two human approvals at `production` rigor and one at `mvp`. Agents
  build from the approved files; when the code and the spec disagree, the spec is amended
  first (the "drift rule"), and the Stop hook enforces it.
- **CI gates are central and not negotiable locally.** Every project calls the same gate
  workflows, pinned to a `gates-vN` tag: lint, types, tests with 80% lines / 70% branches,
  SAST, dependency audit, secret scan, mutation testing on changed lines (60%), commit
  messages and linear history. A threshold changes by PR to the gates, for everyone, never in
  a project. A legacy project gets a measured, raise-only baseline instead.
- **"Done" is a gate.** `/wellforge:done` closes a feature only when its tier's evidence is in:
  tasks checked, QE PASS, and at `production` a security review and an LM-judge eval.

## The lead, once

1. **Decide where projects live.** A project can be its own repository or one of several in
   one repository (`services/<name>`); both are first-class. In a shared repository each
   project gets its own CI workflow at the root (`quality-<slug>.yml`, gates run only when its
   directory changes), its own release tags (`<slug>-v1.2.3`) and its own local database.
2. **Branch protection on `main`:** require linear history, and make each project's gate jobs
   required checks. A check is named after its job, so in a shared repository the names end
   in ` · <slug>` and never collide. Note that a project's gates are *skipped* (and count as
   passed) on a change that does not touch it: the green badge speaks for what changed.
3. **Pick the default rigor** per project: `production` for anything long-lived (default),
   `mvp` to validate an idea, `spike` for throwaway work. It is recorded in the project and a
   feature can override it; `/wellforge:promote` raises it later.
4. **Know the cost.** Measured on the pilot, main loop on Opus, agents on the routed models:
   a spike feature ≈ $0.50 and 1–2 minutes; an mvp feature ≈ $2.50–3.50 and ~12 minutes; a
   production feature (spec, plan, implementation, QE, security review, eval) ≈ $6 and ~25
   minutes. `config/rigor-budgets.yml` sets advisory ceilings at ~3× that;
   `/wellforge:triage` flags a feature over its ceiling. Measured cost needs the OTel opt-in
   (observability skill, "Measured cost") in each developer's user settings.

## Every developer, day one

1. Install: [INSTALLATION](INSTALLATION.md) — the plugin from the marketplace, `mise`, `uv`,
   `jq`. Then `/wellforge:doctor`: anything red there silently disables a guard (no `jq` means
   no secret or command guard; no python with pyyaml and no `uv` means no done gate), and the
   session start says so too.
2. Clone, and in each project directory: `mise trust && mise install && mise run install`.
   Run `mise run git-policy` once per clone (rebase, fast-forward only).
3. **Open Claude Code in the project's directory** — in a shared repository, `services/<name>`,
   not the repository root. Specs, run traces, hooks and the toolchain are per project.
4. Read the project's `AGENTS.md`. It is what the agents read too.

## A new project, an existing one, or one more in a shared repository

| You have | Run | What you get |
|---|---|---|
| an idea | `/wellforge:new <one line about it>` | interview → stack recommendation → scaffold → verified build → connections |
| an existing codebase | `/wellforge:adopt` | AI-readiness and the spec workflow first; gates (with a measured coverage baseline), release management, mise toolchain as layers, each its own decision |
| a repository with other projects | `/wellforge:new` from inside it | the project in a subdirectory, its CI at the root, scoped to its directory |

After `/wellforge:new`, commit the lockfiles the first install created (`chore: lock
dependencies`): the gates install frozen. After `/wellforge:adopt`, expect it to stop on
prerequisites it may not change in your build files (a missing `typecheck` script, a
coverage provider); add them in your own commit and run `/wellforge:adopt` again — it adds
only the layers still missing.

## One feature, idea to "done"

The pilot's production feature, on the adopted notes API: renaming a tag across all notes.

```
/wellforge:orchestrate Rename a tag across all notes: POST /tags/:from/rename …
```

1. **Spec (gate 1).** The product-owner agent writes `specs/<date>-<slug>/spec.md`: problem,
   stories, acceptance criteria you can test, non-goals, and open questions each with a
   recommendation. Read it; answer or accept the open questions; approve. Nothing is built
   before this.
2. **Plan (gate 2).** A scout maps the code, the architect writes `plan.md`: components,
   contracts, the AC-to-test mapping, risks, whether a security review is needed. The pilot's
   plan caught a bug before any code existed (a merge that would have deleted the tag when old
   and new names normalize equal) and wrote the test for it first. Approve.
3. **Build.** Tasks are derived; dev agents work test-first, in parallel worktrees where the
   tasks allow, each reporting the decisions it made for you (`decisions.md`) — defaults,
   assumptions, scope cuts. Read those: a decision you disagree with is drift, fixed in the
   spec, not quietly in the code.
4. **Verify.** QE runs the gates on the final commit, mutation testing on the changed lines
   (95% in the pilot), and probes the contract; checks that only CI runs (secret scan, SAST)
   are read from the CI run on that commit. A security review and the eval (scored against a
   rubric; 87/100 in the pilot) run at `production`.
5. **Close.** `/wellforge:done` verifies the gate and sets `status: done`. `/wellforge:status`
   shows where every feature stands and the exact next command.

Smaller things take less: `/wellforge:spike <goal>` builds straight from a short brief with
advisory gates (the pilot's `GET /version` took 75 seconds); `--mode mvp` keeps one approval.

## When something is red

- **A gate fails in CI.** It blocks at the project's rigor — read which job, reproduce it with
  the same `mise run` task locally. Never lower a threshold or skip a test to get green; the
  hooks refuse added `skip`/`only` markers. A legacy project ratchets: baselines only go up.
- **The Stop hook refuses to finish: drift.** A `spec.md` or `plan.md` changed and that
  feature's `tasks.md` did not. Run `/wellforge:tasks <slug>` (re-sync keeps checked tasks).
- **QE is BLOCKED, not FAIL.** Something could not be measured (a scanner not installed, no CI
  run for the commit yet). The report says what unblocks it; usually a push.
- **The dependency audit fails on a fresh project.** That is a template finding: report it.
  The pilot found and fixed two of these (Spring Boot's managed Tomcat; drizzle and zod in
  hono-react) — a gate that is born red is a bug in WellForge, not in your project.

## Keeping current

- `/wellforge:upgrade` brings a project to the current template, offers the newer gate pin,
  and applies the plugin's migration notes, as one reviewable commit. In a shared repository
  it runs from the root with the project's answers file — one project per commit.
- After an update that moves dependency pins, run the install and commit the lockfile.
- What changed and what a project must do: [TEMPLATE-MIGRATIONS](TEMPLATE-MIGRATIONS.md) and
  the plugin's `PLUGIN-MIGRATIONS.md`. Versioning across the series:
  [VERSIONING](VERSIONING.md).

## Where to look

- [FEATURES](FEATURES.md) — everything WellForge does, by pillar.
- `/wellforge:doctor` — the command index and the health of your setup.
- The [pilot repository](https://github.com/matteocodogno/wellforge-pilots) — six generated
  projects and one adopted one, their specs, run traces and CI, as a worked example.
