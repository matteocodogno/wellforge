# QE report: Harness capability contract (WF-005)

## QE verdict (re-verification after fix round 3): PASS (full mode, rigor production; targeted suites)        (measured at 8407e13)

Scope: commit 48a4936 and the ADR/decisions commit 8407e13. Full `scripts/check-all.sh` not run, by instruction. No test code added (the fix round added the cases: contract 50 -> 51, conformance 52 -> 57, matrix 18 -> 19). eval-report.md, tasks.md, decisions.md left alone.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| harness-contract / runtime / conformance / matrix tests | all pass | 51/0, 90/0, 57/0, 19/0 | ok |
| adapter-agents, codex-plugin, codex-hooks, adapters-drift | all pass | 15/0, 25/0, 104/0, 18/0 | ok |
| smoke copilot / opencode / codex (`adapters/smoke-test.py --adapter`) | all assertions | 6/6, 6/6, 7/7 | ok |
| harness-contract.py validate / refs / matrix --check | exit 0 | 5 valid 0 invalid / exit 0 / exit 0 | ok |
| check-docs.py | consistent | consistent (23 commands, 27 skills, 2 MCP, 2.78.1) | ok |
| artifacts=() with artifacts native | fails or uncovered | R11 raises NotExercised without declared expected artifacts, fails on mismatch; suite test `an_adapter_that_drops_its_artifacts_is_caught` passes | ok |
| fake ignoring isolation | fails R9 | `r9_an_adapter_that_ignores_isolation_fails_and_is_not_covered` passes | ok |
| Copilot `skills` not a guarantee | no guarantee label | docs/HARNESS-CAPABILITIES.md:150 and adapters/copilot/README.md:67 read "partial, declared ... WellForge fallback (no guarantee)" | ok |
| Codex usage | unknown | `unknown / declared`, "Not established", with a settle condition (docs line 113) | ok |
| No `verified` value | 0 | 115 `declared`, 0 `"verification": "verified"` (copilot README: "0 of 23 values verified") | ok |
| check_stability conformance record | missing/false rejected | contract.py:222-227 requires `complete is True`; test stability_gate covers missing, false, bad shape; passes | ok |
| `ok` semantics | unchanged | `ok = failed == 0`, guarded by an invariant in report.py; basic-only probe still ok | ok |
| Mutation 1: R11 comparison replaced by `True` | a test fails | `mutant_an_adapter_that_drops_its_artifacts_is_caught` fails (56/1); restored | ok |
| Mutation 2: R9 comparison replaced by `True` | a test fails | `r9_an_adapter_that_ignores_isolation_fails_and_is_not_covered` and `r9_the_adapter_must_report_the_isolation_it_applied` fail; restored, suite 57/0, tree clean | ok |
| groma/, wellforge-codex-plugin/, gates/, scripts/wellforge vs origin/main | empty | empty | ok |
| /Users/ paths in the diff | none | none outside this report's own text describing the check | ok |

Defects: none. Environment faults: none. Blocked: none.
Notes: the task's smoke path is a single `adapters/smoke-test.py --adapter {copilot,opencode,codex}`, not per-adapter files. owasp-reviewer: no new pass needed.

---

## QE verdict (re-verification after the eval fix round): PASS (full mode, rigor production; targeted suites)        (measured at 6cb98ef)

Scope: commits 858bb9c, e1aed83, 4719256 and the ADR addendum 6cb98ef. Full `scripts/check-all.sh` not run, by instruction. No test code added (the fix round added the cases: contract 49 -> 50, conformance 46 -> 52, adapter-agents 14 -> 15). The uncommitted eval-report.md was left alone.

