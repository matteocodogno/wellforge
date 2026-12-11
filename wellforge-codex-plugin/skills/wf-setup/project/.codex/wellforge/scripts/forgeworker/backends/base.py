"""The execution-backend contract (WF-008 T12; plan.md §5.5, §9.1, §12 AC-5.5, AC-9.1; ADR execution-backend-abstraction).

`LaunchSpec` is what an ADAPTER produces: data, validated here, never holding a credential value and never naming a Docker option, an
image, an environment or a mount (AC-5.5: nothing a worker, a task or an agent writes reaches the daemon as an option). `Limits` are
library-defined numbers inside the bounds of plan §9.1. `ExecutionBackend` is the only launcher; `WorkerHandle` is opaque and issued by the
backend: a handle the backend did not issue is `ownership_mismatch`, before any side effect (plan §5.5).

Standard library only.
"""
from __future__ import annotations

import abc
import dataclasses
import math
import os
import re
import secrets

from .. import policy
from ..errors import WorkerError

KiB = 1024
MiB = KiB * KiB
GiB = MiB * KiB

ARGV_MAX_ITEMS = 256
ARGV_MAX_BYTES = 32 * KiB
WORKDIR_MAX = 4096
ARTIFACTS_MAX = 64
STDIN_PROTOCOLS = ("none", "bootstrap")
_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}\Z")
_FIELDS = ("argv", "required_credential_names", "workdir", "timeout_s", "stdin_protocol", "expected_artifacts", "harness_config")
# WF-009 amendment A2: the only environment names a harness config directory may be delivered under (host backend only). They are
# NOT grants: `credentials.RESERVED_EXACT` still refuses them as grant names.
HARNESS_CONFIG_NAMES = ("CLAUDE_CONFIG_DIR", "CODEX_HOME")
HARNESS_CONFIG_PATH_MAX = 1024

# plan §9.1 bounds (inclusive): name -> (low, high)
BOUNDS = {"pids": (16, 4096), "memory": (256 * MiB, 64 * GiB), "tmp": (16 * MiB, 4 * GiB)}
CPU_LOW = 0.25


class LaunchSpecInvalid(ValueError):
    """A `LaunchSpec` or `Limits` outside the contract. `reason` is a short stable word; it is a caller error, not a worker code."""

    def __init__(self, reason, message):
        super().__init__("%s: %s" % (reason, message))
        self.reason = reason


def _bad(reason, message):
    return LaunchSpecInvalid(reason, message)


def _seq(value, reason, what):
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise _bad(reason, "%s must be a list" % what)
    return tuple(value)


def check_relative(path, reason, what):
    """A path relative to the workspace root: `.` or components of non-empty, non-`.`, non-`..` names; no NUL; bounded."""
    if not isinstance(path, str) or not path or len(path) > WORKDIR_MAX or "\0" in path or path.startswith("/"):
        raise _bad(reason, "%s must be a relative path" % what)
    if path != ".":
        if any(part in ("", ".", "..") for part in path.split("/")):
            raise _bad(reason, "%s has an empty, '.' or '..' component" % what)
    return path


