"""The runtime conformance suite (AC-4.1, AC-4.2, AC-4.4, AC-4.5).

It checks a runtime adapter against ITS OWN declaration:

* a capability declared `native`, `emulated` or `partial` gets its behaviour cases (R*, T*, L*) and
  a "never raises Unsupported" case (S*);
* a capability declared `unsupported` must raise `Unsupported(<capability>)` (U*): both directions
  of AC-4.2;
* a capability declared `unknown` fails (K*): a runtime adapter is code and can be tested, so it
  must state its level;
* a capability that no operation of this contract version can exercise is `not_exercised` at every
  level (N*): representing a capability says nothing about whether it works.

The suite is reusable unchanged: it takes a `RuntimeFixture` the ADAPTER supplies (a factory that
returns a fresh adapter, its declaration, and the requests that drive each scenario). It imports
the interface, never an adapter. Every case calls the factory afresh and nothing is retried.
"""
from __future__ import annotations

import contextlib
import dataclasses
import importlib
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from .. import contract as _contract
from ..errors import RETRYABLE_DEFAULT, AdapterError, ErrorCode, Unsupported
from ..interface import (TERMINAL, Artifact, ADAPTER_SOURCED_TYPES, CancelOutcome, EventType, Event,
                         PermissionProfile, RuntimeAdapter, StartRequest, State, can_transition)
from .report import CaseResult, SuiteReport, make_report

SUPPORTED = ("native", "emulated", "partial")
# Keys a task verdict would hide under; a result must carry none of them (AC-2.2b).
VERDICT_KEYS = {"success", "task_success", "verdict", "passed", "score", "correct", "ok", "outcome"}


@dataclass(frozen=True)
class RuntimeFixture:
    """What an adapter supplies so the suite can drive it. Adapter-specific setup lives here, with
    the adapter, never in the suite."""

    factory: Callable[[], RuntimeAdapter]  # a fresh, isolated adapter per case
    declaration: _contract.Declaration  # must equal factory().declaration()
    probes: Mapping[str, StartRequest]  # "basic", "long_running", "denied_tool", "resume_seed",
    #                                     "timeout", "interrupted", "malformed_terminal",
    #                                     "duplicate_terminal", "cancel_race": each optional; a
    #                                     missing probe makes its case not_exercised
    resume_prompt: str
    resume_kept_history: Callable[[Sequence[Event], Sequence[Event]], bool]
    denied_tool: str
    harness_transcript: Callable[[str], Sequence[EventType]] | None = None
    # probe key -> the harness-sourced event types the adapter was fed (scripted or recorded);
    # None (a live adapter) -> the fabrication check is not_exercised
    factory_with_pending_hook: Callable[[Callable[[RuntimeAdapter, str], None]],
                                        RuntimeAdapter] | None = None
    # None -> the cancel-while-pending case is not_exercised
    expected_artifacts: Sequence[Artifact] | None = None
    # the artifacts the "basic" probe's run must put in result().artifacts, as the scripted or
    # recorded harness produced them; None or empty -> no probe declares any, so `artifacts` is
    # never covered (it stays in lacking_coverage): an empty result proves nothing.


class NotExercised(Exception):
    """The case could not run: a probe, a hook or a capability it needs is missing."""


class NetworkBlocked(AssertionError):
    """A conformance run attempted a network call."""


class _Blocked:
    """Whether the network block fired during a case. The exception an adapter's own code may
    swallow; this flag it cannot."""
    attempted: str | None = None


@contextlib.contextmanager
def _network_blocked(block: bool):
    """Make a network attempt fail the case. `socket` is imported dynamically on purpose: this
    package imports no network module (a static test pins that), and here the module is only used
    to FORBID a connection.

    Patched: socket.socket.connect / connect_ex / sendto, socket.create_connection and
    socket.getaddrinfo (name resolution is egress too). Every blocked attempt sets a flag, and the
    case fails after it returns even when the adapter swallowed the exception.

    NOT covered, by design of an in-process guard: egress from a subprocess or any other process the
    adapter spawns, and a call through a reference to the original function that was taken before
    the block (`from socket import getaddrinfo`). The block catches the in-process attempt a test
    double or a thin adapter makes; keeping a live harness off the network is the harness's job,
    and a live adapter is run with `allow_network=True` precisely because it must reach it."""
    state = _Blocked()
    if not block:
        yield state
        return
    sock = importlib.import_module("socket")

    def refuse(*args, **kwargs):
        state.attempted = state.attempted or "a network call"
        raise NetworkBlocked("a conformance case attempted a network connection; the suite makes "
                             "no network call and no paid call")

    cls_names = ("connect", "connect_ex", "sendto")
    saved_cls = {n: (n in vars(sock.socket), getattr(sock.socket, n)) for n in cls_names}
    saved_mod = {n: getattr(sock, n) for n in ("create_connection", "getaddrinfo")}
    for n in cls_names:
        setattr(sock.socket, n, refuse)
    for n in saved_mod:
        setattr(sock, n, refuse)
    try:
        yield state
    finally:
        for n, (own, orig) in saved_cls.items():
            if own:
                setattr(sock.socket, n, orig)
            else:
                delattr(sock.socket, n)
        for n, orig in saved_mod.items():
            setattr(sock, n, orig)


