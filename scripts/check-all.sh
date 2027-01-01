#!/usr/bin/env bash
# Every self-test this repository has, in one command, with one exit code.
#
# WHY THIS EXISTS
# `plugin-v2.49.0` and `cli-v1.5.0` were tagged while post-spec-guard.test.sh had a failure
# and the CLI matrix had six. Nobody weakened a gate; the gates simply were not all run,
# because running them meant remembering nine commands in four directories and each release
# path had its own idea of which ones mattered. A rule that depends on remembering is not
# enforced — which is the thesis this repo applies to the projects it generates, and had not
# applied to itself.
#
# So: one list, one entry point, and the release paths take it as a precondition
# (scripts/release-cli.sh, commands/release.md, docs/VERSIONING.md), plus a pre-push hook
# for tags and a CI release-guard job. Add a new suite HERE and every one of those picks it
# up; that is the whole point of the file.
#
#   scripts/check-all.sh                 # everything that runs without a toolchain
#   scripts/check-all.sh --preset hono-react
#                                        # ...plus that preset's OWN gates on a fresh scaffold
#   scripts/check-all.sh --preset go-service --repo-path services/api
#                                        # ...the same, with the project in a SUBDIRECTORY of
#                                        # the repository (one of several, copier's repo_path)
#   scripts/check-all.sh --quick         # skip the slow scaffold/gate work
#   scripts/check-all.sh --with-evals    # ...plus the prompt evals (paid; records LAST-RUN)
#   scripts/check-all.sh --eval-case 'done-*' --eval-runs 1
#                                        # only the eval cases for what changed (implies
#                                        # --with-evals; a targeted run is never recorded)
#
# Exit 0 only when every check passed. Nothing here is advisory.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# >>> git-env-scrub (issue #11; scripts/tests/git-hook-isolation.test.py checks it)
# In a LINKED WORKTREE git runs hooks (and so this script, from pre-push) with an absolute GIT_DIR (and possibly GIT_INDEX_FILE,
# GIT_WORK_TREE, GIT_CONFIG_PARAMETERS...) exported. Everything below inherits it, and the
# self-tests build scratch repositories with git init/config/commit: with GIT_DIR set, those
# land in THIS repository's config, index and branch. Drop every repo-local variable git
# knows about (plus a fixed list, in case this git cannot answer) and let discovery work from
# the top of the work tree, which is how a normal clone already runs.
_wf_git_local=$(git rev-parse --local-env-vars 2>/dev/null) || _wf_git_local=""
# shellcheck disable=SC2086  # word splitting is the point: one name per word
unset $_wf_git_local GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY \
  GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_CONFIG GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT \
  GIT_PREFIX GIT_IMPLICIT_WORK_TREE GIT_GRAFT_FILE GIT_NO_REPLACE_OBJECTS \
  GIT_REPLACE_REF_BASE GIT_SHALLOW_FILE GIT_NAMESPACE GIT_QUARANTINE_PATH
unset _wf_git_local
cd "$ROOT" || exit 1
# <<< git-env-scrub

PRESET=""
REPO_PATH="."
QUICK=0; WITH_EVALS=0
EVAL_CASE=""; EVAL_RUNS=""
while [ $# -gt 0 ]; do
  case "$1" in
    --preset) PRESET="${2:-}"; shift 2 ;;
    --preset=*) PRESET="${1#*=}"; shift ;;
    --repo-path) REPO_PATH="${2:-}"; shift 2 ;;
    --repo-path=*) REPO_PATH="${1#*=}"; shift ;;
    --quick) QUICK=1; shift ;;
    # OFF by default and that is the point: each case is N full agent runs against the API.
    # The default sweep must stay free, or people stop running it.
    --with-evals) WITH_EVALS=1; shift ;;
    # Targeted runs: the full suite is the wrong tool for "I changed done.md". Either flag
    # implies --with-evals.
    --eval-case) EVAL_CASE="${2:-}"; WITH_EVALS=1; shift 2 ;;
    --eval-case=*) EVAL_CASE="${1#*=}"; WITH_EVALS=1; shift ;;
    --eval-runs) EVAL_RUNS="${2:-}"; WITH_EVALS=1; shift 2 ;;
    --eval-runs=*) EVAL_RUNS="${1#*=}"; WITH_EVALS=1; shift ;;
    -h|--help)
      sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 2 ;;
  esac
done

# ── reporting ───────────────────────────────────────────────────────────────────────
# Names and outcomes are collected as we go and printed as one table at the end, so a long
# run is readable afterwards rather than only while it scrolls.
NAMES=(); OUTCOMES=(); DETAILS=()
FAILED=0; SKIPPED=0
LOGDIR="$(mktemp -d)"
trap 'rm -rf "$LOGDIR"' EXIT

BOLD=""; RED=""; GRN=""; YLW=""; DIM=""; RST=""
if [ -t 1 ]; then
  BOLD=$'\033[1m'; RED=$'\033[31m'; GRN=$'\033[32m'; YLW=$'\033[33m'; DIM=$'\033[2m'; RST=$'\033[0m'
fi

record() { NAMES+=("$1"); OUTCOMES+=("$2"); DETAILS+=("${3:-}"); }

