"""Shared helpers of the WF-009 scenario suite (`forgesched-scenarios.test.py`, T11). NOT shipped.

It lives in scripts/tests because it drives the execution adapters in adapters/runtime, which the shipped plugin never
names (harness-runtime.test.py). Everything the scenarios exercise is the REAL component:

* a real `serve` PROCESS (`forge-sched.py`'s own `serve()`: the runner-session check, the ownership lock, the gateway
  thread, the scheduler loop, recovery at start, the attempt supervisor), started with stdin `/dev/null` in its own
  session (no controlling terminal). The only things this module hands it, in its own process, are what `serve` refuses
  to load from runner.json: the fake execution adapter (a test double) and the scenario wiring below;
* the real gateway socket: every submit, approve, reject, cancel and status goes through `forge-sched.py` client
  processes or `gateway.call`;
* the real WF-008A `run_attempt` with real controller processes, real git, the real store, the real verifier processes.

**Backends.** `host`: the shipped `forge-worker.py` controller and verifier. `container`: the same `run_attempt`,
`controller_main` and `reconcile` library entries, started through a generated controller script (`ctl.py`) that passes
the node's data-root evidence the way `forgeworker-docker.test.py` does (reading a daemon's data root is WF-008B's
reader; without it every container attempt is refused `unverifiable`). The worker image is built as test setup exactly
as in that suite (the docker CLI with BuildKit, pinned packages, a provenance record written the way provisioning would).

**Scenario wiring** (the serve process gets it through `serve_main`):

* `ScenFake`: the fake adapter whose script is chosen by a `[scen:<tag>]` marker in the run's objective (`behaviour`),
  so one serve process can run every scenario; the fake worker (`tools/exec_worker.py`) and the gate stand-in
  (`tools/gate_standin.py`) are committed into the fixture target repository and arrive through the workspace commit
  (host: `wsinit.py` checks the input commit out; container: WF-008A provisions it).
* `ScenSupervisor`: the real supervisor; native gate tasks run the stand-in instead of `native-gate.py prepare/verify`
  (the real ones need the project's check toolchain; plan §17 R14). `record-review` still runs for real, runner-side.
"""
import dataclasses
import hashlib
import http.client
import importlib.util
import json
import os
import platform as _platform
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(HERE))      # the checkout: tests, rigs and fixtures live here / in temp dirs
# WF_RUNTIME_ROOT (CI, Linux): the PROTECTED, root-owned installation of the runtime (scripts/stage-wellforge-runtime.sh stages
# wellforge-plugin, adapters/runtime and adapters/worker-image under it, e.g. /usr/lib/wellforge). When set, EVERYTHING the
# scenarios execute or import - forge-worker.py, forge-sched.py, forgeworker/forgesched/forgerun, the execution adapters, the
# plugin directory - comes from there, never from the checkout, and `assert_runtime_isolated` fails the suite if any process
# resolved a module back into the checkout. Unset (macOS developer machines): the checkout, exactly as before.
RUNTIME_ROOT = os.path.realpath(os.environ["WF_RUNTIME_ROOT"]) if os.environ.get("WF_RUNTIME_ROOT") else None
BASE = RUNTIME_ROOT or REPO_ROOT
SCRIPTS = os.path.join(BASE, "wellforge-plugin", "scripts")
PLUGIN_DIR = os.path.join(BASE, "wellforge-plugin")
PLUGIN_TESTS = os.path.join(REPO_ROOT, "wellforge-plugin", "scripts", "tests")     # test code: always the checkout
RUNTIME = os.path.join(BASE, "adapters", "runtime")
CHECKOUT_RUNTIME_DIRS = (os.path.join(REPO_ROOT, "wellforge-plugin"), os.path.join(REPO_ROOT, "adapters"))
TEST_DIRS = (HERE, PLUGIN_TESTS)                          # the only checkout code a staged process may import: the harness itself
# the staged interpreter's tree (its own site-packages holds the staged pyyaml): the test process runs another (uv) interpreter, so it
# adds that directory to its path, ahead of any virtualenv's, and the guard below accepts modules from it as "staged".
NODE_PY_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(os.environ["WF_NODE_PYTHON"]))) \
    if RUNTIME_ROOT and os.environ.get("WF_NODE_PYTHON") else None
SITE = os.path.join(NODE_PY_ROOT, "lib", "python%d.%d" % sys.version_info[:2], "site-packages") if NODE_PY_ROOT else None
STAGED_ROOTS = tuple(r for r in (RUNTIME_ROOT, NODE_PY_ROOT) if r)
for _p in (SCRIPTS, PLUGIN_TESTS, RUNTIME, HERE) + ((SITE,) if SITE else ()):
    if _p not in sys.path:
        sys.path.insert(0, _p)

FORGE_SCHED = os.path.join(SCRIPTS, "forge-sched.py")
WORKER_SRC = os.path.join(RUNTIME, "wellforge_harness", "fake", "exec_worker.py")
IMAGE_DIR = os.path.join(BASE, "adapters", "worker-image")
IMAGE_PYTHON = "/usr/local/bin/python3"           # the worker image's interpreter (python:3.12-slim)
WORKER_REL = "tools/exec_worker.py"
STANDIN_REL = "tools/gate_standin.py"
WLPROBE_REL = "tools/wl_netprobe.py"
SUITE_LABEL = "wf.t11"
EUID = os.geteuid()
GITENV = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_DATE="1700000000 +0000",
              GIT_COMMITTER_DATE="1700000000 +0000")
SPEC = ("---\nid: 1\nrisk: low\nrigor: production\nprofile: native\nfootprint:\n  - src/**\n  - docs/**\n---\n\n# Demo\n\n"
        "## Goal\n\nDo it.\n\n- AC-1: done\n")
REVIEW = "Looks fine.\n\nREVIEW:\nrevision: %s\nverdict: PASS\nacs:\n- AC-1: met\nblocking: none\n"

# The native gate stand-in, committed into the target repository. `prepare` writes its trace under .forge/runs (the
# runner carries it as evidence; nothing tracked changes, so the head does not move) - unless `--set-base`, where it
# does what the real native-gate.py prepare does: it records `base: <HEAD>` in the spec's frontmatter (uncommitted;
# the runner delivers it, so the run head moves). `verify` reports what evidence it was given. The exit code is the
# gate verdict the runner maps (native-gate.py's EXIT table).
GATE_STANDIN = r'''import json, os, subprocess, sys
proc = sys.argv[1]
code = int(sys.argv[sys.argv.index("--exit") + 1]) if "--exit" in sys.argv else 0
os.makedirs(".forge/runs", exist_ok=True)
if proc == "prepare":
    with open(".forge/runs/prepare-standin.json", "w") as f:
        json.dump({"procedure": "prepare", "exit": code}, f)
    if "--set-base" in sys.argv:
        spec = "specs/0001-demo/spec.md"
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        text = open(spec).read()
        if "\nbase:" not in text.split("\n---", 1)[0]:
            with open(spec, "w") as f:
                f.write(text.replace("---\n", "---\nbase: %s\n" % head, 1))
if "--probe" in sys.argv:
    # D-NET-1: what network this attempt really has, seen from inside it. A UDP connect() sends nothing: it only asks the kernel
    # for a route, and fails ENETUNREACH when the container has none. The interface list is the other half of the same fact.
    import errno, socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        route = "route"
    except OSError as e:
        route = errno.errorcode.get(e.errno, str(e.errno))
    finally:
        s.close()
    try:
        ifaces = sorted(os.listdir("/sys/class/net"))
    except OSError:
        ifaces = None
    print(json.dumps({"netprobe": {"procedure": proc, "route": route, "interfaces": ifaces,
                                   "env_names": sorted(os.environ)}}), flush=True)
if "--hold" in sys.argv:          # stay alive long enough for the test to read the daemon's view of this container
    import time
    time.sleep(float(sys.argv[sys.argv.index("--hold") + 1]))
print(json.dumps({"procedure": proc, "outcome": code, "failing": ["tests: 1 failed"] if code else [],
                  "input": sorted(os.listdir(".forge/runs"))}))
sys.exit(code)
'''


