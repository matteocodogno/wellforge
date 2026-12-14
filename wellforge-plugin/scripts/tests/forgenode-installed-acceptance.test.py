#!/usr/bin/env python3
"""The INSTALLED deployment bundle wires and admits a synthetic acceptance run (WF-008C track D, the operator's requirement
"install the actual deployment bundle ... do not instantiate the scheduler directly with test-only configuration").

Docker-free and network-free; it runs in check-all on macOS and Linux. What is real:
* the bundle: `forge-node stage` (the CLI, as a subprocess with the first interpreter its first stage accepts) builds the
  deterministic Linux arm64 bundle from a committed snapshot of THIS working tree. Two inputs are stand-ins, pre-seeded in
  the stage cache exactly where `forge-node stage` looks for its verified downloads: the interpreter archive (a stub; the
  pinned CPython build is never downloaded here) and the PyYAML wheel (the pinned one when WF_PYYAML_WHEEL names a local
  copy, else a wheel of this interpreter's own pure-Python yaml/, with the snapshot's pin rewritten to it, as
  forgenode-bundle.test.py does);
* the install: `forgenode.install.install` of that bundle into a private staging root (`StagingExecutor`, the
  forgenode-install suites' executor: files owned by the test uid, identity and service-manager commands recorded, never
  run), with a synthetic acceptance deployment, then `forgenode.install.verify` clean;
* the node service, from the INSTALLED release ONLY: a subprocess (`-I -S -B`, `<release>/wellforge` the only code path,
  an audit hook recording every file it opens) imports the installed `forgenode.service` and runs its real
  `target_scheduler` -> `forgenode.wiring.build` -> `forgesched.autonomous.serve` -> the real gateway and scheduler, with
  the root-owned files the administrator's commands write (the catalogue and `adapters.json` through the release's own
  `catalogue set` / `adapters set` functions, the deployment `install` wrote, the A1 record through the release's
  `authorize-attempt` functions) and the service-owned image records `image pull` writes (stand-ins: no daemon here);
* the operator: the INSTALLED `forge-sched.py` client over the gateway's real Unix socket submits a native,
  container, controlled-egress request naming the synthetic acceptance adapter.

The seams, all named: the A19 platform scope (`forgeworker.support.AUTONOMOUS_PLATFORMS`, so a macOS host can run it); the
gateway's peer-uid lookup maps THIS uid to the configured operator uid (an unprivileged test has one uid, and the service
identity is never an operator); the identity check before every dispatch (`verify_identity`) is where the probe stops the
scheduler, at the first dispatch, before any container would be started; the session check's account and console
lookups. Nothing else is replaced, and no scheduler is built by this file.

Fail-closed cases, each from the installed node with one piece removed or wrong (then restored): no adapters.json; a
production deployment; a hand-written adapters.json naming the test double; no history-verifier image record; no
credential loaded; the release without forge-state.py, without the native compiled plan, without the synthetic adapter's
module, without the gate closure's native-gate.py. Each is refused with its diagnostic: the capability's reason and action
(status, service log, the same pieces `doctor` prints), the submit's refusal code, `forge-node verify`'s finding.

NEGATIVE CONTROL (WF-008C, operator's requirement): against 3534161 (an installed node could not dispatch a run: no
adapter/container/egress/credential wiring in the service; the bundle lacked forge-state.py, the compiled plans, the gate
closure and PyYAML) this suite FAILS: the installed release has no `forgenode.wiring`, so the service probe cannot build
the wiring, no capability is reported, no adapter is offered and no submit is accepted. Run it there by copying this one
file into a worktree of that commit (it imports nothing of its own beyond forgenode_testlib).
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgenode-installed-acceptance.test.py
"""
import atexit
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import install as I  # noqa: E402
from forgenode import layout as L  # noqa: E402
from forgeworker import closure as CL  # noqa: E402

C = T.Checker("forgenode-installed-acceptance")
SCRIPTS = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(SCRIPTS))
HELPER = os.path.join(REPO, "scripts", "tests", "wf008c-node-run.py")
ME, GID = os.geteuid(), os.getegid()
OP_UID = ME + 1 if ME + 1 not in (0,) else ME + 2         # the configured operator (never this uid: it is the service's)
OPERATOR = "operator"
# the ops group: a supplementary group of this process distinct from the service's (the gateway's directory and socket are
# group-owned by it, and an unprivileged process can only hand a file to a group it is in)
OPS_GID = next((g for g in sorted(set(os.getgroups())) if g not in (GID, 0)), None)
SLOT = "WF008C_SYNTHETIC"
SYN = "synthetic-acceptance"
EGRESS_PROFILE = "wf008c-synthetic"
PY_VERSION = "cpython-3.13.18+20261208"
TMPS = []
atexit.register(lambda: [T.cleanup(d) for d in TMPS])


def tmp(prefix):
    d = os.path.realpath(tempfile.mkdtemp(prefix=prefix))     # short: the gateway socket path is bounded
    TMPS.append(d)
    os.chmod(d, 0o700)
    return d


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def sticky(path):
    while True:
        if os.stat(path).st_mode & 0o1000:
            return True
        if os.path.dirname(path) == path:
            return False
        path = os.path.dirname(path)


def git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return subprocess.run(["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c",
                           "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"] + list(args), check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env).stdout.decode().strip()


if OPS_GID is None:
    print("  SKIPPED: this suite needs the test process in a supplementary group (the ops group) - not a verification")
    C.done()
    sys.exit()
if sqlite3.sqlite_version_info < (3, 51, 3):
    print("  SKIPPED: this suite needs a Python linking SQLite >= 3.51.3 (the installed scheduler's store); this one: %s"
          " - not a verification" % sqlite3.sqlite_version)
    C.done()
    sys.exit()

