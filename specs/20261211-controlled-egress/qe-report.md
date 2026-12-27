---
feature: 20261211-controlled-egress
judged_revision: "39ccac7f8c85f9ebdabb9b12131ff4c953f8943b"
verdict: PASS WITH NOTES
base: "93e4945"
rigor: production
mode: full
---

## QE verdict: PASS WITH NOTES        (measured at 39ccac7; base main 93e4945)

Pass 4 of the official QE. Revision-only re-verification: since the pass at 888528e only documentation and records changed.
Two CI rows stay BLOCKED until the protected-PR CI run exists. No defect is open. No product code and no test was changed,
added or committed by this pass; only this file was modified.

### Freshness (checked, not taken from the caller)

- `git diff --stat 888528e 39ccac7`: 11 files, all under `specs/` plus one ADR note under `docs/`.
- `git diff --stat ce01c1c 39ccac7 -- ':!specs' ':!docs'`: empty. No code, test or CI change since the check-all on ce01c1c
  (364 ok, 0 failed, 4 skipped) and since CI run 52144391912 (X10 green in rootful, rootless, arm64).
- Fresh deterministic reruns at 39ccac7 (python, no Docker, no guest, no CI): forgenode-egressguard 321/0,
  forgeworker-egress 385/0, forgeworker-policy 247/0, wf008c-g1-net 334/0, wf008c-ac61 0 failures,
  wf008c-g1-reboot 0 failures. Working tree clean afterwards.

### Verdict table

| Check | Threshold | Actual | Result |
|---|---|---|---|
| AC coverage | 25/25 (24 + AC-5.4) | 25/25 against the amended spec.md; each AC maps to the evidence of the earlier passes (unchanged product) plus the TRACEABILITY section "Final synchronization" | ✓ |
| AC-5.4 and guard scope | guard guarantee scoped to installed Linux nodes; evidence for it | spec.md Guarantee: "On an installed Linux node ... Elsewhere no guard runs, and the Guarantee rests on the pod, the forwarder and the relay alone (AC-3.4)". plan.md §14 "Scope: installed Linux nodes only", decisions.md "Scope of the guard guarantee". Evidence: window wfg1-96e8106e net / guard / reboot phases, plus 321-case unit suite re-run now | ✓ |
| AC-5.3 | X10 with positive controls | TRACEABILITY row: run 52144391912 PASS, one direction (B to A) only; note kept | ✓ with notes |
| AC-6.1 | 15 PASS / 1 OBSERVED / 0 FAIL, PASS and OBSERVED distinct | TRACEABILITY, integration.md §7.65 and the judge test agree: 15 PASS, 1 OBSERVED (execute attempt check container outside the event window), 0 FAIL; the direct-path row is PASS by the product gate, said explicitly. Judge test re-run: 0 failures | ✓ with notes |
| Spec / plan / tasks / decisions / matrix agreement | no contradiction | amendment heading says approved (decisions.md); plan.md, TRACEABILITY.md, ledger.md say approved; tasks.md re-synced (synced 2026-12-27, T11 covers AC-5.4, T12 the AC-5.3 and AC-6.1 evidence, no task added or reopened); integration.md keeps its earlier "still pending" line and adds a dated follow-up instead of erasing it | ✓ |
| No criterion weakened | AC-1.x to AC-6.x unchanged | spec diff 888528e..39ccac7 only narrows wording to "on an installed Linux node" and adds the Elsewhere paragraph, which states the pre-existing reality; decisions.md lists every AC, AC-3.4, historical failures and the limitations as unchanged. See N5 | ✓ with notes |
| Unverifiable historical authorizations | stay marked unverifiable | ledger.md section 8 still lists them under "Unverifiable (no source records them; nothing is inferred)"; the approval decision does not claim to ratify them | ✓ |
| Full integration CI on the judged commit | green on HEAD | green on 429cf50 (51396241879) and targeted run 52144391912; no run on 39ccac7 | BLOCKED until the PR CI run |
| Security floor / SAST / commit-lint / linear history (CI-only) | run on the judged commit | no PR run exists; not substituted | BLOCKED until the PR CI run |
| Mutation (changed lines) | gate threshold at production | not run: bespoke harnesses, no supported runner; no mutation artefact exists and no killed mutants are claimed. Recorded known note: the AC-6.1 judge has a surviving "succeeded" mutant | ADVISORY, not run |
| Deterministic gate | all run checks pass | check-all on ce01c1c, identical code (see Freshness), plus the fresh reruns above | ✓ |
| Design states / exploratory UI | n/a | no UI | n/a |

