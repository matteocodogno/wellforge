---
spec: 20261211
evaluated: 2026-12-13
rubric: default-v4
score: 65.5
verdict: FAIL
revision: "c5b90fb83e56aadb87ade1ae2478221667c94eb9"
environment: "2.80.0/default-v4"
policy: evidence-v1
---
# Eval report: WF-008B autonomous deployment
<!-- revision/environment/policy bind this verdict to what it judged (WF-024): the done gate
     reuses it only while no input changed since `revision`; without them the legacy
     "newer than the last code change" rule applies. -->

- **Provenance:** definition: repo wellforge-plugin/agents/evaluator.md @ c5b90fb, plugin 2.80.0, rubric default-v4, run via general-purpose agent.
- **Rubric resolved:** `gates/configs/eval-rubric.yml` (first hit), `version: default-v4`. No `eval.md` override exists.
- **Judged tree:** detached worktree at `c5b90fb`. The base is main `b322e9d`. The feature is three commits: `5807d7d` (T12 integration, squashed), `8f7c683` (remediation) and `c5b90fb` (task records). The diff is 84 files and about 19.2k added lines.
- **Readiness:** `forge-state.py --json` reports `closing_status: single` (T13), engineering tasks 13/13 checked, `official_eval_ready: true` and drift none. It also lists one problem, `plan.md: missing required status`.
- **Verification inputs:**
  - `qe-report.md`: PASS, full scope, at c5b90fb. History: FAIL at 64f0cbd, then PASS at 8f7c683.
  - `security-report.md`: PASS WITH NOTES at c5b90fb. S-2 and S-3 are open lows; S-1 and S-4 are fixed.
  - Run traces: three in `.forge/runs/`.
  - CI run 49097659434 at 64f0cbd, re-read with `gh run view`: 65 jobs, 1 failure (`plugin hooks`, QE D1, fixed since). `forge-node real Linux install` succeeded.
  - No CI exists on the final candidate yet. It is the merge PR's required run and was not triggered here.
- **Tests re-run here at c5b90fb:** `forgenode-secrets` 190/0, `forgenode-runtimeid` 65/0, `forgenode-policy` 62/0, `forgesched-autonomous` 57/0.
- **Mutation evidence:** there is no `mutation.json` (plain Python script suites, not Vitest). `test_quality` rests on reading the tests plus QE's 9 manual mutants at 8f7c683 (qe-report.md). It has no measured mutation score behind it.
- **ui_craft:** applies, because the diff touches `site/index.html`. `slop-check.py --diff-base b322e9d --json` found 0 signs in 1 scanned file.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 2 | 4 | 14.0 | AC-7.2 is unmet. See Findings F1. |
| Spec fidelity | 20 | 3 | 3 | 12.0 | A19 is an explicit, honest amendment with the macOS FAIL kept. AC-7.2's deferral rests on agent decision A21, not on a maintainer amendment, and the docs overstate 7.2. See F2. |
| Test quality | 20 | 4 | 3 | 16.0 | Strong negative and positive controls, real-Linux e2e, and killed manual mutants. No test delivers the slot to a worker. S4b is noticed without a named check. There is no mutation.json. See F3. |
| Code quality | 15 | 4 | 3 | 12.0 | Closed error codes, fail-closed checks and bounded I/O. Real-host defects were found and fixed with regressions. S-3 sandboxing debt is recorded. See F4. |
| Design fidelity | 15 | N/A | 3 | — | No design.md. |
| UI craft | 10 | 5 | 2 | 10.0 | slop-check: 0 findings. The `site/index.html` change is a single factual copy edit. |
| Trajectory | 10 | 4 | 2 | 8.0 | Three v3 traces show integration, then owasp-reviewer and QE (FAIL), one remediation round, a re-gate (PASS) and a records re-gate. The T1–T11b history is squashed, with no trace in this tree. See F5. |
| **Total** | | | | **72.0 / 110 → 65.5/100** | |

Normalisation: 72.0 is scored over the applicable weight of 110 (design_fidelity is N/A), giving 65.5.

**Verdict: FAIL.** The total of 65.5 is below pass_score 80. `ac_satisfaction` scores 2, below its floor of 4, and that alone fails the eval.

## Findings

### F1. ac_satisfaction (2): AC-7.2 is unmet, though honestly recorded

**What the spec requires.**
- `spec.md:121`: "for each authorized attempt, the slot's value reaches only the granted worker, through WF-008A grants (`fd`) … Verified by digest comparison inside a worker with a synthetic value."
- Maintainer decision D3 (`decisions.md:16`) puts 7.1–7.3 in WF-008B and only 7.4 in WF-008C.
- The A19 amendment descopes native macOS. It does not descope AC-7.2.
- Plan §9 (`plan.md:411`) requires a real container delivery digest check on CI with rootless dockerd. Plan §12 (`plan.md:493`) says it "uses the WF-008A test image procedure in CI".

**What exists.**
- `evidence.md:22` rates 7.2 "Partial": the canary image pull is refused (`label_mismatch`) and "delivery into a running worker container: `not_exercised`". `evidence.md:359` lists it as pending.
- No product path delivers the vault to a worker:
  - The node scheduler runs with `adapters={}` (`forgesched/autonomous.py:12`, `:66`).
  - `NodeContext.vault` (`forgenode/service.py:551`) is consumed by nothing.
  - A21 (`decisions.md:288`, "No execution adapter on the node") is an agent decision.
- What is tested is only the mechanism: the Vault serves N attempts, and WF-008A's `Resolver` accepts `env:`/`fd:` grants from it (`tests/forgenode-secrets.test.py:98-129`).

**Judgment.** The mechanism is in place, but its consumer and the specified verification are absent. That is "only superficially satisfied", which is anchor 2.