# ══ 1. a committed snapshot of this working tree, with the two download stand-ins ════════════════════════════════════════
print("# 1. snapshot and stage (forge-node stage)")
BASE = tmp("fia-")
SRC = os.path.join(BASE, "src")
listed = subprocess.run(["git", "-C", REPO, "ls-files", "-z", "--", "wellforge-plugin", "adapters"], check=True,
                        stdout=subprocess.PIPE).stdout.split(b"\0")
for relb in listed:
    rel = relb.decode()
    src = os.path.join(REPO, rel)
    if not rel or not os.path.isfile(src) or os.path.islink(src) or "__pycache__" in rel.split("/") or rel.endswith(".pyc"):
        continue
    dst = os.path.join(SRC, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    os.chmod(dst, 0o755 if os.stat(src).st_mode & 0o111 else 0o644)
CACHE = os.path.join(BASE, "cache")
os.makedirs(CACHE, 0o700)
# the interpreter archive: a stub under the pinned artifact's layout (python/bin/python3.13), pinned in the snapshot's
# manifest; never executed (the probe below runs with this interpreter, from the installed release's code)
PY_NAME = "cpython-linux-arm64-standin.tar.gz"
pyt = os.path.join(BASE, PY_NAME)
with tarfile.open(pyt, "w:gz") as tf:
    for name, data, mode in (("python/bin/python3.13", b"#!stand-in interpreter (never run)\n", 0o755),
                             ("python/lib/python3.13/os.py", b"# stand-in\n", 0o644)):
        ti = tarfile.TarInfo(name)
        ti.size, ti.mode, ti.mtime = len(data), mode, 0
        tf.addfile(ti, io.BytesIO(data))
PY_SHA = sha(pyt)
shutil.copyfile(pyt, os.path.join(CACHE, "%s-%s" % (PY_SHA, PY_NAME)))
with open(os.path.join(SRC, "wellforge-plugin", "config", "node", "artifacts.json")) as f:
    manifest = json.load(f)
manifest["artifacts"] = [{"name": PY_NAME, "version": PY_VERSION, "platform": "linux", "arch": "arm64",
                          "url": "https://github.com/o/r/releases/download/v1/" + PY_NAME, "size": os.path.getsize(pyt),
                          "sha256": PY_SHA, "sha256_sources": ["SHA256SUMS", "API digest"], "extract_to": "python",
                          "strip_components": 1}]
with open(os.path.join(SRC, "wellforge-plugin", "config", "node", "artifacts.json"), "w") as f:
    json.dump(manifest, f, indent=2)
# the PyYAML wheel the gate-runtime pin names (track B): the pinned one, or a stand-in of this interpreter's yaml/
GPATH = os.path.join(SRC, "wellforge-plugin", "config", "gate-runtime.json")
with open(GPATH) as f:
    graw = f.read()
WPIN = json.loads(graw).get("pyyaml_wheel")
WHEEL_NOTE = "no pyyaml_wheel pin in this tree"
if WPIN:
    wheel = os.environ.get("WF_PYYAML_WHEEL")
    if wheel:
        WHEEL_NOTE = "the pinned PyYAML wheel"
        if sha(wheel) != WPIN["sha256"]:
            C.check("WF_PYYAML_WHEEL is the pinned wheel", sha(wheel), WPIN["sha256"])
    else:
        try:
            import yaml as _host_yaml
        except ImportError:
            _host_yaml = None
        if _host_yaml is None:
            print("  SKIPPED: no PyYAML wheel (set WF_PYYAML_WHEEL, or run with pyyaml importable) - not a verification")
            C.done()
            sys.exit()
        wheel = os.path.join(BASE, "standin-" + WPIN["name"])
        ydir = os.path.dirname(_host_yaml.__file__)
        with zipfile.ZipFile(wheel, "w") as zf:
            for fn in sorted(os.listdir(ydir)):
                if fn.endswith(".py"):
                    zf.write(os.path.join(ydir, fn), "yaml/" + fn)
        with open(GPATH, "w") as f:
            f.write(graw.replace(WPIN["sha256"], sha(wheel)))
        WHEEL_NOTE = "a stand-in wheel of this interpreter's PyYAML %s" % _host_yaml.__version__
        WPIN = dict(WPIN, sha256=sha(wheel))
    shutil.copyfile(wheel, os.path.join(CACHE, "%s-%s" % (WPIN["sha256"], WPIN["name"])))
print("#   PyYAML: %s" % WHEEL_NOTE)
git(SRC, "init", "-q")
git(SRC, "add", "-A")
git(SRC, "commit", "-q", "-m", "chore: the working tree under test")


def first_stage_python():
    """The first interpreter `forge-node check` accepts (a CI or system python3; a developer's tool-managed one may sit under a
    group-writable directory, which the first stage refuses, as it must)."""
    fn = os.path.join(SRC, "wellforge-plugin", "scripts", "forge-node.py")
    for py in (sys.executable, "/usr/bin/python3", shutil.which("python3") or ""):
        if py and os.path.isfile(py) and subprocess.run([py, "-I", "-S", "-B", fn, "check"], env={"PATH": "/usr/bin:/bin",
                                                       "HOME": BASE}, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                       cwd=BASE).returncode == 0:
            return py
    return None


BUNDLE = os.path.join(BASE, "bundle")
STAGE_PY = first_stage_python()
C.true("an interpreter passes forge-node's first stage (needed to run `forge-node stage`)", STAGE_PY is not None)
p = subprocess.run([STAGE_PY or sys.executable, "-I", "-S", "-B", os.path.join(SRC, "wellforge-plugin", "scripts",
                                                                                "forge-node.py"),
                    "stage", "--out", BUNDLE, "--platform", "linux", "--arch", "arm64", "--cache", CACHE],
                   env={"PATH": "/usr/bin:/bin", "HOME": BASE}, cwd=BASE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
C.check("forge-node stage --platform linux --arch arm64 exits 0 (offline: every download pre-seeded and verified)",
        (p.returncode, p.stdout.decode()[-600:] if p.returncode else ""), (0, ""))
if p.returncode != 0:
    C.done()
    sys.exit()
DIGEST = sha(os.path.join(BUNDLE, "SHA256SUMS"))
with open(os.path.join(BUNDLE, "release.json")) as f:
    RELEASE = json.load(f)
SUMS = [ln.split("  ./", 1)[1] for ln in open(os.path.join(BUNDLE, "SHA256SUMS")).read().splitlines()]
print("#   bundle %s (%d files), staged with %s" % (DIGEST[:16], len(SUMS), STAGE_PY))
# NEG (3534161): forge-state.py, the compiled plans, the gate closure, PyYAML and the synthetic adapter were not shipped
for f_ in ("wellforge/forge-state.py", "config/workflows/compiled/native/production.plan.json", "scripts/native-gate.py",
           "config/gate-runtime.json", "wellforge/yaml/__init__.py", "wellforge/forgesched/acceptance.py",
           "wellforge/forgenode/wiring.py", "wellforge/history-verifier-image/definition.json",
           "wellforge/egress-image/definition.json", "wellforge/worker-image-gate/definition.json"):
    C.true("NEG the real bundle carries %s" % f_, f_ in SUMS)

# ══ 2. install it (staging executor), synthetic acceptance deployment ═══════════════════════════════════════════════════
print("# 2. install into a staging root")
ROOT = tmp("fin-")
STICKY = sticky(ROOT)
lay = L.Layout("linux", root=os.path.join(ROOT, "n"))
os.makedirs(lay.root)
RID = I.release_id(RELEASE, DIGEST)
REL = lay.release_dir(RID)
S = os.path.join(REL, "wellforge")
cfg = T.sample_config("linux", release_id=RID, target="scheduler",
                      service={"user": lay.service_user, "uid": ME, "gid": GID}, ops={"group": lay.ops_group, "gid": OPS_GID},
                      operator={"user": OPERATOR, "uid": OP_UID}, credentials=[{"name": SLOT, "purpose": "test:wf008c"}],
                      runtime={"socket": lay.docker_socket(ME), "wait_s": 300})
cfg["execution_profile"] = SYN
try:
    from forgenode import config as NCF
    cfg = NCF.validate(cfg)
except Exception as e:  # noqa: BLE001 - a release without the synthetic acceptance profile: reported, then production
    C.check("NEG the deployment configuration admits the synthetic acceptance profile", "%s: %s" % (type(e).__name__, e),
            "validated")
    cfg.pop("execution_profile", None)


class FakeLayers:
    platform = "fake"

    def physical_host(self):
        return "host-1"

    def os_install(self):
        return "os-1"

    def boot_session(self):
        return "boot-1"

    def boot_time(self):
        return None


def pin_of(kind):
    with open(os.path.join(S, kind, "definition.json")) as f:
        return json.load(f).get("published") or {}


IDS = L.staging_ids()
IDS["group"]["ops"] = OPS_GID                              # staging ids, with the ops group a real one
# the unit and drop-in texts are the install suites' stand-ins (their rendering is forgenode-install's subject)
DEFS = {p_: ("# definition %s\n" % k).encode() for k, p_ in sorted(lay.service_definitions.items())}
try:
    with T.autonomous_platforms("linux", "darwin"):
        EX = I.StagingExecutor(lay.root, layers=FakeLayers())
        EX.ids = IDS                                                   # the same ids the plan was made with
        I.install(lay, BUNDLE, cfg, EX, operator=OPERATOR, ids=IDS,
                  expect_digest=DIGEST, canary_image="sha256:" + "c" * 64, definitions=DEFS)
    INSTALLED = True
except Exception as e:  # noqa: BLE001
    INSTALLED = False
    C.check("the bundle installs", "%s: %s %s" % (type(e).__name__, getattr(e, "message", e),
                                                  json.dumps(getattr(e, "detail", None), default=str)[:300]), "installed")
if not INSTALLED:
    C.done()
    sys.exit()
C.true("the release is installed where the service runs it from", os.path.isfile(os.path.join(S, "forge-node.py")))
POLICY = CL.Policy(owners={ME}, anchor=lay.root)


def verify_findings():
    from forgenode import identity as ID
    svc, ops = cfg["service"], cfg["ops"]
    acc = ID.Snapshot([ID.user(svc["user"], svc["uid"], svc["gid"], lay.home_dir, ID.SHELL["linux"]),
                       ID.user(OPERATOR, OP_UID, 20, "/home/operator", "/bin/bash")],
                      [ID.group(svc["user"], svc["gid"]), ID.group(ops["group"], ops["gid"], [OPERATOR])])
    return I.verify(lay, cfg, ids=IDS, closure_policy=POLICY, definitions=DEFS, accounts=acc)


C.check("forge-node verify is clean on the installed node", [(f.get("reason"), f.get("path")) for f in verify_findings()], [])
# WF-008C amendment (image store): the installed node carries the root-owned classic-store daemon configuration, and the
# INSTALLED release's own services.py renders the rootless unit that passes it to dockerd. Negative control: at 926cf07
# there is no such file and the installed release renders `ExecStart=/usr/bin/dockerd-rootless.sh` alone.
from forgenode import imagestore as NIS  # noqa: E402
C.check("image store: the installed node has the root-owned daemon configuration, exactly the release's",
        (open(lay.docker_daemon_config, "rb").read() if os.path.isfile(lay.docker_daemon_config) else None,
         oct(os.stat(lay.docker_daemon_config).st_mode & 0o777) if os.path.isfile(lay.docker_daemon_config) else None),
        (NIS.daemon_config_bytes(), "0o644"))
C.true("image store: the installed configuration disables the containerd snapshotter and pins overlay2",
       os.path.isfile(lay.docker_daemon_config) and json.load(open(lay.docker_daemon_config)) ==
       {"features": {"containerd-snapshotter": False}, "storage-driver": "overlay2"})
_probe = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", (
    "import json, sys\n"
    "sys.path[:0] = [sys.argv[1]]\n"
    "from forgenode import imagestore as IS, layout as L, services as SV\n"
    "cfg = json.loads(sys.stdin.read())\n"
    "lay = L.Layout('linux')\n"
    "u = SV.render(lay, cfg, python_version=sys.argv[2], lima_version=None)[lay.service_definitions['docker_user_unit']]\n"
    "print(json.dumps({'exec': SV.parse(lay.service_definitions['docker_user_unit'], u)['Service']['ExecStart'],\n"
    "                  'module': IS.__file__, 'config': IS.daemon_config_bytes().decode()}))\n"), S, RELEASE["python_version"]],
    input=json.dumps(cfg).encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={"PATH": "/usr/bin:/bin"}, cwd="/")
