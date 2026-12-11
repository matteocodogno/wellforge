"""forgenode - WF-008B autonomous deployment (specs/20261211-autonomous-deployment). Standard library only.

Turns a macOS (Apple silicon) or Linux host into a protected WellForge execution node: the pinned release bundle,
the privileged installer, the service identity, the service definitions, the credential bootstrap and Vault, the
service entrypoint and the deployment doctor. WF-008A (`forgeworker`) checks a node and refuses; this package creates
what those checks require and never weakens them.

Modules are imported explicitly by their callers (no eager imports here): the macOS bootstrap runs as root and must load
as little as possible.
"""
from .errors import CODES, NodeError

API_VERSION = "0.1"

__all__ = ["API_VERSION", "CODES", "NodeError"]
