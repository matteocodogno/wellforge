#!/usr/bin/env python3
"""The harness capability contract (WF-005): schema, validator, catalogue, versions, declarations.

WHY THIS EXISTS. Each adapter README used to carry a prose table of what its harness can do, and
nothing checked a row against anything. The contract replaces those tables with data
(adapters/contract/) and this suite is what makes the data mean something: the validator that
reads the schemas must fail on a rule it does not implement (a checker that skips a rule reports
the document as valid), every capability must be stated, and a value cannot be `native`,
`emulated` or `verified` without the reference or evidence the contract demands.

Every negative case works on an in-memory copy; nothing here edits the tree.

Run: python3 scripts/tests/harness-contract.test.py [case ...]     (stdlib only)
"""
import copy
import json
import os
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "adapters" / "contract"
sys.path.insert(0, str(ROOT / "adapters" / "runtime"))

from wellforge_harness import CONTRACT_VERSION  # noqa: E402
from wellforge_harness import contract as C  # noqa: E402
from wellforge_harness import schema as S  # noqa: E402

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def md_sections(text, level):
    """{heading: body} for headings of exactly `level` hashes."""
    marker = "#" * level + " "
    out, cur, buf = {}, None, []
    for line in text.splitlines():
        if line.startswith(marker) and not line.startswith(marker + "#"):
            if cur is not None:
                out[cur] = "\n".join(buf)
            cur, buf = line[len(marker):].strip(), []
        elif line.startswith("#" * (level - 1) + " ") and level > 1 and cur is not None:
            out[cur] = "\n".join(buf)
            cur, buf = None, []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        out[cur] = "\n".join(buf)
    return out


def contract_md():
    return (CONTRACT / "CONTRACT.md").read_text(encoding="utf-8")


def h2(name):
    return md_sections(contract_md(), 2).get(name, "")


def ref(path="adapters/codex/README.md", lines="1", quote="some quote"):
    return {"kind": "file", "path": path, "lines": lines, "quote": quote}


def minimal(overrides=None, **top):
    """A valid declaration: every capability `unknown`, with a reference and `settle`."""
    caps = {c: {"level": "unknown", "verification": "declared", "provided_by": "none",
                "settle": "a live session", "references": [ref()]}
            for c in C.capability_ids()}
    d = {"contract_version": "0.1.0", "harness": "example", "display_name": "Example",
         "kind": "prompt", "test_double": False, "harness_version": "as documented 2026-12",
         "implementation": {"kind": "generator", "path": "adapters/example/generate.py"},
         "capabilities": caps}
    d.update(top)
    for cap, patch in (overrides or {}).items():
        d["capabilities"][cap] = patch
    return d


def problems_of(data):
    return C.validate_declaration(data)


def expect_problem(data, needle):
    got = problems_of(data)
    assert got, f"expected a problem containing {needle!r}, but the declaration validated"
    assert any(needle in p for p in got), f"no problem mentions {needle!r}: {got}"


def capdecl(**fields):
    base = {"level": "native", "verification": "declared", "provided_by": "harness",
            "references": [ref()]}
    base.update(fields)
    return base


# ── the validator: pinned keyword set ───────────────────────────────────────────────────
@case
def schema_keywords_supported():
    """Every keyword in the contract's schemas is implemented or an annotation."""
    files = [CONTRACT / "harness-declaration.schema.json", CONTRACT / "runtime.schema.json"]
    files += sorted((ROOT / "adapters" / "runtime" / "wellforge_harness").rglob("*.schema.json"))
    assert len(files) >= 2
    for f in files:
        bad = S.unknown_keywords(json.loads(f.read_text()))
        assert not bad, f"{f.name} uses keyword(s) the validator does not implement: {bad}"


@case
def supported_keyword_set_is_pinned():
    assert S.SUPPORTED_KEYWORDS == frozenset({
        "$ref", "$defs", "type", "enum", "const", "properties", "required",
        "additionalProperties", "items", "minItems", "minLength", "maxLength", "pattern",
        "minimum", "allOf", "if", "then"}), "SUPPORTED_KEYWORDS changed: update the matrix"


