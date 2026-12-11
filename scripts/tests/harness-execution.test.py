#!/usr/bin/env python3
"""Execution adapters (worker-launched), contract 0.2 (WF-009 T3): the decode rules, usage
accounting, the fake execution adapter and its worker, and the contract documents agreeing.

WHY THIS EXISTS. The headless runner trusts one thing from a harness: the outcome its adapter
decodes. If log text could say "success", if a second terminal or a crash could slip through, or
if a failed resume were accepted under a new session, the runner would accept work no harness
finished. So each decode rule is pinned here against bytes, the fake worker is run for real as a
subprocess (under this interpreter AND macOS /usr/bin/python3 3.9 when present, because it runs
inside a python:3.12-slim worker image and on the host), and the adapter is checked never to touch
a process: WF-008A is the only supervisor.

Run: python3 scripts/tests/harness-execution.test.py [case ...]      (stdlib only, no network)
"""
import ast
import glob
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "adapters" / "contract"
PKG = ROOT / "adapters" / "runtime" / "wellforge_harness"
sys.path.insert(0, str(ROOT / "adapters" / "runtime"))

from wellforge_harness import CONTRACT_VERSION  # noqa: E402
from wellforge_harness import contract as C  # noqa: E402
from wellforge_harness import errors as E  # noqa: E402
from wellforge_harness import execution as X  # noqa: E402
from wellforge_harness import interface as I  # noqa: E402
from wellforge_harness.fake import exec_adapter as FA  # noqa: E402
from wellforge_harness.fake.exec_adapter import FakeExecutionAdapter  # noqa: E402

WORKER = PKG / "fake" / "exec_worker.py"
EXEC_DECL = CONTRACT / "declarations" / "fake.execution.json"
PLANS = ROOT / "wellforge-plugin" / "config" / "workflows" / "compiled"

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


def interpreters():
    """This interpreter, plus macOS /usr/bin/python3 (3.9) when it exists."""
    out = [sys.executable]
    if os.path.isfile("/usr/bin/python3") and os.path.realpath("/usr/bin/python3") != \
            os.path.realpath(sys.executable):
        out.append("/usr/bin/python3")
    return out


def ctx(**kw):
    base = dict(run_id="run-1", task_id="execute", attempt_seq=1, procedure="native-execute",
                objective="build it", acceptance=("AC-1",), workdir="/tmp")
    base.update(kw)
    return X.LaunchContext(**base)


def lines(*objs):
    """Worker-format bytes: dicts as JSON lines, str verbatim."""
    out = []
    for o in objs:
        out.append(o if isinstance(o, str) else json.dumps(o))
    return ("\n".join(out) + "\n").encode()


def init(sid="s-1", resumed=False, model="m-1", effort=None):
    return {"type": "init", "session_id": sid, "resumed": resumed, "model": model,
            "effort": effort}


def result(status="success", text=None, error=None):
    return {"type": "result", "status": status, "text": text, "error": error}


def log(text):
    return {"type": "log", "text": text}


def msg(text, final=False):
    return {"type": "message", "role": "assistant", "text": text, "final": final}


def usage(**kw):
    u = {"type": "usage", "session_id": "s-1", "model": "m-1", "scope": "main",
         "cumulative_across_resume": True, "cost_kind": None, "input_tokens": None,
         "output_tokens": None, "cache_read_tokens": None, "cache_write_tokens": None,
         "cost_usd": None}
    u.update(kw)
    return u


def effect(eid, phase, repeatable=False):
    return {"type": "effect", "effect_id": eid, "phase": phase, "repeatable": repeatable}


ADAPTER = FakeExecutionAdapter(python=sys.executable)


def decode(data, complete=True, resume_session=None, chunk=None):
    chunks = [data] if chunk is None else [data[i:i + chunk] for i in range(0, len(data), chunk)]
    d = ADAPTER.decode(chunks, complete=complete, resume_session=resume_session)
    problems = X.decode_contract(d)
    assert problems == [], problems
    return d


# ── the contract documents ────────────────────────────────────────────────────────────
@case
def contract_is_0_2_and_still_0x():
    assert CONTRACT_VERSION == "0.2.0"
    ledger = C.load_versions()
    vers = [v["version"] for v in ledger["versions"]]
    assert vers[-2:] == ["0.1.0", "0.2.0"], vers
    assert C.check_ledger(ledger) == []
    assert ledger["versions"][-1]["capabilities"] == ledger["versions"][-2]["capabilities"], \
        "the 23 capabilities are unchanged by the extension"
    assert C.parse_semver(CONTRACT_VERSION) < (1, 0, 0)
    for p in C.declaration_paths():
        assert json.loads(pathlib.Path(p).read_text())["contract_version"] == CONTRACT_VERSION, p


