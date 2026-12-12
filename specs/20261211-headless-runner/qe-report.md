# QE report: WF-009 headless runner and minimal scheduler

Mode: full (production rigor, critical risk). Final re-check of product candidate `a10d5fb`; this record is written at `81c15f2`. `a10d5fb..81c15f2` changes only `specs/20261211-headless-runner/{decisions,linux-acceptance,spec,tasks}.md` (the spec change is `status: approved` to `in-progress`; tasks ticks T1 to T11), so every product measurement below applies to the record head too.

History: supersedes the BLOCKED verdict at `2577380` (blocked only on the AC-12.1 live run; AC-5.1 was already recorded there as partially unmet). Local runs: macOS arm64, Python 3.13, Docker Desktop (development profile). No model was called, the live test stayed skipped, no CI was triggered, no product code was changed.

## QE verdict: FAIL   (product measured at a10d5fb, record at 81c15f2)

The feature is much closer than at `2577380`: the live run happened, CI is green on the only authorized iteration, and the real native gate is proven end to end on the host backend. The verdict is FAIL because of one mandatory AC that is **partially met**:

- **AC-5.1: PARTIALLY MET.** The native profile on the container backend is admitted at submit although it can never get past prepare (open defect D-NATCONT-1). See Defects 1.

Two further items are filed as defects but are not why the verdict is FAIL on their own: AC-9.1 on macOS (D-AUTH-1, an operator decision) and a surviving delivery mutant.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| AC coverage (35 ACs in spec.md) | 35/35 met | 33 met, 2 partially met (AC-5.1, AC-9.1 on macOS), 0 failed, 0 unverified | FAIL |
| `check-all.sh --quick` on the a10d5fb tree (maintainer log, read here) | exit 0 | exit 0, "all run checks passed, 5 skipped". The 5 skips are listed in the log: live test, root/subdir render group, generated-gates under `--quick`, paid evals, real-Docker forgeworker suite. Its scenario row says "host backend only; container NOT verified" | PASS (skips not counted as passes) |
| CI run 48995616093 at a10d5fb (head sha read from the run) | all jobs green | 58 jobs green, 3 skipped by design (Homebrew advisory, prompt evals, release guard) | PASS |
| CI "forgesched scenarios (Linux)" | green, real native gate on host | green. 243 passed, 0 failed, of which the container `s15_real_native_gate` row is a not-applicable early return (see below), so 242 real. Staged-runtime guard in the log: 0 modules loaded from the checkout | PASS |
| s15 real native gate, host backend, Linux CI | cases a, b accepted; c refused as predating; d refused; f fails the secret scan | observed in the log: a and b closed `accepted` with all 10 mandatory checks executed (lint, typecheck, tests, coverage, cve-audit, sast, sast-high, secret-scan, linear-history, commit-lint), `failing: []`; c closed `rejected`, prepare refused "work predates the prepared base"; d refused at submit `base_invalid` / `history_incomplete`; f closed `incomplete`, verify failed on `secret-scan` ("leaks found: 1"). 70.6 s | PASS |
| Container `s15_real_native_gate` "pass 0.0s" (CI and macOS) | not evidence | the scenario returns early as not applicable. Excluded from every count here | EXCLUDED |
| Local suites re-run here at a10d5fb | all pass | request 535/0, history 13/0, supervisor 157/0, gateway 161/0, accounting 28/0, scheduler 120/0, policy 510/0, delivery 392/0, ownership 29/0, privstate 55/0, native-gate-history 16/0, workflow-compat 178/0 | PASS |
| forgesched-scenarios on macOS, container on Docker Desktop then host (re-run here) | all pass | 124 passed, 0 failed (123 real plus the not-applicable s15 label). Container: s01 to s07b, s09, s10, s13, s14, s04, s05b. Host: s11 (macOS host unverified, `needs_human`), s12. No `wf-net-*` network left | PASS |
| forgesched-mutants.py (run here) | 0 survivors | 125 mutants: 123 killed, 1 documented equivalent, **1 survivor** (`delivery:forge-case-walk-dropped`), exit 1. The script is run "by hand"; CI does not run it | FAIL (Defect 3) |
| Linux live acceptance (maintainer's raw evidence, read here) | one live run | see AC-12.1 below | PASS (with stated limits) |
| Security floor: secret-shape grep over the tree, accounting export scan | 0 findings | grep clean apart from a documented example key in an older spec; accounting export test green; no secret scanner binary installed here (grep-based, as before). Live run: no secret shape in argv of the serve process, the run DB, serve logs, run state or exported evidence; `credential_exposures` empty | PASS |
| Privacy of committed spec files | none | local scratch path and acceptance VM and user names are in already-committed `decisions.md` and `linux-acceptance.md` (Defect 5) | FAIL |
| Lint / typecheck / coverage | n/a | no gate covers these Python scripts in check-all | n/a |
| Codex execution | non-goal | unverified by design | n/a |

## Defects

Each is routed to an owner with the fix it needs. Fixing is not QE's job.

1. **AC-5.1 partially met: native profile on the container backend is admitted at submit (D-NATCONT-1).**
   - Observed here: `request.check_envelope(node_profile, envelope, kinds)` takes no profile argument. Called with `container` and every network policy for the native task kinds, it admits all three; only host + `none` is refused. So nothing at submit looks at profile + backend together.
   - Inferred, never run end to end: dispatch gives a container worker WF-008A's depth-1 source bundle, the real prepare then refuses "history incomplete", and the run closes `rejected` after a prepare attempt (a gate attempt, no model spend) was created. CI's container backend runs the gate stand-in, and s15 is host only, so no scenario exercises it.
   - Why it is a gap in AC-5.1: the AC says an unavailable capability or envelope is refused at submit and "no attempt is created". The history the native gate needs is unavailable under that envelope, and an attempt is created.
   - Not met in the other direction either: no test pins the late failure, so the behavior is unmeasured.
   - Owner: backend-dev (`forgesched/request.py`, `check_envelope` called with the profile). Fix: refuse `profile: native` + `backend: container` at submit with `verification_unavailable`, reason such as `native_history_unavailable`, before any row is written, plus a scenario or unit regression (rows absent, stable code). I agree with the main loop's determination that it should be refused at submit.
   - Longer term (WF-008C option c: history checks run on the run repository outside the worker) is a design decision for the maintainers, not a QE call.
   - Related, not a separate defect: AC-2.2 (the gate's exit code decides) holds on the host backend, observed live and in s15. On the container backend the gate decides but can only refuse, so the profile is effectively unsupported there. That belongs to the same fix.

2. **AC-9.1 partially met on macOS: D-AUTH-1 (open since the first live attempt).**
   - On macOS the official login stores credentials in the user's Keychain, not in the dedicated config directory. Under the adapter's isolation (empty HOME, no Keychain read), readiness reports not logged in, so the named action ("run the login with `CLAUDE_CONFIG_DIR=<dir>`") does not make the node ready. The AC requires "an action the operator can take".
   - Observed on Linux: the action works and readiness is `loggedIn: true` under the adapter's exact environment. The macOS cause is inferred from CLI behavior, as decisions.md says.
   - Owner: operator decision (touches D4/D6; real unattended harness authentication is WF-008B scope). Minimum product fix in the meantime: backend-dev changes the readiness message and docs so macOS operators are told plainly that this node cannot be made ready, instead of an action that does not work.

3. **A delivery mutant survives: `delivery:forge-case-walk-dropped` (test gap; the script exits 1).**
   - Mutating the case-insensitive `.forge` walk check in delivery is not caught by the delivery suite on macOS. Decisions.md records it as found and not fixed; a likely cause is the case-insensitive filesystem folding `.Forge` into `.forge` before the walk. That cause is a hypothesis, not tested here.
   - Tasks T8 says the mutants script kills every listed mutant; that does not hold at a10d5fb on macOS. The mutants run only by hand, so CI cannot catch it either way.
   - Owner: backend-dev (test). Fix: a hostile-fixture test that distinguishes the branch on a case-insensitive filesystem, or an explicit, documented platform-equivalent classification in the mutants script. Do not lower the bar by deleting the mutant.

4. **A not-applicable scenario is labelled `pass` (TD-SCEN-NA, evidence integrity, low).** The container `s15_real_native_gate` returns early and the harness prints `pass in 0.0s`. It inflates the CI count (243) and the macOS count (124) by one and reads as real-gate evidence. Owner: backend-dev (test harness): print a distinct not-applicable label and exclude it from the pass count.

5. **Privacy in committed spec files (public repository).** `decisions.md` (the environment round 5 entry) names a local scratch path; `linux-acceptance.md` (isolation and steps sections) names the acceptance VM instance, its admin and runner user names and a workspace-relative home layout. This report does not repeat them. Owner: main loop/maintainer: scrub before any merge or release. They are already in the pushed branch history, so a scrub only helps the tip.

## Per-AC results (at a10d5fb)

Kinds: REAL = real store, WF-008A worker, gateway socket and git; the driven harness is the fake execution adapter unless stated. LIVE = the real Claude Code run on Linux. CI = Linux job log read here. "mac" = re-run here.

| AC | Evidence | Result |
|---|---|---|
| 1.1 | s01 (mac, CI); s15 a, b with the real gate (CI); live run submitted through the gateway and run to a terminal outcome with no TTY | pass |
| 1.2 | s01 verify-fail; s15 f (CI); LIVE: harness `success` twice, verify failed, run `incomplete` | pass |
| 1.3 | s01; delivery 392/0; run branch holds only runner commits | pass |
| 2.1 | s02; request 535/0 | pass |
| 2.2 | s15 (CI, host): the real gate's exit code decides accepted, rejected, incomplete; LIVE: verify exit 1 gave `incomplete`. Container: see Defect 1 | pass (host, direct) |
| 2.3 | s02; request | pass |
| 3.1 to 3.3 | s03, scheduler 120/0, mutants | pass |
| 3.4 | scheduler (unit only) | pass (unit) |
| 4.1 | s04, s11 (mac host: `needs_human`), supervisor 157/0 | pass |
| 4.2 | s05a | pass |
| 4.3 | s05b (`timeout_verified`) | pass |
| 4.4 | s05c; supervisor | pass |
| 4.5 | ownership 29/0; s04 | pass |
| 4.6 | supervisor, forgerun-v3 (in check-all); no scenario | pass (unit) |
| **5.1** | submit refusals: s05b_verification_unavailable, s09, the host + `none` envelope check (request 535/0, reproduced here). **Gap:** native + container is admitted (Defect 1) | **PARTIALLY MET** |
| 6.1, 6.2 | policy 510/0, s06, mutants | pass |
| 6.3 | policy, supervisor, s06, s09; CI refusal demonstration (one refused attempt, no retry) at the earlier candidate; unchanged code path since | pass |
| 7.1 to 7.3 | s07, s07b, s08, gateway 161/0, mutants | pass |
| 8.1 to 8.4 | gateway; s08, s10; Linux peer-uid path in CI | pass |
| **9.1** | s09, s12, adapter fixtures; LIVE on Linux: readiness observed under the adapter's exact environment. macOS: the named action is insufficient (Defect 2) | **PARTIALLY MET (macOS)** |
| 10.1 | s10; supervisor; forgerun-v3 | pass |
| 11.1 | accounting 28/0; LIVE: one cumulative snapshot per attempt, spend and list-price estimate separate, actual `null` with a reason (subscription) | pass |
| 11.2 | LIVE: model reported by the stream; effort recorded `unknown` | pass |
| 11.3 | accounting, policy, supervisor; live run reported the soft cap | pass |
| 11.4 | accounting export scan; live evidence scan | pass |
| 12.1 | see below | pass, reading agreed with limits |
| 12.2 | macOS: 124/0 with container on Docker Desktop (re-run here). Linux CI: host backend with the real gate (s15) and the container backend on rootful dockerd, 242 real passed | pass |

AC summary: 35 ACs, 33 met (3.4, 4.6 unit only), 2 partially met (5.1, 9.1 on macOS), 0 failed, 0 unverified.

## AC-12.1: the live run, and the main loop's reinterpretation

I read the maintainer's raw evidence (kept locally by the maintainer, not committed) and CI.

What the live run established: on a Linux acceptance VM, host backend, trusted envelope, staged runtime identical to the commit, the run went through the real scheduler, WF-008A workers, delivery and the real prepare and verify gates. Prepare succeeded; execute and review (Claude Code, two harness attempts) succeeded; verify exited 1 with all 10 mandatory checks passing and only the review verdict failing; remediation was exhausted at `max_remediation: 0`; the run closed `incomplete`, and the run branch descends from the authorized base with full history. A fake-harness rehearsal with the same real gates closed `accepted` with all 10 checks run, none reused.

| Item | Observed | Limit |
|---|---|---|
| credential readiness | `loggedIn: true`, `authMethod: claude.ai` under the adapter's exact environment | Linux only |
| launch | both attempts launched through `run_attempt`, host backend, exit 0 | |
| stream decode | usage, model and the review text decoded; the review verdict was parsed and enforced by verify | |
| session identity | each attempt summary's session id (taken from the decoded terminal outcome) equals the id the launch asked for | the store's per-execution session and state columns and the runtime event table stay empty for these attempts, so the evidence is the attempt summary only |
| usage | one snapshot per attempt; all figures under scope `unknown` (main and subagent not distinguished, which AC-11.1 allows) | |
| model | `claude-opus-5-5`, as reported | |
| effort | `unknown` (the CLI's init event carries none): reported unverified, as the AC requires | |
| deadline | each attempt carried an absolute deadline (claim + 900 s) under a 3600 s run deadline and ended well inside it | the deadline was set and respected; a kill at the deadline was **not** exercised live (that is the fake scenario s05b) |
| secrets | scan over the run DB, serve logs, run state, exported evidence: none; `credential_exposures` empty | the argv scan sampled one process after the run; attempt argv during the run was not sampled, so "no secret in argv" for the live attempts rests on the adapter's tests, not on an observation |

**My reading of the reinterpretation: I agree.** The AC lists what one live run verifies; it does not ask for an accepted verdict, and T12's done-when is "the live run reaches a native-gate verdict". It did: the gate's exit code decided `incomplete`, which is AC-2.2 working. Reading AC-12.1 as "must close accepted" would make a model's review judgement on a fixture decide the AC, which is not a runner property. The review's FAIL cost nothing it could have hidden: execute delivered exactly the expected content and every mandatory check passed. Two limits I add: (a) the run is on Linux, not the macOS node the AC text mentions; the macOS `needs_human` outcome is pinned by s11 (pass, re-run here), and a macOS live run is blocked by D-AUTH-1 (Defect 2); (b) the deadline row is partial as in the table. Neither makes AC-12.1 fail.

Minor points where I read the maintainer's record more narrowly:
- "No runner process remained": the cleanup log's count shows one non-shell process for the runner user after the serve stop. The likely source is the counting pipeline itself, but that is not shown.
- The store's close record carries result `partial` with state reason `incomplete`; the lifecycle events read `incomplete`. Vocabulary only; no AC is affected.

## Environment faults

None this pass. A first staging with an old `uv` produced an interpreter the closure check refused; it was restaged with a current `uv` as CI does. That was the operator's tooling choice, not a product fault.

## Evidence kinds

- Observed by QE: local suite numbers; the macOS scenario run; the mutants run; CI job list and log lines quoted above; the `check_envelope` behavior; the maintainer's raw live evidence (facts, store dump, gate traces, cleanup log).
- Inferred: native + container failing late at prepare; the Keychain cause of D-AUTH-1; the cause of the macOS mutant survivor.
- Not run: any model call, any CI, any live run, a macOS live run.

## Recommendations

- Fix Defect 1 (small, in `request.py`), add its regression, and re-run this QE for the AC-5.1 row only; that closes the verdict if Defects 2 to 5 are dispositioned. Defect 2 needs an operator decision on whether the macOS limit is recorded as a stated limit of the node or fixed; QE will not reclassify a mandatory AC.
- An owasp-reviewer pass is recommended only if the Defect 1 fix changes container or gateway code beyond a submit-time refusal. The D-SHALLOW-1 and D-RETRY-1 security reviews already ran; the earlier low notes still attach to the eval input.
- QE added no test and changed no product code this pass. This file is the only file written.
