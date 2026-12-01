---
spec: 20261130
evaluated: 2026-12-01
rubric: default-v4
score: 80.0
verdict: PASS
---
# Eval report: Generate WellForge projects into a subdirectory of a repository

Rubric: `gates/configs/eval-rubric.yml` (`version: default-v4`), resolved at step 1 (wellforge repo).
No `specs/20261130-monorepo-subdir/eval.md` exists, so no overrides apply. Rigor: production.
Evaluated at HEAD 9438454.

## Previous verdict, and what changed

**Round 1 (2026-12-01, at 70382c3): FAIL, 77.3.** No dimension was below its floor. Code quality sat at its floor of 3, and that decided it. Findings:
- the heartbeat and template-drift issue labels were shared across projects;
- `repo_path` accepted `.git` and `.github`;
- nothing in CI tested the validator or the gates-v19 refusal;
- the docs said two projects "never" share a port.

**Fix round:**
- **3865e60 (T14):** added AC-1.7, amending the spec, plan and tasks in the same commit as the code. It also:
  - gives each project its own heartbeat label and title;
  - adds an `issue-label` input to `template-drift.yml`, rendered only when `gates_ref` ≥ v22;
  - makes `repo_path` refuse any segment starting with `.`;
  - adds a label-uniqueness check and 7 message-asserted refusals to `check-subdir-render.py`;
  - fixes the port wording in FEATURES, TEMPLATE-MIGRATIONS and the worktree-isolation skill.
- **19cc872 / 34b80da:** reword AC-3.1 to match the 1-in-1,000 collision that plan.md's Risks already accepted, and re-sync the tasks.

**Result:** code quality rises from 3 to 4. Every other dimension keeps its score. The total is now exactly **80.0**, so this PASS has zero margin.

## Verification

QE: PASS. This is the re-verification section dated 2026-12-01 in `qe-report.md`, measured at 3865e60. It is not BLOCKED.
Security: PASS, per the caller. I did not re-run it. Its low findings landed in 4a0eb7e, and I read that diff.

### What I re-ran myself (2026-12-01)

I borrowed copier and pyyaml from the `wellforge-monorepo` venv and installed nothing.

| Check | Result |
|---|---|
| `scripts/check-subdir-render.py` at 9438454 | 7 renders, 0 failures, 7 refusals ok |
| Mutation 1, in a throw-away clone: drop `issue-label: heartbeat-<slug>` from the go-service heartbeat | **FAIL**: `go-service: heartbeat job report passes no issue-label` |
| Mutation 2, in a throw-away clone: (a) hard-code a shared `template-drift-shared` label in all 6 presets; (b) revert the validator to the round-1 `'.' in segs or '..' in segs` | **8 failures**: (a) 5 label collisions; (b) `.git`, `.github/x` and `services/.hidden` reported as "accepted" |
| `subdir-changes.test.py` / `subdir-isolation.test.sh` / `subdir-update.test.sh` / `subdir-release.test.sh` | 10/0, 14/0, 7/0, 10/0 |
| Validator probes | `x/`, `./x`, `a//b`, `services/a$b` and `services/.github` refused with the validator's message. `services/a..b` accepted, which is harmless. |
| Subdirectory render with the **default** answers at HEAD | `gates_ref: gates-v21`. `heartbeat-a.yml` passes `issue-label: heartbeat-a`, but the template-drift job passes **no** label. |
| `git ls-remote --tags origin 'gates-v2*'` | highest is `gates-v21`. **gates-v22 does not exist yet.** |
| CI run 46540120688 on 3865e60 (main, push) | success, every job, including: |
| | `several projects in one repository (render + update)` |
| | `root-level renders unchanged since the last template tag` |
| | `per-project releases in one repository` |
| | `per-worktree database isolation, two projects in one repository` |
| | `plugin hooks` |
| | `mutation gate runs on a scaffold (rust-axum)` (red in round 1, green now) |

Commits after 3865e60 (65a4aaa, 19cc872, 34b80da, 9438454) touch no file this feature ships, apart from the spec's own AC-3.1 wording and tasks.md.

### Conditional dimensions

- `design_fidelity` is **N/A**, because there is no `design.md`.
- `ui_craft` **applies**, because the feature diff touches `site/index.html` (9c14be2). The fix round touched no UI file.

The weight pool is 110.

