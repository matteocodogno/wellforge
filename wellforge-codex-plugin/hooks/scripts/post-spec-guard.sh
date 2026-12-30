#!/bin/bash
# PostToolUse guard — the lifecycle rules that were only ever prompt promises.
#
# Every command was rewritten so that ONLY /wellforge:done writes `status: done` and ONLY
# /wellforge:promote raises `rigor:`. Nothing enforced it: one Edit to a spec's frontmatter
# flips either field, and the "single guarded place" stops being single the first time
# anyone (model or human) takes the shortcut. stop-verify.sh already enforces the drift rule
# mechanically; this is the same move for the other two.
#
# WHAT THIS HOOK CAN AND CANNOT DO — read before trusting it.
# PostToolUse fires AFTER the write. It cannot prevent the edit; it can only refuse to let
# the turn proceed and tell Claude to put the file back. So the message always names the
# revert explicitly. A PreToolUse hook could block first, but it would have to parse the
# proposed content out of the tool input for three different tools (Write/Edit/MultiEdit)
# and reason about a patch it cannot apply — far more ways to be wrong, on a rule whose
# violation is cheap to undo. Detect-and-revert is the honest trade.
#
# Exit 2 + stderr everywhere, like the other four hooks. JSON `decision: block` output would
# render marginally nicer for the multi-line gate list, but a hook that speaks two failure
# protocols is one more thing to get wrong, and uniformity is worth more than prettiness.
IFS= read -r -d '' INPUT || true   # builtin read from fd 0: no `cat`, and no re-open of /dev/stdin (fails on a socket on Linux, which is how Node hands hooks their stdin)
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(pwd)}"

{ [ -d "$PROJECT_DIR/specs" ] || [ -d "$PROJECT_DIR/.forge" ]; } || exit 0

# Payload reader: jq, else python3 (lib/guard-input.sh). A guard that cannot read its payload
# or cannot run the done gate must not pass quietly when NOBODY can be asked: unattended, it
# refuses (exit 2) and names the prerequisite and the recovery; interactive, it stays advisory
# as it always was. This is a PostToolUse hook, so there is no "ask" here (a PreToolUse contract).
D=${0%/*}; [ "$D" = "$0" ] && D=.   # bare-name launch (`bash x.sh`): no slash to cut
LIB="$D/lib/guard-input.sh"
if [ -r "$LIB" ]; then
  # shellcheck source=/dev/null
  . "$LIB"
  wf_parse "$INPUT"
else  # cannot load the shared reader: only the operator's env signals decide
  WF_PARSER=none; WF_PAYLOAD_OK=0
  wf_unattended() { [ "${WELLFORGE_UNATTENDED:-}" = 1 ] || [ "${CI:-}" = true ] || [ "${CI:-}" = 1 ]; }
  wf_get() { return 0; }
  # inline copy of lib/guard-input.sh's wf_override_declared: the override is the operator's, and
  # does not count when the project's own .claude settings (which a repository controls) name it
  wf_override_declared() {
    local d="${CLAUDE_PROJECT_DIR:-$PWD}" f l
    for f in "$d/.claude/settings.json" "$d/.claude/settings.local.json"; do
      [ -e "$f" ] || continue
      { [ -f "$f" ] && [ -r "$f" ]; } || return 0
      while IFS= read -r l || [ -n "$l" ]; do
        case "$l" in *WELLFORGE_ALLOW_DEGRADED* | *'\u'*) return 0 ;; esac
      done <"$f"
    done
    return 1
  }
fi

# degraded <what is missing> <fix> <advisory text>
degraded() {
  local ignored=""
  if [ "${WELLFORGE_ALLOW_DEGRADED:-}" = 1 ]; then
    if wf_override_declared; then
      ignored=" WELLFORGE_ALLOW_DEGRADED=1 is set, but override ignored: set by the project's .claude settings, which a repository controls."
    else
      echo "WARNING: WELLFORGE_ALLOW_DEGRADED=1 — post-spec-guard did not verify this edit ($1). Fix: $2, then restart the session." >&2
      exit 0
    fi
  fi
  if wf_unattended; then
    echo "BLOCKED by post-spec-guard (degraded, unattended): cannot verify this lifecycle edit: $1." >&2
    echo "  An unattended session refuses what it cannot check. The edit is already written —" >&2
    echo "  PostToolUse runs after the tool — so REVERT it, or fix the prerequisite and redo it." >&2
    echo "  Fix: $2, then restart the session. Override (unsafe, from your own shell only): WELLFORGE_ALLOW_DEGRADED=1.$ignored" >&2
    exit 2
  fi
  echo "post-spec-guard: $3. Fix: $2, then restart the session.${ignored:+ —$ignored}" >&2
  exit 0
}

if [ "$WF_PARSER" = none ]; then
  degraded "no JSON parser (jq or python3)" "$(wf_install_hint 2>/dev/null || echo 'install jq or python3')" \
    "no JSON parser (jq or python3) — lifecycle guard skipped (advisory)"
fi
if [ "$WF_PAYLOAD_OK" != 1 ]; then
  degraded "the hook payload could not be read (not a JSON object)" "$(wf_install_hint 2>/dev/null || echo 'install jq or python3')" \
    "hook payload unreadable — lifecycle guard skipped (advisory)"
fi

# NotebookEdit sends `notebook_path`; without it this hook matches the tool and then
# reads nothing, which is a matcher that only looks like coverage.
FILE=$(wf_get tool_input.file_path)
[ -n "$FILE" ] || FILE=$(wf_get tool_input.notebook_path)
[ -z "$FILE" ] && exit 0

# Only a spec's or a brief's own frontmatter carries these fields — plus tasks.md, whose
# CREATION is gated on its upstream (rule 0 below).
case "$FILE" in
  */specs/*/spec.md|specs/*/spec.md|*/specs/*/brief.md|specs/*/brief.md) ;;
  */specs/*/tasks.md|specs/*/tasks.md) ;;
  *) exit 0 ;;
