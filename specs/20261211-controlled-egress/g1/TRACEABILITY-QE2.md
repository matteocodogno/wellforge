# QE2: independent final validation of the round-13 G1 driver (before integration CI 18)

Validated 2026-12-20, read-only, at `0378f0ff33c44b23f4cdc85291b8f69cf686102e` (branch `wf008c-rebase`, clean tree).
Sources read: `TRACEABILITY.md`, `TRACEABILITY-QE.md` (incl. "Operator decisions, round 13"), `integration.md` §2.3, §3, §7.43,
`RUNBOOK.md` §2, §4.3, `g1-host.sh`, `g1-guest.sh`, `g1-phases-a.sh`, `g1-phases-b.sh`, `wf008c-g1-node.py`,
`wf008c-node-run.py`, `wf008c-g1-net.py`, the four tests, and the shipped code the implementers cite. Nothing was executed on
a guest. The four tests were run with the repository venv and pass: `wf008c-h5-binding` 21/0, `wf008c-g1-net` 196/0,
`wf008c-g1-probes` 0 failures, `wf008c-g1-judges` 0 failures. All four are wired into `.github/workflows/ci.yml:1697-1700`.

## Verdict: READY WITH CORRECTIONS

The driver now has a phase (or a recorded, operator-accepted alternative) for every mandatory G1 scenario except two items
that need an operator decision (K3 "ungranted concurrent worker", I12b literal `ownership_mismatch`), and the window as
planned does not fit its 6-hour bound. CI 18 must not be started until corrections 1 to 5 are committed (the candidate sha
must contain them) and the operator has ruled on items O1 to O3.

## Coverage judgement, per requirement

