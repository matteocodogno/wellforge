"""Execution adapters (worker-launched): the contract 0.2 extension (CONTRACT.md, "Execution
adapters (worker-launched)").

A runtime adapter (`interface.RuntimeAdapter`) drives a session itself. An execution adapter does
not: it turns one task attempt into a `LaunchPlan` (an argv the WF-008A worker runs) and, after
the worker has finished, decodes the captured output into a `Decoded`. WF-008A owns the process:
launch, termination, the workspace and its resources. There is no second supervisor, so an
execution adapter never launches, signals or waits on the attempt's process; only `readiness`
may run one bounded, read-only, non-interactive probe of the harness binary (CONTRACT.md).

The decode rules are shared by every adapter and live here, not in each adapter:

* the outcome comes ONLY from a typed terminal event; log text that says "success" is just text;
* with no terminal event the outcome is `interrupted`, or `malformed` when a line did not parse;
* exactly one terminal event, and it is the last event; anything else is `malformed`;
* a requested resume that comes back under another session id (or under none) is
  `resume_failed`, and nothing in it is accepted;
* event order is preserved.

An adapter only maps its harness's lines to typed events (`event(...)`, `decode_error(...)`) and
hands them to `build_decoded`. `decode_contract` checks a `Decoded` against runtime.schema.json
and these invariants; `usage_delta` turns two cumulative snapshots into a per-turn delta.
"""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional, Protocol, Sequence, runtime_checkable

from . import contract as _contract

# ── closed sets (runtime.schema.json pins each one; a test compares them) ───────────────
OUTCOMES = ("success", "error", "interrupted", "malformed", "resume_failed")
EVENT_TYPES = ("session_init", "message", "tool", "usage", "effect", "log", "terminal",
               "decode_error")
EFFECT_STATES = ("intended", "done", "unknown")
USAGE_SCOPES = ("main", "subagent", "unknown")
COST_KINDS = ("estimate", "actual")
USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
                "cost_usd")
CAP_KINDS = ("soft", "strict")
TERMINAL_STATUSES = ("success", "error")
# The only names a harness config dir may be exported under (WF-009 plan §9, A2).
HARNESS_CONFIG_DIR_NAMES = frozenset({"CLAUDE_CONFIG_DIR", "CODEX_HOME"})
# Readiness failures: binary, for an operator to act on; never a prompt.
READINESS_CODES = ("harness_unavailable", "credential_unavailable")

MAX_LINE_CHARS = 1_048_576  # CONTRACT.md "Errors": a reader refuses a longer line before parsing
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")


def _str_tuple(value, what):
    if isinstance(value, (str, bytes)) or not isinstance(value, (tuple, list)):
        raise TypeError(f"{what} must be a tuple of str, got {type(value).__name__}")
    out = tuple(value)
    if not all(isinstance(v, str) for v in out):
        raise TypeError(f"{what} must hold only str")
    return out


