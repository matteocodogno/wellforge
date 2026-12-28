#!/usr/bin/env python3
"""forgeworker policy + authz (WF-008 T8): plan §3 (guarantee matrix as data), §4, §5.1, §5.4, §6 (start-up probes,
the mandatory duplicate-network-name 409 probe, §19 B2), §10.4 (autonomous capability gate), §11, ACs 1.1-1.3, 4.1,
4.4-4.6, 16.2 (and 16.3's scheduler refusal).

Every refusal is asserted with the fake Docker daemon's request log: a refused cell sends no request at all. The 409 probe is
exercised through the real client with a fence hook against the fake daemon (tracked temporary resources, verified cleanup).
Store sections need SQLite >= 3.51.3; WF_REQUIRE_STORE=1 makes that mandatory.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-policy.test.py
"""
import inspect
import json
import os
import sqlite3
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
T.exercise_deferred_autonomous()   # A19: this suite exercises autonomous nodes and the deferred macOS paths on any host; the default refusal is pinned by its A19 cases
import fakedocker as FD  # noqa: E402

from forgeworker import authz as Z  # noqa: E402
from forgeworker import dockerapi as D  # noqa: E402
from forgeworker import node as N  # noqa: E402
from forgeworker import policy as P  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-policy")
ROOT = os.path.realpath(tempfile.mkdtemp(prefix="fp", dir="/tmp"))
os.chmod(ROOT, 0o700)
_n = [0]
EUID = os.geteuid()
SVC, OP = 4242, 4243
ALL_FAKES = []


def uniq(p="x"):
    _n[0] += 1
    return "%s%d" % (p, _n[0])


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


def make_node(profile):
    d = os.path.join(ROOT, uniq("state"))
    os.makedirs(d, mode=0o700)
    auto = profile == "autonomous_isolated"
    return N.provision(d, profile=profile, service_uid=SVC if auto else EUID, operator_uid=OP if auto else None,
                       interpreter="/opt/wf/bin/python3", reader=Layers(), owners={0, EUID}, allow_sticky=True)


TD, AUTO = make_node("trusted_development"), make_node("autonomous_isolated")
WHO = {"authorized_by": "maintainer", "scope": "run r1", "time": "2026-12-08T10:00:00Z"}


def ctx(node):
    """The injected invocation facts: the euid of the controller process (never the real one for an autonomous node)."""
    return dict(euid=SVC if node is AUTO else EUID, accounts=Accts(), console=Console())


def fresh(**kw):
    f = FD.FakeDocker(os.path.join(ROOT, uniq("s")), **kw)
    f.start()
    ALL_FAKES.append(f)
    return f


def fenced_client(fake, log=None, negotiate=True):
    log = [] if log is None else log
    c = T.docker_client(fake.path, before_send=lambda info: log.append(info.op) if info.mutating else None)
    if negotiate:
        c.negotiate()
    return c, log


def code(fn):
    try:
        fn()
    except WorkerError as e:
        return e.code, e.detail.get("reason")
    except Exception as e:  # noqa: BLE001
        return "%s: %s" % (type(e).__name__, e), None
    return None, None


def ok(fn):
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        C.check("unexpected error", "%s: %s" % (type(e).__name__, e), None)
        return None


# ══ A. the matrix as data (AC-1.1, §3) ═══════════════════════════════════════════════════════════════════════════
print("# matrix data")
C.check("exactly two backends", P.BACKENDS, ("host", "container"))
C.check("policies represented (AC-4.1; WF-008C adds controlled-egress)", P.POLICIES, ("none", "run-local", "allowlist", "unrestricted", "controlled-egress"))
C.check("profiles are the node's", P.PROFILES, N.PROFILES)
C.check("host declares no enforced property (AC-1.1)", P.ENFORCED["host"], frozenset())
C.check("container declares every property of the guarantee table", P.ENFORCED["container"], frozenset(P.GUARANTEES))
C.check("eight guarantee properties", len(P.GUARANTEES), 8)
for prop, row in P.GUARANTEES.items():
    C.check("every property states all five columns: %s" % prop, sorted(row),
            ["container:controlled-egress", "container:none", "container:run-local", "container:unrestricted", "host"])
C.check("host: filesystem isolation is N", P.GUARANTEES["fs_isolation"]["host"], "N")
C.check("container none: filesystem isolation is E", P.GUARANTEES["fs_isolation"]["container:none"], "E")
C.check("unrestricted: no outbound path is N", P.GUARANTEES["no_outbound_network"]["container:unrestricted"], "N")
C.check("unrestricted: no access to other runs' services is N", P.GUARANTEES["no_other_run_services"]["container:unrestricted"], "N")
C.check("run-local: other runs' services E (own pod only)", P.GUARANTEES["no_other_run_services"]["container:run-local"].startswith("E"), True)
C.check("unrestricted env delivery is env only, ambient credentials N", P.GUARANTEES["explicit_env"]["container:unrestricted"].startswith("env only"), True)
C.check("host cancellation: process group, macOS remainder unverified", "unverified" in P.GUARANTEES["verified_termination"]["host"], True)
C.check("every (backend, policy) has a cell for each profile", sorted((b, p, pr) for (b, p), cells in P.MATRIX.items() for pr in cells),
        sorted((b, p, pr) for b in P.BACKENDS for p in P.POLICIES for pr in P.PROFILES))
U = sorted((b, p, pr) for (b, p), cells in P.MATRIX.items() for pr, c in cells.items() if c.status == "unavailable")
C.check("the U cells are exactly the plan's", U, sorted([
    ("host", "unrestricted", "autonomous_isolated"),
    ("host", "none", "trusted_development"), ("host", "none", "autonomous_isolated"),
    ("host", "run-local", "trusted_development"), ("host", "run-local", "autonomous_isolated"),
    ("host", "allowlist", "trusted_development"), ("host", "allowlist", "autonomous_isolated"),
    ("host", "controlled-egress", "trusted_development"), ("host", "controlled-egress", "autonomous_isolated"),
    ("container", "unrestricted", "autonomous_isolated"),
    ("container", "allowlist", "trusted_development"), ("container", "allowlist", "autonomous_isolated")]))
C.check("E cells are autonomous container none/run-local/controlled-egress only", sorted((b, p, pr) for (b, p), cells in P.MATRIX.items()
                                                                        for pr, c in cells.items() if c.status == "enforced"),
        [("container", "controlled-egress", "autonomous_isolated"), ("container", "none", "autonomous_isolated"),
         ("container", "run-local", "autonomous_isolated")])
