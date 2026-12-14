#!/usr/bin/env python3
"""WF-008C I13 / I13-P1, H1 and H7 on a REAL daemon with the PUBLISHED images (integration.md §4.3; the integration CI job
`wf008c-arm64-integration`, linux/arm64, rootful dockerd).

What is real: the daemon; the pinned PUBLISHED worker image (`adapters/worker-image-gate`, definition.json `published`: the
worker contract plus the gate runtime closure, no harness; integration.md §7.6) and the pinned
history-verifier image (`forgesched.historyverify.HISTORY_VERIFIER_IMAGE`, its definition.json `published` equal), already
pulled by `<repository>@<platform manifest digest>` OUTSIDE this suite and recorded on the node by forge-node's own provisioning
path (`forgenode.images.adopt`); WF-008A's `controller_main` in a dedicated controller process per attempt (real fence, real
image verification against the control plane's gate-runtime digest, real container backend); the real supervisor, scheduler,
store, submit pipeline, `RunRepo`; the SHIPPED `native-gate.py --delegate-history` from the worker image's read-only gate
closure; the SHIPPED `verify.py` with the pinned scanner from the verifier image; `parse_output`, `verdict_record`,
`delegated_outcome`. The execute and review steps are the fake execution adapter (no model, no credential, no cost).

Fixtures, exactly as forgeworker-docker.test.py's controller processes: the node identity layers, the data-root evidence and
the interpreter closure walk (this job's interpreter lives under a work directory WF-008A's path rule refuses; the staged
installation is the scenario suite's concern, not this one's). D-NATCONT-1 still refuses native on container at submit until
the prepared widening lands; this suite widens the allowlist IN PROCESS only (as forgesched-nativecontainer.test.py does).

H1: a valid native run on the container backend, depth-1 workers: both delegated gates run in the pinned worker image with
network none, no grants and no mounts; the trusted verifier runs in the pinned verifier image; both history verdicts pass and
are bound to base, revision, plan, run, gate attempt, image and policy version; the done gate accepts.
H7: inside the execute worker's container: `.git/shallow` holds exactly its input commit, `rev-list --all` counts 1, the object
database holds no other commit (the base is absent), every ref names the input, no unreachable object.

Environment: WF_DOCKER_SOCKET, WF_DOCKER_PROFILE (linux-rootful in CI), WF_REQUIRE_DOCKER=1: no daemon, an unpublished or
disagreeing pin, an image that is not present, a gate runtime that is not this checkout's - each is a FAILURE, never a skip.
Run: python scripts/tests/forgesched-nativecontainer-docker.test.py
"""
import hashlib
import json
import os
import shutil
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import forgesched_testlaunch as L  # noqa: E402  - sets the plugin, runtime and test paths


# ═══ node fixtures (forgeworker-docker.test.py's: the identity layers are WF-008B's to provision) ═══════════════════════════════
class Layers:
    platform = "fake"

    def physical_host(self):
        return "h"

    def os_install(self):
        return "o"

    def boot_session(self):
        return "b"

    def boot_time(self):
        return "1.0"


class Accts:
    def groups(self, uid):
        return ({"svc"}, {uid})


class Console:
    def owners(self):
        return set()


def ctl_env(cfg):
    from forgeworker import run as RUN
    return RUN.Env(owners=None, allow_sticky=True, layers=Layers(), accounts=Accts(), console=Console(), euid=os.geteuid(),
                   data_root_reader=lambda: cfg["dr"], closure_check=lambda: True)


if len(sys.argv) > 2 and sys.argv[1] == "--ctl":            # the dedicated controller process of one attempt
    from forgeworker import run as RUN
    _cfg = json.loads(sys.argv[2])
    _res = RUN.controller_main(RUN.RunRequest.from_data(_cfg["request"]), ctl_env(_cfg))
    with open(_cfg["result"] + ".tmp", "w") as _f:
        json.dump(_res, _f, default=str)
    os.rename(_cfg["result"] + ".tmp", _cfg["result"])
    sys.exit(0)