try:
    _got = json.loads(_probe.stdout.decode())
except ValueError:
    _got = {"stderr": _probe.stderr.decode()[-600:]}
C.check("image store: the INSTALLED release renders the rootless unit with --config-file=<etc>/docker-daemon.json",
        _got.get("exec"), ["/usr/bin/dockerd-rootless.sh --config-file=/etc/wellforge/docker-daemon.json"])
C.true("image store: ... from the installed release's own module", str(_got.get("module", "")).startswith(S + os.sep))
C.check("image store: the installed release's configuration bytes are the ones installed",
        (_got.get("config") or "").encode(), NIS.daemon_config_bytes())
C.check("image store: the staging install recorded the effective-store check as not checked (no daemon here)",
        [c for c, _u, _e in EX.commands if c[:1] == ["<image-store-check>"]], [["<image-store-check>", cfg["runtime"]["socket"]]])
WORKER, HVPIN, EPIN = pin_of("worker-image-gate"), pin_of("history-verifier-image"), pin_of("egress-image")
C.true("the release pins the published worker, history-verifier and enforcement images",
       all(p_.get("image_id") for p_ in (WORKER, HVPIN, EPIN)))

# the credentials directory systemd exposes to the unit (LoadCredentialEncrypted=wellforge:<dir>: one decrypted file per
# stored slot, `wellforge_<NAME>.cred`); a synthetic value from the CSPRNG, private to this run, never printed
CREDS = os.path.join(ROOT, "creds")
os.makedirs(CREDS, 0o700)
VALUE = "wf008c-synthetic-" + os.urandom(24).hex()
VALUE_SHA = hashlib.sha256(VALUE.encode()).hexdigest()
with open(os.path.join(CREDS, "wellforge_%s.cred" % SLOT), "w") as f:
    f.write(VALUE)
