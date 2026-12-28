"""The closed set of WF-008 worker error codes (plan.md §5.4).

Callers branch on `code`; `message` is for humans; `detail` carries structured context. A code
outside the set is a programming error, not a new kind of failure: add it to plan §5.4 first
(the suite pins this set to that text). WF-007 codes (`stale_lease`, `store_corrupted`, ...)
stay `forgerun.errors.StoreError` codes; the findings `untracked` and `tombstone_lost` are
findings, not errors.
"""
from __future__ import annotations

CODES = frozenset({
    "backend_unavailable", "closure_unverified", "unverifiable", "capability_unavailable",
    "host_not_trusted", "identity_mismatch", "network_policy_unsupported",
    "unrestricted_not_authorized", "unrestricted_unsafe_host", "image_unverified",
    "continuity_lost", "node_identity_mismatch", "wrong_node", "runtime_retired", "epoch_changed",
    "credential_unavailable", "credential_locked", "credential_timeout", "credential_expired",
    "credential_interactive_only", "credential_source_unsupported", "grant_reserved",
    "grant_not_declared", "grant_not_authorized", "workspace_secret_file",
    "workspace_symlink_escape", "revision_unauthorized", "revision_unreachable",
    "archive_rejected", "handoff_rejected", "required_output_missing", "termination_unverified",
    "ownership_mismatch", "tombstone_not_established", "lock_owner_unidentified", "verifier_busy",
    "attempt_sealed", "role_conflict", "retirement_refused", "cleanup_incomplete",
    "fs_unsafe_path", "disk_quota_exceeded", "timeout", "egress_not_authorized", "egress_enforcement_lost",
})


class WorkerError(Exception):
    def __init__(self, code, message, detail=None):
        if code not in CODES:
            raise ValueError("unknown worker error code: %r" % (code,))
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message
        self.detail = dict(detail) if detail else {}

    def to_dict(self):
        return {"code": self.code, "message": self.message, "detail": self.detail}
