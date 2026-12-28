# TRACEABILITY-QE4: independent pre-provisioning check of the new 8-hour G1 window (WF-008C round 13)

Measured at d1ff298 (branch wf008c-rebase; working tree clean). Read-only: no VM, Docker, network or guest. Written: this file only (uncommitted).
Run locally: wf008c-g1-a20 / judges / k7ctl / net (188 passed, 0 failed; the 5.7a block is skipped on this host) / probes / waitworker: 0 failures.
`wf008c-h5-binding.test.py` could not run here (needs SQLite >= 3.51.3, host has 3.51.1); not re-verified by me (QE3 ran it: 21/0).
Product files: `git diff 87ae3d3 d1ff298 -- wellforge-plugin` is empty, so the product equals the CI-17/18 product. Only driver, tests, CI wiring and records changed.

## Verdict: READY WITH CONDITIONS

No mandatory G1 requirement is without a driver phase in POST_PHASES, and every phase's judge can fail except the weak spots in section 3.
The recent driver changes do not make a mandatory check vacuous or skip it (section 4). The time fits the 480-minute bound (section 5), but the margin is thin if the operator step is late.
Conditions C1-C6 are listed at the end; C1-C3 are host-side traps that would waste the window if missed.

## 1. Requirement table

Status: C = covered by a POST_PHASES phase; C-OD = covered by operator decision (cited); GAP = none. Phase lines are in g1-guest.sh (G), g1-phases-a.sh (A), g1-phases-b.sh (B). Judge lines are in scripts/tests: node-run.py (NR), g1-node.py (GN), g1-net.py (NT).
All phases below are in `POST_PHASES` (g1-host.sh:56) except the pre phases (stage prereq install k1 catalogue predoctor, `PRE_PHASES`) and `images` (the operator step). Nothing is produced only by a phase outside both lists. `wrapup` (G:1528) is outside both; see C5.

