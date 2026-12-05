## QE round-5 verdict: PASS        (measured at e0cc1e1; tree clean, nothing committed, only this file written)

Production tier, full mode. Scope: the round-5 closing-task contract (T20, T21) plus the targeted suites. The full `check-all.sh` (rc=0 at e0cc1e1) was the caller's and was not re-run. Earlier sections follow unchanged below. Every check below executed here; no blocked rows.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| forge-state.test.py | 0 failed | 303 passed (was 264 at 244eaf3) | pass |
| workflow-prose.test.py | 0 failed | 92 passed (was 85) | pass |
| workflow-compat.test.py | 0 failed | 164 passed | pass |
| workflow.test.py | 0 failed | 992 passed | pass |
| codex-plugin.test.py | 0 failed | 25 passed | pass |
| harness-runtime / harness-contract | 0 failed | 90 / 51 passed | pass |
| Adapter smoke codex / copilot / opencode | all | 7/7, 6/6, 6/6 | pass |
| post-spec-guard / stop-verify hook suites | 0 failed | 151 / 66 passed (stop-verify: 1 SKIP, no timeout/gtimeout on this host, as before) | pass |
| workflow.py validate | exit 0 | 3 definitions + catalogue satisfy all 35 rules | pass |
| workflow-sync.py check | exit 0 | all 10 targets ok | pass |
| check-docs.py | exit 0 | consistent, version 2.78.1 in sync | pass |
| Closing-task format documented unambiguously (commands/tasks.md, skills/spec-driven/SKILL.md) | one canonical shape, accepted by forge-state | one fenced example each (title phrase, `refs: all ACs`, `deps:`, `touch: specs/<id>-<slug>/*`), forbidden paths named, fail-closed reason explained; both examples classed `single`, `official_eval_ready` true | pass |
| Producer-consumer contract test present | extracts docs, runs forge-state | present in forge-state.test.py; extracts exactly one example per doc, plus `->`, ticked, wrapped-in-markdown and 3 negative variants | pass |
| Contract test mutation sensitivity (my own mutations, files restored byte-identical, tree clean) | killed | (a) commands/tasks.md example `refs: all ACs` -> `AC-1, AC-2`: 6 failures; (b) spec-driven SKILL.md example `touch` widened with `.forge/runs/*`: 5 failures | pass |
| guard-degraded-mode T8 | malformed with actionable reason; canonical rewrite accepted | real `specs/20261202-guard-degraded-mode` T8 (touches `.forge/runs/*`): `malformed`, reason names T8, `'.forge/runs/*'`, `specs/<dir>/`, canonical form, `/wellforge:tasks`; rewritten to canonical: `single` | pass |
| Fail-closed not weakened, exemption not broadened | forge-state diff 244eaf3..e0cc1e1 is reason text only | diff read: only `closing_reason` strings changed; conditions (`_ALL_ACS`, empty paths, `_confined`) identical (`all()` split into a `bad` list, same truth table); same `(None, "malformed", ...)` returns; no status/exemption change | pass |
| plan.md and the two ADRs reflect final implementation, history preserved | dated amendments, no deletions | plan.md: additions only (0 removed lines); ADRs: only the `Status:` line changed (extended with "amended ... round 5"), body added as dated "Amendment" sections; K6 option A, Groma 0.8.0, T19 invariant, corrected K6 rationale all present; both eval reports and decisions history intact | pass |
| PLUGIN-MIGRATIONS 2.79.0 behaviour bullets | only K4 and K6 | exactly two bullets (K4, K6); round 5 only extended the K6 bullet with the how-to-fix text | pass |
| Deferred follow-ups not implemented | none | diff 244eaf3..e0cc1e1 touches no `workflow.py`, `mise.toml`, `groma/`, hooks, gates/ (hooks/gates/scripts/wellforge diff = 0 lines); nothing on mutation gaps, Groma curation, code nits, WF-010, WF-008 | pass |
| forge-state on this feature | closing T16 single, official_eval_ready true | closing T16 "single", engineering 20/20, total 20/21, `official_eval_ready: true`, no drift, no problems | pass |
| Codex package vs fresh generator (temp dir inside worktree, outside the package, `diff -r`, deleted) | identical | package and `.agents/plugins/marketplace.json` identical | pass |
| Spec ACs | 27/27 | AC-1.1..1.6, 2.1..2.5, 3.1..3.4, 4.1..4.3, 5.1, 5.2, 6.1..6.6 each covered by an executed suite (below) | pass |

