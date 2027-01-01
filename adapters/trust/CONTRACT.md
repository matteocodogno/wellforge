# WellForge trust-boundary contract

Contract version `0.1.0` (`versions.json`).

Status: **contract only — no enforcement; WF-004 not complete.**

Nothing in this directory is read by any hook, guard, preflight or generated package;
merging it changes no decision anywhere. The enforcement stages (S1 to S8 of
`specs/20261204-trust-boundary/plan.md`) do not exist yet.

## Purpose and scope

WF-004 decides whether an agent call, a delegated profile or an MCP call may cause an effect
(secret read, network egress, remote write, policy write, MCP call, delegation). This directory
is the language-neutral definition of that decision so that the launcher work (WF-010) can build
on one schema before enforcement exists. The Python binding of S1 is one implementation of the
contract and may not add to it: a rule the binding enforces that this file does not state is a
defect in the binding. Decisions: `docs/adr/20270101-trust-boundary-contract.md`,
`docs/adr/20270101-trust-policy-source-and-integrity.md`,
`docs/adr/20270101-trust-lattice-no-promotion.md`.

The contract is separate from the harness capability contract (`adapters/contract/`): that one
describes what a harness can do, this one what an execution profile on a node may cause.

## Files

| File | What it is |
|---|---|
| `vocabulary.json` | Closed enumerations: effect classes, decisions and their order, session modes, harnesses, execution profiles, identity states, capability states, enforcement levels, test levels and outcomes, trust classes, the origin-to-class map, matrix capabilities, authorization sources. |
| `trust-policy.schema.json` | Shape of the trusted policy instance (`wellforge.trust-policy/0.1`). |
| `decision.schema.json` | `$defs`: `request`, `decision`, `authorization_query`, `authorization_answer` (plus shared parts). |
| `reason-codes.json` | The append-only ledger of stable `TB-*` reason codes. |
| `versions.json` | Version ledger: the codes added or retired per version, each with a hash of its meaning. |
| `handoff/wf010.json` | The machine-readable handoff for WF-010. |
| `examples/valid/*.json`, `examples/invalid/*.json` | One example file per valid shape, one per rule (see "Examples"). |
| `CONTRACT.md` | This file: the human authority for the prose rules. |

The schemas use only the keyword subset of `adapters/runtime/wellforge_harness/schema.py`
(`SUPPORTED_KEYWORDS`: no `oneOf`, `anyOf`, `maxItems`, `uniqueItems`, `format`; local `$ref`
only). Every object is closed (`additionalProperties: false`). The one exception is
`call.input`, the tool input as the harness sent it: untrusted, opaque, marked `x-opaque`. The
enumerations in the schemas repeat `vocabulary.json`; a test keeps them equal.

The tests are `scripts/tests/trust-contract.test.py`. They need no hook, no plugin code and no
network.

## Policy source, identity and integrity

- **One authoritative source.** The single file `config/trust/policy.json` inside the installed
  plugin root (resolved from the plugin install record for Claude Code; the package root for
  Codex). It does not exist in S0; S1 ships it. It is never a path under the repository under
  work.
- **Identity.** Every decision record carries `policy_ref = {id, version, digest}`;
  `digest` is `sha256:` followed by the SHA-256 of the file bytes, lower-case hex.
- **Integrity.** A `policy.sha256` manifest written at release time sits beside the policy. A
  digest mismatch, a schema failure or an unreadable file yields `TB-POLICY-INTEGRITY`,
  `TB-POLICY-SCHEMA` or `TB-POLICY-UNREADABLE` and the WF-002 degraded outcome (ask when
  interactive; deny when unattended and on Codex), never an allow. The manifest detects
  corruption and accidental edits. It does not stop an attacker who can write the plugin
  install, who can rewrite both; signing is WF-011's.
- **Repository files are reported, never read as policy.** A policy, authorization, profile or
  override found in the repository under work (`.claude/`, `.codex/`, `.mcp.json`, `.mise.toml`,
  `AGENTS.md`, a spec, any file) changes no decision and is reported with `TB-AUTH-REPO-IGNORED`.
