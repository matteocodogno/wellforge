#!/usr/bin/env bash
# Two database projects in ONE repository, in the primary tree and in a linked worktree
# (specs/20261130-monorepo-subdir, AC-3.1–AC-3.4).
#
# Renders python-django at services/a and go-service at services/b of one repository, adds a
# linked worktree, and reads what mise derives in each of the four places (2 projects × 2
# checkouts): WF_DB_NAME, WF_DB_PORT and COMPOSE_PROJECT_NAME must be pairwise different.
# Then db:guard of one project must refuse the other's database, and a ROOT-level project
# must still resolve exactly what it always did (plain name, port 5432, no suffix).
#
# Toolchain-free: `mise env` resolves the [env] block without installing anything.
# Needs copier (or uvx) and mise. Run: scripts/tests/subdir-isolation.test.sh
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
if command -v copier >/dev/null 2>&1; then COPIER=(copier)
elif command -v uvx >/dev/null 2>&1; then COPIER=(uvx copier)
else echo "subdir-isolation: needs copier or uvx"; exit 1; fi
command -v mise >/dev/null 2>&1 || { echo "subdir-isolation: needs mise"; exit 1; }

pass=0 fail=0
check() {  # check <name> <command…>
  local name="$1"; shift
  if "$@"; then pass=$((pass + 1)); echo "  ok    $name"; else fail=$((fail + 1)); echo "  FAIL  $name"; fi
}
W=$(cd "$(mktemp -d)" && pwd -P)   # resolved: git reports resolved paths, the hash must agree
trap 'git -C "$W/repo" worktree remove --force "$W/wt" >/dev/null 2>&1; rm -rf "$W"' EXIT
g() { git -c user.email=t@t -c user.name=t -c commit.gpgsign=false "$@"; }

render() {  # render <dest> <preset> <repo_path> <slug>
  local extra=()
  [ "$3" != . ] && extra=(--answers-file "$3/.copier-answers.yml")
  "${COPIER[@]}" copy --defaults --trust --quiet --vcs-ref HEAD --data "preset=$2" \
    --data "repo_path=$3" --data "project_slug=$4" --data gates_ref=gates-v20 "${extra[@]}" \
    "$ROOT" "$1" >/dev/null 2>&1 || { echo "subdir-isolation: render of $2 at $3 failed"; exit 1; }
}
read_var() {  # read_var <dir> <VAR>
  (cd "$1" && mise env 2>/dev/null | sed -n "s/^export $2=//p" | tr -d "'")
}

git init -q --template= -b main "$W/repo"
render "$W/repo" python-django services/a alpha
render "$W/repo" go-service services/b beta
(cd "$W/repo" && g add -A && g commit -qm "chore: two projects")
g -C "$W/repo" worktree add -q "$W/wt" -b feat
for d in "$W/repo/services/a" "$W/repo/services/b" "$W/wt/services/a" "$W/wt/services/b"; do
  mise trust -q "$d/mise.toml"
done

places=("$W/repo/services/a" "$W/repo/services/b" "$W/wt/services/a" "$W/wt/services/b")
labels=("main/a" "main/b" "wt/a" "wt/b")
for v in WF_DB_NAME WF_DB_PORT COMPOSE_PROJECT_NAME; do
  vals=()
  for p in "${places[@]}"; do vals+=("$(read_var "$p" "$v")"); done
  echo "        $v: ${labels[0]}=${vals[0]} ${labels[1]}=${vals[1]} ${labels[2]}=${vals[2]} ${labels[3]}=${vals[3]}"
  empty=0; for x in "${vals[@]}"; do [ -z "$x" ] && empty=1; done
  check "$v resolves in all four places" test "$empty" = 0
  dup=$(printf '%s\n' "${vals[@]}" | sort | uniq -d | head -1)
  if [ "$v" = WF_DB_PORT ] && [ -n "$dup" ]; then
    # AC-3.1: the port is base + (hash of the path) mod 1000, and this test's paths are a
    # fresh temp dir each run, so two of the four collide about 6 runs in 1,000. That is the
    # documented collision, not a regression: prove its remedy instead. A different
    # WF_DB_BASE_PORT for one of the colliding projects must separate them.
    for i in "${!vals[@]}"; do [ "${vals[$i]}" = "$dup" ] && break; done
    # The documented way: the machine-local file, read through `mise env` like the app is.
    printf 'WF_DB_BASE_PORT=7432\n' > "${places[$i]}/.wellforge/local.env"
    vals[$i]=$(read_var "${places[$i]}" WF_DB_PORT)
    rm -f "${places[$i]}/.wellforge/local.env"
    echo "        WF_DB_PORT collided on $dup (the documented 1-in-1,000 case); ${labels[$i]} with WF_DB_BASE_PORT=7432 -> ${vals[$i]}"
    dup=$(printf '%s\n' "${vals[@]}" | sort | uniq -d | head -1)
    check "WF_DB_PORT: the collision's remedy (WF_DB_BASE_PORT) separates them (AC-3.1)" test -z "$dup"
  fi
  check "$v is pairwise different across the four (AC-3.1, AC-3.2)" test -z "$dup"
