#!/usr/bin/env python3
"""Docs drift guard — the plugin's README and AGENTS.md must describe what ships.

Same idea as check-routing.py: the failure is silent (a command exists, nobody can find it),
so it needs a test rather than a convention. Reported 2026-09-20 with the README at 13/19
commands, 7/18 skills and one MCP server missing, and plugin.json one patch ahead of the
version AGENTS.md quoted.

Checks:
  1. every commands/*.md appears in wellforge-plugin/README.md
  2. every skills/*/SKILL.md appears there too
  3. every server in .mcp.json appears there
  4. plugin.json's version == the version AGENTS.md quotes, the version the marketplace
     entry publishes, AND the plugin tag its `ref` pins — three files naming one release
  5. every skill description is within the 1024-char limit the loader enforces
  6. cross-skill links are relative markdown links that resolve, not inert [[wiki-links]]
  7. the status/rigor enums in config/spec-frontmatter.schema.json match the spec-driven
     and rigor-tiers skills — the skills stay the human-readable authority, the schema is
     the machine-readable mirror, and a mirror that drifts is worse than no mirror

Run: wellforge-plugin/scripts/check-docs.py   (needs pyyaml)
"""
import glob
import json
import os
import re
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
ROOT = os.path.dirname(PLUGIN)
README = open(os.path.join(PLUGIN, "README.md")).read()
fail = []

cmds = sorted(os.path.basename(p)[:-3] for p in glob.glob(f"{PLUGIN}/commands/*.md"))
for c in cmds:
    if f"commands/{c}.md" not in README:
        fail.append(f"README does not list command `{c}`")

skills = sorted(os.path.basename(os.path.dirname(p)) for p in glob.glob(f"{PLUGIN}/skills/*/SKILL.md"))
for s in skills:
    if f"skills/{s}/" not in README:
        fail.append(f"README does not list skill `{s}`")

mcp = json.load(open(f"{PLUGIN}/.mcp.json"))
for server in mcp.get("mcpServers", mcp):
    if server not in README:
        fail.append(f"README does not list MCP server `{server}`")

pj = json.load(open(f"{PLUGIN}/.claude-plugin/plugin.json"))["version"]
quoted = re.search(r"plugin `([0-9]+\.[0-9]+\.[0-9]+)`", open(f"{ROOT}/AGENTS.md").read())
if not quoted:
    fail.append("AGENTS.md no longer quotes a plugin version — the sync check cannot run")
elif quoted.group(1) != pj:
    fail.append(f"plugin.json is {pj} but AGENTS.md says {quoted.group(1)} — bump both in one commit")

# The marketplace entry is what a NEW teammate installs. It carries the version twice (an
# explicit `version`, and the `ref` tag its git-subdir source is pinned to), so there are two
# more ways for one release to disagree with itself — and the symptom is a teammate silently
# installing a different plugin than the repo describes.
mkt = json.load(open(f"{ROOT}/.claude-plugin/marketplace.json"))
entry = next((e for e in mkt["plugins"] if e["name"] == "wellforge"), None)
if entry is None:
    fail.append("marketplace.json has no `wellforge` plugin entry")
else:
    if entry.get("version") != pj:
        fail.append(f"marketplace.json publishes version {entry.get('version')} but "
                    f"plugin.json is {pj} — bump both in one commit")
    src = entry.get("source")
    if not isinstance(src, dict):
        fail.append(f"marketplace.json source is {src!r}, not a git source — a local path "
                    f"installs for nobody but the machine holding it")
    else:
        want_ref = f"plugin-v{pj}"
        if src.get("ref") != want_ref:
            fail.append(f"marketplace.json pins ref {src.get('ref')!r} but plugin.json is "
                        f"{pj} — the release commit must pin {want_ref!r}")
        if src.get("path") != "wellforge-plugin":
            fail.append(f"marketplace.json source path is {src.get('path')!r}, expected "
                        f"'wellforge-plugin'")

for p in glob.glob(f"{PLUGIN}/skills/*/SKILL.md"):
    fm = yaml.safe_load(open(p).read().split("---\n", 2)[1])
    n = len(fm.get("description", ""))
    if n > 1024:
        fail.append(f"skill `{fm['name']}` description is {n} chars (limit 1024)")

# Cross-skill references are relative markdown links, so they resolve for a human on GitHub
# and in an editor — not `[[wiki-links]]`, which look like links and are inert everywhere.
# Both halves are checked: no wiki-links come back, and every relative link has a real file
# behind it (in this layout AND in the adapters', which mirror it).
for p in glob.glob(f"{PLUGIN}/**/*.md", recursive=True):
    body = open(p).read()
    for link in re.findall(r"\[\[([a-z0-9-]+)\]\]", body):
        fail.append(f"{os.path.relpath(p, ROOT)}: [[{link}]] is an inert wiki-link — "
                    f"use a relative markdown link instead")
    for target in re.findall(r"\]\((\.\./[^)]*\.md)\)", body):
        resolved = os.path.normpath(os.path.join(os.path.dirname(p), target))
        if not os.path.exists(resolved):
            fail.append(f"{os.path.relpath(p, ROOT)}: link -> {target} resolves to nothing")

