"""A JSON-Schema subset validator, stdlib only, with its keyword set pinned.

The contract schemas (adapters/contract/*.schema.json) are checked by this module because the
repository takes no new dependency (docs/adr/20261204-contract-schema-subset-validator.md).
The shape of the mistake it guards against: a checker that does not implement a keyword
reports the document as valid. So an unknown keyword is an ERROR here, never a pass, and the
set of keywords that are implemented is one constant, SUPPORTED_KEYWORDS, which a test pins.

Semantics follow JSON Schema 2020-12 for the keywords listed, with two deliberate limits:
`$ref` is local only (`#` or `#/$defs/<name>`), and `format` is not supported (use `pattern`).
"""
import re

# Keywords this module implements. Adding one means adding it to `_check` AND a positive and
# a negative case to scripts/tests/harness-contract.test.py (validator matrix).
SUPPORTED_KEYWORDS = frozenset({
    "$ref", "$defs", "type", "enum", "const",
    "properties", "required", "additionalProperties", "items",
    "minItems", "minLength", "maxLength", "pattern", "minimum",
    "allOf", "if", "then",
})

# Keywords that carry no validation. `x-*` extensions are annotations too.
ANNOTATION_KEYWORDS = frozenset({
    "$schema", "$id", "$comment", "title", "description", "default", "examples",
})

# Keywords whose value is a map of name -> subschema, a single subschema, or a list of them.
_MAP_OF_SCHEMAS = ("properties", "$defs")
_ONE_SCHEMA = ("items", "if", "then")
_LIST_OF_SCHEMAS = ("allOf",)


class SchemaError(Exception):
    """The schema itself is not usable by this validator (unknown keyword, bad $ref)."""


def _is_annotation(key):
    return key in ANNOTATION_KEYWORDS or key.startswith("x-")


def unknown_keywords(schema, path="$"):
    """Every keyword in `schema` that is neither supported nor an annotation, with its path."""
    found = []
    if not isinstance(schema, dict):
        return found
    for key, value in schema.items():
        where = f"{path}.{key}"
        if key not in SUPPORTED_KEYWORDS and not _is_annotation(key):
            found.append(where)
            continue
        if key in _MAP_OF_SCHEMAS and isinstance(value, dict):
            for name, sub in value.items():
                found += unknown_keywords(sub, f"{where}.{name}")
        elif key in _ONE_SCHEMA:
            found += unknown_keywords(value, where)
        elif key in _LIST_OF_SCHEMAS and isinstance(value, list):
            for i, sub in enumerate(value):
                found += unknown_keywords(sub, f"{where}[{i}]")
        elif key == "additionalProperties" and isinstance(value, dict):
            found += unknown_keywords(value, where)
    return found


def _type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _is_type(value, name):
    actual = _type_name(value)
    if name == "number":
        return actual in ("number", "integer")
    return actual == name


def _same(a, b):
    """Equality that does not let `True == 1` through."""
    return (_type_name(a) == "boolean") == (_type_name(b) == "boolean") and a == b


def _resolve(ref, root):
    if ref == "#":
        return root
    if not ref.startswith("#/$defs/"):
        raise SchemaError(f"unsupported $ref {ref!r} (only '#' and '#/$defs/<name>')")
    name = ref[len("#/$defs/"):]
    defs = root.get("$defs", {}) if isinstance(root, dict) else {}
    if name not in defs:
        raise SchemaError(f"$ref {ref!r} does not resolve")
    return defs[name]


def _check(value, schema, root, path, problems):
    if not isinstance(schema, dict):
        raise SchemaError(f"{path}: a subschema must be an object")
    if "$ref" in schema:
        _check(value, _resolve(schema["$ref"], root), root, path, problems)
    if "type" in schema:
        wanted = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(value, t) for t in wanted):
            problems.append(f"{path}: expected {' or '.join(wanted)}, got {_type_name(value)}")
    if "enum" in schema and not any(_same(value, e) for e in schema["enum"]):
        problems.append(f"{path}: {value!r} is not one of {schema['enum']}")
    if "const" in schema and not _same(value, schema["const"]):
        problems.append(f"{path}: must be {schema['const']!r}, got {value!r}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            problems.append(f"{path}: shorter than minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            problems.append(f"{path}: longer than maxLength {schema['maxLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            problems.append(f"{path}: {value!r} does not match pattern {schema['pattern']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            problems.append(f"{path}: {value} is below minimum {schema['minimum']}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            problems.append(f"{path}: fewer than minItems {schema['minItems']}")
        if "items" in schema:
            for i, item in enumerate(value):
                _check(item, schema["items"], root, f"{path}[{i}]", problems)
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                problems.append(f"{path}: missing required property '{name}'")
        props = schema.get("properties", {})
        for name, sub in props.items():
            if name in value:
                _check(value[name], sub, root, f"{path}.{name}", problems)
        extra = schema.get("additionalProperties", True)
        if extra is not True:
            for name in value:
                if name in props:
                    continue
                if extra is False:
                    problems.append(f"{path}: unexpected property '{name}'")
                else:
                    _check(value[name], extra, root, f"{path}.{name}", problems)
    for sub in schema.get("allOf", []):
        _check(value, sub, root, path, problems)
    if "if" in schema:
        trial = []
        _check(value, schema["if"], root, path, trial)
        if not trial and "then" in schema:
            _check(value, schema["then"], root, path, problems)


def validate(instance, schema, root=None):
    """Return the list of problems `instance` has against `schema` (empty = valid).

    `root` is the document `$ref`s resolve against; it defaults to `schema`. Raises SchemaError
    when the schema uses a keyword this module does not implement: an unchecked rule must never
    look like a satisfied one.
    """
    root = schema if root is None else root
    bad = unknown_keywords(root) + (unknown_keywords(schema) if schema is not root else [])
    if bad:
        raise SchemaError("keyword(s) not supported by the validator: " + ", ".join(sorted(set(bad))))
    problems = []
    _check(instance, schema, root, "$", problems)
    return problems
