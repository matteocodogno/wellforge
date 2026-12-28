"""Service definitions: the launchd plists, systemd units and tmpfiles entry (WF-008B T4; plan §7, §6 exit codes).
Standard library only.

`render` turns a validated deployment configuration into the exact bytes the installer writes and `verify`/`doctor`
byte-compare, keyed by `layout.service_definitions`. The CONTENT always names production absolute paths (computed from
a root-less `Layout`): a staging render is byte-identical to the production one, only the keys move under the prefix.

Exit-code mapping carried by every definition (plan §6): 0 = deliberate stop or permanent refusal (B4) -> no restart;
75/70 -> restart after `RESTART_THROTTLE_S`; on Linux 3 and 243 (systemd could not load a credential, B5: since WF-008C only
an undecryptable file in the credentials directory, a missing slot is not loaded instead) are not restarted either. launchd has no per-status list, so `KeepAlive={SuccessfulExit: false}` restarts every non-zero exit;
the bootstrap and service modes therefore exit 0 for anything deterministic.

WF-008C amendment (2026-12-14, the classic image store): the rootless user unit passes the root-owned
`<etc>/docker-daemon.json` to dockerd with `--config-file` (forgenode/imagestore.py), so no user daemon.json is read.

What is deliberately absent: environment for the root jobs (the bootstrap and the Lima launcher start from what launchd
sets), UserName/GroupName/InitGroups (both jobs drop through forgenode.privdrop themselves, A16/A18), sockets, Mach
services, capabilities, network or egress keys (AC-10). WF-008C D1 amendment (2026-12-22): the Linux egress guard's own
three units (root, oneshot, timer) and the node unit's Requires/After on it are the one exact exception; the node and
Docker units still carry no network key. `limactl autostart` is not used: it would point the VM job at an
operator-writable `limactl`.

Defence in depth: the configuration is validated (`config.validate`), and every value emitted into a unit or plist is
also checked here for control characters and quotes, so no field can start a new directive. systemd specifiers (`%`)
and variable references (`$`, ExecStart only) are escaped; an ExecStart argument containing whitespace is double-quoted.
"""
from __future__ import annotations

import plistlib
import re

from . import config as CF
from . import egressguard as EG
from . import imagestore as IS
from .errors import NodeError
from .layout import LIMA_LABEL, RESTART_THROTTLE_S, SERVICE_LABEL, SYSTEMD_CREDENTIAL_PREFIX, Layout

UMASK = 0o077                              # 63: nothing the jobs create is group/other accessible by default
NODE_UNIT = "wellforge-node.service"
DOCKER_USER_UNIT = "wellforge-docker.service"
DOCKERD_ROOTLESS = "/usr/bin/dockerd-rootless.sh"
RESTART_PREVENT = "3 243"                  # first stage of other modes; systemd credential load failure (B5)
MAX_DEFINITION = 64 * 1024
_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}$")
_UNSAFE = re.compile(r"[\x00-\x1f\x7f\"'\\]")
_HEADER = "# Managed by forge-node (WF-008B). Do not edit: `forge-node verify` byte-compares this file.\n"


def _bad(message, **detail):
    return NodeError("config_invalid", message, "re-run `forge-node install` from a verified bundle", detail)


def _safe(value, what):
    """A value that cannot break out of its line: no control character, quote or backslash."""
    if not isinstance(value, str) or not value or _UNSAFE.search(value):
        raise _bad("%s contains a control character, quote or backslash" % what, field=what)
    return value


def _spec(value, what):
    """A systemd directive value: specifiers escaped, whitespace refused (Linux paths never contain any)."""
    _safe(value, what)
    if any(c.isspace() for c in value):
        raise _bad("%s contains whitespace" % what, field=what)
    return value.replace("%", "%%")


def _exec_arg(value, what):
    """One ExecStart word: `%` and `$` escaped (specifier and variable expansion), double-quoted if it has whitespace."""
    _safe(value, what)
    v = value.replace("%", "%%").replace("$", "$$")
    return '"%s"' % v if any(c.isspace() for c in v) else v


