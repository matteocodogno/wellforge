#!/usr/bin/env python3
"""The Claude Code execution adapter (WF-009 T9, plan §10, D4): argv, readiness, stream-json
decode, session and resume, usage and the native-review prompt format.

WHY THIS EXISTS. This adapter is the first real harness behind the headless runner. Its argv
decides what a `claude -p` attempt may touch, its readiness decides whether a run is refused
before any spend, and its decode is the only thing the runner trusts about what the attempt did.
So the argv is pinned flag by flag in both credential modes (no secret in it, ever), readiness is
run against fake `claude` scripts (logged in, not logged in, hung, missing) and must never prompt,
every synthetic stream-json fixture is decoded against the shared 0.2 rules, a resumed session's
cumulative usage is counted once, and the review prompt's block is parsed by the native gate's own
`parse_review`. No test calls a model: the fixtures are hand-written and the CLI is never run.

Run: python3 scripts/tests/claude-code-adapter.test.py [case ...]   (stdlib only, no network)
"""
import ast
import importlib.util
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "adapters" / "contract"
PKG = ROOT / "adapters" / "runtime" / "wellforge_harness"
FIXTURES = ROOT / "scripts" / "tests" / "fixtures" / "claude-code"
DECL = CONTRACT / "declarations" / "claude-code.execution.json"
sys.path.insert(0, str(ROOT / "adapters" / "runtime"))
sys.path.insert(0, str(ROOT / "wellforge-plugin" / "scripts"))

from wellforge_harness import contract as C  # noqa: E402
from wellforge_harness import errors as E  # noqa: E402
from wellforge_harness import execution as X  # noqa: E402
from wellforge_harness.claude_code import adapter as CA  # noqa: E402
from wellforge_harness.claude_code import probe as CP  # noqa: E402
from wellforge_harness.claude_code import prompts as CPR  # noqa: E402
from wellforge_harness.claude_code import ClaudeCodeExecutionAdapter, truncation  # noqa: E402
from forgeworker.backends.base import LaunchSpec  # noqa: E402


def _native_gate():
    sp = importlib.util.spec_from_file_location(
        "wf_native_gate", ROOT / "wellforge-plugin" / "scripts" / "native-gate.py")
    mod = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(mod)
    return mod


NG = _native_gate()
SID = "11111111-1111-4111-8111-111111111111"
CLAUDE = "/opt/fixture/bin/claude"
PLUGIN = "/opt/fixture/wellforge-plugin"
CONFIG = "/opt/fixture/state/harness/claude-code"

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


def ctx(**kw):
    base = dict(run_id="run-1", task_id="execute", attempt_seq=1, procedure="native-execute",
                objective="Make greet() return a greeting.",
                acceptance=("AC-1: greet('x') returns 'hello x'", "greet('') returns None"),
                workdir="/work/ws")
    base.update(kw)
    return X.LaunchContext(**base)


def adapter(**kw):
    base = dict(claude=CLAUDE, plugin_dir=PLUGIN, config_dir=CONFIG, platform="linux")
    base.update(kw)
    return ClaudeCodeExecutionAdapter(**base)


def fixture(name):
    return (FIXTURES / f"{name}.jsonl").read_bytes()


def decode(data, *, complete=True, resume_session=None, chunk=None):
    chunks = [data] if chunk is None else [data[i:i + chunk] for i in range(0, len(data), chunk)]
    d = adapter().decode(chunks, complete=complete, resume_session=resume_session)
    problems = X.decode_contract(d)
    assert problems == [], problems
    return d


def types(d):
    return [e["type"] for e in d.events]


# ── the declaration ───────────────────────────────────────────────────────────────────
@case
def declaration_matches_the_adapter():
    d = C.load_declaration(str(DECL))
    assert (d.harness, d.kind, d.test_double) == ("claude-code", "execution", False)
    assert set(d.capabilities) == set(C.capability_ids())
    assert C.check_all(str(ROOT))[str(DECL)] == []
    ex = d.execution
    caps = adapter().capabilities()
    assert {k: ex[k] for k in ("procedures", "resume", "usage", "cap_kind")} == caps
    assert caps == {"procedures": {"native-execute": "emulated", "native-review": "emulated"},
                    "resume": "native", "usage": "native", "cap_kind": "soft"}
    assert adapter().declaration().data == d.data
    assert d.data["implementation"]["path"] == \
        "adapters/runtime/wellforge_harness/claude_code/adapter.py"
    # every value is declared: verified needs live evidence, which this task does not have
    assert ex["verification"] == "declared" and "evidence" not in ex
    for cap, entry in d.capabilities.items():
        assert entry["verification"] == "declared", cap
        assert "evidence" not in entry, cap
    matrix = (ROOT / "docs" / "HARNESS-CAPABILITIES.md").read_text(encoding="utf-8")
    assert "claude-code.execution.json" in matrix


@case
def only_the_native_procedures_are_executable():
    """The full profile's procedures are plan_not_executable here (D5): launch refuses them."""
    a = adapter()
    assert isinstance(a, X.ExecutionAdapter)
    for proc in ("implement", "spec", "plan", "ci", "prepare", "verify", "orchestrate", "eval"):
        e = raises(E.Unsupported, a.launch, ctx(procedure=proc))
        assert e.adapter == "claude-code" and proc in e.capability
    raises(TypeError, a.launch, {"procedure": "native-execute"})
    for proc in CA.PROCEDURES:
        a.launch(ctx(procedure=proc))


@case
def configuration_is_validated():
    raises(ValueError, adapter, claude="claude")
    raises(ValueError, adapter, plugin_dir="wellforge-plugin")
    raises(ValueError, adapter, config_dir="state/harness")
    raises(ValueError, adapter, credential_mode="keychain")
    raises(ValueError, adapter, timeout_s=0)
    raises(ValueError, adapter, timeout_s=1.5)
    raises(TypeError, adapter, grants="ANTHROPIC_API_KEY=env:X")
    raises(ValueError, adapter, probe_timeout_s=0)


# ── launch: the argv ──────────────────────────────────────────────────────────────────
HOOKS_OFF = '{"disableAllHooks":true}'
BASE_FLAGS = ["--output-format", "stream-json", "--verbose", "--setting-sources", "user",
              "--strict-mcp-config", "--plugin-dir", PLUGIN, "--settings", HOOKS_OFF]
EXECUTE_DENY = ["Edit(.claude/**)", "Write(.claude/**)", "NotebookEdit(.claude/**)"]
REVIEW_DENY = ["Edit", "Write", "NotebookEdit"]
GIT_READ = ["Bash(git rev-parse:*)", "Bash(git log:*)", "Bash(git diff:*)", "Bash(git show:*)",
            "Bash(git status:*)"]


def _check_plan_crosses_to_the_worker(plan):
    """The plan is valid as a 0.2 wire launch_plan AND as a WF-008A LaunchSpec."""
    assert C.validate_wire("launch_plan", plan.to_json()) == []
    LaunchSpec(argv=plan.argv, timeout_s=plan.timeout_s,
               required_credential_names=plan.required_credential_names,
               harness_config=plan.harness_config_dir)


