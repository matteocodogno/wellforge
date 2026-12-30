"""Ship the deterministic layer into an adapter's output, and repoint the prompts at it.

THE GAP THIS CLOSES
Seven generated prompts — status, done, triage, promote, implement, orchestrate, doctor —
plus the quality-gates and rigor-tiers skills tell the reader to run `forge-state.py`,
`run-report.py` and `security-triggers.py`, and to consult `config/rigor-budgets.yml` and
`config/security-triggers.yml`. Neither generator copied any of them, so every one of those
instructions pointed at a file that did not exist in the output. Nothing noticed, because
`smoke-test.py` inventoried commands, agents and skills — not the paths those artifacts
reference.

The prompts also carried the Claude-specific root resolution, which reads
`~/.claude/plugins/installed_plugins.json`. In a Copilot or OpenCode checkout that file is
absent or belongs to an unrelated install, so the fallback silently pointed `$WF` at
`<cwd>/wellforge-plugin` — a directory that does not exist in a generated project either.

So: copy the scripts and configs under a tool-specific root, and replace the resolution
preamble with a plain assignment to that root. `$WF` keeps its name, so the body of every
prompt is unchanged and the two trees stay easy to diff.
"""
import os
import re
import shutil

# The scripts a generated prompt may invoke. check-docs/check-routing/check-budget are
# repo-maintenance tools for THIS repository and are deliberately not shipped: a generated
# project has no plugin README to check against, and shipping them would invite someone to
# run a guard that cannot pass.
#
# otel-sink.py is the Claude Code OTel receiver: the doctor asks it `status`, and in a tool
# whose agent exports no Claude Code telemetry that answer is simply "estimate only".
SCRIPTS = ("forge-state.py", "run-report.py", "security-triggers.py",
           "migrate-ids.py",  # imports forge-state.py from its own directory
           "otel-sink.py",
           "slop-check.py",  # the designer's audit and frontend-dev's re-check (ui-slop gate)
           "mutation-report.py",  # surviving mutants → QE and the evaluator (mutation gate)
           "run-mutation.sh",     # QE runs Stryker in-session with it
           # WF-006: the workflow validator/compiler. It loads schema_subset.py and forge-state.py
           # from its own directory. `validate` exits 3 (incomplete) in an adapter layout because
           # agents/ is not shipped, so it never reports success there.
           "workflow.py", "schema_subset.py",
           # WF-007: the run-state CLI. It imports the `forgerun` package (PACKAGES) from its own
           # directory, so the two ship together.
           "forge-run.py",
           # WF-008: the worker-isolation CLI. It imports the `forgeworker` package (PACKAGES) from
           # its own directory, so the two ship together.
           "forge-worker.py",
           # WF-024: per-task context packs (imports forge-state.py from its own directory).
           "context-pack.py",
           # WF-024 US-6: the native profile's gate (imports forge-state.py and run-report.py
           # from its own directory; reads config/verification-commands.yml and config/gates/).
           "native-gate.py")

# Python packages under scripts/, copied as directory trees (only *.py; no __pycache__).
PACKAGES = ("forgerun", "forgeworker")

# Plugin-root files the prompts cite as $WF/<name>.
ROOT_FILES = ("PLUGIN-MIGRATIONS.md",)

# Configs the prompts and skills cite by path.
CONFIGS = ("security-triggers.yml", "rigor-budgets.yml", "model-pricing.yml",
           "spec-frontmatter.schema.json", "slop-signs.yml",
           # WF-024: forge-state.py reads both; without them evidence reuse stays off and
           # risk derivation reports `policy: null` (fail-safe, but not the same behaviour).
           "evidence-policy.yml", "risk-policy.yml",
           # WF-006: the tier pipelines as data and their compiled, hashed execution plans.
           # Subdirectory entries are allowed: ship() creates the parent directory.
           "workflows/workflow-0.1.schema.json", "workflows/plan-0.1.schema.json",
           "workflows/catalogue.json", "workflows/spike.json", "workflows/mvp.json",
           "workflows/production.json",
           "workflows/compiled/spike.plan.json", "workflows/compiled/mvp.plan.json",
           "workflows/compiled/production.plan.json",
           # WF-024 US-6: the native profile — its definitions (forge-state reads the mandatory
           # checks from them), their compiled plans, how each check runs locally, and the gate
           # configs those commands use (byte copies of gates/configs, synced by workflow-sync).
           "workflows/native/mvp.json", "workflows/native/production.json",
           "workflows/compiled/native/mvp.plan.json", "workflows/compiled/native/production.plan.json",
           "verification-commands.yml", "gates/betterleaks.toml", "gates/semgrep/wellforge.yml")

