"""Ordered, forward-only, transactional migrations (AC-2.4) and schema v1.

`ensure_schema()`: a store already at SCHEMA_VERSION is not written. A newer store is
refused (`schema_unsupported`) with no write. An older one is migrated inside one
`BEGIN IMMEDIATE`, so two openers serialize on the write lock (the second sees the new
version and does nothing) and an interrupted migration rolls back entirely - SQLite DDL
and `user_version` are transactional.
"""
from __future__ import annotations

import sqlite3
import uuid

from . import hooks
from .db import map_error
from .errors import StoreError

_APPEND_ONLY = ("journal", "plans", "runtime_events")


def _append_only_triggers(table):
    return [
        "CREATE TRIGGER %s_no_update BEFORE UPDATE ON %s BEGIN "
        "SELECT RAISE(ABORT, 'append_only'); END" % (table, table),
        "CREATE TRIGGER %s_no_delete BEFORE DELETE ON %s BEGIN "
        "SELECT RAISE(ABORT, 'append_only'); END" % (table, table),
    ]


V1 = [
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE plans (
  plan_sha256 TEXT PRIMARY KEY, plan_schema TEXT NOT NULL, tier TEXT NOT NULL,
  content BLOB NOT NULL, provenance TEXT NOT NULL, stored_at TEXT NOT NULL)""",
    """CREATE TABLE runs (
  run_id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('native','historical')),
  feature TEXT NOT NULL, command TEXT NOT NULL,
  plan_sha256 TEXT REFERENCES plans(plan_sha256),
  state TEXT NOT NULL, state_reason TEXT, result TEXT,
  repository_id TEXT NOT NULL, worktree TEXT,
  created_at TEXT NOT NULL, closed_at TEXT,
  provenance TEXT)""",
    """CREATE TABLE tasks (
  task_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(run_id),
  ref TEXT NOT NULL, ref_kind TEXT NOT NULL CHECK (ref_kind IN ('step','task')),
  state TEXT NOT NULL, state_reason TEXT,
  fence_counter INTEGER NOT NULL DEFAULT 0,
  lease_holder TEXT, lease_token INTEGER, lease_worktree TEXT,
  lease_acquired_at TEXT, lease_expires_at TEXT,
  UNIQUE (run_id, ref))""",
    """CREATE TABLE attempts (
  attempt_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(task_id),
  seq INTEGER NOT NULL, fence_token INTEGER NOT NULL,
  state TEXT NOT NULL, state_reason TEXT, created_at TEXT NOT NULL, ended_at TEXT,
  UNIQUE (task_id, seq))""",
    """CREATE TABLE executions (
  execution_id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL UNIQUE REFERENCES attempts(attempt_id),
  session_id TEXT, harness_state TEXT,
  last_seq INTEGER NOT NULL DEFAULT -1, bound_at TEXT NOT NULL)""",
    """CREATE TABLE journal (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, type TEXT NOT NULL,
  run_id TEXT, task_id TEXT, attempt_id TEXT, request_id TEXT, data TEXT NOT NULL)""",
    """CREATE TABLE runtime_events (
  execution_id TEXT NOT NULL REFERENCES executions(execution_id), seq INTEGER NOT NULL,
  fingerprint TEXT NOT NULL, payload TEXT NOT NULL, journal_id INTEGER NOT NULL REFERENCES journal(id),
  PRIMARY KEY (execution_id, seq))""",
    """CREATE TABLE effects (
  effect_id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  kind TEXT NOT NULL, intent TEXT NOT NULL, verification TEXT NOT NULL, fingerprint TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('intended','done','not_done','unknown')),
  evidence TEXT, intended_at TEXT NOT NULL, resolved_at TEXT)""",
    """CREATE TABLE requests (
  request_id TEXT PRIMARY KEY, operation TEXT NOT NULL, fingerprint TEXT NOT NULL,
  result TEXT NOT NULL, journal_id INTEGER NOT NULL REFERENCES journal(id))""",
    # lookups the later tasks need on every call
    "CREATE INDEX journal_by_run ON journal (run_id, id)",
    "CREATE INDEX effects_by_attempt ON effects (attempt_id, state)",
    "CREATE INDEX tasks_by_run ON tasks (run_id)",
]
for _t in _APPEND_ONLY:
    V1 += _append_only_triggers(_t)
V1 += [
    # a native run is bound to a plan, and the binding (and the kind) never changes
    "CREATE TRIGGER runs_native_needs_plan BEFORE INSERT ON runs "
    "WHEN NEW.kind = 'native' AND NEW.plan_sha256 IS NULL BEGIN "
    "SELECT RAISE(ABORT, 'plan_required'); END",
    "CREATE TRIGGER runs_binding_immutable BEFORE UPDATE OF plan_sha256, kind ON runs "
    "WHEN OLD.plan_sha256 IS NOT NEW.plan_sha256 OR OLD.kind IS NOT NEW.kind BEGIN "
    "SELECT RAISE(ABORT, 'immutable'); END",
    # an imported historical run is a record, never state
    "CREATE TRIGGER runs_historical_no_update BEFORE UPDATE ON runs "
    "WHEN OLD.kind = 'historical' BEGIN SELECT RAISE(ABORT, 'historical_readonly'); END",
    "CREATE TRIGGER runs_historical_no_delete BEFORE DELETE ON runs "
    "WHEN OLD.kind = 'historical' BEGIN SELECT RAISE(ABORT, 'historical_readonly'); END",
    # a finished attempt is never rewritten or removed, and no attempt is ever deleted (AC-3.5):
    # the lifecycle table has no row out of these states, this is the same rule in the database
    "CREATE TRIGGER attempts_terminal_immutable BEFORE UPDATE ON attempts "
    "WHEN OLD.state IN ('succeeded','failed','cancelled','abandoned','lost') BEGIN "
    "SELECT RAISE(ABORT, 'terminal_immutable'); END",
    "CREATE TRIGGER attempts_no_delete BEFORE DELETE ON attempts BEGIN "
    "SELECT RAISE(ABORT, 'terminal_immutable'); END",
]


def _v1_meta(conn, ctx):
    rows = [
        ("repository_id", str(uuid.uuid4())),
        ("common_dir", ctx["common_dir"]),
        ("created_at", ctx["now"]),
        ("created_by", ctx["created_by"]),
        ("store_kind", ctx["store_kind"]),
    ]
    conn.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", rows)


# (version, [sql statement | callable(conn, ctx)]) — append only, never edit a shipped step.
MIGRATIONS = [(1, V1 + [_v1_meta])]
SCHEMA_VERSION = 1


def user_version(conn):
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _foreign_tables(conn):
    return [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]


def ensure_schema(conn, ctx):
    """Bring the store to SCHEMA_VERSION. Returns True when this call migrated."""
    try:
        have = user_version(conn)
        if have > SCHEMA_VERSION:
            raise _newer(have)
        if have == SCHEMA_VERSION:
            return False
        conn.execute("BEGIN IMMEDIATE")
        try:
            have = user_version(conn)  # the other opener may have migrated while we waited
            if have > SCHEMA_VERSION:
                raise _newer(have)
            if have == SCHEMA_VERSION:
                conn.execute("ROLLBACK")
                return False
            refuse_foreign(conn, have)
            for version, steps in MIGRATIONS:
                if version <= have:
                    continue
                for step in steps:
                    if callable(step):
                        step(conn, ctx)
                    else:
                        conn.execute(step)
                conn.execute("PRAGMA user_version = %d" % version)
            hooks.point("mid_migration")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return True
    except sqlite3.Error as exc:
        raise map_error(exc)


def refuse_foreign(conn, have=None):
    """`store_corrupted` for a database that has tables but `user_version` 0: it is not ours, and
    migrating would add our schema to someone else's file. Open and `doctor` both ask this."""
    if (user_version(conn) if have is None else have) == 0 and _foreign_tables(conn):
        raise StoreError("store_corrupted",
                         "the file is a database but not a run-state store (tables "
                         "present, user_version 0); refusing to add ours to it",
                         {"tables": _foreign_tables(conn)[:10]})


def _newer(have):
    return StoreError("schema_unsupported",
                      "the store is at schema version %d, newer than this client (%d); "
                      "upgrade the plugin - there is no automatic downgrade" % (have, SCHEMA_VERSION),
                      {"store_version": have, "client_version": SCHEMA_VERSION})
