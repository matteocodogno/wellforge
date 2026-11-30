## QE verdict: PASS        (measured at 70382c3, rigor production, full mode; working tree carries uncommitted docs/TEMPLATE-MIGRATIONS.md and wellforge-plugin/PLUGIN-MIGRATIONS.md edits that are not this feature's)

Nothing blocked: every check ran locally or was read from live GitHub state.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| AC coverage | 15/15 | 15/15, each with an executed check (map below) | ✓ |
| `scripts/check-root-render.sh` | root render unchanged vs v1.0.0 | exit 0. Presets other than spring-kotlin-react and hono-react: identical to v1.0.0. Those two differ and the differences are declared by 70382c3 (`Root-Render: changed`, ts-stack-migration "React frontends on ESLint 10"), which is not this feature. See note 1 | ✓ |
| `check-subdir-render.py` | 0 failures | 7 renders, 0 failures | ✓ |
| `subdir-changes.test.py` | all pass | 10/0 | ✓ |
| `subdir-release.test.sh` | all pass | 10/0 | ✓ |
| `subdir-isolation.test.sh` | all pass | 14/0 | ✓ |
| `subdir-update.test.sh` | all pass | 7/0 | ✓ |
| `stop-verify.test.sh` | all pass | 66/0 | ✓ |
| `post-spec-guard.test.sh` | all pass | 49/0 | ✓ |
| `session-start.test.sh` | all pass | 37/0 | ✓ |
| `post-test-silencer-guard.test.sh` | all pass | 41/0 | ✓ |
| `forge-state.test.py` | all pass | 139/0 | ✓ |
| `check-docs.py` | consistent | consistent, plugin 2.76.0 | ✓ |
| Live pilot (AC-1.1, 1.2, 1.5, 4.1) | green, others' gate jobs skipped | wellforge-pilots run ecdcf34 touched only `services/storefront`; storefront's gate jobs ran green. In run 46526682248 (inventory) `changes in services/inventory`, commit-lint, linear history and secret scan succeeded, and `service (Python)` and `service mutation testing` were `skipped`. 7 project workflows, all success | ✓ |
| CI on main, feature jobs (root-render-unchanged, subdir-render, subdir-release, subdir-isolation x6, tier-independent-gates renders) | green | all success on e265b29 | ✓ |
| CI on main, whole run | green | e265b29 and 71878ce FAILED: job "mutation gate runs on a scaffold (rust-axum)": `mise install` fails on `github:taiki-e/cargo-llvm-cov@0.9.2` ("lockfile entry ... on linux-x64 locks ..."). Not a feature job; see Defects 1 | note |
| Mutation testing | n/a | Not applicable to this shell/Python tooling in the gate's sense; the tests above are the executable checks. Not blocked | n/a |
| Lint (shellcheck) | clean | shellcheck not installed here, not run | n/a |
| Coverage | n/a | no line-coverage tool for the shell/Python tooling; AC-to-test mapping is the measure | n/a |