done

# The primary tree is NOT a linked worktree: its database names stay the plain slugs, as a
# root project's do (from a subdirectory, git prints --git-dir absolute and --git-common-dir
# relative — compared naively, every primary tree read as linked and got a _wt suffix).
check "primary tree, services/a: plain database name" test "$(read_var "$W/repo/services/a" WF_DB_NAME)" = alpha
check "primary tree, services/b: plain database name" test "$(read_var "$W/repo/services/b" WF_DB_NAME)" = beta
check "linked worktree: suffixed database name" bash -c "case '$(read_var "$W/wt/services/a" WF_DB_NAME)' in alpha_wt*) ;; *) exit 1;; esac"

# The machine-local overrides reach DATABASE_URL, not only wt:info (template v1.1.1: set in
# the machine-local mise config they reached wt:info and nothing else, because mise evaluates
# mise.toml's [env] first). Always exercised here, not only on a port collision.
a="$W/repo/services/a"
printf 'WF_DB_BASE_PORT=7432\nWF_DB_NAME=shared_db\n' > "$a/.wellforge/local.env"
url=$(read_var "$a" DATABASE_URL); info=$(cd "$a" && mise run -q wt:info 2>/dev/null | sed -n 's/^db port *//p')
echo "        with .wellforge/local.env: DATABASE_URL=$url, wt:info port=$info"
check "local.env: DATABASE_URL takes the overridden name" bash -c "case '$url' in */shared_db) ;; *) exit 1;; esac"
check "local.env: DATABASE_URL takes the overridden base port, as wt:info shows" \
  bash -c "p='$url'; p=\${p##*localhost:}; p=\${p%%/*}; [ \"\$p\" = '$info' ] && [ \"\$p\" -ge 7432 ] && [ \"\$p\" -lt 8432 ]"
check "local.env is gitignored" bash -c "cd '$a' && git check-ignore -q .wellforge/local.env"
rm -f "$a/.wellforge/local.env"

# AC-3.4: one project's guard refuses the other's database, accepts its own.
own=$(read_var "$W/repo/services/a" WF_DB_NAME)
other=$(read_var "$W/repo/services/b" WF_DB_NAME)
guard() { (cd "$W/repo/services/a" && eval "$(mise env -s bash 2>/dev/null)" && DATABASE_URL="postgres://u:p@localhost:1/$1" sh .wellforge/db-guard.sh >/dev/null 2>&1); }
check "db:guard of a accepts its own database ($own)" guard "$own"
check "db:guard of a refuses b's database ($other)" bash -c "! (cd '$W/repo/services/a' && eval \"\$(mise env -s bash 2>/dev/null)\" && DATABASE_URL='postgres://u:p@localhost:1/$other' sh .wellforge/db-guard.sh >/dev/null 2>&1)"

# AC-3.3: a root-level project resolves exactly what it always did.
git init -q --template= -b main "$W/rootproj"
render "$W/rootproj" go-service . my-service
(cd "$W/rootproj" && g add -A && g commit -qm "chore: root project")
mise trust -q "$W/rootproj/mise.toml"
check "root-level: plain database name" test "$(read_var "$W/rootproj" WF_DB_NAME)" = my_service
check "root-level: port 5432" test "$(read_var "$W/rootproj" WF_DB_PORT)" = 5432
check "root-level: compose project is the slug" test "$(read_var "$W/rootproj" COMPOSE_PROJECT_NAME)" = my-service

echo
echo "subdir-isolation: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
