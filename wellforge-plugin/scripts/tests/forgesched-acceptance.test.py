#!/usr/bin/env python3
"""The synthetic acceptance adapter (forgesched/acceptance.py; WF-008C, decisions.md "Installed-node integration closure").

No Docker, no network, no provider: the adapter's worker program runs here with this interpreter in a private temporary
workspace (in production it runs inside the worker container with the image's /usr/local/bin/python3), with a SYNTHETIC
credential value in its environment.

* it is not the test double (`test_double` False; `config.load_adapter` builds it), and only the synthetic acceptance
  profile builds it or keeps it ready (constructor, readiness re-reading the profile at every submit);
* native-execute writes exactly the configured deliverable; native-review answers the `REVIEW:` block that the native gate's
  own `parse_review` accepts, for the revision the supervisor asked about;
* the in-worker digest probe (forgeworker.digest_probe): match -> success; mismatch or absent -> error (K4); nothing but the
  verdict and the expected prefix ever leaves the worker;
* the egress probe never names a provider API host; without the attempt's proxy it is denied (`no_proxy`), never a direct
  fallback;
* decode is strict (malformed and interrupted output never count as success).

NEGATIVE CONTROL: at dda62c7 `forgesched.acceptance` does not exist, so this suite fails at its first import
(ModuleNotFoundError); the test double's refusal it re-checks (`fake`) is unchanged there and here.
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgesched-acceptance.test.py
"""
import atexit
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, SCRIPTS)
import forgeworker_testlib as T  # noqa: E402

from forgesched import acceptance as AC  # noqa: E402
from forgesched import config as CF  # noqa: E402

C = T.Checker("forgesched-acceptance")
ROOT = os.path.realpath(tempfile.mkdtemp(prefix="fsacc-"))
atexit.register(T.cleanup, ROOT)                            # also after a failure
NAME = "WF008C_SYNTHETIC_PROBE"
SECRET = "wf008c-synthetic-" + os.urandom(16).hex()
GOOD = hashlib.sha256(SECRET.encode()).hexdigest()
REV = "a" * 40
SYN = AC.PROFILE


def adapter(**kw):
    kw.setdefault("profile", SYN)
    kw.setdefault("python", sys.executable)
    return AC.SyntheticAcceptanceAdapter(**kw)


def ctx(procedure="native-execute", objective="do it", **kw):
    return AC.LaunchContext(run_id="run-1", task_id="T1", attempt_seq=1, procedure=procedure, objective=objective, **kw)


def run(plan, env=None, cwd=None):
    cwd = cwd or tempfile.mkdtemp(dir=ROOT)
    r = subprocess.run(list(plan.argv), cwd=cwd, env=dict(env or {}), capture_output=True, timeout=60)
    return r, cwd


def refused(desc, fn):
    try:
        fn()
        C.check(desc, "built", "ValueError")
    except ValueError:
        C.check(desc, "ValueError", "ValueError")


# ── who may build it ─────────────────────────────────────────────────────────────────────────────────────────────────────
C.check("not the test double", (AC.SyntheticAcceptanceAdapter.test_double, adapter().test_double), (False, False))
C.true("its name is not a test-double name", AC.NAME not in CF.TEST_DOUBLE_NAMES)
refused("the production profile is refused at construction", lambda: adapter(profile="production"))
refused("no profile is refused", lambda: adapter(profile=None))
C.check("readiness: ok while the profile check says synthetic", adapter(profile_check=lambda: SYN).readiness().ready, True)
r = adapter(profile_check=lambda: "production").readiness()
C.check("readiness: refused harness_unavailable once the deployment says production", (r.ready, r.code),
        (False, "harness_unavailable"))
C.true("readiness: the action names the install flag", "--acceptance-profile synthetic" in r.action)
r = adapter(profile_check=lambda: 1 / 0).readiness()
C.check("readiness: an unreadable deployment is not the synthetic profile", (r.ready, r.code), (False, "harness_unavailable"))
decl = {"import_dir": SCRIPTS, "module": "forgesched.acceptance", "class": "SyntheticAcceptanceAdapter",
        "contract_module": None, "settings": {"profile": SYN}, "grants": [], "test_double": False}
built, contract = CF.load_adapter("synthetic", decl)
C.check("forgesched's loader builds it (it is not refused as a test double)", type(built).__name__,
        "SyntheticAcceptanceAdapter")
for bad in ({"profile": "production"},):
    try:
        CF.load_adapter("synthetic", dict(decl, settings=bad))
        C.check("forgesched's loader refuses it on a production profile", "built", "refused")
    except Exception as e:  # noqa: BLE001
        C.check("forgesched's loader refuses it on a production profile", getattr(e, "code", type(e).__name__),
                "harness_unavailable")
try:
    CF.load_adapter("fake", dict(decl))
    C.check("the name fake is still refused (the test double)", "built", "refused")
