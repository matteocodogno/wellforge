"""The Claude Code execution adapter (contract 0.2, WF-009 plan §10, D4).

It plans the argv of one `claude -p` attempt, which the WF-008A worker runs, and decodes the
attempt's captured stream-json output with the shared rules of `execution.build_decoded`. Like
every execution adapter, `launch` and `decode` never spawn, signal or wait on a process: WF-008A
is the attempt's one supervisor. Only `readiness` starts a process, the bounded, prompt-free
`claude auth status` probe in `probe.py`, before any attempt exists.

Configuration boundary (D-SETTINGS-1, verified against the pinned CLI 2.1.334, decisions.md):
* every attempt passes `--setting-sources user`: the CLI loads the runner's own dedicated config dir
  (`CLAUDE_CONFIG_DIR/settings.json`, operator-provisioned, owner-only) and NEVER the repository's
  `.claude/settings.json` or `.claude/settings.local.json`. Observed with a hostile fixture: with
  `project` loaded, the repository could run an `apiKeyHelper`, redirect `ANTHROPIC_BASE_URL` (the
  credential and the prompt go to its endpoint), override the model, inject `env`, and (in a trusted
  workspace) widen the reviewer to Bash. With `user` only, none of that happens;
* `--strict-mcp-config` (no `.mcp.json` server) and `--settings {"disableAllHooks":true}` stay;
* repository INSTRUCTIONS are not configuration: the prompts tell the agent to read AGENTS.md and
  CLAUDE.md as text with its Read tool. They grant nothing; settings files are never loaded;
* readiness refuses (fail closed) a CLI whose `--help` lacks one of these controls, and its
  `auth status` probe runs in an empty private directory: the subcommand has no
  `--setting-sources`, and in a repository it reports that repository's `apiKeyHelper` as a login.
None of this is OS isolation: Claude Code's flags are not a sandbox (the host backend's limit).

Platforms (D-AUTH-1): the subscription login (`login` mode) is supported on Linux. On macOS the CLI
keeps the login in the user's Keychain, which the isolated HOME cannot reach without importing the
operator's HOME (D4/D6), so readiness refuses it there before any dispatch, with the reason.

Credential modes:
* `login`: the operator signed in once, through the official flow, into the runner's own config
  dir (`CLAUDE_CONFIG_DIR=<dir> claude auth login --claudeai`). WellForge never reads, copies or
  stores that credential; the launch only names the dir (`harness_config_dir`).
* `api-key`: **reserved, not supported in this release** (WF-009 D3). Its intended shape: an
  explicitly authorized `ANTHROPIC_API_KEY`, delivered by a WF-008A `env:` grant; the launch would
  name the variable (`required_credential_names`), never its value, and add `--bare` so the CLI
  reads no OAuth login and no keychain. The scheduler does not pass credential grants to attempts,
  so readiness checks the grant's shape and then refuses `harness_unavailable` (fail closed, before
  any row or dispatch). End-to-end API-key execution is assigned to WF-008C.
* `api-key-container` (WF-008C, integration.md §3.1): a DISTINCT mode, never reached by fallback from
  `login` or `api-key`. The attempt runs only in the WF-008A container worker under controlled egress
  with a one-shot A1 record (the scheduler enforces all three); `ANTHROPIC_API_KEY` reaches the CLI
  only as the A1-authorized `env:` grant over the bootstrap's stdin, whose fixed environment names no
  endpoint, helper or model. The argv is the same single builder (D-SETTINGS-1: `--setting-sources
  user` reads the bootstrap's fresh, empty run-owned `CLAUDE_CONFIG_DIR`, `--strict-mcp-config`,
  `disableAllHooks`, the tool boundary), plus `--model <the pinned model>`: a request naming another
  model is refused, and no fallback model is ever passed. No host config dir is named (the container
  refuses one). `--bare` is an explicit setting (default off) until the pinned CLI's verification
  decides it. Readiness checks the configuration only (the CLI and the key exist only inside the
  worker image); the CLI's own API-key readiness is part of the pre-G2 verification.
"""
from __future__ import annotations

import math
import os
import re
import stat
import sys
import uuid
from typing import Any, Callable, Iterable, Mapping, Optional