# The Claude-only preamble, as commands/*.md carry it. Matched loosely (the comment wording
# changes more often than the code) but anchored on both assignments, so a partial match
# cannot leave half a preamble behind.
_PREAMBLE = re.compile(
    r"(?:^[ \t]*#[^\n]*\n)*"                       # leading comment block
    r"^[ \t]*WF=\$\(python3 -c[^\n]*\n"            # the installed_plugins.json lookup
    r"(?:^[ \t]*#[^\n]*\n)*"                       # its explanatory comment
    r"^[ \t]*\[ -n \"\$WF\" \] \|\| WF=[^\n]*\n",  # the checkout fallback
    re.M)


def repoint(text, root_expr, tool):
    """Replace the Claude plugin-root resolution with `root_expr`.

    Returns (text, n) so a caller can assert that a prompt which references $WF actually
    had its preamble rewritten — a silent no-op here would ship a prompt that resolves the
    root the Claude way in a tool that has no Claude install.
    """
    replacement = (
        f"# The deterministic layer ships INSIDE this repository for {tool}; there is no\n"
        f"# plugin install to resolve. `wf-doctor` checks that python3 + pyyaml (or uv) can\n"
        f"# run it.\n"
        f"WF={root_expr}\n")
    text, n = _PREAMBLE.subn(lambda _m: replacement, text)
    return text, n


def needs_repoint(text):
    """Does this body reference the deterministic layer at all?"""
    return "$WF/" in text or "wfpy " in text


# Shipped ONLY where the guards are shell hooks reading JSON with jq (Codex). It finds the hook
# scripts at `<its dir>/../hooks/scripts`, which is `.codex/wellforge/hooks/scripts` once it
# sits in `.codex/wellforge/scripts/` — no option, no edit, a byte copy like the rest.
PREFLIGHT = "guard-preflight.sh"

NOT_APPLICABLE = ("guard preflight: not applicable — this adapter's guards are not shell "
                  "hooks reading JSON with jq")

# The doctor's preflight section as the Claude plugin writes it: a lead-in, the two commands,
# the verdict wording and the "unavailable" fallback; then the paragraph on what unattended means.
_PF_RUN = re.compile(
    r"Run the preflight twice, once for.*?never report a verdict you did not run\.\n", re.S)
_PF_ALL = re.compile(
    r"\*\*Guard preflight and the unattended verdict\*\* ⟨plugin⟩.*?not \"a tool is missing\"\.\n",
    re.S)


def adapt_doctor(body, tool, root_expr=None):
    """Rewrite the doctor's guard-preflight section for an adapter. Returns (body, n).

    Codex: run the shipped preflight from $WF (report mode, then --unattended) and print the
    verdict. Everything else: say it does not apply, instead of 'preflight unavailable'."""
    if tool == "Codex":
        text = (
            "Run the preflight twice, once for the table and once for the verdict a launcher would\n"
            "get, and report both outputs verbatim:\n\n"
            "```bash\n"
            f"WF={root_expr}\n"
            "# report mode: one OK/WARN/FAIL line per prerequisite, never fails the command\n"
            'bash "$WF/scripts/guard-preflight.sh"\n'
            "# the verdict an unattended launch (codex exec, CI) would get; exit 1 = refused\n"
            'bash "$WF/scripts/guard-preflight.sh" --unattended; echo "exit $?"\n'
            "```\n\n"
            "On Codex it asks the Codex runtime (`codex app-server`, through\n"
            "`$WF/scripts/codex-hooks.py`) which WellForge hooks it would run here, and checks those:\n"
            "the plugin's own when they are enabled and trusted, else the project's (`$wf-setup\n"
            "--hooks`) when the project and its hooks are trusted. The `hook delivery` line names\n"
            "the source. A FAIL there means no trusted, enabled copy of that guard runs in this\n"
            "project, or the runtime could not be asked: report it as a broken guard, with its fix.\n"
            "In a WellForge project the `done gate` line checks that the delivered post-spec-guard\n"
            "can run a verified `forge-state.py`.\n\n"
            "Then say the verdict in one sentence, in these words: **\"an unattended launch on this\n"
            "machine would be allowed\"** (exit 0, every security prerequisite met) or **\"would be\n"
            "refused, because <the FAIL lines>\"** (exit 1). `WELLFORGE_ALLOW_DEGRADED=1` in the\n"
            "environment turns a refusal into `ALLOW (override)` with a warning: report that as a\n"
            "WARN against the machine, never as healthy. If `$WF/scripts/guard-preflight.sh` does\n"
            "not exist, say \"preflight unavailable here\" — never report a verdict you did not run.\n")
        return _PF_RUN.subn(lambda _m: text, body)
    text = ("**Guard preflight** — " + NOT_APPLICABLE + ". Print that line verbatim\n"
            "and do not run a preflight.\n")
    return _PF_ALL.subn(lambda _m: text, body)


