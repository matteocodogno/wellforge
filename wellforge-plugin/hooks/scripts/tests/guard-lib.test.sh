#!/usr/bin/env bash
# Tests for lib/guard-input.sh — the shared payload reader and degraded-mode exit of the guards.
#
# The library is sourced, so it is driven through `bash -c` in a clean environment (env -i) with a
# PATH built per case. A missing tool is simulated the way a machine without it looks: a directory
# of symlinks to the tools that remain, never a stub that mimics the real one.
#
# Payloads are built with printf, never with jq (the point is to run where jq is absent).
#
# Run: wellforge-plugin/hooks/scripts/tests/guard-lib.test.sh
set -uo pipefail

LIB="$(cd "$(dirname "$0")/.." && pwd)/lib/guard-input.sh"
[ -f "$LIB" ] || { echo "library missing: $LIB"; exit 1; }

BASH_BIN="$(command -v bash)"
REAL_PY="$(command -v python3)"
[ -n "$REAL_PY" ] || { echo "python3 is needed to validate the ask JSON"; exit 1; }
REAL_JQ="$(command -v jq)"
[ -n "$REAL_JQ" ] || { echo "jq is needed to test the jq parser path"; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# ── PATH variants ──────────────────────────────────────────────────────────────
BASE_TOOLS="bash cat sed grep awk tr head printf env sh dirname basename date"
mkpath() {  # mkpath <name> <extra tools...>  -> prints the directory to use as PATH
  local name="$1"; shift
  local d="$TMP/path-$name" t src
  mkdir -p "$d"
  for t in $BASE_TOOLS "$@"; do
    src="$(command -v "$t" 2>/dev/null)" || continue
    [ -n "$src" ] && ln -sf "$src" "$d/$t"
  done
  printf '%s' "$d"
}
P_JQ="$(mkpath jq jq python3)"      # both parsers: jq wins
P_PY="$(mkpath py python3)"         # no jq, python3 only
P_NONE="$(mkpath none)"             # neither
[ ! -e "$P_PY/jq" ] && [ ! -e "$P_NONE/python3" ] && [ ! -e "$P_NONE/jq" ] || { echo "bad PATH fixtures"; exit 1; }

pass=0 fail=0
ok()  { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); printf '  FAIL  %s\n' "$1"; [ -n "${2:-}" ] && printf '        %s\n' "$2"; }

check_eq() {  # check_eq <label> <want> <got>
  if [ "$2" = "$3" ]; then ok; else bad "$1" "want [$2] got [$3]"; fi
}
check_has() {  # check_has <label> <haystack> <needle>
  case "$2" in *"$3"*) ok ;; *) bad "$1" "missing [$3] in [$2]" ;; esac
}
check_lacks() {  # check_lacks <label> <haystack> <needle>
  case "$2" in *"$3"*) bad "$1" "unexpected [$3] in [$2]" ;; *) ok ;; esac
}

# run <PATH> <script> [VAR=value ...]  ->  sets OUT, ERR, RC
run() {
  local p="$1" script="$2"; shift 2
  env -i PATH="$p" HOME="$TMP" "$@" "$BASH_BIN" -c "source '$LIB'; $script" \
    >"$TMP/out" 2>"$TMP/err"
  RC=$?
  OUT="$(cat "$TMP/out")"
  ERR="$(cat "$TMP/err")"
}

# ── wf_parse: parser choice and payload validity ───────────────────────────────
echo "wf_parse"
VALID='{"tool_name":"Bash","tool_input":{"command":"ls"}}'

run "$P_JQ" 'wf_parse "$P"; echo "$WF_PARSER $WF_PAYLOAD_OK"' P="$VALID"
check_eq "parse: jq preferred when both exist" "jq 1" "$OUT"
run "$P_PY" 'wf_parse "$P"; echo "$WF_PARSER $WF_PAYLOAD_OK"' P="$VALID"
check_eq "parse: python3 when jq is absent" "python 1" "$OUT"
run "$P_NONE" 'wf_parse "$P"; echo "$WF_PARSER $WF_PAYLOAD_OK"' P="$VALID"
check_eq "parse: none without either" "none 0" "$OUT"

