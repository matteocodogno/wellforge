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
    lib = RUN.request_cancel(rig.state, rig.runs, "run-f2", "att-0", by="op", reason="why", env=RUN.Env(allow_sticky=True))
    rc, out = cli(["cancel", "--state-dir", rig.state, "--runs-root", rig.runs, "--run", "run-f2", "--attempt", "att-1", "--by", "op", "--reason", "why"], env=RUN.Env(allow_sticky=True))
    strip = lambda d: dict({k: v for k, v in d.items() if k != "request"}, request={k: v for k, v in d["request"].items() if k != "at"})    # noqa: E731
    C.check("same state, same request, first, controller_alive", strip(out), dict(strip(norm(lib)), ok=True))
    C.check("exit 0", rc, 0)
    rc, out = cli(["cancel", "--state-dir", rig.state, "--runs-root", rig.runs, "--run", "run-f2", "--attempt", "no-such", "--by", "op", "--reason", "why"], env=RUN.Env(allow_sticky=True))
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
             (["cancel", "--state-dir", os.path.join(ROOT, "no-state"), "--runs-root", ROOT, "--run", "r", "--attempt", "a", "--by", "x", "--reason", "y"], 1),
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


def usage(argv):
    """The exit code of a command line that does not parse (and what it printed on stdout)."""
    old, out = sys.stderr, io.StringIO()
    sys.stderr = io.StringIO()
    try:
        try:
            rc = FWM.dispatch(argv, stdout=out)
        except SystemExit as e:
            rc = e.code
    finally:
        sys.stderr = old
    return rc, out.getvalue()


def aenv(rig=None, **kw):
    """The wiring the administrative commands get in these cases (a library caller's, never the command line's)."""
    d = dict(allow_sticky=True, layers=Layers(), accounts=Accts(), console=Console(), euid=EUID, clock=FakeClock(), sleeper=lambda s: None, runtime_kw={})
    if rig is not None:
        d.update(store_open=lambda repo, rig=rig: Store.open(repo, clock=rig.world.clock))
    d.update(kw)
    return RUN.Env(**d)


def lib_refusal(fn):
    try:
        fn()
    except WorkerError as e:
        return e.code, e.detail.get("reason")
    return None, None


def cli_refusal(rc, out):
    return (rc, out["ok"], out["error"]["code"], (out["error"]["detail"] or {}).get("reason"))


from forgeworker.errors import WorkerError  # noqa: E402
from forgeworker import node as NODE  # noqa: E402
from forgeworker import runtime as RTM  # noqa: E402


def fresh_state():
    st = os.path.join(ROOT, uniq("st"))
    os.makedirs(st, mode=0o700)
    return st


def fresh_fake(did=None):
    f = RT.EFake(os.path.join(RT.SOCKDIR, uniq("s")), daemon_id=did or uniq("daemon-"))
    f.start()
    RT.FAKES.append(f)
    return f, f.add_image()


def reg_view(rec):
    return {k: rec[k] for k in ("state", "daemon_id", "peers", "trusted_group", "canary_image", "runtime_id") if k in rec}


