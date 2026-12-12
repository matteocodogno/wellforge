#!/usr/bin/env python3
"""forgesched scheduler core (WF-009 T6; specs/20261211-headless-runner plan §6, §17 R4/R9; AC-3.1-3.4, AC-7.1).

The pure functions in `forgesched.policy` on hand-built run views (deterministic order, bounds, start versus
completion edges, the footprint-overlap truth table, approvals, budgets), then `forgesched.scheduler.Scheduler`
on a REAL store with runs created by the real submit pipeline (real git for the spec at base): the ready set,
approvals pausing only their own task, a prior attempt never re-dispatched while the retry policy says no
(the T8 stub), in-flight tracking, and the event-driven loop with its 2 s idle tick.
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgesched-scheduler.test.py
"""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time

# Lives in scripts/tests (not shipped): it drives the execution adapters in adapters/runtime, which the
# shipped plugin never references (harness-runtime.test.py `fake_is_never_offered_to_users`).
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.join(REPO_ROOT, "wellforge-plugin", "scripts")
HERE = os.path.join(SCRIPTS, "tests")
for p in (SCRIPTS, HERE, os.path.join(REPO_ROOT, "adapters", "runtime")):
    if p not in sys.path:
        sys.path.insert(0, p)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import FakeClock, Store  # noqa: E402
from forgesched import config as CF  # noqa: E402
from forgesched import policy as P  # noqa: E402
from forgesched import request as R  # noqa: E402
from forgesched import scheduler as S  # noqa: E402
from wellforge_harness.fake import FakeExecutionAdapter  # noqa: E402

C = T.Checker("forgesched-scheduler")

# ══ 1. the footprint-overlap truth table (R9) ══════════════════════════════════════════════════
print("# 1. overlap")
TRUTH = [
    ("src/a/**", "src/*/x.py", True),        # literal prefixes [src,a] and [src]: not provably disjoint
    ("src/a/*", "docs/*", False),            # [src,a] vs [docs]: differ at segment 0
    ("src/**", "src/a.py", True),
    ("src/a.py", "src/b.py", False),
    ("src/a.py", "src/a.py", True),
    ("src/a", "src/a/b.py", True),           # a literal directory covers what is under it
    ("docs/*.md", "src/*.md", False),
    ("**", "docs/x.md", True),
    ("*.md", "src/x.py", True),              # a top-level glob has no literal prefix
    ("src/[ab]/x.py", "src/c/x.py", True),   # a character class is a glob: conservative
    ("src/{a,b}/x", "src/c/x", True),
    ("SRC/A/x", "src/a/x", True),            # case-insensitive file systems: case-folded
    ("SRC/A/**", "src/a/y", True),
    ("src/a/x", "src/a/y", False),
    ("./src/a/x", "src/b/x", False),
    ("src//a/x", "src/b/x", False),
    ("/etc/**", "docs/x", True),             # unusable globs overlap everything
    ("../x", "docs/x", True),
    ("", "docs/x", True),
    ("a/b/c/d", "a/b/c/e", False),
    ("a/b/*/d", "a/b/c/e", True),
    ("a/b?/c", "a/bc/c", True),
]
for a, b, want in TRUTH:
    C.check("globs_overlap(%r, %r)" % (a, b), P.globs_overlap(a, b), want)
    C.check("globs_overlap is symmetric (%r, %r)" % (a, b), P.globs_overlap(b, a), want)
FP = [
    ({"paths": ["src/a/*"], "resources": []}, {"paths": ["docs/*"], "resources": []}, False),
    ({"paths": ["src/a/*"], "resources": ["db"]}, {"paths": ["docs/*"], "resources": ["db"]}, True),
    ({"paths": ["src/a/*"], "resources": ["db"]}, {"paths": ["docs/*"], "resources": ["cache"]}, False),
    ({"paths": [], "resources": ["db"]}, {"paths": ["docs/*"], "resources": []}, False),
    ({"paths": [], "resources": []}, {"paths": ["docs/*"], "resources": []}, True),     # empty: exclusive
    (None, {"paths": ["docs/*"], "resources": []}, True),                               # unknown: exclusive
    ({"paths": "src/**"}, {"paths": ["docs/*"]}, True),                                 # malformed: exclusive
    ({"paths": [1]}, {"paths": ["docs/*"]}, True),
    ({"paths": ["src/a/*", "docs/x"]}, {"paths": ["docs/*"]}, True),                    # any pair
]
for a, b, want in FP:
    C.check("footprints_overlap(%r, %r)" % (a, b), (P.footprints_overlap(a, b), P.footprints_overlap(b, a)), (want, want))

