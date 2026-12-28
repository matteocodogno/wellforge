"""The closed set of WF-008B node error codes (specs/20261211-autonomous-deployment/plan.md §8).

Callers branch on `code`. `message` is for humans. `action` tells the operator what to do. `detail` carries structured
context and NEVER a credential value. A code outside the set is a programming error: add it to plan §8 first (the suite
pins this set to that text).
"""
from __future__ import annotations

CODES = frozenset({
    "artifact_unverified", "bundle_unverified", "install_unsafe", "identity_conflict", "identity_unverifiable",
    "not_root", "not_quiescent", "schema_incompatible", "credential_unavailable", "slot_refused", "profile_mismatch",
    "runtime_unavailable", "closure_unverified", "service_definition_mismatch", "unsupported_platform", "config_invalid",
    # WF-008C amendment (2026-12-14, Docker image-store compatibility): the node runtime must run the classic image store
    "image_store_unsupported", "image_store_migration_required",
    # WF-008C amendment (2026-12-22, decisions.md D1 amendment): the guest-local egress guard is not proven enforced
    "egress_guard_unverified",
    # WF-008C §7.60: the guard failed closed durably; only `forge-node egress-guard recover` re-arms it
    "egress_guard_failed_closed",
})


class NodeError(Exception):
    def __init__(self, code, message, action="", detail=None):
        if code not in CODES:
            raise ValueError("unknown node error code: %r" % (code,))
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message
        self.action = action
        self.detail = dict(detail) if detail else {}

    def to_dict(self):
        return {"code": self.code, "message": self.message, "action": self.action, "detail": self.detail}
