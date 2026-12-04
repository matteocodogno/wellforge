#!/usr/bin/env python3
"""Generate a GitHub Copilot adapter (.github/ + .vscode/mcp.json) from the Claude Code plugin.

  generate.py --plugin <wellforge-plugin> --out <project-dir> [--provider anthropic]

Reads the plugin's agents/commands/skills + config/model-{routing,tiers}.yml and emits
Copilot-native files for VS Code. Option (b): the Claude Code plugin stays the source of
truth; this projects it onto Copilot's customization surface. The Claude→Copilot mapping:

  commands/*.md            -> .github/prompts/wf-*.prompt.md      (slash: /wf-spec)
  agents/*.md              -> .github/chatmodes/wf-*.chatmode.md  (mode picker: wf-architect)
  stack skills/*/SKILL.md  -> .github/instructions/wf-*.instructions.md  (applyTo: glob)
  workflow skills          -> .github/copilot-instructions.md (thin) + inlined into prompts
  .mcp.json                -> .vscode/mcp.json
  hooks                    -> lefthook.yml (git-hook fallback) — Copilot has no hook runtime

Copilot has NO hook runtime and NO parallel subagent dispatch, so enforcement leans on the
CI quality gates + a generated lefthook.yml, and orchestration degrades to a single-session
"wear each hat" chat mode. See adapters/copilot/README.md for the honest support-tier table.

Run via: uv run --with pyyaml python adapters/copilot/generate.py ...
"""
import argparse
import glob
import json
import os
import re
import shutil
import sys
import textwrap
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runtime"))
from wellforge_harness import contract as harness_contract  # noqa: E402  — the capability declarations
import canonical  # noqa: E402  — adapters/canonical.py, the one list of agents and commands
import deterministic  # noqa: E402  — adapters/deterministic.py, shared with the other adapter
import sys

try:
    import yaml
except ImportError:
    sys.exit("needs pyyaml (uv run --with pyyaml)")


# Claude tool name -> Copilot built-in chat tools. Agents with NO `tools:` list get the full
# agentic set. MCP tools (e.g. playwright for designer/QE) are NOT enumerated here — they
# become available once .vscode/mcp.json is generated (step 5) and enabled in the mode.
_TOOL2COPILOT = {"read": ["codebase", "search", "usages"], "grep": ["search"],
                 "glob": ["search"], "write": ["editFiles"], "edit": ["editFiles"],
                 "bash": ["runCommands", "runTasks"], "webfetch": ["fetch"],
                 "websearch": ["fetch"]}
_ALL_COPILOT = ["codebase", "search", "usages", "editFiles", "runCommands", "runTasks",
                "runTests", "findTestFiles", "problems", "changes", "fetch", "githubRepo"]

# Skills that map to file paths -> a glob-scoped `.instructions.md` that auto-applies only
# when matching files are in context (Copilot has no on-demand skill loading, so scoping is
# how we avoid always-on bloat). `applyTo` takes a comma-separated glob list. Skills NOT here
# (connections, heartbeat, template-extraction, visual-companion, frontend-design,
# systematic-debugging, worktree-isolation) are command-scoped: copied
# to the library and referenced by their prompt, never auto-applied.
_SKILL_APPLY = {
    "react-ts-vite":       "**/*.tsx,**/*.jsx,**/*.css",
    "kotlin-springboot":   "**/*.kt,**/*.kts",
    "springboot-scaffold": "**/*.kt,**/*.kts,**/pom.xml",
    "hono-ts-backend":     "**/*.ts",
    "rust-axum":           "**/*.rs,**/Cargo.toml",
    "python-django":       "**/*.py,**/pyproject.toml",
    "go-service":          "**/*.go,**/go.mod",
    "pulumi-gcp-ts":       "**/Pulumi*.yaml,**/index.ts,**/*.pulumi.ts",
    "mise":                "**/mise.toml,**/.mise.toml,**/mise.*.toml",
    "spec-driven":         "specs/**",
    "rigor-tiers":         "specs/**,.forge/**",
    "observability":       ".forge/**",
}


