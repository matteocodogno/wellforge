"""Load, validate and query harness capability declarations.

The data lives in adapters/contract/ (JSON Schema + JSON declarations + CONTRACT.md). This
module adds nothing the contract does not state: it reads the schemas, runs them through
`schema.validate`, and answers questions about a declaration.

Three things stay separate (CONTRACT.md, "Representability, level, verification, outcome"):
  * representability  - the capability exists in the catalogue (`exercised_in`),
  * level             - what a declaration says (`level_of`), exactly as written,
  * verification      - `declared` or `verified` in a declaration.
Nothing here infers one from another: there are no default levels.
"""
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Mapping

from . import CONTRACT_VERSION  # noqa: F401  (re-exported for callers)
from . import schema as _schema

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
CONTRACT_DIR = os.path.join(ROOT, "adapters", "contract")
DECLARATIONS_DIR = os.path.join(CONTRACT_DIR, "declarations")

LEVELS = ("native", "emulated", "partial", "unsupported", "unknown")
VERIFICATIONS = ("declared", "verified")

_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


class DeclarationError(Exception):
    """A declaration does not validate. `problems` lists every reason."""

    def __init__(self, source, problems):
        self.source = source
        self.problems = list(problems)
        super().__init__(f"{source}: " + "; ".join(self.problems))


def _load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def declaration_schema(contract_dir=None):
    return _load_json(os.path.join(contract_dir or CONTRACT_DIR, "harness-declaration.schema.json"))


def runtime_schema(contract_dir=None):
    return _load_json(os.path.join(contract_dir or CONTRACT_DIR, "runtime.schema.json"))


def load_versions(contract_dir=None):
    return _load_json(os.path.join(contract_dir or CONTRACT_DIR, "versions.json"))


# ── the catalogue ─────────────────────────────────────────────────────────────────────
def _capability_props(schema=None):
    schema = schema or declaration_schema()
    return schema["properties"]["capabilities"]["properties"]


def capability_ids(schema=None):
    """The capability ids the schema requires, in catalogue order."""
    schema = schema or declaration_schema()
    return list(schema["properties"]["capabilities"]["required"])


def category_of(capability, schema=None):
    return _capability_props(schema)[capability]["x-category"]


def categories(schema=None):
    """Category slug -> title."""
    schema = schema or declaration_schema()
    return dict(schema["x-categories"])


def exercised_in(capability, schema=None):
    """The operation of the contract version that can exercise `capability`, or None.

    This is representability and nothing else: it says nothing about any declaration's level.
    """
    return _capability_props(schema)[capability]["x-exercised-in"]


def unexercisable(schema=None):
    """Capabilities with no operation in this contract version."""
    return [c for c in capability_ids(schema) if exercised_in(c, schema) is None]


def guarantee_ids(schema=None):
    schema = schema or declaration_schema()
    return list(schema["$defs"]["guarantee"]["enum"])


def event_types(schema=None):
    schema = schema or runtime_schema()
    return list(schema["$defs"]["event"]["properties"]["type"]["enum"])


# ── declarations ──────────────────────────────────────────────────────────────────────
def validate_declaration(data, *, source=None, contract_dir=None):
    """Problems a declaration has against the schema and the file-name rule (empty = valid)."""
    problems = _schema.validate(data, declaration_schema(contract_dir))
    if source is not None and isinstance(data, Mapping):
        want = f"{data.get('harness')}.{data.get('kind')}.json"
        if os.path.basename(source) != want:
            problems.append(f"file name {os.path.basename(source)!r} must be {want!r} "
                            "(<harness>.<kind>.json)")
    return problems


def validate_wire(name, data, contract_dir=None):
    """Validate `data` against one `$defs` shape of runtime.schema.json (event, result, ...)."""
    root = runtime_schema(contract_dir)
    return _schema.validate(data, {"$ref": f"#/$defs/{name}"}, root)


@dataclass(frozen=True)
class Declaration:
    """A validated declaration. `data` is the JSON exactly as written."""

    data: Mapping[str, Any]

    @property
    def harness(self):
        return self.data["harness"]

    @property
    def kind(self):
        return self.data["kind"]

    @property
    def test_double(self):
        return self.data["test_double"]

    @property
    def capabilities(self):
        return self.data["capabilities"]

    @property
    def execution(self):
        """The `execution` block (contract 0.2), or None when the declaration states none."""
        return self.data.get("execution")

    def level_of(self, capability):
        """The level as written. Never inferred, never defaulted."""
        return self.data["capabilities"][capability]["level"]

    def verification_of(self, capability):
        return self.data["capabilities"][capability]["verification"]


def from_data(data, *, source="<memory>"):
    problems = validate_declaration(data)
    if problems:
        raise DeclarationError(source, problems)
    return Declaration(data)


def load_declaration(path):
    data = _load_json(path)
    problems = validate_declaration(data, source=path)
    if problems:
        raise DeclarationError(path, problems)
    return Declaration(data)


