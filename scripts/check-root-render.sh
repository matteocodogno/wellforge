#!/usr/bin/env bash
# A root-level render must not change across a template change that only adds the
# subdirectory layout (specs/20261130-monorepo-subdir, AC-1.4, AC-2.3, AC-3.3).
#
#   scripts/check-root-render.sh [--base <tag>] [preset…]
#
# Renders each preset twice with the same answers — from <tag> (default: the newest vX.Y.Z)
# and from the working tree (--vcs-ref HEAD, uncommitted changes included) — and diffs the
# two trees. Allowed to differ, and nowhere else: in .copier-answers.yml the `_commit` line
# and an added `repo_path: .`; in .forge/manifest.json the `"version"` line and an added
# `"repo_path": "."`. Anything else is a change to what every root-level project gets.
#
# A template change that MEANS to change what root-level projects get declares it: a commit
# since <tag> carrying the trailer `Root-Render: changed` (git commit --trailer
# "Root-Render: changed"). The check then reports the differences and exits 0, so the
# change is a recorded decision — one that belongs in docs/TEMPLATE-MIGRATIONS.md — and not
# an accident nobody saw. Without the trailer, any difference fails.
#
# Exit 0 = identical (modulo the above) or declared, 1 = an undeclared difference, 2 = could
# not run.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 2

BASE=""
PRESETS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --base) BASE="$2"; shift 2 ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) PRESETS+=("$1"); shift ;;
  esac
done
[ -n "$BASE" ] || BASE=$(git tag --list 'v[0-9]*' --sort=-v:refname | head -1)
[ -n "$BASE" ] || { echo "check-root-render: no vX.Y.Z tag to compare against" >&2; exit 2; }
if [ ${#PRESETS[@]} -eq 0 ]; then
  while IFS= read -r p; do PRESETS+=("$p"); done < <(
    # The `choices:` list directly under `preset:` — read by indentation, no YAML parser
    # needed on a machine that may lack pyyaml.
    awk '/^preset:/{p=1;next} p&&/^[^ ]/{exit} p&&/^  choices:/{c=1;next} c&&/^    - /{print $2;next} c&&!/^    - /{c=0}' copier.yml)
fi

if command -v copier >/dev/null 2>&1; then COPIER=(copier)
elif command -v uvx >/dev/null 2>&1; then COPIER=(uvx copier)
else echo "check-root-render: neither copier nor uvx on PATH" >&2; exit 2
fi

DECLARED=$(git log "$BASE..HEAD" --format='%h %(trailers:key=Root-Render,valueonly,separator=%x20)' 2>/dev/null \
  | awk '$2 == "changed" {print $1}' | head -1)
[ -n "$DECLARED" ] && echo "check-root-render: commit $DECLARED declares 'Root-Render: changed' — differences are reported, not failed"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# The answer-record lines that are allowed to differ, removed from both sides before diffing.
normalise() {
  local d="$1"
  if [ -f "$d/.copier-answers.yml" ]; then
    grep -v -E '^(_commit|_src_path|repo_path):' "$d/.copier-answers.yml" > "$d/.copier-answers.yml.n"
    mv "$d/.copier-answers.yml.n" "$d/.copier-answers.yml"
  fi
  if [ -f "$d/.forge/manifest.json" ]; then
    grep -v -E '^\s*"(version|repo_path)":' "$d/.forge/manifest.json" > "$d/.forge/manifest.json.n"
    mv "$d/.forge/manifest.json.n" "$d/.forge/manifest.json"
  fi
}

# Answer variants: the defaults, plus every value that switches a branch of the templates
# (a branch only one variant renders is a branch only that variant can prove unchanged).
VARIANTS=("" "rigor=spike" "rigor=mvp" "db=none" "heartbeat=false")

rc=0
for p in "${PRESETS[@]}"; do
for v in "${VARIANTS[@]}"; do
  extra=()
  [ -n "$v" ] && extra=(--data "$v")
  [ "$p" = pulumi-gcp-ts ] && [ "$v" = "db=none" ] && continue   # no db question there
  label="$p${v:+ ($v)}"
  old="$WORK/$p-old-${v:-default}" new="$WORK/$p-new-${v:-default}"
  # gates_ref pinned to the base's default so a later default bump is not read as a layout
  # change; everything else at its default.
  ref=$(git show "$BASE:copier.yml" | sed -n 's/^  default: \(gates-v[0-9]*\)$/\1/p' | head -1)
  if ! "${COPIER[@]}" copy --defaults --trust --quiet --vcs-ref "$BASE" --data "preset=$p" \
        --data "gates_ref=$ref" "${extra[@]}" . "$old" >/dev/null 2>"$WORK/err"; then
    echo "  SKIP  $label — not in $BASE ($(tail -1 "$WORK/err"))"; continue
  fi
  if ! "${COPIER[@]}" copy --defaults --trust --quiet --vcs-ref HEAD --data "preset=$p" \
        --data "gates_ref=$ref" "${extra[@]}" . "$new" >/dev/null 2>"$WORK/err"; then
    echo "  FAIL  $label — the working tree does not render: $(tail -3 "$WORK/err")"; rc=1; continue
  fi
  normalise "$old"; normalise "$new"
  if out=$(diff -r "$old" "$new"); then
    echo "  ok    $label — identical to $BASE"
  else
    echo "  FAIL  $label — differs from $BASE:"; printf '%s\n' "$out" | sed 's/^/        /' | head -40; rc=1
  fi
  rm -rf "$old" "$new"
done
done
if [ "$rc" -ne 0 ] && [ -n "$DECLARED" ]; then
  echo "check-root-render: the differences above are declared by $DECLARED (Root-Render: changed) — record them in docs/TEMPLATE-MIGRATIONS.md"
  exit 0
fi
exit "$rc"