| Scenario | Criterion | Evidence required | Driver phase (file:line) | Judge that decides | Status |
|---|---|---|---|---|---|
| S1-S4, E1-E4 (§2.3 1-4, I1, I3, I4) | AC-4.1, AC-1.2-1.4, AC-2.3 | template sha, versions, doctor incl. A20 and egress, pulls by digest with Id = pin, catalogue 0644 | stage G:567, prereq G:579, install G:662, k1 G:670, catalogue G:692, predoctor G:718, images G:738 (pull through `a20_quiesced`, G:770), register G:789 | inline PASS/die; `a20` reader GN:125 | C |
| 5.1 network driver | AC-2.3 | rootlesskit argv | predoctor G:734 | `netdriver` GN:86 | C |
| 5.2a, 5.2b, 5.3a, 5.5 (wrong host), N2, N6 | AC-2.1, 2.4, 3.2, 4.2 | per-target failures from the installed pod and relay, per-run bridge EnableIPv6=false, clean-bootstrap twin has no route, positive controls | loopback G:847 (baseline), net B:81 | `judge_net` NT:727 | C |
| 5.2c, 5.3b (non-global, mapped, AAAA-only) | AC-3.4 | 403 `forbidden_address` per class; AAAA-only fail-closed at connect, zero bytes | nonglobal B:137 | `judge_nonglobal` NT:949 | C; AAAA-only recorded as connect failure by decision 6; a class whose public answer mismatches is BLOCKED and does not fail the phase (finding F5) |
| 5.4, 5.5 (spliced positive, five refusals), K2, K4+, H1, K8a | AC-4.2, 4.3, 6.2 | accepted run, match for execute and review, per-attempt A1 binding, spliced entry, refusals | run G:1000 | `accepted` NR:613 | C |
| 5.6a | AC-5.2 (I11) | relay kill: `egress_enforcement_lost`, roles, one attempt | enforcement G:1068 | `enforcement` NR:660 | C |
| 5.6b | AC-5.2 | forwarder kill, role forwarder | fwdkill B:178 | `judge_loss` NT:869 | C |
| 5.6c | AC-5.2 | loss in the exit slice | exitslice B:203 | `judge_loss` mode exitslice; "not exercised" is RETRY, one more try, then die | C |
| 5.6d (I11a) | AC-5.2 | operator cancel first, loss recorded, ordering discriminated | cancelloss B:243, cancel G:1053 | `judge_cancelloss` NT:915 (RETRY then die) | C |
| 5.7a, 5.7b, 5.7c, 5.8 | AC-5.1 (I12c) | controller SIGKILL, plane running, obligations held, production `Store.claim` refused, catalogue growth, seeded look-alike never adopted, restart, nothing left | crash B:420 (body `do_crash` B:286) | `judge_crash` NT:1049, `restart` NR | C |
| 5.7d (I12a) | AC-5.1 | same for `run-local` | crashrl B:426 | `judge_crash` | C |
| 5.8 literal `ownership_mismatch` | AC-5.1 (I12b) | installed-node reconcile result | crash B:420 emits a fixed BLOCKED line (NT:1115) | n/a | C-OD: TRACEABILITY.md "Operator decisions after QE2" O2 (X9 in `suites` plus never-adopted evidence); recorded gap |
| H1 | I13 | valid native run | run G:1000, suites G:879 (H1/H7 real daemon) | `accepted`; suite counts | C |
| H2 | I13 | predating refused at prepare | h2 A:433 | `h2` NR:843 | C |
| H3, K5 consumed | I13, AC-6.2 | historical, ignored and executed secrets all fail secret-scan; `execute#r1` `authorization_consumed`; canary counts 0 | h3 A:454 | `h3` NR:889, `leaks` GN:284 | C |
| H4 | I13 | shallow, partial, object-missing refused `base_invalid`, nothing created, control accepted | h4 A:504 | inline `pa_verdicts` (fails on any FAIL or no line) | C |
| H5 forged revision | I13 | reports X, delivers Y: not accepted | h5r A:688 | `h5r` NR:904 | C |
| H5 two sub-cases (verdict bound to another attempt/base/plan; stale replay) | I13 | installed-node forged binding | none | deterministic `wf008c-h5-binding.test.py` (CI) | C-OD: operator decision 1 (round 13); installed-node gap recorded |
| H6 | I13 | forged verdict, `.gitleaksignore`, `.gitattributes` filter never decide | h6 A:579 | `h6` NR:843-889 | C |
| H7 | I13 | in-worker `.git/shallow`, one commit, one ref, none unreachable | h7i A:634; suites G:879 | inline `pa_verdicts` | C |
| H8 | I13 | regression | none in G1 | CI | C-OD: O4 and §2.3 step 6 names H1-H7 |
| K1 | AC-6.2 | slot from stdin, encrypted, present | k1 G:670, register G:789 | inline | C |
| K3 | AC-6.2 | value only in the granted worker; absent from relay, forwarder, sandbox siblings, verifier, gates and an ungranted concurrent worker | k3 A:246 (substitute and live K7), k3dual A:289 (real ungranted harness worker, dual adapter) | `k3_judge` GN:570, `k3dual_judge` GN:649 | C (O1: k3dual is the proof; if it cannot be shown K3 is BLOCKED and closure stops) |
| K4 negative | AC-6.2 | wrong digest gives `mismatch`, attempt does not count | k4n A:351 | `probe-mismatch` NR:783 | C |
| K5w | AC-6.2 | write-time refusals | a1 G:966 | inline `refuse` | C |
| K5d, N3 | AC-6.2 | missing, another digest/seq/procedure, expired, profile, worker image, enforcement image, grant, policy: refused before vault copy | k5d A:373, h3 A:454 | `k5d` NR:814 | C (policy case token is loose, F4) |
| K6a, K6b, K6c | AC-6.2 | no record gets nothing; seq 2 without record refused; two same-lifetime deliveries, no source re-read | k3 (run C), k6 A:711 | `restart-seq1` NR:711, `inotify_judge` GN:761 | C |
| K7 | AC-6.2 | non-printing search, live and at rest | k3 (`pa_k7live` A:178, `pa_k7after` A:225), k3dual leaks, k7 G:1207, h3, n1c | `leaks` GN:284 with `controller_binding` GN:210 | C (K7 amendment, integration.md §2.3 and §7.45; positive controls fail the check if the worker or the controller is not seen) |
| K8b | AC-6.2 | `credential remove`, restart, new attempt refused `credential_unavailable` | revoke G:1236 | inline | C |
| K8c | AC-6.2 | records expired, consumption rows kept | k8x A:758 | `k8x` NR:929 | C |
| N1 (synthetic, literal) | AC-6.1 | provider host denied, no byte, one attempt | n1s B:436, n1c B:464 | `judge_n1` NT:1000 | C |
| E5, E6, E8, N5, step 8, E7 | evidence | per-section suite counts, reconcile lines, SUMMARY, host invariants, destroy | evidence B:499, summary G:1564, final G:1219, destroy g1-host.sh:233 | `evidence` NT; host diff | C; E6 relies on per-phase diag (see C5) |