from .. import contract as _contract
from ..errors import Unsupported
from ..execution import (LaunchContext, LaunchPlan, Readiness, Decoded, build_decoded,
                         decode_error, event, json_line, split_lines)
from . import prompts as _prompts

NAME = "claude-code"
DECLARATION_PATH = f"{_contract.DECLARATIONS_DIR}/claude-code.execution.json"

CREDENTIAL_MODES = ("login", "api-key", "api-key-container")
API_KEY_CONTAINER = "api-key-container"
API_KEY_NAME = "ANTHROPIC_API_KEY"
# WF-009 D3: api-key is a reserved extension point, not a supported mode. The scheduler does not deliver credential
# grants to attempts in this release, so readiness refuses it after its own checks, before any row or dispatch.
API_KEY_RESERVED = ("api-key mode is reserved and not supported in this release: end-to-end API-key execution "
                    "(credential delivery to attempts) is assigned to WF-008C. Use the subscription login on a "
                    "Linux node, or the fake harness")
CONFIG_DIR_NAME = "CLAUDE_CONFIG_DIR"
# The two native harness procedures, emulated by WellForge's prompts on top of `claude -p`. No
# other procedure is executable here, so the full profile is plan_not_executable (D5).
PROCEDURES = ("native-execute", "native-review")
# `claude --help` 2.1.334: --effort <level> (low, medium, high, xhigh, max).
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# When the request names no tools (a LaunchContext with `tools=()`; the runner itself never passes
# none: `harness.tools: []` is refused at submit). The reviewer's default is the read-only set.
READ_ONLY_REVIEW = ("Read", "Glob", "Grep", "Bash(git rev-parse:*)", "Bash(git log:*)",
                    "Bash(git diff:*)", "Bash(git show:*)", "Bash(git status:*)")
DEFAULT_TOOLS = {
    "native-execute": ("Read", "Edit", "Write", "Glob", "Grep", "Bash"),
    "native-review": READ_ONLY_REVIEW,
}
# What each procedure's argv DENIES, always, whatever the request allows (`--disallowed-tools`; a
# deny rule wins over an allow rule, wherever the allow came from, project settings included).
# * native-review: Edit, Write and NotebookEdit. With `dontAsk` and an allowlist cut down to
#   READ_ONLY_REVIEW these file-editing tools are neither requested nor reachable.
# * native-execute: the same tools on `.claude/**`, so the agent's file tools cannot write the
#   project settings that the next attempt would load. Bash is not constrained by these rules: the
#   runner's own backstop is the delivery step, which refuses any change under top-level `.claude/`.
DENIED_TOOLS = {
    "native-execute": ("Edit(.claude/**)", "Write(.claude/**)", "NotebookEdit(.claude/**)"),
    "native-review": ("Edit", "Write", "NotebookEdit"),
}
# Passed as `--settings <json>`: `disableAllHooks` switches off every hook a settings source could
# configure (the dedicated config dir's included). With `--setting-sources user` no repository
# hook is loaded at all; this stays as the second layer (observed, 2.1.334: no hook ran either way).
HARD_SETTINGS = '{"disableAllHooks":true}'
# api-key-container (WF-008C D7 limits, integration.md §3): per-procedure `--max-turns` and the per-request output cap,
# both REQUIRED settings of the mode. The cap travels as the hard settings' `env` (CLAUDE_CODE_MAX_OUTPUT_TOKENS), never
# from the repository, the request or the bootstrap; whether the pinned CLI honours each is measured (§3.1,
# scripts/tests/claude-code-apikey-limits.test.py), never assumed.
MAX_TURNS_RANGE = (1, 50)
MAX_OUTPUT_TOKENS_RANGE = (256, 64000)
OUTPUT_CAP_ENV = "CLAUDE_CODE_MAX_OUTPUT_TOKENS"


def container_settings(max_output_tokens):
    """The api-key-container mode's `--settings` JSON: the hard settings plus the output cap."""
    return '{"disableAllHooks":true,"env":{"%s":"%d"}}' % (OUTPUT_CAP_ENV, max_output_tokens)
# `--setting-sources`: the dedicated config dir only (D-SETTINGS-1). Never `project` or `local`.
SETTING_SOURCES = "user"
# The CLI controls this adapter's boundary depends on; readiness refuses a CLI that lacks one.
REQUIRED_CONTROLS = ("--setting-sources", "--settings", "--strict-mcp-config", "--plugin-dir",
                     "--permission-mode", "--permission-prompts", "--allowed-tools",
                     "--disallowed-tools", "--session-id", "--resume", "--output-format")
