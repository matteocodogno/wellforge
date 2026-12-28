"""Install, verify and uninstall as data (plan §4; review B1, B3, B6, B8, N8, N12). Standard library only.

* `provisioning_commands` - the system-tool lines of plan §4 steps 2-4 (copy into a root-only `incoming/`, then the B1
  inventory and hash checks with sealed/system binaries only). Step 3 is the root of trust; `verify_bundle_dir` repeats it
  in-process as defence in depth.
* `plan` - an ordered list of `Step(kind, args)` in the pinned B8 order: identities -> directories -> python / Lima /
  release trees -> configuration and definitions written (not loaded) -> `copy_dmi` (Linux) -> `create_lima_instance`
  (macOS) -> `provision_node` (records the VM disk layer) -> the runtime loaded -> `register_runtime` -> the control
  plane loaded. `plan` performs nothing.
* `apply(steps, executor)` - `RealExecutor` (euid 0 only; fixed absolute binaries; empty environment, except the fixed one
  `limactl` gets: N8) or `StagingExecutor` (file operations under a staging root with ownership mapped to the test
  uid; identity and service-manager commands recorded, never run). Every step checks, acts, re-checks: applying a plan
  twice leaves the same tree.
* `verify` - read-only: the release, python and Lima trees against the installed `SHA256SUMS` (inventory, hashes, owner,
  mode; no symlink or special file), the plan §2 table with the full parent chain (WF-008A `closure.check_path`), the
  native closure (`closure.verify_image`/`check_git`/`check_lima`), the definitions byte-equal to their rendering, the
  identities. Returns findings (`closure.finding` shape); `[]` is clean.
* `uninstall_plan` - unload, remove definitions and trees, remove identities; `<data>/state` and the deployment
  configuration are kept (a reinstall reuses the same ids: N12) unless `purge_state`, which first requires quiescence.

WF-008C amendment (Linux, the classic image store, forgenode/imagestore.py): the plan starts with `image_store_preflight`
(an existing runtime that may hold resources under another image store is refused `image_store_migration_required`
before anything changes; only an empty one is stopped and switched), writes the root-owned `docker-daemon.json` with the
definitions, and checks the EFFECTIVE store through the daemon right after starting it (`require_image_store`); `verify`
byte-compares the file and checks the unit's `--config-file`.

Root never writes under a service-owned path (B3): `node.json`, the Lima instance and the runtime registration are
written by children running as the service identity. Service ids come from the deployment configuration and the account
database, never from the service-owned `node.json`.
"""
from __future__ import annotations

import grp  # noqa: F401  (preloaded: `uninstall` deletes the interpreter's lib-dynload before it needs `grp` for the account steps)
import hashlib
import json
import os
import pwd  # noqa: F401  (same)
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import time

from . import bundle as BU
from . import config as CF
from . import identity as ID
from . import imagestore as IS
from . import lifecycle as LC
from .errors import NodeError
from .layout import LIMA_INSTANCE, LIMA_LABEL, PLATFORMS, SERVICE_LABEL, SHASUM_BIN, staging_ids

SUMS = "SHA256SUMS"
RELEASE_JSON = "release.json"
RELEASE_KEYS = ("schema", "wellforge_version", "wellforge_commit", "platform", "arch", "artifacts", "sources",
                "executables", "python_version", "lima_version", "store_schema_version")
MAX_SUMS = 16 << 20
MAX_RELEASE = 1 << 20
MAX_FILES = 100000
PROFILE = "autonomous_isolated"
RUNTIME_ID = "wellforge-node"
DMI_SOURCE = "/sys/class/dmi/id/product_uuid"
LAUNCHCTL = "/bin/launchctl"
SYSTEMCTL = "/usr/bin/systemctl"
SYSTEMD_TMPFILES = "/usr/bin/systemd-tmpfiles"
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
TIMEOUT_S = 120
LIMA_CREATE_TIMEOUT_S = 1800              # downloads the pinned guest image
# The re-check after an account mutation (first macOS real host, 2026-12-11): this process's libinfo cache can keep
# answering with the record as it was before `dscl`/`dseditgroup`, for the process's lifetime. On macOS the re-check
# therefore reads through a FRESH process (identity.FRESH_READER: the same pwd/grp calls the service uses), polling only
# an absent observation, bounded; a conflict is raised at once. Linux keeps its single in-process re-check.
RECHECK_S = {"darwin": 15.0, "linux": 0.0}
RECHECK_POLL_S = 0.25
FRESH_READER_TIMEOUT_S = 5.0
LINUX_UNITS = {"node_unit": "wellforge-node.service", "docker_user_unit": "wellforge-docker.service",
               # WF-008C D1 amendment (2026-12-22): the guest-local egress guard and its periodic check
               "egress_guard_unit": "wellforge-egress-guard.service",
               "egress_guard_timer": "wellforge-egress-guard-check.timer"}
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_SUM_LINE = re.compile(r"([0-9a-f]{64})  \./(.+)\Z")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z")


def _finding(path, check, reason, **extra):
    from forgeworker.closure import finding
    return finding(path, check, reason, **extra)


def _unverified(message, **detail):
    return NodeError("bundle_unverified", message, "re-stage the bundle and re-run the provisioning checks (plan §4 step 3)",
                     detail)


def _unsafe(message, **detail):
    return NodeError("install_unsafe", message, "inspect the path, then re-run `forge-node install` from a verified bundle",
                     detail)


# ── the bundle ──────────────────────────────────────────────────────────────────────────────────────
def _read_regular(path, limit, *, trust_size=True):
    """Bytes of a regular file opened without following a symlink, at most `limit`. `trust_size=False` is for sysfs/procfs
    files, whose st_size is the page size (4096) whatever they hold: only the bytes actually read are bounded."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or (trust_size and st.st_size > limit):
            raise _unverified("%s is not a regular file within %d bytes" % (path, limit), path=path)
        chunks, total = [], 0
        while True:
            b = os.read(fd, min(1 << 20, limit + 1 - total))
            if not b:
                break
            chunks.append(b)
            total += len(b)
            if total > limit:
                raise _unverified("%s grew past %d bytes" % (path, limit), path=path)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _hash_file(path):
    h = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file: %s" % path)
        while True:
            b = os.read(fd, 1 << 20)
            if not b:
                return h.hexdigest()
            h.update(b)
    finally:
        os.close(fd)


def _rel_ok(rel):
    parts = rel.split("/")
    return (rel and rel != SUMS and "\0" not in rel and "\r" not in rel and "\\" not in rel
            and all(p not in ("", ".", "..") for p in parts))


def parse_sums(raw):
    """[(hex, path)] of a `SHA256SUMS`: exactly "<hex>  ./<path>" lines, paths unique and sorted bytewise (the order
    `LC_ALL=C sort` gives, which the provisioning inventory check compares against)."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _unverified("SHA256SUMS is not UTF-8") from None
    if text and not text.endswith("\n"):
        raise _unverified("SHA256SUMS does not end with a newline")
    out, prev = [], None
    for n, line in enumerate(text.split("\n")[:-1], 1):
        m = _SUM_LINE.match(line)
        if not m or not _rel_ok(m.group(2)):
            raise _unverified("SHA256SUMS line %d is malformed" % n, line=n)
        key = m.group(2).encode("utf-8")
        if prev is not None and key <= prev:
            raise _unverified("SHA256SUMS is not sorted bytewise with unique paths (line %d)" % n, line=n)
        prev = key
        out.append((m.group(1), m.group(2)))
    if not out:
        raise _unverified("SHA256SUMS lists nothing")
    return out


def read_sums(bundle_dir):
    """(raw bytes, entries, digest)."""
    raw = _read_regular(os.path.join(bundle_dir, SUMS), MAX_SUMS)
    return raw, parse_sums(raw), hashlib.sha256(raw).hexdigest()