Flags requested:
- Evidence produced only by a phase outside POST_PHASES: none. (`wrapup` is outside; the reconciliation table it prints is extra, not required evidence.)
- Silent downgrades: none found. Every downgrade is an explicit operator decision (H5 sub-cases, I12b literal, H8, supplementary dropped with QE2 section 5, AAAA-only wording, K7 amendment). `supplementary` is absent from `POST_PHASES` as decided.
- Phases whose judge cannot fail: none outright. Weak judges are in section 3.

## 2. Recent driver changes: vacuity check

- `a20_quiesced` (G:180). Order is a clean product A20 check, resumer armed, exact pid+start SIGSTOP, confirmed stopped, command, clean check (up to 10 s), SIGCONT, confirmed running. Every failure path dies or resumes. `"$@" || rc=$?` returns the command's status to the caller, so a failing exempt command still fails the phase where the caller checks. It does not skip any check. When the service is inactive the command runs unpaused and the function dies if the service started meanwhile; a service in `activating` is treated as not active (a narrow race, fail-loud). No `WatchdogSec` exists in the unit, so a paused main process is not killed by systemd.
- The five A20-exempt operations, reviewed independently: (1) `fnsvc` image pulls, G:770, before any run exists, quiesced; the token stays on the pipe stdin of the bracket, and the bracket's helper calls all read /dev/null. (2) tamper write probe as the mapped subordinate uid (G:1137) and (3) as the service identity (G:1139), one bracket (G:1141). (4) K7 EACCES control (A:196), bracket A:198. (5) `netsvc claim2` (B:341), the crash phase's own pause, checked stopped immediately before and A20-clean after, up to 10 s, while still paused. `a20_quiesced` and `netpy` are both defined before any phase runs (the phase files are sourced first). The static audit (`wf008c-g1-a20.test.py`) passes.
- No other service-identity process was found: `sudo -u wellforge` occurs only at G:141, G:1139, A:196, B:26. `sudo -u "$OP"` is the operator's own uid. Docker, SQLite reads, git, fixtures and `docker exec` run as root against the identified socket. `docker exec --user 10001/10002` and the N6 twin create container-namespace processes of the same class the product's own worker has. This was never exercised live with the new `h7i`, `net` and `nonglobal` phases while a run is held, but it is the same class as the product's own `_egress_verify` execs.
- Residual live risk: the root-helper rewrite of 1cdd021 (`wfdocker`, `svcread`, `rogit`, `fx*`, `a20_clean`) and the quiesce of d1ff298 have run only in static tests. The previous window ran 8d715ae, which still used service-identity helpers. CI run 19 is planned after the window. The first live use of the new helpers is therefore `images`, `register`, `a1` and `run` in this window (see C4).
- Run-bound `wait_worker` (G:288): with a run it filters on `wf.run` (the product sets the label with the full run id, run.py:664) and fails on more than one live relay; without a run it needs exactly one relay. All unbound callers (tamper, fwdkill, cancelloss, net, nonglobal, crash, h7i) run one run at a time. It cannot return a leftover's worker for a bound call. `k3` also asserts the worker's `wf.run` equals the run (A:264).
- Amended K7 controller binding (GN:210 and the `leaks` branch): exempts exactly one process, by argv shape, interpreter, service uid, parent = service main pid, session leader, node cgroup, non-dumpable (/proc owner root), request bound to the granted run and attempt and granting exactly the slot, environment exactly PATH and the slot, the value only under that slot. More than one candidate fails; none fails (positive control, `ok = len(ctl_ok) == 1`); its children and session members are searched like any process; `pa_k7after` requires the controller and its scratch directory gone and a fresh unexempted search. The EACCES control is "denied" on any `sudo -u wellforge cat` failure, partly mitigated by the root-readable control (finding F4). It does not make the K7 live check vacuous.

## 3. Weak points (not blocking, none can pass a missing proof by absence except as stated)

