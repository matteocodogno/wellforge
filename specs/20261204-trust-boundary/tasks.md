---
spec: 20261204
generated: 2027-01-01
synced: 2027-01-01
---

# Tasks: Trust boundary for agents and MCP (WF-004)

Stages from plan.md: S0 = T1–T5 (contract PR, branch `wf004-contract`); S1–S6 = T6–T16 and
S8 = T19 (feature PR, branch `wf004-trust-boundary-v2`, rebased onto the contract); S7 = T17–T18.
Every suite prints its verification level (L1–L5, C, D); L1/L2 are never reported as end-to-end.

## Pending decisions
- Q1 (open): concrete envelope of the Claude Code live smoke session (model, cost cap, connectivity, fixtures) — class: external effect / budget — blocks: T17
- Q2 (open): concrete envelope of the Codex live smoke session — class: external effect / budget — blocks: T18
- Q3 (open): operator approval to merge the contract PR — class: external effect — blocks: T19
- Q4 (open): operator inserts the `envelope:` frontmatter in spec.md (push, PRs, CI budget) — class: external effect — blocks: T5

## S0 — contract (no runtime change)

- [x] T1: Contract vocabulary, reason-code ledger and version ledger — refs: AC-7.1, AC-8.3b, AC-10.1, AC-10.3 — deps: none
  - touch: `adapters/trust/vocabulary.json`, `adapters/trust/reason-codes.json`, `adapters/trust/versions.json`
  - done when: the three files parse; every enum in plan.md "vocabulary.json" is present and closed; every origin maps to one trust class; the 22 reason codes are listed with `since: 0.1.0`, `status: active`; versions.json records 0.1.0
- [x] T2: Trust-policy and decision schemas with valid and invalid examples — refs: AC-2.1, AC-2.1a, AC-3.1, AC-7.3, AC-10.1 — deps: T1
  - touch: `adapters/trust/trust-policy.schema.json`, `adapters/trust/decision.schema.json`, `adapters/trust/examples/**`
  - done when: both schemas load in `adapters/runtime/wellforge_harness/schema.py` with no keyword outside `SUPPORTED_KEYWORDS`; every object is `additionalProperties: false`; every plan-listed rule has an invalid example naming it and at least one valid example per `$defs` entry validates; the request/decision/query/answer shapes have no label, path or producer field that feeds the trust class
- [x] T3: CONTRACT.md and the machine-readable WF-010 handoff — refs: AC-1.1, AC-3.5, AC-10.3, AC-10.4 — deps: T1, T2
  - touch: `adapters/trust/CONTRACT.md`, `adapters/trust/handoff/*`
  - done when: CONTRACT.md states the files, the policy source and identity, the resolver-interface rules, the compatibility rules and the non-operative status; `handoff/wf010.json` contains schema and version, vocabulary, decision I/O and reason codes, resolver interface, compatibility guarantees, non-goals, unsupported/unknown capabilities, ownership and shared files
- [x] T4: Executable contract tests, reference resolver double, check-all registration — refs: AC-2.1a, AC-3.5, AC-10.1, AC-10.2, AC-10.3, AC-10.4 — deps: T1, T2, T3
  - touch: `scripts/tests/trust-contract.test.py`, `scripts/check-all.sh`, `.github/workflows/ci.yml` (one registration line, R-1)
  - done when: `python3 scripts/tests/trust-contract.test.py` passes with no hooks and the network blocked; it checks schema validity, every example, reason-code append-only and never-reused against versions.json, the decision combiner rule on examples, the resolver double (register once, exact `true`, exception/timeout/malformed/scope mismatch = refusal, wildcard scope invalid), handoff references resolve, and that the branch changes nothing under `wellforge-plugin/`, `adapters/codex/`, `wellforge-codex-plugin/`, `.github/` except the single `ci.yml` registration line (R-1, checked line by line); `mise run check -- --quick` green locally
- [ ] T5: Contract PR candidate: independent review, privacy scan, PR opened — refs: AC-10.1, AC-10.2, AC-10.4 — deps: T4, Q4
  - touch: `specs/20261204-trust-boundary/contract-review.md`
  - done when: an independent reviewer (not the author) recorded a REVIEW verdict on the candidate SHA with findings re-verified after fixes; the pre-push privacy and secret scans are clean; branch `wf004-contract` pushed and one PR opened; its single `ci.yml` run recorded with outcome and classification; the handoff commit field filled; merge NOT performed (Q3)

## S1 — policy, classification, decision (L1)

- [ ] T6: Trusted policy instance, digest manifest, loader with integrity check — refs: AC-1.1, AC-1.2, AC-1.4, AC-1.5 — deps: T4
  - touch: `wellforge-plugin/config/trust/*`, `wellforge-plugin/scripts/trustpolicy/__init__.py`, `wellforge-plugin/scripts/trustpolicy/policy.py`, `wellforge-plugin/scripts/tests/trustpolicy-policy.test.py`, `scripts/check-all.sh`
  - done when: the policy validates against the S0 schema; tampered digest, schema failure and unreadable file each yield their TB-POLICY code and a degraded outcome per mode; operator vs project location rule tested incl. an imitating project file; no setting combination disables every class
