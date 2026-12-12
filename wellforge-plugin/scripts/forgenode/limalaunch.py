"""The macOS Lima launch entry point (WF-008B decision A18): `forge-node.py lima-launch --config <deployment.json>`.

Why it exists: launchd's `UserName`/`GroupName` with `InitGroups=false` neither calls initgroups() nor setgroups(), so
the job's credential is never opted out of the directory resolver and carries the account's directory groups (observed
on the host: the Lima processes ran as 309:309 with kernel groups [12, 61, 100, 309, 701]). Only setgroups() installs a
credential that opts out (CRF_NOMEMBERD, see `forgenode.privdrop`). So the LaunchDaemon starts THIS entry point as
root, and it performs the shared A16 drop before Lima runs at all.

The whole job, in order (one process; no persistent root supervisor; nothing is forked):
  1. refuse unless macOS and euid 0; chdir("/"); refuse unless argv is exactly `--config <the layout's deployment.json>`;
  2. load the root-owned configuration; pre-check the service identity in the account database (same rules as the node
     bootstrap); require the running interpreter to be the layout's pinned one;
  3. read the root-owned release record of the configured release; take its Lima version; require `limactl` of that
     version to be a root-owned, not group/other-writable, single-link, non-setid regular executable under a root-owned
     chain (`check_exec`);
  4. `privdrop.drop` (prepare the group reading, setgroups([]) -> setgid -> setuid, verified: ids,
     kernel groups subset of {gid}, setuid(0) refused);
  5. AFTER the drop, as the service identity: stdin = /dev/null; open `<logs>/lima.log` (owner-only directory chain,
     O_NOFOLLOW, regular, one link, 0600, append) onto stdout and stderr, replacing launchd's root-only log
     descriptors; close every other descriptor;
  6. execve(limactl, [limactl, start, --foreground, --tty=false, wellforge-node], {LIMA_HOME, HOME, PATH}) - fixed.

What it never does: retrieve a credential, run a caller-chosen command, read service-owned state while privileged,
write anything as root, keep a root process. Nothing in argv, the environment or service-owned files changes steps 1-6.

Exit codes (launchd restarts non-zero only; services.py `KeepAlive={SuccessfulExit: false}`): every refusal is
deterministic, so it exits 0 after one line (B4: no restart loop); an exec failure with ENOMEM/EAGAIN/EINTR exits 70 - into the root-only launch log before the drop, and
into the same (still open) descriptor if the service log cannot be opened after it. An unexpected exception exits 70
(restart after the throttle). Once limactl runs, its own exit status drives launchd as before.
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import stat

from forgeworker import fs as FS                  # loaded as root: the service log is opened with it after the drop (A16)

from . import config as CF
from . import privdrop as PD
from . import rootjob as RJ
from . import scope as SC                         # A19: the platform scope table (forgeworker/support.py, alone)
from .errors import NodeError
from .layout import EXIT_INTERNAL, EXIT_STOPPED, LIMA_INSTANCE, Layout

MAX_RELEASE = 1 << 20
LIMA_PATH_TAIL = "/usr/bin:/bin:/usr/sbin:/sbin"
LIMA_LOG = "lima.log"


class Unsafe(Exception):
    """A launch input failed its check; `reason` is a closed word for the one log line."""

    def __init__(self, reason):
        Exception.__init__(self, reason)
        self.reason = reason


class RealSeams(RJ.RootSeams):
    """The real OS: rootjob's calls plus the release record, the executable check, chdir and the service log."""
    chdir = staticmethod(os.chdir)

    @staticmethod
    def read_release(path):
        return json.loads(CF.read_protected(path, owners=(0,), max_bytes=MAX_RELEASE).decode("utf-8"))

    @staticmethod
    def check_exec(path):
        """`path` is a root-owned regular executable: no symlink, one link, not group/other-writable, no setuid/setgid,
        every directory above it root-owned and not group/other-writable (WF-008A fs.open_dir_chain)."""
        parent, name = os.path.split(path)
        try:
            dfd = FS.open_dir_chain(parent, owners=(0,))
        except Exception:  # noqa: BLE001 - WorkerError(fs_unsafe_path) or OSError: one refusal
            raise Unsafe("limactl_chain") from None
        try:
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)
            except OSError:
                raise Unsafe("limactl_missing") from None
            try:
                st = os.fstat(fd)
            finally:
                os.close(fd)
        finally:
            os.close(dfd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022 or st.st_nlink != 1 \
                or st.st_mode & (stat.S_ISUID | stat.S_ISGID) or not st.st_mode & stat.S_IXUSR:
            raise Unsafe("limactl_unsafe")

    @staticmethod
    def open_service_log(logs_dir):
        """`<logs>/lima.log` for append, as the CURRENT (dropped) identity: the directory chain root- or self-owned and not
        group/other-writable, the logs directory owner-only, the file regular, one link, owner-only (WF-008A fs)."""
        dfd = FS.open_dir_chain(logs_dir, private_leaf=True)
        try:
            fd = FS.open_file_at(dfd, LIMA_LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        finally:
            os.close(dfd)
        try:                                     # fs opens O_NONBLOCK (no FIFO can block); Lima's stdout is blocking
            fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) & ~os.O_NONBLOCK)
        except OSError:
            os.close(fd)
            raise
        return fd


