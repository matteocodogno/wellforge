#!/usr/bin/env python3
"""The runtime adapter interface (WF-005): lifecycle, errors, result, and CONTRACT.md agreeing
with the code.

WHY THIS EXISTS. The interface is what a runtime adapter written today (the fake) and tomorrow
(Claude Code, Codex) must implement, and it is stated twice: in CONTRACT.md for a reader in any
language, and in interface.py / errors.py for the Python binding. Two statements of one fact drift,
so this suite pins them to each other: the transition table, the operations-per-state table, the
closed error codes and the meaning of `retryable` are compared with the constants, and the
result is checked to carry NO task verdict (an execution outcome is not an evaluation outcome).

Run: python3 scripts/tests/harness-runtime.test.py [case ...]      (stdlib only)
"""
import ast
import dataclasses
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "adapters" / "contract"
PKG = ROOT / "adapters" / "runtime" / "wellforge_harness"
sys.path.insert(0, str(ROOT / "adapters" / "runtime"))

from wellforge_harness import contract as C  # noqa: E402
from wellforge_harness import errors as E  # noqa: E402
from wellforge_harness import interface as I  # noqa: E402

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def raises(exc, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except exc as e:
        return e
    raise AssertionError(f"{getattr(exc, '__name__', exc)} was not raised")


def md_text():
    return (CONTRACT / "CONTRACT.md").read_text(encoding="utf-8")


def md_section(heading, level=2):
    """The body of the `heading` section, up to the next heading of the same or higher level."""
    out, on = [], False
    for line in md_text().splitlines():
        m = re.match(r"^(#+) (.*)$", line)
        if m and len(m.group(1)) <= level:
            if on:
                break
            on = m.group(2).strip() == heading
            continue
        if on:
            out.append(line)
    assert out, f"CONTRACT.md has no '{heading}' section"
    return "\n".join(out)


def md_table(body):
    """Rows (list of cells) of the first markdown table in `body`, header and rule dropped."""
    rows = [[c.strip() for c in l.strip().strip("|").split("|")]
            for l in body.splitlines() if l.strip().startswith("|")]
    return rows[2:]


def ticks(text):
    return re.findall(r"`([^`]+)`", text)


# ── the interface ───────────────────────────────────────────────────────────────────────
@case
def interface_has_seven_methods():
    seven = {"declaration", "start", "events", "cancel", "resume", "usage", "result"}
    assert set(I.RuntimeAdapter.__abstractmethods__) == seven, I.RuntimeAdapter.__abstractmethods__
    public = {n for n in vars(I.RuntimeAdapter) if not n.startswith("_")}
    assert public == seven, f"RuntimeAdapter has more than the seven: {public - seven}"
    assert I.OPERATIONS == ("declaration", "start", "events", "cancel", "resume", "usage", "result")
    # nothing of a scheduler, a store or a policy engine leaks in
    for banned in ("schedule", "queue", "persist", "save", "recover", "policy", "retry"):
        assert not [n for n in public if banned in n], banned
    assert "Boundaries" in md_text() and "no scheduler" in md_text()


@case
def an_adapter_must_implement_every_method():
    class Partial(I.RuntimeAdapter):
        def declaration(self): ...
        def start(self, request): ...

    raises(TypeError, Partial)
    members = {n: (lambda self, *a, **k: None) for n in I.OPERATIONS}
    ok = type("Full", (I.RuntimeAdapter,), members)
    assert ok() is not None


@case
def transition_table():
    S = I.State
    assert {s.value for s in S} == set(C.runtime_schema()["$defs"]["state"]["enum"])
    assert {s.value for s in I.TERMINAL} == set(C.runtime_schema()["$defs"]["terminal_state"]["enum"])
    assert len(I.TERMINAL) == 5 and S.PENDING not in I.TERMINAL and S.RUNNING not in I.TERMINAL
    assert set(I.TRANSITIONS) == {S.PENDING, S.RUNNING}, "a terminal state must have no outgoing edge"
    assert I.TRANSITIONS[S.PENDING] == frozenset({S.RUNNING})
    assert I.TRANSITIONS[S.RUNNING] == I.TERMINAL
    for t in I.TERMINAL:
        assert not any(I.can_transition(t, other) for other in S), f"{t} is not final"
    assert not I.can_transition(S.PENDING, S.SUCCEEDED), "pending reaches a terminal only via running"
    assert not I.can_transition(S.RUNNING, S.PENDING)
    assert I.can_transition(S.PENDING, S.RUNNING) and I.can_transition(S.RUNNING, S.INTERRUPTED)


@case
def wire_enums_match_the_schema():
    defs = C.runtime_schema()["$defs"]
    assert [e.value for e in I.EventType] == C.event_types()
    assert {e.value for e in I.EndReason} == set(defs["end_reason"]["properties"]["code"]["enum"])
    assert I.ADAPTER_SOURCED_TYPES == frozenset({I.EventType.ERROR, I.EventType.SESSION_ENDED})
    assert {c.value for c in I.CancelOutcome} == {"requested", "already_requested", "already_terminal"}


@case
def adapter_sourced_types():
    """SI-4: only error and session_ended may be adapter-sourced, in the code and in the schema."""
    ok_err = I.Event(0, I.EventType.ERROR, "e1", "s1", "2026-01-01T00:00:00Z", "adapter",
                     {"error": E.ErrorInfo(E.ErrorCode.INTERRUPTED, "eof", True).to_json()})
    assert ok_err.to_json()["source"] == "adapter"
    forged = I.Event(0, I.EventType.TOOL_CALL, "e1", "s1", "2026-01-01T00:00:00Z", "adapter",
                     {"call_id": "c", "tool": "Read", "input": {}})
    e = raises(ValueError, forged.to_json)
    assert "'tool_call' is not one of ['error', 'session_ended']" in str(e), e
    no_reason = I.Event(1, I.EventType.SESSION_ENDED, "e1", "s1", "2026-01-01T00:00:00Z", "adapter",
                        {"state": "interrupted", "exit_status": None, "reason": None})
    assert "reason" in str(raises(ValueError, no_reason.to_json))
    good = I.Event(1, I.EventType.SESSION_ENDED, "e1", "s1", "2026-01-01T00:00:00Z", "adapter",
                   {"state": "interrupted", "exit_status": None,
                    "reason": {"code": I.EndReason.STREAM_CLOSED.value, "detail": "eof"}})
    assert good.to_json()["data"]["reason"]["code"] == "stream_closed"


# ── errors ──────────────────────────────────────────────────────────────────────────────
@case
def error_codes_closed():
    codes = {c.value for c in E.ErrorCode}
    assert codes == set(C.runtime_schema()["$defs"]["error_code"]["enum"])
    assert len(codes) == 16
    assert {"invalid_state", "execution_not_found", "protocol_violation", "session_not_found",
            "unsupported"} <= codes
    # a code outside the set cannot be built
    raises(ValueError, E.ErrorCode, "made_up")
    raises(TypeError, E.ErrorInfo, "made_up", "m", False)


@case
def retryable_semantics():
    C_ = E.ErrorCode
    yes = {C_.HARNESS_UNAVAILABLE, C_.TIMEOUT, C_.INTERRUPTED, C_.RATE_LIMITED}
    no = {C_.UNSUPPORTED, C_.INVALID_REQUEST, C_.EXECUTION_NOT_FOUND, C_.SESSION_NOT_FOUND,
          C_.HARNESS_FAILED, C_.MALFORMED_EVENT, C_.MALFORMED_RESULT, C_.PROTOCOL_VIOLATION,
          C_.PERMISSION_DENIED, C_.CANCELLED, C_.INTERNAL}
    assert {c for c, v in E.RETRYABLE_DEFAULT.items() if v} == yes
    assert {c for c, v in E.RETRYABLE_DEFAULT.items() if not v} == no
    assert C_.INVALID_STATE not in E.RETRYABLE_DEFAULT, "invalid_state is set per case"
    # the default is what AdapterError.of uses, and invalid_state must be told
    assert E.AdapterError.of(C_.TIMEOUT, "m").info.retryable is True
    assert E.AdapterError.of(C_.HARNESS_FAILED, "m").info.retryable is False
    raises(ValueError, E.AdapterError.of, C_.INVALID_STATE, "m")
    assert E.AdapterError.of(C_.INVALID_STATE, "m", retryable=True).info.retryable is True
    assert E.AdapterError.of(C_.INVALID_STATE, "m", retryable=False).info.retryable is False
    raises(TypeError, E.ErrorInfo, C_.TIMEOUT, "m", "yes")
    # the module states the meaning, and no retry machinery exists in the package
    doc = E.__doc__
    assert "same call may succeed after a relevant state transition" in doc
    assert "never means" in doc and "no adapter retries on its own" in doc
    for f in PKG.rglob("*.py"):
        assert not re.search(r"\b(def|class) \w*retry\w*\(", f.read_text(), re.I), f


@case
def error_cause_is_truncated_and_json_is_valid():
    big = E.ErrorInfo(E.ErrorCode.HARNESS_FAILED, "boom", False, cause="x" * 10000)
    assert len(big.cause) == 4096 == E.CAUSE_LIMIT
    assert C.validate_wire("error", big.to_json()) == []
    assert E.ErrorInfo(E.ErrorCode.INTERNAL, "m", False).cause is None


@case
def unsupported_names_capability():
    u = E.Unsupported("resume", adapter="example")
    assert str(u) == "Unsupported(resume)"
    assert isinstance(u, E.AdapterError) and isinstance(u, Exception)
    assert u.info.code is E.ErrorCode.UNSUPPORTED and u.info.retryable is False
    assert u.info.capability == "resume" and u.capability == "resume"
    assert "example" in u.info.message and "resume" in u.info.message
    assert C.validate_wire("error", u.info.to_json()) == []
    try:
        raise u
    except E.AdapterError as caught:
        assert caught.info.capability == "resume"


# ── result: process, not task ───────────────────────────────────────────────────────────
def result(state=I.State.SUCCEEDED, **kw):
    base = dict(execution_id="exec-0001", session_id="s1", state=state, exit_status=0,
                process_succeeded=state is I.State.SUCCEEDED, cancel_requested=False,
                started_at="2026-01-01T00:00:00Z", ended_at="2026-01-01T00:00:01Z", duration_s=1.0,
                usage=None, artifacts=(), error=None)
    base.update(kw)
    return I.Result(**base)


@case
def result_fields():
    names = {f.name for f in dataclasses.fields(I.Result)}
    assert names == set(C.runtime_schema()["$defs"]["result"]["properties"]), names
    assert C.runtime_schema()["$defs"]["result"]["additionalProperties"] is False
    for s in I.TERMINAL:
        assert C.validate_wire("result", result(s).to_json()) == [], s
    full = result(usage=I.Usage(input_tokens=1, output_tokens=2, cost_usd=0.5, cost_source="reported"),
                  artifacts=(I.Artifact("plan.md", "file"),),
                  error=E.ErrorInfo(E.ErrorCode.HARNESS_FAILED, "m", False))
    assert C.validate_wire("result", full.to_json()) == []


@case
def no_task_verdict():
    """AC-2.2b: the runtime reports no task-success field, in the dataclass or on the wire."""
    banned = {"success", "task_success", "verdict", "passed", "score", "correct", "ok", "outcome"}
    assert not banned & {f.name for f in dataclasses.fields(I.Result)}
    assert not banned & set(C.runtime_schema()["$defs"]["result"]["properties"])
    assert "process_succeeded" in {f.name for f in dataclasses.fields(I.Result)}
    got = C.validate_wire("result", dict(result().to_json(), task_success=True))
    assert any("unexpected property 'task_success'" in p for p in got), got


@case
def process_succeeded_is_process_only():
    for s in I.TERMINAL:
        assert result(s).process_succeeded is (s is I.State.SUCCEEDED), s
        raises(ValueError, result, s, process_succeeded=(s is not I.State.SUCCEEDED))


@case
def interrupted_never_success():
    r = result(I.State.INTERRUPTED)
    assert r.process_succeeded is False
    raises(ValueError, result, I.State.INTERRUPTED, process_succeeded=True)
    raises(ValueError, result, I.State.TIMED_OUT, process_succeeded=True)
    for live in (I.State.PENDING, I.State.RUNNING):
        raises(ValueError, result, live, process_succeeded=False)


@case
def usage_absent_is_none_never_zero():
    u = I.Usage()
    assert all(v is None for v in dataclasses.asdict(u).values())
    assert u.to_json()["input_tokens"] is None
    assert I.Usage(input_tokens=0).input_tokens == 0 and I.Usage(input_tokens=0) != u
    assert C.validate_wire("usage", u.to_json()) == []
    assert C.validate_wire("usage", I.Usage(input_tokens=3, cost_usd=0.1,
                                             cost_source="estimated").to_json()) == []
    assert result(usage=None).to_json()["usage"] is None


@case
def start_request_is_validated():
    ok = I.StartRequest(prompt="p", cwd="/tmp")
    assert ok.isolation == "none" and ok.permissions is None and ok.timeout_s is None
    for kw, needle in (({"agent": "a", "command": "c"}, "not both"), ({"prompt": ""}, "prompt"),
                       ({"isolation": "vm"}, "isolation"), ({"timeout_s": 0}, "timeout_s"),
                       ({"timeout_s": -1.0}, "timeout_s")):
        args = dict(prompt="p", cwd="/tmp")
        args.update(kw)
        e = raises(E.AdapterError, I.StartRequest, **args)
        assert e.info.code is E.ErrorCode.INVALID_REQUEST and needle in e.info.message, (kw, e)
    prof = I.PermissionProfile("read-only", ("Read", "Grep"))
    assert I.StartRequest(prompt="p", cwd="/", permissions=prof, isolation="worktree",
                          timeout_s=5.0, agent="architect").permissions.allowed_tools == ("Read", "Grep")


@case
def event_to_json_validates():
    e = I.Event(0, I.EventType.SESSION_STARTED, "exec-0001", "s1", "2026-01-01T00:00:00Z", "harness",
                {"session_id": "s1", "resumed": False})
    assert C.validate_wire("event", e.to_json()) == []
    bad = I.Event(0, I.EventType.MESSAGE, "exec-0001", "s1", "yesterday", "harness",
                  {"role": "assistant", "text": "x"})
    assert "pattern" in str(raises(ValueError, bad.to_json))


@case
def stdlib_only_no_network_imports():
    """AC-4.4: the package imports only the standard library, and nothing that opens a socket."""
    stdlib = getattr(sys, "stdlib_module_names", None)
    assert stdlib, "needs Python 3.10+"
    network = {"socket", "http", "urllib", "ssl", "ftplib", "smtplib", "requests", "asyncio"}
    seen = set()
    for f in sorted(PKG.rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"), filename=str(f))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [] if node.level else [node.module or ""]
            else:
                continue
            for m in mods:
                top = m.split(".")[0]
                seen.add(top)
                assert top in stdlib or top == "wellforge_harness", f"{f.name} imports {m}, not stdlib"
                assert top not in network, f"{f.name} imports {m}"
                if top == "subprocess":
                    # exec_worker.py is the scripted PROCESS the fake execution adapter plans (it
                    # runs git in its own workspace); claude_code/probe.py is the Claude Code
                    # adapter's bounded `claude auth status` readiness probe (WF-009 T9), run
                    # before any attempt exists. No launch or decode path ever spawns one.
                    rel = f.relative_to(PKG).as_posix()
                    assert f.name in ("prompt_suite.py", "exec_worker.py") \
                        or rel == "claude_code/probe.py", f"{f.name} may not use subprocess"
    assert "json" in seen


# ── CONTRACT.md says what the code says ─────────────────────────────────────────────────
@case
def contract_md_lifecycle_tables():
    body = md_section("Transitions", 3)
    edges = set()
    for frm, to, *_ in md_table(body):
        src = ticks(frm)
        if len(src) != 1 or frm.strip() in ("any terminal",):
            continue
        for dst in ticks(to):
            edges.add((src[0], dst))
    want = {(a.value, b.value) for a, outs in I.TRANSITIONS.items() for b in outs}
    assert edges == want, (edges - want, want - edges)
    rows = [r[0] for r in md_table(body)]
    assert any("any terminal" in r for r in rows) and "discarded" in body
    # one terminal event rules, the first one wins
    terminal = md_section("Terminal events", 3)
    for must in ("First terminal wins", "protocol_violation", "Interrupted is never success",
                 "never yielded"):
        assert must in terminal, must
    # the reasons the adapter can give
    for reason in I.EndReason:
        assert reason.value in body, reason


OPS_EXPECT = {  # (operation, column) -> substrings its cell must contain
    ("cancel", "pending"): ["invalid_state", "retryable"],
    ("cancel", "running"): ["requested", "already_requested"],
    ("cancel", "terminal"): ["already_terminal", "unchanged"],
    ("cancel", "unknown id"): ["execution_not_found"],
    ("events", "pending"): ["invalid_state", "retryable"],
    ("events", "running"): ["iterator", "second call", "not retryable"],
    ("events", "terminal"): ["full buffered stream", "not retryable"],
    ("events", "unknown id"): ["execution_not_found"],
    ("result", "pending"): ["invalid_state", "retryable"],
    ("result", "running"): ["invalid_state", "retryable"],
    ("result", "terminal"): ["stable"],
    ("result", "unknown id"): ["execution_not_found"],
    ("usage", "pending"): ["none"],
    ("usage", "running"): ["cumulative"],
    ("usage", "terminal"): ["final cumulative"],
    ("usage", "unknown id"): ["execution_not_found"],
    ("resume", "running"): ["invalid_state", "retryable"],
    ("resume", "terminal"): ["new execution"],
    ("resume", "unknown id"): ["session_not_found"],
}


@case
def contract_md_operations_table():
    body = md_section("Operations per state", 3)
    header = [c.strip() for c in next(l for l in body.splitlines() if l.startswith("|")).strip("|").split("|")]
    cols = [h.strip("`") for h in header[1:]]
    assert cols == ["pending", "running", "terminal", "unknown id"], cols
    table = {}
    for row in md_table(body):
        op = ticks(row[0])[0]
        for col, cell in zip(cols, row[1:]):
            table[(op, col)] = cell
    assert {op for op, _ in table} == {"cancel", "events", "result", "usage", "resume"}
    for key, needles in OPS_EXPECT.items():
        assert key in table, key
        for n in needles:
            assert n in table[key], f"{key}: {n!r} not in {table[key]!r}"
    # every error code the table names exists, and each `invalid_state` says whether it retries
    for key, cell in table.items():
        for code in ticks(cell):
            if code in {c.value for c in E.ErrorCode}:
                continue
            assert code in {"requested", "already_requested", "already_terminal"}, (key, code)
        if "invalid_state" in cell:
            assert "retryable" in cell, f"{key}: invalid_state without saying if it is retryable"


@case
def contract_md_retryable_definition():
    body = md_section("Errors")
    flat = " ".join(body.split())
    assert "the same call may succeed after a relevant state transition" in flat
    for must in ('never means "retry immediately" or "retry indefinitely"',
                 "No adapter retries on its own"):
        assert must in flat, must
    rows = {ticks(r[0])[0]: r[1] for r in md_table(body)}
    assert set(rows) == {c.value for c in E.ErrorCode}, set(rows) ^ {c.value for c in E.ErrorCode}
    for code, cell in rows.items():
        c = E.ErrorCode(code)
        if c is E.ErrorCode.INVALID_STATE:
            assert cell == "per case", cell
        else:
            assert (cell == "yes") == E.RETRYABLE_DEFAULT[c], (code, cell)
    assert "4096" in body and "never copied into" in body


@case
def contract_md_cancel_separation():
    body = md_section("Cancellation", 3)
    assert "Runtime session cancellation" in body and "Task cancellation" in body
    assert "never calls the runtime" in body
    for must in ("Cancel twice", "already_requested", "Cancel on a terminal execution",
                 "already_terminal", "Cancel racing a natural end", "cancel_requested: true",
                 "never relabelled", "Cancel on a pending execution", "retryable: true"):
        assert must in body, must


@case
def contract_md_crash_limitation():
    body = md_section("Crash limitation", 3)
    for must in ("adapter process itself dies", "unresolved", "control plane", "never invents"):
        assert must in body, must
    assert "recovery" in md_section("Boundaries")


@case
def contract_states_independent_verification():
    body = md_section("Process success and task success")
    for must in ("process success", "task success", "independent verification", "QE",
                 "quality gates", "eval", "no verdict field"):
        assert must in body, must
    assert "process-not-task-success" in md_section("WellForge guarantees", 2)


@case
def contract_md_boundaries_name_the_five_components():
    body = md_section("Boundaries")
    for comp in ("Scheduler or factory", "Persistence or event log", "Control plane or recovery",
                 "Policy engine", "Evaluation (QE, gates, eval)"):
        assert comp in body, comp
    assert "ships none of the following" in body


# ── the fake runtime adapter (T4) ───────────────────────────────────────────────────────
# Scenario files are data: they are read and validated here before any adapter runs them.
FAKE = PKG / "fake"
SCENARIOS = ["success", "failure", "missing_usage", "usage_increment", "denied_tool",
             "resume_seed", "resume_continue", "long_running", "cancel_race", "slow_start",
             "start_failure", "closed_before_session", "interrupted", "malformed_event",
             "malformed_terminal", "duplicate_terminal", "events_after_terminal"]


@case
def fake_ships_the_seventeen_scenarios():
    from wellforge_harness.fake import scenario as S
    assert len(SCENARIOS) == 17
    on_disk = sorted(p.stem for p in (FAKE / "scenarios").glob("*.json"))
    assert on_disk == sorted(SCENARIOS), set(on_disk) ^ set(SCENARIOS)
    loaded = S.load_all()
    assert sorted(loaded) == sorted(SCENARIOS)
    for name, sc in loaded.items():
        assert sc.name == name and sc.description, name
        data = json.loads((FAKE / "scenarios" / f"{name}.json").read_text())
        assert S.validate(data) == [], (name, S.validate(data))


@case
def scenario_schema_uses_only_supported_keywords():
    from wellforge_harness import schema as SC
    sch = json.loads((FAKE / "scenario.schema.json").read_text())
    assert SC.unknown_keywords(sch) == []
    # an unknown keyword would make the validator raise rather than pass a bad scenario
    raises(SC.SchemaError, SC.validate, {}, {"oneOf": []})


@case
def scenario_loader_rejects_malformed_scenarios():
    from wellforge_harness.fake import scenario as S
    base = {"scenario": "x", "description": "d", "steps": [
        {"at": 0.0, "wire": {"type": "session_started"}}]}
    assert S.parse(base).name == "x"
    bad = {
        "unknown key": dict(base, surprise=1),
        "bad usage_mode": dict(base, usage_mode="total"),
        "step with neither wire, raw nor eof": dict(base, steps=[{"at": 0.0}]),
        "step with two kinds": dict(base, steps=[{"at": 0.0, "raw": "x", "eof": True}]),
        "time going backwards": dict(base, steps=[{"at": 1.0, "raw": "a"}, {"at": 0.5, "raw": "b"}]),
        "unknown wire type": dict(base, steps=[{"at": 0.0, "wire": {"type": "nope"}}]),
        "launch error outside the documented four": dict(base, launch={"error": "internal"}),
        "negative time": dict(base, steps=[{"at": -1.0, "raw": "a"}]),
    }
    for why, data in bad.items():
        e = raises(S.ScenarioError, S.parse, data)
        assert e.problems, why


# helpers for the fake -------------------------------------------------------------------
def fake_mod():
    from wellforge_harness import fake
    return fake


def req(scenario, **kw):
    return I.StartRequest(prompt="do the thing", cwd="/tmp/work", metadata={"scenario": scenario}, **kw)


def drain(adapter, execution_id):
    return list(adapter.events(execution_id))


def run(scenario, adapter=None, **kw):
    """Start `scenario`, drain it, return (adapter, execution, events)."""
    adapter = adapter or fake_mod().FakeAdapter()
    ex = adapter.start(req(scenario, **kw))
    return adapter, ex, drain(adapter, ex.execution_id)


def shape(events):
    return [(e.type.value, e.source) for e in events]


def err(events, i=None):
    errors = [e for e in events if e.type is I.EventType.ERROR]
    return errors[-1 if i is None else i].data["error"]


H, A = "harness", "adapter"


# ── one case per row of the scenario table ──────────────────────────────────────────────
@case
def scenario_success():
    a, ex, ev = run("success")
    assert ex.execution_id == "exec-0001" and ex.state is I.State.RUNNING
    assert ex.session_id == "sess-success-0001"
    assert shape(ev) == [("session_started", H), ("message", H), ("tool_call", H),
                         ("tool_result", H), ("usage", H), ("session_ended", H)]
    assert [e.seq for e in ev] == list(range(6))
    assert ev[0].data == {"session_id": "sess-success-0001", "resumed": False, "isolation": "none"}
    assert ev[-1].data == {"state": "succeeded", "exit_status": 0, "reason": None}
    r = a.result(ex.execution_id)
    assert r.state is I.State.SUCCEEDED and r.exit_status == 0 and r.process_succeeded is True
    assert r.usage == I.Usage(input_tokens=120, output_tokens=40, cost_usd=0.01, cost_source="reported")
    assert r.usage.cache_read_tokens is None
    assert r.artifacts == (I.Artifact("plan.md", "file"),) and r.error is None
    assert r.cancel_requested is False
    assert (r.started_at, r.ended_at, r.duration_s) == ("2026-01-01T00:00:00.000Z",
                                                        "2026-01-01T00:00:00.500Z", 0.5)
    assert C.validate_wire("result", r.to_json()) == []


@case
def scenario_failure():
    a, ex, ev = run("failure")
    assert shape(ev) == [("session_started", H), ("message", H), ("error", H), ("session_ended", H)]
    assert err(ev)["code"] == "harness_failed" and err(ev)["retryable"] is False
    r = a.result(ex.execution_id)
    assert r.state is I.State.FAILED and r.exit_status == 1 and r.process_succeeded is False
    assert r.error.code is E.ErrorCode.HARNESS_FAILED


@case
def scenario_long_running_cancel():
    a = fake_mod().FakeAdapter()
    ex = a.start(req("long_running"))
    assert a.cancel(ex.execution_id) is I.CancelOutcome.REQUESTED
    ev = drain(a, ex.execution_id)
    assert shape(ev) == [("session_started", H), ("session_ended", A)]
    assert ev[-1].data["state"] == "cancelled" and ev[-1].data["exit_status"] is None
    assert ev[-1].data["reason"]["code"] == "cancel_requested"
    r = a.result(ex.execution_id)
    assert r.state is I.State.CANCELLED and r.cancel_requested and not r.process_succeeded
    assert r.error is None


@case
def scenario_long_running_cancel_twice():
    a = fake_mod().FakeAdapter()
    ex = a.start(req("long_running"))
    got = [a.cancel(ex.execution_id), a.cancel(ex.execution_id)]
    assert got == [I.CancelOutcome.REQUESTED, I.CancelOutcome.ALREADY_REQUESTED]
    ev = drain(a, ex.execution_id)
    assert [e.type for e in ev].count(I.EventType.SESSION_ENDED) == 1
    assert ev[-1].data["state"] == "cancelled"
    assert a.cancel(ex.execution_id) is I.CancelOutcome.ALREADY_TERMINAL


@case
def scenario_long_running_cancel_after_terminal():
    a, ex, ev = run("long_running")
    assert ev[-1].data["state"] == "succeeded"  # it ran to its natural end
    before = a.result(ex.execution_id)
    assert a.cancel(ex.execution_id) is I.CancelOutcome.ALREADY_TERMINAL
    after = a.result(ex.execution_id)
    assert before == after and after.state is I.State.SUCCEEDED and after.cancel_requested is False


@case
def scenario_long_running_timeout():
    a, ex, ev = run("long_running", timeout_s=1)
    assert shape(ev) == [("session_started", H), ("error", A), ("session_ended", A)]
    assert err(ev)["code"] == "timeout" and err(ev)["retryable"] is True
    assert ev[-1].data["state"] == "timed_out" and ev[-1].data["reason"]["code"] == "deadline"
    r = a.result(ex.execution_id)
    assert r.state is I.State.TIMED_OUT and r.process_succeeded is False and r.exit_status is None
    assert r.error.code is E.ErrorCode.TIMEOUT and r.error.retryable is True
    assert r.duration_s == 1.0


@case
def scenario_cancel_race():
    a = fake_mod().FakeAdapter()
    ex = a.start(req("cancel_race"))
    assert a.cancel(ex.execution_id) is I.CancelOutcome.REQUESTED
    ev = drain(a, ex.execution_id)
    assert shape(ev) == [("session_started", H), ("session_ended", H)]
    r = a.result(ex.execution_id)
    assert r.state is I.State.SUCCEEDED, "a natural terminal is never relabelled cancelled"
    assert r.cancel_requested is True and r.process_succeeded is True


@case
def scenario_slow_start_cancel_while_pending():
    seen = {}

    def hook(adapter, execution_id):
        try:
            adapter.cancel(execution_id)
        except E.AdapterError as exc:
            seen["err"] = exc.info

    a = fake_mod().FakeAdapter(on_pending=hook)
    ex = a.start(req("slow_start"))
    assert seen["err"].code is E.ErrorCode.INVALID_STATE and seen["err"].retryable is True
    assert ex.state is I.State.RUNNING, "start completes and the execution runs"
    assert a.cancel(ex.execution_id) is I.CancelOutcome.REQUESTED, "cancel is valid once running"


@case
def scenario_slow_start_timeout_before_session():
    a = fake_mod().FakeAdapter()
    e = raises(E.AdapterError, a.start, req("slow_start", timeout_s=1))
    assert e.info.code is E.ErrorCode.TIMEOUT and e.info.retryable is True
    assert a.launches("exec-0001") == 1
    for call in (a.result, a.cancel, a.events, a.usage):
        assert raises(E.AdapterError, call, "exec-0001").info.code is E.ErrorCode.EXECUTION_NOT_FOUND


@case
def scenario_start_failure():
    a = fake_mod().FakeAdapter()
    e = raises(E.AdapterError, a.start, req("start_failure"))
    assert e.info.code is E.ErrorCode.HARNESS_UNAVAILABLE and e.info.retryable is True
    assert "harness binary not found" in e.info.cause
    assert a.launches() == 1 and a.launches("exec-0001") == 1
    assert raises(E.AdapterError, a.result, "exec-0001").info.code is E.ErrorCode.EXECUTION_NOT_FOUND


@case
def scenario_closed_before_session():
    a = fake_mod().FakeAdapter()
    e = raises(E.AdapterError, a.start, req("closed_before_session"))
    assert e.info.code is E.ErrorCode.INTERRUPTED and e.info.retryable is True
    assert "connection reset" in e.info.cause
    assert a.launches() == 1
    assert raises(E.AdapterError, a.events, "exec-0001").info.code is E.ErrorCode.EXECUTION_NOT_FOUND


@case
def scenario_interrupted():
    a, ex, ev = run("interrupted")
    assert shape(ev) == [("session_started", H), ("message", H), ("error", A), ("session_ended", A)]
    assert err(ev)["code"] == "interrupted" and "killed by signal 9" in err(ev)["cause"]
    assert ev[-1].data["state"] == "interrupted"
    assert ev[-1].data["reason"]["code"] == "stream_closed"
    r = a.result(ex.execution_id)
    assert r.state is I.State.INTERRUPTED and r.process_succeeded is False
    assert a.launches() == 1 and a.launches(ex.execution_id) == 1


@case
def scenario_malformed_event():
    a, ex, ev = run("malformed_event")
    assert shape(ev) == [("session_started", H), ("error", A), ("message", H), ("session_ended", H)]
    assert err(ev)["code"] == "malformed_event" and err(ev)["cause"] == "{not json"
    assert err(ev)["retryable"] is False
    r = a.result(ex.execution_id)
    assert r.state is I.State.SUCCEEDED and r.error is None, "nothing dropped, nothing raised"


@case
def scenario_malformed_terminal():
    a, ex, ev = run("malformed_terminal")
    assert shape(ev) == [("session_started", H), ("message", H), ("error", A), ("session_ended", A)]
    assert err(ev)["code"] == "malformed_result" and err(ev)["cause"].startswith('{"type": "session_ended"')
    assert ev[-1].data["state"] == "interrupted"
    assert ev[-1].data["reason"]["code"] == "malformed_terminal"
    r = a.result(ex.execution_id)
    assert r.state is I.State.INTERRUPTED and r.process_succeeded is False
    assert r.error.code is E.ErrorCode.MALFORMED_RESULT


@case
def scenario_duplicate_terminal():
    a, ex, ev = run("duplicate_terminal")
    assert shape(ev) == [("session_started", H), ("message", H), ("error", A), ("session_ended", H)]
    assert err(ev)["code"] == "protocol_violation"
    assert err(ev)["message"] == "1 line(s) after the terminal event"
    assert '"failed"' in err(ev)["cause"], "the cause is the first line after the terminal"
    assert ev[-1].data["state"] == "succeeded" and ev[-1].data["exit_status"] == 0
    r = a.result(ex.execution_id)
    assert r.state is I.State.SUCCEEDED and r.error is None
    assert [e.type for e in ev].count(I.EventType.SESSION_ENDED) == 1


@case
def scenario_events_after_terminal():
    a, ex, ev = run("events_after_terminal")
    assert shape(ev) == [("session_started", H), ("error", A), ("session_ended", H)]
    assert err(ev)["code"] == "protocol_violation"
    assert ev[-1].data["state"] == "failed"
    assert I.EventType.MESSAGE not in [e.type for e in ev], "the late message is never yielded"
    assert a.result(ex.execution_id).state is I.State.FAILED


@case
def scenario_missing_usage_is_none_never_zero():
    a, ex, ev = run("missing_usage")
    assert I.EventType.USAGE not in [e.type for e in ev]
    assert a.usage(ex.execution_id) is None
    r = a.result(ex.execution_id)
    assert r.usage is None and r.to_json()["usage"] is None


@case
def scenario_usage_increment_is_made_cumulative():
    a, ex, ev = run("usage_increment")
    usage = [e.data["usage"] for e in ev if e.type is I.EventType.USAGE]
    assert [(u["input_tokens"], u["output_tokens"], u["cost_usd"]) for u in usage] == [
        (100, 10, 0.01), (150, 15, 0.03)]
    assert usage[0]["cache_read_tokens"] is None and usage[0]["cache_write_tokens"] is None
    assert a.usage(ex.execution_id).input_tokens == 150
    assert a.result(ex.execution_id).usage.cost_usd == 0.03


@case
def scenario_denied_tool():
    prof = I.PermissionProfile("read-only", ("Read",))
    a, ex, ev = run("denied_tool", permissions=prof)
    assert shape(ev) == [("session_started", H), ("tool_call", H), ("permission_decision", H),
                         ("tool_result", H), ("session_ended", H)]
    assert ev[2].data == {"call_id": "c1", "tool": "Bash", "decision": "deny", "enforced_by": "harness"}
    assert ev[3].data == {"call_id": "c1", "ok": False}
    assert a.result(ex.execution_id).state is I.State.SUCCEEDED
    # the same call with a profile that allows the tool, and with no profile, is allowed
    for allowed in (I.PermissionProfile("shell", ("Bash",)), None):
        _, _, ev2 = run("denied_tool", permissions=allowed)
        assert ev2[2].data["decision"] == "allow" and ev2[3].data["ok"] is True, allowed


@case
def scenario_resume_continues_the_session():
    a, ex1, ev1 = run("resume_seed")
    assert ex1.session_id == "sess-seed"
    seed_usage = [e.data["usage"] for e in ev1 if e.type is I.EventType.USAGE][-1]
    ex2 = a.resume("sess-seed", "and now?")
    assert ex2.execution_id == "exec-0002" and ex2.session_id == "sess-seed"
    assert ex2.state is I.State.RUNNING
    ev2 = drain(a, ex2.execution_id)
    assert ev2[0].data == {"session_id": "sess-seed", "resumed": True, "isolation": "none"}
    assert ev2[0].session_id == "sess-seed"
    assert ev2[1].data["text"] == "history: 1 turns"
    u2 = [e.data["usage"] for e in ev2 if e.type is I.EventType.USAGE][-1]
    assert u2["input_tokens"] == 130 and u2["output_tokens"] == 15 and u2["cost_usd"] == 0.015
    assert u2["input_tokens"] >= seed_usage["input_tokens"], "usage continues from the seed's"
    assert a.result(ex2.execution_id).state is I.State.SUCCEEDED
    # a second resume sees both earlier turns
    ev3 = drain(a, a.resume("sess-seed", "again").execution_id)
    assert ev3[1].data["text"] == "history: 2 turns"
    assert [e.data["usage"]["input_tokens"] for e in ev3 if e.type is I.EventType.USAGE] == [160]


@case
def scenario_unknown_scenario_is_invalid_request():
    a = fake_mod().FakeAdapter()
    e = raises(E.AdapterError, a.start, req("no_such_scenario"))
    assert e.info.code is E.ErrorCode.INVALID_REQUEST and "no_such_scenario" in e.info.message
    # no knob names the default scenario
    ex = a.start(I.StartRequest(prompt="p", cwd="/tmp"))
    assert drain(a, ex.execution_id)[-1].data["state"] == "succeeded"


@case
def reader_refuses_an_oversized_line_before_parsing_and_survives_deep_nesting():
    """CONTRACT.md "Errors": a reader limits a line's length; a line it cannot read is a
    malformed_event, never a crash, however it is malformed."""
    from wellforge_harness.fake import adapter as FA
    from wellforge_harness.fake import scenario as S
    parsed = []
    real = FA.json.loads
    big = '{"type": "message", "data": {"role": "a", "text": "' + "x" * FA.MAX_LINE_CHARS + '"}}'
    deep = "[" * 100000 + "]" * 100000

    def spy(text, *a, **kw):
        parsed.append(len(text))
        return real(text, *a, **kw)

    msgs = {}
    for name, raw in (("oversized", big), ("deep", deep)):
        sc = S.parse({"scenario": name, "description": "d", "steps": [
            {"at": 0.0, "wire": {"type": "session_started"}},
            {"at": 0.1, "raw": raw},
            {"at": 0.2, "wire": {"type": "session_ended", "data": {"state": "succeeded"}}}]})
        a = fake_mod().FakeAdapter(scenarios={name: sc})
        FA.json.loads = spy
        try:
            ev = drain(a, a.start(req(name)).execution_id)
        finally:
            FA.json.loads = real
        assert shape(ev) == [("session_started", H), ("error", A), ("session_ended", H)], name
        assert err(ev)["code"] == "malformed_event", name
        msgs[name] = err(ev)["message"]
    # Whether a 100k-deep array raises RecursionError depends on the Python build (the C
    # decoder on CI parses it, then the shape check rejects it); either way it is a
    # malformed_event, asserted above. The RecursionError path itself is forced below.
    assert "limit" in msgs["oversized"], msgs
    assert max(parsed) <= FA.MAX_LINE_CHARS, "the oversized line reached the parser"

    def deep_raises(text, *a, **kw):
        if text == "[[1]]":
            raise RecursionError("maximum recursion depth exceeded")
        return real(text, *a, **kw)

    sc = S.parse({"scenario": "rec", "description": "d", "steps": [
        {"at": 0.0, "wire": {"type": "session_started"}},
        {"at": 0.1, "raw": "[[1]]"},
        {"at": 0.2, "wire": {"type": "session_ended", "data": {"state": "succeeded"}}}]})
    a = fake_mod().FakeAdapter(scenarios={"rec": sc})
    FA.json.loads = deep_raises
    try:
        ev = drain(a, a.start(req("rec")).execution_id)
    except RecursionError:
        raise AssertionError("RecursionError escaped the reader")
    finally:
        FA.json.loads = real
    assert err(ev)["code"] == "malformed_event", ev
    assert "deeply" in err(ev)["message"], err(ev)["message"]


@case
def contract_states_the_reader_line_limit():
    from wellforge_harness.fake import adapter as FA
    assert "1,048,576" in md_section("Errors") and FA.MAX_LINE_CHARS == 1_048_576


@case
def scenario_wire_goes_through_the_strict_reader():
    """A scripted wire event the schema rejects is malformed input, not a crash and not a pass."""
    from wellforge_harness.fake import scenario as S
    sc = S.parse({"scenario": "bad_wire", "description": "d", "steps": [
        {"at": 0.0, "wire": {"type": "session_started"}},
        {"at": 0.1, "wire": {"type": "tool_call", "data": {"call_id": "c1"}}},  # no tool, no input
        {"at": 0.2, "wire": {"type": "session_ended", "data": {"state": "succeeded"}}}]})
    a = fake_mod().FakeAdapter(scenarios={"bad_wire": sc})
    ex = a.start(req("bad_wire"))
    ev = drain(a, ex.execution_id)
    assert shape(ev) == [("session_started", H), ("error", A), ("session_ended", H)]
    assert err(ev)["code"] == "malformed_event" and "tool" in err(ev)["cause"] + err(ev)["message"]
    # a line that names its own provenance is refused: only the adapter decides `source`
    sc2 = S.parse({"scenario": "forged", "description": "d", "steps": [
        {"at": 0.0, "wire": {"type": "session_started"}},
        {"at": 0.1, "raw": json.dumps({"type": "message", "source": "adapter",
                                       "data": {"role": "a", "text": "x"}})},
        {"at": 0.2, "wire": {"type": "session_ended", "data": {"state": "succeeded"}}}]})
    a2 = fake_mod().FakeAdapter(scenarios={"forged": sc2})
    ev2 = drain(a2, a2.start(req("forged")).execution_id)
    assert shape(ev2) == [("session_started", H), ("error", A), ("session_ended", H)]
    # a first line that is not session_started never creates a session
    sc3 = S.parse({"scenario": "no_start", "description": "d", "steps": [
        {"at": 0.0, "wire": {"type": "message", "data": {"role": "a", "text": "x"}}}]})
    a3 = fake_mod().FakeAdapter(scenarios={"no_start": sc3})
    e = raises(E.AdapterError, a3.start, req("no_start"))
    assert e.info.code is E.ErrorCode.INTERRUPTED and e.info.cause


# ── cancel in the middle of a stream, and against a deadline ────────────────────────────
@case
def cancel_mid_stream_cuts_what_comes_after():
    a = fake_mod().FakeAdapter()
    ex = a.start(req("success"))
    it = a.events(ex.execution_id)
    got = [next(it), next(it)]  # session_started, message
    assert a.cancel(ex.execution_id) is I.CancelOutcome.REQUESTED
    got += list(it)
    assert shape(got) == [("session_started", H), ("message", H), ("session_ended", A)]
    assert got[-1].data["state"] == "cancelled"


@case
def cancel_that_lands_before_the_deadline_wins():
    a = fake_mod().FakeAdapter()
    ex = a.start(req("long_running", timeout_s=1))
    a.cancel(ex.execution_id)
    assert drain(a, ex.execution_id)[-1].data["state"] == "cancelled"


@case
def a_deadline_before_the_cancel_wins():
    from wellforge_harness.fake import scenario as S
    sc = S.parse({"scenario": "late_cancel", "description": "d", "cancel_at": 2.0, "steps": [
        {"at": 0.0, "wire": {"type": "session_started"}},
        {"at": 3600.0, "wire": {"type": "session_ended", "data": {"state": "succeeded"}}}]})
    a = fake_mod().FakeAdapter(scenarios={"late_cancel": sc})
    ex = a.start(req("late_cancel", timeout_s=1))
    a.cancel(ex.execution_id)
    ev = drain(a, ex.execution_id)
    assert ev[-1].data["state"] == "timed_out"
    assert a.result(ex.execution_id).cancel_requested is True


@case
def a_cancel_and_a_deadline_at_the_same_instant_is_a_cancel():
    from wellforge_harness.fake import scenario as S
    sc = S.parse({"scenario": "tie", "description": "d", "cancel_at": 1.0, "steps": [
        {"at": 0.0, "wire": {"type": "session_started"}},
        {"at": 3600.0, "wire": {"type": "session_ended", "data": {"state": "succeeded"}}}]})
    a = fake_mod().FakeAdapter(scenarios={"tie": sc})
    ex = a.start(req("tie", timeout_s=1))
    a.cancel(ex.execution_id)
    assert drain(a, ex.execution_id)[-1].data["state"] == "cancelled"


@case
def interrupted_stream_before_a_late_cancel_stays_interrupted():
    from wellforge_harness.fake import scenario as S
    sc = S.parse({"scenario": "closed_first", "description": "d", "cancel_at": 9.0, "steps": [
        {"at": 0.0, "wire": {"type": "session_started"}}, {"at": 0.3, "eof": True}]})
    a = fake_mod().FakeAdapter(scenarios={"closed_first": sc})
    ex = a.start(req("closed_first"))
    a.cancel(ex.execution_id)
    assert drain(a, ex.execution_id)[-1].data["state"] == "interrupted"


@case
def a_cancelled_stream_that_closes_is_cancelled_not_interrupted():
    a = fake_mod().FakeAdapter()
    ex = a.start(req("interrupted"))
    a.cancel(ex.execution_id)
    ev = drain(a, ex.execution_id)
    assert ev[-1].data["state"] == "cancelled" and ev[-1].data["reason"]["code"] == "cancel_requested"


# ── every cell of the operations-per-state table ────────────────────────────────────────
def pending_probe(op):
    """Run `op(adapter, execution_id)` while the execution is PENDING (the fake's hook)."""
    out = {}

    def hook(adapter, execution_id):
        try:
            out["value"] = op(adapter, execution_id)
        except E.AdapterError as exc:
            out["error"] = exc.info

    a = fake_mod().FakeAdapter(on_pending=hook)
    a.start(req("slow_start"))
    return out


def want_error(info, code, retryable):
    assert info.code is code and info.retryable is retryable, info


def running():
    a = fake_mod().FakeAdapter()
    return a, a.start(req("long_running")).execution_id


def terminal():
    a, ex, _ = run("success")
    return a, ex.execution_id


def ops_cancel_pending():
    want_error(pending_probe(lambda a, i: a.cancel(i))["error"], E.ErrorCode.INVALID_STATE, True)


def ops_cancel_running():
    a, eid = running()
    assert a.cancel(eid) is I.CancelOutcome.REQUESTED
    assert a.cancel(eid) is I.CancelOutcome.ALREADY_REQUESTED


def ops_cancel_terminal():
    a, eid = terminal()
    before = a.result(eid)
    assert a.cancel(eid) is I.CancelOutcome.ALREADY_TERMINAL and a.result(eid) == before


def ops_cancel_unknown():
    want_error(raises(E.AdapterError, fake_mod().FakeAdapter().cancel, "exec-9999").info,
               E.ErrorCode.EXECUTION_NOT_FOUND, False)


def ops_events_pending():
    want_error(pending_probe(lambda a, i: a.events(i))["error"], E.ErrorCode.INVALID_STATE, True)


def ops_events_running():
    a, eid = running()
    it = a.events(eid)
    assert next(it).type is I.EventType.SESSION_STARTED
    want_error(raises(E.AdapterError, a.events, eid).info, E.ErrorCode.INVALID_STATE, False)


def ops_events_terminal():
    a = fake_mod().FakeAdapter()
    eid = a.start(req("success")).execution_id
    a.settle(eid)  # the harness has finished on its own: the stream is buffered, unread
    assert a.result(eid).state is I.State.SUCCEEDED
    full = list(a.events(eid))
    assert len(full) == 6 and full[-1].type is I.EventType.SESSION_ENDED
    want_error(raises(E.AdapterError, a.events, eid).info, E.ErrorCode.INVALID_STATE, False)


def ops_events_unknown():
    want_error(raises(E.AdapterError, fake_mod().FakeAdapter().events, "exec-9999").info,
               E.ErrorCode.EXECUTION_NOT_FOUND, False)


def ops_result_pending():
    want_error(pending_probe(lambda a, i: a.result(i))["error"], E.ErrorCode.INVALID_STATE, True)


def ops_result_running():
    a, eid = running()
    want_error(raises(E.AdapterError, a.result, eid).info, E.ErrorCode.INVALID_STATE, True)


def ops_result_terminal():
    a, eid = terminal()
    first = a.result(eid)
    assert isinstance(first, I.Result) and a.result(eid) == first == a.result(eid)


def ops_result_unknown():
    want_error(raises(E.AdapterError, fake_mod().FakeAdapter().result, "exec-9999").info,
               E.ErrorCode.EXECUTION_NOT_FOUND, False)


def ops_usage_pending():
    out = pending_probe(lambda a, i: a.usage(i))
    assert "error" not in out and out["value"] is None


def ops_usage_running():
    a = fake_mod().FakeAdapter()
    eid = a.start(req("success")).execution_id
    assert a.usage(eid) is None, "nothing reported yet"
    it = a.events(eid)
    for _ in range(5):  # through the usage event; the terminal is not yet read
        next(it)
    assert a.usage(eid) == I.Usage(input_tokens=120, output_tokens=40, cost_usd=0.01,
                                   cost_source="reported")
    want_error(raises(E.AdapterError, a.result, eid).info, E.ErrorCode.INVALID_STATE, True)


def ops_usage_terminal():
    a, eid = terminal()
    assert a.usage(eid) == a.result(eid).usage and a.usage(eid).input_tokens == 120


def ops_usage_unknown():
    want_error(raises(E.AdapterError, fake_mod().FakeAdapter().usage, "exec-9999").info,
               E.ErrorCode.EXECUTION_NOT_FOUND, False)


def ops_resume_running():
    a = fake_mod().FakeAdapter()
    sid = a.start(req("resume_seed")).session_id
    # resume_seed is still running (nothing was drained): one running execution per session
    want_error(raises(E.AdapterError, a.resume, sid, "again").info, E.ErrorCode.INVALID_STATE, True)


def ops_resume_terminal():
    a, ex, _ = run("resume_seed")
    new = a.resume(ex.session_id, "again")
    assert new.execution_id != ex.execution_id and new.session_id == ex.session_id


def ops_resume_unknown():
    want_error(raises(E.AdapterError, fake_mod().FakeAdapter().resume, "sess-nope", "p").info,
               E.ErrorCode.SESSION_NOT_FOUND, False)


def _register_ops_cells():
    for name, fn in sorted(globals().items()):
        if name.startswith("ops_") and callable(fn):
            def make(f=fn, n=name):
                def test():
                    f()
                test.__name__ = "operations_per_state__" + n[len("ops_"):]
                return test
            CASES.append(make())


_register_ops_cells()


@case
def operations_table_has_every_cell_tested():
    cells = {n[len("ops_"):] for n in globals() if n.startswith("ops_") and callable(globals()[n])}
    want = {f"{op}_{col}" for op in ("cancel", "events", "result", "usage") for col in
            ("pending", "running", "terminal", "unknown")} | {"resume_running", "resume_terminal",
                                                              "resume_unknown"}
    assert cells == want, cells ^ want


@case
def pending_resume_is_unreachable_and_the_table_says_so():
    body = md_section("Operations per state", 3)
    row = next(r for r in md_table(body) if "resume" in r[0])
    assert row[1].strip() in ("—", "-", "n/a", "not applicable"), row


# ── invariants over every scenario ──────────────────────────────────────────────────────
def run_all():
    """Every scenario started fresh on its own adapter: (name, adapter, events | AdapterError, exec)."""
    out = []
    for name in SCENARIOS:
        a = fake_mod().FakeAdapter()
        try:
            ex = a.start(req(name))
        except E.AdapterError as exc:
            out.append((name, a, exc, None))
            continue
        out.append((name, a, drain(a, ex.execution_id), ex))
    return out


@case
def every_scenario_keeps_the_stream_invariants():
    for name, a, ev, ex in run_all():
        if isinstance(ev, E.AdapterError):
            assert name in ("start_failure", "closed_before_session"), name
            continue
        assert [e.seq for e in ev] == list(range(len(ev))), name
        assert ev[0].type is I.EventType.SESSION_STARTED and ev[0].source == H, name
        terminals = I.terminal_events(ev)
        assert len(terminals) == 1 and ev[-1] is terminals[0], f"{name}: exactly one terminal, last"
        for e in ev:
            assert e.source in (H, A) and e.execution_id == ex.execution_id, name
            assert e.session_id == ex.session_id, name
            if e.source == A:
                assert e.type in I.ADAPTER_SOURCED_TYPES, (name, e.type)
            assert C.validate_wire("event", e.to_json()) == [], name
        if ev[-1].source == A:
            assert ev[-1].data["reason"] is not None, name
        r = a.result(ex.execution_id)
        assert r.state.value == ev[-1].data["state"], name
        assert r.process_succeeded is (ev[-1].data["state"] == "succeeded"), name
        assert C.validate_wire("result", r.to_json()) == [], name
        # interrupted is never success, whatever the way it got there
        if ev[-1].data["state"] == "interrupted":
            assert not r.process_succeeded and ev[-1].source == A, name


@case
def error_events_use_the_closed_set_with_the_default_retryable():
    codes = {c.value: c for c in E.ErrorCode}
    n = 0
    for name, a, ev, ex in run_all():
        infos = [ev.info] if isinstance(ev, E.AdapterError) else [
            E.ErrorInfo(codes[e.data["error"]["code"]], "", e.data["error"]["retryable"])
            for e in ev if e.type is I.EventType.ERROR]
        for info in infos:
            n += 1
            assert info.code in E.RETRYABLE_DEFAULT, (name, info.code)
            assert info.retryable is E.RETRYABLE_DEFAULT[info.code], (name, info)
    assert n >= 8


@case
def the_adapter_fabricates_no_harness_event():
    """Every harness-sourced event was scripted, in order, and nothing after the first terminal."""
    from wellforge_harness.fake import scenario as S
    for name, a, ev, ex in run_all():
        if isinstance(ev, E.AdapterError):
            continue
        scripted = []
        for step in S.load(name).steps:
            if step.wire is not None:
                scripted.append(step.wire["type"])
                if step.wire["type"] == "session_ended":
                    break
        got = [e.type.value for e in ev if e.source == H]
        assert got == scripted, (name, got, scripted)


@case
def deterministic_replay():
    def serialised():
        out = {}
        for name, a, ev, ex in run_all():
            if isinstance(ev, E.AdapterError):
                out[name] = ev.info.to_json()
            else:
                out[name] = ([e.to_json() for e in ev], a.result(ex.execution_id).to_json())
        return json.dumps(out, sort_keys=True)

    first, second = serialised(), serialised()
    assert first == second and len(first) > 2000


@case
def offline():
    import socket

    def refuse(*a, **k):
        raise AssertionError("a network call was attempted")

    real = (socket.socket.connect, socket.create_connection)
    socket.socket.connect, socket.create_connection = refuse, refuse
    try:
        run_all()
        a, ex, _ = run("resume_seed")
        drain(a, a.resume(ex.session_id, "p").execution_id)
    finally:
        socket.socket.connect, socket.create_connection = real


@case
def no_automatic_retry():
    for name, a, ev, ex in run_all():
        assert a.launches() == 1, f"{name}: the adapter launched {a.launches()} times"
        assert len(a.launch_log) == 1 and a.launch_log[0][1] == name
    # a retryable failure leaves the retry to the caller: nothing relaunches on its own
    a = fake_mod().FakeAdapter()
    for _ in range(2):
        raises(E.AdapterError, a.start, req("start_failure"))
    assert a.launches() == 2 and a.launches("exec-0001") == 1 and a.launches("exec-0002") == 1
    assert [x for x, _ in a.launch_log] == ["exec-0001", "exec-0002"], "execution ids are never reused"


# ── the declaration, and AC-3.2 (any capability can be made unsupported) ────────────────
FAKE_DECL = CONTRACT / "declarations" / "fake.runtime.json"


@case
def fake_declaration_is_a_test_double_runtime_declaration():
    d = C.load_declaration(str(FAKE_DECL))
    assert d.harness == "fake" and d.kind == "runtime" and d.test_double is True
    assert set(d.capabilities) == set(C.capability_ids())
    assert d.level_of("isolation") == "unsupported", "the full fake has no isolation"
    for cap, entry in d.capabilities.items():
        assert entry["level"] in ("native", "unsupported"), (cap, entry["level"])
        if entry["verification"] == "verified":
            assert entry["evidence"] and all(
                (ROOT / ev["path"]).exists() for ev in entry["evidence"] if "path" in ev)
    assert C.check_all(str(ROOT))[str(FAKE_DECL)] == []
    assert fake_mod().FakeAdapter().declaration().data == d.data


@case
def fake_operation_table_covers_exactly_the_exercisable_capabilities():
    from wellforge_harness.fake import adapter as FA
    covered = {cap for caps in FA.OPERATION_CAPABILITIES.values() for cap in caps}
    covered |= set(FA.REQUEST_FIELD_CAPABILITIES.values())
    want = {c for c in C.capability_ids() if C.exercised_in(c) is not None}
    assert covered == want, covered ^ want
    for op, caps in FA.OPERATION_CAPABILITIES.items():
        assert all(C.exercised_in(c) == op for c in caps), (op, caps)


def _use(cap, a):
    """A call that needs `cap`, on adapter `a`."""
    calls = {
        "start": lambda: a.start(req("success")),
        "events": lambda: a.events("exec-0001"),
        "structured_output": lambda: a.events("exec-0001"),
        "errors": lambda: a.events("exec-0001"),
        "cancel": lambda: a.cancel("exec-0001"),
        "resume": lambda: a.resume("sess-seed", "p"),
        "usage": lambda: a.usage("exec-0001"),
        "result": lambda: a.result("exec-0001"),
        "artifacts": lambda: a.result("exec-0001"),
        "timeout": lambda: a.start(req("success", timeout_s=5)),
        "isolation": lambda: a.start(req("success", isolation="worktree")),
        "tool_permissions": lambda: a.start(req("success", permissions=I.PermissionProfile("p", ("Read",)))),
    }
    return calls[cap]


@case
def override_each_capability():
    exercisable = [c for c in C.capability_ids() if C.exercised_in(c) is not None]
    assert len(exercisable) == 12
    for cap in exercisable:
        a = fake_mod().FakeAdapter(overrides={cap: "unsupported"})
        d = a.declaration()
        assert d.level_of(cap) == "unsupported" and d.level_of("start") == (
            "unsupported" if cap == "start" else "native"), cap
        assert C.validate_declaration(d.data) == [], cap
        e = raises(E.Unsupported, _use(cap, a))
        assert e.info.capability == cap and str(e) == f"Unsupported({cap})", cap
        assert a.launches() == 0 and a.launch_log == (), f"{cap}: nothing was launched"
    # the other operations of an overridden adapter still work
    a = fake_mod().FakeAdapter(overrides={"cancel": "unsupported"})
    ex = a.start(req("success"))
    assert drain(a, ex.execution_id)[-1].data["state"] == "succeeded"


@case
def full_fake_rejects_isolation_and_nothing_else_of_the_request():
    a = fake_mod().FakeAdapter()
    e = raises(E.Unsupported, a.start, req("success", isolation="worktree"))
    assert e.info.capability == "isolation" and a.launches() == 0
    assert a.start(req("success", isolation="none")).execution_id == "exec-0001", "no id was consumed"
    a.start(req("success", timeout_s=5, permissions=I.PermissionProfile("p", ("Read",))))


@case
def overrides_are_validated():
    raises(ValueError, fake_mod().FakeAdapter, overrides={"no_such_capability": "unsupported"})
    raises(ValueError, fake_mod().FakeAdapter, overrides={"cancel": "native"})


@case
def fake_is_never_offered_to_users():
    assert C.load_declaration(str(FAKE_DECL)).test_double is True
    sys.path.insert(0, str(ROOT / "adapters"))
    try:
        import deterministic
    finally:
        sys.path.pop(0)
    assert not [s for s in getattr(deterministic, "SCRIPTS", []) if "fake" in str(s)]
    for gen in ("codex", "copilot", "opencode"):
        text = (ROOT / "adapters" / gen / "generate.py").read_text(encoding="utf-8")
        assert "wellforge_harness.fake" not in text and "import fake" not in text, gen
    for shipped in ("wellforge-plugin", "wellforge-codex-plugin"):
        for f in (ROOT / shipped).rglob("*"):
            if f.is_file() and f.suffix in (".md", ".json", ".py", ".toml", ".sh"):
                rel = f.relative_to(ROOT).as_posix()
                assert not _harness_refs_refused(rel, f.read_text(encoding="utf-8", errors="replace")), f
    # the amended boundary admits exactly what it names (negative regressions)
    for rel, text in (("wellforge-plugin/scripts/forgenode/wiring.py", 'M = "wellforge_harness.fake"'),
                      ("wellforge-plugin/scripts/forgenode/wiring.py", 'M = "wellforge_harness.fake.adapter"'),
                      ("wellforge-plugin/scripts/forgenode/wiring.py", "import wellforge_harness"),
                      ("wellforge-plugin/scripts/forgenode/wiring.py", 'P = "adapters/runtime/wellforge_harness"'),
                      ("wellforge-plugin/scripts/forgenode/wiring.py", 'M = "wellforge_harness.claude_code.adapterx"'),
                      ("wellforge-plugin/scripts/forgenode/service.py", 'M = "wellforge_harness.claude_code.adapter"'),
                      ("wellforge-codex-plugin/x.py", 'M = "wellforge_harness.execution"')):
        assert _harness_refs_refused(rel, text), (rel, text)
    assert not _harness_refs_refused("wellforge-plugin/scripts/forgenode/wiring.py",
                                     'A = ("wellforge_harness.claude_code.adapter", "wellforge_harness.execution")')


# WF-008C (installed-node integration closure, G-A): the node's production wiring selects the Claude Code adapter for an
# autonomous node by module name, so wiring.py may name exactly the production adapter module and its contract
# module, and nothing else of the harness runtime (never the test double). Exact whole tokens, never a pattern.
# WF-008C G-C: the node bundle stager names the package once (HARNESS_PACKAGE), only to ship the real claude-code
# execution adapter into an installed node's release. It derives the module from the claude-code execution declaration,
# refuses a declaration that is a test double or points into fake/ or conformance/, and never stages, installs or verifies
# clean a release carrying either (`runtime_forbidden`; forgenode-bundle/-install tests).
_HARNESS_ADMITTED = {"wellforge-plugin/scripts/forgenode/wiring.py": {"wellforge_harness.claude_code.adapter",
                                                                       "wellforge_harness.execution"},
                     "wellforge-plugin/scripts/forgenode/bundle.py": {"wellforge_harness"}}


def _harness_refs_refused(rel, text):
    """The `wellforge_harness` references in a shipped file that its explicit admission does not cover."""
    allowed = _HARNESS_ADMITTED.get(rel, set())
    return [m for m in re.findall(r"wellforge_harness[\w./-]*", text) if m not in allowed]


@case
def the_guard_admits_only_the_bundle_stager_token():
    stager = "wellforge-plugin/scripts/forgenode/bundle.py"
    assert not _harness_refs_refused(stager, 'HARNESS_PACKAGE = "wellforge_harness"\n')
    # the stager naming anything more than the bare package still fails: never the fake or the conformance suites
    for bad in ("from wellforge_harness.fake import adapter\n", "import wellforge_harness.conformance.runtime_suite\n",
                'MOD = "wellforge_harness/fake/exec_adapter.py"\n', 'M = "wellforge_harness.claude_code.adapter"\n',
                'P = "wellforge_harnessx"\n'):
        assert _harness_refs_refused(stager, bad), bad
    # any other shipped file naming the package fails, wherever it is and whatever it is
    for rel in ("wellforge-plugin/scripts/forgenode/service.py", "wellforge-plugin/scripts/forgesched/config.py",
                "wellforge-plugin/scripts/forgenode/bundle_helpers.py", "wellforge-plugin/scripts/tests/x.test.py",
                "wellforge-plugin/skills/x/SKILL.md", "wellforge-codex-plugin/scripts/forgenode/bundle.py",
                "wellforge-plugin/config/node/x.json"):
        assert _harness_refs_refused(rel, 'HARNESS_PACKAGE = "wellforge_harness"\n'), rel
    # and the real stager names exactly that one token
    found = re.findall(r"wellforge_harness[\w./-]*", (ROOT / stager).read_text(encoding="utf-8"))
    assert found == ["wellforge_harness"], found


if __name__ == "__main__":
    wanted = sys.argv[1:]
    todo = [c for c in CASES if not wanted or c.__name__ in wanted]
    if wanted and len(todo) != len(wanted):
        sys.exit(f"unknown case(s): {sorted(set(wanted) - {c.__name__ for c in CASES})}")
    failed = 0
    for fn in todo:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - a test reports every failure
            failed += 1
            print(f"FAIL {fn.__name__}: {type(exc).__name__}: {exc}")
        else:
            print(f"ok   {fn.__name__}")
    print(f"\n{len(todo) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
