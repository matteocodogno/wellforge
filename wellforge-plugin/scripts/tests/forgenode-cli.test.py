#!/usr/bin/env python3
"""forge-node CLI (WF-008B T8): the first stage is a byte-for-byte copy of forge-worker.py's (one canonical source),
usage is exit 2, a first-stage refusal exits 3 in the administrative modes and 0 in `bootstrap`/`service`/`lima-launch` (review B4),
and `doctor` on a host without an installation is "not ok" with named actions (AC-6), never a hang or a prompt.

The subprocess cases need an interpreter whose whole chain is root- or euid-owned and not group/other-writable (the first
stage's own rule); a mise/Homebrew/venv interpreter usually is not. The suite looks for one and prints
"SKIPPED: not a verification" for those cases when none qualifies."""
import io
import os
import re
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import cli  # noqa: E402
from forgenode.layout import Layout  # noqa: E402
T.exercise_deferred_autonomous()   # A19: this suite exercises autonomous nodes and the deferred macOS paths on any host; the default refusal is pinned by its A19 cases

C = T.Checker("forgenode-cli")
SCRIPTS = os.path.dirname(HERE)
NODE, WORKER = os.path.join(SCRIPTS, "forge-node.py"), os.path.join(SCRIPTS, "forge-worker.py")
ROOT = T.make_tmp()

# ── the first stage: one canonical source ─────────────────────────────────────────────────────────────
def first_stage_block(path):
    src = open(path, encoding="utf-8").read()
    start = src.index("import sys\nimport posix\n")
    end = src.index("\n\n\n", src.index("def _fs_refusal_text(r):"))      # the shared block ends with this function
    return src[start:end]


C.check("forge-node.py's first stage is forge-worker.py's, byte for byte", first_stage_block(NODE), first_stage_block(WORKER))
C.true("forge-node.py imports nothing of ours before the first stage",
       not re.search(r"^(from|import) forge", open(NODE).read().split("def main(argv=None):")[0], re.M))
C.check("forge-node.py is executable", os.stat(NODE).st_mode & 0o111 != 0, True)


# ── in-process dispatch (staging layout: nothing on the host is read or written) ─────────────────────────
def call(argv, layout=None):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli.dispatch(argv, package_dir=SCRIPTS, layout=layout)
    return rc, out.getvalue(), err.getvalue()


lay = Layout("darwin" if sys.platform == "darwin" else "linux", root=ROOT)
C.check("no command is usage (2)", call([], lay)[0], 2)
C.check("unknown command is usage (2)", call(["nonsense"], lay)[0], 2)
C.check("register-runtime without --canary-image is usage (2)", call(["register-runtime"], lay)[0], 2)
rc, out, _ = call(["register-runtime", "--canary-image", "sha256:" + "c" * 64], lay)
C.check("register-runtime without an installation is refused", (rc, "config_invalid" in out), (1, True))
C.check("--slot without a purpose is usage (2)",
        call(["plan", "--bundle", ROOT, "--digest", "0" * 64, "--operator", "x", "--authorized-by", "t", "--slot", "A_KEY"], lay)[0], 2)
rc, out, _ = call(["plan", "--bundle", ROOT, "--digest", "0" * 64, "--operator", "x", "--authorized-by", "t"], lay)
C.check("plan on a directory that is not a bundle: bundle_unverified, not a traceback",
        (rc, "bundle_unverified" in out), (1, True))
rc, out, _ = call(["check"], lay)
C.check("check ok", (rc, '"ok": true' in out), (0, True))
rc, out, _ = call(["verify"], lay)
C.check("verify without an installation is refused (config_invalid), not a crash", (rc, "config_invalid" in out), (1, True))
rc, out, _ = call(["image", "pull", "registry.example/worker@sha256:" + "a" * 64], lay)
C.check("image pull without an installation is refused", (rc, "config_invalid" in out), (1, True))
C.check("image without an action is usage (2)", call(["image"], lay)[0], 2)
rc, out, _ = call(["credential", "status", "ANTHROPIC_API_KEY"], lay)
C.check("credential without an installation is refused", (rc, "config_invalid" in out), (1, True))