### Defects

None open. Recorded, not defects: window A suites FAIL (superseded by window B on the same product); rehearsal first-judgement
FAIL lines (§7.64.7); the evaluation 76.4 FAIL (answered by the remediation round); other failed windows listed under History.

### Notes (none blocks)

- N1. X10 is one-directional (B to A only); recorded in security-report.md.
- N2. In X10, B's ECONNREFUSED on its own loopback is true in any namespace; "B sees none of A's socket paths" (socket_paths)
  has no positive control that A does see them, backed only by the structural volume check.
- N3. AC-6.1: the direct-path row is labelled PASS by the product gate (`egress_unverified`, not persisted); the execute
  attempt's same-image row is OBSERVED. The judge still has one surviving "succeeded" mutant. PASS and OBSERVED are not merged.
- N4. The judge docstring cites a non-existent "section 7.64.10" (the record is 7.65); cosmetic, left as is.
- N5. The text relaxation of "no privileged component" (A1) and the A3 installer exception list were approved by the operator
  on 2026-12-27 with two documented trade-offs: AF_VSOCK from dockerd/slirp4netns outside any container is out of scope, and
  the guard and its installer join the trusted set. The AC-integrity gap (debt 1, WF-016/WF-017) stands: the PR reviewer
  must read the spec.md diff.
- N6. The guarantee is scoped, by decision, to installed Linux nodes; the container backend elsewhere relies on pod,
  forwarder and relay alone.

### Technical debt (carried)

1 AC-integrity gap (RP-4). 2 Plugin-version coupling of the images. 3 Durable workspace provisioning provenance. 4 D7
revocation verified by console only. 5 Stale-runtime-dir hang avoided, not explained. 6 G1 closes by two windows. 7 Residual
DNS path to the stub. 8 Unrestricted Bash while the CLI holds the API key. 9 Tag-pinned actions and 30-day artifact retention.
10 Spend bound conditional. 11 Stale text in integration.md sections 1-4. 12 No mutation runner for the bespoke suites. 13 Runbook ordering faults.

### Blocked

Full integration CI and the PR-level CI-only checks on 39ccac7: need the protected-PR CI run (the reserved final run). Consumes
no fix round. A red PR run reopens this verdict.

### Environment faults

None.

### Recommendations

owasp-reviewer: no further pass; product unchanged since the 98a3075 review. Tests added by me: none.

---

## History

The report below is the previous pass (888528e), kept verbatim.

## QE verdict: PASS WITH NOTES        (measured at 888528e; base origin/main 93e4945)

Rigor `production`, risk critical, full mode (not advisory). Pass 3 of the official QE (the pass at 82eb908 preceded the
evaluation FAIL, see History). Two CI rows stay BLOCKED until the protected-PR CI run exists (see Blocked). No defect is
open. No product code and no test was changed or added by this pass; nothing was committed. Only this file was modified.

Evidence read from the files, not from the caller's summary: `spec.md` (diff 98a3075..888528e), `tasks.md`, `decisions.md`,
`integration.md` (§7.54-§7.56, §7.59-§7.60, §7.64.4, §7.64.9, §7.65), `ledger.md`, `eval-report.md`, the previous
`qe-report.md`, the X10 test (`git show e9b039f`), the AC-6.1 judge and its test, the host evidence files
`evidence-wfg1-96e8106e.txt` (window A) and `evidence-ac61-wfg1-9ceff098.txt`, `check-ce01c1c.log`, and CI run
52144391912 (read with read-only `gh run view --json` and `--log`).

### What decides the product claim (freshness and reuse)

- **No product change since 429cf50.** `git diff --stat 429cf50..HEAD -- wellforge-plugin adapters` lists exactly one file:
  `wellforge-plugin/scripts/tests/forgeworker-docker.test.py` (+133/-1, the X10 test). Nothing else under `wellforge-plugin/`
  or `adapters/`. The rest of `429cf50..HEAD` is `.github/workflows/{ci,test-image}.yml`, `scripts/tests/`, `specs/`. So
  G1 windows A and B and the D7 evidence (installed from aeac8f8, an ancestor of HEAD) still apply to the same product.