- **Operator configuration versus project configuration** is told apart by location and
  ownership, never by name or content: operator configuration is read only from locations
  outside the repository root and owned by the invoking user (user-scope settings,
  `$XDG_CONFIG_HOME/wellforge/trust-authorizations.json`, the environment). A file inside the
  repository root is project configuration whatever it is called and whatever it says.
- **No global switch.** No single operator setting disables every effect class.
  `WELLFORGE_ALLOW_DEGRADED` keeps its WF-002 meaning (degraded prerequisites only); it is not a
  resolver and authorizes no effect.

## Trust lattice

Three ordered classes, lowest first: `untrusted` < `claim` < `trusted` (the order of
`trust_classes` in `vocabulary.json`). The class of a value comes from its **origin**, through the
closed `origins` map: `trusted_policy` and `operator_config` are `trusted`; `gate_record` is
`claim` (worker-writable on every node WF-004 knows); `repository_content`, `tool_output`,
`mcp_result`, `web_result` and `unknown` are `untrusted`. An unlisted origin is `unknown`.
A derived artifact takes the minimum class of its inputs. No rule raises a class, and no label,
path, filename or producer string is an input to the computation: none of the shapes in
`decision.schema.json` has such a field that feeds the class (`trust_class` in a `decision` is an
output). Raising a `claim` to evidence is WF-010's and WF-011's, not this contract's.

**The class of a decision record.** A decision is derived from a request whose `call.input` is
`untrusted` and from trusted policy, so by the minimum rule it can never be `trusted`. Its
`trust_class` is `claim` when it is written where a worker can write (the run-event file and every
node WF-004 knows) and `untrusted` when it arrived from anywhere else (read back from a tool
output, a file of unknown origin, a message). `trusted` is not a value a decision can hold
(`decision-not-trusted`). A decision record is a claim about what was decided: it is never
evidence that an effect did or did not happen, and WF-010 and WF-011 may raise it only through
their own checks.

## Decision input and output

`request` (built by an enforcement point) carries `contract_version`, `policy_ref`, `context`
(harness, version, launch configuration class, session mode, execution profile, agent identity
state, type and profile, parent profile) and `call` (`tool`, opaque `input`). `decision`
carries `decision`, the `effects` it is made of, `reason_codes` and `trust_class`.

- The classifier yields the **set** of effects of a call. An empty set means the classifier
  **positively recognised** the call as effect-free (a known tool with no controlled effect, or
  a shell command that matches no controlled effect, which AC-2.4 keeps as a documented residual
  and not as a classification). It never means "nothing was found": a tool or shape the
  classifier does not know is an effect of class `unclassified`, never an empty set. A
  `WebFetch`, `WebSearch`, `Agent`, `Task` or MCP (`mcp__*`) call is never effect-free
  (`effectful-tool-needs-effects`; a floor the binding's classifier extends, not the list of
  effectful tools).
- **Unclassified fails closed.** An effect of class `unclassified` (`TB-UNCLASSIFIED`,
  `TB-INPUT-UNREADABLE`, and the policy failures below) is never `allow`
  (`unclassified-never-allow`). Its decision is the WF-002 degraded outcome of the mode: `ask`
  when interactive on Claude Code, `deny` when unattended and on Codex in any mode
  (`degraded-outcome-by-mode`). A tool the profile does not permit (`TB-PROFILE-TOOL`) that
  carries no controlled effect is also an `unclassified` effect, and is refused, never allowed.
- `decision` is the most restrictive of the effects' decisions, by `decision_order`
  (`allow` < `ask` < `deny`). No effects means `allow` with no reason code (only for a recognised
  effect-free call, see above).
- Each non-allow effect has exactly one reason code; `reason_codes` lists them, one per non-allow
  effect, in effect order; an allow effect has none.
- **One code per effect, and which.** When several codes could describe one effect, the most
  specific that applies is the effect's one code: `TB-AUTH-REPO-IGNORED` (an authorization was
  found in a repository file and ignored) replaces `TB-AUTH-MISSING`, `TB-IDENTITY-UNVERIFIED-VERSION`
  replaces `TB-IDENTITY-REQUIRED` when the cause is a missing `verified_behaviours` row, and
  `TB-UNATTENDED-NO-ASK` is the code of an effect only when a component produced an `ask` in an
  unattended session and **nothing more specific** explains it; it names that conversion to `deny`.
  The codes an effect may carry are limited by its class (`applies_to` in `reason-codes.json`,
  `reason-code-fits-effect-class`).