os.chmod(os.path.join(CREDS, "wellforge_%s.cred" % SLOT), 0o400)
EMPTY_CREDS = os.path.join(ROOT, "creds-empty")
os.makedirs(EMPTY_CREDS, 0o700)

# the target repository the operator names: a docs-only native feature, the baseline before the spec's own commit
TARGET = os.path.join(ROOT, "target")
os.makedirs(os.path.join(TARGET, "docs"))
git(TARGET, "init", "-q", "-b", "main")
open(os.path.join(TARGET, "docs", ".keep"), "w").close()
git(TARGET, "add", "-A")
git(TARGET, "commit", "-q", "-m", "chore: baseline")
os.makedirs(os.path.join(TARGET, "specs", "0001-demo"))
with open(os.path.join(TARGET, "specs", "0001-demo", "spec.md"), "w") as f:
    f.write("---\nid: 1\nrisk: low\nrigor: production\nprofile: native\nfootprint:\n  - docs/**\n---\n\n# Accept\n\n"
            "## Goal\n\nDocument the installed node.\n\n- AC-1: docs/accept.md exists\n")
git(TARGET, "add", "-A")
git(TARGET, "commit", "-q", "-m", "docs: spec 0001-demo")
BASE_SHA = git(TARGET, "rev-parse", "HEAD")


def request(n):
    path = os.path.join(ROOT, "request-%d.json" % n)
    with open(path, "w") as f:
        json.dump({"schema": "wellforge-run-request/1", "request_id": "fia-%d-%s" % (n, os.urandom(4).hex()), "repo": TARGET,
                   "base": BASE_SHA, "feature": "specs/0001-demo", "objective": "Write docs/accept.md.",
                   "acceptance": ["AC-1"], "profile": "native", "rigor": "production", "declared_risk": "low",
                   "harness": {"adapter": SYN}, "scope": {"paths": ["docs/**"]},
                   "envelope": {"backend": "container", "network_policy": "controlled-egress", "egress_profile": EGRESS_PROFILE},
                   "preauthorized": ["spec-approval"]}, f)
    return path


ADAPTERS = {"schema": "wellforge-node-adapters/1", "adapters": {SYN: {
    "kind": SYN, "deliverable": {"path": "docs/accept.md", "content": "# Accepted\n"},
    "digest_probe": {"name": SLOT, "expected_sha256": VALUE_SHA},
    "egress_probe": {"host": "example.com", "port": 443, "via": "proxy", "expect": "allowed"}}}}
CATALOGUE = {"schema": "wellforge.egress-catalogue/1", "profiles": {
    EGRESS_PROFILE: {"destinations": [{"host": "example.com", "class": "project"}]}}}

