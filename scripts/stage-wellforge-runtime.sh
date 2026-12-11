#!/usr/bin/env bash
# CI ONLY: stage the WellForge runtime the forgesched scenarios execute into protected, root-owned installation paths
# (WF-009 CI environment-provisioning remediation, specs/20261211-headless-runner).
#
#   /usr/lib/wf-node-python   the node's interpreter (a copy of the uv-managed CPython 3.13, with a pinned pyyaml in its site-packages)
#   /usr/lib/wellforge        the runtime: wellforge-plugin (WITHOUT its tests), adapters/runtime, adapters/worker-image
#   /etc/wellforge/product_uuid   the Linux host identity WF-008A binds the node to (root-owned, from DMI)
#
# WHY: WF-008A's first-stage path rule judges EVERY ancestor of the script it runs, of the interpreter and of every sys.path entry
# (root- or euid-owned, not group/other-writable, no ACL). A checkout under /home/runner/work fails it at /home (an ACL on the
# runner image); /opt is group-writable with an ACL there. Neither is changed. The runtime is COPIED to a chain that is root-owned
# all the way up (/, /usr, /usr/lib), and the scenarios are pointed at the copy with WF_RUNTIME_ROOT / WF_NODE_PYTHON. The writable
# parts (the tests, the rigs, the workspaces, the state dirs) stay in the checkout and in temp dirs.
#
# Privilege: `sudo` is used for the copy, the chown and the ACL strip ON THE COPY ONLY, nothing else on the machine is touched
# (no permission or ACL of /home, /opt, /tmp or any shared directory is changed). The scheduler and the scenarios keep running as
# the unprivileged runner user: this script refuses to run as root. It also refuses to run anywhere but an ephemeral CI runner
# (GITHUB_ACTIONS=true) unless WF_ALLOW_PRIVILEGED_STAGING=1 is set explicitly (a disposable test VM or container): it replaces
# /usr/lib/wellforge and /usr/lib/wf-node-python.
#
# Verification is a separate step that must run after this one: scripts/check-interpreter-closure.py (the whole installation).
set -euo pipefail

NODE_PY_DST=/usr/lib/wf-node-python
RT_DST=/usr/lib/wellforge
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

if [ "$(uname -s)" != Linux ]; then echo "refused: Linux only" >&2; exit 2; fi
if [ "$(id -u)" = 0 ]; then echo "refused: run as the unprivileged runner user (sudo is used inside); the scheduler never runs as root" >&2; exit 2; fi
if [ "${GITHUB_ACTIONS:-}" != true ] && [ "${WF_ALLOW_PRIVILEGED_STAGING:-}" != 1 ]; then
  echo "refused: privileged staging is for the ephemeral CI runner only (GITHUB_ACTIONS=true, or WF_ALLOW_PRIVILEGED_STAGING=1 on a disposable machine)" >&2
  exit 2
fi
sudo -n true

# 1. the interpreter: the uv-managed CPython 3.13 (the SQLite the store floor needs), copied whole, plus the one third-party module
#    the scheduler side imports (pyyaml: spec frontmatter, native-gate.py record-review) in the COPY's own site-packages - pinned,
#    wheels only (nothing is built or executed on install). WF-008A's processes run `-I -S` and never see site-packages; the
#    scheduler, its clients and the gate processes run `-I` and import pyyaml from this root-owned tree, not from a virtualenv.
uv python install --managed-python 3.13
src=$(dirname "$(dirname "$(readlink -f "$(uv python find --managed-python 3.13)")")")
yamltmp=$(mktemp -d)
stage=$(mktemp -d)
trap 'rm -rf "$yamltmp" "$stage"' EXIT
uv pip install --quiet --python "$src/bin/python3.13" --target "$yamltmp" --only-binary :all: --no-cache "pyyaml==6.0.3"
sudo rm -rf "$NODE_PY_DST"
sudo cp -a "$src" "$NODE_PY_DST"
sudo install -d -m 0755 "$NODE_PY_DST/lib/python3.13/site-packages"
sudo cp -a "$yamltmp"/. "$NODE_PY_DST/lib/python3.13/site-packages"/
sudo chown -R root:root "$NODE_PY_DST"
sudo chmod -R go-w "$NODE_PY_DST"
# the copy may inherit default ACLs from its parent: strip them from the copied tree only (never from a shared directory)
sudo setfacl -b -R "$NODE_PY_DST"
sudo "$NODE_PY_DST/bin/python3.13" -I -m compileall -q "$NODE_PY_DST/lib/python3.13/site-packages"
sudo chown -R root:root "$NODE_PY_DST"
sudo chmod -R go-w,a+rX "$NODE_PY_DST"
sudo setfacl -b -R "$NODE_PY_DST"

# 2. the runtime: a filtered copy made as the runner user (no tests, no bytecode caches from the checkout), then installed root-owned
tar -C "$ROOT" -cf - --exclude='__pycache__' --exclude='*.pyc' --exclude='wellforge-plugin/scripts/tests' \
  wellforge-plugin adapters/runtime adapters/worker-image | tar -C "$stage" -xf -
sudo rm -rf "$RT_DST"
sudo install -d -m 0755 -o root -g root "$RT_DST"
sudo cp -a "$stage"/. "$RT_DST"/
sudo chown -R root:root "$RT_DST"
# readable and traversable by the unprivileged scheduler (the temp dir the copy came from is 0700, and `cp -a .` carried that over)
sudo chmod -R go-w,u-s,g-s,a+rX "$RT_DST"
sudo setfacl -b -R "$RT_DST"
# bytecode compiled by root with the node's own interpreter, so the scheduler (an unprivileged user that can write nothing here)
# does not recompile the runtime in every process, and no unprivileged process ever writes a __pycache__ into the installation
sudo "$NODE_PY_DST/bin/python3.13" -I -m compileall -q "$RT_DST"
sudo chown -R root:root "$RT_DST"
sudo chmod -R go-w,a+rX "$RT_DST"
sudo setfacl -b -R "$RT_DST"

# 3. the Linux host identity (a root-owned copy of DMI product_uuid; a runner without DMI access gets a random one)
sudo install -d -m 0755 -o root -g root /etc/wellforge
if [ -r /sys/class/dmi/id/product_uuid ] || sudo test -r /sys/class/dmi/id/product_uuid; then
  sudo cat /sys/class/dmi/id/product_uuid | sudo tee /etc/wellforge/product_uuid >/dev/null
else
  cat /proc/sys/kernel/random/uuid | sudo tee /etc/wellforge/product_uuid >/dev/null
fi
sudo chown root:root /etc/wellforge/product_uuid
sudo chmod 0644 /etc/wellforge/product_uuid
test -s /etc/machine-id

echo "staged: interpreter $NODE_PY_DST/bin/python3.13, runtime $RT_DST"
if [ -n "${GITHUB_ENV:-}" ]; then
  echo "WF_NODE_PYTHON=$NODE_PY_DST/bin/python3.13" >> "$GITHUB_ENV"
  echo "WF_RUNTIME_ROOT=$RT_DST" >> "$GITHUB_ENV"
fi
