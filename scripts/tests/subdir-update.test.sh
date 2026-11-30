#!/usr/bin/env bash
# `copier update` of ONE project in a repository of several (specs/20261130-monorepo-subdir,
# AC-4.1).
#
# A throwaway clone of this repository plays the template source. Two go-service projects are
# rendered at services/a and services/b from a first local tag; then the template changes (a
# project file and the quality workflow) under a second, newer tag, and only project a is
# updated — from the repository root, with its own answers file, as /wellforge:upgrade does.
# What must hold: a's files and a's workflow carry the change, b's do not, nothing else in the
# repository moved, and a's answers file records the new tag. Plus the trap the command
# warns about: run from services/a instead, copier renders a nested services/a/services/a.
#
# Needs copier (or uvx). Run: scripts/tests/subdir-update.test.sh
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
if command -v copier >/dev/null 2>&1; then COPIER=(copier)
elif command -v uvx >/dev/null 2>&1; then COPIER=(uvx copier)
else echo "subdir-update: needs copier or uvx"; exit 1; fi

pass=0 fail=0
check() {  # check <name> <command…>
  local name="$1"; shift
  if "$@"; then pass=$((pass + 1)); echo "  ok    $name"; else fail=$((fail + 1)); echo "  FAIL  $name"; fi
}
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
g() { git -c user.email=t@t -c user.name=t -c commit.gpgsign=false -c tag.gpgsign=false "$@"; }

# The template source: this tree as it is now (uncommitted edits included), committed in a
# clone so it can carry tags of its own without touching this repository's.
git clone -q --no-hardlinks "$ROOT" "$W/tpl" 2>/dev/null
rsync -a --exclude .git --exclude .venv --exclude node_modules "$ROOT/" "$W/tpl/"
(cd "$W/tpl" && g add -A && g commit -qm "test: the tree under test" --allow-empty && g tag v90.0.0)

git init -q --template= -b main "$W/repo"
for p in a b; do
  "${COPIER[@]}" copy --defaults --trust --quiet --vcs-ref v90.0.0 --data preset=go-service \
    --data "repo_path=services/$p" --data "project_slug=svc-$p" --data db=none \
    --data gates_ref=gates-v20 --answers-file "services/$p/.copier-answers.yml" "$W/tpl" "$W/repo" \
    >/dev/null 2>&1 || { echo "subdir-update: render of $p failed"; exit 1; }
done
(cd "$W/repo" && g add -A && g commit -qm "chore: two projects")

# The template moves: a line in a project file and a line in the quality workflow.
P="$W/tpl/templates/go-service/template/{{ repo_path }}"
echo "<!-- template v90.1.0 -->" >> "$P/AGENTS.md.jinja"
QW=$(ls "$W/tpl/templates/go-service/template/"*"/workflows/"*quality*.jinja)
printf '\n# template v90.1.0\n' >> "$QW"
(cd "$W/tpl" && g commit -qam "feat: a template change" && g tag v90.1.0)

(cd "$W/repo" && "${COPIER[@]}" update --trust --defaults --skip-answered --conflict inline \
   --vcs-ref v90.1.0 --answers-file services/a/.copier-answers.yml >/dev/null 2>&1)
check "the update ran from the repository root" test $? -eq 0
changed=$(cd "$W/repo" && git status --porcelain | cut -c4- | sort)
echo "        changed: $(echo "$changed" | tr '\n' ' ')"
check "project a's file carries the change" grep -q "template v90.1.0" "$W/repo/services/a/AGENTS.md"
check "project a's workflow carries the change" grep -q "template v90.1.0" "$W/repo/.github/workflows/quality-svc-a.yml"
check "project a's answers record the new tag" grep -q "_commit: v90.1.0" "$W/repo/services/a/.copier-answers.yml"
check "project b is untouched" bash -c "! grep -q 'template v90.1.0' '$W/repo/services/b/AGENTS.md' '$W/repo/.github/workflows/quality-svc-b.yml'"
outside=$(echo "$changed" | grep -v -e '^services/a/' -e '^\.github/workflows/quality-svc-a\.yml$' -e '^\.github/workflows/heartbeat-svc-a\.yml$' | grep . || true)
check "nothing outside project a and its workflows changed${outside:+ (got: $outside)}" test -z "$outside"

# The trap: run from the project directory, copier takes it as the destination root.
(cd "$W/repo" && git checkout -q -- . && git clean -qfd)
(cd "$W/repo/services/a" && "${COPIER[@]}" update --trust --defaults --skip-answered \
   --vcs-ref v90.1.0 >/dev/null 2>&1)
check "run from services/a instead, it nests a copy (why the command runs from the root)" \
  test -d "$W/repo/services/a/services/a"

echo
echo "subdir-update: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
