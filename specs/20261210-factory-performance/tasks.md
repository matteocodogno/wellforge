---
spec: 20261210
generated: 2026-12-10
synced: 2026-12-10
---

# Tasks: factory performance (WF-024)

Executed by the main loop sequentially (T2–T5 share forge-state.py); one QE, one owasp and
one eval pass at the end. Design review (risk critical): one, on plan.md, in parallel with T1.

- [x] T1: risk and envelope frontmatter, schema, guard — refs: AC-1.1, AC-3.1, AC-3.3 — deps: none
  - touch: `wellforge-plugin/config/spec-frontmatter.schema.json`, `wellforge-plugin/skills/spec-driven/SKILL.md`, `wellforge-plugin/hooks/scripts/post-spec-guard.sh`, `wellforge-plugin/hooks/scripts/tests/post-spec-guard.test.sh`, `wellforge-plugin/scripts/forge-state.py`, `wellforge-plugin/scripts/check-docs.py`
  - done when: schema validates risk/envelope; guard test refuses lowering risk and allows raising; forge-state treats `risk` as lifecycle (no drift)
- [x] T2: start/completion dependencies, pending decisions, schedule and gate — refs: AC-1.3, AC-1.4 — deps: T1
  - touch: `wellforge-plugin/scripts/forge-state.py`, `wellforge-plugin/scripts/tests/forge-state.test.py`
  - done when: forge-state.test.py schedule fixtures pass (deps vs completes-after, open/answered Q, mismatched blocks, gate failures)
- [x] T3: risk derivation — refs: AC-3.1, AC-3.2 — deps: T2
  - touch: `wellforge-plugin/config/risk-policy.yml`, `wellforge-plugin/scripts/forge-state.py`, `wellforge-plugin/scripts/tests/forge-state.test.py`
  - done when: fixtures for trigger match, critical path, unknown touch, declared-higher pass
- [x] T4: evidence policy, applicability, shadow gate, PERF-11 — refs: AC-2.1, AC-2.2, AC-2.4, AC-2.5 — deps: T3
  - touch: `wellforge-plugin/config/evidence-policy.yml`, `wellforge-plugin/scripts/forge-state.py`, `wellforge-plugin/scripts/tests/forge-state.test.py`, `wellforge-plugin/scripts/run-report.py`
  - done when: temp-repo fixtures pass for every applicability rule; WF-008 shows 88.2 from eval-report.md; newer trace FAIL fails the gate
- [x] T5: replay legacy vs new rule, then enable — refs: AC-2.3 — deps: T4
  - touch: `wellforge-plugin/scripts/tests/evidence-replay.test.py`, `wellforge-plugin/config/evidence-policy.yml`, `scripts/check-all.sh`
  - done when: replay test passes on synthetic + WF-005…WF-008 history and lists stricter cases; `enabled: true` committed after it
- [x] T6: context packs — refs: AC-4.1 — deps: T2
  - touch: `wellforge-plugin/scripts/context-pack.py`, `wellforge-plugin/scripts/tests/context-pack.test.py`, `scripts/check-all.sh`
  - done when: context-pack.test.py passes on a real WF-008 task and fixtures
- [x] T7: workflow text — governance, canonical sources, compact decisions, risk table, targeted vs final verification, effort field — refs: AC-1.2, AC-1.5, AC-2.4, AC-4.2, AC-4.3, AC-4.4, AC-4.5 — deps: T5, T6
  - touch: `wellforge-plugin/skills/**`, `wellforge-plugin/commands/**`, `wellforge-plugin/agents/**`, `wellforge-plugin/scripts/run-report.py`
  - done when: check-docs and the contract tests pass; implement.md dispatches with a context pack
- [x] T8: docs, ADR, migration note, Codex regeneration — refs: AC-5.2 — deps: T7
  - touch: `docs/**`, `README.md`, `site/index.html`, `wellforge-plugin/PLUGIN-MIGRATIONS.md`, `wellforge-codex-plugin/**`, `AGENTS.md`
  - done when: `mise run check -- --quick` green with copier on PATH
- [x] T11: profile axis — catalogue profiles, native definitions, workflow.py set validation and compile — refs: AC-6.1, AC-6.4, AC-6.5 — deps: T8
  - touch: `wellforge-plugin/config/workflows/**`, `wellforge-plugin/scripts/workflow.py`, `wellforge-plugin/scripts/tests/workflow.test.py`, `wellforge-plugin/scripts/tests/fixtures/workflows/**`, `scripts/workflow-sync.py`
  - done when: workflow.test.py passes incl. native fixtures; full plans unchanged except source hashes
- [x] T12: native gate — forge-state profile/obligations/done gate, native-gate.py prepare/verify, verification commands — refs: AC-6.2, AC-6.3, AC-6.5, AC-6.6 — deps: T11
  - touch: `wellforge-plugin/scripts/forge-state.py`, `wellforge-plugin/scripts/native-gate.py`, `wellforge-plugin/config/verification-commands.yml`, `wellforge-plugin/config/evidence-policy.yml`, `wellforge-plugin/config/spec-frontmatter.schema.json`, `wellforge-plugin/scripts/tests/native-gate.test.py`, `wellforge-plugin/config/gates/**`
  - done when: native-gate.test.py covers T1-E properties (critical refused, discovered critical, no downgrade, missing evidence, invalidated evidence)
- [x] T13: guards — post-spec guard for profile/base/footprint; stop-verify profile-aware — refs: AC-6.7 — deps: T12
  - touch: `wellforge-plugin/hooks/scripts/post-spec-guard.sh`, `wellforge-plugin/hooks/scripts/stop-verify.sh`, `wellforge-plugin/hooks/scripts/tests/**`
  - done when: guard tests refuse full→native, base move, footprint widening
- [x] T14: native path — orchestrate --profile native, reviewer agent, done for native, docs — refs: AC-6.2, AC-6.4 — deps: T12
  - touch: `wellforge-plugin/commands/**`, `wellforge-plugin/agents/reviewer.md`, `wellforge-plugin/skills/**`, `wellforge-plugin/config/model-routing.yml`, `docs/**`, `README.md`, `site/index.html`, `wellforge-plugin/PLUGIN-MIGRATIONS.md`, `AGENTS.md`, `adapters/**`, `wellforge-codex-plugin/**`
  - done when: quick check green, adapters regenerated
- [x] T15: T1-E and T2-E validation — refs: AC-6.8 — deps: T14
  - touch: `specs/20261210-factory-performance/benchmark/**`
  - done when: results recorded incl. external security checks on T2-D output
- [x] T9: progressive benchmark, operator-approved scope (plan §6.1), and report — refs: AC-5.1 — deps: T8
  - touch: `specs/20261210-factory-performance/benchmark/**`
  - done when: benchmark.md reports every run (incl. capped/failed/invalid) and the omitted cells, within the budgets
- [x] T10: all gates green, spec status → done — refs: all ACs — deps: T9
  - touch: `specs/20261210-factory-performance/*`
  - done when: /wellforge:done gate passes
