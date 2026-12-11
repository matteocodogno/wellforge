# WellForge worker image WITH the Claude Code harness (WF-008C US-6 / AC-6.1; plan.md section 12).
#
# PREPARED, NOT BUILT. Building, publishing and running this image belong to the separately authorized real-harness window
# (WF-008C T10). Like `adapters/worker-image`, it is built ONLY by provisioning (an administrator, WF-008B or a CI job), never
# on the run path; WellForge verifies it (`forgeworker/images.py`) and never builds, pulls or executes it.
#
#   docker build --build-arg WF_DOCKERFILE_SHA256=<sha256 of this file> --build-arg WF_BASE_IMAGE_DIGEST=<digest below> \
#     --build-arg WF_PACKAGES=ca-certificates=<ver>,git=<ver>,nodejs=<ver>,npm=<ver> \
#     --build-arg WF_HARNESS_TARBALL_SHA512=<sha512 of the npm tarball, hex> --build-arg WF_HARNESS_VERSION=<exact version> \
#     --build-arg WF_BUILD_TIME=<RFC 3339> --build-arg WF_BUILDER_NODE_ID=<node uuid> -t <name> adapters/worker-image-claude
#
# Contract: the worker image's contract (non-root numeric user 10001, no VOLUME, no credentials or credential configuration,
# no ENTRYPOINT/CMD, the bootstrap root-owned and read-only), plus the harness at an EXACT version whose npm tarball digest is
# checked before it is installed. No credential is baked in: the API credential arrives as a grant on the bootstrap's stdin,
# and the network is `controlled-egress` with the `claude-code-anthropic` profile (api.anthropic.com only).
# Base: the same digest-pinned Debian base as the worker image; Node.js and npm come from Debian at pinned versions, so no
# second base image and no third-party apt source are needed.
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
      org.wellforge.harness-version="${WF_HARNESS_VERSION}" \
      org.wellforge.harness-tarball-sha512="${WF_HARNESS_TARBALL_SHA512}"

# Exactly these package names, each at a pinned version; the harness at an exact version whose tarball digest must match.
RUN set -eux; \
    for p in ca-certificates git nodejs npm; do \
      case ",${WF_PACKAGES}," in *",${p}="*) ;; *) echo "WF_PACKAGES has no pin for ${p}" >&2; exit 1 ;; esac; \
    done; \
    case "${WF_HARNESS_VERSION}" in ''|*[!0-9.]*) echo "WF_HARNESS_VERSION must be an exact version" >&2; exit 1 ;; esac; \
    case "${WF_HARNESS_TARBALL_SHA512}" in ????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????) ;; *) echo "WF_HARNESS_TARBALL_SHA512 must be 128 hex" >&2; exit 1 ;; esac; \
    apt-get update; \
    apt-get install -y --no-install-recommends $(echo "${WF_PACKAGES}" | tr ',' ' '); \
    rm -rf /var/lib/apt/lists/*; \
    cd /tmp; \
    npm pack --ignore-scripts "@anthropic-ai/claude-code@${WF_HARNESS_VERSION}"; \
    echo "${WF_HARNESS_TARBALL_SHA512}  anthropic-ai-claude-code-${WF_HARNESS_VERSION}.tgz" | sha512sum -c -; \
    npm install -g --ignore-scripts --no-audit --no-fund "./anthropic-ai-claude-code-${WF_HARNESS_VERSION}.tgz"; \
    rm -f "/tmp/anthropic-ai-claude-code-${WF_HARNESS_VERSION}.tgz"; \
    npm cache clean --force; \
    rm -rf /root/.npm; \
    groupadd --gid 10001 worker; \
    useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin worker; \
    install -d -m 0755 -o 0 -g 0 /opt/wellforge

COPY --chmod=0444 --chown=0:0 bootstrap.py /opt/wellforge/bootstrap.py

USER 10001:10001
