"""A stand-in for `codex app-server`, for tests that must not depend on the machine's Codex.

write(path) creates an executable that speaks just enough of the app-server JSON-RPC (stdio,
one JSON object per line) for adapters/codex/hooks/codex-hooks.py: `initialize`, the
`initialized` notification, and `hooks/list`, which answers with the hooks in the JSON file
named by $FAKE_CODEX_HOOKS for whatever cwd it is asked about. $FAKE_CODEX_FAIL=1 makes it
exit at once, which is how a test says "the runtime cannot be asked". $FAKE_CODEX_BURST=1
sends a notification in the same write as, and ahead of, the hooks/list answer; $FAKE_CODEX_CWD_LOG names a
file that records the directories hooks/list was asked about. It reads and writes no
configuration. The hook entries carry the fields the real runtime reports (codex-cli 0.180:
eventName, matcher, source, pluginId, enabled, trustStatus, command, sourcePath, ...); the
helpers below build them the way the runtime does for a plugin and for a project.
"""
import json
import os

SCRIPT = r'''#!/usr/bin/env python3
import json, os, sys
if os.environ.get("FAKE_CODEX_FAIL") == "1" or sys.argv[1:] != ["app-server"]:
    sys.exit(1)
hooks = json.load(open(os.environ["FAKE_CODEX_HOOKS"])) if os.environ.get("FAKE_CODEX_HOOKS") else []
burst = os.environ.get("FAKE_CODEX_BURST") == "1"
for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    lead = ""
    if msg.get("method") == "initialize":
        out = {"id": msg["id"], "result": {"userAgent": "fake-codex/0"}}
    elif msg.get("method") == "hooks/list":
        cwds = msg.get("params", {}).get("cwds", [])
        if os.environ.get("FAKE_CODEX_CWD_LOG"):
            with open(os.environ["FAKE_CODEX_CWD_LOG"], "a") as f:
                f.write("\n".join(cwds) + "\n")
        out = {"id": msg["id"], "result": {"data": [
            {"cwd": c, "errors": [], "warnings": [], "hooks": hooks} for c in cwds]}}
        if burst:   # a notification and the answer in ONE write: nothing follows to wake select()
            lead = json.dumps({"method": "configWarning", "params": {}}) + "\n"
    else:
        continue
    sys.stdout.write(lead + json.dumps(out) + "\n")
    sys.stdout.flush()
'''

TABLE = (  # (Codex hooks.json event, hooks/list eventName, matcher, hook) — generate.py wf_hooks
    ("SessionStart", "sessionStart", None, "session-start"),
    ("PreToolUse", "preToolUse", "^Bash$", "pre-bash-guard"),
    ("PreToolUse", "preToolUse", "^apply_patch$", "pre-file-guard"),
    ("PostToolUse", "postToolUse", "^apply_patch$", "post-lint"),
    ("PostToolUse", "postToolUse", "^apply_patch$", "post-spec-guard"),
    ("PostToolUse", "postToolUse", "^apply_patch$", "post-test-silencer-guard"),
    ("Stop", "stop", None, "stop-verify"),
    ("SubagentStop", "subagentStop", "^wf-", "trace-subagent"),
    ("SubagentStop", "subagentStop", "^wf-", "subagent-decisions-guard"),
)
PROJECT_CMD = 'bash "$(git rev-parse --show-toplevel 2>/dev/null || pwd)/.codex/wellforge/hooks/run-hook.sh" {}'


def write(path):
    with open(path, "w") as f:
        f.write(SCRIPT)
    os.chmod(path, 0o755)
    return path


def plugin_hooks(plugin_root, trust="trusted", enabled=True, only=None):
    """The entries the runtime lists for an installed WellForge plugin at plugin_root."""
    src = os.path.join(plugin_root, "hooks", "hooks.json")
    return [{"eventName": ev, "matcher": m, "source": "plugin", "pluginId": "wellforge@wellforge",
             "enabled": enabled, "trustStatus": trust, "isManaged": False, "handlerType": "command",
             "command": f'bash "{plugin_root}/hooks/run-hook.sh" {n}', "sourcePath": src,
             "key": f"wellforge@wellforge:hooks/hooks.json:{ev}:{n}", "currentHash": "sha256:0"}
            for _, ev, m, n in TABLE if only is None or n in only]


def project_hooks(root, trust="trusted", enabled=True, only=None):
    """The entries the runtime lists for a trusted project's .codex/hooks.json."""
    src = os.path.join(root, ".codex", "hooks.json")
    return [{"eventName": ev, "matcher": m, "source": "project", "enabled": enabled,
             "trustStatus": trust, "isManaged": False, "handlerType": "command",
             "command": PROJECT_CMD.format(n), "sourcePath": src, "key": f"{src}:{ev}:{n}",
             "currentHash": "sha256:0"}
            for _, ev, m, n in TABLE if only is None or n in only]


def set_hooks(path, hooks):
    with open(path, "w") as f:
        json.dump(hooks, f)