def read_release(path):
    """`release.json` (a bundle's or an installed release's), validated for what the installer relies on."""
    try:
        rec = json.loads(_read_regular(path, MAX_RELEASE).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _unverified("%s is not JSON" % path) from None
    if not isinstance(rec, dict) or any(k not in rec for k in RELEASE_KEYS):
        raise _unverified("%s lacks keys %s" % (path, [k for k in RELEASE_KEYS if not isinstance(rec, dict) or k not in rec]))
    if rec["platform"] not in PLATFORMS or not isinstance(rec["wellforge_version"], str) \
            or not isinstance(rec["python_version"], str) or not isinstance(rec["executables"], list) \
            or not all(isinstance(x, str) for x in rec["executables"]) \
            or not (isinstance(rec["store_schema_version"], int) and not isinstance(rec["store_schema_version"], bool)):
        raise _unverified("%s has malformed fields" % path)
    if rec["platform"] == "darwin" and not isinstance(rec["lima_version"], str):
        raise _unverified("a macOS release names its Lima version")
    return rec


def release_id(release, digest):
    return "%s-%s" % (release["wellforge_version"], digest[:12])


def _executables(release):
    return {x[2:] if x.startswith("./") else x for x in release["executables"]}


def _walk(top):
    """({rel: abs} regular files, [rel] dirs, findings) below `top`, never following a symlink."""
    files, dirs, out, stack = {}, [], [], [""]
    while stack:
        rel = stack.pop()
        d = os.path.join(top, rel) if rel else top
        try:
            names = sorted(os.listdir(d))
        except OSError as e:
            out.append(_finding(d, "inventory", "unreadable", error=str(e)))
            continue
        for name in names:
            r = rel + "/" + name if rel else name
            p = os.path.join(top, r)
            try:
                st = os.lstat(p)
            except OSError as e:
                out.append(_finding(p, "inventory", "unreadable", error=str(e)))
                continue
            if stat.S_ISLNK(st.st_mode):
                out.append(_finding(p, "inventory", "symlink"))
            elif stat.S_ISDIR(st.st_mode):
                dirs.append(r)
                stack.append(r)
            elif stat.S_ISREG(st.st_mode):
                files[r] = p
            else:
                out.append(_finding(p, "inventory", "special_file"))
            if len(files) > MAX_FILES:
                return files, dirs, out + [_finding(top, "inventory", "too_many_files", limit=MAX_FILES)]
    return files, dirs, out


def _inventory(files, expected):
    """Findings: the regular files equal `expected` ({rel: hex}) exactly, and each hash matches."""
    out = []
    for rel in sorted(set(files) - set(expected)):
        out.append(_finding(files[rel], "inventory", "extra_file"))
    for rel in sorted(set(expected) - set(files)):
        out.append(_finding(rel, "inventory", "missing"))
    for rel in sorted(set(expected) & set(files)):
        try:
            if _hash_file(files[rel]) != expected[rel]:
                out.append(_finding(files[rel], "inventory", "hash_mismatch"))
        except OSError as e:
            out.append(_finding(files[rel], "inventory", "unreadable", error=str(e)))
    return out


def verify_bundle_dir(path, expect_digest=None):
    """The in-process repeat of plan §4 step 3 over a bundle: no symlink and no special file, the regular files equal
    the `SHA256SUMS` path column exactly, every hash matches, and sha256(SHA256SUMS) == `expect_digest` when given."""
    try:
        st = os.lstat(path)
    except OSError as e:
        return [_finding(path, "bundle", "missing", error=str(e))]
    if not stat.S_ISDIR(st.st_mode):
        return [_finding(path, "bundle", "not_directory")]
    files, _dirs, out = _walk(path)
    try:
        raw, entries, digest = read_sums(path)
    except (NodeError, OSError) as e:
        return out + [_finding(os.path.join(path, SUMS), "bundle", "sums_invalid", error=str(e))]
    files.pop(SUMS, None)
    out.extend(_inventory(files, {rel: h for h, rel in entries}))
    if expect_digest is not None and digest != expect_digest:
        out.append(_finding(os.path.join(path, SUMS), "bundle", "digest_mismatch", digest=digest))
    return out


def _runtime_missing(top, entries):
    """`bundle.runtime_missing` over a bundle's or a release's SHA256SUMS entries (the release tree's paths: python/ and
    lima/ are installed elsewhere and hold none of the runtime inventory)."""
    def pins():
        return _read_regular(os.path.join(top, BU.GATE_PINS), MAX_RELEASE)

    def declaration():
        return _read_regular(os.path.join(top, BU.ADAPTER_DECLARATION_AT), MAX_RELEASE)
    return BU.runtime_missing([rel for _h, rel in entries], pins, declaration)


def _trees(layout, release, rid):
    """[(kind, bundle prefix, destination)] - python and Lima live outside the release, keyed by version (B6)."""
    t = [("install_python", "python/", layout.python_home(release["python_version"]))]
    if layout.platform == "darwin":
        t.append(("install_lima", "lima/", layout.lima_dir(release["lima_version"])))
    t.append(("install_release", "", layout.release_dir(rid)))
    return t


def _select(entries, prefix, platform, sums_hex):
    """{dest rel: (hex, bundle rel)} for one tree. The release tree gets everything outside python/ and lima/, plus
    `SHA256SUMS` itself (the installed release carries its own inventory)."""
    out = {}
    for h, rel in entries:
        if rel.startswith("lima/") and platform != "darwin":
            raise _unverified("a %s bundle carries lima/" % platform, path=rel)
        if prefix:
            if rel.startswith(prefix):
                out[rel[len(prefix):]] = (h, rel)
        elif not rel.startswith(("python/", "lima/")):
            out[rel] = (h, rel)
    if not prefix:
        out[SUMS] = (sums_hex, SUMS)
    return out


# ── provisioning commands (plan §4 steps 2-4) ───────────────────────────────────────────────────────
def provisioning_commands(layout, *, digest, bundle_src, operator="<operator>", authorized_by="<authorized-by>",
                          acceptance_profile=None):
    """The exact shell lines of plan §4 steps 2-4 for this platform. System binaries by absolute path; the inventory is
    compared against `SHA256SUMS` with `! -path ./SHA256SUMS` (stricter than `-name`: a planted `SHA256SUMS` deeper in
    the tree is still an extra file). `acceptance_profile` ("synthetic", WF-008C) is carried into the install line."""
    if acceptance_profile not in (None, "synthetic"):
        raise ValueError("acceptance_profile is None or 'synthetic'")
    if not isinstance(digest, str) or not _HEX64.match(digest):
        raise ValueError("digest must be 64 lowercase hex characters")
    q = shlex.quote
    mac = layout.platform == "darwin"
    inst, inc = layout.install_root, layout.incoming_dir
    dst = "%s/%s" % (inc, digest)
    rg = "root:" + layout.root_group
    sudo = "/usr/bin/sudo "
    sh = lambda cmd: sudo + "/bin/sh -c " + q("cd %s && %s" % (q(dst), cmd))   # noqa: E731
    shasum = SHASUM_BIN[layout.platform] + (" -a 256" if mac else "")
    lines = [
        sudo + "/bin/mkdir -p -m 0755 " + q(inst),
        sudo + "/bin/mkdir -p -m 0700 " + q(inc),
        sudo + "/usr/sbin/chown %s %s %s" % (rg, q(inst), q(inc)) if mac else sudo + "/bin/chown %s %s %s" % (rg, q(inst), q(inc)),
        sudo + "/bin/chmod 0755 " + q(inst),
        sudo + "/bin/chmod 0700 " + q(inc),
        sudo + "/bin/sh -c " + q("test ! -e %s" % q(dst)),
    ]
    if mac:
        lines += [sudo + "/usr/bin/ditto --noacl --noextattr --noqtn %s %s" % (q(bundle_src), q(dst)),
                  sudo + "/usr/sbin/chown -R %s %s" % (rg, q(dst)),
                  sudo + "/bin/chmod -R -N " + q(dst),
                  sudo + "/usr/bin/chflags -R 0 " + q(dst)]
    else:
        # NOT `--no-preserve=all`: "all" includes the mode, which would strip the executable bit from the bundled interpreter
        # (found by the first real Linux run, T9). Ownership, timestamps, xattrs (POSIX ACLs) and SELinux context are dropped.
        lines += [sudo + "/bin/cp -r --no-preserve=ownership,timestamps,xattr,context %s %s" % (q(bundle_src), q(dst)),
                  sudo + "/bin/chown -R %s %s" % (rg, q(dst))]
    lines += [
        sudo + "/bin/chmod -R go-w,ugo-s " + q(dst),
        sh('test -z "$(/usr/bin/find . -type l)"'),
        sh('test -z "$(/usr/bin/find . ! -type f ! -type d)"'),
        sh('test "$(/usr/bin/find . -type f ! -path ./%s | LC_ALL=C /usr/bin/sort)" = "$(/usr/bin/cut -c 67- %s)"' % (SUMS, SUMS)),
        sh("%s -c %s" % (shasum, SUMS)),
        sh('test "$(%s %s | /usr/bin/cut -c 1-64)" = %s' % (shasum, SUMS, digest)),
        sudo + "%s/python/bin/python3.13 -I -S -B %s/wellforge/forge-node.py install --bundle %s --expect-digest %s "
               "--operator %s --authorized-by %s%s"
               % (q(dst), q(dst), q(dst), digest, q(operator), q(authorized_by),
                  " --acceptance-profile synthetic" if acceptance_profile else ""),
    ]
    return lines


# ── steps ───────────────────────────────────────────────────────────────────────────────────────────
class Step:
    """One privileged operation as data."""
    __slots__ = ("kind", "args")

    def __init__(self, kind, **args):
        self.kind, self.args = kind, args

    def __eq__(self, other):
        return isinstance(other, Step) and (self.kind, self.args) == (other.kind, other.args)

    def __repr__(self):
        return "Step(%s)" % self.describe()

    def describe(self):
        def show(v):
            if isinstance(v, bytes):
                return "<%d bytes sha256:%s>" % (len(v), hashlib.sha256(v).hexdigest()[:16])
            return repr(v)
        return "%s %s" % (self.kind, " ".join("%s=%s" % (k, show(v)) for k, v in sorted(self.args.items())))


def _own(ids, owner, group):
    return {"owner": owner, "group": group, "uid": ids["owner"][owner], "gid": ids["group"][group]}


OPERATOR_ROLES = ("operator", "approver")


def operators_bytes(cfg):
    """`operators.json` (root 0644): the uids the autonomous scheduler's gateway authorizes, with their roles (plan §10,
    settled at T12 on WF-009's `forgesched.config.validate_operators` shape: `{"operators": [{"uid", "roles"}]}`, nothing
    else). The recorded operator gets both roles; more operators are added by an administrator editing this root-owned
    file (`verify` then reports the drift). Membership of the ops group grants transport only, never authorization."""
    op = cfg["operator"]
    return (json.dumps({"operators": [{"uid": op["uid"], "roles": list(OPERATOR_ROLES)}]}, indent=2, sort_keys=True)
            + "\n").encode()


def _definitions(layout, cfg, release, definitions):
    if definitions is None:
        from . import services
        definitions = services.render(layout, cfg, python_version=release["python_version"],
                                      lima_version=release["lima_version"] if layout.platform == "darwin" else None)
    want = set(layout.service_definitions.values())
    if set(definitions) != want:
        raise NodeError("service_definition_mismatch", "definitions do not cover exactly the layout's definition paths",
                        "render the definitions from the deployment configuration",
                        {"missing": sorted(want - set(definitions)), "unknown": sorted(set(definitions) - want)})
    return definitions


def plan(layout, bundle_dir, cfg, *, operator, ids, definitions=None, authorized_by=None, canary_image=None,
         runtime_id=RUNTIME_ID):
    """The ordered install steps (B8). Reads the bundle's `SHA256SUMS` and `release.json`; performs nothing."""
    cfg = CF.validate(cfg)
    if cfg["platform"] != layout.platform:
        raise NodeError("config_invalid", "the configuration is for %s" % cfg["platform"], "use this platform's configuration")
    if operator != cfg["operator"]["user"]:
        raise NodeError("config_invalid", "operator %r is not the configuration's" % operator, "name the configured operator")
    _raw, entries, digest = read_sums(bundle_dir)
    release = read_release(os.path.join(bundle_dir, RELEASE_JSON))
    rid = release_id(release, digest)
    missing = _runtime_missing(bundle_dir, entries)
    if missing:
        # WF-008C G-C: a bundle that lacks what the installed scheduler, supervisor or verification reads never installs
        raise _unverified("the bundle lacks files the installed node reads at runtime", missing=missing[:50],
                          count=len(missing))
    forbidden = BU.runtime_forbidden([rel for _h, rel in entries])
    if forbidden:
        raise _unverified("the bundle carries the harness's test doubles", forbidden=forbidden[:50], count=len(forbidden))
    if release["platform"] != layout.platform:
        raise _unverified("the bundle is for %s" % release["platform"])
    if rid != cfg["release_id"]:
        raise NodeError("config_invalid", "the configuration names release %s, the bundle is %s" % (cfg["release_id"], rid),
                        "write the configuration for this bundle", {"bundle": rid})
    defs = _definitions(layout, cfg, release, definitions)
    plat, svc, ops = layout.platform, cfg["service"], cfg["ops"]
    who = authorized_by or cfg["authorized_by"]
    steps = []
    if plat == "linux":
        # WF-008C amendment (image store): first, before anything changes, an EXISTING runtime is judged; one that may hold
        # resources under another image store is refused `image_store_migration_required` (imagestore.preflight_decision)
        steps.append(Step("image_store_preflight", data_root=layout.runtime_data_root, home=layout.home_dir,
                          config_path=layout.docker_daemon_config, socket=cfg["runtime"]["socket"], uid=svc["uid"],
                          gid=svc["gid"], user=svc["user"]))
    steps += [
        Step("ensure_group", name=svc["user"], gid=svc["gid"], role="service", platform=plat),
        Step("ensure_user", name=svc["user"], uid=svc["uid"], gid=svc["gid"], home=layout.home_dir, platform=plat),
        Step("ensure_group", name=ops["group"], gid=ops["gid"], role="ops", platform=plat),
        Step("add_member", group=ops["group"], user=operator, platform=plat),
    ]
    for e in layout.entries():
        if e.kind == "dir":
            steps.append(Step("mkdir", path=e.path, mode=e.mode, **_own(ids, e.owner, e.group)))
    exe = sorted(_executables(release))
    for kind, prefix, dest in _trees(layout, release, rid):
        steps.append(Step(kind, bundle=bundle_dir, digest=digest, prefix=prefix, dest=dest, executables=exe,
                          platform=plat, **_own(ids, "root", "root")))
    steps.append(Step("write_file", path=layout.node_config, content=CF.dumps(cfg), mode=0o644, **_own(ids, "root", "root")))
    steps.append(Step("write_file", path=layout.operators_config, content=operators_bytes(cfg), mode=0o644,
                      **_own(ids, "root", "root")))
    if plat == "linux":                          # the classic image store, read by dockerd through --config-file
        steps.append(Step("write_file", path=layout.docker_daemon_config, content=IS.daemon_config_bytes(), mode=0o644,
                          **_own(ids, "root", "root")))
    for path in sorted(defs):
        steps.append(Step("write_file", path=path, content=defs[path], mode=0o644, **_own(ids, "root", "root")))
    if plat == "linux":
        # WF-008C §7.60: the stop timeout of the service identity's user manager alone (never the user@ template)
        from . import egressguard as EG
        dropin = layout.p(EG.user_stop_dropin(svc["uid"]))
        steps.append(Step("mkdir", path=os.path.dirname(dropin), mode=0o755, **_own(ids, "root", "root")))
        steps.append(Step("write_file", path=dropin, content=EG.USER_STOP_DROPIN_TEXT.encode("utf-8"), mode=0o644,
                          **_own(ids, "root", "root")))
        # §7.64: the service identity's runtime directory is part of the guard (recreated on every guard restart)
        rdrop = layout.p(EG.runtime_dir_dropin(svc["uid"]))
        steps.append(Step("mkdir", path=os.path.dirname(rdrop), mode=0o755, **_own(ids, "root", "root")))
        steps.append(Step("write_file", path=rdrop, content=EG.RUNTIME_DIR_DROPIN_TEXT.encode("utf-8"), mode=0o644,
                          **_own(ids, "root", "root")))
    lima = {}
    if plat == "linux":
        steps.append(Step("copy_dmi", source=DMI_SOURCE, path=layout.product_uuid, mode=0o444, **_own(ids, "root", "root")))
    else:
        lv = release["lima_version"]
        lima = {"limactl": layout.limactl(lv), "lima_bin": layout.lima_dir(lv) + "/bin", "lima_home": layout.lima_home,
                "home": layout.home_dir}
        steps.append(Step("create_lima_instance", instance=LIMA_INSTANCE,
                          template=layout.release_dir(rid) + "/wellforge/config/node/lima/wellforge-node.yaml",
                          uid=svc["uid"], gid=svc["gid"], **lima))
    steps.append(Step("provision_node", state_dir=layout.state_dir, profile=PROFILE, service_uid=svc["uid"],
                      service_gid=svc["gid"], operator_uid=cfg["operator"]["uid"],
                      interpreter=layout.python(release["python_version"]), git=layout.git, git_exec_path=layout.git_exec_path,
                      vm_disk=layout.vm_disk, authorized_by=who))
    defs_by_key = layout.service_definitions
    if plat == "darwin":
        steps.append(Step("load_service", key="lima_plist", path=defs_by_key["lima_plist"], label=LIMA_LABEL, scope="system",
                          platform=plat))
    else:
        # WF-008C D1 amendment (2026-12-22): the egress guard is loaded, enforced and verified BEFORE the service identity's
        # user manager first starts (linger): dockerd, slirp4netns and every container only ever run under it. A guard that
        # cannot be established fails the install here (its unit fails; nothing that requires it starts).
        steps.append(Step("load_service", key="egress_guard_unit", path=defs_by_key["egress_guard_unit"],
                          label=LINUX_UNITS["egress_guard_unit"], scope="system", platform=plat))
        steps.append(Step("load_service", key="egress_guard_timer", path=defs_by_key["egress_guard_timer"],
                          label=LINUX_UNITS["egress_guard_timer"], scope="system", platform=plat))
        steps.append(Step("enable_linger", user=svc["user"]))
        steps.append(Step("load_service", key="docker_user_unit", path=defs_by_key["docker_user_unit"],
                          label=LINUX_UNITS["docker_user_unit"], scope="user", user=svc["user"], platform=plat))
        # the EFFECTIVE store, through the daemon itself (never the file): anything but classic fails the install here
        steps.append(Step("require_image_store", socket=cfg["runtime"]["socket"], uid=svc["uid"], gid=svc["gid"]))
    if canary_image is not None:                 # one-shot: the canary Id is already in the runtime (A13)
        steps += activation_steps(layout, cfg, release, ids=ids, canary_image=canary_image, authorized_by=who,
                                  runtime_id=runtime_id)
    return steps


def activation_steps(layout, cfg, release, *, ids, canary_image, authorized_by, runtime_id=RUNTIME_ID):
    """Register the runtime with WF-008A (the canary is an image Id ALREADY in the node's own daemon), then load the
    control-plane service (decision A13). Separate from `plan` because on a fresh node the daemon only exists once
    `install` has started it: install, `credential set`, `image pull` as the service identity, then `register-runtime`."""
    if not isinstance(canary_image, str) or not canary_image:
        raise NodeError("config_invalid", "registering the runtime needs the canary image Id (sha256:<Id>)",
                        "pull the authorized worker image first (forge-node image pull) and pass its Id")
    plat, svc, rid, who = layout.platform, cfg["service"], cfg["release_id"], authorized_by
    defs_by_key = layout.service_definitions
    steps = []
    steps.append(Step("register_runtime", python=layout.python(release["python_version"]),
                      script=layout.release_dir(rid) + "/wellforge/forge-worker.py", state_dir=layout.state_dir,
                      runtime_id=runtime_id, socket=cfg["runtime"]["socket"], canary_image=canary_image,
                      authorized_by=who, data_root=layout.runtime_data_root, uid=svc["uid"], gid=svc["gid"]))
    if plat == "linux":
        steps.append(Step("load_service", key="tmpfiles", path=defs_by_key["tmpfiles"], label=None, scope="tmpfiles",
                          platform=plat, ipc=layout.ipc_dir, **_own(ids, "service", "ops")))
        steps.append(Step("load_service", key="node_unit", path=defs_by_key["node_unit"], label=LINUX_UNITS["node_unit"],
                          scope="system", platform=plat))
    else:
        steps.append(Step("load_service", key="node_plist", path=defs_by_key["node_plist"], label=SERVICE_LABEL,
                          scope="system", platform=plat))
    return steps


def register(layout, cfg, executor, *, ids, canary_image, authorized_by=None, runtime_id=RUNTIME_ID):
    """`forge-node register-runtime` (root): the activation steps for the INSTALLED release (its protected
    release.json, never a bundle)."""
    cfg = CF.validate(cfg)
    release = read_release(os.path.join(layout.release_dir(cfg["release_id"]), RELEASE_JSON))
    if release.get("platform") != layout.platform:
        raise _unsafe("the installed release is for another platform", platform=release.get("platform"))
    return apply(activation_steps(layout, cfg, release, ids=ids, canary_image=canary_image,
                                  authorized_by=authorized_by or cfg["authorized_by"], runtime_id=runtime_id), executor)


def uninstall_plan(layout, cfg, *, purge_state=False):
    """Unload, remove the definitions and the installed trees, remove the identities. The state and the deployment
    configuration stay (a reinstall gets the same ids: N12) unless `purge_state`, which first requires quiescence."""
    cfg = CF.validate(cfg)
    plat, svc, ops = layout.platform, cfg["service"], cfg["ops"]
    d = layout.service_definitions
    steps = []
    if purge_state:
        steps.append(Step("require_quiescent", state_dir=layout.state_dir, uid=svc["uid"], gid=svc["gid"]))
    if plat == "darwin":
        steps += [Step("unload_service", key="node_plist", label=SERVICE_LABEL, scope="system", platform=plat),
                  Step("unload_service", key="lima_plist", label=LIMA_LABEL, scope="system", platform=plat)]
        lv_dirs = layout.install_root + "/lima"
        steps.append(Step("delete_lima_instance", instance=LIMA_INSTANCE, lima_home=layout.lima_home, home=layout.home_dir,
                          lima_root=lv_dirs, uid=svc["uid"], gid=svc["gid"]))
    else:
        steps += [Step("unload_service", key="node_unit", label=LINUX_UNITS["node_unit"], scope="system", platform=plat),
                  Step("unload_service", key="docker_user_unit", label=LINUX_UNITS["docker_user_unit"], scope="user",
                       user=svc["user"], platform=plat),
                  Step("disable_linger", user=svc["user"]),
                  # the guard goes last, once nothing of the service identity runs, and its table with it
                  Step("unload_service", key="egress_guard_timer", label=LINUX_UNITS["egress_guard_timer"], scope="system",
                       platform=plat),
                  Step("unload_service", key="egress_guard_unit", label=LINUX_UNITS["egress_guard_unit"], scope="system",
                       platform=plat),
                  Step("remove_egress_guard", uid=svc["uid"])]
        from . import egressguard as EG
        dropin = layout.p(EG.user_stop_dropin(svc["uid"]))
        # only our file, then the directory only if nothing else is in it (an administrator's own drop-ins stay); the
        # failed-closed marker (/var/lib/wellforge-egress-guard) is never removed: a reinstall stays failed closed (§7.60)
        steps += [Step("remove_path", path=dropin), Step("remove_empty_dir", path=os.path.dirname(dropin))]
        rdrop = layout.p(EG.runtime_dir_dropin(svc["uid"]))
        steps += [Step("remove_path", path=rdrop), Step("remove_empty_dir", path=os.path.dirname(rdrop))]
    for key in sorted(d):
        steps.append(Step("remove_path", path=d[key]))
    if plat == "linux":
        steps.append(Step("remove_path", path=layout.ipc_dir))      # created by tmpfiles at boot, not by us: nothing else removes it
    # WF-008C A1: one-shot attempt authorizations never survive an uninstall (a reinstall must not inherit an unconsumed
    # one). The egress catalogue is configuration like deployment.json: it stays, unless the state is purged with etc.
    steps.append(Step("remove_path", path=layout.authorizations_dir))
    for p in (layout.releases_dir, layout.install_root + "/python", layout.incoming_dir) + \
            ((layout.install_root + "/lima",) if plat == "darwin" else ()):
        steps.append(Step("remove_path", path=p))
    if purge_state:
        steps.append(Step("remove_path", path=layout.data_root))
        steps.append(Step("remove_path", path=layout.etc_dir))
        if plat == "darwin":
            steps.append(Step("remove_path", path=layout.bootstrap_log_dir))
        steps.append(Step("remove_path", path=layout.install_root))
    steps += [Step("remove_user", name=svc["user"], platform=plat),
              Step("remove_group", name=svc["user"], platform=plat),
              Step("remove_group", name=ops["group"], platform=plat)]
    return steps


def apply(steps, executor):
    """Run each step through `executor`; [(kind, outcome)]. The first refusal stops the run."""
    return [(s.kind, executor.run(s)) for s in steps]


def install(layout, bundle_dir, cfg, executor, *, operator, ids, expect_digest, **kw):
    """The in-process bundle re-check (defence in depth: plan §4 step 3 is the root of trust), then plan + apply."""
    findings = verify_bundle_dir(bundle_dir, expect_digest)
    if findings:
        raise _unverified("the bundle does not verify: %s" % findings[0]["reason"], findings=findings[:20], count=len(findings))
    return apply(plan(layout, bundle_dir, cfg, operator=operator, ids=ids, **kw), executor)


# ── node provisioning (shared by both executors; runs as the service identity) ───────────────────────
def provision_or_match(args, *, reader=None, owners=None, allow_sticky=False):
    """WF-008A `node.provision(profile="autonomous_isolated")`, or - when `node.json` already exists - proof that it is
    this deployment's node (same profile, ids, interpreter and git): 'provisioned' | 'exists'."""
    from forgeworker import node as N
    if os.path.lexists(os.path.join(args["state_dir"], N.NODE_FILE)):
        rec = N.load(args["state_dir"], owners=owners, allow_sticky=allow_sticky).record
        if (rec["profile"], rec["service_uid"], rec["operator_uid"]) != (PROFILE, args["service_uid"], args["operator_uid"]):
            raise ID._conflict("node.json belongs to another profile or identity", node=rec["node_uuid"])
        if rec["interpreter"] != args["interpreter"]:
            raise LC._incompatible("node.json pins another interpreter", "interpreter_change", recorded=rec["interpreter"])
        if (rec.get("git"), rec.get("git_exec_path")) != (args["git"], args["git_exec_path"]):
            raise _unsafe("node.json records another git", recorded=rec.get("git"))
        return "exists"
    N.provision(args["state_dir"], profile=PROFILE, service_uid=args["service_uid"], operator_uid=args["operator_uid"],
                interpreter=args["interpreter"], git=args["git"], git_exec_path=args["git_exec_path"],
                vm_disk=args["vm_disk"], authorized_by=args["authorized_by"], reader=reader, owners=owners,
                allow_sticky=allow_sticky)
    return "provisioned"


def _exercise_darwin_layers():
    """The macOS layer readers step 25 uses (physical host, OS install), read once as root BEFORE the child drops.
    Read-only system calls; whatever they load (ctypes and the interpreter's own lazy helpers, which differ between
    Python versions) is then loaded while the staging tree is still reachable (A16)."""
    from forgeworker import node as N
    layers = N.default_layers("darwin")
    layers.physical_host()
    layers.os_install()


def provision_in_child(args, *, platform=None, **kw):
    """Step 25 as the service identity: `provision_or_match` in a dropped child, prepared on macOS (A16)."""
    platform = sys.platform if platform is None else platform
    prepare = _exercise_darwin_layers if platform == "darwin" else None
    return LC.call_as_service(args["service_uid"], args["service_gid"], lambda: provision_or_match(args, **kw),
                              prepare=prepare)


def record_runtime_in_node(state_dir, runtime_id, *, owners=None, allow_sticky=False):
    """Record a registered runtime in `node.json` (WF-008A `Node.register_runtime`): the control plane's service looks its runtime
    up THERE (service.py `_open_runtime`), while `forge-worker runtime register` writes only the runtime's own ledger
    (found by the first real Linux run, T9: the service refused `not_registered`). Runs as the service identity. The daemon id
    and the endpoint come from the ledger the registration just wrote."""
    from forgeworker import node as N
    node = N.load(state_dir, owners=owners, allow_sticky=allow_sticky)
    if any(r["runtime_id"] == runtime_id for r in node.record["runtimes"]):
        return "exists"
    rec = json.loads(_read_regular(os.path.join(state_dir, "runtimes", runtime_id, "runtime.json"), MAX_RELEASE).decode("utf-8"))
    node.register_runtime(runtime_id, daemon_id=rec["daemon_id"], endpoint=rec["endpoint"])
    return "recorded"


# ── executors ───────────────────────────────────────────────────────────────────────────────────────
class _Executor:
    """File operations shared by both executors; subclasses supply `_cmd` and the ownership mapping."""

    def __init__(self, root=""):
        self.root = root

    # numbers for a symbolic owner/group: the step's own (real) or the staging mapping
    def _ids(self, a):
        return a["uid"], a["gid"]

    def _guard(self, path):
        if not isinstance(path, str) or not os.path.isabs(path) or os.path.normpath(path) != path:
            raise _unsafe("not an absolute, normalized path: %r" % (path,))
        if self.root and not path.startswith(self.root + "/"):
            raise _unsafe("staging refuses a path outside its root: %s" % path, path=path)
        return path

    def _parent(self, path):
        parent = os.path.dirname(path)
        if self.root and not os.path.isdir(parent):
            os.makedirs(parent, 0o755)          # staging only: system directories (/etc/systemd/system, ...) exist on hosts
        return parent

    def run(self, step):
        fn = getattr(self, "_do_" + step.kind, None)
        if fn is None:
            raise ValueError("unknown step kind %r" % step.kind)
        return fn(**step.args)

    # mkdir: exists as a real directory (never a symlink) with exactly this owner, group and mode
    def _do_mkdir(self, path, mode, owner, group, uid, gid):
        self._guard(path)
        uid, gid = self._ids({"owner": owner, "group": group, "uid": uid, "gid": gid})
        made = False
        if not os.path.lexists(path):
            self._parent(path)
            os.mkdir(path, 0o700)
            made = True
        try:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError as e:
            raise _unsafe("%s exists and is not a directory (%s)" % (path, e.strerror), path=path) from None
        try:
            st = os.fstat(fd)
            if (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) != (uid, gid, mode):
                os.fchown(fd, uid, gid)
                os.fchmod(fd, mode)
                st = os.fstat(fd)
            if (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) != (uid, gid, mode):
                raise _unsafe("%s did not take owner/mode" % path, path=path)
        finally:
            os.close(fd)
        return "created" if made else "exists"

    def _write_atomic(self, path, content, uid, gid, mode):
        parent = self._parent(path)
        try:
            st = os.lstat(path)
            if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) == (uid, gid, mode) \
                    and st.st_size == len(content) and _read_regular(path, len(content)) == content:
                return "exists"
        except FileNotFoundError:
            pass
        except NodeError:
            pass
        tmp = os.path.join(parent, ".%s.tmp-%s" % (os.path.basename(path), secrets.token_hex(6)))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            try:
                os.fchown(fd, uid, gid)
                os.fchmod(fd, mode)
                view = memoryview(content)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.rename(tmp, path)               # replaces a planted symlink itself, never its target
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return "written"

    def _do_write_file(self, path, content, mode, owner, group, uid, gid):
        self._guard(path)
        uid, gid = self._ids({"owner": owner, "group": group, "uid": uid, "gid": gid})
        return self._write_atomic(path, content, uid, gid, mode)

    # install_python / install_lima / install_release: copy (hashing what is written), canonical modes, atomic rename
    def _install_tree(self, bundle, digest, prefix, dest, executables, platform, owner, group, uid, gid):
        self._guard(dest)
        uid, gid = self._ids({"owner": owner, "group": group, "uid": uid, "gid": gid})
        raw = _read_regular(os.path.join(bundle, SUMS), MAX_SUMS)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise _unverified("the bundle's SHA256SUMS changed since the plan", bundle=bundle)
        sel = _select(parse_sums(raw), prefix, platform, digest)
        exe = set(executables)
        mode_of = {r: (0o755 if b in exe else 0o644) for r, (_h, b) in sel.items()}
        if os.path.lexists(dest):
            bad = _tree_findings(dest, {r: h for r, (h, _b) in sel.items()}, mode_of, uid, gid, None)
            if bad:
                raise _unsafe("%s exists and differs from the bundle (%s); remove it deliberately" % (dest, bad[0]["reason"]),
                              path=dest, findings=bad[:20])
            return "exists"
        parent = self._parent(dest)
        tmp = os.path.join(parent, ".%s.tmp-%s" % (os.path.basename(dest), secrets.token_hex(6)))
        os.mkdir(tmp, 0o700)
        try:
            dirs = {""}
            for rel in sorted(sel):
                h, brel = sel[rel]
                d = os.path.dirname(rel)
                while d not in dirs:
                    os.makedirs(os.path.join(tmp, d), 0o700, exist_ok=True)
                    dirs.add(d)
                    d = os.path.dirname(d)
                src = os.path.join(bundle, brel) if brel != SUMS else None
                self._copy(src, raw if src is None else None, os.path.join(tmp, rel), h, uid, gid, mode_of[rel])
            for d in sorted(dirs, key=len, reverse=True):
                p = os.path.join(tmp, d) if d else tmp
                os.chown(p, uid, gid, follow_symlinks=False)
                os.chmod(p, 0o755)
            os.rename(tmp, dest)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        return "installed"

    _do_install_python = _do_install_lima = _do_install_release = _install_tree

    @staticmethod
    def _copy(src, data, dst, want, uid, gid, mode):
        h = hashlib.sha256()
        out = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            if data is not None:
                h.update(data)
                os.write(out, data)
            else:
                fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise _unverified("%s is not a regular file" % src, path=src)
                    while True:
                        b = os.read(fd, 1 << 20)
                        if not b:
                            break
                        h.update(b)
                        view = memoryview(b)
                        while view:
                            view = view[os.write(out, view):]
                finally:
                    os.close(fd)
            if h.hexdigest() != want:
                raise _unverified("%s does not match SHA256SUMS" % (src or SUMS), path=src or SUMS)
            os.fchown(out, uid, gid)
            os.fchmod(out, mode)
            os.fsync(out)
        finally:
            os.close(out)

    def _do_remove_empty_dir(self, path):
        self._guard(path)
        if not os.path.lexists(path):
            return "absent"
        st = os.lstat(path)
        if not stat.S_ISDIR(st.st_mode) or os.listdir(path):
            return "kept"
        os.rmdir(path)
        return "removed"

    def _do_remove_path(self, path):
        self._guard(path)
        if not os.path.lexists(path):
            return "absent"
        st = os.lstat(path)
        if stat.S_ISDIR(st.st_mode):
            shutil.rmtree(path)
        else:
            os.unlink(path)
        return "removed"

    # identities: check, act, re-check
    def _accounts(self):
        raise NotImplementedError

    def _identity(self, check, cmds, platform, names):
        if check(self._accounts()) == "match":
            return "exists"
        for argv in cmds:                                  # the mutation runs once; only the observation is repeated
            self._cmd(argv)
        self._recheck(check, platform, names)
        return "created"

    def _fresh_accounts(self, platform, names, timeout_s):
        """The account database as a process started now sees it (RealExecutor on macOS); here: `_accounts()`."""
        return self._accounts()

    def _recheck(self, check, platform, names, *, clock=time.monotonic, sleep=time.sleep):
        wait_s = RECHECK_S[platform]
        end = clock() + wait_s
        while True:
            left = max(end - clock(), 0.0)
            if check(self._fresh_accounts(platform, names, min(FRESH_READER_TIMEOUT_S, max(left, 0.25)))) == "match":
                return                                     # a conflict raised from check() above, never retried
            if clock() >= end:
                raise NodeError("identity_unverifiable", "the identity is not visible after creation",
                                "check the account database, then re-run", {"names": list(names), "waited_s": wait_s})
            sleep(RECHECK_POLL_S)

    def _do_ensure_group(self, name, gid, role, platform):
        return self._identity(lambda a: ID.group_state(a, name, gid), ID.group_commands(platform, name, gid, role),
                              platform, [name])

    def _do_ensure_user(self, name, uid, gid, home, platform):
        return self._identity(lambda a: ID.user_state(a, platform, name, uid, gid, home),
                              ID.user_commands(platform, name, uid, gid, home), platform, [name])

    def _do_add_member(self, group, user, platform):
        return self._identity(lambda a: ID.member_state(a, group, user), ID.member_commands(platform, group, user),
                              platform, [group])

    def _do_remove_user(self, name, platform):
        if self._accounts().user(name) is None:
            return "absent"
        for argv in ID.remove_user_commands(platform, name):
            self._cmd(argv)
        return "removed"

    def _do_remove_group(self, name, platform):
        if self._accounts().group(name) is None:
            return "absent"
        for argv in ID.remove_group_commands(platform, name):
            self._cmd(argv)
        return "removed"

    def _do_enable_linger(self, user):
        for argv in ID.linger_commands(user):
            self._cmd(argv)
        return "enabled"

    def _do_disable_linger(self, user):
        for argv in ID.linger_commands(user, enable=False):
            self._cmd(argv, ok=None)
        self._settle(user)
        return "disabled"

    def _settle(self, user):
        """Wait until the account owns no process (RealExecutor); staging has none."""

    # service managers
    def _loaded(self, label):
        return self._cmd([LAUNCHCTL, "print", "system/" + label], ok=None) == 0

    def _do_load_service(self, key, path, label, scope, platform, user=None, ipc=None, owner=None, group=None, uid=None, gid=None):
        if platform == "darwin":
            if self._loaded(label):
                return "loaded"
            self._cmd([LAUNCHCTL, "bootstrap", "system", path])
        elif scope == "tmpfiles":
            self._cmd([SYSTEMD_TMPFILES, "--create", path])
        elif scope == "user":
            self._cmd([SYSTEMCTL, "--global", "enable", label])
            # a reinstall rewrote the unit (WF-008C: --config-file): the user manager must read it before the start
            self._cmd([SYSTEMCTL, "--user", "--machine=%s@.host" % user, "daemon-reload"])
            self._cmd([SYSTEMCTL, "--user", "--machine=%s@.host" % user, "start", label])
        else:
            self._cmd([SYSTEMCTL, "daemon-reload"])
            self._cmd([SYSTEMCTL, "enable", "--now", label])
        return "loaded"

    def _do_unload_service(self, key, label, scope, platform, user=None):
        if platform == "darwin":
            if not self._loaded(label):
                return "absent"
            self._cmd([LAUNCHCTL, "bootout", "system/" + label])
        elif scope == "user":
            self._cmd([SYSTEMCTL, "--user", "--machine=%s@.host" % user, "stop", label], ok=None)
            self._cmd([SYSTEMCTL, "--global", "disable", label], ok=None)
        else:
            self._cmd([SYSTEMCTL, "disable", "--now", label], ok=None)
        return "unloaded"

    def _do_remove_egress_guard(self, uid):
        """The guard's table, after its units and the whole service identity are stopped (uninstall only). The user
        manager is stopped once more first: a login session can keep it alive after linger is off (security re-review I2).
        The guard's systemd-resolved drop-in goes with it."""
        from . import egressguard as EG
        self._cmd([SYSTEMCTL, "stop", "user@%d.service" % uid], ok=None)
        if self._nft_present():                  # nft absent (never installed / removed): no table to delete (re-review L4)
            rc = self._cmd([EG.NFT, "delete", "table", EG.FAMILY, EG.TABLE], ok=None)
        else:
            rc = 1
        dropin = self._guard((self.root + EG.RESOLVED_DROPIN) if self.root else EG.RESOLVED_DROPIN)
        if os.path.lexists(dropin):
            os.unlink(dropin)
            self._cmd([SYSTEMCTL, "restart", "systemd-resolved.service"], ok=None)
        return "removed" if rc == 0 else "absent"

    def _nft_present(self):
        """Staging (a root prefix) always records the delete; a real host deletes only when nft exists."""
        from . import egressguard as EG
        return bool(self.root) or os.path.exists(EG.NFT)

    # the runtime's image store (WF-008C amendment; forgenode/imagestore.py)
    def _image_store_observe(self, socket, uid, gid, resources, wait_s=0.0):
        raise NotImplementedError

    def _data_root_state(self, data_root, home, uid, gid):
        raise NotImplementedError

    def _config_matches(self, config_path):
        if not os.path.lexists(config_path):
            return False
        try:
            return _read_regular(config_path, len(IS.daemon_config_bytes()) + 1) == IS.daemon_config_bytes()
        except (NodeError, OSError):
            return False

    def _do_image_store_preflight(self, data_root, home, config_path, socket, uid, gid, user):
        state = self._data_root_state(data_root, home, uid, gid)
        matches = state == "present" and self._config_matches(config_path)
        obs = (self._image_store_observe(socket, uid, gid, True)
               if state == "present" and not matches else None)
        decision = IS.preflight_decision(state, matches, obs)
        if decision == "switch_empty":            # an EMPTY runtime under another store: stop it, the new unit starts it
            self._cmd([SYSTEMCTL, "--user", "--machine=%s@.host" % user, "stop", LINUX_UNITS["docker_user_unit"]])
        return decision

    def _do_require_image_store(self, socket, uid, gid):
        IS.require(self._image_store_observe(socket, uid, gid, False, IS.READY_WAIT_S))
        return "classic"

    @staticmethod
    def lima_env(lima_bin, lima_home, home):
        """The fixed environment `limactl` gets (N8): never the caller's."""
        return {"HOME": home, "LIMA_HOME": lima_home, "PATH": lima_bin + ":" + SYSTEM_PATH}