- F4a. `tamper` host probes (G:1137-1141, judge at G:1143): `tamper_probes` swallows every error (`|| true`) and the judge only fails on the text `WRITABLE` or empty output. If the `setpriv` or `sudo -u wellforge` probe failed to run, its error text would pass. The evidence lines print both outputs, so the reviewer can see it; this predates round 13. Condition C6: read the two `tamper OBSERVED` lines and require seven-plus `errno:` entries each.
- F4b. `k5d` policy case accepts the reason tokens `not_authorized,authoriz`, loose enough to match nearly any refusal; the class `authorization_refused`, launched=false, no worker and no exposure are still asserted. Weak on the specific cause only.
- F4c. K7 EACCES: any failure of the `sudo` probe reads as "denied".
- F5. A `BLOCKED` verdict from the net judges does not fail a phase (`_emit` returns 0). `nonglobal` can end BLOCKED per class if a public wildcard answer is not as planned; `crash` always emits exactly one BLOCKED line (5.8 literal, decision O2). The host `post` therefore continues. The closure reading must be: BLOCKED count equals the single 5.8 line, NOT-RUN = 0, FAIL = 0 (`G1 SUMMARY`).
- `summary` and `evidence` do not assert that every POST phase completed. `post` stops at the first failure, so a full run implies it; manual per-phase runs would need a completeness check (done files).

## 4. Hard stops the driver gives you

`die` stops the phase, `post` stops the list, the watchdog finishes at minute 470. Nothing resumes automatically. `clock()` refuses a new guest phase from minute 460 (not `summary`, `wrapup`, `d7revoke`).

## 5. Time (create to destroy, bound 480 min, guard 460, watchdog 470, reserve 20)

Sources and their quality:
- RUNBOOK section 2 table (estimates, padded): create 4, push 1, prereq 5, install/k1/catalogue/predoctor 8, guest `stage` about 3 (not itemized; "before the operator step about 20 min"), operator 5-10, register 3, loopback 2, suites 40, a1 2, run 15, restart/cancel/enforcement/tamper 40, wiring 15, k7 10, group A 150, group B (with evidence) 70, final/revoke/summary 20, collect+destroy 5. k3..summary = 305 (matches integration.md §7.45).
- `harness` has no RUNBOOK row. It downloads and verifies the pinned Claude Code binary and builds an image: **unknown**, estimated 5-10 min.
- Measured (guest-clock gaps between run ids inside one window; the host state-dir file mtimes are copy times and were not used): restart about 6.4 min in both of two earlier windows (wfg1-197e4ecb, wfg1-143196e3); cancel, enforcement and tamper about 0.4 min each; wiring through revoke 1 to 10 min. So the old-phase RUNBOOK numbers (restart..tamper 40, wiring/k7/final/revoke/summary 45) are padded by about 60 min. Not measured at all: suites, harness, and every round-13 phase except the first three `k3` passes (a third pass ran about 14 min before the A20 refusal).
- Bottom-up estimate from the driver's holds, timeouts and run counts (my own, unmeasured): group A about 171 min (k3 28, k3dual 18, k4n 8, k5d 20, h2 6, h3 12, h4 8, h6 15, h7i 8, h5r 8, k6 30, k8x 10); restart/cancel/enforcement about 10; group B about 106 (fwdkill 6, exitslice 10, cancelloss 10, net 8, nonglobal 8, crash 20, crashrl 18, n1s 6, n1c 20); tamper 1, wiring 10, k7 5, evidence 1, final 5, revoke 5. Total k3..revoke about 315 (plausible range 285-345), against the RUNBOOK 305.

Timeline in minutes since `create` (clock starts at create, `stage` and `preflight` are before it):

| Segment | Best (operator step at about 25) | Worst (operator step at the 45-minute deadline) |
|---|---|---|
| create..predoctor (pre phases, unattended) | 20 | 20 (then waits until 45) |
| operator step (3 pulls, quiesce adds seconds) | 25 to 33 | 45 to 55 |
| register 3, harness 8 (unknown), loopback 2, suites 40 (estimate), a1 2, run 15 | 70, ends 103 | 70, ends 125 |
| k3..summary, RUNBOOK basis 305 | ends 408 | ends 430 |
| k3..summary, bottom-up central 315 | ends 418 | ends 440 |
| wrapup (no open runs), collect, destroy | +5 | +5 |
| Finish, RUNBOOK basis / bottom-up | 413 / 423 | 435 / 445 |
| Margin to 480 | 67 / 57 | 45 / 35 |
| Margin to the 460 guard for the last guarded phase (revoke starts about 5 min before the end of k3..summary) | about 47-37 | about 25-15 |