CODES = {c.code for cells in P.MATRIX.values() for c in cells.values() if c.status == "unavailable"}
C.check("U refusal codes", CODES, {"capability_unavailable", "network_policy_unsupported"})
C.check("every U cell names its code per §3: host/none, run-local, allowlist -> network_policy_unsupported (AC-4.6)",
        {P.MATRIX[("host", p)][pr].code for p in ("none", "run-local", "allowlist", "controlled-egress") for pr in P.PROFILES}, {"network_policy_unsupported"})
C.check("autonomous host/unrestricted -> capability_unavailable (profile)", P.MATRIX[("host", "unrestricted")]["autonomous_isolated"].code, "capability_unavailable")
C.check("autonomous container/unrestricted -> capability_unavailable (M7)", P.MATRIX[("container", "unrestricted")]["autonomous_isolated"].code, "capability_unavailable")
C.check("container/allowlist -> network_policy_unsupported (AC-4.4)", {P.MATRIX[("container", "allowlist")][pr].code for pr in P.PROFILES}, {"network_policy_unsupported"})
C.raises_exc("a request has no profile field (M7: the profile is the node's)", TypeError, lambda: P.Request(backend="container", network_policy="none", profile="trusted_development"))
C.check("no parameter of negotiate is a profile", "profile" in inspect.signature(P.negotiate).parameters, False)
C.raises("an unknown backend is refused", "capability_unavailable", lambda: P.cell("trusted_development", "podman", "none"))
C.raises("an unknown policy is refused", "network_policy_unsupported", lambda: P.cell("trusted_development", "container", "wide-open"))
C.raises_exc("an unknown profile is a programming error", ValueError, lambda: P.cell("root", "container", "none"))

# ══ B. refusal of every U cell: nothing is sent to the daemon ══════════════════════════════════════════════════
print("# U cells: refused before any request")
fake = fresh()
client, flog = fenced_client(fake, negotiate=False)
base_requests = len(fake.requests)
for backend, policy, profile in U:
    node = TD if profile == "trusted_development" else AUTO
    req = P.Request(backend=backend, network_policy=policy, trusted_host=True, authorization=WHO)
    want = P.MATRIX[(backend, policy)][profile].code
    got = code(lambda: P.negotiate(node, req, client=client, store=object(), **ctx(node)))
    C.check("U %s/%s on %s -> %s" % (backend, policy, profile, want), got[0], want)
C.check("zero requests (not even a read) reached the daemon for every U cell", len(fake.requests) - base_requests, 0)
C.check("zero fence hook calls", flog, [])

# ══ C. node-level gates (the trusted invocation boundary, §5.1) ════════════════════════════════════════════════
print("# invocation boundary")
req_none = P.Request(backend="container", network_policy="none")
C.check("euid 0 is refused on every node", [code(lambda n=n: P.negotiate(n, req_none, store=object(), euid=0, accounts=Accts(), console=Console()))[0] for n in (TD, AUTO)],
        ["identity_mismatch", "identity_mismatch"])
C.check("autonomous: euid is not the service uid -> identity_mismatch", code(lambda: P.negotiate(AUTO, req_none, store=object(), euid=SVC + 5, accounts=Accts(), console=Console()))[0],
        "identity_mismatch")
C.check("trusted-development: a scheduler session is refused (capability_unavailable)", code(lambda: P.negotiate(TD, req_none, store=object(), session="scheduler", **ctx(TD)))[0],
        "capability_unavailable")
C.check("trusted-development: an unattended entry point is refused", code(lambda: P.negotiate(TD, req_none, store=object(), unattended=True, **ctx(TD)))[0],
        "capability_unavailable")
C.check("authz.check_session: scheduler refused on trusted-development", code(lambda: Z.check_session(TD, session="scheduler", **ctx(TD))), ("capability_unavailable", "scheduler_on_trusted_development"))
C.check("authz.check_session: scheduler allowed to the service identity on autonomous", code(lambda: Z.check_session(AUTO, session="scheduler", **ctx(AUTO))), (None, None))
C.check("authz.check_session: scheduler refused to another uid on autonomous", code(lambda: Z.check_session(AUTO, session="scheduler", euid=SVC + 1, accounts=Accts(), console=Console()))[0],
        "identity_mismatch")

# ══ D. authz: the autonomous capability gate (§10.4, M7, AC-16.2) ════════════════════════════════════════════
print("# authz")


class Verifier:
    def __init__(self, answer=True, fail=None):
        self.answer, self.fail, self.calls = answer, fail, []

    def __call__(self, **kw):
        self.calls.append(kw)
        if self.fail:
            raise self.fail
        return self.answer


def gate(profile, policy, grants=("GH_TOKEN",), registry=None, **kw):
    args = dict(registry=registry, run_id="r1", attempt_id="a1", prerequisites_verified=True, enforcement_verified=True, authorization=None)
    args.update(kw)
    return Z.check_grants(profile, policy, grants, **args)


reg = Z.Registry()
C.check("no grants: always allowed, nothing consulted", code(lambda: gate("autonomous_isolated", "none", grants=(), registry=reg)), (None, None))
C.check("autonomous + grants, no verifier registered -> capability_unavailable", code(lambda: gate("autonomous_isolated", "none", registry=reg)), ("capability_unavailable", "no_verifier"))
good = Verifier(True)
reg.register(good)
C.check("a verifier + prerequisites + enforced none -> allowed", code(lambda: gate("autonomous_isolated", "none", registry=reg)), (None, None))
C.check("...run-local too", code(lambda: gate("autonomous_isolated", "run-local", registry=reg)), (None, None))
C.check("the verifier saw names, run and attempt only", good.calls[0], {"name": "GH_TOKEN", "run_id": "r1", "attempt_id": "a1"})
n_calls = len(good.calls)
C.check("a registered verifier alone does not enable grants: prerequisites unverified", code(lambda: gate("autonomous_isolated", "none", registry=reg, prerequisites_verified=False)),
        ("capability_unavailable", "prerequisites_unverified"))
C.check("...nor with the policy's enforcement unverified", code(lambda: gate("autonomous_isolated", "none", registry=reg, enforcement_verified=False)),
        ("capability_unavailable", "enforcement_unverified"))
C.check("...a truthy non-True flag is not verification", code(lambda: gate("autonomous_isolated", "none", registry=reg, prerequisites_verified=1))[0], "capability_unavailable")
C.check("...the verifier was never asked in those refusals", len(good.calls), n_calls)
C.check("unrestricted is refused on autonomous even with verifier + authorization (M7)", code(lambda: gate("autonomous_isolated", "unrestricted", registry=reg, authorization=WHO)),
        ("capability_unavailable", "unrestricted_on_autonomous"))