class StagingExecutor(_Executor):
    """File operations under `layout_root`, owned by the test uid/gid (`layout.staging_ids()`); identity and
    service-manager commands recorded in `self.commands` as (argv, run-as uid or None, env or None), never run.

    Injected: `accounts` (the account database the identity steps check; default: empty, so they are recorded),
    `layers` (WF-008A identity layers for `provision_node`, run in-process), `dmi_uuid` (what `copy_dmi` writes)."""

    def __init__(self, layout_root, *, accounts=None, layers=None, dmi_uuid="00000000-0000-4000-8000-000000000000",
                 runtime=None):
        if not layout_root or not os.path.isabs(layout_root) or layout_root == "/":
            raise ValueError("a staging executor needs an absolute staging root other than /")
        super().__init__(root=layout_root)
        self.ids = staging_ids()
        self.accounts = accounts if accounts is not None else ID.Snapshot()
        self.layers = layers
        self.dmi_uuid = dmi_uuid
        # `runtime(resources) -> observation` (imagestore.observe's shape) stands for the node's daemon; None: no daemon
        # in staging, so the effective-store step is recorded as not checked and an existing runtime is not inspectable
        self.runtime = runtime
        self.commands = []

    def _ids(self, a):
        return self.ids["owner"][a["owner"]], self.ids["group"][a["group"]]

    def _accounts(self):
        return self.accounts

    def _recheck(self, check, platform, names, **kw):
        return None                                   # nothing was run: the snapshot cannot change

    def _cmd(self, argv, uid=None, env=None, ok=(0,)):
        if not os.path.isabs(argv[0]):
            raise ValueError("commands run by absolute path only: %r" % argv[0])
        self.commands.append((list(argv), uid, env))
        return 1 if argv[:2] == [LAUNCHCTL, "print"] else 0          # "not loaded" in staging

    def _do_load_service(self, key, path, label, scope, platform, **kw):
        out = super()._do_load_service(key, path, label, scope, platform, **kw)
        if scope == "tmpfiles":                       # what systemd-tmpfiles would create: d /run/wellforge 2750 svc ops
            self._do_mkdir(kw["ipc"], 0o2750, kw["owner"], kw["group"], kw["uid"], kw["gid"])
        return out

    def _do_copy_dmi(self, source, path, mode, owner, group, uid, gid):
        self._guard(path)
        return self._write_atomic(path, (self.dmi_uuid + "\n").encode(), *self._ids({"owner": owner, "group": group}), mode)

    def _data_root_state(self, data_root, home, uid, gid):
        self._guard(data_root)
        return IS.data_root_state(data_root)

    def _image_store_observe(self, socket, uid, gid, resources, wait_s=0.0):
        if self.runtime is None:
            return {"reachable": False, "error": "staging_no_daemon"}
        return self.runtime(resources)

    def _do_require_image_store(self, socket, uid, gid):
        if self.runtime is None:
            self.commands.append((["<image-store-check>", socket], uid, None))
            return "not_checked"
        return super()._do_require_image_store(socket, uid, gid)

    def _do_create_lima_instance(self, instance, template, limactl, lima_bin, lima_home, home, uid, gid):
        self._guard(lima_home)
        self._cmd([limactl, "create", "--tty=false", "--name=" + instance, template], uid=uid,
                  env=self.lima_env(lima_bin, lima_home, home))
        disk = os.path.join(lima_home, instance, "disk")
        if not os.path.lexists(disk):               # what `limactl create` leaves: the instance disk provision records
            os.makedirs(os.path.dirname(disk), 0o700, exist_ok=True)
            with open(disk, "xb"):
                pass
        return "created"

    def _do_delete_lima_instance(self, instance, lima_home, home, lima_root, uid, gid):
        self._cmd([lima_root + "/<version>/bin/limactl", "delete", "--force", instance], uid=uid)
        return "deleted"

    def _do_provision_node(self, **args):
        self._guard(args["state_dir"])
        return provision_or_match(args, reader=self.layers, owners={0, os.geteuid()}, allow_sticky=True)

    def _do_register_runtime(self, python, script, state_dir, runtime_id, socket, canary_image, authorized_by, data_root,
                             uid, gid):
        self._cmd(_register_argv(python, script, state_dir, runtime_id, socket, canary_image or "<canary-image>",
                                 authorized_by, data_root, uid), uid=uid, env={})
        return "recorded"

    def _do_require_quiescent(self, state_dir, uid, gid):
        LC.check_quiescent(state_dir, store_paths=LC.store_paths(state_dir))
        return "quiescent"