def split_frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        return {}, text
    return yaml.safe_load(m.group(1)) or {}, m.group(2)


_AGENT_NAMES = []   # set in main(); lowercase agent ids (== filenames)


def translate(s):
    """Map Claude Code refs to the namespaced Copilot adapter:
       /wellforge:x -> /wf-x        (slash commands -> prompt files)
       wellforge:<agent> -> wf-<agent>   (namespaced dispatch refs)
       `<agent>` -> `wf-<agent>`    (any still-bare BACKTICK'd agent ref)
    NOTE: the `$ARGUMENTS` -> `${input:args}` substitution is prompt-file-only and lives in
    gen_prompts, not here — chat modes and instructions take no arguments."""
    s = s.replace("/wellforge:", "/wf-").replace("wellforge:", "wf-")
    bt = chr(96)
    for name in sorted(_AGENT_NAMES, key=len, reverse=True):   # longest first
        s = s.replace(f"{bt}{name}{bt}", f"{bt}wf-{name}{bt}")
    return s


_SKILL_NAMES = []   # set in main(); skill directory names

_LINK = re.compile(r"\]\((?!https?://|mailto:|#)([^)\s]+)\)")


def relink(s, skill=None):
    """Re-point relative links that break because the file is RELOCATED.

    The plugin's links are correct *in the plugin tree*. Copilot's layout is a different
    tree: skills land in `.github/wf-skills/<name>/`, while prompts, chat modes and
    instruction pointers all land one level under `.github/`. So `../skills/x/SKILL.md`
    (correct from `commands/`) resolves to `.github/skills/x/SKILL.md` — nothing.

    `skill` names the source skill when the text was lifted OUT of `skills/<skill>/`
    (the instruction pointers), whose sibling and own-subdir links move too.

    Two such links shipped broken until adapters/smoke-test.py (assertion b) found them.
    """
    def fix(m):
        t = m.group(1)
        if t.startswith("../skills/"):
            return "](../wf-skills/" + t[len("../skills/"):] + ")"
        # A link to a COMMAND. In the plugin a skill reaches one as `../../commands/x.md`;
        # here commands are prompt files one level under `.github/`, so from
        # `.github/wf-skills/<name>/` that is `../../prompts/wf-x.prompt.md`.
        m2 = re.match(r"^\.\./\.\./commands/([a-z0-9-]+)\.md$", t)
        if m2:
            return f"](../../prompts/wf-{m2.group(1)}.prompt.md)"
        if skill:
            for other in _SKILL_NAMES:
                if t.startswith(f"../{other}/"):
                    return f"](../wf-skills/{other}/" + t[len(f"../{other}/"):] + ")"
            for own in ("references/", "scripts/", "./references/", "./scripts/"):
                if t.startswith(own):
                    return f"](../wf-skills/{skill}/" + t.lstrip("./") + ")"
        return m.group(0)
    return _LINK.sub(fix, s)


# ── emit stage (Copilot-native) ─────────────────────────────────────────────────────────
# Implemented incrementally per docs/plans/PLAN-copilot-adapter.md build order. Each returns a
# count for the summary line. Stubs below are filled in by the noted step.

