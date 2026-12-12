# QE report: WF-009 headless runner and minimal scheduler

Mode: full (production rigor, critical risk). Re-verification of the candidate `6145da9`. Local gates were run at `54b089f` (= `6145da9` plus one QE commit that only adds diagnostic printing to scenario s13; the report commit after it changes only this file). Python `wellforge/.venv/bin/python` 3.13, SQLite 3.54.1, macOS arm64, Docker Desktop 28.5.1 (profile `docker-desktop`, development only). The real `claude` CLI was never run, no model was called, the live test stayed skipped. Supersedes the pass at `59b0be4` (FAIL, one row).

## QE verdict: FAIL   (local gates at 54b089f; CI run 48907585373 at 6145da9)

One executed check failed: **AC-12.2 Linux half**. CI run 48907585373, job "forgesched scenarios (Linux)": 164 passed, 3 failed, all three assertions in one scenario, `s13_gate_network_isolation` on the **container** backend (rootful dockerd). It is a different failure from the previous round: the CI environment now works (staging, closure check and WF-008A readiness all passed, 164 other scenarios passed). The previous Linux blocker (node interpreter location) is closed. Of 61 jobs, 57 are green, 3 are skipped by design (Homebrew, prompt evals, release guard) and 1 failed (this one).

AC-12.1's live part remains UNVERIFIED (the operator has not provisioned the config directory); that alone would give BLOCKED, the FAIL above takes precedence.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-all.sh --quick` (docker-desktop env), at 54b089f | exit 0 | exit 0: "all run checks passed, 4 skipped" (live test, 2 render/scaffold groups under --quick, paid evals). workflow-compat ok (178 passed, 0 failed) | PASS |
| forgesched-policy | all pass | 266 passed, 0 failed (was 178; +88 network-policy assertions) | PASS |
| forgesched-supervisor | all pass | 143 passed, 0 failed | PASS |
| forgesched-request | all pass | 332 passed, 0 failed | PASS |
| forgesched-gateway | all pass | 161 passed, 0 failed | PASS |
| forgesched-delivery | all pass | 353 passed, 0 failed | PASS |
| forgesched scheduler, accounting, ownership, live (skip) | all pass | ok inside check-all (not counted separately this pass); live skipped | PASS |
| forgesched-mutants.py | 0 survivors | 73/73 killed (66 + 7 new `net:*`) | PASS |
| forgerun-v3-mutants.py | 0 survivors | 100/100 killed | PASS |
| forgesched-scenarios, macOS arm64 (Docker Desktop container, then host) | all pass | 98 passed, 0 failed (13 container scenarios incl. s13, plus host s11 and s12), 416 s; teardown left nothing on the daemon | PASS |
| workflow-compat (policy amendment) | pass | 178 passed, 0 failed; only `scripts/forgesched/request.py` is exempt, with regression tests | PASS |
| forgerun-obligations-mutants, harness suites, forgeworker suites | unchanged | `c1c28b5..6145da9` touches only forgesched files and tests (8 files, no forgerun, forgeworker or harness path), so the 59b0be4 numbers are reused: obligations 29 survivors identical to base c71351d (pre-existing). Harness and forgeworker suites re-ran green inside check-all | PASS (reused + re-run) |
| Security floor: secret scan, no hardcoded credentials, no transcript or credential text in exports | 0 findings | no new credential-named files in `59b0be4..6145da9`; only the earlier synthetic fixtures; accounting export test still passes (inside check-all). grep-based: gitleaks and trufflehog are not installed | PASS |
| shellcheck (via mise, as check-all runs it) | clean | ok inside check-all | PASS |
| forgesched-live.test.py | stays skipped | skipped (`WF009_LIVE` unset) | OK |
| AC-12.1 live run | one live run | not run: no provisioned Claude config dir | UNVERIFIED (prerequisite) |
| AC-12.2 Linux CI, run 48907585373 at 6145da9 | job green | **FAIL**: 164 passed, 3 failed, `s13` container branch (rootful dockerd). s13 host branch **passed** on Linux | **FAIL** |
| Lint / typecheck / coverage | n/a | no gate covers these Python scripts in check-all | n/a |

