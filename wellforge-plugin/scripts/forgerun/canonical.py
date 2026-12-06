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