def gen_prompts(plugin, out):
    """commands/*.md -> .github/prompts/wf-*.prompt.md.

    Copilot prompt files are invoked as `/wf-<name>` in chat. `mode: agent` — these are
    multi-step workflow commands that read/write files and run tools. The Claude `$ARGUMENTS`
    placeholder becomes Copilot's `${input:args}` variable, seeded with the command's
    `argument-hint` as the input-box placeholder. Commands carry NO `model:` — they run in
    the user's current session/model, not a routed agent (parity with the OpenCode adapter).

    Frontmatter is regex-scraped, not YAML-parsed: `argument-hint` values contain
    `[brackets]`, `|`, and dashes that aren't strict YAML (same reason as OpenCode's
    gen_commands).
    """
    d = os.path.join(out, ".github", "prompts")
    os.makedirs(d, exist_ok=True)
    n = 0
    for fp in sorted(glob.glob(os.path.join(plugin, "commands", "*.md"))):
        text = open(fp).read()
        mm = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
        fm_text, body = (mm.group(1), mm.group(2)) if mm else ("", text)
        name = os.path.splitext(os.path.basename(fp))[0]
        dm = re.search(r"^description:\s*(.+)$", fm_text, re.M)
        desc = translate(" ".join(dm.group(1).split())) if dm else name
        hm = re.search(r"^argument-hint:\s*(.+)$", fm_text, re.M)
        # placeholder text runs to the closing `}`; strip braces so it can't break the var
        hint = " ".join(hm.group(1).split()).replace("{", "").replace("}", "") if hm else ""
        arg_var = f"${{input:args:{hint}}}" if hint else "${input:args}"
        body = relink(translate(body)).replace("$ARGUMENTS", arg_var)
        # Repoint the deterministic layer at the shipped copy. Left alone, the body carries
        # Claude's plugin-root lookup (~/.claude/plugins/installed_plugins.json), which in a
        # Copilot checkout resolves to nothing and falls back to a directory that is not
        # there — so every forge-state/run-report call in the prompt failed silently.
        if name == "doctor":
            body, k = deterministic.adapt_doctor(body, "Copilot")
            if not k:
                raise SystemExit("wf-doctor: the guard-preflight section was not found to "
                                 "rewrite — fix adapt_doctor in adapters/deterministic.py")
        if deterministic.needs_repoint(body):
            body, k = deterministic.repoint(
                body, '"$(git rev-parse --show-toplevel)/.github/wf-skills"', "Copilot")
            if not k:
                raise SystemExit(
                    f"wf-{name}: references $WF but no plugin-root preamble was found to "
                    f"rewrite — the prompt would resolve the root the Claude way. Fix the "
                    f"preamble in commands/{name}.md or the matcher in adapters/deterministic.py")
        fm = yaml.safe_dump({"mode": "agent", "description": desc},
                            sort_keys=False, allow_unicode=True, width=4096).strip()
        with open(os.path.join(d, f"wf-{name}.prompt.md"), "w") as f:
            f.write("---\n" + fm + "\n---\n" + body)
        n += 1
    return n


def tools_for(tools, disallowed=None):
    """Map a Claude agent's tool access to a Copilot chat-mode `tools` allowlist.

    `tools` = the Claude allowlist (None → full agentic set). `disallowed` = a Claude
    deny-list. A disallowed tool's Copilot tool is dropped ONLY when no still-allowed Claude
    tool also maps to it — Copilot's `editFiles` covers both Claude `Write` and `Edit`, so
    denying `Edit` must not strip `Write` (designer keeps `editFiles`, relying on its prompt).
    Un-representable denials are noted on stderr, never silently dropped.
    """
    disallowed = {t.lower() for t in (disallowed or [])}
    if not tools:
        selected = list(_ALL_COPILOT)
        available = set(_TOOL2COPILOT)
    else:
        available = {t.lower() for t in tools}
        selected = []
        for t in tools:
            for ct in _TOOL2COPILOT.get(t.lower(), []):
                if ct not in selected:
                    selected.append(ct)
    for t in disallowed:
        for ct in _TOOL2COPILOT.get(t, []):
            still_needs = any(ct in _TOOL2COPILOT.get(a, []) for a in available
                              if a != t and a not in disallowed)
            if still_needs:
                print(f"note: Copilot can't deny '{t}' here — tool '{ct}' is shared with "
                      f"another allowed tool (e.g. Write); relying on the chat-mode prompt",
                      file=sys.stderr)
            elif ct in selected:
                selected.remove(ct)
    return selected


