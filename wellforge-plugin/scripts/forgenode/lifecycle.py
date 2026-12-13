"""Upgrade and rollback preconditions (plan §4 "Upgrade and rollback", review B6/B7, N12). Standard library only.

Never automatic: the CLI calls these, in this order, around the definition rewrite.
* `check_interpreter`: a release whose `python_version` differs from the installed one is refused
  (`schema_incompatible`, reason `interpreter_change`): WF-008A's `node.json` pins the interpreter path (B6).
* `sched_lock`: WF-009's `<state>/sched.lock`, taken with a NON-blocking `flock` (held: `not_quiescent`) and kept until
  the swap ends, so no scheduler can start an attempt between the check and the swap.
* `check_quiescent`: each WF-007 store opened READ-ONLY (`mode=ro` URI: never migrated, never written) and judged with
  WF-007's own predicates - every task and attempt `forgerun.lifecycle.is_terminal`, every obligation in
  `forgerun.lifecycle.OB_TERMINAL` (which holds `never_created` and `unused`), no `lease_active`. A SIGTERM mid-attempt is
  never how a node becomes quiescent (N12): this only observes.
* `check_schema`: the target release's `store_schema_version` must be >= every store's `user_version`. The first open by a
  newer release migrates forward irreversibly; that open is the point of no return and this same rule refuses a rollback
  past it (B7).
* `retained_releases`: at most two releases are kept (the current and the previous one).

The lock and the store reads belong to the service identity: `call_as_service` runs a function in a child dropped to it
(root never opens, and so never creates, a file under a service-owned path: B3), and `Quiescence` holds the lock in such a
child until the caller releases it.
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import sqlite3

from .errors import CODES, NodeError
from . import privdrop as PD

SCHED_LOCK = "sched.lock"
RUN_REPO = "repo.git"            # WF-009 R11: the run repository under the state directory
MAX_RELEASES = 2


def _not_quiescent(message, reason, **detail):
    detail["reason"] = reason
    return NodeError("not_quiescent", message,
                     "let running work finish (or resolve it with forge-run), stop the node service, then retry", detail)


def _incompatible(message, reason, **detail):
    detail["reason"] = reason
    return NodeError("schema_incompatible", message,
                     "install a release whose interpreter and store schema match this node (re-provisioning is the only "
                     "way to change the interpreter)", detail)


# ── interpreter and schema ──────────────────────────────────────────────────────────────────────────
def check_interpreter(installed_python_version, target_python_version):
    if installed_python_version != target_python_version:
        raise _incompatible("the release changes the interpreter (%s -> %s); node.json pins the interpreter path"
                            % (installed_python_version, target_python_version), "interpreter_change",
                            installed=installed_python_version, target=target_python_version)


def _version(v, what):
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise _incompatible("%s is not a schema version: %r" % (what, v), "bad_version")
    return v


def check_schema(target_version, store_user_version):
    """The target release can open a store only at or below its own schema version (B7)."""
    t, s = _version(target_version, "target"), _version(store_user_version, "store")
    if s > t:
        raise _incompatible("the store is at schema %d, the release supports %d: a store migrated forward is never "
                            "opened by an older release" % (s, t), "store_newer", store=s, target=t)


def _open_ro(path):
    """A read-only connection that never creates, migrates or checkpoints the store."""
    from urllib.parse import quote
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % quote(path), uri=True, isolation_level=None, timeout=5.0)
        conn.execute("PRAGMA query_only=ON")
        return conn
    except sqlite3.Error as e:
        raise _not_quiescent("store %s cannot be opened read-only: %s" % (path, e), "store_unreadable", store=path) from None


def store_user_version(path):
    conn = _open_ro(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.Error as e:
        raise _not_quiescent("store %s cannot be read: %s" % (path, e), "store_unreadable", store=path) from None
    finally:
        conn.close()


# ── quiescence ──────────────────────────────────────────────────────────────────────────────────────
def store_paths(state_dir, *, resolve=None):
    """The WF-007 store(s) under the state directory: WF-009's run repository, resolved by `forgerun.location` (the same
    rule every WF-007 client uses). No run repository: no store."""
    repo = os.path.join(state_dir, RUN_REPO)
    if not os.path.isdir(repo):
        return []
    if resolve is None:
        from forgerun import location
        resolve = location.resolve
    p = resolve(repo).path
    return [p] if os.path.lexists(p) else []


def _blocking(conn, now):
    from forgerun import lifecycle as LC
    out = {"tasks": [], "attempts": [], "leases": [], "obligations": []}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "tasks" in tables:
        cols = "task_id, state, lease_holder, lease_token, lease_expires_at"
        for tid, state, holder, token, exp in conn.execute("SELECT %s FROM tasks ORDER BY task_id" % cols):
            if not LC.is_terminal("task", state):
                out["tasks"].append(tid)
            if LC.lease_active({"state": state, "lease_holder": holder, "lease_token": token, "lease_expires_at": exp}, now):
                out["leases"].append(tid)
    if "attempts" in tables:
        for aid, state in conn.execute("SELECT attempt_id, state FROM attempts ORDER BY attempt_id"):
            if not LC.is_terminal("attempt", state):
                out["attempts"].append(aid)
    if "resource_obligations" in tables:
        for oid, state in conn.execute("SELECT obligation_id, state FROM resource_obligations ORDER BY obligation_id"):
            if state not in LC.OB_TERMINAL:
                out["obligations"].append(oid)
    return out


def check_quiescent(state_dir, *, store_paths, now=None, target_schema=None):
    """Refuse (`not_quiescent`) unless every store in `store_paths` is quiescent by WF-007's predicates; with
    `target_schema`, also `check_schema` against each store. Returns {path: user_version}. `now` is a WF-007 timestamp
    (default: the system clock in WF-007's format)."""
    if now is None:
        from forgerun.clock import SystemClock
        now = SystemClock().now()
    versions = {}
    for path in store_paths:
        conn = _open_ro(path)
        try:
            try:
                versions[path] = conn.execute("PRAGMA user_version").fetchone()[0]
                blocking = _blocking(conn, now)
            except sqlite3.Error as e:
                raise _not_quiescent("store %s cannot be read: %s" % (path, e), "store_unreadable", store=path) from None
        finally:
            conn.close()
        bad = {k: v for k, v in blocking.items() if v}
        if bad:
            first = sorted(bad)[0]
            raise _not_quiescent("store %s is not quiescent: %s" % (path, ", ".join("%d %s" % (len(v), k) for k, v in sorted(bad.items()))),
                                 "open_" + first, store=path, counts={k: len(v) for k, v in bad.items()},
                                 ids={k: v[:10] for k, v in bad.items()})
        if target_schema is not None:
            check_schema(target_schema, versions[path])
    return versions


class sched_lock:
    """`with sched_lock(state_dir):` - WF-009's scheduler lock, non-blocking. Runs as the service identity (it may
    create the lock file, owner-only, never following a symlink)."""

    def __init__(self, state_dir):
        self.path = os.path.join(state_dir, SCHED_LOCK)
        self.fd = None

    def __enter__(self):
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            os.close(fd)
            if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                raise _not_quiescent("the scheduler lock is held: a scheduler is running", "lock_held", lock=self.path) from None
            raise
        self.fd = fd
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)                    # closing the last descriptor releases the flock
            self.fd = None


