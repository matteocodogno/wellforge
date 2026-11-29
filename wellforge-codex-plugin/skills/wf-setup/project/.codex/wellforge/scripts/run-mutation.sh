#!/usr/bin/env bash
# Mutation testing for a Vitest package — the measure of whether the tests would CATCH a
# wrong line, which coverage cannot give: coverage counts lines a test executed, and a test
# with no assertion executes plenty.
#
#   run-mutation.sh <package-dir> [--diff-base REF] [--mutate GLOB]... [--out FILE]
#
# Called by .github/workflows/quality-mutation.yml, by ci.yml's self-test on a scaffold, and
# by the quality-engineer in-session — so the gate, its proof and QE run the same steps. It
# lives in the plugin, not in gates/, because a generated project has no gates/ on disk.
#
# - Stryker is pinned centrally (STRYKER_VERSION) and installed into the package at run
#   time when the project does not already have it — the gate works on a project that never
#   heard of Stryker, without a template change. Outside CI that needs --install, and an
#   install made by this script is TEMPORARY: package.json and the lockfile are put back
#   byte for byte when the run ends (node_modules keeps the packages; it is gitignored and
#   the next `pnpm install` prunes them). A run must not leave a dirty tree behind.
# - No committed Stryker config is needed: one is generated in a temp dir. A project that
#   has its own stryker.config.* keeps it — the gate then only narrows `mutate`.
# - pnpm's isolated node_modules hides @stryker-mutator/vitest-runner from core's plugin
#   discovery ("no TestRunner plugins were loaded"), so the plugin is named explicitly.
# - --diff-base: mutate only the source files changed since REF. Nothing changed → exit 0
#   with a notice and no report: there is nothing new to judge.
#
# Exit: 0 when Stryker ran (or there was nothing to mutate), 2 when it could not run.
# Never 1 on a low score — this script measures; mutation-report.py judges, and the gate
# is advisory until thresholds are calibrated.
set -euo pipefail

STRYKER_VERSION="${STRYKER_VERSION:-10.1.1}"
PKG="" BASE="" OUT="reports/mutation/mutation.json" INSTALL=0 manifests=""
MUTATE=()
while [ $# -gt 0 ]; do
  case "$1" in
    --diff-base) BASE="$2"; shift 2 ;;
    --mutate) MUTATE+=("$2"); shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --install) INSTALL=1; shift ;;
    -h|--help) sed -n '2,26p' "$0"; exit 0 ;;
    -*) echo "run-mutation: unknown option $1" >&2; exit 2 ;;
    *) PKG="$1"; shift ;;
  esac
done
[ -n "$PKG" ] && [ -d "$PKG" ] || { echo "run-mutation: package dir required (got '${PKG}')" >&2; exit 2; }
cd "$PKG"
[ -f package.json ] || { echo "run-mutation: no package.json in $PKG" >&2; exit 2; }

