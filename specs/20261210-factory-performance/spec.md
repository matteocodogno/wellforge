---
id: 20261210
slug: factory-performance
status: done
done: 2026-12-11
approved: 2026-12-10
approved_by: maintainer (Phase A decision brief, decisions 1-8)
rigor: production
risk: critical
created: 2026-12-10
envelope:
  preauthorized:
    - local commits on branch wf024-factory-performance
    - headless benchmark runs in isolated local scratch clones, within the budgets below
  budgets:
    fix_rounds: 2
    review_rounds: 1
    benchmark_runs: 16
    benchmark_tokens: 150000000
    usd: 100
---

# Factory performance and workflow optimization (WF-024)

## Problem

The Phase A retrospective (decisions-by-kind.md and the 2026-12-10 brief, summarized in
plan.md §1) measured WF-008A: 61.1 h calendar time, ~40% of it waiting on the operator,
28% in one checkpoint's verification and remediation loop, ~6.5× the tokens per task of
WF-006, and context per agent turn doubled (133k → 258k). The plugin's own prompts barely
changed; the cost comes from synchronous approval gating, coarse evidence invalidation
with whole-suite remediation loops, and an amplified, duplicated normative corpus.
`risk: critical` because this feature changes the done gate.

## User stories

### US-1: Governance envelope and non-blocking questions (P1)
As the operator, I authorize a feature once and am asked only about material decisions,
so that independent work never waits on me.
- AC-1.1: spec.md accepts `risk:` and `envelope:` (`preauthorized`: list of external
  operations; `budgets`: fix_rounds, review_rounds, usd, tokens, benchmark_runs,
  benchmark_tokens) and the frontmatter schema validates them.
- AC-1.2: The material classes are fixed by policy, not configurable: contract or AC
  change, security exception, external effect outside `preauthorized`, budget extension.
  `implement` and `orchestrate` ask the operator only for these; any other decision is
  delegated and recorded in decisions.md.
- AC-1.3: tasks.md supports `completes-after:` (start allowed, completion not) next to
  `deps:` (start blocked), and a `## Pending decisions` section whose `Qn` entries block
  only the tasks they name. Existing `deps:` keep their meaning.
- AC-1.4: forge-state reports, per feature, the startable tasks, the tasks blocked by
  an open question, and fails the done gate when a checked task has an unchecked
  `completes-after:` task, an open question blocks it, or any question is open.
- AC-1.5: design review by risk: none by default at low/standard, one at critical; more
  only by explicit authorization or existing mandatory policy. Unresolved blocking
  findings still block.

### US-2: Revision-bound evidence and selective verification (P2)
As the operator, I want verification reused only when it provably still applies, so
that nothing is re-run without cause and nothing stale is trusted.
- AC-2.1: A versioned policy (`config/evidence-policy.yml`) classifies paths; unmatched
  paths are inputs to every evidence kind. Each kind (qe, security, eval) lists the
  classes that do NOT affect it, each with its reason.
- AC-2.2: Evidence records its revision, verification environment and policy version.
  It applies at HEAD only if the revision is resolvable, the policy version and the
  environment are unchanged, and every path changed since (committed or dirty) is in a
  non-input class of that kind. Anything undecidable is stale.
- AC-2.3: Shadow mode first: with the policy disabled the gate uses the legacy rule and
  reports both. A test replays the legacy rule on historical and synthetic cases and
  proves the new rule is never laxer except on the declared non-input classes.
- AC-2.4: Evidence carries `scope: targeted|full`; only `full` evidence satisfies the
  done gate (absent = full, for old traces). Deterministic failures are never overridden
  by heuristic or LLM judgment.
- AC-2.5 (PERF-11): forge-state reports the same evaluation result the done gate uses
  (eval-report.md: verdict, score, revision); a newer applicable FAIL in a trace is never
  hidden behind an older PASS; history is preserved and listed.

### US-3: Risk axis (P1/P2 shared)
- AC-3.1: `risk: low|standard|critical`, separate from `rigor:`; absent = standard.
  forge-state reports declared, derived and effective risk; effective = the higher.
- AC-3.2: Derived risk is critical when a security-trigger rule or a critical path of
  `config/risk-policy.yml` (versioned) matches a task's `touch:`; `touch: unknown` makes
  the assessment incomplete, which forbids any reduction below standard.
- AC-3.3: The post-spec guard refuses lowering `risk:` (like `rigor:`). No mandatory gate
  changes with risk.

### US-4: Context engineering (P3)
- AC-4.1: `context-pack.py <feature> <task>` prints the task, the full text of the ACs it
  references, the plan sections it cites, its dependency state, the feature's security
  invariants, its authorized file scope, and a list of further sources to retrieve on
  demand. Nothing referenced is dropped.
