---
spec: 20261130
evaluated: 2026-12-01
rubric: default-v4
score: 80.0
verdict: PASS
---
# Eval report: Generate WellForge projects into a subdirectory of a repository

Rubric: `gates/configs/eval-rubric.yml` (`version: default-v4`), resolved at step 1 (the
wellforge repo itself). There is no `specs/20261130-monorepo-subdir/eval.md`, so no overrides.
Rigor: production. Evaluated at HEAD d10f3d1 (main, tag v1.1.0).

## History

- **Round 1 (at 70382c3): FAIL, 77.3.** No dimension below its floor, but the total was short.
  Code quality was 3 (shared heartbeat and template-drift issue labels across projects;
  `repo_path` accepted `.git` and `.github`; untested refusals; "never share a port" docs).
- **Round 2 (at 9438454): PASS, 80.0, conditional.** After the T14 fix round (3865e60) and the
  AC-3.1 amendment (19cc872). The pass required gates-v22 to be released and pinned:
  the template-drift half of AC-1.7 rendered only for `gates_ref` >= gates-v22, and at that point
  the tag did not exist and the default pin was gates-v21.
- **Round 3 (this report, at d10f3d1): PASS, 80.0, unconditional.** The release precondition is
  met. No dimension changes score, so the margin is still zero.

## What changed since round 2, and what I checked

| Commit | Change | Effect on this feature |
|---|---|---|
| 089ae7a | Validator message names the leading-dot rule. TEMPLATE-MIGRATIONS.md says the drift label needs gates-v22. PLAN.md no longer claims the features were closed. | Closes round 2's code nit, spec nit and trajectory item. |
| c386855 | The gates and ci.yml retry `mise install` 3 times. quality-go/-mutation/-node/-python/-rust set `install: false` and install in `inputs.working-directory`. | Keeps T12's "install from the working directory" contract. Outside the feature, otherwise. |
| 2e99bb5 | subdir-isolation.test.sh: on a WF_DB_PORT collision, re-read one colliding place with `WF_DB_BASE_PORT=7432` and require the four places to be distinct. | Test only. See test quality. |
| e0919e1 (tag gates-v22) | Release of the gates. | The tag contains the `issue-label` input. |
| db126db | `copier.yml` `gates_ref` default changed to `gates-v22`. | AC-1.7 holds for default answers. |
| d10f3d1 (tag v1.1.0) | `template_version` 1.1.0, AGENTS.md versions. | Release. |

### Verified myself (2026-12-01)

I used the worktree's `.venv` and installed nothing.

| Check | Result |
|---|---|
| `git ls-remote --tags origin` | `gates-v22` points to e0919e1 and `v1.1.0` points to d10f3d1. Both are published. |
| `git show gates-v22:.github/workflows/template-drift.yml` | `issue-label` is declared under `workflow_call` (:26) and `workflow_dispatch` (:54), and used in the report call (:171) and the failed-run annotator (:192, :200). security-floor.yml:101 retries the scanner download (`curl --retry 4 --retry-all-errors`). |
| Default subdirectory render: `copier copy --defaults --trust --vcs-ref HEAD --data preset=go-service --data repo_path=services/orders --data project_slug=orders --answers-file services/orders/.copier-answers.yml` into a fresh git repo | exit 0. `.github/workflows/heartbeat-orders.yml` has `issue-label: heartbeat-orders` (:34) and **`issue-label: template-drift-orders`** (:46). Every `uses:` in both workflows is pinned to **`@gates-v22`** (heartbeat-orders.yml:19, 30, 43; quality-orders.yml:22, 26, 33, 82, 97). The answers file records `_commit: v1.1.0`, `gates_ref: gates-v22` and `repo_path: services/orders`. |
| `scripts/check-subdir-render.py` | 7 renders, 0 failures, 7 refusals ok. Its label-uniqueness check is :173-183. |
| `scripts/tests/subdir-isolation.test.sh`, 3 runs | 14 passed, 0 failed each time. No run hit the collision branch, so the new 2e99bb5 code did not execute. |
| WF_DB_BASE_PORT remedy, rendered go-service `services/b` (mise 2026.2.21 locally) | Process env var `WF_DB_BASE_PORT=7432 mise env`: WF_DB_PORT changes from 5596 to 7596. **The documented form, `WF_DB_BASE_PORT` in `.mise.local.toml`** (TEMPLATE-MIGRATIONS.md:168, worktree-isolation SKILL.md:90): `mise run wt:info` reports 7596, but `mise env` and `mise exec` keep `WF_DB_PORT=5596`, so `DATABASE_URL` still points at port 5596. See Findings. |
| `gh run list --workflow ci.yml --branch main --limit 5` | All 5 succeeded, including d10f3d1 (46591729265), db126db (46590111608) and e0919e1 (46589500559). Run 46591729265 at HEAD: 55 jobs succeeded and 2 were skipped (the release guard and the optional prompt evals, as expected on a branch push). The successful jobs include `several projects in one repository (render + update)`, `root-level renders unchanged since the last template tag`, `per-project releases in one repository`, `per-worktree database isolation, two projects in one repository` and `plugin hooks`. |
| gates-v22 tag CI, run 46590033901 | `release guard (every job green on a release tag)`: success at 06:28:53Z. |
| v1.1.0 tag CI, run 46592261972 | **Still in progress** at the time of this eval: 54 jobs succeeded, 1 skipped, 1 running, and the release guard had not run yet. The `release` workflow already published the GitHub Release at 06:40:33Z. |
| wellforge-pilots | Its heartbeats still pin `@gates-v21` (e.g. heartbeat-catalog.yml:39, 48), and it has no heartbeat or drift labels yet. AC-1.7 has not been observed on a live run. |