# ══ 2. ready_set on hand-built views ═══════════════════════════════════════════════════════════
print("# 2. ready set")
NOW = "2026-12-11T10:00:00.000000Z"
LATER = "2026-12-11T12:00:00.000000Z"


def task(tid, ref, state="pending", paths=("src/%s/**",), edges=(), approvals=(), attempts=()):
    return {"task_id": tid, "ref": ref, "state": state,
            "spec": {"footprint": {"paths": [p % tid if "%s" in p else p for p in paths], "resources": []}},
            "edges": [{"prereq_task_id": p, "kind": k} for p, k in edges],
            "approvals": [{"state": s} for s in approvals], "attempts": list(attempts)}


def run(run_id, created, tasks, order, state="open", deadline=LATER):
    return {"run_id": run_id, "created_at": created, "state": state, "tasks": tasks, "dag_order": order,
            "budget": {"run_deadline_utc": deadline}}


ORDER = ["prepare", "execute", "review", "verify", "close"]
A = run("run-a", "2026-12-11T09:00:00.000000Z",
        [task("a3", "verify"), task("a1", "execute"), task("a2", "prepare"), task("a4", "review")], ORDER)
B = run("run-b", "2026-12-11T08:00:00.000000Z", [task("b2", "zeta"), task("b1", "alpha"), task("b3", "close")], ORDER)
BIG = {"node": 10, "run": 10}
got = [t["task_id"] for t in P.ready_set([A, B], [], BIG, now=NOW)]
C.check("order: run created_at, then plan dag.order, then task ref (unknown refs after the order, by ref)",
        got, ["b3", "b1", "b2", "a2", "a1", "a4", "a3"])
for i in range(5):
    shuffled = [dict(v, tasks=random.Random(i).sample(v["tasks"], len(v["tasks"]))) for v in (A, B)]
    random.Random(i + 100).shuffle(shuffled)
    C.check("the same state in any order gives the same sequence (%d)" % i,
            [t["task_id"] for t in P.ready_set(shuffled, [], BIG, now=NOW)], got)
C.check("the gate:<producer> tasks sort with close", P.order_key(run("r", "x", [], ORDER), {"ref": "gate:ci"})[2],
        ORDER.index("close"))
C.check("node bound 2", [t["task_id"] for t in P.ready_set([A, B], [], {"node": 2, "run": 10}, now=NOW)], ["b3", "b1"])
C.check("run bound 1: one task per run", [t["task_id"] for t in P.ready_set([A, B], [], {"node": 10, "run": 1}, now=NOW)],
        ["b3", "a2"])
live = [{"run_id": "run-x", "task_id": "x1", "footprint": {"paths": ["elsewhere/**"], "resources": []}}]
C.check("a live attempt counts against the node bound", len(P.ready_set([A, B], live, {"node": 3, "run": 10}, now=NOW)), 2)
live_b = [{"run_id": "run-b", "task_id": "bx", "footprint": {"paths": ["elsewhere/**"], "resources": []}}]
C.check("... and against its run's bound",
        [t["task_id"] for t in P.ready_set([A, B], live_b, {"node": 10, "run": 1}, now=NOW)], ["a2"])
C.check("in-flight tasks count like live attempts and are not offered again",
        [t["task_id"] for t in P.ready_set([A, B], [], {"node": 3, "run": 10}, now=NOW,
                                           inflight=[{"run_id": "run-b", "task_id": "b3", "footprint": {"paths": ["src/b3/**"]}}])],
        ["b1", "b2"])
C.check("a live attempt's task is never offered", "b1" in [t["task_id"] for t in P.ready_set(
    [B], [{"run_id": "run-b", "task_id": "b1", "footprint": {"paths": ["src/b1/**"]}}], BIG, now=NOW)], False)
# footprints
SHARED = run("run-s", "2026-12-11T07:00:00.000000Z",
             [task("s1", "prepare", paths=("src/shared/**",)), task("s2", "execute", paths=("src/shared/x.py",)),
              task("s3", "review", paths=("docs/*",))], ORDER)
