#!/usr/bin/env bash
# Mutation testing for a Vitest package — the measure of whether the tests would CATCH a
# wrong line, which coverage cannot give: coverage counts lines a test executed, and a test
# with no assertion executes plenty.
#
#   run-mutation.sh <package-dir> [--diff-base REF] [--mutate GLOB]... [--out FILE] [--install]
#
# Two stacks, chosen by what the package holds:
# - package.json → Stryker + Vitest; report: reports/mutation/mutation.json
# - pom.xml      → PIT + JUnit 5 (Kotlin or Java); report: reports/mutation/mutations.xml
# - Cargo.toml   → cargo-mutants (Rust); report: reports/mutation/mutants.out/outcomes.json
# - pyproject.toml (+ uv) → mutmut (Python); report: reports/mutation/mutation.json, converted
#   to the same mutation-testing-elements JSON Stryker writes
# - go.mod       → gremlins (Go); report: reports/mutation/mutation.json, converted the same way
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
# - --diff-base: mutate only the source files changed since REF, and write
#   changed-lines.json beside the report — the lines the change added or modified, which is
#   what a threshold judges. Nothing changed → exit 0 with a notice and no report.
#
# Exit: 0 when Stryker ran (or there was nothing to mutate), 2 when it could not run.
# Never 1 on a low score — this script measures; mutation-report.py judges, and the gate
# is advisory until thresholds are calibrated.
set -euo pipefail

STRYKER_VERSION="${STRYKER_VERSION:-10.1.1}"
PIT_VERSION="${PIT_VERSION:-1.30.2}"
PIT_JUNIT5_VERSION="${PIT_JUNIT5_VERSION:-1.2.3}"
CARGO_MUTANTS_VERSION="${CARGO_MUTANTS_VERSION:-27.1.0}"
MUTMUT_VERSION="${MUTMUT_VERSION:-3.9.0}"
GREMLINS_VERSION="${GREMLINS_VERSION:-0.6.0}"
PKG="" BASE="" OUT="" INSTALL=0 manifests=""
MUTATE=()
while [ $# -gt 0 ]; do
  case "$1" in
    --diff-base) BASE="$2"; shift 2 ;;
    --mutate) MUTATE+=("$2"); shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --install) INSTALL=1; shift ;;
    -h|--help) sed -n '2,32p' "$0"; exit 0 ;;
    -*) echo "run-mutation: unknown option $1" >&2; exit 2 ;;
    *) PKG="$1"; shift ;;
  esac
done
[ -n "$PKG" ] && [ -d "$PKG" ] || { echo "run-mutation: package dir required (got '${PKG}')" >&2; exit 2; }
cd "$PKG"

# Changed files under this package since BASE, relative to it (ACMR: a deleted file has no
# code left to judge). Shared by both stacks; each filters to its own sources.
mise_fetch() {  # mise_fetch <tool@version> — install it, retried
  # mise occasionally fails a download's verification at random (jdx/mise#16285, #16287,
  # seen on the pinned 2026.11.14 too). A fresh attempt downloads it again; verification still
  # fails closed, so a retry never runs an unverified tool. Installing first also keeps a
  # failed download from being reported as a failed mutation run.
  local i
  for i in 1 2 3; do
    mise install "$1" && return 0
    echo "run-mutation: installing $1 failed (attempt $i of 3)" >&2
    [ "$i" = 3 ] || sleep 10
  done
  return 1
}

changed_files() {
  local top rel
  top=$(git rev-parse --show-toplevel)
  # realpath on both sides: git reports the resolved toplevel, $PWD may go through a symlink
  # (macOS /var → /private/var), and a relpath across the two climbs out of the repository.
  rel=$(python3 -c 'import os,sys;print(os.path.relpath(os.path.realpath(sys.argv[1]),os.path.realpath(sys.argv[2])))' "$PWD" "$top")
  git -C "$top" diff --name-only --diff-filter=ACMR "${BASE}...HEAD" -- "$rel" 2>/dev/null \
    | while IFS= read -r f; do [ "$rel" = "." ] && echo "$f" || echo "${f#"$rel"/}"; done
  return "${PIPESTATUS[0]}"
}

