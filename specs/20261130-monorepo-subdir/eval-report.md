---
spec: 20261130
evaluated: 2026-12-01
rubric: default-v4
score: 77.3
verdict: FAIL
---
# Eval report: Generate WellForge projects into a subdirectory of a repository

Rubric: `gates/configs/eval-rubric.yml` (`version: default-v4`), resolved at step 1 (wellforge repo).
No `specs/20261130-monorepo-subdir/eval.md` is present, so there are no overrides. Rigor: production.
QE verdict: PASS (`qe-report.md`, measured at 70382c3; untracked in the worktree). No `mutation.json`.

Conditional dimensions:
- `design_fidelity` is **N/A** because the spec has no `design.md`.
- `ui_craft` **applies**, because the feature's diff touches `site/index.html` (9c14be2, +1 line). The template `*.tsx`/`index.css` files appear in the diff only as `git mv` renames with no content change.

Total is normalised over the weights that apply: 35+20+20+15+10+10 = 110.

What I re-ran myself on 2026-12-01 (copier 9.19.1 and pyyaml borrowed from a sibling venv; nothing installed into this worktree):

| Check | Result |
|---|---|
| `check-subdir-render.py` | 7 renders, 0 failures |
| `subdir-changes.test.py` | 10/0 |
| `subdir-isolation.test.sh` | 14/0 |
| `subdir-update.test.sh` | 7/0 |
| `subdir-release.test.sh` | 10/0, real release-it `--dry-run` |
| `stop-verify.test.sh` | 66/0 |
| `post-spec-guard.test.sh` | 49/0 |
| `session-start.test.sh` | 37/0 |
| `post-test-silencer-guard.test.sh` | 41/0 |
| `forge-state.test.py` | 139/0 |
| `check-root-render.sh` | exit 0 |
| Independent root-render diff, v0.17.0 vs 9c14be2 (spring-kotlin-react, go-service, hono-react) | only `_commit` and `repo_path: .` differ in `.copier-answers.yml` and `.forge/manifest.json` |
| `slop-check.py --diff-base 87421e9 site/index.html` | no signs |

The plugin suites fail 14 + 33 cases under the bare Homebrew `python3` 3.14, because it has no pyyaml. That is an environment fault, not a defect: all of them pass with pyyaml present.

Validator probes: `../x`, `/x`, `x/`, `X`, `a//b`, `a b` and `a"b` are refused, and `gates_ref=gates-v19` is refused for a subdirectory project. **`.git` and `services/.github` are accepted.**

