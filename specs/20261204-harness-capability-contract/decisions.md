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

## T4 · backend-dev · 2026-12-04
- scope: `fake.runtime.json` declares every capability `declared`, not `verified` (the contract test forbids `verified` without dated evidence); the behaviour is covered by `harness-runtime.test.py` — where: `fake.runtime.json`
- default: the full fake declares 11 operation-backed capabilities `native` (`provided_by: harness` — the fake plays the harness), `isolation` and the 11 capabilities without an operation `unsupported`; nothing `unknown` — where: `fake.runtime.json`
- assumption: probes pick a scenario through `StartRequest.metadata["scenario"]` (default `success`; unknown → `invalid_request`) — where: `fake/adapter.py`
- assumption: the stream is read lazily; `settle(eid)` lets a harness finish unobserved; `launches()`/`launch_log` count every launch attempt — where: `fake/adapter.py`
- assumption: a cancel lands at the scenario's `cancel_at` or at the reached instant; a natural terminal at that instant stands (never relabelled); cancel beats a same-instant deadline, an earlier deadline beats a later cancel — where: `fake/adapter.py`
- assumption: `Result.error` is set only for failed/timed_out/interrupted (last error event excluding non-fatal `malformed_event`); artifacts only when the harness sent the terminal — where: `fake/adapter.py`
- assumption: an invalid first line raises `interrupted` with the raw cause; an unparseable final line with no terminal → `error{malformed_result}` + `interrupted/malformed_terminal`; elsewhere a non-fatal `error{malformed_event}`; `protocol_violation` takes the terminal's timestamp — where: `fake/adapter.py`
- assumption: usage is made session-cumulative by the adapter; resume continues from the last cumulative value; unreported fields stay None — where: `fake/adapter.py`
- assumption: capability → operation mapping pinned to the catalogue's `x-exercised-in` (`events` stands for structured_output and errors; `result` for artifacts; timeout/isolation/tool_permissions checked only when requested) — where: `fake/adapter.py`
- default: scenario `session_id` used only if free, else `sess-<scenario>-NNNN`; `harness_version` "none: scripted scenarios replayed in memory" — where: scenarios, declaration
- evidence: 22 one-line mutants of `adapter.py` killed (one survivor fixed by a new tie test)

## T5 · backend-dev · 2026-12-04
- reinterpretation: the network blocker imports `socket` dynamically because the stdlib scan bans a static `socket` import in the package — where: `conformance/runtime_suite.py`
- assumption: a behaviour case for a capability declared `unsupported` is not reported (its U case speaks); a case needing an unsupported capability is `not_exercised` naming it; `unknown` fails its K case — where: `runtime_suite.py`
- assumption: T-cases run per probe present; each missing probe is its own `not_exercised` case; T5 split into T5a/T5b — where: `runtime_suite.py`
- assumption: "no fabrication" checks harness-sourced events are a prefix of the transcript (equality only when a harness terminal ended the run) — where: `runtime_suite.py`
- assumption: R3 is `not_exercised` when no error was observed; R5 needs a `timeout` probe; R9 uses `basic` with `isolation="worktree"` — where: `runtime_suite.py`
- default: reduced fake = full fake with cancel, resume and usage unsupported; `fixture(overrides, only_probes)` for others — where: `fake/fixture.py`
- scope: meta-fake expectations are exact failing-case sets (target plus documented knock-ons) — where: `harness-conformance.test.py`
- default: `format_report` never lists a not-exercised case as passed and ends an ok verdict with "not a claim of verification" — where: `conformance/report.py`
- result: full fake 35 pass / 0 fail / 11 not_exercised; reduced 28 / 0 / 11; 12 meta fakes and 2 lying fakes each fail; EchoAdapter passes the unchanged suite
- follow-up (ADR candidate): "not_exercised is a third outcome; ok means no failures, never verified"

