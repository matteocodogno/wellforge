"""The closed set of store error codes (plan.md "API contracts").

Callers branch on `code`; `message` is for humans; `detail` carries structured context.
A code outside the set is a programming error, not a new kind of failure.
"""
from __future__ import annotations

CODES = frozenset({
    "invalid_transition", "stale_lease", "lease_expired", "conflict", "not_found",
    "historical_readonly", "run_open", "plan_invalid", "schema_unsupported",
    "store_inaccessible", "store_corrupted", "settings_unverified", "busy",
    "payload_too_large", "sqlite_unsupported", "store_tracked", "trace_invalid",
    "store_relocated",
    # schema v2 (WF-008 T2, plan.md 7.3/7.4): managed-resource obligations
    "resource_obligation_open", "observation_stale", "inspector_unregistered", "attempt_sealed",
    # schema v3 (WF-009, plan 3-4): approval bindings and the run DAG
    "approval_stale", "approval_conflict", "approval_mismatch", "request_conflict", "dependency_cycle",
    # schema v4 (WF-008C A1): one-shot attempt authorizations
    "authorization_mismatch", "authorization_consumed", "authorization_expired",
})

# Codes that mean "the store itself is unavailable" (CLI exit code 3).
STORE_UNAVAILABLE = frozenset({
    "store_inaccessible", "store_corrupted", "schema_unsupported", "settings_unverified",
    "sqlite_unsupported", "store_tracked", "store_relocated",
})


class StoreError(Exception):
    def __init__(self, code, message, detail=None):
        if code not in CODES:
            raise ValueError("unknown store error code: %r" % (code,))
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message
        self.detail = dict(detail) if detail else {}

    def to_dict(self):
        return {"code": self.code, "message": self.message, "detail": self.detail}
