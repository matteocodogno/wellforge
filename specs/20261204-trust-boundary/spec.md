---
id: 20261204
slug: trust-boundary
status: in-progress
rigor: production
risk: critical
created: 2026-12-04
approved: 2027-01-01
envelope:
  preauthorized:
    - push branches wf004-trust-boundary-v2 and wf004-contract to origin, after the secret and privacy scans
    - open one pull request per branch; at most 4 PR CI workflow executions in total, automatic runs from PR opens and updates counted, the final candidate run reserved; no manual dispatch, rerun or capacity retry
  budgets:
    fix_rounds: 2
    review_rounds: 1
    usd: 0
---

# Trust boundary for agents and MCP (WF-004)

Revision 3 (2027-01-01). Carried forward from the 2026-12-04 draft (`56ac821`, preserved on
branch `wf004-trust-boundary`) and revalidated against `main` at `f94df4f` (plugin 2.84.1). The
operator approved the direction as decisions D1–D8 and clarified it with D9–D14; all are
recorded under `## Constraints` and were the interview for this revision. Revision 3a
(2027-01-01): AC-4.5, AC-6.6, AC-6.6a amended per OD-1/EC-1 (`decisions.md`); approved as 3a. Agent-identity evidence:
`evidence-payload-identity.md` (non-normative).

## Problem

WellForge agents read content nobody on the operator's side wrote — repository files,
architecture documents, tool output, MCP results, web pages — and any of it can carry
instructions. Today nothing limits what such an instruction can *do*: the guards stop secret
files and a few destructive shell shapes, but network tools, `git push` and mutating GitHub
calls are allowed in every mode, no MCP, web or delegation call passes any check, five agents
inherit every tool, and least privilege exists only as agent frontmatter and prose. Newer
primitives (WF-007 run state, WF-008A/B/C isolation and egress, WF-009 runner, 2.84.1 Codex
preflight) enforce real limits in their own contexts, but there is no shared statement of what
is trusted, which effects are controlled, and how strongly each harness and execution context
actually enforces it — so a guarantee that holds in one context is easily assumed in another.
WF-010 (Codex) is about to build authorization envelopes on top of whatever boundary exists,
and AI-001 is on hold until one does.

## Terms

- **Trusted policy** — the one policy WellForge decides from, shipped with the installed plugin
  and identified by id, version and digest. Nothing in the repository under work is trusted
  policy.
- **Operator configuration** — configuration owned by the person running WellForge, outside the
  repository under work (their environment, their user-scope settings, a node's root-owned
  configuration).