# What `auth status` must report in `login` mode: the subscription login. A helper, a key or any
# other method is a different (possibly paid) credential and is never accepted as the login (D6).
LOGIN_METHODS = ("claude.ai",)
SUPPORTED_LOGIN_PLATFORMS = ("linux",)
# `--permission-mode`: acceptEdits for the coding agent (plan §10). The reviewer runs dontAsk:
# anything not on its allowlist is denied. What actually keeps the reviewer from editing is the
# intersection of the request's tools with READ_ONLY_REVIEW (`_tools_for`) plus the explicit deny
# of Edit/Write/NotebookEdit above; the mode is the last layer, not the first. The git-read Bash
# patterns are not a sandbox (`git diff --output=<file>` writes a file); the reviewer's workspace
# is never delivered and its evidence is the final text only.
PERMISSION_MODES = {"native-execute": "acceptEdits", "native-review": "dontAsk"}
SESSION_NAMESPACE = uuid.UUID("6f1d3c52-5b0e-4c0e-9a57-77656c6c666f")
LOGIN_ACTION = "CLAUDE_CONFIG_DIR={dir} claude auth login --claudeai"

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_SAFE_ARG = re.compile(r"^[^\s\x00-\x1f-][^\x00-\x1f]*$")   # no leading dash, no control chars
_ENV_VAR = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# The WF-008A head+tail truncation marker (forgeworker/run.py `truncation_marker`, A4): one line,
# between the kept head and the kept tail.
TRUNCATION_MARKER = re.compile(rb"(?:\A|\n)\[wellforge: output truncated: ([0-9]+) bytes omitted\]\n")


def _abs(value, what):
    if not isinstance(value, str) or not os.path.isabs(value) or "\0" in value:
        raise ValueError(f"{what} must be an absolute path")
    return os.path.normpath(value)


