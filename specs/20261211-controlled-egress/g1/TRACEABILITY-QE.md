# QE validation of g1/TRACEABILITY.md (WF-008C window G1, round 13)

Validated 2026-12-20, read-only, against `spec.md`, `integration.md` (§2.1, §2.3, §3, §4, §5, §7.13/7.15/7.25/7.36/7.43),
`decisions.md`, `g1/RUNBOOK.md`, the round-13 driver files, the shipped code at `cd2c43b` (product files identical to
`87ae3d3`: `git diff --name-only 87ae3d3 cd2c43b` lists only `specs/` files) and the official evidence
`evidence-wfg1-197e4ecb.txt` (289 lines; recounted PASS 190 / OBSERVED 61 / INFO 38, FAIL 0; every E197 line citation
I spot-checked, 50-52, 103-106, 111-125, 128-134, 137-154, 159-171, 177-183, 189-195, 256-257, 260-271, is right).
Nothing was executed on a guest. "§5 (5.1-5.8)" is read as the sub-steps of §2.3 step 5.

## Verdict: VALID WITH CORRECTIONS

The matrix is thorough, honest about what is fixture-only, and its row-by-row evidence and code citations hold up
(one drifted: `acceptance.py` review revision is line 356, not 349-352). But two of its three BLOCKED/accepted
dispositions are wrong in the stricter direction, one "accepted alternative" is not permitted by its citation, and it
omits two mandatory items and one precondition. Corrections follow.

## Corrections

1. **B2 (5.6c, exit-slice loss) is NOT infeasible driver-only.** The matrix says the slice is "not externally
   observable" and a timed kill "cannot show which branch detected the loss". It can:
   - `forgeworker/run.py:969-1004`: in-loop detection returns `(None, True)`, so `out["exit"]` is `None`
     (`run.py:809`); detection only after `backend.wait` returns (the exit slice) leaves `exit_info` set.
   - The installed service persists that distinction: `supervisor.py:1015` (`a.exit = res.exit.exit_code`) and
     `supervisor.py:1142` (`"exit_code"` in the attempt record). The official `enforcement` diagnostics (D197) show the
     mid-run kill attempt with `exit_code: null`, `class egress_enforcement_lost`, `lost ["relay"]`. An exit-slice loss
     would show `exit_code: 0` with the same class.
   - Timing is deterministic, not probabilistic: the installed controller uses the default `Env` (`slice_s = 5.0`,
     `run.py:233`; `forge-worker.py:437`). The loop-top health check runs once before the first wait. With
     `hold_s` of about 2-3 s (adapters `hold_s` is 0..3600, `wiring.py:112`) the worker exits inside the first wait.
     Kill the relay about 1 s after the worker starts: no further loop iteration exists, so only the post-wait check
     (`run.py:1004`) can find it. `docker events` ordering (relay `die` before worker `die`) corroborates it.
   - Action: remove B2; add phase **P11b `exitslice`** (below). Assert `exit_code == 0` (non-null), class
     `egress_enforcement_lost`, ledger `[egress-health, egress_enforcement_lost]`, lost roles `[relay]`, never ok,
     one execute attempt, nothing left. Keep the mid-run `enforcement` row as the contrast. The `exit_code` field is
     present (null) in E197-era records, so the discriminator exists at 733a556 too.

