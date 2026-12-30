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
#   - the security guard scripts are present and executable. On Codex (codex-hooks.py beside
#     this script) they are the ones the Codex runtime reports enabled and trusted for this
#     project — the plugin's or the project's — and a runtime that cannot be asked is a FAIL.
#   - the done gate's forge-state.py resolves and, for the Codex native package, verifies
#     (WellForge projects only).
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

PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(pwd)}"
IN_PROJECT=0
{ [ -d "$PROJECT_DIR/specs" ] || [ -d "$PROJECT_DIR/.forge" ]; } && IN_PROJECT=1

# ── Codex: the guards the RUNTIME runs, not the ones beside this script ──────────────────
# Claude Code runs the hooks of the plugin this script belongs to, so $HOOKS above is the
# truth there. Codex is different: this script is the copy `$wf-setup` put in the project
# (.codex/wellforge/scripts/, or the plugin's payload copy), the guards normally come from the
# Codex plugin's own install, and a project's .codex/hooks.json only counts once the project
# and its hooks are trusted. Up to 2.84.0 the preflight looked only for project-local hooks
# and FAILed a native install that was guarding fine. Now codex-hooks.py (shipped beside this
# script for Codex only) asks the runtime (`codex app-server` hooks/list) which WellForge
# hooks it would run here, from where, enabled and trusted — and the checks below read those.
#
# Codex mode is decided by WHERE this script is installed (every Codex copy lives in a
# .codex/wellforge/scripts/ directory), never by the helper being present: a copy whose helper
# was deleted must not fall back to the file-presence check, it must FAIL.
CODEX_HELPER="$SELF_DIR/codex-hooks.py"
CODEX=0
case "$SELF_DIR" in */.codex/wellforge/scripts) CODEX=1 ;; esac
[ -f "$CODEX_HELPER" ] && CODEX=1
EFFECTIVE=""; EFFECTIVE_ERR=""; EFFECTIVE_RC=0
if [ "$CODEX" = 1 ] && [ ! -f "$CODEX_HELPER" ]; then
  EFFECTIVE_RC=66; EFFECTIVE_ERR="codex-hooks.py is missing beside this script ($SELF_DIR)"
elif [ "$CODEX" = 1 ]; then
  CODEX_ROOT=$(git -C "$PROJECT_DIR" rev-parse --show-toplevel 2>/dev/null || printf '%s' "$PROJECT_DIR")
  if command -v python3 >/dev/null 2>&1; then
    # The session's directory when a hook started us (run-hook.sh exports it): a
    # subdirectory's .codex/config.toml can change which hooks run there. One query, both
    # streams kept (a second query could answer differently, and costs up to its timeout).
    CODEX_CWD=${WELLFORGE_SESSION_CWD:-$(pwd -P)}
    EFF_ERRF=$(mktemp "${TMPDIR:-/tmp}/wf-preflight.XXXXXX") || EFF_ERRF=/dev/null
    EFFECTIVE=$(python3 -I "$CODEX_HELPER" effective --root "$CODEX_ROOT" --cwd "$CODEX_CWD" 2>"$EFF_ERRF"); EFFECTIVE_RC=$?
    if [ "$EFFECTIVE_RC" -ne 0 ]; then
      EFFECTIVE_ERR=$(tail -1 "$EFF_ERRF" 2>/dev/null)
      EFFECTIVE=""
    fi
    [ "$EFF_ERRF" = /dev/null ] || rm -f "$EFF_ERRF"
  else
    EFFECTIVE_RC=127; EFFECTIVE_ERR="python3 not found"
  fi
  # The hooks directory a guard is delivered from: "<source> <dir>", or "none -".
  effective_of() { # <hook>
    local line
    while IFS= read -r line; do
      case "$line" in "hook $1 "*) printf '%s\n' "${line#hook "$1" }"; return 0 ;; esac
    done <<EOF_EFFECTIVE
$EFFECTIVE
EOF_EFFECTIVE
    printf 'none -\n'
  }
  # The parser check below sources the library from where pre-bash-guard is delivered.
  case "$(effective_of pre-bash-guard)" in
    native\ * | project\ *) HOOKS="$(effective_of pre-bash-guard)"; HOOKS="${HOOKS#* }/scripts" ;;
    *) HOOKS="$PLUGIN_DIR/hooks/scripts" ;;
  esac
fi
LIB="$HOOKS/lib/guard-input.sh"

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
  add "  FAIL  required tools ${MISSING_TOOLS// /, } not on PATH — the guards cannot apply their rules   fix: restore the system directories (/usr/bin, /bin) on PATH, then restart the session"
  FAILS=$((FAILS + 1))
else
  add "  OK    required tools grep, sed, awk, basename, dirname, cat, git"
fi