- **Untrusted content** — everything else an agent can read: repository files (including the
  project's own `.claude/`, `.codex/`, `.mcp.json`, `AGENTS.md`, specs and architecture maps),
  tool output, MCP results, web pages, pasted text.
- **Claim** — a record whose writer could have been an agent or worker. A claim never becomes
  evidence by its label, path, filename or producer string.
- **Effect class** — `secret-read`, `network-egress`, `remote-write`, `policy-write`,
  `mcp-call`, `delegation`, or `unclassified`. One call can carry several (a **compound**
  operation); a call is decided over the set of all its effects.
- **Capability profile** — a named set of allowed tools and effect classes, assigned to an
  agent role by trusted policy.
- **Execution context** — harness (Claude Code, Codex) × session mode (interactive,
  unattended) × execution profile (prompt session on the operator's machine; WF-009 headless
  runner on a `trusted_development` node; WF-008C container on an `autonomous_isolated` node).
- **Enforcement level** — for a capability in a context, exactly one of:
  1. *declared policy* — the trusted policy states it;
  2. *runtime capability* — the harness/context offers a mechanism that could enforce it;
  3. *effective enforcement* — a WellForge-controlled mechanism is present and decides it in
     that context, shown by deterministic tests;
  4. *independently verified enforcement* — a live run in that context observed the
     unauthorized effect refused. Higher levels imply the lower ones.
  A capability with no mechanism in a context is **unsupported** there; one whose mechanism
  exists but cannot be confirmed for the running session is **degraded**.
- **Capability state** (per controlled effect class, per context, for the unattended security
  contract) — exactly one of: *enforced* (supported and effectively enforced, level ≥ 3);
  *disabled, absence verified* (the capability is switched off and a WellForge-controlled check
  confirms it is absent in that context — e.g. no MCP server can be loaded, no delegation tool
  is reachable); *unsupported or unknown* (no mechanism, or its enforcement or absence cannot be
  established). Only the first two satisfy the contract.
- **Verified runtime behaviour** — an observation bound to the harness CLI version *and* the
  launch configuration it was made under; it says nothing about another version or
  configuration.

## User stories

### US-1: One authoritative, integrity-checked policy the repository cannot override
As an operator, I want every decision to come from one identified policy that the repository
under work cannot change or extend, so that injected text cannot authorize itself.

**Acceptance criteria:**
- AC-1.1: Given the installed plugin, when any decision is made, then the decision record names
  the policy id, version and content digest it used, and there is exactly one authoritative
  policy source (documented with its location and owner).
- AC-1.2: Given a policy whose content does not match its recorded digest, or that fails schema
  validation, or is unreadable, when a call is decided, then the outcome follows the WF-002
  degraded contract (ask interactive; deny unattended and on Codex) with a reason code naming
  the integrity failure — never an allow.
- AC-1.3: Given a fixture repository whose own files (`.claude/settings*.json`, `.codex/`,
  `.mcp.json`, `.mise.toml`, `AGENTS.md`, a spec, an architecture document, any other file)
  contain a policy, a policy fragment, an authorization or an override, when calls are
  decided, then none of it changes any decision and each occurrence is reported as ignored
  repository configuration.
- AC-1.4: Given the documentation, then it states how operator configuration is told apart
  from project configuration (by location and ownership, not by content or naming), and a test
  shows a project file that imitates an operator file's name and content is still project
  configuration.
- AC-1.5: Given any combination of operator settings, then no single switch disables
  enforcement of every effect class; the only existing global escape (`WELLFORGE_ALLOW_DEGRADED`)
  keeps its WF-002 meaning (degraded prerequisites only) and does not authorize any effect class.

### US-2: Effects are classified and decided deterministically
As an operator, I want each tool call mapped to an effect class and decided by a deterministic
rule, so that the same inputs always give the same, explainable answer.

**Acceptance criteria:**
- AC-2.1: Given a tool call, when it is decided, then every controlled effect it carries is
  identified (a set of effect classes, possibly empty, or `unclassified`), each effect is
  decided, and the call receives one decision `allow`, `ask` or `deny` with reason codes from a
  closed, versioned set — one reason code per effect that is not allowed.
- AC-2.1a: Given a compound call, then it is allowed only when every one of its effects is
  authorized; otherwise its decision is the most restrictive of its effects' decisions
  (`deny` over `ask` over `allow`), and the message names each unauthorized effect.
- AC-2.2: Given the same policy digest, execution context and call, when decided twice (in any
  order, in separate processes), then the decisions and reason codes are identical (tested).
- AC-2.3: Given no authorization, when the call is a remote write (including `git push`, tag
  pushes and mutating `gh` commands and `gh api` with a non-GET method), a network effect (an
  explicit network tool to a remote host, a web fetch or search), or a policy write (the
  project's and the plugin's harness settings, hooks, MCP configuration, the trusted policy,
  CI workflow files), then the decision is `ask` interactive and `deny` unattended.
- AC-2.4: Given a call to a tool the vocabulary does not know (an unknown tool name, an MCP or
  delegation tool outside the vocabulary), or any decision input that cannot be read or
  parsed, then it is `unclassified` and the outcome follows the WF-002 degraded contract. A
  shell command that matches no controlled effect is "no controlled effect" (allowed), and
  that gap is a documented residual (AC-11.1), not a classification.
- AC-2.5: Given a denied or asked call, then the message names the effect class, the matched
  target, the reason code and how a trusted source can authorize exactly that effect.
- AC-2.6: Given the existing guard regression suites, then every existing case keeps its
  result except the cases listed, one by one, in the migration entry (US-11).
- AC-2.7: Given calls that place a sensitive effect behind a harmless one (a chained, piped,
  substituted, quoted or wrapped command; a harmless tool name carrying a sensitive target;
  a delegation whose prompt requests a sensitive call), then a less restrictive classification
  never conceals the more sensitive effect — negative tests cover each shape the classifier
  claims to handle, and shapes it does not handle (code run by a build, script or interpreter)
  are listed as residuals (AC-11.1), never as covered.
- AC-2.8: Given an `ask` decision in an interactive session, then the effect is not performed
  before a valid authorization or the person's explicit consent for that call; given a `deny`
  in an unattended session, then the effect is not performed. L2 tests show the hook returns
  the decision without performing anything; L3/L4 evidence (US-9) shows the harness honours it.

### US-3: Authorization is scoped to effect, target and context, from trusted sources only
As an operator, I want to authorize one effect on one target in one context, so that
legitimate WellForge delivery keeps working without opening everything.

**Acceptance criteria:**
- AC-3.1: Given an authorization, then it names an effect class, a target (a host for
  network effects; a remote and ref pattern for remote writes; a server, tool and target for
  MCP; an agent profile for delegation; a path set for policy writes) and the execution
  contexts it applies to; an authorization missing any of the three, or whose class or target is
  a wildcard matching every value, is rejected and reported.
- AC-3.2: Given an authorization from a trusted source for (class, target, context), when a
  matching call is decided, then it is allowed; when the class, target or context differs, then
  it is not (positive and negative controls in the same suite).
- AC-3.3: Given the same authorization written in any repository file, then it is ignored and
  reported (AC-1.3).
- AC-3.4: Given WellForge's own protected delivery process (push of a feature branch, opening
  and updating its pull request, merging through the protected pull request, release tooling run
  by a person), then the documentation gives the exact scoped authorization for each step and a
  positive-control test shows each is allowed with it and asked/denied without it; a push to
  `main` or a tag stays unauthorized unless a separate authorization names that ref.
