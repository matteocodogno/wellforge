#!/usr/bin/env bash
# release.sh — cut a PLUGIN (`plugin-vX.Y.Z`), TEMPLATE (`vX.Y.Z`) or GATES (`gates-vN`) release.
#
#   scripts/release.sh plugin   patch|minor|major|X.Y.Z             # plan only (default)
#   scripts/release.sh plugin   minor --execute                     # bump, check, commit, tag
#   scripts/release.sh template minor --execute --push              # ...and push main + the tag
#   scripts/release.sh gates    --execute --push                    # gates: always the next N
#   ...  --skip-ci                  # tag without a green CI run on HEAD (banner + tag message)
# Protected main (no direct push): two operations, a pull request between them —
#   scripts/release.sh plugin X.Y.Z --prepare --execute --push   # on release/plugin-vX.Y.Z: commit, no tag
#   scripts/release.sh plugin X.Y.Z --publish --execute --push   # on the merged commit: tag, push the tag only
#
# The CLI has its own script (release-cli.sh, two commits because of the Formula sha) —
# `mise run release:cli` runs it. Plugin and template had only a prose checklist in
# /wellforge:release, executed by hand — every step a chance to miss one of the four places
# the plugin version lives, or to tag a tree nobody checked. Mechanical steps belong in a
# script; the prose stays the WHY (docs/VERSIONING.md) and the judgement (which increment).
# The gates series was a bare tag cut by hand, with no check that anything a consumer pins
# had changed, that the tag was free, or that the commit carried no other series' tag.
#
# What it does, in order, and refuses rather than guesses at each step:
#   1. preflight  on main, clean tree, level with origin/main, tag free locally AND on origin,
#                 and the `ci` workflow GREEN on HEAD — the only place every preset's own gates
#                 run. Step 4 is --quick and cannot see them: v0.13.0 and plugin-v2.63.0 were
#                 cut on a main already red in generated-gates (pulumi-gcp-ts).
#   2. notes      the migration entry for this version exists (PLUGIN- / TEMPLATE-MIGRATIONS):
#                 it is written with the change, not at release time, so a missing one is a
#                 change nobody examined — refused, not stubbed. Gates: something a consumer
#                 pins (gates/, a reusable workflow) changed since the last gates tag
#   3. bump       plugin: plugin.json, marketplace.json version + source.ref, the AGENTS.md
#                 versions line, the Codex install ref, then regenerates the Codex package
#                 template: copier.yml's template_version default, the AGENTS.md versions line
#                 gates: the AGENTS.md versions line only — copier.yml's gates_ref default is
#                 a TEMPLATE file, moved by a template release, never in this commit
#   4. prove      scripts/check-all.sh on the BUMPED tree — the tree that gets tagged
#   5. commit+tag `chore(<series>): release …`, an annotated tag, and exactly one tag on it
#   6. push       only with --push: main first, then the tag (release-guard runs on the tag)
#
# Anything that stops it between 3 and 5 restores the tree, so a retry starts clean.
#
# --prepare and --publish split that sequence around a protected pull request, for a main
# that refuses direct pushes. GitHub's rebase merge writes NEW commits, so a tag cut before
# the merge would name a commit main never contains: the tag can only be cut after it.
#   --prepare  on a branch named exactly release/<tag>, containing origin/main, whose
#              origin/main has CI green: steps 2-4 as above, then the release commit, NO tag.
#              --push pushes that branch (never main); open the PR from it. Re-running it
#              on the prepared commit (explicit version) says so and changes nothing.
#   --publish  needs the exact version (X.Y.Z, or N for gates) and a checkout whose HEAD is
#              the merged release commit (--sha pins the approved one). It refuses unless
#              that commit is on origin/main, is the `chore(<series>): release …` commit that
#              moved the version to exactly this one and touches only the release files,
#              main has not moved to another version since, the `ci` run on that commit is
#              green AND every required status check of main is green on it, and the tag is
#              free. Then check-all, the annotated tag (same message, evals status included)
#              and, with --push, a push of THE TAG ONLY. A tag already on that commit is
#              reported as published (or, local only, pushed); on any other commit, refused.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1

