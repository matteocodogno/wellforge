"""A long-lived released WF-007 v1 client (the `plugin-v2.80.0` forgerun package next to this file),
driven over stdin/stdout, one JSON object per line. Run as `python3 -I driver.py <fixture dir>`.

It is test scaffolding and NOT part of the archived release; it only calls the v1 package's public
`Store` API (and its connection, for raw SQL on the very connection the client holds - the one whose
prepared statements the v1-client suite wants to survive a migration).

Requests:  {"op": "open", "start": dir, "clock": ts, "crash": point}
           {"op": "call", "method": name, "kwargs": {...}, "probe": {execution_id: [answer, evidence]}}
           {"op": "sql", "sql": text, "args": [...]}        (fetchall; statements run on the client's connection)
           {"op": "clock", "advance": seconds}              (the client's FakeClock moves; nothing sleeps)
           {"op": "version"} | {"op": "close"}
Replies:   {"ok": value} | {"error": code, "message": text} | {"exception": type, "message": text}
A client killed at its `crash` point exits 137 without replying.
"""
import json
import os
import sys

ROOT = os.path.abspath(sys.argv[1])
sys.path.insert(0, os.path.join(ROOT, "wellforge-plugin", "scripts"))
from forgerun import FakeClock, Store, StoreError, hooks  # noqa: E402

store = None
clock = None


def reply(obj):
    sys.stdout.write(json.dumps(obj, default=str) + "\n")
    sys.stdout.flush()


def handle(req):
    global store, clock
    op = req["op"]
    if op == "open":
        if req.get("crash"):
            hooks.install(req["crash"], lambda: os._exit(137))
        clock = FakeClock(req["clock"]) if req.get("clock") else None
        store = Store.open(req["start"], clock=clock)
        return {"ok": {"schema_version": store.info()["schema_version"], "migrated": store.migrated}}
    if op == "clock":
        return {"ok": clock.advance(req["advance"])}
    if op == "version":
        return {"ok": store._conn.execute("PRAGMA user_version").fetchone()[0]}
    if op == "sql":
        cur = store._conn.execute(req["sql"], req.get("args", []))
        return {"ok": [list(r) for r in cur.fetchall()]}
    if op == "call":
        kw = dict(req.get("kwargs", {}))
        if req["method"] == "recover" and req.get("probe") is not None:
            table = req["probe"]
            kw["session_probe"] = lambda ex: tuple(table.get(ex["execution_id"], ["unknown", {}]))
        return {"ok": getattr(store, req["method"])(**kw)}
    if op == "close":
        store.close()
        return {"ok": None}
    raise ValueError("unknown op %r" % op)


for line in sys.stdin:
    if not line.strip():
        continue
    try:
        out = handle(json.loads(line))
    except StoreError as exc:
        out = {"error": exc.code, "message": exc.message}
    except Exception as exc:  # noqa: BLE001 - any failure of the v1 client is an answer
        out = {"exception": type(exc).__name__, "message": str(exc)}
    reply(out)
    if json.loads(line).get("op") == "close":
        break
