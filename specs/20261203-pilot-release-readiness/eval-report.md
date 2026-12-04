---
spec: 20261203
evaluated: 2026-12-04
rubric: default-v4
score: 81.8
verdict: PASS
---
# Eval report: Pilot and release readiness (WF-003): finish Phase 7 with evidence

**Rubric.** Resolved at step 1: `gates/configs/eval-rubric.yml` in this worktree, `version: default-v4`.
There is no `specs/20261203-pilot-release-readiness/eval.md`, so no overrides apply.
**Conditional dimensions.** `design_fidelity` is N/A because there is no `design.md`. `ui_craft` applies
because the diff touches `site/index.html`. The applicable weights add up to 110, and the total is
normalised over them.
**Change set.** `git diff origin/main..HEAD` on branch `wf003-pilot-readiness`: 36 commits, 916b56a..a536386,
including fix round 7fde884, 7628aa1 and a536386.
**Verification input.** The QE re-verification at 638dbef is PASS in full mode, and it is not BLOCKED.
a536386 came after QE. It is a one-row README change that fixes QE observation B1, and I checked it myself.
This is a fresh evaluation of the current tree. The earlier report (FAIL, 78.2) was read only to see what
it had deducted.

## What I ran or checked myself (read-only)

- Test suites. `pilot-evidence.test.py`: 120 passed, 0 failed. `releasing-doc.test.py`: 8/8.
  `release-guard.test.py`: 37 passed. `pilot-evidence.py lint docs/pilot/EVIDENCE.md --data-dir docs/pilot/data`:
  LINT OK. `wellforge-plugin/scripts/check-docs.py`: consistent.
  `slop-check.py --diff-base origin/main site/index.html`: no signs.
- RELEASING.md "Every series" item 2, run verbatim against origin/main `a54502a`: **ALL GREEN (2 runs), rc 0**.
  The by-design skips print as `skipped` with an `expected skip: <regex>` note.
- `shasum -a 256 audit-logs/WF-003/run.sh` gives `229471d9…bc02c2`, the same value as EVIDENCE.md:403. I diffed
  the flag set against `audit-logs/B-01/run.sh`. The only added claude flag is `--max-budget-usd`, plus the
  preflight's own flags, which matches EVIDENCE.md:405–424.
- `sessions` recomputed over `audit-logs/WF-003/run-catalog-{1,3,4,5,6}.json` gives invocations and totals
  identical to `docs/pilot/data/sessions-catalog.json`.
- GitHub API spot checks:
  - Run 47287161694 is at `1c53e0d`, `failure`, job `Backend quality · storefront / quality`, step
    `Tests + coverage`. This matches `runs-storefront-pr-1c53e0d.json` and EVIDENCE.md:140.
  - The pilots `main` is `e73acf8`. PRs #3–#11 are closed and unmerged. The remote has no `wf003-neg-*` branch.
  - Run 47317479542 failed in `security floor (secrets) · catalog / secret scan (betterleaks)`.
  - The wall times of runs 47218318348, 47282726219, 47299523579 and 47300941507 agree with the API to within 4 s.
- Non-goals. `git diff origin/main..HEAD -- gates/ wellforge-plugin/ wellforge-codex-plugin/ templates/ copier.yml scripts/wellforge Formula/`
  is empty, and nothing was tagged or released.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | All 18 ACs are met and backed by data plus API checks. **AC-1.1/2.1:** the `feature-*.json` files hold done, QE PASS, security PASS and eval 81.6. **AC-1.2:** the catalog runs are in EVIDENCE.md:77–93, with attempt 1 kept red. The storefront reds now name job and step for both runs (EVIDENCE.md:139–140, the new data file, API-confirmed). **AC-1.3/2.2:** reproduced exactly from raw JSON (SA-2). **AC-3.1–3.4:** 10 records, all RED at the expected step and every one a required check. The PRs are closed and unmerged, `main` = M0, and the gates diff is empty. **AC-4.1/4.2:** `upgrade-scratch.json` and `upgrades.json`. **AC-5.1–5.4:** RELEASING.md item 2 now passes on a healthy HEAD (rc 0, verified). The cli section requires `formula` success. The guard fix is pinned by 5 new cases plus 2 structural assertions. H1 and H1b were observed (runs 47167993493, 47175310794). **AC-6.1–6.3:** lint OK. PLAN.md Phase 7 is ticked, citing B-08. AGENTS.md "Open work" no longer lists Phase 7. README and site are updated. Why 4 and not 5, because two ACs have thin evidence: (a) AC-3.2 case 2's CI log line is `leaks found: 1`, a count that does not name the defect. The rule attribution is local (EVIDENCE.md:231–235, disclosed). (b) AC-4.1 says "every local gate rc 0", but in the spring-kotlin-react scratch `backend:build` was a mise "sources up-to-date, skipping" (QE A1). EVIDENCE.md:266–268 does not say so. |