except Exception as e:  # noqa: BLE001
    C.check("the name fake is still refused (the test double)", getattr(e, "code", type(e).__name__), "harness_unavailable")

# ── settings ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
for desc, kw in (("an absolute deliverable path", {"deliverable": {"path": "/etc/x", "content": ""}}),
                 ("a parent escape", {"deliverable": {"path": "../x", "content": ""}}),
                 ("a .git path", {"deliverable": {"path": ".git/config", "content": ""}}),
                 ("a .claude path", {"deliverable": {"path": ".claude/settings.json", "content": ""}}),
                 ("an extra deliverable key", {"deliverable": {"path": "x", "content": "", "mode": 0o777}}),
                 ("a digest probe of a non-grantable name", {"digest_probe": {"name": "PATH", "expected_sha256": GOOD}}),
                 ("a malformed expected digest", {"digest_probe": {"name": NAME, "expected_sha256": "XYZ"}}),
                 ("a provider API host", {"egress_probe": {"host": "api.anthropic.com", "port": 443, "via": "proxy"}}),
                 ("a provider subdomain", {"egress_probe": {"host": "x.api.openai.com", "port": 443, "via": "direct"}}),
                 ("an address literal", {"egress_probe": {"host": "10.0.0.1", "port": 443, "via": "direct"}}),
                 ("an unknown via", {"egress_probe": {"host": "example.org", "port": 443, "via": "tunnel"}}),
                 ("a relative interpreter", {"python": "python3"}),
                 ("a zero timeout", {"timeout_s": 0}),
                 ("a negative hold", {"hold_s": -1}),
                 ("a hold over an hour", {"hold_s": 3601, "timeout_s": 7200}),
                 ("a hold not shorter than the timeout", {"hold_s": 60, "timeout_s": 60}),
                 ("a boolean hold", {"hold_s": True})):
    refused("settings: %s is refused" % desc, lambda kw=kw: adapter(**kw))

# ── native-execute: the deliverable, the digest probe ────────────────────────────────────────────────────────────────────
a = adapter(deliverable={"path": "out/hello.txt", "content": "hello, node\n"}, digest_probe={"name": NAME, "expected_sha256": GOOD})
plan = a.launch(ctx())
C.check("execute: the probed name is a required credential (A1 decides the grant)", plan.required_credential_names, (NAME,))
C.true("execute: the argv is the worker's isolated interpreter (-I -S -c)", plan.argv[1:4] == ("-I", "-S", "-c"))
C.true("execute: no secret in the argv", SECRET not in " ".join(plan.argv))
r, cwd = run(plan, env={NAME: SECRET})
C.check("execute: the worker exits 0", r.returncode, 0)
with open(os.path.join(cwd, "out", "hello.txt"), "rb") as f:
    C.check("execute: the deliverable, exact bytes", f.read(), b"hello, node\n")
C.true("execute: the secret never reaches the output (K3)", SECRET.encode() not in r.stdout + r.stderr)
C.true("execute: its digest neither", GOOD.encode() not in r.stdout)
d = a.decode([r.stdout], complete=True)
C.check("execute: decoded success with the probe's match", (d.outcome, d.probes, d.terminal_seen), ("success", ("match",), True))
C.check("execute: zero usage, never a provider model", (d.usage[0]["cost_usd"], d.model), (0.0, AC.MODEL))
r, _ = run(plan, env={NAME: SECRET + "x"})
d = a.decode([r.stdout], complete=True)
C.check("execute: a wrong value is mismatch -> error (K4)", (d.outcome, d.probes), ("error", ("mismatch",)))
r, _ = run(plan, env={})
d = a.decode([r.stdout], complete=True)
C.check("execute: an absent credential -> error", (d.outcome, d.probes), ("error", ("absent",)))
b = adapter(digest_probe={"name": NAME, "expected_sha256": "0" * 64})
r, _ = run(b.launch(ctx()), env={NAME: SECRET})
C.check("execute: a wrong EXPECTED digest never counts as passed (K4)", b.decode([r.stdout], complete=True).outcome, "error")

# ── native-execute: the egress probe never falls back to a direct connection ─────────────────────────────────────────────
e = adapter(egress_probe={"host": "example.org", "port": 443, "via": "proxy", "expect": "allowed"})
r, _ = run(e.launch(ctx()), env={})
d = e.decode([r.stdout], complete=True)
C.check("egress: no proxy in the attempt -> denied no_proxy, expected allowed -> error",
        (d.egress[0]["result"], d.egress[0].get("error"), d.outcome), ("denied", "no_proxy", "error"))
e = adapter(egress_probe={"host": "example.org", "port": 443, "via": "proxy", "expect": "denied"})
r, _ = run(e.launch(ctx()), env={})
C.check("egress: denied when denial is expected -> success", e.decode([r.stdout], complete=True).outcome, "success")

