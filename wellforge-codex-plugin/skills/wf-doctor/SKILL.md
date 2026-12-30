---
name: wf-doctor
description: 'WellForge command — Health check — tools, MCP servers, hooks, guards and self-tests; also the index of what WellForge can do here. Invoke explicitly: $wf-doctor [--tests] [--quiet] — --tests also runs the plugin''s own regression matrices (slower)'
---
> WellForge command, generated for Codex from `wellforge-plugin/commands/doctor.md` — do not edit; regenerate with `adapters/codex/generate.py`.
> Invoked as `$wf-doctor [--tests] [--quiet] — --tests also runs the plugin's own regression matrices (slower)`. **ARGUMENTS** below means the text the user wrote after `$wf-doctor` in the invoking message (empty if nothing).


Check that WellForge can actually do its job in **this** project, and say precisely what is
broken and how to fix it. Read-only: this command diagnoses, it never installs, writes or
configures. Every check reports **OK / WARN / FAIL** with the command that fixes a FAIL.

Arguments: ARGUMENTS

## Why this exists

Most WellForge failures are silent — a missing `uv` turns `$wf-new` into a confusing
copier error, an unconnected MCP server makes the designer quietly skip its browser audit, a
hook that is not loaded stops blocking without ever saying so. A failure that announces
itself does not need a doctor; these do.

## Step 1 — Locate the plugin

Several checks need the installed plugin's own files. Resolve its root once:

```bash
# CLAUDE_PLUGIN_ROOT is substituted for HOOKS only — it is NOT exported to Bash.
python3 -c "import json,os;p=json.load(open(os.path.expanduser('~/.claude/plugins/installed_plugins.json')))['plugins'];print(next(i['installPath'] for k,v in p.items() if k.startswith('wellforge@') for i in v))"
```

If that fails, the plugin is not installed at user scope — say so and skip the checks that
need it (they are marked ⟨plugin⟩ below) rather than reporting them as failures. Note that
a session launched with `claude --plugin-dir <checkout>/wellforge-plugin` is exactly this
case: nothing is installed, and that is normal for a contributor. Say which of the two it
is, instead of reporting a healthy checkout as a broken install.

## Step 2 — Checks

Run these and build one table. Do not stop at the first failure; a health report is only
useful complete.

**Toolchain** — `command -v` each, and report the version where it is cheap:

| Tool | Needed for | On FAIL |
|---|---|---|
| `git` | everything | — |
| `jq` | the guards' JSON parser. **Missing + `python3` = WARN**: the guards read the payload with `python3` and apply the same rules, a little slower per call. **Missing and no working `python3` = FAIL**: no guard can read its input, so every guarded call asks you (interactive) or is denied (unattended) | `brew install jq`, then restart the session |
| `uv` / `uvx` | `$wf-new`, `$wf-upgrade` (copier) | `brew install uv` or `mise use -g uv` |
| `mise` | generated projects' tasks | `brew install mise` |
| `gh` | connections, releases, the `gh issue` heartbeat path | `brew install gh && gh auth login` |
| `python3` | the gate scripts and run-report | — |
| `python3` + **pyyaml** | `forge-state.py` parses frontmatter with it; without it every status/rigor/verdict reads as *unknown*, not absent. **Neither pyyaml nor `uv` = FAIL in a WellForge project**: `post-spec-guard` cannot evaluate the done gate — advisory ("not verified") interactively, a refused write when unattended | `uv` covers it (the commands fall back to `uv run --with pyyaml python`), else `pip install pyyaml` |
| `node`, `pnpm` | Node/TS presets | via mise |
| `java`, `mvn` | JVM preset | via mise |

`gh` additionally: `gh auth status` — authenticated or not.

**Guard preflight and the unattended verdict** ⟨plugin⟩ — the two FAILs above are the guards
unable to do their job. They no longer fail open (WF-002): a guarded call **asks** the user in
an interactive session and is **denied** in an unattended one (and on Codex, which cannot ask).
Run the preflight twice, once for the table and once for the verdict a launcher would
get, and report both outputs verbatim:

