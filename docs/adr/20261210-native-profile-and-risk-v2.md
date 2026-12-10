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

The normative definition is in the feature's plan, not here:
- [plan §11 Native profile](../../specs/20261210-factory-performance/plan.md#11-native-profile-us-6-amendment-2026-12-10)
  covers definitions, gate, trust and guards;
- `wellforge-plugin/config/risk-policy.yml` (`version: risk-v2`, with its header) covers risk;
- spec US-6 holds the acceptance criteria.

This ADR records the cross-feature decision, the alternatives rejected and the consequences
(AC-4.3). Where it and the plan differ, the plan wins.

- **A third axis, `profile`, beside rigor and risk:** `full` stays the default, and `native` is
  opt-in. Native definitions, their validation against the full set and the authorized
  relaxations are defined in plan §11 *Definitions*. Native runs only at mvp/production with
  low/standard risk.
- **Lifecycle PREPARE → EXECUTE → VERIFY → DELIVER.** The coding agent plans and builds on its
  own. A deterministic gate, `scripts/native-gate.py` (plan §11 *Gate*), decides the outcome.
- **No LM-judge at native low/standard.** The eval, QE and security verdicts are replaced by
  the AC-6.4 obligations. Eval stays mandatory in the full profile and for critical risk.
- **risk-v2.** Ordinary HTTP surfaces derive standard. Every other trigger, every critical
  path and any critical content stays critical and wins (`config/risk-policy.yml`).
- **The gate trusts only its own records, and authorization cannot widen** (plan §11 *Trust*
  and *Guards*). The limits of that trust are stated under Consequences.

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
- **Trust boundary.** The gate's assurance holds only under trusted execution: the process that
  runs `native-gate.py` and the storage of `.forge/runs/` are not modified by the implementing
  agent. Two different things follow:
  - *Detected:* a narrative PASS (a report, a summary, a check result stated by the agent or
    written by another producer) is ignored. Only records whose `producer` is `native-gate`
    count, and they are re-bound to the revision, environment, policy and toolchain. That
    marker is a string: a record hand-typed with it is not distinguished (the next point).
    The review's "separate context" is the agent id the caller passes; it is asserted, not
    verified, and the reviewer's read-only role is enforced by its prompt (it has Bash).
  - *Not resisted:* the records are worker-writable files. An agent that deliberately edits or
    fabricates gate-owned records, or the gate script itself, is not stopped. Revision-bound
    local evidence is not tamper-resistant attestation, and this ADR claims none.
  Untrusted autonomous execution must therefore not treat these records as authoritative
  security evidence: where that guarantee is required, a trusted CI or an independently
  controlled verifier enforces it (CI gates remain the merge-time anchor). Protected evidence
  provenance and independent attestation are requirements recorded for WF-010/WF-011. A final
  diff check detects scope or risk violations after the fact; it does not prevent earlier
  actions. The execution-boundary protections (sandbox, guard hooks, WF-008 isolation) still
  do that.
- `critical_content` is deliberately broad: a false positive escalates a run to the full
  profile, and a false negative would let a change through without the review it needs. Its
  precision is not yet measured beyond the regression suite.
- Semgrep runs exactly CI's rulesets: the WellForge rules **and** the `p/typescript` registry
  pack, recorded as `ruleset` on every run. The pack is fetched from semgrep.dev; where that is
  unreachable the check is `blocked`, so the outcome is incomplete, never a local-rules-only pass
  claimed equivalent to CI. (T2-E's acceptance predates this: it ran the local rules only and is
  reported as such.)
- Mandatory requirements come from the native definition, the repository's CI (a mutation
  workflow) **and** the project's own policy, `.forge/verification-policy.yml`
  (`required: [<check ids>]`). A project policy can only add mandatory checks; an unreadable
  or invalid one refuses at prepare and is incomplete at verify, never ignored.
- An unreadable risk policy or security-triggers config means no critical pattern was applied.
  The footprint and the diff then count as not assessed and the outcome is incomplete: unknown
  critical impact never enters native merely because it was classified standard.
- A native run ends at its outcome. Follow-ups are reported as suggestions; a new objective
  needs a new, separately authorized invocation (`commands/orchestrate.md`, step 6).

- Security review of the final candidate (2026-12-10) closed these paths to a wrongly
  accepted outcome:
  - The spec must be committed, in a commit of its own, before `base:`. Work committed with
    it, after it but before `base:`, or under a spec that was never committed is refused at
    prepare and incomplete at verify. A base moved past such work is caught the same way.
    `base` must also be an ancestor of the judged revision.
    - Cost: an unrelated commit between the spec and prepare is a false refusal. This fails
      closed; the fix is to commit the spec again and prepare.
  - Diff paths are read NUL-separated, so a non-ASCII name is scanned rather than silently
    skipped. An unresolvable path is unassessed.
  - The gate's own definition is critical: `native-gate.py`, `workflow.py`,
    `verification-commands.yml`, `config/workflows/**`, `config/gates/**`, the reviewer agent,
    `.github/workflows/**`, the trigger matcher, the stop hook, the Codex install
    (`.codex/wellforge/**`) and `.forge/` policy and manifest files.
    - Before fix round 3, these dot-directory rules never matched: the trigger matcher's path
      normalisation stripped leading dots as characters, turning `.github/x` into `github/x`.
      It now drops only a literal `./` prefix. The regression tests use the production
      matcher; with no matcher every path reads critical, which had made the earlier tests
      vacuous.
  - Only `.forge/runs/` and the feature's own markdown are bookkeeping.
  - `rigor` is part of the authorization.
  - The post-spec guard reads a column-0 footprint list.
  - An unedited `PASS | FAIL` verdict, or a `none — but …` blocking item, is not a pass.

### Accepted debt (deferred, not fixed in WF-024)

- Native token overhead: 3.1× direct Claude Code on T2-E (target ≤2×), mostly the main loop
  reading the pipeline prose and driving the gate. Next: measure on a larger feature, then trim
  the native prose and the prepare/verify output.
- Risk precision:
  - False positives: `critical_content` matched a test identifier and ADR prose in T2-C.
  - False negatives: `\b` misses camelCase compounds such as `verifyPassword`.

  Next: measure both on real diffs and adjust the patterns. Never exclude tests or docs.
- Remaining low review findings:
  - `docs/**` code files count as documentation for check planning.
  - The mutation check fetches an unpinned major version (`@8`).
  - Check output tails are stored unredacted in `.forge/runs/`.
  - The reviewer's read-only role is enforced by prompt only.
  - The bench judge and security steps run agent code outside the sandbox. They now get a
    scrubbed environment; a sandboxed judge is the fix.
- Full-profile close-commit reporting: a closed full-profile feature is still judged against
  HEAD (native was fixed). Next: apply `close_commit` to the full gate's staleness and drift.
- Telemetry and cost accounting: tokens and cost come from the bench harness, not the product.
  Next: per-run token and cost in `.forge/runs/` from the SubagentStop hook and the main loop.
- Protected evidence provenance and independent attestation: WF-010/WF-011 (above).
- Pre-consumption budget enforcement: the token cap is checked on streamed usage, so it stops a
  run only after the overshoot. Next: a budget check before each agent dispatch.
