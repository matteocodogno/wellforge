# QE report: WF-009 headless runner and minimal scheduler

Mode: full (production rigor, critical risk). Pass measured at `59b0be4` (= `588a3b5` plus a docs-only decisions commit; the code under test is identical). Earlier partial pass at `c28c02c`/`eb6592e` is superseded. Python: `wellforge/.venv/bin/python` 3.13, SQLite 3.54.1. Docker Desktop 28.5.1 (profile `docker-desktop`, development only). The real `claude` CLI was never run; no model was called; the live test stayed skipped.

## QE verdict: FAIL   (measured at 59b0be4)

One executed check failed: AC-12.2, Linux half (CI run 48868852232, job "forgesched scenarios (Linux)"). The AC-12.1 live portion is UNVERIFIED (prerequisite missing), which on its own would give BLOCKED.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| `check-all.sh --quick` (docker-desktop env) | exit 0 | exit 1, one failure: `workflow-compat.test.py` (165 passed, 1 failed) on `scripts/forgesched/request.py`. Every other suite ok | KNOWN, pre-existing; operator decision pending (see below) |
| forgesched suites (host + container) | all pass | delivery 353, ownership 29, policy 178, accounting 28, gateway 161, request 332, scheduler 120, supervisor 138: 0 failed | PASS |
| forgesched-scenarios (macOS arm64: container on Docker Desktop, then host) | all pass | 86 passed, 0 failed (12 container scenarios + 2 host) | PASS |
| forgerun-v3 / forgeworker-runner-session | all pass | 435 / 189 passed; all other forgerun-* and forgeworker-* suites ok; forgeworker-docker real daemon ok | PASS |
| harness suites + claude-code adapter | all pass | execution 35, contract 51, conformance 57, matrix 19, runtime 90, claude-code-adapter 31; `matrix --check` ok | PASS |
| forgesched-mutants.py | 0 survivors | 66/66 killed | PASS |
| forgerun-v3-mutants.py | 0 survivors | 100/100 killed | PASS |
| forgerun-obligations-mutants.py | unchanged vs base c71351d | base: 336 mutants, 305 killed, 29 survived (11 documented equivalent), 2 invalid, rc=1. Head: same 336 run, identical 29 survivors (same names), 0 new, 0 fixed | UNCHANGED (pre-existing gap, not caused by WF-009) |
| forgesched-live.test.py | stays skipped | skipped (WF009_LIVE unset); `--plumbing-check` PASS ("plumbing only, NOT a verification of Claude Code") | OK |
| Security floor: secret scan of c71351d..HEAD | 0 findings | only synthetic test fixtures (`sk-ant-fixture-`+uuid, `sk-ant-api03-`+`Zq7`*20, `ghp_`+`k9`*18) and the scanner's own regex; no credential-named files added; no `/Users/` or token text in exports (a test pins it). grep-based: gitleaks/trufflehog not installed | PASS |
| Security floor: no hardcoded credentials | 0 | none outside the fixtures above | PASS |
| Security floor: no transcript or credential text in exports | none | forgesched-accounting section 5 "exports carry no secret and no transcript" passes (28/28) | PASS |
| AC coverage | 35/35 (1.1 to 12.2) | 33 verified; 12.1 partly unverified (live); 12.2 Linux half failing | see table |
| AC-12.1 live run | one live run | not run: operator has not provisioned the dedicated Claude config dir (`WF009_LIVE=1` + `WF009_CLAUDE_CONFIG_DIR`) | UNVERIFIED (prerequisite) |
| AC-12.2 Linux CI | job green | run 48868852232 (588a3b5), "forgesched scenarios (Linux)" FAILED at step "Verify the node interpreter": `closure_unverified`, `/opt: group_other_writable` | FAIL |
| Linux gateway peer-uid | green | earlier Linux failure fixed by a5e914f; in run 48868852232 the hooks job now fails only on workflow-compat | PASS |
| Lint / typecheck / coverage | n/a | no coverage or lint gate covers these Python scripts in check-all; shellcheck ok | n/a |

## Defects

