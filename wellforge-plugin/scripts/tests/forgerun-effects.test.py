#!/usr/bin/env python3
"""forgerun unresolved-effect completeness (AC-6.3, AC-6.4, AC-6.6, AC-6.8; remediation round 4).

The invariant: no task becomes eligible for a new execution attempt while an unresolved external
effect (`intended` / `unknown`) from a previous execution of it remains - whatever their number,
their order, any display limit or any pagination. This suite holds it at every cardinality
(0, 1, 19, 20, 21, 25, 100, 1000) and from every side:

  resolve -> ready        a single unresolved effect prevents it, at the first, middle or last
                          position, in rowid order and in intended_at order (forwards and
                          backwards in time); the first 20 (or the last 20) decided cannot make the
                          task ready; deciding all of them can; a refusal changes nothing (whole
                          store snapshot) and reports `total` / `truncated` for its bounded list
  claim                   the final dispatch boundary: a task forced to `ready` (or `pending`) by
                          raw SQL with unresolved effects is refused, no attempt is created
  recover -> ready        the same completeness over every attempt of the task, not just the latest
  administrative closure  every unresolved effect stays recorded and the record says exactly how
                          many there are and whether its list is cut (task end, run close, close_run)
  blocking checks         in-flight / waiting / pending-with-history tasks: existence, never a
                          capped list; the bounded list reports `total` / `truncated`
  complete                an unconfirmed effect refuses the completion at any position
  transactions            nothing can interleave between resolve's read and its commit (a second
                          connection is refused `busy` from inside the transaction), and real
                          processes released together by a FIFO barrier never leave a task claimable
                          with an effect undecided

No timing anywhere: time moves by a fake clock, processes by a file barrier.

Run: python wellforge-plugin/scripts/tests/forgerun-effects.test.py  (a SQLite >= 3.51.3 Python)
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402
import forgerun_driver as D  # noqa: E402

T.need_supported_sqlite()
from forgerun import FakeClock, Store, hooks  # noqa: E402
from forgerun.clock import format_ts, parse_ts  # noqa: E402
from datetime import timedelta  # noqa: E402

C = T.Checker("forgerun-effects")
ROOT = T.make_tmp()
T0 = "2026-12-06T10:00:00.000000Z"
CARDS = (0, 1, 19, 20, 21, 25, 100, 1000)
BOUND = 20  # the bound of every diagnostic list
with open(T.PLAN_FILE, "rb") as _f:
    PLAN = _f.read()
_n = [0]


def rid():
    _n[0] += 1
    return "req-%d" % _n[0]


def plus(seconds):
    return format_ts(parse_ts(T0) + timedelta(seconds=seconds))


def ended(execution):
    return "ended", {"source": "test"}


class W:
    """One store, one run, one task whose first attempt left `n` unresolved effects."""

    def __init__(self, name, n=0, order="rowid", clock=None, run=True):
        _n[0] += 1
        self.name = "%s-%d" % (name, _n[0])
        self.repo = T.make_repo(ROOT, self.name)
        self.clock = clock or FakeClock(T0)
        self.s = Store.open(self.repo, clock=self.clock)
        self.conn = self.s._conn
        # setup speed only (thousands of commits): durability across a power cut is not what this
        # suite tests, and the child processes below keep the store's own setting
        self.conn.execute("PRAGMA synchronous = OFF")
        self.run_id = self.s.create_run(request_id=rid(), feature="wf007-effects",
                                        command="implement", plan_bytes=PLAN)["run_id"]
        self.ids = []
        self.tid = None
        if run and n is not None:
            self.build(n, order)

    def new_task(self, ref):
        return self.s.add_task(request_id=rid(), run_id=self.run_id, ref=ref,
                               ref_kind="task")["task_id"]

    def build(self, n, order="rowid"):
        """Claim, bind, record n intents (ids deliberately not in insertion order), let the lease
        lapse and recover with no verifier: needs_human(effect_outcome_unknown), or ready for 0."""
        self.tid = self.new_task("t-main")
        c = self.s.claim(request_id=rid(), task_id=self.tid, holder="w", duration_s=600)
        self.lease = dict(task_id=self.tid, holder="w", token=c["token"])
        self.attempt_id = c["attempt_id"]
        self.s.bind_execution(request_id=rid(), execution_id="exec-%s" % self.name,
                              session_id="sess-1", **self.lease)
        for i in range(n):
            if order == "forward":
                self.clock.set(plus(1 + i * 0.01))
            elif order == "reverse":
                self.clock.set(plus(30 - i * 0.01))  # intended_at runs against rowid
            eid = "ef-%04d" % ((i * 7919) % 10007)
            self.s.record_effect_intent(request_id=rid(), effect_id=eid, kind="commit",
                                        intent={"m": eid}, verification={"id": eid}, **self.lease)
            self.ids.append(eid)
        self.clock.set(plus(5000))
        self.s.recover(request_id=rid(), session_probe=ended, verifier=None)

    # reads
    def rows(self, sql, *args):
        return self.conn.execute(sql, args).fetchall()

    def task(self, tid=None):
        r = self.rows("SELECT state, state_reason FROM tasks WHERE task_id = ?", tid or self.tid)
        return tuple(r[0])

    def attempts(self, tid=None):
        return self.rows("SELECT COUNT(*) FROM attempts WHERE task_id = ?", tid or self.tid)[0][0]

    def unresolved(self, tid=None):
        return self.rows("SELECT COUNT(*) FROM effects WHERE state IN ('intended','unknown') AND "
                         "attempt_id IN (SELECT attempt_id FROM attempts WHERE task_id = ?)",
                         tid or self.tid)[0][0]

    def snap(self):
        return T.snapshot(self.conn)

    def raw(self, sql, *args):
        self.conn.execute(sql, args)
        self.conn.commit()

    # moves
    def resolve_ready(self, decided, tid=None):
        return self.s.resolve(request_id=rid(), resolved_by="alice", decision="ready", note="n",
                              task_id=tid or self.tid, effects={e: "not_done" for e in decided})

    def attempt_claim(self, tid=None):
        return self.s.claim(request_id=rid(), task_id=tid or self.tid, holder="w2", duration_s=60)

    def force(self, state):
        self.raw("UPDATE tasks SET state = ?, state_reason = NULL, lease_holder = NULL, "
                 "lease_token = NULL, lease_worktree = NULL, lease_acquired_at = NULL, "
                 "lease_expires_at = NULL WHERE task_id = ?", state, self.tid)

    def wait_run(self, state="needs_human", reason=None):
        self.raw("UPDATE runs SET state = ?, state_reason = ? WHERE run_id = ?",
                 state, reason, self.run_id)

    def close(self):
        self.s.close()


def refused(fn):
    """-> (code, detail) of the StoreError fn raised, or None."""
    from forgerun.errors import StoreError
    try:
        fn()
    except StoreError as e:
        return e.code, e.detail
    return None


def reason(r):
    return None if r is None else (r[0], r[1].get("reason"))


def cut(total):
    return min(total, BOUND), total > BOUND


# ══ resolve -> ready: completeness at every cardinality, position and ordering ═══════════════
for n in CARDS:
    w = W("res", n)
    label = "n=%d" % n
    if n == 0:
        C.check("%s: no effect, recovery makes it ready" % label, w.task(), ("ready", None))
        got = w.attempt_claim()
        C.check("%s: ...and a claim then opens attempt 2 (no false refusal)" % label,
                (got["seq"], w.attempts()), (2, 2))
        w.close()
        continue
    C.check("%s: recovery hands a task with %d unknown effects to a person" % (label, n),
            (w.task(), w.unresolved()), (("needs_human", "effect_outcome_unknown"), n))
    # deciding nothing: refused, the bounded list says how many there really are
    before = w.snap()
    got = refused(lambda: w.resolve_ready([]))
    C.check("%s: deciding nothing is refused effect_unresolved" % label, reason(got),
            ("invalid_transition", "effect_unresolved"))
    shown, truncated = cut(n)
    d = got[1] if got else {}
    C.check("%s: the refusal lists at most %d, with the exact total and whether it is cut" % (label, BOUND),
            (len(d.get("effects", [])), d.get("total"), d.get("truncated")), (shown, n, truncated))
    C.check("%s: the refusal wrote nothing (whole store, journal included)" % label,
            w.snap() == before, True)
    # one undecided effect, wherever it sits
    for pos in sorted({0, n // 2, n - 1}):
        left = w.ids[pos]
        before = w.snap()
        got = refused(lambda: w.resolve_ready([e for e in w.ids if e != left]))
        C.check("%s: only effect #%d undecided: refused" % (label, pos), reason(got),
                ("invalid_transition", "effect_unresolved"))
        d = got[1] if got else {}
        C.check("%s: only effect #%d undecided: the refusal names exactly it, total 1, not cut" % (label, pos),
                ([e["effect_id"] for e in d.get("effects", [])], d.get("total"), d.get("truncated")),
                ([left], 1, False))
        C.check("%s: only effect #%d undecided: no state, effect, attempt or journal change" % (label, pos),
                (w.snap() == before, w.task(), w.attempts(), w.unresolved()),
                (True, ("needs_human", "effect_outcome_unknown"), 1, n))
    if n > BOUND:
        for label2, part in (("first %d" % BOUND, w.ids[:BOUND]), ("last %d" % BOUND, w.ids[-BOUND:]),
                             ("all but one of the %d beyond the first %d" % (n - BOUND, BOUND),
                              w.ids[:-1])):
            before = w.snap()
            got = refused(lambda: w.resolve_ready(part))
            C.check("%s: deciding only the %s cannot make it ready" % (label, label2),
                    (reason(got), w.task(), w.attempts(), w.snap() == before),
                    ((("invalid_transition", "effect_unresolved")), ("needs_human", "effect_outcome_unknown"),
                     1, True))
        C.check("%s: ...and a claim is refused while it waits" % label,
                reason(refused(w.attempt_claim)), ("invalid_transition", None))
    # all of them: ready, and only then is a new attempt possible
    if w.task()[0] != "needs_human":  # a wrong earlier answer already moved it: report, do not crash
        C.check("%s: the task still waits after every refusal" % label, w.task(), ("needs_human", None))
        w.close()
        continue
    out = w.resolve_ready(w.ids)
    C.check("%s: deciding every effect makes it ready" % label,
            (out["to"], len(out["effects"]), w.task(), w.unresolved()), ("ready", n, ("ready", None), 0))
    got = w.attempt_claim()
    C.check("%s: ...and then, only then, a claim opens attempt 2" % label,
            (got["seq"], w.attempts()), (2, 2))
    w.close()

# ordering: intended_at forwards, intended_at against rowid (the order a limit would cut by)
for order in ("forward", "reverse"):
    for n in (21, 25, 100):
        w = W("ord-" + order, n, order=order)
        label = "%s n=%d" % (order, n)
        stamps = [r[0] for r in w.rows("SELECT intended_at FROM effects ORDER BY rowid")]
        C.check("%s: effects really are ordered %s in time" % (label, "with" if order == "forward" else "against"),
                stamps == sorted(stamps), order == "forward")
        for pos in (0, n // 2, n - 1):
            left = w.ids[pos]
            before = w.snap()
            got = refused(lambda: w.resolve_ready([e for e in w.ids if e != left]))
            C.check("%s: only effect #%d undecided: refused, nothing written" % (label, pos),
                    (reason(got), w.snap() == before), (("invalid_transition", "effect_unresolved"), True))
        for label2, part in (("first", w.ids[:BOUND]), ("last", w.ids[-BOUND:])):
            C.check("%s: only the %s %d decided: refused" % (label, label2, BOUND),
                    reason(refused(lambda: w.resolve_ready(part))),
                    ("invalid_transition", "effect_unresolved"))
        if w.task()[0] != "needs_human":  # a wrong earlier answer already moved it
            C.check("%s: the task still waits after every refusal" % label, w.task(), ("needs_human", None))
        else:
            C.check("%s: all decided: ready" % label, w.resolve_ready(w.ids)["to"], "ready")
        w.close()

# ══ claim: the final dispatch boundary, whatever made the task eligible ══════════════════════
for n in CARDS[1:]:
    for forced in ("ready", "pending"):
        w = W("claim", n)
        label = "n=%d forced %s" % (n, forced)
        w.force(forced)
        before = w.snap()
        got = refused(w.attempt_claim)
        C.check("%s: a claim is refused effect_unresolved" % label, reason(got),
                ("invalid_transition", "effect_unresolved"))
        d = got[1] if got else {}
        shown, truncated = cut(n)
        C.check("%s: ...naming at most %d with the exact total" % (label, BOUND),
                (len(d.get("effects", [])), d.get("total"), d.get("truncated")), (shown, n, truncated))
        C.check("%s: ...no attempt, lease or journal record was created" % label,
                (w.snap() == before, w.attempts(), w.task()), (True, 1, (forced, None)))
        if got is None:  # the claim went through: nothing below can mean anything
            w.close()
            continue
        if forced == "ready":  # one undecided effect, at the position a limit would drop
            w.raw("UPDATE effects SET state = 'done' WHERE effect_id != ?", w.ids[-1])
            C.check("%s: with all but the LAST effect decided, still refused" % label,
                    (reason(refused(w.attempt_claim)), w.attempts()),
                    (("invalid_transition", "effect_unresolved"), 1))
            w.raw("UPDATE effects SET state = 'not_done'")
            got = w.attempt_claim()
            C.check("%s: with every effect decided, the claim opens attempt 2" % label,
                    (got["seq"], w.attempts()), (2, 2))
        w.close()

# an effect of an EARLIER attempt blocks a claim even when the latest attempt has none
w = W("claim-old", 3)
w.raw("UPDATE tasks SET state = 'ready', state_reason = NULL WHERE task_id = ?", w.tid)
w.raw("UPDATE effects SET state = 'done' WHERE effect_id != ?", w.ids[0])
w.raw("INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, created_at) "
      "VALUES ('attempt-raw-2', ?, 2, 2, 'abandoned', ?)", w.tid, T0)
w.raw("UPDATE tasks SET fence_counter = 2 WHERE task_id = ?", w.tid)
C.check("a claim sees unresolved effects of attempt 1 although attempt 2 has none",
        reason(refused(w.attempt_claim)), ("invalid_transition", "effect_unresolved"))
w.close()

# ══ recover: the path to ready counts every attempt's unresolved effects ═════════════════════
for n in (1, 21, 25):
    for verdict, want in (("unknown", ("needs_human", "effect_outcome_unknown")),
                          ("done", ("ready", None))):
        w = W("recover-old", n)
        # attempt 1 keeps its effects unresolved; a (raw) attempt 2 with none is the latest, and
        # its lapsed lease puts the task in front of recovery again
        w.raw("UPDATE tasks SET state = 'recovery_required', state_reason = 'lease_expired' "
              "WHERE task_id = ?", w.tid)
        w.raw("INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, created_at) "
              "VALUES ('attempt-raw-2', ?, 2, 2, 'abandoned', ?)", w.tid, T0)
        w.raw("UPDATE tasks SET fence_counter = 2 WHERE task_id = ?", w.tid)
        asked = []

        def verifier(effect, verdict=verdict):
            asked.append(effect["effect_id"])
            return verdict, {"source": "test"}

        w.s.recover(request_id=rid(), session_probe=ended, verifier=verifier if verdict != "unknown" else None)
        label = "n=%d verdict %s" % (n, verdict)
        C.check("%s: effects of attempt 1 decide the target: %s" % (label, want[0]), w.task(), want)
        C.check("%s: ...a task is never ready with an effect of any attempt unresolved" % label,
                w.task()[0] != "ready" or w.unresolved() == 0, True)
        if verdict == "done":
            C.check("%s: the verifier was asked about each effect of the old attempt once" % label,
                    sorted(asked), sorted(w.ids))
        w.close()

# resolve -> ready with the unresolved effect on an OLDER attempt and the latest attempt clean
import json  # noqa: E402
import subprocess  # noqa: E402

CLI = os.path.join(T.SCRIPTS, "forge-run.py")


def older_attempt_world(name, state, with_latest_effect):
    """needs_human; attempt 1 holds 3 effects in `state` (intended|unknown); a (raw) attempt 2 is the
    latest and has no effect, or one `unknown` effect that is decided on its own."""
    w = W(name, 3)
    w.raw("UPDATE effects SET state = ?", state)
    w.raw("INSERT INTO attempts (attempt_id, task_id, seq, fence_token, state, created_at) "
          "VALUES ('attempt-raw-2', ?, 2, 2, 'abandoned', ?)", w.tid, T0)
    w.raw("UPDATE tasks SET fence_counter = 2 WHERE task_id = ?", w.tid)
    w.latest = []
    if with_latest_effect:
        w.raw("INSERT INTO effects (effect_id, attempt_id, kind, intent, verification, fingerprint, "
              "state, intended_at) VALUES ('ef-latest', 'attempt-raw-2', 'k', '{}', '{}', 'fp', "
              "'unknown', ?)", T0)
        w.latest = ["ef-latest"]
    return w


def cli_resolve(w, decided):
    p = subprocess.run([sys.executable, CLI, "--start-dir", w.repo, "task", "resolve", w.tid,
                        "--decision", "ready", "--resolved-by", "alice", "--effects",
                        json.dumps({e: "not_done" for e in decided})], capture_output=True, text=True)
    return p.returncode, p.stdout


for state in ("intended", "unknown"):
    for with_latest in (False, True):
        for via in ("library", "cli"):
            label = "older attempt %s effects, latest %s, via %s" % (
                state, "has one" if with_latest else "has none", via)
            w = older_attempt_world("older-" + via, state, with_latest)
            before = w.snap()
            if via == "library":
                got = refused(lambda: w.resolve_ready(w.latest))
                C.check("%s: deciding only the latest attempt's effects is refused" % label,
                        (reason(got), (got[1].get("total") if got else None),
                         sorted(e["effect_id"] for e in got[1].get("effects", [])) if got else None),
                        (("invalid_transition", "effect_unresolved"), 3, sorted(w.ids)))
            else:
                rc, out = cli_resolve(w, w.latest)
                C.check("%s: deciding only the latest attempt's effects is refused (exit 1, effect_unresolved, total 3)"
                        % label, (rc, json.loads(out).get("error", {}).get("detail", {}).get("reason"), json.loads(out).get("error", {}).get("detail", {}).get("total")),
                        (1, "effect_unresolved", 3))
            C.check("%s: whole store unchanged, still needs_human, no new attempt" % label,
                    (w.snap() == before, w.task(), w.attempts()),
                    (True, ("needs_human", "effect_outcome_unknown"), 2))
            if w.task()[0] != "needs_human":  # a wrong answer already made it ready: stop here
                w.close()
                continue
            # deciding the older ones as well makes it ready; only then does a claim open attempt 3
            if via == "library":
                out = w.resolve_ready(w.latest + w.ids)
                ok = out["to"] == "ready"
            else:
                rc, _ = cli_resolve(w, w.latest + w.ids)
                ok = rc == 0
            C.check("%s: deciding the older attempt's effects too makes it ready" % label,
                    (ok, w.task(), w.unresolved()), (True, ("ready", None), 0))
            C.check("%s: ...and a claim then creates the next attempt" % label,
                    (w.attempt_claim()["seq"], w.attempts()), (3, 3))
            w.close()

# the last guard inside recover's own transaction: a wrong decision cannot make a task ready
from forgerun import recovery  # noqa: E402

w = W("recover-guard", 21)
w.raw("UPDATE tasks SET state = 'recovery_required', state_reason = 'lease_expired' WHERE task_id = ?", w.tid)
real_decide = recovery._decide
recovery._decide = lambda cand, asked: {"attempt": None, "effects": [], "target": ("ready", None)}
try:
    before = w.snap()
    got = refused(lambda: w.s.recover(request_id=rid(), session_probe=ended, verifier=None))
finally:
    recovery._decide = real_decide
C.check("recover: a decision to make it ready with 21 effects unresolved is refused in the transaction",
        (reason(got), (got[1].get("total") if got else None)), (("invalid_transition", "effect_unresolved"), 21))
C.check("...and the transaction wrote nothing", w.snap() == before, True)
w.close()

# ══ administrative closure: everything stays recorded, the record is exact ═══════════════════
def listed(u):
    return (len(u.get("effects", [])), u.get("effects_total"), u.get("effects_truncated"),
            u.get("attempts_total"), u.get("attempts_truncated"))


def journal(w, type_, key="task_id", value=None):
    import json
    r = w.rows("SELECT data FROM journal WHERE type = ? AND %s = ? ORDER BY id" % key, type_,
               value or w.tid)
    return [json.loads(x[0]) for x in r]


for n in CARDS[1:]:
    shown, truncated = cut(n)
    # a person ends the task administratively
    w = W("admin-task", n)
    before_unres = w.unresolved()
    out = w.s.resolve(request_id=rid(), resolved_by="alice", decision="failed", note="give up",
                      task_id=w.tid)
    C.check("n=%d task end: unreconciled lists %d of %d, says the total and that it is cut: %s"
            % (n, shown, n, truncated), listed(out["unreconciled"]), (shown, n, truncated, 0, False))
    ev = journal(w, "task.resolved")[0]["unreconciled"]
    C.check("n=%d task end: the journal event carries the same record" % n, listed(ev),
            (shown, n, truncated, 0, False))
    C.check("n=%d task end: all %d effects stay unresolved in the tables" % (n, n),
            (w.unresolved(), before_unres, w.task()), (n, n, ("failed", None)))
    # ...and the run is then closed administratively over it
    w.wait_run("needs_human")
    out = w.s.resolve(request_id=rid(), resolved_by="alice", decision="closed", note="stop",
                      run_id=w.run_id, result="escalated")
    C.check("n=%d run closure: unreconciled lists %d of %d, exact total, truncated=%s"
            % (n, shown, n, truncated), listed(out["unreconciled"]), (shown, n, truncated, 0, False))
    ev = journal(w, "run.resolved", "run_id", w.run_id)[0]["unreconciled"]
    C.check("n=%d run closure: the journal event carries the same record" % n, listed(ev),
            (shown, n, truncated, 0, False))
    C.check("n=%d run closure: every effect is still unresolved" % n, w.unresolved(), n)
    w.close()
    # close_run of an open run whose only task was ended administratively
    w = W("admin-close", n)
    w.s.resolve(request_id=rid(), resolved_by="alice", decision="cancelled", note="x", task_id=w.tid)
    w.s.close_run(request_id=rid(), run_id=w.run_id, result="partial")
    ev = journal(w, "run.closed", "run_id", w.run_id)[0]["unreconciled"]
    C.check("n=%d close_run: the closing event lists %d of %d, exact total, truncated=%s"
            % (n, shown, n, truncated), listed(ev), (shown, n, truncated, 0, False))
    C.check("n=%d close_run: the effects are untouched" % n, w.unresolved(), n)
    w.close()

# open attempts are counted the same way: 25 claimed attempts left by 25 ended tasks
for k in (1, 21, 25):
    w = W("admin-att", None, run=False)
    for i in range(k):
        t = w.new_task("a%d" % i)
        w.s.claim(request_id=rid(), task_id=t, holder="w", duration_s=600)
        w.clock.set(plus(5000 + i))
    w.clock.set(plus(900000))
    w.s.recover(request_id=rid(), session_probe=lambda e: ("unknown", {}), verifier=None)
    for r in w.rows("SELECT task_id FROM tasks"):
        w.s.resolve(request_id=rid(), resolved_by="alice", decision="cancelled", note="x", task_id=r[0])
    w.s.close_run(request_id=rid(), run_id=w.run_id, result="partial")
    ev = journal(w, "run.closed", "run_id", w.run_id)[0]["unreconciled"]
    shown, truncated = cut(k)
    C.check("%d open attempts: the close record lists %d, exact total %d, truncated=%s" % (k, shown, k, truncated),
            (len(ev.get("attempts", [])), ev.get("attempts_total"), ev.get("attempts_truncated")),
            (shown, k, truncated))
    w.close()

# ══ blocking checks are existence, bounded lists are labelled ═══════════════════════════════
for k in (1, 20, 21, 25):
    shown, truncated = cut(k)
    w = W("block", None, run=False)
    tids = [w.new_task("p%d" % i) for i in range(k)]
    before = w.snap()
    got = refused(lambda: w.s.close_run(request_id=rid(), run_id=w.run_id, result="partial"))
    d = got[1] if got else {}
    C.check("close_run over %d unfinished tasks: refused, %d listed, total %d, truncated=%s" % (k, shown, k, truncated),
            (got[0] if got else None, len(d.get("open_tasks", [])), d.get("total"), d.get("truncated")),
            ("invalid_transition", shown, k, truncated))
    C.check("close_run refusal wrote nothing", w.snap() == before, True)
    # claimed tasks in a waiting run block an administrative close
    for t in tids:
        w.s.claim(request_id=rid(), task_id=t, holder="w", duration_s=600)
    w.wait_run("needs_human")
    before = w.snap()
    got = refused(lambda: w.s.resolve(request_id=rid(), resolved_by="a", decision="closed", note=None,
                                      run_id=w.run_id, result="escalated"))
    d = got[1] if got else {}
    C.check("admin close over %d claimed tasks: refused, %d listed, total %d, truncated=%s" % (k, shown, k, truncated),
            (got[0] if got else None, len(d.get("open_tasks", [])), d.get("total"), d.get("truncated")),
            ("invalid_transition", shown, k, truncated))
    # waiting tasks block a reopen
    w.raw("UPDATE tasks SET state = 'needs_human', state_reason = 'effect_outcome_unknown', "
          "lease_holder = NULL, lease_token = NULL, lease_expires_at = NULL")
    before = w.snap()
    got = refused(lambda: w.s.resolve(request_id=rid(), resolved_by="a", decision="open", note=None,
                                      run_id=w.run_id))
    d = got[1] if got else {}
    C.check("reopen over %d waiting tasks: refused, %d listed, total %d, truncated=%s" % (k, shown, k, truncated),
            (reason(got), len(d.get("tasks", [])), d.get("total"), d.get("truncated")),
            (("invalid_transition", "tasks_unreconciled"), shown, k, truncated))
    C.check("reopen refusal wrote nothing", w.snap() == before, True)
    # pending tasks that already have attempts block an administrative close
    w.raw("UPDATE tasks SET state = 'pending', state_reason = NULL")
    before = w.snap()
    got = refused(lambda: w.s.resolve(request_id=rid(), resolved_by="a", decision="closed", note=None,
                                      run_id=w.run_id, result="escalated"))
    d = got[1] if got else {}
    C.check("admin close over %d pending tasks with attempts: refused, %d listed, total %d, truncated=%s"
            % (k, shown, k, truncated),
            (reason(got), len(d.get("tasks", [])), d.get("total"), d.get("truncated")),
            (("invalid_transition", "attempts_exist"), shown, k, truncated))
    C.check("...and wrote nothing", w.snap() == before, True)
    w.close()

# ══ complete: an unconfirmed effect refuses it at any position ═══════════════════════════════
for n in (1, 20, 21, 25):
    w = W("complete", None, run=False)
    w.tid = w.new_task("c")
    c = w.s.claim(request_id=rid(), task_id=w.tid, holder="w", duration_s=600)
    lease = dict(task_id=w.tid, holder="w", token=c["token"])
    w.s.bind_execution(request_id=rid(), execution_id="exec-c%d" % n, **lease)
    ids = []
    for i in range(n):
        eid = "cf-%04d" % ((i * 7919) % 10007)
        w.s.record_effect_intent(request_id=rid(), effect_id=eid, kind="k", intent={"i": eid},
                                 verification={"v": eid}, **lease)
        ids.append(eid)
    before = w.snap()
    got = refused(lambda: w.s.complete(request_id=rid(), outcome="succeeded", **lease))
    d = got[1] if got else {}
    shown, truncated = cut(n)
    C.check("complete with %d unconfirmed effects: refused, %d listed, total %d, truncated=%s" % (n, shown, n, truncated),
            (reason(got), len(d.get("effects", [])), d.get("total"), d.get("truncated")),
            (("invalid_transition", "effect_unresolved"), shown, n, truncated))
    C.check("...and wrote nothing", w.snap() == before, True)
    for eid in ids[:-1]:
        w.s.confirm_effect(request_id=rid(), effect_id=eid, outcome="done", evidence={}, **lease)
    got = refused(lambda: w.s.complete(request_id=rid(), outcome="succeeded", **lease))
    d = got[1] if got else {}
    C.check("complete with only the LAST of %d effects unconfirmed: still refused, total 1" % n,
            (reason(got), d.get("total"), d.get("truncated")),
            (("invalid_transition", "effect_unresolved"), 1, False))
    w.s.confirm_effect(request_id=rid(), effect_id=ids[-1], outcome="done", evidence={}, **lease)
    C.check("complete once every effect is confirmed",
            w.s.complete(request_id=rid(), outcome="succeeded", **lease)["outcome"], "succeeded")
    w.close()

# ══ transactions: resolve reads and writes in one write transaction ══════════════════════════
w = W("txn", 25)
inside = []


def intruder():
    """Runs INSIDE resolve's write transaction (after its checks and its state change): another
    connection to the same store tries to write, and tries to claim the task."""
    other = Store.open(w.repo, clock=w.clock, busy_timeout_ms=100)
    try:
        inside.append(("add_task", refused(lambda: other.add_task(
            request_id="intruder-1", run_id=w.run_id, ref="late", ref_kind="task"))))
        inside.append(("claim", refused(lambda: other.claim(
            request_id="intruder-2", task_id=w.tid, holder="late", duration_s=60))))
    finally:
        other.close()


hooks.install("mid_txn_after_state", intruder)
try:
    out = w.resolve_ready(w.ids)
finally:
    hooks.clear()
C.check("resolve: a second connection is refused busy while the transaction is open (no interleaving)",
        [(name, got[0] if got else None) for name, got in inside], [("add_task", "busy"), ("claim", "busy")])
C.check("resolve: the resolve itself committed, task ready, nothing slipped in",
        (out["to"], w.task(), w.attempts()), ("ready", ("ready", None), 1))
other = Store.open(w.repo, clock=w.clock)
got = other.claim(request_id=rid(), task_id=w.tid, holder="late", duration_s=60)
ids_ = {r[1]: r[0] for r in w.rows("SELECT id, type FROM journal WHERE task_id = ? "
                                   "AND type IN ('task.resolved', 'task.claimed')", w.tid)}
C.check("...only after the commit can another process claim, and its claim is journalled after the resolve",
        (got["seq"], ids_["task.claimed"] > ids_["task.resolved"], w.unresolved()), (2, True, 0))
other.close()
w.close()

# real processes released together: with a partial resolver and 6 claimers, nothing ever claims
# a task with an effect undecided, whatever the order the kernel picks
for round_ in range(3):
    cf = os.path.join(ROOT, "fifo-clock-%d" % round_)
    w = W("race", 25, clock=D.file_clock(cf, T0))
    for mode_ in ("partial", "full"):
        if mode_ == "full":
            w.close()
            w = W("race-full", 25, clock=D.file_clock(cf + "f", T0))
            cf_ = cf + "f"
        else:
            cf_ = cf
        spec = lambda calls: {"start": w.repo, "clock_file": cf_, "calls": calls}  # noqa: E731
        call = lambda m, **kw: {"method": m, "kwargs": kw}  # noqa: E731
        procs = [spec([call("resolve", request_id="r-part-%s-%d" % (mode_, round_), resolved_by="p",
                            decision="ready", task_id=w.tid,
                            effects={e: "not_done" for e in w.ids[:20]})])]
        if mode_ == "full":
            procs.append(spec([call("resolve", request_id="r-full-%d" % round_, resolved_by="f",
                                    decision="ready", task_id=w.tid,
                                    effects={e: "not_done" for e in w.ids})]))
        procs += [spec([call("claim", request_id="c-%s-%d-%d" % (mode_, round_, i), task_id=w.tid,
                             holder="c%d" % i, duration_s=60)]) for i in range(6)]
        outs = D.run_barrier(procs, os.path.join(ROOT, "fifo-%d-%s" % (round_, mode_)))
        res = [o["results"][0] for _, o, _ in outs]
        C.check("race %s %d: every process ran to the end" % (mode_, round_),
                all(rc == 0 and o is not None for rc, o, _ in outs), True)
        part, full, claims = res[0], (res[1] if mode_ == "full" else None), res[-6:]
        won = [c for c in claims if "ok" in c]
        C.check("race %s %d: the partial resolve never succeeds" % (mode_, round_), "ok" in part, False)
        C.check("race %s %d: at most one claim wins; every loser is invalid_transition" % (mode_, round_),
                (len(won) <= 1, sorted(c.get("error") for c in claims if "ok" not in c)),
                (True, ["invalid_transition"] * (6 - len(won))))
        if mode_ == "partial":
            C.check("race partial %d: nothing resolved, nothing claimed" % round_,
                    (w.task(), w.attempts(), w.unresolved(), len(won)),
                    (("needs_human", "effect_outcome_unknown"), 1, 25, 0))
        else:
            C.check("race full %d: the full resolve succeeds exactly once" % round_, "ok" in full, True)
            C.check("race full %d: attempts = 1 + winning claims, and every effect is decided" % round_,
                    (w.attempts(), w.unresolved()), (1 + len(won), 0))
            ids_ = {r[1]: r[0] for r in w.rows("SELECT id, type FROM journal WHERE task_id = ? AND "
                                               "type IN ('task.resolved', 'task.claimed')", w.tid)}
            C.check("race full %d: a winning claim was journalled after the resolve" % round_,
                    (not won) or ids_["task.claimed"] > ids_["task.resolved"], True)
        C.check("race %s %d: state and journal agree (replay)" % (mode_, round_),
                (w.s.replay()["identical"]), True)
    w.close()

T.cleanup(ROOT)
C.done()