@case
def unknown_keyword_is_an_error_not_a_pass():
    for kw in ("oneOf", "format", "uniqueItems", "dependentRequired", "not"):
        try:
            S.validate({}, {"type": "object", kw: {}})
        except S.SchemaError as e:
            assert kw in str(e)
        else:
            raise AssertionError(f"unsupported keyword {kw!r} was silently accepted")
    # inside a nested subschema too, and under a $defs entry the instance never reaches
    try:
        S.validate({}, {"$defs": {"x": {"oneOf": []}}, "type": "object"})
    except S.SchemaError:
        pass
    else:
        raise AssertionError("unknown keyword under $defs was not found")
    # a property NAMED like a keyword is a property, not a keyword
    assert S.validate({"oneOf": 1}, {"properties": {"oneOf": {"type": "integer"}}}) == []


def check_kw(schema, good, bad, needle):
    assert S.validate(good, schema) == [], f"{schema}: {good!r} should be valid"
    got = S.validate(bad, schema)
    assert got and any(needle in p for p in got), f"{schema}: {bad!r} -> {got}, wanted {needle!r}"


@case
def validator_matrix():
    """Each supported keyword: at least one positive and one negative instance."""
    check_kw({"type": "string"}, "a", 1, "expected string")
    check_kw({"type": "integer"}, 1, True, "expected integer")
    check_kw({"type": "integer"}, 1, 1.5, "expected integer")
    check_kw({"type": "number"}, 1.5, "x", "expected number")
    check_kw({"type": "boolean"}, True, 1, "expected boolean")
    check_kw({"type": ["string", "null"]}, None, 3, "expected string or null")
    check_kw({"type": "array"}, [], {}, "expected array")
    check_kw({"enum": ["a", "b"]}, "a", "c", "not one of")
    check_kw({"enum": [1]}, 1, True, "not one of")
    check_kw({"enum": ["a", None]}, None, "z", "not one of")
    check_kw({"const": "x"}, "x", "y", "must be")
    check_kw({"required": ["a"]}, {"a": 1}, {}, "missing required property 'a'")
    check_kw({"properties": {"a": {"type": "integer"}}}, {"a": 1, "z": "free"}, {"a": "s"}, "$.a")
    check_kw({"additionalProperties": False, "properties": {"a": {}}}, {"a": 1}, {"a": 1, "b": 2},
             "unexpected property 'b'")
    check_kw({"additionalProperties": {"type": "integer"}, "properties": {"a": {}}},
             {"a": "x", "b": 2}, {"b": "x"}, "$.b")
    check_kw({"items": {"type": "integer"}}, [1, 2], [1, "x"], "$[1]")
    check_kw({"minItems": 1}, [1], [], "minItems")
    check_kw({"minLength": 2}, "ab", "a", "minLength")
    check_kw({"maxLength": 2}, "ab", "abc", "maxLength")
    check_kw({"pattern": "^a+$"}, "aa", "ab", "pattern")
    check_kw({"minimum": 0}, 0, -1, "minimum")
    check_kw({"allOf": [{"type": "integer"}, {"minimum": 3}]}, 3, 2, "minimum")
    # if / then: applied only when `if` holds
    cond = {"if": {"properties": {"k": {"const": 1}}, "required": ["k"]},
            "then": {"required": ["z"]}}
    assert S.validate({"k": 2}, cond) == []
    check_kw(cond, {"k": 1, "z": 0}, {"k": 1}, "missing required property 'z'")
    # $ref and $defs, local only
    ref_schema = {"$defs": {"n": {"type": "integer"}}, "properties": {"a": {"$ref": "#/$defs/n"}}}
    check_kw(ref_schema, {"a": 1}, {"a": "x"}, "expected integer")
    for bad_ref in ("#/$defs/missing", "http://elsewhere/x.json", "#/properties/a"):
        try:
            S.validate(1, {"$ref": bad_ref})
        except S.SchemaError:
            pass
        else:
            raise AssertionError(f"$ref {bad_ref!r} was accepted")
    # annotations never validate anything
    assert S.validate(1, {"title": "t", "description": "d", "x-anything": [1], "$comment": "c"}) == []


# ── the catalogue ───────────────────────────────────────────────────────────────────────
AC11_IDS = ["start", "events", "cancel", "resume", "tool_permissions", "isolation", "usage",
            "hooks.block", "hooks.ask", "subagents.parallel", "mcp"]
AC14_CATEGORIES = ["headless-execution", "lifecycle", "session", "streaming-errors", "isolation",
                   "permissions", "usage-cost", "context-extensions", "results-evidence"]


