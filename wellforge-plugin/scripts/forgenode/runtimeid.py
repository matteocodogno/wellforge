"""Linux runtime identity: the KERNEL credentials of the node's processes (WF-008B decision A20, 2026-12-12).

Why not configuration: systemd's `User=` runs `initgroups(user, gid)` - the account database (and any NSS source) decides the
supplementary groups - and an empty `SupplementaryGroups=` keeps that list unchanged (systemd v255
src/core/exec-invoke.c get_supplementary_groups). PAM modules can add more. So the boundary is checked where the kernel
keeps it: `/proc/<pid>/status` (real/effective/saved/fs uid and gid, `Groups:`, `CapPrm:`, `CapEff:`), `/proc/<pid>/cgroup`
(cgroup v2) and `/proc/<pid>/uid_map` + `gid_map` (the user namespace and its mapping). All are world-readable, so the
service identity itself can run this check (the node service does, before `ready`); `doctor` runs it too.

Ids read from the initial user namespace are host ids. A process is IN SCOPE when its cgroup is under the node unit or the
service account's user manager (`user@<uid>.service`), or any of its uids is the service uid or in the account's
subordinate uid range, or any of its gids/groups is the service gid or in its subordinate gid range. Each in-scope process
is classified:

  node_service    initial user namespace, cgroup under the node unit                         } exactly uid x4 = service,
  user_manager    initial user namespace, cgroup under user@<uid>.service/init.scope         } gid x4 = service gid,
                  (`systemd --user`, `(sd-pam)`)                                              } groups subset of {gid},
  user_runtime    initial user namespace, cgroup elsewhere under user@<uid>.service           } CapPrm = CapEff = 0
                  (dockerd-rootless.sh, rootlesskit, slirp4netns/pasta, the user bus)
  userns_runtime  a child user namespace whose uid_map/gid_map map ONLY onto the service uid/gid and its subordinate ranges,
                  cgroup under user@<uid>.service (dockerd, containerd, shims, runc, containers): every uid in
                  {uid} + subuid ranges, every gid and group in {gid} + subgid ranges - the legitimate mapping. An id
                  outside them (an inherited host group the namespace cannot map included) fails.
  unknown         anything else in scope (another cgroup, a namespace mapping elsewhere): fails closed.

`require` names what must be present (`node_service`, `user_manager`, `rootlesskit`, `dockerd`, `containerd`); a missing one
fails. A process that vanishes while being read is skipped; one that cannot be read (hidepid, a non-v2 cgroup line) makes the
whole check `unverifiable`.
"""
from __future__ import annotations

import os
import stat

HOST_MAP = [(0, 0, 4294967295)]
SUBID_MIN = 100000                 # shadow-utils' SUB_UID_MIN/SUB_GID_MIN default; no range may reach below it
ID_LIMIT = 4294967295              # (uid_t)-1 is never a valid id
REQUIRE_ALL = ("node_service", "user_manager", "rootlesskit", "dockerd", "containerd")
_MAX = 1 << 16