| Check | Threshold | Actual | Result |
|---|---|---|---|
| harness-contract.test.py | all pass | 50/0 | ok |
| harness-runtime.test.py | all pass | 90/0 | ok |
| harness-conformance.test.py | all pass | 52/0 | ok |
| harness-matrix.test.py | all pass | 18/0 | ok |
| adapter-agents.test.py | all pass | 15/0 | ok |
| codex-plugin.test.py | all pass | 25/0 | ok |
| codex-hooks.test.py | all pass | 104/0 | ok |
| adapters-drift.test.py | all pass | 18/0 | ok |
| smoke copilot / opencode / codex | all assertions | 6/6, 6/6, 7/7 | ok |
| harness-contract.py validate / refs / matrix --check | 0 invalid / exit 0 | 5 valid 0 invalid / exit 0 / exit 0 | ok |
| check-docs.py (wellforge-plugin/scripts) | consistent | consistent (23 commands, 27 skills, 2 MCP, 2.78.1 in sync) | ok |
| No value `verified` | 0 | all 115 `verification` fields are `declared` | ok |
| Level vs quote: Copilot hooks.block | matches | unsupported / provided_by none; quotes "No hook runtime" and the lefthook pre-commit row; refs pass | ok |
| Level vs quote: Codex usage | matches | partial / harness, no guarantees listed; quote "expect empty token fields until that is verified" | ok |
| Level vs quote: Claude Code subagents.parallel | matches | unknown, with a `settle` condition; quote only says parallelizable | ok |
| Level vs quote: Claude Code skills, tool_permissions | matches | native; quotes (1024-char loader limit; "Denying Edit therefore narrows the surface") support the reworded summaries, `tool_permissions` carries "not tested here" | ok |
| `complete` basic-only probe / full fake | false / true | false, lacking includes cancel, timeout, resume, tool_permissions (ok stays true); true with `lacking_coverage == ()` | ok |
| Mutation: `complete = True` always (report.py:73) | a test fails | 10+ conformance cases fail (the dependency invariant raises, plus the completeness cases); file restored, suite 52/0, tree clean | ok |
| `ok` semantics | unchanged | `ok` logic not touched in the diff; basic-only probe asserts `ok` true | ok |
| groma/, wellforge-codex-plugin/, gates/, scripts/wellforge vs origin/main | empty | empty | ok |
| /Users/ paths in the diff | none | none in code or docs; the 2 matches are earlier qe-report text describing this check | ok |

Defects: none. Environment faults: none. Blocked: none.
Notes (not defects): the eval's open item (README per-hook rule lets a check mark over `partial`) is recorded in decisions.md, not changed here. owasp-reviewer: no new pass needed (no auth, input or dependency change; honesty/wording and a report flag).

---

## QE verdict (re-verification after the security fix round): PASS (full mode, rigor production; targeted suites)        (measured at 7cb3da1)

Scope: commits 293fbea and 52fef36 (M1, M2, L1-L5). The full `scripts/check-all.sh` was not run, by instruction. No test code added: the fix round already added the cases (conformance 37 -> 46, runtime 88 -> 90).