# ── 7. schema mirrors the skills ────────────────────────────────────────────────
# The skill is the authority; the schema must say the same thing. Edited apart, the machine
# would accept a status the documentation forbids (or refuse one it blesses), and every
# consumer of forge-state.py would inherit the discrepancy silently.
schema_path = f"{PLUGIN}/config/spec-frontmatter.schema.json"
if os.path.exists(schema_path):
    schema = json.load(open(schema_path))
    sd = open(f"{PLUGIN}/skills/spec-driven/SKILL.md").read()
    rt = open(f"{PLUGIN}/skills/rigor-tiers/SKILL.md").read()

    statuses = schema["$defs"]["status"]["enum"]
    # The lifecycle diagram in spec-driven is the source: every status must appear in it.
    # Pick the fenced block BY CONTENT — the first fence in the file is not the diagram,
    # and an index-based grab silently checks the wrong text.
    fences = sd.split("```")[1::2]
    diagram = next((f for f in fences if "draft" in f and "in-progress" in f), sd)
    for s in statuses:
        if s not in diagram:
            fail.append(f"schema status `{s}` is absent from the spec-driven lifecycle diagram")
    for s in ("draft", "approved", "in-progress", "done", "superseded", "archived"):
        if s not in statuses:
            fail.append(f"spec-driven documents status `{s}` but the schema's enum omits it")

    tiers = schema["$defs"]["rigor"]["enum"]
    for t in ("spike", "mvp", "production"):
        if t not in tiers:
            fail.append(f"rigor-tiers documents tier `{t}` but the schema's enum omits it")
        if f"`{t}`" not in rt:
            fail.append(f"schema tier `{t}` is not documented in the rigor-tiers skill")

    # WF-024: the risk axis — schema enum and the rigor-tiers "Risk" table name the same values.
    risks = schema["$defs"].get("risk", {}).get("enum", [])
    for r in ("low", "standard", "critical"):
        if r not in risks:
            fail.append(f"rigor-tiers documents risk `{r}` but the schema's enum omits it")
    for r in risks:
        if f"`{r}`" not in rt:
            fail.append(f"schema risk `{r}` is not documented in the rigor-tiers skill")

# ── the run-trace schema version, stated in one place and quoted in many ────────────
# Four documents named a version and three were stale: implement/spike/orchestrate still
# said v2 and the evaluator said v1, while the observability skill — the authority — was
# already on v3. A producer writing `"schema": "wellforge-run/v2"` is not a cosmetic
# mismatch: the trace it writes claims to be a schema it is not, and a reader that one day
# drops v2 would drop live traces.
#
# The skill's heading is the single source. Everything else must agree, except the two
# places that legitimately name OLD versions: run-report.py's ACCEPTED_SCHEMAS (a reader
# must keep accepting the archive) and the migration notes (history).
_obs_path = os.path.join(PLUGIN, "skills", "observability", "SKILL.md")
_obs = open(_obs_path, encoding="utf-8").read()
_m = re.search(r"^## Semantic run trace — schema `(wellforge-run/v\d+)`", _obs, re.M)
if not _m:
    fail.append("observability/SKILL.md has no `## Semantic run trace — schema `wellforge-run/vN`` "
                "heading — the schema version has no single source")
else:
    current = _m.group(1)
    _EXEMPT = (
        os.path.join(PLUGIN, "scripts", "run-report.py"),      # must accept every old version
        os.path.join(PLUGIN, "scripts", "check-docs.py"),      # this check itself
    )
    for dirpath, dirnames, filenames in os.walk(PLUGIN):
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", "tests")]
        for fn in filenames:
            if not fn.endswith((".md", ".py", ".json", ".sh")):
                continue
            fp = os.path.join(dirpath, fn)
            if fp in _EXEMPT:
                continue
            try:
                body = open(fp, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            for lineno, line in enumerate(body.splitlines(), 1):
                for found in re.findall(r"wellforge-run/v\d+", line):
                    if found != current:
                        rel = os.path.relpath(fp, ROOT)
                        fail.append(f"{rel}:{lineno} names `{found}` but the observability "
                                    f"skill's current schema is `{current}`")

# ── workflow files have no duplicate keys ────────────────────────────────────────────
# PyYAML keeps the LAST of two equal keys without a word; GitHub refuses the file. A gate
# assembled from another one once carried that gate's `name:`/`on:`/`env:` twice
# (quality-go.yml, 2026-11-29): it parsed here, and on GitHub it was "a workflow file issue"
# that no project calling it would have survived.
class _NoDupLoader(yaml.SafeLoader):
    pass


def _no_dup_mapping(loader, node, deep=False):
    keys = [loader.construct_object(k, deep=deep) for k, _ in node.value]
    for k in {k for k in keys if keys.count(k) > 1}:
        raise yaml.constructor.ConstructorError(
            None, None, f"duplicate key {k!r}", node.start_mark)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_NoDupLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_dup_mapping)
for _wf in sorted(glob.glob(os.path.join(ROOT, ".github", "workflows", "*.yml"))):
    try:
        yaml.load(open(_wf, encoding="utf-8"), Loader=_NoDupLoader)
    except yaml.YAMLError as e:
        fail.append(f"{os.path.relpath(_wf, ROOT)}: {str(e).splitlines()[0]} ({getattr(e, 'problem_mark', '') or ''})".strip())