# ── keep at most two releases ───────────────────────────────────────────────────────────────────────
def retained_releases(existing, current, previous=None):
    """(keep, remove): `current` and `previous` are kept, everything else in `existing` is removed."""
    keep = [r for r in (current, previous) if r]
    keep = list(dict.fromkeys(keep))[:MAX_RELEASES]
    return keep, sorted(r for r in existing if r not in keep)


# ── running as the service identity ─────────────────────────────────────────────────────────────────
def drop_to(uid, gid):
    """Root: the shared drop (forgenode.privdrop, A16: setgroups([]), setgid, setuid, then proven against the process
    credential). A failed proof raises `identity_conflict`; both callers are forked children that report it and exit,
    so nothing runs after it. Not root: only "dropping" to oneself is possible (unprivileged tests); anything else is
    `not_root`."""
    if os.geteuid() != 0:
        if (uid, gid) != (os.geteuid(), os.getegid()):
            raise NodeError("not_root", "only root can act as uid %d" % uid, "run as root")
        return
    why = PD.drop(PD.REAL, uid, gid)
    if why:
        reason, detail = why
        raise NodeError("identity_conflict", "the service-identity drop is not verified: %s" % reason,
                        "nothing ran as the service identity; see the detail", dict(detail, reason=reason))


def _child_result(r):
    chunks = []
    while True:
        b = os.read(r, 65536)
        if not b:
            break
        chunks.append(b)
        if sum(map(len, chunks)) > 1 << 20:
            break
    os.close(r)
    try:
        return json.loads(b"".join(chunks).decode("utf-8") or "null")
    except ValueError:
        return None


def _report(w, obj):
    try:
        os.write(w, json.dumps(obj).encode("utf-8")[:1 << 20])
    except OSError:
        pass


def _as_error(exc):
    code = getattr(exc, "code", None)
    if isinstance(exc, NodeError):
        return {"error": {"code": exc.code, "message": exc.message, "action": exc.action, "detail": exc.detail}}
    if code is not None:                                    # WorkerError / StoreError: kept as detail
        return {"error": {"code": "install_unsafe", "message": str(exc), "action": "", "detail": {"cause": code}}}
    return {"error": {"code": "install_unsafe", "message": "%s: %s" % (type(exc).__name__, exc), "action": "", "detail": {}}}