# ── the request side ──────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class LaunchContext:
    """Everything an adapter may use to plan one attempt. No secret is ever part of it."""

    run_id: str
    task_id: str
    attempt_seq: int
    procedure: str
    objective: str
    acceptance: tuple = ()
    workdir: str = "/"
    resume_session: Optional[str] = None
    model: Optional[str] = None
    effort: Optional[str] = None
    tools: tuple = ()
    budget_usd: Optional[float] = None

    def __post_init__(self):
        for name in ("run_id", "task_id", "procedure"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v:
                raise ValueError(f"{name} must be a non-empty str")
        if not isinstance(self.objective, str):
            raise TypeError("objective must be a str")
        if isinstance(self.attempt_seq, bool) or not isinstance(self.attempt_seq, int) \
                or self.attempt_seq < 1:
            raise ValueError("attempt_seq must be an int >= 1")
        object.__setattr__(self, "acceptance", _str_tuple(self.acceptance, "acceptance"))
        object.__setattr__(self, "tools", _str_tuple(self.tools, "tools"))
        if not isinstance(self.workdir, str) or not os.path.isabs(self.workdir):
            raise ValueError("workdir must be an absolute path")
        for name in ("resume_session", "model", "effort"):
            v = getattr(self, name)
            if v is not None and (not isinstance(v, str) or not v):
                raise ValueError(f"{name} must be None or a non-empty str")
        b = self.budget_usd
        if b is not None and (isinstance(b, bool) or not isinstance(b, (int, float))
                              or not math.isfinite(b) or b < 0):
            raise ValueError("budget_usd must be None or a finite number >= 0")


@dataclass(frozen=True)
class LaunchPlan:
    """What WF-008A runs for one attempt. `harness_config_dir` is `(name, path)` or None."""

    argv: tuple
    timeout_s: float
    required_credential_names: tuple = ()
    harness_config_dir: Optional[tuple] = None
    session_id: Optional[str] = None

    def __post_init__(self):
        argv = _str_tuple(self.argv, "argv")
        if not argv or not all(argv):
            raise ValueError("argv must be non-empty and hold no empty string")
        if not os.path.isabs(argv[0]):
            raise ValueError("argv[0] must be an absolute path")
        object.__setattr__(self, "argv", argv)
        t = self.timeout_s
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) or t <= 0:
            raise ValueError("timeout_s must be a finite number > 0")
        names = _str_tuple(self.required_credential_names, "required_credential_names")
        if not all(_ENV_NAME.match(n) for n in names):
            raise ValueError("required_credential_names must be environment variable names")
        object.__setattr__(self, "required_credential_names", names)
        hcd = self.harness_config_dir
        if hcd is not None:
            if not isinstance(hcd, (tuple, list)) or len(hcd) != 2:
                raise ValueError("harness_config_dir must be (name, path) or None")
            name, path = hcd
            if name not in HARNESS_CONFIG_DIR_NAMES:
                raise ValueError(f"harness_config_dir name must be one of "
                                 f"{sorted(HARNESS_CONFIG_DIR_NAMES)}")
            if not isinstance(path, str) or not os.path.isabs(path):
                raise ValueError("harness_config_dir path must be absolute")
            object.__setattr__(self, "harness_config_dir", (name, path))
        if self.session_id is not None and (not isinstance(self.session_id, str)
                                            or not self.session_id):
            raise ValueError("session_id must be None or a non-empty str")

    def to_json(self) -> dict:
        hcd = self.harness_config_dir
        return {"argv": list(self.argv), "timeout_s": self.timeout_s,
                "required_credential_names": list(self.required_credential_names),
                "harness_config_dir": None if hcd is None else {"name": hcd[0], "path": hcd[1]},
                "session_id": self.session_id}


@dataclass(frozen=True)
class Readiness:
    """Binary. On failure: a code from READINESS_CODES and the exact action for the operator."""

    ready: bool
    code: Optional[str] = None
    action: Optional[str] = None

    def __post_init__(self):
        if not isinstance(self.ready, bool):
            raise TypeError("ready must be a bool")
        if self.ready:
            if self.code is not None or self.action is not None:
                raise ValueError("a ready result carries no code and no action")
        else:
            if self.code not in READINESS_CODES:
                raise ValueError(f"code must be one of {READINESS_CODES}")
            if not isinstance(self.action, str) or not self.action.strip():
                raise ValueError("a failed readiness must name the operator's action")

    @classmethod
    def ok(cls) -> "Readiness":
        return cls(True)

    @classmethod
    def fail(cls, code: str, action: str) -> "Readiness":
        return cls(False, code, action)


# ── the result side ───────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Decoded:
    """What one attempt's captured output says. A process fact, never a verdict on the work."""

    events: tuple
    session_id: Optional[str]
    outcome: str
    terminal_seen: bool
    usage: tuple
    model: str = "unknown"
    effort: str = "unknown"
    final_text: Optional[str] = None
    effects: tuple = ()

    def to_json(self) -> dict:
        return {"events": [dict(e) for e in self.events], "session_id": self.session_id,
                "outcome": self.outcome, "terminal_seen": self.terminal_seen,
                "usage": [dict(u) for u in self.usage], "model": self.model,
                "effort": self.effort, "final_text": self.final_text,
                "effects": [dict(x) for x in self.effects]}


@runtime_checkable
class ExecutionAdapter(Protocol):
    """A worker-launched adapter. It plans and decodes; WF-008A runs the process."""

    name: str

    def capabilities(self) -> dict:
        """{"procedures": {name: level}, "resume": level, "usage": level, "cap_kind": ...}"""

    def readiness(self, ctx) -> Readiness:
        """Is the harness usable right now? Binary, provisioning only; never prompts."""

    def launch(self, ctx: LaunchContext) -> LaunchPlan:
        """The argv and its limits. Never starts anything."""

    def decode(self, chunks: Iterable[bytes], *, complete: bool,
               resume_session: Optional[str] = None) -> Decoded:
        """The captured stdout, in order. `complete` is False when the capture is known to be
        cut short (a crash, a kill, a truncated head). `resume_session` is the session the
        launch asked to resume, if any."""