# ── 3. hook scripts ───────────────────────────────────────────────────────────
# Codex first: which source the runtime delivers each security guard from (3a), then the
# same present-and-executable check against THAT directory. Claude: this plugin's hooks.
GUARD_DIR() { # <guard> -> the scripts dir it runs from
  if [ "$CODEX" = 1 ]; then
    local e; e=$(effective_of "$1")
    case "$e" in none\ *) printf '\n' ;; *) printf '%s/scripts\n' "${e#* }" ;; esac
  else
    printf '%s\n' "$HOOKS"
  fi
}
if [ "$CODEX" = 1 ]; then
  if [ "$EFFECTIVE_RC" -ne 0 ]; then
    if [ "$EFFECTIVE_RC" = 66 ]; then
      add "  FAIL  hook delivery  cannot ask the Codex runtime which hooks it runs here: $EFFECTIVE_ERR   fix: re-run \$wf-setup, then restart the session"
    else
      add "  FAIL  hook delivery  the Codex runtime could not be asked which hooks it runs here (${EFFECTIVE_ERR:-exit $EFFECTIVE_RC})   fix: make codex reachable (on PATH, the Codex app, or WELLFORGE_CODEX_BIN), then restart the session"
    fi
    FAILS=$((FAILS + 1))
  else
    # Every blocking hook must be delivered: Codex trusts hooks one by one, so the two advisory
    # guards or the Stop check can be untrusted while the three main guards run.
    UNDELIVERED=""; FROM=""
    for g in pre-bash-guard pre-file-guard post-spec-guard post-test-silencer-guard subagent-decisions-guard stop-verify; do
      e=$(effective_of "$g")
      case "$e" in
        none\ *) UNDELIVERED="$UNDELIVERED $g" ;;
        *) case " $FROM " in *" ${e%% *} "*) ;; *) FROM="${FROM:+$FROM, }${e%% *}" ;; esac ;;
      esac
    done
    if [ -n "$UNDELIVERED" ]; then
      add "  FAIL  hook delivery  the Codex runtime runs no enabled, trusted WellForge${UNDELIVERED} here   fix: enable the WellForge plugin and trust its hooks in /hooks (or run \$wf-setup --hooks and trust those), then restart the session"
      FAILS=$((FAILS + 1))
    else
      add "  OK    hook delivery  the Codex runtime runs the security guards, enabled and trusted, from: $FROM"
    fi
  fi
fi
BAD=""
TOTAL=0
for g in pre-bash-guard pre-file-guard post-spec-guard; do
  GD=$(GUARD_DIR "$g")
  # On Codex a guard the runtime does not deliver is already a FAIL above (hook delivery);
  # calling its script "missing" too would send the reader to reinstall what is not broken.
  [ "$CODEX" = 1 ] && [ -z "$GD" ] && continue
  TOTAL=$((TOTAL + 1))
  [ -n "$GD" ] && [ -f "$GD/$g.sh" ] && [ -x "$GD/$g.sh" ] || BAD="$BAD $g"
done
if [ "$TOTAL" -gt 0 ] || [ "$CODEX" = 0 ]; then
  TOTAL=$((TOTAL + 1))
  [ "$HAVE_LIB" = 1 ] || BAD="$BAD lib/guard-input.sh"
  if [ -z "$BAD" ]; then
    add "  OK    hook scripts   $TOTAL/$TOTAL security guards present and executable"
  else
    add "  FAIL  hook scripts   missing or not executable:$BAD   fix: reinstall the WellForge plugin, then restart the session"
    FAILS=$((FAILS + 1))
  fi
fi

# ── 3b. the done gate's runtime (WellForge projects only) ─────────────────────
# post-spec-guard runs forge-state.py from where IT is delivered; lib/guard-input.sh
# wf_state_script resolves it (and verifies the Codex native package's copy against its
# manifest). Missing or unverified, the done gate cannot run: unattended, refuse to start.
# Codex only: the Claude Code plugin always ships forge-state.py beside its guards, and its
# preflight output stays as it was.
if [ "$IN_PROJECT" = 1 ] && [ "$CODEX" = 1 ]; then
  SD=$(GUARD_DIR post-spec-guard)
  if [ -z "$SD" ]; then
    add "  FAIL  done gate      post-spec-guard is not delivered here, so forge-state.py never runs   fix: see the hook delivery line above"
    FAILS=$((FAILS + 1))
  elif [ "$HAVE_LIB" = 1 ] && [ -f "$SD/lib/guard-input.sh" ] && (
         # shellcheck source=/dev/null
         . "$SD/lib/guard-input.sh" 2>/dev/null && type wf_state_script >/dev/null 2>&1
       ); then
    # shellcheck source=/dev/null
    STATE_OUT=$( . "$SD/lib/guard-input.sh" 2>/dev/null; wf_state_script "$SD"; rc=$?; printf '%s\n%s\n' "$rc" "${WF_STATE_PATH:-$WF_STATE_REASON}")
    STATE_RC=${STATE_OUT%%$'\n'*}; STATE_WHAT=${STATE_OUT#*$'\n'}
    if [ "$STATE_RC" = 0 ]; then
      add "  OK    done gate      forge-state.py $STATE_WHAT"
    else
      add "  FAIL  done gate      $STATE_WHAT   fix: reinstall the WellForge plugin, then restart the session"
      FAILS=$((FAILS + 1))
    fi
  else
    add "  FAIL  done gate      the delivered guards ($SD) cannot locate a verified forge-state.py (their library has no wf_state_script: a WellForge plugin before 2.84.1)   fix: update the WellForge plugin, then restart the session"
    FAILS=$((FAILS + 1))
  fi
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