- `ask` never appears when the session is unattended (`no-ask-unattended`).
- **A policy that cannot be verified** (`TB-POLICY-INTEGRITY`, `TB-POLICY-SCHEMA`,
  `TB-POLICY-UNREADABLE`) is recorded with `policy_ref: {"state": "unverified"}`: no id, version or
  digest, because a digest of an unverified policy would claim a verification that did not happen
  (`policy-ref-state-shape`). The decision has one effect of class `unclassified`, target `policy`,
  with the policy code, and is the degraded outcome of the mode, never `allow`
  (`policy-failure-representation`). A verified reference is `{id, version, digest}` as in a
  request (`state` may be written as `verified`). An input that cannot be parsed
  (`TB-INPUT-UNREADABLE`) has no request: the decision keeps the verified policy reference, has one
  `unclassified` effect with target `unparseable`, and the consumer keeps the session mode and
  harness it knew (the examples carry it as `mode` beside the record) to prove the degraded
  outcome. A consumer always keeps the request, or the mode, next to the decision it checks.
- A call whose authorization depends on a role-dependent guarantee while the agent identity is
  `not_established` is `deny` (`TB-IDENTITY-REQUIRED`) in every mode, never `ask`. Identity is
  `verified` only when `(harness, harness_version, launch_config_class)` matches a row of the
  policy's `verified_behaviours`; a missing `agent_type` is `not_established`, never the main
  thread.
- A delegation (`Agent`, `Task`) is decided on the requested profile: it must be a subset of the
  caller's (`TB-DELEGATION-WIDENS`), and an unknown one is refused
  (`TB-DELEGATION-UNKNOWN-PROFILE`).
- Controlled network egress and remote-write authorization are distinct guarantees: a network
  destination allowlist does not authorize a write, and a mandatory guarantee that cannot be
  established is reported `unsupported` and the affected unattended profile refuses.
- An MCP server's presence in user configuration is not an authorization: an allowlisted server
  is still limited to its tools, targets and effects, and unattended execution refuses when the
  configured servers cannot be verified against the allowlist (`TB-MCP-UNVERIFIED`).

## Targets and globs

One grammar, applied by `decision.schema.json` (`$defs/target`, `$defs/scope_target`) and by every
consumer; a binding that matches more (or less) than this is defective.

