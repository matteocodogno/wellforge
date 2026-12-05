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
