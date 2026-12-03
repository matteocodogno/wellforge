#!/usr/bin/env bash
# Tests for scripts/guard-preflight.sh — the launch preflight of the WellForge guards (WF-002).
#
# A missing tool is simulated the way a machine without it looks: a PATH directory of symlinks
# to the tools that remain (plus tiny python3 stubs for "has pyyaml" / "has no pyyaml").
# Nothing here builds payloads with jq; the preflight itself must run with neither jq nor python3.
#
# Run: wellforge-plugin/scripts/tests/guard-preflight.test.sh
set -uo pipefail

SCRIPT="$(cd "$(dirname "$0")/.." && pwd)/guard-preflight.sh"
[ -f "$SCRIPT" ] || { echo "script missing: $SCRIPT"; exit 1; }
REAL_JQ="$(command -v jq)"; [ -n "$REAL_JQ" ] || { echo "jq required to build the clean-machine PATH"; exit 1; }
BASH_BIN="$(command -v bash)"
REAL_PY="$(command -v python3)"; [ -n "$REAL_PY" ] || { echo "python3 required"; exit 1; }

TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
WF="$TMP/wf";   mkdir -p "$WF/specs"      # a WellForge project
PLAIN="$TMP/plain"; mkdir -p "$PLAIN"      # any other repository

pass=0 fail=0
ok()  { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); printf '  FAIL  %s\n' "$1"; [ -n "${2:-}" ] && printf '        %s\n' "$2"; }
eq()  { [ "$2" = "$3" ] && ok || bad "$1" "want [$2] got [$3]"; }
has() { case "$2" in *"$3"*) ok ;; *) bad "$1" "missing [$3] in [$2]" ;; esac; }
lacks() { case "$2" in *"$3"*) bad "$1" "unexpected [$3] in [$2]" ;; *) ok ;; esac; }

# mkbin <dir> <jq 0|1> <python3: none|noyaml|yaml> <uv 0|1>
mkbin() {
  local d="$1" t
  rm -rf "$d"; mkdir -p "$d"
  for t in bash cat sed grep awk tr head dirname basename date env sh git; do
    ln -sf "$(command -v "$t")" "$d/$t" 2>/dev/null
  done
  [ "$2" = 1 ] && ln -sf "$REAL_JQ" "$d/jq"
  case "$3" in
    # wrappers around the real python3 (the guards' reader now needs a python that really runs)
    noyaml) printf '#!/bin/sh\ncase "$*" in *"import yaml"*) exit 1 ;; esac\nexec "%s" "$@"\n' "$REAL_PY" > "$d/python3"; chmod +x "$d/python3" ;;
    yaml)   printf '#!/bin/sh\nexec "%s" "$@"\n' "$REAL_PY" > "$d/python3"; chmod +x "$d/python3" ;;
  esac
  [ "$4" = 1 ] && { printf '#!/bin/sh\nexit 0\n' > "$d/uv"; chmod +x "$d/uv"; }
  true
}