2. **B1 (H5) is only partly blocked.** The matrix says "the synthetic adapter emits no head claim". It does emit one:
   the review's `REVIEW:` block names a revision, taken by `acceptance.py:356` as the FIRST match of
   `Review revision <40-64 hex>` in `ctx.objective`. The objective is `request.objective` (free string up to 16384,
   `request.py:222`) plus the supervisor's own appended sentence (`supervisor.py:671-676`). A driver-written request
   objective that contains `Review revision <the base sha>` (a real, resolvable revision, so `native-gate.py:511` does
   not abort) makes the shipped adapter report revision X while the runner delivered Y. No product change, no hook,
   no republication, no store write. Action: add **P22 `h5r`**; assert the done gate does not accept (`incomplete`)
   and nothing is accepted; if the outcome is a different non-accepting state, record it as OBSERVED and judge it, do
   not force the word. **The other two H5 sub-cases stay BLOCKED**: "verdict bound to another attempt, base or plan"
   and "stale verdict replayed". The verdict is read only from the stdout of the verifier container the runner
   launched (§4.2 "Authority"); forging it needs a modified verifier image, a hook, or a store write. I found no
   spec clause or operator decision that permits deterministic evidence for them: §4.3's heading says "deterministic in
   the integration CI; repeated in G1", `qe-report.md` records H2-H6/H8 as "not repeated against the installed
   service individually" with §7.25 "accepting that form", but §7.25 is a record of the window result, not an operator
   decision on H5. Under the operator's rule they are BLOCKED pending a decision.

3. **A2 does not permit what the matrix says it permits.** `decisions.md` "Installed-node integration closure",
   Coverage: "Real-daemon sections for I11a and I12a-c" is a requirement to ADD those sections (§5.4 lists them as
   integration-CI items) and it also requires "an installed-artifact acceptance job ... enforcement loss, cancel and
   recovery". `integration.md` I12 and I12c say the real-daemon recovery runs "in the integration CI **and** in guest
   window G1 (§2.3, step 5.7). Mandatory." §7.13 says X5-X9 "cover the library and reconcile half" and that the
   installed-service half "still needs G-A". That is a statement of a gap, authored by the implementing agent, not a
   substitution permission. Consequence: FIX X5-X9 are corroboration, never a replacement. Also, A2's only real use
   (5.6d "controller held after its wait loop", X7) is not required by any text: §2.3 step 5.6 only asks that "the
   operator-cancel-then-loss race keeps the operator request and records the loss". P12 delivers that on the
   installed node (the ledger is durably operator-first once `client cancel` returns; the Canceller's first
   `_observe` runs before TERM, `cancel.py:316`). Drop A2 as an "accepted alternative"; keep X7 as supplementary.
   P12 needs one discriminating assertion: the relay `die` event precedes the controller's own termination of the
   plane (docker events order), otherwise the known "cancel also stops the relay" finding could make the loss
   record vacuous.

4. **A3 is not an accepted alternative.** Its only citation is RUNBOOK §0, a runbook written by the implementing
   agent that explicitly leaves the choice to the operator. Nothing the operator approved permits CI17 in place of the
   window suites, and `integration.md` §5.5 says CI evidence is "not reusable for ... protected deployment". §2.3 also
   asks for "per-scenario results with suite counts" from G1. Reclassify A3 as an operator decision. My
   recommendation: keep `suites` (it is the only window source for X1-X4 on the pinned images, and rows 5.4-5.6 cite
   it); `supplementary` is never used to close a gap (the matrix says so) and costs 15 min, so it is the one to drop.

5. **A1 (H8 not in G1) is valid but mis-cited.** §2.3 step 6 says "I13 scenarios §4.3 H1-H7 on the installed node"
   and §5.4 (line 770) puts "H1-H8 on the container backend" in the integration CI: that permits it. The quoted
   §4.3 heading is "(deterministic in the integration CI; **repeated in G1**)", which cuts the other way and the
   matrix omits the second half. Cite step 6 and §5.4, quote the heading in full, and have the operator confirm the
   reading in one line.

6. **Missing precondition: CI on the exact candidate (F2 is understated).** §2.2 item 2 and RUNBOOK §1.1 require the
   integration CI "green on that exact sha". Precedent: the official G1 ran on `733a556` = CI-tested `28147b6` plus
   records only (§7.25). The new candidate carries driver and test changes (`g1-guest.sh`, `g1-host.sh`,
   `scripts/tests/wf008c-*`), and `g1-guest.sh` is what CI job `forgenode-installed-acceptance` runs. That is not
   "records only", the run-18 budget is reserved for the final PR (§7.43 stop), so this needs an explicit operator
   waiver or ruling before the window. Add to the operator-decision list.

