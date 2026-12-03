#!/usr/bin/env bash
# Regression matrix for pre-file-guard.sh (PreToolUse on the file tools).
#
# Why it exists: pre-bash-guard.sh inspects command TEXT, so it only ever covered Bash.
# Write/Edit could create a secret file and Read could read one — reported 2026-09 along with
# five bash-rule bypasses (see pre-bash-guard.test.sh). These cases are that gap.
set -u
HOOK="$(cd "$(dirname "$0")/.." && pwd)/pre-file-guard.sh"
E="env"; PEM="pem"; SEC="secrets"
PASS=0; FAIL=0

check() { # check <want-exit> <tool> <path>
  local want="$1" tool="$2" path="$3" got out
  local key=file_path
  case "$tool" in Grep) key=path ;; NotebookEdit) key=notebook_path ;; esac
  out=$(printf '{"tool_name":"%s","tool_input":{"%s":"%s"}}' "$tool" "$key" "$path" | bash "$HOOK" 2>&1)
  got=$?
  if [ "$got" = "$want" ]; then PASS=$((PASS+1));
  else FAIL=$((FAIL+1)); echo "  FAIL: $tool $path (want $want, got $got)"; echo "$out" | sed 's/^/        /'; fi
}

echo "pre-file-guard regression matrix"

# Denied for both read and write
for t in Read Write Edit MultiEdit; do
  check 2 "$t" "backend/.$E"
  check 2 "$t" "backend/.$E.local"
  check 2 "$t" ".${E}rc"
  check 2 "$t" "certs/server.$PEM"
  check 2 "$t" "certs/tls.key"
  check 2 "$t" "config/$SEC.yml"
  check 2 "$t" "config/$SEC.yaml"
  check 2 "$t" "id_rsa"
  check 2 "$t" "id_ed25519"
done

# Manifests and template sources stay editable — this repo is made of them
check 0 Read  "backend/.$E.example"
check 0 Write "templates/hono-react/template/backend/.$E.example.jinja"
check 0 Write "frontend/.$E.jinja"
check 0 Read  "config/$SEC.yml.sample"

# The sanctioned secret store: writable (setup flow), unreadable (transcript leak)
check 0 Write ".mise.local.toml"
check 0 Edit  ".mise.local.toml"
check 2 Read  ".mise.local.toml"

# Ordinary files untouched
check 0 Write "src/main.ts"
check 0 Read  "package.json"
check 0 Edit  "docs/plans/PLAN.md"

# ── Grep, reported 2026-09-20: it sends `path`, not `file_path`, and content mode PRINTS
# matching lines — a read by another name. It was outside the matcher entirely.
check 2 Grep "backend/.env"
check 2 Grep "backend/.env.local"
check 2 Grep "certs/server.pem"
check 2 Grep ".mise.local.toml"          # read-denied like Read, unlike Write
check 0 Grep "backend/.env.example"      # manifests stay greppable
check 0 Grep "src/"                      # a directory grep is not coverable — see README
check 0 Grep "package.json"

# A Read without its file_path is a call the guard could not read (AC-1.2, T9), not one with
# nothing to judge: it asks interactively and is denied unattended. The mode is set explicitly —
# CI=true on a CI runner makes every session unattended.
out=$(printf '{"tool_name":"Read","tool_input":{}}' | env -u CI -u WELLFORGE_UNATTENDED -u WELLFORGE_HOST bash "$HOOK" 2>/dev/null); rc=$?
{ [ "$rc" = 0 ] && case "$out" in *'"permissionDecision":"ask"'*) true ;; *) false ;; esac; } && PASS=$((PASS+1)) || { FAIL=$((FAIL+1)); echo "  FAIL: Read without file_path, interactive, should ask (got $rc: $out)"; }
printf '{"tool_name":"Read","tool_input":{}}' | env -u WELLFORGE_ALLOW_DEGRADED WELLFORGE_UNATTENDED=1 bash "$HOOK" >/dev/null 2>&1; rc=$?
[ "$rc" = 2 ] && PASS=$((PASS+1)) || { FAIL=$((FAIL+1)); echo "  FAIL: Read without file_path, unattended, should be denied (got $rc)"; }

# NotebookEdit passes its path under a different key
out=$(printf '{"tool_name":"NotebookEdit","tool_input":{"notebook_path":"secret.%s"}}' "$PEM" | bash "$HOOK" 2>&1); rc=$?
[ "$rc" = 2 ] && PASS=$((PASS+1)) || { FAIL=$((FAIL+1)); echo "  FAIL: notebook_path should be read (got $rc)"; }

# T1 (AC-1.1): each tool is checked on ITS OWN field. A secret notebook_path next to a harmless
# file_path used to pass because file_path won the first-non-empty race.
for pair in 'NotebookEdit|notebook_path|file_path' 'Grep|path|file_path' 'Read|file_path|notebook_path'; do
  IFS='|' read -r T OWN OTHER <<<"$pair"
  printf '{"tool_name":"%s","tool_input":{"%s":"backend/.%s","%s":"src/ok.txt"}}' "$T" "$OWN" "$E" "$OTHER" | bash "$HOOK" >/dev/null 2>&1; rc=$?
  [ "$rc" = 2 ] && PASS=$((PASS+1)) || { FAIL=$((FAIL+1)); echo "  FAIL: $T secret $OWN + harmless $OTHER should be blocked (got $rc)"; }
  # the other way round: the tool's own field is harmless, a stray secret in a foreign field is not its path
  printf '{"tool_name":"%s","tool_input":{"%s":"src/ok.txt","%s":"backend/.%s"}}' "$T" "$OWN" "$OTHER" "$E" | bash "$HOOK" >/dev/null 2>&1; rc=$?
  [ "$rc" = 0 ] && PASS=$((PASS+1)) || { FAIL=$((FAIL+1)); echo "  FAIL: $T harmless $OWN + foreign secret $OTHER should pass (got $rc)"; }
done

echo
echo "pre-file-guard: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
