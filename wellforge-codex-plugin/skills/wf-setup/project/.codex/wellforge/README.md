# WellForge deterministic layer (codex)

Generated — do not edit by hand. Regenerate with `adapters/codex/generate.py`.

These are byte copies of `wellforge-plugin/scripts/` and `wellforge-plugin/config/` from the
WellForge plugin. The generated prompts invoke them as `$WF/scripts/<name>`, where `$WF` is
this directory.

| File | Used by |
|---|---|
| `wellforge/scripts/forge-state.py` | generated prompts and skills |
| `wellforge/scripts/run-report.py` | generated prompts and skills |
| `wellforge/scripts/security-triggers.py` | generated prompts and skills |
| `wellforge/scripts/migrate-ids.py` | generated prompts and skills |
| `wellforge/scripts/otel-sink.py` | generated prompts and skills |
| `wellforge/scripts/slop-check.py` | generated prompts and skills |
| `wellforge/scripts/mutation-report.py` | generated prompts and skills |
| `wellforge/scripts/run-mutation.sh` | generated prompts and skills |
| `wellforge/scripts/workflow.py` | generated prompts and skills |
| `wellforge/scripts/schema_subset.py` | generated prompts and skills |
| `wellforge/scripts/forge-run.py` | generated prompts and skills |
| `wellforge/scripts/forge-worker.py` | generated prompts and skills |
| `wellforge/scripts/context-pack.py` | generated prompts and skills |
| `wellforge/scripts/native-gate.py` | generated prompts and skills |
| `wellforge/scripts/guard-preflight.sh` | generated prompts and skills |
| `wellforge/config/security-triggers.yml` | generated prompts and skills |
| `wellforge/config/rigor-budgets.yml` | generated prompts and skills |
| `wellforge/config/model-pricing.yml` | generated prompts and skills |
| `wellforge/config/spec-frontmatter.schema.json` | generated prompts and skills |
| `wellforge/config/slop-signs.yml` | generated prompts and skills |
| `wellforge/config/evidence-policy.yml` | generated prompts and skills |
| `wellforge/config/risk-policy.yml` | generated prompts and skills |
| `wellforge/config/workflows/workflow-0.1.schema.json` | generated prompts and skills |
| `wellforge/config/workflows/plan-0.1.schema.json` | generated prompts and skills |
| `wellforge/config/workflows/catalogue.json` | generated prompts and skills |
| `wellforge/config/workflows/spike.json` | generated prompts and skills |
| `wellforge/config/workflows/mvp.json` | generated prompts and skills |
| `wellforge/config/workflows/production.json` | generated prompts and skills |
| `wellforge/config/workflows/compiled/spike.plan.json` | generated prompts and skills |
| `wellforge/config/workflows/compiled/mvp.plan.json` | generated prompts and skills |
| `wellforge/config/workflows/compiled/production.plan.json` | generated prompts and skills |
| `wellforge/config/workflows/native/mvp.json` | generated prompts and skills |
| `wellforge/config/workflows/native/production.json` | generated prompts and skills |
| `wellforge/config/workflows/compiled/native/mvp.plan.json` | generated prompts and skills |
| `wellforge/config/workflows/compiled/native/production.plan.json` | generated prompts and skills |
| `wellforge/config/verification-commands.yml` | generated prompts and skills |
| `wellforge/config/gates/betterleaks.toml` | generated prompts and skills |
| `wellforge/config/gates/semgrep/wellforge.yml` | generated prompts and skills |
| `wellforge/PLUGIN-MIGRATIONS.md` | generated prompts and skills |
| `wellforge/scripts/forgerun/` | generated prompts and skills |
| `wellforge/scripts/forgeworker/` | generated prompts and skills |

`forge-state.py` loads `run-report.py` from this same directory at runtime — they are one
unit, so do not prune either.

`forge-run.py` (the run-state CLI) imports the `forgerun/` package from this same directory; it
needs a Python whose linked SQLite is >= 3.51.3 (`forge-run.py doctor` says whether it is). Its
store is `<git-common-dir>/wellforge/run-state/runstate.sqlite3`: a private (0700) directory inside
`.git`, shared by every worktree and never committed.

`forge-worker.py` (the worker-isolation CLI) imports the `forgeworker/` package from this same
directory. It is meant to run from a protected installation under `-I -S` with an empty environment;
its first stage refuses (exit 3, `closure_unverified`) when the interpreter or these directories are
not root-owned and not group/other-writable, and that refusal is not a fault of the copy.

`native-gate.py` (the native profile's prepare / record-review / verify) loads `forge-state.py` and
`run-report.py` from here and runs checks with `config/verification-commands.yml` and
`config/gates/`. It never installs a tool: a missing one is reported as blocked.

`workflow.py` loads `schema_subset.py` and `forge-state.py` from here. Its `validate` exits 3
(incomplete) here, because `agents/` is not shipped, so it never compiles; the compiled plans under
`config/workflows/compiled/` are the execution-ready artifacts.

Requires `python3` with `pyyaml`, or `uv` (the prompts fall back to
`uv run --with pyyaml python`). `/wf-doctor` checks this.
