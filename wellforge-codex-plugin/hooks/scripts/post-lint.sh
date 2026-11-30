#!/bin/bash
# Advisory post-edit formatter hook. Best-effort auto-format after Write/Edit.
# NEVER blocks (never `exit 2`): a missing or misconfigured formatter is an environment
# fact, not a code error — blocking every edit in a brownfield repo (root package.json,
# no prettier/eslint config) is the bug this fixes. Enforcement lives in CI/QE, not here.
# A tool only runs when the project ACTUALLY configures it.
INPUT=$(cat)
PROJECT_DIR="${CLAUDE_PROJECT_DIR:-$(pwd)}"
FILE=$(echo "$INPUT" | jq -r '.tool_input.file_path // .tool_input.notebook_path // .tool_input.path // empty')
[ -z "$FILE" ] && exit 0
[[ "$FILE" != /* ]] && FILE="$PROJECT_DIR/$FILE"
[ ! -f "$FILE" ] && exit 0
EXT="${FILE##*.}"

# Each pattern on its own: `ls a* b*` exits non-zero when EITHER is missing, so a project
# with only a `.prettierrc` (the common case) used to read as unconfigured and was never
# formatted — the same for `.eslintrc*` vs `eslint.config.*`. Caught by post-lint.test.sh.
has_any() {  # has_any <glob>… — true when at least one glob matches an existing path
  local f
  for f in "$@"; do [ -e "$f" ] && return 0; done
  return 1
}
has_prettier_config() {
  local d="$1"
  has_any "$d"/.prettierrc* "$d"/prettier.config.* && return 0
  [ -f "$d/package.json" ] && grep -q '"prettier"[[:space:]]*:' "$d/package.json" && return 0
  return 1
}
has_eslint_config() {
  local d="$1"
  has_any "$d"/.eslintrc* "$d"/eslint.config.* && return 0
  [ -f "$d/package.json" ] && grep -q '"eslintConfig"[[:space:]]*:' "$d/package.json" && return 0
  return 1
}

case "$EXT" in
  ts|tsx|js|jsx|json|yaml|yml)
    # Same monorepo rule as stop-verify.sh: walk UP from the edited file to the nearest
    # package.json rather than assuming `frontend/` or the repo root — in a lerna/pnpm
    # workspace the formatter config lives in the package, not at the root.
    FRONTEND_DIR=$(dirname "$FILE")
    while [ "$FRONTEND_DIR" != "/" ]; do
      [ -f "$FRONTEND_DIR/package.json" ] && break
      [ "$FRONTEND_DIR" = "$PROJECT_DIR" ] && break
      FRONTEND_DIR=$(dirname "$FRONTEND_DIR")
    done
    [ -f "$FRONTEND_DIR/package.json" ] || exit 0
    command -v pnpm &>/dev/null || exit 0
    cd "$FRONTEND_DIR" || exit 0
    # Prettier: only when the project configures it; failures are advisory, never blocking.
    if has_prettier_config "$FRONTEND_DIR"; then
      pnpm exec prettier --write "$FILE" >/dev/null 2>&1 \
        || echo "post-lint: prettier skipped/failed on $FILE (advisory)" >&2
    fi
    # ESLint: only JS/TS, only when configured; report but do NOT block. An explicit list:
    # `js*` also matched `json`, so eslint --fix ran on every JSON file in an eslint project.
    if [[ "$EXT" =~ ^(ts|tsx|js|jsx)$ ]] && has_eslint_config "$FRONTEND_DIR"; then
      OUT=$(pnpm exec eslint --fix "$FILE" 2>&1) \
        || { echo "post-lint: eslint issues in $FILE (advisory, not blocking):" >&2; echo "$OUT" >&2; }
    fi
    ;;
  kt|kts)
    # Walk up to find mvnw (Maven-only project — no Gradle).
    MAVEN_DIR=$(dirname "$FILE")
    while [ "$MAVEN_DIR" != "/" ]; do [ -f "$MAVEN_DIR/mvnw" ] && break; MAVEN_DIR=$(dirname "$MAVEN_DIR"); done
    if [ -f "$MAVEN_DIR/mvnw" ]; then
      (cd "$MAVEN_DIR" && ./mvnw com.github.gantsign.maven:ktlint-maven-plugin:format -q --no-transfer-progress >/dev/null 2>&1) \
        || echo "post-lint: ktlint skipped/failed on $FILE (advisory)" >&2
    elif command -v ktlint &>/dev/null; then
      ktlint --format "$FILE" >/dev/null 2>&1 || true
    fi
    ;;
esac
# SPIKE: config detection is a heuristic (top-level configs + package.json keys); doesn't
# resolve monorepo per-package or eslint flat-config edge cases. Fine for the advisory intent.
exit 0