# ── counts and lists the docs used to keep by hand ──────────────────────────────────
# WF-001 found three of them stale at once: FEATURES.md said "Ten agents" with eleven in
# agents/, its mutation paragraph named three of the five tools, and both adapter READMEs
# listed counts (agents, skills, MCP servers) two plugin releases out of date — one of them
# directly above a sentence saying the counts were no longer kept by hand.
_NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty".split())}
_features_path = os.path.join(ROOT, "docs", "FEATURES.md")
if os.path.exists(_features_path):
    _features = open(_features_path, encoding="utf-8").read()
    _n_agents = len(glob.glob(os.path.join(PLUGIN, "agents", "*.md")))
    _m = re.search(r"^(\w+) agents with crisp role boundaries", _features, re.M)
    if not _m:
        fail.append("docs/FEATURES.md: the '<N> agents with crisp role boundaries' line is gone "
                    "— update this check if the section was rewritten on purpose")
    elif _NUMBER_WORDS.get(_m.group(1).lower()) != _n_agents:
        fail.append(f"docs/FEATURES.md says '{_m.group(1)} agents'; agents/ has {_n_agents}")

    # Every mutation tool the gate pins is named where the docs explain the gate.
    _mut_wf = os.path.join(ROOT, ".github", "workflows", "quality-mutation.yml")
    _TOOL = {"STRYKER_VERSION": "Stryker", "PIT_VERSION": "PIT",
             "CARGO_MUTANTS_VERSION": "cargo-mutants", "MUTMUT_VERSION": "mutmut",
             "GREMLINS_VERSION": "gremlins"}
    if os.path.exists(_mut_wf):
        _readme_txt = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
        _para = _features[_features.find("- **Mutation testing**"):]
        _para = _para[:_para.find("\n- **", 3)]
        for _line in open(_mut_wf, encoding="utf-8"):
            _v = re.match(r"\s+([A-Z_]+_VERSION):", _line)
            if not _v or _v.group(1) == "PIT_JUNIT5_VERSION":
                continue
            _tool = _TOOL.get(_v.group(1))
            if _tool is None:
                fail.append(f"quality-mutation.yml pins {_v.group(1)}, which check-docs.py does not "
                            "know — add it to _TOOL so the docs are held to name it")
                continue
            for _where, _txt in (("docs/FEATURES.md (Mutation testing)", _para),
                                 ("README.md", _readme_txt)):
                if _tool not in _txt:
                    fail.append(f"{_where} does not name {_tool}, which quality-mutation.yml runs")

# Adapter READMEs: the Status section names what is generated, never how many — the smoke
# test (adapters/smoke-test.py) prints the counts from a real generation.
for _rd in sorted(glob.glob(os.path.join(ROOT, "adapters", "*", "README.md"))):
    _txt = open(_rd, encoding="utf-8").read()
    _st = _txt[_txt.find("## Status"):] if "## Status" in _txt else ""
    _st = _st[:_st.find("\n## ", 3)] if "\n## " in _st[3:] else _st
    for _c in re.finditer(r"\b\d+\s+(agents|skills|commands|prompts|chat modes|MCP servers|"
                          r"scoped instructions)\b", _st):
        fail.append(f"{os.path.relpath(_rd, ROOT)} Status states a count ('{_c.group(0)}') — "
                    "the smoke test measures it; name the output without the number")

# ── every test suite is run by CI, by name ──────────────────────────────────────────
# check-all.sh finds suites by glob; ci.yml lists them one by one. A suite added to a tests/
# directory therefore ran on the developer's machine and nowhere else — WF-001 found three
# (check-routing, migrate-ids, evals-preflight), and ci.yml carried the story of a fourth
# (check-docs-formula). Name the file in a `run:` of ci.yml (a comment does not count).
_ci_path = os.path.join(ROOT, ".github", "workflows", "ci.yml")
if os.path.exists(_ci_path):
    _ci = open(_ci_path, encoding="utf-8").read()
    _suites = []
    for _pat in ("wellforge-plugin/hooks/scripts/tests/*.test.sh",
                 "wellforge-plugin/scripts/tests/*.test.py",
                 "gates/scripts/tests/*.test.py",
                 "scripts/tests/*.test.py", "scripts/tests/*.test.sh"):
        _suites += sorted(glob.glob(os.path.join(ROOT, _pat)))
    # Opt-in, paid live suites that must never run in CI (no model, credential or spend there). Each is named here AND must
    # be named in check-all.sh, which runs it only on an explicit opt-in and otherwise reports it as skipped, never as a pass.
    _LIVE_ONLY = ("scripts/tests/forgesched-live.test.py",)   # WF-009 AC-12.1: one real Claude Code attempt
    _check_all = os.path.join(ROOT, "scripts", "check-all.sh")
    _check_all_text = open(_check_all, encoding="utf-8").read() if os.path.exists(_check_all) else ""
    for _t in _suites:
        _rel = os.path.relpath(_t, ROOT)
        if _rel in _LIVE_ONLY:
            if not any(_rel in _l and not _l.lstrip().startswith("#") for _l in _check_all_text.splitlines()):
                fail.append(f"{_rel} is a live-only suite: scripts/check-all.sh must name it as an opt-in step")
            if any(_rel in _l and not _l.lstrip().startswith("#") for _l in _ci.splitlines()):
                fail.append(f"{_rel} is a live-only suite and must never run in .github/workflows/ci.yml")
            continue
        # Any non-comment line naming it: a one-line `run:` or a line inside a `run: |` block.
        if not any(_rel in _l and not _l.lstrip().startswith("#") for _l in _ci.splitlines()):
            fail.append(f"{_rel} is never run by .github/workflows/ci.yml — add a `run:` line, "
                        "or check-all.sh is the only place it runs")