SERIES=""; BUMP=""; EXECUTE=0; PUSH=0; SKIP_CHECKS=0; SKIP_CI=0; TOUCHED=(); MODE=classic; PIN_SHA=""
say() { printf '%s\n' "$*"; }
step() { printf '\n[%s/6] %s\n' "$1" "$2"; }
die() {
  printf 'error: %s\n' "$*" >&2
  if [ "${#TOUCHED[@]}" -gt 0 ]; then
    git checkout -q -- "${TOUCHED[@]}" 2>/dev/null
    git clean -qfd -- wellforge-codex-plugin 2>/dev/null
    printf '       (the uncommitted bump was reverted — the tree is as it was)\n' >&2
  fi
  exit 1
}

while [ $# -gt 0 ]; do
  case "$1" in
    plugin|template|gates) SERIES="$1"; shift ;;
    patch|minor|major) BUMP="$1"; shift ;;
    [0-9]*.[0-9]*.[0-9]*) BUMP="$1"; shift ;;
    [0-9]|[0-9][0-9]|[0-9][0-9][0-9]) BUMP="$1"; shift ;;   # gates-vN, --publish only
    --execute) EXECUTE=1; shift ;;
    --push) PUSH=1; shift ;;
    --prepare) [ "$MODE" = classic ] || die "--prepare and --publish are two separate operations"; MODE=prepare; shift ;;
    --publish) [ "$MODE" = classic ] || die "--prepare and --publish are two separate operations"; MODE=publish; shift ;;
    --sha) PIN_SHA="${2:-}"; [ -n "$PIN_SHA" ] || die "--sha needs a commit"; shift 2 ;;
    # For the script's own test matrix, which cannot afford a full check-all per case.
    # Also skips the CI lookup: the matrix's origin is a local bare repo with no Actions.
    --skip-checks) SKIP_CHECKS=1; SKIP_CI=1; shift ;;
    --skip-ci) SKIP_CI=1; shift ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done
[ -n "$SERIES" ] || die "which series? plugin | template"
[ -z "$PIN_SHA" ] || [ "$MODE" = publish ] || die "--sha belongs to --publish"
if [ "$MODE" = publish ]; then
  case "$SERIES/$BUMP" in
    gates/[0-9]*.*|gates/patch|gates/minor|gates/major|gates/) die "--publish needs the exact gates number: scripts/release.sh gates N --publish" ;;
    gates/*) ;;
    */*.*.*) ;;
    *) die "--publish needs the exact version that was merged (X.Y.Z), not '${BUMP:-nothing}'" ;;
  esac
elif [ "$SERIES" = gates ]; then
  [ -z "$BUMP" ] || die "gates is a plain counter — no increment: scripts/release.sh gates [--execute] [--push]"
else
  case "$BUMP" in *.*.*|patch|minor|major) ;; "") die "which version? patch | minor | major | X.Y.Z" ;;
    *) die "not a version: $BUMP" ;; esac
fi
[ "$PUSH" -eq 1 ] && [ "$EXECUTE" -eq 0 ] && die "--push needs --execute"

# ── versions, read from a commit (or the working tree when rev is empty) ─────────────
filerev() { if [ -n "$1" ]; then git show "$1:$2" 2>/dev/null; else cat "$2" 2>/dev/null; fi; }
version_at() {   # version_at <rev|''> — the series' version as that tree records it
  case "$SERIES" in
    plugin) filerev "$1" wellforge-plugin/.claude-plugin/plugin.json \
              | python3 -c 'import json,sys;print(json.load(sys.stdin)["version"])' 2>/dev/null ;;
    template) filerev "$1" copier.yml | awk '/^template_version:/{f=1} f&&/default:/{gsub(/[" ]/,"",$2);print $2;exit}' ;;
    gates) filerev "$1" AGENTS.md | grep -m1 -o '`gates-v[0-9]*`' | tr -dc 0-9 ;;
  esac
}
newer() { python3 -c "import sys;a,b=(tuple(map(int,v.split('.'))) for v in sys.argv[1:]);sys.exit(0 if b>a else 1)" "$1" "$2"; }
tag_for() { case "$SERIES" in plugin) echo "plugin-v$1" ;; gates) echo "gates-v$1" ;; *) echo "v$1" ;; esac; }
release_msg() { case "$SERIES" in plugin) echo "chore(plugin): release $1" ;; gates) echo "chore(gates): release gates-v$1" ;;
                  *) echo "chore(template): release v$1" ;; esac; }