# ══ 3. the service probe: ONLY the installed release ═══════════════════════════════════════════════════════════════════
PROBE = r'''
import json, os, subprocess, sys, threading, time, types
A = json.loads(sys.argv[1])
S = A["S"]
opened = set()
def hook(event, args):
    if event == "open" and isinstance(args[0], (str, bytes)):
        p = os.fsdecode(args[0])
        opened.add(os.path.normpath(p if os.path.isabs(p) else os.path.join(os.getcwd(), p)))
sys.addaudithook(hook)
sys.path.insert(0, S)
out = {"errors": [], "path": list(sys.path)}
def done(code=0):
    out["opened"] = sorted(opened)
    out["modules"] = sorted({os.path.realpath(m.__file__) for m in list(sys.modules.values())
                             if getattr(m, "__file__", None)})
    print("PROBE-RESULT " + json.dumps(out, default=str))
    sys.exit(code)
try:
    from forgeworker import support as SUPP
    SUPP.AUTONOMOUS_PLATFORMS = ("linux", "darwin")                     # the A19 platform scope (a macOS host runs this)
    from forgenode import config as CF, service as SV, secrets as SEC
    from forgenode import wiring as WR
    from forgenode import egress as EG
    from forgenode import images as IM
    from forgenode import authorizations as AZ
    from forgenode.layout import Layout
    from forgeworker import node as N
    from forgesched import autonomous as AU, serve as SSV, supervisor as SUP, request as RQ, gateruntime as GR
except Exception as e:
    out["errors"].append("import: %s: %s" % (type(e).__name__, e))
    done()
ME, GID = os.geteuid(), os.getegid()
owners, sticky = (0, ME), A["sticky"]
lay = Layout("linux", root=A["root"])
rp = lambda p, **k: CF.read_protected(p, **dict(k, owners=owners, allow_sticky=sticky))
# what the administrator's commands write, through the INSTALLED release's own functions (root's files: this uid here)
if A.get("catalogue") is not None:
    out["catalogue"] = EG.install(lay, json.dumps(A["catalogue"]).encode(), euid=0, root_ids=(ME, GID))
if A.get("adapters") is not None:
    try:
        cfg0 = CF.validate(json.loads(rp(lay.node_config).decode()))
        out["adapters_set"] = WR.install_adapters(lay, cfg0, json.dumps(A["adapters"]).encode(), euid=0, root_ids=(ME, GID))
    except Exception as e:
        out["adapters_set_error"] = [getattr(e, "code", type(e).__name__), (getattr(e, "detail", None) or {}).get("reason"),
                                     getattr(e, "action", None)]
if A.get("adapters_raw") is not None:                      # a hand-written file (bypassing adapters set)
    with open(lay.adapters_config, "w") as f:
        f.write(A["adapters_raw"])
    os.chmod(lay.adapters_config, 0o644)
# what `image pull` records (the service's protected provenance records; there is no daemon here)
for kind, pin, defn in A["records"]:
    with open(defn) as f:
        d = json.load(f)
    rec = {"dockerfile_sha256": d.get("dockerfile_sha256"), "base_image_digest": d.get("base_image_digest"),
           "packages": ["%s=1" % x.split("=", 1)[0] for x in d.get("packages", [])], "build_time": "2026-12-13T00:00:00Z",
           "builder_node_id": "forge-node:acceptance", "image_id": pin["image_id"]}
    if pin.get("gate_runtime_sha256"):
        rec["gate_runtime_sha256"] = pin["gate_runtime_sha256"]
    IM._write_record(lay.state_dir, pin["image_id"], rec, None, sticky)
cfg = CF.validate(json.loads(rp(lay.node_config).decode()))
node = N.load(lay.state_dir, owners=owners, allow_sticky=sticky)
vault = SEC.Vault.from_credentials_directory(A["creds"], names=[c["name"] for c in cfg["credentials"]], missing_ok=True)
class Status:
    capabilities = None
    phases = []
    def write(self, phase, code=None, reason=None):
        self.phases.append(phase)
status, lines, box = Status(), [], {}
gate, reached = threading.Event(), []
def verify_identity():                                         # the A20 check before EVERY dispatch: the probe stops here
    reached.append(time.time())
    gate.wait(120)
    raise SV.Refusal("identity_unverifiable", "acceptance_probe_stop")
real_gateway = SSV._gateway
def gateway(*a, **k):
    gw = real_gateway(*a, **k)
    real_peer = gw.peer
    def peer(conn):                                            # one uid here, and the service identity is never an operator
        uid, how = real_peer(conn)
        return (A["op_uid"] if uid == ME else uid), str(how) + "+acceptance-uid-map"
    gw.peer = peer
    box["gw"] = gw
    return gw
SSV._gateway = gateway
class Accounts:
    def groups(self, uid):
        return [], []
class Console:
    def owners(self):
        return set()
def serve(node_, cfg_, stop, *, verify_identity, refused=None):
    box["cfg"], box["refused"] = cfg_, refused
    def factory(*a, **k):
        box["sup"] = SUP.Supervisor(*a, **k)
        return box["sup"]
    return AU.serve(node_, cfg_, stop, verify_identity=verify_identity, refused=refused, supervisor_factory=factory,
                    session_kw={"accounts": Accounts(), "console": Console()})
ctx = SV.NodeContext(node=node, vault=vault, ipc_dir=lay.ipc_dir, status=status,
                     runtime=types.SimpleNamespace(runtime_id=A["runtime_id"]), layout=lay, config=cfg,
                     stop=threading.Event(), verify_identity=verify_identity,
                     log=lambda *x: lines.append(" ".join(str(y) for y in x)))
def target():
    try:
        box["exit"] = SV.target_scheduler(ctx, read_protected=rp, serve=serve, owners=owners, state_owners=owners,
                                          allow_sticky=sticky)
    except SV.Refusal as e:
        box["refusal"] = [e.code, e.reason]
    except BaseException as e:
        box["error"] = "%s: %s" % (type(e).__name__, e)
th = threading.Thread(target=target, daemon=True)
th.start()
sock = os.path.join(lay.ipc_dir, "sched.sock")
end = time.time() + 60
while time.time() < end and th.is_alive() and not os.path.exists(sock):
    time.sleep(0.05)
def client(*args):
    p = subprocess.run([sys.executable, "-I", "-S", "-B", os.path.join(S, "forge-sched.py")] + list(args) + ["--socket", sock],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={"PATH": "/usr/bin:/bin", "HOME": A["root"]},
                       cwd=A["root"], timeout=120)
    try:
        return json.loads(p.stdout.decode())
    except ValueError:
        return {"ok": False, "unparsed": (p.stdout + p.stderr).decode()[-400:]}
if os.path.exists(sock):
    out["ping"] = client("ping")
    if A.get("request"):
        d = subprocess.run([sys.executable, "-I", "-S", "-B", A["helper"], "digest", "--release", A["rel"], A["request"]],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={"PATH": "/usr/bin:/bin"}, cwd=A["root"])
        out["digest"] = d.stdout.decode().strip()
        out["submit"] = client("submit", A["request"])
        if out["submit"].get("ok"):
            end = time.time() + 60
            while time.time() < end and not reached and th.is_alive():
                time.sleep(0.05)
            out["dispatch_reached"] = bool(reached)
            out["status"] = client("status", out["submit"]["run_id"])
            out["list"] = client("list")
            f = subprocess.run([sys.executable, "-I", "-S", "-B", A["helper"], "facts", "--release", A["rel"], "--state",
                                lay.state_dir, out["submit"]["run_id"]], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               env={"PATH": "/usr/bin:/bin"}, cwd=A["root"])
            try:
                out["facts"] = json.loads(f.stdout.decode())
            except ValueError:
                out["facts"] = {"ok": False, "unparsed": (f.stdout + f.stderr).decode()[-400:]}
            # A1: the administrator's record for the operator-computed digest, read by the WIRED reader
            pin = A["pins"]
            rec = AZ.build(request_digest=out["digest"], procedure="native-execute", attempt_seq=1,
                           egress_profile=A["egress_profile"], policy_digest=EG.policy_digest(EG.read(lay, owners=owners,
                           allow_sticky=sticky)[1], A["egress_profile"]), worker_image_id=pin["worker"],
                           enforcement_image_id=pin["enforcement"], grants=[(A["slot"], A["slot"])], ttl_s=900,
                           now=int(time.time()), record_id=AZ.new_id(), slots=[c["name"] for c in cfg["credentials"]])
            AZ.write(lay.authorizations_dir, rec, euid=0, root_ids=(ME, GID))
            found, bad = box["sup"].authorizations(request_digest=out["digest"], procedure="native-execute", attempt_seq=1)
            out["a1_found"] = [len(found or ()), len(bad or ())]
            out["a1_grants"] = sorted((g.get("name"), g.get("slot")) for g in ((found or [[{}]])[0][0] or {}).get("grants", []))
            out["vault_environ"] = sorted(box["sup"].vault_environ(types.SimpleNamespace(grants=("%s=env:%s" % (A["slot"], A["slot"]),))))
gate.set()
ctx.stop.set()
th.join(90)
sup, c = box.get("sup"), box.get("cfg")
out["thread_alive"] = th.is_alive()
for k in ("exit", "refusal", "error"):
    if k in box:
        out[k] = box[k]
out["capabilities"] = status.capabilities
out["lines"] = lines
out["refused"] = box.get("refused")
if c is not None:
    cont = c.container or {}
    out["container"] = {k: {kk: vv for kk, vv in (v or {}).items() if kk in ("image_id", "definition", "repo_digest")}
                        if isinstance(v, dict) else v for k, v in cont.items()}
    out["egress"] = RQ.egress_capability(c)
if sup is not None:
    out["adapters"] = {n: [type(a).__name__, os.path.realpath(sys.modules[type(a).__module__].__file__),
                           getattr(a, "readiness", lambda: None)().ready if hasattr(a, "readiness") else None]
                       for n, a in sup.adapters.items()}
    rf = [n for n, a in sup.adapters.items() if type(a).__name__ == "RefusedAdapter"]
    out["refused_actions"] = {n: sup.adapters[n].readiness().action for n in rf}
try:
    out["plugin_dir"] = RQ.PLUGIN_DIR
    out["plan"] = RQ._plan_path({"profile": "native", "rigor": "production"})
    out["forge_state"] = getattr(RQ.forge_state(), "__file__", None)
except Exception as e:                                         # a release without it: reported, the caller judges
    out["forge_state_error"] = "%s: %s" % (type(e).__name__, str(e)[:200])
try:
    out["gate_digest"] = GR.digest(RQ.PLUGIN_DIR)
except Exception as e:
    out["gate_digest_error"] = "%s: %s" % (type(e).__name__, str(e)[:200])
try:
    import yaml
    out["yaml"] = os.path.realpath(yaml.__file__)
except Exception as e:
    out["yaml"] = "%s: %s" % (type(e).__name__, e)
done()
'''