C.check("overlapping footprints are never chosen together",
        [t["task_id"] for t in P.ready_set([SHARED], [], BIG, now=NOW)], ["s1", "s3"])
C.check("a live attempt's footprint blocks an overlapping task",
        [t["task_id"] for t in P.ready_set([SHARED], [{"run_id": "o", "task_id": "o1", "footprint": {"paths": ["src/**"]}}],
                                           BIG, now=NOW)], ["s3"])
EXCL = run("run-e", "2026-12-11T07:00:00.000000Z", [task("e1", "prepare", paths=()), task("e2", "execute")], ORDER)
C.check("an empty footprint runs alone", [t["task_id"] for t in P.ready_set([EXCL], [], BIG, now=NOW)], ["e1"])
C.check("... and waits while anything is live",
        P.ready_set([EXCL], [{"run_id": "o", "task_id": "o1", "footprint": {"paths": ["zzz/**"]}}], BIG, now=NOW)[:1],
        [dict(EXCL["tasks"][1], run_id="run-e")])
# states, edges, approvals, budget
E = run("run-g", "2026-12-11T06:00:00.000000Z", [
    task("g1", "prepare", state="succeeded"),
    task("g2", "execute", edges=[("g1", "start")]),
    task("g3", "review", edges=[("g2", "start")]),
    task("g4", "verify", edges=[("g1", "completion"), ("g5", "completion")]),
    task("g5", "close", state="running"),
    task("g6", "gate:ci", state="failed"),
    task("g7", "apr", approvals=["pending"]),
    task("g8", "apr2", approvals=["stale", "granted"]),
    task("g9", "apr3", approvals=["granted", "rejected"]),
    task("g10", "ready-one", state="ready"),
], ORDER)
got = {t["task_id"] for t in P.ready_set([E], [], BIG, now=NOW)}
C.check("a start edge whose prerequisite succeeded: eligible", "g2" in got, True)
C.check("a start edge whose prerequisite has not succeeded: not eligible", "g3" in got, False)
C.check("completion edges do not hold the start", "g4" in got, True)
by = {t["task_id"]: t for t in E["tasks"]}
C.check("... but its completion is pending while a prerequisite runs",
        (P.completion_state(by["g4"], by), P.completion_blocked(by["g4"], by)), ("pending", True))
by_ok = dict(by, g5=dict(by["g5"], state="succeeded"))
C.check("... clear once every completion prerequisite succeeded",
        (P.completion_state(by["g4"], by_ok), P.completion_blocked(by["g4"], by_ok)), ("clear", False))
by_bad = dict(by, g5=dict(by["g5"], state="failed"))
C.check("... incomplete when a completion prerequisite failed", P.completion_state(by["g4"], by_bad), "incomplete")
by_cx = dict(by, g1=dict(by["g1"], state="cancelled"))
C.check("... or was cancelled", P.completion_state(by["g4"], by_cx), "incomplete")
C.check("running, failed and succeeded tasks are not offered", {"g1", "g5", "g6"} & got, set())
C.check("a pending approval holds its task", "g7" in got, False)
C.check("a stale approval superseded by a granted one: eligible", "g8" in got, True)
C.check("any rejected approval holds its task", "g9" in got, False)
C.check("a ready task (re-queued) is offered", "g10" in got, True)
C.check("a run that is not open offers nothing", P.ready_set([dict(E, state="recovery_required")], [], BIG, now=NOW), [])
C.check("the run deadline passed: nothing", P.ready_set([E], [], BIG, now=LATER), [])
C.check("a budget callable saying no: nothing", P.ready_set([E], [], BIG, now=NOW, budget_ok=lambda r: False), [])
C.check("eligible() names its reason", [P.eligible(by[k], E, NOW)[1] for k in ("g1", "g3", "g7")],
        ["task_not_ready", "start_prerequisite", "approval"])
