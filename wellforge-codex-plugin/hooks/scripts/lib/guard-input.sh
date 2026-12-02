# shellcheck shell=bash
# guard-input.sh — shared payload reader and degraded-mode exit for the WellForge guards.
#
# SOURCED, never executed. Bash 3.2 compatible (the hooks run as #!/bin/bash on macOS).
#
# Why it exists: a guard that reads its payload with `jq` and treats "nothing came out" as
# "nothing to check" fails OPEN when jq is missing or the payload cannot be parsed. This library
# makes that state explicit: a parser is chosen (jq, else python3), the payload's validity is
# known, and when the guard cannot do its job it calls `wf_degraded`, which asks (interactive),
# denies (unattended / Codex) or — only on the operator's explicit say-so — lets the call through
# loudly.
#
# Usage in a hook:
#   . "$(dirname "$0")/lib/guard-input.sh"
#   INPUT=$(cat)
#   wf_parse "$INPUT"
#   if [ "$WF_PARSER" = none ] || [ "$WF_PAYLOAD_OK" != 1 ]; then wf_degraded pre-bash-guard; fi
#   COMMAND=$(wf_get tool_input.command)
#
# Security rules (the reason for the shape of this file):
#   - Field paths are a FIXED allow-list, mapped by `case` to constant jq filters / python
#     arguments. A field name is never interpolated into a filter or into python source.
#   - The payload only ever travels as DATA on stdin. It is never an argument to jq or python,
#     never part of a filter, never evaluated by the shell.
#   - The environment (WELLFORGE_*, CI) is the operator's; nothing read from the payload can set
#     the override or the unattended signal.
#
# State set by wf_parse:
#   WF_PARSER      jq | python | none
#   WF_PAYLOAD_OK  1 when the payload is a valid JSON object, else 0
#   WF_PAYLOAD     the payload text

# Python reader: static source, payload on stdin, the allow-listed dotted path in argv[1].
# Mode "check" validates (a JSON object); mode "get" prints one string field.
_WF_PY='
import json, sys
mode, path = sys.argv[1], sys.argv[2]
try:
    doc = json.loads(sys.stdin.buffer.read().decode("utf-8"))
except Exception:
    sys.exit(1)
if not isinstance(doc, dict):
    sys.exit(1)
if mode == "get":
    cur = doc
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            sys.exit(0)
        cur = cur[part]
    if isinstance(cur, str):
        sys.stdout.buffer.write(cur.encode("utf-8", "replace") + b"\n")
'

wf_parse() {
  WF_PAYLOAD="${1-}"
  WF_PARSER=none
  WF_PAYLOAD_OK=0
  if command -v jq >/dev/null 2>&1 && jq -n 1 >/dev/null 2>&1; then
    WF_PARSER=jq
    printf '%s' "$WF_PAYLOAD" | jq -e 'type == "object"' >/dev/null 2>&1 && WF_PAYLOAD_OK=1
  elif command -v python3 >/dev/null 2>&1 && python3 -I -c 'import json' >/dev/null 2>&1; then
    WF_PARSER=python
    printf '%s' "$WF_PAYLOAD" | python3 -I -c "$_WF_PY" check "" >/dev/null 2>&1 && WF_PAYLOAD_OK=1
  fi
  return 0
}

# wf_get <field>: print one string field of the parsed payload; empty when absent, not a string,
# unreadable or no parser. Returns 2 (printing nothing) for a field outside the allow-list.
wf_get() {
  local field="${1-}" filter
  case "$field" in
    tool_name)               filter='try (.tool_name | strings) catch empty' ;;
    tool_input.command)      filter='try (.tool_input.command | strings) catch empty' ;;
    tool_input.file_path)    filter='try (.tool_input.file_path | strings) catch empty' ;;
    tool_input.notebook_path) filter='try (.tool_input.notebook_path | strings) catch empty' ;;
    tool_input.path)         filter='try (.tool_input.path | strings) catch empty' ;;
    cwd)                     filter='try (.cwd | strings) catch empty' ;;
    permission_mode)         filter='try (.permission_mode | strings) catch empty' ;;
    *) return 2 ;;
  esac
  [ "${WF_PAYLOAD_OK:-0}" = 1 ] || return 0
  case "${WF_PARSER:-none}" in
    jq)     printf '%s' "$WF_PAYLOAD" | jq -r "$filter" 2>/dev/null ;;
    python) printf '%s' "$WF_PAYLOAD" | python3 -I -c "$_WF_PY" get "$field" 2>/dev/null ;;
  esac
  return 0
}

