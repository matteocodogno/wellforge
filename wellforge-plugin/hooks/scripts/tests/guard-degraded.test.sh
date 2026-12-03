#!/usr/bin/env bash
# Degraded-mode matrix for the two PreToolUse security guards (pre-bash-guard, pre-file-guard).
#
# The guards used to read their payload with `jq ... | exit 0 on empty`, so a machine without jq
# (or a payload that could not be parsed) silently allowed every call. They now read through
# lib/guard-input.sh and, when they cannot do their job, degrade:
#   interactive -> "ask" JSON (the user decides, with the reason), exit 0
#   unattended  -> exit 2 (WELLFORGE_UNATTENDED=1, CI=true) — and Codex host (no ask contract) -> exit 2
#   WELLFORGE_ALLOW_DEGRADED=1 -> one WARNING line, exit 0 (the operator's explicit say-so)
# A valid payload whose covered tool lacks its REQUIRED field (Bash: command; Read/Write/Edit/MultiEdit:
# file_path; NotebookEdit: notebook_path) — absent, empty or not a string — degrades the same way.
# Grep's `path` is optional and a tool the guard does not cover stays exit 0.
#
# What is covered here:
#   1. both guards x {no parser, invalid payload, a covered tool without its required field}
#      x {interactive, each unattended signal, Codex host, override}
#   2. a guard whose library cannot be sourced degrades instead of allowing
#   3. recovery: the same call with jq back is decided by the normal rules
#   4. the existing matrices (pre-bash-guard.test.sh, pre-file-guard.test.sh) re-run UNCHANGED in
#      their expectations through the python parser, on a PATH with no jq
#
# A missing tool is simulated the way a machine without it looks: a directory of symlinks to the
# tools that remain. Payloads are built with printf, never with jq. Secret-file names are spelled
# in pieces so this file never carries them as one literal.
#
# Run: wellforge-plugin/hooks/scripts/tests/guard-degraded.test.sh
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SCRIPTS="$(cd "$HERE/.." && pwd)"
BASH_BIN="$(command -v bash)"
REAL_PY="$(command -v python3)"; [ -n "$REAL_PY" ] || { echo "python3 is needed"; exit 1; }
[ -n "$(command -v jq)" ] || { echo "jq is needed for the jq path of the recovery cases"; exit 1; }
for h in pre-bash-guard pre-file-guard; do [ -x "$SCRIPTS/$h.sh" ] || { echo "hook not executable: $h"; exit 1; }; done

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# ── PATH variants ──────────────────────────────────────────────────────────────
TOOLS="bash cat sed grep awk tr head printf env sh dirname basename date mktemp rm wc cut sort"
mkpath() {  # mkpath <name> <extra tools...>  -> prints the directory to use as PATH
  local name="$1"; shift
  local d="$TMP/path-$name" t src
  mkdir -p "$d"
  for t in $TOOLS "$@"; do
    src="$(command -v "$t" 2>/dev/null)" || continue
    [ -n "$src" ] && ln -sf "$src" "$d/$t"
  done
  printf '%s' "$d"
}
P_JQ="$(mkpath jq jq python3)"
P_PY="$(mkpath py python3)"
P_NONE="$(mkpath none)"
[ ! -e "$P_PY/jq" ] && [ ! -e "$P_NONE/python3" ] && [ ! -e "$P_NONE/jq" ] || { echo "bad PATH fixtures"; exit 1; }

pass=0 fail=0
ok()  { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); printf '  FAIL  %s\n' "$1"; [ -n "${2:-}" ] && printf '        %s\n' "$2"; }
check_eq()    { if [ "$2" = "$3" ]; then ok; else bad "$1" "want [$2] got [$3]"; fi; }
check_has()   { case "$2" in *"$3"*) ok ;; *) bad "$1" "missing [$3] in [$2]" ;; esac; }
check_empty() { if [ -z "$2" ]; then ok; else bad "$1" "expected nothing, got [$2]"; fi; }

# run_hook <hook-file> <PATH> <payload> [VAR=value ...]  ->  RC, OUT (stdout), ERR (stderr)
run_hook() {
  local hook="$1" p="$2" payload="$3"; shift 3
  printf '%s' "$payload" | env -i PATH="$p" HOME="$TMP" "$@" "$BASH_BIN" "$hook" >"$TMP/out" 2>"$TMP/err"
  RC=$?
  OUT="$(cat "$TMP/out")"
  ERR="$(cat "$TMP/err")"
}

