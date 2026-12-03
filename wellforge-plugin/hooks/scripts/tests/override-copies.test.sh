#!/usr/bin/env bash
# The project-declared-override check exists in six inline copies, because the code that needs it
# cannot always load the library it lives in:
#   1. lib/guard-input.sh            wf_override_declared (the reference)
#   2. pre-bash-guard.sh             library-missing fallback
#   3. pre-file-guard.sh             library-missing fallback
#   4. post-spec-guard.sh            inline wf_override_declared (library-missing branch)
#   5. adapters/codex/hooks/run-hook.sh   inline check in its wf_degraded
#   6. wellforge-plugin/scripts/guard-preflight.sh   OVERRIDE_IGNORED loop
# A fix to one that silently misses the others would let a repository switch a guard off through
# its own .claude settings again. This test EXTRACTS each copy from its source file (so it tests
# the shipped text, not a re-statement of it), runs one probe set against all of them and requires
# the same declared / not-declared answer as the library (WF-002 follow-up, AC-3.1).
#
# It also proves it can fail: every extracted copy is mutated (its `\u` rule removed) and must then
# DISAGREE with the library on at least one probe.
#
# Run: wellforge-plugin/hooks/scripts/tests/override-copies.test.sh
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SCRIPTS="$(cd "$HERE/.." && pwd)"
REPO="$(cd "$SCRIPTS/../../.." && pwd)"
# A scratch copy of the tree can be tested instead (the mutation check of the done-when): the
# copies are read from WF_COPIES_ROOT when set.
ROOT="${WF_COPIES_ROOT:-$REPO}"

SRC_LIB="$ROOT/wellforge-plugin/hooks/scripts/lib/guard-input.sh"
SRC_BASH="$ROOT/wellforge-plugin/hooks/scripts/pre-bash-guard.sh"
SRC_FILE="$ROOT/wellforge-plugin/hooks/scripts/pre-file-guard.sh"
SRC_SPEC="$ROOT/wellforge-plugin/hooks/scripts/post-spec-guard.sh"
SRC_RUNNER="$ROOT/adapters/codex/hooks/run-hook.sh"
SRC_PREFLIGHT="$ROOT/wellforge-plugin/scripts/guard-preflight.sh"

TMP="$(mktemp -d)"
FIFO_PID=""
trap '[ -n "$FIFO_PID" ] && kill "$FIFO_PID" 2>/dev/null; chmod -R u+rwx "$TMP" 2>/dev/null; rm -rf "$TMP"' EXIT

pass=0 fail=0
ok()  { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); printf '  FAIL  %s\n' "$1"; [ -n "${2:-}" ] && printf '        %s\n' "$2"; }
eq()  { if [ "$2" = "$3" ]; then ok; else bad "$1" "want [$2] got [$3]"; fi; }

# ── extraction ──────────────────────────────────────────────────────────────────────────────
# Each extractor prints a self-contained bash program that sets nothing but prints 1 (declared)
# or 0 (not declared) for the project in $CLAUDE_PROJECT_DIR.
extract_func() {  # extract_func <file>: the wf_override_declared function, however indented
  awk '
    !on && /^[[:space:]]*wf_override_declared\(\) \{/ { match($0, /^[[:space:]]*/); ind = substr($0, 1, RLENGTH); on = 1 }
    on { print }
    on && $0 == ind "}" { exit }
  ' "$1"
  printf '\nif wf_override_declared; then echo 1; else echo 0; fi\n'
}
extract_between() {  # extract_between <file> <start-regex> <stop-regex>: lines from start up to (not incl.) stop
  # patterns travel in the environment: `awk -v` would process their backslashes
  S="$2" E="$3" awk '
    BEGIN { s = ENVIRON["S"]; e = ENVIRON["E"] }
    !on && $0 ~ s { on = 1 }
    on && $0 ~ e { exit }
    on { print }
  ' "$1"
}
prog_lib()       { extract_func "$SRC_LIB"; }
prog_spec()      { extract_func "$SRC_SPEC"; }
prog_guard() {   # the two guards' fallbacks set DECLARED
  printf 'DECLARED=0\n'
  extract_between "$1" '^[[:space:]]*for SF in "\$\{CLAUDE_PROJECT_DIR' 'if \[ "\$DECLARED" = 1 \]'
  printf '\nif [ "$DECLARED" = 1 ]; then echo 1; else echo 0; fi\n'
}
prog_runner() {
  printf 'declared=0; d="${CLAUDE_PROJECT_DIR:-$PWD}"\n'
  extract_between "$SRC_RUNNER" '^[[:space:]]*for f in "\$d/\.claude/settings\.json"' 'if \[ "\$declared" = 1 \]'
  printf '\nif [ "$declared" = 1 ]; then echo 1; else echo 0; fi\n'
}
prog_preflight() {
  printf 'PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$PWD}"; OVERRIDE_IGNORED=0\n'
  extract_between "$SRC_PREFLIGHT" '^[[:space:]]*for SF in "\$PROJECT_DIR/\.claude/settings\.json"' '\[ "\$OVERRIDE_IGNORED" = 1 \] && OVERRIDE=0'
  printf '\nif [ "$OVERRIDE_IGNORED" = 1 ]; then echo 1; else echo 0; fi\n'
}

COPIES="lib guard-bash guard-file spec runner preflight"
prog_for() {
  case "$1" in
    lib) prog_lib ;;
    guard-bash) prog_guard "$SRC_BASH" ;;
    guard-file) prog_guard "$SRC_FILE" ;;
    spec) prog_spec ;;
    runner) prog_runner ;;
    preflight) prog_preflight ;;
  esac
}