Per-AC: AC-1.1..1.6 and AC-2.1..2.5 (schema, definitions, outcome/policy, evidence, harness independence, the 35 rules with one fixture each, the T19 catalogue-edit negatives): workflow.test (992) + workflow-compat (164) + `validate`, pass. AC-3.1/3.3 (generated blocks, goldens): `workflow-sync.py check`, pass. AC-3.2 (fixtures per rule): workflow.test, pass. AC-3.4 (mode evidence and gaps): workflow-compat, pass. AC-4.1/4.2 (post-spec-guard per tier, done_gate, enums, shipping lists): workflow-compat + hook suites, pass. AC-4.3 (adapters ship the validator and plans): codex-plugin, three smoke tests, generator-diff, pass. AC-5.1/5.2 (K1..K9 settled with pins; migration entry, K4 and K6 only): workflow-prose (92) + forge-state (303), pass; the round-5 K6 pins and contract are the new part. AC-6.1..6.6 (compile, plan hash, refusal, no Markdown read, nothing executes): workflow.test, pass.

Defects: none (new since the fix: none; missed earlier: none).
Environment faults: none. The codex-plugin drift test was run with no writes under `wellforge-codex-plugin/`; `PYTHONDONTWRITEBYTECODE=1` throughout; `git status` clean at the end.
Blocked: none.

