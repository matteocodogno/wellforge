"""The H1/H7 scenario of WF-008C I13 / I13-P1, shared by the real-daemon suite (forgesched-nativecontainer-docker.test.py) and its
Docker-free replay (forgesched-nativecontainer.test.py, section RG). NOT shipped.

One definition of the target repository (a docs-only native feature, the fake worker and the H7 probe committed as the baseline,
the spec on its own commit after it), of the fake execution adapter's behaviour (execute writes docs/h1.md, review passes the
revision it was asked about), and of the checks on the run's outcome that do not need a daemon: the replay can only catch the next
real-daemon failure if it runs the SAME scenario and asserts the SAME outcome.
"""
import dataclasses
import hashlib
import json
import os
import re

import forgesched_testlaunch as L

from forgesched import gateruntime as GR
from forgesched import historyverify as HV
from forgesched.request import _query
from wellforge_harness.fake import FakeExecutionAdapter

PLUGIN = os.path.join(L.REPO_ROOT, "wellforge-plugin")
VERIFY = os.path.join(L.REPO_ROOT, "adapters", "history-verifier-image", "verify.py")
EXEC_WORKER = os.path.join(L.RUNTIME, "wellforge_harness", "fake", "exec_worker.py")
IMAGE_PYTHON = "/usr/local/bin/python3"          # the worker image's interpreter (the pinned python:3.12-slim base)
WORKER_REL, PROBE_REL = "tools/exec_worker.py", "tools/h7_probe.py"
GATE = GR.load_pins(PLUGIN)["root"] + "/scripts/native-gate.py"

SPEC = ("---\nid: 1\nrisk: low\nrigor: production\nprofile: native\nfootprint:\n  - docs/**\n---\n\n# Demo\n\n"
        "## Goal\n\nDocument it.\n\n- AC-1: done\n")
# Runs inside the execute worker's container, before the fake worker (it then execs it unchanged): what history the worker has.
PROBE = r'''import json, os, subprocess, sys
env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0")
def g(*a):
    r = subprocess.run(["git"] + list(a), capture_output=True, text=True, env=env)
    return r.stdout.strip() if r.returncode == 0 else "rc=%d %s" % (r.returncode, r.stderr.strip()[:200])
gd = g("rev-parse", "--absolute-git-dir")
sh = os.path.join(gd, "shallow")
objs = [l.split() for l in g("cat-file", "--batch-all-objects", "--batch-check").splitlines() if l.strip()]
out = {"head": g("rev-parse", "HEAD"), "shallow": open(sh).read().split() if os.path.exists(sh) else None,
       "rev_list_all": g("rev-list", "--all", "--count"),
       "refs": [l.split(" ", 1) for l in g("for-each-ref", "--format=%(objectname) %(refname)").splitlines() if l],
       "commits": sorted(o[0] for o in objs if len(o) > 1 and o[1] == "commit"),
       "unreachable": [l for l in g("fsck", "--unreachable", "--no-reflogs", "--no-progress").splitlines() if l],
       "promisor": g("config", "--get", "remote.origin.promisor"), "alternates": os.path.exists(os.path.join(gd, "objects", "info", "alternates"))}
# the comparison a review makes (prompts.py step 3): the feature's `base:` (prepare records it in the spec) against HEAD
import glob, re
bases = [m.group(1) for f in sorted(glob.glob("specs/*/spec.md")) for m in [re.search(r'(?m)^base: *"?([0-9a-f]{40,64})"? *$', open(f).read())] if m]
out["spec_base"] = bases[0] if bases else None
out["diff_base"] = g("diff", "--name-status", bases[0], "HEAD") if bases else None
print(json.dumps({"type": "log", "text": "WF_H7 " + json.dumps(out, sort_keys=True)}), flush=True)
rest = sys.argv[sys.argv.index("--") + 1:]
os.execv(rest[0], rest)
'''
REVIEW_OK = "Looks fine.\n\nREVIEW:\nrevision: %s\nverdict: PASS\nacs:\n- AC-1: met\nblocking: none\n"


