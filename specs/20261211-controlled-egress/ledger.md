# WF-008C ledger: remediation rounds, workflow executions, paid D7 attempts, amendments, PASS counts

Sources: `specs/20261211-controlled-egress/integration.md` (cited as `L<n>`, its line numbers), `decisions.md`
(cited as `dec L<n>`), `qe-report.md`, `eval-report.md`, the host evidence files `evidence-wfg1-*.txt` (G1 state
directory) and the host post-phase output logs under `watch/`. Built only from what these files say. Where the record
is ambiguous or silent, that is stated and not resolved. "Operator" is the authorizing human throughout (the record
calls the same role "maintainer" in the early design decisions).

## 1. Remediation rounds

### 1a. Rounds as the record numbers them (1-21), plus the implementation rounds

| # (record) | Kind | Authorization (who, date, where) | Section | Scope (one line) | Outcome |
|---|---|---|---|---|---|
| impl. 1 | implementation | operator, "Complete WF-008C", 2026-12-13 (L865-L870) | §7.1-§7.4 | the completion round: node, sched, history, dist tracks (L954-L962) | ledger "implementation 1/1 done" (L899-L900); first integration CI (run 3) failed (L884) |
| 1 | product (+ test) | operator, 2026-12-13: initially "at most two focused remediation rounds" (L866-L868), raised to 3 (L896-L899) | §7.9 (L1115) | two `native-gate.py` defects (delegated prepare, `docs/**` footprint), controller `NameError`, `forgeworker-a1` TMPDIR; gate-runtime digest moved, republish required (L1117-L1143) | publication 4 (run 4) success; CI run 5 failed (L885-L886) |
| 2 | product (+ fixture, test) | same (cap 3) | §7.11 (L1170) | H1 fixture order; supervisor verify gate at depth 2 (product); Docker-free RG replay; H1 check fix; pyyaml-free fallback (L1172-L1206) | CI run 6 failed on one check plus hooks (L887) |
| 3 | product (+ test, CI placement) | same (cap 3); "the last authorized round" (L1208) | §7.12 (L1208) | network-attachment check; sticky-`/tmp` suites; D-NATCONT-1 widening lands (L1210-L1227) | CI run 7 success (L888); stop §7.13 with all 3 rounds used (L1249-L1252) |
| impl. 2 | implementation | operator, 2026-12-14: "one focused implementation round", budgets raised to 11 runs / 5 rounds (dec L481-L485) | §7.14 (L1297) | installed-node closure, tracks A-D (G-A wiring, bundle, real-daemon I11a/I12a-c, installed acceptance) | CI run 8 failed (L889) |
| 4 | test-only (test helper, CI provisioning) | operator 2026-12-14 (cap 5, dec L484; L1317) | §7.14 (L1295) | `RAW.exists` route; arm-runner staging and ACL audit; suite placement; e2e doctor check by row; "none in the product" (L1297-L1315) | CI run 9 failed; "remediation 4 of 5" (L890, L1317) |
| 5 | driver-only + test-only | same; "The last authorized remediation round" (L1322) | §7.15 (L1320) | umask in driver; e2e capability rows; four G1-driver blockers from the pre-G1 rehearsal; post-image phase review fixes (L1322-L1353) | CI run 10 failed; stop §7.16, "remediation budget (5 of 5) is spent" (L891, L1361-L1362) |
| 6 | product (+ driver, CI) | operator 2026-12-14, option A; caps 14 runs / 7 rounds, "this is the sixth" (L1396-L1399; dec L564-L565) | §7.17 (L1396) | classic image store (WF-008B amendment); CI token on stdin; e2e doctor check; harness phase; product data-root reader fix found by the pre-CI rehearsal (L1400-L1436) | CI run 11 failed on the pin check (L892) |
| 7 | republication / re-pin (no code change) | operator 2026-12-16, "republish as-is" (L1440-L1443; dec L567-L582: "part of remediation round 7 of 7") | §7.18-§7.19 (L1438, L1457) | republish worker and history verifier after the 2.83.0 release moved the gate-runtime digest | publication 5 (run 12) success; CI run 13 failed at execute; stop §7.20, "remediation round 7 of 7 is spent" (L1494-L1495) |
| 8 | diagnostic (driver tooling) | operator 2026-12-16, "Installed-node diagnostic closure", caps 17 runs / 10 rounds (L1528-L1529; dec L590-L621) | §7.21 (L1526) | `diag` record, collection on every exit path, `repro`/`redeploy`/`wrapup` phases, regression test (L1530-L1557) | no workflow run in this round (L1529) |
| 9 | product (+ driver fix 9d5caac counted "inside round 9", L1593) | same | §7.22 (L1559) | supervisor launched credential attempts with `stdin_protocol none`; now `bootstrap` when a credential is required (L1561-L1589) | reproduced and fixed on the diagnostic guest |
| 10 | product (+ driver fixes) | same; operator later accepted "the round-10 accounting" (L1698-L1703) | §7.23 (L1591) | missing `grant_notes` (product); `left_wf` listing; bytecode variable; third product defect K8 credentials directory (product, "inside round 10", L1645) | local end-to-end accepted (L1629-L1637); CI run 14 (L1666) |
| 11 | product (+ driver, judge) | operator 2026-12-17: "one focused remediation round (11 of 11)" (L2143) | §7.34 (L2141) | review attempt gets base-to-head depth (product); fixture judge by provenance; turn judge counts model responses; `d7revoke` without pipe | rehearsal part a STOPPED (L2228-L2241); combined evidence accepted (L2265); CI run 16 green (L2289); paid run 3 FAIL (L2302) |
| 12 | product (scheduler, review prompt; + fixture wording) | operator 2026-12-19: "One focused remediation round (12 of 12)" (L2372) | §7.39 (L2370) | runner-preparation provenance stated to the reviewer; prompt steps 3 and 6; AC-1 fixture wording (L2384-L2400) | CI run 17 green (L2446); D7 PASS on the replacement attempt (L2485) |
| 13 | driver-only | operator 2026-12-20: "remediation round 13 of 13", G1 evidence only (L2532-L2534) | §7.44 (L2530) | complete G1 acceptance matrix: 22 driver phases, judges, traceability (L2536-L2556) | CI run 18 green; G1 window `wfg1-04bda561` FAIL at `k3`, closed incomplete (L2560-L2621) |
| 14 | driver-only | operator 2026-12-21: "one more driver-only remediation round" (L2721) | §7.47 (L2720) | disjoint K3/K3dual footprints, co-liveness from the daemon event stream, event-based judge (L2721-L2841) | `k3` passed in the `00d02b0` window (`wfg1-591ce867`); `k3dual` FAIL (L2845-L2849) |
| 15 | driver-only | operator 2026-12-21, "Approved, round 15, driver-only" (L2859) | §7.48 (L2843) | allowed relay line attributed to the product's pre-launch probe (L2865-L2880) | `k3dual`, `k4n`, `k5d`, `h2` passed; H3 stopped (L2887-L2892) |
| 16 | driver-only | operator 2026-12-21, "Approved, round 16, driver-only" (L2901) | §7.49 (L2882) | K5 consumed moved from H3 into a new `k5c` scenario (L2906-L2921) | `h3` and `k5c` passed; H4 stopped (L2925-L2936) |
| 17 | driver-only | operator 2026-12-21, "round 17, driver-only, resume" (L2938) | §7.50 (L2923) | H4 `file://` clones under the A20 root conversion; a second fix "completed in the same round" (L2940-L2952) | H4 passed; `fwdkill` reader crashed (L2956) |
| 18 | driver-only | operator decision, undated in the record (L2956) | §7.51 (L2954) | store reader as root (`_db_path` fallback) | `fwdkill` one check failed (L2960) |
| 19 | driver-only | operator decision, undated (L2960) | §7.52 (L2958) | controller outcome from the durable journal, not `result.json` | `fwdkill` passed; `exitslice` failed (L2964) |
| 20 | driver-only | operator decision, undated (L2964) | §7.53 (L2962) | identity-bound fault injection and judges (`bound_one`, `--killed-id`) (L2966-L2973) | `00d02b0` window closed out of time (L2975); next window on `4201d44` passed through `cancelloss`, then `net` 5.2b FAIL (L2979) |
| 21 | driver-only (diagnostic continuation) | operator 2026-12-21, option B (L2981) | §7.54 (L2977) | `G1_DIAGNOSTIC_CONTINUE`, `G1_SKIP_PHASES`, withheld host-directed `nonglobal` names (L2983-L2986) | diagnostic continuation complete: PASS 819, FAIL 2, BLOCKED 1, NOT-RUN 3; G1 not green (L2990-L2998) |

