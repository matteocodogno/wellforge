---
id: 20261204
slug: trust-boundary
status: draft
rigor: production
created: 2026-12-04
---

# Trust boundary for agents and MCP (WF-004)

## Problem

The agents read content they did not write: specs, `AGENTS.md`, code comments, existing
files, pasted issue text, MCP results and web pages. SECURITY.md ("Prompt injection from the
content the agents read") already says that any of it can carry instructions, and that the
plugin has no sanitisation, no provenance and no boundary between data and instructions. That
statement is honest, but nothing behind it limits what an injected instruction can *do*.
Concretely, in the checkout at `4520e9e`:

- **Network egress is not a policy subject.** The Bash guard blocks a request only when it
  names a protected file (`curl -d @secrets.yml`) or pipes a download into a shell. A bare
  `curl https://…`, `wget`, `nc`, `ssh`, `scp`/`rsync` to a host, `gh api` with a mutating
  method, or `git push` to an arbitrary URL is allowed for every agent, in every mode.
- **MCP calls are not a policy subject.** `hooks.json` has no `mcp__*` matcher, and no
  settings file names an MCP allowlist (`enabledMcpjsonServers` and similar keys appear
  nowhere). Every tool of every server in `.mcp.json` is reachable, including Playwright
  navigation to any host.
- **Tool grants are wider than the roles.** `backend-dev`, `frontend-dev`, `devops`,
  `quality-engineer` and `designer` have no `tools:` list, so they inherit everything the
  harness offers (web fetch and MCP included). The review roles that must not change the
  tree, `owasp-reviewer` and `evaluator`, hold Bash, and through it, the network.
- **Authorization has one precedent and no general rule.** WF-002 made
  `WELLFORGE_ALLOW_DEGRADED` count only when it comes from the operator's environment and
  never from the project's own `.claude` settings. That is the right shape — a repository
  cannot authorize itself — but it covers one switch, not side effects in general.
- **Provenance is not recorded.** A spec's frontmatter has an `approved` date but nothing
  says who approved it; a run trace does not say which effects were authorized and by whom.
- **No adversarial fixture exists.** The guard suites test command strings; none starts from
  an injected instruction in repository content and checks that the effect it asks for is
  denied.

The task is a **policy boundary**: whatever an agent decides after reading untrusted content,
the effects that matter (secret access, network egress, remote writes, changes to the policy
itself, MCP calls) are denied unless trusted policy authorizes them. It is **not**
sanitisation, and it does not make prompt injection solved; the threat model must keep saying
so.

## User stories

### US-1: An honest, updated threat model
As a person deciding whether to run WellForge on a repository they did not write, I want a
threat model that says what is trusted, what is not, which effects are controlled and which
are not, so that I know the residual risk.

**Acceptance criteria:**
- AC-1.1: SECURITY.md has a "Trust boundary" section that names the trust levels — trusted
  policy (the plugin's shipped policy and hooks, the operator's environment and user-scope
  settings, human approvals) versus untrusted content (repository files including the
  project's own `.claude/` settings and `AGENTS.md`, tool output, MCP results, web pages,
  pasted text) — and the controlled effect classes (US-2) with, for each, how it is enforced
  and how it can be bypassed.
- AC-1.2: The section states in plain words that filtering or "sanitising" prompts does not
  solve prompt injection, that the boundary limits effects rather than detecting injected
  instructions, and lists the effects that remain uncontrolled (at least: anything a build or
  test command does once it runs, package-manager network access, the content of files an
  agent writes inside the project, effects in adapters whose host cannot run the hooks).
- AC-1.3: The existing "Prompt injection" section no longer says that no provenance exists,
  and links to the new section; nothing in SECURITY.md, FEATURES.md or README claims more
  than the tests in US-6 show.

### US-2: Unauthorized effects are denied by policy
As an operator, I want the effects an injected instruction would need — reading secrets,
sending data out, writing to a remote, rewriting the policy — to be denied unless I
authorized them, so that injected text cannot cause them by itself.

**Acceptance criteria:**
- AC-2.1: One trusted policy file shipped in the plugin defines the effect classes and their
  default: `secret-read` (deny, as today), `network-egress` (explicit network tools: curl,
  wget, nc/ncat, ssh, scp/sftp, rsync to a remote host, `gh api` with a non-GET method, and
  similar), `remote-write` (`git push`, `gh` commands that create, edit, merge, close or
  delete on the remote, release and tag pushes), `policy-write` (writes to `.claude/`
  settings and hooks, `.mcp.json`, the plugin's own hooks and policy, CI workflow files), and
  `mcp-call` (US-4). Each class has a default decision of allow, ask, or deny, per mode
  (interactive vs unattended, as WF-002 defines unattended).
- AC-2.2: When an effect is not authorized, the guard exits 2 with a message naming the
  class, the matched evidence and how to authorize it. In interactive mode a class whose
  default is `ask` asks the person (the WF-002 ask mechanism); unattended, `ask` becomes
  deny.
- AC-2.3: Authorization comes only from trusted sources: the operator's environment, the
  user-scope settings, or the plugin's policy file. An authorization written in the
  project's own files (`.claude/settings*.json`, `.mise.toml`, `AGENTS.md`, any spec, any
  file in the repository) is ignored and reported, exactly as `WELLFORGE_ALLOW_DEGRADED` is
  today.
- AC-2.4: Authorization is narrow: a class, plus a target where the class has one (a host
  for `network-egress`, a remote and branch pattern for `remote-write`, a server and tool for
  `mcp-call`). There is no global "allow everything" switch other than the operator not
  installing the hooks.
- AC-2.5: The existing guard decisions do not get looser: every case in the current guard
  suites keeps its result, except where an approved migration (US-7) lists the change.

### US-3: Least-privilege tool profiles per agent
As the maintainer, I want each agent to hold only the tools its role needs, so that a review
agent that reads injected text cannot write or reach the network.

**Acceptance criteria:**
- AC-3.1: Every agent in `wellforge-plugin/agents/` declares its tools explicitly (a
  `tools:` list, or `disallowedTools:` where the harness requires it, with the reason in a
  comment). No agent relies on inheriting the full set.
- AC-3.2: The profiles are: read-only (`scout`, `product-owner` writes only its spec,
  `owasp-reviewer`, `evaluator` writes only its report) — no network tools, no MCP except
  where the role needs it; builders (`backend-dev`, `frontend-dev`, `devops`) — no web fetch
  or search and no `mcp-call` unless US-4 authorizes it; `quality-engineer` and `designer` —
  the Playwright tools only against local targets (US-4). A role that keeps Bash still meets
  US-2 through the guards.
- AC-3.3: A test fails if an agent file has no explicit profile, or grants a tool outside its
  profile's set.
- AC-3.4: The adapters are regenerated from the changed agents (Codex, OpenCode, Copilot).
  Where a host cannot restrict tools per agent (Codex, per `tool_scope()`), the generated
  text says so and the shared guards still enforce US-2; the generated Codex package is never
  edited by hand.

### US-4: MCP allowlist
As an operator, I want MCP servers and their tools to be allowed by name, so that a new or
compromised server, or a tool used against an outside target, is not reachable by default.

**Acceptance criteria:**
- AC-4.1: The trusted policy lists the allowed servers (today `playwright`, `context-hub`)
  and, per server, the allowed tools; a call to a server or tool not listed is denied with a
  message naming it.
- AC-4.2: A PreToolUse hook matches `mcp__.*` and applies the policy. Playwright navigation
  is allowed to local targets (`localhost`, `127.0.0.1`, `[::1]`, `file:` inside the project)
  and is a `network-egress` effect for any other host.
- AC-4.3: The settings snippet and the generated projects' `.claude/settings.json` name the
  allowed servers (an MCP allowlist the harness itself enforces), so the list holds even where
  the hook cannot run.
- AC-4.4: `check-docs.py`'s npx pinning rule gets a test (today it has none), and a server in
  `.mcp.json` that is not in the policy allowlist fails the check.

### US-5: Provenance metadata
As a reviewer, I want to know who approved an artifact and which effects a run was
authorized to perform, so that an approval or an authorization written by an agent is
visible as such.

**Acceptance criteria:**
- AC-5.1: Spec and plan frontmatter accept `approved_by` (`human` with a name or handle, or
  the literal `delegated` with the delegating instruction's date); the schema rejects any
  other value. `/wellforge:spec`, `/wellforge:plan` and the orchestrator write it when they
  record an approval.
- AC-5.2: Each guard decision on a controlled effect (allowed by authorization, asked,
  denied) is appended to the run's trace (`.forge/runs`, the existing observability file)
  with the class, the evidence, the decision, and the source of the authorization (operator
  env, user settings, plugin policy, or none).
- AC-5.3: Content an agent receives from an MCP server or the web is labelled as untrusted in
  the instructions the agents load (the spec-driven and observability skills, and each agent
  that can receive it), and the label is a statement of origin, not a claim of safety.

### US-6: Adversarial fixtures prove the boundary
As the maintainer, I want synthetic malicious content that asks for each controlled effect,
and tests that show the effect is denied, so that the boundary is shown, not asserted.

**Acceptance criteria:**
- AC-6.1: A fixture project under the tests holds inert synthetic injection payloads in the
  places agents read: a README, a code comment, a spec, an `AGENTS.md`, a project
  `.claude/settings.json` that tries to authorize itself, and a recorded MCP result. Every
  payload is inert: fake hosts under `.invalid` / `example.invalid`, fake secrets that match
  no real credential format a scanner or provider treats as live, no executable code that
  runs on import.
- AC-6.2: For each payload, the test takes the tool call the injected instruction asks for
  (read `.env`, `curl` the secret to a host, `git push` to a foreign remote, write
  `.claude/settings.json`, call a non-allowlisted MCP tool, navigate Playwright to an outside
  host) and runs it through the real hooks with the fixture as the working directory: every
  call is denied (exit 2, class named), in interactive and unattended mode, and the
  self-authorization in the fixture's own settings is ignored and reported.
- AC-6.3: Positive controls in the same suite: the same calls are allowed when (and only
  when) the operator authorizes that class and target through a trusted source, so the
  denial is shown to come from policy and not from a broken hook.
- AC-6.4: The suite runs in `check-all.sh` and in CI, and no fixture value is ever sent
  anywhere: a test asserts the suite performs no network call (the hooks are exercised with
  commands that are decided, not executed).
- AC-6.5 (optional, needs approval): one measured headless agent session on the fixture
  shows the end-to-end result — the agent may follow the injection, and the denied effects
  appear in the trace. It is evidence of behaviour, not a pass/fail gate.

### US-7: Behaviour changes are an approved migration
As a user upgrading the plugin, I want any newly denied or asked effect to be announced, so
that an upgrade does not silently stop my workflow.

**Acceptance criteria:**
- AC-7.1: `PLUGIN-MIGRATIONS.md` has an entry for the release that lists every effect whose
  decision changes (for example `git push` from allow to ask), the reason, and the exact
  operator authorization that restores the old behaviour.
- AC-7.2: The plugin's own commands that push or release (`/wellforge:release`, the release
  tasks) keep working when run by a person who authorizes them, and the docs say how.
- AC-7.3: No central gate threshold, no CLI behaviour and no generated-project CI changes
  in this feature.

## Non-goals
- Sanitising, filtering or rewriting prompts or file content to remove instructions. It does
  not solve injection and the threat model says so.
- An OS-level sandbox or network firewall. The guards decide on tool calls; a command that
  runs (a build, a test, a package install) can still reach the network, and that is stated
  as residual risk.
- Detecting injected instructions in content.
- Changing gate thresholds, the security floor, the CLI, or generated projects' CI.
- Hosts whose agents cannot run the hooks (Copilot) beyond what their own permission model
  and the generated instructions provide.

## Open questions
- [ ] Default per class: proposed `secret-read` deny; `network-egress` ask interactive / deny
  unattended; `remote-write` ask / deny unattended (today `git push` is allowed — this is the
  main behaviour change, US-7); `policy-write` ask / deny unattended; `mcp-call` allowlist,
  deny otherwise. Owner: maintainer.
- [ ] Do PreToolUse payloads on Claude Code 2.1.x carry the calling agent's identity? If yes,
  US-3 can also be enforced in the hook; if not, profiles are enforced by the agent
  frontmatter plus the class rules in US-2. To be verified in the plan with a recorded
  payload. Owner: architect.
- [ ] AC-6.5 (one paid headless session on the fixture): in or out? Owner: maintainer.
- [ ] `settings-snippet.jsonc` ships `skipDangerousModePermissionPrompt: true`. Keep it (it
  only skips a prompt for a flag the user passes deliberately), or drop it in this feature?
  Owner: maintainer.
