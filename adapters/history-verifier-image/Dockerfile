# WellForge trusted history-verifier image (WF-008C I13; specs/20261211-controlled-egress/integration.md §4.2).
#
# TRUSTED verification code, never a worker image: the runner launches it (NetworkMode none, no grants, read-only root, an
# environment built from nothing) on DATA only - one git bundle of the authorized ancestry plus the revision, and the runner's
# plan - and reads one JSON verdict from its stdout. Built ONLY by provisioning (the authorized publication workflow), never
# on the run path; verified like every WellForge image (forgeworker/images.py) and referenced by its pinned manifest digest.
#
#   docker build --platform linux/arm64 --build-arg WF_DOCKERFILE_SHA256=<sha256 of this file> \
#     --build-arg WF_BASE_IMAGE_DIGEST=<digest below> --build-arg WF_PACKAGES=ca-certificates=<ver>,git=<ver> \
#     --build-arg WF_BUILD_TIME=<RFC 3339> --build-arg WF_BUILDER_NODE_ID=<builder id> -t <name> adapters/history-verifier-image
#
# Pins: the base by digest; ca-certificates and git at versions supplied in WF_PACKAGES, resolved and installed from the fixed
# Debian snapshot below (and nothing else); betterleaks v1.9.0 (the security floor's scanner) as the release archive checked
# against its recorded sha256 for the build architecture; verify.py and betterleaks.toml checked against their sha256 (so a
# changed verifier or configuration is a changed Dockerfile, hence a changed definition). Contract: numeric non-root user
# 10001 (WF-008A provisions an attempt's workspace for that uid), no VOLUME, no ENTRYPOINT/CMD (the runner sets the command).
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
    for p in ca-certificates git; do \
      case ",${WF_PACKAGES}," in *",${p}="*) ;; *) echo "WF_PACKAGES has no pin for ${p}" >&2; exit 1 ;; esac; \
    done; \
    . /etc/os-release; \
    rm -f /etc/apt/sources.list /etc/apt/sources.list.d/*; \
    printf 'deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/20261210T000000Z %s main\ndeb [check-valid-until=no] http://snapshot.debian.org/archive/debian-security/20261210T000000Z %s-security main\n' \
      "${VERSION_CODENAME}" "${VERSION_CODENAME}" > /etc/apt/sources.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends $(echo "${WF_PACKAGES}" | tr ',' ' '); \
    rm -rf /var/lib/apt/lists/*; \
    case "$(dpkg --print-architecture)" in \
      arm64) BA=arm64; BS=1d39116e0a58dc94574715e2aa12a2dbd5062f193eee3fec011fef6ba06bd13b ;; \
      amd64) BA=x64; BS=f8b185a39ffcece2a1ca82bf3a4e7435cd81963ffd16b7a9128daf75f35f6de7 ;; \
      *) echo "unsupported architecture" >&2; exit 1 ;; \
    esac; \
    W=$(mktemp -d); \
    python3 -I -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' \
      "https://github.com/betterleaks/betterleaks/releases/download/v1.9.0/betterleaks_1.9.0_linux_${BA}.tar.gz" "$W/b.tgz"; \
    echo "${BS}  $W/b.tgz" | sha256sum -c -; \
    tar -xzf "$W/b.tgz" -C "$W" betterleaks; \
    install -m 0755 -o 0 -g 0 "$W/betterleaks" /usr/local/bin/betterleaks; \
    rm -rf "$W"; \
    groupadd --gid 10001 verifier; \
    useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin verifier; \
    install -d -m 0755 -o 0 -g 0 /opt/wellforge

COPY --chmod=0444 --chown=0:0 verify.py betterleaks.toml /opt/wellforge/

RUN set -eux; \
    echo "88aa96b911ea57f6f8408fddee8439ff84f51b4db6db6d0e4e14759fc0859813  /opt/wellforge/verify.py" | sha256sum -c -; \
    echo "15d1c27200f97b43958dc40d1d3240663f24f5610833c9e6045b7854cd52a9f4  /opt/wellforge/betterleaks.toml" | sha256sum -c -

USER 10001:10001
