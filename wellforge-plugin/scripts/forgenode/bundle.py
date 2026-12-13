"""`stage`: the deterministic release bundle (plan §3, reviews B1 and B2). Standard library only; Python >= 3.9.

    <out>/python/      the python-build-standalone tree      <out>/lima/   Lima (darwin only)
    <out>/wellforge/   forge-node.py, forge-worker.py, forge-run.py, forge-sched.py, forgenode/, forgeworker/, forgerun/, forgesched/,
                       config/node/, the image definitions (worker-image/, worker-image-gate/, worker-image-claude/,
                       egress-image/, history-verifier-image/ definition.json), worker-image-claude/Dockerfile
    <out>/release.json <out>/SHA256SUMS ("<hex>  ./<path>", every regular file but itself, sorted bytewise)

The bundle digest is sha256(SHA256SUMS). Nothing hashed carries a time, an owner or a mode, so the same commit, the same
artifacts and the same platform give the same digest on any machine: that is what lets the operator compare a local
stage with the CI digest for the commit (B2). release.json is itself listed in SHA256SUMS, so it cannot contain the
digest; the release id (`<wellforge_version>-<first 12 hex of the digest>`) is returned, not stored.

Only git-tracked, committed source files are staged: a modified or untracked file under a staged path is refused, so a
bundle always names the commit it came from. The bundle holds regular files and directories only (B1), with canonical
modes: directories 0755, files 0644, executables 0755 (the named entry points, plus every artifact file the pinned
upstream tarball marks executable).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile

from . import manifest as M
from .config import _RELEASE
from .errors import NodeError
from .layout import PLATFORMS, RELEASE_SCHEMA

SUMS = "SHA256SUMS"
RELEASE = "release.json"
MANIFEST = "wellforge-plugin/config/node/artifacts.json"
PLUGIN_JSON = "wellforge-plugin/.claude-plugin/plugin.json"
MIGRATIONS = "wellforge-plugin/scripts/forgerun/migrations.py"
# (repo path, bundle path, required). forge-node.py is staged once it exists (it lands with T8).
SOURCES = (
    ("wellforge-plugin/scripts/forge-node.py", "wellforge/forge-node.py", False),
    ("wellforge-plugin/scripts/forge-worker.py", "wellforge/forge-worker.py", True),
    ("wellforge-plugin/scripts/forge-run.py", "wellforge/forge-run.py", True),
    ("wellforge-plugin/scripts/forge-sched.py", "wellforge/forge-sched.py", True),     # the operators' client (T12)
    ("wellforge-plugin/scripts/forgenode", "wellforge/forgenode", True),
    ("wellforge-plugin/scripts/forgeworker", "wellforge/forgeworker", True),
    ("wellforge-plugin/scripts/forgerun", "wellforge/forgerun", True),
    ("wellforge-plugin/scripts/forgesched", "wellforge/forgesched", True),       # the scheduler target (T12)
    ("wellforge-plugin/config/node", "wellforge/config/node", True),
    ("adapters/worker-image/definition.json", "wellforge/worker-image/definition.json", True),
    # WF-008C I4: the definitions `forge-node image pull --kind` verifies against (the history verifier's lands with T9a)
    ("adapters/worker-image-gate/definition.json", "wellforge/worker-image-gate/definition.json", True),   # the published worker (§7.6)
    ("adapters/worker-image-claude/definition.json", "wellforge/worker-image-claude/definition.json", True),
    # WF-008C §7.7: the pinned Dockerfile `forge-node image derive-harness` builds on the node (never the binary)
    ("adapters/worker-image-claude/Dockerfile", "wellforge/worker-image-claude/Dockerfile", True),
    ("adapters/egress-image/definition.json", "wellforge/egress-image/definition.json", True),
    ("adapters/history-verifier-image/definition.json", "wellforge/history-verifier-image/definition.json", False),
)
# Invoked by their real names (B1: `python3` is a copy, never the entry point). A missing one refuses the stage.
EXECUTABLES = {
    "python": ("python/bin/python3.13",),
    "lima": ("lima/bin/limactl",),
    "wellforge": ("wellforge/forge-node.py", "wellforge/forge-worker.py", "wellforge/forge-run.py"),
}
_SCHEMA_VERSION = re.compile(r"^SCHEMA_VERSION\s*=\s*([0-9]+)\s*$", re.M)
_COMMIT = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_SAFE_PATH = re.compile(r"^[A-Za-z0-9._+@=,~-][A-Za-z0-9._+@=,~ /-]*$")
MAX_SOURCE = 4 * 1024 * 1024


def _bundle_error(message, **detail):
    return NodeError("bundle_unverified", message, "commit or revert the named files, then stage again", detail)


def excluded(rel):
    """Never staged: interpreter caches and anything that changes Python's import path."""
    base = rel.rsplit("/", 1)[-1]
    return ("__pycache__" in rel.split("/") or base.endswith((".pyc", ".pth")) or base == "pyvenv.cfg")