# ── shared decode machinery ───────────────────────────────────────────────────────────
def event(etype: str, data: Mapping[str, Any], *, source: str = "harness") -> dict:
    """One typed event, before sequencing. Only `decode_error` is adapter-sourced."""
    if etype not in EVENT_TYPES:
        raise ValueError(f"unknown event type {etype!r}")
    return {"type": etype, "source": source, "data": dict(data)}


def decode_error(line_no: int, reason: str) -> dict:
    """The adapter observed a line it could not read. Never the line itself: it can hold secrets."""
    return {"type": "decode_error", "source": "adapter",
            "data": {"line": line_no, "reason": reason[:512]}}


def split_lines(chunks: Iterable[bytes], *, complete: bool):
    """[(line_no, bytes)] of the non-blank lines, 1-based. A last line with no newline is kept
    only when the capture is complete: a cut-short capture's tail fragment is not a line."""
    buf = b"".join(bytes(c) for c in chunks)
    parts = buf.split(b"\n")
    tail = parts.pop()  # after the last newline: b"" when the stream ended on a newline
    if tail and complete:
        parts.append(tail)
    return [(i + 1, p) for i, p in enumerate(parts) if p.strip()]


def json_line(raw: bytes):
    """Parse one line strictly: UTF-8, at most MAX_LINE_CHARS, a JSON object, no NaN/Infinity,
    not nested past the interpreter's limit. Raises ValueError with the reason."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("not UTF-8") from None
    if len(text) > MAX_LINE_CHARS:
        raise ValueError(f"line is {len(text)} characters, over the {MAX_LINE_CHARS} limit")

    def _no_constant(name):
        raise ValueError(f"{name} is not JSON")

    try:
        obj = json.loads(text, parse_constant=_no_constant)
    except RecursionError:
        raise ValueError("nested too deeply") from None
    except ValueError as exc:
        raise ValueError(f"not JSON: {str(exc)[:200]}") from None
    if not isinstance(obj, dict):
        raise ValueError(f"a {type(obj).__name__}, not an object")
    return obj


def _effects(events) -> list:
    order, seen = [], {}
    for e in events:
        if e["type"] != "effect":
            continue
        d = e["data"]
        eid = d["effect_id"]
        cur = seen.get(eid)
        if cur is None:
            cur = {"effect_id": eid, "repeatable": None, "state": "unknown"}
            seen[eid] = cur
            order.append(eid)
        if d["phase"] == "intent":
            cur["repeatable"] = d["repeatable"]
            if cur["state"] == "unknown" and not cur.get("_confirmed"):
                cur["state"] = "intended"
        else:  # confirm: done only when its intent was seen first
            if cur["state"] == "intended":
                cur["state"] = "done"
            cur["_confirmed"] = True
    out = []
    for eid in order:
        cur = dict(seen[eid])
        cur.pop("_confirmed", None)
        out.append(cur)
    return out


def build_decoded(events: Sequence[Mapping[str, Any]], *, complete: bool,
                  resume_session: Optional[str] = None) -> Decoded:
    """Sequence `events` (order preserved) and apply the shared outcome rules.

    Precedence: an unreadable line, a second terminal, or anything after the terminal is
    `malformed`; a resume answered under another session id is `resume_failed`; a cut-short
    capture or no terminal is `interrupted`; a resume nothing confirmed is `resume_failed`; only
    then does the terminal's own status decide `success` or `error`.
    """
    seq = []
    for i, e in enumerate(events):
        if e.get("type") not in EVENT_TYPES:
            raise ValueError(f"event {i}: unknown type {e.get('type')!r}")
        seq.append({"seq": i, "type": e["type"], "source": e.get("source", "harness"),
                    "data": dict(e["data"])})
    terminals = [e for e in seq if e["type"] == "terminal"]
    inits = [e for e in seq if e["type"] == "session_init"]
    session_ids = []
    for e in inits:
        sid = e["data"].get("session_id")
        if sid not in session_ids:
            session_ids.append(sid)
    session_id = session_ids[0] if session_ids else None

    if any(e["type"] == "decode_error" for e in seq):
        outcome = "malformed"
    elif len(terminals) > 1 or (terminals and seq[-1] is not terminals[0]):
        outcome = "malformed"
    elif len(session_ids) > 1:
        outcome = "malformed"
    elif resume_session is not None and session_id is not None and session_id != resume_session:
        outcome = "resume_failed"
    elif not complete or not terminals:
        outcome = "interrupted"
    elif resume_session is not None and session_id is None:
        outcome = "resume_failed"
    else:
        status = terminals[0]["data"].get("status")
        outcome = status if status in TERMINAL_STATUSES else "malformed"

    def _reported(key):
        for e in inits + terminals:
            v = e["data"].get(key)
            if isinstance(v, str) and v:
                return v
        return "unknown"

    final_text = None
    for e in seq:
        if e["type"] == "message" and e["data"].get("final") and \
                isinstance(e["data"].get("text"), str):
            final_text = e["data"]["text"]
    if terminals and isinstance(terminals[0]["data"].get("text"), str):
        final_text = terminals[0]["data"]["text"]

    return Decoded(events=tuple(seq), session_id=session_id, outcome=outcome,
                   terminal_seen=bool(terminals),
                   usage=tuple(dict(e["data"]) for e in seq if e["type"] == "usage"),
                   model=_reported("model"), effort=_reported("effort"),
                   final_text=final_text, effects=tuple(_effects(seq)))


def decode_contract(decoded: Decoded, contract_dir: Optional[str] = None) -> list:
    """Problems `decoded` has against runtime.schema.json#/$defs/decoded and the decode rules
    (empty = valid). Pure: it reads the schema and nothing else."""
    data = decoded.to_json() if isinstance(decoded, Decoded) else decoded
    problems = _contract.validate_wire("decoded", data, contract_dir)
    if problems:
        return problems
    events = data["events"]
    if [e["seq"] for e in events] != list(range(len(events))):
        problems.append("events: seq must be 0..n-1 in order")
    terminals = [e for e in events if e["type"] == "terminal"]
    errors = [e for e in events if e["type"] == "decode_error"]
    if data["terminal_seen"] != bool(terminals):
        problems.append("terminal_seen does not match the events")
    if errors and data["outcome"] != "malformed":
        problems.append("a decode_error must make the outcome malformed")
    if len(terminals) > 1 and data["outcome"] != "malformed":
        problems.append("more than one terminal event must make the outcome malformed")
    if data["outcome"] in TERMINAL_STATUSES:
        if len(terminals) != 1 or events[-1] is not terminals[0]:
            problems.append(f"outcome {data['outcome']} needs exactly one terminal event, last")
        elif terminals[0]["data"].get("status") != data["outcome"]:
            problems.append(f"outcome {data['outcome']} is not the terminal event's status")
    if [e["data"] for e in events if e["type"] == "usage"] != data["usage"]:
        problems.append("usage must be the usage events' snapshots, in order")
    return problems


# ── accounting ────────────────────────────────────────────────────────────────────────
def usage_delta(prev: Optional[Mapping[str, Any]], cur: Mapping[str, Any], *,
                resumed: bool = False) -> dict:
    """The per-turn amount between two cumulative snapshots of one (session, model).

    `prev` is the previous snapshot of the same (session, model), possibly from an earlier
    attempt, or None for the first. `resumed` says `cur` comes from a later process (a resume)
    than `prev`. A snapshot flagged `cumulative_across_resume` keeps counting across a resume, so
    the delta is `cur - prev` and the resumed turn is counted once; one that is not restarts at
    the resume, so across a resume the delta is `cur` itself.

    A figure missing on either side is None (never 0). A figure that went down is None, noted
    `decreased`. Costs of different kinds (estimate, actual) are never subtracted: None, noted
    `cost_kind_mismatch`. Raises ValueError when the two are not one (session, model).
    """
    if prev is not None and (prev.get("session_id"), prev.get("model")) != \
            (cur.get("session_id"), cur.get("model")):
        raise ValueError("usage_delta needs two snapshots of one (session, model)")
    out = {"session_id": cur.get("session_id"), "model": cur.get("model"),
           "scope": cur.get("scope", "unknown"), "cost_kind": cur.get("cost_kind"), "notes": []}
    restart = prev is None or (resumed and not cur.get("cumulative_across_resume", False))
    for f in USAGE_FIELDS:
        c = cur.get(f)
        if c is None:
            out[f] = None
            continue
        if restart:
            out[f] = c
            continue
        p = prev.get(f)
        if p is None:
            out[f] = None
            out["notes"].append(f"{f}: no previous figure")
            continue
        if f == "cost_usd" and prev.get("cost_kind") != cur.get("cost_kind"):
            out[f] = None
            out["notes"].append("cost_usd: cost_kind_mismatch")
            continue
        if c < p:
            out[f] = None
            out["notes"].append(f"{f}: decreased")
            continue
        d = c - p
        out[f] = round(d, 10) if isinstance(d, float) else d
    return out


__all__ = ["ExecutionAdapter", "LaunchContext", "LaunchPlan", "Readiness", "Decoded",
           "OUTCOMES", "EVENT_TYPES", "build_decoded", "decode_contract", "usage_delta",
           "event", "decode_error", "split_lines", "json_line"]