How the record counts these:
- The cap language ("N of N") stops at round 13 (L2532). Rounds 14-21 are each separately approved and numbered, but
  no cumulative cap is restated for them.
- **Round-10 accounting ambiguity, as recorded (not resolved here).** The record counts the K8 credential-revocation fix
  (`28147b6`) inside round 10 (L1663-L1664). The operator accepted that accounting on 2026-12-16 and kept the
  ambiguity on record: the fix came after round 10's first fix, during the same local acceptance pass and before any
  further CI run, and "under a stricter count it would have been an eleventh round" (L1698-L1703). Under that stricter
  count every later number would shift by one. The record keeps the lenient numbering.
- Round 9 also contains a driver fix (`9d5caac`, L1593). Round 10 contains three driver fixes and two product defects
  (L1623, L1639, L1645). Round 17 contains two fixes (L2946).
- **Inside round 13's window, not separately numbered:** the K7 judge amendment (L2573), the `wait_worker` binding
  (L2582-L2587), the A20 root conversion of the driver helpers (L2597-L2621) and the `a20_quiesced` bracket with its
  security and QE fixes (L2623-L2690). The record does not say whether these count as part of round 13 or as
  something else.

### 1b. Separately authorized rounds after §7.55 (not numbered by the record)

| Record label | Kind | Authorization | Section | Scope | Outcome |
|---|---|---|---|---|---|
| "Product remediation of 5.2b (one round)" | product | operator 2026-12-22 (L3000) | §7.56 | Linux egress guard (`forgenode/egressguard.py`, nftables) | invalidates all installed-node G1 evidence §7.25-§7.55 (L3207-L3216); CI 51039448742 failed (L3269) |
| "Product round (epoch recovery)" | product | operator 2026-12-22 (L3305) | §7.59 | node starts the next epoch before ready and before every dispatch | local guard restart PASS; new guard `loss` defect found (L3331-L3336) |
| "Product round (durable fail-closed)" | product | operator 2026-12-22 (L3340) | §7.60 | durable fail-closed marker, `recover`, user-manager stop timeout drop-in | local acceptance PASS; new epoch-cap defect found (L3372-L3380) |
| "Product round (durable epoch allocation)" | product | operator 2026-12-22 (L3384) | §7.61 | monotonic `canary_seq` | local acceptance PASS (L3405-L3415); CI 51125494863 failed (L3418) |
| "one bounded diagnostic remediation round" | diagnostic (driver and CI only) | operator 2026-12-22 (L3439-L3441) | §7.63 | guard-restart capture, canary provenance judge, runner resolver step, `node-diagnostic.yml` | diagnostic run 51291075592: 199 PASS, 1 FAIL; cause of the CI-only gap identified (L3486-L3509) |
| "Product round" | product | operator 2026-12-23 (L3513) | §7.64 | fresh runtime directory per guard restart; the node `Requires=` its user manager | targeted run 51372551851 FAIL (driver proxy) (L3552-L3580) |
| "Driver-only round" | driver-only | operator-approved, undated (L3584) | §7.64.2 | mount-id proxy replaced by marker, invocation id and PID 1's journal | targeted run 51389927804 PASS; full run 51396241879 success (L3599, L3609) |

