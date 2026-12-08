"""`doctor` (WF-008 T3; plan §5.3 second stage, §8.9 limits, AC-15.1, AC-16.1, AC-16.3). Standard library only;
`forgerun` is imported lazily. **Read-only**: nothing is created, migrated, written, spawned or executed - no git, no
inspected binary, no `Store.open` (which migrates). It answers with a list of checks; each failed check carries the
error code a negotiation would refuse with. It never raises.

Checks, in order: `node` (node.json loads, the binding layers match, §8.9), `invocation` (the trusted invocation
boundary, §5.1), `clock` (sleep-inclusive deadlines, §8.5), `closure` (§5.3 second stage), then the store through a plain
connection: `store` (SQLite runtime, file, integrity, schema version), `store_schema` (the v2 contract is *this* client's
- a development-only v2 database from before remediation r2 passes its own recorded contract, so Store.open would
treat it as upgraded; it is reported `schema_unsupported`, never modified or destroyed) and `store_rollback` (an
`ops.journal` naming an attempt or obligation the store lacks - a store restored from a backup while the runs root
remained - is `store_corrupted`; a rollback that includes the runs root is undetectable, stated), optionally
`untracked_containers` (running WellForge-labelled containers of a runtime that the store does not track) and
`obligations` (the non-terminal obligations, through `forgerun.obligations.list_obligations`).
"""
from __future__ import annotations

import contextlib
import os
import re
import sqlite3

from . import closure as closure_mod
from . import fence, fs, node as node_mod
from .errors import WorkerError

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_CONTRACT = []


class Finding(Exception):
    """A doctor-only outcome that is a report code of `forgerun doctor` (`store_absent`, `migration_pending`) rather than a
    `StoreError` code."""

    def __init__(self, code, message, detail=None):
        super().__init__("%s: %s" % (code, message))
        self.code, self.message, self.detail = code, message, detail or {}


def _check(name, ok, detail="", code=None, **extra):
    c = {"name": name, "ok": bool(ok), "detail": detail}
    if code:
        c["code"] = code
    c.update(extra)
    return c


def _failed(name, exc):
    code = getattr(exc, "code", None)
    extra = {}
    d = getattr(exc, "detail", None)
    if isinstance(d, dict):
        if isinstance(d.get("findings"), list):
            extra["findings"] = d["findings"]
        if d.get("reason"):
            extra["reason"] = d["reason"]
    if code is None:
        return _check(name, False, "%s: %s" % (type(exc).__name__, exc), "unverifiable", **extra)
    return _check(name, False, getattr(exc, "message", str(exc)), code, **extra)


def _guard(name, fn):
    try:
        return _check(name, True, fn() or "ok")
    except Exception as e:  # noqa: BLE001 - doctor never raises: everything is a failed check
        return _failed(name, e)


# ── the store, read-only ─────────────────────────────────────────────────────────────────

def store_check_runtime():
    from forgerun import db
    db.check_runtime()


def expected_contract():
    """The v2 schema contract of THIS client: the digest of a fresh in-memory v2 store."""
    if not _CONTRACT:
        from forgerun import migrations
        conn = sqlite3.connect(":memory:")
        try:
            for step in list(migrations.V1) + list(migrations.V2):
                if isinstance(step, str):
                    conn.execute(step)
            _CONTRACT.append(migrations.contract(conn))
        finally:
            conn.close()
    return _CONTRACT[0]


