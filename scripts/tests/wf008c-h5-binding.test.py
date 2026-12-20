#!/usr/bin/env python3
"""WF-008C I13 H5, the two sub-cases the operator accepted as DETERMINISTIC evidence (round 13, operator decision 1,
2026-12-20): a history verdict bound to another attempt / base / plan, and a STALE verdict replayed. Both go through the
REAL validation path: the real supervisor's `_history_verdict` (the verifier's own fenced attempt, `HV.parse_output` against
the runner's plan, `HV.verdict_record`, `HV.delegated_outcome` against the store's expectation) and the SHIPPED verifier
(`adapters/history-verifier-image/verify.py`), as forgesched-nativecontainer.test.py drives them; only `run_attempt` is a
container double (no daemon), and the verifier's printed output is rewritten after it ran (the attack: a verdict that
is not this attempt's own).

Sub-case 1, another attempt / base / plan: the verifier's verdict re-bound (digest recomputed, so only the binding is
wrong) to another plan hash, run, revision, spec path or bundle, for prepare and for verify (another attempt and another
base are forgesched-nativecontainer's H5 rows, cross-referenced, not repeated). Each: the gate step is `incomplete`, the
verifier's own task succeeded (it ran), the run is never accepted.

Sub-case 2, stale replay: run 1's verifier output, captured VERBATIM, is printed again by run 2's verifier (same world,
same base, same feature, a later run): for prepare and, separately, for verify. Each: incomplete, never accepted.

NEGATIVE / POSITIVE CONTROLS: (a) run 1 (no rewrite) is accepted; (b) a no-op rewrite (parse, re-canonicalize) is accepted,
so the rewriting itself breaks nothing; (c) the stale verdict RE-BOUND to run 2's own binding is accepted, so it is the
binding alone that refuses the replay. MUTATION CONTROLS (in process, restored after): with `HV.parse_output` weakened to
ignore the binding the replay is still refused (by `delegated_outcome`); with `HV.delegated_outcome` weakened the replay is
still refused (by `parse_output`); with BOTH weakened the stale replay is ACCEPTED, so this suite fails if the binding
checks are removed.
Run: .venv/bin/python scripts/tests/wf008c-h5-binding.test.py
"""
import dataclasses
import hashlib
import json
import os
import shutil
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

C = T.Checker("wf008c-h5-binding")
PLUGIN = os.path.join(L.REPO_ROOT, "wellforge-plugin")
VERIFY = os.path.join(L.REPO_ROOT, "adapters", "history-verifier-image", "verify.py")
WDEF = os.path.join(L.REPO_ROOT, "adapters", "worker-image-gate", "definition.json")
HVDEF = os.path.join(L.REPO_ROOT, "adapters", "history-verifier-image", "definition.json")
GATE = GR.load_pins(PLUGIN)["root"] + "/scripts/native-gate.py"
DIGEST = GR.digest(PLUGIN)
WID = "sha256:" + "a1" * 32
HVID = "sha256:" + "b2" * 32
TMP = os.path.realpath(tempfile.mkdtemp(prefix="wf008c-h5-"))
WORLDS = []
_LIB = HV.HISTORY_VERIFIER_IMAGE
_PARSE, _OUTCOME = HV.parse_output, HV.delegated_outcome
NO_BOUND = "the trusted verifier gave no bound verdict"


# ── the harness of forgesched-nativecontainer.test.py (a top-level script, so its pieces are repeated here) ───────────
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


def record(node, image_id, defn_path, gate=DIGEST):
    d = WI.load_definition(defn_path)
    rec = {"dockerfile_sha256": d.dockerfile_sha256, "base_image_digest": d.base_image_digest,
           "packages": sorted("%s=1.0-synthetic" % p for p in d.packages), "build_time": "2026-12-13T10:00:00Z",
           "builder_node_id": "gha-synthetic", "image_id": image_id, "gate_runtime_sha256": gate}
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