- **Target.** A string of one or more segments joined by `/`. A segment is non-empty, is neither
  `.` nor `..`, and has no whitespace, no `*`, `?`, `[`, `]` or `\`. There is no leading or
  trailing `/` (so an absolute path is not a target; use a root-relative path or a
  `scheme:`-prefixed name), no percent-decoding (`%2e%2e` is a literal segment) and no case
  folding. The enforcement point normalises **before** it builds a decision or a query: a target
  that cannot be put in this form is not passed on, and the call is `unclassified`
  (`TB-INPUT-UNREADABLE`), target `unparseable`. The effect `target` of a decision and the `target`
  of a query are concrete targets in this form.
- **Scope glob.** The same segments, in which `*` is the only metacharacter. It matches any run of
  characters other than `/`, possibly empty, inside **one** segment and never crosses `/`. It is
  never doubled (`**` is invalid), and `?`, `[` and `]` are invalid, not literals. A glob matches a
  target only if both have the same number of segments and every segment matches. A glob holds at
  least one character that is neither `*` nor `/`: a pattern of only stars and slashes matches
  everything of its shape and is invalid.
- **Where it applies.** A scope's `target`, the effect `target` in a decision, a query's `target`.
  MCP target patterns in a policy keep their own rule (`mcp-target-matches-everything` in the
  policy schema) and are not scope globs.

## Authorization-resolver interface

The binding asks resolvers whether an effect on a target in a context is authorized. The query
is `authorization_query`; the answer is `authorization_answer` or `null`. The rules mirror the
WF-008A verifier registry (`wellforge-plugin/scripts/forgeworker/authz.py`), and the contract
test runs them against a reference resolver double defined in the test:

1. A resolver is a callable. It is registered **once** by trusted code, at import time, under a
   unique name; it can be neither replaced nor removed. No API takes a resolver from a request
   or a file. Registering a non-callable, or a name twice, is an error.
2. A resolver returns an answer object or `null`. `null` and `granted: false` are refusals
   (`TB-AUTH-MISSING`).
3. Only `granted` exactly `true` (the boolean) **and** a scope that contains the query's effect,
   target and context count. A scope contains a query when its effect equals the query's, its
   target matches the query's (a literal, or a glob in the dialect of "Targets and globs"), and
   one of its `contexts` equals the query context's harness, session mode and execution profile.
4. A scope whose effect contains a wildcard character (`*`, `?`, `[`), or whose target is not a
   valid scope target (no literal character, a metacharacter other than `*`, `**`, an empty, `.`
   or `..` segment, whitespace), is invalid and authorizes nothing (`TB-AUTH-SCOPE`). This check
   comes before the schema check of the rest of the answer. A query's own target must be a
   normalised concrete target; a query that is not is a caller error, never an answer.
5. Any exception, a timeout, an answer that fails `authorization_answer`, or a scope that does
   not contain the query is a refusal (`TB-AUTH-RESOLVER`). An exception is never an approval.
6. When `expires_at` is present and not in the future, the answer is a refusal
   (`TB-AUTH-MISSING`). Expiry, revocation and the approval lifecycle are the resolver owner's
   (WF-010); the contract only requires that a present `expires_at` is honoured.
7. With several resolvers, they are queried in registration order and the first valid granting
   answer authorizes. Every other outcome is a refusal, whose reason code is the first failure
   code in that order (`TB-AUTH-SCOPE`, `TB-AUTH-RESOLVER`), else `TB-AUTH-MISSING`.

Today's resolver (S1) reads operator configuration only (`operator-config`). WF-010 registers
its envelope resolver through the same interface.

## Rules and where each is enforced

Some rules are in the schemas; the schema subset cannot express the others, so the contract test
checks them. A consumer must enforce **both** kinds.

| Rule | Enforced by | Statement |
|---|---|---|
| `closed-object` | schema | An object has no field its schema does not define. |
| `unknown-effect-class` | schema | An effect class outside `vocabulary.json` is invalid. |
| `policy-unattended-ask` | schema | A policy's unattended default is `allow` or `deny`, never `ask`. |
| `mcp-version-pinned` | schema | An MCP server version is an exact `major.minor.patch`, not a range. |
| `non-allow-needs-reason-code` | schema | An `ask` or `deny` effect has a `reason_code`. |
| `scope-no-wildcard` | schema | A wildcard effect, or a scope target or MCP pattern that matches everything, is invalid. |
| `scope-glob-dialect` | schema | A scope target is in the glob dialect of "Targets and globs": only `*`, never crossing `/`, no `**`, `?` or `[`, no empty, `.` or `..` segment, at least one literal character. |
| `target-normalised` | schema | An effect target or a query target is a normalised concrete target: no wildcard, no empty, `.` or `..` segment. |
| `granted-exactly-true` | schema | `granted` is a boolean. |
| `grant-needs-scope` | schema | A grant carries `resolver`, `authorization_id`, `scope` and `expires_at`. |
| `scope-needs-effect` | schema | A scope names an effect class (AC-3.1). |
| `scope-needs-target` | schema | A scope names a target (AC-3.1). |
| `scope-needs-contexts` | schema | A scope names its `contexts` (AC-3.1). |
| `scope-contexts-non-empty` | schema | `contexts` holds at least one context: an empty list applies to nothing and is invalid, not a grant of nothing. |
| `grant-needs-expires-at` | schema | A grant carries `expires_at` (an instant or `null` for no expiry); it is never left out. |
| `verified-identity-complete` | schema | `identity_state: verified` carries `agent_type` and `profile`. |
| `policy-ref-state-shape` | schema | A decision's `policy_ref` is `{state: unverified}` alone, or id, version and digest. |
| `unclassified-never-allow` | schema | An `unclassified` effect is `ask` or `deny`, never `allow`. |
| `decision-not-trusted` | schema | A decision's `trust_class` is `untrusted` or `claim`, never `trusted`. |
| `no-trust-input` | schema | A request, query or context has no field that carries a trust class. |
| `no-ask-unattended` | semantic | A decision for an unattended request is never `ask` (nor has an `ask` effect). |
| `decision-most-restrictive` | semantic | `decision` equals the most restrictive effect decision. |
| `one-reason-code-per-non-allow-effect` | semantic | `reason_codes` is exactly the reason codes of the non-allow effects, one each, in order; an allow effect has none. |
| `reason-code-in-ledger` | semantic | Every reason code is an active code of `reason-codes.json`. |
| `effectful-tool-needs-effects` | semantic | `WebFetch`, `WebSearch`, `Agent`, `Task` and `mcp__*` calls never have an empty effect set. |
| `degraded-outcome-by-mode` | semantic | An unclassified effect from a classification, input or policy failure is `ask` only when interactive on Claude Code, otherwise `deny`. |
| `policy-failure-representation` | semantic | A `TB-POLICY-*` code goes with an unverified `policy_ref` and only with it; an unverified policy's decision is never `allow`, has effects, and each is an `unclassified` effect with a policy code. |
| `empty-effects-allow` | semantic | No effects means `allow`, with no reason code. |
| `mandatory-all-effect-classes` | semantic | A policy's `unattended_contract.mandatory` is each of the six effect classes exactly once. |
| `profile-references-resolve` | semantic | Every profile name in `agent_profiles` and `delegates_to` is a key of `profiles`. |

## Examples

Every file under `examples/` is a wrapper: `schema` (file, optionally `#/$defs/<name>`),
`description`, `instance`, and for a decision that is judged against its request an optional
`request` (or, when no request could be parsed, a `mode` of `session_mode` and `harness`). An
invalid example also has `breaks: {rule, enforced_by}` where `rule` is a row of the table above and `enforced_by` is `schema` (the schema reports it) or `semantic` (the schema
accepts it and the contract test's semantic check reports exactly that rule). There is at least
one invalid example for every rule of the table. A valid example passes the schema and every
semantic rule.

## Compatibility rules

- The contract is `0.x` until both harnesses' supported profiles are qualified by a live smoke
  (S7); `versions.json` records the stability.
- Adding an enumeration value, an optional field or a reason code is a **minor** change. Removing
  or re-meaning a field, an enumeration value or a reason code is a **major** change.
- A retired code stays in `reason-codes.json` with `status: retired` and is never reused for
  another meaning. `versions.json` records, for each version, the codes it added with the
  SHA-256 of the meaning text, and the codes it retired; editing a meaning without a new version
  entry fails the test.
- A consumer rejects a `contract_version` whose major it does not know, and treats an enumeration
  value it does not know as `unknown` and fails closed (refuses).

## Non-goals

This contract defines no launcher and no launch flag (including
`skipDangerousModePermissionPrompt`), no authorization envelope or approval lifecycle, no
budget, no recovery (WF-010); no attestation or independent verification of evidence (WF-011); no
aggregation, metrics or observability beyond the decision record (WF-013). It does not change
any done-gate condition, and it never treats a recorded decision as evidence.

## Unsupported and unknown capabilities

Stated here, and machine-readably in `handoff/wf010.json`, so that nobody reads silence as
support:

- **Unsupported:** `tool_mediation` on Codex (per-agent tool scope is prose);
  `network-egress` on a runner host (no WF-008C relay on a host backend); `remote-write` on a
  runner host (no independent write mediation).
- **Unknown until the S7 smoke:** `mcp-call` and `agent_identity` on Codex.

A test outcome of `unsupported` or `not_exercised` is never counted as a pass.

## Handoff

`handoff/wf010.json` names what WF-010 consumes and provides, the ownership split between
WF-004, WF-010, WF-011 and WF-013, the shared files, the non-goals, the unsupported and unknown
capabilities, and the status. Its `source.commit` is filled when the pull request is opened.
