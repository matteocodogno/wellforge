---
spec: 20261204
status: approved
approved: 2026-12-04
approved_by: maintainer
---

# Plan: Harness capability contract (WF-005)

> Read at `6d1bbd8` (branch `wf005-harness-contract`). Every path below was opened; line numbers
> are from that commit. The spec is approved. The **Spec issues** SI-1 to SI-6 were settled by
> the maintainer on 2026-12-04, with binding clarifications, and this revision folds them in.

## Spec issues — settled by the maintainer on 2026-12-04

The maintainer accepted the four SI recommendations and added binding clarifications. They are
recorded here as plan decisions. spec.md is unchanged, because none of them changes an AC's
observable outcome. Each one either narrows how an AC is read or adds a test.

- **SI-1 (AC-6.1, Codex): the curated list is kept and checked, not derived.**
  `adapters/codex/generate.py:472-475` is a hand-picked set of eight **command** skills
  (`status`, `spec`, `plan`, `tasks`, `implement`, `orchestrate`, `done`, `doctor`). It is
  intentional guidance, kept separate from the command registry (`commands/*.md`). The agent list
  in the same text is already derived (`agent_list` from `_AGENT_NAMES`, `generate.py:450,476`).
  - **Decision:** the eight move into one constant, `CURATED_COMMANDS` (name plus optional
    gloss), next to `guide_text()`. Before any file is written, generation **fails** when a
    curated name is not in `canonical.commands(plugin)`, and the error names it.
  - Adding a command to the registry needs **no** change to the curated list. The guide's
    `{len(commands)} in all` keeps counting the registry.
  - The rendered text stays byte-identical, so regenerating `wellforge-codex-plugin/` is
    expected to produce no diff.
  - For Codex, AC-6.1 is therefore met as "checked against the canonical files". For the
    Copilot agent roles it is "derived".
- **SI-2 (AC-4.1 vs AC-1.4): three concepts stay separate, and `not_exercised` is never a
  pass.** The three concepts are:
  - (a) **contract representability**: the capability exists in the catalogue, and
    `x-exercised-in` says which operation of the contract version can exercise it, or none.
  - (b) **declared support level**: `level` in a declaration.
  - (c) **verification status**: `verification` in a declaration, `declared | verified`.

  The conformance suite produces a fourth, separate thing: a per-case **verification outcome**,
  `pass | fail | not_exercised`. A capability with no 0.1 operation, at any declared level, gets
  `not_exercised`.
  - That outcome is never counted, printed or summarised as a pass.
  - It never changes a declaration. Verification changes only by a human edit that carries
    evidence.
  - Nothing is inferred from representability. There are no default levels (every capability
    must be stated), and the matrix shows the declared level and verification exactly as written.
- **SI-3 (AC-2.2): the lifecycle is strict and fully specified.**
  - A failure **before session creation** makes `start()`/`resume()` raise a structured
    `AdapterError`, and no execution survives. `start()` returns only after the adapter has
    observed session creation.
  - `cancel()` on a `pending` execution raises `AdapterError(invalid_state, retryable=True)`.
    "Returns a retryable `invalid_state`" is realised as a raised structured error, like every
    other error in the interface. See the report back.
  - **`retryable` is defined** as "the same call may succeed after a relevant state transition".
    It does not mean "retry immediately" or "retry indefinitely". Adapters never retry by
    themselves.
  - **Runtime session cancellation** (`cancel(execution_id)`, for an execution that exists) is
    separate from **scheduler/factory task cancellation** (a future component cancelling a queued
    task before any harness session exists). See **Boundaries for future components**.
  - The full transition table, the invalid operations per state, and repeated-cancel semantics
    are under API contracts. Each has a deterministic test.
- **SI-4 (AC-3.1 / AC-4.1 / AC-2.2): every event carries its provenance, and an interruption is
  reported as an `interrupted` terminal state, never folded into another state.**
  - Every event carries `source: harness | adapter`.
  - When a started session's stream closes with no terminal event, or with a malformed one, the
    adapter emits a **synthetic `session_ended{state: interrupted}` with `source: adapter`** and
    a structured `reason`.
  - Enforced and tested for started sessions observed through termination:
    - exactly one terminal event;
    - no events after it;
    - provenance on every event;
    - no fabricated harness events;
    - interrupted is never silently converted to success;
    - no automatic retries inside the adapter.
  - Duplicate terminal events are handled explicitly (the first one wins, plus a
    `protocol_violation` error event, see API).
  - The contract documents that an **adapter process crash** may prevent a terminal event from
    ever being delivered. Durable recovery and reconciliation of orphaned executions belong to
    the future control plane.
  - Execution outcomes (`State`) stay separate from engineering evaluation outcomes (QE, the
    gates, the eval).
- **SI-5 (minor, factual):** the Copilot and OpenCode "NOT ported" lines go to **stdout**
  (`copilot/generate.py:526-528`, `opencode/generate.py:285-287`), not stderr. AC-2.3 already
  says "generated output or the generator's report", so the plan reads both streams.
- **SI-6 (scope of AC-6.2 "10"):** besides `opencode/SMOKE-TEST.md:55` and
  `codex/SMOKE-TEST.md:85`, there are `copilot/SMOKE-TEST.md:42` and `:61`, and
  `docs/plans/MULTI-TOOL-SUPPORT.md:39`. The plan corrects all five. Dated historical records are
  left as they are, because they describe what was true then: `PLAN-copilot-adapter.md:92`,
  `GAP-ANALYSIS-google-sdlc.md:195`, `WF-001-baseline-audit.md:138`.

**Scope (binding):** WF-005 adds no scheduler, persistence, recovery or policy-engine
functionality. **Boundaries for future components** below only names where those components
attach.

Findings (no amendment needed):

- **F-1:** no user-facing value can start as `verified`. The Copilot pass in
  `copilot/SMOKE-TEST.md` is ticked but records no date or VS Code/Copilot version. The WF-003
  pilot sessions (`docs/pilot/data/sessions-*.json`) record the plugin version but not the Claude
  Code CLI version. AC-1.2 needs both. Both are cited as references, and every prompt-adapter
  value starts as `declared`.
- **F-2 (Groma, for its owner, not edited):**
  - `groma/groups/agent-plugin-content-agents.md` lists 10 agents, and there is no
    `agent-scout` component under `groma/systems/wellforge/containers/agent-plugin-content/components/`.
  - `adapter-generators` will not know `adapters/contract/`, `adapters/runtime/` or
    `adapters/canonical.py`.
  - These are recorded in PLAN.md Phase 53 under "Findings for the Groma owner".

## Overlap with existing adapter code (read before designing)