How the record counts these: each is authorized as "one bounded round" and none gets a number or a cumulative cap.
§7.57 item 5 (2026-12-22) sets a separate policy of "at most three" driver-only rounds for the new G1 window (L3238-L3240).
The record never says how many of those three were used. The §7.64.2 round is the only one labelled "driver-only
round" after that decision.

### 1c. Changes the record explicitly does not count as rounds (for completeness)

- §7.26 G2 preparation, "planned preparation, not a remediation round. Rounds stay at 10 of 10" (L1741). It
  nevertheless contains a **product change**: the adapter's `--max-turns` / `max_output_tokens` and the wiring entry
  (L1743-L1749). In the record's own words, "Option 1 was proposed as 'the product code wouldn't change'. That was
  wrong" (L1743).
- §7.29 fixture and driver amendment, limited to "the fixture, the driver and the records" (L1936-L1943).
- §7.31 "acceptance configuration amendment, not a product remediation" (L2010-L2013).
- §7.57 net-probe driver change, "before the window, not a remediation round" (L3243).
- §7.59 Tomcat fix (`82921c0`, cherry-picked as `f5b9ef0`): a separate maintenance fix of the spring-kotlin-react
  template, authorized as such and outside the feature's scope (L3305-L3306, L3314-L3315).
- Unnumbered driver and host changes made during authorized windows: §7.64.3 reboot step (`630b22f`, `8d91469`,
  L3613-L3640); §7.64.4 driver at `610a176` ("suites on the pinned image, operator decision", L3647-L3648); §7.64.5
  test-image route and the Goose_Bay false-positive fix (L3687-L3732); §7.64.6 host newline fix `1d122f4` (operator
  decision 2026-12-26, L3758-L3761); §7.64.7 the `g2r` rehearsal mode and its two fixes (L3787-L3843).

### 1d. Remediation cap as it evolved

| From | To | Date | Where |
|---|---|---|---|
| (none) | 2 focused remediation rounds (+1 implementation round) | 2026-12-13 | L866-L868 |
| 2 | 3 | 2026-12-13 ("Autonomous WF-008C completion", after run 4) | L896-L899 |
| 3 | 5 | 2026-12-14 | dec L484; L1317 |
| 5 | 7 | 2026-12-14 (option A) | L1398; dec L564-L565 |
| 7 | 10 | 2026-12-16 | L1528-L1529; dec L620-L621 |
| 10 | 11 | 2026-12-17 | L2143 |
| 11 | 12 | 2026-12-19 | L2372 |
| 12 | 13 | 2026-12-20 | L2532 |
| 13 | one more per approval (14 to 21), no restated cap | 2026-12-21 for rounds 14-17 and 21; rounds 18-20 undated | L2721, L2859, L2901, L2938, L2956, L2960, L2964, L2981 |
| n/a | individually authorized product, diagnostic and driver rounds, plus "at most three" driver-only rounds for the new window | 2026-12-22 to 2026-12-23 | L3000, L3238, L3305, L3340, L3384, L3441, L3513, L3584 |

## 2. Workflow (CI) executions

### 2a. Executions the record numbers (budget counter)

