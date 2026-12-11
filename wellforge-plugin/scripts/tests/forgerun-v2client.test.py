#!/usr/bin/env python3
"""forgerun schema v3 against the last schema-v2 client (WF-009 T1; specs/20261211-headless-runner plan 3).

The client is the `forgerun` package of the WF-009 base (2391cc9), committed under fixtures/forgerun-v2 and
run as its own process with `python3 -I`, holding ONE connection - the pattern of forgerun-v1client. A v2
client checks the store's `user_version` first thing in every write transaction (schema v2, M1), so:

  open      a v2 client opening a v3 store gets `schema_unsupported` and the file is byte-identical;
  held      a v2 client that opened the store at v2, warmed its statements, and then had the store migrated
            to v3 underneath it gets `schema_unsupported` on every mutating call, and not one row of any
            table (v1, v2 or v3) moves;
  reads     its read-only calls still answer (they write nothing), and the v3 store replays identically.

Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-v2client.test.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import FakeClock, Store  # noqa: E402

C = T.Checker("forgerun-v2client")
ROOT = T.make_tmp()
_n = [0]


def rid(tag="q"):
    _n[0] += 1
    return "%s-%d" % (tag, _n[0])


def store_file(repo):
    return os.path.join(os.path.realpath(os.path.join(repo, ".git")), "wellforge", "run-state", "runstate.sqlite3")


def snap(s):
    c = T.raw_conn(s)
    try:
        return T.v3_snapshot(c)
    finally:
        c.close()


# ══ 1. a fresh v2 client and a v3 store: refused, nothing written ══════════════════════════════
repo = T.make_repo(ROOT, "fresh")
s = Store.open(repo, clock=FakeClock())
run = s.create_run(request_id=rid(), feature="wf009", command="implement", plan_path=T.PLAN_FILE)["run_id"]
s.close()
before = {f: open(store_file(repo) + f, "rb").read() for f in ("", "-wal") if os.path.exists(store_file(repo) + f)}
v2 = T.V2Client()
r = v2.open(repo)
C.check("a v2 client opening a v3 store: schema_unsupported", r.get("error"), "schema_unsupported")
C.check("... naming both versions", "schema version 3, newer than this client (2)" in r.get("message", ""), True)
C.check("... and it holds no store to write with", v2.call("add_task", request_id=rid(), run_id=run, ref="x",
                                                           ref_kind="task").get("exception"), "AttributeError")
v2.close()
C.check("the v3 store files are byte-identical afterwards",
        {f: open(store_file(repo) + f, "rb").read() for f in before}, before)

# ══ 2. a v2 client holding a connection across the migration to v3 ═══════════════════════════
repo = T.make_repo(ROOT, "held")
v2 = T.V2Client()
C.check("the v2 client creates a v2 store", v2.open(repo).get("ok"), {"schema_version": 2, "migrated": True})
pop = T.v1_populate(v2, "h")  # warms every statement shape used below, before the migration
k1 = pop["claims"][1]
k2 = pop["claims"][2]
s = Store.open(repo, clock=FakeClock())  # the migration, under the v2 client's open connection
C.check("the v3 client migrated the store under the v2 client", (s.migrated, s.info()["schema_version"]), (True, 3))
C.check("the v2 client's own connection now reads version 3", v2.version().get("ok"), 3)
s.cas_run_head(request_id=rid(), run_id=pop["run_id"], expected_sha=None, new_sha="a" * 40)
base = snap(s)
lease = {x: k2[x] for x in ("task_id", "holder", "token")}
CALLS = [
    ("create_run", dict(request_id=rid(), feature="wf009-b", command="implement", plan_path=T.PLAN_FILE)),
    ("add_task", dict(request_id=rid(), run_id=pop["run_id"], ref="late", ref_kind="task")),
    ("claim", dict(request_id=rid(), task_id=pop["tasks"][3], holder="w", duration_s=600)),
    ("renew", dict(request_id=rid(), **lease)),
    ("record_effect_intent", dict(request_id=rid(), effect_id="h-eff9", kind="commit", intent={"m": 9},
                                  verification={"id": 9}, **lease)),
    ("confirm_effect", dict(request_id=rid(), effect_id="h-eff1", outcome="done", evidence={"ok": 1},
                            **{x: k1[x] for x in ("task_id", "holder", "token")})),
    ("complete", dict(request_id=rid(), outcome="failed", **lease)),
    ("record_fact", dict(request_id=rid(), run_id=pop["run_id"], kind="verdict", data={"v": 2})),
    ("ingest_event", dict(event=T.event("h-x1", 0, "session_started"))),
    ("resolve", dict(request_id=rid(), resolved_by="alice", decision="failed", task_id=k2["task_id"])),
    ("close_run", dict(request_id=rid(), run_id=pop["run_id"], result="partial")),
]
for method, kw in CALLS:
    r = v2.call(method, **kw)
    C.check("v2 %s on the v3 store: schema_unsupported" % method, r.get("error"), "schema_unsupported")
    C.check("v2 %s: not one row of any table moved" % method, snap(s) == base, True)
# a recovery pass with work to record (the leases have lapsed on the v2 client's clock) is refused too
v2.advance(2000)
r = v2.call("recover", request_id=rid(), probe={})
C.check("v2 recover with expired leases to record: schema_unsupported", r.get("error"), "schema_unsupported")
C.check("v2 recover: not one row of any table moved", snap(s) == base, True)
C.check("a refused v2 call left the v3 store replaying identically", s.replay()["identical"], True)
r = v2.call("get_run", run_id=pop["run_id"])
C.check("a v2 read still answers (it writes nothing)", (r.get("ok") or {}).get("run_id"), pop["run_id"])
C.check("and the v3 client keeps writing", s.cas_run_head(request_id=rid(), run_id=pop["run_id"], expected_sha="a" * 40,
                                                          new_sha="b" * 40)["head_sha"], "b" * 40)
v2.close()
s.close()

T.cleanup(ROOT)
C.done()