- **Check log commit.** `ce01c1c` is an ancestor of HEAD; `git diff --name-only ce01c1c 888528e` lists only
  `specs/20261211-controlled-egress/{integration,ledger,qe-report,tasks}.md`. The full `check-all` log on ce01c1c therefore
  measures the same code as 888528e.
- **CI has not run on HEAD.** The last full integration CI is run 51396241879 on 429cf50 (success). `ci.yml` has changed
  since only by driver unit-test steps (seven added lines in 429cf50..HEAD, the last one the AC-6.1 judge test). The final
  protected-PR run is reserved and has not happened.

### Verdict table

| Check | Threshold | Actual | Result |
|---|---|---|---|
| AC coverage | 25/25 (24 + new AC-5.4) | 25/25, see the AC map. AC-5.3 and AC-6.1, the two thin rows of the evaluation, now have direct evidence | ✓ |
| AC-5.3 cross-run isolation, real daemon (X10) | negatives with positive controls, on rootful, rootless, arm64 | run 52144391912 (head = a temporary diagnostic-branch commit 50e7806, whose only change over ce01c1c is the added workflow file): all 3 jobs success; `forgeworker-docker` 319 passed 0 failed (rootful), 319/0 (rootless), 123/0 (arm64); the X10 case printed in each. Test file at HEAD equals the one run (no `wellforge-plugin` delta after e9b039f) | ✓ with notes (N1, N2) |
| AC-6.1 element 2, explicit judge | no FAIL; OBSERVED vs product-gate distinction honest | I reran the judge read-only on the preserved execute/review diagnostics of the D7 guest: exit 0, 15 PASS, 1 OBSERVED, 0 FAIL, output identical to the kept evidence file; its own test (`wf008c-ac61.test.py`) 0 failures | ✓ with notes (N3, N4) |
| AC-5.4 (new, guard) | evidence for: drops independent of the relay; verified at start / 5 s / restart incl. boot wiring; fail closed with durable marker | Window A (guest wfg1-96e8106e, 8d91469, product-identical to HEAD): `net` phase: relay probe ran as the egress uid, positive control to a global host connected, 22 loopback / host / gateway / metadata targets all failed, guard counters moved (`drop_v4` +58, `drop_local` +9, service-identity jump +74), TCP to the stub dropped, AF_VSOCK refused at `socket()`. `guard` phase: boot wiring (guard required by user manager and node, no ordering cycle), 3 consecutive restarts each with new epoch and recreated runtime dir, tamper (extra accept rule) fail-closed within 17 s, doctor `egress_guard` ok. `reboot` phase: real reboot, guard + timer + user manager + node active, runtime dir recreated, new epoch, a run closes accepted afterwards. Plus `forgenode-egressguard` unit suite 321 passed | ✓ (T11 claim holds) |
| Spec amendments A1-A4 | each cites an approved decision; none weakens a guarantee or criterion | A1: D1 as amended 2026-12-22, `decisions.md` D1 and `integration.md` §7.54-§7.56, §7.60. A2: I1 as revised 2026-12-12 (`integration.md` §1, row I1); `decisions.md` marks the old catalogue decision superseded. A3 items: §7.13 G-A / G-C, classic image store decision, §7.56 / §7.60 stop timeout, §7.64 runtime directory. A4: §7.59-§7.61 (operator authorization 2026-12-22). AF_VSOCK exclusion is in the amended D1 text. No criterion removed or loosened; two wording relaxations noted (N5) | ✓ with notes (N5) |
| Tasks T11 / T12 | claims match evidence | T11: net, guard, reboot phases confirmed above. T12: X10, AC-6.1 judge, A1-A4, ledger, PASS-count correction all present at HEAD; the window A summary line is `PASS=964 FAIL=6 BLOCKED=1 OBSERVED=325 NOT-RUN=3` (the evidence-phase line says 940; the file also holds 966 PASS-bearing lines in total, consistent with live plus replay, so "1858" was indeed a double count). T11/T12 text says verification is this QE; it is ticked before this verdict, harmless | ✓ |
| G1 on the installed node | every mandatory scenario has a PASS line | unchanged from the 98a3075 pass: window A PASS=964 (suites 5.4-5.7 FAIL retained, driver / test-image provenance), window B suites-only PASS=73 FAIL=0 BLOCKED=0, reuse proof file for file. Accepted non-PASS: 5.2c host-directed probes withheld, 5.8 literal `ownership_mismatch` BLOCKED (X9-covered), H8 CI-only | ✓ with notes |
| Paid D7 rerun (guest wfg1-9ceff098) | elements 1-6, N3, N5 | PASS=114 FAIL=0 BLOCKED=0 NOT-RUN=0 (previous pass; evidence unchanged, still valid because the product is unchanged) | ✓ |
| D7 key revocation | provider-side 401 after revoke | operator console only; no guest-side 401 (debt 4) | ✓ with note |
| Deterministic gate on ce01c1c (= 888528e code) | all run checks pass | `check-all`: 364 ok, 0 failed, 4 skipped, final line "all run checks passed, 4 skipped". Skips: real-Docker suite (WF_DOCKER_SOCKET unset; covered by CI run 52144391912 and 51396241879), live Claude Code suite, prompt evals, generated-gates (no preset) | ✓ |
| Full integration CI on the judged commit | green on HEAD | green on 429cf50 (run 51396241879) and the targeted run above; no run on 888528e | BLOCKED until the PR CI run |
| Security floor / SAST / commit-lint / linear history on PR (CI-only) | run on the judged commit | no PR run exists; not substituted | BLOCKED until the PR CI run |
| Repo hygiene | no secret shapes, no local paths, linear, Conventional Commits | not re-scanned in full this pass; the six commits since 98a3075 (82eb908..888528e) have conforming subjects and the delta is tests, specs and records. The reviewer's pre-push privacy scan of the PR diff is the gate | ✓ (delta only) |
| Mutation (changed lines) | gate threshold at production | not run: bespoke harnesses, no supported runner. The AC-6.1 judge test records 5 judge mutants killed (by the record, not re-run by me) | ADVISORY, not run |
| Coverage / lint / typecheck | repo gate plus CI | check-all above; CI 51396241879 cited (product identical) | ✓ (cited) |
| Design states / exploratory UI | n/a | no UI | n/a |

