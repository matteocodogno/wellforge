"""Where the store lives, and making that place ready - without ever guessing.

The canonical store is `<git-common-dir>/wellforge/runstate.sqlite3`, shared by every
worktree of one repository. `<project>/.forge/state/runstate.sqlite3` is used only when
git answers "not a git repository" AND no `.git` entry (file or directory) exists on the way up
from the start directory. Git's wording differs between versions (2.47 says "not a git
repository" for a `.git` file that points nowhere), so the answer alone never proves we are
outside a repository: with a `.git` entry above us, git failing is a broken repository. Git
missing, a permission error or any other failure is `store_inaccessible` too: a fallback would
silently start a second, empty history (ADR "Failure shape").

`resolve()` only reads (it runs git, creates nothing). `prepare()` creates directories and
the empty database file with owner-only modes.
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from typing import Optional

from . import hooks
from .errors import StoreError

DB_NAME = "runstate.sqlite3"
SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
_LOCATION_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_NAMESPACE",
                 "GIT_PREFIX", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                 # these make git stop looking for a repository, which would read as "outside git"
                 "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM")


@dataclass(frozen=True)
class Location:
    store_kind: str                 # "git" | "fallback"
    directory: str                  # the directory holding the database file
    path: str                       # the database file
    root: str                       # git: the (realpath) common dir; fallback: the project dir
    worktree: Optional[str]         # realpath of the caller's work tree, if any
    project: Optional[str] = None   # fallback only


def _git(cwd, args):
    """Run git with the repository-selecting environment removed: where the store lives
    follows `start_dir`, not whatever GIT_DIR a hook happens to export."""
    env = {k: v for k, v in os.environ.items() if k not in _LOCATION_ENV}
    env["LC_ALL"] = "C"
    return subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, env=env)


def _git_entry_above(start):
    """The nearest `.git` (file or directory, even a broken one) at `start` or any parent up to
    the filesystem root, else None. Reads the tree only; the environment plays no part."""
    d = start
    while True:
        cand = os.path.join(d, ".git")
        if os.path.lexists(cand):
            return cand
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def _inaccessible(message, **detail):
    return StoreError("store_inaccessible", message, detail)


def resolve(start_dir=None):
    start = os.path.realpath(start_dir if start_dir is not None else os.getcwd())
    if not os.path.isdir(start):
        raise _inaccessible("start directory does not exist: %s" % start, start=start)
    try:
        out = _git(start, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
    except OSError as exc:
        raise _inaccessible("cannot run git (%s); refusing to guess where the store is" % exc,
                            start=start)
    if out.returncode == 0:
        common = os.path.realpath(out.stdout.strip())
        top = None
        t = _git(start, ["rev-parse", "--show-toplevel"])
        if t.returncode == 0 and t.stdout.strip():
            top = os.path.realpath(t.stdout.strip())
        directory = os.path.join(common, "wellforge")
        return Location("git", directory, os.path.join(directory, DB_NAME), common, top)
    err = (out.stderr or "").strip()
    if out.returncode == 128 and "not a git repository" in err:
        entry = _git_entry_above(start)
        if entry is not None:
            raise _inaccessible("%s exists but git cannot use it as a repository (%s); refusing to "
                                "start a second store beside it" % (entry, err), start=start, git=entry)
        directory = os.path.join(start, ".forge", "state")
        return Location("fallback", directory, os.path.join(directory, DB_NAME), start, None, start)
    if "path-format" in err or out.returncode == 129:
        raise _inaccessible("git is too old: --path-format needs git 2.13 or newer (%s)" % err,
                            start=start)
    raise _inaccessible("git could not resolve the repository: %s" % err, start=start,
                        returncode=out.returncode)


def _inside(child, parent):
    return os.path.realpath(child) == parent or \
        os.path.realpath(child).startswith(parent.rstrip(os.sep) + os.sep)


def _mkdir_private(path):
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        if not os.path.isdir(path):
            raise _inaccessible("%s exists and is not a directory" % path, path=path)
    except OSError as exc:
        raise _inaccessible("cannot create %s: %s" % (path, exc), path=path)


def _precreate_database(path):
    """Create the empty database file 0600 before SQLite sees it: SQLite gives -wal/-shm the
    main file's mode. Losing a race to another opener is fine."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    except FileExistsError:
        pass
    except OSError as exc:
        raise _inaccessible("cannot create %s: %s" % (path, exc), path=path)