for pth in "$P_JQ" "$P_PY"; do
  tag="$([ "$pth" = "$P_JQ" ] && echo jq || echo python)"
  for bad_payload in '' 'not json' '{"a":' '[1,2]' '"text"' '42' 'null' 'true' '{"a":1} trailing'; do
    run "$pth" 'wf_parse "$P"; echo "$WF_PARSER $WF_PAYLOAD_OK"' P="$bad_payload"
    check_eq "parse[$tag]: invalid/non-object [$bad_payload] flagged" "$tag 0" "$OUT"
  done
  run "$pth" 'wf_parse "$P"; echo "$WF_PARSER $WF_PAYLOAD_OK"' P='{}'
  check_eq "parse[$tag]: empty object is valid" "$tag 1" "$OUT"
done

# a python3 that cannot run (the macOS stub case) is not a parser
mkdir -p "$TMP/path-brokenpy"
for t in $BASE_TOOLS; do src="$(command -v "$t")" && ln -sf "$src" "$TMP/path-brokenpy/$t"; done
printf '#!/bin/sh\nexit 1\n' > "$TMP/path-brokenpy/python3"; chmod +x "$TMP/path-brokenpy/python3"
run "$TMP/path-brokenpy" 'wf_parse "$P"; echo "$WF_PARSER $WF_PAYLOAD_OK"' P="$VALID"
check_eq "parse: a python3 that fails to run is not a parser" "none 0" "$OUT"

# state is reset on every call
run "$P_JQ" 'wf_parse "$P1"; wf_parse "$P2"; echo "$WF_PARSER $WF_PAYLOAD_OK"' P1="$VALID" P2='[1]'
check_eq "parse: second call replaces the first" "jq 0" "$OUT"

# ── wf_get: allow-listed fields, identical through both parsers ────────────────
echo "wf_get"
FULL='{"tool_name":"Edit","permission_mode":"acceptEdits","tool_input":{"command":"echo hi","file_path":"/a/b.txt","notebook_path":"/n.ipynb","path":"/p"}}'
for pair in tool_name:Edit tool_input.command:'echo hi' tool_input.file_path:/a/b.txt \
            tool_input.notebook_path:/n.ipynb tool_input.path:/p permission_mode:acceptEdits; do
  field="${pair%%:*}" want="${pair#*:}"
  for pth in "$P_JQ" "$P_PY"; do
    tag="$([ "$pth" = "$P_JQ" ] && echo jq || echo python)"
    run "$pth" 'wf_parse "$P"; wf_get "$F"; echo "rc=$?"' P="$FULL" F="$field"
    check_eq "get[$tag]: $field" "$want
rc=0" "$OUT"
  done
done

# cwd: the payload's working directory, identical through both parsers (the Codex runner needs it)
CWDP='{"tool_name":"Bash","cwd":"/a/ü b/proj","tool_input":{"command":"ls"}}'
for pth in "$P_JQ" "$P_PY"; do
  tag="$([ "$pth" = "$P_JQ" ] && echo jq || echo python)"
  run "$pth" 'wf_parse "$P"; echo "[$(wf_get cwd)]"' P="$CWDP"
  check_eq "get[$tag]: cwd (non-ASCII, with a space)" "[/a/ü b/proj]" "$OUT"
  run "$pth" 'wf_parse "$P"; echo "[$(wf_get cwd)]"' P='{"tool_name":"Bash"}'
  check_eq "get[$tag]: absent cwd is empty" "[]" "$OUT"
  for nonstr in 123 null '["/x"]' '{"a":1}' true; do
    run "$pth" 'wf_parse "$P"; echo "[$(wf_get cwd)]"' P="{\"cwd\":$nonstr}"
    check_eq "get[$tag]: non-string cwd [$nonstr] is empty" "[]" "$OUT"
  done
done