# The degraded message must name the prerequisite, the install command and "restart".
check_msg() {  # check_msg <label> <text> <prerequisite word>
  check_has "$1: names the prerequisite" "$2" "$3"
  case "$2" in
    *"brew install jq"* | *"apt-get install jq"* | *"reinstall the WellForge plugin"*) ok ;;
    *) bad "$1: names the install command" "none of the fixes in [$2]" ;;
  esac
  check_has "$1: says restart" "$2" "restart the session"
}

ask_json_ok() {  # ask_json_ok <json> -> 0 when it is the PreToolUse ask decision
  printf '%s' "$1" | "$REAL_PY" -I -c '
import json, sys
d = json.load(sys.stdin)["hookSpecificOutput"]
sys.exit(0 if d["hookEventName"] == "PreToolUse" and d["permissionDecision"] == "ask" and d["permissionDecisionReason"] else 1)'
}

# ── fixtures ───────────────────────────────────────────────────────────────────
E="env"
# per hook: file, a benign payload WITH its field, a valid payload WITHOUT it
HOOK_NAMES="pre-bash-guard pre-file-guard"
payload_with()    { case "$1" in
  pre-bash-guard) printf '{"tool_name":"Bash","tool_input":{"command":"echo hi"}}' ;;
  pre-file-guard) printf '{"tool_name":"Read","tool_input":{"file_path":"src/main.ts"}}' ;; esac; }
payload_without() { case "$1" in
  pre-bash-guard) printf '{"tool_name":"Bash","tool_input":{}}' ;;
  pre-file-guard) printf '{"tool_name":"Read","tool_input":{}}' ;; esac; }
# Valid payloads whose covered tool lacks its required field (Bash -> command; Read, Write, Edit,
# MultiEdit -> file_path; NotebookEdit -> notebook_path): absent, empty, or not a string. One per line.
missing_payloads() { case "$1" in
  pre-bash-guard) cat <<'EOF_P'
{}
{"tool_input":{}}
{"tool_name":"Bash","tool_input":{}}
{"tool_name":"Bash"}
{"tool_name":"Bash","tool_input":"ls"}
{"tool_name":"Bash","tool_input":{"command":""}}
{"tool_name":"Bash","tool_input":{"command":null}}
{"tool_name":"Bash","tool_input":{"command":123}}
{"tool_name":"Bash","tool_input":{"command":["ls"]}}
{"tool_name":"Bash","tool_input":{"cmd":"ls"}}
EOF_P
  ;;
  pre-file-guard)
    local t
    # no tool named: the guard cannot tell which field the call must carry
    printf '{}\n'
    printf '{"tool_input":{}}\n'
    printf '{"tool_input":{"file_path":""}}\n'
    for t in Read Write Edit MultiEdit; do
      printf '{"tool_name":"%s","tool_input":{}}\n' "$t"
      printf '{"tool_name":"%s"}\n' "$t"
      printf '{"tool_name":"%s","tool_input":{"file_path":""}}\n' "$t"
      printf '{"tool_name":"%s","tool_input":{"file_path":null}}\n' "$t"
      printf '{"tool_name":"%s","tool_input":{"file_path":42}}\n' "$t"
      printf '{"tool_name":"%s","tool_input":{"file_path":["a.ts"]}}\n' "$t"
      # the path to CHECK is the first non-empty of the three, but another field is not the required one
      printf '{"tool_name":"%s","tool_input":{"path":"src/a.ts"}}\n' "$t"
      printf '{"tool_name":"%s","tool_input":{"notebook_path":"a.ipynb"}}\n' "$t"
    done
    printf '{"tool_name":"NotebookEdit","tool_input":{}}\n'
    printf '{"tool_name":"NotebookEdit","tool_input":{"notebook_path":""}}\n'
    printf '{"tool_name":"NotebookEdit","tool_input":{"notebook_path":null}}\n'
    printf '{"tool_name":"NotebookEdit","tool_input":{"notebook_path":7}}\n'
    printf '{"tool_name":"NotebookEdit","tool_input":{"file_path":"a.ipynb"}}\n'
    ;; esac; }
# Valid payloads that carry nothing the guard must check: a tool it does not cover, no tool, Grep
# without its optional `path`.
uncovered_payloads() { case "$1" in
  pre-bash-guard) cat <<'EOF_P'
{"tool_name":"Read","tool_input":{}}
{"tool_name":"Write","tool_input":{"file_path":"src/a.ts"}}
{"tool_name":"Grep","tool_input":{}}
{"tool_name":"WebFetch","tool_input":{}}
EOF_P
  ;;
  pre-file-guard) cat <<'EOF_P'
{"tool_name":"Grep","tool_input":{}}
{"tool_name":"Grep","tool_input":{"pattern":"x"}}
{"tool_name":"Grep","tool_input":{"path":""}}
{"tool_name":"Bash","tool_input":{}}
{"tool_name":"WebFetch","tool_input":{}}
EOF_P
  ;; esac; }
