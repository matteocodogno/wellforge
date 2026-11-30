#!/usr/bin/env bash
# Per-project releases in one repository (specs/20261130-monorepo-subdir, AC-2.1–AC-2.3).
#
# Renders two go-service projects into services/orders and services/billing of one temp
# repository — the release-it config under test is the TEMPLATE's, not a copy — gives each
# a previous tag on a different commit, commits a fix to orders and a feature to billing,
# and runs `release-it --dry-run` in each. Without the subdirectory options, orders' release
# picks up billing's feature (a minor bump and a changelog with both); that is what this pins.
#
# Needs copier (or uvx), mise (pnpm + node are fetched through it) and the npm registry.
# Run: scripts/tests/subdir-release.test.sh
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
if command -v copier >/dev/null 2>&1; then COPIER=(copier)
elif command -v uvx >/dev/null 2>&1; then COPIER=(uvx copier)
else echo "subdir-release: needs copier or uvx"; exit 1; fi
command -v mise >/dev/null 2>&1 || { echo "subdir-release: needs mise"; exit 1; }

pass=0 fail=0
check() {  # check <name> <command…>
  local name="$1"; shift
  if "$@"; then pass=$((pass + 1)); echo "  ok    $name"; else fail=$((fail + 1)); echo "  FAIL  $name"; fi
}
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
g() { git -c user.email=t@t -c user.name=t -c commit.gpgsign=false -c tag.gpgsign=false "$@"; }

git init -q --bare "$W/origin.git"
git init -q --template= -b main "$W/repo"
cd "$W/repo" || exit 1
git remote add origin "file://$W/origin.git"
for s in orders billing; do
  "${COPIER[@]}" copy --defaults --trust --quiet --vcs-ref HEAD --data preset=go-service \
    --data "repo_path=services/$s" --data "project_slug=$s" --data db=none \
    --data gates_ref=gates-v20 --answers-file "services/$s/.copier-answers.yml" "$ROOT" . \
    >/dev/null 2>&1 || { echo "subdir-release: render of $s failed"; exit 1; }
done
check "the rendered tag names the project" grep -q '"tagName": "orders-v${version}"' services/orders/.release-it.json
check "…and the previous tag is matched by project" grep -q '"tagMatch": "orders-v\*"' services/orders/.release-it.json

# A freshly generated project's mise.toml is untrusted until someone trusts it — as a user
# does once after generating; release-it runs through mise from the project's directory.
for s in orders billing; do mise trust -q "services/$s/mise.toml"; done
g add -A && g commit -qm "chore: scaffold two projects"
g tag -a orders-v1.0.0 -m "orders 1.0.0"
echo "// billing" >> services/billing/cmd/server/main.go && g commit -qam "feat(billing): an earlier billing feature"
g tag -a billing-v2.0.0 -m "billing 2.0.0"
echo "// orders" >> services/orders/cmd/server/main.go && g commit -qam "fix(orders): an orders fix"
echo "// billing 2" >> services/billing/cmd/server/main.go && g commit -qam "feat(billing): a billing feature"
g push -q -u origin main --tags

release() {  # release <project> → dry-run output in $W/<project>.out
  (cd "services/$1" && mise x pnpm@10 node@22 -- pnpm --package=release-it@^17 \
    --package=@release-it/conventional-changelog@^8 --package=@release-it/bumper@^6 \
    dlx release-it --ci --dry-run --no-github.release) > "$W/$1.out" 2>&1
}
release orders; release billing

check "orders: 1.0.0 → 1.0.1 (its own fix only, not billing's features)" grep -q "(1.0.0...1.0.1)" "$W/orders.out"
check "orders: tag orders-v1.0.1" grep -q "orders-v1.0.1" "$W/orders.out"
check "orders: the changelog holds its fix" grep -q "an orders fix" "$W/orders.out"
check "orders: …and none of billing's commits" bash -c "! grep -q 'billing feature' '$W/orders.out'"
check "billing: 2.0.0 → 2.1.0 from its own previous tag" grep -q "(2.0.0...2.1.0)" "$W/billing.out"
check "billing: tag billing-v2.1.0" grep -q "billing-v2.1.0" "$W/billing.out"
check "billing: only the feature after its tag" bash -c "grep -q 'a billing feature' '$W/billing.out' && ! grep -q 'an earlier billing feature' '$W/billing.out' && ! grep -q 'orders fix' '$W/billing.out'"

# A root-level project keeps v<version> (AC-2.3).
"${COPIER[@]}" copy --defaults --trust --quiet --vcs-ref HEAD --data preset=go-service \
  --data db=none "$ROOT" "$W/root" >/dev/null 2>&1
check "root-level: tag stays v\${version}, no tagMatch" bash -c "grep -q '\"tagName\": \"v\${version}\"' '$W/root/.release-it.json' && ! grep -q tagMatch '$W/root/.release-it.json'"

if [ "$fail" -ne 0 ]; then echo "--- orders"; tail -20 "$W/orders.out"; echo "--- billing"; tail -20 "$W/billing.out"; fi
echo
echo "subdir-release: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
