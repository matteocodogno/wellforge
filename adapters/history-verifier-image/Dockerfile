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
# Pins: the base by digest; ca-certificates and git at the versions supplied in WF_PACKAGES (resolved by the publication
# workflow against the pinned base's sources, as for every WellForge image, and recorded in the provenance); betterleaks
# v1.9.0 (the security floor's scanner) as the release archive checked against its recorded sha256 for the build
# architecture; the native gate runtime closure (the plugin's forge-state, policies and scanner configuration, with which
# the verifier computes the delegated assessment); verify.py checked against its sha256 (a changed verifier is a changed
# Dockerfile, hence a changed definition). Contract: numeric non-root user 10001 (WF-008A provisions an attempt's workspace
# for that uid), no VOLUME, no ENTRYPOINT/CMD (the runner sets the command).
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

COPY --chmod=0444 --chown=0:0 verify.py /opt/wellforge/verify.py

RUN set -eux; \
    echo "d93884625febdf02ac96a6058a7c5473b44352fd2e61f9dbf08f365f0d858118  /opt/wellforge/verify.py" | sha256sum -c -

USER 10001:10001
