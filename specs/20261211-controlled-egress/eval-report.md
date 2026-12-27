---
spec: 20261211
evaluated: 2026-12-27
rubric: default-v4
rubric_path: gates/configs/eval-rubric.yml
revision: 15e7c6f (code identical to ce01c1c and 888528e; product identical to 429cf50; base 93e4945)
score: 76.4
verdict: FAIL
---
# Eval report: WF-008C Controlled Egress (re-evaluation after the §7.65 remediation round)

Rubric: `gates/configs/eval-rubric.yml` (first hit in the resolution order), `version: default-v4`, `pass_score: 80`.
There is no `eval.md` override. `design_fidelity` is N/A because there is no `design.md`. `ui_craft` applies because the
diff from the base touches `site/index.html` (one line). The total is normalised over 110 weight points
(35+20+20+15+10+10). I scored this independently. The previous report is kept under History and was not used as a
starting point.

Verified before scoring (read-only):
- **Product unchanged.** `git diff --stat 429cf50..HEAD -- wellforge-plugin adapters` lists only
  `wellforge-plugin/scripts/tests/forgeworker-docker.test.py` (+133/-1, X10). `git diff --name-only ce01c1c HEAD` lists
  only `specs/` files.
- **Deterministic gate.** `check-ce01c1c.log` (a full check-all) ends with "all run checks passed, 4 skipped" and
  includes `wf008c-ac61.test.py ok`. The skips are real Docker, live Claude Code, prompt evals and generated-gates.
- **Full integration CI.** Run 51396241879 on 429cf50 is a success: 68 jobs, 65 success and 3 skipped. `ci.yml` has
  changed since then by 7 added test-step lines.
- **Targeted CI run 52144391912** (read with `gh run view --json` and `--log`). Its head is 50e7806. That commit's parent
  is ce01c1c, and its only change is the added `egress-x10-diagnostic.yml`. I parsed that workflow and compared its three
  jobs with `ci.yml` at ce01c1c: `forgeworker-docker-rootful`, `forgeworker-docker-rootless` and
  `wf008c-arm64-integration` are identical in every key. This closes QE note N2's unchecked point. All three jobs
  succeeded: `forgeworker-docker` 319/0, 319/0 and 123/0. Each job printed X10's probe line: B's positive TLS 1.3
  handshake, `ENETUNREACH` for all five of A's relay and gateway targets, `ECONNREFUSED` on B's own loopback, and no
  `/egress`.
- **AC-6.1 judge, rerun read-only offline.** On the D7 run diagnostics it exits 0 with 15 PASS, 1 OBSERVED and 0 FAIL.
  The output is identical, line for line, to the kept `evidence-ac61-wfg1-9ceff098.txt`. The input digest prefixes match
  §7.65 (2e62eeb0, 2ef445ea, d4e0219d). On the same window's N3 diagnostics (the refused attempt), the judge exits 1 with
  FAILs, so it tells a refused run apart from an accepted one. `wf008c-ac61.test.py` reports 0 failures.
- **Window A PASS count.** `evidence-wfg1-96e8106e.txt` has 966 anchored PASS lines and its summary line reads
  `G1 SUMMARY PASS=964 FAIL=6 ...`. The host log `g1w7-post3.out` has 1858 anchored PASS lines: 894 in its first 1289
  lines, then the 964-line summary replay. The ledger's double-count explanation holds.