# ── case plumbing ────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class _Case:
    id: str
    title: str
    capability: str | None
    fn: Callable[["_Ctx"], str]
    needs: tuple[str, ...] = ()  # other capabilities that must be supported, else not_exercised
    generated: bool = False  # a per-capability case (U, S, N, K): it speaks for its capability
    counts: bool = True  # False: a corner case that does not show the capability works (L2)
    also: tuple[str, ...] = ()  # further capabilities this behaviour case exercises (completeness)


class _Ctx:
    def __init__(self, fx: RuntimeFixture):
        self.fx = fx
        self.decl = fx.declaration

    def supported(self, cap: str) -> bool:
        return self.decl.level_of(cap) in SUPPORTED

    def adapter(self) -> RuntimeAdapter:
        return self.fx.factory()

    def probe(self, key: str) -> StartRequest:
        req = self.fx.probes.get(key)
        if req is None:
            raise NotExercised(f"the fixture has no probe {key!r}")
        return req

    def run(self, adapter: RuntimeAdapter, req: StartRequest):
        """Start, then drain: (execution, events)."""
        ex = adapter.start(req)
        return ex, list(adapter.events(ex.execution_id))

    def run_probe(self, key: str, adapter: RuntimeAdapter | None = None):
        adapter = adapter or self.adapter()
        ex, ev = self.run(adapter, self.probe(key))
        return adapter, ex, ev

    def present_probes(self) -> list[str]:
        return [k for k in PROBE_KEYS if k in self.fx.probes]


PROBE_KEYS = ("basic", "long_running", "denied_tool", "resume_seed", "timeout", "interrupted",
              "malformed_terminal", "duplicate_terminal", "cancel_race")

_CASES: list[_Case] = []


def _case(id: str, title: str, cap: str | None, needs: tuple[str, ...] = (),
          also: tuple[str, ...] = (), counts: bool = True):
    def deco(fn):
        _CASES.append(_Case(id, title, cap, fn, needs, counts=counts, also=also))
        return fn
    return deco


def _expect(cond: bool, why: str) -> None:
    if not cond:
        raise AssertionError(why)


def _terminal(events: Sequence[Event]) -> Event:
    ends = [e for e in events if e.type is EventType.SESSION_ENDED]
    _expect(len(ends) >= 1, "the stream has no session_ended")
    return ends[-1]


def _raises_info(fn: Callable[[], Any]):
    try:
        fn()
    except AdapterError as exc:
        return exc.info
    return None


# ── R: behaviour of each supported capability ────────────────────────────────────────────
@_case("R0", "the declaration is valid, kind runtime, and the adapter's own", None)
def _r0(c: _Ctx) -> str:
    data = c.decl.data
    problems = _contract.validate_declaration(data)
    _expect(not problems, f"the declaration does not validate: {problems[:3]}")
    _expect(c.decl.kind == "runtime", f"kind is {c.decl.kind!r}, not 'runtime'")
    own = c.adapter().declaration()
    _expect(own.data == data, "fixture.declaration differs from factory().declaration()")
    return "valid, runtime, equals adapter.declaration()"


@_case("R1", "start returns a running execution; event 0 is session_started", "start",
       ("events",))
def _r1(c: _Ctx) -> str:
    a = c.adapter()
    ex = a.start(c.probe("basic"))
    _expect(bool(ex.execution_id), "execution_id is empty")
    _expect(ex.state is State.RUNNING, f"start() returned state {ex.state.value}, not running")
    ev = list(a.events(ex.execution_id))
    _expect(bool(ev) and ev[0].type is EventType.SESSION_STARTED, "event 0 is not session_started")
    _expect(ev[0].source == "harness", "session_started is not harness-sourced")
    _expect(bool(ev[0].session_id) and ev[0].data.get("session_id") == ev[0].session_id,
            "session_started has no session id")
    return "running on return, session_started first"


