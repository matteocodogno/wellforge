#!/bin/bash
# guard-preflight.sh — can the WellForge guards do their job on this machine? (WF-002)
#
#   guard-preflight.sh [--unattended] [--quiet]
#
# Checks the prerequisites the guards stand on and prints one line per check (OK / WARN / FAIL,
# with the fix) and a verdict:
#   - a JSON parser: jq, else python3 (the guards' fallback). Neither => FAIL.
#     jq missing but python3 present => WARN: the guards work, a little slower per call.
#   - pyyaml or uv, in a WellForge project only (specs/ or .forge/): the done gate needs one.
#   - the base tools the guards decide with (grep, sed, awk, basename, dirname, cat, git): one
#     missing => FAIL (the guards degrade instead of allowing everything).
#   - the security guard scripts are present and executable.
# The two advisory guards (post-test-silencer-guard, subagent-decisions-guard) are listed and
# never a FAIL.
#
# Exit codes:
#   0  every security prerequisite is met, or the session is interactive (report only: guarded
#      calls ask the user instead), or WELLFORGE_ALLOW_DEGRADED=1 (printed as a warning);
#   1  UNATTENDED and a prerequisite is missing: a launcher or CI step must not start the agent;
#   64 usage error.
# Unattended = --unattended, WELLFORGE_UNATTENDED=1, CI=true or CI=1 (the same rule as the guards' lib).
# WELLFORGE_ALLOW_DEGRADED=1 counts only when the project's own .claude settings do not mention
# it: a repository controls them, so an override from there is ignored (and said so).
#
# Needs neither jq nor python3 to run: shell builtins only, plus python3 for the pyyaml probe.
# The SessionStart hook runs it in report mode; /wellforge:doctor runs it twice.

UNATTENDED=0
QUIET=0
for arg in "$@"; do
  case "$arg" in
    --unattended) UNATTENDED=1 ;;
    --quiet)      QUIET=1 ;;
    *) echo "usage: guard-preflight.sh [--unattended] [--quiet]" >&2; exit 64 ;;
  esac
done
[ "${WELLFORGE_UNATTENDED:-}" = 1 ] && UNATTENDED=1
case "${CI:-}" in true | 1) UNATTENDED=1 ;; esac

SELF_DIR="${0%/*}"; [ "$SELF_DIR" = "$0" ] && SELF_DIR=.
PLUGIN_DIR="$(cd "$SELF_DIR/.." 2>/dev/null && pwd)"
HOOKS="$PLUGIN_DIR/hooks/scripts"
LIB="$HOOKS/lib/guard-input.sh"

PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(pwd)}"
IN_PROJECT=0
{ [ -d "$PROJECT_DIR/specs" ] || [ -d "$PROJECT_DIR/.forge" ]; } && IN_PROJECT=1

# The override is the operator's say-so (their own shell or user-level settings). When the
# project's .claude settings mention it, a repository set it, and it does not count.
OVERRIDE=0; OVERRIDE_IGNORED=0
if [ "${WELLFORGE_ALLOW_DEGRADED:-}" = 1 ]; then
  OVERRIDE=1
  for SF in "$PROJECT_DIR/.claude/settings.json" "$PROJECT_DIR/.claude/settings.local.json"; do
    [ -e "$SF" ] || continue
    if [ ! -f "$SF" ] || [ ! -r "$SF" ]; then OVERRIDE_IGNORED=1; continue; fi
    while IFS= read -r SL || [ -n "$SL" ]; do
      case "$SL" in *WELLFORGE_ALLOW_DEGRADED* | *'\u'*) OVERRIDE_IGNORED=1 ;; esac
    done <"$SF"
  done
  [ "$OVERRIDE_IGNORED" = 1 ] && OVERRIDE=0
fi

LINES=""      # report lines, printed unless --quiet
FAILS=0
add() { LINES="${LINES}$1
"; }

HINT='brew install jq'
case "${OSTYPE:-}" in darwin*) ;; *) HINT='apt-get install jq (or your package manager)' ;; esac

# ── 1. JSON parser ────────────────────────────────────────────────────────────
HAVE_LIB=0
if [ -f "$LIB" ]; then
  # shellcheck source=/dev/null
  . "$LIB" 2>/dev/null && HAVE_LIB=1
fi
if [ "$HAVE_LIB" = 1 ]; then
  HINT="$(wf_install_hint)"
  wf_parse '{}'
  PARSER="$WF_PARSER"
else
  PARSER=none
  command -v jq >/dev/null 2>&1 && PARSER=jq
  [ "$PARSER" = none ] && command -v python3 >/dev/null 2>&1 && PARSER=python
