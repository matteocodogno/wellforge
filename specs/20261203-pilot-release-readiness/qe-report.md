## QE verdict (re-verification after eval fix round): PASS (full mode, rigor production)        (measured at 638dbef)

Quick re-verification of commits 7fde884 and 7628aa1 (plus 638dbef decisions). Every check executed; nothing BLOCKED; no defect. The earlier pass is kept below as history.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| `pilot-evidence.test.py` | 0 failed | 120 passed, 0 failed (was 104) | ✓ |
| `releasing-doc.test.py` | 0 failed | 8/8 passed (was 7) | ✓ |
| `release-guard.test.py` | 0 failed | 37 passed, 0 failed | ✓ |
| `pilot-evidence.py lint EVIDENCE.md --data-dir docs/pilot/data` | LINT OK | LINT OK | ✓ |
| `check-docs.py` | consistent | 23 commands, 27 skills, version 2.78.1 in sync | ✓ |
| `mise run check -- --quick` | green | rc 0, "all run checks passed, 3 skipped" (prompt evals off by default, generated-gates skipped by --quick; a skip is not a pass) | ✓ |
| RELEASING.md "Every series" item 2, verbatim, on origin/main (a54502a) | rc 0 | ALL GREEN (2 runs), rc 0; the three by-design skips shown as `skipped` with `expected skip: <regex>` | ✓ |
| Same script on pilot sha 1c53e0d, no flags | NOT GREEN | NOT GREEN, rc 1 (run failure; job `Backend quality · storefront / quality`, step `Tests + coverage`) | ✓ |
| Same sha with `--expected-skip '.*'` | NOT GREEN | still NOT GREEN, rc 1 (a failed job never qualifies) | ✓ |
| Mutation: `--expected-skip` ignored entirely | killed | 4 tests fail | ✓ |
| Mutation: expected-skip reason not recorded | killed | 3 tests fail | ✓ |
| Mutation: accept failure/cancelled as expected skip (collection line only) | killed | survives alone: equivalent, the green test in `collect` also requires `skipped` (defence in depth) | ✓ |
| Mutation: same acceptance in both places (collection and green test) | killed | 2 tests fail ("a failure/cancelled job whose name matches ... is still NOT GREEN") | ✓ |
| Privacy of committed diff (origin/main..HEAD, added lines) | no `/Users/`, e-mail, secret-shaped literal | only hits are the lint/test rules that name the patterns (`"/Users/"`, `t@example.invalid`, `a@b.example`) and a doc sentence about them; 0 real paths, addresses or keys | ✓ |
| Working tree after mutations | clean | script restored; only the untracked eval-report.md (not mine, not committed) | ✓ |

### Eval deductions 1 to 6

| # | Eval finding | Status |
|---|---|---|
| 1 | RELEASING.md CI item cannot pass on wellforge | Fixed: `--expected-skip` option, documented command exits 0 on origin/main, red pilot sha still red, tested incl. failed/cancelled/invalid-regex cases |
| 2 | README/site overclaim "every blocking gate" | Fixed: both now say "six blocking gate categories" and name them; site says the others are "listed as not exercised"; README Status line 177 still reads "every blocking gate red in real CI" in the docs table (see Observations) |
| 3 | Run 47287161694 lacked its failing job | Fixed: `runs-storefront-pr-1c53e0d.json` collected; EVIDENCE.md:140 names job and step |
| 4 | Harness record (sha256, flags, mid-flow permission edit) | Fixed: EVIDENCE.md records run.sh sha256 and states earlier invocations ran a narrower list (earlier versions not reconstructed) |
| 5 | AGENTS.md F3 label, PLAN.md tick | Fixed: AGENTS.md "template findings F1–F2 and F4–F5, plugin finding F3"; PLAN.md tick reworded to B-08's decision |
| 6 | Code nits | Validators (fullmatch, `.`/`..`), OSC/C0 stripping, escaping fixed with tests; attempt-2 `duration_s` span left open and recorded in decisions.md as an open nit |

### Observations (advisory, not defects)

- B1: README.md:177 (the docs table row for Pilot evidence) still says "every blocking gate red in real CI (9 draft PRs)", while README.md:209 and site/index.html:767 were corrected to "six blocking gate categories". It is the same overclaim in one remaining placement, so I list it. Whether to count it as ✗ is for the evaluator; I judged it advisory because the linked line-209 wording and EVIDENCE.md "Known limitations" state the true scope.
- B2: with `--expected-skip '^Homebrew formula'` in the shared item 2, a skipped `formula` job on the candidate SHA reads green for the cli series. RELEASING.md's cli section and `release-guard` on the `cli-v*` tag still require a `success` formula job, so the tag path is guarded; the CI item alone would not catch it.
- B3: the `duration_s` span nit for run 47225091072 attempt 2 is still open (accepted by the maintainer round).