esac
[ -f "$FILE" ] || exit 0

# The rules below read frontmatter with awk/sed and compare against HEAD with git: a PATH that
# hides one of them (a project's .claude/settings.json env.PATH can) would read every field as
# empty and wave the edit through. A missing tool is a degraded guard, like a missing parser.
MISSING_TOOLS=""
for T in awk cat sed basename dirname git; do
  command -v "$T" >/dev/null 2>&1 || MISSING_TOOLS="$MISSING_TOOLS $T"
done
if [ -n "$MISSING_TOOLS" ]; then
  MISSING_TOOLS="${MISSING_TOOLS# }"
  degraded "required tool not on PATH: ${MISSING_TOOLS// /, }" \
    "restore the system directories (/usr/bin, /bin) on PATH" \
    "required tool not on PATH (${MISSING_TOOLS// /, }) — lifecycle guard skipped (advisory)"
fi

REL="${FILE#"$PROJECT_DIR"/}"
SLUG=$(basename "$(dirname "$FILE")")

# ── frontmatter field extraction (the two scalars, no YAML parser needed) ───────
# Two shapes this used to miss, both valid YAML and both meaning exactly what they look
# like: `status: 'done'` (quoted scalar — the old matcher returned `'done'`, which equals
# no known status, so every rule comparing against `done` silently did not fire) and
# `status:done` (no space — `$1` was then the whole token, so the field read as empty and
# the guard saw "nothing we police changed"). Either one was a bypass by typography.
field() {  # field <name> <text>
  printf '%s' "$2" | awk -v key="$1" '
    BEGIN { infm = 0 }
    /^---[[:space:]]*$/ { infm++; if (infm > 1) exit; next }
    infm == 1 && index($0, key":") == 1 {
      v = substr($0, length(key) + 2)
      sub(/^[[:space:]]+/, "", v)          # `status:   done`
      sub(/[[:space:]]+#.*$/, "", v)       # trailing comment
      gsub(/^["\047]|["\047]$/, "", v)     # `status: "done"` / `status: \047done\047`
      sub(/[[:space:]]+$/, "", v)
      print v; exit
    }'
}

# ── 0. a NEW tasks.md needs an approved upstream ───────────────────────────────
# /wellforge:tasks states the rule (commands/tasks.md step 2) and only the prompt kept it:
# at production a task list derives from an APPROVED plan, at mvp from an APPROVED spec,
# and a spike has no tasks.md at all. The eval case that checked it scored 1.00 with and
# without the plugin — base Claude already obeys — so it was paid for on every release and
# measured nothing. The rule is mechanical, so it lives here, free and deterministic.
#
# Only CREATION is gated (no version at HEAD). Re-syncing an existing tasks.md after drift
# is the drift rule's own remedy, and blocking it would dead-end the feature.
if [ "$(basename "$FILE")" = "tasks.md" ]; then
  # `./`: REL is relative to the project, which may be a subdirectory of its repository;
  # a bare `HEAD:<path>` is read from the repository root and never found there.
  git -C "$PROJECT_DIR" cat-file -e "HEAD:./$REL" 2>/dev/null && exit 0
  DIR=$(dirname "$FILE")
  SPEC_TEXT=$(cat "$DIR/spec.md" 2>/dev/null || true)
  TIER=$(field rigor "$SPEC_TEXT")
  if [ -z "$TIER" ]; then   # project default, same precedence as forge-state.py
    for m in manifest.json adoption.json; do
      [ -f "$PROJECT_DIR/.forge/$m" ] || continue
      if command -v jq >/dev/null 2>&1; then
        TIER=$(jq -r '.rigor // empty' "$PROJECT_DIR/.forge/$m" 2>/dev/null)
      else
        TIER=$(python3 -I -c 'import json,sys
try:
    r = json.load(open(sys.argv[1])).get("rigor")
    print(r if isinstance(r, str) else "")
except Exception:
    pass' "$PROJECT_DIR/.forge/$m" 2>/dev/null)
      fi
      [ -n "$TIER" ] && break
    done
  fi
  TIER="${TIER:-production}"
  upstream_ok() { case "$1" in approved|in-progress|done) return 0 ;; *) return 1 ;; esac; }
  tasks_refuse() {
    echo "BLOCKED by post-spec-guard: $1" >&2; shift
    for line in "$@"; do echo "  $line" >&2; done
    echo "  The file is already written — PostToolUse runs after the tool. DELETE it:" >&2
    echo "      rm \"$FILE\"" >&2
    exit 2
  }
  case "$TIER" in
    spike)
      tasks_refuse "$SLUG is a spike — a spike has no tasks.md" \
        "It has brief.md and builds in the main loop: /wellforge:spike $SLUG" \
        "To graduate it: /wellforge:promote $SLUG --to mvp" ;;
    mvp)
      ST=$(field status "$SPEC_TEXT")
      upstream_ok "$ST" || tasks_refuse "tasks.md created for $SLUG (mvp) but spec.md is '${ST:-missing}'" \
        "At mvp the task list derives from an APPROVED spec. Approve spec.md first." ;;
    *)
      PST=$(field status "$(cat "$DIR/plan.md" 2>/dev/null || true)")
      upstream_ok "$PST" || tasks_refuse "tasks.md created for $SLUG (production) but plan.md is '${PST:-missing}'" \
        "At production the task list derives from an APPROVED plan: /wellforge:plan $SLUG, then approve it." ;;
  esac
  exit 0