```bash
WF="$(git rev-parse --show-toplevel)/.codex/wellforge"
# report mode: one OK/WARN/FAIL line per prerequisite, never fails the command
bash "$WF/scripts/guard-preflight.sh"
# the verdict an unattended launch (codex exec, CI) would get; exit 1 = refused
bash "$WF/scripts/guard-preflight.sh" --unattended; echo "exit $?"
```

On Codex it asks the Codex runtime (`codex app-server`, through
`$WF/scripts/codex-hooks.py`) which WellForge hooks it would run here, and checks those:
the plugin's own when they are enabled and trusted, else the project's (`$wf-setup
--hooks`) when the project and its hooks are trusted. The `hook delivery` line names
the source. A FAIL there means no trusted, enabled copy of that guard runs in this
project, or the runtime could not be asked: report it as a broken guard, with its fix.
In a WellForge project the `done gate` line checks that the delivered post-spec-guard
can run a verified `forge-state.py`.

Then say the verdict in one sentence, in these words: **"an unattended launch on this
machine would be allowed"** (exit 0, every security prerequisite met) or **"would be
refused, because <the FAIL lines>"** (exit 1). `WELLFORGE_ALLOW_DEGRADED=1` in the
environment turns a refusal into `ALLOW (override)` with a warning: report that as a
WARN against the machine, never as healthy. If `$WF/scripts/guard-preflight.sh` does
not exist, say "preflight unavailable here" — never report a verdict you did not run.

What *unattended* means, so the report can say whether the current session counts:
`WELLFORGE_UNATTENDED=1`, `CI=true` (or `CI=1`), or a hook payload with `permission_mode` `dontAsk` or
`bypassPermissions` (`auto` stays interactive). **Recovery is the same for every FAIL: install
the missing prerequisite, then restart the session.** The only way around a refusal is the
operator's `WELLFORGE_ALLOW_DEGRADED=1` — unsafe, and printed on every call it lets through; the
doctor names it but never sets it. The SessionStart hook says the same at the start of every
affected session (`WELLFORGE WARNING — guards are degraded`); report these first, in those
words — "the guards are degraded: calls ask or are denied", not "a tool is missing".

**MCP servers** ⟨plugin⟩ — read `.mcp.json` from the plugin root and list what it declares
(`playwright`, `context-hub`). You cannot introspect live
connections from here, so report them as **declared**, and tell the user to run `/mcp` for
actual connection state — do not guess or imply you checked.

**Hooks** ⟨plugin⟩ — read `hooks/hooks.json` and confirm each referenced script exists and
is executable. A hook whose script is missing fails open: it never blocks and never says so.
Report the event → script map so the user can see what is meant to be firing.

**Count from the file; never state a number from this document.** This paragraph used to say
"7 events, 8 scripts" while `hooks.json` referenced 9 — a doctor that reports a remembered
number cannot detect the thing it exists to detect, and would have reported a complete map
with one script silently absent. Derive both counts:

```bash
jq -r '.hooks | to_entries[] | .key as $e | .value[] | .matcher as $m | .hooks[] |
       "\($e)\t\($m // "")\t\(.command | split("/") | last)"' <plugin>/hooks/hooks.json
jq -r '[.hooks | to_entries[] | .value[] | .hooks[] | .command | split("/") | last]
       | unique | length' <plugin>/hooks/hooks.json   # distinct scripts
jq -r '.hooks | keys | length' <plugin>/hooks/hooks.json                    # events
```

Report the counts you measured, and flag any `matcher` asymmetry you notice — `PostToolUse`
excluded `NotebookEdit` while `PreToolUse` included it, so notebook writes were guarded on
the way in and unguarded on the way out.

Call out `post-spec-guard.sh` specifically if it is missing or not executable: it is the
only mechanical enforcement of the `status: done` gate and the raise-only `rigor:` rule.
Without it both revert to prompt promises, and nothing in a session will say so.

