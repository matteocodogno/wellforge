"""The node runtime's image store (WF-008C, operator decision 2026-12-14 "Docker image-store compatibility", amending the
WF-008B deployment contract; specs/20261211-controlled-egress/decisions.md and integration.md §7.16). Standard library,
plus forgeworker's Docker client where a daemon is actually queried.

Why: WF-008A's image identity, every published pin and the A1 image comparisons are CONFIG-digest Ids, the `Id` the classic
image store reports. Docker 29's default for a fresh install is the containerd image store, whose `Id` is the MANIFEST
digest, so `forge-node image pull` refuses every pin (`image_id_mismatch`, anchor 2 of forgenode/images.py) - correctly. The
node's dedicated rootless dockerd therefore runs the classic store, explicitly. This is a bounded compatibility decision
for the current runtime generation, not a portability assumption: containerd-aware image identity is a recorded future
requirement (docs/NODE-DEPLOYMENT.md "Image store").

The mechanism (Linux only; Docker Desktop, the Mac host, the Lima guest's daemon and every other daemon are untouched):
* `daemon_config_bytes()` - the root-owned daemon configuration `<etc>/docker-daemon.json` (root 0644, in the install
  layout, byte-compared by `verify`): Docker's documented `features.containerd-snapshotter: false` plus an explicit
  `storage-driver: overlay2`, so the daemon can never silently pick another driver (an explicit driver that cannot be used
  makes dockerd fail to start instead of falling back);
* the rootless user unit passes it with `--config-file=<path>` (forgenode/services.py; dockerd-rootless.sh forwards its
  arguments to dockerd), so dockerd reads ONLY that file: the service identity's own ~/.config/docker/daemon.json can
  neither override nor conflict with it.

The effective check (`classify`, `require`) judges what the DAEMON reports on `GET /info`, never the file: accepted only
`Driver == "overlay2"` with a well-formed `DriverStatus` that names no containerd snapshotter (no `driver-type` row, no
`io.containerd.snapshotter` anywhere). Anything else, including a missing or malformed answer and an unreachable daemon,
is `image_store_unsupported` with a closed reason and the action. install (after the runtime is up), doctor
(`runtime_image_store`) and the service (before `ready` and before every dispatch) all call `require`.

Existing nodes (`preflight_decision`): a runtime data root that already exists is never switched silently. A node whose
daemon reports another store and holds any image, container, volume or non-default network - or whose runtime cannot be
inspected at all - is refused `image_store_migration_required` (nothing is changed, nothing deleted); `MIGRATION_PROCEDURE`
is the explicit migration and reconciliation the operator performs. Only an EMPTY runtime is switched.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

from .errors import NodeError

CLASSIC_DRIVER = "overlay2"
CONTAINERD_DRIVER = "overlayfs"                 # what the containerd image store reports as `Driver` (Docker 29)
SNAPSHOTTER_MARK = "io.containerd.snapshotter"
DRIVER_TYPE_KEY = "driver-type"
CONFIG_FLAG = "--config-file"
DAEMON_CONFIG = {"features": {"containerd-snapshotter": False}, "storage-driver": CLASSIC_DRIVER}
DEFAULT_NETWORKS = frozenset({"bridge", "host", "none"})
READY_WAIT_S = 60.0                              # install: the daemon was just started (Type=notify), bounded anyway
POLL_S = 1.0
DISPATCH_RECHECK_S = 3                          # service: one bounded re-check before an unreachable daemon refuses
_WORD = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
_PRINTABLE = re.compile(r"[A-Za-z0-9_.:+-]{1,64}\Z")

DOC = 'docs/NODE-DEPLOYMENT.md "Image store"'
ACTION_UNSUPPORTED = (
    "the node's rootless dockerd must run the classic image store (Driver overlay2, containerd snapshotter disabled): run as "
    "root `forge-node verify` (the daemon configuration %s and the unit's --config-file), restart the runtime unit "
    "(systemctl --user --machine=wellforge@.host restart wellforge-docker.service), then re-check with `forge-node doctor`; "
    "see %s" % ("/etc/wellforge/docker-daemon.json", DOC))
ACTION_MIGRATION = (
    "nothing was changed: this node's runtime may hold resources under another image store. Follow the explicit "
    "migration and reconciliation procedure (%s, \"Migrating an existing node\"), then re-run forge-node install" % DOC)
# The explicit procedure for an existing node. docs/NODE-DEPLOYMENT.md carries the same steps (pinned by a test).
MIGRATION_PROCEDURE = (
    "Stop dispatch: stop wellforge-node.service and make sure no attempt or obligation is open (the quiescence "
    "`forge-node uninstall --purge-state` would require); reconcile open ones first with the scheduler and the WF-008A "
    "runtime tools.",
    "Inventory the runtime as the service identity (docker image ls --all --digests, docker ps --all, docker volume ls, "
    "docker network ls) and keep that record with the node's evidence.",
    "Reconcile every container, volume and network against the node's obligations (WF-008A `forge-worker runtime` "
    "retire and cleanup for the registered runtime); nothing of an open attempt may be removed.",
    "Remove the remaining resources deliberately (docker rm, docker volume rm, docker network rm, docker image rm), or, as "
    "an administrator, retire the runtime and move its data root aside; forge-node never deletes them.",
    "Re-run forge-node install: it writes the classic-store configuration, restarts the now empty runtime and verifies the "
    "effective store through the daemon.",
    "Pull the pinned images again into the classic store (forge-node image pull as the service identity), then retire the "
    "old runtime registration if it is still active and run forge-node register-runtime with the classic-store canary Id.",
)


# ── the root-owned daemon configuration ─────────────────────────────────────────────────────────────
def daemon_config_bytes():
    """The exact bytes of `<etc>/docker-daemon.json` (deterministic; `verify` byte-compares them)."""
    return (json.dumps(DAEMON_CONFIG, indent=2, sort_keys=True) + "\n").encode("utf-8")


def daemon_config_sha256():
    return hashlib.sha256(daemon_config_bytes()).hexdigest()


def config_arg(path):
    """The one dockerd argument naming the root-owned file (`--config-file=<path>`)."""
    return "%s=%s" % (CONFIG_FLAG, path)


# ── the effective check ─────────────────────────────────────────────────────────────────────────────
def _printable(v):
    return v if isinstance(v, str) and _PRINTABLE.match(v) else "<unprintable>"


def classify(info):
    """None when `info` (a `GET /info` answer, or `observe`'s copy of it) shows the classic image store; else the closed
    reason. Nothing is assumed: a missing or malformed field is a reason, never a default."""
    if not isinstance(info, dict):
        return "info_malformed"
    driver = info.get("Driver")
    if not isinstance(driver, str) or not driver:
        return "driver_missing"
    status = info.get("DriverStatus")
    if status is None:
        return "driver_status_missing"
    if not isinstance(status, list) or not all(
            isinstance(r, list) and len(r) == 2 and all(isinstance(x, str) for x in r) for r in status):
        return "driver_status_malformed"
    if any(k.strip().lower() == DRIVER_TYPE_KEY or SNAPSHOTTER_MARK in k or SNAPSHOTTER_MARK in v for k, v in status):
        return "containerd_snapshotter"
    if driver == CONTAINERD_DRIVER:
        return "containerd_snapshotter"
    if driver != CLASSIC_DRIVER:
        return "driver_unsupported"
    return None


def unsupported(reason, message=None, **detail):
    return NodeError("image_store_unsupported", message or "the node runtime does not run the classic image store (%s)" % reason,
                     ACTION_UNSUPPORTED, dict(detail, reason=reason))


def migration_required(reason, message, **detail):
    return NodeError("image_store_migration_required", message, ACTION_MIGRATION,
                     dict(detail, reason=reason, procedure=list(MIGRATION_PROCEDURE)))


def require(obs):
    """`obs` (from `observe`/`probe`) -> a one-line summary when the effective store is classic; else raises
    `image_store_unsupported` (reason: `daemon_unreachable` or `classify`'s)."""
    if not isinstance(obs, dict):
        raise unsupported("info_malformed")
    if obs.get("reachable") is False:
        cause = obs.get("error") if isinstance(obs.get("error"), str) and _WORD.match(obs["error"]) else "unknown"
        raise unsupported("daemon_unreachable", "the node runtime's daemon did not answer /info (%s): its image store "
                          "cannot be verified" % cause, cause=cause)
    reason = classify(obs)
    if reason is not None:
        raise unsupported(reason, "the node runtime reports Driver %s (%s): only the classic image store (overlay2, "
                          "containerd snapshotter disabled) is supported" % (_printable(obs.get("Driver")), reason),
                          driver=_printable(obs.get("Driver")))
    return "Driver %s, no containerd snapshotter (classic image store)%s" % (
        CLASSIC_DRIVER, "; server %s" % _printable(obs["ServerVersion"]) if obs.get("ServerVersion") else "")


def _error_word(e):
    for v in ((getattr(e, "detail", None) or {}).get("reason"), getattr(e, "code", None)):
        if isinstance(v, str) and _WORD.match(v):
            return v
    return "unexpected"


def observe(client, *, resources=False):
    """What the daemon behind `client` reports, as plain data (JSON-able: it crosses the service-identity child's pipe):
    `reachable`, the `/info` fields the check reads (copied verbatim, never defaulted), and with `resources` the counts
    `preflight_decision` needs. Read-only: `/_ping`, `/version`, `/info`, `/system/df?type=volume`, `/networks`."""
    try:
        if getattr(client, "daemon", None) is None:
            client.negotiate()
        info = client.info()
    except Exception as e:  # noqa: BLE001 - any failure: the store is not verified
        return {"reachable": False, "error": _error_word(e)}
    out = {"reachable": True}
    for k in ("Driver", "DriverStatus", "ServerVersion"):
        if isinstance(info, dict) and k in info:
            out[k] = info[k]
    if resources:
        try:
            df = client.system_df_volumes()
            nets = client.network_list()
        except Exception as e:  # noqa: BLE001
            return {"reachable": False, "error": _error_word(e)}
        vols = df.get("Volumes") if isinstance(df, dict) else "malformed"
        out["images"] = info.get("Images") if isinstance(info, dict) else None
        out["containers"] = info.get("Containers") if isinstance(info, dict) else None
        out["volumes"] = 0 if vols is None else (len(vols) if isinstance(vols, list) else None)
        out["networks"] = (sorted(n.get("Name") for n in nets if isinstance(n, dict) and isinstance(n.get("Name"), str)
                                  and n.get("Name") not in DEFAULT_NETWORKS)
                           if isinstance(nets, list) and all(isinstance(n, dict) for n in nets) else None)
    return out


def _default_client(socket_path):
    from forgeworker import dockerapi as D
    # as `forge-node image pull` builds it: the configured socket's real path, this identity the only trusted peer
    return D.DockerClient(os.path.realpath(socket_path), endpoint=D.EndpointPolicy([{"uid": os.geteuid()}]))


def observe_socket(socket_path, *, resources=False, client_factory=None):
    try:
        client = (client_factory or _default_client)(socket_path)
    except Exception as e:  # noqa: BLE001 - the socket cannot be used (absent, unsafe, wrong peer)
        return {"reachable": False, "error": _error_word(e)}
    return observe(client, resources=resources)


def probe(socket_path, uid, gid, *, euid=None, resources=False, wait_s=0.0, poll_s=POLL_S, as_service=None,
          client_factory=None, clock=time.monotonic, sleep=time.sleep):
    """`observe` of the daemon on `socket_path` AS THE SERVICE IDENTITY (a dropped child when the caller is root; directly
    when it already is the service uid). Retries an unreachable daemon until `wait_s` passed (bounded)."""
    euid = os.geteuid() if euid is None else euid

    def local():
        return observe_socket(socket_path, resources=resources, client_factory=client_factory)
    if euid == uid:
        once = local
    else:
        if as_service is None:
            from . import lifecycle as LC
            as_service = LC.call_as_service
        once = lambda: as_service(uid, gid, local)  # noqa: E731
    end = clock() + wait_s
    while True:
        obs = once()
        if not isinstance(obs, dict) or obs.get("reachable") is not False or clock() >= end:
            return obs
        sleep(poll_s)


# ── an existing node (install) ──────────────────────────────────────────────────────────────────────
def _count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def resources_of(obs):
    """{"images", "containers", "volumes", "networks"} counts, or None when any is unknown."""
    counts = {k: _count(obs.get(k)) for k in ("images", "containers", "volumes")}
    nets = obs.get("networks")
    counts["networks"] = len(nets) if isinstance(nets, list) else None
    return None if any(v is None for v in counts.values()) else counts


def preflight_decision(data_root_state, config_matches, obs):
    """Before an install writes the classic-store configuration (Linux). `data_root_state`: `absent` | `empty` |
    `present` (the rootless runtime's data root); `config_matches`: the root-owned daemon configuration is already exactly
    this release's (the node was switched before); `obs`: `observe(..., resources=True)` of the running daemon, or None.

    `fresh` | `classic_configured` | `classic_running` -> proceed; `switch_empty` -> proceed after stopping the (empty)
    runtime so the new unit and configuration take effect; anything else raises `image_store_migration_required`."""
    if data_root_state not in ("absent", "empty", "present"):
        raise migration_required("runtime_not_inspectable", "the runtime data root cannot be inspected",
                                 data_root=str(data_root_state))
    if data_root_state in ("absent", "empty"):
        return "fresh"
    if config_matches:
        return "classic_configured"
    if not isinstance(obs, dict) or obs.get("reachable") is not True:
        raise migration_required(
            "runtime_not_inspectable", "an existing runtime data root was found, the node was never switched to the classic "
            "image store, and its daemon cannot be inspected: resources under another store could be hidden by a switch",
            cause=(obs or {}).get("error") if isinstance(obs, dict) else None)
    store = classify(obs)
    if store is None:
        return "classic_running"
    counts = resources_of(obs)
    if counts is None:
        raise migration_required("resources_unknown", "the existing runtime reports another image store (%s) and its "
                                 "resources cannot be counted" % store, store=store)
    if any(counts.values()):
        raise migration_required("runtime_not_empty", "the existing runtime uses another image store (%s) and holds %s: "
                                 "a switch would hide or orphan them" % (store, ", ".join(
                                     "%d %s" % (v, k) for k, v in sorted(counts.items()) if v)),
                                 store=store, **counts)
    return "switch_empty"


def data_root_state(path):
    """`absent` | `empty` | `present` for the runtime data root (no link followed at the leaf)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return "absent"
    import stat as _st
    if not _st.S_ISDIR(st.st_mode):
        return "present"                          # something else sits there: never treated as fresh
    return "present" if os.listdir(path) else "empty"
