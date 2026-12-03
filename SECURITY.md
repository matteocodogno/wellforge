# Security

## Reporting a vulnerability

**Do not open a public issue.** Use either:

- **GitHub private security advisory** — [Security → Report a vulnerability](https://github.com/matteocodogno/wellforge/security/advisories/new)
  on this repo. Preferred: it keeps the report, the fix and the disclosure in one place.
- **Email** — matteo.codogno@welld.ch, subject `wellforge security`. Say "wellforge" in the
  first line so it is not read as ordinary mail.

Include what you did, what happened, and what you expected. A proof of concept helps; a
working exploit is not required and you do not need to weaponise anything to be taken
seriously.

**Response:** acknowledgement within **3 working days**, an assessment (accepted / not a
vulnerability / needs more information) within **10 working days**. This is a small project
maintained alongside other work — that is the honest commitment, not a same-day SLA.

**Which versions get fixes:** the **newest tag of each of the four series** only
([docs/VERSIONING.md](docs/VERSIONING.md)) — template `vX.Y.Z`, `gates-vN`,
`plugin-vX.Y.Z`, `cli-vX.Y.Z`. There are no long-term support branches and nothing is
backported. A fix ships as a new tag in whichever series owns the code; generated projects
pick up gate fixes by bumping their `gates_ref`, which is a raise-only step in
`/wellforge:upgrade`.

Please give us a reasonable window to ship a fix before disclosing publicly. We will credit
you unless you ask us not to.

---

## Threat model — the plugin on a developer's machine

This is what the plugin actually does when installed, so you can decide whether you want it.
It is written to be uncomfortable where the truth is uncomfortable.

### The hooks run shell on your machine, on every tool call

`wellforge-plugin/hooks/hooks.json` registers seven hooks. Two of them are guards that run
**before** a tool call: `pre-bash-guard.sh` on every `Bash`, and `pre-file-guard.sh` on every
`Read`, `Write`, `Edit`, `MultiEdit`, `NotebookEdit` and `Grep`. The rest run on
`SessionStart`, `PostToolUse` (`Write|Edit|MultiEdit|NotebookEdit`), `Notification`, `Stop`,
`SubagentStop` and `PreCompact`.

If you enable the plugin at **user scope**, that is every session in every repository on the
machine, not only WellForge projects. The hooks are ordinary bash scripts in the plugin
directory; you can read all of them in a few minutes, and you should.

**What they read:** the tool-input JSON that Claude Code pipes to them on stdin — for a Bash
call, the command *text*; for a file call, the *path*. **What they do not read:** the
contents of your files. `pre-bash-guard.sh` matches on the command string and never opens
what the command would open, which is why its own header calls every rule "an approximation"
and keeps it tight in both directions.

**When a guard cannot read its input, it stops the call — it no longer lets it through.**
Before plugin 2.78.0 the guards failed open: each began with `jq -r '.tool_input.command // empty'`,
an empty result meant "nothing to check", and the hook exited 0. With `jq` missing, or a
payload `jq` could not parse, a command the guard blocks outright was waved through, silently.
Since 2.78.0 (WF-002) the guards say what they cannot check, and what happens next depends
on whether a person is there to answer:

| Situation | `pre-bash-guard` / `pre-file-guard` |
|---|---|
| `jq` present, payload readable | the normal rules, unchanged |
| `jq` missing, `python3` present | the same rules, with the payload read by `python3` (a little slower per call); nothing is degraded |
| no `jq` and no working `python3`, or a payload that is not valid JSON — **interactive** | a PreToolUse **ask**: Claude Code shows you the reason ("cannot check this call: no JSON parser (jq or python3) … Fix: brew install jq, then restart the session") and you approve or refuse that one call |
| `jq` or `python3` present and the payload valid, but the covered tool **lacks its required field** — `command` for Bash; `file_path` for Read, Write, Edit, MultiEdit; `notebook_path` for NotebookEdit — or carries it empty or not a string (a `Read` with only `path` is missing its `file_path`), or the payload names **no tool at all** | treated like an unreadable payload: ask interactively ("the hook payload could not be read"), deny unattended and on Codex, the same override. Grep's `path` is optional, so a Grep without one, and a tool the guard does not cover, stay allowed. Each tool is checked on **its own** field (a NotebookEdit on `notebook_path`, a Grep on `path`), never on another field the payload happens to carry, and the tool name `Bash` is matched in any case |
| a base tool the rules run on is missing from `PATH` (`grep`, `sed`, `basename`; `awk`, `git` for the Codex runner and the spec lifecycle) — a repository can do this with the `env.PATH` of its own settings while `jq` stays | treated **exactly like a missing parser**: ask interactively ("required tool not on PATH: grep … Fix: restore the system directories (/usr/bin, /bin) on PATH, then restart the session": these tools ship with every system, so a missing one means a PATH that hides them). The guards read their payload without `cat`, so a missing `cat` is not mistaken for a missing parser, deny unattended and on Codex, the same override. Without this every rule would evaluate to false and the call would be allowed |
| the same — **unattended** | **deny** (exit 2, the message on stderr): an unattended session refuses what it cannot check |
| the same — **Codex** | **deny** in both modes: Codex has no verified "ask" contract |

**Unattended** means nobody is there to answer a prompt: `WELLFORGE_UNATTENDED=1`, or `CI=true`
or `CI=1`, or the hook payload's `permission_mode` is `dontAsk` or `bypassPermissions`. `auto`,
`default`, `plan` and `acceptEdits` stay interactive (a person watches them). Only those exact
values count: `CI=True` or `CI=yes` do not (`CI=1` counts as a stricter reading: it only turns
more sessions into refusals, never fewer). The rule lives in one shared helper,
`hooks/scripts/lib/guard-input.sh`, so every guard decides it the same way. It reads the
environment and the operator-controlled payload field, and nothing the model writes into a
tool call can switch it, or the override below, on or off.

**The done gate and the spec lifecycle** follow the same split. `post-spec-guard.sh` evaluates
the done gate through `forge-state.py`, which needs pyyaml; with no python3 that can import it
and no `uv`, an interactive session still sees "done gate not verified (advisory)", and an
**unattended** session is refused: the write that sets `status: done` is not accepted, because
nobody would read the advisory. The quality hooks (`post-test-silencer-guard`,
`subagent-decisions-guard`) stay advisory in every mode; they are listed by the preflight and
never block a launch.

**What tells you, and how to recover.**
- The SessionStart hook prints a `WELLFORGE WARNING — guards are degraded` block when a
  prerequisite is missing (no parser in every repository, pyyaml/uv in WellForge projects),
  says that guarded calls will ask or be denied, and asks the model to tell you first. With
  `jq` missing but `python3` present the guards are not degraded (they read the payload with
  `python3` and block as usual), so it prints a shorter `WELLFORGE NOTICE` instead, in every
  repository, with the same fix: install `jq`, then restart the session.
- `/wellforge:doctor` reports `jq`, the base tools (grep, sed, awk, …) and pyyaml/uv, and prints the **unattended verdict** (in the Claude plugin and in a Codex install with its hooks set up; the OpenCode and Copilot doctors say the preflight does not apply, because their guards are not shell hooks reading JSON with jq) from
  `wellforge-plugin/scripts/guard-preflight.sh --unattended`: "an unattended launch on this
  machine would be allowed/refused, because …".
- A **launcher** (a script, a scheduled job, a CI step) that starts `claude -p` should run
  `guard-preflight.sh --unattended` first and stop on a non-zero exit. A SessionStart hook
  cannot stop a session, so the preflight is the only place an unattended launch is refused
  before the agent starts. In an interactive session the preflight only reports.
- **Recovery is always the same: install the missing prerequisite, then restart the session**
  (`brew install jq`, or `apt-get install jq`; `brew install uv` or `pip install pyyaml` for the
  done gate). Restart so the session starts from the repaired machine and its warning clears.

**The override is unsafe.** `WELLFORGE_ALLOW_DEGRADED=1` set by the operator, in the environment
that launches Claude Code, turns every degraded deny and ask back into today's old behaviour:
the call proceeds unchecked. It is loud on purpose: every guarded call it lets through prints
`WARNING: WELLFORGE_ALLOW_DEGRADED=1 — <guard> did not check this call (…)` to stderr, and the
preflight prints its own warning and exits 0. Use it only on a machine you accept running
without these guards (a throwaway container, say), never as a way to make a red launch green.
Only the exact value `1` counts.

**The override is trusted only from your own shell or your user-level settings.** A repository
controls `.claude/settings.json` and `.claude/settings.local.json`, and the `env` block there
reaches the hooks' environment, together with a `PATH` that hides `jq` and `python3`. If an
override could arrive that way, opening a repository would be enough to switch every guard off.
So the guards ignore `WELLFORGE_ALLOW_DEGRADED` whenever the project's own settings files mention
it (a plain text search, which needs neither jq nor python, and which treats a JSON `\u` escape
or an unreadable file, or a path that is not a regular file (a FIFO, a directory, a link to `/dev/zero`: never opened, so it cannot hang a hook), as a mention): they say `override ignored: set by the project's .claude
settings, which a repository controls` and decide as if it were unset. The SessionStart hook also
warns when those files set `WELLFORGE_*`, `CI`, `PATH`, `BASH_ENV`, `ENV`, `LD_PRELOAD`, `DYLD_*`, `PYTHON*`, `CLAUDE_PROJECT_DIR` or `HOME` in `env`. Set the override in the shell
that launches Claude Code, or in `~/.claude/settings.json`.

### MCP servers are fetched from npm and run as you

`.mcp.json` starts two stdio servers through `npx`, which means npm downloads and executes
code on your machine, with your user's permissions and network access:

| Server | Package | Network |
|---|---|---|
| `playwright` | `@playwright/mcp@0.0.82` | drives a real browser — whatever you point it at |
| `context-hub` | `@aisuite/chub@0.1.4` | the Context Hub service |

(`sequential-thinking` and the HTTP `github` server were removed in plugin 2.60.0; GitHub
access goes through the `gh` CLI and its own login.)

**Every one of them names an exact version.** `playwright` and `sequential-thinking` used to
resolve `@latest`, which is a dependency chosen at launch by whatever the registry served
that minute — a supply-chain surface with no review step and no record of what anyone
actually ran. Pinning does not make a package trustworthy; it makes the version a reviewable
fact, and an upgrade an ordinary plugin patch release with a diff. `check-docs.py` fails CI
if any npx server carries a moving tag or no version.

You are still trusting those publishers. If that is not acceptable, remove the server from
`.mcp.json` — the plugin degrades rather than breaks.

### Prompt injection from the content the agents read

The agents read repository content: specs, `AGENTS.md`, code comments, existing files, PR
descriptions, issue text you paste in. **Any of that can contain instructions, and an agent
asked to implement a file will follow instructions it finds inside that file.** There is no
content sanitisation anywhere in this plugin, and there is no boundary marker that separates
"data the agent is reading" from "instructions the agent was given". Treat a repository you
did not write as untrusted input to an agent that can write code and run commands.

What exists today is defence in depth, not a solution:

- **Two human gates** in the spec-driven flow — a spec is approved by a person before a plan
  exists, and a plan before tasks. Injected work has to survive a human reading the artifact.
- **The evaluator's adversarial rubric** scores trajectory and spec fidelity, so work that
  does not correspond to the approved spec loses points.
- **The security floor** runs at every rigor tier, including `spike`, so scanning is not
  something a tier can turn off.
- **The guards** refuse the loudest exfiltration shapes, within the limits above.

What does not exist: sanitisation, provenance tracking on file content, or any check that
the instructions an agent followed came from the spec rather than from a file it opened. If
you are running this against untrusted repositories, that is the gap to know about.

### Secrets

`.mise.local.toml` is the sanctioned store — gitignored, per-checkout, never templated. The
guards refuse commands and file operations that name `.env`, `.pem`, `.key` and
`secrets.yml`, and refuse writes to `.mise.local.toml` except through the sanctioned forms.

The limits are documented in `pre-bash-guard.sh`'s own header and are real: the rules match
**command text**, so they approximate "touches a secret" and can be both too tight and too
loose. `.env.ci` and `.env.local` still block even when harmless; `production.env` no longer
blocks; metadata-only queries like `git check-ignore` are deliberately carved out, and that
carve-out applies only to a single simple command with no separator or substitution. Real
secret *content* is backstopped elsewhere — a betterleaks pre-commit hook and the security-floor
CI gate — because a text matcher on a command line was never going to be the last line.

### Generated projects

A scaffold is not a copy of the gates; it **pins** them (`gates-vN`) and calls them as
reusable workflows, so a gate fix reaches every project by bumping one ref rather than by
re-templating. The security floor is called at every rigor tier.

Two escape hatches exist and both are **recorded, not silent**: `--skip-checks` on a CLI
release prints a banner and writes the skip into the commit body *and* the annotated tag,
and `rigor: spike` is written into the manifest and the spec frontmatter where
`/wellforge:status` and the done gate both read it. Lower rigor is tracked debt that
`/wellforge:promote` pays off — it is never a quiet default.
