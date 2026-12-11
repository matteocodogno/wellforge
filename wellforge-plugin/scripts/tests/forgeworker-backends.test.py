#!/usr/bin/env python3
"""forgeworker backends (WF-008 T12): plan §5.5, §3/§4, §9.1, §11, §6, §14; ADR execution-backend-abstraction, container-backend-profile;
AC-1.4, AC-2.1-2.5, AC-4.2, AC-4.3, AC-4.7, AC-5.1, AC-5.2, AC-5.5-5.8, AC-9.1-9.3.

* A: `LaunchSpec` / `Limits` / the handle rule (`backends/base.py`): the adapter's spec is untrusted data, validated; nothing in it can name a Docker option.
* B: the `host` backend (trusted development only): explicit environment construction, own session, verified group termination; REAL processes.
* C: the `container` backend against the stdlib fake daemon through a REAL fence. The self-test results are what the simulated KERNEL in the fake
  reports from inside the container (`Kernel`: a model driven by the container's create arguments, with tamper knobs); the profile verdict is
  judged from those observations, never from the create arguments. A daemon that honours the arguments but runs the process otherwise
  (uid 0, a capability, a writable root, a network path, a bind mount) is refused.
* The adapter tripwire (detection, not prevention, AC-9.3): the backends never import a harness adapter and never bypass the fence.
Verified against a REAL Docker daemon: nothing (T14). The in-container probe script is exercised here only as far as it runs on the host.
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgeworker-backends.test.py   (WF_REQUIRE_STORE=1 in CI)
"""
import ast
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
import fakedocker as FD  # noqa: E402