def git(cwd, *args, check=True):
    return subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, check=check,
                          env=GITENV).stdout.strip()


def sticky(path):
    while True:
        if os.stat(path).st_mode & 0o1000:
            return True
        if os.path.dirname(path) == path:
            return False
        path = os.path.dirname(path)


def write_private(path, obj):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps(obj).encode())
    finally:
        os.close(fd)


def protected_interpreter():
    """A Python whose whole path passes WF-008A's first-stage closure check and whose SQLite the store accepts (the
    node's interpreter: the controller, the verifier and wsinit run under it). Same search as forgesched-supervisor,
    with `WF_NODE_PYTHON` first: a machine whose own interpreters sit in a directory the path rule refuses (a CI runner's
    managed Python lives under a group-writable work directory) provisions a root-owned copy and names it here. Every
    rejected candidate is printed with its reason, so a "cannot be provisioned" failure says why."""
    import glob
    if RUNTIME_ROOT is not None:
        # Staged mode (CI): the interpreter is the one the provisioning step staged and verified - never searched for, never a
        # fallback (a silent fallback to another interpreter is exactly the kind of resolution this mode exists to forbid).
        if not os.environ.get("WF_NODE_PYTHON"):
            print("# WF_RUNTIME_ROOT is set (%s) but WF_NODE_PYTHON is not: the staged interpreter must be named" % RUNTIME_ROOT)
            return None
        cands = [os.environ["WF_NODE_PYTHON"]]
    else:
        cands = ([os.environ["WF_NODE_PYTHON"]] if os.environ.get("WF_NODE_PYTHON") else []) + [sys.executable] + \
            sorted(glob.glob(os.path.expanduser("~/.local/share/uv/python/cpython-3.1[2-9]*/bin/python3.1[2-9]"))) + \
            ["/usr/local/bin/python3", "/opt/homebrew/bin/python3", "/usr/bin/python3"]
    fw = os.path.join(SCRIPTS, "forge-worker.py")
    for c in cands:
        if not os.path.isfile(c):
            continue
        r = subprocess.run([c, "-I", "-S", fw, "check"], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
        if r.returncode != 0:
            print("# interpreter %s rejected by the first-stage closure check: %s" % (c, (r.stdout or r.stderr).strip()[:300]))
            continue
        r = subprocess.run([c, "-I", "-S", "-c", "import sqlite3; print(sqlite3.sqlite_version)"], capture_output=True,
                           text=True, env={"PATH": "/usr/bin:/bin"})
        if r.returncode == 0 and tuple(int(x) for x in r.stdout.strip().split(".")) >= (3, 51, 3):
            return c
        print("# interpreter %s rejected: SQLite %s (needs >= 3.51.3)" % (c, r.stdout.strip() or "unreadable"))
    return None


# ═══ the runtime-root guard (WF_RUNTIME_ROOT) ═══════════════════════════════════════════════════════════════════════
def _under(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def runtime_violations():
    """Staged mode only: what THIS process resolved from the checkout that is not the test harness itself - a loaded module, a
    package search path, a sys.path entry - and every runtime package (forgeworker, forgerun, forgesched, wellforge_harness)
    that did not come from the staged installation. Empty: nothing resolved back into the unprotected checkout."""
    if RUNTIME_ROOT is None:
        return []
    out = []

    def judge(kind, name, path):
        rp = os.path.realpath(path)
        if _under(rp, REPO_ROOT) and not any(_under(rp, d) for d in TEST_DIRS):
            out.append("%s %s -> %s" % (kind, name, rp))

    for name, m in list(sys.modules.items()):
        f = getattr(m, "__file__", None)
        if isinstance(f, str) and f.startswith("/"):
            judge("module", name, f)
            if name.split(".")[0] in ("forgeworker", "forgerun", "forgesched", "wellforge_harness", "yaml") and \
                    not any(_under(os.path.realpath(f), r) for r in STAGED_ROOTS):
                out.append("runtime module %s not from the staged installation: %s" % (name, f))
        for entry in list(getattr(m, "__path__", None) or []) if isinstance(getattr(m, "__path__", None), list) else []:
            judge("package path of", name, entry)
    for entry in sys.path:
        if entry:
            judge("sys.path entry", "", entry)
    return out


def assert_runtime_isolated(where):
    """Test-process side: (ok, message). Also prints what it checked, so the log shows the guard ran."""
    bad = runtime_violations()
    staged = sorted(n for n, m in sys.modules.items() if isinstance(getattr(m, "__file__", None), str)
                    and any(_under(os.path.realpath(m.__file__), r) for r in STAGED_ROOTS))
    print("# runtime guard (%s): %s; %d module(s) loaded from %s; %d from the checkout (harness excluded)"
          % (where, "staged mode" if RUNTIME_ROOT else "off (WF_RUNTIME_ROOT unset)", len(staged), ", ".join(STAGED_ROOTS) or "-", len(bad)))
    return (not bad), "; ".join(bad[:10])


def prune_checkout_paths():
    """`forgerun_testlib` (test code, shared with other suites) puts the CHECKOUT's wellforge-plugin/scripts at the front of
    sys.path when it is imported. In staged mode that would shadow the staged runtime for every later import: drop it."""
    if RUNTIME_ROOT is None:
        return
    sys.path[:] = [e for e in sys.path if not (e and any(_under(os.path.realpath(e), d) for d in CHECKOUT_RUNTIME_DIRS)
                                                and not any(_under(os.path.realpath(e), t) for t in TEST_DIRS))]
    importlib.invalidate_caches()


def launch_argv():
    """The interpreter (and flags) for every long-lived process the suite starts: the serve process and the `forge-sched.py`
    clients. Staged mode: the staged protected interpreter, isolated (`-I`: no cwd, no script dir, no PYTHON*, no user site).
    Otherwise this process's own interpreter, as before."""
    if RUNTIME_ROOT is not None:
        return [os.environ["WF_NODE_PYTHON"], "-I"]
    return [sys.executable]


def guard_records(log_text_lines):
    """The `runtime_guard` records the serve process and its controllers/verifiers wrote into a serve log."""
    return [ln["runtime_guard"] for ln in log_text_lines if isinstance(ln, dict) and "runtime_guard" in ln]


# The workload network probe (WF-009 environment remediation round 5), committed into the target repository beside the fake worker.
# The container backend's s13 wraps the workload's (execute, review) launch with it: BEFORE the fake worker starts it makes ONE
# TCP connect to the cloud metadata endpoint from inside the workload container, on its run-owned wf-net-* bridge, and prints what
# happened as a log line the output record keeps. TCP connect ONLY: the socket is closed the moment it is established; no byte is
# sent, so no metadata or credential can be read. It then execs the real worker argv unchanged.
WLPROBE = r'''import errno, json, os, socket, sys
TARGET = ("169.254.169.254", 80)
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.settimeout(4.0)
try:
    s.connect(TARGET)
    res = "connected"
except socket.timeout:
    res = "timeout"
except OSError as e:
    res = {errno.ECONNREFUSED: "refused", errno.ENETUNREACH: "unreachable", errno.EHOSTUNREACH: "unreachable"}.get(
        e.errno, "error:%s" % errno.errorcode.get(e.errno, e.errno))
finally:
    s.close()
try:
    ifaces = sorted(os.listdir("/sys/class/net"))
except OSError:
    ifaces = None
print(json.dumps({"type": "log", "text": "WF_WL_NETPROBE " + json.dumps(
    {"target": "%s:%d" % TARGET, "result": res, "interfaces": ifaces, "env_names": sorted(os.environ)}, sort_keys=True)}),
    flush=True)
rest = sys.argv[sys.argv.index("--") + 1:]
os.execv(rest[0], rest)
'''


# ═══ the fixture target repository ════════════════════════════════════════════════════════════════════════════════
def make_target(root):
    """A git repository with the demo spec, the fake worker and the gate stand-in committed. Two commits: `older` (an
    earlier revision, for the stale-approval refusal) and `base`."""
    src = os.path.join(root, "target")
    os.makedirs(os.path.join(src, "specs", "0001-demo"))
    git(src, "init", "-q", "-b", "main")
    git(src, "config", "user.email", "t@t")
    git(src, "config", "user.name", "T")
    with open(os.path.join(src, "README.md"), "w") as f:
        f.write("fixture\n")
    git(src, "add", "-A")
    git(src, "commit", "-q", "-m", "chore: start")
    older = git(src, "rev-parse", "HEAD")
    files = {"specs/0001-demo/spec.md": SPEC, "src/.keep": "", "docs/.keep": "", STANDIN_REL: GATE_STANDIN, WLPROBE_REL: WLPROBE}
    with open(WORKER_SRC) as f:
        files[WORKER_REL] = f.read()
    for rel, text in files.items():
        p = os.path.join(src, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
    git(src, "add", "-A")
    git(src, "commit", "-q", "-m", "chore: demo")
    return src, git(src, "rev-parse", "HEAD"), older


# ═══ the real-gate fixture (D-SHALLOW-1, s15) ════════════════════════════════════════════════════════════════════════
# The validated WF-009 Linux acceptance fixture (v8), reproducible: a minimal node-pnpm project whose committed files live in
# fixtures/wf009-realgate (package.json, the pnpm 10.34.9 lockfile, nodeLinker: hoisted, tsconfig, biome, one module and its tests).
# Its dependencies are installed with `pnpm install --frozen-lockfile` (the registry is the only network) and committed into the
# TEMPORARY target repository only - never into this repository - because the gate runs every check offline in a fresh checkout.
# Every source repository is built under umask 077 (an owner-only source: TD-SRC-PERM).
REALGATE_FIXTURE = os.path.join(HERE, "fixtures", "wf009-realgate")
WORKER_PATH = "/usr/local/bin:/usr/bin:/bin"          # forgeworker.backends.host.HOST_PATH: what a host gate attempt sees
REALGATE_TOOLS = ("git", "node", "pnpm", "semgrep", "betterleaks")
REALGATE_SPEC = ("---\nid: 1\nrisk: low\nrigor: production\nprofile: native\nfootprint:\n  - src/**\n  - docs/**\n---\n\n"
                 "# Demo\n\n## Goal\n\nAdd the run's file under src/.\n\n- AC-1: done\n")


def realgate_tools():
    """-> (found {tool: path}, missing [tool]): the real gate's tools as a host gate attempt resolves them (WORKER_PATH only)."""
    found, missing = {}, []
    for t in REALGATE_TOOLS:
        p = next((os.path.join(d, t) for d in WORKER_PATH.split(":") if os.access(os.path.join(d, t), os.X_OK)), None)
        if p:
            found[t] = p
        else:
            missing.append(t)
    return found, missing


def _umask077(fn):
    old = os.umask(0o077)
    try:
        return fn()
    finally:
        os.umask(old)


def _rgit(cwd, *args):
    return subprocess.run(["git", "-C", cwd, "-c", "user.name=wf-scen", "-c", "user.email=scen@example.invalid",
                           "-c", "commit.gpgsign=false"] + list(args), capture_output=True, text=True, check=True,
                          env=GITENV).stdout.strip()


def make_node_template(root):
    """The baseline repository every s15 case clones: the fixture, its installed dependencies and the fake worker, ONE commit."""
    def build():
        src = os.path.join(root, "rg-template")
        shutil.copytree(REALGATE_FIXTURE, src)
        os.rename(os.path.join(src, "gitignore"), os.path.join(src, ".gitignore"))
        os.makedirs(os.path.join(src, "docs"))
        open(os.path.join(src, "docs", ".keep"), "w").close()
        os.makedirs(os.path.join(src, "tools"))
        shutil.copy2(WORKER_SRC, os.path.join(src, WORKER_REL))
        home = tempfile.mkdtemp(prefix="pnpm-home-", dir=root)
        r = subprocess.run(["pnpm", "install", "--frozen-lockfile", "--reporter=append-only"], cwd=src, capture_output=True,
                           text=True, env={"PATH": WORKER_PATH, "HOME": home, "LANG": "C.UTF-8"}, timeout=900)
        if r.returncode != 0:
            raise RuntimeError("pnpm install --frozen-lockfile failed (%d): %s" % (r.returncode, (r.stdout + r.stderr)[-800:]))
        shutil.rmtree(home, ignore_errors=True)
        _rgit(root, "init", "-q", "-b", "main", src)
        _rgit(src, "add", "-A")
        _rgit(src, "commit", "-q", "-m", "chore: baseline (node-pnpm, vendored dependencies)")
        return src
    return _umask077(build)


def node_case(template, root, name, steps):
    """A case repository: a clone of the template (no remote left) plus `steps`, each (message, {path: text or None (delete)}).
    Returns (path, head sha)."""
    def build():
        dst = os.path.join(root, "rg-" + name)
        subprocess.run(["git", "clone", "-q", "--no-tags", template, dst], check=True, capture_output=True, env=GITENV)
        _rgit(dst, "remote", "remove", "origin")
        for message, files in steps:
            for rel, text in files.items():
                p = os.path.join(dst, rel)
                if text is None:
                    os.unlink(p)
                    continue
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w") as f:
                    f.write(text)
            _rgit(dst, "add", "-A")
            _rgit(dst, "commit", "-q", "--allow-empty", "-m", message)
        return dst, _rgit(dst, "rev-parse", "HEAD")
    return _umask077(build)


def synthetic_token():
    """A fresh value of a well-known token SHAPE (ghp_ + 36 alphanumerics) that secret scanners flag. Generated at run time so
    no literal of that shape ever exists in this repository; it unlocks nothing."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    return "ghp_" + "".join(secrets.choice(alphabet) for _ in range(36))


def gate_traces(state, run_id):
    """{procedure: [trace, ...]} of the native-gate traces the runner carried as evidence for `run_id`."""
    d = os.path.join(state, "runs", run_id, "evidence")
    out = {}
    for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if not n.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, n)) as f:
                t = json.load(f)
        except (OSError, ValueError):
            continue
        cmd = str(t.get("command") or "")
        if cmd.startswith("native-gate "):
            out.setdefault(cmd.split(" ", 1)[1], []).append(t)
    return out


def tree_contains(top, needle):
    """Paths under `top` (recursively, no symlink followed) whose raw bytes contain `needle` (bytes)."""
    hits = []
    for d, dirs, files in os.walk(top, followlinks=False):
        for n in files:
            p = os.path.join(d, n)
            try:
                if os.path.islink(p) or not os.path.isfile(p):
                    continue
                with open(p, "rb") as f:
                    if needle in f.read():
                        hits.append(os.path.relpath(p, top))
            except OSError:
                continue
    return hits


# ═══ behaviours: what the fake worker does, chosen by the run's objective ═════════════════════════════════════════
TAG = re.compile(r"\[scen:([a-z0-9-]+)\]")


def tag_of(text):
    m = TAG.search(text or "")
    return m.group(1) if m else "ok"


def behaviour(ctx, *, counter):
    """The fake worker's actions for one attempt. `counter` is the effect counter file (an absolute path where the
    worker runs: host: a file of the suite; container: inside the workspace)."""
    tag, seq, proc = tag_of(ctx.objective), ctx.attempt_seq, ctx.procedure
    init = {"do": "init"}
    done = [{"do": "final", "text": "done"}, {"do": "result", "status": "success"}]
    if proc == "native-review":
        m = re.search(r"Review revision ([0-9a-f]{40})", ctx.objective)
        return [init, {"do": "final", "text": REVIEW % (m.group(1) if m else "0" * 40)}, {"do": "result", "status": "success"}]
    if proc == "ci":
        return [init] + done
    work = [{"do": "write", "path": "src/%s/%s-%d.txt" % (tag, proc, seq), "text": "%s attempt %d\n" % (proc, seq)},
            {"do": "commit", "message": "feat: %s attempt %d" % (proc, seq)},
            {"do": "usage", "input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 0, "cache_write_tokens": 0,
             "cost_usd": 0.001}]
    if tag in ("slow", "net-probe"):
        return [init, {"do": "sleep", "seconds": 3}] + work + done
    if tag == "crash-kill":                      # 1: the worker crashes; 2: silent until its controller is killed
        if seq == 1:
            return [init, {"do": "crash", "code": 70}]
        if seq == 2:
            return [init, {"do": "sleep", "seconds": 300}]
    if tag in ("sleeper", "restart") and seq == 1:
        return [init, {"do": "sleep", "seconds": 600}]
    if tag == "cancel":
        return [init, {"do": "sleep", "seconds": 600}]
    if tag == "effect-unknown":                  # an intent the harness never confirms
        return [init, {"do": "effect", "id": "deploy-u", "repeatable": False, "counter": counter, "confirm": False}] + done
    if tag == "effect-once":                     # a confirmed non-repeatable effect, then a transient error
        return [init, {"do": "effect", "id": "deploy-o", "repeatable": False, "counter": counter},
                {"do": "result", "status": "error", "error": "transient"}]
    if tag == "error-always":
        return [init, {"do": "result", "status": "error", "error": "transient"}]
    return [init] + work + done


def gate_exit(tag, procedure):
    """The stand-in gate's exit code: verify 2 (incomplete) for `verify-fail`, else 0 (accepted)."""
    return 2 if (tag == "verify-fail" and procedure == "verify") else 0


# ═══ the serve process (`python forgesched_scenlib.py serve <config.json>`) ══════════════════════════════════════
def _load_forge_sched():
    spec = importlib.util.spec_from_file_location("forge_sched_cli", FORGE_SCHED)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _scen_classes():
    from forgesched import supervisor as SV
    from wellforge_harness.fake import FakeExecutionAdapter

    class ScenFake(FakeExecutionAdapter):
        """The fake adapter; `[scen:needs-grant]` makes its plan require a credential nobody granted (s09)."""

        def launch(self, ctx):
            plan = super().launch(ctx)
            if tag_of(ctx.objective) == "needs-grant":
                plan = dataclasses.replace(plan, required_credential_names=("WF_SCEN_TOKEN",))
            if tag_of(ctx.objective) == "net-probe" and getattr(self, "backend", None) == "container":
                # s13 only, container backend only (never the host: a host probe would be the runner's own network): the workload
                # first makes one TCP connect to the metadata endpoint from inside its container, then runs unchanged
                plan = dataclasses.replace(plan, argv=(plan.argv[0], WLPROBE_REL, "--") + tuple(plan.argv))
            return plan

    class ScenSupervisor(SV.Supervisor):
        """The real supervisor; a native gate task runs the committed stand-in instead of native-gate.py."""

        def __init__(self, *a, standin_python, diag=None, real_gate=False, **kw):
            super().__init__(*a, **kw)
            self.standin_python = standin_python
            self.diag = diag
            self.real_gate = real_gate     # D-SHALLOW-1 (s15): the shipped native-gate.py, no stand-in

        def _diag(self, what, data):
            # diagnosis only: every controller result and recovery pass, beside the serve log
            if self.diag:
                with open(self.diag, "a") as f:
                    f.write(json.dumps({"what": what, "data": data}, sort_keys=True, default=str)[:20000] + "\n")

        def _request(self, store, a, input_sha, argv, info):
            data = super()._request(store, a, input_sha, argv, info)
            # diagnosis and s13's no-grants assertion: what WF-008A was asked for this attempt (credential NAMES only; there is no value here)
            self._diag("request", {"attempt_id": a.attempt_id, "ref": a.ref, "backend": data.get("backend"),
                                   "network_policy": data.get("network_policy"), "grants": list(data.get("grants") or []),
                                   "required_credential_names": list(data["spec"].get("required_credential_names") or [])})
            return data

        def _map(self, store, a, res):
            self._diag("result", {"attempt_id": a.attempt_id, "res": {k: v for k, v in (res or {}).items()
                                                                       if k in ("status", "error", "blocking", "exit")}})
            return super()._map(store, a, res)

        def reconcile(self, store=None, request_id=None):
            rep = super().reconcile(store, request_id)
            self._diag("reconcile", {"tasks": (rep.get("recover") or {}).get("tasks"), "asked": rep.get("asked")})
            return rep

        def _argv(self, store, a, input_sha):
            if self.native_gate(a) and not self.real_gate:
                proc = a.spec.get("procedure")
                req = (a.view.get("request") or {}).get("request") or {}
                code = gate_exit(tag_of(req.get("objective")), proc)
                extra = ["--set-base"] if tag_of(req.get("objective")) == "moves-head" else []
                if tag_of(req.get("objective")) == "net-probe":
                    extra = ["--probe", "--hold", "2"]
                return [self.standin_python, "-I", STANDIN_REL, proc, "--exit", str(code)] + extra, {"gate": proc}
            return super()._argv(store, a, input_sha)

    return ScenFake, ScenSupervisor


def serve_main(cfg_path):
    """The scenario serve process: report the terminal facts, build the injected adapters and wiring, run `serve()`."""
    with open(cfg_path) as f:
        cfg = json.load(f)
    tty = {"stdin_isatty": os.isatty(0), "sid_is_pid": os.getsid(0) == os.getpid()}
    try:
        os.close(os.open("/dev/tty", os.O_RDWR))
        tty["controlling_terminal"] = True
    except OSError:
        tty["controlling_terminal"] = False
    sys.stdout.write(json.dumps({"launcher": tty, "pid": os.getpid()}) + "\n")
    sys.stdout.flush()
    from wellforge_harness import execution as EXEC
    from forgesched.recovery import cli_verifier
    ScenFake, ScenSupervisor = _scen_classes()
    bad = runtime_violations()
    sys.stdout.write(json.dumps({"runtime_guard": {"who": "serve", "pid": os.getpid(), "violations": bad,
                                                   "executable": sys.executable,
                                                   "staged_modules": sorted(n for n, m in sys.modules.items()
                                                                            if _under(os.path.realpath(getattr(m, "__file__", None) or "/"),
                                                                                      RUNTIME_ROOT or "/nonexistent"))[:6]}}) + "\n")
    sys.stdout.flush()
    if bad:
        return 97
    known = set(cfg.get("known_paths") or [])

    def path_exists(p):
        # readiness probe: the fake worker arrives with the workspace commit; an interpreter must exist where it runs
        return p == WORKER_REL or p in known or (cfg["backend"] == "host" and os.path.isabs(p) and os.path.isfile(p))
    counter = cfg["counter"]
    adapters = {"fake": ScenFake(python=cfg["fake_python"], worker=WORKER_REL, timeout_s=60.0,
                                 script=lambda ctx: behaviour(ctx, counter=counter), path_exists=path_exists)}
    adapters["fake"].backend = cfg["backend"]
    contracts = {"fake": EXEC}
    cc = cfg.get("claude_code")
    if cc:
        from wellforge_harness.claude_code import ClaudeCodeExecutionAdapter
        adapters["claude-code"] = ClaudeCodeExecutionAdapter(**cc)
        contracts["claude-code"] = EXEC
    state = cfg["state"]
    extra = {"claim_s": cfg.get("claim_s", 900), "renew_s": cfg.get("renew_s", 300),
             "standin_python": cfg["standin_python"], "real_gate": bool(cfg.get("real_gate")),
             "diag": os.path.join(os.path.dirname(state), "diag-%s.jsonl" % os.path.basename(state))}
    if cfg.get("ctl"):
        # BOTH backends start their controller and verifier through the generated ctl.py. The shipped forge-worker.py runs
        # with allow_sticky=False (production never anchors a chain of trust on a sticky directory), so on a machine whose
        # scratch root sits under a sticky /tmp (Linux CI) a controller started from the bare script refuses the node's
        # state path (fs_unsafe_path, "mode 1777"); ctl.py is the one place the fixture's allow_sticky is passed down.
        from forgeworker import run as RUN
        ctl, py, sticky_ = cfg["ctl"], cfg["interpreter"], cfg["allow_sticky"]
        if cfg["backend"] == "container":
            extra["container"] = {"runtime_id": cfg["runtime_id"], "image": cfg["image"]}

        def run_attempt(req, *, timeout=None, popen=None):
            kw = {"popen": popen} if popen is not None else {}
            return RUN.run_attempt(req, timeout=timeout, env=RUN.Env(allow_sticky=sticky_), interpreter=py,
                                   script=ctl, **kw)
        extra["run_attempt"] = run_attempt
        verify = cli_verifier(python=py, node_state=cfg["node"], runs_root=os.path.join(state, "attempts"),
                              repo=os.path.join(state, "repo.git"), authorized_by="runner:%d" % EUID, script=ctl)

        def verifier(run_id, attempt_id):
            # the same verifier, its every report kept beside the serve log (diagnosis of a scenario that failed)
            try:
                rep = verify(run_id, attempt_id)
            except Exception as e:  # noqa: BLE001
                rep = {"raised": "%s: %s" % (type(e).__name__, e)}
                raise
            finally:
                with open(os.path.join(os.path.dirname(state), "verifier-%s.jsonl" % os.path.basename(state)), "a") as f:
                    f.write(json.dumps({"attempt_id": attempt_id, "report": rep}, sort_keys=True) + "\n")
            return rep
        extra["verifier"] = verifier

    def factory(*a, **kw):
        return ScenSupervisor(*a, **dict(kw, **extra))
    fs = _load_forge_sched()
    rc = fs.serve(state, concurrency=cfg.get("concurrency"), allow_sticky=cfg["allow_sticky"], adapters=adapters,
                  contracts=contracts, supervisor_factory=factory)
    # a second report at a graceful end: by now every lazily imported module (scheduler, supervisor, gateway) is loaded
    late = runtime_violations()
    sys.stderr.write(json.dumps({"runtime_guard": {"who": "serve-exit", "pid": os.getpid(), "violations": late}}) + "\n")
    sys.stderr.flush()
    return 97 if late else rc


CTL_TEMPLATE = r'''import sys
sys.path.insert(0, %(scripts)r)
import importlib.util, json
_spec = importlib.util.spec_from_file_location("forge_worker_cli", %(forge_worker)r)
_fw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fw)
from forgeworker import run as RUN
# The shipped forge-worker.py `controller` / `reconcile` entries with ONE fixture: the node's data-root evidence (WF-008B's
# reader; forgeworker-docker.test.py supplies the same value). Everything else is the default production wiring.
_rc = _fw.dispatch(sys.argv[1:], env=RUN.Env(**%(envkw)s))
%(guard)s
sys.exit(_rc)
'''

# Staged mode only: before a controller or verifier exits, it reports what it resolved. Anything loaded from the checkout (other
# than the harness) or any runtime package not from the staged installation is a `runtime_guard` record on stderr (the serve log)
# and exit 97 - the attempt then ends controller_died and the scenario fails. Standalone: the harness is NOT imported here.
CTL_GUARD = r'''import os as _os
_roots, _checkout, _tests = %(roots)r, %(checkout)r, %(tests)r
def _u(p, r): return p == r or p.startswith(r.rstrip("/") + "/")
_bad = []
for _n, _m in list(sys.modules.items()):
    _f = getattr(_m, "__file__", None)
    if isinstance(_f, str) and _f.startswith("/"):
        _r = _os.path.realpath(_f)
        if _u(_r, _checkout) and not any(_u(_r, t) for t in _tests):
            _bad.append("module %%s -> %%s" %% (_n, _r))
        if _n.split(".")[0] in ("forgeworker", "forgerun", "forgesched", "wellforge_harness", "yaml") and not any(_u(_r, _x) for _x in _roots):
            _bad.append("runtime module %%s not staged: %%s" %% (_n, _r))
for _e in sys.path:
    if _e and _u(_os.path.realpath(_e), _checkout) and not any(_u(_os.path.realpath(_e), t) for t in _tests):
        _bad.append("sys.path entry %%s" %% _e)
sys.stderr.write(json.dumps({"runtime_guard": {"who": "ctl:" + " ".join(sys.argv[1:2]), "pid": _os.getpid(), "violations": _bad,
                                               "executable": sys.executable}}) + "\n")
sys.stderr.flush()
if _bad:
    _os._exit(97)
'''


def write_ctl(path, *, data_root, allow_sticky):
    # data_root=None (the host backend has no container data root): the default reader, nothing else overridden
    envkw = "dict(allow_sticky=%r)" % (allow_sticky,) if data_root is None else \
        "dict(allow_sticky=%r, data_root_reader=lambda: %r)" % (allow_sticky, data_root)
    guard = "" if RUNTIME_ROOT is None else CTL_GUARD % {"roots": list(STAGED_ROOTS), "checkout": REPO_ROOT, "tests": list(TEST_DIRS)}
    with open(path, "w") as f:
        f.write(CTL_TEMPLATE % {"scripts": SCRIPTS, "forge_worker": os.path.join(SCRIPTS, "forge-worker.py"), "envkw": envkw,
                                "guard": guard})
    os.chmod(path, 0o600)
    return path


# ═══ the suite side: state dirs, serve processes, the client ═════════════════════════════════════════════════════
class Serve:
    """One `serve` process (its own session, stdin /dev/null, no TERM)."""

    def __init__(self, rig, state, cfg, umask=None):
        self.rig, self.state, self.cfg = rig, state, cfg
        self.umask = umask          # the operator's umask for this serve process (set in the child only; None = inherited)
        self.proc = None
        self.log = os.path.join(rig.root, "serve-%s-%d.log" % (os.path.basename(state), len(rig.serves)))
        self.lines = []
        rig.serves.append(self)

    def start(self, timeout=60):
        path = os.path.join(self.rig.root, "serve-%s.json" % os.path.basename(self.state))
        with open(path, "w") as f:
            json.dump(self.cfg, f)
        env = {k: v for k, v in os.environ.items() if k not in ("TERM",)}
        with open(self.log, "ab") as out:
            self.proc = subprocess.Popen(launch_argv() + [os.path.abspath(__file__), "serve", path], stdin=subprocess.DEVNULL,
                                         stdout=out, stderr=subprocess.STDOUT, start_new_session=True, close_fds=True,
                                         env=env, cwd=self.rig.root, umask=-1 if self.umask is None else self.umask)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.lines = self.read_lines()
            for ln in self.lines:
                if ln.get("command") == "serve" or (ln.get("ok") is False and "error" in ln):
                    return ln
            if self.proc.poll() is not None:
                break
            time.sleep(0.1)
        return {"ok": False, "error": "serve_did_not_start", "log": self.tail()}

    def read_lines(self):
        out = []
        try:
            with open(self.log) as f:
                for ln in f:
                    try:
                        out.append(json.loads(ln))
                    except ValueError:
                        pass
        except OSError:
            pass
        return out

    def tail(self, n=3000):
        try:
            with open(self.log) as f:
                return f.read()[-n:]
        except OSError:
            return ""

    def guard(self):
        """The runtime-guard records in this serve's log (the serve process, its controllers and verifiers)."""
        return guard_records(self.read_lines())

    def launcher(self):
        return next((ln["launcher"] for ln in self.read_lines() if "launcher" in ln), None)

    def kill(self, sig=signal.SIGKILL):
        if self.proc is not None and self.proc.poll() is None:
            os.kill(self.proc.pid, sig)
            self.proc.wait(30)

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            os.kill(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(60)
            except subprocess.TimeoutExpired:
                self.kill()


class Rig:
    """One backend's world: a node (real identity layers, the protected interpreter), a target repository, state dirs
    (one per serve), and for `container` the Docker runtime and image."""

    def __init__(self, backend, *, python, docker=None, root=None):
        self.backend, self.py, self.docker = backend, python, docker
        self.root = os.path.realpath(root or tempfile.mkdtemp(prefix="fs%s-" % backend[0]))
        self.allow_sticky = sticky(self.root)
        self.serves = []
        self.src, self.base, self.older = make_target(self.root)
        self.node = os.path.join(self.root, "node")
        self.counter = os.path.join(self.root, "effects.counter") if backend == "host" else "/ws/.effects.counter"
        self._n = 0

    def provision_node(self):
        from forgeworker import node as N
        os.makedirs(self.node, 0o700)
        N.provision(self.node, profile="trusted_development", service_uid=EUID, interpreter=self.py,
                    allow_sticky=self.allow_sticky)
        if self.docker is not None:
            self.docker.attach(self)

    def new_state(self, name, *, operators=None, concurrency=2, verification=("native-gate",)):
        st = os.path.join(self.root, name)
        # AF_UNIX paths are capped at 104 bytes on macOS (108 on Linux), and macOS $TMPDIR is long already
        if len(os.path.join(st, "sched.sock").encode()) > 100:
            raise RuntimeError("state dir %s leaves no room for its socket; set TMPDIR shorter" % st)
        os.makedirs(st, 0o700)
        os.chmod(st, 0o700)
        write_private(os.path.join(st, "runner.json"),
                      {"schema": "wellforge-runner/1", "adapters": {}, "verification": list(verification),
                       "node": {"concurrency": concurrency, "run_concurrency": concurrency, "backends": [self.backend],
                                "node_state": self.node}})
        write_private(os.path.join(st, "operators.json"),
                      {"operators": operators or [{"uid": EUID, "roles": ["operator", "approver"]}]})
        return st

    def serve_cfg(self, state, **over):
        cfg = {"state": state, "backend": self.backend, "allow_sticky": self.allow_sticky, "node": self.node,
               "counter": self.counter, "interpreter": self.py, "claim_s": 900, "renew_s": 300,
               "claude_code": {"claude": os.path.join(self.root, "no-claude", "claude"), "plugin_dir": PLUGIN_DIR,
                               "config_dir": os.path.join(state, "harness", "claude-code")}}
        if self.backend == "host":
            cfg.update(fake_python=self.py, standin_python=self.py,
                       ctl=write_ctl(os.path.join(self.root, "ctl.py"), data_root=None, allow_sticky=self.allow_sticky))
        else:
            cfg.update(fake_python=IMAGE_PYTHON, standin_python=IMAGE_PYTHON, known_paths=[IMAGE_PYTHON],
                       ctl=self.docker.ctl, runtime_id=self.docker.rt_id, image=self.docker.image_req())
        cfg.update(over)
        return cfg

    def serve(self, state, *, umask=None, **over):
        return Serve(self, state, self.serve_cfg(state, **over), umask=umask)

    def request(self, objective, *, tag="ok", paths=("src/**",), profile="native", rigor="production", risk="low",
                preauth=("spec-approval",), budgets=None, adapter="fake", verification=None, request_id=None,
                network_policy=None):
        self._n += 1
        req = {"schema": "wellforge-run-request/1", "request_id": request_id or "scen-%s-%d" % (secrets.token_hex(3), self._n),
               "repo": self.src, "base": self.base, "feature": "specs/0001-demo",
               "objective": "%s [scen:%s]" % (objective, tag), "acceptance": ["AC-1"], "profile": profile,
               "rigor": rigor, "declared_risk": risk, "harness": {"adapter": adapter}, "scope": {"paths": list(paths)},
               "envelope": {"backend": self.backend,
                            "network_policy": network_policy or ("unrestricted" if self.backend == "host" else "none")},
               "preauthorized": list(preauth)}
        if budgets:
            req["budgets"] = budgets
        if verification is not None:
            req["verification"] = {"required": list(verification)}
        return req

    def cleanup(self):
        for s in self.serves:
            s.stop()
        shutil.rmtree(self.root, ignore_errors=True)


# ── the client: the CLI process and gateway.call ─────────────────────────────────────────────────────────────────
def cli(state, *argv, payload=None, timeout=60):
    """`forge-sched.py <argv> --state <state>` as a process (stdin /dev/null): (exit code, reply)."""
    args = launch_argv() + [FORGE_SCHED] + list(argv[:1]) + ["--state", state] + list(argv[1:])
    tmp = None
    if payload is not None:
        fd, tmp = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump(payload, f)
        args.append(tmp)
    try:
        r = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    finally:
        if tmp:
            os.unlink(tmp)
    try:
        return r.returncode, json.loads(r.stdout)
    except ValueError:
        return r.returncode, {"ok": False, "error": "unparsable", "stdout": r.stdout[-500:], "stderr": r.stderr[-500:]}


def call(state, command, args=None, timeout=30):
    from forgesched import gateway as GW
    return GW.call(os.path.join(state, "sched.sock"), command, args or {}, timeout=timeout)


# ── reading the store (a separate connection; read-only use) ──────────────────────────────────────────────────────
class Reader:
    def __init__(self, state):
        self.path = os.path.join(state, "repo.git")

    def _open(self):
        from forgerun import Store
        return Store.open(self.path)

    def view(self, run_id):
        s = self._open()
        try:
            return s.run_view(run_id)
        finally:
            s.close()

    def live(self):
        s = self._open()
        try:
            return s.live_attempts()
        finally:
            s.close()

    def query(self, sql, args=()):
        s = self._open()
        try:
            from forgesched.request import _query
            return _query(s, sql, args)
        finally:
            s.close()

    def facts(self, run_id, kind):
        return [dict(json.loads(r["data"])["data"], _id=r["id"]) for r in self.query(
            "SELECT id, data FROM journal WHERE run_id = ? AND type = 'fact.recorded' AND json_extract(data, '$.kind') = ? "
            "ORDER BY id", (run_id, kind))]

    def node_journal(self, kind):
        return [json.loads(r["data"]) if isinstance(r["data"], str) else r["data"] for r in self.query(
            "SELECT data FROM node_journal WHERE kind = ? ORDER BY rowid", (kind,))]

    def runs(self):
        return [r["run_id"] for r in self.query("SELECT run_id FROM runs ORDER BY created_at, run_id")]

    def claim(self, task_id):
        """A claim attempt (the store must refuse it on a closed run): the error code, or the claim when granted."""
        from forgerun.errors import StoreError
        s = self._open()
        try:
            return s.claim(request_id="scen-claim-" + secrets.token_hex(4), task_id=task_id, holder="scen", duration_s=60)
        except StoreError as e:
            return {"refused": e.code, "reason": e.detail.get("reason")}
        finally:
            s.close()


def wait_for(fn, timeout, every=0.25, what="condition"):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        last = fn()
        if last:
            return last
        time.sleep(every)
    raise TimeoutError("%s not reached in %ss (last: %r)" % (what, timeout, last))


def task_states(view):
    return {t["ref"]: t["state"] for t in view["tasks"]}


def close_verdict(reader, run_id):
    ev = reader.facts(run_id, "lifecycle")
    for e in reversed(ev):
        for x in e.get("events") or []:
            if x.get("event") == "closed":
                return x.get("state_reason")
    return None


def controller_pid(state, run_id, attempt_id):
    """The pid the attempt's controller registered in its fence journal (`ctl.registered`), or None."""
    from forgeworker import quiesce as Q
    try:
        entries = Q.read_attempt_journal(os.path.join(state, "attempts"), run_id, attempt_id, allow_sticky=True)
    except Exception:  # noqa: BLE001
        return None
    rec = [e for e in entries if e.get("ev") == "ctl.registered"]
    return (rec[-1].get("identity") or {}).get("pid") if rec else None


def output_of(state, run_id, attempt_id):
    try:
        with open(os.path.join(state, "attempts", run_id, attempt_id, "output.log"), "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def live_worker_output(state, backend, run_id, attempt_id, before=frozenset()):
    """What the running worker has written so far, for the attempt. The container backend streams to `<attempt>/output.log`
    while the worker runs. The host backend does NOT: its worker writes a raw file under `<state>/scratch/host/wrk-*/` and
    the redacted copy lands in `<attempt>/output.log` only when the worker has ended (`run._host_output`, by design: nothing
    unredacted is exposed under the attempt directory). So on the host the live signal is a raw file that did not exist
    before the submit (`before`: the set `raw_outputs` returned then) and is not empty."""
    if backend != "host":
        return output_of(state, run_id, attempt_id)
    for path in raw_outputs(state) - set(before):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            continue
        if data:
            return data.decode("utf-8", "replace")
    return ""


def raw_outputs(state):
    import glob
    return set(glob.glob(os.path.join(state, "scratch", "host", "*", "output.log")))


# ═══ Docker: test setup only (the product never builds, pulls or lists foreign objects) ═════════════════════════
class _UConn(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def _demux(raw):
    out, i = b"", 0
    while i + 8 <= len(raw):
        size = int.from_bytes(raw[i + 4:i + 8], "big")
        out += raw[i + 8:i + 8 + size]
        i += 8 + size
    return out.decode("utf-8", "replace")


class Docker:
    """The daemon at WF_DOCKER_SOCKET, the worker image (built here, as forgeworker-docker.test.py builds it), the
    runtime registered on the node, and the label sweep. Everything this suite creates carries `wf.t11=<suite>` (helper
    containers) or the product's own `wf.runtime=<this suite's runtime>` / `wf.run=<this suite's runs>` labels."""

    def __init__(self, sock, *, profile, suite):
        self.sock = os.path.realpath(sock)
        self.profile, self.suite = profile, suite
        self.rt_id = "t11-%s" % suite
        self.tag = "wf-t11-worker:%s" % suite
        self.info = self.json("GET", "/info")
        self.version = self.json("GET", "/version")
        self.desktop = "Docker Desktop" in (self.info.get("OperatingSystem") or "")
        self.rootless = any("rootless" in s for s in (self.info.get("SecurityOptions") or []))
        self.data_root = "t11-data-root:%s" % self.info.get("ID")
        self.image = {}
        self.built = False
        self.ctl = None
        self.run_ids = set()

    # raw HTTP over the socket
    def call(self, method, url, body=None, ctype=None, timeout=120):
        c = _UConn(self.sock, timeout)
        try:
            c.request(method, url, body=body, headers={"Content-Type": ctype} if ctype else {})
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()

    def json(self, method, url, body=None, ok=(200, 201, 204), timeout=120):
        data = None if body is None else json.dumps(body).encode()
        st, hdr, out = self.call(method, url, data, "application/json" if data else None, timeout)
        if st not in ok:
            raise RuntimeError("%s %s -> %d %s" % (method, url, st, out[:300]))
        return json.loads(out) if out and hdr.get("Content-Type", "").startswith("application/json") else out

    def list(self, kind, label):
        import urllib.parse
        q = "filters=" + urllib.parse.quote(json.dumps({"label": [label]}))
        if kind == "containers":
            return self.json("GET", "/containers/json?all=1&" + q)
        if kind == "volumes":
            return self.json("GET", "/volumes?" + q).get("Volumes") or []
        return self.json("GET", "/networks?" + q)

    def oneshot(self, image, cmd, *, user=None, entrypoint=None, timeout=300):
        cfg = {"Image": image, "Cmd": cmd, "Labels": {SUITE_LABEL: self.suite}, "HostConfig": {}}
        if user is not None:
            cfg["User"] = user
        if entrypoint is not None:
            cfg["Entrypoint"] = entrypoint
        cid = self.json("POST", "/containers/create", cfg)["Id"]
        try:
            self.json("POST", "/containers/%s/start" % cid)
            code = self.json("POST", "/containers/%s/wait" % cid, timeout=timeout)["StatusCode"]
            _st, _h, raw = self.call("GET", "/containers/%s/logs?stdout=1&stderr=1" % cid)
            return code, _demux(raw)
        finally:
            self.call("DELETE", "/containers/%s?force=1&v=1" % cid)

    def provenance(self):
        from forgeworker import dockerapi as D
        s = socket.socket(socket.AF_UNIX)
        try:
            s.connect(self.sock)
            peer = D.peer_credentials(s)
        finally:
            s.close()
        self.peer = peer
        return ("daemon: Docker %s, API %s, %s/%s; os %s; rootless %s; desktop %s; socket %s (peer uid %s exe %s)"
                % (self.version.get("Version"), self.version.get("ApiVersion"), self.version.get("Os"),
                   self.version.get("Arch"), self.info.get("OperatingSystem"), self.rootless, self.desktop, self.sock,
                   peer.uid, peer.exe))

    def build_image(self):
        """Build adapters/worker-image with the docker CLI + BuildKit and pinned packages (forgeworker-docker.test.py's
        `provision_image`). `WF_SCEN_IMAGE_TAG` reuses an image a previous run kept (WF_DOCKER_KEEP_IMAGE=1): its
        provenance is rebuilt from the image's own labels, as that suite does for a prebuilt image."""
        from forgeworker import images as IM
        self.defn_path = os.path.join(IMAGE_DIR, "definition.json")
        defn = IM.load_definition(self.defn_path)
        reuse = os.environ.get("WF_SCEN_IMAGE_TAG")
        if reuse:
            info = self.json("GET", "/images/%s/json" % reuse)
            lab = info["Config"].get("Labels") or {}
            prov = {k: lab[IM.PROVENANCE_PREFIX + k.replace("_", "-")] for k in IM.FIELDS}
            prov["packages"] = prov["packages"].split(",")
            self.tag = reuse
            self.image = {"id": info["Id"], "prov": prov, "how": "reused %s (built by an earlier run)" % reuse}
            return self.image
        base = "%s@%s" % (defn.base_image, defn.base_image_digest)
        if self.call("GET", "/images/%s/json" % base)[0] != 200:
            st, _h, out = self.call("POST", "/images/create?fromImage=%s&tag=%s" % (defn.base_image.split(":")[0],
                                                                                    defn.base_image_digest), timeout=900)
            if st != 200 or b'"errorDetail"' in out:
                raise RuntimeError("cannot pull the pinned base image: %s" % out[-300:])
        code, out = self.oneshot(base, ["sh", "-c", "apt-get update -qq >/dev/null 2>&1; apt-cache policy %s"
                                        % " ".join(defn.packages)], user="0", entrypoint=[])
        pins, cur = [], None
        for line in out.splitlines():
            m = re.match(r"^(\S+):$", line)
            if m:
                cur = m.group(1)
            m = re.match(r"^\s+Candidate: (\S+)$", line)
            if m and cur in defn.packages:
                pins.append("%s=%s" % (cur, m.group(1)))
        if sorted(p.split("=")[0] for p in pins) != sorted(defn.packages):
            raise RuntimeError("cannot resolve the package pins: %r" % out[-400:])
        with open(os.path.join(IMAGE_DIR, "Dockerfile"), "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        if sha != defn.dockerfile_sha256:
            raise RuntimeError("definition.json does not pin this Dockerfile")
        build_time = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        prov = {"dockerfile_sha256": sha, "base_image_digest": defn.base_image_digest, "packages": sorted(pins),
                "build_time": build_time, "builder_node_id": "t11-%s" % self.suite}
        args = ["docker", "--host", "unix://" + self.sock, "build", "--quiet", "-t", self.tag,
                "--build-arg", "WF_DOCKERFILE_SHA256=" + sha, "--build-arg", "WF_BASE_IMAGE_DIGEST=" + defn.base_image_digest,
                "--build-arg", "WF_PACKAGES=" + ",".join(sorted(pins)), "--build-arg", "WF_BUILD_TIME=" + build_time,
                "--build-arg", "WF_BUILDER_NODE_ID=" + prov["builder_node_id"], IMAGE_DIR]
        p = subprocess.run(args, capture_output=True, text=True, timeout=1500, env=dict(os.environ, DOCKER_BUILDKIT="1"),
                           stdin=subprocess.DEVNULL)
        if p.returncode != 0:
            raise RuntimeError("docker build failed (rc %d): %s" % (p.returncode, (p.stderr or p.stdout)[-1500:]))
        self.built = True
        info = self.json("GET", "/images/%s/json" % self.tag)
        self.image = {"id": info["Id"], "prov": prov, "how": "built by this suite with the docker CLI + BuildKit"}
        return self.image

    def platform(self):
        return [self.version.get("Os"), self.version.get("Arch")]

    def image_req(self):
        return {"image_id": self.image["id"], "definition": self.defn_path, "platform": self.platform()}

    def attach(self, rig):
        """The node of `rig`: the image's provenance record (as provisioning writes it) and the registered runtime."""
        from forgeworker import images as IM
        from forgeworker import runtime as R
        os.makedirs(os.path.join(rig.node, "images"), mode=0o700, exist_ok=True)
        path = IM.provenance_path(rig.node, self.image["id"])
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, json.dumps(dict(self.image["prov"], image_id=self.image["id"])).encode())
        os.close(fd)
        st = os.stat(self.sock)
        group = ({"gid": st.st_gid, "uids": sorted({0, EUID} | {int(u) for u in os.environ.get("WF_DOCKER_TCB_UIDS", "").split(",")
                                                                if u})}
                 if self.profile == "linux-rootful" else None)
        R.Runtime.register(rig.node, self.rt_id, self.sock, canary_image=self.image["id"], authorized_by="admin",
                           allow_sticky=rig.allow_sticky, data_root_reader=lambda: self.data_root,
                           trusted_peers=[{"uid": self.peer.uid, "exe": self.peer.exe}], trusted_group=group)
        self.ctl = write_ctl(os.path.join(rig.root, "ctl.py"), data_root=self.data_root, allow_sticky=rig.allow_sticky)

    def watch_workers(self):
        """Start sampling, in a thread, what the DAEMON says each worker container of this suite's runtime has for a network
        (`HostConfig.NetworkMode`, the networks it is attached to). It reads the effective configuration of the container
        as created, not the policy string the runner asked for. Returns a `Watch`: `.stop()`, then `.by_attempt`."""
        return Watch(self)

    def mine(self, kind):
        out, seen = [], set()
        labels = ["%s=%s" % (SUITE_LABEL, self.suite), "wf.runtime=%s" % self.rt_id] + \
            ["wf.run=%s" % r for r in sorted(self.run_ids)]
        for lab in labels:
            for o in self.list(kind, lab):
                k = o.get("Id") or o.get("Name")
                if k not in seen:
                    seen.add(k)
                    out.append(o)
        return out

    def teardown(self, keep_image=False):
        """Remove, by this suite's labels only, every container, network and volume; then the built image. Returns
        what is left (it must be nothing)."""
        for kind, rm in (("containers", "/containers/%s?force=1&v=1"), ("networks", "/networks/%s"),
                         ("volumes", "/volumes/%s?force=1")):
            for o in self.mine(kind):
                self.call("DELETE", rm % (o.get("Id") if kind != "volumes" else o["Name"]))
        if self.built and not keep_image:
            self.call("DELETE", "/images/%s?force=0" % self.tag)
        left = {k: [(o.get("Names") or [o.get("Name")])[0] for o in self.mine(k)] for k in ("containers", "networks", "volumes")}
        image_left = self.built and not keep_image and self.call("GET", "/images/%s/json" % self.tag)[0] == 200
        return {k: v for k, v in left.items() if v}, bool(image_left)


class Watch:
    """Polls the daemon for the suite's worker containers and keeps, per attempt, the first inspection of each: network mode, attached
    networks and the labels that tie it to a run and an attempt (kind `wrk`: the worker; not a probe, preflight or sandbox). A container is seen from its creation until its removal."""

    def __init__(self, docker, period=0.05):
        self.d, self.period = docker, period
        self.by_attempt = {}
        self.errors = []
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, name="docker-watch", daemon=True)
        self._t.start()

    def _loop(self):
        while not self._stop.is_set():
            try:
                for o in self.d.list("containers", "wf.runtime=%s" % self.d.rt_id):
                    labels = o.get("Labels") or {}
                    att = labels.get("wf.attempt")
                    if att is None or labels.get("wf.kind") != "wrk" or att in self.by_attempt:
                        continue
                    info = self.d.json("GET", "/containers/%s/json" % o["Id"])
                    nets = info.get("NetworkSettings", {}).get("Networks") or {}
                    self.by_attempt[att] = {"network_mode": (info.get("HostConfig") or {}).get("NetworkMode"),
                                            "networks": sorted(nets), "run": labels.get("wf.run"),
                                            "internal": {n: v.get("NetworkID") for n, v in nets.items()}}
            except Exception as e:  # noqa: BLE001 - a container removed between the list and the inspect
                self.errors.append("%s: %s" % (type(e).__name__, str(e)[:120]))
            self._stop.wait(self.period)

    def stop(self):
        self._stop.set()
        self._t.join(10)
        return self


def provenance_line(backend, docker):
    return ("# provenance: backend=%s; docker profile=%s; platform=%s %s %s; python %s; sqlite %s%s" % (
        backend, (os.environ.get("WF_DOCKER_PROFILE") or "<none>") if backend == "container" else "n/a",
        _platform.system(), _platform.release(), _platform.machine(), sys.version.split()[0], sqlite3.sqlite_version,
        ("; " + docker.provenance()) if docker is not None else ""))


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "serve":
    sys.exit(serve_main(sys.argv[2]))