| # | Run id | Commit | Workflow | Result | Where |
|---|---|---|---|---|---|
| 1 | 49157250581 | 7752fa3 | images-publish | failed closed: packages PUBLIC (incident §7.5) | L882, L970 |
| 2 | 49168847610 | 34c1e18 | images-publish | success (publication 2) | L883, L1093 |
| 3 | 49172013494 | fb40007 | ci (dispatch) | failed | L884 |
| 4 | 49177442391 | b1900bb | images-publish | success ("Publication 4") | L885, L1145 |
| 5 | 49183563608 | 2d449db | ci | failed (61/2/3) | L886 |
| 6 | 49196886448 | 0cc5582 | ci | failed (61/2/3) | L887 |
| 7 | 49204713229 | 77397d4 | ci | success | L888 |
| 8 | 49266652989 | b826051 | ci | failure | L889 |
| 9 | 49272372774 | c59882d | ci | failure | L890 |
| 10 | 49280151093 | 9431bff | ci | failure | L891 |
| 11 | 49767044270 | 6b21d00 | ci | failure (pin check) | L892 |
| 12 | 49778743855 | 4ccc752 | images-publish | success ("Publication 5") | L893, L1457 |
| 13 | 49784113804 | b49e888 | ci | failure (execute) | L894 |
| 14 | 49848881820 (from GitHub; not in the record) | 28147b6 | ci (dispatch, branch `wf008c-integration-r14`) | non-green: 62 success, 3 skipped, 1 failed (Maven Central 429, external), 1 cancelled (macOS runner); every WF-008C job succeeded | L1666-L1706 |
| 15 | 49915507105 (from GitHub; not in the record) | ec49143 | ci (dispatch, `wf008c-integration-r15`) | green, 65 success | L1802-L1810 |
| 16 | 50106089555 | 722225e | ci | green, 65 success | L2287-L2300 |
| 17 | 50471662234 | 43dfe3a | ci (dispatch) | green, 65 success | L2444-L2455 |
| 18 | 50617685439 (from GitHub; not in the record) | afafd33 | ci | green ("attempt 2 of the mutation gate after a Maven Central 429") | L2533-L2534, L2560-L2561 |
| (19) | — | — | — | reserved for the final protected PR; not executed | L2534, L2726 |

Publication labels: of the four publication runs, the record labels three: "Publication 2" (run 2), "Publication 4" (run 4,
pushed to publish/images-wf008c-3) and "Publication 5" (run 12); run 1 is unlabelled. There is no "Publication 3". The labels do not follow a sequential publication count. Run 12
pushed to the branch `publish/images-wf008c-4` (L893).

### 2b. Executions after the counter, each separately authorized, not numbered

| Order | Run id | Commit | Workflow | Result | Authorization / where |
|---|---|---|---|---|---|
| A | 51039448742 | a846e41 | ci | FAILED (62 success, 2 failure, 1 cancelled) | "One CI run on the candidate (beyond the 19 authorized)", operator 2026-12-22 (L3223, L3231); L3269 |
| B | 51125494863 | 002060d | ci | FAILED (2 WF-008C failures) | called "the one authorized integration run" (L3418, L3437). **The record does not state when or where it was authorized.** §7.59-§7.61 only require local evidence before any CI. |
| C | 51291075592 | 128785d | node-diagnostic (branch `diagnostic/node-wf008c-763`) | e2e passed; installed acceptance 199 PASS, 1 FAIL | §7.63, operator 2026-12-22, "the only CI execution of this round" (L3441, L3486) |
| D | 51372551851 | bb7fc08 | node-diagnostic (`diagnostic/node-wf008c-764`) | FAIL, 202 PASS, 1 FAIL (driver proxy) | §7.64, operator 2026-12-23 (L3513, L3552-L3556) |
| E | 51389927804 | 429cf50 | node-diagnostic (node jobs only) | PASS, 274 PASS, 0 FAIL | §7.64.2 (L3580, L3599); the approval of this extra targeted run is not recorded (L3580 states only that it is needed; §7.64.2 L3584 is undated) |
| F | 51396241879 | 429cf50 | ci (full integration) | success, 65 jobs | §7.64 authorization, after D/E (L3513-L3515, L3609) |
| G | 51687516826 | f6c8fe5 | test-image (`diagnostic/test-image-*`) | FAILED (false positive, Goose_Bay); "the authorized run is consumed" | operator 2026-12-24, option 1 (L3685, L3725-L3732) |
| H | 51851993442 | 1144afa | test-image | success | operator 2026-12-25 (L3736, L3747) |

Totals: 18 numbered executions (4 images-publish, 14 ci) plus 8 unnumbered (3 ci, 3 node-diagnostic, 2 test-image),
**26 explicitly started workflow executions**. The final protected-PR execution is still reserved. Green or successful:
numbered 2, 4, 7, 12, 15, 16, 17, 18 and unnumbered C (e2e only, overall FAIL), E, F, H. Integration `ci` runs fully
green: 7, 15, 16, 17, 18, F.

### 2c. CI cap as it evolved

| From | To | Date | Where |
|---|---|---|---|
| (none) | 5 explicitly started CI or image-publication runs | 2026-12-13 | L896 |
| 5 | 8 (at least one kept for the final PR) | 2026-12-13 | L896-L898 |
| 8 | 11 | 2026-12-14 | dec L484; L1317 |
| 11 | 14 | 2026-12-14 | L1398; dec L564 |
| 14 | 17 | 2026-12-16 | L1528; dec L620 |
| 17 | 18 | 2026-12-19 | L2372 |
| 18 | 19 | 2026-12-20 | L2533 |
| 19 | +1 ("beyond the 19 authorized", run A) | 2026-12-22 | L3223, L3231 |
| — | +1 integration run (B; authorization not recorded) | 2026-12-22 | L3418, L3437 |
| — | +1 targeted diagnostic (C) | 2026-12-22 | L3441 |
| — | +1 targeted diagnostic, +1 full integration after it passes (D, F); one more targeted run (E) needed operator approval (L3580) | 2026-12-23 | L3513-L3515 |
| — | +1 test-image (G) | 2026-12-24 | L3685 |
| — | +1 test-image (H) | 2026-12-25 | L3736 |

