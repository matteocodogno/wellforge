# 20261205 — A Verification Records What Happened; the Tier's Policy Decides Whether It Stops Anything

**Date:** 2026-12-05  
**Status:** Accepted (WF-006 spec approved 2026-12-05; K7 option A decided by the maintainer)  
**Deciders:** WellForge maintainers (WF-006 owner; the maintainer approved the spec and plan on 2026-12-05)  
**Project:** wellforge (`wellforge-plugin/config/workflows/*.json`, `wellforge-plugin/scripts/workflow.py`)

---

## Context

Today a security verdict is dispatched at mvp and its FAIL is routed as a defect, yet the done gate does not read it below production (K7). A build check is absent from every blocking list at mvp, and absence reads like permission to be advisory. The spec requires a verification to record an outcome (`pass`, `fail`, `blocked`, `absent`), and requires whether that outcome stops the pipeline to be a separate per-tier policy, so that a later stricter rule (WF-010) is a policy edit and not a schema redesign.

## Decision

We will record each verification as an outcome in the stage that produced it, and map each verification id, per tier, to a `policy` value from a closed set: `blocking`, `advisory`, `ignored` or `unmodelled`. `unmodelled` is allowed only on checks and means that no source states the mode, the check is absent or nothing exercises it; it is never a synonym for `advisory`, and every `unmodelled` entry must carry a WF-010 gap id. A check's `fail` can block; a verdict's `absent` and `blocked` are never a pass.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** one field answers two questions at once: *what was observed* and *whether that observation is allowed to stop anything*. When the two are merged, an absent result reads as a pass, a check that was never run reads as one that is optional, and a result that is recorded but ignored reads as one that was enforced. The defect is the silence: a missing row, a null or a false is taken as an answer, when it is a state that needs its own name.

The symmetric cases: **check side and verdict side** — `absent` and `blocked` are non-passing for a verdict, and must be non-passing for a check in its role as a gate, because neither was observed to pass. **Policy side and data side** — a policy edit that changes enforcement without the code that reads it has the same shape as a schema that claims enforcement it does not perform, so the two are checked against each other. **Read side and routing side** — a result that is ignored by the done gate can still route its findings into a fix loop, and both facts must be recorded separately. **Absence from a list** — at every tier, a check that a list does not name is `unmodelled` until a source says otherwise, never silently a lower mode. Recognise it wherever a table has a row that means "nothing", or a boolean that means both "we looked" and "we are allowed to stop". Ask what the record says when the check never ran.

## Options considered

### Option A — Outcome recorded per verification; mode per tier in `policy`, from a closed set including `unmodelled` (chosen)

**Pros:**
- A verdict, a check and a policy can each change without the others.
- `ignored` expresses K7 option A exactly, and `unmodelled` expresses a gap without claiming a mode.
- The mode is validated against the done gate and the CI jobs by the compatibility tests.

**Cons:**
- Two places to read for one verification (its outcome and its policy entry).
- The policy kinds are constrained per kind (`ignored` on a check and `unmodelled` on a verdict are rejected by `policy-kind`).

### Option B — A `mode` field on the gate (rejected)

**Pros:** one place to read.

**Cons:** outcome and enforcement are in one record, so a tier-specific change to enforcement rewrites the gate's definition.

**Rejected** because the same verification must be able to block at one tier and be ignored at another without a second definition.

### Option C — A boolean `blocking` (rejected)

**Pros:** simplest possible shape.

**Cons:** it cannot state `ignored` (K7) or `unmodelled`; both collapse into `false`, which reads as advisory.

**Rejected** because the two states the spec needs to keep apart are the ones a boolean merges.

### Option D — Absence from a blocking list means advisory (rejected)

**Pros:** no need to list advisory checks anywhere.

**Cons:** a check that no source mentions is silently downgraded; this is the AC-3.4 failure.

**Rejected** for that reason; absence is recorded as `unmodelled` with a gap id.

## Consequences

**Positive:**
- Moving the mvp security verdict from `ignored` to `blocking` (WF-010) is a one-line policy edit plus a matching done-gate change, not a schema change.
- Every `unmodelled` mode is listed as a gap, so nothing is assumed silently.

**Negative / trade-offs:**
- A reader must check both the outcome and the policy to know whether a result stops the pipeline.
- Each new check needs a policy entry per tier, even when the answer is `unmodelled`.

**Risks:**
- A policy edit that is not matched by `done_gate()`. Mitigation: the `policy-vs-done-gate` rule refuses the edit on its own, and the compatibility test compares every verdict's policy with the done gate.
- An `unmodelled` entry is taken as safe. Mitigation: `unmodelled` carries "assume: nothing" in the compiled plan, and every entry carries a gap id checked against the WF-010 item in the plan.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