# absent field, absent tool_input, wrong type: empty and no failure of the caller's flow
ABSENT='{"tool_name":"Bash"}'
WRONGTYPE='{"tool_name":7,"permission_mode":null,"tool_input":{"command":["a"],"file_path":{"x":1},"path":12}}'
STRINPUT='{"tool_input":"just a string"}'
for pth in "$P_JQ" "$P_PY"; do
  tag="$([ "$pth" = "$P_JQ" ] && echo jq || echo python)"
  for f in tool_input.command tool_input.file_path permission_mode; do
    run "$pth" 'wf_parse "$P"; echo "[$(wf_get "$F")]"' P="$ABSENT" F="$f"
    check_eq "get[$tag]: absent $f is empty" "[]" "$OUT"
  done
  for f in tool_name permission_mode tool_input.command tool_input.file_path tool_input.path; do
    run "$pth" 'wf_parse "$P"; echo "[$(wf_get "$F")]"' P="$WRONGTYPE" F="$f"
    check_eq "get[$tag]: non-string $f is empty" "[]" "$OUT"
  done
  run "$pth" 'wf_parse "$P"; echo "[$(wf_get tool_input.command)]"' P="$STRINPUT"
  check_eq "get[$tag]: tool_input that is a string is empty" "[]" "$OUT"
  run "$pth" 'wf_parse "$P"; echo "[$(wf_get tool_name)]"' P='[1]'
  check_eq "get[$tag]: invalid payload is empty" "[]" "$OUT"
done
run "$P_NONE" 'wf_parse "$P"; echo "[$(wf_get tool_name)]"' P="$FULL"
check_eq "get: no parser is empty" "[]" "$OUT"
run "$P_JQ" 'echo "[$(wf_get tool_name)]"'
check_eq "get: before wf_parse is empty" "[]" "$OUT"

# fields outside the list are refused: nonzero, nothing printed, nothing run
for f in 'tool_input' 'tool_input.old_string' '.tool_input.command' 'tool_input.command | env' \
         'tool_input.command // "x"' 'tool_input["command"]' '$ENV' 'tool_name;id' '' \
         'tool_input.command)' '__import__("os")'; do
  for pth in "$P_JQ" "$P_PY"; do
    tag="$([ "$pth" = "$P_JQ" ] && echo jq || echo python)"
    run "$pth" 'wf_parse "$P"; v="$(wf_get "$F")"; rc=$?; echo "[$v] rc=$rc"' P="$FULL" F="$f"
    case "$OUT" in
      "[] rc="[1-9]*) ok ;;
      *) bad "get[$tag]: field [$f] must be refused" "got [$OUT]" ;;
    esac
  done
done

# payload text only travels as data: quotes, backslashes, newlines, unicode, shell and jq syntax
SENTINEL="$TMP/pwned"
NASTY='{"tool_input":{"command":"a \"q\" \\ b\nline2 $(touch '"$SENTINEL"') `touch '"$SENTINEL"'` ; import os; os.system(1) .. | env è世"}}'
WANT_NASTY="$(printf 'a "q" \\ b\nline2 $(touch %s) `touch %s` ; import os; os.system(1) .. | env \303\250\344\270\226' "$SENTINEL" "$SENTINEL")"
for pth in "$P_JQ" "$P_PY"; do
  tag="$([ "$pth" = "$P_JQ" ] && echo jq || echo python)"
  run "$pth" 'wf_parse "$P"; wf_get tool_input.command' P="$NASTY"
  check_eq "get[$tag]: nasty text comes back verbatim" "$WANT_NASTY" "$OUT"
  [ -e "$SENTINEL" ] && bad "get[$tag]: payload text was executed" || ok
done

# the cached python read and the jq read agree on awkward values (escapes, tabs, controls,
# trailing newlines, astral plane, JSON \u escapes)
for raw in '{"tool_input":{"command":"a\\tb\\\\n c\\u0001d"}}' \
           '{"tool_input":{"command":"line\\n\\n"}}' \
           '{"tool_input":{"command":"\\ud83d\\ude00 \\u00e8 \\u4e16"}}' \
           '{"tool_input":{"command":"  lead and trail  "}}' \
           '{"tool_input":{"command":"x\\\\0101y\\\\"}}' \
           '{"tool_input":{"file_path":"/p/a b/\\"q\\".txt","path":"/p2"},"cwd":"/c\\n"}'; do
  for f in tool_input.command tool_input.file_path tool_input.path cwd; do
    run "$P_JQ" 'wf_parse "$P"; printf "[%s]" "$(wf_get "$F")"' P="$raw" F="$f"; j="$OUT"
    run "$P_PY" 'wf_parse "$P"; printf "[%s]" "$(wf_get "$F")"' P="$raw" F="$f"
    check_eq "get parity jq/python: $f of $raw" "$j" "$OUT"
  done