def gen_chatmodes(plugin, out, models):
    """agents/*.md -> .github/chatmodes/wf-*.chatmode.md.

    Each Claude subagent becomes a Copilot custom chat mode (mode picker: `wf-architect`),
    carrying its persona (body), a routed `model` (routing tier × the copilot provider), and
    a `tools` allowlist mapped from the Claude `tools:`/`disallowedTools:`. Copilot cannot
    spawn/parallelise subagents, so orchestration bodies degrade to single-session guidance —
    the honest gap documented in the README.
    """
    d = os.path.join(out, ".github", "chatmodes")
    os.makedirs(d, exist_ok=True)
    n = 0
    for name in canonical.agents(plugin):
        fm, body = split_frontmatter(open(os.path.join(plugin, "agents", f"{name}.md")).read())
        desc = translate(" ".join((fm.get("description") or "").split()))
        mode_fm = {"description": desc,
                   "model": models.get(name, models["_default"]),
                   "tools": tools_for(fm.get("tools"), fm.get("disallowedTools"))}
        with open(os.path.join(d, f"wf-{name}.chatmode.md"), "w") as f:
            f.write("---\n" + yaml.safe_dump(mode_fm, sort_keys=False, allow_unicode=True,
                                             width=4096).strip() + "\n---\n" + relink(translate(body)))
        n += 1
    return n


_ROOT_INSTRUCTIONS_TEMPLATE = """\
# WellForge — repository AI guide (GitHub Copilot)

This repo uses the **WellForge** spec-driven workflow. Copilot is set up with matching
prompts, chat modes, and instructions generated from the WellForge plugin.

## Workflow
Idea → `/wf-spec` → `/wf-plan` → (`/wf-design` for UI) → `/wf-tasks` → `/wf-implement`, then
verify with QE and `/wf-done`. `/wf-orchestrate` runs the whole flow; `/wf-spike` is the fast
lane for throwaway prototypes. All commands live in `.github/prompts/` (invoke as `/wf-*`).

## Roles (chat modes)
{roles}
NOTE: Copilot runs ONE chat mode at a time — it cannot spawn parallel subagents, so
orchestration is sequential (switch modes yourself as the flow progresses).

## Stack conventions
Stack + workflow guidance auto-applies by file type via
`.github/instructions/*.instructions.md` (e.g. editing `*.kt` loads the Spring Boot Kotlin
conventions). The full skills — with their `references/` deep-dives — live in
`.github/wf-skills/<name>/`; open the relevant `SKILL.md` before non-trivial work.

## Quality floor (all work, non-negotiable)
No secrets/credentials in code; dependency audit on critical CVEs; lint + type-check + tests
must pass before "done". Gates run in CI (`.github/workflows/`) and locally via the generated
git hooks (`lefthook.yml`). Never weaken a gate to make code pass.

## Debugging (all work, non-negotiable)
No fix without a stated root cause — "X is the root cause because Y" before you edit. One
change at a time; never silence a symptom with a raised timeout, a retry, a skipped test, or
a lowered threshold. Count fix attempts: after 3 failures on the same symptom, stop and
question the design instead of trying a fourth. Before concluding "pre-existing breakage",
check the environment: does it reproduce on the main tree, and did the config the failing
path reads actually resolve? Env resolves to *nothing* more often than it errors, and the
failure then surfaces deep in app code looking exactly like a bug — that is an environment
fault, reported as one, never fixed with a default or a guard. Full process:
`.github/wf-skills/systematic-debugging/SKILL.md`.

## Domain language
If `.claude/context/glossary.md` exists, its terms are binding: use them in specs, plans,
type names, endpoints and tests, and never a synonym it lists under "Avoid". A concept it
has no word for is something to raise with the human, not a name to coin. Before adding a
term, test its definition against concrete edge cases (when does it start and stop being
one, are two look-alikes the same, zero or two where one was assumed, it changes later, it
exists without its usual partner). Format and rules: `.github/wf-skills/domain-modeling/SKILL.md`.

## Grilling (only when asked)
When the human asks to be grilled on an idea, spec or plan: read the repo first and never
ask what it already answers, then ask ONE question at a time — the decision others depend
on first — each with your recommended answer and why. Stop when no remaining question would
change the artifact, or the moment they say stop. End with a decision ledger that keeps
what they decided apart from what they delegated to you. It approves nothing. Full rules:
`.github/wf-skills/grilling/SKILL.md`.

## Test-first (when implementing)
Write the test before the code it proves, one behavior at a time: run it and watch it fail
on the assertion — not on an import or a typo — then write the least code that passes, then
refactor on green. A test that passes on its first run has proven nothing; break the
behavior and see it fail. Never edit a test to reach green. Migrations, generated code and
wiring are exempt from their own test, never from being exercised by one. Off for spikes.
Full discipline: `.github/wf-skills/tdd/SKILL.md`.

## Self-critique (before you hand anything over)
One bounded pass over your own artifact before the human sees it — spec, plan, tasks or a
diff — against the checklist for that artifact type. It matters more here than in Claude
Code: Copilot runs one chat mode at a time, so there is no parallel verifier agent and the
human IS the next reviewer. One pass, never a loop. It fixes content only: it never marks
anything approved, verified or done, and it never replaces the CI gates. Checklists:
`.github/wf-skills/self-critique/SKILL.md`.
"""


