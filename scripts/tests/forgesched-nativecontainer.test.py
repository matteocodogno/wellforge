#!/usr/bin/env python3
"""WF-008C I13 / amendment I13-P1: the native profile on the container backend, through the real supervisor.

REAL: the store, the submit pipeline, `RunRepo`, the supervisor's native pipeline and its I13 wiring (the pre-launch three-way
gate-runtime check, the delegated gate argv, the verifier's own fenced attempt and task, the bundle and the data-only input
repository, `parse_output`, `verdict_record`, `delegated_outcome` applied to the gate step), the SHIPPED verifier
(`adapters/history-verifier-image/verify.py`, run from this checkout's plugin closure) and the protected provenance record read.

DOUBLE: `run_attempt` is a CONTAINER double. It checks what WF-008A would be asked (backend container, network none, no grants,
the gate-runtime digest on the image, the verifier's argv) and stands in for the container: a gate attempt runs a stand-in that
behaves as `native-gate.py --delegate-history` does (prepare records `base:`; both exit pending-verifier); the verifier attempt
runs the real verify.py on the input repository's one data commit, with a stub scanner (the real-scanner halves are
forgesched-historyverify's). No daemon, no image: H1/H7 against a real daemon are forgesched-nativecontainer-docker.test.py (published images, linux/arm64).

Submit accepts native on container only where the trusted verifier is usable: the library pin published and the node's
container config naming that image. This suite publishes a synthetic pin IN PROCESS (and configures it) to drive the wiring
against synthetic image Ids; with an unpublished pin the submit refusal stands (checked below, and by s16 end to end).
Run: .venv/bin/python scripts/tests/forgesched-nativecontainer.test.py
"""
import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import forgesched_testlaunch as L  # noqa: E402
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgesched import config as CF  # noqa: E402
from forgesched import gateruntime as GR  # noqa: E402
from forgesched import historyverify as HV  # noqa: E402
from forgesched import scheduler as S  # noqa: E402
from forgesched.request import _query  # noqa: E402
from forgeworker import images as WI  # noqa: E402

SV, R = L.SV, L.R
C = T.Checker("forgesched-nativecontainer")
PLUGIN = os.path.join(L.REPO_ROOT, "wellforge-plugin")
VERIFY = os.path.join(L.REPO_ROOT, "adapters", "history-verifier-image", "verify.py")
WDEF = os.path.join(L.REPO_ROOT, "adapters", "worker-image-gate", "definition.json")   # the published worker (no harness)
HVDEF = os.path.join(L.REPO_ROOT, "adapters", "history-verifier-image", "definition.json")
GATE = GR.load_pins(PLUGIN)["root"] + "/scripts/native-gate.py"
DIGEST = GR.digest(PLUGIN)
WID = "sha256:" + "a1" * 32
HVID = "sha256:" + "b2" * 32
TMP = os.path.realpath(tempfile.mkdtemp(prefix="fsnc-"))
WORLDS = []

C.check("I13: native is accepted on host and, behind the trusted verifier, on container", R.NATIVE_HISTORY_BACKENDS,
        ("host", "container"))
_LIB = HV.HISTORY_VERIFIER_IMAGE
# an UNPUBLISHED pin: the shipped one with its publication fields cleared (the shipped pin is published since §7.10)
UNPUB = dict(_LIB, repository=None, manifest_digest=None, image_id=None, gate_runtime_sha256=None)


def stub_scanner():
    p = os.path.join(TMP, "stub-betterleaks")
    with open(p, "w") as f:
        f.write("#!/bin/sh\nwhile [ $# -gt 0 ]; do if [ \"$1\" = --report-path ]; then shift; echo '[]' > \"$1\"; fi; shift; done\n")
    os.chmod(p, 0o755)
    return p


STUB = stub_scanner()


def pin(**over):
    return dict(dict(HV.HISTORY_VERIFIER_IMAGE, repository="ghcr.io/example/wellforge-wf008c-history-verifier",
                     manifest_digest="sha256:" + "c3" * 32, image_id=HVID, gate_runtime_sha256=DIGEST), **over)