## T6 · backend-dev · 2026-12-04
- reinterpretation: `CURATED_COMMANDS` is rendered with textwrap (30-column first line, width 91) so the guide stays byte-identical in both Codex modes — where: `adapters/codex/generate.py`
- scope: `check_curated()` runs first in `main()` for `--out` and `--package`, so a missing curated command writes nothing — where: `adapters/codex/generate.py`
- default: Copilot roles are names only, ending "Each mode's description in the picker says what it is for." — where: `adapters/copilot/generate.py`
- default: the SMOKE-TEST checklists say "one per `wellforge-plugin/agents/*.md`; smoke-test.py prints the count"; the ticked Copilot record keeps its `[x]` — where: `adapters/*/SMOKE-TEST.md`
- scope: also fixed "parallel 10-agent orchestration" at `MULTI-TOOL-SUPPORT.md:76` — where: `docs/plans/MULTI-TOOL-SUPPORT.md`
- assumption: `no_literal_agent_lists` flags string literals equal to an agent name or containing `wf-<name>`; docstrings, comments and prose are allowed — where: `adapter-agents.test.py`
- default: generators keep their own body parsing and take only the id list from `canonical` (byte-identical output) — where: the three generators
- result: Codex package regenerated with no diff; Codex `--out` and OpenCode output byte-identical; Copilot differs only in the roles paragraph; red-first (13 of 14 cases failed before the code)

## T7 · backend-dev · 2026-12-04
- default: report lines show `level  id  limitation — fallback: …`, header with the contract version and declaration path, tail `+ N unknown (ids) — see docs/HARNESS-CAPABILITIES.md` — where: `contract.report_lines`
- scope: Codex prints the report too (both modes); every generator loads and validates its declaration before writing and exits if invalid — where: the three generators
- reinterpretation: P2 (report lines at the declared level, nothing more) is the "matching notice" check; `notices[]` are extra output notices checked by P3 — where: `prompt_suite.py`
- assumption: for the Claude Code plugin, P1 reads plugin.json; P2 and P4 are `not_exercised` (no generator, no coverage block) — where: `prompt_suite.py`
- assumption: P2 also fails when the report lists a capability declared native/unknown or at another level ("claims more") — where: `prompt_suite.py`
- assumption: P3 notice texts are exact substrings of today's generated output (brittle by intent) — where: the four declarations
- default: `declared_absent` injected from smoke-test.py so the package stays stdlib-only; the conformance CI line becomes `uv run --with pyyaml python` — where: `prompt_suite.py`, ci.yml
- residual: free prose in translated commands is not checked ("claims no more" is partial); to be stated in CONTRACT.md (T8/T9)
- follow-up: `prompt_suite.py` leaks its temp dir if an exception escapes mid-run