Live evidence, `matteocodogno/wellforge-pilots` at commit ecdcf34:
- 7 per-project workflows, all success.
- Run 46526682248 (inventory, not touched): `changes in services/inventory` succeeded, the three floor jobs succeeded, and `service (Python) · inventory` and `service mutation testing · inventory` were **skipped**.
- Run 46526682240 (storefront): every gate job ran green.
- All 47 check-runs on ecdcf34 have unique names.
- The upgrade commit ecdcf34 touched only `services/storefront/**` (19 files).
- Run 46473420540: the subdirectory JVM gate (`backend (JVM) · catalog`, gates-v21) ran green.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | **AC-1.1:** check-subdir-render.py:147-153 plus live run 46526682240 (storefront gates ran on the commit). **AC-1.2:** subdir-changes.test.py:96-102 plus live run 46526682248 (gate jobs skipped). **AC-1.3:** check-subdir-render.py:134-137 and subdir-update.test.sh; pilot has 7 distinct workflows. **AC-1.4:** check-root-render.sh plus my own v0.17.0↔9c14be2 diff (answer records only). **AC-1.5:** check-subdir-render.py:155-161 plus the live floor jobs green while gates were skipped. **AC-1.6:** check-subdir-render.py:139-145 plus 47 unique live check names. **AC-2.1–2.3:** subdir-release.test.sh:38-70 with a real release-it dry-run; no live release (the pilot has no tags). **AC-3.1–3.4:** subdir-isolation.test.sh (14/0); test only. **AC-4.1:** subdir-update.test.sh plus live ecdcf34. **AC-4.2:** stop-verify.test.sh:363-416 (cases 35-42); test only. **AC-4.3:** session-start.test.sh (subdirectory block, only checks "context printed" and "nothing written elsewhere"), post-spec-guard subdirectory done-gate cases, forge-state.test.py:609-633; test only. Every AC is met, but six of the fifteen rest on tests alone. |
| Spec fidelity / no drift | 20 | 4 | 3 | 16.0 | Contracts match the plan's API table: `quality-S.yml`/`heartbeat-S.yml`, `S-v<version>`, the answers file. The four amendments were recorded before or with the code, so they count under the drift rule, not as deviations: AC-1.6 (spec.md:61-66, landed in b0679d5 with the template change); gates-v20 (plan.md:98-107, ab54b5e); T7 `--relative` (plan.md:81-87, cf9292c); worktree-id `.jinja` and the top-level `rev-parse` (plan.md:64-75, d3010bd). Small unplanned additions: the release commit message and release name carry the slug (`.release-it.json.jinja:3,6,11`), and the `post-test-silencer-guard.sh` fix is recorded in tasks.md:42. Gap against the plan: the Risks section (plan.md:166-167) says the 1-in-1,000 primary-tree port collision is "accepted, documented" with the `WF_DB_BASE_PORT` remedy. The migration notes (TEMPLATE-MIGRATIONS.md:155-158) do not mention it, and `worktree-isolation/SKILL.md:89` says two projects "never share one". |
| Test quality | 20 | 4 | 3 | 16.0 | There is no mutation.json (shell/Python tooling), so this score is based on reading the tests, not on mutation evidence. **Strengths:** subdir-changes.test.py:59-64 runs the script taken from a real render against real git histories, with negative and doubt cases (new branch, unknown sha, PR, other event). The release test drives real release-it against tags on different commits (subdir-release.test.sh:44-65). The isolation test uses a real linked worktree, and `db:guard` refusing the other project's database is tested. check-subdir-render.py:38-50 fails on duplicate YAML keys. **Gaps:** (a) Nothing in CI or `scripts/` tests the `repo_path` validator, or the gates-v19 refusal named in T1/T12's done-when (`grep` of `scripts/` and `ci.yml` finds nothing). The validator is the one input-handling surface, hardened in 4a0eb7e with no regression test. (b) No test covers the subdirectory heartbeat behaviour (see Code quality). (c) The release dry-run covers only go-service; the other five `.release-it.json.jinja` are equivalent by reading. (d) The AC-4.3 session-start case does not check that the context came from `services/a/specs` rather than `services/b/specs`. |
| Code quality & conventions | 15 | 3 | 3 | 9.0 | **Good:** idiomatic and careful. Event SHAs go through `env:` (go-service quality template:55-60). A missing or unknown base runs the gates (:62-69). `git diff … -- "$PROJECT"`. The worktree-id script stays POSIX/dash-safe. `HEAD:./<path>` is used consistently (forge-state.py, post-spec-guard.sh, post-test-silencer-guard.sh). Root renders are byte-identical by construction. No invented APIs: mise-action `working_directory`, copier `--answers-file` and release-it `tagMatch`/`gitRawCommitsOpts` are all exercised live or in tests. **Defect, a realistic failure the feature introduced:** every subdirectory project gets its own `heartbeat-<slug>.yml` with the same default cron, but its `report` job (go-service heartbeat template:28-34) passes no `issue-label`/`issue-title`. So all projects share the dedup label `heartbeat` (heartbeat-report.yml:30,74), and a green project's run closes the issue another project's failing run opened (heartbeat-report.yml:102-107). The same holds for `template-drift`, whose label is hard-coded (template-drift.yml:159): the pilot's own situation, with storefront upgraded and the others behind, would close and retitle a single shared drift issue. Scheduled CVE/SAST findings can be lost without any signal. **Nit:** the validator's stated intent (copier.yml:64-68) is plain segments, yet it accepts `.git`, which writes the project into git's metadata directory, and `.github`. |
| UI craft (no generated-UI tells) | 10 | 5 | 2 | 10.0 | The only added UI line is site/index.html (9c14be2, one feature card). `slop-check.py --diff-base 87421e9 site/index.html` reports no signs, and the copy is product-specific. |
| Trajectory | 10 | 3 | 2 | 6.0 | **For:** a run trace exists (`.forge/runs/2026-11-30T23-27-51Z-implement-20261130-monorepo-subdir.json`) showing quality-engineer PASS and owasp-reviewer PASS. Git shows spec approved (87421e9) → plan and tasks (afe58ea) → T1/T2 → T12 → T3 → T4 → T5 → T6 → T7 → T8 → T9 → T13 → T10 → T11, which respects every `deps:` in tasks.md. The feature's CI jobs were green at 309a79e. **Against:** the trace was written after the fact. `started` equals `finished` (23:27:51Z), it lists no implementation agents, and `drift_events: []` although four drift amendments happened. QE and security ran about 9 hours after the feature shipped (gates-v20 14:45, v0.18.0 15:10, plugin-v2.74.0 15:21), and QE measured at 70382c3, some 30 commits later. Verification was not skipped, but the gate ran after the release rather than before it. |
| Design fidelity (UI) | — | N/A | — | — | No `design.md`; excluded from the weight pool. |
| **Total** | 110 | | | **85.0 / 110 = 77.3/100** | |