# ── gates/README.md's pin numbers vs the workflows that actually pin them ───────────
# The README is where a human looks up what the gates run. It said osv-scanner v2.0.0 and
# semgrep 1.172.0 while the workflows pinned v2.5.1 and 1.173.0 — numbers that had drifted
# behind the thing they describe, which is the same failure class as the plugin version
# living in four files. A wrong pin in the README is worse than no pin: it is the number
# someone copies into a new gate.
_WORKFLOWS = os.path.join(ROOT, ".github", "workflows")
_readme_path = os.path.join(ROOT, "gates", "README.md")
if os.path.exists(_readme_path) and os.path.isdir(_WORKFLOWS):
    _readme = open(_readme_path, encoding="utf-8").read()
    _env = {}
    for wf in ("quality-node.yml", "quality-jvm.yml", "quality-rust.yml", "quality-python.yml", "quality-go.yml"):
        p = os.path.join(_WORKFLOWS, wf)
        if not os.path.exists(p):
            continue
        for line in open(p, encoding="utf-8"):
            m = re.match(r"\s*(SEMGREP_VERSION|OSV_SCANNER_VERSION):\s*(\S+)\s*$", line)
            if m:
                _env.setdefault(m.group(1), set()).add(m.group(2))

    for var, label in (("SEMGREP_VERSION", "semgrep"), ("OSV_SCANNER_VERSION", "osv-scanner")):
        vals = _env.get(var)
        if not vals:
            continue
        if len(vals) > 1:
            fail.append(f"the gate workflows pin different {label} versions: {sorted(vals)}")
            continue
        pinned = next(iter(vals))
        bare = pinned.lstrip("v")
        # Any OTHER version of this tool mentioned in the README is drift. Matching on the
        # tool name keeps this from tripping over unrelated numbers in the prose.
        for lineno, line in enumerate(_readme.splitlines(), 1):
            # TABLE ROWS ONLY. The prose deliberately names OLD versions — the section on
            # keeping the pin current cites semgrep 1.96.0 as the release that stopped
            # starting on newer runner Pythons, and that sentence is history, not a pin.
            # Flagging it would push someone to "fix" a worked example into nonsense.
            if not line.lstrip().startswith("|"):
                continue
            if label not in line.lower():
                continue
            for found in re.findall(rf"{label}[^0-9\n]{{0,4}}v?(\d+\.\d+\.\d+)", line, re.I):
                if found != bare:
                    fail.append(f"gates/README.md:{lineno} says {label} {found} but the gate "
                                f"workflows pin {pinned} — the README is the number people copy")

# ── the mutation threshold: one number, stated where people read it ─────────────────
# MUTATION_SCORE lives in quality-mutation.yml's env, the only place the gate reads it. The
# README and the quality-gates skill state it as "N% on changed lines", because that is the
# number a team plans its tests against — and a threshold quoted wrong in the skill is one
# QE would hold a feature to. Every "…% on changed lines" in those two files must be it.
_mut_wf = os.path.join(_WORKFLOWS, "quality-mutation.yml")
if os.path.exists(_mut_wf):
    _m = re.search(r'^\s*MUTATION_SCORE:\s*"?(\d+)"?\s*$', open(_mut_wf, encoding="utf-8").read(), re.M)
    if not _m:
        fail.append("quality-mutation.yml has no MUTATION_SCORE in its env — the threshold has no source")
    else:
        _score = _m.group(1)
        # The first two MUST state it; the rest may, and must then agree. A tier table or a
        # site row quoting last month's number is the drift this exists for.
        _must = (os.path.join(ROOT, "gates", "README.md"),
                 os.path.join(PLUGIN, "skills", "quality-gates", "SKILL.md"))
        _may = (os.path.join(ROOT, "README.md"), os.path.join(ROOT, "docs", "FEATURES.md"),
                os.path.join(ROOT, "site", "index.html"),
                os.path.join(PLUGIN, "skills", "rigor-tiers", "SKILL.md"))
        for _doc in _must + _may:
            if not os.path.exists(_doc):
                continue
            _txt = open(_doc, encoding="utf-8").read()
            _found = re.findall(r"(\d+)\s?% on changed lines", _txt)
            if not _found and _doc in _must:
                fail.append(f"{os.path.relpath(_doc, ROOT)} never states the mutation threshold "
                            f"(\"{_score}% on changed lines\")")
            for _n in _found:
                if _n != _score:
                    fail.append(f"{os.path.relpath(_doc, ROOT)} says {_n}% on changed lines but "
                                f"quality-mutation.yml's MUTATION_SCORE is {_score}")

