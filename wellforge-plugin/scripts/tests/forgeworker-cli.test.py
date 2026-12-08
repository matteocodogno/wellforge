#!/usr/bin/env python3
"""forgeworker CLI (WF-008 T13): `forge-worker.py` is the library, thinly (plan §5.1, §5.5; AC-1.4: "library and CLI expose the same operations";
AC-12.1: the whole path runs with no TTY and stdin /dev/null).

For each subcommand the CLI's output and exit code are compared with what the library call returns on an identical world: `check`, `doctor`, `cancel`,
`reconcile` (after a real controller crash), `controller` (the whole attempt body), `run` and `cleanup` (`run_attempt`); usage is exit 2 and never reads
anything; the CLI as a real process, with stdin /dev/null and no TERM, answers and exits for every case (a watchdog turns a hang into a failure); and no
source of T13 reads stdin, prompts or asks for a terminal. The rig (fake daemon, store, runtime, node, the real controller child) is the run suite's
(`forgeworker-run.test.py`, loaded without running its cases).

The CLI process under the first stage (`-I -S`, the protected installation) is the closure suite's: here `dispatch` is called by path, because the
interpreter of a development host may legitimately fail the first stage.
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgeworker-cli.test.py   (WF_REQUIRE_STORE=1 in CI)
"""
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402

if sqlite3.sqlite_version_info < (3, 51, 3):
    if os.environ.get("WF_REQUIRE_STORE"):
        print("  FAIL: this suite needs SQLite >= 3.51.3 (this: %s) and WF_REQUIRE_STORE is set" % sqlite3.sqlite_version)
        sys.exit(1)
    print("# SKIPPED: needs SQLite >= 3.51.3 (this: %s); CI sets WF_REQUIRE_STORE=1 so it cannot be skipped there. This is not a verification." % sqlite3.sqlite_version)
    sys.exit(0)

if len(sys.argv) > 2 and sys.argv[1] == "--cli":
    # the CLI as a process: stdin /dev/null, no TERM; `dispatch` of forge-worker.py by path
    spec_ = importlib.util.spec_from_file_location("forge_worker_cli", os.path.join(T.SCRIPTS, "forge-worker.py"))
    FW = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(FW)
    sys.path.insert(0, T.SCRIPTS)
    sys.exit(FW.dispatch(json.loads(sys.argv[2])))

os.environ["WF_RUN_LIB"] = "1"
_s = importlib.util.spec_from_file_location("forgeworker_run_rig", os.path.join(HERE, "forgeworker-run.test.py"))
RT = importlib.util.module_from_spec(_s)
_s.loader.exec_module(RT)

from forgerun import Store  # noqa: E402
from forgerun import obligations as OB  # noqa: E402
from forgeworker import fence as F  # noqa: E402
from forgeworker import images as IM  # noqa: E402
from forgeworker import inspector as INS  # noqa: E402
from forgeworker import run as RUN  # noqa: E402
from forgeworker.clock import FakeClock  # noqa: E402

