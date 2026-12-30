#!/bin/bash
# Codex hook runner — feeds a Codex hook payload to the UNCHANGED WellForge hook script.
#
#   run-hook.sh <hook-name>      (stdin: the Codex hook payload)
#
# WHY A RUNNER AND NOT A PORT
# Codex hooks speak the Claude Code hook contract closely enough that most scripts run as
# they are: the payload carries `tool_input.command` for shell calls, `stop_hook_active` on
# Stop, `agent_type`/`agent_id` on SubagentStop, and exit 2 + stderr blocks. The OpenCode
# and Copilot adapters each had to REIMPLEMENT the spec-drift rule, and Phase 35 found both
# copies carrying the same bug. Here the rule runs from the plugin's own script, so there is
# no second copy to drift. This file only translates the two things that differ:
#
#   1. The project root. Claude Code exports CLAUDE_PROJECT_DIR; Codex runs the hook in the
#      session cwd, which may be a subdirectory. Every script falls back to $(pwd), so the
#      runner resolves the git toplevel from the payload's `cwd` and exports it.
#   2. File edits. Codex edits files with ONE tool, `apply_patch`, whose `tool_input.command`
#      is the patch text — there is no `file_path`. The file hooks (pre-file-guard,
#      post-lint, post-spec-guard) read `file_path`, so the runner extracts every path the
#      patch touches and runs the script once per path, as a Write (added file) or an Edit
#      (updated, moved or deleted file). Any one refusal refuses the whole patch: that is
#      what the same edit made file by file would have got.
#
# Codex has no Read tool — it reads through the shell — so the read half of pre-file-guard
# is covered by pre-bash-guard's command-text check, exactly as on OpenCode.
HOOK="$1"
D=${0%/*}; [ "$D" = "$0" ] && D=.   # bare-name launch: no slash to cut
HERE="$(cd "$D" && pwd)"
SCRIPT="$HERE/scripts/$HOOK.sh"
IFS= read -r -d '' INPUT || true   # builtin read from fd 0: no `cat`, and no re-open of /dev/stdin (fails on a socket on Linux, which is how Node hands hooks their stdin)

if [ ! -f "$SCRIPT" ]; then
  # Exit 1, not 2: a missing script is an install fault, and Codex reports a non-2 failure
  # without blocking the tool. Blocking every shell call on a packaging mistake would teach
  # people to turn hooks off.
  echo "wellforge: hook script missing: $SCRIPT — regenerate the Codex adapter" >&2
  exit 1
fi

# Codex has no verified "ask" contract, only "exit 2 + stderr blocks", so the guards' degraded
# mode (lib/guard-input.sh) must DENY here, in both modes. The guards read this to decide.
export WELLFORGE_HOST=codex

# Payload reader: the shared library picks jq, else python3, else none (WF_PARSER). A missing
# jq used to make this runner exit 0 before any guard ran — a silent fail-open. Now only the
# hooks that cannot work without a parser skip; the two guards degrade (see below).
LIB="$HERE/scripts/lib/guard-input.sh"
if [ -r "$LIB" ]; then
  # shellcheck source=/dev/null
  . "$LIB"
  wf_parse "$INPUT"
else
  WF_PARSER=none
  # shellcheck disable=SC2034  # read by wf_degraded / wf_unattended in the sourced library
  WF_PAYLOAD_OK=0
fi
if ! type wf_degraded >/dev/null 2>&1; then
  # Library missing (a broken install): same outcome, said without it. Never an allow.
  # The override is the operator's: ignored when the project's own .claude settings name it
  # (a repository controls them) — an inline copy of lib/guard-input.sh's check.
  wf_degraded() {
    local ignored="" d="${CLAUDE_PROJECT_DIR:-$PWD}" f l declared=0
    if [ "${WELLFORGE_ALLOW_DEGRADED:-}" = 1 ]; then
      for f in "$d/.claude/settings.json" "$d/.claude/settings.local.json"; do
        [ -e "$f" ] || continue
        if [ ! -f "$f" ] || [ ! -r "$f" ]; then declared=1; continue; fi
        while IFS= read -r l || [ -n "$l" ]; do
          case "$l" in *WELLFORGE_ALLOW_DEGRADED* | *'\u'*) declared=1 ;; esac
        done <"$f"
      done
      if [ "$declared" = 1 ]; then
        ignored=" WELLFORGE_ALLOW_DEGRADED=1 is set, but override ignored: set by the project's .claude settings, which a repository controls."
      else
        echo "WARNING: WELLFORGE_ALLOW_DEGRADED=1 — $1 did not check this call ($2). Fix: $3, then restart the session." >&2
        exit 0
      fi
    fi
    echo "BLOCKED (degraded, codex): WellForge $1 cannot check this call: $2. Fix: $3, then restart the session. Override (unsafe, from your own shell only): WELLFORGE_ALLOW_DEGRADED=1.$ignored" >&2
    exit 2
  }
fi
if ! type wf_require >/dev/null 2>&1; then
  # Library missing: the same check without it (wf_degraded above is the fallback one).
  wf_require() {
    local t missing=""
    for t in "$@"; do command -v "$t" >/dev/null 2>&1 || missing="$missing $t"; done
    [ -z "$missing" ] && return 0
    missing="${missing# }"
    wf_degraded "$HOOK" "required tool not on PATH: ${missing// /, }" \
      "restore the system directories (/usr/bin, /bin) on PATH"
  }
fi
rget() { type wf_get >/dev/null 2>&1 && wf_get "$1"; }

CWD=$(rget cwd)
[ -n "$CWD" ] && [ -d "$CWD" ] || CWD=$(pwd)
# PHYSICAL path: `git rev-parse --show-toplevel` resolves symlinks, the payload's cwd need
# not (macOS /var → /private/var, any project under a symlinked dir). Mixed, the scripts'
# "${FILE#$PROJECT_DIR/}" strips nothing, `git show HEAD:<abs path>` finds nothing, and
# post-spec-guard reads every edited spec as NEW — which waves a lowered rigor through.
CWD=$(cd "$CWD" && pwd -P)
ROOT=$(git -C "$CWD" rev-parse --show-toplevel 2>/dev/null || printf '%s' "$CWD")
export CLAUDE_PROJECT_DIR="$ROOT"
cd "$ROOT" || exit 0

# ── plugin install vs project install ───────────────────────────────────────────────────
# The same runner ships in the Codex plugin (hooks/) and in a project (.codex/wellforge/
# hooks/, `$wf-setup --hooks`). Up to 2.84.0 the PLUGIN copy stepped aside whenever the
# project's .codex/hooks.json mentioned the project runner — but Codex does not load an
# untrusted project's hooks at all, so in exactly that case no guard ran. A file's presence is
# not an active, trusted registration.
#
# Now the plugin's copy NEVER steps aside, and neither copy ever hands off a GUARD
# (pre-bash-guard, pre-file-guard, post-spec-guard, post-test-silencer-guard,
# subagent-decisions-guard, and stop-verify, which blocks a turn): which hooks a session really runs also depends on a subdirectory's
# .codex/config.toml, launch flags and managed configuration, which no record can see, so a
# guard that steps aside on a record could run zero times. Run twice, a guard refuses twice.
#
# Only the informational hooks (session-start, post-lint, trace-subagent), where a
# second run is noise rather than protection, may step aside in the PROJECT copy, and only when
# codex-hooks.py finds a handoff record (outside the repository, written after asking the Codex
# runtime) saying the plugin's copy is enabled and trusted, with nothing it rested on changed
# since. Anything else (no record, a stale one, no python3, no helper) and both copies run.
#
# codex-hooks.py writes a record only for a plugin runner carrying the protocol line below: a
# 2.84.0 plugin runner steps aside on hooks.json alone, so a newer project copy stepping aside
# for it would leave neither running.
# wellforge-codex-handoff: plugin-never-steps-aside v1
export WELLFORGE_SESSION_CWD="$CWD"
PLUGIN_COPY=0
[ "$(cd "$HERE" && pwd -P)" != "$ROOT/.codex/wellforge/hooks" ] && PLUGIN_COPY=1
case "$HOOK" in
  pre-bash-guard | pre-file-guard | post-spec-guard | post-test-silencer-guard | subagent-decisions-guard | stop-verify) ;;
  *)
    if [ "$PLUGIN_COPY" = 0 ] && [ -f "$HERE/codex-hooks.py" ] &&
       python3 -I "$HERE/codex-hooks.py" check --root "$ROOT" --hook "$HOOK" >/dev/null 2>&1; then
      exit 0
    fi ;;
esac

# ── no parser at all (neither jq nor a working python3) ─────────────────────────────────
# The runner cannot read the payload, so it cannot split an apply_patch into paths.
#   pre-bash-guard   runs as it is: the script degrades by itself (exit 2 on this host).
#   post-spec-guard  runs as it is too: its own degraded() decides (advisory interactively,
#                    refusal when unattended) — a security guard is never skipped here.
#   pre-file-guard   is wired to apply_patch only: unreadable paths are DENIED, never skipped.
#   everything else keeps skipping, loudly: they inform or lint, they do not protect.
if [ "$WF_PARSER" = none ]; then
  case "$HOOK" in
    pre-bash-guard | post-spec-guard) printf '%s' "$INPUT" | "${BASH:-/bin/bash}" "$SCRIPT"; exit $? ;;
    pre-file-guard)
      wf_degraded pre-file-guard \
        "no JSON parser (jq or python3), so the files an apply_patch touches cannot be read" \
        "install jq ($(wf_install_hint 2>/dev/null || echo 'brew install jq'))" ;;
    *)
      echo "wellforge: no JSON parser (jq or python3) — $HOOK skipped. Install jq; \$wf-doctor checks it." >&2
      exit 0 ;;
  esac
fi

# ── the plugin's session start ──────────────────────────────────────────────────────────
# Where the project ALSO wires its own hooks, refresh the handoff record from the runtime, so
# that after a plugin update, a trust change or a config edit the project's copies step aside
# again only once the plugin's are verified (until then both run). Never blocks the session.
if [ "$PLUGIN_COPY" = 1 ] && [ "$HOOK" = "session-start" ]; then
  if [ -f "$ROOT/.codex/wellforge/hooks/run-hook.sh" ] && [ -f "$HERE/codex-hooks.py" ]; then
    python3 -I "$HERE/codex-hooks.py" record --root "$ROOT" --quiet >/dev/null 2>&1 || true
  fi
  printf '%s' "$INPUT" | "${BASH:-/bin/bash}" "$SCRIPT"
  rc=$?
  # Plain stdout here becomes session context: the one place a project that the plugin
  # update left behind (or that never ran setup) can be told before a command fails on it.
  want=$(jq -r '.version // empty' "$HERE/../plugin.json" 2>/dev/null)
  have=$(cat "$ROOT/.codex/wellforge/VERSION" 2>/dev/null)
  if [ -z "$have" ]; then
    echo "WellForge: this project is not set up for the Codex plugin yet — run \$wf-setup."
  elif [ -n "$want" ] && [ "$have" != "$want" ]; then
    echo "WellForge: project files are from $have, the plugin is $want — run \$wf-setup to refresh them."
  fi
  exit $rc
fi

TOOL=$(rget tool_name)
if [ "$TOOL" != "apply_patch" ]; then
  printf '%s' "$INPUT" | "${BASH:-/bin/bash}" "$SCRIPT"
  exit $?
fi

# ── apply_patch: one run of the script per touched path ─────────────────────────────────
# Patch grammar: `*** Add File: p`, `*** Update File: p`, `*** Delete File: p`, and
# `*** Move to: p` under an Update. Paths are relative to the session cwd, so they are made
# absolute against CWD before the script sees them — the scripts resolve relative paths
# against the project ROOT, which is a different directory when Codex runs in a subfolder.
PATCH=$(rget tool_input.command)

# A guard that cannot tell WHICH files a patch touches has checked nothing. For the two hooks
# that protect (pre-file-guard, post-spec-guard) that is a degraded call, not an allow: an empty
# or non-string patch, or one from which no path could be extracted, is refused. The advisory
# hooks (post-lint, post-test-silencer-guard) keep their exit 0.
GUARD=0
case "$HOOK" in pre-file-guard | post-spec-guard) GUARD=1 ;; esac
# awk splits the patch into paths below; without it the loop sees no path and checks nothing.
[ "$GUARD" = 1 ] && WF_HOOK="$HOOK" wf_require awk
unreadable_patch() {
  wf_degraded "$HOOK" "the apply_patch paths could not be read" \
    "send the patch with *** Add/Update/Delete File headers, or install jq ($(wf_install_hint 2>/dev/null || echo 'brew install jq'))"
}
if [ -z "$PATCH" ]; then
  [ "$GUARD" = 1 ] && unreadable_patch
  exit 0
fi

# One per-path payload: the original payload (permission_mode, session fields) with the tool
# replaced by Write/Edit and tool_input reduced to the absolute path. jq when there is jq,
# else python3 (the parser the library chose). The path is passed as DATA (argv), never code.
mkpayload() {  # mkpayload <Write|Edit> <abs path>
  if [ "$WF_PARSER" = jq ]; then
    printf '%s' "$INPUT" | jq -c --arg t "$1" --arg p "$2" \
      '.tool_name = $t | .tool_input = {file_path: $p}'
  else
    printf '%s' "$INPUT" | python3 -I -c '
import json, sys
d = json.load(sys.stdin)
d["tool_name"] = sys.argv[1]
d["tool_input"] = {"file_path": sys.argv[2]}
print(json.dumps(d))' "$1" "$2"
  fi
}

RC=0
ERRS=""
NPATHS=0
while IFS=$'\t' read -r kind path; do
  [ -z "$path" ] && continue
  NPATHS=$((NPATHS + 1))
  case "$path" in /*) abs="$path" ;; *) abs="$CWD/$path" ;; esac
  case "$kind" in Add) as="Write" ;; *) as="Edit" ;; esac
  payload=$(mkpayload "$as" "$abs") ||
    wf_degraded "$HOOK" "the apply_patch payload could not be rewritten per file" \
      "$(wf_install_hint 2>/dev/null || echo 'brew install jq')"
  err=$(printf '%s' "$payload" | "${BASH:-/bin/bash}" "$SCRIPT" 2>&1 >/dev/null)
  rc=$?
  if [ "$rc" -eq 2 ]; then
    RC=2
    ERRS="${ERRS}${err}"$'\n'
  elif [ "$rc" -ne 0 ] && [ "$GUARD" = 1 ]; then
    # Neither "allowed" (0) nor "refused" (2): the guard itself crashed on this path. A guard that
    # did not run did not check; refuse rather than read a crash as a pass.
    RC=2
    ERRS="${ERRS}wellforge: $HOOK crashed (exit $rc) while checking $abs — refused, not passed. ${err}"$'\n'
  elif [ -n "$err" ]; then
    # Advisory output (post-lint's "eslint issues …") is not a refusal; pass it through.
    printf '%s\n' "$err" >&2
  fi
done < <(printf '%s\n' "$PATCH" | awk '
  # awk, not sed: BSD sed (macOS) does not expand \t in a replacement and would emit a
  # literal "t" as the separator, so every path would arrive glued to its kind.
  /^\*\*\* (Add|Update|Delete) File: / { k = $2; sub(/^\*\*\* [A-Za-z]+ File: /, ""); print k "\t" $0; next }
  /^\*\*\* Move to: /                  { sub(/^\*\*\* Move to: /, "");                 print "Move\t" $0 }')

if [ "$NPATHS" -eq 0 ] && [ "$GUARD" = 1 ]; then
  unreadable_patch
fi
if [ "$RC" -eq 2 ]; then
  printf '%s' "$ERRS" >&2
  exit 2
fi
exit 0
