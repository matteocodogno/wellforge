---
spec: 20261130
generated: 2026-11-30
synced: 2026-12-01   # re-checked after the AC-3.1 wording amendment; still covered by T6
---

# Tasks: Generate WellForge projects into a subdirectory of a repository

- [x] T1: Add the `repo_path` common question and record it in every manifest — refs: US-1, AC-1.4, AC-4.1 — deps: none
  - touch: `copier.yml`, `templates/*/template/.forge/manifest.json.jinja`, `templates/_shared/CONTRACT.md`
  - done when: `copier copy --defaults` renders `repo_path: .` in `.copier-answers.yml` and the manifest; the validator refuses `../x`, `/x`, `x/`, `X`

- [x] T2: Move every preset's tree under `{{ repo_path }}/`, workflows stay at the root with per-project names — refs: US-1, AC-1.3, AC-1.4, AC-4.1 — deps: T1
  - touch: `templates/*/template/**`, `copier.yml` (`_skip_if_exists`)
  - done when: a render at `repo_path=.` lists the same paths as v0.17.0's; a render at `services/x` puts every project file under `services/x/` and the workflows at `.github/workflows/quality-<slug>.yml` / `heartbeat-<slug>.yml`

- [x] T12: Gates install the toolchain from their working directory (gates-v20); copier requires it for subdirectory projects — refs: US-1, AC-1.1 — deps: none
  - touch: `.github/workflows/quality-{node,jvm,rust,python,go,mutation}.yml`, `copier.yml` (validator), `gates/README.md`
  - done when: every gate's mise-action step carries `working_directory: <its working-directory input>`; `copier copy --data repo_path=services/x --data gates_ref=gates-v19` is refused; root-level projects' gates stay green in CI

- [x] T3: Rendered workflows for the subdirectory case — prefixed paths, the `changes` job, slugged names — refs: US-1, AC-1.1, AC-1.2, AC-1.3, AC-1.5 — deps: T2, T12
  - touch: `templates/*/template/{% if ci == 'github' %}.github{% endif %}/workflows/*`
  - done when: every `working-directory`/path input in a subdirectory render exists under the project; gate jobs need `changes`, the three floor jobs do not; the root render's workflow text is unchanged

- [x] T4: Test the `changes` job's decision on synthetic diffs — refs: AC-1.2, AC-1.5 — deps: T3
  - touch: `scripts/tests/subdir-changes.test.py`, `.github/workflows/ci.yml`
  - done when: only-other-project → false; own file → true; own workflow file → true; new branch / unknown base → true; the script tested is extracted from a render, not restated

- [x] T5: Per-project releases — tag, previous tag and changelog scoped to the project — refs: US-2, AC-2.1, AC-2.2, AC-2.3 — deps: T2
  - touch: `templates/*/template/{{ repo_path }}/.release-it.json*`, `scripts/tests/subdir-release.test.sh`, `.github/workflows/ci.yml`
  - done when: in a temp repo with two subdirectory projects, release-it `--dry-run` in each proposes `<slug>-v<next>` from its own last tag and a changelog with only its own commits; a root render keeps `v${version}`

- [x] T6: Worktree identity includes the project's path in the repository — refs: US-3, AC-3.1, AC-3.2, AC-3.3, AC-3.4 — deps: T2
  - touch: `templates/*/template/{{ repo_path }}/.wellforge/worktree-id.sh.jinja`, `.github/workflows/ci.yml` (`subdir-isolation`), `scripts/tests/subdir-isolation.test.sh`, `scripts/check-all.sh`
  - done when: two database projects in one primary tree and in one linked worktree resolve pairwise-distinct names, ports and compose projects; a root project resolves today's values; `db:guard` of one refuses the other's database

