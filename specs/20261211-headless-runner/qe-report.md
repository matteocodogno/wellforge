# QE report: WF-009 headless runner and minimal scheduler

Mode: full (production rigor, critical risk). Final re-check of product candidate `7cafce1`; this record is written at `1d5ce6e`. `git diff 7cafce1 1d5ce6e --stat` shows only `README.md`, `site/index.html`, `specs/20261211-headless-runner/linux-acceptance.md` (section 11) and `specs/20261211-headless-runner/tasks.md` (one note line), so every product measurement below applies to the record head too. Working tree clean at measurement.

History: supersedes the FAIL at `81c15f2` (product `a10d5fb`). Local runs: macOS arm64, Python 3.13.18, Docker Desktop. No model was called, the opt-in live test stayed skipped, no CI was triggered, no product or test code was changed, and QE added no test.

## QE verdict: FAIL   (measured at 1d5ce6e; product 7cafce1)

Four of the five earlier defects are closed with executed evidence. The verdict is FAIL because of one remaining defect: the delivery mutant `delivery:forge-case-walk-dropped` still survives, on macOS and on Linux. The Linux run refutes the case-insensitive-filesystem hypothesis. The cause is a second layer that makes the mutated check redundant (Defect 1, low severity, a test/mutants-bookkeeping fix of a few lines). It is the only red row. It cannot be waived by QE.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| AC coverage (35 ACs, spec amended: AC-2.2, 5.1, 9.1, 12.1, 12.2) | 35/35 met | 35 met (3.4 and 4.6 unit-only, as before); AC-12.1 deadline item reported unverified live, accepted by the AC's own wording (see below) | PASS |
| AC-5.1 / D-NATCONT-1: native + container refused at submit | refused before any row, fetch, readiness, credential | forgesched-policy 529/0: all 4 policies x 3 node profiles refused `verification_unavailable` / `native_history_unavailable`, journaled, run rows unchanged, 0 readiness calls, 0 base fetches, 0 spec reads; full+container still accepted; native+host still accepted. Dispatch layer pinned separately (stored request rewritten to container). request suite 521/0 (was 535: 14 native+container cases moved out to policy, read in the diff) | PASS |
| Old Defect 4: n/a scenario labelled pass | distinct label, excluded from counts | re-run here: 11 container scenarios print `n/a` with a reason, `verified: 7 pass, 0 FAIL; not applicable (not counted): 11`. CI attempt 2: `verified: 20 pass, 0 FAIL; not applicable (not counted): 12`, `171 passed, 0 failed` | PASS |
| AC-9.1 / D-AUTH-1: login refused off Linux | actionable `harness_unavailable` before any process | observed here: with an executable stand-in for `claude` on darwin, `readiness()` returns `harness_unavailable` and an action naming D-AUTH-1, the Keychain cause and the way forward (Linux node, fake harness); stand-in never run (tests assert no process). adapter suite 35/0. Spec, INSTALLATION.md and FEATURES.md amended | PASS |
| Observed macOS failure preserved | stays failed, not reclassified | the 2026-12-11 entry is still in decisions.md; spec says "no macOS authentication success is claimed"; AC-9.1 is met by the refusal, AC-12.1's live run is scoped to Linux | PASS |
| AC-12.1 / D-SETTINGS-1 live evidence at the new invocation | all items observed or reported unverified | raw evidence read and cross-checked (table below) | PASS (limits stated) |
| CI run 49017733331 at 7cafce1 | all jobs green | attempt 1: 58 green, 3 skipped by design, 1 failed (PIT mutation job, Maven Central 429, unrelated). Attempt 2 (rerun of failed jobs, same SHA): 59 green, 3 skipped, 0 failed, includes "forgesched scenarios (Linux)" and "Claude Code settings boundary (pinned CLI 2.1.334, fake API, hostile repository)" | PASS (one operator-authorized rerun on a documented external 429) |
| Local suites at 1d5ce6e | all pass | adapter 35/0, request 521/0, history 13/0, supervisor 157/0, gateway 161/0, accounting 28/0, scheduler 120/0, workflow-compat 178/0, policy 529/0, delivery 392/0, ownership 29/0, privstate 55/0. Live test: SKIPPED (opt-in, paid) | PASS (skip not counted as a pass) |
| forgesched-scenarios on macOS (host + container on Docker Desktop, `WF_REQUIRE_DOCKER=1`) | all verified pass | `51 passed, 0 failed`; 7 verified pass, 11 n/a (labelled, uncounted); container: s02, s05b, s13, s16, s12; host: s11 (`needs_human`), s12; no `wf-net-*` network left. A first run without the Docker socket env skipped the container half; it is not counted | PASS |
| forgesched-mutants.py on macOS | 0 unexplained survivors | 131 mutants: 129 killed, 1 documented equivalent, **1 survivor** `delivery:forge-case-walk-dropped`, exit 1 | **FAIL** (Defect 1) |
| Same mutant on Linux (python:3.13 container, case-sensitive overlay fs, git 2.47) | killed | the mutated line applied to a Linux copy of the tree: delivery suite `393 passed, 0 failed`, same as unmutated. Survives on Linux too | **FAIL** (Defect 1) |
| Privacy at the branch tip | no local username, path or VM identifier | tip grep (tracked files at HEAD): the local username appears in no file added on this branch; the acceptance VM and runner account names do not occur in the tip; remaining `/Users/`, `/private/tmp`, `.lima` occurrences in branch-added lines are generic patterns or `<placeholder>` text (a secret-shape regex, a sticky-tmp check, `<lima-home>`). Historical commits 5f0421a, e5e6772, 61b6c5e still carry the earlier exposure: reported, no rewrite per the operator | PASS (tip); history exposure reported |
| Security floor | 0 findings | no secret shape in the committed live evidence summary; live run `credential_exposures` 0; argv sample has 0 credential-shape hits (2 samples, flag names and fixed values only). Independent security re-check (reported to me, not re-run): PASS WITH NOTES, 0 critical/high/medium, 5 low | PASS |
| Lint / typecheck / coverage | n/a | no gate covers these Python scripts in check-all; `check-all --quick` was run by the maintainer (5 skips), not re-run here | n/a |