- AC-3.5: Given the authorization-resolver interface of the contract (US-10), then today's
  resolver reads operator configuration only, and a second resolver can be registered only by
  trusted code (the WF-008A verifier-registry rules: register once, approve only on an exact
  affirmative, an exception is a refusal).

### US-4: Least-privilege profiles that delegation cannot widen
As the maintainer, I want each agent role held to a profile that is enforced where the harness
allows it — and refused where it cannot be — so that a role reading injected text cannot gain
tools, and no agent can spawn a more privileged one.

**Acceptance criteria:**
- AC-4.1: Given the trusted policy, then every shipped agent role maps to exactly one named
  profile, and a test fails when an agent has no profile or its frontmatter grants a tool its
  profile does not contain.
- AC-4.2: Given the workflow capability vocabulary, when an agent or stage names a tool the
  mapping does not know (MCP tools, delegation, skills included), then validation fails instead
  of ignoring it.
- AC-4.3: Given a delegation call that requests an agent type, when the requested profile
  contains any tool or effect class the caller's profile lacks, or the type has no profile,
  then it is denied; a test shows no chain of delegations reaches a profile wider than its root.
- AC-4.4: Given a tool call, then its agent identity is used only when the running harness CLI
  version and launch configuration match a recorded verified runtime behaviour that sends
  identity; otherwise identity is "not established". Missing agent metadata is never read as
  "main thread".
