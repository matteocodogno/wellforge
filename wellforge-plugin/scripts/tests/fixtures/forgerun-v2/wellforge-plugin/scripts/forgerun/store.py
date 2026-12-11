"""The store: open, info, doctor, and the run operations (create_run, add_task, record_fact,
close_run). Every state-changing operation is one `BEGIN IMMEDIATE` transaction that writes
its rows and its journal event(s) together (AC-2.1); later tasks add claim, renew, complete,
ingestion and recovery the same way.

Three idempotency mechanisms live here, kept apart (docs/adr/20261206-three-idempotency-mechanisms.md):

* requests - every mutating method takes a caller-supplied `request_id`. In the same
  transaction as the mutation the store keeps the id, the operation, a canonical fingerprint of
  the arguments and the result (`requests`). A repeat with the same id and arguments returns
  that recorded result and writes nothing; the same id with other arguments (or another
  operation) is `conflict`. The lookup is the first thing in the write transaction, before any
  lease or state check, so a repeat of a call that succeeded answers with its record even when
  the world has moved on (a `complete` repeated after its lease was released is not
  `stale_lease`). A call that FAILED is not recorded: it changed nothing, so a repeat is
  evaluated afresh - a refusal that was true then (a busy store, an expired lease, a claim
  that lost the race) is not pinned to the id forever.
* runtime events - `ingest_event`, keyed by WF-005's (`execution_id`, `seq`), no request id.
* effects - `record_effect_intent` / `confirm_effect`, keyed by a caller-chosen `effect_id`.
"""
from __future__ import annotations

import contextlib
import datetime
import importlib.util
import json
import os
import re
import secrets
import sqlite3
import sys
import uuid

from . import canonical, db, hooks, lifecycle, location, migrations
from .clock import SystemClock, format_ts, parse_ts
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


# ── the compiled-plan validator is workflow.py's, loaded by path ────────────────────────────
# Nothing about a plan's hash or schema is restated here: `plan_hash()` and the plan schema
# check are the ones the compiler uses. workflow.py reads pyyaml only inside the functions that
# load the YAML policy sources, never at import, so this needs no third-party module.
_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_WF = None
_PLAN_SCHEMA = None