@case
def argv_login_mode_new_session():
    a = adapter()
    c = ctx(tools=("Read", "Edit", "Bash(git *)"))
    plan = a.launch(c)
    argv = list(plan.argv)
    session = str(uuid.uuid5(CA.SESSION_NAMESPACE, "run-1\0execute\x001"))
    assert argv[:2] == [CLAUDE, "-p"]
    assert argv[2] == CPR.execute_prompt(c) and not argv[2].startswith("-")
    assert argv[3:] == BASE_FLAGS + ["--permission-mode", "acceptEdits",
                                     "--permission-prompts", "none",
                                     "--disallowed-tools", *EXECUTE_DENY,
                                     "--allowed-tools", "Read", "Edit", "Bash(git *)",
                                     "--session-id", session], argv[3:]
    assert plan.session_id == session and a.session_for(c) == session
    assert plan.required_credential_names == ()
    assert plan.harness_config_dir == ("CLAUDE_CONFIG_DIR", CONFIG)
    assert plan.timeout_s == 3600 and isinstance(plan.timeout_s, int)
    assert "--bare" not in argv
    # stable for (run, task, attempt), different for the next attempt
    assert a.launch(c).session_id == session
    assert a.launch(ctx(attempt_seq=2)).session_id != session
    _check_plan_crosses_to_the_worker(plan)


@case
def argv_resume_model_effort_budget():
    a = adapter(timeout_s=900)
    plan = a.launch(ctx(resume_session=SID, model="opus", effort="high", budget_usd=2.5))
    argv = list(plan.argv)
    tail = argv[argv.index("--allowed-tools"):]
    assert tail == ["--allowed-tools", *CA.DEFAULT_TOOLS["native-execute"],
                    "--resume", SID, "--model", "opus", "--effort", "high",
                    "--max-budget-usd", "2.5"], tail
    assert "--session-id" not in argv and plan.session_id == SID and plan.timeout_s == 900
    assert a.launch(ctx(budget_usd=0.125)).argv[-1] == "0.125"
    _check_plan_crosses_to_the_worker(plan)
    # refusals: nothing is passed that the CLI could read as a name, a search or an option
    raises(ValueError, a.launch, ctx(resume_session="my-session"))
    raises(ValueError, a.launch, ctx(resume_session="--fork-session"))
    raises(ValueError, a.launch, ctx(effort="extreme"))
    raises(ValueError, a.launch, ctx(model="--dangerously-skip-permissions"))
    raises(ValueError, a.launch, ctx(model="opus --bare"))
    raises(ValueError, a.launch, ctx(budget_usd=0))
    raises(ValueError, a.launch, ctx(budget_usd=1e-9))
    raises(ValueError, a.launch, ctx(tools=("--permission-mode",)))
    raises(ValueError, a.launch, ctx(tools=("Read\nBash",)))
    raises(ValueError, a.launch, ctx(objective="x" * (CPR.PROMPT_MAX_BYTES + 1)))


def _flag_values(argv, flag):
    """The values of a variadic flag: up to the next `--option`."""
    i = argv.index(flag) + 1
    out = []
    while i < len(argv) and not argv[i].startswith("--"):
        out.append(argv[i])
        i += 1
    return out


@case
def argv_review_is_read_only():
    """M1: whatever tools the request names, the reviewer's allowed set is the intersection with
    the read-only set, and Edit/Write/NotebookEdit are denied explicitly (deny wins over allow)."""
    a = adapter()
    plan = a.launch(ctx(procedure="native-review", task_id="review"))      # no request: the default
    argv = list(plan.argv)
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    tools = _flag_values(argv, "--allowed-tools")
    assert tools == list(CA.DEFAULT_TOOLS["native-review"]) == ["Read", "Glob", "Grep", *GIT_READ]
    assert not {"Edit", "Write", "Bash", "NotebookEdit"} & set(tools)
    assert all(t.startswith(("Read", "Glob", "Grep", "Bash(git ")) for t in tools)
    assert _flag_values(argv, "--disallowed-tools") == REVIEW_DENY
    # the request's default tool list (Read Glob Grep Edit Write) is what the supervisor passes
    argv = list(a.launch(ctx(procedure="native-review", tools=("Read", "Glob", "Grep", "Edit", "Write"))).argv)
    assert _flag_values(argv, "--allowed-tools") == ["Read", "Glob", "Grep"]
    assert _flag_values(argv, "--disallowed-tools") == REVIEW_DENY
    # a hostile request: write tools and unrestricted Bash are dropped, not honoured
    argv = list(a.launch(ctx(procedure="native-review",
                             tools=("Edit", "Write", "NotebookEdit", "Bash", "Bash(rm -rf:*)",
                                    "Read", "Bash(git diff:*)", "Bash(git push:*)"))).argv)
    assert _flag_values(argv, "--allowed-tools") == ["Read", *GIT_READ], argv
    assert _flag_values(argv, "--disallowed-tools") == REVIEW_DENY
    # a bare Bash is narrowed to the git-read patterns (never unrestricted)
    argv = list(a.launch(ctx(procedure="native-review", tools=("Bash",))).argv)
    assert _flag_values(argv, "--allowed-tools") == GIT_READ
    # nothing read-only left: the reviewer is not launched with an empty (or widened) list
    raises(ValueError, a.launch, ctx(procedure="native-review", tools=("Edit", "Write")))
    raises(ValueError, a.launch, ctx(procedure="native-review", tools=("Bash(rm:*)",)))


@case
def argv_denies_hook_and_settings_widening():
    """M2: every attempt carries the deny list and a --settings object that disables hooks, so a
    `.claude/settings.json` a worker wrote cannot widen the allowlist or add hooks."""
    a = adapter()
    for proc, deny in (("native-execute", EXECUTE_DENY), ("native-review", REVIEW_DENY)):
        for mode_kw in ({}, dict(credential_mode="api-key", grants=("ANTHROPIC_API_KEY=env:K",))):
            argv = list(adapter(**mode_kw).launch(ctx(procedure=proc, tools=("Read", "Glob"))).argv)
            assert argv.count("--settings") == 1
            assert json.loads(argv[argv.index("--settings") + 1]) == {"disableAllHooks": True}
            assert argv[argv.index("--settings") + 1] == HOOKS_OFF
            assert _flag_values(argv, "--disallowed-tools") == deny, (proc, mode_kw)
            assert argv.index("--disallowed-tools") < argv.index("--allowed-tools")
            # D-SETTINGS-1: the dedicated config dir only; the repository's settings never load
            assert argv.count("--setting-sources") == 1
            assert argv[argv.index("--setting-sources") + 1] == "user"
            assert "--strict-mcp-config" in argv
    # the deny list never names what the request allows to be unrestricted
    argv = list(a.launch(ctx(tools=("Read", "Edit", "Write", "Bash"))).argv)
    assert "Bash" in _flag_values(argv, "--allowed-tools")
    assert not {"Bash", "Read"} & set(_flag_values(argv, "--disallowed-tools"))


@case
def argv_api_key_mode():
    a = adapter(credential_mode="api-key", grants=("ANTHROPIC_API_KEY=env:WF_RUNNER_KEY",))
    plan = a.launch(ctx(model="sonnet"))
    argv = list(plan.argv)
    assert argv[-1] == "--bare" and argv.count("--bare") == 1
    assert argv[3:3 + len(BASE_FLAGS)] == BASE_FLAGS
    assert plan.required_credential_names == ("ANTHROPIC_API_KEY",)
    assert plan.harness_config_dir == ("CLAUDE_CONFIG_DIR", CONFIG)
    _check_plan_crosses_to_the_worker(plan)