7. **Two mandatory items have no row.**
   - **N5** (§3: non-printing search of every log, store row, journal, result, `egress.log`, attempt directory, image
     layer and journald "for the key"): map to K7 (`k7`, P16) with the synthetic value; the real key is G2 (`d7n5`).
   - **§2.3 step 8** (leave or destroy the guest: `limactl stop`, `delete --force`, remove that `LIMA_HOME`): add a
     row, evidence = the `destroy` host-invariant line (already planned as E7/P21).
   Also worth one assertion in P9 (not mandatory in §2.3): AC-1.4 and I2, the same `wf.egress.binding` label on the
   sandbox, relay and forwarder of the installed attempt; and AC-2.3's relay hardening from `docker inspect`
   (uid 10002, cap-drop, read-only root, no published ports).

8. **5.7a "a second claim is refused" is only indirectly tested.** X8 refuses a real store `claim(task_id, holder)`
   (`forgeworker-docker.test.py:2428`). P13's `client reconcile` "refused or skipped, journals no create" shows
   absence of a create, not a refused claim, and "skipped" is not "refused". Either run the same guarded claim as the
   service identity on the held, live-lease task (a refusal is the expected path; a success is a FAIL and the run is
   then discarded), or label the row as an indirect surrogate and put it to the operator. The matrix's reluctance
   to ship a write-capable store tool is reasonable, which makes this an operator decision, not a silent pass.

9. **K3 "same digest probe".** P1's sampler re-implements the test. Acceptable only with a unit test that the
   sampler's comparison is byte-equivalent to `forgeworker.digest_probe` (hash of the entry value, compare with the
   root-owned expected digest) and a recorded statement that no in-worker probe can run in a relay or forwarder. The
   P1 redesign itself (ungranted concurrent worker = a `network_policy: none` run without a record) is right: I
   confirmed the round-13 `k3` submits run B with `EGRESS_ENV` (`g1-guest.sh:963`), which needs an A1 record
   (`run.py:466`, `supervisor.py:758`), `authorize-attempt` requires a grant (`cli.py:89`), and the credential-free
   `NONE_ENV` run precedent exists (`g1-guest.sh:1233`). Node concurrency defaults to 2 (`config.py:54`), enough for A
   and B; C is refused pre-launch.

10. **N6 reading.** "A test bootstrap without the proxy variables" is implemented as `docker exec env -i` in the held
    installed worker. It exercises the same network namespace and the same property (AC-2.4), but it is not a
    worker started without the variables (that would need a product hook). No clause permits or forbids the
    substitution; record it as a stated reading for the operator.

11. **Timing in F1 is correct but incomplete.** Even without `suites`/`supplementary`, base 2 h 20 plus 90-120 min
    exceeds `WALL_S=10800` and §2.3's "at most 3 hours". Options: a written longer bound, or two windows (a second
    fresh guest repeats steps 1-4 and 5.1). Operator decision.

12. **Housekeeping.** RUNBOOK §4.3 maps `7 N3` to `restart` and `7 N6` to `cancel`: wrong, as the matrix says. P4's
    canary search must exclude the places the canary is placed on purpose (adapters.json and the git object store).

## Answers to the six questions

1. **Completeness.** Present: S1-S4, 5.1-5.8, H1-H8, K1-K8 (all sub-rows), N1-N4, N6, evidence E1-E8. Missing: N5,
   step 8 (correction 7). Rows wrongly "covered": none; but 5.4, K4+, K8b, H1 are "covered on 733a556" and are stale
   (question 5). Rows wrongly BLOCKED: B2 entirely, B1 partly (corrections 1-2).
2. **B1/B2.** B2 refuted with file:line above. B1 narrowed to two sub-cases; for those no existing clause or
   decision permits deterministic or fixture evidence (§4.3 heading and `qe-report.md` reservation quoted above are
   descriptions, not operator permission).
