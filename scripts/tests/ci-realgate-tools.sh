#!/usr/bin/env bash
# CI ONLY: install the pinned toolchain the REAL native gate runs in forgesched-scenarios s15 (WF-009 D-SHALLOW-1) into /usr/local,
# where a host gate attempt finds it (forgeworker.backends.host HOST_PATH = /usr/local/bin:/usr/bin:/bin).
#
#   Node.js 22.21.1   official tarball, verified against the release's SHASUMS256.txt
#   pnpm 10.34.9      from the npm registry (npm checks the registry's integrity hash)
#   Semgrep 1.173.0   the quality-node.yml pin, from PyPI into its own root-owned virtualenv
#   betterleaks 1.9.0 the security-floor.yml pin; x64 against its pinned sha256, other architectures against checksums.txt
#
# The versions are those of the WF-009 Linux acceptance (specs/20261211-headless-runner/linux-acceptance.md); Semgrep and betterleaks
# are read from the workflows that pin them, so the gate runs the same scanners CI does. Nothing is stubbed and no check is relaxed.
# Privilege: sudo for the copy into /usr/local only. Refuses to run outside an ephemeral CI runner (GITHUB_ACTIONS=true) unless
# WF_ALLOW_PRIVILEGED_STAGING=1 is set explicitly (a disposable container); refuses root, like stage-wellforge-runtime.sh.
set -euo pipefail

NODE_V=22.21.1
PNPM_V=10.34.9
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SEMGREP_V=$(sed -n 's/^ *SEMGREP_VERSION: *\([0-9.]*\).*/\1/p' "$ROOT/.github/workflows/quality-node.yml" | head -1)
BL_V=$(grep -A4 'betterleaks-version:' "$ROOT/.github/workflows/security-floor.yml" | sed -n 's/.*default: "\(.*\)"/\1/p')
BL_SHA_X64=$(grep -A4 'betterleaks-sha256:' "$ROOT/.github/workflows/security-floor.yml" | sed -n 's/.*default: "\(.*\)"/\1/p')

if [ "$(uname -s)" != Linux ]; then echo "refused: Linux only" >&2; exit 2; fi
if [ "$(id -u)" = 0 ]; then echo "refused: run as the unprivileged runner user (sudo is used inside)" >&2; exit 2; fi
if [ "${GITHUB_ACTIONS:-}" != true ] && [ "${WF_ALLOW_PRIVILEGED_STAGING:-}" != 1 ]; then
  echo "refused: for the ephemeral CI runner only (GITHUB_ACTIONS=true, or WF_ALLOW_PRIVILEGED_STAGING=1 in a disposable container)" >&2
  exit 2
fi
[ -n "$SEMGREP_V" ] && [ -n "$BL_V" ] && [ -n "$BL_SHA_X64" ] || { echo "refused: a pin could not be read from the workflows" >&2; exit 2; }
sudo -n true
case "$(uname -m)" in x86_64) NA=x64; BA=x64;; aarch64) NA=arm64; BA=arm64;; *) echo "unsupported architecture" >&2; exit 2;; esac

W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
cd "$W"
get() { curl -fsSL --retry 4 --retry-all-errors --retry-delay 5 -o "$2" "$1"; }

# Node.js (replaces any node in /usr/local: the gate must run the pinned one)
get "https://nodejs.org/dist/v$NODE_V/node-v$NODE_V-linux-$NA.tar.xz" "node-v$NODE_V-linux-$NA.tar.xz"
get "https://nodejs.org/dist/v$NODE_V/SHASUMS256.txt" SHASUMS256.txt
grep " node-v$NODE_V-linux-$NA.tar.xz\$" SHASUMS256.txt | sha256sum -c -
sudo tar -xJf "node-v$NODE_V-linux-$NA.tar.xz" -C /usr/local --strip-components=1 --no-same-owner
# pnpm
sudo env PATH=/usr/local/bin:/usr/bin:/bin /usr/local/bin/npm install -g --no-fund --no-audit "pnpm@$PNPM_V" >/dev/null
# Semgrep, in its own root-owned virtualenv under /usr/local/lib (never /opt: group-writable with an ACL on this runner)
UV=$(command -v uv)
sudo "$UV" venv --quiet --python /usr/bin/python3 /usr/local/lib/wf-semgrep
sudo "$UV" pip install --quiet --python /usr/local/lib/wf-semgrep/bin/python "semgrep==$SEMGREP_V"
sudo ln -sf /usr/local/lib/wf-semgrep/bin/semgrep /usr/local/bin/semgrep
# betterleaks
B="betterleaks_${BL_V}_linux_${BA}.tar.gz"
get "https://github.com/betterleaks/betterleaks/releases/download/v$BL_V/$B" "$B"
if [ "$BA" = x64 ]; then
  echo "$BL_SHA_X64  $B" | sha256sum -c -
else
  get "https://github.com/betterleaks/betterleaks/releases/download/v$BL_V/checksums.txt" checksums.txt
  grep " $B\$" checksums.txt | sha256sum -c -
fi
tar -xzf "$B" betterleaks
sudo install -m 0755 -o root -g root betterleaks /usr/local/bin/betterleaks
sudo chmod -R go-w /usr/local/lib/wf-semgrep /usr/local/lib/node_modules

# What a host gate attempt will resolve, under its exact PATH and an empty HOME
for t in node pnpm semgrep betterleaks git; do
  printf '%-12s %-36s ' "$t" "$(env -i PATH=/usr/local/bin:/usr/bin:/bin sh -c 'command -v "$1"' sh "$t")"
  v=$(env -i PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 HOME="$W" "$t" --version 2>&1)   # a tool that fails fails the step
  printf '%s\n' "$v" | grep -m1 . || echo "(no version output)"
done
