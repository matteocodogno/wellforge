---
spec: 20261211
evaluated: 2026-12-13
rubric: default-v4
score: 81.8
verdict: PASS
revision: "8fda6498cab8c937892e78abe93fd46b6666f9fc"
environment: "2.80.0/default-v4"
policy: evidence-v1
---
# Eval report: WF-008B autonomous deployment
<!-- revision/environment/policy bind this verdict to what it judged (WF-024): the done gate
     reuses it only while no input changed since `revision`; without them the legacy
     "newer than the last code change" rule applies. -->

- **Provenance:** definition: repo wellforge-plugin/agents/evaluator.md @ 8fda649, plugin 2.80.0, rubric default-v4, run via general-purpose agent. The environment's `wellforge:*` 2.66.0 agents and skills were not used.
- **Rubric resolved:** `gates/configs/eval-rubric.yml` (first hit), `version: default-v4`, thresholds unchanged (pass_score 80; floors 4/3/3/3/3/2/2). No `eval.md` override exists.
- **Judged tree:** detached worktree at `8fda649` (base main `b322e9d`). Feature commits: `5807d7d` (T12 integration, squashed), `8f7c683` (remediation), `c5b90fb` (task records), `c5ad997` (gate reports incl. the eval FAIL), `2615798` (D3 amendment), `8fda649` (ADR annotation). **No product code changed since `8f7c683`**: `git diff 8f7c683 8fda649` over `*.py`/`*.sh`/`*.yml` is one test file, +2 lines (`forgenode-secrets.test.py`, QE O4).
- **Readiness (`forge-state.py --json`):** `closing_status: single` (T13), engineering 13/13 checked, `official_eval_ready: true`, drift none, `problems: []` (the earlier `plan.md: missing required status` is fixed). The done gate is not passing yet only because of T13, the previous eval FAIL, and QE/security evidence shadowed by the untracked `.venv` symlink (environment artifact, not a feature defect).
- **Verification inputs:**
  - `qe-report.md`: PASS, full scope, at 8fda649. History kept: FAIL at 64f0cbd, PASS at 8f7c683 and c5b90fb, FAIL at 2615798 (QE-D3, ADR still claimed 7.2 delivery), PASS at 8fda649. It states that the full `check-all.sh` at 8fda649 was still running when written (carried from 2615798; the tree differs only by the ADR, whose checks were re-run).
  - `security-report.md`: PASS WITH NOTES, rounds 1–5, round 5 at 8fda649; open lows S-2 (documented) and S-3 (recorded debt, owner WF-008C).
  - Note: at evaluation time both reports exist at 8fda649 as **uncommitted working-tree edits** in this worktree; they must be committed with this report for the done gate to read them.
  - Run traces in `.forge/runs/` (5 for this feature, schema v3; not tracked by git).
  - CI: run 49097659434 at 64f0cbd (65 jobs, 1 red `plugin hooks` = QE D1, a Linux test defect fixed at 8f7c683). No CI exists on the final candidate; it is the protected PR's required run (not triggered here).
- **Tests re-run here at 8fda649:** `forgenode-secrets` 190/0, `forgenode-runtimeid` 65/0, `forgenode-policy` 62/0, `forgesched-autonomous` 57/0.
- **Mutation evidence:** no `mutation.json` (plain Python script suites, not Vitest). `test_quality` rests on reading the tests plus QE's manual mutants (8f7c683: 9 killed; 2615798: S4b now a named FAIL, three Vault-retention mutants noticed). No measured mutation score.
- **ui_craft:** applies (the diff touches `site/index.html`). `slop-check.py --diff-base b322e9d --json`: 1 file scanned, 0 findings.
- **Transfer trace verified:** `origin/wf008c-controlled-egress` commit `ae04d42` adds WF-008C AC-6.2 (`specs/20261211-controlled-egress/spec.md`), integration item I15 with G1 scenarios K1–K8 (`integration.md`), the decision (`decisions.md`) and open task T9c (`tasks.md`), each naming WF-008B AC-7.2 as the source. That branch is **not merged**.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 4 | 4 | 28.0 | Every AC of the amended spec met; retained AC-7.2 evidenced by test only (`forgenode-secrets.test.py:98-129`), AC-8 mid-attempt kill only on WF-009's core. See F1. |
| Spec fidelity | 20 | 4 | 3 | 16.0 | D3 amendment is a maintainer decision with the original text kept and every doc corrected; residual: evidence matrix row 7.2 not cross-referenced, destination trace on an unmerged branch. See F2. |
| Test quality | 20 | 4 | 3 | 16.0 | Negative/positive controls, real-Linux e2e, mutants noticed, O4 fixed; no measured mutation score, no real-host multi-attempt retention. See F3. |
| Code quality | 15 | 4 | 3 | 12.0 | Unchanged since 8f7c683: closed error codes, fail-closed, bounded I/O; S-3 debt and large `install.py`/`doctor.py`. See F4. |
| Design fidelity | 15 | N/A | 3 | — | No design.md. |
| UI craft | 10 | 5 | 2 | 10.0 | slop-check 0 findings; the `site/index.html` change is one factual sentence. |
| Trajectory | 10 | 4 | 2 | 8.0 | Traces show QE FAIL → fix → PASS twice, the eval FAIL escalated to the maintainer rather than overridden, fix rounds within the authorized budget; T1–T11b squashed. See F5. |
| **Total** | | | | **90.0 / 110 → 81.8/100** | |