## Defects

1. **s13 container branch fails on Linux rootful dockerd: the `execute` attempt (workload, `network_policy: unrestricted`) fails** (owner: backend-dev for diagnosis; class not yet known). Evidence: run 48907585373, job 150414399250, log lines around `s13_gate_network_isolation`. The run closed `incomplete`: `prepare` succeeded (container, recorded `requested: none, isolated: true`), `execute` failed (container, recorded `requested: unrestricted, isolated: false`, so the record is truthful), `review`, `verify` and `close` were cancelled. The three failed assertions are the run not reaching `accepted`, the network records missing `review` and `verify`, and a `KeyError: 'review'`; those are consequences of the one failed attempt. The same scenario passes on macOS/Docker Desktop (33 s, effective `docker inspect` checks: gates `NetworkMode none`, attached to no network; workload on one `wf-net-*` bridge; in-attempt probe `ENETUNREACH`). Facts:
   - This is the first time any scenario runs a **workload container with an `unrestricted` (bridge, `wf-net-*`) network on a real Linux rootful daemon**; the earlier Linux green run (c1c28b5, 157 passed) had no such scenario.
   - The failure is not in the CI environment (staging, closure and readiness steps passed; every other container and host scenario passed in the same job), so it is not filed as an environment fault.
   - **Root cause is not established.** The log holds no cause (the scenario printed only the symptom), I cannot reproduce on Linux rootful from this machine, and I could not push or re-run CI. Candidates, unverified: bridge network creation or attach on the runner's dockerd; the worker's container config when attached to a user-defined bridge; the unrestricted path never having run on Linux in WF-008A's own tests. Treat as an open question, not a conclusion.
   - What I did: committed `54b089f`, a diagnostic-only change in `scripts/tests/forgesched-scenarios.test.py` (s13 now prints each attempt summary and the output tail of every attempt when the run does not complete). I confirmed the printing works by forcing it on a scratch copy (host backend, then deleted); it asserts nothing. The next Linux run will name the cause.
   - Next step for the caller: push, re-run, read the `s13 DIAG` lines, then route (WF-009 product code, a WF-008A container-backend issue, or a test-rig issue). Whichever it is, it needs a root cause before a fix (no retry, timeout or skip).
   - Also not yet evidenced on Linux: the s13 **container** effective checks (daemon inspect and the in-attempt probe). The host branch is evidenced (see below).
2. (closed, earlier) The Linux scenarios job could not start (node interpreter location): fixed by CI environment rounds 3 and 4, verified by run 48907585373's preflight steps (closure verified, `forge-worker.py check` rc 0 from the staged path). Missed earlier? No: it was the open defect of the previous report.

Environment faults: none found this pass.

## Separate remediation tracks (kept apart on purpose)

**A. CI environment remediation (rounds 3 and 4; provisioning only, no product code).** Runtime staged into root-owned `/usr/lib/wellforge`; interpreter at `/usr/lib/wf-node-python`; full installation closure verified (6045 entries, 10 ELF images, 5014 paths judged) and WF-008A readiness as a CI preflight; the scenarios run from the staged root and fail on any resolution back into the checkout (runtime guard line: 0 modules from the checkout). Evidence: run 48907585373 steps "Stage the runtime" and "Preflight" succeeded; "runtime guard ... 0 from the checkout". Verified by QE from the CI log. Result: the AC-12.2 environment blocker is closed. It does not by itself make AC-12.2 pass.

**B. Operator-approved policy amendment (workflow-compat, option A, 2026-12-11).** `scripts/forgesched/request.py` is the one exact-path, read-only compiled-plan consumer, enforced by a static AST check on every run, with regression tests (same-named files elsewhere, sibling modules, commands, agents, hooks, skills all stay flagged). QE: workflow-compat 178/178 and `check-all` green; the previously red "plugin hooks" CI job is green in run 48907585373 (9m27s). Recorded in the decisions as an amendment, not a defect.