QE: the last QE verdict is PASS at 3865e60 (`qe-report.md`, re-verification section). It is not
BLOCKED. QE was not re-run after 2e99bb5 or c386855. CI at HEAD covers both commits.
Security: PASS per round 2. Nothing since then touches the feature's attack surface.

### Conditional dimensions

- `design_fidelity`: **N/A**, because there is no `design.md`.
- `ui_craft`: **applies**, because the feature diff touches `site/index.html` (9c14be2). No UI
  file has changed since.

The weight pool is 110.

## Scores

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | All 16 ACs are met. AC-1.7 now holds for default answers: my render shows `template-drift-orders` and `@gates-v22`, and gates-v22 declares the input. Seven ACs (AC-1.7, 2.x, 3.x, 4.2, 4.3) still rest on tests and renders alone, with no live run. |
| Spec fidelity / no drift | 20 | 4 | 3 | 16.0 | Round 2's migration-note nit is fixed (TEMPLATE-MIGRATIONS.md:50-52). The slug in the release commit message is still unplanned. The documented port remedy only partly takes effect (Findings). |
| Test quality | 20 | 4 | 3 | 16.0 | check-subdir-render enforces labels and refusals, and both checks were shown to bite in round 2. The 2e99bb5 remedy branch rarely runs and does not use the documented remedy. The open items from round 2 remain. No mutation.json. |
| Code quality & conventions | 15 | 4 | 3 | 12.0 | The validator message is fixed (copier.yml:74-75). The v22 version gate is correct (heartbeat template :51-52). The mise retry fails closed. Nits: a slug longer than 35 characters exceeds GitHub's 50-character label limit, and a non-tag `gates_ref` keeps the shared drift label. |
| UI craft | 10 | 5 | 2 | 10.0 | Unchanged. The only UI line is in site/index.html (9c14be2), and slop-check found no signs. |
| Trajectory | 10 | 3 | 2 | 6.0 | Order since round 2: eval, then fix, then release. PLAN.md was corrected. The run trace is still an after-the-fact stub with no trace for the fix rounds. v1.1.0 was published before its CI finished. |
| Design fidelity (UI) | — | N/A | — | — | No `design.md`, so it is excluded from the pool. |
| **Total** | 110 | | | **88.0 / 110 = 80.0/100** | |

**Verdict: PASS.** 80.0 meets `pass_score` 80, and every applicable dimension is at or above its
floor. The gates-v22 condition from round 2 is now met. The margin is still zero, and AC
satisfaction sits on its floor.

## Findings

### AC satisfaction (4/5, on the floor)

- **AC-1.7 is met.** A default subdirectory render passes `issue-label: heartbeat-<slug>` and
  `issue-label: template-drift-<slug>`, pinned to gates-v22, and gates-v22 declares and uses
  the input. check-subdir-render.py:173-183 enforces one label per project.
- **It has still not been observed live.** The pilot runs on gates-v21. An upgrade of
  wellforge-pilots to v1.1.0, followed by one scheduled or dispatched heartbeat per project,
  would give AC-1.7 the behaviour half of its evidence.
