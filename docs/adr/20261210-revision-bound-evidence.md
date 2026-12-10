# 20261210 - Verification Evidence Is Reused Only When It Provably Still Applies

**Date:** 2026-12-10  
**Status:** Accepted (implemented for WF-024; replay test 203/0 over 195 historical pairs)  
**Deciders:** WellForge maintainer (WF-024 owner; Phase A decision brief, decisions 1-8)  
**Project:** wellforge (`wellforge-plugin/scripts/forge-state.py`, `wellforge-plugin/config/evidence-policy.yml`)

---

## Context

The done gate judged eval staleness by comparing timestamps: any change outside `specs/` and
`.forge/` made the eval stale, and any change inside them never did. WF-008 ran the full check
suite 64 times, mostly because no rule could say *which* verdicts a change affected. The details,
numbers and fixtures are in `specs/20261210-factory-performance/plan.md` §3; this record does not
repeat them.

## Decision

- A verdict records its **revision** (full sha), **environment** (plugin version; for eval,
  plugin and rubric version), **policy** version and **scope** (`targeted` or `full`).
- A versioned policy classifies paths. Unmatched paths are inputs to every kind; each kind lists
  the classes that do NOT affect it, with a reason.
- Evidence applies at HEAD only if the sha resolves, policy and environment are unchanged, and
  every path changed since (committed or dirty, renames as delete + add) is a non-input of that
  kind or a checkbox/lifecycle-only edit. Anything undecidable is stale.
- Only `full` evidence satisfies the gate. A newer applicable FAIL is never hidden by an older
  PASS. Deterministic failures are never overridden by heuristic or LLM judgment.
- The rule shipped in shadow mode first; a replay against the legacy rule proved it never laxer
  except on the declared non-input classes before `enabled: true` was committed.

## Failure shape

A verdict trusted because "nothing important changed", decided by a person or a model rather than
by a rule over the diff. Recognise it wherever a check is skipped on judgment, or wherever a
documentation, spec or test change is assumed harmless without a declared class.

## Options considered

### Option A - Revision-bound evidence with a declared non-input policy (chosen)
Deterministic, conservative, auditable; reuse is narrow (own reports, traces, other features'
specs, the roadmap) and everything else forces re-verification.

### Option B - Keep the timestamp rule
Rejected: laxer on spec and task edits after an eval (11 replay cases), and gives no basis for
targeted re-verification.

### Option C - Let the verifying agent judge impact
Rejected: an LLM override of a deterministic result is exactly the failure shape above.

## Consequences

- A feature in flight across the upgrade re-runs QE and security once: traces started after
  `enabled_since` without an `evidence` record count as targeted.
- The gain is mechanical reuse and targeted remediation rounds, not a relaxed gate.
