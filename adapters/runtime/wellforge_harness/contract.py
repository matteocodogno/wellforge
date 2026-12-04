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
    claude-code and one for codex, which is what the conformance suite was run against."""
    if parse_semver(version) < (1, 0, 0):
        return []
    real = {d.harness for d in declarations if d.kind == "runtime" and not d.test_double}
    missing = sorted({"claude-code", "codex"} - real)
    if missing:
        return [f"contract {version} is declared stable without a real runtime adapter for: "
                + ", ".join(missing)]
    return []