**C. Product-defect remediation D-NET-1 (caf250a).** Gate and verification attempts get network `none` on backends that enforce it, never inherit the workload policy; the host backend is recorded as not isolated with a reason; `attempt_summary` gained a `network` record (backend, envelope, wanted, requested, isolated, why). QE evidence: forgesched-policy 266/266 and forgesched-supervisor 143/143; 7 new `net:*` mutants all killed (73/73); macOS s13 container branch passes with **real** daemon evidence (docker inspect NetworkMode `none` and no networks for both gates, the workload on exactly one `wf-net-*` bridge, in-attempt route probe `ENETUNREACH`, records agree with the daemon); **Linux s13 host branch passed in CI** (gates ran `unrestricted` because the envelope chose it, recorded `isolated: false` with "the host backend cannot isolate the network", workload recorded likewise): first execution of that branch, as expected. Open: Linux s13 container branch (Defect 1). The earlier focused security re-check (PASS WITH NOTES, 0 medium) was reported to the caller and is not re-run here.

## Known open items (not WF-009 verdict rows)

- **AC-5.1 submit-time backend by `network_policy` check gap.** Submit-time readiness does not check the requested backend against `network_policy` per the forgeworker matrix. A host request left at the default `none` is refused only at negotiate time, after rows exist. Fails closed, but late. Recorded in decisions.md; out of scope; no test covers the submit-time form.
- **B-1, compiled-plan double read** (`request.submit` builds tasks from an unvalidated first read; `create_run` validates a second read). Mandatory WF-008B integration blocker for protected autonomous deployment; out of scope for WF-009; not changed.
- **Security low notes** from the focused re-check (PASS WITH NOTES, 0 medium). I was handed the count and the verdict, not the note text, and the notes are not in the repository, so they are not enumerated here. The caller should attach them to the eval input. Standing trust limits, stated by the product itself: the gateway authenticates the caller's uid and every process running as an operator uid (including host-backend workers) can connect; protected separation requires WF-008B; on macOS the host backend cannot prove a process group gone (s11, `needs_human`).
- AC-12.1 live part: needs `WF009_LIVE=1 WF009_CLAUDE_CONFIG_DIR=<dir>` on a dedicated config dir created by the official login flow (one paid attempt). Expected live outcome on macOS: `needs_human`.
- Codex execution: recorded unverified (non-goal).

## AC to evidence

Legend: REAL = real forgerun store, forgeworker (host or container backend), gateway on a real socket, scheduler/serve, real git. The driven harness is always the fake execution adapter (scripted worker); no model was ever called. FIXTURE = recorded Claude Code stream fixtures. "scen" = `scripts/tests/forgesched-scenarios.test.py` (macOS: container on Docker Desktop plus host; Linux: CI). Local results at 54b089f (scen 98/98); re-run this pass unless "(reused)".