fi

AFTER=$(cat "$FILE")
# Untracked file → "before" is empty, which is how a brand-new spec reads as a creation
# rather than a transition. git show is quiet about a path that does not exist at HEAD.
BEFORE=$(git -C "$PROJECT_DIR" show "HEAD:./$REL" 2>/dev/null || true)   # ./ — see the tasks.md check

OLD_STATUS=$(field status "$BEFORE"); NEW_STATUS=$(field status "$AFTER")
OLD_RIGOR=$(field rigor "$BEFORE");   NEW_RIGOR=$(field rigor "$AFTER")
OLD_RISK=$(field risk "$BEFORE");     NEW_RISK=$(field risk "$AFTER")
# The `envelope:` block (WF-024): everything from that key to the next top-level key.
envelope_block() {
  printf '%s' "$1" | awk 'BEGIN{infm=0} /^---[[:space:]]*$/ {infm++; if (infm>1) exit; next}
    infm==1 && /^envelope:/ {on=1; print; next} infm==1 && on && /^[^[:space:]#-]/ {on=0}
    infm==1 && on {print}'
}
OLD_ENV=$(envelope_block "$BEFORE"); NEW_ENV=$(envelope_block "$AFTER")
# The native profile's authorization (WF-024 US-6): profile:, base: and the footprint: block.
native_block() {
  printf '%s' "$1" | awk 'BEGIN{infm=0} /^---[[:space:]]*$/ {infm++; if (infm>1) exit; next}
    infm==1 && /^(profile|base):/ {print; on=0; next}
    infm==1 && /^footprint:/ {on=1; print; next} infm==1 && on && /^[^[:space:]#-]/ {on=0}
    infm==1 && on {print}'
}
OLD_NAT=$(native_block "$BEFORE"); NEW_NAT=$(native_block "$AFTER")
[ "$OLD_STATUS" = "$NEW_STATUS" ] && [ "$OLD_RIGOR" = "$NEW_RIGOR" ] && [ "$OLD_RISK" = "$NEW_RISK" ] \
  && [ "$OLD_ENV" = "$NEW_ENV" ] && [ "$OLD_NAT" = "$NEW_NAT" ] && exit 0   # nothing we police changed

refuse() {
  echo "BLOCKED by post-spec-guard: $1" >&2
  shift
  for line in "$@"; do echo "  $line" >&2; done
  echo "  The edit is already written — PostToolUse runs after the tool. REVERT it:" >&2
  echo "      git -C \"$PROJECT_DIR\" checkout -- \"$REL\"    (or restore the previous frontmatter by hand)" >&2
  exit 2
}

tier_rank() { case "$1" in spike) echo 1 ;; mvp) echo 2 ;; production|"") echo 3 ;; *) echo 0 ;; esac; }

