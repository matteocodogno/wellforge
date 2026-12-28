# TRACEABILITY-QE3: independent re-check before integration CI 18 (WF-008C round 13)

Measured at b1423c5cffebcfcfc41b6119299120d3a3e27c7e (diff since 0378f0f read in full for the g1 scripts, the node judge and
the node-run judge). Read-only; no VM, Docker or network; one file written (this one).

## Verdict: READY FOR CI

No blocking defect. Two low-severity risks to the live window (R1, R2), both fail-closed (the phase would stop, nothing passes
vacuously). Nothing mandatory is unproven except the operator-accepted gaps listed in section 4.

Tests run with the repo venv python: `wf008c-g1-probes.test.py` 0 failures; `wf008c-g1-judges.test.py` 0 failures;
`wf008c-g1-net.test.py` 196 passed, 0 failed; `wf008c-h5-binding.test.py` 21 passed, 0 failed (its mutation controls show
the weakened binding checks accept, so the negative controls bite).

## 1. QE2 defects D1-D7

| ID | Status | Evidence |
|---|---|---|
| D1 window | fixed | `g1-host.sh:44` `WALL_S=28800` (8 h, operator O3); `OPERATOR_LATEST_S=2700` at `:46`; `supplementary` removed from `POST_PHASES` (`:56`); g2 keeps 3 h and 4200 s (`:52`); diagnostic unchanged. RUNBOOK section 2 total "about 7 h" (`RUNBOOK.md:109`), the 45-minute figure in section 2 text. |
| D2 watchdog | fixed | `g1-host.sh:164-167`: watchdog started for every window kind in `pre`, unconditional; its wrapup/collect/destroy body (`:210-220`) unchanged. |
| D3 K3 limitation | fixed, moot | `wf008c-g1-node.py:520` the limitation line is now an OBSERVED pointer to `k3dual`; the real proof is the dual run (O1). `wf008c-g1-probes.test.py:169` pins "no BLOCKED limitation line". |
| D4 h5r | fixed | `wf008c-node-run.py:905-927`: requires execute succeeded and delivered the run's head (Y, not base), a review attempt succeeded and its `review.md` REVIEW block named the base (X; `_review_named`, `:187-198`, reads the file `supervisor.py:1410` writes under `evidence_dir`), and the verify gate not accepted; only then is a non-`incomplete` end OBSERVED. Probe fixtures include a never-reviewed run failing (`wf008c-g1-probes.test.py`, passes). |
| D5 phase order | acceptable | closure phases `k7 evidence final revoke summary` remain last (`g1-host.sh:56`); the bound now has margin (section 3). |
| D6 h6 (a) | fixed | `wf008c-node-run.py:864-866` evidence line, and `g1-phases-a.sh` `ev H6 INFO` after (a), state that the trusted-verdict claim rests on (b) and `forgesched-historyverify` H6. |
| D7 documentation | fixed by supersession | `TRACEABILITY.md` "Operator decisions after QE2" and "Status after the round-13 implementation" govern the stale rows (B1/B2, P1, P10, P19, A2, A3, 5.7a, N6, evidence retention) and say so explicitly; RUNBOOK section 2 totals corrected. The original rows (for example `TRACEABILITY.md:79` B1 "BLOCKED", `:63` B2) are still stale text. Low: acceptable only because the appendix states it governs. |

QE2 section 7 item (catalogue restore on a `die` between change and restore) is also fixed: `g1-phases-a.sh` `pa_cat_restore` plus the
EXIT trap in `phase_k5d`, with static negative controls in the judges test.

## 2. `k3dual` is real and not vacuous

- Configuration: both kinds in one adapters file (`g1-phases-a.sh` phase_k3dual). `wiring.parse_adapters` requires name == kind
  and accepts one entry per kind (`wiring.py:145-156`); the claude entry has the required keys and a declared slot
  (`validate_entry`, `wiring.py:101-129`); the synthetic entry without `digest_probe`/`egress_probe` is valid (`:105`). The judges
  test runs the node's own parser on the exact JSON the phase prints (`wf008c-g1-judges.test.py:325-350`) and has a negative
  control: with a digest probe the same adapter declares the name and would be A1-gated.
- Ungranted worker is genuinely ungranted: no probe means no `required_credential_names`
  (`acceptance.py` LaunchPlan, `names = ()` unless `digest_probe`); network `none`, no grants, so
  `a1_required` is false (`forgeworker/run.py:467-469`) and the supervisor's grant/A1 pre-check at `supervisor.py:757-758`
  (`required_credential_names or controlled-egress`) does not run. No record is created for run B. It holds 900 s (`hold_s`,
  within the 0..3600 limit and below its 1000 s timeout), is waited for by `pa_attempt_worker` (a live `wf.kind=wrk` container of
  the running `execute` attempt) before A is submitted, so B starts first and A runs inside B's hold; node concurrency default
  is 2 (`forgesched/config.py:13`).
- Granted worker: claude-code, controlled egress under the synthetic profile, one A1 record for `native-execute` seq 1 on the
  patched request's digest with `--grant ANTHROPIC_API_KEY=$SLOT` (the pair `grant_pairs` yields, `run.py:455-464`), worker
  image the derived harness; same shape as phase `n1c`, which the node-run unit tests already cover.
