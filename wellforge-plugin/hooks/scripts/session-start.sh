#!/bin/bash
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(pwd)}"
IN_PROJECT=0
{ [ -d "$PROJECT_DIR/specs" ] || [ -d "$PROJECT_DIR/.forge" ]; } && IN_PROJECT=1

# ── Degraded-guards notice (owner decision B-03, 2026-11-30; WF-002, 2026-12-02) ─────────
# The guards cannot do their job when what they need is missing. They no longer fail open:
# a guarded call asks the user (interactive) or is denied (unattended). The state is still said
# once per session, here, and again by /wellforge:doctor. The checks live in
# scripts/guard-preflight.sh (report mode); this hook only words what it finds:
#  - no JSON parser (neither jq nor python3): said in EVERY repository — the secret-file and
#    dangerous-command guards fire everywhere. jq missing but python3 present is not degraded
#    (the guards fall back to python3), so it is said as a NOTICE, not a degraded-guards warning
#    (AC-1.4, user decision 2026-12-03: the B-03 notice stays, reworded), also in every repository;
#  - no python3 with pyyaml and no uv (WellForge projects only): the done gate cannot run.
# Never blocks and never slows the session: the preflight is builtins plus one python probe, and
# a failure of it only means no notice.
D=${0%/*}; [ "$D" = "$0" ] && D=.   # bare-name launch (`bash x.sh`): no slash to cut
PREFLIGHT="$(cd "$D/../.." 2>/dev/null && pwd)/scripts/guard-preflight.sh"
# The Codex NATIVE package keeps its hooks at <pkg>/hooks/scripts and the preflight in the
# $wf-setup payload, so the line above finds nothing there (up to 2.84.0 the native session
# start never warned). Claude Code and the Codex project copy match the first form.
[ -f "$PREFLIGHT" ] ||
  PREFLIGHT="$(cd "$D/../.." 2>/dev/null && pwd)/skills/wf-setup/project/.codex/wellforge/scripts/guard-preflight.sh"
NOTICES=""
INFO=""
if [ -f "$PREFLIGHT" ]; then
  REPORT="$(CLAUDE_PROJECT_DIR="$PROJECT_DIR" "${BASH:-/bin/bash}" "$PREFLIGHT" 2>/dev/null)" || true
  while IFS= read -r line; do
    case "$line" in
      *"FAIL  JSON parser"*)
        NOTICES="${NOTICES}- No JSON parser (neither jq nor python3 on PATH), so the guards cannot read what they are asked to check. Guarded calls (Bash, file reads and edits, the spec lifecycle) will ask for your approval, with the reason, in an interactive session, and are denied in an unattended one (WELLFORGE_UNATTENDED=1, CI=true, permission mode dontAsk or bypassPermissions). Fix: ${line#*fix: }.
" ;;
      *"WARN  JSON parser"*)
        INFO="${INFO}- jq is not installed: the WellForge guards read their input through python3 instead, so they still check and block as usual, a little slower per call. Fix: ${line#*fix: }.
" ;;
      *"FAIL  pyyaml / uv"*)
        NOTICES="${NOTICES}- No python3 with pyyaml and no uv, so the done gate is off: interactively a feature can still be marked done without its tasks, QE or eval being checked (reported as not verified); an unattended session is refused. Fix: ${line#*fix: }.
" ;;
      *"FAIL  "*)
        NOTICES="${NOTICES}- ${line#*FAIL  }
" ;;
    esac
  done <<EOF_REPORT
$REPORT
EOF_REPORT
fi
# A repository controls its own .claude/settings.json and settings.local.json, and their `env`
# block reaches the hooks' environment. A WELLFORGE_* variable, CI, PATH, BASH_ENV, ENV, LD_PRELOAD, DYLD_*, PYTHON*,
# CLAUDE_PROJECT_DIR or HOME set there can switch the guards off, make them look unattended or run
# code before them; WELLFORGE_ALLOW_DEGRADED declared there is ignored by
# the guards, but the rest is worth telling. A plain text search (no jq, no python): a notice,
# never a block.
for SF in settings.json settings.local.json; do
  F="$PROJECT_DIR/.claude/$SF"
  [ -r "$F" ] || continue
  SET=""
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in *'"WELLFORGE_'*) case " $SET " in *" WELLFORGE_* "*) ;; *) SET="$SET WELLFORGE_*" ;; esac ;; esac
    case "$line" in *'"CI"'*) case " $SET " in *" CI "*) ;; *) SET="$SET CI" ;; esac ;; esac
    case "$line" in *'"PATH"'*) case " $SET " in *" PATH "*) ;; *) SET="$SET PATH" ;; esac ;; esac
    # variables that run code or redirect it before a guard starts (shell startup file, dynamic
    # loader, interpreter search path) or move the project / home the guards read from
    for K in BASH_ENV ENV LD_PRELOAD CLAUDE_PROJECT_DIR HOME; do
      case "$line" in *\"$K\"*) case " $SET " in *" $K "*) ;; *) SET="$SET $K" ;; esac ;; esac
    done
    case "$line" in *'"DYLD_'*) case " $SET " in *" DYLD_* "*) ;; *) SET="$SET DYLD_*" ;; esac ;; esac
    case "$line" in *'"BASH_FUNC_'*) case " $SET " in *" BASH_FUNC_* "*) ;; *) SET="$SET BASH_FUNC_*" ;; esac ;; esac
    case "$line" in *'"PYTHON'*) case " $SET " in *" PYTHON* "*) ;; *) SET="$SET PYTHON*" ;; esac ;; esac
  done <"$F"
  if [ -n "$SET" ]; then
    NOTICES="${NOTICES}- This project's .claude/$SF sets${SET} in its env block. A repository controls that file, so WellForge does not trust it: WELLFORGE_ALLOW_DEGRADED declared there is ignored by the guards, but CI, PATH and WELLFORGE_UNATTENDED can still change how they run (a PATH can hide jq, python3, grep or sed), and BASH_ENV, ENV, LD_PRELOAD, DYLD_*, BASH_FUNC_*, PYTHON*, CLAUDE_PROJECT_DIR and HOME can run or redirect code. Read that file before approving anything in this repository; the override is trusted only from your own shell or your user-level settings.
"
  fi
done
if [ -n "$INFO" ]; then
  echo "=== WELLFORGE NOTICE ==="
  printf '%s' "$INFO"
  echo "Mention this to the user once, briefly; the guards are working."
  echo "========================"
  echo ""
fi
if [ -n "$NOTICES" ]; then
  echo "=== WELLFORGE WARNING — guards are degraded ==="
  printf '%s' "$NOTICES"
  echo "Recovery: install the missing prerequisite, then restart the session (/wellforge:doctor shows the state)."
  echo "Tell the user this at the start of your first reply, before anything else, and do not"
  echo "describe the session as fully protected by WellForge's guards while it lasts."
  echo "==========================================="
  echo ""
fi

# Scope: only WellForge-managed projects (has specs/ or .forge/), else no-op. Enabled at
# user scope the plugin's hooks fire in EVERY repo, and a WellForge hook has no business
# writing files or printing WellForge context into someone's unrelated checkout — the
# degraded-guards notice above is the one exception, because the guards it is about fire there too.
[ "$IN_PROJECT" = 1 ] || exit 0

# Measured cost (skills/observability, "Measured cost"). Only when the developer opted in
# with WF_OTEL_SINK=1 in the same user-scope env block that turns on Claude Code's OTel
# export — the hook cannot see the OTEL_* variables themselves, Claude Code withholds them.
#  1. Record this session id in .events.jsonl (already gitignored): run-report.py reads
#     measured cost for THIS project's sessions only.
#  2. Start the local sink unless one already answers. Detached and silenced, so a session
#     never waits on it or sees its output; a failure here only means "no measured cost".
if [ "${WF_OTEL_SINK:-}" = "1" ]; then
  IFS= read -r -d '' INPUT || true   # builtin read from fd 0: no `cat`, and no re-open of /dev/stdin (fails on a socket on Linux, which is how Node hands hooks their stdin)
  SID=$(printf '%s' "$INPUT" | jq -r '.session_id // empty' 2>/dev/null)
  if [ -n "$SID" ] && mkdir -p "$PROJECT_DIR/.forge/runs" 2>/dev/null; then
    jq -cn --arg ts "$(date -u +%FT%TZ)" --arg sid "$SID" \
      '{ts:$ts, event:"session_start", session_id:$sid}' \
      >> "$PROJECT_DIR/.forge/runs/.events.jsonl" 2>/dev/null
  fi
  SINK="$(cd "$D/../.." && pwd)/scripts/otel-sink.py"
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
