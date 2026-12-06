"""Historical import: an old trace comes in as recorded, read-only, never reconstructed (AC-8.x).

`import_trace(store, path, request_id=...)` stores a `.forge/runs/<run_id>.json` trace (any schema in
run-report.py's ACCEPTED_SCHEMAS: v1, v2 or v3) as a run with `kind='historical'`, state `closed`.
What is kept:

* the ORIGINAL bytes (as text in the `history.imported` journal event: a trace must be strict
  UTF-8 JSON, so the text encodes back to exactly the file), their sha256, the schema, the source
  path (repository-relative when the file is inside the work tree, else absolute) and the import
  time. The bytes are the record: nothing here ever re-serialises them;
* the trace's own verdicts, revisions, fix-round counts, extensions, evaluation attempts, agents,
  drift events, env faults and run-level fields, copied one by one as `fact.recorded` events
  flagged `"historical": true`. A fact is only a copy of an entry the trace holds, in the shape
  the v3 mapping reads; an entry of another shape stays in the original bytes and is listed in the
  result's `skipped`.

What is NOT created: tasks, attempts, executions, effects, runtime events, approvals, transitions,
a plan, a `closed_at`, a result the trace lacks. Columns the schema makes NOT NULL and the trace
may not carry (`feature`, `command`) are the empty string - "absent" - and `created_at` is the
import time (provenance names it as such); the trace's own `started`/`finished` live in the
original bytes. The same bytes again are a no-op; the same run id with other bytes is `conflict`.

The shape rules are run-report.py's: it is loaded by path and its `load_runs` decides whether a
trace is usable (nothing of its rules is restated). A trace it would drop is refused here.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import tempfile

from . import canonical, export, hooks, lifecycle
from .errors import StoreError

MAX_BYTES = 4 * 1024 * 1024        # as workflow.py's MAX_JSON_BYTES
MAX_DEPTH = 64                     # a trace is a shallow document; see _too_deep
MAX_RUN_ID = 200
_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|[\[\]{}]', re.S)
_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_RUN_REPORT = None


def _run_report():
    """run-report.py, loaded by path (the file has a hyphen; it is not importable by name)."""
    global _RUN_REPORT
    if _RUN_REPORT is None:
        path = os.path.join(_SCRIPTS, "run-report.py")
        spec = importlib.util.spec_from_file_location("forgerun_run_report", path)
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except (Exception, SystemExit) as exc:  # a broken install, not a bad trace
            raise RuntimeError("cannot load %s: %s: %s" % (path, type(exc).__name__, exc))
        _RUN_REPORT = mod
    return _RUN_REPORT


def invalid(reason, message, **detail):
    return StoreError("trace_invalid", message, dict(detail, reason=reason))


# ── reading and parsing: untrusted input ────────────────────────────────────────────────────
def read_source(path):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            raise invalid("too_large", "trace is larger than %d bytes" % MAX_BYTES, limit=MAX_BYTES)
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except OSError as exc:
        raise invalid("unreadable", "cannot read the trace: %s" % (exc.strerror or exc))
    if len(raw) > MAX_BYTES:
        raise invalid("too_large", "trace is larger than %d bytes" % MAX_BYTES, limit=MAX_BYTES)
    return raw


def _too_deep(text):
    """True when `{`/`[` nest deeper than MAX_DEPTH (strings skipped). Decided here, before any
    parse, because what the parser does with deep input depends on the build: the C decoder
    raises RecursionError on one and happily returns a 100,000-level structure on another (a
    large thread stack). A limit of our own is the same answer on both."""
    if text.count("{") + text.count("[") <= MAX_DEPTH:
        return False
    depth = 0
    for m in _TOKEN.finditer(text):
        ch = m.group()
        if ch in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                return True
        elif ch in "]}":
            depth -= 1
    return False


def _no_constant(name):
    raise ValueError("%s is not a JSON number a trace may hold" % name)


def parse(raw):
    """bytes -> (text, object), or `trace_invalid`. Strict UTF-8, no BOM, no NaN/Infinity."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise invalid("not_utf8", "trace is not valid UTF-8: %s" % exc)
    if _too_deep(text):
        raise invalid("too_deep", "trace nests deeper than %d levels" % MAX_DEPTH, limit=MAX_DEPTH)
    try:
        obj = json.loads(text, parse_constant=_no_constant)
    except RecursionError:
        raise invalid("too_deep", "trace is nested too deeply")
    except ValueError as exc:
        raise invalid("not_json", "trace is not valid JSON: %s" % exc)
    if not isinstance(obj, dict):
        raise invalid("not_an_object", "a trace is a JSON object, got %s" % type(obj).__name__)
    return text, obj


