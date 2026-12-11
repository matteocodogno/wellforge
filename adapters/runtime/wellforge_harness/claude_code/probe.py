"""The readiness probe: `claude auth status --json`, under a hard timeout (WF-009 plan §10, R13).

This is the ONLY module of the Claude Code adapter that starts a process, and it runs only from
`readiness`, before any attempt exists. It is not part of an attempt: launch and decode never
touch a process (WF-008A is the attempt's one supervisor).

What it guarantees:
* the environment is exactly PATH, HOME (a fresh, empty, owner-only temporary directory, removed
  afterwards) and CLAUDE_CONFIG_DIR: nothing of the operator's own environment or HOME is passed,
  so no API key, token or user configuration can leak in;
* stdin is /dev/null, so the CLI cannot prompt; the process runs in its own session and group,
  and on the deadline the whole group is killed;
* only `loggedIn` and `authMethod` are read from the JSON; stderr is discarded unread and no other
  field (email, organization, paths) is kept.
"""
from __future__ import annotations

import json
import os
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


def auth_status(claude: str, config_dir: str, *, timeout_s: float = 20.0) -> AuthStatus:
    home = tempfile.mkdtemp(prefix="wf-cc-probe-")
    try:
        os.chmod(home, 0o700)
        env = {"PATH": PROBE_PATH, "HOME": home, "CLAUDE_CONFIG_DIR": config_dir}
        try:
            proc = subprocess.Popen([claude, "auth", "status", "--json"], cwd=home, env=env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, start_new_session=True,
                                    close_fds=True)
        except OSError:
            return AuthStatus("failed")
        try:
            out, _ = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            return AuthStatus("timeout")
        finally:
            _kill_group(proc)  # a child the CLI left behind in its group does not outlive us
        return parse_status(out[:STDOUT_MAX])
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
