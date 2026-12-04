#!/usr/bin/env python3
"""One list of agents, derived (WF-005, AC-6.1 .. AC-6.3).

WHY THIS EXISTS. Three generators each kept their own idea of "the agents", and one of them also
kept a hand-written role paragraph. A list that is typed by hand drifts without a sound: an agent
added to the plugin is simply missing from the Copilot roles, and nothing fails. So every case here
works on a temp copy of the plugin with an extra `zz-probe` agent (or command, or a command removed)
and asks whether each generated adapter followed. The Codex curated command list is the one list
that stays hand-written ON PURPOSE (SI-1, guidance rather than a registry): it is checked against
`commands/*.md` before anything is written, and adding a command needs no curation.

Run: python3 scripts/tests/adapter-agents.test.py [case ...]   (needs pyyaml; no network)
"""
import ast
import importlib.util
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
ADAPTERS = ROOT / "adapters"
PLUGIN = ROOT / "wellforge-plugin"
GEN = {n: ADAPTERS / n / "generate.py" for n in ("copilot", "opencode", "codex")}
sys.path.insert(0, str(ADAPTERS))

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def canonical_module():
    return _load("canonical_under_test", ADAPTERS / "canonical.py")


smoke = _load("smoke_under_test", ADAPTERS / "smoke-test.py")


def run(cmd, **kw):
    return subprocess.run([sys.executable, *map(str, cmd)], capture_output=True, text=True, **kw)


def generate(adapter, out, plugin=PLUGIN, package=False):
    args = [GEN[adapter], "--plugin", plugin]
    if package:
        args += ["--package", out]
    else:
        args += ["--out", out]
    r = run(args)
    assert r.returncode == 0, f"{adapter} {'package' if package else 'out'} exited {r.returncode}:\n{r.stderr}"
    return r


_PROBE_AGENT = """---
name: zz-probe
description: A probe agent that exists only to see whether every adapter follows the registry.
tools: Read, Grep
---
# Probe

## Purpose
Say hello.
"""
_PROBE_COMMAND = """---
description: A probe command that exists only to see whether the curated list needs it.
---
Say hello.
"""

_cache = {}


def plugin_copy(kind):
    """A temp copy of the plugin, once per kind: plain, +agent, +command, -doctor."""
    if kind in _cache:
        return _cache[kind]
    d = pathlib.Path(tempfile.mkdtemp(prefix=f"wf-agents-{kind}-"))
    dst = d / "wellforge-plugin"
    shutil.copytree(PLUGIN, dst, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    if kind == "agent":
        (dst / "agents" / "zz-probe.md").write_text(_PROBE_AGENT)
    elif kind == "command":
        (dst / "commands" / "zz-probe.md").write_text(_PROBE_COMMAND)
    elif kind == "no-doctor":
        (dst / "commands" / "doctor.md").unlink()
    _cache[kind] = dst
    return dst


def agent_artifacts(adapter, out):
    """The generated agent files of one output tree, named by the adapter's own layout."""
    d, pat, rx = smoke.ADAPTERS[adapter]["agents"]
    files = sorted(pathlib.Path(out, d).glob(pat))
    return {re.fullmatch(rx, smoke.artifact_stem(str(f))).group("name"): f for f in files}


def package_agents(pkg):
    d = pathlib.Path(pkg, "skills", "wf-setup", "project", ".codex", "agents")
    return {f.stem[3:]: f for f in sorted(d.glob("wf-*.toml"))}


def guide_agents(text):
    m = re.search(r"\*\*Agents\*\* are Codex custom agents [^:]*: (.*?)\. To dispatch", text, re.S)
    assert m, "no agent list in the guide"
    return re.findall(r"`wf-([a-z0-9-]+)`", m.group(1))


CANON = None


def canon():
    global CANON
    if CANON is None:
        CANON = canonical_module().agents(str(PLUGIN))
    return CANON


# ── the registry itself ──────────────────────────────────────────────────────────────────
@case
def canonical_lists_eleven_agents_and_the_commands():
    c = canonical_module()
    assert len(c.agents(str(PLUGIN))) == 11, c.agents(str(PLUGIN))
    assert c.agents(str(PLUGIN)) == sorted(p.stem for p in (PLUGIN / "agents").glob("*.md"))
    assert c.commands(str(PLUGIN)) == sorted(p.stem for p in (PLUGIN / "commands").glob("*.md"))
    assert "doctor" in c.commands(str(PLUGIN))


@case
def canonical_closes_the_frontmatter_file():
    c = canonical_module()
    opened = []

    def tracking(*a, **kw):
        fh = open(*a, **kw)
        opened.append(fh)
        return fh

    c.open = tracking  # shadows the builtin inside the module only
    try:
        c._frontmatter_name(str(PLUGIN / "agents" / "architect.md"))
    finally:
        del c.open
    assert opened and all(fh.closed for fh in opened), "the file handle was left open"


@case
def canonical_rejects_a_name_that_differs_from_the_file():
    c = canonical_module()
    d = plugin_copy("plain")
    bad = d / "agents" / "zz-bad.md"
    bad.write_text(_PROBE_AGENT.replace("name: zz-probe", "name: something-else"))
    try:
        try:
            c.agents(str(d))
        except ValueError as e:
            assert "zz-bad" in str(e) and "something-else" in str(e), str(e)
        else:
            raise AssertionError("a name/stem mismatch was accepted")
    finally:
        bad.unlink()


# ── AC-6.1 ───────────────────────────────────────────────────────────────────────────────
@case
def probe_agent_propagates():
    """An agent added to the plugin appears in every adapter's artifacts, the Copilot roles and
    both Codex guides, with no edit to a generator."""
    plugin = plugin_copy("agent")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="wf-agents-out-"))
    try:
        for adapter in ("copilot", "opencode", "codex"):
            generate(adapter, tmp / adapter, plugin)
            assert "zz-probe" in agent_artifacts(adapter, tmp / adapter), adapter
        roles = (tmp / "copilot" / ".github" / "copilot-instructions.md").read_text()
        assert "`wf-zz-probe`" in roles, "the Copilot roles paragraph missed the probe agent"
        assert "zz-probe" in guide_agents((tmp / "codex" / "AGENTS.md").read_text())
        generate("codex", tmp / "pkg", plugin, package=True)
        assert "zz-probe" in package_agents(tmp / "pkg")
        block = (tmp / "pkg" / "skills" / "wf-setup" / "project" / "AGENTS.block.md").read_text()
        assert "zz-probe" in guide_agents(block)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@case