**Verdict: FAIL** — the weighted total is 77.3, below `pass_score` 80. No dimension is under its floor. Code quality, at its floor of 3, is the deciding dimension: the shared heartbeat and template-drift dedup across projects is a silent-loss defect in the exact multi-project setup this feature exists to support. With code quality at 4 the total would be exactly 80.0, a PASS.

## Findings

- **Code quality (3/5): per-project heartbeat and drift issues collide.** `heartbeat-<slug>.yml` is new with this feature, yet in a subdirectory render it keeps the repository-wide dedup label. Several projects in one repository, on the same default cron, open and close one shared `heartbeat` issue and one shared `template-drift` issue.
  - Fix: in the `repo_path != '.'` branch of every preset's heartbeat template, pass `issue-label: heartbeat-<slug>` and a slugged `issue-title` to `heartbeat-report.yml`.
  - Fix: add an `issue-label` input to `template-drift.yml` in a gates release, because template-drift.yml:159 hard-codes the label.
  - Assert per-project labels in `check-subdir-render.py`.
  - Also refuse `.git` and `.github` segments in the `repo_path` validator (copier.yml:69-73).
- **Test quality (4/5): validator regressions are not tested.** Add a CI-run check that renders with `../x`, `/x`, `x/`, `X`, `a"b`, `a$b`, `.git` and expects refusal, plus `gates_ref=gates-v19` with a subdirectory `repo_path`. The T1 and T12 done-when criteria name these cases, but no test runs them. Optionally, run the release dry-run over a second preset that uses `@release-it/bumper` (e.g. rust-axum).
- **Spec fidelity (4/5): a planned risk note is missing and a doc overclaims.** Document the primary-tree port hash collision (1 in 1,000 per pair) and the `WF_DB_BASE_PORT` override in the v0.18.0 migration notes, as plan.md:166-167 promised. Correct "never share one" in `worktree-isolation/SKILL.md:89` and "different databases" in TEMPLATE-MIGRATIONS.md:155-158: database names differ only when slugs differ, and nothing enforces distinct slugs within one repository.
- **AC satisfaction (4/5): every AC is met.** AC-2.x, AC-3.x, AC-4.2 and AC-4.3 have test evidence only. No release tag exists in the pilot, and no two-database project run exists there. The AC-4.3 session-start case does not prove which `specs/` the context was built from.
- **Trajectory (3/5): the run trace is a retroactive summary.** It has a zero-length window, no implementer entries, and no drift events despite four amendments. Verification came after the release. Future features should record the trace during `/wellforge:implement` and run QE before tagging.
- **Out of scope; noted, not scored:** main CI is red on `mutation gate runs on a scaffold (rust-axum)` since 71878ce (cargo-llvm-cov lockfile), as QE reported. None of the feature's jobs is affected.

## Recommended next step

FAIL: route back through `/wellforge:implement` with a small remediation task set:
1. A **T14 (new, refs US-1 "gated exactly as a root-level one is")**: per-project heartbeat and template-drift issue labels and titles in every preset's subdirectory heartbeat. This needs a gates release for the `template-drift.yml` label input, plus a `check-subdir-render.py` assertion.
2. Extend **T1 and T12**: a CI-run validator regression test, and refuse `.git`/`.github` segments.
3. Extend **T11**: document the port-collision remedy and correct the "never share" and "different databases" wording.

Then re-run QE and `/wellforge:eval 20261130-monorepo-subdir`. The spec stays `in-progress`.