def probe(*, adapters=ADAPTERS, adapters_raw=None, catalogue=CATALOGUE, creds=CREDS, records=("worker", "hv", "egress"),
          submit=True):
    defs = {"worker": ("worker-image-gate", WORKER), "hv": ("history-verifier-image", HVPIN), "egress": ("egress-image", EPIN)}
    args = {"S": S, "rel": REL, "root": lay.root, "sticky": STICKY, "op_uid": OP_UID, "runtime_id": "rt-" + "a" * 16,
            "creds": creds, "helper": HELPER, "slot": SLOT, "egress_profile": EGRESS_PROFILE,
            "catalogue": catalogue, "adapters": adapters, "adapters_raw": adapters_raw,
            "records": [[k, defs[k][1], os.path.join(S, defs[k][0], "definition.json")] for k in records],
            "request": request(probe.n) if submit else None,
            "pins": {"worker": WORKER.get("image_id"), "enforcement": EPIN.get("image_id")}}
    probe.n += 1
    p = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", PROBE, json.dumps(args)], cwd=ROOT,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={"PATH": "/usr/bin:/bin", "HOME": ROOT,
                                                                             "TMPDIR": ROOT}, timeout=600)
    for ln in p.stdout.decode().splitlines():
        if ln.startswith("PROBE-RESULT "):
            return json.loads(ln[len("PROBE-RESULT "):])
    return {"errors": ["probe crashed: %s" % p.stderr.decode()[-1500:]]}