# ── the CLI's version lives in three files and a tag ────────────────────────────────
# Formula/wellforge.rb had no `version` line at all and its url still pointed at the
# TEMPLATE tag v0.9.0, so Homebrew guessed 0.9.0 while the script printed 1.4.0 — and the
# formula's own `test do` block compares the two. A brew user ran a CLI a year behind every
# report that named it current.
_cli_path = os.path.join(ROOT, "scripts", "wellforge")
_formula_path = os.path.join(ROOT, "Formula", "wellforge.rb")
cli_version = None
if os.path.exists(_cli_path):
    m = re.search(r'^WELLFORGE_CLI_VERSION="([0-9]+\.[0-9]+\.[0-9]+)"', open(_cli_path).read(), re.M)
    if m:
        cli_version = m.group(1)
    else:
        fail.append("scripts/wellforge has no WELLFORGE_CLI_VERSION — the CLI version has no source")

if cli_version and os.path.exists(_formula_path):
    ftext = open(_formula_path).read()
    # The URL's tag is what Homebrew derives the version FROM, so it is the thing to check.
    #
    # This used to demand an explicit `version` line on the theory that "a cli-vX.Y.Z tag is
    # not a shape Homebrew can parse". That was wrong, and `brew audit --strict` says so:
    # "`version 1.5.1` is redundant with version scanned from URL", with `brew info`
    # reporting a derived version of 1.5.1. The original bug was never a parsing failure —
    # the url simply pointed at the TEMPLATE tag v0.9.0, so brew parsed 0.9.0 perfectly well
    # from the wrong tag. Fixing the url fixed the version.
    um = re.search(r'archive/refs/tags/([^\s"]+)\.tar\.gz', ftext)
    if not um:
        fail.append("Formula/wellforge.rb has no recognisable archive url — nothing to derive "
                    "a version from")
    elif not um.group(1).startswith("cli-v"):
        fail.append(f"Formula/wellforge.rb url points at {um.group(1)!r}, which is not a cli-v "
                    f"tag — the CLI ships in its own series (docs/VERSIONING.md)")
    elif um.group(1) != f"cli-v{cli_version}":
        fail.append(f"Formula/wellforge.rb url names {um.group(1)} but scripts/wellforge is "
                    f"{cli_version} — brew derives the version from that url, and `brew test` "
                    f"asserts it against what the script prints")
    # An explicit `version` is allowed but must agree; `brew audit --strict` calls it
    # redundant, so the formula does not carry one.
    fm = re.search(r'^\s*version "([0-9]+\.[0-9]+\.[0-9]+)"', ftext, re.M)
    if fm and fm.group(1) != cli_version:
        fail.append(f"Formula/wellforge.rb pins version {fm.group(1)} but scripts/wellforge is "
                    f"{cli_version}")
    # The sha is a placeholder until the tag is pushed and release-cli.sh fills it in. That
    # is a WARNING, not a failure: it is a true statement about an unreleased formula, and
    # failing CI for it would block every unrelated change until someone cuts a release.
    # Needed by both branches below (placeholder and mismatch), so it is defined before
    # either. It used to live inside the placeholder branch, and the mismatch branch's
    # reference to it raised NameError — which the broad `except Exception` below then
    # reported as "offline or unreachable". A check that reassures you when its own code is
    # broken is worse than no check; that is the exact failure this rule exists to catch,
    # committed by the rule itself.
    fix = f"scripts/release-cli.sh {cli_version} --formula-only --execute"
    if re.search(r'sha256 "0{64}"', ftext):
        # WARN while the tag is unpushed — an unreleased formula is a true state and must
        # not block unrelated work. FAIL once the tag EXISTS on the remote, because from
        # that moment the tarball is fetchable, `release-cli.sh --formula-only` can fill
        # the hash in, and a placeholder left behind is simply a broken `brew install`
        # waiting for someone.
        #
        # ...with ONE exception, and it is the commit the tag points at. The tarball's hash
        # cannot be known before the tag is pushed, so the tagged commit can only ever
        # carry the placeholder; the real sha arrives in the commit after it. Failing here
        # failed CI on every CLI release tag by construction — `release-guard` then refused
        # the tag, so the release path could not produce a green tag at all (cli-v1.5.1 was
        # cut from a red tree for exactly this reason). The failure this rule exists for is
        # a formula commit that never landed, and that is a HEAD that has moved PAST the
        # tag — which still fails.
        import subprocess as _sp
        tag = f"cli-v{cli_version}"
        tag_commit = head = ""
        try:
            # Both spellings: an annotated tag lists the tag object under refs/tags/<t> and
            # the commit it points at under refs/tags/<t>^{}; a lightweight one has only
            # the first, and it IS the commit. Read from the remote so a shallow CI
            # checkout with no local tags answers the same as a full clone.
            r = _sp.run(["git", "-C", ROOT, "ls-remote", "--tags", "origin",
                         f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],
                        capture_output=True, text=True, timeout=20)
            on_remote = (r.returncode == 0 and bool(r.stdout.strip()))
            reachable = (r.returncode == 0)
            _refs = dict(reversed(ln.split("\t", 1)) for ln in r.stdout.splitlines() if "\t" in ln)
            tag_commit = _refs.get(f"refs/tags/{tag}^{{}}") or _refs.get(f"refs/tags/{tag}", "")
            head = _sp.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True,
                           text=True, timeout=20).stdout.strip()
        except Exception:  # noqa: BLE001
            on_remote, reachable = False, False
        if on_remote and head and head == tag_commit:
            print(f"⚠ Formula/wellforge.rb carries a placeholder sha256 and HEAD is the "
                  f"release commit {tag} points at — the only state that commit can be in. "
                  f"The formula commit must follow: {fix}", file=sys.stderr)
        elif on_remote:
            fail.append(f"Formula/wellforge.rb still carries a placeholder sha256 although "
                        f"{tag} is on the remote — run: {fix}")
        elif not reachable:
            print(f"⚠ Formula/wellforge.rb carries a placeholder sha256, and the remote could "
                  f"not be reached to see whether {tag} exists. If it does, run: {fix}",
                  file=sys.stderr)
        else:
            print(f"⚠ Formula/wellforge.rb carries a placeholder sha256 — {tag} is not pushed "
                  f"yet, so there is no tarball to hash. After pushing it, run: {fix}",
                  file=sys.stderr)
    else:
        # ── the third state: a sha that is PRESENT is not the same as a sha that is RIGHT ──
        # A wrong hash is worse than a placeholder. A placeholder announces itself — brew
        # refuses it loudly and this script says so. A plausible-looking wrong one passes
        # every check that only looks at the file, and fails later on someone else's
        # machine as "SHA256 mismatch", which reads like a corrupted download or a
        # compromised tarball rather than a release cut wrong. The only way to tell the two
        # apart is to fetch the tarball the url actually names and hash it.
        #
        # Verified with urllib + hashlib rather than `curl … | shasum -a 256`: same bytes,
        # same digest, but no dependency on which of curl/wget and shasum/sha256sum this
        # machine has, and a pipeline's exit status hides a failed download behind a
        # perfectly good hash of an error page.
        #
        # FAIL only on a definite mismatch. Anything that merely prevents the check —
        # offline, proxied, rate-limited, tag not pushed — is a WARNING: it is a statement
        # about the network, not about the formula, and must not fail an unrelated change.
        sm = re.search(r'sha256 "([0-9a-f]{64})"', ftext)
        um2 = re.search(r'url "(https://[^"]+\.tar\.gz)"', ftext)
        if os.environ.get("WELLFORGE_SKIP_SHA_VERIFY"):
            print("⚠ Formula sha256 not verified against the tarball "
                  "(WELLFORGE_SKIP_SHA_VERIFY is set)", file=sys.stderr)
        elif sm and um2:
            import hashlib
            import urllib.error
            import urllib.request
            declared, url = sm.group(1), um2.group(1)
            try:
                h = hashlib.sha256()
                with urllib.request.urlopen(url, timeout=60) as resp:
                    for chunk in iter(lambda: resp.read(1 << 16), b""):
                        h.update(chunk)
                actual = h.hexdigest()
                if actual != declared:
                    fail.append(
                        f"Formula/wellforge.rb's sha256 does not match the tarball it names.\n"
                        f"    url       {url}\n"
                        f"    declared  {declared}\n"
                        f"    actual    {actual}\n"
                        f"    Every `brew install` from this tap fails with a checksum "
                        f"mismatch. Re-cut it: {fix}")
            # NARROW, deliberately. These are the errors that mean "the network did not
            # cooperate"; anything else is a bug in this file and must crash loudly rather
            # than print a calm warning and exit 0.
            except (urllib.error.URLError, OSError, TimeoutError, ValueError) as e:
                print(f"⚠ could not verify Formula/wellforge.rb's sha256 against {url} "
                      f"(offline or unreachable: {type(e).__name__}) — the hash is present "
                      f"and well-formed, but nothing here has confirmed it is the right one",
                      file=sys.stderr)