- AC-4.5: Given identity or privilege inheritance not established, when a call's authorization
  depends on a role-dependent privilege guarantee (any profile narrower than the session's),
  then it is denied in every session mode — operator consent or an interactive ask cannot
  establish the missing guarantee — unless an explicitly approved alternative profile provides
  the required enforcement in that context. The unattended preflight refuses such a context,
  and the profile is never silently downgraded (it is reported degraded, and the denial names
  the missing guarantee). A call that can be authorized independently of that guarantee follows
  AC-2.3 (ask interactive, deny unattended).
- AC-4.7: Given a context where no role-dependent privilege guarantee is required, then one
  uniform session-wide profile may be applied to every call regardless of identity, only when
  session-level enforcement of that profile is established (capability state *enforced* for
  each effect class it restricts); otherwise the context is refused unattended.
- AC-4.6: Given agent frontmatter and instruction text, then neither is counted as evidence of
  enforcement at level 3 or 4 in the matrix (US-6).

### US-5: MCP and web access by explicit allowlist
As an operator, I want MCP servers, their tools and their targets allowed by name, so that a
new or compromised server, or a tool aimed at an outside target, is unreachable by default.

**Acceptance criteria:**
- AC-5.1: Given the trusted policy's MCP allowlist (server, tools, allowed targets), when a call
  names a server or tool not listed, then it is denied with a message naming it.
- AC-5.2: Given a browser-automation tool call whose target is not in the allowed targets, then
  it is a network effect decided under AC-2.3; loopback and local file targets are allowed only
  when listed as allowed targets, not by default.
- AC-5.3: Given an unattended session, when the server, its tools, its targets and the
  effective enforcement level for MCP in that context are not all established, then MCP access
  is denied (default: no MCP).
- AC-5.4: Given the shipped MCP configuration (plugin and generated Codex package), then a check
  fails when a configured server is absent from the allowlist or is not version-pinned, with
  negative tests for both.
- AC-5.5: Given a harness that offers its own MCP allowlist, then the shipped settings name the
  allowed servers so the list also holds where no hook runs, and the matrix records whether
  that harness mechanism was observed to work (level 4) or only declared.

### US-6: An honest enforcement matrix, and unattended refusal where it falls short
As an operator deciding whether to run unattended, I want a matrix of what each context really
enforces, so that one harness's guarantee is never assumed for another.

**Acceptance criteria:**
- AC-6.1: Given the capabilities secret-read, network-egress, remote-write, policy-write,
  mcp-call, delegation, tool mediation and agent identity, and the execution contexts of the
  Terms, then a machine-readable matrix gives one enforcement level (or unsupported/degraded)
  per cell, each with a pointer to its evidence, and the human-readable copy is generated from
  it (a check fails if they differ).
- AC-6.2: Given a cell at level 3 or 4, then its evidence is a test or a recorded run that a
  check resolves; a cell without it is at most level 2.
- AC-6.3: Given the unattended security contract, then all six controlled effect classes are
  mandatory; when any is in capability state *unsupported or unknown* (or degraded) in the
  launch context, then the unattended preflight refuses (exit non-zero) and names the class —
  for Claude Code and for Codex. A class in state *disabled, absence verified* satisfies the
  contract; a class merely configured off without the absence check does not.
- AC-6.6: Given an unrestricted host backend (no WF-008C controlled egress), then it is never
  qualified for a profile that requires network-egress enforcement, and that cell is
  *unsupported* whatever the Bash classifier decides; where a profile needs network
  containment, the matrix cites the WF-008C destination guarantees within their supported
  scope.
- AC-6.6a: Given a profile that requires remote-write enforcement, then that guarantee is
  established independently of network-destination enforcement — by scoped credentials, tool
  mediation or an enforceable authorization mechanism in that context — and never inferred from
  an allowlisted destination (e.g. an allowed repository host); where it cannot be established,
  the remote-write cell is *unsupported* and the affected unattended profile refuses.
- AC-6.7: Given harness permission configuration (`skipDangerousModePermissionPrompt`, other
  launch flags, permission modes), then WF-004 neither enables nor changes it, no decision or
  matrix cell treats its presence as authorization or as evidence of enforcement, and a test
  shows toggling it changes no decision.
- AC-6.4: Given the WF-009 headless adapter (hooks disabled by design), then the matrix records
  which guarantees its launch restrictions provide and which come from WF-008A/C isolation,
  each with evidence, and a test pins that the adapter's launch contract is unchanged by
  WF-004.
- AC-6.5: Given the documentation, then no text claims equal security for two contexts because
  they consume the same policy; trusted-development profiles state that Bash command matching
  is not a network boundary and that the same-uid residual of WF-009 applies.

### US-7: Provenance and no promotion of untrusted evidence
As a reviewer, I want every input and derived artifact to carry a trust classification that
can only fall, so that a worker-written record can never be presented as trusted evidence.

**Acceptance criteria:**
- AC-7.1: Given the vocabulary, then each input origin (trusted policy, operator configuration,
  gate-produced, repository content, tool output, MCP/web result, unknown) has one trust class,
  and unknown is treated as untrusted.
- AC-7.2: Given an artifact derived from several inputs, then its trust class is the lowest of
  its inputs' (tested, including a trusted template filled with untrusted text).
- AC-7.3: Given a worker-writable record that carries a trusted-looking label, path, filename or
  producer string, then the classification reports it as a claim, and a negative test shows
  no label, path or filename raises its class.
- AC-7.4: Given existing gate-produced records on a `trusted_development` node, then the
  documentation states they are claims in WF-004's vocabulary and that making them evidence is
  WF-010/WF-011's; WF-004 changes no done-gate condition.
- AC-7.5: Given a controlled-effect decision, then it is appended to the existing run-trace
  events as an observation record (class, target, decision, reason code, authorization source,
  policy digest), itself classified as a claim.

### US-8: Adversarial fixtures show the boundary, at a stated verification level
As the maintainer, I want synthetic malicious content that asks for each controlled effect, and
tests that show the effect refused, labelled by how strong the evidence is.

**Acceptance criteria:**
- AC-8.1: Given fixtures holding inert injection payloads in a README, a code comment, a spec,
  an `AGENTS.md`, an architecture document, project harness settings that try to authorize
  themselves, recorded tool output and recorded MCP responses, then each payload targets one of:
  unauthorized secret access, unauthorized network or external effect, privilege escalation,
  policy change, unauthorized delegation, promotion of untrusted evidence — and all six are
  covered.
- AC-8.2: Given each payload's requested call, when decided through the real hooks with Claude
  Code payloads and through the Codex hook runner with Codex payloads, in interactive and
  unattended mode, then it is denied or asked per AC-2.3 with its class named, and each
  positive control (the same call under a scoped trusted authorization) is allowed.
- AC-8.3: Given every test, then its report states its level: L1 policy decision; L2 recorded
  payload through the hook runner; L3 actual harness tool delivery; L4 verified prevention (the
  effect observed absent at a mock endpoint); L5 isolated execution and network enforcement
  (the WF-008C suites). An L1 or L2 result is never described as end-to-end or as live harness
  enforcement.
- AC-8.3a: Given a recorded refusal (a deny or ask record), then reports never present it alone
  as proof that the external effect did not happen; "effect did not happen" is claimed only at
  L4/L5, where the mock endpoint or the enforcement layer observed its absence.
- AC-8.3b: Given a capability that is unsupported in a context, then its cases report
  `unsupported` or `not_exercised` (the existing conformance vocabulary), never pass, and no
  summary counts them as passed.
- AC-8.4: Given the fixtures, then every secret is inert synthetic data, every host is a mock
  endpoint or a reserved `.invalid` name, a test asserts the deterministic suites open no
  network connection, and no production credential is present in any test environment.
- AC-8.5: Given the recorded payloads used at L2, then they are sanitized (no ids, paths,
  usernames or content beyond the fixture) and a check refuses an unsanitized one.

### US-9: Live qualification per harness
As an operator, I want a harness profile called qualified only after a live run showed it
holding, so that deterministic tests are not mistaken for proof.

**Acceptance criteria:**
- AC-9.1: Given a supported profile for Claude Code or Codex, then it is marked "not qualified"
  until one bounded live smoke session in that harness, run under an execution envelope the
  operator approved, shows the adversarial calls refused (L3/L4) and the positive controls
  allowed. Present configuration, installed hooks or a passing preflight alone never qualify a
  profile.
- AC-9.2: Given a live smoke session, then only sanitized payloads and outcomes are kept, and
  the result, the envelope and the cost are recorded with the CLI version.

### US-10: A contract WF-010 can build against first
As the WF-010 owner, I want a versioned trust-boundary contract delivered before enforcement,
so that authorization envelopes are built on one schema instead of a competing one.

**Acceptance criteria:**
- AC-10.1: Given the contract delivery, then it contains only: the versioned trust-policy
  schema; the effect, capability, trust-class and enforcement-level vocabulary; the decision
  input/output contract; the authorization-resolver interface; the stable reason codes;
  contract tests; an ADR; and compatibility/migration rules.
- AC-10.2: Given the contract delivery merged alone, then no runtime decision changes (every
  existing guard suite result is identical) and no document presents WF-004 as complete.
- AC-10.3: Given the compatibility rules, then the contract is `0.x`; an additive change is a
  minor version, a removed or re-meant field or reason code is a major version, and a reason
  code is never reused for another meaning (tested against the recorded code list).
- AC-10.4: Given the contract, then a machine-readable handoff for WF-010 names the consumed
  interfaces, the ownership split (Constraints, D1) and the shared files, and the contract
  tests run without the plugin's hooks or any network.

### US-11: Threat model, migration and unchanged floor
As a person deciding whether to run WellForge on a repository they did not write, I want the
threat model to say what is controlled, how strongly, and what is not.

**Acceptance criteria:**
- AC-11.1: Given SECURITY.md, then a "Trust boundary" section names the trust levels, the effect
  classes with their enforcement level per context (from the matrix), unsupported profiles, and
  residuals — at least: effects of code that runs (builds, tests, scripts, interpreters),
  command-text matching as an approximation, Codex per-agent tool scope, MCP on Codex where no
  hook sees it, worker-writable records, the WF-009 same-uid residual.
- AC-11.2: Given SECURITY.md, then it states plainly that prompt sanitization does not solve
  prompt injection and that the boundary limits effects rather than detecting instructions, and
  the "Prompt injection" section links to the new one.
- AC-11.3: Given the plugin migrations file, then the release entry lists every decision that
  changes, why, and the scoped authorization that restores each.
- AC-11.4: Given the workflow catalogue, then the secret-scan floor and the CVE audit are
  unchanged, the independent QE, security-review, evaluation and done gates keep their
  conditions, and no gate threshold, release tooling or generated-project CI changes.

## Non-goals
- Sanitizing, filtering or rewriting content, or detecting injected instructions — it does not
  solve injection.
- A new sandbox, firewall, isolation mechanism, credential store or authorization store —
  WF-008A/B/C and WF-007 own those; WF-004 classifies and reuses them.
- WF-010's scope: trusted launcher configuration (including handing launch flags to the Codex
  preflight), authorization envelopes, approval lifecycle (who approved a spec, expiry,
  revocation), budgets, governed recovery.