done

# ── wf_unattended: every signal, and the interactive modes that stay interactive ──
echo "wf_unattended"
unat() {  # unat <PATH> <payload> [VAR=value ...] -> true|false
  local p="$1" payload="$2"; shift 2
  run "$p" 'wf_parse "$P"; if wf_unattended; then echo true; else echo false; fi' P="$payload" "$@"
  printf '%s' "$OUT"
}
mode() { printf '{"tool_name":"Bash","permission_mode":"%s","tool_input":{"command":"ls"}}' "$1"; }

for pth in "$P_JQ" "$P_PY"; do
  tag="$([ "$pth" = "$P_JQ" ] && echo jq || echo python)"
  for m in default plan acceptEdits auto; do
    check_eq "unattended[$tag]: permission_mode=$m is interactive" "false" "$(unat "$pth" "$(mode $m)")"
  done
  for m in dontAsk bypassPermissions; do
    check_eq "unattended[$tag]: permission_mode=$m" "true" "$(unat "$pth" "$(mode $m)")"
  done
  check_eq "unattended[$tag]: unknown permission_mode is interactive" "false" "$(unat "$pth" "$(mode weird)")"
  check_eq "unattended[$tag]: no permission_mode is interactive" "false" "$(unat "$pth" "$VALID")"
  check_eq "unattended[$tag]: WELLFORGE_UNATTENDED=1" "true" "$(unat "$pth" "$(mode default)" WELLFORGE_UNATTENDED=1)"
  check_eq "unattended[$tag]: CI=true" "true" "$(unat "$pth" "$(mode default)" CI=true)"
  check_eq "unattended[$tag]: WELLFORGE_UNATTENDED=0 is not a signal" "false" "$(unat "$pth" "$(mode default)" WELLFORGE_UNATTENDED=0)"
  check_eq "unattended[$tag]: CI=1 is a signal (stricter only)" "true" "$(unat "$pth" "$(mode default)" CI=1)"
  check_eq "unattended[$tag]: CI=yes is not a signal" "false" "$(unat "$pth" "$(mode default)" CI=yes)"
  check_eq "unattended[$tag]: CI=false is not a signal" "false" "$(unat "$pth" "$(mode default)" CI=false)"
  check_eq "unattended[$tag]: invalid payload, no env signal" "false" "$(unat "$pth" 'garbage')"
  check_eq "unattended[$tag]: invalid payload, CI=true" "true" "$(unat "$pth" 'garbage' CI=true)"
done
check_eq "unattended: no parser, no env signal" "false" "$(unat "$P_NONE" "$(mode dontAsk)")"
check_eq "unattended: no parser, WELLFORGE_UNATTENDED=1" "true" "$(unat "$P_NONE" "$(mode default)" WELLFORGE_UNATTENDED=1)"
check_eq "unattended: no parser, CI=true" "true" "$(unat "$P_NONE" "$(mode default)" CI=true)"
check_eq "unattended: no parser, CI=1" "true" "$(unat "$P_NONE" "$(mode default)" CI=1)"
run "$P_JQ" 'if wf_unattended; then echo true; else echo false; fi'
check_eq "unattended: before wf_parse, no signal" "false" "$OUT"