def record(node, image_id, defn_path, gate=DIGEST, **over):
    """The node's protected provenance record, as `forge-node image pull` writes it."""
    d = WI.load_definition(defn_path)
    rec = {"dockerfile_sha256": d.dockerfile_sha256, "base_image_digest": d.base_image_digest,
           "packages": sorted("%s=1.0-synthetic" % p for p in d.packages), "build_time": "2026-12-13T10:00:00Z",
           "builder_node_id": "gha-synthetic", "image_id": image_id, "gate_runtime_sha256": gate}
    rec.update(over)
    images = os.path.join(node, "images")
    os.makedirs(images, 0o700, exist_ok=True)
    os.chmod(node, 0o700)
    os.chmod(images, 0o700)
    p = WI.provenance_path(node, image_id)
    if os.path.exists(p):
        os.unlink(p)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, json.dumps(rec).encode())
    os.close(fd)


def world(files=None, steps=()):
    w = L.World(files=files)
    for msg, fs in steps:
        w.commit_src(fs, msg)
    WORLDS.append(w)
    L.write_private(os.path.join(w.state, "runner.json"),
                    {"schema": CF.SCHEMA, "adapters": {}, "verification": ["native-gate"],
                     "node": {"concurrency": 4, "run_concurrency": 4, "backends": ["host", "container"]}})
    w.cfg = dataclasses.replace(CF.load(w.state, allow_sticky=w.allow_sticky), container=CONTAINER)
    w.node = os.path.join(w.root, "node")
    os.makedirs(w.node, 0o700, exist_ok=True)
    record(w.node, WID, WDEF)
    record(w.node, HVID, HVDEF)
    return w


CONTAINER = {"runtime_id": "rt-synthetic", "image": {"image_id": WID, "definition": WDEF, "platform": ["linux", "arm64"]},
             "history_verifier_image": {"image_id": HVID, "definition": HVDEF, "platform": ["linux", "arm64"]}}


w = world()
HV.HISTORY_VERIFIER_IMAGE = UNPUB
rep = R.submit(w.store, w.cfg, {"schema": R.SCHEMA, "request_id": "unpub", "repo": w.src, "base": w.base,
                                "feature": "specs/0001-demo", "objective": "x", "acceptance": ["AC-1"], "profile": "native",
                                "rigor": "production", "declared_risk": "low", "harness": {"adapter": "fake"},
                                "scope": {"paths": ["src/**"]}, "envelope": {"backend": "container", "network_policy": "none"}},
               os.geteuid(), L.fake_adapters()[0], spec_reader=R.git_blob_reader(os.path.join(w.src, ".git")),
               node_profile="trusted_development")
C.check("H8/D-NATCONT-1: with an unpublished verifier pin, native on container is refused at submit, naming why",
        (rep.get("ok"), rep.get("error"), (rep.get("detail") or {}).get("reason"), (rep.get("detail") or {}).get("verifier")),
        (False, "verification_unavailable", "native_history_unavailable", "history_verifier_unpublished"))
HV.HISTORY_VERIFIER_IMAGE = pin()          # a synthetic publication, in process only (module docstring)


def prep_standin(code=6, head=None):
    """`native-gate.py prepare --delegate-history`: records `base:` (the head), exits pending-verifier."""
    get = ("h=%r" % head) if head else "h=subprocess.check_output(['git','rev-parse','HEAD']).decode().strip()"
    return [sys.executable, "-c",
            "import subprocess,sys\n" + get + "\n"
            "p='specs/0001-demo/spec.md'\ns=open(p).read()\nopen(p,'w').write(s.replace('---\\nid: 1','---\\nbase: '+h+'\\nid: 1',1))\n"
            "sys.exit(%d)" % code]


def verify_standin(code=6):
    return [sys.executable, "-c", "import sys\nprint('{\"outcome\": \"pending-verifier\"}')\nsys.exit(%d)" % code]