@case
def schema_closed_sets_match_the_binding():
    d = C.runtime_schema()["$defs"]
    assert d["outcome"]["enum"] == list(X.OUTCOMES)
    assert list(X.OUTCOMES) == ["success", "error", "interrupted", "malformed", "resume_failed"]
    assert d["decoded_event"]["properties"]["type"]["enum"] == list(X.EVENT_TYPES)
    assert d["effect"]["properties"]["state"]["enum"] == list(X.EFFECT_STATES)
    assert d["usage_snapshot"]["properties"]["scope"]["enum"] == list(X.USAGE_SCOPES)
    assert d["usage_snapshot"]["properties"]["cost_kind"]["enum"] == list(X.COST_KINDS) + [None]
    names = d["launch_plan"]["properties"]["harness_config_dir"]["properties"]["name"]["enum"]
    assert set(names) == X.HARNESS_CONFIG_DIR_NAMES == {"CLAUDE_CONFIG_DIR", "CODEX_HOME"}
    assert set(d["decoded"]["required"]) == {
        "events", "session_id", "outcome", "terminal_seen", "usage", "model", "effort",
        "final_text", "effects"}
    assert set(d["launch_plan"]["required"]) == {
        "argv", "timeout_s", "required_credential_names", "harness_config_dir", "session_id"}
    decl = C.declaration_schema()
    assert decl["properties"]["kind"]["enum"] == ["prompt", "runtime", "execution"]
    assert set(decl["$defs"]["execution"]["properties"]["cap_kind"]["enum"]) == \
        set(X.CAP_KINDS) | {"unknown"}


def md_section(heading):
    text = (CONTRACT / "CONTRACT.md").read_text(encoding="utf-8")
    m = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    assert m, heading
    return m.group(1)


@case
def contract_md_states_one_supervisor_and_the_rules():
    body = md_section("Execution adapters (worker-launched)")
    flat = " ".join(body.split())
    for must in ("WF-008A owns process launch, termination, the workspace and its resources",
                 "There is no second supervisor", "never launches, signals or waits on the **attempt's** process",
                 "a **readiness probe**, from `readiness()` only, before any attempt exists",
                 "bounded (a hard timeout", "read-only", "non-interactive",
                 "The outcome comes only from a typed terminal event",
                 "Exactly one terminal event, and it is the last event", "resume_failed",
                 "cumulative_across_resume", "never summed together",
                 "no Codex execution adapter exists in WF-009",
                 "Codex is not installed on the validation node"):
        assert must in flat, must
    rows = [l for l in body.splitlines() if l.startswith("| `")]
    outcomes = [re.match(r"\| `([a-z_]+)`", l).group(1) for l in rows
                if re.match(r"\| `([a-z_]+)` \|", l) and re.match(r"\| `([a-z_]+)`", l).group(1)
                in X.OUTCOMES]
    assert outcomes == list(X.OUTCOMES), outcomes
    assert "Contract version: 0.2.0" in (CONTRACT / "CONTRACT.md").read_text()


@case
def runtime_adapter_interface_unchanged():
    ops = {n for n, v in vars(I.RuntimeAdapter).items() if getattr(v, "__isabstractmethod__", False)}
    assert ops == {"declaration", "start", "events", "cancel", "resume", "usage", "result"}, ops
    assert C.event_types() == ["session_started", "message", "tool_call", "tool_result",
                               "permission_decision", "usage", "error", "session_ended"]


# ── declarations ──────────────────────────────────────────────────────────────────────
@case
def fake_execution_declaration_matches_the_adapter():
    d = C.load_declaration(str(EXEC_DECL))
    assert (d.harness, d.kind, d.test_double) == ("fake", "execution", True)
    assert set(d.capabilities) == set(C.capability_ids())
    assert C.check_all(str(ROOT))[str(EXEC_DECL)] == []
    ex = d.execution
    caps = ADAPTER.capabilities()
    assert {k: ex[k] for k in ("procedures", "resume", "usage", "cap_kind")} == caps
    assert caps["cap_kind"] == "soft"
    assert ADAPTER.declaration().data == d.data
    assert d.data["implementation"]["path"] == "adapters/runtime/wellforge_harness/fake/exec_adapter.py"
    matrix = (ROOT / "docs" / "HARNESS-CAPABILITIES.md").read_text()
    assert "fake" not in matrix.lower(), "a test double is never offered"


def plan_procedures():
    """Every procedure.command and every non-step produced_by of the full and native plans."""
    want = set()
    files = sorted(glob.glob(str(PLANS / "*.plan.json")) + glob.glob(str(PLANS / "native" / "*.plan.json")))
    assert len(files) >= 5, files
    for f in files:
        plan = json.loads(pathlib.Path(f).read_text())
        steps = {s["id"] for s in plan["steps"]}
        for s in plan["steps"]:
            if s.get("procedure"):
                want.add(s["procedure"]["command"])
        grad = (plan.get("graduation") or {}).get("procedure")
        if grad:
            want.add(grad["command"])
        for g in plan["gates"]:
            if g["produced_by"] not in steps:
                want.add(g["produced_by"])
    return want


@case
def fake_declares_every_plan_procedure():
    want = plan_procedures() | {"native-execute", "native-review"}
    assert "ci" in want, "plan §17 R6: the ci producer is a gate procedure"
    procs = ADAPTER.capabilities()["procedures"]
    assert want <= set(procs), sorted(want - set(procs))
    assert {"prepare", "verify"} <= set(procs), "the native gate procedures"
    assert all(lvl == "native" for lvl in procs.values())