def check_shape(raw):
    """Ask run-report's own loader whether it would keep this trace. -> its notes about parts it
    ignores (warnings). A trace it drops is refused with its reason."""
    rr = _run_report()
    with tempfile.TemporaryDirectory(prefix="forgerun-import-") as d:
        with open(os.path.join(d, "trace.json"), "wb") as f:
            f.write(raw)
        rejected = []
        try:
            kept = rr.load_runs(d, "", rejected)
        except RecursionError:
            raise invalid("too_deep", "trace is nested too deeply")
    notes = [n.split(": ", 1)[1] if ": " in n else n for n in rejected]
    if not kept:
        raise invalid("shape", "run-report.py would not accept this trace: %s"
                      % (notes[0] if notes else "unknown reason"), notes=notes)
    return notes


def run_id_of(obj, path):
    """The trace's own `run_id`; a trace without one (the v3 examples in the repository have
    none) is named by its file, which is the producers' rule: `.forge/runs/<run_id>.json`."""
    if "run_id" in obj:
        rid, source = obj["run_id"], "trace"
    else:
        rid, source = os.path.splitext(os.path.basename(path))[0], "filename"
    if not isinstance(rid, str) or not rid.strip() or len(rid) > MAX_RUN_ID \
            or any(ord(ch) < 32 for ch in rid):
        raise invalid("bad_run_id", "the trace's run id is not a usable name",
                      run_id_from=source)
    return rid, source


def source_path(store, path):
    """Repository-relative (posix) when the file is inside the caller's work tree, else absolute."""
    full = os.path.realpath(path)
    base = store.worktree or (store.location.root if store.location.store_kind == "fallback" else None)
    if base:
        rel = os.path.relpath(full, base)
        if not rel.startswith(os.pardir + os.sep) and rel != os.pardir and not os.path.isabs(rel):
            return rel.replace(os.sep, "/")
    return os.path.abspath(path)


def source_files(store, prov):
    """The file an import came from, as a path an export must never overwrite: the source file is
    only ever read."""
    src = prov.get("source")
    if not isinstance(src, str):
        return ()
    if not os.path.isabs(src):
        base = store.worktree or (store.location.root if store.location.store_kind == "fallback" else None)
        if base is None:
            return ()
        src = os.path.join(base, src)
    return (src,)