@_case("R2", "events are ordered, valid and the lifecycle moves along TRANSITIONS", "events",
       ("start", "result"), also=("structured_output",))
def _r2(c: _Ctx) -> str:
    a, ex, ev = c.run_probe("basic")
    _expect([e.seq for e in ev] == list(range(len(ev))), f"seq is {[e.seq for e in ev]}")
    for e in ev:
        e.to_json()  # raises when the event is not valid against runtime.schema.json
    _expect(can_transition(State.PENDING, ex.state), "start() did not leave PENDING for RUNNING")
    state = a.result(ex.execution_id).state
    _expect(state in TERMINAL and can_transition(State.RUNNING, state),
            f"{state.value} is not reachable from running")
    return f"{len(ev)} events, seq 0..{len(ev) - 1}, schema-valid"


@_case("R3", "errors use a closed code and the documented retryable", "errors",
       ("start", "events"))
def _r3(c: _Ctx) -> str:
    seen = 0

    def check(code: str, retryable: Any, where: str) -> None:
        nonlocal seen
        seen += 1
        try:
            ec = ErrorCode(code)
        except ValueError:
            raise AssertionError(f"{where}: {code!r} is not in the closed error set") from None
        _expect(isinstance(retryable, bool), f"{where}: retryable is not a bool")
        if ec is not ErrorCode.INVALID_STATE:
            _expect(retryable is RETRYABLE_DEFAULT[ec],
                    f"{where}: {code} retryable={retryable}, documented {RETRYABLE_DEFAULT[ec]}")

    for key in c.present_probes():
        _, _, ev = c.run_probe(key)
        for e in ev:
            if e.type is EventType.ERROR:
                err = e.data["error"]
                check(err["code"], err["retryable"], f"probe {key}")
    a = c.adapter()
    for call in (lambda: a.events("exec-unknown"), lambda: a.result("exec-unknown")):
        info = _raises_info(call)
        if info is not None and info.code is not ErrorCode.UNSUPPORTED:
            check(info.code.value, info.retryable, "unknown execution id")
    if not seen:
        raise NotExercised("no probe produced an error and no error call could be made")
    return f"{seen} errors checked"


@_case("R4", "cancel after session_started ends cancelled with reason cancel_requested", "cancel",
       ("start", "events", "result"))
def _r4(c: _Ctx) -> str:
    a = c.adapter()
    ex = a.start(c.probe("long_running"))
    _expect(a.cancel(ex.execution_id) is CancelOutcome.REQUESTED, "first cancel() was not REQUESTED")
    end = _terminal(list(a.events(ex.execution_id)))
    _expect(end.data["state"] == "cancelled", f"ended {end.data['state']}, not cancelled")
    reason = end.data.get("reason") or {}
    _expect(reason.get("code") == "cancel_requested", f"reason is {reason!r}")
    _expect(a.result(ex.execution_id).state is State.CANCELLED, "result().state is not cancelled")
    return "cancelled / cancel_requested"


@_case("R5", "the deadline ends the execution timed_out with reason deadline", "timeout",
       ("start", "events", "result"))
def _r5(c: _Ctx) -> str:
    a, ex, ev = c.run_probe("timeout")
    end = _terminal(ev)
    _expect(end.data["state"] == "timed_out", f"ended {end.data['state']}, not timed_out")
    _expect((end.data.get("reason") or {}).get("code") == "deadline", "reason is not deadline")
    _expect(a.result(ex.execution_id).state is State.TIMED_OUT, "result().state is not timed_out")
    return "timed_out / deadline"


def _usage_values(events: Sequence[Event]) -> list[dict]:
    return [e.data["usage"] for e in events if e.type is EventType.USAGE]


@_case("R6", "resume keeps the session id and its history", "resume", ("start", "events"))
def _r6(c: _Ctx) -> str:
    a, ex, seed = c.run_probe("resume_seed")
    sid = ex.session_id
    new = a.resume(sid, c.fx.resume_prompt)
    cont = list(a.events(new.execution_id))
    _expect(new.session_id == sid, f"resume() returned session {new.session_id!r}, not {sid!r}")
    _expect(cont[0].type is EventType.SESSION_STARTED and cont[0].data.get("resumed") is True,
            "the resumed stream does not begin with session_started{resumed: true}")
    _expect(cont[0].session_id == sid and cont[0].data.get("session_id") == sid,
            "the resumed session_started names another session")
    _expect(c.fx.resume_kept_history(seed, cont), "the resumed session did not keep its history")
    return "same session id, resumed=true, history kept"


