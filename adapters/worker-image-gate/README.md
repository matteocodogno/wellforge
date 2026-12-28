# worker-image-gate (WF-008C, the published worker)

The worker image WellForge publishes, as `ghcr.io/<owner>/wellforge-wf008c-worker` (private GHCR, linux/arm64, pinned by
platform-manifest digest). It is:
- the `adapters/worker-image` contract: user 10001, no VOLUME, no credentials, no ENTRYPOINT/CMD, the bootstrap root-owned
  and read-only;
- plus the pinned native gate runtime closure of amendment I13-P1, read-only under `/opt/wellforge/gate`: the same
  `adapters/images/gate-check.py`, the staged closure, `WF_GATE_RUNTIME_SHA256` (also the
  `org.wellforge.provenance.gate-runtime-sha256` label) and the offline, hash-pinned PyYAML wheel.

It carries **no harness**. The Claude Code binary is never published (integration.md §7.6). The harness image
(`adapters/worker-image-claude`) is a node-local derivation of this one, built at provisioning; it is never pulled from a
registry.

It is built only by `.github/workflows/images-publish.yml` through `adapters/images/publish.py`, from a staged context.
`adapters/images/publish.py` stages `gate/`, `gate-runtime.manifest.json` and `gate-check.py` next to this directory's files.
`forge-node image pull --kind worker` verifies it against `definition.json`, including its publication pin's
`gate_runtime_sha256`.

`adapters/worker-image` stays WF-008B's locally built worker, for every architecture, without the closure. This image is
linux/arm64 only, because the closure pins the arm64 interpreter and wheel.

`bootstrap.py` is the same file as `adapters/worker-image/bootstrap.py`. The build context needs its own copy, and the
WF-008C suites pin the copies to each other.