# regression (CI run 48872439490): `image pull` built its endpoint policy from a bare uid and crashed with a traceback
import copy
from forgeworker import dockerapi as DA
from forgenode import images as IMG
_seen = {}
class _FakeClient:
    def __init__(self, path, endpoint=None, **kw):
        _seen["path"], _seen["peers"] = path, endpoint.peers
_orig = (DA.DockerClient, IMG.pull)
DA.DockerClient = _FakeClient
IMG.pull = lambda client, ref, **kw: type("V", (), {"image_id": "sha256:" + "1" * 64})()
try:
    _cfg = copy.deepcopy(T.sample_config(lay.platform))
    _cfg["service"]["uid"] = os.geteuid()
    _cfg["runtime"]["socket"] = os.path.join(ROOT, "docker.sock")
    _defdir = os.path.join(lay.release_dir(_cfg["release_id"]), "wellforge", "worker-image-gate")   # the default kind: the published worker
    os.makedirs(_defdir, exist_ok=True)
    with open(os.path.join(T.WT.repo_root(), "adapters", "worker-image-gate", "definition.json"), "rb") as _src, \
            open(os.path.join(_defdir, "definition.json"), "wb") as _dst:
        _dst.write(_src.read())
    with redirect_stdout(io.StringIO()):
        _rc = cli._image_pull(lay, _cfg, "registry.example/worker@sha256:" + "a" * 64)
    C.check("image pull as the service identity builds a valid endpoint policy (peer = its own uid)",
            (_rc, [p.uid for p in _seen["peers"]]), (0, [os.geteuid()]))
finally:
    DA.DockerClient, IMG.pull = _orig

