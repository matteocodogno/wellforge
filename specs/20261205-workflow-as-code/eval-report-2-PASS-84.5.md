---
spec: 20261205
evaluated: 2026-12-05
rubric: default-v4
revision: 8bde3c20309b9fedb74e64064cc2342c52f65a3b
code_revision: 244eaf372a8310cba418b3388a97c15b7706d5c7
score: 84.5
verdict: PASS
---
# Eval report: Workflow as Code (WF-006). Official evaluation, attempt 2

**Rubric.** `gates/configs/eval-rubric.yml`, `version: default-v4`. The spec dir has no `eval.md` override.

**Revision.** HEAD `8bde3c2`. `git diff 244eaf3 8bde3c2` touches only `specs/`, so the code judged
is `244eaf3`, the same revision QE and the security review judged (`revisions.qe` and
`revisions.security` in the trace).

**Precondition.** `forge-state.py --json --feature 20261205-workflow-as-code` reports:
- `closing_status: single`, closing task `T16`;
- `engineering 18/18`;
- `official_eval_ready: true`.

So this is the official eval under K6 option A.

**Conditional dimensions.**
- `design_fidelity` is N/A: there is no `design.md`.
- `ui_craft` applies: `site/index.html` is in the diff.
- The total is normalised over 110 weight points.

**Evidence I ran myself.** Everything was read-only. The scratch copies were temp dirs inside the worktree and have been deleted; `git status` is clean apart from this file.
- `workflow.test.py`: 992 passed, 0 failed.
- `workflow-compat.test.py`: 164 passed.
- `workflow-prose.test.py`: 85 passed.
- `forge-state.test.py`: 264 passed.
- `codex-plugin.test.py`: 25 passed.
- `harness-runtime.test.py`: 90 passed. `harness-contract.test.py`: 51 passed.
- `check-docs.py`: consistent.
- `workflow.py validate`: exit 0, 35 rules.
- `workflow-sync.py check`: all ok.
- `slop-check --diff-base origin/main`: "no signs in 1 file(s)".
- `compile --all`, run twice: byte-identical to each other and to the committed `compiled/`.
- A plugin copy without `agents/`:
  - `validate` exits 3;
  - `compile` exits 3, says "refusing to compile", and writes nothing;
  - `render` exits 0, and its first line is "INCOMPLETE … NOT execution-ready".
- 31 hand mutants of my own: 20 on `workflow.py`, 11 on `forge-state.py`. 25 were killed and 6 survived (1 of them equivalent on POSIX). Details under Test quality.
- 9 adversarial definition and catalogue edits through `validate`.
- `forge-state` over every spec in the repo, to check how the K6 closing-task detection behaves on real task lists.
- I did not re-run the full `scripts/check-all.sh`. The decisions log reports it green at `244eaf3` when run alone, but quotes no log, so that claim has no evidence I could check.

