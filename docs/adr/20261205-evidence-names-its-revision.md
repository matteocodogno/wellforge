# 20261205 — A Verdict Names the Revision It Judged; Invalidation Is Declared, Not Executed

**Date:** 2026-12-05  
**Status:** Accepted (WF-006 spec approved 2026-12-05; K4 decided with the same-revision constraint, AC-1.5)  
**Deciders:** WellForge maintainers (WF-006 owner; the maintainer approved the spec and plan on 2026-12-05)  
**Project:** wellforge (`wellforge-plugin/config/workflows/`, `wellforge-plugin/commands/orchestrate.md`, run trace `wellforge-run/v3`)

---

## Context

The security review and QE currently run at different points relative to each other and to the eval, depending on the command (K4). A verdict such as `verdicts.qe == PASS` is recorded without the code it judged, so two verdicts can be combined as if they were about one revision when they were produced on different ones. The spec requires every verification the definition consumes to name its revision, and parallel stages to name the same immutable revision. It does not require an engine that re-runs a verdict when the code changes; that is a follow-up.

## Decision

We will record, for every verdict a definition consumes, `evidence: {revision, invalidated_by: ["revision-change"]}`, where `revision` is a stage whose output is code; parallel verdicts (no path between their stages) must name the same revision; and the run trace records `revisions` with the `git rev-parse HEAD` each verdict was produced against. Invalidation is declared in the schema and is not executed: WF-006 has no engine that re-checks a verdict when the revision changes.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a result is read as a statement about the current state of something, when it was produced against an earlier state of that thing. Two results made on different snapshots are combined as though they described one object, or a result keeps its meaning after the thing it judged has changed. The status word (PASS, ok, green) travels without the identity of what was judged, so the gap between the judged object and the object now in use is invisible.

The symmetric cases: **parallel and sequential** — two checks that run at the same time on different snapshots are the same failure as one check that runs before a change and is trusted after it; both need the same named revision. **Writer and reader** — the record that is written with a verdict and the gate that reads it must agree on which revision, or the gate reads a verdict for code it did not check. **Create and update** — a verdict recorded once and never re-associated after a later change is still a claim about the old state; the record must say so, even when no engine acts on it yet. **Read-only verdicts** — an evaluation that reads the same code as a check is subject to the same rule. Recognise it wherever a pass/fail, a score or a green status is stored with a timestamp but no identifier of the thing it was about, or where two such results are combined.

## Options considered

### Option A — Every consumed verdict names its revision; parallel verdicts share one; invalidation declared (chosen)

**Pros:**
- Two verdicts can be compared for the revision they judged, not only for their timestamps.
- The schema can express invalidation, so an engine can be added later without a schema change.
- The run trace records the revision additively; existing readers ignore it.

**Cons:**
- Every verdict needs a revision recorded by the producing stage, which adds a step to each command.
- Until an engine exists, a stale verdict is still usable, so the declaration is advisory in effect.

### Option B — Clock-based staleness for every verdict (rejected)

**Pros:** no revision needed; works for any artifact.

**Cons:** a timestamp does not say what the code was, and an unrelated edit or a clock skew changes the answer.

**Rejected** because the failure is about which code was judged, and time is not that identity.

### Option C — An invalidation engine now (rejected)

**Pros:** stale verdicts are removed automatically.

**Cons:** a scheduler and a state store are out of scope for WF-006 (a non-goal), and the engine would be a second runtime path.

**Rejected** for this feature; the declaration is kept, and the engine is a follow-up.

## Consequences

**Positive:**
- The QE and security verdicts of one batch can be shown to refer to the same code, and any mismatch fails the rule `revision-mismatch`.
- The eval's `revisions` entry shows which code the eval judged.

**Negative / trade-offs:**
- Commands record one more field. The trace schema id is unchanged, so old readers need no update.

**Risks:**
- A parallel QE that commits tests after the revision is read. Mitigation: both verdicts name the revision they verified; a later revision is not covered, the same as before, and is recorded as a follow-up.
- The declared invalidation is never executed, so a reader may assume it is. Mitigation: the ADR and the observability skill state that nothing invalidates a verdict automatically yet.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