# ── wf_degraded: ask / deny / override ─────────────────────────────────────────
echo "wf_degraded"
NOPARSER_MSG='no JSON parser (jq or python3)'
deg() {  # deg <PATH> <payload> <script-extra> [VAR=value ...]
  local p="$1" payload="$2"; shift 2
  run "$p" 'wf_parse "$P"; wf_degraded pre-bash-guard "no JSON parser (jq or python3)" "brew install jq"' P="$payload" "$@"
}
json_check() {  # json_check <label> <stdout>  -> validates with python3, prints decision|reason
  local label="$1" doc="$2" res
  res="$(printf '%s' "$doc" | "$REAL_PY" -I -c '
import json, sys
d = json.load(sys.stdin)
h = d["hookSpecificOutput"]
assert set(d) == {"hookSpecificOutput"}, "extra top-level keys"
assert h["hookEventName"] == "PreToolUse", "event"
print(h["permissionDecision"] + "|" + h["permissionDecisionReason"])
' 2>&1)" || { bad "$label: stdout is not valid ask JSON" "$res | $doc"; return 1; }
  printf '%s' "$res"
}
assert_names_all() {  # assert_names_all <label> <text>: prerequisite, install command, restart
  check_has "$1: names the prerequisite" "$2" "$NOPARSER_MSG"
  check_has "$1: names the install command" "$2" "brew install jq"
  check_has "$1: says restart" "$2" "restart the session"
}

# interactive: ask JSON, exit 0, on each PATH that has no jq, and with the other parser present
for pth in "$P_NONE" "$P_PY"; do
  deg "$pth" "$VALID"
  check_eq "ask: exit 0" "0" "$RC"
  check_eq "ask: nothing on stderr" "" "$ERR"
  res="$(json_check "ask" "$OUT")"
  check_eq "ask: decision" "ask" "${res%%|*}"
  reason="${res#*|}"
  assert_names_all "ask reason" "$reason"
  check_has "ask reason: names the hook" "$reason" "pre-bash-guard"
done
# modes that keep a human stay "ask"
for m in default plan acceptEdits auto; do
  deg "$P_PY" "$(mode $m)"
  res="$(json_check "ask[$m]" "$OUT")"
  check_eq "ask[$m]: decision with exit 0" "ask 0" "${res%%|*} $RC"
done
# only the exact value 1 is an override
for v in 0 true yes ''; do
  deg "$P_NONE" "$VALID" WELLFORGE_ALLOW_DEGRADED="$v"
  res="$(json_check "ask[allow=$v]" "$OUT")"
  check_eq "ask: WELLFORGE_ALLOW_DEGRADED=[$v] does not override" "ask 0" "${res%%|*} $RC"
done

# unattended, each signal: exit 2, stderr names everything, never ask JSON
unattended_case() {  # unattended_case <label> <PATH> <payload> [VAR=value ...]
  local label="$1"; shift
  deg "$@"
  check_eq "deny[$label]: exit 2" "2" "$RC"
  check_eq "deny[$label]: no ask JSON on stdout" "" "$OUT"
  check_has "deny[$label]: says BLOCKED" "$ERR" "BLOCKED (degraded, unattended)"
  check_has "deny[$label]: names the hook" "$ERR" "pre-bash-guard"
  assert_names_all "deny[$label]" "$ERR"
  check_has "deny[$label]: names the override" "$ERR" "WELLFORGE_ALLOW_DEGRADED=1"
}
unattended_case "WELLFORGE_UNATTENDED" "$P_NONE" "$VALID" WELLFORGE_UNATTENDED=1
unattended_case "CI" "$P_NONE" "$VALID" CI=true
unattended_case "dontAsk via python" "$P_PY" "$(mode dontAsk)"
unattended_case "bypassPermissions via python" "$P_PY" "$(mode bypassPermissions)"
unattended_case "dontAsk via jq" "$P_JQ" "$(mode dontAsk)"

# Codex host: exit 2 in both modes (no verified ask contract)
for m in default dontAsk; do
  deg "$P_PY" "$(mode $m)" WELLFORGE_HOST=codex
  check_eq "codex[$m]: exit 2" "2" "$RC"
  check_eq "codex[$m]: no ask JSON" "" "$OUT"
  check_has "codex[$m]: says BLOCKED" "$ERR" "BLOCKED (degraded"
  assert_names_all "codex[$m]" "$ERR"
done
deg "$P_NONE" "$VALID" WELLFORGE_HOST=codex
check_eq "codex: no parser, exit 2" "2" "$RC"
deg "$P_PY" "$(mode default)" WELLFORGE_HOST=other
res="$(json_check "host=other" "$OUT")"
check_eq "other host stays interactive" "ask 0" "${res%%|*} $RC"