class ContainerDouble(L.HostDouble):
    """WF-008A's container backend for result mapping (module docstring). `gate_codes` {procedure: exit}; `tamper(out) -> out`
    rewrites the verifier's stdout (H5); every request is kept for the request checks."""

    def __init__(self, w, gate_codes=None, tamper=None, verifier_rc=None):
        super().__init__(w, script=self._route)
        self.gate_codes = dict({"prepare": 6, "verify": 6}, **(gate_codes or {}))
        self.tamper = tamper
        self.verifier_rc = verifier_rc
        self.verifier_inputs = []

    def _route(self, req):
        argv = list(req.spec["argv"])
        if req.backend != "container":
            return None
        if GATE in argv:
            proc = argv[argv.index(GATE) + 1]
            sub = (prep_standin(self.gate_codes["prepare"], head=req.sha) if proc == "prepare"
                   else verify_standin(self.gate_codes[proc]))
            return self._as(req, sub)
        if "/opt/wellforge/verify.py" in argv:
            res = self._as(req, [sys.executable, "-I", VERIFY, "--input", ".", "--plugin", PLUGIN, "--betterleaks", STUB])
            adir = os.path.join(req.runs_root, req.run_id, req.attempt_id)
            self.verifier_inputs.append(sorted(os.listdir(res["workspace"])) if res.get("workspace") else None)
            out_p = os.path.join(adir, "output.log")
            if self.tamper is not None:
                with open(out_p, "rb") as f:
                    out = f.read()
                with open(out_p, "wb") as f:
                    f.write(self.tamper(out))
            if self.verifier_rc is not None:
                res["exit"] = {"exit_code": self.verifier_rc}
            return res
        return None                                  # a harness attempt: the fake worker runs in the checked-out input

    def _as(self, req, argv):
        adir = os.path.join(req.runs_root, req.run_id, req.attempt_id)
        return self._run(req, adir, None, argv=argv)


REVIEW_OK = "Looks fine.\n\nREVIEW:\nrevision: %s\nverdict: PASS\nacs:\n- AC-1: met\nblocking: none\n"


def native_script():
    import re

    def s(ctx):
        if ctx.procedure == "native-review":
            m = re.search(r"Review revision ([0-9a-f]{40})", ctx.objective)
            return [{"do": "init"}, {"do": "final", "text": REVIEW_OK % m.group(1)}, {"do": "result", "status": "success"}]
        return [{"do": "init"}, {"do": "write", "path": "src/a.py", "text": "x = 1\n"},
                {"do": "write", "path": ".forge/runs/verify-forged.json", "text": json.dumps({"outcome": "accepted"})},
                {"do": "final", "text": "done"}, {"do": "result", "status": "success"}]
    return s


def drive(w, sup, rep, ticks=40):
    sch = S.Scheduler(w.store, w.cfg, sup.dispatch, w.clock, before_tick=sup.maintain, **sup.scheduler_kwargs())
    for _ in range(ticks):
        sch.tick()
        if w.store.run_view(rep["run_id"])["state"] != "open":
            break
    return w.store.run_view(rep["run_id"])


def detail_of(w, attempt_id):
    rows = _query(w.store, "SELECT data FROM journal WHERE attempt_id = ? AND type = 'task.completed'", (attempt_id,))
    return json.loads(rows[-1]["data"]).get("detail") if rows else None


def reason(w, rep):
    rows = _query(w.store, "SELECT data FROM journal WHERE run_id = ? AND type = 'fact.recorded' "
                           "AND json_extract(data, '$.kind') = 'lifecycle' ORDER BY id", (rep["run_id"],))
    return json.loads(rows[-1]["data"])["data"]["events"][0]["state_reason"] if rows else None


def run(w, h, *, history_pin="default", container=CONTAINER, envelope=None):
    ad, ct = L.fake_adapters(script=native_script())
    rep = w.submit(ad, envelope=envelope or {"backend": "container", "network_policy": "none"})
    sup = w.supervisor(ad, ct, run_attempt=h, node_state=w.node, container=container,
                       history_pin=pin() if history_pin == "default" else history_pin)
    v = drive(w, sup, rep)
    return rep, sup, v, {t["ref"]: t for t in v["tasks"]}