| AC | Evidence | Kind | Result |
|---|---|---|---|
| 1.1 | scen s01 (submit through the socket, headless launcher, no TTY, own session, runs to `accepted`) | REAL + fake | pass (macOS container+host; Linux CI container s01 passed; the Linux host s01 passed too) |
| 1.2 | scen s01 verify-fail run (`incomplete`); forgesched-delivery, supervisor | REAL + fake | pass |
| 1.3 | scen s01; forgesched-delivery (runner never writes spec status; hostile workspaces) | REAL | pass |
| 2.1 | scen s02 (full default; native at critical risk refused); forgesched-request | REAL + fake | pass |
| 2.2 | scen s01 (stage order, gate exit code decides); supervisor. Indirect | REAL + fake | pass (indirect) |
| 2.3 | scen s02 (plan_not_executable, gate:ci mapping); request | REAL + fake | pass |
| 3.1 | scen s03 (live samples, max 2); scheduler | REAL + fake | pass |
| 3.2 | scen s03, s02 | REAL + fake | pass |
| 3.3 | scen s03; scheduler; mutants (footprint overlap) | REAL + fake | pass |
| 3.4 | forgesched-scheduler (deterministic order). Unit only | unit, REAL store | pass |
| 4.1 | scen s04 (SIGKILL serve, restart, reconcile); supervisor; host s11 | REAL | pass |
| 4.2 | scen s05a | REAL + fake | pass |
| 4.3 | scen s05b (deadline, `timeout_verified`); s04 | REAL + fake | pass |
| 4.4 | scen s05c (cancel, `termination_verified`); supervisor | REAL + fake | pass |
| 4.5 | forgesched-ownership; scen s04 | REAL | pass |
| 4.6 | supervisor; forgerun-v3 (`reopen_run`); v3 mutants. No scenario | unit, REAL store | pass |
| 5.1 | scen s05b_verification_unavailable, s09; request. Submit-time backend x network_policy check is a known gap (open item) | REAL + fake | pass for what the AC states; gap noted |
| 6.1 | policy; scen s06; forgerun-v3; mutants | REAL + fake | pass |
| 6.2 | scen s06 (non-repeatable effect once; unknown effect `needs_human`); policy; mutants | REAL + fake | pass |
| 6.3 | policy; scen s06, s09; supervisor | REAL + fake | pass |
| 7.1 | scen s07; scheduler | REAL + fake | pass |
| 7.2 | scen s07, s07b, s08; gateway; mutants (approval binding) | REAL | pass |
| 7.3 | scen s07, s07b | REAL + fake | pass |
| 8.1 | gateway sections 1 and 2 (peer uid, forged uid, unconnected socket); scen s08; Linux peer-cred path runs in CI | REAL socket | pass |
| 8.2 | scen s08, s10; request | REAL | pass |
| 8.3 | gateway section 4 (closed command set) | REAL socket | pass |
| 8.4 | gateway; scen s08 (every refusal journaled) | REAL | pass |
| 9.1 | scen s09, s12 doctor; claude-code-adapter | REAL + fake + FIXTURE | pass |
| 10.1 | scen s10; supervisor; forgerun-v3 | REAL | pass |
| 11.1 | accounting (reused count 28; green in check-all); adapter fixtures; no live usage | unit + FIXTURE | pass |
| 11.2 | adapter fixtures; accounting. Indirect | FIXTURE | pass (indirect) |
| 11.3 | accounting, policy, supervisor | unit, REAL store | pass |
| 11.4 | accounting section 5 (one record per attempt; no secret or transcript in exports) | unit | pass |
| 12.1 | Fixture and static part: claude-code-adapter, scen s09, s11, s12, `forgesched-live --plumbing-check` (reused). Live run: none | FIXTURE + fake; live NOT run | **UNVERIFIED** (needs provisioned config dir) |
| 12.2 | macOS arm64 + Docker Desktop: 98/98 scenarios. Linux: CI run 48907585373 at 6145da9, job "forgesched scenarios (Linux)": host backend scenarios all passed (incl. s13 host); container backend passed 12 of 13 scenarios, **s13 failed** | macOS REAL; Linux REAL (CI) | macOS pass; **Linux FAIL** (Defect 1) |

D-NET-1 has no AC of its own; it is a plan §6 contract, evidenced by s13, policy, supervisor and the 7 mutants (track C).

## Test counts

forgesched at 54b089f: policy 266, supervisor 143, request 332, gateway 161, delivery 353 (= 1,255 re-counted; scheduler, accounting, ownership green in check-all), scenarios 98 (macOS). workflow-compat 178. Mutants 73 + 100 killed, 0 survived. Linux CI scenarios: 164 passed, 3 failed (one scenario). `check-all.sh --quick`: exit 0.

## Recommendations

- Push `54b089f`, re-run CI, read the `s13 DIAG` lines, root-cause the Linux container `execute` failure, then re-verify AC-12.2 (one row).
- Run a final `owasp-reviewer` pass only if the Linux fix touches network or container code; the earlier focused pass stands for the rest. Attach the security low notes to the eval input.
- Operator: provision the Claude config dir for the one live run to close AC-12.1.
- QE added one test change: `scripts/tests/forgesched-scenarios.test.py` (diagnostic printing in s13, no new assertion). It touched no production code.