def _check_inputs(layout, cfg, python_version, lima_version):
    if not isinstance(layout, Layout):
        raise TypeError("layout must be a forgenode.layout.Layout")
    CF.validate(cfg)                                   # config_invalid / slot_refused
    if cfg["platform"] != layout.platform:
        raise _bad("the configuration is for %s, the layout for %s" % (cfg["platform"], layout.platform))
    for what, v in (("python_version", python_version), ("lima_version", lima_version)):
        if layout.platform == "linux" and what == "lima_version" and v is None:
            continue
        if not (isinstance(v, str) and _VERSION.match(v)):
            raise _bad("%s malformed" % what, field=what)
    for what, v in (("service.user", cfg["service"]["user"]), ("ops.group", cfg["ops"]["group"])):
        _safe(v, what)
    for name in CF.slot_names(cfg):
        _safe(name, "credential slot")


def _plist(obj):
    return plistlib.dumps(obj, fmt=plistlib.FMT_XML, sort_keys=True)


def _keepalive():
    # launchd: restart on any non-zero exit, never on 0 (a refusal), at most every RESTART_THROTTLE_S.
    return {"KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": RESTART_THROTTLE_S, "RunAtLoad": True,
            "Umask": UMASK}


def _darwin(prod, cfg, python_version, lima_version):
    node = {"Label": SERVICE_LABEL,
            "ProgramArguments": [prod.python(python_version), "-I", "-S", "-B", prod.entry_script(cfg["release_id"]),
                                 "bootstrap", "--config", prod.node_config],
            "StandardOutPath": prod.bootstrap_log, "StandardErrorPath": prod.bootstrap_log,
            "ProcessType": "Standard"}
    node.update(_keepalive())
    # A18: the Lima job starts the protected launcher as root (no UserName/GroupName/InitGroups, no environment: launchd
    # alone cannot give the credential a setgroups(), so it would keep the account's directory groups). The launcher
    # performs the shared A16 drop and execs limactl with a fixed argv and environment; launchd's descriptors go to a
    # root-only log, and Lima's output to <logs>/lima.log, opened by the launcher only after the drop.
    lima = {"Label": LIMA_LABEL,
            "ProgramArguments": [prod.python(python_version), "-I", "-S", "-B", prod.entry_script(cfg["release_id"]),
                                 "lima-launch", "--config", prod.node_config],
            "StandardOutPath": prod.lima_launch_log, "StandardErrorPath": prod.lima_launch_log,
            "ProcessType": "Standard"}
    lima.update(_keepalive())
    for obj in (node, lima):
        _walk_safe(obj)
    return {"node_plist": _plist(node), "lima_plist": _plist(lima)}


def _walk_safe(obj, where="plist"):
    if isinstance(obj, dict):
        for k, v in obj.items():
            _safe(k, where)
            _walk_safe(v, "%s.%s" % (where, k))
    elif isinstance(obj, list):
        for v in obj:
            _walk_safe(v, where)
    elif isinstance(obj, str):
        _safe(obj, where)


def _unit(sections):
    """Fixed section and key order; each value is already escaped."""
    out = [_HEADER]
    for name, items in sections:
        out.append("\n[%s]\n" % name)
        out.extend("%s=%s\n" % (k, v) for k, v in items)
    return "".join(out).encode("utf-8")