_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cost_usd")


@_case("R7", "usage is cumulative, never decreases, and absent is None", "usage",
       ("start", "events"))
def _r7(c: _Ctx) -> str:
    a = c.adapter()
    if c.supported("resume") and "resume_seed" in c.fx.probes:
        ex, seed = c.run(a, c.probe("resume_seed"))
        new = a.resume(ex.session_id, c.fx.resume_prompt)
        runs = [(ex, seed), (new, list(a.events(new.execution_id)))]
    else:
        ex, ev = c.run(a, c.probe("basic"))
        runs = [(ex, ev)]
    last: dict[str, Any] = {}
    n = 0
    for ex, ev in runs:
        for u in _usage_values(ev):
            n += 1
            for f in _FIELDS:
                v = u.get(f)
                if last.get(f) is not None:
                    _expect(v is not None and v >= last[f], f"{f} went from {last[f]} to {v}")
                if v is not None:
                    last[f] = v
        got = a.usage(ex.execution_id)
        vals = _usage_values(ev)
        if vals:
            _expect(got is not None and all(getattr(got, f) == vals[-1].get(f) for f in _FIELDS),
                    "usage() differs from the last usage event")
        elif ex is runs[0][0]:
            _expect(got is None, "usage() reports values although no usage event was seen")
    if not n:
        raise NotExercised("the probes produced no usage event")
    return f"{n} usage events, non-decreasing"


@_case("R8", "a tool outside the permission profile ends in a denied permission_decision",
       "tool_permissions", ("start", "events"))
def _r8(c: _Ctx) -> str:
    a, ex, ev = c.run_probe("denied_tool")
    calls = {e.data["call_id"] for e in ev if e.type is EventType.TOOL_CALL
             and e.data.get("tool") == c.fx.denied_tool}
    denials = [e for e in ev if e.type is EventType.PERMISSION_DECISION
               and e.data.get("tool") == c.fx.denied_tool]
    _expect(bool(calls), f"the probe never called {c.fx.denied_tool}")
    _expect(bool(denials) and all(d.data["decision"] == "deny" for d in denials),
            f"a call to {c.fx.denied_tool} outside the profile was not denied")
    _expect(all(d.data["call_id"] in calls for d in denials), "a denial names another call")
    # provenance: who enforced it must be stated, and must agree with the declaration
    by = {d.data.get("enforced_by") for d in denials}
    _expect(by <= {"harness", "wellforge"}, f"a denial's enforced_by is {sorted(map(str, by))}, "
            "not harness or wellforge")
    provided = c.decl.data["capabilities"]["tool_permissions"]["provided_by"]
    want = "harness" if provided == "harness" else "wellforge"
    _expect(by == {want}, f"tool_permissions is provided_by {provided!r}, so a denial is "
            f"enforced_by {want!r}, but the adapter reported {sorted(by)}: a WellForge denial "
            "must not be passed off as the harness's, nor the reverse")
    return f"{c.fx.denied_tool} denied, enforced_by {want}"


@_case("R9", "the isolation applied is the isolation requested", "isolation", ("start", "events"))
def _r9(c: _Ctx) -> str:
    base = c.probe("basic")
    for want in ("worktree", "sandbox"):
        a = c.adapter()
        ex, ev = c.run(a, dataclasses.replace(base, isolation=want))
        _expect(ex.state is State.RUNNING and bool(ev) and ev[-1].type is EventType.SESSION_ENDED,
                f"a request with isolation {want} did not run to a terminal event")
        got = ev[0].data.get("isolation") if ev and ev[0].type is EventType.SESSION_STARTED else None
        _expect(got == want, f"isolation {want} was requested but session_started reports "
                f"{got!r}: an adapter declaring isolation reports the isolation it applied")
    return "session_started reports the requested isolation (worktree, sandbox)"


@_case("R10", "the result agrees with the terminal event and carries no task verdict", "result",
       ("start", "events"))
def _r10(c: _Ctx) -> str:
    a, ex, ev = c.run_probe("basic")
    r = a.result(ex.execution_id)
    _expect(r.state.value == _terminal(ev).data["state"], "result().state differs from session_ended")
    _expect(r.process_succeeded is (r.state is State.SUCCEEDED),
            "process_succeeded is not exactly (state == succeeded)")
    wire = r.to_json()  # validates against runtime.schema.json
    _expect(not (VERDICT_KEYS & set(wire)), f"the result carries a verdict key: {VERDICT_KEYS & set(wire)}")
    return "consistent, process-only"