CONTAINER = {"runtime_id": "rt-synthetic", "image": {"image_id": WID, "definition": WDEF, "platform": ["linux", "arm64"]},
             "history_verifier_image": {"image_id": HVID, "definition": HVDEF, "platform": ["linux", "arm64"]}}


def world():
    w = L.World()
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


def prep_standin(code=6, head=None):
    get = ("h=%r" % head) if head else "h=subprocess.check_output(['git','rev-parse','HEAD']).decode().strip()"
    return [sys.executable, "-c",
            "import subprocess,sys\n" + get + "\n"
            "p='specs/0001-demo/spec.md'\ns=open(p).read()\nopen(p,'w').write(s.replace('---\\nid: 1','---\\nbase: \"'+h+'\"\\nid: 1',1))\n"
            "sys.exit(%d)" % code]


def verify_standin(code=6):
    return [sys.executable, "-c", "import sys\nprint('{\"outcome\": \"pending-verifier\"}')\nsys.exit(%d)" % code]


class ContainerDouble(L.HostDouble):
    """WF-008A's container backend for result mapping; `tamper(out) -> out` rewrites the verifier's stdout after the shipped
    verifier printed it (the H5 attack)."""

    def __init__(self, w, tamper=None):
        super().__init__(w, script=self._route)
        self.tamper = tamper

    def _route(self, req):
        argv = list(req.spec["argv"])
        if req.backend != "container":
            return None
        if GATE in argv:
            proc = argv[argv.index(GATE) + 1]
            return self._as(req, prep_standin(6, head=req.sha) if proc == "prepare" else verify_standin(6))
        if "/opt/wellforge/verify.py" in argv:
            res = self._as(req, [sys.executable, "-I", VERIFY, "--input", ".", "--plugin", PLUGIN, "--betterleaks", STUB])
            out_p = os.path.join(req.runs_root, req.run_id, req.attempt_id, "output.log")
            if self.tamper is not None:
                with open(out_p, "rb") as f:
                    out = f.read()
                with open(out_p, "wb") as f:
                    f.write(self.tamper(out))
            return res
        return None

    def _as(self, req, argv):
        return self._run(req, os.path.join(req.runs_root, req.run_id, req.attempt_id), None, argv=argv)


REVIEW_OK = "Looks fine.\n\nREVIEW:\nrevision: %s\nverdict: PASS\nacs:\n- AC-1: met\nblocking: none\n"


