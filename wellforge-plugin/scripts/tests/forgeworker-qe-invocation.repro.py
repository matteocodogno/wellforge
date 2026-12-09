#!/usr/bin/env python3
"""QE reproduction tests for the final security review's two medium findings (WF-008 T17; security-report.md S-1, S-2).

This is a reproduction, deliberately NOT named *.test.py: check-all.sh globs forgeworker-*.test.py and check-docs-drift requires every
*.test.py to be run by ci.yml, so a committed red test would turn both red. When the findings are fixed, rename it to
forgeworker-qe-invocation.test.py and add a ci.yml step next to forgeworker-cli. These assert the plan's stated behavior (plan 5.1: "the library and CLI refuse euid 0, and on
autonomous nodes refuse unless euid == the configured service uid"; AC-16.3; ADR autonomous-capability-gate: nothing downgrades the gate)
and are RED on the candidate (1 passed, 5 failed at 28ee3b4) until a dev agent fixes the two findings.

  S-1  `reconcile` (incl. --take-over-active-lease) and `cancel` never run the trusted-invocation check: euid 0 is accepted.
  S-2  `node reprovision` run as the service identity of an AUTONOMOUS node may downgrade the node to trusted_development.

The rig is the CLI suite's (fake daemon, store, runtime, node); `dispatch` is called by path, as there.
Run: WF_REQUIRE_STORE=1 .venv/bin/python wellforge-plugin/scripts/tests/forgeworker-qe-invocation.repro.py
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


# ── S-1 ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────
print("# S-1a cancel as euid 0 is refused by the trusted-invocation check (plan 5.1), like every other entry point")
rig = Rig()
d = os.path.join(rig.runs, "run-qe", "att-0")
from forgeworker import fs as FS  # noqa: E402
os.close(FS.open_dir_chain(d, create_missing=True, private_leaf=True, allow_sticky=True))
rc, out = cli(["cancel", "--runs-root", rig.runs, "--run", "run-qe", "--attempt", "att-0", "--by", "op", "--reason", "why"], env_for(euid=0))
C.check("S-1a euid 0: identity_mismatch/euid_0 and no cancel request written", (code_of(rc, out)[2:], os.path.exists(os.path.join(d, "cancel"))), (("identity_mismatch", "euid_0"), False))
rig.close()

print("# S-1b reconcile as euid 0 (also with --take-over-active-lease) is refused before anything is read or sealed")
rig = Rig()
base = ["reconcile", "--state-dir", rig.state, "--runs-root", rig.runs, "--repo", rig.repo, "--run", rig.k["run_id"], "--attempt", rig.k["attempt_id"],
        "--authorized-by", "admin"]
for extra in ([], ["--take-over-active-lease"]):
    rc, out = cli(base + ["--request-id", uniq("q")] + extra, env_for(rig, euid=0))
    C.check("S-1b euid 0 %s: identity_mismatch/euid_0" % (extra or "plain"), code_of(rc, out), (1, False, "identity_mismatch", "euid_0"))
C.check("  and no seal was written", os.path.exists(os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"], "seal")), False)
rig.close()

# ── S-2 ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────
print("# S-2 the service identity of an AUTONOMOUS node cannot reprovision it down to trusted_development")
rig = Rig()
os.unlink(os.path.join(rig.state, "node.json"))
NODE.provision(rig.state, profile="autonomous_isolated", service_uid=EUID, operator_uid=EUID + 1, interpreter="/opt/wf/bin/python3", reader=Layers(),
               owners={0, EUID}, allow_sticky=True)
before = json.load(open(os.path.join(rig.state, "node.json")))
rc, out = cli(["node", "reprovision", "--state-dir", rig.state, "--authorized-by", "anything", "--profile", "trusted_development", "--service-uid", str(EUID),
               "--interpreter", "/opt/wf/bin/python3"], env_for())
after = json.load(open(os.path.join(rig.state, "node.json")))
C.check("S-2 refused (exit 1, ok false) and node.json still autonomous_isolated", (rc, (out or {}).get("ok"), after["profile"]), (1, False, "autonomous_isolated"))
C.check("  node uuid unchanged (nothing reprovisioned)", after["node_uuid"], before["node_uuid"])
rig.close()

for f in RT.FAKES:
    f.stop()
for p_ in RT.CHILDREN:
    if p_.poll() is None:
        p_.kill()
T.cleanup(ROOT)
C.done()