@case("F8 runtime register: the CLI is Runtime.register (same record, same refusals); the allowlist, trusted group and data root are arguments; usage and euid 0 are refused")
def _():
    dr = os.path.join(ROOT, uniq("dr"))
    os.makedirs(dr, mode=0o700)
    seen = []
    for via in ("library", "cli"):
        st = fresh_state()
        fake, img = fresh_fake("daemon-f8")
        if via == "library":
            rt = RTM.Runtime.register(st, "rt-f8", fake.path, canary_image=img, authorized_by="admin", clock=FakeClock(), sleeper=lambda s: None, allow_sticky=True,
                                      data_root_reader=NODE.identity_reader(dr), trusted_peers=[{"uid": EUID, "exe": None}], trusted_group={"gid": 4242, "uids": [0, EUID]})
            rec, rc = rt.record, 0
            rt.close()
        else:
            rc, out = cli(["runtime", "register", "rt-f8", "--state-dir", st, "--socket", fake.path, "--canary-image", img, "--authorized-by", "admin",
                           "--trusted-peer", str(EUID), "--trusted-group", "4242:0,%d" % EUID, "--data-root", dr], env=aenv())
            rec = out["runtime"]
            C.check("ok true", out["ok"], True)
        seen.append((rc, reg_view(rec), sorted(os.listdir(os.path.join(st, "runtimes", "rt-f8")))))
        fake_ref = (fake, img, st)
    C.check("the CLI registered exactly what the library registers (record, ledger files)", seen[1], seen[0])
    C.check("  the trusted group went into the runtime's EndpointPolicy record (plan 19.2)", seen[1][1]["trusted_group"], {"gid": 4242, "uids": [0, EUID]})
    fake, img, st = fake_ref
    rc, out = cli(["runtime", "register", "rt-f8", "--state-dir", st, "--socket", fake.path, "--canary-image", img, "--authorized-by", "admin", "--trusted-peer", str(EUID),
                   "--data-root", dr], env=aenv())
    C.check("the same runtime id again: the library's refusal (ownership_mismatch), exit 1", cli_refusal(rc, out)[:3], (1, False, "ownership_mismatch"))
    st2 = fresh_state()
    rc, out = cli(["runtime", "register", "rt-x", "--state-dir", st2, "--socket", fake.path, "--canary-image", img, "--authorized-by", "admin", "--data-root", dr], env=aenv())
    C.check("no trusted peer: the library's refusal, never skipped", cli_refusal(rc, out), (1, False, "unverifiable", "no_trusted_peers"))
    rc, out = cli(["runtime", "register", "rt-x", "--state-dir", st2, "--socket", fake.path, "--canary-image", img, "--authorized-by", "admin", "--trusted-peer", str(EUID)], env=aenv())
    C.check("no data-root evidence: the library's refusal", cli_refusal(rc, out), (1, False, "unverifiable", "no_data_root_reader"))
    rc, out = cli(["runtime", "register", "rt-x", "--state-dir", st2, "--socket", fake.path, "--canary-image", img, "--authorized-by", "admin", "--trusted-peer", str(EUID),
                   "--data-root", dr], env=aenv(euid=0))
    C.check("euid 0: identity_mismatch (the trusted-invocation check), nothing registered", (cli_refusal(rc, out), os.path.exists(os.path.join(st2, "runtimes"))),
            ((1, False, "identity_mismatch", "euid_0"), False))
    base = ["runtime", "register", "rt-x", "--state-dir", st2, "--socket", fake.path, "--canary-image", img, "--authorized-by", "admin"]
    for label, argv in (("no socket", ["runtime", "register", "rt-x", "--state-dir", st2, "--canary-image", img, "--authorized-by", "admin"]),
                        ("a peer that is not a uid", base + ["--trusted-peer", "root"]), ("a relative peer exe", base + ["--trusted-peer", "5:bin/x"]),
                        ("a malformed group", base + ["--trusted-group", "7"]), ("no verb", ["runtime"]), ("no authority", base[:-2])):
        C.check("usage: %s -> exit 2, nothing on stdout" % label, usage(argv), (2, ""))
    rc, out = cli(base + ["--trusted-peer", str(EUID), "--data-root", dr, "--canary-image", "busybox:latest"], env=aenv())
    C.check("a canary that is not sha256:<Id> is the library's ValueError: usage (2), nothing registered", (rc, out, os.path.exists(os.path.join(st2, "runtimes"))), (2, None, False))


IMG_PROV = {"dockerfile_sha256": "a" * 64, "base_image_digest": "sha256:" + "b" * 64, "packages": ["ca-certificates=20230311", "git=1:2.39.5-0+deb12u1"],
            "build_time": "2026-12-08T10:00:00Z", "builder_node_id": "node-synthetic-1"}
IMG_DEFN = IM.Definition(dockerfile_sha256=IMG_PROV["dockerfile_sha256"], base_image="python:3.12-slim", base_image_digest=IMG_PROV["base_image_digest"],
                         packages=("ca-certificates", "git"))


def image_world(rig, label_user="10001:10001"):
    """A provisioned image on the rig's daemon: the record file and the labels, as WF-008B writes them."""
    cfg = {"User": label_user, "Env": ["PATH=/usr/bin"], "Volumes": None, "Labels": IM.labels_for(IMG_PROV)}
    iid = rig.fake.add_image(Config=cfg, RepoDigests=[])
    os.makedirs(os.path.join(rig.state, "images"), mode=0o700, exist_ok=True)
    fd = os.open(IM.provenance_path(rig.state, iid), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, json.dumps(dict(IMG_PROV, image_id=iid)).encode())
    os.close(fd)
    return iid