@case
def codex_execution_is_unknown_and_declared():
    d = C.load_declaration(str(CONTRACT / "declarations" / "codex.prompt.json"))
    ex = d.execution
    assert ex["verification"] == "declared" and ex["procedures"] == {}
    assert ex["resume"] == ex["usage"] == ex["cap_kind"] == "unknown"
    assert "No Codex execution adapter exists in WF-009" in ex["note"]
    assert "not installed on the validation node" in ex["note"] and ex["settle"]
    # nothing else of the Codex declaration claims more than before
    assert all(e["verification"] == "declared" for e in d.capabilities.values())
    matrix = (ROOT / "docs" / "HARNESS-CAPABILITIES.md").read_text()
    sect = matrix[matrix.index("## Execution adapters (worker-launched)"):]
    assert "| Codex | [`codex.prompt.json`]" in sect and "| none | unknown | unknown | unknown | declared |" in sect


@case
def declaration_schema_rules_for_execution():
    base = json.loads(EXEC_DECL.read_text())

    def problems(mut):
        d = json.loads(json.dumps(base))
        mut(d)
        return C.validate_declaration(d)
    assert problems(lambda d: None) == []
    assert any("execution" in p for p in problems(lambda d: d.pop("execution")))
    assert problems(lambda d: d["implementation"].update(kind="generator"))
    assert problems(lambda d: d["execution"].update(resume="sometimes"))
    assert problems(lambda d: d["execution"]["procedures"].update(ci="maybe"))
    assert any("settle" in p for p in problems(lambda d: d["execution"].update(usage="unknown")))
    assert problems(lambda d: d["execution"].update(verification="verified"))  # no evidence
    assert problems(lambda d: d["execution"].update(cap_kind="loose"))
    assert problems(lambda d: d["execution"].pop("references"))
    # a prompt declaration may carry the block, and an old one without it still validates
    codex = json.loads((CONTRACT / "declarations" / "codex.prompt.json").read_text())
    codex.pop("execution")
    assert C.validate_declaration(codex) == []


# ── the request side ──────────────────────────────────────────────────────────────────
@case
def launch_plan_and_context_validate():
    ok = X.LaunchPlan(argv=("/bin/x", "a"), timeout_s=5, harness_config_dir=("CODEX_HOME", "/s/h"))
    assert ok.harness_config_dir == ("CODEX_HOME", "/s/h")
    assert C.validate_wire("launch_plan", ok.to_json()) == []
    assert C.validate_wire("launch_plan", X.LaunchPlan(argv=["/bin/x"], timeout_s=1.5).to_json()) == []
    raises(ValueError, X.LaunchPlan, argv=("x",), timeout_s=5)
    raises(ValueError, X.LaunchPlan, argv=(), timeout_s=5)
    raises(TypeError, X.LaunchPlan, argv="/bin/x", timeout_s=5)
    for t in (0, -1, float("inf"), True):
        raises(ValueError, X.LaunchPlan, argv=("/bin/x",), timeout_s=t)
    raises(ValueError, X.LaunchPlan, argv=("/bin/x",), timeout_s=1, harness_config_dir=("HOME", "/h"))
    raises(ValueError, X.LaunchPlan, argv=("/bin/x",), timeout_s=1, harness_config_dir=("CODEX_HOME", "h"))
    raises(ValueError, X.LaunchPlan, argv=("/bin/x",), timeout_s=1, harness_config_dir="/h")
    raises(ValueError, X.LaunchPlan, argv=("/bin/x",), timeout_s=1, required_credential_names=("a-b",))
    assert C.validate_wire("launch_plan", {**ok.to_json(), "argv": []})
    raises(ValueError, ctx, workdir="rel")
    raises(ValueError, ctx, attempt_seq=0)
    raises(ValueError, ctx, budget_usd=-1)
    raises(ValueError, ctx, procedure="")
    raises(TypeError, ctx, tools="Bash")
    assert ctx(tools=["Read"]).tools == ("Read",)


@case
def readiness_is_binary_with_an_action():
    assert X.Readiness.ok().ready is True
    f = X.Readiness.fail("credential_unavailable", "run: claude auth login")
    assert (f.ready, f.code) == (False, "credential_unavailable")
    raises(ValueError, X.Readiness, False, "harness_unavailable", "")
    raises(ValueError, X.Readiness, False, "nope", "do x")
    raises(ValueError, X.Readiness, True, "harness_unavailable", "x")
    raises(TypeError, X.Readiness, 1)
    a = FakeExecutionAdapter(python="/nonexistent/python3")
    r = a.readiness(ctx())
    assert (r.ready, r.code) == (False, "harness_unavailable") and "/nonexistent/python3" in r.action
    a = FakeExecutionAdapter(python=sys.executable, worker="/nonexistent/exec_worker.py")
    r = a.readiness(ctx())
    assert not r.ready and "exec_worker.py" in r.action
    assert ADAPTER.readiness(ctx()).ready
    with tempfile.TemporaryDirectory() as ws:
        rel = FakeExecutionAdapter(python=sys.executable, worker="tools/exec_worker.py")
        assert not rel.readiness(ctx(workdir=ws)).ready
        os.makedirs(os.path.join(ws, "tools"))
        shutil.copy(WORKER, os.path.join(ws, "tools", "exec_worker.py"))
        assert rel.readiness(ctx(workdir=ws)).ready
    seen = []
    probe = FakeExecutionAdapter(python="/usr/local/bin/python3", worker="/w/exec_worker.py",
                                 path_exists=lambda p: seen.append(p) or True)
    assert probe.readiness(ctx()).ready and seen == ["/usr/local/bin/python3", "/w/exec_worker.py"]


