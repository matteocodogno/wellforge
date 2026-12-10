#!/usr/bin/env bash
# Regression matrix for post-spec-guard.sh — the lifecycle rules as mechanism, not promise.
#
# Each case is a real frontmatter transition on a fixture project, driven through the REAL
# hook. The rules under test: only a met gate may write `status: done`, rigor never goes
# down, a closed feature does not silently reopen, and a status outside the enum never
# lands at all. Every one of these was a prompt promise until 2026-09-20.
set -uo pipefail
HOOK="$(cd "$(dirname "$0")/.." && pwd)/post-spec-guard.sh"
PASS=0; FAIL=0

new_project() {
  REPO=$(mktemp -d)
  git init -q -b main "$REPO"
  git -C "$REPO" config user.email t@t; git -C "$REPO" config user.name T
  git -C "$REPO" config commit.gpgsign false
  mkdir -p "$REPO/specs/001-x" "$REPO/.forge/runs"
}

spec() {  # spec <status> [rigor] [risk]
  local status="$1" rigor="${2:-production}" risk="${3:-}"
  { echo "---"; echo "id: 001"; echo "slug: x"; echo "status: $status"; echo "rigor: $rigor"
    [ -n "$risk" ] && echo "risk: $risk"
    [ "$status" = "done" ] && echo "done: 2026-09-20"
    echo "---"; echo; echo "# X"; } > "$REPO/specs/001-x/spec.md"
}

tasks() {  # tasks <checked> <total>
  { echo "---"; echo "spec: 001"; echo "---"; echo
    local i=0
    while [ $i -lt "$1" ]; do echo "- [x] T$((i+1)): done"; i=$((i+1)); done
    while [ $i -lt "$2" ]; do echo "- [ ] T$((i+1)): todo"; i=$((i+1)); done; } > "$REPO/specs/001-x/tasks.md"
}

qe_pass() {
  cat > "$REPO/.forge/runs/r1.json" <<JSON
{"schema":"wellforge-run/v1","run_id":"r1","command":"implement","feature":"001-x",
 "rigor":"production","started":"2026-09-01T10:00:00Z","finished":"2026-09-01T10:30:00Z",
 "agents":[],"drift_events":[],"verdicts":{"qe":"PASS","security":"PASS","eval":"PASS"}}
JSON
  printf -- '---\nspec: 001\nverdict: PASS\nscore: 90\n---\n' > "$REPO/specs/001-x/eval-report.md"
}

commit_all() { git -C "$REPO" add -A >/dev/null; git -C "$REPO" commit -qm "fixture" >/dev/null; }

run() {  # run <want-exit> <desc> [file]
  local want="$1" desc="$2" file="${3:-$REPO/specs/001-x/spec.md}" out got
  out=$(printf '{"tool_input":{"file_path":"%s"}}' "$file" \
        | CLAUDE_PROJECT_DIR="$REPO" bash "$HOOK" 2>&1); got=$?
  if [ "$got" = "$want" ]; then PASS=$((PASS+1));
  else FAIL=$((FAIL+1)); echo "  FAIL: $desc (want exit $want, got $got)"; echo "$out" | sed 's/^/        /'; fi
}

echo "post-spec-guard matrix"

# 1. draft → approved: an ordinary, legal transition
new_project; spec draft; tasks 0 0; commit_all; spec approved
run 0 "draft → approved is allowed"

# 2. approved → in-progress
new_project; spec approved; commit_all; spec in-progress
run 0 "approved → in-progress is allowed"

# 3. in-progress → done with the gate MET
new_project; spec in-progress; tasks 2 2; qe_pass; commit_all; spec "done"
run 0 "in-progress → done with a passing gate is allowed"

# 4. in-progress → done with the gate FAILING (unchecked tasks, no QE)
new_project; spec in-progress; tasks 1 3; commit_all; spec "done"
run 2 "in-progress → done with a failing gate is blocked"

# 4b. Production reviews every batch, so an ABSENT security verdict is a failing gate —
#     a feature can pass every test and still ship an unreviewed auth change.
new_project; spec in-progress; tasks 2 2; qe_pass
python3 - "$REPO" <<'PYFIX'
import json, sys, glob, os
for p in glob.glob(os.path.join(sys.argv[1], ".forge", "runs", "*.json")):
    r = json.load(open(p)); r["verdicts"].pop("security", None); json.dump(r, open(p, "w"))
PYFIX
commit_all; spec "done"
run 2 "in-progress → done without a security verdict is blocked at production"

# 5. rigor lowered
new_project; spec in-progress production; commit_all; spec in-progress mvp
run 2 "rigor production → mvp is blocked"

# 6. rigor raised
new_project; spec in-progress mvp; commit_all; spec in-progress production
run 0 "rigor mvp → production is allowed"

# 6b. risk (WF-024): only ever up; absent = standard
new_project; spec in-progress production critical; commit_all; spec in-progress production standard
run 2 "risk critical → standard is blocked"
new_project; spec in-progress production; commit_all; spec in-progress production low
run 2 "risk unset (standard) → low is blocked"
new_project; spec in-progress production critical; commit_all; spec in-progress production
run 2 "removing risk: critical (back to standard) is blocked"
new_project; spec in-progress production low; commit_all; spec in-progress production critical
run 0 "risk low → critical is allowed"
new_project; spec in-progress production; commit_all; spec in-progress production standard
run 0 "risk unset → standard is allowed (same level)"
new_project; spec in-progress production; commit_all; spec in-progress production extreme
run 2 "an unknown risk level is blocked"
new_project; commit_all 2>/dev/null || true
mkdir -p "$REPO/specs/003-low"
printf -- '---\nid: 003\nslug: low\nstatus: draft\nrisk: low\n---\n\n# Low\n' > "$REPO/specs/003-low/spec.md"
run 0 "a new spec at risk low is allowed" "$REPO/specs/003-low/spec.md"

