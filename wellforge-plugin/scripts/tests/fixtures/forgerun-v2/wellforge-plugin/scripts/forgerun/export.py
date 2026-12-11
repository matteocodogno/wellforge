"""Exports: derived files, never state (AC-7.2 - AC-7.4).

Two views of one run, both built from ONE read snapshot (`Store.export_*` holds a single read
transaction while it gathers rows) and published atomically:

* the JSONL journal - a header line, the run's journal events in id order, then its runtime
  events in (execution_id, seq) order, one canonical JSON object per line. No export time, no
  host name, nothing the events do not already say: the same state exported twice is the same
  bytes, from any directory, connection or day;
* a historical run's trace export is the stored ORIGINAL bytes, unchanged, written after their
  sha256 is checked against the one recorded at import (`importer.original`: a mismatch is
  `store_corrupted` and nothing is published). Nothing is rebuilt from facts - the original is
  the record (AC-8.6). Its JSONL header names its provenance;
* the `wellforge-run/v3` trace - built from the run row and the facts recorded with
  `record_fact`, mapped to the observability skill's fields. A field with no recorded fact is
  ABSENT, never defaulted: an empty `agents` would say "none ran", a missing `verdicts.qe` says
  "unknown". A run that is not closed is `run_open`: an unfinished run is never presented as a
  finished trace.

An export is never read back by the store. Editing one changes nothing; regenerate it.

Fact shapes the v3 mapping reads (what `record_fact` is given; anything else stays in the JSONL
journal export and is listed under `skipped` in the trace export's result):

    verdict      {"gate": "qe"|"security"|"eval", "verdict": "PASS"|"FAIL"}   latest per gate wins
    revision     {"gate": "qe"|"security"|"eval", "sha": "<git sha>"}         latest per gate wins
    fix_round    {"used": <int>, "cap": <int>}                                latest of each wins
    extension    {"round": 3, "granted": "<date>", "who": ..., "scope": ..., ...}  kept whole, in order
    eval_attempt {"round": 1, "verdict": "FAIL", "score": 72.7, ...}          kept whole, in order
    agent | drift_event | env_fault   a v3 `agents[]` / `drift_events[]` / `env_faults[]` entry, whole
    lifecycle    run-level trace fields: plugin_version, rigor, rigor_recorded, terse,
                 control_run_id, security, collision_events (later wins per field), and
                 `events`: a list of lifecycle entries (closed, reopened by revert, ...) appended,
                 in order, to the trace's `lifecycle` list

`eval_attempt` becomes the extra `eval_history` field: every evaluation attempt, failed ones
included, is kept instead of collapsing to the latest verdict (run-report ignores unknown keys).
`started`/`finished` are the run's `created_at`/`closed_at` at the trace's one-second resolution.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import stat
import sys

from . import canonical, hooks
from .errors import StoreError

JSONL_FORMAT = "wellforge-runlog/0.1"
TRACE_SCHEMA = "wellforge-run/v3"
GATES = ("qe", "security", "eval")
_LIFECYCLE = {  # field -> (accepts, what)
    "plugin_version": (lambda v: isinstance(v, str), "a string"),
    "rigor": (lambda v: isinstance(v, str), "a string"),
    "rigor_recorded": (lambda v: v is None or isinstance(v, str), "a string or null"),
    "terse": (lambda v: isinstance(v, bool), "a boolean"),
    "control_run_id": (lambda v: v is None or isinstance(v, str), "a string or null"),
    "security": (lambda v: isinstance(v, dict), "an object"),
    "collision_events": (lambda v: isinstance(v, list), "a list"),
}


# ── JSONL ───────────────────────────────────────────────────────────────────────────────────
def export_provenance(prov):
    """A historical run's provenance (or an import result, which has the same `source`) as an
    export may show it (AC-7.2: no host data). The store keeps the source path as it was given; an
    ABSOLUTE one means the file was outside the work tree, and its directories are the host's
    business - the export carries the basename and `source_outside_worktree: true`. A
    repository-relative source is unchanged."""
    if not isinstance(prov, dict):
        return prov
    src = prov.get("source")
    if not isinstance(src, str) or not (src.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:[\\/]", src)):
        return prov
    out = dict(prov)
    out["source"] = re.split(r"[\\/]", src.rstrip("\\/"))[-1]
    out["source_outside_worktree"] = True
    return out


def _event_data(ev):
    data = ev["data"]
    if not isinstance(data, dict):
        return data
    if ev["type"] == "history.imported" and "provenance" in data:
        return dict(data, provenance=export_provenance(data["provenance"]))
    if ev["type"] == "request.recorded" and data.get("operation") == "import_trace" \
            and isinstance(data.get("result"), dict):
        return dict(data, result=export_provenance(data["result"]))  # the recorded import result
    return data


def jsonl_bytes(header, journal, runtime):
    """`journal` / `runtime` are `replay.load`'s records. Canonical JSON, one object per line."""
    out = [canonical.dumps(header)]
    for ev in journal:
        out.append(canonical.dumps({
            "record": "journal", "id": ev["id"], "at": ev["at"], "type": ev["type"],
            "run_id": ev["run_id"], "task_id": ev["task_id"], "attempt_id": ev["attempt_id"],
            "request_id": ev["request_id"], "data": _event_data(ev)}))
    for rt in runtime:
        out.append(canonical.dumps({
            "record": "runtime_event", "execution_id": rt["execution_id"], "seq": rt["seq"],
            "fingerprint": rt["fingerprint"], "journal_id": rt["journal_id"],
            "payload": rt["payload"]}))
    return ("\n".join(out) + "\n").encode("utf-8")


