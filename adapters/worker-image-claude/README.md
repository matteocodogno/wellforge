# worker-image-claude (WF-008C, prepared, not built)

The worker image for the real-harness acceptance run of WF-008C (spec `specs/20261211-controlled-egress/spec.md`, US-6).
It is the `adapters/worker-image` contract plus the Claude Code harness at an exact version whose npm tarball digest
is checked before installation.

Nothing here has been built, published or run. That is the separately authorized window T10, which also:
- pins `WF_HARNESS_VERSION` and `WF_HARNESS_TARBALL_SHA512` and records them;
- checks that the harness honours `HTTPS_PROXY` with a hostname CONNECT, and that its startup needs no host outside
  the `claude-code-anthropic` profile (run with `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `DISABLE_AUTOUPDATER=1`);
- delivers the API credential as a grant on the bootstrap's stdin, never baked into the image;
- proves, with the same image, that a connection outside the profile fails, then terminates and cleans up.

`bootstrap.py` is the same file as `adapters/worker-image/bootstrap.py`; the build context needs its own copy, and
the WF-008C suites pin the two to each other.
