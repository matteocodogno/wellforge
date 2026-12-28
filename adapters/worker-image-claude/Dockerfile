# WellForge worker image WITH the Claude Code harness (WF-008C US-6 / AC-6.1; integration.md §7.6-§7.7).
#
# NEVER published, pulled, saved or exported: the Claude Code binary is not redistributed. This image is DERIVED ON THE NODE
# from the exact published worker (adapters/worker-image-gate, pinned by its platform-manifest digest) by
#
#   forge-node image derive-harness --harness claude-code        (root; integration.md §7.7)
#
# which, as root and outside any container, downloads the official release's manifest.json, its detached signature and
# the linux-arm64 binary, verifies the signature against the pinned Anthropic signing-key fingerprint (gpg, throwaway
# GNUPGHOME), the manifest sha256 and the binary sha256 against definition.json `harness` (harness.lock.json), and only then
# builds THIS file through the node's own Engine API, as the service identity, with a context of exactly this Dockerfile
# and the verified binary. The build has no RUN step: nothing executes in the image while it is built.
#
# Contract: everything of the published worker (non-root numeric user 10001, no VOLUME, no credentials, no ENTRYPOINT/CMD,
# the bootstrap, the I13-P1 gate runtime closure), plus the unmodified binary at /usr/local/bin/claude, root-owned 0755
# (its mode and owner are set in the build context; classic COPY keeps the mode and makes root the owner), plus updates
# disabled: DISABLE_AUTOUPDATER stops the background check and DISABLE_UPDATES blocks every update path, `claude update`
# and `claude install` included (Claude Code setup docs, "Disable auto-updates"). The provenance labels below replace the
# published worker's own and add the harness pin; the node writes the matching protected record for the derived Id.
ARG WF_BASE_REF
FROM ${WF_BASE_REF}

ARG WF_DOCKERFILE_SHA256
ARG WF_BASE_IMAGE_DIGEST
ARG WF_PACKAGES
ARG WF_BUILD_TIME
ARG WF_BUILDER_NODE_ID
ARG WF_GATE_RUNTIME_SHA256
ARG WF_HARNESS_NAME
ARG WF_HARNESS_VERSION
ARG WF_HARNESS_BINARY_SHA256
ARG WF_HARNESS_MANIFEST_SHA256
ARG WF_HARNESS_SIGNING_FINGERPRINT

LABEL org.wellforge.provenance.dockerfile-sha256="${WF_DOCKERFILE_SHA256}" \
      org.wellforge.provenance.base-image-digest="${WF_BASE_IMAGE_DIGEST}" \
      org.wellforge.provenance.packages="${WF_PACKAGES}" \
      org.wellforge.provenance.build-time="${WF_BUILD_TIME}" \
      org.wellforge.provenance.builder-node-id="${WF_BUILDER_NODE_ID}" \
      org.wellforge.provenance.gate-runtime-sha256="${WF_GATE_RUNTIME_SHA256}" \
      org.wellforge.provenance.harness-name="${WF_HARNESS_NAME}" \
      org.wellforge.provenance.harness-version="${WF_HARNESS_VERSION}" \
      org.wellforge.provenance.harness-binary-sha256="${WF_HARNESS_BINARY_SHA256}" \
      org.wellforge.provenance.harness-manifest-sha256="${WF_HARNESS_MANIFEST_SHA256}" \
      org.wellforge.provenance.harness-signing-fingerprint="${WF_HARNESS_SIGNING_FINGERPRINT}" \
      org.wellforge.harness="claude-code"

ENV DISABLE_AUTOUPDATER=1 \
    DISABLE_UPDATES=1

COPY claude /usr/local/bin/claude

USER 10001:10001