# the close task is offered only once its completion prerequisites (gate:<producer>) succeeded: it would otherwise
# hold the run's footprint and starve the very gate it waits for
CL = run("run-cl", "2026-12-11T05:00:00.000000Z", [
    task("c1", "record", state="succeeded"),
    task("c2", "gate:ci", edges=[("c1", "start")], paths=("src/**",)),
    dict(task("c3", "close", edges=[("c1", "start"), ("c2", "completion")], paths=("src/**",)),
         spec={"kind": "close", "footprint": {"paths": ["src/**"], "resources": []}}),
    dict(task("c4", "verify", edges=[("c1", "start"), ("c2", "completion")], paths=("src/**",)),
         spec={"kind": "gate", "footprint": {"paths": ["docs/**"], "resources": []}}),
], ORDER)
byc = {t["task_id"]: t for t in CL["tasks"]}
C.check("close with a pending completion prerequisite: not eligible (completion_prerequisite); gate:ci is offered",
        (P.eligible(byc["c3"], CL, NOW), sorted(t["task_id"] for t in P.ready_set([CL], [], BIG, now=NOW))),
        ((False, "completion_prerequisite"), ["c2", "c4"]))
C.check("... a non-close task with the same completion edge still starts (completion edges hold only its delivery)",
        P.eligible(byc["c4"], CL, NOW)[0], True)
CL_OK = dict(CL, tasks=[dict(t, state="succeeded") if t["task_id"] == "c2" else t for t in CL["tasks"]])
C.check("... and close is offered once the gate succeeded",
        P.eligible({t["task_id"]: t for t in CL_OK["tasks"]}["c3"], CL_OK, NOW), (True, None))
C.check("without the supervisor's retry context the scheduler's default prior-attempt answer is no (R4a)",
        P.no_retry_context(task={}, run={}), (False, "retry_context_unavailable"))

# ══ 3. the Scheduler on a real store ═══════════════════════════════════════════════════════════
print("# 3. scheduler on a real store")
ROOT = os.path.realpath(tempfile.mkdtemp(prefix="fss-"))
os.chmod(ROOT, 0o700)
GITENV = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
              GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd] + list(args), check=True, capture_output=True, text=True,
                          env=GITENV).stdout.strip()


def sticky(path):
    while True:
        if os.stat(path).st_mode & 0o1000:
            return True
        if os.path.dirname(path) == path:
            return False
        path = os.path.dirname(path)


REPO = os.path.join(ROOT, "repo")
os.makedirs(os.path.join(REPO, "specs", "0001-demo"))
git(REPO, "init", "-q", "-b", "main")
git(REPO, "config", "user.email", "t@t")
git(REPO, "config", "user.name", "T")
with open(os.path.join(REPO, "specs", "0001-demo", "spec.md"), "w") as f:
    f.write("---\nid: 1\nrisk: low\nrigor: production\nfootprint:\n  - src/**\n  - docs/**\n---\n\n# Demo\n\n"
            "## Goal\n\nDo it.\n\n- AC-1: done\n")
git(REPO, "add", "-A")
git(REPO, "commit", "-q", "-m", "init")
BASE = git(REPO, "rev-parse", "HEAD")
STATE = os.path.join(ROOT, "st")
os.makedirs(STATE, 0o700)
os.chmod(STATE, 0o700)
for name, obj in (("runner.json", {"schema": CF.SCHEMA, "adapters": {"fake": {"import_dir": os.path.join(REPO_ROOT, "adapters", "runtime"), "module": "wellforge_harness.fake.exec_adapter", "class": "FakeExecutionAdapter", "settings": {"python": sys.executable}}},
                                   "node": {"concurrency": 2, "run_concurrency": 2}}),
                  ("operators.json", {"operators": [{"uid": os.geteuid(), "roles": ["operator", "approver"]}]})):
    fd = os.open(os.path.join(STATE, name), os.O_WRONLY | os.O_CREAT, 0o600)
    os.write(fd, json.dumps(obj).encode())
    os.close(fd)
subprocess.run(["git", "init", "-q", "--bare", os.path.join(STATE, "repo.git")], check=True, env=GITENV)
CFG = CF.load(STATE, allow_sticky=sticky(ROOT))
CLOCK = FakeClock("2026-12-11T10:00:00.000000Z")
STORE = Store.open(os.path.join(STATE, "repo.git"), clock=CLOCK)
ADAPTERS = {"fake": FakeExecutionAdapter(python=sys.executable)}
_n = [0]


def submit(paths, preauth=(), profile="native"):
    _n[0] += 1
    rep = R.submit(STORE, CFG, {"schema": R.SCHEMA, "request_id": "s-%d" % _n[0], "repo": REPO, "base": BASE,
                                "feature": "specs/0001-demo", "objective": "x", "acceptance": ["AC-1"],
                                "profile": profile, "rigor": "production", "declared_risk": "low",
                                "harness": {"adapter": "fake"}, "scope": {"paths": list(paths)},
                                "envelope": {"backend": "host", "network_policy": "unrestricted"}, "preauthorized": list(preauth)},
                   os.geteuid(), ADAPTERS, spec_reader=R.git_blob_reader(os.path.join(REPO, ".git")),
                   node_profile="trusted_development")
    assert rep["ok"], rep
    CLOCK.advance(1)
    return rep


