#!/usr/bin/env python3
"""Round 14 (operator 2026-12-21): the G1 driver's K3 and K3dual runs may run SIMULTANEOUSLY on the installed node, and the
driver proves it before any credential exposure check.

The 6742b8a window's K3 FAILED because every fixture run declared footprint docs/**: the product's scheduler
(forgesched.policy.ready_set) never runs two tasks whose footprints overlap, node-wide across runs, so the ungranted runs
started only after the granted run closed (integration.md §7.46). The fix is driver-only: pairwise disjoint footprints.

What this test checks (deterministic, no daemon):
 1. The driver's footprint constants are pairwise disjoint under the product's own footprints_overlap; the driver's real
    `mkreq` (extracted from g1-guest.sh, run under bash) writes them into scope.paths, which the product turns into the
    task footprint (forgesched.dispatch.footprint_of).
 2. Every scheduler constraint, on a REAL store with the product's R.submit and Scheduler and the node's DEFAULT bounds
    (runner.json without a node section, as the installed node writes it: concurrency 2, run_concurrency 2): with the
    granted run's execute attempt live (claimed and held), the ungranted runs' prepare tasks are dispatched beside it, one
    at a time in the free node slot, every one before the granted attempt ends; start prerequisites, approvals and budget
    are what the requests carry.
    NEGATIVE CONTROL: the same scenario with the old overlapping docs/** footprints dispatches nothing beside the live
    attempt (the 6742b8a failure, reproduced), and a granted footprint of docs/** blocks the K3dual claude-code run.
 3. The in-window co-liveness judge (wf008c-g1-node.py colive_judge) on tick fixtures: co-live passes; the serialized
    order of the 6742b8a window fails as "not concurrent"; a failed listing is fatal, never empty; harness mode counts a
    run only through its harness worker (wrk + egr relay of the same attempt), never through a gate container.
 4. The driver calls pa_colive before every exposure check of k3 (pa_k7live, k3judge) and k3dual (wait_closed, the
    k3dual judge, the leak search), in the right mode.
Run: python3 scripts/tests/wf008c-g1-concurrency.test.py
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(HERE))
SCRIPTS = os.path.join(REPO_ROOT, "wellforge-plugin", "scripts")
G1 = os.path.join(REPO_ROOT, "specs", "20261211-controlled-egress", "g1")
for p in (SCRIPTS, os.path.join(SCRIPTS, "tests"), os.path.join(REPO_ROOT, "adapters", "runtime")):
    if p not in sys.path:
        sys.path.insert(0, p)
import forgerun_testlib as T  # noqa: E402
from forgerun import FakeClock, Store  # noqa: E402
from forgesched import config as CF  # noqa: E402
from forgesched import dispatch as D  # noqa: E402
from forgesched import policy as P  # noqa: E402
from forgesched import request as R  # noqa: E402
from forgesched import scheduler as S  # noqa: E402
from wellforge_harness.fake import FakeExecutionAdapter  # noqa: E402

C = T.Checker("wf008c-g1-concurrency")
GUEST = open(os.path.join(G1, "g1-guest.sh")).read()
PHASES = open(os.path.join(G1, "g1-phases-a.sh")).read()
_spec = importlib.util.spec_from_file_location("g1node", os.path.join(HERE, "wf008c-g1-node.py"))
NODE = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(NODE)


def const(name):
    m = re.search(r"^%s='([^']+)'$" % name, GUEST, re.M)
    assert m, name
    return m.group(1)


# ══ 1. the driver's footprints ═════════════════════════════════════════════════════════════════
print("# 1. footprints")
FP_A, FP_B, FP_C, FP_DU = const("K3_FP_GRANTED"), const("K3_FP_NONE"), const("K3_FP_REFUSED"), const("K3D_FP_UNGRANTED")
m = re.search(r'"scope":\{"paths":\["([^"]+)"\]\},"envelope":\{"backend":"container","network_policy":"controlled-egress"',
              GUEST[GUEST.index("d7_request() {"):])
FP_HELLO = m.group(1) if m else None
C.check("the k3dual claude-code run's footprint is d7_request's docs/hello.txt", FP_HELLO, "docs/hello.txt")
fp = {k: {"paths": [v], "resources": []} for k, v in
      (("A", FP_A), ("B", FP_B), ("C", FP_C), ("DU", FP_DU), ("HELLO", FP_HELLO or ""))}
for x, y in (("A", "B"), ("A", "C"), ("B", "C"), ("DU", "HELLO")):
    C.check("footprints %s (%s) and %s (%s) are disjoint under the product's footprints_overlap"
            % (x, fp[x]["paths"][0], y, fp[y]["paths"][0]), P.footprints_overlap(fp[x], fp[y]), False)
C.check("NEGATIVE CONTROL: the old docs/** overlaps each of them",
        [P.footprints_overlap({"paths": ["docs/**"]}, fp[k]) for k in ("A", "B", "C", "DU", "HELLO")], [True] * 5)
C.check("the granted K3 footprint is the synthetic deliverable docs/accept.md (its verify judges that path)", FP_A,
        "docs/accept.md")

# the driver's own mkreq, under bash, writes the footprint into scope.paths (and the default stays docs/**)
m = re.search(r"^mkreq\(\) \{\n.*?^\}\n", GUEST, re.S | re.M)
assert m, "mkreq not found"
TMP = os.path.realpath(tempfile.mkdtemp(prefix="g1conc-"))
os.makedirs(os.path.join(TMP, "req"))


def mkreq(name, footprint=None):
    args = [name, "/r/" + name, "0" * 40, '{"backend":"container","network_policy":"none"}'] + ([footprint] if footprint else [])
    out = subprocess.run(["bash", "-c", 'G1="$1"; SYN=synthetic-acceptance; shift; %s\nmkreq "$@"' % m.group(0), "x", TMP] + args,
                         capture_output=True, text=True, check=True).stdout
    return json.load(open(out))


for name, f in (("k3-granted", FP_A), ("k3-none", FP_B), ("k3-refused", FP_C), ("k3d-ungranted", FP_DU)):
    r = mkreq(name, f)
    C.check("mkreq %s: scope.paths is [%s] and the product's task footprint follows it" % (name, f),
            (r["scope"]["paths"], D.footprint_of(r)), ([f], {"paths": [f], "resources": []}))
C.check("mkreq without a footprint keeps docs/** (every other phase unchanged)", mkreq("plain")["scope"]["paths"], ["docs/**"])
for scen, var in (("k3-granted", "K3_FP_GRANTED"), ("k3-none", "K3_FP_NONE"), ("k3-refused", "K3_FP_REFUSED"),
                  ("k3d-ungranted", "K3D_FP_UNGRANTED")):
    body = PHASES[PHASES.index("phase_k3() {"):PHASES.index("phase_k4n() {")]
    if scen == "k3-granted":
        ok = 'authorized_run k3-granted 1 "$%s"' % var in body
    else:
        ok = bool(re.search(r'mkrepo %s "\$%s"\)"; f="\$\(mkreq %s [^)]*"\$%s"\)"' % (scen, var, scen, var), body))
    C.check("phase passes $%s to the spec frontmatter AND the request of %s (the two must agree)" % (var, scen), ok, True)
m2 = re.search(r"^mkrepo\(\) \{\n.*?^\}\n", GUEST, re.S | re.M)
C.check("mkrepo writes its footprint argument into the spec frontmatter",
        "footprint:\\n  - %s\\n" in m2.group(0) and '"${2:-docs/**}" | fxput' in m2.group(0), True)

# ══ 2. every scheduler constraint, on a real store ═════════════════════════════════════════════
print("# 2. the product's scheduler on a real store, default node bounds")
GITENV = dict({k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, GIT_CONFIG_GLOBAL=os.devnull,
              GIT_CONFIG_NOSYSTEM="1")


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd] + list(args), check=True, capture_output=True, text=True, env=GITENV).stdout.strip()


def sticky(path):
    while True:
        if os.stat(path).st_mode & 0o1000:
            return True
        if os.path.dirname(path) == path:
            return False
        path = os.path.dirname(path)


def world(tag):
    root = os.path.join(TMP, tag)
    repo = os.path.join(root, "repo")
    os.makedirs(os.path.join(repo, "specs", "0001-accept"))
    os.chmod(root, 0o700)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "T")
    with open(os.path.join(repo, "specs", "0001-accept", "spec.md"), "w") as f:
        f.write("---\nid: 1\nrisk: low\nrigor: production\nfootprint:\n  - docs/**\n---\n\n# A\n\n## Goal\n\nx.\n\n- AC-1: x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    state = os.path.join(root, "st")
    os.makedirs(state, 0o700)
    # the installed node's runner.json carries no node section: the scheduler runs on the product defaults
    for name, obj in (("runner.json", {"schema": CF.SCHEMA, "adapters": {"fake": {
            "import_dir": os.path.join(REPO_ROOT, "adapters", "runtime"), "module": "wellforge_harness.fake.exec_adapter",
            "class": "FakeExecutionAdapter", "settings": {"python": sys.executable}}}}),
            ("operators.json", {"operators": [{"uid": os.geteuid(), "roles": ["operator", "approver"]}]})):
        fd = os.open(os.path.join(state, name), os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, json.dumps(obj).encode())
        os.close(fd)
    subprocess.run(["git", "init", "-q", "--bare", os.path.join(state, "repo.git")], check=True, env=GITENV)
    cfg = CF.load(state, allow_sticky=sticky(root))
    clock = FakeClock("2026-12-21T10:00:00.000000Z")
    store = Store.open(os.path.join(state, "repo.git"), clock=clock)
    return {"repo": repo, "base": git(repo, "rev-parse", "HEAD"), "cfg": cfg, "clock": clock, "store": store, "n": [0]}


def submit(w, paths):
    w["n"][0] += 1
    rep = R.submit(w["store"], w["cfg"], {
        "schema": R.SCHEMA, "request_id": "q-%d" % w["n"][0], "repo": w["repo"], "base": w["base"],
        "feature": "specs/0001-accept", "objective": "x", "acceptance": ["AC-1"], "profile": "native",
        "rigor": "production", "declared_risk": "low", "harness": {"adapter": "fake"}, "scope": {"paths": [paths]},
        "envelope": {"backend": "host", "network_policy": "unrestricted"}, "preauthorized": ["spec-approval"]},
        os.geteuid(), {"fake": FakeExecutionAdapter(python=sys.executable)},
        spec_reader=R.git_blob_reader(os.path.join(w["repo"], ".git")), node_profile="trusted_development")
    assert rep["ok"], rep
    w["clock"].advance(1)
    return rep


def claim(w, task_id):
    w["n"][0] += 1
    c = w["store"].claim(request_id="c-%d" % w["n"][0], task_id=task_id, holder="t", duration_s=3600)
    w["store"].bind_execution(request_id="b-%d" % w["n"][0], task_id=task_id, holder="t", token=c["token"],
                              execution_id="x-" + c["attempt_id"])
    return c


def finish(w, task_id, c):
    w["n"][0] += 1
    w["store"].complete(request_id="d-%d" % w["n"][0], task_id=task_id, holder="t", token=c["token"], outcome="succeeded")


def held_granted(w, paths):
    """Run A driven to its execute attempt, claimed and held (the granted worker's hold)."""
    a = submit(w, paths)
    for ref in ("prepare", "spec-approval"):
        finish(w, a["tasks"][ref]["task_id"], claim(w, a["tasks"][ref]["task_id"]))
    return a, claim(w, a["tasks"]["execute"]["task_id"])


def ready(w):
    return [(t["run_id"], t["ref"]) for t in S.Scheduler(w["store"], w["cfg"], lambda t: True, w["clock"]).plan()[2]]


def k3_scenario(tag, fa, fb, fc):
    """-> the ungranted runs' tasks dispatched while A's execute is live, in order (the free slot reused as each ends)."""
    w = world(tag)
    a, ca = held_granted(w, fa)
    b, c = submit(w, fb), submit(w, fc)
    beside = []
    for _ in range(8):                      # each pass: dispatch what the scheduler offers, then let it finish
        offered = [x for x in ready(w) if x[0] in (b["run_id"], c["run_id"])]
        if not offered:
            break
        rid, ref = offered[0]
        tid = (b if rid == b["run_id"] else c)["tasks"][ref]["task_id"]
        live = [x["task_id"] for x in w["store"].live_attempts()]
        assert a["tasks"]["execute"]["task_id"] in live
        beside.append((("B" if rid == b["run_id"] else "C"), ref, len(live) + 1))
        finish(w, tid, claim(w, tid))
    finish(w, a["tasks"]["execute"]["task_id"], ca)
    return w, beside


w, beside = k3_scenario("k3", FP_A, FP_B, FP_C)
C.check("the installed node's defaults: node concurrency 2, run concurrency 2",
        (w["cfg"].concurrency, w["cfg"].run_concurrency), (2, 2))
C.check("K3: with the granted execute attempt live, the scheduler dispatches B's AND C's prepare beside it",
        sorted({(r, ref) for r, ref, _ in beside if ref == "prepare"}), [("B", "prepare"), ("C", "prepare")])
C.check("... never more than the node bound (2) at once", max(n for _, _, n in beside) <= 2, True)
_, neg = k3_scenario("k3-neg", "docs/**", "docs/**", "docs/**")
C.check("NEGATIVE CONTROL (overlapping docs/**, the 6742b8a window): nothing of B or C is dispatched beside the live "
        "granted attempt", neg, [])
_, neg2 = k3_scenario("k3-neg2", FP_A, "docs/**", FP_C)
C.check("NEGATIVE CONTROL: one ungranted run widened to docs/** waits; the disjoint one still runs",
        sorted({r for r, _, _ in neg2}), ["C"])
# K3dual: B (ungranted synthetic, docs/accept.md) held in execute; A (claude-code, docs/hello.txt) must start beside it
for tag, fu, want in (("k3d", FP_DU, True), ("k3d-neg", "docs/**", False)):
    w = world(tag)
    b, cb = held_granted(w, fu)
    a = submit(w, FP_HELLO)
    C.check("K3dual: the claude-code run's prepare %s dispatched beside the held ungranted worker (ungranted footprint %s)"
            % ("IS" if want else "is NOT (NEGATIVE CONTROL)", fu), (a["run_id"], "prepare") in ready(w), want)
    finish(w, b["tasks"]["execute"]["task_id"], cb)
# the other constraints hold as before (they are not what serialized the window); that C's prepare follows in the same
# hold is what k3_scenario above shows (it walks the offers until neither ungranted run has one left)
w = world("k3-bounds")
a, ca = held_granted(w, FP_A)
b = submit(w, FP_B)
tb = claim(w, b["tasks"]["prepare"]["task_id"])
c = submit(w, FP_C)
C.check("node bound: with A's execute and B's prepare live, C waits (one free slot, not two)",
        [x for x in ready(w) if x[0] == c["run_id"]], [])
C.check("start prerequisite: B's execute is never offered while its prepare runs",
        (b["run_id"], "execute") in ready(w), False)
finish(w, b["tasks"]["prepare"]["task_id"], tb)
C.check("... the freed slot goes to the oldest waiting run's next task (B's spec-approval), A's execute still live",
        (ready(w)[:1], a["tasks"]["execute"]["task_id"] in [x["task_id"] for x in w["store"].live_attempts()]),
        ([(b["run_id"], "spec-approval")], True))
C.check("the granted run's own next task (review) waits for its execute (start edge), not for the others",
        (a["run_id"], "review") in ready(w), False)

# ══ 3. the in-window concurrency check, on the daemon's event stream ═══════════════════════════
# (operator decision 2026-12-21: gate, verifier and helper containers live ~40-90 ms, below any poll; the 6742b8a window's
# sampler saw none of them, so concurrency and the short-lived evidence come from the daemon's events)
print("# 3. concurrency from daemon events")
W = "aaaaaaaaaaaa" + "0" * 52


def evs(*rows, started=True, stopped=True):
    lines = [json.dumps({"collector": "started", "t": 1})] if started else []
    for t, action, cid, run, kind, att, *cfg in rows:
        r = {"t": t, "action": action, "id": cid, "name": "wf-%s-%s" % (kind, cid[:6]), "run": run, "kind": kind,
             "attempt": att, "role": None, "exit": None}
        if action == "create":
            r["config"] = cfg[0] if cfg else ({"value_hits": 0, "open_stdin": True, "attach_stdin": True, "bootstrap": True}
                                              if att in ("a-exe", "a-rev") and kind == "wrk" else
                                              {"value_hits": 0, "open_stdin": False, "attach_stdin": False, "bootstrap": False})
            if r["config"] == "MISS":
                r["config"], r["config_miss"] = None, "HTTP 404"
        lines.append(json.dumps(r))
    if stopped:
        lines.append(json.dumps({"collector": "stopped", "t": 9e18, "reason": "stop_file", "clean": True}))
    return "\n".join(lines) + "\n"


def cont(t0, t1, cid, run, kind, att, cfg=None):
    rows = [(t0 - 5, "create", cid, run, kind, att) + ((cfg,) if cfg is not None else ()), (t0, "start", cid, run, kind, att)]
    if t1 is not None:
        rows += [(t1, "die", cid, run, kind, att), (t1 + 3, "destroy", cid, run, kind, att)]
    return rows


GW = cont(100, 1000, W, "ra", "wrk", "a-exe") + cont(95, 1002, "e" * 64, "ra", "egr", "a-exe")
ok = evs(*(GW + cont(300, 340, "b" * 64, "rb", "wrk", "b-prep") + cont(400, 440, "c" * 64, "rc", "wrk", "c-prep")))
C.check("co-live: each ungranted run had a container start while the granted worker ran (a 40 ms container counts)",
        NODE.colive_events(ok, W[:12], ["rb", "rc"])[0], 0)
serial = evs(*(GW + cont(1100, 1140, "b" * 64, "rb", "wrk", "b-prep") + cont(1200, 1240, "c" * 64, "rc", "wrk", "c-prep")))
code, why = NODE.colive_events(serial, W[:12], ["rb", "rc"])
C.check("NEGATIVE CONTROL (the 6742b8a order: the ungranted runs only after the granted worker ended): not concurrent",
        (code, "not concurrent" in why), (1, True))
C.check("not yet: the worker running, the runs not started", NODE.colive_events(evs(*cont(100, None, W, "ra", "wrk", "a")),
                                                                                 W[:12], ["rb"])[0], 3)
C.check("not yet: the worker not yet in the stream", NODE.colive_events(evs(), W[:12], ["rb"])[0], 3)
C.check("a stream whose collector never started is refused", NODE.colive_events(evs(started=False), W[:12], ["rb"])[0], 1)
C.check("a malformed stream is refused, never skipped", NODE.colive_events(ok + "{not json\n", W[:12], ["rb"])[0], 1)
C.check("a container started BEFORE the granted worker does not count",
        NODE.colive_events(evs(*(cont(50, 60, "b" * 64, "rb", "wrk", "b") + GW)), W[:12], ["rb"])[0], 1)
C.check("bad arguments are refused", [NODE.colive_events(ok, W[:12], [])[0], NODE.colive_events(ok, "abc", ["rb"])[0]], [1, 1])
HELD = cont(100, None, W, "rb", "wrk", "b-exe")      # still held
gate_only = evs(*(HELD + cont(300, 380, "d" * 64, "ra", "wrk", "a-gate")))
C.check("harness mode: a gate container of the granted run does NOT count (its attempt has no relay)",
        NODE.colive_events(gate_only, W[:12], ["ra"], harness=True)[0], 3)
C.check("... while mode any counts it", NODE.colive_events(gate_only, W[:12], ["ra"])[0], 0)
harn = evs(*(HELD + cont(290, 900, "d" * 64, "ra", "egr", "a-x") + cont(300, 880, "f" * 64, "ra", "wrk", "a-x")))
C.check("harness mode: the run's wrk whose attempt has an egr relay counts",
        NODE.colive_events(harn, W[:12], ["ra"], harness=True)[0], 0)
C.check("the poll mode is refused by the helper (only --events is judged)",
        subprocess.run([sys.executable, "-I", os.path.join(HERE, "wf008c-g1-node.py"), "colive", "--ticks", os.devnull,
                        "--worker", W, "--run", "rb"], capture_output=True).returncode, 1)

# ══ 4. the short-lived container judge (events + launch configuration + durable records) ═══════════
print("# 4. K3 event judge")


def att(aid, launched=None):
    return {"attempt_id": aid, "launched": launched}


def facts(run, tasks, a1=(), exposures=()):
    return {"run": {"run_id": run}, "tasks": [{"ref": ref, "attempts": [att(*x) if isinstance(x, tuple) else att(x)
                                                                           for x in atts]} for ref, atts in tasks],
            "a1": [{"attempt_id": x} for x in a1], "exposures": [{"attempt_id": x, "grant_name": "S"} for x in exposures]}


GRANTED_F = facts("ra", [("prepare", ["a-prep"]), ("prepare#hv1", ["a-hv1"]), ("execute", ["a-exe"]), ("review", ["a-rev"]),
                         ("verify", ["a-ver"]), ("verify#hv1", ["a-hv2"]), ("spec-approval", ["a-apr"]), ("close", ["a-cls"])],
                  a1=["a-exe", "a-rev"], exposures=["a-exe", "a-rev"])
B_F = facts("rb", [("prepare", ["b-prep"]), ("prepare#hv1", ["b-hv1"]), ("execute", [("b-exe", False)])])
C_F = facts("rc", [("prepare", ["c-prep"]), ("prepare#hv1", ["c-hv1"]), ("execute", [("c-exe", False)])])


def full(**over):
    rows = list(GW) + cont(1500, 1900, "r" * 64, "ra", "wrk", "a-rev")
    n = [0]

    def c(t0, run, kind, aid, cfg=None):
        n[0] += 1
        return cont(t0, t0 + 60, ("%02d" % n[0]) * 32, run, kind, aid, cfg)
    for aid, run, t0 in (("a-prep", "ra", 20), ("a-hv1", "ra", 40), ("a-ver", "ra", 2000), ("a-hv2", "ra", 2100),
                         ("b-prep", "rb", 300), ("b-hv1", "rb", 380), ("c-prep", "rc", 500), ("c-hv1", "rc", 580)):
        rows += c(t0, run, "wrk", aid, over.get(aid))
    for drop in over.get("drop", ()):
        rows = [r for r in rows if r[5] != drop]
    return evs(*rows, stopped=not over.get("unclean"))


def judge(text, g=GRANTED_F, b=B_F, c=C_F):
    return NODE.k3_events_judge(text, g, b, c, W[:12])


def results(vs):
    return {r for r, _ in vs}


good = judge(full())
C.check("the passing stream: every check PASS (%d)" % len(good), results(good), {"PASS"})
for name, text, want in (
        ("a gate container whose launch configuration holds the value", full(**{"b-prep": {"value_hits": 1}}), "FAIL"),
        ("a gate container whose configuration was not read at create (missed)", full(**{"c-hv1": "MISS"}), "BLOCKED"),
        ("a durable gate attempt with no container in the stream", full(drop=("b-hv1",)), "BLOCKED"),
        ("the ungranted runs started only after the granted worker ended", None, "FAIL"),
        ("a stream that did not stop cleanly", full(unclean=True), "BLOCKED")):
    if text is None:
        rows = list(GW)
        for aid, run, t0 in (("a-prep", "ra", 20), ("a-hv1", "ra", 40), ("b-prep", "rb", 1300), ("b-hv1", "rb", 1380),
                             ("c-prep", "rc", 1500), ("c-hv1", "rc", 1580)):
            rows += cont(t0, t0 + 60, aid.ljust(64, "x"), run, "wrk", aid)
        text = evs(*rows)
        vs = NODE.k3_events_judge(text, facts("ra", [("prepare", ["a-prep"]), ("prepare#hv1", ["a-hv1"]),
                                                      ("execute", ["a-exe"])], a1=["a-exe"], exposures=["a-exe"]), B_F, C_F, W[:12])
    else:
        vs = judge(text)
    C.check("NEGATIVE CONTROL: %s -> %s" % (name, want), want in results(vs), True)
    C.check("... and never an all-PASS", results(vs) == {"PASS"}, False)
vs = judge(full(), b=facts("rb", [("prepare", ["b-prep"]), ("prepare#hv1", ["b-hv1"]), ("execute", [("b-exe", False)])],
                           exposures=["b-prep"]))
C.check("NEGATIVE CONTROL: an exposure row for an ungranted gate attempt FAILS the delivery-absent check",
        any(r == "FAIL" and "exposure row" in t for r, t in vs), True)
vs = judge(full(), g=facts("ra", [("prepare", ["a-prep"]), ("prepare#hv1", ["a-hv1"]), ("execute", ["a-exe"]),
                                                ("review", ["a-rev"]), ("verify", ["a-ver"]), ("verify#hv1", ["a-hv2"])]))
C.check("NEGATIVE CONTROL: the granted harness attempts without exposure rows -> the positive control does not PASS",
        any(r in ("FAIL", "BLOCKED") and "positive control" in t for r, t in vs), True)
orph = full().rstrip("\n").rsplit("\n", 1)
orph = orph[0] + "\n" + "\n".join(evs(*cont(700, 760, "9" * 64, "rb", "wrk", "zz-unknown")).splitlines()[1:-1]) + "\n" + orph[1] + "\n"
C.check("NEGATIVE CONTROL: a container of the runs with no durable attempt -> BLOCKED (reconciliation)",
        any(r == "BLOCKED" and "orphans" in t for r, t in judge(orph)), True)

for name, text, want in (
        ("a short-lived worker launched with stdin open (independent launch-path check)",
         full(**{"b-prep": {"value_hits": 0, "open_stdin": True, "attach_stdin": True, "bootstrap": False}}), "FAIL"),
        ("a short-lived container launched with the bootstrap", full(**{"c-hv1": {"value_hits": 0, "open_stdin": False,
                                                                                 "attach_stdin": False, "bootstrap": True}}), "FAIL")):
    vs = judge(text)
    C.check("NEGATIVE CONTROL: %s -> %s" % (name, want), any(r == want and "launch" in t for r, t in vs), True)
bad = full().replace('"bootstrap": true', '"bootstrap": false')
C.check("NEGATIVE CONTROL: granted workers NOT showing the bootstrap launch -> the launch positive control does not PASS",
        any(r in ("FAIL", "BLOCKED") and "launch positive" not in t and "positive control: the granted execute and review" in t
            for r, t in judge(bad)), True)
extra = full().rstrip("\n").rsplit("\n", 1)
for cid, run, kind, aid, nm in (("7" * 64, "r-other", "wrk", "x-1", "foreign run"), ("6" * 64, "rb", "wrk", None, "no attempt label")):
    rows = "\n".join(evs(*cont(700, 760, cid, run, kind, aid)).splitlines()[1:-1])
    t2 = extra[0] + "\n" + rows + "\n" + extra[1] + "\n"
    C.check("NEGATIVE CONTROL: a wf-* container of %s -> BLOCKED (every container correlated)" % nm,
            any(r == "BLOCKED" and "uncorrelated" in t for r, t in judge(t2)), True)
canary = extra[0] + "\n" + json.dumps({"t": 700, "action": "die", "id": "5" * 64, "name": "wf-canary-rt-1", "run": None,
                                       "kind": None, "attempt": None}) + "\n" + extra[1] + "\n"
C.check("... the runtime's canary is not counted as uncorrelated", any("uncorrelated" in t and r != "PASS"
                                                                         for r, t in judge(canary)), False)
timeout = full().replace('"reason": "stop_file", "clean": true', '"reason": "timeout", "clean": false')
C.check("NEGATIVE CONTROL: a collector that stopped on its timeout is not a clean stop -> BLOCKED",
        any(r == "BLOCKED" and "collector" in t for r, t in judge(timeout)), True)
running = full(drop=())
running = "\n".join(l for l in running.splitlines() if not ('"action": "die"' in l and '"b-hv1"' in l)) + "\n"
C.check("NEGATIVE CONTROL: a container still running when the collector stopped -> BLOCKED",
        any(r == "BLOCKED" and "still running at the stop" in t for r, t in judge(running)), True)
half = ok + '{"t": 5, "action": "sta'
C.check("the live concurrency check leaves out an unterminated last line (being written), not an error",
        NODE.colive_events(half, W[:12], ["rb", "rc"])[0], 0)
C.check("... but a malformed TERMINATED line is still an error", NODE.colive_events(half + "\n", W[:12], ["rb", "rc"])[0], 1)
relay_only = evs(*(GW + cont(300, 340, "b" * 64, "rb", "egr", "b-x") + cont(400, 440, "c" * 64, "rc", "wrk", "c-prep")))
C.check("a relay of an ungranted run does not stand in for its worker in the concurrency check",
        NODE.colive_events(relay_only, W[:12], ["rb", "rc"])[0] != 0, True)

# ══ 5. the collector against a fake daemon: inspects at create, keeps no value ══════════════════════
print("# 5. collector")
import socket as _socket  # noqa: E402
import threading as _th  # noqa: E402

SECRET = "sk-synthetic-" + "q7" * 20
SOCKD = tempfile.mkdtemp(prefix="g1ev-", dir="/tmp")
SOCKP = os.path.join(SOCKD, "d.sock")
srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
srv.bind(SOCKP)
srv.listen(8)
STOP = os.path.join(SOCKD, "stop")
import base64 as _b64  # noqa: E402
CONFIGS = {"c1" * 32: {"Config": {"Cmd": ["/usr/local/bin/python3", "-I", "-S", "/opt/wellforge/bootstrap.py", "--", "x"],
                                  "Env": ["PATH=/usr/bin", "LEAKY=" + _b64.b64encode(SECRET.encode()).decode()],
                                  "OpenStdin": True}, "HostConfig": {"NetworkMode": "none"}},
           "c2" * 32: {"Config": {"Cmd": ["gate"], "Env": ["PATH=/usr/bin"]}, "HostConfig": {"NetworkMode": "none"}}}


def serve():
    while True:
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        req = b""
        while b"\r\n\r\n" not in req:
            d = conn.recv(4096)
            if not d:
                break
            req += d
        path = req.split(b" ", 2)[1].decode() if req else ""
        if path.startswith("/events"):
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n")
            for cid, action, extra in (("c1" * 32, "create", {}), ("c1" * 32, "start", {}),
                                       ("c1" * 32, "exec_start: sh -c echo " + SECRET, {}), ("c2" * 32, "create", {}),
                                       ("c1" * 32, "die", {"exitCode": "0"}), ("zz" * 32, "create", {})):
                attrs = dict({"name": "wf-wrk-" + cid[:4] if cid != "zz" * 32 else "other", "wf.run": "rb",
                              "wf.kind": "wrk", "wf.attempt": "b-1"}, **extra)
                body = json.dumps({"Type": "container", "Action": action, "Actor": {"ID": cid, "Attributes": attrs},
                                   "timeNano": 10}).encode() + b"\n"
                conn.sendall(b"%x\r\n%s\r\n" % (len(body), body))
                import time as _t
                _t.sleep(0.05)
            open(STOP, "w").close()
            _t.sleep(1.0)
            conn.close()
        else:
            cid = path.split("/")[2]
            body = json.dumps(CONFIGS[cid]).encode() if cid in CONFIGS else b'{"message":"no such container"}'
            code = b"200 OK" if cid in CONFIGS else b"404 Not Found"
            conn.sendall(b"HTTP/1.1 " + code + b"\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
            conn.close()


_th.Thread(target=serve, daemon=True).start()
OUTF = os.path.join(SOCKD, "ev.jsonl")
NODE.k3_events(SECRET, SOCKP, OUTF, 20, stop_file=STOP)
srv.close()
raw = open(OUTF, "rb").read()
recs, started, clean = NODE.load_events(raw.decode())
byid = {r["id"]: r for r in recs if r["action"] == "create"}
C.check("the collector wrote a started line and stopped cleanly on its stop file", (started, clean), (True, True))
C.check("every wf-* container was inspected at its create event; a non-wf container is ignored",
        (sorted(byid), "zz" * 32 in byid), (sorted(["c1" * 32, "c2" * 32]), False))
C.check("the launch configuration's value hit is COUNTED in any encoding (base64 in an env value)",
        byid["c1" * 32]["config"]["value_hits"] >= 1, True)
C.check("... and the clean one counts zero", byid["c2" * 32]["config"]["value_hits"], 0)
C.check("only environment NAMES are kept", byid["c1" * 32]["config"]["env_names"], ["LEAKY", "PATH"])
C.check("the bootstrap launch is recognised; the command itself is kept only as a sha256",
        (byid["c1" * 32]["config"]["bootstrap"], len(byid["c1" * 32]["config"]["cmd_sha256"])), (True, 64))
C.check("an exec action's command line is cut to its verb", sorted({r["action"] for r in recs}),
        ["create", "die", "exec_start", "start"])
leaks = [k for k, v in NODE._needles(SECRET).items() if v in raw]
C.check("NO value is written to the stream in any encoding (raw, base64, base64url, hex)", leaks, [])
shutil.rmtree(SOCKD, ignore_errors=True)

# ══ 6. the delivery path, independently: the product refuses delivery without an exposure record ═════
print("# 6. the product's delivery path")
from forgeworker import credentials as CRED  # noqa: E402


class _Fence:
    calls = []

    def __getattr__(self, name):
        _Fence.calls.append(name)
        raise AssertionError("the fence was touched")


class _G:
    def __init__(self, name):
        self.name, self.kind = name, "env"


p = CRED.Prepared([_G("WF008C_SYNTHETIC")], {"WF008C_SYNTHETIC": SECRET})
try:
    CRED.deliver(_Fence(), p, container_id="x", creation_daemon_epoch="e")
    refused = None
except RuntimeError as e:
    refused = str(e)
C.check("NEGATIVE CONTROL: deliver without an exposure record is refused before touching the fence",
        (bool(refused) and "exposure" in refused, _Fence.calls), (True, []))
try:
    CRED.deliver(_Fence(), CRED.Prepared([], {}), container_id="x", creation_daemon_epoch="e")
    refused = None
except RuntimeError as e:
    refused = str(e)
C.check("... and a launch with no grant delivers nothing (refused, zero requests)", (bool(refused), _Fence.calls), (True, []))
try:
    CRED.bootstrap_command(["harness", SECRET], p)
    argv_ok = True
except ValueError:
    argv_ok = False
C.check("a value in the launch command line is refused (values travel on stdin only)", argv_ok, False)
SUP = open(os.path.join(SCRIPTS, "forgesched", "supervisor.py")).read()
argv_fn = SUP[SUP.index("    def _argv(self, store, a, input_sha):"):SUP.index("        return self._launch(store, a)")]
C.check("the native gate's launch info carries no grants (supervisor._argv)", "grants" in argv_fn.split("# WF-008C I13-P1")[1]
        .replace("no grants", ""), False)
C.check("the history verifier's launch carries an empty grant list (supervisor._verifier_attempt)",
        '"grants": [], "lease_s": hv.lease_s' in SUP, True)

# ══ 7. the driver: collector before any submit, concurrency before any exposure check ═════════════
print("# 7. driver order")
k3 = PHASES[PHASES.index("phase_k3() {"):PHASES.index("phase_k3dual() {")]
k3d = PHASES[PHASES.index("phase_k3dual() {"):PHASES.index("phase_k4n() {")]


def before(body, first, *later):
    i = body.find(first)
    return i >= 0 and all(body.find(x) > i for x in later)


C.check("k3: the event collector starts before the first submit",
        before(k3, 'pa_events_start K3 "$G1/work/k3-events.jsonl"', "authorized_run k3-granted", 'submit K3'), True)
C.check("k3: concurrency (events, mode any, both ungranted runs) before pa_k7live and every judge",
        before(k3, 'pa_colive K3 "$w" 300 any "$G1/work/k3-events.jsonl" "$rb" "$rc"', "pa_k7live K3", "k3judge", "k3evjudge"), True)
C.check("k3: the event judge runs and a BLOCKED (4) or FAIL stops the phase",
        ("k3evjudge" in k3, '4) die K3 "short-lived container evidence BLOCKED' in k3), (True, True))
C.check("k3: the stream (no value) is kept as evidence after a clean stop", 'pa_events_stop K3 "$G1/work/k3-events.jsonl"' in k3, True)
C.check("k3dual: the collector starts before the ungranted run's submit",
        before(k3d, 'pa_events_start K3d', 'submit K3d "$f"'), True)
C.check("k3dual: concurrency (events, harness mode) before wait_closed, the k3dual judge and the leak search",
        before(k3d, 'pa_colive K3d "$wb" 840 harness "$G1/work/k3dual-events.jsonl" "$ra"', 'wait_closed K3d "$ra"',
               "k3dualjudge", "leaks --label k3dual"), True)
C.check("k3dual keeps the mandatory live sampling of the ungranted worker (k3 sampler + k3dualjudge)",
        ('"$HELPER" k3 --expected' in k3d, "k3dualjudge" in k3d), (True, True))
C.check("k3: the hold leaves room for the check (600 s hold, 300 s concurrency bound)",
        "set_adapters 600 yes allowed; restart_ready K3" in k3, True)
pc = PHASES[PHASES.index("pa_events_start() {"):PHASES.index("# pa_patch_req SRC DST PROFILE:")]
C.check("the collector runs as root on the exact node socket, the value on stdin only",
        ('k3events --sock "$SOCK"' in pc, "pa_decrypt |" in pc, "sudo" not in pc, "fnsvc" not in pc), (True, True, True, True))

shutil.rmtree(TMP, ignore_errors=True)
C.done()