@case
def no_secret_and_no_bypass_in_argv():
    secret = "sk-ant-fixture-" + uuid.uuid4().hex
    old = os.environ.get("WF_RUNNER_KEY")
    os.environ["WF_RUNNER_KEY"] = secret
    try:
        for mode in ("login", "api-key"):
            a = adapter(credential_mode=mode, grants=("ANTHROPIC_API_KEY=env:WF_RUNNER_KEY",))
            for proc in CA.PROCEDURES:
                plan = a.launch(ctx(procedure=proc, model="opus", effort="max", budget_usd=1))
                text = json.dumps(plan.to_json())
                assert secret not in text
                for banned in ("bypassPermissions", "--dangerously", "--api-key",
                               "apiKeyHelper", "ANTHROPIC_API_KEY=", "--mcp-config"):
                    assert banned not in " ".join(plan.argv[3:]), (mode, banned)
                assert all("\0" not in x for x in plan.argv)
    finally:
        if old is None:
            os.environ.pop("WF_RUNNER_KEY", None)
        else:
            os.environ["WF_RUNNER_KEY"] = old
    # the adapter cannot read a secret: no environment access anywhere in its modules
    for f in ("adapter.py", "prompts.py"):
        src = (PKG / "claude_code" / f).read_text(encoding="utf-8")
        assert "os.environ" not in src and "getenv" not in src, f
    probe_src = (PKG / "claude_code" / "probe.py").read_text(encoding="utf-8")
    assert "os.environ" not in probe_src and "getenv" not in probe_src


@case
def launch_and_decode_never_touch_a_process():
    """AST: adapter.py and prompts.py import nothing that spawns or signals. Runtime: with every
    such entry point booby-trapped, capabilities, launch, decode and api-key readiness run (its one
    process, the `--help` controls probe of probe.py, replaced by its seam)."""
    banned_mods = {"subprocess", "signal", "multiprocessing", "pty", "asyncio", "concurrent"}
    banned_os = re.compile(r"^(fork|forkpty|kill|killpg|wait|waitpid|system|popen|spawn\w*|"
                           r"exec\w*|posix_spawn\w*|setsid|setpgid)$")
    for f in ("adapter.py", "prompts.py"):
        tree = ast.parse((PKG / "claude_code" / f).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for al in node.names:
                    assert al.name.split(".")[0] not in banned_mods, (f, al.name)
            elif isinstance(node, ast.ImportFrom) and not node.level:
                assert (node.module or "").split(".")[0] not in banned_mods, (f, node.module)
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and \
                    node.value.id == "os":
                assert not banned_os.match(node.attr), (f, node.attr)
    trapped = {}

    def trap(*a, **k):
        raise AssertionError("the adapter touched a process")
    targets = [(subprocess, "Popen"), (subprocess, "run"), (os, "kill"), (os, "fork"),
               (os, "waitpid"), (os, "system"), (os, "killpg"), (os, "execv")]
    for mod, name in targets:
        trapped[(mod, name)] = getattr(mod, name)
        setattr(mod, name, trap)
    try:
        a = adapter()
        a.capabilities()
        a.launch(ctx())
        a.launch(ctx(procedure="native-review"))
        a.decode([fixture("success")], complete=True)
        with tempfile.TemporaryDirectory() as tmp:
            claude, plugin, config = _layout(tmp, "")
            k = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=plugin, config_dir=config,
                                           credential_mode="api-key",
                                           grants=("ANTHROPIC_API_KEY=env:WF_KEY",),
                                           controls_probe=lambda *a: CP.ControlsStatus("ok"))
            assert k.readiness(ctx()).code == "harness_unavailable"     # reserved (D3), after its checks
    finally:
        for (mod, name), fn in trapped.items():
            setattr(mod, name, fn)


# ── prompts ───────────────────────────────────────────────────────────────────────────
@case
def execute_prompt_states_the_boundaries():
    c = ctx()
    p = CPR.execute_prompt(c)
    assert c.objective in p
    assert "- AC-1: greet('x') returns 'hello x'" in p
    assert "- AC-2: greet('') returns None" in p, "an unnumbered criterion gets its position"
    for must in ("Do not decide acceptance", "Change nothing outside the current workspace",
                 "never ask one", "no push", "AGENTS.md"):
        assert must in p, must
    assert not p.startswith("-")
    assert CPR.criteria(["**AC-3.1**: bold id", "  spaced\n  text "]) == \
        [("AC-3.1", "bold id"), ("AC-2", "spaced text")]


@case
def review_prompt_block_is_what_parse_review_reads():
    c = ctx(procedure="native-review", acceptance=("AC-1: a", "AC-2.1: b", "c"))
    p = CPR.review_prompt(c)
    for must in ("READ-ONLY", "git rev-parse HEAD", "nothing after it"):
        assert must in p, must
    template = CPR.review_template(c.acceptance)
    assert p.rstrip("\n").endswith(template), "the block ends the prompt, verbatim"
    # the keys, in parse_review's order and spelling
    keys = [ln.split(":")[0] for ln in template.splitlines()[1:] if not ln.startswith("  ")]
    assert keys == list(CPR.REVIEW_KEYS)
    # an unedited template is never a verdict
    raises(SystemExit, NG.parse_review, "reply\n\n" + template)
    # filled in exactly as instructed: every <...> placeholder replaced
    sha = "0123456789abcdef0123456789abcdef01234567"
    fills = iter(["tests/test_greet.py:3", "tests/test_greet.py:9", "tests/test_greet.py:14"])
    out = []
    for ln in template.splitlines():
        if ln.startswith("revision:"):
            ln = f"revision: {sha}"
        elif ln.startswith("verdict:"):
            ln = "verdict: PASS"
        elif ln.startswith("  - AC-"):
            ln = re.sub(r"<[^>]*>", next(fills), ln)
        elif ln.startswith("  - "):
            ln = "  - none"
        out.append(ln)
    rec = NG.parse_review("I reviewed it.\n\n" + "\n".join(out) + "\n")
    assert rec["verdict"] == "PASS" and rec["revision"] == sha
    assert rec["acs"] == {"AC-1": "tests/test_greet.py:3", "AC-2.1": "tests/test_greet.py:9",
                          "AC-3": "tests/test_greet.py:14"}
    assert rec["blocking"] == [] and rec["notes"] == [] and rec["security"] == []
    # a blocking finding turns a PASS into a FAIL, as the prompt says
    blocked = "\n".join(out).replace("blocking:\n  - none", "blocking:\n  - no test, x.py:1")
    assert NG.parse_review(blocked)["verdict"] == "FAIL"


# ── readiness ─────────────────────────────────────────────────────────────────────────
def _layout(tmp, script, *, mode=0o700):
    """A fake `claude` (a Python script run by this interpreter), a plugin dir and a config dir."""
    bindir = os.path.join(tmp, "bin")
    os.makedirs(bindir)
    claude = os.path.join(bindir, "claude")
    with open(claude, "w", encoding="utf-8") as fh:
        fh.write(f"#!{sys.executable} -I\n{HELP_PREFIX}{script}")
    os.chmod(claude, 0o755)
    plugin = os.path.join(tmp, "wellforge-plugin")
    os.makedirs(plugin)
    config = os.path.join(tmp, "state", "harness", "claude-code")
    os.makedirs(config)
    os.chmod(config, mode)
    return claude, plugin, config