def _line(sx, outcome, code, reason):
    sx.stderr("wellforge-lima launch: %s code=%s reason=%s\n" % (outcome, code, reason))


def _stop(sx, code, reason):
    _line(sx, "refused", code, reason)
    return EXIT_STOPPED


def lima_command(lay, version):
    """(argv, env) for Lima: fixed; production paths of `lay` (never the caller's environment, N8)."""
    limactl = lay.limactl(version)
    return ([limactl, "start", "--foreground", "--tty=false", LIMA_INSTANCE],
            {"LIMA_HOME": lay.lima_home, "HOME": lay.home_dir, "PATH": lay.lima_dir(version) + "/bin:" + LIMA_PATH_TAIL})


def _lima_version(sx, lay, cfg):
    try:
        rec = sx.read_release(lay.release_dir(cfg["release_id"]) + "/release.json")
    except (NodeError, ValueError, UnicodeDecodeError):
        raise Unsafe("release_json") from None
    if not isinstance(rec, dict) or rec.get("platform") != "darwin":
        raise Unsafe("release_json")
    v = rec.get("lima_version")
    try:
        lay.lima_dir(v)
    except (ValueError, TypeError):
        raise Unsafe("lima_version") from None
    return v


def drop_and_exec(sx, uid, gid, argv, env, logs_dir):
    """The shared drop; then, as the service identity, stdin /dev/null, stdout/stderr onto the service log, every other
    descriptor closed, execve. Returns only on refusal (EXIT_STOPPED) or with a fake execve."""
    why = PD.drop(sx, uid, gid)                      # the one drop lifecycle and bootstrap use (A16)
    if why:
        return _stop(sx, "identity_conflict", why[0])
    null = sx.open_devnull()
    if null != 0:
        sx.dup2(null, 0)
        sx.close(null)
    try:
        log = sx.open_service_log(logs_dir)
    except Exception:  # noqa: BLE001 - WorkerError(fs_unsafe_path) or OSError: one closed refusal, never the path's text
        return _stop(sx, "install_unsafe", "service_log")
    if log <= 2:                                     # 0-2 were open (launchd's), so this cannot happen; refuse if it does
        return _stop(sx, "install_unsafe", "service_log_fd")
    for target in (1, 2):
        sx.dup2(log, target)
    sx.close(log)
    for target in (0, 1, 2):                         # exactly these three survive execve, whatever happened before
        sx.set_inheritable(target, True)
    sx.closerange(3, sx.fd_bound())
    try:
        sx.execve(argv[0], argv, env)
    except OSError as e:
        transient = e.errno in (errno.ENOMEM, errno.EAGAIN, errno.EINTR)
        _line(sx, "transient" if transient else "refused", "install_unsafe", "exec_failed")   # onto the service log
        return EXIT_INTERNAL if transient else EXIT_STOPPED
    return EXIT_STOPPED                              # only a fake execve returns


def main(argv, *, seams=None):
    """The exit code (never returns after a successful exec)."""
    sx = seams if seams is not None else RealSeams()
    try:
        return _main(argv, sx)
    except Exception:  # noqa: BLE001 - an unexpected bug: no traceback, one line, restartable
        _line(sx, "internal", "install_unsafe", "unexpected")
        return EXIT_INTERNAL


def _main(argv, sx):
    if sx.platform != "darwin":
        return _stop(sx, "unsupported_platform", "not_macos")
    why = SC.SUP.autonomous_refusal(sx.platform)       # A19: native macOS autonomous deployment is deferred
    if why is not None:
        return _stop(sx, "unsupported_platform", why["reason"])
    lay = Layout("darwin", root=sx.root)
    if sx.geteuid() != 0:
        return _stop(sx, "not_root", "euid")
    sx.chdir("/")                                   # never a service-owned working directory while privileged
    if list(argv or ()) != ["--config", lay.node_config]:
        return _stop(sx, "config_invalid", "argv")
    try:
        cfg = sx.load_config(lay.node_config)
    except NodeError as e:
        return _stop(sx, e.code, e.detail.get("reason", "config"))
    if cfg["platform"] != "darwin":
        return _stop(sx, "config_invalid", "platform")
    why = RJ.precheck(sx, cfg)
    if why:
        return _stop(sx, "identity_conflict", why)
    if RJ.interpreter(sx, lay) is None:
        return _stop(sx, "install_unsafe", "interpreter")
    try:
        version = _lima_version(sx, lay, cfg)
        argv_lima, env = lima_command(Layout("darwin"), version)
        sx.check_exec(lay.p(argv_lima[0]))
    except Unsafe as u:
        return _stop(sx, "install_unsafe", u.reason)
    _line(sx, "drop", "ok", "lima_version=%s" % version)
    return drop_and_exec(sx, cfg["service"]["uid"], cfg["service"]["gid"], argv_lima, env, lay.logs_dir)
