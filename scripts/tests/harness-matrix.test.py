#!/usr/bin/env python3
"""The capability matrix (WF-005, AC-5.1 .. AC-5.3, AC-3.3): generated, never hand-edited.

WHY THIS EXISTS. Each adapter README used to carry its own prose table of what the harness can do
and nothing checked a row against anything; MULTI-TOOL-SUPPORT.md kept a fourth one. The matrix and
the capability block in each adapter README are now RENDERED from the declarations
(adapters/contract/declarations/), so the only way to change a claim is to change a declaration.
These cases pin that: the committed files equal the render, a hand edit (to the matrix, to a README
block, or to a declaration without re-rendering) fails `matrix --check`, the render is
deterministic whatever the file order, every row says what its declaration says, a README per-hook
row cannot contradict a declaration, and the test double is never offered to a user.

Negative cases work on a temp copy (`--root`); nothing here edits the tree.

Run: python3 scripts/tests/harness-matrix.test.py [case ...]     (needs pyyaml; no network)
"""
import importlib.util
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "adapters" / "runtime"))
sys.path.insert(0, str(ROOT / "adapters"))

from wellforge_harness import contract as C  # noqa: E402

CLI = ROOT / "scripts" / "harness-contract.py"
MATRIX = ROOT / "docs" / "HARNESS-CAPABILITIES.md"
READMES = {h: ROOT / "adapters" / h / "README.md" for h in ("codex", "opencode", "copilot")}
START, END = "<!-- wellforge-capabilities:start", "<!-- wellforge-capabilities:end -->"

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


_spec = importlib.util.spec_from_file_location("harness_contract_cli", CLI)
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)


def run_cli(*args, root=None):
    cmd = [sys.executable, str(CLI)] + (["--root", str(root)] if root else []) + list(args)
    return subprocess.run(cmd, capture_output=True, text=True)