From run A onward the record keeps no running total ("N of M"). It only says each time that the final-PR execution
stays reserved (L3231, L3437, L3442, L3609, L3688-L3689).

### 2d. Workflow activity the record says is not counted, or does not count

- Automatic post-merge CI on `main`: "does not count" (L899).
- The operator's GHCR bootstrap: "done locally by the operator and uses no workflow run" (L1054).
- Re-runs of failed jobs within a run: run 18 is counted once although its mutation gate ran a second attempt after a
  Maven Central 429 (L2560). Run 14's 429 failure and cancelled macOS job were left as recorded. They were not
  re-labelled, and the record says both jobs "run again in the final protected PR's CI (reserved run)" (L1687,
  L1705-L1706).
- Guest windows (G1, G2, diagnostic, rehearsal) and local disposable VMs: these are not workflow runs. "A diagnostic
  run on the disposable guest, which is not a CI workflow run" (L1514); round 8 had "No workflow run" (L1529).
- CI runs of other features cited as reusable evidence (WF-008B 49009839102, 49124382779, 49125712451;
  WF-009 49090185766, 49093610399; earlier T6 48896285723 and 48897597400) are not part of this budget (L724,
  L793-L795, L827-L835; tasks.md L29).
- Image publication runs **were counted** in the original budget (L896: "CI or image-publication workflow runs").
  No image publication happened after run 12. The test-image and node-diagnostic runs (2b, C-E and G-H) were each
  authorized individually. The record neither counts them against nor excludes them from a numbered budget.

## 3. Paid D7 attempts

| # | Date | Guest (candidate) | Outcome | Cost as recorded (CLI-reported) | Where |
|---|---|---|---|---|---|
| (pre) | 2026-12-17 | wfg1-3ca5386e (1aaa147) | first N3 refused at `prepare`; **no paid call** (fixture defect) | $0 | L1919-L1933 |
| 1 | 2026-12-17 | wfg1-3ca5386e (1aaa147) | D7 NOT PASSED (`error_max_turns` at `--max-turns 4`) | USD 0.0019 | L1950-L1981 |
| 2 | 2026-12-17 | wfg1-0605185d (7d6bc7c) | D7 NOT PASSED (review depth 1, judge turn check, fixture criterion) | USD 0.0086 (execute 0.0027, review 0.0059) | L2051-L2108 |
| 3 | 2026-12-18 | wfg1-dba4bdf9 (a735178) | D7 FAIL on element 5 (review verdict FAIL on the runner's `base:` line) | USD 0.0100 (0.0029 + 0.0071) | L2302-L2338 |
| 4 | 2026-12-19 | wfg1-e0adafce (87ae3d3) | refused 401: key revoked by the operator before the run; D7 not passed; N5 not run (procedural error) | USD 0, 0 tokens | L2457-L2483 |
| 5 | 2026-12-19 | wfg1-cbfb4154 (87ae3d3) | **D7 PASS** (replacement attempt) | USD 0.0084 (0.0043 + 0.0041) | L2485-L2512 |
| (void) | 2026-12-27 | wfg1-ffa625aa (e24d28c) | key revoked and `d7revoke` run before `register`; no run submitted; "the single authorized paid attempt was therefore not used"; one unbilled 401 check only | $0 | L3847-L3856 |
| 6 | 2026-12-27 | wfg1-9ceff098 (aeac8f8) | **D7 PASS** on the new bundle (§7.57 item 4 rerun) | USD 0.0073 (0.0028 + 0.0045) | L3858-L3878 |

- Cumulative CLI-reported spend: about USD 0.029 over the first five (L2512) and about USD 0.036 over all paid
  attempts (L3868). Sum of the figures above: 0.0362. The console is named as the authority each time.
- Authorizations: the first paid run after the operator's console confirmation (L1891-L1918), conditional on N3
  (L1942). One more run with turns 20/10 (L1993-L2013). One more run on `a735178` (L2304). **The fourth attempt (§7.41)
  has no recorded authorization.** §7.39 says "No fourth paid run" (L2378), and §7.40 says a paid run "needs separate
  operator authorization" (L2455). §7.41 then begins with the attempt itself (L2457-L2459), and decisions.md has no
  entry for it. One replacement attempt (L2481-L2483). One conditional D7 rerun on the new bundle (L3240-L3241). Its precondition, explicit confirmation of the provider
  credentials and spending controls (L3236-L3237, L3777, L3811-L3812), is not recorded as given. That
  single authorization went unused in the voided window (L3854) and was then used by attempt 6 (L3860).
- Other voided or non-paid D7-related windows: a guest created as a G2 window by an inherited `G1_WINDOW=g2`,
  destroyed before any post phase, with no provider call (L2561-L2562). The unpaid split rehearsal (part b PASS, part
  a STOPPED, L2206-L2249). The unpaid G2 rehearsals on wfg1-d918cc8d (stopped at `register`, L3819-L3825) and
  wfg1-fd08203b (PASS after a re-judge, L3827-L3845).
- Revocation evidence by attempt: 1 and 2, provider-side revocation on the operator's word only (L1992-L1993,
  L2127-L2129). 3, verification not completed (L2329-L2333). 4, the run's own 401 (L2474-L2475). 5, `d7revoke`
  PASS with 401 (L2503-L2505). 6, operator's console only, because the guest was destroyed first (L3873-L3878).