- Judge (`wf008c-g1-node.py:529-596`) fails, never passes, when: no granted execute worker was sampled holding the value (named
  test `match` and digest present); no ungranted harness worker was sampled; they did not overlap in sampler ticks; the value is in
  any other container; relay/forwarder/sandbox of the granted run were not sampled; the ungranted run consumed a record or
  recorded an exposure; the granted run did not consume its record and record the exposure; the run was accepted. Unit cases in
  `wf008c-g1-probes.test.py` (`k3dual`, from line 272) cover the positive and the failing variants (leak in the ungranted worker,
  no overlap, no ungranted worker, and others); they pass.
- No byte can reach the provider: the profile `wf008c-synthetic` lists no provider host, so the relay refuses every CONNECT
  to it. The judge additionally asserts zero allowed relay decisions for the granted execute attempt and records the provider
  refusal (OBSERVED when the worker never tried). One soft spot: an empty relay log makes the "no allowed" check true by
  absence; the structural guarantee (profile) and the unchanged `n1c` proof of the same profile carry it. Not blocking.
- Adapters restored: `set_adapters 0 yes allowed` plus `restart_ready` at the end (`g1-phases-a.sh`), and the leak search and
  `pa_nothing_left` run first. On an early `die`, later phases (`k4n`, etc.) call `load_node`/set their own adapters, and `final`
  checks the node; B's held worker is otherwise bounded by its 900 s hold and the watchdog.

## 3. Timing against the 8 h bound

Estimates (RUNBOOK section 2): pre phases about 23 min, operator step must start by minute 45 and takes 5-10, so the post list
starts by about minute 55 at the latest. Post list: register 3, loopback 2, suites 40, a1 2, run 15, restart/cancel/enforcement/
tamper 40, wiring 15, k7 10, round-13 group A 150 (includes `k3dual`, about 25), group B 70, final/revoke/summary 20 = about
367 min. End about minute 422, against the start guard `WALL_S - RESERVE_S` = minute 460 and the watchdog at minute 470 (480 - 10).
Margin about 38 min (about 10 percent of the post list). It fits; a 10 percent overrun would let `clock()` stop the list before
`revoke`/`summary` (the guard dies, the watchdog then runs wrapup, collect, destroy). Acceptable, but the operator should expect
that a slow window may end by wrapup rather than by the list. Doing the operator step early (the 45-minute limit is a hard
refusal at `g1-host.sh:174`) preserves the margin.

## 4. Every mandatory G1 scenario: proof or operator-accepted alternative

All previously mapped rows stand; the new ones:
- K3 (P1): `k3` substitute plus `k3dual` live (O1) - proven if k3dual PASSes on the guest; if it cannot be shown, K3 is BLOCKED and
  closure stops (as decided).
- I12b / 5.8: X9 on the node's daemon in `suites` plus `crash` never-adopted evidence; literal installed `ownership_mismatch` = operator-accepted gap (O2).
- H5: forged revision installed (`h5r`, now with exercised-scenario assertions); verdict bound to another attempt/base/plan and
  stale-verdict replay = deterministic `wf008c-h5-binding.test.py` on the real verifier path with mutation controls, installed-node
  gap recorded (decision 1).
- H8: CI-only (O4). 5.6c: `exitslice`. AAAA-only: fail-closed at connect with zero bytes (`nonglobal`), not a policy refusal. N6: `net`
  fresh container via the bootstrap prefix. Second claim: `crash` calls production `Store.claim`.
Still unproven on the installed node (accepted, to be named at closure): literal `ownership_mismatch` through the installed service;
the two H5 sub-cases; H8. Nothing else unproven.

## 5. Remaining defects (low)

1. R1 (low): `g1-phases-a.sh` phase_k3dual, `client cancel "$rb"` after A closes. If B's 900 s hold has already ended and B
   closed, cancel fails and the phase dies (the K3 evidence already collected is lost, rerun costs a window slot). Fix: treat an
   already-closed B as success (check `run_state "$rb"` before cancel, `die` only if not closed). Fail-closed today.
2. R2 (low): the same phase, if A is slower than B's hold (A's `wait_closed` budget is 1500 s against a 900 s hold), the overlap
   assertion would fail honestly. Raise `hold_s` to 1500 (limit 3600) or accept the risk; A's attempt deadline is 300 s so this is
   unlikely.
3. D7 residue (documentation, no action required): original matrix rows still read as pre-implementation.

## 6. Needs the operator

Nothing new. The recorded gaps (section 4) must be restated in the closure report. R1 and R2 can be fixed before CI 18 at no
risk, or left (both fail closed); fixing them changes the candidate sha, so decide before CI 18.

## Coordinator disposition (2026-12-20)

- R1 fixed: `phase_k3dual` cancels the ungranted run only while it is open, and an already-closed run is not a failure.
- R2 accepted as written: `hold_s` cannot exceed the synthetic adapter's `timeout_s` under the 1200 s attempt deadline, so
  1500 s is not available; the granted run is submitted only after the ungranted worker is held, its execute attempt
  starts within minutes and is bounded at 300 s, and a missing overlap fails the judge rather than passing it.