Observations for the caller (not defects, no code owner):
1. The done gate does not pass yet, and that is expected: `forge-state` reports `1 of 21 tasks unchecked` (T16, the closing task) and `eval is stale: eval-report.md (16:09:39Z) predates the last code change (17:19:57Z)`. Round 5 changed `forge-state.py`, `commands/tasks.md` and the skill, so the on-disk PASS 84.5 report (measured at code 244eaf3) is stale by the gate's own rule. Owner: main loop. It needs a fresh official `/wellforge:eval` at the commit you hand over (`official_eval_ready` is true, so it will be accepted), then `/wellforge:done`. Recorded QE/security verdicts in the run trace should also be refreshed for the final revision, since this verdict covers e0cc1e1.
2. owasp-reviewer: not recommended. Round 5 changed documentation, tests and error-message strings only (the reason text interpolates a path read from the user's own tasks.md into a local diagnostic, no new input handling or dependency).
3. The T20 migration note keeps the 2.79.0 heading while the plugin is 2.78.1 (as decided in decisions.md); consistent with check-docs.

Tests added by me: none (the round-5 coverage was already complete and mutation-sensitive). Mutations were applied to working-tree copies and reverted byte-for-byte (cmp verified), tree clean at e0cc1e1.

---

## QE final verdict: PASS        (measured at 244eaf3; clean tree, nothing committed or changed except this report)

Production tier, full mode, targeted suites only (the full `check-all.sh` was the caller's). Earlier sections follow unchanged below.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| workflow.test.py | 0 failed | 992 passed | pass |
| workflow-compat.test.py | 0 failed | 164 passed | pass |
| workflow-prose.test.py | 0 failed | 85 passed | pass |
| forge-state.test.py | 0 failed | 264 passed | pass |
| codex-plugin.test.py | 0 failed | 25 passed | pass |
| harness-runtime.test.py / harness-contract.test.py | 0 failed | 90 / 51 passed | pass |
| Adapter smoke codex / copilot / opencode | all | 7/7, 6/6, 6/6 | pass |
| post-spec-guard / stop-verify hook suites | 0 failed | 151 / 66 passed | pass |
| workflow.py validate | exit 0 | 3 definitions + catalogue satisfy 35 rules | pass |
| workflow-sync.py check | exit 0 | all blocks, goldens, plans, validator copy ok | pass |
| check-docs.py (wellforge-plugin/scripts) | exit 0 | consistent, version 2.78.1 in sync | pass |
| Groma (`mise run groma -- view --plain`, pin 0.8.0) | WF-006 components present | workflow-validator, schema-subset-copy, workflow-sync, workflow-definitions, workflow-compiled-plans present with parents; forge-state still resolves | pass |
| forge-state --json for this feature | closing T16 single, official_eval_ready true | closing T16 "single", engineering 18/18, official_eval_ready true | pass |
| Codex package vs fresh generator (temp dir in worktree, diff -r, deleted) | identical | package and marketplace.json identical | pass |
| gates/, scripts/wellforge vs origin/main | empty | empty diff | pass |
| /Users/ paths in the diff vs origin/main | none | only prior rows of this report file | pass |
| Behaviour changes (PLUGIN-MIGRATIONS 2.79.0) | only K4 (refined), K6 | two bullets: K4, K6 | pass |
| No weakened enforcement | none | hooks diff empty; done_gate()/GATE_CONDITIONS untouched (forge-state diff removes one line, a tasks-block literal); prose edits only reword the CVE audit from "floor" to "workflow check" while keeping it blocking (spike STOP, mvp QE) | pass |

Per-AC (each covered by an executed suite above): AC-1.1..1.6 (schema, definitions, canonical-source references, outcome/policy split, revision evidence, harness-independence: workflow.test + compat) pass; AC-2.1..2.5 (35 rules, one fixture each, plus invalid-more and the T19 catalogue-edit negatives) pass; AC-3.1..3.4 (goldens, drift checks, mode evidence) pass; AC-4.1..4.3 (compat, adapters regenerated, adapter/codex/hook suites green) pass; AC-5.1/5.2 (K1-K7, K9 pins; migrations only K4 and K6) pass; AC-6.1..6.6 (compile determinism, refusal on exit 1/3, no Markdown read, nothing executes) pass.

K6 regression set (forge-state.test.py 264): standard lifecycle without cycle, open engineering task blocks the official eval, open closing task allows it, done gate rejects an open closing task, malformed/duplicate/ambiguous closing tasks exempt nothing (including the e72cc19 cases: un-backticked and multi-line touch, anchored refs, symlink escape), promote flow: all passing at 244eaf3.

My own mutations (restored with git checkout; tree verified clean, HEAD 244eaf3 afterwards):
- forge-state `_touch_paths` ignores un-backticked paths: killed (10 failures)
- forge-state symlink/realpath confinement off: killed (3)
- forge-state duplicate closing tasks exempt: killed (6)
- forge-state `refs` regex trailing anchor removed: killed (4); swapping `match` for `search` survived, but the regex starts with `^`, so that mutant is equivalent
- workflow.py secret-scan-in-floor invariant off: killed (9); blocking_from invariant off (secret scan and CVE audit relaxation): killed (25); invariant call removed entirely: killed (43)
These confirm the decisions.md claims for the e72cc19 guards and the T19 invariants. I did not independently re-run the 32 T18 workflow.py mutants (only the three invariant ones above).

Defects: none. Environment faults: none. Blocked: none. Not run by me, by instruction: the full `scripts/check-all.sh`, which the caller owns. The recommendation to run an owasp-reviewer pass again is not needed (the e72cc19 hardening was reviewed in the main loop; no new input-handling code since).

Observations (not defects): the spec status is still `approved` and the eval-report.md on disk is the FAIL 72.7 one (done gate failing: 1 task unchecked, eval FAIL and stale), as expected before the closing task; a fresh official eval is the remaining step.

---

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


---

## QE re-verification, 2026-12-05: CI correction 6b7fcaf (test-only)

## QE verdict: FAIL        (measured at 6b7fcaf)
| Check | Threshold | Actual | Result |
|---|---|---|---|
| Diff since e0cc1e1 outside specs/.forge | only the test file | only `wellforge-plugin/scripts/tests/workflow.test.py` (+23/-3) | ✓ |
| workflow.test.py (macOS, Python 3.13) | 0 failed | 993 passed, 0 failed | ✓ |
| forge-state.test.py | 0 failed | 303 passed, 0 failed | ✓ |
| scripts/tests/workflow-compat.test.py | 0 failed | 164 passed, 0 failed | ✓ |
| scripts/tests/workflow-prose.test.py | 0 failed | 92 passed, 0 failed | ✓ |
| `mise run check` | rc 0 | log /tmp/wf006-check2.log: rc=0 rev=6b7fcaf, 2 skipped (not re-run, as instructed) | ✓ |
| Mutation: drop `except RecursionError` in `_read_json` | test fails | 990 passed, 3 failed (no traceback on deep file, compile case, "forced RecursionError: did not escape the loader"); file restored | ✓ |
| CI path: 50-deep `[[...]]` mvp.json, CLI | refused, no traceback, compile stdout empty | validate rc=1, no traceback; compile rc=1, no traceback, but **stdout = 292 bytes (rejection report)** | ✗ |
| Test body on the CI path (same test with the deep file = 50-deep list, via exec, nothing written) | 0 failed | 992 passed, **1 failed**: "compile on deeply nested JSON: refused, nothing on stdout, no traceback" | ✗ |

Defects:
1. The compile assertion in 6b7fcaf still fails on the ubuntu path. Root cause: `check_true(... code in (1, 2) and o == "" ...)` requires empty stdout, but when the nested list parses and validation rejects it, `cmd_compile` (workflow.py, `except Invalid`) prints the rejection report and "refusing to compile: N rejection(s) (exit 1) — nothing written" to **stdout**. That is the intended behaviour, and line 536 of the same test asserts it. "Nothing on stdout" only holds on the loader-error path (exit 2, message on stderr). It passed here only because macOS takes the RecursionError path. Fix (owned by a dev agent, test-only): on exit 1 assert that stdout contains "refusing to compile" and no plan, and keep `o == ""` only for exit 2. Or assert that stdout holds no plan JSON. The two other CLI assertions (`validate`: exit in (1,2), no traceback) are correct on the CI path.
   Status: missed in the earlier fix. It was not visible on macOS.

Judgment on the weakened assertions: the exit 1-or-2 assertion loses no AC coverage. The refusal is still checked (non-zero, no traceback), and exit 2 for a deep-nesting loader error is pinned exactly by the forced-RecursionError spy case (LoadError with "nested too deeply"), which I mutation-checked. AC-6.4 (refuse invalid input) and the no-traceback robustness are covered on both builds. Exit 1 for the parsed-but-invalid case is covered by line 536. The remaining gap is only the stdout assertion above.

Blocked: none. Environment faults: none. Tests added: none. The tree was left as found (`git status`: only decisions.md modified, as before; workflow.py mutation restored, verified with `git diff --quiet`). I did not run the check on an ubuntu or C-decoder build. The CI path was simulated by feeding the same test a parseable 50-deep list. owasp-reviewer: not needed for this change.


---

## QE re-verification, 2026-12-05: CI correction 03148ad (test-only)

## QE verdict: PASS        (measured at 03148ad)
| Check | Threshold | Actual | Result |
|---|---|---|---|
| Diff e0cc1e1..03148ad outside specs/.forge | only the test file | only `wellforge-plugin/scripts/tests/workflow.test.py` (+26/-3) | ✓ |
| workflow.test.py (macOS, Python 3.13) | 0 failed | 993 passed, 0 failed | ✓ |
| forge-state.test.py | 0 failed | 303 passed, 0 failed | ✓ |
| scripts/tests/workflow-compat.test.py | 0 failed | 164 passed, 0 failed | ✓ |
| scripts/tests/workflow-prose.test.py | 0 failed | 92 passed, 0 failed | ✓ |
| CI-path simulation (same test, deep file = parseable 50-deep list, via exec, nothing written) | 0 failed | 993 passed, 0 failed (6b7fcaf: 992/1) | ✓ |
| Mutation: drop `except RecursionError` in `_read_json` | test fails | 990 passed, 3 failed (no traceback; compile refused; forced RecursionError did not escape); file restored, `git diff --quiet` clean | ✓ |
| `mise run check` | rc 0 | /tmp/wf006-check3.log: rc=0 rev=03148ad, 2 skipped (not re-run, as instructed) | ✓ |

Defects: none. The 6b7fcaf defect (compile stdout must be empty on exit 1) is fixed: exit 2 requires empty stdout, and exit 1 requires "refusing to compile" and no `"plan_sha256"` in stdout.
Blocked: none. Environment faults: none. Tests added: none. Not run by me on Linux or a C-decoder build. The coordinator's Linux run (python:3.14-slim) reports 993/0, and my simulation agrees.
Tree: only decisions.md and this file are modified. The workflow.py mutation is restored.
