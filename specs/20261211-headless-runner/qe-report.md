# QE report: WF-009 headless runner and minimal scheduler

Mode: full (production rigor, critical risk). Final verification of candidate `2577380`. All local gates were run at `2577380` (clean tree; the only later commit is this report). Python `wellforge/.venv/bin/python` 3.13, SQLite 3.54.1, macOS arm64, Docker Desktop (profile `docker-desktop`, development only). The real `claude` CLI was never run, no model was called, the live test stayed skipped. Supersedes the FAIL at `6145da9` (fdff563).

## QE verdict: BLOCKED   (local gates at 2577380; CI run 48950515960 at 2577380, head sha verified)

No check failed. One row could not be executed: **AC-12.1 live run** (the operator has not provisioned the Claude config dir; needs `WF009_LIVE=1 WF009_CLAUDE_CONFIG_DIR=<dir>`). BLOCKED, not PASS, per the rule that a check that did not run verified nothing. The previous FAIL row (AC-12.2 Linux, s13 container) is closed with direct evidence.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-all.sh --quick` (docker-desktop) | exit 0 | exit 0: "all run checks passed, 4 skipped" (live test, root-render/subdir group, generated-gates under --quick, paid evals) | PASS |
| workflow-compat | pass | 178 passed, 0 failed | PASS |
| forgesched-policy | all pass | 424 passed, 0 failed | PASS |
| forgesched-supervisor | all pass | 153 passed, 0 failed | PASS |
| forgesched-request / gateway | all pass | 332 / 161 passed, 0 failed | PASS |
| forgesched delivery, scheduler, accounting, ownership | all pass | ok inside check-all (not counted separately) | PASS |
| forgesched-mutants.py | 0 survivors | 84/84 killed, 0 survived, 0 invalid (73 before, +11 new incl. `prelaunch:*`) | PASS |
| forgesched-scenarios, macOS arm64 (container on Docker Desktop, then host) | all pass | 102 passed, 0 failed, 414 s; 13 container scenarios incl. s13 (33.2 s), host s11 and s12; no `wf-net-*` network left after | PASS |
| forgerun-v3 mutants, forgerun-obligations mutants, harness, forgeworker suites | unchanged | `6145da9..2577380` touches no forgerun, forgeworker or harness path (only ci.yml, ci-imds-guard.sh, forgesched tests and scenlib, supervisor.py, decisions.md, qe-report.md); forgerun/forgeworker suites re-ran green in check-all; mutant counts reused from 6145da9 (100/100; obligations survivors identical to base, pre-existing) | PASS (reused + re-run) |
| Security floor (secret scan, no hardcoded credentials, no transcript or credential text in exports) | 0 findings | grep-based (gitleaks/trufflehog not installed); accounting export test green in check-all; no credential-named files added | PASS |
| shellcheck (via mise, in check-all) | clean | ok | PASS |
| forgesched-live.test.py | stays skipped | skipped (`WF009_LIVE` unset) | OK |
| AC-12.2 Linux, CI run 48950515960 at 2577380 | job green | job "forgesched scenarios (Linux)" green (7m50s): s13 refusal demonstration 14 passed 0 failed; main scenarios 178 passed 0 failed; whole run 58 jobs green, 3 skipped by design (Homebrew, prompt evals, release guard) | PASS (CI log read by QE) |
| AC-12.1 live run | one live run | not run: no provisioned config dir | **BLOCKED** |
| Lint / typecheck / coverage | n/a | no gate covers these Python scripts in check-all | n/a |

## Defects

None open. Closed since the last report:

1. (closed) s13 container branch failed on Linux rootful dockerd (Defect 1 of fdff563). Root cause, from the CI log: the original failure was WF-008A refusing `network_policy: unrestricted` because the cloud metadata address (IMDS, 169.254.169.254:80) was reachable from a container network on the runner. Then D-RETRY-1 made that refusal retried. Directly observed in run 48950515960: `IMDS_PROBE before-block: REACHABLE (connect-succeeded)`; the s13 refusal demonstration run closed `partial` with exactly one `execute` attempt, class `policy_violation`, code `unrestricted_unsafe_host`, hits `["169.254.169.254:80"]`, daemon view `network_mode none, networks []`; after the block `IMDS_PROBE after-block ... UNREACHABLE (Connection refused)`; then s13 itself passed on the container backend (24.0 s): run `accepted`, execute and review on one `wf-net-*` bridge with in-workload probe `refused`, prepare and verify `NetworkMode none` with route `ENETUNREACH`, WF-008A preflight passed on the same bridge for both workload attempts, records agree with the daemon. Not a regression and not a missed defect: the cause was an environment property (round 5) plus a latent product defect (D-RETRY-1) that the environment exposed.

Environment faults: the IMDS reachability on the ephemeral runner was an environment fault (handled in track A, round 5, not a defect). None new this pass.

## Separate remediation tracks (kept apart on purpose)

**A. CI environment remediation, rounds 3, 4 and 5 (provisioning only, no product code).** Rounds 3 and 4: runtime staged into root-owned `/usr/lib/wellforge`, interpreter at `/usr/lib/wf-node-python`, installation closure verified, WF-008A readiness as a preflight, scenarios run from the staged root (runtime guard "0 module(s) loaded from the checkout" in the log). Round 5: probe IMDS, demonstrate that WF-008A refuses `unrestricted` while IMDS is reachable, then block container access to IMDS with an iptables `DOCKER-USER` rule in the ephemeral Linux job only, and re-probe from a container on a user-defined bridge. Evidence: DIRECTLY OBSERVED in run 48950515960 (probe lines, demonstration, after-block probe, as quoted above). Note the earlier report said the s13 cause was unknown; round 5 plus this log turns that from inferred to observed.

**B. Operator-approved workflow-compat policy amendment (2026-12-11, option A).** `scripts/forgesched/request.py` is the one exact-path read-only compiled-plan consumer, enforced by a static AST check with regression tests. Evidence: workflow-compat 178/178 re-run here; "plugin hooks" CI job green (8m39s). Recorded as an amendment, not a defect.

**C. Product defects.**
- D-NET-1 (caf250a): gate and verification attempts get network `none` where the backend enforces it, never the workload policy; host backend recorded not isolated with a reason; `attempt_summary.network` record. Evidence: policy and supervisor suites, `net:*` mutants (all killed), s13 container with real daemon evidence on macOS (local) and on Linux rootful (CI, observed); Linux s13 host branch passed earlier.
- D-RETRY-1 (2577380): a pre-launch refusal of any class, and any unknown code, is final and never retried (AC-6.3). Evidence: supervisor 153/153, policy 424/424, `prelaunch:*` mutants killed (84/84 total), and DIRECT evidence in CI: the refusal demonstration shows exactly one refused attempt. Focused security re-check: PASS WITH NOTES (0 medium), reported by the caller, not re-run here.

## Evidence kinds (observed vs inferred)

- Directly observed by QE this pass: all local suite numbers above; the CI log lines quoted (IMDS before/after, refusal demonstration, s13 container on Linux, 178/0, head sha 2577380); macOS s13 daemon evidence.
- Inferred: that rootless/other Linux hosts behave like the CI rootful runner (not exercised by WF-009 scenarios); that the blocked IMDS rule is the only environment difference between the earlier failure and now (consistent with the before/after probes and the demonstration, but QE did not re-run the old config); reused counts for forgerun-v3 and obligations mutants.
- Unverified: AC-12.1 live part; Codex execution (non-goal).

## Open items (not WF-009 verdict rows)

- **AC-5.1 (corrected 2026-12-12: an unmet part of a mandatory AC, not an open item).** Submit-time readiness does not check the requested backend against `network_policy`; a host request at default `none` is refused only at negotiate time, after rows exist. Fails closed, late. Being fixed in the authorized AC-5.1 round.
- **B-1 (WF-008B T12 blocker):** compiled-plan double read (`request.submit` builds tasks from an unvalidated first read; `create_run` validates a second). Mandatory for protected autonomous deployment; not changed.
- **Security low notes** (focused re-checks, 0 medium; also in decisions.md; attach to the eval input):
  - D-NET-1: the `isolated` flag comes from policy tables and is not reconciled with negotiate or daemon results (only s13 proves it); unknown task kinds are treated as workloads; no direct test for remediation verify.
  - D-RETRY-1: `_pre_launch_refusal` does not require `cleanup.complete is True`; `refusal_code` and `message` have no type or length hardening; refusal messages are not redacted (capped at 300 characters only).
  - First round: container import has no tree-size caps; retry safety rests on worker self-reported effects; stale approvals are never reopened; `run_forever` catches only StoreError; gateway refusal journaling and readiness are uncached.
- Standing trust limits stated by the product: the gateway authenticates the caller's uid and any process running as an operator uid (including host-backend workers) can connect; protected separation requires WF-008B; on macOS the host backend cannot prove a process group gone (s11, `needs_human`).
- AC-12.1 live part: needs the provisioned config dir (one paid attempt); expected live outcome on macOS: `needs_human`.

## AC to evidence

Legend: REAL = real forgerun store, forgeworker (host or container), gateway on a real socket, scheduler/serve, real git. The driven harness is always the fake execution adapter; no model was ever called. FIXTURE = recorded Claude Code stream fixtures. "scen" = `scripts/tests/forgesched-scenarios.test.py` (macOS local 102/102; Linux CI 178/0 at 2577380 plus s13 demo 14/0).

| AC | Evidence | Kind | Result |
|---|---|---|---|
| 1.1 | scen s01 (socket submit, headless, no TTY, runs to `accepted`) | REAL + fake | pass (macOS, Linux CI) |
| 1.2 | scen s01 verify-fail run; delivery, supervisor | REAL + fake | pass |
| 1.3 | scen s01; delivery (runner never writes spec status) | REAL | pass |
| 2.1 | scen s02; request | REAL + fake | pass |
| 2.2 | scen s01, supervisor. Indirect | REAL + fake | pass (indirect) |
| 2.3 | scen s02; request | REAL + fake | pass |
| 3.1 | scen s03; scheduler | REAL + fake | pass |
| 3.2 | scen s03, s02 | REAL + fake | pass |
| 3.3 | scen s03; scheduler; mutants | REAL + fake | pass |
| 3.4 | scheduler (deterministic order). Unit only | unit, REAL store | pass |
| 4.1 | scen s04, host s11; supervisor | REAL | pass |
| 4.2 | scen s05a | REAL + fake | pass |
| 4.3 | scen s05b (`timeout_verified`) | REAL + fake | pass |
| 4.4 | scen s05c (`termination_verified`); supervisor | REAL + fake | pass |
| 4.5 | ownership; scen s04 | REAL | pass |
| 4.6 | supervisor; forgerun-v3; v3 mutants. No scenario | unit, REAL store | pass |
| 5.1 | scen s05b_verification_unavailable, s09; request. **Envelope clause not implemented at 2577380:** submit checked only the backend, not the WF-008A (profile, backend, network_policy) cell, so e.g. host + `none` created rows and was refused only at negotiate | REAL + fake | **PARTIALLY UNMET at 2577380** (corrected 2026-12-12; was wrongly "pass, gap noted") |
| 6.1 | policy; scen s06; forgerun-v3; mutants | REAL + fake | pass |
| 6.2 | scen s06; policy; mutants | REAL + fake | pass |
| 6.3 | policy 424; supervisor 153 (pre-launch refusal never retried, unknown code final); mutants `retry:never-*`, `prelaunch:*`; scen s06, s09; **Linux CI s13 refusal demonstration: one refused `policy_violation` attempt, no retry (DIRECTLY OBSERVED)**. Previously inferred from unit tests and a nested reproduction | REAL + fake; CI REAL | pass (now direct) |
| 7.1 | scen s07; scheduler | REAL + fake | pass |
| 7.2 | scen s07, s07b, s08; gateway; mutants | REAL | pass |
| 7.3 | scen s07, s07b | REAL + fake | pass |
| 8.1 | gateway (peer uid, forged uid); scen s08; Linux peer-cred path in CI | REAL socket | pass |
| 8.2 | scen s08, s10; request | REAL | pass |
| 8.3 | gateway section 4 | REAL socket | pass |
| 8.4 | gateway; scen s08 | REAL | pass |
| 9.1 | scen s09, s12; claude-code-adapter | REAL + fake + FIXTURE | pass |
| 10.1 | scen s10; supervisor; forgerun-v3 | REAL | pass |
| 11.1 | accounting; adapter fixtures; no live usage | unit + FIXTURE | pass |
| 11.2 | adapter fixtures; accounting. Indirect | FIXTURE | pass (indirect) |
| 11.3 | accounting, policy, supervisor | unit, REAL store | pass |
| 11.4 | accounting section 5 | unit | pass |
| 12.1 | Fixture and static part: claude-code-adapter, scen s09, s11, s12, `forgesched-live --plumbing-check`. Live run: none | FIXTURE + fake; live NOT run | **UNVERIFIED / BLOCKED** (needs provisioned config dir) |
| 12.2 | macOS arm64 + Docker Desktop: 102/102. Linux CI run 48950515960 at 2577380: 178/0 incl. s13 container and host, plus refusal demonstration 14/0 | macOS REAL; Linux REAL (CI, observed) | pass on both (was FAIL at 6145da9) |

AC summary (corrected 2026-12-12 against spec.md, which defines 35 ACs: US-1 3, US-2 3, US-3 4, US-4 6, US-5 1, US-6 3, US-7 3, US-8 4, US-9 1, US-10 1, US-11 4, US-12 2; the table above has exactly those 35 rows): at 2577380, **33 pass** (2.2, 3.4, 11.2 indirect or unit-only; 4.6 with no scenario), **1 PARTIALLY UNMET (5.1, envelope clause)**, **1 UNVERIFIED (12.1 live part)**, 0 fail. The earlier line "33 ACs; 32 pass ... 5.1 with noted gaps" miscounted the ACs and counted a partially unmet mandatory criterion as a pass; a partially unmet mandatory AC is not PASS.

**Correction status (2026-12-12):** the AC-5.1 envelope check is implemented in the authorized AC-5.1 round (submit-time `request.check_envelope` against WF-008A's `policy.cell`, see decisions.md). Its evidence is local only until that round's CI iteration and the mandatory QE re-check run; until then AC-5.1 stays PARTIALLY UNMET in this report.

**D-UMASK-1 (2026-12-12):** the Linux fake rehearsal under operator umask 0002 found that runner-created state inherited the umask, so WF-008A refused it `fs_unsafe_path`. This is a product defect against AC-5.1 readiness and AC-12.2. It is fixed in its own authorized round: owner-only creation through a child-only umask, plus `state_unsafe` refusal in `serve` and `doctor` with no repair (see decisions.md). Its evidence is local only until that round's CI iteration, the repeated VM rehearsal and the mandatory QE re-check.

## Test counts

macOS local at 2577380: policy 424, supervisor 153, request 332, gateway 161, scenarios 102 (= 1,172 counted here; delivery, scheduler, accounting, ownership green inside check-all), workflow-compat 178. Mutants forgesched 84/84 killed. Linux CI: scenarios 178/0, s13 demonstration 14/0. `check-all.sh --quick`: exit 0.

## Recommendations

- BLOCKED only on AC-12.1: operator provisions the config dir; one paid live run; re-run QE for that single row.
- owasp-reviewer: the focused D-RETRY-1 re-check already ran (PASS WITH NOTES). A further pass is recommended only before any change to gateway/auth or the container network code; attach the low notes above to the eval input.
- QE added no test or production change this pass.


**Linux acceptance (2026-12-12):** the live pass was not executed, and AC-12.1 on Linux stays UNVERIFIED. On 7ca1a88 the fake rehearsals reached the real native prepare gate. They stopped on the product defect D-SHALLOW-1: the runner's depth-1 base makes prepare refuse every correctly built repository. See decisions.md and linux-acceptance.md §8. D-UMASK-1 itself was confirmed in the VM under umask 0002. Technical debt recorded: TD-SRC-PERM, TD-WS-PREFLIGHT.

**D-SHALLOW-1 remediation (2026-12-12):** a native run's base now carries its whole ancestry. A shallow source is refused at submit (`history_incomplete`). The gate refuses truncated history and never judges it (see decisions.md). The component regression fails on 7ca1a88 (5/8) and passes on the candidate (13/0). The end-to-end proof with the real prepare and verify gates is s15 in the mandatory Linux job. It is not a QE verdict row until that CI run and the mandatory QE re-check. AC-12.1 on Linux stays UNVERIFIED.