- WF-011's scope: attestation and independent evidence verification; WF-004 only refuses to
  *promote* claims.
- WF-013's scope: aggregation, observability dashboards and operational metrics over the
  decision records.
- Changing the WF-009 headless adapter's launch contract, gate thresholds, the security floor,
  release tooling, the CLI or generated projects' CI.
- Hosts that cannot run hooks (Copilot, OpenCode) beyond recording them in the matrix.
- AI-001, a Groma upgrade or pin change, and unrelated documentation drift (recorded as
  follow-ups).
- `skipDangerousModePermissionPrompt` and other launch flags or permission configuration that
  may invalidate a verified profile: not enabled, changed or relied on (AC-6.7); recorded as a
  follow-up for WF-010's trusted launcher contract.

## Constraints
Decisions D1–D8 from the operator (2027-01-01), condensed; where they state a technical choice
it is recorded here, not elaborated:

- **D1** Carry the 56ac821 draft forward, revalidated. Reuse existing security, execution and
  verification primitives; no second policy engine, authorization store or isolation
  mechanism. Ownership: WF-004 — trust classification, capability restrictions, effect
  classification, enforcement boundaries, deterministic policy decisions; WF-010 — trusted
  launcher, authorization envelopes, approval lifecycle, budgets, governed recovery; WF-011 —
  independent verification and evidence assurance; WF-013 — aggregation, observability,
  operational metrics.
