# WellForge worker image WITH the Claude Code harness (WF-008C US-6 / AC-6.1; plan.md section 12; integration.md §5.3).
#
# Built ONLY by provisioning: the GHCR publication workflow (.github/workflows/images-publish.yml, linux/arm64), never on the
# run path. WellForge verifies it (`forgeworker/images.py`) and never builds, pulls or executes it on the run path.
#
#   docker buildx build --platform linux/arm64 --build-arg WF_DOCKERFILE_SHA256=<sha256 of this file> \
#     --build-arg WF_BASE_IMAGE_DIGEST=<digest below> --build-arg WF_PACKAGES=ca-certificates=<ver>,git=<ver> \
#     --build-arg WF_HARNESS_VERSION=<harness.lock.json version> --build-arg WF_HARNESS_TARBALL_SHA512=<harness.lock.json sha512_hex> \
#     --build-arg WF_BUILD_TIME=<RFC 3339> --build-arg WF_BUILDER_NODE_ID=<builder id> adapters/worker-image-claude
#
# Contract: the worker image's contract (non-root numeric user 10001, no VOLUME, no credentials or credential configuration,
# no ENTRYPOINT/CMD, the bootstrap root-owned and read-only), plus the harness at an EXACT version, plus the pinned native
# gate runtime closure (amendment I13-P1) that a SEPARATE gate container of this image runs, network none, no grants.
# The harness is the NATIVE linux-arm64 package `@anthropic-ai/claude-code-linux-arm64` (harness.lock.json): one tarball,
# no dependencies, no install scripts, checked against the registry's sha512 integrity BEFORE it is unpacked. The npm wrapper
# package is NOT installed: its only role is a postinstall script that copies this same binary into place, and install
# scripts are excluded (integration.md §5.3; decisions.md "Harness lock"). No npm, no Node.js in the image.
# No credential is baked in: the API credential arrives as an A1-authorized grant on the bootstrap's stdin, and the network
# is `controlled-egress` with the `claude-code-anthropic` profile (api.anthropic.com only).
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ARG WF_DOCKERFILE_SHA256
ARG WF_BASE_IMAGE_DIGEST
ARG WF_PACKAGES
ARG WF_HARNESS_VERSION
ARG WF_HARNESS_TARBALL_SHA512
ARG WF_BUILD_TIME
ARG WF_BUILDER_NODE_ID

LABEL org.wellforge.provenance.dockerfile-sha256="${WF_DOCKERFILE_SHA256}" \
      org.wellforge.provenance.base-image-digest="${WF_BASE_IMAGE_DIGEST}" \
      org.wellforge.provenance.packages="${WF_PACKAGES}" \
      org.wellforge.provenance.build-time="${WF_BUILD_TIME}" \
      org.wellforge.provenance.builder-node-id="${WF_BUILDER_NODE_ID}" \
      org.wellforge.harness="claude-code" \
      org.wellforge.harness-package="@anthropic-ai/claude-code-linux-arm64" \
      org.wellforge.harness-version="${WF_HARNESS_VERSION}" \
      org.wellforge.harness-tarball-sha512="${WF_HARNESS_TARBALL_SHA512}"

