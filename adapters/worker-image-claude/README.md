# worker-image-claude (WF-008C, derived on the node, never published)

The worker image for the Claude Code `api-key-container` mode and the real-harness acceptance run of WF-008C (spec
`specs/20261211-controlled-egress/spec.md`, US-6; integration.md §7.6-§7.7).

> **Never published, pulled, saved or exported (operator decision 2026-12-13).** Published images stay
> harness-independent, and the Claude Code binary is never redistributed:
> - `adapters/images/publish.py` refuses any context that carries `harness.lock.json` or a harness label;
> - `forge-node image pull|adopt --kind worker-claude` is refused (`not_published`);
> - `forge-node image derive-harness` makes no push, save, export, load, commit, tag or pull request.

## How it is made

`sudo forge-node image derive-harness --harness claude-code` (docs/NODE-DEPLOYMENT.md, "The harness image") derives it
on the node from the exact published worker (`adapters/worker-image-gate`, `wellforge-wf008c-worker`, pinned by its
platform-manifest digest):

1. as root, outside any container: the official release's `manifest.json`, its detached signature and the public key
   are downloaded from `https://downloads.claude.ai`; the key must be exactly the pinned Anthropic signing key, gpgv
   must accept the signature, the manifest's sha256 and `linux-arm64` entry must equal the pin; then the binary is
   downloaded and its sha256 checked;
2. as the service identity: the published worker is re-verified, and this `Dockerfile` is built through the node's
   daemon with a context of exactly the Dockerfile and the verified binary; the result's layers, labels and environment
   are checked, its protected provenance record is written and WF-008A verifies it.

The binary is installed unmodified at `/usr/local/bin/claude`, root-owned 0755. `DISABLE_AUTOUPDATER=1` stops the
background update check and `DISABLE_UPDATES=1` blocks every update path, including `claude update` and `claude install`,
as the Claude Code setup documentation recommends when you distribute Claude Code through your own channels. The build
has no RUN step. The image keeps the published worker's contract: user 10001, no VOLUME, no credentials, no
ENTRYPOINT/CMD, the bootstrap and the I13-P1 gate runtime closure (inherited; this context has no copy of either).

## The pin

- `definition.json` `harness` is what the node enforces: name `claude-code`, version `2.1.334`, platform
  `linux-arm64`, the binary's sha256 and size, the signed manifest's sha256, and the signing-key fingerprint
  `31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE`. Its `base_image`/`base_image_digest` are the published worker's
  repository and platform-manifest digest, set when the worker is pinned (null until then: the command refuses).
- `harness.lock.json` records the same release with its sources: the official URLs (key, manifest, signature, binary),
  where the fingerprint is published, the update controls, and the npm package `@anthropic-ai/claude-code-linux-arm64`
  as a cross-reference only (its binary is byte-identical; npm is never used to install). The suites pin the two files
  to each other.

## Before G2 (D7)

The real-harness window also checks:
- that the harness honours `HTTPS_PROXY` with a hostname CONNECT;
- that its startup needs no host outside the `claude-code-anthropic` profile (run with
  `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`);
- that the API credential arrives as an A1-authorized grant on the bootstrap's stdin, never baked into the image;
- that, with the same image, a connection outside the profile fails, and the run then terminates and cleans up.
