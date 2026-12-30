# WellForge — Installation

One-time setup per developer machine.

## Fast path (Homebrew)

```bash
brew tap matteocodogno/wellforge https://github.com/matteocodogno/wellforge
brew install matteocodogno/wellforge/wellforge
wellforge setup
```

`wellforge setup` asks for the install location (default `~/.ai/wellforge`, Enter
accepts, your choice is remembered), checks/installs the whole toolchain, clones the
repo, registers the plugin marketplace, and installs the wellforge plugin — then prints
a verification table. Day-2: `wellforge doctor` (health check), `wellforge update`
(everything on the machine — see [Updating](#updating)).

The manual path below does the same, step by step.

---

## 1. Prerequisites

| Tool | Why | Install (macOS) |
|---|---|---|
| [Claude Code](https://claude.com/claude-code) | the plugin runs in it | `npm i -g @anthropic-ai/claude-code` or desktop app |
| [mise](https://mise.jdx.dev) | toolchain manager — every generated project pins tools with it | `brew install mise` + shell activation |
| [uv](https://docs.astral.sh/uv/) | runs Copier without a Python setup (`uvx copier`) | `brew install uv` |
| `gh` CLI | repo creation, branch protection, secrets (connections layer) | `brew install gh` && `gh auth login` |
| Docker Desktop | local postgres via docker-compose, Testcontainers | docker.com |
| `jq` | manifest/JSON checks in scripts and hooks | `brew install jq` |

Verify:

```bash
claude --version && mise --version && uvx copier --version && gh auth status && docker info -f '{{.ServerVersion}}' && jq --version
```

## 2. Get the WellForge repo

> **Contributing rather than just installing?** [CONTRIBUTING.md](../CONTRIBUTING.md) is the
> guide for people working *on* WellForge: run `mise trust && mise install && mise run
> setup` and `./scripts/setup-git-policy.sh` once per clone, and `mise run check` before
> every push. [SECURITY.md](../SECURITY.md) carries the threat
> model for the plugin you are about to enable on your own machine — worth reading once
> before step 3.

```bash
git clone https://github.com/matteocodogno/wellforge.git ~/.ai/wellforge
```

(Location is your choice; `~/.ai/wellforge` is the default `wellforge setup` offers.
Private repo: `gh auth setup-git` first, or use the SSH URL.)

## 3. Install the wellforge plugin

The wellforge repo root is itself a plugin marketplace (`.claude-plugin/marketplace.json`,
plugin source declared relative — no paths to edit):

```bash
# 1. Register the marketplace (point it at the repo root)
claude plugin marketplace add matteocodogno/wellforge

# 2. Install
claude plugin install wellforge@wellforge --scope user
```

One-shot alternative (testing only): `claude --plugin-dir ~/.ai/wellforge/wellforge-plugin`

## 4. Verify

Inside a Claude Code session:

| Check | Expect |
|---|---|
| `/plugin` | `wellforge` listed under Installed (v2.0+) |
| `/mcp` | `playwright`, `context-hub` connected |
| `/hooks` | 7 events listed (SessionStart, PreToolUse ×2, PostToolUse, Notification, Stop, SubagentStop, PreCompact) |
| type `/wellforge:` | completions for all 23 commands |
| **`/wellforge:doctor`** | **the real check** — one table of tools, MCP servers, hooks, drift guards and project shape, with a fix command for anything red. Add `--tests` to also run the plugin's own regression matrices. |

Prefer `doctor` to the manual checks above: it verifies the things that fail *silently*
(a missing `jq` makes every hook exit 0 while doing nothing; a hook whose script is missing
never blocks and never says so).

## 5. Optional

- **Telegram notifications** (DM when Claude needs permission / is waiting) — guided
  wizard, also offered during `wellforge setup`:
  ```bash
  wellforge telegram
  ```
  It writes `~/.config/wellforge/telegram.env` (mode 600, directory 700) and **touches no
  shell rc file**. The notify hook reads that file itself, so the bot token never enters
  your shell environment — and therefore never reaches the processes Claude Code starts,
  where an `env` in a transcript would leak it. Nothing to `source`, no new terminal
  needed. If an older version added a `source` line to your rc, the wizard offers to
  remove it.

  The wizard picks the chat from **private** messages only, and asks if more than one
  person has messaged the bot — a bot that also sits in a group used to save the group,
  and then every permission prompt went there.
- **Settings to merge** into `~/.claude/settings.json` — see
  `wellforge-plugin/settings-snippet.jsonc` (companion plugins, attribution).
- **Domain glossary** — create `.claude/context/glossary.md` in any project; the
  session-start hook injects it automatically. `/wellforge:grill-me --docs` builds it for
  you during an interview (`domain-modeling` skill).

## 6. Other AI tools

The plugin above is for Claude Code. The same workflow, agents and skills reach other tools
generated from it — never edited by hand:

- **Codex — native plugin.** Install once, then set up each project:
  ```bash
  codex plugin marketplace add matteocodogno/wellforge --ref plugin-vX.Y.Z
  ```
  Install WellForge from that marketplace, then in each project run `$wf-setup` (the
  plugin's onboarding skill): it copies the agent team, the scripts the `$wf-*` commands
  run and an `AGENTS.md` block into the project — commit them. Trust the hooks via
  `/hooks`; if `/hooks` does not list them, run `$wf-setup --hooks`. With both installed,
  every guard runs in both copies (it may run twice, never not at all); only the
  informational hooks (session start, lint, subagent trace) step aside in the
  project's copy, after the Codex runtime confirms the plugin's are enabled and trusted.
  Unattended, an ALLOW from the preflight holds only for a session started in the same
  directory and without hook- or plugin-changing flags (`--disable hooks|plugins`,
  `--ignore-user-config`, `-c` overrides): see `adapters/codex/README.md`.
  After a plugin update Codex shows the plugin's hooks as
  changed: trust them again in `/hooks`. Re-run `$wf-setup`
  after every plugin update (the session start says when a project is behind). Commands
  are `$wf-spec`, `$wf-status`, … — see [`adapters/codex/`](../adapters/codex/README.md).
- **Codex without the plugin, OpenCode, GitHub Copilot (VS Code)** — generate the files
  into the project from a checkout:
  ```bash
  uv run --with pyyaml python adapters/<codex|opencode|copilot>/generate.py --out <project>
  ```
  Each adapter's README ([Codex](../adapters/codex/README.md),
  [OpenCode](../adapters/opencode/README.md), [Copilot](../adapters/copilot/README.md))
  says what is covered and what is not.

What each tool can and cannot do is one generated page, the
[capability matrix](HARNESS-CAPABILITIES.md): per capability a support level (native,
emulated by WellForge, partial, unsupported or unknown), whether it is declared or verified, the
fallback where there is a gap, and the file it came from. Read it before relying on a guard or on
parallel agents in a tool other than Claude Code.

## Headless runner on a trusted development node

Optional, and only for a machine you trust: `forge-sched.py` (WF-009) runs WellForge runs through
WF-008A workers with nobody at a terminal. It runs under **your** uid, started by you, in the
foreground. It is trusted automated execution, not autonomous operation: every process running as
your uid, the workers included, can reach its socket and write its store and run repository.

You need a Python that links SQLite 3.51.3 or later (a managed Python 3.12+), `git`, and for the
Claude Code adapter the `claude` CLI at an absolute path the workers can run. Workers get a fixed
`PATH` (`/usr/local/bin:/usr/bin:/bin`), so a CLI that needs an interpreter outside it will not
start in a worker.

```bash
S=~/.wellforge-runner                      # the state dir: owner-only
mkdir -m 700 -p "$S/harness/claude-code" "$S/node"
python3 wellforge-plugin/scripts/forge-worker.py node provision --state-dir "$S/node" \
  --profile trusted_development --service-uid "$(id -u)" --interpreter /abs/path/to/python3
```

The node's interpreter runs the worker controllers: it must pass
`/abs/path/to/python3 -I -S wellforge-plugin/scripts/forge-worker.py check` (no group- or
world-writable path) and link SQLite 3.51.3 or later.

Write `$S/operators.json` (mode 600), `{"operators": [{"uid": <your uid>, "roles": ["operator", "approver"]}]}`,
and `$S/runner.json` (mode 600), naming the node record and the adapter:

```json
{"schema": "wellforge-runner/1",
 "node": {"backends": ["host"], "node_state": "/abs/path/.wellforge-runner/node"},
 "verification": ["native-gate"],
 "adapters": {"claude-code": {"import_dir": "/abs/path/wellforge/adapters/runtime",
   "module": "wellforge_harness.claude_code", "class": "ClaudeCodeExecutionAdapter",
   "contract_module": "wellforge_harness.execution",
   "settings": {"claude": "/abs/path/bin/claude", "plugin_dir": "/abs/path/wellforge/wellforge-plugin",
                "config_dir": "/abs/path/.wellforge-runner/harness/claude-code"}}}}
```

**One-time login, through the official flow, into the runner's own config dir:**

```bash
CLAUDE_CONFIG_DIR="$S/harness/claude-code" claude auth login --claudeai
```

The CLI keeps that credential in its own store (on macOS that may be the Keychain). **WellForge
never reads, copies or stores it**: the runner only tells the worker which config dir to use, and
your own `~/.claude` is never used. When the login is missing, `doctor` and `submit` fail with
`credential_unavailable` and that exact command as the action; nothing prompts or waits. Only the
subscription login counts: if `auth status` reports an API key or a key helper instead, readiness
refuses it rather than use a different (possibly paid) credential.

**API-key mode is not supported.** The subscription login (`credential_mode: login`, the default) is
the only implemented mode. `credential_mode: api-key` is a reserved extension point: the runner does
not deliver credential grants to attempts in this release, so readiness refuses it with
`harness_unavailable` (after reporting a missing or malformed `ANTHROPIC_API_KEY=env:<VARIABLE>`
grant as `credential_unavailable`), before anything is written or dispatched. End-to-end API-key
execution is planned for a later feature (WF-008C); nothing falls back to a paid credential.

**Platforms.** The live subscription login is supported on **Linux**. On macOS the CLI keeps the
login in your Keychain, which the runner's isolated HOME cannot reach without importing your own
HOME, so headless subscription authentication on macOS is deferred: `doctor` and `submit` refuse
the `claude-code` adapter there with `harness_unavailable` and say so, before anything is
dispatched. On macOS, use the fake harness for trusted development.

**Repository settings are never loaded.** Every Claude Code attempt (execute, review, resume) runs
with `--setting-sources user`: only the settings in the runner's own config dir apply, never the
repository's `.claude/settings.json`, `.claude/settings.local.json` or `.mcp.json`. Through those
files a repository cannot widen permissions, run a key helper or a hook, redirect the API endpoint,
change the model or start an MCP server. That was observed with the npm-installed Claude Code
2.1.334 and a hostile fixture holding those three files; other repository files (`.claude/agents`,
`.claude/skills`, `.claude/commands`, `CLAUDE.local.md`, dotenv files) and other install forms of
the CLI were not tested. The runner's own config dir is loaded as user settings, so an execute
attempt, which runs as the same user, could change it for later attempts: the host trust limit. The repository's AGENTS.md and CLAUDE.md are still followed: the prompt tells the agent to
read them, and they grant nothing. `doctor` refuses a Claude Code CLI that lacks one of the flags
this depends on. These are Claude Code's own controls, not an OS sandbox.

Then:

```bash
python3 wellforge-plugin/scripts/forge-sched.py doctor --state "$S"   # readiness, trust, limits
python3 wellforge-plugin/scripts/forge-sched.py serve  --state "$S"   # foreground; Ctrl-C stops it
python3 wellforge-plugin/scripts/forge-sched.py submit --state "$S" request.json
python3 wellforge-plugin/scripts/forge-sched.py status --state "$S" <run>
```

**The envelope is checked at submit.** The request's `envelope` (`backend`, `network_policy`) is
looked up in the worker layer's own capability matrix for your node's profile, for every kind of
attempt the run would start (gates ask for no network; work attempts use the envelope's policy).
A combination the node cannot run is refused with `harness_unavailable`, `reason:
envelope_unsupported` and the worker layer's code in `refusal_code`, before any run is created or
any credential is checked. On a trusted-development node the host backend accepts only
`"network_policy": "unrestricted"` (the default `none` is refused, since a host worker cannot be
isolated); the container backend accepts `none`, `run-local` and `unrestricted`. Dispatch still
re-checks every attempt. A **native** request is accepted on the host backend, and on the
container backend only where the node runs the trusted history verifier (WF-008C: the published
verifier image, named in the node's `container.history_verifier_image`); the gates then delegate every
history-dependent check to it. Anywhere else on the container backend it is refused first, with
`verification_unavailable` and `reason: native_history_unavailable` (a container worker receives a
depth-1 history, and the native gate judges the base's whole history; `verifier` names why), before
the base is fetched or anything is created.

**Your umask does not matter; unsafe state is refused.** Everything the runner creates under `$S`
(its `repo.git`, the run store, its tmp) is owner-only whatever your umask (Ubuntu's default 0002
included): git and the runner-side gate command run with a private umask set in the child process
only. `serve` and `doctor` check the runner-owned state before anything is dispatched; an entry that is
group- or other-writable or owned by another uid (for example state created by an older runner under
umask 0002) is refused with `state_unsafe`, the paths and the action. WellForge never repairs it:
move that state dir aside, keep it for inspection, and set up a fresh one (node record,
`operators.json`, `runner.json`, the harness login).

**A native run needs the base's whole history.** The native gate judges history: the spec's first
commit, the work between it and the prepared base, and a secret scan over every commit. So a
`native` request fetches the **whole ancestry** of `base` from your repository into `$S/repo.git`
(only that commit and its ancestors; no other branch, tag or remote) and checks that it is complete.
Submit refuses a source that is itself a shallow clone with `base_invalid`, `reason:
history_incomplete`; run `git fetch --unshallow` there (a CI checkout needs `fetch-depth: 0`) and submit
again. A base an earlier `full` request fetched at depth 1 is deepened from your repository first. Every
task input and delivery descends from that base, so the history stays complete for the whole run. If
`native-gate.py` is ever handed truncated history anyway (a shallow or partial clone), `prepare`
refuses and `verify` stops before any check with `history incomplete`; it never judges a cut history
as if it were whole. The `full` profile still fetches only the revision. A container attempt receives
the worker layer's depth-1 source, so a native gate there refuses rather than judging it.

The result is the branch `refs/heads/wf/<run>` in `$S/repo.git`; fetch it from there. **macOS:** the
host backend cannot prove a worker's process group has ended, so a host attempt ends `needs_human`
and the run's verdict stays unverified; container attempts need WF-008B provisioning, which does not
exist yet. Only the `native` profile runs on Claude Code; the `full` profile is verified with the fake
harness only.

## Updating

Two levels, two commands, in this order:

| Level | Command | What it touches | What it never touches |
|---|---|---|---|
| **Machine** — once per machine | `wellforge update`, then `/reload-plugins` (or a new session) | the checkout (`~/.ai/wellforge`: plugin source, templates, gates, migration notes), outdated pinned dev tools (`brew upgrade`), the **loaded** Claude Code plugin (`claude plugin update`, only when the cache is stale), and last the brew-installed `wellforge` CLI itself | any project |
| **Project** — in each project, inside the harness | `/wellforge:upgrade` (`--dry-run` to see the plan first) | re-renders the template (`copier update`), offers the `gates_ref` bump, applies `docs/TEMPLATE-MIGRATIONS.md` **and** `wellforge-plugin/PLUGIN-MIGRATIONS.md` entries (automatic ones applied, human ones offered), resolves conflicts, re-runs the gates, stamps `.forge/manifest.json` — one revertable commit | your machine |

**Order matters.** `/wellforge:upgrade` works with the plugin that is loaded and the migration
notes in the checkout — run it before `wellforge update` and it sees neither the new plugin
nor its migrations. And it is not only for template releases: a **plugin-only** release can
carry project-side migrations too (e.g. 2.62.0's date-based ids), so run it after any
`wellforge update` that moved the plugin. In an adopted project there is no template to
re-render; `/wellforge:upgrade` still applies the plugin migrations.

`wellforge doctor` fetches and tells you what is behind: the **checkout** (`! checkout N
behind…`), the **plugin cache** (`! plugin cache loaded vX but source is vY`), and the
**CLI** you are running versus the checkout's copy (`! cli 1.0.0 is behind the checkout's
1.1.0`). Without brew (CLI run from the checkout) the CLI updates with the checkout pull.

> The CLI was described here as a "small, stable launcher that changes rarely". That was
> not true, it was just stuck: the Homebrew formula pinned the **template** tag, so a CLI
> fix could only ship with a template release. `scripts/wellforge` drifted 179 insertions
> past the last one with nothing to ride on. It now has its own `cli-vX.Y.Z` series
> ([versioning](VERSIONING.md)), so `brew upgrade wellforge` is a real channel — and
> "already installed" now means what it says.

> **The plugin runs from a version-keyed cache, not the checkout.** Pulling the source
> (`git pull` / `wellforge update`'s first step) and `/reload-plugins` do **not** refresh
> that cache. `wellforge update` refreshes it **only when the cached version differs from
> the source**, with `claude plugin update` — it no longer uninstalls anything, so a failed
> refresh leaves the working plugin in place instead of leaving you with none. `wellforge
> doctor` flags a stale cache (`! plugin cache loaded vX but source is vY`). After
> `wellforge update`, run `/reload-plugins`. Manual refresh:
> `claude plugin update wellforge@wellforge`.
>
> Note that `claude plugin install` on an already-installed plugin is idempotent and does
> **not** pick up a newer source version — it says so and points at `update`. That is why
> `uninstall && install` used to be the only refresh anyone reached for, and why it was the
> wrong one.

```bash
# CLI binary by hand — `wellforge update` already does this (the formula is versioned):
brew update
brew upgrade wellforge
```

> Installed `--HEAD` before the formula became versioned? Switch once with:
> `brew uninstall --force wellforge && brew install matteocodogno/wellforge/wellforge`
> (`--force` matters: it removes **all** kegs — a leftover HEAD keg stays linked
> otherwise, shadows every upgrade, and `brew upgrade` reports "already installed".)

Plugin changes reach your **sessions** on the next Claude Code session (same marketplace
path); they reach a **project** only through `/wellforge:upgrade`, which applies the plugin
migrations. Template and gate releases are consumed by projects explicitly too —
`/wellforge:upgrade` re-templates and offers the `gates-v*` bump — never implicitly.

## Uninstall

```bash
claude plugin uninstall wellforge --scope user
claude plugin marketplace remove wellforge
```

---

Next: [Quick start](QUICKSTART.md) — scaffold your first project.
