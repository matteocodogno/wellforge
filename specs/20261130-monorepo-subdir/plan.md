---
spec: 20261130
status: approved
approved: 2026-11-30
---

# Plan: Generate WellForge projects into a subdirectory of a repository

## Architecture

**The copier destination becomes the repository root, and the project lives under a
templated top-level directory.** Every preset's tree moves from `templates/<p>/template/` to
`templates/<p>/template/{{ repo_path }}/`, except the CI workflows, which stay at the
template root under `.github/workflows/`. Copier writes only under its destination, so this is
the one layout in which a single `copier copy` / `copier update` produces both the project
and its root-level workflow, and keeps both current.

Prototyped before planning (a toy template, copier 9.19.1, 2026-11-30):

- `repo_path: "."` renders exactly the paths of today's root-level project; `services/api`
  renders a nested directory.
- Two projects in one repository: each keeps its own answers file
  (`--answers-file services/api/.copier-answers.yml`); the root workflow file is named per
  project; the second `copier copy` touches none of the first project's files.
- `copier update --answers-file services/api/.copier-answers.yml` after a new template tag
  updates that project and its root workflow, leaves the other project (and its `_commit`)
  untouched, and turns a team's local edit into an inline conflict — the case
  `/wellforge:upgrade` already resolves.

Components touched:

1. **`copier.yml`** — a new common question `repo_path` (type str, default `"."`; validator:
   relative, no `..`, no leading `/`, no trailing `/`, lowercase path segments). Recorded in
   `.copier-answers.yml` and `.forge/manifest.json` like every common answer (CONTRACT: no
   hidden answers).
2. **Every preset** — `git mv` of the whole tree under `{{ repo_path }}/`; workflows stay at
   the root with a templated file name:
   `{% if repo_path == '.' %}quality.yml{% else %}quality-{{ project_slug }}.yml{% endif %}`
   (same for `heartbeat`). Root-level renders are byte-identical by construction; the CI
   proves it (Test strategy).