C.check("allowlist grants -> network_policy_unsupported", code(lambda: gate("autonomous_isolated", "allowlist", registry=reg))[0], "network_policy_unsupported")
for answer in (False, None, "yes", 1, [True]):
    r = Z.Registry()
    r.register(Verifier(answer))
    e = C.raises("a verifier answering %r is not an approval" % (answer,), "grant_not_authorized", lambda r=r: gate("autonomous_isolated", "none", registry=r))
    C.check("  detail names the grant", e and e.detail.get("grant"), "GH_TOKEN")
r = Z.Registry()
r.register(Verifier(fail=RuntimeError("boom")))
e = C.raises("a verifier that raises is a refusal, not a pass", "grant_not_authorized", lambda: gate("autonomous_isolated", "none", registry=r))
C.check("  reason verifier_error", e and e.detail.get("reason"), "verifier_error")
second = Z.Registry()
second.register(lambda **kw: kw["name"] == "A")
C.check("every grant is verified: the second one refused", code(lambda: gate("autonomous_isolated", "none", grants=("A", "B"), registry=second)), ("grant_not_authorized", None))
C.check("a caller authorization record never substitutes for the verifier on autonomous", code(lambda: gate("autonomous_isolated", "none", registry=Z.Registry(), authorization=WHO)),
        ("capability_unavailable", "no_verifier"))
C.raises_exc("the verifier must be callable", TypeError, lambda: Z.Registry().register("approve-everything"))
C.raises("a second registration in a process is refused", "capability_unavailable", lambda: reg.register(Verifier(True)))
C.check("...and the first one stays", reg.verifier is good, True)
C.check("trusted-development grants need the caller authorization record", code(lambda: gate("trusted_development", "none", registry=Z.Registry())), ("grant_not_authorized", "authorization_missing"))
for desc, rec in (("empty", {}), ("not a dict", "me"), ("missing time", {"authorized_by": "x", "scope": "s"}), ("blank author", dict(WHO, authorized_by=" "))):
    C.check("trusted-development: record %s refused" % desc, code(lambda rec=rec: gate("trusted_development", "none", registry=Z.Registry(), authorization=rec))[0], "grant_not_authorized")
C.check("trusted-development: a record is enough (recorded, not proof); no verifier is consulted", code(lambda: gate("trusted_development", "none", registry=Z.Registry(), authorization=WHO)), (None, None))
C.check("trusted-development: unrestricted grants are not special-cased by the gate", code(lambda: gate("trusted_development", "unrestricted", registry=Z.Registry(), authorization=WHO)), (None, None))
r = gate("trusted_development", "none", registry=Z.Registry(), authorization=WHO)
C.check("the gate returns the recorded evidence", (r.grants, r.authorization), (("GH_TOKEN",), WHO))
for bad in (["GH_TOKEN"], "GH_TOKEN", ("A", 3), None):
    C.raises_exc("grants must be a tuple of names: %r" % (bad,), (TypeError, ValueError), lambda bad=bad: gate("autonomous_isolated", "none", grants=bad, registry=reg))

print("# unrestricted (§11, AC-4.5)")
C.check("autonomous: refused regardless", code(lambda: Z.check_unrestricted("autonomous_isolated", "container", authorization=WHO, trusted_host=True, preflight=lambda: []))[0], "capability_unavailable")
C.check("autonomous host: refused regardless", code(lambda: Z.check_unrestricted("autonomous_isolated", "host", authorization=WHO, trusted_host=True))[0], "capability_unavailable")
C.check("trusted-dev container without authorization -> unrestricted_not_authorized", code(lambda: Z.check_unrestricted("trusted_development", "container", authorization=None, preflight=lambda: []))[0],
        "unrestricted_not_authorized")
C.check("trusted-dev container without a preflight -> unverifiable (absence is never isolation)", code(lambda: Z.check_unrestricted("trusted_development", "container", authorization=WHO))[0], "unverifiable")
e = C.raises("any positive probe -> unrestricted_unsafe_host", "unrestricted_unsafe_host",
             lambda: Z.check_unrestricted("trusted_development", "container", authorization=WHO, preflight=lambda: ["host.docker.internal:80"]))
C.check("  the hits are carried", e and e.detail.get("hits"), ["host.docker.internal:80"])
C.check("a preflight that raises refuses", code(lambda: Z.check_unrestricted("trusted_development", "container", authorization=WHO, preflight=lambda: 1 / 0))[0], "unverifiable")
C.check("trusted-dev container, authorized, clean preflight -> allowed", code(lambda: Z.check_unrestricted("trusted_development", "container", authorization=WHO, preflight=lambda: [])), (None, None))
C.check("trusted-dev host needs trusted_host=True", code(lambda: Z.check_unrestricted("trusted_development", "host", authorization=WHO, trusted_host=False))[0], "host_not_trusted")
C.check("trusted-dev host needs the authorization", code(lambda: Z.check_unrestricted("trusted_development", "host", authorization=None, trusted_host=True))[0], "unrestricted_not_authorized")
C.check("trusted-dev host, trusted + authorized -> allowed (no preflight: no container network)", code(lambda: Z.check_unrestricted("trusted_development", "host", authorization=WHO, trusted_host=True)), (None, None))

print("# no production bypass")
src_dir = os.path.dirname(P.__file__)
for mod in ("policy.py", "authz.py"):
    text = open(os.path.join(src_dir, mod)).read()
    C.check("%s reads no environment variable and no config file" % mod, [t for t in ("os.environ", "getenv", "import os", "open(", "configparser") if t in text], [])
    C.check("%s has no test/bypass switch" % mod, [t for t in ("bypass", "skip_gate", "TESTING", "unsafe_allow", "force=") if t in text.replace("No bypass", "").replace("no bypass", "")], [])
public = sorted(n for n in dir(Z) if not n.startswith("_"))
C.check("authz exposes no 'enable' or 'allow' hook", [n for n in public if n.lower().startswith(("enable", "allow", "force", "disable"))], [])
os.environ.update({"WF_ALLOW_GRANTS": "1", "WF_TESTING": "1", "WF_SKIP_AUTHZ": "1", "FORGE_UNRESTRICTED": "1"})
try:
    C.check("environment variables change nothing: grants without a verifier", code(lambda: gate("autonomous_isolated", "none", registry=Z.Registry()))[0], "capability_unavailable")
    C.check("environment variables change nothing: unrestricted on autonomous", code(lambda: gate("autonomous_isolated", "unrestricted", registry=reg, authorization=WHO))[0], "capability_unavailable")
finally:
    for k in ("WF_ALLOW_GRANTS", "WF_TESTING", "WF_SKIP_AUTHZ", "FORGE_UNRESTRICTED"):
        os.environ.pop(k, None)
