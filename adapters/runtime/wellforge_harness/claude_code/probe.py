"""The readiness probes: `claude --help` (the controls) and `claude auth status --json`, each under a
hard timeout (WF-009 plan §10, R13; D-SETTINGS-1).

This is the ONLY module of the Claude Code adapter that starts a process, and it runs only from
`readiness`, before any attempt exists. It is not part of an attempt: launch and decode never
touch a process (WF-008A is the attempt's one supervisor).

What it guarantees:
* the environment is exactly PATH, HOME (a fresh, empty, owner-only temporary directory, removed
  afterwards) and CLAUDE_CONFIG_DIR: nothing of the operator's own environment or HOME is passed,
  so no API key, token or user configuration can leak in;
* stdin is /dev/null, so the CLI cannot prompt; the process runs in its own session and group,
  and on the deadline the whole group is killed;
* the working directory is that empty HOME, never a repository: `auth status` has no
  `--setting-sources` (2.1.334) and, run inside a repository, reports that repository's
  `apiKeyHelper` as a login (observed, D-SETTINGS-1);
* only `loggedIn` and `authMethod` are read from the JSON; stderr is discarded unread and no other
  field (email, organization, paths) is kept. Of `--help`, only which required flags it names.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Optional

PROBE_PATH = "/usr/local/bin:/usr/bin:/bin"   # the host backend's fixed worker PATH
STDOUT_MAX = 64 * 1024


@dataclass(frozen=True)
class AuthStatus:
    """What the probe observed. `state` is `ok` (the JSON parsed), `timeout` (the CLI hung and
    was killed), `unreadable` (no JSON object on stdout) or `failed` (it could not be started)."""

    state: str
    logged_in: Optional[bool] = None
    auth_method: Optional[str] = None


@dataclass(frozen=True)
class ControlsStatus:
    """`state` as AuthStatus; `missing` the required flags `--help` does not name."""

    state: str
    missing: tuple = ()


def cli_controls(claude: str, required, *, timeout_s: float = 20.0) -> ControlsStatus:
    """Which of `required` the CLI's `--help` lacks. Runs with a throwaway HOME and config dir."""
    st, out = _run(claude, ["--help"], None, timeout_s)
    if st != "ok":
        return ControlsStatus(st)
    text = out.decode("utf-8", "replace")
    if "--help" not in text and "Usage" not in text:
        return ControlsStatus("unreadable")
    names = set(re.findall(r"(?<![\w-])(--[a-z][a-z0-9-]*)(?![\w-])", text))
    return ControlsStatus("ok", tuple(f for f in required if f not in names))


def auth_status(claude: str, config_dir: str, *, timeout_s: float = 20.0) -> AuthStatus:
    st, out = _run(claude, ["auth", "status", "--json"], config_dir, timeout_s)
    if st != "ok":
        return AuthStatus(st)
    return parse_status(out)


def _run(claude, args, config_dir, timeout_s):
    home = tempfile.mkdtemp(prefix="wf-cc-probe-")
    try:
        os.chmod(home, 0o700)
        if config_dir is None:              # --help: a throwaway config dir inside the empty HOME
            config_dir = os.path.join(home, ".cfg")
            os.mkdir(config_dir, 0o700)
        env = {"PATH": PROBE_PATH, "HOME": home, "CLAUDE_CONFIG_DIR": config_dir}
        try:
            proc = subprocess.Popen([claude, *args], cwd=home, env=env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, start_new_session=True,
                                    close_fds=True)
        except OSError:
            return "failed", b""
        try:
            out, _ = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            return "timeout", b""
        finally:
            _kill_group(proc)  # a child the CLI left behind in its group does not outlive us
        return "ok", out[:STDOUT_MAX]
    finally:
        shutil.rmtree(home, ignore_errors=True)


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.communicate(timeout=5)
    except (subprocess.TimeoutExpired, ValueError, OSError):
        pass


def parse_status(raw: bytes) -> AuthStatus:
    """Read `loggedIn` and `authMethod` only. Anything else is unreadable."""
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return AuthStatus("unreadable")
    if not isinstance(obj, dict) or not isinstance(obj.get("loggedIn"), bool):
        return AuthStatus("unreadable")
    method = obj.get("authMethod")
    return AuthStatus("ok", obj["loggedIn"], method if isinstance(method, str) else None)