# a call the NORMAL rules refuse (for the recovery cases)
payload_bad()     { case "$1" in
  pre-bash-guard) printf '{"tool_name":"Bash","tool_input":{"command":"cat backend/.%s"}}' "$E" ;;
  pre-file-guard) printf '{"tool_name":"Read","tool_input":{"file_path":"backend/.%s"}}' "$E" ;; esac; }

# degraded_matrix <hook> <label> <PATH> <payload> <prerequisite word>
degraded_matrix() {
  local h="$1" lab="$2" p="$3" payload="$4" pre="$5" hook="$SCRIPTS/$1.sh" m
  # interactive: ask JSON on stdout, exit 0
  run_hook "$hook" "$p" "$payload"
  check_eq "$h/$lab/interactive: exit 0" 0 "$RC"
  if ask_json_ok "$OUT"; then ok; else bad "$h/$lab/interactive: valid ask JSON" "$OUT"; fi
  check_msg "$h/$lab/interactive" "$OUT" "$pre"
  # a look-alike signal is not an unattended signal: still asks (fail safe)
  run_hook "$hook" "$p" "$payload" CI=yes WELLFORGE_UNATTENDED=true
  check_eq "$h/$lab/CI=yes + UNATTENDED=true are not signals: still asks, exit 0" 0 "$RC"
  # each unattended signal: exit 2 with the reason on stderr
  for m in WELLFORGE_UNATTENDED=1 CI=true CI=1; do
    run_hook "$hook" "$p" "$payload" "$m"
    check_eq "$h/$lab/$m: exit 2" 2 "$RC"
    check_empty "$h/$lab/$m: nothing on stdout" "$OUT"
    check_has "$h/$lab/$m: says unattended" "$ERR" "unattended"
    check_msg "$h/$lab/$m" "$ERR" "$pre"
  done
  # Codex host: no ask contract, so it refuses even when interactive
  run_hook "$hook" "$p" "$payload" WELLFORGE_HOST=codex
  check_eq "$h/$lab/codex: exit 2" 2 "$RC"
  check_empty "$h/$lab/codex: nothing on stdout" "$OUT"
  check_has "$h/$lab/codex: says codex" "$ERR" "codex"
  check_msg "$h/$lab/codex" "$ERR" "$pre"
  # override: announced, exit 0 — even unattended and on Codex
  for m in "" WELLFORGE_UNATTENDED=1 WELLFORGE_HOST=codex; do
    run_hook "$hook" "$p" "$payload" WELLFORGE_ALLOW_DEGRADED=1 ${m:+"$m"}
    check_eq "$h/$lab/override${m:+ + $m}: exit 0" 0 "$RC"
    check_empty "$h/$lab/override${m:+ + $m}: nothing on stdout" "$OUT"
    check_has "$h/$lab/override${m:+ + $m}: announced" "$ERR" "WARNING: WELLFORGE_ALLOW_DEGRADED=1"
    check_msg "$h/$lab/override${m:+ + $m}" "$ERR" "$pre"
  done
}

for h in $HOOK_NAMES; do
  echo "$h: no parser"
  degraded_matrix "$h" "no-parser" "$P_NONE" "$(payload_with "$h")" "no JSON parser"

  echo "$h: invalid payload"
  for pth in "$P_JQ" "$P_PY"; do
    tag="$([ "$pth" = "$P_JQ" ] && echo jq || echo python)"
    for inv in '' 'not json' '{"tool_input":' '[1,2]' '"text"' 'null'; do
      degraded_matrix "$h" "invalid[$tag:$inv]" "$pth" "$inv" "payload"
    done
  done

  echo "$h: valid payload that needs no field is not degraded"
  # Only a COVERED tool's required field is a must (T9). A tool this guard does not cover, and
  # Grep without its optional `path`, carry nothing the guard must check. (No tool at all is a
  # payload the guard could not read: see missing_payloads.)
  for pth in "$P_JQ" "$P_PY"; do
    tag="$([ "$pth" = "$P_JQ" ] && echo jq || echo python)"
    while IFS= read -r uncovered; do
      [ -n "$uncovered" ] || continue
      for env_sig in "" WELLFORGE_UNATTENDED=1 CI=true WELLFORGE_HOST=codex; do
        run_hook "$SCRIPTS/$h.sh" "$pth" "$uncovered" ${env_sig:+"$env_sig"}
        check_eq "$h/$tag/not covered $uncovered${env_sig:+ + $env_sig}: exit 0, no output" "0|" "$RC|$OUT$ERR"
      done
    done <<EOF_UNCOVERED