**The deterministic layer runs** — prove it rather than assuming, because every command
below (`/wf-status`, `/wf-done`, `/wf-triage`, `/wf-promote`) is built on it and its absence
looks like an empty project rather than a broken tool:

```bash
# The deterministic layer ships INSIDE this repository for Codex; there is no
# plugin install to resolve. `wf-doctor` checks that python3 + pyyaml (or uv) can
# run it.
WF="$(git rev-parse --show-toplevel)/.codex/wellforge"
# A FUNCTION, not a variable holding a command: `WFPY="uv run ... python"` then `wfpy x`
# relies on word splitting, which zsh does not do for unquoted parameters — measured, it
# fails with `command not found: uv run --quiet --with pyyaml python`.
# uv first because forge-state needs pyyaml to read frontmatter and the system python3
# usually lacks it; without it every field reads as unknown.
wfpy() {
  if (cd / && python3 -c "import yaml") 2>/dev/null; then python3 "$@"; else uv run --quiet --with pyyaml python "$@"; fi
}
wfpy "$WF/scripts/forge-state.py" --explain-gate >/dev/null \
  && echo "OK — forge-state runs ($WF)" \
  || echo "FAIL — forge-state could not run from $WF"
```

FAIL here is the **first** thing to report: nothing else in this report is trustworthy if
the state layer cannot run. In an adapter checkout (Copilot / OpenCode) `$WF` is a directory
inside the repository, so the usual cause is a missing `python3`/`pyyaml` rather than a
missing install — say which, using the toolchain rows above.

**Guards** ⟨plugin⟩ — run the two drift guards and report their output verbatim:

```bash
uv run --with pyyaml python <plugin>/scripts/check-routing.py --tool claude
uv run --with pyyaml python <plugin>/scripts/check-docs.py
```

**Feature state** — run `forge-state.py` against this project and report two things: that it
runs at all (it is what `$wf-status`, `:triage`, `:done` and `:promote` all read, so a
failure here breaks four commands at once), and the count of `problems[]` across features.

```bash
python3 <plugin>/scripts/forge-state.py --json | python3 -c "import json,sys; e=json.load(sys.stdin); print(len(e['features']), 'features,', sum(len(f['problems']) for f in e['features']), 'schema problems')"
```

A non-zero problem count is a **FAIL** with the offending frontmatter quoted: it means a
spec's `status:` or `rigor:` is not a value the lifecycle defines, which every consumer of
that state will then mis-read.

**Project shape** — in the current project: is it a git repo; is there a `specs/`; a
`.forge/manifest.json` (scaffolded — report template + version) or `.forge/adoption.json`
(adopted); what rigor tier is the project default; does `.mise.local.toml` exist where the
project expects secrets. For a scaffolded project also compare the manifest's
`template_version` against the newest `vX.Y.Z` tag of the template source
(`git ls-remote --tags`) and, if behind, point at `$wf-upgrade`.

**Install source** ⟨plugin⟩ — where this plugin came from, which decides whether anyone
else can reproduce it. Read the install record and the marketplace it came from:

```bash
python3 - <<'PYEOF'
import json, os
d = json.load(open(os.path.expanduser('~/.claude/plugins/installed_plugins.json')))['plugins']
for k, v in d.items():
    if k.startswith('wellforge@'):
        i = v[0]
        print(k, i.get('version'), i.get('scope'), i.get('gitCommitSha', '')[:8], i['installPath'])
PYEOF
jq -r '.wellforge.source' ~/.claude/plugins/known_marketplaces.json 2>/dev/null
```

Report one of three, and never guess between them:

| What you find | Report |
|---|---|
| an install record **and** a marketplace source of `github` / `git-subdir` | `installed from the wellforge marketplace, <version> (<sha>)` — reproducible: a teammate runs the two install commands and gets the same plugin |
| an install record but a marketplace source of `directory` | **WARN** — `installed from a local checkout at <path>. That marketplace exists only on this machine, so a teammate cannot install what you are running.` Fix: `claude plugin marketplace add matteocodogno/wellforge` |
| no install record (running via `--plugin-dir`) | `running from a checkout, not an install — edits take effect on relaunch and no version is pinned. Expected for a contributor, unexpected for a user.` |

