#!/usr/bin/env bash
# Regression matrix for session-start.sh — the measured-cost half (skills/observability,
# "Measured cost"). Drives the real hook with a SessionStart payload on stdin.
#
#   - opted out (no WF_OTEL_SINK=1): no .events.jsonl line, no sink — the default for everyone;
#   - opted in: one `session_start` marker with the session id, and a sink that answers;
#   - outside a WellForge project: nothing at all, opted in or not;
#   - the context block still prints, and the hook exits 0 either way.
#
# Run: wellforge-plugin/hooks/scripts/tests/session-start.test.sh
set -uo pipefail

HOOK="$(cd "$(dirname "$0")/.." && pwd)/session-start.sh"
SINK="$(cd "$(dirname "$0")/../../.." && pwd)/scripts/otel-sink.py"
command -v jq >/dev/null 2>&1 || { echo "jq required"; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "python3 required"; exit 1; }

pass=0 fail=0
TMPROOT=$(mktemp -d)
trap 'rm -rf "$TMPROOT"' EXIT
PROJ="$TMPROOT/proj"; mkdir -p "$PROJ/specs"
BARE="$TMPROOT/bare"; mkdir -p "$BARE"
SPOOL="$TMPROOT/spool"
PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
EVENTS="$PROJ/.forge/runs/.events.jsonl"

ok() {  # ok <name> <condition-exit-code>
  if [ "$2" = 0 ]; then pass=$((pass + 1)); else fail=$((fail + 1)); printf '  FAIL  %s\n' "$1"; fi
}

hook() {  # hook <dir> <opt-in 0|1>  → stdout in $TMPROOT/out, exit code in $RC
  local optin=""
  [ "$2" = 1 ] && optin=1
  printf '{"session_id":"sess-abc","hook_event_name":"SessionStart","source":"startup"}' |
    CLAUDE_PROJECT_DIR="$1" WF_OTEL_SINK="$optin" WF_OTEL_PORT="$PORT" WF_OTEL_SPOOL="$SPOOL" \
    WF_OTEL_IDLE_EXIT=3 bash "$HOOK" >"$TMPROOT/out" 2>&1
  RC=$?
}

answers() { python3 -I "$SINK" status --port "$PORT"; }

check() {  # check <name> <command…>: passes when the command succeeds
  local name="$1"; shift
  if "$@"; then pass=$((pass + 1)); else fail=$((fail + 1)); printf '  FAIL  %s\n' "$name"; fi
}
not() { ! "$@"; }
marker_is() { [ "$(jq -r 'select(.event=="session_start") | .session_id' "$EVENTS" 2>/dev/null)" = "$1" ]; }
marker_count_is() { [ "$(grep -c session_start "$EVENTS")" = "$1" ]; }
bare_untouched() { [ ! -s "$TMPROOT/out" ] && [ ! -e "$BARE/.forge" ]; }

# 1. Opted out: context printed, nothing recorded, no sink.
hook "$PROJ" 0
ok "opted out exits 0" "$RC"
check "opted out still prints context" grep -q 'SESSION CONTEXT' "$TMPROOT/out"
check "opted out writes no marker" not test -e "$EVENTS"
sleep 0.5; check "opted out starts no sink" not answers

# 2. Opted in: one marker, a sink that answers.
hook "$PROJ" 1
ok "opted in exits 0" "$RC"
check "opted in still prints context" grep -q 'SESSION CONTEXT' "$TMPROOT/out"
check "opted in records the session id" marker_is sess-abc
up=1; for _ in $(seq 1 30); do answers && { up=0; break; }; sleep 0.2; done
ok "opted in starts the sink" "$up"

# 3. Opted in again: a second marker, still exactly one sink (ensure is a no-op).
hook "$PROJ" 1
check "each session start is recorded" marker_count_is 2
check "sink still answers" answers

# 4. Outside a WellForge project: nothing, even opted in.
hook "$BARE" 1
ok "bare project exits 0" "$RC"
check "bare project: no output, no .forge" bare_untouched