# Tag agreement, only when tags are actually present — a shallow CI checkout has none, and
# "no tags" must not read as "the tags disagree".
if cli_version:
    try:
        import subprocess
        tags = subprocess.run(["git", "-C", ROOT, "tag", "-l", "cli-v*", "--sort=-v:refname"],
                              capture_output=True, text=True, timeout=10).stdout.split()
        # ONE exception: release-cli.sh bumps the constant, proves the bumped tree (this
        # script included), and only then cuts the tag — so mid-release the constant is
        # ahead of the newest tag by design. It exports WELLFORGE_RELEASING=<that version>;
        # exactly that version, strictly newer than the newest tag, is accepted. The same
        # rule, with the same name, as the CLI matrix's release_tag_verdict.
        def _vt(v):
            return tuple(int(x) for x in v.split("."))
        _releasing = os.environ.get("WELLFORGE_RELEASING", "")
        _mid_release = False
        if tags and _releasing and _releasing == cli_version:
            try:
                _mid_release = _vt(tags[0][len("cli-v"):]) < _vt(cli_version)
            except ValueError:
                _mid_release = False
        if tags and tags[0] != f"cli-v{cli_version}" and not _mid_release:
            fail.append(f"newest cli tag is {tags[0]} but scripts/wellforge is {cli_version} — "
                        f"one of them was bumped without the other")
    except Exception:  # noqa: BLE001
        pass

