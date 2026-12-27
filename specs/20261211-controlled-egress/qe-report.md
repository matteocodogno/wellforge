## QE verdict: PASS WITH NOTES        (measured at 98a3075; base origin/main 93e4945)

Rigor `production`, risk critical, full mode (not advisory). Two CI rows are BLOCKED until the protected-PR CI run exists
(see Blocked). No defect is open. No product code and no test was changed or added by this pass; nothing was committed.

Evidence read: `spec.md`, `tasks.md`, `plan.md`, `integration.md` (§7.43 onward, §7.64.1-7.64.9), `g1/TRACEABILITY*.md`,
`g1/RUNBOOK.md`, the previous `qe-report.md`, the current `security-report.md` (independent review at 98a3075, 0
critical/high/medium, 5 low, 1 info), the host evidence files (windows A and B, rehearsal, D7, each re-read, not taken
from the summaries) and the CI runs below, read with read-only `gh run view` / `gh run list`.

### What decides the product claim

- **Product bundle unchanged since the last green full CI and since G1 window B.** `git diff --stat 1144afa..HEAD` and
  `git diff --name-only 429cf50..HEAD` list only `.github/workflows/{ci,test-image}.yml`, `scripts/tests/`, `specs/`.
  `git diff --stat 429cf50..HEAD -- wellforge-plugin adapters` is empty. So the G1 evidence (windows A and B) and the D7
  evidence (installed from aeac8f8, an ancestor of HEAD) apply to the same product as the last green full CI.
- **But CI has not run on HEAD.** The last full integration CI is run 51396241879 on 429cf50 (success, 68 jobs, only the 3
  usual skips: Homebrew advisory, prompt evals, release guard). `ci.yml` has changed since (+6 lines: six driver
  unit-test steps). Test-image run 51851993442 on 1144afa: success. No Actions run exists for 98a3075. The final
  protected-PR CI run (reserved, not yet run) is therefore the CI evidence for this commit.

### Verdict table

| Check | Threshold | Actual | Result |
|---|---|---|---|
| Task T9c (AC-6.2 / I15, K1-K8) | K1-K8 on the installed node | K3 now run in window A (§7.64.4, guest wfg1-96e8106e): granted-worker positive control, ungranted harness worker live and sampled, value absent from it, from 9 other live containers, from relay and forwarder; carried to the 1144afa bundle by the file-for-file reuse proof | ✓ (D1 of the 4da6046 pass closed) |
| AC coverage | 24/24 | 24/24 (AC-6.2 now complete) | ✓ |
| G1 on the installed node | every mandatory scenario has a PASS line | Window A (8d91469): PASS=964 (summary line; corrected 2026-12-27 from a double-counted "1858", integration.md §7.65); suites 5.4-5.7 FAIL retained (driver / test-image provenance, the guard working as designed). Window B (1144afa, suites-only): PASS=73 FAIL=0 BLOCKED=0 (x-egress 108/0, g-crash 23/0, H1-H7 31/0). Reuse proof: bundle equals window A's file for file except `release.json` `wellforge_commit` (4798 SHA256SUMS lines). Earlier independent QE: COMPLETE WITH NOTES. Accepted non-PASS: 5.2c's two host-directed probes withheld (never contacted), 5.8 / I12b literal `ownership_mismatch` BLOCKED (X9-covered), H8 CI-only | ✓ with notes |
| Unpaid G2 rehearsal (§7.64.7) | plumbing passes, no provider contact | wfg1-fd08203b: PASS=139 FAIL=2 (the two first-judgement lines of a rehearsal-judge defect, kept; re-judged on the same run), 26 `host_denied`, no relay entry naming the provider, N1 checks pass, N5 0 hits | ✓ |
| Paid D7 rerun (§7.64.9, wfg1-9ceff098, bundle staged at aeac8f8) | elements 1-6, N3, N5, stop conditions | PASS=114 FAIL=0 BLOCKED=0 NOT-RUN=0: two distinct A1 records each consumed once; relay allowed `api.anthropic.com:443` only (4 allowed of 9 logged, each attempt); only `claude-haiku-5-5`; N3 PASS; N5 0 hits; nothing left on the daemon | ✓ |
| Spend stops (§7.64.7) | run <= USD 3.06; cumulative <= USD 5 | CLI-reported USD 0.0073 for the run (execute 0.0028, review 0.0045); about USD 0.036 cumulative. Worst case USD 3.73 exceeds the 3.06 stop (a post-run judgement, not a cutoff) and fits the USD 5 limit only while prior spend <= USD 1.27; the console is the authority and is the operator's | ✓ (CLI-reported) |
| D7 key revocation | provider-side 401 after revoke | by the operator at the console only; the 3 h watchdog destroyed the guest first, so no guest-side 401 for this key | ✓ with note (debt 4) |
| Deterministic suites run here | all pass | 73 suites, 0 failed (below) | ✓ |
| Product delta since the last green full CI | none, else PR CI needed | none under `wellforge-plugin/` or `adapters/` | ✓ |
| Full integration CI on the judged commit | green on HEAD | green on 429cf50 (run 51396241879), product identical; no run on 98a3075 | BLOCKED until the PR CI run |
| Security floor / SAST / commit-lint / linear history on PR (CI-only) | run on the judged commit | no PR run exists; locally substituted, not equal (hygiene row) | BLOCKED until the PR CI run |
| Repo hygiene (diff vs 93e4945, 203 commits) | no secret shapes, no local paths, linear, Conventional Commits | 0 merge commits; 0 of 203 subjects non-conforming; 50,677 added lines scanned: no real secret shape, no host-local path or username. Hits reviewed and benign: guest-VM paths (`/home/operator`, `/var/lib/...`) and the driver's synthetic-key generator prefix `sk-ant-api03-wf008c-rehearsal-` plus random hex | ✓ |
| Mutation (changed lines) | gate threshold at production | not run: the suites are bespoke harnesses with no supported runner. Targeted mutants exist inside forgeworker-egress and the driver tests (suites test: 14 mutants; rehearsal mutants) | ADVISORY, not run |
| Coverage / lint / typecheck | repo gate `check-all.sh` plus CI | not re-run beyond the suites; CI 51396241879 cited (product identical) | ✓ (cited) |
| Design states / exploratory UI | n/a | no UI | n/a |

