"""Artifact handoff: the bytes-only helper, host collection under the client tar policy, and the required-output ledger
(WF-008 T11; plan.md §9.3 items 1, 2, 5; AC-6.2, AC-6.3, AC-6.5, AC-10.10; feasibility E2, E11-A2; ADR private-checkout-workspace).

The worker's repository is attacker-written: its config, hooks, attributes, filters, fsmonitor settings, alternates, links and object
stores are not ours. So nothing on the control plane, and no git, ever reads it.

**The helper (`HELPER_SOURCE`).** A python program, passed as `python3 -I -S -c <source> /ws /in /out /tmp "" <report>...` to the
never-before-started helper container of the pinned worker image (worker profile: uid 10001, no capabilities, no network, read-only root,
`ws` and `in` volumes READ-ONLY, `out` read-write). It never runs git in the worker repository: it copies the object FILES as bytes (only names
matching the object-name rules, every other name excluded, `objects/info/*` included in "every other"), reads the tip as TEXT from the
`refs/heads/wf/run` file or `packed-refs`, and builds `commits.bundle` (`refs/wf/tip ^BASE`), `uncommitted.patch` (`--no-ext-diff
--no-textconv`), the declared reports (plain regular files only) and `MANIFEST.sha256` in ITS OWN git directory (`git init --template=`,
the config of which is the one the helper writes: no filter, hook, fsmonitor, textconv or alias exists to be honoured). A refusal writes
`REFUSED` and exits 3. The helper is DATA for the library; it is never imported on the host (the test suite runs it as shipped, against
hostile fixture repositories, with canary scripts that must stay silent).

**Collection (`collect`).** The worker container is removed by id first (`termination_unverified` if it still answers); the helper runs;
`tarpolicy.download` HEAD-checks `/out`, GETs the tar from the exited helper and extracts it through the client tar policy (regular files and
directories only, names, depth, owner, caps, no links, no devices, no FIFOs, truncation refused) with `openat(O_NOFOLLOW|O_EXCL)` into an
owner-only directory; every extracted file is then read back by `fs.read_file_at` (`O_NOFOLLOW|O_NONBLOCK`, regular, owner-only, one link,
size-capped) and compared with the helper's `MANIFEST.sha256`. Any violation is `handoff_rejected` and wipes what was collected.

**Required outputs (`Ledger`).** `required.json`-style bookkeeping in the attempt's `handoff/` directory: names declared required before
launch, names collected, names explicitly declared absent with a reason. `Ledger.check_cleanup()` is what cleanup (T13) calls: it refuses
(`required_output_missing`) while any required name is neither collected nor declared absent. After `mark_cleaned()` nothing is collected.

Standard library only.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import secrets
import stat

from . import dockerapi, fs, runtime, tarpolicy, workspace
from .errors import WorkerError

KiB = 1024
MiB = 1024 * KiB
OBJECT_CAP = 8 * MiB
COMMITS_MAX = 200
REPORTS_MAX = 64
REPORT_CAP = MiB
LEDGER_MAX = 256 * KiB
REFUSED_CODE = 3
_FLAT = re.compile(r"[A-Za-z0-9._@+=,-]{1,120}\Z")
_REPORT = re.compile(r"[A-Za-z0-9._@+=,/-]{1,200}\Z")
_NAMES_FIXED = ("commits.bundle", "uncommitted.patch", "MANIFEST.sha256", "rejected.txt", "REFUSED")
_MANIFEST_LINE = re.compile(r"([0-9a-f]{64})  ([A-Za-z0-9._@+=,/-]{1,255})\Z")
OUT_MOUNT = "/out"


def _fail(code, reason, message, **detail):
    return WorkerError(code, message, dict(detail, reason=reason))


# ── the helper ────────────────────────────────────────────────────────────────────────────────────────
HELPER_SOURCE = r"""
import hashlib, os, re, stat, subprocess, sys

MiB = 1 << 20
OBJ_CAP, OBJ_FILES, COMMITS_MAX, BUNDLE_CAP, PATCH_CAP, REPORT_CAP, CAND_CAP = 8 * MiB, 20000, 200, 8 * MiB, 4 * MiB, MiB, MiB
REFUSED, INTERNAL = 3, 4
WS, IN, OUT, TMP = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
GIT = sys.argv[5]
DECLARED = sys.argv[6:]
FLAGS = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "transfer.fsckObjects=true", "-c", "gc.auto=0",
         "-c", "maintenance.auto=false", "-c", "core.attributesFile=/dev/null", "-c", "core.excludesFile=/dev/null",
         "-c", "core.autocrlf=false", "-c", "core.quotePath=false", "-c", "diff.renames=false"]
