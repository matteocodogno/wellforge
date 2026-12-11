"""The fake execution adapter: a TEST DOUBLE of a worker-launched harness (contract 0.2).

It plans an argv that runs `exec_worker.py` (a standalone, stdlib-only script) with a JSON script
of actions, and decodes that script's JSON-lines output with the shared rules in
`execution.build_decoded`. Like every execution adapter it never spawns, signals or waits on a
process: WF-008A runs the argv. Its declaration (`fake.execution.json`) says
`test_double: true`, and nothing offers it to a user.

The interpreter and the worker path are configurable: inside the worker container the script
comes from the workspace repository (a test copies it there), so the host's paths mean nothing.
"""
from __future__ import annotations

import json
import math
import os
import uuid
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, Union

from .. import contract as _contract
from ..errors import Unsupported
from ..execution import (LaunchContext, LaunchPlan, Readiness, Decoded, build_decoded,
                         decode_error, event, json_line, split_lines)

NAME = "fake"
DECLARATION_PATH = f"{_contract.DECLARATIONS_DIR}/fake.execution.json"
WORKER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "exec_worker.py")

# Every procedure the full and native compiled plans can dispatch (WF-009 plan §6, §17 R6):
# each `procedure.command` of wellforge-plugin/config/workflows/compiled/{,native/}*.plan.json,
# each `produced_by` that names no step (a synthetic gate task `gate:<producer>`), the two
# native harness procedures, and the native gate procedures. A test derives the set from the
# plan files and requires it to be covered, so a new command cannot be silently undeclared.
PLAN_COMMANDS = ("spike", "spec", "plan", "design", "tasks", "implement", "eval", "done",
                 "orchestrate", "promote")
GATE_PRODUCERS = ("ci",)
NATIVE_PROCEDURES = ("native-execute", "native-review")
NATIVE_GATE_PROCEDURES = ("prepare", "verify")
PROCEDURES = tuple(sorted(set(PLAN_COMMANDS + GATE_PRODUCERS + NATIVE_PROCEDURES
                              + NATIVE_GATE_PROCEDURES)))

DEFAULT_SCRIPT = ({"do": "init"}, {"do": "final", "text": "done"},
                  {"do": "result", "status": "success"})

Script = Union[Sequence[Mapping[str, Any]], Mapping[str, Sequence[Mapping[str, Any]]],
               Callable[[LaunchContext], Sequence[Mapping[str, Any]]]]

_STR = (str,)
# The wire format exec_worker.py writes: type -> {key: allowed types}. Exactly these keys.
_WIRE = {
    "init": {"session_id": _STR, "resumed": (bool,), "model": (str, type(None)),
             "effort": (str, type(None))},
    "message": {"role": _STR, "text": _STR, "final": (bool,)},
    "log": {"text": _STR},
    "usage": {"session_id": _STR, "model": _STR, "scope": _STR,
              "cumulative_across_resume": (bool,), "cost_kind": (str, type(None)),
              "input_tokens": (int, type(None)), "output_tokens": (int, type(None)),
              "cache_read_tokens": (int, type(None)), "cache_write_tokens": (int, type(None)),
              "cost_usd": (int, float, type(None))},
    "effect": {"effect_id": _STR, "phase": _STR, "repeatable": (bool,)},
    "result": {"status": _STR, "text": (str, type(None)), "error": (str, type(None))},
}
_ENUMS = {("usage", "scope"): ("main", "subagent", "unknown"),
          ("usage", "cost_kind"): ("estimate", "actual", None),
          ("effect", "phase"): ("intent", "confirm"),
          ("result", "status"): ("success", "error"),
          ("message", "role"): ("assistant", "user")}


def _typed(obj: dict) -> dict:
    """One worker line as a typed event. Raises ValueError: the line is then a decode_error."""
    etype = obj.get("type")
    spec = _WIRE.get(etype) if isinstance(etype, str) else None
    if spec is None:
        raise ValueError(f"unknown event type {etype!r}")
    keys = set(obj) - {"type"}
    if keys != set(spec):
        raise ValueError(f"{etype}: keys {sorted(keys)} are not {sorted(spec)}")
    for k, types in spec.items():
        v = obj[k]
        if isinstance(v, bool) and bool not in types:
            raise ValueError(f"{etype}.{k}: a bool is not allowed")
        if not isinstance(v, types):
            raise ValueError(f"{etype}.{k}: wrong type {type(v).__name__}")
        if isinstance(v, int) and not isinstance(v, bool) and v < 0:
            raise ValueError(f"{etype}.{k}: negative")
        if isinstance(v, float) and (not math.isfinite(v) or v < 0):
            raise ValueError(f"{etype}.{k}: not a finite non-negative number")
        allowed = _ENUMS.get((etype, k))
        if allowed is not None and v not in allowed:
            raise ValueError(f"{etype}.{k}: not one of {allowed}")
    data = {k: obj[k] for k in spec}
    if etype == "init":
        return event("session_init", data)
    if etype == "result":
        return event("terminal", data)
    return event(etype, data)