# run <bin dir> <project dir> [VAR=value ...] -- [script args]  ->  OUT (stdout+stderr), RC
run() {
  local bin="$1" proj="$2"; shift 2
  local envs=()
  while [ $# -gt 0 ] && [ "$1" != "--" ]; do envs+=("$1"); shift; done
  [ "${1:-}" = "--" ] && shift
  OUT="$(cd "$proj" && env -i PATH="$bin" HOME="$TMP" CLAUDE_PROJECT_DIR="$proj" "${envs[@]}" "$BASH_BIN" "$SCRIPT" "$@" 2>&1)"
  RC=$?
}

B="$TMP/bin"

# 1. Clean machine: jq + pyyaml. Exit 0, everything OK, no FAIL/WARN, advisory guards listed.
mkbin "$B" 1 yaml 0; run "$B" "$WF" --
eq "clean: exit 0" 0 "$RC"
has "clean: parser OK" "$OUT" "OK    JSON parser"
has "clean: pyyaml/uv OK" "$OUT" "OK    pyyaml / uv"
has "clean: hook scripts OK" "$OUT" "OK    hook scripts"
lacks "clean: no FAIL" "$OUT" "FAIL"
lacks "clean: no WARN" "$OUT" "WARN"
has "clean: advisory guards listed" "$OUT" "advisory: post-test-silencer-guard, subagent-decisions-guard"
has "clean: verdict ALLOW" "$OUT" "verdict: ALLOW"
mkbin "$B" 1 yaml 0; run "$B" "$WF" -- --unattended
eq "clean unattended: exit 0" 0 "$RC"
has "clean unattended: header says unattended" "$OUT" "(unattended)"

# 2. No parser (no jq, no python3), unattended by flag and by each env signal: exit 1, FAIL, REFUSE.
mkbin "$B" 0 none 0
run "$B" "$PLAIN" -- --unattended
eq "no parser, --unattended: exit 1" 1 "$RC"
has "no parser: FAIL line" "$OUT" "FAIL  JSON parser"
has "no parser: names both tools" "$OUT" "neither jq nor python3"
has "no parser: install command" "$OUT" "install jq"
has "no parser: restart" "$OUT" "restart the session"
has "no parser: REFUSE verdict" "$OUT" "verdict: REFUSE"
run "$B" "$PLAIN" WELLFORGE_UNATTENDED=1 --
eq "no parser, WELLFORGE_UNATTENDED=1: exit 1" 1 "$RC"
has "WELLFORGE_UNATTENDED=1: REFUSE" "$OUT" "verdict: REFUSE"
run "$B" "$PLAIN" CI=true --
eq "no parser, CI=true: exit 1" 1 "$RC"
run "$B" "$PLAIN" CI=1 --
eq "CI=1 is a signal too (stricter only): exit 1" 1 "$RC"
run "$B" "$PLAIN" CI=yes --
eq "CI=yes is not a signal: exit 0" 0 "$RC"

# 3. Interactive with the same state: report only.
run "$B" "$PLAIN" --
eq "no parser, interactive: exit 0" 0 "$RC"
has "interactive: FAIL still reported" "$OUT" "FAIL  JSON parser"
has "interactive: verdict says ask" "$OUT" "verdict: REPORT"
has "interactive: calls will ask" "$OUT" "ask"
lacks "interactive: no REFUSE" "$OUT" "REFUSE"

# 4. No jq but python3: the fallback works — WARN, not FAIL, no refusal even unattended.
mkbin "$B" 0 yaml 0
run "$B" "$PLAIN" -- --unattended
eq "no jq + python3, unattended: exit 0" 0 "$RC"
has "no jq + python3: WARN" "$OUT" "WARN  JSON parser"
lacks "no jq + python3: not FAIL" "$OUT" "FAIL"
has "no jq + python3: install hint" "$OUT" "install jq"
has "no jq + python3: verdict ALLOW" "$OUT" "verdict: ALLOW"

# 5. WellForge project without pyyaml and without uv.
mkbin "$B" 1 noyaml 0
run "$B" "$WF" -- --unattended
eq "no pyyaml/uv, WellForge, unattended: exit 1" 1 "$RC"
has "no pyyaml/uv: FAIL line" "$OUT" "FAIL  pyyaml / uv"
has "no pyyaml/uv: fix names uv and pyyaml" "$OUT" "pip install pyyaml"
has "no pyyaml/uv: restart" "$OUT" "restart the session"
has "no pyyaml/uv: REFUSE" "$OUT" "verdict: REFUSE"
run "$B" "$WF" --
eq "no pyyaml/uv, WellForge, interactive: exit 0" 0 "$RC"
has "interactive: still reported" "$OUT" "FAIL  pyyaml / uv"
run "$B" "$PLAIN" -- --unattended
eq "no pyyaml/uv outside a WellForge project: exit 0" 0 "$RC"
lacks "…not even checked" "$OUT" "pyyaml"
mkdir -p "$TMP/forge-only/.forge"
run "$B" "$TMP/forge-only" -- --unattended
eq ".forge/ also marks a WellForge project: exit 1" 1 "$RC"
mkbin "$B" 1 noyaml 1
run "$B" "$WF" -- --unattended
eq "no pyyaml but uv: exit 0" 0 "$RC"
has "uv satisfies it" "$OUT" "OK    pyyaml / uv"
mkbin "$B" 1 none 0
run "$B" "$WF" -- --unattended
eq "no python3 at all, no uv, WellForge: exit 1" 1 "$RC"

# 6. Both missing: every missing prerequisite is printed.
mkbin "$B" 0 none 0
run "$B" "$WF" -- --unattended
has "both: parser FAIL" "$OUT" "FAIL  JSON parser"
has "both: pyyaml FAIL" "$OUT" "FAIL  pyyaml / uv"

# 7. Override: exit 1 becomes 0 with a printed warning.
run "$B" "$WF" WELLFORGE_ALLOW_DEGRADED=1 -- --unattended
eq "override: exit 0" 0 "$RC"
has "override: warning" "$OUT" "WARNING: WELLFORGE_ALLOW_DEGRADED=1"
has "override: names unsafe" "$OUT" "unsafe"
has "override: verdict" "$OUT" "verdict: ALLOW (override)"
run "$B" "$WF" WELLFORGE_ALLOW_DEGRADED=true -- --unattended
eq "override needs the exact value 1" 1 "$RC"

# 8. --quiet prints only the verdict.
run "$B" "$WF" -- --unattended --quiet
eq "quiet refuse: exit 1" 1 "$RC"
eq "quiet refuse: one line" 1 "$(printf '%s\n' "$OUT" | grep -c .)"
has "quiet refuse: it is the verdict" "$OUT" "verdict: REFUSE"
mkbin "$B" 1 yaml 0
run "$B" "$WF" -- --quiet
eq "quiet clean: exit 0" 0 "$RC"
eq "quiet clean: one line" 1 "$(printf '%s\n' "$OUT" | grep -c .)"
has "quiet clean: verdict" "$OUT" "verdict: ALLOW"

# 9. Hook scripts: a missing guard script is a FAIL (unattended refuses).
FAKE="$TMP/plugin"; mkdir -p "$FAKE/scripts" "$FAKE/hooks/scripts/lib"
cp "$SCRIPT" "$FAKE/scripts/guard-preflight.sh"
cp "$(dirname "$SCRIPT")/../hooks/scripts/lib/guard-input.sh" "$FAKE/hooks/scripts/lib/"
for h in pre-bash-guard post-spec-guard post-test-silencer-guard subagent-decisions-guard; do
  printf '#!/bin/bash\n' > "$FAKE/hooks/scripts/$h.sh"; chmod +x "$FAKE/hooks/scripts/$h.sh"
done   # pre-file-guard.sh is absent
mkbin "$B" 1 yaml 0
OUT="$(cd "$PLAIN" && env -i PATH="$B" HOME="$TMP" CLAUDE_PROJECT_DIR="$PLAIN" "$BASH_BIN" "$FAKE/scripts/guard-preflight.sh" --unattended 2>&1)"; RC=$?
eq "missing pre-file-guard: exit 1" 1 "$RC"
has "missing guard: FAIL hook scripts" "$OUT" "FAIL  hook scripts"
has "missing guard: names it" "$OUT" "pre-file-guard"
chmod -x "$FAKE/hooks/scripts/pre-bash-guard.sh"; printf '#!/bin/bash\n' > "$FAKE/hooks/scripts/pre-file-guard.sh"; chmod +x "$FAKE/hooks/scripts/pre-file-guard.sh"
OUT="$(cd "$PLAIN" && env -i PATH="$B" HOME="$TMP" CLAUDE_PROJECT_DIR="$PLAIN" "$BASH_BIN" "$FAKE/scripts/guard-preflight.sh" --unattended 2>&1)"; RC=$?
eq "non-executable guard: exit 1" 1 "$RC"
has "non-executable guard: names it" "$OUT" "pre-bash-guard"
# advisory scripts missing is never a FAIL
chmod +x "$FAKE/hooks/scripts/pre-bash-guard.sh"; rm "$FAKE/hooks/scripts/post-test-silencer-guard.sh"
OUT="$(cd "$PLAIN" && env -i PATH="$B" HOME="$TMP" CLAUDE_PROJECT_DIR="$PLAIN" "$BASH_BIN" "$FAKE/scripts/guard-preflight.sh" --unattended 2>&1)"; RC=$?
eq "advisory guard missing: still exit 0" 0 "$RC"
lacks "advisory guard missing: no FAIL" "$OUT" "FAIL"

# 9b. An override declared by the project's own .claude settings does not count (a repository
#     controls them): the verdict stays REFUSE and says why.
mkbin "$B" 0 none 0
for sf in settings.json settings.local.json; do
  P2="$TMP/ovr-$sf"; mkdir -p "$P2/specs" "$P2/.claude"
  printf '{"env":{"WELLFORGE_ALLOW_DEGRADED":"1"}}\n' >"$P2/.claude/$sf"
  run "$B" "$P2" WELLFORGE_ALLOW_DEGRADED=1 -- --unattended
  eq "override from $sf: still exit 1" 1 "$RC"
  has "override from $sf: verdict REFUSE" "$OUT" "verdict: REFUSE"
  has "override from $sf: says why" "$OUT" "override ignored: set by the project's .claude settings, which a repository controls"
  lacks "override from $sf: not ALLOW" "$OUT" "verdict: ALLOW"
done

# 9c. The pyyaml probe must not run python in the project directory: a repository's own yaml.py
#     would execute (cwd is sys.path[0] for -c). A real python3, a fixture project whose yaml.py
#     writes a sentinel.
if [ -n "$REAL_PY" ]; then
  PY="$TMP/yamlproj"; mkdir -p "$PY/specs"
  printf 'import pathlib\npathlib.Path("%s/SENTINEL").write_text("ran")\n' "$TMP" >"$PY/yaml.py"
  PB="$TMP/binpy"; rm -rf "$PB"; mkdir -p "$PB"
  for t in bash cat sed grep awk tr head dirname basename date env sh git; do ln -sf "$(command -v "$t")" "$PB/$t"; done
  ln -sf "$REAL_PY" "$PB/python3"
  rm -f "$TMP/SENTINEL"
  run "$PB" "$PY" -- --unattended
  [ ! -e "$TMP/SENTINEL" ] && ok || bad "yaml probe executed the project's yaml.py"
fi

# 9d. A settings path that is not a regular file (FIFO, directory, /dev/zero link) is declared,
#     never opened: reading a FIFO would hang. A watchdog (SIGALRM after 10 s) fails it instead.
for kind in fifo dir zero; do
  NR="$TMP/nr-$kind"; mkdir -p "$NR/specs" "$NR/.claude"
  case "$kind" in
    fifo) mkfifo "$NR/.claude/settings.json" ;;
    dir)  mkdir "$NR/.claude/settings.json" ;;
    zero) ln -s /dev/zero "$NR/.claude/settings.json" ;;
  esac
  mkbin "$B" 0 none 0
  OUT="$(cd "$NR" && env -i PATH="$B" HOME="$TMP" CLAUDE_PROJECT_DIR="$NR" WELLFORGE_ALLOW_DEGRADED=1 \
    "$REAL_PY" -I -c 'import os, signal, sys; signal.alarm(10); os.execv(sys.argv[1], sys.argv[1:])' "$BASH_BIN" "$SCRIPT" --unattended 2>&1)"
  RC=$?
  eq "settings is a $kind: no hang, override ignored, exit 1" 1 "$RC"
  has "settings is a $kind: says why" "$OUT" "override ignored"