# 6c. envelope (WF-024): only ever narrower; unreadable = refused
envspec() {  # envspec <preauthorized-item-or-empty> <usd>
  { echo "---"; echo "id: 001"; echo "slug: x"; echo "status: in-progress"; echo "rigor: production"
    echo "envelope:"; echo "  preauthorized:"; echo "    - push branch x"
    [ -n "$1" ] && echo "    - $1"
    echo "  budgets:"; echo "    usd: $2"; echo "    fix_rounds: 2"
    echo "---"; echo; echo "# X"; } > "$REPO/specs/001-x/spec.md"
}
new_project; envspec "" 100; commit_all; envspec "deploy to prod" 100
run 2 "envelope: adding a preauthorized operation is blocked"
new_project; envspec "" 100; commit_all; envspec "" 150
run 2 "envelope: raising a budget is blocked"
new_project; envspec "" 100; commit_all; envspec "" 50
run 0 "envelope: lowering a budget is allowed"
new_project; envspec "" 100; commit_all; spec in-progress production
run 2 "envelope: removing the envelope is blocked"
new_project; spec in-progress production; commit_all; envspec "" 100
run 2 "envelope: adding one to an existing spec is blocked (operator edit)"
new_project; envspec "" 100; commit_all; envspec "" "[unclosed"
run 2 "envelope: unparseable YAML is refused (fails closed)"