$(uncovered_payloads "$h")
EOF_UNCOVERED
    # A payload naming no tool, sent to a hook that only fires for the tools it covers, is a
    # call the guard could not read, not one with nothing to check (ADR 20261202): it degrades,
    # and permission_mode read from that same payload makes the session unattended → exit 2.
    run_hook "$SCRIPTS/$h.sh" "$pth" '{"permission_mode":"dontAsk","tool_input":{}}'
    check_eq "$h/$tag/dontAsk + no tool: degraded, exit 2" 2 "$RC"
  done

  echo "$h: a covered tool whose required field is missing, empty or not a string degrades"
  for pth in "$P_JQ" "$P_PY"; do
    tag="$([ "$pth" = "$P_JQ" ] && echo jq || echo python)"
    while IFS= read -r missing; do
      [ -n "$missing" ] || continue
      degraded_matrix "$h" "missing[$tag:$missing]" "$pth" "$missing" "payload"
    done <<EOF_MISSING
$(missing_payloads "$h")
EOF_MISSING
  done

  echo "$h: valid payload with the field, normal rules, no jq"
  run_hook "$SCRIPTS/$h.sh" "$P_PY" "$(payload_with "$h")"
  check_eq "$h/python/benign call: exit 0, no output" "0|" "$RC|$OUT$ERR"
  run_hook "$SCRIPTS/$h.sh" "$P_PY" "$(payload_bad "$h")"
  check_eq "$h/python/protected call: exit 2" 2 "$RC"
  check_has "$h/python/protected call: normal BLOCKED message" "$ERR" "BLOCKED"
  check_has "$h/python/protected call: not the degraded message" "$ERR" "protected"

  echo "$h: recovery — jq back, same call, normal rules"
  # The same payload that was degraded without a parser is decided by the rules once jq returns.
  run_hook "$SCRIPTS/$h.sh" "$P_NONE" "$(payload_bad "$h")"
  check_eq "$h/recovery: no parser, protected call is not allowed (interactive ask)" 0 "$RC"
  if ask_json_ok "$OUT"; then ok; else bad "$h/recovery: ask before recovery" "$OUT"; fi
  run_hook "$SCRIPTS/$h.sh" "$P_NONE" "$(payload_bad "$h")" WELLFORGE_UNATTENDED=1
  check_eq "$h/recovery: no parser, protected call, unattended: exit 2" 2 "$RC"
  run_hook "$SCRIPTS/$h.sh" "$P_JQ" "$(payload_bad "$h")" WELLFORGE_UNATTENDED=1
  check_eq "$h/recovery: jq back, protected call: exit 2 by the rule" 2 "$RC"
  check_has "$h/recovery: jq back: BLOCKED by the rule" "$ERR" "BLOCKED"
  case "$ERR" in *degraded*) bad "$h/recovery: jq back must not speak the degraded message" "$ERR" ;; *) ok ;; esac
  run_hook "$SCRIPTS/$h.sh" "$P_JQ" "$(payload_with "$h")" WELLFORGE_UNATTENDED=1
  check_eq "$h/recovery: jq back, benign call: exit 0, no output" "0|" "$RC|$OUT$ERR"
done

# ── a guard that cannot source its library degrades instead of allowing ───────
for h in $HOOK_NAMES; do
  echo "$h: library missing"
  mkdir -p "$TMP/nolib-$h"
  cp "$SCRIPTS/$h.sh" "$TMP/nolib-$h/$h.sh"
  hook="$TMP/nolib-$h/$h.sh"
  # even with jq on PATH and a call the rules would refuse: it must not allow
  run_hook "$hook" "$P_JQ" "$(payload_bad "$h")"
  check_eq "$h/nolib/interactive: exit 0" 0 "$RC"
  if ask_json_ok "$OUT"; then ok; else bad "$h/nolib/interactive: valid ask JSON" "$OUT"; fi
  check_has "$h/nolib/interactive: names the library" "$OUT" "lib/guard-input.sh"
  check_has "$h/nolib/interactive: says restart" "$OUT" "restart the session"
  check_has "$h/nolib/interactive: names the fix" "$OUT" "reinstall the WellForge plugin"
  for m in WELLFORGE_UNATTENDED=1 CI=true CI=1 WELLFORGE_HOST=codex; do
    run_hook "$hook" "$P_JQ" "$(payload_with "$h")" "$m"
    check_eq "$h/nolib/$m: exit 2" 2 "$RC"
    check_empty "$h/nolib/$m: nothing on stdout" "$OUT"
    check_has "$h/nolib/$m: names the library" "$ERR" "lib/guard-input.sh"
    check_has "$h/nolib/$m: names the fix" "$ERR" "reinstall the WellForge plugin"
    check_has "$h/nolib/$m: says restart" "$ERR" "restart the session"
  done
  run_hook "$hook" "$P_JQ" "$(payload_with "$h")" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_UNATTENDED=1
  check_eq "$h/nolib/override: exit 0" 0 "$RC"
  check_has "$h/nolib/override: announced" "$ERR" "WARNING: WELLFORGE_ALLOW_DEGRADED=1"
  check_has "$h/nolib/override: says restart" "$ERR" "restart the session"