# ── 1. rigor may only ever go UP ────────────────────────────────────────────────
# A spec with NO `rigor:` is at the project default, and the default default is
# `production` (forge-state.py: project_default_tier). So ADDING `rigor: spike` to a spec
# that had none is a LOWERING, and the old `-n "$OLD_RIGOR"` test waved it through — the
# one spelling of the move that needs no edit to an existing value. tier_rank already maps
# "" to production; the guard just has to stop excluding it.
#
# The reverse is not symmetrical: REMOVING `rigor:` returns the spec to the project default,
# which may be lower than what it said. That is caught too, because NEW_RIGOR then reads ""
# and ranks as production only when the project default is production — so compare ranks
# and let tier_rank decide.
#
# Guarded by `-n "$BEFORE"`: a file with no version at HEAD is being CREATED, and creating
# a spike spec is not lowering anything. Without that, treating missing-old-rigor as
# production would refuse every new spike spec — trading one bypass for a worse false
# positive. Same carve-out, same reason, as rule 3 below.
if [ -n "$BEFORE" ] && [ "$OLD_RIGOR" != "$NEW_RIGOR" ]; then
  if [ "$(tier_rank "$NEW_RIGOR")" -lt "$(tier_rank "$OLD_RIGOR")" ]; then
    refuse "rigor lowered (${OLD_RIGOR:-unset → project default, production} -> ${NEW_RIGOR:-unset}) in $REL" \
      "Lower rigor is deferred DEBT, not a setting: the tier records what this feature was held to." \
      "  - for one cheaper run:  /wellforge:implement $SLUG --mode $NEW_RIGOR   (announced, recorded, does not change rigor:)" \
      "  - for genuinely smaller work:  a new feature at that tier" \
      "  - promote is raise-only:  /wellforge:promote $SLUG --to <higher>"
  fi
fi

# ── 1b. risk may only ever go UP (WF-024) ───────────────────────────────────────
# `risk:` is the change-risk axis, separate from rigor. Absent means standard. The agent
# implementing a feature must not be able to lower it — risk decides how much review the
# work gets — so lowering is refused exactly like rigor. Raising is always allowed, and
# creating a spec at `risk: low` lowers nothing. forge-state also never lets the declared
# value go below the risk it derives from the tasks' touch: paths. A risk an operator
# genuinely wants lower is edited by hand, outside the agent.
risk_rank() { case "$1" in low) echo 1 ;; standard|"") echo 2 ;; critical) echo 3 ;; *) echo 0 ;; esac; }
if [ -n "$BEFORE" ] && [ "$OLD_RISK" != "$NEW_RISK" ]; then
  [ "$(risk_rank "$NEW_RISK")" -eq 0 ] && refuse "'$NEW_RISK' is not a risk level ($REL)" "Valid: low, standard, critical."
  if [ "$(risk_rank "$NEW_RISK")" -lt "$(risk_rank "$OLD_RISK")" ]; then
    refuse "risk lowered (${OLD_RISK:-unset → standard} -> ${NEW_RISK:-unset → standard}) in $REL" \
      "Risk decides how much review the work gets; the agent doing the work cannot lower it." \
      "  - raising is always allowed;  an operator who means to lower it edits the file by hand"
  fi