def _fallback_ignore_and_tracking(loc):
    gi = os.path.join(loc.directory, ".gitignore")
    if not os.path.exists(gi):
        try:
            with open(gi, "x", encoding="utf-8") as f:
                f.write("*\n")
        except FileExistsError:
            pass
        except OSError as exc:
            raise _inaccessible("cannot write %s: %s" % (gi, exc), path=gi)
    hooks.point("fallback_before_database")
    try:
        ign = _git(loc.directory, ["check-ignore", "-q", "--", DB_NAME])
        tracked = _git(loc.directory, ["ls-files", "--", "runstate*"])
    except OSError:
        return  # no git here: nothing to commit into; the .gitignore stays for a later `git init`
    # check-ignore never reports a tracked path as ignored, so a tracked store must be named
    # first or it would read as "not ignored".
    if tracked.returncode == 0 and tracked.stdout.strip():
        raise StoreError("store_tracked",
                         "git tracks run-state files (%s); refusing to use them"
                         % ", ".join(tracked.stdout.split()),
                         {"tracked": tracked.stdout.split()})
    if ign.returncode == 1:
        raise _inaccessible("git does not ignore %s even with its .gitignore; refusing to create "
                            "a database that could be committed" % loc.path, path=loc.path)
    if ign.returncode not in (0, 128):
        raise _inaccessible("git check-ignore failed: %s" % (ign.stderr or "").strip(), path=loc.path)


def prepare(loc):
    """Create what the store needs, in the order that keeps it uncommittable."""
    if loc.store_kind == "git":
        _mkdir_private(loc.directory)
        if not _inside(loc.directory, loc.root):
            raise _inaccessible("%s resolves outside the git common directory" % loc.directory,
                                path=loc.directory)
    else:
        forge = os.path.dirname(loc.directory)
        project = os.path.realpath(loc.project or loc.root)
        try:
            os.makedirs(forge, exist_ok=True)
        except OSError as exc:
            raise _inaccessible("cannot create %s: %s" % (forge, exc), path=forge)
        if not _inside(forge, project):  # a symlinked .forge must not carry the store elsewhere
            raise _inaccessible("%s resolves outside the project directory" % forge, path=forge)
        if os.path.islink(loc.directory) and not _inside(loc.directory, project):
            raise _inaccessible("%s resolves outside the project directory" % loc.directory,
                                path=loc.directory)
        _mkdir_private(loc.directory)
        if not _inside(loc.directory, project):
            raise _inaccessible("%s resolves outside the project directory" % loc.directory,
                                path=loc.directory)
        _fallback_ignore_and_tracking(loc)
    _precreate_database(loc.path)
    if not _inside(loc.path, os.path.realpath(loc.directory)):
        raise _inaccessible("%s resolves outside its store directory" % loc.path, path=loc.path)


def permissions_report(loc):
    """Group/other bits on the directory or any store file. Reported, never changed."""
    loose, seen = [], []
    paths = [loc.directory] + [loc.path + s for s in ("",) + SIDE_SUFFIXES]
    for p in paths:
        try:
            m = os.stat(p).st_mode & 0o777
        except OSError:
            continue
        seen.append({"path": p, "mode": "%04o" % m})
        if m & 0o077:
            loose.append({"path": p, "mode": "%04o" % m})
    return {"ok": not loose, "loose": loose, "checked": seen}