import subprocess  # noqa: E402
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
C = T.Checker("forgesched-nativecontainer-docker")
SOCK = os.environ.get("WF_DOCKER_SOCKET")
REQUIRE = bool(os.environ.get("WF_REQUIRE_DOCKER"))
PROFILE = os.environ.get("WF_DOCKER_PROFILE", "")
EUID = os.geteuid()


def refuse(msg):
    """Nothing can be verified here: under WF_REQUIRE_DOCKER a FAILURE, elsewhere a labelled skip (never a pass)."""
    if REQUIRE:
        print("  FAIL: %s (WF_REQUIRE_DOCKER is set: H1/H7 must run on the real daemon with the published images)" % msg)
        C.failed += 1
        C.done()
    print("# SKIPPED H1/H7 on a real daemon: not a verification - %s. The integration CI (wf008c-arm64-integration) sets "
          "WF_REQUIRE_DOCKER=1, so it cannot be skipped there." % msg)
    sys.exit(0)


from forgenode import images as NI  # noqa: E402
from forgenode.errors import NodeError  # noqa: E402
from forgesched import config as CF  # noqa: E402
from forgesched import gateruntime as GR  # noqa: E402
from forgesched import historyverify as HV  # noqa: E402
from forgesched import scheduler as SCH  # noqa: E402
from forgesched import SchedError  # noqa: E402
from forgesched.request import _query  # noqa: E402
from forgeworker import images as WI  # noqa: E402
from wellforge_harness.fake import FakeExecutionAdapter  # noqa: E402

SV, R = L.SV, L.R
PLUGIN = os.path.join(L.REPO_ROOT, "wellforge-plugin")
WDEF = os.path.join(L.REPO_ROOT, "adapters", "worker-image-gate", "definition.json")   # the published worker (no harness)
HVDEF = os.path.join(L.REPO_ROOT, "adapters", "history-verifier-image", "definition.json")
VERIFY = os.path.join(L.REPO_ROOT, "adapters", "history-verifier-image", "verify.py")
EXEC_WORKER = os.path.join(L.RUNTIME, "wellforge_harness", "fake", "exec_worker.py")
IMAGE_PYTHON = "/usr/local/bin/python3"          # the worker image's interpreter (the pinned python:3.12-slim base)
WORKER_REL, PROBE_REL = "tools/exec_worker.py", "tools/h7_probe.py"
GATE = GR.load_pins(PLUGIN)["root"] + "/scripts/native-gate.py"
DIGEST = GR.digest(PLUGIN)

# ═══ preconditions: a daemon, the published pins, agreeing with each other and with this checkout's gate runtime ════════════
if not SOCK or not os.path.exists(SOCK):
    refuse("no Docker endpoint (WF_DOCKER_SOCKET %s)" % ("is not set" if not SOCK else "names %s, which does not exist" % SOCK))
SOCK = os.path.realpath(SOCK)
try:
    WPIN = NI.definition_published(WDEF)
except NodeError as e:
    refuse("the worker image's publication pin is malformed: %s" % e.message)
if WPIN is None:
    refuse("the worker image (adapters/worker-image-gate/definition.json) is not published")
try:
    HVPUB = HV.require_published()
except SchedError as e:
    refuse("the history-verifier library pin is not published (%s)" % e.detail.get("reason"))
try:
    HVDEF_PUB = NI.definition_published(HVDEF)
except NodeError as e:
    refuse("the history verifier's publication pin is malformed: %s" % e.message)
HVPIN = {k: HV.HISTORY_VERIFIER_IMAGE[k] for k in ("repository", "platform", "manifest_digest", "image_id", "gate_runtime_sha256")}
if HVDEF_PUB != HVPIN:
    refuse("the history verifier's definition.json publication pin %r differs from the library pin %r" % (HVDEF_PUB, HVPIN))
