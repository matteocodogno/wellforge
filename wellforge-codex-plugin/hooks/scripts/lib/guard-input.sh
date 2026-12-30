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
#   IFS= read -r -d '' INPUT || true   # fd 0, no /dev/stdin re-open (Linux sockets)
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

# Python reader: static source, payload on stdin, ONE call per payload. It prints a first line,
# OK (a JSON object) or BAD (anything else), and for OK one line per allow-listed field:
# `<field><TAB><value>`, the value escaped for bash `printf %b` (backslash, newline and every
# byte outside printable ASCII as \0NNN) so a value can never break the line framing and bash
# can decode it without a fork. A field that is absent or not a string is simply not listed.
# The first line doubles as the "python3 works" probe: a stub or broken python3 prints nothing.
_WF_PY='
import json, sys
FIELDS = (
    ("tool_name", ("tool_name",)),
    ("tool_input.command", ("tool_input", "command")),
    ("tool_input.file_path", ("tool_input", "file_path")),
    ("tool_input.notebook_path", ("tool_input", "notebook_path")),
    ("tool_input.path", ("tool_input", "path")),
    ("cwd", ("cwd",)),
    ("permission_mode", ("permission_mode",)),
)
try:
    doc = json.loads(sys.stdin.buffer.read().decode("utf-8"))
except Exception:
    doc = None
out = sys.stdout.buffer
if not isinstance(doc, dict):
    out.write(b"BAD\n")
    sys.exit(0)
out.write(b"OK\n")
for name, path in FIELDS:
    cur = doc
    for part in path:
        if not isinstance(cur, dict) or part not in cur:
            cur = None
            break
        cur = cur[part]
    if not isinstance(cur, str):
        continue
    esc = []
    for b in cur.encode("utf-8", "replace"):
        if b == 0:
            continue
        if b == 0x5C:
            esc.append("\\\\")
        elif b == 0x0A:
            esc.append("\\n")
        elif 0x20 <= b <= 0x7E and b != 0x09:
            esc.append(chr(b))
        else:
            esc.append("\\0%03o" % b)
    out.write(name.encode() + b"\t" + "".join(esc).encode() + b"\n")
'

# wf_parse <payload>: choose the parser and read the payload ONCE (python: every allow-listed
# field is cached here, so the guards pay for one interpreter start per call, not one per field).
wf_parse() {
  WF_PAYLOAD="${1-}"
  WF_PARSER=none
  WF_PAYLOAD_OK=0
  _WF_V_tool_name='' _WF_V_command='' _WF_V_file_path='' _WF_V_notebook_path=''
  _WF_V_path='' _WF_V_cwd='' _WF_V_permission_mode=''
  if command -v jq >/dev/null 2>&1 && jq -n 1 >/dev/null 2>&1; then
    WF_PARSER=jq
    printf '%s' "$WF_PAYLOAD" | jq -e 'type == "object"' >/dev/null 2>&1 && WF_PAYLOAD_OK=1
  elif command -v python3 >/dev/null 2>&1; then
    local out line name esc val var
    out="$(printf '%s' "$WF_PAYLOAD" | python3 -I -c "$_WF_PY" 2>/dev/null)"
    case "$out" in
      OK | OK$'\n'*) WF_PARSER=python; WF_PAYLOAD_OK=1 ;;
      BAD*)          WF_PARSER=python ;;
    esac
    if [ "$WF_PAYLOAD_OK" = 1 ]; then
      while IFS= read -r line; do
        case "$line" in
          *$'\t'*) name="${line%%$'\t'*}"; esc="${line#*$'\t'}" ;;
          *) continue ;;
        esac
        case "$name" in
          tool_name)                var=_WF_V_tool_name ;;
          tool_input.command)       var=_WF_V_command ;;
          tool_input.file_path)     var=_WF_V_file_path ;;
          tool_input.notebook_path) var=_WF_V_notebook_path ;;
          tool_input.path)          var=_WF_V_path ;;
          cwd)                      var=_WF_V_cwd ;;
          permission_mode)          var=_WF_V_permission_mode ;;
          *) continue ;;
        esac
        printf -v val '%b' "$esc"
        # same as $(...): trailing newlines are not part of the value
        while [ "${val%$'\n'}" != "$val" ]; do val="${val%$'\n'}"; done
        printf -v "$var" '%s' "$val"
      done <<EOF_WF_PARSE
$out
EOF_WF_PARSE
    fi
  fi
  return 0
}