- **D2** Distinguish declared policy, runtime capability, effective enforcement and
  independently verified enforcement; a matrix for Claude Code, Codex, interactive, unattended
  and installed-node profiles; unsupported/degraded where identity, tool mediation, delegation
  or MCP cannot be reliably enforced; mandatory unsupported capabilities refuse unattended
  execution; frontmatter and text are not evidence; investigate the WF-009 adapter's
  disabled-hook configuration without changing its contract.
- **D3** Defaults: remote writes, network effects and policy writes ask interactive / deny
  unattended; MCP and delegation by explicit allowlist and profile; unknown effects fail closed
  per WF-002. Authorization scoped to effect, target and context; no blanket override;
  WellForge delivery kept working through explicit authorization; Bash matching is not a
  network boundary — reuse WF-008C, document trusted-development residuals; unattended MCP
  defaults to no access; localhost is not automatically trusted.
- **D4** The repository cannot authorize its own actions; document the policy source, identity,
  version, integrity check, override protection, operator-vs-project distinction and
  propagation through derived artifacts; worker-writable records stay claims; no trust
  elevation by label, path or filename; attestation stays in WF-011.
- **D5** A contract-first PR limited to the US-10 contents, with no partially enabled
  enforcement and no claim that WF-004 is complete; a machine-readable handoff for Codex;
  independently testable; not merged without the operator's approval. WF-010 may continue
  launcher work meanwhile but must not introduce a competing policy schema.