# wf_unattended: true when no human can be asked. Signals: WELLFORGE_UNATTENDED=1, CI=true, or the
# payload's permission_mode is dontAsk / bypassPermissions. `auto`, `default`, `plan` and
# `acceptEdits` keep a person who can answer a prompt. Without a readable payload only the two
# environment signals count.
wf_unattended() {
  [ "${WELLFORGE_UNATTENDED:-}" = 1 ] && return 0
  [ "${CI:-}" = true ] && return 0
  if [ "${WF_PAYLOAD_OK:-0}" = 1 ]; then
    case "$(wf_get permission_mode)" in
      dontAsk | bypassPermissions) return 0 ;;
    esac
  fi
  return 1
}

# wf_json_escape <text>: JSON string body (no surrounding quotes), pure bash plus tr. Control
# characters other than \n \r \t are dropped. Needs no jq and no python.
wf_json_escape() {
  local s="${1-}"
  s=${s//\\/\\\\}
  s=${s//\"/\\\"}
  s=${s//$'\n'/\\n}
  s=${s//$'\r'/\\r}
  s=${s//$'\t'/\\t}
  s="$(printf '%s' "$s" | tr -d '\000-\010\013\014\016-\037')"
  printf '%s' "$s"
}

# wf_install_hint: the command that installs the preferred parser on this platform.
wf_install_hint() {
  case "${OSTYPE:-}" in
    darwin*) printf 'brew install jq' ;;
    *)       printf 'apt-get install jq (or your package manager)' ;;
  esac
}

# wf_degraded <hook> [<what is missing>] [<fix>]: the one degraded-mode exit. Never returns.
#   WELLFORGE_ALLOW_DEGRADED=1  -> one WARNING line on stderr, exit 0 (the call proceeds unchecked)
#   WELLFORGE_HOST=codex        -> exit 2 (no verified ask contract on Codex)
#   unattended                  -> exit 2 with the reason on stderr
#   interactive                 -> ask JSON on stdout, exit 0 (the user decides, with the reason)
# <what is missing> defaults from the state wf_parse left; <fix> defaults to the jq install
# command. Every message names the prerequisite, the install command and "restart".
wf_degraded() {
  local hook="${1:-guard}" what="${2-}" fix="${3-}"
  if [ -z "$what" ]; then
    if [ "${WF_PARSER:-none}" = none ]; then
      what='no JSON parser (jq or python3)'
    else
      what='the hook payload could not be read'
    fi
  fi
  [ -n "$fix" ] || fix="$(wf_install_hint)"

  if [ "${WELLFORGE_ALLOW_DEGRADED:-}" = 1 ]; then
    printf 'WARNING: WELLFORGE_ALLOW_DEGRADED=1 — %s did not check this call (%s). Fix: %s, then restart.\n' \
      "$hook" "$what" "$fix" >&2
    exit 0
  fi

  if [ "${WELLFORGE_HOST:-}" = codex ]; then
    printf 'BLOCKED (degraded, codex): WellForge %s cannot check this call: %s. This host cannot ask, so it refuses what it cannot check. Fix: %s, then restart. Override (unsafe): WELLFORGE_ALLOW_DEGRADED=1.\n' \
      "$hook" "$what" "$fix" >&2
    exit 2
  fi

  if wf_unattended; then
    printf 'BLOCKED (degraded, unattended): WellForge %s cannot check this call: %s. An unattended session refuses what it cannot check. Fix: %s, then restart. Override (unsafe): WELLFORGE_ALLOW_DEGRADED=1.\n' \
      "$hook" "$what" "$fix" >&2
    exit 2
  fi

  local reason
  reason="WellForge $hook cannot check this call: $what. Approve only if you know it is safe. Fix: $fix, then restart the session."
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"ask","permissionDecisionReason":"%s"}}\n' \
    "$(wf_json_escape "$reason")"
  exit 0
}