# Default scope: the package's sources, never its tests, declarations or test helpers.
if [ ${#MUTATE[@]} -eq 0 ]; then
  MUTATE=("src/**/*.{ts,tsx,js,jsx}" "!src/**/*.{test,spec}.{ts,tsx,js,jsx}"
          "!src/**/__tests__/**" "!src/test/**" "!src/**/*.d.ts")
fi

if [ -n "$BASE" ]; then
  # Changed sources under this package, as paths relative to it. A changed test file alone
  # selects nothing: the files it tests did not change, and judging them is the full run's job.
  top=$(git rev-parse --show-toplevel)
  rel=$(python3 -c 'import os,sys;print(os.path.relpath(sys.argv[1],sys.argv[2]))' "$PWD" "$top")
  changed=$(git -C "$top" diff --name-only --diff-filter=ACMR "${BASE}...HEAD" -- "$rel" 2>/dev/null) \
    || { echo "run-mutation: git diff against ${BASE} failed" >&2; exit 2; }
  files=()
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    p="${f#"$rel"/}"
    [ "$rel" = "." ] && p="$f"
    case "$p" in
      src/*) ;; *) continue ;;
    esac
    case "$p" in
      *.test.*|*.spec.*|*/__tests__/*|src/test/*|*.d.ts) continue ;;
      *.ts|*.tsx|*.js|*.jsx) files+=("$p") ;;
    esac
  done <<< "$changed"
  if [ ${#files[@]} -eq 0 ]; then
    echo "run-mutation: no changed source files under $PKG since ${BASE} — nothing to mutate"
    exit 0
  fi
  MUTATE=("${files[@]}")
fi

cfgdir=""
# Set BEFORE anything is installed: a failed `pnpm add` must still put the manifests back.
restore() {
  rm -rf "${cfgdir:-}" .stryker-tmp
  if [ -n "${manifests:-}" ]; then
    cp "$manifests/package.json" package.json
    if [ -f "$manifests/pnpm-lock.yaml" ]; then cp "$manifests/pnpm-lock.yaml" pnpm-lock.yaml; else rm -f pnpm-lock.yaml; fi
    rm -rf "$manifests"
  fi
}
trap restore EXIT

if [ ! -d node_modules/@stryker-mutator/core ] || [ ! -d node_modules/@stryker-mutator/vitest-runner ]; then
  if [ "${CI:-}" != "true" ] && [ "$INSTALL" != 1 ]; then
    echo "run-mutation: Stryker is not installed in $PKG. Add it once:" >&2
    echo "  pnpm add -D @stryker-mutator/core@${STRYKER_VERSION} @stryker-mutator/vitest-runner@${STRYKER_VERSION}" >&2
    echo "or pass --install to add it for this run only (package.json and the lockfile are restored)." >&2
    exit 2
  fi
  # Snapshot the manifests first; the EXIT trap above restores them.
  manifests=$(mktemp -d)
  cp package.json "$manifests/package.json"
  [ -f pnpm-lock.yaml ] && cp pnpm-lock.yaml "$manifests/pnpm-lock.yaml"
  pnpm add -D "@stryker-mutator/core@${STRYKER_VERSION}" "@stryker-mutator/vitest-runner@${STRYKER_VERSION}" >/dev/null \
    || { echo "run-mutation: installing Stryker ${STRYKER_VERSION} failed" >&2; exit 2; }
fi

cfgdir=$(mktemp -d)
python3 - "$cfgdir/stryker.config.json" "$OUT" "${MUTATE[@]}" <<'PY'
import glob, json, os, sys
out, report, mutate = sys.argv[1], sys.argv[2], sys.argv[3:]
cfg = {}
# A project's own config is respected; the gate only decides WHAT to mutate.
own = next((p for p in sorted(glob.glob("stryker.conf*")) + sorted(glob.glob("stryker.config.*"))
            if p.endswith(".json")), None)
if own:
    cfg = json.load(open(own))
cfg.update({
    "plugins": sorted(set(cfg.get("plugins", [])) | {"@stryker-mutator/vitest-runner"}),
    "testRunner": "vitest",
    # related: false — with the default (true) Vitest only runs tests that import a mutated
    # file, and a PR that adds a file no test imports gets "No tests were executed" and a
    # FAILED run: the gate would break on exactly the change it exists to flag. Running the
    # whole suite once in the dry run makes such a file what it is — no coverage.
    "vitest": {**cfg.get("vitest", {}), "related": False},
    "mutate": mutate,
    "coverageAnalysis": cfg.get("coverageAnalysis", "perTest"),
    "reporters": ["json", "clear-text"],
    "jsonReporter": {"fileName": report},
    # The summary table only: every surviving mutant is listed by mutation-report.py, from
    # the JSON, where it can be capped, grouped and annotated instead of flooding the log.
    "clearTextReporter": {"reportMutants": False, "reportTests": False},
    "tempDirName": ".stryker-tmp",
    "cleanTempDir": "always",
    # Measure, never break: the verdict belongs to mutation-report.py and the gate.
    "thresholds": {"high": 80, "low": 60, "break": None},
})
cfg.setdefault("concurrency", max(1, (os.cpu_count() or 2) - 1))
json.dump(cfg, open(out, "w"), indent=2)
PY

echo "run-mutation: Stryker ${STRYKER_VERSION} over ${#MUTATE[@]} pattern(s) in $PKG"
if ! pnpm exec stryker run "$cfgdir/stryker.config.json"; then
  echo "run-mutation: Stryker failed to run (not a low score — a broken run; see the log above)" >&2
  exit 2
fi
[ -f "$OUT" ] || { echo "run-mutation: Stryker exited 0 but wrote no report at $OUT" >&2; exit 2; }
echo "run-mutation: report at $PKG/$OUT"
