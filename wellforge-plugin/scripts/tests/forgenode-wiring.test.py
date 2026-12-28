#!/usr/bin/env python3
"""The node's production wiring of the scheduler (WF-008C, decisions.md "Installed-node integration closure", G-A).

No Docker, no daemon, no network, no credential: an INSTALLED-LIKE layout in a private temporary root (the release's
`<rel>/wellforge/` with the real image definitions and the shipped Claude Code adapter, root-style `<etc>` files, the
service's owner-only state with protected image records, a real `node.json`) and the REAL `service.target_scheduler`, which
builds `forgenode.wiring` and hands it to the real `forgesched.autonomous.configure` and `serve`, which build the real
`forgesched.supervisor.Supervisor`. The supervisor is captured as it is built, the loop is stopped, and what reached it is
checked: the container execution config, the controlled-egress probe, the vault reader, the A1 reader and the adapters.

Covered: every capability injected from its source of truth; each missing or invalid piece refused alone with an actionable
diagnostic (status `capabilities`, service log, the action text); the synthetic acceptance adapter accepted on a node whose
deployment declares the synthetic acceptance profile and refused on a production node (at configuration load and at every
submit, by its readiness); the test double still refused; a removed credential refused `credential_unavailable` while
everything else is wired.

NEGATIVE CONTROLS (each fails against dda62c7, where `target_scheduler` injects nothing: `configure` was called without
`container`/`egress`/`credentials`/`authorizations`/`adapters`, `serve` took no `refused`, and `forgenode.wiring` and
`forgesched.acceptance` do not exist): the suite stops at the first import there (ModuleNotFoundError: forgenode.wiring);
with the import removed, every "reaches the supervisor" check fails (`sup.cfg.container` is None, `sup.adapters` is {},
`sup.credentials`/`sup.authorizations` are None, the status file has no `capabilities`). Each is marked "NEG" below.
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgenode-wiring.test.py
"""
import atexit
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import config as CF  # noqa: E402
from forgenode import images as IM  # noqa: E402
from forgenode import secrets as S  # noqa: E402
from forgenode import service as SV  # noqa: E402
from forgenode import wiring as WR  # noqa: E402
from forgenode.errors import NodeError  # noqa: E402
from forgenode.layout import Layout  # noqa: E402
from forgesched import acceptance as AC  # noqa: E402
from forgesched import autonomous as AU  # noqa: E402
from forgesched import config as FC  # noqa: E402
from forgesched import historyverify as HV  # noqa: E402
from forgesched import request as RQ  # noqa: E402
from forgesched import supervisor as SUP  # noqa: E402
from forgeworker import images as WI  # noqa: E402
from forgeworker import node as N  # noqa: E402

if sqlite3.sqlite_version_info < (3, 51, 3):
    sys.stderr.write("this suite needs a Python linking SQLite >= 3.51.3 (the store); this one: %s\n" % sqlite3.sqlite_version)
    sys.exit(2)
T.exercise_deferred_autonomous()
C = T.Checker("forgenode-wiring")
_wd = threading.Timer(600, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()
SCRIPTS = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(SCRIPTS))
ME, GID = os.geteuid(), os.getegid()
SLOT = "ANTHROPIC_API_KEY"
VAL = "wf-synthetic-" + os.urandom(16).hex()
TMPS = []
atexit.register(lambda: [T.cleanup(d) for d in TMPS])      # also after a failure


def sticky(path):
    while True:
        if os.stat(path).st_mode & 0o1000:
            return True
        if os.path.dirname(path) == path:
            return False
        path = os.path.dirname(path)


def pin_of(kind):
    return IM.definition_published(os.path.join(REPO, "adapters", kind, "definition.json"))


WORKER_PIN, HV_PIN = pin_of("worker-image-gate"), pin_of("history-verifier-image")
HARNESS_DEF = WI.load_definition(os.path.join(REPO, "adapters", "worker-image-claude", "definition.json"))
HARNESS_ID = "sha256:" + "4" * 64
HARNESS_PKG = WR.CLAUDE_MODULE.split(".")[0]          # the shipped harness runtime package (adapters/runtime/<pkg>)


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


class Accounts:
    def groups(self, uid):
        return [], []