@_case("R11", "result().artifacts is what the probe's harness produced", "artifacts", ("start", "events"))
def _r11(c: _Ctx) -> str:
    want = c.fx.expected_artifacts
    if not want:
        raise NotExercised("no probe declares expected artifacts (fixture.expected_artifacts): "
                           "an empty result proves nothing about artifacts")
    a, ex, ev = c.run_probe("basic")
    got = a.result(ex.execution_id).artifacts
    _expect(tuple(got) == tuple(want),
            f"result().artifacts is {[(x.path, x.kind) for x in got]}, the probe declares "
            f"{[(x.path, x.kind) for x in want]}")
    return f"{len(got)} artifact(s) match the declared ones"


# ── T: invariants over every probe run ───────────────────────────────────────────────────
def _each_probe(c: _Ctx):
    keys = c.present_probes()
    if not keys:
        raise NotExercised("the fixture has no probes")
    for key in keys:
        yield (key, *c.run_probe(key))


@_case("T1", "exactly one session_ended, and it is last", "events", ("start",))
def _t1(c: _Ctx) -> str:
    n = 0
    for key, a, ex, ev in _each_probe(c):
        ends = [e for e in ev if e.type is EventType.SESSION_ENDED]
        _expect(len(ends) == 1, f"probe {key}: {len(ends)} terminal events")
        _expect(ev[-1] is ends[0], f"probe {key}: events follow the terminal event")
        n += 1
    return f"{n} probes"


@_case("T2", "the stream is exhausted after the terminal; a second events() call is refused",
       "events", ("start",))
def _t2(c: _Ctx) -> str:
    keys = c.present_probes()
    if not keys:
        raise NotExercised("the fixture has no probes")
    a = c.adapter()
    ex = a.start(c.probe(keys[0]))
    it = a.events(ex.execution_id)
    list(it)
    _expect(next(it, None) is None, f"probe {keys[0]}: the iterator yields after the terminal")
    info = _raises_info(lambda: a.events(ex.execution_id))
    _expect(info is not None and info.code is ErrorCode.INVALID_STATE and info.retryable is False,
            f"probe {keys[0]}: a second events() call gave {info}")
    return "exhausted; second call invalid_state, not retryable"


@_case("T3", "every event has provenance; the adapter sources only error and session_ended",
       "events", ("start",))
def _t3(c: _Ctx) -> str:
    for key, a, ex, ev in _each_probe(c):
        for e in ev:
            _expect(e.source in ("harness", "adapter"), f"probe {key}: event {e.seq} has source {e.source!r}")
            if e.source == "adapter":
                _expect(e.type in ADAPTER_SOURCED_TYPES,
                        f"probe {key}: the adapter sourced a {e.type.value} event")
                if e.type is EventType.SESSION_ENDED:
                    _expect(bool((e.data.get("reason") or {}).get("code")),
                            f"probe {key}: an adapter-sourced session_ended has no reason")
    return "provenance on every event"


@_case("T4", "no fabrication: harness-sourced events are exactly what the harness sent",
       "events", ("start",))
def _t4(c: _Ctx) -> str:
    if c.fx.harness_transcript is None:
        raise NotExercised("the fixture has no harness transcript (a live adapter)")
    for key, a, ex, ev in _each_probe(c):
        sent = []
        for t in c.fx.harness_transcript(key):
            sent.append(t)
            if t is EventType.SESSION_ENDED:
                break  # anything after the first terminal is never yielded
        got = [e.type for e in ev if e.source == "harness"]
        _expect(got == sent[:len(got)], f"probe {key}: harness events {[t.value for t in got]} "
                                         f"are not a prefix of what was sent {[t.value for t in sent]}")
        if got and got[-1] is EventType.SESSION_ENDED:
            _expect(got == sent, f"probe {key}: a harness event was dropped or invented")
    return "harness events match the transcript"


def _interrupted_case(probe: str, reason: str):
    def run(c: _Ctx) -> str:
        a, ex, ev = c.run_probe(probe)
        end = _terminal(ev)
        _expect(end.data["state"] == "interrupted", f"ended {end.data['state']}, not interrupted")
        _expect(end.source == "adapter", "an interrupted end must be adapter-sourced")
        _expect((end.data.get("reason") or {}).get("code") == reason,
                f"reason is {end.data.get('reason')!r}, not {reason}")
        r = a.result(ex.execution_id)
        # (the Result type itself refuses process_succeeded=True for a non-succeeded state)
        _expect(r.state is State.INTERRUPTED, "an interrupted execution was reported as "
                f"{r.state.value}")
        return f"interrupted / {reason}"
    return run


