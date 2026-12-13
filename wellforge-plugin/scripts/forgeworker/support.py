"""Where autonomous execution is supported (WF-008B decision A19, the 2026-12-12 platform scope amendment).

One table, read by every entry point that can make a node autonomous or run it unattended: `forge-node` plan/install/
register-runtime/image/credential/proof, the root LaunchDaemon entry points (`bootstrap`, `lima-launch`), the node service,
and WF-008A's trusted-invocation check (`node.check_invocation`, which every library, CLI and scheduler path calls before it
reaches an autonomous node's state). Trusted development is not affected: it never consults this table.

Linux is the supported autonomous target. Native macOS autonomous deployment is DEFERRED, not passed: on the real host the
Virtualization.framework VM service is spawned by launchd outside the verified privilege drop and carries the directory
groups every local account has (12, 61, 100, 701), so the required identity boundary does not hold (decisions A19,
evidence "macOS real host, 2026-12-12"). Re-enabling it is a code change with its own acceptance evidence, never a flag,
variable or configuration key; the suite exercises the deferred paths by patching `AUTONOMOUS_PLATFORMS` in-process.
"""
from __future__ import annotations

import sys

AUTONOMOUS_PLATFORMS = ("linux",)
DEFERRED = {
    "darwin": ("native macOS autonomous deployment is deferred (decision A19): the Virtualization.framework VM service "
               "runs outside the verified identity boundary"),
}
ACTION = ("deploy the autonomous node on Linux; macOS remains supported for trusted development. An existing macOS "
          "install keeps its services disabled; `forge-node uninstall` removes it")


def host_platform():
    return "linux" if sys.platform.startswith("linux") else sys.platform


def autonomous_refusal(platform=None):
    """None when autonomous execution is supported on `platform` (default: this host); else {"reason", "message", "action"}."""
    plat = host_platform() if platform is None else ("linux" if str(platform).startswith("linux") else platform)
    if plat in AUTONOMOUS_PLATFORMS:
        return None
    if plat in DEFERRED:
        return {"reason": "autonomous_deferred", "platform": plat, "message": DEFERRED[plat], "action": ACTION}
    return {"reason": "autonomous_unsupported", "platform": plat,
            "message": "autonomous execution is not supported on platform %r" % (plat,), "action": ACTION}
