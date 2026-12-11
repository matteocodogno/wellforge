#!/usr/bin/env python3
"""forgesched accounting and export hygiene (WF-009 T10; specs/20261211-headless-runner plan §12, AC-11.1-11.4,
AC-7.2-7.4).

REAL: the store, the submit pipeline, `RunRepo`, the fake execution adapter (its worker really runs and really prints
the usage events and the transcript), the adapter contract's `usage_delta`, `forgesched.accounting`, the supervisor's
usage recording and `attempt_summary` facts, and the store's two exports (`export_jsonl`, `export_trace`).
DOUBLE: `run_attempt` (`forgesched_testlaunch.HostDouble`, mapping only) and, for the export case, stand-ins for the
native gate processes (as in forgesched-supervisor.test.py section 8; the real record-review runs).

Run: .venv/bin/python scripts/tests/forgesched-accounting.test.py
"""
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import forgesched_testlaunch as L  # noqa: E402
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgesched import accounting as AC  # noqa: E402
from forgesched import scheduler as S  # noqa: E402
from forgesched.request import _query  # noqa: E402

SV = L.SV
C = T.Checker("forgesched-accounting")
WORLDS = []


def world(**kw):
    w = L.World(**kw)
    WORLDS.append(w)
    return w


def succeed(w, task_id):
    c = w.store.claim(request_id="m-c-" + task_id, task_id=task_id, holder="t", duration_s=600)
    w.store.bind_execution(request_id="m-b-" + task_id, task_id=task_id, holder="t", token=c["token"],
                           execution_id="m-x-" + c["attempt_id"])
    w.store.complete(request_id="m-d-" + task_id, task_id=task_id, holder="t", token=c["token"], outcome="succeeded")


def native_run(w, adapters, **kw):
    rep = w.submit(adapters, **kw)
    succeed(w, rep["tasks"]["prepare"]["task_id"])
    succeed(w, rep["tasks"]["spec-approval"]["task_id"])
    return rep


def task_of(w, rep, ref):
    v = w.store.run_view(rep["run_id"])
    return next(dict(t, run_id=rep["run_id"]) for t in v["tasks"] if t["ref"] == ref)


def facts(w, run_id, kind):
    return [json.loads(r["data"])["data"] for r in _query(
        w.store, "SELECT data FROM journal WHERE run_id = ? AND type = 'fact.recorded' "
                 "AND json_extract(data, '$.kind') = ? ORDER BY id", (run_id, kind))]


def usage(session="sess-1", model="model-a", scope="main", i=0, o=0, cost=None, kind=None, cumulative=True):
    u = {"session_id": session, "model": model, "scope": scope, "input_tokens": i, "output_tokens": o,
         "cache_read_tokens": 0, "cache_write_tokens": 0, "cumulative_across_resume": cumulative}
    if cost is not None:
        u["cost_usd"] = cost
        u["cost_kind"] = kind or "estimate"
    return u


def per_attempt(*scripts):
    """The n-th execute attempt runs scripts[n] (the last one again after that)."""
    n = [0]

    def s(ctx):
        n[0] += 1
        return scripts[min(n[0], len(scripts)) - 1]
    return s


def fail_first(req):
    """The first attempt's worker runs, then the attempt is a verified worker failure (retried)."""
    fail_first.n += 1
    return {"status": "failed", "blocking": [], "_run": True} if fail_first.n == 1 else None


def two_attempts(scripts, **sup_kw):
    """Execute fails once (worker_failed_verified, re-queued) and succeeds on its retry. -> (w, rep, sup, task)"""
    w = world()
    ad, ct = L.fake_adapters(script=per_attempt(*scripts))
    rep = native_run(w, ad)
    fail_first.n = 0
    sup = w.supervisor(ad, ct, run_attempt=L.HostDouble(w, script=fail_first), **sup_kw)
    sup.dispatch(task_of(w, rep, "execute"))
    t = task_of(w, rep, "execute")
    assert t["state"] == "ready", (t["state"], sup.events[-3:])
    sup.dispatch(t)
    return w, rep, sup, task_of(w, rep, "execute")


def one_attempt(script, **sup_kw):
    w = world()
    ad, ct = L.fake_adapters(script=script)
    rep = native_run(w, ad)
    sup = w.supervisor(ad, ct, run_attempt=L.HostDouble(w), **sup_kw)
    sup.dispatch(task_of(w, rep, "execute"))
    return w, rep, sup, task_of(w, rep, "execute")


def summaries(w, rep):
    return {s["attempt_id"]: s for s in facts(w, rep["run_id"], "attempt_summary")}