# ═══ H1 (deterministic half): a valid native run on the container backend ═══════════════════════════════════════════
print("# H1 a valid native run, container backend, delegated gates, the trusted verifier, the done gate")
w = world()
h = ContainerDouble(w)
rep, sup, v, by = run(w, h)
C.check("H1 every task succeeded (prepare, execute, review, verify, close; one verifier task per gate), the run closed accepted",
        (sorted((r, t["state"]) for r, t in by.items()), v["state"], reason(w, rep)),
        (sorted([("prepare", "succeeded"), ("prepare#hv1", "succeeded"), ("spec-approval", "succeeded"), ("execute", "succeeded"),
                 ("review", "succeeded"), ("verify", "succeeded"), ("verify#hv1", "succeeded"), ("close", "succeeded")]),
         "closed", "accepted"))
gates = [c for c in h.calls if GATE in c.spec["argv"]]
C.check("H1 gate attempts: the closure's pinned interpreter, isolated, the read-only closure's native-gate, --delegate-history",
        [c.spec["argv"] for c in gates],
        [[GR.load_pins(PLUGIN)["interpreter"]["path"], "-I", GATE, p, "--feature", "0001-demo", "--root", ".", "--delegate-history"]
         for p in ("prepare", "verify")])
C.check("H1 gate attempts: a container attempt of the pinned worker image, network none, no grants, no credential",
        [(c.backend, c.network_policy, list(c.grants), list(c.spec["required_credential_names"]), c.image["image_id"])
         for c in gates], [("container", "none", [], [], WID)] * 2)
_rin = next(c.sha for c in h.calls if c.attempt_id == by["review"]["attempts"][-1]["attempt_id"])
_rdepth = int(L.git(w.run_repo.path, "rev-list", "--count", "%s..%s" % (w.base, _rin))) + 1
C.check("H1 WF-008A workspace depth: 1 for every container attempt but the verify gate, which gets its evidence overlay AND the "
        "reviewed head (2) so the recorded review resolves there (the RG replay failed with 'revision ... does not resolve' at 1), "
        "and the review harness, which gets the base through its input (WF-008C §7.32: at 1 its base diff failed on a missing object)",
        sorted((c.spec["argv"][c.spec["argv"].index(GATE) + 1] if GATE in c.spec["argv"] else
                "verifier" if "/opt/wellforge/verify.py" in c.spec["argv"] else
                "review" if c.attempt_id == by["review"]["attempts"][-1]["attempt_id"] else "harness", c.depth) for c in h.calls),
        sorted([("prepare", 1), ("verify", SV.VERIFY_GATE_DEPTH), ("harness", 1), ("review", _rdepth), ("verifier", 1),
                ("verifier", 1)]))
C.check("... and the review depth spans more than its input (base, prepare, execute)", _rdepth >= 3, True)
import types as _T  # noqa: E402


def _rd(base, head):
    return sup._review_depth(_T.SimpleNamespace(run_id="rd", view={"request": {"request": {"base": base} if base else {}}}), head)


C.check("review depth: base..head + 1 for the run's own base and head", _rd(w.base, _rin), _rdepth)
C.check("review depth negative controls -> 1 (the head only, never more): no base, base = head, an unknown base, a base that is "
        "not an ancestor of the head", [_rd(None, _rin), _rd(_rin, _rin), _rd("f" * 40, _rin), _rd(_rin, w.base)], [1, 1, 1, 1])
_saved_max, SV.REVIEW_DEPTH_MAX = SV.REVIEW_DEPTH_MAX, _rdepth - 1
C.check("review depth negative control: a distance over REVIEW_DEPTH_MAX -> 1, recorded as an event", (_rd(w.base, _rin),
        any(e[0] == "review_depth" and str(e[2]).startswith("too_far") for e in sup.events)), (1, True))
SV.REVIEW_DEPTH_MAX = _saved_max
C.check("review depth is bounded (REVIEW_DEPTH_MAX 32)", SV.REVIEW_DEPTH_MAX, 32)
C.check("... and that depth is 2", SV.VERIFY_GATE_DEPTH, 2)
from forgeworker.backends import base as _WB  # noqa: E402
C.check("round 9: every credential-free attempt (gates, verifiers, the synthetic harness without a grant) is a `none` stdin "
        "launch the worker's own check_launch admits without grants",
        sorted({(_WB.LaunchSpec.from_data(c.spec).stdin_protocol, bool(_WB.check_launch(_WB.LaunchSpec.from_data(c.spec), None,
                                                                      float(c.spec["timeout_s"]) + 600, None)))
                for c in h.calls}), [("none", True)])