# Diff mode also records WHICH lines each selected file changed, next to the report, so a
# threshold judges the change and not the rest of the file (mutation-report.py
# --changed-lines). Paths relative to the package, as the report's are. New/modified lines
# only: `git diff -U0` hunks, `+start,count`.
write_changed_lines() {
  local dest="$1"; shift
  mkdir -p "$(dirname "$dest")"
  python3 - "$BASE" "$dest" "$@" <<'PY'
import json, re, subprocess, sys
base, dest, files = sys.argv[1], sys.argv[2], sys.argv[3:]
out = {}
for f in files:
    diff = subprocess.run(["git", "diff", "-U0", f"{base}...HEAD", "--", f],
                          capture_output=True, text=True, check=True).stdout
    ranges = []
    for m in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff, re.M):
        start, count = int(m.group(1)), int(m.group(2) or 1)
        if count:
            ranges.append([start, start + count - 1])
    if ranges:
        out[f] = ranges
json.dump(out, open(dest, "w"), indent=1, sort_keys=True)
PY
}

if [ -f go.mod ] && [ ! -f package.json ] && [ ! -f pom.xml ] && [ ! -f Cargo.toml ]; then
  # ── Go: gremlins ─────────────────────────────────────────────────────────────────────
  # No project change: gremlins is a prebuilt binary fetched for the run by mise. It runs the
  # suite once for coverage, then each covered mutant (conditionals, boundaries, arithmetic,
  # increments, negations). Excluded, as the coverage gate excludes them: generated files (the
  # `Code generated … DO NOT EDIT.` header — sqlc's output) and package main (process
  # wiring). The default test lane only, like the gate: no `integration` tag.
  # --timeout-coefficient 10: gremlins' timeout is derived from the coverage run, and with
  # every core busy, mutants that fail fast still overran it — 5 of 14 "timed out" on a fresh
  # scaffold, and a timeout counts as detected, so the score was inflated by contention.
  OUT="${OUT:-reports/mutation/mutation.json}"
  command -v go >/dev/null || { echo "run-mutation: go not on PATH (mise install?)" >&2; exit 2; }
  command -v mise >/dev/null || { echo "run-mutation: mise is needed to fetch gremlins" >&2; exit 2; }
  skip_list=$( { grep -rlE '^// Code generated .* DO NOT EDIT\.$' --include='*.go' . || true
                 grep -rlE '^package main$' --include='*.go' . || true; } | sed 's|^\./||' | sort -u)
  raw="$(mktemp -d)/gremlins.json"
  args=(unleash --timeout-coefficient=10 -o "$raw")
  while IFS= read -r f; do
    [ -n "$f" ] && args+=(-E "^$(python3 -c 'import re,sys;print(re.escape(sys.argv[1]))' "$f")\$")
  done <<< "$skip_list"
  go_changed=()
  if [ -n "$BASE" ]; then
    CHANGED=$(changed_files) || { echo "run-mutation: git diff against ${BASE} failed" >&2; exit 2; }
    while IFS= read -r f; do
      case "$f" in *.go) ;; *) continue ;; esac
      case "$f" in *_test.go) continue ;; esac
      printf '%s\n' "$skip_list" | grep -qxF "$f" && continue
      [ -f "$f" ] && go_changed+=("$f")
    done <<< "$CHANGED"
    if [ ${#go_changed[@]} -eq 0 ]; then
      echo "run-mutation: no changed Go sources under $PKG since ${BASE} — nothing to mutate"
      exit 0
    fi
    args+=(--diff "$BASE")
  fi
  echo "run-mutation: gremlins ${GREMLINS_VERSION} in $PKG${BASE:+ (changed since ${BASE})}"
  mise_fetch "github:go-gremlins/gremlins@${GREMLINS_VERSION}" \
    || { echo "run-mutation: could not install gremlins ${GREMLINS_VERSION}" >&2; exit 2; }
  if ! mise exec "github:go-gremlins/gremlins@${GREMLINS_VERSION}" -- gremlins "${args[@]}" .; then
    echo "run-mutation: gremlins failed to run (a red suite, or a build error — not a score)" >&2
    exit 2
  fi
  [ -f "$raw" ] || { echo "run-mutation: gremlins wrote no report at $raw" >&2; exit 2; }
  mkdir -p "$(dirname "$OUT")"
  # gremlins' JSON → the mutation-testing-elements JSON Stryker writes. It has no replacement
  # text, so the report shows the mutator and the source line.
  python3 - "$raw" "$OUT" <<'PY'
import json, sys
raw, out = sys.argv[1], sys.argv[2]
STATUS = {"KILLED": "Killed", "LIVED": "Survived", "NOT COVERED": "NoCoverage",
          "TIMED OUT": "Timeout", "NOT VIABLE": "CompileError", "SKIPPED": "Ignored"}
files = {}
for f in json.load(open(raw)).get("files") or []:
    path = f["file_name"]
    try:
        src = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        src = []
    for i, m in enumerate(f.get("mutations") or []):
        line = m.get("line", 0)
        text = src[line - 1].strip() if 0 < line <= len(src) else ""
        files.setdefault(path, {"language": "go", "mutants": []})["mutants"].append({
            "id": f"{path}:{line}:{m.get('column', 0)}:{i}", "mutatorName": m.get("type", "?"),
            "replacement": text, "status": STATUS.get(m.get("status", ""), "Ignored"),
            "location": {"start": {"line": line, "column": m.get("column", 1)},
                         "end": {"line": line, "column": m.get("column", 1)}}})
json.dump({"schemaVersion": "1.0", "thresholds": {"high": 80, "low": 60}, "files": files},
          open(out, "w"), indent=1)
PY
  if [ -n "$BASE" ]; then
    write_changed_lines "$(dirname "$OUT")/changed-lines.json" "${go_changed[@]}"
  fi
  echo "run-mutation: report at $PKG/$OUT"
  exit 0
fi

if [ -f pyproject.toml ] && [ -f uv.lock ] && [ ! -f package.json ] && [ ! -f pom.xml ] && [ ! -f Cargo.toml ]; then
  # ── Python: mutmut ───────────────────────────────────────────────────────────────────
  # mutmut 3 SKIPS DECORATED FUNCTIONS by design, and every Django Ninja route is decorated:
  # the preset keeps routes thin and puts logic in plain functions, which is what gets
  # mutated. It is run as a uv tool (`--with`), so the project needs no change; its
  # [tool.mutmut] config is written into pyproject.toml for the run only and restored byte
  # for byte. Mutated: the project's packages except `config` (settings and wiring — Django
  # runs settings at startup, before mutmut can record anything) and tests; in diff mode, only
  # the changed .py files among them. Everything is copied so the tests can import it.
  OUT="${OUT:-reports/mutation/mutation.json}"
  command -v uv >/dev/null || { echo "run-mutation: uv not on PATH (mise install?)" >&2; exit 2; }
  py_changed=""
  if [ -n "$BASE" ]; then
    py_changed=$(changed_files) || { echo "run-mutation: git diff against ${BASE} failed" >&2; exit 2; }
  fi
  plan=$(CHANGED="$py_changed" BASE="$BASE" python3 - <<'PY'
import json, os
pkgs = sorted(d for d in os.listdir(".") if os.path.isfile(os.path.join(d, "__init__.py"))
              and d not in ("tests", "mutants", "config") and not d.startswith("."))
copy = sorted(d for d in os.listdir(".") if os.path.isfile(os.path.join(d, "__init__.py"))
              and d not in ("tests", "mutants") and not d.startswith("."))
copy += [f for f in ("manage.py", "conftest.py") if os.path.isfile(f)]
if os.environ.get("BASE"):
    files = [f for f in os.environ.get("CHANGED", "").splitlines()
             if f.endswith(".py") and f.split("/")[0] in pkgs and "/migrations/" not in f
             and os.path.isfile(f)]
    paths = sorted(set(files))
else:
    paths = pkgs
print(json.dumps({"source_paths": paths, "also_copy": copy}))
PY
  ) || { echo "run-mutation: could not work out what to mutate" >&2; exit 2; }
  if [ "$(printf '%s' "$plan" | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["source_paths"]))')" = 0 ]; then
    echo "run-mutation: no changed Python sources to mutate under $PKG${BASE:+ since ${BASE}} — nothing to mutate"
    exit 0
  fi
  pysave=$(mktemp -d)
  cp pyproject.toml "$pysave/pyproject.toml"
  restore_py() { cp "$pysave/pyproject.toml" pyproject.toml; rm -rf "$pysave" mutants; }
  trap restore_py EXIT
  PLAN="$plan" python3 - <<'PY'
import json, os, re
plan = json.loads(os.environ["PLAN"])
s = open("pyproject.toml", encoding="utf-8").read()
# drop the project's own [tool.mutmut] table for this run; the restore puts it back
s = re.sub(r"(?ms)^\[tool\.mutmut\]\n.*?(?=^\[|\Z)", "", s)
s += "\n[tool.mutmut]\nsource_paths = %s\nalso_copy = %s\n" % (
    json.dumps(plan["source_paths"]), json.dumps(plan["also_copy"]))
open("pyproject.toml", "w", encoding="utf-8").write(s)
PY
  rm -rf mutants
  jobs=$(python3 -c 'import os;print(max(1,min(4,(os.cpu_count() or 2)-1)))')
  echo "run-mutation: mutmut ${MUTMUT_VERSION} on $(printf '%s' "$plan" | python3 -c 'import json,sys;print(", ".join(json.load(sys.stdin)["source_paths"]))') in $PKG"
  if ! uv run --with "mutmut==${MUTMUT_VERSION}" mutmut run --max-children "$jobs"; then
    echo "run-mutation: mutmut failed to run (a red suite, or nothing the tests reach — not a score)" >&2
    exit 2
  fi
  mkdir -p "$(dirname "$OUT")"
  # mutmut's results are per-function exit codes in mutants/**/*.meta, with line spans in the
  # MUTATED copy. Translate to the mutation-testing-elements JSON with ORIGINAL line numbers:
  # the first line where a mutant's body differs from the original's, offset from the
  # function's `def` line in the real source.
  python3 - "$OUT" <<'PY'
import glob, json, os, re, sys
out = sys.argv[1]
STATUS = {1: "Killed", 3: "Killed", 37: "Killed", 0: "Survived", 5: "NoCoverage", 33: "NoCoverage",
          36: "Timeout", 24: "Timeout", -24: "Timeout", 152: "Timeout", 255: "Timeout"}
files = {}
for meta in glob.glob("mutants/**/*.py.meta", recursive=True):
    rel = meta[len("mutants/"):-len(".meta")]
    spans_path = meta[:-len(".meta")] + ".spans"
    codes = json.load(open(meta)).get("exit_code_by_key", {})
    if not codes or not os.path.exists(spans_path):
        continue
    spans = json.load(open(spans_path))["spans"]
    mutated = open(meta[:-len(".meta")], encoding="utf-8").read().splitlines()
    original = open(rel, encoding="utf-8").read().splitlines()
    for key, code in codes.items():
        local = key.rsplit(".", 1)[-1]                       # x_fn__mutmut_3 / xǁClsǁm__mutmut_3
        base = local.rsplit("__mutmut_", 1)[0]
        orig_key = base + "__mutmut_orig"
        if local not in spans or orig_key not in spans:
            continue
        a0, a1 = spans[orig_key]; b0, b1 = spans[local]
        # Each copy carries its own function name (…__mutmut_orig / …__mutmut_6): normalise it
        # away, then the first line that still differs is the mutated one. Offsets count from
        # each copy's `def` line, which is not always the span's first line.
        def norm(lines, own):
            return [l.replace(own, "FN") for l in lines]
        o_body = norm(mutated[a0:a1], orig_key); m_body = norm(mutated[b0:b1], local)
        o_def = next((i for i, l in enumerate(o_body) if re.match(r"\s*(async\s+)?def ", l)), 0)
        m_def = next((i for i, l in enumerate(m_body) if re.match(r"\s*(async\s+)?def ", l)), 0)
        o_rest, m_rest = o_body[o_def:], m_body[m_def:]
        k = next((i for i in range(min(len(o_rest), len(m_rest))) if o_rest[i] != m_rest[i]),
                 min(len(o_rest), len(m_rest)) - 1)
        m_body = m_rest
        name = base[2:]                                      # strip "x_" / "xǁ"
        cls = None
        if "ǁ" in name:
            cls, name = name.split("ǁ")[0], name.split("ǁ")[1]
        start = 0
        if cls:
            start = next((i for i, l in enumerate(original) if re.match(rf"\s*class {re.escape(cls)}\b", l)), 0)
        d = next((i for i in range(start, len(original))
                  if re.match(rf"\s*(async\s+)?def {re.escape(name)}\(", original[i])), None)
        line = (d + k + 1) if d is not None else 0
        repl = m_body[k].strip() if k < len(m_body) else ""
        files.setdefault(rel, {"language": "python", "mutants": []})["mutants"].append({
            "id": key, "mutatorName": "mutmut", "replacement": f"{name}: {repl}",
            "status": STATUS.get(code, "Ignored"),
            "location": {"start": {"line": line, "column": 1}, "end": {"line": line, "column": 1}}})
json.dump({"schemaVersion": "1.0", "thresholds": {"high": 80, "low": 60}, "files": files},
          open(out, "w"), indent=1)
PY
  if [ -n "$BASE" ]; then
    mapfile -t py_files < <(printf '%s' "$plan" | python3 -c 'import json,sys;print("\n".join(json.load(sys.stdin)["source_paths"]))')
    write_changed_lines "$(dirname "$OUT")/changed-lines.json" "${py_files[@]}"
  fi
  echo "run-mutation: report at $PKG/$OUT"
  exit 0
fi

if [ -f Cargo.toml ] && [ ! -f package.json ] && [ ! -f pom.xml ]; then
  # ── Rust: cargo-mutants ──────────────────────────────────────────────────────────────
  # No project change at all: cargo-mutants is a cargo subcommand, fetched for the run by
  # mise. It mutates whole functions (bodies replaced with a default value, operators
  # swapped) and builds each mutant, so it is slower per mutant and produces fewer of them
  # than Stryker or PIT; mutants that do not compile are "unviable" and are not scored.
  # src/main.rs is excluded, as the coverage gate excludes it: it is process wiring.
  OUT="${OUT:-reports/mutation/mutants.out/outcomes.json}"
  command -v cargo >/dev/null || { echo "run-mutation: cargo not on PATH (mise install?)" >&2; exit 2; }
  command -v mise >/dev/null || { echo "run-mutation: mise is needed to fetch cargo-mutants" >&2; exit 2; }
  # Prebuilt binaries exist for Linux x86_64 (CI) but not for Apple Silicon, where mise's
  # cargo backend builds it once.
  if [ "$(uname -s)-$(uname -m)" = "Linux-x86_64" ]; then
    tool="github:sourcefrog/cargo-mutants@${CARGO_MUTANTS_VERSION}"
  else
    tool="cargo:cargo-mutants@${CARGO_MUTANTS_VERSION}"
  fi
  outdir="$(dirname "$(dirname "$OUT")")"          # reports/mutation (holds mutants.out/)
  jobs=$(python3 -c 'import os;print(max(1,min(4,(os.cpu_count() or 2)-1)))')
  args=(--no-shuffle --exclude src/main.rs --output "$outdir" -j "$jobs")
  rs_changed=()
  if [ -n "$BASE" ]; then
    CHANGED=$(changed_files) || { echo "run-mutation: git diff against ${BASE} failed" >&2; exit 2; }
    mapfile -t rs_changed < <(printf '%s\n' "$CHANGED" | grep -E '^src/.*\.rs$' | grep -v '^src/main\.rs$' || true)
    if [ ${#rs_changed[@]} -eq 0 ]; then
      echo "run-mutation: no changed Rust sources under $PKG since ${BASE} — nothing to mutate"
      exit 0
    fi
    diffile=$(mktemp)
    trap 'rm -f "$diffile"' EXIT
    git diff "${BASE}...HEAD" -- "${rs_changed[@]}" > "$diffile"
    args+=(--in-diff "$diffile")
  fi
  rm -rf "$outdir/mutants.out" "$outdir/mutants.out.old"
  mkdir -p "$outdir"
  echo "run-mutation: cargo-mutants ${CARGO_MUTANTS_VERSION} in $PKG${BASE:+ (changed since ${BASE})}"
  mise_fetch "$tool" || { echo "run-mutation: could not install cargo-mutants ${CARGO_MUTANTS_VERSION}" >&2; exit 2; }
  set +e
  mise exec "$tool" -- cargo mutants "${args[@]}"
  rc=$?
  set -e
  # 0 all caught, 2 some missed, 3 some timed out: a run that happened. 4 is a baseline that
  # failed without any mutation (a red suite); anything else is a usage or tool error.
  case "$rc" in
    0|2|3) ;;
    4) echo "run-mutation: the test suite fails without mutation — fix the tests first (a broken run, not a score)" >&2; exit 2 ;;
    *) echo "run-mutation: cargo-mutants failed to run (exit $rc)" >&2; exit 2 ;;
  esac
  [ -f "$OUT" ] || { echo "run-mutation: cargo-mutants wrote no report at $OUT" >&2; exit 2; }
  if [ -n "$BASE" ]; then
    write_changed_lines "$outdir/changed-lines.json" "${rs_changed[@]}"
  fi
  echo "run-mutation: report at $PKG/$OUT"
  exit 0
fi

if [ -f pom.xml ] && [ ! -f package.json ]; then
  # ── JVM: PIT ─────────────────────────────────────────────────────────────────────────
  # PIT runs as a Maven plugin, and its JUnit 5 support is a plugin DEPENDENCY, which the
  # command line cannot add. So, unless the pom already configures pitest-maven, the plugin
  # is inserted into <build><plugins> for this run only and the pom is restored byte for
  # byte afterwards — the same contract as Stryker's temporary install below.
  OUT="${OUT:-reports/mutation/mutations.xml}"
  command -v mvn >/dev/null || { echo "run-mutation: mvn not on PATH (mise install?)" >&2; exit 2; }

  CHANGED=""
  if [ -n "$BASE" ]; then
    CHANGED=$(changed_files) || { echo "run-mutation: git diff against ${BASE} failed" >&2; exit 2; }
  fi
  # Line 1: the class globs to mutate. Line 2: the test globs (always every test in the
  # root package — a mutant must meet every test that could kill it, not only one whose
  # name matches the class).
  targets=$(CHANGED="$CHANGED" python3 - "$BASE" <<'PY'
import os, re, sys
base, changed = sys.argv[1], os.environ.get("CHANGED", "")
roots = [r for r in ("src/main/kotlin", "src/main/java") if os.path.isdir(r)]
def pkg_of(path):
    for r in roots:
        if path.startswith(r + "/"):
            return os.path.dirname(path[len(r) + 1:]).replace("/", ".")
    return None
DECL = re.compile(r"^(?:(?:public|internal|private|data|enum|sealed|abstract|open|value|annotation|inline)\s+)*"
                  r"(?:class|object|interface)\s+(\w+)", re.M)
def classes(path):
    """Class globs for one source file. Kotlin puts several classes in one file under names
    that are not the file's, plus a `<File>Kt` facade for top-level functions — so read the
    top-level declarations instead of guessing from the file name."""
    pkg, stem = pkg_of(path), os.path.splitext(os.path.basename(path))[0]
    prefix = f"{pkg}." if pkg else ""
    if path.endswith(".java"):
        return [f"{prefix}{stem}*"]
    names = set(DECL.findall(open(path, encoding="utf-8", errors="replace").read())) | {f"{stem}Kt"}
    return sorted(f"{prefix}{n}*" for n in names)
srcs = [os.path.join(d, f) for r in roots for d, _, fs in os.walk(r) for f in fs if f.endswith((".kt", ".java"))]
pkgs = sorted({p for p in map(pkg_of, srcs) if p})
segs = [p.split(".") for p in pkgs]
common = []
for parts in zip(*segs) if segs else []:
    if len(set(parts)) != 1:
        break
    common.append(parts[0])
tests = ".".join(common) + ".*" if common else "*"
if base:
    sel = [f for f in changed.splitlines() if f.endswith((".kt", ".java")) and pkg_of(f) and os.path.exists(f)]
    globs = sorted({g for f in sel for g in classes(f)})
else:
    globs = [tests]
print(",".join(globs))
print(tests)
PY
  ) || { echo "run-mutation: could not work out the classes to mutate" >&2; exit 2; }
  classes=$(sed -n 1p <<< "$targets")
  tests=$(sed -n 2p <<< "$targets")
  if [ -z "$classes" ]; then
    echo "run-mutation: no changed main sources under $PKG since ${BASE} — nothing to mutate"
    exit 0
  fi

  pomsave=""
  restore_pom() { if [ -n "$pomsave" ]; then cp "$pomsave/pom.xml" pom.xml; rm -rf "$pomsave"; fi; }
  trap restore_pom EXIT
  if ! grep -q "<artifactId>pitest-maven</artifactId>" pom.xml; then
    if [ "${CI:-}" != "true" ] && [ "$INSTALL" != 1 ]; then
      echo "run-mutation: PIT is not configured in $PKG/pom.xml." >&2
      echo "Pass --install to add pitest-maven ${PIT_VERSION} for this run only (the pom is restored)." >&2
      exit 2
    fi
    pomsave=$(mktemp -d)
    cp pom.xml "$pomsave/pom.xml"
    python3 - "$PIT_VERSION" "$PIT_JUNIT5_VERSION" <<'PY' || { echo "run-mutation: could not add PIT to pom.xml (no <build><plugins>?)" >&2; exit 2; }
import sys
pit, junit5 = sys.argv[1], sys.argv[2]
s = open("pom.xml", encoding="utf-8").read()
b = s.find("<build>")
i = s.find("<plugins>", b) if b >= 0 else -1
if i < 0:
    sys.exit(1)
i += len("<plugins>")
plugin = f"""
            <plugin>
                <groupId>org.pitest</groupId>
                <artifactId>pitest-maven</artifactId>
                <version>{pit}</version>
                <dependencies>
                    <dependency>
                        <groupId>org.pitest</groupId>
                        <artifactId>pitest-junit5-plugin</artifactId>
                        <version>{junit5}</version>
                    </dependency>
                </dependencies>
            </plugin>"""
open("pom.xml", "w", encoding="utf-8").write(s[:i] + plugin + s[i:])
PY
  fi

  # Integration tests (*IT) need Docker and a database; they are not the suite a mutant
  # should be judged by, and PIT would run them once per mutant.
  threads=$(python3 -c 'import os;print(max(1,(os.cpu_count() or 2)-1))')
  reportdir="$PWD/$(dirname "$OUT")"
  echo "run-mutation: PIT ${PIT_VERSION} on ${classes} in $PKG"
  if ! mvn -q --no-transfer-progress test-compile org.pitest:pitest-maven:mutationCoverage \
      "-DtargetClasses=${classes}" "-DtargetTests=${tests}" "-DexcludedTestClasses=*IT" \
      -DoutputFormats=XML -DtimestampedReports=false -DfailWhenNoMutations=false \
      "-Dthreads=${threads}" "-DreportsDirectory=${reportdir}"; then
    echo "run-mutation: PIT failed to run (not a low score — a broken run; see the log above)" >&2
    exit 2
  fi
  if [ ! -f "$OUT" ]; then
    echo "run-mutation: PIT generated no mutants for ${classes} — nothing to mutate"
    exit 0
  fi
  if [ -n "$BASE" ]; then
    mapfile -t jvm_changed < <(printf '%s\n' "$CHANGED" | grep -E '^src/main/(kotlin|java)/.*\.(kt|java)$' || true)
    write_changed_lines "$(dirname "$OUT")/changed-lines.json" "${jvm_changed[@]}"
  fi
  echo "run-mutation: report at $PKG/$OUT"
  exit 0
fi

[ -f package.json ] || { echo "run-mutation: no package.json, pom.xml, Cargo.toml or pyproject.toml + uv.lock in $PKG" >&2; exit 2; }
OUT="${OUT:-reports/mutation/mutation.json}"

# Default scope: the package's sources, never its tests, declarations or test helpers.
if [ ${#MUTATE[@]} -eq 0 ]; then
  MUTATE=("src/**/*.{ts,tsx,js,jsx}" "!src/**/*.{test,spec}.{ts,tsx,js,jsx}"
          "!src/**/__tests__/**" "!src/test/**" "!src/**/*.d.ts")
fi

if [ -n "$BASE" ]; then
  # Changed sources under this package, as paths relative to it. A changed test file alone
  # selects nothing: the files it tests did not change, and judging them is the full run's job.
  changed=$(changed_files) || { echo "run-mutation: git diff against ${BASE} failed" >&2; exit 2; }
  files=()
  while IFS= read -r p; do
    [ -n "$p" ] || continue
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
if [ -n "$BASE" ]; then
  write_changed_lines "$(dirname "$OUT")/changed-lines.json" "${MUTATE[@]}"
fi
echo "run-mutation: report at $PKG/$OUT"