class ClaudeCodeExecutionAdapter:
    """Plans and decodes `claude -p` attempts. `claude`, `plugin_dir` and `config_dir` are
    absolute paths; `config_dir` is the runner's `<state>/harness/claude-code`. `grants` are the
    runner's WF-008A grant specs (`NAME=env:VAR`); only names and sources are read, never a value.
    `probe` replaces the auth-status probe (a test seam); it gets (claude, config_dir, timeout_s).
    `controls_probe` replaces the `--help` controls probe (claude, timeout_s) -> ControlsStatus;
    `platform` replaces `sys.platform` (test seams)."""

    name = NAME

    def __init__(self, *, claude: str, plugin_dir: str, config_dir: Optional[str] = None,
                 credential_mode: str = "login", grants: Iterable[str] = (),
                 timeout_s: int = 3600, probe_timeout_s: float = 20.0,
                 probe: Optional[Callable[..., Any]] = None,
                 controls_probe: Optional[Callable[..., Any]] = None,
                 platform: Optional[str] = None, model: Optional[str] = None, bare: bool = False,
                 max_turns: Optional[dict] = None, max_output_tokens: Optional[int] = None):
        if credential_mode not in CREDENTIAL_MODES:
            raise ValueError(f"credential_mode must be one of {CREDENTIAL_MODES}")
        self.credential_mode = credential_mode
        self.claude = _abs(claude, "claude")
        self.plugin_dir = _abs(plugin_dir, "plugin_dir")
        # api-key-container: the paths are the worker image's; no host config dir exists or is named
        self.config_dir = None if credential_mode == API_KEY_CONTAINER and config_dir is None else _abs(config_dir, "config_dir")
        if credential_mode == API_KEY_CONTAINER:
            if not isinstance(model, str) or not _SAFE_ARG.match(model) or any(c.isspace() for c in model):
                raise ValueError("api-key-container needs the pinned model name (`model`)")
            lo, hi = MAX_TURNS_RANGE
            if not isinstance(max_turns, dict) or set(max_turns) != set(PROCEDURES) or not all(
                    isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi for v in max_turns.values()):
                raise ValueError(f"api-key-container needs max_turns for exactly {PROCEDURES}, each an integer in {lo}..{hi}")
            lo, hi = MAX_OUTPUT_TOKENS_RANGE
            if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int) or not lo <= max_output_tokens <= hi:
                raise ValueError(f"api-key-container needs max_output_tokens, an integer in {lo}..{hi}")
        elif model is not None or bare or max_turns is not None or max_output_tokens is not None:
            raise ValueError("model, bare, max_turns and max_output_tokens are settings of the api-key-container mode only")
        if not isinstance(bare, bool):
            raise ValueError("bare must be a boolean")
        self.model, self.bare = model, bare
        self.max_turns = dict(max_turns) if max_turns is not None else None
        self.max_output_tokens = max_output_tokens
        if isinstance(grants, (str, bytes)):
            raise TypeError("grants must be a sequence of grant specs, not one string")
        self.grants = tuple(grants)
        if not all(isinstance(g, str) for g in self.grants):
            raise TypeError("grants must hold only str")
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
            raise ValueError("timeout_s must be a positive int (WF-008A LaunchSpec)")
        self.timeout_s = timeout_s
        if isinstance(probe_timeout_s, bool) or not isinstance(probe_timeout_s, (int, float)) \
                or not math.isfinite(probe_timeout_s) or probe_timeout_s <= 0:
            raise ValueError("probe_timeout_s must be a finite number > 0")
        self.probe_timeout_s = probe_timeout_s
        self._probe = probe
        self._controls_probe = controls_probe
        self.platform = sys.platform if platform is None else platform

    # ── declaration and capabilities ─────────────────────────────────────────────────
    def declaration(self):
        return _contract.load_declaration(DECLARATION_PATH)

    def capabilities(self) -> dict:
        return {"procedures": {p: "emulated" for p in PROCEDURES}, "resume": "native",
                "usage": "native", "cap_kind": "soft"}

    # ── readiness: binary, never prompts ─────────────────────────────────────────────
    def readiness(self, ctx: Optional[LaunchContext] = None) -> Readiness:
        if self.credential_mode == API_KEY_CONTAINER:
            return self._container_readiness()
        if not (os.path.isfile(self.claude) and os.access(self.claude, os.X_OK)):
            return Readiness.fail("harness_unavailable",
                                  f"install Claude Code so that {self.claude} is an executable "
                                  "file, or configure the adapter's claude path")
        if not os.path.isdir(self.plugin_dir):
            return Readiness.fail("harness_unavailable",
                                  f"put the pinned wellforge-plugin at {self.plugin_dir}, or "
                                  "configure the adapter's plugin dir")
        if self.credential_mode == "login" and \
                not self.platform.startswith(SUPPORTED_LOGIN_PLATFORMS):
            return Readiness.fail("harness_unavailable", self._platform_action())
        problem = self._config_dir_problem()
        if problem:
            return Readiness.fail("credential_unavailable", problem)
        controls = self._controls_readiness()
        if controls is not None:
            return controls
        if self.credential_mode == "api-key":
            if not self._api_key_granted():
                return Readiness.fail("credential_unavailable",
                                      f"configure the runner with the grant "
                                      f"{API_KEY_NAME}=env:<VARIABLE> and set that variable in "
                                      "the runner's environment")
            return Readiness.fail("harness_unavailable", API_KEY_RESERVED)
        return self._login_readiness()

    def _container_readiness(self) -> Readiness:
        """api-key-container: configuration only, never a host probe (the CLI and the key live in the worker image and the
        node's vault). The grant must be exactly the API key from an `env:` slot; nothing else is granted."""
        if not self._api_key_granted():
            return Readiness.fail("credential_unavailable",
                                  f"configure the adapter with the grant {API_KEY_NAME}=env:<SLOT> and an A1 record "
                                  "naming that slot (forge-node authorize-attempt)")
        others = [g.partition("=")[0] for g in self.grants if g.partition("=")[0] != API_KEY_NAME]
        if others:
            return Readiness.fail("credential_unavailable",
                                  f"api-key-container grants only {API_KEY_NAME}; remove the other grant(s) "
                                  + ", ".join(sorted(set(others))))
        return Readiness.ok()

    def _config_dir_problem(self) -> Optional[str]:
        d = self.config_dir
        fix = f"mkdir -m 700 {d}, then run: {LOGIN_ACTION.format(dir=d)}" \
            if self.credential_mode == "login" else f"mkdir -m 700 {d}"
        try:
            st = os.lstat(d)
        except FileNotFoundError:
            return fix
        except OSError:
            return f"make {d} an owner-only directory of the runner's user ({fix})"
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return f"replace {d} with a real directory, not a symlink or a file ({fix})"
        if st.st_uid != os.geteuid():
            return f"{d} must be owned by the runner's user: chown it, or recreate it ({fix})"
        if stat.S_IMODE(st.st_mode) != 0o700:
            return f"chmod 700 {d}"
        return None

    def _platform_action(self) -> str:
        return (f"the Claude Code subscription login is not supported on {self.platform} in this "
                "release (D-AUTH-1): the CLI keeps the login in the user's Keychain, which the "
                "runner's isolated HOME cannot reach without importing the operator's HOME. Run "
                "the live adapter on a Linux node (provisioned with "
                f"{LOGIN_ACTION.format(dir='<config dir>')}), or use the fake harness for "
                "trusted development on this machine")

    def _controls_readiness(self) -> Optional[Readiness]:
        if self._controls_probe is not None:
            st = self._controls_probe(self.claude, self.probe_timeout_s)
        else:
            from . import probe as _probe_mod
            st = _probe_mod.cli_controls(self.claude, REQUIRED_CONTROLS,
                                         timeout_s=self.probe_timeout_s)
        state = getattr(st, "state", None)
        missing = tuple(getattr(st, "missing", ()) or ())
        if state == "ok" and not missing:
            return None
        if state == "ok":
            why = "lacks " + ", ".join(missing)
        elif state == "timeout":
            why = f"did not answer `claude --help` within {self.probe_timeout_s:g} s"
        else:
            why = "gave no readable `claude --help`"
        return Readiness.fail("harness_unavailable",
                              f"the Claude Code CLI at {self.claude} {why}: the adapter needs "
                              "these controls to keep repository settings out of an attempt "
                              "(D-SETTINGS-1). Install a Claude Code version that has them "
                              "(validated: 2.1.334)")

    def _api_key_granted(self) -> bool:
        for g in self.grants:
            name, sep, source = g.partition("=")
            if sep and name == API_KEY_NAME and source.startswith("env:") \
                    and _ENV_VAR.match(source[len("env:"):]):
                return True
        return False

    def _login_readiness(self) -> Readiness:
        if self._probe is not None:
            status = self._probe(self.claude, self.config_dir, self.probe_timeout_s)
        else:
            from . import probe as _probe_mod
            status = _probe_mod.auth_status(self.claude, self.config_dir,
                                            timeout_s=self.probe_timeout_s)
        state = getattr(status, "state", None)
        cmd = f"CLAUDE_CONFIG_DIR={self.config_dir} claude auth status"
        if state == "timeout":
            return Readiness.fail("harness_unavailable",
                                  f"`{cmd}` did not answer within {self.probe_timeout_s:g} s: "
                                  "run it by hand and fix what blocks it")
        if state != "ok":
            return Readiness.fail("harness_unavailable",
                                  f"`{cmd}` gave no readable status: run it by hand and fix what "
                                  "it reports")
        if status.logged_in is not True or status.auth_method in (None, "", "none"):
            return Readiness.fail("credential_unavailable",
                                  LOGIN_ACTION.format(dir=self.config_dir))
        if status.auth_method not in LOGIN_METHODS:
            return Readiness.fail("credential_unavailable",
                                  f"`{cmd}` reports the method {status.auth_method!r}, not the "
                                  "subscription login: remove the API key or key helper from "
                                  f"{self.config_dir}, then run: "
                                  f"{LOGIN_ACTION.format(dir=self.config_dir)}")
        return Readiness.ok()

    # ── launch ───────────────────────────────────────────────────────────────────────
    def session_for(self, ctx: LaunchContext) -> str:
        """The new session id an attempt asks for: stable for (run, task, attempt)."""
        return str(uuid.uuid5(SESSION_NAMESPACE, f"{ctx.run_id}\0{ctx.task_id}\0{ctx.attempt_seq}"))

    def launch(self, ctx: LaunchContext) -> LaunchPlan:
        if not isinstance(ctx, LaunchContext):
            raise TypeError("launch needs a LaunchContext")
        if ctx.procedure not in PROCEDURES:
            raise Unsupported(f"procedure {ctx.procedure}", adapter=NAME)
        prompt = _prompts.build(ctx)
        tools = _tools_for(ctx.procedure, ctx.tools)
        argv = [self.claude, "-p", prompt,
                "--output-format", "stream-json", "--verbose",
                "--setting-sources", SETTING_SOURCES, "--strict-mcp-config",
                "--plugin-dir", self.plugin_dir, "--settings",
                container_settings(self.max_output_tokens) if self.credential_mode == API_KEY_CONTAINER else HARD_SETTINGS,
                "--permission-mode", PERMISSION_MODES[ctx.procedure],
                "--permission-prompts", "none",
                "--disallowed-tools", *DENIED_TOOLS[ctx.procedure],
                "--allowed-tools", *tools]
        if ctx.resume_session is not None:
            if not _UUID.match(ctx.resume_session):
                raise ValueError("resume_session must be a session UUID (never a name or a "
                                 "search term)")
            session = ctx.resume_session
            argv += ["--resume", session]
        else:
            session = self.session_for(ctx)
            argv += ["--session-id", session]
        if self.credential_mode == API_KEY_CONTAINER:
            # the pinned model only: no override from the request, no escalation, no fallback model
            if ctx.model is not None and ctx.model != self.model:
                raise ValueError(f"api-key-container runs only the pinned model; {ctx.model!r} is refused")
            argv += ["--model", self.model, "--max-turns", str(self.max_turns[ctx.procedure])]
        elif ctx.model is not None:
            if not _SAFE_ARG.match(ctx.model) or any(c.isspace() for c in ctx.model):
                raise ValueError(f"model {ctx.model!r} is not a model name")
            argv += ["--model", ctx.model]
        if ctx.effort is not None:
            if ctx.effort not in EFFORTS:
                raise ValueError(f"effort must be one of {EFFORTS}")
            argv += ["--effort", ctx.effort]
        if ctx.budget_usd is not None:
            if ctx.budget_usd <= 0:
                raise ValueError("budget_usd must be > 0: a zero budget cannot run an attempt")
            argv += ["--max-budget-usd", _money(ctx.budget_usd)]
        if self.credential_mode == "api-key":
            argv.append("--bare")
            names = (API_KEY_NAME,)
        elif self.credential_mode == API_KEY_CONTAINER:
            if self.bare:
                argv.append("--bare")
            names = (API_KEY_NAME,)
        else:
            names = ()
        return LaunchPlan(argv=tuple(argv), timeout_s=self.timeout_s,
                          required_credential_names=names,
                          harness_config_dir=None if self.credential_mode == API_KEY_CONTAINER
                          else (CONFIG_DIR_NAME, self.config_dir),
                          session_id=session)

    # ── decode ───────────────────────────────────────────────────────────────────────
    def decode(self, chunks: Iterable[bytes], *, complete: bool,
               resume_session: Optional[str] = None) -> Decoded:
        events, state = [], {"session_id": None, "model": None}
        for item in _lines(chunks, complete=complete):
            if item[0] == "truncated":
                events.append(event("log", {"kind": "truncated", "omitted_bytes": item[2],
                                            "line": item[1]}))
                continue
            line_no, raw = item[1], item[2]
            try:
                events.extend(_typed(json_line(raw), state))
            except ValueError as exc:
                events.append(decode_error(line_no, str(exc)))
        return build_decoded(events, complete=complete, resume_session=resume_session)


