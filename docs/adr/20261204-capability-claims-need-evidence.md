# 20261204 — A Capability Claim Needs a Quote-Checked Reference, and "Verified" Needs Dated, Versioned Evidence

**Date:** 2026-12-04  
**Status:** Accepted (WF-005 plan approved 2026-12-04; no value is `verified` at contract 0.1.0)  
**Deciders:** WellForge maintainers (WF-005 owner; the maintainer approved the plan on 2026-12-04)  
**Project:** wellforge (`adapters/contract/declarations/*.prompt.json`, `scripts/harness-contract.py`)

---

## Context

The WF-005 spec asks for a statement of what each harness supports, at what level, and how well that has been verified. Today the answers are prose in READMEs, and some cells are silent. The pilot's Copilot checkbox in `copilot/SMOKE-TEST.md` is ticked but records no date and no VS Code or Copilot version, and the WF-003 pilot sessions record the plugin version but not the Claude Code CLI version. A capability table whose cells cannot be traced to what produced them would let an unverified claim look the same as a measured one.

## Decision

We will require every capability in a declaration to state exactly one `level` (`native | emulated | partial | unsupported | unknown`), one `verification` (`declared | verified`) and one `provided_by`, together with at least one `reference` for every level, `unknown` included. A `file` reference is checked by the validator: the path exists, the line range lies within the file, and the quote occurs inside those lines. `verified` requires `evidence` of kind `test`, `recorded_session` or `live_pass`, and a `live_pass` carries a date and a harness version. Host documentation (`doc`, with `url` and `as_of`) can back only `declared`. A capability whose basis is unknown is `unknown`, with a `settle` field naming what would decide it. Verification changes only by a human edit that carries evidence; a conformance-suite result never edits a declaration.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a claim about another system is stored as a bare value, with no pointer to what it was read from or when it was checked. The value then outlives its basis. Nobody can tell whether a `supported` cell was observed, copied from a README, or guessed, and "not supported" looks identical to "never checked". The claim is trusted in proportion to how confident it sounds, not to what backs it.

This shape is symmetric. **Absence claims need evidence as much as presence claims**: an `unsupported` or `unknown` cell is a statement about the other system too, and it needs its own reference to where we looked. On the **read side**, host documentation can be cited, but a page describing what a host is meant to do does not show what it does, so it cannot verify anything. On the **write side**, a generated README that upgrades a row beyond its declaration is the same claim made in a second place without a basis. Within a declaration, a reference whose path exists but whose quoted line has moved is the same failure; the quote check catches it. Recognise it by looking at any cell, flag or table row that states what another system does, and asking whether a line number, a date and a version sit next to it. If they do not, the claim has this shape.

## Options considered

### Option A — Level, verification and quote-checked references for every level, `verified` only with evidence (chosen)

**Pros:**
- An `unknown` cell says where we looked and what would settle it.
- A reference that no longer matches the file fails the check, not a reader's eye.
- Nothing becomes `verified` by a document saying so.

**Cons:**
- Every value costs an authoring step; the first matrix is mostly `unknown`.
- Line numbers in references churn when a README is edited above a quoted line; `refs --fix` relocates them.

### Option B — A boolean `supported` flag (rejected)

**Pros:** one field, easy to read.

**Cons:** cannot represent partial support, cannot tell "checked and absent" from "not checked", and carries no basis.

**Rejected** because it collapses the states the spec needs to keep apart.

### Option C — References only for `native` and `emulated` (rejected)

**Pros:** less authoring for the cells that are usually absent.

**Cons:** `unsupported` and `unknown` would be uncited, so an absence claim is unverifiable and silence reads as "not there".

**Rejected** because absence claims are the ones users rely on most when they choose a harness.

### Option D — Host documentation as verification (rejected)

**Pros:** documentation is easy to find and cite.

**Cons:** documentation states intent. It does not show what the host does at run time, and it changes without a version the repository controls.

**Rejected** because a `doc` reference can back only `declared`; it can never make a value `verified`.

## Consequences

**Positive:**
- An overclaim fails the validator or the prompt suite instead of being discovered by a user.
- The matrix shows declared level and verification exactly as written, with no inference from one to the other.

**Negative / trade-offs:**
- The suite's `not_exercised` outcome never upgrades a value, so a capability can be well tested and still read `declared` until a human records evidence.
- A `verified` value needs a dated live pass, so verification is slower than a boolean.

**Risks:**
- **A correct quote placed on the wrong line, or a quote that appears more than once.** Mitigation: `refs --fix` rewrites line numbers only where the quote occurs exactly once, and otherwise fails.
- **An author treats `declared` as "probably true".** Mitigation: `CONTRACT.md` defines `declared` as "a reference supports this value, no evidence of behaviour".

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