@case
def catalogue_has_ac11_ids():
    ids = C.capability_ids()
    assert len(ids) == 23 and len(set(ids)) == 23, ids
    assert set(AC11_IDS) <= set(ids), set(AC11_IDS) - set(ids)
    props = C.declaration_schema()["properties"]["capabilities"]["properties"]
    assert set(props) == set(ids), "required list and properties disagree"
    for cid, p in props.items():
        assert p.get("description"), f"{cid} has no meaning"
        assert p.get("x-category"), f"{cid} has no category"
        assert "x-exercised-in" in p, f"{cid} does not say what exercises it"


@case
def contract_md_sections_match_schema():
    """One `### `id`` section per capability in CONTRACT.md, both directions."""
    caps = md_sections("## Capabilities\n" + h2("Capabilities"), 3)
    documented = [re.fullmatch(r"`([^`]+)`", k).group(1) for k in caps if re.fullmatch(r"`[^`]+`", k)]
    assert sorted(documented) == sorted(C.capability_ids()), (
        f"in CONTRACT.md only: {sorted(set(documented) - set(C.capability_ids()))}; "
        f"in the schema only: {sorted(set(C.capability_ids()) - set(documented))}")
    for cid in C.capability_ids():
        body = caps[f"`{cid}`"]
        assert len(body.strip()) > 40, f"`{cid}` has no meaning in CONTRACT.md"
        assert f"Category: `{C.category_of(cid)}`" in body, f"`{cid}` names the wrong category"


@case
def event_types_are_the_eight():
    want = ["session_started", "message", "tool_call", "tool_result", "permission_decision",
            "usage", "error", "session_ended"]
    assert C.event_types() == want, C.event_types()
    events = h2("Events")
    for t in want:
        assert f"`{t}`" in events, f"CONTRACT.md does not describe the event type {t}"


@case
def usage_section_cites_cost_adr():
    caps = md_sections("## Capabilities\n" + h2("Capabilities"), 3)
    for text in (caps["`usage`"], h2("Usage")):
        assert "20261203" in text and "cumulative" in text.lower(), text
    assert "never `0`" in h2("Usage") or "never 0" in h2("Usage")


@case
def every_category_represented():
    schema = C.declaration_schema()
    assert sorted(C.categories(schema)) == sorted(AC14_CATEGORIES)
    used = {C.category_of(c, schema) for c in C.capability_ids(schema)}
    assert used == set(AC14_CATEGORIES), set(AC14_CATEGORIES) - used
    body = h2("Capability categories")
    for slug, title in C.categories(schema).items():
        assert f"### {title}" in body, f"CONTRACT.md has no section for category {title!r}"
        ids = [c for c in C.capability_ids(schema) if C.category_of(c, schema) == slug]
        assert ids, slug


@case
def representable_only_validates():
    """Capabilities this version has no operation for can still be declared at every level."""
    unex = C.unexercisable()
    assert {"budget", "checkpoint", "credentials", "approval_modes", "evaluation_evidence"} <= set(unex)
    over = {c: capdecl() for c in ("budget", "checkpoint", "credentials", "approval_modes",
                                   "artifacts", "evaluation_evidence")}
    assert problems_of(minimal(over)) == []


@case
def representability_implies_nothing():
    """level_of returns what the file states; a declaration missing a capability is rejected."""
    d = C.from_data(minimal({"budget": capdecl(level="native")}))
    assert d.level_of("budget") == "native"
    assert d.level_of("checkpoint") == "unknown"
    assert d.verification_of("budget") == "declared"
    # representable but not stated -> invalid, not defaulted to anything
    for cap in C.capability_ids():
        data = minimal()
        del data["capabilities"][cap]
        expect_problem(data, f"missing required property '{cap}'")
    data = minimal()
    data["capabilities"]["not_a_capability"] = capdecl()
    expect_problem(data, "unexpected property 'not_a_capability'")
    assert not hasattr(C, "default_level"), "there must be no default level"


# ── AC-1.2: levels, status, references ──────────────────────────────────────────────────
@case
def accepts_minimal_valid():
    assert problems_of(minimal()) == []
    assert problems_of(minimal({"start": capdecl(), "cancel": capdecl(level="emulated",
            provided_by="wellforge", limitation="no native stop", fallback="kill the process")})) == []