- **Final protected-PR CI** has not run. It is **pending, not passed** (QE marks those rows BLOCKED).

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | All 25 ACs met (24 plus the new AC-5.4; qe-report.md AC map). **AC-5.3** now has a test and observed behaviour on the real daemon: X10 (`forgeworker-docker.test.py`, the case after `_relay_attachment`) runs rootful, rootless and arm64 in run 52144391912, with positive controls (A's own service, a helper on A's bridge gets `ECONNREFUSED` from A's relay address, B's TLS 1.3). **AC-6.1:** D7 `evidence-wfg1-9ceff098.txt` PASS=114 FAIL=0, plus the explicit judge (proxied refusals and "same image" observed for the review attempt). **AC-5.4:** window A `net` 48, `guard` 69 and `reboot` 21 PASS lines, plus the `forgenode-egressguard` suite and CI 51396241879. Thin: the direct-path half of AC-6.1 element 2 is inferred from the product gate, not observed; the AC-3.5 flood bound is checked as constants only. |
| Spec fidelity | 20 | 3 | 3 | 12.0 | Amendments A1-A4 now describe the product. I checked them against the code: the catalogue is root-owned `/etc/wellforge` with a uid-0 check (`egress.py:174-203`); the guard ruleset accepts only the stub resolver over UDP and counts its drops (`egressguard.py:175-218`); `CHECK_INTERVAL_S = 5` (`:75`); the dispatch gate is `service.py:700-712`. But the drift is documented, not closed. The amendments are **pending human approval** (spec.md "Amendments"; QE N5; security mandatory item 1). `plan.md` is unamended: it still puts the catalogue "in the node state directory" (plan.md:49, :226) and never mentions the guard. The amended Guarantee says "the Linux egress guard drops ..." with no condition, but `controlled-egress` is also available on trusted-development and uninstalled nodes, which have no guard (`policy.py:66-68`; security low 4). The Spring fix f5b9ef0 is still carried on the branch (declared out of scope). |
| Test quality | 20 | 4 | 3 | 16.0 | X10 is a real negative test with positive controls, and the AC-6.1 judge test has a negative control per judgement. There is no mutation.json (bespoke harnesses, QE "ADVISORY, not run"), so this score has no QE mutation evidence. I ran 11 single-line mutants of the judge out of the tree: 10 killed, 1 survived. The survivor drops the `state == "succeeded"` check (`wf008c-ac61.py`, the "launched and succeeded" row), and no test makes an attempt that launched but did not succeed. The "five judge mutants killed" claim (da54ec5, §7.65) has no committed artefact and is not credited. X10 has weak rows: `socket_paths` probes host-side paths that mean nothing in B's mount namespace (security low 2, QE N2), and the probing goes one way only, B to A (security low 1). The earlier gaps are unchanged: E9 checked as constants, guard ordering proven only by the driver. |
| Code quality | 15 | 4 | 3 | 12.0 | Product unchanged since 429cf50: stdlib only, strict fail-closed parsing (`egress.py` `O_NOFOLLOW`, owner and size bounds), and a fail-closed guard design (security S2). The new judge is small and readable. Nits: its docstring cites a non-existent "§7.64.10" (QE N4); the relay header grammar is looser than plan §3; several late defects (helper shadowing, epoch cap, a stale-runtime-dir hang avoided but not explained, QE debt 5) were caught by acceptance, not review. |
| Design fidelity (UI) | 15 | N/A | 3 | — | No design.md: excluded. |
| UI craft | 10 | 5 | 2 | 10.0 | `slop-check.py --repo . --diff-base 93e4945 --json`: scanned 1 file, 0 findings. The only UI change is one line of product copy in `site/index.html`. |
| Trajectory | 10 | 3 | 2 | 6.0 | The order is right and observable: QE and security, then eval FAIL, then one authorized round (§7.65), then QE (PASS WITH NOTES) and security (PASS) at 888528e. `ledger.md` honestly reconciles 29 rounds and 27 workflow runs, and now feeds `drift_events` and `fix_rounds.used=29` into the records trace. But the run traces' timestamps were made up. The QE trace for 98a3075 says 12:00Z, and the eval trace for 82eb908 says 13:00Z; both commits came about 4 hours later (16:37Z and 16:55Z). The 888528e security and QE traces say 20:05Z and 20:10Z, but both files were written at 17:54:51Z, in the same second. The records trace's "finished 19:30Z" is later than its own write time (17:29Z). Fields disagree: `cap: 2` against the envelope's `fix_rounds: 3`, and `extensions: []` alongside `used: 29` in the 888528e traces. The ledger lists gaps: the fourth paid D7 dispatch and CI run B have no recorded authorization, and N5 was skipped in §7.41. The envelope was exceeded about tenfold, with each step authorized. |
| **Total** | | | | **84.0 / 110 = 76.4/100** | |

**Verdict: FAIL.** The weighted total is 76.4, below `pass_score` 80. No applicable dimension is below its floor.
AC satisfaction (4) and spec fidelity (3) are exactly at their floors.

## Findings

- **AC satisfaction (4): the remediation closed the AC-5.3 gap.**
  - X10 is a real cross-run case on three daemon configurations. Its decisive negatives (`ENETUNREACH` to A's relay and
    gateway) have a live-address control, so they are not vacuous.
  - AC-6.1 element 2 is now explicit for proxied refusals and, in the review attempt, for image identity. The
    direct-path refusals (lo only; IPv4, IPv6, DNS, gateway, metadata) are still **not observed** in the D7 evidence. The
    judge prints them as `PASS (product gate)` because the launch happened (`container._egress_verify`, AC-4.3). That
    inference is sound, since X-section real-daemon cases test the gate itself, but it is evidence by construction.
    Security low 3 asks for a separate token.
  - The AC-3.5 flood bound (E9) is still checked as constants only.
  - The final protected-PR CI on this commit is pending.
  - These are the "one or two thin" items of anchor 4, not 5.