3. **A1/A2/A3.** A1 valid (re-cite). A2 invalid as a permission (correction 3). A3 invalid as a permission
   (correction 4).
4. **P10 and P19.** P10: breaks no rule, but it is an unpinned third-party DNS dependency (§2.3 lists "Downloads,
   each pinned"), the guest's DNS is untouched, no connection is made to the resolved address (the relay refuses
   before `200`, `egress_relay.py:439-443`). Needs operator OK; if the pre-check does not return the expected
   address the row is BLOCKED by environment, never faked. A no-external-DNS partial alternative exists for
   private ranges only (attach a driver container to the run bridge with `--network-alias <fqdn>`), but it cannot
   give loopback, 10.0.2.2 or mapped answers and risks `cleanup_incomplete` if not detached, so it does not replace
   P10. P19: breaks no rule I could find. The value is the authorized synthetic one (2026-12-13 decision), the grant
   `ANTHROPIC_API_KEY=WF008C_SYNTHETIC` is legal (`wiring.py:125-129,228`), every CONNECT to the provider is a 403
   before TLS so nothing can be billed. §2.3 step 6's "No model call: the execute step is the fake harness" is scoped
   to H1-H7, and §3 says N1 runs "in G1 ... where possible", which this is. Needs an operator acknowledgement
   because it launches the real pinned CLI inside G1. If declined, literal N1 is BLOCKED and P18 is a stand-in that
   needs explicit permission: do not report N1 as covered.
5. **Freshness.** Correct. `git diff --name-only 733a556 cd2c43b -- wellforge-plugin adapters` lists
   `forgesched/supervisor.py`, `forgesched/delivery.py`, `forgenode/wiring.py`, the Claude adapter, its declaration
   and prompts (plus two tests). The first three are on the installed scheduler path (review preparation note,
   `supervisor.py:671-676`; delivery). The guest of `wfg1-197e4ecb` is destroyed, so S1-S4 repeat anyway. No
   decision permits reuse: `decisions.md` "Installed-node diagnostic closure" says "Then: integration CI, **full G1 on
   the final runtime and candidate**, G2/D7 ..."; §7.36's combined-evidence acceptance is limited to review-ancestry
   depth and says nothing else is relaxed.
6. **AAAA-only.** AC-3.4's definition of forbidden does not include a global AAAA, so the product meets AC-3.4. It
   does not meet the literal §2.3 5.3 "AAAA-only ... answers are refused": the relay answers `200`, reads the
   ClientHello, fails to connect (bridge has no IPv6, guest has no global v6 route) and closes, logging
   `failed` / `connect_failed`, 0 bytes (`egress_relay.py:439-452`). No bytes reach the destination, so it fails
   closed, but it is not a policy refusal and the client sees an established tunnel then EOF. Not a defect and not
   blocked, but an operator reading is needed: accept "never allowed, no bytes, closed at connect" as "refused", or
   treat it as BLOCKED (a policy-level refusal needs a product change). The driver must also pre-check that the
   guest still has no global IPv6 route, because a routable AAAA would otherwise make a real connection.

## Final lists

**(a) BLOCKED pending an operator decision (mandatory, no permitting clause found, not driver-feasible)**
- H5 on the installed node, sub-cases "verdict bound to another attempt/base/plan" and "stale verdict replayed".
  (The "worker reports X, delivers Y" sub-case is driver-feasible via P22.)
- Conditional: if the operator declines P10, rows 5.2c (non-global answers on the installed relay) and the mapped
  half of 5.3b are BLOCKED by decision. If the operator declines P19, literal N1 is BLOCKED. If the operator
  requires a policy-level refusal for global AAAA-only, 5.3b's AAAA-only half is BLOCKED (product change).

