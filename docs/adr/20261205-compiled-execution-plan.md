# 20261205 — A Consumer Acts on a Compiled, Hashed Plan, Never on the Definition, the Prose or a Rendering

**Date:** 2026-12-05  
**Status:** Accepted (WF-006 spec and plan approved 2026-12-05; no scheduler exists in WF-006)  
**Deciders:** WellForge maintainers (WF-006 owner; the maintainer approved the spec and plan on 2026-12-05)  
**Project:** wellforge (`wellforge-plugin/config/workflows/compiled/`, `wellforge-plugin/scripts/workflow.py compile`)

---

## Context

The future WF-009 scheduler must not reinterpret orchestration semantics from Markdown, because a model reading prose can decide a different order, a different gate or a different limit than the one the tier defines. A validated definition is therefore compiled into a plan with its own schema (`workflow-plan/0.1`): steps as a DAG, resolved references with content hashes, required capabilities, gate enforcement and limits. The plan must never claim a check that did not run, because a scheduler that trusts it would enforce a pipeline nobody validated.

## Decision

We will compile only fully validated definitions (`validate` exit 0) into a canonical JSON plan, written with sorted keys and a `plan_sha256` over its canonical form, and the plan is the only artifact a scheduler may consume. `compile` refuses an invalid definition (exit 1) or an incompletely validated one (exit 3) and writes nothing in either case. WF-006 adds no reader of the plan at run time.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** an artifact that *looks* authoritative is consumed by something that treats it as the rule, while the basis it was derived from is unknown, partial, or was never checked. The output says "this is what the pipeline does" and the reader believes it, even when the check that would make that true was skipped, or the artifact is a human rendering that was never meant to be executed. The defect is not in the artifact's content; it is in trusting a derived form for a fact that only its source and its check can establish.

The symmetric cases matter most. **Consumer side and producer side:** a plan that a scheduler reads is correct only if the producer refused partial input; the same claim written by a renderer, a hand edit or a second compiler is the same failure. **Rendering as contract:** a Markdown view of a pipeline is for people, and it must say when it is not execution-ready. **Hashes over the wrong bytes:** a hash that covers a whole source file says a comment changed when nothing semantic did, and a hash that covers only the output can be recomputed from a partial input; both make the identifier look stronger than it is. **Output that a missing check still produces:** if an incomplete run can write the same bytes as a complete one, the file cannot be trusted by its contents alone. Recognise it wherever an output file states "enforced", "execution-ready" or "resolved": ask which check produced it, and whether a run that skipped that check could have produced the identical file.

## Options considered

### Option A — Compile validated definitions to a separate hashed plan; the plan is the contract (chosen)

**Pros:**
- A scheduler reads one structure with resolved values, not prose and not the definition.
- Compilation refuses partial validation, so a plan cannot claim unchecked rules.
- Plan hash changes only on a semantic change, because sources are hashed in canonical form.

**Cons:**
- A second schema and a second version to keep in step with the definition schema.
- `procedure.command` is a label; the plan depends on the command's name, not its body, which must be stated in the schema description.

### Option B — The scheduler reads the definitions directly (rejected)

**Pros:** no second artifact.

**Cons:** the scheduler would re-run validation and need every source at run time; a definition is not a resolved plan.

**Rejected** because the scheduler would then depend on the full validator and every canonical source being present at the moment it runs.

### Option C — `render` Markdown as the contract (rejected)

**Pros:** readable by people and by the model.

**Cons:** prose interpretation is what AC-6.5 forbids; a rendering carries no hash and no completeness statement.

**Rejected** because a model reading a rendering reinterprets the pipeline.

### Option D — Hash whole source files (rejected)

**Pros:** simple to compute and easy to explain.

**Cons:** a comment or whitespace edit in `rigor-budgets.yml` changes every plan.

**Rejected** because the plan would churn on edits that do not change any behaviour; canonical content is hashed instead.

### Option E — Compile from partially validated input (rejected)

**Pros:** a plan exists even when pyyaml or `agents/` is absent.

**Cons:** the plan would claim checks that never ran, and a scheduler could not tell.

**Rejected**: the exit-3 state is reported, and `compile` refuses to produce a plan from it.

## Consequences

**Positive:**
- A future scheduler has one input whose completeness is recorded in the file (`validation.complete` is `const: true`).
- Identical inputs give byte-identical plans, so a change to a plan is a visible semantic change.

**Negative / trade-offs:**
- The committed plans under `compiled/` are generated artifacts that must be regenerated with the definitions.
- Shipped adapter layers have no `agents/`, so `validate` exits 3 there and no plan is compiled from them; the committed plans are the execution-ready form.

**Risks:**
- A scheduler (WF-009) reads `procedure.command` as semantics. Mitigation: the schema describes it as informative, and the test that removes `commands/` must produce the same plan.
- A plan that resolves a value from a source changed later without recompiling. Mitigation: `workflow-sync.py check` fails on a stale plan, and each source's canonical hash is recorded in the plan.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