@case
def fake_satisfies_the_protocol():
    assert isinstance(ADAPTER, X.ExecutionAdapter)
    assert ADAPTER.name == "fake"
    assert not isinstance(object(), X.ExecutionAdapter)


@case
def launch_plans_the_worker_argv():
    script = [{"do": "init"}, {"do": "result", "status": "success"}]
    a = FakeExecutionAdapter(python="/usr/local/bin/python3", worker="/work/exec_worker.py",
                             script=script, timeout_s=30)
    p = a.launch(ctx())
    assert p.argv[:3] == ("/usr/local/bin/python3", "/work/exec_worker.py", "--script")
    assert json.loads(p.argv[3]) == script
    assert p.timeout_s == 30 and p.required_credential_names == () and p.harness_config_dir is None
    assert "--session-id" in p.argv and p.session_id == p.argv[p.argv.index("--session-id") + 1]
    assert a.launch(ctx()).session_id == p.session_id, "deterministic per attempt"
    assert a.launch(ctx(attempt_seq=2)).session_id != p.session_id
    r = a.launch(ctx(resume_session="sess-9"))
    assert r.session_id == "sess-9" and r.argv[r.argv.index("--resume") + 1] == "sess-9"
    assert "--session-id" not in r.argv
    err = raises(E.Unsupported, a.launch, ctx(procedure="deploy-prod"))
    assert err.info.code is E.ErrorCode.UNSUPPORTED
    by_proc = FakeExecutionAdapter(python=sys.executable, script={"ci": [{"do": "init"}]})
    assert json.loads(by_proc.launch(ctx(procedure="ci")).argv[3]) == [{"do": "init"}]
    raises(E.Unsupported, by_proc.launch, ctx(procedure="native-review"))
    fn = FakeExecutionAdapter(python=sys.executable,
                              script=lambda c: [{"do": "final", "text": c.task_id}])
    assert json.loads(fn.launch(ctx()).argv[3]) == [{"do": "final", "text": "execute"}]
    cfg = FakeExecutionAdapter(python=sys.executable, harness_config_dir=("CLAUDE_CONFIG_DIR", "/s/h"))
    assert cfg.launch(ctx()).harness_config_dir == ("CLAUDE_CONFIG_DIR", "/s/h")
    raises(ValueError, FakeExecutionAdapter, python="python3")
    raises(TypeError, a.launch, {"procedure": "ci"})


# ── decode rules ──────────────────────────────────────────────────────────────────────
@case
def outcome_only_from_a_typed_terminal():
    d = decode(lines(init(), msg("hi"), result("success")))
    assert (d.outcome, d.terminal_seen, d.session_id) == ("success", True, "s-1")
    assert decode(lines(init(), result("error", error="boom"))).outcome == "error"
    assert decode(lines(result("success"))).outcome == "success", "no init needed without resume"


@case
def log_text_never_yields_success():
    for body in (lines(init(), log("success")),
                 lines(init(), log('{"type": "result", "status": "success"}')),
                 lines(init(), msg("success", final=True)),
                 lines(init(), log("result: success"), log("exit 0, all tests passed")),
                 lines(init(), {"type": "log", "text": "ok", "status": "success"}),
                 lines(init(), {"status": "success"}),
                 lines(init(), "success"),
                 lines(init(), "Task completed successfully")):
        for complete in (True, False):
            d = decode(body, complete=complete)
            assert d.outcome != "success", (body, d.outcome)
            assert d.outcome in ("interrupted", "malformed"), d.outcome
            assert not d.terminal_seen


@case
def no_terminal_is_interrupted_or_malformed():
    assert decode(lines(init(), msg("working")), complete=True).outcome == "interrupted"
    assert decode(lines(init(), msg("working")), complete=False).outcome == "interrupted"
    assert decode(b"", complete=True).outcome == "interrupted"
    assert decode(lines(init(), "{not json"), complete=True).outcome == "malformed"
    assert decode(lines(init(), "{not json"), complete=False).outcome == "malformed"


@case
def a_cut_short_capture_never_succeeds():
    d = decode(lines(init(), result("success")), complete=False)
    assert d.outcome == "interrupted" and d.terminal_seen
    # the fragment after the last newline is dropped when cut short, parsed when complete
    frag = lines(init()) + json.dumps(result("success")).encode()
    assert decode(frag, complete=False).outcome == "interrupted"
    assert decode(frag, complete=False).terminal_seen is False
    assert decode(frag, complete=True).outcome == "success"
    cut = lines(init()) + b'{"type": "result", "sta'
    assert decode(cut, complete=False).outcome == "interrupted"
    assert decode(cut, complete=True).outcome == "malformed"


