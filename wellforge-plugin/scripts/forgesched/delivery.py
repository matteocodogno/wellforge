"""The run repository, delivery snapshots, container import and evidence carry (WF-009 T7; plan.md §7, §17 R7, R8, R11; AC-1.2, AC-1.3).

**Threat model.** A host worker runs as the runner's uid, so everything it can write is attacker-written: the workspace files, any `.git`
it creates, `.gitattributes`, symlinks and `.forge/` contents. Same-uid write access to `<state>/repo.git` and to the store is the
documented trusted-development assumption (R7; WF-008B removes it). Therefore:

* git NEVER runs with the worker's `.git`, nor with the workspace as a work tree.
* Collection never relies on `repo.git/config`: every snapshot, container import and overlay is built in a FRESH temporary bare git dir
  (`git init --bare --template=` into a private tmp), with plumbing only (`hash-object -w --no-filters`, `mktree`, `commit-tree`,
  `read-tree`/`apply --cached`/`write-tree` on a private index). The only thing taken from `repo.git` is objects, fetched by `file://`.
  The finished commit is then fetched into `repo.git`.
* Every git call: an environment built from nothing (`GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `HOME=<empty private tmp>`,
  `GIT_TERMINAL_PROMPT=0`; no inherited `GIT_*`), the `-c` pins of `forgeworker.workspace.GIT_CONFIG_FLAGS`, and an explicit `--git-dir`.
* The workspace is read with `os.scandir` over directory descriptors and `O_NOFOLLOW` opens. Symlinks become link blobs (mode 120000; the
  target text from `os.readlink`, never followed). Devices, FIFOs, sockets, an entry that changes type mid-walk, a `.git` (or alias) or
  `.gitmodules` component below the top level, and anything over the caps are refused. `.git` and `.forge` at the top level are excluded;
  the delivered tree keeps the INPUT commit's `.forge` entry (the runner owns `.forge`; evidence travels by `collect_evidence`). A top-level
  entry that is `.forge` in any other case (`.Forge`, `.FORGE`) is refused (`forge_case`), never delivered.
  The worktree's `.gitignore` is NOT honoured (plumbing does not read it, and attacker rules are not needed): the caps bound the size.
* A delivery may not add, modify or delete anything under top-level `.claude/` (compared case-insensitively) relative to its input tree
  (`claude_dir_changed`): the project settings the next attempt loads are the operator's, not the worker's. The finished tree is also
  scanned with `forgeworker.workspace.scan_tree` (secret-named files, escaping symlinks: `secret_file`, `symlink_escape`), and so is a
  commit before `publish`.

Standard library only.
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import urllib.parse

from forgeworker import fs, workspace
from forgeworker.errors import WorkerError

from . import privstate

KiB = 1024
MiB = 1024 * KiB
GiB = 1024 * MiB

# workspace snapshot caps (constructor overridable)
SNAPSHOT_FILES_MAX = 100_000
SNAPSHOT_FILE_MAX = 64 * MiB
SNAPSHOT_TOTAL_MAX = 1 * GiB
SNAPSHOT_DEPTH_MAX = 64
LINK_TARGET_MAX = 4096
# evidence (`.forge/runs/*`) and overlay caps
EVIDENCE_FILES_MAX = 64
EVIDENCE_FILE_MAX = 1 * MiB
EVIDENCE_TOTAL_MAX = 8 * MiB
# container import
PATCH_MAX = 4 * MiB                  # the handoff helper's PATCH_CAP
BUNDLE_MAX = 8 * MiB                 # quarantine.BUNDLE_MAX
MESSAGE_BODY_MAX = 64 * KiB
SUBJECT_MAX = 200

AUTHOR_NAME = "wellforge-runner"
AUTHOR_EMAIL = "runner@localhost"
OVERLAY_SUBJECT = "chore(run): evidence overlay (ephemeral attempt input)"

# The Conventional Commit subject of gates/scripts/check-commit-msg.py (the repository's commit-lint), verbatim.
COMMIT_TYPES = ["feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci", "chore", "revert"]
SUBJECT = re.compile(rf"^({'|'.join(COMMIT_TYPES)})(\([\w .,/-]+\))?(!)?: .+")

# WF-007 run ids (`forgerun.store.create_run`): `<UTC %Y-%m-%dT%H-%M-%SZ>-<command>-<feature>-<8 hex>`, parts from `[A-Za-z0-9._-]`.
RUN_ID = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}Z-[A-Za-z0-9._-]{1,170}-[0-9a-f]{8}\Z")
_SHA40 = re.compile(r"[0-9a-f]{40}\Z")
_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_FLAT = re.compile(r"[A-Za-z0-9._@+=,-]{1,120}\Z")          # handoff.py's flat report name
_O_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
_O_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_EXCLUDED_TOP = frozenset((".git", ".forge"))


DEEPEN_ALL = 2147483647               # `fetch --deepen`: every commit behind a shallow boundary
SHALLOW_SOURCE = ("the repository the base comes from is a shallow clone: the native profile needs the whole history of the authorized "
                  "revision (the spec's first commit, the work before base, the secret scan of every commit). Run `git fetch --unshallow` "
                  "in that repository (a CI checkout needs fetch-depth: 0), then submit again")


class DeliveryError(Exception):
    """`code` is `delivery_refused` (the input is refused: hostile, malformed or over a cap) or `delivery_failed` (git or the filesystem
    failed). `reason` is a stable token; `detail` is structured context (never an environment value)."""

    CODES = frozenset(("delivery_refused", "delivery_failed"))

    def __init__(self, code, reason, message, **detail):
        if code not in self.CODES:
            raise ValueError("unknown delivery error code: %r" % (code,))
        super().__init__("%s/%s: %s" % (code, reason, message))
        self.code, self.reason, self.message, self.detail = code, reason, message, dict(detail)


def _refuse(reason, message, **detail):
    return DeliveryError("delivery_refused", reason, message, **detail)


def _failed(reason, message, **detail):
    return DeliveryError("delivery_failed", reason, message, **detail)


# ── validation helpers ─────────────────────────────────────────────────────────────────────────────────
def check_subject(subject):
    """A single-line Conventional Commit subject (the repository's commit-lint regex), at most 200 characters."""
    if not isinstance(subject, str) or not subject or len(subject) > SUBJECT_MAX or any(c in subject for c in "\r\n\0") \
            or not SUBJECT.match(subject):
        raise _refuse("bad_subject", "the commit subject must be one Conventional Commit line (<type>[(scope)][!]: <description>)")
    return subject


def _message(subject, body):
    check_subject(subject)
    if body is None:
        body = ""
    if not isinstance(body, str) or "\0" in body or len(body.encode("utf-8")) > MESSAGE_BODY_MAX:
        raise _refuse("bad_body", "the commit body must be text without NUL, at most %d bytes" % MESSAGE_BODY_MAX)
    body = body.strip("\n")
    return (subject + "\n" + ("\n" + body + "\n" if body else "")).encode("utf-8")


def check_run_id(run_id):
    """A WF-007 run id that is also a valid ref component under `refs/heads/wf/`."""
    if not isinstance(run_id, str) or not RUN_ID.match(run_id) or ".." in run_id or run_id.endswith((".", ".lock")) \
            or "/." in run_id or run_id.startswith("."):
        raise _refuse("bad_run_id", "not a WF-007 run id")
    return run_id


def _check_sha(sha, what="sha", *, sha1_only=False):
    if not isinstance(sha, str) or not (_SHA40 if sha1_only else _SHA).match(sha):
        raise _refuse("bad_sha", "%s must be a full lowercase hex object id" % what)
    return sha


def _check_date(date):
    if isinstance(date, bool) or not isinstance(date, int) or date < 0 or date > 2 ** 40:
        raise _refuse("bad_date", "the commit date must be a non-negative integer epoch")
    return "%d +0000" % date


def _git_alias(name):
    return workspace._git_component(name)


def _open_workspace(ws_path):
    if not isinstance(ws_path, str) or not os.path.isabs(ws_path) or "\0" in ws_path:
        raise _refuse("bad_workspace", "the workspace path must be absolute")
    try:
        return os.open(ws_path, _O_DIR)
    except OSError:
        raise _refuse("bad_workspace", "the workspace is not a directory (or is a symlink)") from None


def _blob_id(fmt, data):
    h = hashlib.sha256() if fmt == "sha256" else hashlib.sha1()
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


# ── git ───────────────────────────────────────────────────────────────────────────────────────────────
class _Scratch:
    """One operation's private temporary directory: an empty `home/` (the git HOME) and, when asked, a fresh bare git dir."""

    def __init__(self, root):
        self.path = os.path.realpath(tempfile.mkdtemp(prefix="op-", dir=root))
        self.home = os.path.join(self.path, "home")
        os.mkdir(self.home, 0o700)

    def close(self):
        shutil.rmtree(self.path, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class RunRepo:
    """`<state_dir>/repo.git`, the runner-owned bare repository of one run state (plan §7, §17 R7/R11). Created owner-only with the
    hardened environment. `git` is the executable (default: `forgeworker.workspace.git_executable()`); the caps are overridable."""

    def __init__(self, state_dir, *, object_format="sha1", git=None, owners=None, allow_sticky=False, files_max=SNAPSHOT_FILES_MAX,
                 file_max=SNAPSHOT_FILE_MAX, total_max=SNAPSHOT_TOTAL_MAX, timeout=600):
        if object_format not in ("sha1", "sha256"):
            raise _refuse("bad_object_format", "object_format must be sha1 or sha256")
        self._kw = dict(owners=owners, allow_sticky=allow_sticky)
        self.state = state_dir
        os.close(fs.open_dir_chain(state_dir, create_missing=True, private_leaf=True, **self._kw))
        self.path = os.path.join(state_dir, "repo.git")
        self.tmp = os.path.join(state_dir, "tmp")
        os.close(fs.open_dir_chain(self.tmp, create_missing=True, private_leaf=True, **self._kw))
        self.git = workspace.git_executable(git, **self._kw)
        self.files_max, self.file_max, self.total_max, self.timeout = files_max, file_max, total_max, timeout
        if not os.path.isdir(self.path):
            with _Scratch(self.tmp) as s:
                tpl = os.path.join(s.path, "template")
                os.mkdir(tpl, 0o700)
                part = os.path.join(s.path, "repo.git")
                self._run(s, None, ["init", "-q", "--bare", "--template=" + tpl, "--object-format=" + object_format, part])
                os.chmod(part, 0o700)
                os.rename(part, self.path)        # atomic: a half-initialised repo.git is never visible
        os.close(fs.open_dir_chain(self.path, private_leaf=True, **self._kw))
        self.object_format = self._run_repo(None, ["rev-parse", "--show-object-format"]).decode().strip() or "sha1"

    # the one way git runs
    def _env(self, scratch, extra=None):
        env = workspace.hardened_env(self.git)
        env["HOME"] = scratch.home
        env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"})
        if extra:
            env.update(extra)
        return env

    def _run(self, scratch, git_dir, args, *, input=None, extra_env=None, ok=(0,), reason="git_failed", refuse=False):
        argv = [self.git, "--no-pager"]
        for flag in workspace.GIT_CONFIG_FLAGS + ("core.autocrlf=false", "core.safecrlf=false", "commit.gpgSign=false"):
            argv += ["-c", flag]
        if git_dir is not None:
            argv += ["--git-dir", git_dir]
        argv += list(args)
        try:
            proc = subprocess.Popen(argv, cwd=scratch.path, env=self._env(scratch, extra_env), stdin=subprocess.PIPE if input is not None
                                    else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, close_fds=True,
                                    start_new_session=True, umask=privstate.PRIVATE_UMASK)
        except OSError as e:
            raise _failed("git_unavailable", "cannot run git: %s" % e.strerror) from None
        try:
            out, err = proc.communicate(input, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.communicate()
            raise _failed("git_timeout", "git %s exceeded %s s" % (args[0], self.timeout)) from None
        if proc.returncode not in ok:
            make = _refuse if refuse else _failed
            raise make(reason, "git %s exited %d" % (args[0], proc.returncode), stderr=err.decode("utf-8", "replace")[:500])
        return out if ok == (0,) else (proc.returncode, out)

    def _check_repo(self):
        """`repo.git` is still a directory chain we trust, with no alternates (objects from elsewhere)."""
        os.close(fs.open_dir_chain(self.path, private_leaf=True, **self._kw))
        for name in ("alternates", "http-alternates"):
            if os.path.lexists(os.path.join(self.path, "objects", "info", name)):
                raise _refuse("alternates", "repo.git has objects/info/%s" % name)

    def _run_repo(self, scratch, args, **kw):
        if scratch is None:
            with _Scratch(self.tmp) as s:
                return self._run(s, self.path, args, **kw)
        return self._run(scratch, self.path, args, **kw)

    def _url(self, path):
        return "file://" + urllib.parse.quote(path, safe="/")

    def _fresh(self, scratch):
        """A FRESH bare git dir in the scratch: `init --bare --template=<empty>`; its config is the one init writes."""
        tpl = os.path.join(scratch.path, "tpl")
        os.mkdir(tpl, 0o700)
        g = os.path.join(scratch.path, "g.git")
        self._run(scratch, None, ["init", "-q", "--bare", "--template=" + tpl, "--object-format=" + self.object_format, g])
        return g

    def _fetch(self, scratch, into, url, src, dst, *, depth=None, deepen=None, reason="fetch_failed", refuse=False):
        args = ["fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules"]
        if depth is not None:
            args.append("--depth=%d" % depth)
        if deepen is not None:
            args.append("--deepen=%d" % deepen)
        self._run(scratch, into, args + ["--", url, "%s:%s" % (src, dst)], reason=reason, refuse=refuse)

    def _seed(self, scratch, g, sha, *, what="input"):
        """Fetch `sha` (depth 1) from repo.git into the fresh dir `g` as `refs/wf/input`."""
        self._check_repo()
        self._fetch(scratch, g, self._url(self.path), sha, "refs/wf/input", depth=1, reason="unknown_%s" % what, refuse=True)
        if self._rev(scratch, g, "refs/wf/input^{commit}") != sha:
            raise _refuse("unknown_%s" % what, "%s is not a commit of repo.git" % what)

    def _rev(self, scratch, g, rev):
        rc, out = self._run(scratch, g, ["rev-parse", "--verify", "-q", rev], ok=(0, 1))
        return out.decode().strip() if rc == 0 else None

    def _publish_into_repo(self, scratch, g, sha, ns):
        """Fetch commit `sha` from the fresh dir `g` into repo.git, anchored at `refs/wf/<ns>/<sha>` (never under refs/heads)."""
        self._run(scratch, g, ["update-ref", "refs/wf/out", sha])
        self._check_repo()
        ref = "refs/wf/%s/%s" % (ns, sha)
        self._fetch(scratch, self.path, self._url(g), "refs/wf/out", ref)
        if self._rev(scratch, self.path, ref + "^{commit}") != sha:
            raise _failed("fetch_back", "the new commit did not reach repo.git")
        return sha

    def _commit(self, scratch, g, tree, parent, message, date):
        extra = {"GIT_AUTHOR_NAME": AUTHOR_NAME, "GIT_AUTHOR_EMAIL": AUTHOR_EMAIL, "GIT_AUTHOR_DATE": date,
                 "GIT_COMMITTER_NAME": AUTHOR_NAME, "GIT_COMMITTER_EMAIL": AUTHOR_EMAIL, "GIT_COMMITTER_DATE": date}
        return self._run(scratch, g, ["commit-tree", tree, "-p", parent, "-F", "-"], input=message, extra_env=extra).decode().strip()

    def _ls_tree(self, scratch, g, treeish, *, recursive=False):
        """[(mode, type, oid, name bytes)] of a tree (`-z`, names raw)."""
        args = ["ls-tree", "-z", "--full-tree"] + (["-r"] if recursive else []) + [treeish]
        out = self._run(scratch, g, args)
        rows = []
        for rec in out.split(b"\0"):
            if not rec:
                continue
            meta, _, name = rec.partition(b"\t")
            mode, typ, oid = meta.decode("ascii").split(" ")
            rows.append((mode, typ, oid, name))
        return rows

    def _mktree(self, scratch, g, entries, *, missing=False):
        """entries: [(mode, type, oid, name bytes)] -> tree oid (`mktree -z`, which normalises the order). `missing` is for the walk,
        whose blobs are written in batches afterwards (their ids are computed here and checked against git's by `_flush`)."""
        data = b"".join(b"%s %s %s\t%s\0" % (m.encode(), t.encode(), o.encode(), n) for m, t, o, n in entries)
        return self._run(scratch, g, ["mktree", "-z"] + (["--missing"] if missing else []), input=data).decode().strip()

    def _with_input_forge(self, scratch, g, root_entries, input_sha):
        """The root entries without any top-level `.forge`, plus the input commit's `.forge` entry (if it has one)."""
        for e in root_entries:
            if e[3] != b".forge" and e[3].decode("utf-8", "surrogateescape").casefold() == ".forge":
                raise _refuse("forge_case", "a top-level .forge in another case: the runner owns .forge",
                              path=e[3].decode("utf-8", "surrogateescape")[:200])
        keep = [e for e in root_entries if e[3] != b".forge"]
        keep += [e for e in self._ls_tree(scratch, g, input_sha + "^{tree}") if e[3] == b".forge"]
        return keep

    def _validate_tree(self, scratch, g, tree):
        """No gitlink, no `.git`/`.gitmodules` component (aliases included), anywhere in the tree."""
        for mode, typ, _oid, name in self._ls_tree(scratch, g, tree, recursive=True):
            path = name.decode("utf-8", "surrogateescape")
            if mode == "160000" or typ == "commit":
                raise _refuse("gitlink", "the result contains a gitlink", path=path[:200])
            if any(_git_alias(c) for c in path.split("/")):
                raise _refuse("git_metadata", "the result contains a .git or .gitmodules component", path=path[:200])

    def _scan(self, scratch, git_dir, rev):
        """`forgeworker.workspace.scan_tree` over `rev` (a commit or tree) of `git_dir`: secret-named files and escaping symlinks are
        refused (`secret_file`, `symlink_escape`), as are gitlinks and `.git` components."""
        try:
            workspace.scan_tree(self.git, git_dir, rev, cwd=scratch.path)
        except WorkerError as e:
            reason = {"workspace_secret_file": "secret_file", "workspace_symlink_escape": "symlink_escape",
                      "fs_unsafe_path": e.detail.get("reason") or "unsafe_path"}.get(e.code)
            if reason is None:
                raise _failed("scan_failed", "the tree scan could not run (%s)" % e.code) from None
            raise _refuse(reason, e.message, path=str(e.detail.get("path") or "")[:200]) from None

    def _check_claude(self, scratch, g, tree, input_sha):
        """Anything under a top-level `.claude` (any case) must be exactly what the input tree has: the settings a later attempt loads
        (`--setting-sources project`) are the operator's. Entries are compared by name, mode, type and object id (a changed file anywhere
        below changes its directory's id)."""
        def claude(treeish):
            return {(n, m, t, o) for m, t, o, n in self._ls_tree(scratch, g, treeish)
                    if n.decode("utf-8", "surrogateescape").casefold() == ".claude"}
        changed = claude(tree) ^ claude(input_sha + "^{tree}")
        if changed:
            first = sorted(changed)[0][0].decode("utf-8", "surrogateescape")
            raise _refuse("claude_dir_changed", "a delivery may not add, modify or delete anything under top-level .claude/",
                          path=first[:200])

    def _finish(self, scratch, g, tree, input_sha, message, date, ns="commits"):
        if tree == self._rev(scratch, g, input_sha + "^{tree}"):
            return input_sha                                  # nothing changed: no empty commit
        self._check_claude(scratch, g, tree, input_sha)
        self._scan(scratch, g, tree)
        sha = self._commit(scratch, g, tree, input_sha, message, date)
        return self._publish_into_repo(scratch, g, sha, ns)

    # ── public API ────────────────────────────────────────────────────────────────────────────────
    def fetch_base(self, source_repo, sha, *, depth=1, history="revision"):
        """Fetch exactly the full 40-hex `sha` from the operator's repository (its checked common directory, `acquire_source` style) into
        repo.git as `refs/wf/base/<sha>`. Returns `sha`.

        `history="revision"` (the full profile, WF-008A's acquisition default): `depth` commits (1; `None` = no limit). The source
        is always asked, so the named repository must hold `sha` even when repo.git already does; a commit already in repo.git is
        fetched without a depth, because `--depth` would mark it a shallow boundary and cut the ancestry an earlier complete fetch
        brought.

        `history="complete"` (the native profile, D-SHALLOW-1): the WHOLE ancestry of `sha`, verified after the fetch. The native gate
        judges history (the spec's first commit, the work between it and base, the secret scan of every commit), and every later run
        commit descends from this base, so a complete base keeps every task input and delivery snapshot complete. A boundary that an
        earlier shallow fetch left in repo.git is deepened from the same source; history that still has a gap (the source repository is
        itself a shallow clone, or objects are missing) is refused `history_incomplete`, never treated as complete. Only `sha` is
        asked for: no other branch, tag or remote."""
        _check_sha(sha, "the base", sha1_only=True)
        if history not in ("revision", "complete"):
            raise _refuse("bad_history", "history must be 'revision' or 'complete'")
        if history == "complete":
            depth = None
        elif depth is not None and (isinstance(depth, bool) or not isinstance(depth, int) or depth < 1):
            raise _refuse("bad_depth", "depth must be a positive integer or None")
        common = workspace.resolve_common_dir(source_repo, **self._kw)
        self._check_repo()
        ref = "refs/wf/base/" + sha
        url = self._url(common)
        with _Scratch(self.tmp) as s:
            # present = the commit and its tree are here (a ref git rejected can leave a commit without its ancestry, never without its tree)
            present = self._rev(s, self.path, sha + "^{commit}") == sha and self._rev(s, self.path, sha + "^{tree}") is not None
            # the NAMED source must hold the commit: a copy already in repo.git (another repository's, an earlier run's) proves
            # nothing, and git's fetch does not ask the remote for an object it already has. Hardened like every call here; no lazy
            # fetch from the source's own promisor remote.
            rc, _o = self._run(s, common, ["cat-file", "-e", sha + "^{commit}"], extra_env={"GIT_NO_LAZY_FETCH": "1"}, ok=(0, 1, 128))
            if rc != 0:
                raise _refuse("base_unreachable", "the repository does not contain the requested base commit")
            try:
                # a present commit is fetched without a depth, which never re-shallows it
                self._fetch(s, self.path, url, sha, ref, depth=None if present else depth, reason="base_unreachable", refuse=True)
            except DeliveryError:
                if history == "complete" and os.path.lexists(os.path.join(common, "shallow")):
                    raise _refuse("history_incomplete", SHALLOW_SOURCE) from None
                raise
            if self._rev(s, self.path, ref + "^{commit}") != sha:
                self._run(s, self.path, ["update-ref", "-d", ref])
                if history == "complete" and os.path.lexists(os.path.join(common, "shallow")):
                    # git rejects the ref ("shallow roots are not allowed to be updated") and still exits 0
                    raise _refuse("history_incomplete", SHALLOW_SOURCE)
                raise _refuse("base_unreachable", "the fetched base is not the requested commit")
            if history == "complete":
                gap = self._history_gap(s, sha)
                if gap and os.path.lexists(os.path.join(self.path, "shallow")):
                    # a boundary an earlier shallow fetch left here: deepen it from this source (and only it)
                    try:
                        self._fetch(s, self.path, url, sha, ref, deepen=DEEPEN_ALL, reason="history_incomplete", refuse=True)
                    except DeliveryError:
                        pass
                    gap = self._history_gap(s, sha)
                if gap:
                    shallow_src = os.path.lexists(os.path.join(common, "shallow"))
                    raise _refuse("history_incomplete", SHALLOW_SOURCE if shallow_src else
                                  "the ancestry of the base is incomplete in the run repository (%s); the native profile needs the "
                                  "whole history of the authorized revision" % gap)
                if self._source_cut(s, common, sha):
                    # the source cannot prove the ancestry itself, even when repo.git already holds it from elsewhere
                    raise _refuse("history_incomplete", SHALLOW_SOURCE)
        return sha

    def _source_cut(self, s, common, sha):
        """True when a shallow boundary of the SOURCE repository lies in the ancestry of `sha` (walked in repo.git, whose ancestry
        of `sha` is complete by now). Reads the source's `shallow` file only; no git command runs in the source."""
        try:
            fd = os.open(os.path.join(common, "shallow"), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            return False
        except OSError:
            return True                        # unreadable or a symlink: not provably complete
        with os.fdopen(fd, "rb") as f:
            bounds = set(f.read().split())
        if not bounds:
            return False
        return bool(bounds.intersection(self._run(s, self.path, ["rev-list", sha, "--"]).split()))

    def _history_gap(self, s, sha):
        """None when the whole ancestry of `sha` is in repo.git; else why it is not (a shallow boundary in it, or a missing object)."""
        if self._rev(s, self.path, sha + "^{commit}") != sha:
            return "the commit is not in repo.git"
        try:
            listed = self._run(s, self.path, ["rev-list", sha, "--"])
        except DeliveryError:
            return "an object of its ancestry is missing"
        try:
            with open(os.path.join(self.path, "shallow"), "rb") as f:
                bounds = set(f.read().split())
        except FileNotFoundError:
            return None
        cut = bounds.intersection(listed.split())
        return "%d shallow boundary commit(s) in its ancestry" % len(cut) if cut else None

    def history_complete(self, sha):
        """True when the whole ancestry of `sha` is in repo.git (no shallow boundary reachable from it, no missing object)."""
        _check_sha(sha)
        self._check_repo()
        with _Scratch(self.tmp) as s:
            return self._history_gap(s, sha) is None

    def _walk(self, scratch, g, dir_fd, rel, depth, acc):
        """The tree of the directory `dir_fd` (None when empty). `acc` = {files, bytes, staged: [(path, oid)]}."""
        if depth > SNAPSHOT_DEPTH_MAX:
            raise _refuse("too_deep", "the workspace is nested deeper than %d directories" % SNAPSHOT_DEPTH_MAX, path=rel[:200])
        entries = []
        with os.scandir(dir_fd) as it:
            names = sorted(e.name for e in it)
        for name in names:
            path = (rel + "/" + name) if rel else name
            if not rel and name in _EXCLUDED_TOP:
                continue
            if not rel and name.casefold() == ".forge":
                raise _refuse("forge_case", "a top-level .forge in another case: the runner owns .forge", path=path[:200])
            if _git_alias(name):
                raise _refuse("git_metadata", "a .git or .gitmodules component in the workspace", path=path[:200])
            try:
                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except FileNotFoundError:
                raise _refuse("changed", "an entry vanished during the walk", path=path[:200]) from None
            bname = os.fsencode(name)
            if stat.S_ISLNK(st.st_mode):
                try:
                    target = os.readlink(bname, dir_fd=dir_fd)
                except OSError:
                    raise _refuse("changed", "an entry changed type during the walk", path=path[:200]) from None
                if not target or len(target) > LINK_TARGET_MAX or b"\0" in target:
                    raise _refuse("bad_link", "a symlink target is empty or longer than %d bytes" % LINK_TARGET_MAX, path=path[:200])
                entries.append(("120000", "blob", self._stage(scratch, acc, path, target), bname))
            elif stat.S_ISDIR(st.st_mode):
                try:
                    sub = os.open(name, _O_DIR, dir_fd=dir_fd)
                except OSError:
                    raise _refuse("changed", "an entry changed type during the walk", path=path[:200]) from None
                try:
                    if (os.fstat(sub).st_ino, os.fstat(sub).st_dev) != (st.st_ino, st.st_dev):
                        raise _refuse("changed", "an entry changed during the walk", path=path[:200])
                    tree = self._walk(scratch, g, sub, path, depth + 1, acc)
                finally:
                    os.close(sub)
                if tree is not None:
                    entries.append(("040000", "tree", tree, bname))
            elif stat.S_ISREG(st.st_mode):
                data, mode = self._read_regular(dir_fd, name, st, path)
                entries.append((mode, "blob", self._stage(scratch, acc, path, data), bname))
            else:
                raise _refuse("special_file", "a device, FIFO or socket in the workspace", path=path[:200])
        if not entries:
            return None
        return self._mktree(scratch, g, entries, missing=True)

    def _read_regular(self, dir_fd, name, st, path):
        if st.st_size > self.file_max:
            raise _refuse("file_too_large", "a file exceeds the %d-byte cap" % self.file_max, path=path[:200])
        try:
            fd = os.open(name, _O_READ, dir_fd=dir_fd)
        except OSError:
            raise _refuse("changed", "an entry changed type during the walk", path=path[:200]) from None
        try:
            fst = os.fstat(fd)
            if not stat.S_ISREG(fst.st_mode) or (fst.st_ino, fst.st_dev) != (st.st_ino, st.st_dev):
                raise _refuse("changed", "an entry changed during the walk", path=path[:200])
            chunks, total = [], 0
            while True:
                chunk = os.read(fd, min(1 << 20, self.file_max + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > self.file_max:
                    raise _refuse("file_too_large", "a file exceeds the %d-byte cap" % self.file_max, path=path[:200])
            return b"".join(chunks), ("100755" if fst.st_mode & stat.S_IXUSR else "100644")
        finally:
            os.close(fd)

    def _stage(self, scratch, acc, path, data):
        """Count `data` against the caps, write it to a private staging file and return its (computed) blob id. Blobs are written in
        batches by `_flush` (`hash-object -w --no-filters --stdin-paths` over the PRIVATE staged copies, never the workspace)."""
        acc["files"] += 1
        acc["bytes"] += len(data)
        if acc["files"] > self.files_max:
            raise _refuse("too_many_files", "the workspace has more than %d entries" % self.files_max)
        if acc["bytes"] > self.total_max:
            raise _refuse("too_large", "the workspace exceeds the %d-byte total cap" % self.total_max)
        oid = _blob_id(self.object_format, data)
        staged = os.path.join(acc["dir"], "%d" % acc["files"])
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)
        acc["staged"].append((staged, oid))
        acc["pending"] = acc.get("pending", 0) + len(data)
        if acc["pending"] > 64 * MiB or len(acc["staged"]) >= 4096:
            self._flush(scratch, acc["git"], acc)
        return oid

    def _flush(self, scratch, g, acc):
        if not acc["staged"]:
            return
        paths = b"".join(os.fsencode(p) + b"\n" for p, _ in acc["staged"])
        got = self._run(scratch, g, ["hash-object", "-w", "--no-filters", "--stdin-paths"], input=paths).decode().split()
        want = [o for _, o in acc["staged"]]
        if got != want:
            raise _failed("hash_mismatch", "git's blob ids differ from the computed ones")
        for p, _ in acc["staged"]:
            os.unlink(p)
        acc["staged"], acc["pending"] = [], 0

    def snapshot(self, ws_path, input_sha, *, subject, body, date):
        """A commit whose tree is the workspace tree (top-level `.git` and `.forge` excluded; the input's `.forge` kept) and whose parent is
        `input_sha`, built by plumbing in a FRESH temp git dir and fetched into repo.git (`refs/wf/commits/<sha>`). Author and committer
        are `wellforge-runner <runner@localhost>` at `date` (epoch seconds, +0000). Returns the new sha, or `input_sha` when the tree is
        unchanged (no empty commit). Refusals are `DeliveryError("delivery_refused", ...)`."""
        _check_sha(input_sha, "input_sha")
        message = _message(subject, body)
        when = _check_date(date)
        root = _open_workspace(ws_path)
        try:
            with _Scratch(self.tmp) as s:
                g = self._fresh(s)
                self._seed(s, g, input_sha)
                stage = os.path.join(s.path, "stage")
                os.mkdir(stage, 0o700)
                acc = {"files": 0, "bytes": 0, "staged": [], "dir": stage, "git": g}
                top = self._walk(s, g, root, "", 0, acc)
                self._flush(s, g, acc)
                entries = self._ls_tree(s, g, top) if top else []
                tree = self._mktree(s, g, self._with_input_forge(s, g, entries, input_sha))
                self._validate_tree(s, g, tree)
                return self._finish(s, g, tree, input_sha, message, when)
        finally:
            os.close(root)

    def import_container(self, accepted, input_sha, *, subject, body, date, source=None, patch=None):
        """The container attempt's result as ONE runner commit on `input_sha`: in a fresh temp git dir, fetch the accepted tip (from
        `source`: the quarantine bare repository, or the collected `commits.bundle` whose sha256 must equal `accepted.bundle_sha256`),
        require that it descends from `input_sha`, `read-tree` it into a private index, `apply --cached` the uncommitted patch (bytes, at
        most 4 MiB; a patch that fails is refused), `write-tree`, then `commit-tree -p input_sha` (the harness's own history is squashed).
        `accepted` is a WF-008A `quarantine.Accepted` or its dict, or None when the attempt produced no commits. Returns the new sha, or
        `input_sha` when nothing changed."""
        _check_sha(input_sha, "input_sha")
        message = _message(subject, body)
        when = _check_date(date)
        if patch is not None and (not isinstance(patch, (bytes, bytearray)) or len(patch) > PATCH_MAX):
            raise _refuse("bad_patch", "the patch must be bytes, at most %d" % PATCH_MAX)
        acc = None
        if accepted is not None:
            if isinstance(accepted, dict):
                acc = dict(accepted)
            elif dataclasses.is_dataclass(accepted):
                acc = dataclasses.asdict(accepted)
            else:
                raise _refuse("bad_accepted", "accepted must be a quarantine.Accepted, its dict, or None")
            tip, base = acc.get("tip"), acc.get("base")
            _check_sha(tip, "accepted.tip")
            _check_sha(base, "accepted.base")
            if base != input_sha:
                raise _refuse("base_mismatch", "the accepted record's base is not the attempt's input commit")
            if not isinstance(source, str) or not os.path.isabs(source):
                raise _refuse("bad_source", "an accepted tip needs `source`: the quarantine repository or the collected bundle")
        with _Scratch(self.tmp) as s:
            g = self._fresh(s)
            self._seed(s, g, input_sha)
            head = input_sha
            if acc is not None:
                head = self._fetch_tip(s, g, acc, source)
                rc, _ = self._run(s, g, ["merge-base", "--is-ancestor", input_sha, head], ok=(0, 1))
                if rc != 0:
                    raise _refuse("not_descendant", "the accepted tip does not descend from the input commit")
            if not patch and head == input_sha:
                return input_sha
            index = {"GIT_INDEX_FILE": os.path.join(s.path, "index")}
            self._run(s, g, ["read-tree", head], extra_env=index)
            if patch:
                self._run(s, g, ["apply", "--cached", "--whitespace=nowarn", "-"], input=bytes(patch), extra_env=index,
                          reason="patch_failed", refuse=True)
            tree = self._run(s, g, ["write-tree"], extra_env=index).decode().strip()
            tree = self._mktree(s, g, self._with_input_forge(s, g, self._ls_tree(s, g, tree), input_sha))
            self._validate_tree(s, g, tree)
            return self._finish(s, g, tree, input_sha, message, when)

    def _fetch_tip(self, s, g, acc, source):
        tip = acc["tip"]
        st = os.lstat(source) if os.path.lexists(source) else None
        if st is not None and stat.S_ISDIR(st.st_mode):
            for name in ("alternates", "http-alternates"):
                if os.path.lexists(os.path.join(source, "objects", "info", name)):
                    raise _refuse("alternates", "the source repository has objects/info/%s" % name)
            self._fetch(s, g, self._url(source), tip, "refs/wf/tip", reason="tip_unreachable", refuse=True)
        elif st is not None and stat.S_ISREG(st.st_mode):
            want = acc.get("bundle_sha256")
            dfd = os.open(os.path.dirname(source), _O_DIR)
            try:
                fd = os.open(os.path.basename(source), _O_READ, dir_fd=dfd)
            finally:
                os.close(dfd)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise _refuse("bad_source", "the bundle is not a regular file")
                data = os.read(fd, BUNDLE_MAX + 1)
                while len(data) <= BUNDLE_MAX:
                    more = os.read(fd, BUNDLE_MAX + 1 - len(data))
                    if not more:
                        break
                    data += more
            finally:
                os.close(fd)
            if len(data) > BUNDLE_MAX:
                raise _refuse("bundle_too_large", "the bundle exceeds %d bytes" % BUNDLE_MAX)
            if not isinstance(want, str) or hashlib.sha256(data).hexdigest() != want:
                raise _refuse("bundle_changed", "the bundle is not the one the accepted record names")
            private = os.path.join(s.path, "tip.bundle")
            with open(private, "xb") as f:
                f.write(data)
            heads = self._run(s, g, ["bundle", "list-heads", private], reason="bad_bundle", refuse=True).decode().splitlines()
            if heads != ["%s refs/wf/tip" % tip]:
                raise _refuse("bad_heads", "the bundle's heads are not exactly refs/wf/tip at the accepted tip")
            self._fetch(s, g, private, "refs/wf/tip", "refs/wf/tip", reason="tip_unreachable", refuse=True)
        else:
            raise _refuse("bad_source", "the source is neither a repository directory nor a bundle file")
        if self._rev(s, g, "refs/wf/tip^{commit}") != tip:
            raise _refuse("tip_mismatch", "the fetched tip is not the accepted one")
        return tip

    def overlay_input(self, head_sha, files):
        """An EPHEMERAL commit (never published under refs/heads): `head_sha`'s tree plus `.forge/runs/<name>` = bytes for each entry of
        `files` (mode 100644; existing `.forge` content kept, same names replaced). Names are single flat components; at most 64 files,
        1 MiB each, 8 MiB in total. The commit is anchored at `refs/wf/ephemeral/<sha>` and dated at `head_sha`'s committer time."""
        _check_sha(head_sha, "head_sha")
        if not isinstance(files, dict) or not files:
            raise _refuse("bad_overlay", "files must be a non-empty dict of name -> bytes")
        if len(files) > EVIDENCE_FILES_MAX:
            raise _refuse("too_many_files", "at most %d overlay files" % EVIDENCE_FILES_MAX)
        total = 0
        for name, data in files.items():
            if not isinstance(name, str) or not _FLAT.match(name) or name in (".", "..") or _git_alias(name):
                raise _refuse("bad_name", "an overlay name must be one flat path component", name=str(name)[:120])
            if not isinstance(data, (bytes, bytearray)):
                raise _refuse("bad_overlay", "overlay content must be bytes", name=name)
            if len(data) > EVIDENCE_FILE_MAX:
                raise _refuse("file_too_large", "an overlay file exceeds %d bytes" % EVIDENCE_FILE_MAX, name=name)
            total += len(data)
        if total > EVIDENCE_TOTAL_MAX:
            raise _refuse("too_large", "the overlay exceeds %d bytes" % EVIDENCE_TOTAL_MAX)
        with _Scratch(self.tmp) as s:
            g = self._fresh(s)
            self._seed(s, g, head_sha, what="head")
            root = self._ls_tree(s, g, head_sha + "^{tree}")
            forge = [e for e in root if e[3] == b".forge"]
            forge_entries, runs_entries = [], []
            if forge:
                if forge[0][1] != "tree":
                    raise _refuse("bad_forge", ".forge in the head commit is not a directory")
                forge_entries = self._ls_tree(s, g, forge[0][2])
                runs = [e for e in forge_entries if e[3] == b"runs"]
                if runs:
                    if runs[0][1] != "tree":
                        raise _refuse("bad_forge", ".forge/runs in the head commit is not a directory")
                    runs_entries = self._ls_tree(s, g, runs[0][2])
            names = set(n.encode() for n in files)
            stage = os.path.join(s.path, "stage")
            os.mkdir(stage, 0o700)
            acc = {"files": 0, "bytes": 0, "staged": [], "dir": stage, "git": g}
            new = [("100644", "blob", self._stage(s, acc, n, bytes(d)), n.encode()) for n, d in sorted(files.items())]
            self._flush(s, g, acc)
            runs_tree = self._mktree(s, g, [e for e in runs_entries if e[3] not in names] + new)
            forge_tree = self._mktree(s, g, [e for e in forge_entries if e[3] != b"runs"] + [("040000", "tree", runs_tree, b"runs")])
            tree = self._mktree(s, g, [e for e in root if e[3] != b".forge"] + [("040000", "tree", forge_tree, b".forge")])
            raw = self._run(s, g, ["cat-file", "commit", head_sha])
            ts = 0
            for line in raw.split(b"\n"):
                if line.startswith(b"committer "):
                    ts = int(line.rsplit(b" ", 2)[1])
                    break
                if not line:
                    break
            sha = self._commit(s, g, tree, head_sha, (OVERLAY_SUBJECT + "\n").encode(), _check_date(ts))
            return self._publish_into_repo(s, g, sha, "ephemeral")

    def import_input(self, git_dir, names):
        """WF-008C I13: an EPHEMERAL, parentless data commit built by the runner (`historyverify.input_repository`) brought into
        repo.git, so a WF-008A attempt (whose store and source are repo.git) can be provisioned from it. Its HEAD must be one
        commit with no parent whose tree is exactly the regular files `names`. Anchored at `refs/wf/ephemeral/<sha>`."""
        with _Scratch(self.tmp) as s:
            head = self._rev(s, git_dir, "HEAD^{commit}")
            if head is None:
                raise _refuse("unknown_input", "the data commit has no HEAD")
            raw = self._run(s, git_dir, ["cat-file", "commit", head])
            if any(line.startswith(b"parent ") for line in raw.split(b"\n\n", 1)[0].split(b"\n")):
                raise _refuse("bad_input", "the data commit has a parent")
            rows = self._ls_tree(s, git_dir, head + "^{tree}")
            if sorted((m, t, n) for m, t, _o, n in rows) != sorted(("100644", "blob", n.encode()) for n in names):
                raise _refuse("bad_input", "the data commit holds other than %s" % sorted(names))
            self._check_repo()
            ref = "refs/wf/ephemeral/%s" % head
            self._fetch(s, self.path, self._url(git_dir), "HEAD", ref)
            if self._rev(s, self.path, ref + "^{commit}") != head:
                raise _failed("fetch_back", "the data commit did not reach repo.git")
            return head

    def publish(self, run_id, sha):
        """Expose `sha` as `refs/heads/wf/<run_id>` in repo.git (the operator fetches it)."""
        check_run_id(run_id)
        _check_sha(sha)
        self._check_repo()
        ref = "refs/heads/wf/" + run_id
        with _Scratch(self.tmp) as s:
            self._run(s, None, ["check-ref-format", ref], reason="bad_run_id", refuse=True)
            if self._rev(s, self.path, sha + "^{commit}") != sha:
                raise _refuse("unknown_commit", "the commit is not in repo.git")
            self._scan(s, self.path, sha)                  # L3: what the operator will fetch is scanned once more
            self._run(s, self.path, ["update-ref", ref, sha])
        return ref

    def read_blob(self, sha, path):
        """The bytes of the regular file `path` in commit `sha` (`cat-file blob`, no filter; at most the per-file cap)."""
        _check_sha(sha)
        if not isinstance(path, str) or not path or path.startswith("/") or "\0" in path or "\n" in path \
                or any(p in ("", ".", "..") for p in path.split("/")):
            raise _refuse("bad_path", "the path must be relative and normalized")
        self._check_repo()
        with _Scratch(self.tmp) as s:
            spec = "%s:%s" % (sha, path)
            rc, typ = self._run(s, self.path, ["cat-file", "-t", spec], ok=(0, 1, 128))
            if rc != 0 or typ.strip() != b"blob":
                raise _refuse("not_a_file", "no regular file at that path", path=path[:200])
            ls = self._run(s, self.path, ["ls-tree", "-z", sha, "--", path])
            if not ls.startswith((b"100644 ", b"100755 ")):
                raise _refuse("not_a_file", "no regular file at that path", path=path[:200])
            size = int(self._run(s, self.path, ["cat-file", "-s", spec]).strip())
            if size > self.file_max:
                raise _refuse("file_too_large", "the blob exceeds the per-file cap", path=path[:200])
            return self._run(s, self.path, ["cat-file", "blob", spec])

    def scratch_checkout(self, sha):
        """A private temp worktree of `sha` with its OWN `.git` (fresh `init --template=`, `refs/heads/wf/run`), for runner-side trusted
        plugin use such as `native-gate.py record-review` (R8). The caller deletes it (`shutil.rmtree`). The content is the commit's,
        worker-authored included: symlinks are created as symlinks, so the caller must not follow them out."""
        _check_sha(sha)
        self._check_repo()
        path = os.path.realpath(tempfile.mkdtemp(prefix="checkout-", dir=self.tmp))
        try:
            with _Scratch(self.tmp) as s:
                gd = os.path.join(path, ".git")
                tpl = os.path.join(s.path, "tpl")
                os.mkdir(tpl, 0o700)
                self._run(s, None, ["init", "-q", "--template=" + tpl, "--object-format=" + self.object_format, path])
                self._fetch(s, gd, self._url(self.path), sha, "refs/heads/wf/run", depth=1, reason="unknown_commit", refuse=True)
                if self._rev(s, gd, "refs/heads/wf/run^{commit}") != sha:
                    raise _refuse("unknown_commit", "the commit is not in repo.git")
                self._run(s, gd, ["symbolic-ref", "HEAD", "refs/heads/wf/run"])
                self._run(s, gd, ["--work-tree", path, "read-tree", "-u", "--reset", sha])
            return path
        except BaseException:
            shutil.rmtree(path, ignore_errors=True)
            raise

    def preparation_delta(self, base, prep, path):
        """WF-008C §7.39: what the commits `base..prep` change, read from repo.git only. -> (commit count, the
        `--name-status` lines of base..prep, the added lines and the removed lines of `path` in that range: unified diff
        with no context, hunk content only). `base` must be an ancestor of `prep` (`not_descendant`)."""
        _check_sha(base, "base")
        _check_sha(prep)
        self._check_repo()
        with _Scratch(self.tmp) as s:
            for x in (base, prep):
                if self._rev(s, self.path, x + "^{commit}") != x:
                    raise _refuse("unknown_commit", "a commit is not in repo.git")
            rc, _ = self._run(s, self.path, ["merge-base", "--is-ancestor", base, prep], ok=(0, 1))
            if rc != 0:
                raise _refuse("not_descendant", "base is not an ancestor of the preparation")
            n = int(self._run(s, self.path, ["rev-list", "--count", "%s..%s" % (base, prep)]).strip() or b"0")
            ns = self._run(s, self.path, ["diff", "--name-status", "--no-renames", base, prep]).decode("utf-8", "replace")
            d = self._run(s, self.path, ["diff", "-U0", "--no-renames", "--no-color", base, prep, "--", path]).decode(
                "utf-8", "replace")
        added, removed, in_hunk = [], [], False
        for ln in d.splitlines():
            if ln.startswith("diff --git "):
                in_hunk = False
            elif ln.startswith("@@"):
                in_hunk = True
            elif in_hunk and ln.startswith("+"):
                added.append(ln[1:])
            elif in_hunk and ln.startswith("-"):
                removed.append(ln[1:])
        return n, [x for x in ns.splitlines() if x], added, removed

    def depth_between(self, base, sha):
        """The number of commits in `base..sha` (0 when equal); `base` must be an ancestor of `sha`."""
        _check_sha(base, "base")
        _check_sha(sha)
        self._check_repo()
        with _Scratch(self.tmp) as s:
            for x in (base, sha):
                if self._rev(s, self.path, x + "^{commit}") != x:
                    raise _refuse("unknown_commit", "a commit is not in repo.git")
            rc, _ = self._run(s, self.path, ["merge-base", "--is-ancestor", base, sha], ok=(0, 1))
            if rc != 0:
                raise _refuse("not_descendant", "base is not an ancestor of sha")
            return int(self._run(s, self.path, ["rev-list", "--count", "%s..%s" % (base, sha)]).strip() or b"0")


# ── evidence carry ────────────────────────────────────────────────────────────────────────────────────
def collect_evidence(ws_path, *, files_max=EVIDENCE_FILES_MAX, file_max=EVIDENCE_FILE_MAX, total_max=EVIDENCE_TOTAL_MAX):
    """`<ws>/.forge/runs/*` as {name: bytes}: regular files only, opened `O_NOFOLLOW`, flat names, capped (64 files, 1 MiB each, 8 MiB
    total). `.forge` or `runs` that is a symlink or not a directory is refused; a missing one yields {}. Links, FIFOs, devices and sockets
    inside `runs` are refused; subdirectories are skipped (not carried). Nothing is executed."""
    root = _open_workspace(ws_path)
    fds = [root]
    try:
        cur = root
        for comp in (".forge", "runs"):
            try:
                st = os.stat(comp, dir_fd=cur, follow_symlinks=False)
            except FileNotFoundError:
                return {}
            if stat.S_ISLNK(st.st_mode):
                raise _refuse("evidence_symlink", "%s is a symlink" % comp)
            if not stat.S_ISDIR(st.st_mode):
                raise _refuse("evidence_not_dir", "%s is not a directory" % comp)
            try:
                nxt = os.open(comp, _O_DIR, dir_fd=cur)
            except OSError:
                raise _refuse("evidence_changed", "%s changed during the read" % comp) from None
            fds.append(nxt)
            if (os.fstat(nxt).st_ino, os.fstat(nxt).st_dev) != (st.st_ino, st.st_dev):
                raise _refuse("evidence_changed", "%s changed during the read" % comp)
            cur = nxt
        out, total = {}, 0
        with os.scandir(cur) as it:
            names = sorted(e.name for e in it)
        for name in names:
            st = os.stat(name, dir_fd=cur, follow_symlinks=False)
            if stat.S_ISDIR(st.st_mode):
                continue
            if not _FLAT.match(name):
                raise _refuse("evidence_name", "an evidence file name is not a flat safe name", name=name[:120])
            if not stat.S_ISREG(st.st_mode):
                raise _refuse("evidence_not_regular", "an evidence entry is a link, FIFO, device or socket", name=name)
            if len(out) >= files_max:
                raise _refuse("evidence_too_many", "more than %d evidence files" % files_max)
            if st.st_size > file_max:
                raise _refuse("evidence_too_large", "an evidence file exceeds %d bytes" % file_max, name=name)
            try:
                fd = os.open(name, _O_READ, dir_fd=cur)
            except OSError:
                raise _refuse("evidence_changed", "an evidence file changed during the read", name=name) from None
            try:
                fst = os.fstat(fd)
                if not stat.S_ISREG(fst.st_mode) or (fst.st_ino, fst.st_dev) != (st.st_ino, st.st_dev):
                    raise _refuse("evidence_changed", "an evidence file changed during the read", name=name)
                data = b""
                while len(data) <= file_max:
                    chunk = os.read(fd, file_max + 1 - len(data))
                    if not chunk:
                        break
                    data += chunk
            finally:
                os.close(fd)
            if len(data) > file_max:
                raise _refuse("evidence_too_large", "an evidence file exceeds %d bytes" % file_max, name=name)
            total += len(data)
            if total > total_max:
                raise _refuse("evidence_too_large", "the evidence exceeds %d bytes in total" % total_max)
            out[name] = data
        return out
    finally:
        for fd in reversed(fds):
            os.close(fd)