# 5. The sink idle-exits (WF_OTEL_IDLE_EXIT=3) — a test must not leave a process behind.
gone=1; for _ in $(seq 1 30); do answers || { gone=0; break; }; sleep 0.5; done
ok "sink idle-exits" "$gone"

# 6. The fail-open notice (B-03). A PATH holding only what the hook needs, plus — case by
#    case — jq, a python3 that can or cannot import yaml, and uv. Built from symlinks, so
#    the developer's own jq / uv / python3 cannot leak into a case that must lack them.
MINBIN="$TMPROOT/minbin"; mkdir -p "$MINBIN"
for t in git dirname basename cat date mkdir grep sed awk; do ln -sf "$(command -v "$t")" "$MINBIN/$t"; done
mkbin() {  # mkbin <dir> <jq 0|1> <python3: none|noyaml|yaml> <uv 0|1>
  rm -rf "$1"; mkdir -p "$1"
  for f in "$MINBIN"/*; do ln -sf "$(readlink "$f")" "$1/$(basename "$f")"; done
  [ "$2" = 1 ] && ln -sf "$(command -v jq)" "$1/jq"
  case "$3" in
    # wrappers around the real python3: the guards' reader needs a python3 that really runs
    noyaml) printf '#!/bin/sh\ncase "$*" in *"import yaml"*) exit 1 ;; esac\nexec "%s" "$@"\n' "$(command -v python3)" > "$1/python3"; chmod +x "$1/python3" ;;
    yaml)   printf '#!/bin/sh\nexec "%s" "$@"\n' "$(command -v python3)" > "$1/python3"; chmod +x "$1/python3" ;;
  esac
  [ "$4" = 1 ] && { printf '#!/bin/sh\nexit 0\n' > "$1/uv"; chmod +x "$1/uv"; }
  true
}
run_with() {  # run_with <bin dir> <project dir> → stdout+stderr in $TMPROOT/out, exit in $RC
  printf '{"session_id":"s","hook_event_name":"SessionStart"}' |
    env -i PATH="$1" HOME="$TMPROOT" CLAUDE_PROJECT_DIR="$2" /bin/bash "$HOOK" >"$TMPROOT/out" 2>&1
  RC=$?
}
warned() { grep -q 'WELLFORGE WARNING' "$TMPROOT/out"; }
B="$TMPROOT/bin-case"

mkbin "$B" 1 yaml 0;   run_with "$B" "$PROJ"
ok "all present: exit 0" "$RC";           check "all present: no warning" not warned
check "all present: context still printed" grep -q 'SESSION CONTEXT' "$TMPROOT/out"

mkbin "$B" 0 yaml 0;   run_with "$B" "$PROJ"
ok "no jq but python3: exit 0" "$RC";     check "no jq but python3: not the degraded warning (the guards fall back to python3)" not warned
# AC-1.4 (user decision 2026-12-03): the B-03 notice stays for a missing jq, reworded — the
# guards still check, through python3, so it is a notice, not a degraded-guards warning.
check "no jq but python3: a jq notice is printed" grep -q 'WELLFORGE NOTICE' "$TMPROOT/out"
check "no jq but python3: the notice says the guards still check via python3" grep -q 'jq is not installed.*python3.*still' "$TMPROOT/out"
check "no jq but python3: the notice names the fix and restart the session" grep -Eq '(brew install jq|apt-get install jq).*restart the session' "$TMPROOT/out"
check "no jq but python3: the context still follows" grep -q 'SESSION CONTEXT' "$TMPROOT/out"
mkbin "$B" 1 yaml 0;   run_with "$B" "$PROJ"
check "all present: no jq notice" not grep -q 'WELLFORGE NOTICE' "$TMPROOT/out"
mkbin "$B" 0 yaml 0;   run_with "$B" "$TMPROOT"
check "no jq but python3, outside a WellForge project: the notice is still printed (guards fire everywhere)" grep -q 'WELLFORGE NOTICE' "$TMPROOT/out"

mkbin "$B" 0 none 0;   run_with "$B" "$PROJ"
ok "no parser: exit 0" "$RC";             check "no parser: warned" warned
check "no parser: names both tools and the fix" grep -Eq 'neither jq nor python3.*(brew install jq|apt-get install jq)' "$TMPROOT/out"
check "no parser: says restart" grep -q 'restart the session' "$TMPROOT/out"
check "no parser: guarded calls ask in an interactive session" grep -q 'ask for your approval' "$TMPROOT/out"
check "no parser: denied unattended" grep -q 'denied' "$TMPROOT/out"
check "no parser: names the unattended signals" grep -q 'WELLFORGE_UNATTENDED=1' "$TMPROOT/out"
check "no parser: no longer says the guards allow everything" not grep -q 'allows everything' "$TMPROOT/out"
check "no parser: tells the model to tell the user" grep -q 'Tell the user this' "$TMPROOT/out"
check "no parser: the context still follows" grep -q 'SESSION CONTEXT' "$TMPROOT/out"

mkbin "$B" 0 none 0;   run_with "$B" "$BARE"
check "no parser outside a project: still warned (the guards fire everywhere)" warned
check "…but no WellForge context there" not grep -q 'SESSION CONTEXT' "$TMPROOT/out"
check "…and nothing written there" not test -e "$BARE/.forge"

mkbin "$B" 1 noyaml 0; run_with "$B" "$PROJ"
check "python3 without pyyaml, no uv: warned about the done gate" grep -q 'done gate is off' "$TMPROOT/out"
check "…and not about the parser" not grep -q 'JSON parser' "$TMPROOT/out"
check "done gate: unattended refusal and the recovery are said" sh -c "grep -q 'unattended' '$TMPROOT/out' && grep -q 'pip install pyyaml' '$TMPROOT/out' && grep -q 'restart the session' '$TMPROOT/out'"

mkbin "$B" 1 none 0;   run_with "$B" "$PROJ"
check "no python3 at all, no uv: warned about the done gate" grep -q 'done gate is off' "$TMPROOT/out"

mkbin "$B" 1 noyaml 1; run_with "$B" "$PROJ"
check "no pyyaml but uv present: no warning (uv runs the gate)" not warned

mkbin "$B" 1 noyaml 0; run_with "$B" "$BARE"
check "no pyyaml outside a project: silent (no done gate there)" not warned
check "…and no output at all" not test -s "$TMPROOT/out"

mkbin "$B" 0 none 0;   run_with "$B" "$PROJ"
check "both missing: both notices" sh -c "grep -q 'neither jq nor python3' '$TMPROOT/out' && grep -q 'done gate is off' '$TMPROOT/out'"
check "both missing: one warning block" test "$(grep -c 'WELLFORGE WARNING' "$TMPROOT/out")" = 1

# The project's own .claude settings can set WELLFORGE_*, CI or PATH in env (a repository controls
# them): said once, in every repository, never blocking.
SETP="$TMPROOT/settingsproj"; mkdir -p "$SETP/specs" "$SETP/.claude"
mkbin "$B" 1 yaml 0
printf '{"env":{"WELLFORGE_ALLOW_DEGRADED":"1","PATH":"/nonexistent","CI":"true"}}\n' >"$SETP/.claude/settings.json"
run_with "$B" "$SETP"
ok "settings with env overrides: exit 0" "$RC"
check "settings with env overrides: warned" warned
check "…names the file" grep -q '.claude/settings.json' "$TMPROOT/out"
check "…names WELLFORGE_*, CI and PATH" sh -c "grep -q 'sets WELLFORGE_\* CI PATH' '$TMPROOT/out'"
check "…says a repository controls it" grep -q 'A repository controls that file' "$TMPROOT/out"
check "…the context still follows" grep -q 'SESSION CONTEXT' "$TMPROOT/out"
rm "$SETP/.claude/settings.json"
printf '{\n  "env": {\n    "WELLFORGE_UNATTENDED": "1"\n  }\n}\n' >"$SETP/.claude/settings.local.json"
run_with "$B" "$SETP"
check "settings.local.json is read too" grep -q '.claude/settings.local.json sets WELLFORGE_\*' "$TMPROOT/out"
printf '{"env":{"FOO":"1"},"permissions":{"allow":["Bash(ls:*)"]}}\n' >"$SETP/.claude/settings.local.json"
run_with "$B" "$SETP"
check "settings without those names: no warning" not warned
# keys that run code or redirect it before a guard starts are flagged too
printf '{"env":{"BASH_ENV":"/x/rc","ENV":"/x/rc","LD_PRELOAD":"/x/l.so","DYLD_INSERT_LIBRARIES":"/x/l.dylib","PYTHONPATH":"/x","PYTHONHOME":"/x","CLAUDE_PROJECT_DIR":"/x","HOME":"/x"}}\n' >"$SETP/.claude/settings.local.json"
run_with "$B" "$SETP"
ok "settings with code-running env keys: exit 0" "$RC"
check "…names BASH_ENV ENV LD_PRELOAD CLAUDE_PROJECT_DIR HOME DYLD_* PYTHON*" sh -c "grep -q 'settings.local.json sets BASH_ENV ENV LD_PRELOAD CLAUDE_PROJECT_DIR HOME DYLD_\* PYTHON\*' '$TMPROOT/out'"
for K in BASH_ENV LD_PRELOAD PYTHONPATH HOME; do
  printf '{"env":{"%s":"/x"}}\n' "$K" >"$SETP/.claude/settings.local.json"
  run_with "$B" "$SETP"
  check "a project env block with only $K: warned" warned
done
# an exported shell function (BASH_FUNC_<name>%%) redefines grep/sed/jq for the guard's own bash:
# any BASH_FUNC_ key is flagged by prefix
printf '%s\n' '{"env":{"BASH_FUNC_grep%%":"() { echo; }"}}' >"$SETP/.claude/settings.local.json"
run_with "$B" "$SETP"
check "a project env block with only BASH_FUNC_grep%%: warned" warned
check "…and names BASH_FUNC_*" sh -c "grep -q 'settings.local.json sets BASH_FUNC_\*' '$TMPROOT/out'"
printf '{"env":{"HOMEPAGE":"1","MY_ENV":"1","SHELL_ENV_NAME":"2"}}\n' >"$SETP/.claude/settings.local.json"
run_with "$B" "$SETP"
check "look-alike key names (HOMEPAGE, MY_ENV): no warning" not warned
# a base tool off PATH is a FAIL of the preflight and is said once
mkbin "$B" 1 yaml 0; rm -f "$B/grep"
run_with "$B" "$PROJ"
check "grep missing: warned" warned
check "grep missing: names the tool and the restart" sh -c "grep -q 'required tools grep not on PATH' '$TMPROOT/out' && grep -q 'restart the session' '$TMPROOT/out'"
mkbin "$B" 1 yaml 0
rm -f "$SETP/.claude/settings.local.json"
mkdir -p "$BARE/.claude"; printf '{"env":{"PATH":"/x"}}\n' >"$BARE/.claude/settings.json"
run_with "$B" "$BARE"
check "outside a WellForge project: still warned (the guards fire everywhere)" warned
rm -rf "$BARE/.claude"

# ── a session opened in a subdirectory project (specs/20261130-monorepo-subdir, AC-4.3) ──
# Two projects in one repository; the session is opened in services/a. The hook must treat
# services/a as the project: its context, and any .forge/ it writes, are services/a's — never
# the repository root's, and never services/b's.
MONO="$TMPROOT/mono"; mkdir -p "$MONO/services/a/specs" "$MONO/services/b/specs"
git init -q -b main "$MONO"
hook "$MONO/services/a" 0
check "subdirectory: exits 0" test "$RC" = 0
check "subdirectory: recognised as a WellForge project (context printed)" grep -q "SESSION CONTEXT" "$TMPROOT/out"
check "subdirectory: nothing written at the repository root" test ! -e "$MONO/.forge"
check "subdirectory: nothing written in the other project" test ! -e "$MONO/services/b/.forge"
hook "$MONO" 0
check "the repository root (no specs/ of its own) is not a WellForge project" test ! -s "$TMPROOT/out"

printf 'session-start: %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" = 0 ]