def fresh_accounts(names, *, python=None, timeout_s=FRESH_READER_TIMEOUT_S, run=subprocess.run):
    """`identity.Fresh` read by a new process: this interpreter (the one the first stage verified) by absolute path,
    `-I -S -B`, an empty environment, stdin /dev/null, cwd /, bounded. Any failure is `identity_unverifiable`."""
    import sys
    argv = ID.fresh_reader_argv(sys.executable if python is None else python, names)
    try:
        r = run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={}, close_fds=True,
                cwd="/", timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise NodeError("identity_unverifiable", "the fresh account re-check did not run: %s" % type(e).__name__,
                        "check the account database, then re-run") from None
    if r.returncode != 0:
        raise NodeError("identity_unverifiable", "the fresh account re-check exited %d" % r.returncode,
                        "check the account database, then re-run")
    return ID.parse_fresh(r.stdout.decode("utf-8", "replace"), names)


def _register_argv(python, script, state_dir, runtime_id, socket, canary_image, authorized_by, data_root, uid):
    return [python, "-I", "-S", "-B", script, "runtime", "register", runtime_id, "--state-dir", state_dir, "--socket", socket,
            "--canary-image", canary_image, "--authorized-by", authorized_by, "--trusted-peer", str(uid),
            "--data-root", data_root]