class Unverifiable(Exception):
    """The credentials could not be established (a closed reason in `.reason`)."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def _read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        return os.read(fd, _MAX).decode("utf-8", "replace")
    finally:
        os.close(fd)


def _ints(text):
    return [int(x) for x in text.split()]


def parse_status(text):
    out = {}
    for line in text.splitlines():
        key, sep, val = line.partition(":")
        if not sep:
            continue
        val = val.strip()
        if key == "Name":
            out["name"] = val
        elif key == "PPid":
            out["ppid"] = int(val)
        elif key in ("Uid", "Gid"):
            ids = _ints(val)
            if len(ids) != 4:
                raise ValueError("%s has %d fields" % (key, len(ids)))
            out[key.lower() + "s"] = ids
        elif key == "Groups":
            out["groups"] = sorted(set(_ints(val)))
        elif key in ("CapPrm", "CapEff"):
            out[key.lower()] = int(val, 16)
    missing = {"name", "uids", "gids", "groups", "capprm", "capeff"} - set(out)
    if missing:
        raise ValueError("status lacks %s" % sorted(missing))
    return out


def parse_map(text):
    rows = []
    for line in text.splitlines():
        if line.strip():
            a, b, n = _ints(line)
            rows.append((a, b, n))
    if not rows:
        raise ValueError("empty id map")
    return rows


def parse_cgroup(text):
    for line in text.splitlines():
        if line.startswith("0::"):
            return line[3:]
    raise ValueError("no cgroup v2 line")


def _read_at(dfd, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
    try:
        return os.read(fd, _MAX).decode("utf-8", "replace")
    finally:
        os.close(fd)


def read_process(proc, pid):
    """The record of one pid, or None if it vanished. The four files are read relative to ONE open `/proc/<pid>` directory:
    if the process exits (and the pid is reused) mid-read, the later reads fail with ESRCH instead of describing another
    process, so a record never mixes two processes."""
    base = "%s/%d" % (proc, pid)
    try:
        dfd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except (FileNotFoundError, ProcessLookupError):
        return None
    except PermissionError:
        raise Unverifiable("proc_unreadable", "the credentials of pid %d cannot be read (hidepid?)" % pid) from None
    try:
        rec = parse_status(_read_at(dfd, "status"))
        rec["cgroup"] = parse_cgroup(_read_at(dfd, "cgroup"))
        rec["uid_map"] = parse_map(_read_at(dfd, "uid_map"))
        rec["gid_map"] = parse_map(_read_at(dfd, "gid_map"))
    except (FileNotFoundError, ProcessLookupError):
        return None
    except PermissionError:
        raise Unverifiable("proc_unreadable", "the credentials of pid %d cannot be read (hidepid?)" % pid) from None
    except ValueError as e:
        if not os.path.isdir(base):
            return None                          # exited between the reads: a half-read record is not judged
        raise Unverifiable("proc_malformed", "pid %d: %s" % (pid, e)) from None
    finally:
        os.close(dfd)
    rec["pid"] = pid
    return rec


def snapshot(proc="/proc"):
    try:
        names = os.listdir(proc)
    except OSError as e:
        raise Unverifiable("proc_unreadable", "%s cannot be listed: %s" % (proc, e)) from None
    out = []
    for n in names:
        if n.isdigit():
            rec = read_process(proc, int(n))
            if rec is not None:
                out.append(rec)
    return out


def self_credential(proc="/proc"):
    rec = read_process(proc, os.getpid())
    if rec is None:
        raise Unverifiable("proc_unreadable", "the own credential cannot be read")
    return rec


def check_ranges(ranges, path, reserved):
    """The ranges, or `subid_unsafe`: every range must lie in [SUBID_MIN, ID_LIMIT) and exclude `reserved` (the service id),
    so a misconfigured line can never let a namespace map host root, a system account or the service id itself."""
    for start, count in ranges:
        if count < 1 or start < SUBID_MIN or start + count > ID_LIMIT or start <= reserved < start + count:
            raise Unverifiable("subid_unsafe", "%s: range %d:%d is outside [%d, %d) or contains the service id"
                               % (path, start, count, SUBID_MIN, ID_LIMIT))
    return ranges


def read_subids(path, user, uid, reserved=None):
    """[(start, count)] for the account (by name or uid) from /etc/subuid or /etc/subgid: a root-owned regular file that
    no group or other can write, with ranges `check_ranges` accepts (`reserved`: the service uid or gid, default `uid`);
    anything else is `unverifiable` (the ranges decide what a namespace may map)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return []
    except OSError as e:
        raise Unverifiable("subid_unreadable", "%s: %s" % (path, e.strerror)) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            raise Unverifiable("subid_unsafe", "%s is not a root-owned file closed to group/other writes" % path)
        text = os.read(fd, _MAX).decode("utf-8", "replace")
    finally:
        os.close(fd)
    out = []
    for line in text.splitlines():
        parts = line.strip().split(":")
        if len(parts) == 3 and parts[0] in (user, str(uid)) and parts[1].isdigit() and parts[2].isdigit():
            out.append((int(parts[1]), int(parts[2])))
    return check_ranges(out, path, uid if reserved is None else reserved)


def _in(v, single, ranges):
    return v == single or any(s <= v < s + n for s, n in ranges)


def _map_ok(rows, single, ranges):
    for _inside, outside, count in rows:
        if count == 1 and outside == single:
            continue
        if not any(s <= outside and outside + count <= s + n for s, n in ranges):
            return False
    return True


