#!/usr/bin/env bash
# Every preset upgrades cleanly from the last released template to this tree (backlog B-02).
#
# For each preset (and one project in a subdirectory): generate it at the FROM tag (default:
# the newest vX.Y.Z tag that is not HEAD), commit it as a team would, then `copier update` it
# to the tree under test. What must hold:
#   - the update exits 0 and leaves no conflict: no `<<<<<<<` markers, no *.rej files;
#   - the answers file records the new version;
#   - a line the team added to its README before the update is still there (three-way merge);
#   - the updated project is byte-identical to a fresh generation of the tree under test with
#     the same answers. That is the real promise of an upgrade: nothing the template no longer
#     renders survives, and nothing it now renders is missing. The fresh generation's gates are
#     what generated-gates proves green, so an identical project carries the same verdict.
# The template has no _migrations today; a version that adds one must still end identical.
#
# Files the project owns after the first copy (copier.yml `_skip_if_exists`) are left out of
# the comparison: an update never touches them, by design.
#
# --plant makes the tree under test write its render directory into README.md (an update
# renders in a scratch directory) and
# expects the comparison to fail: the proof that it compares. (Exit 0 only if every case is
# caught.)
#
# Needs copier (or uvx) and git. Run: scripts/tests/upgrade.test.sh [--from vX.Y.Z] [--plant] [preset…]
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
if command -v copier >/dev/null 2>&1; then COPIER=(copier)
elif command -v uvx >/dev/null 2>&1; then COPIER=(uvx copier)
else echo "upgrade: needs copier or uvx"; exit 1; fi

FROM=""
PLANT=""
PRESETS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --from) FROM="$2"; shift 2 ;;
    --plant) PLANT=1; shift ;;
    *) PRESETS+=("$1"); shift ;;
  esac