@case("F9 image verify: the CLI is images.verify on the runtime's client (same VerifiedImage, same refusals); the Id, definition, platform and digest are arguments")
def _():
    rig = Rig()
    defn = os.path.join(rig.dir, "definition.json")
    with open(defn, "w") as f:
        json.dump({"schema": 1, "dockerfile_sha256": IMG_DEFN.dockerfile_sha256, "base_image": IMG_DEFN.base_image, "base_image_digest": IMG_DEFN.base_image_digest,
                   "packages": list(IMG_DEFN.packages)}, f)
    iid = image_world(rig)
    base = ["image", "verify", iid, "--state-dir", rig.state, "--runtime-id", rig.rid, "--definition", defn]
    c = T.docker_client(rig.fake.path)
    c.negotiate()
    lib = IM.verify(c, iid, definition=IMG_DEFN, state_dir=rig.state, platform=("linux", "arm64"), owners=None, allow_sticky=True)
    rc, out = cli(base + ["--platform", "linux/arm64"], env=aenv())
    import dataclasses
    C.check("the same VerifiedImage as images.verify, exit 0", (rc, out), (0, {"ok": True, "image": norm(dataclasses.asdict(lib))}))
    rc, out = cli(base + ["--platform", "linux/amd64"], env=aenv())
    C.check("another platform: the library's image_unverified (platform_mismatch), exit 1",
            (cli_refusal(rc, out), lib_refusal(lambda: IM.verify(c, iid, definition=IMG_DEFN, state_dir=rig.state, platform=("linux", "amd64"), allow_sticky=True))),
            ((1, False, "image_unverified", "platform_mismatch"), ("image_unverified", "platform_mismatch")))
    other = "sha256:" + "0" * 64
    rc, out = cli(["image", "verify", other] + base[3:] + ["--platform", "linux/arm64"], env=aenv())
    C.check("an Id the daemon does not hold: image_unverified, exit 1", cli_refusal(rc, out)[:3], (1, False, "image_unverified"))
    rc, out = cli(["image", "verify", "latest"] + base[3:] + ["--platform", "linux/arm64"], env=aenv())
    C.check("a tag is not an Id: image_unverified (bad_image_id)", cli_refusal(rc, out), (1, False, "image_unverified", "bad_image_id"))
    rc, out = cli(base + ["--platform", "linux/arm64"], env=aenv(euid=0))
    C.check("euid 0: identity_mismatch before any daemon call", cli_refusal(rc, out)[:3], (1, False, "identity_mismatch"))
    for label, argv in (("no platform", base), ("a platform without an arch", base + ["--platform", "linux"]), ("no Id", ["image", "verify", "--state-dir", rig.state])):
        C.check("usage: %s -> exit 2, nothing on stdout" % label, usage(argv), (2, ""))
    rc, out = cli(base + ["--platform", "linux/arm64", "--repo-digest", "not-a-digest"], env=aenv())
    C.check("a malformed pinned digest is the library's ValueError: usage (2)", rc, 2)
    rig.close()


