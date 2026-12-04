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
                    assert f.name == "prompt_suite.py", f"{f.name} may not use subprocess"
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
