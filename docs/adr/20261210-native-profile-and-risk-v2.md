# 20261210 - Standardize the Guarantees, Not the Way Coding Agents Work: the Native Profile and risk-v2

**Date:** 2026-12-10  
**Status:** Accepted (implemented for WF-024 US-6; `full` stays the default during validation)  
**Deciders:** WellForge maintainer (WF-024 owner; "Native Execution & Deterministic Governance" directive, risk-v2 approval)  
**Project:** wellforge (`wellforge-plugin/scripts/native-gate.py`, `forge-state.py`, `config/risk-policy.yml`, `config/workflows/native/`)

---

## Context

T2 of the WF-024 benchmark ran the same feature twice. The full workflow (arm C) took 20.5 min and
2.75M tokens across 9 agents and still ended with QE BLOCKED. Native Claude Code (arm D) took
2.0 min and 0.16M tokens. Both passed the held-out test with no residual defects. Most of C's cost
was ceremony (PO, architect, QE and evaluator stages; spec/plan/tasks artefacts), not verification.
D, though, had no machine-checked guarantee at all. Evidence: `specs/20261210-factory-performance/benchmark/t2-summary.md`.

risk-v1 made every security-trigger path critical, so any change under `**/routes/**` was
critical, even an ordinary greeting route. That left no low/standard HTTP work for a cheaper
profile to run.

## Decision

- **A third axis, `profile`, beside rigor and risk.** `full` (the existing pipelines, still the
  default) or `native`. Native definitions live in `config/workflows/native/` and are validated
  against the full definitions. A native set that weakens a full-profile mode without a declared
  substitution is rejected (`profile-weakens`). Native runs only mvp/production, low/standard.
- **Lifecycle PREPARE → EXECUTE → VERIFY → DELIVER.** The coding agent plans and builds on its own.
  `scripts/native-gate.py` decides:
  - `prepare` refuses critical or unknown footprints before implementation, records `base:` and
    checks that every mandatory check can execute;
  - `record-review` records one independent review from a separate context;
  - `verify` recomputes risk from the actual diff, checks scope and authorization, runs or
    validly reuses each mandatory check, and returns exactly one outcome: accepted,
    remediation-required or incomplete.
- **No LM-judge at native low/standard.** The approved migration replaces the mandatory eval
  with verifiable ACs, deterministic checks, one independent review bound to the delivered
  revision (every AC mapped to a proof, OWASP coverage for HTTP surfaces), security checks and
  revision-bound evidence. Eval stays mandatory in the full profile and for critical risk.
- **risk-v2.** Ordinary routes, handlers, middleware and controllers derive STANDARD with
  security obligations. Every other trigger, every critical path, and any changed line (added or
  removed) matching `critical_content` (auth, secrets, sessions, permissions, crypto, payments,
  DDL, process execution) stays CRITICAL and wins. Projects may add critical entries, never
  standard surfaces. Unknown, binary or unassessable impact is never low.
- **The gate trusts only its own records.** Check results come only from `producer: native-gate`
  traces, bound to revision, environment, policy and toolchain. An agent-written PASS satisfies
  nothing. Records are reused only while no input changed. A check that cannot run is
  `blocked`, which means incomplete, never a pass or "not applicable".
- **Authorization cannot widen.** `profile`, `base`, `footprint`, `envelope` and declared
  `risk` are compared with the committed prepared spec. The post-spec guard refuses widening by
  edit, and the gate re-checks it for writes the hook cannot see. Narrowing and raising are
  allowed.

## Rejected alternatives

- **A new orchestrator or execution engine for native.** It would duplicate WF-007/008 and
  standardize how agents think. Instead, one script reuses forge-state, evidence-policy and the
  workflow compiler.
- **A T2-specific exception for `routes/`.** It would be a benchmark-shaped carve-out. risk-v2 is
  general and adds a content check, so a filename alone never makes a change non-critical.
- **Trusting the agent's own test report to save re-runs.** That is self-certification. Reuse is
  allowed only for gate-produced records whose inputs are unchanged.

## Consequences and limits

- Native verification costs what the checks cost, not what the ceremony costs. Mutation is
  advisory at native low/standard unless the repository's CI requires it.
- `.forge/runs/` records cannot be authenticated against an agent that deliberately forges files
  in the sandbox. The gate ignores records it did not produce, but CI gates remain the merge-time
  anchor. A final diff check detects scope or risk violations after the fact; it does not
  prevent earlier actions. The execution-boundary protections (sandbox, guard hooks, WF-008
  isolation) still do that.
- `critical_content` is deliberately broad: a false positive escalates a run to the full
  profile, and a false negative would let a change through without the review it needs. Its
  precision is not yet measured beyond the regression suite.
- Semgrep runs the pinned local WellForge rules. CI also runs the `p/typescript` registry pack,
  which a sandboxed local run does not fetch, so the gate records the ruleset used.
