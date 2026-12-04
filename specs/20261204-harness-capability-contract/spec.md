---
id: 20261204
slug: harness-capability-contract
status: draft
rigor: production
created: 2026-12-04
---

# Harness capability contract (WF-005)

## Problem

WellForge runs on four harnesses: Claude Code natively, and Codex, OpenCode and GitHub Copilot
through generated adapters (`adapters/{codex,opencode,copilot}/generate.py`). What each harness
can and cannot do is today known only as prose, checked at `4520e9e`:

- **Capabilities are prose tables, not data.** Each adapter README has a "Support tier
  (honest)" table (`codex/README.md:95-111`, `opencode/README.md:32-46`,
  `copilot/README.md:43-62`); the generators print their gaps to stderr ("not representable in
  Codex", "OpenCode can't deny", "Copilot can't deny"). The only machine-read declaration is the
  `wellforge-adapter-coverage` block the smoke test reads, and it lists nothing. Nothing checks
  that a README's claim matches what its generator does, and several cells are silent (resume,
  cancel, isolation for OpenCode and Copilot).
- **Two different things are both called "adapter".** The three generators are *prompt
  adapters*: they translate agents, commands, skills, hooks and MCP config into another tool's
  files and never run a session. An *executable runtime adapter* — code that starts a session,
  streams its events, cancels it, resumes it and reads its usage — does not exist in the
  repository. The pilots drove Claude Code through a headless script kept outside the repo
  (`docs/adr/20261203-headless-session-cost-accounting.md`), and nothing defines what such a
  driver must provide.
- **No contract, no conformance.** There is no versioned definition of start, events, cancel,
  resume, tool permissions, isolation and usage; no fake implementation to test against; no
  suite that tells a new adapter whether it conforms.
- **Agent definitions are duplicated in places.** The canonical source is
  `wellforge-plugin/agents/*.md` (11 agents). The Copilot generator hard-codes its list of chat
  modes (`copilot/generate.py:262-266`), the Codex generator hard-codes skill names in its guide
  text (`codex/generate.py:472-475`), and the smoke checklists say "10" agents
  (`opencode/SMOKE-TEST.md:55`, `codex/SMOKE-TEST.md:85`). The Codex package is generated and
  byte-checked; the others are not compared with the canonical set.

## User stories

### US-1: A versioned capability contract
As a maintainer adding or changing an adapter, I want one versioned definition of the
capabilities a harness may provide, so that "supported" means the same thing everywhere.

**Acceptance criteria:**
- AC-1.1: A contract document and a machine-readable schema, carrying a contract version
  (semver), define these capabilities with a precise meaning each: `start` (open a session
  for an agent or command, with a prompt, a working directory and a permission profile),
  `events` (an ordered stream of typed events: session started, message, tool call, tool
  result, permission decision, usage, error, session ended), `cancel` (stop a running session;
  it reaches a terminal `cancelled` state), `resume` (continue a previous session by its id
  with its history), `tool_permissions` (restrict the tools of a single agent), `isolation`
  (run an agent in its own worktree or sandbox), and `usage` (report tokens and cost; the
  cumulative-versus-increment rule of the cost ADR applies). The existing guard and dispatch
  surfaces are covered too: `hooks.block`, `hooks.ask`, `subagents.parallel`, `mcp`.
- AC-1.2: Each capability takes exactly one of `supported`, `partial`, `unsupported`,
  `unverified`; `partial` and `unsupported` require a one-line limitation and the fallback
  WellForge applies (for example "sequential dispatch", "deny in both modes", "estimate only");
  `unverified` requires what would verify it.
- AC-1.3: A contract change that removes or redefines a capability bumps the major version;
  adding one bumps the minor; the schema rejects a declaration with a version it does not know.

### US-2: Prompt adapters and runtime adapters are distinct
As a reader, I want the two kinds of adapter named and separated, so that nobody mistakes a
file generator for something that runs a session.

**Acceptance criteria:**
- AC-2.1: Every adapter declares `kind: prompt` (generates files a host reads; capabilities
  describe the host as reached through those files) or `kind: runtime` (executable code that
  drives a host session). One declaration exists per harness and kind: Claude Code (native
  plugin), Codex, OpenCode, Copilot as prompt adapters; the fake adapter (US-3) as the first
  runtime adapter.
- AC-2.2: A runtime adapter implements one programmatic interface (start, events, cancel,
  resume, usage, plus its declaration). A capability it does not support raises an explicit
  `Unsupported(<capability>)` error naming the capability; it never silently does nothing,
  and it never fakes an event it cannot observe.