if WPIN.get("gate_runtime_sha256") != DIGEST or HVPIN["gate_runtime_sha256"] != DIGEST:
    refuse("the published images carry gate runtime %s / %s, this checkout's closure is %s: republish from this revision"
           % (WPIN.get("gate_runtime_sha256"), HVPIN["gate_runtime_sha256"], DIGEST))
print("# pins: worker %s@%s (Id %s); verifier %s (Id %s); gate runtime %s"
      % (WPIN["repository"], WPIN["manifest_digest"], WPIN["image_id"], HVPUB["reference"], HVPUB["image_id"], DIGEST))

import forgesched_scenlib as S  # noqa: E402  - the Docker helper (raw API, labels, teardown); nothing here is built

SUITE = os.urandom(4).hex()
DOCKER = S.Docker(SOCK, profile=PROFILE, suite=SUITE)
DOCKER.rt_id = "t-nc-%s" % SUITE
print("# " + DOCKER.provenance())
if PROFILE == "linux-rootful" and DOCKER.rootless:
    refuse("declared linux-rootful but the daemon reports rootless")
VERSION = DOCKER.version
if (VERSION.get("Os"), VERSION.get("Arch")) != ("linux", "arm64"):
    refuse("the published images are linux/arm64; this daemon is %s/%s" % (VERSION.get("Os"), VERSION.get("Arch")))
GROUP = ({"gid": os.stat(SOCK).st_gid, "uids": sorted({0, EUID})} if PROFILE == "linux-rootful" else None)
DR = "t-nc-data-root:%s" % DOCKER.info.get("ID")
TMP = os.path.realpath(__import__("tempfile").mkdtemp(prefix="fsncd-"))


# ═══ the node: provisioned, the two published images adopted, the runtime registered ═════════════════════════════════════════
def provision_node(root):
    from forgeworker import dockerapi as D
    from forgeworker import node as N
    from forgeworker import runtime as RT
    node = os.path.join(root, "node")
    os.makedirs(node, 0o700)
    N.provision(node, profile="trusted_development", service_uid=EUID, interpreter="/opt/wf/bin/python3", reader=Layers(),
                owners=None, allow_sticky=True)
    client = D.DockerClient(SOCK, endpoint=D.EndpointPolicy([D.TrustedPeer(DOCKER.peer.uid, DOCKER.peer.exe)], allow_sticky=True,
                                                            trusted_group=GROUP))
    out = {}
    for kind, defn, pin in (("worker", WDEF, WPIN), ("history-verifier", HVDEF, HVDEF_PUB)):
        ref = "%s@%s" % (pin["repository"], pin["manifest_digest"])
        vi = NI.adopt(client, ref, state_dir=node, definition=defn, kind=kind, published=pin, owners=None, allow_sticky=True)
        out[kind] = vi
        print("#   adopted %s: %s (user %s, gate runtime %s)" % (kind, vi.image_id, vi.user, vi.provenance.get(WI.GATE_FIELD)))
    RT.Runtime.register(node, DOCKER.rt_id, SOCK, canary_image=WPIN["image_id"], authorized_by="admin", allow_sticky=True,
                        data_root_reader=lambda: DR, trusted_peers=[{"uid": DOCKER.peer.uid, "exe": DOCKER.peer.exe}],
                        trusted_group=GROUP)
    return node, out