# ── every npx-launched MCP server must name an EXACT version ────────────────────────
# `npx -y pkg@latest` (or with no version at all) resolves at launch, on the developer's
# machine, with network access and whatever the registry serves that minute. That is an
# unreviewed dependency running inside the session: a compromised or merely broken release
# reaches every teammate the moment it is published, and nothing in this repo records what
# they actually ran. The pin does not make the package trustworthy — it makes the version
# a reviewable fact and a bump an ordinary plugin patch release, which is what SECURITY.md
# promises.
#
# context-hub was already pinned (@0.1.4), so the pattern was known and the other two were
# simply missed. This is the check that notices.
_mcp = os.path.join(ROOT, "wellforge-plugin", ".mcp.json")
if os.path.exists(_mcp):
    try:
        with open(_mcp) as _f:
            _servers = json.load(_f).get("mcpServers", {})
    except (OSError, ValueError) as e:
        fail.append(f"wellforge-plugin/.mcp.json could not be read as JSON: {e}")
        _servers = {}
    for _name, _cfg in sorted(_servers.items()):
        if _cfg.get("command") != "npx":
            continue                      # http servers carry no version to pin
        _args = _cfg.get("args", [])
        # The package spec is the last argument that is not a flag and not the bare binary
        # name that follows `--package`. Handle both shapes actually in use:
        #   ["-y", "pkg@1.2.3"]                     and
        #   ["-y", "--package", "pkg@1.2.3", "bin"]
        if "--package" in _args:
            _i = _args.index("--package")
            _spec = _args[_i + 1] if _i + 1 < len(_args) else ""
        else:
            _spec = next((a for a in reversed(_args) if not a.startswith("-")), "")
        _at = _spec.rfind("@")
        _ver = _spec[_at + 1:] if _at > 0 else ""    # > 0 so a leading @scope is not the sep
        if not _ver:
            fail.append(f".mcp.json server '{_name}' runs `npx {_spec}` with NO version — it "
                        f"resolves at launch to whatever the registry serves. Pin it to an "
                        f"exact version (see SECURITY.md, 'MCP servers').")
        elif _ver in ("latest", "next", "beta", "canary") or not _ver[0].isdigit():
            fail.append(f".mcp.json server '{_name}' is pinned to '{_ver}', which is a moving "
                        f"tag, not a version. Pin an exact version (see SECURITY.md).")

# ── no document may claim a version that does not exist yet ─────────────────────────
# The brief for this check asked that EVERY plugin version mention equal plugin.json. It
# cannot: AGENTS.md legitimately cites plugin 2.26.0 and 2.27.0 as the releases that shipped
# Phases 16 and 17, and rewriting those to today's number would turn a changelog into a lie.
# The rule that IS enforceable: nothing may claim a version NEWER than the files define
# (that version does not exist), and the single designated current-state line must match
# exactly. Everything older than the current version is history and is left alone.
def _tuple(v):
    return tuple(int(x) for x in v.split("."))


_docs = [("README.md", os.path.join(ROOT, "README.md")),
         ("AGENTS.md", os.path.join(ROOT, "AGENTS.md")),
         ("docs/INSTALLATION.md", os.path.join(ROOT, "docs", "INSTALLATION.md"))]
for label, path in _docs:
    if not os.path.exists(path):
        continue
    body = open(path, encoding="utf-8").read()
    for lineno, line in enumerate(body.splitlines(), 1):
        for found in re.findall(r"plugin[ -]`?v?([0-9]+\.[0-9]+\.[0-9]+)`?", line):
            if _tuple(found) > _tuple(pj):
                fail.append(f"{label}:{lineno} names plugin {found}, which is newer than "
                            f"plugin.json ({pj}) — that release does not exist")
        if cli_version:
            for found in re.findall(r"(?:CLI|cli)[ -]`?v?([0-9]+\.[0-9]+\.[0-9]+)`?", line):
                if _tuple(found) > _tuple(cli_version):
                    fail.append(f"{label}:{lineno} names CLI {found}, newer than "
                                f"scripts/wellforge ({cli_version}) — that release does not exist")

# The designated current-state line, asserted exactly.
_cl = open(os.path.join(ROOT, "AGENTS.md"), encoding="utf-8").read()
_cur = [l for l in _cl.splitlines() if "Latest tags:" in l]
if not _cur:
    fail.append("AGENTS.md no longer has a `Latest tags:` line — the current-state check "
                "has nothing to assert against")