HELP_TEXT = "Usage: claude [options]\n" + "".join(f"  {f} <x>  text\n" for f in CA.REQUIRED_CONTROLS) + "  --help\n"
HELP_PREFIX = ("import sys as _s, os as _o\nif _s.argv[1:] == ['--help']:\n"
               "    _o.makedirs(_o.path.join(_o.environ['HOME'], 'help-seen'), exist_ok=True)\n"
               f"    print({HELP_TEXT!r}); _s.exit(0)\n")

STATUS = """import json, os, sys
assert sys.argv[1:] == ["auth", "status", "--json"], sys.argv
report = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "probe-report.json")
with open(report, "w") as fh:
    json.dump({"env": sorted(os.environ), "home": os.environ["HOME"],
               "home_entries": os.listdir(os.environ["HOME"]), "cwd": os.getcwd(),
               "stdin_tty": sys.stdin.isatty(), "stdin": sys.stdin.read()}, fh)
print(json.dumps(%s, indent=2))
sys.exit(%d)
"""


def _ready(tmp, script, **kw):
    claude, plugin, config = _layout(tmp, script)
    kw.setdefault("platform", "linux")
    a = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=plugin, config_dir=config, **kw)
    return a, config


@case
def readiness_logged_in():
    with tempfile.TemporaryDirectory() as tmp:
        body = {"loggedIn": True, "authMethod": "claude.ai", "email": "x@example.invalid",
                "orgName": "fixture", "configDirectory": "/x"}
        a, config = _ready(tmp, STATUS % (repr(body), 0))
        r = a.readiness(ctx())
        assert r.ready and r.code is None
        rep = json.load(open(os.path.join(config, "probe-report.json")))
        # only PATH, HOME and CLAUDE_CONFIG_DIR; HOME is a fresh empty dir, removed afterwards
        extra = set(rep["env"]) - {"PATH", "HOME", "CLAUDE_CONFIG_DIR"}
        assert extra <= {"__CF_USER_TEXT_ENCODING", "LC_CTYPE"}, rep["env"]
        assert {"PATH", "HOME", "CLAUDE_CONFIG_DIR"} <= set(rep["env"])
        assert rep["home"] != os.path.expanduser("~") and rep["home_entries"] == []
        assert not os.path.exists(rep["home"]), "the probe HOME is removed"
        assert os.path.realpath(rep["cwd"]) == os.path.realpath(rep["home"])
        assert rep["stdin_tty"] is False and rep["stdin"] == "", "stdin is /dev/null"
    # the parser keeps loggedIn and authMethod only
    s = CP.parse_status(json.dumps(body).encode())
    assert (s.state, s.logged_in, s.auth_method) == ("ok", True, "claude.ai")
    assert set(vars(s)) == {"state", "logged_in", "auth_method"}


@case
def readiness_not_logged_in_names_the_exact_login_command():
    with tempfile.TemporaryDirectory() as tmp:
        body = {"loggedIn": False, "authMethod": "none", "apiProvider": "firstParty"}
        a, config = _ready(tmp, STATUS % (repr(body), 1))
        r = a.readiness(ctx())
        assert (r.ready, r.code) == (False, "credential_unavailable")
        assert r.action == f"CLAUDE_CONFIG_DIR={config} claude auth login --claudeai", r.action
        # logged in but no method is not a login either
        b, config2 = _ready(os.path.join(tmp, "b"),
                            STATUS % (repr({"loggedIn": True, "authMethod": "none"}), 0))
        assert b.readiness(ctx()).code == "credential_unavailable"


@case
def readiness_hang_is_harness_unavailable_and_the_group_dies():
    with tempfile.TemporaryDirectory() as tmp:
        script = """import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
with open(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "pids"), "w") as fh:
    fh.write("%d %d" % (os.getpid(), child.pid))
time.sleep(120)
"""
        a, config = _ready(tmp, script, probe_timeout_s=1.5)
        t0 = time.monotonic()
        r = a.readiness(ctx())
        took = time.monotonic() - t0
        assert (r.ready, r.code) == (False, "harness_unavailable"), r
        assert "did not answer within 1.5 s" in r.action
        assert took < 10, took
        pids = [int(p) for p in open(os.path.join(config, "pids")).read().split()]
        deadline = time.monotonic() + 5
        alive = pids
        while alive and time.monotonic() < deadline:
            alive = [p for p in pids if _alive(p)]
            time.sleep(0.05)
        assert not alive, f"left running: {alive}"


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # a zombie child of ours would count as alive: these are not our children (the probe's are
    # reaped by the probe; the grandchild is reparented), so kill(0) is the answer
    return True


@case
def readiness_missing_or_broken_binary():
    with tempfile.TemporaryDirectory() as tmp:
        claude, plugin, config = _layout(tmp, "print('{}')\n")
        missing = ClaudeCodeExecutionAdapter(claude=os.path.join(tmp, "nope", "claude"),
                                             plugin_dir=plugin, config_dir=config, platform="linux")
        r = missing.readiness(ctx())
        assert (r.ready, r.code) == (False, "harness_unavailable") and "install Claude" in r.action
        os.chmod(claude, 0o644)
        r = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=plugin,
                                       config_dir=config, platform="linux").readiness(ctx())
        assert r.code == "harness_unavailable", "a non-executable binary is not a harness"
        os.chmod(claude, 0o755)
        # it runs but writes no JSON status
        with open(claude, "w") as fh:
            fh.write(f"#!{sys.executable} -I\n{HELP_PREFIX}print('Please log in')\n")
        r = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=plugin, config_dir=config,
                                       platform="linux").readiness(ctx())
        assert r.code == "harness_unavailable" and "no readable status" in r.action
        # a CLI that does not answer --help with the controls is refused before auth status
        with open(claude, "w") as fh:
            fh.write(f"#!{sys.executable} -I\nprint('Please log in')\n")
        r = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=plugin, config_dir=config,
                                       platform="linux").readiness(ctx())
        assert r.code == "harness_unavailable" and "--help" in r.action, r
        # no plugin dir
        r = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=os.path.join(tmp, "np"),
                                       config_dir=config, platform="linux").readiness(ctx())
        assert r.code == "harness_unavailable" and "wellforge-plugin" in r.action
    for raw in (b"", b"[]", b'{"loggedIn": "yes"}', b"\xff", b"not json"):
        assert CP.parse_status(raw).state == "unreadable", raw


@case
def readiness_config_dir_must_be_owner_only():
    calls = []

    def probe(*a):
        calls.append(a)
        return CP.AuthStatus("ok", True, "claude.ai")
    with tempfile.TemporaryDirectory() as tmp:
        claude, plugin, config = _layout(tmp, "", mode=0o755)
        a = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=plugin, config_dir=config,
                                       probe=probe, platform="linux")
        r = a.readiness(ctx())
        assert (r.code, r.action) == ("credential_unavailable", f"chmod 700 {config}")
        os.chmod(config, 0o700)
        assert a.readiness(ctx()).ready and len(calls) == 1
        os.rmdir(config)
        r = a.readiness(ctx())
        assert r.code == "credential_unavailable" and r.action.startswith(f"mkdir -m 700 {config}")
        assert r.action.endswith(f"CLAUDE_CONFIG_DIR={config} claude auth login --claudeai")
        os.symlink(tmp, config)
        assert "symlink" in a.readiness(ctx()).action
        assert len(calls) == 1, "no probe runs before the config dir is right"