Normalisation: 90.0 over the applicable weight of 110 (design_fidelity N/A) gives 81.8.

**Verdict: PASS** — 81.8 ≥ pass_score 80, and every applicable dimension is at or above its floor (`ac_satisfaction` 4 = floor 4). The margin is thin: one more thin-evidence AC would drop `ac_satisfaction` to 3 and fail the eval.

## Findings

### F1. ac_satisfaction (4): every amended AC met; two thin

**AC-7.2 against the amended spec.** The annotation under the original text (`spec.md:124-127`) keeps for WF-008B: protected provisioning, storage, access and integrity of a slot, including availability for later attempts without re-reading the source. Evidence for each retained obligation:
- Provisioning (pipe/no-echo, never argv) and storage at rest (`systemd-creds` round trip, digest match, root-only directory): `evidence.md:20-21` on real Linux (CI e2e), plus `forgenode-secrets`.
- Access: missing/locked/inaccessible → `credential_unavailable`; non-root `status`/`remove` → `permission_denied` (S-4), test near `forgenode-secrets.test.py:320-332`, now a named check (QE O4).
- Later attempts without re-reading: `forgenode-secrets.test.py:98-129` — the source fd is closed by `from_fd` (asserted), then 4 `open_fd`/`environ` attempts and 3 WF-008A `Resolver` resolutions (`env:` and `fd:`) all return the value; a reader that went away does not consume it. Re-run here: 190/0.
- Integrity: repr/str/pickling/iteration exposure checks in the same suite; 0 leak matches across journal, `ps`, `/proc/*/environ` on real Linux (`evidence.md:21`).

The transferred part (value reaches only the granted worker; in-worker digest check) is **not claimed** anywhere in WF-008B: the evidence matrix row 7.2 still reads "Partial … `not_exercised`" (`evidence.md:22`), and `evidence.md:359`, `docs/NODE-DEPLOYMENT.md:88-91`, `docs/FEATURES.md`, `README.md`, `site/index.html` and the ADR assign it to WF-008C. It is traced to WF-008C AC-6.2 / I15 / T9c (`ae04d42`).

**Why 4 and not 5.**
- Retained AC-7.2 multi-attempt availability is shown by unit test only; on a real node nothing dispatches (A21), so no real service ever served a second attempt.
- AC-8: restart recovery is real on Linux (`evidence.md:348`); the mid-attempt SIGKILL only on WF-009's shared core (scenario s04).
- Real-Linux evidence is CI 49097659434 at 64f0cbd, before the `8f7c683` product fixes (S-1, S-4). Those fixes are covered by tests and killed mutants; the final candidate's CI is the merge precondition and was not observed.
- AC-5 relies on CI survival with its limit stated; AC-7.3 is `not_exercised`, as the spec allows; AC-7.4 is WF-008C's and not claimed.

The other ACs (AC-1–4, AC-6, AC-7.1, AC-9–14) keep the test-plus-real-Linux evidence judged at c5b90fb; their inputs are unchanged.

### F2. spec_fidelity (4)

**In its favour.**
- The F2 drift of the previous eval is resolved: the AC-7.2 narrowing now rests on a maintainer decision (`decisions.md:20-22`, `:326-346`), not on agent decision A21; the original AC text is kept and annotated (`spec.md:121-127`); plan §12 marks the superseded line (`plan.md:494-495`); `plan.md` has `status: approved`.
- `docs/NODE-DEPLOYMENT.md:88` no longer claims 7.2 delivery; QE re-grepped docs, README, site and plugin for remaining claims (0 unannotated).
- T11's done-when is annotated (`tasks.md:45-46`, O6), keeping the FAIL a FAIL.
- A19 and the macOS FAIL stay as recorded. No unrequested scope; the rubric and thresholds are untouched.

