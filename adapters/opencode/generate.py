#!/usr/bin/env python3
"""Generate an OpenCode adapter (.opencode/ + opencode.json) from the Claude Code plugin.

  generate.py --plugin <wellforge-plugin> --out <project-dir> [--provider anthropic]

Reads the plugin's agents/commands/skills + config/model-{routing,tiers}.yml and emits
OpenCode-native files for the chosen provider. Option (b): the Claude Code plugin stays the
source of truth; this projects it onto OpenCode. Enforcement is a generated TypeScript plugin
(`.opencode/plugins/wellforge.js`: bash guard, post-lint, spec-drift on session.idle), not the
Claude hook scripts; what it cannot do is in adapters/opencode/README.md, and the CI gates are the
durable half.

Run via: uv run --with pyyaml python adapters/opencode/generate.py ...
"""
import argparse
import glob
import os
import re
import shutil
import sys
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

# Claude tool name -> OpenCode permission key. Agents with NO tools: list get full access.
_TOOL2PERM = {"read": "read", "grep": "grep", "glob": "glob", "write": "edit",
              "edit": "edit", "bash": "bash", "webfetch": "webfetch", "websearch": "websearch"}
_ALL_ALLOW = {k: "allow" for k in ["read", "edit", "bash", "grep", "glob", "list",
                                    "webfetch", "task"]}


def split_frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        return {}, text
    return yaml.safe_load(m.group(1)) or {}, m.group(2)


_AGENT_NAMES = []   # set in main(); lowercase agent ids (== filenames)


def translate(s):
    """Map Claude Code refs to the namespaced OpenCode adapter:
       /wellforge:x -> /wf-x        (slash commands)
       wellforge:<agent> -> wf-<agent>   (namespaced dispatch refs — the Claude source
                                          now namespaces these, so prose isn't touched)
       `<agent>` -> `wf-<agent>`    (any still-bare BACKTICK'd ref; prose isn't backticked)"""
    s = s.replace("/wellforge:", "/wf-").replace("wellforge:", "wf-")
    bt = chr(96)
    for name in sorted(_AGENT_NAMES, key=len, reverse=True):   # longest first
        s = s.replace(f"{bt}{name}{bt}", f"{bt}wf-{name}{bt}")
    return s


def perms_for(tools, disallowed=None):
    """Map a Claude agent's tool access to OpenCode `permission`.

    `tools` = the allowlist (None → full access). `disallowed` = a deny-list
    (Claude `disallowedTools`). A disallowed tool's OpenCode permission key is set to
    `deny` ONLY when no still-allowed tool also needs that key — OpenCode's `edit` covers
    both Claude `Write` and `Edit`, so denying `Edit` must not strip `Write` (design.md).
    Un-representable denials are noted on stderr, never silently dropped.
    """
    disallowed = {t.lower() for t in (disallowed or [])}
    if not tools:                       # no tools: list -> full access (dev/devops/QE)
        perm = dict(_ALL_ALLOW)
        available = set(_TOOL2PERM)     # effectively everything
    else:
        granted = {_TOOL2PERM[t.lower()] for t in tools if t.lower() in _TOOL2PERM}
        # DENY by default, webfetch included. It was the one key seeded "allow" in a
        # deny-by-default dict, so all ten generated agents could reach the network
        # although not one of them lists WebFetch in its Claude `tools:` — the adapter
        # granted an access the source withheld, which is the wrong direction for a
        # translation to be lossy in. An agent that needs it lists WebFetch and gets it
        # through `granted` below, like every other tool.
        perm = {"read": "deny", "edit": "deny", "bash": "deny", "grep": "deny",
                "glob": "deny", "list": "deny", "webfetch": "deny", "task": "deny"}
        for g in granted:
            perm[g] = "allow"
        if perm["glob"] == "allow":
            perm["list"] = "allow"
        available = {t.lower() for t in tools}
    for t in disallowed:
        k = _TOOL2PERM.get(t)
        if not k:
            continue
        still_needs = any(_TOOL2PERM.get(a) == k for a in available
                          if a != t and a not in disallowed)
        if still_needs:
            print(f"note: OpenCode can't deny '{t}' here — perm '{k}' is shared with another "
                  f"allowed tool (e.g. Write); relying on the agent prompt", file=sys.stderr)
        else:
            perm[k] = "deny"
    return perm