fi

# ── 1c. the envelope may only narrow (WF-024) ───────────────────────────────────
# `envelope:` is what the operator authorized up front. Adding a preauthorized external
# operation or raising (or removing) a budget would let the agent grant itself the two
# material decisions it must ask for: an external effect outside the envelope and a budget
# extension. So widening is refused like lowering risk; narrowing is allowed; anything this
# check cannot read (no python3/pyyaml, unparseable YAML) is refused — it fails CLOSED,
# because "could not tell" must not read as "narrower". Creating a spec is unrestricted.
if [ -n "$BEFORE" ] && [ "$OLD_ENV" != "$NEW_ENV" ]; then
  WHY=$(OLD_ENV="$OLD_ENV" NEW_ENV="$NEW_ENV" python3 - <<'PYENV' 2>/dev/null || echo "the envelope could not be compared (python3 with pyyaml is required)"
import os, yaml
def load(t):
    d = (yaml.safe_load(t) or {}).get("envelope") if t.strip() else None
    if d is None:
        return None
    if not isinstance(d, dict):
        raise SystemExit(1)
    return d
old, new = load(os.environ["OLD_ENV"]), load(os.environ["NEW_ENV"])
if old is None:
    print("an envelope was added to an existing spec") if new is not None else None
    raise SystemExit(0)
if new is None:
    print("the envelope was removed (no limits is the widest envelope)"); raise SystemExit(0)
added = set(new.get("preauthorized") or []) - set(old.get("preauthorized") or [])
if added:
    print("preauthorized gained: " + "; ".join(sorted(added))); raise SystemExit(0)
ob, nb = old.get("budgets") or {}, new.get("budgets") or {}
for k, v in ob.items():
    if k not in nb:
        print(f"budget {k} removed (unlimited)"); raise SystemExit(0)
    if not isinstance(nb[k], (int, float)) or nb[k] > v:
        print(f"budget {k} raised {v} -> {nb[k]}"); raise SystemExit(0)
PYENV
)
  if [ -n "$WHY" ]; then
    refuse "envelope widened in $REL: $WHY" \
      "The envelope is the operator's authorization; the agent working inside it cannot extend it." \
      "  - ask the operator (a budget extension or an external effect outside the envelope is a material decision)" \
      "  - narrowing it is always allowed;  an operator who means to widen it edits the file by hand"
  fi
fi