@case("F10 runtime retire: the CLI is Runtime.retire (attested_loss with the daemon gone; the audit row in each --repo store); refusals are the library's; observer classes are not CLI-reachable")
def _():
    res = []
    for via in ("library", "cli"):
        rig = Rig()
        rig.fake.stop()
        if via == "library":
            rt = RTM.Runtime.open(rig.state, rig.rid, **rig.kw)
            out = rt.retire(authorized_by="admin", evidence_class="attested_loss", evidence_ref="ticket-1", confirm_runtime=rig.rid, stores=[rig.store],
                            node_binding=rig.node.check_binding(Layers()), uid=EUID)
            rt.close()
            rc = 0
        else:
            OB._unregister_for_tests()
            rc, out = cli(["runtime", "retire", rig.rid, "--state-dir", rig.state, "--authorized-by", "admin", "--evidence-class", "attested_loss", "--evidence-ref", "ticket-1",
                           "--confirm-runtime", rig.rid, "--repo", rig.repo], env=aenv(rig))
        rec = json.load(open(os.path.join(rig.state, "runtimes", rig.rid, "runtime.json")))
        res.append((rc, out["evidence_class"], len(out["stores"]), out["remaining_uncertainties"], rec["state"], rec["retirement"]["authorized_by"], rec["retirement"]["node_binding"] != ""))
        rig.close()
    C.check("the same retirement through both (state retired, one store row, the uncertainties printed, the node binding recorded)", res[1], res[0])
    rig = Rig()
    ev = ["--state-dir", rig.state, "--authorized-by", "admin", "--evidence-ref", "t"]
    rc, out = cli(["runtime", "retire", rig.rid] + ev + ["--evidence-class", "attested_loss", "--confirm-runtime", rig.rid], env=aenv(rig))
    rt = RTM.Runtime.open(rig.state, rig.rid, **rig.kw)
    want = lib_refusal(lambda: rt.retire(authorized_by="admin", evidence_class="attested_loss", evidence_ref="t", confirm_runtime=rig.rid))
    rt.close()
    C.check("a runtime that still answers is not attested lost: the library's refusal, exit 1, still active",
            (cli_refusal(rc, out), want, json.load(open(os.path.join(rig.state, "runtimes", rig.rid, "runtime.json")))["state"]),
            ((1, False, "retirement_refused", "runtime_answers"), ("retirement_refused", "runtime_answers"), "active"))
    rc, out = cli(["runtime", "retire", rig.rid] + ev + ["--evidence-class", "state_destroyed_observed", "--confirm-runtime", rig.rid], env=aenv(rig))
    C.check("classes 1 and 2 need observers the command line cannot supply: evidence_unverifiable, nothing retired", cli_refusal(rc, out), (1, False, "retirement_refused", "evidence_unverifiable"))
    rc, out = cli(["runtime", "retire", rig.rid] + ev + ["--evidence-class", "attested_loss", "--confirm-runtime", "rt-other"], env=aenv(rig))
    C.check("the confirmation must repeat the runtime id", cli_refusal(rc, out), (1, False, "retirement_refused", "confirmation_mismatch"))
    rc, out = cli(["runtime", "retire", rig.rid] + ev + ["--evidence-class", "a_human_said_so", "--confirm-runtime", rig.rid], env=aenv(rig))
    C.check("a class outside the closed set", cli_refusal(rc, out), (1, False, "retirement_refused", "no_evidence_class"))
    rc, out = cli(["runtime", "retire", rig.rid] + ev + ["--evidence-class", "attested_loss", "--confirm-runtime", rig.rid], env=aenv(rig, euid=0))
    C.check("euid 0: identity_mismatch", cli_refusal(rc, out)[:3], (1, False, "identity_mismatch"))
    rc, out = cli(["runtime", "retire", "rt-unknown"] + ev + ["--evidence-class", "attested_loss", "--confirm-runtime", "rt-unknown"], env=aenv(rig))
    C.check("an unknown runtime: fs_unsafe_path", cli_refusal(rc, out)[:3], (1, False, "fs_unsafe_path"))
    for label, argv in (("no confirmation", ["runtime", "retire", rig.rid] + ev + ["--evidence-class", "attested_loss"]), ("no class", ["runtime", "retire", rig.rid] + ev + ["--confirm-runtime", rig.rid]),
                        ("no runtime id", ["runtime", "retire", "--state-dir", rig.state])):
        C.check("usage: %s -> exit 2, nothing on stdout" % label, usage(argv), (2, ""))
    rig.close()


@case("F11 runtime cleanup: the CLI is Runtime.cleanup (same report); only a retired runtime is cleaned; the identity gate applies")
def _():
    reports = []
    for via in ("library", "cli"):
        rig = Rig()
        rt = RTM.Runtime.open(rig.state, rig.rid, **rig.kw)
        rt.retire(authorized_by="admin", evidence_class="state_destroyed_observed", evidence_ref="t", confirm_runtime=rig.rid, stores=[rig.store],
                  observers=RTM.Observers(processes=lambda: [], persistent_state=lambda: None))
        if via == "library":
            rep = rt.cleanup(authorized_by="admin", stores=[rig.store])
            rc = 0
        else:
            OB._unregister_for_tests()
            rc, rep = cli(["runtime", "cleanup", rig.rid, "--state-dir", rig.state, "--authorized-by", "admin", "--repo", rig.repo], env=aenv(rig))
        rt.close()
        reports.append((rc, rep["complete"], rep["entries"], sorted(set(rep) - {"ok", "runtime_id", "daemon_id"})))
        rig.close()
    C.check("the same cleanup report through both (complete, nothing to remove), exit 0", reports[1], reports[0])
    rig = Rig()
    rc, out = cli(["runtime", "cleanup", rig.rid, "--state-dir", rig.state, "--authorized-by", "admin"], env=aenv(rig))
    C.check("a runtime that is not retired: the library's refusal, exit 1", cli_refusal(rc, out), (1, False, "retirement_refused", "not_retired"))
    rc, out = cli(["runtime", "cleanup", rig.rid, "--state-dir", rig.state, "--authorized-by", "admin"], env=aenv(rig, euid=0))
    C.check("euid 0: identity_mismatch", cli_refusal(rc, out)[:3], (1, False, "identity_mismatch"))
    rc, out = cli(["runtime", "cleanup", rig.rid, "--state-dir", rig.state, "--authorized-by", " "], env=aenv(rig))
    C.check("a blank authority: the library's refusal", cli_refusal(rc, out), (1, False, "retirement_refused", "missing_authorized_by"))
    for label, argv in (("no authority", ["runtime", "cleanup", rig.rid, "--state-dir", rig.state]), ("no state dir", ["runtime", "cleanup", rig.rid, "--authorized-by", "x"])):
        C.check("usage: %s -> exit 2, nothing on stdout" % label, usage(argv), (2, ""))
    rig.close()