@case
def five_levels_exactly():
    assert C.LEVELS == ("native", "emulated", "partial", "unsupported", "unknown")
    assert C.declaration_schema()["$defs"]["level"]["enum"] == list(C.LEVELS)
    assert C.declaration_schema()["$defs"]["verification"]["enum"] == ["declared", "verified"]
    expect_problem(minimal({"start": capdecl(level="maybe")}), "not one of")


@case
def schema_rejects_two_levels():
    expect_problem(minimal({"start": capdecl(level=["native", "partial"])}), "$.capabilities.start.level")


@case
def schema_rejects_partial_without_limitation_or_fallback():
    for level, by in (("partial", "harness"), ("emulated", "wellforge"), ("unsupported", "none")):
        for missing, keep in (("limitation", {"fallback": "f"}), ("fallback", {"limitation": "l"}),
                              (None, {})):
            expect_problem(minimal({"start": capdecl(level=level, provided_by=by, **keep)}),
                           "missing required property '%s'" % (missing or "limitation"))
        assert problems_of(minimal({"start": capdecl(level=level, provided_by=by, limitation="l",
                                                      fallback="f")})) == []


@case
def schema_rejects_unknown_without_settle():
    base = dict(level="unknown", provided_by="none")
    expect_problem(minimal({"start": capdecl(**base)}), "missing required property 'settle'")
    assert problems_of(minimal({"start": capdecl(settle="a live pass", **base)})) == []


@case
def schema_rejects_unknown_with_verified():
    expect_problem(minimal({"start": capdecl(level="unknown", provided_by="none", settle="s",
                   verification="verified", evidence=[{"kind": "test", "path": "x"}])}),
                   "$.capabilities.start.verification: must be 'declared'")


@case
def schema_rejects_missing_references():
    """native, emulated and every other level need a reference (AC-1.2, AC-5.3)."""
    for level, by, extra in (("native", "harness", {}),
                             ("emulated", "wellforge", {"limitation": "l", "fallback": "f"}),
                             ("unknown", "none", {"settle": "s"}),
                             ("partial", "harness", {"limitation": "l", "fallback": "f"}),
                             ("unsupported", "none", {"limitation": "l", "fallback": "f"})):
        no_refs = capdecl(level=level, provided_by=by, **extra)
        del no_refs["references"]
        expect_problem(minimal({"start": no_refs}), "missing required property 'references'")
        expect_problem(minimal({"start": dict(no_refs, references=[])}), "minItems")


@case
def schema_rejects_verified_without_evidence():
    expect_problem(minimal({"start": capdecl(verification="verified")}),
                   "missing required property 'evidence'")
    expect_problem(minimal({"start": capdecl(verification="verified", evidence=[])}), "minItems")
    ok = capdecl(verification="verified", evidence=[{"kind": "test", "path": "scripts/tests/x.py"}])
    assert problems_of(minimal({"start": ok})) == []


@case
def schema_rejects_live_pass_without_date_or_version():
    ev = lambda **k: capdecl(verification="verified", evidence=[dict({"kind": "live_pass"}, **k)])
    expect_problem(minimal({"start": ev()}), "missing required property 'date'")
    expect_problem(minimal({"start": ev(date="2026-12-01")}), "missing required property 'harness_version'")
    expect_problem(minimal({"start": ev(date="yesterday", harness_version="1")}), "pattern")
    assert problems_of(minimal({"start": ev(date="2026-12-01", harness_version="2.1.0")})) == []


@case
def doc_never_verifies():
    """`doc` is a reference kind, not an evidence kind: host documentation cannot verify."""
    expect_problem(minimal({"start": capdecl(verification="verified",
                   evidence=[{"kind": "doc", "url": "https://example.com", "as_of": "2026-12-01"}])}),
                   "not one of")
    doc = {"kind": "doc", "url": "https://example.com/docs", "as_of": "2026-12-01"}
    assert problems_of(minimal({"start": capdecl(references=[doc])})) == []
    expect_problem(minimal({"start": capdecl(references=[{"kind": "doc", "url": "https://x.dev"}])}),
                   "missing required property 'as_of'")
    expect_problem(minimal({"start": capdecl(references=[{"kind": "doc", "url": "http://x.dev",
                                                          "as_of": "2026-12-01"}])}), "pattern")


