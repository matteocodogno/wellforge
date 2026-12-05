# 20261205 — The Official Eval Requires Every Task Checked, Because the Done Gate Requires It

**Date:** 2026-12-05  
**Status:** Accepted (WF-006 spec approved 2026-12-05; K6 decided, intentional behaviour change in plugin 2.79.0)  
**Deciders:** WellForge maintainers (WF-006 owner; the maintainer approved the spec and plan on 2026-12-05)  
**Project:** wellforge (`wellforge-plugin/commands/eval.md`, `wellforge-plugin/config/workflows/production.json`, `forge-state.py`)

---

## Context

`/wellforge:eval` writes `eval-report.md`, which `/wellforge:done` reads. Its precondition said "all or nearly all tasks checked", but the done gate requires every task checked and more than zero tasks. An eval run at that precondition could therefore produce a report that the done gate could never accept for the same feature. The spec decided that only the official evaluation is in WF-006's scope, and that diagnostic or intermediate evaluation is a follow-up (WF-011), not a flag added now.

## Decision

We will make the official evaluation, the one `/wellforge:done` reads, refuse to run unless `tasks.md` exists, has at least one task and has every task checked, the same condition the done gate applies. The production definition records this as the evaluate stage's precondition with `for: "official"`. WF-006 adds no `--diagnostic` flag, no `eval-diagnostic.md` and no evaluator diagnostic mode; the schema does not prevent a later value, but none is implemented.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a record is produced under a looser condition than the one the next step applies to it, so the next step can never accept what this step makes, or two records that look alike are taken for one another. The producer's "enough" and the consumer's "all" disagree, and nothing says so until the consumer refuses. A second artifact of the same kind, written for a different purpose, is accepted by a reader that cannot tell which one it is holding.

The symmetric cases: **producer and consumer** — the command that writes a record and the gate that reads it must state the same condition, from the same source; a guard that is weaker than the gate it feeds is this failure in its producing direction. **Official and intermediate** — an early report with the same verdict field and a similar name is the same failure, because the reader cannot tell it from the official one; the official report must be distinguished by what makes it official, not by its name. **Command and skill prose** — a prose sentence that describes the guard ("all or nearly all") and the code that enforces it must agree, or the prose is the thing that runs. Recognise it wherever a command's guard is weaker than the check a later command applies to its output, or where two artifacts share a verdict field and a name stem.

## Options considered

### Option A — Official eval requires every task checked, as the done gate does (chosen)

**Pros:**
- Every official report the eval writes is one the done gate can accept for the same tasks.
- The precondition is recorded as data with `for: "official"`, so a later value can add an intermediate eval with its own precondition.

**Cons:**
- A user who wants an early read on the feature must wait until every task is checked, or stay on plugin 2.78.x (the migration entry says so).
- No early evaluation is offered until WF-011.

### Option B — "All or nearly all" (rejected)

**Pros:** lets the eval run during implementation.

**Cons:** the report the done gate can never accept is still written and is still named "official".

**Rejected** because it produces an artifact that cannot close the feature.

### Option C — A `--diagnostic` flag inside `eval-report.md` (rejected)

**Pros:** one command for both uses.

**Cons:** the done gate would have to learn to tell the two reports apart, and a report that is correct for one reader is wrong for the other.

**Rejected** because it makes the done gate responsible for a distinction the eval should carry; the diagnostic evaluation is deferred to WF-011, where it can be a separate artifact.

## Consequences

**Positive:**
- An official eval PASS and the done gate's "every task checked" condition can no longer disagree about the tasks.
- The behaviour change is recorded in `PLUGIN-MIGRATIONS.md` with the reason and how to keep the old behaviour.

**Negative / trade-offs:**
- The eval waits for implementation to finish, so the "early read" some users wanted is not available.

**Risks:**
- A user runs the eval early and reads the report as final. Mitigation: the command refuses until every task is checked, so the report it writes is always the official one.
- A future diagnostic evaluation reuses the official file name. Mitigation: WF-011 must write a separate artifact; this ADR is cited when it is designed.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
