---
spec: 20261204
generated: 2026-12-04
synced: 2026-12-04
---

# Tasks: Harness capability contract (WF-005)

The plan's "Order of work" is followed, with one change: each task wires its own test suite
(a `run:` line in ci.yml `hook-fixtures` and the `check-all.sh` missing-file guard) instead of
leaving all wiring to the end, because `check-docs.py` fails while a `scripts/tests/*.test.py`
is not run by CI, and every task must end green on `scripts/check-all.sh --quick`. Every task
therefore touches `.github/workflows/ci.yml` and `scripts/check-all.sh`: the tasks run
sequentially. Agent de-duplication (plan task 8) is moved before the generator-report task
because both edit the three generators.

- [x] T1: Contract skeleton — CONTRACT.md, the two schemas, versions.json, the stdlib schema validator and contract loader — refs: AC-1.1, AC-1.2, AC-1.3, AC-1.4, AC-1.5 — deps: none
  - touch: `adapters/contract/CONTRACT.md`, `adapters/contract/harness-declaration.schema.json`, `adapters/contract/runtime.schema.json`, `adapters/contract/versions.json`, `adapters/runtime/wellforge_harness/__init__.py`, `adapters/runtime/wellforge_harness/schema.py`, `adapters/runtime/wellforge_harness/contract.py`, `scripts/tests/harness-contract.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: `python3 scripts/tests/harness-contract.test.py` passes the plan's T1 cases (schema subset pinned, 23-capability catalogue covering every AC-1.4 category, five support levels, declared/verified status, `native`/`emulated` rejected without a reference, unknown contract version rejected, guarantees vs harness capability); wired in ci.yml and check-all.sh; `check-docs.py` and `check-all.sh --quick` green

- [x] T2: Prompt declarations for claude-code, codex, opencode, copilot with quote-checked references; `scripts/harness-contract.py validate|refs` — refs: AC-2.1, AC-2.3, AC-5.3 — deps: T1
  - touch: `adapters/contract/declarations/*.prompt.json`, `scripts/harness-contract.py`, `scripts/tests/harness-contract.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: the four declarations validate; every reference resolves to a file and line whose quote matches; no value is `verified` without dated evidence (F-1); `references_resolve`, `refs_fix_is_idempotent`, `declaration_set`, `prompt_values_declared_today` pass; suites green

- [x] T3: Runtime interface and lifecycle — interface.py, errors.py, the transition and operations tables, retryable semantics, session vs task cancellation, crash limitation in CONTRACT.md — refs: AC-2.2, AC-2.2b, AC-1.5 — deps: T1
  - touch: `adapters/runtime/wellforge_harness/interface.py`, `adapters/runtime/wellforge_harness/errors.py`, `adapters/contract/CONTRACT.md`, `adapters/contract/runtime.schema.json`, `scripts/tests/harness-runtime.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: `harness-runtime.test.py` interface cases pass (seven methods, transition table, closed error codes incl. `invalid_state`/`execution_not_found`/`protocol_violation`, `RETRYABLE_DEFAULT`, `Result` has `process_succeeded` and no task verdict, stdlib only) and the `contract_md_*` cases pass; suites green

- [x] T4: Deterministic fake runtime adapter with the 17 scenarios — refs: AC-3.1, AC-3.2, AC-3.3, AC-2.2 — deps: T3
  - touch: `adapters/runtime/wellforge_harness/fake/*`, `adapters/runtime/wellforge_harness/fake/scenarios/*`, `adapters/contract/declarations/fake.runtime.json`, `scripts/tests/harness-runtime.test.py`
  - done when: every scenario-table row and every operations-per-state cell is a passing test; cancel semantics (twice, terminal, pending → raised retryable `invalid_state`, race); first terminal wins, duplicates/after-terminal → `protocol_violation`; interrupted with `source: adapter` and reason; missing usage is `None`, never 0; deterministic, offline, launch counter shows no retry; fake declared `test_double` and never offered to users

- [x] T5: Reusable runtime conformance suite with `not_exercised` outcomes — refs: AC-4.1, AC-4.2, AC-4.4, AC-4.5 — deps: T4
  - touch: `adapters/runtime/wellforge_harness/conformance/*`, `adapters/runtime/wellforge_harness/fake/fixture.py`, `scripts/tests/harness-conformance.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: the suite passes on the fake (full and reduced); the twelve meta fakes and two lying fakes each make it fail; `not_exercised_never_passes` and `representability_implies_nothing` pass; a second toy adapter runs through the unchanged suite; network blocked during runs; suites green

- [x] T6: Agent de-duplication — `adapters/canonical.py`, derived Copilot roles, Codex `CURATED_COMMANDS` with fail-fast validation, counts fixed, Codex package regenerated — refs: AC-6.1, AC-6.2, AC-6.3 — deps: T5 (shared ci.yml / check-all.sh)
  - touch: `adapters/canonical.py`, `adapters/codex/generate.py`, `adapters/copilot/generate.py`, `adapters/opencode/generate.py`, `adapters/*/SMOKE-TEST.md`, `docs/plans/MULTI-TOOL-SUPPORT.md`, `wellforge-codex-plugin/**`, `.agents/plugins/marketplace.json`, `scripts/tests/adapter-agents.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: each generated adapter's agent set equals the 11 canonical agents; a curated command missing from `commands/*.md` fails generation, a new command needs no curation; Codex package regenerated by the generator with no unexpected diff and `codex-plugin.test.py` green; the three smoke tests green; `groma/` diff empty

- [x] T7: Prompt conformance and the derived generator report — refs: AC-2.3, AC-4.3 — deps: T2, T5, T6
  - touch: `adapters/runtime/wellforge_harness/contract.py`, `adapters/runtime/wellforge_harness/conformance/prompt_suite.py`, `adapters/codex/generate.py`, `adapters/copilot/generate.py`, `adapters/opencode/generate.py`, `adapters/contract/declarations/*.prompt.json`, `wellforge-codex-plugin/**`, `scripts/tests/harness-conformance.test.py`
  - done when: the "NOT ported" lines are replaced by the declaration-derived report on stdout; every `partial`/`unsupported` capability has a matching notice in generated output or report; the P cases pass; the three smoke tests and `codex-plugin.test.py` green

- [x] T8: Capability matrix — `matrix --write|--check`, `sync`, `docs/HARNESS-CAPABILITIES.md`, README blocks — refs: AC-5.1, AC-5.2, AC-5.3 — deps: T7
  - touch: `scripts/harness-contract.py`, `docs/HARNESS-CAPABILITIES.md`, `adapters/codex/README.md`, `adapters/opencode/README.md`, `adapters/copilot/README.md`, `scripts/tests/harness-matrix.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: `scripts/harness-contract.py matrix --check` passes on the committed file and fails on an edited copy; generation is deterministic; README blocks generated and drift-checked; the fake is not in the user-facing matrix; links resolve

- [x] T9: Docs and backlog — adapters READMEs, boundaries table, INSTALLATION/README/site/FEATURES/CONTRIBUTING/AGENTS, PLAN.md Phase 53 with WF-005B/WF-005C — refs: AC-5.1, AC-6.3, all (documentation) — deps: T8
  - touch: `adapters/README.md`, `adapters/runtime/README.md`, `docs/INSTALLATION.md`, `README.md`, `site/index.html`, `docs/FEATURES.md`, `CONTRIBUTING.md`, `AGENTS.md`, `docs/plans/PLAN.md`, `docs/plans/MULTI-TOOL-SUPPORT.md`
  - done when: the matrix is linked from INSTALLATION and the adapter READMEs; the runtime README has the boundaries table; PLAN.md Phase 53 lists ☐ WF-005B, ☐ WF-005C, ☐ "contract 1.0 after both pass" and the Groma findings; `check-docs.py` green

- [x] T10: All gates green, spec → done — refs: all ACs — deps: T1, T2, T3, T4, T5, T6, T7, T8, T9
  - touch: `specs/20261204-harness-capability-contract/*`
  - done when: `check-all.sh --quick` and the relevant full checks are green; QE PASS; security review PASS; eval ≥ 80; `/wellforge:done` closes the spec