release_files() {   # what a release commit of this series may touch (prefixes end in /)
  case "$SERIES" in
    plugin) printf '%s\n' wellforge-plugin/.claude-plugin/plugin.json .claude-plugin/marketplace.json AGENTS.md \
              adapters/codex/README.md wellforge-codex-plugin/ ;;
    gates) echo AGENTS.md ;;
    *) printf '%s\n' copier.yml AGENTS.md ;;
  esac
}

# ── current version and the next one ─────────────────────────────────────────────────
if [ "$MODE" = publish ]; then
  next="$BUMP"; tag="$(tag_for "$next")"
  say "publish $SERIES $next   (tag $tag) — from the merged release commit"
else
if [ "$SERIES" = gates ]; then
  # The highest gates-vN, local or on origin: a clone without tags must not conclude the
  # series starts over.
  cur="$( { git tag -l 'gates-v*'; git ls-remote --tags --refs origin 'gates-v*' 2>/dev/null | sed 's#.*refs/tags/##'; } \
          | sed -n 's/^gates-v\([0-9][0-9]*\)$/\1/p' | sort -n | tail -1)"
else
  cur="$(version_at "")"
fi
[ -n "$cur" ] || die "cannot read the current $SERIES version"
# --prepare re-run on the commit it already made: report it, change nothing.
if [ "$MODE" = prepare ] && [ -n "$BUMP" ] && [ "$BUMP" = "$cur" ] && [ "$SERIES" != gates ] \
   && [ "$(git log -1 --format=%s)" = "$(release_msg "$cur")" ]; then
  say "release $SERIES $cur is already prepared at $(git rev-parse --short HEAD) ($(git log -1 --format=%s))"
  [ -z "$(git status --porcelain --untracked-files=no)" ] || die "tracked files are modified on top of the prepared commit"
  if [ "$PUSH" -eq 1 ]; then
    br="$(git rev-parse --abbrev-ref HEAD)"
    [ "$br" = "release/$(tag_for "$cur")" ] || die "not on release/$(tag_for "$cur")"
    git push -q origin "HEAD:refs/heads/$br" || die "push of $br failed"
    say "  ok — $br pushed"
  fi
  exit 0
fi
case "$BUMP" in
  "") next=$((cur + 1)) ;;
  patch|minor|major)
    next="$(python3 - "$cur" "$BUMP" <<'PY'
import sys
M, m, p = map(int, sys.argv[1].split("."))
b = sys.argv[2]
print(f"{M+1}.0.0" if b == "major" else f"{M}.{m+1}.0" if b == "minor" else f"{M}.{m}.{p+1}")
PY
)" ;;
  *) next="$BUMP" ;;
esac
newer "$cur" "$next" || die "$next is not newer than the current $SERIES version $cur"
tag="$(tag_for "$next")"
say "release $SERIES: $cur -> $next   (tag $tag)"
fi
if [ "$EXECUTE" -eq 0 ]; then
  say "plan only — re-run with --execute (and --push to publish). Steps:"
  sed -n '21,37p' "$0" | sed 's/^# \{0,1\}/  /'
fi

