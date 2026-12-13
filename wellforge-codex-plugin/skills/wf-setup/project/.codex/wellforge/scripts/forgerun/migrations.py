"""Ordered, forward-only, transactional migrations (AC-2.4): schema v1, v2 (WF-008), v3 (WF-009) and v4 (WF-008C A1).

`ensure_schema()`: a store already at SCHEMA_VERSION is not written. A newer store is
refused (`schema_unsupported`) with no write. An older one is migrated inside one
`BEGIN IMMEDIATE`, so two openers serialize on the write lock (the second sees the new
version and does nothing) and an interrupted migration rolls back entirely - SQLite DDL
and `user_version` are transactional.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import uuid

from . import hooks, lifecycle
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


# ── schema v2: managed-resource obligations (WF-008, plan.md 7.1/7.3, ADR managed-resource-obligations)
class Guard(str):
    """A trigger statement of a migration. Triggers guard LIVE writers (the API, a released v1
    client, a script with direct SQL); `replay` rebuilds already-validated history into an
    in-memory database from the tables alone and skips them (see replay._empty).

    They are tamper-EVIDENT guards for writers that do not know about obligations, never protection
    against a principal with unrestricted access to the database file or its schema: that principal
    can drop a trigger, rewrite `meta.schema_contract`, or edit the file (plan 7.3, M1). `doctor` and
    every write transaction detect the cheap cases (`verify_contract`); nothing here claims more."""


OB_STATES, OB_KINDS = lifecycle.OB_STATES, lifecycle.OB_KINDS
# A blocking obligation: the resource may still exist and nobody verified it gone. A tombstone
# blocks nothing (it describes a name reservation, not a resource); `quarantined` is contained.
_BLOCKING = "o.state IN ('open','held','unknown') AND o.kind <> 'tombstone'"


def _blocking(col, value):
    return "EXISTS (SELECT 1 FROM resource_obligations o WHERE o.%s = %s AND %s)" % (col, value, _BLOCKING)


def _blocking_or_retired(col, value):
    return ("EXISTS (SELECT 1 FROM resource_obligations o WHERE o.%s = %s AND "
            "((%s) OR o.state = 'retired'))" % (col, value, _BLOCKING))


def _any_obligation(col, value):
    return "EXISTS (SELECT 1 FROM resource_obligations o WHERE o.%s = %s)" % (col, value)


def _trigger(name, event, table, when, code):
    """BEFORE `event` ON `table` WHEN `when` -> RAISE(ABORT, '<code>/<name>'). The message is the
    contract between the database and `store._map_sql`; the rule name says which rule refused."""
    return Guard("CREATE TRIGGER %s BEFORE %s ON %s WHEN %s BEGIN SELECT RAISE(ABORT, '%s/%s'); END"
                 % (name, event, table, when, code, name))


def _unique(name, event, table, columns, when):
    """Like `_trigger`, but raising the message SQLite gives for a UNIQUE failure of `columns`: the guard of a key
    WF-007 v1 already enforces, indistinguishable from that constraint when the statement is a plain duplicate."""
    text = "UNIQUE constraint failed: " + ", ".join("%s.%s" % (table, c) for c in columns)
    return Guard("CREATE TRIGGER %s BEFORE %s ON %s WHEN %s BEGIN SELECT RAISE(ABORT, '%s'); END"
                 % (name, event, table, when, text))


_ATTEMPT_END = "('succeeded','failed','cancelled','abandoned','lost')"
_ALLOWED_PAIRS = tuple(lifecycle.OB_TRANSITIONS.items())
_PAIR_OK = " OR ".join("(OLD.state = '%s' AND NEW.state IN (%s))" % (f, ",".join("'%s'" % t for t in ts))
                       for f, ts in _ALLOWED_PAIRS)
_IDENTITY = ("obligation_id", "run_id", "task_id", "attempt_id", "node_id", "runtime_id", "daemon_id",
             "endpoint", "kind", "role", "name", "nonce", "guards", "opened_at")
_INV, _OPEN, _CONFLICT = "invalid_transition", "resource_obligation_open", "conflict"

V2 = [
    """CREATE TABLE resource_obligations (
  obligation_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES runs(run_id), task_id TEXT NOT NULL REFERENCES tasks(task_id),
  attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  node_id TEXT NOT NULL, runtime_id TEXT NOT NULL, daemon_id TEXT NOT NULL, endpoint TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN (%s)),
  role TEXT NOT NULL, name TEXT NOT NULL, nonce TEXT NOT NULL,
  guards TEXT REFERENCES resource_obligations(obligation_id),
  object_id TEXT,
  ever_held INTEGER NOT NULL CHECK (ever_held IN (0, 1)),
  state TEXT NOT NULL CHECK (state IN (%s)),
  barrier_ref TEXT, revision INTEGER NOT NULL, evidence TEXT,
  opened_at TEXT NOT NULL, updated_at TEXT NOT NULL)""" % (
        ",".join("'%s'" % k for k in OB_KINDS), ",".join("'%s'" % s for s in OB_STATES)),
    "CREATE UNIQUE INDEX resource_obligations_runtime_name ON resource_obligations (runtime_id, name) "
    "WHERE kind <> 'tombstone'",
    "CREATE UNIQUE INDEX resource_obligations_tombstone_guard ON resource_obligations (guards) "
    "WHERE kind = 'tombstone'",
    "CREATE INDEX resource_obligations_by_task ON resource_obligations (task_id, state)",
    "CREATE INDEX resource_obligations_by_attempt ON resource_obligations (attempt_id, state)",
    "CREATE INDEX resource_obligations_by_run ON resource_obligations (run_id, state)",
    """CREATE TABLE attempt_bindings (
  attempt_id TEXT PRIMARY KEY REFERENCES attempts(attempt_id),
  node_id TEXT NOT NULL, node_binding_digest TEXT NOT NULL, runtime_id TEXT NOT NULL,
  profile TEXT NOT NULL, bound_at TEXT NOT NULL)""",
    """CREATE TABLE attempt_seals (
  attempt_id TEXT PRIMARY KEY REFERENCES attempts(attempt_id),
  seal_id TEXT NOT NULL, sealed_at TEXT NOT NULL, sealed_by TEXT NOT NULL, request_id TEXT NOT NULL)""",
    """CREATE TABLE runtime_retirements (
  runtime_id TEXT PRIMARY KEY, retirement_id TEXT NOT NULL, evidence_class TEXT NOT NULL,
  authorized_by TEXT NOT NULL, record TEXT NOT NULL, at TEXT NOT NULL)""",
    """CREATE TABLE credential_exposures (
  exposure_id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  worker_obligation_id TEXT, grant_name TEXT NOT NULL, source_kind TEXT NOT NULL,
  declared_lifetime TEXT NOT NULL CHECK (declared_lifetime IN ('static','expiring')),
  declared_revocation TEXT NOT NULL, scope_note TEXT NOT NULL CHECK (length(scope_note) <= 256),
  profile TEXT NOT NULL, recorded_at TEXT NOT NULL)""",
    "CREATE INDEX credential_exposures_by_attempt ON credential_exposures (attempt_id)",
    # 7.3 item 1: the obligation graph and its immutables, one trigger per rule
    _trigger("ob_graph", "UPDATE", "resource_obligations", "NOT (%s)" % _PAIR_OK, _INV),
    _trigger("ob_revision", "UPDATE", "resource_obligations", "NEW.revision IS NOT OLD.revision + 1", _INV),
    _trigger("ob_identity", "UPDATE", "resource_obligations",
             " OR ".join("NEW.%s IS NOT OLD.%s" % (c, c) for c in _IDENTITY), _INV),
    _trigger("ob_object_id", "UPDATE", "resource_obligations",
             "NEW.object_id IS NOT OLD.object_id AND NOT (OLD.object_id IS NULL AND NEW.object_id IS NOT NULL "
             "AND (NEW.state = 'held' OR (NEW.state = 'released' AND NEW.ever_held = 1)))", _INV),
    _trigger("ob_ever_held", "UPDATE", "resource_obligations",
             "NEW.ever_held < OLD.ever_held OR (NEW.object_id IS NOT NULL AND NEW.ever_held <> 1)", _INV),
    _trigger("ob_held_ever_held", "UPDATE", "resource_obligations",
             "NEW.state = 'held' AND NEW.ever_held <> 1", _INV),
    _trigger("ob_released_object", "UPDATE", "resource_obligations",
             "NEW.state = 'released' AND NEW.object_id IS NULL", _INV),
    _trigger("ob_never_created", "UPDATE", "resource_obligations",
             "NEW.state = 'never_created' AND NEW.ever_held <> 0", _INV),
    _trigger("ob_never_created_barrier", "UPDATE", "resource_obligations",
             "NEW.state = 'never_created' AND NEW.kind = 'volume' AND NEW.barrier_ref IS NULL", _INV),
    _trigger("ob_quarantined", "UPDATE", "resource_obligations",
             "NEW.state = 'quarantined' AND (NEW.ever_held <> 0 OR NEW.kind <> 'volume')", _INV),
    _trigger("ob_retired", "UPDATE", "resource_obligations",
             "NEW.state = 'retired' AND NOT EXISTS (SELECT 1 FROM runtime_retirements r "
             "WHERE r.runtime_id = NEW.runtime_id)", _INV),
    _trigger("ob_tombstone_release", "UPDATE", "resource_obligations",
             "NEW.kind = 'tombstone' AND NEW.state = 'released' AND NEW.barrier_ref IS NULL", _INV),
    _trigger("ob_barrier_target", "UPDATE", "resource_obligations",
             "NEW.barrier_ref IS NOT OLD.barrier_ref AND NEW.state NOT IN ('never_created','released')", _INV),
    # plan 19 C2: `unused` is a tombstone that was never acquired. The graph (open|unknown -> unused) is the shared
    # `ob_graph`; these say what only a tombstone, never held, with that observation's evidence, may do. The
    # evidence marker is the canonical-JSON text `"finding":["tombstone_unused",` that `obligations.observe`
    # writes for that finding; the store's `_target` verifies the proof itself - this is the schema's backstop.
    _trigger("ob_unused", "UPDATE", "resource_obligations",
             "NEW.state = 'unused' AND (NEW.kind <> 'tombstone' OR NEW.ever_held <> 0 OR NEW.object_id IS NOT NULL)", _INV),
    _trigger("ob_unused_evidence", "UPDATE", "resource_obligations",
             "NEW.state = 'unused' AND (NEW.evidence IS NULL OR "
             "instr(NEW.evidence, '\"finding\":[\"tombstone_unused\",') = 0)", _INV),
    _trigger("ob_unused_guard", "UPDATE", "resource_obligations",
             "NEW.state = 'unused' AND NOT EXISTS (SELECT 1 FROM resource_obligations g WHERE "
             "g.obligation_id = NEW.guards AND g.state IN ('released','never_created'))", _INV),
    # 7.3 item 2: insert
    _trigger("ob_insert_initial", "INSERT", "resource_obligations",
             "NEW.state <> 'open' OR NEW.revision <> 0 OR NEW.object_id IS NOT NULL OR NEW.ever_held <> 0 "
             "OR NEW.barrier_ref IS NOT NULL", _INV),
    _trigger("ob_insert_binding", "INSERT", "resource_obligations",
             "NOT EXISTS (SELECT 1 FROM attempt_bindings b WHERE b.attempt_id = NEW.attempt_id "
             "AND b.node_id = NEW.node_id AND b.runtime_id = NEW.runtime_id)", _INV),
    _trigger("ob_insert_live", "INSERT", "resource_obligations",
             "NEW.kind <> 'tombstone' AND NOT EXISTS (SELECT 1 FROM attempts a JOIN tasks t ON t.task_id = a.task_id "
             "JOIN runs r ON r.run_id = t.run_id WHERE a.attempt_id = NEW.attempt_id AND a.task_id = NEW.task_id "
             "AND t.run_id = NEW.run_id AND a.state IN ('claimed','running') AND t.state IN ('claimed','running') "
             "AND r.state = 'open')", _INV),
    _trigger("ob_insert_sealed", "INSERT", "resource_obligations",
             "NEW.kind <> 'tombstone' AND EXISTS (SELECT 1 FROM attempt_seals s WHERE s.attempt_id = NEW.attempt_id)",
             "attempt_sealed"),
    _trigger("ob_insert_tombstone", "INSERT", "resource_obligations",
             "NEW.kind = 'tombstone' AND (NOT EXISTS (SELECT 1 FROM attempt_seals s "
             "WHERE s.attempt_id = NEW.attempt_id) OR NOT EXISTS (SELECT 1 FROM resource_obligations g "
             "WHERE g.obligation_id = NEW.guards AND g.attempt_id = NEW.attempt_id))", _INV),
] + [
    # plan 19 A4: a replacement path (INSERT OR REPLACE, REPLACE INTO, UPDATE OR REPLACE, an UPSERT) deletes the
    # conflicting row without firing DELETE triggers unless the connection set `recursive_triggers` - a PRAGMA
    # the released v1 client does not set and a connection cannot be made to. BEFORE INSERT / BEFORE UPDATE
    # triggers fire whatever the pragma says, so the guards refuse the statement when its key already names a
    # row they protect. A plain duplicate insert fails here with the same `conflict` the UNIQUE constraint gave.
    _trigger("ob_no_replace", "INSERT", "resource_obligations",
             "EXISTS (SELECT 1 FROM resource_obligations x WHERE x.obligation_id = NEW.obligation_id "
             "OR (NEW.kind <> 'tombstone' AND x.kind <> 'tombstone' AND x.runtime_id = NEW.runtime_id "
             "AND x.name = NEW.name) "
             "OR (NEW.kind = 'tombstone' AND x.kind = 'tombstone' AND x.guards = NEW.guards))", _CONFLICT),
    _trigger("binding_no_replace", "INSERT", "attempt_bindings",
             "EXISTS (SELECT 1 FROM attempt_bindings x WHERE x.attempt_id = NEW.attempt_id)", _CONFLICT),
    _trigger("seal_no_replace", "INSERT", "attempt_seals",
             "EXISTS (SELECT 1 FROM attempt_seals x WHERE x.attempt_id = NEW.attempt_id)", _CONFLICT),
    _trigger("retirement_no_replace", "INSERT", "runtime_retirements",
             "EXISTS (SELECT 1 FROM runtime_retirements x WHERE x.runtime_id = NEW.runtime_id)", _CONFLICT),
    _trigger("exposure_no_replace", "INSERT", "credential_exposures",
             "EXISTS (SELECT 1 FROM credential_exposures x WHERE x.exposure_id = NEW.exposure_id)", _CONFLICT),
    # the rows an obligation hangs on: only those that carry an obligation are guarded, so WF-007's own
    # behaviour for every other row (the plain UNIQUE failure) is exactly what it was
    _trigger("tasks_no_replace_ob", "INSERT", "tasks",
             "EXISTS (SELECT 1 FROM tasks t WHERE (t.task_id = NEW.task_id OR (t.run_id = NEW.run_id AND t.ref = NEW.ref)) "
             "AND %s)" % _any_obligation("task_id", "t.task_id"), _CONFLICT),
    _trigger("attempts_no_replace_ob", "INSERT", "attempts",
             "EXISTS (SELECT 1 FROM attempts a WHERE (a.attempt_id = NEW.attempt_id OR "
             "(a.task_id = NEW.task_id AND a.seq = NEW.seq)) AND %s)" % _any_obligation("attempt_id", "a.attempt_id"),
             _CONFLICT),
    _trigger("runs_no_replace_ob", "INSERT", "runs", _any_obligation("run_id", "NEW.run_id"), _CONFLICT),
    _trigger("tasks_no_replace_ob_upd", "UPDATE OF task_id, run_id, ref", "tasks",
             "EXISTS (SELECT 1 FROM tasks t WHERE t.task_id <> OLD.task_id AND (t.task_id = NEW.task_id OR "
             "(t.run_id = NEW.run_id AND t.ref = NEW.ref)) AND %s)" % _any_obligation("task_id", "t.task_id"),
             _CONFLICT),
    _trigger("attempts_no_replace_ob_upd", "UPDATE OF attempt_id, task_id, seq", "attempts",
             "EXISTS (SELECT 1 FROM attempts a WHERE a.attempt_id <> OLD.attempt_id AND (a.attempt_id = NEW.attempt_id "
             "OR (a.task_id = NEW.task_id AND a.seq = NEW.seq)) AND %s)" % _any_obligation("attempt_id", "a.attempt_id"),
             _CONFLICT),
    _trigger("runs_no_replace_ob_upd", "UPDATE OF run_id", "runs",
             "NEW.run_id IS NOT OLD.run_id AND %s" % _any_obligation("run_id", "NEW.run_id"), _CONFLICT),
    # r2 N3: the same refusal for the rest of what WF-007 v1 stores, whose rows carry no obligation. Only a key that
    # already names a row is refused, so a statement that does not collide behaves exactly as under v1. Each guard
    # raises the text SQLite itself gives for that UNIQUE constraint, so a PLAIN duplicate fails exactly as it did
    # (same class, same message, same `conflict` mapping); a replacement (INSERT OR REPLACE, UPDATE OR REPLACE, an
    # UPSERT) fails the same way instead of deleting the row. `plans` is NOT guarded: a released client's
    # `INSERT OR IGNORE INTO plans` (a plan stored again) collides on its key by design, and the WF-007 recovery suite
    # (unchanged) drops every trigger on `plans` to damage a stored plan, which the schema contract would then refuse.
    # journal and runtime_events are already refused on UPDATE (append_only).
    _unique("meta_no_replace", "INSERT", "meta", ("key",),
            "EXISTS (SELECT 1 FROM meta x WHERE x.key = NEW.key)"),
    _unique("journal_no_replace", "INSERT", "journal", ("id",),
            "EXISTS (SELECT 1 FROM journal x WHERE x.id = NEW.id)"),
    _unique("runtime_events_no_replace", "INSERT", "runtime_events", ("execution_id", "seq"),
            "EXISTS (SELECT 1 FROM runtime_events x WHERE x.execution_id = NEW.execution_id AND x.seq = NEW.seq)"),
    _unique("requests_no_replace", "INSERT", "requests", ("request_id",),
            "EXISTS (SELECT 1 FROM requests x WHERE x.request_id = NEW.request_id)"),
    _unique("executions_no_replace", "INSERT", "executions", ("execution_id",),
            "EXISTS (SELECT 1 FROM executions x WHERE x.execution_id = NEW.execution_id)"),
    _unique("executions_no_replace_attempt", "INSERT", "executions", ("attempt_id",),
            "EXISTS (SELECT 1 FROM executions x WHERE x.attempt_id = NEW.attempt_id)"),
    _unique("effects_no_replace", "INSERT", "effects", ("effect_id",),
            "EXISTS (SELECT 1 FROM effects x WHERE x.effect_id = NEW.effect_id)"),
    _unique("runs_no_replace_historical", "INSERT", "runs", ("run_id",),
            "EXISTS (SELECT 1 FROM runs x WHERE x.run_id = NEW.run_id AND x.kind = 'historical')"),
    _unique("attempts_no_replace_terminal", "INSERT", "attempts", ("attempt_id",),
            "EXISTS (SELECT 1 FROM attempts a WHERE a.attempt_id = NEW.attempt_id AND a.state IN %s)" % _ATTEMPT_END),
    _unique("attempts_no_replace_terminal_seq", "INSERT", "attempts", ("task_id", "seq"),
            "EXISTS (SELECT 1 FROM attempts a WHERE a.task_id = NEW.task_id AND a.seq = NEW.seq "
            "AND a.state IN %s)" % _ATTEMPT_END),
    _unique("meta_no_replace_upd", "UPDATE OF key", "meta", ("key",),
            "EXISTS (SELECT 1 FROM meta x WHERE x.rowid <> OLD.rowid AND x.key = NEW.key)"),
    _unique("requests_no_replace_upd", "UPDATE OF request_id", "requests", ("request_id",),
            "EXISTS (SELECT 1 FROM requests x WHERE x.rowid <> OLD.rowid AND x.request_id = NEW.request_id)"),
    _unique("executions_no_replace_upd", "UPDATE OF execution_id", "executions", ("execution_id",),
            "EXISTS (SELECT 1 FROM executions x WHERE x.rowid <> OLD.rowid AND x.execution_id = NEW.execution_id)"),
    _unique("executions_no_replace_attempt_upd", "UPDATE OF attempt_id", "executions", ("attempt_id",),
            "EXISTS (SELECT 1 FROM executions x WHERE x.rowid <> OLD.rowid AND x.attempt_id = NEW.attempt_id)"),
    _unique("effects_no_replace_upd", "UPDATE OF effect_id", "effects", ("effect_id",),
            "EXISTS (SELECT 1 FROM effects x WHERE x.rowid <> OLD.rowid AND x.effect_id = NEW.effect_id)"),
    _unique("runs_no_replace_historical_upd", "UPDATE OF run_id", "runs", ("run_id",),
            "EXISTS (SELECT 1 FROM runs x WHERE x.rowid <> OLD.rowid AND x.run_id = NEW.run_id AND x.kind = 'historical')"),
    _unique("attempts_no_replace_terminal_upd", "UPDATE OF attempt_id", "attempts", ("attempt_id",),
            "EXISTS (SELECT 1 FROM attempts a WHERE a.rowid <> OLD.rowid AND a.attempt_id = NEW.attempt_id "
            "AND a.state IN %s)" % _ATTEMPT_END),
    _unique("attempts_no_replace_terminal_seq_upd", "UPDATE OF task_id, seq", "attempts", ("task_id", "seq"),
            "EXISTS (SELECT 1 FROM attempts a WHERE a.rowid <> OLD.rowid AND a.task_id = NEW.task_id AND a.seq = NEW.seq "
            "AND a.state IN %s)" % _ATTEMPT_END),
] + [
    # 7.3 items 3 and 5: nothing is ever deleted; the audit tables are insert-only
    _trigger(rule, event, table, "1", _INV)
    for table, stem, updatable in (("resource_obligations", "ob", True), ("attempt_bindings", "binding", False),
                                   ("attempt_seals", "seal", False),
                                   ("runtime_retirements", "retirement", False),
                                   ("credential_exposures", "exposure", False))
    for rule, event in ([(stem + "_no_delete", "DELETE")] + ([] if updatable else [(stem + "_no_update", "UPDATE")]))
] + [
    _trigger("tasks_no_delete_ob", "DELETE", "tasks", _any_obligation("task_id", "OLD.task_id"), _INV),
    _trigger("runs_no_delete_ob", "DELETE", "runs", _any_obligation("run_id", "OLD.run_id"), _INV),
    # G1 claim (a retired obligation also refuses: retirement never authorizes a new attempt)
    _trigger("g1_claim_attempt", "INSERT", "attempts", _blocking_or_retired("task_id", "NEW.task_id"), _OPEN),
    _trigger("g1_claim_task", "UPDATE OF state", "tasks",
             "NEW.state = 'claimed' AND OLD.state IS NOT 'claimed' AND "
             + _blocking_or_retired("task_id", "NEW.task_id"), _OPEN),
    # G2 complete: the attempt's end and the task's end (complete and administrative end)
    _trigger("g2_attempt_end", "UPDATE OF state", "attempts",
             "NEW.state IN ('succeeded','failed','cancelled') AND OLD.state IS NOT NEW.state AND "
             + _blocking("attempt_id", "NEW.attempt_id"), _OPEN),
    _trigger("g2_task_end", "UPDATE OF state", "tasks",
             "NEW.state IN ('succeeded','failed','cancelled') AND OLD.state IS NOT NEW.state AND "
             + _blocking("task_id", "NEW.task_id"), _OPEN),
    # G3 lease release
    _trigger("g3_lease", "UPDATE OF lease_holder, lease_token", "tasks",
             "(OLD.lease_holder IS NOT NEW.lease_holder OR OLD.lease_token IS NOT NEW.lease_token) AND "
             + _blocking("task_id", "NEW.task_id"), _OPEN),
    # G4 ready (recover and resolve(ready))
    _trigger("g4_ready", "UPDATE OF state", "tasks",
             "NEW.state = 'ready' AND OLD.state IS NOT 'ready' AND "
             + _blocking_or_retired("task_id", "NEW.task_id"), _OPEN),
    # G5 run close (close_run and resolve(run, closed))
    _trigger("g5_close", "UPDATE OF state", "runs",
             "NEW.state = 'closed' AND OLD.state IS NOT 'closed' AND " + _blocking("run_id", "NEW.run_id"), _OPEN),
]


_OBJECT_NAME = re.compile(r"^CREATE (?:UNIQUE )?(TABLE|INDEX|TRIGGER) (\w+)")


def _objects(steps):
    """Every table, index and trigger a migration step creates, by (type, name): the set a contract covers."""
    return tuple((m.group(1).lower(), m.group(2)) for m in
                 (_OBJECT_NAME.match(" ".join(step.split())) for step in steps if isinstance(step, str)) if m)


V2_OBJECTS = _objects(V2)


# ── schema v3: the headless runner's state (WF-009, plan 3 and 17 R11) ──
# Additive: eight tables beside WF-007's, nothing of v1 or v2 is altered. The rules the plan names are
# guards here (immutable request, task rows and edges; append-only usage and node journal; a decided
# approval and a settled delivery never change) and the same tamper-evidence caveat applies (M1).
def _in(values):
    return ",".join("'%s'" % v for v in values)


def _immutable(table, stem):
    return [_trigger(stem + "_no_update", "UPDATE", table, "1", _INV),
            _trigger(stem + "_no_delete", "DELETE", table, "1", _INV)]


def _no_replace(table, stem, key):
    return _trigger(stem + "_no_replace", "INSERT", table,
                    "EXISTS (SELECT 1 FROM %s x WHERE x.%s = NEW.%s)" % (table, key, key), _CONFLICT)


_APPROVAL_BINDING = ("approval_id", "run_id", "task_id", "request_sha256", "gate", "scope_sha256", "revision",
                     "opened_at")
_DELIVERY_IDENTITY = ("delivery_id", "task_id", "attempt_id", "input_sha", "recorded_at")

V3 = [
    """CREATE TABLE run_requests (
  run_id TEXT PRIMARY KEY REFERENCES runs(run_id),
  request_sha256 TEXT NOT NULL, request_json TEXT NOT NULL, caller_uid INTEGER NOT NULL,
  profile TEXT NOT NULL CHECK (profile IN (%s)), base_sha TEXT NOT NULL,
  effective_risk TEXT NOT NULL CHECK (effective_risk IN (%s)), created_at TEXT NOT NULL)"""
    % (_in(lifecycle.PROFILES), _in(lifecycle.RISKS)),
    """CREATE TABLE task_specs (
  task_id TEXT PRIMARY KEY REFERENCES tasks(task_id),
  kind TEXT NOT NULL CHECK (kind IN (%s)), procedure TEXT,
  footprint_json TEXT NOT NULL, retry_class_json TEXT NOT NULL,
  max_attempts INTEGER NOT NULL DEFAULT %d CHECK (max_attempts BETWEEN %d AND %d),
  remediation_of TEXT REFERENCES tasks(task_id))"""
    % ((_in(lifecycle.TASK_KINDS), lifecycle.DEFAULT_MAX_ATTEMPTS) + lifecycle.MAX_ATTEMPTS),
    """CREATE TABLE task_edges (
  edge_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(run_id),
  task_id TEXT NOT NULL REFERENCES tasks(task_id), prereq_task_id TEXT NOT NULL REFERENCES tasks(task_id),
  kind TEXT NOT NULL CHECK (kind IN (%s)), CHECK (task_id <> prereq_task_id),
  UNIQUE (task_id, prereq_task_id))""" % _in(lifecycle.EDGE_KINDS),
    "CREATE INDEX task_edges_by_run ON task_edges (run_id)",
    "CREATE INDEX task_edges_by_prereq ON task_edges (prereq_task_id)",
    """CREATE TABLE approvals (
  approval_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(run_id),
  task_id TEXT NOT NULL REFERENCES tasks(task_id),
  request_sha256 TEXT NOT NULL, gate TEXT NOT NULL, scope_sha256 TEXT NOT NULL, revision TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN (%s)),
  decided_by_uid INTEGER, decided_at TEXT, request_id TEXT, opened_at TEXT NOT NULL)"""
    % _in(lifecycle.APPROVAL_STATES),
    "CREATE UNIQUE INDEX approvals_pending ON approvals (run_id, task_id) WHERE state = 'pending'",
    "CREATE INDEX approvals_by_task ON approvals (task_id)",
    """CREATE TABLE budgets (
  run_id TEXT PRIMARY KEY REFERENCES runs(run_id), run_deadline_utc TEXT, attempt_timeout_s INTEGER,
  max_remediation INTEGER NOT NULL DEFAULT 1 CHECK (max_remediation BETWEEN %d AND %d),
  cost_ceiling_usd REAL, token_ceiling INTEGER,
  cap_kind TEXT NOT NULL CHECK (cap_kind IN (%s)))""" % (lifecycle.MAX_REMEDIATION + (_in(lifecycle.CAP_KINDS),)),
    """CREATE TABLE attempt_deadlines (
  attempt_id TEXT PRIMARY KEY REFERENCES attempts(attempt_id), deadline_utc TEXT NOT NULL)""",
    """CREATE TABLE usage_snapshots (
  snapshot_id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
  session_id TEXT, model TEXT, scope TEXT NOT NULL CHECK (scope IN (%s)),
  input INTEGER, output INTEGER, cache_read INTEGER, cache_write INTEGER,
  cost_usd REAL, cost_kind TEXT CHECK (cost_kind IS NULL OR cost_kind IN (%s)),
  cumulative_across_resume INTEGER NOT NULL CHECK (cumulative_across_resume IN (0, 1)),
  observed_at TEXT NOT NULL, missing_reason TEXT)""" % (_in(lifecycle.USAGE_SCOPES), _in(lifecycle.COST_KINDS)),
    "CREATE INDEX usage_snapshots_by_attempt ON usage_snapshots (attempt_id)",
    """CREATE TABLE deliveries (
  delivery_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(task_id),
  attempt_id TEXT NOT NULL UNIQUE REFERENCES attempts(attempt_id),
  input_sha TEXT NOT NULL, output_sha TEXT, harness_outcome TEXT NOT NULL,
  delivery_outcome TEXT NOT NULL CHECK (delivery_outcome IN (%s)), detail TEXT,
  recorded_at TEXT NOT NULL, settled_at TEXT)""" % _in(lifecycle.DELIVERY_OUTCOMES),
    """CREATE TABLE run_heads (
  run_id TEXT PRIMARY KEY REFERENCES runs(run_id), head_sha TEXT NOT NULL, moved_at TEXT NOT NULL)""",
    """CREATE TABLE node_journal (
  entry_id TEXT PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN (%s)),
  data TEXT NOT NULL, request_id TEXT NOT NULL)""" % _in(lifecycle.NODE_KINDS),
    "CREATE INDEX node_journal_by_at ON node_journal (at)",
]
V3 += (
    # immutable records (plan 3): the request, the task_specs rows and the edges; usage and the node journal are
    # append-only - nothing in any of them is updated or deleted, and a replacement path cannot delete a row
    _immutable("run_requests", "run_request") + _immutable("task_specs", "task_spec")
    + _immutable("task_edges", "task_edge") + _immutable("usage_snapshots", "usage")
    + _immutable("node_journal", "node_journal")
    + [_no_replace("run_requests", "run_request", "run_id"), _no_replace("task_specs", "task_spec", "task_id"),
       _no_replace("task_edges", "task_edge", "edge_id"), _no_replace("usage_snapshots", "usage", "snapshot_id"),
       _no_replace("node_journal", "node_journal", "entry_id"),
       _no_replace("approvals", "approval", "approval_id"), _no_replace("budgets", "budget", "run_id"),
       _no_replace("attempt_deadlines", "deadline", "attempt_id"),
       _no_replace("deliveries", "delivery", "delivery_id"), _no_replace("run_heads", "run_head", "run_id")]
    + [
        # an edge joins two tasks of its own run
        _trigger("task_edge_same_run", "INSERT", "task_edges",
                 "NOT EXISTS (SELECT 1 FROM tasks t WHERE t.task_id = NEW.task_id AND t.run_id = NEW.run_id) OR "
                 "NOT EXISTS (SELECT 1 FROM tasks t WHERE t.task_id = NEW.prereq_task_id AND t.run_id = NEW.run_id)",
                 _INV),
        # approvals: opened pending (or granted, preauthorized at submit, with its decider); a decision moves a
        # pending row once, never its binding; a decided row is never changed or removed
        _trigger("approval_insert", "INSERT", "approvals",
                 "NOT ((NEW.state = 'pending' AND NEW.decided_by_uid IS NULL AND NEW.decided_at IS NULL) OR "
                 "(NEW.state = 'granted' AND NEW.decided_by_uid IS NOT NULL AND NEW.decided_at IS NOT NULL))", _INV),
        _trigger("approval_decided_immutable", "UPDATE", "approvals", "OLD.state <> 'pending'", _INV),
        _trigger("approval_binding", "UPDATE", "approvals",
                 " OR ".join("NEW.%s IS NOT OLD.%s" % (c, c) for c in _APPROVAL_BINDING), _INV),
        _trigger("approval_decision", "UPDATE", "approvals",
                 "NEW.state = 'pending' OR NEW.decided_at IS NULL OR "
                 "(NEW.state IN ('granted','rejected') AND NEW.decided_by_uid IS NULL)", _INV),
        _trigger("approval_no_delete", "DELETE", "approvals", "1", _INV),
        # a delivery is settled once (pending -> a final outcome); what it delivered never changes
        _trigger("delivery_settled_immutable", "UPDATE", "deliveries", "OLD.delivery_outcome <> 'pending'", _INV),
        _trigger("delivery_identity", "UPDATE", "deliveries",
                 " OR ".join("NEW.%s IS NOT OLD.%s" % (c, c) for c in _DELIVERY_IDENTITY), _INV),
        _trigger("delivery_no_delete", "DELETE", "deliveries", "1", _INV),
        # the run head and the deadlines are never removed; a deadline is absolute and never moved
        _trigger("run_head_no_delete", "DELETE", "run_heads", "1", _INV),
        _trigger("run_head_identity", "UPDATE", "run_heads", "NEW.run_id IS NOT OLD.run_id", _INV),
        _trigger("deadline_no_update", "UPDATE", "attempt_deadlines", "1", _INV),
        _trigger("deadline_no_delete", "DELETE", "attempt_deadlines", "1", _INV),
        _trigger("budget_no_delete", "DELETE", "budgets", "1", _INV),
    ]
)
V3_OBJECTS = _objects(V3)


# ── schema v4: one-shot attempt authorizations (WF-008C A1, integration.md 7.3) ──
# Additive: one append-only table. A row records that a root-owned authorization record was consumed by exactly one
# attempt, in the transaction that binds the attempt (`obligations.bind_attempt`). The unique keys make "the first
# committed binding wins" structural: the same record (by id or by digest) can never bind a second attempt, and an
# attempt can never consume two records. No row is ever changed or removed (cancellation, cleanup and retirement
# included), so a crashed attempt's consumption stays visible to reconcile. Same tamper-evidence caveat (M1).
A1_PROCEDURES = ("native-execute", "native-review")

V4 = [
    """CREATE TABLE attempt_authorizations (
  attempt_id TEXT PRIMARY KEY REFERENCES attempts(attempt_id),
  run_id TEXT NOT NULL REFERENCES runs(run_id),
  record_id TEXT NOT NULL UNIQUE CHECK (length(record_id) = 32),
  record_digest TEXT NOT NULL UNIQUE CHECK (length(record_digest) = 64),
  request_sha256 TEXT NOT NULL, procedure TEXT NOT NULL CHECK (procedure IN (%s)),
  attempt_seq INTEGER NOT NULL CHECK (attempt_seq >= 1),
  expires_at TEXT NOT NULL, consumed_at TEXT NOT NULL CHECK (consumed_at < expires_at))""" % _in(A1_PROCEDURES),
] + _immutable("attempt_authorizations", "attempt_authorization")
V4_OBJECTS = _objects(V4)


def _digest(conn, objects):
    have = {(r[0], r[1]): tuple(r) for r in conn.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
    rows = [have.get(key) or (key[0], key[1], None, None) for key in sorted(objects)]
    return hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()


def contract(conn):
    """The digest of the v2 schema objects (every table, index and trigger the v2 step creates:
    name, table, SQL; an object that is missing counts as missing), the `meta.schema_contract` the
    migration records. `doctor` and every write transaction compare it: a trigger dropped or edited
    in place changes it (store_corrupted). It covers v2's objects only - WF-007's own schema is not
    its business. Tamper-evidence, not protection: a principal who may alter the schema may alter
    `meta` as well (plan 7.3, M1)."""
    return _digest(conn, V2_OBJECTS)


def contract_v3(conn):
    """The same digest over the v3 objects (`meta.schema_contract_v3`), compared the same way."""
    return _digest(conn, V3_OBJECTS)


def contract_v4(conn):
    """The same digest over the v4 objects (`meta.schema_contract_v4`), compared the same way."""
    return _digest(conn, V4_OBJECTS)


_CONTRACTS = (("schema_contract", "v2", contract), ("schema_contract_v3", "v3", contract_v3),
              ("schema_contract_v4", "v4", contract_v4))


def verify_contract(conn):
    """`store_corrupted` unless the v2, v3 and v4 schema objects are exactly what their migrations recorded. Run
    inside a write transaction whenever `PRAGMA schema_version` moved since the last verification, and by
    `doctor`. Detects a trigger dropped or altered in place, a table replaced, a stray object; it is
    not protection against a principal who may rewrite `meta` as well (plan 7.3, M1)."""
    for key, label, fn in _CONTRACTS:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        now = fn(conn)
        if row is None or row[0] != now:
            raise StoreError("store_corrupted",
                             "the store's %s schema (tables, indexes, triggers) is not what the %s migration "
                             "recorded: a guard may have been dropped or altered" % (label, label),
                             {"recorded": None if row is None else row[0], "found": now, "contract": label})


def _v2_contract(conn, ctx):
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_contract', ?)", (contract(conn),))


def _v3_contract(conn, ctx):
    conn.execute("INSERT INTO meta (key, value) VALUES ('schema_contract_v3', ?)", (contract_v3(conn),))


def _v4_contract(conn, ctx):
    conn.execute("INSERT INTO meta (key, value) VALUES ('schema_contract_v4', ?)", (contract_v4(conn),))


# (version, [sql statement | callable(conn, ctx)]) — append only, never edit a shipped step.
MIGRATIONS = [(1, V1 + [_v1_meta]), (2, V2 + [_v2_contract]), (3, V3 + [_v3_contract]), (4, V4 + [_v4_contract])]
SCHEMA_VERSION = 4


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