class ProbeFake(FakeExecutionAdapter):
    """The fake adapter; the execute step's command is prefixed with the committed H7 probe (it execs the worker unchanged)."""

    def launch(self, ctx):
        plan = super().launch(ctx)
        return dataclasses.replace(plan, argv=(plan.argv[0], PROBE_REL, "--") + tuple(plan.argv))


def script(ctx):
    if ctx.procedure == "native-review":
        m = re.search(r"Review revision ([0-9a-f]{40})", ctx.objective)
        return [{"do": "init"}, {"do": "final", "text": REVIEW_OK % m.group(1)}, {"do": "result", "status": "success"}]
    return [{"do": "init"}, {"do": "write", "path": "docs/h1.md", "text": "# H1\n\nWritten by the run.\n"},
            {"do": "final", "text": "done"}, {"do": "result", "status": "success"}]


def world(root, **kw):
    """The target repository: the baseline (worker, probe, docs/) committed BEFORE the spec, which is committed on its own - the
    order the plugin's predating check requires on the host and in the trusted verifier alike (CI 49183563608 ran a fixture with
    everything in one commit, and the verifier correctly refused it as predating work)."""
    with open(EXEC_WORKER) as f:
        worker_src = f.read()
    return L.World(root=root, baseline={WORKER_REL: worker_src, PROBE_REL: PROBE, "docs/.keep": ""},
                   files={"specs/0001-demo/spec.md": SPEC}, **kw)


def runner_config(w, CF, container):
    """The node's runner config, with the node's container config (submit accepts native on container only where it names the
    published verifier image: `request.native_history_verifier`)."""
    import dataclasses
    L.write_private(os.path.join(w.state, "runner.json"),
                    {"schema": CF.SCHEMA, "adapters": {}, "verification": ["native-gate"],
                     "node": {"concurrency": 1, "run_concurrency": 1, "backends": ["container"]}})
    w.cfg = dataclasses.replace(CF.load(w.state, allow_sticky=w.allow_sticky), container=container)


def adapters():
    """The execution adapters of the run (in-image interpreter and worker path, as the worker image runs them)."""
    return ({"fake": ProbeFake(python=IMAGE_PYTHON, worker=WORKER_REL, script=script, timeout_s=300.0,
                               path_exists=lambda p: p in (IMAGE_PYTHON, WORKER_REL) or p.endswith("/" + WORKER_REL))},
            {"fake": L.EXEC})


def submit(w, ad):
    return w.submit(ad, paths=("docs/**",), envelope={"backend": "container", "network_policy": "none"})


# ── reading the run ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def detail_of(w, attempt_id):
    rows = _query(w.store, "SELECT data FROM journal WHERE attempt_id = ? AND type = 'task.completed'", (attempt_id,))
    return json.loads(rows[-1]["data"]).get("detail") if rows else None


def reason(w, rep):
    rows = _query(w.store, "SELECT data FROM journal WHERE run_id = ? AND type = 'fact.recorded' "
                           "AND json_extract(data, '$.kind') = 'lifecycle' ORDER BY id", (rep["run_id"],))
    return json.loads(rows[-1]["data"])["data"]["events"][0]["state_reason"] if rows else None