def root_instructions(agents):
    """The repo-wide guide. The roles are derived from agents/*.md (names only: each mode's own
    description in the picker says what it is for), so a new agent needs no edit here."""
    roles = textwrap.fill(
        "Switch the chat-mode picker to a `wf-*` role for focused work: "
        + ", ".join(f"`wf-{a}`" for a in agents)
        + ". Each mode's description in the picker says what it is for.",
        width=92, break_long_words=False, break_on_hyphens=False)
    return _ROOT_INSTRUCTIONS_TEMPLATE.format(roles=roles)


def _essence(body):
    """H1 + intro blurb of a SKILL.md — everything up to the first `## ` section."""
    b = body.strip()
    idx = b.find("\n## ")
    return (b[:idx] if idx != -1 else b).strip()


def gen_instructions(plugin, out):
    """Skills -> Copilot instructions + a skill library.

    Two outputs:
    - `.github/wf-skills/<name>/` — the FULL skill (SKILL.md + references/ + scripts/),
      refs translated. The knowledge base agents/prompts read on demand; never auto-loaded.
    - `.github/instructions/wf-<name>.instructions.md` — for path-mappable skills only
      (`_SKILL_APPLY`): a lean `applyTo`-scoped file carrying the skill's essence + a pointer
      to the library. Loads only when matching files are in context (the anti-bloat move).
    Also writes a thin `.github/copilot-instructions.md` (repo-wide guide).

    Returns the number of `.instructions.md` files written (for the summary line).
    """
    src = os.path.join(plugin, "skills")
    if not os.path.isdir(src):
        return 0

    # 1. copy the full skill library, translating refs in markdown
    lib = os.path.join(out, ".github", "wf-skills")
    if os.path.isdir(lib):
        shutil.rmtree(lib)
    shutil.copytree(src, lib)
    n_lib = 0
    for root, _, files in os.walk(lib):
        for fn in files:
            if fn.endswith(".md"):
                p = os.path.join(root, fn)
                # NOT `open(p, "w").write(translate(open(p).read()))`: Python evaluates
                # `open(p, "w")` BEFORE the argument, truncating the file to zero, so the
                # read returns "" and every skill was emitted EMPTY. Read first, then write.
                content = open(p).read()
                # relink too: a skill that links to a COMMAND (`../../commands/x.md`) is
                # broken in this layout, and copytree + translate alone never touched it.
                open(p, "w").write(relink(translate(content)))
                n_lib += 1

    # 2. glob-scoped instruction pointers for path-mappable skills
    d = os.path.join(out, ".github", "instructions")
    os.makedirs(d, exist_ok=True)
    n_inst = 0
    for name, apply_to in _SKILL_APPLY.items():
        skill_md = os.path.join(src, name, "SKILL.md")
        if not os.path.exists(skill_md):
            print(f"note: skill '{name}' in _SKILL_APPLY has no SKILL.md — skipped",
                  file=sys.stderr)
            continue
        fm, body = split_frontmatter(open(skill_md).read())
        desc = translate(" ".join((fm.get("description") or name).split()))
        essence = relink(translate(_essence(body)), skill=name)
        head = yaml.safe_dump({"applyTo": apply_to, "description": desc},
                              sort_keys=False, allow_unicode=True, width=4096).strip()
        pointer = (f"\n\n**Full reference:** follow `.github/wf-skills/{name}/SKILL.md` and "
                   f"its `references/` for the complete conventions. Load it before "
                   f"non-trivial work matching `{apply_to}`.\n")
        with open(os.path.join(d, f"wf-{name}.instructions.md"), "w") as f:
            f.write("---\n" + head + "\n---\n" + essence + pointer)
        n_inst += 1

    # 3. thin repo-wide guide
    with open(os.path.join(out, ".github", "copilot-instructions.md"), "w") as f:
        f.write(root_instructions(canonical.agents(plugin)))

    print(f"  instructions: {n_inst} scoped + copilot-instructions.md; "
          f"library: {n_lib} skill md files in .github/wf-skills/", file=sys.stderr)
    return n_inst