def _workflow():
    global _WF
    if _WF is None:
        path = os.path.join(_SCRIPTS, "workflow.py")
        spec = importlib.util.spec_from_file_location("forgerun_workflow", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["forgerun_workflow"] = mod
        try:
            spec.loader.exec_module(mod)
        except (Exception, SystemExit) as exc:  # a broken install, not a bad plan
            sys.modules.pop("forgerun_workflow", None)
            raise RuntimeError("cannot load %s: %s: %s" % (path, type(exc).__name__, exc))
        _WF = mod
    return _WF


def _plan_schema(wf):
    global _PLAN_SCHEMA
    if _PLAN_SCHEMA is None:
        path = os.path.join(os.path.dirname(_SCRIPTS), "config", "workflows", wf.PLAN_SCHEMA_FILE)
        try:
            with open(path, encoding="utf-8") as f:
                schema = json.load(f)
        except (OSError, ValueError) as exc:
            raise RuntimeError("cannot read the plan schema %s: %s" % (path, exc))
        bad = wf.S.unknown_keywords(schema)
        if bad:
            raise RuntimeError("plan schema uses keywords the validator lacks: %s" % sorted(bad))
        _PLAN_SCHEMA = schema
    return _PLAN_SCHEMA


def _plan_invalid(reason, message, **detail):
    return StoreError("plan_invalid", message, dict(detail, reason=reason))


def _read_plan_file(path, limit):
    try:
        if os.path.getsize(path) > limit:
            raise _plan_invalid("too_large", "plan file is larger than %d bytes" % limit)
        with open(path, "rb") as f:
            return f.read()
    except OSError as exc:
        raise _plan_invalid("unreadable", "cannot read the plan file: %s" % (exc.strerror or exc))


def _validate_plan(raw):
    """bytes -> the parsed plan, or `plan_invalid` with a `reason`. The hash is recomputed over
    the plan without its own `plan_sha256` by workflow.py's plan_hash and must equal it."""
    wf = _workflow()
    if len(raw) > wf.MAX_JSON_BYTES:
        raise _plan_invalid("too_large", "plan is larger than %d bytes" % wf.MAX_JSON_BYTES)
    try:
        plan = json.loads(raw.decode("utf-8"))
    except RecursionError:
        raise _plan_invalid("not_json", "plan is nested too deeply")
    except ValueError as exc:  # includes UnicodeDecodeError and JSONDecodeError
        raise _plan_invalid("not_json", "plan is not valid UTF-8 JSON: %s" % exc)
    if not isinstance(plan, dict):
        raise _plan_invalid("not_an_object", "plan must be a JSON object")
    if plan.get("plan") != wf.PLAN_VERSION:
        raise _plan_invalid("unsupported_plan_schema", "plan schema %r is not %s"
                            % (plan.get("plan"), wf.PLAN_VERSION))
    recorded = plan.get("plan_sha256")
    if not isinstance(recorded, str):
        raise _plan_invalid("hash_missing", "plan has no plan_sha256")
    try:
        computed = wf.plan_hash({k: v for k, v in plan.items() if k != "plan_sha256"})
    except (TypeError, ValueError, RecursionError) as exc:
        raise _plan_invalid("not_json", "plan cannot be hashed: %s" % exc)
    if computed != recorded:
        raise _plan_invalid("hash_mismatch", "plan_sha256 does not match the plan's content",
                            recorded=recorded, computed=computed)
    problems = wf.S.validate(plan, _plan_schema(wf))
    if problems:
        raise _plan_invalid("schema", "plan does not satisfy %s: %s"
                            % (wf.PLAN_SCHEMA_FILE, problems[0]), problems=list(problems[:10]))
    return plan


def plan_step_ids(plan):
    return [s["id"] for s in plan["steps"]]


# ── argument checks (usage errors raise ValueError, like busy_timeout_ms) ───────────────────
_MAX_NAME = 200
MAX_FACT_BYTES = 64 * 1024
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _text(name, value):
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_NAME:
        raise ValueError("%s must be a non-empty string of at most %d characters"
                         % (name, _MAX_NAME))
    return value


def _id_part(name, value):
    part = _SAFE.sub("-", _text(name, value)).strip("-")[:80]
    if not part:
        raise ValueError("%s has no filename-safe characters" % name)
    return part


_TRIGGER_REFUSAL = re.compile(r"(invalid_transition|resource_obligation_open|attempt_sealed|conflict)/([a-z0-9_]+)")


def _map_sql(exc):
    """sqlite3 error -> StoreError. The database's own refusals (triggers, constraints) are
    the backstop behind the application checks and carry the same codes."""
    low = str(exc).lower()
    if "historical_readonly" in low:
        return StoreError("historical_readonly", "a historical run is a record, not state")
    if "terminal_immutable" in low:
        return StoreError("invalid_transition", "a finished attempt cannot be changed or removed")
    # schema v2 triggers raise "<code>/<rule>" (migrations._trigger): the rule names who refused
    m = _TRIGGER_REFUSAL.search(str(exc))
    if m:
        detail = {"rule": m.group(2)}
        if m.group(1) == "resource_obligation_open":
            return StoreError("resource_obligation_open", "the task or run holds a resource obligation "
                              "that is not released (%s)" % m.group(2), detail)
        if m.group(1) == "conflict":  # a replacement of a guarded row (plan 19 A4): the UNIQUE failure's code
            return StoreError("conflict", "already exists: refused by the schema (%s)" % m.group(2), detail)
        if m.group(1) == "attempt_sealed":
            return StoreError("attempt_sealed", "the attempt is sealed: no obligation is opened on it", detail)
        return StoreError("invalid_transition", "refused by the schema (%s)" % m.group(2), detail)
    if isinstance(exc, sqlite3.IntegrityError) and ("unique constraint" in low or "primary key" in low):
        return StoreError("conflict", "already exists: %s" % exc)
    return db.map_error(exc)


def _one(conn, sql, args=()):
    cur = conn.execute(sql, args)
    row = cur.fetchone()
    if row is None:
        return None
    return {d[0]: v for d, v in zip(cur.description, row)}


def _all(conn, sql, args=()):
    cur = conn.execute(sql, args)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


DETAIL_LIMIT = 20  # the bound of every DIAGNOSTIC list (error detail, closure record); never a decision


def _bounded(conn, select, tail, args, order):
    """A diagnostic list that says what it leaves out: `(rows, total, truncated)`. `total` is the
    exact count of every row the query matches (counted in the caller's transaction), `rows` the
    first DETAIL_LIMIT of them in `order`. A decision is made on `total` (or on an existence
    query), never on `rows`: the bound is for people reading an answer, not for the store."""
    total = conn.execute("SELECT COUNT(*) FROM " + tail, args).fetchone()[0]
    rows = _all(conn, "SELECT %s FROM %s ORDER BY %s LIMIT %d" % (select, tail, order, DETAIL_LIMIT),
                args)
    return rows, total, total > DETAIL_LIMIT


def _more(ids, total):
    """The ids of a bounded list for a message: the shown ones, and how many are not."""
    text = ", ".join(ids)
    return text if total <= len(ids) else "%s and %d more" % (text, total - len(ids))


def _unresolved_of_task(conn, task_id):
    """Unresolved effects (`intended`/`unknown`) of EVERY attempt of the task, as
    `(rows, total, truncated)`: the previous executions' uncertainty that keeps a task from
    being handed out again."""
    return _bounded(conn, "e.effect_id, e.attempt_id, e.kind, e.state",
                    "effects e JOIN attempts a ON a.attempt_id = e.attempt_id WHERE a.task_id = ? "
                    "AND e.state IN ('intended','unknown')", (task_id,), "e.intended_at, e.rowid")


_OB_BLOCKING = "o.state IN ('open','held','unknown') AND o.kind <> 'tombstone'"


def _obligations_of(conn, *, task_id=None, run_id=None, retired=False):
    """Blocking resource obligations (the resource may still exist, nobody verified it gone) of a
    task or a run - and, with `retired=True`, retired ones too - as `(rows, total, truncated)`
    (schema v2, plan 7.3). A decision is made on `total`, never on `rows`."""
    col, arg = ("task_id", task_id) if task_id is not None else ("run_id", run_id)
    cond = _OB_BLOCKING if not retired else "((%s) OR o.state = 'retired')" % _OB_BLOCKING
    return _bounded(conn, "o.obligation_id, o.attempt_id, o.kind, o.role, o.name, o.state",
                    "resource_obligations o WHERE o.%s = ? AND %s" % (col, cond), (arg,),
                    "o.opened_at, o.rowid")


def _obligation_gate(conn, operation, *, task_id=None, run_id=None, retired=False):
    """G1-G5 in the API (the same rule the schema's triggers enforce for every other writer): the
    refusal names the obligations, bounded, with the exact total."""
    rows, total, truncated = _obligations_of(conn, task_id=task_id, run_id=run_id, retired=retired)
    if total:
        scope = "task %r" % task_id if task_id is not None else "run %r" % run_id
        raise StoreError("resource_obligation_open",
                         "%s refused: %s holds %d resource obligation(s) that are not released (%s); only a "
                         "verified release (or the runtime's retirement, for an end or a close) discharges them"
                         % (operation, scope, total, _more([r["obligation_id"] for r in rows], total)),
                         {"operation": operation, "task_id": task_id, "run_id": run_id,
                          "obligations": rows, "total": total, "truncated": truncated})


def _unreconciled(conn, *, run_id=None, task_id=None):
    """What an administrative end leaves unreconciled, read in the caller's transaction: attempts
    still `claimed`/`running` (nobody observed their worker stop) and effects still
    `intended`/`unknown` (nobody verified them), for one task or every task of a run. Closing
    never resolves any of it; the closing event carries this record so the close cannot hide it.
    Each list is bounded (DETAIL_LIMIT) but never silently: `<list>_total` is the exact count and
    `<list>_truncated` says whether the list is cut. Every record stays in its table either way."""
    where, arg = ("t.task_id = ?", task_id) if task_id is not None else ("t.run_id = ?", run_id)
    attempts, a_total, a_cut = _bounded(
        conn, "a.attempt_id, a.task_id, a.state",
        "attempts a JOIN tasks t ON t.task_id = a.task_id WHERE %s AND a.state IN "
        "('claimed','running')" % where, (arg,), "a.task_id, a.seq")
    effects, e_total, e_cut = _bounded(
        conn, "e.effect_id, a.task_id, e.attempt_id, e.state",
        "effects e JOIN attempts a ON a.attempt_id = e.attempt_id JOIN tasks t ON "
        "t.task_id = a.task_id WHERE %s AND e.state IN ('intended','unknown')" % where, (arg,),
        "a.task_id, e.intended_at, e.rowid")
    return {"attempts": attempts, "attempts_total": a_total, "attempts_truncated": a_cut,
            "effects": effects, "effects_total": e_total, "effects_truncated": e_cut}


def _nothing_unreconciled():
    """The `_unreconciled` record of a task that never ran."""
    return {"attempts": [], "attempts_total": 0, "attempts_truncated": False,
            "effects": [], "effects_total": 0, "effects_truncated": False}


class _CommitThenRaise(Exception):
    """Raised inside `Store._write` by a refusal that must leave a record: the transaction
    commits what was written so far, then `error` is raised to the caller. Used once, for an
    expired lease found by its holder - the expiry is persisted, the mutation is refused."""

    def __init__(self, error):
        super().__init__(str(error))
        self.error = error


def _int(name, value, low, high):
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError("%s must be an integer in %d..%d" % (name, low, high))
    return value


def _add_seconds(ts, seconds):
    return format_ts(parse_ts(ts) + datetime.timedelta(seconds=seconds))

# ── runtime events (WF-005 Event.to_json(), AC-5.1) ─────────────────────────────────────────
MAX_EVENT_BYTES = 256 * 1024
_EVENT_KEYS = frozenset({"seq", "type", "execution_id", "session_id", "at", "source", "data"})
_EVENT_TYPES = frozenset({"session_started", "message", "tool_call", "tool_result",
                          "permission_decision", "usage", "error", "session_ended"})
# only these may carry `source: adapter` (an adapter reports what it observed, never a message
# or a tool call it did not read); the terminal states a session_ended may name
_ADAPTER_SOURCED = frozenset({"error", "session_ended"})
_END_STATES = frozenset({"succeeded", "failed", "cancelled", "timed_out", "interrupted"})
_EVENT_AT = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$")


def _check_event(event):
    """The envelope of an event, checked the way runtime.schema.json#/$defs/event checks it
    (this package cannot import the adapter tree it is shipped without). A malformed event is a
    usage error (`ValueError`), never recorded. `source` is stored as given - the store never
    rewrites who observed an event. Returns the canonical text and its fingerprint."""
    def bad(why):
        return ValueError("not a WF-005 event: %s" % why)

    if not isinstance(event, dict):
        raise bad("an event is a JSON object")
    if set(event) != _EVENT_KEYS:
        raise bad("keys must be exactly %s (missing %s, unexpected %s)"
                  % (sorted(_EVENT_KEYS), sorted(_EVENT_KEYS - set(event)),
                     sorted(set(event) - _EVENT_KEYS)))
    seq = event["seq"]
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise bad("seq must be an integer >= 0")
    if event["type"] not in _EVENT_TYPES:
        raise bad("unknown type %r" % (event["type"],))
    if not isinstance(event["execution_id"], str) or not event["execution_id"]:
        raise bad("execution_id must be a non-empty string")
    if event["session_id"] is not None and not isinstance(event["session_id"], str):
        raise bad("session_id must be a string or null")
    if not isinstance(event["at"], str) or not _EVENT_AT.match(event["at"]):
        raise bad("at must be a UTC ISO-8601 timestamp ending in Z")
    if event["source"] not in ("harness", "adapter"):
        raise bad("source must be harness or adapter")
    if event["source"] == "adapter" and event["type"] not in _ADAPTER_SOURCED:
        raise bad("only error and session_ended may be sourced by the adapter (an adapter "
                  "never fabricates a harness event)")
    if not isinstance(event["data"], dict):
        raise bad("data must be an object")
    if event["type"] == "session_ended" and event["data"].get("state") not in _END_STATES:
        raise bad("a session_ended names one of %s" % ", ".join(sorted(_END_STATES)))
    try:
        body = canonical.dumps(event)
    except (TypeError, ValueError, RecursionError) as exc:
        raise bad("not canonical JSON: %s" % exc)
    if len(body.encode("utf-8")) > MAX_EVENT_BYTES:
        raise StoreError("payload_too_large", "an event is capped at %d bytes" % MAX_EVENT_BYTES,
                         {"limit": MAX_EVENT_BYTES, "execution_id": event["execution_id"],
                          "seq": seq})
    return body, canonical.digest(body)


def _object(name, value):
    """A JSON object argument as canonical text (usage error otherwise), capped like a fact."""
    if not isinstance(value, dict):
        raise ValueError("%s must be a JSON object" % name)
    try:
        body = canonical.dumps(value)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("%s is not canonical JSON: %s" % (name, exc))
    if len(body.encode("utf-8")) > MAX_FACT_BYTES:
        raise StoreError("payload_too_large", "%s is capped at %d bytes" % (name, MAX_FACT_BYTES),
                         {"limit": MAX_FACT_BYTES})
    return body



class Store:
    def __init__(self, conn, loc, clock, busy_timeout_ms, permissions):
        self._conn = conn
        self.location = loc
        self.clock = clock
        self.busy_timeout_ms = busy_timeout_ms
        self.permissions = permissions
        self.migrated = False
        self._meta = _meta(conn)
        self._verified_cookie = None  # PRAGMA schema_version at the last contract verification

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
    @contextlib.contextmanager
    def _write(self):
        later = None
        try:
            with db.write(self._conn) as conn:
                self._revalidate(conn)
                try:
                    yield conn
                except _CommitThenRaise as stop:  # commit what was recorded, then refuse
                    later = stop.error
        except sqlite3.Error as exc:
            raise _map_sql(exc)
        if later is not None:
            raise later

    def _revalidate(self, conn):
        """First thing in every write transaction (plan 7.3, M1): the store must still be the schema
        this client speaks. `user_version` other than ours (a newer client migrated it, or someone
        changed it) -> `schema_unsupported`, nothing written; and when `PRAGMA schema_version` moved
        since the last check (any DDL, by anyone), the recorded contract is verified again here, in
        the transaction that is about to write (`store_corrupted` on a missing or altered guard)."""
        have = migrations.user_version(conn)
        if have != migrations.SCHEMA_VERSION:
            raise StoreError("schema_unsupported",
                             "the store is at schema version %d; this client writes %d only"
                             % (have, migrations.SCHEMA_VERSION),
                             {"store_version": have, "client_version": migrations.SCHEMA_VERSION})
        cookie = conn.execute("PRAGMA schema_version").fetchone()[0]
        if cookie != self._verified_cookie:
            migrations.verify_contract(conn)
            self._verified_cookie = cookie

    @contextlib.contextmanager
    def _read(self):
        try:
            with db.read(self._conn) as conn:
                yield conn
        except sqlite3.Error as exc:
            raise _map_sql(exc)

    def _journal(self, conn, at, type_, data, *, run_id=None, task_id=None, attempt_id=None,
                 request_id=None):
        """Append one journal event inside the caller's transaction; returns its id."""
        cur = conn.execute(
            "INSERT INTO journal (at, type, run_id, task_id, attempt_id, request_id, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (at, type_, run_id, task_id, attempt_id, request_id, canonical.dumps(data)))
        return cur.lastrowid

    # ── requests (AC-5.2) ───────────────────────────────────────────────────────────
    @staticmethod
    def _seen(c, request_id, operation, payload):
        """First statement of every mutating transaction. Returns `(fingerprint, recorded)`:
        `recorded` is the stored result of an identical earlier call (the caller returns it and
        writes nothing), or None for a request the store has not answered yet. The same id with
        another operation or other arguments is `conflict`; nothing is written either way."""
        fp = canonical.request_fingerprint(operation, payload)
        row = c.execute("SELECT operation, fingerprint, result FROM requests WHERE request_id = ?",
                        (request_id,)).fetchone()
        if row is None:
            return fp, None
        if row[0] != operation or row[1] != fp:
            raise StoreError("conflict",
                             "request %r was already used for %s with a different payload"
                             % (request_id, "this operation" if row[0] == operation
                                else "a %s call" % row[0]),
                             {"request_id": request_id, "operation": operation,
                              "recorded_operation": row[0]})
        return fp, json.loads(row[2])

    def _remember(self, c, request_id, operation, fp, result):
        """Last statement of a successful mutation, in its transaction: keep the id, the
        fingerprint and the result, pointing at the journal event the call wrote - and journal
        the record itself (`request.recorded`), because the fingerprint and the result exist
        nowhere else and replay (AC-7.1) must be able to rebuild `requests` from the journal.
        The record event carries the run, task and attempt of the call's own event, so a run's
        export holds it."""
        jid = c.execute("SELECT MAX(id) FROM journal WHERE request_id = ?", (request_id,)).fetchone()[0]
        c.execute("INSERT INTO requests (request_id, operation, fingerprint, result, journal_id) "
                  "VALUES (?, ?, ?, ?, ?)", (request_id, operation, fp, canonical.dumps(result), jid))
        at, run_id, task_id, attempt_id = c.execute(
            "SELECT at, run_id, task_id, attempt_id FROM journal WHERE id = ?", (jid,)).fetchone()
        self._journal(c, at, "request.recorded",
                      {"request_id": request_id, "operation": operation, "fingerprint": fp,
                       "result": result, "journal_id": jid},
                      run_id=run_id, task_id=task_id, attempt_id=attempt_id, request_id=request_id)
        return result

    # ── runs ────────────────────────────────────────────────────────────────────────
    def create_run(self, *, request_id, feature, command, plan_path=None, plan_bytes=None,
                   worktree=None):
        """Start a native run bound to a compiled plan (AC-1.1). The plan is validated before
        any transaction - JSON, `workflow-plan/0.1`, its recorded hash equal to workflow.py's
        `plan_hash()` of its content, the plan schema - and refused as `plan_invalid`
        otherwise. Its exact bytes are stored once, by content hash; the run keeps the hash.
        The run id is today's `<UTC ts, ':'->'-'>-<command>-<feature>` plus a random suffix."""
        _text("request_id", request_id)
        _text("feature", feature)
        _text("command", command)
        if (plan_path is None) == (plan_bytes is None):
            raise ValueError("pass exactly one of plan_path and plan_bytes")
        if plan_bytes is not None and not isinstance(plan_bytes, (bytes, bytearray)):
            raise ValueError("plan_bytes must be bytes")
        wf = _workflow()
        raw = bytes(plan_bytes) if plan_bytes is not None \
            else _read_plan_file(plan_path, wf.MAX_JSON_BYTES)
        plan = _validate_plan(raw)
        sha = plan["plan_sha256"]
        payload = {"feature": feature, "command": command, "plan_sha256": canonical.digest(raw),
                   "worktree": worktree}
        worktree = self.worktree if worktree is None else worktree
        with self._write() as c:
            fp, seen = self._seen(c, request_id, "create_run", payload)
            if seen is not None:
                return seen
            now = self.clock.now()
            when = parse_ts(now).strftime("%Y-%m-%dT%H-%M-%SZ")
            stem = "%s-%s-%s" % (when, _id_part("command", command), _id_part("feature", feature))
            run_id = "%s-%s" % (stem, secrets.token_hex(4))
            while c.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone():
                run_id = "%s-%s" % (stem, secrets.token_hex(4))
            provenance = canonical.dumps({"source": plan_path, "definition": plan.get("definition")})
            stored = c.execute(
                "INSERT OR IGNORE INTO plans (plan_sha256, plan_schema, tier, content, provenance, "
                "stored_at) VALUES (?, ?, ?, ?, ?, ?)",
                (sha, plan["plan"], plan["tier"], raw, provenance, now)).rowcount == 1
            c.execute(
                "INSERT INTO runs (run_id, kind, feature, command, plan_sha256, state, "
                "repository_id, worktree, created_at) VALUES (?, 'native', ?, ?, ?, ?, ?, ?, ?)",
                (run_id, feature, command, sha, lifecycle.INITIAL["run"], self.repository_id,
                 worktree, now))
            hooks.point("mid_txn_after_state")
            if stored:
                self._journal(c, now, "plan.stored",
                              {"plan_sha256": sha, "plan_schema": plan["plan"], "tier": plan["tier"],
                               "provenance": json.loads(provenance)},
                              run_id=run_id, request_id=request_id)
            self._journal(c, now, "run.created",
                          {"run_id": run_id, "kind": "native", "feature": feature, "command": command,
                           "plan_sha256": sha, "state": lifecycle.INITIAL["run"],
                           "repository_id": self.repository_id, "worktree": worktree,
                           "created_at": now},
                          run_id=run_id, request_id=request_id)
            hooks.point("mid_txn_after_event")
            return self._remember(c, request_id, "create_run", fp,
                                  {"run_id": run_id, "plan_sha256": sha,
                                   "state": lifecycle.INITIAL["run"]})

    def _run_for_update(self, c, run_id, operation):
        """The run row inside a write transaction, or not_found / historical_readonly."""
        _text("run_id", run_id)
        run = _one(c, "SELECT * FROM runs WHERE run_id = ?", (run_id,))
        if run is None:
            raise StoreError("not_found", "no run %r" % run_id, {"run_id": run_id})
        if run["kind"] == "historical":
            raise StoreError("historical_readonly",
                             "run %r is an imported record; %s is refused" % (run_id, operation),
                             {"run_id": run_id})
        return run

    def add_task(self, *, request_id, run_id, ref, ref_kind):
        """Add a pending task to an open run. A `step` ref must be a step id of the run's own
        stored plan (AC-1.3); a repeat of (run, ref) is a `conflict` (a database constraint)."""
        _text("request_id", request_id)
        _text("ref", ref)
        if ref_kind not in ("step", "task"):
            raise ValueError("ref_kind must be 'step' or 'task'")
        with self._write() as c:
            fp, seen = self._seen(c, request_id, "add_task",
                                  {"run_id": run_id, "ref": ref, "ref_kind": ref_kind})
            if seen is not None:
                return seen
            run = self._run_for_update(c, run_id, "add_task")
            if run["state"] != "open":
                raise StoreError("invalid_transition",
                                 "run %r is %s; tasks are added to open runs only"
                                 % (run_id, run["state"]),
                                 {"entity": "run", "id": run_id, "state": run["state"],
                                  "operation": "add_task"})
            if ref_kind == "step":
                content = c.execute("SELECT content FROM plans WHERE plan_sha256 = ?",
                                    (run["plan_sha256"],)).fetchone()
                steps = plan_step_ids(json.loads(bytes(content[0]).decode("utf-8")))
                if ref not in steps:
                    raise StoreError("not_found", "step %r is not in the run's plan %s"
                                     % (ref, run["plan_sha256"][:12]),
                                     {"run_id": run_id, "ref": ref, "plan_sha256": run["plan_sha256"]})
            now = self.clock.now()
            task_id = "task-" + uuid.uuid4().hex
            c.execute(
                "INSERT INTO tasks (task_id, run_id, ref, ref_kind, state) VALUES (?, ?, ?, ?, ?)",
                (task_id, run_id, ref, ref_kind, lifecycle.INITIAL["task"]))
            hooks.point("mid_txn_after_state")
            self._journal(c, now, "task.added",
                          {"task_id": task_id, "run_id": run_id, "ref": ref, "ref_kind": ref_kind,
                           "state": lifecycle.INITIAL["task"]},
                          run_id=run_id, task_id=task_id, request_id=request_id)
            hooks.point("mid_txn_after_event")
            return self._remember(c, request_id, "add_task", fp,
                                  {"task_id": task_id, "state": lifecycle.INITIAL["task"]})

    def record_fact(self, *, request_id, run_id, kind, data):
        """Record a trace fact (verdict, fix round, ...) for the v3 export. A fact is an event
        on the journal - there is no table for it; it changes no state. Refused on a closed
        run (the trace is written before the close it is judged by)."""
        _text("request_id", request_id)
        if kind not in lifecycle.FACT_KINDS:
            raise ValueError("kind must be one of %s" % ", ".join(lifecycle.FACT_KINDS))
        if not isinstance(data, dict):
            raise ValueError("data must be a JSON object")
        try:
            body = canonical.dumps(data)
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError("data is not canonical JSON: %s" % exc)
        if len(body.encode("utf-8")) > MAX_FACT_BYTES:
            raise StoreError("payload_too_large",
                             "a fact is capped at %d bytes" % MAX_FACT_BYTES, {"limit": MAX_FACT_BYTES})
        with self._write() as c:
            fp, seen = self._seen(c, request_id, "record_fact",
                                  {"run_id": run_id, "kind": kind, "data": data})
            if seen is not None:
                return seen
            run = self._run_for_update(c, run_id, "record_fact")
            if lifecycle.is_terminal("run", run["state"]):
                raise StoreError("invalid_transition",
                                 "run %r is closed; facts are recorded before the close" % run_id,
                                 {"entity": "run", "id": run_id, "state": run["state"],
                                  "operation": "record_fact"})
            jid = self._journal(c, self.clock.now(), "fact.recorded", {"kind": kind, "data": data},
                                run_id=run_id, request_id=request_id)
            hooks.point("mid_txn_after_event")
            return self._remember(c, request_id, "record_fact", fp,
                                  {"run_id": run_id, "kind": kind, "journal_id": jid})

    def close_run(self, *, request_id, run_id, result):
        """open -> closed with a result. Refused while any task is not terminal: the run's
        outcome is not decided while work is outstanding (`invalid_transition`, listing them)."""
        _text("request_id", request_id)
        if result not in lifecycle.RUN_RESULTS:
            raise ValueError("result must be one of %s" % ", ".join(lifecycle.RUN_RESULTS))
        with self._write() as c:
            fp, seen = self._seen(c, request_id, "close_run", {"run_id": run_id, "result": result})
            if seen is not None:
                return seen
            run = self._run_for_update(c, run_id, "close_run")
            if run["state"] != "open":
                raise StoreError("invalid_transition",
                                 "run %r is %s; only an open run is closed here (a run in "
                                 "recovery leaves it through recovery and resolve)"
                                 % (run_id, run["state"]),
                                 {"entity": "run", "id": run_id, "from": run["state"], "to": "closed"})
            lifecycle.check("run", "open", "closed", ref=run_id)
            _obligation_gate(c, "close_run", run_id=run_id)  # G5
            terminal = sorted(lifecycle.TERMINAL["task"])
            outstanding, total, truncated = _bounded(
                c, "task_id, ref, state",
                "tasks WHERE run_id = ? AND state NOT IN (%s)" % ",".join("?" * len(terminal)),
                [run_id] + terminal, "rowid")
            if total:
                raise StoreError("invalid_transition",
                                 "run %r still has tasks that are not finished" % run_id,
                                 {"entity": "run", "id": run_id, "from": "open", "to": "closed",
                                  "open_tasks": outstanding, "total": total,
                                  "truncated": truncated})
            now = self.clock.now()
            c.execute("UPDATE runs SET state = 'closed', result = ?, closed_at = ? "
                      "WHERE run_id = ? AND state = 'open'", (result, now, run_id))
            hooks.point("mid_txn_after_state")
            payload = {"run_id": run_id, "from": "open", "to": "closed", "result": result,
                       "closed_at": now}
            left = _unreconciled(c, run_id=run_id)  # tasks ended administratively keep these
            if left["attempts_total"] or left["effects_total"]:
                payload["unreconciled"] = left
            self._journal(c, now, "run.closed", payload, run_id=run_id, request_id=request_id)
            hooks.point("mid_txn_after_event")
            return self._remember(c, request_id, "close_run", fp,
                                  {"run_id": run_id, "state": "closed", "result": result,
                                   "closed_at": now})

    # ── leases and fencing (AC-4.x) ─────────────────────────────────────────────────
    # A lease is the (holder, token, expiry) on the task row. Claim grants one; every later
    # mutation by the holder presents holder and token and is checked against the row inside
    # its own write transaction, so there is no window between "still mine" and the write.
    # Expiry is only ever *detected* here, by the holder's own next call: the task moves to
    # recovery_required(lease_expired) and the call is refused. Nothing in this section
    # creates an attempt on expiry, releases a lease, or makes a task ready - that is
    # reconciliation's, and a new attempt is a caller's `claim` from `ready`.
    # The heartbeat cadence is the runner's: the recommended interval is one third of the
    # duration (default 900 s -> every 300 s); the store schedules nothing.

    @staticmethod
    def _duration(value):
        return _int("duration_s", value, 1, lifecycle.MAX_LEASE_S)

    def _task_for_update(self, c, task_id, operation):
        """The task row inside a write transaction (not_found / historical_readonly)."""
        _text("task_id", task_id)
        task = _one(c, "SELECT * FROM tasks WHERE task_id = ?", (task_id,))
        if task is None:
            raise StoreError("not_found", "no task %r" % task_id, {"task_id": task_id})
        self._run_for_update(c, task["run_id"], operation)
        return task

    def _holder_check(self, c, task_id, holder, token, operation, now, request_id):
        """The one gate every holder mutation passes, in the mutation's own transaction.

        1. holder and token must be the task's current lease, else `stale_lease` (one code:
           the caller does not own the lease; it does not say who does);
        2. a task still `claimed`/`running` whose lease has expired (now >= expires_at) is
           moved to recovery_required(lease_expired) and the call is refused `lease_expired`;
           the move is committed, the mutation is not;
        3. a task already in recovery_required for lease_expired answers `lease_expired` again,
           writing nothing; any other state means the lease no longer applies: `stale_lease`.
        Returns the task row when the lease is valid."""
        _text("holder", holder)
        _int("token", token, 0, 2 ** 62)
        task = self._task_for_update(c, task_id, operation)
        if task["lease_holder"] != holder or task["lease_token"] != token:
            raise StoreError("stale_lease", "%s refused: not the current lease on task %r"
                             % (operation, task_id), {"task_id": task_id, "operation": operation})
        expired = task["lease_expires_at"] is not None and now >= task["lease_expires_at"]
        if task["state"] in ("claimed", "running"):
            if not expired:
                return task
            attempt = _one(c, "SELECT attempt_id FROM attempts WHERE task_id = ? "
                              "AND fence_token = ?", (task_id, token))
            lifecycle.check("task", task["state"], "recovery_required", "lease_expired", ref=task_id)
            c.execute("UPDATE tasks SET state = 'recovery_required', state_reason = 'lease_expired' "
                      "WHERE task_id = ? AND state = ?", (task_id, task["state"]))
            hooks.point("mid_txn_after_state")
            self._journal(c, now, "task.lease_expired",
                          {"task_id": task_id, "run_id": task["run_id"],
                           "attempt_id": attempt["attempt_id"] if attempt else None,
                           "holder": holder, "token": token, "expires_at": task["lease_expires_at"],
                           "detected_at": now, "detected_by": operation, "from": task["state"],
                           "to": "recovery_required", "reason": "lease_expired"},
                          run_id=task["run_id"], task_id=task_id,
                          attempt_id=attempt["attempt_id"] if attempt else None,
                          request_id=request_id)
            hooks.point("mid_txn_after_event")
            raise _CommitThenRaise(self._expired_error(task_id, task, operation))
        if task["state"] == "recovery_required" and task["state_reason"] == "lease_expired":
            raise self._expired_error(task_id, task, operation)
        raise StoreError("stale_lease", "%s refused: task %r is %s and the lease no longer applies"
                         % (operation, task_id, task["state"]),
                         {"task_id": task_id, "operation": operation})

    @staticmethod
    def _expired_error(task_id, task, operation):
        return StoreError("lease_expired",
                          "%s refused: the lease on task %r expired at %s; the task needs "
                          "reconciliation" % (operation, task_id, task["lease_expires_at"]),
                          {"task_id": task_id, "operation": operation,
                           "expires_at": task["lease_expires_at"]})

    def claim(self, *, request_id, task_id, holder, duration_s=lifecycle.DEFAULT_LEASE_S,
              worktree=None):
        """Grant a lease and open a new attempt, from `pending` or `ready` only (AC-4.1).
        The fencing token is the task's `fence_counter` + 1: strictly greater than every token
        ever issued for the task, never reused. A task that is still `claimed`/`running` is
        refused even when its lease has expired - that needs reconciliation, not a second
        owner (AC-4.3) - and the refusal records nothing. A task with an unresolved effect
        (`intended`/`unknown`) on any earlier attempt is refused too (`effect_unresolved`),
        whatever state it is in: the claim is the last gate before a second execution."""
        _text("request_id", request_id)
        _text("holder", holder)
        self._duration(duration_s)
        with self._write() as c:
            fp, seen = self._seen(c, request_id, "claim",
                                  {"task_id": task_id, "holder": holder, "duration_s": duration_s,
                                   "worktree": worktree})
            if seen is not None:
                return seen
            task = self._task_for_update(c, task_id, "claim")
            run = _one(c, "SELECT state FROM runs WHERE run_id = ?", (task["run_id"],))
            if run["state"] != "open":
                raise StoreError("invalid_transition",
                                 "run %r is %s; tasks are claimed in open runs only"
                                 % (task["run_id"], run["state"]),
                                 {"entity": "run", "id": task["run_id"], "state": run["state"],
                                  "operation": "claim"})
            now = self.clock.now()
            if task["state"] in ("claimed", "running"):
                expired = task["lease_expires_at"] is not None and now >= task["lease_expires_at"]
                raise StoreError(
                    "invalid_transition",
                    "task %r is %s%s" % (task_id, task["state"],
                                        " and its lease expired: it needs reconciliation, not "
                                        "a new claim" if expired else " under a live lease"),
                    {"entity": "task", "id": task_id, "from": task["state"], "to": "claimed",
                     "lease_expired": expired})
            lifecycle.check("task", task["state"], "claimed", ref=task_id)
            _obligation_gate(c, "claim", task_id=task_id, retired=True)  # G1: retirement authorizes no new attempt
            # the final dispatch boundary (AC-6.4): whatever made the task eligible, it is not
            # handed out again while an effect of ANY earlier attempt of it is unresolved. A
            # database query over the whole task in this transaction, never a list a caller built.
            unresolved, total, truncated = _unresolved_of_task(c, task_id)
            if total:
                raise StoreError(
                    "invalid_transition",
                    "task %r has effects from a previous attempt whose outcome is not decided "
                    "(%s); it is not claimed again until each is decided"
                    % (task_id, _more([e["effect_id"] for e in unresolved], total)),
                    {"entity": "task", "id": task_id, "from": task["state"], "to": "claimed",
                     "reason": "effect_unresolved", "effects": unresolved, "total": total,
                     "truncated": truncated})
            token = task["fence_counter"] + 1
            seq = c.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM attempts WHERE task_id = ?",
                            (task_id,)).fetchone()[0]
            attempt_id = "attempt-" + uuid.uuid4().hex
            expires_at = _add_seconds(now, duration_s)
            worktree = self.worktree if worktree is None else worktree
            c.execute(
                "INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (attempt_id, task_id, seq, token, lifecycle.INITIAL["attempt"], now))
            moved = c.execute(
                "UPDATE tasks SET state = 'claimed', state_reason = NULL, fence_counter = ?, "
                "lease_holder = ?, lease_token = ?, lease_worktree = ?, lease_acquired_at = ?, "
                "lease_expires_at = ? WHERE task_id = ? AND state = ? AND fence_counter = ?",
                (token, holder, token, worktree, now, expires_at, task_id, task["state"],
                 task["fence_counter"])).rowcount
            if moved != 1:  # cannot happen under BEGIN IMMEDIATE; never write a half claim
                raise StoreError("conflict", "task %r changed during the claim" % task_id)
            hooks.point("mid_txn_after_state")
            self._journal(c, now, "task.claimed",
                          {"task_id": task_id, "run_id": task["run_id"], "attempt_id": attempt_id,
                           "seq": seq, "token": token, "holder": holder, "worktree": worktree,
                           "duration_s": duration_s, "acquired_at": now, "expires_at": expires_at,
                           "from": task["state"], "to": "claimed"},
                          run_id=task["run_id"], task_id=task_id, attempt_id=attempt_id,
                          request_id=request_id)
            hooks.point("mid_txn_after_event")
            result = self._remember(c, request_id, "claim", fp,
                                    {"attempt_id": attempt_id, "seq": seq, "token": token,
                                     "expires_at": expires_at})
        hooks.point("after_claim_commit")  # the lease is durable; nothing is bound yet
        return result

    def renew(self, *, request_id, task_id, holder, token, duration_s=None):
        """Extend the lease to now + duration; the token is kept (AC-4.1). Holder, token and
        expiry are checked in the same transaction (AC-4.2). `duration_s=None` renews by the
        duration the lease was claimed with. An expired lease is never renewed, even by its
        owner: the task moves to recovery_required(lease_expired) and this raises
        `lease_expired` (AC-10.11)."""
        _text("request_id", request_id)
        if duration_s is not None:
            self._duration(duration_s)
        with self._write() as c:
            fp, seen = self._seen(c, request_id, "renew",
                                  {"task_id": task_id, "holder": holder, "token": token,
                                   "duration_s": duration_s})
            if seen is not None:
                return seen
            now = self.clock.now()
            task = self._holder_check(c, task_id, holder, token, "renew", now,
                                      request_id)
            attempt = _one(c, "SELECT attempt_id FROM attempts WHERE task_id = ? AND fence_token = ?",
                           (task_id, token))
            if duration_s is None:
                claim = c.execute(
                    "SELECT data FROM journal WHERE run_id = ? AND task_id = ? AND attempt_id = ? "
                    "AND type = 'task.claimed' ORDER BY id DESC LIMIT 1",
                    (task["run_id"], task_id, attempt["attempt_id"])).fetchone()
                duration_s = json.loads(claim[0])["duration_s"]
            expires_at = _add_seconds(now, duration_s)
            c.execute("UPDATE tasks SET lease_expires_at = ? WHERE task_id = ? AND lease_holder = ? "
                      "AND lease_token = ?", (expires_at, task_id, holder, token))
            hooks.point("mid_txn_after_state")
            self._journal(c, now, "task.renewed",
                          {"task_id": task_id, "run_id": task["run_id"],
                           "attempt_id": attempt["attempt_id"], "holder": holder, "token": token,
                           "duration_s": duration_s, "renewed_at": now, "expires_at": expires_at},
                          run_id=task["run_id"], task_id=task_id, attempt_id=attempt["attempt_id"],
                          request_id=request_id)
            hooks.point("mid_txn_after_event")
            return self._remember(c, request_id, "renew", fp, {"expires_at": expires_at})

    def bind_execution(self, *, request_id, task_id, holder, token, execution_id, session_id=None):
        """Record the harness execution of the claimed attempt and start it: task and attempt
        `claimed -> running`. `holder` is required in addition to the plan's `token`: AC-4.2
        has every holder mutation check holder, token and expiry."""
        _text("request_id", request_id)
        _text("execution_id", execution_id)
        if session_id is not None:
            _text("session_id", session_id)
        with self._write() as c:
            fp, seen = self._seen(c, request_id, "bind_execution",
                                  {"task_id": task_id, "holder": holder, "token": token,
                                   "execution_id": execution_id, "session_id": session_id})
            if seen is not None:
                return seen
            now = self.clock.now()
            task = self._holder_check(c, task_id, holder, token, "bind_execution", now,
                                      request_id)
            lifecycle.check("task", task["state"], "running", ref=task_id)
            attempt = _one(c, "SELECT attempt_id, state FROM attempts WHERE task_id = ? "
                              "AND fence_token = ?", (task_id, token))
            lifecycle.check("attempt", attempt["state"], "running", ref=attempt["attempt_id"])
            c.execute("INSERT INTO executions (execution_id, attempt_id, session_id, last_seq, "
                      "bound_at) VALUES (?, ?, ?, -1, ?)",
                      (execution_id, attempt["attempt_id"], session_id, now))
            c.execute("UPDATE attempts SET state = 'running' WHERE attempt_id = ?",
                      (attempt["attempt_id"],))
            c.execute("UPDATE tasks SET state = 'running' WHERE task_id = ?", (task_id,))
            hooks.point("mid_txn_after_state")
            self._journal(c, now, "execution.bound",
                          {"task_id": task_id, "run_id": task["run_id"],
                           "attempt_id": attempt["attempt_id"], "execution_id": execution_id,
                           "session_id": session_id, "bound_at": now, "from": "claimed",
                           "to": "running"},
                          run_id=task["run_id"], task_id=task_id, attempt_id=attempt["attempt_id"],
                          request_id=request_id)
            hooks.point("mid_txn_after_event")
            return self._remember(c, request_id, "bind_execution", fp, {"state": "running"})

    def complete(self, *, request_id, task_id, holder, token, outcome, detail=None):
        """Record the caller's task outcome - `succeeded|failed|cancelled` - on a running
        attempt and release the lease. This is the caller's verdict on the task, never the
        harness's: `executions.harness_state` is not written here (AC-3.4)."""
        _text("request_id", request_id)
        if outcome not in lifecycle.COMPLETE_OUTCOMES:
            raise ValueError("outcome must be one of %s" % ", ".join(lifecycle.COMPLETE_OUTCOMES))
        if detail is not None:
            if not isinstance(detail, dict):
                raise ValueError("detail must be a JSON object or None")
            try:
                body = canonical.dumps(detail)
            except (TypeError, ValueError, RecursionError) as exc:
                raise ValueError("detail is not canonical JSON: %s" % exc)
            if len(body.encode("utf-8")) > MAX_FACT_BYTES:
                raise StoreError("payload_too_large",
                                 "a completion detail is capped at %d bytes" % MAX_FACT_BYTES,
                                 {"limit": MAX_FACT_BYTES})
        with self._write() as c:
            fp, seen = self._seen(c, request_id, "complete",
                                  {"task_id": task_id, "holder": holder, "token": token,
                                   "outcome": outcome, "detail": detail})
            if seen is not None:
                return seen
            now = self.clock.now()
            task = self._holder_check(c, task_id, holder, token, "complete", now,
                                      request_id)
            lifecycle.check("task", task["state"], outcome, ref=task_id)
            attempt = _one(c, "SELECT attempt_id, state FROM attempts WHERE task_id = ? "
                              "AND fence_token = ?", (task_id, token))
            lifecycle.check("attempt", attempt["state"], outcome, ref=attempt["attempt_id"])
            _obligation_gate(c, "complete", task_id=task_id)  # G2
            unresolved, total, truncated = _bounded(
                c, "effect_id, kind, state",
                "effects WHERE attempt_id = ? AND state IN ('intended', 'unknown')",
                (attempt["attempt_id"],), "intended_at, rowid")
            if total:
                raise StoreError("invalid_transition",
                                 "task %r has an effect whose outcome is not recorded (%s); "
                                 "confirm it, or let recovery verify it, before completing"
                                 % (task_id, _more([e["effect_id"] for e in unresolved], total)),
                                 {"entity": "task", "id": task_id, "from": task["state"],
                                  "to": outcome, "reason": "effect_unresolved",
                                  "attempt_id": attempt["attempt_id"], "effects": unresolved,
                                  "total": total, "truncated": truncated})
            c.execute("UPDATE attempts SET state = ?, ended_at = ? WHERE attempt_id = ?",
                      (outcome, now, attempt["attempt_id"]))
            c.execute("UPDATE tasks SET state = ?, state_reason = NULL, lease_holder = NULL, "
                      "lease_token = NULL, lease_worktree = NULL, lease_acquired_at = NULL, "
                      "lease_expires_at = NULL WHERE task_id = ?", (outcome, task_id))
            hooks.point("mid_txn_after_state")
            self._journal(c, now, "task.completed",
                          {"task_id": task_id, "run_id": task["run_id"],
                           "attempt_id": attempt["attempt_id"], "outcome": outcome, "detail": detail,
                           "ended_at": now, "from": task["state"], "to": outcome},
                          run_id=task["run_id"], task_id=task_id, attempt_id=attempt["attempt_id"],
                          request_id=request_id)
            hooks.point("mid_txn_after_event")
            result = self._remember(c, request_id, "complete", fp,
                                    {"task_id": task_id, "attempt_id": attempt["attempt_id"],
                                     "outcome": outcome})
        hooks.point("after_complete_commit")  # the outcome is durable; the next task is not claimed
        return result

    # ── external effects (AC-5.3, AC-5.4) ───────────────────────────────────────────
    # The store cannot see an effect; it can only be told one is about to happen and, later,
    # what became of it. `record_effect_intent` commits BEFORE the caller acts, `confirm_effect`
    # after; each is its own short transaction, so no write transaction is ever open while the
    # caller's effect runs (AC-2.10) and another process can write meanwhile. An intent with no
    # outcome is the visible "unknown" a crash leaves; `complete` refuses to bury it, and
    # recovery (T5) verifies the named effect - it never repeats it. The `effect_id` is the
    # caller's, stable across retries, and never derived from (run, task, attempt, type): two
    # commits in one attempt are two effects with two ids (AC-5.4).

    def record_effect_intent(self, *, request_id, task_id, holder, token, effect_id, kind, intent,
                             verification):
        """Persist the intent to perform an external effect on the holder's current attempt
        (claimed or running; holder, token and expiry checked in this transaction). `intent` says
        what is about to be done and `verification` how to tell afterwards whether it happened;
        both are JSON objects. The same `effect_id` with an identical (attempt, kind, intent,
        verification) is the same effect: nothing is written and its current state is returned
        (so a caller that crashed and restarted learns `done` rather than doing it twice); the
        same id with anything else is `conflict`."""
        _text("request_id", request_id)
        _text("effect_id", effect_id)
        _text("kind", kind)
        intent_json = _object("intent", intent)
        verification_json = _object("verification", verification)
        payload = {"task_id": task_id, "holder": holder, "token": token, "effect_id": effect_id,
                   "kind": kind, "intent": intent, "verification": verification}
        with self._write() as c:
            fp, seen = self._seen(c, request_id, "record_effect_intent", payload)
            if seen is not None:
                return seen
            now = self.clock.now()
            task = self._holder_check(c, task_id, holder, token, "record_effect_intent", now,
                                      request_id)
            attempt = _one(c, "SELECT attempt_id FROM attempts WHERE task_id = ? AND fence_token = ?",
                           (task_id, token))
            efp = canonical.fingerprint({"attempt_id": attempt["attempt_id"], "kind": kind,
                                         "intent": intent, "verification": verification})
            existing = _one(c, "SELECT attempt_id, state, fingerprint FROM effects WHERE effect_id = ?",
                            (effect_id,))
            if existing is not None:
                if existing["fingerprint"] != efp:
                    raise StoreError("conflict",
                                     "effect %r was already recorded with a different intent "
                                     "(or for another attempt)" % effect_id,
                                     {"effect_id": effect_id, "attempt_id": attempt["attempt_id"],
                                      "recorded_attempt_id": existing["attempt_id"]})
                return {"effect_id": effect_id, "attempt_id": existing["attempt_id"],
                        "state": existing["state"]}
            c.execute("INSERT INTO effects (effect_id, attempt_id, kind, intent, verification, "
                      "fingerprint, state, intended_at) VALUES (?, ?, ?, ?, ?, ?, 'intended', ?)",
                      (effect_id, attempt["attempt_id"], kind, intent_json, verification_json,
                       efp, now))
            hooks.point("mid_txn_after_state")
            self._journal(c, now, "effect.intended",
                          {"effect_id": effect_id, "task_id": task_id, "run_id": task["run_id"],
                           "attempt_id": attempt["attempt_id"], "kind": kind, "intent": intent,
                           "verification": verification, "fingerprint": efp, "intended_at": now,
                           "state": "intended"},
                          run_id=task["run_id"], task_id=task_id, attempt_id=attempt["attempt_id"],
                          request_id=request_id)
            hooks.point("mid_txn_after_event")
            return self._remember(c, request_id, "record_effect_intent", fp,
                                  {"effect_id": effect_id, "attempt_id": attempt["attempt_id"],
                                   "state": "intended"})

    def confirm_effect(self, *, request_id, task_id, holder, token, effect_id, outcome, evidence):
        """Record what became of an intended effect: `done` or `not_done`, with the evidence
        (a JSON object) the caller observed. Holder, token and expiry are checked; the effect
        must be one of the holder's current attempt. Confirming an effect that is already
        resolved the same way, with the same evidence, changes nothing; resolved any other way is
        `conflict` - an outcome is recorded once."""
        _text("request_id", request_id)
        _text("effect_id", effect_id)
        if outcome not in ("done", "not_done"):
            raise ValueError("outcome must be 'done' or 'not_done'")
        evidence_json = _object("evidence", evidence)
        payload = {"task_id": task_id, "holder": holder, "token": token, "effect_id": effect_id,
                   "outcome": outcome, "evidence": evidence}
        with self._write() as c:
            fp, seen = self._seen(c, request_id, "confirm_effect", payload)
            if seen is not None:
                return seen
            now = self.clock.now()
            task = self._holder_check(c, task_id, holder, token, "confirm_effect", now, request_id)
            attempt = _one(c, "SELECT attempt_id FROM attempts WHERE task_id = ? AND fence_token = ?",
                           (task_id, token))
            effect = _one(c, "SELECT * FROM effects WHERE effect_id = ? AND attempt_id = ?",
                          (effect_id, attempt["attempt_id"]))
            if effect is None:
                raise StoreError("not_found", "no effect %r on attempt %s" % (effect_id,
                                                                              attempt["attempt_id"]),
                                 {"effect_id": effect_id, "attempt_id": attempt["attempt_id"]})
            result = {"effect_id": effect_id, "attempt_id": attempt["attempt_id"], "state": outcome}
            if effect["state"] != "intended":
                if effect["state"] == outcome and effect["evidence"] == evidence_json:
                    return result
                raise StoreError("conflict",
                                 "effect %r is already %s; its outcome is recorded once"
                                 % (effect_id, effect["state"]),
                                 {"effect_id": effect_id, "state": effect["state"]})
            c.execute("UPDATE effects SET state = ?, evidence = ?, resolved_at = ? "
                      "WHERE effect_id = ? AND state = 'intended'",
                      (outcome, evidence_json, now, effect_id))
            hooks.point("mid_txn_after_state")
            self._journal(c, now, "effect.confirmed",
                          {"effect_id": effect_id, "task_id": task_id, "run_id": task["run_id"],
                           "attempt_id": attempt["attempt_id"], "from": "intended", "to": outcome,
                           "evidence": evidence, "resolved_at": now},
                          run_id=task["run_id"], task_id=task_id, attempt_id=attempt["attempt_id"],
                          request_id=request_id)
            hooks.point("mid_txn_after_event")
            return self._remember(c, request_id, "confirm_effect", fp, result)

    # ── runtime events (AC-5.1) ─────────────────────────────────────────────────────
    def ingest_event(self, *, event):
        """Record one WF-005 event, keyed by (`execution_id`, `seq`); `{"recorded": bool}`.

        * the key is already recorded: identical payload -> `recorded: False`, nothing written;
          a different payload -> `conflict`;
        * a new key must have `seq` > the execution's `last_seq` (gaps are allowed - the store
          records what it is given - going backwards is not), else `conflict`;
        * the first `session_ended` is the terminal: it sets `executions.harness_state`, once.
          Anything ingested after it - another `session_ended`, a late message - is recorded
          as evidence (journal role `after_terminal`) and changes no state: there is never a
          second terminal. `source` is stored exactly as given;
        * no lease is involved: an event is the harness's fact, not a holder's mutation, and it
          is accepted after the attempt has ended. It touches neither task nor attempt state -
          the harness's fact and the caller's outcome are never merged (AC-3.4)."""
        body, fp = _check_event(event)
        key = (event["execution_id"], event["seq"])
        with self._write() as c:
            ex = _one(c, "SELECT e.last_seq, e.harness_state, e.attempt_id, a.task_id, t.run_id "
                         "FROM executions e JOIN attempts a ON a.attempt_id = e.attempt_id "
                         "JOIN tasks t ON t.task_id = a.task_id WHERE e.execution_id = ?", (key[0],))
            if ex is None:
                raise StoreError("not_found", "no execution %r is bound" % key[0],
                                 {"execution_id": key[0]})
            row = c.execute("SELECT fingerprint FROM runtime_events WHERE execution_id = ? AND seq = ?",
                            key).fetchone()
            if row is not None:
                if row[0] == fp:
                    return {"recorded": False}
                raise StoreError("conflict",
                                 "event (%s, %d) was already recorded with a different payload" % key,
                                 {"execution_id": key[0], "seq": key[1]})
            if key[1] <= ex["last_seq"]:
                raise StoreError("conflict",
                                 "seq %d is not beyond the last recorded seq %d of execution %r"
                                 % (key[1], ex["last_seq"], key[0]),
                                 {"execution_id": key[0], "seq": key[1], "last_seq": ex["last_seq"]})
            ended = event["type"] == "session_ended"
            role = "after_terminal" if ex["harness_state"] is not None \
                else "terminal" if ended else "event"
            now = self.clock.now()
            data = {"execution_id": key[0], "seq": key[1], "event_type": event["type"],
                    "source": event["source"], "at": event["at"], "fingerprint": fp, "role": role,
                    "attempt_id": ex["attempt_id"]}
            if role == "terminal":
                data["harness_state"] = event["data"]["state"]
            jid = self._journal(c, now, "execution.event", data, run_id=ex["run_id"],
                                task_id=ex["task_id"], attempt_id=ex["attempt_id"])
            c.execute("INSERT INTO runtime_events (execution_id, seq, fingerprint, payload, "
                      "journal_id) VALUES (?, ?, ?, ?, ?)", (key[0], key[1], fp, body, jid))
            if role == "terminal":
                c.execute("UPDATE executions SET last_seq = ?, harness_state = ? "
                          "WHERE execution_id = ? AND harness_state IS NULL",
                          (key[1], event["data"]["state"], key[0]))
            else:
                c.execute("UPDATE executions SET last_seq = ? WHERE execution_id = ?", (key[1], key[0]))
            hooks.point("mid_txn_after_event")
        return {"recorded": True}

    # ── recovery (AC-6.x) ───────────────────────────────────────────────────────────
    def recover(self, *, request_id, session_probe=None, verifier=None, apply=True,
                probe_timeout_s=None, timer=None, requested_plans=None, reconcile_resources=False,
                authorized_by=None):
        """One reconciliation pass over what a crash or an expired lease left in flight (scan,
        ask outside any transaction, record one task per transaction). It classifies and records;
        it never claims, resumes, cancels, dispatches or creates an attempt. `apply=False` is a
        dry run. See `recovery.py` for the probe, verifier and timer protocols. Before its task phases
        it scans the managed-resource obligations of every native run (schema v2) and reports, under
        `report["obligations"]["requires_worker_reconciliation"]`, every attempt that needs the worker's
        fenced `reconcile_attempt`. It never seals or settles them, with or without
        `reconcile_resources=True, authorized_by=...` (which records who authorized resource work):
        the worker protocol is the only sealing path for such attempts (plan 19 A2)."""
        from . import recovery
        return recovery.reconcile(self, request_id=request_id, session_probe=session_probe,
                                  verifier=verifier, apply=apply, probe_timeout_s=probe_timeout_s,
                                  timer=timer, requested_plans=requested_plans,
                                  reconcile_resources=reconcile_resources, authorized_by=authorized_by)

    def resolve(self, *, request_id, resolved_by, decision, note=None, task_id=None, run_id=None,
                effects=None, result=None, attempt=None):
        """The explicit human decision on a task or run waiting in `needs_human` /
        `recovery_required`, recording who and why. From `recovery_required` a person can only
        end things administratively (task `failed|cancelled`, run `closed`); `ready` / `open`
        come from `recover`, or from `needs_human` with every uncertainty addressed (`attempt=
        "lost"` for an attempt still open, `effects` for every unresolved intent). See
        `recovery.resolve`."""
        from . import recovery
        return recovery.resolve(self, request_id=request_id, resolved_by=resolved_by,
                                decision=decision, note=note, task_id=task_id, run_id=run_id,
                                effects=effects, result=result, attempt=attempt)

    def replay(self, run_id=None):
        """Replay the journal (one run's, or the whole store's) into an empty in-memory database
        and compare every materialized row with the store's own, in one read snapshot (AC-7.1).
        `{"identical", "differences", "problems", "events"}`; nothing is written. `not_found`
        for a run the store has neither a row nor a journal event for."""
        from . import replay
        if run_id is not None:
            _text("run_id", run_id)
        with self._read() as c:
            if run_id is not None and c.execute(
                    "SELECT 1 FROM runs WHERE run_id = ? UNION ALL SELECT 1 FROM journal "
                    "WHERE run_id = ? LIMIT 1", (run_id, run_id)).fetchone() is None:
                raise StoreError("not_found", "no run %r" % run_id, {"run_id": run_id})
            return replay.verify(c, run_id)

    # ── exports (AC-7.2 - AC-7.4): derived files, never read back ───────────────────
    def _store_files(self):
        base = self.location.path
        return (base, base + "-wal", base + "-shm")

    def export_jsonl(self, run_id, path):
        """Publish the run's journal as deterministic JSONL (see export.py), read in ONE read
        transaction: the file is a consistent prefix of the journal, whatever other processes
        write meanwhile. Any run, open or closed. Atomic: the previous file or the new one."""
        from . import export, replay
        _text("run_id", run_id)
        with self._read() as c:
            run = _one(c, "SELECT run_id, kind, plan_sha256, provenance FROM runs WHERE run_id = ?",
                       (run_id,))
            if run is None:
                raise StoreError("not_found", "no run %r" % run_id, {"run_id": run_id})
            rec = replay.load(c, run_id, with_plans=False)
            version = migrations.user_version(c)
        header = {"format": export.JSONL_FORMAT, "schema_version": version, "run_id": run_id,
                  "plan_sha256": run["plan_sha256"], "kind": run["kind"]}
        if run["kind"] == "historical":  # provenance travels with the record (AC-8.3, AC-8.6)
            header["provenance"] = export.export_provenance(json.loads(run["provenance"]))
        data = export.jsonl_bytes(header, rec["journal"], rec["runtime_events"])
        out = export.publish(path, data, self._store_files())
        return export.published(run_id, out, data, events=len(rec["journal"]),
                                runtime_events=len(rec["runtime_events"]),
                                last_journal_id=rec["journal"][-1]["id"] if rec["journal"] else None)

    def export_trace(self, run_id, path):
        """Publish a closed native run as a `wellforge-run/v3` trace built from the run row and
        its recorded facts; whatever was not recorded is absent. An open run is `run_open`. A
        historical run is published as its stored original bytes, unchanged, once their hash
        matches the recorded one (`store_corrupted` otherwise).
        Returns the path, size, hash and the facts the v3 mapping could not use (`skipped`)."""
        from . import export, replay
        _text("run_id", run_id)
        with self._read() as c:
            run = _one(c, "SELECT * FROM runs WHERE run_id = ?", (run_id,))
            if run is None:
                raise StoreError("not_found", "no run %r" % run_id, {"run_id": run_id})
            if run["kind"] != "historical":
                export.refuse_open(run)
            rec = replay.load(c, run_id, with_plans=False)
        if run["kind"] == "historical":  # the record itself, after its hash is checked (AC-8.6)
            from . import importer
            raw, prov = importer.original(run, rec["journal"])
            out = export.publish(path, raw, self._store_files() + importer.source_files(self, prov))
            return export.published(run_id, out, raw, original=True,
                                    provenance=export.export_provenance(prov), skipped=[])
        facts = [ev for ev in rec["journal"] if ev["type"] == "fact.recorded"]
        trace, skipped = export.trace_object(run, facts)
        data = export.trace_bytes(trace)
        out = export.publish(path, data, self._store_files())
        return export.published(run_id, out, data, skipped=skipped)

    def import_trace(self, path, *, request_id):
        """Import a run trace (v1, v2 or v3) as a historical, read-only run: its original
        bytes, hash, schema, source and import time, plus its own facts flagged historical;
        no task, attempt, execution or event the trace does not contain (see importer.py).
        The same bytes again return the existing run, nothing written (`imported: False`); the
        same run id with other bytes is `conflict`; a trace that is too large, nested too deeply,
        not UTF-8 JSON, of an unknown schema or of a shape run-report.py rejects is `trace_invalid`.
        The source file is only read."""
        from . import importer
        return importer.import_trace(self, path, request_id=request_id)

    def get_run(self, run_id):
        """A run's row with its tasks (insertion order). `not_found` if there is none."""
        _text("run_id", run_id)
        with self._read() as c:
            run = _one(c, "SELECT * FROM runs WHERE run_id = ?", (run_id,))
            if run is None:
                raise StoreError("not_found", "no run %r" % run_id, {"run_id": run_id})
            run["tasks"] = _all(c, "SELECT * FROM tasks WHERE run_id = ? ORDER BY rowid", (run_id,))
        return run

    def get_plan(self, plan_sha256):
        """The stored plan's exact bytes. `not_found` if the store has no such plan."""
        with self._read() as c:
            row = c.execute("SELECT content FROM plans WHERE plan_sha256 = ?",
                            (plan_sha256,)).fetchone()
        if row is None:
            raise StoreError("not_found", "no stored plan %r" % plan_sha256)
        return bytes(row[0])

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


def _permissions_check(perms):
    """The private boundary only (the store directory and its files): unsafe (symlink, foreign
    owner) is `store_inaccessible`, group/other bits are `permissions_loose`. Never both hidden."""
    if perms["unsafe"]:
        return _check("permissions", False, "unsafe: %s; %s" % (
            "; ".join("%s %s" % (u["path"], u["problem"]) for u in perms["unsafe"]),
            "group/other bits on: " + ", ".join(p["path"] for p in perms["loose"])
            if perms["loose"] else "no loose modes"), "store_inaccessible")
    if perms["loose"]:
        return _check("permissions", False, "group/other bits on: %s"
                      % ", ".join(p["path"] for p in perms["loose"]), "permissions_loose")
    return _check("permissions", True, "owner-only")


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
    checks.append(_permissions_check(location.permissions_report(store.location)))
    ok_version = migrations.user_version(conn) == migrations.SCHEMA_VERSION
    schema = _check("schema", ok_version, "version %d" % migrations.user_version(conn))
    if ok_version:
        try:
            migrations.verify_contract(conn)
        except StoreError as e:
            schema = _check("schema", False, e.message, e.code)
    checks.append(schema)
    moved = store._meta.get("store_kind") == "git" and \
        os.path.realpath(store._meta.get("common_dir", "")) != store.location.root
    checks.append(_check("location", not moved,
                         "repository moved since the store was created (id kept)" if moved
                         else store.location.path))
    return {"ok": all(c["ok"] for c in checks), "checks": checks, "info": store.info()}


def _foreign(conn, have):
    try:
        migrations.refuse_foreign(conn, have)
    except StoreError as e:
        return e
    return None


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
    perms = location.permissions_report(loc)
    if perms["unsafe"]:  # a symlinked or foreign boundary is not looked into, whatever it holds
        checks.append(_permissions_check(perms))
        return {"ok": False, "checks": checks, "info": {"path": loc.path, "store_kind": loc.store_kind}}
    try:
        os.stat(loc.path)
    except FileNotFoundError:
        # an unreadable directory also raises PermissionError, not this: that is not "absent"
        checks.append(_check("store", False, "no store yet (created on first open)", "store_absent"))
        return {"ok": False, "checks": checks, "info": {"path": loc.path, "store_kind": loc.store_kind}}
    except OSError as exc:
        checks.append(_check("store", False, "cannot reach %s: %s" % (loc.path, exc.strerror or exc),
                             "store_inaccessible"))
        return {"ok": False, "checks": checks, "info": {"path": loc.path, "store_kind": loc.store_kind}}
    checks.append(_permissions_check(perms))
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
            elif _foreign(conn, have) is not None:  # what opening would refuse, not "pending"
                e = _foreign(conn, have)
                checks.append(_check("schema", False, e.message, e.code))
            else:
                check = _check("schema", have == migrations.SCHEMA_VERSION, "version %d" % have,
                               None if have == migrations.SCHEMA_VERSION else "migration_pending")
                if have == migrations.SCHEMA_VERSION:
                    try:
                        migrations.verify_contract(conn)
                    except StoreError as e:
                        check = _check("schema", False, e.message, e.code)
                checks.append(check)
        except StoreError as e:
            checks.append(_check("integrity", False, e.message, e.code))
    finally:
        conn.close()
    return {"ok": all(c["ok"] for c in checks), "checks": checks,
            "info": {"path": loc.path, "store_kind": loc.store_kind}}