# the process-wide registry: once per process, in process; a test verifier uses the same API (synthetic values only)
prog = r"""
import sys
sys.path.insert(0, %r)
from forgeworker import authz as Z
from forgeworker.errors import WorkerError
def code(fn):
    try: fn()
    except WorkerError as e: return e.code
    return None
a = code(lambda: Z.check_grants("autonomous_isolated", "none", ("SYNTHETIC_TOKEN",), run_id="r", attempt_id="a", prerequisites_verified=True, enforcement_verified=True))
Z.register(lambda **kw: kw["name"] == "SYNTHETIC_TOKEN")
b = code(lambda: Z.check_grants("autonomous_isolated", "none", ("SYNTHETIC_TOKEN",), run_id="r", attempt_id="a", prerequisites_verified=True, enforcement_verified=True))
c = code(lambda: Z.check_grants("autonomous_isolated", "none", ("OTHER",), run_id="r", attempt_id="a", prerequisites_verified=True, enforcement_verified=True))
d = code(lambda: Z.register(lambda **kw: True))
print(a, b, c, d)
""" % os.path.dirname(HERE)
out = subprocess.run([sys.executable, "-c", prog], capture_output=True, text=True, timeout=60)
C.check("process registry: refused before, allowed after the test verifier, other grant refused, re-registration refused", out.stdout.split(),
        ["capability_unavailable", "None", "grant_not_authorized", "capability_unavailable"])
C.check("importing authz registers nothing", Z.default_registry().verifier is None, True)


# ══ D2. WF-008C: the egress authorization and the grant gate under controlled-egress (plan §5, AC-1.5, AC-4.4) ═══════
print("# authz: controlled-egress")
from forgeworker import egress as EG  # noqa: E402
CAT = EG.parse_catalogue(json.dumps({"schema": EG.CATALOGUE_SCHEMA, "profiles": {
    "anthropic": {"destinations": [{"host": "api.anthropic.com", "class": "model_provider"}]}}}).encode())
SNAP = EG.snapshot(CAT, "anthropic", run_id="r1", attempt_id="a1", runtime_id="rt")
OTHER = EG.snapshot(CAT, "anthropic", run_id="r1", attempt_id="a2", runtime_id="rt")
C.check("check_egress: a snapshot of another attempt -> binding_mismatch (before anything is asked)",
        code(lambda: Z.check_egress("trusted_development", OTHER, run_id="r1", attempt_id="a1", authorization=WHO)), ("egress_not_authorized", "binding_mismatch"))
C.check("check_egress: trusted-dev without the record -> authorization_missing",
        code(lambda: Z.check_egress("trusted_development", SNAP, run_id="r1", attempt_id="a1")), ("egress_not_authorized", "authorization_missing"))
C.check("check_egress: trusted-dev with a blank record field -> authorization_missing",
        code(lambda: Z.check_egress("trusted_development", SNAP, run_id="r1", attempt_id="a1", authorization=dict(WHO, scope=" "))), ("egress_not_authorized", "authorization_missing"))
C.check("check_egress: trusted-dev with the record -> the record is returned", Z.check_egress("trusted_development", SNAP, run_id="r1", attempt_id="a1", authorization=WHO), WHO)
ereg = Z.Registry()
C.check("check_egress: autonomous, no egress verifier -> no_verifier (the rollout is off)",
        code(lambda: Z.check_egress("autonomous_isolated", SNAP, registry=ereg, run_id="r1", attempt_id="a1")), ("egress_not_authorized", "no_verifier"))
C.check("  ...an authorization record never replaces the verifier on an autonomous node",
        code(lambda: Z.check_egress("autonomous_isolated", SNAP, registry=ereg, run_id="r1", attempt_id="a1", authorization=WHO)), ("egress_not_authorized", "no_verifier"))
ereg.register(good)        # a GRANT verifier is not an egress verifier
C.check("  ...nor does a registered grant verifier", code(lambda: Z.check_egress("autonomous_isolated", SNAP, registry=ereg, run_id="r1", attempt_id="a1")),
        ("egress_not_authorized", "no_verifier"))
for desc, v, want in (("answers False", Verifier(False), "not_approved"), ("answers a truthy non-True", Verifier(1), "not_approved"),
                      ("answers None", Verifier(None), "not_approved"), ("raises", Verifier(fail=RuntimeError("x")), "verifier_error")):
    r_ = Z.Registry()
    r_.register_egress(v)
    C.check("check_egress: an egress verifier that %s -> %s" % (desc, want), code(lambda: Z.check_egress("autonomous_isolated", SNAP, registry=r_, run_id="r1", attempt_id="a1")),
            ("egress_not_authorized", want))
ev = Verifier(True)
r_ = Z.Registry()
r_.register_egress(ev)
C.check("check_egress: an egress verifier answering exactly True -> allowed", code(lambda: Z.check_egress("autonomous_isolated", SNAP, registry=r_, run_id="r1", attempt_id="a1")), (None, None))
C.check("  it saw the profile, the POLICY digest, run and attempt: plain data, never a credential or a destination list", ev.calls[0],
        {"profile": "anthropic", "policy_digest": SNAP.policy_digest, "run_id": "r1", "attempt_id": "a1"})
C.check("the egress verifier slot cannot be filled with a non-callable", code(lambda: Z.Registry().register_egress("yes"))[0].split(":")[0], "TypeError")

print("# authz: grants under controlled-egress")
greg = Z.Registry()
gv2 = Verifier(True)
greg.register(gv2)
for prof, extra in (("autonomous_isolated", {}), ("trusted_development", {"authorization": WHO})):
    C.check("%s: grants under controlled-egress without a verified snapshot -> egress_unverified" % prof,
            code(lambda: gate(prof, "controlled-egress", registry=greg, **extra)), ("capability_unavailable", "egress_unverified"))
    C.check("%s: ...a snapshot without egress_verified -> egress_unverified" % prof,
            code(lambda: gate(prof, "controlled-egress", registry=greg, egress=SNAP, **extra)), ("capability_unavailable", "egress_unverified"))
    C.check("%s: ...a truthy non-True egress_verified -> egress_unverified" % prof,
            code(lambda: gate(prof, "controlled-egress", registry=greg, egress=SNAP, egress_verified=1, **extra)), ("capability_unavailable", "egress_unverified"))
    C.check("%s: ...egress_verified without a snapshot -> egress_unverified" % prof,
            code(lambda: gate(prof, "controlled-egress", registry=greg, egress_verified=True, **extra)), ("capability_unavailable", "egress_unverified"))
C.check("trusted-dev: the egress gate comes BEFORE the trusted-development branch (review finding 3)",
        code(lambda: gate("trusted_development", "controlled-egress", registry=Z.Registry(), authorization=WHO)), ("capability_unavailable", "egress_unverified"))