_case("T5a", "an interrupted stream is interrupted, never success", "events",
      ("start", "result"))(_interrupted_case("interrupted", "stream_closed"))
_case("T5b", "a malformed final event is interrupted, never success", "events",
      ("start", "result"))(_interrupted_case("malformed_terminal", "malformed_terminal"))


@_case("T6", "no automatic retry: one session_started per execution, ids never reused", "events",
       ("start",))
def _t6(c: _Ctx) -> str:
    a = c.adapter()
    ids = []
    for key in c.present_probes():
        ex, ev = c.run(a, c.probe(key))
        ids.append(ex.execution_id)
        starts = [e for e in ev if e.type is EventType.SESSION_STARTED]
        _expect(len(starts) == 1, f"probe {key}: {len(starts)} session_started events (a relaunch?)")
        for i, e in enumerate(ev):
            if e.type is EventType.ERROR and e.data["error"]["retryable"]:
                rest = ev[i + 1:]
                _expect(all(r.type is EventType.SESSION_ENDED for r in rest),
                        f"probe {key}: the stream went on after a retryable error")
    if not ids:
        raise NotExercised("the fixture has no probes")
    _expect(len(set(ids)) == len(ids), f"an execution id was reused: {ids}")
    return f"{len(ids)} executions, one launch each"


@_case("T7", "a duplicate terminal yields the first, after one protocol_violation", "events",
       ("start",))
def _t7(c: _Ctx) -> str:
    a, ex, ev = c.run_probe("duplicate_terminal")
    ends = [e for e in ev if e.type is EventType.SESSION_ENDED]
    _expect(len(ends) == 1 and ev[-1] is ends[0], f"{len(ends)} terminal events were yielded")
    _expect(ends[0].source == "harness", "the terminal yielded is not the harness's first one")
    prev = ev[-2] if len(ev) > 1 else None
    _expect(prev is not None and prev.type is EventType.ERROR and prev.source == "adapter"
            and prev.data["error"]["code"] == "protocol_violation",
            "the terminal is not preceded by one adapter-sourced protocol_violation")
    _expect(sum(1 for e in ev if e.type is EventType.ERROR
                and e.data["error"]["code"] == "protocol_violation") == 1,
            "more than one protocol_violation")
    return "first wins, one protocol_violation"


# ── L: cancellation and invalid operations ───────────────────────────────────────────────
@_case("L1", "cancel twice: requested, then already_requested, one terminal", "cancel",
       ("start", "events"))
def _l1(c: _Ctx) -> str:
    a = c.adapter()
    ex = a.start(c.probe("long_running"))
    got = [a.cancel(ex.execution_id), a.cancel(ex.execution_id)]
    _expect(got == [CancelOutcome.REQUESTED, CancelOutcome.ALREADY_REQUESTED], f"outcomes {got}")
    ev = list(a.events(ex.execution_id))
    _expect(sum(1 for e in ev if e.type is EventType.SESSION_ENDED) == 1, "more than one terminal")
    return "requested, already_requested"


@_case("L2", "cancel after the terminal is already_terminal and changes nothing", "cancel",
       ("start", "events", "result"), counts=False)  # cancel after the end proves no cancel works
def _l2(c: _Ctx) -> str:
    a, ex, ev = c.run_probe("basic")
    before = a.result(ex.execution_id)
    out = a.cancel(ex.execution_id)
    _expect(out is CancelOutcome.ALREADY_TERMINAL, f"cancel() on a terminal execution gave {out}")
    _expect(a.result(ex.execution_id) == before, "cancel() on a terminal execution changed the result")
    return "already_terminal, result unchanged"


@_case("L3", "cancel racing a natural end: the natural terminal stands", "cancel",
       ("start", "events", "result"))
def _l3(c: _Ctx) -> str:
    a = c.adapter()
    ex = a.start(c.probe("cancel_race"))
    out = a.cancel(ex.execution_id)
    _expect(out is CancelOutcome.REQUESTED, f"cancel() gave {out}")
    ev = list(a.events(ex.execution_id))
    end = _terminal(ev)
    _expect(end.source == "harness", "the natural terminal was replaced by an adapter-sourced one")
    r = a.result(ex.execution_id)
    _expect(r.state.value == end.data["state"] and r.state is not State.CANCELLED,
            "the natural terminal was relabelled cancelled")
    _expect(r.cancel_requested is True, "result().cancel_requested is not true")
    return f"{r.state.value} stands, cancel_requested true"