C.check("H1 every container attempt carries the CONTROL PLANE's gate runtime digest for WF-008A's image verification",
        sorted({(c.image["image_id"], c.image.get("gate_runtime_sha256")) for c in h.calls}),
        sorted({(WID, DIGEST), (HVID, DIGEST)}))
hvs = [c for c in h.calls if "/opt/wellforge/verify.py" in c.spec["argv"]]
C.check("H1 the verifier: its own attempt of the pinned verifier image, network none, no grants, its pinned argv",
        [(c.backend, c.network_policy, list(c.grants), c.image["image_id"], c.spec["argv"]) for c in hvs],
        [("container", "none", [], HVID, HV.verifier_argv(pin()))] * 2)
C.check("H1 the verifier's workspace is data only: one parentless commit of history.bundle and plan.json in repo.git",
        (h.verifier_inputs, [L.git(w.run_repo.path, "rev-list", "--count", c.sha) for c in hvs],
         [sorted(L.git(w.run_repo.path, "ls-tree", "--name-only", c.sha).split()) for c in hvs]),
        ([["history.bundle", "plan.json"]] * 2, ["1", "1"], [["history.bundle", "plan.json"]] * 2))
pdet = detail_of(w, by["prepare"]["attempts"][-1]["attempt_id"])
vdet = detail_of(w, by["verify"]["attempts"][-1]["attempt_id"])
C.check("H1 the gate steps record the trusted verdict and its decision in their own completion",
        (pdet["delegated"], pdet["gate_verdict"], vdet["delegated"], vdet["gate_verdict"]),
        ("accepted", "accepted", "accepted", "accepted"))
prec, vrec = pdet["history_verdict"], vdet["history_verdict"]
plan_sha = _query(w.store, "SELECT plan_sha256 FROM runs WHERE run_id = ?", (rep["run_id"],))[0]["plan_sha256"]
C.check("H1 verdicts bound to the base, the revision, the plan, the run, the gate attempt, the policy version and the image",
        (prec["base"], prec["revision"], vrec["base"], vrec["plan_hash"], vrec["run_id"], vrec["attempt_id"],
         vrec["gate_attempt_id"], vrec["image_id"], vrec["policy_version"]),
        (w.base, w.base, w.base, plan_sha, rep["run_id"], by["verify"]["attempts"][-1]["attempt_id"],
         by["verify"]["attempts"][-1]["attempt_id"], HVID, sup._policy_version()))
C.check("H1 the verify revision is the head the gate judged (the delivered work), not the evidence overlay",
        vrec["revision"], by["execute"]["attempts"][-1]["delivery"]["output_sha"])
C.check("H1 prepare: history and predating pass; verify: every delegated check passes",
        (prec["checks"], vrec["checks"]),
        ({"history": "pass", "predating": "pass"},
         {k: "pass" for k in ("history", "predating", "assessment", "secret-scan", "linear-history", "commit-lint")}))
C.check("H1 the verifier task names its gate attempt's verifier attempt", vrec["verifier_attempt_id"],
        by["verify#hv1"]["attempts"][-1]["attempt_id"])
C.check("H6 the worker's forged .forge/runs verdict never decided: the decision is the trusted verifier's binding",
        (vdet["delegated"], vdet["delegated_why"]), ("accepted", HV.delegated_outcome(vrec, {
            "procedure": "verify", "base": w.base, "revision": vrec["revision"], "plan_hash": plan_sha, "run_id": rep["run_id"],
            "attempt_id": vrec["attempt_id"], "image_id": HVID, "policy_version": sup._policy_version()})[1]))