def gen_agents(plugin, out, models):
    d = os.path.join(out, ".opencode", "agents")
    os.makedirs(d, exist_ok=True)
    n = 0
    for name in canonical.agents(plugin):
        fm, body = split_frontmatter(open(os.path.join(plugin, "agents", f"{name}.md")).read())
        desc = translate(" ".join((fm.get("description") or "").split()))
        fmt = {"description": desc, "mode": "subagent",
               "model": models.get(name, models["_default"]),
               "permission": perms_for(fm.get("tools"), fm.get("disallowedTools"))}
        with open(os.path.join(d, f"wf-{name}.md"), "w") as f:
            f.write("---\n" + yaml.safe_dump(fmt, sort_keys=False).strip() + "\n---\n")
            f.write(translate(body))
        n += 1
    return n


def gen_commands(plugin, out):
    # Command frontmatter (argument-hint with [brackets]/dashes) isn't strict YAML, and we
    # only need `description` — extract it by regex rather than parsing the whole block.
    d = os.path.join(out, ".opencode", "commands")
    os.makedirs(d, exist_ok=True)
    n = 0
    for fp in sorted(__import__("glob").glob(os.path.join(plugin, "commands", "*.md"))):
        text = open(fp).read()
        mm = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
        fm_text, body = (mm.group(1), mm.group(2)) if mm else ("", text)
        name = os.path.splitext(os.path.basename(fp))[0]
        dm = re.search(r"^description:\s*(.+)$", fm_text, re.M)
        desc = translate(" ".join(dm.group(1).split())) if dm else name
        fmt = yaml.safe_dump({"description": desc}, sort_keys=False, default_flow_style=False).strip()
        body = translate(body)
        # See the Copilot adapter: the Claude plugin-root lookup cannot work here.
        if name == "doctor":
            body, k = deterministic.adapt_doctor(body, "OpenCode")
            if not k:
                raise SystemExit("wf-doctor: the guard-preflight section was not found to "
                                 "rewrite — fix adapt_doctor in adapters/deterministic.py")
        if deterministic.needs_repoint(body):
            body, k = deterministic.repoint(
                body, '"$(git rev-parse --show-toplevel)/.opencode/wellforge"', "OpenCode")
            if not k:
                raise SystemExit(
                    f"wf-{name}: references $WF but no plugin-root preamble was found to "
                    f"rewrite — the command would resolve the root the Claude way. Fix the "
                    f"preamble in commands/{name}.md or the matcher in adapters/deterministic.py")
        with open(os.path.join(d, f"wf-{name}.md"), "w") as f:
            f.write("---\n" + fmt + "\n---\n" + body)
        n += 1
    return n


def gen_deterministic(plugin, out):
    """Ship scripts/ + config/ under .opencode/wellforge/ — see adapters/deterministic.py."""
    return deterministic.ship(plugin, out, os.path.join(".opencode", "wellforge"))


_CMD_LINK = re.compile(r"\]\(\.\./\.\./commands/([a-z0-9-]+)\.md\)")


def relink_commands(s):
    """A skill linking to a COMMAND. In the plugin that is `../../commands/x.md`; here
    commands live at `.opencode/commands/wf-x.md`, so from `.opencode/skills/<name>/` it is
    `../../commands/wf-x.md`. Only the filename changes, but it changes on every one."""
    return _CMD_LINK.sub(lambda m: f"](../../commands/wf-{m.group(1)}.md)", s)