ENV = None
REJECTED = []


class Refusal(Exception):
    pass


def refuse(message):
    text = re.sub(r"[^A-Za-z0-9._/@+=,:() -]", "?", message)[:300]
    try:
        fd = os.open(os.path.join(OUT, "REFUSED"), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        os.write(fd, (text + "\n").encode())
        os.close(fd)
    except OSError:
        pass
    sys.stderr.write("handoff: refused: %s\n" % text)
    sys.exit(REFUSED)


def plain(path, kind):
    try:
        st = os.lstat(path)
    except OSError:
        return False
    ok = stat.S_ISDIR(st.st_mode) if kind == "dir" else stat.S_ISREG(st.st_mode)
    return ok and os.path.realpath(path) == path


def read_bytes(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            raise Refusal("%s is not a regular file within its cap" % os.path.basename(path))
        data = b""
        while len(data) < st.st_size:
            chunk = os.read(fd, min(1 << 20, st.st_size - len(data)))
            if not chunk:
                break
            data += chunk
        return data
    finally:
        os.close(fd)


def find_git():
    if GIT:
        return GIT
    for p in ("/usr/bin/git", "/usr/local/bin/git"):
        if os.path.isfile(p):
            return p
    raise Refusal("no git executable")


def git(args, *, cwd=None, extra=None, ok=(0,), inp=None):
    env = dict(ENV)
    env.update(extra or {})
    try:
        p = subprocess.run([GIT_EXE] + FLAGS + args, cwd=cwd or TMP, env=env, input=inp, stdin=None if inp is not None else subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1500)
    except (OSError, subprocess.SubprocessError) as e:
        raise Refusal("git %s: %s" % (args[0], type(e).__name__))
    if p.returncode not in ok:
        raise Refusal("git %s exited %d" % (args[0], p.returncode))
    return p


def note(name, why):
    if len(REJECTED) < 200:
        REJECTED.append("%s\t%s" % (re.sub(r"[^A-Za-z0-9._/@+=,:-]", "?", name)[:120], why))


def copy_objects(fmt, repo):
    loose_len = 38 if fmt == "sha1" else 62
    hexlen = 40 if fmt == "sha1" else 64
    loose = re.compile(r"[0-9a-f]{%d}\Z" % loose_len)
    packs = re.compile(r"pack-[0-9a-f]{%d}\.(pack|idx)\Z" % hexlen)
    objs = os.path.join(WS, ".git", "objects")
    plan, total = [], 0
    for name in sorted(os.listdir(objs)):
        sub = os.path.join(objs, name)
        if re.fullmatch(r"[0-9a-f]{2}", name):
            rx = loose
        elif name == "pack":
            rx = packs
        else:
            continue
        if not plain(sub, "dir"):
            continue
        for fname in sorted(os.listdir(sub)):
            if not rx.match(fname):
                continue
            try:
                st = os.lstat(os.path.join(sub, fname))
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            total += st.st_size
            plan.append((name, fname, st.st_size))
            if total > OBJ_CAP or len(plan) > OBJ_FILES:
                raise Refusal("object bytes exceed cap")
    for name, fname, size in plan:
        dst_dir = os.path.join(repo, ".git", "objects", name)
        os.makedirs(dst_dir, exist_ok=True)
        if os.path.lexists(os.path.join(dst_dir, fname)):
            continue            # the authoritative base objects came from the input bundle: a same-named worker file never replaces them
        data = read_bytes(os.path.join(objs, name, fname), OBJ_CAP)
        fd = os.open(os.path.join(dst_dir, fname), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
    return len(plan), total


def tip_from_text(hexlen):
    ref = "refs/heads/wf/run"
    sha_rx = re.compile(r"[0-9a-f]{%d}\Z" % hexlen)
    loose = os.path.join(WS, ".git", ref)
    if plain(loose, "file"):
        text = read_bytes(loose, 200).decode("ascii", "replace").strip()
        if sha_rx.match(text):
            return text
        raise Refusal("no valid refs/heads/wf/run (not hex)")
    if os.path.lexists(loose):
        raise Refusal("no valid refs/heads/wf/run (symlink or not a plain file)")
    packed = os.path.join(WS, ".git", "packed-refs")
    if plain(packed, "file"):
        for line in read_bytes(packed, 1 * MiB).decode("ascii", "replace").splitlines():
            parts = line.split(" ")
            if len(parts) == 2 and parts[1] == ref and sha_rx.match(parts[0]):
                return parts[0]
    raise Refusal("no valid refs/heads/wf/run (missing)")


def sanitize_report(path):
    if not re.fullmatch(r"[A-Za-z0-9._@+=,/-]{1,200}", path) or path.startswith("/"):
        return None
    parts = path.split("/")
    if any(p in ("", ".", "..") or p.lower().rstrip(" .") in (".git", ".gitmodules", "git~1") for p in parts):
        return None
    return parts


def uncommitted(tip, hexlen):
    extra = {"GIT_DIR": os.path.join(TMP, "h", ".git"), "GIT_WORK_TREE": WS, "GIT_INDEX_FILE": os.path.join(TMP, "idx"),
             "GIT_LITERAL_PATHSPECS": "1"}
    git(["read-tree", tip], extra=extra)
    names = []
    for args in (["ls-files", "-z", "--modified"], ["ls-files", "-z", "--others", "--exclude-standard"]):
        for n in git(args, extra=extra).stdout.split(b"\0"):
            if n and n not in names:
                names.append(n)
    cand = []
    for raw in names:
        try:
            n = raw.decode("utf-8")
        except UnicodeDecodeError:
            note("?", "name is not utf-8")
            continue
        if n.endswith("/") or not re.fullmatch(r"[A-Za-z0-9._@+=,/-]+", n) or sanitize_report(n) is None:
            note(n, "name or nested repository refused")
            continue
        try:
            st = os.lstat(os.path.join(WS, n))
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            note(n, "not a regular file")
        elif st.st_size > CAND_CAP:
            note(n, "oversize")
        else:
            cand.append(n)
    if cand:
        git(["add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul"], extra=extra, inp=b"\0".join(c.encode() for c in cand) + b"\0")
    gone = git(["ls-files", "-z", "--deleted"], extra=extra).stdout
    if gone.strip(b"\0"):
        git(["update-index", "--force-remove", "-z", "--stdin"], extra=extra, inp=gone)
    out = git(["diff", "--cached", "--binary", "--full-index", "--no-ext-diff", "--no-textconv", tip], extra=extra).stdout
    if len(out) > PATCH_CAP:
        note("uncommitted.patch", "exceeds the 4 MiB cap")
        return b""
    return out


def write_out(rel, data):
    path = os.path.join(OUT, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
    finally:
        os.close(fd)


def main():
    global GIT_EXE, ENV
    GIT_EXE = find_git()
    ENV = {"PATH": "%s:/usr/bin:/bin" % os.path.dirname(GIT_EXE), "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/false", "GIT_OPTIONAL_LOCKS": "0", "GIT_ATTR_NOSYSTEM": "1",
           "GIT_NO_REPLACE_OBJECTS": "1", "LC_ALL": "C"}
    if not plain(OUT, "dir") or os.listdir(OUT):
        raise Refusal("the output volume is not an empty plain directory")
    if not plain(os.path.join(WS, ".git"), "dir") or not plain(os.path.join(WS, ".git", "objects"), "dir"):
        raise Refusal(".git is not a plain directory (gitfile or symlink)")
    for n in ("base.sha", "declared.txt", "base.bundle"):
        if not plain(os.path.join(IN, n), "file"):
            raise Refusal("input %s is missing" % n)
    base = read_bytes(os.path.join(IN, "base.sha"), 200).decode("ascii", "replace").strip()
    declared = dict(l.split("=", 1) for l in read_bytes(os.path.join(IN, "declared.txt"), 4096).decode("ascii", "replace").splitlines() if "=" in l)
    fmt, depth = declared.get("object_format"), declared.get("depth")
    hexlen = {"sha1": 40, "sha256": 64}.get(fmt)
    if hexlen is None or not re.fullmatch(r"[0-9a-f]{%d}" % hexlen, base) or not (depth == "full" or (depth or "").isdigit()):
        raise Refusal("base.sha / declared.txt are not valid")
    repo = os.path.join(TMP, "h")
    os.mkdir(repo, 0o700)
    git(["init", "-q", "--template=", "--object-format=%s" % fmt, repo])
    if depth != "full":
        with open(os.path.join(repo, ".git", "shallow"), "w") as f:
            f.write(base + "\n")
    git(["fetch", "-q", "--no-tags", "--no-write-fetch-head", os.path.join(IN, "base.bundle"), "refs/wf/base:refs/wf/base"], cwd=repo)
    if git(["rev-parse", "--verify", "refs/wf/base^{commit}"], cwd=repo).stdout.decode().strip() != base:
        raise Refusal("the input bundle is not the authorized base")
    copy_objects(fmt, repo)
    tip = tip_from_text(hexlen)
    if git(["cat-file", "-e", tip + "^{commit}"], cwd=repo, ok=(0, 1, 128)).returncode:
        raise Refusal("tip commit object not in the worker object store (alternates-only or missing)")
    git(["update-ref", "refs/wf/tip", tip], cwd=repo)
    commits = 0
    if tip != base:
        if git(["merge-base", base, tip], cwd=repo, ok=(0, 1)).stdout.decode().strip() != base:
            raise Refusal("base is not an ancestor of tip")
        commits = int(git(["rev-list", "--count", tip, "^" + base], cwd=repo).stdout.decode().strip() or "0")
        if commits > COMMITS_MAX:
            raise Refusal("more than %d commits" % COMMITS_MAX)
        git(["rev-list", "--objects", tip, "^" + base], cwd=repo)
        git(["bundle", "create", "-q", os.path.join(OUT, "commits.bundle"), "refs/wf/tip", "^" + base], cwd=repo)
        if os.path.getsize(os.path.join(OUT, "commits.bundle")) > BUNDLE_CAP:
            os.unlink(os.path.join(OUT, "commits.bundle"))
            raise Refusal("the bundle exceeds the 8 MiB cap")
    write_out("uncommitted.patch", uncommitted(tip, hexlen))
    seen, kept = set(), 0
    for path in DECLARED[:64]:
        parts = sanitize_report(path)
        flat = path.replace("/", "_")
        if parts is None or flat in seen or len(flat) > 120:
            note(path, "report name refused")
            continue
        seen.add(flat)
        full = os.path.join(WS, path)
        if not plain(full, "file"):
            note(path, "not a plain regular file (missing, link, FIFO or link in a component)")
            continue
        try:
            data = read_bytes(full, REPORT_CAP)
        except (Refusal, OSError):
            note(path, "unreadable or over the 1 MiB cap")
            continue
        write_out("reports/" + flat, data)
        kept += 1
    if len(DECLARED) > 64:
        note("reports", "more than 64 declared")
    if REJECTED:
        write_out("rejected.txt", ("\n".join(REJECTED) + "\n").encode())
    lines = []
    for root, dirs, files in os.walk(OUT):
        for f in sorted(files):
            full = os.path.join(root, f)
            with open(full, "rb") as fh:
                lines.append("%s  %s\n" % (hashlib.sha256(fh.read()).hexdigest(), os.path.relpath(full, OUT)))
    write_out("MANIFEST.sha256", "".join(sorted(lines, key=lambda l: l.split("  ", 1)[1])).encode())
    sys.exit(0)


try:
    main()
except Refusal as e:
    refuse(str(e))
except SystemExit:
    raise
except BaseException as e:
    sys.stderr.write("handoff: internal error: %s\n" % type(e).__name__)
    sys.exit(INTERNAL)
"""


def helper_source():
    return HELPER_SOURCE


def report_flat(path):
    """The name a declared report gets under `out/reports/` (the helper's rule: `/` becomes `_`)."""
    return path.replace("/", "_")


def check_report_path(path):
    """A declared report path: a workspace-relative path of safe characters (the helper re-checks, and refuses what it cannot copy)."""
    if not isinstance(path, str) or not _REPORT.match(path) or path.startswith("/"):
        raise _fail("handoff_rejected", "bad_report_path", "a declared report path must be relative and use [A-Za-z0-9._@+=,/-]", path=str(path)[:80])
    if any(p in ("", ".", "..") for p in path.split("/")) or any(workspace._git_component(p) for p in path.split("/")):
        raise _fail("handoff_rejected", "bad_report_path", "a declared report path has an empty, '.', '..' or .git component", path=path[:80])
    if not _FLAT.match(report_flat(path)):
        raise _fail("handoff_rejected", "bad_report_path", "a declared report path is too long", path=path[:80])
    return path


# ── the required-output ledger (plan §9.3 item 5; AC-6.3, AC-10.10) ───────────────────────────────────
class Ledger:
    """The attempt's `handoff/` directory: `ledger.json` (required, collected, absent, cleaned) and `files/` (the collected outputs).
    Every update is a durable atomic replace; the directory chain is owner-only and descriptor-checked."""

    def __init__(self, attempt_dir, *, owners=None, allow_sticky=False):
        self.path = os.path.join(attempt_dir, "handoff")
        self._owners, self._sticky = owners, allow_sticky

    def _dir(self):
        return fs.open_dir_chain(self.path, create_missing=True, private_leaf=True, owners=self._owners, allow_sticky=self._sticky)

    def read(self):
        fd = self._dir()
        try:
            try:
                raw = fs.read_file_at(fd, "ledger.json", LEDGER_MAX, owners=self._owners)
            except WorkerError as e:
                if e.detail.get("reason") == "missing":
                    return {"required": [], "collected": {}, "absent": {}, "cleaned": False}
                raise
        finally:
            os.close(fd)
        try:
            rec = json.loads(raw.decode("utf-8"))
            if not (isinstance(rec, dict) and isinstance(rec.get("required"), list) and isinstance(rec.get("collected"), dict)
                    and isinstance(rec.get("absent"), dict)):
                raise ValueError("shape")
        except ValueError:
            raise _fail("fs_unsafe_path", "bad_ledger", "the handoff ledger is not readable") from None
        rec["cleaned"] = bool(rec.get("cleaned"))
        return rec

    def _write(self, rec):
        fd = self._dir()
        try:
            fs.write_file_durable(fd, "ledger.json", json.dumps(rec, sort_keys=True).encode())
        finally:
            os.close(fd)

    def declare_required(self, names):
        """Names (`commits.bundle`, `uncommitted.patch`, `reports/<flat>`) that must be collected or declared absent before cleanup."""
        rec = self.read()
        for n in names:
            if not isinstance(n, str) or not (n in ("commits.bundle", "uncommitted.patch") or (n.startswith("reports/") and _FLAT.match(n[8:]))):
                raise _fail("handoff_rejected", "bad_required_name", "not an output name: %r" % (n,))
            if n not in rec["required"]:
                rec["required"].append(n)
        self._write(rec)

    def record_collected(self, files):
        rec = self.read()
        rec["collected"].update(files)
        self._write(rec)

    def declare_absent(self, name, reason):
        """Explicitly give up a required output, with a reason (recorded; the only way to clean up without it)."""
        if not isinstance(reason, str) or not reason.strip():
            raise _fail("required_output_missing", "no_reason", "an absent output needs a reason")
        rec = self.read()
        if name not in rec["required"]:
            raise _fail("required_output_missing", "not_required", "%r is not a required output" % (name,))
        rec["absent"][name] = reason.strip()[:300]
        self._write(rec)

    def missing(self):
        rec = self.read()
        return [n for n in rec["required"] if n not in rec["collected"] and n not in rec["absent"]]

    def check_cleanup(self):
        """What cleanup calls before it destroys the volumes: refuses until every required output is collected or declared absent."""
        gone = self.missing()
        if gone:
            raise _fail("required_output_missing", "uncollected", "required outputs are neither collected nor declared absent: %s" % ", ".join(gone),
                        missing=gone)

    def mark_cleaned(self):
        rec = self.read()
        rec["cleaned"] = True
        self._write(rec)


# ── host collection ───────────────────────────────────────────────────────────────────────────────────
@dataclasses.dataclass
class Collected:
    """What a handoff yielded, on the owner-only host directory `dir`. `files` maps an output name to its sha256."""
    dir: str
    files: dict
    base_sha: str
    rejected: list
    reports: dict          # declared path -> output name

    def path(self, name):
        return os.path.join(self.dir, name)

    @property
    def bundle(self):
        return self.path("commits.bundle") if "commits.bundle" in self.files else None


def _open_parent(dest_fd, rel):
    parts = rel.split("/")
    fd = os.dup(dest_fd)
    try:
        for p in parts[:-1]:
            nfd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = nfd
        out, fd = fd, -1
        return out, parts[-1]
    finally:
        if fd >= 0:
            os.close(fd)


def read_collected(dest_fd, rel, cap, *, owners=None):
    """One collected file, read with `O_NOFOLLOW|O_NONBLOCK`, regular, owner-only, one link, at most `cap` bytes (`handoff_rejected`)."""
    try:
        pfd, name = _open_parent(dest_fd, rel)
    except OSError as e:
        raise _fail("handoff_rejected", "collect_path", "cannot reach %s: %s" % (rel, e.strerror)) from None
    try:
        return fs.read_file_at(pfd, name, cap, owners=owners)
    except WorkerError as e:
        if e.code == "fs_unsafe_path":
            raise _fail("handoff_rejected", "collect_" + str(e.detail.get("reason")), "cannot collect %s: %s" % (rel, e.message)) from None
        raise
    finally:
        os.close(pfd)


def _wipe(dir_fd):
    # a fresh open file description: listing the caller's descriptor can start at a stale directory offset (seen on Linux)
    fresh = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        names = os.listdir(fresh)
    finally:
        os.close(fresh)
    for name in names:
        try:
            st = os.lstat(name, dir_fd=dir_fd)
            if stat.S_ISDIR(st.st_mode):
                sub = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
                try:
                    _wipe(sub)
                finally:
                    os.close(sub)
                os.rmdir(name, dir_fd=dir_fd)
            else:
                os.unlink(name, dir_fd=dir_fd)
        except OSError:
            pass


def _cap_of(rel):
    return tarpolicy.handoff_file_cap(rel)


def _parse_manifest(raw):
    out = {}
    for line in raw.decode("ascii", "replace").splitlines():
        m = _MANIFEST_LINE.match(line)
        if not m or m.group(2) in out or m.group(2) == "MANIFEST.sha256":
            raise _fail("handoff_rejected", "bad_manifest", "MANIFEST.sha256 has a malformed or duplicate line")
        out[m.group(2)] = m.group(1)
    return out


def _check_names(rels):
    for rel in rels:
        if rel in _NAMES_FIXED:
            continue
        if rel.startswith("reports/") and "/" not in rel[8:] and _FLAT.match(rel[8:]):
            continue
        raise _fail("handoff_rejected", "unexpected_file", "the helper produced a file that is not part of the handoff contract", name=rel[:80])


def _verify_worker_gone(client, worker_id):
    try:
        client.container_inspect(worker_id)
    except dockerapi.DockerApiError as e:
        if e.status == 404:
            return
        raise
    raise _fail("termination_unverified", "worker_present", "the worker container still answers: it must be removed by id before the handoff",
                container=str(worker_id)[:80])


def collect(fence, ws, *, image, worker_id, reports=(), required=(), runtime_id=None, track=None, helper_timeout=1200, owners=None,
            allow_sticky=False, ledger=None):
    """Hand the worker's results back. `ws` is the `workspace.Workspace`, `image` the verified `images.VerifiedImage`, `worker_id` the id of the
    already-terminated worker container (it must be gone: `termination_unverified` otherwise), `reports` declared workspace-relative report
    paths, `required` names that must be collected: `commits.bundle`, `uncommitted.patch` or `reports/<flat>` (the ledger records them BEFORE the
    helper starts, so a failed or refused handoff leaves cleanup refusing). Returns `Collected`. Errors: `handoff_rejected` (anything the policy or
    the manifest refuses, or the helper refused), `required_output_missing`, `termination_unverified`, `backend_unavailable`."""
    reports = [check_report_path(p) for p in reports]
    if len(reports) > REPORTS_MAX or len(set(report_flat(p) for p in reports)) != len(reports):
        raise _fail("handoff_rejected", "bad_reports", "at most %d distinct declared reports" % REPORTS_MAX)
    required = list(required)
    ledger = ledger or Ledger(fence.path, owners=owners, allow_sticky=allow_sticky)
    state = ledger.read()
    if state["cleaned"]:
        raise _fail("handoff_rejected", "after_cleanup", "nothing is collected after a destructive cleanup")
    if state["collected"]:
        raise _fail("handoff_rejected", "already_collected", "this attempt's outputs were collected already")
    ledger.declare_required(required)
    _verify_worker_gone(fence.client, worker_id)
    nonce = secrets.token_hex(16)
    labels = {runtime.LABEL_RUN: fence.run_id, runtime.LABEL_ATTEMPT: fence.attempt_id, runtime.LABEL_NONCE: nonce, "wf.kind": "hand"}
    if runtime_id:
        labels[runtime.LABEL_RUNTIME] = runtime_id
    run = workspace._Run(fence, track, nonce, workspace.run8_of(fence.run_id), labels)
    shadow = tuple(image.volumes)
    binds = ["%s:/ws:ro" % ws.volumes["ws"]["name"], "%s:/in:ro" % ws.volumes["in"]["name"], "%s:/out" % ws.volumes["out"]["name"]]
    cmd = [workspace.PYTHON_IN_IMAGE, "-I", "-S", "-c", HELPER_SOURCE, "/ws", "/in", "/out", "/tmp", ""] + reports
    dir_fd = ledger._dir()
    try:
        try:
            os.mkdir("files", 0o700, dir_fd=dir_fd)
        except FileExistsError:
            pass
        files_fd = os.open("files", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    try:
        try:
            hid = run.container("hand", workspace.container_config(
                image.image_id, user="%d:%d" % (workspace.WORKER_UID, workspace.WORKER_GID), binds=binds, labels=labels, cmd=cmd, shadow=shadow))
            code = run.run_to_exit(hid, helper_timeout)
            if code not in (0, REFUSED_CODE):
                raise _fail("backend_unavailable", "helper_failed", "the handoff helper exited %d" % code, exit_code=code)
            extracted = tarpolicy.download(run.client, hid, OUT_MOUNT, files_fd, tarpolicy.HANDOFF_LIMITS, recorded=(OUT_MOUNT,))
            run.remove_container(hid)
            if code == REFUSED_CODE:
                why = ""
                if "REFUSED" in extracted:
                    why = read_collected(files_fd, "REFUSED", 1024, owners=owners).decode("ascii", "replace").strip()
                _wipe(files_fd)
                raise _fail("handoff_rejected", "helper_refused", "the handoff helper refused: %s" % why[:200], why=why[:300])
            return _finish(ledger, files_fd, extracted, ws, reports, required, owners)
        except BaseException as e:
            left = run.discard()
            if isinstance(e, WorkerError) and left:
                e.detail.setdefault("cleanup", {})["leftover"] = left
            if isinstance(e, WorkerError) and e.code == "handoff_rejected":
                _wipe(files_fd)
            raise
    finally:
        os.close(files_fd)


def _finish(ledger, files_fd, extracted, ws, reports, required, owners):
    _check_names(extracted)
    if "MANIFEST.sha256" not in extracted:
        raise _fail("handoff_rejected", "manifest_missing", "the handoff has no MANIFEST.sha256")
    listed = _parse_manifest(read_collected(files_fd, "MANIFEST.sha256", _cap_of("MANIFEST.sha256"), owners=owners))
    body = {k: v for k, v in extracted.items() if k != "MANIFEST.sha256"}
    if set(listed) != set(body):
        raise _fail("handoff_rejected", "manifest_mismatch", "MANIFEST.sha256 does not list exactly the collected files",
                    unlisted=sorted(set(body) - set(listed))[:5], absent=sorted(set(listed) - set(body))[:5])
    sums = {}
    for rel, meta in body.items():
        raw = read_collected(files_fd, rel, _cap_of(rel), owners=owners)         # O_NOFOLLOW|O_NONBLOCK, regular, owner-only, one link
        digest = hashlib.sha256(raw).hexdigest()
        if digest != listed[rel] or digest != meta["sha256"] or len(raw) != meta["size"]:
            raise _fail("handoff_rejected", "manifest_mismatch", "%s does not match the manifest" % rel[:80])
        sums[rel] = digest
    sums["MANIFEST.sha256"] = extracted["MANIFEST.sha256"]["sha256"]
    rejected = []
    if "rejected.txt" in sums:
        rejected = read_collected(files_fd, "rejected.txt", _cap_of("rejected.txt"), owners=owners).decode("utf-8", "replace").splitlines()[:200]
    base = ws.sha
    ledger.record_collected(sums)
    gone = [n for n in required if n not in sums]
    ledger_dir = ledger.path
    out = Collected(os.path.join(ledger_dir, "files"), sums, base, rejected, {p: "reports/" + report_flat(p) for p in reports})
    if gone:
        raise _fail("required_output_missing", "not_produced", "required outputs were not produced: %s" % ", ".join(gone), missing=gone,
                    rejected=rejected[:20])
    return out