def output_of(w, run_id, attempt_id):
    try:
        with open(os.path.join(w.state, "attempts", run_id, attempt_id, "output.log"), "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def tail(text, lines=25, chars=1500):
    """A bounded tail of an attempt's output for the CI log. The output is WF-008A's combined, redacted output.log; this suite
    grants no credential, and anything shaped like one is masked again here (a diagnostic never prints a secret)."""
    t = "\n".join((text or "").splitlines()[-lines:])[-chars:]
    return re.sub(r"(?i)((?:token|secret|password|passwd|authorization|api[_-]?key)[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]+", r"\1***", t)


def last_attempt(by, ref):
    """The task's last attempt, or None when the task or its attempt never existed (a FAIL check, never an IndexError)."""
    atts = (by.get(ref) or {}).get("attempts") or []
    return atts[-1] if atts else None


def probe_of(text):
    for ln in text.splitlines():
        if "WF_H7 " in ln:
            try:
                return json.loads(json.loads(ln)["text"].split("WF_H7 ", 1)[1])
            except (ValueError, KeyError, IndexError):
                pass
    return None


def outcome_of(text):
    """The `outcome` of the gate's JSON report in an attempt's combined output (the first top-level object), or None."""
    start = text.find("{")
    if start < 0:
        return None
    try:
        obj, _end = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return None
    return obj.get("outcome") if isinstance(obj, dict) else None


def summary(w, rep, results, prefix="#  "):
    """Every attempt's state, class and delegated outcome; on a run that did not close accepted, every attempt's exit and the
    bounded tail of its combined output (diagnosable from the log alone)."""
    v = w.store.run_view(rep["run_id"])
    by = {t["ref"]: t for t in v["tasks"]}
    print("%s run %s: %s %s; tasks %s" % (prefix, rep["run_id"], v["state"], reason(w, rep),
                                          sorted((r, t["state"]) for r, t in by.items())))
    for r_, t in sorted(by.items()):
        for a in t.get("attempts") or []:
            d = detail_of(w, a["attempt_id"]) or {}
            print("%s   %-12s %s %s class=%s delegated=%s why=%s" % (prefix, r_, a["attempt_id"][:16], a.get("state"), d.get("class"),
                                                                   d.get("delegated"), str(d.get("delegated_why") or d.get("why"))[:160]))
    if (v["state"], reason(w, rep)) != ("closed", "accepted"):
        for r_, t in sorted(by.items()):
            for a in t.get("attempts") or []:
                res = results.get(a["attempt_id"]) or {}
                print("%s [diag] %-12s %s status=%s exit=%s error=%s" % (prefix, r_, a["attempt_id"], res.get("status"),
                                                                       (res.get("exit") or {}).get("exit_code"),
                                                                       json.dumps(res.get("error"), default=str)[:300]))
                for ln in tail(output_of(w, rep["run_id"], a["attempt_id"])).splitlines():
                    print("%s [diag]   | %s" % (prefix, ln))
    return v, by


# ── the checks both suites make ──────────────────────────────────────────────────────────────────────────────────────────────
def check_run(C, w, rep, sup, requests, results, *, worker_image, verifier_image, verifier_argv, label="H1"):
    """H1 and H7 as far as they do not need the daemon's own view. `requests`: every WF-008A RunRequest the supervisor issued;
    `results`: {attempt id: the WF-008A result of that attempt}.
    Returns (gates, verifier requests) for the caller's daemon-side checks."""
    v = w.store.run_view(rep["run_id"])
    by = {t["ref"]: t for t in v["tasks"]}
    C.check("%s every task succeeded (prepare, execute, review, verify, close; one verifier task per gate), the run closed accepted"
            % label, (sorted((r_, t["state"]) for r_, t in by.items()), v["state"], reason(w, rep)),
            (sorted([("prepare", "succeeded"), ("prepare#hv1", "succeeded"), ("spec-approval", "succeeded"),
                     ("execute", "succeeded"), ("review", "succeeded"), ("verify", "succeeded"), ("verify#hv1", "succeeded"),
                     ("close", "succeeded")]), "closed", "accepted"))
    gates = [q for q in requests if GATE in q.spec["argv"]]
    hvs = [q for q in requests if HV.HISTORY_VERIFIER_IMAGE["verifier_path"] in q.spec["argv"]]
    C.check("%s the gates ran as WF-008A container attempts: the closure's pinned interpreter, -I, --delegate-history, network "
            "none, no grants, no credential, the pinned worker image" % label,
            [(q.spec["argv"][0], q.spec["argv"][1], q.spec["argv"][-1], q.backend, q.network_policy, list(q.grants),
              list(q.spec["required_credential_names"]), q.image["image_id"]) for q in gates],
            [(GR.load_pins(PLUGIN)["interpreter"]["path"], "-I", "--delegate-history", "container", "none", [], [],
              worker_image)] * 2)
    C.check("%s the verifier ran as its own WF-008A attempt: the pinned verifier image, its pinned argv, network none, no grants"
            % label, [(q.backend, q.network_policy, list(q.grants), q.image["image_id"], q.spec["argv"]) for q in hvs],
            [("container", "none", [], verifier_image, verifier_argv)] * 2)
    # the delegated gate's own verdict is its EXIT 6 (pending-verifier) for both steps; its printed outcome is prepare's
    # readiness ("ready": native-gate prints no "pending-verifier" for prepare) and verify's "pending-verifier"
    gate_outs = {q.spec["argv"][q.spec["argv"].index(GATE) + 1]:
                 (((results.get(q.attempt_id) or {}).get("exit") or {}).get("exit_code"), output_of(w, q.run_id, q.attempt_id))
                 for q in gates}
    C.check("%s the SHIPPED native-gate.py delegated history and never accepted on its own (exit 6 pending-verifier; prepare "
            "ready, verify pending-verifier)" % label,
            {p: (code, outcome_of(o)) for p, (code, o) in gate_outs.items()},
            {"prepare": (6, "ready"), "verify": (6, "pending-verifier")})
    patt, vatt_ = last_attempt(by, "prepare"), last_attempt(by, "verify")
    C.check("%s both gate steps ran (prepare and verify each have an attempt)" % label, (patt is not None, vatt_ is not None),
            (True, True))
    pdet = (detail_of(w, patt["attempt_id"]) if patt else None) or {}
    vdet = (detail_of(w, vatt_["attempt_id"]) if vatt_ else None) or {}
    C.check("%s both gate steps record the trusted verdict and its decision in their own completion" % label,
            (pdet.get("delegated"), pdet.get("gate_verdict"), vdet.get("delegated"), vdet.get("gate_verdict")),
            ("accepted", "accepted", "accepted", "accepted"))
    prec, vrec = pdet.get("history_verdict") or {}, vdet.get("history_verdict") or {}
    plan_sha = _query(w.store, "SELECT plan_sha256 FROM runs WHERE run_id = ?", (rep["run_id"],))[0]["plan_sha256"]
    vatt = vatt_["attempt_id"] if vatt_ else None
    eatt = last_attempt(by, "execute")
    C.check("%s verdicts bound to the base, the revision, the plan, the run, the gate attempt, the image and the policy version"
            % label, (prec.get("base"), prec.get("revision"), vrec.get("base"), vrec.get("revision"), vrec.get("plan_hash"),
                      vrec.get("run_id"), vrec.get("attempt_id"), vrec.get("gate_attempt_id"), vrec.get("image_id"),
                      vrec.get("policy_version")),
            (w.base, w.base, w.base, ((eatt or {}).get("delivery") or {}).get("output_sha", "<no execute delivery>"), plan_sha,
             rep["run_id"], vatt, vatt, verifier_image, sup._policy_version()))
    C.check("%s prepare: history and predating pass; verify: every delegated check passes" % label,
            (prec.get("checks"), vrec.get("checks")),
            ({"history": "pass", "predating": "pass"},
             {k: "pass" for k in ("history", "predating", "assessment", "secret-scan", "linear-history", "commit-lint")}))
    with open(VERIFY, "rb") as f:
        vsha = hashlib.sha256(f.read()).hexdigest()
    C.check("%s the verdict names the verifier the image carries (the pinned verify.py)" % label, vrec.get("verifier_sha256"), vsha)
    print("#   verifier binding: scanner %s, config %s" % (vrec.get("scanner_sha256"), vrec.get("config_sha256")))

    # H7: what history the execute worker had, read from inside its own workspace
    C.check("H7 the execute step ran (it has an attempt)", eatt is not None, True)
    eid = (eatt or {}).get("attempt_id")
    einput = next((q.sha for q in requests if q.attempt_id == eid), None)
    pr = (probe_of(output_of(w, rep["run_id"], eid)) if eid else None) or {}
    print("#   H7 probe: %s" % json.dumps(pr, sort_keys=True)[:1200])
    C.check("H7 the probe ran inside the execute worker's workspace (its record is in the attempt output)", bool(pr), True)
    C.check("H7 the worker's HEAD is its input commit, which descends from the base (the run's history is complete runner-side)",
            (pr.get("head"), bool(einput) and L.git(w.run_repo.path, "merge-base", "--is-ancestor", w.base, einput) == ""),
            (einput or "<no execute input>", True))
    C.check("H7 .git/shallow holds exactly the input commit; rev-list --all counts 1",
            (pr.get("shallow"), pr.get("rev_list_all")), ([einput], "1"))
    C.check("H7 the object database holds no other commit (the base, when it is not the input, and all earlier history are absent)",
            (pr.get("commits"), w.base in (pr.get("commits") or []) and w.base != einput), ([einput], False))
    C.check("H7 control: runner-side the input has history (so the absence above is the depth-1 workspace's)",
            bool(einput) and int(L.git(w.run_repo.path, "rev-list", "--count", einput)) > 1, True)
    C.check("H7 every ref names the input commit (no other run's or source's ref), no unreachable object, no alternates or promisor",
            (sorted({r_[0] for r_ in pr.get("refs") or []}), pr.get("unreachable"), pr.get("alternates"),
             str(pr.get("promisor")).startswith("rc=")), ([einput], [], False, True))
    # WF-008C §7.32 (second paid D7 run): the review worker must hold the base it compares against. Its workspace gets the
    # base through the reviewed head as OBJECTS (supervisor `_review_depth`), still grafted at its input: no walkable history.
    ratt = last_attempt(by, "review")
    rid = (ratt or {}).get("attempt_id")
    rq = next((q for q in requests if q.attempt_id == rid), None)
    rinput = rq.sha if rq else None
    rp = (probe_of(output_of(w, rep["run_id"], rid)) if rid else None) or {}
    print("#   review probe: %s" % json.dumps(rp, sort_keys=True)[:1200])
    want_commits = sorted(L.git(w.run_repo.path, "rev-list", "%s..%s" % (w.base, rinput)).split() + [w.base]) if rinput else []
    C.check("%s review: the probe ran inside the review worker's workspace, whose spec names the run's base" % label,
            (bool(rp), rp.get("spec_base")), (True, w.base))
    C.check("%s review: the workspace depth is base..head plus the base, never the whole history"
            % label, ((rq.depth if rq else None), int(L.git(w.run_repo.path, "rev-list", "--count", rinput)) > len(want_commits)),
            (len(want_commits), True))
    C.check("%s review: the object database holds exactly the base and the commits after it" % label, rp.get("commits"), want_commits)
    C.check("%s review: still grafted at the input (.git/shallow = the input, rev-list --all counts 1), refs name the input only"
            % label, (rp.get("shallow"), rp.get("rev_list_all"), sorted({r_[0] for r_ in rp.get("refs") or []})),
            ([rinput], "1", [rinput]))
    C.check("%s review: `git diff <base> HEAD` in the review workspace is the runner-side base-to-revision diff" % label,
            rp.get("diff_base"), L.git(w.run_repo.path, "diff", "--name-status", w.base, rinput) if rinput else "<no review>")
    # WF-008C §7.39 (third paid D7 run): the review objective states the runner's own preparation commit, verified from the
    # runner's delivery records against repo.git (supervisor `_preparation`): here the REAL native-gate prepare's write
    prows = _query(w.store, "SELECT d.output_sha FROM deliveries d JOIN attempts a ON a.attempt_id = d.attempt_id JOIN task_specs s "
                            "ON s.task_id = a.task_id JOIN tasks t ON t.task_id = a.task_id WHERE t.run_id = ? AND s.procedure = "
                            "'prepare' AND d.delivery_outcome = 'accepted'", (rep["run_id"],))
    prep = prows[0]["output_sha"] if len(prows) == 1 else None
    C.check("%s review objective: the runner's preparation verified (one accepted prepare delivery, its commit adds exactly "
            "`base: \"<base>\"` to the spec), and the review workspace holds that commit" % label,
            ([e[2] for e in sup.events if e[0] == "review_preparation"],
             sup.verify_preparation(w.base, prep, rinput, "specs/0001-demo/spec.md")[0] if prep and rinput else None,
             prep in (rp.get("commits") or [])),
            (["verified"], (prep, w.base, "specs/0001-demo/spec.md", 'base: "%s"' % w.base), True))
    C.check("%s review objective: the implementation delta it names (preparation..revision) is execute's docs/h1.md alone" % label,
            L.git(w.run_repo.path, "diff", "--name-status", prep, rinput) if prep and rinput else None, "A\tdocs/h1.md")
    C.check("%s negative control: the depth-1 execute workspace cannot make that comparison (the base object is absent)"
            % label, (pr.get("spec_base"), str(pr.get("diff_base")).startswith("rc=128")), (w.base, True))
    return gates, hvs
