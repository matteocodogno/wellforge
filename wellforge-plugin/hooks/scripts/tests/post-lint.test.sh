#!/usr/bin/env bash
# Regression matrix for post-lint.sh — the advisory post-edit formatter (PostToolUse).
#
# Its contract, from the brownfield fix (specs/20260727-brownfield-plugin-fixes): it NEVER
# blocks (never exit 2 — a missing or failing formatter is an environment fact, not a code
# error), and a tool runs only when the project actually configures it. Stub `pnpm`, `ktlint`
# and `mvnw` record what they were asked and where, so the matrix checks both halves:
#
#   - every path exits 0: no file, a missing file, no package.json, no pnpm, a failing
#     prettier, a failing eslint, a failing mvnw;
#   - prettier only with a prettier config; eslint only for JS/TS and only with an eslint config
#     (a file or a package.json key); JSON/YAML get prettier, never eslint;
#   - the nearest package.json wins (a monorepo package, not the root);
#   - a relative path is resolved against CLAUDE_PROJECT_DIR;
#   - Kotlin: mvnw's ktlint format when there is a mvnw, else a ktlint binary.
#
# Run: wellforge-plugin/hooks/scripts/tests/post-lint.test.sh
set -uo pipefail

HOOK="$(cd "$(dirname "$0")/.." && pwd)/post-lint.sh"
command -v jq >/dev/null 2>&1 || { echo "jq required"; exit 1; }

pass=0 fail=0
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
BIN="$TMP/bin"; mkdir -p "$BIN"
LOG="$TMP/calls.log"

# pnpm stub: one line per call — "<cwd>|<args>"; fails when STUB_FAIL names the tool.
cat > "$BIN/pnpm" <<EOF
#!/bin/bash
echo "\$PWD|\$*" >> "$LOG"
case "\$*" in *"\${STUB_FAIL:-none}"*) echo "stub \${STUB_FAIL} failed"; exit 1 ;; esac
exit 0
EOF
cat > "$BIN/ktlint" <<EOF
#!/bin/bash
echo "ktlint|\$*" >> "$LOG"
EOF
chmod +x "$BIN/pnpm" "$BIN/ktlint"
JQ_DIR=$(dirname "$(command -v jq)")

check() {  # check <name> <command…>
  local name="$1"; shift
  if "$@"; then pass=$((pass + 1)); else fail=$((fail + 1)); printf '  FAIL  %s\n' "$name"; fi
}
not() { ! "$@"; }
called() { grep -qF -- "$1" "$LOG" 2>/dev/null; }

run_hook() {  # run_hook <file_path> <project dir> [path] [env…] → $RC, stderr in $TMP/err
  local file="$1" proj="$2" path="${3:-$BIN:/usr/bin:/bin:$JQ_DIR}"; shift 3 2>/dev/null || shift $#
  : > "$LOG"
  jq -cn --arg f "$file" '{tool_name:"Edit", tool_input:{file_path:$f}}' |
    env -i PATH="$path" HOME="$TMP" CLAUDE_PROJECT_DIR="$proj" "$@" bash "$HOOK" >/dev/null 2>"$TMP/err"
  RC=$?
}

P="$TMP/proj"
mkdir -p "$P/src"
echo '{"name":"p"}' > "$P/package.json"
echo 'export const x = 1' > "$P/src/a.ts"
echo '{}' > "$P/src/data.json"
echo '# x' > "$P/src/readme.md"

# 1. Nothing to do: exit 0, no tool called.
printf '{"tool_input":{}}' | env -i PATH="$BIN:/usr/bin:/bin:$JQ_DIR" CLAUDE_PROJECT_DIR="$P" bash "$HOOK" >/dev/null 2>&1
check "no file path → exit 0" test $? = 0
run_hook "$P/src/missing.ts" "$P"
check "a missing file → exit 0" test "$RC" = 0
check "…and no tool called" not test -s "$LOG"
run_hook "$P/src/readme.md" "$P"
check "an unrelated extension → nothing called" not test -s "$LOG"

# 2. package.json but no formatter config: nothing runs (the brownfield case).
run_hook "$P/src/a.ts" "$P"
check "no config → exit 0" test "$RC" = 0
check "no config → prettier not run" not called "prettier"
check "no config → eslint not run" not called "eslint"

