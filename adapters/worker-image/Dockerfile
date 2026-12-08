# WellForge worker reference image (WF-008, plan.md section 6.1; AC-5.3).
#
# Built ONLY by provisioning (an administrator, WF-008B or a CI job), never on the run path: WellForge verifies the result
# (`forgeworker/images.py`) and never builds, pulls or executes it. Provisioning resolves the package pins first and passes
# every WF_* build argument; `definition.json` carries this file's sha256 and the base digest, so a changed Dockerfile is a
# changed definition (the test suite pins that).
#
#   docker build --build-arg WF_DOCKERFILE_SHA256=<sha256 of this file> --build-arg WF_BASE_IMAGE_DIGEST=<digest below> \
#     --build-arg WF_PACKAGES=ca-certificates=<ver>,git=<ver> --build-arg WF_BUILD_TIME=<RFC 3339> \
#     --build-arg WF_BUILDER_NODE_ID=<node uuid> -t <name> adapters/worker-image
#
# Contract: non-root numeric user, no VOLUME, no credentials or credential configuration, no ENTRYPOINT/CMD of our own (the
# controller sets the command: the bootstrap, then the harness), the bootstrap root-owned and read-only.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ARG WF_DOCKERFILE_SHA256
ARG WF_BASE_IMAGE_DIGEST
ARG WF_PACKAGES
ARG WF_BUILD_TIME
ARG WF_BUILDER_NODE_ID

LABEL org.wellforge.provenance.dockerfile-sha256="${WF_DOCKERFILE_SHA256}" \
      org.wellforge.provenance.base-image-digest="${WF_BASE_IMAGE_DIGEST}" \
      org.wellforge.provenance.packages="${WF_PACKAGES}" \
      org.wellforge.provenance.build-time="${WF_BUILD_TIME}" \
      org.wellforge.provenance.builder-node-id="${WF_BUILDER_NODE_ID}"

# Exactly these package names, each at a pinned version supplied in WF_PACKAGES; the build fails otherwise.
RUN set -eux; \
    for p in ca-certificates git; do \
      case ",${WF_PACKAGES}," in *",${p}="*) ;; *) echo "WF_PACKAGES has no pin for ${p}" >&2; exit 1 ;; esac; \
    done; \
    apt-get update; \
    apt-get install -y --no-install-recommends $(echo "${WF_PACKAGES}" | tr ',' ' '); \
    rm -rf /var/lib/apt/lists/*; \
    groupadd --gid 10001 worker; \
    useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin worker; \
    install -d -m 0755 -o 0 -g 0 /opt/wellforge

COPY --chmod=0444 --chown=0:0 bootstrap.py /opt/wellforge/bootstrap.py

USER 10001:10001