class RealExecutor(_Executor):
    """Runs the steps on this host. Refuses unless euid is 0. Commands: fixed absolute binaries, stdin /dev/null, an
    empty environment (limactl: the fixed `lima_env`), bounded; as the service identity where the step says so."""

    def __init__(self, *, timeout_s=TIMEOUT_S):
        if os.geteuid() != 0:
            raise NodeError("not_root", "installing needs root", "run the provisioning command with sudo")
        super().__init__(root="")
        self.timeout_s = timeout_s

    def run(self, step):
        if os.geteuid() != 0:
            raise NodeError("not_root", "installing needs root", "run the provisioning command with sudo")
        return super().run(step)

    def _accounts(self):
        return ID.SystemAccounts()

    def _fresh_accounts(self, platform, names, timeout_s):
        if platform != "darwin":
            return ID.SystemAccounts()                 # Linux: unchanged, the in-process view
        return fresh_accounts(names, timeout_s=timeout_s)

    def _cmd(self, argv, uid=None, gid=None, env=None, ok=(0,), timeout=None):
        if not os.path.isabs(argv[0]):
            raise ValueError("commands run by absolute path only: %r" % argv[0])
        kw = {}
        if uid is not None:
            kw = {"user": uid, "group": gid, "extra_groups": []}
        try:
            r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env=dict(env or {}), close_fds=True, cwd="/", timeout=timeout or self.timeout_s, **kw)
        except subprocess.TimeoutExpired:
            raise _unsafe("%s did not finish within its bound" % argv[0], argv0=argv[0]) from None
        if ok is not None and r.returncode not in ok:
            raise _unsafe("%s %s exited %d" % (argv[0], argv[1] if len(argv) > 1 else "", r.returncode), argv0=argv[0],
                          stderr=r.stderr[-400:].decode("utf-8", "replace"))
        return r.returncode

    def _settle(self, user, *, timeout_s=30):
        import pwd
        import time
        try:
            uid = pwd.getpwnam(user).pw_uid
        except KeyError:
            return
        end = time.monotonic() + timeout_s
        while True:
            left = []
            for name in os.listdir("/proc"):
                if name.isdigit():
                    try:
                        if os.stat("/proc/" + name).st_uid == uid:
                            left.append(name)
                    except OSError:
                        pass
            if not left:
                return
            if time.monotonic() > end:
                raise _unsafe("processes of %s are still running after the user manager was ended" % user, pids=left[:10])
            time.sleep(0.5)

    def _do_copy_dmi(self, source, path, mode, owner, group, uid, gid):
        self._guard(path)
        raw = _read_regular(source, 256, trust_size=False).decode("ascii", "replace").strip()   # sysfs: st_size is 4096
        if not _UUID.match(raw):
            raise NodeError("identity_unverifiable", "%s is not a UUID" % source, "check the host's DMI data")
        return self._write_atomic(path, (raw.lower() + "\n").encode(), uid, gid, mode)

    def _do_create_lima_instance(self, instance, template, limactl, lima_bin, lima_home, home, uid, gid):
        if os.path.lexists(os.path.join(lima_home, instance, "lima.yaml")):
            return "exists"
        self._cmd([limactl, "create", "--tty=false", "--name=" + instance, template], uid=uid, gid=gid,
                  env=self.lima_env(lima_bin, lima_home, home), timeout=LIMA_CREATE_TIMEOUT_S)
        return "created"

    def _do_delete_lima_instance(self, instance, lima_home, home, lima_root, uid, gid):
        if not os.path.lexists(os.path.join(lima_home, instance)):
            return "absent"
        versions = sorted(os.listdir(lima_root)) if os.path.isdir(lima_root) else []
        if not versions:
            raise _unsafe("no installed limactl to delete the instance with", lima_root=lima_root)
        lima_bin = os.path.join(lima_root, versions[-1], "bin")
        self._cmd([lima_bin + "/limactl", "delete", "--force", instance], uid=uid, gid=gid,
                  env=self.lima_env(lima_bin, lima_home, home))
        return "deleted"

    def _do_provision_node(self, **args):
        return provision_in_child(args)

    def _data_root_state(self, data_root, home, uid, gid):
        if not os.path.lexists(home):
            return "absent"                            # a fresh node: no service-owned tree to look into yet
        return LC.call_as_service(uid, gid, lambda: IS.data_root_state(data_root))

    def _image_store_observe(self, socket, uid, gid, resources, wait_s=0.0):
        return IS.probe(socket, uid, gid, resources=resources, wait_s=wait_s)

    def _do_register_runtime(self, python, script, state_dir, runtime_id, socket, canary_image, authorized_by, data_root,
                             uid, gid):
        if not canary_image:
            raise NodeError("config_invalid", "registering the runtime needs the canary image digest (sha256:<Id>)",
                            "pull the worker image first, then pass its digest")

        def registered():
            from forgeworker import node as N
            return any(r["runtime_id"] == runtime_id for r in N.load(state_dir).record["runtimes"])
        if LC.call_as_service(uid, gid, registered):
            return "exists"
        self._cmd(_register_argv(python, script, state_dir, runtime_id, socket, canary_image, authorized_by, data_root, uid),
                  uid=uid, gid=gid, env={})
        LC.call_as_service(uid, gid, lambda: record_runtime_in_node(state_dir, runtime_id))
        return "registered"

    def _do_require_quiescent(self, state_dir, uid, gid):
        def check():
            LC.check_quiescent(state_dir, store_paths=LC.store_paths(state_dir))
        LC.call_as_service(uid, gid, check)
        return "quiescent"