class RealRunAttempt:
    """`run_attempt` for the supervisor: WF-008A's `controller_main` in a dedicated process (this file, `--ctl`), as
    forgeworker-docker.test.py's controllers. A controller that ends without a result is `controller_died`."""

    def __init__(self, root):
        self.root, self.n, self.requests, self.results = root, 0, [], {}

    def __call__(self, req, *, timeout=None, popen=None):
        self.n += 1
        self.requests.append(req)
        DOCKER.run_ids.add(req.run_id)
        result = os.path.join(self.root, "res-%d.json" % self.n)
        cfg = {"request": req.to_data(), "dr": DR, "result": result}
        p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--ctl", json.dumps(cfg)], start_new_session=True,
                             close_fds=True, stdin=subprocess.DEVNULL)
        try:
            p.wait(timeout or 1800)
        except subprocess.TimeoutExpired:
            p.kill()
            return {"ok": False, "status": "controller_timeout", "run_id": req.run_id, "attempt_id": req.attempt_id,
                    "pid": p.pid, "blocking": None}
        try:
            with open(result) as f:
                out = json.load(f)
        except (OSError, ValueError):
            out = {"ok": False, "status": "controller_died", "run_id": req.run_id, "attempt_id": req.attempt_id,
                   "returncode": p.returncode, "blocking": None}
        self.results[req.attempt_id] = out
        return out


class Watch:
    """What the DAEMON says about each worker container of this runtime (first inspection per attempt): image Id, user, network
    mode and attached networks, mounts. Read from the daemon, not from what the runner asked for."""

    def __init__(self):
        self.by_attempt, self.errors = {}, []
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def _loop(self):
        while not self._stop.is_set():
            try:
                for o in DOCKER.list("containers", "wf.runtime=%s" % DOCKER.rt_id):
                    lab = o.get("Labels") or {}
                    att = lab.get("wf.attempt")
                    if att is None or lab.get("wf.kind") != "wrk" or att in self.by_attempt:
                        continue
                    info = DOCKER.json("GET", "/containers/%s/json" % o["Id"])
                    nets = (info.get("NetworkSettings") or {}).get("Networks") or {}
                    self.by_attempt[att] = {"image": info.get("Image"), "user": (info.get("Config") or {}).get("User"),
                                            "network_mode": (info.get("HostConfig") or {}).get("NetworkMode"),
                                            "networks": sorted(nets),
                                            "binds": [m.get("Source") for m in info.get("Mounts") or [] if m.get("Type") == "bind"]}
            except Exception as e:  # noqa: BLE001 - a container removed between the list and the inspect
                self.errors.append("%s: %s" % (type(e).__name__, str(e)[:120]))
            self._stop.wait(0.05)

    def stop(self):
        self._stop.set()
        self._t.join(10)
        return self


