---
id: 20261130
slug: monorepo-subdir
status: done
approved: 2026-11-30
done: 2026-12-01
rigor: production
created: 2026-11-30
---

# Generate WellForge projects into a subdirectory of a repository

## Problem

A WellForge project works only at the root of its own repository. Copier renders into any
directory, but three parts of every preset assume the project *is* the repository root, and
in a subdirectory they fail without an error:

- **CI never runs.** `quality.yml` and `heartbeat.yml` are rendered into
  `<project>/.github/workflows/`; GitHub reads workflows only from the repository root's
  `.github/workflows/`, so no gate runs, and the `working-directory` values they carry
  (`backend`, `frontend`, `infra`, `.`) are relative to the wrong directory anyway.
- **Releases collide.** Every preset tags `v${version}`; two projects in one repository
  claim the same tags.
- **Databases collide.** `.wellforge/worktree-id.sh` derives the isolation identity from
  `git rev-parse --show-toplevel`, so two database projects in one checkout get the same
  identity, and both use host port 5432 in the primary tree.

Teams keep several services in one repository, and the pilot the owner asked for
(`wellforge-pilots`: one service per preset plus an adopted project, in one repository)
cannot be built faithfully until this works. Found by the pilot, not hypothetical.

## User stories

### US-1: CI runs for a project generated in a subdirectory
As a developer generating a WellForge project into `services/<name>/` of an existing
repository, I want its quality gates to run in that repository's GitHub Actions, so that the
project is gated exactly as a root-level one is.

**Acceptance criteria:**
- AC-1.1: Given a repository with a project generated at `services/api/` and pushed to
  GitHub, when a commit changes a file under `services/api/`, then a workflow run starts that
  calls the same gates the root-level preset calls, each against the paths under
  `services/api/`, and its result is reported on the commit.
- AC-1.2: Given the same repository, when a commit changes only files outside
  `services/api/`, other than that project's own workflow file at the repository root, then
  that project's quality workflow does not run.
- AC-1.3: Given two projects generated at `services/a/` and `services/b/` of one repository,
  then the repository root holds one quality workflow per project, with distinct file names
  and distinct workflow names, and neither project's files were overwritten by the other's
  generation.
- AC-1.4: Given a project generated at the repository root with the same answers as today,
  then the rendered files are identical to today's render, byte for byte (no change for
  existing and new root-level projects) — except the two answer records,
  `.copier-answers.yml` and `.forge/manifest.json`, which also record the new answer
  (`repo_path: .`) and the template version. *(Amended at planning, 2026-11-30: copier records
  every answer, and the template contract requires the manifest to, so the strict reading
  could not hold.)*
- AC-1.5: Given the tier-independent gates (linear history, commit messages, security floor),
  when several projects share a repository, then each still runs on every push to the
  repository, at least once — none is lost because no project's paths matched.
- AC-1.6: Given two projects in one repository, then every check a project's quality
  workflow reports on a commit has a name no other project's workflow reports, so branch
  protection can require one project's checks without another project's result satisfying
  them. *(Added during implementation, 2026-11-30: GitHub names a check after its job, not
  its workflow, so distinct workflow names (AC-1.3) were not enough — two presets with a
  `backend (JVM)` job reported two checks of that name.)*
- AC-1.7: Given two projects in one repository with heartbeats, then each project's
  scheduled heartbeat and template-drift issues carry a label of their own, so a green run of
  one project neither updates nor closes the issue another project's failing run opened.
  *(Added after the eval, 2026-12-01: both heartbeats used the shared default labels
  `heartbeat` and `template-drift`, so one project's green run closed another's finding.)*

### US-2: Projects in one repository release independently
As a maintainer of a repository with several WellForge projects, I want to release one
project without touching the others, so that their versions and changelogs stay their own.

**Acceptance criteria:**
- AC-2.1: Given two projects in one repository, when `mise run release` runs in
  `services/a/`, then the created tag names project `a` (it cannot be mistaken for a tag of
  `b`), and `b`'s next release computes its version from `b`'s own previous tag only.