@dataclasses.dataclass(frozen=True)
class LaunchSpec:
    """Adapter-produced data (plan §5.5). Validated on construction; coerced to tuples."""
    argv: tuple
    timeout_s: int
    required_credential_names: tuple = ()
    workdir: str = "."
    stdin_protocol: str = "none"
    expected_artifacts: tuple = ()
    harness_config: object = None       # A2: None, or (name in HARNESS_CONFIG_NAMES, absolute path); the host backend checks the path

    def __post_init__(self):
        argv = _seq(self.argv, "argv_count", "argv")
        if not 1 <= len(argv) <= ARGV_MAX_ITEMS:
            raise _bad("argv_count", "argv has %d items; 1-%d are allowed" % (len(argv), ARGV_MAX_ITEMS))
        for a in argv:
            if not isinstance(a, str) or not a or "\0" in a or len(a.encode("utf-8", "surrogatepass")) > ARGV_MAX_BYTES:
                raise _bad("argv_item", "every argv item is a non-empty string of at most %d bytes without NUL" % ARGV_MAX_BYTES)
        names = _seq(self.required_credential_names, "credential_name", "required_credential_names")
        for n in names:
            if not isinstance(n, str) or not _NAME.match(n):
                raise _bad("credential_name", "a credential name matches ^[A-Z][A-Z0-9_]{0,63}$")
        if len(set(names)) != len(names):
            raise _bad("credential_name", "a credential name is declared once")
        check_relative(self.workdir, "workdir", "workdir")
        if isinstance(self.timeout_s, bool) or not isinstance(self.timeout_s, int) or self.timeout_s <= 0:
            raise _bad("timeout", "timeout_s is a positive integer")
        if self.stdin_protocol not in STDIN_PROTOCOLS:
            raise _bad("stdin_protocol", "stdin_protocol is one of %s" % ", ".join(STDIN_PROTOCOLS))
        arts = _seq(self.expected_artifacts, "artifact", "expected_artifacts")
        if len(arts) > ARTIFACTS_MAX:
            raise _bad("artifact", "at most %d declared reports" % ARTIFACTS_MAX)
        from .. import handoff
        for a in arts:
            try:
                handoff.check_report_path(a)
            except WorkerError:
                raise _bad("artifact", "a declared report path is relative and uses safe characters") from None
        hc = self.harness_config
        if hc is not None:
            hc = _seq(hc, "harness_config", "harness_config")
            if len(hc) != 2 or hc[0] not in HARNESS_CONFIG_NAMES:
                raise _bad("harness_config", "harness_config is [name, path] with name one of %s" % ", ".join(HARNESS_CONFIG_NAMES))
            p = hc[1]
            if (not isinstance(p, str) or not p.startswith("/") or "\0" in p or len(p) > HARNESS_CONFIG_PATH_MAX
                    or any(part in (".", "..") for part in p.split("/"))):
                raise _bad("harness_config", "the harness config path is absolute, without '.' or '..' components or NUL, at most %d bytes"
                           % HARNESS_CONFIG_PATH_MAX)
        for name, value in (("argv", argv), ("required_credential_names", names), ("expected_artifacts", arts), ("harness_config", hc)):
            object.__setattr__(self, name, value)

    def check_budget(self, lease_budget_s):
        """`timeout_s` must not exceed the lease budget; an unknown budget refuses (fail closed)."""
        if isinstance(lease_budget_s, bool) or not isinstance(lease_budget_s, (int, float)) or not math.isfinite(lease_budget_s):
            raise _bad("lease_budget_unknown", "the lease budget is not known: nothing may be launched against an unknown lease")
        if self.timeout_s > lease_budget_s:
            raise _bad("timeout_over_lease", "timeout_s %d exceeds the lease budget %s" % (self.timeout_s, lease_budget_s))

    @classmethod
    def from_data(cls, data):
        """Strict construction from an adapter's dict: exactly the plan §5.5 fields (plus the optional A2 `harness_config`), nothing else
        (AC-5.5)."""
        if not isinstance(data, dict):
            raise _bad("not_an_object", "a LaunchSpec is an object")
        extra = sorted(set(data) - set(_FIELDS))
        if extra:
            raise _bad("unknown_field", "unknown LaunchSpec field(s): %s" % ", ".join(str(k)[:40] for k in extra))
        for need in ("argv", "timeout_s"):
            if need not in data:
                raise _bad("missing_field", "%s is required" % need)
        return cls(**data)


@dataclasses.dataclass(frozen=True)
class Limits:
    """Resource limits within plan §9.1's bounds; plain numbers, nothing else reaches the daemon."""
    pids: int = 512
    memory: int = 4 * GiB
    cpus: float = 2.0
    tmp: int = 256 * MiB

    def checked(self, host_cpus=None):
        """Return self, or raise `LaunchSpecInvalid` (`reason` = the field)."""
        for name in ("pids", "memory", "tmp"):
            v = getattr(self, name)
            lo, hi = BOUNDS[name]
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                raise _bad(name, "%s must be an integer in [%d, %d]" % (name, lo, hi))
        top = float(host_cpus if host_cpus is not None else (os.cpu_count() or 1))
        c = self.cpus
        if isinstance(c, bool) or not isinstance(c, (int, float)) or not math.isfinite(c) or not CPU_LOW <= c <= top:
            raise _bad("cpus", "cpus must be a number in [%s, %s]" % (CPU_LOW, top))
        return self


