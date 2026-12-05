"""A deterministic, offline runtime adapter that replays scripted scenarios (AC-3.1..3.3).

It is a TEST DOUBLE: its declaration says `test_double: true` and nothing offers it to a user.
It implements the whole interface from the scenarios in `fake/scenarios/`, so the conformance
suite and anything built on the contract can be tested without a harness, a network or money.

How a scenario becomes a stream
-------------------------------
* The scenario's steps are expanded into the lines a harness would write (one JSON object per
  line, or a raw line for the malformed cases) and then PARSED BACK by `_parse`, the strict reader
  a real adapter would need. So parsing is exercised, not simulated.
* Time is a virtual clock: every step has an `at`, nothing sleeps, nothing reads the wall clock.
  Timestamps are `2026-01-01T00:00:00Z + at`; execution ids are `exec-0001..` per instance.
* The stream is read lazily, as `events()` is consumed (or all at once by `settle()`, the test
  hook that stands for "the harness ran on its own"). A `cancel()` lands at the scenario's
  `cancel_at`, or at the virtual instant the stream had reached; a step after that instant is
  never read. The deadline (`timeout_s`) works the same way.

What the adapter reports (docs/adr/20261204-adapter-observed-terminal-events.md)
-------------------------------------------------------------------------------
Only what it observed: an unparseable line, EOF with no terminal, a deadline, its own cancel.
Each is an `error` and/or a `session_ended` with `source: adapter` and a structured reason. The
first harness terminal wins: the stream is read to its close before the terminal is yielded, and
anything read after it is never yielded; it is reported as ONE `protocol_violation` placed just
before the terminal. Nothing is retried: a retryable failure ends the call or the stream.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, Mapping

from .. import contract as _contract
from ..contract import Declaration
from ..errors import RETRYABLE_DEFAULT, AdapterError, ErrorCode, ErrorInfo, Unsupported
from ..interface import (TERMINAL, CancelOutcome, EndReason, Event, EventType, Execution,
                         PermissionProfile, Result, RuntimeAdapter, StartRequest, State, Usage)
from . import scenario as _scenario
from .scenario import Scenario

NAME = "fake"
DECLARATION_PATH = f"{_contract.DECLARATIONS_DIR}/fake.runtime.json"
EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)

# The capabilities each operation needs. A capability the declaration says is unsupported makes
# its operation raise Unsupported(<capability>) before anything is launched or read. A test pins
# these tables to the catalogue's `x-exercised-in`, so the fake cannot lag the contract.
OPERATION_CAPABILITIES: Mapping[str, tuple[str, ...]] = {
    "start": ("start",),
    "events": ("events", "structured_output", "errors"),
    "cancel": ("cancel",),
    "resume": ("resume",),
    "usage": ("usage",),
    "result": ("result", "artifacts"),
}
# A request field is checked only when the request uses it.
REQUEST_FIELD_CAPABILITIES: Mapping[str, str] = {
    "timeout_s": "timeout", "isolation": "isolation", "permissions": "tool_permissions"}

_NON_FATAL = {ErrorCode.MALFORMED_EVENT}  # an error event that does not explain the terminal state
_USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
                 "cost_usd", "cost_source")


def _ts(seconds: float) -> str:
    dt = EPOCH + timedelta(milliseconds=round(seconds * 1000))
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


# ── the strict reader ────────────────────────────────────────────────────────────────────
class _WireError(Exception):
    """A harness line the adapter cannot accept."""


MAX_LINE_CHARS = 1_048_576  # CONTRACT.md "Errors": a reader refuses a longer line before parsing it


def _parse(text: str) -> tuple[EventType, dict]:
    """One harness line -> (type, data), or _WireError. The harness never names `source`: that
    is the adapter's to decide, and a line that tries is malformed. A line over MAX_LINE_CHARS is
    refused before it is parsed, and a line nested deeper than the parser can follow is malformed
    too (RecursionError), never a crash."""
    if len(text) > MAX_LINE_CHARS:
        raise _WireError(f"line is {len(text)} characters, over the {MAX_LINE_CHARS} limit")
    try:
        obj = json.loads(text)
    except ValueError as exc:
        raise _WireError(f"not valid JSON: {exc}") from None
    except RecursionError:
        raise _WireError("nested too deeply to read") from None
    if not isinstance(obj, dict) or set(obj) != {"type", "data"}:
        raise _WireError("a harness line is an object with exactly the keys type and data")
    try:
        etype = EventType(obj["type"])
    except ValueError:
        raise _WireError(f"unknown event type {obj['type']!r}") from None
    probe = {"seq": 0, "type": etype.value, "execution_id": "x", "session_id": None,
             "at": _ts(0), "source": "harness", "data": obj["data"]}
    try:
        problems = _contract.validate_wire("event", probe)
    except RecursionError:
        raise _WireError("nested too deeply to validate") from None
    if problems:
        raise _WireError("; ".join(problems))
    return etype, obj["data"]


def _usage_from(d: Mapping[str, Any]) -> Usage:
    return Usage(**{k: d.get(k) for k in _USAGE_FIELDS})


def _add(a: Usage | None, b: Usage) -> Usage:
    """a + b, field by field. A field neither side reported stays None: absent is never 0."""
    def num(x, y):
        if x is None and y is None:
            return None
        total = (x or 0) + (y or 0)
        return round(total, 10) if isinstance(total, float) else total

    a = a or Usage()
    cost = num(a.cost_usd, b.cost_usd)
    return Usage(
        input_tokens=num(a.input_tokens, b.input_tokens),
        output_tokens=num(a.output_tokens, b.output_tokens),
        cache_read_tokens=num(a.cache_read_tokens, b.cache_read_tokens),
        cache_write_tokens=num(a.cache_write_tokens, b.cache_write_tokens),
        cost_usd=cost,
        cost_source=(b.cost_source if b.cost_usd is not None else a.cost_source)
        if cost is not None else None)


# ── scenario -> the lines a harness would write ──────────────────────────────────────────
@dataclass(frozen=True)
class _Line:
    at: float
    text: str | None  # None = the stream closes here


@dataclass
class _Context:
    session_id: str
    resumed: bool
    turns: int
    permissions: PermissionProfile | None


def _expand_wire(wire: Mapping[str, Any], ctx: _Context, decided: dict) -> dict:
    """Fill the shorthand a scenario may use into a complete wire event body."""
    etype = wire["type"]
    data = copy.deepcopy(dict(wire.get("data", {})))
    if etype == "session_started":
        data.setdefault("session_id", ctx.session_id)
        data.setdefault("resumed", ctx.resumed)
    elif etype == "message" and isinstance(data.get("text"), str):
        data["text"] = data["text"].replace("{turns}", str(ctx.turns))
    elif etype == "usage" and "usage" not in data:
        flat = {k: data.get(k) for k in _USAGE_FIELDS}
        if flat["cost_usd"] is not None and flat["cost_source"] is None:
            flat["cost_source"] = "reported"
        data = {"usage": flat}
    elif etype == "error" and isinstance(data.get("error"), dict):
        e = data["error"]
        e.setdefault("capability", None)
        e.setdefault("cause", None)
        if "retryable" not in e:
            e["retryable"] = RETRYABLE_DEFAULT.get(ErrorCode(e["code"]), False)
    elif etype == "session_ended":
        data.setdefault("exit_status", {"succeeded": 0, "failed": 1}.get(data.get("state")))
        data.setdefault("reason", None)
    elif etype == "permission_decision":
        if data.get("decision") == "by_profile":
            allowed = ctx.permissions is None or data.get("tool") in ctx.permissions.allowed_tools
            data["decision"] = "allow" if allowed else "deny"
        decided[data.get("call_id")] = data.get("decision")
    elif etype == "tool_result" and data.get("ok") == "by_decision":
        data["ok"] = decided.get(data.get("call_id")) == "allow"
    return {"type": etype, "data": data}


def _expand(sc: Scenario, ctx: _Context) -> list[_Line]:
    decided: dict = {}
    out = []
    for step in sc.steps:
        if step.eof:
            out.append(_Line(step.at, None))
        elif step.raw is not None:
            out.append(_Line(step.at, step.raw))
        else:
            out.append(_Line(step.at, json.dumps(_expand_wire(step.wire, ctx, decided),
                                                 sort_keys=True)))
    return out


# ── state ────────────────────────────────────────────────────────────────────────────────
@dataclass
class _Session:
    id: str
    cwd: str
    turns: int = 0  # executions that were created in this session
    usage: Usage | None = None  # cumulative for the session
    active: str | None = None  # the running execution, if any


@dataclass
class _Execution:
    id: str
    scenario: Scenario
    session_id: str
    resumed: bool
    lines: list[_Line]
    deadline: float | None
    state: State = State.PENDING
    pos: int = 0
    clock: float = 0.0
    started_at: float = 0.0
    cancel_time: float | None = None  # virtual instant of the first cancel(); None = never asked
    buffer: list[Event] = field(default_factory=list)
    events_taken: bool = False
    harness_terminal: tuple[dict, float] | None = None  # (data, at): held until the stream closes
    trailing: list[str] = field(default_factory=list)  # lines read after the harness terminal
    pending_malformed: tuple[str, str] | None = None  # (raw line, why): the final line, unreadable
    last_error: ErrorInfo | None = None
    usage_base: Usage | None = None
    usage: Usage | None = None
    result: Result | None = None
    isolation: str = "none"  # the isolation applied, reported in session_started


class FakeAdapter(RuntimeAdapter):
    """The test double. `overrides={"cancel": "unsupported"}` makes any capability unsupported
    (AC-3.2); `on_pending=callback(adapter, execution_id)` runs while an execution is PENDING."""

    def __init__(self, *, overrides: Mapping[str, str] | None = None,
                 on_pending: Callable[["FakeAdapter", str], None] | None = None,
                 scenarios: Mapping[str, Scenario] | None = None,
                 default_scenario: str = "success", resume_scenario: str = "resume_continue"):
        self._base = _contract.load_declaration(DECLARATION_PATH)
        known = set(self._base.capabilities)
        for cap, level in (overrides or {}).items():
            if cap not in known:
                raise ValueError(f"{cap!r} is not a capability of the contract")
            if level != "unsupported":
                raise ValueError(f"the fake can only be made unsupported, not {level!r}")
        self._overrides = tuple(sorted(overrides or {}))
        self._decl = self._declare()
        self._unsupported = {c for c, e in self._decl.capabilities.items()
                             if e["level"] == "unsupported"}
        self._on_pending = on_pending
        self._scenarios = dict(_scenario.load_all())
        self._scenarios.update(scenarios or {})
        self._default = default_scenario
        self._resume = resume_scenario
        self._executions: dict[str, _Execution] = {}
        self._sessions: dict[str, _Session] = {}
        self._counter = 0
        self._launch_log: list[tuple[str, str]] = []

    # ── test hooks (not part of the interface) ───────────────────────────────────────────
    @property
    def launch_log(self) -> tuple[tuple[str, str], ...]:
        """(execution_id, scenario) for every launch attempt, in order. Nothing relaunches."""
        return tuple(self._launch_log)

    def launches(self, execution_id: str | None = None) -> int:
        """How many times the harness was launched: in total, or for one execution id (an id whose
        start failed is counted too, although the execution does not survive)."""
        return len(self._launch_log) if execution_id is None else sum(
            1 for eid, _ in self._launch_log if eid == execution_id)

    def settle(self, execution_id: str) -> None:
        """The harness runs on its own to its end: the stream is buffered, nothing is consumed."""
        ex = self._get(execution_id)
        self._not_pending(ex)
        while ex.state not in TERMINAL:
            self._pump(ex)

    # ── the interface ────────────────────────────────────────────────────────────────────
    def declaration(self) -> Declaration:
        return self._decl

    def _declare(self) -> Declaration:
        if not self._overrides:
            return self._base
        data = copy.deepcopy(dict(self._base.data))
        for cap in self._overrides:
            refs = data["capabilities"][cap]["references"]
            data["capabilities"][cap] = {
                "level": "unsupported", "verification": "declared", "provided_by": "none",
                "summary": "Configured unsupported on this fake instance, to exercise the "
                           "negative paths of a conformance suite.",
                "limitation": f"This fake instance was configured without {cap}.",
                "fallback": "None: a test double. The operation raises Unsupported(" + cap + ").",
                "references": refs}
        return _contract.from_data(data, source="<fake with overrides>")

    def start(self, request: StartRequest) -> Execution:
        self._require("start", timeout=request.timeout_s is not None,
                      isolation=request.isolation != "none",
                      permissions=request.permissions is not None)
        sc = self._scenario(request.metadata.get("scenario", self._default))
        self._counter += 1
        return self._launch(sc, request.cwd, request.permissions, request.timeout_s, None,
                            request.isolation)

    def events(self, execution_id: str) -> Iterator[Event]:
        self._require("events")
        ex = self._get(execution_id)
        self._not_pending(ex)
        if ex.events_taken:
            raise AdapterError.of(ErrorCode.INVALID_STATE,
                                  "events() has a single consumer and was already called",
                                  retryable=False)
        ex.events_taken = True
        return self._iterate(ex)

    def cancel(self, execution_id: str) -> CancelOutcome:
        self._require("cancel")
        ex = self._get(execution_id)
        if ex.state is State.PENDING:
            raise AdapterError.of(ErrorCode.INVALID_STATE,
                                  "the execution is pending: cancel() is valid once it runs",
                                  retryable=True)
        if ex.state in TERMINAL:
            return CancelOutcome.ALREADY_TERMINAL
        if ex.cancel_time is not None:
            return CancelOutcome.ALREADY_REQUESTED
        at = ex.scenario.cancel_at
        ex.cancel_time = ex.clock if at is None else at
        return CancelOutcome.REQUESTED

    def resume(self, session_id: str, prompt: str, *, permissions: PermissionProfile | None = None,
               timeout_s: float | None = None) -> Execution:
        self._require("resume", timeout=timeout_s is not None, permissions=permissions is not None)
        sess = self._sessions.get(session_id)
        if sess is None:
            raise AdapterError.of(ErrorCode.SESSION_NOT_FOUND, f"no session {session_id!r}")
        if sess.active is not None:
            raise AdapterError.of(ErrorCode.INVALID_STATE,
                                  f"session {session_id!r} already has a running execution",
                                  retryable=True)
        StartRequest(prompt=prompt, cwd=sess.cwd, permissions=permissions, timeout_s=timeout_s)
        sc = self._scenario(self._resume)
        self._counter += 1
        return self._launch(sc, sess.cwd, permissions, timeout_s, sess)

    def usage(self, execution_id: str) -> Usage | None:
        self._require("usage")
        ex = self._get(execution_id)
        return None if ex.state is State.PENDING else ex.usage

    def result(self, execution_id: str) -> Result:
        self._require("result")
        ex = self._get(execution_id)
        if ex.result is None:
            raise AdapterError.of(ErrorCode.INVALID_STATE,
                                  f"the execution is {ex.state.value}: drain events() first",
                                  retryable=True)
        return ex.result

    # ── guards ───────────────────────────────────────────────────────────────────────────
    def _require(self, op: str, *, timeout=False, isolation=False, permissions=False) -> None:
        caps = list(OPERATION_CAPABILITIES[op])
        caps += [c for c, used in (("timeout", timeout), ("isolation", isolation),
                                   ("tool_permissions", permissions)) if used]
        for cap in caps:
            if cap in self._unsupported:
                raise Unsupported(cap, adapter=NAME)

    def _get(self, execution_id: str) -> _Execution:
        ex = self._executions.get(execution_id)
        if ex is None:
            raise AdapterError.of(ErrorCode.EXECUTION_NOT_FOUND, f"no execution {execution_id!r}")
        return ex

    @staticmethod
    def _not_pending(ex: _Execution) -> None:
        if ex.state is State.PENDING:
            raise AdapterError.of(ErrorCode.INVALID_STATE,
                                  "the execution is pending: the call is valid once it runs",
                                  retryable=True)

    def _scenario(self, name: str) -> Scenario:
        sc = self._scenarios.get(name)
        if sc is None:
            raise AdapterError.of(ErrorCode.INVALID_REQUEST,
                                  f"unknown scenario {name!r}; known: {sorted(self._scenarios)}")
        return sc

    # ── launch ───────────────────────────────────────────────────────────────────────────
    def _launch(self, sc: Scenario, cwd: str, permissions, timeout_s, session: _Session | None,
                isolation: str = "none"):
        eid = f"exec-{self._counter:04d}"
        if session is not None:
            sid = session.id
        elif sc.session_id and sc.session_id not in self._sessions:
            sid = sc.session_id
        else:
            sid = f"sess-{sc.name}-{self._counter:04d}"
        turns = session.turns if session is not None else 0
        ctx = _Context(sid, session is not None, turns, permissions)
        ex = _Execution(eid, sc, sid, session is not None, _expand(sc, ctx), timeout_s,
                        isolation=isolation)
        self._executions[eid] = ex  # PENDING
        try:
            if self._on_pending is not None:
                self._on_pending(self, eid)
            self._launch_log.append((eid, sc.name))
            self._open(ex, cwd)
        except AdapterError:
            del self._executions[eid]  # the execution does not survive a failure before a session
            raise
        return Execution(eid, sid, State.RUNNING)

    def _open(self, ex: _Execution, cwd: str) -> None:
        """Read the stream up to session creation. Raises before a session exists."""
        sc = ex.scenario
        if sc.launch_error:
            code = ErrorCode(sc.launch_error)
            raise AdapterError.of(code, f"the harness could not be launched ({code.value})",
                                  cause=sc.stderr)
        first = ex.lines[0] if ex.lines else None
        if first is None or first.text is None:
            raise AdapterError.of(ErrorCode.INTERRUPTED,
                                  "the harness stream closed before a session was created",
                                  cause=sc.stderr)
        if ex.deadline is not None and first.at > ex.deadline:
            raise AdapterError.of(ErrorCode.TIMEOUT,
                                  f"no session was created within {ex.deadline}s")
        try:
            etype, data = _parse(first.text)
            if etype is not EventType.SESSION_STARTED:
                raise _WireError(f"the first line is {etype.value}, not session_started")
        except _WireError as exc:
            raise AdapterError.of(ErrorCode.INTERRUPTED,
                                  f"the harness never created a session: {exc}", cause=first.text)
        sess = self._sessions.get(ex.session_id)
        if sess is None:
            sess = self._sessions[ex.session_id] = _Session(ex.session_id, cwd)
        ex.usage_base = ex.usage = sess.usage
        sess.turns += 1
        sess.active = ex.id
        ex.state = State.RUNNING
        ex.pos, ex.clock, ex.started_at = 1, first.at, first.at
        # the isolation actually applied, reported honestly (the full fake can only run "none")
        self._emit(ex, EventType.SESSION_STARTED, "harness", {**data, "isolation": ex.isolation},
                   first.at)

    # ── the stream ───────────────────────────────────────────────────────────────────────
    def _iterate(self, ex: _Execution) -> Iterator[Event]:
        i = 0
        while True:
            while i < len(ex.buffer):
                yield ex.buffer[i]
                i += 1
            if ex.state in TERMINAL:
                return
            self._pump(ex)

    def _emit(self, ex: _Execution, etype: EventType, source: str, data: dict, at: float) -> Event:
        event = Event(len(ex.buffer), etype, ex.id, ex.session_id, _ts(at), source, data)
        event.to_json()  # an event this adapter would emit must itself validate
        ex.buffer.append(event)
        if etype is EventType.ERROR:
            info = _error_info(data["error"])
            if info.code not in _NON_FATAL:
                ex.last_error = info
        return event

    def _emit_error(self, ex: _Execution, info: ErrorInfo, at: float) -> None:
        self._emit(ex, EventType.ERROR, "adapter", {"error": info.to_json()}, at)

    def _cut(self, ex: _Execution, t: float) -> str | None:
        """Whether an instant `t` lies after a cancel() or after the deadline; the earlier of the
        two wins and a cancel wins a tie."""
        cancel = ex.cancel_time is not None and t > ex.cancel_time
        deadline = ex.deadline is not None and t > ex.deadline
        if cancel and deadline:
            return "cancel" if ex.cancel_time <= ex.deadline else "deadline"
        return "cancel" if cancel else "deadline" if deadline else None

    def _pump(self, ex: _Execution) -> None:
        """Advance the harness stream by one line, or close it."""
        if ex.pos >= len(ex.lines) or ex.lines[ex.pos].text is None:
            t = ex.lines[ex.pos].at if ex.pos < len(ex.lines) else ex.clock
            cut = self._cut(ex, t)
            return self._cut_stream(ex, cut) if cut else self._close(ex, t)
        line = ex.lines[ex.pos]
        cut = self._cut(ex, line.at)
        if cut:
            return self._cut_stream(ex, cut)
        ex.pos += 1
        ex.clock = line.at
        if ex.harness_terminal is not None:
            ex.trailing.append(line.text)  # read, never yielded: reported once, before the terminal
            return
        try:
            etype, data = _parse(line.text)
        except _WireError as exc:
            if any(rest.text is not None for rest in ex.lines[ex.pos:]):
                self._emit_error(ex, ErrorInfo(
                    ErrorCode.MALFORMED_EVENT, f"a harness line could not be read: {exc}",
                    False, cause=line.text), line.at)
            else:  # the final line: the terminal that never parsed
                ex.pending_malformed = (line.text, str(exc))
            return
        if etype is EventType.SESSION_ENDED:
            ex.harness_terminal = (data, line.at)  # held until the stream has closed
            return
        if etype is EventType.USAGE:
            data = {"usage": self._cumulative(ex, _usage_from(data["usage"])).to_json()}
        self._emit(ex, etype, "harness", data, line.at)

    def _cumulative(self, ex: _Execution, reported: Usage) -> Usage:
        """The session-cumulative usage after `reported` (docs/adr/20261203-...): increments are
        added to the session's running total; cumulative values continue from the base the
        session had when this execution began."""
        sess = self._sessions[ex.session_id]
        total = _add(sess.usage if ex.scenario.usage_mode == "increment" else ex.usage_base,
                     reported)
        sess.usage = ex.usage = total
        return total

    def _cut_stream(self, ex: _Execution, cut: str) -> None:
        if ex.harness_terminal is not None:
            return self._finish_harness(ex)  # the harness had already said how it ended
        if cut == "cancel":
            at = max(ex.cancel_time, ex.clock)
            return self._terminate(ex, State.CANCELLED, None, at, EndReason.CANCEL_REQUESTED,
                                   f"cancel() landed at {ex.cancel_time}s; no terminal event had "
                                   "been read")
        at = max(ex.deadline, ex.clock)
        self._emit_error(ex, ErrorInfo(ErrorCode.TIMEOUT,
                                       f"the deadline of {ex.deadline}s passed with no terminal "
                                       "event", True), at)
        self._terminate(ex, State.TIMED_OUT, None, at, EndReason.DEADLINE,
                        f"no terminal event within {ex.deadline}s")

    def _close(self, ex: _Execution, t: float) -> None:
        """The stream closed on its own."""
        if ex.harness_terminal is not None:
            return self._finish_harness(ex)
        at = max(t, ex.clock)
        if ex.pending_malformed is not None:
            raw, why = ex.pending_malformed
            self._emit_error(ex, ErrorInfo(ErrorCode.MALFORMED_RESULT,
                                           f"the final harness event could not be read: {why}",
                                           False, cause=raw), at)
            return self._terminate(ex, State.INTERRUPTED, None, at, EndReason.MALFORMED_TERMINAL,
                                   "the final event of the stream was unreadable")
        self._emit_error(ex, ErrorInfo(ErrorCode.INTERRUPTED,
                                       "the harness stream closed with no terminal event", True,
                                       cause=ex.scenario.stderr), at)
        self._terminate(ex, State.INTERRUPTED, None, at, EndReason.STREAM_CLOSED,
                        "the stream closed before any terminal event")

    def _finish_harness(self, ex: _Execution) -> None:
        data, at = ex.harness_terminal
        if ex.trailing:
            n = len(ex.trailing)
            self._emit_error(ex, ErrorInfo(ErrorCode.PROTOCOL_VIOLATION,
                                           f"{n} line(s) after the terminal event", False,
                                           cause=ex.trailing[0]), at)
        self._end(ex, State(data["state"]), data, "harness", at, harness_reported=True)

    def _terminate(self, ex: _Execution, state: State, exit_status, at: float, code: EndReason,
                   detail: str) -> None:
        data = {"state": state.value, "exit_status": exit_status,
                "reason": {"code": code.value, "detail": detail}}
        self._end(ex, state, data, "adapter", at, harness_reported=False)

    def _end(self, ex: _Execution, state: State, data: dict, source: str, at: float, *,
             harness_reported: bool) -> None:
        self._emit(ex, EventType.SESSION_ENDED, source, data, at)
        ex.state = state
        self._sessions[ex.session_id].active = None
        error = ex.last_error if state in (State.FAILED, State.TIMED_OUT, State.INTERRUPTED) else None
        ex.result = Result(
            execution_id=ex.id, session_id=ex.session_id, state=state,
            exit_status=data["exit_status"], process_succeeded=state is State.SUCCEEDED,
            cancel_requested=ex.cancel_time is not None, started_at=_ts(ex.started_at),
            ended_at=_ts(at), duration_s=round(at - ex.started_at, 3), usage=ex.usage,
            artifacts=ex.scenario.artifacts if harness_reported else (), error=error)


def _error_info(d: Mapping[str, Any]) -> ErrorInfo:
    return ErrorInfo(ErrorCode(d["code"]), d["message"], d["retryable"], d.get("capability"),
                     d.get("cause"))