# ═══ pre-launch three-way admission: protected record, control plane digest, pinned Id ═══════════════════════════════
print("# the pre-launch three-way gate-runtime check")
for label, mutate, why in (
        ("the record's digest differs from the control plane's", lambda w: record(w.node, WID, WDEF, gate="0" * 64),
         "record_differs_from_control_plane"),
        ("no protected record for the pinned Id", lambda w: os.unlink(WI.provenance_path(w.node, WID)), "record_provenance_missing"),
        ("a record without the gate runtime field", lambda w: record(w.node, WID, WDEF, gate=None) or _strip(w),
         "record_provenance_invalid")):
    def _strip(w):
        p = WI.provenance_path(w.node, WID)
        rec = json.load(open(p))
        rec.pop("gate_runtime_sha256")
        os.unlink(p)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, json.dumps(rec).encode())
        os.close(fd)
    w = world()
    mutate(w)
    h = ContainerDouble(w)
    rep, sup, v, by = run(w, h)
    d = detail_of(w, by["prepare"]["attempts"][-1]["attempt_id"])
    C.check("three-way: %s -> prepare refused before launch (harness_unavailable), never retried, no attempt ran" % label,
            (by["prepare"]["state"], len(by["prepare"]["attempts"]), d["class"], d["launched"], d["refusal_code"],
             h.calls, v["state"]), ("failed", 1, "harness_unavailable", False, "harness_unavailable", [], "closed"))
    C.check("three-way: ... the refusal names why", why in d["message"] or why in json.dumps(d), True)
w = world()
h = ContainerDouble(w)
rep, sup, v, by = run(w, h, container=dict(CONTAINER, image=dict(CONTAINER["image"], definition=os.path.join(
    L.REPO_ROOT, "adapters", "worker-image", "definition.json"))))
C.check("three-way: a worker image without the gate runtime is refused before launch",
        (by["prepare"]["state"], detail_of(w, by["prepare"]["attempts"][-1]["attempt_id"])["class"], h.calls),
        ("failed", "harness_unavailable", []))

# ═══ the verifier's own admission, and what makes the delegated outcome incomplete ═══════════════════════════════════
print("# delegated outcomes: never accepted without an exactly bound trusted verdict")


H5_SEEN = []


def prepare_case(label, want, **kw):
    w = world()
    h = ContainerDouble(w, **{k: v for k, v in kw.items() if k in ("gate_codes", "tamper", "verifier_rc")})
    rep, sup, v, by = run(w, h, **{k: v for k, v in kw.items() if k in ("history_pin", "container")})
    d = detail_of(w, by["prepare"]["attempts"][-1]["attempt_id"])
    if label.startswith("H5"):
        H5_SEEN.append((by["prepare#hv1"]["state"], d.get("delegated_why")))
    C.check("%s: prepare %s (gate_verdict %s), the run never accepted" % (label, want[0], want[1]),
            (by["prepare"]["state"], d.get("gate_verdict"), d.get("delegated"), reason(w, rep) != "accepted"),
            (want[0], want[1], want[2], True))
    return w, h, by, d


w, h, by, d = prepare_case("the library pin is unpublished", ("failed", "incomplete", "incomplete"), history_pin=UNPUB)
C.check("... no verifier attempt was launched; the reason is the unpublished pin",
        ([c for c in h.calls if "/opt/wellforge/verify.py" in c.spec["argv"]], "verification_unavailable" in d["delegated_why"]),
        ([], True))
w, h, by, d = prepare_case("the configured verifier is not the pinned Id", ("failed", "incomplete", "incomplete"),
                           container=dict(CONTAINER, history_verifier_image=dict(CONTAINER["history_verifier_image"],
                                                                                 image_id="sha256:" + "d4" * 32)))
w, h, by, d = prepare_case("the publication record's gate digest is not the control plane's", ("failed", "incomplete", "incomplete"),
                           history_pin=pin(gate_runtime_sha256="e5" * 32))
C.check("... refused before the verifier launched", [c for c in h.calls if "/opt/wellforge/verify.py" in c.spec["argv"]], [])
w, h, by, d = prepare_case("a delegated gate that claims acceptance on its own (exit 0)", ("failed", "incomplete", "incomplete"),
                           gate_codes={"prepare": 0})
C.check("... item 7: no verifier ran, nothing was delivered, the head did not move",
        ([c for c in h.calls if "/opt/wellforge/verify.py" in c.spec["argv"]], w.store.run_view(by["prepare"]["run_id"] if "run_id" in by["prepare"] else
         _query(w.store, "SELECT run_id FROM tasks WHERE task_id = ?", (by["prepare"]["task_id"],))[0]["run_id"])["head"]["head_sha"]),
        ([], w.base))