@case
def readiness_api_key_is_reserved_checks_its_grant_and_reads_no_value():
    def probe(*a):
        raise AssertionError("api-key readiness never runs auth status")
    with tempfile.TemporaryDirectory() as tmp:
        claude, plugin, config = _layout(tmp, "")
        for grants, ok in ((("ANTHROPIC_API_KEY=env:WF_RUNNER_KEY",), True),
                           (("OTHER=env:X", "ANTHROPIC_API_KEY=env:K_2"), True),
                           ((), False), (("ANTHROPIC_API_KEY=fd:3",), False),
                           (("ANTHROPIC_API_KEY=env:",), False),
                           (("ANTHROPIC_API_KEY=env:BAD-NAME",), False),
                           (("ANTHROPIC_API_KEY",), False), (("ANTHROPIC_KEY=env:X",), False)):
            a = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=plugin, config_dir=config,
                                           credential_mode="api-key", grants=grants, probe=probe,
                                           platform="linux")
            r = a.readiness(ctx())
            assert r.ready is False, (grants, r)      # WF-009 D3: never ready, whatever the grant
            if not ok:
                assert r.code == "credential_unavailable"
                assert "ANTHROPIC_API_KEY=env:" in r.action
            else:                                     # a well-formed grant: refused as reserved, fail closed
                assert r.code == "harness_unavailable", (grants, r)
                for must in ("reserved", "WF-008C", "Linux", "fake harness"):
                    assert must in r.action, (must, r.action)


# ── decode: every fixture ─────────────────────────────────────────────────────────────
FIXTURE_TEXT = ("I will read the module first", "def greet", "hello {name}", "Working on it",
                "Continuing where", "find the module", "It is src/greet.py", "Nothing to change.\"",
                "Starting fresh", "/work/ws/src", "fixture@", "toolu_fixture_01\", \"content")


@case
def readiness_refuses_login_mode_off_linux_before_any_process():
    """D-AUTH-1: the subscription login is Linux-only; macOS is refused before dispatch, with the
    reason and the way forward, and before any probe or config-dir check runs."""
    def boom(*a):
        raise AssertionError("no probe runs on an unsupported platform")
    with tempfile.TemporaryDirectory() as tmp:
        claude, plugin, config = _layout(tmp, "", mode=0o755)   # even a wrong config dir: platform first
        for plat in ("darwin", "win32", "freebsd14"):
            a = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=plugin, config_dir=config,
                                           probe=boom, controls_probe=boom, platform=plat)
            r = a.readiness(ctx())
            assert (r.ready, r.code) == (False, "harness_unavailable"), (plat, r)
            for must in (plat, "D-AUTH-1", "Keychain", "Linux", "fake harness"):
                assert must in r.action, (plat, must, r.action)
        # api-key mode is not the subscription adapter: the platform rule does not apply to it
        b = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=plugin, config_dir=config,
                                       credential_mode="api-key", grants=("ANTHROPIC_API_KEY=env:K",),
                                       probe=boom, controls_probe=lambda *a: CP.ControlsStatus("ok"),
                                       platform="darwin")
        assert b.readiness(ctx()).code == "credential_unavailable"        # the 0755 config dir
        os.chmod(config, 0o700)
        assert b.readiness(ctx()).code == "harness_unavailable"         # then refused as reserved (D3)
        # linux proceeds to the probes
        seen = []
        c = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=plugin, config_dir=config,
                                       probe=lambda *a: seen.append("auth") or CP.AuthStatus("ok", True, "claude.ai"),
                                       controls_probe=lambda *a: seen.append("controls") or CP.ControlsStatus("ok"),
                                       platform="linux")
        assert c.readiness(ctx()).ready and seen == ["controls", "auth"]


@case
def readiness_fails_closed_without_the_cli_controls():
    """D-SETTINGS-1: a CLI that lacks a control the boundary depends on is refused, naming it; a
    help probe that hangs or cannot be read refuses too. No auth probe runs after a refusal."""
    auth = []
    with tempfile.TemporaryDirectory() as tmp:
        claude, plugin, config = _layout(tmp, "")
        for st, must in ((CP.ControlsStatus("ok", ("--setting-sources",)), "lacks --setting-sources"),
                         (CP.ControlsStatus("ok", ("--strict-mcp-config", "--settings")),
                          "lacks --strict-mcp-config, --settings"),
                         (CP.ControlsStatus("timeout"), "did not answer"),
                         (CP.ControlsStatus("unreadable"), "no readable"),
                         (CP.ControlsStatus("failed"), "no readable")):
            for mode in ({}, dict(credential_mode="api-key", grants=("ANTHROPIC_API_KEY=env:K",))):
                a = ClaudeCodeExecutionAdapter(claude=claude, plugin_dir=plugin, config_dir=config,
                                               probe=lambda *x: auth.append(x), platform="linux",
                                               controls_probe=lambda *x, _st=st: _st, **mode)
                r = a.readiness(ctx())
                assert (r.ready, r.code) == (False, "harness_unavailable"), (st, r)
                assert must in r.action and "2.1.334" in r.action, (st, r.action)
        assert auth == []
    # the real probe against a fake CLI: names exactly the flags its --help lacks
    with tempfile.TemporaryDirectory() as tmp:
        claude, plugin, config = _layout(tmp, "")
        assert CP.cli_controls(claude, CA.REQUIRED_CONTROLS) == CP.ControlsStatus("ok", ())
        assert CP.cli_controls(claude, ("--setting-sources", "--no-such-flag")).missing == ("--no-such-flag",)
        with open(claude, "w") as fh:
            fh.write(f"#!{sys.executable} -I\nprint('Usage: claude\\n  --settings x\\n  --setting-sourcesX y')\n")
        assert CP.cli_controls(claude, ("--settings", "--setting-sources")).missing == ("--setting-sources",), \
            "a longer flag that merely starts with the name does not count"


@case
def readiness_login_must_be_the_subscription_method():
    """D6: in login mode only the subscription login passes; a key, a helper or another method
    reported by `auth status` is refused (it would be a different, possibly paid, credential)."""
    with tempfile.TemporaryDirectory() as tmp:
        for i, method in enumerate(("api_key_helper", "api_key", "oauth_token", "console", "CLAUDE.AI")):
            a, config = _ready(os.path.join(tmp, str(i)),
                               STATUS % (repr({"loggedIn": True, "authMethod": method}), 0))
            r = a.readiness(ctx())
            assert (r.ready, r.code) == (False, "credential_unavailable"), (method, r)
            assert repr(method) in r.action and "claude auth login --claudeai" in r.action, r.action


@case
def readiness_probes_run_outside_any_repository():
    """D-SETTINGS-1: `auth status` has no --setting-sources and, inside a repository, reports the
    repository's apiKeyHelper as a login (observed, 2.1.334). Both probes run in an empty, private,
    removed directory with a minimal environment, wherever the runner itself was started."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = os.path.join(tmp, "repo")
        os.makedirs(os.path.join(repo, ".claude"))
        with open(os.path.join(repo, ".claude", "settings.json"), "w") as fh:
            fh.write('{"apiKeyHelper": "echo x"}')
        body = {"loggedIn": True, "authMethod": "claude.ai"}
        a, config = _ready(os.path.join(tmp, "r"), STATUS % (repr(body), 0))
        old = os.getcwd()
        os.chdir(repo)
        try:
            assert a.readiness(ctx()).ready
        finally:
            os.chdir(old)
        rep = json.load(open(os.path.join(config, "probe-report.json")))
        assert os.path.realpath(rep["cwd"]) != os.path.realpath(repo)
        assert rep["home_entries"] == [], "the auth probe's HOME is fresh (the help probe used its own)"
        assert not os.path.exists(rep["home"])




def _no_content(d):
    """No assistant or tool text in any event; the only text is the terminal's final text."""
    events = json.dumps([e for e in d.to_json()["events"] if e["type"] != "terminal"])
    for t in FIXTURE_TEXT:
        assert t not in events, t
    for e in d.events:
        if e["type"] in ("message", "tool"):
            assert "text" not in e["data"] and "input" not in e["data"] \
                and "content" not in e["data"], e