### AC map (evidence I ran or read)
- AC-1.1: check-subdir-render.py (prefixed `working-directory`s exist, YAML valid); live pilot, storefront run calls the same gate jobs as the root preset, result on the commit.
- AC-1.2: subdir-changes.test.py (only-other-project gives false, own file or own workflow file gives true); live pilot, inventory gate jobs skipped on a storefront-only push.
- AC-1.3: check-subdir-render.py and subdir-update.test.sh (two projects in one repo, distinct workflow files and names, the second copy leaves the first untouched); pilot has 7 distinct workflows.
- AC-1.4: check-root-render.sh (identical or declared; the only differences are from an unrelated declared commit, note 1).
- AC-1.5: subdir-changes.test.py (floor jobs carry no `needs: changes`; new branch or unknown base gives true); pilot floor jobs ran when gate jobs were skipped.
- AC-1.6: check-subdir-render.py (no two quality job names collide; the pilot's check names carry ` · <slug>`).
- AC-2.1, AC-2.2, AC-2.3: subdir-release.test.sh (10 checks: `<slug>-v` tag from own previous tag, changelog scoped, root keeps `v`).
- AC-3.1, AC-3.2, AC-3.3: subdir-isolation.test.sh (name, port and compose project pairwise different across primary and linked trees; root gives the plain name, port 5432, slug compose project).
- AC-3.4: subdir-isolation.test.sh ("db:guard of a refuses b's database", accepts its own).
- AC-4.1: subdir-update.test.sh (copier update of one project leaves the other untouched); live pilot upgrade commit ecdcf34 changed only `services/storefront` (the commit's own workflow file counts as the project's CI).
- AC-4.2: stop-verify.test.sh (66 checks incl. spec change in A plus tasks change in B blocks; session in a subdirectory detects drift).
- AC-4.3: session-start, post-spec-guard, post-test-silencer-guard and forge-state tests with `CLAUDE_PROJECT_DIR` set to a subdirectory project. `/wellforge:status` reads forge-state.py; the done gate's commands are prose in `commands/*.md`, covered only through forge-state, not by an executable test of the command text (note 2).

Notes
1. The check-root-render pass at HEAD is weaker evidence for AC-1.4 than at a feature-only commit, because two presets' diffs are masked by the other feature's trailer. I read that the listed diffs are in React frontend files (ESLint 10) and none touch the subdirectory machinery; the feature's own CI job `root-level renders unchanged` was green at the feature's last commit 9c14be2 and later, before the declaration landed.
2. AC-4.3 "done gate" has no executable check of its own beyond the shared state reader. Low risk; not a defect.

Defects: none against the spec.
Out-of-scope finding (main health, not the feature): main CI is red since 71878ce on the rust-axum mutation scaffold (cargo-llvm-cov lockfile entry for linux-x64). It began after the feature landed, has an independent cause (a mise lockfile entry in the rust-axum preset), and does not touch the subdirectory jobs. The caller's "CI on main is green" is true only up to cafc1e2. It should be fixed or triaged before the feature's release is called done.
Blocked: none.
Environment faults: none (`warning: templates not found in ~/.git-template` in two test logs is harmless noise).
Tests added: none (every AC already has an executed check).
owasp-reviewer: not required. The feature adds no auth, upload or new dependencies; the only input handling is the `repo_path` validator, which the T1 check covers (`../x`, `/x`, `x/`, `X` refused).

## DECISIONS
- Kept PASS despite red main CI, because the failing job is a root rust-axum scaffold lockfile problem that started after the feature; flagged to the caller as an out-of-scope finding.
- Accepted check-root-render's "declared" exit as AC-1.4 evidence, with the weakness recorded in note 1.
- Mutation testing recorded as n/a (shell/Python tooling), not blocked.

---

## Re-verification after the eval fix round (2026-12-01)

## QE verdict: PASS        (measured at 3865e60, tree clean, nothing of mine committed)

Environment: `PATH=…/wellforge-monorepo/.venv/bin` (copier + pyyaml), run in the worktree. Nothing blocked.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-subdir-render.py` | exit 0 | exit 0: 7 renders, 0 failures, label-uniqueness check included, 7 refusals ok (.git, .github/x, services/.hidden, ../x, quote, uppercase, subdir on gates-v19) | ✓ |
| AC-1.7 rendered by me | distinct labels per project | python-django `a` + go-service `b` into one repo at gates-v22: heartbeat-a.yml `issue-label: heartbeat-a`, title "Heartbeat · a …", template-drift job `issue-label: template-drift-a`; heartbeat-b.yml uses `-b`. No collision | ✓ |
| gates-v21 render | no template-drift `issue-label` (input absent before v22) | heartbeat-c.yml has only `issue-label: heartbeat-c`; no template-drift label | ✓ |
| template-drift.yml `issue-label` input | declared in both triggers, used in both places | declared under `workflow_call` (l.26) and `workflow_dispatch` (l.54), default `template-drift`; used by the issue job (l.171) and by the failed-run annotator via `LABEL` (l.192, l.200) | ✓ |
| Root render, 4 presets | identical to v1.0.0 | go-service, rust-axum, python-django, pulumi-gcp-ts: every variant (default, spike, mvp, db=none, heartbeat=false) "identical to v1.0.0" | ✓ |
| Root render, hono-react and spring-kotlin-react | declared differences only | differ only by 4a0eb7e `Root-Render: changed`: eslint 10, vitest configs, `import.meta.dirname`, backend logger, in `backend/` and `frontend/`; no `.github` or heartbeat file in either diff | ✓ (declared) |
| `scripts/tests/subdir-*` | all pass | changes 10/0, isolation 14/0, release 10/0, update 7/0 | ✓ |
| Hook suites | all pass | stop-verify 66/0, session-start 37/0, post-spec-guard 49/0, post-test-silencer-guard 41/0 | ✓ |
| `forge-state.test.py` | all pass | 139/0 | ✓ |
| `check-docs.py` | consistent | consistent, plugin 2.76.0 | ✓ |
| Port wording | no "never share a port" | FEATURES.md l.260, TEMPLATE-MIGRATIONS.md and worktree-isolation SKILL.md l.89 say a 1-in-1,000 collision per pair and name `WF_DB_BASE_PORT` in the project's local mise file. The formula (base + hash mod 1000) matches `worktree-id.sh` in the templates | ✓ |

### AC results
- AC-1.1, 1.2, 1.3, 1.4 (declared), 1.5, 1.6: ✓. Evidence from the 70382c3 pass stands; check-subdir-render, subdir-changes, subdir-update and the root renders re-ran green at 3865e60.
- AC-1.7: ✓. I rendered two projects into one repository and read both heartbeats (above). The label-collision assertion in check-subdir-render.py is the standing test (the commit reports 12 failures before the fix, 0 after; I did not revert the fix to see it red).
- AC-2.1, 2.2, 2.3: ✓ subdir-release 10/0.
- AC-3.1 to 3.4: ✓ subdir-isolation 14/0.
- AC-4.1: ✓ subdir-update 7/0. AC-4.2: ✓ stop-verify 66/0. AC-4.3: ✓ session-start, post-spec-guard, post-test-silencer-guard and forge-state suites green (the done-gate command text still has no test of its own, as before).

### Findings
Defects: none.
Spec note (not a defect; spec edits are not mine): the docs now say ports can collide 1 time in 1,000. If AC-3.x wording still says two projects always get different ports, the owner should reword it; the isolation test only exercises a pair that happens not to collide.
Not run: CI on the fix commit (not pushed, so there is no run to read). The earlier red main CI (rust-axum cargo-llvm-cov lockfile) is out of scope and not touched by this commit.
Environment faults: none (`templates not found in ~/.git-template` is noise).
Tests added: none. The fix round's own tests (label collision and 7 refusals in check-subdir-render.py) cover AC-1.7 and the validator; they run in the existing `subdir-render` CI job (not verified on a run).
owasp-reviewer: not required; the `repo_path` tightening reduces input surface.

## DECISIONS
- PASS at 3865e60: every check I could run executed and passed; the open items are the unpushed CI run and the AC-3 wording note.
- Treated the hono-react and spring-kotlin-react root differences as acceptable: they come from declared commit 4a0eb7e and touch no workflow or heartbeat file.
- Did not revert the fix to watch the new label check go red; relied on the commit's reported 12-to-0 and my own render showing distinct labels.