## T8 · devops · 2026-12-04
- reinterpretation: the plan's AC-5.2 example ("OpenCode post-spec-guard set to ✓") cannot fail under the plan's own rule (✓ only forbids unsupported/unknown, and OpenCode `hooks.block` is partial); the rule is implemented as written and tested with cases that do fail (native over ✗, ✓ over unsupported) — where: `scripts/harness-contract.py` `row_problems`, `harness-matrix.test.py`
- default: a `~` README row requires `partial` or `emulated` — where: `row_problems`
- default: README blocks omit the summary for native rows (a quoted summary duplicated the README line and made `refs --fix` refuse) — where: `render_block`
- assumption: per-hook tables get a bold caption instead of renaming `## Support tier (honest)`, which declaration references quote — where: adapter READMEs
- default: `sync` renders, then `refs --fix`, until a round changes nothing (max 3), then validates — where: `cmd_sync`
- scope: the CONTRACT.md residual ("What the prompt checks do not cover": free prose in translated commands is not checked) and a Files-table row were added; declaration `lines` moved via sync (both outside T8's touch list) — where: `CONTRACT.md`, declarations
- assumption: the matrix test copies every cited file into its temp tree — where: `harness-matrix.test.py`

## T9 · devops · 2026-12-04
- scope: files beyond T9's touch list: `docs/adr/20261204-conformance-not-exercised-outcome.md` (requested), `scripts/README.md` (requested), `harness-matrix.test.py` extended with the cross-doc link check — where: those files
- default: the matrix links `adapters/runtime/` as a directory; the site links the matrix on GitHub `main` — where: `render_matrix`, `site/index.html`
- default: the Boundaries table appears in both CONTRACT.md and the runtime README; no test ties the two — where: both files
- follow-up: `contract_states_prose_residual` matches a hard-wrapped sentence (brittle); README per-hook rows for hooks outside `HOOK_CAPABILITIES` are not checked; renderer negatives proven by negative cases only, no separate mutation pass
- note: the OpenCode generator docstring was already corrected in T6 (the agent's follow-up about it is stale)

## T10 security fix round (round 1 of 2) · backend-dev · 2026-12-04
First owasp review: PASS WITH NOTES with 2 medium (treated as defects) — M1 overclaimed `guards-fail-closed` on Claude Code `hooks.block`; M2 conformance R8 did not check `enforced_by` provenance — and 5 low.
- result: M1 scoped to the PreToolUse guards (pre-bash-guard, pre-file-guard — confirmed by grep: the only `wf_degraded` callers) with the `WELLFORGE_ALLOW_DEGRADED=1` override, the post-/Stop/SubagentStop guards and command-text approximation as limitations; same scoping applied to codex `hooks.block`/`hooks.ask`; CONTRACT.md guarantee text scoped — where: declarations, `CONTRACT.md`
- reinterpretation: R8 maps `provided_by: harness` → `enforced_by: harness`, anything else → `wellforge`; two provenance meta fakes are separate cases (META stays 12) — where: `runtime_suite.py`, `harness-conformance.test.py`
- default: reader line limit 1,048,576 characters (a reader requirement in CONTRACT.md "Errors"); RecursionError is malformed — where: `fake/adapter.py`, `CONTRACT.md`
- default: `CaseResult.detail` capped at 500 characters — where: `conformance/report.py`
- scope: network blocker also patches `connect_ex`, `sendto`, `getaddrinfo` and fails a case on any blocked attempt even if swallowed; subprocess/other-process egress stated as not covered — where: `runtime_suite.py`
- reinterpretation: P0 containment rejects generator paths outside the root; three tests moved to relative stub paths rather than relaxing the rule; scratch dir always cleaned up — where: `prompt_suite.py`, tests
- reinterpretation: codex `approval_modes` native → partial, fallback "The person chooses the policy when starting the session; the CI gates apply under any policy" (agent wording) — where: `codex.prompt.json`
- default: claude-code `tool_permissions` and `approval_modes` stay native with "Enforcement is the host's; not tested here." — where: `claude-code.prompt.json`

## T10 eval fix round (round 2 of 2) · backend-dev · 2026-12-04
First eval: PASS 81.8 (report kept in audit-logs/WF-005/eval/), with an overclaim (Copilot `hooks.block` emulated) and a suite that could say ok without exercising declared capabilities; fixed before closing, maintainer-approved.
- default: Copilot `hooks.block` → `unsupported` (no tool-call hook runtime; fallback commit-time lefthook + CI); README per-hook rows re-marked ✗ — where: `copilot.prompt.json`, `adapters/copilot/README.md`
- reinterpretation: Codex `usage` → `partial`, provided_by harness, no guarantee (a best-effort trace is not a guarantee) — where: `codex.prompt.json`
- scope: Copilot and OpenCode `evaluation_evidence` `emulated` → `partial` (CI output is not a trace) — where: declarations
- assumption: Claude Code `subagents.parallel` → `unknown` (no repo text states the host runs subagents concurrently; settle in WF-005B) — where: `claude-code.prompt.json`
- default: Claude Code `skills`, `tool_permissions`, `context_injection`, `evaluation_evidence` keep their level on stronger quotes with summaries reworded to what the quotes support — where: `claude-code.prompt.json`
- scope: `SuiteReport.complete` + `lacking_coverage`, separate from `ok`; R2 also covers structured_output, R10 artifacts; L2 and U/S/N/K cover nothing; a failing case uncovers its capability; `complete` is None for the prompt suite — where: `conformance/report.py`, `runtime_suite.py`; ADR addendum in `docs/adr/20261204-conformance-not-exercised-outcome.md` (main loop)
- scope: CONTRACT.md, adapters/README.md and the site sentence scoped to what is checked/guaranteed; WF-005B/C in PLAN.md and AGENTS.md require `complete: true` — where: those files
- default: `contract.inside` public, `_inside` kept as alias; `canonical._frontmatter_name` uses a with-block — where: `contract.py`, `canonical.py`
- open (from eval, not fixed): the README per-hook rule lets ✓ over `partial` (T8)

## T10 fix round 3 (beyond the 2-round cap, approved by the maintainer 2026-12-05) · backend-dev
Second eval: PASS 81.8 (kept in audit-logs/WF-005/eval/), but `complete` credited artifacts and isolation without checking them and the renderer labelled every WellForge-provided value a guarantee.
- scope: R10 no longer credits artifacts; new R11 compares `result().artifacts` with the fixture's `expected_artifacts` (none declared → not_exercised, artifacts lacking) — where: `runtime_suite.py`, `fake/fixture.py`
- scope: `session_started.data.isolation` added (optional on the wire, required by R9); R9 requests worktree and sandbox and requires the reported isolation to equal the request; the fake reports what it applied — where: `runtime.schema.json`, CONTRACT.md, `fake/adapter.py` (ADR addendum: `docs/adr/20261204-harness-capability-contract.md`)
- default: `provided_by: wellforge` without guarantee ids renders "WellForge fallback (no guarantee)" — where: `scripts/harness-contract.py`
- reinterpretation: README per-hook `~` is allowed over `unknown` (trace-subagent ported; tokens unknown); ✓ over unknown and ✗ over native stay errors — where: `row_problems`
- default: Codex `usage` → `unknown`, provided_by none, with a settle — where: `codex.prompt.json`
- scope: placeholder quotes replaced (Claude Code mcp, hooks.block, context_injection, checkpoint); a test fails any non-unknown reference whose quote is a single token or a heading; headings on `unknown` entries left — where: declarations, `harness-contract.test.py`
- reinterpretation: the 1.0 gate uses a top-level `conformance` record per real runtime declaration with `complete: true`, not a per-capability evidence entry — where: schema, `contract.check_stability`
- limitation: R9 trusts the adapter's own isolation report; a conformance record is a record of a run, not proof — stated in CONTRACT.md

## T10 close · main loop · 2026-12-05
- result: third eval PASS 81.8 (all three eval reports kept in audit-logs/WF-005/eval/); QE PASS after each round; security PASS after round 1 (no re-review after rounds 2–3, which changed no auth or dependencies; round 3 added an optional `isolation` wire field and a `conformance` declaration record). Fix rounds: 3, the third approved by the maintainer beyond the cap.
- follow-ups for WF-005B (not fixed, open):
  - surviving eval mutants: R9 checking only `worktree` (not `sandbox`) and R11 comparing only the artifact count pass the suite; no test for a README `~` over `native` or for an invalid `isolation` enum value — add the doubles/cases
  - the Claude Code prompt declaration marks start/structured_output/resume/usage/budget/result/approval_modes `native` from headless `claude -p` evidence, while CONTRACT.md defines a prompt-adapter row as not the headless capability; move those to the WF-005B runtime declaration or amend the definition
  - expected artifacts and resume history are supplied by the adapter's own fixture; `fake/fixture.py` hard-codes the expected artifact (read it from the scenario); the fake's isolation comment overstates what it applies
  - the README per-hook rule still lets ✓ over `partial`; `~` over `unknown` was allowed in round 3
  - PLAN.md Phase 53 summary line does not mention `complete: true` (the WF-005B/C items do)
  - the Copilot roles paragraph lost its per-role descriptions (T6 decision)
  - contract 0.1.0 gained two optional fields in place (ADR addendum)
- note: the third evaluator copied the tree to /tmp (outside the workspace) for mutants without asking; the copy was deleted