def succeed(task_id, outcome="succeeded"):
    _n[0] += 1
    c = STORE.claim(request_id="c-%d" % _n[0], task_id=task_id, holder="t", duration_s=600)
    STORE.bind_execution(request_id="b-%d" % _n[0], task_id=task_id, holder="t", token=c["token"],
                         execution_id="x-" + c["attempt_id"])
    STORE.complete(request_id="d-%d" % _n[0], task_id=task_id, holder="t", token=c["token"], outcome=outcome)


class Rec:
    def __init__(self, answer=True):
        self.sent, self.prior, self.answer = [], [], answer

    def dispatch(self, t):
        self.sent.append((t["run_id"], t["ref"]))
        return self.answer

    def on_prior(self, t, why):
        self.prior.append((t["ref"], why))


R1 = submit(["src/**"])                                  # spec-approval opens once prepare is done
R2 = submit(["docs/**"], preauth=["spec-approval"])     # spec-approval granted
rec = Rec()
SCH = S.Scheduler(STORE, CFG, rec.dispatch, CLOCK, on_prior_attempt=rec.on_prior)
_, _, ready = SCH.plan()
C.check("first pass: the prepare task of each run, oldest run first",
        [(t["run_id"], t["ref"]) for t in ready], [(R1["run_id"], "prepare"), (R2["run_id"], "prepare")])
C.check("plan() is deterministic", [t["task_id"] for t in SCH.plan()[2]], [t["task_id"] for t in ready])
sent = SCH.tick()
C.check("tick dispatches the ready set", rec.sent, [(R1["run_id"], "prepare"), (R2["run_id"], "prepare")])
C.check("... and a second tick does not hand them out again (in flight)", (SCH.tick(), len(rec.sent)), ([], 2))
for r in (R1, R2):
    succeed(r["tasks"]["prepare"]["task_id"])
rec.sent.clear()
SCH.tick()
C.check("prepare done: run 1 waits on its pending approval, run 2 (granted) moves on - the approval pauses only "
        "its own task", rec.sent, [(R2["run_id"], "spec-approval")])
succeed(R2["tasks"]["spec-approval"]["task_id"])
rec.sent.clear()
SCH.tick()
C.check("run 2's execute starts while run 1 still waits", rec.sent, [(R2["run_id"], "execute")])
# the tick after prepare opened run 1's approval at its head (the gate became reachable then); status shows it
_t = next(x for x in STORE.run_view(R1["run_id"])["tasks"] if x["ref"] == "spec-approval")
a = dict(_t["approvals"][-1], task_id=_t["task_id"])
C.check("the approval was opened when the gate became reachable, pending at the run head",
        (a["state"], a["revision"]), ("pending", STORE.run_view(R1["run_id"])["head"]["head_sha"]))
R.decide(STORE, CFG, {"run_id": R1["run_id"], "task_id": a["task_id"], "request_sha256": a["request_sha256"],
                      "gate": a["gate"], "scope_sha256": a["scope_sha256"], "revision": a["revision"],
                      "request_id": "ap-1"}, os.geteuid(), "granted")
rec.sent.clear()
SCH.tick()
C.check("once granted, run 1's approval task is offered (run 2's execute still in flight)",
        rec.sent, [(R1["run_id"], "spec-approval")])
# bounds on the real store: node bound 2 and three more runs with disjoint footprints
SCH2_rec = Rec()
R3, R4, R5 = (submit(["p%d/**" % i]) for i in range(3))
SCH2 = S.Scheduler(STORE, CF.Config(**dict(CFG.__dict__, concurrency=2, run_concurrency=1)), SCH2_rec.dispatch, CLOCK)
SCH2.tick()
C.check("node bound 2 over five runs: exactly two dispatched", len(SCH2_rec.sent), 2)
# footprint conflict through live attempts: a claimed task holds src/**
R6 = submit(["src/sub/**"])
SCH3_rec = Rec()
SCH3 = S.Scheduler(STORE, CF.Config(**dict(CFG.__dict__, concurrency=10, run_concurrency=10)), SCH3_rec.dispatch, CLOCK)
c = STORE.claim(request_id="live-1", task_id=R1["tasks"]["spec-approval"]["task_id"], holder="t", duration_s=600)
_, live, ready = SCH3.plan()
C.check("a live attempt is seen", [x["task_id"] for x in live], [R1["tasks"]["spec-approval"]["task_id"]])
C.check("a task whose footprint overlaps a live attempt is not offered (src/sub/** under src/**)",
        R6["tasks"]["prepare"]["task_id"] in [t["task_id"] for t in ready], False)