def truncation(decoded: Decoded) -> Optional[int]:
    """The bytes the capture omitted (the WF-008A head+tail cut), or None when it is whole."""
    for e in decoded.events:
        if e["type"] == "log" and e["data"].get("kind") == "truncated":
            return e["data"]["omitted_bytes"]
    return None


def _tools_for(procedure: str, requested: Iterable[str]) -> tuple:
    """The tools of one attempt's `--allowed-tools`. Every name must be a plain argument. The
    reviewer's list is the request's tools INTERSECTED with READ_ONLY_REVIEW (a bare `Bash` is
    narrowed to the git-read patterns, never kept unrestricted); no read-only tool left is a
    refusal, not an empty or a default list. The executor gets what the request names, or its
    default when the request names none."""
    requested = tuple(requested)
    for t in requested:
        if not _SAFE_ARG.match(t):
            raise ValueError(f"tool {t!r} is not a tool name or permission rule")
    if not requested:
        return DEFAULT_TOOLS[procedure]
    if procedure != "native-review":
        return requested
    git_read = tuple(t for t in READ_ONLY_REVIEW if t.startswith("Bash("))
    granted = set()
    for t in requested:
        if t == "Bash":
            granted.update(git_read)
        elif t in READ_ONLY_REVIEW:
            granted.add(t)
    kept = [t for t in READ_ONLY_REVIEW if t in granted]      # the read-only set's order
    if not kept:
        raise ValueError("native-review is read-only: the requested tools leave none of "
                         f"{', '.join(READ_ONLY_REVIEW)}")
    return tuple(kept)