| Dimension | Weight | Score (/5) | Floor | Weighted | Evidence |
|---|---|---|---|---|---|
| AC satisfaction | 35 | 5 | 4 | 35.0 | See "AC evidence" below the table. Every AC has a passing test and behaviour I observed. The gaps eval 1 found are now tested. |
| Spec fidelity | 20 | 3 | 3 | 12.0 | Every maintainer constraint is honoured in code. The governing documents were not reconciled with the post-eval-1 amendments. The K6 rule for spotting the closing task is enforced by `forge-state.py` but never stated in `/wellforge:tasks`, which writes that task. The Groma rescan committed 16 unrelated components that nobody curated. See Findings. |
| Test quality | 20 | 4 | 3 | 16.0 | Strong structure: one exact-message fixture per rule, 24 `invalid-more` cases, 9 coordinated security-invariant edits, a K6 regression set (lifecycle, 11 malformed shapes, symlink escape, done gate), and capability pins including a synthetic `disallowedTools` agent. No `mutation.json` exists (Python, not Vitest), so the mutation evidence is my own: 25 of 31 mutants killed; 4 real survivors are edge cases of AC-named rules (Findings). |
| Code quality | 15 | 4 | 3 | 12.0 | Stdlib only. Exit-code contract 0/1/2/3, never a false 0. `LoadError` limits. Trusted invariants are small and documented (`workflow.py:1004-1026`). The K6 closing-task detection fails closed (`forge-state.py:149-260`). Nits: the private `S._type_name` is still used (`workflow.py:473`); `agent_capabilities` treats `tools: []` as every tool (pinned by a test); the shipped validator does not hold `limits` against a coordinated catalogue edit (the compat suite does). |
| UI craft | 10 | 5 | 2 | 10.0 | The `site/index.html` diff is copy only: the spike Coverage cell becomes "Not run" (gap G1), plus two sentences on the floor and the CVE audit. slop-check found no signs. |
| Trajectory | 10 | 4 | 2 | 8.0 | See "Trajectory evidence" below the table. Correct order, QE and the security review on one final `REV`, the extension recorded with provenance. Gaps: the main loop decided on its own that the e72cc19 fix fell inside the one authorized round, and the plan/ADR amendments were skipped (Findings). |
| Design fidelity | 15 | N/A | 3 | — | No `design.md`. |
| **Total** | | | | **93.0 / 110 = 84.5/100** | |

**Verdict: PASS.** 84.5 is at or above `pass_score` 80, and every applicable dimension is at or
above its floor. Spec fidelity sits exactly on its floor (3).

### AC evidence

- **AC-1.1 to AC-1.6.** The three definitions and the catalogue validate. `policy` is separate from `outcomes`. Verdicts carry `evidence.revision` and `invalidated_by`. The harness-token fixture plus a negative valid fixture ("token inside a longer word") cover harness independence.
- **AC-2.1 to AC-2.5.** 35 rules, one exact-message fixture each. My probes confirmed the rejections: the production security verdict made `advisory` → `policy-vs-done-gate`; the security-review stage dropped → `tier-drops`; both multi-role self-review and a duplicate verification id are rejected.
- **AC-3.1 to AC-3.4.** Goldens and the drift check (I ran `workflow-sync.py check`). `mode-evidence.json` holds gaps G1–G7 in PLAN.md.
- **AC-4.1 to AC-4.3.** The compat suite passes. The codex and harness suites are green.
- **AC-5.1 and AC-5.2.**
  - The K pins pass (85).
  - The 2.79.0 migration lists only K4 and K6, with a corrected rationale.
  - Observable K6 behaviour: this feature's own `official_eval_ready` is true with T16 open, while `done_gate.failing` names "1 of 19 tasks unchecked".
- **AC-6.1 to AC-6.6.** Determinism, exit-3 refusal and `render` NOT execution-ready, all observed by me.

### Trajectory evidence

Trace `.forge/runs/2026-12-05T1200Z-implement-20261205.json`:
- Gates: spec and plan, both by the maintainer.
- Agents in order: scout → architect → adr-writer → backend-dev ×4 → devops → owasp → QE.
- Fix round 1 → owasp re-review → QE. Fix round 2 → QE. Eval 1 FAIL.
- Extension round 3: devops T14, then backend-dev T17–T19.
- Final owasp at `8a5470b`: REVIEW REQUIRED. The QE run in flight was stopped. The fix landed in `e72cc19`.
- owasp PASS and QE PASS, both at `244eaf3`.
- `revisions.qe` = `revisions.security` = `244eaf3`.
- `fix_rounds` = `{used 2, cap 2, extensions[round 3, granted_by maintainer, provenance, scope]}`.
- `eval_history` holds attempt 1.

## Findings

### Spec fidelity (3, at the floor): the code matches the amendments, the documents do not