else:
    # The statement spans a few wrapped lines; take the paragraph.
    _idx = _cl.splitlines().index(_cur[0])
    _para = "\n".join(_cl.splitlines()[_idx:_idx + 6])
    # EVERY version in this paragraph must be the current one. Requiring merely that the
    # current version appears somewhere is not enough: the paragraph names each series
    # twice (as a tag and as a bare version), so one of the two could go stale while the
    # other satisfied the check — measured, that is exactly what slipped through.
    for found in re.findall(r"plugin[ -]`?v?([0-9]+\.[0-9]+\.[0-9]+)`?", _para):
        if found != pj:
            fail.append(f"AGENTS.md's `Latest tags` paragraph names plugin {found} but "
                        f"plugin.json is {pj} — the one paragraph that states current "
                        f"versions has a stale mention")
    if cli_version:
        for found in re.findall(r"(?:CLI|cli)[ -]`?v?([0-9]+\.[0-9]+\.[0-9]+)`?", _para):
            if found != cli_version:
                fail.append(f"AGENTS.md's `Latest tags` paragraph names CLI {found} but "
                            f"scripts/wellforge is {cli_version}")
    if f"plugin `{pj}`" not in _para and f"plugin-v{pj}" not in _para:
        fail.append(f"AGENTS.md's `Latest tags` paragraph does not name plugin {pj} "
                    f"(plugin.json) — the one line that states current versions is stale")
    if cli_version and f"cli-v{cli_version}" not in _para:
        fail.append(f"AGENTS.md's `Latest tags` paragraph does not name cli-v{cli_version} "
                    f"(scripts/wellforge) — the one line that states current versions is stale")

# ── hono-ts-backend's example package.json pins what the hono-react preset pins ──────────
# (specs/20260920-ts-stack-migration, AC-2.3, AC-3.1). The skill once carried a second list
# of versions a major behind the preset, with a note apologising for it; agents copied the
# skill. One source of truth: every package both name has the preset's pin, and the
# staleness note does not come back.
_setup = os.path.join(PLUGIN, "skills", "hono-ts-backend", "references", "project-setup.md")
_preset_pkg = os.path.join(ROOT, "templates", "hono-react", "template", "{{ repo_path }}",
                           "backend", "package.json.jinja")
if os.path.exists(_setup) and os.path.exists(_preset_pkg):
    _setup_txt = open(_setup, encoding="utf-8").read()
    if re.search(r"a major behind|are from 2025-01", _setup_txt):
        fail.append("hono-ts-backend/references/project-setup.md says its pins are a major "
                    "behind — the TS stack migration removed that note; keep the pins current "
                    "instead")
    _pins = lambda txt: dict(re.findall(r'^\s*"(@?[a-z0-9][\w./-]*)": "([~^]?\d[^"]*)"', txt, re.M))
    _skill_pins = _pins(_setup_txt)
    _preset_pins = _pins(re.sub(r"{%.*?%}", "", open(_preset_pkg, encoding="utf-8").read()))
    for _name in sorted((set(_skill_pins) & set(_preset_pins)) - {"version", "node", "pnpm"}):
        if _skill_pins[_name] != _preset_pins[_name]:
            fail.append(f"hono-ts-backend/references/project-setup.md pins {_name} "
                        f"{_skill_pins[_name]} but the hono-react preset pins "
                        f"{_preset_pins[_name]} — move both together")

# ── degraded-mode docs (WF-002, AC-3.2 / AC-3.4) ──────────────────────────────────────
# The guards ask (interactive) or deny (unattended) when they cannot read their input, and the
# behaviour is only usable if people can find out how it is decided and how to leave it. The
# old SECURITY.md text said the opposite for a release and a half; a doc that states the detection
# rule, the override and the recovery is held to keep stating them.
#  - /wellforge:doctor runs the preflight with --unattended and prints the verdict line (AC-3.2);
#  - SECURITY.md, FEATURES.md, doctor.md and PLUGIN-MIGRATIONS.md each name the unattended
#    signal, the override and the recovery ("restart the session") (AC-3.4).
_doctor_path = os.path.join(PLUGIN, "commands", "doctor.md")
if os.path.exists(_doctor_path):
    _doctor = open(_doctor_path, encoding="utf-8").read()
    if not re.search(r"guard-preflight\.sh\"? --unattended", _doctor):
        fail.append("commands/doctor.md does not run `guard-preflight.sh --unattended` — the "
                    "unattended verdict (AC-3.2) is gone")
    if "an unattended launch on this machine would be" not in " ".join(_doctor.split()):
        fail.append("commands/doctor.md no longer says the verdict line 'an unattended launch on "
                    "this machine would be allowed/refused, because …'")
for _label, _path in (("SECURITY.md", os.path.join(ROOT, "SECURITY.md")),
                      ("docs/FEATURES.md", os.path.join(ROOT, "docs", "FEATURES.md")),
                      ("wellforge-plugin/commands/doctor.md", _doctor_path),
                      ("wellforge-plugin/PLUGIN-MIGRATIONS.md",
                       os.path.join(PLUGIN, "PLUGIN-MIGRATIONS.md"))):
    if not os.path.exists(_path):
        continue
    _body = open(_path, encoding="utf-8").read()
    for _token, _what in (("WELLFORGE_UNATTENDED", "the unattended detection rule"),
                          ("WELLFORGE_ALLOW_DEGRADED", "the unsafe override"),
                          ("restart the session", "the recovery (install, then restart the session)")):
        if _token not in _body:
            fail.append(f"{_label} does not name `{_token}` ({_what}) — degraded mode "
                        "(WF-002) must be documented where people look")

if fail:
    print("✗ docs drift:")
    for f in fail:
        print(f"    {f}")
    sys.exit(1)
print(f"✓ docs consistent — {len(cmds)} commands, {len(skills)} skills, "
      f"{len(mcp.get('mcpServers', mcp))} MCP servers listed; version {pj} in sync "
      f"(plugin.json = AGENTS.md = marketplace.json = ref plugin-v{pj})")