# ── subprocess cases: the real first stage ───────────────────────────────────────────────────────────────
def clean_interpreter():
    for cand in ("/Library/Developer/CommandLineTools/usr/bin/python3", "/usr/bin/python3", sys.executable):
        if not os.path.isfile(cand):
            continue
        r = subprocess.run([cand, "-I", "-S", NODE, "check"], env={}, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if r.returncode == 0:
            return cand
    return None


PY = clean_interpreter()
if PY is None:
    print("SKIPPED: not a verification (no interpreter whose chain passes the first stage on this host)")
else:
    def run(args, env=None, flags=("-I", "-S")):
        return subprocess.run([PY] + list(flags) + [NODE] + args, env=env if env is not None else {},
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    # a name dyld/ld.so ignore (a real DYLD_INSERT_LIBRARIES aborts in the loader before Python runs) but the prefix rule refuses
    r = run(["check"], env={"LD_WELLFORGE_PROBE": "1"})
    C.check("LD_* refused by the first stage: exit 3", (r.returncode, b"forbidden_variable" in r.stdout), (3, True))
    r = run(["check"], flags=())
    C.check("missing -I -S refused: exit 3", (r.returncode, b"not_isolated_no_site" in r.stdout), (3, True))
    for mode in ("service", "bootstrap", "lima-launch"):
        r = run([mode, "--config", "/nonexistent"], env={"PYTHONPATH": "/tmp"})
        C.check("%s mode: a first-stage refusal exits 0 (B4) with one stderr line" % mode,
                (r.returncode, r.stdout, r.stderr.count(b"\n")), (0, b"", 1))
    r = run(["doctor"])
    C.check("doctor on an uninstalled host: not ok (1), named actions, no prompt",
            (r.returncode, b"NOT ok" in r.stdout, b"->" in r.stdout), (1, True, True))

    # regression (CI run 48868191530): run from a protected tree as root, forge-node wrote __pycache__ into it and the installer's own
    # bundle re-check then refused the extra files. Run a copy and look for bytecode afterwards.
    import shutil
    COPY = os.path.join(ROOT, "copy")
    os.mkdir(COPY, 0o755)
    for name in ("forge-node.py", "forgenode", "forgeworker", "forgerun"):
        src = os.path.join(SCRIPTS, name)
        dst = os.path.join(COPY, name)
        (shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__")) if os.path.isdir(src) else shutil.copy2(src, dst))
    r = subprocess.run([PY, "-I", "-S", os.path.join(COPY, "forge-node.py"), "doctor"], env={}, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=60)
    found = [d for d, _n, _f in os.walk(COPY) if os.path.basename(d) == "__pycache__"]
    C.check("a run writes no bytecode into the tree it runs from (the copy has no __pycache__)", (r.returncode, found), (1, []))

# the same rule, statically (for hosts where no interpreter passes the first stage)
C.true("main() sets sys.dont_write_bytecode before importing anything of ours",
       0 <= open(NODE).read().index("sys.dont_write_bytecode = True") < open(NODE).read().index("from forgenode import cli"))


# ── A19: the platform scope of autonomous deployment ──────────────────────────────────────────────────
# With the production table (Linux only), every command that creates, extends or exercises an autonomous deployment is
# refused on a macOS layout BEFORE it reads a bundle, configuration or account; check/verify/doctor/uninstall are not.
import json as _json  # noqa: E402
mac = Layout("darwin", root=ROOT)
DIG = "0" * 64
AUTONOMOUS = {
    "plan": ["plan", "--bundle", "/nonexistent-bundle", "--digest", DIG, "--operator", "x", "--authorized-by", "t"],
    "install": ["install", "--bundle", "/nonexistent-bundle", "--expect-digest", DIG, "--operator", "x", "--authorized-by", "t"],
    "register-runtime": ["register-runtime", "--canary-image", "sha256:" + "c" * 64],
    "image": ["image", "pull", "example@sha256:" + "d" * 64],
    "credential": ["credential", "status", "A_KEY"],
    "proof": ["proof", "keychain", "--operator", "x"],
    "catalogue": ["catalogue", "show"],                                                   # WF-008C I1
    "authorize-attempt": ["authorize-attempt", "--request-digest", DIG, "--procedure", "native-execute",   # WF-008C A1
                          "--attempt-seq", "1", "--profile", "p", "--worker-image", "sha256:" + "a" * 64,
                          "--enforcement-image", "sha256:" + "b" * 64, "--grant", "A_KEY=A_KEY"],
    "adapters": ["adapters", "show"],                                                    # WF-008C G-A
}
C.check("A19: the gated command set is exactly the autonomous one", sorted(cli.AUTONOMOUS_COMMANDS), sorted(AUTONOMOUS))
for env in ({}, {"WELLFORGE_AUTONOMOUS_MACOS": "1", "WELLFORGE_PLATFORM": "linux"}):
    saved = dict(os.environ)
    os.environ.update(env)
    try:
        with T.autonomous_platforms("linux"):
            for name, argv in AUTONOMOUS.items():
                rc, out, err = call(argv, mac)
                try:
                    e = _json.loads(out)["error"]
                except (ValueError, KeyError, TypeError):
                    e = {}
                tag = "A19 %s on macOS%s" % (name, " (environment cannot re-enable)" if env else "")
                C.check("%s: refused (exit 1) with unsupported_platform / autonomous_deferred and an action" % tag,
                        (rc, e.get("code"), (e.get("detail") or {}).get("reason"), "Linux" in (e.get("action") or "")),
                        (1, "unsupported_platform", "autonomous_deferred", True))
            for name, argv in (("check", ["check"]), ("verify", ["verify"]), ("doctor", ["doctor", "--json"]),
                               ("uninstall", ["uninstall"])):
                rc, out, err = call(argv, mac)
                C.true("A19 %s on macOS: not refused by the platform gate" % name, "autonomous_deferred" not in out + err)
    finally:
        os.environ.clear()
        os.environ.update(saved)
with T.autonomous_platforms("linux"):
    rc, out, _ = call(AUTONOMOUS["register-runtime"], Layout("linux", root=ROOT))
    C.true("A19: a Linux layout passes the gate (refused later, for its own reason)", rc == 1 and "autonomous_deferred" not in out)

T.cleanup(ROOT)
C.done()