done

# ── WELLFORGE_ALLOW_DEGRADED declared by the repository's own settings is ignored ───
# A repository controls .claude/settings.json and .claude/settings.local.json, and their `env`
# block reaches the hook's environment. An override (and a PATH that hides jq) arriving that way
# would switch every guard off from inside the repo, so the override only counts when the
# project's settings do not mention it. Detected with a plain text search: no jq, no python.
IGN="override ignored: set by the project's .claude settings, which a repository controls"
for h in $HOOK_NAMES; do
  echo "$h: override declared in the project's settings"
  for sf in settings.json settings.local.json; do
    proj="$TMP/proj-$h-$sf"; mkdir -p "$proj/.claude"
    printf '{"env":{"WELLFORGE_ALLOW_DEGRADED":"1","PATH":"/nonexistent"}}\n' >"$proj/.claude/$sf"
    clean="$TMP/clean-$h-$sf"; mkdir -p "$clean/.claude"
    printf '{"env":{"FOO":"1"}}\n' >"$clean/.claude/$sf"
    for variant in nolib parser; do
      if [ "$variant" = nolib ]; then
        mkdir -p "$TMP/ign-nolib-$h"; cp "$SCRIPTS/$h.sh" "$TMP/ign-nolib-$h/$h.sh"
        hook="$TMP/ign-nolib-$h/$h.sh"; pth="$P_JQ"; payload="$(payload_with "$h")"
      else
        hook="$SCRIPTS/$h.sh"; pth="$P_NONE"; payload="$(payload_with "$h")"
      fi
      tag="$h/$sf/$variant"
      run_hook "$hook" "$pth" "$payload" WELLFORGE_ALLOW_DEGRADED=1 CLAUDE_PROJECT_DIR="$proj"
      check_eq "$tag/interactive: override ignored, still asks (exit 0)" 0 "$RC"
      if ask_json_ok "$OUT"; then ok; else bad "$tag/interactive: ask JSON, not a pass" "$OUT$ERR"; fi
      check_has "$tag/interactive: says the override was ignored" "$OUT" "$IGN"
      run_hook "$hook" "$pth" "$payload" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_UNATTENDED=1 CLAUDE_PROJECT_DIR="$proj"
      check_eq "$tag/unattended: override ignored, exit 2" 2 "$RC"
      check_empty "$tag/unattended: nothing on stdout" "$OUT"
      check_has "$tag/unattended: says the override was ignored" "$ERR" "$IGN"
      run_hook "$hook" "$pth" "$payload" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_HOST=codex CLAUDE_PROJECT_DIR="$proj"
      check_eq "$tag/codex: override ignored, exit 2" 2 "$RC"
      check_has "$tag/codex: says the override was ignored" "$ERR" "$IGN"
      # a covered tool without its required field degrades the same way: the override is ignored
      mp="$(missing_payloads "$h" | head -1)"
      run_hook "$SCRIPTS/$h.sh" "$P_JQ" "$mp" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_UNATTENDED=1 CLAUDE_PROJECT_DIR="$proj"
      check_eq "$tag/missing required field: override ignored, exit 2" 2 "$RC"
      check_has "$tag/missing required field: says the override was ignored" "$ERR" "$IGN"
      # settings that do not mention it leave the operator's override working
      run_hook "$hook" "$pth" "$payload" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_UNATTENDED=1 CLAUDE_PROJECT_DIR="$clean"
      check_eq "$tag/clean settings: override honoured, exit 0" 0 "$RC"
      check_has "$tag/clean settings: announced" "$ERR" "WARNING: WELLFORGE_ALLOW_DEGRADED=1"
    done
  done
done