# ── git ──────────────────────────────────────────────────────────────────────────────────────────────

def _git(repo_root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}   # GIT_DIR etc. must not redirect us
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        p = subprocess.run(["git", "-C", repo_root] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=env, check=False)
    except OSError as e:
        raise _bundle_error("cannot run git: %s" % e.strerror)
    if p.returncode != 0:
        raise _bundle_error("git %s failed" % args[0], stderr=p.stderr.decode("utf-8", "replace")[-500:])
    return p.stdout


def _require_clean(repo_root, paths):
    out = _git(repo_root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none",
               "--", *paths)
    dirty = sorted(e[3:].decode("utf-8", "replace") for e in out.split(b"\0") if e[3:])
    if dirty:
        raise _bundle_error("modified or untracked files under the staged sources", files=dirty[:50], count=len(dirty))


def _tracked(repo_root, paths):
    """[(repo path, git mode)] of tracked files under `paths`."""
    out = []
    for entry in _git(repo_root, "ls-files", "-z", "-s", "--", *paths).split(b"\0"):
        if not entry:
            continue
        meta, path = entry.split(b"\t", 1)
        out.append((path.decode("utf-8"), meta.split(b" ", 1)[0].decode()))
    return out


# ── bundle content ───────────────────────────────────────────────────────────────────────────────────

def _read_regular(path, limit):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as e:
        raise _bundle_error("cannot read %s: %s" % (path, e.strerror))
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise _bundle_error("not a regular file: %s" % path)
        data = f.read(limit + 1)
    if len(data) > limit:
        raise _bundle_error("larger than %d bytes: %s" % (limit, path))
    return data


def _copy_sources(repo_root, tree):
    present = []
    for src, dst, required in SOURCES:
        files = _tracked(repo_root, [src])
        if not files:
            if required:
                raise _bundle_error("a required source is not tracked: %s" % src)
            continue
        present.append(src)
        for path, mode in files:
            if mode not in ("100644", "100755"):
                raise _bundle_error("only regular files are staged (git mode %s): %s" % (mode, path))
            if excluded(path):
                continue
            rel = dst + path[len(src):]
            out = os.path.join(tree, rel)
            os.makedirs(os.path.dirname(out), mode=0o700, exist_ok=True)
            with open(out, "xb") as f:
                f.write(_read_regular(os.path.join(repo_root, path), MAX_SOURCE))
    return present


def _drop_excluded(tree, top):
    for dirpath, dirnames, filenames in os.walk(os.path.join(tree, top)):
        for d in list(dirnames):
            if d == "__pycache__":
                shutil.rmtree(os.path.join(dirpath, d))
                dirnames.remove(d)
        for f in filenames:
            if excluded(f):
                os.unlink(os.path.join(dirpath, f))


def _inventory(tree):
    """Sorted (bytewise) relative paths of every regular file; refuses anything but files and directories."""
    files = []
    for dirpath, dirnames, filenames in os.walk(tree):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            rel = os.path.relpath(p, tree).replace(os.sep, "/")
            if not _SAFE_PATH.match(rel) or "//" in rel:
                raise _bundle_error("a bundle path is not representable in SHA256SUMS", path=rel)
            if stat.S_ISREG(st.st_mode):
                files.append(rel)
            elif not stat.S_ISDIR(st.st_mode):
                raise _bundle_error("the bundle may hold only regular files and directories (B1)", path=rel)
    return sorted(files, key=lambda r: r.encode("utf-8"))


def _canonical_modes(tree, executables):
    os.chmod(tree, 0o755)
    for dirpath, dirnames, filenames in os.walk(tree):
        for d in dirnames:
            os.chmod(os.path.join(dirpath, d), 0o755)
        for f in filenames:
            p = os.path.join(dirpath, f)
            rel = os.path.relpath(p, tree).replace(os.sep, "/")
            os.chmod(p, 0o755 if rel in executables else 0o644)