done

# 9e. A base tool the guards decide with is missing (grep, sed, awk, basename, dirname, cat, git):
#     FAIL, named, with the fix; unattended refuses the launch; the override accepts it, loudly.
for tool in grep sed awk; do
  mkbin "$B" 1 yaml 0; rm -f "$B/$tool"
  run "$B" "$WF" -- --unattended
  eq "no $tool, --unattended: exit 1" 1 "$RC"
  has "no $tool: FAIL line names it" "$OUT" "FAIL  required tools $tool not on PATH"
  has "no $tool: install command" "$OUT" "restore the system directories (/usr/bin, /bin) on PATH"
  has "no $tool: restart" "$OUT" "restart the session"
  has "no $tool: REFUSE verdict" "$OUT" "verdict: REFUSE"
  run "$B" "$WF" --
  eq "no $tool, interactive: exit 0 (report)" 0 "$RC"
  has "no $tool, interactive: REPORT verdict" "$OUT" "verdict: REPORT"
  run "$B" "$WF" WELLFORGE_ALLOW_DEGRADED=1 -- --unattended
  eq "no $tool + override: exit 0" 0 "$RC"
  has "no $tool + override: warning" "$OUT" "WARNING: WELLFORGE_ALLOW_DEGRADED=1"
done
mkbin "$B" 1 yaml 0; rm -f "$B/grep" "$B/sed"
run "$B" "$PLAIN" -- --unattended
has "two tools missing: both named" "$OUT" "grep, sed"

# 10. Unknown flag: usage error, exit 64, never a silent allow of an unattended launch.
mkbin "$B" 1 yaml 0
run "$B" "$WF" -- --bogus
eq "unknown flag: exit 64" 64 "$RC"

# 11. Started by bare name from its own directory (T2, AC-2.3): it still finds the hook scripts.
mkbin "$B" 1 yaml 0
OUT="$(cd "$(dirname "$SCRIPT")" && env -i PATH="$B" HOME="$TMP" CLAUDE_PROJECT_DIR="$WF" "$BASH_BIN" "${SCRIPT##*/}" 2>&1)"; RC=$?
eq "bare name: exit 0" 0 "$RC"
case "$OUT" in *"FAIL"*) bad "bare name: no FAIL line" "$OUT" ;; *) ok ;; esac

echo ""
printf 'guard-preflight: %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" = 0 ]