**Residual drift (minor, documented).**
- `evidence.md:22` (matrix row 7.2) still says "Partial … `not_exercised`" without pointing to the amendment; only the summary at `evidence.md:359` does. Honest, but a reader of the matrix alone sees an unexplained Partial.
- The transferred obligation's destination (`ae04d42`) is on an unmerged branch. Until WF-008C merges, `main` carries WF-008B's annotation pointing to a criterion that does not exist on `main`; if WF-008C were abandoned the obligation would be orphaned.
- Two scope reductions on one feature (A19 descoping macOS; D3 moving worker delivery), both after a failed gate. Both are maintainer-approved and recorded, so they are not drift, but the delivered scope is materially narrower than the spec approved on 2026-12-11.

### F3. test_quality (4)

- Strengths unchanged from c5b90fb: fake-`/proc` topologies per failure class (`forgenode-runtimeid.test.py:98-251`), a self-tested static policy scanner, Vault bounds/timeout/TTY/truncation, real-Linux e2e with positive and negative controls and a planted-positive leak scan.
- New since c5b90fb: QE O4 closed (`forgenode-secrets.test.py:329-330`: an unclassified exception is a named FAIL instead of a crash), and QE's three Vault-retention mutants were noticed, so the retained AC-7.2 behaviour is regression-guarded.
- Gaps: no measured mutation score (no `mutation.json`; the score rests on reading plus manual mutants); no real-host test of a second attempt. The worker-delivery test is now WF-008C's (K1–K8), so it is no longer a WF-008B gap.

### F4. code_quality (4)

Unchanged since 8f7c683 and judged the same: closed `NodeError` codes with operator actions, `O_NOFOLLOW`/`O_EXCL` writes, bounded reads, one directory fd per `/proc/<pid>`, no `shell=True`, fail-closed defaults, scheduler reuse of `forgesched/serve.py`. Weaknesses: S-3 (no unit sandboxing directives, recorded debt), S-2 (operators file read once, documented), large `install.py` (1203 lines) and `doctor.py` (656 lines). The O4 test change is a narrow broad-except with a stated reason.

### F5. trajectory (4)

- Traces (`.forge/runs/`, v3) show: integration → owasp-reviewer + QE (FAIL at 64f0cbd) → remediation → QE PASS (8f7c683) → records re-gate (c5b90fb) → official eval FAIL (12-45-00Z trace) → maintainer D3 amendment → QE FAIL at 2615798 (QE-D3) → ADR fix → QE PASS + security round 5 at 8fda649 (14-20-00Z trace, `fix_rounds: 2`).
- The eval FAIL was escalated to the maintainer (option B), not overridden or argued away, and the FAIL is kept in history. The additional remediation round was explicitly authorized (`decisions.md:345`). One of two CI runs used; no CI triggered for the candidate. Maintainer approvals D1–D6, the A19 amendment and A21 are recorded.
- Gaps: T1–T11b are squashed into `5807d7d`, their traces not in this tree; the 8fda649 `check-all.sh` was not finished when QE reported (carried from 2615798); the 8fda649 gate reports are uncommitted at evaluation time.

### Conditions carried to merge (not scored)

- Commit `qe-report.md`, `security-report.md` and this report together; the done gate reads committed files.
- The protected PR's required CI on the final candidate must be green (the first real-Linux run over the 8f7c683 product fixes).
- The orchestrator's `check-all.sh` at 8fda649 must have finished green.
- WF-008C must keep AC-6.2 / I15 / T9c when `wf008c-controlled-egress` merges.

## Recommended next step

PASS → the spec may move to `done` through `/wellforge:done 20261211-autonomous-deployment` once T13 is ticked and the conditions above hold. Optional, not blocking: cross-reference the amendment from the evidence matrix row 7.2 (`evidence.md:22`).

## History

### Official eval at `c5b90fb`: FAIL, 65.5/100 (superseded by this report)

- **Revision:** `c5b90fb83e56aadb87ade1ae2478221667c94eb9`, rubric default-v4, environment 2.80.0/default-v4, run `2026-12-13T12-45-00Z-eval-20261211-autonomous-deployment` (report committed in `c5ad997`).
- **Scores:** AC satisfaction 2 (floor 4), spec fidelity 3, test quality 4, code quality 4, design fidelity N/A, UI craft 5, trajectory 4; 72.0/110 → 65.5.
- **Reason:** AC-7.2 unmet — no product path delivered the vault to a worker (node scheduler with `adapters={}`, `NodeContext.vault` unconsumed) and no in-worker digest check existed, so `ac_satisfaction` was below its floor (F1). F2: the deferral rested on agent decision A21, and `docs/NODE-DEPLOYMENT.md:88` overclaimed "delivery to the authorized harness (7.2)"; T11's done-when was not annotated; `plan.md` lacked `status`.
- **Resolution path:** the maintainer amended D3 on 2026-12-13 (option B), transferring the worker-delivery part of AC-7.2 to WF-008C AC-6.2 / I15; the docs overclaim, the T11 annotation, the plan status and QE O4 were fixed in `2615798`/`8fda649`. This report judges the amended spec with the same rubric and floors.
