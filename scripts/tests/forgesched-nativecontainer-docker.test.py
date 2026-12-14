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
from forgeworker import images as WI  # noqa: E402

SV, R = L.SV, L.R
PLUGIN = os.path.join(L.REPO_ROOT, "wellforge-plugin")
WDEF = os.path.join(L.REPO_ROOT, "adapters", "worker-image-gate", "definition.json")   # the published worker (no harness)
HVDEF = os.path.join(L.REPO_ROOT, "adapters", "history-verifier-image", "definition.json")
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


# ═══ the target repository, the fake worker and probe, the checks: forgesched_h1 (shared with the Docker-free replay, RG) ══════
import forgesched_h1 as H  # noqa: E402


# ═══ H1 / H7 ══════════════════════════════════════════════════════════════════════════════════════════════════════════════════
_ALLOW = R.NATIVE_HISTORY_BACKENDS
R.NATIVE_HISTORY_BACKENDS = ("host", "container")      # in process only (module docstring)
w = H.world(os.path.join(TMP, "world"), clock=None)
watch = None
try:
    H.runner_config(w, CF)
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
    ad, ct = H.adapters()
    rep = H.submit(w, ad)
    ra = RealRunAttempt(TMP)
    sup = w.supervisor(ad, ct, run_attempt=ra, node_state=node, container=CONTAINER)
    sch = SCH.Scheduler(w.store, w.cfg, sup.dispatch, w.clock, before_tick=sup.maintain, **sup.scheduler_kwargs())
    watch = Watch()
    end = time.monotonic() + 2400
    while time.monotonic() < end and w.store.run_view(rep["run_id"])["state"] == "open":
        sch.tick()
        time.sleep(0.2)
    watch.stop()
    print("#   run took %.0fs" % (time.monotonic() - t0))
    H.summary(w, rep, ra.results)
    gates, hvs = H.check_run(C, w, rep, sup, ra.requests, ra.results, worker_image=WPIN["image_id"],
                             verifier_image=HVPUB["image_id"], verifier_argv=HV.verifier_argv())
    seen = watch.by_attempt
    wanted = {q.attempt_id: q for q in gates + hvs}
    # Attached networks: the daemon lists the `none` endpoint once the container is started, and nothing before (Docker 28
    # inspected at create: NetworkMode none, Networks {}; CI 49196886448). Both mean no network; any OTHER name is a failure.
    C.check("H1 the DAEMON's view of every gate and verifier container: the pinned image Id, user 10001, network none (no "
            "network attached but `none`), no bind mount (the runner's request is not taken for it)",
            sorted((seen.get(a, {}).get("image"), str(seen.get(a, {}).get("user")).split(":")[0], seen.get(a, {}).get("network_mode"),
                    seen.get(a, {}).get("networks") in ([], ["none"]), seen.get(a, {}).get("binds")) for a in wanted),
            sorted([(WPIN["image_id"], "10001", "none", True, [])] * 2 +
                   [(HVPUB["image_id"], "10001", "none", True, [])] * 2))
    C.check("H1 ... and every gate and verifier container the daemon showed has no network but `none`",
            sorted({n for a in wanted for n in (seen.get(a, {}).get("networks") or [])} - {"none"}), [])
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