# ── the v3 trace ────────────────────────────────────────────────────────────────────────────
def _seconds(ts):
    """A store timestamp at the trace's resolution (`date -u +%FT%TZ`): floored, never rounded."""
    return ts[:19] + "Z"


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def trace_object(run, facts):
    """`run`: the closed run's row; `facts`: its `fact.recorded` journal events in id order.
    -> (trace dict, skipped list). `skipped` names each fact field the mapping could not use."""
    t = {"schema": TRACE_SCHEMA, "run_id": run["run_id"], "command": run["command"],
         "feature": run["feature"], "started": _seconds(run["created_at"])}
    if run["closed_at"]:
        t["finished"] = _seconds(run["closed_at"])
    if run["result"]:
        t["result"] = run["result"]
    skipped = []
    agents, drift, faults, history, extensions, events = [], [], [], [], [], []
    verdicts, revisions, counts = {}, {}, {}

    def skip(ev, kind, field, why):
        skipped.append({"journal_id": ev["id"], "kind": kind, "reason": "%s: %s" % (field, why)})

    for ev in facts:
        body = ev["data"]
        if not (isinstance(body, dict) and isinstance(body.get("data"), dict)):
            skip(ev, "?", "data", "not a recorded fact")
            continue
        kind, data = body.get("kind"), body["data"]
        if kind == "agent":
            agents.append(data)
        elif kind == "drift_event":
            drift.append(data)
        elif kind == "env_fault":
            faults.append(data)
        elif kind == "eval_attempt":
            history.append(data)
        elif kind == "extension":
            extensions.append(data)
        elif kind in ("verdict", "revision"):
            field = "verdict" if kind == "verdict" else "sha"
            if data.get("gate") not in GATES:
                skip(ev, kind, "gate", "must be one of %s, got %r" % (", ".join(GATES), data.get("gate")))
            elif not isinstance(data.get(field), str) or not data[field]:
                skip(ev, kind, field, "must be a non-empty string")
            else:
                (verdicts if kind == "verdict" else revisions)[data["gate"]] = data[field]
        elif kind == "fix_round":
            for key in ("used", "cap"):
                if key in data:
                    if _is_int(data[key]):
                        counts[key] = data[key]
                    else:
                        skip(ev, kind, key, "must be a non-negative integer")
        elif kind == "lifecycle":
            for key, value in data.items():
                accepts = _LIFECYCLE.get(key)
                if key == "events":
                    if isinstance(value, list) and all(isinstance(e, dict) for e in value):
                        events.extend(value)
                    else:
                        skip(ev, kind, key, "must be a list of objects")
                elif accepts is None:
                    skip(ev, kind, key, "not a run-level trace field")
                elif not accepts[0](value):
                    skip(ev, kind, key, "must be %s" % accepts[1])
                else:
                    t[key] = value
        else:  # a kind the closed set gained that this mapping does not know
            skip(ev, kind, "kind", "no v3 field for this kind of fact")
    for name, items in (("agents", agents), ("drift_events", drift), ("env_faults", faults),
                        ("eval_history", history)):
        if items:
            t[name] = items
    if events:
        t["lifecycle"] = events
    if verdicts:
        t["verdicts"] = verdicts
    if revisions:
        t["revisions"] = revisions
    if counts or extensions:
        t["fix_rounds"] = dict(counts, extensions=extensions)
    return t, skipped