The record is honest: 7.2 is reported as Partial or not exercised and never as passed, so AC-12 holds. Honest recording does not turn an unmet AC into a met one.

**The other ACs.**
- AC-1 to AC-4, AC-6, AC-7.1, AC-11, AC-13 and AC-14 have tests plus real-Linux behaviour (CI e2e at 64f0cbd and 2fc511b).
- AC-5 relies on CI survival, with its limit stated as the spec allows.
- AC-8: restart recovery is shown on real Linux (`evidence.md:348`). The mid-attempt SIGKILL is exercised only on WF-009's shared core (scenario s04), because the node dispatches nothing. Evidence for AC-8 is thin but acceptable.
- AC-7.3 is `not_exercised`, which the spec allows.
- AC-7.4 belongs to WF-008C, is correctly not claimed, and no paid call or gate weakening was made.

**What would raise it.** Either of these:
1. Implement and exercise vault-to-worker delivery through an `fd:` grant into a container on the CI rootless runtime, with a synthetic value compared by digest.
2. Get an explicit maintainer scope amendment (like A19) that moves AC-7.2's worker delivery to WF-008C, then re-evaluate against the amended spec.

### F2. spec_fidelity (3)

**In its favour.**
- The A19 amendment is explicit and dated in spec, plan §9/§11 and decisions.
- The macOS acceptance FAIL is kept unaltered (`evidence.md`, "A18 continuation … FAIL").
- T11's tick keeps its "[descoped … FAILED and stays recorded as FAIL]" label (`tasks.md:42`).
- WF-009 was integrated through its merged contracts (A21), and B-1 was verified rather than re-implemented.
- No unrequested scope was found.

**Drift.**
- The removal of AC-7.2's deliverable rests on agent decision A21, not on a maintainer amendment.
- `docs/NODE-DEPLOYMENT.md:88` says WF-008B "covers … delivery to the authorized harness (7.2)", which overstates what was built.
- T11's literal done-when ("§5.3 and §11 outcomes recorded") is not met for outcomes 1, 3, 4 and 6 (QE O6). The label makes this honest, but the done-when line itself is not annotated.
- `plan.md` has no `status` in its frontmatter (forge-state problem).

The drift is documented, so the score is 3, not 2.

### F3. test_quality (4)

**Strengths.**
- The suites assert failure classes, not just happy paths:
  - fake-`/proc` topologies covering each class, foreign groups, capabilities, foreign mappings, unreadable `/proc` and unsafe subid files (`forgenode-runtimeid.test.py:98-251`);
  - a static policy scanner that is itself tested on injected fixtures (`forgenode-policy.test.py`);
  - Vault bounds, timeout, TTY and truncation cases.
- The real-Linux e2e uses negative and positive controls, including a leak scan with a planted positive.
- The D1 replaced-socket test is now correct on Linux (`forgesched-autonomous.test.py:214`).
- QE's manual mutants were all noticed.

**Gaps.**
- No test, fake or real, takes a slot from the node's vault to a worker attempt (F1).
- Mutant S4b is caught only as an uncaught `PermissionError`, not by a named check (QE O4).
- No measured mutation score.

### F4. code_quality (4)

**Strengths.**
- Idiomatic for the repo's stdlib-only scripts:
  - closed `NodeError` codes, each with an operator action;
  - `O_NOFOLLOW`/`O_EXCL` writes, bounded reads, and one directory fd per `/proc/<pid>`;
  - fail-closed defaults and no `shell=True`.
- The scheduler integration reuses `forgesched/serve.py` and adds no second recovery path.

**Weaknesses.**
- The real-host defects found during T11 (stale libinfo cache, `getgroups` semantics, imports after the privilege drop) show the staging seams missed platform behaviour. Each was fixed with a regression test.
- Security S-3 (no unit sandboxing directives) is open as recorded debt.
- S-2 (operators file read once) is documented and accepted.
- `install.py` (1203 lines) and `doctor.py` (656 lines) are large.

### F5. trajectory (4)

**What the traces show.**
- The three traces show the right order: implement, then owasp-reviewer and QE (FAIL at 64f0cbd), then one remediation round, then re-gate PASS at 8f7c683, then the records re-gate at c5b90fb.
- Budgets were respected: one remediation round used and one of two CI runs used.
- The QE FAIL was handled, not overridden.

**Gaps.**
- T1–T11b were squashed into `5807d7d`. Their traces are not in this tree; the branch history is said to be kept at `7eaa314`, which was not inspected here.
- One process anomaly: AC-7.2's deferral was settled by agent decision rather than escalated to the maintainer.

### Environment note (not scored)

`forge-state.py` reports QE and security evidence as stale because of the untracked `.venv` symlink (QE E2). That symlink is in no commit, so this is not a feature defect.

## Recommended next step

FAIL: the spec stays in-progress. Revisit **AC-7.2**, with the alternatives from F1:

- **(a) Implement it.** Route `/wellforge:implement 20261211-autonomous-deployment` for a vault-to-worker delivery path with a CI digest check. A new task is needed: AC-7.2's evidence cell was assigned to T9 (`tasks.md`), and no remaining task covers it.
- **(b) Amend the spec.** Get an explicit maintainer scope amendment deferring AC-7.2's worker delivery to WF-008C, alongside AC-7.4.

The feature's one remediation round is already used, so (a) exceeds the fix-round cap. Escalate to the maintainer with the three exits. In either case:
- Correct `docs/NODE-DEPLOYMENT.md:88` so it does not claim 7.2 coverage.
- Annotate T11's done-when (QE O6).
- Add `status` to `plan.md`.

Then re-run `/wellforge:eval`.