def ship(plugin, out, root_rel, extra_scripts=()):
    """Copy scripts/ and config/ into <out>/<root_rel>/. Returns the list of written paths."""
    written = []
    for kind, names in (("scripts", SCRIPTS + tuple(extra_scripts)), ("config", CONFIGS)):
        src_dir = os.path.join(plugin, kind)
        dst_dir = os.path.join(out, root_rel, kind)
        os.makedirs(dst_dir, exist_ok=True)
        for name in names:
            src = os.path.join(src_dir, name)
            if not os.path.exists(src):
                continue
            dst = os.path.join(dst_dir, name)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
            if name.endswith((".py", ".sh")):
                os.chmod(dst, 0o755)
            written.append(os.path.join(root_rel, kind, name))

    # Packages: byte copies of the .py files, same permission rule as scripts. A stray
    # __pycache__ or non-.py file in the source tree never reaches the output.
    for pkg in PACKAGES:
        src_pkg = os.path.join(plugin, "scripts", pkg)
        if not os.path.isdir(src_pkg):
            continue
        for d, dirs, files in os.walk(src_pkg):
            dirs[:] = sorted(x for x in dirs if x != "__pycache__")
            for name in sorted(files):
                if not name.endswith(".py"):
                    continue
                src = os.path.join(d, name)
                rel = os.path.relpath(src, os.path.join(plugin, "scripts"))
                dst = os.path.join(out, root_rel, "scripts", rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(src, dst)
                os.chmod(dst, 0o755)
                written.append(os.path.join(root_rel, "scripts", rel))

    # The plugin's own migration notes, read by upgrade/doctor as $WF/PLUGIN-MIGRATIONS.md.
    # They ship with the code they describe, so a project with no wellforge checkout can
    # still read every entry up to the version it runs.
    for name in ROOT_FILES:
        src = os.path.join(plugin, name)
        if os.path.exists(src):
            os.makedirs(os.path.join(out, root_rel), exist_ok=True)
            shutil.copyfile(src, os.path.join(out, root_rel, name))
            written.append(os.path.join(root_rel, name))

    # forge-state.py imports run-report.py by path from its own directory, so the two must
    # land together — they do, but say so where someone might prune the list.
    # A package is one row (its directory), not one row per module.
    pkg_dirs = tuple(os.path.join(root_rel, "scripts", pkg) + os.sep for pkg in PACKAGES)
    rows = [p for p in written if not p.startswith(pkg_dirs)]
    rows += [d.rstrip(os.sep) + "/" for d in pkg_dirs if any(w.startswith(d) for w in written)]
    readme = os.path.join(out, root_rel, "README.md")
    os.makedirs(os.path.dirname(readme), exist_ok=True)
    with open(readme, "w", encoding="utf-8") as f:
        f.write(f"""# WellForge deterministic layer ({tool_of(root_rel)})

Generated — do not edit by hand. Regenerate with `adapters/{tool_of(root_rel)}/generate.py`.

These are byte copies of `wellforge-plugin/scripts/` and `wellforge-plugin/config/` from the
WellForge plugin. The generated prompts invoke them as `$WF/scripts/<name>`, where `$WF` is
this directory.

| File | Used by |
|---|---|
{os.linesep.join(f"| `{p.split('/', 1)[1]}` | generated prompts and skills |" for p in rows)}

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
""")
    written.append(os.path.join(root_rel, "README.md"))
    return written


def tool_of(root_rel):
    if root_rel.startswith(".github"):
        return "copilot"
    if root_rel.startswith(".codex"):
        return "codex"
    return "opencode"