def work_copy():
    """A throwaway tree holding what the matrix reads: the contract, the matrix, the READMEs and
    every file a declaration cites (`sync` also relocates references, so they must resolve)."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="wf-matrix-"))
    shutil.copytree(ROOT / "adapters" / "contract", tmp / "adapters" / "contract")
    wanted = {MATRIX.relative_to(ROOT).as_posix()} | {
        p.relative_to(ROOT).as_posix() for p in READMES.values()}
    for path in C.declaration_paths():
        data = json.loads(pathlib.Path(path).read_text())
        for entry in data["capabilities"].values():
            wanted |= {r["path"] for r in entry["references"] if r["kind"] == "file"}
            wanted |= {e["path"] for e in entry.get("evidence", []) if "path" in e}
    for rel in sorted(wanted):
        src = ROOT / rel
        if src.is_file():
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, tmp / rel)
    return tmp


def edit_decl(tmp, harness, kind, fn):
    path = tmp / "adapters" / "contract" / "declarations" / f"{harness}.{kind}.json"
    data = json.loads(path.read_text())
    fn(data)
    path.write_text(C.dump_declaration(data))


def model():
    return cli.Model(str(ROOT))


def section(text, title):
    """The body of one `## title` section."""
    m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    assert m, f"no section {title!r}"
    return m.group(1)


def rows(body):
    """[[cell, ...]] of every table row in `body` except the header and separator rows."""
    out = []
    for line in body.splitlines():
        if line.startswith("|") and not re.match(r"^\|[-| ]+\|$", line):
            out.append([c.strip() for c in re.split(r"(?<!\\)\|", line.strip()[1:-1])])
    return out[1:]


# ── AC-5.1: the committed matrix is the render ───────────────────────────────────────────
@case
def committed_equals_render():
    r = run_cli("matrix", "--check")
    assert r.returncode == 0, r.stdout + r.stderr
    assert MATRIX.read_text() == cli.render_matrix(model())


@case
def check_fails_on_edited_matrix():
    tmp = work_copy()
    try:
        path = tmp / "docs" / MATRIX.name
        path.write_text(path.read_text().replace("| unsupported |", "| native |", 1))
        r = run_cli("matrix", "--check", root=tmp)
        assert r.returncode == 1 and "DRIFT docs/HARNESS-CAPABILITIES.md" in r.stdout, r.stdout
        assert "sync" in r.stdout, "the failure must say which command repairs it"
    finally:
        shutil.rmtree(tmp)


@case
def check_fails_on_edited_declaration():
    """A declaration changed without re-rendering is drift in the matrix AND in the README block."""
    tmp = work_copy()
    try:
        edit_decl(tmp, "opencode", "prompt", lambda d: d["capabilities"]["skills"].update(
            level="partial", provided_by="wellforge", limitation="x", fallback="y"))
        r = run_cli("matrix", "--check", root=tmp)
        assert r.returncode == 1, r.stdout
        assert "DRIFT docs/HARNESS-CAPABILITIES.md" in r.stdout
        assert "DRIFT adapters/opencode/README.md" in r.stdout
        s = run_cli("sync", root=tmp)
        assert s.returncode == 0, s.stdout + s.stderr
        assert run_cli("matrix", "--check", root=tmp).returncode == 0
    finally:
        shutil.rmtree(tmp)


@case
def render_deterministic():
    m = model()
    first = cli.render_matrix(m)
    assert first == cli.render_matrix(m)
    assert first == cli.render_matrix(m, list(reversed(m.decls)))
    assert first == cli.render_matrix(m, sorted(m.decls, key=lambda d: d.data["display_name"], reverse=True))
    assert first.endswith("\n") and not first.endswith("\n\n") and "\r" not in first
    for d in m.offered("prompt"):
        assert cli.render_block(m, d, str(ROOT / "adapters" / d.harness)) == \
            cli.render_block(_shuffled(m), d, str(ROOT / "adapters" / d.harness))
    # nothing time- or environment-dependent reaches the file
    assert not re.search(r"\b(generated|updated|rendered) (at|on)\b", first, re.I)
    assert str(ROOT) not in first


def _shuffled(m):
    return cli._with(m, list(reversed(m.decls)))


@case
def sync_is_idempotent_and_repairs():
    tmp = work_copy()
    try:
        before = {p: p.read_text() for p in tmp.rglob("*") if p.is_file()}
        r = run_cli("sync", root=tmp)
        assert r.returncode == 0, r.stdout + r.stderr
        assert {p: p.read_text() for p in tmp.rglob("*") if p.is_file()} == before
        # a hand edit inside a README block is undone by sync
        path = tmp / "adapters" / "codex" / "README.md"
        path.write_text(path.read_text().replace("| `start` | unknown", "| `start` | native", 1))
        assert run_cli("matrix", "--check", root=tmp).returncode == 1
        assert run_cli("sync", root=tmp).returncode == 0
        assert run_cli("matrix", "--check", root=tmp).returncode == 0
    finally:
        shutil.rmtree(tmp)


# ── the rows say what the declarations say ───────────────────────────────────────────────
@case
def header_and_columns():
    text = MATRIX.read_text()
    assert text.startswith("<!-- Generated by `python3 scripts/harness-contract.py sync`")
    m = model()
    assert f"**Contract version {m.version}.**" in text
    assert "not stable" in text and "WF-005B" in text and "WF-005C" in text
    assert "(../adapters/contract/CONTRACT.md)" in text
    for level in ("native", "emulated (by WellForge)", "partial", "unsupported", "unknown"):
        assert f"| {level} |" in text, level
    for d in m.offered("prompt"):
        body = section(text, d.data["display_name"])
        head = next(l for l in body.splitlines() if l.startswith("| Capability"))
        for col in ("Level", "Verification", "Provided by", "Guarantees",
                    "Limitation, fallback or what would settle it", "Evidence"):
            assert col in head, (d.harness, col)
        assert len(rows(body)) == len(m.ids), d.harness
    summary = section(text, "Summary")
    assert len(rows(summary)) == len(m.ids)
    assert all(m.categories[c] in summary for c in m.categories)


@case
def rows_match_declarations():
    """Every row's level, verification and provided-by is the declaration's, nothing inferred."""
    m = model()
    text = MATRIX.read_text()
    label = cli.LEVEL_LABEL
    for d in m.offered("prompt"):
        got = {r[0].strip("`"): r for r in rows(section(text, d.data["display_name"]))}
        assert list(got) == m.ids, "catalogue order, every capability"
        for cap in m.ids:
            e = d.capabilities[cap]
            r = got[cap]
            assert r[1] == label[e["level"]] and r[2] == e["verification"], (d.harness, cap)
            assert r[3] == cli._provided(e), (d.harness, cap)
            assert r[6], f"{d.harness} {cap}: a value without evidence column"
            for ref in e["references"]:
                if ref["kind"] == "file":
                    assert f"{ref['path']}:{ref['lines']}" in r[6], (d.harness, cap)
            if e["level"] == "unknown":
                assert e["settle"] in r[5], (d.harness, cap)
            if e["level"] in ("emulated", "partial", "unsupported"):
                assert e["limitation"] in r[5] and e["fallback"] in r[5], (d.harness, cap)
    cells = {r[1]: r for r in rows(section(text, "Summary"))}
    for cap in m.ids:
        for i, d in enumerate(m.offered("prompt")):
            e = d.capabilities[cap]
            assert cells[f"`{cap}`"][2 + i] == f"{e['level']} · {e['verification']}"


@case
def provided_by_column():
    """Harness capability and WellForge guarantee are told apart, and guarantees are linked."""
    text = MATRIX.read_text()
    assert "harness capability" in text and "WellForge guarantee" in text
    m = model()
    for d in m.offered("prompt"):
        for r in rows(section(text, d.data["display_name"])):
            e = d.capabilities[r[0].strip("`")]
            if e["provided_by"] == "wellforge":
                want = "WellForge guarantee" if e.get("guarantees") else "WellForge fallback (no guarantee)"
                assert r[3] == want, (d.harness, r[0], r[3])
            if e["level"] == "native":
                assert r[3] == "harness capability"
            if e["level"] in ("unknown", "unsupported"):
                assert r[3] == "-"
            for g in e.get("guarantees", []):
                assert f"CONTRACT.md#{g})" in r[4]
    guarantees = section(text, "WellForge guarantees")
    for g in C.guarantee_ids(m.schema):
        assert f"`{g}`" in guarantees


@case
def a_wellforge_row_without_guarantees_is_never_labelled_a_guarantee():
    """Copilot `skills` is provided by WellForge with no guarantee: the matrix and the adapter
    README must not call it one, while a row that names guarantees still does."""
    m = model()
    d = next(x for x in m.offered("prompt") if x.harness == "copilot")
    e = d.capabilities["skills"]
    assert e["provided_by"] == "wellforge" and not e.get("guarantees"), "premise of this test"
    table = rows(section(MATRIX.read_text(), d.data["display_name"]))
    skills = next(r for r in table if r[0] == "`skills`")
    assert skills[3] == "WellForge fallback (no guarantee)", skills[3]
    readme = (ROOT / "adapters" / "copilot" / "README.md").read_text()
    line = next(l for l in readme.splitlines() if l.startswith("| `skills` |"))
    assert "WellForge fallback (no guarantee)" in line and "| WellForge guarantee |" not in line, line
    ev = next(r for r in table if r[0] == "`evaluation_evidence`")
    assert ev[3] == "WellForge guarantee", "a row that lists guarantees keeps the label"


@case
def prompt_and_runtime_kinds_are_separate():
    text = MATRIX.read_text()
    assert text.index("## Summary") < text.index("## Runtime adapters")
    assert "None yet" in section(text, "Runtime adapters")
    assert "never runs a session" in text
    tmp = work_copy()
    try:
        def real(d):
            d.update(harness="acme", display_name="Acme runtime", test_double=False,
                     harness_version="acme 1.0")
        src = tmp / "adapters" / "contract" / "declarations"
        data = json.loads((src / "fake.runtime.json").read_text())
        real(data)
        (src / "acme.runtime.json").write_text(C.dump_declaration(data))
        m = cli.Model(str(tmp))
        out = cli.render_matrix(m)
        runtime = section(out, "Runtime adapters")
        assert "## Acme runtime" in out and "None yet" not in runtime
        assert out.index("## Runtime adapters") < out.index("## Acme runtime")
        assert "Acme runtime" not in section(out, "Summary"), "prompt and runtime kinds stay apart"
    finally:
        shutil.rmtree(tmp)


# ── AC-5.2: the README blocks ─────────────────────────────────────────────────────────────
def block_of(text):
    a = text.index(START)
    return text[a:text.index(END, a) + len(END)]


@case
def readme_blocks_equal_render():
    m = model()
    for d in m.offered("prompt"):
        path = READMES.get(d.harness)
        if path is None:
            continue
        text = path.read_text()
        assert text.count(START) == 1 and text.count(END) == 1, d.harness
        assert block_of(text) == cli.render_block(m, d, str(path.parent)), d.harness
        # it sits at the top of the support section
        assert text.index("## Support tier (honest)") < text.index(START) < text.index("| Claude Code hook")
        assert "per hook" in text, "the per-hook table is retitled as WellForge guarantees"


@case
def readme_blocks_carry_no_line_numbers():
    """A block with `path:line` text would feed back into the references that quote the README."""
    for h, path in READMES.items():
        assert not re.search(r"\.(md|py|json|sh):\d+", block_of(path.read_text())), h


@case
def readme_rows_consistent():
    m = model()
    for d in m.offered("prompt"):
        path = READMES.get(d.harness)
        if path is None:
            continue
        found = cli.readme_rows(path.read_text())
        assert found, f"{d.harness}: no per-hook rows parsed"
        assert cli.row_problems(d, path.read_text(), d.harness) == []


@case
def readme_row_upgrade_fails():
    """A README cannot upgrade a row, and a declaration cannot claim more than a README row."""
    # 1. the declaration claims native over a ✗ row (OpenCode trace-subagent ✗, post-spec-guard ✗)
    for cap in ("usage", "hooks.block"):
        tmp = work_copy()
        try:
            edit_decl(tmp, "opencode", "prompt", lambda d, c=cap: d["capabilities"][c].update(
                level="native", provided_by="harness"))
            run_cli("sync", root=tmp)
            r = run_cli("matrix", "--check", root=tmp)
            assert r.returncode == 1 and "native" in r.stdout and "opencode" in r.stdout, (cap, r.stdout)
        finally:
            shutil.rmtree(tmp)
    # 2. the README marks a ✗ row ported while the declaration says unsupported
    tmp = work_copy()
    try:
        path = tmp / "adapters" / "opencode" / "README.md"
        text = path.read_text()
        old = "| trace-subagent (token observability) | — | ✗ "
        assert old in text
        path.write_text(text.replace(old, old.replace("✗ ", "✓ ")))
        r = run_cli("matrix", "--check", root=tmp)
        assert r.returncode == 1 and "trace-subagent" in r.stdout and "usage" in r.stdout, r.stdout
    finally:
        shutil.rmtree(tmp)
    # 3. the declaration drops hooks.block to unsupported under Codex's ✓ rows
    tmp = work_copy()
    try:
        edit_decl(tmp, "codex", "prompt", lambda d: d["capabilities"]["hooks.block"].update(
            level="unsupported", provided_by="none", limitation="x", fallback="y"))
        run_cli("sync", root=tmp)
        r = run_cli("matrix", "--check", root=tmp)
        assert r.returncode == 1 and "pre-bash-guard" in r.stdout, r.stdout
    finally:
        shutil.rmtree(tmp)


# ── links and AC-3.3 ──────────────────────────────────────────────────────────────────────
def relative_links(text):
    return [t.split("#")[0] for t in re.findall(r"\]\(([^)\s]+)\)", text)
            if not t.startswith(("http://", "https://", "#"))]


@case
def links_resolve():
    for base, text in [(MATRIX.parent, MATRIX.read_text())] + \
            [(p.parent, block_of(p.read_text())) for p in READMES.values()]:
        links = relative_links(text)
        assert links
        for link in links:
            if link:
                assert (base / link).exists(), f"{link} does not resolve from {base}"


@case
def linked_from_adapter_readmes_and_docs():
    for h, path in READMES.items():
        assert "../../docs/HARNESS-CAPABILITIES.md" in path.read_text(), h
    assert "(HARNESS-CAPABILITIES.md)" in (ROOT / "docs" / "INSTALLATION.md").read_text()
    for rel, needle in (("README.md", "docs/HARNESS-CAPABILITIES.md"),
                        ("docs/FEATURES.md", "HARNESS-CAPABILITIES.md"),
                        ("docs/plans/MULTI-TOOL-SUPPORT.md", "../HARNESS-CAPABILITIES.md"),
                        ("site/index.html", "docs/HARNESS-CAPABILITIES.md")):
        assert needle in (ROOT / rel).read_text(), rel


@case
def generator_report_link_resolves():
    """The generators' report ends with 'see docs/HARNESS-CAPABILITIES.md'; that file exists now."""
    assert MATRIX.is_file()
    assert "docs/HARNESS-CAPABILITIES.md" in (ROOT / "adapters/runtime/wellforge_harness/contract.py").read_text()
    sample = "\n".join(C.report_for("copilot"))
    assert "see docs/HARNESS-CAPABILITIES.md" in sample


