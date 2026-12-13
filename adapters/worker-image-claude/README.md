# worker-image-claude (WF-008C, prepared, not built)

The worker image for the real-harness acceptance run of WF-008C (spec `specs/20261211-controlled-egress/spec.md`, US-6).
It is the `adapters/worker-image` contract plus the Claude Code harness at an exact version whose npm tarball digest
is checked before installation.

The harness is the native `@anthropic-ai/claude-code-linux-arm64` package, locked in `harness.lock.json`. It pins:
- the exact version;
- the registry's sha512 integrity;
- a closure with no dependencies and no scripts.

The npm wrapper package is not installed. Its only job is a postinstall script that copies this same binary into place,
and install scripts are excluded. The image has no Node.js and no npm.

It is built and published only by `.github/workflows/images-publish.yml`, for linux/arm64, to private GHCR. The
workflow records the platform-manifest digest, the image Id and revision-bound provenance. Before G2 (D7), the
real-harness window also checks:
- that the harness honours `HTTPS_PROXY` with a hostname CONNECT;
- that its startup needs no host outside the `claude-code-anthropic` profile (run with
  `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `DISABLE_AUTOUPDATER=1`);
- that the API credential arrives as an A1-authorized grant on the bootstrap's stdin, never baked into the image;
- that, with the same image, a connection outside the profile fails, and the run then terminates and cleans up.

`bootstrap.py` is the same file as `adapters/worker-image/bootstrap.py`; the build context needs its own copy, and
the WF-008C suites pin the two to each other.