- [x] T7: Drift check per feature, with paths resolved from the repository root — refs: US-4, AC-4.2 — deps: none
  - touch: `wellforge-plugin/hooks/scripts/stop-verify.sh`, `wellforge-plugin/hooks/scripts/tests/stop-verify.test.sh`
  - done when: spec change in feature A + tasks change in feature B blocks; a session opened in a subdirectory project detects drift (red against today's hook)

- [x] T8: The plugin's per-project state works in a subdirectory session — refs: US-4, AC-4.3 — deps: T7
  - touch: `wellforge-plugin/hooks/scripts/tests/session-start.test.sh`, `wellforge-plugin/hooks/scripts/tests/post-spec-guard.test.sh`, `wellforge-plugin/scripts/tests/forge-state.test.py`, any of their scripts a test proves wrong (proved wrong and fixed: `forge-state.py`, `post-spec-guard.sh`, and `post-test-silencer-guard.sh` with its test — the same `HEAD:<path>` read from the repository root)
  - done when: with `CLAUDE_PROJECT_DIR` = a subdirectory project, session-start, the done gate and forge-state read that project's `specs/` and `.forge/`

- [x] T9: `/wellforge:new` and `/wellforge:upgrade` handle `repo_path` — refs: US-1, US-4, AC-4.1 — deps: T2
  - touch: `wellforge-plugin/commands/new.md`, `wellforge-plugin/commands/upgrade.md`, `wellforge-plugin/skills/template-contract/SKILL.md`
  - done when: both commands name the exact copier invocation for a subdirectory project (destination = repository root, `--answers-file <repo_path>/.copier-answers.yml`)

- [x] T13: Check names are per project — refs: AC-1.6 — deps: T3
  - touch: `templates/*/template/{% if ci == 'github' %}.github{% endif %}/workflows/{% if repo_path == '.' %}quality.yml{% else %}quality-{{ project_slug }}.yml{% endif %}.jinja`, `scripts/check-subdir-render.py`
  - done when: `check-subdir-render.py` fails when two projects' quality jobs share a `name:` (red before the change) and passes after; `check-root-render.sh` still reports every root render identical

- [x] T14: Eval fix round — per-project heartbeat issues, a tighter `repo_path`, tests of the refusals, honest port wording — refs: AC-1.7, AC-1.3, AC-3.1 — deps: T3, T6, T10
  - touch: `templates/*/template/{% if ci == 'github' %}.github{% endif %}/workflows/*heartbeat*.jinja`, `.github/workflows/template-drift.yml`, `copier.yml`, `scripts/check-subdir-render.py`, `docs/TEMPLATE-MIGRATIONS.md`, `wellforge-plugin/skills/worktree-isolation/SKILL.md`, `docs/FEATURES.md`
  - done when: check-subdir-render.py fails when two projects' heartbeat or template-drift labels collide (red before) and passes after; a render with `repo_path` `.git`, `.github`, a quote or `..`, and a subdirectory render on gates-v19, are refused by tests in check-subdir-render.py; the docs say the derived ports collide with probability 1/1000 per pair and how to separate them (`WF_DB_BASE_PORT`)

- [x] T10: CI proves both layouts — root render unchanged, two subdirectory projects, one real update — refs: AC-1.1, AC-1.3, AC-1.4, AC-1.6, AC-4.1 — deps: T3, T5, T6, T13
  - touch: `.github/workflows/ci.yml`, `scripts/check-all.sh`, `scripts/check-root-render.sh`, `scripts/tests/subdir-update.test.sh`
  - done when: `root-render-unchanged` diffs HEAD vs the last template tag for every preset (only the allowed answer-record lines differ); `subdir-render` renders two presets into one repo, checks layout, prefixed paths and YAML, and updates one from a local tag without touching the other; `check-all.sh --repo-path` runs a preset's tasks in a subdirectory

- [x] T11: Docs, README, site, migration notes — refs: US-1, US-2, US-3, US-4 — deps: T1–T10
  - touch: `docs/FEATURES.md`, `docs/QUICKSTART.md`, `README.md`, `site/index.html`, `templates/README.md`, `docs/TEMPLATE-MIGRATIONS.md`, `wellforge-plugin/PLUGIN-MIGRATIONS.md`, `docs/plans/PLAN.md`
  - done when: the subdirectory layout, the `.worktreeinclude` limitation and the upgrade command are documented; `check-docs.py` passes