@case
def schema_rejects_file_reference_without_quote():
    for drop in ("path", "lines", "quote"):
        r = ref()
        del r[drop]
        expect_problem(minimal({"start": capdecl(references=[r])}), f"missing required property '{drop}'")
    expect_problem(minimal({"start": capdecl(references=[ref(lines="a-b")])}), "pattern")
    expect_problem(minimal({"start": capdecl(references=[ref(quote="ab")])}), "minLength")


@case
def schema_rejects_output_notice_without_path():
    n = {"in": "output", "text": "a notice"}
    expect_problem(minimal({"start": capdecl(notices=[n])}), "missing required property 'path'")
    assert problems_of(minimal({"start": capdecl(notices=[dict(n, path="x/y")])})) == []
    assert problems_of(minimal({"start": capdecl(notices=[{"in": "report", "text": "a notice"}])})) == []


@case
def provided_by_consistency():
    """AC-1.5: native + wellforge and emulated + harness are rejected."""
    expect_problem(minimal({"start": capdecl(level="native", provided_by="wellforge")}),
                   "$.capabilities.start.provided_by: must be 'harness'")
    expect_problem(minimal({"start": capdecl(level="emulated", provided_by="harness",
                   limitation="l", fallback="f")}), "$.capabilities.start.provided_by: must be 'wellforge'")
    expect_problem(minimal({"start": capdecl(level="unsupported", provided_by="harness",
                   limitation="l", fallback="f")}), "must be 'none'")
    expect_problem(minimal({"start": capdecl(level="unknown", provided_by="harness", settle="s")}),
                   "must be 'none'")
    expect_problem(minimal({"start": capdecl(level="partial", provided_by="none",
                   limitation="l", fallback="f")}), "not one of")
    for by in ("harness", "wellforge"):
        assert problems_of(minimal({"start": capdecl(level="partial", provided_by=by,
                                                      limitation="l", fallback="f")})) == []


@case
def guarantees_catalogue_synced():
    """The schema's closed guarantee set equals the CONTRACT.md catalogue, both directions."""
    schema_ids = sorted(C.guarantee_ids())
    doc_ids = sorted(re.fullmatch(r"`([^`]+)`", k).group(1)
                     for k in md_sections("## G\n" + h2("WellForge guarantees"), 3)
                     if re.fullmatch(r"`[^`]+`", k))
    assert schema_ids == doc_ids, (schema_ids, doc_ids)
    expect_problem(minimal({"start": capdecl(guarantees=["made-up-guarantee"])}), "not one of")
    assert problems_of(minimal({"start": capdecl(guarantees=schema_ids)})) == []
    assert "process-not-task-success" in schema_ids and "usage-cumulative" in schema_ids


@case
def kind_and_implementation_must_agree():
    expect_problem(minimal(kind="runtime"), "must be 'module'")
    expect_problem(minimal(implementation={"kind": "module", "path": "x"}), "not one of")
    assert problems_of(minimal(kind="runtime", implementation={"kind": "module", "path": "x"})) == []
    expect_problem(minimal(kind="neither"), "not one of")


@case
def file_name_must_match():
    d = minimal()
    assert C.validate_declaration(d, source="/x/example.prompt.json") == []
    got = C.validate_declaration(d, source="/x/other.prompt.json")
    assert any("example.prompt.json" in p for p in got), got
    got = C.validate_declaration(d, source="/x/example.runtime.json")
    assert any("example.prompt.json" in p for p in got), got


# ── AC-1.3: language-agnostic, versioned ────────────────────────────────────────────────
@case
def files_are_plain_json():
    for name in ("harness-declaration.schema.json", "runtime.schema.json", "versions.json"):
        json.loads((CONTRACT / name).read_text(encoding="utf-8"))
    assert sorted(p.name for p in CONTRACT.iterdir() if p.is_file()) == [
        "CONTRACT.md", "harness-declaration.schema.json", "runtime.schema.json", "versions.json"]
    assert not list(CONTRACT.rglob("*.py")), "the contract directory is data and prose only"
    for p in (CONTRACT / "declarations").glob("*"):
        assert p.suffix == ".json", p


@case
def schema_language_agnostic():
    for name in ("harness-declaration.schema.json", "runtime.schema.json"):
        text = (CONTRACT / name).read_text(encoding="utf-8").lower()
        for banned in (".py", "python", "wellforge_harness", "dataclass"):
            assert banned not in text, f"{name} mentions {banned!r}"