1. **Linux scenarios job cannot start** (owner: T11 / devops; CI config, not product code). Repro: CI run 48868852232, job 150279543560, step "Verify the node interpreter". `/opt/wf-node-python` is root-owned `drwxr-xr-x`, but the runner image's `/opt` is group/other writable, and WF-008A's first-stage path rule judges every ancestor, so `forge-worker.py check` returns `closure_unverified`. Fix direction: put the node interpreter under a directory chain with no group/other-writable ancestor (not `/opt` on this image), then re-run. The scenarios never ran on Linux, so the AC-12.2 Linux half (host backend with real native-gate attempts; container on rootful dockerd) has no evidence yet. Previous round (run 48842824696 at c28c02c) failed earlier ("no interpreter passes the closure check"); that round's fix did not reach this.
2. Fixed since the earlier pass, now verified (it was missed earlier, not new): gateway `peer_uid` accepted an unconnected socket on Linux (`got None, want peer_unknown`). Root cause: SO_PEERCRED succeeds with pid 0 / uid -1 on an unconnected socket and the code did not reject it. Fixed in a5e914f (refuses pid<=0 or uid==-1); gateway test 161/161 locally and the Linux gateway step no longer fails.

Known, not a WF-009 verdict row: `scripts/tests/workflow-compat.test.py` fails "no command, agent, hook or skill reads the definitions or a compiled plan" because `scripts/forgesched/request.py` refers to a compiled plan. Pre-existing, awaiting an operator decision; the test was not modified. It is the only reason `check-all.sh --quick` exits 1 and the reason the CI "plugin hooks" job is red. A release/tag stays blocked until it is decided.

Environment faults: none found.

Blocked / unverified:
- AC-12.1 live run: needs the operator to provision a dedicated Claude config dir via the official login flow, then `WF009_LIVE=1 WF009_CLAUDE_CONFIG_DIR=<dir>` (one paid attempt). Until then credential readiness (live), launch, stream decode, session identity, usage, model and deadline are verified only on recorded stream fixtures and the fake harness. Expected live outcome on macOS: `needs_human`, native verdict unverified (pinned by s11).
- Codex execution: recorded unverified (non-goal).

## AC to evidence

Legend: REAL = real forgerun store, forgeworker (host or container backend), gateway on a real socket, scheduler/serve, real git. The harness being driven is always the fake execution adapter (scripted worker). FIXTURE = recorded Claude Code stream fixtures, no live model. "scen" = `scripts/tests/forgesched-scenarios.test.py` (macOS: container on Docker Desktop + host; sNN = scenario id). All listed passed at 59b0be4 unless stated.