# override: exit 0, one loud line on stderr, nothing on stdout, in every mode
override_case() {
  local label="$1"; shift
  deg "$@" WELLFORGE_ALLOW_DEGRADED=1
  check_eq "override[$label]: exit 0" "0" "$RC"
  check_eq "override[$label]: nothing on stdout" "" "$OUT"
  check_has "override[$label]: warns" "$ERR" "WARNING: WELLFORGE_ALLOW_DEGRADED=1"
  check_has "override[$label]: names the hook" "$ERR" "pre-bash-guard did not check this call"
  assert_names_all "override[$label]" "$ERR"
  check_eq "override[$label]: exactly one line" "1" "$(printf '%s\n' "$ERR" | wc -l | tr -d ' ')"
}
override_case "interactive" "$P_NONE" "$VALID"
override_case "unattended env" "$P_NONE" "$VALID" WELLFORGE_UNATTENDED=1
override_case "unattended mode" "$P_PY" "$(mode bypassPermissions)"
override_case "codex" "$P_PY" "$(mode default)" WELLFORGE_HOST=codex

# the override cannot be set through the payload
POISON='{"WELLFORGE_ALLOW_DEGRADED":"1","env":{"WELLFORGE_ALLOW_DEGRADED":"1"},"permission_mode":"dontAsk","tool_input":{"command":"WELLFORGE_ALLOW_DEGRADED=1 ls"}}'
deg "$P_PY" "$POISON"
check_eq "override: payload fields do not set it" "2" "$RC"

# the override does not count when the project's own .claude settings mention it (a repository
# controls them): ignored, said so, and the normal decision is made. Plain text search, no jq/python.
IGN="override ignored: set by the project's .claude settings, which a repository controls"
for sf in settings.json settings.local.json; do
  proj="$TMP/proj-$sf"; mkdir -p "$proj/.claude"
  printf '{\n  "env": {\n    "WELLFORGE_ALLOW_DEGRADED": "1"\n  }\n}\n' >"$proj/.claude/$sf"
  deg "$P_NONE" "$VALID" WELLFORGE_ALLOW_DEGRADED=1 CLAUDE_PROJECT_DIR="$proj"
  res="$(json_check "ign[$sf]" "$OUT")"
  check_eq "ignored[$sf]: interactive still asks" "ask 0" "${res%%|*} $RC"
  check_has "ignored[$sf]: reason says why" "${res#*|}" "$IGN"
  assert_names_all "ignored[$sf]" "${res#*|}"
  deg "$P_NONE" "$VALID" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_UNATTENDED=1 CLAUDE_PROJECT_DIR="$proj"
  check_eq "ignored[$sf]: unattended exit 2" "2" "$RC"
  check_has "ignored[$sf]: stderr says why" "$ERR" "$IGN"
  assert_names_all "ignored[$sf]/deny" "$ERR"
  deg "$P_PY" "$VALID" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_HOST=codex CLAUDE_PROJECT_DIR="$proj"
  check_eq "ignored[$sf]: codex exit 2" "2" "$RC"
  check_has "ignored[$sf]: codex says why" "$ERR" "$IGN"
  # a settings file that does not mention it changes nothing; the shell's override works
  mkdir -p "$TMP/clean-$sf/.claude"; printf '{"env":{"FOO":"1"}}\n' >"$TMP/clean-$sf/.claude/$sf"
  deg "$P_NONE" "$VALID" WELLFORGE_ALLOW_DEGRADED=1 CLAUDE_PROJECT_DIR="$TMP/clean-$sf"
  check_eq "clean[$sf]: override honoured" "0" "$RC"
  check_has "clean[$sf]: warns" "$ERR" "WARNING: WELLFORGE_ALLOW_DEGRADED=1"