@case
def unknown_version_rejected():
    for v in ("0.2.0", "1.0.0", "0.1", "latest", "0.0.9"):
        expect_problem(minimal(contract_version=v), "$.contract_version")
    assert problems_of(minimal(contract_version="0.1.0")) == []


@case
def version_sync():
    ver = CONTRACT_VERSION
    assert re.fullmatch(r"\d+\.\d+\.\d+", ver)
    assert C.declaration_schema()["x-contract-version"] == ver
    assert C.runtime_schema()["x-contract-version"] == ver
    assert C.declaration_schema()["properties"]["contract_version"]["enum"] == [ver]
    m = re.search(r"^Contract version: (\S+)$", contract_md(), re.M)
    assert m and m.group(1) == ver, m
    ledger = C.load_versions()
    last = ledger["versions"][-1]
    assert last["version"] == ver
    assert last["capabilities"] == C.capability_ids(), "the ledger's last entry != the schema's ids"
    assert C.check_ledger(ledger) == []


@case
def ledger_bump_rules():
    def led(*entries):
        return {"versions": [{"version": v, "date": "2026-12-04", "capabilities": caps, "notes": ""}
                             for v, caps in entries]}
    # before 1.0 anything may change, but versions must increase
    assert C.check_ledger(led(("0.1.0", ["a", "b"]), ("0.2.0", ["a"]))) == []
    assert C.check_ledger(led(("0.2.0", ["a"]), ("0.1.0", ["a"])))
    assert C.check_ledger(led(("0.1.0", ["a"]), ("0.1.0", ["a"])))
    # from 1.0: removing needs a major bump, adding at least a minor bump
    got = C.check_ledger(led(("1.0.0", ["a", "b"]), ("1.1.0", ["a"])))
    assert got and "removes" in got[0], got
    assert C.check_ledger(led(("1.0.0", ["a", "b"]), ("2.0.0", ["a"]))) == []
    got = C.check_ledger(led(("1.0.0", ["a"]), ("1.0.1", ["a", "b"])))
    assert got and "adds" in got[0], got
    assert C.check_ledger(led(("1.0.0", ["a"]), ("1.1.0", ["a", "b"]))) == []
    assert C.check_ledger({"versions": []})
    assert C.check_ledger(led(("v1", ["a"])))


@case
def stability_gate():
    def d(harness, kind, double):
        data = minimal(harness=harness, kind=kind, test_double=double,
                       implementation={"kind": "module" if kind == "runtime" else "generator", "path": "p"})
        return C.from_data(data)
    real_cc = d("claude-code", "runtime", False)
    real_cx = d("codex", "runtime", False)
    fake = d("fake", "runtime", True)
    prompt_cx = d("codex", "prompt", False)
    assert C.check_stability("0.1.0", []) == [], "a 0.x contract has no gate"
    for have in ([], [fake], [real_cc], [real_cc, prompt_cx], [real_cx, fake]):
        assert C.check_stability("1.0.0", have), have
    assert C.check_stability("1.0.0", [real_cc, real_cx, fake]) == []
    # and the committed tree is 0.x, so it needs neither
    decls = [C.load_declaration(p) for p in C.declaration_paths()]
    assert C.check_stability(CONTRACT_VERSION, decls) == []


# ── the runtime schema: wire shapes ─────────────────────────────────────────────────────
def event(type_, data, **kw):
    e = {"seq": 0, "type": type_, "execution_id": "exec-0001", "session_id": "s1",
         "at": "2026-01-01T00:00:00Z", "source": "harness", "data": data}
    e.update(kw)
    return e


ENDED = {"state": "succeeded", "exit_status": 0, "reason": None}
USAGE = {"input_tokens": 1, "output_tokens": 2, "cache_read_tokens": None,
         "cache_write_tokens": None, "cost_usd": None, "cost_source": None}
ERR = {"code": "harness_failed", "message": "boom", "retryable": False, "capability": None, "cause": None}
VALID_EVENTS = [
    event("session_started", {"session_id": "s1", "resumed": False}),
    event("message", {"role": "assistant", "text": "hi"}),
    event("tool_call", {"call_id": "c1", "tool": "Read", "input": {}}),
    event("tool_result", {"call_id": "c1", "ok": True}),
    event("permission_decision", {"call_id": "c1", "tool": "Bash", "decision": "deny",
                                  "enforced_by": "harness"}),
    event("usage", {"usage": USAGE}),
    event("error", {"error": ERR}, source="adapter"),
    event("session_ended", ENDED),
]