# ── what is copied ──────────────────────────────────────────────────────────────────────────
def extract(obj, max_bytes):
    """The trace's facts, in a fixed order, and what could not be copied.
    -> ([(kind, data)], [{"field", "reason"}])"""
    facts, skipped = [], []

    def skip(field, reason):
        skipped.append({"field": field, "reason": reason})

    def add(kind, data, field):
        try:
            size = len(canonical.dumps(data).encode("utf-8"))
        except (TypeError, ValueError, RecursionError) as exc:
            return skip(field, "not copyable: %s" % exc)
        if size > max_bytes:
            return skip(field, "larger than the %d byte fact cap" % max_bytes)
        facts.append((kind, data))

    def entries(field, kind):
        items = obj.get(field)
        if items is None:
            return
        if not isinstance(items, list):
            return skip(field, "not a list")
        for i, item in enumerate(items):
            if isinstance(item, dict):
                add(kind, item, "%s[%d]" % (field, i))
            else:
                skip("%s[%d]" % (field, i), "not an object")

    run_level = {}
    for key, (accepts, what) in export._LIFECYCLE.items():
        if key in obj:
            if accepts(obj[key]):
                run_level[key] = obj[key]
            else:
                skip(key, "not %s" % what)
    if run_level:
        add("lifecycle", run_level, "run-level fields")
    entries("agents", "agent")
    for field, kind, value_key in (("verdicts", "verdict", "verdict"), ("revisions", "revision", "sha")):
        block = obj.get(field)
        if block is None:
            continue
        if not isinstance(block, dict):
            skip(field, "not an object")
            continue
        for gate in export.GATES:
            if gate in block:
                if isinstance(block[gate], str) and block[gate]:
                    add(kind, {"gate": gate, value_key: block[gate]}, "%s.%s" % (field, gate))
                else:
                    skip("%s.%s" % (field, gate), "not a non-empty string")
        for gate in sorted(set(block) - set(export.GATES)):
            skip("%s.%s" % (field, gate), "not a gate the v3 mapping knows")
    rounds = obj.get("fix_rounds")
    if rounds is not None:
        if not isinstance(rounds, dict):
            skip("fix_rounds", "not an object")
        else:
            counts = {}
            for key in ("used", "cap"):
                if key in rounds:
                    if export._is_int(rounds[key]):
                        counts[key] = rounds[key]
                    else:
                        skip("fix_rounds." + key, "not a non-negative integer")
            if counts:
                add("fix_round", counts, "fix_rounds")
            ext = rounds.get("extensions")
            if ext is not None:
                if not isinstance(ext, list):
                    skip("fix_rounds.extensions", "not a list")
                else:
                    for i, item in enumerate(ext):
                        if isinstance(item, dict):
                            add("extension", item, "fix_rounds.extensions[%d]" % i)
                        else:
                            skip("fix_rounds.extensions[%d]" % i, "not an object")
    entries("eval_history", "eval_attempt")
    entries("drift_events", "drift_event")
    entries("env_faults", "env_fault")
    events = obj.get("lifecycle")
    if events is not None:
        if not isinstance(events, list):
            skip("lifecycle", "not a list")
        else:
            for i, item in enumerate(events):
                if isinstance(item, dict):
                    add("lifecycle", {"events": [item]}, "lifecycle[%d]" % i)
                else:
                    skip("lifecycle[%d]" % i, "not an object")
    assert all(kind in lifecycle.FACT_KINDS for kind, _ in facts)
    return facts, skipped


def _text_field(obj, name, skipped):
    value = obj.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        skipped.append({"field": name, "reason": "not a string"})
        return None
    return value


# ── the import ──────────────────────────────────────────────────────────────────────────────
def _result(run_id, state, prov, imported, facts, skipped, warnings):
    return {"run_id": run_id, "kind": "historical", "state": state, "imported": imported,
            "sha256": prov["sha256"], "schema": prov["schema"], "source": prov["source"],
            "imported_at": prov["imported_at"], "facts": facts, "skipped": skipped,
            "warnings": warnings}


