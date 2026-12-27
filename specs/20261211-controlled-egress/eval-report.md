---
spec: 20261211
evaluated: 2026-12-27
rubric: default-v4
rubric_path: gates/configs/eval-rubric.yml
score: 80.0
verdict: PASS
revision: "208bc2ba2540232a9576151aec930caa660a5945"
environment: "2.83.0/default-v4"
policy: evidence-v1
base: "93e4945"
---
# Eval report: WF-008C Controlled Egress (official evaluation after the approved amendments A1-A4 and AC-5.4)

<!-- revision/environment/policy bind this verdict to what it judged (WF-024): the done gate treats it as stale when
any path outside this report changes after the revision, or when the plugin version or rubric changes. -->

Rubric: `gates/configs/eval-rubric.yml`, the first hit in the resolution order, `version: default-v4`, `pass_score: 80`.
There is no `eval.md` override. `design_fidelity` is N/A because there is no `design.md`. `ui_craft` applies because the
diff from the base touches `site/index.html` (one line). The total is normalised over 110 weight points
(35+20+20+15+10+10). I scored this independently. The previous reports are kept under History, and I did not start from
their scores.

Verified before scoring (read-only, no CI dispatch, no paid call, no guest):
- **Records only since ce01c1c.** `git diff --name-only ce01c1c 208bc2b` lists only `specs/20261211-controlled-egress/*`
  and `docs/adr/20261211-controlled-egress-relay.md`. `39ccac7..208bc2b` changes only `qe-report.md` and
  `security-report.md`. The product, the tests and CI are the same code the earlier gates judged.
- **After the approval, spec.md changed only its heading.** `git diff ccf035d HEAD -- spec.md` is one line, the heading
  from "pending human approval" to "approved by the operator on 2026-12-27". The approval in `decisions.md` (last
  section) cites the diff `0b0907f^ ccf035d`. That diff removes no AC. It rewrites the Goal, the threat model, AC-1.2's
  catalogue location (its refusal list is kept), the non-goals and the dependencies. It adds AC-5.4 and the guard
  paragraphs of the Guarantee.
- **The scoped Guarantee matches the code.** In `forgenode/service.py`, `verify_identity()` calls `_check_egress_guard`
  under `if lay.platform == "linux":`, before `ready` and again before every dispatch. The profile is never consulted.
  The refusal is `egress_guard_unverified` (`service.py`, `_check_egress_guard`). In `forgeworker/policy.py`, the
  (`container`, `controlled-egress`) cell carries no guard check, so "Elsewhere no guard runs" is accurate. The
  `egressguard.py` constants match plan §14: table `wellforge_egress_guard`, resolver `127.0.0.53`,
  `CHECK_INTERVAL_S = 5`, a root-owned marker, `recover`, the gateway judgement and the LLMNR/mDNS checks. The real-nft
  CI step E17 cites exists (`ci.yml`, "forgenode-egressguard.test.py (real nft, root)").
- **Deterministic suites re-run locally at 208bc2b:** `forgenode-egressguard` 321/0, `forgeworker-egress` 385/0,
  `forgeworker-policy` 247/0 (with a SQLite that has the store sections; the default interpreter skips them and reports
  175), and `wf008c-ac61.test.py` 0 failures. The working tree was clean afterwards. These numbers match QE's pass at
  39ccac7.
- **slop-check**, run with `--diff-base 93e4945 --json`: 1 file scanned, 0 findings.
- **Run traces** (`.forge/runs/`, gitignored, local): every 2026-12-27 trace now carries a note that it was written by
  the main loop, with its write time and not the agent's own run time. Each trace time comes just before its records
  commit: QE/security 17:54:51Z before 15e7c6f (17:54:58Z), the eval at 18:03:07Z before 228c8ab (18:03:19Z), the docs
  round at 21:38:57Z before 22e5584 (21:39:05Z), and QE/security at 21:41:19Z, the same second as 208bc2b.