class FakeExecutionAdapter:
    """Scripted execution adapter. `script` is a list of actions, a {procedure: actions} map, or
    a callable(ctx) -> actions. `path_exists` is how readiness probes a path (a container-aware
    caller can pass its own probe)."""

    name = NAME

    def __init__(self, *, python: str, worker: str = WORKER_PATH, script: Script = DEFAULT_SCRIPT,
                 timeout_s: float = 60.0,
                 harness_config_dir: Optional[tuple] = None,
                 path_exists: Callable[[str], bool] = os.path.isfile):
        if not isinstance(python, str) or not os.path.isabs(python):
            raise ValueError("python must be an absolute path")
        if not isinstance(worker, str) or not worker:
            raise ValueError("worker must be a path")
        self.python = python
        self.worker = worker
        self.script = script
        self.timeout_s = timeout_s
        self.harness_config_dir = harness_config_dir
        self.path_exists = path_exists

    # ── declaration and capabilities ─────────────────────────────────────────────────
    def declaration(self):
        return _contract.load_declaration(DECLARATION_PATH)

    def capabilities(self) -> dict:
        return {"procedures": {p: "native" for p in PROCEDURES}, "resume": "native",
                "usage": "native", "cap_kind": "soft"}

    def readiness(self, ctx: Optional[LaunchContext] = None) -> Readiness:
        if not self.path_exists(self.python):
            return Readiness.fail("harness_unavailable",
                                  f"install a Python 3.9+ interpreter at {self.python}, or "
                                  "configure the adapter's python path")
        worker = self._worker_path(ctx)
        if not self.path_exists(worker):
            return Readiness.fail("harness_unavailable",
                                  f"put exec_worker.py at {worker}, or configure the adapter's "
                                  "worker path")
        return Readiness.ok()

    def _worker_path(self, ctx):
        if os.path.isabs(self.worker) or ctx is None:
            return self.worker
        return os.path.join(ctx.workdir, self.worker)

    # ── launch ───────────────────────────────────────────────────────────────────────
    def _actions(self, ctx: LaunchContext) -> list:
        s = self.script
        if callable(s):
            s = s(ctx)
        elif isinstance(s, Mapping):
            if ctx.procedure not in s:
                raise Unsupported(f"procedure {ctx.procedure} (no script)", adapter=NAME)
            s = s[ctx.procedure]
        return [dict(a) for a in s]

    def launch(self, ctx: LaunchContext) -> LaunchPlan:
        if not isinstance(ctx, LaunchContext):
            raise TypeError("launch needs a LaunchContext")
        if ctx.procedure not in PROCEDURES:
            raise Unsupported(f"procedure {ctx.procedure}", adapter=NAME)
        script = json.dumps(self._actions(ctx), sort_keys=True, separators=(",", ":"))
        argv = [self.python, self.worker, "--script", script, "--procedure", ctx.procedure]
        if ctx.resume_session is not None:
            session = ctx.resume_session
            argv += ["--resume", session]
        else:
            session = str(uuid.uuid5(uuid.NAMESPACE_URL, f"wellforge-fake:{ctx.run_id}:"
                                                         f"{ctx.task_id}:{ctx.attempt_seq}"))
            argv += ["--session-id", session]
        return LaunchPlan(argv=tuple(argv), timeout_s=self.timeout_s,
                          required_credential_names=(),
                          harness_config_dir=self.harness_config_dir, session_id=session)

    # ── decode ───────────────────────────────────────────────────────────────────────
    def decode(self, chunks: Iterable[bytes], *, complete: bool,
               resume_session: Optional[str] = None) -> Decoded:
        events = []
        for line_no, raw in split_lines(chunks, complete=complete):
            try:
                events.append(_typed(json_line(raw)))
            except ValueError as exc:
                events.append(decode_error(line_no, str(exc)))
        return build_decoded(events, complete=complete, resume_session=resume_session)
