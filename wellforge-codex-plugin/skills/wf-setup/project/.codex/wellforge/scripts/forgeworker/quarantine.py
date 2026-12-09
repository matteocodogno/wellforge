"""Quarantine of a handed-off bundle and the accepted-refs registry (WF-008 T11; plan.md §9.3 items 3 and 4, §8.2, §8.8; AC-6.2, AC-6.5;
ADR private-checkout-workspace).

A bare repository under the runs root (`<runs_root>/.quarantine/<key>/repo.git`, one per source repository; the leading dot keeps it from
ever being read as a run id), SEEDED FROM THE SOURCE'S AUTHORIZED BASE (the control-plane-owned common directory, resolved and checked as for
provisioning; never from the worker volume) by the same hardened fetch as provisioning. The bundle the worker produced is then imported with the
hardened git environment of `workspace` (built from nothing; hooks, fsmonitor, attributes pinned off; `transfer.fsckObjects=true`):

1. `bundle verify` against the seeded base (an unrelated or prerequisite-less bundle fails here), and `bundle list-heads` must be exactly one
   line, `refs/wf/tip`;
2. `fetch` into `refs/wf-quarantine/<run8>/<attempt8>/out` (digest components: any run or attempt id is a safe ref component);
3. `base` is an ancestor of the tip, at most 200 commits in `BASE..tip`, no merge commit, `fsck --connectivity-only`, and a per-commit,
   per-path `diff-tree` check: modes 100644/100755 (or a deletion) only, symlink targets that stay inside the tree, no gitlink, no `.git`,
   `.gitmodules` or `.gitattributes` component (aliases included), every blob at most 8 MiB.

ANY failure deletes the quarantine ref in the same step (a rejected bundle's objects may remain in the object store, unreferenced: nothing
reads them, and git gc is not run). Accepted refs are appended to the repository-scoped, append-only, fsynced `registry.jsonl` beside the
repository; attempt cleanup never touches it. Nothing is merged, pushed or checked out. A consumer that checks an accepted ref out must use the
hardened git environment (no worker-controlled hooks, filters, attributes or configuration): that is WF-009's obligation.

The import runs under `guard` (the fence's `ops.lock`, plan §8.2: `guard([], fn)` is `Fence.guarded_call([], fn)`; no Docker call is made).

Standard library only.
"""
from __future__ import annotations

import dataclasses
import fcntl
import hashlib
import json
import os
import re
import shutil
import time
import urllib.parse

from . import fs, workspace
from .errors import WorkerError

MiB = 1024 * 1024
COMMITS_MAX = 200
BLOB_MAX = 8 * MiB
BUNDLE_MAX = 8 * MiB
PATHS_MAX = 20000
REGISTRY_MAX = 64 * MiB
_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_FORBIDDEN = frozenset((".git", "git~1", ".gitmodules", "gitmod~1", ".gitattributes", "gitatt~1"))
_REG_MODES = frozenset(("100644", "100755"))


def _fail(reason, message, **detail):
    return WorkerError("handoff_rejected", message, dict(detail, reason=reason))


def _forbidden(component):
    import unicodedata
    n = "".join(ch for ch in component if unicodedata.category(ch) != "Cf").split(":")[0].lower().rstrip(" .")
    return n in _FORBIDDEN


@dataclasses.dataclass(frozen=True)
class Accepted:
    run: str
    attempt: str
    ref: str
    tip: str
    base: str
    commits: int
    bundle_sha256: str
    at: str