fi
case "$PARSER" in
  jq)     add "  OK    JSON parser    jq" ;;
  python) add "  WARN  JSON parser    jq not found; the guards use python3 instead (works, slower per call)   fix: $HINT, then restart the session" ;;
  none)   add "  FAIL  JSON parser    neither jq nor python3 — guards cannot read their input   fix: $HINT, then restart the session"
          FAILS=$((FAILS + 1)) ;;
esac

# ── 2. pyyaml / uv (WellForge projects only) ──────────────────────────────────
if [ "$IN_PROJECT" = 1 ]; then
  # probed from / — python puts the cwd first on sys.path for -c, so in the project a
  # repository's own yaml.py would run
  if command -v python3 >/dev/null 2>&1 && (cd / && python3 -c 'import yaml') >/dev/null 2>&1; then
    add "  OK    pyyaml / uv    pyyaml"
  elif command -v uv >/dev/null 2>&1; then
    add "  OK    pyyaml / uv    uv"
  else
    add "  FAIL  pyyaml / uv    no python3 with pyyaml and no uv — the done gate cannot read frontmatter   fix: brew install uv (or pip install pyyaml for the python3 on PATH), then restart the session"
    FAILS=$((FAILS + 1))
  fi
fi

# ── 2b. base tools the guards decide with ─────────────────────────────────────
# The rules are `echo | grep` / `sed` / `awk`; with one missing every test is false and the guard
# would allow everything, so the guards degrade (wf_require) and the preflight says FAIL.
MISSING_TOOLS=""
for T in grep sed awk basename dirname cat git; do
  command -v "$T" >/dev/null 2>&1 || MISSING_TOOLS="$MISSING_TOOLS $T"
done
if [ -n "$MISSING_TOOLS" ]; then
  MISSING_TOOLS="${MISSING_TOOLS# }"
  add "  FAIL  required tools ${MISSING_TOOLS// /, } not on PATH — the guards cannot apply their rules   fix: install ${MISSING_TOOLS} (brew install / apt-get install) or remove what hides it from PATH, then restart the session"
  FAILS=$((FAILS + 1))
else
  add "  OK    required tools grep, sed, awk, basename, dirname, cat, git"
fi

# ── 3. hook scripts ───────────────────────────────────────────────────────────
BAD=""
TOTAL=0
for g in pre-bash-guard pre-file-guard post-spec-guard; do
  TOTAL=$((TOTAL + 1))
  [ -f "$HOOKS/$g.sh" ] && [ -x "$HOOKS/$g.sh" ] || BAD="$BAD $g"
done
TOTAL=$((TOTAL + 1))
[ "$HAVE_LIB" = 1 ] || BAD="$BAD lib/guard-input.sh"
if [ -z "$BAD" ]; then
  add "  OK    hook scripts   $TOTAL/$TOTAL security guards present and executable"
else
  add "  FAIL  hook scripts   missing or not executable:$BAD   fix: reinstall the WellForge plugin, then restart the session"
  FAILS=$((FAILS + 1))
fi
add "  advisory: post-test-silencer-guard, subagent-decisions-guard stay advisory without jq"

# ── verdict ───────────────────────────────────────────────────────────────────
RC=0
IGN_NOTE=""
[ "$OVERRIDE_IGNORED" = 1 ] && [ "$FAILS" != 0 ] && IGN_NOTE=" — WELLFORGE_ALLOW_DEGRADED=1 is set, but override ignored: set by the project's .claude settings, which a repository controls"
if [ "$FAILS" = 0 ]; then
  VERDICT="verdict: ALLOW — every security prerequisite is met"
elif [ "$OVERRIDE" = 1 ]; then
  VERDICT="verdict: ALLOW (override) — WARNING: WELLFORGE_ALLOW_DEGRADED=1 accepts running with degraded security (unsafe); fix the FAIL lines above, then restart the session"
elif [ "$UNATTENDED" = 1 ]; then
  VERDICT="verdict: REFUSE — an unattended session would run with degraded security (override, unsafe, from your own shell only: WELLFORGE_ALLOW_DEGRADED=1)$IGN_NOTE"
  RC=1
else
  VERDICT="verdict: REPORT — interactive session: guarded calls will ask for your approval until the FAIL lines above are fixed$IGN_NOTE"
fi

if [ "$QUIET" = 1 ]; then
  printf '%s\n' "$VERDICT"
else
  MODE=interactive; [ "$UNATTENDED" = 1 ] && MODE=unattended
  printf 'WellForge guard preflight (%s)\n' "$MODE"
  printf '%s' "$LINES"
  if [ "$FAILS" != 0 ] && [ "$OVERRIDE" = 1 ]; then
    printf 'WARNING: WELLFORGE_ALLOW_DEGRADED=1 is set — the checks above are overridden (unsafe).\n'
  fi
  printf '%s\n' "$VERDICT"
fi
exit "$RC"