## Defects

1. **A delivery mutant survives on both platforms: `delivery:forge-case-walk-dropped` (test/bookkeeping gap, low). Open. Owner: backend-dev.**
   - Observed: macOS run, 131 mutants, 1 unexplained survivor, exit 1. Linux run (case-sensitive filesystem): the same mutation, applied by hand to a Linux copy, passes the delivery suite 393/0. The case-insensitive-filesystem hypothesis from the earlier report is **refuted**.
   - Cause (read in `forgesched/delivery.py`, consistent with the Linux result): the mutated check in `_walk` (top-level name that folds to `.forge`) has a second layer, `_with_input_forge`, which raises the same refusal code `forge_case` on the root entries before the tree is written. Test X2 asserts only the code, so both layers give the same observable result. The walk check is redundant defense in depth, so the mutant is behaviorally equivalent in outcome. It differs only in how early the refusal happens and in the stage it names. This reading is inferred from the code plus the passing suite, not shown by a separate test.
   - Not a security hole as measured: a hostile `.Forge` is refused either way (X2 passes with the mutation).
   - T8's done-when ("the mutants script kills every listed mutant") does not hold at this commit.
   - Fix options, none by QE: (a) add the mutant to `EQUIVALENT` in `forgesched-mutants.py` with the second-layer reason; or (b) a test that distinguishes the early refusal (for example one that asserts the refusal happens before blobs are staged, or the reported stage or path), killing the mutant; or (c) delete the redundant walk check and its mutant. Do not just delete the mutant. A row-only QE re-run follows.

## Closed defects from the previous report