probe.n = 1


def reset_state():
    """Between probes: the service's mutable state goes (store, run repository, records, lock); the installed release and
    root's configuration stay, exactly as on a node whose state directory was purged."""
    for name in os.listdir(lay.state_dir):
        if name != "node.json":
            p_ = os.path.join(lay.state_dir, name)
            shutil.rmtree(p_) if os.path.isdir(p_) and not os.path.islink(p_) else os.unlink(p_)
    for name in os.listdir(lay.authorizations_dir):
        os.unlink(os.path.join(lay.authorizations_dir, name))


def caps(r):
    return r.get("capabilities") or {}


# ── 3a. the installed node admits the synthetic acceptance run ──────────────────────────────────────────────────────────
print("# 3. the installed service, from the installed release only")
r = probe()
if os.environ.get("WF_FIA_DEBUG"):
    print(json.dumps({k: v for k, v in r.items() if k not in ("opened", "modules")}, indent=1, default=str)[:12000])
C.check("the probe imported and ran the installed service without an error", r.get("errors"), [])
C.check("NEG the installed service builds its wiring and every capability is ready (status `capabilities`)",
        {k: v for k, v in caps(r).items() if v != "ok"}, {})
C.check("NEG ... including the pieces 3534161 never wired", {k: caps(r).get(k) for k in (
    "adapters", "worker", "history-verifier", "runtime", "controlled_network", "container", "credentials", "authorizations",
    "execution_profile")}, dict.fromkeys(("adapters", "worker", "history-verifier", "runtime", "controlled_network",
                                          "container", "credentials", "authorizations", "execution_profile"), "ok"))
cont = r.get("container") or {}
C.check("NEG container: the release's published worker, history verifier and enforcement image, definitions in the "
        "INSTALLED release", {k: ((cont.get(k) or {}).get("image_id"), str((cont.get(k) or {}).get("definition", "")).startswith(
            S + os.sep)) for k in ("image", "history_verifier_image", "egress_image")},
        {"image": (WORKER.get("image_id"), True), "history_verifier_image": (HVPIN.get("image_id"), True),
         "egress_image": (EPIN.get("image_id"), True)})
C.check("NEG controlled egress: available, the catalogue's profile, the pinned enforcement image",
        ((r.get("egress") or {}).get("available"), EGRESS_PROFILE in ((r.get("egress") or {}).get("profiles") or ()),
         (r.get("egress") or {}).get("enforcement_image_id")), (True, True, EPIN.get("image_id")))
ad = (r.get("adapters") or {}).get(SYN) or [None, "", None]
C.check("NEG the adapter: the synthetic acceptance adapter, built from the INSTALLED release, ready",
        (ad[0], str(ad[1]).startswith(S + os.sep), ad[2]), ("SyntheticAcceptanceAdapter", True, True))
C.check("the gateway answers the installed client (ping as the operator)", ((r.get("ping") or {}).get("ok"),
                                                                            (r.get("ping") or {}).get("uid")), (True, OP_UID))
sub = r.get("submit") or {}
C.check("NEG submit through the gateway: a native, container, controlled-egress run naming the synthetic acceptance adapter "
        "is ACCEPTED", (sub.get("ok"), sub.get("profile"), sub.get("error") or (sub.get("detail") or {}).get("reason")),
        (True, "native", None))
C.check("the operator's precomputed request digest (wf008c-node-run.py digest, from the release) is the one the gateway "
        "stored: the A1 record for it will match", (len(r.get("digest") or ""), r.get("digest") == sub.get("request_sha256")),
        (64, True))
C.check("the run's tasks: the native plan (prepare, spec-approval preauthorized, execute, review, verify, close)",
        sorted((r.get("status") or {}).get("tasks") and [t["ref"] for t in r["status"]["tasks"]] or []),
        sorted(["prepare", "spec-approval", "execute", "review", "verify", "close"]))
C.check("the scheduler reached the first dispatch (stopped by the probe at the identity check, before any container)",
        (r.get("dispatch_reached"), r.get("refusal")), (True, ["identity_unverifiable", "acceptance_probe_stop"]))
fx = r.get("facts") or {}
C.check("durable state, read back by wf008c-node-run.py facts: the run is open, its request digest the submitted one",
        (fx.get("ok"), (fx.get("run") or {}).get("state"), (fx.get("request") or {}).get("request_sha256") == sub.get(
            "request_sha256")), (True, "open", True))
C.check("A1: the administrator's record for (digest, native-execute, 1) is found by the WIRED reader, with its grant",
        (r.get("a1_found"), r.get("a1_grants")), ([1, 0], [[SLOT, SLOT]]))
C.check("credential delivery path: the wired vault reader yields exactly the granted slot (names only)",
        r.get("vault_environ"), [SLOT])
C.true("no credential value in the service log", not any(VALUE in ln for ln in r.get("lines") or []))
C.check("PLUGIN_DIR is the installed release; the native plan, forge-state and PyYAML come from it",
        (r.get("plugin_dir") == REL, str(r.get("plan", "")).startswith(REL + os.sep),
         str(r.get("forge_state") or "").startswith(REL + os.sep), str(r.get("yaml", "")).startswith(S + os.sep)),
        (True, True, True, True))
C.check("the gate closure: the installed release's gate-runtime digest equals the snapshot plugin's",
        r.get("gate_digest"), (lambda: __import__("forgesched.gateruntime", fromlist=["digest"]).digest(
            os.path.join(SRC, "wellforge-plugin")))())
if WHEEL_NOTE == "the pinned PyYAML wheel":
    C.check("... and the published worker image's pinned gate runtime", r.get("gate_digest"), WORKER.get("gate_runtime_sha256"))