def _money(value: float) -> str:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    if text in ("", "0"):
        raise ValueError("budget_usd is below one millionth of a dollar")
    return text


# ── reading the capture ───────────────────────────────────────────────────────────────
def _lines(chunks, *, complete):
    """("line", line_no, bytes) for each whole line, and one ("truncated", line_no, omitted) at
    a head+tail cut. The partial line on each side of the cut is dropped: the head's fragment
    after its last newline, and the tail's fragment up to its first newline."""
    buf = b"".join(bytes(c) for c in chunks)
    m = TRUNCATION_MARKER.search(buf)
    if m is None:
        for n, raw in split_lines([buf], complete=complete):
            yield ("line", n, raw)
        return
    head, tail = buf[:m.start()], buf[m.end():]
    head = head[:head.rfind(b"\n") + 1]           # "" when the head holds no whole line
    nl = tail.find(b"\n")
    tail = tail[nl + 1:] if nl >= 0 else b""
    n = 0
    for _, raw in split_lines([head], complete=True):
        n += 1
        yield ("line", n, raw)
    n += 1
    yield ("truncated", n, int(m.group(1)))
    for _, raw in split_lines([tail], complete=complete):
        n += 1
        yield ("line", n, raw)


# ── stream-json → typed events ────────────────────────────────────────────────────────
def _str_or_none(obj, key, what):
    v = obj.get(key)
    if v is not None and not isinstance(v, str):
        raise ValueError(f"{what}.{key}: not a string")
    return v


