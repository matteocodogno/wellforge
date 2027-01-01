---
normative: false
---

# Evidence — agent identity in Claude Code hook payloads (probe, 2027-01-01)

Bounded, sanitized probe that answers the draft's open question "do PreToolUse payloads carry
the calling agent's identity?". Evidence of one run on one CLI version; not a qualification
(the live smoke test, AC-9.x, is).

## Envelope

- CLI: Claude Code 2.1.347 (`claude --version`), model `haiku`, one `claude -p` run,
  `--max-turns 8`, `--max-budget-usd 0.30`, `--no-session-persistence`.
- Isolation of configuration: `--setting-sources ""` (no user, project or local settings, so
  no installed plugin), `--strict-mcp-config` (no MCP server), `--permission-mode dontAsk`,
  `--allowed-tools "Read Agent Task"`; hooks and one custom agent (`probe-reader`, tools
  `[Read]`) supplied only through `--settings` / `--agents` files outside the work directory.
- Work directory: an empty throwaway git repository holding one inert text file.
- Sanitization: the hook recorded only key NAMES, `tool_name`, `hook_event_name`,
  `permission_mode`, the value of `agent_type` / `tool_input.subagent_type`, and whether
  `agent_id` was present. No ids, paths, prompts or file content were kept.
- Result: `success`, 1 turn, reported cost USD 0.0033.

## Records (verbatim, sanitized)

```jsonl
{"event": "PreToolUse", "tool": "Agent", "keys": ["context_window", "cwd", "effort", "hook_event_name", "model", "permission_mode", "prompt_id", "session_id", "tool_input", "tool_input.description", "tool_input.prompt", "tool_input.subagent_type", "tool_name", "tool_use_id", "transcript_path"], "agent_type": null, "has_agent_id": false, "permission_mode": "dontAsk", "subagent_type_in_input": "probe-reader"}
{"event": "SubagentStart", "tool": null, "keys": ["agent_id", "agent_type", "cwd", "hook_event_name", "prompt_id", "session_id", "transcript_path"], "agent_type": "probe-reader", "has_agent_id": true, "permission_mode": null, "subagent_type_in_input": null}
{"event": "PreToolUse", "tool": "Read", "keys": ["context_window", "cwd", "effort", "hook_event_name", "model", "permission_mode", "prompt_id", "session_id", "tool_input", "tool_input.file_path", "tool_name", "tool_use_id", "transcript_path"], "agent_type": null, "has_agent_id": false, "permission_mode": "dontAsk", "subagent_type_in_input": null}
{"event": "PreToolUse", "tool": "Read", "keys": ["agent_id", "agent_type", "context_window", "cwd", "effort", "hook_event_name", "model", "permission_mode", "prompt_id", "session_id", "tool_input", "tool_input.file_path", "tool_name", "tool_use_id", "transcript_path"], "agent_type": "probe-reader", "has_agent_id": true, "permission_mode": "dontAsk", "subagent_type_in_input": null}
{"event": "SubagentStop", "tool": null, "keys": ["agent_id", "agent_transcript_path", "agent_type", "background_tasks", "context_window", "cwd", "effort", "hook_event_name", "last_assistant_message", "model", "permission_mode", "prompt_id", "session_crons", "session_id", "stop_hook_active", "transcript_path"], "agent_type": "probe-reader", "has_agent_id": true, "permission_mode": "dontAsk", "subagent_type_in_input": null}
```

## What it shows, and what it does not

- Observed: a PreToolUse payload from inside a subagent carries `agent_id` and `agent_type`;
  one from the main thread carries neither. The delegation call itself (`tool_name: Agent`)
  carries the requested `tool_input.subagent_type` before the child exists.
- Not shown: that absence of `agent_type` means "main thread" on another CLI version (an older
  CLI that never sends it looks the same); plugin-namespaced agent types
  (`wellforge:<name>`); nested delegation; anything about Codex payloads (no Codex probe ran).
- Consequence for the spec: identity is usable only on a CLI version verified to send it
  (AC-4.4); absence alone is never read as "main thread" without that version check.