def declaration_paths(contract_dir=None):
    d = os.path.join(contract_dir or CONTRACT_DIR, "declarations")
    if not os.path.isdir(d):
        return []
    return sorted(os.path.join(d, n) for n in os.listdir(d) if n.endswith(".json"))


# ── versions ──────────────────────────────────────────────────────────────────────────
def parse_semver(text):
    m = _SEMVER.match(text)
    if not m:
        raise ValueError(f"not a semver version: {text!r}")
    return tuple(int(x) for x in m.groups())


def check_ledger(ledger):
    """Problems in a version ledger. From 1.0 on, removing a capability needs a major bump and
    adding one at least a minor bump; before 1.0 anything may change, but it must be recorded."""
    problems = []
    entries = ledger.get("versions", [])
    if not entries:
        return ["ledger has no versions"]
    for entry in entries:
        try:
            parse_semver(entry["version"])
        except (ValueError, KeyError):
            problems.append(f"bad version in ledger entry {entry!r}")
            return problems
    for prev, cur in zip(entries, entries[1:]):
        a, b = parse_semver(prev["version"]), parse_semver(cur["version"])
        if b <= a:
            problems.append(f"{cur['version']} does not follow {prev['version']}")
            continue
        if a >= (1, 0, 0):
            removed = set(prev["capabilities"]) - set(cur["capabilities"])
            added = set(cur["capabilities"]) - set(prev["capabilities"])
            if removed and b[0] == a[0]:
                problems.append(f"{cur['version']} removes {sorted(removed)} without a major bump")
            if added and b[:2] == a[:2] and b[0] == a[0]:
                problems.append(f"{cur['version']} adds {sorted(added)} without a minor bump")
    return problems


def check_stability(version, declarations):
    """A version >= 1.0 needs two real (non-test-double) runtime declarations, one for
    claude-code and one for codex, and each must record a conformance run with `complete: true`
    (the `conformance` block): `ok` alone never qualifies an adapter. The declaration can only
    RECORD that run; whether the record is true is for the suite and a reviewer."""
    if parse_semver(version) < (1, 0, 0):
        return []
    real = {d.harness: d for d in declarations if d.kind == "runtime" and not d.test_double}
    problems = []
    missing = sorted({"claude-code", "codex"} - set(real))
    if missing:
        problems.append(f"contract {version} is declared stable without a real runtime adapter for: "
                        + ", ".join(missing))
    for name in sorted({"claude-code", "codex"} & set(real)):
        rec = real[name].data.get("conformance")
        if not isinstance(rec, dict) or rec.get("complete") is not True:
            problems.append(f"contract {version} is declared stable but the {name} runtime "
                            "declaration records no conformance run with complete: true")
    return problems


# ── references and evidence ───────────────────────────────────────────────────────────
# A reference a reader cannot resolve is a fault, not a style issue. `file` references name a
# path, a line range and a quote; the quote (whitespace-normalised) must occur inside those
# lines. `doc` references cannot be resolved offline and are only checked by the schema.
def _norm(text):
    return re.sub(r"\s+", " ", text).strip()


def inside(root, rel):
    """The absolute path of `rel` under `root`, or None when it would escape it."""
    full = os.path.realpath(os.path.join(root, rel))
    base = os.path.realpath(root)
    return full if full == base or full.startswith(base + os.sep) else None


_inside = inside  # the old private name, kept for callers that still use it


def _read_lines(root, rel):
    full = inside(root, rel)
    if full is None:
        return None, f"{rel!r} is outside the repository"
    if not os.path.isfile(full):
        return None, f"{rel!r} does not exist"
    with open(full, encoding="utf-8", errors="replace") as fh:
        return fh.read().splitlines(), None


def _span(spec):
    a, _, b = spec.partition("-")
    return int(a), int(b or a)


def locate_quote(lines, quote, max_span=3):
    """Every (first, last) line range, smallest span first, in which `quote` occurs and which
    starts on the line where it begins. Used to relocate a reference whose lines have moved."""
    q = _norm(quote)
    single = [(i + 1, i + 1) for i, line in enumerate(lines) if q in _norm(line)]
    if single:
        return single
    found = []
    for i in range(len(lines)):
        for span in range(2, max_span + 1):
            chunk = lines[i:i + span]
            if len(chunk) < span:
                break
            if q in _norm(" ".join(chunk)) and q not in _norm(" ".join(chunk[1:])):
                found.append((i + 1, i + span))
                break
    return found


def _entries(data):
    """(name, entry) for every part of a declaration that carries references and evidence: each
    capability, then the `execution` block (contract 0.2) under the name `execution`."""
    yield from data.get("capabilities", {}).items()
    if isinstance(data.get("execution"), dict):
        yield "execution", data["execution"]


def _each_reference(data):
    for cap, entry in _entries(data):
        for i, ref in enumerate(entry.get("references", [])):
            yield cap, i, ref