def _count(v, what):
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise ValueError(f"{what}: not a non-negative integer")
    return v


def _cost(v, what):
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
        raise ValueError(f"{what}: not a finite non-negative number")
    return v


def _snapshot(session_id, model, figures, cost):
    return {"session_id": session_id, "model": model, "scope": "unknown",
            "cumulative_across_resume": True, **figures, "cost_usd": cost,
            "cost_kind": None if cost is None else "estimate"}


def _usage_events(obj, session_id, model) -> list:
    """Cumulative snapshots from a result line: one per model of `modelUsage` (scope unknown),
    else one from `usage`, else, with only `total_cost_usd`, one with null token figures."""
    total = _cost(obj.get("total_cost_usd"), "result.total_cost_usd")
    mu = obj.get("modelUsage")
    if mu is not None and not isinstance(mu, dict):
        raise ValueError("result.modelUsage: not an object")
    if mu:
        out = []
        for name in sorted(mu):
            u = mu[name]
            if not isinstance(name, str) or not name or not isinstance(u, dict):
                raise ValueError("result.modelUsage: not a {model: object} map")
            w = f"result.modelUsage[{name!r}]"
            out.append(event("usage", _snapshot(session_id, name, {
                "input_tokens": _count(u.get("inputTokens"), f"{w}.inputTokens"),
                "output_tokens": _count(u.get("outputTokens"), f"{w}.outputTokens"),
                "cache_read_tokens": _count(u.get("cacheReadInputTokens"),
                                            f"{w}.cacheReadInputTokens"),
                "cache_write_tokens": _count(u.get("cacheCreationInputTokens"),
                                             f"{w}.cacheCreationInputTokens"),
            }, _cost(u.get("costUSD"), f"{w}.costUSD"))))
        return out
    u = obj.get("usage")
    if u is not None and not isinstance(u, dict):
        raise ValueError("result.usage: not an object")
    if u:
        return [event("usage", _snapshot(session_id, model or "unknown", {
            "input_tokens": _count(u.get("input_tokens"), "result.usage.input_tokens"),
            "output_tokens": _count(u.get("output_tokens"), "result.usage.output_tokens"),
            "cache_read_tokens": _count(u.get("cache_read_input_tokens"),
                                        "result.usage.cache_read_input_tokens"),
            "cache_write_tokens": _count(u.get("cache_creation_input_tokens"),
                                         "result.usage.cache_creation_input_tokens"),
        }, total))]
    if total is not None:
        return [event("usage", _snapshot(session_id, model or "unknown", {
            "input_tokens": None, "output_tokens": None, "cache_read_tokens": None,
            "cache_write_tokens": None}, total))]
    return []