done
[ ${#PRESETS[@]} -gt 0 ] || PRESETS=(spring-kotlin-react hono-react rust-axum python-django go-service pulumi-gcp-ts)

if [ -z "$FROM" ]; then
  # The last release a project could be on: the newest template tag that is not this commit.
  head_tags=$(git -C "$ROOT" tag --points-at HEAD)
  FROM=$(git -C "$ROOT" tag -l 'v[0-9]*.[0-9]*.[0-9]*' --sort=-v:refname |
         grep -vxF -f <(printf '%s\n' $head_tags "") | head -n 1)
fi
[ -n "$FROM" ] || { echo "upgrade: no released vX.Y.Z tag to upgrade from (shallow clone? fetch tags)"; exit 1; }

pass=0 fail=0 compare_fail=0
check() {  # check <name> <command…>
  local name="$1"; shift
  if "$@"; then pass=$((pass + 1)); echo "  ok    $name"; else fail=$((fail + 1)); echo "  FAIL  $name"; fi
}
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
g() { git -c user.email=t@t -c user.name=t -c commit.gpgsign=false -c tag.gpgsign=false "$@"; }

# The template source: a clone carrying every tag, with the tree under test (uncommitted edits
# included) committed on top and tagged as a version newer than any real one.
git clone -q --no-hardlinks "$ROOT" "$W/tpl" 2>/dev/null
git -C "$W/tpl" fetch -q --tags "$ROOT" 2>/dev/null
rsync -a --delete --exclude .git --exclude .venv --exclude node_modules "$ROOT/" "$W/tpl/"
if [ -n "$PLANT" ]; then
  # A template whose output depends on where it is rendered — copier renders an update in a
  # scratch directory, so this is the class of bug only an upgrade shows. The comparison
  # must see it.
  for f in "$W"/tpl/templates/*/template/*/README.md.jinja; do
    printf '\n<!-- rendered in: {{ _copier_conf.dst_path }} -->\n' >> "$f"
  done
fi
(cd "$W/tpl" && g add -A && g commit -qm "test: the tree under test" --allow-empty && g tag v99.0.0)
# Project-owned files (`_skip_if_exists`): never compared.
SKIP=()
while IFS= read -r f; do [ -n "$f" ] && SKIP+=(-x "$(basename "$f")"); done < <(
  awk '/^_skip_if_exists:/{on=1;next} on&&/^  - /{sub(/^  - /,"");print;next} on&&!/^  - /{on=0}' "$W/tpl/copier.yml")
git -C "$W/tpl" rev-parse -q --verify "refs/tags/$FROM" >/dev/null \
  || { echo "upgrade: tag $FROM not found"; exit 1; }
echo "upgrade: $FROM -> the tree under test, ${#PRESETS[@]} preset(s)"

render() {  # render <ref> <dest> <preset> <repo_path>
  local extra=()
  [ "$4" != . ] && extra=(--answers-file "$4/.copier-answers.yml")
  "${COPIER[@]}" copy --defaults --trust --quiet --vcs-ref "$1" --data "preset=$3" \
    --data "repo_path=$4" --data project_slug=svc "${extra[@]}" "$W/tpl" "$2" >"$W/err" 2>&1
}

case_() {  # case_ <preset> <repo_path>
  local preset=$1 path=$2 label="$1${2:+ at $2}" up="$W/up-$1-${2//\//_}" fresh="$W/fresh-$1-${2//\//_}"
  [ "$path" = . ] && label=$preset
  local answers="$path/.copier-answers.yml"
  git init -q --template= -b main "$up"
  if ! render "$FROM" "$up" "$preset" "$path"; then
    # A preset or a question newer than FROM: nothing to upgrade from — not a failure.
    echo "  skip  $label: $FROM cannot render it ($(tail -n 1 "$W/err"))"
    return
  fi
  (cd "$up" && g add -A && g commit -qm "chore: scaffold at $FROM")
  # A team edits what it was given: a line of its own in the README, committed before the
  # update. Copier's three-way merge must keep it without a conflict.
  local readme="$up/$path/README.md"
  printf '\nTeam note: kept across upgrades.\n' >> "$readme"
  (cd "$up" && g commit -qam "docs: a team note")
  if ! (cd "$up" && "${COPIER[@]}" update --defaults --trust --quiet --skip-answered \
          --vcs-ref v99.0.0 --answers-file "$answers" >"$W/err" 2>&1); then
    check "$label: copier update exits 0 ($(tail -n 1 "$W/err"))" false
    return
  fi
  check "$label: no conflict markers" bash -c "! grep -rIl --exclude-dir=.git '^<<<<<<< ' '$up'"
  check "$label: no .rej files" bash -c "[ -z \"\$(find '$up' -name '*.rej' -not -path '*/.git/*')\" ]"
  check "$label: answers record the new version" grep -q '^_commit: v99.0.0$' "$up/$answers"
  check "$label: the team's README edit survives" grep -qxF 'Team note: kept across upgrades.' "$readme"
  # Compared without it: the rest must be exactly what the template renders now.
  sed -i.bak '/^Team note: kept across upgrades\.$/d' "$readme" && rm -f "$readme.bak"
  sed -i.bak -e :a -e '/^\n*$/{$d;N;ba' -e '}' "$readme" && rm -f "$readme.bak"

  # The fresh render with the SAME answers (the updated project's, so a default that changed
  # between versions is compared as the project actually has it).
  git init -q --template= -b main "$fresh"
  local data=()
  while IFS= read -r line; do data+=(--data "$line"); done < <(
    sed -n 's/^\([a-z][a-z0-9_]*\): \(.*\)$/\1=\2/p' "$up/$answers" | sed "s/='\(.*\)'$/=\1/; s/=\"\(.*\)\"$/=\1/")
  local extra=()
  [ "$path" != . ] && extra=(--answers-file "$answers")
  if ! "${COPIER[@]}" copy --defaults --trust --quiet --vcs-ref v99.0.0 "${data[@]}" "${extra[@]}" \
       "$W/tpl" "$fresh" >"$W/err" 2>&1; then
    check "$label: fresh render with the same answers ($(tail -n 1 "$W/err"))" false
    return
  fi
  local d
  d=$(diff -r -q -x .git "${SKIP[@]}" "$up" "$fresh" 2>&1)
  if [ -z "$d" ]; then
    check "$label: updated project == fresh render of the tree under test" true
  else
    compare_fail=$((compare_fail + 1))
    check "$label: updated project == fresh render of the tree under test" false
    printf '%s\n' "$d" | head -n 15 | sed 's/^/          /'
    diff -r -u -x .git "${SKIP[@]}" "$up" "$fresh" 2>/dev/null | head -n 40 | sed 's/^/          /'
  fi
}

for p in "${PRESETS[@]}"; do case_ "$p" .; done
# One project in a subdirectory: its workflows live at the repository root, outside it.
case_ go-service services/orders

echo
echo "upgrade: $pass passed, $fail failed"
if [ -n "$PLANT" ]; then
  # Every case's comparison must have failed. (Other checks may fail too: the planted line can
  # also collide with the team's README edit, which is the merge doing its job.)
  cases=$(( ${#PRESETS[@]} + 1 ))
  if [ "$compare_fail" = "$cases" ]; then echo "upgrade: plant caught in all $cases case(s)"; exit 0; fi
  echo "upgrade: plant NOT caught ($compare_fail of $cases comparisons failed)"; exit 1
fi
[ "$fail" = 0 ]