### Defects

None open. Recorded, not defects: window A's suites FAIL and the silent first suites attempt (§7.64.4, §7.64.6; driver
and test-image provenance, resolved by window B on the same product); the rehearsal's two first-judgement FAIL lines
(§7.64.7). Working tree: `security-report.md` shows as modified (the new independent review); not mine, the caller
commits it with this report.

### Suites run here (python 3.13 venv, no Docker, no network, no root, macOS)

Driver `scripts/tests/wf008c-*`: g1-a20, canaries, concurrency 87, diagnostic 15, expectfile, g2rehearsal, guardcapture,
judges, k7ctl, net 334, probes, reboot, reuse, rtdir, suites, testimage, waitworker, h5-binding 21, node-diag: 0 failures.
Product: forgeworker egress 385, backends 763, policy 247, i15 26, a1 107, run 382, credentials 556, images 160, node 168,
closure 173, runtime 408, workspace 240, base 306, cli 117, preflight 24, fence 408, handoff 280, quiesce 286, reconcile
299, tarpolicy 122, qe-invocation 35, runner-session 193; forgenode egress 77, policy 100, doctor 632, wiring 91, images
111, bundle 242, cli 51, harness 90, identity 67, install 324, layout 133, runtimeid 65, secrets 201, service 264,
services 265, proof 61, docs 62, bootstrap 214, egressguard 321; forgesched policy 546, delivery 396, historyverify 98,
acceptance 63, autonomous 75, ownership 29, privstate 55, nativecontainer 89, supervisor 217, request 699, gateway 161;
forgerun-a1 76; claude-code-adapter 40. All 0 failed. Not run here, stated: the real-Docker suites (G1 and CI),
forgenode-installed-acceptance, forgenode-limalaunch, claude-code-apikey-limits and settings-boundary (pinned CLI /
Linux; CI 51396241879 ran them), the H3/H6 secret-scan halves (betterleaks; CI).

### Technical debt (none blocks closure on its own)

1. **AC-integrity gap (§7.39, RP-4 `KNOWN GAP`) -> WF-016/WF-017.** Pre-existing, unchanged by this branch; a blind-PASS
   review plus a spec-prose rewrite is accepted by the deterministic gate. The fix is deterministic in `forge-state.py` /
   `verify.py`. The PR reviewer must read this branch's `spec.md` diff, including the D1 scope amendment (a guest-local
   egress guard is in scope), which relaxes an exclusion.
2. **Plugin-version coupling of the images -> WF-016/WF-017.** The gate-runtime digest includes `plugin.json`; every
   plugin release forces republication and re-pin; fails closed. Cost, not risk.
3. **Durable workspace provisioning provenance -> WF-013/WF-018.** The node cannot prove after the fact which history a
   worker held; detection, not prevention. Review-workspace depth on the node stays un-evidenced.
