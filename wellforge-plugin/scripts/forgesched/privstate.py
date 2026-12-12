"""The runner's private state: created owner-only whatever the operator's umask, refused (never repaired) when found unsafe.

WF-008A's path rule refuses a group- or other-writable directory on the chain of every path it is given (the runner's
`repo.git` and its `objects` among them), so a runner whose operator runs with a permissive umask (Ubuntu's default 0002,
user-private groups) used to create its own `repo.git` group-writable and then have every attempt refused `fs_unsafe_path`.

**Creation.** Everything the runner creates under its state dir is owner-only by construction, never by the umask:
* Python creates files and directories with explicit modes (0600 / 0700, `fs.open_dir_chain`, `os.open(..., 0o600)`,
  `mkdtemp`), which a umask can only narrow.
* A child process that writes runner state (git on `repo.git` and in the runner's own tmp, the runner-side gate command)
  is started with `umask=PRIVATE_UMASK`: `subprocess` sets it in the CHILD between fork and exec. The scheduler's own
  process-wide umask is never changed, so no concurrent scheduler thread ever sees a different one.

**Detection.** `check_state` walks the runner-owned trees and reports every entry that is group- or other-writable or not
owned by the runner's uid. It never chmods anything: state found unsafe (for example written before this module existed, under
umask 0002) is refused by `serve` and reported by `doctor`, with the paths and the operator's choices, before anything is
dispatched. A recursive repair would also bless whatever another user wrote through those bits.

Scope (what the runner owns): the state dir itself and its direct files, and recursively `repo.git` (the run store included),
`tmp` and `runs`. `attempts`, `scratch` and the node state are WF-008A's (it creates them with explicit modes and judges them
itself); `harness/<adapter>` directories are judged by WF-008A as directories, their contents belong to the harness. Those are
checked as directories only, not walked.
"""
from __future__ import annotations

import os
import stat

PRIVATE_UMASK = 0o077
UNSAFE_BITS = 0o022
WALKED = ("repo.git", "tmp", "runs")
DIR_ONLY = ("attempts", "scratch", "harness")
MAX_FINDINGS = 20
MAX_ENTRIES = 2_000_000          # a bound on the walk; reaching it is itself a finding (fail closed)


def mkdir_private(path):
    """`mkdir path` 0700 (a umask can only narrow it); an existing directory is left as it is (`check_state` judges it)."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass


def _judge(path, st, euid):
    why = []
    if not stat.S_ISLNK(st.st_mode) and st.st_mode & UNSAFE_BITS:
        why.append("group/other-writable")
    if st.st_uid != euid:
        why.append("owned by uid %d, not %d" % (st.st_uid, euid))
    return why


def check_state(state_dir, *, euid=None, max_findings=MAX_FINDINGS, max_entries=MAX_ENTRIES):
    """-> (findings, count): every runner-owned entry that is group/other-writable or not the runner's (module docstring),
    the first `max_findings` as `{"path", "mode", "why"}` (path relative to the state dir), and how many there are."""
    euid = os.geteuid() if euid is None else euid
    findings, count, seen = [], 0, 0

    def note(path, st, why):
        nonlocal count
        count += 1
        if len(findings) < max_findings:
            findings.append({"path": os.path.relpath(path, state_dir) if path != state_dir else ".",
                             "mode": "%04o" % (st.st_mode & 0o7777), "why": "; ".join(why)})

    def one(path):
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return None
        why = _judge(path, st, euid)
        if why:
            note(path, st, why)
        return st

    st = one(state_dir)
    if st is None or not stat.S_ISDIR(st.st_mode):
        return findings, count
    for name in sorted(os.listdir(state_dir)):
        p = os.path.join(state_dir, name)
        st = one(p)
        if st is None or not stat.S_ISDIR(st.st_mode) or name not in WALKED:
            if st is not None and stat.S_ISDIR(st.st_mode) and name == "harness":
                for sub in sorted(os.listdir(p)):
                    one(os.path.join(p, sub))
            continue
        for root, dirs, files in os.walk(p, followlinks=False):
            dirs.sort()
            for n in dirs + sorted(files):
                seen += 1
                if seen > max_entries:
                    note(root, os.lstat(root), ["walk bound of %d entries reached: not verified" % max_entries])
                    return findings, count
                one(os.path.join(root, n))
    return findings, count


ACTION = ("WellForge does not repair runner state: entries that were group/other-writable (for example created by a runner started "
          "under umask 0002 before this check existed) or that belong to another uid may have been written by someone else, and "
          "resetting their modes would hide that. Move this state dir aside (keep it for inspection) and set up a fresh one: node "
          "record, operators.json, runner.json and the harness login; then run doctor again.")