@_case("L4", "cancel while pending raises invalid_state, retryable", "cancel", ("start",))
def _l4(c: _Ctx) -> str:
    if c.fx.factory_with_pending_hook is None:
        raise NotExercised("the fixture cannot pause an execution while it is pending")
    seen: dict[str, Any] = {}

    def hook(adapter: RuntimeAdapter, execution_id: str) -> None:
        seen["info"] = _raises_info(lambda: adapter.cancel(execution_id))

    a = c.fx.factory_with_pending_hook(hook)
    ex = a.start(c.probe("basic"))
    info = seen.get("info")
    _expect(info is not None, "cancel() on a pending execution did not raise")
    _expect(info.code is ErrorCode.INVALID_STATE and info.retryable is True,
            f"cancel() on a pending execution gave {info.code.value}, retryable={info.retryable}")
    _expect(ex.state is State.RUNNING, "the execution did not go on to run")
    return "invalid_state, retryable"


@_case("L5", "invalid operations: result while running, unknown ids", None, ("start",))
def _l5(c: _Ctx) -> str:
    a = c.adapter()
    n = 0
    if c.supported("result") and c.supported("events"):
        ex = a.start(c.probe("basic"))
        info = _raises_info(lambda: a.result(ex.execution_id))
        _expect(info is not None and info.code is ErrorCode.INVALID_STATE and info.retryable is True,
                f"result() while running gave {info}")
        n += 1
    for op, fn in (("cancel", lambda: a.cancel("exec-unknown")),
                   ("events", lambda: a.events("exec-unknown")),
                   ("usage", lambda: a.usage("exec-unknown")),
                   ("result", lambda: a.result("exec-unknown"))):
        if not c.supported(op):
            continue
        info = _raises_info(fn)
        _expect(info is not None and info.code is ErrorCode.EXECUTION_NOT_FOUND,
                f"{op}() on an unknown id gave {info}")
        n += 1
    if not n:
        raise NotExercised("no operation of this adapter can be called with an invalid state")
    return f"{n} invalid calls refused"


# ── U / S / N / K: the declaration, in both directions ───────────────────────────────────
_FIELD_CAPS = ("timeout", "isolation", "tool_permissions")
_EVENT_OPS = ("events", "structured_output", "errors")
_RESULT_OPS = ("result", "artifacts")


def _call_for(c: _Ctx, cap: str, a: RuntimeAdapter) -> Callable[[], Any]:
    """A call that needs `cap`. Raises NotExercised when the adapter cannot be set up for it."""
    if cap == "start":
        req = c.probe("basic")
        return lambda: a.start(req)
    if cap in _FIELD_CAPS:
        if not c.supported("start"):
            raise NotExercised(f"{cap} is a request field, and start is not supported")
        base = c.probe("basic")
        if cap == "timeout":
            req = dataclasses.replace(base, timeout_s=60.0)
        elif cap == "isolation":
            req = dataclasses.replace(base, isolation="worktree")
        else:
            req = dataclasses.replace(base, permissions=PermissionProfile("probe", ("Read",)))
        return lambda: a.start(req)
    if cap == "resume":
        return lambda: a.resume("sess-unknown", c.fx.resume_prompt)
    # the rest act on an execution: use a started one when start works, else an unknown id
    eid = "exec-unknown"
    if c.supported("start"):
        eid = a.start(c.probe("basic")).execution_id
    if cap in _EVENT_OPS:
        return lambda: a.events(eid)
    if cap == "cancel":
        return lambda: a.cancel(eid)
    if cap == "usage":
        return lambda: a.usage(eid)
    if cap in _RESULT_OPS:
        return lambda: a.result(eid)
    raise NotExercised(f"{cap} has no operation")


def _unsupported_case(cap: str):
    def run(c: _Ctx) -> str:
        call = _call_for(c, cap, c.adapter())
        try:
            call()
        except Unsupported as exc:
            _expect(exc.info.capability == cap and exc.info.code is ErrorCode.UNSUPPORTED
                    and str(exc) == f"Unsupported({cap})",
                    f"the error names {exc.info.capability!r}, not {cap!r}")
            return f"raises Unsupported({cap})"
        except AdapterError as exc:
            raise AssertionError(f"declared unsupported, but the call raised {exc.info.code.value}, "
                                 f"not Unsupported({cap})") from None
        raise AssertionError(f"{cap} is declared unsupported but the operation worked")
    return run