## Scores

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | See [Evidence: AC satisfaction](#evidence-ac-satisfaction). |
| Spec fidelity / no drift | 20 | 4 | 3 | 16.0 | See [Evidence: spec fidelity](#evidence-spec-fidelity). |
| Test quality | 20 | 4 | 3 | 16.0 | See [Evidence: test quality](#evidence-test-quality). |
| Code quality & conventions | 15 | 4 | 3 | 12.0 | See [Evidence: code quality](#evidence-code-quality). |
| UI craft (no generated-UI tells) | 10 | 5 | 2 | 10.0 | See [Evidence: UI craft](#evidence-ui-craft). |
| Trajectory | 10 | 3 | 2 | 6.0 | See [Evidence: trajectory](#evidence-trajectory). |
| Design fidelity (UI) | — | N/A | — | — | No `design.md`; excluded from the weight pool. |
| **Total** | 110 | | | **88.0 / 110 = 80.0/100** | |

**Verdict: PASS.** 80.0 meets `pass_score` 80 exactly, and every applicable dimension is at or above its floor. There is no margin: any single dimension one point lower would fail. AC satisfaction sits on its floor.

### Evidence: AC satisfaction

**Score 4: every AC is met.** Seven of sixteen ACs (AC-1.7, AC-2.x, AC-3.x, AC-4.2 and AC-4.3) rest on tests alone. AC-1.7 is fully in effect only once gates-v22 exists.

**AC-1.1 to AC-1.6:** the round-1 evidence stands. That was check-subdir-render plus live pilot runs 46526682240 and 46526682248, with 47 unique check names. At 3865e60:
- CI ran `root-level renders unchanged` and `several projects in one repository` green;
- I re-ran check-subdir-render myself.

**AC-1.7, new:**
- The heartbeat label is rendered for every subdirectory project (go-service heartbeat template:37).
- The drift label is rendered only when `gates_ref` ≥ v22 (:51-52).
- check-subdir-render.py:173-183 enforces both. I showed it fails on a missing label and on a shared label.
- The heartbeat half works on any existing gates tag: `heartbeat-report.yml@gates-v21` dedups on its `issue-label` input.
- The template-drift half needs **gates-v22, which is not tagged yet**. The default answer at HEAD is `gates-v21`, so a default subdirectory render today still shares the `template-drift` label (my render above).
- There is no observable behaviour for AC-1.7 yet.

**AC-2.1 to AC-2.3:** `subdir-release.test.sh` 10/0, with a real release-it dry run. Test only.

**AC-3.1 to AC-3.4:** `subdir-isolation.test.sh` 14/0. Test only. The amended AC-3.1 matches `worktree-id.sh.jinja:10,27` (base + hash mod 1000).

**AC-4.1:** `subdir-update.test.sh` 7/0 plus the live pilot commit ecdcf34.

**AC-4.2 and AC-4.3:** the CI `plugin hooks` job is green at 3865e60. Test only.

### Evidence: spec fidelity

**Score 4: matches intent, with trivial additions.**

The round-1 gap is closed. The port-collision risk that plan.md:166-167 promised to document is now documented with its remedy:
- TEMPLATE-MIGRATIONS.md:161-165;
- FEATURES.md:259-261;
- `worktree-isolation/SKILL.md`:89-91 says "almost never" and names `WF_DB_BASE_PORT`.

AC-1.7 was recorded in spec, plan (plan.md:54-58) and tasks (T14) in the same commit as the code, which is what the drift rule asks.

The AC-3.1 rewording (19cc872) relaxes an approved AC after an eval. The code did not change. It aligns the spec with the Risks section of the plan that was approved at planning, so I count it as documented drift, not a moved goalpost.

**Nits keeping this at 4:**
- The release commit message and name carry the slug, an unplanned addition flagged in round 1.
- TEMPLATE-MIGRATIONS.md:46 says "Existing subdirectory projects get this with the update". That holds for the heartbeat label. It holds for the drift label only if the project also accepts the `gates_ref` bump that `/wellforge:upgrade` offers.

### Evidence: test quality

**Score 4.** There is no `mutation.json` (shell/Python tooling), so this score rests on reading the tests plus my own two hand mutations. It has no QE mutation evidence behind it.

**Round-1 gaps (a) and (b) are closed:**
- check-subdir-render.py:199-222 runs 7 refusals and requires the validator's own message, not just a non-zero exit. That design catches a validator that crashes.
- :173-183 asserts that labels are unique per project.
- Both bite: 1 and 8 failures under my mutations.
- Both run in the required `subdir-render` CI job, green at 3865e60.

**Still open:**
- (c) The release dry run covers go-service only.
- (d) The AC-4.3 session-start case does not prove which project's `specs/` fed the context.
- New: CI renders the heartbeat only at gates-v22 (check-subdir-render.py:52). Nothing in CI checks the `gates_ref` < v22 branch of the version gate, which must omit the drift label because older template-drift tags reject an undeclared input. QE checked that branch once, by hand.
- New: `template-drift.yml`'s new `issue-label` input is exercised by no test.

### Evidence: code quality

**Score 4, up from 3.**

**The round-1 defect is fixed:**
- Every preset's subdirectory heartbeat passes `issue-label: heartbeat-<slug>` and a slugged title. The 6 templates got identical changes (`git show 3865e60 -- templates/`).
- `template-drift.yml` declares `issue-label` under both triggers (:26, :54) and uses it in both places: the report call (:171) and the failed-run annotator (:192, :200). The value goes through `env:`, which is injection-safe.
- The version gate is the correct call. Passing the input to a gates-v20/v21 template-drift would fail the workflow, because those tags do not declare it.
- The validator now refuses any segment starting with `.` (copier.yml:70-74).
- Root renders are untouched: the new lines sit inside `repo_path != '.'`, and the CI `root-level renders unchanged` job is green.

**Minor nits:**
- The validator's message (copier.yml:74) still says "without "." or ".."", which no longer describes the leading-dot rule.
- A branch or SHA `gates_ref`, or any tag below v22, silently keeps the shared drift label.
- `template-drift-<slug>` goes over GitHub's 50-character label limit for slugs longer than 35 characters. `project_slug` has no length validator. This fails loudly, not silently.

### Evidence: UI craft

**Score 5.** The only added UI line is in site/index.html (9c14be2). `slop-check.py --diff-base 87421e9` reported no signs (round 1). The fix round adds no UI.

### Evidence: trajectory

**Score 3.**

**For:**
- Git shows the round-1 order (spec → plan/tasks → T1/T2 → T12 → … → T11), which respects every `deps:`.
- QE and owasp-reviewer both ran.
- The fix round ran in the right order: eval FAIL → spec/plan/tasks amended with the fix (3865e60) → QE re-run at 3865e60 → this eval, before any release of the fix.
- CI was green on the fix commit.

**Against:**
- The only run trace (`.forge/runs/2026-11-30T23-27-51Z-implement-20261130-monorepo-subdir.json`) was written after the fact. It has `started` equal to `finished`, no implementer agents, no verdicts, and `drift_events: []`, despite seven recorded amendments.
- There is no trace for the fix round.
- gates-v20, v0.18.0 and plugin 2.74.0 were released about 9 hours before QE and security ran. CI's release guard did run first.
- `docs/plans/PLAN.md:996` (d46f711, 00:28) says both features "got their QE, security review and eval, and were closed through `/wellforge:done`". That is false: the eval had not run at that point, it then FAILED, and spec.md still says `status: in-progress`.
- QE's re-run says the fix commit was "not pushed". CI had in fact run on it at 23:50:23Z, six seconds after the commit.
- I did not find the trajectory issues recorded in PLAN.md at 9438454.

## Findings

- **AC satisfaction (4/5, on its floor): AC-1.7 is only half in effect until gates-v22 exists.**
  - The heartbeat label is live for any subdirectory project on gates ≥ v20.
  - The template-drift label renders only for `gates_ref` ≥ v22. That tag does not exist, and the `gates_ref` default at HEAD is `gates-v21` (copier.yml:110).
  - A project generated from HEAD with default answers still shares one `template-drift` issue with its neighbours.
  - The v1.1.0 migration note already says the default moves to `gates-v22`. That has to actually happen before AC-1.7 holds by default.
  - Beyond that, AC-2.x, AC-3.x, AC-4.2 and AC-4.3 still have test evidence only. The tests are strong (real release-it, real worktrees, real renders).
- **Test quality (4/5):**
  - Add a gates-v21 subdirectory render to `check-subdir-render.py` that asserts the template-drift job passes *no* `issue-label`. That branch of the version gate is correctness-critical and only hand-checked.
  - Optionally:
    - a second-preset release dry run;
    - an AC-4.3 case that proves the context came from `services/a/specs`.
- **Code quality (4/5):**
  - Update the validator message at copier.yml:74 to name the leading-dot rule.
  - Consider a length bound on `project_slug`, or truncate the label.
- **Spec fidelity (4/5):** make TEMPLATE-MIGRATIONS.md:46 say the drift label also needs `gates_ref` ≥ gates-v22, which `/wellforge:upgrade` offers.
- **Trajectory (3/5):**
  - Correct `docs/plans/PLAN.md:996`. The feature is not closed, and it was not eval'd when that line was written.
  - Record future traces live during `/wellforge:implement`.
  - Run QE and security before tagging.

## Recommended next step

PASS: the spec may move to `done`, **but only after the AC-1.7 release precondition is met.** That precondition is a release step for the owner, not new implementation:
1. Cut `gates-v22`.
2. Move `copier.yml`'s `gates_ref` default to `gates-v22` in the v1.1.0 template release, as its migration note already states.
3. Confirm that a default subdirectory render passes `issue-label: template-drift-<slug>`.

If the spec is closed before step 2, AC-1.7 is not met for default answers, and this verdict would not hold.

The PLAN.md:996 correction and the small test and docs items above are recommended, but they do not block.