# Exactly these package names at pinned versions; the native harness tarball verified before it is unpacked; no scripts run.
RUN set -eux; \
    test "$(uname -m)" = aarch64; \
    for p in ca-certificates git; do \
      case ",${WF_PACKAGES}," in *",${p}="*) ;; *) echo "WF_PACKAGES has no pin for ${p}" >&2; exit 1 ;; esac; \
    done; \
    case "${WF_HARNESS_VERSION}" in ''|*[!0-9.]*) echo "WF_HARNESS_VERSION must be an exact version" >&2; exit 1 ;; esac; \
    case "${WF_HARNESS_TARBALL_SHA512}" in *[!0-9a-f]*) echo "WF_HARNESS_TARBALL_SHA512 must be lowercase hex" >&2; exit 1 ;; esac; \
    test "${#WF_HARNESS_TARBALL_SHA512}" -eq 128; \
    apt-get update; \
    apt-get install -y --no-install-recommends $(echo "${WF_PACKAGES}" | tr ',' ' '); \
    rm -rf /var/lib/apt/lists/*; \
    mkdir /tmp/h; \
    python3 -I -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' \
      "https://registry.npmjs.org/@anthropic-ai/claude-code-linux-arm64/-/claude-code-linux-arm64-${WF_HARNESS_VERSION}.tgz" /tmp/h/harness.tgz; \
    echo "${WF_HARNESS_TARBALL_SHA512}  /tmp/h/harness.tgz" | sha512sum -c -; \
    tar -xzf /tmp/h/harness.tgz -C /tmp/h --no-same-owner --no-same-permissions package/package.json package/claude; \
    python3 -I -c 'import json, sys; d = json.load(open(sys.argv[1])); assert (d["name"], d["version"]) == ("@anthropic-ai/claude-code-linux-arm64", sys.argv[2]), d; assert not d.get("scripts") and not d.get("dependencies") and not d.get("optionalDependencies"), d' \
      /tmp/h/package/package.json "${WF_HARNESS_VERSION}"; \
    install -m 0755 -o 0 -g 0 /tmp/h/package/claude /usr/local/bin/claude; \
    rm -rf /tmp/h; \
    groupadd --gid 10001 worker; \
    useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin worker; \
    install -d -m 0755 -o 0 -g 0 /opt/wellforge

# The native gate runtime closure (WF-008C amendment I13-P1; wellforge-plugin/config/gate-runtime.json): native-gate.py and every
# plugin file it loads, staged into the build context by the publication workflow (forgesched/gateruntime.py stage), under
# /opt/wellforge/gate with the plugin's own layout; PyYAML from its hash-pinned binary wheel (no dependency resolution, no
# build); the base's interpreter. gate-check.py (pinned below) recomputes the closure's digest inside the image and fails the
# build unless it equals WF_GATE_RUNTIME_SHA256, which is also the gate_runtime_sha256 provenance label that the node's
# protected provenance record and the runner's own plugin digest must match before any gate attempt is admitted.
ARG WF_GATE_RUNTIME_SHA256
LABEL org.wellforge.provenance.gate-runtime-sha256="${WF_GATE_RUNTIME_SHA256}"
COPY --chown=0:0 gate/ /opt/wellforge/gate/
COPY --chmod=0444 --chown=0:0 gate-check.py gate-runtime.manifest.json /tmp/wf-gate/
RUN set -eux; \
    echo "c29b1a3528ffa3e609e984952c635f4dc8ee247b2c672541e5a8f670e8be5835  /tmp/wf-gate/gate-check.py" | sha256sum -c -; \
    case "${WF_GATE_RUNTIME_SHA256}" in ''|*[!0-9a-f]*) echo "WF_GATE_RUNTIME_SHA256 must be lowercase hex" >&2; exit 1 ;; esac; \
    test "${#WF_GATE_RUNTIME_SHA256}" -eq 64; \
    W=$(python3 -I -c 'import json; d = json.load(open("/opt/wellforge/gate/config/gate-runtime.json"))["pyyaml_wheel"]; print(d["url"], d["name"], d["sha256"])'); \
    set -- $W; \
    python3 -I -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$1" "/tmp/wf-gate/$2"; \
    echo "$3  /tmp/wf-gate/$2" | sha256sum -c -; \
    python3 -I -m pip install --no-deps --no-index --no-cache-dir --disable-pip-version-check --no-compile "/tmp/wf-gate/$2"; \
    python3 -I /tmp/wf-gate/gate-check.py /tmp/wf-gate/gate-runtime.manifest.json "${WF_GATE_RUNTIME_SHA256}" "$3"; \
    rm -rf /tmp/wf-gate

COPY --chmod=0444 --chown=0:0 bootstrap.py /opt/wellforge/bootstrap.py

USER 10001:10001