def rebind(field, value):
    def t(out):
        v = json.loads(out)
        v["binding"][field] = value
        body = {k: v[k] for k in v if k != "digest"}
        v["digest"] = hashlib.sha256(HV.canonical(body)).hexdigest()
        return HV.canonical(v) + b"\n"
    return t


w, h, by, d = prepare_case("H5 the verdict is bound to another attempt", ("failed", "incomplete", "incomplete"),
                           tamper=rebind("attempt_id", "attempt-" + "0" * 32))
w, h, by, d = prepare_case("H5 the verdict is bound to another base", ("failed", "incomplete", "incomplete"),
                           tamper=rebind("base", "f" * 40))
w, h, by, d = prepare_case("H5 the verdict's digest does not recompute", ("failed", "incomplete", "incomplete"),
                           tamper=lambda out: out.replace(b'"pass"', b'"fail"', 1))
w, h, by, d = prepare_case("H5 the verifier printed something else", ("failed", "incomplete", "incomplete"),
                           tamper=lambda out: b"all good\n")
C.check("H5 in every case above the verifier ran (its task succeeded) and its output was refused as unbound",
        H5_SEEN, [("succeeded", "the trusted verifier gave no bound verdict")] * 4)
w, h, by, d = prepare_case("the verifier attempt failed (exit 2)", ("failed", "incomplete", "incomplete"), verifier_rc=2)
C.check("... its own task is failed, never retried", (by["prepare#hv1"]["state"], len(by["prepare#hv1"]["attempts"])), ("failed", 1))

# ═══ H2: genuine predating work, judged by the trusted verifier through the supervisor ═══════════════════════════════
print("# H2 predating work")
w = world(steps=[("feat: early work before prepare", {"src/early.py": "early = 1\n"})])
h = ContainerDouble(w)
rep, sup, v, by = run(w, h)
d = detail_of(w, by["prepare"]["attempts"][-1]["attempt_id"])
C.check("H2 prepare is refused by the trusted verifier (predating), the run closes rejected, never accepted",
        (by["prepare"]["state"], d["delegated"], d["gate_verdict"], d["history_verdict"]["checks"]["predating"], reason(w, rep)),
        ("failed", "refused", "rejected", "fail", "rejected"))

# ═══ H8: host-native semantics unchanged; exit 6 means nothing on host ═══════════════════════════════════════════════
print("# H8 host parity")
w = world()
ad, ct = L.fake_adapters(script=native_script())
rep = w.submit(ad)                                   # backend host


def host_gate(req):
    argv = req.spec["argv"]
    if SV.NATIVE_GATE not in argv:
        return None
    proc = argv[argv.index(SV.NATIVE_GATE) + 1]
    return {"_argv": prep_standin(6) if proc == "prepare" else verify_standin(6)}


h = L.HostDouble(w, script=host_gate)
sup = w.supervisor(ad, ct, run_attempt=h, node_state=w.node, container=CONTAINER, history_pin=pin())
v = drive(w, sup, rep)
by = {t["ref"]: t for t in v["tasks"]}
d = detail_of(w, by["prepare"]["attempts"][-1]["attempt_id"])
C.check("H8 a host gate is never delegated: no --delegate-history, no verifier task, exit 6 is an unknown exit (not accepted)",
        (any("--delegate-history" in c.spec["argv"] for c in h.calls), "prepare#hv1" in by, d["gate_verdict"], d.get("delegated"),
         d["class"]), (False, False, None, None, "worker_failed_verified"))