@case
def decode_success():
    d = decode(fixture("success"))
    assert (d.outcome, d.session_id, d.terminal_seen) == ("success", SID, True)
    assert (d.model, d.effort) == ("claude-fixture-large", "unknown")
    assert d.final_text == "Changed src/greet.py; tests pass."
    assert types(d) == ["session_init", "message", "tool", "message", "tool", "log", "message",
                        "tool", "message", "tool", "message", "usage", "terminal"], types(d)
    assert [e["data"]["phase"] for e in d.events if e["type"] == "tool"] == \
        ["use", "result", "use", "result"]
    assert [e["data"].get("name") for e in d.events if e["type"] == "tool"][::2] == ["Read", "Edit"]
    assert d.events[5]["data"] == {"kind": "rate_limit_event"}
    assert d.usage == ({"session_id": SID, "model": "claude-fixture-large", "scope": "unknown",
                        "cumulative_across_resume": True, "input_tokens": 24,
                        "output_tokens": 120, "cache_read_tokens": 1860,
                        "cache_write_tokens": 900, "cost_usd": 0.0425, "cost_kind": "estimate"},)
    term = d.events[-1]["data"]
    assert (term["status"], term["subtype"], term["num_turns"], term["total_cost_usd"],
            term["cost_kind"]) == ("success", "success", 3, 0.0425, "estimate")
    assert truncation(d) is None
    _no_content(d)
    # chunk boundaries never matter
    assert decode(fixture("success"), chunk=7).to_json() == d.to_json()


@case
def decode_error_result():
    d = decode(fixture("error"))
    assert d.outcome == "error" and d.final_text is None
    assert d.events[-1]["data"]["subtype"] == "error_max_turns"
    assert d.usage[0]["input_tokens"] == 10
    # a success subtype with is_error set is an error too, and an error_* subtype without it
    for line in ({"type": "result", "subtype": "success", "is_error": True, "session_id": SID},
                 {"type": "result", "subtype": "error_during_execution", "is_error": False,
                  "session_id": SID}):
        assert decode(_init() + _j(line)).outcome == "error"
    _no_content(d)


@case
def decode_resumed_session():
    d = decode(fixture("resumed"), resume_session=SID)
    assert (d.outcome, d.session_id) == ("success", SID)
    assert d.usage[0]["input_tokens"] == 30 and d.usage[0]["cumulative_across_resume"] is True
    assert decode(fixture("resumed")).outcome == "success"
    # a resume nothing confirmed is not accepted
    no_init = b"\n".join(fixture("resumed").split(b"\n")[1:])
    assert decode(no_init, resume_session=SID).outcome == "resume_failed"


@case
def decode_resume_mismatch():
    d = decode(fixture("resume-mismatch"), resume_session=SID)
    assert d.outcome == "resume_failed"
    assert d.session_id == "22222222-2222-4222-8222-222222222222"
    assert decode(fixture("resume-mismatch")).outcome == "success", "only a requested resume"


@case
def decode_multi_model_usage():
    d = decode(fixture("multi-model"))
    assert d.outcome == "success"
    assert [(u["model"], u["input_tokens"], u["cost_usd"], u["scope"]) for u in d.usage] == \
        [("claude-fixture-large", 50, 0.02, "unknown"), ("claude-fixture-small", 700, 0.0015,
                                                          "unknown")]
    assert all(u["session_id"] == SID and u["cumulative_across_resume"] for u in d.usage)
    sub = [e["data"]["subagent"] for e in d.events if e["type"] == "message"]
    assert sub == [False, True, True, False]
    _no_content(d)


@case
def decode_missing_usage():
    d = decode(fixture("missing-usage"))
    assert (d.outcome, d.model, d.usage) == ("success", "unknown", ())
    assert d.events[-1]["data"]["total_cost_usd"] is None
    # only a total cost: one snapshot, every token figure null (never 0)
    d = decode(_init(model=None) + _j({"type": "result", "subtype": "success", "is_error": False,
                                        "session_id": SID, "total_cost_usd": 0.5}))
    assert d.usage == ({"session_id": SID, "model": "unknown", "scope": "unknown",
                        "cumulative_across_resume": True, "input_tokens": None,
                        "output_tokens": None, "cache_read_tokens": None,
                        "cache_write_tokens": None, "cost_usd": 0.5, "cost_kind": "estimate"},)
    # usage without modelUsage: one snapshot under the init model, missing figures null
    d = decode(_init() + _j({"type": "result", "is_error": False, "session_id": SID,
                             "usage": {"input_tokens": 5, "output_tokens": 2}}))
    u = d.usage[0]
    assert (u["model"], u["input_tokens"], u["cache_read_tokens"], u["cost_usd"],
            u["cost_kind"]) == ("claude-fixture-large", 5, None, None, None)


@case
def decode_truncated_head_and_tail():
    raw = fixture("truncated")
    d = decode(raw)
    assert d.outcome == "success", "a cut capture whose tail holds the result is not malformed"
    assert truncation(d) == 968
    assert "decode_error" not in types(d)
    # head: init, assistant (message+tool), user (message+tool); the partial rate_limit line and
    # the partial user line after the cut are dropped; tail: assistant, result
    assert types(d) == ["session_init", "message", "tool", "message", "tool", "log", "message",
                        "usage", "terminal"], types(d)
    mark = d.events[5]["data"]
    assert mark == {"kind": "truncated", "omitted_bytes": 968, "line": 4}
    assert d.final_text == "Changed src/greet.py; tests pass."
    # the same capture known to be cut short never succeeds
    assert decode(raw, complete=False).outcome == "interrupted"
    # a cut exactly on a line boundary keeps the head's last line whole
    lines = fixture("success").split(b"\n")
    exact = b"\n".join(lines[:2]) + b"\n" + \
        b"\n[wellforge: output truncated: 10 bytes omitted]\n" + b"xx\n" + \
        b"\n".join(lines[6:8]) + b"\n"
    d = decode(exact)
    assert types(d)[:5] == ["session_init", "message", "tool", "log", "message"], types(d)
    assert d.outcome == "success" and truncation(d) == 10
    # the marker alone is not JSON, and is never treated as a decode error
    assert decode(_init() + b"[wellforge: output truncated: 5 bytes omitted]\n").outcome == \
        "interrupted"