OK = [{"do": "final", "text": "done"}, {"do": "result", "status": "success"}]
FAIL_TAIL = [{"do": "final", "text": "tried"}, {"do": "result", "status": "success"}]

# ══ 1. resume across attempts: a turn is counted once ═══════════════════════════════════════════
print("# 1. resume across attempts")
for cumulative, second in ((True, usage(i=160, o=80, cost=0.016)), (False, usage(i=60, o=30, cost=0.006, cumulative=False))):
    first = usage(i=100, o=50, cost=0.010, cumulative=cumulative)
    w, rep, sup, t = two_attempts([[{"do": "init"}, dict(first, do="usage")] + FAIL_TAIL,
                                   [{"do": "init"}, {"do": "write", "path": "src/a.py", "text": "x"},
                                    dict(second, do="usage")] + OK])
    view = w.store.run_view(rep["run_id"])
    tot, ok = sup.totals(view)
    rows = AC.run_rows(view)
    naive = sum((r["input"] or 0) + (r["output"] or 0) for r in rows if r["session_id"] == "sess-1")
    C.check("cumulative_across_resume=%s: two attempts of one session; the run total is 160+80 tokens, never the "
            "sum of the cumulative snapshots (390) when they count across the resume" % cumulative,
            ([a["state"] for a in t["attempts"]], ok, tot["tokens"], tot["scopes"]["main"]["input_tokens"],
             round(tot["cost"]["estimate"], 6), naive),
            (["failed", "succeeded"], True, 240, 160, 0.016, 390 if cumulative else 240))
    sm = summaries(w, rep)
    a1, a2 = (x["attempt_id"] for x in t["attempts"])
    C.check("... each attempt_summary carries that attempt's own delta (150, then 90): no double counting",
            (sm[a1]["usage"]["tokens"], sm[a2]["usage"]["tokens"], round(sm[a2]["cost"]["estimate"], 6),
             sm[a2]["retry_of"], sm[a1]["class"], sm[a2]["outcome"]),
            (150, 90, 0.006, [a1], "worker_failed_verified", "succeeded"))
    C.check("... the store keeps the reported snapshots (append-only), with the flag",
            [(r["input"], r["output"], bool(r["cumulative_across_resume"])) for r in rows],
            [(100, 50, cumulative), (second["input_tokens"], second["output_tokens"], cumulative)])
    C.check("... and recomputing the totals is stable (derived, never stored as a sum)",
            sup.totals(w.store.run_view(rep["run_id"]))[0]["tokens"], 240)

SAME = "2026-12-11T10:00:01.000000Z"
tie = {"tasks": [{"attempts": [
    {"attempt_id": "attempt-zzz", "seq": 1, "created_at": SAME, "usage": [{"input": 100, "snapshot_id": "u1"}]},
    {"attempt_id": "attempt-aaa", "seq": 2, "created_at": SAME, "usage": [{"input": 160, "snapshot_id": "u2"}]}]},
    {"attempts": [{"attempt_id": "attempt-000", "seq": 1, "created_at": SAME, "usage": [{"input": 1, "snapshot_id": "u3"}]}]}]}
C.check("run_rows: attempts created at the same instant keep task order, then seq - never the (random) attempt id",
        [r["snapshot_id"] for r in AC.run_rows(tie)], ["u1", "u2", "u3"])

# ══ 2. several models and scopes in one attempt ═════════════════════════════════════════════════
print("# 2. multi-model")
w, rep, sup, t = one_attempt([{"do": "init"}, {"do": "write", "path": "src/a.py", "text": "x"},
                              {"do": "usage", "snapshots": [usage(model="model-a", i=100, o=40, cost=0.02),
                                                            usage(model="model-b", scope="subagent", i=30, o=10,
                                                                  cost=0.05, kind="actual")]},
                              {"do": "usage", "snapshots": [usage(model="model-a", i=150, o=60, cost=0.03)]}] + OK)
tot, _ok = sup.totals(w.store.run_view(rep["run_id"]))
C.check("per (session, model) deltas: model-a 150/60 (two snapshots, the second cumulative), model-b 30/10",
        (tot["scopes"]["main"]["input_tokens"], tot["scopes"]["main"]["output_tokens"],
         tot["scopes"]["subagent"]["input_tokens"], tot["scopes"]["subagent"]["output_tokens"], tot["tokens"]),
        (150, 60, 30, 10, 250))