Tests added this pass: none (the fix round's tests killed every non-equivalent mutant). owasp-reviewer: its earlier four low notes are fixed; no new input-handling surface beyond the regex option, which is validated (exit 2, tested). A re-run is optional.

---

## QE verdict: PASS (full mode, rigor production)        (gates measured at 983d362; the only later commit is this report)

Every check executed. Nothing BLOCKED. No defect. Two advisory observations (A1, A2) and one
test gap found and closed by a test I added.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| AC coverage | 18/18 mapped to the plan's Test strategy | 18/18 (see per-AC table) | ✓ |
| `pilot-evidence.test.py` | 0 failed | 104 passed, 0 failed (103 before my case) | ✓ |
| `releasing-doc.test.py` | 0 failed, 6 mutants fail | 7/7 passed | ✓ |
| `release-guard.test.py` | 0 failed | 37 passed, 0 failed | ✓ |
| `pilot-evidence.py lint EVIDENCE.md --data-dir docs/pilot/data` | LINT OK | LINT OK | ✓ |
| `check-docs.py` | consistent | 23 commands, 27 skills, 2 MCP, version 2.78.1 in sync | ✓ |
| `mise run check -- --quick` | green | rc 0, "all run checks passed, 3 skipped" (root-render/subdir-*/upgrade, prompt evals, generated-gates are skipped by `--quick` or off by default; a skip is not a pass) | ✓ |
| AC-3.4 wellforge | `git diff origin/main..HEAD -- gates/` empty; no quality-*/security-floor/commit-lint/linear-history workflow changed | gates/ empty; only workflow touched is `ci.yml` (release-guard + hook-fixtures run lines) | ✓ |
| AC-3.4 pilots | each case's files within plan, none under `.github/` | 9 PR heads compared to M0 `e73acf8` via the compare API: only test files / pom.xml / package.json+lockfile / one .kt / app.ts / README.md / wf003-side.txt / wf003-planted.txt | ✓ |
| Secret / PII hygiene | no api_key-shaped 40-char literal, no local path, no e-mail in EVIDENCE.md and data | 0 hits in EVIDENCE.md, `docs/pilot/data/`, ADRs, RELEASING.md; 0 hits for `api_key=<32+ alnum>` or 40-char non-hex tokens across the whole added diff | ✓ |
| Evidence vs GitHub API (read-only) | every sampled ID matches the record | about 30 runs and 10 PRs checked, all match (details below) | ✓ |
| Mutation spot-check of the tests | each mutant killed | 4 of 5 killed; the 5th (run-level conclusion) was a real gap, now killed | ✓ |
| Dependency audit / coverage % | n/a here | No new dependencies (stdlib Python scripts, no lockfile change); no coverage threshold applies to these scripts in CI. Not run, not applicable | n/a |

### Per-AC results

| AC | Proof run | Result |
|---|---|---|
| AC-1.1 | `feature-catalog.json`: done, QE PASS, security PASS, eval 81.6 (>= 80), ok true; unit cases for NOT DONE / BELOW 80 / NO SECURITY VERDICT / QE BLOCKED are in the 104 passing | ✓ |
| AC-1.2 | API: run 47282726219 push on `main` `f0685da` success; 47218318348 success; 47225091072 attempt 2 success, attempt 1 recorded as failure with job + step (osv-scanner, deps.dev outage). Not summarised as green; NOT GREEN rows kept | ✓ (green on the pushed SHA only after a re-run, stated as such) |
| AC-1.3 | sums recomputed: catalog 180636+1002910+1998160+252088+1068559 = 4,502,353 ms, turns 123, cost = final cumulative 24.84; storefront 1,605,754 ms, 145 turns, 8.10; SA-2 chain test (3.42, not 9.22) passes; mutant "sum per invocation" killed | ✓ |
| AC-2.1 | `feature-storefront.json` done + QE PASS; API: 47300941507 push `e73acf8` success; reds 47285388888 (`47c7d42`) and 47287161694 (`1c53e0d`) both confirmed failure | ✓ |
| AC-2.2 | EVIDENCE comparison table, every dollar figure appears in a data file (lint enforces; mutation test "hand-typed figure fails" passes); B-01 rows from `sessions-b01.json` | ✓ |
| AC-3.1 | all 10 case records: API job conclusion failure at exactly the expected step (one failed step each, equal to `expected_step`); `required_check` true; ruleset `main-policy` active, 16 required checks, `allow_merge_commit` false | ✓ |
| AC-3.2 | run ID, job, step and log line present for all 10; I re-fetched the failed-job logs of 1a, 1b, 2, 3a, 3b, 4a, 4b, 5, 6 and every quoted line is present verbatim; all PRs `closed`, `merged:false`; pilots `main` = `e73acf8` (= M0); no `wf003-neg-*` branch on the remote | ✓ |
| AC-3.3 | no case failed to go red; PR commit counts equal plan (1, and 3 for case 6) and each head SHA equals the frozen `head_sha`; FINDING-without-follow_up lint case passes | ✓ |
| AC-3.4 | see table above | ✓ |
| AC-4.1 | `upgrade-scratch.json`: both presets v1.1.0 -> v1.1.2, 6 files each, 0 markers, 0 `.rej`, all gate rc 0; I read the retained audit logs (vitest 3/3 passed, backend test ran 11 s) | ✓ (see A1) |
| AC-4.2 | API: `f134597`, `7eb51f7`, `2189a61`, `5fdd760` titles match; runs 46608802521 / 46608802158 at `4076f69` success; 6 heartbeat runs at `4076f69` are all `startup_failure` (IDs match the doc); post-v1.1.2 heartbeat 46628393760 success | ✓ |
| AC-5.1 | `docs/RELEASING.md` has Every series + template, gates, plugin, cli; pinned by 7/7 test | ✓ |
| AC-5.2 | cli section requires formula/success/release-guard and both RELEASING-CLI anchors; mutant "cli section without formula" fails | ✓ |
| AC-5.3 | API: 47167993493 workflow_dispatch `f1a5fbc` conclusion success (guard blind); 47175310794 `530664c` conclusion failure (fixed guard catches it). Guard fix present in ci.yml; 4 new release-guard cases (37 passed); mutating the guard condition makes 3 cases fail. decisions.md closed, VERSIONING cites both runs | ✓ |
| AC-5.4 | 6 mutated copies each fail; test runs in `check-all.sh` and ci.yml `hook-fixtures` (lines 1363, 1365); check-docs green | ✓ |
| AC-6.1 | `lint` OK on the real file | ✓ |
| AC-6.2 | Phase 7 block has 0 `☐`, ticked line cites B-08; `## Phase 52` links `docs/pilot/EVIDENCE.md`; `grep 'Phase 7' AGENTS.md` empty | ✓ |
| AC-6.3 | README docs table has RELEASING.md and pilot-evidence rows; "provisional, until the pilot calibrates it" gone; "four tag series"; site/index.html lines 855-856 link both pages and the pilot is stated; check-docs green | ✓ |

### Evidence cross-check against GitHub (read-only `gh api`, no writes)

Run IDs matched to the doc on workflow name, event, head SHA, attempt and conclusion:
47282726219, 47300941507, 47315640677, 47317479542, 47167993493, 47175310794, 47225091072
(now at attempt 2, success), 47287161694, 47285388888, 46608802521, 46608802158 (via sha list),
47218318348, 47299523579, the other 8 case runs, 6 heartbeat startup_failure runs, plus the
post-v1.1.2 heartbeat. Wall times in the doc agree with `run_started_at..updated_at` to within
about 4 s (the doc uses job spans). Branches on the pilots remote: `main`, `wf003-catalog`,
`wf003-storefront`; no case branch left.

### Tests added (committed 983d362)

- `scripts/tests/pilot-evidence.test.py`: "a run that ended startup_failure with zero jobs is NOT
  GREEN". Found by mutation: deleting the run-level `conclusion != success` check in
  `run_problems` left all 103 tests green, yet a startup_failure run (exactly what happened to the
  heartbeats at `4076f69`) has no failed job, so a jobs-only check would call it green. Verified
  red with the mutation applied (1 failed) and green without (104 passed). Production code restored.

### Defects

None.

### Observations (advisory, not defects; owners named)

- A1 (owner: devops / T5 follow-up): in the scratch upgrade the `backend:build` gate task is
  recorded rc 0 in 0 s because mise printed "sources up-to-date, skipping" (the test task had just
  built it), and `frontend:test` logs show router stack traces on stderr with rc 0 and 3/3 tests
  passed. The gate result stands, but "backend:build rc 0" is a skip, not a fresh build. EVIDENCE.md
  already limits the claim to "template step, not gates bump".
- A2 (owner: devops): `specs/20261203-pilot-release-readiness/plan.md` (lines 114-117, 177, 269)
  and `decisions.md` carry absolute local paths (`<home>/...`). EVIDENCE.md and the data are
  clean, which is what the lint covers, so this is outside AC-6.1, but those spec files are
  committed.
- A3 (owner: maintainer): the AC-1.2 and AC-2.1 reading "every workflow ... concludes success" is
  met only after re-runs/fixes (catalog run 47225091072 attempt 1 red, storefront two red PR runs).
  The record says so plainly, which is what the AC requires; stated here so the reader of the
  verdict does not assume first-attempt green. Run 47287161694 is cited from decisions.md with
  no data file (declared in Known limitations); API shows head `1c53e0d`, failure, so it could be
  collected.
- The planted secret value is not in the repository or the audit logs I checked; it persists in
  GitHub's `refs/pull/11/head` as EVIDENCE.md discloses. I could not independently scan that ref
  (no betterleaks/gitleaks installed here and the commit is not in this clone).

### Environment faults

None. `copier` available via the ts-migration venv; `gh` authenticated; no worktree-only failures.

### Blocked

None.

### Security

The feature handles a planted credential-shaped string, `gh` calls, and personal-data-bearing
session files. An `owasp-reviewer` pass is recommended (plan.md "Security" calls for it) if it
has not already run; I did not invoke it. This QE found no leak in the committed record.
