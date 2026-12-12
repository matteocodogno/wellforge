#!/usr/bin/env bash
# CI-only environment guard for the forgesched scenarios job (WF-009 environment remediation round 5; specs/20261211-headless-runner/decisions.md).
#
# Why: GitHub's Azure runners answer the cloud metadata service (IMDS) on 169.254.169.254:80. A container on a NAT bridge reaches it, so
# WF-008A's `unrestricted` preflight (DENYLIST_TARGETS, container.py) correctly refuses the s13 workload with `unrestricted_unsafe_host`.
# That is the product working as designed. This script makes the ephemeral runner's container network look like the network the product
# assumes, WITHOUT touching the product, its denylist or its negotiation.
#
#   probe   TCP connect ONLY, from a throwaway container on a user-defined bridge. No HTTP request is ever sent and nothing is read:
#           the connection is closed as soon as it is established. Prints `IMDS_PROBE <label>: REACHABLE|UNREACHABLE (<detail>)` and,
#           when $GITHUB_OUTPUT is set, `reachable=true|false`.
#   block   an iptables rule in the DOCKER-USER chain: forwarded traffic (container traffic; never the host's own) to 169.254.169.254 is
#           rejected, TCP with a reset. Uses sudo. Only ever run on the ephemeral CI runner (it refuses outside GitHub Actions).
#   verify  re-probes from a container on a user-defined bridge and FAILS unless the endpoint is UNREACHABLE; prints the rule counters.
#
# Usage: ci-imds-guard.sh probe [label] | block | verify
set -eu

TARGET_IP=169.254.169.254
TARGET_PORT=80
# the worker image's own base (adapters/worker-image/Dockerfile), digest-pinned: it is pulled for the scenarios anyway and has bash
IMAGE="python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
TIMEOUT_S=5

emit_output() { if [ -n "${GITHUB_OUTPUT:-}" ]; then echo "$1" >>"$GITHUB_OUTPUT"; fi; }

# prints "<REACHABLE|UNREACHABLE> <detail>" and nothing else on stdout
probe_once() {
  net="wf-imds-probe-$$-$RANDOM"
  docker network create --driver bridge "$net" >/dev/null
  out=$(docker run --rm --network "$net" --cap-drop ALL --security-opt no-new-privileges --pids-limit 32 "$IMAGE" \
          bash -c 'timeout "$1" bash -c "exec 3</dev/tcp/$2/$3" 2>&1; echo "rc=$?"' _ "$TIMEOUT_S" "$TARGET_IP" "$TARGET_PORT" 2>&1 || true)
  docker network rm "$net" >/dev/null 2>&1 || true
  rc=$(printf '%s\n' "$out" | sed -n 's/^rc=\([0-9]*\)$/\1/p' | tail -1)
  detail=$(printf '%s' "$out" | tr '\n' ' ' | cut -c1-200)
  if [ "$rc" = "0" ]; then
    echo "REACHABLE connect-succeeded"          # TCP handshake completed; the socket is closed without a byte sent
  elif [ -z "$rc" ]; then
    echo "UNREACHABLE probe-container-did-not-report (${detail})"   # not proof of reachability: reported, never silently a pass
  elif [ "$rc" = "124" ]; then
    echo "UNREACHABLE timeout-${TIMEOUT_S}s"
  else
    echo "UNREACHABLE ${detail}"
  fi
}

cmd=${1:-}
case "$cmd" in
  probe)
    label=${2:-probe}
    docker pull -q "$IMAGE" >/dev/null
    res=$(probe_once)
    echo "IMDS_PROBE ${label}: ${res%% *} (${res#* })"
    case "$res" in
      REACHABLE*) emit_output "reachable=true" ;;
      *) emit_output "reachable=false" ;;
    esac
    ;;
  block)
    if [ "${GITHUB_ACTIONS:-}" != "true" ]; then
      echo "refusing: this edits the host firewall and runs only on the ephemeral GitHub Actions runner" >&2
      exit 2
    fi
    sudo iptables -N DOCKER-USER 2>/dev/null || true
    # idempotent: -C checks, -I inserts at the top so Docker's own accept rule below never wins
    sudo iptables -C DOCKER-USER -d "$TARGET_IP/32" -p tcp -j REJECT --reject-with tcp-reset 2>/dev/null \
      || sudo iptables -I DOCKER-USER 1 -d "$TARGET_IP/32" -p tcp -j REJECT --reject-with tcp-reset
    sudo iptables -C DOCKER-USER -d "$TARGET_IP/32" -j REJECT 2>/dev/null \
      || sudo iptables -I DOCKER-USER 2 -d "$TARGET_IP/32" -j REJECT
    echo "--- DOCKER-USER after block"
    sudo iptables -S DOCKER-USER
    ;;
  verify)
    docker pull -q "$IMAGE" >/dev/null
    res=$(probe_once)
    echo "IMDS_PROBE after-block (from a container on a user-defined bridge): ${res%% *} (${res#* })"
    echo "--- DOCKER-USER counters (packets rejected for the probe above)"
    sudo iptables -L DOCKER-USER -v -n -x
    case "$res" in
      UNREACHABLE*) echo "IMDS block effective from the container network: UNREACHABLE" ;;
      *) echo "ERROR: the metadata endpoint is still reachable from a container after the block" >&2; exit 1 ;;
    esac
    ;;
  *)
    echo "usage: $0 probe [label] | block | verify" >&2
    exit 64
    ;;
esac