def check_launch(spec, grants, lease_budget_s, limits):
    """The checks every backend runs before any side effect: the spec is a `LaunchSpec`, it fits the lease, the limits are inside
    plan §9.1's bounds, and the resolved grants (`credentials.Prepared` or None) are declared by the spec and match its stdin
    protocol (grants are delivered by `bootstrap` only; `bootstrap` without grants has nothing to deliver). Returns the checked
    `Limits`."""
    if not isinstance(spec, LaunchSpec):
        raise _bad("not_a_spec", "launch takes a LaunchSpec")
    spec.check_budget(lease_budget_s)
    checked = (limits if limits is not None else Limits()).checked()
    names = tuple(getattr(grants, "names", ()) or ()) if grants is not None else ()
    for n in names:
        if n not in spec.required_credential_names:
            raise WorkerError("grant_not_declared", "grant %s is not among the launch's declared credential names" % n, {"grant": n})
    if (spec.stdin_protocol == "bootstrap") != bool(names):
        raise _bad("stdin_protocol", "grants travel on the bootstrap protocol, and the bootstrap protocol needs grants")
    return checked


@dataclasses.dataclass(frozen=True)
class WorkerHandle:
    """Opaque, backend-issued. `token` is 128 random bits; `label` is the node profile recorded in every record (AC-1.3)."""
    backend: str
    token: str
    run: str
    attempt: str
    label: str


@dataclasses.dataclass(frozen=True)
class ExitInfo:
    exit_code: int
    oom_killed: bool = False
    signaled: bool = False
    finished_at: object = None


@dataclasses.dataclass(frozen=True)
class CancelReport:
    """Verified termination, or the reason it is not (`code` is `termination_unverified`): never a guess (I6, I8)."""
    verified: bool
    code: object = None
    detail: dict = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class WorkerState:
    state: str                  # running | exited | gone | unknown
    exit_code: object = None
    oom_killed: bool = False
    detail: dict = dataclasses.field(default_factory=dict)


class ExecutionBackend(abc.ABC):
    """`name`, `enforced` (plan §3 as data: `policy.ENFORCED`), and `launch` / `wait` / `cancel` / `inspect` (plan §5.5)."""
    name = None

    def __init__(self):
        self._issued = {}

    @property
    def enforced(self):
        return policy.ENFORCED[self.name]

    def _issue(self, cls, **fields):
        token = secrets.token_hex(16)
        handle = cls(backend=self.name, token=token, **fields)
        self._issued[token] = handle
        return handle

    def _own(self, handle):
        """The issued record for `handle`, or `ownership_mismatch` (before any side effect)."""
        if not isinstance(handle, WorkerHandle):
            raise WorkerError("ownership_mismatch", "that is not a worker handle", {"reason": "not_a_handle"})
        rec = self._issued.get(handle.token)
        if rec is None or rec != handle or handle.backend != self.name:
            raise WorkerError("ownership_mismatch", "this backend did not issue that handle", {"reason": "foreign_handle"})
        return rec

    @abc.abstractmethod
    def launch(self, spec, workspace, grants, policy_name, limits=None):
        """Start the worker; returns a `WorkerHandle`."""

    @abc.abstractmethod
    def wait(self, handle, timeout_s):
        """Block until the worker exits (or `timeout`); returns `ExitInfo`."""

    @abc.abstractmethod
    def cancel(self, handle):
        """Terminate; returns a `CancelReport` (verified, or `termination_unverified`)."""

    @abc.abstractmethod
    def inspect(self, handle):
        """Read-only `WorkerState`."""