class Quarantine:
    """The quarantine repository of ONE source repository, plus its registry. Open with `Quarantine.open`."""

    def __init__(self, root, ident, common_dir, git, *, service_uid=None, owners=None, allow_sticky=False):
        self.root, self.ident, self.common_dir, self.git, self._uid = root, ident, common_dir, git, service_uid
        self.dir = os.path.join(root, ".quarantine", ident)
        self.repo = os.path.join(self.dir, "repo.git")
        self._owners, self._sticky = owners, allow_sticky

    @classmethod
    def open(cls, runs_root, repo_path, *, git=None, service_uid=None, owners=None, allow_sticky=False):
        """Resolve the source's common directory (owned by the control-plane identity, no alternates, no writable component) and create
        the owner-only quarantine directory under `runs_root`."""
        git = workspace.git_executable(git, owners=owners, allow_sticky=allow_sticky)
        common = workspace.resolve_common_dir(repo_path, service_uid=service_uid, owners=owners, allow_sticky=allow_sticky)
        ident = hashlib.sha256(common.encode()).hexdigest()[:24]
        q = cls(runs_root, ident, common, git, service_uid=service_uid, owners=owners, allow_sticky=allow_sticky)
        os.close(fs.open_dir_chain(q.dir, create_missing=True, private_leaf=True, owners=owners, allow_sticky=allow_sticky))
        return q

    # ── git ───────────────────────────────────────────────────────────────────────────────────────
    def _git(self, args, **kw):
        kw.setdefault("code", "handoff_rejected")
        kw.setdefault("reason", "git_failed")
        return workspace._git(self.git, ["--git-dir", self.repo] + list(args), cwd=self.dir, **kw)

    def _init(self, fmt):
        if os.path.isdir(self.repo):
            return
        tpl = os.path.join(self.dir, "template")
        os.makedirs(tpl, mode=0o700, exist_ok=True)
        try:
            workspace._git(self.git, ["init", "-q", "--bare", "--template=" + tpl, "--object-format=" + fmt, self.repo], cwd=self.dir)
        finally:
            shutil.rmtree(tpl, ignore_errors=True)

    def seed(self, base_sha, *, depth=1):
        """Fetch the authorized base from the source's common directory (idempotent): `refs/wf-base/<sha>`. Never reads a worker volume.
        `revision_unreachable` when the source cannot serve it; the fetched tip must be that commit."""
        if not isinstance(base_sha, str) or not _SHA.match(base_sha):
            raise WorkerError("revision_unauthorized", "the base must be a full lowercase hex object id", {"reason": "malformed_sha"})
        # the common directory was checked when this object was opened; check again so a later change is refused too
        workspace.resolve_common_dir(self.common_dir, service_uid=self._uid, owners=self._owners, allow_sticky=self._sticky)
        self._init("sha256" if len(base_sha) == 64 else "sha1")
        ref = "refs/wf-base/" + base_sha
        have = self._git(["rev-parse", "--verify", "-q", ref + "^{commit}"], ok=(0, 1)).decode().strip()
        if have == base_sha:
            return ref
        fetch = ["fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules"]
        if depth is not None:
            fetch.append("--depth=%d" % depth)
        url = "file://" + urllib.parse.quote(self.common_dir, safe="/")
        self._git(fetch + ["--", url, "%s:%s" % (base_sha, ref)], code="revision_unreachable", reason="fetch_failed", timeout=600)
        tip = self._git(["rev-parse", "--verify", ref + "^{commit}"], code="revision_unreachable", reason="tip_mismatch").decode().strip()
        if tip != base_sha:
            self._git(["update-ref", "-d", ref])
            raise WorkerError("revision_unreachable", "the fetched base is not the authorized commit", {"reason": "tip_mismatch"})
        return ref

    # ── the registry ──────────────────────────────────────────────────────────────────────────────
    def _dirfd(self):
        return fs.open_dir_chain(self.dir, private_leaf=True, owners=self._owners, allow_sticky=self._sticky)

    def accepted(self):
        """Every accepted ref ever recorded for this repository, oldest first. A torn final line (a crash mid-append) is ignored."""
        dfd = self._dirfd()
        try:
            try:
                raw = fs.read_file_at(dfd, "registry.jsonl", REGISTRY_MAX, owners=self._owners)
            except WorkerError as e:
                if e.detail.get("reason") == "missing":
                    return []
                raise
        finally:
            os.close(dfd)
        out = []
        lines = raw.decode("utf-8", "replace").split("\n")
        for i, line in enumerate(lines):
            if not line:
                continue
            try:
                rec = json.loads(line)
                out.append(Accepted(**{k: rec[k] for k in ("run", "attempt", "ref", "tip", "base", "commits", "bundle_sha256", "at")}))
            except (ValueError, KeyError, TypeError):
                if i == len(lines) - 1:
                    continue
                raise WorkerError("fs_unsafe_path", "the quarantine registry has a malformed line", {"reason": "bad_registry"}) from None
        return out

    def _record(self, rec):
        dfd = self._dirfd()
        try:
            fd = fs.open_file_at(dfd, "registry.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600, owners=self._owners)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                fs.append_durable(fd, (json.dumps(rec, sort_keys=True) + "\n").encode())
                fs.fsync_dir(dfd)
            finally:
                os.close(fd)
        finally:
            os.close(dfd)

    # ── admission ─────────────────────────────────────────────────────────────────────────────────
    @staticmethod
    def ref_of(run_id, attempt_id):
        return "refs/wf-quarantine/%s/%s/out" % (workspace.run8_of(run_id), workspace.run8_of(attempt_id))

    def admit(self, collected, *, run_id, attempt_id, base_sha, depth=1, guard=None, now=None):
        """Import `collected.bundle` (a `handoff.Collected`) as the quarantine ref of this run and attempt, validate it, and on success record
        it in the registry; any failure deletes the ref and raises `handoff_rejected`. Returns `Accepted`. With no bundle (no commits) there is
        nothing to import: returns None."""
        if collected.bundle is None:
            return None
        run = lambda hold: self._admit(collected, run_id, attempt_id, base_sha, depth, now)      # noqa: E731
        if guard is None:
            return run(None)
        return guard([], run)

    def _admit(self, collected, run_id, attempt_id, base_sha, depth, now):
        bundle_sha = collected.files["commits.bundle"]
        bundle = collected.bundle
        self._check_bundle_file(bundle, bundle_sha)
        base_ref = self.seed(base_sha, depth=depth)
        ref = self.ref_of(run_id, attempt_id)
        if self._git(["rev-parse", "--verify", "-q", ref], ok=(0, 1)).strip():
            raise _fail("already_admitted", "this run and attempt already have a quarantine ref")
        done = False
        try:
            tip, commits = self._import(bundle, base_sha, base_ref, ref)
            rec = {"run": run_id, "attempt": attempt_id, "ref": ref, "tip": tip, "base": base_sha, "commits": commits,
                   "bundle_sha256": bundle_sha, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now if now is not None else time.time()))}
            self._record(rec)
            done = True
            return Accepted(**rec)
        finally:
            if not done:
                self._delete_ref(ref)

    def _delete_ref(self, ref):
        """Delete the quarantine ref (idempotent) and prove it is gone: a rejected ref that stays is worker content left behind."""
        try:
            self._git(["update-ref", "-d", ref])
            still = self._git(["rev-parse", "--verify", "-q", ref], ok=(0, 1)).strip()
        except WorkerError as e:
            raise WorkerError("cleanup_incomplete", "the quarantine ref could not be deleted: %s" % e.message,
                              {"reason": "ref_not_deleted", "ref": ref}) from e
        if still:
            raise WorkerError("cleanup_incomplete", "the quarantine ref is still there after its deletion", {"reason": "ref_not_deleted", "ref": ref})

    def _check_bundle_file(self, path, want_sha):
        d, name = os.path.split(path)
        dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            data = fs.read_file_at(dfd, name, BUNDLE_MAX, owners=self._owners)
        except WorkerError as e:
            raise _fail("bundle_unsafe", "the bundle is not a safe regular file: %s" % e.message) from None
        finally:
            os.close(dfd)
        if hashlib.sha256(data).hexdigest() != want_sha:
            raise _fail("bundle_changed", "the bundle differs from what was collected")

    def _import(self, bundle, base, base_ref, ref):
        self._git(["bundle", "verify", bundle], reason="bundle_verify")
        heads = self._git(["bundle", "list-heads", bundle], reason="list_heads").decode("utf-8", "replace").splitlines()
        if len(heads) != 1 or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})? refs/wf/tip", heads[0]):
            raise _fail("bad_heads", "the bundle's heads are not exactly refs/wf/tip", heads=[h[:100] for h in heads[:5]])
        tip_declared = heads[0].split(" ")[0]
        self._git(["fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules", bundle, "refs/wf/tip:" + ref], reason="fetch")
        tip = self._git(["rev-parse", "--verify", ref + "^{commit}"], reason="not_a_commit").decode().strip()
        if tip != tip_declared:
            raise _fail("tip_mismatch", "the fetched tip is not the one the bundle declared")
        if self._git(["merge-base", base, tip], ok=(0, 1)).decode().strip() != base:
            raise _fail("not_descendant", "the base is not an ancestor of the tip")
        commits = int(self._git(["rev-list", "--count", "%s..%s" % (base, tip)]).decode().strip() or "0")
        if commits < 1 or commits > COMMITS_MAX:
            raise _fail("commit_count", "%d commits in BASE..tip (1 to %d allowed)" % (commits, COMMITS_MAX), commits=commits)
        if self._git(["rev-list", "--merges", "--max-count=1", "%s..%s" % (base, tip)]).strip():
            raise _fail("merge_commit", "the range contains a merge commit")
        self._git(["fsck", "--connectivity-only", "--no-dangling", "--no-progress"], reason="fsck")
        self._check_paths(base, tip)
        return tip, commits

    def _check_paths(self, base, tip):
        commits = self._git(["rev-list", "--reverse", "%s..%s" % (base, tip)]).decode().split()
        links, blobs, seen = [], {}, 0
        for c in commits:
            raw = self._git(["diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-abbrev", c + "^", c], timeout=120)
            fields = raw.split(b"\0")
            i = 0
            while i + 1 < len(fields) and fields[i]:
                meta, path = fields[i].decode("ascii", "replace"), fields[i + 1].decode("utf-8", "surrogateescape")
                i += 2
                seen += 1
                if seen > PATHS_MAX:
                    raise _fail("too_many_paths", "more than %d changed paths" % PATHS_MAX)
                parts = meta.lstrip(":").split(" ")
                if len(parts) != 5:
                    raise _fail("bad_diff", "unreadable diff-tree output")
                mode, oid = parts[1], parts[3]
                if any(_forbidden(p) for p in path.split("/")):
                    raise _fail("forbidden_path", "a .git, .gitmodules or .gitattributes path component", path=path[:200])
                if mode == "000000":
                    continue
                if mode == "160000":
                    raise _fail("gitlink", "a gitlink (submodule) entry", path=path[:200])
                if mode == "120000":
                    links.append((path, oid))
                elif mode not in _REG_MODES:
                    raise _fail("mode", "mode %s is not 100644, 100755 or a symlink" % mode, path=path[:200])
                blobs[oid] = path
        self._check_blobs(blobs)
        self._check_links(links)

    def _check_blobs(self, blobs):
        if not blobs:
            return
        out = self._git(["cat-file", "--batch-check"], input=("\n".join(blobs) + "\n").encode(), timeout=300).decode().splitlines()
        if len(out) != len(blobs):
            raise _fail("bad_blob", "unreadable blob listing")
        for line in out:
            parts = line.split(" ")
            if len(parts) != 3 or parts[1] != "blob" or not parts[2].isdigit():
                raise _fail("bad_blob", "a changed entry is not a readable blob", path=blobs.get(parts[0], "?")[:200])
            if int(parts[2]) > BLOB_MAX:
                raise _fail("blob_too_large", "a blob of %s bytes (cap %d)" % (parts[2], BLOB_MAX), path=blobs.get(parts[0], "?")[:200])

    def _check_links(self, links):
        if not links:
            return
        out = self._git(["cat-file", "--batch"], input=("\n".join(o for _, o in links) + "\n").encode(), timeout=300)
        pos = 0
        for path, oid in links:
            nl = out.index(b"\n", pos)
            head = out[pos:nl].decode("ascii", "replace").split(" ")
            if len(head) != 3 or head[0] != oid or head[1] != "blob":
                raise _fail("symlink_unreadable", "cannot read the symlink blob", path=path[:200])
            size = int(head[2])
            target = out[nl + 1:nl + 1 + size].decode("utf-8", "surrogateescape")
            pos = nl + 1 + size + 1
            if size > 4096 or workspace._escapes(path, target):
                raise _fail("symlink_escape", "the symlink escapes the tree", path=path[:200], target=target[:200])