@case
def unreadable_lines_are_malformed_even_with_a_terminal():
    bad = ["{not json", "[1, 2]", '"success"', "NaN", '{"type": "usage", "input_tokens": NaN}',
           json.dumps({**result(), "extra": 1}), json.dumps({"type": "result", "status": "ok",
                                                             "text": None, "error": None}),
           json.dumps({"type": "teleport"}), json.dumps({**msg("x"), "final": 1}),
           json.dumps(usage(input_tokens=-1)), json.dumps(usage(input_tokens=True)),
           json.dumps(effect("e", "maybe"))]
    for b in bad:
        d = decode(lines(init(), b, result("success")))
        assert d.outcome == "malformed", (b, d.outcome)
        errs = [e for e in d.events if e["type"] == "decode_error"]
        assert len(errs) == 1 and errs[0]["source"] == "adapter" and errs[0]["data"]["line"] == 2
        assert b not in json.dumps(errs[0]["data"]) or len(b) < 8, "the raw line is never copied"
    d = decode(lines(init()) + b"\xff\xfe\n" + lines(result()))
    assert d.outcome == "malformed"
    long = json.dumps(log("x" * (X.MAX_LINE_CHARS + 1)))
    assert decode(lines(init(), long, result())).outcome == "malformed"
    ok = json.dumps(log("x" * (X.MAX_LINE_CHARS - 40)))
    assert len(ok) <= X.MAX_LINE_CHARS and decode(lines(init(), ok, result())).outcome == "success"
    deep = "{\"a\": " * 200000 + "1" + "}" * 200000
    assert decode(lines(init(), deep, result())).outcome == "malformed"


@case
def exactly_one_terminal_and_it_is_last():
    assert decode(lines(init(), result(), result())).outcome == "malformed"
    assert decode(lines(init(), result("error"), result("success"))).outcome == "malformed"
    assert decode(lines(init(), result(), msg("after"))).outcome == "malformed"
    assert decode(lines(init(), result(), usage(input_tokens=5))).outcome == "malformed"
    d = decode(lines(init(), result(), result()))
    assert d.terminal_seen and sum(e["type"] == "terminal" for e in d.events) == 2


@case
def resume_with_another_session_is_resume_failed():
    ok = decode(lines(init("S", resumed=True), result()), resume_session="S")
    assert ok.outcome == "success" and ok.session_id == "S"
    for body in (lines(init("T"), result()), lines(init("T"), msg("x")),
                 lines(init("T"), result("error")), lines(result()),
                 lines(init("S"), init("T"), result())):
        d = decode(body, resume_session="S")
        assert d.outcome in ("resume_failed", "malformed"), (body, d.outcome)
        assert d.outcome != "success"
    assert decode(lines(init("T"), result()), resume_session="S").outcome == "resume_failed"
    assert decode(lines(result()), resume_session="S").outcome == "resume_failed"
    assert decode(lines(init("S"), init("T"), result())).outcome == "malformed", \
        "one attempt answers under one session"
    # without a requested resume, any session id is just recorded
    assert decode(lines(init("T"), result())).outcome == "success"


@case
def event_order_is_preserved_and_chunking_does_not_matter():
    body = lines(init(), msg("a"), usage(input_tokens=1), effect("e1", "intent"), log("l"),
                 effect("e1", "confirm"), msg("b", final=True), usage(input_tokens=3), result())
    d = decode(body)
    assert [e["seq"] for e in d.events] == list(range(9))
    assert [e["type"] for e in d.events] == ["session_init", "message", "usage", "effect", "log",
                                             "effect", "message", "usage", "terminal"]
    assert [e["data"].get("text") for e in d.events if e["type"] == "message"] == ["a", "b"]
    for n in (1, 2, 7, 64):
        assert decode(body, chunk=n) == d
    assert ADAPTER.decode(iter([body[:5], bytearray(body[5:])]), complete=True) == d


@case
def decoded_fields_model_effort_final_text_effects():
    d = decode(lines(init(model="opus-x", effort="high"), msg("draft", final=True),
                     effect("a", "intent", True), effect("a", "confirm", True),
                     effect("b", "intent", False),
                     effect("c", "confirm", True), result()))
    assert (d.model, d.effort, d.final_text) == ("opus-x", "high", "draft")
    assert list(d.effects) == [{"effect_id": "a", "repeatable": True, "state": "done"},
                               {"effect_id": "b", "repeatable": False, "state": "intended"},
                               {"effect_id": "c", "repeatable": None, "state": "unknown"}]
    d = decode(lines(init(model=None), result(text="the verdict")))
    assert (d.model, d.effort, d.final_text) == ("unknown", "unknown", "the verdict")
    assert decode(lines(result())).final_text is None


@case
def decode_contract_rejects_an_inconsistent_decoded():
    good = decode(lines(init(), usage(input_tokens=1), result()))
    j = good.to_json()

    def bad(mut):
        x = json.loads(json.dumps(j))
        mut(x)
        assert X.decode_contract(x), x
    bad(lambda x: x.update(outcome="succeeded"))
    bad(lambda x: x.update(terminal_seen=False))
    bad(lambda x: x["events"].pop())                                  # success, no terminal
    bad(lambda x: x["events"][-1]["data"].update(status="error"))      # status != outcome
    bad(lambda x: x["events"][0].update(seq=5))
    bad(lambda x: x["events"].insert(0, {"seq": 0, "type": "decode_error", "source": "adapter",
                                          "data": {"line": 1, "reason": "x"}}))
    bad(lambda x: x["events"][0].update(source="adapter"))             # only decode_error
    bad(lambda x: x.update(usage=[]))
    bad(lambda x: x.update(model=""))
    bad(lambda x: x["effects"].append({"effect_id": "e", "repeatable": True, "state": "gone"}))
    assert X.decode_contract(j) == [] and X.decode_contract(good) == []