def _open_store(path):
    from forgerun import db
    from forgerun.errors import StoreError
    store_check_runtime()
    try:
        os.stat(path)
    except FileNotFoundError:
        raise Finding("store_absent", "no store at %s (it is created on the first open)" % path) from None
    except OSError as e:
        raise StoreError("store_inaccessible", "cannot reach %s: %s" % (path, e.strerror or e)) from None
    conn = db.connect(path)
    try:
        db.verify_integrity(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def check_store_schema(conn):
    """The store is at schema version 2 with exactly this client's v2 contract. Returns a detail string."""
    from forgerun import migrations
    from forgerun.errors import StoreError
    have = migrations.user_version(conn)
    if have != migrations.SCHEMA_VERSION:
        cls = StoreError if have > migrations.SCHEMA_VERSION else Finding
        raise cls("schema_unsupported" if have > migrations.SCHEMA_VERSION else "migration_pending",
                  "the store is at schema version %d; this client uses %d" % (have, migrations.SCHEMA_VERSION))
    migrations.verify_contract(conn)                           # altered/dropped guards: store_corrupted
    recorded = conn.execute("SELECT value FROM meta WHERE key = 'schema_contract'").fetchone()[0]
    if recorded != expected_contract():
        raise StoreError("schema_unsupported",
                         "the store carries an earlier development v2 contract (created before remediation r2): it is not "
                         "treated as upgraded and has been left untouched; recreate it - WF-007 schema v2 is unreleased and "
                         "there is no automatic migration", {"reason": "dev_schema_outdated", "recorded": recorded,
                                                              "expected": expected_contract()})
    return "schema version %d, contract current" % have


def _store_rows(conn):
    attempts = {r[0]: r[1] for r in conn.execute("SELECT a.attempt_id, t.run_id FROM attempts a JOIN tasks t ON t.task_id = a.task_id")}
    obl = list(conn.execute("SELECT obligation_id, name, nonce FROM resource_obligations"))
    return attempts, {o[0] for o in obl}, {(o[1], o[2]) for o in obl}


def check_store_rollback(conn, runs_root, *, owners=None, allow_sticky=False):
    """`store_corrupted` when an `ops.journal` under the runs root names an attempt (or the attempt of another run), an
    obligation (`adopted`) or a resource (`may_execute` name + nonce) the store lacks. An unreadable journal is never
    read as absent: its `WorkerError` propagates (it blocks)."""
    from forgerun.errors import StoreError
    if conn is None:
        attempts, obl_ids, obl_keys = {}, set(), set()
    else:
        attempts, obl_ids, obl_keys = _store_rows(conn)
    journals = 0
    problems = []
    try:
        rfd = fs.open_dir_chain(runs_root, owners=owners, allow_sticky=allow_sticky)
    except WorkerError as e:
        if e.detail.get("reason") == "missing":
            return "no runs root: no journals to compare"
        raise
    try:
        for run in sorted(os.listdir(rfd)):
            if not _ID.match(run):
                continue
            try:
                run_fd = os.open(run, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=rfd)
            except OSError:
                continue
            try:
                for att in sorted(os.listdir(run_fd)):
                    if not _ID.match(att):
                        continue
                    try:
                        afd = os.open(att, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=run_fd)
                    except OSError:
                        continue
                    try:
                        try:
                            data = fs.read_file_at(afd, "ops.journal", fence.MAX_JOURNAL, owners=owners, max_nlink=2)
                        except WorkerError as e:
                            if e.detail.get("reason") == "missing":
                                continue
                            raise
                    finally:
                        os.close(afd)
                    journals += 1
                    problems.extend(_journal_problems(run, att, fence.parse_journal(data), attempts, obl_ids, obl_keys))
            finally:
                os.close(run_fd)
    finally:
        os.close(rfd)
    if problems:
        raise StoreError("store_corrupted",
                         "the store lacks what the operation journals name (restored from a backup while the runs root "
                         "remained?): %s" % "; ".join(problems[:5]) + ("; ..." if len(problems) > 5 else ""),
                         {"problems": problems[:50], "journals": journals})
    return "%d journal(s) agree with the store" % journals


def _journal_problems(run, att, lines, attempts, obl_ids, obl_keys):
    out = []
    where = "%s/%s" % (run, att)
    if att not in attempts:
        out.append("%s: the store has no such attempt" % where)
        return out
    if attempts[att] != run:
        out.append("%s: the store's attempt belongs to run %s" % (where, attempts[att]))
        return out
    for ln in lines:
        ev = ln.get("ev")
        if ev == "adopted" and isinstance(ln.get("obligation"), str) and ln["obligation"] not in obl_ids:
            out.append("%s: adopted obligation %s is not in the store" % (where, ln["obligation"]))
        elif ev == "may_execute" and isinstance(ln.get("name"), str) and ln["name"] \
                and (ln["name"], ln.get("nonce")) not in obl_keys:
            out.append("%s: may_execute of %s (nonce %s) has no obligation in the store" % (where, ln["name"], ln.get("nonce")))
    return out


def untracked_running(client, rows, runtime_id):
    """`store_corrupted` when a RUNNING container labelled `wf.runtime=<runtime_id>` (ledger objects - the canary and
    the sentinel - excepted) is tracked by no obligation row (by object id, or by name and `wf.nonce`). The runtime is
    refused for new attempts while that holds; the container is never touched, let alone deleted."""
    from forgerun.errors import StoreError
    from .runtime import LABEL_NONCE, LABEL_ROLE, LABEL_RUNTIME, ROLE_CANARY, ROLE_SENTINEL
    conts = client.container_list(all=False, filters={"label": ["%s=%s" % (LABEL_RUNTIME, runtime_id)]})
    mine = [r for r in rows if r.get("runtime_id") == runtime_id]
    ids = {r["object_id"] for r in mine if r.get("object_id")}
    keys = {(r.get("name"), r.get("nonce")) for r in mine}
    stray = []
    for c in conts:
        labels = c.get("Labels") or {}
        if labels.get(LABEL_ROLE) in (ROLE_CANARY, ROLE_SENTINEL):
            continue
        names = [n.lstrip("/") for n in (c.get("Names") or [])]
        if c["Id"] in ids or any((n, labels.get(LABEL_NONCE)) in keys for n in names):
            continue
        stray.append({"id": c["Id"], "names": names})
    if stray:
        raise StoreError("store_corrupted", "running containers of runtime %s are tracked by no obligation: %s"
                         % (runtime_id, ", ".join(s["id"] for s in stray)), {"untracked": stray, "runtime_id": runtime_id})
    return None


class _ReadStore:
    """What `forgerun.obligations.list_obligations` needs (`_read()`), over a plain read-only connection."""

    def __init__(self, conn):
        self._conn = conn

    @contextlib.contextmanager
    def _read(self):
        from forgerun import db
        with db.read(self._conn) as c:
            yield c


# ── the report ───────────────────────────────────────────────────────────────────────────

def run(state_dir, *, runs_root=None, store_path=None, obligations=False, client=None, runtime_id=None, owners=None,
        allow_sticky=False, layers=None, accounts=None, console=None, policy=None, closure=None, euid=None,
        session="inspector", unattended=False, clock=None, paths=None, lima=None):
    """Run every check; returns `{"ok", "checks", "obligations"}`. `closure` overrides what the second stage inspects
    (`executable`, `prefixes`, `sys_paths`, `modules`, `flags`, `env`; default: this very process)."""
    checks, listing = [], None
    runs_root = runs_root or os.path.join(state_dir, "runs")
    holder = {}

    def load_node():
        holder["node"] = node_mod.load(state_dir, owners=owners, allow_sticky=allow_sticky)
        digest = holder["node"].check_binding(layers)
        return "node %s (%s), binding %s" % (holder["node"].uuid, holder["node"].profile, digest[:12])
    c = _guard("node", load_node)
    checks.append(c)
    node = holder.get("node")

    def need_node(name, fn):
        if node is None:
            return _check(name, False, "node.json is unavailable: nothing that depends on it can be established", "unverifiable")
        return _guard(name, fn)
    checks.append(need_node("invocation", lambda: node_mod.check_invocation(
        node, euid=euid, accounts=accounts, console=console, session=session, unattended=unattended) or "ok"))
    checks.append(_guard("clock", lambda: node_mod.check_clock(clock) or "sleep-inclusive"))

    def second_stage():
        pol = policy or closure_mod.Policy(owners=owners)
        chains = {"node_state_dir": state_dir, "runs_root": runs_root}
        if store_path:
            chains["store_dir"] = os.path.dirname(store_path)
        chains.update(paths or {})
        kw = dict(closure or {})
        findings = closure_mod.second_stage(pol, interpreter=node.interpreter, git=node.git, git_exec_path=node.git_exec_path,
                                            paths={k: v for k, v in chains.items() if os.path.lexists(v)}, lima=lima, **kw)
        closure_mod.require(findings)
        return "no planted writable component found (detection, not proof)"
    checks.append(need_node("closure", second_stage))

    conn = None
    try:
        store_ok = False
        store_absent = False
        try:
            conn = _open_store(store_path) if store_path else None
            if conn is None:
                raise _absent()
            checks.append(_check("store", True, "readable, integrity ok"))
            store_ok = True
        except Exception as e:  # noqa: BLE001
            checks.append(_failed("store", e))
            store_absent = getattr(e, "code", None) == "store_absent"
        if store_ok:
            checks.append(_guard("store_schema", lambda: check_store_schema(conn)))
        if store_ok or store_absent:
            checks.append(_guard("store_rollback", lambda: check_store_rollback(
                conn, runs_root, owners=owners, allow_sticky=allow_sticky)))
        if client is not None and runtime_id is not None:
            def untracked():
                rows = _tracked_rows(conn) if conn is not None else []
                untracked_running(client, rows, runtime_id)
                return "every running labelled container is tracked"
            checks.append(_guard("untracked_containers", untracked))
        if obligations:
            def listing_check():
                from forgerun import obligations as ob
                if conn is None:
                    raise _absent()
                holder["rows"] = ob.list_obligations(_ReadStore(conn))
                return "%d non-terminal obligation(s)" % len(holder["rows"])
            checks.append(_guard("obligations", listing_check))
            listing = holder.get("rows")
    finally:
        if conn is not None:
            conn.close()
    return {"ok": all(c["ok"] for c in checks), "checks": checks, "obligations": listing}


def _absent():
    return Finding("store_absent", "no store was given or found (it is created on the first open)")


def _tracked_rows(conn):
    cur = conn.execute("SELECT runtime_id, object_id, name, nonce FROM resource_obligations")
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur]