# run <name> <command…>
run() {
  local name="$1"; shift
  local slug log
  slug=$(printf '%s' "$name" | tr -c 'A-Za-z0-9._-' '_')
  log="$LOGDIR/$slug.log"
  printf '  %s… ' "$name"
  if "$@" > "$log" 2>&1; then
    printf '%sok%s\n' "$GRN" "$RST"
    record "$name" ok ""
  else
    local rc=$?
    printf '%sFAILED%s (rc=%s)\n' "$RED" "$RST" "$rc"
    # The last few lines are what a reader needs; the full log is printed at the end for
    # failures only, so a green run stays short.
    record "$name" failed "$log"
    FAILED=$((FAILED + 1))
  fi
}

skip() { printf '  %s… %sskipped%s (%s)\n' "$1" "$YLW" "$RST" "$2"; record "$1" skipped "$2"; SKIPPED=$((SKIPPED + 1)); }

have() { command -v "$1" >/dev/null 2>&1; }

# pyyaml is needed by most Python checks. uv is the documented fallback, as in the hooks.
pyrun() {
  if python3 -c "import yaml" >/dev/null 2>&1; then python3 "$@"
  elif have uv; then uv run --quiet --with pyyaml python "$@"
  else return 127
  fi
}

printf '\n%sWellForge self-test%s  %s(%s)%s\n\n' "$BOLD" "$RST" "$DIM" "$ROOT" "$RST"

# ── 1. drift guards ─────────────────────────────────────────────────────────────────
printf '%sguards%s\n' "$BOLD" "$RST"
if python3 -c "import yaml" >/dev/null 2>&1 || have uv; then
  run "check-routing.py" pyrun wellforge-plugin/scripts/check-routing.py --tool claude
  run "check-docs.py"    pyrun wellforge-plugin/scripts/check-docs.py
  run "check-workflow-calls.py" pyrun scripts/check-workflow-calls.py
  run "check-budget.py"  pyrun wellforge-plugin/scripts/check-budget.py
else
  skip "guards (4)" "no python3+pyyaml and no uv"
fi