@case
def runtime_schema_accepts_the_eight_event_types():
    assert [e["type"] for e in VALID_EVENTS] == C.event_types()
    for e in VALID_EVENTS:
        assert C.validate_wire("event", e) == [], (e["type"], C.validate_wire("event", e))


@case
def runtime_schema_event_rules():
    def bad(e, needle):
        got = C.validate_wire("event", e)
        assert got and any(needle in p for p in got), f"{needle!r} not in {got}"

    bad(event("message", {"role": "assistant", "text": "x"}, source=None), "source")
    e = event("message", {"role": "assistant", "text": "x"})
    del e["source"]
    bad(e, "missing required property 'source'")
    bad(event("nonsense", {}), "not one of")
    bad(event("message", {"role": "assistant"}), "missing required property 'text'")
    bad(event("message", {"role": "assistant", "text": "x"}, source="adapter"), "not one of")
    bad(event("tool_call", {"call_id": "c1", "tool": "Read", "input": {}}, source="adapter"), "not one of")
    bad(event("permission_decision", {"call_id": "c", "tool": "t", "decision": "deny",
                                      "enforced_by": "nobody"}), "enforced_by")
    bad(event("session_ended", {"state": "pending", "exit_status": 0, "reason": None}), "not one of")
    bad(event("session_ended", {"state": "interrupted", "exit_status": None, "reason": None}), "$.data.reason")
    bad(event("session_ended", ENDED, source="adapter"), "$.data.reason")
    bad(event("error", {"error": dict(ERR, code="made_up")}, source="adapter"), "not one of")
    bad(event("error", {"error": dict(ERR, cause="x" * 4097)}, source="adapter"), "maxLength")
    bad(event("usage", {"usage": dict(USAGE, input_tokens=-1)}), "minimum")
    bad(event("message", {"role": "a", "text": "t"}, at="yesterday"), "pattern")
    bad(event("message", {"role": "a", "text": "t"}, seq=-1), "minimum")
    ok = event("session_ended", {"state": "interrupted", "exit_status": None,
               "reason": {"code": "stream_closed", "detail": "eof"}}, source="adapter")
    assert C.validate_wire("event", ok) == []


@case
def runtime_schema_result_has_no_verdict():
    res = C.runtime_schema()["$defs"]["result"]
    assert res["additionalProperties"] is False
    banned = {"success", "task_success", "verdict", "passed", "score", "correct"}
    assert not banned & set(res["properties"]), banned & set(res["properties"])
    good = {"execution_id": "e", "session_id": "s", "state": "succeeded", "exit_status": 0,
            "process_succeeded": True, "cancel_requested": False, "started_at": None,
            "ended_at": None, "duration_s": 1.5, "usage": None, "artifacts": [], "error": None}
    assert C.validate_wire("result", good) == []
    got = C.validate_wire("result", dict(good, task_success=True))
    assert any("unexpected property 'task_success'" in p for p in got), got
    got = C.validate_wire("result", dict(good, state="running"))
    assert got, "a result is only for a terminal state"
    got = C.validate_wire("result", dict(good, usage={"input_tokens": 0}))
    assert got, "usage inside a result is validated too"


@case
def runtime_schema_states_and_errors():
    defs = C.runtime_schema()["$defs"]
    assert defs["state"]["enum"] == ["pending", "running", "succeeded", "failed", "cancelled",
                                     "timed_out", "interrupted"]
    assert defs["terminal_state"]["enum"] == defs["state"]["enum"][2:]
    assert {"invalid_state", "execution_not_found", "protocol_violation", "unsupported"} <= set(
        defs["error_code"]["enum"])
    assert len(defs["error_code"]["enum"]) == 16


@case
def declaration_schema_covers_every_ac14_category_with_a_capability():
    """AC-1.4: the nine categories are representable, none of them is implemented here."""
    got = {}
    for cid in C.capability_ids():
        got.setdefault(C.category_of(cid), []).append(cid)
    assert sorted(got) == sorted(AC14_CATEGORIES)
    assert sum(len(v) for v in got.values()) == 23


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