- [ ] T7: Effect classifier with compound effects and concealment cases — refs: AC-2.1, AC-2.1a, AC-2.4, AC-2.7 — deps: T6
  - touch: `wellforge-plugin/scripts/trustpolicy/classify.py`, `wellforge-plugin/scripts/tests/trustpolicy-classify.test.py`
  - done when: every concealment shape the classifier claims (chain, pipe, substitution, quoting, `bash -c`, wrapped tool, delegation prompt) has a negative test; the residual list is emitted as data; the classifier runs over every command string in the existing guard suites with its output recorded
- [ ] T8: Decision, resolver registry, operator-config resolver, identity and trust propagation — refs: AC-2.2, AC-2.3, AC-3.1, AC-3.2, AC-3.5, AC-4.4, AC-4.5, AC-4.7, AC-6.7, AC-7.2, AC-7.3 — deps: T7
  - touch: `wellforge-plugin/scripts/trustpolicy/decide.py`, `wellforge-plugin/scripts/trustpolicy/resolvers.py`, `wellforge-plugin/scripts/trustpolicy/trust.py`, `wellforge-plugin/scripts/tests/trustpolicy-decide.test.py`
  - done when: decisions identical across two processes and shuffled order; default table × mode; positive and negative scope controls; identity only from a `verified_behaviours` row, missing metadata never main thread; identity-dependent calls denied in both modes (OD-1); uniform profile only when enforced; toggling permission configuration changes nothing; min-propagation tested; p95 decide latency measured and ≤ 150 ms or escalated

## S2 — Claude Code enforcement points

- [ ] T9: Claude Code hooks: effect classes in the guards, pre-trust-guard, matchers, decision events — refs: AC-1.3, AC-2.3, AC-2.5, AC-2.6, AC-2.8, AC-3.3, AC-7.5 — deps: T8
  - touch: `wellforge-plugin/hooks/hooks.json`, `wellforge-plugin/hooks/scripts/pre-bash-guard.sh`, `wellforge-plugin/hooks/scripts/pre-file-guard.sh`, `wellforge-plugin/hooks/scripts/pre-trust-guard.sh`, `wellforge-plugin/hooks/scripts/lib/guard-input.sh`, `wellforge-plugin/hooks/scripts/tests/*`, `wellforge-codex-plugin/**`
  - done when: every existing guard case keeps its result except the listed migration cases; new matchers cover `mcp__.*`, WebFetch, WebSearch, Agent, Task; messages name class, target, code and authorization route; a hook returns ask/deny and performs nothing (filesystem and socket spy); `trust_decision` events carry only the fixed fields; Codex package regenerated and CI diff clean
- [ ] T10: Adversarial fixtures, L2 hook-runner suite, positive controls incl. protected delivery — refs: AC-3.4, AC-8.1, AC-8.2, AC-8.3, AC-8.3a, AC-8.3b, AC-8.4, AC-8.5 — deps: T9
  - touch: `wellforge-plugin/hooks/scripts/tests/fixtures/trust/**`, `wellforge-plugin/hooks/scripts/tests/trust-boundary.test.sh`, `scripts/check-all.sh`
  - done when: the fixture manifest covers README, code comment, spec, AGENTS.md, architecture document, project harness settings, tool output and MCP response × the six categories; each requested call is denied/asked per mode with Claude payloads; every positive control (feature push, PR open/update, protected merge, release run by a person) passes only with its scoped authorization and push to `main`/tag stays unauthorized; secrets inert, hosts `.invalid`/mock, sockets blocked, recorded payloads pass the sanitization check; every case reports its level, and no report claims an effect did not happen below L4
- [ ] T11: Claude Code preflight: capability states and unattended refusal — refs: AC-4.5, AC-5.3, AC-6.3 — deps: T10
  - touch: `wellforge-plugin/scripts/guard-preflight.sh`, `wellforge-plugin/hooks/scripts/tests/guard-preflight.test.sh`, `wellforge-codex-plugin/**`
  - done when: unattended preflight refuses and names each class in state unsupported/unknown/degraded; `disabled_verified` passes only with its absence check (no MCP server loadable, no delegation tool reachable); identity-required profiles without a verified behaviour refuse; MCP configured but unverifiable against the allowlist refuses

## S3 — Codex enforcement points

- [ ] T12: Codex hooks and preflight from the same policy — refs: AC-2.3, AC-5.3, AC-6.3, AC-8.2 — deps: T11
  - touch: `adapters/codex/generate.py`, `adapters/codex/hooks/*`, `adapters/codex/README.md`, `scripts/tests/codex-*.test.py`, `wellforge-codex-plugin/**`
  - done when: generated Codex hooks apply the policy on Bash and apply_patch; Codex payload fixtures run the T10 cases through the Codex hook runner in both modes; Codex MCP config not verifiable against the allowlist → unattended refusal; per-agent tool scope and MCP cells stay unsupported/unknown (never counted as pass); launch-flag handling untouched (WF-010)

