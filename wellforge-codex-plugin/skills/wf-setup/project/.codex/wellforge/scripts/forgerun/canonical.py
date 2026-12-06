"""Canonical JSON and fingerprints — the one serialization used everywhere.

sort_keys, compact separators, UTF-8 without ASCII escaping, no NaN/Infinity. Two
equal values always serialize to the same bytes, so a fingerprint is comparable across
processes and a JSONL export is deterministic.
"""
from __future__ import annotations

import hashlib
import json
import re


def dumps(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def dumps_bytes(value) -> bytes:
    return dumps(value).encode("utf-8")


def sha256_hex(data) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def fingerprint(value) -> str:
    return sha256_hex(dumps_bytes(value))


def request_fingerprint(operation, payload) -> str:
    """The fingerprint a request is recorded and compared by (AC-5.2): the operation's name and
    its arguments - everything except the `request_id` itself, exactly as the caller passed them
    (a defaulted argument stays `None`, it is not replaced by what the store resolved it to).
    Equal payloads fingerprint equally whatever the key order; a different operation never
    matches, so one id cannot stand for two different calls. A fingerprint compares payloads
    under an id; it is never an identity (docs/adr/20261206-three-idempotency-mechanisms.md)."""
    return fingerprint({"operation": operation, "payload": payload})


def digest(data) -> str:
    """Hex digest of bytes (or text) - the content hash used for fingerprints of raw input."""
    return sha256_hex(data)


# ── untrusted JSON text ───────────────────────────────────────────────────────────────────────
_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|[\[\]{}]', re.S)


def too_deep(text, limit):
    """True when `{`/`[` nest deeper than `limit` (strings skipped). Decided before any parse:
    what the parser does with deep input depends on the build (the C decoder raises
    RecursionError on one and returns a 100,000-level structure on another, with a large thread
    stack). A limit of our own is the same answer on both."""
    if text.count("{") + text.count("[") <= limit:
        return False
    depth = 0
    for m in _TOKEN.finditer(text):
        ch = m.group()
        if ch in "[{":
            depth += 1
            if depth > limit:
                return True
        elif ch in "]}":
            depth -= 1
    return False


def _no_constant(name):
    raise ValueError("%s is not a JSON number" % name)


def loads_strict(text, max_depth=64):
    """json.loads for input from outside: no NaN/Infinity, nesting at most `max_depth`. Anything
    else wrong is a ValueError (RecursionError included), never another exception type."""
    if too_deep(text, max_depth):
        raise ValueError("nests deeper than %d levels" % max_depth)
    try:
        return json.loads(text, parse_constant=_no_constant)
    except RecursionError:
        raise ValueError("nests too deeply")