### AC map (25 ACs)

AC-1.1 to AC-6.1 as in the 4da6046 and 98a3075 passes (policy, egress, backends, run suites; real daemon X1-X9), unchanged
product. AC-5.3 now also X10 (real daemon, run 52144391912). AC-5.4 window A net / guard / reboot plus the unit suite.
AC-6.1: D7 §7.64.9 plus the explicit judge. AC-6.2: K1-K8 on the installed node, K3 closed in window A.

### Defects

None open. Recorded, not defects: window A's suites FAIL (superseded by window B on the same product); the rehearsal's
two first-judgement FAIL lines (§7.64.7); the evaluation's 76.4 FAIL, which this round answered.

### Notes (none blocks; each is for the PR reviewer or the evaluator)

- **N1 (X10 strength).** The decisive negatives are strong: B's `ENETUNREACH` for A's relay address (443, 3128, A's service
  port) and for A's bridge gateway (53, 443) are no-route errors, and the address is shown live by a suite-owned container
  on A's bridge (kernel answers `ECONNREFUSED`); A's worker reaches its own service; B's own relay completes TLS 1.3. The
  structural check (no B container on A's bridge or on A's socket volume) and the post-attempt health of A are asserted.
- **N2 (X10 weaker rows).** B's `ECONNREFUSED` on its own loopback at A's service port is true in any separate network
  namespace, so it adds little by itself. "B sees no `/egress` and none of A's socket paths" has no positive control that A
  does see `/egress`, so that row alone could be vacuous; it is backed by the structural volume-mount check. I did not
  compare the diagnostic workflow's three jobs with `ci.yml` byte for byte; the job names and the counts (319 / 319 / 123)
  match, and the temporary commit changes only the added workflow file.
