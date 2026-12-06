"""Canonical JSON and fingerprints — the one serialization used everywhere.

sort_keys, compact separators, UTF-8 without ASCII escaping, no NaN/Infinity. Two
equal values always serialize to the same bytes, so a fingerprint is comparable across
processes and a JSONL export is deterministic.
"""
from __future__ import annotations

import hashlib
import json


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