def gen_deterministic(plugin, out):
    """Ship scripts/ + config/ under .github/wf-skills/ — see adapters/deterministic.py."""
    return deterministic.ship(plugin, out, os.path.join(".github", "wf-skills"))


def gen_mcp(plugin, out):
    """.mcp.json -> .vscode/mcp.json.

    Near-1:1: VS Code keys the map `servers` (Claude uses `mcpServers`); each entry's shape
    (`type` + `command`/`args`/`env` for stdio, `url`/`headers` for http|sse) is the same.
    Merges into any existing .vscode/mcp.json so a user's own servers aren't clobbered.
    """
    srcf = os.path.join(plugin, ".mcp.json")
    if not os.path.exists(srcf):
        return 0
    servers = {}
    for name, cfg in json.load(open(srcf)).get("mcpServers", {}).items():
        t = cfg.get("type") or ("http" if cfg.get("url") else "stdio")
        if t in ("http", "sse") or cfg.get("url"):
            entry = {"type": "sse" if t == "sse" else "http", "url": cfg.get("url")}
            if cfg.get("headers"):
                entry["headers"] = cfg["headers"]
        else:
            entry = {"type": "stdio", "command": cfg.get("command", "npx"),
                     "args": cfg.get("args", [])}
            if cfg.get("env"):
                entry["env"] = cfg["env"]
        servers[name] = entry
    d = os.path.join(out, ".vscode")
    os.makedirs(d, exist_ok=True)
    outf = os.path.join(d, "mcp.json")
    existing = json.load(open(outf)) if os.path.exists(outf) else {}
    existing["servers"] = {**existing.get("servers", {}), **servers}
    with open(outf, "w") as f:
        json.dump(existing, f, indent=2)
        f.write("\n")
    return len(servers)


def gen_githooks(out):
    """Copy the static lefthook.yml enforcement fallback to the project root.

    Copilot has no hook runtime, so the high-value LOCAL hooks (secret-scan, post-lint,
    spec-drift, compile checks) are ported to git hooks. The file is static (not derived) —
    it lives in adapters/copilot/githooks/. Merges nothing: if a lefthook.yml already exists
    it is LEFT ALONE (the user owns it) and we note it, rather than clobbering their config.
    """
    src = os.path.join(os.path.dirname(__file__), "githooks", "lefthook.yml")
    if not os.path.exists(src):
        return 0
    dst = os.path.join(out, "lefthook.yml")
    if os.path.exists(dst):
        print(f"note: {dst} exists — left as-is; see adapters/copilot/githooks/lefthook.yml "
              f"to merge the WellForge gates manually", file=sys.stderr)
        return 0
    shutil.copy(src, dst)
    return 1


