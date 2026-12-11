"""The macOS privileged credential bootstrap (WF-008B specs/20261211-autonomous-deployment/plan.md §5.2, §6 step 0;
decisions A6, review B3/B4, N1/N2/N3).

`forge-node.py bootstrap` runs as root under launchd (`dev.wellforge.node.plist`), after the CLI's first stage. It reads
the declared slots from the System keychain, hands them to the service through a pipe written by a double-forked root
writer, drops to the service identity and execs the service. No root process outlives the payload write, and no file
is written: root never writes under a service-owned path (B3). The only output is one classified stderr line (launchd
sends it to the root-only bootstrap log), never a value.

Outcomes (plan §5.2, §6):
- refusal before the drop can be prepared (platform, not root, configuration, drop pre-check, interpreter): one line,
  exit 0 (B4: deterministic, a restart could only repeat it);
- transient retrieval failure (`security` `other` stderr class or timeout: securityd may not be ready early in a boot, N3):
  exit 75, launchd retries after its throttle;
- permanent retrieval failure (`not_found`, `interaction_not_allowed`, empty, oversized, not UTF-8): drop privileges and
  exec `service --refused credential_unavailable`, so the service identity writes `phase: refused` itself (B3);
- success: drop and exec `service --credentials-fd N`;
- a failed or unverifiable drop: one line, exit 0 (B4: the same configuration would fail the same way).

Every OS effect goes through a `seams` object (fork, the id calls, execve, closerange, the `security` spawn, the account
database). Production uses `RealSeams`; the suite passes a recording fake in-process. There is no flag, variable or
configuration key that changes this behaviour.

Imports are deliberately few (this runs as root): forgenode.{config, errors, layout, secrets} and the WF-008A modules
`config` loads.
"""
from __future__ import annotations

import errno
import grp
import os
import pwd
import sys

from . import config as CF
from . import secrets as S
from .errors import NodeError
from .layout import EXIT_INTERNAL, EXIT_STOPPED, EXIT_TRANSIENT, Layout

SECURITY_TIMEOUT = 10.0                   # per slot (plan §5.2 step 3)
WRITER_ALARM_S = 30                       # bounds the root writer B (plan §5.2 step 4)
ADMIN_GROUP = "admin"
_FD_FALLBACK_BOUND = 65536


class RealSeams:
    """The real OS. Every method is the plain call; nothing here decides anything."""
    root = ""
    platform = sys.platform

    @property
    def executable(self):
        return sys.executable

    realpath = staticmethod(os.path.realpath)
    geteuid = staticmethod(os.geteuid)
    getuid = staticmethod(os.getuid)
    getgid = staticmethod(os.getgid)
    getegid = staticmethod(os.getegid)
    getgroups = staticmethod(os.getgroups)
    setgroups = staticmethod(os.setgroups)
    setgid = staticmethod(os.setgid)
    setuid = staticmethod(os.setuid)
    getpwnam = staticmethod(pwd.getpwnam)
    getgrnam = staticmethod(grp.getgrnam)
    getgrgid = staticmethod(grp.getgrgid)
    pipe = staticmethod(os.pipe)
    set_inheritable = staticmethod(os.set_inheritable)
    fork = staticmethod(os.fork)
    waitpid = staticmethod(os.waitpid)
    write = staticmethod(os.write)
    close = staticmethod(os.close)
    dup2 = staticmethod(os.dup2)
    closerange = staticmethod(os.closerange)
    execve = staticmethod(os.execve)
    _exit = staticmethod(os._exit)

    @staticmethod
    def alarm(seconds):
        import signal
        signal.alarm(seconds)

    @staticmethod
    def load_config(path):
        return CF.load(path, owners=(0,))

    @staticmethod
    def run_security(argv, *, timeout):
        return S.run_bounded(argv, timeout=timeout, max_out=S.MAX_VALUE + 2)

    @staticmethod
    def open_devnull():
        return os.open("/dev/null", os.O_RDWR)

    @staticmethod
    def fd_bound():
        # macOS closerange needs a real upper bound: the soft RLIMIT_NOFILE (RLIM_INFINITY is not a usable number).
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        for v in (soft, hard):
            if v != resource.RLIM_INFINITY and 0 < v <= 1 << 20:
                return int(v)
        return _FD_FALLBACK_BOUND

    @staticmethod
    def stderr(text):
        try:
            os.write(2, text.encode("utf-8", "replace"))
        except OSError:
            pass