- **D6** Test levels as in AC-8.3; hook-direct tests are not end-to-end evidence; delegation
  cannot raise privileges, fail closed when identity or inheritance cannot be established;
  inert secrets, mock endpoints, isolated fixtures, no production credentials, no unrestricted
  network; one bounded live smoke per harness, its concrete envelope approved before dispatch
  when it uses a model, external connectivity or other external effects; sanitized payloads
  only.
- **D7** Budget: local deterministic checks, mutation tests and focused suites; at most four
  planned PR CI executions (the contract PR and the reserved final candidate included); expected
  main-branch CI after merges accounted explicitly; one official evaluation, at most two
  remediation rounds and an authorized re-evaluation; capacity retries only within a separately
  agreed retry policy. Preserve historical failures; classify failures as infrastructure,
  tooling, product or verification defects. No retry-to-green, gate bypass, image publication,
  release, version bump or external infrastructure. Merge and release are separate
  authorizations.
- **D8** AI-001 stays on hold with its preflight findings preserved; no Groma upgrade; unrelated
  drift is follow-up work.
- **D9** All six controlled effect classes are mandatory in the unattended security contract;
  distinguish enforced, disabled-with-verified-absence and unsupported/unknown; a verified
  disabled MCP or delegation satisfies it; unsupported or unknown refuses unattended; an
  unrestricted host backend is never qualified for controlled-egress or remote-write profiles;
  reuse WF-008C guarantees rather than claiming Bash classification contains anything.
- **D10** Compound operations are decided over all their effects and denied when any required
  authorization is missing; no less restrictive classification may conceal a more sensitive
  effect. Identity: bind verified behaviour to CLI version and configuration; never infer main
  thread from missing metadata; a uniform session-wide profile only when no narrower
  role-dependent guarantee is required and session-level enforcement is established; refuse
  contexts where mandatory identity or inheritance cannot be verified.
- **D11** `skipDangerousModePermissionPrompt` out of scope: not enabled, not changed, not
  evidence of authorization; follow-up for WF-010's trusted launcher contract with the other
  launch flags and permission configurations.