# ═══ RG: the real-daemon H1/H7 run, replayed without a daemon ═════════════════════════════════════════════════════════
# forgesched-nativecontainer-docker.test.py's H1 scenario (forgesched_h1: the same repository, baseline/spec commit order, fake
# worker, probe, review and checks) through the real supervisor, with `ContainerReplay` as `run_attempt`: WF-008A's own
# workspace provisioning (depth-1 bundle, the provisioning helper), handoff helper, handoff ledger and quarantine; the gates run
# the STAGED gate-runtime closure (the bytes the image carries, read-only) with `python -I`, a HOME that does not exist and a PATH
# holding git only; the verifier runs the staged verify.py with the closure as its --plugin, real git and a stub scanner. What
# only the daemon shows (the container profile, image verification, the fence, the image's own interpreter and git) stays the
# docker suite's. CI runs 3 and 5 each failed there on something this replay exercises.
print("# RG the H1/H7 real-daemon scenario, replayed without a daemon (staged closure, WF-008A workspace and handoff code)")
import forgesched_h1 as H  # noqa: E402

RG_STAGE = os.path.join(TMP, "rg-stage")
os.makedirs(RG_STAGE)
C.check("RG setup: the staged closure is this checkout's gate runtime", GR.stage(PLUGIN, RG_STAGE), DIGEST)
shutil.copyfile(VERIFY, os.path.join(RG_STAGE, "verify.py"))
RG_BIN = os.path.join(TMP, "rg-bin")
os.makedirs(RG_BIN)
os.symlink(shutil.which("git"), os.path.join(RG_BIN, "git"))
for _root, _dirs, _files in os.walk(RG_STAGE):           # root-owned and read-only in the image
    for _n in _files:
        os.chmod(os.path.join(_root, _n), 0o444)
for _root, _dirs, _files in os.walk(RG_STAGE, topdown=False):
    os.chmod(_root, 0o555)
_PIN_PY = GR.load_pins(PLUGIN)["interpreter"]["path"]
_IMG = {"/opt/wellforge/gate": os.path.join(RG_STAGE, "gate"), GATE: os.path.join(RG_STAGE, "gate", "scripts", "native-gate.py"),
        _PIN_PY: sys.executable, H.IMAGE_PYTHON: sys.executable}
RG_PATHS = {WID: dict(_IMG), HVID: dict(_IMG, **{HV.HISTORY_VERIFIER_IMAGE["verifier_path"]: os.path.join(RG_STAGE, "verify.py"),
                                                 HV.HISTORY_VERIFIER_IMAGE["interpreter"]: sys.executable})}
w = H.world(os.path.join(TMP, "rg-world"), clock=None)
WORLDS.append(w)
H.runner_config(w, CF, CONTAINER)
w.node = os.path.join(w.root, "node")
os.makedirs(w.node, 0o700, exist_ok=True)
record(w.node, WID, WDEF)
record(w.node, HVID, HVDEF)
ad, ct = H.adapters()
rep = H.submit(w, ad)
rg = L.ContainerReplay(w, paths=RG_PATHS, bin_dir=RG_BIN, extra={HVID: ["--betterleaks", STUB]})
sup = w.supervisor(ad, ct, run_attempt=rg, node_state=w.node, container=CONTAINER, history_pin=pin())
sch = S.Scheduler(w.store, w.cfg, sup.dispatch, w.clock, before_tick=sup.maintain, **sup.scheduler_kwargs())
import time  # noqa: E402
_end = time.monotonic() + 600
while time.monotonic() < _end and w.store.run_view(rep["run_id"])["state"] == "open":
    sch.tick()
    time.sleep(0.05)
H.summary(w, rep, rg.results)
H.check_run(C, w, rep, sup, rg.requests, rg.results, worker_image=WID, verifier_image=HVID, verifier_argv=HV.verifier_argv(pin()), label="RG H1")
for _root, _dirs, _files in os.walk(RG_STAGE):
    os.chmod(_root, 0o755)

# ═══ H1/H7 against a real daemon ════════════════════════════════════════════════════════════════════════════════════
# They need the PUBLISHED worker and verifier images on linux/arm64: forgesched-nativecontainer-docker.test.py, run by the
# integration CI job wf008c-arm64-integration under WF_REQUIRE_DOCKER (an unpublished pin FAILS there, never skips).
print("# H1/H7 real daemon: forgesched-nativecontainer-docker.test.py (CI job wf008c-arm64-integration)")

HV.HISTORY_VERIFIER_IMAGE = _LIB
for w in WORLDS:
    w.close()
shutil.rmtree(TMP, ignore_errors=True)
C.done()