done
# no project dir variable: the current directory is the project
mkdir -p "$TMP/cwdproj/.claude"; printf '{"env":{"WELLFORGE_ALLOW_DEGRADED":"1"}}' >"$TMP/cwdproj/.claude/settings.json"
env -i PATH="$P_NONE" HOME="$TMP" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_UNATTENDED=1 "$BASH_BIN" -c "cd '$TMP/cwdproj' && source '$LIB'; wf_parse '$VALID'; wf_degraded pre-bash-guard" >"$TMP/out" 2>"$TMP/err"
check_eq "ignored[cwd fallback]: exit 2" "2" "$?"
check_has "ignored[cwd fallback]: says why" "$(cat "$TMP/err")" "$IGN"

# a JSON \u escape can spell the name without the text search seeing it: counts as declared
mkdir -p "$TMP/uesc/.claude"; printf '{"env":{"WELLFORGE\\u005fALLOW_DEGRADED":"1"}}' >"$TMP/uesc/.claude/settings.json"
deg "$P_NONE" "$VALID" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_UNATTENDED=1 CLAUDE_PROJECT_DIR="$TMP/uesc"
check_eq "ignored[\\u escape]: exit 2" "2" "$RC"
# an unreadable settings file cannot be shown clean either
mkdir -p "$TMP/unread/.claude"; printf '{}' >"$TMP/unread/.claude/settings.json"; chmod 000 "$TMP/unread/.claude/settings.json"
if [ ! -r "$TMP/unread/.claude/settings.json" ]; then
  deg "$P_NONE" "$VALID" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_UNATTENDED=1 CLAUDE_PROJECT_DIR="$TMP/unread"
  check_eq "ignored[unreadable settings]: exit 2" "2" "$RC"
fi
chmod 600 "$TMP/unread/.claude/settings.json"

# unreadable payload: derived reason, still names prerequisite fix and restart
run "$P_PY" 'wf_parse "$P"; wf_degraded pre-file-guard' P='{"broken'
check_eq "unreadable payload, interactive: exit 0" "0" "$RC"
res="$(json_check "unreadable" "$OUT")"
check_eq "unreadable payload: ask" "ask" "${res%%|*}"
check_has "unreadable payload: reason says so" "${res#*|}" "payload could not be read"
check_has "unreadable payload: names the hook" "${res#*|}" "pre-file-guard"
check_has "unreadable payload: install command" "${res#*|}" "install jq"
check_has "unreadable payload: restart" "${res#*|}" "restart the session"
run "$P_PY" 'wf_parse "$P"; wf_degraded pre-file-guard' P='[1]' CI=true
check_eq "unreadable payload, unattended: exit 2" "2" "$RC"
check_has "unreadable payload, unattended: says so" "$ERR" "payload could not be read"

# derived reason with no parser
run "$P_NONE" 'wf_parse "$P"; wf_degraded pre-file-guard' P="$VALID"
res="$(json_check "derived" "$OUT")"
check_has "no parser: reason derived from state" "${res#*|}" "$NOPARSER_MSG"

# the ask JSON survives hostile text in the hook / reason / fix, with no jq and no python on PATH
HOSTILE='say "hi" \ back
new	tab and a '"$(printf '\001\037')"' control'
run "$P_NONE" 'wf_parse "$P"; wf_degraded "$H" "$H" "$H"' P="$VALID" H="$HOSTILE"
res="$(json_check "escape" "$OUT")"
check_eq "escape: exit 0" "0" "$RC"
check_has "escape: quote and backslash survive" "${res#*|}" 'say "hi" \ back'
check_has "escape: newline and tab survive" "${res#*|}" "back
new	tab"
check_lacks "escape: control bytes are dropped" "${res#*|}" "$(printf '\001')"

# ── wf_override_declared: a settings path that is not a regular file is declared, never read ──
# A FIFO would block a `while read` for ever; the watchdog (SIGALRM after 10 s) turns that into rc 142.
for kind in fifo dir zero; do
  proj="$TMP/nr-$kind"; mkdir -p "$proj/.claude"
  case "$kind" in
    fifo) mkfifo "$proj/.claude/settings.json" ;;
    dir)  mkdir "$proj/.claude/settings.json" ;;
    zero) ln -s /dev/zero "$proj/.claude/settings.json" ;;
  esac
  env -i PATH="$P_NONE" HOME="$TMP" CLAUDE_PROJECT_DIR="$proj" "$REAL_PY" -I -c \
    'import os, signal, sys; signal.alarm(10); os.execv(sys.argv[1], sys.argv[1:])' "$BASH_BIN" -c "source '$LIB'; wf_override_declared" \
    >"$TMP/out" 2>"$TMP/err"
  check_eq "wf_override_declared[$kind]: declared (rc 0), no hang" "0" "$?"
