# Scripts — the CLI, its tests, and the org-ops tooling

## `wellforge` — the CLI

`scripts/wellforge` is the setup/diagnostics tool a teammate installs with Homebrew
(`Formula/wellforge.rb` installs exactly this file). It is the one script here that is NOT
fleet tooling, and the one with a regression suite.

### Releasing it

The CLI has its **own** tag series, `cli-vX.Y.Z` — it is not part of the template's
`vX.Y.Z`. It used to be, which meant a CLI fix could only ship with a template release, and
so CLI fixes did not ship: `scripts/wellforge` drifted 179 insertions past `v0.9.0` while
every brew user ran the old one. Full reasoning in [`docs/VERSIONING.md`](../docs/VERSIONING.md).

```bash
scripts/release-cli.sh patch            # plan only — prints every step, changes nothing
scripts/release-cli.sh patch --execute  # bump, commit, tag, push, sha256, formula, push
```

`WELLFORGE_CLI_VERSION` at the top of `scripts/wellforge` is the single source: it is what
`wellforge version` prints, what the Formula's `test` block asserts, and what CI compares
against the newest `cli-v*` tag. Do not bump it by hand — the constant, the tag and the
Formula's `url`/`version`/`sha256` have to agree, and the sha can only come from the pushed
tag (GitHub generates that tarball; a local `git archive` of the same tree hashes
differently — measured, see the script's header).

### Tests

```bash
scripts/tests/wellforge.test.sh          # ~60s; needs bash, git, jq
```

It drives the **real** script against a temp `HOME`, a temp `PATH` of shim executables
(`brew`, `claude`, `gh`, `docker`, `mise`, `curl`, …) and real git fixtures with a real bare
upstream — same contract as `wellforge-plugin/hooks/scripts/tests/*.test.sh`: no re-stating
of the script's logic, so a rule cannot pass its test and fail in practice. Shims record
their calls, which is how "update must not reinstall a plugin that is already current" can
be asserted at all — that behaviour produces no output, only calls.

**`xfail` cases are deliberate.** They describe behaviour a later change introduces; the
suite does not fail on them, but it DOES fail if one starts passing, because then the marker
is lying. Today: `update` reinstalling an up-to-date plugin, an unknown subcommand exiting 0,
`telegram` picking a group chat over a private one, and `telegram` spinning forever on an
exhausted stdin.

**It is CI-only, and deliberately not wired into `/wellforge:doctor --tests`.** That command
runs from the installed plugin, whose root is `wellforge-plugin/` — it has no `scripts/`, and
a *generated project* has neither. Running it would mean shipping the suite inside the plugin
to test a CLI the plugin does not contain. The suite belongs to this repo and runs in this
repo's CI (`cli` job in `.github/workflows/ci.yml`), alongside
`shellcheck -s bash --severity=warning`.

**Known coverage gap:** CI runs the suite on `ubuntu-latest`, while the CLI targets macOS.
Logic regressions are caught; BSD-vs-GNU behaviour differences (`readlink -f`, `sed -i`) are
not. Run it locally on a Mac before a release — it is the same one command.

## `pilot-evidence.py` — the pilot's evidence collector

Stdlib-only Python that turns the pilot's raw material into the allowlisted JSON in
[`docs/pilot/data/`](../docs/pilot/data/) and checks the record
[`docs/pilot/EVIDENCE.md`](../docs/pilot/EVIDENCE.md) against it. Everything that reaches
GitHub goes through `gh api` with list arguments; the script never sees a token.

| Subcommand | What |
|---|---|
| `runs --repo R --sha S [--workflow REGEX] [--noop-markers]` | every workflow run on a SHA, every attempt its own row; a skipped job counts as green only with the "nothing changed" marker; exit 1 when anything is not green |
| `case --repo R --pr N --case ID --job REGEX --step NAME --log REGEX --mutation TEXT` | a negative gate case: run, job, failing step, the log line that names the defect, whether the check is required; a case that did not go red is a FINDING (needs `--follow-up`) |
| `sessions FILE... --label L` | headless session cost, time and turns; cost is each chain's final cumulative value, never a sum over `--resume` |
| `feature --spec-dir D --tier production\|mvp` | whether a pilot feature is `done` with QE, security and eval meeting the tier |
| `upgrades --repo R --git-dir D --commit C...` | each upgrade commit with the earliest run that followed it |
| `guard --repo R --run ID` | how a `continue-on-error` job reached `release-guard` |
| `lint FILE [--data-dir D]` | EVIDENCE.md has sections US-1 to US-5, the comparison and Known limitations, full run URLs, routed FINDING rows, no placeholders or local paths, and no dollar figure the data files do not hold |

Exit codes: 0 determined and as expected, 1 determined and not as expected (the output is
still complete), 2 could not be determined (a failed `gh`, no runs, a missing field). Tests:
`python3 scripts/tests/pilot-evidence.test.py` (a fake `gh` first on `PATH`; no network).

## `harness-contract.py` — the harness capability declarations

Stdlib-only Python over `adapters/contract/` (the [harness capability
contract](../adapters/contract/CONTRACT.md)): one declaration per harness says, per capability,
what the tool does, and where that was read.

| Subcommand | What |
|---|---|
| `validate` | every declaration against the schema and its file name; every `file` reference (its quote must occur in the cited lines) and every evidence path |
| `refs [--fix]` | only the references; `--fix` relocates one whose lines moved when its quote occurs exactly once, and a second run changes nothing |
| `matrix --write\|--check` | renders `docs/HARNESS-CAPABILITIES.md` and the capability block in each adapter README; `--check` fails on any difference and on a README per-hook row that contradicts its declaration |
| `sync` | `matrix --write` then `refs --fix` until a round changes nothing (at most 3), then `validate`: the one command to run after editing a declaration or a README line it quotes |

All accept `--root DIR` before the subcommand. Exit 0 ok, 1 invalid or drift, 2 usage. Tests:
`python3 scripts/tests/harness-contract.test.py` and
`uv run --with pyyaml python scripts/tests/harness-matrix.test.py`; both run in CI and
`check-all.sh`.

## CI-only: the protected runtime installation (Linux)

The forgesched scenarios run WF-008A's real controllers, whose first-stage path rule refuses any ancestor that is not root-owned,
group/other-writable or carries an ACL. A GitHub-hosted runner's checkout (`/home/runner/work`, an ACL on `/home`) and `/opt`
(group-writable) fail it, and no permission there is changed. So the runtime is **staged once**, then verified, then executed:

| Script | What |
|---|---|
| `stage-wellforge-runtime.sh` | copies the interpreter to `/usr/lib/wf-node-python` and the runtime (`wellforge-plugin` without its tests, `adapters/runtime`, `adapters/worker-image`, a pinned pyyaml) to `/usr/lib/wellforge`: root:root, go-w, ACLs stripped on the copy only, bytecode compiled by root, plus the `/etc/wellforge/product_uuid` host identity. `sudo` for the copy only; refuses root and refuses anything but an ephemeral CI runner (`GITHUB_ACTIONS=true`, or `WF_ALLOW_PRIVILEGED_STAGING=1` on a disposable machine) |
| `check-interpreter-closure.py` | read-only verification of the whole installation (every entry, resolved symlink, ancestor, owner, mode, ACL, `ldd` closure, every imported module under `-I -S`, nothing resolving into the checkout), then WF-008A's `forge-worker.py check` from the staged path |

The scenarios then run with `WF_RUNTIME_ROOT=/usr/lib/wellforge` and `WF_NODE_PYTHON=...`: every process they start imports from the
staged tree, and the harness fails if any module resolves back into the checkout. Unset (a developer machine), they run from the checkout as before.

## Org-ops scripts

Fleet-level tooling — run from a checkout of this repo (they read its `vX.Y.Z` tags to know the
latest template release). Both need an authenticated `gh` CLI and `jq`.

| Script | What |
|---|---|
| `fleet-status.sh <org>` | table of every WellForge-generated repo in an org and its template version vs latest |
| `fleet-triage.sh <org>` | the **fleet heartbeat**'s data step — template drift **and** gate health per repo, grouped by what needs attention, with a one-line summary |

Both accept `--repo-list <file>` (one `owner/repo` per line) to skip the org-wide code search
(which needs a broad search scope) and check an explicit list instead.

```bash
scripts/fleet-triage.sh my-org
scripts/fleet-triage.sh my-org --repo-list fleet.txt
```

## Fleet heartbeat (scheduled)

The **fleet heartbeat** (loop-engineering automations — see the `heartbeat` skill) runs
`fleet-triage.sh` on a cadence and posts the report so a human notices drifted or failing
projects without checking by hand. It is **agentic** (a Claude Code routine) because the triage
report is meant to be read and acted on, not just dumped.

Wire it with the `schedule` skill (a Claude Code routine) — sketch:

- **Cadence:** weekly (matches the per-project heartbeat default). Don't go tighter than the
  fleet actually changes.
- **Job:** run `scripts/fleet-triage.sh <org>`; if the summary shows anything ⬆/✗, post the
  report to **one rolling "fleet health" issue** (or Slack) — update it in place, don't open a
  new issue each week (the dedup rule).
- **Surface, never auto-ship:** the routine reports only. It never runs `/wellforge:upgrade`,
  never merges, never touches a downstream repo. A human reads the report and decides.
- **Auth (headless):** a scheduled/cron run has no interactive github MCP — authenticate `gh`
  with a `GITHUB_TOKEN` that can read the org's repos and their Actions runs, and post via
  `gh issue`. See the `connections` skill for token scope.
- **Cost bound:** the data step is plain `gh`/`jq` (no tokens); keep any agent summarization on a
  cheap model, and it's read-only so there's no escalation. Record the run per the
  `observability` skill (`command: heartbeat`) if run as an agent.

Not shipped as a live cron — scheduling is your org's infrastructure. This provides the runnable
data step and the recipe; enable it once the Phase 7 pilot shows the fleet is worth watching.