def classify(procs, *, uid, gid, subuids, subgids, node_unit, require=()):
    """{"ok", "processes": [...], "bad": [...], "missing": [...]}. See the module docstring."""
    node_cg = "/system.slice/" + node_unit
    user_cg = "/user.slice/user-%d.slice/user@%d.service" % (uid, uid)
    report, bad = [], []

    def under(cg, prefix):
        return cg == prefix or cg.startswith(prefix + "/")

    for p in procs:
        cg = p["cgroup"]
        ids_u, ids_g = p["uids"], p["gids"] + p["groups"]
        in_scope = (under(cg, node_cg) or under(cg, user_cg) or any(_in(v, uid, subuids) for v in ids_u)
                    or any(_in(v, gid, subgids) for v in ids_g))
        if not in_scope:
            continue
        host_ns = p["uid_map"] == HOST_MAP and p["gid_map"] == HOST_MAP
        why = None
        if host_ns:
            if under(cg, node_cg):
                kind = "node_service"
            elif under(cg, user_cg + "/init.scope"):
                kind = "user_manager"
            elif under(cg, user_cg):
                kind = "user_runtime"
            else:
                kind = "unknown"
            if kind != "unknown" and not (p["uids"] == [uid] * 4 and p["gids"] == [gid] * 4 and set(p["groups"]) <= {gid}
                                          and p["capprm"] == 0 and p["capeff"] == 0):
                why = "credential"
        else:
            if not (_map_ok(p["uid_map"], uid, subuids) and _map_ok(p["gid_map"], gid, subgids)):
                kind, why = "unknown", "foreign_mapping"
            elif under(cg, user_cg):
                kind = "userns_runtime"
                if not (all(_in(v, uid, subuids) for v in p["uids"]) and all(_in(v, gid, subgids) for v in ids_g)):
                    why = "credential"
            else:
                kind = "unknown"
        if kind == "unknown" and why is None:
            why = "unknown_process"
        row = {"pid": p["pid"], "ppid": p.get("ppid"), "name": p["name"], "kind": kind, "uids": p["uids"],
               "gids": p["gids"], "groups": p["groups"], "capprm": p["capprm"], "capeff": p["capeff"],
               "userns": not host_ns, "cgroup": cg, "clean": why is None}
        if why:
            row["why"] = why
            bad.append(row)
        report.append(row)
    present = set()
    for r in report:
        if not r["clean"]:
            continue
        present.add(r["kind"])
        if r["kind"] == "user_runtime" and r["name"] == "rootlesskit":
            present.add("rootlesskit")
        if r["kind"] == "userns_runtime" and r["name"] in ("dockerd", "containerd"):
            present.add(r["name"])
    missing = [r for r in require if r not in present]
    return {"ok": not bad and not missing, "processes": report, "bad": bad, "missing": missing}


def verify(*, uid, gid, user, node_unit, require=REQUIRE_ALL, proc="/proc", subuid="/etc/subuid", subgid="/etc/subgid"):
    """`classify` over the live host. Raises `Unverifiable`."""
    return classify(snapshot(proc), uid=uid, gid=gid, subuids=read_subids(subuid, user, uid),
                    subgids=read_subids(subgid, user, uid, reserved=gid), node_unit=node_unit, require=require)


def check_self(rec, *, uid, gid):
    """None, or why the running process's own kernel credential is not exactly the service identity."""
    if rec["uid_map"] != HOST_MAP or rec["gid_map"] != HOST_MAP:
        return "userns"
    if rec["uids"] != [uid] * 4 or rec["gids"] != [gid] * 4:
        return "ids"
    if not set(rec["groups"]) <= {gid}:
        return "groups"
    if rec["capprm"] or rec["capeff"]:
        return "capabilities"
    return None


def summary(row):
    return "pid %d %s %s uids=%s gids=%s groups=%s%s" % (
        row["pid"], row["kind"], row["name"], ",".join(map(str, sorted(set(row["uids"])))),
        ",".join(map(str, sorted(set(row["gids"])))), ",".join(map(str, row["groups"])) or "-",
        (" (%s)" % row["why"]) if row.get("why") else "")