- AC-2.2: Given commits touching only `services/b/`, when project `a` is released, then `a`'s
  `CHANGELOG.md` lists none of them.
- AC-2.3: Given a project generated at the repository root, then its release still tags
  `v<version>` as today.

### US-3: Database projects in one checkout do not collide
As a developer running two database projects of one repository at the same time, I want each
to get its own database, host port and compose project, so that one never drops or migrates
the other's data.

**Acceptance criteria:**
- AC-3.1: Given two database projects in one checkout (primary tree), when both run
  `mise run wt:info`, then their database names and compose project names are pairwise
  different, and so are their host ports except for a hash collision (1 in 1,000 per pair,
  documented with its remedy, `WF_DB_BASE_PORT`). *(Amended after the eval, 2026-12-01: the
  port is base + hash mod 1000, so "always different" could not be promised; plan.md's Risks
  already said so.)*
- AC-3.2: Given a linked git worktree of that repository, then each project's identity there
  differs from its identity in the primary tree and from the other project's in both trees.
- AC-3.3: Given a database project generated at the repository root, then `wt:info` resolves
  exactly the values it resolves today (an existing project's dev database is not orphaned).
- AC-3.4: Given either project, `mise run db:guard` refuses the other project's database.

### US-4: Upgrades and the plugin work per project
As a developer, I want `/wellforge:upgrade` and the spec-driven commands to treat each project
in the repository as its own project, so that one project's state never leaks into another's.

**Acceptance criteria:**
- AC-4.1: Given a project in `services/a/`, when `copier update` (or `/wellforge:upgrade`)
  runs in that directory, then only files of that project and its own root-level CI files
  change.
- AC-4.2: Given a spec edited in `services/a/specs/` and a `tasks.md` edited only in
  `services/b/specs/`, when the session stops, then the drift check still reports project
  `a`'s drift (a task list in another project does not satisfy it).
- AC-4.3: Given a session opened in `services/a/`, then the session-start context, the done
  gate and `/wellforge:status` read `services/a/specs/` and `services/a/.forge/`.

## Non-goals

- Monorepo build orchestration (nx, Turborepo, a root task that builds every project): each
  project keeps its own `mise.toml`; aggregating them is a separate feature.
- Moving an existing root-level project into a subdirectory: possible by hand, not automated
  here.
- `/wellforge:adopt` of an existing monorepo: adopt stays per repository root for now.
- Non-GitHub CI providers: `ci: none` keeps working in a subdirectory; GitLab and others are
  out of scope, as they are at the root.

## Constraints

- **No hidden answers** (`templates/_shared/CONTRACT.md`): where the project sits inside the
  repository must be a recorded copier answer, not something derived at copy time — copier
  does not persist hidden answers, and `copier update` would conflict on every run.
- **Copier writes only under its destination.** Files that must live at the repository root
  (the per-project workflow) cannot simply be rendered from a template rooted in
  `services/a/`; how they are produced and kept current by `copier update` is the main design
  question for the plan.
- **Gates are referenced, never copied**, and every rendered workflow keeps calling them
  pinned to `gates-v*`.
- Lands as a template **minor** release (additive; root-level renders unchanged), with a
  `TEMPLATE-MIGRATIONS.md` entry; plugin changes (US-4) as a plugin minor.

## Open questions

Each has a proposed answer; approving the spec accepts the proposals unless amended.

- [ ] Where is the subdirectory recorded? — proposed: a new common copier question,
      `repo_path` (default `.` = the root, today's behaviour), the project's path relative to
      the repository root. — owner: user
- [ ] Release tag format for a subdirectory project? — proposed: `<project_slug>-v<version>`
      (e.g. `api-v1.2.0`); root-level projects keep `v<version>`. — owner: user
- [ ] Is a session opened at the repository root (not in a project) supported? — proposed:
      no, not in this feature: the commands work when the session is opened in the project's
      directory, and the docs say so; root-level multi-project sessions are a follow-up. —
      owner: user