def child_status(status):
    """A waitpid status as safe metadata: the exit status, or the terminating signal."""
    if status is None:
        return None
    if os.WIFSIGNALED(status):
        return {"signal": os.WTERMSIG(status)}
    if os.WIFEXITED(status):
        return {"exit_status": os.WEXITSTATUS(status)}
    return {"wait_status": status}


def _raise(res, status=None):
    """The child's value, or its failure as a NodeError. `status` is its waitpid status (None while it still runs). A
    missing, empty or malformed result is a failure, and so is a non-zero exit after a value."""
    child = child_status(status)
    extra = {"child": child} if child is not None else {}
    if not isinstance(res, dict) or len(res) != 1 or not ("value" in res or "error" in res):
        raise NodeError("install_unsafe", "the service-identity child ended without a result", "see the service log",
                        dict(extra, result="missing" if res is None else "malformed"))
    if "error" in res:
        e = res["error"]
        if not (isinstance(e, dict) and isinstance(e.get("code"), str) and isinstance(e.get("message"), str)):
            raise NodeError("install_unsafe", "the service-identity child returned a malformed error", "see the service log",
                            dict(extra, result="malformed"))
        detail = dict(e["detail"]) if isinstance(e.get("detail"), dict) else {}
        detail.update(extra)
        code = e["code"]
        if code not in CODES:
            code, detail["cause"] = "install_unsafe", e["code"]
        raise NodeError(code, e["message"], e.get("action") if isinstance(e.get("action"), str) else "", detail)
    if child is not None and child != {"exit_status": 0}:
        raise NodeError("install_unsafe", "the service-identity child failed after reporting a result",
                        "see the service log", extra)
    return res["value"]


def call_as_service(uid, gid, fn, *, prepare=None):
    """fn() in a forked child dropped to (uid, gid); its JSON-able return value, or its NodeError re-raised here.
    `prepare()`, if given, runs in the child while still privileged, before the drop: it exercises what fn needs, so
    that nothing has to be loaded after the drop, when a root-only staging tree is unreachable (A16)."""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:                                            # pragma: no cover - child
        os.close(r)
        code = 70
        try:
            if prepare is not None:
                prepare()
            drop_to(uid, gid)
            _report(w, {"value": fn()})
            code = 0
        except BaseException as e:  # noqa: BLE001 - everything is reported, nothing escapes the child
            _report(w, _as_error(e))
            code = 1
        finally:
            os._exit(code)
    os.close(w)
    res = _child_result(r)
    _, status = os.waitpid(pid, 0)
    return _raise(res, status)


class Quiescence:
    """Hold `sched.lock` in a child dropped to the service identity, after it found every store quiescent (and, with
    `target_schema`, compatible). `release()` ends the child and with it the lock. Use as a context manager."""

    def __init__(self, uid, gid, state_dir, *, store_paths=None, target_schema=None, now=None):
        self.args = (uid, gid, state_dir, store_paths, target_schema, now)
        self.pid = self.ctl = None
        self.versions = self.status = None

    def __enter__(self):
        uid, gid, state_dir, paths, target, now = self.args
        r, w = os.pipe()
        cr, cw = os.pipe()                                   # parent -> child: EOF means "release"
        pid = os.fork()
        if pid == 0:                                        # pragma: no cover - child
            os.close(r)
            os.close(cw)
            code = 70
            try:
                drop_to(uid, gid)
                with sched_lock(state_dir):
                    sp = store_paths(state_dir) if paths is None else paths
                    v = check_quiescent(state_dir, store_paths=sp, now=now, target_schema=target)
                    _report(w, {"value": v})
                    os.close(w)
                    w = None
                    while os.read(cr, 1):
                        pass
                code = 0
            except BaseException as e:  # noqa: BLE001
                if w is not None:
                    _report(w, _as_error(e))
                code = 1
            finally:
                os._exit(code)
        os.close(w)
        os.close(cr)
        self.pid, self.ctl = pid, cw
        try:
            res = _child_result(r)
            if not (isinstance(res, dict) and set(res) == {"value"}):
                self.release()                              # the child is ending: collect its status for the error
            self.versions = _raise(res, self.status)
        except BaseException:
            self.release()
            raise
        return self

    def release(self):
        if self.ctl is not None:
            os.close(self.ctl)
            self.ctl = None
        if self.pid is not None:
            _, self.status = os.waitpid(self.pid, 0)
            self.pid = None

    def __exit__(self, *exc):
        self.release()