| Check | Threshold | Actual | Result |
|---|---|---|---|
| harness-contract.test.py | all pass | 49/0 | ok |
| harness-runtime.test.py | all pass | 90/0 | ok |
| harness-conformance.test.py | all pass | 46/0 | ok |
| harness-matrix.test.py | all pass | 18/0 | ok |
| adapter-agents.test.py | all pass | 14/0 | ok |
| codex-plugin.test.py | all pass | 25/0 | ok |
| codex-hooks.test.py | all pass | 104/0 | ok |
| adapters-drift.test.py | all pass | 18/0 | ok |
| smoke copilot / opencode / codex | all assertions | 6/6, 6/6, 7/7 | ok |
| harness-contract.py validate | 0 invalid | 5 valid, 0 invalid | ok |
| harness-contract.py matrix --check | exit 0 | exit 0 (3 READMEs + HARNESS-CAPABILITIES.md) | ok |
| check-docs.py | consistent | consistent (23 commands, 27 skills, 2 MCP, 2.78.1 in sync) | ok |
| No value `verified` | 0 | all 115 `verification` fields in the 5 declarations are `declared` | ok |
| M1 wording vs hooks | matches code | claude-code `hooks.block` is scoped to "the PreToolUse guards (pre-bash-guard, pre-file-guard)"; in `wellforge-plugin/hooks/scripts` only `pre-bash-guard.sh` and `pre-file-guard.sh` call `wf_degraded` (plus the lib definition, and the Codex adapter's own `run-hook.sh`) | ok |
| R8 mutation (drop the `enforced_by` check) | a test fails | `_expect(by == {want})` neutered: 2 cases fail (`meta_a_harness_denial_stamped_wellforge_fails_r8`, `meta_a_wellforge_denial_stamped_harness_fails_r8`); file restored, suite back to 46/0, tree clean | ok |
| groma/, wellforge-codex-plugin/, gates/, scripts/wellforge vs origin/main | empty | empty | ok |
| /Users/ paths in the diff | none | none in code or docs; the one match is the previous report's own description of this check | ok |

Defects: none. Environment faults: none.
Blocked: none.
Security: the re-review already passed; no further owasp-reviewer pass recommended for this round.

---

# Earlier pass

## QE verdict: PASS (full mode, rigor production; targeted suites)        (measured at 4a352e9)

Scope note: the full `scripts/check-all.sh` was run by the main loop in parallel and is NOT part of
this verdict; this pass ran the targeted suites only. No test code was added: every AC already
had a covering case (all case names in the plan's Test strategy table were found by name).

| Check | Threshold | Actual | Result |
|---|---|---|---|
| harness-contract.test.py | all pass | 49/0 | ok |
| harness-runtime.test.py | all pass | 88/0 | ok |
| harness-conformance.test.py | all pass | 37/0 | ok |
| harness-matrix.test.py | all pass | 18/0 | ok |
| adapter-agents.test.py | all pass | 14/0 | ok |
| codex-plugin.test.py | all pass | 25/0 | ok |
| codex-hooks.test.py | all pass | 104/0 | ok |
| adapters-drift.test.py | all pass | 18/0 | ok |
| smoke copilot / opencode / codex | all assertions | 6/6, 6/6, 7/7 | ok |
| harness-contract.py validate | 0 invalid | 5 valid, 0 invalid | ok |
| harness-contract.py matrix --check | exit 0 | exit 0 (3 READMEs + HARNESS-CAPABILITIES.md) | ok |
| check-docs.py | consistent | consistent (suites wired in ci.yml) | ok |
| AC coverage | 23/23 | 23/23 mapped to an executed, passing case | ok |
| Mutation spot-check | each mutant fails a test | 6/6 killed (below) | ok |
| gates/ and scripts/wellforge diff | empty | empty | ok |
| groma/ diff | empty | empty | ok |
| Codex package vs origin/main | unchanged | no diff in wellforge-codex-plugin/ or .agents/ (generator output = committed, byte-drift green) | ok |
| Agents everywhere | 11 | 11 canonical; every adapter set equals it; no "10" count left in READMEs, SMOKE-TESTs, MULTI-TOOL-SUPPORT | ok |
| New dependencies | none | no manifest/lock change; runtime imports stdlib only (subprocess only in prompt_suite.py) | ok |
| Scheduler/persistence/recovery/policy | none | none in code; only "named, not built" docs | ok |
| Privacy in committed diff | none | no /Users/ path, no e-mail in added lines | ok |
| Lint / typecheck / dependency audit / coverage % | project thresholds | not run here (belongs to the main loop's check-all) | not measured by this pass |

## Per-AC results (all executed, all pass)
AC-1.1 catalogue_has_ac11_ids, contract_md_sections_match_schema, event_types_are_the_eight, usage_section_cites_cost_adr: ok.
AC-1.2 schema_rejects_* + accepts_minimal_valid: ok; mutant "verified without evidence" in a declaration rejected by validate and by tests.
AC-1.3 files_are_plain_json, schema_language_agnostic, unknown_version_rejected, version_sync, ledger_bump_rules, stability_gate: ok; contract is 0.1.0, matrix header says 0.x not stable until WF-005B and WF-005C pass.
AC-1.4 every_category_represented, representable_only_validates, representability_implies_nothing: ok.
AC-1.5 provided_by_consistency, guarantees_catalogue_synced, provided_by_column: ok.
AC-2.1 declaration_set, filename_matches, adapters_readme_defines_kinds: ok.
AC-2.2 interface_has_seven_methods, transition_table, operations_per_state, cancel_twice/after_terminal/race/while_pending, failure_before_session_raises, retryable_semantics, error_codes_closed, contract_md_* : ok.
AC-2.2b no_task_verdict, process_succeeded_is_process_only, interrupted_never_success, contract_states_independent_verification: ok (no task verdict in Result or runtime.schema).
AC-2.3 P1-P3 + prompt_suite_catches_missing_notice/summary: ok.
AC-3.1 17 scenarios (success, failure, timeout, cancellation, unsupported, malformed event/terminal, interrupted, missing usage, duplicate terminal, events after terminal, cancel race, ...), deterministic_replay, offline, no_automatic_retry: ok.
AC-3.2 override_each_capability: ok.  AC-3.3 fake_not_offered / fake_is_never_offered_to_users: ok.
AC-4.1 fake_full_passes, meta_* (12 mutated fakes), not_exercised_never_passes: ok.
AC-4.2 meta_declared_native_raises_unsupported, meta_declared_unsupported_works: ok (both directions).
AC-4.3 P0-P4 + 3 smoke tests unchanged: ok.
AC-4.4 fake_full_passes, fake_reduced_passes, network_attempt_fails_case, stdlib_only_no_network_imports: ok.
AC-4.5 suite_imports_no_adapter, second_adapter_unchanged_suite (EchoAdapter, unchanged suite): ok.
AC-5.1 committed_equals_render, render_deterministic, header_and_columns, linked_from_docs: ok; appending a line to the matrix makes `matrix --check` exit 1.
AC-5.2 readme_blocks_equal_render, readme_rows_consistent, readme_row_upgrade_fails: ok.
AC-5.3 references_resolve, refs_fix_is_idempotent, doc_never_verifies, prompt_values_declared_today: ok (no prompt value is `verified`).
AC-6.1 probe_agent_propagates, no_literal_agent_lists, codex_curated_commands_exist, registry_addition_needs_no_curation, curated_missing_fails_generation (SI-1 fail-fast; registry additions need no curation): ok.
AC-6.2 agent_set_equals_canonical x4, provenance_by_headings, codex_guide_agents_equal_canonical, smoke_docs_no_agent_count: ok.
AC-6.3 codex-plugin.test.py green, committed_package_agents_canonical, groma/ empty, F-2 Groma findings recorded in PLAN.md Phase 53: ok.

## Maintainer requirements
Levels native/emulated/partial/unsupported/unknown with declared vs verified; no `verified` without evidence; contract 0.x: ok. Process vs task success, no verdict in runtime: ok. Unsupported fails explicitly: ok. Terminal invariants (one terminal, none after, provenance, no fabricated harness events, interrupted never success, no adapter retries, duplicate terminal -> protocol_violation, cancel races/repeated, pending cancel -> retryable invalid_state): ok. `not_exercised` never a pass: ok. WF-005B/WF-005C in PLAN.md (Phase 53) and AGENTS.md: ok. Docs house rule: README, site/index.html, INSTALLATION, FEATURES, CONTRIBUTING all in the diff: ok.

## Mutation spot-check (on a temp copy of the tree, discarded afterwards)
1. Duplicate/after-terminal protocol_violation suppressed: harness-runtime fails 3 (scenario_duplicate_terminal, scenario_events_after_terminal, error_events_use_the_closed_set...).
2. `not_exercised` counted as pass: harness-conformance fails 5+ (fake_full_passes, fake_reduced_passes, not_exercised_never_passes, report_text_lists_every_not_exercised_case_by_name, second_adapter_unchanged_suite).
3. EOF without terminal reported as `succeeded` instead of `interrupted`: runtime fails 2, conformance fails 4 (T5a named in the report).
4. A `declared` value flipped to `verified` without evidence: `validate` reports 1 invalid; contract suite fails 3.
5. Matrix file edited: `matrix --check` exit 1.
6. (Counter-check) unmutated tree: all green.

## Defects
None.

Environment faults: none. (Run with the venv PATH given; pyyaml-dependent suites ran.)
Blocked: none. No UI in this feature, so no browser/design.md rows.

## Notes for the caller
- Lint, typecheck, dependency audit and coverage numbers come from the main loop's `check-all.sh`; this verdict does not cover them.
- An `owasp-reviewer` pass is recommended: the feature adds a stdlib schema validator and a generator-invoking prompt suite (subprocess) that read JSON/paths, plus `refs --fix` that rewrites declaration files.
- tasks.md T10 (eval, security review, `/wellforge:done`) remains open by design.