# WF-008B security finding S-3 (defense in depth; owner WF-008C): the sandboxing the node service tolerates. A20 already
# refuses any capability and foreign group at runtime; these make the same promises at the service manager. Each value
# is fixed (no input reaches it) and byte-pinned by `verify` through the rendered unit. Deliberately NOT set, with the
# reason (docs/NODE-DEPLOYMENT.md, "Service sandboxing"):
#   ProtectHome=yes|tmpfs  hides /run/user/<uid>, where the rootless runtime socket lives (read-only keeps connect()).
#   ProtectProc=invisible  hides the runtime's processes (other subordinate uids) that A20 must read in /proc.
#   PrivateUsers           remaps the uids A20 compares against the subordinate range.
#   PrivateNetwork, IPAddressDeny  the scheduler fetches the operator-named base over the network.
#   MemoryDenyWriteExecute libffi closures (ctypes) in the interpreter need writable-executable pages.
#   RemoveIPC              the rootless dockerd user unit runs as the same uid; stopping the node must not touch it.
S3_HARDENING = [("ProtectHome", "read-only"), ("PrivateDevices", "yes"), ("CapabilityBoundingSet", ""),
                ("AmbientCapabilities", ""), ("RestrictNamespaces", "yes"),
                ("RestrictAddressFamilies", "AF_UNIX AF_INET AF_INET6"), ("SystemCallArchitectures", "native"),
                ("SystemCallFilter", "@system-service"), ("SystemCallErrorNumber", "EPERM"),
                ("ProtectKernelModules", "yes"), ("ProtectKernelLogs", "yes"), ("ProtectClock", "yes"),
                ("ProtectHostname", "yes"), ("RestrictRealtime", "yes")]