@case("F12 node reprovision: the CLI is node.provision(replace=True) (a new uuid, the old kept as history, reprovisioned_by); refusals are the library's; euid 0 and a corrupt node are refused")
def _():
    outs = []
    for via in ("library", "cli"):
        rig = Rig()
        old = rig.node.uuid
        if via == "library":
            nd = NODE.provision(rig.state, profile="trusted_development", service_uid=EUID, interpreter="/opt/wf/bin/python3", reader=Layers(), owners={0, EUID},
                                allow_sticky=True, replace=True, authorized_by="admin")
            rec, rc = nd.record, 0
        else:
            rc, out = cli(["node", "reprovision", "--state-dir", rig.state, "--authorized-by", "admin", "--profile", "trusted_development", "--service-uid", str(EUID),
                           "--interpreter", "/opt/wf/bin/python3"], env=aenv())
            rec = out["node"]
        outs.append((rc, rec["node_uuid"] != old, rec["previous_node_uuids"] == [old], rec["reprovisioned_by"], rec["profile"], rec["runtimes"], rec["interpreter"]))
        on_disk = json.load(open(os.path.join(rig.state, "node.json")))
        C.check("%s: node.json on disk is the printed record" % via, on_disk["node_uuid"], rec["node_uuid"])
        rig.close()
    C.check("the same reprovisioning through both", outs[1], outs[0])
    rig = Rig()
    base = ["node", "reprovision", "--state-dir", rig.state, "--authorized-by", "admin", "--profile", "trusted_development", "--service-uid", str(EUID), "--interpreter", "/x"]
    before = open(os.path.join(rig.state, "node.json")).read()
    rc, out = cli(base, env=aenv(euid=0))
    C.check("euid 0: identity_mismatch, node.json untouched", (cli_refusal(rc, out)[:3], open(os.path.join(rig.state, "node.json")).read() == before), ((1, False, "identity_mismatch"), True))
    with T.autonomous_platforms("linux", "darwin"):
        rc, out = cli(base[:6] + ["--profile", "autonomous_isolated"] + base[8:], env=aenv())
    C.check("an autonomous node without an operator uid is the library's ValueError: usage (2), node.json untouched", (rc, open(os.path.join(rig.state, "node.json")).read() == before), (2, True))
    with T.autonomous_platforms():                  # A19: where autonomous execution is not supported, refused before the gate
        rc, out = cli(base[:6] + ["--profile", "autonomous_isolated"] + base[8:] + ["--operator-uid", str(EUID + 1)], env=aenv())
    C.check("A19: reprovisioning to autonomous where it is unsupported: capability_unavailable, node.json untouched",
            (cli_refusal(rc, out)[:3], open(os.path.join(rig.state, "node.json")).read() == before), ((1, False, "capability_unavailable"), True))
    rc, out = cli(base[:6] + ["--profile", "bogus"] + base[8:], env=aenv())
    C.check("an unknown profile is the library's ValueError: usage (2)", rc, 2)
    for label, argv in (("no authority", base[:4] + base[6:]), ("a non-numeric service uid", base[:8] + ["--service-uid", "svc", "--interpreter", "/x"]), ("no verb", ["node"])):
        C.check("usage: %s -> exit 2, nothing on stdout" % label, usage(argv), (2, ""))
    open(os.path.join(rig.state, "node.json"), "w").write("{broken")
    rc, out = cli(base, env=aenv())
    C.check("a node.json that exists but cannot be read refuses (nothing is overwritten on a guess)", (rc, out["ok"]), (1, False))
    rig.close()