STORE.bind_execution(request_id="live-2", task_id=R1["tasks"]["spec-approval"]["task_id"], holder="t",
                     token=c["token"], execution_id="x-live")
STORE.complete(request_id="live-3", task_id=R1["tasks"]["spec-approval"]["task_id"], holder="t", token=c["token"],
               outcome="succeeded")
_, _, ready = SCH3.plan()
ids = [t["task_id"] for t in ready]
C.check("once it finished, run 1's execute (src/**, the older run) is chosen ...",
        R1["tasks"]["execute"]["task_id"] in ids, True)
C.check("... and run 6's prepare (src/sub/**) still waits: it overlaps a task already chosen in this pass",
        R6["tasks"]["prepare"]["task_id"] in ids, False)
C.check("... while a disjoint footprint in another run is chosen in the same pass",
        R2["tasks"]["execute"]["task_id"] in ids or R3["tasks"]["prepare"]["task_id"] in ids, True)
# a declined dispatch is offered again; a prior attempt is not re-dispatched while the policy says no
R7 = submit(["q7/**"])
no = Rec(answer=False)
SCH4 = S.Scheduler(STORE, CF.Config(**dict(CFG.__dict__, concurrency=50, run_concurrency=50)), no.dispatch, CLOCK,
                   on_prior_attempt=no.on_prior)
SCH4.tick()
n1 = len(no.sent)
SCH4.tick()
C.check("a dispatch that declines (False) leaves nothing in flight: offered again", len(no.sent), 2 * n1)
t7 = R7["tasks"]["prepare"]["task_id"]
succeed(t7, outcome="failed")
STORE.requeue(request_id="rq-1", task_id=t7, eligible=True, policy_reason="test: a recovery made it ready")
C.check("the re-queued task is ready in the store with one attempt",
        [(t["state"], t["attempts"]) for t in STORE.ready_tasks(R7["run_id"]) if t["task_id"] == t7], [("ready", 1)])
yes = Rec()
SCH5 = S.Scheduler(STORE, CF.Config(**dict(CFG.__dict__, concurrency=50, run_concurrency=50)), yes.dispatch, CLOCK,
                   on_prior_attempt=yes.on_prior)
SCH5.tick()
C.check("a ready task with a prior attempt is not dispatched while retry_eligible says no (R4a)",
        (R7["run_id"], "prepare") in yes.sent, False)
C.check("... it goes to the on_prior_attempt callback with the policy's reason",
        ("prepare", "retry_context_unavailable") in yes.prior, True)
ok_pol = Rec()
SCH6 = S.Scheduler(STORE, CF.Config(**dict(CFG.__dict__, concurrency=50, run_concurrency=50)), ok_pol.dispatch, CLOCK,
                   retry_eligible=lambda **kw: (True, "test"))
SCH6.tick()
C.check("with a policy that allows it, the retry is dispatched", (R7["run_id"], "prepare") in ok_pol.sent, True)
# an attempt that ends and is re-queued before the next tick (a synchronous dispatch, or a fast thread) is `ready`
# again with a newer attempt: it must leave the in-flight set and be offered again
R8 = submit(["q8/**"])
t8 = R8["tasks"]["prepare"]["task_id"]
fast = []


def fail_and_requeue(t):
    fast.append(t["task_id"])
    if t["task_id"] == t8 and fast.count(t8) == 1:
        succeed(t8, outcome="failed")
        STORE.requeue(request_id="rq-8", task_id=t8, eligible=True, policy_reason="test: retry")
    return True


SCH7 = S.Scheduler(STORE, CF.Config(**dict(CFG.__dict__, concurrency=50, run_concurrency=50)), fail_and_requeue,
                   CLOCK, retry_eligible=lambda **kw: (True, "test"))