class Console:
    def owners(self):
        return set()


SEAMS = {"accounts": Accounts(), "console": Console()}


class Status:
    """The service's status writer, as the target sees it (capabilities + write)."""

    def __init__(self):
        self.capabilities, self.phases = None, []

    def write(self, phase, code=None, reason=None):
        self.phases.append(phase)


class Installed:
    """An installed node in a private root: `Layout("linux", root=...)`, the deployment, the release, the state."""

    def __init__(self, *, profile=None, adapters=None, images=("worker", "history-verifier", "harness"), runtime=True,
                 slots=True):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="fnw-"))     # short: the gateway socket path is bounded
        TMPS.append(self.root)
        os.chmod(self.root, 0o700)
        self.sticky = sticky(self.root)
        self.lay = lay = Layout("linux", root=self.root)
        over = {"target": "scheduler", "ops": {"group": lay.ops_group, "gid": GID}}
        if not slots:
            over["credentials"] = []
        self.cfg = T.sample_config("linux", **over)
        if profile:
            self.cfg["execution_profile"] = profile
        for d in (lay.etc_dir, lay.authorizations_dir):
            os.makedirs(d, 0o755, exist_ok=True)
            os.chmod(d, 0o755)
        self.write_config()
        with open(lay.operators_config, "w") as f:
            json.dump({"operators": [{"uid": self.cfg["operator"]["uid"], "roles": ["operator", "approver"]}]}, f)
        os.chmod(lay.operators_config, 0o644)
        if adapters is not None:
            WR.install_adapters(lay, self.cfg, json.dumps({"schema": WR.SCHEMA, "adapters": adapters}).encode(), euid=0,
                                root_ids=(ME, os.stat(lay.etc_dir).st_gid))
        # the release: the real definitions, the shipped Claude Code adapter and its contract (bundle, track B)
        self.rr = rr = WR.release_root(lay, self.cfg)
        for kind in ("worker-image-gate", "history-verifier-image", "worker-image-claude", "egress-image"):
            os.makedirs(os.path.join(rr, kind))
            shutil.copy(os.path.join(REPO, "adapters", kind, "definition.json"), os.path.join(rr, kind, "definition.json"))
        shutil.copytree(os.path.join(REPO, WR.HARNESS_RUNTIME, HARNESS_PKG),
                        os.path.join(rr, WR.HARNESS_RUNTIME, HARNESS_PKG),
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(os.path.join(REPO, "adapters", "contract"), os.path.join(rr, "adapters", "contract"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        for d, _dirs, _files in os.walk(os.path.join(self.root, "opt")):
            os.chmod(d, 0o755)
        # the service's state: node.json (WF-008A, a registered runtime) and the protected image records
        os.makedirs(lay.state_dir, 0o700)
        for d in (lay.state_dir, os.path.dirname(lay.state_dir)):
            os.chmod(d, 0o700 if d == lay.state_dir else 0o755)
        os.makedirs(lay.ipc_dir)
        os.chmod(lay.ipc_dir, 0o2750)
        N.provision(lay.state_dir, profile="autonomous_isolated", service_uid=ME, operator_uid=ME + 1,
                    interpreter=sys.executable, reader=Layers(), owners={0, ME}, allow_sticky=self.sticky)
        self.node = N.load(lay.state_dir, allow_sticky=self.sticky)
        self.runtime_id = "rt-" + "a" * 16 if runtime else None
        for kind in images:
            self.record(kind)

    def write_config(self):
        with open(self.lay.node_config, "w") as f:
            json.dump(self.cfg, f)
        os.chmod(self.lay.node_config, 0o644)

    def record(self, kind, **over):
        defs = {"worker": "worker-image-gate", "history-verifier": "history-verifier-image"}
        if kind == "harness":
            image_id = HARNESS_ID
            rec = {"dockerfile_sha256": HARNESS_DEF.dockerfile_sha256, "base_image_digest": HARNESS_DEF.base_image_digest,
                   "packages": ["%s=1" % p.split("=", 1)[0] for p in HARNESS_DEF.packages],
                   "build_time": "2026-12-14T00:00:00Z", "builder_node_id": "forge-node:test",
                   WI.GATE_FIELD: WORKER_PIN[WI.GATE_FIELD], "image_id": image_id}
            rec.update(WI.harness_provenance(WI.harness_pin(HARNESS_DEF)))
        else:
            d = WI.load_definition(os.path.join(REPO, "adapters", defs[kind], "definition.json"))
            pin = pin_of(defs[kind])
            image_id = pin["image_id"]
            rec = {"dockerfile_sha256": d.dockerfile_sha256, "base_image_digest": d.base_image_digest,
                   "packages": ["%s=1" % p.split("=", 1)[0] for p in d.packages], "build_time": "2026-12-13T00:00:00Z",
                   "builder_node_id": "forge-node:test", WI.GATE_FIELD: pin[WI.GATE_FIELD], "image_id": image_id}
        rec.update(over)
        IM._write_record(self.lay.state_dir, image_id, rec, None, self.sticky)
        return image_id

    def vault(self, values=None, missing=()):
        values = {SLOT: VAL} if values is None else values
        return S.Vault(values, missing=missing)

    def ctx(self, vault=None, log=None):
        self.stop = threading.Event()
        self.status = Status()
        self.lines = []
        runtime = types.SimpleNamespace(runtime_id=self.runtime_id)
        return SV.NodeContext(node=self.node, vault=self.vault() if vault is None else vault, ipc_dir=self.lay.ipc_dir,
                              status=self.status, runtime=runtime, layout=self.lay, config=self.cfg, stop=self.stop,
                              verify_identity=lambda: None,
                              log=log or (lambda *a: self.lines.append(" ".join(str(x) for x in a))))

    def drive(self, vault=None, **kw):
        """The REAL target_scheduler -> wiring.build -> autonomous.configure -> autonomous.serve -> serve.run -> the REAL
        Supervisor, captured as it is built; the loop is stopped right after. -> (exit code, supervisor, problems)."""
        box = {}
        stop_holder = {}

        def factory(*a, **k):
            sup = SUP.Supervisor(*a, **k)
            box["sup"] = sup
            stop_holder["stop"].set()
            return sup

        real_offered = AU.offered_adapters

        def offered(cfg, refused=None):
            box["offered"] = real_offered(cfg, refused)
            return box["offered"]

        def serve(node, cfg, stop, *, verify_identity, refused=None):
            stop_holder["stop"] = stop
            box["cfg"], box["refused"] = cfg, refused
            AU.offered_adapters = offered
            try:
                return AU.serve(node, cfg, stop, verify_identity=verify_identity, refused=refused,
                                supervisor_factory=factory, session_kw=SEAMS)
            finally:
                AU.offered_adapters = real_offered

        c = self.ctx(vault=vault)
        rp = lambda p, **k: CF.read_protected(p, **dict(k, owners=(0, ME), allow_sticky=self.sticky))  # noqa: E731
        code = SV.target_scheduler(c, read_protected=rp, serve=serve, owners=(0, ME), state_owners=(0, ME),
                                   allow_sticky=self.sticky, **kw)
        return code, box


CLAUDE = {"kind": "claude-code", "model": "claude-haiku-5-5", "timeout_s": 900,
          "max_turns": {"native-execute": 4, "native-review": 2}, "max_output_tokens": 2048}
SYNTH = {"kind": "synthetic-acceptance", "deliverable": {"path": "hello.txt", "content": "hello\n"},
         "digest_probe": {"name": SLOT, "expected_sha256": "ab" * 32},
         "egress_probe": {"host": "example.org", "port": 443, "via": "proxy", "expect": "allowed"}}


def caps(n):
    return n.status.capabilities or {}


# ══ 1. a production node, every piece provisioned ═══════════════════════════════════════════════════════════════════
print("# 1. production node: the real target_scheduler wires every capability")
with T.autonomous_platforms("linux", "darwin"):
    n = Installed(adapters={"claude-code": CLAUDE, "synthetic-acceptance": SYNTH})
    code, box = n.drive()
sup = box.get("sup")
C.check("the service ends stopped (exit 0), the scheduler served", (code, sup is not None), (SV.EXIT_STOPPED, True))
cont = (sup.cfg.container if sup else None) or {}
# NEG: at dda62c7 configure() got no container: sup.cfg.container is None
C.check("NEG container: the registered runtime from the service's runtime", cont.get("runtime_id"), n.runtime_id)
C.check("NEG container: the worker image is the release's published worker (Id, definition, platform, repo digest)",
        cont.get("image"), {"image_id": WORKER_PIN["image_id"], "definition": os.path.join(n.rr, WR.WORKER_DEF),
                            "platform": ["linux", "arm64"], "repo_digest": WORKER_PIN["manifest_digest"]})
C.check("NEG container: the history verifier is the release's, and it is the scheduler's own pin",
        ((cont.get("history_verifier_image") or {}).get("image_id"), HV.require_published(HV.HISTORY_VERIFIER_IMAGE)["image_id"]),
        (HV_PIN["image_id"], HV_PIN["image_id"]))
C.check("NEG container: the node-derived harness image (the derivation record), on the release's definition",
        cont.get("harness_image"), {"image_id": HARNESS_ID, "definition": os.path.join(n.rr, WR.HARNESS_DEF),
                                    "platform": ["linux", "arm64"]})
C.true("no enforcement image without an installed catalogue (controlled egress is not ready)", "egress_image" not in cont)
# NEG: before the pre-CI rehearsal fix (2026-12-16) the container config had no data root, the controller opened the runtime
# without a data-root reader and every container attempt was refused `continuity_lost: data_root_unverifiable`
C.check("NEG container: the runtime's data-root path is the installed layout's (the one register-runtime recorded)",
        cont.get("data_root"), n.lay.runtime_data_root)
if sup is not None:
    C.check("NEG the supervisor's forgeworker wiring carries that data root to the controller and the verifier",
            (sup._worker_env().data_root, sup._worker_env().data_root_reader), (cont.get("data_root"), None))
if sup is not None:
    C.check("the supervisor's own harness admission accepts the wired harness image (record = pin, base = published worker)",
            sup._harness_image(cont)["image_id"], HARNESS_ID)
    # NEG: at dda62c7 sup.credentials is None and vault_environ returns {}
    req = types.SimpleNamespace(grants=("ANTHROPIC_API_KEY=env:%s" % SLOT,))
    C.check("NEG credentials: the vault reader reaches the supervisor (exactly the granted slot)",
            sup.vault_environ(req) == {SLOT: VAL}, True)
    C.check("credentials: a slot that is not granted is never read",
            sup.vault_environ(types.SimpleNamespace(grants=("X=env:OTHER_KEY",))), {})
    # NEG: at dda62c7 sup.authorizations is None (_a1_grants refuses authorization_reader_missing)
    C.check("NEG authorizations: the A1 reader over <etc>/attempt-authorizations reaches the supervisor",
            sup.authorizations(request_digest="sha256:" + "0" * 64, procedure="native-execute", attempt_seq=1), ([], []))
    eg = RQ.egress_capability(sup.cfg)
    C.check("NEG egress: the node's probe reaches the scheduler and answers unavailable, with the fix",
            (eg["available"], eg["reason"].startswith("not_configured"), "catalogue set" in eg["reason"]), (False, True, True))
    ads = sup.adapters
    C.check("NEG adapters: the declared names are offered", sorted(ads), ["claude-code", "synthetic-acceptance"])
    C.check("NEG adapters: claude is the WF-009 Claude Code adapter in its api-key-container mode",
            (type(ads.get("claude-code")).__name__, getattr(ads.get("claude-code"), "credential_mode", None)),
            ("ClaudeCodeExecutionAdapter", "api-key-container"))
    C.check("adapters: the D7 limits reach the adapter exactly as declared (max_turns per procedure, output cap)",
            (getattr(ads.get("claude-code"), "max_turns", None), getattr(ads.get("claude-code"), "max_output_tokens", None)),
            ({"native-execute": 4, "native-review": 2}, 2048))
    C.check("adapters: its contract module is the shipped one", getattr(sup.contracts.get("claude-code"), "__name__", None),
            WR.CLAUDE_CONTRACT)
    syn = ads.get("synthetic-acceptance")
    C.check("production node: the synthetic acceptance adapter is offered as a refusal, never built",
            type(syn).__name__, "RefusedAdapter")
    r = syn.readiness() if syn is not None else None
    C.check("production node: a submit naming it is refused harness_unavailable at readiness",
            (r.ready, r.code) if r else None, (False, "harness_unavailable"))
    C.true("production node: ... with the action that fixes it", r is not None and "--acceptance-profile synthetic" in r.action)
st = caps(n)
C.check("NEG status: the capability summary is written (every piece ok except controlled egress)",
        {k: v for k, v in st.items() if v != "ok"},
        {"controlled_network": "refused:not_configured", "adapters": "refused:adapter_refused"})
C.check("status: the profile is recorded", st.get("execution_profile"), "ok")
C.true("log: the refused synthetic adapter is logged with its action",
       any("capability adapters" in ln and "--acceptance-profile synthetic" in ln for ln in n.lines))
C.true("log: the controlled network piece names the catalogue command",
       any("capability controlled_network" in ln and "catalogue set" in ln for ln in n.lines))
C.true("log: no credential value is ever logged", not any(VAL in ln for ln in n.lines))
C.check("the configuration is still the autonomous one (session scheduler, container backend)",
        (sup.cfg.session, sup.cfg.backends) if sup else None, ("scheduler", ("container",)))

# ══ 2. the synthetic acceptance profile ═════════════════════════════════════════════════════════════════════════════
print("# 2. synthetic acceptance profile")
with T.autonomous_platforms("linux", "darwin"):
    n = Installed(profile=CF.SYNTHETIC_PROFILE, adapters={"synthetic-acceptance": SYNTH})
    code, box = n.drive()
sup = box.get("sup")
syn = sup.adapters.get("synthetic-acceptance") if sup else None
C.check("NEG synthetic node: the synthetic acceptance adapter is built (not a refusal, not the test double)",
        (type(syn).__name__, getattr(syn, "test_double", None)), ("SyntheticAcceptanceAdapter", False))
C.check("synthetic node: readiness ok while the deployment declares the profile", syn.readiness().ready if syn else None, True)
C.check("synthetic node: its settings are the root-declared ones",
        (syn.deliverable, syn.digest_probe, syn.egress_probe["host"]) if syn else None,
        (SYNTH["deliverable"], SYNTH["digest_probe"], "example.org"))
C.true("synthetic node: no harness image is needed (it runs on the published worker)",
       "harness_image" not in (caps(n)) and "harness_image" not in (sup.cfg.container or {}))
C.check("synthetic node: the status records the profile", caps(n).get("execution_profile"), "ok")
if syn is not None:
    ctx = AC.LaunchContext(run_id="r1", task_id="t1", attempt_seq=1, procedure="native-execute", objective="o")
    plan = syn.launch(ctx)
    C.check("synthetic node: the digest probe's name is a required credential (A1 then decides the grant)",
            plan.required_credential_names, (SLOT,))
    # the root-owned deployment changes to production: the next submit is refused, without a restart
    n.cfg.pop("execution_profile")
    n.write_config()
    r = syn.readiness()
    C.check("synthetic adapter after the deployment became production: readiness refused harness_unavailable",
            (r.ready, r.code), (False, "harness_unavailable"))
    C.true("... naming the profile it read and the fix", "production" in r.action and "--acceptance-profile" in r.action)
    os.chmod(n.lay.node_config, 0o666)
    r = syn.readiness()
    C.check("synthetic adapter: an unsafe deployment file is not the synthetic profile (refused)", r.ready, False)
    os.chmod(n.lay.node_config, 0o644)

# the profile is root's: a production deployment never builds the adapter, whatever the adapters file says
lay_cfg = T.sample_config("linux")
decls, refused = WR.declarations(Layout("linux", root="/nonexistent"), lay_cfg, {"synthetic-acceptance": dict(SYNTH)})
C.check("production deployment: no declaration for a synthetic entry, a refusal instead", (decls, sorted(refused)),
        ({}, ["synthetic-acceptance"]))
try:
    AC.SyntheticAcceptanceAdapter(profile="production")
    C.check("the adapter's constructor refuses a production profile", "built", "ValueError")
except ValueError:
    C.check("the adapter's constructor refuses a production profile", "ValueError", "ValueError")
C.raises("config: a production deployment with an unknown profile value is refused", "config_invalid",
         lambda: CF.validate(dict(T.sample_config("linux"), execution_profile="production")))
C.raises("config: any other profile value is refused", "config_invalid",
         lambda: CF.validate(dict(T.sample_config("linux"), execution_profile="anything")))
C.check("config: absent is production", CF.execution_profile(T.sample_config("linux")), "production")

# ══ 3. the test double stays refused ═══════════════════════════════════════════════════════════════════════════════
print("# 3. the test double")
with T.autonomous_platforms("linux", "darwin"):
    n = Installed(adapters=None)
e = C.raises("adapters set: the name fake is refused (test double)", "config_invalid",
             lambda: WR.install_adapters(n.lay, n.cfg, json.dumps({"schema": WR.SCHEMA, "adapters": {
                 "fake": CLAUDE}}).encode(), euid=0, root_ids=(ME, os.stat(n.lay.etc_dir).st_gid)))
C.check("  reason", e and e.detail.get("reason"), "test_double")
C.raises("adapters set: the kind fake is refused", "config_invalid",
         lambda: WR.parse_adapters(json.dumps({"schema": WR.SCHEMA, "adapters": {"x": {"kind": "fake"}}}).encode(), n.cfg))
C.raises("adapters set: a module path cannot be declared (the release fixes where code is)", "config_invalid",
         lambda: WR.parse_adapters(json.dumps({"schema": WR.SCHEMA, "adapters": {"claude-code": dict(
             CLAUDE, module="evil")}}).encode(), n.cfg))
e = C.raises("adapters set: a credential slot that is not declared is refused", "config_invalid",
             lambda: WR.parse_adapters(json.dumps({"schema": WR.SCHEMA, "adapters": {"claude-code": dict(
                 CLAUDE, credential_slot="OTHER_API_KEY")}}).encode(), n.cfg))
C.check("  reason", e and e.detail.get("reason"), "slot_undeclared")
# WF-008C D7 limits: required in the node's file (never defaulted) and bounded
for label, entry in (("without max_turns", {k: v for k, v in CLAUDE.items() if k != "max_turns"}),
                     ("without max_output_tokens", {k: v for k, v in CLAUDE.items() if k != "max_output_tokens"}),
                     ("max_turns missing the review", dict(CLAUDE, max_turns={"native-execute": 4})),
                     ("max_turns 0", dict(CLAUDE, max_turns={"native-execute": 0, "native-review": 2})),
                     ("max_turns a boolean", dict(CLAUDE, max_turns={"native-execute": True, "native-review": 2})),
                     ("max_output_tokens too large", dict(CLAUDE, max_output_tokens=64001))):
    C.raises("adapters set: a claude-code entry %s is refused" % label, "config_invalid",
             lambda entry=entry: WR.parse_adapters(json.dumps({"schema": WR.SCHEMA, "adapters": {"claude-code": entry}}).encode(), n.cfg))
# WF-008C track D: a request names its adapter from a closed list (forgesched.request.ADAPTERS), so the name IS the kind
for nm, entry in (("claude", CLAUDE), ("synthetic", SYNTH), ("claude-code", SYNTH), ("synthetic-acceptance", CLAUDE)):
    e = C.raises("adapters set: the name %s for kind %s is refused (a request could never select it as declared)"
                 % (nm, entry["kind"]), "config_invalid",
                 lambda nm=nm, entry=entry: WR.parse_adapters(json.dumps({"schema": WR.SCHEMA, "adapters": {
                     nm: entry}}).encode(), n.cfg))
    C.check("  reason name_not_kind, with the action", (e and e.detail.get("reason"), e and "adapters set" in e.action),
            ("name_not_kind", True))
C.check("every kind is a name a run request can carry (forgesched.request.ADAPTERS)",
        sorted(set(WR.KINDS) - set(RQ.ADAPTERS)), [])
C.check("hold_s: a synthetic hold is accepted and reaches the adapter's settings",
        WR.parse_adapters(json.dumps({"schema": WR.SCHEMA, "adapters": {"synthetic-acceptance": dict(
            SYNTH, hold_s=90)}}).encode(), n.cfg)["synthetic-acceptance"]["hold_s"], 90)
C.raises("hold_s: over an hour is refused", "config_invalid",
         lambda: WR.parse_adapters(json.dumps({"schema": WR.SCHEMA, "adapters": {"synthetic-acceptance": dict(
             SYNTH, hold_s=3601)}}).encode(), n.cfg))
C.raises("adapters set: only root writes the file", "not_root",
         lambda: WR.install_adapters(n.lay, n.cfg, b"{}", euid=ME if ME else 1))
# a test-double declaration that reaches forgesched anyway is refused there and offered as a refusal
fake_decl = {"import_dir": SCRIPTS, "module": "forgesched.acceptance", "class": "SyntheticAcceptanceAdapter",
             "contract_module": None, "settings": {"profile": "synthetic-acceptance"}, "grants": [], "test_double": True}
cfg = FC.autonomous(n.lay.state_dir, ipc_dir=n.lay.ipc_dir, ops_gid=GID, operators_raw=json.dumps(
    {"operators": [{"uid": n.cfg["operator"]["uid"], "roles": ["operator"]}]}).encode(), operators_file=n.lay.operators_config,
    node_state=n.lay.state_dir, service_uid=ME + 1000, adapters={"fake": fake_decl})
ads, contracts, problems = AU.offered_adapters(cfg)
C.check("forgesched: a test-double declaration is refused (harness_unavailable) and offered as a refusal",
        (type(ads["fake"]).__name__, problems["fake"]["code"]), ("RefusedAdapter", "harness_unavailable"))
C.check("forgesched: its readiness refuses at submit", ads["fake"].readiness().ready, False)

# ══ 4. each missing or invalid piece is refused alone, with its fix ═════════════════════════════════════════════════
print("# 4. fail-closed diagnostics")
with T.autonomous_platforms("linux", "darwin"):
    n = Installed(adapters=None, images=(), runtime=False)
    code, box = n.drive()
sup = box.get("sup")
st = caps(n)
C.check("nothing provisioned: the service still serves (exit 0), with no container execution",
        (code, sup.cfg.container if sup else "no supervisor"), (SV.EXIT_STOPPED, None))
C.check("nothing provisioned: the status names every refused piece with a closed reason",
        {k: st.get(k) for k in ("adapters", "worker", "history-verifier", "runtime", "container")},
        {"adapters": "refused:not_configured", "worker": "refused:image_missing",
         "history-verifier": "refused:image_missing", "runtime": "refused:not_registered",
         "container": "refused:worker_image_missing"})
for piece, fix in (("adapters", "forge-node adapters set"), ("worker", "forge-node image pull --kind worker"),
                   ("history-verifier", "forge-node image pull --kind history-verifier"),
                   ("runtime", "forge-node register-runtime")):
    C.true("nothing provisioned: the log line for %s names the fix (%s)" % (piece, fix),
           any(("capability %s " % piece) in ln and fix in ln for ln in n.lines))
C.check("nothing provisioned: no adapter is offered (never a default one)", sup.adapters if sup else None, {})
C.check("nothing provisioned: credentials and A1 are still wired (they refuse per attempt)",
        (callable(sup.credentials), callable(sup.authorizations)) if sup else None, (True, True))

with T.autonomous_platforms("linux", "darwin"):
    n = Installed(adapters={"claude-code": CLAUDE}, images=("worker", "history-verifier"))
    code, box = n.drive()
sup = box.get("sup")
cont = sup.cfg.container or {}
C.check("no derived harness image: the container is configured without it", ("image" in cont, "harness_image" in cont),
        (True, False))
C.check("no derived harness image: the piece is refused not_derived", caps(n).get("harness_image"), "refused:not_derived")
C.true("no derived harness image: the log names derive-harness",
       any("capability harness_image" in ln and "derive-harness --harness claude-code" in ln for ln in n.lines))
try:
    sup._harness_image(cont)
    C.check("no derived harness image: the supervisor refuses the api-key-container mode", "admitted", "harness_unavailable")
except Exception as e:  # noqa: BLE001
    C.check("no derived harness image: the supervisor refuses the api-key-container mode", getattr(e, "code", e),
            "harness_unavailable")

with T.autonomous_platforms("linux", "darwin"):
    n = Installed(adapters={"claude-code": CLAUDE}, images=("worker", "harness"))
    code, box = n.drive()
cont = box["sup"].cfg.container or {}
C.check("no history verifier record: the container lacks it, the rest stays", ("history_verifier_image" in cont,
                                                                                "harness_image" in cont), (False, True))
C.check("no history verifier record: refused image_missing", caps(n).get("history-verifier"), "refused:image_missing")

with T.autonomous_platforms("linux", "darwin"):
    n = Installed(adapters={"claude-code": CLAUDE}, images=("history-verifier", "harness"))
    n.record("worker", **{WI.GATE_FIELD: "f" * 64})
    code, box = n.drive()
C.check("a worker record whose gate runtime differs from the pin: refused, no container at all",
        (caps(n).get("worker"), box["sup"].cfg.container), ("refused:record_differs_from_pin", None))

with T.autonomous_platforms("linux", "darwin"):
    n = Installed(adapters={"claude-code": CLAUDE})
    n.record("harness", harness_version="9.9.9")
    code, box = n.drive()
C.check("a harness record that is not the definition's pin: never admitted", caps(n).get("harness_image"),
        "refused:not_derived")

with T.autonomous_platforms("linux", "darwin"):
    n = Installed(adapters={"claude-code": CLAUDE})
    os.unlink(os.path.join(n.rr, WR.HISTORY_DEF))
    code, box = n.drive()
C.check("a release without the history verifier definition: refused definition_missing",
        caps(n).get("history-verifier"), "refused:definition_missing")

with T.autonomous_platforms("linux", "darwin"):
    n = Installed(adapters={"claude-code": CLAUDE})
    shutil.rmtree(os.path.join(n.rr, WR.HARNESS_RUNTIME, HARNESS_PKG))
    for m in [m for m in sys.modules if m == HARNESS_PKG or m.startswith(HARNESS_PKG + ".")]:
        del sys.modules[m]
    sys.path[:] = [p for p in sys.path if not p.startswith(tuple(TMPS))]     # earlier releases of this suite: not this node
    code, box = n.drive()
ads = box["sup"].adapters
C.check("a release without the shipped Claude Code adapter: offered as a refusal (never a fallback)",
        type(ads.get("claude-code")).__name__, "RefusedAdapter")
C.true("... whose readiness names the import failure", "import" in ads["claude-code"].readiness().action)

with T.autonomous_platforms("linux", "darwin"):
    n = Installed(adapters={"claude-code": CLAUDE})
with open(n.lay.adapters_config, "w") as f:
    f.write("{not json")
code, box = n.drive()
C.check("an unreadable adapters file: refused adapters_invalid, nothing offered, the rest wired",
        (caps(n).get("adapters"), box["sup"].adapters, box["sup"].cfg.container is not None),
        ("refused:adapters_invalid", {}, True))
os.chmod(n.lay.adapters_config, 0o666)
code, box = n.drive()
C.true("a group/other-writable adapters file is never read", caps(n).get("adapters", "").startswith("refused:")
       and box["sup"].adapters == {})

# ══ 5. a removed credential: credential_unavailable for the attempts that need it, the rest works ═══════════════════
print("# 5. credential removal")
with T.autonomous_platforms("linux", "darwin"):
    n = Installed(adapters={"claude-code": CLAUDE})
    v = S.Vault.from_credentials_directory(None, names=[SLOT], missing_ok=True)
    code, box = n.drive(vault=v)
sup = box.get("sup")
C.check("removed credential: the service serves (exit 0) with the container and the adapter wired",
        (code, sup.cfg.container is not None, type(sup.adapters.get("claude-code")).__name__),
        (SV.EXIT_STOPPED, True, "ClaudeCodeExecutionAdapter"))
C.check("removed credential: the status names it credential_unavailable", caps(n).get("credentials"),
        "refused:credential_unavailable")
C.true("removed credential: the log names the slot and the fix, never a value",
       any("capability credentials" in ln and "credential set %s" % SLOT in ln for ln in n.lines))
C.check("removed credential: the vault reader yields nothing for it (the controller then refuses credential_unavailable)",
        sup.vault_environ(types.SimpleNamespace(grants=("ANTHROPIC_API_KEY=env:%s" % SLOT,))), {})

C.done()