## 4. Operator-approved acceptance or criterion amendments

1. Harness-free published images and node-local official harness derivation (2026-12-13): L1059-L1072; the binary is
   not republished: L1038.
2. Classic Docker image store, a WF-008B deployment-contract amendment (2026-12-14): L1400-L1407; dec L525.
3. Republish as-is after 2.83.0, plugin-version coupling recorded as WF-016/WF-017 debt (2026-12-16): L1440-L1443;
   dec L567-L590.
4. Round-10 accounting accepted with its ambiguity on record (2026-12-16): L1698-L1703.
5. Time × rate spending bound; `--max-turns` not treated as a request limit (2026-12-17): L1815-L1820, L1838-L1849.
6. 429 policy amended: confirmed rate-limit throttling may be retried within the deadline; $3.73 is a conditional
   estimate (2026-12-17): L1898-L1910.
7. D7 fixture becomes `docs/hello.txt`, criterion exactly `A docs/hello.txt` = `hi\n` (2026-12-17): L1936-L1943.
8. `--max-turns` execute 4 → 20, review 2 → 10, an acceptance configuration amendment (2026-12-17): L1993-L2013.
9. Turn judge counts model responses instead of `num_turns`; fixture judged by revision provenance (round 11,
   2026-12-17): L2164-L2186.
10. Review ancestry accepted on combined evidence; rehearsal A not retroactively passed (2026-12-17): L2265-L2278.
11. AC-1 fixture wording: the runner's preparation commit is not part of the implementation (round 12, 2026-12-19):
    L2395-L2398.
12. Replacement D7 attempt after the 401 (2026-12-19): L2481-L2483.
13. G1 matrix decisions (2026-12-20): H5's two sub-cases deterministic; 8-hour window; `supplementary` dropped; sslip.io
    and literal N1; AAAA-only as a fail-closed connection failure; N6 by a fresh container; 5.7a via `Store.claim`;
    K3 by a dual-adapter run (O1); I12b by X9 plus installed never-adopted evidence, with the literal installed
    `ownership_mismatch` a recorded gap (O2); **H8 CI-only (O4)**: L2539-L2547.
14. **K7 amendment**: only the granted attempt's exact trusted controller may hold its granted credential (2026-12-20):
    L2573-L2581.
15. `wait_worker` bound to its run (2026-12-20): L2582-L2587.
16. A20 driver root conversion with five reviewed exemptions (2026-12-20): L2597-L2621. Exemptions only inside
    `a20_quiesced` (new-window precondition, 2026-12-20): L2623-L2633.
17. **Event-based evidence** for short-lived containers; `k3judge`'s sampled short-lived checks become OBSERVED counts
    (2026-12-21): L2762-L2788.
18. Positive attribution of the one allowed K3dual relay line to the product's pre-launch probe (2026-12-21):
    L2859-L2863.
19. K5 consumed moved from H3 into the new `k5c` scenario (2026-12-21): L2901-L2905.
20. Diagnostic continuation (option B) with 5.2b kept as FAIL; host-directed `nonglobal` names withheld and judged
    NOT-RUN (2026-12-21): L2981-L2986.
21. 5.8 / I12b literal `ownership_mismatch` BLOCKED, accepted as X9-covered (decision 2026-12-20, restated):
    L2547, L2993, L3679-L3680.
22. One bare TCP connect to the Lima host gateway's SSH port allowed, with stop-on-connect; conditional D7 rerun;
    at most three driver-only rounds (2026-12-22): L3236-L3246.
23. Suites in the 8d91469 window on the pinned image, with diagnostic-continuation fallback (2026-12-24):
    L3647-L3648, L3660-L3664.
24. Suites-only G1 on a CI-built test image, with reuse of window A's non-suites evidence conditional on independent
    QE; reuse boundary restated as "file for file except `release.json`'s `wellforge_commit`" (2026-12-24):
    L3683-L3711. Proven at L3754-L3756.
25. Host-side newline fix and re-push into the same guest (2026-12-26): L3758-L3761.
26. Unpaid `g2r` rehearsal mode before the paid rerun (operator request 2026-12-26): L3782-L3802.
27. Not an operator amendment: a merge-time condition from the security assessment (integration.md L3639-L3640;
    security-report.md L54, L114). §7.39 contains no such condition.

## 5. PASS-line counts against the host evidence