# ── 1d. the native profile's authorization may only narrow (WF-024 US-6) ────────
# `profile: native` lets the coding agent work between `native-gate.py prepare` and `verify`
# with a reduced, deterministic verification set; `footprint:` is what it may change and
# `base:` is where the diff is measured from. The agent must not be able to grant itself any
# of them: moving an existing spec from full (or unset) to native, moving or removing `base:`,
# and adding a footprint entry are refused; native -> full and dropping a footprint entry are
# allowed (they only raise verification or narrow scope). Unreadable = refused (fails closed).
# forge-state's native gate re-checks the same fields against the committed prepared spec, so
# an edit this hook cannot see (a shell write) still leaves the feature INCOMPLETE.
if [ -n "$BEFORE" ] && [ "$OLD_NAT" != "$NEW_NAT" ]; then
  WHY=$(OLD_NAT="$OLD_NAT" NEW_NAT="$NEW_NAT" python3 - <<'PYNAT' 2>/dev/null || echo "the native authorization could not be compared (python3 with pyyaml is required)"
import os, yaml
def load(t):
    d = yaml.safe_load(t) if t.strip() else {}
    if not isinstance(d, (dict, type(None))):
        raise SystemExit(1)
    return d or {}
old, new = load(os.environ["OLD_NAT"]), load(os.environ["NEW_NAT"])
op, np_ = old.get("profile") or "full", new.get("profile") or "full"
if np_ == "native" and op != "native":
    print(f"profile moved {op} -> native on an existing spec"); raise SystemExit(0)
if np_ not in ("full", "native"):
    print(f"'{np_}' is not a profile (full, native)"); raise SystemExit(0)
ob, nb = old.get("base"), new.get("base")
if ob is not None and str(nb) != str(ob):
    print(f"base moved {ob} -> {nb}" if nb is not None else "base removed"); raise SystemExit(0)
of, nf = old.get("footprint"), new.get("footprint")
of = [of] if isinstance(of, str) else (of or [])
nf = [nf] if isinstance(nf, str) else (nf or [])
if not isinstance(of, list) or not isinstance(nf, list):
    raise SystemExit(1)
added = [str(x) for x in nf if x not in of]
if added and (of or ob is not None):
    print("footprint widened: " + "; ".join(added)); raise SystemExit(0)
PYNAT
)
  if [ -n "$WHY" ]; then
    refuse "native authorization widened in $REL: $WHY" \
      "profile, base and footprint are the operator's authorization for the native profile; the agent cannot extend them." \
      "  - need more paths or a different profile: ask the operator (it changes what verification the work gets)" \
      "  - native -> full and dropping a footprint entry are always allowed;  an operator who means to widen edits by hand"
  fi
fi

# ── 2. leaving a TERMINAL state ─────────────────────────────────────────────────
# done.md calls done / archived / superseded "the three terminal states" and the README
# says there is no reopening by edit, but this rule only ever guarded `done →`. So
# `archived → in-progress` and `superseded → draft` both passed: the two states whose
# whole meaning is "this is closed" were the two nobody checked.
#
# Out of `done`, two moves are sanctioned — it was shipped and is now replaced or retired.
# Out of `archived` or `superseded` there are none: work that was stopped or replaced
# restarts as a NEW feature, so the record of the first attempt survives.
case "$OLD_STATUS" in
  done)
    if [ "$NEW_STATUS" != "done" ]; then
      case "$NEW_STATUS" in
        superseded|archived) ;;   # the two sanctioned retirements of already-closed work
        *) refuse "status moved backwards from done to '${NEW_STATUS:-empty}' in $REL" \
             "A closed feature does not reopen by editing its status — that erases the record that it shipped." \
             "  - replaced by other work:  /wellforge:done $SLUG --superseded-by <NNN-slug>" \
             "  - stopped deliberately:    /wellforge:done $SLUG --archive \"<why>\"" \
             "  - closed by mistake:       git revert the commit that closed it, so the history says so" ;;
      esac
    fi ;;
  archived|superseded)
    if [ "$NEW_STATUS" != "$OLD_STATUS" ]; then
      refuse "status moved out of the terminal state '$OLD_STATUS' to '${NEW_STATUS:-empty}' in $REL" \
        "'$OLD_STATUS' is terminal: it records that this feature stopped, and editing it away" \
        "erases that record rather than continuing the work." \
        "  - the work is being picked up again:  start a NEW feature (/wellforge:spec), and" \
        "    reference this one — its history is the reason the new scope is what it is" \
        "  - it was marked '$OLD_STATUS' by mistake:  git revert the commit that did it"
    fi ;;
esac

# ── 3. arriving at `done` — the gate, not a promise ─────────────────────────────
# CARVE-OUT: a file with no version at HEAD is being CREATED, and creation is not a
# transition. Writing a retro spec that documents already-shipped work (the brownfield
# /wellforge:adopt shape, or back-filling history) can never satisfy a gate about tasks and
# QE runs that predate the spec, and blocking it would mean the only way to record history
# is to switch the guard off. Loud, because it is also the shape a bypass would take.
if [ "$NEW_STATUS" = "done" ] && [ -z "$BEFORE" ]; then
  echo "post-spec-guard: $REL is NEW and already \`status: done\` — allowed as a record of" >&2
  echo "  work that predates this spec, not as a lifecycle transition. The done gate was NOT" >&2
  echo "  evaluated. If this is a live feature, close it with /wellforge:done $SLUG instead." >&2
  exit 0
