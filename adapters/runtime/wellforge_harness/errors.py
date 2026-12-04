"""Structured errors of the runtime interface (adapters/contract/CONTRACT.md, "Errors").

Every failure a runtime adapter reports is an `ErrorInfo`: a code from a CLOSED set, a message,
whether the call is retryable, the capability it concerns (for `unsupported`) and the raw cause
where there is one. `retryable` has one meaning, the same everywhere:

    the same call may succeed after a relevant state transition: of the execution
    (pending -> running), of the harness (installed, authenticated) or of time (a rate window,
    a new launch).

It never means "retry immediately" or "retry indefinitely", and no adapter retries on its own:
a retryable error ends the call or the stream and the caller decides. Retry policy belongs to a
future scheduler (docs/adr/20261204-retryable-means-after-a-state-transition.md).
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping

CAUSE_LIMIT = 4096  # raw harness text is truncated: it can hold paths and tokens


class ErrorCode(str, Enum):
    """The closed set. Mirrors runtime.schema.json#/$defs/error_code (a test pins both)."""

    UNSUPPORTED = "unsupported"
    INVALID_REQUEST = "invalid_request"
    INVALID_STATE = "invalid_state"
    EXECUTION_NOT_FOUND = "execution_not_found"
    SESSION_NOT_FOUND = "session_not_found"
    HARNESS_UNAVAILABLE = "harness_unavailable"
    HARNESS_FAILED = "harness_failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    MALFORMED_EVENT = "malformed_event"
    MALFORMED_RESULT = "malformed_result"
    PROTOCOL_VIOLATION = "protocol_violation"  # a duplicate terminal, or events after the terminal
    PERMISSION_DENIED = "permission_denied"
    RATE_LIMITED = "rate_limited"
    INTERNAL = "internal"


# The default `retryable` per code. `invalid_state` is deliberately absent: it is set per case,
# True only where a transition of this execution or session can make the call valid (CONTRACT.md,
# "Operations per state").
RETRYABLE_DEFAULT: Mapping[ErrorCode, bool] = MappingProxyType({
    ErrorCode.HARNESS_UNAVAILABLE: True,
    ErrorCode.TIMEOUT: True,
    ErrorCode.INTERRUPTED: True,
    ErrorCode.RATE_LIMITED: True,
    ErrorCode.UNSUPPORTED: False,
    ErrorCode.INVALID_REQUEST: False,
    ErrorCode.EXECUTION_NOT_FOUND: False,
    ErrorCode.SESSION_NOT_FOUND: False,
    ErrorCode.HARNESS_FAILED: False,
    ErrorCode.MALFORMED_EVENT: False,
    ErrorCode.MALFORMED_RESULT: False,
    ErrorCode.PROTOCOL_VIOLATION: False,
    ErrorCode.PERMISSION_DENIED: False,
    ErrorCode.CANCELLED: False,
    ErrorCode.INTERNAL: False,
})


def truncate_cause(cause: str | None) -> str | None:
    if cause is None or len(cause) <= CAUSE_LIMIT:
        return cause
    return cause[:CAUSE_LIMIT]


@dataclass(frozen=True)
class ErrorInfo:
    code: ErrorCode
    message: str
    retryable: bool
    capability: str | None = None
    cause: str | None = None  # raw harness text, truncated to CAUSE_LIMIT; never committed as evidence

    def __post_init__(self) -> None:
        if not isinstance(self.code, ErrorCode):
            raise TypeError(f"code must be an ErrorCode, got {self.code!r}")
        if not isinstance(self.retryable, bool):
            raise TypeError("retryable must be a bool")
        object.__setattr__(self, "cause", truncate_cause(self.cause))

    def to_json(self) -> dict[str, Any]:
        return {"code": self.code.value, "message": self.message, "retryable": self.retryable,
                "capability": self.capability, "cause": self.cause}


class AdapterError(Exception):
    """A structured failure of a call. `info` is the whole story; `str()` is for humans."""

    def __init__(self, info: ErrorInfo):
        super().__init__(f"{info.code.value}: {info.message}")
        self.info = info

    @classmethod
    def of(cls, code: ErrorCode, message: str, *, retryable: bool | None = None,
           capability: str | None = None, cause: str | None = None) -> "AdapterError":
        """Build an error with the code's default `retryable`.

        `invalid_state` has no default: the caller must say whether a transition can make the
        call valid, because that is the whole meaning of retryable.
        """
        if retryable is None:
            if code not in RETRYABLE_DEFAULT:
                raise ValueError(f"{code.value} has no default retryable; pass it explicitly")
            retryable = RETRYABLE_DEFAULT[code]
        return cls(ErrorInfo(code, message, retryable, capability, cause))


class Unsupported(AdapterError):
    """A capability the adapter does not support. It names the capability and never silently
    does nothing."""

    def __init__(self, capability: str, *, adapter: str):
        self.capability = capability
        self.adapter = adapter
        super().__init__(ErrorInfo(ErrorCode.UNSUPPORTED,
                                   f"{adapter} does not support {capability}", False,
                                   capability=capability))

    def __str__(self) -> str:
        return f"Unsupported({self.capability})"
