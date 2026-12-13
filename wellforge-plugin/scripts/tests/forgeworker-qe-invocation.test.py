#!/usr/bin/env python3
"""Trusted-invocation boundary of `reconcile` and `cancel`, and the autonomous profile that reprovisioning cannot downgrade
(WF-008 T17 fix round 1; security-report.md S-1, S-2; qe-report.md D1, D2; plan 5.1, 19.1, 19.4; AC-1.3, AC-1.4, AC-16.2, AC-16.3).

  D1  `reconcile` (also with --take-over-active-lease) and `cancel` run the same gate as the administrative commands (`node.gate`),
      in the library entry points, so the library and the CLI agree: euid 0 refused everywhere, the service uid on an autonomous node.
  D2  `node.provision(replace=True)` refuses to move an autonomous node to another profile or to change its service or operator uid.

The rig is the CLI suite's (fake daemon, store, runtime, node); `dispatch` is called by path, as there.
Run: WF_REQUIRE_STORE=1 .venv/bin/python wellforge-plugin/scripts/tests/forgeworker-qe-invocation.test.py
"""
import importlib.util
import io
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
T.exercise_deferred_autonomous()   # A19: this suite exercises autonomous nodes and the deferred macOS paths on any host; the default refusal is pinned by its A19 cases

if sqlite3.sqlite_version_info < (3, 51, 3):
    print("# SKIPPED: needs SQLite >= 3.51.3 (this: %s). This is not a verification." % sqlite3.sqlite_version)
    sys.exit(1 if os.environ.get("WF_REQUIRE_STORE") else 0)

os.environ["WF_RUN_LIB"] = "1"
_s = importlib.util.spec_from_file_location("forgeworker_run_rig", os.path.join(HERE, "forgeworker-run.test.py"))
RT = importlib.util.module_from_spec(_s)
_s.loader.exec_module(RT)

from forgerun import Store  # noqa: E402
from forgeworker import fence as F  # noqa: E402
from forgeworker import node as NODE  # noqa: E402
from forgeworker import run as RUN  # noqa: E402
from forgeworker.clock import FakeClock  # noqa: E402

Rig, Layers, Accts, Console, EUID, ROOT, uniq = RT.Rig, RT.Layers, RT.Accts, RT.Console, RT.EUID, RT.ROOT, RT.uniq
C = T.Checker("forgeworker-qe-invocation")

_spec = importlib.util.spec_from_file_location("forge_worker_cli_qe", os.path.join(T.SCRIPTS, "forge-worker.py"))
FWM = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(FWM)


def cli(argv, env):
    out = io.StringIO()
    rc = FWM.dispatch(argv, env=env, stdout=out)
    text = out.getvalue().strip()
    return rc, (json.loads(text) if text else None)


def env_for(rig=None, **kw):
    d = dict(allow_sticky=True, layers=Layers(), accounts=Accts(), console=Console(), euid=EUID, clock=FakeClock(), sleeper=lambda s: None,
             roles=F.ProcessRoles(), runtime_kw={})
    if rig is not None:
        d.update(store_open=lambda repo, rig=rig: Store.open(repo, clock=rig.world.clock), data_root_reader=lambda: rig.dr)
    d.update(kw)
    return RUN.Env(**d)


def code_of(rc, out):
    err = (out or {}).get("error") or {}
    return rc, (out or {}).get("ok"), err.get("code"), (err.get("detail") or {}).get("reason")


AUTO = dict(profile="autonomous_isolated", service_uid=EUID, operator_uid=EUID + 1, interpreter="/opt/wf/bin/python3", reader=Layers(),
            owners={0, EUID}, allow_sticky=True)


def make_autonomous(rig):
    os.unlink(os.path.join(rig.state, "node.json"))
    return NODE.provision(rig.state, **AUTO)