1. **`plan.md` was never amended after the post-eval-1 decisions.** Its git log ends at `a18adb7`, which is before eval 1. So the approved plan still prescribes the rejected behaviour:
   - plan.md:721-731: "K6 — the official eval needs every task checked".
   - plan.md:756-783 embeds the old migration text: "an earlier report could never close the feature". The maintainer called this rationale wrong.
   - plan.md:466-495 still pins Groma at 0.6.6.
   - plan.md ADR candidate 7 keeps the wrong rationale.

   The repo's own drift rule (decisions.md header: "amend the spec/plan and re-sync tasks") was applied to spec and tasks only.
2. **The floor ADR contradicts T19.**
   - `docs/adr/20261205-check-catalogue-floor-vs-workflow-checks.md:53-59` still rejects "Option D — Rules hard-coded in the validator".
   - Its Consequences say a relaxation of the secret scan or CVE audit "requires a catalogue edit".
   - After T19 (`workflow.py:1004-1026`, `SECURITY_FLOOR_CHECK`/`CVE_AUDIT_CHECK`), such a relaxation requires a code change.

   The maintainer authorized the invariant. The decision record was not updated to say so.
3. **The tasks command is never told the K6 rule for spotting the closing task.**
   - `forge-state.py:149-260` recognises a task as the closing task only if its `refs:` are exactly `all ACs` and every `touch:` path is confined to `specs/<slug>/`.
   - `commands/tasks.md:56`, the step that writes that task, still says only `Include the closing task: "all gates green, spec status → done"`, and its generic rule encourages touch globs.
   - Run over the repo's real task lists, forge-state finds:
     - a single closing task in 3 specs: `pilot-release-readiness` T13, `harness-capability-contract` T10, and this one;
     - none in 3 older specs;
     - a "malformed" closing task in 2 specs. `guard-degraded-mode` T8 is genuinely a closing task, but its `touch:` includes `.forge/runs/*`. `guard-followups` T6 is correctly rejected, because it also does docs work.
   - So a closing task written by the standard flow can still fall back to "exempts nothing", which brings the deadlock back. It fails closed and states its reason, so a person can recover.
   - The ADR's own "producer and consumer" failure shape describes exactly this gap.
4. **The Groma rescan committed unrelated material.** It committed 16 uncurated components and 2 containers unrelated to WF-006, for example `groma/systems/wellforge/components/{adapter,schema,errors,report}.md`. They have generic titles and sit unplaced under the system root. The decisions log records and flags this. Still, the constraint said to stop and report if the upgrade needed substantial unrelated changes, and committing raw tool output is unrequested scope.
5. **Stale wording in PLAN.md.**
   - docs/plans/PLAN.md:987-988: "K6 keeps the official eval at 'every task checked'".
   - The T9–T11 bullet: "K6 (the official eval needs every task checked)".

*What raises this to 4:* amend plan.md (K6, the migration text, ADR candidates 6 and 7, the Groma pin) and the floor ADR (Option D / Consequences). Add the closing-task shape to `commands/tasks.md:56`: `refs: all ACs`, and `touch:` confined to `specs/<slug>/`.

### Test quality (4): my own mutants that survived both suites

| Mutant | Gap |
|---|---|
| `workflow.py` self-review: compare only `s["roles"][:1]` | AC-2.3. Both self-review fixtures replace `roles/0`. A review stage `["owasp-reviewer","backend-dev"]` is rejected by the code (I probed it), but no test pins it. |
| `workflow.py` duplicate **verification** id branch off | AC-2.2 table rule. The decisions log (T3) claims that "duplicate-id covers verification … ids". The code does reject it (probed), but no fixture tests it. |
| `workflow.py` revision-mismatch: drop the `sb in _reach(deps, sa)` direction | AC-1.5. Only one declaration order of sequential verdicts is tested, so a false positive in the other order would go unnoticed. |
| `workflow.py` unknown-artifact on `human_gates[].artifact` off | AC-1.3. Only `sets.artifact` is tested. `tier-drops` covers the canonical gates. |
| `forge-state.py` `touch:` lines no longer need indentation | Fails closed only: an extra path can only make the task malformed. |
| `forge-state.py` backslash rejection removed | Equivalent on POSIX. |