# A plan reports what --execute would refuse; only --execute refuses.
cifail() { if [ "$EXECUTE" -eq 1 ]; then die "$*"; else say "  note: --execute would refuse — $*"; fi; }
# ci_green <sha> <what>: the `ci` workflow's run for that commit on main concluded success.
ci_green() {
  local sha="$1" ci ci_status ci_concl ci_id short; short="$(git rev-parse --short "$1")"
  command -v gh >/dev/null 2>&1 || { cifail "gh is not installed — cannot read CI on $short (--skip-ci to tag anyway)"; return; }
  if ! ci="$(gh run list --workflow ci.yml --branch main --commit "$sha" --limit 1 \
          --json databaseId,status,conclusion --jq '.[0] | "\(.status)|\(.conclusion)|\(.databaseId)"' 2>/dev/null)"; then
    cifail "cannot read CI from GitHub (gh auth status?) — --skip-ci to tag anyway"; return
  fi
  IFS='|' read -r ci_status ci_concl ci_id <<<"$ci"
  case "$ci_status/$ci_concl" in
    completed/success) say "  ok — CI green on $short (run $ci_id)" ;;
    /*|null/*) cifail "no CI run for $short on main yet — wait for it (gh run list --branch main)" ;;
    completed/*) cifail "CI is $ci_concl on $short — red means no tag. Fix it, or for a transient failure: gh run rerun $ci_id --failed" ;;
    *) cifail "CI is still $ci_status on $short — gh run watch $ci_id, then release" ;;
  esac
}
# required_green <sha>: every status check main's protection requires is green on that commit.
# A check that cannot be read is not a pass: refused, never assumed.
required_green() {
  local sha="$1" req runs missing
  if ! req="$(gh api 'repos/{owner}/{repo}/branches/main/protection/required_status_checks' --jq '.contexts[]' 2>/dev/null)"; then
    cifail "cannot read main's required status checks (gh api …/protection/required_status_checks) — unverified"; return
  fi
  [ -n "$req" ] || { say "  note: main requires no status checks — the ci run above is the whole verdict"; return; }
  if ! runs="$(gh api "repos/{owner}/{repo}/commits/$sha/check-runs?per_page=100" --paginate \
          --jq '.check_runs[] | "\(.name)\t\(.status)\t\(.conclusion)"' 2>/dev/null)"; then
    cifail "cannot read the check runs on $(git rev-parse --short "$sha") — unverified"; return
  fi
  missing="$(python3 - "$req" "$runs" <<'PY'
import sys
req = [r for r in sys.argv[1].splitlines() if r.strip()]
seen = {}
for line in sys.argv[2].splitlines():
    p = line.split("\t")
    if len(p) == 3:
        seen.setdefault(p[0], []).append((p[1], p[2]))
for r in req:
    got = seen.get(r, [])
    # Every run of a required name must have concluded success (a re-run leaves the old one).
    ok = got and any(s == "completed" and c == "success" for s, c in got) \
         and not any(s != "completed" for s, c in got)
    if not ok:
        print(f"{r} ({', '.join(f'{s}/{c}' for s, c in got) or 'no run'})")
PY
)"
  if [ -n "$missing" ]; then
    cifail "required checks not green on $(git rev-parse --short "$sha"): $(printf '%s' "$missing" | head -5 | paste -sd ';' -)"
  else
    say "  ok — all $(printf '%s\n' "$req" | wc -l | tr -d ' ') required checks green on $(git rev-parse --short "$sha")"
  fi
}
tag_free() {   # tag_free — refuse a tag that exists locally or on origin
  git rev-parse -q --verify "refs/tags/$tag" >/dev/null && die "tag $tag already exists locally"
  [ -z "$(git ls-remote --tags origin "refs/tags/$tag" 2>/dev/null)" ] || die "tag $tag already exists on origin"
}

# ── 1. preflight ──────────────────────────────────────────────────────────────────────
step 1 "preflight"
[ -z "$(git status --porcelain --untracked-files=no)" ] || die "tracked files are modified — commit or stash first"
git fetch -q origin main 2>/dev/null || die "cannot fetch origin/main"
case "$MODE" in
classic)
  [ "$(git rev-parse --abbrev-ref HEAD)" = main ] || die "not on main"
  [ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] \
    || say "  note: main is not level with origin/main ($(git rev-list --count origin/main..HEAD) ahead, $(git rev-list --count HEAD..origin/main) behind)"
  [ "$(git rev-list --count HEAD..origin/main)" -eq 0 ] || die "main is behind origin/main — pull --rebase first"
  tag_free
  say "  ok — main, clean, tag $tag free"
  # CI on the commit being released. A release commit only bumps version strings, so HEAD's run
  # is the verdict on everything the tag will carry.
  sha="$(git rev-parse HEAD)"
  if [ "$SKIP_CI" -eq 1 ]; then
    say "  CI NOT CHECKED (--skip-ci) — the tag message will say so"
  else
    if [ "$(git rev-parse origin/main)" != "$sha" ]; then
      cifail "HEAD is not on origin yet, so CI has not run on it — push main, wait for CI (gh run watch), then release"
    else
      ci_green "$sha"
    fi
  fi
  ;;
prepare)
  br="$(git rev-parse --abbrev-ref HEAD)"
  [ "$br" = "release/$tag" ] || die "--prepare runs on a branch named release/$tag (now: $br) — git switch -c release/$tag origin/main"
  git merge-base --is-ancestor origin/main HEAD || die "release/$tag does not contain origin/main — rebase it onto origin/main first"
  tag_free
  say "  ok — release/$tag, clean, contains origin/main, tag $tag free"
  # The candidate itself is verified by the pull request's own checks and again by --publish;
  # here, the base it builds on must already be green.
  if [ "$SKIP_CI" -eq 1 ]; then
    say "  CI NOT CHECKED (--skip-ci)"
  else
    ci_green "$(git rev-parse origin/main)"
  fi
  ;;
publish)
  git fetch -q origin "+refs/tags/$tag:refs/tags/$tag" 2>/dev/null || true
  sha="$(git rev-parse HEAD)"
  if [ -n "$PIN_SHA" ]; then
    pinned="$(git rev-parse -q --verify "$PIN_SHA^{commit}" 2>/dev/null)" || die "--sha $PIN_SHA is not a commit here (git fetch origin?)"
    [ "$pinned" = "$sha" ] || die "HEAD is $(git rev-parse --short HEAD), not the approved $PIN_SHA — git checkout $PIN_SHA"
  fi
  git merge-base --is-ancestor "$sha" origin/main || die "$(git rev-parse --short "$sha") is not on origin/main — merge the release PR first"
  [ "$(git log -1 --format=%s "$sha")" = "$(release_msg "$next")" ] \
    || die "$(git rev-parse --short "$sha") is not the release commit ('$(git log -1 --format=%s "$sha")', expected '$(release_msg "$next")')"
  have="$(version_at "$sha")"; [ "$have" = "$next" ] || die "the release commit records $SERIES ${have:-?}, not $next"
  cur="$(version_at "$sha^")"; [ -n "$cur" ] || die "cannot read the $SERIES version before the release commit"
  newer "$cur" "$next" || die "the release commit does not move $SERIES forward ($cur -> $next)"
  main_v="$(version_at origin/main)"
  [ "$main_v" = "$next" ] || die "superseded — origin/main now records $SERIES $main_v, not $next"
  stray="$(python3 - "$(release_files)" "$(git diff --name-only "$sha^" "$sha")" <<'PY'
import sys
allowed = [a for a in sys.argv[1].splitlines() if a]
for f in sys.argv[2].splitlines():
    if f and not any(f == a or (a.endswith("/") and f.startswith(a)) for a in allowed):
        print(f)
PY
)"
  [ -z "$stray" ] || die "the release commit touches more than the version files: $(printf '%s' "$stray" | paste -sd ' ' -)"
  if [ "$SERIES" = plugin ]; then
    python3 - "$next" <<'PY' || die "the release commit's version files disagree"
import json, sys
n = sys.argv[1]
m = json.load(open(".claude-plugin/marketplace.json"))["plugins"][0]
problems = []
if m["version"] != n: problems.append(f"marketplace version {m['version']}")
if m["source"].get("ref") != f"plugin-v{n}": problems.append(f"marketplace ref {m['source'].get('ref')}")
if json.load(open("wellforge-codex-plugin/plugin.json"))["version"] != n: problems.append("Codex package version")
a = open("AGENTS.md").read()
if f"plugin-v{n}" not in a or f"plugin `{n}`" not in a: problems.append("AGENTS.md versions line")
if problems: sys.exit("error: " + "; ".join(problems))
PY
  fi
  # A tag already on THIS commit is a release published before (or created and not pushed):
  # idempotent. On any other commit it is a different release — refused.
  remote_tag="$(git ls-remote --tags origin "refs/tags/$tag^{}" "refs/tags/$tag" 2>/dev/null | awk '{print $1}' | tail -1)"
  local_tag="$(git rev-parse -q --verify "refs/tags/$tag^{commit}" 2>/dev/null || true)"
  for t in "$remote_tag" "$local_tag"; do
    [ -z "$t" ] || [ "$t" = "$sha" ] || die "tag $tag already exists on another commit ($t)"
  done
  if [ -n "$remote_tag" ]; then
    say "  $tag is already published on $(git rev-parse --short "$sha") — nothing to do"
    say "  release-guard: gh run list --branch $tag"
    exit 0
  fi
  say "  ok — $(git rev-parse --short "$sha") is the merged release commit ($cur -> $next), on origin/main, main still at $next"
  if [ "$SKIP_CI" -eq 1 ]; then
    say "  CI NOT CHECKED (--skip-ci) — the tag message will say so"
  else
    ci_green "$sha"
    command -v gh >/dev/null 2>&1 && required_green "$sha"
  fi
  ;;
esac

# ── 2. migration notes — gates: what changed for the projects that pin it ────────────
if [ "$SERIES" = gates ]; then
  step 2 "what changed since gates-v$cur"
  git rev-parse -q --verify "refs/tags/gates-v$cur" >/dev/null \
    || git fetch -q origin "refs/tags/gates-v$cur:refs/tags/gates-v$cur" 2>/dev/null \
    || die "cannot read gates-v$cur to compare against"
  # What a consumer pins: gates/ and every reusable workflow (`on: workflow_call`). ci.yml,
  # pages.yml and release.yml are this repo's own and do not count.
  reusable=()
  for f in .github/workflows/*.yml; do
    [ "$f" = .github/workflows/ci.yml ] && continue
    grep -qE '^[[:space:]]+workflow_call:' "$f" && reusable+=("$f")
  done
  changed="$(git diff --name-only "gates-v$cur" HEAD -- gates "${reusable[@]}")"
  [ -n "$changed" ] || die "nothing under gates/ or in a reusable workflow changed since gates-v$cur — no gates release to cut"
  printf '%s\n' "$changed" | sed 's/^/  /'
  nchanged="$(printf '%s\n' "$changed" | wc -l | tr -d ' ')"
  say "  ok — $nchanged file(s) the projects get by pinning $tag"
else
  step 2 "migration notes"
  if [ "$SERIES" = plugin ]; then
    notes=wellforge-plugin/PLUGIN-MIGRATIONS.md; head_re="^## ${next//./\\.}( |$)"; head_shown="$next"
  else
    notes=docs/TEMPLATE-MIGRATIONS.md; head_re="^## v${next//./\\.}( |$)"; head_shown="v$next"
  fi
  grep -qE "$head_re" "$notes" || die "$notes has no '## $head_shown' entry — write it (even 'nothing to do') before releasing"
  say "  ok — $notes has the $head_shown entry"
fi

[ "$EXECUTE" -eq 1 ] || { say; say "plan only: nothing changed."; exit 0; }

# ── 3. bump ───────────────────────────────────────────────────────────────────────────
if [ "$MODE" = publish ]; then
  step 3 "bump — already in the merged release commit ($cur -> $next)"
  say "  ok — nothing to change"
elif [ "$SERIES" = plugin ]; then
  step 3 "bump $cur -> $next"
  TOUCHED=(wellforge-plugin/.claude-plugin/plugin.json .claude-plugin/marketplace.json AGENTS.md
           adapters/codex/README.md wellforge-codex-plugin)
  python3 - "$cur" "$next" <<'PY' || die "bump failed"
import sys, re
cur, nxt = sys.argv[1:]
def sub(path, pairs, need):
    s = open(path).read(); n0 = s
    for a, b in pairs: s = s.replace(a, b)
    for b in need:
        if b not in s: sys.exit(f"{path}: '{b}' did not take")
    if s == n0: sys.exit(f"{path}: nothing changed")
    open(path, "w").write(s)
sub("wellforge-plugin/.claude-plugin/plugin.json", [(f'"version": "{cur}"', f'"version": "{nxt}"')], [f'"version": "{nxt}"'])
sub(".claude-plugin/marketplace.json", [(f'"version": "{cur}"', f'"version": "{nxt}"'),
    (f'"ref": "plugin-v{cur}"', f'"ref": "plugin-v{nxt}"')], [f'"version": "{nxt}"', f'"ref": "plugin-v{nxt}"'])
sub("adapters/codex/README.md", [(f"--ref plugin-v{cur}", f"--ref plugin-v{nxt}")], [f"--ref plugin-v{nxt}"])
# Only the versions paragraph: every other version in AGENTS.md is history.
lines = open("AGENTS.md").read().split("\n")
i = next(k for k, l in enumerate(lines) if l.startswith("- Latest tags:"))
for k in range(i, i + 6):
    lines[k] = lines[k].replace(f"plugin-v{cur}", f"plugin-v{nxt}").replace(f"plugin `{cur}`", f"plugin `{nxt}`")
para = "\n".join(lines[i:i + 6])
if f"plugin-v{nxt}" not in para or f"plugin `{nxt}`" not in para:
    sys.exit("AGENTS.md versions paragraph did not take the new plugin version")
open("AGENTS.md", "w").write("\n".join(lines))
PY
  # python3 with pyyaml first, uv as the fallback — the same order as check-all.sh's pyrun.
  # uv alone made a machine without it unable to release (and release.test.sh red) even
  # with a perfectly good .venv; neither available is a clear refusal, not a mystery.
  if python3 -c "import yaml" >/dev/null 2>&1; then gen=(python3)
  elif command -v uv >/dev/null 2>&1; then gen=(uv run -q --with pyyaml python)
  else die "the Codex package needs python3 with pyyaml, or uv — run 'mise run setup'"
  fi
  "${gen[@]}" adapters/codex/generate.py --package wellforge-codex-plugin \
    --marketplace .agents/plugins/marketplace.json >/dev/null 2>&1 || die "Codex package regeneration failed"
elif [ "$SERIES" = gates ]; then
  step 3 "bump $cur -> $next"
  TOUCHED=(AGENTS.md)
  python3 - "$cur" "$next" <<'PY' || die "bump failed"
import sys
cur, nxt = sys.argv[1:]
lines = open("AGENTS.md").read().split("\n")
i = next(k for k, l in enumerate(lines) if l.startswith("- Latest tags:"))
for k in range(i, i + 6):
    lines[k] = lines[k].replace(f"`gates-v{cur}`", f"`gates-v{nxt}`")
if f"`gates-v{nxt}`" not in "\n".join(lines[i:i + 6]):
    sys.exit("AGENTS.md versions paragraph did not take the new gates version")
open("AGENTS.md", "w").write("\n".join(lines))
PY
else
  step 3 "bump $cur -> $next"
  TOUCHED=(copier.yml AGENTS.md)
  python3 - "$cur" "$next" <<'PY' || die "bump failed"
import sys, re
cur, nxt = sys.argv[1:]
s = open("copier.yml").read()
s2 = re.sub(r'(template_version:\n(?:  .*\n)*?  default: )"' + re.escape(cur) + '"', r'\g<1>"' + nxt + '"', s, count=1)
if s2 == s: sys.exit("copier.yml: template_version default did not take")
open("copier.yml", "w").write(s2)
lines = open("AGENTS.md").read().split("\n")
i = next(k for k, l in enumerate(lines) if l.startswith("- Latest tags:"))
lines[i] = lines[i].replace(f"`v{cur}` (template series", f"`v{nxt}` (template series")
if f"`v{nxt}` (template series" not in lines[i]:
    sys.exit("AGENTS.md versions line did not take the new template version")
open("AGENTS.md", "w").write("\n".join(lines))
PY
fi
[ "$MODE" = publish ] || { git --no-pager diff --stat; say "  ok"; }

# ── 4. prove the bumped tree ──────────────────────────────────────────────────────────
step 4 "scripts/check-all.sh on the bumped tree"
if [ "$SKIP_CHECKS" -eq 1 ]; then
  say "  SKIPPED (--skip-checks) — this tag was not proven; do not push it"
else
  scripts/check-all.sh --quick || die "self-tests are red — red means no tag"
fi

# ── 5. commit + tag ───────────────────────────────────────────────────────────────────
tag_message() {
  if [ "$SERIES" = plugin ]; then
    # First NON-EMPTY line: the stale report opens with a blank line, and `head -1` tagged
    # plugin-v2.60.0 with an empty evals status.
    evals="$(scripts/check-evals-fresh.sh 2>/dev/null | grep -m1 -v '^[[:space:]]*$')"
    tag_msg="plugin $next — $evals"
  elif [ "$SERIES" = gates ]; then
    tag_msg="gates v$next — $nchanged file(s) changed since gates-v$cur"
  else
    tag_msg="template v$next"
  fi
  [ "$SKIP_CI" -eq 1 ] && [ "$SKIP_CHECKS" -eq 0 ] && tag_msg="$tag_msg (CI on the released commit NOT checked: --skip-ci)"
}
make_tag() {
  git tag -a "$tag" -m "$tag_msg" || die "tag failed${1:-}"
  others="$(git tag --points-at HEAD | grep -vx "$tag" || true)"
  [ -z "$others" ] || die "HEAD carries another tag too ($others) — never two series on one commit"
}
msg="$(release_msg "$next")"
case "$MODE" in
classic)
  step 5 "commit and tag"
  tag_message
  git add -A -- "${TOUCHED[@]}" || die "git add failed"
  git commit -q -m "$msg" || die "commit failed"
  TOUCHED=()
  make_tag " (the release commit stays — tag it by hand)"
  say "  ok — $(git log --oneline -1), tag $tag"
  ;;
prepare)
  step 5 "commit (no tag — it is cut after the merge, by --publish)"
  git add -A -- "${TOUCHED[@]}" || die "git add failed"
  git commit -q -m "$msg" || die "commit failed"
  TOUCHED=()
  say "  ok — $(git log --oneline -1)"
  ;;
publish)
  step 5 "tag the merged release commit"
  if [ -n "$local_tag" ]; then
    say "  ok — $tag already on $(git rev-parse --short "$sha") locally, not yet on origin"
  else
    tag_message
    make_tag
    say "  ok — tag $tag on $(git log --oneline -1)"
  fi
  ;;
esac

# ── 6. push ───────────────────────────────────────────────────────────────────────────
step 6 "push"
case "$MODE" in
classic)
  if [ "$PUSH" -eq 0 ]; then
    say "  not pushed. To publish:  git push origin main && git push origin $tag"
    exit 0
  fi
  git push -q origin main || die "push of main failed — the tag is still local"
  git push -q origin "$tag" || die "push of $tag failed (main is pushed) — retry: git push origin $tag"
  say "  ok — pushed. release-guard runs on the tag: gh run list --branch $tag"
  ;;
prepare)
  if [ "$PUSH" -eq 0 ]; then
    say "  not pushed. To propose it:  git push -u origin release/$tag && gh pr create --base main --head release/$tag"
  else
    git push -q -u origin "HEAD:refs/heads/release/$tag" || die "push of release/$tag failed"
    say "  ok — release/$tag pushed (main untouched). Next: gh pr create --base main --head release/$tag"
  fi
  say "  after the merge, on the merged commit:  scripts/release.sh $SERIES $next --publish --sha <merged sha> --execute --push"
  exit 0
  ;;
publish)
  if [ "$PUSH" -eq 0 ]; then
    say "  not pushed. To publish:  scripts/release.sh $SERIES $next --publish --execute --push  (pushes the tag only)"
    exit 0
  fi
  git push -q origin "refs/tags/$tag" || die "push of $tag failed — retry the same command"
  say "  ok — pushed $tag only (main untouched). release-guard runs on the tag: gh run list --branch $tag"
  ;;
esac
if [ "$SERIES" = gates ]; then
  dflt="$(awk '/^gates_ref:/{f=1} f&&/default:/{print $2;exit}' copier.yml)"
  [ "$dflt" = "$tag" ] || say "  note: new scaffolds still pin $dflt (copier.yml gates_ref default) — moving it is a template release"
fi