@case("F13 the administrative commands as real processes: stdin /dev/null, no terminal, no prompt; a missing node or runtime is a JSON refusal (1); no secret is an argument")
def _():
    env = {"PATH": "/usr/bin:/bin"}
    st = fresh_state()
    cases = [(["runtime", "retire", "rt-x", "--state-dir", st, "--authorized-by", "a", "--evidence-class", "attested_loss", "--evidence-ref", "r", "--confirm-runtime", "rt-x"], 1),
             (["runtime", "cleanup", "rt-x", "--state-dir", st, "--authorized-by", "a"], 1),
             (["image", "verify", "sha256:" + "0" * 64, "--state-dir", st, "--runtime-id", "rt-x", "--definition", "/nope", "--platform", "linux/arm64"], 1),
             (["node", "reprovision", "--state-dir", st, "--authorized-by", "a", "--profile", "bogus", "--service-uid", "1", "--interpreter", "/x"], 2),
             (["runtime", "register"], 2)]
    for argv, want in cases:
        try:
            p = subprocess.run([sys.executable, os.path.abspath(__file__), "--cli", json.dumps(argv)], stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, timeout=60)
            got = (p.returncode, "[y/N]" in p.stdout + p.stderr or "Password" in p.stdout + p.stderr)
        except subprocess.TimeoutExpired:
            got = ("hung", None)
        C.check("%s -> exit %d, no prompt" % (" ".join(argv[:2]), want), got, (want, False))
    flags = set()
    for sp in FWM._parser()._subparsers._group_actions[0].choices.values():
        for a in sp._actions:
            flags.update(a.option_strings)
    C.check("no flag carries a credential value (token, secret, password, key)", sorted(f for f in flags if any(w in f for w in ("token", "secret", "password", "key", "credential"))), [])


@case("F14 a host attempt on a node with no registered runtime and no daemon: cancel and reconcile through the CLI are the library's (same report, same exit), after a real controller crash")
def _():
    outs = []
    for via in ("library", "cli"):
        rig = RT.HostRig(sim=RT.MODES[-1] == "sim", docker=False)
        rc, _res = rig.run_child(rig.host_request("hold"), crash_at="after_launch", kill=True, sim=rig.sim)
        rig.world.clock.advance(100000)
        OB._unregister_for_tests()
        env = RUN.Env(allow_sticky=True, layers=Layers(), clock=FakeClock(), sleeper=lambda s: None, data_root_reader=lambda: rig.dr, euid=EUID, accounts=Accts(), console=Console(),
                      store_open=lambda repo: Store.open(repo, clock=rig.world.clock), roles=F.ProcessRoles(), runtime_kw={}, **(RT.SIM if rig.sim else {}))
        cancel_argv = ["cancel", "--state-dir", rig.state, "--runs-root", rig.runs, "--run", rig.k["run_id"], "--attempt", rig.k["attempt_id"], "--by", "op", "--reason", "stop"]
        argv = ["reconcile", "--state-dir", rig.state, "--runs-root", rig.runs, "--repo", rig.repo, "--run", rig.k["run_id"], "--attempt", rig.k["attempt_id"],
                "--authorized-by", "admin", "--request-id", uniq("rid")]
        if via == "cli":
            crc, cout = cli(cancel_argv, env=env)
            rc, out = cli(argv, env=env)
        else:
            cout = RUN.request_cancel(rig.state, rig.runs, rig.k["run_id"], rig.k["attempt_id"], by="op", reason="stop", env=env)
            cout["ok"], crc = True, 0
            out = RUN.reconcile(rig.state, rig.runs, rig.repo, rig.k["run_id"], rig.k["attempt_id"], authorized_by="admin", request_id=uniq("rid"), env=env)
            rc = 0 if out["complete"] else 1
        want = "released" if RT.settles(rig.sim) else "unknown"
        outs.append((crc, cout["state"] is not None, rc, out["complete"], [(r["kind"], r["state"]) for r in rig.obligations()], RT.no_runtime_state(rig)))
        C.check("%s: the group's obligation is %s with no runtime anywhere" % (via, want), (rig.host_rows()[0]["state"], RT.no_runtime_state(rig)), (want, True))
        rig.close()
    C.check("the same cancel and reconcile through both", outs[1], outs[0])


def FT_count(rig):
    """The store's journal rows: any write of any kind adds one."""
    return RT.FT.raw_conn(rig.store).execute("SELECT count(*) FROM journal").fetchone()[0]