SCH7.tick()
SCH7.tick()
C.check("a task that failed and was re-queued between two ticks is offered again (a newer attempt clears it from "
        "the in-flight set)", fast.count(t8), 2)
SCH7.tick()
C.check("... and once dispatched again (no newer attempt) it stays in flight: not handed out twice", fast.count(t8), 2)
# a submit still being written (its head is written last) is invisible: a tick inside that window saw its tasks with no
# edges yet - every one start-clear, the close task included - and dispatched them out of order (the s09 flake)
_real_head = STORE.cas_run_head


def _crash_before_head(**kw):
    raise RuntimeError("simulated: the submit stops before its head")


STORE.cas_run_head = _crash_before_head
_n[0] += 1
half_req = {"schema": R.SCHEMA, "request_id": "half-1", "repo": REPO, "base": BASE, "feature": "specs/0001-demo",
            "objective": "x", "acceptance": ["AC-1"], "profile": "native", "rigor": "production", "declared_risk": "low",
            "harness": {"adapter": "fake"}, "scope": {"paths": ["half/**"]}, "envelope": {"backend": "host", "network_policy": "unrestricted"},
            "preauthorized": ["spec-approval"]}
try:
    R.submit(STORE, CFG, half_req, os.geteuid(), ADAPTERS, spec_reader=R.git_blob_reader(os.path.join(REPO, ".git")),
             node_profile="trusted_development")
except RuntimeError:
    pass
finally:
    STORE.cas_run_head = _real_head
half_run = R._query(STORE, "SELECT run_id FROM run_requests WHERE json_extract(request_json, '$.request_id') = 'half-1'")
half_id = half_run[0]["run_id"] if half_run else None
half_rec = Rec()
SCH8 = S.Scheduler(STORE, CF.Config(**dict(CFG.__dict__, concurrency=50, run_concurrency=50)), half_rec.dispatch, CLOCK)
SCH8.tick()
C.check("a half-written submit (tasks, specs, edges, approvals, no head) is invisible to the scheduler: none of its "
        "tasks is dispatched", (half_id is not None, [r for r, _ref in half_rec.sent if r == half_id],
                                half_id in SCH8.open_runs()), (True, [], False))
rep_half = R.submit(STORE, CFG, half_req, os.geteuid(), ADAPTERS, spec_reader=R.git_blob_reader(os.path.join(REPO, ".git")),
             node_profile="trusted_development")
half_rec.sent.clear()
SCH8.tick()
C.check("... the replay that writes the head completes it: only then its first task (prepare) is dispatched",
        (rep_half.get("run_id"), [ref for r, ref in half_rec.sent if r == half_id]), (half_id, ["prepare"]))

CLOCK.advance(10 * 86400)
late = Rec()
S.Scheduler(STORE, CFG, late.dispatch, CLOCK).tick()
C.check("every run deadline passed: nothing is dispatched", late.sent, [])

# ══ 4. the loop: event-driven with a 2 s idle tick, no transaction across the wait ═════════════
print("# 4. loop")
loop = S.Scheduler(STORE, CFG, None, CLOCK)
stop = threading.Event()
th = threading.Thread(target=loop.run_forever, args=(stop,), daemon=True)
th.start()
time.sleep(0.3)
first = loop.ticks
loop.wake()
time.sleep(0.3)
C.check("wake() runs a tick at once", loop.ticks > first, True)
before = loop.ticks
time.sleep(2.5)
C.check("idle: about one tick per 2 s", 1 <= loop.ticks - before <= 2, True)
STORE.journal_node(request_id="probe-write", kind="node", data={"event": "probe"})
C.check("no store transaction is held across the wait (another write goes through)", True, True)
stop.set()
loop.wake()
th.join(5)
C.check("stop ends the loop", th.is_alive(), False)
loop.request_cancel("run-x")
loop.request_reconcile(None)
C.check("cancel and reconcile requests are recorded for the supervisor (T8)",
        (loop.cancel_requests, loop.reconcile_requests), (["run-x"], [None]))
ticked = []
S.Scheduler(STORE, CFG, None, CLOCK, before_tick=lambda: ticked.append(1)).tick()
C.check("before_tick (the supervisor's upkeep) runs at the start of every tick", ticked, [1])

STORE.close()
shutil.rmtree(ROOT, ignore_errors=True)
C.done()
