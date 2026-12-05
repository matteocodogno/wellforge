---
spec: 20261205
generated: 2026-12-05
synced: 2026-12-05
---

# Tasks: Workflow as Code (WF-006)

Derived from plan.md "Order of work" (T1–T15) plus the close-out task. One change from the
plan's order: each task that adds a test suite also wires it (a `run:` line in ci.yml
`hook-fixtures` and the `check-all.sh` guard), because `check-docs.py` fails while a suite is not
run by CI and every task must end green on `mise run check -- --quick`; T13 keeps the remaining
wiring (the `workflow-sync.py check` step). The tasks run sequentially (shared files).

- [x] T1: Generated validator copy — `scripts/workflow-sync.py` (validator target) writes `wellforge-plugin/scripts/schema_subset.py` from the WF-005 canonical source with a provenance header and sha256; `check` mode — refs: AC-1.6 — deps: none
  - touch: `scripts/workflow-sync.py`, `wellforge-plugin/scripts/schema_subset.py`
  - done when: `workflow-sync.py sync` is deterministic (second run no diff); `check` exits 1 on an edited copy and 0 on the synced one; the WF-005 `schema.py` is unchanged

- [x] T2: Definition schema, catalogue and the three tier definitions — refs: AC-1.1, AC-1.2, AC-1.3, AC-1.4, AC-1.5, AC-1.6, AC-3.4 — deps: T1
  - touch: `wellforge-plugin/config/workflows/workflow-0.1.schema.json`, `wellforge-plugin/config/workflows/catalogue.json`, `wellforge-plugin/config/workflows/spike.json`, `wellforge-plugin/config/workflows/mvp.json`, `wellforge-plugin/config/workflows/production.json`
  - done when: all three definitions validate against the schema with `schema_subset.py`; the catalogue encodes the floor (secret scan) and the workflow CVE check (blocking from spike), outcome vs policy (`blocking|advisory|ignored|unmodelled`), evidence `revision` + `invalidated_by`, and no harness/provider names

- [x] T3: `workflow.py validate` and `rules` — loaders of the canonical sources, the 35 data-only rules, exit codes 0/1/2/3 — refs: AC-2.1, AC-2.2, AC-2.3, AC-2.4, AC-2.5, AC-1.3, AC-6.5 — deps: T2
  - touch: `wellforge-plugin/scripts/workflow.py`
  - done when: the three definitions exit 0; an incomplete environment exits 3 and never prints success; no rule reads a Markdown body

- [x] T4: Valid/invalid fixtures (one per rule) and the plan-rule half of `workflow.test.py`, wired in CI — refs: AC-3.2, AC-2.1–AC-2.5 — deps: T3
  - touch: `wellforge-plugin/scripts/tests/workflow.test.py`, `wellforge-plugin/scripts/tests/fixtures/workflows/**`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: every rule has exactly one invalid fixture rejected with its message (the suite checks the fixture set against `rules`); valid fixtures pass; wired; `check-docs.py` green

- [x] T5: `compile` — plan schema `workflow-plan/0.1`, compiled plans per tier with `plan_sha256`, refusal on exit 1/3 — refs: AC-6.1, AC-6.2, AC-6.3, AC-6.4, AC-6.5, AC-6.6 — deps: T4
  - touch: `wellforge-plugin/scripts/workflow.py`, `wellforge-plugin/config/workflows/plan-0.1.schema.json`, `wellforge-plugin/config/workflows/compiled/*`, `wellforge-plugin/scripts/tests/workflow.test.py`
  - done when: byte-identical recompilation; hash unchanged by a comment/whitespace edit of a source and changed by a meaningful one; invalid or exit-3 input refused with nothing written; compiles with `commands/` and `skills/` removed; nothing executes the plans