C.check("scopes apart: main and subagent are totalled separately; unknown stays null (never 0)",
        (tot["scopes"]["unknown"]["input_tokens"], tot["scopes"]["subagent"]["cost"], tot["scopes"]["main"]["cost"]),
        (None, {"estimate": None, "actual": 0.05}, {"estimate": 0.03, "actual": None}))
C.check("estimate and actual are never added: run cost {estimate 0.03, actual 0.05}; the budget spend is the larger",
        (tot["cost"], AC.spent_cost(tot)), ({"estimate": 0.03, "actual": 0.05}, 0.05))
sm = list(summaries(w, rep).values())[-1]
C.check("attempt_summary: tokens 250, both scopes, estimate and actual kept apart",
        (sm["usage"]["tokens"], sm["usage"]["scopes"]["subagent"]["input_tokens"], sm["cost"]["estimate"],
         sm["cost"]["actual"], sm["cost"]["actual_reason"], sm["usage_rows"]),
        (250, 30, 0.03, 0.05, None, 3))

# ══ 3. missing usage ═══════════════════════════════════════════════════════════════════════════
print("# 3. missing usage")
w, rep, sup, t = one_attempt([{"do": "init"}, {"do": "write", "path": "src/a.py", "text": "x"}] + OK)
view = w.store.run_view(rep["run_id"])
tot, _ok = sup.totals(view)
rows = AC.run_rows(view)
C.check("no usage reported: one row, missing_reason usage_not_reported, every figure null",
        [(r["scope"], r["missing_reason"], r["input"], r["cost_usd"]) for r in rows],
        [("unknown", "usage_not_reported", None, None)])
C.check("... the totals stay null with the reason (a missing figure is never 0)",
        (tot["tokens"], tot["cost"], tot["scopes"]["unknown"]["missing"]),
        (None, {"estimate": None, "actual": None}, ["usage_not_reported"]))
sm = list(summaries(w, rep).values())[-1]
C.check("... and the attempt_summary says so", (sm["usage"]["tokens"], sm["usage"]["missing"], sm["cost"]["estimate"]),
        (None, ["usage_not_reported"], None))
w, rep, sup, t = one_attempt([{"do": "init"}, {"do": "write", "path": "src/a.py", "text": "x"},
                              {"do": "usage", "session_id": "sess-1", "model": "model-a", "input_tokens": 10}] + OK)
tot, _ok = sup.totals(w.store.run_view(rep["run_id"]))
C.check("a partial snapshot: input 10 counted, the unreported output stays null",
        (tot["scopes"]["main"]["input_tokens"], tot["scopes"]["main"]["output_tokens"], tot["tokens"],
         AC.run_rows(w.store.run_view(rep["run_id"]))[0]["missing_reason"]), (10, None, 10, "not_reported"))
# no usage_delta in the adapter's contract: spend unknown, the remaining budget is 0 (dispatch refused, AC-11.3)
w = world()
ad, _ct = L.fake_adapters(script=[{"do": "init"}] + OK)
rep = native_run(w, ad, budgets={"cost_ceiling_usd": 5.0})
sup = w.supervisor(ad, {"fake": object()}, run_attempt=L.HostDouble(w))
view = w.store.run_view(rep["run_id"])
C.check("no usage_delta available: totals not computable, remaining cost 0, dispatch refused",
        (sup.totals(view)[1], sup.remaining_budget(view)["cost_usd"], sup.budget_ok(view)), (False, 0.0, False))

# ══ 4. included (login) billing: actual is null, the estimate is kept ══════════════════════════
print("# 4. included billing")
script = [{"do": "init"}, {"do": "write", "path": "src/a.py", "text": "x"},
          {"do": "usage", "snapshots": [usage(i=100, o=40, cost=0.02), usage(model="model-b", i=1, o=1, cost=0.5,
                                                                             kind="actual")]}] + OK
w, rep, sup, t = one_attempt(script, billing={"fake": "included"})
tot, _ok = sup.totals(w.store.run_view(rep["run_id"]))
C.check("billing included: actual null with included_usage_unmetered; the estimate is reported apart",
        (tot["cost"], tot["actual_reason"], tot["tokens"]),
        ({"estimate": 0.02, "actual": None}, "included_usage_unmetered", 142))
sm = list(summaries(w, rep).values())[-1]
C.check("... and the attempt_summary says the same", sm["cost"],
        {"estimate": 0.02, "actual": None, "actual_reason": "included_usage_unmetered"})
w, rep, sup, t = one_attempt(script)
C.check("the same usage, metered: actual 0.5 and estimate 0.02, still apart",
        sup.totals(w.store.run_view(rep["run_id"]))[0]["cost"], {"estimate": 0.02, "actual": 0.5})