from forgeworker import credentials as CR  # noqa: E402
from forgeworker import dockerapi as D  # noqa: E402
from forgeworker import fence as F  # noqa: E402
from forgeworker import images as IM  # noqa: E402
from forgeworker import policy as P  # noqa: E402
from forgeworker import workspace as W  # noqa: E402
from forgeworker.backends import base as B  # noqa: E402
from forgeworker.backends import container as CB  # noqa: E402
from forgeworker.backends import host as H  # noqa: E402
from forgeworker.clock import FakeClock  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-backends")
_wd = threading.Timer(900, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

ROOT = T.make_tmp()
SOCKDIR = os.path.realpath(tempfile.mkdtemp(prefix="fb", dir="/tmp"))
os.chmod(SOCKDIR, 0o700)
_n = [0]
STICKY = {"allow_sticky": True}
HARNESS = "wellforge_" + "harness"        # spelled apart: the WF-005 suite forbids the name in shipped files


def uniq(p="x"):
    _n[0] += 1
    return "%s%d" % (p, _n[0])


def case(name):
    print("# %s" % name)

    def deco(fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            C.failed += 1
            print("  FAIL: %s raised %s: %s" % (name, type(e).__name__, e))
            if os.environ.get("WF_TRACE"):
                traceback.print_exc()
        return fn
    return deco


def reason_of(fn):
    try:
        fn()
    except WorkerError as e:
        return (e.code, e.detail.get("reason"))
    except Exception as e:  # noqa: BLE001
        return ("%s: %s" % (type(e).__name__, e), None)
    return ("no error", None)


def invalid(fn):
    """`LaunchSpecInvalid` reason, or what else came out."""
    try:
        fn()
    except B.LaunchSpecInvalid as e:
        return e.reason
    except Exception as e:  # noqa: BLE001
        return "%s: %s" % (type(e).__name__, e)
    return "no error"


# ═══ A. LaunchSpec, Limits, the handle rule ═══════════════════════════════════════════════════════════
def spec(**kw):
    kw.setdefault("argv", ["/bin/true"])
    kw.setdefault("timeout_s", 60)
    return B.LaunchSpec(**kw)


@case("A1 a valid LaunchSpec: exactly the six plan fields, tuples, no field that could hold a credential value")
def _():
    s = spec(argv=["a", "b"], required_credential_names=["ANTHROPIC_API_KEY"], workdir="sub/dir", stdin_protocol="bootstrap",
             expected_artifacts=["reports/qe.md"])
    C.check("fields", sorted(f.name for f in B.dataclasses.fields(s)),
            ["argv", "expected_artifacts", "required_credential_names", "stdin_protocol", "timeout_s", "workdir"])
    C.check("normalised to tuples", (s.argv, s.required_credential_names, s.expected_artifacts), (("a", "b"), ("ANTHROPIC_API_KEY",), ("reports/qe.md",)))
    C.check("defaults", (spec().workdir, spec().stdin_protocol, spec().required_credential_names, spec().expected_artifacts), (".", "none", (), ()))
    C.raises_exc("frozen", Exception, lambda: setattr(s, "argv", ("x",)))


@case("A2 argv: 1-256 items, each at most 32 KiB (bytes) and free of NUL; strings only")
def _():
    C.check("empty", invalid(lambda: spec(argv=[])), "argv_count")
    C.check("257 items", invalid(lambda: spec(argv=["a"] * 257)), "argv_count")
    spec(argv=["a"] * 256)
    spec(argv=["x" * 32768])
    C.check("32 KiB + 1 byte", invalid(lambda: spec(argv=["x" * 32769])), "argv_item")
    C.check("multibyte counts bytes", invalid(lambda: spec(argv=["é" * 16385])), "argv_item")
    C.check("NUL", invalid(lambda: spec(argv=["a\0b"])), "argv_item")
    C.check("not a string", invalid(lambda: spec(argv=["a", 3])), "argv_item")
    C.check("a bare string is not an argv", invalid(lambda: spec(argv="ls -l")), "argv_count")
    C.check("empty program", invalid(lambda: spec(argv=[""])), "argv_item")


@case("A3 required_credential_names: ^[A-Z][A-Z0-9_]{0,63}$ exactly (a trailing newline is not a name), unique")
def _():
    spec(required_credential_names=["A", "B_1", "Z" * 64])
    for bad in ("lower", "1A", "A-B", "Z" * 65, "TOKEN\n", "", "A B"):
        C.check("refused %r" % bad, invalid(lambda: spec(required_credential_names=[bad])), "credential_name")
    C.check("duplicate", invalid(lambda: spec(required_credential_names=["A", "A"])), "credential_name")
    C.check("not a list of strings", invalid(lambda: spec(required_credential_names=[1])), "credential_name")


@case("A4 workdir is relative to the workspace root: no absolute path, no .., no NUL, no empty component")
def _():
    for ok in (".", "sub", "a/b/c", "a.b/c-d"):
        spec(workdir=ok)
    for bad in ("/", "/abs", "..", "a/../b", "../x", "a//b", "a/./b", "a\0b", "", "a/", "x" * 4097, 5):
        C.check("refused %r" % (bad if not isinstance(bad, str) else bad[:20]), invalid(lambda: spec(workdir=bad)), "workdir")


@case("A5 timeout_s: a positive int (not bool, not float) within the lease budget")
def _():
    C.check("zero", invalid(lambda: spec(timeout_s=0)), "timeout")
    C.check("negative", invalid(lambda: spec(timeout_s=-5)), "timeout")
    C.check("bool", invalid(lambda: spec(timeout_s=True)), "timeout")
    C.check("float", invalid(lambda: spec(timeout_s=1.5)), "timeout")
    C.check("within the budget", spec(timeout_s=100).check_budget(100) is None, True)
    C.check("beyond the budget", invalid(lambda: spec(timeout_s=101).check_budget(100)), "timeout_over_lease")
    C.check("no budget known: refused (fail closed)", invalid(lambda: spec().check_budget(None)), "lease_budget_unknown")
    C.check("a zero budget refuses", invalid(lambda: spec(timeout_s=1).check_budget(0)), "timeout_over_lease")


@case("A6 stdin_protocol and expected_artifacts")
def _():
    C.check("protocol", invalid(lambda: spec(stdin_protocol="tty")), "stdin_protocol")
    for bad in ("/etc/passwd", "../x", "a/../../b", "", "a b", ".git/config", "x" * 300, 7):
        C.check("artifact refused %r" % (bad if not isinstance(bad, str) else bad[:20]), invalid(lambda: spec(expected_artifacts=[bad])), "artifact")
    C.check("more than 64 reports", invalid(lambda: spec(expected_artifacts=["r%d" % i for i in range(65)])), "artifact")
    spec(expected_artifacts=["r%d" % i for i in range(64)])


@case("A7 from_data is strict: an adapter cannot smuggle a Docker option, an image, an env or a value (AC-5.5)")
def _():
    good = {"argv": ["x"], "timeout_s": 5}
    C.check("accepts exactly the plan fields", B.LaunchSpec.from_data(dict(good, workdir="w")).workdir, "w")
    for extra in ("image", "privileged", "docker_args", "env", "environment", "credentials", "network", "binds", "cap_add", "user", "token"):
        C.check("unknown field %s refused" % extra, invalid(lambda: B.LaunchSpec.from_data(dict(good, **{extra: "x"}))), "unknown_field")
    C.check("not a dict", invalid(lambda: B.LaunchSpec.from_data(["x"])), "not_an_object")
    C.check("missing argv", invalid(lambda: B.LaunchSpec.from_data({"timeout_s": 5})), "missing_field")
    C.check("missing timeout", invalid(lambda: B.LaunchSpec.from_data({"argv": ["x"]})), "missing_field")


@case("A8 Limits: the bounds of plan 9.1, library-defined numbers only")
def _():
    lim = B.Limits()
    C.check("defaults: 512 pids, 4 GiB, 2 CPUs, 256 MiB tmp", (lim.pids, lim.memory, lim.cpus, lim.tmp), (512, 4 * 1024 ** 3, 2.0, 256 * 1024 ** 2))
    MiB, GiB = 1024 ** 2, 1024 ** 3
    for kw in ({"pids": 16}, {"pids": 4096}, {"memory": 256 * MiB}, {"memory": 64 * GiB}, {"cpus": 0.25}, {"cpus": 8}, {"tmp": 16 * MiB}, {"tmp": 4 * GiB}):
        B.Limits(**kw).checked(host_cpus=8)
    for kw, why in (({"pids": 15}, "pids"), ({"pids": 4097}, "pids"), ({"memory": 256 * MiB - 1}, "memory"), ({"memory": 64 * GiB + 1}, "memory"),
                    ({"cpus": 0.24}, "cpus"), ({"cpus": 8.5}, "cpus"), ({"tmp": 16 * MiB - 1}, "tmp"), ({"tmp": 4 * GiB + 1}, "tmp"),
                    ({"pids": True}, "pids"), ({"pids": 100.0}, "pids"), ({"memory": "4g"}, "memory"), ({"cpus": float("nan")}, "cpus"),
                    ({"cpus": True}, "cpus"), ({"cpus": float("inf")}, "cpus")):
        C.check("refused %r" % (kw,), invalid(lambda: B.Limits(**kw).checked(host_cpus=8)), why)
    C.check("the host CPU count is the ceiling", invalid(lambda: B.Limits(cpus=2).checked(host_cpus=1)), "cpus")


@case("A9 the handle rule: a handle the backend did not issue is ownership_mismatch, before any side effect")
def _():
    class Probe(B.ExecutionBackend):
        name = "probe"
        enforced = frozenset()

        def launch(self, *a, **k):
            pass

        def wait(self, *a, **k):
            pass

        def cancel(self, *a, **k):
            pass

        def inspect(self, *a, **k):
            pass
    a, b = Probe(), Probe()
    h = a._issue(B.WorkerHandle, run="r", attempt="a", label="trusted_development")
    C.check("issued handle accepted", a._own(h) is h, True)
    C.check("the same backend's other instance refuses it", reason_of(lambda: b._own(h)), ("ownership_mismatch", "foreign_handle"))
    forged = B.WorkerHandle(backend="probe", token=h.token, run="r", attempt="a", label="trusted_development")
    C.check("a value-equal copy carries the secret token: accepted, and it is the issued record that is returned", a._own(forged) is h, True)
    guess = B.WorkerHandle(backend="probe", token="0" * 32, run="r", attempt="a", label="trusted_development")
    C.check("a guessed token", reason_of(lambda: a._own(guess)), ("ownership_mismatch", "foreign_handle"))
    C.check("not a handle at all", reason_of(lambda: a._own({"token": h.token})), ("ownership_mismatch", "not_a_handle"))
    C.check("None", reason_of(lambda: a._own(None)), ("ownership_mismatch", "not_a_handle"))
    other = B.WorkerHandle(backend="host", token=h.token, run="r", attempt="a", label="trusted_development")
    C.check("another backend's name on the same token", reason_of(lambda: a._own(other)), ("ownership_mismatch", "foreign_handle"))
    C.check("tokens are 128 random bits", (len(h.token), h.token == a._issue(B.WorkerHandle, run="r", attempt="a", label="x").token), (32, False))



# ═══ B. the host backend (trusted development only; REAL processes) ═══════════════════════════════════
def mkdir_private(prefix):
    d = os.path.join(ROOT, uniq(prefix))
    os.mkdir(d, 0o700)
    return d


def host_backend(**kw):
    kw.setdefault("run_id", "run-h1")
    kw.setdefault("attempt_id", "att-1")
    kw.setdefault("trusted_host", True)
    kw.setdefault("profile", "trusted_development")
    kw.setdefault("scratch_root", mkdir_private("scratch"))
    kw.setdefault("lease_budget", 3600)
    kw.setdefault("allow_sticky", True)
    return H.HostBackend(**kw)


def py(code, **kw):
    return spec(argv=[sys.executable, "-I", "-c", code], **kw)


def host_prep(specs, environ):
    args = dict(declared=tuple(s.split("=")[0] for s in specs), profile="trusted_development", network_policy="unrestricted", run_id="run-h1",
                attempt_id="att-1", environ=environ, timeout=0.3,
                authorization={"authorized_by": "operator", "scope": "t", "time": "2026-12-08T00:00:00Z"})
    return CR.prepare(specs, **args)


def output_of(be, h):
    with open(be.output_path(h), "rb") as f:
        return f.read().decode("utf-8", "replace")


LIVE = []          # processes to reap if a case fails halfway


def reap():
    for pid in LIVE:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass


@case("B1 the gates: trusted_host=True, a trusted-development node, not root; `host` declares no enforced property")
def _():
    sc = mkdir_private("scratch")
    C.check("no trusted_host flag", reason_of(lambda: H.HostBackend(run_id="r", attempt_id="a", profile="trusted_development", scratch_root=sc,
                                                                   lease_budget=60, allow_sticky=True)), ("host_not_trusted", None))
    C.check("trusted_host must be exactly True", reason_of(lambda: host_backend(trusted_host="yes")), ("host_not_trusted", None))
    C.check("an autonomous node refuses the host backend", reason_of(lambda: host_backend(profile="autonomous_isolated")),
            ("capability_unavailable", "host_on_autonomous"))
    C.check("an unknown profile is never trusted development", reason_of(lambda: host_backend(profile="whatever")), ("capability_unavailable", "host_on_autonomous"))
    C.check("root is refused (plan 5.1)", reason_of(lambda: host_backend(euid=0)), ("identity_mismatch", "root"))
    be = host_backend()
    C.check("declares no property (plan 3, AC-1.1)", (be.name, be.enforced), ("host", frozenset()))
    h = be.issue_workspace(mkdir_private("ws"))
    C.check("only `unrestricted` is accepted (AC-4.6)", [reason_of(lambda: be.launch(spec(), h, None, p)) for p in ("none", "run-local", "allowlist", "bogus")],
            [("network_policy_unsupported", None)] * 4)


@case("B2 the environment is constructed explicitly: allowlist + grants, nothing inherited (I1/I2, AC-3.1)")
def _():
    os.environ["WF_T12_SECRET"] = "host-secret-value"
    os.environ["SSH_AUTH_SOCK"] = "/tmp/agent.sock"
    os.environ["AWS_SECRET_ACCESS_KEY"] = "synthetic-aws"
    try:
        be = host_backend()
        ws = be.issue_workspace(mkdir_private("ws"))
        prepared = host_prep(["ANTHROPIC_API_KEY=env:WF_T12_TOKEN"], {"WF_T12_TOKEN": "granted-synthetic-value"})
        code = "import json,os;print(json.dumps({'env':dict(os.environ),'cwd':os.getcwd()}))"
        h = be.launch(py(code, required_credential_names=["ANTHROPIC_API_KEY"], stdin_protocol="bootstrap"), ws, prepared, "unrestricted")
        LIVE.append(h.pid)
        be.wait(h, 30)
        got = json.loads(output_of(be, h).strip().splitlines()[-1])
        env = got["env"]
        C.check("exactly the allowlist plus the grant (minus what the OS or interpreter adds itself: LC_CTYPE, __CF_USER_TEXT_ENCODING)", sorted(k for k in env if k not in ("LC_CTYPE", "__CF_USER_TEXT_ENCODING")),
                ["ANTHROPIC_API_KEY", "HOME", "LANG", "PATH", "TMPDIR", "TZ"])
        C.check("positive control: the grant is visible to the child", env["ANTHROPIC_API_KEY"], "granted-synthetic-value")
        C.check("host secrets are absent", [k for k in ("WF_T12_SECRET", "SSH_AUTH_SOCK", "AWS_SECRET_ACCESS_KEY") if k in env], [])
        C.check("HOME and TMPDIR are run-owned owner-only directories under the scratch root",
                [(os.path.dirname(os.path.dirname(env[k])) == be.scratch_root, T.mode(env[k])) for k in ("HOME", "TMPDIR")], [(True, 0o700)] * 2)
        C.check("PATH from trusted locations only", env["PATH"], "/usr/local/bin:/usr/bin:/bin")
        C.check("cwd is the workspace root", os.path.realpath(got["cwd"]), os.path.realpath(ws.path))
        C.check("the label is recorded in the handle (AC-1.3)", h.label, "trusted_development")
        C.check("no value in the handle's repr", "granted-synthetic-value" in repr(h), False)
    finally:
        for k in ("WF_T12_SECRET", "SSH_AUTH_SOCK", "AWS_SECRET_ACCESS_KEY"):
            os.environ.pop(k, None)


@case("B3 the child runs in its own session and group; argv is passed through unchanged; stdin is /dev/null; wait reports the exit code")
def _():
    be = host_backend()
    ws = be.issue_workspace(mkdir_private("ws"))
    seen = []
    real = subprocess.Popen

    class Spy(real):
        def __init__(self, args, **kw):
            seen.append((list(args), kw))
            super().__init__(args, **kw)
    code = ("import os,sys;sys.stdout.write(str((os.getpid(),os.getpgrp(),os.getsid(0),os.getppid())));"
            "sys.stdout.write('|'+repr(os.read(0,10)));sys.exit(7)")
    subprocess.Popen = Spy
    try:
        h = be.launch(py(code), ws, None, "unrestricted")
    finally:
        subprocess.Popen = real
    LIVE.append(h.pid)
    info = be.wait(h, 30)
    C.check("exit code", (info.exit_code, info.signaled), (7, False))
    out = output_of(be, h)
    pid, pgid, sid, _ppid = eval(out.split("|")[0])  # noqa: S307 - our own child's tuple
    C.check("own session and group (leader)", (pid == h.pid, pgid == pid, sid == pid, pgid != os.getpgrp()), (True,) * 3 + (True,))
    C.check("stdin is /dev/null", out.split("|")[1], "b''")
    args, kw = seen[0]
    C.check("argv unchanged, no shell, fds closed", (args, kw.get("shell"), kw.get("close_fds"), kw.get("start_new_session")),
            (list(spec().argv) and [sys.executable, "-I", "-c", code], None, True, True))
    C.check("the state after the exit", (be.inspect(h).state, be.inspect(h).exit_code), ("exited", 7))


@case("B4 the workspace and the workdir: only a workspace this backend issued; a workdir that escapes through a symlink is refused")
def _():
    be, other = host_backend(), host_backend()
    ws = be.issue_workspace(mkdir_private("ws"))
    foreign = other.issue_workspace(mkdir_private("ws"))
    C.check("a workspace issued by another backend", reason_of(lambda: be.launch(spec(), foreign, None, "unrestricted")), ("ownership_mismatch", "foreign_workspace"))
    C.check("a string is not a workspace", reason_of(lambda: be.launch(spec(), ws.path, None, "unrestricted")), ("ownership_mismatch", "foreign_workspace"))
    os.mkdir(os.path.join(ws.path, "sub"))
    os.symlink(ROOT, os.path.join(ws.path, "esc"))
    C.check("symlink escape", reason_of(lambda: be.launch(spec(workdir="esc"), ws, None, "unrestricted")), ("fs_unsafe_path", "workdir_escape"))
    C.check("missing workdir", reason_of(lambda: be.launch(spec(workdir="nope"), ws, None, "unrestricted")), ("fs_unsafe_path", "workdir_missing"))
    h = be.launch(py("import os;print(os.getcwd())", workdir="sub"), ws, None, "unrestricted")
    be.wait(h, 30)
    C.check("a real subdirectory works", output_of(be, h).strip().endswith("/sub"), True)
    for bad in ("/", os.path.join(ROOT, "nonexistent"), os.path.join(ws.path, "sub", "..", "..")):
        C.check("issue_workspace refuses %s" % os.path.basename(bad), reason_of(lambda: be.issue_workspace(bad))[0], "fs_unsafe_path")
    gw = mkdir_private("gw")
    os.chmod(gw, 0o777)
    C.check("a group/other-writable workspace root is refused", reason_of(lambda: be.issue_workspace(gw)), ("fs_unsafe_path", "mode"))


@case("B5 grants must be declared by the spec; the spec must fit the lease; a protocol with grants needs them")
def _():
    be = host_backend(lease_budget=100)
    ws = be.issue_workspace(mkdir_private("ws"))
    prepared = host_prep(["TOKEN_A=env:X"], {"X": "v"})
    C.check("a grant the spec did not declare", reason_of(lambda: be.launch(py("pass", required_credential_names=["OTHER"], stdin_protocol="bootstrap"), ws, prepared, "unrestricted")),
            ("grant_not_declared", None))
    C.check("the timeout beyond the lease budget (refused before anything exists)", invalid(lambda: be.launch(py("pass", timeout_s=101), ws, None, "unrestricted")), "timeout_over_lease")
    C.check("bootstrap protocol without grants", invalid(lambda: be.launch(py("pass", stdin_protocol="bootstrap"), ws, None, "unrestricted")), "stdin_protocol")
    C.check("grants under the `none` protocol", invalid(lambda: be.launch(py("pass", required_credential_names=["TOKEN_A"]), ws, prepared, "unrestricted")), "stdin_protocol")
    C.check("nothing was started or created by the refusals", (os.listdir(be.scratch_root), be.live()), ([], []))
    be2 = host_backend(lease_budget=None)
    ws2 = be2.issue_workspace(mkdir_private("ws"))
    C.check("an unknown lease budget refuses", invalid(lambda: be2.launch(py("pass"), ws2, None, "unrestricted")), "lease_budget_unknown")
    be3 = host_backend(lease_budget=lambda: 5)
    C.check("a callable budget is read at launch", invalid(lambda: be3.launch(py("pass", timeout_s=6), be3.issue_workspace(mkdir_private("ws")), None, "unrestricted")), "timeout_over_lease")
    C.check("limits are checked against 9.1 even though the host cannot enforce them", invalid(lambda: be.launch(py("pass"), ws, None, "unrestricted", B.Limits(pids=1))), "pids")


@case("B6 one active worker per workspace (AC-2.5); a second launch is refused until the first has exited")
def _():
    be = host_backend()
    ws = be.issue_workspace(mkdir_private("ws"))
    h = be.launch(py("import time;time.sleep(60)"), ws, None, "unrestricted")
    LIVE.append(h.pid)
    C.check("second launch", reason_of(lambda: be.launch(py("pass"), ws, None, "unrestricted")), ("capability_unavailable", "workspace_busy"))
    rep = be.cancel(h)
    C.check("cancelled", rep.verified or sys.platform == "darwin", True)
    h2 = be.launch(py("pass"), ws, None, "unrestricted")
    be.wait(h2, 30)
    C.check("after the exit the workspace is free again", True, True)


@case("B7 wait: a worker that outlives the timeout is `timeout`, still running, and still cancellable")
def _():
    be = host_backend()
    ws = be.issue_workspace(mkdir_private("ws"))
    h = be.launch(py("import time;time.sleep(60)"), ws, None, "unrestricted")
    LIVE.append(h.pid)
    C.check("timeout", reason_of(lambda: be.wait(h, 0.3)), ("timeout", None))
    C.check("state running", be.inspect(h).state, "running")
    be.cancel(h)
    C.check("state after cancel", be.inspect(h).state, "exited")


@case("B8 cancel: verified group termination (the leader and its group), idempotent, never signals what it did not launch")
def _():
    be = host_backend()
    ws = be.issue_workspace(mkdir_private("ws"))
    pidfile = os.path.join(ROOT, uniq("pids"))
    code = ("import os,subprocess,sys,time\n"
            "c=subprocess.Popen(['sleep','60'])\n"
            "open(%r,'w').write(str(c.pid))\n"
            "time.sleep(60)\n") % pidfile
    h = be.launch(py(code), ws, None, "unrestricted")
    LIVE.append(h.pid)
    deadline = time.time() + 20
    while not os.path.exists(pidfile) and time.time() < deadline:
        time.sleep(0.02)
    grand = int(open(pidfile).read())
    C.check("grandchild alive and in the worker's group", (os.getpgid(grand) == h.pid), True)
    rep = be.cancel(h)
    gone = False
    for _i in range(100):
        try:
            os.kill(grand, 0)
        except ProcessLookupError:
            gone = True
            break
        except PermissionError:
            break
        time.sleep(0.05)
    C.check("the whole group is gone (leader and grandchild)", (gone, be.inspect(h).state), (True, "exited"))
    if sys.platform == "darwin":
        C.check("macOS: the remainder is unverified, so the report is NOT verified (plan 3: blocks release)",
                (rep.verified, rep.code, rep.detail.get("reason")), (False, "termination_unverified", "remainder_unverified"))
    else:
        C.check("Linux: verified (group gone); a setsid escape stays undetectable and is stated", (rep.verified, rep.code, rep.detail.get("caveat")),
                (True, None, "setsid_escape_undetected"))
    rep2 = be.cancel(h)
    C.check("idempotent after exit", (rep2.verified or sys.platform == "darwin", rep2.detail.get("already_exited")), (True, True))
    # a handle this backend did not issue: refused before any signal; the legitimate worker is untouched
    other = host_backend()
    ws2 = other.issue_workspace(mkdir_private("ws"))
    live = be.launch(py("import time;time.sleep(60)"), be.issue_workspace(mkdir_private("ws")), None, "unrestricted")
    LIVE.append(live.pid)
    stolen = other.launch(py("import time;time.sleep(60)"), ws2, None, "unrestricted")
    LIVE.append(stolen.pid)
    C.check("cancel with a foreign handle", reason_of(lambda: be.cancel(stolen)), ("ownership_mismatch", "foreign_handle"))
    C.check("wait and inspect with a foreign handle", (reason_of(lambda: be.wait(stolen, 1))[0], reason_of(lambda: be.inspect(stolen))[0]),
            ("ownership_mismatch", "ownership_mismatch"))
    os.kill(stolen.pid, 0)
    os.kill(live.pid, 0)
    C.check("both processes still alive", True, True)
    be.cancel(live)
    other.cancel(stolen)


reap()


@case("B9 the host backend needs no Docker runtime: its store identity is a node-local marker no registered runtime can carry, and the backend tracks its worker with no daemon, no client and no fence")
def _():
    from forgeworker import runtime as R
    ident = H.HOST_IDENTITY
    C.check("the marker fills the store's three NOT NULL columns with non-empty text", all(isinstance(v, str) and v.strip() for v in (ident.runtime_id, ident.daemon_id, ident.endpoint)), True)
    C.check("it is not a registrable runtime id (a runtime id is one safe path component without a colon)", reason_of(lambda: R.Runtime(ROOT, ident.runtime_id)), ("fs_unsafe_path", "bad_id"))
    events = []
    be = host_backend(run_id="run-b9", attempt_id="att-b9", track=lambda *a: events.append(a[:3]))
    h = be.launch(py("print('no docker here')"), be.issue_workspace(mkdir_private("ws")), None, "unrestricted")
    C.check("launch and exit need nothing but the process: the obligation events came from the backend alone", ([e[0] for e in events], be.wait(h, 30).exit_code), (["intend", "created"], 0))
    be.cancel(h)






# ═══ C. the container backend against the fake daemon, through a REAL fence ═══════════════════════════
DELETE = object()


def set_path(obj, path, value):
    for p in path[:-1]:
        obj = obj[p]
    if value is DELETE:
        obj.pop(path[-1], None)
    elif callable(value):
        obj[path[-1]] = value(obj.get(path[-1]))
    else:
        obj[path[-1]] = value


def cmode(cfg):
    """The mode of a shipped-code container (probe, relay, forwarder), or None."""
    cmd = cfg.get("Cmd") or []
    return cmd[5] if len(cmd) >= 8 and cmd[:4] == [CB.PY, "-I", "-S", "-c"] else None


def mib(text):
    m = re.search(r"size=(\d+)m", text)
    return int(m.group(1)) * 1024 * 1024 if m else None


class Kernel:
    """What the process INSIDE a container would observe: an honest model of a Linux kernel under Docker that honours the create
    arguments, plus `tamper` (path -> value or DELETE, applied last): a daemon that accepts the arguments and runs the process
    otherwise. The backend never sees this object; it only reads the report the "container" prints."""

    def __init__(self):
        self.tamper = {}
        self.answers = {}              # "host:port" -> result
        self.exit_code = 0
        self.stale = False             # a report that answers another challenge
        self.garbage = None            # raw bytes instead of the report
        self.gateway = "172.17.0.1"
        self.observed = []             # (mode, container name) per report
        self.egress_tamper = {}        # WF-008C: path inside the probe's `egress` observation -> value
        self.ready_tamper = {}         # WF-008C: mode (relay|forward) -> {path inside the readiness line: value}
        self.relay_log = []            # WF-008C: JSON records the relay prints after its readiness line

    def ready(self, c, mode, conf):
        """The readiness line of a relay or forwarder: what its own kernel would show it under these create arguments."""
        cfg, hc = c["Config"], c["HostConfig"]
        uid, _, gid = str(cfg.get("User") or "0").partition(":")
        uid, gid = int(uid), int(gid or uid)
        caps = "0000000000000000" if "ALL" in (hc.get("CapDrop") or []) else "00000000a80425fb"
        rep = {"binding_digest": conf["binding_digest"], "policy_digest": conf["policy_digest"],
               "obs": {"uid": uid, "euid": uid, "gid": gid, "groups": [gid],
                       "status": {k: caps for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")} | {
                           "NoNewPrivs": "1" if "no-new-privileges" in (hc.get("SecurityOpt") or []) else "0", "Seccomp": "2"},
                       "root_write_errno": 30 if hc.get("ReadonlyRootfs") else 0, "pids_max": hc.get("PidsLimit"), "memory_max": hc.get("Memory"),
                       "ttl_s": conf["ttl_s"], "nameservers": ["127.0.0.11"]}}
        for path, value in self.ready_tamper.get(mode, {}).items():
            set_path(rep, path, value)
        return rep

    def egress(self, fake, c, params):
        """What a worker-uid probe in the pod sees of the enforcement plane: the honest answer follows from the create arguments (an
        `/egress` bind is visible, the socket only through it) and from a forwarder in THIS pod plus a relay, both running."""
        hc = c["HostConfig"]
        sid = (hc.get("NetworkMode") or "")[len("container:"):]
        has_dir = any(b.split(":")[1] == "/egress" for b in hc.get("Binds") or [])

        def running(mode, pred):
            return any(o["State"]["Running"] and cmode(o["Config"]) == mode and pred(o) for o in fake.containers.values())
        fwd = running("forward", lambda o: o["HostConfig"].get("NetworkMode") == "container:" + sid)
        relay = running("relay", lambda o: True)
        up = fwd and relay
        eg = {"udp": {"%s:%s" % tuple(t): "unreachable" for t in params.get("udp_targets", [])}, "egress_dir": has_dir,
              "relay_socket": "connected" if has_dir else "errno:2",
              "proxy": {"deny_host": "403" if up else "unreachable", "deny_ip": "403" if up else "unreachable", "deny_port": "403" if up else "unreachable",
                        "deny_method": "405" if up else "unreachable", "sni_mismatch": "refused:SSLEOFError" if up else "refused:unreachable",
                        "positive": "ok" if up else "refused:unreachable"}}
        for path, value in self.egress_tamper.items():
            set_path(eg, path, value)
        return eg

    def observe(self, fake, c, mode, params):
        cfg, hc = c["Config"], c["HostConfig"]
        uid, _, gid = str(cfg.get("User") or "0").partition(":")
        uid, gid = int(uid), int(gid or uid)
        caps = "0000000000000000" if "ALL" in (hc.get("CapDrop") or []) else "00000000a80425fb"
        tm = (hc.get("Tmpfs") or {}).get("/tmp", "")
        mounts = [{"mp": "/", "fstype": "overlay", "source": "overlay", "opts": "ro,relatime"}, {"mp": "/proc", "fstype": "proc", "source": "proc", "opts": "rw"},
                  {"mp": "/dev", "fstype": "tmpfs", "source": "tmpfs", "opts": "rw"}, {"mp": "/dev/pts", "fstype": "devpts", "source": "devpts", "opts": "rw"},
                  {"mp": "/sys", "fstype": "sysfs", "source": "sysfs", "opts": "ro"}, {"mp": "/sys/fs/cgroup", "fstype": "cgroup2", "source": "cgroup", "opts": "ro"},
                  {"mp": "/etc/hosts", "fstype": "ext4", "source": "/dev/vda", "opts": "rw"}, {"mp": "/etc/resolv.conf", "fstype": "ext4", "source": "/dev/vda", "opts": "rw"},
                  {"mp": "/tmp", "fstype": "tmpfs", "source": "tmpfs", "opts": "rw,nosuid,noexec"}]
        for path in sorted(p for p in (hc.get("Tmpfs") or {}) if p != "/tmp"):
            mounts.append({"mp": path, "fstype": "tmpfs", "source": "tmpfs", "opts": "rw,nosuid,noexec"})
        for b in hc.get("Binds") or []:
            vol, dest = b.split(":")[:2]
            mounts.append({"mp": dest, "fstype": "ext4", "source": "/var/lib/docker/volumes/%s/_data" % vol, "opts": "rw"})
        mode_net = hc.get("NetworkMode")
        probes = {}
        targets = [tuple(t) for t in params.get("targets", [])]
        if mode == "preflight":
            targets += [(self.gateway, 2375), (self.gateway, 2376)]
        for host, port in targets:
            key = "%s:%s" % (host, port)
            if mode_net == "none" or (mode_net or "").startswith("container:"):
                probes[key] = "unresolved" if host.endswith(".internal") else "unreachable"
            else:
                probes[key] = "timeout"
            probes[key] = self.answers.get(key, probes[key])
        net = {"probes": probes}
        if mode == "preflight":
            net["gateway"] = self.gateway
        else:
            pod = None
            if params.get("pod_port"):
                sid = (mode_net or "")[len("container:"):]
                sb = fake.containers.get(sid)
                ok = False
                if sb is not None and sb["State"]["Running"]:
                    cmd = sb["Config"].get("Cmd") or []
                    ok = len(cmd) >= 8 and cmd[5] == "sandbox" and json.loads(cmd[7]).get("port") == params["pod_port"]
                pod = "connected" if ok else "unreachable"
            bridge = mode_net not in ("none",) and not (mode_net or "").startswith("container:")
            net.update({"ifaces": ["eth0", "lo"] if bridge else ["lo"], "loopback": "connected", "pod": pod})
        obs = {"net": net}
        if mode == "egress":
            obs["egress"] = self.egress(fake, c, params)
        if mode != "preflight":
            obs.update({
                "ids": {"uid": uid, "euid": uid, "gid": gid, "egid": gid, "groups": [gid]},
                "status": {"CapInh": caps, "CapPrm": caps, "CapEff": caps, "CapBnd": caps, "CapAmb": caps,
                           "NoNewPrivs": "1" if "no-new-privileges" in (hc.get("SecurityOpt") or []) else "0", "Seccomp": "2"},
                "apparmor": {"enabled": "Y", "current": "docker-default (enforce)"},
                "root": {"write_errno": 30 if hc.get("ReadonlyRootfs") else 0},
                "tmp": {"mode": 0o700, "uid": uid, "gid": gid, "size": mib(tm)},
                "mounts": mounts,
                "cgroup": {"memory_max": hc.get("Memory"), "swap_max": (hc.get("MemorySwap") or 0) - (hc.get("Memory") or 0), "pids_max": hc.get("PidsLimit"),
                           "cpu_max": "%d 100000" % (hc.get("NanoCpus", 0) // 10000)},
                "sockets": [], "env": [e.split("=")[0] for e in cfg.get("Env") or []] + ["HOSTNAME"],
                "pid1": "/sbin/docker-init -- python3" if hc.get("Init") else "python3"})
        for path, value in self.tamper.items():
            if path[0] in obs:
                set_path(obs, path, value)
        self.observed.append((mode, c["Name"]))
        return obs


class KFake(FD.FakeDocker):
    """The fake daemon whose containers run the probe: the attach stream carries the report the kernel model produces."""

    def __init__(self, path, kernel):
        super().__init__(path)
        self.kernel = kernel
        self.configs = []                       # every container configuration ever created
        self.create_hook = None                 # fn(container dict): the daemon "deviating" from the arguments at create time
        self.start_hook = None                  # fn(container dict) after a start
        self.anon_image = None                  # containers of this image get an anonymous volume (a Config.Volumes declaration)
        self.keep_anon = False                  # a daemon that ignores v=1

    def _container_create(self, name, cfg):
        res = super()._container_create(name, cfg)
        if res[0] == 201:
            self.configs.append(json.loads(json.dumps(cfg)))
            c = self.containers[json.loads(res[2])["Id"]]
            if self.anon_image and cfg.get("Image") == self.anon_image:
                vol = "anon" + c["Id"][:12]
                self._volume_create({"Name": vol})
                c["Mounts"] = [{"Type": "volume", "Name": vol, "Destination": "/var/lib/postgresql/data"}]
                c["_anon"] = [vol]
            if self.create_hook:
                self.create_hook(c)
        return res

    def _route(self, method, path, version, query, headers, body, entry):
        m = re.fullmatch(r"/containers/([0-9a-f]{12,64})", path) if method == "DELETE" else None
        c = self._find_container(m.group(1)) if m else None
        res = super()._route(method, path, version, query, headers, body, entry)
        if c is not None and res[0] == 204 and not self.keep_anon and (query.get("v") or [""])[0] in ("1", "true"):
            for v in c.get("_anon", []):
                self.volumes.pop(v, None)
        return res

    def _hijack(self, conn, entry, h):
        with self.lock:
            c = self.containers[h.cid]
            cmd = c["Config"].get("Cmd") or []
            probe = len(cmd) >= 8 and cmd[:4] == [CB.PY, "-I", "-S", "-c"] and cmd[5] in ("profile", "sandbox", "preflight", "egress", "relay", "forward")
            if probe and cmd[5] in ("relay", "forward"):          # WF-008C: the readiness line, then (the relay) its connection log
                mode, challenge, conf = cmd[5], cmd[6], json.loads(cmd[7])
                c["_probe"] = mode
                line = dict(self.kernel.ready(c, mode, conf), challenge=challenge, mode=mode)
                payload = json.dumps(line).encode() + b"\n"
                if mode == "relay":
                    payload += b"".join(json.dumps(r).encode() + b"\n" for r in self.kernel.relay_log)
            elif probe:
                mode, challenge, params = cmd[5], cmd[6], json.loads(cmd[7])
                c["_probe"] = mode
                k = self.kernel
                if k.garbage is not None:
                    payload = k.garbage
                else:
                    line = json.dumps({"challenge": "stale" if k.stale else challenge, "mode": mode, "obs": k.observe(self, c, mode, params)})
                    payload = line.encode() + b"\n"
        if not probe:
            return super()._hijack(conn, entry, h)
        conn.sendall(("HTTP/1.1 101 UPGRADED\r\nContent-Type: application/vnd.docker.raw-stream\r\nConnection: Upgrade\r\nUpgrade: tcp\r\n"
                      "Api-Version: %s\r\n\r\n" % self.api_version).encode())
        entry["responded"] = True
        step = max(1, len(payload) // 3)
        for i in range(0, len(payload), step):                       # several frames: the reader must reassemble
            conn.sendall(self.frame(1, payload[i:i + step]))

    def _container_start(self, cid):
        super()._container_start(cid)
        c = self.containers[cid]
        if c.get("_probe") in ("profile", "preflight", "egress"):
            self._exit(c, self.kernel.exit_code)
        if self.start_hook:
            self.start_hook(c)


class CRig:
    def __init__(self, profile="trusted_development", run="run-t12", attempt="att-1", kernel=None, lease_budget=3600, runtime_id="rt-1", share=None, egress=False):
        self.shared = share is not None
        self.kernel = share.kernel if share else (kernel or Kernel())
        self.fake = share.fake if share else KFake(os.path.join(SOCKDIR, uniq("c")), self.kernel)
        if not share:
            self.fake.start()
        self.image_id = share.image_id if share else self.fake.add_image()
        self.image = IM.VerifiedImage(image_id=self.image_id, user="10001:10001", volumes=("/var/lib/data",), provenance={})
        self.runs = os.path.join(ROOT, uniq("runs"))
        os.makedirs(self.runs, mode=0o700)
        self.clock = FakeClock()
        self.lease_ok = True
        self.epoch = ["e1"]
        self.fence = F.Fence(self.runs, run, attempt, clock=self.clock, roles=F.ProcessRoles(), sleeper=lambda s: self.clock.advance(1.0),
                             allow_sticky=True, lease_reader=lambda: F.LeaseStatus(self.lease_ok, 10 ** 6), binding_reader=lambda: "D1", node_digest="D1",
                             daemon_epoch=lambda: self.epoch[0], continuity=lambda: None, seal_recorder=lambda *a: None)
        self.fence.become_controller()
        self.fence.client = T.docker_client(self.fake.path, clock=self.clock, timeouts=self.fence.timeouts, **self.fence.hooks())
        self.fence.client.negotiate()
        self.events = []
        self.profile = profile
        self.egress_image = IM.VerifiedImage(image_id=self.fake.add_image(), user="10002:10002", volumes=(), provenance={}) if egress else None
        self.be = CB.ContainerBackend(self.fence, image=self.image, epoch=lambda: self.epoch[0], label=profile, lease_budget=lease_budget,
                                      runtime_id=runtime_id, track=lambda *a: self.events.append(a), closure_check=lambda: None, continuity_check=lambda: None,
                                      egress_image=self.egress_image)

    def workspace(self):
        nonce = uniq("n").encode().hex().ljust(32, "0")[:32]
        run8 = W.run8_of(self.fence.run_id)
        vols = {}
        for kind in ("ws", "in", "out"):
            name = "wf-%s-%s-%s" % (kind, run8, nonce)
            labels = {"wf.run": self.fence.run_id, "wf.attempt": self.fence.attempt_id, "wf.nonce": nonce, "wf.kind": kind}
            out = self.fake._volume_create({"Name": name, "Labels": labels})[3]
            vols[kind] = {"name": name, "created_at": json.loads(out)["CreatedAt"]}
        return W.Workspace(run8, nonce, vols, "a" * 40, 1, "sha1", self.image_id)

    def prepared(self, **env):
        env = env or {"SRC_TOKEN": "granted-synthetic-secret"}
        p = CR.prepare(["API_TOKEN=env:%s" % k for k in env][:1], declared=("API_TOKEN",), profile="trusted_development", network_policy="none",
                       run_id=self.fence.run_id, attempt_id=self.fence.attempt_id, environ=env, timeout=0.3,
                       authorization={"authorized_by": "operator", "scope": "t", "time": "2026-12-08T00:00:00Z"})
        p._exposed = set(p.names)               # the exposure records are T13's (T9 pins the refusal without them)
        return p

    def mutating(self, regex=None):
        return [r for r in self.fake.seen() if r["method"] in ("POST", "PUT", "DELETE") and "/wait" not in r["path"]
                and (regex is None or re.search(regex, r["path"]))]

    def journal(self, ev="may_execute"):
        return [e for e in self.fence.read_journal() if e.get("ev") == ev]

    def close(self):
        self.be.close()
        self.fence.close()
        if not self.shared:
            self.fake.stop()


def ops_seen(rig):
    return [(r["method"], re.sub(r"[0-9a-f]{64}", "<id>", r["path"])) for r in rig.mutating()]


def py_spec(**kw):
    kw.setdefault("argv", ["/usr/local/bin/python3", "-c", "print(1)"])
    return spec(**kw)


# ── C0. data pins ────────────────────────────────────────────────────────────────────────────────────
@case("C0 the backend as data: resource kinds with scope and identity (AC-2.1), the configuration key list (AC-5.5), the matrix (AC-1.1), plan 11's destinations")
def _():
    C.check("resource kinds", sorted(CB.RESOURCES), ["anon_volume", "network", "sandbox", "selftest", "service", "worker"])
    C.true("each has a kind, a scope and an identity", all(set(v) == {"kind", "scope", "identity"} and all(v.values()) for v in CB.RESOURCES.values()))
    C.check("config keys", sorted(CB.CONFIG_KEYS), sorted(["Image", "User", "Cmd", "Labels", "HostConfig", "NetworkDisabled", "Env", "Entrypoint", "WorkingDir", "Tty",
                                                          "OpenStdin", "StdinOnce", "AttachStdin"]))
    C.check("host config keys: no Devices, CapAdd, PidMode, UsernsMode, Dns, ExtraHosts, PublishAllPorts, VolumesFrom, Links, Ulimits, Sysctls",
            sorted(CB.HOST_CONFIG_KEYS & {"Devices", "CapAdd", "PidMode", "IpcMode", "UTSMode", "UsernsMode", "Dns", "ExtraHosts", "PublishAllPorts",
                                          "VolumesFrom", "Links", "Ulimits", "Sysctls", "Mounts", "CgroupParent", "Runtime", "StorageOpt"}), [])
    rig = CRig()
    C.check("declares the §3 properties as data (policy.GUARANTEES)", (rig.be.name, rig.be.enforced), ("container", frozenset(P.GUARANTEES)))
    C.check("the §11 denylist (preflight): metadata v4/v6, Lima host, Docker host aliases, at the daemon ports",
            sorted(CB.PREFLIGHT_TARGETS), sorted([("169.254.169.254", 80), ("fd00:ec2::254", 80), ("192.168.5.2", 2375), ("192.168.5.2", 2376),
                                                  ("host.docker.internal", 2375), ("host.docker.internal", 2376), ("host.lima.internal", 2375), ("host.lima.internal", 2376)]))
    C.true("none/run-local also forbid the public internet; the preflight does not (unrestricted allows it)",
           set(CB.EXTERNAL_TARGETS) <= set(CB.FORBIDDEN_TARGETS) and not set(CB.EXTERNAL_TARGETS) & set(CB.PREFLIGHT_TARGETS))
    cfg = CB.profile_config(rig.image_id, labels={}, cmd=["x"])
    hc = cfg["HostConfig"]
    C.check("the §9.1 profile", (cfg["User"], hc["CapDrop"], hc["SecurityOpt"], hc["ReadonlyRootfs"], hc["PidsLimit"], hc["Memory"], hc["MemorySwap"], hc["NanoCpus"],
                                hc["Init"], hc["RestartPolicy"], hc["LogConfig"], hc["PortBindings"], hc["Privileged"], hc["NetworkMode"], cfg["NetworkDisabled"]),
            ("10001:10001", ["ALL"], ["no-new-privileges"], True, 16, 4 * 1024 ** 3, 4 * 1024 ** 3, 2 * 10 ** 9, True, {"Name": "no"}, {"Type": "none"}, {}, False,
             "none", True))
    C.check("limits reach the configuration only as numbers inside the bounds", CB.profile_config(rig.image_id, labels={}, cmd=["x"], limits=B.Limits(pids=64, memory=512 * 1024 ** 2, cpus=0.5, tmp=32 * 1024 ** 2),
                                                                                             pids=64)["HostConfig"]["PidsLimit"], 64)
    C.check("an out-of-bounds limit never reaches a configuration", invalid(lambda: CB.profile_config(rig.image_id, labels={}, cmd=["x"], limits=B.Limits(pids=5000))), "pids")
    rig.close()



# ── C1. the judge: observations in, problems out ─────────────────────────────────────────────────────
def honest(net="none", **kw):
    """An honest observation of a worker-profile container, from the model (no daemon)."""
    k = Kernel()
    rig_cfg = CB.profile_config("sha256:" + "0" * 64, labels={}, cmd=["x"], net="none" if net == "none" else "container:" + "a" * 64, pids=512)
    c = {"Config": rig_cfg, "HostConfig": rig_cfg["HostConfig"], "Name": "/x", "State": {"Running": True}}
    fk = type("F", (), {"containers": {"a" * 64: {"Config": {"Cmd": [CB.PY, "-I", "-S", "-c", "s", "sandbox", "c", json.dumps({"port": 4242})]},
                                                 "State": {"Running": True}}}})()
    return k.observe(fk, c, "profile", {"targets": CB.FORBIDDEN_TARGETS, "pod_port": 4242 if net == "pod" else None})


def problems(obs, **kw):
    return sorted({p["check"] for p in CB.judge(obs, CB.Expect(**kw))})


@case("C1 judge: an honest observation holds; every deviation the kernel can show is named; an unobserved fact is a problem (fail closed)")
def _():
    C.check("honest, none", problems(honest()), [])
    C.check("honest, pod (with its positive control)", problems(honest("pod"), net="pod"), [])
    C.check("not an object", CB.judge(None, CB.Expect())[0]["check"], "observation")
    cases = [
        ("uid 0", {("ids", "uid"): 0}, "uid"), ("euid 0", {("ids", "euid"): 0}, "uid"), ("gid 0", {("ids", "gid"): 0}, "gid"),
        ("an extra group", {("ids", "groups"): [10001, 0]}, "groups"),
        ("CapEff", {("status", "CapEff"): "0000000000000400"}, "caps"), ("CapBnd", {("status", "CapBnd"): "00000000a80425fb"}, "caps"),
        ("CapAmb", {("status", "CapAmb"): "1"}, "caps"), ("CapInh", {("status", "CapInh"): "1"}, "caps"), ("CapPrm", {("status", "CapPrm"): "1"}, "caps"),
        ("caps unreadable", {("status", "CapEff"): None}, "caps"),
        ("no_new_privs 0", {("status", "NoNewPrivs"): "0"}, "no_new_privs"), ("seccomp off", {("status", "Seccomp"): "0"}, "seccomp"),
        ("apparmor unconfined", {("apparmor", "current"): "unconfined"}, "apparmor"),
        ("a writable root", {("root", "write_errno"): 0}, "root_readonly"), ("root write error is something else", {("root", "write_errno"): 13}, "root_readonly"),
        ("tmp mode", {("tmp", "mode"): 0o755}, "tmp"), ("tmp owner", {("tmp", "uid"): 0}, "tmp"), ("tmp size", {("tmp", "size"): 1 << 30}, "tmp"),
        ("tmp not tmpfs", {("mounts",): [m for m in honest()["mounts"] if m["mp"] != "/tmp"]}, "tmp_mount"),
        ("a host bind", {("mounts",): honest()["mounts"] + [{"mp": "/host", "fstype": "ext4", "source": "/", "opts": "rw"}]}, "mounts"),
        ("HOME mounted", {("mounts",): honest()["mounts"] + [{"mp": "/home/op", "fstype": "ext4", "source": "/Users/op", "opts": "rw"}]}, "mounts"),
        ("the Docker socket mounted", {("mounts",): honest()["mounts"] + [{"mp": "/run/docker.sock", "fstype": "ext4", "source": "/var/run/docker.sock", "opts": "rw"}]}, "mounts"),
        ("mounts unobserved", {("mounts",): None}, "mounts"),
        ("memory", {("cgroup", "memory_max"): 8 * 1024 ** 3}, "cgroup_memory"), ("unlimited memory", {("cgroup", "memory_max"): "max"}, "cgroup_memory"),
        ("swap", {("cgroup", "swap_max"): "max"}, "cgroup_swap"), ("pids", {("cgroup", "pids_max"): "max"}, "cgroup_pids"),
        ("cpu", {("cgroup", "cpu_max"): "max 100000"}, "cgroup_cpu"), ("cpu unreadable", {("cgroup", "cpu_max"): None}, "cgroup_cpu"),
        ("cgroup unobserved", {("cgroup",): None}, "cgroup_memory"),
        ("a docker socket path", {("sockets",): ["/var/run/docker.sock"]}, "docker_socket"), ("sockets unobserved", {("sockets",): None}, "docker_socket"),
        ("ssh agent in env", {("env",): ["PATH", "SSH_AUTH_SOCK"]}, "env"), ("a token in env", {("env",): ["PATH", "GITHUB_TOKEN"]}, "env"),
        ("no init", {("pid1",): "python3 -c x"}, "init"),
        ("an interface besides lo", {("net", "ifaces"): ["eth0", "lo"]}, "net_interfaces"),
        ("positive control failed (loopback)", {("net", "loopback"): "unreachable"}, "net_positive_control"),
        ("external 1.1.1.1 connects", {("net", "probes", "1.1.1.1:443"): "connected"}, "net_forbidden"),
        ("a refusal is an answer", {("net", "probes", "192.168.5.2:2375"): "refused"}, "net_forbidden"),
        ("a timeout is not isolation", {("net", "probes", "169.254.169.254:80"): "timeout"}, "net_forbidden"),
        ("a probe that never ran", {("net", "probes", "8.8.8.8:53"): DELETE}, "net_forbidden"),
        ("network unobserved", {("net",): None}, "net"),
    ]
    for desc, tamper, want in cases:
        obs = honest()
        for path, value in tamper.items():
            set_path(obs, path, value)
        C.check("%s -> %s" % (desc, want), want in problems(obs), True)
    obs = honest("pod")
    obs["net"]["pod"] = "unreachable"
    C.check("pod: the sandbox listener not reached (joined the wrong namespace) -> positive control", "net_positive_control" in problems(obs, net="pod"), True)
    C.check("a bridge: nothing is judged about the network", problems(honest(), net="bridge"), [])
    C.check("the sandbox's own profile: 16 pids, no probes demanded", problems(dict(honest(), cgroup=dict(honest()["cgroup"], pids_max=16)), pids=16, targets=()), [])
    C.check("custom limits are judged against what was asked", problems(honest(), limits=B.Limits(pids=64)), ["cgroup_pids"])


# ── C2. the probe script ─────────────────────────────────────────────────────────────────────────────
@case("C1b judge, as the REAL daemon shows a container (T14): its read-only init mount, the verified image's own env names and DOWN fallback tunnel devices are not problems; nothing else is relaxed")
def _():
    obs = honest()
    init_ro = {"mp": "/usr/sbin/docker-init", "opts": "ro,relatime", "fstype": "overlay", "source": "overlay"}
    C.check("the daemon's docker-init mount, read-only, at its exact path", problems(dict(obs, mounts=obs["mounts"] + [init_ro])), [])
    C.check("the same path read-write is a stray mount", problems(dict(obs, mounts=obs["mounts"] + [dict(init_ro, opts="rw,relatime")])), ["mounts"])
    C.check("another path is a stray mount", problems(dict(obs, mounts=obs["mounts"] + [dict(init_ro, mp="/usr/sbin/docker-init2")])), ["mounts"])
    leaked = dict(obs, env=obs["env"] + ["PYTHON_VERSION", "PYTHON_SHA256"])
    C.check("a reserved-prefix name nobody declared is a leak", problems(leaked), ["env"])
    C.check("the image's own names (from its verified Config.Env) are not", problems(leaked, image_env=("PYTHON_VERSION", "PYTHON_SHA256")), [])
    C.check("a credential-like name is a leak even when the image claims it", problems(dict(obs, env=obs["env"] + ["API_TOKEN"]), image_env=("API_TOKEN",)), ["env"])
    C.check("an undeclared host variable is still a leak next to the image's names", problems(dict(leaked, env=leaked["env"] + ["PYTHONPATH"]), image_env=("PYTHON_VERSION", "PYTHON_SHA256")), ["env"])
    src = CB.probe_source()
    ns = {"__name__": "probe"}
    exec(compile(src.rsplit("\nmain()", 1)[0], "probe_script", "exec"), ns)          # the functions, without running main()
    files = {"/proc/net/dev": "h1\nh2\n  lo: 1\n tunl0: 0\n  gre0: 0\n eth0: 0\n", "/sys/class/net/lo/flags": "0x9\n", "/sys/class/net/tunl0/flags": "0x80\n",
             "/sys/class/net/gre0/flags": "0x80\n", "/sys/class/net/eth0/flags": "0x1003\n"}
    ns["read"] = lambda path, limit=0: files.get(path)
    C.check("only interfaces that are UP are reported (a DOWN fallback tunnel device carries nothing)", ns["ifaces"](), ["eth0", "lo"])
    C.check("all of them are available for the record", ns["ifaces"](False), ["eth0", "gre0", "lo", "tunl0"])
    del files["/sys/class/net/gre0/flags"]
    C.check("an interface whose flags cannot be read counts as up (fail closed)", ns["ifaces"](), ["eth0", "gre0", "lo"])


@case("C2 the shipped probe script: self-contained, no terminal or secrets, a JSON report with the challenge; unobservable facts fail the judge")
def _():
    src = CB.probe_source()
    C.check("size sane", 1000 < len(src.encode()) < CB.PROBE_MAX, True)
    C.check("no terminal, prompt or environment values", [w for w in ("isatty", "getpass", "input(", "environ[", "environ.get", "getenv") if w in src], [])
    C.check("no import of forgeworker or an adapter", [w for w in ("forgeworker", HARNESS, "subprocess") if w in src], [])
    env = {"PATH": "/usr/bin:/bin", "WF_PROBE_SECRET": "super-secret-value-123"}
    p = subprocess.run([sys.executable, "-I", "-S", "-c", src, "profile", "chal-1", json.dumps({"targets": [["127.0.0.1", 9]]})], env=env, capture_output=True,
                       timeout=60, stdin=subprocess.DEVNULL)
    C.check("exit 0, one line", (p.returncode, p.stdout.count(b"\n")), (0, 1))
    rep = json.loads(p.stdout)
    C.check("the report names mode and challenge", (rep["mode"], rep["challenge"]), ("profile", "chal-1"))
    C.check("env NAMES are reported, never values", ("WF_PROBE_SECRET" in rep["obs"]["env"], b"super-secret-value-123" in p.stdout), (True, False))
    C.check("the loopback positive control works on this host (the script's own listener)", rep["obs"]["net"]["loopback"], "connected")
    C.check("a destination that answers on this host is reported as such (the probe can see a success)", rep["obs"]["net"]["probes"]["127.0.0.1:9"] in ("refused", "connected"), True)
    C.check("this host is not a worker-profile container: the judge refuses it", len(CB.judge(rep["obs"], CB.Expect())) > 0, True)
    pre = subprocess.run([sys.executable, "-I", "-S", "-c", src, "preflight", "chal-2", json.dumps({"targets": [["127.0.0.1", 9]], "gateway": True})], env=env,
                         capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    prep = json.loads(pre.stdout)
    C.check("preflight mode: probes and the gateway key only", (sorted(prep["obs"]), sorted(prep["obs"]["net"]), prep["mode"]), (["net"], ["gateway", "probes"], "preflight"))
    sandbox = subprocess.Popen([sys.executable, "-I", "-S", "-c", src, "sandbox", "chal-3", json.dumps({"port": 0})], env=env, stdout=subprocess.PIPE,
                               stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        line = sandbox.stdout.readline()
        C.check("sandbox mode reports, then stays alive as the pod's anchor", (json.loads(line)["mode"], sandbox.poll()), ("sandbox", None))
    finally:
        os.killpg(sandbox.pid, signal.SIGKILL)
        sandbox.wait()


# ── C3. the runtime self-test ────────────────────────────────────────────────────────────────────────
@case("C3 selftest: a worker-profile container with `none`, observed from inside, judged, removed; every mutation journaled; tracked")
def _():
    rig = CRig()
    C.check("passes", rig.be.selftest(), True)
    C.check("the report was the container's", [m for m, _n in rig.kernel.observed], ["profile"])
    C.check("create, attach+start, remove: exactly these mutations, in order", ops_seen(rig),
            [("POST", "/containers/create"), ("POST", "/containers/<id>/attach"), ("POST", "/containers/<id>/start"), ("DELETE", "/containers/<id>")])
    C.check("every mutating request has its may_execute line (nothing bypassed the fence)", [e["op"] for e in rig.journal()],
            ["containers.create", "containers.attach", "containers.start", "containers.remove"])
    C.check("and an outcome", [e["outcome"] for e in rig.journal("outcome")], ["ok"] * 4)
    C.check("the daemon is clean afterwards", (rig.fake.containers, rig.fake.networks), ({}, {}))
    kinds = [(e[0], e[1]) for e in rig.events]
    C.check("tracked: intend, created, removed for the container", kinds, [("intend", "container"), ("created", "container"), ("removed", "container")])
    C.check("the created name is wf-self-<run8>-<nonce32>", re.fullmatch(r"wf-self-[0-9a-f]{8}-[0-9a-f]{32}", rig.events[0][2]) is not None, True)
    cfg = rig.fake.configs[0]
    hc = cfg["HostConfig"]
    C.check("created from the recorded image id, worker profile, no network, no ports, no binds",
            (cfg["Image"], cfg["User"], hc["CapDrop"], hc["SecurityOpt"], hc["ReadonlyRootfs"], hc["NetworkMode"], hc["PortBindings"], hc["Binds"], hc["Privileged"]),
            (rig.image_id, "10001:10001", ["ALL"], ["no-new-privileges"], True, "none", {}, [], False))
    C.check("image Config.Volumes shadowed by tmpfs", "/var/lib/data" in hc["Tmpfs"], True)
    C.check("labels: run, attempt, nonce, kind, runtime", sorted(cfg["Labels"]), ["wf.attempt", "wf.kind", "wf.nonce", "wf.run", "wf.runtime"])
    C.check("a fresh attempt: no GET by name before the create (acquisition is the native reservation, AC-2.2)",
            [r["path"] for r in rig.fake.seen("GET") if "/containers/" in r["path"] and "wf-self" in r["path"]], [])
    rig.close()


@case("C4 selftest: the verdict comes from INSIDE the container, not from the create arguments (a daemon that honours them and runs the process otherwise)")
def _():
    tampers = [("uid 0", {("ids", "uid"): 0, ("ids", "euid"): 0}, "uid"), ("a capability", {("status", "CapEff"): "0000000000000400"}, "caps"),
               ("a writable root", {("root", "write_errno"): 0}, "root_readonly"), ("seccomp off", {("status", "Seccomp"): "0"}, "seccomp"),
               ("no_new_privs ignored", {("status", "NoNewPrivs"): "0"}, "no_new_privs"), ("an extra host bind", {("mounts",): lambda cur: cur +
               [{"mp": "/Users", "fstype": "ext4", "source": "/Users", "opts": "rw"}]}, "mounts"), ("a network interface", {("net", "ifaces"): ["eth0", "lo"]}, "net_interfaces"),
               ("1.1.1.1 reachable", {("net", "probes", "1.1.1.1:443"): "connected"}, "net_forbidden"), ("the Docker socket", {("sockets",): ["/var/run/docker.sock"]}, "docker_socket"),
               ("memory limit not applied", {("cgroup", "memory_max"): "max"}, "cgroup_memory"), ("no loopback (probe machinery blind)", {("net", "loopback"): "unreachable"}, "net_positive_control")]
    for desc, tamper, want in tampers:
        k = Kernel()
        k.tamper = tamper
        rig = CRig(kernel=k)
        e = C.raises("%s: the self-test refuses" % desc, "backend_unavailable", rig.be.selftest)
        if e is not None:
            C.check("  %s: reason and the failed check" % desc, (e.detail["reason"], want in [p["check"] for p in e.detail["problems"]]), ("profile_unverified", True))
            hc = rig.fake.configs[0]["HostConfig"]
            C.check("  %s: the create arguments WERE right (so they could not have been the evidence)" % desc,
                    (rig.fake.configs[0]["User"], hc["CapDrop"], hc["ReadonlyRootfs"], hc["NetworkMode"]), ("10001:10001", ["ALL"], True, "none"))
            C.check("  %s: and the container was removed" % desc, (rig.fake.containers, e.detail["cleanup"]), ({}, {"leftover": []}))
        rig.close()


@case("C5 selftest: a report that is stale, missing, malformed, oversize, or a probe that fails, is a refusal with cleanup (never a pass)")
def _():
    for desc, setup, code, reason in (("stale challenge", lambda k: setattr(k, "stale", True), "backend_unavailable", "report_invalid"),
                                      ("no output", lambda k: setattr(k, "garbage", b""), "backend_unavailable", "report_invalid"),
                                      ("not JSON", lambda k: setattr(k, "garbage", b"hello\n"), "backend_unavailable", "report_invalid"),
                                      ("a JSON array", lambda k: setattr(k, "garbage", b"[1]\n"), "backend_unavailable", "report_invalid"),
                                      ("oversize", lambda k: setattr(k, "garbage", b"x" * (CB.REPORT_MAX + 10)), "backend_unavailable", "report_too_large"),
                                      ("probe exits 1", lambda k: setattr(k, "exit_code", 1), "backend_unavailable", "probe_failed")):
        k = Kernel()
        setup(k)
        rig = CRig(kernel=k)
        C.check("%s" % desc, reason_of(rig.be.selftest), (code, reason))
        C.check("  nothing left behind", (rig.fake.containers, [e[0] for e in rig.events][-1]), ({}, "removed"))
        rig.close()
    rig = CRig()
    real = rig.be.epoch

    def flip():
        v = rig.epoch[0]
        rig.epoch[0] = "e2"                  # the daemon restarts right after the create read its epoch
        return v
    rig.be.epoch = flip
    C.check("epoch changed since the create: nothing is started (AC-7.6)", reason_of(rig.be.selftest)[0], "epoch_changed")
    C.check("  no start request reached the daemon", rig.fake.seen("POST", r"/start$"), [])
    C.check("  and the container was removed", rig.fake.containers, {})
    rig.epoch[0] = "e1"
    rig.be.epoch = real
    rig.lease_ok = False
    n = len(rig.fake.requests)
    from forgerun.errors import StoreError  # noqa: E402
    try:
        rig.be.selftest()
        got = "no error"
    except StoreError as e:
        got = e.code
    C.check("a lease that is not held refuses the self-test before any byte (fenced)", (got, len(rig.fake.requests) - n), ("stale_lease", 0))
    rig.close()



# ── C6. the pod self-test ────────────────────────────────────────────────────────────────────────────
@case("C6 pod_selftest: sandbox reports its own profile and anchors the pod; a joiner reaches the anchor (positive control) and nothing else")
def _():
    rig = CRig()
    C.check("passes", rig.be.pod_selftest(), True)
    C.check("reports: the sandbox's, then the joiner's", [m for m, _n in rig.kernel.observed], ["sandbox", "profile"])
    C.check("create sandbox, attach+start, create joiner, attach+start, remove joiner, remove sandbox", [o for o, _p in [(m, p.rsplit("/", 1)[-1]) for m, p in ops_seen(rig)]],
            ["POST", "POST", "POST", "POST", "POST", "POST", "DELETE", "DELETE"])
    sbx, joiner = rig.fake.configs
    sid = next(iter(rig.fake.containers), None)
    C.check("the sandbox: worker profile, 16 pids, network none, the anchor mode", (sbx["HostConfig"]["PidsLimit"], sbx["HostConfig"]["NetworkMode"], sbx["Cmd"][5], sbx["HostConfig"]["CapDrop"]),
            (16, "none", "sandbox", ["ALL"]))
    created = [e for e in rig.events if e[0] == "created"]
    sandbox_id = created[0][3]
    C.check("the joiner joins container:<the recorded sandbox id> and nothing else", joiner["HostConfig"]["NetworkMode"], "container:" + sandbox_id)
    C.check("no network object, no port, no DNS or hosts option", (rig.fake.networks, joiner["HostConfig"]["PortBindings"], [k for k in joiner["HostConfig"] if k in ("Dns", "ExtraHosts", "PublishAllPorts")]),
            ({}, {}, []))
    C.check("everything removed, joiner before sandbox", (rig.fake.containers, [e[3] for e in rig.events if e[0] == "removed"][0] != sandbox_id), ({}, True))
    rig.close()
    for desc, tamper, want in (("the pod's anchor not reachable (the joiner is in another namespace)", {("net", "pod"): "unreachable"}, "net_positive_control"),
                               ("a forbidden destination answers", {("net", "probes", "169.254.169.254:80"): "connected"}, "net_forbidden"),
                               ("an interface besides lo in the joiner", {("net", "ifaces"): ["eth0", "lo"]}, "net_interfaces")):
        k = Kernel()
        k.tamper = tamper
        rig = CRig(kernel=k)
        e = C.raises("pod: %s -> refused (never replaced by `unrestricted`)" % desc, "network_policy_unsupported", rig.be.pod_selftest)
        if e is not None:
            C.check("  names the check", want in [p["check"] for p in e.detail["problems"]], True)
        C.check("  both containers removed", rig.fake.containers, {})
        rig.close()
    k = Kernel()
    k.tamper = {("status", "CapEff"): "0000000000000400"}
    rig = CRig(kernel=k)
    e = C.raises("a sandbox that does not hold the profile stops the pod before any joiner exists", "network_policy_unsupported", rig.be.pod_selftest)
    C.check("  only the sandbox was ever created", (len(rig.fake.configs), rig.fake.containers), (1, {}))
    rig.close()



def svc(rig, name="db", **kw):
    img = IM.VerifiedImage(image_id=rig.fake.add_image(), user="70:70", volumes=(), provenance={})
    kw.setdefault("user", "70:70")
    kw.setdefault("cmd", ("postgres",))
    kw.setdefault("env", (("POSTGRES_HOST_AUTH_METHOD", "trust"),))
    kw.setdefault("tmpfs", ("/run/postgresql",))
    return CB.ServiceSpec(name, kw.pop("image", img), **kw)


# ── C7. launch (none) ────────────────────────────────────────────────────────────────────────────────
def launch(rig, policy="none", spec_=None, grants=None, **kw):
    ws = kw.pop("ws", None) or rig.workspace()
    return rig.be.launch(spec_ or py_spec(), ws, grants, policy, **kw), ws


@case("C7 launch/none: the worker profile, only its workspace volume at /ws, an explicit environment; started through the fence; handle, state, wait")
def _():
    rig = CRig()
    h, ws = launch(rig, spec_=py_spec(argv=["/usr/local/bin/python3", "--privileged", "-v", "/:/host", "--cap-add=ALL"], workdir="sub"))
    C.check("create, attach, start", ops_seen(rig), [("POST", "/containers/create"), ("POST", "/containers/<id>/attach"), ("POST", "/containers/<id>/start")])
    cfg = rig.fake.configs[0]
    hc = cfg["HostConfig"]
    C.check("argv is the worker's argv and nothing else (option-looking strings stay arguments of the program)", (cfg["Cmd"], cfg["Entrypoint"]),
            (["/usr/local/bin/python3", "--privileged", "-v", "/:/host", "--cap-add=ALL"], []))
    C.check("only the run's workspace volume, read-write, at /ws; not in/out; no host path", hc["Binds"], ["%s:/ws" % ws.volumes["ws"]["name"]])
    C.check("workdir, user, environment (allowlist, no inherited variable)", (cfg["WorkingDir"], cfg["User"], cfg["Env"]),
            ("/ws/sub", "10001:10001", list(CB.WORKER_ENV)))
    C.check("profile", (hc["CapDrop"], hc["SecurityOpt"], hc["ReadonlyRootfs"], hc["PidsLimit"], hc["Memory"], hc["MemorySwap"], hc["NanoCpus"], hc["Init"], hc["NetworkMode"],
                       hc["PortBindings"], hc["Privileged"], hc["RestartPolicy"], hc["LogConfig"], "CapAdd" in hc),
            (["ALL"], ["no-new-privileges"], True, 512, 4 * 1024 ** 3, 4 * 1024 ** 3, 2 * 10 ** 9, True, "none", {}, False, {"Name": "no"}, {"Type": "none"}, False))
    C.check("name and labels", (re.fullmatch(r"wf-wrk-[0-9a-f]{8}-[0-9a-f]{32}", rig.fake.containers[h.container_id]["Name"].lstrip("/")) is not None,
                                 sorted(cfg["Labels"]), cfg["Labels"]["wf.kind"], cfg["Labels"]["wf.run"]),
            (True, ["wf.attempt", "wf.kind", "wf.nonce", "wf.run", "wf.runtime"], "wrk", "run-t12"))
    C.check("no attach/stdin options without credentials", [k for k in ("OpenStdin", "StdinOnce", "AttachStdin") if k in cfg], [])
    C.check("handle: the label of the node is recorded, the network, no sandbox", (h.label, h.network, h.sandbox_id, h.backend, h.run, h.attempt),
            ("trusted_development", "none", None, "container", "run-t12", "att-1"))
    C.check("inspect: running", rig.be.inspect(h).state, "running")
    C.check("a session is available for the output (read side only)", rig.be.output(h) is not None, True)
    with rig.fake.cond:
        rig.fake._exit(rig.fake.containers[h.container_id], 3)
        rig.fake.cond.notify_all()
    info = rig.be.wait(h, 30)
    C.check("wait: the exit code, confirmed by inspect", (info.exit_code, info.oom_killed), (3, False))
    C.check("inspect: exited with the code", (rig.be.inspect(h).state, rig.be.inspect(h).exit_code), ("exited", 3))
    C.check("resources: the worker container by id", rig.be.resources(h), [("container", rig.fake.containers[h.container_id]["Name"].lstrip("/"), h.container_id)])
    C.check("discard removes it, verified", (rig.be.discard(h), rig.fake.containers), ([], {}))
    for c in rig.fake.configs:
        C.check("every configuration uses only the library's keys (AC-5.5)", (set(c) <= CB.CONFIG_KEYS, set(c["HostConfig"]) <= CB.HOST_CONFIG_KEYS), (True, True))
    rig.close()


@case("C8 launch: the post-create assertions refuse a daemon that deviates (published ports, another image, foreign labels, widened, rerouted, extra binds)")
def _():
    def mutate(fn):
        return lambda c: fn(c)
    deviations = [("a published port (AC-2.3)", lambda c: c["HostConfig"].update(PortBindings={"80/tcp": [{"HostPort": "8080"}]}), "port_bindings"),
                  ("another image", lambda c: c.update(Image="sha256:" + "f" * 64), "image"),
                  ("foreign labels", lambda c: c["Config"]["Labels"].update({"wf.nonce": "0" * 32}), "labels"),
                  ("privileged", lambda c: c["HostConfig"].update(Privileged=True), "widened"),
                  ("a device", lambda c: c["HostConfig"].update(Devices=[{"PathOnHost": "/dev/kvm"}]), "widened"),
                  ("the host pid namespace", lambda c: c["HostConfig"].update(PidMode="host"), "widened"),
                  ("a different network", lambda c: c["HostConfig"].update(NetworkMode="host"), "network_mode"),
                  ("an extra bind (HOME)", lambda c: c["HostConfig"].update(Binds=c["HostConfig"]["Binds"] + ["/Users/op:/home/op"]), "binds"),
                  ("another name", lambda c: c.update(Name="/other"), "identity")]
    for desc, fn, want in deviations:
        rig = CRig()
        rig.fake.create_hook = fn
        e = C.raises("%s -> ownership_mismatch" % desc, "ownership_mismatch", lambda: launch(rig))
        if e is not None:
            C.check("  names the deviation; the container is removed; nothing started", (want in e.detail["problems"], rig.fake.containers, rig.fake.seen("POST", r"/start$")),
                    (True, {}, []))
        rig.close()


@case("C9 launch with grants: delivered only on stdin inside the bootstrap hold; the value is in no argv, config, journal, handle, event or path")
def _():
    rig = CRig()
    prepared = rig.prepared(SRC_TOKEN="granted-synthetic-secret-77")
    sp = py_spec(required_credential_names=["API_TOKEN"], stdin_protocol="bootstrap")
    h, ws = launch(rig, spec_=sp, grants=prepared)
    cfg = rig.fake.configs[0]
    C.check("command: the image's bootstrap, then the harness argv", cfg["Cmd"], list(CR.BOOTSTRAP_PREFIX) + list(sp.argv))
    C.check("stdin is open for the bootstrap only", (cfg["OpenStdin"], cfg["StdinOnce"], cfg["AttachStdin"]), (True, True, True))
    attach = rig.fake.seen("POST", r"/attach$")[0]
    C.check("the one JSON object arrived on the attach stream", json.loads(rig.fake.stdin_of(attach)), {"API_TOKEN": "granted-synthetic-secret-77"})
    C.check("bootstrap hold: attach then start, journaled", [e["op"] for e in rig.journal()], ["containers.create", "containers.attach", "containers.start"])
    C.check("grants_written names only", [e["names"] for e in rig.fence.read_journal() if e.get("ev") == "grants_written"], [["API_TOKEN"]])
    where = {"configs": json.dumps(rig.fake.configs), "journal": json.dumps(rig.fence.read_journal()), "events": repr(rig.events), "handle": repr(h),
             "requests": json.dumps([(r["path"], r["query"]) for r in rig.fake.seen()]), "containers": json.dumps(rig.fake.containers, default=str)}
    C.check("the value appears nowhere", [k for k, v in where.items() if "granted-synthetic-secret-77" in v], [])
    C.check("handle repr carries no value", "granted-synthetic-secret-77" in repr(h), False)
    rig.be.discard(h)
    rig.close()
    rig = CRig()
    p2 = rig.prepared()
    p2._exposed = set()
    C.raises_exc("no exposure record, no delivery (AC-17.1): refused, the container is discarded", RuntimeError,
                 lambda: launch(rig, spec_=sp, grants=p2))
    C.check("  nothing attached or started, nothing left", (rig.fake.seen("POST", r"/attach$"), rig.fake.containers), ([], {}))
    rig.close()


@case("C10 launch refusals before any side effect: policy, lease, services outside the pod, workspace ownership, one worker per workspace (AC-2.5)")
def _():
    rig = CRig()
    ws = rig.workspace()
    n = len(rig.fake.requests)
    C.check("allowlist is refused (WF-008C)", reason_of(lambda: rig.be.launch(py_spec(), ws, None, "allowlist")), ("network_policy_unsupported", None))
    C.check("an unknown policy", reason_of(lambda: rig.be.launch(py_spec(), ws, None, "wide-open"))[0], "network_policy_unsupported")
    C.check("timeout beyond the lease budget", invalid(lambda: rig.be.launch(py_spec(timeout_s=7200), ws, None, "none")), "timeout_over_lease")
    C.check("services need the pod", reason_of(lambda: rig.be.launch(py_spec(), ws, None, "none", services=[svc(rig)])), ("network_policy_unsupported", "services_need_pod"))
    C.check("unrestricted without a preflight", reason_of(lambda: rig.be.launch(py_spec(), ws, None, "unrestricted")), ("unverifiable", None))
    C.check("a grant the spec did not declare", reason_of(lambda: rig.be.launch(py_spec(required_credential_names=["OTHER"], stdin_protocol="bootstrap"), ws, rig.prepared(), "none")),
            ("grant_not_declared", None))
    C.check("not one request reached the daemon", len(rig.fake.requests) - n, 0)
    foreign = rig.workspace()
    other = CRig(run="run-other")
    C.check("a workspace of another run (volume not this run's)", reason_of(lambda: other.be.launch(py_spec(), foreign, None, "none")), ("ownership_mismatch", "foreign_workspace"))
    stale = W.Workspace(ws.run8, ws.nonce, {k: dict(v, created_at="1999-01-01T00:00:00Z") for k, v in ws.volumes.items()}, ws.sha, ws.depth, ws.object_format, ws.image_id)
    C.check("a workspace whose volume was recreated (CreatedAt differs)", reason_of(lambda: rig.be.launch(py_spec(), stale, None, "none")), ("ownership_mismatch", "foreign_workspace"))
    ghost = W.Workspace(ws.run8, ws.nonce, {k: dict(v, name=v["name"].replace(ws.nonce[:6], "dead00")) for k, v in ws.volumes.items()}, ws.sha, ws.depth, ws.object_format, ws.image_id)
    C.check("a workspace whose volume does not exist", reason_of(lambda: rig.be.launch(py_spec(), ghost, None, "none")), ("ownership_mismatch", "foreign_workspace"))
    C.check("a string is not a workspace", reason_of(lambda: rig.be.launch(py_spec(), "/tmp/x", None, "none")), ("ownership_mismatch", "foreign_workspace"))
    C.check("a workspace of another run id (run8)", reason_of(lambda: other.be.launch(py_spec(), ws, None, "none")), ("ownership_mismatch", "foreign_workspace"))
    C.check("no mutating request for any refusal", (rig.mutating(), other.mutating()), ([], []))
    h = rig.be.launch(py_spec(), ws, None, "none")
    C.check("one active worker per workspace", reason_of(lambda: rig.be.launch(py_spec(), ws, None, "none")), ("capability_unavailable", "workspace_busy"))
    with rig.fake.cond:
        rig.fake._exit(rig.fake.containers[h.container_id], 0)
    h2 = rig.be.launch(py_spec(), ws, None, "none")
    C.check("after the worker exited the workspace is free", h2.container_id != h.container_id, True)
    rig.close()
    other.close()



# ── C11. launch (run-local): the pod ──────────────────────────────────────────────────────────────────
@case("C11 launch/run-local: sandbox first (its own profile verified from inside), services and worker join the recorded sandbox; anonymous volumes recorded and removed")
def _():
    rig = CRig(profile="autonomous_isolated")
    pg = svc(rig)
    rig.fake.anon_image = pg.image.image_id
    h, ws = launch(rig, "run-local", services=[pg])
    C.check("sandbox (create, attach+start), service (create, start), worker (create, attach+start)",
            [(m, p.rsplit("/", 1)[-1]) for m, p in ops_seen(rig)],
            [("POST", "create"), ("POST", "attach"), ("POST", "start"), ("POST", "create"), ("POST", "start"), ("POST", "create"), ("POST", "attach"), ("POST", "start")])
    sbx, db, wrk = rig.fake.configs
    sid = h.sandbox_id
    C.check("the sandbox is the first container, with 16 pids; its report was judged", (rig.fake.containers[sid]["Config"]["Cmd"][5], sbx["HostConfig"]["PidsLimit"],
                                                                                     rig.kernel.observed[0][0]), ("sandbox", 16, "sandbox"))
    C.check("the service and the worker join container:<the recorded sandbox id>", (db["HostConfig"]["NetworkMode"], wrk["HostConfig"]["NetworkMode"]), ("container:" + sid,) * 2)
    C.check("the service: image's non-root user, no capabilities, no secret, no grant, no ports, tmpfs where the image needs it",
            (db["User"], db["HostConfig"]["CapDrop"], "CapAdd" in db["HostConfig"], db["Env"], db["HostConfig"]["PortBindings"], sorted(db["HostConfig"]["Tmpfs"]), db["HostConfig"]["Binds"]),
            ("70:70", ["ALL"], False, ["POSTGRES_HOST_AUTH_METHOD=trust"], {}, ["/run/postgresql", "/tmp"], []))
    C.check("the worker keeps its workspace and the worker profile", (wrk["HostConfig"]["Binds"], wrk["HostConfig"]["PidsLimit"], wrk["User"]),
            (["%s:/ws" % ws.volumes["ws"]["name"]], 512, "10001:10001"))
    C.check("the service's anonymous volume is tracked", [(e[0], e[1]) for e in rig.events if e[1] == "anon_volume"], [("created", "anon_volume")])
    C.check("handle", (h.network, h.label), ("pod", "autonomous_isolated"))
    C.check("resources: sandbox, service, worker, the anonymous volume",
            sorted(r[0] for r in rig.be.resources(h)), ["anon_volume", "container", "container", "container"])
    C.check("no network object was created", rig.fake.networks, {})
    st = rig.be.inspect(h)
    C.check("inspect reports the sandbox", (st.state, st.detail["sandbox_running"]), ("running", True))
    rep = rig.be.cancel(h)
    C.check("cancel: worker, service and sandbox killed, each verified", (rep.verified, sorted(rep.detail["states"].values())), (True, ["stopped"] * 3))
    left = rig.be.discard(h)
    C.check("discard: everything removed by id, the anonymous volume with v=1 and verified", (left, rig.fake.containers, rig.fake.volumes.get("anon" + db["Labels"]["wf.nonce"][:0]),
            [k for k in rig.fake.volumes if k.startswith("anon")]), ([], {}, None, []))
    C.check("the anonymous volume's removal is tracked", [(e[0], e[1]) for e in rig.events if e[1] == "anon_volume"], [("created", "anon_volume"), ("removed", "anon_volume")])
    rig.close()
    rig = CRig()
    pg = svc(rig)
    rig.fake.anon_image = pg.image.image_id
    rig.fake.keep_anon = True
    h, _w = launch(rig, "run-local", services=[pg])
    left = rig.be.discard(h)
    C.check("a daemon that ignores v=1 leaves a volume: reported as a leftover, never claimed removed", [kind for kind, _n in left], ["anon_volume"])
    rig.close()


@case("C12 the pod fails closed: a sandbox that does not hold the profile, a sandbox that dies, a joiner that leaves the recorded target; nothing is left")
def _():
    k = Kernel()
    k.tamper = {("status", "CapEff"): "0000000000000400"}
    rig = CRig(kernel=k)
    e = C.raises("a sandbox with a capability", "network_policy_unsupported", lambda: launch(rig, "run-local"))
    C.check("  nothing but the sandbox was created, and it is gone", (len(rig.fake.configs), rig.fake.containers), (1, {}))
    rig.close()
    rig = CRig()

    def kill_sandbox(c):
        if c["Config"]["Labels"].get("wf.kind") == "wrk":
            for o in rig.fake.containers.values():
                if o["Config"]["Labels"].get("wf.kind") == "sbx":
                    rig.fake._exit(o, 137)
    rig.fake.start_hook = kill_sandbox
    e = C.raises("a sandbox that is not running once the worker started: the run fails (cancel + cleanup)", "backend_unavailable", lambda: launch(rig, "run-local"))
    C.check("  reason, and everything removed", (e.detail["reason"] if e else None, rig.fake.containers), ("sandbox_not_running", {}))
    rig.close()
    rig = CRig()
    rig.fake.create_hook = lambda c: c["HostConfig"].update(NetworkMode="container:" + "e" * 64) if c["Config"]["Labels"].get("wf.kind") == "wrk" else None
    C.raises("a worker that joined some other namespace than the recorded sandbox", "ownership_mismatch", lambda: launch(rig, "run-local"))
    C.check("  everything removed", rig.fake.containers, {})
    rig.close()
    rig = CRig()
    C.check("two services of one name", invalid(lambda: rig.be.launch(py_spec(), rig.workspace(), None, "run-local", services=[svc(rig), svc(rig)])), "service")
    C.check("a service is not an arbitrary object", invalid(lambda: rig.be.launch(py_spec(), rig.workspace(), None, "run-local", services=[{"image": "x"}])), "service")
    C.check("service validation: root, credential-looking env, a password, a non-verified image, a relative tmpfs",
            [invalid(lambda: svc(rig, user="0:0")), invalid(lambda: svc(rig, env=(("DB_PASSWORD", "x"),))), invalid(lambda: svc(rig, env=(("POSTGRES_HOST_AUTH_METHOD", "md5"),))),
             invalid(lambda: svc(rig, env=(("SSH_AUTH_SOCK", "/x"),))), invalid(lambda: CB.ServiceSpec("db", "postgres:16", "70:70")), invalid(lambda: svc(rig, tmpfs=("run",))),
             invalid(lambda: svc(rig, name="DB")), invalid(lambda: svc(rig, user="0")), invalid(lambda: svc(rig, user="70:0"))], ["service"] * 9)
    rig.close()
    rig = CRig()
    real = rig.be.epoch
    rig.fake.create_hook = lambda c: rig.epoch.__setitem__(0, "e2") if c["Config"]["Labels"].get("wf.kind") == "svc" else None
    rig.be.epoch = lambda: rig.epoch[0]
    pgs = svc(rig)
    C.check("a service is never started in another daemon_epoch than the one it was created in", reason_of(lambda: rig.be.launch(py_spec(), rig.workspace(), None, "run-local", services=[pgs]))[0],
            "epoch_changed")
    C.check("  nothing started after the change, everything removed", ([r["path"].rsplit("/", 1)[-1] for r in rig.fake.seen("POST", r"/start$")], rig.fake.containers), (["start"], {}))
    rig.be.epoch = real
    rig.close()
    rig = CRig(profile="autonomous_isolated")
    C.check("defence in depth: unrestricted is refused by the backend itself on an autonomous node", reason_of(lambda: launch(rig, "unrestricted")), ("capability_unavailable", "unrestricted_on_autonomous"))
    C.raises_exc("the label is the node's profile", ValueError, lambda: CB.ContainerBackend(rig.fence, image=rig.image, epoch=lambda: "e", label="whatever"))
    rig.close()


# ── C13. unrestricted: the run-owned bridge and its preflight ────────────────────────────────────────
@case("C13 unrestricted: a run-owned bridge (never the default, never --internal), a preflight from a container on it; only a successful connection refuses and removes the bridge (plan 19.5)")
def _():
    rig = CRig()
    C.check("a clean preflight returns no hits", rig.be.preflight(), [])
    C.check("the bridge is pending (T13 cleans it up if no worker takes it)", [k for k, _n, _i in rig.be.pending()], ["network"])
    nets = list(rig.fake.networks.values())
    C.check("one run-owned bridge, not internal, labelled with this run", (len(nets), nets[0]["Driver"], nets[0]["Internal"], nets[0]["Labels"]["wf.run"],
                                                                         re.fullmatch(r"wf-net-[0-9a-f]{8}-[0-9a-f]{32}", nets[0]["Name"]) is not None),
            (1, "bridge", False, "run-t12", True))
    C.check("the probe container is gone, the bridge remains for the launch", (rig.fake.containers, len(rig.fake.networks)), ({}, 1))
    probe_cfg = rig.fake.configs[0]
    C.check("the probe ran on that bridge (by id), with the worker profile", (probe_cfg["HostConfig"]["NetworkMode"], probe_cfg["HostConfig"]["CapDrop"], probe_cfg["HostConfig"]["PortBindings"]),
            (nets[0]["Id"], ["ALL"], {}))
    C.check("the denylist went into the probe (gateway ports are added inside)", json.loads(probe_cfg["Cmd"][7])["targets"], [list(t) for t in CB.PREFLIGHT_TARGETS])
    h, ws = launch(rig, "unrestricted")
    wrk = rig.fake.configs[-1]
    C.check("launch: the worker joins the preflighted bridge by id; never the default bridge or host", (wrk["HostConfig"]["NetworkMode"], h.network),
            (nets[0]["Id"], "bridge"))
    C.check("the bridge is part of the handle's resources, the worker is on it", sorted(r[0] for r in rig.be.resources(h)), ["container", "network"])
    C.check("nothing is pending once a worker owns the bridge", rig.be.pending(), [])
    C.check("the preflight is spent: a second launch needs a new one", reason_of(lambda: launch(rig, "unrestricted", ws=rig.workspace()))[0], "unverifiable")
    rig.be.cancel(h)
    C.check("discard removes the container and the bridge, verified", (rig.be.discard(h), rig.fake.containers, rig.fake.networks), ([], {}, {}))
    C.check("tracked: network intend/created/removed", [(e[0], e[1]) for e in rig.events if e[1] == "network"], [("intend", "network"), ("created", "network"), ("removed", "network")])
    rig.close()
    for target in CB.PREFLIGHT_TARGETS + (("172.17.0.1", 2375),):
        k = Kernel()
        k.answers = {"%s:%s" % target: "connected"}
        rig = CRig(kernel=k)
        hits = rig.be.preflight()
        C.check("%s:%s answers connected -> a hit, refused" % target, hits, ["%s:%s" % target])
        C.check("  the bridge and the probe are removed", (rig.fake.networks, rig.fake.containers), ({}, {}))
        C.check("  and a launch is refused", reason_of(lambda: launch(rig, "unrestricted"))[0], "unverifiable")
        rig.close()
        for answer in ("refused", "timeout"):
            k = Kernel()
            k.answers = {"%s:%s" % target: answer}
            rig = CRig(kernel=k)
            hits = rig.be.preflight()
            C.check("%s:%s answers %s -> no hit (plan 19.5)" % (target + (answer,)), hits, [])
            C.check("  the bridge is kept, the probe is removed", (len(rig.fake.networks), rig.fake.containers), (1, {}))
            C.check("  and the launch is allowed (authorized, trusted development)", launch(rig, "unrestricted")[0].network, "bridge")
            rig.close()
    k = Kernel()
    k.answers = {"host.docker.internal:2375": "timeout", "169.254.169.254:80": "unresolved"}
    rig = CRig(kernel=k)
    C.check("release_bridge removes an abandoned preflight's bridge, verified", (rig.be.release_bridge(), rig.fake.networks, rig.be.pending()), ([], {}, []))
    C.check("a timeout or an unresolvable name is not a hit (and absence is never isolation: the profile stays reduced)", rig.be.preflight(), [])
    rig.close()


@case("C14 unrestricted preflight fails closed: a probe that did not report, no gateway, a failing probe, a daemon that answers a different network")
def _():
    class Partial(Kernel):
        def observe(self, fake, c, mode, params):
            obs = super().observe(fake, c, mode, params)
            if mode == "preflight":
                for path in self.drop:
                    obs["net"]["probes"].pop(path, None)
                if self.nogw:
                    obs["net"].pop("gateway", None)
            return obs
    for desc, drop, nogw in (("one destination missing", ["169.254.169.254:80"], False), ("a gateway port missing", ["172.17.0.1:2376"], False), ("no gateway", [], True)):
        k = Partial()
        k.drop, k.nogw = drop, nogw
        rig = CRig(kernel=k)
        C.check("%s -> unverifiable (never a pass)" % desc, reason_of(rig.be.preflight)[0], "unverifiable")
        C.check("  nothing left", (rig.fake.networks, rig.fake.containers), ({}, {}))
        rig.close()
    k = Kernel()
    k.answers = {"host.docker.internal:2375": "error:13"}
    rig = CRig(kernel=k)
    C.check("an unclassified value (error:N) -> unverifiable, never a pass", reason_of(rig.be.preflight)[0], "unverifiable")
    C.check("  nothing left", (rig.fake.networks, rig.fake.containers), ({}, {}))
    rig.close()
    k = Kernel()
    k.exit_code = 1
    rig = CRig(kernel=k)
    C.check("a probe that fails", reason_of(rig.be.preflight), ("backend_unavailable", "probe_failed"))
    C.check("  nothing left", (rig.fake.networks, rig.fake.containers), ({}, {}))
    rig.close()
    rig = CRig()
    rig.fake.create_hook = None
    real = rig.fake._route

    def squat(method, path, version, query, headers, body, entry):
        res = real(method, path, version, query, headers, body, entry)
        if method == "GET" and re.fullmatch(r"/networks/[0-9a-f]{64}", path):
            data = json.loads(res[2])
            data["Internal"] = True
            return res[0], res[1], json.dumps(data).encode(), res[3] if len(res) > 3 else None
        return res
    rig.fake._route = squat
    C.check("a bridge the daemon reports as internal is not the one that was created", reason_of(rig.be.preflight)[0], "ownership_mismatch")
    C.check("  and it is removed", rig.fake.networks, {})
    rig.close()


# ── C15. cancel, inspect, wait ───────────────────────────────────────────────────────────────────────
@case("C15 cancel is verified by inspect of the recorded ids; uncertainty is termination_unverified; a refused kill is never a pass")
def _():
    rig = CRig()
    h, _ws = launch(rig)
    rep = rig.be.cancel(h)
    C.check("verified", (rep.verified, rep.code, rep.detail["states"]), (True, None, {h.container_id: "stopped"}))
    C.check("a kill by id, fenced, journaled", [e["op"] for e in rig.journal()][-1], "containers.kill")
    C.check("cancel again (not running -> 409): still verified, nothing claimed twice", rig.be.cancel(h).verified, True)
    rig.close()
    rig = CRig()
    h, _ws = launch(rig)
    rig.fake.script("GET", r"/containers/[0-9a-f]{64}/json", FD.withhold("reset"), times=1)
    rep = rig.be.cancel(h)
    C.check("the verifying inspect failed: unverified, the state `unknown`", (rep.verified, rep.code, list(rep.detail["states"].values())), (False, "termination_unverified", ["unknown"]))
    rig.close()
    rig = CRig()
    h, _ws = launch(rig)
    rig.fake.script("POST", r"/kill$", FD.status(500, "daemon error"), times=1)
    rep = rig.be.cancel(h)
    C.check("a kill the daemon refused (500): the container may still run -> unverified, and it does run", (rep.verified, rep.code, rep.detail["errors"], rig.be.inspect(h).state),
            (False, "termination_unverified", {h.container_id: "status_500"}, "running"))
    rig.close()
    rig = CRig()
    h, _ws = launch(rig)
    rig.lease_ok = False
    rep = rig.be.cancel(h)
    C.check("after the lease was lost the controller may not mutate: unverified (the verifier reconciles), the worker still runs", (rep.verified, rep.code, list(rep.detail["errors"].values()), rig.be.inspect(h).state),
            (False, "termination_unverified", ["stale_lease"], "running"))
    rig.close()
    rig = CRig()
    h, _ws = launch(rig)
    with rig.fake.cond:
        del rig.fake.containers[h.container_id]
    rep = rig.be.cancel(h)
    C.check("a worker the daemon no longer has (404 by id): gone, verified", (rep.verified, rig.be.inspect(h).state), (True, "gone"))
    rig.close()


@case("C16 a handle the backend did not issue is refused before any request (wait, inspect, cancel, output, resources, discard)")
def _():
    a, b = CRig(), CRig(run="run-b")
    h, _w = launch(a)
    n = len(a.fake.requests), len(b.fake.requests)
    for name, fn in (("wait", lambda: b.be.wait(h, 1)), ("inspect", lambda: b.be.inspect(h)), ("cancel", lambda: b.be.cancel(h)), ("output", lambda: b.be.output(h)),
                     ("resources", lambda: b.be.resources(h)), ("discard", lambda: b.be.discard(h))):
        C.check("%s with another backend's handle" % name, reason_of(fn), ("ownership_mismatch", "foreign_handle"))
    forged = CB.ContainerHandle(backend="container", token="0" * 32, run="run-t12", attempt="att-1", label="x", container_id=h.container_id, name="n", network="none")
    C.check("a forged handle naming a real container", reason_of(lambda: a.be.cancel(forged)), ("ownership_mismatch", "foreign_handle"))
    C.check("nothing reached any daemon", (len(a.fake.requests), len(b.fake.requests)), n)
    a.close()
    b.close()


# ── C17. the fence: nothing mutates outside it ───────────────────────────────────────────────────────
@case("C17 the fence: every mutating request has its may_execute before it; a lost lease or a sealed attempt refuses before the first byte")
def _():
    rig = CRig(profile="autonomous_isolated")
    pg = svc(rig)
    h, ws = launch(rig, "run-local", services=[pg], spec_=py_spec(required_credential_names=["API_TOKEN"], stdin_protocol="bootstrap"), grants=rig.prepared())
    rig.be.cancel(h)
    rig.be.discard(h)
    muts = [(r["method"], re.sub(r"[0-9a-f]{64}", "<id>", r["path"])) for r in rig.mutating()]
    ops = [e["op"] for e in rig.journal()]
    want = {"POST /containers/create": "containers.create", "POST /containers/<id>/attach": "containers.attach", "POST /containers/<id>/start": "containers.start",
            "POST /containers/<id>/kill": "containers.kill", "DELETE /containers/<id>": "containers.remove"}
    C.check("the journal lists exactly the mutating requests, in order", [want["%s %s" % m] for m in muts], ops)
    C.check("each followed by an outcome", len(rig.journal("outcome")), len(ops))
    order = [e["ev"] for e in rig.fence.read_journal() if e.get("ev") in ("may_execute", "outcome")]
    C.check("may_execute precedes its outcome, always", all(order[i] == "may_execute" for i in range(0, len(order), 2)), True)
    rig.close()
    rig = CRig()
    ws = rig.workspace()
    rig.lease_ok = False
    n = len(rig.mutating())
    try:
        rig.be.launch(py_spec(), ws, None, "none")
        got = "no error"
    except Exception as e:  # noqa: BLE001
        got = getattr(e, "code", type(e).__name__)
    C.check("a lease that is not held: stale_lease, no mutating byte", (got, len(rig.mutating()) - n), ("stale_lease", 0))
    rig.lease_ok = True
    rig.fence._write_seal({"seal_id": "s1", "sealed_by": "verifier-x", "time": 1})
    C.check("a sealed attempt: attempt_sealed, no mutating byte", (reason_of(lambda: rig.be.launch(py_spec(), ws, None, "none"))[0], len(rig.mutating()) - n), ("attempt_sealed", 0))
    C.check("a sealed attempt also refuses the self-tests and the preflight", (reason_of(rig.be.selftest)[0], reason_of(rig.be.pod_selftest)[0], reason_of(rig.be.preflight)[0]),
            ("attempt_sealed",) * 3)
    rig.close()


# ── C18. AC-4.7: a run's services belong to its pod ──────────────────────────────────────────────────
@case("C18 two runs on one daemon: each worker joins its own sandbox, no default/host/internal network is ever used, names carry the run")
def _():
    one = CRig(profile="autonomous_isolated", run="run-one")
    two = CRig(profile="autonomous_isolated", run="run-two", share=one)
    h1, _w1 = launch(one, "run-local", services=[svc(one)])
    h2, _w2 = launch(two, "run-local", services=[svc(two)])
    C.check("distinct sandboxes", h1.sandbox_id != h2.sandbox_id, True)
    c1, c2 = one.fake.containers, one.fake.containers
    nets = {}
    for h in (h1, h2):
        for cid, cont in one.fake.containers.items():
            if cont["Config"]["Labels"].get("wf.run") == h.run and cont["HostConfig"]["NetworkMode"] not in ("none",):
                nets.setdefault(h.run, set()).add(cont["HostConfig"]["NetworkMode"])
    C.check("every member of a pod joins that pod's sandbox and no other", nets, {"run-one": {"container:" + h1.sandbox_id}, "run-two": {"container:" + h2.sandbox_id}})
    modes = {c["HostConfig"]["NetworkMode"] for c in one.fake.configs}
    C.check("none of the modes is a network id, host or bridge", [m for m in modes if not (m == "none" or m.startswith("container:"))], [])
    C.check("no network object exists (no --internal network was ever attached)", (one.fake.networks), {})
    C.check("names are run-scoped", sorted({re.match(r"/wf-\w+-([0-9a-f]{8})-", c["Name"]).group(1) for c in one.fake.containers.values()}),
            sorted({W.run8_of("run-one"), W.run8_of("run-two")}))
    one.be.cancel(h1)
    C.check("cancelling one run leaves the other run's pod running", (two.be.inspect(h2).state, two.be.inspect(h2).detail["sandbox_running"]), ("running", True))
    one.be.discard(h1)
    two.be.cancel(h2)
    two.be.discard(h2)
    two.close()
    one.close()



# ── C19. negotiation with the backend's own checks (policy.negotiate, T8) ────────────────────────────
@case("C19 policy.negotiate with the backend's hooks: the autonomous gate needs the in-container self-test; the pod needs the pod self-test; unrestricted needs the preflight")
def _():
    import sqlite3
    if sqlite3.sqlite_version_info < (3, 51, 3):
        if os.environ.get("WF_REQUIRE_STORE"):
            C.check("SQLite >= 3.51.3 (WF_REQUIRE_STORE is set)", sqlite3.sqlite_version, ">= 3.51.3")
        else:
            print("# SKIPPED: the negotiation section needs SQLite >= 3.51.3 (this: %s); CI sets WF_REQUIRE_STORE=1. This is not a verification." % sqlite3.sqlite_version)
        return
    import forgerun_testlib as FT  # noqa: E402
    from forgeworker import node as N  # noqa: E402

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
    EUID, SVC, OP = os.geteuid(), 4242, 4243

    def make_node(profile):
        d = os.path.join(ROOT, uniq("state"))
        os.makedirs(d, mode=0o700)
        auto = profile == "autonomous_isolated"
        return N.provision(d, profile=profile, service_uid=SVC if auto else EUID, operator_uid=OP if auto else None, interpreter="/opt/wf/bin/python3",
                           reader=Layers(), owners={0, EUID}, allow_sticky=True)
    TD, AUTO = make_node("trusted_development"), make_node("autonomous_isolated")
    WHO = {"authorized_by": "maintainer", "scope": "run r1", "time": "2026-12-08T10:00:00Z"}
    world = FT.World(os.path.join(ROOT, "w"), "w")
    conn = FT.raw_conn(world.s)

    def negotiate(rig, node, policy_name, **kw):
        ctx = dict(euid=SVC if node is AUTO else EUID, accounts=Accts(), console=Console(), nonce="nn")
        req = P.Request(backend="container", network_policy=policy_name, trusted_host=True, authorization=WHO)
        return P.negotiate(node, req, store=conn, **ctx, **dict(rig.be.negotiation_hooks(), **kw))
    # (profile, policy) -> (checks that must have run, the reports the in-container probes produced): plan 3's cells via T8's `needs`
    expect = {("trusted_development", "none"): (["continuity"], []), ("autonomous_isolated", "none"): (["closure", "continuity", "selftest"], ["profile"]),
              ("autonomous_isolated", "run-local"): (["closure", "continuity", "selftest", "pod_selftest"], ["profile", "sandbox", "profile"]),
              ("trusted_development", "run-local"): (["continuity", "pod_selftest"], ["sandbox", "profile"]),
              ("trusted_development", "unrestricted"): (["continuity", "unrestricted"], ["preflight"])}
    for node, pol in ((TD, "none"), (AUTO, "none"), (AUTO, "run-local"), (TD, "run-local"), (TD, "unrestricted")):
        rig = CRig(profile=node.profile)
        r = negotiate(rig, node, pol)
        checks, reports = expect[(node.profile, pol)]
        C.check("%s / %s negotiates (%s)" % (node.profile, pol, r.status), (r.backend, r.network_policy, [c for c in r.checks if c in checks], "network_probe" in r.checks),
                ("container", pol, checks, True))
        C.check("  the in-container probes that ran", [m for m, _n in rig.kernel.observed], reports)
        C.check("  nothing is left on the daemon", (rig.fake.containers, len(rig.fake.networks)), ({}, 1 if pol == "unrestricted" else 0))
        rig.close()
    k = Kernel()
    k.tamper = {("status", "CapEff"): "0000000000000400"}
    rig = CRig(profile="autonomous_isolated", kernel=k)
    C.check("autonomous container/none with a lying runtime: backend_unavailable, no worker launched", (reason_of(lambda: negotiate(rig, AUTO, "none"))[0], rig.fake.containers),
            ("backend_unavailable", {}))
    rig.close()
    k = Kernel()
    k.tamper = {("net", "pod"): "unreachable"}
    rig = CRig(profile="autonomous_isolated", kernel=k)
    C.check("run-local with a failing pod self-test: network_policy_unsupported (never replaced by unrestricted)", reason_of(lambda: negotiate(rig, AUTO, "run-local"))[0],
            "network_policy_unsupported")
    rig.close()
    k = Kernel()
    k.answers = {"host.lima.internal:2375": "connected"}
    rig = CRig(kernel=k)
    e = C.raises("unrestricted with an answering denylist address: unrestricted_unsafe_host", "unrestricted_unsafe_host", lambda: negotiate(rig, TD, "unrestricted"))
    C.check("  the hit is named; the bridge was removed", (e.detail["hits"] if e else None, rig.fake.networks), (["host.lima.internal:2375"], {}))
    rig.close()
    rig = CRig(profile="autonomous_isolated")
    rig.be._closure = None
    C.check("autonomous without a closure check: unverifiable (fail closed), no container created", (reason_of(lambda: negotiate(rig, AUTO, "none"))[0], rig.fake.configs),
            ("unverifiable", []))
    rig.close()
    rig = CRig(profile="autonomous_isolated")
    rig.be._continuity = None
    C.check("without a continuity check: unverifiable", reason_of(lambda: negotiate(rig, AUTO, "none"))[0], "unverifiable")
    rig.close()
    rig = CRig()
    hooks = rig.be.negotiation_hooks()
    C.check("the hooks: the probe executor is fenced (the duplicate-name probe is journaled), the client is the attempt's", (hooks["probe_executor"].fenced, hooks["client"] is rig.fence.client), (True, True))
    negotiate(rig, TD, "none")
    C.check("the 409 probe's two network creates and its removal went through the fence", ([e["op"] for e in rig.journal()].count("networks.create"),
            [e["op"] for e in rig.journal()].count("networks.remove")), (2, 1))
    C.check("and its events reached the tracker as (event, kind, name, id)", sorted({(e[0], e[1]) for e in rig.events if e[1] == "network"}),
            [("created", "network"), ("intend", "network"), ("refused", "network"), ("removed", "network")])
    rig.close()


# ── C20. the adapter tripwire (detection, not prevention; AC-9.3) ────────────────────────────────────
MUTATING = frozenset(("container_create", "container_start", "container_kill", "container_remove", "container_attach", "volume_create", "volume_remove",
                      "network_create", "network_remove", "archive_put"))
GUARDS = frozenset(("guarded_call", "call", "bootstrap_hold", "deliver"))
FORBIDDEN_IMPORT = (HARNESS, "adapters", "runtime_adapter", "wellforge_runtime")
BACKENDS_DIR = os.path.join(T.SCRIPTS, "forgeworker", "backends")


def tripwire(source, filename="x.py", allow_process=False):
    """The findings of the tripwire over one module: adapter imports, process/environment primitives (outside the host launcher), and a
    mutating Docker call that is not lexically inside a fence guard."""
    tree = ast.parse(source, filename)
    parents = {}
    for node in ast.walk(tree):
        for ch in ast.iter_child_nodes(node):
            parents[ch] = node
    found = []
    guarded_fns = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", None)) in GUARDS:
            for a in node.args + [k.value for k in node.keywords]:
                if isinstance(a, ast.Name):
                    guarded_fns.add(a.id)
    for node in ast.walk(tree):
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [(node.module or "")] + [a.name for a in node.names]
        for m in mods:
            if any(part in FORBIDDEN_IMPORT for part in m.split(".")):
                found.append(("adapter_import", m))
            if not allow_process and m.split(".")[0] in ("subprocess", "socket", "multiprocessing", "pty"):
                found.append(("process_import", m))
        if isinstance(node, ast.Attribute) and not allow_process and isinstance(node.value, ast.Name) and node.value.id == "os" \
                and (node.attr in ("system", "popen", "fork", "forkpty", "kill", "killpg", "putenv") or node.attr.startswith(("exec", "spawn"))):
            found.append(("process_call", "os." + node.attr))
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) in MUTATING:
            cur, ok = node, False
            while cur in parents:
                cur = parents[cur]
                if isinstance(cur, (ast.Lambda, ast.FunctionDef)):
                    outer = parents.get(cur)
                    if isinstance(cur, ast.FunctionDef) and cur.name in guarded_fns:
                        ok = True
                        break
                    if isinstance(cur, ast.Lambda) and isinstance(outer, ast.Call) and getattr(outer.func, "attr", getattr(outer.func, "id", None)) in GUARDS:
                        ok = True
                        break
                if isinstance(cur, ast.With) and any(isinstance(i.context_expr, ast.Call) and getattr(i.context_expr.func, "attr", None) in GUARDS for i in cur.items):
                    ok = True
                    break
            if not ok:
                found.append(("unfenced_mutation", node.func.attr))
    return found



# ── C30. controlled egress (WF-008C plan §1, §6; AC-2.x, AC-4.1-4.3, AC-5.x) ────────────────────────────────────
from forgeworker import egress as EG  # noqa: E402
_ECAT = EG.parse_catalogue(json.dumps({"schema": EG.CATALOGUE_SCHEMA, "profiles": {
    "anthropic": {"destinations": [{"host": "api.anthropic.com", "class": "model_provider"}]}}}).encode())


def esnap(rig, attempt=None, run=None):
    return EG.snapshot(_ECAT, "anthropic", run_id=run or rig.fence.run_id, attempt_id=attempt or rig.fence.attempt_id, runtime_id="rt-1")


def by_mode(rig, mode):
    return [c for c in rig.fake.configs if cmode(c) == mode]


def egress_left(rig):
    return (rig.fake.containers, rig.fake.networks, sorted(v for v in rig.fake.volumes if v.startswith("wf-egv-")))


@case("C30 egress_selftest: sandbox, socket volume, run bridge, relay, forwarder, worker-uid check; each judged; everything removed")
def _():
    rig = CRig(egress=True)
    snap = esnap(rig)
    C.check("passes", rig.be.egress_selftest(snap), True)
    sbx = by_mode(rig, "sandbox")[0]
    relay, fwd, chk = by_mode(rig, "relay")[0], by_mode(rig, "forward")[0], by_mode(rig, "egress")[0]
    vols = [e for e in rig.events if e[1] == "volume"]
    C.check("the socket volume is tracked (intend, created, removed)", [e[0] for e in vols], ["intend", "created", "removed"])
    vname = vols[0][2]
    C.check("relay and forwarder run the ENFORCEMENT image, never the worker image", (relay["Image"], fwd["Image"]), (rig.egress_image.image_id,) * 2)
    C.check("  at the egress uid with the worker profile and the egress limits",
            [(c["User"], c["HostConfig"]["CapDrop"], c["HostConfig"]["SecurityOpt"], c["HostConfig"]["ReadonlyRootfs"], c["HostConfig"]["PidsLimit"], c["HostConfig"]["Memory"])
             for c in (relay, fwd)], [("10002:10002", ["ALL"], ["no-new-privileges"], True, 96, 256 * 1024 ** 2)] * 2)
    C.check("  both mount ONLY the socket volume at /egress, nocopy", (relay["HostConfig"]["Binds"], fwd["HostConfig"]["Binds"]), (["%s:/egress:nocopy" % vname],) * 2)
    C.check("the relay is on the run bridge; the forwarder joins the pod; the pod itself has no interface",
            (relay["HostConfig"]["NetworkMode"].startswith(("container:", "none")), fwd["HostConfig"]["NetworkMode"].startswith("container:"), sbx["HostConfig"]["NetworkMode"]),
            (False, True, "none"))
    C.check("the check probe is the WORKER image at the worker uid in the same pod, with no /egress bind",
            (chk["Image"], chk["User"], chk["HostConfig"]["Binds"], chk["HostConfig"]["NetworkMode"]), (rig.image_id, "10001:10001", [], fwd["HostConfig"]["NetworkMode"]))
    conf = json.loads(relay["Cmd"][7])
    C.check("the relay's configuration is the snapshot's: hosts, port 443, both digests, the self-test lifetime",
            conf, {"hosts": ["api.anthropic.com"], "ports": [443], "policy_digest": snap.policy_digest, "binding_digest": snap.binding_digest, "ttl_s": CB.SELFTEST_TTL_S})
    C.check("relay, forwarder and volume carry the binding label", (relay["Labels"][CB.LABEL_EGRESS], fwd["Labels"][CB.LABEL_EGRESS]), (snap.binding_digest,) * 2)
    C.check("the relay code shipped is the module's, byte for byte", relay["Cmd"][4], CB.relay_source().decode() if isinstance(CB.relay_source(), bytes) else CB.relay_source())
    C.check("no credential, no proxy variable reaches the relay or forwarder", [e for c in (relay, fwd) for e in c.get("Env") or [] if "PROXY" in e or "TOKEN" in e], [])
    C.check("every mutation journaled (nothing bypassed the fence)", len(rig.journal()) == len(rig.mutating()), True)
    C.check("nothing left: containers, networks, the socket volume", egress_left(rig), ({}, {}, []))
    rig.close()


@case("C31 the socket volume: created with exactly the tmpfs options; a daemon that answers other options is ownership_mismatch with cleanup")
def _():
    rig = CRig(egress=True)
    seen = []
    orig = rig.fake._volume_create

    def vc(b):
        seen.append(json.loads(json.dumps(b)))
        return orig(b)
    rig.fake._volume_create = vc
    rig.be.egress_selftest(esnap(rig))
    C.check("DriverOpts: tmpfs, size 1m, uid/gid 10002, mode 0700", [b.get("DriverOpts") for b in seen], [CB.EGRESS_VOLUME_OPTS])
    rig.close()
    rig = CRig(egress=True)
    orig = rig.fake._volume_create

    def vc2(b):
        return orig(dict(b, DriverOpts=dict(b["DriverOpts"], o="size=1m")))       # a daemon that drops the owner and mode
    rig.fake._volume_create = vc2
    C.check("other options -> ownership_mismatch", reason_of(lambda: rig.be.egress_selftest(esnap(rig))), ("ownership_mismatch", "volume_options"))
    C.check("  nothing left", egress_left(rig), ({}, {}, []))
    rig.close()


@case("C32 the enforcement plane is judged from INSIDE: every deviation the worker-uid probe can see refuses the self-test (egress_unverified), nothing left")
def _():
    for desc, tamper, want in (
            ("the /egress mount visible to the worker", {("egress_dir",): True}, "egress_mount"),
            ("the relay socket reachable", {("relay_socket",): "connected"}, "egress_socket_reachable"),
            ("an unobserved socket", {("relay_socket",): None}, "egress_socket_reachable"),
            ("UDP has a route", {("udp", "8.8.8.8:53"): "sent"}, "egress_udp"),
            ("UDP v6 has a route", {("udp", "2001:4860:4860::8888:53"): "sent"}, "egress_udp"),
            ("a denied host is relayed", {("proxy", "deny_host"): "200"}, "egress_refusal"),
            ("an IP literal is relayed", {("proxy", "deny_ip"): "200"}, "egress_refusal"),
            ("port 80 is relayed", {("proxy", "deny_port"): "200"}, "egress_refusal"),
            ("a plain GET is proxied", {("proxy", "deny_method"): "200"}, "egress_refusal"),
            ("an SNI mismatch completes", {("proxy", "sni_mismatch"): "ok"}, "egress_sni"),
            ("the positive control fails", {("proxy", "positive"): "refused:unreachable"}, "egress_positive_control"),
            ("the egress observation missing", {}, "egress")):
        k = Kernel()
        k.egress_tamper = tamper
        rig = CRig(egress=True, kernel=k)
        if not tamper:
            k.tamper = {("egress",): DELETE}
        e = C.raises("%s -> refused" % desc, "network_policy_unsupported", lambda: rig.be.egress_selftest(esnap(rig)))
        if e is not None:
            C.check("  %s: reason, the named check" % desc, (e.detail.get("reason"), want in [p["check"] for p in e.detail.get("problems", [])]), ("egress_unverified", True))
        C.check("  %s: nothing left" % desc, egress_left(rig), ({}, {}, []))
        rig.close()
    k = Kernel()
    k.answers = {"1.1.1.1:443": "connected"}
    rig = CRig(egress=True, kernel=k)
    C.check("a direct route from the pod (not through the relay) -> net_forbidden", reason_of(lambda: rig.be.egress_selftest(esnap(rig))), ("network_policy_unsupported", "egress_unverified"))
    rig.close()
    k = Kernel()
    k.tamper = {("net", "ifaces"): ["eth0", "lo"]}
    rig = CRig(egress=True, kernel=k)
    C.check("an interface in the pod -> refused", reason_of(lambda: rig.be.egress_selftest(esnap(rig)))[0], "network_policy_unsupported")
    C.check("  nothing left", egress_left(rig), ({}, {}, []))
    rig.close()


@case("C33 the relay and forwarder readiness lines: binding, uid, capabilities, no_new_privs/seccomp, read-only root, limits and lifetime; any deviation refuses")
def _():
    for mode in ("relay", "forward"):
        for desc, tamper, want in (("another binding", {("binding_digest",): "0" * 64}, "egress_binding"),
                                   ("another policy", {("policy_digest",): "0" * 64}, "egress_binding"),
                                   ("the worker uid", {("obs", "uid"): 10001, ("obs", "euid"): 10001}, "egress_uid"),
                                   ("root", {("obs", "euid"): 0}, "egress_uid"), ("an extra group", {("obs", "groups"): [10002, 0]}, "egress_uid"),
                                   ("a capability", {("obs", "status", "CapEff"): "0000000000000400"}, "egress_caps"),
                                   ("no_new_privs off", {("obs", "status", "NoNewPrivs"): "0"}, "egress_nnp_seccomp"),
                                   ("seccomp off", {("obs", "status", "Seccomp"): "0"}, "egress_nnp_seccomp"),
                                   ("a writable root", {("obs", "root_write_errno"): 0}, "egress_root_readonly"),
                                   ("unlimited pids", {("obs", "pids_max"): None}, "egress_limits"),
                                   ("another memory limit", {("obs", "memory_max"): 1 << 30}, "egress_limits"),
                                   ("another lifetime", {("obs", "ttl_s"): 10 ** 6}, "egress_ttl"),
                                   ("no ttl reported", {("obs", "ttl_s"): DELETE}, "egress_ttl"),
                                   ("no uid reported", {("obs", "uid"): DELETE}, "egress_uid")):
            k = Kernel()
            k.ready_tamper = {mode: tamper}
            rig = CRig(egress=True, kernel=k)
            e = C.raises("%s: %s -> refused" % (mode, desc), "network_policy_unsupported", lambda: rig.be.egress_selftest(esnap(rig)))
            if e is not None:
                C.check("  %s: %s names %s" % (mode, desc, want), want in [p["check"] for p in e.detail.get("problems", [])], True)
            C.check("  %s: %s: no worker-uid probe ran, nothing left" % (mode, desc), (by_mode(rig, "egress"), egress_left(rig)), ([], ({}, {}, [])))
            rig.close()
        k = Kernel()
        k.ready_tamper = {mode: {("obs",): None}}
        rig = CRig(egress=True, kernel=k)
        C.check("%s: a readiness line without an observation is not a report -> refused" % mode, reason_of(lambda: rig.be.egress_selftest(esnap(rig))),
                ("backend_unavailable", "report_invalid"))
        C.check("  nothing left", egress_left(rig), ({}, {}, []))
        rig.close()


@case("C34 controlled-egress needs the enforcement image and a snapshot bound to THIS attempt; a snapshot never rides another policy")
def _():
    rig = CRig()
    C.check("no enforcement image: unverifiable, nothing created", (reason_of(lambda: rig.be.egress_selftest(esnap(rig)))[0], [c for c in rig.fake.configs if c.get("User") == "10002:10002"]),
            ("unverifiable", []))
    C.check("  ...and the partial stack is gone", egress_left(rig), ({}, {}, []))
    C.check("the worker image as the enforcement image is refused at construction", reason_of(lambda: CB.ContainerBackend(
        rig.fence, image=rig.image, epoch=lambda: "e1", label="trusted_development", runtime_id="rt-1", egress_image=rig.image)), ("image_unverified", "egress_image"))
    rig.close()
    rig = CRig(egress=True)
    n = len(rig.fake.requests)
    for desc, snap in (("another attempt", esnap(rig, attempt="att-2")), ("another run", esnap(rig, run="run-x")), ("no snapshot", None), ("a plain dict", {"hosts": ["x"]})):
        C.check("launch controlled-egress with %s -> egress_snapshot_unbound" % desc, reason_of(lambda: launch(rig, "controlled-egress", egress=snap)),
                ("network_policy_unsupported", "egress_snapshot_unbound"))
        C.check("self-test with %s -> egress_snapshot_unbound" % desc, reason_of(lambda: rig.be.egress_selftest(snap)), ("network_policy_unsupported", "egress_snapshot_unbound"))
    C.check("a snapshot under run-local is refused", reason_of(lambda: launch(rig, "run-local", egress=esnap(rig))), ("network_policy_unsupported", "egress_snapshot_unbound"))
    C.check("allowlist stays refused (D3)", reason_of(lambda: launch(rig, "allowlist", egress=esnap(rig)))[0], "network_policy_unsupported")
    C.check("  no request reached the daemon for any of these", [r for r in rig.fake.requests[n:] if r["method"] != "GET"], [])
    C.check("a service at the egress uid is refused", invalid(lambda: svc(rig, user="10002:10002")), "service")
    C.check("a service at the egress gid is refused", invalid(lambda: svc(rig, user="70:10002")), "service")
    rig.close()


@case("C35 launch/controlled-egress: the run's OWN plane is verified before any service or worker; the worker joins the pod with HTTPS proxy variables only")
def _():
    rig = CRig(profile="autonomous_isolated", egress=True)
    rig.kernel.relay_log = [{"host": "api.anthropic.com", "port": 443, "decision": "allowed", "reason": "spliced", "up": 10, "down": 20, "ms": 5}]
    snap = esnap(rig)
    pg = svc(rig)
    h, ws = launch(rig, "controlled-egress", services=[pg], egress=snap)
    modes = [cmode(c) or c["Labels"].get("wf.kind") for c in rig.fake.configs]
    C.check("order: sandbox, relay, forwarder, check probe, then the service, then the worker", modes, ["sandbox", "relay", "forward", "egress", "svc", "wrk"])
    wrk = rig.fake.configs[-1]
    sid = h.sandbox_id
    C.check("the worker and the service join the recorded sandbox", (wrk["HostConfig"]["NetworkMode"], rig.fake.configs[-2]["HostConfig"]["NetworkMode"]), ("container:" + sid,) * 2)
    C.check("the worker env: the allowlist plus HTTPS_PROXY/https_proxy only (no HTTP_PROXY, no ALL_PROXY)", wrk["Env"], list(CB.WORKER_ENV) + list(CB.PROXY_ENV))
    C.check("  the proxy URL is the pod's loopback forwarder", CB.PROXY_ENV, ("HTTPS_PROXY=http://127.0.0.1:3128", "https_proxy=http://127.0.0.1:3128"))
    C.check("the worker has no /egress bind", wrk["HostConfig"]["Binds"], ["%s:/ws" % ws.volumes["ws"]["name"]])
    relay = by_mode(rig, "relay")[0]
    C.check("the run relay's lifetime: the worker's timeout plus the margin", json.loads(relay["Cmd"][7])["ttl_s"], int(py_spec().timeout_s) + CB.EGRESS_TTL_MARGIN_S)
    C.check("the check probe was removed before the worker started", [c for c in rig.fake.containers.values() if cmode(c["Config"]) == "egress"], [])
    C.check("handle network is egress; the plane is healthy", (h.network, rig.be.health(h)), ("egress", []))
    C.check("resources: sandbox, relay, forwarder, service, worker, the run bridge, the socket volume",
            sorted(r[0] for r in rig.be.resources(h)), ["container"] * 5 + ["network", "volume"])
    log = rig.be.egress_log(h)
    C.check("the relay's log session is kept for the pump (review finding 5)", log is not None, True)
    data = b"".join(d for st, d in log.iter_frames() if st == "stdout")
    C.check("  it carries the relay's connection records (no secret: hosts, ports, decisions, counters)", [json.loads(x) for x in data.splitlines() if x], rig.kernel.relay_log)
    for o in rig.fake.containers.values():
        if cmode(o["Config"]) == "relay":
            rig.fake._exit(o, 137)
    C.check("a relay that died -> health names it (the controller cancels: AC-5.2)", rig.be.health(h), ["relay"])
    st = rig.be.inspect(h)
    C.check("inspect reports the plane", st.detail.get("egress_running"), False)
    rep = rig.be.cancel(h)
    C.check("cancel: worker, service, forwarder, relay and sandbox, each verified", (rep.verified, len(rep.detail["states"])), (True, 5))
    left = rig.be.discard(h)
    C.check("discard: nothing left (containers, the bridge, the socket volume)", (left, egress_left(rig)), ([], ({}, {}, [])))
    rig.close()


@case("C36 launch/controlled-egress fails closed: a plane that fails its check, a relay that dies during launch, a forwarder that leaves the pod; nothing is left")
def _():
    k = Kernel()
    k.egress_tamper = {("proxy", "deny_host"): "200"}
    rig = CRig(egress=True, kernel=k)
    e = C.raises("a run plane that relays a denied host", "network_policy_unsupported", lambda: launch(rig, "controlled-egress", egress=esnap(rig)))
    C.check("  reason; no service or worker was ever created", ((e.detail.get("reason") if e else None), [c for c in rig.fake.configs if c["Labels"].get("wf.kind") in ("svc", "wrk")]),
            ("egress_unverified", []))
    C.check("  nothing left", egress_left(rig), ({}, {}, []))
    rig.close()
    rig = CRig(egress=True)

    def kill_relay(c):
        if c["Config"]["Labels"].get("wf.kind") == "wrk":
            for o in rig.fake.containers.values():
                if cmode(o["Config"]) == "relay":
                    rig.fake._exit(o, 137)
    rig.fake.start_hook = kill_relay
    C.check("a relay that stops once the worker started -> egress_enforcement_lost", reason_of(lambda: launch(rig, "controlled-egress", egress=esnap(rig)))[0], "egress_enforcement_lost")
    C.check("  everything removed (cancel + cleanup; no other path is created)", egress_left(rig), ({}, {}, []))
    rig.close()
    rig = CRig(egress=True)
    rig.fake.create_hook = lambda c: c["HostConfig"].update(NetworkMode="container:" + "e" * 64) if cmode(c["Config"]) == "forward" else None
    C.check("a forwarder the daemon put in another namespace: caught at create", reason_of(lambda: launch(rig, "controlled-egress", egress=esnap(rig))),
            ("ownership_mismatch", "post_create"))
    C.check("  nothing left", egress_left(rig), ({}, {}, []))
    rig.close()
    rig = CRig(egress=True)

    def kill_forwarder(c):
        if cmode(c["Config"]) == "egress":
            for o in rig.fake.containers.values():
                if cmode(o["Config"]) == "forward":
                    rig.fake._exit(o, 137)
    rig.fake.create_hook = kill_forwarder
    e = C.raises("a forwarder that is gone when the check runs: the probe sees no proxy -> refused", "network_policy_unsupported",
                 lambda: launch(rig, "controlled-egress", egress=esnap(rig)))
    C.check("  the positive control and the running check both name it",
            sorted({p["check"] for p in (e.detail.get("problems") or [])} & {"egress_positive_control", "egress_forwarder_running"}) if e else None,
            ["egress_forwarder_running", "egress_positive_control"])
    C.check("  nothing left", egress_left(rig), ({}, {}, []))
    rig.close()


@case("C37 two attempts' planes are disjoint: separate pods, bridges and socket volumes; discarding one leaves the other running")
def _():
    one = CRig(egress=True, attempt="att-1")
    two = CRig(egress=True, attempt="att-2", share=one)
    two.egress_image = one.egress_image
    two.be.egress_image = one.egress_image
    h1, _w1 = launch(one, "controlled-egress", egress=esnap(one))
    h2, _w2 = launch(two, "controlled-egress", egress=esnap(two))
    r1, r2 = one.be.resources(h1), two.be.resources(h2)
    C.check("no resource is shared", set(x[2] for x in r1) & set(x[2] for x in r2), set())
    C.check("each attempt's relay is bound to its own snapshot", sorted(json.loads(c["Cmd"][7])["binding_digest"] for c in by_mode(one, "relay")),
            sorted([esnap(one).binding_digest, esnap(two).binding_digest]))
    one.be.cancel(h1)
    C.check("discarding attempt 1 leaves nothing of it", one.be.discard(h1), [])
    C.check("attempt 2's plane is intact", two.be.health(h2), [])
    two.be.cancel(h2)
    C.check("and attempt 2 then cleans up on its own", two.be.discard(h2), [])
    C.check("nothing left on the daemon", egress_left(one), ({}, {}, []))
    two.close()
    one.close()

@case("C20 TRIPWIRE (detection, not prevention): the backends import no harness adapter and no mutating Docker call sits outside the fence; host.py is the only launcher")
def _():
    names = sorted(f for f in os.listdir(BACKENDS_DIR) if f.endswith(".py"))
    C.check("the module set", names, ["__init__.py", "base.py", "container.py", "egress_relay.py", "host.py", "probe_script.py"])
    for fn in names:
        src = open(os.path.join(BACKENDS_DIR, fn), encoding="utf-8").read()
        C.check("%s: no adapter import, no process primitive, no unfenced mutation%s" % (fn, " (the host launcher may spawn)" if fn == "host.py" else ""),
                tripwire(src, fn, allow_process=fn in ("host.py", "probe_script.py", "egress_relay.py")), [])
    host = open(os.path.join(BACKENDS_DIR, "host.py"), encoding="utf-8").read()
    C.true("host.py is the one launcher: it uses subprocess", "import subprocess" in host)
    C.check("container.py and base.py never import subprocess/socket/os.exec*", [tripwire(open(os.path.join(BACKENDS_DIR, f), encoding="utf-8").read(), f) for f in ("container.py", "base.py")], [[], []])
    # positive controls: the tripwire is shown to catch what it claims to catch
    C.check("control: an adapter import", tripwire("from adapters.runtime import %s\n" % HARNESS), [("adapter_import", "adapters.runtime"), ("adapter_import", HARNESS)])
    C.check("control: a bare mutating call", tripwire("def f(c):\n    return c.container_create('n', {})\n"), [("unfenced_mutation", "container_create")])
    C.check("control: a call inside a fence lambda or a guarded function passes",
            tripwire("def f(c, fence):\n    fence.guarded_call('o', lambda h: c.container_create('n', {}))\n    def go(h):\n        c.container_start('i')\n    fence.guarded_call('o', go)\n"), [])
    C.check("control: a call in a bootstrap hold passes", tripwire("def f(c, fence):\n    with fence.bootstrap_hold(meta=None) as bh:\n        c.container_attach('i')\n"), [])
    C.check("control: a lambda that is not a guard argument is caught", tripwire("def f(c):\n    return map(lambda x: c.container_kill(x), [1])\n"), [("unfenced_mutation", "container_kill")])
    C.check("control: subprocess, os.system and execv are caught", [x[0] for x in tripwire("import subprocess\nimport os\nos.system('x')\nos.execv('a', [])\n")],
            ["process_import", "process_call", "process_call"])
    # the dynamic half: an unhooked client cannot mutate at all (T4), so a backend handed a bare client fails closed instead of bypassing the fence
    rig = CRig()
    bare = T.docker_client(rig.fake.path)
    bare.negotiate()
    C.raises_exc("a mutating call on a client without the fence hook raises before any I/O", D.UnfencedMutation, lambda: bare.container_create("wf-x-00000000-" + "0" * 32, {"Image": rig.image_id}))
    C.check("(the tripwire is a detector: an adapter that spawns a process by another route is not seen; prevention is the backend owning launch)", True, True)
    rig.close()


if __name__ == "__main__":
    C.done()