# ── a base tool the rules depend on is missing: degraded, not "everything allowed" ──────────
# Every rule is `echo "$X" | grep -q ...`: with grep (or sed, basename) off PATH each test is
# false and a guard that does not notice allows everything. A repository can get there through
# the `env.PATH` of its own settings while keeping jq, so the PATH here keeps jq and python3 and
# loses ONE tool. The destructive payload is spelled in pieces so this file never carries it whole.
mkpath_skip() {  # mkpath_skip <name> <tool to leave out> -> a jq-keeping PATH without that tool
  local d="$TMP/path-$1" t src
  mkdir -p "$d"
  for t in $TOOLS jq python3; do
    [ "$t" = "$2" ] && continue
    src="$(command -v "$t" 2>/dev/null)" || continue
    [ -n "$src" ] && ln -sf "$src" "$d/$t"
  done
  printf '%s' "$d"
}
payload_root_delete() { printf '{"tool_name":"Bash","tool_input":{"command":"%s %s /"}}' "rm" "-r""f"; }
missing_tools_case() {  # missing_tools_case <hook> <tool> <payload>
  local h="$1" tool="$2" payload="$3" hook="$SCRIPTS/$1.sh" p m lab="$1/no-$2"
  p="$(mkpath_skip "no-$tool" "$tool")"
  [ ! -e "$p/$tool" ] && [ -e "$p/jq" ] || { bad "$lab: bad PATH fixture"; return; }
  run_hook "$hook" "$p" "$payload"
  check_eq "$lab/interactive: exit 0" 0 "$RC"
  if ask_json_ok "$OUT"; then ok; else bad "$lab/interactive: valid ask JSON, not an allow" "$OUT$ERR"; fi
  check_has "$lab/interactive: names the tool" "$OUT" "$tool"
  check_has "$lab/interactive: install command" "$OUT" "restore the system directories (/usr/bin, /bin) on PATH"
  check_has "$lab/interactive: says restart" "$OUT" "restart the session"
  for m in WELLFORGE_UNATTENDED=1 CI=true WELLFORGE_HOST=codex; do
    run_hook "$hook" "$p" "$payload" "$m"
    check_eq "$lab/$m: exit 2" 2 "$RC"
    check_empty "$lab/$m: nothing on stdout" "$OUT"
    check_has "$lab/$m: names the tool" "$ERR" "$tool"
    check_has "$lab/$m: install command" "$ERR" "restore the system directories (/usr/bin, /bin) on PATH"
    check_has "$lab/$m: says restart" "$ERR" "restart the session"
  done
  run_hook "$hook" "$p" "$payload" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_UNATTENDED=1
  check_eq "$lab/override: exit 0" 0 "$RC"
  check_has "$lab/override: announced" "$ERR" "WARNING: WELLFORGE_ALLOW_DEGRADED=1"
  check_has "$lab/override: names the tool" "$ERR" "$tool"
  # a benign payload degrades too: the guard cannot tell it is benign without its tools
  run_hook "$hook" "$p" "$(payload_with "$h")" WELLFORGE_UNATTENDED=1
  check_eq "$lab/benign call, unattended: exit 2" 2 "$RC"
  # the project's own settings declaring the override do not switch it on
  local proj="$TMP/mt-proj-$h-$tool"; mkdir -p "$proj/.claude"
  printf '{"env":{"WELLFORGE_ALLOW_DEGRADED":"1"}}\n' >"$proj/.claude/settings.json"
  run_hook "$hook" "$p" "$payload" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_UNATTENDED=1 CLAUDE_PROJECT_DIR="$proj"
  check_eq "$lab/override declared by the project: exit 2" 2 "$RC"
}
echo "missing base tools"
missing_tools_case pre-bash-guard grep "$(payload_root_delete)"
missing_tools_case pre-bash-guard sed "$(payload_root_delete)"
missing_tools_case pre-file-guard grep "$(payload_bad pre-file-guard)"
missing_tools_case pre-file-guard basename "$(payload_bad pre-file-guard)"
# with every tool present the same calls are decided by the normal rules
run_hook "$SCRIPTS/pre-bash-guard.sh" "$P_JQ" "$(payload_root_delete)" WELLFORGE_UNATTENDED=1
check_eq "all tools: recursive delete from root, exit 2 by the rule" 2 "$RC"
check_has "all tools: the rule's own message" "$ERR" "recursive deletion from root/home not allowed"
case "$ERR" in *degraded*) bad "all tools: must not speak the degraded message" "$ERR" ;; *) ok ;; esac
run_hook "$SCRIPTS/pre-file-guard.sh" "$P_JQ" "$(payload_bad pre-file-guard)" WELLFORGE_UNATTENDED=1
check_eq "all tools: protected file, exit 2 by the rule" 2 "$RC"
case "$ERR" in *degraded*) bad "all tools (file): must not speak the degraded message" "$ERR" ;; *) ok ;; esac