| AC | Evidence (file :: scenario/section) | Kind | Result |
|---|---|---|---|
| 1.1 | scen s01 (submit through the socket, headless launcher with no TTY, own session, runs to `accepted`) | REAL components + fake harness | pass |
| 1.2 | scen s01 verify-fail run (harness success, verify failed: `incomplete`); forgesched-delivery, forgesched-supervisor | REAL + fake | pass |
| 1.3 | scen s01; forgesched-delivery (runner never writes spec status; hostile workspace fixtures) | REAL | pass |
| 2.1 | scen s02 (full is default; native at critical risk refused `profile_not_permitted`); forgesched-request | REAL + fake | pass |
| 2.2 | scen s01 (prepare, spec-approval, execute, review, verify, close; gate exit code decides); forgesched-supervisor. No scenario cites "2.2" by id: indirect | REAL + fake | pass (indirect) |
| 2.3 | scen s02 (one task per plan step, `plan_not_executable` on claude-code, gate:ci mapping); forgesched-request | REAL + fake | pass |
| 3.1 | scen s03 (342 live samples, max 2); forgesched-scheduler | REAL + fake | pass |
| 3.2 | scen s03 and s02 (start/completion edges, dependent `incomplete`) | REAL + fake | pass |
| 3.3 | scen s03; forgesched-scheduler; forgesched-mutants (footprint overlap) | REAL + fake | pass |
| 3.4 | forgesched-scheduler (deterministic dispatch order). Unit level only, no scenario | unit, REAL store | pass |
| 4.1 | scen s04 (SIGKILL serve mid-attempt, restart, reconcile; attempts lost then succeeded); forgesched-supervisor; host variant s11 | REAL (container) | pass |
| 4.2 | scen s05a (killed controller -> reconcile -> retry) | REAL + fake | pass |
| 4.3 | scen s05b (silent sleeper killed at the deadline, `timeout_verified`); s04 (deadline survives restart) | REAL + fake | pass |
| 4.4 | scen s05c (cancel_requested, termination_verified, reconciled facts); forgesched-supervisor | REAL + fake | pass |
| 4.5 | forgesched-ownership (29); scen s04 (take-over after a crash) | REAL | pass |
| 4.6 | forgesched-supervisor; forgerun-v3 (`reopen_run`); forgerun-v3-mutants. No scenario | unit, REAL store | pass |
| 5.1 | scen s05b_verification_unavailable, s09 (harness_unavailable); forgesched-request | REAL + fake | pass |
| 6.1 | forgesched-policy; scen s06; forgerun-v3 (requeue gives a new seq/fence); forgesched-mutants | REAL + fake | pass |
| 6.2 | scen s06 (non-repeatable effect runs once; no retry on an unknown effect, `needs_human`); forgesched-policy; mutants | REAL + fake | pass |
| 6.3 | forgesched-policy; scen s06 and s09; forgesched-supervisor (pre-launch refusals never retried) | REAL + fake | pass |
| 7.1 | scen s07 (run A pending, run B accepted); forgesched-scheduler | REAL + fake | pass |
| 7.2 | scen s07, s07b (head moved), s08 refusals (`scope_change_refused`, `approval_stale`, `invalid_transition`); forgesched-gateway; forgesched-mutants (approval binding) | REAL | pass |
| 7.3 | scen s07 and s07b (preauthorized not asked again; non-preauthorized asked at the reachable head) | REAL + fake | pass |
| 8.1 | forgesched-gateway section 1 (peer uid, incl. unconnected-socket refusal) and section 2 (forged body uid ignored, unknown uid, role); scen s08. Linux peer-cred path: CI gateway step | REAL socket | pass (macOS local; Linux CI gateway step green) |
| 8.2 | scen s08 and s10 (`scope_change_refused`); forgesched-request | REAL | pass |
| 8.3 | forgesched-gateway section 4 (closed command set) | REAL socket | pass |
| 8.4 | forgesched-gateway; scen s08 (every refusal journaled, run unchanged) | REAL | pass |
| 9.1 | scen s09 (missing binary, unprovisioned config dir, missing grant, each with a named error and operator action, no hang) and s12 doctor; claude-code-adapter | REAL + fake + FIXTURE | pass |
| 10.1 | scen s10 (store refuses claims after accepted/incomplete); forgesched-supervisor; forgerun-v3 | REAL | pass |
| 11.1 | forgesched-accounting (28); claude-code-adapter fixtures (resume, multi-model, missing usage, truncated) | unit + FIXTURE; no live usage | pass |
| 11.2 | claude-code-adapter fixtures (model/effort, `unknown`); forgesched-accounting. Not cited by id in a scenario | FIXTURE | pass (indirect) |
| 11.3 | forgesched-accounting, forgesched-policy, forgesched-supervisor (soft budget, dispatch refusal) | unit, REAL store | pass |
| 11.4 | forgesched-accounting section 5 (one record per attempt; exports carry no secret or transcript) | unit | pass |
| 12.1 | Fixture/static part: claude-code-adapter (31), scen s09, s11, s12, `forgesched-live --plumbing-check`. Live run: none | FIXTURE + fake; live NOT run | **UNVERIFIED** (needs the provisioned Claude config dir). s11 pins the macOS host outcome `needs_human` on the REAL host backend |
| 12.2 | macOS arm64 + Docker Desktop: full scenario suite, 86 passed. Linux: CI run 48868852232, job "forgesched scenarios (Linux)" | macOS REAL; Linux not executed | macOS pass; **Linux FAIL** (defect 1) |

## Test counts (59b0be4)

forgesched: 1,298 assertions in 8 unit/integration suites, plus 86 in scenarios. forgerun-v3 435. forgeworker-runner-session 189. Harness 283 across 7 suites (claude-code adapter 31 included). Mutants: 66 + 100 killed, 0 survived. `check-all.sh --quick`: 165 passed, 1 failed (pre-existing workflow-compat).

## Recommendations

- Fix defect 1 (CI node-interpreter location) and re-run the CI job; then AC-12.2 can close.
- Operator: decide the `workflow-compat` / `request.py` question; provision the Claude config dir for the one live run.
- Run an `owasp-reviewer` pass: the feature adds a Unix-socket gateway with peer-uid auth, a delivery path that handles untrusted workspaces, and credential handling (the caller invokes the reviewer).
- QE added no tests and touched no production code.