| Old | What | Evidence of closure | Status |
|---|---|---|---|
| 1 (AC-5.1, D-NATCONT-1) | native + container admitted at submit | policy 529/0 submit-refusal block (rows unchanged, no fetch, no spec read, no readiness); s16 passes on macOS container and in CI; spec AC-2.2, AC-5.1, AC-12.2 amended; the dispatch layers unchanged. Missed earlier: nothing. Not new since the fix | closed |
| 2 (AC-9.1 macOS, D-AUTH-1) | named login action does not work on macOS | refusal before any probe or process with an honest action; spec and docs amended; observed failure kept as the evidence, no success claimed. This is a scope decision recorded by the operator, not a fix of macOS authentication: macOS live subscription stays unsupported | closed as a stated scope limit |
| 3 | forge-case-walk mutant survives | still survives, now on Linux as well: see Defect 1 | **open** (hypothesis refuted, cause identified) |
| 4 (TD-SCEN-NA) | n/a scenario counted as pass | distinct `n/a` label and separate count in macOS and CI output | closed |
| 5 (privacy) | local names and paths in committed spec files | tip clean (above). History not rewritten, by decision | closed at the tip; history exposure remains and is reported |

## AC-12.1 live evidence at the new invocation (window 3, 7cafce1)

Raw evidence read from `<local scratch dir>/wf009-w3/` (live-evidence.json, facts.jsonl, argv-sample.jsonl, readiness-live.log, rehearsal-result.log, live-result.log, ev2.log, ev3.log, final.log, verify2.log). It matches section 11 of linux-acceptance.md on every claim I checked.

| Item | Observed in the raw files | Result |
|---|---|---|
| Readiness | `adapter readiness: True None`; probe with empty HOME, `loggedIn True authMethod claude.ai`; API-key-like variables 0; controls probe `controls ok missing [] setting_sources user`; after logout `loggedIn False` | observed |
| Launch config | argv samples for both attempts: `--setting-sources user`, `--strict-mcp-config`, `--settings {"disableAllHooks":true}`, `--permission-prompts none`, `--output-format stream-json`; execute `acceptEdits`, review `dontAsk`; flag names and fixed values only | observed (the sample is a /proc sample while the attempts ran) |
| Execute + independent review | execute succeeded (21 s), review succeeded (19 s), PASS cited `src/hello.test.ts:6` against `src/hello.ts:2`; the review states it could not run pnpm | observed |
| Gate verdict | verify `accepted`, 10 checks, all `reused=no`, all pass; rehearsal with the fake harness and the same gates also `accepted` | observed |
| Stream and session identity | the session id in each attempt's usage row equals the id requested for that execute and review task (compared in live-evidence.json); `harness_state`/events columns stay empty (same as window 2) | observed (attempt summary only) |
| Model, usage, cost | model `claude-opus-5-5`; usage rows 12/1601/180782/22645 and 10/1517/143358/21521; estimate $0.249 + $0.231 kept as `estimate`, actual not claimed | observed |
| Effort | `unknown` in every row | reported unverified, as the AC requires |
| Deadline | `attempt.deadline_set` x4 in the journal; deadlines = claim + 900 s under a 3600 s run deadline; both harness attempts ended in about 20 s. **Enforcement not exercised live** | configured and respected; kill not observed live |
| Termination | 4 obligations opened and released; both stores reconciled (6 attempts succeeded, runs closed) | observed |
| Credential absence | `credential_exposures` 0; argv sample 0 credential-shape hits; evidence export scanned clean (maintainer, log read) | observed |

**Does AC-12.1 require live deadline enforcement?** No. The AC lists the items a live run verifies and says "anything it cannot verify is reported unverified." The deadline kill is reported as not exercised live, and the timeout path is verified in the fake-harness scenario s05 (host backend, Linux CI attempt 2: pass in 37.3 s; not applicable on the container backend now, see below). I judge this met by the AC's own wording. A reader must not take the deadline row as "enforced live".