# ═══ the target repository: a docs-only native feature, the fake worker and the H7 probe committed ═══════════════════════════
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
print(json.dumps({"type": "log", "text": "WF_H7 " + json.dumps(out, sort_keys=True)}), flush=True)
rest = sys.argv[sys.argv.index("--") + 1:]
os.execv(rest[0], rest)
'''
REVIEW_OK = "Looks fine.\n\nREVIEW:\nrevision: %s\nverdict: PASS\nacs:\n- AC-1: met\nblocking: none\n"


class ProbeFake(FakeExecutionAdapter):
    """The fake adapter; the execute step's command is prefixed with the committed H7 probe (it execs the worker unchanged)."""

    def launch(self, ctx):
        import dataclasses
        plan = super().launch(ctx)
        if ctx.procedure != "native-review":
            plan = dataclasses.replace(plan, argv=(plan.argv[0], PROBE_REL, "--") + tuple(plan.argv))
        return plan


def script(ctx):
    import re
    if ctx.procedure == "native-review":
        m = re.search(r"Review revision ([0-9a-f]{40})", ctx.objective)
        return [{"do": "init"}, {"do": "final", "text": REVIEW_OK % m.group(1)}, {"do": "result", "status": "success"}]
    return [{"do": "init"}, {"do": "write", "path": "docs/h1.md", "text": "# H1\n\nWritten by the run.\n"},
            {"do": "final", "text": "done"}, {"do": "result", "status": "success"}]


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
    import re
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


# ═══ H1 / H7 ══════════════════════════════════════════════════════════════════════════════════════════════════════════════════
_ALLOW = R.NATIVE_HISTORY_BACKENDS
R.NATIVE_HISTORY_BACKENDS = ("host", "container")      # in process only (module docstring)
with open(EXEC_WORKER) as f:
    _worker_src = f.read()
w = L.World(root=os.path.join(TMP, "world"), clock=None,
            # the baseline (worker, probe, docs/) is committed before the spec, which is committed on its own: the order the
            # plugin's predating check requires on the host and in the trusted verifier alike (CI 49183563608 ran a fixture
            # with everything in one commit, and the verifier correctly refused it as predating work)
            baseline={WORKER_REL: _worker_src, PROBE_REL: PROBE, "docs/.keep": ""},
            files={"specs/0001-demo/spec.md": SPEC})
watch = None
try:
    L.write_private(os.path.join(w.state, "runner.json"),
                    {"schema": CF.SCHEMA, "adapters": {}, "verification": ["native-gate"],
                     "node": {"concurrency": 1, "run_concurrency": 1, "backends": ["container"]}})
    w.cfg = CF.load(w.state, allow_sticky=w.allow_sticky)
    t0 = time.monotonic()
    try:
        node, adopted = provision_node(TMP)
    except (NodeError, Exception) as e:  # noqa: BLE001 - every provisioning refusal is a failure of this suite
        C.failed += 1
        print("  FAIL: the node could not be provisioned with the published images: %s: %s %s"
              % (type(e).__name__, getattr(e, "message", e), json.dumps(getattr(e, "detail", None), default=str)[:400]))
        raise SystemExit
    C.check("the adopted images are exactly the pinned Ids, with this checkout's gate runtime",
            {k: (v.image_id, v.provenance.get(WI.GATE_FIELD)) for k, v in adopted.items()},
            {"worker": (WPIN["image_id"], DIGEST), "history-verifier": (HVPUB["image_id"], DIGEST)})
    CONTAINER = {"runtime_id": DOCKER.rt_id,
                 "image": {"image_id": WPIN["image_id"], "definition": WDEF, "platform": ["linux", "arm64"]},
                 "history_verifier_image": {"image_id": HVPUB["image_id"], "definition": HVDEF, "platform": ["linux", "arm64"]}}
    ad = {"fake": ProbeFake(python=IMAGE_PYTHON, worker=WORKER_REL, script=script, timeout_s=300.0,
                            path_exists=lambda p: p in (IMAGE_PYTHON, WORKER_REL) or p.endswith("/" + WORKER_REL))}
    ct = {"fake": L.EXEC}
    rep = w.submit(ad, paths=("docs/**",), envelope={"backend": "container", "network_policy": "none"})
    ra = RealRunAttempt(TMP)
    sup = w.supervisor(ad, ct, run_attempt=ra, node_state=node, container=CONTAINER)
    sch = SCH.Scheduler(w.store, w.cfg, sup.dispatch, w.clock, before_tick=sup.maintain, **sup.scheduler_kwargs())
    watch = Watch()
    end = time.monotonic() + 2400
    while time.monotonic() < end and w.store.run_view(rep["run_id"])["state"] == "open":
        sch.tick()
        time.sleep(0.2)
    watch.stop()
    v = w.store.run_view(rep["run_id"])
    by = {t["ref"]: t for t in v["tasks"]}
    print("#   run %s: %s %s in %.0fs; tasks %s" % (rep["run_id"], v["state"], reason(w, rep), time.monotonic() - t0,
                                                   sorted((r, t["state"]) for r, t in by.items())))
    for r_, t in sorted(by.items()):
        for a in t.get("attempts") or []:
            d = detail_of(w, a["attempt_id"]) or {}
            print("#     %-12s %s %s class=%s delegated=%s why=%s" % (r_, a["attempt_id"][:16], a.get("state"), d.get("class"),
                                                                     d.get("delegated"), str(d.get("delegated_why"))[:160]))
    if (v["state"], reason(w, rep)) != ("closed", "accepted"):
        # diagnosable from the CI log alone: every attempt's exit code and the bounded tail of its combined output
        for r_, t in sorted(by.items()):
            for a in t.get("attempts") or []:
                res = ra.results.get(a["attempt_id"]) or {}
                print("#   [diag] %-12s %s status=%s exit=%s" % (r_, a["attempt_id"], res.get("status"),
                                                                 (res.get("exit") or {}).get("exit_code")))
                for ln in tail(output_of(w, rep["run_id"], a["attempt_id"])).splitlines():
                    print("#   [diag]   | %s" % ln)

    C.check("H1 every task succeeded (prepare, execute, review, verify, close; one verifier task per gate), the run closed accepted",
            (sorted((r_, t["state"]) for r_, t in by.items()), v["state"], reason(w, rep)),
            (sorted([("prepare", "succeeded"), ("prepare#hv1", "succeeded"), ("spec-approval", "succeeded"),
                     ("execute", "succeeded"), ("review", "succeeded"), ("verify", "succeeded"), ("verify#hv1", "succeeded"),
                     ("close", "succeeded")]), "closed", "accepted"))
    gates = [q for q in ra.requests if GATE in q.spec["argv"]]
    hvs = [q for q in ra.requests if HV.HISTORY_VERIFIER_IMAGE["verifier_path"] in q.spec["argv"]]
    C.check("H1 the gates ran as WF-008A container attempts: the closure's pinned interpreter, -I, --delegate-history, network "
            "none, no grants, no credential, the pinned worker image",
            [(q.spec["argv"][0], q.spec["argv"][1], q.spec["argv"][-1], q.backend, q.network_policy, list(q.grants),
              list(q.spec["required_credential_names"]), q.image["image_id"]) for q in gates],
            [(GR.load_pins(PLUGIN)["interpreter"]["path"], "-I", "--delegate-history", "container", "none", [], [],
              WPIN["image_id"])] * 2)
    C.check("H1 the verifier ran as its own WF-008A attempt: the pinned verifier image, its pinned argv, network none, no grants",
            [(q.backend, q.network_policy, list(q.grants), q.image["image_id"], q.spec["argv"]) for q in hvs],
            [("container", "none", [], HVPUB["image_id"], HV.verifier_argv())] * 2)
    seen = watch.by_attempt
    wanted = {q.attempt_id: q for q in gates + hvs}
    C.check("H1 the DAEMON's view of every gate and verifier container: the pinned image Id, user 10001, network none, no bind "
            "mount (the runner's request is not taken for it)",
            sorted((seen.get(a, {}).get("image"), str(seen.get(a, {}).get("user")).split(":")[0], seen.get(a, {}).get("network_mode"),
                    seen.get(a, {}).get("networks"), seen.get(a, {}).get("binds")) for a in wanted),
            sorted([(WPIN["image_id"], "10001", "none", ["none"], [])] * 2 +
                   [(HVPUB["image_id"], "10001", "none", ["none"], [])] * 2))
    gate_outs = {q.spec["argv"][q.spec["argv"].index(GATE) + 1]: output_of(w, q.run_id, q.attempt_id) for q in gates}
    C.check("H1 the SHIPPED native-gate.py in the image delegated history and never accepted on its own (pending-verifier)",
            {p: '"pending-verifier"' in o for p, o in gate_outs.items()}, {"prepare": True, "verify": True})
    patt, vatt_ = last_attempt(by, "prepare"), last_attempt(by, "verify")
    C.check("H1 both gate steps ran (prepare and verify each have an attempt)", (patt is not None, vatt_ is not None), (True, True))
    pdet = (detail_of(w, patt["attempt_id"]) if patt else None) or {}
    vdet = (detail_of(w, vatt_["attempt_id"]) if vatt_ else None) or {}
    C.check("H1 both gate steps record the trusted verdict and its decision in their own completion",
            (pdet.get("delegated"), pdet.get("gate_verdict"), vdet.get("delegated"), vdet.get("gate_verdict")),
            ("accepted", "accepted", "accepted", "accepted"))
    prec, vrec = pdet.get("history_verdict") or {}, vdet.get("history_verdict") or {}
    plan_sha = _query(w.store, "SELECT plan_sha256 FROM runs WHERE run_id = ?", (rep["run_id"],))[0]["plan_sha256"]
    vatt = vatt_["attempt_id"] if vatt_ else None
    eatt = last_attempt(by, "execute")
    C.check("H1 verdicts bound to the base, the revision, the plan, the run, the gate attempt, the image and the policy version",
            (prec.get("base"), prec.get("revision"), vrec.get("base"), vrec.get("revision"), vrec.get("plan_hash"),
             vrec.get("run_id"), vrec.get("attempt_id"), vrec.get("gate_attempt_id"), vrec.get("image_id"),
             vrec.get("policy_version")),
            (w.base, w.base, w.base, ((eatt or {}).get("delivery") or {}).get("output_sha", "<no execute delivery>"), plan_sha, rep["run_id"], vatt, vatt,
             HVPUB["image_id"], sup._policy_version()))
    C.check("H1 prepare: history and predating pass; verify: every delegated check passes (real scanner, real git, in the image)",
            (prec.get("checks"), vrec.get("checks")),
            ({"history": "pass", "predating": "pass"},
             {k: "pass" for k in ("history", "predating", "assessment", "secret-scan", "linear-history", "commit-lint")}))
    with open(VERIFY, "rb") as f:
        vsha = hashlib.sha256(f.read()).hexdigest()
    C.check("H1 the verdict names the verifier the image carries (the pinned verify.py)", vrec.get("verifier_sha256"), vsha)
    print("#   verifier binding: scanner %s, config %s" % (vrec.get("scanner_sha256"), vrec.get("config_sha256")))

    # H7: what history the execute worker had, read from inside its own container
    C.check("H7 the execute step ran (it has an attempt)", eatt is not None, True)
    eid = (eatt or {}).get("attempt_id")
    einput = next((q.sha for q in ra.requests if q.attempt_id == eid), None)
    pr = (probe_of(output_of(w, rep["run_id"], eid)) if eid else None) or {}
    print("#   H7 probe: %s" % json.dumps(pr, sort_keys=True)[:1200])
    C.check("H7 the probe ran inside the execute worker's container (its record is in the attempt output)", bool(pr), True)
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
    C.check("the watcher saw every attempt it needed without errors that hid one", [a for a in wanted if a not in seen], [])
except SystemExit:
    pass
except Exception as e:  # noqa: BLE001
    C.failed += 1
    import traceback
    traceback.print_exc()
    print("  FAIL: the H1/H7 scenario raised %s: %s" % (type(e).__name__, e))
finally:
    if watch is not None:
        watch.stop()
    R.NATIVE_HISTORY_BACKENDS = _ALLOW
    try:
        left, _img = DOCKER.teardown()
        print("# teardown: left on the daemon by this suite: %s" % left)
        C.check("teardown: nothing of this suite is left on the daemon (containers, networks, volumes)", left, {})
        present = {k: DOCKER.call("GET", "/images/%s/json" % i)[0] == 200 for k, i in
                   (("worker", WPIN["image_id"]), ("verifier", HVPUB["image_id"]))}
        C.check("teardown: the pinned images are left in place (this suite never removes what it did not create)",
                present, {"worker": True, "verifier": True})
    except Exception as e:  # noqa: BLE001
        C.failed += 1
        print("  FAIL: teardown raised %s: %s" % (type(e).__name__, e))
    w.close()
    shutil.rmtree(TMP, ignore_errors=True)
C.done()