def _linux(prod, cfg, python_version):
    svc, ops = cfg["service"], cfg["ops"]
    user = _spec(svc["user"], "service.user")
    user_manager = "user@%d.service" % svc["uid"]
    exec_start = " ".join(_exec_arg(a, "ExecStart") for a in (
        prod.python(python_version), "-I", "-S", "-B", prod.entry_script(cfg["release_id"]), "service",
        "--config", prod.node_config))
    # WF-008C: one directory line, never one line per slot: a slot that is not stored (never set, or removed) is not loaded
    # instead of failing the unit with 243 before our code runs; the service then refuses only the attempts that need it.
    # An undecryptable file still fails the unit (243, doctor's credential_unavailable).
    for n in CF.slot_names(cfg):
        _spec(n, "credential slot")
    creds = [("LoadCredentialEncrypted", "%s:%s" % (SYSTEMD_CREDENTIAL_PREFIX, _spec(prod.credentials_dir, "credentials dir")))
             ] if CF.slot_names(cfg) else []
    # WF-008C D1 amendment (2026-12-22): the guest-local egress guard (forgenode/egressguard.py). The node service requires it
    # and starts after it; the service identity's user manager (dockerd, slirp4netns, every container) requires it through
    # the guard's RequiredBy (an `enable` symlink; the guard's own verify, at apply and on every check, requires it enabled and
    # both units requiring it, else it fails closed), so neither ever runs without it, and stopping the guard
    # (its own check does on any failure) stops both.
    node = _unit([
        ("Unit", [("Description", "WellForge node service (WF-008B)"),
                  # §7.64: Requires, not Wants: a user manager that fails to start (or stops) stops the node too, so the
                  # node never sits without a runtime reporting a stale phase; a failed start leaves it stopped, not ready
                  ("Requires", user_manager), ("After", user_manager),
                  ("Requires", EG.GUARD_UNIT), ("After", EG.GUARD_UNIT)]),
        ("Service", [("Type", "simple"), ("User", user), ("Group", user), ("SupplementaryGroups", ""),
                     ("UMask", "0077"), ("ExecStart", exec_start)] + creds + [
                     ("Restart", "on-failure"), ("RestartSec", str(RESTART_THROTTLE_S)),
                     ("RestartPreventExitStatus", RESTART_PREVENT),
                     ("NoNewPrivileges", "yes"), ("ProtectSystem", "strict"),
                     ("ReadWritePaths", "%s %s" % (_spec(prod.data_root, "data root"), _spec(prod.ipc_dir, "ipc dir"))),
                     ("PrivateTmp", "yes"), ("RestrictSUIDSGID", "yes"), ("LockPersonality", "yes"),
                     ("ProtectKernelTunables", "yes"), ("ProtectControlGroups", "yes")] + S3_HARDENING),
        ("Install", [("WantedBy", "multi-user.target")]),
    ])
    docker = _unit([
        ("Unit", [("Description", "WellForge rootless Docker daemon (WF-008B)"), ("ConditionUser", user)]),
        # As Docker's own rootless user unit: notify readiness, and delegate the cgroup subtree, because WF-008A reads
        # container limits from cgroup files and rootless dockerd can only enforce them in a delegated subtree.
        ("Service", [("Type", "notify"), ("NotifyAccess", "all"), ("Delegate", "yes"), ("KillMode", "mixed"),
                     ("Environment", "PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"),
                     # The service user's own directories, whatever an inherited environment says: on the CI runner the manager's
                     # environment carried the RUNNER's XDG_RUNTIME_DIR (/run/user/1001) and config home (/home/runner/.config), which
                     # dockerd-rootless.sh and dockerd refused or could not read. %t = the manager's runtime dir, %h = the account's home.
                     ("Environment", "HOME=%h"), ("Environment", "XDG_RUNTIME_DIR=%t"),
                     ("Environment", "XDG_CONFIG_HOME=%h/.config"), ("Environment", "XDG_DATA_HOME=%h/.local/share"),
                     # WF-008C amendment (2026-12-14): dockerd reads ONLY the root-owned classic-image-store configuration
                     # (forgenode/imagestore.py); dockerd-rootless.sh forwards its arguments to dockerd. The service identity's
                     # ~/.config/docker/daemon.json is then never read, so it can neither override nor conflict.
                     ("ExecStart", " ".join(_exec_arg(a, "ExecStart") for a in (
                         DOCKERD_ROOTLESS, IS.config_arg(prod.docker_daemon_config)))),
                     # dockerd creates its socket 0660 and WF-008A refuses a group-writable runtime socket (fs.check_socket_path):
                     # the unit restricts it to its owner on every start (%t = the user's XDG_RUNTIME_DIR; found by the first real
                     # Linux run, T9, which had to chmod it by hand). Not escaped: `%t` is the specifier.
                     ("ExecStartPost", "/usr/bin/chmod 0600 %t/docker.sock"), ("Restart", "on-failure"),
                     ("RestartSec", str(RESTART_THROTTLE_S))]),
        ("Install", [("WantedBy", "default.target")]),
    ])
    def guard_exec(action):
        return " ".join(_exec_arg(a, "ExecStart") for a in (
            prod.python(python_version), "-I", "-S", "-B", prod.entry_script(cfg["release_id"]), "egress-guard", action))
    guard = _unit([
        ("Unit", [("Description", "WellForge egress guard (WF-008C)"),
                  # the resolver it verifies starts first at boot; apply also retries for up to a minute (QE S1)
                  ("After", "systemd-resolved.service"),
                  ("Before", "%s %s" % (user_manager, NODE_UNIT))]),
        # root, oneshot: loads and verifies the table, then writes the status the node service requires. The status lives
        # in the RuntimeDirectory, removed when this unit stops: a stopped guard is never mistaken for an enforced one.
        ("Service", [("Type", "oneshot"), ("RemainAfterExit", "yes"), ("UMask", "0022"),
                     ("RuntimeDirectory", EG.STATUS_DIR.rsplit("/", 1)[1]), ("RuntimeDirectoryMode", "0755"),
                     ("ExecStart", guard_exec("apply")), ("NoNewPrivileges", "yes")]),
        ("Install", [("WantedBy", "multi-user.target"), ("RequiredBy", user_manager)]),
    ])
    guard_check = _unit([
        # Requisite: the check runs only while the guard is active, so a tick during a guard restart or a restore never
        # stops what is being started (QE B2); a stopped guard has already stopped its dependents
        ("Unit", [("Description", "WellForge egress guard check (WF-008C)"), ("Requisite", EG.GUARD_UNIT),
                  ("After", EG.GUARD_UNIT)]),
        ("Service", [("Type", "oneshot"), ("UMask", "0022"), ("ExecStart", guard_exec("check")),
                     ("NoNewPrivileges", "yes")]),
    ])
    guard_timer = _unit([
        ("Unit", [("Description", "WellForge egress guard check timer (WF-008C)")]),
        ("Timer", [("OnActiveSec", "%ds" % EG.CHECK_INTERVAL_S), ("OnUnitActiveSec", "%ds" % EG.CHECK_INTERVAL_S),
                   ("AccuracySec", "1s"), ("Unit", EG.CHECK_UNIT)]),
        ("Install", [("WantedBy", "timers.target")]),
    ])
    # setgid 2750: files created in the IPC dir take the ops group, so operators can read the status file (N5).
    tmpfiles = (_HEADER + "d %s 2750 %s %s -\n" % (_spec(prod.ipc_dir, "ipc dir"), user,
                                                    _spec(ops["group"], "ops.group"))).encode("utf-8")
    return {"node_unit": node, "docker_user_unit": docker, "tmpfiles": tmpfiles, "egress_guard_unit": guard,
            "egress_guard_check_unit": guard_check, "egress_guard_timer": guard_timer}