Fits: yes, on both bases. Margin is 35-67 minutes to the bound, but only 15-25 minutes to the guard in the worst operator timing, which is an overrun tolerance of about 5-8% of the k3..summary block. A late operator step, a RETRY in `exitslice` or `cancelloss`, or one slow `wait_closed` would consume it. If the guard trips, `revoke` (K8b) and the closing evidence are the phases lost, and the watchdog then runs wrapup, collect and destroy.
Dominant phases: group A about 54%, group B about 33%, suites 40 min (fixed, unmeasured), pre/operator/setup about 8%.

Latest safe start per phase (elapsed minutes since `create`; bottom-up central estimate, so the last guarded phase `revoke` finishes by 460; with the RUNBOOK 305 basis add about 10 to each): k3 146, k3dual 174, k4n 192, k5d 200, h2 220, h3 226, h4 238, h6 246, h7i 261, h5r 269, k6 277, k8x 307, restart 317, cancel 325, enforcement 326, fwdkill 327, exitslice 333, cancelloss 343, net 353, nonglobal 361, crash 369, crashrl 389, n1s 407, n1c 413, tamper 433, wiring 434, k7 444, evidence 449, final 450, revoke 455. Expected `k3` start is 103 (best) to 125 (worst), so the slack at k3 is about 21 to 43 minutes. Suggested checkpoints: elapsed at k3 start at most 125; at k6 start at most 277; at crash start at most 369. Beyond that the list will not complete.

## 6. Conditions

- C1 (authorization and candidate sha). The operator's authorization names `1cdd021`. The quiesce bracket the operator asked for is `d1ff298` (one commit later; driver, test and records only). Provision `d1ff298` only if the operator confirms that sha, and put it in `G1_AUTHORIZED_BY`. A window on `1cdd021` would not contain `a20_quiesced`.
- C2 (stale staged archive). `g1-state/sha`, `src.tar` and `src.gitbundle` are from `8d715ae`. `pre`, `create` and `push` never compare them with `G1_SHA` (g1-host.sh create:118, push:133, pre:162). Run `stage` with `G1_SHA=<d1ff298 full sha>` and check `cat g1-state/sha` before `pre`, else the guest receives the old driver.
- C3 (window kind). Set `G1_WINDOW=acceptance` explicitly in the operator command (the previous guest was created as `g2` from an inherited variable). `g1-state` currently has no `instance` or `window.mode`, so the environment decides at `create`.
- C4 (first live use of the root helpers). Accept that `images`, `register`, `a1` and `run` are the first live exercise of the 1cdd021/d1ff298 helpers; a failure there is a driver defect that the "no further remediation rounds" rule leaves unfixable inside this window. The a20 test, shell behaviour test and `bash -n` cannot replace it. If the operator wants more assurance before spending the window, the only in-scope option is CI run 19 first, which the authorization reserves for after; this is the operator's call.
- C5 (teardown evidence). After `post`, run `g1-host.sh guest wrapup` (not clock-gated) before `collect`, so the reconciliation table is in the evidence file; RUNBOOK section 4 does not say so (only the diagnostic section does). The per-phase diagnostics already carry each run's reconcile record.
- C6 (reading rule). Closure requires `G1 SUMMARY` FAIL=0, NOT-RUN=0, BLOCKED equal to the single 5.8 literal line (any other BLOCKED, for example a `nonglobal` class, stops closure), and a read of the two `tamper OBSERVED` outputs (F4a).
- C7 (operator timing). Plan the operator step at about create+25 min. The deadline of 45 minutes is a hard refusal in `g1-host.sh` (`OPERATOR_LATEST_S`), and the guest waits safely at the pause.

## 7. Defects and environment faults

Defects: none blocking. Findings F4a-c, F5 and the C2 host-driver gap are low or process-level and are listed above.
Environment faults: none. (`wf008c-h5-binding.test.py` not runnable on this host because of the SQLite version; QE3 ran it.)
owasp-reviewer: not needed for this driver-only pass; the K7 amendment already has a CONSISTENT security confirmation (§7.45).