| Existing | What it does today | Decision |
|---|---|---|
| `adapters/smoke-test.py` a–g, `ADAPTERS` layout, `plugin_inventory()`, `declared_absent()` | Checks generated output. Coverage is artifact-level (each canonical command, agent and skill has a counterpart, or is listed in the README's `wellforge-adapter-coverage` block). | **Stays unchanged.** **Reused:** the new tests import its `ADAPTERS` (where each adapter writes its agents, one source of the layout) and `declared_absent()`. Artifact coverage is not capability. Merging the coverage block into the declarations was rejected, because it would change the smoke-test inputs for no gain. |
| Generator notes: `copilot/generate.py:217-219`, `opencode/generate.py:93-94`, `codex/generate.py:287-288` | Per-agent notes saying a tool denial cannot be represented. | **Stay.** Declarations quote them as `notices` and the prompt suite checks them. |
| Hand-written "NOT ported:" summaries: `copilot/generate.py:526-528`, `opencode/generate.py:285-287` | Prose summary of the gaps. | **Replaced** by a summary derived from the declaration (`contract.report_lines()`), printed by all three generators. |
| README "Support tier (honest)" sections (`codex/README.md:95-135`, `opencode/README.md:32-52`, `copilot/README.md:43-69`) | Per-hook port tables plus prose capability claims. | Capability-level prose is **replaced** by a generated block. The **per-hook tables stay** as the record of WellForge guarantees per hook, and are **cross-checked** (AC-5.2 rule below). |
| `wellforge-adapter-coverage` blocks (all empty) | Declared artifact gaps. | **Stay.** The prompt suite adds one rule: a non-empty `intentionally_absent.skills` forbids `skills: native`. |
| Agent-set logic, three copies: `copilot/generate.py:225-248,508-509`, `opencode/generate.py:100-115,272-273`, `codex/generate.py:275-302,675-676` | Each generator globs `agents/*.md`, some using `fm.name`, some the filename. | **Consolidated** into `adapters/canonical.py`. The output does not change. |
| `_ROOT_INSTRUCTIONS` roles (`copilot/generate.py:262-266`), `guide_text()` commands (`codex/generate.py:472-475`) | Hand-kept lists. | Copilot roles: **replaced** by a list derived from `agents/*.md`. Codex curated commands: **kept** as intentional guidance in `CURATED_COMMANDS`, **checked** against `commands/*.md` at generation (SI-1). |
| `forge-state.py:80-125` `validate()` | A minimal JSON-Schema subset, deliberately with no dependency. | **Pattern reused, code not shared.** It is shipped plugin runtime and specific to `artifacts`. The contract's validator supports a slightly larger subset, pinned by a test. |
| `scripts/tests/codex-plugin.test.py` | Regenerates into a temp dir and diffs against the committed package. | **Stays**. AC-6.3 depends on it. **Pattern reused** for the matrix drift check. |
| `docs/adr/20261203-headless-session-cost-accounting.md`, `docs/pilot/` | Cumulative cost rule, live `claude -p` evidence. | The **rule is adopted** as the contract's `usage` semantics (guarantee `usage-cumulative`). The **pilot data is cited** as references in the Claude Code declaration. |
| `scripts/tests/codex-hooks.test.py` | Drives the Codex runner with Codex-shaped payloads. | **Cited as evidence of WellForge's runner**, not of Codex honouring it. Codex `hooks.*` stay `declared`. |
| `docs/plans/MULTI-TOOL-SUPPORT.md:21-28` | A fourth prose capability table, now stale (for example "Codex: lifecycle hooks ✗"). | **Not rewritten.** A banner points to the matrix as the current record, and the "10" at line 39 is fixed. |
| Runtime driver | None in the repo. The pilot driver `run.sh` is outside it (`docs/pilot/EVIDENCE.md:394-420`). | Nothing to replace. `adapters/runtime/` is new. |

## Architecture

**Groma components touched:**
- `adapter-generators` (`copilot-generate`, `opencode-generate`, `codex-generate`, `smoke-test`
  read-only, `deterministic` untouched)
- `plugin-drift-guards` (`check-docs` is not edited, but it must accept the new tests)
- `repo-release-and-ci` (`ci.yml`, `check-all.sh`)

New elements are not in Groma yet (F-2).

```
adapters/
  README.md                         NEW  the two kinds of adapter (prompt vs runtime), links
  canonical.py                      NEW  agents(plugin) / commands(plugin): THE canonical sets
  contract/                         NEW  language-agnostic; data + doc only, no code
    CONTRACT.md                          the contract document (human authority, version 0.1.0)
    harness-declaration.schema.json      JSON Schema for a declaration (= the capability catalogue)
    runtime.schema.json                  wire shapes: event, error, usage, artifact, result
    versions.json                        version ledger: version → capability ids
    declarations/
      claude-code.prompt.json  codex.prompt.json  copilot.prompt.json  opencode.prompt.json
      fake.runtime.json                  test_double: true
  runtime/                          NEW  Python 3, stdlib only — ONE implementation of the contract
    README.md
    wellforge_harness/
      __init__.py                        CONTRACT_VERSION = "0.1.0", re-exports
      schema.py                          JSON-Schema subset validator + SUPPORTED_KEYWORDS
      contract.py                        load / validate / query declarations, check references,
                                         report_lines() for generators
      interface.py                       RuntimeAdapter ABC + value types + lifecycle
      errors.py                          ErrorCode, ErrorInfo, AdapterError, Unsupported
      fake/        adapter.py, fixture.py, scenario.schema.json, scenarios/*.json
      conformance/ runtime_suite.py, prompt_suite.py, report.py
  codex/ copilot/ opencode/         generate.py: canonical.py + derived capability report;
                                    README.md: generated capability block + matrix link
scripts/harness-contract.py         NEW  CLI: validate | refs [--fix] | matrix [--write|--check] | sync
docs/HARNESS-CAPABILITIES.md        NEW  generated matrix (committed, drift-checked)
scripts/tests/harness-contract.test.py   harness-runtime.test.py   harness-conformance.test.py
scripts/tests/harness-matrix.test.py     adapter-agents.test.py    (all NEW)
```

**How the layers separate:**
- **Declarations** (data): `contract/declarations/`.
- **Interface**: `contract/*.schema.json` + `CONTRACT.md`. The Python binding is
  `wellforge_harness/{interface,errors,contract,schema}.py`.
- **Concrete implementations**: `wellforge_harness/fake/` and, later, WF-005B/C.
- **The suite** (`conformance/`) imports the interface only, never `fake`. A static test
  enforces this.

**Flow:**
1. `scripts/harness-contract.py` and the tests load declarations through
   `wellforge_harness.contract`, which validates them with `schema.py`.
2. The generators import `contract.report_lines()` (`sys.path` insert of `adapters/runtime`,
   the same mechanism as their existing `import deterministic`). They print the derived
   summary.
3. The prompt suite runs each generator and checks the summary and the declared `notices`.
4. The runtime suite drives any `RuntimeAdapter` through a fixture supplied by the adapter.
5. The matrix renderer turns the declarations into `docs/HARNESS-CAPABILITIES.md` and one block
   per adapter README.

**Why this shape:**
- Python is the only language the repo's tooling uses, but the contract a Rust or TypeScript
  adapter would need is entirely in `contract/` (the schemas give wire shapes, not Python
  types). An AC-1.3 test forbids the schema files from mentioning Python or `wellforge_harness`.
- Declarations are **JSON**. The runtime package and the matrix tool then need no pyyaml, which
  is what the maintainer asked us to check. Only the generators, unchanged in this respect, keep
  pyyaml.
- The package is named `wellforge_harness`, not `wellforge_runtime`, because prompt-side
  generators import its `contract` module too. That consumer is read-only and runs at
  generation time; nothing from the package is shipped into generated output (AC-3.3 test).

**Decisions recorded as ADR candidates** (predicted paths, see the end of this plan):
- `docs/adr/20261204-harness-capability-contract.md`
- `docs/adr/20261204-capability-claims-need-evidence.md`
- `docs/adr/20261204-runtime-reports-process-not-task-success.md`
- `docs/adr/20261204-adapter-observed-terminal-events.md`
- `docs/adr/20261204-contract-schema-subset-validator.md`
- `docs/adr/20261204-runtime-interface-synchronous-iterator.md`
- `docs/adr/20261204-retryable-means-after-a-state-transition.md`

**Existing ADRs this plan builds on:**
- `20261203-headless-session-cost-accounting` (the usage rule)
- `20261202-guard-degraded-mode` (guarantee `guards-fail-closed`)
- `20261203-release-checklist-pinned-by-test` (a reference a document cannot resolve is a
  fault, hence quote-checked references)
- `20261203-pilot-evidence-in-repo` (error `cause` is truncated, and declarations never
  copy raw logs)

### Capability catalogue (contract 0.1.0): 23 ids, every declaration must state all of them

| AC-1.4 category | Capability ids (★ = named in AC-1.1) | Operation in the 0.1 runtime interface |
|---|---|---|
| Headless execution, structured output | `start`★, `structured_output` | `start()`; events are typed records |
| Lifecycle, cancellation, timeouts | `cancel`★, `timeout` | `cancel()`; `StartRequest.timeout_s` |
| Session identity, checkpointing, resume | `resume`★, `checkpoint` | `resume()`; none for checkpoint |
| Streaming events, structured errors | `events`★, `errors` | `events()`; `error` events / `AdapterError` |
| Workspace and execution isolation | `isolation`★ | `StartRequest.isolation` |
| Permissions, credentials, approval modes | `tool_permissions`★, `hooks.block`★, `hooks.ask`★, `approval_modes`, `credentials` | `StartRequest.permissions` → `permission_decision`; the rest: none |
| Token usage, cost, budget | `usage`★, `budget` | `usage()`, `usage` events; none for budget |
| Context injection, skills, MCP, artifacts | `context_injection`, `skills`, `mcp`★, `subagents.parallel`★, `artifacts` | `Result.artifacts`; the rest: none |
| Execution results, evaluation evidence | `result`, `evaluation_evidence` | `result()`; none for evaluation evidence |

Each property also carries `x-exercised-in` (the 0.1 operation that can exercise it, or `null`).
That is the **representability** fact, and it is kept apart from any declaration's level and
verification (SI-2).

The schema's `capabilities` object lists these as `required` with `additionalProperties: false`,
so a declaration can never stay silent on one (this is the spec's "silent cells" problem). Each
property carries `description` (its meaning) and `x-category`. `CONTRACT.md` has one
`### \`<id>\`` section per id, and a test keeps the two in sync both ways. This mirrors the
spec-frontmatter enum ↔ SKILL.md check in `check-docs.py` §7 (from line 104).

### WellForge guarantees catalogue (AC-1.5)

A guarantee is something WellForge enforces **on top of** a harness, never a harness property.
The ids are a closed enum in the schema, and each one is defined in `CONTRACT.md` with its
source:

| id | Source |
|---|---|
| `guards-fail-closed` | ADR 20261202 |
| `usage-cumulative` | ADR 20261203; runtime adapters convert increments to session-cumulative |
| `sequential-dispatch-fallback` | `worktree-isolation` skill Fallback |
| `lifecycle-gates` | post-spec-guard / `/wf-done` |
| `ci-gates-backstop` | the reusable CI gates |
| `process-not-task-success` | AC-2.2b |

## Data model

No database, so the "data model" is four file formats. All are JSON, validated by
`wellforge_harness.schema`, and none needs a migration (new files). Versioning is under
**Versioning** below.

### `harness-declaration.schema.json`: outline (subset keywords only)

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://wellforge.dev/schemas/harness-declaration.schema.json",
  "title": "WellForge harness capability declaration",
  "x-contract-version": "0.1.0",
  "type": "object",
  "additionalProperties": false,
  "required": ["contract_version", "harness", "display_name", "kind", "test_double",
               "harness_version", "implementation", "capabilities"],
  "properties": {
    "contract_version": { "enum": ["0.1.0"] },
    "harness":          { "$ref": "#/$defs/slug" },
    "display_name":     { "type": "string", "minLength": 1 },
    "kind":             { "enum": ["prompt", "runtime"] },
    "test_double":      { "type": "boolean" },
    "harness_version":  { "type": "string", "minLength": 1,
                          "description": "host version described, e.g. 'as documented 2026-10'" },
    "implementation": {
      "type": "object", "additionalProperties": false, "required": ["kind", "path"],
      "properties": { "kind": { "enum": ["plugin", "generator", "module"] },
                      "path": { "type": "string", "minLength": 1 } } },
    "capabilities": {
      "type": "object", "additionalProperties": false,
      "required": ["start", "structured_output", "events", "errors", "cancel", "timeout",
                   "resume", "checkpoint", "isolation", "tool_permissions", "hooks.block",
                   "hooks.ask", "approval_modes", "credentials", "usage", "budget",
                   "context_injection", "skills", "mcp", "subagents.parallel", "artifacts",
                   "result", "evaluation_evidence"],
      "properties": {
        "start": { "$ref": "#/$defs/capability", "x-category": "headless-execution",
                   "description": "Open a session for an agent or command with a prompt, a working directory and a permission profile." }
        /* … one property per id, same form … */
      } }
  },
  "allOf": [
    { "if": { "properties": { "kind": { "const": "prompt" } } },
      "then": { "properties": { "implementation": { "properties": {
        "kind": { "enum": ["plugin", "generator"] } } } } } },
    { "if": { "properties": { "kind": { "const": "runtime" } } },
      "then": { "properties": { "implementation": { "properties": {
        "kind": { "const": "module" } } } } } }
  ],
  "$defs": {
    "slug": { "type": "string", "pattern": "^[a-z0-9]+(-[a-z0-9]+)*$" },
    "date": { "type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$" },
    "level":        { "enum": ["native", "emulated", "partial", "unsupported", "unknown"] },
    "verification": { "enum": ["declared", "verified"] },
    "provided_by":  { "enum": ["harness", "wellforge", "none"] },
    "guarantee":    { "enum": ["guards-fail-closed", "usage-cumulative",
                               "sequential-dispatch-fallback", "lifecycle-gates",
                               "ci-gates-backstop", "process-not-task-success"] },
    "reference": {
      "type": "object", "additionalProperties": false, "required": ["kind"],
      "properties": {
        "kind":  { "enum": ["file", "doc"] },
        "path":  { "type": "string", "minLength": 1 },
        "lines": { "type": "string", "pattern": "^[0-9]+(-[0-9]+)?$" },
        "quote": { "type": "string", "minLength": 3 },
        "url":   { "type": "string", "pattern": "^https://" },
        "as_of": { "$ref": "#/$defs/date" } },
      "allOf": [
        { "if": { "properties": { "kind": { "const": "file" } } },
          "then": { "required": ["path", "lines", "quote"] } },
        { "if": { "properties": { "kind": { "const": "doc" } } },
          "then": { "required": ["url", "as_of"] } } ] },
    "evidence": {
      "type": "object", "additionalProperties": false, "required": ["kind"],
      "properties": {
        "kind": { "enum": ["test", "recorded_session", "live_pass"] },
        "path": { "type": "string", "minLength": 1 },
        "date": { "$ref": "#/$defs/date" },
        "harness_version": { "type": "string", "minLength": 1 },
        "note": { "type": "string" } },
      "allOf": [
        { "if": { "properties": { "kind": { "enum": ["test", "recorded_session"] } } },
          "then": { "required": ["path"] } },
        { "if": { "properties": { "kind": { "const": "live_pass" } } },
          "then": { "required": ["date", "harness_version"] } } ] },
    "notice": {
      "type": "object", "additionalProperties": false, "required": ["in", "text"],
      "properties": { "in": { "enum": ["report", "output"] },
                      "path": { "type": "string", "minLength": 1 },
                      "text": { "type": "string", "minLength": 3 } },
      "allOf": [ { "if": { "properties": { "in": { "const": "output" } } },
                   "then": { "required": ["path"] } } ] },
    "capability": {
      "type": "object", "additionalProperties": false,
      "required": ["level", "verification", "provided_by", "references"],
      "properties": {
        "level": { "$ref": "#/$defs/level" },
        "verification": { "$ref": "#/$defs/verification" },
        "provided_by": { "$ref": "#/$defs/provided_by" },
        "summary": { "type": "string" },
        "limitation": { "type": "string", "minLength": 1 },
        "fallback": { "type": "string", "minLength": 1 },
        "settle": { "type": "string", "minLength": 1 },
        "guarantees": { "type": "array", "items": { "$ref": "#/$defs/guarantee" } },
        "references": { "type": "array", "minItems": 1, "items": { "$ref": "#/$defs/reference" } },
        "evidence": { "type": "array", "items": { "$ref": "#/$defs/evidence" } },
        "notices": { "type": "array", "items": { "$ref": "#/$defs/notice" } } },
      "allOf": [
        { "if": { "properties": { "level": { "enum": ["partial", "emulated", "unsupported"] } } },
          "then": { "required": ["limitation", "fallback"] } },
        { "if": { "properties": { "level": { "const": "unknown" } } },
          "then": { "required": ["settle"],
                    "properties": { "verification": { "const": "declared" },
                                    "provided_by": { "const": "none" } } } },
        { "if": { "properties": { "level": { "const": "native" } } },
          "then": { "properties": { "provided_by": { "const": "harness" } } } },
        { "if": { "properties": { "level": { "const": "emulated" } } },
          "then": { "properties": { "provided_by": { "const": "wellforge" } } } },
        { "if": { "properties": { "level": { "const": "unsupported" } } },
          "then": { "properties": { "provided_by": { "const": "none" } } } },
        { "if": { "properties": { "verification": { "const": "verified" } } },
          "then": { "required": ["evidence"], "properties": { "evidence": { "minItems": 1 } } } }
      ] }
  }
}
```

**How the AC rules land:**
- **AC-1.2 "exactly one level"**: `level` is a single enum string.
- **AC-1.2 "rejects native/emulated without a reference"**: `references` has `minItems: 1` for
  *every* level, which also satisfies AC-5.3.
- **AC-1.2 "verified needs evidence"**: the last conditional. `doc` is not an evidence kind, so
  host documentation can only ever back a `declared` value (AC-5.3).
- **`partial`**: may be `provided_by` `harness` or `wellforge`.

**Checks the schema cannot express** (in `contract.py`, each with a negative test):
1. Every `file` reference resolves. The path exists, `lines` is within the file, and `quote`
   (whitespace-normalised) occurs inside those lines.
2. Every `test` or `recorded_session` evidence path exists.
3. A `kind: prompt` declaration states a `notices` entry or a report line (always present, see
   below) for each `partial`/`unsupported`/`emulated` capability. This one is checked by the
   prompt suite.
4. The file name is `<harness>.<kind>.json`.

### Example declaration entry (`codex.prompt.json` → `isolation`)

```json
"isolation": {
  "level": "unsupported",
  "verification": "declared",
  "provided_by": "none",
  "summary": "Codex subagents share the checkout; a custom agent cannot override the sandbox.",
  "limitation": "No per-agent worktree or sandbox: two implementation agents would edit one tree.",
  "fallback": "worktree-isolation Fallback: a batch of ≥2 implementation agents runs sequentially; read-only stages may fan out.",
  "guarantees": ["sequential-dispatch-fallback"],
  "references": [
    { "kind": "file", "path": "adapters/codex/README.md", "lines": "125-129",
      "quote": "does not have is per-agent worktree isolation" },
    { "kind": "file", "path": "adapters/codex/generate.py", "lines": "137",
      "quote": "the worktree-isolation **Fallback** applies to every batch" }
  ],
  "notices": [
    { "in": "output", "path": ".agents/skills/wf-implement/SKILL.md", "text": "worktree-isolation **Fallback**" },
    { "in": "output", "path": ".agents/skills/wf-orchestrate/SKILL.md", "text": "worktree-isolation **Fallback**" }
  ]
}
```

Quotes are single-line and unique within the referenced lines, so `refs --fix` can relocate them.

**Authoring rule for the four prompt declarations (AC-1.2, AC-5.3):**
- A value comes from a repo file (README row, generator code, test, pilot data) or a host doc
  with `as_of`.
- With **no reference in the repo the level is `unknown`**. `settle` names what would decide it,
  usually "WF-005B/WF-005C conformance" or "the SMOKE-TEST.md live pass".
- Nothing is `verified` today (F-1).
- Expected `unknown` cells include resume, cancel and isolation for OpenCode and Copilot (the
  spec's silent cells). They stay `unknown` rather than being guessed.

### `runtime.schema.json`: wire shapes (language-agnostic)

`$defs`:
- `state`: `pending | running | succeeded | failed | cancelled | timed_out | interrupted`.
- `terminal_state`: the last five.
- `error_code`: closed set, see API.
- `error`: `{code, message, retryable, capability: string|null, cause: string|null}`, with
  `cause` at most 4096 chars.
- `usage`: `{input_tokens, output_tokens, cache_read_tokens, cache_write_tokens: integer|null,
  cost_usd: number|null, cost_source: "reported"|"estimated"|null}`.
- `artifact`: `{path, kind: "file"|"log"}`.
- `end_reason`: `{code: "stream_closed" | "malformed_terminal" | "cancel_requested" |
  "deadline", detail: string}`.
- `event`: `{seq: integer≥0, type, execution_id, session_id: string|null, at: date-time string,
  source: "harness"|"adapter", data: object}`.
  - `source` is **required**.
  - An `allOf` rule: `source: adapter` ⇒ `type` ∈ {`error`, `session_ended`}.
  - Per-`type` `if`/`then` rules give the required `data` keys:
    - `session_started{session_id, resumed}`
    - `message{role, text}`
    - `tool_call{call_id, tool, input}`
    - `tool_result{call_id, ok}`
    - `permission_decision{call_id, tool, decision: allow|deny|ask, enforced_by: harness|wellforge}`
    - `usage{usage}`
    - `error{error}`
    - `session_ended{state: terminal_state, exit_status: integer|null, reason: end_reason|null}`
  - `reason` is **required, non-null** when `source: adapter`. It is always present for an
    `interrupted` state.
- `result`: `{execution_id, session_id, state: terminal_state, exit_status, process_succeeded,
  cancel_requested, started_at, ended_at, duration_s, usage: usage|null, artifacts,
  error: error|null}`.
  - `additionalProperties: false`.
  - **No task-verdict field** (AC-2.2b). The execution outcome is not an evaluation outcome.

### Fake scenario format (`fake/scenarios/<name>.json`, validated by `fake/scenario.schema.json`)

```json
{
  "scenario": "success",
  "description": "A session that reads a file, reports usage and ends normally.",
  "session_id": "sess-success",
  "usage_mode": "cumulative",
  "steps": [
    { "at": 0.0, "wire": { "type": "session_started" } },
    { "at": 0.1, "wire": { "type": "message", "data": { "role": "assistant", "text": "Reading the spec." } } },
    { "at": 0.2, "wire": { "type": "tool_call", "data": { "call_id": "c1", "tool": "Read", "input": { "path": "spec.md" } } } },
    { "at": 0.3, "wire": { "type": "tool_result", "data": { "call_id": "c1", "ok": true } } },
    { "at": 0.4, "wire": { "type": "usage", "data": { "input_tokens": 120, "output_tokens": 40, "cost_usd": 0.01 } } },
    { "at": 0.5, "wire": { "type": "session_ended", "data": { "state": "succeeded", "exit_status": 0 } } }
  ],
  "artifacts": [ { "path": "plan.md", "kind": "file" } ]
}
```

**How the fake replays a scenario:**
- Every `wire` is serialised to one JSON line and then **parsed back** by the fake's strict
  `_parse_wire()`. A step may instead give `"raw": "<line>"`, which is the malformed case.
  Parsing is therefore genuinely exercised, not simulated.
- Control steps:
  - `{"eof": true}` closes the stream.
  - `{"at": 3600.0, "wire": …}` is a far step on the virtual clock (cancel, timeout).
  - `"launch": {"error": "harness_unavailable"}` fails before spawn.
  - `"cancel_at": 0.5` marks where a test's `cancel()` lands on the virtual clock (race scenario).
- **Usage modes:**
  - `"usage_mode": "increment"`: the scripted usage values are increments, and the fake must
    accumulate them. This is the cost ADR read in the opposite direction.
- **Determinism:**
  - Timestamps: fixed virtual epoch (`2026-01-01T00:00:00Z` + `at`).
  - Ids: `exec-0001…` per adapter instance. `session_id` comes from the scenario, or is
    `sess-<scenario>-NNNN`.
  - Same scenario on a fresh instance gives the same bytes.
- **Test hooks:**
  - `FakeAdapter(on_pending=callback)` calls `callback(adapter, execution_id)` inside
    `start()`/`resume()` while the execution is `pending`. This makes cancel-while-pending
    deterministic without threads.
  - The fake counts launches per execution (`launches(execution_id)`), so "no automatic retry"
    can be asserted.

**Shipped scenarios (AC-3.1 plus the SI-3/SI-4 clarifications), 17 in total:**

| Group | Scenarios |
|---|---|
| Normal outcomes | `success`, `failure`, `missing_usage`, `usage_increment`, `denied_tool`, `resume_seed`, `resume_continue` |
| Lifecycle and cancellation | `long_running` (cancel, cancel twice, cancel after terminal, timeout), `cancel_race` (natural terminal at the cancel instant), `slow_start` (cancel while pending, timeout before session) |
| Failure before session creation | `start_failure` (`harness_unavailable` at launch), `closed_before_session` (EOF before `session_started`) |
| Stream integrity | `interrupted` (premature close mid-session), `malformed_event`, `malformed_terminal` (malformed final event), `duplicate_terminal` (two harness terminals), `events_after_terminal` (a message after the harness terminal) |

"Unsupported capabilities" is a **configuration**, not a scenario. `isolation` is unsupported in
the full fake, and anything can be made unsupported by override (AC-3.2).

### `versions.json`: version ledger

`{"versions": [{"version": "0.1.0", "date": "2026-12-04", "capabilities": [23 ids], "notes": "…"}]}`.

**Tests:**
- The last entry equals `x-contract-version`, which equals `CONTRACT.md`'s header, which equals
  `wellforge_harness.CONTRACT_VERSION`. The last entry's capability ids equal the schema's
  required list.
- Between consecutive entries both ≥ 1.0: a removed id requires a major bump, and an added id at
  least a minor bump.
- The stability gate: a version ≥ 1.0 requires two non-test-double `kind: runtime` declarations,
  one for `claude-code` and one for `codex` (WF-005B, WF-005C).

## API contracts

### Python runtime interface (`wellforge_harness/interface.py`, `errors.py`). The concrete signatures

```python
CONTRACT_VERSION = "0.1.0"

class State(str, Enum):
    PENDING = "pending"; RUNNING = "running"; SUCCEEDED = "succeeded"; FAILED = "failed"
    CANCELLED = "cancelled"; TIMED_OUT = "timed_out"; INTERRUPTED = "interrupted"
TERMINAL: frozenset[State]          # the last five
TRANSITIONS: Mapping[State, frozenset[State]] = {PENDING: {RUNNING}, RUNNING: TERMINAL}  # SI-3
                                    # terminal states have no outgoing transition

class EventType(str, Enum):
    SESSION_STARTED = "session_started"; MESSAGE = "message"; TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"; PERMISSION_DECISION = "permission_decision"
    USAGE = "usage"; ERROR = "error"; SESSION_ENDED = "session_ended"
ADAPTER_SOURCED_TYPES = frozenset({EventType.ERROR, EventType.SESSION_ENDED})       # SI-4

class EndReason(str, Enum):         # session_ended.reason.code when source == "adapter"
    STREAM_CLOSED = "stream_closed"; MALFORMED_TERMINAL = "malformed_terminal"
    CANCEL_REQUESTED = "cancel_requested"; DEADLINE = "deadline"

class CancelOutcome(str, Enum):     # what cancel() did; never an error
    REQUESTED = "requested"                 # running: the stop was issued now
    ALREADY_REQUESTED = "already_requested" # running: a previous cancel() already issued it
    ALREADY_TERMINAL = "already_terminal"   # terminal: nothing changed, the state is never rewritten

@dataclass(frozen=True)
class PermissionProfile:
    name: str
    allowed_tools: tuple[str, ...]          # the only tools this agent may call

@dataclass(frozen=True)
class StartRequest:
    prompt: str
    cwd: str
    agent: str | None = None                # agent id, e.g. "architect"
    command: str | None = None              # command id, e.g. "spec"; at most one of the two
    permissions: PermissionProfile | None = None   # None = no restriction requested
    isolation: Literal["none", "worktree", "sandbox"] = "none"
    timeout_s: float | None = None          # whole execution, including session creation
    metadata: Mapping[str, str] = field(default_factory=dict)   # adapter-specific knobs

@dataclass(frozen=True)
class Usage:                                # CUMULATIVE for the session (ADR 20261203)
    input_tokens: int | None = None         # None = not reported — NEVER 0 for "unknown"
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cost_usd: float | None = None
    cost_source: Literal["reported", "estimated"] | None = None

@dataclass(frozen=True)
class Event:
    seq: int; type: EventType; execution_id: str; session_id: str | None
    at: str; source: Literal["harness", "adapter"]; data: Mapping[str, Any]
    def to_json(self) -> dict: ...          # validates against runtime.schema.json#/$defs/event

@dataclass(frozen=True)
class Artifact: path: str; kind: Literal["file", "log"]

@dataclass(frozen=True)
class Execution:                            # returned by start/resume AFTER session creation
    execution_id: str; session_id: str | None; state: State      # RUNNING on return

@dataclass(frozen=True)
class Result:                               # execution outcome ONLY — no task verdict (AC-2.2b)
    execution_id: str; session_id: str | None; state: State      # terminal
    exit_status: int | None
    process_succeeded: bool                 # == (state is SUCCEEDED); says nothing about the work
    cancel_requested: bool                  # True even when a natural terminal won the race
    started_at: str | None; ended_at: str | None; duration_s: float | None
    usage: Usage | None                     # None = harness reported none
    artifacts: tuple[Artifact, ...]
    error: ErrorInfo | None
    def to_json(self) -> dict: ...

class RuntimeAdapter(abc.ABC):              # exactly these seven; no scheduler/persistence/policy
    @abc.abstractmethod
    def declaration(self) -> Declaration: ...
    @abc.abstractmethod
    def start(self, request: StartRequest) -> Execution: ...
        # creates the execution (PENDING), launches the harness, returns once session creation
        # is observed (RUNNING; session_started is buffered as event 0). Failure before session
        # creation → raises AdapterError(invalid_request | harness_unavailable | interrupted |
        # timeout); the execution does not survive (later calls: execution_not_found).
        # Unsupported("tool_permissions" | "isolation" | "timeout") for a request field whose
        # capability is declared unsupported — checked before launch, never ignored silently.
    @abc.abstractmethod
    def events(self, execution_id: str) -> Iterator[Event]: ...
        # single consumer; seq 0..n strictly increasing; first event session_started; exactly
        # one session_ended, last; the adapter yields the terminal only after the harness stream
        # has closed (so it can report anything read after a harness terminal, see below).
        # Second call → AdapterError(invalid_state, retryable=False).
    @abc.abstractmethod
    def cancel(self, execution_id: str) -> CancelOutcome: ...
        # see the cancellation table; Unsupported("cancel") when declared unsupported
    @abc.abstractmethod
    def resume(self, session_id: str, prompt: str, *,
               permissions: PermissionProfile | None = None,
               timeout_s: float | None = None) -> Execution: ...
        # same rules as start(); same session_id, session_started{resumed: true};
        # unknown id → AdapterError(session_not_found); session has a RUNNING execution →
        # AdapterError(invalid_state, retryable=True); Unsupported("resume")
    @abc.abstractmethod
    def usage(self, execution_id: str) -> Usage | None: ...
        # cumulative for the session so far; None when nothing was reported; Unsupported("usage")
    @abc.abstractmethod
    def result(self, execution_id: str) -> Result: ...
        # AdapterError(invalid_state, retryable=True) until terminal — drain events() first
```

```python
class ErrorCode(str, Enum):     # CLOSED set — mirrors runtime.schema.json#/$defs/error_code
    UNSUPPORTED = "unsupported"; INVALID_REQUEST = "invalid_request"
    INVALID_STATE = "invalid_state"; EXECUTION_NOT_FOUND = "execution_not_found"
    SESSION_NOT_FOUND = "session_not_found"
    HARNESS_UNAVAILABLE = "harness_unavailable"; HARNESS_FAILED = "harness_failed"
    TIMEOUT = "timeout"; CANCELLED = "cancelled"; INTERRUPTED = "interrupted"
    MALFORMED_EVENT = "malformed_event"; MALFORMED_RESULT = "malformed_result"
    PROTOCOL_VIOLATION = "protocol_violation"   # duplicate terminal / events after terminal
    PERMISSION_DENIED = "permission_denied"; RATE_LIMITED = "rate_limited"
    INTERNAL = "internal"

# retryable := "the same call may succeed after a relevant state transition" — of the
# execution (pending → running), of the harness (installed, authenticated), or of time (a rate
# window or a new launch). It never means "retry immediately" or "retry indefinitely", and no
# adapter retries on its own: a retryable error ends the call or the stream; the caller decides.
RETRYABLE_DEFAULT: Mapping[ErrorCode, bool]
    # True: harness_unavailable, timeout, interrupted, rate_limited
    # False: unsupported, invalid_request, execution_not_found, session_not_found,
    #        harness_failed, malformed_event, malformed_result, protocol_violation,
    #        permission_denied, cancelled, internal
    # invalid_state: set per case (see the operations table) — True only where a transition
    #        of this execution/session can make the call valid

@dataclass(frozen=True)
class ErrorInfo:
    code: ErrorCode; message: str; retryable: bool
    capability: str | None = None
    cause: str | None = None            # raw harness text, truncated to 4096 chars

class AdapterError(Exception):
    def __init__(self, info: ErrorInfo): ...
    info: ErrorInfo

class Unsupported(AdapterError):
    def __init__(self, capability: str, *, adapter: str): ...
    # info.code = UNSUPPORTED, retryable False, capability set; str() == "Unsupported(<capability>)"
```

### Lifecycle: transition table (SI-3), stated in `CONTRACT.md` and pinned by tests

| From | To | Trigger | Event emitted | `source` |
|---|---|---|---|---|
| — | `pending` | `start()`/`resume()` accepted the request | — | — |
| `pending` | `running` | the adapter observed session creation (before `start()` returns) | `session_started` (event 0) | harness |
| `pending` | *(discarded)* | a failure before session creation (launch error, EOF, deadline) | none; `start()` raises | — |
| `running` | `succeeded` / `failed` | the harness's own terminal | `session_ended` | harness |
| `running` | `cancelled` | the stream ended after a `cancel()` **and** no harness terminal was read first | `session_ended{reason: cancel_requested}` (or the harness's own `cancelled` end) | adapter (or harness) |
| `running` | `timed_out` | the deadline passed | `error{timeout}`, `session_ended{reason: deadline}` | adapter |
| `running` | `interrupted` | the stream closed without a terminal | `error{interrupted}`, `session_ended{reason: stream_closed}` | adapter |
| `running` | `interrupted` | the final event was unparseable or invalid | `error{malformed_result}`, `session_ended{reason: malformed_terminal}` | adapter |
| any terminal | — | nothing. Terminal is final and never rewritten | — | — |

**Rules for the terminal event:**
- **First terminal wins.** The adapter reads the harness stream to its close before yielding the
  terminal.
- Anything read after the first harness terminal is never yielded. That covers a second
  `session_ended`, or any other event. It is reported as **one** `error{protocol_violation,
  cause: <first such line>, message: "<n> line(s) after the terminal event"}` (`source: adapter`)
  placed **immediately before** the terminal.
- So exactly one terminal is yielded, nothing comes after it, and nothing is dropped silently.

**Interrupted is never success:**
- `interrupted` → `process_succeeded: false`.
- No adapter may map EOF, a malformed terminal or a crash to `succeeded`.

**Adapter process crash (documented limitation):**
- If the adapter process itself dies, no terminal event may ever be delivered.
- A consumer must treat a `session_started` with no `session_ended` as **unresolved**, not as
  any terminal state.
- Detecting and reconciling such orphaned executions is the future control plane's job
  (Boundaries).

### Operations per state (SI-3). Every cell is a deterministic test

| Operation | `pending` (reachable via the fake's `on_pending` hook, or concurrently) | `running` | terminal | unknown id |
|---|---|---|---|---|
| `cancel()` | `AdapterError(invalid_state, retryable=True)`: it becomes valid once running | 1st call: `REQUESTED`; later calls: `ALREADY_REQUESTED` (idempotent, one stop) | `ALREADY_TERMINAL`, state and result unchanged | `execution_not_found` |
| `events()` | `invalid_state, retryable=True` | 1st call: iterator; 2nd: `invalid_state, retryable=False` | 1st call: the full buffered stream; 2nd: `invalid_state, retryable=False` | `execution_not_found` |
| `result()` | `invalid_state, retryable=True` | `invalid_state, retryable=True` | `Result` (stable across calls) | `execution_not_found` |
| `usage()` | `None` | cumulative so far | final cumulative | `execution_not_found` |
| `resume(session)` | — | `invalid_state, retryable=True` (one running execution per session) | new execution, same session | `session_not_found` |

**Cancellation semantics:**
- **Cancel twice:** one stop and one terminal. The second call returns `ALREADY_REQUESTED`.
- **Cancel on a terminal execution:** `ALREADY_TERMINAL`, never an error, never a state change.
- **Cancel racing a natural termination:**
  - `cancel()` returns `REQUESTED`.
  - If the harness's own terminal was read before the stream ended (in the fake: a harness
    terminal at or before `cancel_at`), that terminal stands, for example `succeeded`, with
    `Result.cancel_requested: true`.
  - It is never relabelled `cancelled`.

**Two kinds of cancellation:**
- **Runtime session cancellation** acts only on an execution that exists. Its unit is
  `execution_id`, and the earliest point is `pending`, where it is not yet valid.
- **Task cancellation by a future scheduler or factory** acts on queued work that has no
  execution yet. It never calls the runtime.

### Behaviour per fake scenario (each row is also a `harness-runtime.test.py` case)

| Scenario / call | Event types in order (source) | Terminal state / `Result` |
|---|---|---|
| success | started, message, tool_call, tool_result, usage, ended (all harness) | succeeded, exit 0, `process_succeeded` true, usage set, artifacts |
| failure | started, message, error{harness_failed}, ended{failed} (harness) | failed, exit 1, error set |
| long_running + `cancel()` after started | started, ended{cancelled, reason cancel_requested} (adapter) | cancelled; `cancel()` → `REQUESTED` |
| long_running + `cancel()` ×2 | as above, one terminal | 2nd → `ALREADY_REQUESTED` |
| long_running, drained, then `cancel()` | — | `ALREADY_TERMINAL`; `result()` unchanged |
| long_running + `timeout_s=1` | started, error{timeout} (adapter), ended{timed_out, reason deadline} (adapter) | timed_out, error timeout retryable |
| cancel_race + `cancel()` | started, ended{succeeded} (harness) | succeeded, `cancel_requested: true` |
| slow_start + `on_pending` → `cancel()` | — | `invalid_state`, retryable True; then start completes and running |
| slow_start + `timeout_s` below session creation | — | `start()` raises `timeout` (retryable); `result(id)` → `execution_not_found` |
| start_failure | — | `start()` raises `harness_unavailable` (retryable); `launches == 1` |
| closed_before_session | — | `start()` raises `interrupted` (retryable), with cause |
| interrupted | started, message, error{interrupted} (adapter), ended{interrupted, reason stream_closed} (adapter) | interrupted, `process_succeeded` false, `launches == 1` |
| malformed_event | started, error{malformed_event, cause=raw} (adapter), message, ended (harness) | succeeded; nothing dropped, nothing raised |
| malformed_terminal | started, message, error{malformed_result} (adapter), ended{interrupted, reason malformed_terminal} (adapter) | interrupted, never success |
| duplicate_terminal | started, message, error{protocol_violation} (adapter), ended{succeeded} (harness, the first one) | succeeded; second terminal not yielded |
| events_after_terminal | started, error{protocol_violation} (adapter), ended{failed} (harness) | failed; the late message not yielded |
| missing_usage | no usage event | `usage()` None, `Result.usage` None (never zeros) |
| usage_increment | usage events are cumulative sums of scripted increments | last cumulative |
| denied_tool + profile `("Read",)` | tool_call Bash, permission_decision{deny, enforced_by: harness}, tool_result{ok: false} | succeeded |
| resume_seed → `resume()` | second execution: same session_id, `resumed: true`, message "history: N turns"; usage continues from the seed's | succeeded |
| `isolation="worktree"` (full) or any override (reduced) | — | `Unsupported("<cap>")` raised before launch; no execution, no events |

### Conformance suite (`wellforge_harness/conformance/`). Reusable, imports no adapter

```python
@dataclass(frozen=True)
class RuntimeFixture:                   # supplied BY the adapter (fake/fixture.py; WF-005B its own)
    factory: Callable[[], RuntimeAdapter]           # a fresh, isolated adapter per case
    declaration: Declaration                        # must equal factory().declaration()
    probes: Mapping[str, StartRequest]              # keys: "basic", "long_running", "denied_tool",
                                                    # "resume_seed", "timeout", "interrupted",
                                                    # "malformed_terminal", "duplicate_terminal",
                                                    # "cancel_race" — each optional; a missing
                                                    # probe makes its case not_exercised
    resume_prompt: str
    resume_kept_history: Callable[[Sequence[Event], Sequence[Event]], bool]
    denied_tool: str
    harness_transcript: Callable[[str], Sequence[EventType]] | None = None
        # probe key → the harness-sourced event types the adapter was fed (scripted or recorded);
        # None (a live adapter) → the fabrication check is not_exercised
    factory_with_pending_hook: Callable[[Callable[[RuntimeAdapter, str], None]],
                                        RuntimeAdapter] | None = None
        # None → the cancel-while-pending case is not_exercised

Outcome = Literal["pass", "fail", "not_exercised"]   # the per-case VERIFICATION OUTCOME —
    # distinct from a declaration's `verification` (declared|verified) and from its `level`

@dataclass(frozen=True)
class CaseResult:
    case: str; capability: str | None; outcome: Outcome; detail: str

@dataclass(frozen=True)
class SuiteReport:
    results: tuple[CaseResult, ...]
    passed: int; failed: int; not_exercised: int     # never merged; not_exercised ≠ passed
    ok: bool                                         # failed == 0 — says "conforms where
                                                     # exercised", never "verified"

def run_runtime_suite(fx: RuntimeFixture, *, allow_network: bool = False) -> SuiteReport
def run_prompt_suite(decl: Declaration, *, root: str, tmp: str) -> SuiteReport
def format_report(report: SuiteReport) -> str
    # prints the three counts separately and lists every not_exercised case by name
```

**How the runtime suite sets up each case:**
- `allow_network=False` patches `socket.socket.connect` and `socket.create_connection` for the
  run, so a connect attempt fails the case.
- Every case calls `fx.factory()` afresh.
- The suite never retries a case.

**Runtime cases.**
- A capability declared `native|emulated|partial` gets its behaviour case.
- One declared `unsupported` gets the Unsupported case.
- `unknown` fails, because a runtime adapter is code and can be tested.
- A capability with no 0.1 operation is `not_exercised` at **every** level (SI-2).

| Case | Capability | Asserts |
|---|---|---|
| R0 | — | the declaration is valid; `kind: runtime`; it equals `adapter.declaration()` |
| R1 | `start` | non-empty `execution_id`; state `running` on return; event 0 is `session_started` (harness) with a non-empty `session_id` |
| R2 | `events` | `seq` is 0..n strictly; every event is valid against the schema; transitions ∈ `TRANSITIONS` |
| R3 | `errors` | every error event or `AdapterError` uses a code from the closed set; `retryable` is a bool and matches `RETRYABLE_DEFAULT` (invalid_state per the operations table) |
| R4 | `cancel` | `long_running`: cancel after started gives `cancelled` with `reason: cancel_requested`; `result().state == cancelled` |
| R5 | `timeout` | `timeout` probe gives `timed_out` with `reason: deadline` |
| R6 | `resume` | `resume(session_id)` keeps the same id, `resumed: true`, `resume_kept_history(seed, cont)` |
| R7 | `usage` | each field is non-decreasing within the session, including across resume; `usage()` equals the last usage event; an absent field is None, never 0 |
| R8 | `tool_permissions` | `denied_tool` probe gives a `permission_decision{decision: deny}` for that tool's `call_id` |
| R9 | `isolation` | start with `isolation="worktree"` gives running then a terminal (behaviour only) |
| R10 | `result` | terminal state equals session_ended's; `process_succeeded == (state == succeeded)`; the JSON has no verdict key; it validates |
| T1 | `events` | exactly one `session_ended`, and it is the last event, for every probe run |
| T2 | `events` | after the terminal the iterator is exhausted; a second `events()` call raises `invalid_state` (not retryable) |
| T3 | `events` | every event has `source`; adapter-sourced events are only `error`/`session_ended`; an adapter-sourced `session_ended` carries `reason` |
| T4 | `events` | **no fabrication**: the harness-sourced event types equal `harness_transcript(probe)` minus anything after the first harness terminal (`not_exercised` without a transcript) |
| T5 | `events` | **interrupted is not success**: the `interrupted` and `malformed_terminal` probes end `interrupted` with the right `reason`, and `process_succeeded` is false |
| T6 | `events` | **no automatic retry**: one `session_started` per execution; after a retryable error the stream ends; execution ids are never reused |
| T7 | `events` | **duplicate terminal**: the `duplicate_terminal` probe yields one terminal (the first), preceded by `error{protocol_violation}` |
| L1 | `cancel` | cancel twice → `REQUESTED`, `ALREADY_REQUESTED`, one terminal |
| L2 | `cancel` | cancel after terminal → `ALREADY_TERMINAL`; `result()` before equals after |
| L3 | `cancel` | cancel race (`cancel_race` probe) → the natural terminal stands, `cancel_requested: true` |
| L4 | `cancel` | cancel while pending (`factory_with_pending_hook`) → `invalid_state`, `retryable: true` |
| L5 | — | invalid operations: `result()` while running → `invalid_state` retryable; an unknown id → `execution_not_found` for cancel, events, usage and result |
| U\* | each unsupported capability with an operation | the operation raises `Unsupported` naming that capability, and no events appear |
| S\* | each supported capability with an operation | the operation never raises `Unsupported` (this is the other direction of AC-4.2) |
| N\* | capabilities without a 0.1 operation | `not_exercised`, never `pass` (SI-2) |

**Prompt cases:**

| Case | Asserts |
|---|---|
| P0 | valid; `kind: prompt`; the implementation path exists |
| P1 | runs the generator (`sys.executable <path> --out <tmp>`) or reads `wellforge-plugin/` (claude-code); exit 0 |
| P2 | each partial, unsupported or emulated capability id appears in the report's derived summary |
| P3 | every `notices[]` is present (report text, or the file at `path` under the output root) |
| P4 | coverage-block rule: `intentionally_absent.skills` ≠ ∅ ⇒ `skills` ≠ native (via `smoke-test.declared_absent`) |

### Generator report (derived, printed to stdout by all three generators)

```
  capabilities (contract 0.1.0 · adapters/contract/declarations/copilot.prompt.json):
    unsupported  subagents.parallel  one chat mode at a time — fallback: sequential "wear each hat" flow
    emulated     hooks.block         git hooks at commit time, not per tool call — fallback: lefthook + CI gates
    … (every partial | emulated | unsupported, sorted by catalogue order)
    + N unknown (…ids…) — see docs/HARNESS-CAPABILITIES.md
```

### `scripts/harness-contract.py`: CLI (stdlib only; exit 0 ok, 1 invalid or drift, 2 usage)

```
harness-contract.py validate                 # every declaration + reference; prints problems
harness-contract.py refs [--fix]             # quote-in-lines check; --fix rewrites "lines"
                                             # where the quote occurs exactly once (else fail)
harness-contract.py matrix --write|--check   # docs/HARNESS-CAPABILITIES.md + README blocks
harness-contract.py sync                     # refs --fix + matrix --write until stable (≤3)
```

**What the matrix contains** (deterministic: no timestamps, fixed catalogue order, harnesses
sorted by id, LF, one trailing newline):
- Header: a "generated, do not edit" line with the command, the contract version and its
  stability note, a legend, and a link to `CONTRACT.md`.
- `## Summary`: a category × capability × harness grid. A cell reads `native · declared`.
- One `## <display_name>` section per prompt declaration. Columns: capability | level |
  verification | provided by | guarantees | limitation · fallback (or *settle*) | evidence
  (`path:lines`, or url with as_of).
- `## Runtime adapters`: "none yet; WF-005B (Claude Code), WF-005C (Codex)". Test doubles are
  **excluded** and are not mentioned as harnesses (AC-3.3).

**README blocks:**
- Each adapter README gets `<!-- wellforge-capabilities:start … -->…<!-- wellforge-capabilities:end -->`
  at the top of its support section: a compact table without references, so line numbers do not
  feed back into the README. It is followed by a link to `../../docs/HARNESS-CAPABILITIES.md`.
- The block replaces the prose capability claims there. The per-hook tables stay, retitled
  "WellForge guarantees on <harness>, per hook".

**AC-5.2 consistency rule** (in `harness-contract.py`):

| README per-hook row | Capability it maps to | Rule |
|---|---|---|
| `pre-bash-guard`, `pre-file-guard`, `post-spec-guard`, `post-test-silencer-guard`, `stop-verify` | `hooks.block` | a ✓ row requires a level other than unsupported or unknown; a ✗ row requires a level other than native |
| `trace-subagent` | `usage` | same |

**Effect:** a README cannot upgrade a row without a matching declaration, and a declaration
cannot claim `native` over a ✗ row. For example, OpenCode `post-spec-guard ✗` forces
`hooks.block` to `partial`.

## Boundaries for future components (named, not built)

WF-005 ships **none** of these. The static test `interface_has_seven_methods`, together with the
"no scheduler/persistence/policy" note in `CONTRACT.md`, keeps the runtime free of them. This
section only fixes where they attach, so WF-005B/C do not have to guess.

| Future component | Attaches to (consumes) | Owns (never the runtime's job) |
|---|---|---|
| **Scheduler / factory** | `StartRequest`, `RuntimeAdapter.start/resume/cancel`, `Execution.execution_id`, `CancelOutcome`, `ErrorInfo.retryable` | **task ids**, queues, concurrency limits, retry policy (when and whether to retry a retryable error), and **cancelling queued tasks before any harness session exists**. That is task cancellation, which never calls `cancel()`. It maps task id → execution id once `start()` returns |
| **Persistence / event log** | `Event.to_json()` keyed by (`execution_id`, `seq`), `Result.to_json()`, `session_id` | durable, append-only storage; retention; it never rewrites `source` or a terminal |
| **Control plane / recovery** | the persisted log: a `session_started` with no `session_ended` = unresolved; `session_id` for resume | detecting orphaned executions after an adapter crash, reconciling them (resume, or mark lost). This is **not** a runtime state, and the runtime never invents a terminal it did not observe |
| **Policy engine** | the declaration (levels, `provided_by`), `PermissionProfile` (input), `permission_decision{enforced_by}` (output) | deciding profiles and approval modes; enforcing WellForge-side denies, reported as `enforced_by: wellforge` |
| **Evaluation (QE, gates, eval)** | `Result.artifacts`, the event stream as evidence, `Result.state` as an execution fact | **task success**: a separate engineering evaluation outcome that is never written into `Result` |

## Agent de-duplication (US-6)

**The shared module:**
- `adapters/canonical.py` (pyyaml is already required by every generator):
  - `agents(plugin) -> list[str]` returns sorted filename stems of `agents/*.md`. It raises when
    a file's frontmatter `name` differs from its stem; today all 11 match.
  - `commands(plugin) -> list[str]`.
- The three generators replace their own globs with these calls. Output is byte-identical,
  which `codex-plugin.test.py` and the smoke tests prove.

**Per generator:**
- **Copilot:** `_ROOT_INSTRUCTIONS` becomes `root_instructions(agents)`. The "Roles" paragraph
  lists `` `wf-<name>` `` for every canonical agent, followed by "each mode's description in the
  picker says what it is for". The parenthetical role labels ("(spec)", "(plan)") are dropped,
  see trade-offs.
- **Codex (SI-1):**
  - The eight highlights move into `CURATED_COMMANDS = (("status", "where every feature
    stands"), ("spec", None), ("plan", None), ("tasks", None), ("implement", None),
    ("orchestrate", None), ("done", None), ("doctor", None))`, next to `guide_text()`, with a
    comment saying it is guidance, not a registry.
  - `main()` validates it against `canonical.commands(plugin)` **before writing anything**. A
    missing name exits non-zero with `curated command(s) <names> not in commands/*.md — fix
    CURATED_COMMANDS`.
  - `guide_text()` renders from the constant, so the output is byte-identical. `{len(commands)}
    in all` still counts the registry, so a new command needs no curation.

**Regenerate, never edit:**
```
uv run --with pyyaml python adapters/codex/generate.py --package wellforge-codex-plugin --marketplace .agents/plugins/marketplace.json
```
No change to the package is expected, because the Codex guide renders byte-identically. Any diff is a finding to explain before committing, not something to accept by default.

**Smoke-test checklists:**
- `SMOKE-TEST.md` ×3 drops the "10". The text becomes "one per `wellforge-plugin/agents/*.md`;
  `smoke-test.py` prints the count", and the ticked Copilot record keeps its `[x]`.
- `MULTI-TOOL-SUPPORT.md:39` becomes "the agent definitions".

**Groma:** not edited (F-2).

## Test strategy

All five new suites are stdlib-only **except** where they run a generator (pyyaml, as today).
Each is named in a `run:` line of the `hook-fixtures` job in `ci.yml`, which `check-docs.py`
enforces (`check-docs.py:252-271`). `check-all.sh` picks them up through its
`scripts/tests/*.test.py` glob, and gets a missing-file guard like `pilot-evidence.test.py`'s.
Every negative case works on a **temp copy** and never touches the tree. This is the repo's
"seen to fail on a copy" convention.

| AC | Level | Test (file → case) | What proves it |
|---|---|---|---|
| AC-1.1 | unit | `harness-contract` → `catalogue_has_ac11_ids`, `contract_md_sections_match_schema`, `event_types_are_the_eight`, `usage_section_cites_cost_adr` | the schema's required ids ⊇ the 11 named; each id has a `CONTRACT.md` section with a meaning, both directions; the `runtime.schema` event enum equals the 8 types; the usage text names ADR 20261203 and "cumulative" |
| AC-1.2 | unit | `harness-contract` → `schema_rejects_*` (one per conditional) + `accepts_minimal_valid` | negative fixtures: partial, emulated or unsupported without limitation or fallback; unknown without settle; unknown+verified; native/emulated/unknown without references; verified without evidence; live_pass without date or version; `doc` used as evidence; two levels (a list) rejected. Each fails with the expected message |
| AC-1.3 | unit | `harness-contract` → `files_are_plain_json`, `schema_language_agnostic`, `unknown_version_rejected`, `version_sync`, `ledger_bump_rules`, `stability_gate` | json.load only; no `.py`, `python` or `wellforge_harness` in the schema files; `contract_version: "0.2.0"` and `"1.0.0"` rejected; schema = CONTRACT.md = ledger = `CONTRACT_VERSION`; synthetic ledgers that remove an id without a major bump fail; a temp copy at 1.0.0 without two runtime declarations fails |
| AC-1.4 | unit | `harness-contract` → `every_category_represented`, `representable_only_validates`, `representability_implies_nothing` | each of the 9 AC-1.4 categories has ≥1 `x-category` id, and a section in CONTRACT.md; a fixture declaring budget, checkpoint, credentials, approval_modes, artifacts and evaluation_evidence `native` (with references) validates; a declaration missing any capability is rejected (no default level), and `contract.level_of()` returns only what the file states (SI-2) |
| AC-1.5 | unit | `harness-contract` → `provided_by_consistency`, `guarantees_catalogue_synced`; `harness-matrix` → `provided_by_column` | native+wellforge and emulated+harness rejected; guarantee enum = CONTRACT.md catalogue; the matrix renders the provided-by and guarantees columns |
| AC-2.1 | unit | `harness-contract` → `declaration_set`, `filename_matches`, `adapters_readme_defines_kinds` | exactly {claude-code, codex, copilot, opencode}.prompt + fake.runtime; `<harness>.<kind>.json`; `adapters/README.md` defines both kinds |
| AC-2.2 | unit | `harness-runtime` → `interface_has_seven_methods`, `transition_table`, `operations_per_state` (one case per cell of the operations table), `cancel_twice`, `cancel_after_terminal`, `cancel_race`, `cancel_while_pending`, `failure_before_session_raises` (start_failure, closed_before_session, slow_start timeout), `retryable_semantics`, `error_codes_closed`, `result_fields`, `unsupported_names_capability`, `adapter_sourced_types`; `harness-contract` → `contract_md_lifecycle_tables`, `contract_md_retryable_definition`, `contract_md_cancel_separation`, `contract_md_crash_limitation`; `harness-conformance` → R1–R3, L1–L5, U\* | the ABC's abstract methods are exactly the 7; `TRANSITIONS` equals the table, and no terminal has an outgoing edge; every (operation, state) cell returns or raises exactly as tabled, with the tabled `retryable`; a failure before session creation raises and leaves `execution_not_found`; `RETRYABLE_DEFAULT` equals the documented list; the `ErrorCode` enum equals the schema enum; `str(Unsupported("resume"))` names it; reduced-fake operations raise before launch and emit nothing; adapter-sourced events ⊆ {error, session_ended}; CONTRACT.md contains the transition table, the operations table, the retryable definition, the two kinds of cancellation and the crash limitation, each compared with the Python constants where one exists |
| AC-2.2b | unit | `harness-runtime` → `no_task_verdict`, `process_succeeded_is_process_only`, `interrupted_never_success`; `harness-contract` → `contract_states_independent_verification` | `Result` fields and `runtime.schema` result properties ∩ {success, task_success, verdict, passed, score, correct} = ∅ and additionalProperties is false; `process_succeeded` is true only for `succeeded`; CONTRACT.md states task success is decided by QE, the gates and the eval |
| AC-2.3 | integration | `harness-conformance` → P1–P3 on the 4 prompt declarations + `prompt_suite_catches_missing_notice` + `prompt_suite_catches_missing_summary` | real generator runs pass; a temp declaration copy with an extra unsupported capability whose output notice is absent fails; a declaration pointing at a stub generator that prints no summary fails. The "claims no more" half is covered by output notices and the AC-5.2 rule |
| AC-3.1 | unit | `harness-runtime` → one case per row of the scenario table (17 scenarios, 21 rows) + `deterministic_replay` + `offline` + `no_automatic_retry` | exact type/source sequences, `reason` codes and terminal states; premature close gives `interrupted` with `stream_closed`; a malformed final event gives `interrupted` with `malformed_terminal`; duplicate terminals and events after the terminal give one `protocol_violation` and the first terminal; malformed input becomes one error event each, with no exception and no drop; missing usage gives None and no zeros; `launches(id) == 1` after every retryable failure; two fresh instances give identical serialised events and ids; with `socket.connect` patched to raise, the scenarios still pass |
| AC-3.2 | unit | `harness-runtime` → `override_each_capability` | for every capability with an operation, `FakeAdapter(overrides={cap: "unsupported"})` raises `Unsupported(cap)`; `declaration()` shows it and still validates |
| AC-3.3 | unit | `harness-matrix` → `fake_not_offered` | the fake is absent from the HARNESS-CAPABILITIES.md tables, `docs/INSTALLATION.md`, `README.md`, `site/index.html`; no generated tree (copilot, opencode, codex `--out`) or `wellforge-codex-plugin/` contains `wellforge_harness`; `deterministic.SCRIPTS` excludes it; `test_double: true` |
| AC-4.1 | integration | `harness-conformance` → `fake_full_passes`, `meta_*` (one mutated fake per assertion), `not_exercised_never_passes` | the full fake passes R0–R10, T1–T7 and L1–L5. Twelve mutated subclasses each make exactly their case fail: events out of order; two terminal events yielded; an event after the terminal; a missing `source`; a fabricated harness `session_ended` on EOF; EOF reported as `succeeded`; an automatic relaunch after `interrupted`; cancel ends `succeeded`; the second cancel raises; resume with a new id; usage decreasing; the denied tool allowed. A fixture declaring `budget: native` gets `not_exercised`, the report's `passed` count excludes it, and `format_report` lists it by name and never prints it as passed (SI-2) |
| AC-4.2 | integration | `harness-conformance` → `meta_declared_native_raises_unsupported`, `meta_declared_unsupported_works` | both lying fakes make the suite fail; the reduced fake passes |
| AC-4.3 | integration | `harness-conformance` → P0–P4; CI `adapter-smoke` ×3 + check-all "adapter smoke (x)" (unchanged) | prompt cases pass; the existing smoke assertions a–g stay green |
| AC-4.4 | integration | `harness-conformance` → `fake_full_passes`, `fake_reduced_passes`, `network_attempt_fails_case`; `harness-runtime` → `stdlib_only_no_network_imports`; check-docs ci-suite rule; check-all guard | both configurations pass; an adapter that tries `create_connection` fails its case; an AST import scan of `wellforge_harness` finds only stdlib modules and no `socket`, `http`, `urllib` or `ssl`, plus `subprocess` only in `prompt_suite.py`; ci.yml runs the file |
| AC-4.5 | integration | `harness-conformance` → `suite_imports_no_adapter`, `second_adapter_unchanged_suite` | `conformance/*.py` never imports `fake`; a minimal `EchoAdapter` defined in the test file (no sessions: resume, cancel and usage unsupported) runs through the unchanged suite, and its results follow its declared levels |
| AC-5.1 | integration | `harness-matrix` → `committed_equals_render`, `render_deterministic`, `header_and_columns`, `linked_from_docs` | `matrix --check` exits 0; rendering twice, and with shuffled file order, gives the same bytes; the contract version and the level, verification, limitation/fallback and evidence columns are present; INSTALLATION.md and the 3 adapter READMEs link the matrix |
| AC-5.2 | integration | `harness-matrix` → `readme_blocks_equal_render`, `readme_rows_consistent`, `readme_row_upgrade_fails` | blocks equal the render; the per-hook rule holds; temp copies with OpenCode `post-spec-guard` set to ✓, or Codex `hooks.block` set to unsupported, fail |
| AC-5.3 | unit | `harness-contract` → `references_resolve`, `refs_fix_is_idempotent`, `doc_never_verifies`, `prompt_values_declared_today` | each file ref's quote is inside its lines; `refs --fix` on a copy whose lines are shifted restores them, and a second run changes nothing; schema-level doc-as-evidence rejection; every prompt declaration value is `declared`. A guard: this fails if someone flips one without evidence. When a real live pass lands, the case is changed to "verified ⇒ live_pass evidence" |
| AC-6.1 | integration | `adapter-agents` → `probe_agent_propagates`, `no_literal_agent_lists`, `codex_curated_commands_exist`, `registry_addition_needs_no_curation`, `curated_missing_fails_generation` | a temp plugin copy with an extra `zz-probe.md` agent: the probe appears in every adapter's agent artifacts, the Copilot roles paragraph, and both Codex guides (`--out` AGENTS.md, `--package` AGENTS.block.md); no `generate.py` contains a canonical agent name as a literal; every `CURATED_COMMANDS` name is in `commands/*.md`; a temp plugin with an extra `zz-probe.md` command generates (exit 0), the curated sentence is unchanged, and `N in all` goes up by one; a temp plugin without `commands/doctor.md` makes the Codex generator exit non-zero, name `doctor`, and write nothing (SI-1) |
| AC-6.2 | integration | `adapter-agents` → `agent_set_equals_canonical` (copilot, opencode, codex out, codex package), `provenance_by_headings`, `codex_guide_agents_equal_canonical`, `smoke_docs_no_agent_count` (+ mutated copy) | name sets and counts equal `canonical.agents()`; every canonical `## ` heading without a `/wellforge:` ref appears in its generated agent; the guide's agent list equals `canonical.agents()`; SMOKE-TEST.md has no `\d+ (chat modes\|agents\|subagents)`, `(\d+)` or `\d+ \`wf-\*.toml\`` agent count, and a copy with "(10)" put back fails |
| AC-6.3 | integration + QE | `codex-plugin.test.py` (existing byte drift) green after regeneration; `adapter-agents` → `committed_package_agents_canonical`; QE: `git diff 6d1bbd8..HEAD --stat -- groma/` empty, and the F-2 finding is present in PLAN.md Phase 53 | package = fresh generation; package agents and guide are canonical; Groma untouched |

**AC → test mapping: total.** 23 of 23 ACs have a row. None is unmappable. The maintainer's
SI-1 to SI-4 clarifications are tested inside the AC rows they refine:
- SI-1 → AC-6.1
- SI-2 → AC-1.4, AC-4.1
- SI-3 → AC-2.2, AC-3.1
- SI-4 → AC-2.2b, AC-3.1, AC-4.1

## Risks

| Risk | Early check / mitigation |
|---|---|
| **Line-number churn:** an edit above a quoted README line breaks `references_resolve` on an unrelated PR | `harness-contract.py sync` fixes lines and re-renders in one command, and the failing test prints it. Quotes are single-line and unique, otherwise `--fix` refuses. README blocks carry no references, so they cannot feed back |
| **The subset validator silently ignores a keyword** someone adds to a schema | `schema_keywords_supported` walks both schemas plus the scenario schema and fails on any keyword not in `SUPPORTED_KEYWORDS ∪ ANNOTATIONS`. A validator matrix tests each keyword positive and negative |
| **Declarations overclaim:** they are themselves claims authored from prose | Every value is referenced and quote-checked; `doc` can never verify; the default without a reference is `unknown`; `prompt_values_declared_today`; owasp review of the `hooks.*` and `tool_permissions` entries (Security) |
| **The synchronous iterator does not fit WF-005B/C** (stream reading plus cancel from another thread) | It is 0.x and an ADR candidate. `CONTRACT.md` appendix "mapping notes (unverified)" sketches `claude -p --output-format stream-json` → events before 1.0. Cancel between `next()` calls works for a subprocess (signal, then read to EOF) |
| **`start()` returning only after session creation does not fit a real harness** (a slow or absent init event) | `StartRequest.timeout_s` bounds it, and that timeout raises `timeout` (retryable). The CONTRACT.md mapping notes check that `claude -p` stream-json emits an init event first. A mismatch is a 0.x change |
| **Holding the terminal until the stream closes delays it** (a harness that keeps the pipe open after its end event) | The deadline still applies (`timed_out`). The fake covers this with `events_after_terminal`. WF-005B records the behaviour of the real `claude -p` |
| **An adapter crash leaves an execution with no terminal** | This is accepted and documented (SI-4). Consumers treat it as unresolved. Reconciliation is the control plane's job (Boundaries), and there is no runtime workaround |
| **The curated Codex highlight drifts in meaning** (a command renamed or removed) | Generation fails and names the command (SI-1). A new command is deliberately not forced into the highlight |
| **Copilot users lose the role labels** "(spec)", "(plan)" | The picker shows each mode's description. A derived label from the description's first clause was rejected as fragile. Revisit if the Copilot SMOKE pass finds the roles paragraph unclear |
| **A generator importing `wellforge_harness` breaks a run outside the repo** (for example `--plugin` pointing elsewhere) | The import is relative to the generator file, like `deterministic`. `adapter-agents` runs the generators with `--plugin <tmp copy>` |
| **Matrix reads as mostly `unknown`** | It is honest by design (the spec's silent cells). Every unknown cell shows `settle`, and the summary grid stays scannable |
| **Inserting the README block breaks `declared_absent()`'s regex or check-docs' Status rule** | The block sits in the support section, above Coverage. The smoke tests run in the same task. The new `adapters/runtime/README.md` has no `## Status` with counts |
| **The "generator emits no file that claims more" half of AC-2.3 is only partly mechanical** | It is covered by output notices on affected artifacts plus the AC-5.2 row rule. The residual (free prose in translated commands) is stated in `CONTRACT.md`, not hidden |

## Security

**Security-sensitive: YES.** This is a standard-tier `owasp-reviewer` pass in parallel with QE. No
regulated data is involved, so it does not escalate to the frontier tier.

**Why yes:** the feature adds no endpoint, no secret and no outbound call (the suite forbids
sockets). It does define how **permissions, approval modes and credentials are represented**,
and it publishes **enforcement claims** (`hooks.block`, `hooks.ask`, `tool_permissions`) that
users will rely on when they choose a harness. An overclaimed guard is a security defect even
though no code changes its behaviour.

**Surfaces to review:**
1. **Declarations for `hooks.block`, `hooks.ask`, `tool_permissions`, `isolation`,
   `credentials` and `approval_modes`** in all four prompt declarations. Each must match its
   references, and nothing may be `native` where WellForge only promises in a prompt.
2. **`ErrorInfo.cause` (`errors.py`).** It holds raw harness text, which can contain paths or
   tokens in WF-005B/C. Check the 4096-char truncation, and the `CONTRACT.md` rule that `cause`
   is never written into committed evidence. This follows ADR 20261203-pilot-evidence-in-repo.
3. **`permission_decision` semantics** in `runtime.schema.json` and `CONTRACT.md`:
   `enforced_by: harness|wellforge`. A WellForge-enforced deny must never be reported as a
   harness one.
4. **The conformance socket guard** (`allow_network=False` default), and the AST ban on network
   imports in `wellforge_harness`.
5. **The generator changes** (`copilot`, `opencode`, `codex` `generate.py`). These are text
   only, but the codex package is what users install. The regeneration is expected to produce
   no diff (SI-1); confirm that.

## Order of work (task-sized; each ends green on `scripts/check-all.sh --quick`)

1. **Contract skeleton.** Add `adapters/contract/{CONTRACT.md, harness-declaration.schema.json,
   runtime.schema.json, versions.json}`, `wellforge_harness/{__init__,schema,contract}.py`, and
   `harness-contract.test.py` (schema, validator, catalogue, version and guarantee cases on
   inline fixtures). *Depends on nothing.*
2. **Prompt declarations ×4** with quote-checked references, plus `scripts/harness-contract.py
   validate|refs`, plus the `references_resolve`, `refs_fix_is_idempotent`, `declaration_set`
   and `prompt_values_declared_today` cases. *Depends on 1.*
3. **Runtime interface and lifecycle.**
   - Add `interface.py` and `errors.py`: `TRANSITIONS`, `CancelOutcome`, `EndReason`,
     `RETRYABLE_DEFAULT`.
   - In `CONTRACT.md`, add the transition table, the operations table, the retryable definition,
     the two kinds of cancellation and the crash limitation.
   - Add the `harness-runtime.test.py` interface cases (`seven_methods`, `transition_table`,
     `error_codes_closed`, `retryable_semantics`, `no_task_verdict`, `stdlib_only`) and the
     `contract_md_*` cases.
   - *Depends on 1.*
4. **Fake adapter.**
   - Add `fake/adapter.py` (the `on_pending` hook, `launches()`, first-terminal-wins
     buffering), `scenario.schema.json`, the 17 scenarios and `fake.runtime.json`.
   - Cover the scenario-table rows, the operations-per-state cells, the cancel semantics, and
     the determinism, offline, no-retry and override cases.
   - *Depends on 3.*
5. **Runtime conformance.**
   - Add `conformance/{runtime_suite,report}.py` (`SuiteReport` with separate counts) and
     `fake/fixture.py` (transcripts, pending hook).
   - Add `harness-conformance.test.py`: full, reduced, the twelve meta fakes plus the two lying
     fakes, `not_exercised_never_passes`, EchoAdapter, network.
   - *Depends on 4.*
6. **Prompt conformance + derived generator report.** Add `contract.report_lines()`, wire it
   into the 3 generators (removing the "NOT ported" lines), add `notices` to the declarations,
   add `conformance/prompt_suite.py` and the P cases. Run the 3 smoke tests.
   *Depends on 2 and 5.*
7. **Matrix.** Add `matrix --write|--check` and `sync`, `docs/HARNESS-CAPABILITIES.md`, the
   README blocks and the retitled per-hook tables, plus `harness-matrix.test.py` (drift,
   determinism, rows, links, fake not offered). *Depends on 6.*
8. **Agent de-duplication.** This one is independent and can run in parallel with 1–7. Add
   `adapters/canonical.py`, the Copilot roles, `CURATED_COMMANDS` with fail-fast validation
   (SI-1), regenerate `wellforge-codex-plugin/` with the command above (no diff expected), fix the SMOKE-TEST counts and
   MULTI-TOOL-SUPPORT:39, and add `adapter-agents.test.py`. `codex-plugin.test.py` must be
   green.
9. **Wiring.** Add 5 `run:` lines in ci.yml `hook-fixtures`: `python3` for the
   contract and runtime tests, `uv run --with pyyaml python` for conformance, matrix and agents.
   Add the `check-all.sh` missing-file guards. `check-docs.py` must be green.
10. **Docs (house rule) and backlog.**
    - `adapters/README.md`, `adapters/runtime/README.md`. The runtime README repeats the
      **Boundaries** table, so WF-005B/C and a future scheduler find it next to the code.
    - Matrix links from `docs/INSTALLATION.md` §6 and the 3 adapter READMEs; a paragraph in the
      `README.md` "Other AI tools" section; `site/index.html` (layer paragraph line 546 plus a
      link to the matrix on GitHub).
    - `docs/FEATURES.md:500`; `CONTRIBUTING.md` "Adapters" (declaration + `sync` command);
      `AGENTS.md` "Commands" (`harness-contract.py sync`) and "Open work" (WF-005B, WF-005C).
    - `docs/plans/PLAN.md` **Phase 53 — WF-005: the harness capability contract**, inserted
      above Phase 52, with ☑ items, ☐ WF-005B, ☐ WF-005C, ☐ "contract 1.0 after both pass", and
      "Findings for the Groma owner" (F-2).
    - The MULTI-TOOL-SUPPORT banner.
    *Last, after 1–9.*

SI-1 to SI-4 are settled (2026-12-04). The only human checkpoint left is plan approval itself. After that the order runs unattended.

## Trade-offs

**Chosen vs rejected:**

| Chosen | Rejected | Why |
|---|---|---|
| JSON declarations and JSON Schema in `contract/`, Python only as a binding | Python `Protocol`/dataclasses as the contract | That would tie a WF-005C written in another language to Python |
| JSON declarations | YAML declarations | YAML would put pyyaml into the runtime |
| JSON declarations | Keeping the README prose tables | That is the status quo the spec rejects |
| An in-house schema subset validator, keyword-pinned | The `jsonschema` package | No new dependencies (spec) |
| An in-house schema subset validator, keyword-pinned | Hand-coded rules without a schema | Not language-agnostic |
| All 23 capabilities required in every declaration | Optional capabilities, where omission means "not declared" | Optional would recreate the silent cells |
| A source-tagged terminal event (SI-4) | No terminal event on interrupt | Breaks "exactly one terminal event" |
| A source-tagged terminal event (SI-4) | A synthesised harness-looking event | Lies about what was observed |
| Codex: curated highlight, checked against the registry (SI-1) | Deriving the full command list | The maintainer wants guidance separate from the registry; the full list costs always-loaded tokens |
| Codex: curated highlight, checked against the registry (SI-1) | Unchecked hand-kept list | It can silently name a removed command |
| `start()` returns after session creation, with a strict lifecycle (SI-3) | `start()` returns at launch, with a `pending → terminal` edge | Pre-session failures would become a lifecycle state instead of a raised error |
| `cancel()` returns a `CancelOutcome` and raises only for errors | `cancel()` returns `None`, with errors for repeats | A repeat cancel or a cancel on a terminal execution is normal, not an error |
| First terminal wins, later lines become one `protocol_violation` before it (SI-4) | Yielding the duplicate | Breaks "exactly one terminal" |
| First terminal wins, later lines become one `protocol_violation` before it (SI-4) | Dropping it silently | Hides a harness protocol bug |
| `retryable` = may succeed after a state transition, and adapters never retry | `retryable` = safe to retry now, with adapter retry loops | A loop inside the adapter would hide failures and double-spend |
| A synchronous iterator | asyncio | Forces every adapter to be async, which is heavier than 0.1 needs |
| A synchronous iterator | Callbacks | Ordering is harder to assert |
| Generated README capability block plus cross-checked per-hook tables | Replacing the per-hook tables | Loses hook-level detail the contract does not model |
| Generated README capability block plus cross-checked per-hook tables | Checking only | README prose would stay a second source |
| Derived generator summary | Keeping the hand-written "NOT ported" lines and only checking them | They would stay a second, hand-kept list |
| `canonical.py` consolidation | Leaving three globs | Three is where the `name` vs filename split already exists |
| Copilot role names only | A role label derived from the description | Fragile |
| Copilot role names only | A new `role:` frontmatter field | Edits the canonical agents and the codex package for cosmetics |

## ADR candidates

Each entry is one decision, with the alternative it rejected. At `production` the caller spawns
`adr-writer` for each one.

1. **The harness capability contract is language-agnostic data, versioned 0.x until two real
   runtime adapters pass the suite.** JSON Schema plus JSON declarations plus `CONTRACT.md`,
   with a version ledger and a stability gate.
   - Rejected: a Python-typed contract (Protocol classes).
   - Rejected: YAML declarations.
   - Rejected: declaring 1.0 now.
   - ADR written: `docs/adr/20261204-harness-capability-contract.md`
2. **A capability claim needs a quote-checked reference, and "verified" needs dated, versioned
   evidence. No reference means `unknown`.** This applies to every level, including `unknown`
   (where it is recorded where we looked).
   - Rejected: a boolean `supported` flag.
   - Rejected: references only for native/emulated.
   - Rejected: host docs as verification.
   - ADR written: `docs/adr/20261204-capability-claims-need-evidence.md`
3. **The runtime reports process success only. Task success belongs to independent
   verification.** `Result` has no verdict field, enforced by `additionalProperties: false`.
   - Rejected: a `success` boolean or a pass/fail on `Result`, which would conflate an exited
     session with correct work.
   - ADR written: `docs/adr/20261204-runtime-reports-process-not-task-success.md`
4. **Terminal events: the adapter reports what it observed, exactly once, and the first
   terminal wins.**
   - An adapter reports a terminal it observed as a `source: adapter` `session_ended` with a
     structured `reason`. It observes four things: EOF before a terminal, giving `interrupted`;
     an unparseable final event, giving `interrupted`; a deadline; or its own cancel.
   - Only `error`/`session_ended` may be adapter-sourced.
   - The first harness terminal wins. Anything read after it is reported as one
     `protocol_violation` error placed before it, never yielded and never dropped.
   - An adapter process crash may prevent delivery. That limitation is accepted, and
     reconciliation belongs to the control plane.
   - Rejected: no terminal event on an interrupted stream.
   - Rejected: synthesising harness-looking events.
   - Rejected: last terminal wins, or yielding duplicates.
   - Rejected: mapping EOF to `failed` or `succeeded`.
   - Rejected: adapter-side crash recovery.
   - ADR written: `docs/adr/20261204-adapter-observed-terminal-events.md`
5. **The contract schemas are validated by an in-house JSON-Schema subset whose keyword set is
   pinned by a test.** This follows the `forge-state.py:80` precedent.
   - Rejected: adding `jsonschema` (a new dependency, forbidden).
   - Rejected: Python-coded rules without a schema.
   - ADR written: `docs/adr/20261204-contract-schema-subset-validator.md`
6. **The 0.x runtime interface is synchronous: id-based methods plus a single-consumer event
   iterator.** `start()`/`resume()` return only after session creation, so the lifecycle is
   strict. Cancel happens between iterations.
   - Rejected: asyncio.
   - Rejected: callback or observer APIs.
   - Rejected: `start()` returning at launch with a `pending → terminal` edge.
   - ADR written: `docs/adr/20261204-runtime-interface-synchronous-iterator.md`
7. **`retryable` means "may succeed after a relevant state transition", adapters never retry,
   and runtime session cancellation is separate from scheduler task cancellation.**
   - Retry policy, and cancelling queued work before any session exists, belong to a future
     scheduler.
   - The runtime's `cancel()` acts only on an existing execution, is idempotent
     (`CancelOutcome`), and never rewrites a terminal.
   - Rejected: `retryable` as "safe to retry immediately".
   - Rejected: retry loops inside adapters (they hide failures and can double-spend a paid
     session).
   - Rejected: one cancel API for tasks and sessions (it would force either a session to exist
     before a queued task can be cancelled, or the runtime to own a queue).
   - ADR written: `docs/adr/20261204-retryable-means-after-a-state-transition.md`

## Glossary candidates

There is no `.claude/context/glossary.md` in this repository. These terms are candidates:
- **harness**: the host tool that runs sessions (Claude Code, Codex, OpenCode, Copilot).
- **prompt adapter** / **runtime adapter**.
- **capability**, **support level**, **verification status**.
- **WellForge guarantee**.
- **test double**: the fake. It is never called a harness.
- **execution** (one start or resume) versus **session** (the harness's conversation that
  resume continues).
- **process success** versus **task success** (an execution outcome versus an engineering evaluation outcome).
- **verification outcome** (`pass | fail | not_exercised`, from the suite) versus **verification status** (`declared | verified`, in a declaration).
- **session cancellation** (runtime) versus **task cancellation** (future scheduler).
- **unresolved execution**: started, with no terminal delivered (for example after an adapter crash).