# ── verify ──────────────────────────────────────────────────────────────────────────────────────────
def _tree_findings(top, expected, mode_of, uid, gid, policy):
    """Inventory + hashes + exact owner/group/mode of every file (mode_of) and directory (0755); with `policy`, the
    WF-008A path rule over every node too (ACLs, the parent chain)."""
    from forgeworker import closure as CL
    try:
        st = os.lstat(top)
    except OSError:
        return [_finding(top, "release", "missing")]
    if not stat.S_ISDIR(st.st_mode):
        return [_finding(top, "release", "not_directory")]
    files, dirs, out = _walk(top)
    out.extend(_inventory(files, expected))
    nodes = [(top, 0o755)] + [(os.path.join(top, d), 0o755) for d in dirs] + \
        [(p, mode_of.get(r, 0o644)) for r, p in sorted(files.items())]
    for p, want in nodes:
        try:
            s = os.lstat(p)
        except OSError:
            continue
        if s.st_uid != uid or s.st_gid != gid:
            out.append(_finding(p, "release", "owner", uid=s.st_uid, gid=s.st_gid))
        if stat.S_IMODE(s.st_mode) != want:
            out.append(_finding(p, "release", "mode", mode="%04o" % stat.S_IMODE(s.st_mode), want="%04o" % want))
        if policy is not None:
            out.extend(CL.check_path(p, policy, "release"))
    return out