- **The final protected-PR CI on 208bc2b has not run.** It is **pending, not passed**. The latest full integration CI
  is 51396241879 on 429cf50, and `ci.yml` has gained 7 test-step lines since then. The targeted run 52144391912 covers
  X10. The check-all on ce01c1c passed ("all run checks passed, 4 skipped").

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | 25/25 ACs met against the approved spec (qe-report.md at 39ccac7, AC map). AC-5.3: X10 on the real daemon (rootful, rootless, arm64; run 52144391912), with positive controls. AC-5.4: window wfg1-96e8106e `net`/`guard`/`reboot`, plus the 321-case guard suite (re-run) and the real-nft CI step. AC-6.1: D7 `evidence-wfg1-9ceff098.txt` PASS=114, plus the judge's 15 PASS, 1 OBSERVED and 0 FAIL. Thin: AC-6.1's direct-path row is PASS by the product gate (inferred, not observed per connection; security L3); the AC-3.5 flood bound (E9) is checked as constants; final PR CI pending. |
| Spec fidelity | 20 | 4 | 3 | 16.0 | All three findings that held this at 3 are closed. (1) A1-A4 and AC-5.4 are approved by the operator and recorded in decisions.md (last section, a5d31d0), and the heading says so. (2) plan.md is synchronized: §2 puts the catalogue at `<etc>/egress.json`, the E2 row was updated, E14 now covers X10, and E17 and §14 describe the guard; tasks.md maps AC-5.4 to T11. (3) The Guarantee is scoped to installed Linux nodes, which matches `service.py` and `policy.py` as verified above. Not 5: the contract was synchronized after the fact, A3/A4 design lives only in integration.md (plan.md points there), the Spring Boot fix is carried on the branch (outside the feature, operator-directed, no feature behaviour), integration.md §1-4 is stale (QE debt 11), and decisions.md says "every acceptance criterion ... unchanged" while A2 rewrites AC-1.2's text (its behaviour is unchanged). |
| Test quality | 20 | 4 | 3 | 16.0 | There is no mutation.json (bespoke harnesses; QE "ADVISORY, not run"), so this score rests on reading plus the previous evaluator's out-of-tree mutants. Strong: X10 is a negative test with live-address controls, the guard suite runs 321 cases plus a real-nft root step in CI, and the judge test has a negative control per judgement. Weak and unchanged, since no test changed after ce01c1c: the judge's `state == "succeeded"` check still has a surviving mutant (QE N3), X10 probes one way only (B to A; security L1), `socket_paths` has no positive control (L2), and E9 is checked as constants. |
| Code quality | 15 | 4 | 3 | 12.0 | The product is unchanged since 429cf50, and the earlier assessment stands. It uses only the standard library, parses strictly and fails closed (`egress.py` with `O_NOFOLLOW` and owner/size bounds; the guard writes its marker before it stops anything). Nits: the judge docstring cites a non-existent "§7.64.10" (QE N4, acknowledged in integration.md §7.65.1); the relay header grammar is looser than plan §3; acceptance, not review, caught several late defects; about 51.8k added lines, mostly G1 driver, are a real maintenance load. |
| Design fidelity (UI) | 15 | N/A | 3 | — | No design.md: excluded. |
| UI craft | 10 | 5 | 2 | 10.0 | slop-check `--diff-base 93e4945`: 1 file scanned, 0 findings. The only UI change is one line of product copy in `site/index.html`. |
| Trajectory | 10 | 3 | 2 | 6.0 | Recent order is right and observable: QE and security, eval FAIL, remediation, QE and security, eval FAIL, the docs-only round (with an independent ledger validation and a readiness review in the docs trace), operator approval, then QE and security at 39ccac7, then this eval. The traces' invented timestamps are corrected, the history is kept in integration.md §7.65.1, and `cap`/`extensions` are explained. Held at 3, not 4: paid D7 attempt 4 has no recorded authorization, although §7.39 had recorded "No fourth paid run" (ledger.md §3); CI runs B and E have no recorded authorizations either (ledger.md §8, kept as unverifiable); the traces are written afterwards by the main loop, not observed, and most of the 30 rounds have none; a corrected note is already stale (it says the files share an 18:03:07Z file time, but they now share 21:38:57Z); ledger §8 counts "10 unverifiable" but the grouped bullet names 8. |
| **Total** | | | | **88.0 / 110 = 80.0/100** | |

**Verdict: PASS.** The weighted total is 80.0, exactly at `pass_score` 80, and no applicable dimension is below its floor.
AC satisfaction (4) is at its floor. This is a bare pass, and it is conditional on the reserved protected-PR CI run on
208bc2b being green.

## Findings

- **AC satisfaction (4).** Evidence is unchanged since the last evaluation, and the AC set is now the approved one.
  - X10 closes AC-5.3, and its decisive `ENETUNREACH` negatives have a live-address control.
  - AC-5.4 has evidence from both the installed node and real nft.
  - AC-6.1 element 2 is observed for the proxied refusals. The direct-path refusals rest on the product gate
    (`egress_unverified` at launch, AC-4.3), which the X-section real-daemon cases do test. The judge prints the row as
    `PASS (product gate)`, so it is inferred, not observed.
  - E9 is checked as constants only.
  - To reach 5: a separately observed direct-path refusal token in the D7 evidence (security L3), and a bounded flood
    test for AC-3.5.