def _line(sx, outcome, code, reason, slot=None):
    """The one classified line per outcome. Slot names and closed reasons only."""
    sx.stderr("wellforge-node bootstrap: %s code=%s reason=%s%s\n"
              % (outcome, code, reason, "" if slot is None else " slot=%s" % slot))


def _stop(sx, code, reason, slot=None):
    _line(sx, "refused", code, reason, slot)
    return EXIT_STOPPED


def _parse(argv, lay):
    """[] or ["--config", <the layout's deployment.json>]. Nothing else is accepted: the config path is fixed."""
    argv = list(argv or ())
    return argv in ([], ["--config", lay.node_config])


def _precheck(sx, cfg):
    """None, or why dropping to the configured identity cannot work (B4: decided BEFORE any keychain read). The ids come
    from the account database and must equal the root-owned configuration's; never from service-owned state (B3)."""
    svc = cfg["service"]
    try:
        pw = sx.getpwnam(svc["user"])
    except KeyError:
        return "account_missing"
    if (pw.pw_uid, pw.pw_gid) != (svc["uid"], svc["gid"]):
        return "ids_mismatch"
    if 0 in (pw.pw_uid, pw.pw_gid):
        return "root_identity"
    try:
        sx.getgrgid(svc["gid"])
    except KeyError:
        return "group_missing"
    for gname in (ADMIN_GROUP, None):
        try:
            g = sx.getgrnam(gname) if gname else sx.getgrgid(0)
        except KeyError:
            continue
        if pw.pw_gid == g.gr_gid or svc["user"] in g.gr_mem:
            return "admin_identity"
    return None


def _interpreter(sx, lay):
    """The service runs on the same pinned interpreter as this bootstrap; it must be the layout's real file."""
    exe = sx.executable
    prefix = lay.install_root + "/python/"
    if not isinstance(exe, str) or not exe.startswith(prefix):
        return None
    version = exe[len(prefix):].split("/", 1)[0]
    try:
        want = lay.python(version)
    except ValueError:
        return None
    return exe if exe == want and sx.realpath(exe) == exe else None


def _retrieve(sx, names):
    """({name: value}, None) or (None, (kind, slot, reason)); kind is `transient` or `refused`."""
    values, total = {}, 0
    for name in names:
        r = sx.run_security(S.find_argv(name), timeout=SECURITY_TIMEOUT)
        if r.timed_out:
            return None, ("transient", name, "timeout")
        if r.overflow:
            return None, ("refused", name, "too_large")
        if r.returncode != 0:
            cls = "spawn_failed" if r.returncode is None else S.classify_security(r.returncode, r.stderr)
            return None, ("refused" if cls in S.PERMANENT else "transient", name, cls)
        raw = r.stdout[:-1] if r.stdout.endswith(b"\n") else r.stdout     # `security -w` ends the value with a newline
        try:
            values[name] = S.decode_value(raw, name)
        except NodeError as e:
            return None, ("refused", name, e.detail.get("reason", "invalid"))
        total += len(raw)
        if total > S.MAX_TOTAL:
            return None, ("refused", name, "too_large")
    return values, None


def _writer(sx, r, w, payload):
    """Grandchild B (root): close the inherited read end FIRST (so a dead reader gives EPIPE, N1), bound itself with an
    alarm, write the payload, close, exit. Never returns."""
    code = 1
    try:
        sx.close(r)
        sx.alarm(WRITER_ALARM_S)
        view = memoryview(payload)
        while view:
            view = view[sx.write(w, view):]
        sx.close(w)
        code = 0
    except BaseException:  # noqa: BLE001 - B's only outcome is its exit status; nothing may print
        pass
    sx._exit(code)


def _handoff(sx, payload):
    """The read end for the service, or None. A forks B and exits at once; the parent reaps A (no zombie); launchd adopts
    and reaps B. The parent's copy of the write end is closed before the drop."""
    r, w = sx.pipe()
    sx.set_inheritable(r, True)
    sx.set_inheritable(w, False)
    pid = sx.fork()
    if pid == 0:                                    # child A
        code = 1
        try:
            if sx.fork() == 0:                      # grandchild B
                _writer(sx, r, w, payload)
            code = 0
        except BaseException:  # noqa: BLE001
            pass
        sx._exit(code)
    _, status = sx.waitpid(pid, 0)
    sx.close(w)
    if status != 0:
        sx.close(r)
        return None
    return r