Method: `grep -cE '^G1-EVIDENCE [^ ]+ PASS '` (anchored PASS lines) and the same piped through `sort -u` (unique),
on each host evidence file. The window is identified by the guest id the record names.

### Window A (candidate 8d91469, guest `wfg1-96e8106e`, §7.64.4)

- Cited before 888528e: "1858 PASS lines" in integration.md L3665 and qe-report.md line 28 (both corrected in
  888528e; qe-report since rewritten in 15e7c6f).
- `evidence-wfg1-96e8106e.txt`: 1482 lines; **966 anchored PASS lines (897 unique)**. Its final summary line reads
  `G1 SUMMARY PASS=964 FAIL=6 BLOCKED=1 OBSERVED=325 NOT-RUN=3 INFO=132`. The two extra PASS lines come after the
  summary: wrapup's "no root-owned file in the service's state tree" and the host's "host invariants unchanged".
  There are 968 lines containing "PASS" anywhere, which matches the evaluator's figure.
- **Where 1858 comes from.** The host output log of the window's third post invocation, `watch/g1w7-post3.out`
  (2723 lines), has exactly 1858 anchored PASS lines (895 unique). It holds two copies of the evidence:
  - lines 1-1289 are the live output of the phases run in that invocation (register through revoke): **894** PASS
    lines, every one also present in the evidence file;
  - from line 1290 to the end is the `summary` phase's print of the whole evidence file up to the summary: **964**
    PASS lines, identical to the evidence file's PASS lines except the two appended after the summary.
  - 894 + 964 = 1858. The figure is a double count of one output log, not the window's PASS total.
- **Correct figure:** PASS=964 per the window's own `G1 SUMMARY`. The file holds 966 anchored PASS lines, counting the
  two post-summary wrapup and host lines, and 897 of them are unique. The cited line count "1480 evidence lines"
  (L3649) compares with 1482 in the file now.

### Other cited figures

| Window | Cited figure (where) | File | Actual | Match? |
|---|---|---|---|---|
| Window B, suites-only, 1144afa | summary PASS=73, 130 lines (L3763-L3764; qe-report line 28) | evidence-wfg1-ac1bf38d.txt | summary line PASS=73; 75 anchored PASS (73 + the two post-summary lines), 73 unique; 132 lines | PASS figure matches the summary line; file +2 PASS lines and +2 lines after summary/collect |
| G2 rehearsal, 2nd window, 0cf4612/b6bed64 | Summary PASS=139 FAIL=2, 265 lines (L3843-L3844) | evidence-wfg1-fd08203b.txt | summary line PASS=139 FAIL=2; 141 anchored PASS (120 unique); 2 FAIL lines; 267 lines | matches the summary line; file +2 PASS and +2 lines |
| G2 rehearsal, 1st window, 874eb88 | 79 evidence lines (L3820), no PASS figure | evidence-wfg1-d918cc8d.txt | 80 lines; 36 PASS; 1 FAIL | line count +1 (host invariants line) |
| D7 rerun PASS, aeac8f8 | summary PASS=114 FAIL=0, 200 lines (L3861, L3876) | evidence-wfg1-9ceff098.txt | summary line PASS=114; 116 anchored PASS (115 unique); 0 FAIL; 200 lines | matches |
| Paid D7 window voided, e24d28c | 82 evidence lines (L3855) | evidence-wfg1-ffa625aa.txt | 83 lines; 37 PASS; 1 FAIL (the restart step) | line count +1 |
| D7 PASS 2026-12-19 | Summary PASS 117, FAIL 0; 193 lines (L2487, L2507) | evidence-wfg1-cbfb4154.txt | 117 anchored PASS (116 unique); 0 FAIL; 193 lines; no `G1 SUMMARY` line in the file | matches |
| Official G1 2026-12-16, 733a556 | `G1 SUMMARY PASS=190`, 289 lines (L1716, L1722) | evidence-wfg1-197e4ecb.txt | 190 anchored PASS (189 unique); 289 lines; no summary line in the file | matches |
| Diagnostic continuation, 4201d44 | PASS 819, FAIL 2, 1308 lines (L2990, L2997) | evidence-wfg1-8cb7a4ea.txt | summary line PASS=819 FAIL=2; 821 anchored PASS (784 unique); 2 FAIL; 1310 lines | matches the summary line; file +2 PASS, +2 lines |

Line-count spot checks for other windows (cited at collect time against the file now): wfg1-3ca5386e 187 (L1989) =
187; wfg1-0605185d 175 (L2112) = 175; wfg1-bb26aa04 142 with 5 FAIL (L2243) = 142, 5 FAIL; wfg1-dba4bdf9 165 (L2336)
= 165; wfg1-e0adafce 154 (L2472) = 154; wfg1-04bda561 413 (L2618) vs 414; wfg1-895b1873 245 (L2716) vs 246;
wfg1-591ce867 1127 (L2975) vs 1128. Where they differ, it is one line, which matches the host-invariants line
appended after collection in the newer driver.

The CI-side figures (199/1, 202/1, 274/0 PASS/FAIL in L3486-L3497, L3554-L3556, L3599) come from workflow job logs,
not host evidence files, and were not re-counted here.

