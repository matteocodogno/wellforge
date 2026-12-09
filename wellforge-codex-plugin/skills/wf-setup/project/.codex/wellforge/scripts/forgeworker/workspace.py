"""Workspace provisioning from an authorized commit, and disk monitoring (WF-008 T10; plan.md §9.1, §9.2; ADR private-checkout-workspace).

The worker's workspace is a run-owned Docker volume built from ONE authorized commit of a control-plane-owned repository: no bind
mount, no common directory, no worktree, no dirty check and no snapshot (uncommitted content is excluded by construction).

**Source acquisition (host, `acquire_source`).** The git common directory is found by reading files only (`.git` file -> `gitdir:` ->
`commondir`) and its `realpath` is the only thing used, never a worktree path. It must be owned by the service identity with no
group/other-writable component up to `/`, and must have no `objects/info/alternates` or `http-alternates` (`fs_unsafe_path`).
git runs ONLY in a controller-owned scratch bare repository, with an environment built from nothing and every behaviour switch pinned
on the command line (`hardened_env`, `GIT_CONFIG_FLAGS`; `git init --template=<empty>`): `fetch --depth=1 -- file://<common dir> <sha>`
-> `refs/wf/base` -> `bundle create`. The only thing read from the source is what `git-upload-pack` serves (objects of that commit); a
sha it cannot serve is `revision_unreachable`. (A commit that exists in the source object store but is reachable from no ref is served
too: "reachable" here means "the source can serve it"; authorization of the sha is the trusted caller's.) The tree of the commit is
then scanned by names and modes only (`scan_tree`): secret-bearing file names (placeholders allowed), symlinks whose target is absolute
or escapes the tree, gitlinks and `.git`/`.gitmodules` components are refused before a bundle exists. A name check is not proof of the
absence of secrets, and the link check is lexical (a chain of in-tree links is not resolved).

**Provisioning (Docker, `provision`).** Fenced creates of three volumes (`wf-ws|in|out-<run8>-<nonce32>`, labels verified after the
create: a name squatted by another owner is `ownership_mismatch`), the one-shot root chown step (`CapAdd [CHOWN]` only, no network,
read-only root: `chmod 0700` then `chown 10001:10001`, order fixed), a never-started provisioning helper with `in:/in` and `ws:/ws`,
the HEAD-checked exact-mount-point archive PUT of the client-built tar (`tarpolicy.upload`), then the helper runs
`helpers/provision.py` inside the container (`git init --template=`, bundle verify, fetch, tip == sha, config pin, checkout). Every
mutation is a `Fence.guarded_call` (journaled, refused after the seal). A non-2xx PUT is partial: everything is discarded and the whole
provisioning repeated with FRESH names. A failure after anything was created removes it again (by id, verified), or reports what could
not be removed in `detail["cleanup"]`.

**Disk monitoring (`DiskMonitor`, AC-11.4).** `GET /system/df?type=volume` every 30 s for the run's volumes; above the threshold
(default 20 GiB per run) the injected `cancel(WorkerError("disk_quota_exceeded"))` is called once (the cancellation of §8.4 is T13's);
usage that cannot be read (`Size` -1, a failed df, a missing volume) is REPORTED as `unavailable` and never claimed as ok. Volumes are
never capped: this is monitoring, not prevention.

Standard library only.
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
import posixpath
import re
import secrets
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import unicodedata
import urllib.parse

from . import dockerapi, fs, runtime, tarpolicy
from .clock import Deadline
from .errors import WorkerError

KiB = 1024
GiB = 1024 ** 3
WORKER_UID = WORKER_GID = 10001
DISK_INTERVAL_S = 30
DISK_THRESHOLD_BYTES = 20 * GiB
HELPER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "helpers", "provision.py")
HELPER_MAX = 64 * KiB
PYTHON_IN_IMAGE = "/usr/local/bin/python3"
GIT_SEARCH = ("/usr/bin/git", "/usr/local/bin/git", "/opt/homebrew/bin/git")
MOUNTS = {"ws": "/ws", "in": "/in", "out": "/out"}
_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_NONCE = re.compile(r"[0-9a-f]{32}\Z")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")

# `git -c` switches of every host git call (plan §9.2) plus the ones that keep a fetch from running anything or reaching anywhere.
GIT_CONFIG_FLAGS = ("core.fsmonitor=false", "core.hooksPath=/dev/null", "protocol.allow=never", "protocol.file.allow=always",
                    "transfer.fsckObjects=true", "gc.auto=0", "maintenance.auto=false", "core.attributesFile=/dev/null",
                    "core.sshCommand=/bin/false")


def _fail(code, reason, message, **detail):
    return WorkerError(code, message, dict(detail, reason=reason))


# ── the git executable and its environment ─────────────────────────────────────────────────────────────
def git_executable(path=None, *, owners=None, allow_sticky=False):
    """An absolute git executable whose directory chain is trusted (owned by us or root, not group/other-writable)."""
    if path is None:
        path = next((p for p in GIT_SEARCH if os.path.isfile(p)), None)
        if path is None:
            raise _fail("backend_unavailable", "no_git", "no git executable in %s" % ", ".join(GIT_SEARCH))
    if not isinstance(path, str) or not os.path.isabs(path) or "\0" in path:
        raise _fail("fs_unsafe_path", "not_normalized", "the git executable must be an absolute path")
    if not os.path.isfile(path) or not os.access(path, os.X_OK):
        raise _fail("backend_unavailable", "no_git", "%s is not an executable file" % path)
    fs.check_path_chain(os.path.dirname(path), owners=owners, allow_sticky=allow_sticky)
    return path


def hardened_env(git):
    """The environment of every host git call: built from nothing (no inheritance of any kind), plan §9.2."""
    dirs = []
    for d in (os.path.dirname(git), "/usr/bin", "/bin"):
        if d not in dirs:
            dirs.append(d)
    return {"PATH": ":".join(dirs), "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/false", "GIT_OPTIONAL_LOCKS": "0", "GIT_ATTR_NOSYSTEM": "1",
            "GIT_NO_REPLACE_OBJECTS": "1", "LC_ALL": "C"}


def _git(git, args, *, cwd, code="backend_unavailable", reason="git_failed", input=None, timeout=300, ok=(0,)):
    """Run git (switches and environment pinned) and return stdout bytes. A non-zero exit raises `code`/`reason`; a spawn failure or a
    timeout is `backend_unavailable`/`timeout`. The child gets its own process group, killed on the deadline."""
    argv = [git]
    for flag in GIT_CONFIG_FLAGS:
        argv += ["-c", flag]
    argv += list(args)
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=hardened_env(git), stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, close_fds=True, start_new_session=True)
    except OSError as e:
        raise _fail("backend_unavailable", "git_failed", "cannot run git: %s" % e.strerror) from None
    try:
        out, err = proc.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.communicate()
        raise _fail("timeout", "git_timeout", "git %s exceeded %s s" % (args[0], timeout)) from None
    if proc.returncode not in ok:
        raise _fail(code, reason, "git %s exited %d" % (args[0], proc.returncode), stderr=err.decode("utf-8", "replace")[:500])
    return out


# ── the common directory ───────────────────────────────────────────────────────────────────────────────
def _read_small(path, limit=4096):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            raise _fail("fs_unsafe_path", "not_regular", "%s is not a small regular file" % path)
        return os.read(fd, limit).decode("utf-8", "replace").strip()
    finally:
        os.close(fd)


def _kind(path):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return "link" if stat.S_ISLNK(st.st_mode) else "dir" if stat.S_ISDIR(st.st_mode) else "file" if stat.S_ISREG(st.st_mode) else "other"


def resolve_common_dir(repo_path, *, service_uid=None, owners=None, allow_sticky=False):
    """The `realpath` of the git common directory of `repo_path` (a worktree, a main worktree or a common dir), found by reading
    files only, then checked: owned by `service_uid` (default: this process's euid), no group/other-writable component up to `/`, no
    alternates. Raises `fs_unsafe_path` (`reason` in not_a_repository, owner, mode, alternates, ...)."""
    if not isinstance(repo_path, str) or not os.path.isabs(repo_path) or "\0" in repo_path:
        raise _fail("fs_unsafe_path", "not_normalized", "the repository path must be absolute")
    uid = os.geteuid() if service_uid is None else service_uid
    owners = frozenset((uid, 0)) if owners is None else frozenset(owners)
    gitpath = os.path.join(repo_path, ".git")
    kind = _kind(gitpath)
    try:
        if kind == "dir":
            common = gitpath
        elif kind == "file":
            text = _read_small(gitpath)
            if not text.startswith("gitdir:"):
                raise _fail("fs_unsafe_path", "not_a_repository", "%s is not a gitdir file" % gitpath)
            gitdir = os.path.join(repo_path, text[len("gitdir:"):].strip())
            cd = os.path.join(gitdir, "commondir")
            common = os.path.join(gitdir, _read_small(cd)) if _kind(cd) == "file" else gitdir
        elif kind is None and _kind(os.path.join(repo_path, "HEAD")) == "file" and _kind(os.path.join(repo_path, "objects")) == "dir":
            common = repo_path
        else:
            raise _fail("fs_unsafe_path", "not_a_repository", "%s is not a git repository" % repo_path)
    except OSError as e:
        raise _fail("fs_unsafe_path", "not_a_repository", "cannot read the repository metadata: %s" % e.strerror) from None
    common = os.path.realpath(common)
    if _kind(os.path.join(common, "HEAD")) != "file" or _kind(os.path.join(common, "objects")) != "dir":
        raise _fail("fs_unsafe_path", "not_a_repository", "%s is not a git common directory" % common)
    fs.check_path_chain(common, owners=owners, allow_sticky=allow_sticky)
    fs.check_path_chain(os.path.join(common, "objects"), owners=owners, allow_sticky=allow_sticky)
    if os.stat(common).st_uid != uid:
        raise _fail("fs_unsafe_path", "owner", "the repository is not owned by the control-plane identity (uid %d)" % uid, path=common)
    for name in ("alternates", "http-alternates"):
        if os.path.lexists(os.path.join(common, "objects", "info", name)):
            raise _fail("fs_unsafe_path", "alternates", "the source has objects/info/%s" % name, path=common)
    return common


# ── the tree scan (names and modes only; plan §9.2 step 3) ─────────────────────────────────────────────
_PLACEHOLDER_SUFFIXES = (".example", ".sample", ".template", ".dist", ".tpl", ".pub")
_SECRET_EXACT = frozenset((".env", ".netrc", ".npmrc", ".pypirc", ".git-credentials", ".htpasswd", ".dockercfg", "id_rsa", "id_dsa", "id_ecdsa",
                           "id_ed25519", "credentials.json", "secrets.json", "secrets.yaml", "secrets.yml", "secrets.toml", "terraform.tfstate",
                           "terraform.tfstate.backup", "service-account.json"))
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".tfvars", ".ppk", ".kdbx")
_SECRET_PATHS = ((".aws", "credentials"), (".docker", "config.json"), (".kube", "config"))


def secret_name(path):
    """True when the path names a secret-bearing file (`.env.example`-style placeholders and public keys excepted)."""
    parts = path.lower().split("/")
    base = parts[-1]
    if base.endswith(_PLACEHOLDER_SUFFIXES):
        return False
    if base in _SECRET_EXACT or base.startswith(".env.") or base.endswith(_SECRET_SUFFIXES):
        return True
    return len(parts) >= 2 and (parts[-2], base) in _SECRET_PATHS


def _git_component(name):
    """`.git`, `.gitmodules` and their filesystem aliases (case, trailing dots/spaces, 8.3 names, NTFS streams, ignorable code points)."""
    n = "".join(ch for ch in name if unicodedata.category(ch) != "Cf").split(":")[0].lower().rstrip(" .")
    return n in (".git", "git~1", ".gitmodules", "gitmod~1")


def _escapes(link_path, target):
    if not target or "\0" in target or target.startswith("/"):
        return True
    norm = posixpath.normpath(posixpath.join(posixpath.dirname(link_path), target))
    return norm == ".." or norm.startswith("../") or norm.startswith("/")


def scan_tree(git, scratch_repo, sha, *, cwd):
    """Refuse a tree with secret-bearing names (`workspace_secret_file`), escaping symlinks (`workspace_symlink_escape`), gitlinks or
    `.git` components (`fs_unsafe_path`). Reads names, modes and symlink blobs of the commit in the scratch repository."""
    raw = _git(git, ["--git-dir", scratch_repo, "ls-tree", "-r", "-z", "--full-tree", sha], cwd=cwd, timeout=600)
    links, secrets_found = [], []
    for rec in raw.split(b"\0"):
        if not rec:
            continue
        meta, _, name = rec.partition(b"\t")
        mode, typ, obj = meta.decode("ascii", "replace").split(" ")
        path = name.decode("utf-8", "surrogateescape")
        if typ == "commit" or mode == "160000":
            raise _fail("fs_unsafe_path", "gitlink", "the commit contains a gitlink (submodule)", path=path[:200])
        if any(_git_component(c) for c in path.split("/")):
            raise _fail("fs_unsafe_path", "git_metadata", "the commit contains a .git component", path=path[:200])
        if secret_name(path):
            secrets_found.append(path)
        if mode == "120000":
            links.append((path, obj))
    if secrets_found:
        raise _fail("workspace_secret_file", "secret_name", "%d secret-bearing file name(s) in the authorized commit" % len(secrets_found),
                    path=secrets_found[0][:200], count=len(secrets_found))
    if links:
        out = _git(git, ["--git-dir", scratch_repo, "cat-file", "--batch"], cwd=cwd, input=("\n".join(o for _, o in links) + "\n").encode(), timeout=300)
        pos = 0
        for path, obj in links:
            nl = out.index(b"\n", pos)
            head = out[pos:nl].decode("ascii", "replace").split(" ")
            if len(head) != 3 or head[0] != obj or head[1] != "blob":
                raise _fail("workspace_symlink_escape", "unreadable_link", "cannot read the symlink blob of %s" % path[:200], path=path[:200])
            size = int(head[2])
            target = out[nl + 1:nl + 1 + size].decode("utf-8", "surrogateescape")
            pos = nl + 1 + size + 1
            if size > 4096 or _escapes(path, target):
                raise _fail("workspace_symlink_escape", "escape", "the symlink %s escapes the tree" % path[:200], path=path[:200], target=target[:200])


# ── source acquisition ─────────────────────────────────────────────────────────────────────────────────
@dataclasses.dataclass
class Source:
    """The authorized commit as a bundle in a private scratch directory. `close()` removes the scratch."""
    sha: str
    depth: object
    object_format: str
    common_dir: str
    scratch: str
    bundle: str

    def close(self):
        shutil.rmtree(self.scratch, ignore_errors=True)


def acquire_source(repo_path, sha, scratch_root, *, depth=1, git=None, timeout=300, service_uid=None, owners=None, allow_sticky=False):
    """Fetch the authorized commit from the control-plane-owned common directory of `repo_path` into a scratch bare repository (hardened
    environment, depth 1 by default, `None` = full history), scan its tree, and bundle it. Returns a `Source` (its `bundle` is
    `refs/wf/base`). Never reads a worktree, never runs a hook, filter or config of the source."""
    if not isinstance(sha, str) or not _SHA.match(sha):
        raise _fail("revision_unauthorized", "malformed_sha", "the authorized revision must be a full lowercase hex object id")
    if depth is not None and (isinstance(depth, bool) or not isinstance(depth, int) or depth < 1):
        raise _fail("revision_unauthorized", "bad_depth", "depth must be a positive integer, or None for the full history")
    git = git_executable(git, owners=owners, allow_sticky=allow_sticky)
    common = resolve_common_dir(repo_path, service_uid=service_uid, owners=owners, allow_sticky=allow_sticky)
    os.close(fs.open_dir_chain(scratch_root, private_leaf=True, owners=owners, allow_sticky=allow_sticky))
    scratch = os.path.realpath(tempfile.mkdtemp(prefix="src-", dir=scratch_root))
    try:
        fmt = "sha256" if len(sha) == 64 else "sha1"
        repo, tpl, bundle = (os.path.join(scratch, n) for n in ("repo.git", "template", "base.bundle"))
        os.mkdir(tpl, 0o700)
        _git(git, ["init", "-q", "--bare", "--template=" + tpl, "--object-format=" + fmt, repo], cwd=scratch)
        url = "file://" + urllib.parse.quote(common, safe="/")
        fetch = ["--git-dir", repo, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules"]
        if depth is not None:
            fetch.append("--depth=%d" % depth)
        _git(git, fetch + ["--", url, "%s:refs/wf/base" % sha], cwd=scratch, code="revision_unreachable", reason="fetch_failed", timeout=timeout)
        tip = _git(git, ["--git-dir", repo, "rev-parse", "--verify", "refs/wf/base^{commit}"], cwd=scratch, code="revision_unreachable",
                   reason="tip_mismatch").decode().strip()
        if tip != sha:
            raise _fail("revision_unreachable", "tip_mismatch", "the fetched tip is not the authorized commit")
        scan_tree(git, repo, sha, cwd=scratch)
        _git(git, ["--git-dir", repo, "bundle", "create", "-q", bundle, "refs/wf/base"], cwd=scratch, timeout=timeout)
        return Source(sha, depth, fmt, common, scratch, bundle)
    except BaseException:
        shutil.rmtree(scratch, ignore_errors=True)
        raise


def run8_of(run_id):
    """The 8 hex characters naming a run in resource names (a digest: any run id is a safe component)."""
    return hashlib.sha256(run_id.encode()).hexdigest()[:8]


# ── provisioning ───────────────────────────────────────────────────────────────────────────────────────
@dataclasses.dataclass(frozen=True)
class Workspace:
    """Library-issued record of a provisioned workspace (opaque to adapters, plan §5.5): the three volumes and what they were built from."""
    run8: str
    nonce: str
    volumes: dict          # kind ("ws", "in", "out") -> {"name", "created_at"}
    sha: str
    depth: object
    object_format: str
    image_id: str

    def volume_names(self):
        return [v["name"] for v in self.volumes.values()]


_HELPER_EXIT = {66: ("ownership_mismatch", "workspace_not_empty"), 68: ("revision_unreachable", "bundle_verify"),
                69: ("revision_unreachable", "fetch"), 70: ("revision_unreachable", "tip_mismatch")}


def helper_source():
    with open(HELPER_PATH, "rb") as f:
        data = f.read(HELPER_MAX + 1)
    if len(data) > HELPER_MAX:
        raise _fail("fs_unsafe_path", "too_large", "the provisioning helper is larger than %d bytes" % HELPER_MAX)
    return data.decode("utf-8")


def container_config(image_id, *, user, binds, labels, cmd, cap_add=(), shadow=()):
    """The worker profile of a helper container (plan §9.1): non-root unless a caller says otherwise, no capabilities, no new privileges,
    read-only root, no network, no log, bounded, init, restart `no`, empty port bindings; image `Config.Volumes` shadowed by tmpfs."""
    tmpfs = {"/tmp": "rw,noexec,nosuid,size=256m,mode=0700,uid=%d,gid=%d" % (WORKER_UID, WORKER_GID)}
    for path in shadow:
        tmpfs.setdefault(path, "rw,noexec,nosuid,size=16m,mode=0700,uid=%d,gid=%d" % (WORKER_UID, WORKER_GID))
    host = {"Binds": list(binds), "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"], "ReadonlyRootfs": True, "NetworkMode": "none",
            "LogConfig": {"Type": "none"}, "RestartPolicy": {"Name": "no"}, "Init": True, "PidsLimit": 512, "Memory": 4 * GiB,
            "MemorySwap": 4 * GiB, "NanoCpus": 2 * 10 ** 9, "Tmpfs": tmpfs, "PortBindings": {}, "Privileged": False}
    if cap_add:
        host["CapAdd"] = list(cap_add)
    return {"Image": image_id, "User": user, "Cmd": list(cmd), "Labels": dict(labels), "HostConfig": host, "NetworkDisabled": True}


class _Run:
    """What one provisioning attempt has created, so it can be discarded."""

    def __init__(self, fence, track, nonce, run8, labels):
        self.fence, self.client, self.track = fence, fence.client, track or (lambda *a: None)
        self.nonce, self.run8, self.labels = nonce, run8, labels
        self.volumes, self.containers = {}, {}          # name -> {...}

    def call(self, op, fn, meta=None):
        return self.fence.guarded_call(op, fn, meta=meta)

    def volume(self, kind):
        name = "wf-%s-%s-%s" % (kind, self.run8, self.nonce)
        labels = dict(self.labels, **{"wf.kind": kind})
        self.track("intend", "volume", name, None)
        try:
            made = self.call("volumes.create", lambda h: self.client.volume_create({"Name": name, "Driver": "local", "Labels": labels}, deadline=h.deadline),
                             {"name": name, "nonce": self.nonce})
        except (dockerapi.DockerApiError, dockerapi.DockerTransportError):
            self.track("unknown", "volume", name, None)
            raise
        # EVERY label this attempt sent must come back unchanged: a real daemon answers a duplicate `volumes.create` 201 with the EXISTING volume and
        # does not apply the new labels (T14, real daemon), so a volume of another attempt of the same run (same run label, forced nonce) must not pass
        got = made.get("Labels") or {}
        if made.get("Name") != name or any(got.get(k) != v for k, v in labels.items()):
            raise _fail("ownership_mismatch", "volume_labels", "the volume %s exists with labels that are not this attempt's" % name, name=name)
        self.volumes[name] = {"name": name, "created_at": made.get("CreatedAt"), "kind": kind}
        self.track("created", "volume", name, name)
        return self.volumes[name]

    def container(self, kind, cfg):
        name = "wf-%s-%s-%s" % (kind, self.run8, self.nonce)
        self.track("intend", "container", name, None)
        try:
            cid = self.call("containers.create", lambda h: self.client.container_create(name, cfg, deadline=h.deadline)["Id"],
                            {"name": name, "nonce": self.nonce})
        except (dockerapi.DockerApiError, dockerapi.DockerTransportError):
            self.track("unknown", "container", name, None)
            raise
        self.containers[cid] = name
        self.track("created", "container", name, cid)
        return cid

    def run_to_exit(self, cid, timeout_s):
        """start -> wait -> confirm by inspect; returns the exit code."""
        self.call("containers.start", lambda h: self.client.container_start(cid, deadline=h.deadline), {"object_id": cid})
        code = self.client.container_wait(cid, deadline=Deadline(self.fence.clock, timeout_s))["StatusCode"]
        state = self.client.container_inspect(cid).get("State") or {}
        if state.get("Running") or state.get("ExitCode") != code:
            raise _fail("termination_unverified", "exit_not_confirmed", "the container's exit was not confirmed by inspect", container=cid)
        return code

    def remove_container(self, cid):
        try:
            self.call("containers.remove", lambda h: self.client.container_remove(cid, deadline=h.deadline), {"object_id": cid})
        except dockerapi.DockerApiError as e:
            if e.status != 404:
                raise
        try:
            self.client.container_inspect(cid)
        except dockerapi.DockerApiError as e:
            if e.status == 404:
                self.track("removed", "container", self.containers.pop(cid, None), cid)
                return
            raise
        raise _fail("cleanup_incomplete", "still_present", "container %s answers after its removal" % cid, container=cid)

    def discard(self):
        """Remove everything this attempt created (containers first); returns the leftovers as `[(kind, name)]`."""
        left = []
        for cid in list(self.containers):
            try:
                self.remove_container(cid)
            except Exception:  # noqa: BLE001 - reported, never raised from a cleanup
                left.append(("container", self.containers.get(cid)))
        for name in list(self.volumes):
            try:
                try:
                    self.call("volumes.remove", lambda h, n=name: self.client.volume_remove(n, deadline=h.deadline), {"name": name, "nonce": self.nonce})
                except dockerapi.DockerApiError as e:
                    if e.status != 404:
                        raise
                self.volumes.pop(name)
                self.track("removed", "volume", name, name)
            except Exception:  # noqa: BLE001
                left.append(("volume", name))
        return left


def _attempt(fence, source, image, nonce, run8, labels, track, *, max_tar, helper_timeout, chown_timeout, tmpdir):
    run = _Run(fence, track, nonce, run8, labels)
    try:
        vols = {k: run.volume(k) for k in ("ws", "in", "out")}
        shadow = tuple(image.volumes)
        binds_all = ["%s:%s" % (vols[k]["name"], MOUNTS[k]) for k in ("ws", "in", "out")]
        chown_cmd = ["/bin/sh", "-c", "chmod 0700 /ws /in /out && chown %d:%d /ws /in /out" % (WORKER_UID, WORKER_GID)]
        cid = run.container("chown", container_config(image.image_id, user="0:0", binds=binds_all, labels=labels, cmd=chown_cmd, cap_add=("CHOWN",), shadow=shadow))
        if run.run_to_exit(cid, chown_timeout) != 0:
            raise _fail("backend_unavailable", "chown_failed", "the ownership step failed")
        run.remove_container(cid)
        helper_cmd = [PYTHON_IN_IMAGE, "-I", "-S", "-c", helper_source(), "/in", "/ws"]
        hid = run.container("prov", container_config(image.image_id, user="%d:%d" % (WORKER_UID, WORKER_GID), cmd=helper_cmd, labels=labels, shadow=shadow,
                                                     binds=["%s:/ws" % vols["ws"]["name"], "%s:/in" % vols["in"]["name"]]))
        declared = "object_format=%s\ndepth=%s\n" % (source.object_format, "full" if source.depth is None else source.depth)
        sfd = os.open(source.scratch, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            tarpolicy.upload(run.client, hid, "/in", [("base.bundle", (sfd, "base.bundle")), ("base.sha", (source.sha + "\n").encode()),
                                                      ("declared.txt", declared.encode())],
                             limits=tarpolicy.provision_limits(max_tar), guard=lambda op, fn, meta=None: run.call(op, fn, meta), tmpdir=tmpdir,
                             recorded=("/in",))
        finally:
            os.close(sfd)
        code = run.run_to_exit(hid, helper_timeout)
        if code != 0:
            ec, why = _HELPER_EXIT.get(code, ("backend_unavailable", "helper_failed"))
            raise _fail(ec, why, "the provisioning helper exited %d" % code, exit_code=code)
        run.remove_container(hid)
        return Workspace(run8, nonce, {k: {"name": v["name"], "created_at": v["created_at"]} for k, v in vols.items()}, source.sha, source.depth,
                         source.object_format, image.image_id)
    except BaseException as e:
        left = run.discard()
        if isinstance(e, WorkerError):
            e.detail["cleanup"] = {"leftover": left}
        raise


def provision(fence, source, *, image, nonce=None, runtime_id=None, max_tar=None, attempts=2, track=None, helper_timeout=1800, chown_timeout=60,
              tmpdir=None):
    """Provision the run's workspace from `source` (an `acquire_source` result) with the verified `image` (`images.VerifiedImage`),
    through `fence` (a controller `Fence` whose `.client` carries the fence's hooks). Returns a `Workspace`. `track(event, kind, name,
    object_id)` is told every resource intent/creation/removal/uncertainty (`intend|created|removed|unknown`; kind `volume|container`).
    A partial archive PUT discards the attempt and repeats it (up to `attempts`) with fresh names; every other failure discards and raises."""
    if nonce is not None and (not isinstance(nonce, str) or not _NONCE.match(nonce)):
        raise _fail("ownership_mismatch", "bad_nonce", "the nonce must be 32 lowercase hex characters (128 bits)")
    if not _IMAGE_ID.match(getattr(image, "image_id", "") or ""):
        raise _fail("image_unverified", "not_an_id", "containers are created from sha256:<recorded Id> only")
    max_tar = max_tar or tarpolicy.PROVISION_MAX
    limits = tarpolicy.provision_limits(max_tar)
    if os.stat(source.bundle).st_size > limits.max_total:
        raise _fail("archive_rejected", "too_large", "the source bundle exceeds the provisioning tar cap of %d bytes" % limits.max_total)
    run8 = run8_of(fence.run_id)
    labels = {runtime.LABEL_RUN: fence.run_id, runtime.LABEL_ATTEMPT: fence.attempt_id}
    if runtime_id:
        labels[runtime.LABEL_RUNTIME] = runtime_id
    for n in range(max(1, attempts)):
        this = nonce if (nonce is not None and n == 0) else secrets.token_hex(16)
        try:
            return _attempt(fence, source, image, this, run8, dict(labels, **{runtime.LABEL_NONCE: this}), track, max_tar=max_tar,
                            helper_timeout=helper_timeout, chown_timeout=chown_timeout, tmpdir=tmpdir)
        except WorkerError as e:
            if not (e.code == "archive_rejected" and e.detail.get("partial")) or n + 1 >= max(1, attempts):
                raise
    raise AssertionError("unreachable")


# ── disk monitoring (AC-11.4) ──────────────────────────────────────────────────────────────────────────
@dataclasses.dataclass
class DiskReport:
    state: str             # "ok" | "exceeded" | "unavailable"
    total: int             # bytes of the volumes whose usage is known
    reason: object = None  # why unavailable (df_failed, no_usage, volume_missing, size_unknown) or cancel_failed
    volumes: dict = dataclasses.field(default_factory=dict)


class DiskMonitor:
    """Polls `GET /system/df?type=volume` for the run's volumes. Above `threshold` bytes it calls `cancel(WorkerError(disk_quota_exceeded))`
    once; usage it cannot read is reported as `unavailable` and nothing is claimed. `on_report(DiskReport)` sees every poll."""

    def __init__(self, client, volumes, *, threshold=DISK_THRESHOLD_BYTES, interval=DISK_INTERVAL_S, cancel, on_report=None):
        for v, what in ((threshold, "threshold"), (interval, "interval")):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
                raise ValueError("%s must be a positive number" % what)
        volumes = list(volumes)
        if not volumes or not all(isinstance(v, str) for v in volumes):
            raise ValueError("the run's volumes must be named")
        self.client, self.volumes, self.threshold, self.interval = client, volumes, threshold, interval
        self._cancel, self._on_report = cancel, on_report
        self.unavailable_streak = 0
        self.cancel_error = None
        self.last = None
        self._cancelled = False
        self._stop = threading.Event()
        self._thread = None

    def _read(self):
        try:
            df = self.client.system_df_volumes()
        except (dockerapi.DockerApiError, dockerapi.DockerTransportError, WorkerError):
            return DiskReport("unavailable", 0, "df_failed")
        rows = df.get("Volumes") if isinstance(df, dict) else None
        if not isinstance(rows, list):
            return DiskReport("unavailable", 0, "no_usage")
        by_name = {r.get("Name"): r for r in rows if isinstance(r, dict)}
        sizes, reason = {}, None
        for name in self.volumes:
            row = by_name.get(name)
            if row is None:
                reason = reason or "volume_missing"
                continue
            size = (row.get("UsageData") or {}).get("Size")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                reason = reason or "size_unknown"
                continue
            sizes[name] = size
        total = sum(sizes.values())
        if total > self.threshold:
            return DiskReport("exceeded", total, None, sizes)
        return DiskReport("unavailable" if reason else "ok", total, reason, sizes)

    def poll_once(self):
        report = self._read()
        self.unavailable_streak = self.unavailable_streak + 1 if report.state == "unavailable" else 0
        if report.state == "exceeded" and not self._cancelled:
            self._cancelled = True
            err = WorkerError("disk_quota_exceeded", "the run's volumes hold %d bytes (threshold %d)" % (report.total, self.threshold),
                              {"total": report.total, "threshold": self.threshold, "volumes": report.volumes})
            try:
                self._cancel(err)
            except Exception as e:  # noqa: BLE001 - the monitor keeps running; the failure is recorded and reported
                self.cancel_error = e
                report.reason = "cancel_failed"
        self.last = report
        if self._on_report is not None:
            self._on_report(report)
        return report

    def _run(self):
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:  # noqa: BLE001 - a failed poll never ends monitoring
                self.unavailable_streak += 1
            self._stop.wait(self.interval)

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="wf-disk-monitor", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(10)
            self._thread = None
