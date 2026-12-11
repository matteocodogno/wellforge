"""The runtime adapter interface: the Python binding of adapters/contract/ (version 0.2.0).

Exactly seven methods and nothing else: no scheduler, no persistence, no recovery, no policy
(CONTRACT.md, "Boundaries"). A runtime adapter implements `RuntimeAdapter`; the conformance suite
drives it through this interface only.

Three rules that make the rest checkable:

* `start()` and `resume()` return only after the adapter has OBSERVED session creation. A failure
  before that point raises an `AdapterError` and no execution survives.
* The result is an execution outcome, not an evaluation outcome. It says whether the process
  ended normally; whether the work is correct is decided by independent verification (QE, the
  gates, the eval) and is never written into `Result`.
* Every event carries `source`. An adapter reports what it observed and never fabricates an event
  the harness did not send.
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Iterator, Literal, Mapping, Sequence

from . import CONTRACT_VERSION  # noqa: F401  (the version this binding implements)
from . import contract as _contract
from .contract import Declaration
from .errors import AdapterError, ErrorCode, ErrorInfo


class State(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    INTERRUPTED = "interrupted"


TERMINAL = frozenset({State.SUCCEEDED, State.FAILED, State.CANCELLED, State.TIMED_OUT,
                      State.INTERRUPTED})

# The only legal moves. A terminal state has no outgoing edge: it is final and never rewritten.
# A failure before session creation is not an edge: it raises and the execution is discarded.
TRANSITIONS: Mapping[State, frozenset[State]] = MappingProxyType({
    State.PENDING: frozenset({State.RUNNING}),
    State.RUNNING: TERMINAL,
})


def can_transition(src: State, dst: State) -> bool:
    return dst in TRANSITIONS.get(src, frozenset())


class EventType(str, Enum):
    SESSION_STARTED = "session_started"
    MESSAGE = "message"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    PERMISSION_DECISION = "permission_decision"
    USAGE = "usage"
    ERROR = "error"
    SESSION_ENDED = "session_ended"


# Only these may carry `source: adapter`: an adapter reports what it observed (an error, an end it
# detected), never a tool call or a message it did not read from the harness.
ADAPTER_SOURCED_TYPES = frozenset({EventType.ERROR, EventType.SESSION_ENDED})


class EndReason(str, Enum):
    """`session_ended.reason.code` when the end is observed by the adapter."""

    STREAM_CLOSED = "stream_closed"  # EOF with no terminal event -> interrupted
    MALFORMED_TERMINAL = "malformed_terminal"  # an unparseable final event -> interrupted
    CANCEL_REQUESTED = "cancel_requested"  # the stream ended after cancel() -> cancelled
    DEADLINE = "deadline"  # the deadline passed -> timed_out


class CancelOutcome(str, Enum):
    """What `cancel()` did. Never an error."""

    REQUESTED = "requested"  # running: the stop was issued now
    ALREADY_REQUESTED = "already_requested"  # running: an earlier cancel() already issued it
    ALREADY_TERMINAL = "already_terminal"  # terminal: nothing changed, the state is not rewritten


Isolation = Literal["none", "worktree", "sandbox"]


@dataclass(frozen=True)
class PermissionProfile:
    name: str
    allowed_tools: tuple[str, ...]  # the only tools this agent may call


@dataclass(frozen=True)
class StartRequest:
    prompt: str
    cwd: str
    agent: str | None = None  # an agent id, for example "architect"
    command: str | None = None  # a command id, for example "spec"; at most one of the two
    permissions: PermissionProfile | None = None  # None = no restriction requested
    isolation: Isolation = "none"
    timeout_s: float | None = None  # the whole execution, including session creation
    metadata: Mapping[str, str] = field(default_factory=dict)  # adapter-specific knobs

    def __post_init__(self) -> None:
        def bad(why: str) -> AdapterError:
            return AdapterError.of(ErrorCode.INVALID_REQUEST, why)

        if self.agent is not None and self.command is not None:
            raise bad("a request names an agent or a command, not both")
        if not self.prompt:
            raise bad("prompt must not be empty")
        if self.isolation not in ("none", "worktree", "sandbox"):
            raise bad(f"isolation must be none, worktree or sandbox, got {self.isolation!r}")
        if self.timeout_s is not None and self.timeout_s <= 0:
            raise bad("timeout_s must be positive")


@dataclass(frozen=True)
class Usage:
    """CUMULATIVE for the session (docs/adr/20261203-headless-session-cost-accounting.md).

    A field the harness did not report is None. It is never 0: zero would claim the harness
    reported nothing was spent.
    """

    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cost_usd: float | None = None
    cost_source: Literal["reported", "estimated"] | None = None

    def to_json(self) -> dict[str, Any]:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cache_read_tokens": self.cache_read_tokens,
                "cache_write_tokens": self.cache_write_tokens,
                "cost_usd": self.cost_usd, "cost_source": self.cost_source}


@dataclass(frozen=True)
class Event:
    seq: int
    type: EventType
    execution_id: str
    session_id: str | None
    at: str
    source: Literal["harness", "adapter"]
    data: Mapping[str, Any]

    def to_json(self) -> dict[str, Any]:
        """The wire form, validated against runtime.schema.json#/$defs/event."""
        out = {"seq": self.seq, "type": self.type.value, "execution_id": self.execution_id,
               "session_id": self.session_id, "at": self.at, "source": self.source,
               "data": dict(self.data)}
        problems = _contract.validate_wire("event", out)
        if problems:
            raise ValueError("event does not match runtime.schema.json: " + "; ".join(problems))
        return out