def _entry_findings(e, ids, policy):
    from forgeworker import closure as CL
    if e.optional and not os.path.lexists(e.path):
        return []                                        # administrator-managed and absent: the capability is unavailable
    out = CL.check_path(e.path, policy, "layout")
    try:
        s = os.lstat(e.path)
    except OSError:
        return out or [_finding(e.path, "layout", "missing")]
    kind_ok = stat.S_ISDIR(s.st_mode) if e.kind == "dir" else stat.S_ISREG(s.st_mode)
    if not kind_ok:
        out.append(_finding(e.path, "layout", "kind", want=e.kind))
    if (s.st_uid, s.st_gid) != (ids["owner"][e.owner], ids["group"][e.group]):
        out.append(_finding(e.path, "layout", "owner", uid=s.st_uid, gid=s.st_gid))
    if stat.S_IMODE(s.st_mode) != e.mode:
        out.append(_finding(e.path, "layout", "mode", mode="%04o" % stat.S_IMODE(s.st_mode), want="%04o" % e.mode))
    return out


def _authorization_findings(layout, ids):
    """WF-008C A1: every entry of the authorizations directory is a `<record_id>.json` regular file, root-owned, mode
    0644, one link. Anything else (a temporary file, a symlink, a writable or foreign-owned record) is a finding: the
    service would refuse the record anyway, and a stray file is how a tampering attempt shows."""
    from . import authorizations as AU
    d = layout.authorizations_dir
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []                                        # the directory itself is an entry: its absence is reported there
    out, want = [], (ids["owner"]["root"], ids["group"]["root"])
    for n in names:
        p = os.path.join(d, n)
        try:
            s = os.lstat(p)
        except OSError:
            continue
        if AU.record_id_of(n) is None:
            out.append(_finding(p, "authorization", "unexpected_name"))
        elif not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
            out.append(_finding(p, "authorization", "kind"))
        elif (s.st_uid, s.st_gid) != want:
            out.append(_finding(p, "authorization", "owner", uid=s.st_uid, gid=s.st_gid))
        elif stat.S_IMODE(s.st_mode) != AU.RECORD_MODE:
            out.append(_finding(p, "authorization", "mode", mode="%04o" % stat.S_IMODE(s.st_mode),
                                want="%04o" % AU.RECORD_MODE))
    return out