def no_literal_agent_lists():
    """No generator holds a canonical agent name as a string literal (docstrings and comments are
    prose, not data)."""
    names = canon()
    bad = []
    for adapter, path in GEN.items():
        tree = ast.parse(path.read_text())
        docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                      if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
                      and n.body and isinstance(n.body[0], ast.Expr)
                      and isinstance(n.body[0].value, ast.Constant)}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if id(node) in docstrings:
                continue
            for n in names:
                if node.value == n or re.search(rf"(?<![\w-])wf-{re.escape(n)}(?![\w-])", node.value):
                    bad.append(f"{adapter}/generate.py:{node.lineno}: literal agent {n!r}")
    assert not bad, "\n".join(bad)


def _curated(codex):
    return [name for name, _gloss in codex.CURATED_COMMANDS]


@case
def codex_curated_commands_exist():
    codex = _load("codex_gen", GEN["codex"])
    names = _curated(codex)
    assert len(names) == 8, names
    have = set(canonical_module().commands(str(PLUGIN)))
    assert set(names) <= have, sorted(set(names) - have)


@case
def registry_addition_needs_no_curation():
    """A new command generates (exit 0), the curated sentence is unchanged and the count in the
    guide goes up by one."""
    base = pathlib.Path(tempfile.mkdtemp(prefix="wf-agents-cmd-"))
    try:
        generate("codex", base / "base", PLUGIN)
        generate("codex", base / "probe", plugin_copy("command"))
        a = (base / "base" / "AGENTS.md").read_text()
        b = (base / "probe" / "AGENTS.md").read_text()
        n = int(re.search(r"— (\d+) in all", a).group(1))
        assert int(re.search(r"— (\d+) in all", b).group(1)) == n + 1
        assert a.replace(f"— {n} in all", "— N in all") == b.replace(f"— {n + 1} in all", "— N in all")
        assert (base / "probe" / ".agents" / "skills" / "wf-zz-probe" / "SKILL.md").exists()
    finally:
        shutil.rmtree(base, ignore_errors=True)