@dataclass(frozen=True)
class Artifact:
    path: str
    kind: Literal["file", "log"]


@dataclass(frozen=True)
class Execution:
    """Returned by start() and resume() AFTER session creation was observed."""

    execution_id: str
    session_id: str | None
    state: State  # RUNNING on return


@dataclass(frozen=True)
class Result:
    """An execution outcome ONLY. There is no task verdict here, by design (AC-2.2b)."""

    execution_id: str
    session_id: str | None
    state: State  # terminal
    exit_status: int | None
    process_succeeded: bool  # == (state is SUCCEEDED); says nothing about the work
    cancel_requested: bool  # True even when a natural terminal won the race
    started_at: str | None
    ended_at: str | None
    duration_s: float | None
    usage: Usage | None  # None = the harness reported none
    artifacts: tuple[Artifact, ...]
    error: ErrorInfo | None

    def __post_init__(self) -> None:
        if self.state not in TERMINAL:
            raise ValueError(f"a result is for a terminal state, not {self.state.value}")
        # Process success is about the process only, and an interruption is never a success.
        if self.process_succeeded != (self.state is State.SUCCEEDED):
            raise ValueError("process_succeeded is true only for the state 'succeeded'")

    def to_json(self) -> dict[str, Any]:
        out = {"execution_id": self.execution_id, "session_id": self.session_id,
               "state": self.state.value, "exit_status": self.exit_status,
               "process_succeeded": self.process_succeeded,
               "cancel_requested": self.cancel_requested, "started_at": self.started_at,
               "ended_at": self.ended_at, "duration_s": self.duration_s,
               "usage": self.usage.to_json() if self.usage else None,
               "artifacts": [{"path": a.path, "kind": a.kind} for a in self.artifacts],
               "error": self.error.to_json() if self.error else None}
        problems = _contract.validate_wire("result", out)
        if problems:
            raise ValueError("result does not match runtime.schema.json: " + "; ".join(problems))
        return out


# The seven, and only the seven.
OPERATIONS = ("declaration", "start", "events", "cancel", "resume", "usage", "result")


class RuntimeAdapter(abc.ABC):
    """What a runtime adapter provides. A capability it does not support raises
    `Unsupported(<capability>)`; it never silently does nothing and never fakes an event."""

    @abc.abstractmethod
    def declaration(self) -> Declaration:
        """This adapter's declaration (kind: runtime), as it validates against the schema."""

    @abc.abstractmethod
    def start(self, request: StartRequest) -> Execution:
        """Create the execution (PENDING), launch the harness and return once session creation
        is observed (RUNNING; `session_started` is buffered as event 0).

        A failure before session creation raises AdapterError(invalid_request |
        harness_unavailable | interrupted | timeout) and the execution does not survive (later
        calls on its id: execution_not_found). Unsupported("tool_permissions" | "isolation" |
        "timeout") for a request field whose capability is declared unsupported: checked before
        launch, never ignored silently.
        """

    @abc.abstractmethod
    def events(self, execution_id: str) -> Iterator[Event]:
        """The ordered events of an execution. Single consumer; `seq` 0..n strictly increasing;
        the first is `session_started`; exactly one `session_ended`, and it is last. The terminal
        is yielded only after the harness stream has closed, so anything read after a harness
        terminal can be reported. A second call raises AdapterError(invalid_state,
        retryable=False)."""

    @abc.abstractmethod
    def cancel(self, execution_id: str) -> CancelOutcome:
        """Stop a running execution. Idempotent: a repeat returns ALREADY_REQUESTED and a call on
        a terminal execution returns ALREADY_TERMINAL, never an error and never a state change.
        On a PENDING execution it raises AdapterError(invalid_state, retryable=True): the call
        becomes valid once the execution is running. Unsupported("cancel") when declared
        unsupported. This is session cancellation; cancelling queued work that has no execution
        yet is task cancellation and never calls the runtime."""

    @abc.abstractmethod
    def resume(self, session_id: str, prompt: str, *,
               permissions: PermissionProfile | None = None,
               timeout_s: float | None = None) -> Execution:
        """Continue a session by id, with its history. Same rules as start(); the session id is
        unchanged and `session_started` carries `resumed: true`. Unknown id: session_not_found.
        A session that already has a RUNNING execution: invalid_state, retryable=True.
        Unsupported("resume") when declared unsupported."""

    @abc.abstractmethod
    def usage(self, execution_id: str) -> Usage | None:
        """Cumulative usage for the session so far; None when nothing was reported.
        Unsupported("usage") when declared unsupported."""

    @abc.abstractmethod
    def result(self, execution_id: str) -> Result:
        """The outcome of a terminal execution (stable across calls). Until then:
        AdapterError(invalid_state, retryable=True); drain events() first."""


def terminal_events(events: Sequence[Event]) -> list[Event]:
    """The `session_ended` events in a sequence: a conforming stream has exactly one, last."""
    return [e for e in events if e.type is EventType.SESSION_ENDED]