| Spec fidelity / no drift | 20 | 4 | 3 | 16.0 | Every earlier drift item is closed and checked. README.md:177, README.md:209 and site/index.html:767 now say "six blocking gate categories" and list them. EVIDENCE.md:465–472 names the blocking gates that were not exercised (type check, Semgrep SAST, failing test, mutation). The plan's harness record is present (sha256, flags, and the differences from B-01, including the mid-flow permission additions that contradict plan.md:698), stated as deviations. AGENTS.md labels F3 a plugin finding. PLAN.md:246 says "decided, not done as first written". VERSIONING.md:8 links the checklist at the top. `--expected-skip` adds to the plan's CLI contract, but it exists to make AC-5.1's checklist work, is recorded in decisions.md (T13), and fails closed. Not 5, because of small inaccuracies left in the shipped docs: scripts/README.md:67 still documents `runs` without `--expected-skip` and still says "a skipped job counts as green only with the 'nothing changed' marker", which is now false (house rule: docs ship with every change). EVIDENCE.md:81 shows "2066 s" as the wall time of a one-job re-run whose real span is 276 s (API: 23:42:07 to 23:46:43Z). decisions.md calls this an open nit, but EVIDENCE.md does not disclose it. The sentence at EVIDENCE.md:471–472 ("'Gate X blocks' is a claim about the other categories only where …") is garbled. |
| Test quality | 20 | 4 | 3 | 16.0 | There is no `mutation.json`: this is Python, not Vitest, so the score comes from reading the tests plus QE's manual mutants. The fix round's tests target behaviour. Without the flag the by-design skips are NOT GREEN (the defect itself). With it they are green and recorded as `skipped` with a reason, not as success. A skip matching no pattern stays red. A `failure` or `cancelled` job matching a pattern stays red. An invalid regex exits 2 before any gh call. Validators reject `..`, `.` and trailing-newline inputs. OSC, C0, HTML, `[`, adaptive backtick fences and spoofed `html_url` each have an assertion. `releasing-doc.test.py` has a new mutant for the renamed flag. QE killed every non-equivalent mutant, and the one survivor is explained (defence in depth). Earlier: the SA-2 chain, a startup_failure run with zero jobs read NOT GREEN, ruleset vs classic protection, and the guard's `completed` wiring (release-guard.test.py, new block). Gaps: no test ties RELEASING.md's three `--expected-skip` patterns to the real `ci.yml` job names (a rename fails closed at release time, not in CI). The attempt-2 `duration_s` span has no test and is still wrong (see code quality). |
| Code quality & conventions | 15 | 4 | 3 | 12.0 | `pilot-evidence.py` uses only the stdlib and calls `gh` with list arguments. The fix round brought `fullmatch` validators with segment checks (lines 37–39, 69–72), OSC and C0 stripping (`OSC_RE`, `C0_RE`, `log_lines`), `cell()` and `code_span()` hardening, and `run_url()` that accepts only the run's own github.com page. Exit codes 0/1/2 stay as ADR 20261202-guard-degraded-mode sets them. `--expected-skip` applies only to `conclusion == "skipped"`, both at collection and in the green test. The ci.yml guard change is small and stricter only, and carries a comment saying why. One known defect is left open: `span_s` over an attempt-2 job list includes jobs carried over from attempt 1, so a re-run's `duration_s` is wrong (2066 s against the real 276 s). The number looks right and is published. decisions.md (T13) acknowledges it but does not fix it. |
| Design fidelity (UI) | 15 | N/A | 3 | — | No design.md. |
| UI craft | 10 | 5 | 2 | 10.0 | `slop-check.py --diff-base origin/main`: "no signs in 1 file(s)" (`site/index.html`). The added copy is specific to the product and limits its own claim ("six blocking gate categories … the others are listed as not exercised"). |
| Trajectory | 10 | 4 | 2 | 8.0 | `.forge/runs/2026-12-04T1200Z-implement-20261203.json` (schema v3) shows maintainer gates spec, plan and H1–H8. It then shows devops, backend-dev and adr-writer on T1–T12 in dependency order, owasp-reviewer (PASS WITH NOTES), QE PASS, the eval FAIL, the eval fix round and a QE re-run PASS, with `fix_rounds: 2`. Git history matches: one commit per task, then 7fde884, 7628aa1, 638dbef and 5ad5a9f (the QE re-report). Deductions: (1) The trace is hand-assembled. `finished: 2026-12-04T16:00:00Z` lies after the time of this evaluation (12:17Z), so at least one timestamp is a placeholder, not an observation. The eval entry says "report kept outside the repo", but the report is in the spec dir (untracked). (2) The security notes in the trace still list the four lows as open after they were fixed. The owasp-reviewer was not re-run on the fix round's input-handling changes (QE: "optional"). (3) decisions.md records two rewordings after the guard hook refused a command: T6 H1b used the short force flag, and T10 used a reworded push. Both are self-flagged, and neither is an approved override. |
| **Total** | | | | **90.0/110 → 81.8/100** | |

