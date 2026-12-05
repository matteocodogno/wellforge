# 20261205 — Pipeline Tiers Are Versioned, Closed JSON Data, Checked by Named Rules

**Date:** 2026-12-05  
**Status:** Accepted (WF-006 spec and plan approved 2026-12-05; schema `workflow/0.1` is not stable)  
**Deciders:** WellForge maintainers (WF-006 owner; the maintainer approved the spec and plan on 2026-12-05)  
**Project:** wellforge (`wellforge-plugin/config/workflows/`, `wellforge-plugin/scripts/workflow.py`)

---

## Context

The tier pipelines (which stages run, which role runs each, what each reads and writes, where the human gates sit, which checks block, how many fix rounds are allowed) exist only as prose in about ten documents. A read-only map of the checkout found ten conflicts between them (K1 to K9), and nothing validates a pipeline: no script checks that dependencies are acyclic, that a role can perform the stage it is given, that a tier keeps the security floor, or that a definition cannot lower rigor. The spec asks for one machine-checkable source per tier that a reviewer can diff.

## Decision

We will express each tier pipeline as a closed JSON document (`workflow/0.1`, `additionalProperties: false` everywhere) under `wellforge-plugin/config/workflows/`, and validate it with `workflow.py validate`, which runs a fixed list of 35 named plan rules. Every value that already has a canonical source (roles, tiers, statuses, gate conditions, budgets, model tiers, security triggers) is referenced by name and never copied into the definition. JSON was chosen over YAML because the shape checks run on the standard library and there is no implicit typing.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a rule that governs behaviour is stored where its meaning lives only in a reader's head: a key whose meaning is in a comment, a README or a sentence of prose, a value that a parser coerces to something other than what it reads as, or a misspelt key that is silently ignored. A change that a reviewer would catch in prose then passes unnoticed in the data, and the reverse. The defect is that nothing checks the statement against its own rules, so an error that looks like a valid statement is accepted.

The symmetric cases are the ones that get missed. **Write side, not only read side:** a definition that accepts an unknown key is wrong when someone *writes* it, not only when a consumer reads it, so the closed schema is checked on every edit. **Restatement is the same failure in a new place:** a definition that copies a budget or a model id from its canonical file holds a second value that the first can change under it, so the restatement test rejects copied values in free text as well as in structured fields. **Mapping in both directions:** a prose rule compared against data is checked on both sides, so a key the prose never mentions is as suspect as a value the data never states. Recognise it wherever a structured file carries meaning: a config whose unknown keys pass, a YAML or TOML scalar that is not what it reads as, a number or name in a definition that also appears in another file.

## Options considered

### Option A — Closed JSON definitions, referenced sources, named plan rules (chosen)

**Pros:**
- Shape checks run on the standard library; no implicit typing.
- Every rejection names a rule, a JSON location and an expected value (AC-2.5), so a failing rule has a single place to look.
- Closed schema plus a restatement test stop typos and copied values.

**Cons:**
- JSON has no comments, so rationale goes into `decisions[]` text and the plan rules' messages.
- Two shapes to keep in step (schema and plan rules) for the same tier.

### Option B — YAML definitions (rejected)

**Pros:** comments, and the repository already reads YAML configs.

**Cons:** the shape checks would need pyyaml, which is absent in some shipped contexts; YAML's implicit typing turns some plain values into other types, so a value can read one way and validate another.

**Rejected** because a check that silently needs an optional dependency, or a value that parses differently than it reads, is the failure this decision exists to prevent.

### Option C — A Python DSL (rejected)

**Pros:** full expressiveness; functions for derived values.

**Cons:** a definition becomes logic, which the validator must execute rather than check; a definition that runs code cannot be checked for completeness.

**Rejected** because a pipeline is a set of facts that can be checked; logic is what the validator has to interpret.

### Option D — Extend `forge-state.py` to hold the pipeline (rejected)

**Pros:** `forge-state.py` already holds gate conditions and reads the artifacts.

**Cons:** it reports state; it does not define a process. Putting the pipeline there would mix a reporter with a definition.

**Rejected** because the definition and the reporter would then change for different reasons.

## Consequences

**Positive:**
- Each tier's pipeline is one diffable file with a golden rendering (AC-3.1).
- A definition that lowers rigor, drops the security floor or lets an agent approve its own gate is rejected before it is merged.

**Negative / trade-offs:**
- Changing a pipeline is a data edit plus a golden regeneration, so a small wording change now touches more files.
- Schema version `workflow/0.1` is explicitly not stable; a later version needs an approved migration.

**Risks:**
- A definition that is valid but wrong, because the plan rules do not model the behaviour. Mitigation: the mode-evidence and prose tests (AC-3.4, AC-4.2) compare the data with the commands and the hooks, and gaps are recorded for WF-010.
- The validator runs with an incomplete set of sources. Mitigation: exit 3 means "incomplete", never a pass (see the compiled-plan ADR).

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