# ── 2. hook matrices ────────────────────────────────────────────────────────────────
printf '\n%shooks%s\n' "$BOLD" "$RST"
shopt -s nullglob
hook_tests=(wellforge-plugin/hooks/scripts/tests/*.test.sh)
if [ ${#hook_tests[@]} -eq 0 ]; then
  skip "hook matrices" "none found — did the layout move?"
  FAILED=$((FAILED + 1))   # an empty test list is a failure, not a pass
else
  for t in "${hook_tests[@]}"; do
    # post-spec-guard drives the done gate, which reads frontmatter with pyyaml: without it
    # (and without uv) the hook is advisory by design, so its matrix cannot pass — that is a
    # missing prerequisite, reported as a skip like every other suite, not a red hook.
    if [ "$(basename "$t")" = post-spec-guard.test.sh ] \
       && ! python3 -c "import yaml" >/dev/null 2>&1 && ! have uv; then
      skip "$(basename "$t")" "no python3+pyyaml and no uv"
      continue
    fi
    run "$(basename "$t")" bash "$t"
  done
  # The degraded-mode suites (WF-002) are picked up by the glob above; naming them here makes a
  # deleted or renamed one a failure instead of a quietly smaller sweep (override-copies proves the
  # six inline copies of the project-declared-override check agree). All honour --quick:
  # they are fast (no toolchain, no network), so --quick runs them too.
  for req in guard-lib guard-degraded override-copies; do
    [ -f "wellforge-plugin/hooks/scripts/tests/$req.test.sh" ] \
      || { skip "$req.test.sh" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
  done
fi
# The launch preflight lives under scripts/tests/ (no glob above reaches a .sh there). It builds
# its own PATHs and needs neither pyyaml nor a toolchain.
if [ -f wellforge-plugin/scripts/tests/guard-preflight.test.sh ]; then
  run "guard-preflight.test.sh" bash wellforge-plugin/scripts/tests/guard-preflight.test.sh
else
  skip "guard-preflight.test.sh" "missing — did the layout move?"
  FAILED=$((FAILED + 1))
fi

# ── 3. python suites (plugin + gates) ───────────────────────────────────────────────
printf '\n%spython suites%s\n' "$BOLD" "$RST"
# scripts/tests/ is in the list because release-guard.test.py lives there: the CI job that
# only fires on a tag, and therefore the one job no ordinary run ever exercises. Leaving it
# out of the glob would have been the same gap as the adapter smoke tests below.
py_tests=(wellforge-plugin/scripts/tests/*.test.py gates/scripts/tests/*.test.py
          scripts/tests/*.test.py)
# The glob above picks every suite up; naming the WF-003 evidence collector's suite here makes a
# deleted or renamed one a failure instead of a quietly smaller sweep (its docs/pilot record
# is only as good as the script that collected it).
[ -f scripts/tests/pilot-evidence.test.py ] \
  || { skip "pilot-evidence.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
# Same for the release-checklist pin (docs/RELEASING.md against the repo, AC-5.4).
[ -f scripts/tests/releasing-doc.test.py ] \
  || { skip "releasing-doc.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
# Same for the WF-007 ADR pins (the four run-state ADRs against their required topics and
# errors.py); stdlib only, so the generic runner below picks it up on any Python.
[ -f scripts/tests/forgerun-adr.test.py ] \
  || { skip "forgerun-adr.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
# Same for the WF-008 ADR pins (the fifteen worker-isolation ADRs and the documents' limitation statements);
# stdlib only and no SQLite, so the generic runner keeps it (the exemption below).
[ -f scripts/tests/forgeworker-adr.test.py ] \
  || { skip "forgeworker-adr.test.py" "missing - did the layout move?"; FAILED=$((FAILED + 1)); }
# Same for the harness capability contract (WF-005): its suite is what makes the declarations in
# adapters/contract/ mean something, so a deleted or renamed one must not shrink the sweep quietly.
[ -f scripts/tests/harness-contract.test.py ] \
  || { skip "harness-contract.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f scripts/tests/trust-contract.test.py ] || { skip "trust-contract.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f scripts/harness-contract.py ] \
  || { skip "harness-contract.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f scripts/tests/harness-runtime.test.py ] \
  || { skip "harness-runtime.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f scripts/tests/harness-conformance.test.py ] \
  || { skip "harness-conformance.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f scripts/tests/harness-execution.test.py ] \
  || { skip "harness-execution.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
# The Claude Code execution adapter (WF-009 T9): argv, readiness, stream-json decode on its fixtures.
[ -f scripts/tests/claude-code-adapter.test.py ] \
  || { skip "claude-code-adapter.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f adapters/runtime/wellforge_harness/conformance/prompt_suite.py ] \
  || { skip "prompt_suite.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f scripts/tests/adapter-agents.test.py ] \
  || { skip "adapter-agents.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f scripts/tests/harness-matrix.test.py ] \
  || { skip "harness-matrix.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f docs/HARNESS-CAPABILITIES.md ] \
  || { skip "HARNESS-CAPABILITIES.md" "missing — run scripts/harness-contract.py sync"; FAILED=$((FAILED + 1)); }
# Same for the workflow-as-code suite (WF-006): its fixture set must equal `workflow.py rules`, so a
# deleted suite or script must not shrink the sweep quietly.
[ -f wellforge-plugin/scripts/tests/workflow.test.py ] \
  || { skip "workflow.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f wellforge-plugin/scripts/workflow.py ] \
  || { skip "workflow.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f scripts/tests/workflow-compat.test.py ] \
  || { skip "workflow-compat.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f scripts/tests/workflow-prose.test.py ] \
  || { skip "workflow-prose.test.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f scripts/tests/fixtures/workflows/mode-evidence.json ] \
  || { skip "mode-evidence.json" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f scripts/workflow-sync.py ] \
  || { skip "workflow-sync.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
[ -f adapters/canonical.py ] \
  || { skip "adapters/canonical.py" "missing — did the layout move?"; FAILED=$((FAILED + 1)); }
if [ ${#py_tests[@]} -eq 0 ]; then
  skip "python suites" "none found — did the layout move?"
  FAILED=$((FAILED + 1))
elif python3 -c "import yaml" >/dev/null 2>&1 || have uv; then
  for t in "${py_tests[@]}"; do
    # subdir-changes renders the template, so it needs copier; without it that is a missing
    # prerequisite, reported as a skip like every other one.
    if [ "$(basename "$t")" = subdir-changes.test.py ] && ! have copier && ! have uvx; then
      skip "$(basename "$t")" "needs copier (or uvx)"; continue
    fi
    # The run-state suites (WF-007) refuse a Python whose linked SQLite is older than 3.51.3
    # (a system Python often is), so they get their own runner just below.
    # (forgerun-adr and forgeworker-adr are document-only and need no SQLite, so the generic runner keeps them.)
    case "$(basename "$t")" in forgerun-adr.test.py|forgeworker-adr.test.py) ;; forgerun-*.test.py|forgeworker-*.test.py|forgesched-*.test.py|forgenode-*.test.py) continue ;; esac
    run "$(basename "$t")" pyrun "$t"
  done
else
  skip "python suites (${#py_tests[@]})" "no python3+pyyaml and no uv"
fi

# ── 3a. the run-state suites (WF-007) ───────────────────────────────────────────────
# The package is standard library only (forgerun-export alone needs pyyaml, for forge-state.py's
# frontmatter), but the SQLite linked into the Python must be >= 3.51.3 (WAL-reset
# fix), which the runner's system Python often is not: use python3 when it qualifies, else a
# uv-managed 3.13 - the same thing CI does. A suite must be named here as well as globbed, so a
# deleted or renamed one is a failure rather than a quietly smaller sweep.
forgerun_py() {
  if python3 -c 'import sqlite3,yaml,sys; sys.exit(0 if sqlite3.sqlite_version_info >= (3, 51, 3) else 1)' >/dev/null 2>&1; then
    python3 "$@"
  elif have uv; then
    uv run --quiet --managed-python --python 3.13 --with pyyaml python "$@"
  else
    return 127
  fi
}
for req in forgerun-db forgerun-location forgerun-migrations forgerun-lifecycle forgerun-store forgerun-leases forgerun-idempotency forgerun-recovery forgerun-effects forgerun-replay forgerun-export forgerun-import forgerun-cli forgerun-crash forgerun-concurrency forgerun-obligations forgerun-obligations-api forgerun-v1client forgerun-v2client forgerun-v3; do
  [ -f "wellforge-plugin/scripts/tests/$req.test.py" ] \
    || { skip "$req.test.py" "missing - did the layout move?"; FAILED=$((FAILED + 1)); }
done
if python3 -c 'import sqlite3,sys; sys.exit(0 if sqlite3.sqlite_version_info >= (3, 51, 3) else 1)' >/dev/null 2>&1 || have uv; then
  for t in wellforge-plugin/scripts/tests/forgerun-*.test.py; do
    run "$(basename "$t")" forgerun_py "$t"
  done
else
  skip "run-state suites (forgerun-*)" "python3 links SQLite < 3.51.3 and there is no uv for a managed Python"
fi

# ── 3a'. the worker-isolation suites (WF-008) ───────────────────────────────────────
# forgeworker is standard library only and needs no SQLite, so any python3 >= 3.9 runs the
# suites (else a uv-managed 3.13, as CI does). Bytecode writing stays at its default: the suites
# must pass with PYTHONDONTWRITEBYTECODE unset (CI parity, the WF-007 lesson), so it is cleared
# here. A suite is named as well as globbed so a deleted or renamed one fails instead of
# quietly shrinking the sweep.
forgeworker_py() {
  if python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
    env -u PYTHONDONTWRITEBYTECODE python3 "$@"
  elif have uv; then
    env -u PYTHONDONTWRITEBYTECODE uv run --quiet --managed-python --python 3.13 python "$@"
  else
    return 127
  fi
}
# (each WF-008 task appends its suite here). The real-daemon smoke of forgeworker-dockerapi is opt-in:
# it runs only with WF_DOCKER_SMOKE_SOCKET set (CI sets it) and otherwise prints "SKIPPED: not a
# verification" - the fake-server tests of that suite always run.
for t in forgeworker-base forgeworker-dockerapi forgeworker-fence forgeworker-runtime forgeworker-quiesce forgeworker-reconcile forgeworker-node forgeworker-closure forgeworker-policy forgeworker-credentials forgeworker-images forgeworker-tarpolicy forgeworker-workspace forgeworker-handoff forgeworker-backends forgeworker-run forgeworker-cli forgeworker-qe-invocation forgeworker-preflight forgeworker-runner-session forgeworker-docker forgeworker-egress; do
  [ -f "wellforge-plugin/scripts/tests/$t.test.py" ] \
    || { skip "$t.test.py" "missing - did the layout move?"; FAILED=$((FAILED + 1)); }
done
if python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1 || have uv; then
  for t in wellforge-plugin/scripts/tests/forgeworker-*.test.py; do
    # The real-Docker suite (WF-008 T14) needs an endpoint this script cannot invent: it is run below, or reported as skipped. It is NEVER
    # recorded as a pass without a daemon (the suite itself prints "not a verification" and exits 0 when WF_DOCKER_SOCKET is unset, which
    # `run` would count as ok): CI runs it in two mandatory jobs (Linux rootful and rootless) with WF_REQUIRE_DOCKER=1.
    [ "$(basename "$t")" = forgeworker-docker.test.py ] && continue
    run "$(basename "$t")" forgeworker_py "$t"
  done
  if [ -n "${WF_DOCKER_SOCKET:-}" ]; then
    run "forgeworker-docker.test.py (real daemon: ${WF_DOCKER_PROFILE:-undeclared profile})" forgeworker_py wellforge-plugin/scripts/tests/forgeworker-docker.test.py
  else
    skip "forgeworker-docker.test.py (real Docker)" "WF_DOCKER_SOCKET is not set: NOT a verification of real-runtime isolation; CI runs it on Linux rootful and rootless, locally see docs/WORKER-ISOLATION-MACOS-CHECKLIST.md"
  fi
else
  skip "worker-isolation suites (forgeworker-*)" "no python3 >= 3.9 and no uv for a managed Python"
fi

# ── 3a''. the headless-runner suites (WF-009) ───────────────────────────────────────
# forgesched writes the WF-007 store (SQLite >= 3.51.3) and reads spec frontmatter through
# forge-state.py (pyyaml), so it runs on forgerun's runner. Named as well as globbed, like the
# suites above, so a deleted or renamed one fails instead of quietly shrinking the sweep.
FORGESCHED_SUITES="forgesched-request forgesched-gateway forgesched-scheduler forgesched-ownership forgesched-delivery forgesched-policy forgesched-supervisor forgesched-accounting forgesched-privstate forgesched-history forgesched-scenarios forgesched-autonomous"
# The suites that drive the execution adapters live in scripts/tests (never shipped: the plugin must not
# reference adapters/runtime); the others in wellforge-plugin/scripts/tests.
for t in $FORGESCHED_SUITES; do
  [ -f "wellforge-plugin/scripts/tests/$t.test.py" ] || [ -f "scripts/tests/$t.test.py" ] \
    || { skip "$t.test.py" "missing - did the layout move?"; FAILED=$((FAILED + 1)); }
done
if python3 -c 'import sqlite3,sys; sys.exit(0 if sqlite3.sqlite_version_info >= (3, 51, 3) else 1)' >/dev/null 2>&1 || have uv; then
  for t in wellforge-plugin/scripts/tests/forgesched-*.test.py scripts/tests/forgesched-*.test.py; do
    # The end-to-end scenarios (T11) run the host backend here; the container backend needs an endpoint this script cannot
    # invent, so without WF_DOCKER_SOCKET the label says so (the suite prints "not a verification" for it). CI runs both
    # backends in the mandatory `forgesched scenarios (Linux)` job with WF_REQUIRE_DOCKER=1.
    if [ "$(basename "$t")" = forgesched-scenarios.test.py ]; then
      if [ -n "${WF_DOCKER_SOCKET:-}" ]; then
        run "forgesched-scenarios.test.py (host + container: ${WF_DOCKER_PROFILE:-undeclared profile})" forgerun_py "$t"
      else
        run "forgesched-scenarios.test.py (host backend only; container NOT verified: WF_DOCKER_SOCKET is not set)" forgerun_py "$t"
      fi
      continue
    fi
    # The live smoke is opt-in and paid: it runs only below, never in this sweep (it would exit 0 as a skip and read as a pass).
    [ "$(basename "$t")" = forgesched-live.test.py ] && continue
    run "$(basename "$t")" forgerun_py "$t"
  done
else
  skip "headless-runner suites (forgesched-*)" "python3 links SQLite < 3.51.3 and there is no uv for a managed Python"
fi
# The WF-009 live smoke (AC-12.1): ONE real Claude Code attempt through WF-008A run_attempt, with a budget of USD 1. Opt-in, like the
# paid prompt evals: it runs only with WF009_LIVE=1 and WF009_CLAUDE_CONFIG_DIR set, and is otherwise reported as skipped, never as a
# pass. It is NEVER in CI (no model, credential or spend there); check-docs.py exempts it from the every-suite-in-ci.yml rule by name.
[ -f scripts/tests/forgesched-live.test.py ] \
  || { skip "forgesched-live.test.py" "missing - did the layout move?"; FAILED=$((FAILED + 1)); }
if [ "${WF009_LIVE:-}" = 1 ] && [ -n "${WF009_CLAUDE_CONFIG_DIR:-}" ]; then
  run "forgesched-live.test.py (LIVE: one paid Claude Code attempt)" forgerun_py scripts/tests/forgesched-live.test.py
else
  skip "forgesched-live.test.py (live Claude Code)" "WF009_LIVE=1 and WF009_CLAUDE_CONFIG_DIR are not both set: NOT a verification of the Claude Code adapter; opt-in and paid, never in CI"
fi

# ── 3a'''. the node-deployment suites (WF-008B) ──────────────────────────────────────
# forgenode is standard library only, like forgeworker, so it shares that runner. Everything here
# runs against a staging root and fake system seams: none of it installs, provisions or reads a
# credential on this host, and none of it is real-host evidence (that is the provisioning window,
# docs/NODE-PROVISIONING.md). forgenode-install's store section needs SQLite >= 3.51.3 and says
# "SKIPPED: not a verification" without it. Named as well as globbed, as above.
for t in forgenode-layout forgenode-bundle forgenode-identity forgenode-install forgenode-services forgenode-secrets forgenode-bootstrap forgenode-limalaunch forgenode-runtimeid forgenode-doctor forgenode-policy forgenode-cli forgenode-service forgenode-images forgenode-docs forgenode-proof forgenode-installed-acceptance; do
  [ -f "wellforge-plugin/scripts/tests/$t.test.py" ] \
    || { skip "$t.test.py" "missing - did the layout move?"; FAILED=$((FAILED + 1)); }
done
if python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1 || have uv; then
  for t in wellforge-plugin/scripts/tests/forgenode-*.test.py; do
    run "$(basename "$t")" forgeworker_py "$t"
  done
else
  skip "node-deployment suites (forgenode-*)" "no python3 >= 3.9 and no uv for a managed Python"
fi

# The shipped layout (WF-007 T10): generates the Codex layout and runs forge-run.py from it. The
# generator needs pyyaml, so this has its own runner; the test refuses an old SQLite itself.
forgerun_install_py() {
  if python3 -c 'import sqlite3,sys; sys.exit(0 if sqlite3.sqlite_version_info >= (3, 51, 3) else 1)' >/dev/null 2>&1 \
     && python3 -c 'import yaml' >/dev/null 2>&1; then
    python3 "$@"
  elif have uv; then
    uv run --quiet --managed-python --python 3.13 --with pyyaml python "$@"
  else
    return 127
  fi
}
[ -f scripts/tests/forgerun-install.test.py ] \
  || { skip "forgerun-install.test.py" "missing - did the layout move?"; FAILED=$((FAILED + 1)); }
if python3 -c 'import sqlite3,yaml,sys; sys.exit(0 if sqlite3.sqlite_version_info >= (3, 51, 3) else 1)' >/dev/null 2>&1 || have uv; then
  run "forgerun-install.test.py" forgerun_install_py scripts/tests/forgerun-install.test.py
else
  skip "forgerun-install.test.py" "no SQLite >= 3.51.3 Python with pyyaml and no uv for a managed Python"
fi

# The shipped worker-isolation layer (WF-008 T16): renders forgeworker + forge-worker.py through the Codex
# generator and the other adapters' ship(), imports the library and runs the CLI from the copy. The Codex
# generator needs pyyaml; nothing here needs SQLite, so any python3 + pyyaml, or uv, will do.
forgeworker_install_py() {
  if python3 -c 'import yaml' >/dev/null 2>&1; then
    python3 "$@"
  elif have uv; then
    uv run --quiet --with pyyaml python "$@"
  else
    return 127
  fi
}
[ -f scripts/tests/forgeworker-install.test.py ] \
  || { skip "forgeworker-install.test.py" "missing - did the layout move?"; FAILED=$((FAILED + 1)); }
if python3 -c 'import yaml' >/dev/null 2>&1 || have uv; then
  run "forgeworker-install.test.py" forgeworker_install_py scripts/tests/forgeworker-install.test.py
else
  skip "forgeworker-install.test.py" "no python3 with pyyaml and no uv"
fi

# ── 3b. the adapter smoke tests ─────────────────────────────────────────────────────
# Not under any tests/ directory, so no glob above reaches them — and that is precisely why
# they were missing from the first version of this file. CI runs them (the `adapter-smoke`
# job) and `release-guard` requires that job, so leaving them out here recreated the exact
# gap this script exists to close: green locally, red on the tag.
printf '\n%sadapters%s\n' "$BOLD" "$RST"
if [ -f adapters/smoke-test.py ]; then
  if python3 -c "import yaml" >/dev/null 2>&1 || have uv; then
    for a in copilot opencode codex; do
      run "adapter smoke ($a)" pyrun adapters/smoke-test.py --adapter "$a"
    done
  else
    skip "adapter smoke (3)" "no python3+pyyaml and no uv"
  fi
else
  skip "adapter smoke" "adapters/smoke-test.py not found — did the layout move?"
  FAILED=$((FAILED + 1))
fi

# The capability declarations (WF-005): schema, file name, and every reference resolving to a quote.
if [ -f scripts/harness-contract.py ]; then
  run "harness declarations" python3 scripts/harness-contract.py validate
  # The matrix and the README capability blocks are rendered from them; drift fails here, as in CI.
  run "harness capability matrix" python3 scripts/harness-contract.py matrix --check
fi

# The tier pipelines as data (WF-006): the definitions pass every plan rule, and every derived
# artifact (validator copy, compiled plans, goldens, prose blocks) equals its regeneration. CI runs
# both in the hook-fixtures job. Repair a drift with `python3 scripts/workflow-sync.py sync`.
if [ -f wellforge-plugin/scripts/workflow.py ] && [ -f scripts/workflow-sync.py ]; then
  if python3 -c "import yaml" >/dev/null 2>&1 || have uv; then
    run "workflow definitions" pyrun wellforge-plugin/scripts/workflow.py validate
    run "workflow derived artifacts" pyrun scripts/workflow-sync.py check
  else
    skip "workflow validate + sync check (2)" "no python3+pyyaml and no uv"
  fi
fi

# ── 3c. the eval-rubric mirror ──────────────────────────────────────────────────────
# Two byte-identical copies by design (a scaffold has no gates/ on disk, so the plugin
# ships a mirror). CI has a job for it; it costs one `cmp` here, and drift means two
# projects scored against different standards.
printf '\n%smirrors%s\n' "$BOLD" "$RST"
run "eval-rubric mirror" cmp -s gates/configs/eval-rubric.yml wellforge-plugin/config/eval-rubric.yml

# ── 3d. spec fixtures that CI runs ──────────────────────────────────────────────────
if [ -x specs/20260716-terse-mode/fixtures/run-all.sh ]; then
  run "terse-mode fixtures" specs/20260716-terse-mode/fixtures/run-all.sh
fi

# ── 4. the CLI matrix ───────────────────────────────────────────────────────────────
printf '\n%sCLI%s\n' "$BOLD" "$RST"
if [ -x scripts/tests/wellforge.test.sh ]; then
  run "wellforge.test.sh" bash scripts/tests/wellforge.test.sh
else
  skip "wellforge.test.sh" "not executable"
  FAILED=$((FAILED + 1))
fi
# The plugin/template release script, in a throwaway clone with a local bare origin.
# Per-project releases in a monorepo: renders the template and runs release-it through mise.
if have mise && { have copier || have uvx; }; then
  run "subdir-release.test.sh" bash scripts/tests/subdir-release.test.sh
  run "subdir-isolation.test.sh" bash scripts/tests/subdir-isolation.test.sh
else
  skip "subdir-release.test.sh" "needs mise and copier (or uvx)"
  skip "subdir-isolation.test.sh" "needs mise and copier (or uvx)"
fi
# Both layouts, rendered (specs/20261130-monorepo-subdir): a root render unchanged since the
# last template tag, several projects in one repository, one real update of one of them.
if [ "$QUICK" = "1" ]; then
  skip "root-render / subdir-render / subdir-update / upgrade" "--quick"
elif have copier || have uvx; then
  run "check-root-render.sh" bash scripts/check-root-render.sh
  run "check-subdir-render.py" pyrun scripts/check-subdir-render.py
  if have mise; then run "check-skill-examples.py" python3 scripts/check-skill-examples.py
  else skip "check-skill-examples.py" "needs mise (node + pnpm)"; fi
  run "subdir-update.test.sh" bash scripts/tests/subdir-update.test.sh
  run "upgrade.test.sh"       bash scripts/tests/upgrade.test.sh
else
  skip "root-render / subdir-render / subdir-update / upgrade" "needs copier (or uvx)"
fi
# A plugin release regenerates the Codex package, which needs pyyaml (python3 or uv).
if python3 -c "import yaml" >/dev/null 2>&1 || have uv; then
  run "release.test.sh" bash scripts/tests/release.test.sh
else
  skip "release.test.sh" "no python3+pyyaml and no uv"
fi

# ── 4b. prompt-layer evals (opt-in: they cost tokens) ───────────────────────────────
# Every script and hook in this repo has a matrix; commands/ and agents/ — most of what the
# plugin actually IS — had none, because a prompt cannot be asserted with grep. These are
# behavioural: a real Claude runs the command against a frozen fixture project and graders
# score what it did.
printf '\n%sprompt evals%s\n' "$BOLD" "$RST"
if [ "$WITH_EVALS" -eq 0 ]; then
  skip "prompt evals" "off by default (they call the API and cost money) — pass --with-evals"
elif ! have claude; then
  skip "prompt evals" "the claude CLI is not on PATH"
elif ! python3 -s -c "import yaml" >/dev/null 2>&1; then
  # A FAILURE, not a skip, and before a cent is spent. Eval sessions run their shell in a
  # sandbox with no network AND a throwaway $HOME, so neither the commands' usual `uv run
  # --with pyyaml` fallback nor a `pip install --user` copy is visible there, and
  # forge-state.py reads every frontmatter field as unknown. The cases that depend on it
  # (done, status) then fail for a reason that has nothing to do with the prompts — which is
  # what a full, paid run measured on 2026-10-05.
  #
  # `-s` is the point of this check: it ignores the per-user site-packages, which is exactly
  # what a different $HOME does. Measured with a probe case: same interpreter, same PATH,
  # HOME=/private/tmp/e-…/home, PYTHONPATH not inherited.
  printf '  prompt evals… %sFAILED%s (python3 -s cannot import yaml)\n' "$RED" "$RST"
  printf '    Eval sessions run with no network and a throwaway HOME. pyyaml must be importable\n'
  printf '    by `python3 -s` — the interpreter'"'"'s own site-packages, not a --user install.\n'
  printf '    Fix: mise trust && mise install && mise run setup, then run this via\n'
  printf '    `mise run check -- --with-evals` (mise puts the repo .venv first on PATH).\n'
  printf '    See wellforge-plugin/evals/README.md.\n'
  record "prompt evals" failed ""
  FAILED=$((FAILED + 1))
else
  # --scaffold: each case copies the fixture project into its run dir, which is the only way
  #   a case gets a project to act on (runs start in an empty directory).
  # --trust-plugin: answers the first-run trust prompt, which has no answer in CI.
  # --threshold 0.8: an LLM judge is not a unit test. Demanding 1.0 from three judge votes
  #   per grader buys a flaky suite that people learn to ignore, which is worse than no suite.
  # --allow-tools Bash Write Edit: the runner GATES those three behind an operator grant; a
  #   case's own `allowed_tools` only narrows what the operator already allowed. Without the
  #   grant every session ran with no shell and no way to write a file, so nothing that calls
  #   forge-state.py or writes tasks.md could pass — the first full run (2026-10-05) scored
  #   done-mvp-passes 0.00 for exactly that, with the agent correctly declining to guess.
  # --ablation none: the default also runs every case WITHOUT the plugin to report a delta.
  #   That measures the plugin's value, not whether a release regressed — and it doubled the
  #   suite: 66 sequential sessions, 56 min and ~$17 on 2026-11-10. A release gate needs the
  #   with-plugin arm only. Run the ablation by hand when the delta is the question.
  # -j 4: runs are independent sessions in their own scaffold dirs; four at once share one
  #   rate limit and keep case order in the report. Together: ~7 min instead of ~56.
  # --max-cost-usd 25: a hard ceiling, so a looping case cannot turn a gate into a bill. It was
  #   12 until 2026-12-01, when the suite had grown to 16 cases: a full pass at --runs 3 costs
  #   about $16-18 (13 cases cost $13.62), so 12 cut every full pass short and LAST-RUN could
  #   never be recorded.
  EVAL_ARGS=()
  [ -n "$EVAL_CASE" ] && EVAL_ARGS+=(--case "$EVAL_CASE")
  [ -n "$EVAL_RUNS" ] && EVAL_ARGS+=(--runs "$EVAL_RUNS")
  run "prompt evals" claude plugin eval ./wellforge-plugin \
    --scaffold --trust-plugin --no-publish --allow-tools Bash Write Edit --threshold 0.8 \
    --ablation none -j 4 --max-cost-usd 25 ${EVAL_ARGS[@]+"${EVAL_ARGS[@]}"}
  # Record the tree they passed against, so the release path can tell whether the prompt
  # layer has moved since. Only on a green run, and only from a clean tree: recording HEAD
  # while files are modified would claim the evals covered code that was never committed.
  if [ "${OUTCOMES[$((${#OUTCOMES[@]} - 1))]}" = "ok" ]; then
    if [ -n "$EVAL_CASE$EVAL_RUNS" ]; then
      # LAST-RUN means "the suite passed against this tree". One case, or one run per case,
      # is a useful signal and not that claim.
      printf '    %s(not recorded: a targeted run does not cover the suite)%s\n' "$DIM" "$RST"
    elif [ -n "$(git -C "$ROOT" status --porcelain --untracked-files=no)" ]; then
      printf '    %s(not recorded: the tree is dirty, so HEAD is not what was tested)%s\n' \
        "$DIM" "$RST"
    elif "$ROOT/scripts/check-evals-fresh.sh" --record \
           "$(git -C "$ROOT" rev-parse HEAD)" >/dev/null 2>&1; then
      printf '    %srecorded in wellforge-plugin/evals/LAST-RUN%s\n' "$DIM" "$RST"
    fi
  fi
fi

# ── 5. shellcheck — the SAME file set AND severity ci.yml uses ──────────────────────
# --severity=warning is a recorded decision, not a default: ci.yml carries the audit of
# every info/style note the same file set produces and why each is accepted. Keep the two
# invocations identical — that is the point of the comment there.
# Kept identical to the `cli` job's invocation on purpose: two lists that are meant to
# agree, maintained apart, is the failure this whole file exists to stop. If you change one,
# change the other, and the release-guard job compares them.
printf '\n%sshellcheck%s\n' "$BOLD" "$RST"
sc_files=(scripts/wellforge scripts/*.sh scripts/tests/*.sh gates/hooks/* wellforge-plugin/scripts/*.sh
          wellforge-plugin/hooks/scripts/*.sh wellforge-plugin/hooks/scripts/tests/*.sh
          adapters/*/hooks/*.sh adapters/*/plugin/*/scripts/*.sh)
# `command -v shellcheck` is not enough: mise installs SHIMS on PATH, and a shim for a tool
# with no version selected resolves fine and then dies with "No version is set for shim".
# Ask whether it RUNS.
if shellcheck --version >/dev/null 2>&1; then
  run "shellcheck" shellcheck -s bash --severity=warning -f gcc "${sc_files[@]}"
elif have mise; then
  run "shellcheck (via mise)" mise x shellcheck@latest -- \
    shellcheck -s bash --severity=warning -f gcc "${sc_files[@]}"
else
  skip "shellcheck" "not installed, and no mise to fetch it"
fi
shopt -u nullglob

# ── 6. a generated project's OWN gates ──────────────────────────────────────────────
# The expensive one, and the only check that needs a toolchain. Without a --preset it is
# skipped LOUDLY rather than silently: "the scaffold gates did not run" and "the scaffold
# gates passed" must never look the same in a release decision.
printf '\n%sgenerated project%s\n' "$BOLD" "$RST"
if [ "$QUICK" = "1" ]; then
  skip "generated-gates" "--quick"
elif [ -z "$PRESET" ]; then
  skip "generated-gates" "no --preset given (use --preset spring-kotlin-react|hono-react|rust-axum|python-django|go-service|pulumi-gcp-ts)"
elif ! have mise; then
  skip "generated-gates ($PRESET)" "mise not installed"
elif ! have uvx && ! have copier; then
  skip "generated-gates ($PRESET)" "neither uvx nor copier installed"
else
  out="$LOGDIR/scaffold"
  copier_cmd=(uvx copier)
  have copier && copier_cmd=(copier)
  extra=()
  # --repo-path: the project goes in a subdirectory of a fresh repository, rendered the way
  # /wellforge:new does it (destination = repository root, answers file inside the project),
  # and its tasks run from there. A subdirectory render needs gates-v20 or later.
  if [ "$REPO_PATH" != "." ]; then
    git init -q -b main "$out" 2>/dev/null
    extra=(--data "repo_path=$REPO_PATH" --answers-file "$REPO_PATH/.copier-answers.yml")
    grep -q 'default: gates-v\(1[0-9]\|[0-9]\)$' copier.yml && extra+=(--data gates_ref=gates-v20)
  fi
  where=""; [ "$REPO_PATH" != "." ] && where=" at $REPO_PATH"
  if run "scaffold $PRESET$where" "${copier_cmd[@]}" copy --defaults --vcs-ref HEAD \
        --data "preset=$PRESET" "${extra[@]}" "$ROOT" "$out"; then
    out="$out/$REPO_PATH"
    # --all trusts this directory and its parents, not the backend/, frontend/, infra/
    # configs of the multi-service presets — on mise 2026.2 those stayed untrusted and every
    # task of hono-react, spring-kotlin-react and pulumi-gcp-ts failed before running (WF-001).
    # Trust each config by path, as ci.yml's worktree-isolation job does.
    ( cd "$out" && mise trust --all >/dev/null 2>&1
      find . -name mise.toml -not -path '*/node_modules/*' -exec mise trust -q {} \; >/dev/null 2>&1
      true )
    # The same task names ci.yml's generated-gates job runs, per preset.
    case "$PRESET" in
      spring-kotlin-react)
        tasks=(frontend:install frontend:lint frontend:test frontend:build
               backend:install backend:lint backend:test backend:build) ;;
      hono-react)   tasks=(install lint test build) ;;
      pulumi-gcp-ts) tasks=(install lint test build) ;;
      rust-axum)    tasks=(install lint test build coverage audit) ;;
      python-django) tasks=(install lint test build coverage audit) ;;
      go-service)   tasks=(install lint test build coverage audit) ;;
      *)            tasks=(install lint test build) ;;
    esac
    for t in "${tasks[@]}"; do
      run "$PRESET mise run $t" bash -c "cd '$out' && mise run '$t'"
    done
  fi
fi

# ── summary ─────────────────────────────────────────────────────────────────────────
printf '\n%s%s%s\n' "$BOLD" "──────────────────────────────────────────────────────────────" "$RST"
printf '%s%-44s %s%s\n' "$BOLD" "CHECK" "RESULT" "$RST"
i=0
while [ $i -lt ${#NAMES[@]} ]; do
  case "${OUTCOMES[$i]}" in
    ok)      printf '%-44s %sok%s\n'      "${NAMES[$i]}" "$GRN" "$RST" ;;
    failed)  printf '%-44s %sFAILED%s\n'  "${NAMES[$i]}" "$RED" "$RST" ;;
    skipped) printf '%-44s %sskipped%s %s%s%s\n' "${NAMES[$i]}" "$YLW" "$RST" "$DIM" "${DETAILS[$i]}" "$RST" ;;
  esac
  i=$((i + 1))
done

if [ "$FAILED" -gt 0 ]; then
  printf '\n%sFailing output%s\n' "$BOLD" "$RST"
  i=0
  while [ $i -lt ${#NAMES[@]} ]; do
    if [ "${OUTCOMES[$i]}" = "failed" ] && [ -s "${DETAILS[$i]}" ]; then
      printf '\n%s── %s ──%s\n' "$DIM" "${NAMES[$i]}" "$RST"
      tail -25 "${DETAILS[$i]}" | sed 's/^/    /'
    fi
    i=$((i + 1))
  done
fi

printf '\n'
if [ "$FAILED" -gt 0 ]; then
  printf '%s%d check(s) FAILED%s — this tree must not be tagged.\n' "$RED" "$FAILED" "$RST"
  exit 1
fi
if [ "$SKIPPED" -gt 0 ]; then
  printf '%sall run checks passed, %d skipped%s — a skip is not a pass; see the table above.\n' \
    "$YLW" "$SKIPPED" "$RST"
else
  printf '%sall checks passed%s\n' "$GRN" "$RST"
fi
exit 0