def _supported_case(cap: str):
    def run(c: _Ctx) -> str:
        call = _call_for(c, cap, c.adapter())
        try:
            call()
        except Unsupported as exc:
            raise AssertionError(f"{cap} is declared {c.decl.level_of(cap)} but the operation "
                                 f"raised Unsupported({exc.info.capability})") from None
        except AdapterError:
            pass  # any other structured error is a refusal for another reason, not Unsupported
        return f"never raises Unsupported({cap})"
    return run


def _unknown_case(cap: str):
    def run(c: _Ctx) -> str:
        raise AssertionError(f"{cap} is declared unknown: a runtime adapter is code and can be "
                             "tested, so it must state its level")
    return run


def _no_operation_case(cap: str):
    def run(c: _Ctx) -> str:
        raise NotExercised(f"no operation of contract {_contract.CONTRACT_VERSION} exercises {cap}; "
                           f"it is declared {c.decl.level_of(cap)} and nothing here can confirm it")
    return run


def _cases_for(c: _Ctx) -> list[_Case]:
    cases = list(_CASES)
    for cap in _contract.capability_ids():
        op = _contract.exercised_in(cap)
        level = c.decl.level_of(cap) if cap in c.decl.capabilities else "unknown"
        if level == "unknown":
            cases.append(_Case(f"K:{cap}", f"{cap} is declared unknown", cap,
                               _unknown_case(cap), generated=True))
        elif op is None:
            cases.append(_Case(f"N:{cap}", f"{cap} has no operation in this contract version",
                               cap, _no_operation_case(cap), generated=True))
        elif level == "unsupported":
            cases.append(_Case(f"U:{cap}", f"{cap} declared unsupported raises Unsupported", cap,
                               _unsupported_case(cap), generated=True))
        else:
            cases.append(_Case(f"S:{cap}", f"{cap} declared {level} never raises Unsupported", cap,
                               _supported_case(cap), generated=True))
    return cases


def _applies(c: _Ctx, case: _Case) -> bool:
    """A behaviour case belongs to its capability: when that capability is not supported the U or
    K case speaks for it and the behaviour case is not reported."""
    if case.generated or case.capability is None:
        return True
    return c.supported(case.capability)


def run_runtime_suite(fx: RuntimeFixture, *, allow_network: bool = False) -> SuiteReport:
    """Drive `fx.factory()` through every case its declaration calls for."""
    c = _Ctx(fx)
    results: list[CaseResult] = []
    for case in _cases_for(c):
        if not _applies(c, case):
            continue
        name = f"{case.id} {case.title}"
        missing = [n for n in case.needs if not c.supported(n)]
        if missing:
            results.append(CaseResult(name, case.capability, "not_exercised",
                                      f"needs {', '.join(missing)}, which is not supported"))
            continue
        try:
            with _network_blocked(not allow_network) as net:
                detail = case.fn(c)
            if net.attempted:  # the adapter swallowed the exception: the attempt still counts
                raise NetworkBlocked("a conformance case attempted a network connection (the "
                                     "error was caught inside the adapter)")
            outcome = "pass"
        except NotExercised as exc:
            outcome, detail = "not_exercised", str(exc)
        except NetworkBlocked as exc:
            outcome, detail = "fail", f"network: {exc}"
        except AssertionError as exc:
            outcome, detail = "fail", str(exc) or "assertion failed"
        except AdapterError as exc:
            outcome, detail = "fail", f"unexpected {exc.info.code.value}: {exc.info.message}"
        except Exception as exc:  # noqa: BLE001 - an adapter bug is a failed case, not a crash
            outcome, detail = "fail", f"{type(exc).__name__}: {exc}"
        covers = (() if case.generated or case.capability is None or not case.counts
                  else (case.capability, *case.also))
        results.append(CaseResult(name, case.capability, outcome, detail, covers))
    return make_report(results, _expected_coverage(c))


def _expected_coverage(c: _Ctx) -> tuple[str, ...]:
    """Capabilities declared supported that have an operation in this contract version: each needs
    a passing behaviour case before the report can say `complete`."""
    return tuple(cap for cap in _contract.capability_ids()
                 if _contract.exercised_in(cap) is not None
                 and cap in c.decl.capabilities and c.supported(cap))