n0 = len(gv2.calls)
C.check("autonomous: verified snapshot + verifier -> allowed", code(lambda: gate("autonomous_isolated", "controlled-egress", registry=greg, egress=SNAP, egress_verified=True)), (None, None))
C.check("  the grant verifier also saw the egress profile and policy digest (review finding 7)", gv2.calls[n0],
        {"name": "GH_TOKEN", "run_id": "r1", "attempt_id": "a1", "egress_profile": "anthropic", "policy_digest": SNAP.policy_digest})
C.check("  under none the grant verifier's arguments are unchanged", (gate("autonomous_isolated", "none", registry=greg), sorted(gv2.calls[-1])),
        (gate("autonomous_isolated", "none", registry=greg), ["attempt_id", "name", "run_id"]))
C.check("trusted-dev: verified snapshot + record -> allowed", code(lambda: gate("trusted_development", "controlled-egress", egress=SNAP, egress_verified=True, authorization=WHO)), (None, None))
C.check("no grants under controlled-egress: nothing to gate (the run still needs its own negotiation)", code(lambda: gate("autonomous_isolated", "controlled-egress", grants=(), registry=Z.Registry())),
        (None, None))
from forgeworker import credentials as CRD  # noqa: E402


class _NoRead(dict):
    def __getitem__(self, k):
        raise AssertionError("a value was read")
    get = __contains__ = __getitem__


C.check("credentials.prepare under controlled-egress without the verified snapshot: refused BEFORE any value is read (AC-4.4)",
        code(lambda: CRD.prepare(["GH_TOKEN=env:SRC"], declared=("GH_TOKEN",), profile="trusted_development", network_policy="controlled-egress", run_id="r1",
                                 attempt_id="a1", environ=_NoRead(), authorization=WHO, prerequisites_verified=True)), ("capability_unavailable", "egress_unverified"))
C.check("credentials.prepare with the verified snapshot resolves the value",
        sorted(CRD.prepare(["GH_TOKEN=env:SRC"], declared=("GH_TOKEN",), profile="trusted_development", network_policy="controlled-egress", run_id="r1", attempt_id="a1",
                           environ={"SRC": "synthetic"}, authorization=WHO, prerequisites_verified=True, egress=SNAP, egress_verified=True).names), ["GH_TOKEN"])
C.check("the placeholder `allowlist` is still refused, never reinterpreted (D3)", code(lambda: gate("autonomous_isolated", "allowlist", registry=greg, egress=SNAP, egress_verified=True))[0],
        "network_policy_unsupported")

# ══ E. the duplicate-network-name probe (§6, §19 B2) ═══════════════════════════════════════════════════════════
print("# 409 probe")
fake = fresh()
cl, flog = fenced_client(fake)
events = []
res = ok(lambda: P.probe_duplicate_network_name(cl, nonce="n1", track=lambda ev, kind, ident, name: events.append((ev, kind, name))))
C.check("supported: a duplicate name answers 409", res and res["supported"], True)
C.check("the probe left no network behind (verified by a listing)", fake.networks, {})
C.check("every mutation passed the fence hook: create, create (refused), remove", flog, ["networks.create", "networks.create", "networks.remove"])
C.check("tracked: intended create, created, intended create (refused), removed", [e[0] for e in events], ["intend", "created", "intend", "refused", "removed"])
C.check("the tracked name is the unique probe name", {e[2] for e in events}, {"wf-probe-n1"})
C.check("the temporary resources are in the result", [(r["state"]) for r in res["resources"]], ["removed"])
C.check("exactly one network was created (the second create was refused)", len(fake.executed("POST", r"/networks/create")), 1)
C.check("a network removal was issued by id", len(fake.executed("DELETE", r"/networks/")), 1)
names = set()
for _ in range(3):
    fk = fresh()
    c2, _l = fenced_client(fk)
    P.probe_duplicate_network_name(c2, track=lambda ev, kind, ident, name: names.add(name))
C.check("default probe names are random per call and carry the probe prefix", (len(names), all(n.startswith("wf-probe-") for n in names)), (3, True))

fake = fresh()
fake.allow_duplicate_networks = True
cl, flog = fenced_client(fake)
e = C.raises("a daemon that allows a duplicate name -> backend_unavailable", "backend_unavailable", lambda: P.probe_duplicate_network_name(cl, nonce="n2"))
C.check("  reason", e and e.detail.get("reason"), "duplicate_network_names_allowed")
C.check("  both probe networks were removed and verified", fake.networks, {})

fake = fresh()
cl, flog = fenced_client(fake)
fake.script("POST", r"/networks/create", FD.status(500))
e = C.raises("the first create answering 500 -> backend_unavailable (probe_failed)", "backend_unavailable", lambda: P.probe_duplicate_network_name(cl, nonce="n3"))
C.check("  reason", e and e.detail.get("reason"), "probe_failed")
C.check("  nothing left", fake.networks, {})

fake = fresh()
cl, flog = fenced_client(fake)
fake.script("POST", r"/networks/create", FD.status(500, execute=True))     # the effect happened, the answer says error
e = C.raises("a create that errors after its effect is found by name and removed", "backend_unavailable", lambda: P.probe_duplicate_network_name(cl, nonce="n4"))
C.check("  swept: nothing left behind", fake.networks, {})

fake = fresh()
cl, flog = fenced_client(fake)
fake.script("POST", r"/networks/create", FD.withhold("close"))             # response lost: id unknown to the caller
e = C.raises("a lost create response is settled by the by-name sweep", "backend_unavailable", lambda: P.probe_duplicate_network_name(cl, nonce="n5"))
C.check("  nothing left behind", fake.networks, {})

fake = fresh()
cl, flog = fenced_client(fake)
fake.script("DELETE", r"/networks/", FD.status(500), times=50)
ev = []
e = C.raises("a removal that fails -> cleanup_incomplete, never a pass", "cleanup_incomplete", lambda: P.probe_duplicate_network_name(cl, nonce="n6", track=lambda *a: ev.append(a)))
C.check("  the leaked id and name are named", (len(e.detail.get("leaked", [])), e.detail.get("name")), (1, "wf-probe-n6"))
C.check("  the leak is tracked", [x[0] for x in ev if x[0] == "leaked"], ["leaked"])
C.check("  the object really is still there (the failure is not hidden)", len(fake.networks), 1)

fake = fresh()
cl, flog = fenced_client(fake)
fake.script("GET", r"/networks$", FD.status(500), times=5)
e = C.raises("a cleanup that cannot be verified (listing fails) -> cleanup_incomplete", "cleanup_incomplete", lambda: P.probe_duplicate_network_name(cl, nonce="n7"))
C.check("  reason", e and e.detail.get("reason"), "unverifiable_cleanup")