def trace_bytes(trace):
    return (json.dumps(trace, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False)
            + "\n").encode("utf-8")


def refuse_open(run):
    if run["state"] != "closed":
        raise StoreError("run_open",
                         "run %r is %s: an unfinished run is not exported as a v3 trace"
                         % (run["run_id"], run["state"]),
                         {"run_id": run["run_id"], "state": run["state"]})


def published(run_id, path, data, **more):
    """What an export call returns: what was written, where, and its hash."""
    return dict({"run_id": run_id, "path": path, "bytes": len(data), "sha256": canonical.digest(data)},
                **more)


# ── atomic publish (AC-7.4) ─────────────────────────────────────────────────────────────────
def _fsync(fd):
    os.fsync(fd)
    if sys.platform == "darwin":  # fsync() does not flush the drive cache there (see the storage ADR)
        try:
            import fcntl
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
        except (ImportError, OSError):
            pass


def _sweep_dead_temps(directory, base):
    """Remove the temp files a publish of `base` left behind when its process was killed (a kill
    skips the cleanup below). Only `<base>.tmp-<pid>-<hex>` with a pid that no longer exists is
    touched: a live publisher's temp file, or another file, never is. POSIX only - there is no
    safe liveness probe elsewhere, so nothing is swept."""
    if os.name != "posix":
        return
    pattern = re.compile(r"^%s\.tmp-(\d+)-[0-9a-f]{8}$" % re.escape(base))
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        m = pattern.match(name)
        if m is None or int(m.group(1)) == os.getpid():
            continue
        try:
            os.kill(int(m.group(1)), 0)
            continue  # alive (or not ours to signal): it may still be publishing
        except ProcessLookupError:
            pass
        except (PermissionError, OverflowError, OSError):
            continue
        try:
            os.unlink(os.path.join(directory, name))
        except OSError:
            pass


def publish(path, data, protect=()):
    """Write `data` to `path` so that a reader - and a crash - sees the previous file or the new
    one, never half of either: a temp file in the SAME directory (so the rename cannot cross a
    filesystem), fsync, `os.replace`, fsync the directory. Any failure before the rename removes
    the temp file and leaves `path` as it was. `protect` lists files that must never be the
    target (the store's own). Returns the absolute path."""
    target = os.path.abspath(path)
    if os.path.realpath(target) in {os.path.realpath(p) for p in protect}:
        raise ValueError("%s is the store's own file; an export never overwrites it" % path)
    if os.path.isdir(target):
        raise ValueError("%s is a directory" % path)
    directory = os.path.dirname(target)
    os.makedirs(directory, exist_ok=True)
    _sweep_dead_temps(directory, os.path.basename(target))
    tmp = os.path.join(directory, "%s.tmp-%d-%s" % (os.path.basename(target), os.getpid(),
                                                    secrets.token_hex(4)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # owner-only, whatever the umask
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            _fsync(fd)
        finally:
            os.close(fd)
        hooks.point("mid_export_before_rename")
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    dfd = os.open(directory, os.O_RDONLY)
    try:
        _fsync(dfd)
    finally:
        os.close(dfd)
    return target