- AC-4.2: implement dispatches dev agents with the pack; agents may read more and must
  not skip an AC. Documents marked `normative: false` are not loaded by default.
- AC-4.3: One authoritative source per requirement or decision (spec-driven skill):
  ADRs only for cross-feature decisions and point at plan sections instead of copying.
- AC-4.4: DECISIONS blocks record reinterpretation, assumption and scope always; a
  default only when it affects a contract, security, scope or later work; routine
  defaults as one summary line. Historical records are untouched.
- AC-4.5: Run traces record each agent's model and effort when available (`unknown`
  otherwise); model-routing.yml is reused, routing experiments stay separate.

### US-5: Measured improvement
- AC-5.1 (amended 2026-12-10 by operator decision; plan §6 *Amendments*): A progressive benchmark
  (plan §6) runs the operator-approved scope: T1 × A, B, C, D; T2 × C, D, E; the T1-E smoke. It
  uses replayed historical tasks with held-out acceptance tests, equal per-task budgets and no
  access to future history.
  - It reports every executed run with: elapsed time excluding human wait, tokens,
    interventions, acceptance, residual defects, and a classification (completed, incomplete,
    invalid). Capped, failed and invalid runs are included.
  - Cells of the original matrix that were deliberately omitted are listed as omitted, never as
    results.
  - It does not claim the original A/B/C matrix was completed, statistical significance, or a
    met token target.
  - *Original wording (approved 2026-12-10, kept as history):* "A progressive benchmark
    (plan §6) compares A (e8491d3), B (ced58f3) and C on replayed historical tasks with
    held-out acceptance tests, equal per-task budgets, no access to future history, and reports
    elapsed time excluding human wait, tokens, interventions, acceptance and residual defects,
    including capped and failed runs."
- AC-5.2: Mandatory correctness and security gates are unchanged and green; WF-007 and
  WF-008 suites, both real-Docker CI jobs and the Codex adapter stay green.

### US-6: Native execution profile and deterministic governance (amendment 2026-12-10)
Operator decision after T1/T2 (benchmark/results/t2-summary.md): WellForge governs outcomes; the
coding harness owns ordinary planning, implementation, testing, review and delegation.
- AC-6.1: A `profile` axis (`full` default, `native`) separate from rigor and risk; native is
  declared by definitions in the existing workflow format, validated and compiled by
  workflow.py against the full set; no new orchestrator. Existing workflows and in-flight
  features are unchanged.
- AC-6.2: Native lifecycle PREPARE → EXECUTE → VERIFY → DELIVER. Prepare resolves goal, ACs,
  footprint, rigor, effective risk, envelope, budget, mandatory checks and their readiness,
  machine-readably; a known critical or unknown footprint is refused before implementation.
- AC-6.3: Verify recomputes risk from the actual diff (new, modified, deleted, renamed paths),
  checks scope and authorization against what was prepared, validates the independent
  review (separate context, revision-bound, every AC covered), executes missing mandatory
  checks itself and reuses only gate-produced evidence that still applies. Outcome is exactly
  one of accepted / remediation required / incomplete; nothing unavailable counts as PASS.
- AC-6.4: For native at low/standard risk (any tier) the mandatory LM-judge eval, QE verdict
  and separate security review are replaced by: verifiable ACs, deterministic checks,
  one independent review, security and architecture checks, revision-bound evidence. Full
  profile and critical risk keep their obligations; workflow.py enforces the migrated
  policy (a native definition may relax only what catalogue.json lists as authorized).
- AC-6.5: Risk-adaptive verification: mutation testing is not mandatory in native unless the
  repository requires it; every check is recorded as mandatory, discretionary, not
  applicable, or blocked, with its duration.
- AC-6.6: Blocked mandatory verification is reported once and ends the run incomplete, with
  work and evidence preserved; no tool install, sandbox or network change by the agent.
- AC-6.7: The implementing agent cannot lower risk, change profile from full to native,
  move the base or widen the footprint (post-spec guard); discovered critical impact stops
  native delivery and never claims a pre-implementation approval that did not happen.
- AC-6.8: Validation: T2-E (native profile on the T2 feature) and T1-E (enforcement tests +
  one execution smoke), within the WF-024 budget; adapters regenerated; quick check green.

## Non-goals
- WF-008B/C, WF-009 scheduler, WF-010–WF-013 policy engine; new services, databases,
  dependencies; changing which gates are mandatory at any tier (except the operator-authorized
  native-profile migration of US-6, which keeps the full profile unchanged).