# 6d. native profile authorization (WF-024 US-6): profile, base, footprint only ever narrower
natspec() {  # natspec <profile-or-empty> <base-or-empty> <footprint entries...>
  local prof="$1" base="$2"; shift 2
  { echo "---"; echo "id: 001"; echo "slug: x"; echo "status: in-progress"; echo "rigor: mvp"
    [ -n "$prof" ] && echo "profile: $prof"
    [ -n "$base" ] && echo "base: \"$base\""
    if [ $# -gt 0 ]; then echo "footprint:"; for f in "$@"; do echo "  - \"$f\""; done; fi
    echo "---"; echo; echo "# X"; } > "$REPO/specs/001-x/spec.md"
}
new_project; natspec "" "" "api/**"; commit_all; natspec native "" "api/**"
run 2 "native: full (unset) -> native on an existing spec is blocked"
new_project; natspec full "" "api/**"; commit_all; natspec native "" "api/**"
run 2 "native: full -> native is blocked"
new_project; natspec native abc1234 "api/**"; commit_all; natspec full abc1234 "api/**"
run 0 "native: native -> full is allowed (more verification)"
new_project; natspec native abc1234 "api/**"; commit_all; natspec native def5678 "api/**"
run 2 "native: moving base is blocked"
new_project; natspec native abc1234 "api/**"; commit_all; natspec native "" "api/**"
run 2 "native: removing base is blocked"
new_project; natspec native "" "api/**"; commit_all; natspec native abc1234 "api/**"
run 0 "native: recording base where there was none is allowed (prepare)"
new_project; natspec native abc1234 "api/greet/**"; commit_all; natspec native abc1234 "api/greet/**" "db/**"
run 2 "native: widening the footprint is blocked"
new_project; natspec native abc1234 "api/greet/**" "api/x/**"; commit_all; natspec native abc1234 "api/greet/**"
run 0 "native: narrowing the footprint is allowed"
new_project; natspec native abc1234 "api/greet/**"; commit_all; natspec native abc1234 "api/greet/**" "db/**"
sed -i.bak 's/^  - /- /' "$REPO/specs/001-x/spec.md" && rm -f "$REPO/specs/001-x/spec.md.bak"
run 2 "native: widening a column-0 (PyYAML-style) footprint list is blocked"
new_project; natspec native abc1234 "api/**"; commit_all; natspec weird abc1234 "api/**"
run 2 "native: an unknown profile is blocked"
new_project; commit_all 2>/dev/null || true
mkdir -p "$REPO/specs/004-nat"
printf -- '---\nid: 004\nslug: nat\nstatus: draft\nprofile: native\nfootprint:\n  - "api/**"\n---\n\n# N\n' > "$REPO/specs/004-nat/spec.md"
run 0 "native: a new spec created native is allowed (the operator's request)" "$REPO/specs/004-nat/spec.md"

# 7. done → superseded (a sanctioned retirement)
new_project; spec "done"; tasks 1 1; qe_pass; commit_all
{ echo "---"; echo "id: 001"; echo "slug: x"; echo "status: superseded"
  echo "rigor: production"; echo "superseded_by: 002-y"; echo "---"; } > "$REPO/specs/001-x/spec.md"
run 0 "done → superseded is allowed"

# 8. done → draft (reopening by edit)
new_project; spec "done"; tasks 1 1; qe_pass; commit_all; spec draft
run 2 "done → draft is blocked"

# 9. a brand-new spec file (untracked, status draft) must never be blocked
new_project; commit_all 2>/dev/null || true
mkdir -p "$REPO/specs/002-new"
printf -- '---\nid: 002\nslug: new\nstatus: draft\nrigor: production\n---\n\n# New\n' > "$REPO/specs/002-new/spec.md"
run 0 "a new spec at status draft is allowed" "$REPO/specs/002-new/spec.md"

# 10. an edit outside specs/ is a no-op
new_project; spec draft; commit_all
echo "x" > "$REPO/README.md"
run 0 "an edit outside specs/ is a no-op" "$REPO/README.md"

# ── the rules the brief did not enumerate, which the hook also has to hold ──────
# 11. a status outside the enum never lands, whatever the transition
new_project; spec draft; commit_all; spec doen
run 2 "a status outside the lifecycle enum is blocked"

# 12. a rigor outside the enum
new_project; spec draft production; commit_all; spec draft prod
run 2 "a rigor outside the enum is blocked"

# 13. the spike carve-out: a brief closes on prose, so the gate cannot be checked
new_project; rm -f "$REPO/specs/001-x/spec.md"
printf -- '---\nid: 001\nslug: x\nstatus: in-progress\nrigor: spike\n---\n\n# X\n' > "$REPO/specs/001-x/brief.md"
commit_all
printf -- '---\nid: 001\nslug: x\nstatus: done\ndone: 2026-09-20\nrigor: spike\n---\n\n# X\n' > "$REPO/specs/001-x/brief.md"
run 0 "a spike brief closing is allowed (gate not machine-checkable)" "$REPO/specs/001-x/brief.md"

# 14. no WellForge project → the hook must not fire at all
REPO=$(mktemp -d); mkdir -p "$REPO/other"
printf -- '---\nstatus: done\n---\n' > "$REPO/other/spec.md"
run 0 "outside a WellForge project the hook no-ops" "$REPO/other/spec.md"

# 15. an unrelated edit to a spec (body only) passes
new_project; spec in-progress; commit_all
printf -- '\nmore prose\n' >> "$REPO/specs/001-x/spec.md"
run 0 "a body-only edit is allowed"

# 16. CARVE-OUT: a NEW spec written already `done` is a record of prior work, not a
#     transition — a retro spec for a brownfield adoption can never satisfy a gate about
#     tasks and QE runs that predate it.
new_project; commit_all
mkdir -p "$REPO/specs/003-legacy"
printf -- '---\nid: 003\nslug: legacy\nstatus: done\ndone: 2026-01-01\nrigor: production\n---\n' \
  > "$REPO/specs/003-legacy/spec.md"
run 0 "a NEW spec created already done is allowed (record, not transition)" "$REPO/specs/003-legacy/spec.md"

# 17. ...but the same status on an EXISTING spec is still the gated transition.
new_project; spec in-progress; tasks 0 2; commit_all; spec "done"
run 2 "an existing spec moving to done still faces the gate"

# 18. The refusal must carry the actual failing reasons, not a generic message: the numbers
#     are the only part that says how far from done the feature is.
out=$(printf '{"tool_input":{"file_path":"%s"}}' "$REPO/specs/001-x/spec.md" \
      | CLAUDE_PROJECT_DIR="$REPO" bash "$HOOK" 2>&1)
if echo "$out" | grep -q "2 of 2 tasks unchecked" && echo "$out" | grep -q "/wellforge:done" \
   && echo "$out" | grep -qi "revert"; then
  PASS=$((PASS+1))
else
  FAIL=$((FAIL+1)); echo "  FAIL: refusal must quote the failing reasons, the command and the revert"
  echo "$out" | sed 's/^/        /'
fi

# ── 19-21. the OTHER two terminal states ───────────────────────────────────────────
# done.md calls done/archived/superseded "the three terminal states" and the README says
# there is no reopening by edit, but the rule only ever guarded `done →`. The two states
# whose entire meaning is "closed" were the two nobody checked.
new_project; spec archived; commit_all; spec in-progress
run 2 "archived → in-progress is blocked"

new_project; spec superseded; commit_all; spec draft
run 2 "superseded → draft is blocked"

new_project; spec "done"; tasks 2 2; qe_pass; commit_all; spec archived
run 0 "done → archived is still allowed (a sanctioned retirement)"

# ── 22-24. rigor: a spec with no `rigor:` is at the project default, i.e. production ──
# Adding `rigor: spike` to it is a LOWERING, and it was the one spelling that needed no
# edit to an existing value — so the old `-n "$OLD_RIGOR"` test waved it straight through.
new_project
{ echo "---"; echo "id: 001"; echo "slug: x"; echo "status: in-progress"; echo "---"; echo; echo "# X"; } \
  > "$REPO/specs/001-x/spec.md"
commit_all
{ echo "---"; echo "id: 001"; echo "slug: x"; echo "status: in-progress"; echo "rigor: spike"
  echo "---"; echo; echo "# X"; } > "$REPO/specs/001-x/spec.md"
run 2 "ADDING rigor: spike to a spec that had none (implicitly production) is blocked"

# Creating a brand-new spike spec is not lowering anything — the carve-out that keeps the
# rule above from being a false positive on every new spike.
new_project
mkdir -p "$REPO/specs/004-probe"
{ echo "---"; echo "id: 004"; echo "slug: probe"; echo "status: draft"; echo "rigor: spike"
  echo "---"; echo; echo "# probe"; } > "$REPO/specs/004-probe/spec.md"
run 0 "a NEW spec created at rigor: spike is allowed" "$REPO/specs/004-probe/spec.md"

new_project; spec in-progress spike; commit_all; spec in-progress production
run 0 "raising spike → production is allowed"

# ── 25-27. field(): quoted and unspaced scalars are valid YAML and meant what they said ──
# `status: 'done'` returned the literal `'done'`, which equals no known status, so every
# rule comparing against done silently did not fire. `status:done` read as empty, so the
# guard concluded nothing it polices had changed. Both were bypasses by typography.
# The exit code alone does not discriminate here: an unstripped `'done'` is not in the
# status enum either, so the old hook also refused — but for the WRONG reason, telling the
# author their status was invalid when the real objection is the unmet gate. Assert the
# REASON, which is the part that was wrong.
for quoted in "status: 'done'" 'status: "done"'; do
  new_project; spec in-progress; tasks 0 2; commit_all
  # `done:` is required by the schema whenever status is done — without it the refusal is
  # about frontmatter, which would not test the gate at all.
  { echo "---"; echo "id: 001"; echo "slug: x"; echo "$quoted"; echo "rigor: production"
    echo "done: 2026-09-20"; echo "---"; echo; echo "# X"; } > "$REPO/specs/001-x/spec.md"
  out=$(printf '{"tool_input":{"file_path":"%s"}}' "$REPO/specs/001-x/spec.md" \
        | CLAUDE_PROJECT_DIR="$REPO" bash "$HOOK" 2>&1); got=$?
  if [ "$got" = 2 ] && echo "$out" | grep -q "tasks unchecked" \
     && ! echo "$out" | grep -qi "outside the enum"; then
    PASS=$((PASS+1))
  else
    FAIL=$((FAIL+1))
    echo "  FAIL: $quoted must be refused BY THE GATE (unchecked tasks), not as an invalid status"
    echo "$out" | sed 's/^/        /'
  fi
done

new_project; spec in-progress; tasks 0 2; commit_all
{ echo "---"; echo "id: 001"; echo "slug: x"; echo "status:done"; echo "rigor: production"
  echo "---"; echo; echo "# X"; } > "$REPO/specs/001-x/spec.md"
run 2 "status:done (no space) still faces the gate"

# ── 28-29. a broken gate is not a passing gate ──────────────────────────────────────
# One malformed trace in .forge/runs/ used to crash forge-state.py, and the hook read the
# empty result as "could not evaluate" and allowed the edit UNVERIFIED. So a single
# unparseable file silently switched the done gate off.
new_project; spec in-progress; tasks 2 2; qe_pass; commit_all
printf '[1]' > "$REPO/.forge/runs/broken.json"
spec "done"
run 2 "a malformed run trace refuses the edit instead of failing open"

out=$(printf '{"tool_input":{"file_path":"%s"}}' "$REPO/specs/001-x/spec.md" \
      | CLAUDE_PROJECT_DIR="$REPO" bash "$HOOK" 2>&1)
if echo "$out" | grep -qi "broken.json\|run trace\|forge-state"; then
  PASS=$((PASS+1))
else
  FAIL=$((FAIL+1)); echo "  FAIL: the refusal must name the unreadable trace, not just refuse"
  echo "$out" | sed 's/^/        /'
fi

# ── 31-33. the refusal must name the RIGHT cause ───────────────────────────────────
# A malformed file in .forge/runs/ made the guard say "frontmatter in <spec> does not
# validate" — about frontmatter that was perfectly fine. The author was sent to inspect
# the wrong file, and the actual cause (a trace whose verdicts never loaded) went unsaid.
new_project; spec in-progress; tasks 2 2; qe_pass; commit_all
printf '[1]' > "$REPO/.forge/runs/zz.json"
spec "done"
run 2 "a malformed run trace still blocks the close"

out=$(printf '{"tool_input":{"file_path":"%s"}}' "$REPO/specs/001-x/spec.md" \
      | CLAUDE_PROJECT_DIR="$REPO" bash "$HOOK" 2>&1)
if echo "$out" | grep -q "lifecycle state cannot be trusted" \
   && echo "$out" | grep -q "zz.json" \
   && ! echo "$out" | grep -q "frontmatter in .* does not validate"; then
  PASS=$((PASS+1))
else
  FAIL=$((FAIL+1)); echo "  FAIL: a trace problem must not be reported as a frontmatter problem"
  echo "$out" | sed 's/^/        /'
fi

# ...and a REAL frontmatter violation still says so, in the old words.
new_project; tasks 2 2; qe_pass
{ echo "---"; echo "id: 001"; echo "slug: x"; echo "status: in-progress"; echo "rigor: production"
  echo "---"; echo; echo "# X"; } > "$REPO/specs/001-x/spec.md"
commit_all
{ echo "---"; echo "id: 001"; echo "slug: x"; echo "status: done"; echo "rigor: production"
  echo "---"; echo; echo "# X"; } > "$REPO/specs/001-x/spec.md"   # `done:` date missing
out=$(printf '{"tool_input":{"file_path":"%s"}}' "$REPO/specs/001-x/spec.md" \
      | CLAUDE_PROJECT_DIR="$REPO" bash "$HOOK" 2>&1)
if echo "$out" | grep -q "frontmatter in .* does not validate" \
   && ! echo "$out" | grep -q "lifecycle state cannot be trusted"; then
  PASS=$((PASS+1))
else
  FAIL=$((FAIL+1)); echo "  FAIL: a schema violation of the edited file must still say so"
  echo "$out" | sed 's/^/        /'
fi

# ── 34. the regression itself, at the hook level ───────────────────────────────────
# Closing writes `status: done` into spec.md as its LAST action. Under the mtime rule that
# made spec.md newer than tasks.md, so the gate reported drift and this hook blocked the
# transition /wellforge:done had just performed. The spec dir is COMMITTED first and the
# close is left uncommitted, which is exactly the state the hook sees in real use.
new_project; spec in-progress; tasks 2 2; qe_pass; commit_all
sleep 1
spec "done"
run 0 "closing a feature is not drift against its own task list"

# ...while a genuine uncommitted spec-body edit still blocks the close.
new_project; spec in-progress; tasks 2 2; qe_pass; commit_all
sleep 1
{ echo "---"; echo "id: 001"; echo "slug: x"; echo "status: done"; echo "done: 2026-09-20"
  echo "rigor: production"; echo "---"; echo; echo "# X"
  echo; echo "A NEW REQUIREMENT nobody re-synced."; } > "$REPO/specs/001-x/spec.md"
run 2 "a spec BODY change with the close still blocks on drift"

# ── rule 0: a NEW tasks.md needs an approved upstream ───────────────────────────
# Replaces the tasks-draft-plan-stops prompt eval (1.00 with and without the plugin):
# the rule is mechanical, so it is checked here, free, on every run.
plan() { printf -- '---\nspec: 001\nstatus: %s\n---\n\n# Plan\n' "$1" > "$REPO/specs/001-x/plan.md"; }
T="$REPO/specs/001-x/tasks.md"

new_project; spec approved production; plan draft; commit_all; tasks 0 2; T="$REPO/specs/001-x/tasks.md"
run 2 "production: a new tasks.md on a DRAFT plan is refused" "$T"
new_project; spec approved production; commit_all; tasks 0 2; T="$REPO/specs/001-x/tasks.md"
run 2 "production: a new tasks.md with NO plan is refused" "$T"
new_project; spec approved production; plan approved; commit_all; tasks 0 2; T="$REPO/specs/001-x/tasks.md"
run 0 "production: a new tasks.md on an approved plan is allowed" "$T"
new_project; spec approved mvp; commit_all; tasks 0 2; T="$REPO/specs/001-x/tasks.md"
run 0 "mvp: no plan, approved spec — allowed (plan folded into tasks)" "$T"
new_project; spec draft mvp; commit_all; tasks 0 2; T="$REPO/specs/001-x/tasks.md"
run 2 "mvp: a new tasks.md on a DRAFT spec is refused" "$T"
new_project; spec approved spike; commit_all; tasks 0 2; T="$REPO/specs/001-x/tasks.md"
run 2 "spike: a tasks.md is refused at any status" "$T"
# Project default: the spec says nothing, the manifest says mvp → no plan needed.
new_project; spec approved production; sed -i.bak '/^rigor:/d' "$REPO/specs/001-x/spec.md"; rm -f "$REPO/specs/001-x/spec.md.bak"
echo '{"rigor":"mvp"}' > "$REPO/.forge/manifest.json"; commit_all; tasks 0 2; T="$REPO/specs/001-x/tasks.md"
run 0 "no rigor: in the spec → the manifest's mvp applies" "$T"
# Re-sync is never gated: tasks.md exists at HEAD, the plan went back to draft.
new_project; spec approved production; plan approved; tasks 0 2; commit_all; plan draft; tasks 1 3
T="$REPO/specs/001-x/tasks.md"
run 0 "an EXISTING tasks.md (re-sync) is never gated" "$T"

# ── a project in a SUBDIRECTORY of its repository (specs/20261130-monorepo-subdir) ────
# The session is opened in services/a. `git show HEAD:<path>` reads <path> from the
# REPOSITORY ROOT, and the hook passes a path relative to the PROJECT: no HEAD version was
# ever found, so every edit read as a creation — a lowered rigor and a reopened feature
# passed, and an existing tasks.md re-sync was gated like a new one.
new_sub_project() {
  TOP=$(mktemp -d); REPO="$TOP/services/a"
  git init -q -b main "$TOP"
  git -C "$TOP" config user.email t@t; git -C "$TOP" config user.name T
  git -C "$TOP" config commit.gpgsign false
  mkdir -p "$REPO/specs/001-x" "$REPO/.forge/runs"
}
new_sub_project; spec in-progress production; commit_all; spec in-progress mvp
run 2 "subdirectory: rigor lowered is blocked"
new_sub_project; spec "done"; tasks 1 1; qe_pass; commit_all; spec draft
run 2 "subdirectory: done → draft (reopening by edit) is blocked"
new_sub_project; spec in-progress; tasks 1 3; commit_all; spec "done"
run 2 "subdirectory: done with a failing gate is blocked"
new_sub_project; spec in-progress; tasks 2 2; qe_pass; commit_all; spec "done"
run 0 "subdirectory: done with a passing gate is allowed"
new_sub_project; spec approved production; plan approved; tasks 0 2; commit_all; plan draft; tasks 1 3
run 0 "subdirectory: an EXISTING tasks.md (re-sync) is never gated" "$REPO/specs/001-x/tasks.md"
new_sub_project; spec approved production; plan draft; commit_all; tasks 0 2
run 2 "subdirectory: a new tasks.md on a DRAFT plan is refused" "$REPO/specs/001-x/tasks.md"

# ── degraded mode (WF-002, AC-2.3): a guard that cannot check refuses when nobody can be asked ──
# PostToolUse cannot "ask" (that is a PreToolUse contract), so the choice is advisory exit 0
# (interactive, as always) or exit 2 (unattended). Missing tools are simulated as a machine
# without them looks: a PATH of symlinks to the tools that remain. "No pyyaml" is a real
# python3 from a venv without it, not a stub.
DG_TMP=$(mktemp -d); trap 'rm -rf "$DG_TMP"' EXIT
dg_path() {  # dg_path <name> <extra tools...> -> a PATH directory holding the base tools + extras
  local d="$DG_TMP/path-$1" t src; shift; mkdir -p "$d"
  for t in bash cat sed grep awk tr head printf env sh dirname basename date git tail mktemp rm "$@"; do
    src=$(command -v "$t" 2>/dev/null) || continue
    if [ "$t" = python3 ]; then
      # A wrapper, not a symlink: a venv's python finds its site-packages from the path it
      # was started by, so a symlink to it in another directory runs without them (the
      # "pyyaml present" fixtures then had none whenever python3 was a venv's).
      printf '#!/bin/sh\nexec "%s" "$@"\n' "$src" > "$d/$t" && chmod +x "$d/$t"
    else
      ln -sf "$src" "$d/$t"
    fi
  done; printf '%s' "$d"
}
python3 -m venv "$DG_TMP/venv" >/dev/null 2>&1   # a python3 with no pyyaml
if "$DG_TMP/venv/bin/python3" -c "import yaml" >/dev/null 2>&1; then echo "bad fixture: venv has yaml"; exit 1; fi
DG_BASE=$(dg_path base)
P_NOYAML="$(dg_path noyaml jq):$DG_TMP/venv/bin"   # jq + python3 without yaml, no uv
P_NOPARSER="$(dg_path noparser)"                    # neither jq nor python3
P_FULL="$(dg_path full jq python3)"                 # jq + python3 with yaml (the homebrew one)
[ ! -e "$DG_BASE/jq" ] && [ ! -e "$DG_BASE/python3" ] && [ ! -e "$DG_BASE/uv" ] || { echo "bad PATH fixtures"; exit 1; }

drun() {  # drun <want-exit> <desc> <PATH> <payload|-> [VAR=value ...]  -> DG_OUT holds stderr+stdout
  local want="$1" desc="$2" p="$3" payload="$4" got; shift 4
  [ "$payload" = - ] && payload=$(printf '{"tool_input":{"file_path":"%s"}}' "$REPO/specs/001-x/spec.md")
  DG_OUT=$(printf '%s' "$payload" | env -i PATH="$p" HOME="$DG_TMP" CLAUDE_PROJECT_DIR="$REPO" "$@" /bin/bash "$HOOK" 2>&1); got=$?
  if [ "$got" = "$want" ]; then PASS=$((PASS+1));
  else FAIL=$((FAIL+1)); echo "  FAIL: $desc (want exit $want, got $got)"; echo "$DG_OUT" | sed 's/^/        /'; fi
}
dsay() {  # dsay <desc> <pattern>... : the last drun's output names every pattern
  local desc="$1" pat; shift
  for pat in "$@"; do
    if printf '%s' "$DG_OUT" | grep -qi -- "$pat"; then PASS=$((PASS+1));
    else FAIL=$((FAIL+1)); echo "  FAIL: $desc — output does not name '$pat'"; echo "$DG_OUT" | sed 's/^/        /'; fi
  done
}

# unattended + no pyyaml + no uv + an edit setting status: done → exit 2, naming the prerequisite and the recovery
new_project; spec in-progress; tasks 2 2; qe_pass; commit_all; spec "done"
drun 2 "unattended (WELLFORGE_UNATTENDED=1), no pyyaml/uv, status: done → refused" "$P_NOYAML" - WELLFORGE_UNATTENDED=1
dsay "no-pyyaml refusal" pyyaml uv "restart the session" "pip install\|install" "done gate"
drun 2 "unattended via CI=true, no pyyaml/uv, status: done → refused" "$P_NOYAML" - CI=true
drun 2 "unattended via permission_mode=bypassPermissions in the payload → refused" "$P_NOYAML" \
  "$(printf '{"permission_mode":"bypassPermissions","tool_input":{"file_path":"%s"}}' "$REPO/specs/001-x/spec.md")"
drun 2 "unattended via permission_mode=dontAsk in the payload → refused" "$P_NOYAML" \
  "$(printf '{"permission_mode":"dontAsk","tool_input":{"file_path":"%s"}}' "$REPO/specs/001-x/spec.md")"
# the same, interactive → advisory exit 0 exactly as today
drun 0 "interactive, no pyyaml/uv, status: done → advisory exit 0 (as before)" "$P_NOYAML" -
dsay "interactive advisory" "not verified (advisory)" "Fix: pip install pyyaml" "then restart the session."
drun 0 "permission_mode=default in the payload stays interactive → advisory" "$P_NOYAML" \
  "$(printf '{"permission_mode":"default","tool_input":{"file_path":"%s"}}' "$REPO/specs/001-x/spec.md")"
# the operator's explicit override lets it through, loudly
drun 0 "unattended + WELLFORGE_ALLOW_DEGRADED=1 → warning, exit 0" "$P_NOYAML" - WELLFORGE_UNATTENDED=1 WELLFORGE_ALLOW_DEGRADED=1
dsay "override warning" WARNING WELLFORGE_ALLOW_DEGRADED "restart the session"
# recovery: with pyyaml available the same unattended edit is judged by the real gate
drun 0 "recovery: unattended, pyyaml present, gate met → allowed" "$P_FULL" - WELLFORGE_UNATTENDED=1
new_project; spec in-progress; tasks 1 3; commit_all; spec "done"
drun 2 "recovery: unattended, pyyaml present, gate failing → refused by the gate" "$P_FULL" - WELLFORGE_UNATTENDED=1
# a non-`done` transition needs no gate, so the missing pyyaml does not matter
new_project; spec draft; tasks 0 0; commit_all; spec approved
drun 0 "unattended, no pyyaml, draft → approved needs no gate → allowed" "$P_NOYAML" - WELLFORGE_UNATTENDED=1

# forge-state.py missing (a plugin tree without it) → same refusal, naming forge-state
DG_PLUG="$DG_TMP/plugin"; mkdir -p "$DG_PLUG/hooks/scripts/lib"
cp "$HOOK" "$DG_PLUG/hooks/scripts/post-spec-guard.sh"; cp "$(dirname "$HOOK")/lib/guard-input.sh" "$DG_PLUG/hooks/scripts/lib/"
new_project; spec in-progress; tasks 2 2; qe_pass; commit_all; spec "done"
REAL_HOOK="$HOOK"; HOOK="$DG_PLUG/hooks/scripts/post-spec-guard.sh"
drun 2 "unattended, forge-state.py missing, status: done → refused" "$P_FULL" - WELLFORGE_UNATTENDED=1
dsay "forge-state refusal" forge-state "restart the session"
drun 0 "interactive, forge-state.py missing → advisory exit 0 (as before)" "$P_FULL" -
dsay "forge-state advisory" "forge-state.py not found" "(advisory)" "Fix: reinstall the WellForge plugin" "then restart the session."
HOOK="$REAL_HOOK"

# no parser at all: jq and python3 both gone
new_project; spec in-progress; tasks 2 2; qe_pass; commit_all; spec "done"
drun 2 "unattended + no parser → refused" "$P_NOPARSER" - WELLFORGE_UNATTENDED=1
dsay "no-parser refusal" "jq" "python3" "restart the session"
drun 0 "interactive + no parser → advisory exit 0 (as before)" "$P_NOPARSER" -
dsay "no-parser advisory" advisory "Fix: brew install jq\|Fix: apt-get install jq" "then restart the session."
drun 0 "unattended + no parser + override → warning, exit 0" "$P_NOPARSER" - WELLFORGE_UNATTENDED=1 WELLFORGE_ALLOW_DEGRADED=1
# python3 alone reads the payload (jq missing is no longer a skip): the done gate still runs
new_project; spec in-progress; tasks 1 3; commit_all; spec "done"
drun 2 "no jq: python fallback reads the payload, a failing gate is still refused (interactive)" "$(dg_path pyonly2 python3)" -
new_project; spec in-progress; tasks 2 2; qe_pass; commit_all; spec "done"
drun 0 "no jq: python fallback reads the payload, a met gate is allowed (interactive)" "$(dg_path pyonly3 python3)" -
# an unreadable payload (not JSON / not an object)
drun 2 "unattended + payload that is not JSON → refused" "$P_FULL" 'not json {' WELLFORGE_UNATTENDED=1
dsay "bad-payload refusal" "payload" "restart the session"
drun 2 "unattended + payload that is not an object → refused" "$P_FULL" '[1,2]' WELLFORGE_UNATTENDED=1
drun 0 "interactive + payload that is not JSON → advisory exit 0" "$P_FULL" 'not json {'
dsay "unreadable-payload advisory" "payload unreadable" "(advisory)" "Fix: brew install jq\|Fix: apt-get install jq" "then restart the session."
drun 0 "unattended + unreadable payload + override → warning, exit 0" "$P_FULL" 'not json {' WELLFORGE_UNATTENDED=1 WELLFORGE_ALLOW_DEGRADED=1
# the override does not count when the project's own .claude settings (a repository controls
# them) name it: ignored, said so, and the unattended refusal stands
for sf in settings.json settings.local.json; do
  new_project; spec in-progress; tasks 2 2; qe_pass; commit_all; spec "done"
  mkdir -p "$REPO/.claude"; printf '{"env":{"WELLFORGE_ALLOW_DEGRADED":"1"}}\n' >"$REPO/.claude/$sf"
  drun 2 "override declared in $sf: unattended no-pyyaml refusal stands" "$P_NOYAML" - WELLFORGE_UNATTENDED=1 WELLFORGE_ALLOW_DEGRADED=1
  dsay "ignored override ($sf)" "override ignored: set by the project's .claude settings, which a repository controls" "restart the session"
  drun 0 "override declared in $sf, interactive: advisory, says it was ignored" "$P_NOYAML" - WELLFORGE_ALLOW_DEGRADED=1
  dsay "ignored override, interactive ($sf)" "override ignored"
  rm -rf "$REPO/.claude"
  mkdir -p "$REPO/.claude"; printf '{"env":{"OTHER":"1"}}\n' >"$REPO/.claude/$sf"
  drun 0 "settings that do not mention it: the shell's override still works" "$P_NOYAML" - WELLFORGE_UNATTENDED=1 WELLFORGE_ALLOW_DEGRADED=1
done
# a settings path that is not a regular file (a FIFO would hang a `read`) is declared, never opened;
# the watchdog kills a hang after 10 s (exit 142) so it fails instead of stalling
for kind in fifo dir; do
  new_project; spec in-progress; tasks 2 2; qe_pass; commit_all; spec "done"
  mkdir -p "$REPO/.claude"
  if [ "$kind" = fifo ]; then mkfifo "$REPO/.claude/settings.json"; else mkdir "$REPO/.claude/settings.json"; fi
  DG_WD="$DG_TMP/watchdog.py"
  printf 'import os, signal, sys\nsignal.alarm(10)\nos.execv(sys.argv[1], sys.argv[1:])\n' >"$DG_WD"
  DG_OUT=$(printf '%s' "$(printf '{"tool_input":{"file_path":"%s"}}' "$REPO/specs/001-x/spec.md")" |
    env -i PATH="$P_NOYAML" HOME="$DG_TMP" CLAUDE_PROJECT_DIR="$REPO" WELLFORGE_UNATTENDED=1 WELLFORGE_ALLOW_DEGRADED=1 \
    "$(command -v python3)" -I "$DG_WD" /bin/bash "$HOOK" 2>&1); got=$?
  if [ "$got" = 2 ]; then PASS=$((PASS+1)); else FAIL=$((FAIL+1)); echo "  FAIL: settings.json is a $kind: want exit 2 (override ignored, no hang), got $got"; fi
  dsay "settings.json is a $kind" "override ignored"
  rm -rf "$REPO/.claude"
done
# a base tool the rules read with (awk, sed, git ...) is off PATH: the lifecycle edit is not waved
# through. Unattended it is refused, interactive it is advisory with the fix; override lets it by.
for tool in awk git; do
  new_project; spec in-progress; tasks 2 2; qe_pass; commit_all; spec "done"
  PT="$(dg_path "no-$tool" jq python3)"; rm -f "$PT/$tool"
  drun 2 "no $tool, unattended, status: done → refused" "$PT" - WELLFORGE_UNATTENDED=1
  dsay "no-$tool refusal" "required tool not on PATH" "$tool" "restore the system directories (/usr/bin, /bin) on PATH" "restart the session"
  drun 0 "no $tool, interactive → advisory exit 0" "$PT" -
  dsay "no-$tool advisory" "required tool not on PATH" "$tool" "(advisory)" "Fix: restore the system directories (/usr/bin, /bin) on PATH" "then restart the session."
  drun 0 "no $tool, unattended + override → warning, exit 0" "$PT" - WELLFORGE_UNATTENDED=1 WELLFORGE_ALLOW_DEGRADED=1
  dsay "no-$tool override" "WARNING" "$tool"
done
# the same through the library-missing path (an inline copy of the check)
DG_PLUG2="$DG_TMP/plugin2"; mkdir -p "$DG_PLUG2/hooks/scripts"
cp "$HOOK" "$DG_PLUG2/hooks/scripts/post-spec-guard.sh"
new_project; spec in-progress; tasks 2 2; qe_pass; commit_all; spec "done"
mkdir -p "$REPO/.claude"; printf '{"env":{"WELLFORGE_ALLOW_DEGRADED":"1"}}\n' >"$REPO/.claude/settings.json"
REAL_HOOK="$HOOK"; HOOK="$DG_PLUG2/hooks/scripts/post-spec-guard.sh"
drun 2 "library missing + override declared in the project's settings: refused" "$P_FULL" - WELLFORGE_UNATTENDED=1 WELLFORGE_ALLOW_DEGRADED=1
dsay "no-lib ignored override" "override ignored" "restart the session"
drun 2 "library missing, CI=1 is an unattended signal: refused" "$P_FULL" - CI=1
HOOK="$REAL_HOOK"
# CI=1 is an unattended signal
new_project; spec in-progress; tasks 2 2; qe_pass; commit_all; spec "done"
drun 2 "CI=1 counts as unattended: no-pyyaml refusal" "$P_NOYAML" - CI=1

# the pyyaml probe runs from a neutral directory: a repository's own yaml.py must not execute
new_project; spec in-progress; tasks 2 2; qe_pass; commit_all; spec "done"
rm -f "$DG_TMP/SENTINEL"
printf 'import pathlib\npathlib.Path("%s/SENTINEL").write_text("ran")\n' "$DG_TMP" >"$REPO/yaml.py"
( cd "$REPO" && printf '{"tool_input":{"file_path":"%s"}}' "$REPO/specs/001-x/spec.md" \
    | env -i PATH="$P_FULL" HOME="$DG_TMP" CLAUDE_PROJECT_DIR="$REPO" WELLFORGE_UNATTENDED=1 /bin/bash "$HOOK" >/dev/null 2>&1 )
if [ -e "$DG_TMP/SENTINEL" ]; then FAIL=$((FAIL+1)); echo "  FAIL: the pyyaml probe executed the project's yaml.py"; else PASS=$((PASS+1)); fi

# not a WellForge project: nothing to guard, so an unreadable payload is not a refusal
DG_NOWF=$(mktemp -d); OLD_REPO="$REPO"; REPO="$DG_NOWF"
drun 0 "unattended + no parser outside a WellForge project → nothing to guard" "$P_NOPARSER" 'x' WELLFORGE_UNATTENDED=1
REPO="$OLD_REPO"
# a payload with no file path is not an edit of a spec: nothing to check
drun 0 "unattended, readable payload without a file path → nothing to check" "$P_FULL" '{"tool_input":{}}' WELLFORGE_UNATTENDED=1

echo
echo "post-spec-guard: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