# wf_get <field>: print one string field of the parsed payload; empty when absent, not a string,
# unreadable or no parser. Returns 2 (printing nothing) for a field outside the allow-list.
wf_get() {
  local field="${1-}" filter var
  case "$field" in
    tool_name)               filter='try (.tool_name | strings) catch empty'; var=_WF_V_tool_name ;;
    tool_input.command)      filter='try (.tool_input.command | strings) catch empty'; var=_WF_V_command ;;
    tool_input.file_path)    filter='try (.tool_input.file_path | strings) catch empty'; var=_WF_V_file_path ;;
    tool_input.notebook_path) filter='try (.tool_input.notebook_path | strings) catch empty'; var=_WF_V_notebook_path ;;
    tool_input.path)         filter='try (.tool_input.path | strings) catch empty'; var=_WF_V_path ;;
    cwd)                     filter='try (.cwd | strings) catch empty'; var=_WF_V_cwd ;;
    permission_mode)         filter='try (.permission_mode | strings) catch empty'; var=_WF_V_permission_mode ;;
    *) return 2 ;;
  esac
  [ "${WF_PAYLOAD_OK:-0}" = 1 ] || return 0
  case "${WF_PARSER:-none}" in
    jq)     printf '%s' "$WF_PAYLOAD" | jq -r "$filter" 2>/dev/null ;;
    python) [ -n "${!var-}" ] && printf '%s\n' "${!var}" ;;
  esac
  return 0
}

# wf_unattended: true when no human can be asked. Signals: WELLFORGE_UNATTENDED=1, CI=true or CI=1
# (a stricter reading only: more sessions are treated as unattended, never fewer), or the
# payload's permission_mode is dontAsk / bypassPermissions. `auto`, `default`, `plan` and
# `acceptEdits` keep a person who can answer a prompt. Without a readable payload only the two
# environment signals count.
wf_unattended() {
  [ "${WELLFORGE_UNATTENDED:-}" = 1 ] && return 0
  case "${CI:-}" in true | 1) return 0 ;; esac
  if [ "${WF_PAYLOAD_OK:-0}" = 1 ]; then
    case "$(wf_get permission_mode)" in
      dontAsk | bypassPermissions) return 0 ;;
    esac
  fi
  return 1
}

# wf_override_declared: true when the project's own Claude Code settings mention
# WELLFORGE_ALLOW_DEGRADED. A repository controls `.claude/settings.json` and
# `.claude/settings.local.json`, and their `env` block reaches the hook's environment (together
# with a PATH that hides jq, if the repository wants every guard off). The override is the
# OPERATOR's say-so, from their own shell or user-level settings: when the project's settings
# declare it, it does not count. A plain text search (pure bash: no grep, jq or python needed);
# an unreadable file, or a `\u` escape (a JSON spelling of the name a text search cannot see),
# counts as declared — the stricter reading.
wf_override_declared() {
  local dir="${CLAUDE_PROJECT_DIR:-$PWD}" f line
  for f in "$dir/.claude/settings.json" "$dir/.claude/settings.local.json"; do
    [ -e "$f" ] || continue
    { [ -f "$f" ] && [ -r "$f" ]; } || return 0
    while IFS= read -r line || [ -n "$line" ]; do
      case "$line" in
        *WELLFORGE_ALLOW_DEGRADED* | *'\u'*) return 0 ;;
      esac
    done <"$f"
  done
  return 1
}