def sha256_file(path):
    h = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        for b in iter(lambda: f.read(M.CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def sums_text(tree):
    """The SHA256SUMS bytes for `tree` (every regular file but SHA256SUMS itself)."""
    lines = ["%s  ./%s\n" % (sha256_file(os.path.join(tree, rel)), rel) for rel in _inventory(tree) if rel != SUMS]
    return "".join(lines).encode("utf-8")


def digest_of(bundle_dir):
    """sha256 of the bundle's SHA256SUMS: THE bundle digest."""
    return hashlib.sha256(_read_regular(os.path.join(bundle_dir, SUMS), 64 * 1024 * 1024)).hexdigest()


def release_id(wellforge_version, digest):
    rid = "%s-%s" % (wellforge_version, digest[:12])
    if not _RELEASE.match(rid):
        raise _bundle_error("release id %r is not well formed" % rid)
    return rid


# ── release.json inputs read from the source tree, never by importing it ────────────────────────────

def _wellforge_version(repo_root):
    try:
        v = json.loads(_read_regular(os.path.join(repo_root, PLUGIN_JSON), 64 * 1024).decode("utf-8")).get("version")
    except (ValueError, AttributeError):
        v = None
    if not isinstance(v, str) or not re.match(r"^[0-9]+\.[0-9]+\.[0-9]+$", v):
        raise _bundle_error("plugin.json has no X.Y.Z version")
    return v


def _store_schema_version(repo_root):
    found = _SCHEMA_VERSION.findall(_read_regular(os.path.join(repo_root, MIGRATIONS), MAX_SOURCE).decode("utf-8"))
    if len(found) != 1:
        raise _bundle_error("forgerun/migrations.py must assign SCHEMA_VERSION exactly once", found=len(found))
    return int(found[0])


def _write_json(path, doc):
    with open(path, "x", encoding="utf-8") as f:
        f.write(json.dumps(doc, indent=2, sort_keys=True) + "\n")


# ── stage ────────────────────────────────────────────────────────────────────────────────────────────

def stage(out_dir, *, platform, arch, repo_root, cache_dir, fetch=M.fetch):
    """Build the bundle at `out_dir` (which must not exist). Returns {out, digest, release_id, files}.
    `fetch(artifact, cache_dir) -> path` is the test seam; its result is re-verified against the pin regardless."""
    if platform not in PLATFORMS:
        raise NodeError("unsupported_platform", "platform %r is not supported" % (platform,), "stage for darwin or linux")
    repo_root = os.path.realpath(repo_root)
    out_dir = os.path.abspath(out_dir)
    if os.path.lexists(out_dir):
        raise _bundle_error("the output directory already exists", out=out_dir)
    arts = M.select(M.load(os.path.join(repo_root, MANIFEST)), platform, arch)
    _require_clean(repo_root, [s for s, _, _ in SOURCES] + [PLUGIN_JSON])
    commit = _git(repo_root, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    if not _COMMIT.match(commit):
        raise _bundle_error("HEAD is not a commit id", head=commit[:80])
    version, store_version = _wellforge_version(repo_root), _store_schema_version(repo_root)

    tree = tempfile.mkdtemp(prefix=".stage-", dir=os.path.dirname(out_dir))
    try:
        for top in sorted(arts):
            a = arts[top]
            path = fetch(a, cache_dir)
            M.verify_file(path, a)
            M.extract(path, os.path.join(tree, top), a.strip_components)
            _drop_excluded(tree, top)
        sources = _copy_sources(repo_root, tree)
        executables = []
        for top in sorted(EXECUTABLES):
            for rel in EXECUTABLES[top]:
                p = os.path.join(tree, rel)
                if top != "wellforge" and top not in arts:
                    continue
                if not os.path.isfile(p) or os.path.islink(p):
                    if top == "wellforge" and rel == "wellforge/forge-node.py":
                        continue                            # optional until T8
                    raise _bundle_error("executable missing from the bundle: %s" % rel)
                executables.append(rel)
        # Upstream executables keep their x bit (Lima's helpers and the guest agents, Python's own scripts): taking it away
        # would break a tool at the first boot on the real host. Deterministic: the bit comes from the pinned tarball.
        for top in sorted(arts):
            for dirpath, _dirs, files in os.walk(os.path.join(tree, top)):
                for fn in files:
                    fp = os.path.join(dirpath, fn)
                    if not os.path.islink(fp) and os.lstat(fp).st_mode & 0o111:
                        rel = os.path.relpath(fp, tree)
                        if rel not in executables:
                            executables.append(rel)
        executables.sort()
        _write_json(os.path.join(tree, RELEASE), {
            "schema": RELEASE_SCHEMA,
            "wellforge_version": version,
            "wellforge_commit": commit,
            "platform": platform,
            "arch": arch,
            "artifacts": [{"name": arts[t].name, "version": arts[t].version, "url": arts[t].url,
                           "size": arts[t].size, "sha256": arts[t].sha256, "extract_to": t} for t in sorted(arts)],
            "sources": sorted(sources),
            "executables": executables,
            "python_version": arts["python"].version,
            "lima_version": arts["lima"].version if "lima" in arts else None,
            "store_schema_version": store_version,
        })
        _canonical_modes(tree, set(executables))
        sums = sums_text(tree)
        with open(os.path.join(tree, SUMS), "xb") as f:
            f.write(sums)
        os.chmod(os.path.join(tree, SUMS), 0o644)
        files = len(_inventory(tree))
        digest = hashlib.sha256(sums).hexdigest()
        rid = release_id(version, digest)
        os.rename(tree, out_dir)
    except BaseException:
        shutil.rmtree(tree, ignore_errors=True)
        raise
    return {"out": out_dir, "digest": digest, "release_id": rid, "files": files}
