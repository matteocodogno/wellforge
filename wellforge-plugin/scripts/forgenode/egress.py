"""The node side of controlled egress (WF-008C T8: I1 catalogue, I3 doctor check, the capability's readiness).

This is the ONE forgenode module the cloud-execution pin admits by name (tests/forgenode-policy.test.py, capability
boundary): it may name egress, never set a network policy, a network mode or an unrestricted capability. It holds no
policy of its own. The catalogue grammar, the policy digest and the enforcement-image pin are WF-008A's
(`forgeworker.egress`); this module only places, reads and checks them on a node:

* **I1.** `<etc>/egress.json` is administrator-managed configuration, root 0644, installed by `forge-node catalogue set`
  (root, the bytes on stdin, validated before anything is written, atomically replaced). The service reads it under
  the protected-file rules; it never writes it. A node without it refuses every controlled-egress run.
* **I3.** `check` is doctor's `egress` check and the capability's readiness: absent (unavailable, ok), unsafe or
  invalid (fail), the enforcement image not pinned to a publication or not provisioned (fail), or ready. The
  per-attempt relay self-test stays in the attempt's trusted decisions (WF-008A), not here: doctor starts nothing.
* `cloud_connected` is unchanged (`layout.CLOUD_CONNECTED`): readiness here is never a cloud-connected claim.

Standard library plus WF-008A.
"""
from __future__ import annotations

import os
import stat

from .errors import NodeError

MAX_CATALOGUE_STDIN = 64 * 1024
CATALOGUE_MODE = 0o644


def _wf():
    from forgeworker import egress as WE      # lazy: the WF-008A grammar is the one source
    return WE


def parse(data):
    """`{profile: (Destination, ...)}` of catalogue bytes, or `config_invalid` with WF-008A's reason."""
    from forgeworker.errors import WorkerError
    try:
        return _wf().parse_catalogue(data)
    except WorkerError as e:
        raise NodeError("config_invalid", "the catalogue is refused: %s" % e.message,
                        "fix the catalogue, then run as root: forge-node catalogue set < egress.json",
                        {"reason": e.detail.get("reason", "egress_catalogue_invalid")}) from None


def read(layout, *, owners=(0,), allow_sticky=False, read_protected=None):
    """(bytes, catalogue) of the installed catalogue, or None when there is none. Unsafe: `install_unsafe`; invalid:
    `config_invalid`."""
    if read_protected is None:
        from .config import read_protected
    try:
        data = read_protected(layout.egress_catalogue, owners=owners, max_bytes=_wf().MAX_CATALOGUE,
                              allow_sticky=allow_sticky)
    except NodeError as e:
        if e.detail.get("reason") == "missing":
            return None
        raise
    return data, parse(data)


def policy_digest(catalogue, profile):
    """The profile's `policy_digest` exactly as WF-008A binds it (the run and attempt only enter the binding digest)."""
    from forgeworker.errors import WorkerError
    try:
        return _wf().snapshot(catalogue, profile, run_id="-", attempt_id="-", runtime_id="-").policy_digest
    except WorkerError as e:
        raise NodeError("config_invalid", e.message, "name a profile of the installed catalogue (forge-node catalogue show)",
                        {"reason": e.detail.get("reason", "egress_profile_unknown")}) from None


def summary(catalogue):
    return {name: {"policy_digest": policy_digest(catalogue, name), "hosts": [d.host for d in dests]}
            for name, dests in sorted(catalogue.items())}