def check_references(data, root=ROOT):
    """Problems for every `file` reference that does not resolve (empty = all resolve)."""
    problems = []
    for cap, i, ref in _each_reference(data):
        if ref.get("kind") != "file":
            continue
        where = f"{cap}: references[{i}] ({ref.get('path')}:{ref.get('lines')})"
        lines, err = _read_lines(root, ref["path"])
        if err:
            problems.append(f"{where}: {err}")
            continue
        a, b = _span(ref["lines"])
        if a < 1 or b < a or b > len(lines):
            problems.append(f"{where}: lines are outside the file ({len(lines)} lines)")
            continue
        if _norm(ref["quote"]) not in _norm(" ".join(lines[a - 1:b])):
            problems.append(f"{where}: the quote {ref['quote']!r} is not in those lines")
    return problems


def check_evidence(data, root=ROOT):
    """Problems for every `test` or `recorded_session` evidence whose path does not exist."""
    problems = []
    for cap, entry in _entries(data):
        for i, ev in enumerate(entry.get("evidence", [])):
            if ev.get("kind") in ("test", "recorded_session"):
                full = inside(root, ev["path"])
                if full is None or not os.path.exists(full):
                    problems.append(f"{cap}: evidence[{i}]: {ev['path']!r} does not exist")
    return problems


def fix_references(data, root=ROOT):
    """Relocate references whose lines moved. Returns (data, problems, changed).

    A reference that already resolves is left alone, so a second run changes nothing. One that
    does not is relocated only when its quote occurs exactly once in the file; otherwise it is a
    problem to fix by hand.
    """
    fixed = json.loads(json.dumps(data))
    problems, changed = [], 0
    for cap, i, ref in _each_reference(fixed):
        if ref.get("kind") != "file":
            continue
        if not check_references({"capabilities": {cap: {"references": [ref]}}}, root):
            continue
        lines, err = _read_lines(root, ref["path"])
        if err:
            problems.append(f"{cap}: references[{i}]: {err}")
            continue
        hits = locate_quote(lines, ref["quote"])
        if len(hits) != 1:
            problems.append(f"{cap}: references[{i}] ({ref['path']}): the quote {ref['quote']!r} "
                            f"occurs {len(hits)} times; fix it by hand")
            continue
        a, b = hits[0]
        ref["lines"] = str(a) if a == b else f"{a}-{b}"
        changed += 1
    return fixed, problems, changed


def dump_declaration(data):
    """The canonical on-disk form: stable, so a fix run that changes nothing writes nothing."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def check_all(root=ROOT):
    """Validate every declaration under `root`: schema, file name, references, evidence.
    Returns {path: [problems]} with an entry for every declaration (an empty list = valid)."""
    contract_dir = os.path.join(root, "adapters", "contract")
    out = {}
    for path in declaration_paths(contract_dir):
        try:
            data = _load_json(path)
        except ValueError as exc:
            out[path] = [f"not valid JSON: {exc}"]
            continue
        problems = validate_declaration(data, source=path, contract_dir=contract_dir)
        if not problems:
            problems += check_references(data, root) + check_evidence(data, root)
        out[path] = problems
    return out


# ── the generator report (AC-2.3) ─────────────────────────────────────────────────────
# What a prompt generator prints about its own gaps, DERIVED from the harness's declaration so it
# cannot drift from it (it replaces hand-written "NOT ported" prose). `unknown` is counted, not
# described: the declaration says only that nobody has settled it.
REPORTED_LEVELS = ("emulated", "partial", "unsupported")

_REPORT_LINE = re.compile(r"^ {4}(emulated|partial|unsupported) +(\S+)  ")


def prompt_declaration_path(harness, contract_dir=None):
    return os.path.join(contract_dir or CONTRACT_DIR, "declarations", f"{harness}.prompt.json")


def report_lines(declaration, source=None):
    """The report for one declaration: every emulated, partial or unsupported capability in
    catalogue order, then the count of unknown ones. `source` is the declaration's path."""
    where = os.path.relpath(source, ROOT) if source else \
        f"{declaration.harness}.{declaration.kind}.json"
    ids = capability_ids()
    listed = [c for c in ids if declaration.level_of(c) in REPORTED_LEVELS]
    unknown = [c for c in ids if declaration.level_of(c) == "unknown"]
    width = max((len(c) for c in listed), default=0)
    lines = [f"  capabilities (contract {declaration.data['contract_version']} · {where}):"]
    for cap in listed:
        entry = declaration.capabilities[cap]
        lines.append(f"    {entry['level']:<11}  {cap:<{width}}  {entry['limitation']} "
                     f"— fallback: {entry['fallback']}")
    if unknown:
        lines.append(f"    + {len(unknown)} unknown ({', '.join(unknown)}) "
                     "— see docs/HARNESS-CAPABILITIES.md")
    return lines


def report_for(harness, contract_dir=None):
    """The report lines for `<harness>.prompt.json`. Raises DeclarationError when it is invalid."""
    path = prompt_declaration_path(harness, contract_dir)
    return report_lines(load_declaration(path), path)


def parse_report(text):
    """capability id -> level, for every capability line a report lists."""
    out = {}
    for line in text.splitlines():
        m = _REPORT_LINE.match(line)
        if m:
            out[m.group(2)] = m.group(1)
    return out