Notes on the record (not defects):
- Section 11 says no runner process remained after serve stopped, but the raw final.log line is `<runner-user> processes left: 1`. This is the same count seen in window 2; the earlier cause (the counting pipeline's own process) is likely but is still not shown. The claim in the record is a little stronger than its evidence. Owner: main loop, reword.
- The independent security notes F1 and F2 are in decisions.md; F3 (the controls probe checks flag names only), F4 (CI supply chain, partly applied) and F5 (Read can reach the config dir, pre-existing) are not in decisions.md as far as I could find. Owner: main loop, record them before the eval, since the eval input should carry them.
- Container backend coverage shrank by design: the timeout, restart, retry, approval and terminal-outcome scenarios (s03, s04, s05, s06, s07, s09, s10) are n/a on the container backend now and run on host only; the container backend is verified on s02, s05b, s13, s16, s12. This follows from AC-12.2 as amended and is not a defect, but it means "container + real worker kill at a deadline" has no scenario.
- Spec AC-12.1's last paragraph ("a live run through the scheduler on this node ends in `needs_human`") now refers to a macOS run with the fake harness, since a macOS live subscription run is refused. It reads correctly only with the amendment text above it.

## Per-AC results (at 7cafce1)

| AC | Evidence | Result |
|---|---|---|
| 1.1 to 1.3 | s01 (host, CI), s15, live run accepted twice (rehearsal and live) | pass |
| 2.1, 2.3 | s02 (mac container and CI), request 521/0 | pass |
| 2.2 (amended) | s15 host in CI (accepted, rejected, incomplete cases); live gate exit 0 gave `accepted`; native + container is refused (AC-5.1) | pass |
| 3.1 to 3.4 | s03 (CI host), scheduler 120/0 (3.4 unit only) | pass |
| 4.1 to 4.6 | s04, s05, s11 (mac host `needs_human`), supervisor 157/0, ownership 29/0 (4.6 unit only) | pass |
| 5.1 (amended) | see table; s05b, s09, s16 | pass |
| 6.1 to 6.3 | policy 529/0, s06 (CI host) | pass |
| 7.1 to 7.3, 8.1 to 8.4 | gateway 161/0, s07, s08, s10 | pass |
| 9.1 (amended) | adapter 35/0, s09, s12, macOS readiness refusal observed | pass |
| 10.1 | s10, supervisor | pass |
| 11.1 to 11.4 | accounting 28/0, live usage rows, export scan | pass |
| 12.1 (amended) | live evidence above; settings-boundary job green in CI attempt 2 (pinned CLI, fake API, hostile repository) | pass (deadline and effort reported unverified live) |
| 12.2 (amended) | macOS container+host 51/0 here; Linux CI 171/0 (20 verified pass, 12 n/a uncounted) | pass |

## Environment faults

- Running the mutants script in a stock `python:3.13` image fails its own baseline (SQLite 3.46 under the suite's 3.51.3 floor, no pyyaml). That is the image, not the product. I applied the one mutation to a Linux copy and ran only the delivery suite, which does not need them.
- The first macOS scenarios run skipped the container half because `WF_DOCKER_SOCKET` was not set. Re-run with the socket and `WF_REQUIRE_DOCKER=1` (above).

## Blocked rows

None. `check-all --quick` was not re-run here (maintainer log: passed at the 7cafce1 pre-commit tree, 5 skips). The settings-boundary suite, which needs the npm registry, was not run locally; its CI job passed.

## Recommendations and blockers

- Defect 1 blocks `done` and T12 closure (QE verdict FAIL). It is small and test-only. After it is dispositioned, a row-only QE re-run (mutants script on macOS plus the Linux copy) should turn this PASS; nothing else is open.
- Closed with the owner's explicit scope decision, not "fixed": macOS live subscription authentication. If the maintainers intended AC-9.1 to be met by making macOS work, that is still undone.
- An owasp-reviewer pass already ran this round (PASS WITH NOTES, 5 low); a new one is needed only if Defect 1's fix touches the delivery check itself (option c).
- Not run: any model call, any CI, any macOS live run, Codex.