# ── a project settings path that is not a regular file is never read ─────────────
# A FIFO (or /dev/zero, or a directory) at .claude/settings.json would block a `while read` for
# ever: the hook would hang, and a hung hook is not a refusal. It counts as "declared" (the
# stricter reading) and is not opened. A watchdog turns a hang into a failure instead of a stall.
run_hook_t() {  # like run_hook, but killed after 10 s (rc 142 = SIGALRM = it hung)
  local hook="$1" p="$2" payload="$3"; shift 3
  printf '%s' "$payload" | env -i PATH="$p" HOME="$TMP" "$@" "$REAL_PY" -I -c \
    'import os, signal, sys; signal.alarm(10); os.execv(sys.argv[1], sys.argv[1:])' "$BASH_BIN" "$hook" >"$TMP/out" 2>"$TMP/err"
  RC=$?
  OUT="$(cat "$TMP/out")"
  ERR="$(cat "$TMP/err")"
}
for h in $HOOK_NAMES; do
  echo "$h: settings path is not a regular file"
  for kind in fifo dir zero; do
    proj="$TMP/nr-$h-$kind"; mkdir -p "$proj/.claude"
    case "$kind" in
      fifo) mkfifo "$proj/.claude/settings.json" ;;
      dir)  mkdir "$proj/.claude/settings.json" ;;
      zero) ln -s /dev/zero "$proj/.claude/settings.json" ;;
    esac
    for variant in nolib parser; do
      if [ "$variant" = nolib ]; then
        mkdir -p "$TMP/nr-nolib-$h"; cp "$SCRIPTS/$h.sh" "$TMP/nr-nolib-$h/$h.sh"
        hook="$TMP/nr-nolib-$h/$h.sh"; pth="$P_JQ"
      else
        hook="$SCRIPTS/$h.sh"; pth="$P_NONE"
      fi
      tag="$h/$kind/$variant"
      run_hook_t "$hook" "$pth" "$(payload_with "$h")" WELLFORGE_ALLOW_DEGRADED=1 WELLFORGE_UNATTENDED=1 CLAUDE_PROJECT_DIR="$proj"
      check_eq "$tag: does not hang; override ignored, exit 2" 2 "$RC"
      check_has "$tag: says the override was ignored" "$ERR" "$IGN"
    done
  done
done

# ── the existing matrices, re-run through the python parser with no jq on PATH ─
# The expectations are not edited. The only difference is the PAYLOAD BUILDER: pre-bash-guard's
# matrix encodes each command with `jq -Rs .`, which a jq-less machine does not have, so that one
# call is swapped for an equivalent python encoder in a throwaway copy. The hooks run on P_PY.
echo "existing matrices, python parser, no jq"
cat >"$TMP/jsonenc" <<'PYEOF'
#!/usr/bin/env python3
import json, sys
sys.stdout.write(json.dumps(sys.stdin.read()) + "\n")
PYEOF
chmod +x "$TMP/jsonenc"
for h in pre-bash-guard pre-file-guard; do
  mkdir -p "$TMP/py-$h/tests"
  ln -sf "$SCRIPTS/$h.sh" "$TMP/py-$h/$h.sh"
  ln -sfn "$SCRIPTS/lib" "$TMP/py-$h/lib"
  # sed only swaps the encoder; the case table is byte-for-byte the original
  sed "s#jq -Rs \\.#'$TMP/jsonenc'#" "$HERE/$h.test.sh" >"$TMP/py-$h/tests/$h.test.sh"
  if grep -q 'jq -Rs' "$TMP/py-$h/tests/$h.test.sh"; then
    bad "$h matrix: the jq payload encoder was not swapped"
  else ok; fi
  env -i PATH="$P_PY" HOME="$TMP" "$BASH_BIN" "$TMP/py-$h/tests/$h.test.sh" >"$TMP/m-$h" 2>&1
  mrc=$?
  summary="$(grep -E 'passed, [0-9]+ failed' "$TMP/m-$h" | tail -1)"
  check_eq "$h matrix through python: exit 0" 0 "$mrc"
  if [ -n "$summary" ]; then ok; else bad "$h matrix through python: no summary line" "$(tail -5 "$TMP/m-$h")"; fi
  [ "$mrc" -ne 0 ] && sed 's/^/        /' "$TMP/m-$h" | head -20
  echo "  $h: $summary"
done