**(b) Operator decisions needed, not blocking**
1. Window clock: written bound above 3 h, or two windows (correction 11).
2. `suites`/`supplementary`: keep `suites`; drop `supplementary` only if desired (correction 4).
3. Candidate CI precondition for a sha that is not records-only (correction 6).
4. P10 external wildcard DNS; P19 real pinned CLI with the synthetic value in G1 (question 4).
5. AAAA-only reading (question 6).
6. Confirm A1 (H8 stays CI-only) (correction 5).
7. 5.7a second-claim: guarded store claim vs indirect surrogate (correction 8).
8. N6 reading (correction 10).
9. Optional, not recommended as H5 evidence: an administrator-written store-level verdict replay for the two blocked
   H5 sub-cases. It tests the done gate's recomputation, not the worker-forgery threat; it must be reported as such
   if ever accepted.

**(c) Confirmed driver phases to implement** (matrix numbering; changes marked)
- P1 `k3` revise (ungranted = `none` run; sampler equivalence test; P16 `k7live` inside it); P2 `k4n` (exists) plus
  the two §3.2 probe-line checks; P3 `k5d`; P4 `h3`; P5 `h2`; P6 `h4`; P7 `h6` (a, b); P8 `h7i`.
- P9 `net` (add the label and relay-hardening assertions of correction 7).
- P10 `nonglobal` only if the operator approves.
- P11 `fwdkill`; **P11b `exitslice` (new, replaces B2)**; P12 `cancelloss` (with the event-order assertion);
  P13 `crash` (with I12b seeding; correction 8); P14 `crashrl`.
- P15 `k6` (a seq-1-only restart; b same-lifetime deliveries plus inotify with positive control); P17 `k8x`;
  P18 `n1s`; P19 `n1c` only if approved.
- **P22 `h5r` (new): worker-reported review revision mismatch via the request objective.**
- P20 judge extensions (with failing negative controls in `wf008c-g1-probes.test.py`) and P21 evidence retention
  (E5-E8, plus a `step 8` / N5 mapping line).
- Not phases: N5 = K7 judge; H8 = CI; H5 two sub-cases = BLOCKED.

## Operator decisions, round 13 (2026-12-20)

Recorded verbatim in substance from the operator's answer to the six questions; they bind the matrix above and the QE validation.

1. **H5, the two blocked sub-cases** (verdict bound to another attempt, base or plan; stale verdict replayed): deterministic evidence is ACCEPTED, provided the tests exercise the real verifier validation path with meaningful negative controls. The installed-node coverage gap for these two sub-cases is recorded explicitly as a gap (not as installed-node evidence).
2. **Window length:** one G1 window of up to 6 hours is authorized; watchdog, cleanup and reconciliation guarantees unchanged.
3. **`supplementary`:** may be dropped from the window only if an independent QE confirms that no mandatory requirement loses coverage.
4. **CI budget extended to 19 runs:** run 18 is integration CI on the exact G1 candidate sha, before the window; run 19 is the final protected PR.
5. **Optional network checks approved:** P10 (public wildcard DNS such as sslip.io) and P19 (literal N1 with the pinned CLI). Synthetic credentials only; no sensitive data in names sent to external DNS; no paid provider call.
6. **Interpretations accepted, with conditions:**
   - AAAA-only: prove fail-closed behaviour and zero transferred bytes, and distinguish connection failure from policy refusal in the evidence (the row records "fail-closed at connect", not "policy refusal").
   - N6: prove equivalent clean-bootstrap semantics, not merely a cleared environment inside an existing worker.
   - 5.7a second claim: exercise the actual production guarded-store claim path and prove that no second grant or side effect occurs.

Standing: no product changes, test hooks, image republication, paid calls or further remediation rounds. The guest is provisioned only after CI 18 passes. Any mandatory requirement left unproven stops closure.

## Operator decisions after QE2 (2026-12-20)

See TRACEABILITY.md, "Operator decisions after QE2" and "Status after the round-13 implementation": O1 dual-adapter K3 required; O2 I12b by X9 plus installed never-adopted evidence, literal installed `ownership_mismatch` a recorded gap; O3 8-hour window with a watchdog for every window kind; O4 H8 CI-only; `supplementary` dropped.
