"""The store: open, info, doctor. State-changing operations arrive in later tasks, each as
one `db.write()` transaction that writes its rows and its journal events together.
"""
from __future__ import annotations

import json
import os
import sqlite3

from . import db, location, migrations
from .clock import SystemClock
from .errors import StoreError

_PLUGIN_JSON = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "..", ".claude-plugin", "plugin.json")


def plugin_version():
    """Best effort: the Codex layout has no .claude-plugin/, so this may be "unknown"."""
    try:
        with open(_PLUGIN_JSON, encoding="utf-8") as f:
            return str(json.load(f).get("version", "unknown"))
    except (OSError, ValueError):
        return "unknown"


def _meta(conn):
    return {k: v for k, v in conn.execute("SELECT key, value FROM meta")}


class Store:
    def __init__(self, conn, loc, clock, busy_timeout_ms, permissions):
        self._conn = conn
        self.location = loc
        self.clock = clock
        self.busy_timeout_ms = busy_timeout_ms
        self.permissions = permissions
        self.migrated = False
        self._meta = _meta(conn)

    # ── lifecycle ───────────────────────────────────────────────────────────────────
    @classmethod
    def open(cls, start_dir=None, *, clock=None, busy_timeout_ms=db.DEFAULT_BUSY_MS):
        """Runtime gate -> resolve -> prepare -> connect (settings verified) -> integrity ->
        migrate. Every failure is raised before any write and no other store is tried."""
        db.check_runtime()
        if not isinstance(busy_timeout_ms, int) or isinstance(busy_timeout_ms, bool) \
                or not db.BUSY_MIN_MS <= busy_timeout_ms <= db.BUSY_MAX_MS:
            raise ValueError("busy_timeout_ms must be an integer in %d..%d"
                             % (db.BUSY_MIN_MS, db.BUSY_MAX_MS))
        clock = clock or SystemClock()
        loc = location.resolve(start_dir)
        location.prepare(loc)
        conn = db.connect(loc.path, busy_timeout_ms)
        try:
            db.verify_integrity(conn)
            ctx = {"common_dir": loc.root if loc.store_kind == "git" else loc.directory,
                   "store_kind": loc.store_kind, "created_by": plugin_version(),
                   "now": clock.now()}
            migrated = migrations.ensure_schema(conn, ctx)
            store = cls(conn, loc, clock, busy_timeout_ms, location.permissions_report(loc))
        except BaseException:
            conn.close()
            raise
        store.migrated = migrated
        return store

    def close(self):
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ── transactions (internal; later tasks build their operations on these) ────────
    def _write(self):
        return db.write(self._conn)

    def _read(self):
        return db.read(self._conn)

    # ── reporting ───────────────────────────────────────────────────────────────────
    @property
    def worktree(self):
        return self.location.worktree

    @property
    def repository_id(self):
        return self._meta["repository_id"]

    def info(self):
        return {
            "path": self.location.path,
            "store_kind": self.location.store_kind,
            "repository_id": self.repository_id,
            "schema_version": migrations.user_version(self._conn),
            "settings": db.read_settings(self._conn),
            "permissions": location.permissions_report(self.location),
            "worktree": self.location.worktree,
            "common_dir": self._meta.get("common_dir"),
            "created_by": self._meta.get("created_by"),
        }

    def doctor(self):
        return _doctor_open(self)


def _check(name, ok, detail="", code=None):
    c = {"name": name, "ok": bool(ok), "detail": detail}
    if code:
        c["code"] = code
    return c


def _doctor_open(store):
    conn = store._conn
    checks = [_check("sqlite_runtime", True, "SQLite %s" % db.sqlite3.sqlite_version
                     if hasattr(db, "sqlite3") else "")]
    s = db.read_settings(conn)
    want = db._expected(store.busy_timeout_ms)
    bad = {k: s.get(k) for k in want if s.get(k) != want[k]}
    checks.append(_check("settings", not bad, "verified" if not bad else "mismatch: %r" % bad,
                         None if not bad else "settings_unverified"))
    try:
        db.verify_integrity(conn)
        checks.append(_check("integrity", True, "quick_check ok"))
    except StoreError as e:
        checks.append(_check("integrity", False, e.message, e.code))
    perms = location.permissions_report(store.location)
    checks.append(_check("permissions", perms["ok"],
                         "owner-only" if perms["ok"] else "group/other bits on: %s"
                         % ", ".join(p["path"] for p in perms["loose"]),
                         None if perms["ok"] else "permissions_loose"))
    checks.append(_check("schema", migrations.user_version(conn) == migrations.SCHEMA_VERSION,
                         "version %d" % migrations.user_version(conn)))
    moved = store._meta.get("store_kind") == "git" and \
        os.path.realpath(store._meta.get("common_dir", "")) != store.location.root
    checks.append(_check("location", not moved,
                         "repository moved since the store was created (id kept)" if moved
                         else store.location.path))
    return {"ok": all(c["ok"] for c in checks), "checks": checks, "info": store.info()}


def doctor(start_dir=None, *, busy_timeout_ms=db.DEFAULT_BUSY_MS):
    """Report on the store for `start_dir` without creating, migrating or writing anything.
    Never raises StoreError: every failure is a failed check carrying its code."""
    checks = []
    try:
        db.check_runtime()
        checks.append(_check("sqlite_runtime", True, "SQLite %s" % sqlite3.sqlite_version))
    except StoreError as e:
        return {"ok": False, "checks": [_check("sqlite_runtime", False, e.message, e.code)], "info": None}
    try:
        loc = location.resolve(start_dir)
    except StoreError as e:
        checks.append(_check("location", False, e.message, e.code))
        return {"ok": False, "checks": checks, "info": None}
    checks.append(_check("location", True, "%s store at %s" % (loc.store_kind, loc.path)))
    if not os.path.exists(loc.path):
        checks.append(_check("store", False, "no store yet (created on first open)", "store_absent"))
        return {"ok": False, "checks": checks, "info": {"path": loc.path, "store_kind": loc.store_kind}}
    perms = location.permissions_report(loc)
    checks.append(_check("permissions", perms["ok"],
                         "owner-only" if perms["ok"] else "group/other bits on: %s"
                         % ", ".join(p["path"] for p in perms["loose"]),
                         None if perms["ok"] else "permissions_loose"))
    try:
        conn = db.connect(loc.path, busy_timeout_ms)
    except StoreError as e:
        checks.append(_check("settings", False, e.message, e.code))
        return {"ok": False, "checks": checks, "info": {"path": loc.path, "store_kind": loc.store_kind}}
    try:
        checks.append(_check("settings", True, "verified"))
        try:
            db.verify_integrity(conn)
            checks.append(_check("integrity", True, "quick_check ok"))
            have = migrations.user_version(conn)
            if have > migrations.SCHEMA_VERSION:
                checks.append(_check("schema", False, "store is version %d, newer than this client (%d)"
                                     % (have, migrations.SCHEMA_VERSION), "schema_unsupported"))
            else:
                checks.append(_check("schema", have == migrations.SCHEMA_VERSION,
                                     "version %d" % have,
                                     None if have == migrations.SCHEMA_VERSION else "migration_pending"))
        except StoreError as e:
            checks.append(_check("integrity", False, e.message, e.code))
    finally:
        conn.close()
    return {"ok": all(c["ok"] for c in checks), "checks": checks,
            "info": {"path": loc.path, "store_kind": loc.store_kind}}