| Scenario | Proven by | Judgement |
|---|---|---|
| S1-S4, 5.1 | pre phases, `register`, `predoctor` | covered |
| 5.2a/b, 5.3a, 5.5, N2, AC-1.4/I2, AC-2.3 | `net` (exec in held installed worker uid 10001 and relay uid 10002, bridge `EnableIPv6`, labels, hardening) | covered |
| 5.2c, 5.3b mapped | `nonglobal` (sslip.io names, pre-check from inside the relay, 403 `forbidden_address`, zero bytes) | covered |
| 5.3b AAAA-only | `nonglobal`: `judge_nonglobal` requires worker 200, 0 bytes received, relay `failed/connect_failed` up 0 down 0, bridge IPv6 off, no global v6 address in the relay; the evidence text says "FAIL-CLOSED AT CONNECT ... NOT a policy refusal" | meets decision 6 condition 1 |
| 5.4 | `accepted` judge extension (spliced positive control) | covered |
| 5.6a | `enforcement` judge extension (ledger first request, lost roles, one execute attempt) | covered |
| 5.6b | `fwdkill` | covered |
| 5.6c | `exitslice` (`exit_code == 0` discriminator, RETRY when not exercised, die-event order) | covered |
| 5.6d / I11a | `cancelloss` (operator first, relay `die` before the controller's own termination, RETRY when vacuous) | covered |
| 5.7a/b/c, I12a/c | `crash`, `crashrl` | covered with reading R1 below |
| 5.7a second claim | `crash`/`crashrl` `claim2` | meets decision 6 condition 3 (see item 2) |
| 5.8 / I12b | `crash` seeded twin, untouched and never adopted; literal `ownership_mismatch` is emitted as BLOCKED | needs decision O2 |
| H1 | `run`, `suites` h1-h7 | covered |
| H2, H3, H4, H7 | `h2`, `h3`, `h4`, `h7i` | covered |
| H5 | `h5r` (installed, "reports X delivers Y"); other two sub-cases `wf008c-h5-binding.test.py` | accepted deterministic evidence, gap recorded; `h5r` judge is weak (defect D4) |
| H6 | `h6` a, b | covered; (a) can pass on the undelivered path (defect D6, low) |
| H8 | CI only | accepted per §2.3 step 6 ("H1-H7") and §5.4; the operator's six answers did not mention it (O4) |
| K1, K2, K4+, K5w, K8a, K8b | existing phases plus judge extensions | covered |
| K3 | `k3` | substitute only, needs decision O1 |
| K4-, K5d, K5 consumed, K6a/b/c, K8c | `k4n`, `k5d`, `h3`, `k3` (B, C), `k6`, `k8x` | covered |
| K7 | `k3` live search plus `k7` | covered |
| N1 | `n1s`, `n1c` | covered |
| N3, N4 | `k5d`/`h3`/`k3`; `fwdkill`..`crashrl` | covered |
| N5 | `k7` (synthetic), `evidence` mapping line; real key is G2 | covered |
| N6 | `net` twin | meets decision 6 condition 2 (item 2) |
| Step 8, E1-E8 | `destroy` host line, `evidence` | covered |

## The eight questions

### 1. H5 binding tests (decision 1): yes, real path, meaningful controls

`wf008c-h5-binding.test.py` runs the real `supervisor._history_verdict` with the shipped `verify.py`, `HV.parse_output`,
`HV.verdict_record` and `HV.delegated_outcome`; only `run_attempt` is a container double, and the verifier's printed stdout is
rewritten after it ran. Sub-case 1: re-bound plan hash, run, revision, spec path, bundle (prepare) and attempt, base, plan hash
(verify), digest recomputed so only the binding is wrong; each ends gate `incomplete`, verifier task succeeded, run not
accepted. Sub-case 2: run 1's output captured verbatim and replayed in run 2, for prepare and for verify. Negative and positive
controls: run 1 accepted, no-op re-sign accepted, the stale verdict re-bound to the fresh binding accepted (so the binding alone
refuses the replay), and three in-process mutations (`parse_output` weakened: still refused by `delegated_outcome`;
`delegated_outcome` weakened: still refused by `parse_output`; both weakened: replay ACCEPTED), with the real functions
restored. I confirmed the output lines. One soft spot: "another attempt / another base (prepare)" are only cross-referenced by
a string search of `forgesched-nativecontainer.test.py`, not re-run here (that suite is in CI at `ci.yml:2069`). Acceptable.
The installed-node gap is recorded in the evidence (`h5r` INFO line, `g1-phases-a.sh` ~line 556) but not yet in the
TRACEABILITY matrix rows (D7).

### 2. Decision 6 conditions: all three met

- **AAAA-only**: see the table. The evidence line states a connection failure, not a policy refusal, and the precondition checks
  (bridge `EnableIPv6=false`, no global v6 address in the relay) make "no byte reached the destination" structural. A name whose
  pre-check does not return exactly the planned answer is not contacted and is reported as BLOCKED by environment, never faked.
- **N6**: not `env -i` in the worker. `n6spec` builds a fresh container from the held worker's own inspect: same image, user,
  HostConfig profile, the pod's network namespace, the product's bootstrap prefix without `--egress-proxy`, container Env with no
  proxy variable, stdin-delivered payload (`wf008c-g1-net.py:474-488`). `judge_net` checks the Cmd prefix equals the product's,
  no HostConfig difference, no proxy variable in Env or in the bootstrapped process, only `lo`, direct TCP/UDP/DNS fail, and the
  positive control (an explicit CONNECT to the pod's proxy answers 200). The twin is created by the driver through the engine
  API, not by the product, which is the stated reading; I consider it equivalent clean-bootstrap semantics.
- **Second claim**: `claim2` opens the live store exactly as the service does (`forgerun.Store.open`) and calls
  `Store.claim`, the call the scheduler dispatches with, as the service identity. `Store.claim` (`forgerun/store.py:845-880`)
  refuses a task in `claimed`/`running` ("under a live lease") inside the write transaction, so the refusal records nothing.
  The judge fails on any grant, requires the production code `invalid_transition` plus "lease", hashes every table before and
  after (byte-identical), and compares the run's containers before and after (no second grant, no side effect). Sound.

### 3a. K3 "ungranted concurrent worker": the substitute does not literally meet §2.3, and the implementers' claim is too broad

Verified in code: `credentials.parse_grants` and `backends.base.check_launch` (`base.py:178-180`) refuse a grant the launch does
not declare; the synthetic adapter declares a name only through `digest_probe` (`acceptance.py:364-368`); every
controlled-egress attempt on an A1 node needs a record (`supervisor.py:758-759`, `_a1_grants`), and the record CLI requires a
grant. So under ONE adapter entry (granted run A needs `digest_probe`) no synthetic harness worker can run ungranted beside it.

But the claim "no harness worker can run ungranted on the shipped node" is not true in general. `wiring.parse_adapters` allows one
entry per KIND and there are two kinds (`wiring.py:62`, `KINDS = (claude-code, synthetic)`). An adapters file holding both a
`claude-code` entry (credential slot `WF008C_SYNTHETIC`, the entry `n1c` already builds) and a `synthetic-acceptance` entry with
no `digest_probe` and `hold_s` lets a granted harness worker (claude-code, grant `ANTHROPIC_API_KEY=WF008C_SYNTHETIC`, provider
denied) run beside a genuinely ungranted harness worker (synthetic, `network: none`, no record, held). That is driver-only, no
product change, no hook, no paid call. It is untried here and has a real risk (the CLI's lifetime under denial bounds the
overlap, so B must be started first and held long), so I do not require it. The driver's substitute is: B and C refused before
any harness worker, with their gate workers and history verifiers (ungranted `wrk` containers) live and sampled absent while
A's worker holds the value.

Reading §2.3 line 239: "gate attempts" and "the history verifier" are listed separately from "an ungranted concurrent worker",
so the substitute supplies two named items twice and the third not literally. `integration.md` §7.43 (the QE D1 that stopped
closure) names exactly "an ungranted concurrent worker on the real node". **This needs an operator decision (O1)**: accept the
substitute as the K3 reading and record the gap, or require the dual-adapter run. The phase also prints the limitation as
`OBSERVED` (`wf008c-g1-node.py:517`), not `BLOCKED`, so it is invisible in the `G1 SUMMARY` BLOCKED count (defect D3).

### 3b. Literal I12b `ownership_mismatch`: confirmed not producible driver-only, and it is mandatory

Verified: a `held` obligation records its object id and is settled by id (`quiesce.py:_settle_object` → `_remove_recorded`;
`inspector._confirm_one` held branch, lines 140-151); nonce adoption, the only place two containers on one nonce become
`ownership_mismatch` (`quiesce.adopt`, `quiesce.py:408-428`, reached at 632-635), is for a row with no recorded object id, i.e.
a create whose answer was lost, which needs a daemon-socket interposer (the fixture X9 does this with a swallowing proxy). The
driver therefore seeds the look-alike, proves it is never started, removed, relabelled or adopted, and emits `BLOCKED` for the
literal word (`wf008c-g1-net.py` judge_crash `twin`). That is honest. It is mandatory: §2.3 step 5.8 and I12b, and no round-13
operator decision covers it; TRACEABILITY-QE correction 3 already held that `decisions.md` "Installed-node integration closure"
is a requirement to add sections, not a substitution. X9 (real daemon, the node's daemon, pinned images) does run in the
`suites` phase on the guest and CI. **Operator decision O2**: accept X9 in `suites` plus the installed untouched/never-adopted
evidence as I12b closure. Note this makes `suites` required (see question 5).

### 4. The `crash` pause (SIGSTOP of MainPID before SIGKILL of the controller)

Verified in `supervisor.py:1163-1216`: when the controller dies the service's attempt thread calls `_handoff` (lease renewed to
1 s) and `maintain()` reconciles at the next tick, so an unpaused live service tears the plane down within seconds and nothing
"held" could be observed. The pause (exact pid and start time, no `WatchdogSec` on the unit, resume on every exit path plus a
420 s background CONT) holds off only the service's own reaction; the controller is a separate process and is killed by exact
pid and start time (`find_controllers` matches the unit cgroup and the request file's attempt id). It then tests 5.7a (plane
running, one nonce each, obligations `held`, second claim refused) and 5.7b (grown catalogue, relay `Config.Cmd` unchanged, 200/403
from the orphaned worker) as written, and after the resume the live service's own hand-off and recovery run (service-alive
path), then reconcile, then restart. It changes one thing: for `crash` the restart half of 5.7c ("restart, recovery precedes
dispatch") runs after the live service has already recovered the attempt, so the `restart` judge's "no dispatch before the
recovery entry" is nearly vacuous there. The non-vacuous evidence for recovery-before-dispatch is the `restart` and `k6` phases
(restart with a live attempt). Reading R1, to be recorded in TRACEABILITY (operator may simply note it): the pause is a driver
technique, not a scenario change; 5.7c's recovery-before-dispatch is evidenced by `restart`/`k6`, not by `crash`. Also note the
claim refusal does not depend on the pause: `Store.claim` refuses `claimed`/`running` regardless of lease expiry.

### 5. Dropping `supplementary` (decision 3): yes, nothing mandatory loses coverage, conditional on `suites` staying

What `supplementary` alone provides (RUNBOOK §4.3 "supp." row, `g1-guest.sh:877-885`): seven Docker-free suites on the guest
kernel (`forgesched-nativecontainer` H2/H5/H6/H8/RG, `forgesched-historyverify`, `forgeworker-i15`, `forgerun-a1`,
`forgeworker-a1`, `forgeworker-run` X5/X5b/I12b on the fake daemon, `forgenode-egress`), all labelled "Not installed-node
evidence" and never used to close a gap in the matrix. Against the new phases: H2/H3/H4/H6 are now installed-service phases;
H5 is now `h5r` plus `wf008c-h5-binding`; K2/K5/K6/I15/A1 are now `a1`/`k5d`/`k6`/`k3`; I12/I12a/I12b/X5 are now `crash`,
`crashrl`, `fwdkill`, `exitslice`, `cancelloss` plus `suites` X5-X9 on the real daemon; the `evidence` phase expects only the
`suites` logs (`x-egress,g-crash,h1-h7`); no phase has `need supplementary` (grep). All seven suites run in integration CI
(`ci.yml:1437, 1617, 1645, 1660, 1742, 2062-2070`), so CI 18 on the exact candidate covers them. H8, the only item whose G1
copy lived there, is outside §2.3 step 6 ("H1-H7") and §5.4 (O4). Conditions: (a) `suites` is kept (it holds X1-X9 on the node's
daemon, the I12b real-daemon section and the E5 per-section counts); (b) `supplementary` is removed from `POST_PHASES`
(`g1-host.sh:56`) before CI 18, because the candidate sha must contain the change; (c) RUNBOOK §4.3 and §2 are updated.
I confirm: **supplementary may be dropped; no mandatory requirement loses coverage.**

### 6. Timing: it does not fit, with or without `supplementary`

Clock: `WALL_S` 21600, `RESERVE_S` 1200, so a phase may start only before minute 340 (`g1-host.sh:44-45, clock()`).
Estimates: create+push+pre phases about 18-20 min; operator step 5-10 min; existing post phases (RUNBOOK §2) register 3,
harness about 10 (not in the RUNBOOK table), loopback 2, suites 40, supplementary 15, a1 2, run 15, restart/cancel/enforcement/
tamper 40, wiring 15, k7 10, final/revoke/summary 20 = 157 min without and 172 with supplementary; new phases 138 (A) + 66 (B) =
204 min; collect + destroy 5-10 min.

| Case | Start of post | Post phases | Last phase starts about | Result |
|---|---|---|---|---|
| with `suites` and `supplementary` | 28 | 376 | min 384 | over 340: `final`/`revoke` refused, `post` aborts |
| without `supplementary` | 28 | 361 | min 369 | still over 340 by about 30 min (about 49 min for the end of the window) |
| without `supplementary` and `suites` | 28 | 321 | min 329 for the last phase start, end about 349 | at the edge; it runs but with no margin, and loses X1-X9/E5/I12b real-daemon |

The `final`, `revoke` and `summary` phases and the K8b revoke are the last and would be the ones refused. The new `k8x` waits
up to the 900 s record TTL, `k6` and `k3` hold 420 s; the estimates given by the implementers already include those, but the
true figure has not been measured. The host's 70-minute `OPERATOR_LATEST_S` (`g1-host.sh:46`) was sized for 3 hours and is now
too lax for the post load (D2). The operator authorized exactly one window of up to 6 hours, so the plan as written cannot
complete: **O3**, the operator must choose: a longer written bound (about 7.5 h would hold the full list with `suites`,
without `supplementary`), or a second window (not authorized), or accept a split list. QE recommends the longer bound; a
reorder (correction 5) only protects the closure phases, it does not make a mandatory scenario fit.

### 7. Side effects, foreign processes, external data

- Signals and kills: containers by exact id found from `wf.kind` + `wf.attempt` labels; processes by exact pid and start time
  (`send_signal`, `dead`); `find_controllers` only inside the unit cgroup with a request naming the attempt. No name or pattern
  kills. The paused service is resumed by `crash_cleanup`, the normal path and a 420 s background CONT with an
  `--unless-file` guard. Twin and seeded look-alike removed by exact id on every exit; `nothing_left` also checks the `wf.g1`
  label.
- Node state: adapters restored by `restore_adapters`/`set_adapters 0 yes allowed` on the normal path (on a failed phase the
  guest is stopped and destroyed anyway); catalogue bytes restored with a sha256 check (`cat_restore` in an EXIT trap for `net`
  paths, `nonglobal`, `crash`). Gap, low: `k5d` writes the changed catalogue (`g1-phases-a.sh:257`) and restores it
  (`:260`) with no EXIT-trap restore between them, so a `die` in between (e.g. `pa_authorize`) leaves it changed. The phase is
  fatal to the window in that case anyway; note only.
- External: the only names sent to external DNS are `ng.<address>.sslip.io` with the fixed slirp/Lima/guest-gateway/metadata
  addresses and two public IPv6/IPv4 literals; nothing from the credential, run, host or user. The AAAA-only and mapped names
  never produce an upstream connection (bridge has no IPv6; relay refuses mapped). `n1c` runs the pinned CLI with the synthetic
  value, the profile does not list the provider, every CONNECT is refused before TLS; followed by a K7 search. No paid call.
- Window control: **in `acceptance` mode `pre` starts no watchdog** (`g1-host.sh:165`), so a 6-hour unattended window has
  nothing that wraps up, collects and destroys at the end. The previous 3-hour acceptance windows had the same property; decision 2
  says the guarantees are "unchanged", which is satisfied literally, but a 6-hour unattended run without it breaks the
  "no guest outlives its window" intent (D2).

### 8. Judges that could pass without proving their claim

- `h5r` (D4, below): the only hard assertions are `head != base` and "not accepted"; a run that ends unaccepted because execute
  or review failed for any other reason would pass.
- `h6` variant (a): can end OBSERVED with no trusted verify verdict at all (`wf008c-node-run.py:848`), i.e. the run was not
  accepted because nothing was delivered. It does show the forged file decided nothing and `pa_not_delivered` asserts the path
  is in no delivered revision, so the claim "never decides" holds; "the pinned verifier's secret-scan fails" is proved only by
  (b). Low (D6).
- `k5d` `policy` tokens `not_authorized,authoriz` match any authorization word; the class `authorization_refused`, `launched
  False`, no worker, no exposure are still asserted. Acceptable.
- Everything else I read (`k3_judge`, `probe-mismatch`, `k5d`, `h2`, `h3`, `restart-seq1`, `k8x`, `judge_loss`,
  `judge_cancelloss`, `judge_crash`, `judge_net`, `judge_nonglobal`, `judge_n1`) carries real negative or discriminating
  checks (RETRY when the scenario was not exercised, positive controls, byte-identical store digest, event-order assertions) and
  has unit negative controls in the CI-wired tests.

## Defects

1. **D1 (blocking, window): the full post list does not fit the 6-hour bound** (`g1-host.sh:44-56`; table in question 6).
   Required: operator decision O3 first; then either raise `WALL_S` and the matching `OPERATOR_LATEST_S`/RUNBOOK §2 figures
   in one commit, or cut phases only with a decision. Remove `supplementary` from `POST_PHASES` either way.
2. **D2 (medium): `g1-host.sh:46,165`.** `OPERATOR_LATEST_S=4200` is not recomputed for the new load, and `pre` starts the
   watchdog only for non-`acceptance` windows. Required: start the watchdog for the acceptance window as well (the same
   `nohup "$0" watchdog` line, no change to its wrapup/collect/destroy logic), and recompute `OPERATOR_LATEST_S` from the
   chosen bound and the measured post load.
3. **D3 (low): `scripts/tests/wf008c-g1-node.py:517`.** The K3 limitation is emitted as `OBSERVED`, so it never appears in the
   `BLOCKED` count of `G1 SUMMARY` (`g1-guest.sh:1490`) and can be missed at closure. Required: emit the "no ungranted harness
   worker beside a granted one" line as `BLOCKED` (the judge exit status is unaffected, as for I12b), unless O1 chooses the
   dual-adapter run.
4. **D4 (medium): `scripts/tests/wf008c-node-run.py:888-904` (`h5r`).** Passes on any non-accepting outcome. Required: assert
   the scenario was exercised (execute succeeded and delivered the head, a review attempt succeeded and its verdict named the
   base) and that the non-acceptance comes from the gate/verify step (print and require the verify attempt's `why`/gate verdict
   or the run's `incomplete`), keeping the existing "different non-accepting state is OBSERVED" rule only after those hold; add
   a negative-control fixture in `wf008c-g1-probes.test.py` (a run that never reached review must FAIL).
5. **D5 (low): phase order.** The closure phases `k7`, `evidence`, `final`, `revoke`, `summary` are last; if the clock stops the
   list they do not run. Required: keep them last but only after D1 is decided; or run `k7` and `final` earlier and keep
   `revoke`/`summary` last. Not a substitute for fitting the bound.
6. **D6 (low): `wf008c-node-run.py:844-852`, `h6` (a).** Acceptable as OBSERVED, but state in the evidence line that the
   trusted verify verdict claim for H6 rests on (b) and the deterministic `forgesched-historyverify` H6.
7. **D7 (documentation): TRACEABILITY.md rows are stale.** B1/B2, P1, P10, P19, A2, A3 and the row texts still describe the
   pre-implementation plan (the "Operator decisions" appendix is correct). RUNBOOK §2 still totals 3 h 15 min, §4.3 still lists
   `supplementary`. Required: reconcile the matrix with what is implemented (K3 substitute, I12b BLOCKED/O2, H5 gap, B2 closed
   by `exitslice`) and fix the RUNBOOK totals; commit before CI 18.

## Items needing an operator decision

- **O1 K3**: accept the substitute (ungranted concurrent gate workers and history verifiers plus refused ungranted runs) as
  §2.3's "ungranted concurrent worker", or require the dual-adapter (claude-code granted beside a synthetic ungranted held
  worker) run, which is driver-only but untried.
- **O2 I12b**: accept X9 (real daemon, in `suites`) plus the installed untouched/never-adopted evidence in place of the literal
  `ownership_mismatch` through the installed service. If not accepted, 5.8 stays unproven and closure stops.
- **O3 Window length**: the 6 h bound is insufficient for the full list (about 7.5 h with `suites`, no `supplementary`).
- **O4 H8** (CI only, per §2.3 step 6 and §5.4): the six answers did not state it; confirm in one line.
- **R1 (inform)**: record the crash-phase pause reading (question 4).

## Supplementary answer

Yes: it may be dropped. No mandatory requirement loses coverage (question 5), provided `suites` stays and the change is in the
candidate sha before CI 18. Without `suites`, X9 (O2) and E5 would lose their only window source.

## Timing answer

No. Estimated end of the post list: about minute 390-400 without `supplementary` (about 415 with) against a hard start limit
of minute 340 and an end bound of 360. Only a longer written bound (about 7.5 h) or removal of `suites` as well (zero margin,
loses X1-X9 on the node) would fit; the first needs operator authorization.
