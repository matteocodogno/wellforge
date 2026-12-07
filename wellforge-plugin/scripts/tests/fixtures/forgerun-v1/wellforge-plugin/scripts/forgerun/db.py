"""Connections: runtime gate, pragmas applied and read back, explicit transactions.

`check_runtime()` runs before anything touches the filesystem (AC-2.12). `connect()` applies
and verifies the durability settings on every connection (AC-2.9). Writes use
`BEGIN IMMEDIATE` so busy handling happens at BEGIN, never mid-transaction; reads use
`BEGIN`, a WAL snapshot.
"""
from __future__ import annotations

import contextlib
import sqlite3
import sys
import time

from .errors import StoreError

# The first SQLite release fixing the WAL-reset corruption bug (3.7.0 - 3.51.2 affected).
MIN_SQLITE = (3, 51, 3)
# Reviewed, verified backports of that fix: exact (major, minor, patch) tuples. Empty in WF-007.
VERIFIED_BACKPORTS = frozenset()

BUSY_MIN_MS, BUSY_MAX_MS = 100, 60000
DEFAULT_BUSY_MS = 5000

_CORRUPT_MARKERS = ("not a database", "malformed", "file is encrypted", "disk image")


def check_runtime():
    """Refuse a linked SQLite older than 3.51.3. Reads the library linked into the running
    Python (sqlite3.sqlite_version_info), not the `sqlite3` executable."""
    ver = tuple(sqlite3.sqlite_version_info)
    if ver >= MIN_SQLITE or ver in VERIFIED_BACKPORTS:
        return None
    raise StoreError(
        "sqlite_unsupported",
        "the SQLite linked into this Python is %s; run state needs %s or later (WAL-reset "
        "corruption fix). Use a Python that links a newer SQLite, e.g. a uv/mise-managed "
        "3.12+ (https://sqlite.org/releaselog/3_51_3.html)"
        % (sqlite3.sqlite_version, ".".join(str(n) for n in MIN_SQLITE)),
        {"sqlite_version": sqlite3.sqlite_version, "python": sys.version.split()[0],
         "required": ".".join(str(n) for n in MIN_SQLITE)})


def map_error(exc, what="store"):
    """sqlite3 exception -> StoreError. Corruption and "cannot open" are distinct codes."""
    text = str(exc)
    low = text.lower()
    if isinstance(exc, sqlite3.OperationalError) and ("locked" in low or "busy" in low):
        return StoreError("busy", "the %s is busy: %s" % (what, text))
    if any(m in low for m in _CORRUPT_MARKERS):
        return StoreError("store_corrupted", "the %s is not a usable database: %s" % (what, text))
    return StoreError("store_inaccessible", "cannot open the %s: %s" % (what, text))


def _expected(busy_ms):
    exp = {"journal_mode": "wal", "synchronous": 2, "foreign_keys": 1, "busy_timeout": busy_ms}
    if sys.platform == "darwin":
        # fsync() on macOS does not flush the drive cache; FULL needs F_FULLFSYNC to mean on
        # macOS what it means on Linux (ADR "Durability").
        exp["fullfsync"] = 1
        exp["checkpoint_fullfsync"] = 1
    return exp


def _read_pragma(conn, name):
    row = conn.execute("PRAGMA %s" % name).fetchone()
    value = row[0] if row else None
    return value.lower() if isinstance(value, str) else value


def read_settings(conn):
    return {name: _read_pragma(conn, name) for name in _expected(0)}


def _enter_wal(conn, busy_timeout_ms):
    """Switch to WAL. Unlike ordinary statements, the switch away from the rollback journal
    fails at once with SQLITE_BUSY while another connection holds the file (two openers of a
    brand-new store), without consulting the busy handler - so wait here, bounded by the same
    busy timeout. Already-WAL stores take the first branch and never wait."""
    deadline = time.monotonic() + busy_timeout_ms / 1000.0
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            if ("locked" not in str(exc).lower() and "busy" not in str(exc).lower()) \
                    or time.monotonic() >= deadline:
                raise
            time.sleep(0.005)  # lock-retry backoff, not time logic: lease time is the Clock's


def connect(path, busy_timeout_ms=DEFAULT_BUSY_MS):
    if not isinstance(busy_timeout_ms, int) or isinstance(busy_timeout_ms, bool) \
            or not BUSY_MIN_MS <= busy_timeout_ms <= BUSY_MAX_MS:
        raise ValueError("busy_timeout_ms must be an integer in %d..%d" % (BUSY_MIN_MS, BUSY_MAX_MS))
    conn = None
    try:
        conn = sqlite3.connect(path, isolation_level=None, timeout=busy_timeout_ms / 1000.0)
        # busy_timeout first so the WAL switch itself waits on a concurrent first opener.
        conn.execute("PRAGMA busy_timeout=%d" % busy_timeout_ms)
        _enter_wal(conn, busy_timeout_ms)
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA foreign_keys=ON")
        if sys.platform == "darwin":
            conn.execute("PRAGMA fullfsync=ON")
            conn.execute("PRAGMA checkpoint_fullfsync=ON")
        bad = {}
        for name, want in _expected(busy_timeout_ms).items():
            got = _read_pragma(conn, name)
            if got != want:
                bad[name] = {"want": want, "got": got}
        if bad:
            raise StoreError("settings_unverified",
                             "connection settings did not hold: %s" % ", ".join(sorted(bad)),
                             {"mismatch": bad})
        return conn
    except StoreError:
        if conn is not None:
            conn.close()
        raise
    except sqlite3.Error as exc:
        if conn is not None:
            conn.close()
        raise map_error(exc)


def verify_integrity(conn):
    """PRAGMA quick_check must answer exactly `ok`; anything else is store_corrupted."""
    try:
        rows = [r[0] for r in conn.execute("PRAGMA quick_check").fetchall()]
    except sqlite3.Error as exc:
        raise map_error(exc)
    if rows != ["ok"]:
        raise StoreError("store_corrupted", "PRAGMA quick_check failed: %s" % "; ".join(map(str, rows[:5])),
                         {"quick_check": rows[:20]})
    return None


@contextlib.contextmanager
def write(conn):
    """One short write transaction. `BEGIN IMMEDIATE` takes the write lock up front."""
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        raise map_error(exc)
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


@contextlib.contextmanager
def read(conn):
    """One read transaction (a WAL snapshot from the first read)."""
    conn.execute("BEGIN")
    try:
        yield conn
    finally:
        if conn.in_transaction:
            conn.execute("COMMIT")