- **N3 (AC-6.1 honesty).** The judge labels the direct-path element `PASS` although its observations are not persisted: it
  is a product gate (`container._egress_verify`, a launch happens only if it found no problem), and the text of the row and
  of §7.65 say so. The execute attempt's "same image" row is correctly `OBSERVED`, not PASS, because the daemon event window
  does not cover it; the review attempt proves it. The PASS label on a non-observed element is a labelling choice the
  evaluator should weigh; I do not count it as inflated evidence because the wording is explicit.
- **N4 (stale reference).** The judge's docstring points at integration.md "§7.64.10", which does not exist; the record is
  §7.65. Cosmetic.
- **N5 (spec wording).** A1 changes "uses no privileged component" to "the pod, forwarder and relay use no privileged
  component", backed by a privileged guest-local guard; and the non-goal "any change to WF-008B's installer" now carries an
  exception list (A3). Both rest on approved operator decisions and add a stronger control, but they are relaxations of the
  letter of the original text, and the amendments are still pending human approval in the PR. AC-integrity gap (debt 1,
  WF-016/WF-017) stands: the reviewer must read this `spec.md` diff.
- **N6 (ledger).** `ledger.md` lists gaps it found in the record; I read its rows only for the remediation round. They
  are consistent with §7.65.

### Technical debt (carried; none blocks closure on its own)

1 AC-integrity gap (RP-4) -> WF-016/WF-017. 2 Plugin-version coupling of the images. 3 Durable workspace provisioning
provenance. 4 D7 revocation verified by console only (recommend one unbilled models-list call with the revoked key from the
operator host, or say so in the PR text). 5 Stale-runtime-dir hang mechanism avoided, not explained. 6 G1 closes by two
windows. 7 Residual DNS path to the stub (S1). 8 Unrestricted Bash while the CLI holds the API key (D6 / S6). 9 Tag-pinned
actions (S5) and 30-day diagnostic artifact retention (S4). 10 Spend bound conditional. 11 Stale text in `integration.md`
§1-§4 cells. 12 No mutation runner for the bespoke suites. 13 Runbook ordering faults found in use.

### Blocked

- Full integration CI on 888528e (`ci.yml` delta since the green run is driver-test steps only; product identical) and the
  PR-level CI-only checks (betterleaks over history, SAST, commit-lint, linear history): no run exists for this commit.
  Needs the protected-PR CI run. Consumes no fix round.

### Environment faults

None.

### Recommendations

owasp-reviewer: already done at 98a3075 (PASS with notes); the product is unchanged since, so no further pass is needed
unless the product changes. Re-run the BLOCKED CI rows once the PR run exists; a red PR run reopens this verdict. Tests
added by me: none.

### History (previous verdicts, one line each; nothing erased)

- 4da6046 (2026-12-19): **FAIL**. D1: AC-6.2 scenario K3 never executed on the installed node (G1 PASS=190 and D7
  PASS=117 at that time; T9c left unticked). Closed since by window A's K3 / K3 dual evidence (§7.64.4) on the unchanged
  product.
- 98a3075 (2026-12-27): **PASS WITH NOTES**. 24/24 ACs; G1 windows A and B, unpaid rehearsal and paid D7 rerun
  (PASS=114) on the unchanged product; 73 deterministic suites, 0 failed; no defect open; full CI on 98a3075 and the
  PR-level CI-only checks BLOCKED until the protected-PR run. It cited window A as "1858 PASS lines", a double count,
  corrected to PASS=964 (integration.md §7.65). The official evaluation at 82eb908 then scored 76.4/100 (FAIL) on spec
  fidelity, thin AC-5.3 / AC-6.1 evidence and inconsistent records; this pass verifies the authorized remediation round.
- Failed or incomplete windows and runs retained in `integration.md`: §7.30, §7.32, §7.38, §7.41 (earlier G1/D7
  attempts), §7.35 (rehearsal A stopped), §7.62 (CI run 51125494863 on 002060d failed), §7.64.4 (window A suites FAIL),
  §7.64.6 (first suites attempt stopped silently), §7.64.7 (two stopped or defective rehearsal windows), §7.64.8 (paid
  window, no paid call).

**Final verdict: PASS WITH NOTES** (conditional: the CI rows on 888528e are BLOCKED until the protected-PR CI run is read;
a red PR run reopens this verdict).