# ══ 5. exports carry no secret and no transcript ═════════════════════════════════════════════════
print("# 5. export hygiene")
SECRET = "sk-ant-api03-" + "Zq7" * 20 + "-AAAA"
TOKEN = "ghp_" + "k9" * 18
TRANSCRIPT = "TRANSCRIPT-MARKER the assistant thought about it at length"
FINAL = "FINAL-MARKER I changed src/a.py"
REVIEW_OK = "Looks fine.\n\nREVIEW:\nrevision: %s\nverdict: PASS\nacs:\n- AC-1: met\nblocking: none\n"


def leaky(ctx):
    if ctx.procedure == "native-review":
        m = re.search(r"Review revision ([0-9a-f]{40})", ctx.objective)
        return [{"do": "init"}, {"do": "final", "text": REVIEW_OK % m.group(1)}, {"do": "result", "status": "success"}]
    return [{"do": "init"}, {"do": "message", "text": TRANSCRIPT + " " + SECRET},
            {"do": "log", "text": "env ANTHROPIC_API_KEY=" + SECRET},
            {"do": "log", "text": "GITHUB_TOKEN=" + TOKEN},
            {"do": "write", "path": "src/a.py", "text": "x = 1\n"},
            dict(usage(i=10, o=5, cost=0.001), do="usage"),
            {"do": "final", "text": FINAL + " " + SECRET}, {"do": "result", "status": "success"}]


def verify_ok(req):
    argv = req.spec["argv"]
    if SV.NATIVE_GATE not in argv:
        return None
    return {"_argv": [sys.executable, "-c", "print('{\"outcome\": 0}')"]}


w = world()
ad, ct = L.fake_adapters(script=leaky)
rep = native_run(w, ad)
sup = w.supervisor(ad, ct, run_attempt=L.HostDouble(w, script=verify_ok))
sch = S.Scheduler(w.store, w.cfg, sup.dispatch, w.clock, before_tick=sup.maintain, **sup.scheduler_kwargs())
for _ in range(30):
    sch.tick()
    if w.store.run_view(rep["run_id"])["state"] != "open":
        break
v = w.store.run_view(rep["run_id"])
C.check("the leaky run (its worker printed a secret, a token and transcript text) closed accepted",
        (v["state"], v["result"], [(t["ref"], t["state"]) for t in v["tasks"]]),
        ("closed", "completed", [("prepare", "succeeded"), ("spec-approval", "succeeded"), ("execute", "succeeded"),
                                 ("review", "succeeded"), ("verify", "succeeded"), ("close", "succeeded")]))
outs = [open(p, "rb").read() for p in
        glob.glob(os.path.join(w.state, "attempts", rep["run_id"], "*", "output.log"))]
C.check("(control) the secret and the transcript really were in the attempt output",
        any(SECRET.encode() in o for o in outs) and any(TRANSCRIPT.encode() in o for o in outs), True)
jl = os.path.join(w.root, "run.jsonl")
tr = os.path.join(w.root, "run.trace.json")
w.store.export_jsonl(rep["run_id"], jl)
w.store.export_trace(rep["run_id"], tr)
for label, path in (("export_jsonl", jl), ("export_trace", tr)):
    data = open(path, "rb").read()
    found = [n for n, s in (("secret", SECRET), ("secret prefix", "sk-ant-api03-"), ("token", TOKEN),
                            ("transcript", TRANSCRIPT), ("final text", FINAL), ("review text", "Looks fine."))
             if s.encode() in data]
    C.check("%s (%d bytes) holds no secret, token, transcript, final or review text" % (label, len(data)),
            (len(data) > 200, found), (True, []))
C.check("the trace still carries the attempt summaries (what is exported is the accounting, not the talk)",
        b"attempt_summary" in open(jl, "rb").read(), True)
sums = facts(w, rep["run_id"], "attempt_summary")
blob = json.dumps(sums)
C.check("attempt_summary facts: one per attempt, never the objective, prompt, final text or a secret",
        (len(sums) == sum(len(t["attempts"]) for t in v["tasks"] if t["spec"]["kind"] in ("harness", "gate")),
         [k for k in ("make it so", "objective", "prompt", FINAL, SECRET, TOKEN, TRANSCRIPT) if k in blob]),
        (True, []))
C.check("... and with the accounting fields (execute: tokens 15, estimate 0.001)",
        [(s["ref"], s["usage"]["tokens"], s["cost"]["estimate"]) for s in sums if s["ref"] == "execute"],
        [("execute", 15, 0.001)])

for x in WORLDS:
    x.close()
C.done()