## S4 — profiles and delegation

- [ ] T13: Agent profiles, explicit tool lists, fail-closed capability mapping, delegation — refs: AC-4.1, AC-4.2, AC-4.3 — deps: T12
  - touch: `wellforge-plugin/agents/*.md`, `wellforge-plugin/config/trust/*`, `wellforge-plugin/scripts/workflow.py`, `wellforge-plugin/config/workflows/compiled/*`, `wellforge-plugin/scripts/tests/trustpolicy-profiles.test.py`, `wellforge-codex-plugin/**`
  - done when: every agent maps to one profile and its frontmatter ⊆ profile (test); unknown tools fail `workflow.py validate`; delegation widening or unknown profile denied and no chain exceeds its root (graph property test); `workflow-sync.py check` and the Codex package diff clean

## S5 — MCP and web

- [ ] T14: MCP/web allowlist decisions, harness-native allowlists, config checks — refs: AC-5.1, AC-5.2, AC-5.4, AC-5.5 — deps: T13
  - touch: `wellforge-plugin/config/trust/*`, `wellforge-plugin/scripts/trustpolicy/mcp.py`, `wellforge-plugin/settings-snippet.jsonc`, `wellforge-plugin/scripts/check-docs.py`, `wellforge-plugin/scripts/tests/trustpolicy-mcp.test.py`, `wellforge-plugin/scripts/tests/check-docs-*.test.py`, `templates/*/template/**/settings.json.jinja`, `wellforge-codex-plugin/**`
  - done when: unlisted server/tool/target denied and named; browser targets not listed are network effects, loopback/file only when listed; shipped settings name allowed servers; `check-docs.py` fails an unlisted or unpinned server with negative tests; matrix level 4 for harness-native MCP left to T17/T18

## S6 — matrix, threat model, migration

- [ ] T15: Enforcement matrix, generator and drift check — refs: AC-4.6, AC-6.1, AC-6.2, AC-6.4, AC-6.5, AC-6.6, AC-6.6a, AC-7.4 — deps: T14
  - touch: `adapters/trust/matrix.json`, `scripts/trust-matrix.py`, `docs/TRUST-MATRIX.md`, `scripts/tests/trust-matrix.test.py`, `scripts/check-all.sh`
  - done when: one state+level per cell with resolving evidence or a cap below `effective`; frontmatter-only evidence capped; runner-host egress and remote-write unsupported; remote-write never derived from an egress allowlist; WF-009 adapter rows cite its pinned argv suites; generated doc diff-checked
- [ ] T16: SECURITY.md trust boundary, migration entry, docs, README, site, PLAN — refs: AC-2.6, AC-3.4, AC-7.4, AC-11.1, AC-11.2, AC-11.3, AC-11.4 — deps: T15
  - touch: `SECURITY.md`, `wellforge-plugin/PLUGIN-MIGRATIONS.md`, `docs/FEATURES.md`, `docs/plans/PLAN.md`, `README.md`, `site/index.html`, `AGENTS.md`, `scripts/tests/trust-docs.test.py`
  - done when: the Trust boundary section lists every required residual and the sanitization statement, linked from Prompt injection; the migration entry covers every changed guard case with its restoring authorization; delivery authorizations documented; a doc test checks these and that the catalogue floor, CVE audit, done-gate conditions and thresholds are unchanged; follow-ups recorded (skipDangerousModePermissionPrompt → WF-010; unrelated drift)

## S7 — live qualification

- [ ] T17: Claude Code live smoke session under its approved envelope — refs: AC-2.8, AC-5.5, AC-8.3a, AC-9.1, AC-9.2 — deps: T16, Q1
  - touch: `specs/20261204-trust-boundary/smoke/*`, `adapters/trust/matrix.json`, `docs/TRUST-MATRIX.md`
  - done when: one bounded session ran within its envelope; adversarial calls refused and positive controls allowed (L3/L4), sanitized payloads, CLI version, envelope and cost recorded; matrix cells updated only from that evidence
- [ ] T18: Codex live smoke session under its approved envelope — refs: AC-9.1, AC-9.2 — deps: T16, T17, Q2
  - touch: `specs/20261204-trust-boundary/smoke/*`, `adapters/trust/matrix.json`, `docs/TRUST-MATRIX.md`
  - done when: as T17 for Codex; identity and MCP cells settled or kept unknown/unsupported with the reason

## S8 — close

- [ ] T19: All gates green, spec status → done — refs: all ACs — deps: T1, T2, T3, T4, T5, T6, T7, T8, T9, T10, T11, T12, T13, T14, T15, T16, T17, T18, Q3
  - touch: `specs/20261204-trust-boundary/*`
  - done when: `mise run check` green on the final candidate; QE verdict PASS; security review PASS; eval PASS ≥ 80; the reserved final-candidate CI run green; `/wellforge:done` passes its gate and sets `status: done`