fake = fresh()
unfenced = T.docker_client(fake.path, allow_unfenced=True)
unfenced.negotiate()
C.check("an unfenced executor is refused before any mutation", code(lambda: P.probe_duplicate_network_name(unfenced, nonce="n8")), ("unverifiable", "probe_unfenced"))
C.check("  and nothing was sent", fake.seen("POST"), [])

fake = fresh()
cl, flog = fenced_client(fake, negotiate=False)
C.check("an executor that was not negotiated -> backend_unavailable", code(lambda: P.probe_duplicate_network_name(cl, nonce="n9"))[0], "backend_unavailable")


class DuckFenced:
    fenced = True

    def network_create(self, spec, **kw):
        raise D.DockerApiError(409, "exists")

    def network_remove(self, nid, **kw):
        pass

    def network_list(self, **kw):
        return []


C.check("an executor that declares fenced=True is accepted (T13 supplies the fenced attempt executor)", code(lambda: P.probe_duplicate_network_name(DuckFenced(), nonce="n10"))[0],
        "backend_unavailable")        # create refused at once: the very first create answered 409 -> not a pass

# ══ F. negotiation end to end (the store, the API version, the probe) ════════════════════════════════════════════
print("# negotiate")
if sqlite3.sqlite_version_info < (3, 51, 3):
    if os.environ.get("WF_REQUIRE_STORE"):
        C.check("SQLite >= 3.51.3 (WF_REQUIRE_STORE is set)", sqlite3.sqlite_version, ">= 3.51.3")
    else:
        print("# SKIPPED: the negotiation sections need SQLite >= 3.51.3 (this: %s); CI sets WF_REQUIRE_STORE=1. This is not a verification."
              % sqlite3.sqlite_version)
    HAVE_STORE = False
else:
    HAVE_STORE = True