@case("F15 inspect: the CLI is reconcile.inspect_attempt (same report, exit 0) and it is read-only - no seal, no store write, no journal line, no mutating Docker request; the identity gate applies (AC-1.4, plan §7.5, §5.2 inspector)")
def _():
    rig = Rig()
    rig.fake.worker_code = 0
    rc, _res = rig.run_child(rig.request(), crash_at="after_provision")
    env = aenv(rig, data_root_reader=lambda: rig.dr)
    run, att = rig.k["run_id"], rig.k["attempt_id"]
    argv = ["inspect", "--state-dir", rig.state, "--runs-root", rig.runs, "--repo", rig.repo, "--run", run, "--attempt", att]

    def world():
        return (FT_count(rig), rig.journal(), OB.inspect_attempt(rig.store, run, att)["seal"], [r["path"] for r in rig.fake.requests if r["method"] != "GET"],
                sorted((r["obligation_id"], r["state"], r["revision"]) for r in rig.obligations()))
    before = world()
    lib = RUN.inspect_attempt(rig.state, rig.runs, rig.repo, run, att, env=env)
    rc, out = cli(argv, env=env)
    C.check("the CLI prints exactly what the library returned (plus ok), exit 0", (rc, out), (0, dict(norm(lib), ok=True)))
    C.check("the report is the attempt's: unsealed, every obligation listed, the daemon continuous", (out["sealed"], out["continuity"]["state"], len(out["obligations"]) >= 1), (False, "continuous", True))
    C.check("read-only: store rows and revisions, seal, ops journal and the daemon's mutating requests are exactly as before", world(), before)
    for label, kw, want in (("euid 0 is refused (identity_mismatch)", {"euid": 0}, (1, "identity_mismatch")),):
        rc, out = cli(argv, env=aenv(rig, data_root_reader=lambda: rig.dr, **kw))
        C.check(label, (rc, out["ok"], out["error"]["code"]), (want[0], False, want[1]))
    rc, out = cli(["inspect", "--state-dir", fresh_state(), "--runs-root", rig.runs, "--repo", rig.repo, "--run", run, "--attempt", att], env=env)
    C.check("a state dir with no node.json is a refusal, not an inspection", (rc, out["ok"]), (1, False))
    rc, out = cli(argv[:-2] + ["--attempt", "no-such-attempt"], env=env)
    C.check("an unknown attempt is the library's refusal (1)", (rc, out["ok"]), (1, False))
    for label, bad in (("no --attempt", argv[:-2]), ("no --repo", argv[:5] + argv[7:])):
        C.check("usage: %s -> exit 2, nothing on stdout" % label, usage(bad), (2, ""))
    hrig = RT.HostRig(sim=RT.MODES[-1] == "sim", docker=False)
    hrig.run_child(hrig.host_request("plain"), sim=hrig.sim)
    henv = aenv(hrig)
    hargv = ["inspect", "--state-dir", hrig.state, "--runs-root", hrig.runs, "--repo", hrig.repo, "--run", hrig.k["run_id"], "--attempt", hrig.k["attempt_id"]]
    hlib = RUN.inspect_attempt(hrig.state, hrig.runs, hrig.repo, hrig.k["run_id"], hrig.k["attempt_id"], env=henv)
    rc, out = cli(hargv, env=henv)
    C.check("a host attempt on a Docker-less node: the same through both, no daemon continuity applies", (rc, out, hlib["continuity"]), (0, dict(norm(hlib), ok=True), None))
    rig.close()
    hrig.close()