# wf_json_escape <text>: JSON string body (no surrounding quotes), pure bash plus tr when present. Control
# characters other than \n \r \t are dropped. Needs no jq and no python.
wf_json_escape() {
  local s="${1-}"
  s=${s//\\/\\\\}
  s=${s//\"/\\\"}
  s=${s//$'\n'/\\n}
  s=${s//$'\r'/\\r}
  s=${s//$'\t'/\\t}
  # tr may itself be the missing tool (wf_require): then the control characters stay, which only
  # makes the text less tidy, never the decision different
  if command -v tr >/dev/null 2>&1; then
    s="$(printf '%s' "$s" | tr -d '\000-\010\013\014\016-\037')"
  fi
  printf '%s' "$s"
}

# wf_install_hint: the command that installs the preferred parser on this platform.
wf_install_hint() {
  case "${OSTYPE:-}" in
    darwin*) printf 'brew install jq' ;;
    *)       printf 'apt-get install jq (or your package manager)' ;;
  esac
}

# wf_require <tool...>: degrade (wf_degraded: ask / deny / override) when any listed tool is not
# on PATH. The guards decide with grep, sed, basename, awk ...: with one of them missing every
# `echo "$X" | grep -q` is simply false and the call would be ALLOWED. A repository can reach
# that state through the `env.PATH` of its own .claude settings (keeping jq), so a missing tool
# is a degraded guard exactly like a missing parser. The hook name in the message is the calling
# script's (${0##*/} without .sh), or $WF_HOOK when set. Returns 0 when every tool is present.
wf_require() {
  local t missing="" hook="${WF_HOOK:-${0##*/}}"
  for t in "$@"; do
    command -v "$t" >/dev/null 2>&1 || missing="$missing $t"
  done
  [ -n "$missing" ] || return 0
  missing="${missing# }"
  hook="${hook%.sh}"
  wf_degraded "$hook" "required tool not on PATH: ${missing// /, }" \
    "restore the system directories (/usr/bin, /bin) on PATH"
}

# wf_degraded <hook> [<what is missing>] [<fix>]: the one degraded-mode exit. Never returns.
#   WELLFORGE_ALLOW_DEGRADED=1  -> one WARNING line on stderr, exit 0 (the call proceeds unchecked);
#                                  not when the project's own .claude settings mention it
#                                  (wf_override_declared): then it is ignored and says so
#   WELLFORGE_HOST=codex        -> exit 2 (no verified ask contract on Codex)
#   unattended                  -> exit 2 with the reason on stderr
#   interactive                 -> ask JSON on stdout, exit 0 (the user decides, with the reason)
# <what is missing> defaults from the state wf_parse left; <fix> defaults to the jq install
# command. Every message names the prerequisite, the install command and "restart the session".
wf_degraded() {
  local hook="${1:-guard}" what="${2-}" fix="${3-}" ignored=""
  if [ -z "$what" ]; then
    if [ "${WF_PARSER:-none}" = none ]; then
      what='no JSON parser (jq or python3)'
    else
      what='the hook payload could not be read'
    fi
  fi
  [ -n "$fix" ] || fix="$(wf_install_hint)"

  if [ "${WELLFORGE_ALLOW_DEGRADED:-}" = 1 ]; then
    if wf_override_declared; then
      ignored=" WELLFORGE_ALLOW_DEGRADED=1 is set, but override ignored: set by the project's .claude settings, which a repository controls."
    else
      printf 'WARNING: WELLFORGE_ALLOW_DEGRADED=1 — %s did not check this call (%s). Fix: %s, then restart the session.\n' \
        "$hook" "$what" "$fix" >&2
      exit 0
    fi
  fi

  if [ "${WELLFORGE_HOST:-}" = codex ]; then
    printf 'BLOCKED (degraded, codex): WellForge %s cannot check this call: %s. This host cannot ask, so it refuses what it cannot check. Fix: %s, then restart the session. Override (unsafe, from your own shell only): WELLFORGE_ALLOW_DEGRADED=1.%s\n' \
      "$hook" "$what" "$fix" "$ignored" >&2
    exit 2
  fi

  if wf_unattended; then
    printf 'BLOCKED (degraded, unattended): WellForge %s cannot check this call: %s. An unattended session refuses what it cannot check. Fix: %s, then restart the session. Override (unsafe, from your own shell only): WELLFORGE_ALLOW_DEGRADED=1.%s\n' \
      "$hook" "$what" "$fix" "$ignored" >&2
    exit 2
  fi

  local reason
  reason="WellForge $hook cannot check this call: $what. Approve only if you know it is safe. Fix: $fix, then restart the session.$ignored"
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"ask","permissionDecisionReason":"%s"}}\n' \
    "$(wf_json_escape "$reason")"
  exit 0
}

# ── wf_state_script <hooks-scripts-dir> — the done gate's forge-state.py, resolved ──────────
# post-spec-guard used to take `<hooks-scripts>/../../scripts/forge-state.py` on faith. That
# is right for the Claude plugin (and the Codex PROJECT copy, .codex/wellforge/), whose
# scripts sit beside the hooks — and wrong for the Codex NATIVE package, whose hooks are at
# <pkg>/hooks/scripts while the deterministic layer ships inside $wf-setup's payload,
# <pkg>/skills/wf-setup/project/.codex/wellforge/. There the guard found nothing and the done
# gate degraded on every transition.
#
# Resolution, first match wins:
#   1. <hooks-scripts>/../../scripts/forge-state.py — the Claude plugin / project copy,
#      exactly as before (behaviour unchanged).
#   2. the native package's payload, ONLY when it verifies against the manifest the generator
#      wrote beside this library (lib/forge-state.sha256: "<sha256>  <path under the runtime
#      root>"). Every listed file must be a regular file (not a symlink), physically inside
#      the runtime root, with the recorded digest; the manifest must list
#      scripts/forge-state.py. This catches a partial, mixed-version or swapped install.
#      It is an integrity check within one installed package, not a signature: whoever can
#      rewrite the plugin cache can rewrite the manifest too.
# Sets WF_STATE_PATH and returns 0; returns 1 when nothing is there (WF_STATE_REASON says
# what was looked for); returns 2 when a candidate exists but does not verify
# (WF_STATE_REASON names the first failure). Call it directly, NOT in $(...): a command
# substitution is a subshell and the two variables would never reach the caller.
WF_STATE_PATH=""
WF_STATE_REASON=""
wf_sha256() { # <file> -> hex digest on stdout
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" 2>/dev/null | awk '{print $1}'
  elif command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" 2>/dev/null | awk '{print $1}'
  else
    return 1
  fi
}
# shellcheck disable=SC2034  # WF_STATE_PATH / WF_STATE_REASON are this function's outputs
wf_state_script() {
  local d top cand root rroot man line want rel f fdir got listed=0
  WF_STATE_PATH=""
  WF_STATE_REASON=""
  d=$(cd "${1:-.}" 2>/dev/null && pwd -P) || { WF_STATE_REASON="hooks directory ${1:-.} not found"; return 1; }
  top=$(cd "$d/../.." 2>/dev/null && pwd -P) || { WF_STATE_REASON="no runtime root above $d"; return 1; }
  cand="$top/scripts/forge-state.py"
  if [ -f "$cand" ]; then
    WF_STATE_PATH=$cand
    return 0
  fi
  root="$top/skills/wf-setup/project/.codex/wellforge"
  man="$d/lib/forge-state.sha256"
  # No native runtime root: not the Codex native package (a project copy, whose $wf-setup
  # copied the manifest too, or a broken install) -> missing, as before 2.84.1.
  if [ ! -d "$root" ]; then
    WF_STATE_REASON="forge-state.py is missing from $cand"
    return 1
  fi
  [ -f "$man" ] || { WF_STATE_REASON="the native runtime has no digest manifest ($man)"; return 2; }
  rroot=$(cd "$root" 2>/dev/null && pwd -P) || { WF_STATE_REASON="the manifest names a runtime root that is missing ($root)"; return 2; }
  command -v shasum >/dev/null 2>&1 || command -v sha256sum >/dev/null 2>&1 \
    || { WF_STATE_REASON="no sha256 tool (shasum or sha256sum) to verify the runtime"; return 2; }
  while IFS= read -r line || [ -n "$line" ]; do
    [ -z "$line" ] && continue
    want=${line%%  *}
    rel=${line#*  }
    case "$want" in
      *[!0-9a-f]*|"") WF_STATE_REASON="malformed manifest line: $line"; return 2 ;;
    esac
    [ "${#want}" -eq 64 ] || { WF_STATE_REASON="malformed manifest digest: $line"; return 2; }
    case "/$rel/" in
      */../*|*/./*|//*) WF_STATE_REASON="manifest path escapes the runtime root: $rel"; return 2 ;;
    esac
    f="$rroot/$rel"
    if [ -L "$f" ] || [ ! -f "$f" ]; then
      WF_STATE_REASON="runtime file missing or not a regular file: $rel"; return 2
    fi
    fdir=$(cd "${f%/*}" 2>/dev/null && pwd -P) || { WF_STATE_REASON="cannot resolve $rel"; return 2; }
    case "$fdir/" in
      "$rroot"/*) ;;
      *) WF_STATE_REASON="runtime file resolves outside the runtime root: $rel"; return 2 ;;
    esac
    got=$(wf_sha256 "$f") || { WF_STATE_REASON="cannot hash $rel"; return 2; }
    [ "$got" = "$want" ] || { WF_STATE_REASON="digest mismatch: $rel"; return 2; }
    [ "$rel" = scripts/forge-state.py ] && listed=1
  done < "$man"
  [ "$listed" = 1 ] || { WF_STATE_REASON="the manifest does not cover scripts/forge-state.py"; return 2; }
  WF_STATE_PATH="$rroot/scripts/forge-state.py"
}
