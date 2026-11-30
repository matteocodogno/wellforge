#!/usr/bin/env bash
# Regression matrix for pre-compact-backup.sh — the PreCompact snapshot.
#
# Enabled at user scope, the plugin's hooks fire in EVERY repository. This one writes a file,
# so the property that matters most is the scope guard: outside a WellForge project (no
# `specs/`, no `.forge/`) it must write nothing at all. Inside one it writes a single snapshot
# under .claude/transcripts/ with the git state and a line count per spec artifact.
#
# Run: wellforge-plugin/hooks/scripts/tests/pre-compact-backup.test.sh
set -uo pipefail

HOOK="$(cd "$(dirname "$0")/.." && pwd)/pre-compact-backup.sh"

pass=0 fail=0
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

check() {  # check <name> <command…>
  local name="$1"; shift
  if "$@"; then pass=$((pass + 1)); else fail=$((fail + 1)); printf '  FAIL  %s\n' "$name"; fi
}
not() { ! "$@"; }

run_hook() {  # run_hook <project dir> [env…]  → exit code in $RC, stderr in $TMP/err
  local dir="$1"; shift
  printf '{}' | env CLAUDE_PROJECT_DIR="$dir" "$@" bash "$HOOK" >"$TMP/out" 2>"$TMP/err"
  RC=$?
}
snapshots() { ls "$1/.claude/transcripts/" 2>/dev/null | wc -l | tr -d ' '; }
snapshot() { ls "$1"/.claude/transcripts/*.md | head -1; }

git_repo() {  # git_repo <dir>: a repo with one commit
  mkdir -p "$1"
  git -C "$1" init -q --template=
  git -C "$1" -c user.email=t@example.invalid -c user.name=t commit -q --allow-empty -m "chore: first"
}

# 1. Not a WellForge project: nothing written, not even the directory.
BARE="$TMP/bare"; git_repo "$BARE"
run_hook "$BARE" CLAUDE_SESSION_ID=s1
check "outside a project: exit 0" test "$RC" = 0
check "outside a project: no .claude/ created" not test -e "$BARE/.claude"
check "outside a project: silent" not test -s "$TMP/err"

# 2. A project with specs/: one snapshot, named after the session.
PROJ="$TMP/proj"; git_repo "$PROJ"
mkdir -p "$PROJ/specs/20260101-login"
printf 'a\nb\nc\n' > "$PROJ/specs/20260101-login/spec.md"
printf 'a\nb\n' > "$PROJ/specs/20260101-login/tasks.md"
printf 'x\n' > "$PROJ/specs/20260101-login/notes.md"
echo changed > "$PROJ/tracked.txt"
git -C "$PROJ" add tracked.txt
git -C "$PROJ" -c user.email=t@example.invalid -c user.name=t commit -q -m "feat: tracked"
echo again >> "$PROJ/tracked.txt"
run_hook "$PROJ" CLAUDE_SESSION_ID=sess-42
check "in a project: exit 0" test "$RC" = 0
check "one snapshot written" test "$(snapshots "$PROJ")" = 1
check "named after the session" sh -c "ls '$PROJ/.claude/transcripts/' | grep -q '^session_sess-42_[0-9]\{8\}_[0-9]\{6\}\.md$'"
S=$(snapshot "$PROJ")
check "the git log is in it" grep -q 'feat: tracked' "$S"
check "the modified file is listed" grep -qx 'tracked.txt' "$S"
check "each spec is a heading" grep -qx '### 20260101-login' "$S"
check "spec.md line count" grep -qx -- '- spec: 3L' "$S"
check "tasks.md line count" grep -qx -- '- tasks: 2L' "$S"
check "files that are not spec artifacts are not listed" not grep -q 'notes' "$S"
check "the path is reported on stderr" grep -q "Snapshot → $PROJ/.claude/transcripts/" "$TMP/err"

# 3. No session id: still one snapshot, marked unknown.
rm -rf "$PROJ/.claude"
run_hook "$PROJ"
check "no session id → 'unknown' in the name" sh -c "ls '$PROJ/.claude/transcripts/' | grep -q '^session_unknown_'"

# 4. A project marked only by .forge/ (no specs/): snapshot, no spec section entries.
FORGE="$TMP/forge-only"; git_repo "$FORGE"; mkdir -p "$FORGE/.forge"
run_hook "$FORGE" CLAUDE_SESSION_ID=s3
check ".forge/ alone is a project" test "$(snapshots "$FORGE")" = 1
check "…with no spec entries" not grep -q '^### ' "$(snapshot "$FORGE")"

# 5. Not a git repository: the git sections are empty, the hook does not fail.
NOGIT="$TMP/nogit"; mkdir -p "$NOGIT/specs"
run_hook "$NOGIT" CLAUDE_SESSION_ID=s4
check "outside git: exit 0" test "$RC" = 0
check "outside git: snapshot still written" test "$(snapshots "$NOGIT")" = 1

echo
echo "pre-compact-backup: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