- AC-2.3: A prompt adapter's declaration is checked against its generator's behaviour: every
  capability declared `unsupported` or `partial` has a matching notice in the generated output
  or the generator's report (the existing stderr messages and README rows become derived from,
  or checked against, the declaration), and the generator emits no file that claims more.

### US-3: A fake runtime adapter
As a maintainer, I want a deterministic in-memory runtime adapter, so that the conformance
suite and anything built on the contract can be tested without a real harness, a network or
money.

**Acceptance criteria:**
- AC-3.1: The fake adapter implements the full interface from scripted scenarios (a sequence
  of events with usage values), runs offline, and is deterministic (same scenario, same event
  sequence and ids).
- AC-3.2: It can be configured to declare any capability `unsupported`, and then raises
  `Unsupported` for it, so the suite's negative paths are exercised.
- AC-3.3: It ships with the tests and is never offered as a harness to users.

### US-4: A conformance suite
As the author of an adapter, I want one suite that checks my adapter against its declaration,
so that conformance is a test result, not a claim.

**Acceptance criteria:**
- AC-4.1: For a runtime adapter, every capability declared `supported` is exercised: `start`
  returns a session id and the event stream begins with session-started; events are ordered and
  end with exactly one terminal event; `cancel` on a running session ends it as `cancelled`;
  `resume` continues the same session id and keeps its history; `usage` is cumulative and never
  decreases within a session; `tool_permissions` makes a call to a tool outside the profile end
  in a denied permission event.
- AC-4.2: Every capability declared `unsupported` raises `Unsupported` naming it, and a
  capability declared `supported` that raises `Unsupported` fails the suite (both directions).
- AC-4.3: For a prompt adapter, the suite checks the declaration against the generator: the
  generated output reflects each `unsupported`/`partial` capability (AC-2.3), and the existing
  smoke checks still pass.
- AC-4.4: The suite passes on the fake adapter in its full and reduced configurations, runs in
  `check-all.sh` and CI, and makes no network call and no paid call.

### US-5: A capability matrix
As someone choosing a harness, I want one matrix of what each harness supports, so that I do
not have to read four READMEs.

**Acceptance criteria:**
- AC-5.1: A generated matrix (harness × capability, with the value and the limitation or
  fallback) is rendered from the declarations into the docs, with the contract version; a test
  fails if the committed matrix differs from what the declarations produce.
- AC-5.2: The adapter READMEs' support tables are replaced by, or checked against, the same
  data, so a README cannot claim a capability its declaration does not.
- AC-5.3: Every value is backed by a reference (file and line, or the doc it came from); values
  that rest only on a host's documentation, not on a live session, are `unverified`, not
  `supported` (the Codex live pass, `PLAN.md:1710`, is still open).

### US-6: No duplicate agent definitions
As a maintainer, I want the agents defined once, so that a new agent cannot be missing from an
adapter.

**Acceptance criteria:**
- AC-6.1: Every adapter derives its agent set from `wellforge-plugin/agents/*.md`; the
  hard-coded agent and skill lists in the Copilot and Codex generators are replaced by values
  derived from the canonical files.
- AC-6.2: A test generates each prompt adapter and asserts that its agent set equals the
  canonical set (names and count) and that each generated agent comes from its canonical file;
  the doc counts ("10") are corrected or derived.
- AC-6.3: The Codex package is regenerated with the generator, never edited by hand, and its
  byte-drift test stays green. Groma's descriptive copies are Groma-owned and are not edited
  directly; any mismatch is recorded as a finding for the Groma owner.

## Non-goals
- A real runtime adapter for Claude Code, Codex, OpenCode or Copilot that drives live sessions
  (see the open question); and any paid or live session.
- Changing what the generators emit beyond deriving agent lists from the canonical source and
  stating unsupported capabilities explicitly.
- New harness support, CLI changes (`wellforge install --tool` stays future work), gate
  threshold changes.
- The trust-boundary work of WF-004 (on hold); `tool_permissions` here is a capability
  declaration, not a new enforcement policy.

## Open questions
- [ ] Location and language: proposed `adapters/contract/` (schema, contract doc, declarations)
  and `adapters/runtime/` (interface, fake adapter), Python stdlib like the rest of
  `scripts/` and `adapters/`. Owner: architect.
- [ ] A first real runtime adapter for Claude Code (driving `claude -p --output-format
  stream-json`) in this feature, tested only by replaying recorded transcripts (no live or paid
  call) — in or out? Proposed: out; the contract and the fake adapter come first. Owner:
  maintainer.
- [ ] Matrix location: a new `docs/HARNESS-CAPABILITIES.md` linked from INSTALLATION and the
  adapter READMEs, with the README tables replaced by a link plus the adapter's generated row.
  Owner: maintainer.
