# 20261204 — The Contract Schemas Are Checked by an In-House JSON-Schema Subset Whose Keyword Set a Test Pins

**Date:** 2026-12-04  
**Status:** Accepted (WF-005 plan approved 2026-12-04)  
**Deciders:** WellForge maintainers (WF-005 owner; the maintainer approved the plan on 2026-12-04)  
**Project:** wellforge (`adapters/runtime/wellforge_harness/schema.py`, `scripts/tests/harness-contract.test.py`)

---

## Context

The WF-005 contract is validated by JSON Schema documents: the declaration schema, the runtime wire schema and the fake's scenario schema. The repository forbids new runtime dependencies for this work, so the standard `jsonschema` package is not available. The plugin already contains a minimal schema validator, `validate()` in `wellforge-plugin/scripts/forge-state.py` (around line 80), which is deliberately dependency-free. That code ships as plugin runtime and handles only the `artifacts` schema, so it cannot be shared as it stands. The contract needs a larger keyword set, including `$ref`, `allOf` with `if`/`then`, `pattern` and `additionalProperties`.

## Decision

We will implement a JSON-Schema subset in `adapters/runtime/wellforge_harness/schema.py`, following the pattern of `forge-state.py`'s `validate()` but not its code. The keyword set is exported as `SUPPORTED_KEYWORDS`. A test, `schema_keywords_supported`, walks the declaration, wire and scenario schemas, and fails on any keyword that is in neither `SUPPORTED_KEYWORDS` nor the annotation keywords (such as `description`, `$schema` and the `x-` extensions). A validator matrix tests each supported keyword with at least one positive and one negative case.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** a checker that does not implement a rule in the document it checks reports the document as valid. A schema author writes `"minLength": 1`, or an `allOf` rule, and the validator ignores it. The check is green, and it checked less than the author believes. The divergence between what the document says and what the checker enforces produces no error at all.

This shape is symmetric. On the **schema side**, a keyword added to a schema the validator does not know must fail, not pass. On the **validator side**, a validator that accepts a keyword it implements only partially is the same fault in the other direction: the author believes a constraint holds that is enforced only sometimes. It recurs wherever a check's coverage comes from a list that people must extend by hand, and where the behaviour for an unknown item is "pass": a list of known keywords, a list of checked files, a list of guarded commands. It also recurs in the dependency choice: adding a package whose behaviour the repository does not control widens what is trusted without a test pinning what it does. Recognise it by asking, of any check: what happens to an input the check does not understand? If the answer is "it passes", the check has this shape.

## Options considered

### Option A — An in-house subset validator with its keyword set pinned by a test (chosen)

**Pros:**
- No new dependency.
- An unknown keyword fails the check; a new keyword is a deliberate, tested change.
- The validator is the same stdlib code on every platform the repository tests.

**Cons:**
- The repository maintains a validator it could have imported.
- A schema that uses a legitimate JSON Schema feature outside the subset fails the check. It is not silently accepted.

### Option B — Add the `jsonschema` package (rejected)

**Pros:** a complete, widely used implementation of the standard.

**Cons:** a new dependency, which the spec forbids for this work. Its behaviour is also not pinned by this repository's tests, so a version change could alter what is checked.

**Rejected** because the spec forbids the dependency.

### Option C — Python-coded rules, with no schema (rejected)

**Pros:** simple to write for each case.

**Cons:** the rules live in Python, so a non-Python runtime adapter cannot read them. This defeats the language-agnostic purpose of the contract.

**Rejected** because the schema must be the data another runtime can use.

## Consequences

**Positive:**
- The set of checked keywords is visible in one constant, and changing it requires a test change.
- Schema drift toward an unsupported keyword is caught in the same CI job that runs the contract tests.

**Negative / trade-offs:**
- Every new keyword the contract needs is a validator change, with its own positive and negative tests.
- The subset is smaller than the full standard, so a contributor who is used to `jsonschema` may need to rewrite a rule.

**Risks:**
- **The two validators drift apart.** The plugin's `forge-state.py` and the contract's `schema.py` are separate code. Mitigation: each has its own tests, and the contract validator is the one the WF-005 suite treats as authoritative for the contract.
- **A keyword is added to `SUPPORTED_KEYWORDS` but implemented partially.** Mitigation: the matrix requires a negative case for each keyword, so a partial implementation fails its own test.

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
