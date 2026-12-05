## QE re-verification verdict: PASS        (measured at 288be4a; fix round 2 c8bebf9; the report commit adds only this file)

Production tier, full mode, quick re-verification after fix round 2. No test or production file changed by this pass. Earlier verdicts follow unchanged below.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| workflow.test.py | 0 failed | 801 passed (was 785) | pass |
| workflow-compat.test.py | 0 failed | 161 passed | pass |
| workflow-prose.test.py | 0 failed | 66 passed (was 64) | pass |
| forge-state.test.py | 0 failed | 143 passed | pass |
| codex-plugin.test.py | 0 failed | 25 passed | pass |
| harness-runtime.test.py | 0 failed | 90 passed | pass |
| Adapter smoke (codex, copilot, opencode) | all assertions | 7/7, 6/6, 6/6 | pass |
| Hook suites post-spec-guard / stop-verify | 0 failed | 151 / 66 passed | pass |
| workflow.py validate | exit 0 | 3 definitions + catalogue satisfy 35 rules | pass |
| workflow-sync.py check | exit 0 | rc 0 | pass |
| check-docs.py | exit 0 | consistent, version 2.78.1 in sync | pass |
| Emptied catalogue tier_human_gates rejected by validate | rejected | mvp emptied: tier-drops, 1 rejection (previously exit 0) | pass |
| invalid/ fixtures | one per rule | 35 files for 35 rules; variants in invalid-more/ (9, incl. 4 new catalogue tier-drops) | pass |
| Behaviour changes | only K4 (refined), K6 | migrations list K4 and K6 only; K4 carries re-verify rule; promote.md has the Re-verify section | pass |
| Codex package vs fresh generator | identical | generate.py --package to temp dir, diff -r empty | pass |
| gates/, scripts/wellforge, groma/ vs origin/main | empty | 0 lines | pass |
| /Users/ paths in diff since 616f50d (excluding this report) | none | 0 | pass |
| Full check-all | not run (caller's) | not run | n/a |

Own mutations (restored; tree clean afterwards):
- catalogue tier_human_gates.mvp emptied: validate rejects (tier-drops, spec-approval missing). Closes the gap noted last pass.
- catalogue tier_human_gates.production minus plan-approval: validate rejects (tier-drops, plan-approval missing).

Defects: none. Environment faults: none. owasp-reviewer: not needed for this round (no input handling change).

---

## QE re-verification verdict: PASS        (measured at f17b5a5; security fix round cf892e9; the report commit adds only this file)

Production tier, full mode, quick re-verification after the security fix round. No test or production file changed by this pass. The earlier verdict (616f50d) follows unchanged below.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| workflow.test.py | 0 failed | 785 passed (was 753) | ✓ |
| workflow-compat.test.py | 0 failed | 161 passed (was 158) | ✓ |
| workflow-prose.test.py | 0 failed | 64 passed (was 58) | ✓ |
| forge-state.test.py | 0 failed | 143 passed | ✓ |
| codex-plugin.test.py | 0 failed | 25 passed | ✓ |
| harness-runtime.test.py | 0 failed | 90 passed | ✓ |
| Adapter smoke (codex, copilot, opencode) | all assertions | 7/7, 6/6, 6/6 | ✓ |
| Hook suites post-spec-guard / stop-verify | 0 failed | 151 / 66 passed | ✓ |
| workflow.py validate | exit 0 | 3 definitions + catalogue satisfy 35 rules | ✓ |
| workflow-sync.py check | exit 0 | rc 0 | ✓ |
| check-docs.py | exit 0 | consistent, version 2.78.1 in sync | ✓ |
| invalid/ fixtures | exactly one per rule | 35 rules, 35 fixtures; the extra cases live in invalid-more/ (5) | ✓ |
| Re-verify-after-fix-round rule | in implement, orchestrate, promote, pinned | present in all three commands; pinned by the K4 prose test | ✓ |
| tier_human_gates enforced | per-tier gates canonical | catalogue.json canon read by workflow.py (tier-drops) and compared with prose in compat; 4 new tier-drops fixtures | ✓ |
| Behaviour changes | only K4 (refined) and K6 | PLUGIN-MIGRATIONS 2.79.0 lists K4 and K6 only; K4 bullet carries the re-verify rule; Codex copy identical | ✓ |
| gates/, scripts/wellforge, groma/ vs origin/main | empty | 0 lines | ✓ |
| Codex package vs fresh generator | identical | `generate.py --package` into temp dir, diff -r empty | ✓ |
| Privacy (/Users/ paths in the diff since 616f50d) | none | none (only the earlier report's own table row) | ✓ |
| Full check-all | not run (caller's) | not run | n/a |

Mutations (restored with git checkout; tree clean afterwards):
- promote.md "Re-verify after a fix round" renamed: workflow-prose fails "K4: the repository passes its pin" (63 passed, 1 failed).
- catalogue `tier_human_gates.mvp` emptied: workflow.py validate still exits 0 (the check is skipped when the canon is an empty list), but workflow-compat fails (goldens and the tier-table gate counts). Caught by the compat layer, not by validate alone.

Defects: none.
Observation (not a defect): an emptied tier_human_gates list disables the direct tier-drops check in `validate`; the compat suite is the backstop. The follow-up noted in decisions.md (rigor-tiers "Routing a QE FAIL" not yet pointing at the re-verify rule) is unchanged.
Environment faults: none. Blocked: none. owasp-reviewer: already run on this round; no new surface.

---

## QE verdict: PASS        (measured at 616f50d; the report commit adds only this file)

Production tier, full mode. No test or production file was changed by this pass.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| AC coverage (AC-1.1 to AC-6.6, plan mapping) | 100% | every AC has an executed covering test or probe | ✓ |
| workflow.test.py | 0 failed | 753 passed | ✓ |
| workflow-compat.test.py | 0 failed | 158 passed | ✓ |
| workflow-prose.test.py | 0 failed | 58 passed | ✓ |
| forge-state.test.py | 0 failed | 143 passed | ✓ |
| codex-plugin.test.py | 0 failed | 25 passed | ✓ |
| harness-runtime.test.py | 0 failed | 90 passed | ✓ |
| Adapter smoke (codex, copilot, opencode) | all assertions | 7/7, 6/6, 6/6 | ✓ |
| workflow.py validate | exit 0 | 3 definitions + catalogue satisfy 35 rules | ✓ |
| workflow-sync.py check | exit 0 | 10 derived artifacts ok | ✓ |
| check-docs.py | exit 0 | consistent | ✓ |
| Hook suites post-spec-guard / stop-verify | 0 failed | 151 / 66 passed | ✓ |
| Invalid fixtures == rules | one per rule | 35 rules, 35 fixtures, symmetric diff empty | ✓ |
| Compile determinism | byte-identical | two runs and committed plans identical | ✓ |
| Compile refusal | exit 1/3, nothing written | bogus key: rc 1; agents/ removed: rc 3; no output dir | ✓ |
| Compile without commands/ skills/ | identical plan | byte-identical to committed | ✓ |
| gates/, scripts/wellforge, groma/ diff | empty | 0 lines | ✓ |
| Codex package via generator | identical | regenerate to temp dir: diff -r empty, marketplace identical | ✓ |
| Privacy (/Users/ paths, emails in diff) | none | none | ✓ |
| Mutation spot-check | each must fail | 4/4 caught (below) | ✓ |
| Full check-all | not run (caller runs it) | not run | n/a |

Mutations (each restored with git checkout; tree clean afterwards):
- mvp `cve-audit` set to advisory: validate rc 1, `mode-below-rule` names the rule.
- eval.md "every" replaced by "all or nearly all" (K6): prose test rc 1.
- promote.md "in parallel" replaced (K4): prose test rc 1.
- compiled mvp plan hash tampered: `workflow-sync.py check` rc 1, DRIFT reported.

Per-AC: AC-1.1 to AC-1.6, AC-2.1 to AC-2.5, AC-3.1 to AC-3.4, AC-4.1 to AC-4.3, AC-5.1, AC-5.2
and AC-6.1 to AC-6.6 all pass, each through the rows in plan.md "Test strategy".

Maintainer requirements checked:
- Goldens exist for spike, mvp and production, and the sync check confirms them.
- Outcome and policy are separate (`policy-missing`, `policy-kind`, `policy-vs-done-gate` fixtures).
- Evidence carries `revision` and `invalidated_by`; QE and security share one revision (`revision-mismatch`, `revision-anchor`).
- K6 is confined to eval.md and the diagnostic eval is deferred to WF-011 (the only "diagnostic" text is that deferral). K7-A is pinned in forge-state: mvp ignores the security verdict.
- CVE audit stays blocking at spike, mvp and production, and an mvp advisory edit is rejected.
- `unmodelled` is a mode distinct from advisory, backed by evidence or a gap id (G1 to G7 in PLAN.md).
- The validator copy is generated, with a drift check.
- PLUGIN-MIGRATIONS 2.79.0 lists only K4 and K6, each with reason and "To keep the old behaviour".

Defects: none.

Blocked: none for the verdict. T14 (Groma map) is blocked by the environment (groma.md 0.6.6 pin
cannot read the 0.8.0 map). No AC depends on it: `groma/` is untouched and the fallback is
recorded in PLAN.md. It is an open follow-up for the owner, not a defect of this feature.

Environment faults: none. Note the task text named "three adapter smoke tests"; the harness
accepts codex, copilot and opencode (claude-code and gemini-cli are not choices), so those three ran.

Observations (not defects): `workflow.py render` on an incomplete environment puts the
"INCOMPLETE ... NOT execution-ready" notice on its first line, as AC-6.4 requires.

Tests added: none. owasp-reviewer: recommended, light touch. The change adds no auth, upload or
network surface, but it adds a new script that reads and writes files (`workflow.py`, `--out`) and
modifies security-review ordering (K4).