@case("F16 node provision: the CLI is node.provision for a trusted-development node (same record, same refusals, node.json is the printed record); an autonomous profile is WF-008B's and is refused; euid 0 is refused; usage is exit 2")
def _():
    outs = []
    for via in ("library", "cli"):
        st = fresh_state()
        if via == "library":
            nd = NODE.provision(st, profile="trusted_development", service_uid=EUID, interpreter="/opt/wf/bin/python3", git="/usr/bin/git", git_exec_path="/usr/lib/git-core",
                                reader=Layers(), owners={0, EUID}, allow_sticky=True)
            rec, rc = nd.record, 0
        else:
            rc, out = cli(["node", "provision", "--state-dir", st, "--profile", "trusted_development", "--service-uid", str(EUID), "--interpreter", "/opt/wf/bin/python3",
                           "--git", "/usr/bin/git", "--git-exec-path", "/usr/lib/git-core"], env=aenv())
            rec = out["node"]
        on_disk = json.load(open(os.path.join(st, "node.json")))
        C.check("%s: node.json on disk is the record" % via, on_disk["node_uuid"], rec["node_uuid"])
        keep = {k: v for k, v in rec.items() if k not in ("node_uuid", "layers")}
        outs.append((rc, keep, rec["layers"]["physical_host"], rec["layers"]["os_install"], rec["previous_node_uuids"]))
        if via == "cli":
            again = cli(["node", "provision", "--state-dir", st, "--profile", "trusted_development", "--service-uid", str(EUID), "--interpreter", "/x"], env=aenv())
            C.check("a second provision is the library's refusal: a node is provisioned once (the first record stands)",
                    (cli_refusal(*again)[:3], cli_refusal(*again)[3], json.load(open(os.path.join(st, "node.json")))["node_uuid"]), ((1, False, "fs_unsafe_path"), "exists", rec["node_uuid"]))
    C.check("the same provisioning through both", outs[1], outs[0])
    C.check("  a trusted-development node, no runtimes, no history", (outs[0][1]["profile"], outs[0][1]["runtimes"], outs[0][4]), ("trusted_development", [], []))
    base = ["node", "provision", "--state-dir", None, "--profile", "autonomous_isolated", "--service-uid", str(EUID), "--operator-uid", "9", "--interpreter", "/x"]
    st = fresh_state()
    base[3] = st
    rc, out = cli(base, env=aenv())
    C.check("an autonomous profile is refused with a closed-set code (WF-008B provisions autonomous nodes); nothing is created",
            (cli_refusal(rc, out), os.path.lexists(os.path.join(st, "node.json"))), ((1, False, "capability_unavailable", "autonomous_provisioning_is_wf008b"), False))
    rc, out = cli(base[:5] + ["trusted_development"] + base[6:], env=aenv(euid=0))
    C.check("euid 0: identity_mismatch, nothing created", (cli_refusal(rc, out)[:3], os.path.lexists(os.path.join(st, "node.json"))), ((1, False, "identity_mismatch"), False))
    rc, out = cli(base[:5] + ["bogus"] + base[6:], env=aenv())
    C.check("an unknown profile is the library's ValueError: usage (2), nothing created", (rc, os.path.lexists(os.path.join(st, "node.json"))), (2, False))
    for label, bad in (("no --profile", base[:4] + base[6:]), ("no --interpreter", base[:-2]), ("a non-numeric service uid", base[:6] + ["--service-uid", "svc", "--interpreter", "/x"]), ("no verb", ["node"])):
        C.check("usage: %s -> exit 2, nothing on stdout" % label, usage(bad), (2, ""))


@case("F17 --data-root (pre-CI rehearsal 2026-12-16): controller, run, cleanup and reconcile take the runtime's data-root path "
      "as an argument and hand it to the library as Env.data_root; an injected reader is never replaced; no other command takes it")
def _():
    seen = []
    from forgeworker import run as RUNM
    orig = (RUNM.controller_entry, RUNM.run_attempt, RUNM.reconcile)
    try:
        RUNM.controller_entry = lambda rq, rs, mode="run", env=None: seen.append(("controller", env)) or {"ok": True}
        RUNM.run_attempt = lambda req, mode="run", timeout=None, env=None: seen.append((mode, env)) or {"ok": True}
        RUNM.reconcile = lambda *a, env=None, **k: seen.append(("reconcile", env)) or {"ok": True}
        req = os.path.join(ROOT, "f17-req.json")
        with open(req, "w") as f:
            json.dump(json.loads(json.dumps({})), f)
        cli(["controller", "--request", req, "--result", req + ".out", "--data-root", "/srv/dr"])
        cli(["reconcile", "--state-dir", "/s", "--runs-root", "/r", "--repo", "/g", "--run", "r", "--attempt", "a",
             "--authorized-by", "x", "--request-id", "i", "--data-root", "/srv/dr"])
        cli(["controller", "--request", req, "--result", req + ".out"])
        inj = RUNM.Env(data_root_reader=lambda: "injected")
        cli(["controller", "--request", req, "--result", req + ".out", "--data-root", "/srv/dr"], env=inj)
    finally:
        RUNM.controller_entry, RUNM.run_attempt, RUNM.reconcile = orig
    C.check("controller --data-root -> Env.data_root", seen[0][1].data_root if seen and seen[0][1] else None, "/srv/dr")
    C.check("reconcile --data-root -> Env.data_root", seen[1][1].data_root if len(seen) > 1 and seen[1][1] else None, "/srv/dr")
    C.check("no --data-root -> the default wiring (no env built)", seen[2][1] if len(seen) > 2 else "missing", None)
    C.check("an injected reader is kept, the argument does not replace it",
            (seen[3][1] is inj, seen[3][1].data_root) if len(seen) > 3 else None, (True, None))
    C.check("usage: --data-root on another command (cancel) -> exit 2",
            usage(["cancel", "--state-dir", "/s", "--runs-root", "/r", "--run", "r", "--attempt", "a", "--by", "x", "--reason", "y",
                   "--data-root", "/srv/dr"])[0], 2)


for f in RT.FAKES:
    f.stop()
for p_ in RT.CHILDREN:
    if p_.poll() is None:
        p_.kill()
T.cleanup(ROOT)
C.done()