def _content(message, what):
    c = message.get("content")
    if c is None or isinstance(c, str):
        return []
    if not isinstance(c, list):
        raise ValueError(f"{what}.message.content: not a list")
    return [b for b in c if isinstance(b, dict)]


def _typed(obj: Mapping[str, Any], state: dict) -> list:
    """One stream-json line as typed events, carrying no text except the result's. Raises
    ValueError: the line is then a decode_error."""
    etype = obj.get("type")
    if not isinstance(etype, str) or not etype:
        raise ValueError("no event type")
    if etype == "system":
        subtype = _str_or_none(obj, "subtype", "system")
        if subtype != "init":
            return [event("log", {"kind": "system", "subtype": subtype})]
        sid = obj.get("session_id")
        if not isinstance(sid, str) or not sid:
            raise ValueError("system.init: no session_id")
        data = {"session_id": sid}
        model = _str_or_none(obj, "model", "system.init")
        if model:
            data["model"] = model
            state["model"] = model
        effort = _str_or_none(obj, "effort", "system.init")
        if effort:
            data["effort"] = effort
        if state["session_id"] is None:
            state["session_id"] = sid
        return [event("session_init", data)]
    if etype in ("assistant", "user"):
        message = obj.get("message")
        if not isinstance(message, dict):
            raise ValueError(f"{etype}: no message object")
        parent = obj.get("parent_tool_use_id")
        if parent is not None and not isinstance(parent, str):
            raise ValueError(f"{etype}.parent_tool_use_id: not a string")
        out = [event("message", {"role": etype, "subagent": parent is not None})]
        for block in _content(message, etype):
            if etype == "assistant" and block.get("type") == "tool_use":
                name = block.get("name")
                out.append(event("tool", {"phase": "use",
                                          "name": name if isinstance(name, str) else None,
                                          "tool_use_id": _str_or_none(block, "id", "tool_use"),
                                          "subagent": parent is not None}))
            elif etype == "user" and block.get("type") == "tool_result":
                out.append(event("tool", {"phase": "result",
                                          "tool_use_id": _str_or_none(block, "tool_use_id",
                                                                      "tool_result"),
                                          "is_error": block.get("is_error") is True,
                                          "subagent": parent is not None}))
        return out
    if etype == "result":
        is_error = obj.get("is_error")
        if not isinstance(is_error, bool):
            raise ValueError("result.is_error: not a boolean")
        subtype = _str_or_none(obj, "subtype", "result")
        sid = _str_or_none(obj, "session_id", "result")
        if sid is not None and state["session_id"] is not None and sid != state["session_id"]:
            raise ValueError("result.session_id is not the session the stream started")
        session_id = state["session_id"] or sid
        error = is_error or (subtype or "").startswith("error")
        text = obj.get("result")
        turns = obj.get("num_turns")
        data = {"status": "error" if error else "success", "subtype": subtype,
                "text": text if isinstance(text, str) else None,
                "session_id": session_id,
                "num_turns": turns if isinstance(turns, int) and not isinstance(turns, bool)
                and turns >= 0 else None,
                "total_cost_usd": _cost(obj.get("total_cost_usd"), "result.total_cost_usd"),
                "cost_kind": "estimate"}
        api_error = obj.get("api_error")
        if isinstance(api_error, str) and api_error:
            data["api_error"] = api_error[:128]
        return _usage_events(obj, session_id, state["model"]) + [event("terminal", data)]
    # Any other line type the CLI writes (rate_limit_event, stream_event, ...) is kept as a
    # content-free log event, in order: it is readable, and it decides nothing.
    return [event("log", {"kind": etype[:64]})]