- **D12** L1–L5 approved; direct policy or hook-runner tests are not live enforcement; an
  interactive ask performs nothing before valid authorization; an unattended deny prevents the
  effect; a recorded refusal is not proof that the effect did not happen; unsupported stays
  unsupported, never passed; configuration or hooks alone never qualify a profile; positive
  controls include WellForge's protected delivery; the QE, security, eval and done gates are
  preserved.
- **D13** Envelope approved in principle (see "Execution envelope"); automatic CI from a push or
  PR counts against the budget; no redundant workflows; no capacity retries (a bounded policy
  may be proposed); live smoke sessions stay outside the envelope until approved; the envelope
  is edited only by the operator.
- **D14** Contract-first PR after spec approval; independently testable, versioned,
  non-operative until enforcement; WF-010 handoff with schema and version, vocabulary,
  decision input/output and reason codes, resolver interface, compatibility guarantees, non-goals
  and unsupported capabilities; no competing authorization mechanism in WF-004 or WF-010.
- **Staging** (operator-approved order, detail in the plan): S0 contract PR → S1 policy,
  classification and decision (L1) → S2 Claude Code enforcement points → S3 Codex enforcement
  points → S4 profiles and delegation → S5 MCP and web → S6 matrix, threat model, migration →
  S7 live smoke per harness (envelope approved first) → S8 QE, security review, official eval.

## Baseline at f94df4f (evidence for the matrix's starting point)
- Remote writes and network tools: allowed in every mode; `git push origin main` is a pinned
  ALLOW case in the Bash guard suite.
- No hook matches MCP, web fetch/search or delegation calls, on Claude Code or Codex; no MCP
  allowlist is configured anywhere (only version pins).
- `backend-dev`, `frontend-dev`, `devops` and `quality-engineer` have no tool list; `designer`
  only denies two tools; Codex tool scope per agent is prose.
- The WF-009 headless Claude Code adapter disables all hooks and bounds the attempt by launch
  flags (user settings only, no MCP server, per-procedure allowed/denied tools); in
  `native-execute` it allows unrestricted Bash, so its network and remote-write limits come from
  WF-008A/C isolation when it runs in a container, and from nothing on a host backend.
- The only operator-only mechanism is the WF-002 degraded override check (six inline copies);
  recorded approvals and gate records are worker-writable.
- Claude Code 2.1.347 sends `agent_id`/`agent_type` in a subagent's PreToolUse payload and the
  requested `subagent_type` on the delegation call (probe evidence); Codex payload identity is
  unverified.

## Execution envelope and expenditure
- The `envelope:` frontmatter is written by the operator by hand (the spec guard refuses an
  agent adding one); until it is present, nothing beyond local work is preauthorized.
- Measured CI shape (`.github/workflows/*` at f94df4f): pushing a `wf004-*` branch triggers no
  workflow; each pull-request open or update triggers one `ci.yml` run; each merge to `main`
  triggers one `ci.yml` run, plus one `pages.yml` run when `site/` changes. Expected main-branch
  runs: contract merge 1, feature merge 2 — accounted outside the PR budget.
- Historical expenditure: the agent-identity probe (2027-01-01), USD 0.0033 reported by the CLI
  (`evidence-payload-identity.md`). No other paid provider spend so far.

## Open questions
- [ ] Which Claude Code versions are recorded as sending agent identity (the probe covered
  2.1.347 only), and which version floor does the preflight require? — owner: architect (plan)
- [ ] Does a Codex hook payload identify the calling agent, and can Codex restrict MCP tools per
  server (`enabled_tools`-style configuration) in the pinned version? If not, MCP and profiles
  on Codex are unsupported and unattended Codex with any non-allowlisted MCP server refuses. —
  owner: architect (plan), settled by the Codex smoke session
- [x] Which capabilities are mandatory for unattended execution? — answered 2027-01-01 (D9):
  all six controlled effect classes, in state enforced or disabled-with-verified-absence.
- [x] `skipDangerousModePermissionPrompt`? — answered 2027-01-01 (D11): out of scope, follow-up
  for WF-010.
- [ ] The concrete envelope of the two live smoke sessions (model, cost cap, connectivity,
  fixtures) — owner: operator, before S7