**Is there a newer plugin release?** The plugin series is tagged `plugin-vX.Y.Z`
(`docs/VERSIONING.md`). Compare the running version against the newest tag on the remote:

```bash
git ls-remote --tags https://github.com/matteocodogno/wellforge.git 'plugin-v*' \
  | sed 's|.*refs/tags/||; s|\^{}||' | sort -V | tail -1
```

Behind → **WARN** with both update commands (`claude plugin marketplace update wellforge`,
then `claude plugin update wellforge@wellforge`) and the note that the marketplace refresh
is what teaches Claude Code about the new tag. Network unreachable → report **unknown**,
never "up to date": those are different answers and only one of them is reassuring.

Do **not** report an update as done on the strength of having printed the commands. What
`claude plugin update` resolves to is undocumented (`docs/VERSIONING.md` says so), so the
version recorded in `installed_plugins.json` afterwards is the only evidence — tell the user
to re-run `$wf-doctor` to confirm.

**Plugin version vs. the project** — the project records which plugin set it up
(`plugin.version` in `.forge/manifest.json`, or `.forge/adoption.json` for an adopted
project). Compare it against the running plugin's `.claude-plugin/plugin.json` and report
one of four states:

| Recorded | State | Report |
|---|---|---|
| equal to running | **OK** | `plugin 2.38.0 — project and plugin agree` |
| older than running | **WARN** | `project set up by 2.31.0, running 2.38.0 — run $wf-upgrade to apply plugin migrations`, and list the applicable entries from `PLUGIN-MIGRATIONS.md` at the plugin root (it ships with the plugin) |
| **newer** than running | **FAIL** | `project is on 2.40.0, this plugin is 2.38.0 — you are running an OLD plugin against a newer project. Update the plugin (/plugin) before running commands that write state; a stale plugin can write a file format the project has already moved past.` |
| **absent** | **WARN** | `no plugin version recorded — this project predates the field (plugin < 2.38). $wf-upgrade will stamp it and apply any migrations since.` |

The absent case is the **normal** state of every project scaffolded before 2.38, not an
error: report it as a WARN with that fix and move on. Never crash, and never treat a missing
field as a mismatch — "unknown" and "wrong" are different answers and only one of them needs
alarm.

An adopted project's `plugin` may be a bare version **string** rather than an object (the
shape before 2.38). Accept both; report the string form as recorded-but-old-shape, which
`$wf-adopt` or `$wf-upgrade` will normalise.

The object's **`marketplace`** field (2.42+) records provenance: `wellforge@wellforge` or
`local`. Compare it with the install source above and call out the mismatch that matters —
a project stamped `local` was set up by someone running a checkout, so its recorded plugin
version names no published release and cannot be reinstalled from it. An absent field means
recorded before 2.42, i.e. unknown, and is reported as unknown.

**Project declares the plugin** — a scaffolded or adopted project's `.claude/settings.json`
should carry `extraKnownMarketplaces.wellforge` and `enabledPlugins["wellforge@wellforge"]`
(`templates/_shared/CONTRACT.md`). Missing → **WARN**: the project works for anyone who
already has the plugin and does nothing at all for anyone who does not, with no error either
way. Fix: `$wf-upgrade` (scaffolded) or re-run `$wf-adopt` (adopted).

**Cost source** — informational, never a WARN: measured cost is a per-developer opt-in.
`wfpy "$WF/scripts/otel-sink.py" status; echo $?` and whether `.forge/runs/.events.jsonl`
holds a `session_start` marker. Report one of:

- `cost: measured (OTel sink up)` — exit 0;
- `cost: measured, sink down` — markers exist, exit 1: the next session restarts it, so only
  sessions since it stopped are unmeasured;