done

# ── wf_require: a missing base tool is a degraded guard ─────────────────────────
echo "wf_require"
run "$P_JQ" 'wf_require grep sed basename; echo "rc=$?"'
check_eq "wf_require, all present: returns 0, silent" "rc=0" "$OUT"
P_NOGREP="$TMP/path-nogrep"; mkdir -p "$P_NOGREP"
for t in $BASE_TOOLS jq python3; do
  src="$(command -v "$t" 2>/dev/null)" || continue
  [ "$t" = grep ] || ln -sf "$src" "$P_NOGREP/$t"
done
run "$P_NOGREP" 'wf_parse "$P"; wf_require sed grep awk' P="$VALID"
check_eq "wf_require, grep missing, interactive: exit 0 (ask)" "0" "$RC"
res="$(json_check "wf_require" "$OUT")"
check_eq "wf_require: ask" "ask" "${res%%|*}"
check_has "wf_require: names the tool" "${res#*|}" "grep"
check_has "wf_require: names the install command" "${res#*|}" "restore the system directories (/usr/bin, /bin) on PATH"
check_has "wf_require: restart" "${res#*|}" "restart the session"
run "$P_NOGREP" 'wf_parse "$P"; wf_require sed grep awk' P="$VALID" WELLFORGE_UNATTENDED=1
check_eq "wf_require, unattended: exit 2" "2" "$RC"
check_has "wf_require, unattended: names the tool" "$ERR" "required tool not on PATH: grep"
run "$P_NOGREP" 'wf_parse "$P"; wf_require sed grep awk' P="$VALID" WELLFORGE_HOST=codex
check_eq "wf_require, codex: exit 2" "2" "$RC"
run "$P_NOGREP" 'wf_parse "$P"; wf_require grep sed' P="$VALID" WELLFORGE_ALLOW_DEGRADED=1
check_eq "wf_require, override: exit 0" "0" "$RC"
check_has "wf_require, override: warns" "$ERR" "WARNING: WELLFORGE_ALLOW_DEGRADED=1"
# two tools missing are both named
run "$P_NONE" 'wf_parse "$P"; wf_require jq python3' P="$VALID" WELLFORGE_UNATTENDED=1
check_has "wf_require: several missing tools are all named" "$ERR" "jq, python3"
# the ask text is still produced when tr itself is the missing tool
P_NOTR="$TMP/path-notr"; mkdir -p "$P_NOTR"
for t in $BASE_TOOLS jq; do
  src="$(command -v "$t" 2>/dev/null)" || continue
  [ "$t" = tr ] || ln -sf "$src" "$P_NOTR/$t"
done
run "$P_NOTR" 'wf_parse "$P"; wf_require tr' P="$VALID"
res="$(json_check "wf_require no tr" "$OUT")"
check_eq "wf_require, tr missing: still a valid ask" "ask" "${res%%|*}"
check_has "wf_require, tr missing: names tr" "${res#*|}" "tr"

# ── the library works under the system bash 3.2 too (the hooks run as #!/bin/bash) ──
if [ -x /bin/bash ]; then
  env -i PATH="$P_NONE" HOME="$TMP" /bin/bash -c "source '$LIB'; wf_parse '$VALID'; wf_degraded pre-bash-guard '$NOPARSER_MSG' 'brew install jq'" \
    >"$TMP/out" 2>"$TMP/err"
  rc=$?
  res="$(json_check "bash3.2" "$(cat "$TMP/out")")"
  check_eq "/bin/bash: ask JSON, exit 0" "ask 0" "${res%%|*} $rc"
fi

# ── sourcing has no side effects ───────────────────────────────────────────────
run "$P_JQ" 'echo done'
check_eq "source: prints nothing but the caller's output" "done" "$OUT"
check_eq "source: no stderr" "" "$ERR"

printf '\nguard-lib: %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