@case
def adapter_never_touches_a_process():
    """AST: the adapter modules import nothing that spawns or signals, and call no os process API.
    Runtime: with every such entry point booby-trapped, capabilities/readiness/launch/decode run."""
    banned_mods = {"subprocess", "signal", "multiprocessing", "pty", "asyncio", "concurrent"}
    banned_os = re.compile(r"^(fork|forkpty|kill|killpg|wait|waitpid|wait3|wait4|waitid|system|"
                           r"popen|spawn\w*|exec\w*|posix_spawn\w*|pidfd_open|setsid|setpgid)$")
    for f in (PKG / "execution.py", PKG / "fake" / "exec_adapter.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    assert a.name.split(".")[0] not in banned_mods, (f.name, a.name)
            elif isinstance(node, ast.ImportFrom) and not node.level:
                assert (node.module or "").split(".")[0] not in banned_mods, (f.name, node.module)
                if node.module == "os":
                    assert not any(banned_os.match(a.name) for a in node.names), f.name
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and \
                    node.value.id == "os":
                assert not banned_os.match(node.attr), (f.name, node.attr)
    trapped = {}

    def trap(*a, **k):
        raise AssertionError("an execution adapter touched a process")
    targets = [(subprocess, "Popen"), (subprocess, "run"), (os, "kill"), (os, "fork"),
               (os, "waitpid"), (os, "system"), (os, "killpg"), (os, "execv")]
    for mod, name in targets:
        trapped[(mod, name)] = getattr(mod, name)
        setattr(mod, name, trap)
    try:
        a = FakeExecutionAdapter(python=sys.executable)
        a.capabilities()
        assert a.readiness(ctx()).ready
        a.launch(ctx())
        a.decode([lines(init(), result())], complete=True)
    finally:
        for (mod, name), fn in trapped.items():
            setattr(mod, name, fn)


# ── usage accounting ──────────────────────────────────────────────────────────────────
def snap(**kw):
    s = {k: v for k, v in usage().items() if k != "type"}
    s.update(kw)
    return s


@case
def usage_delta_math():
    first = snap(input_tokens=100, output_tokens=10, cost_usd=0.5, cost_kind="estimate")
    d = X.usage_delta(None, first)
    assert (d["input_tokens"], d["output_tokens"], d["cost_usd"]) == (100, 10, 0.5)
    assert d["cache_read_tokens"] is None, "missing is null, never 0"
    later = snap(input_tokens=160, output_tokens=25, cost_usd=0.8, cost_kind="estimate",
                 cache_read_tokens=7)
    d = X.usage_delta(first, later)
    assert (d["input_tokens"], d["output_tokens"], d["cost_usd"]) == (60, 15, 0.3)
    assert d["cache_read_tokens"] is None and any("cache_read_tokens" in n for n in d["notes"])
    raises(ValueError, X.usage_delta, first, snap(model="other", input_tokens=1))
    raises(ValueError, X.usage_delta, first, snap(session_id="s-2", input_tokens=1))
    down = X.usage_delta(later, snap(input_tokens=50, output_tokens=30, cost_usd=0.9,
                                     cost_kind="estimate"))
    assert down["input_tokens"] is None and "input_tokens: decreased" in down["notes"]
    assert down["output_tokens"] == 5
    mix = X.usage_delta(later, snap(input_tokens=170, cost_usd=1.0, cost_kind="actual"))
    assert mix["cost_usd"] is None and "cost_usd: cost_kind_mismatch" in mix["notes"]
    assert mix["input_tokens"] == 10


@case
def usage_delta_resume_counts_once():
    """Attempt 1 reports 100 then 150; the resumed attempt 2 reports cumulative 220 then 300.
    The run total is 300, not 150 + 300."""
    a1 = [snap(input_tokens=100), snap(input_tokens=150)]
    a2 = [snap(input_tokens=220), snap(input_tokens=300)]
    total, prev = 0, None
    for i, s in enumerate(a1 + a2):
        d = X.usage_delta(prev, s, resumed=(i == len(a1)))
        total += d["input_tokens"]
        prev = s
    assert total == 300
    # a harness that restarts its counters with each process: the resumed figures are new spend
    b2 = [snap(input_tokens=70, cumulative_across_resume=False),
          snap(input_tokens=150, cumulative_across_resume=False)]
    total, prev = 0, None
    for i, s in enumerate(a1 + b2):
        d = X.usage_delta(prev, s, resumed=(i == len(a1)))
        total += d["input_tokens"]
        prev = s
    assert total == 150 + 150
    # resumed but flagged cumulative: never re-counted
    assert X.usage_delta(a1[-1], a2[0], resumed=True)["input_tokens"] == 70


@case
def usage_snapshots_per_model_are_kept_apart():
    d = decode(lines(init(), usage(model="m-1", input_tokens=10), usage(model="m-2", input_tokens=3,
                                                                        scope="subagent"),
                     usage(model="m-1", input_tokens=25), result()))
    assert [(u["model"], u["input_tokens"], u["scope"]) for u in d.usage] == \
        [("m-1", 10, "main"), ("m-2", 3, "subagent"), ("m-1", 25, "main")]
    last = {}
    total = {}
    for u in d.usage:
        dl = X.usage_delta(last.get(u["model"]), u)
        total[u["model"]] = total.get(u["model"], 0) + dl["input_tokens"]
        last[u["model"]] = u
    assert total == {"m-1": 25, "m-2": 3}


# ── the worker, run for real ──────────────────────────────────────────────────────────
def run_worker(python, script, *, cwd, resume=None, timeout=20):
    a = FakeExecutionAdapter(python=python, worker=str(WORKER), script=script)
    plan = a.launch(ctx(workdir=cwd, resume_session=resume))
    r = subprocess.run(list(plan.argv), cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
    d = a.decode([r.stdout], complete=True, resume_session=resume)
    assert X.decode_contract(d) == [], X.decode_contract(d)
    return r, d, plan


def each_python(fn):
    def wrapper():
        for py in interpreters():
            with tempfile.TemporaryDirectory(prefix="wf-exec-") as ws:
                try:
                    fn(py, os.path.realpath(ws))
                except AssertionError as exc:
                    raise AssertionError(f"[{py}] {exc}") from exc
    wrapper.__name__ = fn.__name__
    return wrapper


@case
@each_python
def worker_success_writes_files_and_reports(py, ws):
    script = [{"do": "init", "model": "fake-1", "effort": "low"},
              {"do": "write", "path": "src/a.txt", "text": "one\n"},
              {"do": "write", "path": "src/a.txt", "text": "two\n", "append": True},
              {"do": "usage", "input_tokens": 12, "output_tokens": 3, "cost_usd": 0.01},
              {"do": "final", "text": "all done"}, {"do": "result", "status": "success"}]
    r, d, plan = run_worker(py, script, cwd=ws)
    assert r.returncode == 0, r.stderr
    assert d.outcome == "success" and d.session_id == plan.session_id
    assert (d.model, d.effort, d.final_text) == ("fake-1", "low", "all done")
    assert pathlib.Path(ws, "src", "a.txt").read_text() == "one\ntwo\n"
    u = d.usage[0]
    assert (u["input_tokens"], u["cost_usd"], u["cost_kind"], u["session_id"]) == \
        (12, 0.01, "estimate", plan.session_id)


@case
@each_python
def worker_error_crash_and_nothing_terminal(py, ws):
    r, d, _ = run_worker(py, [{"do": "init"}, {"do": "result", "status": "error", "error": "x"}], cwd=ws)
    assert (r.returncode, d.outcome) == (0, "error")
    r, d, _ = run_worker(py, [{"do": "init"}, {"do": "log", "text": "success"},
                              {"do": "crash", "code": 9}, {"do": "result", "status": "success"}],
                         cwd=ws)
    assert r.returncode == 9 and d.outcome == "interrupted" and not d.terminal_seen
    r, d, _ = run_worker(py, [{"do": "init"}, {"do": "log", "text": "success"},
                              {"do": "stderr", "text": "success"}], cwd=ws)
    assert r.returncode == 0 and d.outcome == "interrupted", "exit 0 + 'success' text is not success"
    assert b"success" in r.stderr
    r, d, _ = run_worker(py, [{"do": "init"}, {"do": "malformed"}, {"do": "result", "status": "success"}], cwd=ws)
    assert d.outcome == "malformed"
    r, d, _ = run_worker(py, [{"do": "init"}, {"do": "raw", "text": "success"}], cwd=ws)
    assert d.outcome == "malformed"
    r, d, _ = run_worker(py, [{"do": "init"}, {"do": "result", "status": "success"},
                              {"do": "result", "status": "success"}], cwd=ws)
    assert d.outcome == "malformed"
    r, d, _ = run_worker(py, [{"do": "init"}, {"do": "exit", "code": 4}], cwd=ws)
    assert (r.returncode, d.outcome) == (4, "interrupted")


@case
@each_python
def worker_sleeps_silently(py, ws):
    a = FakeExecutionAdapter(python=py, worker=str(WORKER),
                             script=[{"do": "sleep", "seconds": 30}, {"do": "init"}])
    plan = a.launch(ctx(workdir=ws))
    # the TEST spawns and kills here, standing in for WF-008A: the adapter never does
    proc = subprocess.Popen(list(plan.argv), cwd=ws, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        time.sleep(1.0)
        assert proc.poll() is None, "still sleeping"
    finally:
        proc.kill()
        out, err = proc.communicate(timeout=10)
    assert out == b"" and err == b"", (out, err)
    d = a.decode([out], complete=False)
    assert d.outcome == "interrupted" and d.events == ()


@case
@each_python
def worker_effects_are_counted(py, ws):
    counter = os.path.join(ws, "effects.log")
    script = [{"do": "init"},
              {"do": "effect", "id": "deploy", "repeatable": False, "counter": counter},
              {"do": "effect", "id": "notify", "repeatable": True, "counter": counter},
              {"do": "effect", "id": "half", "repeatable": True, "counter": counter,
               "confirm": False},
              {"do": "result", "status": "success"}]
    _, d, _ = run_worker(py, script, cwd=ws)
    assert [(e["effect_id"], e["repeatable"], e["state"]) for e in d.effects] == \
        [("deploy", False, "done"), ("notify", True, "done"), ("half", True, "intended")]
    run_worker(py, script, cwd=ws)
    got = [l.split()[0] for l in pathlib.Path(counter).read_text().splitlines()]
    assert got == ["deploy", "notify", "half"] * 2, "each real execution appends one line"
    r, _, _ = run_worker(py, [{"do": "effect", "id": "x", "counter": "rel.log"}], cwd=ws)
    assert r.returncode == 2 and b"absolute" in r.stderr


@case
@each_python
def worker_usage_snapshots_cumulative_and_per_model(py, ws):
    script = [{"do": "init"},
              {"do": "usage", "input_tokens": 10, "output_tokens": 1},
              {"do": "usage", "snapshots": [
                  {"model": "m-a", "input_tokens": 30, "scope": "main"},
                  {"model": "m-b", "input_tokens": 5, "scope": "subagent",
                   "cumulative_across_resume": False, "cost_usd": 0.2, "cost_kind": "actual"}]},
              {"do": "result", "status": "success"}]
    _, d, _ = run_worker(py, script, cwd=ws)
    assert [(u["model"], u["input_tokens"], u["scope"], u["cumulative_across_resume"], u["cost_kind"])
            for u in d.usage] == [("fake-model", 10, "main", True, None),
                                  ("m-a", 30, "main", True, None),
                                  ("m-b", 5, "subagent", False, "actual")]
    assert d.usage[0]["cache_write_tokens"] is None


@case
@each_python
def worker_resume_follows_the_request(py, ws):
    _, d, plan = run_worker(py, [{"do": "init"}, {"do": "result", "status": "success"}], cwd=ws,
                            resume="sess-41")
    assert "--resume" in plan.argv and d.outcome == "success" and d.session_id == "sess-41"
    assert d.events[0]["data"]["resumed"] is True
    _, d, _ = run_worker(py, [{"do": "init", "resume": "fail"}, {"do": "result", "status": "success"}],
                         cwd=ws, resume="sess-41")
    assert d.outcome == "resume_failed" and d.session_id not in (None, "sess-41")
    _, d, plan = run_worker(py, [{"do": "init"}, {"do": "result", "status": "success"}], cwd=ws)
    assert d.events[0]["data"]["resumed"] is False and d.session_id == plan.session_id


@case
@each_python
def worker_commits_only_when_git_exists(py, ws):
    script = [{"do": "init"}, {"do": "write", "path": "f.txt", "text": "x"},
              {"do": "commit", "message": "feat: fake work"}, {"do": "result", "status": "success"}]
    r, d, _ = run_worker(py, script, cwd=ws)
    assert r.returncode == 0 and d.outcome == "success"
    assert any(e["type"] == "log" and "commit skipped" in e["data"]["text"] for e in d.events)
    if not shutil.which("git"):
        return
    quiet = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(["git", "init", "-q", ws], check=True, env=quiet)
    r, d, _ = run_worker(py, script, cwd=ws)
    assert r.returncode == 0 and d.outcome == "success", r.stderr
    out = subprocess.run(["git", "-C", ws, "log", "--format=%s"], stdout=subprocess.PIPE,
                         check=True).stdout.decode().split("\n")
    assert out[0] == "feat: fake work"
    files = subprocess.run(["git", "-C", ws, "ls-files"], stdout=subprocess.PIPE,
                           check=True).stdout.decode().split()
    assert "f.txt" in files


@case
@each_python
def worker_refuses_a_bad_script(py, ws):
    for script in ([{"do": "write", "path": "../escape.txt", "text": "x"}],
                   [{"do": "write", "path": "/etc/x", "text": "x"}],
                   [{"do": "write", "path": ".git/config", "text": "x"}],
                   [{"do": "teleport"}], [{"do": "result", "status": "maybe"}]):
        r, d, _ = run_worker(py, script, cwd=ws)
        assert r.returncode == 2 and d.outcome != "success", (script, r.returncode)
    assert not pathlib.Path(ws).parent.joinpath("escape.txt").exists()
    r = subprocess.run([py, str(WORKER), "--script", "{}"], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE)
    assert r.returncode == 2
    r = subprocess.run([py, str(WORKER)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert r.returncode == 2


@case
def worker_is_standalone():
    """It is copied into a workspace and run by a bare interpreter: stdlib only, no WellForge."""
    tree = ast.parse(WORKER.read_text(encoding="utf-8"))
    stdlib = getattr(sys, "stdlib_module_names", None)
    for node in ast.walk(tree):
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert not node.level, "no relative import"
            mods = [node.module]
        for m in mods:
            assert "wellforge" not in m
            if stdlib:
                assert m.split(".")[0] in stdlib, m
    with tempfile.TemporaryDirectory() as ws:
        copy = os.path.join(ws, "exec_worker.py")
        shutil.copy(WORKER, copy)
        for py in interpreters():
            r = subprocess.run([py, "-I", copy, "--script", '[{"do": "init"}]'], cwd=ws,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            assert r.returncode == 0, (py, r.stderr)
            assert json.loads(r.stdout)["type"] == "init"
    print(f"     (worker run under: {', '.join(interpreters())})")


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
