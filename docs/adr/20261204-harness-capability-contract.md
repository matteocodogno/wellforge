# 20261204 — The Harness Capability Contract Is Language-Agnostic Data, Versioned 0.x Until Two Runtime Adapters Pass

**Date:** 2026-12-04  
**Status:** Accepted (WF-005 plan approved by the maintainer on 2026-12-04; contract 0.1.0; stays 0.x until the stability gate passes)  
**Deciders:** WellForge maintainers (WF-005 owner; the plan and its settled spec issues SI-1 to SI-6 were approved by the maintainer on 2026-12-04)  
**Project:** wellforge (`adapters/contract/`, `adapters/runtime/`, `docs/HARNESS-CAPABILITIES.md`)

---

## Context

WellForge reaches four hosts (Claude Code, Codex, Copilot, OpenCode) through generated prompt-side adapters. Each host's support claims lived in prose tables in its README, and the tables drifted apart from each other and from the generators. WF-005 needs one checkable statement of what each harness can do, and a runtime interface that a runtime adapter written in another language (WF-005C for Codex, or a Rust or TypeScript adapter later) can implement without reading Python. A contract written as Python classes would tie every future implementer to Python, and declaring 1.0 before any second adapter has passed the suite would freeze an interface that only one fake has ever been tested against.

## Decision

We will define the contract as data and prose, not as code: JSON Schema files and JSON declarations under `adapters/contract/`, plus the human authority `adapters/contract/CONTRACT.md`. Python is one binding, `adapters/runtime/wellforge_harness/`, and it may not add anything the contract does not state. The contract is version 0.1.0 with a version ledger (`versions.json`). It stays 0.x, and may change incompatibly, until two non-test-double `kind: runtime` declarations (`claude-code` and `codex`) pass the runtime conformance suite; only then may 1.0 be declared.

## Failure shape

**What class of mistake does this prevent, stated so it's recognisable somewhere we haven't been yet:** the first implementation of an interface quietly becomes its definition. When the contract is written in the language and types of the first implementer, its shape is decided by accident of that language and by how that one implementation behaves. Every later implementer must either copy the accident or change the host. A version number makes it worse, because it asserts a stability that only one implementation has earned.

This shape is symmetric. On the **write side**, a producer that emits a field existing only in the host language's object (a Python dataclass attribute, not a wire key) is invisible to a consumer written elsewhere. On the **read side**, a consumer that depends on a Python import to understand a declaration is bound to the producer's language. In the **version direction**, declaring stability too early is an outbound promise nobody has tested, and consuming a contract whose stated version does not match the behaviour the implementation actually shows is the inbound case. Recognise it by asking, of any interface spec: can someone who has never run this code, in another language, build a conforming implementation from the written files alone? And: how many independent implementations have passed the suite? If the answers are "only by importing the module" and "one", the interface is an accident of its first implementer.

## Options considered

### Option A — JSON Schema plus JSON declarations plus `CONTRACT.md`, Python as one binding (chosen)

Schemas in `contract/` give the wire shapes; declarations are JSON; `CONTRACT.md` states the lifecycle, the guarantees and the stability rules. An AC-1.3 test forbids the schema files from naming Python or `wellforge_harness`.

**Pros:**
- A non-Python adapter can be built from `contract/` alone.
- The runtime package and the matrix tool need no pyyaml.
- Stability is gated by evidence (two real runtime declarations), not by a version number chosen in advance.

**Cons:**
- The schema validator is hand-written (see the schema-subset ADR), so the contract carries its own checker.
- A declaration cannot be type-checked by an editor the way a Python class can.
- The synchronous interface (see the runtime-interface ADR) must be justified again for any non-Python runtime.

### Option B — Python `Protocol` classes or dataclasses as the contract (rejected)

**Pros:** type checking in the editor; no separate schema to keep in sync.

**Cons:** ties a WF-005C adapter written in another language to Python. The wire shapes would exist only as Python types.

**Rejected** because the contract must be implementable by a runtime adapter in another language.

### Option C — YAML declarations (rejected)

**Pros:** more readable to a human than JSON.

**Cons:** would put pyyaml into the runtime package, which is meant to be stdlib only.

**Rejected** because JSON needs no dependency in the runtime, and the generators, which keep pyyaml, can still read JSON.

### Option D — Declare 1.0 now (rejected)

**Pros:** signals a stable interface to users and implementers.

**Cons:** the interface has been tested against one fake adapter. Any defect a real harness exposes would become a breaking change under a stable version.

**Rejected** because the stability gate exists to prevent freezing an interface that no real runtime has tested.

### Option E — Keep the README prose tables as the capability record (rejected)

**Pros:** nothing new to author; each host's README stays self-contained.

**Cons:** each host's claims are a second, unchecked source, and they already disagree with the generators.

**Rejected** because it is the status quo this contract replaces.

## Consequences

**Positive:**
- Every declaration states all 23 capabilities; a silent cell is a schema failure, not an omission.
- A non-Python runtime adapter can be written and tested against `contract/` without this repository's Python code.
- The version ledger and the stability gate make "1.0" a checkable fact.

**Negative / trade-offs:**
- Two representations exist for the same facts (JSON Schema and `CONTRACT.md`), and a test must keep them in sync in both directions.
- Most cells of the first matrix are `unknown` by design; the matrix is honest, not complete.

**Risks:**
- **The 0.x interface changes under a real adapter.** Mitigation: 0.x is explicitly unstable; the stability gate is a test, and a change between 0.x versions is recorded in `versions.json`.
- **Declarations overclaim** because they are authored from prose. Mitigation: every value is referenced and quote-checked, and only evidence can make a value `verified` (see the capability-claims ADR).

## Addendum (2026-12-05): two additions to contract 0.1 that bind WF-005B/C

- `session_started.data.isolation` (`none` | `worktree` | `sandbox`) is part of the wire
  contract: an adapter reports the isolation it actually applied, and the conformance case for
  isolation compares it with the request. It is optional on the wire so existing streams stay
  valid; the conformance suite requires it. Limitation: the check trusts the adapter's own
  report — an adapter that reports the requested isolation without applying it is not
  detectable by this suite (stated in CONTRACT.md).
- A declaration may carry a top-level `conformance` record (`suite`, `complete`, `date`,
  `path`). Contract 1.0 requires the real runtime declarations (Claude Code, Codex) to carry one
  with `complete: true`; it records a run, it does not prove one, and it never makes a value
  `verified`.

**Rejected:** a per-capability `evidence` entry of kind conformance (evidence kinds belong to
`verified` values, and the 1.0 gate is per adapter); making `isolation` required on the wire in
0.1 (it would invalidate every existing scenario without a version bump).

---

*This ADR was generated during a WellForge spec-driven session. Review and amend before committing.*
