# Decisions — Harness capability contract (WF-005)

Choices the agents made that the spec, plan and tasks did not dictate. Disagree with one?
It is drift: amend the spec/plan and re-sync tasks — do not quietly edit the code.

## T1 · backend-dev · 2026-12-04
- assumption: category titles live in an `x-categories` schema annotation; CONTRACT.md has one `###` per category and each capability states `Category: <slug>`; tests check both directions — where: `harness-declaration.schema.json`, `CONTRACT.md`
- reinterpretation: capability sections sit under `## Capabilities` and guarantee sections under `## WellForge guarantees`; tests parse by their H2 — where: `CONTRACT.md`, `harness-contract.test.py`
- default: `partial` accepts `provided_by` `harness` or `wellforge`, not `none` — where: schema `$defs.capability`
- scope: the validator has no `format`, `oneOf`, `not`, `uniqueItems`; `$ref` local only; date-times by `pattern`; an unknown keyword raises `SchemaError` (ADR contract-schema-subset-validator) — where: `schema.py`
- default: the ledger enforces major/minor bump rules only from 1.0; before 1.0 versions must strictly increase — where: `contract.check_ledger`
- assumption: `runtime.schema.json` is complete in T1 (16 error codes, reason rules) — where: `runtime.schema.json`

## T2 · backend-dev · 2026-12-04
- assumption: a capability no repo file establishes is `unknown`, with a reference quoting what was searched and a `settle` — where: all four declarations
- assumption: Claude Code `isolation` is `partial` (worktree yes; DB, ports, caches no); evaluation evidence `emulated` via run trace and CI gates — where: `claude-code.prompt.json`
- assumption: Codex `hooks.ask` `unsupported`; Copilot `hooks.block` `emulated` (git hooks at commit time) — where: `codex.prompt.json`, `copilot.prompt.json`
- assumption: OpenCode and Copilot `evaluation_evidence` `emulated` via CI gates; Codex `partial` via the trace — where: declarations
- scope: `notices` deferred to T7 — where: declarations
- default: `harness_version` states what the repo knows ("plugin 2.78.1; CLI version not recorded") — where: declarations
- default: `refs --fix` relocates only an exactly-once quote and never rewrites a resolving reference; multi-line quotes use a `lines: "a-b"` range of up to 3 lines — where: `contract.py`
- default: `harness-contract.py validate` runs as its own step in ci.yml and check-all.sh — where: ci.yml, check-all.sh
- result: every value is `declared`; none `verified` (no repo file records a host version and date — finding F-1)

## T3 · backend-dev · 2026-12-04
- reinterpretation: `cancel()` on a pending execution raises `AdapterError(invalid_state, retryable=True)` — accepted by the maintainer at plan approval — where: `interface.py`, `CONTRACT.md`
- reinterpretation: the `contract_md_*` cases live in `harness-runtime.test.py`, not `harness-contract.test.py` — why: T3's touch list — where: tests
- default: `RETRYABLE_DEFAULT` has 15 entries; `invalid_state` is deliberately absent and must be given per case — where: `errors.py`
- scope: `StartRequest` self-validates (`invalid_request`); `Result` raises for a non-terminal state or a `process_succeeded` inconsistent with `succeeded`, so "interrupted is never success" is a type-level invariant — where: `interface.py`
- scope: CONTRACT.md has its own short Boundaries section (the runtime README repeats it in T9) — where: `CONTRACT.md`
- reinterpretation: the `guards-fail-closed` guarantee says a guard that cannot read its input asks or denies (ADR 20261202), not "blocks" — where: `CONTRACT.md`
- default: the stdlib-only import scan bans network modules and allows `subprocess` only in `conformance/prompt_suite.py`; `can_transition()` and `terminal_events()` are exported helpers, not operations — where: `harness-runtime.test.py`, `interface.py`
- follow-up: `scripts/README.md` needs a `harness-contract.py` entry (T9); declaration line references shift when T6–T8 edit READMEs/generators — `harness-contract.py refs --fix`; the OpenCode generator docstring ("Hooks are NOT generated here") contradicts its README (T6/T7)