def install(layout, data, *, euid=None, root_ids=(0, 0)):
    """`forge-node catalogue set`: validate `data`, then replace `<etc>/egress.json` atomically (a temporary file in
    `<etc>`, owner root, 0644, fsynced, renamed, the directory fsynced). Root only. Returns the summary."""
    if (os.geteuid() if euid is None else euid) != 0:
        raise NodeError("not_root", "the catalogue is written by root only", "run as root (sudo forge-node ...)")
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_CATALOGUE_STDIN:
        raise NodeError("config_invalid", "the catalogue is at most %d bytes" % MAX_CATALOGUE_STDIN,
                        "pass the catalogue on stdin")
    catalogue = parse(bytes(data))
    etc, name = os.path.split(layout.egress_catalogue)
    tmp = "." + name + ".tmp"
    dfd = os.open(etc, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(dfd)
        if (st.st_uid, st.st_gid) != tuple(root_ids) or stat.S_IMODE(st.st_mode) & 0o022:
            raise NodeError("install_unsafe", "%s is not root-owned and protected" % etc, "run as root: forge-node verify",
                            {"reason": "etc_unsafe"})
        try:
            os.unlink(tmp, dir_fd=dfd)
        except FileNotFoundError:
            pass
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
        try:
            os.fchown(fd, root_ids[0], root_ids[1])
            os.fchmod(fd, CATALOGUE_MODE)
            view = memoryview(bytes(data))
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.rename(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        os.fsync(dfd)
    finally:
        os.close(dfd)
    return summary(catalogue)


def published_pin():
    """The enforcement image's publication pin from the WF-008A library, or None when it is not published."""
    return _wf().ENFORCEMENT_IMAGE.get("published")


def check(layout, *, owners=(0,), allow_sticky=False, read_protected=None, pin=None, lstat=os.lstat):
    """Doctor's `egress` check and the capability's readiness. Returns
    (check dict, {"available": bool, "reason": str, "profiles": {...}, "enforcement_image_id": id or None}).
    `pin` (the publication pin) and `lstat` are test seams; production reads the library pin."""
    def result(outcome, detail, reason, code=None, action=None, run_as=None, profiles=None, image_id=None):
        c = {"name": "egress", "outcome": outcome, "detail": detail}
        for k, v in (("code", code), ("action", action), ("run_as", run_as)):
            if v:
                c[k] = v
        cap = {"available": outcome == "ok" and reason == "ready", "reason": reason, "profiles": profiles or {},
               "enforcement_image_id": image_id}
        return c, cap

    try:
        got = read(layout, owners=owners, allow_sticky=allow_sticky, read_protected=read_protected)
    except NodeError as e:
        return result("fail", "the controlled-egress catalogue %s: %s" % (layout.egress_catalogue, e.message),
                      e.detail.get("reason", e.code), e.code, e.action)
    if got is None:
        return result("ok", "not configured (no %s): controlled-egress runs are refused" % layout.egress_catalogue,
                      "not_configured")
    profiles = summary(got[1])
    names = ", ".join(sorted(profiles))
    pin = published_pin() if pin is None else pin
    if not pin:
        return result("fail", "catalogue valid (%s) but the enforcement image has no publication pin in this release"
                      % names, "enforcement_unpinned", "artifact_unverified",
                      "install a release whose enforcement image is published and pinned", profiles=profiles)
    image_id = pin.get("image_id") if isinstance(pin, dict) else None
    from forgeworker import images as WI
    try:
        rec = WI.provenance_path(layout.state_dir, image_id)
    except ValueError:
        return result("fail", "the enforcement image's publication pin is malformed", "enforcement_unpinned",
                      "artifact_unverified", "install a verified release", profiles=profiles)
    try:
        st = lstat(rec)
    except PermissionError:
        return result("unverifiable", "catalogue valid (%s); the enforcement image record is in the service's state"
                      % names, "unverifiable", run_as="root or the service identity", profiles=profiles,
                      image_id=image_id)
    except FileNotFoundError:
        return result("fail", "catalogue valid (%s) but the enforcement image %s is not provisioned" % (names, image_id),
                      "enforcement_missing", "artifact_unverified",
                      "as the service identity: forge-node image pull --kind enforcement %s@%s"
                      % (pin.get("repository"), pin.get("manifest_digest")), profiles=profiles, image_id=image_id)
    if not stat.S_ISREG(st.st_mode):
        return result("fail", "the enforcement image record is not a regular file", "enforcement_record_unsafe",
                      "install_unsafe", profiles=profiles, image_id=image_id)
    return result("ok", "catalogue valid (%s); enforcement image %s provisioned (pinned publication; the relay "
                  "self-test runs per attempt)" % (names, image_id), "ready", profiles=profiles, image_id=image_id)


# ── the scheduler's capability (WF-008C installed-node integration closure, G-A) ─────────────────────────────────────────
def capability_probe(layout, *, owners=(0,), allow_sticky=False, read_protected=None, pin=None, lstat=os.lstat):
    """The callable the node service injects as the scheduler's controlled-egress probe: every call re-reads the root-owned
    catalogue and the enforcement image's provisioning (`check`), so a catalogue change takes effect at the next submit or
    dispatch. -> {available, reason, profiles: [names], enforcement_image_id}; anything but `ready` is unavailable, with
    `check`'s reason and, where one applies, the action that fixes it."""
    def probe():
        c, cap = check(layout, owners=owners, allow_sticky=allow_sticky, read_protected=read_protected, pin=pin, lstat=lstat)
        reason = cap["reason"] if cap["available"] else (
            "%s: %s" % (cap["reason"], c["action"]) if c.get("action") else
            "not_configured: run as root: forge-node catalogue set < egress.json" if cap["reason"] == "not_configured"
            else cap["reason"])
        return {"available": cap["available"], "reason": reason, "profiles": sorted(cap["profiles"]),
                "enforcement_image_id": cap["enforcement_image_id"]}
    return probe


def container_image(release_root, cap, *, pin=None):
    """The scheduler's container fragment for the enforcement image, `{"egress_image": {...}}`, from the WF-008A library pin
    and the release's definition, only when the capability is ready; else ({}, why)."""
    pin = published_pin() if pin is None else pin
    if not cap.get("available") or not isinstance(pin, dict) or cap.get("enforcement_image_id") != pin.get("image_id"):
        return {}, cap.get("reason") or "enforcement_unavailable"
    plat = str(pin.get("platform", "")).split("/")
    return {"egress_image": {"image_id": pin["image_id"], "definition": os.path.join(release_root, "egress-image",
                                                                                     "definition.json"),
                             "platform": plat, "repo_digest": pin.get("manifest_digest")}}, None
