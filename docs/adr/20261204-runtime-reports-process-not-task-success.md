# 20261204 — The Runtime Reports Process Success Only; Task Success Belongs to Independent Verification

**Date:** 2026-12-04  
**Status:** Accepted (WF-005 plan approved 2026-12-04; enforced by `runtime.schema.json` `result` with `additionalProperties: false`)  
**Deciders:** WellForge maintainers (WF-005 owner; the maintainer approved the plan on 2026-12-04)  
**Project:** wellforge (`adapters/contract/runtime.schema.json`, `adapters/runtime/wellforge_harness/interface.py`)

---

## Context

A runtime adapter starts an agent session in a host and reports what happened. WellForge also judges whether the work was correct, through the quality gates, the QE stage and the eval suite. Both kinds of outcome are naturally called "success", and a result record that carries one `success` field would let a consumer read the runtime's answer as the engineering answer. The spec states that a harness session can exit cleanly while producing wrong work, and that the two must never be conflated. The usage and cost rules of the headless cost ADR already assume that the session's record describes the session, not the work.

## Decision

We will make the runtime's `Result` describe only the execution: `state`, `exit_status`, `process_succeeded` (equal to `state == succeeded`) and the other fields of the execution. `Result` has no verdict, pass/fail or success key other than `process_succeeded`, and the JSON schema for `result` sets `additionalProperties: false`, so any extra key fails validation. Task correctness is an evaluation outcome, recorded by QE, the gates and the eval, and never written into a runtime record.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** one boolean is asked to answer two questions. The first is whether the thing that ran finished normally. The second is whether its output is correct. The first is a fact the runner can observe; the second needs someone to judge the output. Once a runner emits a field called `success`, every consumer reads it as the second answer, and a session that exited cleanly with wrong work is reported as a success.

This shape is symmetric. On the **write side**, the runtime records a field that an evaluator later reads as a verdict. On the **read side**, an evaluator treats a process-ok as work-ok, or reuses an exit code, a timeout or a cost figure as a quality signal. In the **reverse direction**, a verdict gets written back into the runtime record "for convenience", and the record that was meant to describe the session now describes the work. Recognise it by looking at any field named `success`, `passed`, `ok` or `verdict` on a record produced by something that ran, not by something that judged, and by any place where "exited 0" is cited as evidence that the work is right.

## Options considered

### Option A — Execution outcome only; no verdict field; `additionalProperties: false` on `result` (chosen)

**Pros:**
- A consumer cannot read a session's exit as a judgement of the work.
- The evaluation record can change, or be absent, without any change to the runtime.

**Cons:**
- A consumer that needs both facts must join two records.
- The `Result` object is less convenient for a caller that only wants "did it work".

### Option B — A `success` boolean, or a pass/fail value, on `Result` (rejected)

**Pros:** one field answers the question a caller most often asks.

**Cons:** conflates an exited session with correct work. A session that exits 0 after writing nothing useful reads as a success.

**Rejected** because the conflation is the defect the spec asks us to prevent.

## Consequences

**Positive:**
- A runtime result cannot be mistaken for an evaluation result, because it carries no field that could be.
- The runtime's tests can assert `process_succeeded == (state == succeeded)` and that no verdict key appears.

**Negative / trade-offs:**
- Callers that want "did the work succeed" must go to the evaluation record. There is no shortcut through `Result`.
- The `result` schema rejects any key it does not know, so every future field needs a schema change and a version entry.

**Risks:**
- **A future scheduler adds a success field "for its own use".** Mitigation: the Boundaries table in the WF-005 plan names task success as owned by the evaluation component, and the runtime test `no_task_verdict` fails on any such key.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