- **Spec fidelity (4). This decides the verdict.** I checked the four points the operator asked about against the
  artefacts:
  1. **No approved guarantee is weakened.** The relay-path Guarantee bullets are byte-identical. The guard paragraphs
     are additive. AC-1.2 keeps every refusal, and its catalogue move to a root-owned directory makes it stricter.
     AC-3.4 is unchanged. No AC is removed.
  2. **The guard guarantee is scoped to installed Linux nodes, consistently.** The same scope appears in the spec's Goal
     and Guarantee, AC-5.4, plan §14 "Scope", decisions.md "Scope of the guard guarantee", the ADR amendment note and
     the TRACEABILITY AC-5.4 row. The code matches it.
  3. **spec.md, plan.md, decisions.md and tasks.md agree.** The one wording nit is decisions.md's "Unchanged: every
     acceptance criterion" next to A2's rewrite of AC-1.2's text. The spec itself says precisely that A2 changes
     AC-1.2's text and keeps its behaviour.
  4. **Unverifiable authorizations stay marked as such.** They are in ledger.md §8 ("no source records them; nothing is
     inferred"), and decisions.md lists them as unchanged, not ratified.

  Two trade-offs remain, both approved by the operator and stated accurately: "no privileged component" is narrowed to
  the pod, forwarder and relay, and AF_VSOCK from dockerd and slirp4netns is out of scope. The AC-integrity gap (§7.39,
  debt 1) also remains: the implementer wrote the amendment text, and the operator approved the exact diff.
- **Test quality (4).** No QE mutation evidence. The open items are the same as before: a one-line negative control
  (`launched: true`, `state: "failed"`) would kill the judge survivor; X10 needs a reverse or symmetric probe and a
  positive control for `socket_paths`.
- **Code quality (4).** No change. The docstring erratum is recorded, not fixed, and that is correct for a
  documentation-only round.
- **Trajectory (3).** The trace integrity problem from the last evaluation is fixed and disclosed. What keeps this at 3
  is history that cannot be repaired after the fact: a paid dispatch and two CI executions with no recorded
  authorization, against a record that had said no fourth paid run, plus traces written afterwards for most of a
  30-round feature. These are disclosed honestly, and they are not evidence of skipped verification, so they do not
  reach anchor 1. Small fixes, which do not change the score: update the stale "share that file time" phrase in the
  2026-12-27 trace notes, and reconcile ledger §8's "10 unverifiable" with the items it lists.
- **Hygiene.** This report contains no credential, username, email, absolute local path or hostname.

## Recommended next step

PASS, conditionally. The spec may move to `done` once the done gate's own checks pass, including a green reserved
protected-PR CI run on 208bc2b. A red PR run, or any change outside this report after 208bc2b, reopens this verdict.
Merge and release still need the operator's explicit approval. The score is exactly at the threshold, so any
regression found in PR CI is a FAIL, not a note.

## History

### 15e7c6f (2026-12-27): FAIL, 76.4/100 (rubric default-v4), kept verbatim below

AC satisfaction 4, spec fidelity 3, test quality 4, code quality 4, UI craft 5, trajectory 3; design fidelity N/A. Also
in commit 228c8ab (`git show 228c8ab:specs/20261211-controlled-egress/eval-report.md`). It was answered by the
documentation-only round (integration.md §7.65.1) and the operator's approval (decisions.md, last section).

Previous frontmatter:

```yaml
spec: 20261211
evaluated: 2026-12-27
rubric: default-v4
rubric_path: gates/configs/eval-rubric.yml
revision: 15e7c6f (code identical to ce01c1c and 888528e; product identical to 429cf50; base 93e4945)
score: 76.4
verdict: FAIL
```

#### Eval report: WF-008C Controlled Egress (re-evaluation after the §7.65 remediation round)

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

#### Findings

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

#### Recommended next step

FAIL. Do not set the spec to `done` and do not open the final PR on this eval. Route back through `/wellforge:implement`.
The work is spec and records only, with no product change and no G1 or paid run:
1. Close the spec-fidelity items above: human approval of A1-A4 recorded in decisions.md; `plan.md` amended for the
   catalogue location and the guard; the Guarantee's guard paragraph scoped to installed Linux nodes.
2. Fix the run traces' timestamps and fields, or mark them reconstructed, and record the two missing authorizations.
3. Optionally add the judge's `succeeded`-state negative control and fix X10's `socket_paths` row (test quality).
4. Re-run QE on the final commit, read the protected-PR CI, then re-evaluate.

Spec fidelity at 4 alone gives exactly 88/110 = 80.0, a bare pass. Adding trajectory at 4 gives 81.8. Only a fresh
evaluation decides, and a red PR CI run reopens any verdict.

#### History

- **82eb908 (2026-12-27): FAIL, 76.4/100** (rubric default-v4). AC satisfaction 4, spec fidelity 3, test quality 4,
  code quality 4, UI craft 5, trajectory 3; design fidelity N/A. No dimension below its floor.
  - Findings: AC-5.3 had no cross-run real-daemon case; the AC-6.1 refusal element was inferred; spec.md did not describe
    the guard, the catalogue location or the installer changes; the run traces recorded 0 fix rounds; window A's
    "1858 PASS lines" was unexplained.
  - Kept as written in commit ce01c1c (`git show ce01c1c:specs/20261211-controlled-egress/eval-report.md`).
  - The §7.65 remediation round answered it, and this report re-evaluates that round. AC-5.3, the PASS count and the
    fix-round count are resolved. The spec drift is reduced but still pending approval. Trace integrity is still open.