def gen_rubric(plugin, out, dest_rel):
    """Copy the plugin's bundled eval rubric into the adapter output.

    The evaluator resolves the rubric by a documented order whose last stop is the
    tool-bundled copy. Claude Code gets it from the installed plugin; here there is no
    plugin, so the generator has to emit it or /wellforge:eval has no rubric at all in a
    scaffolded project (gates/ is referenced by CI, never copied into the project).
    """
    src = os.path.join(plugin, "config", "eval-rubric.yml")
    if not os.path.exists(src):
        return 0
    dst = os.path.join(out, dest_rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    return 1


def assert_nonempty(root, label):
    """Fail loudly if any emitted markdown is empty.

    The generators used to truncate every skill file to zero bytes (`open(p, "w")` evaluated
    before the read) while still reporting a healthy file COUNT — 44 skills, 0 bytes each,
    for as long as nobody opened one. Count is not content.
    """
    empties = [p for p in glob.glob(os.path.join(root, "**", "*.md"), recursive=True)
               if os.path.getsize(p) == 0]
    if empties:
        raise SystemExit(f"FATAL: {label} emitted {len(empties)} EMPTY file(s), e.g. "
                         f"{os.path.relpath(empties[0], root)} — refusing to ship a blank library")


def main():
    ap = argparse.ArgumentParser()
    here = os.path.dirname(__file__)
    ap.add_argument("--plugin", default=os.path.join(here, "..", "..", "wellforge-plugin"))
    ap.add_argument("--out", required=True, help="target project dir (.github/ written here)")
    ap.add_argument("--provider", default="anthropic")
    args = ap.parse_args()

    try:   # fail before writing anything when the declaration the report derives from is invalid
        report = harness_contract.report_for("copilot")
    except harness_contract.DeclarationError as exc:
        sys.exit(f"adapters/contract/declarations/copilot.prompt.json is invalid: {exc}")

    cfg = os.path.join(args.plugin, "config")
    routing = yaml.safe_load(open(os.path.join(cfg, "model-routing.yml")))
    tiers_all = yaml.safe_load(open(os.path.join(cfg, "model-tiers.yml")))["tools"]["copilot"]
    if args.provider not in tiers_all:
        sys.exit(f"provider '{args.provider}' not in copilot tiers (have: {', '.join(tiers_all)})")
    tiers = tiers_all[args.provider]
    models = {a: tiers[s["tier"]] for a, s in routing["agents"].items()}
    models["_default"] = tiers["mid"]   # unlisted agents (e.g. designer) → mid

    # agent ids (== filenames) → drive the wf- ref translation in bodies/prompts
    _AGENT_NAMES[:] = canonical.agents(args.plugin)
    _SKILL_NAMES[:] = sorted(
        os.path.basename(os.path.dirname(f))
        for f in glob.glob(os.path.join(args.plugin, "skills", "*", "SKILL.md")))

    p = gen_prompts(args.plugin, args.out)
    cm = gen_chatmodes(args.plugin, args.out, models)
    i = gen_instructions(args.plugin, args.out)
    # AFTER gen_instructions: it rebuilds .github/wf-skills/ from scratch (rmtree), so a
    # rubric written before it would be wiped.
    gen_rubric(args.plugin, args.out, os.path.join(".github", "wf-skills", "eval-rubric.yml"))
    det = gen_deterministic(args.plugin, args.out)
    m = gen_mcp(args.plugin, args.out)
    g = gen_githooks(args.out)
    assert_nonempty(os.path.join(args.out, ".github"), "copilot adapter")
    print(f"✓ Copilot adapter ({args.provider}) → {args.out}/.github/")
    print(f"  {p} prompts · {cm} chat modes · {i} instruction files · {m} MCP servers · {g} githook config")
    print("\n".join(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
