# 20270101 — The Trust-Boundary Contract Is Language-Neutral Data Under `adapters/trust/`, Separate From Its Binding and From the Harness Contract

**Date:** 2027-01-01  
**Status:** Accepted (WF-004 plan approved by the operator on 2027-01-01, plan commit `7fb66f4`; spec revision 3a, commit `4cd0e25`)  
**Deciders:** WellForge maintainers (WF-004 owner; the operator approves the plan and the contract PR)  
**Project:** wellforge (`adapters/trust/` in S0; `wellforge-plugin/scripts/trustpolicy/` binding in S1)

---

## Context

WF-004 defines which effects an agent, a delegated profile or an MCP call may cause, and WF-010 (trusted launcher, authorization envelopes) must build on that definition before any enforcement exists. WF-010 is written in a different surface than the Python stdlib binding that WF-004 will ship, so the definition has to be readable without importing Python. The WF-005 harness contract already showed that a contract written as code freezes its first implementer. The trust contract also must not reach users, or force a regeneration of the Codex package, before it is enforced (spec AC-10.2).

## Decision

We will define the trust-boundary contract as data and prose under `adapters/trust/` (contract version `0.1.0`): JSON Schema for the policy instance and the decision records, closed JSON vocabularies, the append-only reason-code ledger, the versions ledger, the WF-010 handoff and `CONTRACT.md` as the human authority. The Python package is one binding and may not add anything the contract does not state. In S0 the contract lives outside `wellforge-plugin/` and outside `adapters/contract/declarations/`, so no shipped file and no harness declaration changes.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a normative file takes its reach from where it sits and from the first thing that reads it, not from what it says and who decided that reach. Inside a shipped artifact it reaches every user and every generated package before anything enforces it. Inside another contract's folder it becomes part of that contract's scope and changes that contract's version for every consumer. Where one runtime can import it, the runtime's classes become the definition. In each case the location or the first implementer decides, and nobody chose it.

This shape is symmetric. On the **write side**, a field that exists only as a host-language attribute and is never serialised is invisible to a consumer elsewhere. On the **read side**, a consumer that must import a module to understand a declaration is bound to its producer's language. On the **outbound** side, publishing a contract into a shipped path promises it to users before it is tested. On the **inbound** side, a consumer that reads its contract from a sibling's declarations inherits that sibling's versioning. Removal is the same shape: a file moved out of a shipped path still shipped in every earlier release. Recognise it by asking, of any new normative file: what ships with it, what regenerates when it changes, and can someone who has never run the code build a conforming implementation from the written files alone? If the location answers "every user" or "one runtime", the location is deciding the contract's reach.

## Options considered

### Option A — JSON Schema, JSON vocabulary and ledgers, `CONTRACT.md` under `adapters/trust/`, Python as one binding (chosen)

The shape is the one in the plan's "Architecture — Shape"; the wire files and their rules are in "API contracts" (`vocabulary.json`, `trust-policy.schema.json`, `decision.schema.json`, `reason-codes.json`, `versions.json`, `handoff/wf010.json`). The binding validates against these files with the existing schema subset validator.

**Pros:**
- WF-010 reads the JSON and `CONTRACT.md`, not the Python classes.
- The S0 PR changes no file under `wellforge-plugin/`, so no hook, guard or generated Codex file changes and the PR is non-operative by construction (AC-10.2).
- The harness contract keeps its version; the trust contract versions independently in `versions.json` (AC-10.3).

**Cons:**
- Two representations of each rule (schema and `CONTRACT.md`) must be kept in sync by tests in both directions.
- The schema keywords are limited to the pinned subset (no `oneOf`, `anyOf`, `format`, `maxItems`), so some constraints are enforced by the binding and the tests, not by the schema alone.
- Nothing exercises the contract until S1 adds the binding; S0 is verified by its own contract tests only.

### Option B — Python classes or dataclasses as the contract (rejected)

**Pros:** editor type checking; one representation only.

**Cons:** a WF-010 implementation in another language would have to reverse-engineer the wire shapes from Python types; the reason codes and effect classes would exist only where the Python module is imported.

**Rejected** because the contract must be consumable by WF-010 without Python, and because the same lesson was recorded for the harness contract (`docs/adr/20261204-harness-capability-contract.md`).

### Option C — Extend `adapters/contract/declarations/` with trust rows (rejected)

**Pros:** one declaration folder; the matrix generator already exists.

**Cons:** those declarations describe harnesses, not execution profiles on a node (the plan's "Enforcement matrix" section). Adding the rows moves the harness contract to 0.3 inside WF-005's scope, and WF-005's consumers would see a version change they did not ask for.

**Rejected** because it mixes two subjects under one version and changes a contract that belongs to another feature.

### Option D — Place the contract in `wellforge-plugin/config/trust/` from S0 (rejected)

**Pros:** the policy instance and the schemas sit where the binding will read them, so there is one move fewer later.

**Cons:** the files ship to every user before any enforcement exists; the change forces regeneration of the Codex package inside `wellforge-plugin/` and the shared files WF-010 also edits (the handoff's `shared_files` list).

**Rejected** because a normative file shipped before it is enforced is a promise nobody has tested, and because it couples S0 to WF-010's edit set.

## Consequences

**Positive:**
- WF-010 can build against `adapters/trust/` in parallel with WF-004 enforcement; the handoff names exactly what it consumes and provides.
- S0 is reviewable and revertible without any runtime or plugin change.
- The binding can be replaced (for example by a non-Python implementation) without changing the contract.

**Negative / trade-offs:**
- The contract carries its own tests and a CONTRACT.md that must match the schemas.
- The binding is a second reader of every rule; drift is caught only by the contract tests and the generated matrix check.

**Risks:**
- **The 0.x contract changes under WF-010.** Mitigation: the compatibility rules in `versions.json` (AC-10.3) and the handoff's `contract_version`; a consumer rejects an unknown major.
- **The binding adds a rule the contract does not state.** Mitigation: the binding is validated against these files, and a rule it enforces that the JSON does not state is treated as a defect in the binding, not as an extension of the contract.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
