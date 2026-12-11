"""The `host` backend: trusted development only, no isolation claim (WF-008 T12; plan.md §3, §4, §5.1, §5.5, §12 AC-1.3, AC-2.5, AC-4.6).

It launches the worker as a child of the control-plane process on the operator's own machine. It declares NO enforced property
(`enforced == frozenset()`): the worker reads every file and socket of the operator uid, and nothing here changes that. What it does is
build the environment explicitly (an allowlist plus the grants; nothing inherited), run the child in its own session and group with
stdin `/dev/null`, and terminate by the verified group signal of `procid`. It exists only on a trusted-development node, with
`trusted_host=True`, and never as a fallback for the container backend.

Termination (I6): the verified group kill, then the group is probed. Linux: the group being gone is the verification (a worker that
`setsid`s out of its group is undetected here and stated in the report; the controller's (pid, start time) pairs of `cancel.TreeWitness`
catch it). macOS: the remainder cannot be verified, so the report is NOT verified and blocks release (plan §3 guarantee matrix).

Obligation (T13a, plan §7.1, §8.4): `launch` reports `track("intend", "host_process_group", name, None)` BEFORE the leader starts (an
exception there aborts the launch: no process without its obligation) and `track("created", ..., identity)` after it (pid, start time,
boot session). If recording the start fails the group is killed and the launch fails: a worker nobody recorded is not left running.

Harness config directory (WF-009 amendment A2, specs/20261211-headless-runner plan §9): a `LaunchSpec.harness_config` of
`(CLAUDE_CONFIG_DIR | CODEX_HOME, path)` is delivered as that one extra variable, after `check_harness_config` proves the path an
existing, non-symlink directory owned by the euid, mode exactly 0700, strictly inside the caller's `harness_config_root` (itself an
owner-only directory), and neither equal to nor inside the operator's real `~/.claude` or `~/.codex` (the real home comes from the
password database for the euid, never from `$HOME`). Every failure refuses before any side effect. The names stay reserved as grants.

Standard library only.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import pwd
import secrets
import signal
import stat
import subprocess
import sys

from .. import fs, procid
from ..errors import WorkerError
from . import base

HOST_PATH = "/usr/local/bin:/usr/bin:/bin"
WORKER_LABEL = "trusted_development"
HOST_KIND = "host_process_group"
GRACE_S = 10


@dataclasses.dataclass(frozen=True)
class HostIdentity:
    """What the WF-007 store records for a host attempt where a container attempt records its Docker runtime (`attempt_bindings.runtime_id`;
    `resource_obligations.runtime_id`, `daemon_id`, `endpoint`: NOT NULL columns of the approved schema, plan §7.1). The host has no runtime,
    no daemon and no endpoint (plan §4: runtime registration n/a); this node-local marker fills the columns and nothing else. It cannot name
    a registered runtime (`runtime._ID` forbids the colon), so a host attempt can never be mistaken for, or reconciled as, a container one."""
    runtime_id: str = "host:local"
    daemon_id: str = "host:none"
    endpoint: str = "host:"


HOST_IDENTITY = HostIdentity()


@dataclasses.dataclass(frozen=True)
class HostWorkspace:
    """Issued by `HostBackend.issue_workspace`: a verified, owner-controlled directory the worker runs in."""
    token: str
    path: str


@dataclasses.dataclass(frozen=True)
class HostHandle(base.WorkerHandle):
    pid: int


class _Proc:
    def __init__(self, popen, identity, directory, output, workspace):
        self.popen, self.identity, self.dir, self.output, self.workspace = popen, identity, directory, output, workspace


class HostBackend(base.ExecutionBackend):
    name = "host"

    def __init__(self, *, run_id, attempt_id, scratch_root, trusted_host=False, profile=None, lease_budget=None, euid=None, track=None, platform=None,
                 harness_config_root=None, home_of=None, **fs_kw):
        super().__init__()
        if trusted_host is not True:
            raise WorkerError("host_not_trusted", "the host backend needs trusted_host=True", {})
        if profile != WORKER_LABEL:
            raise WorkerError("capability_unavailable", "the host backend exists only on trusted-development nodes",
                              {"reason": "host_on_autonomous", "profile": profile})
        if (os.geteuid() if euid is None else euid) == 0:
            raise WorkerError("identity_mismatch", "the host backend refuses to run as root", {"reason": "root"})
        self.run_id, self.attempt_id, self.label = run_id, attempt_id, WORKER_LABEL
        self._fs = dict(fs_kw)
        os.close(fs.open_dir_chain(scratch_root, private_leaf=True, **self._fs))
        self.scratch_root = scratch_root
        self._budget = lease_budget
        self.track = track or (lambda *a: None)
        self._platform = sys.platform if platform is None else platform      # a test models another platform's verification (T13a)
        self._euid = os.geteuid() if euid is None else euid
        self._hc_root = harness_config_root
        self._home_of = home_of                   # tests only: euid -> real home (default: the password database)
        self.harness_config = None                # (name, resolved path) of the last launch that carried one (A2): journaled by the caller
        self._workspaces = {}
        self._procs = {}

    # ── workspaces ───────────────────────────────────────────────────────────────────────────
    def issue_workspace(self, path):
        """A `HostWorkspace` for an existing directory owned by this uid (and root's chain), not group/other-writable."""
        if path == "/":
            raise WorkerError("fs_unsafe_path", "the root directory is not a workspace", {"reason": "workspace_root"})
        os.close(fs.open_dir_chain(path, **self._fs))
        ws = HostWorkspace(secrets.token_hex(16), path)
        self._workspaces[ws.token] = ws
        return ws

    def _workspace(self, ws):
        if not isinstance(ws, HostWorkspace) or self._workspaces.get(ws.token) != ws:
            raise WorkerError("ownership_mismatch", "this backend did not issue that workspace", {"reason": "foreign_workspace"})
        return ws

    def _workdir(self, ws, rel):
        top = os.path.realpath(ws.path)
        target = os.path.realpath(os.path.join(top, rel))
        if target != top and not target.startswith(top + os.sep):
            raise WorkerError("fs_unsafe_path", "the workdir resolves outside the workspace", {"reason": "workdir_escape"})
        if not os.path.isdir(target):
            raise WorkerError("fs_unsafe_path", "the workdir does not exist", {"reason": "workdir_missing"})
        return target

    # ── contract ─────────────────────────────────────────────────────────────────────────────
    def live(self):
        return [self._issued[t] for t, p in self._procs.items() if p.popen.poll() is None]

    def launch(self, spec, workspace, grants, policy_name, limits=None):
        if policy_name != "unrestricted":
            raise WorkerError("network_policy_unsupported", "the host backend accepts only `unrestricted`", {"policy": policy_name})
        ws = self._workspace(workspace)
        budget = self._budget() if callable(self._budget) else self._budget
        base.check_launch(spec, grants, budget, limits)
        hc = None
        if spec.harness_config is not None:
            hc = (spec.harness_config[0], check_harness_config(spec.harness_config[1], self._hc_root, euid=self._euid, home_of=self._home_of))
        for t, p in self._procs.items():
            if p.workspace == ws.token and p.popen.poll() is None:
                raise WorkerError("capability_unavailable", "this workspace already has an active worker", {"reason": "workspace_busy"})
        cwd = self._workdir(ws, spec.workdir)
        token = secrets.token_hex(16)
        directory = os.path.join(self.scratch_root, "wrk-" + token[:16])
        fd = fs.open_dir_chain(directory, create_missing=True, private_leaf=True, **self._fs)
        os.close(fd)
        home, tmp = os.path.join(directory, "home"), os.path.join(directory, "tmp")
        for d in (home, tmp):
            os.close(fs.open_dir_chain(d, create_missing=True, private_leaf=True, **self._fs))
        env = {"PATH": HOST_PATH, "LANG": "C.UTF-8", "TZ": "UTC", "HOME": home, "TMPDIR": tmp}
        if grants is not None and grants.names:
            # the values leave the Prepared only here, into the child's environment (the host backend's delivery, plan §3 "env vars only")
            env.update(json.loads(grants._payload().decode("ascii")))
        if hc is not None:
            env[hc[0]] = hc[1]                  # A2: set after the grants; a grant can never carry these names (RESERVED_EXACT)
        self.harness_config = hc
        out = os.path.join(directory, "output.log")
        name = "wf-wrk-%s-%s" % (hashlib.sha256(self.run_id.encode()).hexdigest()[:8], token)
        self.track("intend", HOST_KIND, name, None)              # the obligation exists before the leader can (plan §7.6)
        ofd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            popen = subprocess.Popen(list(spec.argv), cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=ofd, stderr=subprocess.STDOUT,
                                     close_fds=True, start_new_session=True)
        finally:
            os.close(ofd)
        try:
            ident = procid.identity_of(popen.pid)
        except Exception:
            _kill_quietly(popen)
            raise
        try:
            self.track("created", HOST_KIND, name, ident)
        except BaseException:
            _kill_quietly(popen)
            raise
        handle = HostHandle(backend=self.name, token=token, run=self.run_id, attempt=self.attempt_id, label=self.label, pid=popen.pid)
        self._issued[token] = handle
        self._procs[token] = _Proc(popen, ident, directory, out, ws.token)
        return handle

    def _rec(self, handle):
        return self._procs[self._own(handle).token]

    def identity(self, handle):
        """The recorded `ProcessIdentity` of the worker's leader (pid, start time, boot session; its own group)."""
        return self._rec(handle).identity

    def output_path(self, handle):
        return self._rec(handle).output

    def wait(self, handle, timeout_s):
        rec = self._rec(handle)
        try:
            rc = rec.popen.wait(timeout_s)
        except subprocess.TimeoutExpired:
            raise WorkerError("timeout", "the worker is still running after %s s" % timeout_s, {}) from None
        return base.ExitInfo(exit_code=rc if rc >= 0 else 128 - rc, signaled=rc < 0)

    def inspect(self, handle):
        rec = self._rec(handle)
        rc = rec.popen.poll()
        if rc is None:
            return base.WorkerState("running", detail={"pid": rec.popen.pid})
        return base.WorkerState("exited", exit_code=rc if rc >= 0 else 128 - rc)

    def cancel(self, handle, sig=signal.SIGKILL):
        rec = self._rec(handle)
        already = rec.popen.poll() is not None
        detail = {"already_exited": already}
        if not already:
            res = procid.signal_group_verified(rec.identity, sig)
            detail["signal"] = {"sent": res.sent, "reason": res.reason}
            try:
                rec.popen.wait(GRACE_S)
            except subprocess.TimeoutExpired:
                return base.CancelReport(False, "termination_unverified", dict(detail, reason="leader_still_running"))
        gone = _group_gone(rec.popen.pid)
        detail["group_gone"] = gone
        if not gone:
            return base.CancelReport(False, "termination_unverified", dict(detail, reason="remainder_alive"))
        if self._platform == "darwin":
            return base.CancelReport(False, "termination_unverified", dict(detail, reason="remainder_unverified"))
        return base.CancelReport(True, None, dict(detail, caveat="setsid_escape_undetected"))


def _hc_refuse(reason, message, **detail):
    return WorkerError("fs_unsafe_path", message, dict(detail, reason=reason))


def _inside(path, top):
    return path == top or path.startswith(top.rstrip("/") + "/")


def check_harness_config(path, root, *, euid, home_of=None):
    """A2: the harness config directory, or a refusal (`fs_unsafe_path`, reason `harness_config_*`; no root configured is
    `capability_unavailable`). Returns the resolved path the child gets. Checks: absolute; lstat says a directory, not a symlink;
    owned by `euid`; mode exactly 0700; the root is an owner-only directory (lstat, not a symlink, owned by `euid`, no group or
    other bits) and the path lies strictly inside it; the path is neither `<real home>/.claude` nor `<real home>/.codex` nor
    inside either (real home: `pwd.getpwuid(euid)`, never `$HOME`; an unknown euid refuses)."""
    if root is None:
        raise WorkerError("capability_unavailable", "a harness config directory needs the request's harness_config_root",
                          {"reason": "harness_config_root_unset"})
    if not isinstance(path, str) or not os.path.isabs(path):
        raise _hc_refuse("harness_config_relative", "the harness config path is not absolute")
    try:
        st = os.lstat(path)
    except OSError:
        raise _hc_refuse("harness_config_missing", "the harness config directory does not exist", path=path) from None
    if stat.S_ISLNK(st.st_mode):
        raise _hc_refuse("harness_config_symlink", "the harness config directory is a symlink", path=path)
    if not stat.S_ISDIR(st.st_mode):
        raise _hc_refuse("harness_config_not_dir", "the harness config path is not a directory", path=path)
    if st.st_uid != euid:
        raise _hc_refuse("harness_config_owner", "the harness config directory is not owned by the euid", path=path, uid=st.st_uid)
    if stat.S_IMODE(st.st_mode) != 0o700:
        raise _hc_refuse("harness_config_mode", "the harness config directory's mode is not exactly 0700", path=path,
                         mode=oct(stat.S_IMODE(st.st_mode)))
    if not isinstance(root, str) or not os.path.isabs(root):
        raise _hc_refuse("harness_config_root_unsafe", "the harness config root is not absolute")
    try:
        rst = os.lstat(root)
    except OSError:
        raise _hc_refuse("harness_config_root_unsafe", "the harness config root does not exist", root=root) from None
    if (stat.S_ISLNK(rst.st_mode) or not stat.S_ISDIR(rst.st_mode) or rst.st_uid != euid or rst.st_mode & 0o077):
        raise _hc_refuse("harness_config_root_unsafe", "the harness config root is not an owner-only directory of the euid", root=root)
    real, real_root = os.path.realpath(path), os.path.realpath(root)
    if real == real_root or not _inside(real, real_root) or not (path != root and _inside(os.path.normpath(path), os.path.normpath(root))):
        raise _hc_refuse("harness_config_outside_root", "the harness config directory is not inside the harness config root", path=path, root=root)
    try:
        home = home_of(euid) if home_of is not None else pwd.getpwuid(euid).pw_dir
    except (KeyError, OSError):
        raise _hc_refuse("harness_config_home_unknown", "the euid's real home cannot be established") from None
    if not isinstance(home, str) or not os.path.isabs(home):
        raise _hc_refuse("harness_config_home_unknown", "the euid's real home cannot be established")
    for sub in (".claude", ".codex"):
        for top in {os.path.join(home, sub), os.path.join(os.path.realpath(home), sub), os.path.realpath(os.path.join(home, sub))}:
            if _inside(real, top) or _inside(os.path.normpath(path), top):
                raise _hc_refuse("harness_config_operator_home", "the harness config directory is the operator's own ~/%s or inside it" % sub,
                                 path=path)
    return real


def _group_gone(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _kill_quietly(popen):
    try:
        os.killpg(popen.pid, signal.SIGKILL)
    except OSError:
        pass
    popen.wait()