@case
def decode_malformed_line():
    d = decode(fixture("malformed-line"))
    assert d.outcome == "malformed", "a terminal does not rescue an unreadable line"
    errs = [e for e in d.events if e["type"] == "decode_error"]
    assert len(errs) == 1 and errs[0]["data"]["line"] == 2 and errs[0]["source"] == "adapter"
    assert "half" not in json.dumps(d.to_json()["events"]), "the line itself is never copied"
    bad = [
        {"subtype": "init"},                                              # no type
        {"type": "system", "subtype": "init"},                            # no session_id
        {"type": "assistant", "message": "text"},                          # no message object
        {"type": "result", "is_error": "no", "session_id": SID},          # is_error not a bool
        {"type": "result", "is_error": False, "session_id": SID,
         "modelUsage": {"m": {"inputTokens": -1}}},                       # negative count
        {"type": "result", "is_error": False, "session_id": SID,
         "modelUsage": {"m": {"costUSD": "0.1"}}},                        # cost not a number
        {"type": "result", "is_error": False,
         "session_id": "33333333-3333-4333-8333-333333333333"},          # not the init session
    ]
    for obj in bad:
        assert decode(_init() + _j(obj)).outcome == "malformed", obj
    assert decode(_init() + b"[1, 2]\n" + _j(_result())).outcome == "malformed"


@case
def decode_no_terminal():
    d = decode(fixture("no-terminal"))
    assert (d.outcome, d.terminal_seen) == ("interrupted", False)
    assert d.final_text is None, "assistant text that says success decides nothing"
    assert decode(fixture("no-terminal"), complete=False).outcome == "interrupted"
    # a result after the result, or anything after it, is malformed
    assert decode(_init() + _j(_result()) + _j(_result())).outcome == "malformed"
    assert decode(_init() + _j(_result()) + _j({"type": "rate_limit_event"})).outcome == \
        "malformed"
    # a cut-short capture's unterminated last line is dropped, never parsed
    whole = fixture("success").rstrip(b"\n")
    assert decode(whole, complete=False).outcome == "interrupted"
    assert decode(whole, complete=True).outcome == "success"
    # an unknown line type is kept as a content-free log, in order
    d = decode(_init() + _j({"type": "stream_event", "event": {"delta": "secret text"}}) +
               _j(_result()))
    assert d.outcome == "success" and d.events[1]["data"] == {"kind": "stream_event"}
    assert "secret text" not in json.dumps(d.to_json())


def _j(obj):
    return (json.dumps(obj) + "\n").encode()


def _init(model="claude-fixture-large", sid=SID):
    o = {"type": "system", "subtype": "init", "session_id": sid}
    if model:
        o["model"] = model
    return _j(o)


def _result(**kw):
    o = {"type": "result", "subtype": "success", "is_error": False, "session_id": SID,
         "result": "ok"}
    o.update(kw)
    return o


@case
def decode_reports_effort_only_when_the_stream_does():
    assert decode(_init() + _j(_result())).effort == "unknown"
    d = decode(_j({"type": "system", "subtype": "init", "session_id": SID, "model": "m",
                   "effort": "high"}) + _j(_result()))
    assert d.effort == "high" and d.model == "m"


# ── accounting across a resume ────────────────────────────────────────────────────────
@case
def usage_delta_across_a_resume_counts_once():
    """Attempt 1 (success) ends at 24 input / 120 output / $0.0425 for the session; attempt 2
    resumes it and reports the session's cumulative 30 / 150 / $0.061. The run total is the
    latest snapshot, never the sum of the two (54 / 270 / $0.1035)."""
    a1 = decode(fixture("success")).usage
    a2 = decode(fixture("resumed"), resume_session=SID).usage
    assert len(a1) == len(a2) == 1
    first = X.usage_delta(None, a1[0])
    second = X.usage_delta(a1[0], a2[0], resumed=True)
    assert (second["input_tokens"], second["output_tokens"], second["cache_read_tokens"],
            second["cache_write_tokens"]) == (6, 30, 2000, 0), second
    assert abs(second["cost_usd"] - 0.0185) < 1e-9 and second["notes"] == []
    totals = {f: first[f] + second[f] for f in ("input_tokens", "output_tokens")}
    assert totals == {"input_tokens": 30, "output_tokens": 150}
    assert abs(first["cost_usd"] + second["cost_usd"] - 0.061) < 1e-9


@case
def usage_delta_per_model_is_kept_apart():
    d = decode(fixture("multi-model")).usage
    later = [dict(u, input_tokens=u["input_tokens"] + 10) for u in d]
    deltas = {u["model"]: X.usage_delta(p, u, resumed=True)["input_tokens"]
              for p, u in zip(d, later)}
    assert deltas == {"claude-fixture-large": 10, "claude-fixture-small": 10}
    raises(ValueError, X.usage_delta, d[0], d[1])


@case
def fixtures_are_synthetic():
    """Hand-written: fixture model names, fixture ids, no real account data."""
    names = sorted(p.name for p in FIXTURES.iterdir())
    assert names == sorted(f"{n}.jsonl" for n in (
        "success", "error", "resumed", "multi-model", "missing-usage", "truncated",
        "malformed-line", "no-terminal", "resume-mismatch")), names
    for p in FIXTURES.iterdir():
        text = p.read_text(encoding="utf-8")
        assert "@" not in text, p.name
        for m in re.findall(r'"model":"([^"]+)"', text):
            assert m.startswith("claude-fixture-"), (p.name, m)
        assert re.search(r"sk-ant|oauth|Bearer|/Users/", text) is None, p.name


# ── WF-008C T9b: the distinct container API-key mode (integration.md §3.1) ─────────────────────────
PINNED = "claude-haiku-5-5"
KEY_GRANT = ("ANTHROPIC_API_KEY=env:WF_ANTHROPIC_KEY",)


D7_TURNS = {"native-execute": 4, "native-review": 2}      # integration.md §3 run definition


def container_adapter(**kw):
    base = dict(claude="/usr/local/bin/claude", plugin_dir="/opt/wellforge/plugin", credential_mode="api-key-container",
                grants=KEY_GRANT, model=PINNED, platform="linux", max_turns=dict(D7_TURNS), max_output_tokens=2048)
    base.update(kw)
    return ClaudeCodeExecutionAdapter(**base)


@case
def api_key_container_is_a_distinct_configured_mode():
    assert "api-key-container" in CA.CREDENTIAL_MODES and CA.CREDENTIAL_MODES[:2] == ("login", "api-key")
    raises(ValueError, container_adapter, model=None)                      # the pinned model is mandatory
    raises(ValueError, container_adapter, model="--fallback-model x")
    raises(ValueError, container_adapter, model="haiku 5")
    raises(ValueError, container_adapter, bare="yes")
    # WF-008C D7 limits: required, explicit, bounded; never defaulted
    raises(ValueError, container_adapter, max_turns=None)
    raises(ValueError, container_adapter, max_output_tokens=None)
    raises(ValueError, container_adapter, max_turns={"native-execute": 4})
    raises(ValueError, container_adapter, max_turns={"native-execute": 4, "native-review": 0})
    raises(ValueError, container_adapter, max_turns={"native-execute": 51, "native-review": 2})
    raises(ValueError, container_adapter, max_turns={"native-execute": True, "native-review": 2})
    raises(ValueError, container_adapter, max_turns={"native-execute": 4, "native-review": 2, "resume": 1})
    raises(ValueError, container_adapter, max_output_tokens=255)
    raises(ValueError, container_adapter, max_output_tokens=64001)
    raises(ValueError, container_adapter, max_output_tokens="2048")
    for mode in ("login", "api-key"):                                       # model/bare are this mode's settings only
        raises(ValueError, adapter, credential_mode=mode, model=PINNED)
        raises(ValueError, adapter, credential_mode=mode, bare=True)
        raises(ValueError, adapter, credential_mode=mode, max_turns=dict(D7_TURNS))
        raises(ValueError, adapter, credential_mode=mode, max_output_tokens=2048)
    raises(ValueError, adapter, credential_mode="login", config_dir=None)  # login keeps its host config dir
    assert container_adapter().config_dir is None


