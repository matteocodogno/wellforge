# 20261204 — Conformance Has a Third Outcome, `not_exercised`; `ok` Means No Failures, Never Verified

**Date:** 2026-12-04  
**Status:** Accepted (WF-005 plan approved 2026-12-04; recorded as an ADR candidate by the T5 conformance suite)  
**Deciders:** WellForge maintainers (WF-005 owner)  
**Project:** wellforge (`adapters/runtime/wellforge_harness/conformance/`, `adapters/contract/CONTRACT.md`)

---

## Context

The runtime conformance suite drives an adapter through the cases its declaration calls for. Some cases cannot run: the contract version has no operation that can exercise the capability (a hook decision, a checkpoint, a budget), or the adapter did not supply the probe or hook a case needs, or a capability the case relies on is declared `unsupported`. A two-outcome suite (`pass` or `fail`) has to put those cases somewhere. Putting them under `pass` makes a suite that exercised half the contract report a clean sheet. Dropping them from the report makes the gap invisible. Meanwhile a declaration already has a `verification` field, `declared` or `verified`, and the report's `ok` flag sits next to it and invites the same reading ("ok, so verified").

## Decision

A conformance case has three outcomes: `pass`, `fail` and `not_exercised`. They are counted separately and never merged. `not_exercised` is never counted, printed or summarised as a pass, and a report names every not-exercised case and why. `SuiteReport.ok` means exactly "no case failed": the adapter conforms where it was exercised. It never means verified. A declaration's `verification` changes from `declared` to `verified` only by a human edit that carries evidence (a test, a recorded session or a dated live pass); no suite run rewrites it, and representability (the capability exists in the catalogue) implies no level and no outcome.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a summary that folds "not checked" into "checked and fine". Any report whose only categories are good and bad forces the unchecked into one of them, and the cheaper one wins: a green count with nothing behind it. The same shape appears wherever a check can be skipped for a reason that is not the subject's fault: a linter that skips a file type it has no rule for, a coverage tool that ignores a file nothing imports, a test that returns early when a service is missing.

The shape is symmetric. **Reading a pass as a verification** is the consumer's half: a green `ok` is taken as a claim about the adapter, when it is only a claim about the cases that ran. **Reading a gap as a pass** is the producer's half. Recognise it by asking, of any pass/fail report, where a check that did not run is listed. If the answer is "nowhere" or "as a pass", the report cannot tell a fully exercised subject from a barely exercised one.

## Options considered

### Option A — A third outcome, `not_exercised`; `ok` means no failures and never verified (chosen)

**Pros:**
- A suite that exercised a third of the contract says so, by case name and reason.
- `ok` stays a cheap, honest gate (nothing failed) without being mistaken for evidence.
- The gap list is the to-do list for the next contract version or the next adapter.

**Cons:**
- Every consumer reads three counts, not one.
- A fully green `ok` run can still carry many not-exercised cases, which some readers will find unsatisfying.

### Option B — Count unexercised cases as passes (rejected)

**Pros:** a single green number, and a suite that is never "incomplete".

**Cons:** a capability nobody could test would count as tested, and the first real adapter would inherit a clean bill for behaviour no case ever looked at.

**Rejected** because it converts the absence of a check into evidence.

### Option C — Skip unexercised cases silently (rejected)

**Pros:** the report is short and only lists what ran.

**Cons:** nothing distinguishes "this case passed" from "this case does not exist for this adapter", so a probe removed from a fixture makes the suite smaller and still green.

**Rejected** because a shrinking suite looks identical to a healthy one. `harness-conformance.test.py` (`missing_probe_transcript_or_hook_is_not_exercised`) pins that a fixture with missing probes reports each missing case by name.

## Consequences

**Positive:**
- `ok` and `verification` are separate facts and cannot be confused in a report, in a declaration or in the matrix.
- The two real runtime adapters (WF-005B, WF-005C) can be told apart from the fake by what they leave unexercised, and contract 1.0 can require that list to be justified.

**Negative / trade-offs:**
- The report is longer, and a reader has to look at the `not exercised` line, not only at the verdict.
- Whether a not-exercised list is acceptable for 1.0 is a human judgement, not a number.

**Risks:**
- **A consumer reads `ok` as "verified" anyway.** Mitigation: `format_report` ends an ok verdict with "this is not a claim of verification" and never lists a not-exercised case among the passed ones; `harness-conformance.test.py` pins both (`not_exercised_never_passes`, `representability_implies_nothing`).
- **An adapter drops a probe to make a case disappear.** Mitigation: a missing probe makes its case `not_exercised` by name, so the removal is visible in the report rather than hidden in the pass count.

## Addendum (2026-12-04): completeness is a third axis

A suite can be `ok` (no failures) while a declared capability was never exercised, because its
probe was missing. That is honest — nothing unexercised is counted as passed — but it lets a
real runtime adapter look finished without exercising what it declares. The report therefore
carries a separate `complete` flag and a `lacking_coverage` list: `complete` is true only when
every capability declared `native`, `emulated` or `partial` that has an operation in contract
0.1 has a passing behaviour case and no failing one. Declaration-only cases (U, S, N, K) and a
cancel after the terminal (L2) cover nothing; a failing behaviour case uncovers its capability.
`ok` keeps its meaning. WF-005B and WF-005C must reach `complete: true`.

**Rejected:** turning a missing probe into a failure (it would change the approved `ok`
semantics and conflate "defective" with "untested"); leaving completeness to a human reading
the not-exercised list (it is mechanical and should not depend on attention).

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