if HAVE_STORE:
    import forgerun_testlib as FT  # noqa: E402
    from forgerun import Store  # noqa: E402
    from forgerun import migrations as MIG  # noqa: E402
    from forgerun.errors import StoreError  # noqa: E402

    world = FT.World(os.path.join(ROOT, "w"), "w")
    conn = FT.raw_conn(world.s)
    passing = dict(closure_check=lambda: None, continuity_check=lambda: None, selftest=lambda: None, pod_selftest=lambda: None)

    def go(node, req, fake_, probe_log=None, **kw):
        cl_, log_ = fenced_client(fake_, negotiate=False)
        args = dict(client=cl_, store=conn, nonce="nn", **ctx(node))
        args.update(passing)
        args.update(kw)
        return P.negotiate(node, req, **args), log_

    f1 = fresh()
    r, log = go(TD, P.Request(backend="container", network_policy="none"), f1)
    C.check("trusted-dev container/none negotiates", (r.profile, r.backend, r.network_policy, r.status), ("trusted_development", "container", "none", "available"))
    C.check("  labelled with the node's profile in the result (AC-1.3)", r.label, "trusted_development")
    C.check("  daemon API recorded", r.daemon["ApiVersion"], "1.57")
    C.check("  the probe ran and left nothing", (r.probe["supported"], f1.networks), (True, {}))
    C.check("  guarantees for the container column are the table's", r.guarantees["fs_isolation"], "E")
    f2 = fresh()
    r, _ = go(AUTO, P.Request(backend="container", network_policy="none"), f2)
    C.check("autonomous container/none negotiates and is enforced", (r.status, r.label), ("enforced", "autonomous_isolated"))
    f3 = fresh()
    r, _ = go(AUTO, P.Request(backend="container", network_policy="run-local"), f3)
    C.check("autonomous container/run-local negotiates with the pod self-test", (r.status, r.network_policy), ("enforced", "run-local"))
    f4 = fresh()
    r, _ = go(TD, P.Request(backend="host", network_policy="unrestricted", trusted_host=True, authorization=WHO), f4, client=None)
    C.check("trusted-dev host/unrestricted negotiates: no daemon is touched", (r.status, r.backend, f4.requests, r.enforced), ("available", "host", [], frozenset()))
    C.check("  the host column of the guarantee table", (r.guarantees["fs_isolation"], r.label), ("N", "trusted_development"))
    f5 = fresh()
    r, _ = go(TD, P.Request(backend="container", network_policy="unrestricted", authorization=WHO), f5, preflight=lambda: [])
    C.check("trusted-dev container/unrestricted: authorized + clean preflight", (r.status, r.guarantees["no_outbound_network"]), ("available", "N"))
    f6 = fresh()
    C.check("...a positive preflight is refused before any request", (code(lambda: go(TD, P.Request(backend="container", network_policy="unrestricted", authorization=WHO), f6,
                                                                                    preflight=lambda: ["169.254.169.254"]))[0], f6.requests), ("unrestricted_unsafe_host", []))
    f6 = fresh()
    C.check("...unrestricted without authorization is refused before any request", (code(lambda: go(TD, P.Request(backend="container", network_policy="unrestricted"), f6,
                                                                                                   preflight=lambda: []))[0], f6.requests), ("unrestricted_not_authorized", []))
    f6 = fresh()
    C.check("host without trusted_host=True -> host_not_trusted, nothing sent", (code(lambda: go(TD, P.Request(backend="host", network_policy="unrestricted", authorization=WHO), f6))[0], f6.requests),
            ("host_not_trusted", []))

    print("# negotiate: mandatory capability checks")
    fx = fresh()
    fx.set_versions("1.42", "1.24")
    e = C.raises("daemon API below 1.43 -> backend_unavailable", "backend_unavailable", lambda: go(TD, req_none, fx))
    C.check("  no mutation was sent (no probe)", fx.seen("POST"), [])
    fx = fresh()
    fx.set_versions("1.57", "1.44")
    C.raises("MinAPIVersion above 1.43 -> backend_unavailable", "backend_unavailable", lambda: go(TD, req_none, fx))
    fx = fresh()
    fx.allow_duplicate_networks = True
    C.raises("a daemon allowing duplicate network names is refused (the probe is mandatory, §19 B2)", "backend_unavailable", lambda: go(TD, req_none, fx))
    C.check("  its probe networks were cleaned", fx.networks, {})
    fx = fresh()
    C.check("there is no way to skip the probe: no parameter of negotiate names it", [p for p in inspect.signature(P.negotiate).parameters if "probe" in p and p != "probe_executor"], [])
    cl_, _l = fenced_client(fx, negotiate=False)
    r = ok(lambda: P.negotiate(TD, req_none, client=cl_, store=conn, nonce="n11", **ctx(TD), **passing))
    C.check("negotiate ran the probe on its own (a POST /networks/create + DELETE)", (len(fx.executed("POST", r"/networks/create")), len(fx.executed("DELETE", r"/networks/"))), (1, 1))
    fx = fresh()
    unf = T.docker_client(fx.path, allow_unfenced=True)
    C.check("an unfenced client cannot run the mandatory probe: unverifiable, nothing mutated", (code(lambda: P.negotiate(TD, req_none, client=unf, store=conn, **ctx(TD), **passing))[0], fx.seen("POST")),
            ("unverifiable", []))
    fx = fresh()
    C.check("a container negotiation without any client -> unverifiable", code(lambda: P.negotiate(TD, req_none, store=conn, **ctx(TD), **passing))[0], "unverifiable")
    # a separate fenced probe executor (T13 supplies the attempt-bound one)
    fx = fresh()
    c_read = T.docker_client(fx.path, allow_unfenced=True)
    c_fen, plog = fenced_client(fx, negotiate=False)
    c_fen.negotiate()
    r = ok(lambda: P.negotiate(TD, req_none, client=c_read, probe_executor=c_fen, store=conn, **ctx(TD), **passing))
    C.check("a separate fenced probe executor ran the probe (its fence hook saw the create)", ("networks.create" in plog, len(fx.executed("POST"))), (True, 1))

    print("# negotiate: store schema (T3 constraint)")
    f7 = fresh()
    C.check("no store -> unverifiable, nothing sent", (code(lambda: go(TD, req_none, f7, store=None))[0], f7.requests), ("unverifiable", []))
    old = FT.World(os.path.join(ROOT, "old"), "w")
    raw = FT.raw_conn(old.s)
    raw.execute("DROP TRIGGER meta_no_replace_upd")
    raw.execute("UPDATE meta SET value = ? WHERE key = 'schema_contract'", (MIG.contract(raw),))
    if raw.in_transaction:
        raw.commit()
    f8 = fresh()
    snap = subprocess.run(["shasum", old.s.location.path], capture_output=True, text=True).stdout
    try:
        P.negotiate(TD, req_none, client=fenced_client(f8, negotiate=False)[0], store=raw, **ctx(TD), **passing)
        got = None
    except StoreError as e:
        got = (e.code, e.detail.get("reason"))
    C.check("a pre-r2 development v2 store is schema_unsupported at negotiation (never upgraded)", got, ("schema_unsupported", "dev_schema_outdated"))
    C.check("  no request reached the daemon and the store file is untouched", (f8.requests, subprocess.run(["shasum", old.s.location.path], capture_output=True, text=True).stdout), ([], snap))
    raw.close()
    f9 = fresh()
    C.check("the host backend checks the store too: unverifiable without one", code(lambda: P.negotiate(
        TD, P.Request(backend="host", network_policy="unrestricted", trusted_host=True, authorization=WHO), store=None, **ctx(TD)))[0], "unverifiable")

    print("# negotiate: the autonomous container checks")
    for missing in ("closure_check", "continuity_check", "selftest"):
        fa = fresh()
        e = C.raises("autonomous: a missing %s -> unverifiable" % missing, "unverifiable", lambda m=missing: go(AUTO, req_none, fa, **{m: None}))
        C.check("  reason names it; no mutation", (e and e.detail.get("check"), fa.seen("POST")), (missing.replace("_check", ""), []))
    for name, want in (("closure_check", "closure_unverified"), ("continuity_check", "continuity_lost"), ("selftest", "backend_unavailable")):
        fa = fresh()
        C.check("autonomous: %s returning False -> %s" % (name, want), (code(lambda n=name: go(AUTO, req_none, fa, **{n: lambda: False}))[0], fa.seen("POST")), (want, []))
    fa = fresh()

    def planted():
        raise WorkerError("closure_unverified", "/x/y: group-writable", {"path": "/x/y"})
    e = C.raises("autonomous: a failing closure check propagates its own error", "closure_unverified", lambda: go(AUTO, req_none, fa, closure_check=planted))
    C.check("  with its path", e and e.detail.get("path"), "/x/y")
    fa = fresh()
    C.check("a check that crashes is unverifiable, never a pass", code(lambda: go(AUTO, req_none, fa, continuity_check=lambda: 1 / 0))[0], "unverifiable")
    fa = fresh()
    C.check("autonomous run-local without the pod self-test -> unverifiable", code(lambda: go(AUTO, P.Request(backend="container", network_policy="run-local"), fa, pod_selftest=None))[0], "unverifiable")
    fa = fresh()
    C.check("autonomous run-local with a failing pod self-test -> network_policy_unsupported (AC-4.3), never unrestricted",
            code(lambda: go(AUTO, P.Request(backend="container", network_policy="run-local"), fa, pod_selftest=lambda: False))[0], "network_policy_unsupported")
    fa = fresh()
    C.check("trusted-dev needs no closure check (Docker Desktop: reported, not gating)", code(lambda: go(TD, req_none, fa, closure_check=None))[0], None)

    print("# negotiate: grants")
    rg = Z.Registry()
    gv = Verifier(True)
    rg.register(gv)
    fg = fresh()
    r, _ = go(AUTO, P.Request(backend="container", network_policy="none", grants=("SYN_TOKEN",)), fg, registry=rg)
    C.check("autonomous + grants + verifier + verified prerequisites -> allowed", (r.grants, [c["name"] for c in gv.calls]), (("SYN_TOKEN",), ["SYN_TOKEN"]))
    fg = fresh()
    C.check("autonomous + grants, no verifier -> capability_unavailable before the probe", (code(lambda: go(AUTO, P.Request(backend="container", network_policy="none", grants=("SYN_TOKEN",)), fg,
                                                                                                         registry=Z.Registry()))[0], fg.seen("POST")), ("capability_unavailable", []))
    fg = fresh()
    C.check("a verifier + a failing closure check: the closure failure wins and the verifier is never asked", (code(lambda: go(AUTO, P.Request(backend="container", network_policy="none", grants=("SYN_TOKEN",)), fg,
                                                                                                               registry=rg, closure_check=lambda: False))[0], len(gv.calls)), ("closure_unverified", 1))
    fg = fresh()
    C.check("trusted-dev grants need the authorization record", code(lambda: go(TD, P.Request(backend="container", network_policy="none", grants=("SYN_TOKEN",)), fg, registry=Z.Registry()))[0],
            "grant_not_authorized")
    fg = fresh()
    r, _ = go(TD, P.Request(backend="container", network_policy="none", grants=("SYN_TOKEN",), authorization=WHO), fg, registry=Z.Registry())
    C.check("trusted-dev grants with a record -> allowed and the record is carried", r.authorization, WHO)

    print("# negotiate: controlled-egress (WF-008C plan §5)")
    order = []
    esnap = EG.snapshot(CAT, "anthropic", run_id="r1", attempt_id="a1", runtime_id="rt")

    def eresolve():
        order.append("resolve")
        return esnap

    def eselftest(snap_):
        order.append(("selftest", snap_.binding_digest))
        return True
    eargs = dict(run_id="r1", attempt_id="a1", egress_resolve=eresolve, egress_selftest=eselftest)
    ereq = P.Request(backend="container", network_policy="controlled-egress", egress_profile="anthropic", authorization=WHO)
    fe = fresh()
    r, _ = go(TD, ereq, fe, **eargs)
    C.check("trusted-dev container/controlled-egress negotiates: available, the snapshot carried", (r.status, r.network_policy, r.egress), ("available", "controlled-egress", esnap))
    C.check("  checks: continuity, pod self-test, egress authorization, egress self-test", [c for c in r.checks if c.startswith(("egress", "pod", "contin"))],
            ["continuity", "pod_selftest", "egress_authorization", "egress_selftest"])
    C.check("  resolve, then the self-test of THAT snapshot", order, ["resolve", ("selftest", esnap.binding_digest)])
    C.check("  egress_verified(neg) holds", P.egress_verified(r), True)
    C.check("  the guarantee column is controlled-egress's", r.guarantees["no_outbound_network"].startswith("P (partial: NOT no-outbound; enforced for the connection target only)"), True)
    C.check("  controlled-egress never reads as no-outbound (an 'E' prefix would tell a scheduler it is isolated)", r.guarantees["no_outbound_network"].startswith("E"), False)
    C.check("egress_verified of a non-egress negotiation is False", P.egress_verified(go(TD, P.Request(backend="container", network_policy="none"), fresh())[0]), False)
    C.check("egress_verified of a plain object is False", P.egress_verified(object()), False)
    for desc, req_, kw, want in (
            ("controlled-egress without a profile", P.Request(backend="container", network_policy="controlled-egress", authorization=WHO), eargs,
             ("network_policy_unsupported", "egress_profile_mismatch")),
            ("a profile under run-local", P.Request(backend="container", network_policy="run-local", egress_profile="anthropic"), {}, ("network_policy_unsupported", "egress_profile_mismatch")),
            ("the host backend", P.Request(backend="host", network_policy="controlled-egress", egress_profile="anthropic", trusted_host=True, authorization=WHO), eargs,
             ("network_policy_unsupported", None)),
            ("no resolver wired", ereq, dict(run_id="r1", attempt_id="a1", egress_selftest=eselftest), ("unverifiable", None)),
            ("no egress self-test wired", ereq, dict(run_id="r1", attempt_id="a1", egress_resolve=eresolve), ("unverifiable", None)),
            ("the trusted-dev record missing", P.Request(backend="container", network_policy="controlled-egress", egress_profile="anthropic"), eargs,
             ("egress_not_authorized", "authorization_missing")),
            ("a snapshot bound to another attempt", ereq, dict(eargs, egress_resolve=lambda: OTHER), ("egress_not_authorized", "binding_mismatch")),
            ("a self-test that answers False", ereq, dict(eargs, egress_selftest=lambda s_: False), ("network_policy_unsupported", "egress_unverified")),
            ("a self-test that answers a truthy non-True", ereq, dict(eargs, egress_selftest=lambda s_: 1), ("network_policy_unsupported", "egress_unverified")),
            ("a self-test that raises", ereq, dict(eargs, egress_selftest=lambda s_: 1 / 0), ("unverifiable", None))):
        fe = fresh()
        C.check("controlled-egress refused: %s -> %s" % (desc, want), code(lambda: go(TD, req_, fe, **kw)), want)
    fe = fresh()
    order.clear()
    C.check("a resolver refusal (unknown profile) stops before the self-test", (code(lambda: go(TD, ereq, fe, **dict(eargs, egress_resolve=lambda: EG.snapshot(
        CAT, "nope", run_id="r1", attempt_id="a1", runtime_id="rt")))), order), (("network_policy_unsupported", "egress_profile_unknown"), []))
    fe = fresh()
    order.clear()
    C.check("an authorization refusal stops before the self-test (nothing is built for an unauthorized policy)",
            (code(lambda: go(TD, P.Request(backend="container", network_policy="controlled-egress", egress_profile="anthropic"), fe, **eargs))[0], order),
            ("egress_not_authorized", ["resolve"]))
    fe = fresh()
    C.check("autonomous: no egress verifier -> egress_not_authorized (the autonomous rollout stays off)",
            code(lambda: go(AUTO, P.Request(backend="container", network_policy="controlled-egress", egress_profile="anthropic"), fe, registry=Z.Registry(), **eargs)),
            ("egress_not_authorized", "no_verifier"))
    areg = Z.Registry()
    areg.register_egress(Verifier(True))
    fe = fresh()
    r, _ = go(AUTO, P.Request(backend="container", network_policy="controlled-egress", egress_profile="anthropic"), fe, registry=areg, **eargs)
    C.check("autonomous with an egress verifier: enforced, every check", (r.status, [c for c in r.checks if c in ("closure", "selftest", "pod_selftest", "egress_authorization",
                                                                                                                "egress_selftest")]),
            ("enforced", ["closure", "selftest", "pod_selftest", "egress_authorization", "egress_selftest"]))
    fe = fresh()
    C.check("autonomous + grants: the egress verifier alone does not enable grants (no grant verifier)",
            code(lambda: go(AUTO, P.Request(backend="container", network_policy="controlled-egress", egress_profile="anthropic", grants=("SYN_TOKEN",)), fe, registry=areg, **eargs)),
            ("capability_unavailable", "no_verifier"))
    areg.register(Verifier(True))
    fe = fresh()
    r, _ = go(AUTO, P.Request(backend="container", network_policy="controlled-egress", egress_profile="anthropic", grants=("SYN_TOKEN",)), fe, registry=areg, **eargs)
    C.check("autonomous + grants + both verifiers + the verified snapshot -> grants allowed", r.grants, ("SYN_TOKEN",))
    fe = fresh()
    C.check("a failing egress self-test refuses before the grant gate is reached",
            code(lambda: go(AUTO, P.Request(backend="container", network_policy="controlled-egress", egress_profile="anthropic", grants=("SYN_TOKEN",)), fe, registry=areg,
                            **dict(eargs, egress_selftest=lambda s_: False))), ("network_policy_unsupported", "egress_unverified"))
    conn.close()

# ══ cleanup ═══════════════════════════════════════════════════════════════════════════════════════════════════
for f in ALL_FAKES:
    try:
        f.stop()
    except Exception:  # noqa: BLE001
        pass
T.cleanup(ROOT)
C.done()