def render(layout, cfg, *, python_version, lima_version):
    """{path: bytes} for every entry of `layout.service_definitions`. `lima_version` may be None on Linux."""
    _check_inputs(layout, cfg, python_version, lima_version)
    prod = Layout(layout.platform)                     # content names production paths, whatever the staging root
    if layout.platform == "darwin":
        by_key = _darwin(prod, cfg, python_version, lima_version)
    else:
        by_key = _linux(prod, cfg, python_version)
    defs = layout.service_definitions
    if set(by_key) != set(defs):
        raise AssertionError("rendered keys %s != layout keys %s" % (sorted(by_key), sorted(defs)))
    return {defs[k]: by_key[k] for k in sorted(defs)}


def labels(layout):
    """{definition key: launchd label or systemd unit name} for the loaded jobs (`launchctl print system/<label>`,
    `systemctl show <unit>`, the user unit under the service user's manager). The tmpfiles entry is not a job."""
    if layout.platform == "darwin":
        return {"node_plist": SERVICE_LABEL, "lima_plist": LIMA_LABEL}
    return {"node_unit": NODE_UNIT, "docker_user_unit": DOCKER_USER_UNIT}


# ── parsing back (doctor) ──────────────────────────────────────────────────────────────────────────────
def _mismatch(path, reason):
    return NodeError("service_definition_mismatch", "%s cannot be parsed (%s)" % (path, reason),
                     "re-run `forge-node install` to restore the definition", {"path": path, "reason": reason})


def parse(path, data):
    """Parse a definition for `doctor`: a plist -> its dict; a unit -> {section: {key: [raw values]}} (keys repeat,
    e.g. LoadCredentialEncrypted); the tmpfiles entry -> {"entries": [[fields]]}. Only the syntax `render` emits is
    accepted (no continuation lines, no keys outside a section); anything else is `service_definition_mismatch`."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_DEFINITION:
        raise _mismatch(path, "too_large")
    if path.endswith(".plist"):
        try:
            obj = plistlib.loads(bytes(data))
        except Exception:  # noqa: BLE001 - any parser failure is one classified refusal
            raise _mismatch(path, "plist") from None
        if not isinstance(obj, dict):
            raise _mismatch(path, "plist_not_dict")
        return obj
    try:
        text = bytes(data).decode("utf-8")
    except UnicodeDecodeError:
        raise _mismatch(path, "encoding") from None
    lines = [ln for ln in text.split("\n") if ln.strip() and not ln.lstrip().startswith(("#", ";"))]
    if any(ln.endswith("\\") for ln in lines):
        raise _mismatch(path, "continuation")
    if path.endswith(".conf"):
        return {"entries": [ln.split() for ln in lines]}
    if not path.endswith((".service", ".timer")):       # .timer: the egress guard's check timer (WF-008C D1 amendment)
        raise _mismatch(path, "unknown_kind")
    out, section = {}, None
    for ln in lines:
        if ln.startswith("[") and ln.endswith("]"):
            section = out.setdefault(ln[1:-1], {})
            continue
        if section is None or "=" not in ln:
            raise _mismatch(path, "syntax")
        k, v = ln.split("=", 1)
        section.setdefault(k.strip(), []).append(v.strip())
    return out