# 3. Prettier configured: prettier on the file, eslint still not.
echo '{}' > "$P/.prettierrc"
run_hook "$P/src/a.ts" "$P"
check "prettier config → prettier --write on the file" called "$P|exec prettier --write $P/src/a.ts"
check "prettier config only → eslint not run" not called "eslint"
check "a prettier that succeeds prints nothing" not test -s "$TMP/err"

# 4. ESLint configured too (flat config file): both run on a .ts file.
echo 'export default []' > "$P/eslint.config.js"
run_hook "$P/src/a.ts" "$P"
check "eslint config → eslint --fix on the file" called "$P|exec eslint --fix $P/src/a.ts"
check "…and prettier still runs" called "exec prettier --write"

# 5. JSON gets prettier, never eslint.
run_hook "$P/src/data.json" "$P"
check "json → prettier" called "exec prettier --write $P/src/data.json"
check "json → no eslint" not called "eslint"

# 6. Config as package.json keys, no config files.
rm -f "$P/.prettierrc" "$P/eslint.config.js"
echo '{"name":"p","prettier":{},"eslintConfig":{}}' > "$P/package.json"
run_hook "$P/src/a.ts" "$P"
check "\"prettier\" key → prettier" called "exec prettier --write"
check "\"eslintConfig\" key → eslint" called "exec eslint --fix"

# 7. Failing tools are advisory: exit 0, a note on stderr.
run_hook "$P/src/a.ts" "$P" "$BIN:/usr/bin:/bin:$JQ_DIR" STUB_FAIL=prettier
check "failing prettier → exit 0" test "$RC" = 0
check "failing prettier → advisory note" grep -q 'prettier skipped/failed' "$TMP/err"
run_hook "$P/src/a.ts" "$P" "$BIN:/usr/bin:/bin:$JQ_DIR" STUB_FAIL=eslint
check "failing eslint → exit 0" test "$RC" = 0
check "failing eslint → its output is reported" grep -q 'stub eslint failed' "$TMP/err"
check "failing eslint → marked not blocking" grep -q 'advisory, not blocking' "$TMP/err"

# 8. No pnpm on PATH: exit 0, silently.
run_hook "$P/src/a.ts" "$P" "/usr/bin:/bin:$JQ_DIR"
check "no pnpm → exit 0" test "$RC" = 0

# 9. Monorepo: the nearest package.json decides, and the tools run there.
M="$TMP/mono"
mkdir -p "$M/packages/web/src"
echo '{"name":"root"}' > "$M/package.json"
echo '{"name":"web"}' > "$M/packages/web/package.json"
echo '{}' > "$M/packages/web/.prettierrc"
echo 'export {}' > "$M/packages/web/src/b.ts"
run_hook "$M/packages/web/src/b.ts" "$M"
check "monorepo → prettier runs in the package" called "$M/packages/web|exec prettier --write"
check "monorepo → not at the root" not called "$M|exec"

# 10. A relative path is resolved against the project.
run_hook "packages/web/src/b.ts" "$M"
check "relative path → resolved and formatted" called "exec prettier --write $M/packages/web/src/b.ts"

# 11. Kotlin with mvnw: the ktlint format goal; a failing mvnw is advisory.
K="$TMP/kt"
mkdir -p "$K/backend/src"
echo 'fun main() {}' > "$K/backend/src/App.kt"
cat > "$K/backend/mvnw" <<EOF
#!/bin/bash
echo "mvnw|\$PWD|\$*" >> "$LOG"
exit 1
EOF
chmod +x "$K/backend/mvnw"
run_hook "$K/backend/src/App.kt" "$K"
check "kt + mvnw → ktlint format goal" called "mvnw|$K/backend|com.github.gantsign.maven:ktlint-maven-plugin:format"
check "kt + failing mvnw → exit 0" test "$RC" = 0
check "kt + failing mvnw → advisory note" grep -q 'ktlint skipped/failed' "$TMP/err"

# 12. Kotlin without mvnw: a ktlint binary on PATH.
rm "$K/backend/mvnw"
run_hook "$K/backend/src/App.kt" "$K"
check "kt without mvnw → ktlint --format" called "ktlint|--format $K/backend/src/App.kt"

echo
echo "post-lint: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
