# WellForge controlled-egress enforcement image (WF-008C, plan.md section 1; review finding 1).
#
# The relay and the forwarder are TRUSTED enforcement code. They never run on the worker image: a worker image carries
# untrusted dependencies (npm, pip, ...) whose build-time scripts could replace the standard library or the resolver
# configuration that the relay relies on. This image is a separate, digest-pinned, provenance-verified image
# (`forgeworker/images.py`, exactly as the worker image), built ONLY by provisioning (an administrator, WF-008B or a CI job),
# never on the run path. It holds the base Python and nothing else: the relay source is shipped as data by the control plane.
#
#   docker build --build-arg WF_DOCKERFILE_SHA256=<sha256 of this file> --build-arg WF_BASE_IMAGE_DIGEST=<digest below> \
#     --build-arg WF_PACKAGES=ca-certificates=<ver> --build-arg WF_BUILD_TIME=<RFC 3339> \
#     --build-arg WF_BUILDER_NODE_ID=<node uuid> -t <name> adapters/egress-image
#
# Contract: numeric non-root user 10002 (not the worker's 10001), no VOLUME, no ENTRYPOINT/CMD, no package beyond the pin.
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

RUN set -eux; \
    case ",${WF_PACKAGES}," in *",ca-certificates="*) ;; *) echo "WF_PACKAGES has no pin for ca-certificates" >&2; exit 1 ;; esac; \
    apt-get update; \
    apt-get install -y --no-install-recommends $(echo "${WF_PACKAGES}" | tr ',' ' '); \
    rm -rf /var/lib/apt/lists/*; \
    groupadd --gid 10002 egress; \
    useradd --uid 10002 --gid 10002 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin egress

USER 10002:10002