def gen_skills(plugin, out):
    src, dst = os.path.join(plugin, "skills"), os.path.join(out, ".opencode", "skills")
    if not os.path.isdir(src):
        return 0
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    # translate command refs inside skill markdown
    n = 0
    for root, _, files in os.walk(dst):
        for fn in files:
            if fn.endswith(".md"):
                p = os.path.join(root, fn)
                # NOT `open(p, "w").write(translate(open(p).read()))`: Python evaluates
                # `open(p, "w")` BEFORE the argument, truncating the file to zero, so the
                # read returns "" and every skill was emitted EMPTY. Read first, then write.
                content = open(p).read()
                open(p, "w").write(relink_commands(translate(content)))
                n += 1
    return n


def gen_mcp(plugin, out):
    import json
    src = os.path.join(plugin, ".mcp.json")
    if not os.path.exists(src):
        return 0
    servers = json.load(open(src)).get("mcpServers", {})
    mcp = {}
    for name, cfg in servers.items():
        if cfg.get("type") == "http" or cfg.get("url"):
            mcp[name] = {"type": "remote", "url": cfg.get("url"), "enabled": True}
        else:
            mcp[name] = {"type": "local",
                         "command": [cfg.get("command", "npx"), *cfg.get("args", [])],
                         "enabled": True}
    out_cfg = os.path.join(out, "opencode.json")
    existing = json.load(open(out_cfg)) if os.path.exists(out_cfg) else {}
    existing.setdefault("$schema", "https://opencode.ai/config.json")
    existing["mcp"] = mcp
    json.dump(existing, open(out_cfg, "w"), indent=2)
    return len(mcp)


def gen_plugin(out):
    # Copy the static enforcement plugin (bash guard, post-lint, spec-drift) into place.
    src = os.path.join(os.path.dirname(__file__), "plugin", "wellforge.js")
    if not os.path.exists(src):
        return 0
    d = os.path.join(out, ".opencode", "plugins")
    os.makedirs(d, exist_ok=True)
    shutil.copy(src, os.path.join(d, "wellforge.js"))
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
    ap.add_argument("--out", required=True, help="target project dir (.opencode/ written here)")
    ap.add_argument("--provider", default="anthropic")
    args = ap.parse_args()

    try:   # fail before writing anything when the declaration the report derives from is invalid
        report = harness_contract.report_for("opencode")
    except harness_contract.DeclarationError as exc:
        sys.exit(f"adapters/contract/declarations/opencode.prompt.json is invalid: {exc}")

    cfg = os.path.join(args.plugin, "config")
    routing = yaml.safe_load(open(os.path.join(cfg, "model-routing.yml")))
    tiers_all = yaml.safe_load(open(os.path.join(cfg, "model-tiers.yml")))["tools"]["opencode"]
    if args.provider not in tiers_all:
        sys.exit(f"provider '{args.provider}' not in opencode tiers (have: {', '.join(tiers_all)})")
    tiers = tiers_all[args.provider]
    models = {a: tiers[s["tier"]] for a, s in routing["agents"].items()}
    models["_default"] = tiers["mid"]   # unlisted agents (e.g. designer) → mid

    # agent ids (== filenames) → drive the wf- ref translation in bodies/commands
    _AGENT_NAMES[:] = canonical.agents(args.plugin)

    gen_rubric(args.plugin, args.out, os.path.join(".opencode", "eval-rubric.yml"))
    det = gen_deterministic(args.plugin, args.out)
    a = gen_agents(args.plugin, args.out, models)
    c = gen_commands(args.plugin, args.out)
    s = gen_skills(args.plugin, args.out)
    m = gen_mcp(args.plugin, args.out)
    p = gen_plugin(args.out)
    assert_nonempty(os.path.join(args.out, ".opencode"), "opencode adapter")
    print(f"✓ OpenCode adapter ({args.provider}) → {args.out}/.opencode/")
    print(f"  {a} agents · {c} commands · {s} skill files · {m} MCP servers · {p} enforcement plugin")
    print("  enforcement plugin ports: bash guard, post-lint, spec-drift (session.idle).")
    print("\n".join(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