def native_script():
    import re

    def s(ctx):
        if ctx.procedure == "native-review":
            m = re.search(r"Review revision ([0-9a-f]{40})", ctx.objective)
            return [{"do": "init"}, {"do": "final", "text": REVIEW_OK % m.group(1)}, {"do": "result", "status": "success"}]
        return [{"do": "init"}, {"do": "write", "path": "src/a.py", "text": "x = 1\n"},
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


def run(w, tamper=None):
    h = ContainerDouble(w, tamper=tamper)
    ad, ct = L.fake_adapters(script=native_script())
    rep = w.submit(ad, envelope={"backend": "container", "network_policy": "none"})
    sup = w.supervisor(ad, ct, run_attempt=h, node_state=w.node, container=CONTAINER, history_pin=pin())
    v = drive(w, sup, rep)
    by = {t["ref"]: t for t in v["tasks"]}
    return rep, by


def gate(w, by, ref):
    """(gate task state, delegated, why, its verifier task's state) of one delegated gate step, or Nones if it never ran."""
    if ref not in by or not by[ref]["attempts"]:
        return (None, None, None, None)
    d = detail_of(w, by[ref]["attempts"][-1]["attempt_id"]) or {}
    hv = by.get(ref + "#hv1") or {}
    return (by[ref]["state"], d.get("delegated"), d.get("delegated_why"), hv.get("state"))


# ── verdict rewrites ─────────────────────────────────────────────────────────────────────────────────────────────────
def _resign(v):
    body = {k: v[k] for k in v if k != "digest"}
    v["digest"] = hashlib.sha256(HV.canonical(body)).hexdigest()
    return HV.canonical(v) + b"\n"


def _proc(out):
    try:
        return json.loads(out)["binding"]["procedure"]
    except (ValueError, KeyError, TypeError):
        return None


def rebind(field, value, only=None):
    """The verdict re-bound to another `field` (digest recomputed: only the binding is wrong); `only`: that procedure."""
    def t(out):
        if only and _proc(out) != only:
            return out
        v = json.loads(out)
        v["binding"][field] = value
        return _resign(v)
    return t


def noop(out):
    return _resign(json.loads(out))


class Capture:
    """Keeps each procedure's verifier output verbatim (the tamper leaves it unchanged)."""

    def __init__(self):
        self.out = {}

    def __call__(self, out):
        self.out.setdefault(_proc(out), out)
        return out


def replay(stale, only, rebound=False):
    """Prints `stale[procedure]` instead of the fresh verdict for `only` (a stale replay); `rebound`: the stale verdict with
    the FRESH binding (the control that shows the binding alone refuses the replay)."""
    def t(out):
        p = _proc(out)
        if p != only:
            return out
        if not rebound:
            return stale[p]
        v = json.loads(stale[p])
        v["binding"] = json.loads(out)["binding"]
        return _resign(v)
    return t


ACCEPTED_GATE = ("succeeded", "accepted")
INCOMPLETE = ("failed", "incomplete", NO_BOUND, "succeeded")

try:
    HV.HISTORY_VERIFIER_IMAGE = pin()          # a synthetic publication, in process only (as forgesched-nativecontainer)
    print("# controls: the unmodified verifier, and a no-op rewrite, are accepted")
    w = world()
    cap = Capture()
    rep1, by1 = run(w, tamper=cap)
    C.check("control (a): run 1, the shipped verifier's own verdict, closes accepted with both gates accepted",
            (gate(w, by1, "prepare")[:2], gate(w, by1, "verify")[:2], reason(w, rep1)), (ACCEPTED_GATE, ACCEPTED_GATE, "accepted"))
    C.check("control (a): both verifier outputs were captured verbatim (prepare, verify)", sorted(cap.out), ["prepare", "verify"])
    w0 = world()
    rep0, by0 = run(w0, tamper=noop)
    C.check("control (b): a no-op rewrite (parse, re-sign) is accepted: the rewriting itself breaks nothing",
            (gate(w0, by0, "prepare")[:2], gate(w0, by0, "verify")[:2], reason(w0, rep0)), (ACCEPTED_GATE, ACCEPTED_GATE, "accepted"))

    print("# H5 sub-case 1: a verdict bound to another attempt / base / plan")
    C.check("cross-reference: another attempt and another base (prepare) are forgesched-nativecontainer's rows "
            "'H5 the verdict is bound to another attempt' / '... another base'",
            all(s in open(os.path.join(HERE, "forgesched-nativecontainer.test.py")).read()
                for s in ("H5 the verdict is bound to another attempt", "H5 the verdict is bound to another base")), True)
    for label, field, value, only in (
            ("another plan (plan hash)", "plan_hash", "0" * 64, "prepare"),
            ("another run", "run_id", "run-" + "0" * 32, "prepare"),
            ("another revision", "revision", "f" * 40, "prepare"),
            ("another spec path", "spec_path", "specs/0002-other/spec.md", "prepare"),
            ("another bundle", "bundle_sha256", "0" * 64, "prepare"),
            ("another attempt (verify)", "attempt_id", "attempt-" + "0" * 32, "verify"),
            ("another base (verify)", "base", "f" * 40, "verify"),
            ("another plan (verify)", "plan_hash", "0" * 64, "verify")):
        wx = world()
        repx, byx = run(wx, tamper=rebind(field, value, only))
        g = gate(wx, byx, only)
        C.check("H5 %s: the %s gate is incomplete ('%s'), its verifier task succeeded, the run never accepted"
                % (label, only, NO_BOUND), (g, reason(wx, repx) != "accepted"), (INCOMPLETE, True))

    print("# H5 sub-case 2: a stale verdict replayed (run 1's output printed again by run 2's verifier)")
    for only in ("prepare", "verify"):
        rep2, by2 = run(w, tamper=replay(cap.out, only))
        fresh = rep2["run_id"]
        stale_b = json.loads(cap.out[only])["binding"]
        C.check("H5 stale replay (%s): the replayed verdict is run 1's, a well-formed verdict whose digest recomputes"
                % only, (stale_b["run_id"], stale_b["run_id"] != fresh, _PARSE(cap.out[only], stale_b) is not None),
                (rep1["run_id"], True, True))
        C.check("H5 stale replay (%s): the gate is incomplete ('%s'), the verifier ran, the run never accepted" % (only, NO_BOUND),
                (gate(w, by2, only), reason(w, rep2) != "accepted"), (INCOMPLETE, True))
    rep3, by3 = run(w, tamper=replay(cap.out, "prepare", rebound=True))
    C.check("control (c): the same stale verdict RE-BOUND to run 3's own binding is accepted: the binding alone refuses the replay",
            (gate(w, by3, "prepare")[:2], reason(w, rep3)), (ACCEPTED_GATE, "accepted"))

    print("# mutation controls: weakened binding checks (in process, restored after)")

    def weak_parse(stdout, plan):
        try:
            b = json.loads(bytes(stdout).strip().decode("ascii"))["binding"]
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            return _PARSE(stdout, plan)
        return _PARSE(stdout, dict(plan, **{k: b.get(k) for k in plan if k in b}))

    def weak_outcome(rec, expected):
        # the binding comparison removed: the record judged against its own binding (gate attempt = its attempt)
        keys = ("procedure", "base", "revision", "plan_hash", "run_id", "policy_version")
        if isinstance(rec, dict) and rec.get("schema") == HV.RECORD_SCHEMA:
            rec = dict(rec, gate_attempt_id=rec.get("attempt_id"))
            rec["binding_digest"] = HV.binding_digest(rec)
            expected = dict(expected, attempt_id=rec.get("attempt_id"), **{k: rec.get(k) for k in keys})
        return _OUTCOME(rec, expected)
    results = {}
    for label, p, o in (("parse_output ignores the binding", weak_parse, _OUTCOME),
                        ("delegated_outcome ignores the binding", _PARSE, weak_outcome),
                        ("both ignore the binding", weak_parse, weak_outcome)):
        HV.parse_output, HV.delegated_outcome = p, o
        try:
            repm, bym = run(w, tamper=replay(cap.out, "prepare"))
        finally:
            HV.parse_output, HV.delegated_outcome = _PARSE, _OUTCOME
        results[label] = (gate(w, bym, "prepare")[:2], reason(w, repm))
        print("  %s: %s" % (label, (gate(w, bym, "prepare"), reason(w, repm))))
    C.check("MUTATION: with parse_output weakened, the stale replay is still refused (delegated_outcome's binding check)",
            results["parse_output ignores the binding"][0][1], "incomplete")
    C.check("MUTATION: with delegated_outcome weakened, the stale replay is still refused (parse_output's binding check)",
            results["delegated_outcome ignores the binding"][0][1], "incomplete")
    C.check("MUTATION: with BOTH weakened the stale replay is accepted: this suite detects the removal of the binding checks",
            results["both ignore the binding"][0], ACCEPTED_GATE)
    C.check("the real functions are restored after the mutation controls", (HV.parse_output, HV.delegated_outcome),
            (_PARSE, _OUTCOME))
finally:
    HV.HISTORY_VERIFIER_IMAGE = _LIB
    HV.parse_output, HV.delegated_outcome = _PARSE, _OUTCOME
    for _w in WORLDS:
        _w.close()
    shutil.rmtree(TMP, ignore_errors=True)
C.done()