def verify(layout, cfg, *, ids, closure_policy=None, definitions=None, accounts=None):
    """Read-only findings for an installed node (plan §4 "verify"); `[]` is clean. `ids` maps the symbolic owners
    (`layout.resolve_ids` on a host, `layout.staging_ids()` in staging); `closure_policy` defaults to owners {root,
    service} with the chain to `/`; `definitions` ({path: bytes}) defaults to `services.render` of this configuration."""
    from forgeworker import closure as CL
    from .layout import Entry
    cfg = CF.validate(cfg)
    policy = closure_policy or CL.Policy(owners={ids["owner"]["root"], ids["owner"]["service"]})
    rid = cfg["release_id"]
    rel = layout.release_dir(rid)
    out, release = [], None
    try:
        raw = _read_regular(os.path.join(rel, SUMS), MAX_SUMS)
        entries, digest = parse_sums(raw), hashlib.sha256(raw).hexdigest()
        release = read_release(os.path.join(rel, RELEASE_JSON))
    except (NodeError, OSError) as e:
        out.append(_finding(rel, "release", "unreadable", error=str(e)))
    if release is not None:
        if release_id(release, digest) != rid or release["platform"] != layout.platform:
            out.append(_finding(os.path.join(rel, SUMS), "release", "digest_mismatch", digest=digest))
        missing = _runtime_missing(rel, entries)
        if missing:
            out.append(_finding(rel, "release", "runtime_incomplete", missing=missing[:50], count=len(missing)))
        forbidden = BU.runtime_forbidden([r for _h, r in entries])
        if forbidden:
            out.append(_finding(rel, "release", "test_double_shipped", forbidden=forbidden[:50], count=len(forbidden)))
        exe = _executables(release)
        root_ids = (ids["owner"]["root"], ids["group"]["root"])
        for _kind, prefix, dest in _trees(layout, release, rid):
            try:
                sel = _select(entries, prefix, layout.platform, digest)
            except NodeError as e:
                out.append(_finding(dest, "release", "bundle_layout", error=e.message))
                continue
            modes = {r: 0o755 if b in exe else 0o644 for r, (_h, b) in sel.items()}
            out.extend(_tree_findings(dest, {r: h for r, (h, _b) in sel.items()}, modes, root_ids[0], root_ids[1], policy))
        out.extend(_native(layout, release, policy))
    for e in layout.entries():
        out.extend(_entry_findings(e, ids, policy))
    out.extend(_authorization_findings(layout, ids))
    if layout.platform == "linux":                      # created at boot by systemd-tmpfiles (N5): checked live
        out.extend(_entry_findings(Entry("ipc", layout.ipc_dir, "dir", "service", "ops", 0o2750), ids, policy))
    if release is not None or definitions is not None:
        try:
            defs = _definitions(layout, cfg, release, definitions)
        except NodeError as e:
            defs = {}
            out.append(_finding("<definitions>", "definition", "unrendered", error=e.message))
        for path, want in sorted(defs.items()):
            try:
                have = _read_regular(path, max(len(want), 1) + 1)
            except (NodeError, OSError):
                have = None
            if have != want:
                out.append(_finding(path, "definition", "missing" if have is None else "mismatch"))
    if layout.platform == "linux":
        out.extend(_image_store_findings(layout, rendered_units=definitions is None))
    out.extend(ID.verify(layout, cfg, accounts))
    return out


def _image_store_findings(layout, *, rendered_units):
    """WF-008C amendment (image store): the root-owned daemon configuration is exactly this release's (its digest is
    reported), and - when the real unit rendering is in use - the installed rootless unit passes it with `--config-file`.
    Owner, mode and the parent chain are the layout entry's findings. The EFFECTIVE store is doctor's and the service's
    check (`runtime_image_store`), through the daemon; this one is read-only and file-level."""
    from . import services as SVC
    out, path, want = [], layout.docker_daemon_config, IS.daemon_config_bytes()
    try:
        have = _read_regular(path, len(want) + 1)
    except (NodeError, OSError):
        have = None
    if have != want:
        out.append(_finding(path, "image_store", "config_missing" if have is None else "config_mismatch",
                            want_sha256=IS.daemon_config_sha256(),
                            sha256=None if have is None else hashlib.sha256(have).hexdigest()))
    if rendered_units:
        unit = layout.service_definitions["docker_user_unit"]
        arg = IS.config_arg(_prod_layout(layout).docker_daemon_config)
        try:
            parsed = SVC.parse(unit, _read_regular(unit, SVC.MAX_DEFINITION))
            exec_start = parsed.get("Service", {}).get("ExecStart", [])
        except (NodeError, OSError):
            exec_start = None
        if exec_start is not None and exec_start != ["%s %s" % (SVC.DOCKERD_ROOTLESS, arg)]:
            out.append(_finding(unit, "image_store", "config_flag_missing", want=arg))
    return out


def _prod_layout(layout):
    """The production layout of `layout`'s platform: unit CONTENT names production paths (services.render)."""
    from .layout import Layout
    return Layout(layout.platform)


def _native(layout, release, policy):
    """The native closure by static parsing (WF-008A): the interpreter, every `lib-dynload` module, git (production layout
    only: the staging layout keeps the host's git path) and, on macOS, `limactl` and its share/home/instance config."""
    from forgeworker import closure as CL
    out = []
    py = layout.python(release["python_version"])
    if os.path.lexists(py):
        out.extend(CL.verify_image(py, policy, check="interpreter_library"))
    else:
        out.append(_finding(py, "closure", "missing"))
    dyn = os.path.join(layout.python_home(release["python_version"]), "lib", "python3.13", "lib-dynload")
    if os.path.isdir(dyn):
        for name in sorted(os.listdir(dyn)):
            if name.endswith(".so"):
                out.extend(CL.verify_image(os.path.join(dyn, name), policy, check="extension_library", exe=py))
    if not layout.root:
        out.extend(CL.check_git(policy, git=layout.git, exec_path=layout.git_exec_path))
    if layout.platform == "darwin":
        lim = layout.limactl(release["lima_version"])
        share = os.path.join(layout.lima_dir(release["lima_version"]), "share", "lima")
        inst = os.path.join(layout.lima_home, LIMA_INSTANCE, "lima.yaml")
        out.extend(CL.check_lima(policy, limactl=lim if os.path.lexists(lim) else None,
                                 share=share if os.path.lexists(share) else None, home=layout.lima_home,
                                 instance_config=inst if os.path.lexists(inst) else None))
    return out