Conclusion: the only PASS figure that does not match is window A's "1858" (integration.md L3665, qe-report.md line
28). It now reads PASS=964 (corrected in 888528e) per the summary line, with 966 anchored PASS lines in the file. Every other window-level PASS
figure checked here equals the window's own `G1 SUMMARY` line or the file's anchored count.

## 6. Summary

The record numbers 21 remediation rounds. Eight changed product code (1, 2, 3, 6, 9, 10, 11, 12), one only
republished images (7), one was diagnostic (8), one was test/CI-only (4), one was driver and test-only (5), and nine
were driver-only (13-21). It also records two implementation rounds (2026-12-13 and 2026-12-14). After §7.55 come seven
more separately authorized, unnumbered rounds: five product rounds (§7.56 egress guard, §7.59 epoch recovery, §7.60
durable fail-closed, §7.61 durable epoch allocation, §7.64 runtime directory and user manager), one diagnostic round
(§7.63) and one driver-only round (§7.64.2). That makes 28 remediation-type rounds (13 with product changes), not 0
as the run traces claim. On top of these:
- one product change explicitly not counted (§7.26 adapter limits);
- the round-10 ambiguity, which under a stricter count would add one more round;
- several unnumbered driver fixes inside authorized windows.

The remediation cap was extended seven times with an explicit number: 2 → 3 → 5 → 7 → 10 → 11 → 12 → 13, then per
approval for rounds 14-21. Seven more rounds were then authorized one at a time, and §7.57 set a policy of at most
three driver-only rounds. The CI cap was extended 5 → 8 → 11 → 14 → 17 → 18 → 19, then by individual
authorizations for eight more executions (five recorded authorizations; B's and E's are not recorded). In all, 26 workflow executions were explicitly started:
- 18 numbered (4 images-publish, 14 ci);
- 8 unnumbered (3 ci, 3 node-diagnostic, 2 test-image).

The final protected-PR execution is still reserved; post-merge `main` CI and same-run job re-attempts were not
counted. Six paid D7 dispatches were made:
- four failed, one of them a 401 on a key revoked early;
- two passed, on 2026-12-19 and 2026-12-27.

The fourth dispatch has no recorded authorization. One more window (e24d28c) was voided with no paid call, and its
authorization was then used by the 2026-12-27 rerun. CLI-reported spend is about USD 0.036. The one wrong count is window A's "1858 PASS lines". It double-counts the host
log `watch/g1w7-post3.out` (894 live lines plus the summary phase's 964-line replay). The correct figure is PASS=964,
the evidence file's summary line; the file holds 966 anchored PASS lines, the extra two coming after the summary.
Every other window-level PASS figure checked matches its evidence file.

## 7. Added 2026-12-27: the evaluation-remediation round

| Record label | Kind | Authorization | Section | Scope | Outcome |
|---|---|---|---|---|---|
| "one bounded remediation round" after the official evaluation FAIL (76.4/100) | test, docs and records (no product change) | operator 2026-12-27 | §7.65 | X10, the real-daemon AC-5.3 case; an explicit AC-6.1 judge over the preserved D7 diagnostics; the `spec.md` amendments A1-A4; this ledger; the window A PASS-count correction | targeted run 52144391912 (the authorized targeted CI execution): success in all three jobs |

Counting: under the record's lenient numbering this is the 29th remediation-type round (21 numbered, 7 separately
authorized after §7.55, then this one). Workflow executions: 27 explicitly started, the 27th being targeted run
52144391912; the final protected-PR execution stays reserved.

## 8. Added 2026-12-27: the final documentation-only round and the independent validation

- **Round:** the documentation-only round (operator 2026-12-27; `integration.md` §7.65.1; commit cc1d66e; no CI run).
  Under the record's lenient numbering it is the 30th remediation-type round. Workflow executions stay at 27.
- **Gate results since §7:** QE and security reports at 15e7c6f (judged 888528e); the re-evaluation FAIL 76.4/100 in
  228c8ab.
- **Approval:** spec amendments A1-A4 and AC-5.4 were pending when this section was first written; the operator
  approved them on 2026-12-27 (`decisions.md`, last section; commit a5d31d0).
- **Run-trace timestamps:** the traces first written for the 2026-12-27 closure gates carried invented timestamps; they
  were rewritten to the actual write times, each with a note saying so (`integration.md` §7.65.1).
- **Independent validation (2026-12-27, read-only agent):** every entry was checked against `integration.md`, git
  history, the GitHub run list and the host evidence files. Result: 156 verified, 12 discrepancies (all corrected
  above), 10 unverifiable (the validation's count; the
  items it names are grouped in the bullet below), 8 omitted (added here or above). Run ids for CI runs 14, 15 and 18 come from GitHub, not
  from the record.
- **Unverifiable (no source records them; nothing is inferred):** the authorizations for CI run B (51125494863), the
  extra targeted run E (51389927804) and paid attempt 4; the dates of rounds 18-20 and of the §7.64.2 round; the
  operator's confirmation of credentials and spending controls before the 2026-12-27 paid rerun.
- **Other omissions noted:** the §7.46 G1 window that led to round 14; eight host evidence files the record never
  names; the per-phase PASS figures of the diagnostic guest in §7.60-§7.61, which the validation checked and found
  matching.