C = T.Checker("forgeworker-cli")
_wd = threading.Timer(1200, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()
Rig, Layers, Accts, Console, EUID, ROOT, uniq = RT.Rig, RT.Layers, RT.Accts, RT.Console, RT.EUID, RT.ROOT, RT.uniq


ONLY = tuple(x for x in os.environ.get("WF_ONLY", "").split(",") if x)      # debugging aid: run the cases whose number starts with one of these


def case(name):
    def deco(fn):
        if ONLY and not name.startswith(ONLY):
            return fn
        print("# %s" % name)
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            C.failed += 1
            print("  FAIL: %s raised %s: %s" % (name, type(e).__name__, e))
            if os.environ.get("WF_TRACE"):
                traceback.print_exc()
        return fn
    return deco


_spec = importlib.util.spec_from_file_location("forge_worker_cli_t", os.path.join(T.SCRIPTS, "forge-worker.py"))
FWM = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(FWM)


def cli(argv, env=None):
    out = io.StringIO()
    rc = FWM.dispatch(argv, env=env, stdout=out)
    text = out.getvalue().strip()
    return rc, (json.loads(text) if text else None)


def norm(o, drop=()):
    return json.loads(json.dumps(o, sort_keys=True, default=str)) if not drop else {k: v for k, v in json.loads(json.dumps(o, default=str)).items() if k not in drop}


@case("F1 check and doctor: the CLI prints the library's report and exits 0 iff ok (1 otherwise)")
def _():
    from forgeworker import doctor
    rc, out = cli(["check"])
    C.check("check", (rc, out), (0, {"ok": True, "stage": "first"}))
    rig = Rig()
    rc, out = cli(["doctor", "--state-dir", rig.state, "--runs-root", rig.runs])
    lib = doctor.run(rig.state, runs_root=rig.runs)
    C.check("doctor: same report as doctor.run", (out["ok"], [(c["name"], c["ok"]) for c in out["checks"]]), (lib["ok"], [(c["name"], c["ok"]) for c in lib["checks"]]))
    C.check("doctor: exit code is 0 iff ok", rc, 0 if lib["ok"] else 1)
    rig.close()


@case("F2 cancel: the CLI records exactly what request_cancel records, prints it, exits 0; a missing attempt is a refusal (exit 1), not a creation")
def _():
    rig = Rig()
    dirs = []
    for i in range(2):
        d = os.path.join(rig.runs, "run-f2", "att-%d" % i)
        os.close(__import__("forgeworker.fs", fromlist=["x"]).open_dir_chain(d, create_missing=True, private_leaf=True, allow_sticky=True))
        dirs.append(d)
    lib = RUN.request_cancel(rig.runs, "run-f2", "att-0", by="op", reason="why", env=RUN.Env(allow_sticky=True))
    rc, out = cli(["cancel", "--runs-root", rig.runs, "--run", "run-f2", "--attempt", "att-1", "--by", "op", "--reason", "why"], env=RUN.Env(allow_sticky=True))
    strip = lambda d: dict({k: v for k, v in d.items() if k != "request"}, request={k: v for k, v in d["request"].items() if k != "at"})    # noqa: E731
    C.check("same state, same request, first, controller_alive", strip(out), dict(strip(norm(lib)), ok=True))
    C.check("exit 0", rc, 0)
    rc, out = cli(["cancel", "--runs-root", rig.runs, "--run", "run-f2", "--attempt", "no-such", "--by", "op", "--reason", "why"], env=RUN.Env(allow_sticky=True))
    C.check("a missing attempt: exit 1, fs_unsafe_path, nothing created", (rc, out["ok"], out["error"]["code"], os.path.exists(os.path.join(rig.runs, "run-f2", "no-such"))), (1, False, "fs_unsafe_path", False))
    rig.close()


@case("F3 reconcile: the CLI runs the library's reconcile_attempt (same report, code 0 iff complete) - after a real controller crash, on two identical worlds")
def _():
    reports = []
    for via in ("library", "cli"):
        rig = Rig()
        rig.fake.worker_code = 0
        rc, _res = rig.run_child(rig.request(), crash_at="after_provision")
        rig.world.clock.advance(100000)
        OB._unregister_for_tests()
        env = RUN.Env(allow_sticky=True, layers=Layers(), clock=FakeClock(), sleeper=lambda s: None, data_root_reader=lambda: rig.dr,
                      store_open=lambda repo: Store.open(repo, clock=rig.world.clock), roles=F.ProcessRoles(), runtime_kw={})
        argv = ["reconcile", "--state-dir", rig.state, "--runs-root", rig.runs, "--repo", rig.repo, "--run", rig.k["run_id"], "--attempt", rig.k["attempt_id"],
                "--authorized-by", "admin", "--request-id", uniq("rid")]
        if via == "cli":
            rc, out = cli(argv, env=env)
        else:
            out = RUN.reconcile(rig.state, rig.runs, rig.repo, rig.k["run_id"], rig.k["attempt_id"], authorized_by="admin", request_id=uniq("rid"), env=env)
            rc = 0 if out["complete"] else 1
        reports.append((rc, out["complete"], sorted((o["kind"], o["role"] if "role" in o else o["name"].split("-")[1], o["state"]) for o in out["obligations"]), rig.empty()))
        rig.close()
    C.check("the same outcome through both (complete, exit 0, every obligation released, nothing left)", reports[0], reports[1])
    C.check("  and it converged", (reports[0][0], reports[0][1], reports[0][3]), (0, True, {}))


@case("F4 the controller subcommand and the library body agree; `run`/`cleanup` are run_attempt: the same result and code through both")
def _():
    outs = []
    for via in ("library", "cli"):
        rig = Rig()
        rig.fake.worker_code = 0
        OB._unregister_for_tests()
        ins = INS.install()
        env = RUN.Env(allow_sticky=True, layers=Layers(), accounts=Accts(), console=Console(), euid=EUID, data_root_reader=lambda rig=rig: rig.dr, roles=F.ProcessRoles(),
                      store_open=lambda repo, rig=rig: Store.open(repo, clock=rig.world.clock), harden=False, own_group=False, inspector=ins, slice_s=0.2, runtime_kw={},
                      image_verify=lambda client, req, rig=rig: IM.VerifiedImage(image_id=rig.image, user="10001:10001", volumes=(), provenance={}), closure_check=lambda: True)
        req = rig.request()
        if via == "library":
            res = RUN.controller_main(req, env)
            rc = 0 if res["ok"] else 1
        else:
            rf, resf = os.path.join(rig.dir, "req.json"), os.path.join(rig.dir, "res.json")
            with open(rf, "w") as f:
                json.dump(req.to_data(), f)
            rc, res = cli(["controller", "--request", rf, "--result", resf], env=env)
            C.check("the result file the controller wrote is the one it printed", json.load(open(resf)), norm(res))
        outs.append((rc, res["ok"], res["status"], [r["state"] for r in rig.obligations() if True][:1], rig.empty()))
        rig.close()
    C.check("same code and outcome", outs[0], outs[1])
    C.check("  completed, clean", (outs[0][0], outs[0][2], outs[0][4]), (0, "completed", {}))
    # run / cleanup: both are `run_attempt`; the process they start is the real forge-worker.py under the real first stage (whichever way it answers on
    # this host - a closure refusal, a node refusal, a result - the CLI prints exactly what the library returned)
    rig = Rig()
    rf = os.path.join(rig.dir, "req.json")
    with open(rf, "w") as f:
        json.dump(rig.request().to_data(), f)
    for sub in ("run", "cleanup"):
        lib = RUN.run_attempt(rig.request(), mode=sub, timeout=120, env=RUN.Env(allow_sticky=True))
        rc, out = cli([sub, "--request", rf, "--timeout", "120"], env=RUN.Env(allow_sticky=True))
        C.check("%s: the CLI prints what run_attempt returned (status, ok, error code), exit %s" % (sub, "0 iff ok"), (rc, out["ok"], out["status"], (out.get("error") or {}).get("code")),
                (0 if lib["ok"] else 1, lib["ok"], lib["status"], (lib.get("error") or {}).get("code")))
    rig.close()


@case("F5 usage and refusals: usage is exit 2 with nothing on stdout; an unreadable request is usage; a library refusal is a JSON result and exit 1")
def _():
    for argv in ([], ["bogus"], ["doctor"], ["run"], ["cancel", "--run", "r"], ["reconcile", "--state-dir", "/x"]):
        err = io.StringIO()
        old = sys.stderr
        sys.stderr = err
        try:
            try:
                rc = FWM.dispatch(argv, stdout=io.StringIO())
            except SystemExit as e:
                rc = e.code
        finally:
            sys.stderr = old
        C.check("usage %r: exit 2" % (argv,), rc, 2)
    err = io.StringIO()
    old = sys.stderr
    sys.stderr = err
    try:
        rc1 = FWM.dispatch(["run", "--request", os.path.join(ROOT, "no-such.json")], stdout=io.StringIO())
        bad = os.path.join(ROOT, "bad.json")
        open(bad, "w").write("{not json")
        rc2 = FWM.dispatch(["run", "--request", bad], stdout=io.StringIO())
    finally:
        sys.stderr = old
    C.check("a missing request file and a malformed one are usage (2)", (rc1, rc2), (2, 2))
    rc, out = cli(["reconcile", "--state-dir", os.path.join(ROOT, "no-state"), "--runs-root", ROOT, "--repo", ROOT, "--run", "r", "--attempt", "a", "--authorized-by", "x", "--request-id", "q"])
    C.check("reconcile on a node that does not exist: a JSON refusal, exit 1", (rc, out["ok"], out["error"]["code"]), (1, False, "fs_unsafe_path"))


@case("F6 non-interactive: the CLI as a real process with stdin /dev/null, no TERM and no terminal answers and exits - it never prompts or waits (AC-12.1)")
def _():
    env = {"PATH": "/usr/bin:/bin"}
    cases = [(["check"], 0), (["bogus"], 2), (["run", "--request", os.path.join(ROOT, "nope.json")], 2),
             (["cancel", "--runs-root", ROOT, "--run", "r", "--attempt", "a", "--by", "x", "--reason", "y"], 1),
             (["reconcile", "--state-dir", os.path.join(ROOT, "no-state"), "--runs-root", ROOT, "--repo", ROOT, "--run", "r", "--attempt", "a", "--authorized-by", "x", "--request-id", "q"], 1)]
    for argv, want in cases:
        try:
            p = subprocess.run([sys.executable, os.path.abspath(__file__), "--cli", json.dumps(argv)], stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, timeout=60)
            got = (p.returncode, "?" in p.stdout[-3:] or "Password" in p.stdout + p.stderr or "[y/N]" in p.stdout + p.stderr)
        except subprocess.TimeoutExpired:
            got = ("hung", None)
        C.check("%s -> exit %d, no prompt" % (argv[0], want), got, (want, False))
    srcs = {n: open(os.path.join(T.SCRIPTS, n)).read() for n in ("forge-worker.py", "forgeworker/run.py", "forgeworker/cancel.py", "forgeworker/cleanup.py")}
    bad = {n: [w for w in ("input(", "getpass", "sys.stdin", "isatty", "readline(") if w in t] for n, t in srcs.items()}
    C.check("no source of T13 reads stdin, prompts or asks for a terminal", {n: v for n, v in bad.items() if v}, {})


@case("F7 reconcile --take-over-active-lease: refused by default while the lease is active (nothing sealed), allowed only with the explicit flag and an authorizer, recorded")
def _():
    rig = Rig()
    rig.fake.worker_code = 0
    rc, _res = rig.run_child(rig.request(), crash_at="after_provision")
    OB._unregister_for_tests()
    env = RUN.Env(allow_sticky=True, layers=Layers(), clock=FakeClock(), sleeper=lambda s: None, data_root_reader=lambda: rig.dr,
                  store_open=lambda repo: Store.open(repo, clock=rig.world.clock), roles=F.ProcessRoles(), runtime_kw={})
    base = ["reconcile", "--state-dir", rig.state, "--runs-root", rig.runs, "--repo", rig.repo, "--run", rig.k["run_id"], "--attempt", rig.k["attempt_id"]]
    rc, out = cli(base + ["--authorized-by", "admin", "--request-id", uniq("a")], env=env)
    C.check("default: refused, the lease is active, exit 1", (rc, out["ok"], out["error"]["code"], out["error"]["detail"]["reason"]), (1, False, "capability_unavailable", "lease_active"))
    C.check("nothing was sealed and nothing removed", (os.path.exists(os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"], "seal")), rig.empty() != {}), (False, True))
    rc2, old_err = None, sys.stderr
    sys.stderr = io.StringIO()
    try:
        FWM.dispatch(base + ["--take-over-active-lease", "--request-id", "q"], stdout=io.StringIO())
    except SystemExit as e:
        rc2 = e.code
    finally:
        sys.stderr = old_err
    C.check("the flag without an authorizer is usage (exit 2): the override needs an identity", rc2, 2)
    rc, out = cli(base + ["--authorized-by", "admin", "--request-id", uniq("b"), "--take-over-active-lease"], env=env)
    C.check("(the takeover's own answer)", (rc, out.get("error")), (0, None))
    seal = json.load(open(os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"], "seal")))
    C.check("explicit takeover: sealed by the named authorizer, reconciled, nothing leaks; never a reassignment (the lease is untouched)",
            (rc, out["ok"], seal.get("sealed_by"), rig.empty(), rig.blocking()), (0, True, "admin", {}, []))
    rig.close()


for f in RT.FAKES:
    f.stop()
for p_ in RT.CHILDREN:
    if p_.poll() is None:
        p_.kill()
T.cleanup(ROOT)
C.done()