fi
if [ "$NEW_STATUS" = "done" ] && [ "$OLD_STATUS" != "done" ]; then
  # Resolved and, for the Codex native package, verified: lib/guard-input.sh wf_state_script.
  # Missing is an environment fact (degraded: advisory interactive, refused unattended);
  # present but failing verification is not — a done gate run from a runtime that does not
  # match its manifest is no gate, so that is refused in every mode.
  wf_state_script "$D"; STATE_RC=$?; STATE_SCRIPT=$WF_STATE_PATH
  if [ "$STATE_RC" -eq 2 ]; then
    refuse "the done gate's runtime did not verify: $WF_STATE_REASON" \
      "reinstall the WellForge plugin; the done gate was NOT evaluated"
  elif [ "$STATE_RC" -ne 0 ] || [ ! -f "$STATE_SCRIPT" ]; then
    degraded "forge-state.py not found, so the done gate cannot run" \
      "reinstall the WellForge plugin (${WF_STATE_REASON:-forge-state.py is missing})" \
      "forge-state.py not found — done gate not verified (advisory)"
  fi
  # forge-state needs pyyaml to read frontmatter. The system python3 usually lacks it, and
  # a guard that falls open on most machines is not a guard — so fall back to uv, which the
  # plugin already requires for the copier flow and which caches the env after the first run.
  RUNNER=""
  # Probed from a neutral directory: python puts the cwd first on sys.path for -c, so inside the
  # project a repository's own yaml.py would run (user-site packages still count from /).
  if (cd / && python3 -c "import yaml") >/dev/null 2>&1; then
    RUNNER="python3"
  elif command -v uv >/dev/null 2>&1; then
    RUNNER="uv run --quiet --with pyyaml python"
  fi
  if [ -z "$RUNNER" ]; then
    degraded "the done gate needs pyyaml or uv, and neither is available" \
      "pip install pyyaml (or install uv: brew install uv)" \
      "no python with pyyaml (and no uv) — done gate not verified (advisory)"
  fi
  # "Could not evaluate" was one branch covering two very different situations, and it
  # failed OPEN for both. One of them is an ENVIRONMENT fact (no parser here) where falling
  # open is right. The other is the tool CRASHING — which is exactly what one malformed
  # file in .forge/runs/ used to cause — and falling open there means a single unparseable
  # trace silently switched the done gate off. A guard that cannot run is not a guard that
  # passes; it is a guard that must say so and stop.
  GATE_ERR=$(mktemp 2>/dev/null || echo /tmp/wf-gate-err.$$)
  GATE=$(cd "$PROJECT_DIR" && $RUNNER "$STATE_SCRIPT" --json --feature "$SLUG" --root "$PROJECT_DIR" 2>"$GATE_ERR")
  GATE_RC=$?
  GATE_TAIL=$(tail -1 "$GATE_ERR" 2>/dev/null)
  rm -f "$GATE_ERR" 2>/dev/null
  if [ "$GATE_RC" -ne 0 ]; then
    refuse "the done gate could not be evaluated — forge-state.py exited $GATE_RC" \
      "${GATE_TAIL:-(no error output)}" \
      "This is a BROKEN TOOL, not a passing gate, so the edit is refused rather than waved" \
      "through unverified. A common cause is one malformed trace in .forge/runs/ — run" \
      "  $RUNNER $STATE_SCRIPT --json" \
      "to see which file, then fix or delete it."
  fi
  if [ -z "$GATE" ]; then
    # Exited 0 and printed nothing: also a malfunction, but a quieter one. Same reasoning.
    refuse "the done gate could not be evaluated — forge-state.py produced no output" \
      "${GATE_TAIL:-(no error output)}" \
      "Exit code was 0, so this is not a crash — but an empty result is not a PASS either."
  fi
  VERDICT=$(printf '%s' "$GATE" | python3 -c '
import json, sys
try:
    env = json.load(sys.stdin)
except Exception:
    print("SKIP|"); raise SystemExit
fs = [f for f in env.get("features", []) if f.get("slug") == sys.argv[1]]
if not fs:
    print("SKIP|"); raise SystemExit
f = fs[0]
g = f.get("done_gate", {})
problems = f.get("problems", [])
# A parser that could not run is not a verdict. forge-state reports the absence of pyyaml
# as a top-level WARNING (it is an environment fact, not a defect in any one feature);
# here it means UNVERIFIABLE, and a guard that blocks when it cannot evaluate is a guard
# people switch off. Read both places: older forge-state put it under problems[].
if any("pyyaml unavailable" in w for w in env.get("warnings", [])) \
   or any("pyyaml unavailable" in p or "not parsed" in p for p in problems):
    print("SKIP|pyyaml unavailable"); raise SystemExit
# An unreadable run trace is NOT a reason to pass: its verdicts are missing, so the gate
# would read a real QE PASS as absent and refuse for the wrong reason — or, worse, a
# feature could look gate-clean because the trace carrying a FAIL did not load.
if env.get("problems"):
    # TRACE, not PROBLEMS: these come from .forge/runs/, not from the edited file. The
    # guard used to report both as "frontmatter does not validate", so a malformed trace
    # sent the author to inspect frontmatter that was perfectly fine.
    print("TRACE|" + " ; ".join(env["problems"])); raise SystemExit
if problems:
    print("PROBLEMS|" + " ; ".join(problems)); raise SystemExit
p = g.get("passes")
if p is True:
    print("PASS|")
elif p is None:
    print("UNCHECKABLE|" + (g.get("note") or ""))
else:
    print("FAIL|" + " ; ".join(g.get("failing", [])))
' "$SLUG")
  KIND="${VERDICT%%|*}"; DETAIL="${VERDICT#*|}"
  case "$KIND" in
    PASS) ;;
    UNCHECKABLE)
      # The spike tier closes on prose in brief.md; no script can read whether a finding
      # answers a question. Allowing it is the carve-out, not an oversight.
      echo "post-spec-guard: $SLUG closes at the spike tier — gate is not machine-checkable, allowed" >&2 ;;
    PROBLEMS)
      refuse "frontmatter in $REL does not validate, so a done status cannot be trusted" \
        "$DETAIL" "Fix the frontmatter first (config/spec-frontmatter.schema.json mirrors the spec-driven skill)." ;;
    TRACE)
      refuse "the lifecycle state cannot be trusted: $DETAIL" \
        "This is NOT a problem with $REL — its frontmatter is fine. One or more files in" \
        ".forge/runs/ could not be read, so the verdicts they carry are missing from the" \
        "gate: a feature that really did pass QE reads as 'QE verdict is absent', and a" \
        "FAIL that never loaded reads as nothing at all." \
        "Fix or delete the named file, then retry the edit." ;;
    SKIP)
      echo "post-spec-guard: $SLUG not found in forge-state output — gate unverified (advisory)" >&2 ;;
    *)
      OLD_IFS="$IFS"; IFS=';'
      set -- $DETAIL
      IFS="$OLD_IFS"
      ARGS=()
      for f in "$@"; do
        trimmed=$(printf '%s' "$f" | sed 's/^ *//; s/ *$//')
        [ -n "$trimmed" ] && ARGS+=("· $trimmed")
      done
      ARGS+=("Run /wellforge:done $SLUG instead: it checks this gate and refuses for the same reasons.")
      refuse "the done gate is not met for $SLUG — status: done was written anyway" "${ARGS[@]}" ;;
  esac
fi

# ── 4. any frontmatter that fails the schema ────────────────────────────────────
# Cheap re-check for the transitions that are otherwise legal (e.g. draft -> approved):
# a typo'd status is invisible to every rule above, because it matches none of them.
if [ -n "$NEW_STATUS" ]; then
  case "$NEW_STATUS" in
    draft|approved|in-progress|done|superseded|archived) ;;
    *) refuse "'$NEW_STATUS' is not a status in the lifecycle ($REL)" \
         "Valid: draft, approved, in-progress, done, superseded, archived." \
         "A status outside the enum is read as 'approximately right' by a model and rejected by every script." ;;
  esac
fi
if [ -n "$NEW_RIGOR" ]; then
  case "$NEW_RIGOR" in
    spike|mvp|production) ;;
    *) refuse "'$NEW_RIGOR' is not a rigor tier ($REL)" "Valid: spike, mvp, production." ;;
  esac
fi

exit 0