REPO_R, SRC_R = os.path.realpath(REPO) + os.sep, os.path.realpath(SRC) + os.sep
C.check("nothing of the repository or the staged source was read (the installed release alone)",
        [p_ for p_ in r.get("opened") or [] if p_.startswith((REPO_R, SRC_R)) and not p_.startswith(os.path.realpath(
            HELPER))], [])
C.check("every module the service imported is the installed release's or the interpreter's own",
        [m for m in r.get("modules") or [] if m.startswith((REPO_R, SRC_R))], [])


# ── 3b. fail closed, each piece on its own ─────────────────────────────────────────────────────────────────────────────
def refusal(r_):
    s = r_.get("submit") or {}
    d = s.get("detail") or {}
    return s.get("ok"), s.get("error"), d


def neg(desc, r_, *, cap=None, cap_state=None, action=None, code=None, why=None):
    C.check("%s: the probe ran without an error" % desc, r_.get("errors"), [])
    if cap is not None:
        C.check("%s: capability %s is %s" % (desc, cap, cap_state), caps(r_).get(cap), cap_state)
    if action is not None:
        C.true("%s: the service log names the fix (%s)" % (desc, action), any(action in ln for ln in r_.get("lines") or []))
    if code is not None:
        ok, err, d = refusal(r_)
        C.check("%s: the submit is refused %s" % (desc, code), (ok, err), (False, code))
        if why is not None:
            C.true("%s: the refusal carries %r" % (desc, why), why in json.dumps(d))


print("# 4. fail closed with the diagnostic")
reset_state()
saved = open(lay.adapters_config, "rb").read()
os.unlink(lay.adapters_config)
r = probe(adapters=None)
neg("no adapters.json", r, cap="adapters", cap_state="refused:not_configured", action="forge-node adapters set",
    code="harness_unavailable", why="not configured on this node")
with open(lay.adapters_config, "wb") as f:
    f.write(saved)
os.chmod(lay.adapters_config, 0o644)
reset_state()
raw_cfg = open(lay.node_config, "rb").read()
prod = json.loads(raw_cfg)
prod.pop("execution_profile", None)
with open(lay.node_config, "w") as f:
    json.dump(prod, f)
r = probe(adapters=None)
neg("a production deployment naming the synthetic adapter", r, cap="adapters", cap_state="refused:adapter_refused",
    action="--acceptance-profile synthetic", code="harness_unavailable", why="--acceptance-profile synthetic")
with open(lay.node_config, "wb") as f:
    f.write(raw_cfg)
reset_state()
r = probe(adapters=None, adapters_raw=json.dumps({"schema": "wellforge-node-adapters/1", "adapters": {"fake": {"kind": "fake"}}}))
neg("a hand-written adapters.json naming the test double", r, cap="adapters", cap_state="refused:test_double",
    action="forge-node adapters set", code="harness_unavailable")
reset_state()
r = probe(adapters={"schema": "wellforge-node-adapters/1", "adapters": {"fake": {"kind": SYN}}})
C.check("adapters set refuses the test double's name before writing (config_invalid test_double)",
        (r.get("adapters_set_error") or [None, None])[:2], ["config_invalid", "test_double"])
reset_state()
with open(lay.adapters_config, "wb") as f:
    f.write(saved)
os.chmod(lay.adapters_config, 0o644)
r = probe(adapters=None, records=("worker", "egress"))
neg("no history-verifier image record", r, cap="history-verifier", cap_state="refused:image_missing",
    action="image pull --kind history-verifier", code="verification_unavailable", why="history_verifier_not_configured")
reset_state()
r = probe(adapters=None, creds=EMPTY_CREDS)
neg("no credential loaded (removed)", r, cap="credentials", cap_state="refused:credential_unavailable",
    action="credential set %s" % SLOT)
C.check("no credential loaded: the submit is still accepted (the attempt that needs it is refused credential_unavailable "
        "at dispatch, by WF-008A) and the scheduler serves", ((r.get("submit") or {}).get("ok"), r.get("dispatch_reached")),
        (True, True))
C.check("no credential loaded: the wired vault reader yields nothing for the slot", r.get("vault_environ"), [])


def without(rel, desc, **expect):
    """The installed release with one shipped file removed (then restored): verify names it, and the service fails closed."""
    p_ = os.path.join(REL, rel)
    keep = p_ + ".acceptance-away"
    os.rename(p_, keep)
    try:
        reset_state()
        found = [(f.get("reason"), f.get("path")) for f in verify_findings()]
        C.true("%s: forge-node verify reports the incomplete release (%s)" % (desc, found[:2]), bool(found))
        r_ = probe(adapters=None)
        neg(desc, r_, **expect)
        return r_
    finally:
        os.rename(keep, p_)


r = without("wellforge/forge-state.py", "the release without forge-state.py", code="plan_not_executable",
            why="forge_state_unavailable")
C.true("the release without forge-state.py: the refusal names the remedy (forge-node verify, reinstall)",
       "forge-node verify" in json.dumps(r.get("submit") or {}))
without("config/workflows/compiled/native/production.plan.json", "the release without the native compiled plan",
        code="plan_not_executable", why="production.plan.json")
r = without("wellforge/forgesched/acceptance.py", "the release without the synthetic adapter's module",
            code="harness_unavailable")
C.check("the release without the synthetic adapter's module: offered as a refusal, never a fallback",
        ((r.get("adapters") or {}).get(SYN) or [None])[0], "RefusedAdapter")
r = without("scripts/native-gate.py", "the release without the gate closure's native-gate.py")
C.true("the release without native-gate.py: the gate-runtime closure no longer resolves (its digest cannot be computed or "
       "differs from the pin: the published worker's runtime is refused at launch)",
       "gate_digest_error" in r or r.get("gate_digest") != WORKER.get("gate_runtime_sha256"))
reset_state()
C.check("verify is clean again after the restores", [(f.get("reason"), f.get("path")) for f in verify_findings()], [])
C.done()