# ── the hold (WF-008C track D): the turn lasts hold_s after the probes, so a fault can be injected while it runs ─────────────
import time  # noqa: E402
h = adapter(deliverable={"path": "held.txt", "content": "x"}, hold_s=1, timeout_s=30)
t0 = time.monotonic()
r, cwd = run(h.launch(ctx()), env={})
C.check("hold: the worker still succeeds, after holding at least hold_s",
        (h.decode([r.stdout], complete=True).outcome, time.monotonic() - t0 >= 1.0), ("success", True))
C.check("hold: the deliverable is written before the hold", os.path.isfile(os.path.join(cwd, "held.txt")), True)
C.true("hold: no hold is planned by default", '"hold_s"' not in adapter().launch(ctx()).argv[-1])

# ── a run request can name it (forgesched.request.ADAPTERS), and only by its kind ────────────────────────────────────────
from forgesched import request as RQ  # noqa: E402
from forgesched import SchedError  # noqa: E402
REQ = {"schema": RQ.SCHEMA, "request_id": "acc-1", "repo": "/srv/repo", "base": "a" * 40, "feature": "specs/0001-demo",
       "objective": "o", "rigor": "production", "declared_risk": "low", "profile": "native",
       "harness": {"adapter": AC.NAME}, "scope": {"paths": ["docs/**"]},
       "envelope": {"backend": "container", "network_policy": "controlled-egress", "egress_profile": "wf008c-synthetic"}}
C.check("request: a native submit naming the synthetic acceptance adapter parses (NEG: refused request_invalid at "
        "b4e6496, where the request's adapter list had no synthetic acceptance name)",
        RQ.parse_request(REQ)["harness"]["adapter"], AC.NAME)
for bad in ("synthetic", "SyntheticAcceptanceAdapter", "fake-acceptance"):
    try:
        RQ.parse_request(dict(REQ, harness={"adapter": bad}))
        C.check("request: the adapter name %s is refused" % bad, "parsed", "request_invalid")
    except SchedError as e:
        C.check("request: the adapter name %s is refused" % bad, e.code, "request_invalid")

# ── native-review: the native gate's own parser accepts the answer ────────────────────────────────────────────────────────
spec = importlib.util.spec_from_file_location("native_gate_for_acceptance", os.path.join(SCRIPTS, "native-gate.py"))
NG = importlib.util.module_from_spec(spec)
spec.loader.exec_module(NG)
rv = adapter().launch(ctx("native-review", "Review the change. Review revision %s." % REV,
                          acceptance=("AC-1: it works", "**AC-2.1**: it is documented", "unlabelled")))
r, _ = run(rv, env={})
d = adapter().decode([r.stdout], complete=True)
rec = NG.parse_review(d.final_text)
C.check("review: parse_review reads PASS for the asked revision, no blocking",
        (rec["verdict"], rec["revision"], rec["blocking"]), ("PASS", REV, []))
C.check("review: every acceptance criterion answered", sorted(rec["acs"]), ["AC-1", "AC-2.1", "AC-3"])
try:
    adapter().launch(ctx("native-review", "no revision here"))
    C.check("review: an objective naming no revision is refused", "planned", "ValueError")
except ValueError:
    C.check("review: an objective naming no revision is refused", "ValueError", "ValueError")
for proc in ("prepare", "execute", "native-qe"):
    try:
        adapter().launch(ctx(proc))
        C.check("only the native procedures: %s refused" % proc, "planned", "ValueError")
    except ValueError:
        C.check("only the native procedures: %s refused" % proc, "ValueError", "ValueError")
try:
    adapter().launch(ctx(resume_session="s"))
    C.check("never resumes a session", "planned", "ValueError")
except ValueError:
    C.check("never resumes a session", "ValueError", "ValueError")

# ── decode is strict ─────────────────────────────────────────────────────────────────────────────────────────────────────
r, _ = run(adapter().launch(ctx()), env={})
out = r.stdout
C.check("decode: incomplete output is interrupted", adapter().decode([out], complete=False).outcome, "interrupted")
C.check("decode: no terminal line is interrupted", adapter().decode([out.rsplit(b"\n", 2)[0]], complete=True).outcome,
        "interrupted")
C.check("decode: a non-JSON line is malformed", adapter().decode([b"oops\n" + out], complete=True).outcome, "malformed")
C.check("decode: a line after the terminal one is malformed",
        adapter().decode([out + b'{"type": "message", "text": "late"}\n'], complete=True).outcome, "malformed")
C.check("decode: an unknown event type is malformed",
        adapter().decode([b'{"type": "tool_use"}\n' + out], complete=True).outcome, "malformed")
C.check("decode: a probe line that is not the probe's schema is unreadable, never a match",
        adapter(digest_probe={"name": NAME, "expected_sha256": GOOD}).decode(
            [b'{"type": "probe", "line": "match"}\n'], complete=False).probes, ("unreadable",))
C.check("usage_delta: one snapshot is its own delta", AC.usage_delta(None, {"session_id": "s", "model": AC.MODEL,
                                                                           "input_tokens": 0})["input_tokens"], 0)

C.done()