- [x] T6: Mode evidence — `mode-evidence.json`, gap ids G1–G7, build@production classified by evidence; compat test (AC-3.4 half) wired; PLAN.md Phase 54 stub with the WF-010 gaps — refs: AC-3.4 — deps: T5
  - touch: `scripts/tests/fixtures/workflows/mode-evidence.json`, `scripts/tests/workflow-compat.test.py`, `docs/plans/PLAN.md`, `wellforge-plugin/config/workflows/*.json`, `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: every (check, tier) mode is backed by evidence or a gap id; absence from a blocking list is never encoded as advisory; the gap ids appear in PLAN.md's WF-010 item (tested)

- [x] T7: `render` (first line "NOT execution-ready" when incompletely validated), Markdown goldens, the three generated prose blocks (rigor-tiers tier table, quality-gates table, done.md gate table from `--explain-gate`), sync targets — refs: AC-3.1, AC-3.3, AC-6.4 — deps: T6
  - touch: `wellforge-plugin/scripts/workflow.py`, `wellforge-plugin/scripts/tests/fixtures/workflows/golden/*`, `scripts/workflow-sync.py`, `wellforge-plugin/skills/rigor-tiers/SKILL.md`, `wellforge-plugin/skills/quality-gates/SKILL.md`, `wellforge-plugin/commands/done.md`
  - done when: `workflow-sync.py check` passes and fails on an edited block or golden; render is deterministic

- [x] T8: Compatibility test complete — post-spec-guard per tier, `done_gate()` per tier and policy, frontmatter enums, `canonical.agents()/commands()`, human-gate counts, shipping lists — refs: AC-4.1, AC-4.2, AC-6.5, AC-6.6 — deps: T7
  - touch: `scripts/tests/workflow-compat.test.py`
  - done when: the compat suite passes and each assertion fails on a mutated copy of its source

- [x] T9: Wording — K1 (floor vs workflow CVE check, no enforcement removed), K2, K3, K5, K7, K8, K9 — and the prose pins, wired — refs: AC-5.1 — deps: T8
  - touch: K1/K2/K3/K5/K7/K8/K9 sites listed in plan.md, `scripts/tests/workflow-prose.test.py`, `.github/workflows/ci.yml`, `scripts/check-all.sh`, `scripts/tests/fixtures/workflows/mode-evidence.json`, `wellforge-codex-plugin/**`
  - done when: every pin passes and fails on its mutated copy; no blocking check became advisory

- [x] T10: K4 behaviour — security review in parallel with QE on one immutable revision, before the eval; observability `revisions`; migration entry; pins — refs: AC-1.5, AC-5.1, AC-5.2 — deps: T9
  - touch: K4 sites listed in plan.md, `wellforge-plugin/skills/observability/SKILL.md`, `wellforge-plugin/PLUGIN-MIGRATIONS.md`, `scripts/tests/workflow-prose.test.py`, `scripts/tests/fixtures/workflows/mode-evidence.json`, `wellforge-codex-plugin/**`
  - done when: focused K4 regression tests pass; the migration entry states the change and how to keep the old behaviour

- [x] T11: K6 behaviour — the official eval requires every task checked (eval.md only); forge-state case; migration entry; pins — refs: AC-5.1, AC-5.2 — deps: T10
  - touch: `wellforge-plugin/commands/eval.md`, `wellforge-plugin/scripts/tests/forge-state.test.py`, `wellforge-plugin/PLUGIN-MIGRATIONS.md`, `scripts/tests/workflow-prose.test.py`, `scripts/tests/fixtures/workflows/mode-evidence.json`, `wellforge-codex-plugin/**`
  - done when: focused K6 regression tests pass; K7 test shows mvp still ignores the security verdict; no `--diagnostic` exists

- [x] T12: Ship to adapters — `deterministic.py` ships `workflow.py`, `schema_subset.py`, `config/workflows/**`; regenerate the Codex package with the generator — refs: AC-4.3 — deps: T11
  - touch: `adapters/deterministic.py`, `wellforge-codex-plugin/**`, `.agents/plugins/marketplace.json`
  - done when: the three adapter smoke tests and `codex-plugin.test.py` are green; the shipped `validate` exits 3 (never success) and the compiled plans ship

- [x] T13: Remaining wiring — `workflow-sync.py check` in ci.yml and check-all.sh — refs: AC-3.1, AC-3.3 — deps: T12
  - touch: `.github/workflows/ci.yml`, `scripts/check-all.sh`
  - done when: `check-docs.py` and `mise run check -- --quick` green, with the sync check running

- [x] T14: Groma map for WF-006's components through the Groma tooling — the pin moves 0.6.6 → 0.8.0 after a breaking-change review (approved 2026-12-05); stop and report if the upgrade needs substantial unrelated changes — refs: spec "Validator distribution and Groma" — deps: T13
  - touch: `mise.toml`, `groma/**` (via the tool only), `docs/plans/PLAN.md`, `AGENTS.md`
  - done when: the pin is 0.8.0 with the breaking changes reviewed; the map is regenerated through the tool; `view --plain` shows the new WF-006 components and relations; existing integrations still resolve

- [x] T15: Docs house rule and backlog — README, site, FEATURES, plugin README, AGENTS.md, PLAN.md Phase 54 (WF-009/010/011, gaps, "7 agents", agent-scout, Groma outcome); final sync, Codex regeneration, quick check — refs: all (documentation) — deps: T14
  - touch: `README.md`, `site/index.html`, `docs/FEATURES.md`, `wellforge-plugin/README.md`, `AGENTS.md`, `docs/plans/PLAN.md`, `wellforge-codex-plugin/**`
  - done when: `check-docs.py`, `workflow-sync.py check` and `mise run check -- --quick` green

- [x] T17: K6 option A — official eval excludes only the single canonical closing task, identified structurally (forge-state reports it; missing/duplicate/ambiguous exempts nothing); done gate unchanged; eval.md, promote.md, orchestrate.md, production.json preconditions, ADR and migration rationale corrected — refs: AC-5.1, AC-5.2 (K6) — deps: T15 — fix round 3
  - touch: `wellforge-plugin/scripts/forge-state.py`, `wellforge-plugin/scripts/tests/forge-state.test.py`, `wellforge-plugin/commands/eval.md`, `wellforge-plugin/commands/promote.md`, `wellforge-plugin/commands/orchestrate.md`, `wellforge-plugin/config/workflows/*.json`, `wellforge-plugin/config/workflows/compiled/*`, `docs/adr/20261205-official-eval-precondition.md`, `wellforge-plugin/PLUGIN-MIGRATIONS.md`, `scripts/tests/workflow-prose.test.py`, `scripts/tests/workflow-compat.test.py`, `wellforge-plugin/scripts/tests/fixtures/workflows/golden/*`, `wellforge-codex-plugin/**`
  - done when: regression tests pass for the standard lifecycle without a cycle, an unfinished engineering task blocking the official eval, an unfinished closing task allowing it, the done gate rejecting an unfinished closing task, malformed/duplicate/ambiguous closing tasks, and the promote flow; the incorrect `specs/` staleness claim is gone

- [x] T18: Tests for the 12 surviving mutants and the two missing planned tests (capability_derivation pins incl. a synthetic agent whose disallowedTools removes a capability; a catalogue goal-type gate case) — refs: AC-1.3, AC-1.6, AC-2.3, AC-2.4, AC-3.4 — deps: T17 — fix round 3
  - touch: `wellforge-plugin/scripts/tests/workflow.test.py`, `wellforge-plugin/scripts/tests/fixtures/workflows/**`, `wellforge-plugin/scripts/workflow.py` (only if a test exposes a real defect)
  - done when: each previously surviving mutant is killed by a behavioural assertion or justified as equivalent; final mutation score, survivors and equivalents reported

- [x] T19: Security invariants — a minimal trusted invariant in the validator so a catalogue edit cannot drop the secret scan from the floor or relax the critical-CVE audit where it is required; negative tests that modify the catalogue itself — refs: AC-2.4, AC-1.4 — deps: T18 — fix round 3
  - touch: `wellforge-plugin/scripts/workflow.py`, `wellforge-plugin/scripts/tests/workflow.test.py`, `wellforge-plugin/scripts/tests/fixtures/workflows/**`, `wellforge-codex-plugin/**`
  - done when: catalogue edits that remove the secret scan, take it out of the floor, make it advisory, or relax the CVE audit at spike/mvp/production are rejected by `validate`; no universal CVE floor introduced; mutation-checked

- [x] T20: Closing-task contract — `commands/tasks.md` states the canonical closing-task format forge-state enforces; producer-consumer contract test (the documented/generated closing task is classified `single` by forge-state); the guard-degraded-mode T8 example covered; edge cases for this correction — refs: AC-5.1, AC-5.2 (K6) — deps: T17, T19 — remediation round 5 (authorized 2026-12-05)
  - touch: `wellforge-plugin/commands/tasks.md`, `wellforge-plugin/skills/spec-driven/SKILL.md`, `wellforge-plugin/scripts/tests/forge-state.test.py`, `scripts/tests/workflow-prose.test.py`, `scripts/tests/workflow-compat.test.py`, `wellforge-codex-plugin/**`, `adapters/**/README.md`, `wellforge-plugin/PLUGIN-MIGRATIONS.md`, `wellforge-plugin/scripts/forge-state.py` (closing_reason text only)
  - done when: the format in tasks.md (and wherever the canonical tasks.md format is shown) produces a task forge-state classifies `single`; a contract test parses that documented example through forge-state; the guard-degraded-mode T8 shape is handled per the decided rule (documented and tested) without broadening the exemption; malformed shapes still exempt nothing; Codex package regenerated by the generator

- [x] T21: plan.md and the floor ADR reflect the final implementation (K6 option A with the structural closing task, Groma 0.8.0, T19 trusted invariants, the corrected K6 rationale), with historical decisions and both eval reports preserved — refs: all (documentation) — deps: T20 — remediation round 5
  - touch: `specs/20261205-workflow-as-code/plan.md`, `docs/adr/20261205-check-catalogue-floor-vs-workflow-checks.md`, `docs/adr/20261205-official-eval-precondition.md`, `docs/plans/PLAN.md`, `AGENTS.md`
  - done when: no stale K6/Groma/floor statement remains in plan.md, the two ADRs or PLAN.md Phase 54; each amendment marked as such with its date; check-docs green

- [ ] T16: All gates green, spec → done — refs: all ACs — deps: T1–T15, T17–T21
  - touch: `specs/20261205-workflow-as-code/*`
  - done when: relevant full checks green; QE PASS; security review PASS; eval ≥ 80; `/wellforge:done` closes the spec