def import_trace(store, path, *, request_id):
    from .store import MAX_FACT_BYTES, _all, _one, _text
    _text("request_id", request_id)
    if not isinstance(path, (str, os.PathLike)):
        raise ValueError("path must be a file path")
    path = os.fspath(path)
    raw = read_source(path)
    text, obj = parse(raw)
    schema = obj.get("schema")
    accepted = _run_report().ACCEPTED_SCHEMAS
    if schema not in accepted:
        raise invalid("unknown_schema", "unknown trace schema %r (accepted: %s)"
                      % (schema, ", ".join(accepted)), schema=schema if isinstance(schema, str) else None)
    warnings = check_shape(raw)
    run_id, run_id_from = run_id_of(obj, path)
    digest = canonical.digest(raw)
    facts, skipped = extract(obj, MAX_FACT_BYTES)
    feature = _text_field(obj, "feature", skipped)
    command = _text_field(obj, "command", skipped)
    result = _text_field(obj, "result", skipped)
    source = source_path(store, path)
    with store._write() as c:
        fp, seen = store._seen(c, request_id, "import_trace", {"sha256": digest})
        if seen is not None:
            return seen
        same = [r for r in _all(c, "SELECT run_id, state, provenance FROM runs WHERE kind = 'historical' "
                                   "AND provenance LIKE ?", ('%"sha256":"' + digest + '"%',))
                if json.loads(r["provenance"]).get("sha256") == digest]
        if same:  # the same bytes again: nothing is written, the existing run is returned
            prior = same[0]
            nfacts = c.execute("SELECT COUNT(*) FROM journal WHERE run_id = ? AND type = 'fact.recorded'",
                               (prior["run_id"],)).fetchone()[0]
            note = c.execute("SELECT data FROM journal WHERE run_id = ? AND type = 'history.imported' "
                             "ORDER BY id LIMIT 1", (prior["run_id"],)).fetchone()
            data = json.loads(note[0]) if note else {}
            return _result(prior["run_id"], prior["state"], json.loads(prior["provenance"]), False,
                           nfacts, data.get("skipped", []), data.get("warnings", []))
        clash = _one(c, "SELECT run_id, kind, provenance FROM runs WHERE run_id = ?", (run_id,))
        if clash is not None:
            have = json.loads(clash["provenance"]).get("sha256") if clash["provenance"] else None
            raise StoreError("conflict",
                             "run %r already exists%s; a different file is never merged into it"
                             % (run_id, " with other bytes" if have else " as a native run"),
                             {"run_id": run_id, "recorded_sha256": have, "sha256": digest,
                              "kind": clash["kind"]})
        now = store.clock.now()
        prov = {"source": source, "sha256": digest, "schema": schema, "imported_at": now,
                "run_id_from": run_id_from}
        c.execute(
            "INSERT INTO runs (run_id, kind, feature, command, plan_sha256, state, result, "
            "repository_id, worktree, created_at, closed_at, provenance) "
            "VALUES (?, 'historical', ?, ?, NULL, 'closed', ?, ?, NULL, ?, NULL, ?)",
            (run_id, feature or "", command or "", result, store.repository_id, now,
             canonical.dumps(prov)))
        hooks.point("mid_txn_after_state")
        store._journal(c, now, "history.imported",
                       {"run_id": run_id, "kind": "historical", "feature": feature or "",
                        "command": command or "", "state": "closed", "result": result,
                        "repository_id": store.repository_id, "created_at": now,
                        "provenance": prov, "content": text, "skipped": skipped,
                        "warnings": warnings},
                       run_id=run_id, request_id=request_id)
        for kind, data in facts:
            store._journal(c, now, "fact.recorded", {"kind": kind, "data": data, "historical": True},
                           run_id=run_id, request_id=request_id)
        hooks.point("mid_txn_after_event")
        return store._remember(c, request_id, "import_trace", fp,
                               _result(run_id, "closed", prov, True, len(facts), skipped, warnings))


def original(run, journal):
    """The stored original text of a historical run, checked against its recorded hash twice (the
    run row's provenance and the import event's) -> (bytes, provenance). A mismatch anywhere is
    `store_corrupted`: what comes back is the record or nothing."""
    try:
        prov = json.loads(run["provenance"])
        event = next(ev for ev in journal if ev["type"] == "history.imported")
        data = event["data"]
        raw = data["content"].encode("utf-8")
        recorded = (prov["sha256"], data["provenance"]["sha256"])
    except (TypeError, ValueError, KeyError, StopIteration, AttributeError) as exc:
        raise StoreError("store_corrupted", "the stored original of historical run %r is unreadable (%s)"
                         % (run["run_id"], type(exc).__name__), {"run_id": run["run_id"]})
    actual = canonical.digest(raw)
    if recorded != (actual, actual):
        raise StoreError("store_corrupted",
                         "the stored original of historical run %r does not match its recorded sha256"
                         % run["run_id"],
                         {"run_id": run["run_id"], "recorded": list(recorded), "actual": actual})
    return raw, prov