@case
def curated_missing_fails_generation():
    """A curated command with no commands/*.md file fails before anything is written, and the
    error names it (SI-1)."""
    plugin = plugin_copy("no-doctor")
    base = pathlib.Path(tempfile.mkdtemp(prefix="wf-agents-miss-"))
    try:
        out, pkg, market = base / "out", base / "pkg", base / "market" / "marketplace.json"
        r = run([GEN["codex"], "--plugin", plugin, "--out", out])
        assert r.returncode != 0, "generation succeeded with a curated command missing"
        assert "doctor" in r.stderr + r.stdout and "CURATED_COMMANDS" in r.stderr + r.stdout, r.stderr
        assert not out.exists(), "something was written before the check"
        r = run([GEN["codex"], "--plugin", plugin, "--package", pkg, "--marketplace", market])
        assert r.returncode != 0 and "doctor" in r.stderr + r.stdout
        assert not pkg.exists() and not market.parent.exists(), "the package path wrote before the check"
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ── AC-6.2 ───────────────────────────────────────────────────────────────────────────────
@case
def agent_set_equals_canonical():
    names = canon()
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="wf-agents-set-"))
    try:
        for adapter in ("copilot", "opencode", "codex"):
            generate(adapter, tmp / adapter)
            got = sorted(agent_artifacts(adapter, tmp / adapter))
            assert got == names, f"{adapter}: {sorted(set(got) ^ set(names))}"
            assert len(got) == 11
        generate("codex", tmp / "pkg", package=True)
        assert sorted(package_agents(tmp / "pkg")) == names
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@case
def provenance_by_headings():
    """Each `## ` heading of a canonical agent that carries no `/wellforge:` reference (the only
    thing a translation rewrites) survives into every generated agent."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="wf-agents-prov-"))
    try:
        for adapter in ("copilot", "opencode", "codex"):
            generate(adapter, tmp / adapter)
        seen = 0
        for name in canon():
            heads = [h for h in re.findall(r"^## .+$", (PLUGIN / "agents" / f"{name}.md").read_text(), re.M)
                     if "/wellforge:" not in h]
            for adapter in ("copilot", "opencode", "codex"):
                text = agent_artifacts(adapter, tmp / adapter)[name].read_text()
                if adapter == "codex":     # TOML: the body is an escaped string
                    import tomllib
                    text = tomllib.loads(text)["developer_instructions"]
                for h in heads:
                    assert h in text, f"{adapter}/{name}: heading {h!r} is not in the generated agent"
                    seen += 1
        assert seen > 30, f"only {seen} headings were checked; the case is not looking"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@case
def codex_guide_agents_equal_canonical():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="wf-agents-guide-"))
    try:
        generate("codex", tmp / "out")
        assert guide_agents((tmp / "out" / "AGENTS.md").read_text()) == canon()
        generate("codex", tmp / "pkg", package=True)
        block = tmp / "pkg" / "skills" / "wf-setup" / "project" / "AGENTS.block.md"
        assert guide_agents(block.read_text()) == canon()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@case
def copilot_roles_equal_canonical():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="wf-agents-roles-"))
    try:
        generate("copilot", tmp)
        text = (tmp / ".github" / "copilot-instructions.md").read_text()
        m = re.search(r"## Roles \(chat modes\)\n(.*?)\n## ", text, re.S)
        roles = re.findall(r"`wf-([a-z0-9-]+)`", m.group(1))
        assert sorted(roles) == canon(), sorted(set(roles) ^ set(canon()))
        assert not re.search(r"`wf-[a-z-]+` \(", m.group(1)), "role labels are hand-written again"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


_COUNT = [re.compile(r"\b\d+ (chat modes|agents|subagents)\b"), re.compile(r"subagents are listed \(\d+\)"),
          re.compile(r"\d+ `wf-\*\.toml`"), re.compile(r"… \d+ total"), re.compile(r"\d+ chat modes")]


def agent_counts(text):
    return [m.group(0) for rx in _COUNT for m in rx.finditer(text)]


@case
def smoke_docs_no_agent_count():
    for adapter in ("copilot", "opencode", "codex"):
        text = (ADAPTERS / adapter / "SMOKE-TEST.md").read_text()
        assert not agent_counts(text), f"{adapter}/SMOKE-TEST.md hard-codes an agent count: {agent_counts(text)}"
    # the pattern is not vacuous: the old wording is caught
    assert agent_counts("Confirm the subagents are listed (10) and")
    assert agent_counts("      10 `wf-*.toml`, `.codex/wellforge/VERSION`")
    assert agent_counts("`17 prompts · 10 chat modes · 9 instruction files`")
    assert agent_counts("(`wf-architect`, … 10 total)")
    assert not agent_counts("one `wf-*.toml` per `wellforge-plugin/agents/*.md`")
    text = (ADAPTERS / "opencode" / "SMOKE-TEST.md").read_text()
    assert agent_counts(text.replace("subagents are listed", "subagents are listed (10)", 1)), \
        "a copy with the count put back must fail"


@case
def multi_tool_doc_has_no_agent_count():
    text = (ROOT / "docs" / "plans" / "MULTI-TOOL-SUPPORT.md").read_text()
    assert not re.search(r"\b\d+ agent definitions\b|\b\d+-agent\b", text), "a hard-coded agent count"
    assert "the agent definitions become" in text


# ── AC-6.3 ───────────────────────────────────────────────────────────────────────────────
@case
def committed_package_agents_canonical():
    pkg = ROOT / "wellforge-codex-plugin"
    assert sorted(package_agents(pkg)) == canon()
    block = pkg / "skills" / "wf-setup" / "project" / "AGENTS.block.md"
    assert guide_agents(block.read_text()) == canon()


if __name__ == "__main__":
    wanted = sys.argv[1:]
    todo = [c for c in CASES if not wanted or c.__name__ in wanted]
    if wanted and len(todo) != len(wanted):
        sys.exit(f"unknown case(s): {sorted(set(wanted) - {c.__name__ for c in CASES})}")
    failed = 0
    for fn in todo:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - a test reports every failure
            failed += 1
            print(f"FAIL {fn.__name__}: {type(exc).__name__}: {exc}")
        else:
            print(f"ok   {fn.__name__}")
    for d in _cache.values():
        shutil.rmtree(d.parent, ignore_errors=True)
    print(f"\n{len(todo) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
