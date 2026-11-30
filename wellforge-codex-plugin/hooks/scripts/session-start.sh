#!/bin/bash
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(pwd)}"
IN_PROJECT=0
{ [ -d "$PROJECT_DIR/specs" ] || [ -d "$PROJECT_DIR/.forge" ]; } && IN_PROJECT=1

# ── Fail-open notice (owner decision B-03, 2026-11-30) ────────────────────────────────
# The guards fail OPEN when what they need is missing, which is right as a fallback and
# invisible as a state. Said once per session, here, and again by /wellforge:doctor:
#  - no jq: every guard reads its input with jq and allows everything without it — the
#    secret-file and dangerous-command guards included, which fire in EVERY repository,
#    so this one is said everywhere, not only in WellForge projects;
#  - no python3 with pyyaml and no uv (WellForge projects only): the done gate cannot read
#    frontmatter, so post-spec-guard lets any `status: done` through as "not verified".
# Plain checks only — this must work on exactly the machine that lacks jq.
NOTICES=""
if ! command -v jq >/dev/null 2>&1; then
  NOTICES="${NOTICES}- jq is not installed, so EVERY WellForge guard is off in this session: secret files, dangerous commands and the spec lifecycle are not checked (each guard allows everything without jq). Fix: brew install jq (or your package manager), then restart the session.
"
fi
if [ "$IN_PROJECT" = 1 ] && ! python3 -c "import yaml" >/dev/null 2>&1 \
   && ! command -v uv >/dev/null 2>&1; then
  NOTICES="${NOTICES}- No python3 with pyyaml and no uv, so the done gate is off: a feature can be marked done without its tasks, QE or eval being checked. Fix: install uv (brew install uv), or pip install pyyaml for the python3 on PATH.
"
fi
if [ -n "$NOTICES" ]; then
  echo "=== WELLFORGE WARNING — guards are off ==="
  printf '%s' "$NOTICES"
  echo "Tell the user this at the start of your first reply, before anything else, and do not"
  echo "describe the session as protected by WellForge's guards while it lasts."
  echo "==========================================="
  echo ""
fi

# Scope: only WellForge-managed projects (has specs/ or .forge/), else no-op. Enabled at
# user scope the plugin's hooks fire in EVERY repo, and a WellForge hook has no business
# writing files or printing WellForge context into someone's unrelated checkout — the
# fail-open notice above is the one exception, because the guards it is about fire there too.
[ "$IN_PROJECT" = 1 ] || exit 0

# Measured cost (skills/observability, "Measured cost"). Only when the developer opted in
# with WF_OTEL_SINK=1 in the same user-scope env block that turns on Claude Code's OTel
# export — the hook cannot see the OTEL_* variables themselves, Claude Code withholds them.
#  1. Record this session id in .events.jsonl (already gitignored): run-report.py reads
#     measured cost for THIS project's sessions only.
#  2. Start the local sink unless one already answers. Detached and silenced, so a session
#     never waits on it or sees its output; a failure here only means "no measured cost".
if [ "${WF_OTEL_SINK:-}" = "1" ]; then
  INPUT=$(cat 2>/dev/null)
  SID=$(printf '%s' "$INPUT" | jq -r '.session_id // empty' 2>/dev/null)
  if [ -n "$SID" ] && mkdir -p "$PROJECT_DIR/.forge/runs" 2>/dev/null; then
    jq -cn --arg ts "$(date -u +%FT%TZ)" --arg sid "$SID" \
      '{ts:$ts, event:"session_start", session_id:$sid}' \
      >> "$PROJECT_DIR/.forge/runs/.events.jsonl" 2>/dev/null
  fi
  SINK="$(cd "$(dirname "$0")/../.." && pwd)/scripts/otel-sink.py"
  if command -v python3 >/dev/null 2>&1 && [ -f "$SINK" ]; then
    (python3 -I "$SINK" ensure </dev/null >/dev/null 2>&1 &)
  fi
fi

echo "=== SESSION CONTEXT ==="
echo "## Git status"
git -C "$PROJECT_DIR" status --short 2>/dev/null || echo "(not a git repo)"
echo ""
echo "## Recent commits"
git -C "$PROJECT_DIR" log --oneline -5 2>/dev/null || echo "(no commits)"
echo ""
echo "## Branch"
git -C "$PROJECT_DIR" branch --show-current 2>/dev/null
echo ""
if [ -f "$PROJECT_DIR/.claude/context/glossary.md" ]; then
  echo "## Domain glossary"
  cat "$PROJECT_DIR/.claude/context/glossary.md"
  echo ""
fi
echo "## Monorepo services"
for dir in "$PROJECT_DIR"/*/; do
  name=$(basename "$dir")
  if [ -f "$dir/pom.xml" ]; then echo "- $name (Kotlin/Spring Boot)"
  elif [ -f "$dir/package.json" ]; then echo "- $name (Node/TypeScript)"
  fi
done
echo "======================="