4. **D7 revocation verified by console only (§7.64.9).** No guest-side 401 for that key; its encrypted copy went with the
   guest disk. Compensated by a dedicated USD 5 key, about USD 0.036 spend, N5 0 hits. Recommended at or before merge: one
   unbilled models-list call with the revoked key from the operator host (expect 401), recorded separately (the security
   review asks the same); otherwise the PR text must say the proof is console-only.
5. **Stale-runtime-dir hang mechanism unexplained (§7.63, §7.64).** Why the distribution's socket helpers hung on a stale
   runtime directory is avoided (fresh directory per guard restart), not explained; ordering semantics are proven by the
   CI driver, not by unit tests.
6. **G1 closes by two windows, not one green window.** Window A: 6 suites FAIL (superseded by B), 1 BLOCKED, 3 NOT-RUN;
   window B reports suite totals, not per-section counts, so 5.8 / X9 coverage rests on x-egress passing 108/0 in full.
   The 5.2c host-directed probes were never executed (withheld by design, verified never contacted).
7. **Residual DNS path (security S1).** UDP to the 127.0.0.53 stub is the one accepted path; a low-bandwidth covert channel
   the relay cannot see. Documented under D1 (amended).
8. **Unrestricted Bash while the CLI holds the API key (D6 / S6).** Mitigated by relay allowlist, dedicated key, spend
   stop, review, PR. Hardening: runner-side exact-value scan of the delivered tree.
9. **Tag-pinned actions (S5)** in `images-publish.yml` (a `packages: write` job) and the two new workflows: pin by SHA.
   Diagnostic-artifact retention 30 days (S4): shorten.
10. **Spend bound is conditional.** USD 3.73 worst case rests on the provider enforcing workspace rate limits and exceeds
    the USD 3.06 stop, which is judged after the run. One real-model review PASS is not an adversarial test of model
    behaviour.
11. **Stale text.** `integration.md` §1-§4 cells and headings listed in the previous pass, and the `tasks.md` T9c line
    ("NOT verified"), are stale; T9c is tickable on the K3 evidence, and the T9a "Partial" note is historical. The `done`
    step sets `spec.md` `status`. Evidence-v1: record the QE PASS with `revision` at the commit holding the final
    `tasks.md`.
12. **No mutation runner for these bespoke suites**; targeted-mutant coverage exists only where a suite carries it.
13. **Runbook ordering faults found in use, not product:** the §7.64.8 paid window used no paid call because `d7revoke`
    was run before `register`; the 3 h watchdog can destroy the guest before `d7revoke`.

### AC map (24 ACs)

AC-1.1 to AC-6.1 as in the 4da6046 pass (forgeworker policy/egress/backends/run, real daemon X1-X9), re-confirmed by the
suites above on 98a3075 and by window B's x-egress 108/0. AC-6.1: D7 §7.64.9 (execute and review through the relay to
`api.anthropic.com:443` only, pinned CLI, `claude-haiku-5-5` only). AC-6.2: K1-K8 all on the installed node, K3 closed in
window A.

### Blocked

- Full integration CI on 98a3075 (the `ci.yml` delta is six driver-test steps; the product is identical to the green run)
  and the PR-level CI-only checks (betterleaks over history, SAST, commit-lint, linear history): no run exists for this
  commit. Needs the protected-PR CI run. Consumes no fix round.

### Environment faults

None. (My first re-run of five suites failed with `timeout: command not found` on macOS, my own wrapper; rerun without it.)

### Recommendations

owasp-reviewer: already done at 98a3075 (PASS with notes); no further pass unless the product changes. Re-run the
BLOCKED CI rows once the PR run exists. Tests added: none.

### History (previous verdicts, one line each; nothing erased)

- 4da6046 (2026-12-19): **FAIL**. D1: AC-6.2 scenario K3 never executed on the installed node (G1 PASS=190 and D7
  PASS=117 at that time; T9c left unticked). Closed since by window A's K3 / K3 dual evidence (§7.64.4) on the unchanged
  product.
- Failed or incomplete windows and runs retained in `integration.md`: §7.30, §7.32, §7.38, §7.41 (earlier G1/D7
  attempts), §7.35 (rehearsal A stopped), §7.62 (CI run 51125494863 on 002060d failed), §7.64.4 (window A suites FAIL),
  §7.64.6 (first suites attempt stopped silently), §7.64.7 (two stopped or defective rehearsal windows), §7.64.8 (paid
  window, no paid call).

**Final verdict: PASS WITH NOTES** (conditional: the CI rows on 98a3075 are BLOCKED until the protected-PR CI run is read;
a red PR run reopens this verdict).