Killed (25):
- `mode-below-rule` spike boundary;
- `floor-missing` with no verification;
- `tier-drops`: blocking→unmodelled, the gate-artifact branch, and the catalogue raise-only rule;
- `policy-vs-done-gate`, both directions;
- `revision-anchor`;
- both security-invariant halves;
- `capability-beyond-agent`, `role-cannot-write`, `disallowedTools`;
- the restated-value thresholds; `unknown-status`; the debug limit;
- for K6: the `->` arrow, an empty touch, "only the closing task", last-touch-wins, the prefix slash, duplicates, case, unanchored refs, and realpath of a glob.

The K6 exemption and the T19 invariants (the security-relevant code) killed every non-equivalent mutant I tried.

The prose pins check fixed phrases, which is brittle but as planned. The per-agent capability check `src.agents[name] == caps(fm)` compares the derivation with itself. Only `scout` and `owasp-reviewer` have independent pins; the plan also listed product-owner and designer.

### Code quality (4)

- The code is clean and fails closed.
- Carried over from eval 1: the private `S._type_name` (`workflow.py:473`).
- `tools: []` grants every capability, a fail-open choice that a test pins.
- `_touch_paths` splits on commas, so a path containing a comma makes the task malformed (fails closed).
- A coordinated edit of `limits.fix_round_cap_max` together with the definitions' caps passes the shipped `validate` (I probed it: exit 0). `workflow-compat.test.py:1090-1105` catches it in the repo. The spec asked only for security invariants.

### Trajectory (4): the scope of the extension was decided by the main loop

- The maintainer granted "exactly one additional fix round … If it fails, no further rounds are authorized".
- The final security review at `8a5470b` returned REVIEW REQUIRED, with a medium finding in the K6 exemption.
- By this feature's own rule ("a fix round triggered by a QE or security finding"), fixing it is a remediation round.
- The main loop decided (decisions.md, "Final verification at 8a5470b") that the fix fell inside round 3's scope ("the K6 lifecycle correction", "final verification"). It did not put that to the maintainer.
- The reading is defensible: the defect is in the round's own deliverable, it was found before any eval, it was recorded (`cf03b1c`) before it was fixed (`e72cc19`), and every verification was re-run. But it was self-adjudicated. The maintainer should confirm it when accepting this result.
- Minor:
  - The decisions log says "log tails quoted here" for the two check-all runs at `244eaf3`, but quotes none.
  - Both concurrent-run artefacts are explained, not evidenced.

### Resolved since eval 1 (verified)

- **K6 deadlock.** Resolved by option A, with the done gate unchanged.
- **K6 rationale.** Corrected in the ADR and in PLUGIN-MIGRATIONS 2.79.0.
- **12 surviving mutants and the two missing planned tests.** Added: `invalid-more/` cases, capability pins, and the goal-type case in the catalogue.
- **Catalogue edits that weaken security.** Now rejected by `validate` itself: the secret scan is held in the floor and blocking from spike, and the CVE audit is blocking from spike, not in the floor.
- **Groma.** Pinned at 0.8.0 and the WF-006 components mapped through the tool.
- **Run trace.** `revisions` and the `fix_rounds` object are complete.
- **Final revision verified.** The security review re-ran on the final revision.

## Recommended next step

PASS. The spec may move to `done` once T16 is ticked and `/wellforge:done` passes its gate.

Before or with the close, these should be filed as follow-ups. None blocks the gate.
1. Amend `plan.md` and the floor ADR to match the post-eval-1 amendments.
2. Teach `commands/tasks.md:56` the closing-task shape (`refs: all ACs`, `touch:` only under `specs/<slug>/`).
3. Add the four edge-case fixtures listed above: a multi-role review stage, a duplicate verification id, sequential verdicts in reversed declaration order, and an unknown gate artifact.
4. Ask the maintainer to confirm that the `e72cc19` fix counts as part of the authorized round 3.
5. Decide whether to keep or remove the 16 uncurated Groma components.