def lib_code(fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        return getattr(e, "code", type(e).__name__), (getattr(e, "detail", None) or {}).get("reason")
    return None, None


# ── D1: cancel ───────────────────────────────────────────────────────────────────────────────────────────────────────────
print("# D1a cancel runs the trusted-invocation check (plan 5.1): euid 0 and a non-service uid are refused, the service uid is not")
from forgeworker import fs as FS  # noqa: E402
rig = Rig()
make_autonomous(rig)
d = os.path.join(rig.runs, "run-qe", "att-0")
os.close(FS.open_dir_chain(d, create_missing=True, private_leaf=True, allow_sticky=True))
cancel_argv = ["cancel", "--state-dir", rig.state, "--runs-root", rig.runs, "--run", "run-qe", "--attempt", "att-0", "--by", "op", "--reason", "why"]
for who, euid, want in (("euid 0", 0, ("identity_mismatch", "euid_0")), ("another uid", EUID + 5, ("identity_mismatch", "not_service_uid"))):
    rc, out = cli(cancel_argv, env_for(euid=euid))
    C.check("cli cancel as %s: refused, no request written" % who, (code_of(rc, out)[:3:2], os.path.exists(os.path.join(d, "cancel"))), ((1, want[0]), False))
    C.check("  reason", (code_of(rc, out)[2:], rc), (want, 1))
    C.check("library cancel as %s: the same refusal" % who, lib_code(lambda: RUN.request_cancel(rig.state, rig.runs, "run-qe", "att-0", by="op", reason="why", env=env_for(euid=euid))), want)
C.check("  no request written by either", os.path.exists(os.path.join(d, "cancel")), False)
rc, out = cli(cancel_argv, env_for(euid=EUID))
C.check("cli cancel as the service uid: accepted, request recorded", (rc, (out or {}).get("ok"), os.path.exists(os.path.join(d, "cancel"))), (0, True, True))
rig.close()

print("# D1b cancel on a trusted-development node refuses euid 0 too (the check is the node's, whatever its profile)")
rig = Rig()
d = os.path.join(rig.runs, "run-qe", "att-0")
os.close(FS.open_dir_chain(d, create_missing=True, private_leaf=True, allow_sticky=True))
rc, out = cli(["cancel", "--state-dir", rig.state, "--runs-root", rig.runs, "--run", "run-qe", "--attempt", "att-0", "--by", "op", "--reason", "why"], env_for(euid=0))
C.check("euid 0: identity_mismatch/euid_0, nothing written", (code_of(rc, out), os.path.exists(os.path.join(d, "cancel"))), ((1, False, "identity_mismatch", "euid_0"), False))
rig.close()

# ── D1: reconcile ────────────────────────────────────────────────────────────────────────────────────────────────────────
print("# D1c reconcile (plain and --take-over-active-lease) runs the check before anything is read or sealed")
rig = Rig()
make_autonomous(rig)
base = ["reconcile", "--state-dir", rig.state, "--runs-root", rig.runs, "--repo", rig.repo, "--run", rig.k["run_id"], "--attempt", rig.k["attempt_id"],
        "--authorized-by", "admin"]
seal = os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"], "seal")
for extra in ([], ["--take-over-active-lease"]):
    tag = "takeover" if extra else "plain"
    for who, euid, want in (("euid 0", 0, ("identity_mismatch", "euid_0")), ("another uid", EUID + 5, ("identity_mismatch", "not_service_uid"))):
        rc, out = cli(base + ["--request-id", uniq("q")] + extra, env_for(rig, euid=euid))
        C.check("cli reconcile %s as %s: refused" % (tag, who), (code_of(rc, out)[0:1], code_of(rc, out)[2:]), ((1,), want))
        C.check("library reconcile %s as %s: the same refusal" % (tag, who), lib_code(lambda: RUN.reconcile(
            rig.state, rig.runs, rig.repo, rig.k["run_id"], rig.k["attempt_id"], authorized_by="admin", request_id=uniq("q"),
            take_over_active_lease=bool(extra), env=env_for(rig, euid=euid))), want)
    rc, out = cli(base + ["--request-id", uniq("q")] + extra, env_for(rig, euid=EUID))
    C.check("cli reconcile %s as the service uid: past the gate (not an identity refusal)" % tag, ((out or {}).get("error") or {}).get("code") != "identity_mismatch", True)
C.check("  no seal was written", os.path.exists(seal), False)
rig.close()

print("# D1d takeover is refused unless the gate passed against an existing node.json")
rig = Rig()
os.unlink(os.path.join(rig.state, "node.json"))
rc, out = cli(["reconcile", "--state-dir", rig.state, "--runs-root", rig.runs, "--repo", rig.repo, "--run", rig.k["run_id"], "--attempt", rig.k["attempt_id"],
               "--authorized-by", "admin", "--request-id", uniq("q"), "--take-over-active-lease"], env_for(rig))
C.check("no node.json: refused (exit 1, ok false)", (rc, (out or {}).get("ok")), (1, False))
rig.close()

# ── D2 ───────────────────────────────────────────────────────────────────────────────────────────────────────────────────
print("# D2 the service identity of an AUTONOMOUS node cannot reprovision it into another profile or identity (plan 19.4)")
rig = Rig()
make_autonomous(rig)
path = os.path.join(rig.state, "node.json")
before = open(path).read()
base_argv = ["node", "reprovision", "--state-dir", rig.state, "--authorized-by", "anything", "--interpreter", "/opt/wf/bin/python3"]
cases = (("profile -> trusted_development", ["--profile", "trusted_development", "--service-uid", str(EUID)], "capability_unavailable", "autonomous_profile_downgrade"),
         ("service uid changed", ["--profile", "autonomous_isolated", "--service-uid", str(EUID + 7), "--operator-uid", str(EUID + 1)], "identity_mismatch", "autonomous_identity_change"),
         ("operator uid changed", ["--profile", "autonomous_isolated", "--service-uid", str(EUID), "--operator-uid", str(EUID + 9)], "identity_mismatch", "autonomous_identity_change"))
for name, extra, code, reason in cases:
    rc, out = cli(base_argv + extra, env_for())
    C.check("cli: %s refused, %s/%s" % (name, code, reason), code_of(rc, out), (1, False, code, reason))
    C.check("  node.json unchanged", open(path).read() == before, True)
    kw = dict(AUTO, replace=True, authorized_by="x")
    kw.update(profile=extra[1], service_uid=int(extra[3]), operator_uid=int(extra[5]) if len(extra) > 5 else None)
    C.check("library provision(replace=True): the same refusal", lib_code(lambda: NODE.provision(rig.state, **kw)), (code, reason))
    C.check("  node.json unchanged", open(path).read() == before, True)
old = json.load(open(path))
rc, out = cli(base_argv + ["--profile", "autonomous_isolated", "--service-uid", str(EUID), "--operator-uid", str(EUID + 1)], env_for())
new = json.load(open(path))
C.check("same identity (profile, service uid, operator uid) reprovisions: ok, a new node uuid, the old one kept as history",
        (rc, (out or {}).get("ok"), new["node_uuid"] != old["node_uuid"], new["previous_node_uuids"][:1], new["profile"]), (0, True, True, [old["node_uuid"]], "autonomous_isolated"))
rig.close()

rig = Rig()                                             # a trusted-development node is provisioned onward as before (WF-008B upgrades it)
rc, out = cli(["node", "reprovision", "--state-dir", rig.state, "--authorized-by", "maintainer", "--profile", "autonomous_isolated", "--service-uid", str(EUID),
               "--operator-uid", str(EUID + 1), "--interpreter", "/opt/wf/bin/python3"], env_for())
C.check("a trusted-development node may be reprovisioned (to autonomous too): the rule binds an existing autonomous node only", (rc, (out or {}).get("ok")), (0, True))
rig.close()

for f in RT.FAKES:
    f.stop()
for p_ in RT.CHILDREN:
    if p_.poll() is None:
        p_.kill()
T.cleanup(ROOT)
C.done()