- **Spec fidelity (3, at the floor). This decides the verdict.** The spec text now matches the decisions, and I found
  nothing in A1-A4 that the code contradicts. Three things keep it at "documented drift":
  1. **The contract is not approved yet.** The amendment block is "pending human approval in the protected PR", while
     the front matter still reads `status: approved` (2026-12-11). Under the open AC-integrity gap (§7.39, debt 1), the
     implementer wrote the amended text. Until a human approves it, the approved contract is the old text, which the
     product does not match.
  2. **`plan.md` is stale.** The catalogue is still in the state directory (plan.md:49 and the E2 row at :226). A
     privileged nftables guard (`forgenode/egressguard.py`) is a hard node dependency with no plan section. Its design
     lives only in integration.md §7.56-§7.64.
  3. **The amended Guarantee overclaims.** The new paragraph states the guard's drops unconditionally. AC-5.4 scopes the
     guard to "an installed Linux node", and the negotiation matrix offers `controlled-egress` on trusted-development
     nodes and on any container backend (`policy.py:66-68`), where no guard runs.

  To raise it to 4: get A1-A4 approved by a human and record it in decisions.md before closure; amend `plan.md`
  (catalogue location, and a guard section or a pointer to its design record); scope the Guarantee's guard paragraph to
  installed Linux nodes. All of this is spec and records work, with no product change.
- **Test quality (4).**
  - There is no QE mutation evidence. My out-of-tree mutation of the judge left one survivor: the `succeeded`-state
    check has no test. A one-line negative control (`state: "failed"` with `launched: true`) would kill it.
  - X10's `socket_paths` row should be dropped or given a positive control (A's own worker sees `/egress`), and a
    reverse-direction or symmetric probe would answer security low 1.
  - The "five mutants killed" statement should come with the mutants, or be removed.
- **Code quality (4).** No new product code. The nits are as listed in the table. About 51.8k added lines across 231
  files, mostly G1 driver code, is a real maintenance load.
- **Trajectory (3).**
  - The records got better. `ledger.md` is thorough and candid: it found the "1858" double count, the unrecorded
    authorizations and the round-10 ambiguity.
  - The traces under `.forge/runs` are still not trustworthy as observations. They were hand-written or rewritten after
    the fact, with round-number timestamps that are impossible against the commit times and file write times. The records
    trace carries a `notes` field calling itself reconstructed, but the QE, security and eval traces do not, and two of
    them were rewritten at 16:57Z with earlier invented times.
  - To raise it: write each trace's real time, or mark reconstructed traces as reconstructed, with no invented time.
    Make `cap`/`extensions` match the envelope and the ledger. Record the authorization (or its absence) for paid
    attempt 4 and CI run B in decisions.md.
- **Host evidence hygiene.** `evidence-ac61-wfg1-9ceff098.txt` has zero matches for provider-key, GitHub-token or PEM
  shapes. I counted matches only and printed none.

## Recommended next step

FAIL. Do not set the spec to `done` and do not open the final PR on this eval. Route back through `/wellforge:implement`.
The work is spec and records only, with no product change and no G1 or paid run:
1. Close the spec-fidelity items above: human approval of A1-A4 recorded in decisions.md; `plan.md` amended for the
   catalogue location and the guard; the Guarantee's guard paragraph scoped to installed Linux nodes.
2. Fix the run traces' timestamps and fields, or mark them reconstructed, and record the two missing authorizations.
3. Optionally add the judge's `succeeded`-state negative control and fix X10's `socket_paths` row (test quality).
4. Re-run QE on the final commit, read the protected-PR CI, then re-evaluate.

Spec fidelity at 4 alone gives exactly 88/110 = 80.0, a bare pass. Adding trajectory at 4 gives 81.8. Only a fresh
evaluation decides, and a red PR CI run reopens any verdict.

## History

- **82eb908 (2026-12-27): FAIL, 76.4/100** (rubric default-v4). AC satisfaction 4, spec fidelity 3, test quality 4,
  code quality 4, UI craft 5, trajectory 3; design fidelity N/A. No dimension below its floor.
  - Findings: AC-5.3 had no cross-run real-daemon case; the AC-6.1 refusal element was inferred; spec.md did not describe
    the guard, the catalogue location or the installer changes; the run traces recorded 0 fix rounds; window A's
    "1858 PASS lines" was unexplained.
  - Kept as written in commit ce01c1c (`git show ce01c1c:specs/20261211-controlled-egress/eval-report.md`).
  - The §7.65 remediation round answered it, and this report re-evaluates that round. AC-5.3, the PASS count and the
    fix-round count are resolved. The spec drift is reduced but still pending approval. Trace integrity is still open.