- `cost: estimate only (partial)` — no markers: point at the observability skill's
  "Measured cost" for the five-line user-settings block. Never write that block yourself —
  it goes in the developer's user settings, and Claude Code ignores it at project scope.

**Git policy** — `git config merge.ff` (want `only`), `pull.rebase` (want `true`), and
whether `gates/hooks/commit-msg` is installed in `.git/hooks/`. On FAIL:
`./scripts/setup-git-policy.sh` (or `mise run git-policy` in a generated project).

## Step 3 — `--tests` (opt-in, slower)

Only with the flag: run the plugin's own regression matrices from the plugin root and report
pass/fail counts per suite.

```bash
# ONE list, and it is not this document's. `scripts/check-all.sh` in the wellforge repo is
# the single entry point every release path already takes as a precondition.
<repo>/scripts/check-all.sh --quick
```

Run it from a wellforge CHECKOUT (`--quick` skips the scaffold gates, which need a
toolchain and minutes). It prints a table of every suite and exits non-zero if any is red.

**This command used to carry its own list of suites, and the list drifted** — it was missing
`security-triggers.test.py`, which had been running in CI all along, so `--tests` reported a
clean sweep of a set that was one suite short. A second list of the same thing is a second
thing to forget to update; `check-all.sh` exists so that adding a suite updates the release
gate, the pre-push hook, CI and this command at once.

If the user is NOT in a wellforge checkout, say so plainly — the plugin's suites live in the
repo, not in the installed plugin, so there is nothing to run and that is not a failure.

Rather than trusting this list, check it against what is on disk — a suite that exists and
is never run is worse than no suite, because the green report implies it passed:

```bash
ls <plugin>/hooks/scripts/tests/*.test.sh <plugin>/scripts/tests/*.test.py
```

Report any suite present on disk but absent from the list above as a **WARN** against this
command, not a silent omission. `security-triggers.test.py` was exactly that for a while.

`check-budget.py` (one of the suites `check-all.sh` runs) is worth reporting even when it
passes: it prints what this plugin costs every session in this project (~5,100 estimated
tokens of descriptions, loaded before the user types), and that number is invisible
otherwise. Surface it from the run's output rather than invoking it separately.

These are the same suites CI runs. Running them here answers "is the plugin I have actually
sound", which is otherwise only knowable by pushing. Note in the report that the
stop-verify budget case **skips without coreutils `timeout`** (bare macOS) — a skip is not a
pass.

## Step 4 — Report

One table, `OK` / `WARN` / `FAIL` per check, then:

- **FAILs first**, each with its fix command. No FAILs → say so in one line.
- **WARN** is for "works, but degraded": no `gh` auth (connections will stall), no
  Playwright (designer can't audit the running app), project behind on its template.
- End with the **command index** — what this plugin offers here, grouped: spec flow
  (`spec` → `plan` → `design` → `tasks` → `implement` → `eval` → `done`), orchestration
  (`orchestrate`, `spike`, `promote`), lifecycle (`new`, `upgrade`, `adopt`,
  `extract-template`, `release`), visibility (`status`, `triage`, `doctor`, `retro`,
  `improve-architecture`), interview
  (`grill-me`), output control (`terse`, `terse-compress`). One line each, so `$wf-doctor` doubles as the help the
  plugin otherwise lacks.

  **Build this list from `commands/*.md`, not from the grouping above.** The grouping named
  18 of the 20 commands that shipped — `terse` and `terse-compress` were missing, and a help
  text is the one place an omission is indistinguishable from the feature not existing. If
  the file count and the list disagree, the list is wrong:

  ```bash
  ls <plugin>/commands/*.md | wc -l
  ```

## Hard rules

- **Read-only.** Never install a tool, write a config, run `gh auth login`, or fix a git
  setting. Diagnose and hand the user the command; an agent that silently fixes the
  environment hides the fact that it was broken.
- Never report a check you did not run. If something cannot be checked from here — live MCP
  connections are the standing example — say what you can see (declared) and name the
  command that shows the rest (`/mcp`).
- A skipped test is reported as skipped, never folded into a pass count.