- **The other test-only ACs** (AC-2.x, 3.x, 4.2, 4.3) are unchanged. Their tests are strong:
  real release-it, real worktrees and real renders. This is why AC satisfaction stays at 4
  and does not rise.

### Test quality (4/5)

- **New in 2e99bb5: the remedy branch proves the env-var path, not the documented remedy.**
  - The branch sets `WF_DB_BASE_PORT=7432` on the `mise env` command line
    (subdir-isolation.test.sh:64).
  - The docs tell users to put it in `.mise.local.toml` (TEMPLATE-MIGRATIONS.md:168,
    worktree-isolation SKILL.md:90).
  - I tried the documented form. `mise run wt:info` applies it (7596), but `mise env` and
    `mise exec` do not (5596), and `mise env` is what the test's own `read_var` uses. So if the
    test applied the remedy as documented, it would fail.
  - I saw this on mise 2026.2.21. I did not reproduce it on the 2026.11.14 the gates pin.
  - The branch also runs only about 6 times in 1,000, so it is effectively untested code.
    None of my 3 runs reached it.
- **Still open from round 2:**
  - Nothing in CI renders a gates-v21 subdirectory project to check that template-drift
    passes no `issue-label`.
  - No test exercises template-drift.yml's `issue-label` input.
  - Only go-service gets a release dry run.
  - The AC-4.3 session-start case does not show which project's `specs/` it read.

### Spec fidelity (4/5)

- The documented remedy for AC-3.1's collision (`.mise.local.toml`) only partly takes effect
  on the mise version I tested: tasks see the new port, while `mise env`, `mise exec` and an
  activated shell keep the colliding one. After the user applies the remedy, `DATABASE_URL`
  in an activated shell or IDE still names the colliding port.
- The slug in the release commit message is still an unplanned addition.

### Code quality (4/5)

Round 2's nits are fixed. These remain:
- `template-drift-<slug>` goes over GitHub's 50-character label limit when the slug is longer
  than 35 characters. This fails loudly.
- A branch or SHA `gates_ref` silently keeps the shared drift label.

### Trajectory (3/5)

- **For:**
  - Since round 2 the order was right: fix round (089ae7a), then the gates-v22 tag, whose
    release guard was green at 06:28:53Z, then the pin, then the v1.1.0 release.
  - CI is green on every main commit.
  - PLAN.md:996 is corrected.
- **Against:**
  - The only run trace (`.forge/runs/2026-11-30T23-27-51Z-implement-20261130-monorepo-subdir.json`)
    is still the after-the-fact stub, and neither fix round has a trace.
  - QE was not re-run on the 2e99bb5 test change.
  - The pin (db126db) was pushed at 06:23:54Z, before gates-v22's release guard went green at
    06:28:53Z.
  - The v1.1.0 tag was pushed and its GitHub Release published (06:40:23Z and 06:40:33Z) before
    main CI on d10f3d1 finished (06:42:27Z), and while the tag's own CI run 46592261972 had not
    yet reached its release guard.
  - The risk was low: d10f3d1 changes only version strings, and db126db was green. But PLAN.md
    now says "evidence, then release", and this release did not follow that order.

## Must-fix items

**None block the verdict.** Before the spec moves to `done`:

1. Confirm that the v1.1.0 tag run (46592261972) finishes green, including its release guard.
   If it turns red, this PASS does not carry over to the released artifact.

Should-fix items. They do not block, but at zero margin any one of them going wrong would
fail the eval:

1. Check the `.mise.local.toml` remedy on the pinned and current mise. If `mise env` and
   `mise exec` still ignore it, do one of these:
   - change the docs to name a remedy that does take effect everywhere;
   - make `worktree-id.sh` / `mise.toml` read the local file's value.

   Then make subdir-isolation.test.sh apply the remedy the documented way, and run that path on
   every run, not only on a collision.
2. Add a gates-v21 subdirectory render to `check-subdir-render.py` that asserts template-drift
   passes no `issue-label`.
3. Upgrade wellforge-pilots to v1.1.0 and run each project's heartbeat once. That gives AC-1.7
   observed behaviour.

## Recommended next step

PASS. The spec may move to `done` once the v1.1.0 tag run 46592261972 is green. The
round-2 precondition (cut gates-v22, pin it by default, check a default render) is met and
verified above. The should-fix items above can go in a follow-up.