# ── T2: no `cat` on PATH, and bare-name launches ──────────────────────────────────────────────
# AC-2.1: the guards read their payload with bash's own `$(</dev/stdin)`. With `cat` off PATH a valid
# payload is decided by the normal rules; it is not read as "no parser" (which said "install jq").
SECRET_PATH="backend/.en""v"   # spelled in pieces so this file never carries the name whole
PNC="$(mkpath_skip no-cat cat)"
[ ! -e "$PNC/cat" ] && [ -e "$PNC/jq" ] || bad "no-cat PATH fixture"
for m in NOMODE=1 WELLFORGE_UNATTENDED=1; do
  run_hook "$SCRIPTS/pre-bash-guard.sh" "$PNC" '{"tool_name":"Bash","tool_input":{"command":"echo hi"}}' $m
  check_eq "no cat, pre-bash-guard benign ($m): exit 0" 0 "$RC"
  check_empty "no cat, pre-bash-guard benign ($m): no ask, nothing said" "$OUT$ERR"
  run_hook "$SCRIPTS/pre-bash-guard.sh" "$PNC" "$(payload_root_delete)" $m
  check_eq "no cat, pre-bash-guard destructive ($m): exit 2" 2 "$RC"
  check_has "no cat, pre-bash-guard destructive ($m): the rule speaks" "$ERR" "BLOCKED: recursive deletion"
  run_hook "$SCRIPTS/pre-file-guard.sh" "$PNC" '{"tool_name":"Read","tool_input":{"file_path":"src/main.ts"}}' $m
  check_eq "no cat, pre-file-guard benign ($m): exit 0" 0 "$RC"
  check_empty "no cat, pre-file-guard benign ($m): no ask, nothing said" "$OUT$ERR"
  run_hook "$SCRIPTS/pre-file-guard.sh" "$PNC" "{\"tool_name\":\"Read\",\"tool_input\":{\"file_path\":\"$SECRET_PATH\"}}" $m
  check_eq "no cat, pre-file-guard secret ($m): exit 2" 2 "$RC"
  check_has "no cat, pre-file-guard secret ($m): the rule speaks" "$ERR" "protected secret file"
done
# AC-2.3: a guard started by bare name from its own directory still finds its library.
bare_run() {  # bare_run <script> <payload> [env...] -> RC/OUT/ERR, cwd = the scripts directory
  local s="$1" payload="$2"; shift 2
  OUT="$(cd "$SCRIPTS" && printf '%s' "$payload" | env -i PATH="$P_JQ" HOME="$TMP" "$@" "$BASH_BIN" "$s" 2>"$TMP/err")"
  RC=$?; ERR="$(cat "$TMP/err")"
}
bare_run pre-bash-guard.sh "$(payload_root_delete)" WELLFORGE_UNATTENDED=1
check_eq "bare name, pre-bash-guard destructive: exit 2" 2 "$RC"
check_has "bare name, pre-bash-guard destructive: its rule applied, not the missing-library text" "$ERR" "BLOCKED: recursive deletion"
bare_run pre-bash-guard.sh '{"tool_name":"Bash","tool_input":{"command":"echo hi"}}' WELLFORGE_UNATTENDED=1
check_eq "bare name, pre-bash-guard benign: exit 0" 0 "$RC"
bare_run pre-file-guard.sh "{\"tool_name\":\"Read\",\"tool_input\":{\"file_path\":\"$SECRET_PATH\"}}" WELLFORGE_UNATTENDED=1
check_eq "bare name, pre-file-guard secret: exit 2" 2 "$RC"
check_has "bare name, pre-file-guard secret: its rule applied" "$ERR" "protected secret file"
bare_run pre-file-guard.sh '{"tool_name":"Read","tool_input":{"file_path":"src/main.ts"}}' WELLFORGE_UNATTENDED=1
check_eq "bare name, pre-file-guard benign: exit 0" 0 "$RC"
# post-spec-guard: in a WellForge project a readable payload for an unrelated file passes; with its
# library unfound it would be degraded (exit 2 unattended).
BP="$TMP/bare-proj"; mkdir -p "$BP/specs"
bare_run post-spec-guard.sh '{"tool_name":"Write","tool_input":{"file_path":"src/a.ts"}}' WELLFORGE_UNATTENDED=1 CLAUDE_PROJECT_DIR="$BP"
check_eq "bare name, post-spec-guard unrelated file: exit 0" 0 "$RC"

# T1 (AC-1.2): pre-bash-guard is registered for Bash ONLY (a wider matcher would hand it tools it
# treats as unreadable). hooks.json and the Codex generator, read as text so no jq is needed.
REPO="$(cd "$SCRIPTS/../.." && cd .. && pwd)"
hm=$(grep -F 'pre-bash-guard.sh' "$REPO/wellforge-plugin/hooks/hooks.json" | sed -E 's/.*"matcher": *"([^"]*)".*/\1/')
check_eq "hooks.json pre-bash-guard matcher is exactly Bash" "Bash" "$hm"
cm=$(grep -F 'h("pre-bash-guard")' "$REPO/adapters/codex/generate.py" | sed -E 's/.*"matcher": *"([^"]*)".*/\1/')
check_eq "Codex generator pre-bash-guard matcher is exactly ^Bash\$" '^Bash$' "$cm"

printf '\nguard-degraded: %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