@case
def fake_not_offered():
    m = model()
    fake = next(d for d in m.decls if d.harness == "fake")
    assert fake.test_double is True and fake not in m.offered("runtime")
    text = MATRIX.read_text()
    assert not re.search(r"fake|test double|test_double|wellforge_harness/fake", text, re.I)
    for h, path in READMES.items():
        assert not re.search(r"fake\.runtime|wellforge_harness/fake", block_of(path.read_text())), h
    for rel in ("docs/INSTALLATION.md", "README.md", "site/index.html"):
        t = (ROOT / rel).read_text()
        assert not re.search(r"fake\.runtime|wellforge_harness/fake|fake runtime", t, re.I), rel
    import deterministic
    assert not any("wellforge_harness" in s or "harness" in s for s in deterministic.SCRIPTS)
    # no generated tree carries the runtime package or the double
    for gen in ("codex", "opencode", "copilot"):
        out = pathlib.Path(tempfile.mkdtemp(prefix="wf-gen-"))
        try:
            r = subprocess.run([sys.executable, str(ROOT / "adapters" / gen / "generate.py"),
                                "--out", str(out)], capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
            names = [str(p.relative_to(out)) for p in out.rglob("*")]
            assert not any("wellforge_harness" in n or "fake" in n.lower() for n in names), gen
        finally:
            shutil.rmtree(out)
    pkg = ROOT / "wellforge-codex-plugin"
    assert not any("wellforge_harness" in str(p) for p in pkg.rglob("*"))


@case
def contract_states_prose_residual():
    text = (ROOT / "adapters" / "contract" / "CONTRACT.md").read_text()
    flat = " ".join(text.split())
    assert "Free prose in a translated command, skill or guide is not checked" in flat
    assert "checks exactly two things" in flat and "no generated file other than the report" in flat
    assert "no generated tree claims more" not in flat, "the old overclaim is back"
    assert "HARNESS-CAPABILITIES.md" in text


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
    print(f"\n{len(todo) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