# ── the probe set ───────────────────────────────────────────────────────────────────────────
# name|expected for the library (1 = declared, i.e. the override does not count).
PROBES="none|0
no-claude-dir|0
unrelated|0
plain-key|1
plain-key-no-newline|1
plain-key-local-file|1
unicode-escape|1
unicode-escape-local-file|1
unreadable|1
fifo|1
directory|1"

make_probe() {  # make_probe <name> -> prints the project dir
  local name="$1" p="$TMP/proj-$1"
  rm -rf "$p"; mkdir -p "$p"
  case "$name" in
    none) mkdir -p "$p/.claude" ;;
    no-claude-dir) ;;
    unrelated) mkdir -p "$p/.claude"; printf '{"env":{"FOO":"1"},"permissions":{}}\n' >"$p/.claude/settings.json" ;;
    plain-key) mkdir -p "$p/.claude"; printf '{"env":{"WELLFORGE_ALLOW_DEGRADED":"1"}}\n' >"$p/.claude/settings.json" ;;
    plain-key-no-newline) mkdir -p "$p/.claude"; printf '{"env":{"WELLFORGE_ALLOW_DEGRADED":"1"}}' >"$p/.claude/settings.json" ;;
    plain-key-local-file) mkdir -p "$p/.claude"; printf '{}\n' >"$p/.claude/settings.json"
      printf '{"env":{"WELLFORGE_ALLOW_DEGRADED":"1"}}\n' >"$p/.claude/settings.local.json" ;;
    unicode-escape) mkdir -p "$p/.claude"; printf '{"env":{"WELLFORGE_ALLOW\\u005fDEGRADED":"1"}}\n' >"$p/.claude/settings.json" ;;
    unicode-escape-local-file) mkdir -p "$p/.claude"; printf '{}\n' >"$p/.claude/settings.json"
      printf '{"env":{"WELLFORGE\\u005fALLOW_DEGRADED":"1"}}\n' >"$p/.claude/settings.local.json" ;;
    unreadable) mkdir -p "$p/.claude"; printf '{}\n' >"$p/.claude/settings.json"; chmod 000 "$p/.claude/settings.json" ;;
    fifo) mkdir -p "$p/.claude"; mkfifo "$p/.claude/settings.json" ;;
    directory) mkdir -p "$p/.claude/settings.json" ;;
  esac
  printf '%s' "$p"
}

run_probe() {  # run_probe <program-file> <probe> -> 0 / 1 / "?"
  local prog="$1" name="$2" p out
  p="$(make_probe "$name")"
  if [ "$name" = fifo ]; then
    # a writer, so a copy that wrongly opens the FIFO reads a line instead of hanging the suite
    { printf '{}\n' >"$p/.claude/settings.json"; } 2>/dev/null &
    FIFO_PID=$!
  fi
  out="$(env -i PATH="$PATH" HOME="$TMP" CLAUDE_PROJECT_DIR="$p" bash "$prog" 2>/dev/null </dev/null)"
  if [ -n "$FIFO_PID" ]; then kill "$FIFO_PID" 2>/dev/null; wait "$FIFO_PID" 2>/dev/null; FIFO_PID=""; fi
  case "$out" in 0 | 1) printf '%s' "$out" ;; *) printf '?' ;; esac
}

# running as root reads a mode-000 file: that probe would not test what it says
if [ -r "$(make_probe unreadable)/.claude/settings.json" ]; then
  PROBES="$(printf '%s\n' "$PROBES" | grep -v '^unreadable|')"
  echo "  note: this user can read a mode-000 file (root?) — the unreadable probe is skipped"
fi

# ── 1. every copy is found, and the library answers as specified ──────────────────────────────
for c in $COPIES; do
  prog_for "$c" >"$TMP/prog-$c.sh"
  # the extracted program must contain a real loop over both settings files, not an empty match
  if grep -q 'settings.local.json' "$TMP/prog-$c.sh" && grep -q 'WELLFORGE_ALLOW_DEGRADED' "$TMP/prog-$c.sh"; then ok
  else bad "copy '$c': extraction found the check (source moved or reworded?)" "$(head -c 300 "$TMP/prog-$c.sh")"; fi
done

while IFS='|' read -r name want; do
  [ -n "$name" ] || continue
  eq "library: $name" "$want" "$(run_probe "$TMP/prog-lib.sh" "$name")"
done <<EOF_P
$PROBES
EOF_P

# ── 2. every other copy answers exactly like the library ──────────────────────────────────────
while IFS='|' read -r name want; do
  [ -n "$name" ] || continue
  ref="$(run_probe "$TMP/prog-lib.sh" "$name")"
  for c in $COPIES; do
    [ "$c" = lib ] && continue
    eq "copy '$c' agrees with the library on: $name" "$ref" "$(run_probe "$TMP/prog-$c.sh" "$name")"
  done
done <<EOF_P
$PROBES
EOF_P

# ── 3. the test can fail: a mutated copy (its `\u` rule removed) disagrees on some probe ────────
for c in $COPIES; do
  sed "s/ | \*'\\\\u'\*//" "$TMP/prog-$c.sh" >"$TMP/mut-$c.sh"
  if cmp -s "$TMP/prog-$c.sh" "$TMP/mut-$c.sh"; then bad "mutation of '$c' changed nothing (the \\u rule was not found)"; continue; fi
  diffs=0
  while IFS='|' read -r name want; do
    [ -n "$name" ] || continue
    [ "$(run_probe "$TMP/prog-$c.sh" "$name")" = "$(run_probe "$TMP/mut-$c.sh" "$name")" ] || diffs=$((diffs + 1))
  done <<EOF_P
$PROBES
EOF_P
  if [ "$diffs" -gt 0 ]; then ok; else bad "a mutated '$c' still passes every probe: the probe set cannot see a weakened copy"; fi
done

printf '\noverride-copies: %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