3. **Rendered workflows, subdirectory case only** (the `.` case keeps today's text):
   - every `working-directory:` and gate input path gets the `{{ repo_path }}/` prefix
     (`manifest-path` of `template-drift`, `env-file`, `compose-file`);
   - path scoping without losing the floor (AC-1.2 + AC-1.5): no workflow-level `paths:`
     filter. A first job, `changes`, compares the event's base and head with plain `git diff
     --name-only` (no third-party action) and outputs `project=true` when anything under
     `{{ repo_path }}/` or the workflow file itself changed — and on a new branch or an
     unknown base, so a doubt runs the gates rather than skips them. The project's gate jobs
     carry `needs: changes` and `if: needs.changes.outputs.project == 'true'`; the three
     tier-independent jobs (linear history, commit messages, security floor) do not, so they
     run on every push, once per project workflow — at least once, as AC-1.5 asks;
   - the workflow `name:` carries the slug (`Quality · <slug>`) so two projects' workflows are
     distinguishable (AC-1.3);
   - the heartbeat's `report` job passes `issue-label: heartbeat-<slug>` and a per-project
     `issue-title`; template-drift passes `issue-label: template-drift-<slug>`, an input
     `template-drift.yml` gains in gates-v22 (rendered only when `gates_ref` ≥ v22). Without
     them every project shared one deduplicated issue, and one project's green run closed
     another's finding (AC-1.7, added after the eval 2026-12-01);
   - every job `name:` of the quality workflow carries it too (`backend (JVM) · <slug>`),
     because a check is named after its job — for a reusable-workflow call, `<caller job
     name> / <called job name>` — never after its workflow (AC-1.6, added in implementation
     2026-11-30). The `.` case keeps today's names, so existing branch-protection rules
     still match.
4. **`.release-it.json` → `.release-it.json.jinja`**, subdirectory case: `tagName`
   `<project_slug>-v${version}`, `git.tagMatch` `<project_slug>-v*` (the previous tag is the
   project's own — AC-2.1), and the conventional-changelog plugin limited to the project's
   path (`gitRawCommitsOpts.path` = `.`, release-it runs in the project directory) and its tag
   prefix (AC-2.2). Root case unchanged (`v${version}`, AC-2.3).
5. **`.wellforge/worktree-id.sh`** (five presets with a database) — the identity becomes the
   checkout path **plus** the project's path inside it, read at run time with
   `git rev-parse --show-prefix` from the project directory (it stays right if a project is
   moved). The file becomes `worktree-id.sh.jinja` and the subdirectory logic renders only
   when `repo_path != '.'`, so a root project's script stays byte-identical (AC-1.4, AC-3.3).
   In a subdirectory project the primary tree also gets a derived port
   (`base + hash(path + prefix) mod 1000`); its database name and compose project stay the
   plain slug, which already differs per project (AC-3.1); linked worktrees add a suffix from
   the same hash (AC-3.2). The linked-worktree test runs `git rev-parse` from the checkout's
   top: from a subdirectory git prints `--git-dir` absolute and `--git-common-dir` relative,
   and the primary tree read as linked (found in T6, amended 2026-11-30). `db-guard.sh` is
   unchanged — it already compares against `WF_DB_NAME` (AC-3.4).
6. **Plugin — `stop-verify.sh`** (AC-4.2, and a bug it uncovered):
   - drift is matched **per feature**: a changed `spec.md`/`plan.md` is satisfied only by a
     change to `tasks.md` in the same feature directory. Today any `tasks.md` anywhere
     suppresses the block — wrong in a single project too;
   - paths from `git diff --name-only` are relative to the repository root, and the hook
     resolved them against `$PROJECT_DIR`. In a session opened in `services/a/` the hook
     looked for `services/a/services/a/specs/…`, found nothing and **never blocked** — drift
     silently off for every subdirectory project. The hook takes its changed paths with
     `git diff --relative` (relative to the project and limited to it), which fixes the
     drift check and the two compile checks that resolve paths the same way; a change in
     another project of the repository is that project's session's concern (amended in T7,
     2026-11-30 — the plan first said "resolve against the toplevel").
7. **Plugin — `session-start.sh`, `post-spec-guard.sh`, `forge-state.py`, `/wellforge:status`,
   `/wellforge:done`** (AC-4.3): they read `$CLAUDE_PROJECT_DIR/specs` and `.forge`, which
   is the project directory when the session is opened there (open question 3, accepted).
   Each gets a test in a subdirectory project; any that derives a path from the git root is
   fixed the same way as `stop-verify.sh`.
8. **Plugin — `/wellforge:new`** asks where the project goes when the target is inside an
   existing git repository and passes `--data repo_path=… --answers-file
   <repo_path>/.copier-answers.yml` with the repository root as destination;
   **`/wellforge:upgrade`** runs `copier update --answers-file <repo_path>/.copier-answers.yml`
   from the repository root when the manifest's `repo_path` is not `.`.
9. **Gates — the toolchain from the project's directory (`gates-v20`).** *(Added during
   implementation, 2026-11-30 — the plan said no gate change was needed; that was wrong.)*
   Every gate installs its toolchain with `jdx/mise-action` and no `working_directory`, so it
   reads the repository root's `mise.toml`. A subdirectory project's root has none: the gate
   would run without its `pnpm`/`cargo`/`go`. Each gate passes its own `working-directory`
   input to mise-action (`working_directory:`); mise then reads that directory's config and
   its parents' — for a root-level project the same tools as before plus, for
   `backend`/`frontend`, that service's own config. Released as `gates-v20`; `copier.yml`
   refuses `repo_path != "."` with an older `gates_ref`, as it refuses `go-service` before
   v19.
10. **Known limitation, documented, not built:** Claude Code reads `.worktreeinclude` at the
   repository root, so a subdirectory project's env carry-in list would have to be merged
   into a root file shared by every project. The rendered `.worktreeinclude` stays in the
   project; the docs say to copy its lines to the root one. (Not an AC.)

## Data model

No database. The data model is the copier answer set:

| Answer | Type | Default | Where recorded |
|---|---|---|---|
| `repo_path` | str | `.` | `.copier-answers.yml`, `.forge/manifest.json` (`answers.repo_path`) |

The manifest schema gains `repo_path`; readers treat a missing key as `.` (every project
generated before this release).

## API contracts

The "API" is the set of files a render produces. For answers `preset=P, project_slug=S`:

| `repo_path` | Project files | Workflows | Answers file | Release tag |
|---|---|---|---|---|
| `.` | `./…` (as today) | `.github/workflows/quality.yml`, `heartbeat.yml` | `.copier-answers.yml` | `v<version>` |
| `services/S` | `services/S/…` | `.github/workflows/quality-S.yml`, `heartbeat-S.yml` | `services/S/.copier-answers.yml` | `S-v<version>` |

Commands: create — `copier copy --trust <src> <repo-root> --data preset=P --data
repo_path=services/S --answers-file services/S/.copier-answers.yml`; upgrade — `copier update
--trust --answers-file services/S/.copier-answers.yml` from the repository root.

## Test strategy

| AC | Test | Level |
|---|---|---|
| AC-1.4, AC-2.3, AC-3.3 | ci.yml `root-render-unchanged`: render every preset at `repo_path=.` from HEAD and from the last template tag with the same answers; the diff is empty except, in `.copier-answers.yml` and `.forge/manifest.json` only, the added `repo_path: .` and the template version (`_commit`, `version`) — any other changed line fails the job. A later template change that MEANS to change root renders declares it with a `Root-Render: changed` commit trailer since the tag: the diff is then reported, not failed (amended in T10, 2026-11-30 — without it the job would block every future template change) | CI, every push |
| AC-1.6 | `check-subdir-render.py`: across all renders in one repository, no two quality jobs share a `name:` | CI (`subdir-render`) |
| AC-1.1, AC-1.3 | ci.yml `subdir-render`: render two presets into `services/a` and `services/b` of one repo; assert the file layout, two distinct workflow files and names, every `working-directory` prefixed and existing, valid YAML | CI |
| AC-1.1 (live) | the B-01 pilot repository `wellforge-pilots`: a real push shows the subdirectory project's gates running | pilot (manual, recorded in PLAN) |
| AC-1.2, AC-1.5 | the `changes` job's script extracted and driven with synthetic diffs (only-other-project, own files, workflow file, new branch) — the `evals-preflight.test.py` pattern | unit (`scripts/tests/`) |
| AC-2.1, AC-2.2 | a temp git repo with two subdirectory projects: release-it `--dry-run` in each after commits to both; assert tag name, previous tag and changelog contents | integration (needs Node; local + a CI job) |
| AC-3.1–3.4 | extend ci.yml `worktree-isolation` with two database projects in one repo + a linked worktree; pairwise-distinct names/ports/compose projects; `db:guard` refuses the other's database | CI |
| AC-4.1 | the prototype's update scenario on real presets: new local tag, `copier update` of one subdirectory project, the other untouched | CI (`subdir-render`) |
| AC-4.2 | `stop-verify.test.sh`: spec change in project A + tasks change in project B → blocked; session opened in the subdirectory → drift detected (today: silently not) | unit |
| AC-4.3 | `session-start`, `post-spec-guard`, `forge-state` tests run with `CLAUDE_PROJECT_DIR` = a subdirectory project | unit |

`check-all.sh --preset P` gains `--repo-path services/x` so the local full check can run the
subdirectory render too.

## Risks

- **Moving every template file** (`git mv` into `{{ repo_path }}/`) is a large diff for a
  small idea. Mitigated by the byte-identical root-render check, which compares against the
  last released tag rather than trusting the move.
- **copier edge cases**: `_skip_if_exists` (`RELEASING.md`) and `_exclude` patterns are
  relative to the destination; they need the `{{ repo_path }}/` prefix or a glob. Verified in
  `subdir-render`.
- **Existing projects' `copier update`** across this release: the template paths change but
  the rendered paths do not; copier diffs renders, so no conflicts are expected. Proven by
  the `root-render-unchanged` job and by one real update of a v0.17.0 scaffold to HEAD.
- **Hash collisions** for the primary-tree port of subdirectory projects (1 in 1,000 per
  pair). Accepted, documented: `WF_DB_BASE_PORT` in `.mise.local.toml` resolves one.
- **`changes` job semantics** on force-pushes and tag pushes: unknown base → run everything.
- **Root-level projects after `gates-v20`**: mise-action now also reads `backend/`,
  `frontend/`, `infra/` configs. Those pin the same tools as the root (the presets' rule), so
  no new tool is expected; proven by the existing `generated-gates` and mutation self-test jobs
  running against the new gates on every push.

## Security

Security-sensitive: **NO** for the application surface (no auth, PII, uploads or external
calls). One point to review: the rendered `changes` job runs `git diff` on event-supplied
SHAs — they are used as arguments, never interpolated into a shell string (the
`github.event.*` values go through `env:`), the same injection rule the existing gates follow.