# On macOS (deployment target > 10.5) os.getgroups() is the account's DIRECTORY group access list (getgrouplist), not
# the kernel credential, and setgroups() does not change it: every local account is implicitly in `everyone` (12) and
# `localaccounts` (61). Those two are tolerated; any other membership (admin, a shared group) still refuses the drop.
# The observed list is a real-host outcome (plan §11 item 5).
DARWIN_IMPLICIT_GROUPS = frozenset({12, 61})


def _verify_drop(sx, uid, gid, implicit=None):
    if implicit is None:
        implicit = DARWIN_IMPLICIT_GROUPS if sys.platform == "darwin" else frozenset()
    if (sx.getuid(), sx.geteuid(), sx.getgid(), sx.getegid()) != (uid, uid, gid, gid):
        return "ids_after_drop"
    if not set(sx.getgroups()) <= {gid} | set(implicit):
        return "groups_after_drop"
    try:
        sx.setuid(0)
    except OSError as e:
        return None if e.errno == errno.EPERM else "setuid_root_errno"
    return "setuid_root_succeeded"


def _drop_and_exec(sx, uid, gid, argv, keep):
    """setgroups([]) -> setgid -> setuid, verified; stdin /dev/null; close all but 0, 1, 2 and `keep`; execve with {}."""
    try:
        sx.setgroups([])
        sx.setgid(gid)
        sx.setuid(uid)
    except OSError:
        return _stop(sx, "identity_conflict", "drop_failed")
    why = _verify_drop(sx, uid, gid)
    if why:
        return _stop(sx, "identity_conflict", why)
    null = sx.open_devnull()
    if null != 0:
        sx.dup2(null, 0)
        sx.close(null)
    bound = sx.fd_bound()
    if keep is None:
        sx.closerange(3, bound)
    else:
        sx.closerange(3, keep)
        sx.closerange(keep + 1, bound)
    try:
        sx.execve(argv[0], argv, {})
    except OSError:
        _line(sx, "internal", "install_unsafe", "exec_failed")
        return EXIT_INTERNAL
    return EXIT_INTERNAL                            # only a fake execve returns


def main(argv, *, seams=None):
    """The exit code (never returns after a successful exec)."""
    sx = seams if seams is not None else RealSeams()
    try:
        return _main(argv, sx)
    except Exception:  # noqa: BLE001 - an unexpected bug: no traceback (it could quote data), one line, restartable
        _line(sx, "internal", "install_unsafe", "unexpected")
        return EXIT_INTERNAL


def _main(argv, sx):
    if sx.platform != "darwin":
        return _stop(sx, "unsupported_platform", "not_macos")
    lay = Layout("darwin", root=sx.root)
    if sx.geteuid() != 0:
        return _stop(sx, "not_root", "euid")
    if not _parse(argv, lay):
        return _stop(sx, "config_invalid", "argv")
    try:
        cfg = sx.load_config(lay.node_config)
    except NodeError as e:
        return _stop(sx, e.code, e.detail.get("reason", "config"))
    if cfg["platform"] != "darwin":
        return _stop(sx, "config_invalid", "platform")
    why = _precheck(sx, cfg)
    if why:
        return _stop(sx, "identity_conflict", why)
    python = _interpreter(sx, lay)
    if python is None:
        return _stop(sx, "install_unsafe", "interpreter")
    uid, gid = cfg["service"]["uid"], cfg["service"]["gid"]
    service = [python, "-I", "-S", "-B", lay.entry_script(cfg["release_id"]), "service", "--config", lay.node_config]

    values, failure = _retrieve(sx, CF.slot_names(cfg))
    if failure is None:
        try:
            payload = S.encode_payload(values)
        except NodeError as e:
            failure = ("refused", None, e.detail.get("reason", "invalid"))
        values = None
    if failure is not None:
        kind, slot, reason = failure
        if kind == "transient":
            _line(sx, "transient", "credential_unavailable", reason, slot)
            return EXIT_TRANSIENT
        _line(sx, "refused", "credential_unavailable", reason, slot)
        return _drop_and_exec(sx, uid, gid, service + ["--refused", "credential_unavailable"], None)

    r = _handoff(sx, payload)
    payload = None
    if r is None:
        _line(sx, "transient", "credential_unavailable", "handoff_failed")
        return EXIT_TRANSIENT
    if r < 3:
        return _stop(sx, "install_unsafe", "payload_fd")
    _line(sx, "handoff", "ok", "slots=%s" % ",".join(CF.slot_names(cfg)) if CF.slot_names(cfg) else "no_slots")
    return _drop_and_exec(sx, uid, gid, service + ["--credentials-fd", str(r)], r)