**Verdict: PASS.** The total is 81.8, above `pass_score` 80, and every applicable dimension is at or above
its floor (AC satisfaction 4/4, spec fidelity 4/3, test quality 4/3, code quality 4/3, UI craft 5/2,
trajectory 4/2).

## Findings

- **AC satisfaction (4).** Two evidence points are still thin, and both are honest but incomplete.
  (a) Case 2's only CI line is `leaks found: 1`. The rule name comes from a local pre-flight. This is
  disclosed, and it follows from CI's `--redact` without `-v`. (b) The scratch-upgrade `backend:build`
  "rc 0" was a cache skip (QE A1). EVIDENCE.md:266–271 should say that one of the 8 tasks was skipped
  as up to date and did not do a fresh build.
- **Spec fidelity (4).** Three items keep this from a 5:
  - scripts/README.md:67 does not document `--expected-skip`, and its text about skipped jobs is now
    wrong.
  - EVIDENCE.md:81 gives "2066 s" as the wall time of attempt 2 of run 47225091072. The API gives
    276 s (`run_started_at` 23:42:07Z to `updated_at` 23:46:43Z). The record says "Nothing is rounded
    up to green", but this row puts a misleading number in the public record with no note. Either fix
    the number or label it.
  - The sentence at EVIDENCE.md:471–472 needs rewording.
- **Test quality (4).** No measured mutation evidence (Python, no `mutation.json`). Missing tests: one
  that checks RELEASING.md's `--expected-skip` patterns against `ci.yml` job names, and one regression
  case for the attempt-2 duration once it is fixed.
- **Code quality (4).** Fix `span_s` for re-run attempts so it uses only the jobs whose `run_attempt`
  equals the attempt (or `/attempts/N` `run_started_at..updated_at`), and add a test for it.
- **Release-checklist subtlety (QE B2, not a defect).** The shared item 2 passes
  `--expected-skip '^Homebrew formula'`, so a skipped `formula` reads green in that tool for a cli
  candidate too. The cli section and `release-guard` on the `cli-v*` tag still require `success`, so the
  tag path is guarded. A cli-specific command without that pattern would close the gap before tagging.
- **Trajectory (4).** Update the trace: give real timestamps, mark the security lows as fixed, and say
  where the eval report is. A short owasp re-review of 7fde884 would make the security PASS cover the
  final code.
- **What is solid and was verified independently.** The SA-2 cost accounting reproduces from raw
  session JSON. The run.sh sha256 and flag set match the record. Every sampled run, PR and branch state
  matches GitHub. The guard blindness was observed and fixed, and is pinned in tests. Not-green results
  (catalog attempt 1, both storefront reds now with job and step, the heartbeat `startup_failure`, the
  budget overrun, the killed `catalog-2`, the blocking gates not exercised) are reported plainly. None
  is rounded to green. The non-goals were respected: no gates, plugin, template, CLI or formula change,
  and no release.

## Recommended next step

- PASS: the spec may move to `done` through T13 / H9. Before or right after `/wellforge:done`, these
  small items are worth a follow-up commit, and none of them blocks:
  1. scripts/README.md `runs` row: add `--expected-skip`.
  2. EVIDENCE.md:81: correct the attempt-2 wall time, or label it as a span (and fix `span_s`, with a
     test).
  3. EVIDENCE.md US-4: note that `backend:build` was skipped as up to date.
  4. Reword EVIDENCE.md:471–472.