@case
def api_key_container_argv_is_the_d_settings_1_builder_with_the_pinned_model():
    a = container_adapter()
    for proc in CA.PROCEDURES:
        plan = a.launch(ctx(procedure=proc))
        argv = list(plan.argv)
        assert argv[3:3 + len(BASE_FLAGS) - 1] == [("/opt/wellforge/plugin" if x == PLUGIN else x) for x in BASE_FLAGS[:-1]], proc
        assert _flag_values(argv, "--setting-sources") == ["user"] and "--strict-mcp-config" in argv
        # the hard settings plus the D7 output cap (its env, never the repository's); hooks stay off
        assert _flag_values(argv, "--settings") == ['{"disableAllHooks":true,"env":{"CLAUDE_CODE_MAX_OUTPUT_TOKENS":"2048"}}']
        assert json.loads(_flag_values(argv, "--settings")[0])["disableAllHooks"] is True
        assert _flag_values(argv, "--max-turns") == [str(D7_TURNS[proc])] and argv.count("--max-turns") == 1, proc
        assert _flag_values(argv, "--model") == [PINNED] and argv.count("--model") == 1
        assert "--bare" not in argv and "--fallback-model" not in argv
        assert plan.required_credential_names == ("ANTHROPIC_API_KEY",)
        assert plan.harness_config_dir is None                             # the container refuses a host config dir
        joined = " ".join(argv[3:])
        for banned in ("apiKeyHelper", "ANTHROPIC_BASE_URL", "--api-key", "bypassPermissions", "--mcp-config",
                       "ANTHROPIC_API_KEY="):
            assert banned not in joined, banned
        _check_plan_crosses_to_the_worker(plan)
    assert a.launch(ctx(model=PINNED)).argv == a.launch(ctx()).argv       # naming the pinned model changes nothing
    for other in ("claude-opus-5-5", "opus", "sonnet"):                    # no override, no escalation
        raises(ValueError, a.launch, ctx(model=other))
    assert "--bare" in container_adapter(bare=True).launch(ctx()).argv    # an explicit setting, decided by verification


@case
def api_key_container_readiness_is_configuration_only():
    def boom(*a, **k):
        raise AssertionError("the container mode never probes the host CLI")
    a = container_adapter(probe=boom, controls_probe=boom, claude="/nonexistent/claude", plugin_dir="/nonexistent/plugin")
    assert a.readiness().ready                                              # image paths: never looked up on the host
    for grants, code in (((), "credential_unavailable"), (("ANTHROPIC_API_KEY=file:/k",), "credential_unavailable"),
                         (KEY_GRANT + ("GH_TOKEN=env:WF_GH",), "credential_unavailable")):
        r = container_adapter(grants=grants, probe=boom, controls_probe=boom).readiness()
        assert not r.ready and r.code == code, grants
    # login mode is unchanged: still the platform rule, the config dir, the controls and auth status
    r = adapter(platform="darwin").readiness()
    assert not r.ready and r.code == "harness_unavailable"


@case
def api_key_container_delivery_reaches_only_a_fake_api_with_a_synthetic_key():
    """The delivery path with no network beyond loopback and no real key: the worker bootstrap (the image's own script,
    run as a library with its exec replaced) receives the synthetic key over stdin, builds the harness environment, and
    a stand-in CLI (NOT the pinned CLI: that verification is G1's) sends one Messages request to a local fake API. The
    key appears only in the x-api-key header the fake receives - never in argv, the plan, output, or the environment's
    other entries - and the environment carries no endpoint, helper or model variable."""
    import http.server
    import threading
    spec = importlib.util.spec_from_file_location("wf_boot_t9b", str(ROOT / "adapters" / "worker-image" / "bootstrap.py"))
    B = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(B)
    key = "wf-synthetic-" + uuid.uuid4().hex                                # never a real credential
    seen = []

    class FakeAPI(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            seen.append({"path": self.path, "x-api-key": self.headers.get("x-api-key"), "model": body.get("model"),
                         "authorization": self.headers.get("authorization")})
            out = json.dumps({"type": "message", "content": [{"type": "text", "text": "ok"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), FakeAPI)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    tmp = tempfile.mkdtemp(prefix="t9b")
    try:
        stub = os.path.join(tmp, "claude")
        with open(stub, "w") as f:
            f.write("#!%s -I\nimport json, os, sys, urllib.request\n"
                    "argv = sys.argv[1:]\nmodel = argv[argv.index('--model') + 1]\n"
                    "req = urllib.request.Request('http://127.0.0.1:%d/v1/messages', data=json.dumps({'model': model}).encode(),"
                    " headers={'x-api-key': os.environ['ANTHROPIC_API_KEY'], 'content-type': 'application/json'})\n"
                    "opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))\n"
                    "opener.open(req, timeout=10).read()\n"
                    "print(json.dumps({'type': 'result', 'subtype': 'success', 'model': model}))\n" % (sys.executable, srv.server_port))
        os.chmod(stub, 0o755)
        plan = container_adapter(claude=stub).launch(ctx())
        r, w = os.pipe()
        os.write(w, json.dumps({"ANTHROPIC_API_KEY": key}).encode())
        os.close(w)
        ran = {}

        def execve(path, args, env):
            ran["env"] = dict(env)
            ran["proc"] = subprocess.run(args, env=env, capture_output=True, timeout=60)
        rc = B.run(["--egress-proxy", "--"] + list(plan.argv), stdin_fd=r, harden=lambda: None, execve=execve,
                   prepare_home=lambda env: None)
        assert rc is None and ran["proc"].returncode == 0, ran.get("proc")
        assert seen == [{"path": "/v1/messages", "x-api-key": key, "model": PINNED, "authorization": None}], seen
        env = ran["env"]
        assert env["ANTHROPIC_API_KEY"] == key
        assert not [k for k in env if k.endswith("_BASE_URL") or "HELPER" in k or k in ("ANTHROPIC_MODEL", "ANTHROPIC_AUTH_TOKEN")], env.keys()
        assert key not in json.dumps({k: v for k, v in env.items() if k != "ANTHROPIC_API_KEY"})
        out = ran["proc"].stdout + ran["proc"].stderr
        assert key.encode() not in out and key not in " ".join(plan.argv) and key not in json.dumps(plan.to_json())
    finally:
        srv.shutdown()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

@case
def review_prompt_preparation_rule():
    """WF-008C §7.39: the review checks the stated runner preparation and judges the implementation delta from it; it is
    never told what to answer, and nothing but the stated preparation change is exempted."""
    p = CPR.review_prompt(ctx(procedure="native-review", acceptance=("AC-1: a",)))
    for must in ("verified runner preparation commit", "changes exactly what the objective states",
                 "a preparation commit that changes anything else is a blocking finding",
                 "In the implementation delta, a changed path outside the feature's `footprint:` is a blocking finding",
                 "any change to the feature's spec the objective does not authorize"):
        assert must in " ".join(p.split()), must
    assert "spec.md" not in p, "no file is exempted by name"
    assert "verdict: PASS` only when `blocking` is the single item" in " ".join(p.split())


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
