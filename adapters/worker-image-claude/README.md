# worker-image-claude (WF-008C, prepared, not built)

> **Not published (integration.md §7.6, operator decision 2026-12-13).** No explicit right to redistribute the Claude Code
> binary was found, so this image is never pushed to any registry, publicly or privately:
> - `adapters/images/publish.py` refuses any context that carries `harness.lock.json` or a harness label;
> - `forge-node image pull|adopt --kind worker-claude` is refused (`not_published`).
>
> The published worker is `adapters/worker-image-gate` (`wellforge-wf008c-worker`): the worker contract plus the I13-P1
> gate runtime, with no harness. For G2, this image's provisioning is the **proposed node-local official-install
> derivation** of §7.6, which needs operator approval before G2 and is not needed for G1:
> - `FROM <published worker>@<platform digest>`, built on the node and in CI at provisioning;
> - it installs the pinned Claude Code release from Anthropic's official distribution, with the release manifest's
>   signature verified against the pinned Anthropic key, unmodified and run as published.
>
> The Dockerfile below is unchanged and still describes the earlier GHCR plan; its harness install is kept as is until that
> derivation is approved.

The worker image for the real-harness acceptance run of WF-008C (spec `specs/20261211-controlled-egress/spec.md`, US-6).
It is the `adapters/worker-image` contract plus the Claude Code harness at an exact version whose npm tarball digest
is checked before installation.

The harness is the native `@anthropic-ai/claude-code-linux-arm64` package, locked in `harness.lock.json`. It pins:
- the exact version;
- the registry's sha512 integrity;
- a closure with no dependencies and no scripts.

The npm wrapper package is not installed. Its only job is a postinstall script that copies this same binary into place,
and install scripts are excluded. The image has no Node.js and no npm.

It is never published (see the note above). Before G2 (D7), the real-harness window also checks:
- that the harness honours `HTTPS_PROXY` with a hostname CONNECT;
- that its startup needs no host outside the `claude-code-anthropic` profile (run with
  `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `DISABLE_AUTOUPDATER=1`);
- that the API credential arrives as an A1-authorized grant on the bootstrap's stdin, never baked into the image;
- that, with the same image, a connection outside the profile fails, and the run then terminates and cleans up.

`bootstrap.py` is the same file as `adapters/worker-image/bootstrap.py`; the build context needs its own copy, and
the WF-008C suites pin the two to each other.
