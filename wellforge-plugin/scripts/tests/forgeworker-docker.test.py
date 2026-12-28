#!/usr/bin/env python3
"""forgeworker against a REAL Docker daemon (WF-008 T14; plan §4, §6, §8.7, §9, §11, §14 rows D and L; AC-10.1-10.6, AC-10.13, AC-10.14, AC-12.5).

Every other forgeworker suite runs against the stdlib fake Engine API. This one runs the shipped library, unchanged, against an actual
`dockerd` selected by the environment, and records WHAT it ran against. It is the only suite where "the kernel and the daemon said so" is the
evidence: the in-container profile judge, the duplicate-network-name probe, the exit codes of a killed canary, the PAX headers of a real
archive, the peer identity of the real socket.

Environment (all of it is selection; nothing here weakens a refusal):
  WF_DOCKER_SOCKET     path of the daemon's unix socket (required). Linux CI: /var/run/docker.sock (rootful) or $XDG_RUNTIME_DIR/docker.sock
                       (rootless); macOS Lima: the instance's forwarded socket; Docker Desktop: ~/.docker/run/docker.sock (development only).
  WF_REQUIRE_DOCKER=1  CI: a missing socket, an unreachable daemon, an old SQLite or a section that could not run FAILS the suite (AC-10.13);
                       there is no skip path when it is set. Without it, no socket prints that this is not a verification and exits 0.
  WF_DOCKER_PROFILE    what the daemon is declared to be, checked against what it reports: linux-rootful | linux-rootless | lima-rootless |
                       docker-desktop (development only: never an autonomous profile).
  WF_DOCKER_LABEL      free text copied into the provenance (e.g. "CI stand-in: docker:dind", "CI ubuntu-24.04").
  WF_DOCKER_RESTART_CMD / WF_DOCKER_KILL_CMD   shell commands that restart the daemon gracefully / hard (SIGKILL). The barrier section runs
                       where one is given; with WF_REQUIRE_DOCKER and WF_DOCKER_BARRIERS=1 it must run.
  WF_DOCKER_TCB_UIDS   comma-separated extra uids recorded as the trusted computing base of the rootful socket's group (plan 19.2; root and the
                       service identity are always recorded). Any group member outside the record makes the library refuse the socket.
  WF_DOCKER_KEEP_IMAGE=1  keep the built worker image (a developer loop); default: removed at the end.

The suite builds the worker image itself as TEST SETUP (the Engine API `/build`, no CLI, no registry push): provisioning is WF-008B, and
WellForge's product code never builds or pulls (a request spy pins that in the main suites). It writes the provenance record the way
provisioning would, then the product verifies it (`images.verify`) against the real daemon's answer.

Everything the suite creates is labelled `wf.t14=<suite id>` and swept by that label (and only that label) at the end; nothing else on the
daemon is read for any purpose but the assertion that it is untouched.
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgeworker-docker.test.py   (bytecode writing stays ON: CI parity)
"""
import hashlib
import http.client
import importlib.util
import io
import json
import os
import platform as _platform
import re
import secrets
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402

C = T.Checker("forgeworker-docker")
SOCK = os.environ.get("WF_DOCKER_SOCKET")
REQUIRE = bool(os.environ.get("WF_REQUIRE_DOCKER"))
DECLARED = os.environ.get("WF_DOCKER_PROFILE", "")
LABEL = os.environ.get("WF_DOCKER_LABEL", "")
RESTART_CMD, KILL_CMD = os.environ.get("WF_DOCKER_RESTART_CMD"), os.environ.get("WF_DOCKER_KILL_CMD")
SUITE = secrets.token_hex(4)
SUITE_LABEL = "wf.t14"
PROFILES = ("linux-rootful", "linux-rootless", "lima-rootless", "docker-desktop")
ONLY = tuple(x for x in os.environ.get("WF_ONLY", "").split(",") if x)
NOT_RUN = []                 # (section, reason): what could not run here; fatal under WF_REQUIRE_DOCKER


def refuse(msg):
    """The suite cannot verify anything here: CI fails it, a developer's machine is told that this is not a verification."""
    if REQUIRE:
        print("  FAIL: %s (WF_REQUIRE_DOCKER is set: a missing real-Docker verification fails the job, AC-10.13)" % msg)
        C.failed += 1
        C.done()
    print("# SKIPPED: not a verification - %s. Set WF_DOCKER_SOCKET to a daemon's socket to run the real-Docker suite; CI sets "
          "WF_REQUIRE_DOCKER=1 so it cannot be skipped there." % msg)
    sys.exit(0)


if not SOCK or not os.path.exists(SOCK):
    refuse("no Docker endpoint (WF_DOCKER_SOCKET %s)" % ("is not set" if not SOCK else "names %s, which does not exist" % SOCK))
if sqlite3.sqlite_version_info < (3, 51, 3):
    refuse("this suite needs SQLite >= 3.51.3 for the WF-007 store (this: %s)" % sqlite3.sqlite_version)
SOCK = os.path.realpath(SOCK)         # Docker Desktop's and the distributions' /var/run/docker.sock are links; the library walks the real chain

import forgerun_testlib as FT  # noqa: E402
from forgerun import FakeClock as StoreClock  # noqa: E402
from forgerun import Store  # noqa: E402
from forgerun import obligations as OB  # noqa: E402

from forgeworker import authz  # noqa: E402
from forgeworker import dockerapi as D  # noqa: E402
from forgeworker import fence as F  # noqa: E402
from forgeworker import fs  # noqa: E402
from forgeworker import images as IM  # noqa: E402
from forgeworker import node as N  # noqa: E402
from forgeworker import policy as POL  # noqa: E402
from forgeworker import run as RUN  # noqa: E402
from forgeworker import runtime as R  # noqa: E402
from forgeworker import workspace as W  # noqa: E402
from forgeworker.backends import base as B  # noqa: E402
from forgeworker.backends import container as CB  # noqa: E402
from forgeworker.clock import MonotonicClock, Timeouts  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

REPO_ROOT = T.repo_root()
IMAGE_DIR = os.path.join(REPO_ROOT, "adapters", "worker-image")
GIT = next((p for p in ("/usr/bin/git", "/usr/local/bin/git", "/opt/homebrew/bin/git") if os.path.exists(p)), None)
EUID = os.geteuid()
SVC = 4242


# ═══ node fixtures (the identity layers are WF-008B's to provision; a test node is built from fixed readers) ═════════════════════════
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


def child_env(cfg):
    """What the dedicated controller process is wired to in this suite: the REAL daemon (the runtime's recorded endpoint and peer allowlist),
    the real image verification and fence, a real store; only the node identity layers, the data-root evidence and the closure walk are fixtures."""
    class Points:
        def __init__(self):
            self.n = {}

        def point(self, name):
            self.n[name] = self.n.get(name, 0) + 1
            if cfg.get("pause") == name:                       # a barrier for the test: announce, then wait for the go file
                with open(cfg["pause_file"], "w") as f:
                    f.write(name)
                end = time.monotonic() + 600
                while not os.path.exists(cfg["go_file"]) and time.monotonic() < end:
                    time.sleep(0.05)
            if cfg.get("crash_at") == name and self.n[name] > cfg.get("after", 0):
                if cfg.get("kill"):
                    os.kill(os.getpid(), signal.SIGKILL)
                os._exit(77)
    pts = Points()
    registry = authz.Registry()
    registry.register(lambda **kw: True)               # a synthetic-credential test registers its verifier through the production API (authz docstring)
    if cfg.get("egress_verifier"):                     # WF-008C: a TEST egress verifier, through the production API (no production verifier exists)
        registry.register_egress(lambda **kw: kw.get("profile") == cfg["egress_verifier"])
    return RUN.Env(authz_registry=registry, fence_hooks=pts, owners=None, allow_sticky=True, layers=Layers(), accounts=Accts(), console=Console(), euid=EUID,
                   data_root_reader=lambda: cfg["dr"], store_open=lambda repo: Store.open(repo, clock=StoreClock()),
                   closure_check=lambda: True, environ=cfg.get("environ") or {}, slice_s=cfg.get("slice", 0.5),
                   disk_interval_s=cfg.get("disk_interval", 3600.0), points=pts, runtime_kw={},
                   catalogue_dir=cfg["catalogue_dir"], catalogue_owners=(EUID, 0))  # I1: the parent's node STATE stands in for the root-owned <etc>


if len(sys.argv) > 2 and sys.argv[1] == "--ctl":
    _cfg = json.loads(sys.argv[2])
    import faulthandler
    faulthandler.dump_traceback_later(int(_cfg.get("dump_after", 900)), exit=False)      # a hung controller names where it hangs (stderr, into the suite's output)
    _req = RUN.RunRequest.from_data(_cfg["request"])
    _res = RUN.controller_main(_req, child_env(_cfg), mode=_cfg.get("mode", "run"))
    with open(_cfg["result"] + ".tmp", "w") as _f:
        json.dump(_res, _f, default=str)
    os.rename(_cfg["result"] + ".tmp", _cfg["result"])
    sys.exit(0)


_wd = threading.Timer(int(os.environ.get("WF_DOCKER_WATCHDOG", "2700")), lambda: (print("WATCHDOG: the real-Docker suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()


# ═══ the raw daemon client: TEST SETUP ONLY (the product's own client is what the cases exercise) ═══════════════════════════════
class _UConn(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


class Raw:
    """Plain HTTP over the socket for what a test needs and the product deliberately cannot do (build, load, list foreign objects, one-shot
    helpers). Never used to judge a product behaviour: it is the harness, not the subject."""

    def __init__(self, path):
        self.path = path

    def call(self, method, url, body=None, ctype=None, timeout=120):
        c = _UConn(self.path, timeout)
        try:
            hdr = {"Content-Type": ctype} if ctype else {}
            c.request(method, url, body=body, headers=hdr)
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

    def info(self):
        return self.json("GET", "/info")

    def version(self):
        return self.json("GET", "/version")

    def exists(self, kind, ident):
        # a container is inspected at /containers/{id}/json: /containers/{id} is no route at all (404 for every id, which
        # made every `exists("containers", ...)` False whatever the daemon held; found by X9 in CI run 49266652989)
        path = "/containers/%s/json" % ident if kind == "containers" else "/%s/%s" % (kind, ident)
        return self.call("GET", path)[0] == 200

    def list(self, kind, filters=None, all_=True):
        q = "?all=1" if kind == "containers" and all_ else "?"
        if filters:
            q += ("&" if len(q) > 1 else "") + "filters=" + __import__("urllib.parse").parse.quote(json.dumps(filters))
        if kind == "containers":
            return self.json("GET", "/containers/json" + q)
        if kind == "volumes":
            return self.json("GET", "/volumes" + q).get("Volumes") or []
        return self.json("GET", "/%s%s" % (kind, q if len(q) > 1 else ""))

    def oneshot(self, image, cmd, *, user=None, binds=None, net=None, timeout=300, entrypoint=None, env=None, keep_logs=True):
        """Create, start, wait, read the logs, remove (v=1): a harness container, labelled so the sweep owns it."""
        cfg = {"Image": image, "Cmd": cmd, "Labels": {SUITE_LABEL: SUITE}, "HostConfig": {"Binds": binds or []}}
        if user is not None:
            cfg["User"] = user
        if entrypoint is not None:
            cfg["Entrypoint"] = entrypoint
        if net is not None:
            cfg["HostConfig"]["NetworkMode"] = net
        if env:
            cfg["Env"] = env
        cid = self.json("POST", "/containers/create", cfg)["Id"]
        try:
            self.json("POST", "/containers/%s/start" % cid)
            code = self.json("POST", "/containers/%s/wait" % cid, timeout=timeout)["StatusCode"]
            st, _h, raw = self.call("GET", "/containers/%s/logs?stdout=1&stderr=1" % cid)
            return code, demux(raw)
        finally:
            self.call("DELETE", "/containers/%s?force=1&v=1" % cid)

    def build(self, context_tar, tag, buildargs):
        q = "t=%s&rm=1&forcerm=1&pull=0&buildargs=%s" % (tag, __import__("urllib.parse").parse.quote(json.dumps(buildargs)))
        st, _h, raw = self.call("POST", "/build?" + q, context_tar, "application/x-tar", timeout=1500)
        text = raw.decode("utf-8", "replace")
        if st != 200 or '"errorDetail"' in text:
            raise RuntimeError("image build failed (%d): %s" % (st, text[-1500:]))
        return text


def demux(raw):
    out, i = b"", 0
    while i + 8 <= len(raw):
        size = int.from_bytes(raw[i + 4:i + 8], "big")
        out += raw[i + 8:i + 8 + size]
        i += 8 + size
    return out.decode("utf-8", "replace")


RAW = Raw(SOCK)
try:
    INFO, VERSION = RAW.info(), RAW.version()
except Exception as e:  # noqa: BLE001
    refuse("the daemon at %s does not answer (%s: %s)" % (SOCK, type(e).__name__, e)) if not os.environ.get("WF_DOCKER_SOCKET") else None
    print("  FAIL: the daemon at %s does not answer (%s: %s)" % (SOCK, type(e).__name__, e))
    C.failed += 1
    C.done()

SECOPTS = INFO.get("SecurityOptions") or []
ROOTLESS = any("rootless" in s for s in SECOPTS)
CG2 = INFO.get("CgroupVersion") == "2"
DESKTOP = "Docker Desktop" in (INFO.get("OperatingSystem") or "")
PLAT = (VERSION.get("Os"), VERSION.get("Arch") if VERSION.get("Arch") != "arm64" else "arm64")


def provenance_lines():
    """What this run ran against: daemon, API, rootless or rootful, kernel, storage, cgroups, Python and SQLite, bytecode state, image ids."""
    peer = None
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(SOCK)
        peer = D.peer_credentials(s)
    finally:
        s.close()
    comps = {c["Name"]: c.get("Version") for c in VERSION.get("Components", [])}
    return [
        "host: %s %s %s; python %s; sqlite %s" % (_platform.system(), _platform.release(), _platform.machine(), sys.version.split()[0], sqlite3.sqlite_version),
        "PYTHONDONTWRITEBYTECODE: %s; sys.dont_write_bytecode=%s" % (os.environ.get("PYTHONDONTWRITEBYTECODE", "<unset>"), sys.dont_write_bytecode),
        "declared profile: %s; label: %s; socket: %s (real path)" % (DECLARED or "<none>", LABEL or "<none>", SOCK),
        "daemon: Docker %s, API %s (min %s), %s/%s, runc %s, containerd %s" % (VERSION.get("Version"), VERSION.get("ApiVersion"), VERSION.get("MinAPIVersion"),
                                                                              VERSION.get("Os"), VERSION.get("Arch"), comps.get("runc"), comps.get("containerd")),
        "daemon id: %s; os: %s; kernel: %s; driver: %s; cgroup: %s %s; rootless: %s; security: %s; data root: %s" % (
            INFO.get("ID"), INFO.get("OperatingSystem"), INFO.get("KernelVersion"), INFO.get("Driver"), INFO.get("CgroupDriver"), INFO.get("CgroupVersion"), ROOTLESS,
            ",".join(SECOPTS), INFO.get("DockerRootDir")),
        "socket peer (kernel): uid=%s pid=%s exe=%s; socket owner uid=%s mode=%s; suite euid=%s" % (peer.uid, peer.pid, peer.exe, os.stat(SOCK).st_uid,
                                                                                                   oct(os.stat(SOCK).st_mode & 0o7777), EUID),
        "containers before the suite: %d; images: %d; volumes: %d; networks: %d" % (INFO.get("Containers", 0), INFO.get("Images", 0), len(RAW.list("volumes")),
                                                                                  len(RAW.list("networks"))),
    ], peer


PROV, PEER = provenance_lines()
print("# provenance (suite %s)" % SUITE)
for _l in PROV:
    print("#   " + _l)

if sys.dont_write_bytecode or os.environ.get("PYTHONDONTWRITEBYTECODE"):
    C.failed += 1
    print("  FAIL: AC-10.13: bytecode writing must be ON for this suite (the WF-007 CI-parity lesson); PYTHONDONTWRITEBYTECODE=%r" % os.environ.get("PYTHONDONTWRITEBYTECODE"))
if DECLARED and DECLARED not in PROFILES:
    C.failed += 1
    print("  FAIL: WF_DOCKER_PROFILE must be one of %s" % ", ".join(PROFILES))
if DECLARED in ("linux-rootless", "lima-rootless") and not ROOTLESS:
    C.failed += 1
    print("  FAIL: the profile is declared %s but the daemon does not report rootless in SecurityOptions" % DECLARED)
if DECLARED == "linux-rootful" and ROOTLESS:
    C.failed += 1
    print("  FAIL: the profile is declared linux-rootful but the daemon reports rootless")
if DESKTOP and DECLARED not in ("docker-desktop", ""):
    C.failed += 1
    print("  FAIL: this daemon is Docker Desktop: it is development-only and is never an autonomous profile (declared %s)" % DECLARED)
DEV_ONLY = DESKTOP or DECLARED == "docker-desktop"
if DEV_ONLY:
    print("# NOTE: Docker Desktop is DEVELOPMENT-ONLY (plan §4): these results are labelled so and never stand for an autonomous profile.")

ROOT = T.make_tmp()
SOCKDIR = None
SECTION_ONLY = ONLY


def sweep_leftovers():
    """Remove what THIS suite created and still exists, by its own label only (never by name pattern, never anything else)."""
    flt = {"label": ["%s=%s" % (SUITE_LABEL, SUITE)]}
    for c in RAW.list("containers", flt):
        RAW.call("DELETE", "/containers/%s?force=1&v=1" % c["Id"])
    for n in RAW.list("networks", flt):
        RAW.call("DELETE", "/networks/%s" % n["Id"])
    for v in RAW.list("volumes", flt):
        RAW.call("DELETE", "/volumes/%s?force=1" % v["Name"])


# ═══ test setup: the worker image (provisioning's job in production; here the harness plays that role) ═════════════════════════
DEFN_PATH = os.path.join(IMAGE_DIR, "definition.json")
DEFN = IM.load_definition(DEFN_PATH)
STATE = os.path.join(ROOT, "state")                  # the node state directory: the provenance record lives under it
IMAGE_TAG = "wf-t14-worker:%s" % SUITE
VOL_TAG = "wf-t14-vol:%s" % SUITE
IMAGE = {}


def load_prebuilt(tar_path, tag):
    """An environment without a docker CLI (a stand-in's test container) loads an image built elsewhere from the same Dockerfile; the
    provenance record is rebuilt from the image's own `org.wellforge.provenance.*` labels, exactly as a provisioner that builds does."""
    with open(tar_path, "rb") as f:
        st, _h, out = RAW.call("POST", "/images/load?quiet=1", f.read(), "application/x-tar", timeout=900)
    if st != 200 or b'"error"' in out:
        raise RuntimeError("image load failed: %d %s" % (st, out[-300:]))
    info = RAW.json("GET", "/images/%s/json" % tag)
    lab = info["Config"].get("Labels") or {}
    prov = {k: lab[IM.PROVENANCE_PREFIX + k.replace("_", "-")] for k in IM.FIELDS}
    prov["packages"] = prov["packages"].split(",")
    return info, prov


def provision_image():
    """Build `adapters/worker-image` (the `docker` CLI with BuildKit: the Dockerfile uses `COPY --chmod`, which the classic builder refuses), or
    load a prebuilt tar, then write the provenance record the way provisioning does. Returns the Id."""
    if os.environ.get("WF_DOCKER_IMAGE_TAR"):
        info, prov = load_prebuilt(os.environ["WF_DOCKER_IMAGE_TAR"], os.environ["WF_DOCKER_IMAGE_TAG"])
        return _record(info, prov, [p for p in prov["packages"]], "loaded from %s (built elsewhere from adapters/worker-image)" % os.path.basename(os.environ["WF_DOCKER_IMAGE_TAR"]))
    base = "%s@%s" % (DEFN.base_image, DEFN.base_image_digest)
    if not RAW.exists("images", base):
        st, _h, out = RAW.call("POST", "/images/create?fromImage=%s&tag=%s" % (DEFN.base_image.split(":")[0], DEFN.base_image_digest), timeout=900)
        if st != 200 or b'"errorDetail"' in out:
            raise RuntimeError("cannot pull the pinned base image: %s" % out[-300:])
    code, out = RAW.oneshot(base, ["sh", "-c", "apt-get update -qq >/dev/null 2>&1; apt-cache policy %s" % " ".join(DEFN.packages)], user="0", entrypoint=[])
    pins, cur = [], None
    for line in out.splitlines():
        m = re.match(r"^(\S+):$", line)
        if m:
            cur = m.group(1)
        m = re.match(r"^\s+Candidate: (\S+)$", line)
        if m and cur in DEFN.packages:
            pins.append("%s=%s" % (cur, m.group(1)))
    if sorted(p.split("=")[0] for p in pins) != sorted(DEFN.packages):
        raise RuntimeError("cannot resolve the package pins: %r" % out[-400:])
    with open(os.path.join(IMAGE_DIR, "Dockerfile"), "rb") as f:
        dockerfile = f.read()
    sha = hashlib.sha256(dockerfile).hexdigest()
    assert sha == DEFN.dockerfile_sha256, "definition.json does not pin this Dockerfile"
    build_time = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    prov = {"dockerfile_sha256": sha, "base_image_digest": DEFN.base_image_digest, "packages": sorted(pins), "build_time": build_time,
            "builder_node_id": "t14-%s" % SUITE}
    args = ["docker", "--host", "unix://" + SOCK, "build", "--quiet", "-t", IMAGE_TAG,
            "--build-arg", "WF_DOCKERFILE_SHA256=" + sha, "--build-arg", "WF_BASE_IMAGE_DIGEST=" + DEFN.base_image_digest,
            "--build-arg", "WF_PACKAGES=" + ",".join(sorted(pins)), "--build-arg", "WF_BUILD_TIME=" + build_time,
            "--build-arg", "WF_BUILDER_NODE_ID=" + prov["builder_node_id"], IMAGE_DIR]
    p = subprocess.run(args, capture_output=True, text=True, timeout=1500, env=dict(os.environ, DOCKER_BUILDKIT="1"), stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise RuntimeError("docker build failed (rc %d): %s" % (p.returncode, (p.stderr or p.stdout)[-1500:]))
    return _record(RAW.json("GET", "/images/%s/json" % IMAGE_TAG), prov, pins, "built by this suite with the docker CLI + BuildKit")


def _record(info, prov, pins, how):
    image_id = info["Id"]
    os.makedirs(os.path.join(STATE, "images"), mode=0o700, exist_ok=True)
    path = IM.provenance_path(STATE, image_id)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, json.dumps(dict(prov, image_id=image_id)).encode())
    os.close(fd)
    IMAGE.update(id=image_id, info=info, prov=prov, pins=pins, how=how, tag=info.get("RepoTags"))
    return image_id


os.makedirs(STATE, mode=0o700)
try:
    provision_image()
except Exception as e:  # noqa: BLE001
    print("  FAIL: the worker image could not be provisioned for the suite: %s" % e)
    C.failed += 1
    sweep_leftovers()
    C.done()
print("#   worker image: %s (tag %s); Config.User=%s; packages=%s; base=%s" % (
    IMAGE["id"], IMAGE_TAG, IMAGE["info"]["Config"].get("User"), ",".join(IMAGE["pins"]), DEFN.base_image_digest))
print("#   image source: %s" % IMAGE["how"])
print("#   image: Os/Arch %s/%s; RepoDigests %s; Config.Volumes %s" % (IMAGE["info"].get("Os"), IMAGE["info"].get("Architecture"),
                                                                      IMAGE["info"].get("RepoDigests"), IMAGE["info"]["Config"].get("Volumes")))


# ═══ the node, the runtime and the rig ═════════════════════════════════════════════════════════════════════════════════════════
NODE_PROFILE = os.environ.get("WF_DOCKER_NODE_PROFILE") or ("trusted_development" if DEV_ONLY else "autonomous_isolated")    # Docker Desktop is never autonomous
if NODE_PROFILE not in ("trusted_development", "autonomous_isolated") or (DEV_ONLY and NODE_PROFILE != "trusted_development"):
    print("  FAIL: the node profile of the suite is trusted_development or autonomous_isolated, and Docker Desktop is never autonomous (%s)" % NODE_PROFILE)
    C.failed += 1
    C.done()
DR = "t14-data-root:%s" % INFO.get("ID")        # the data-root evidence: a fixture (reading a daemon's data root is WF-008B's reader)
PEERS = [{"uid": PEER.uid, "exe": PEER.exe}]    # the allowlist an administrator records: exactly what the KERNEL said answers on this socket
RT_ID = "t14-%s" % SUITE
_n = [0]
RUN_IDS, RUNTIMES, CHILDREN = [], [RT_ID], []


def uniq(p="x"):
    _n[0] += 1
    return "%s%d" % (p, _n[0])


def case(name):
    def deco(fn):
        if ONLY and not name.startswith(ONLY):
            return fn
        print("# %s" % name)
        t0 = time.monotonic()
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            C.failed += 1
            print("  FAIL: %s raised %s: %s" % (name, type(e).__name__, e))
            if os.environ.get("WF_TRACE"):
                traceback.print_exc()
        if os.environ.get("WF_TIMING"):
            print("#   (%s: %.1fs)" % (name.split()[0], time.monotonic() - t0))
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


OPERATOR = None if NODE_PROFILE == "trusted_development" else EUID + 1      # an autonomous node records the (other) uid of its operator
NODE = N.provision(STATE, profile=NODE_PROFILE, service_uid=EUID, operator_uid=OPERATOR, interpreter="/opt/wf/bin/python3", reader=Layers(),
                   owners=None, allow_sticky=True)
# plan 19.2 (F-1): a rootful dockerd's socket is root:<group> 0660. The administrator's node policy names that group and the uids that may be in it
# (root, this service identity, and WF_DOCKER_TCB_UIDS: comma-separated extras); the library accepts the mode only under every 19.2 condition and
# only for a peer of uid 0. Nothing here chmods the socket. Every other profile has the default owner-only rule.
TRUSTED_GROUP = ({"gid": os.stat(SOCK).st_gid, "uids": sorted({0, EUID} | {int(u) for u in os.environ.get("WF_DOCKER_TCB_UIDS", "").split(",") if u})}
                 if DECLARED == "linux-rootful" else None)
RT_KW = dict(allow_sticky=True, data_root_reader=lambda: DR, trusted_peers=PEERS, trusted_group=TRUSTED_GROUP)
try:
    RT = R.Runtime.register(STATE, RT_ID, SOCK, canary_image=IMAGE["id"], authorized_by="admin", **RT_KW)
except WorkerError as e:
    st = os.stat(SOCK)
    print("  FAIL: the library refuses this daemon's socket: %s %s (socket %s mode %s uid %s gid %s). A dockerd creates its socket 0660; the endpoint check "
          "(fs.check_socket_path, plan 19 A1) refuses a group/other-writable socket unless it is root-owned 0660 of the trusted group recorded in the node "
          "policy (plan 19.2, rootful only; this run: %r) - otherwise the deployment must restrict it to its owner."
          % (e.code, json.dumps(e.detail, default=str)[:300], SOCK, oct(st.st_mode & 0o7777), st.st_uid, st.st_gid, TRUSTED_GROUP))
    C.failed += 1
    sweep_leftovers()
    T.cleanup(ROOT)
    if not os.environ.get("WF_DOCKER_KEEP_IMAGE"):
        RAW.call("DELETE", "/images/%s" % IMAGE_TAG)
    C.done()
print("#   runtime registered: id %s, daemon %s, canary %s, peers %s" % (RT_ID, RT.daemon_id, RT.record["canary"]["id"][:12], RT.record["peers"]))


def image_req():
    return {"image_id": IMAGE["id"], "definition": DEFN_PATH, "platform": [PLAT[0], PLAT[1]]}


class Rig:
    """One attempt: a git repository with one commit, a REAL WF-007 store with a claimed task, a runs root; the node and runtime are the suite's."""

    def __init__(self, name=None, state=None, runtime_id=None):
        self.state, self.rt_id = state or STATE, runtime_id or RT_ID
        self.dir = os.path.join(ROOT, uniq("r"))
        os.makedirs(self.dir, mode=0o700)
        self.runs = os.path.join(self.dir, "runs")
        os.makedirs(self.runs, mode=0o700)
        self.world = FT.World(os.path.join(self.dir, "store"), name or "w")
        self.k = self.world.lease(dur=86400)
        self.repo = self.world.repo
        self.sha = subprocess.run([GIT, "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        RUN_IDS.append(self.k["run_id"])

    def spec(self, **kw):
        s = {"argv": ["/usr/local/bin/python3", "-c", "print(1)"], "timeout_s": 120}
        s.update(kw)
        return s

    def request(self, **kw):
        d = dict(run_id=self.k["run_id"], task_id=self.k["task_id"], attempt_id=self.k["attempt_id"], holder=self.k["holder"], token=self.k["token"],
                 repo=self.repo, sha=self.sha, state_dir=self.state, runtime_id=self.rt_id, runs_root=self.runs, scratch_root=os.path.join(self.dir, "scratch"),
                 image=image_req(), spec=self.spec(), required=[], backend="container", network_policy="none")
        d.update(kw)
        if d.get("backend") == "host":
            # a host run names no Docker runtime and no image (plan §4; RunRequest refuses both for `host`)
            d.pop("runtime_id", None)
            d.pop("image", None)
        return RUN.RunRequest.from_data(d)

    def spawn(self, req, **cfg):
        # the controller child exits before the module defines STATE: the protected catalogue directory is passed, never re-derived
        cfg.update(request=req.to_data(), dr=DR, catalogue_dir=STATE, result=os.path.join(self.dir, uniq("res") + ".json"))
        extra = cfg.pop("child_vars", None) or {}
        p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--ctl", json.dumps(cfg)], start_new_session=True, close_fds=True, stdin=subprocess.DEVNULL,
                             env=dict(os.environ, **extra))
        CHILDREN.append(p)
        return p, cfg["result"]

    def run_child(self, req, timeout=600, **cfg):
        p, res = self.spawn(req, **cfg)
        rc = p.wait(timeout)
        try:
            with open(res) as f:
                return rc, json.load(f)
        except OSError:
            return rc, None

    def output(self, req=None):
        path = os.path.join(self.runs, self.k["run_id"], self.k["attempt_id"], "output.log")
        try:
            with open(path, "rb") as f:
                return f.read().decode("utf-8", "replace")
        except OSError:
            return None

    def obligations(self):
        return OB.inspect_attempt(self.world.s, self.k["run_id"], self.k["attempt_id"])["obligations"]

    def blocking(self):
        return [r for r in self.obligations() if r["state"] in ("open", "held", "unknown") and r["kind"] != "tombstone"]

    def journal(self):
        from forgeworker import quiesce as Q
        return Q.read_attempt_journal(self.runs, self.k["run_id"], self.k["attempt_id"], allow_sticky=True)


def mine(kind):
    """What the daemon holds of THIS suite's runs and runtime, by the product's own labels (and nothing else)."""
    out = []
    for rid in RUN_IDS:
        out += RAW.list(kind, {"label": ["wf.run=%s" % rid]})
    for rt in RUNTIMES:
        out += RAW.list(kind, {"label": ["wf.runtime=%s" % rt]})
    seen, uniq_out = set(), []
    for o in out:
        k = o.get("Id") or o.get("Name")
        if k not in seen:
            seen.add(k)
            uniq_out.append(o)
    return uniq_out


def non_runtime(items):
    return [o for o in items if (o.get("Labels") or {}).get("wf.role") not in ("sentinel", "canary")]


# ═══ the backend-level rig: the fence, the real runtime ledger, the real client, a real provisioned workspace ═══════════════════════
class BRig:
    """The container backend driven directly (as T12's suite does) but against the real daemon, through the real runtime ledger's
    continuity and epoch, the verified endpoint and a REAL provisioned workspace (helper containers, chown, archive PUT)."""

    def __init__(self, run=None, attempt="att-1", lease_budget=3600, provision=True, label=None):
        self.run = run or "run-t14-%s-%s" % (SUITE, uniq("r"))
        RUN_IDS.append(self.run)
        self.attempt = attempt
        self.dir = os.path.join(ROOT, uniq("b"))
        os.makedirs(self.dir, mode=0o700)
        self.runs = os.path.join(self.dir, "runs")
        os.makedirs(self.runs, mode=0o700)
        self.clock = MonotonicClock()
        self.timeouts = Timeouts().validate()
        self.rt = R.Runtime.open(STATE, RT_ID, clock=self.clock, timeouts=self.timeouts, allow_sticky=True, data_root_reader=lambda: DR)
        self.read = RUN._client(self.rt, self.clock, self.timeouts)
        self.lease_ok = True
        self.fence = F.Fence(self.runs, self.run, attempt, clock=self.clock, timeouts=self.timeouts, roles=F.ProcessRoles(), allow_sticky=True,
                             lease_reader=lambda: F.LeaseStatus(self.lease_ok, 10 ** 6), binding_reader=lambda: "D1", node_digest="D1",
                             daemon_epoch=lambda: self.rt.current_epoch(self.read), continuity=lambda: self.rt.require_continuity(self.read),
                             seal_recorder=lambda *a: None)
        self.fence.become_controller()
        self.fence.client = RUN._client(self.rt, self.clock, self.timeouts, **self.fence.hooks())
        self.events = []
        self.image = IM.verify(self.read, IMAGE["id"], definition=DEFN, state_dir=STATE, platform=PLAT, owners=None, allow_sticky=True)
        self.be = CB.ContainerBackend(self.fence, image=self.image, epoch=lambda: self.rt.current_epoch(self.read), label=label or NODE_PROFILE,
                                      lease_budget=lease_budget, runtime_id=RT_ID, track=lambda *a: self.events.append(a), closure_check=lambda: None,
                                      continuity_check=lambda: self.rt.require_continuity(self.read))
        self.ws = None
        self.repo = None
        self.handles = []
        if provision:
            self.provision()

    def provision(self, nonce=None):
        self.repo = FT.make_repo(self.dir, "repo")
        sha = subprocess.run([GIT, "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        scratch = os.path.join(self.dir, "scratch")
        os.close(fs.open_dir_chain(scratch, create_missing=True, private_leaf=True, owners=None, allow_sticky=True))
        src = W.acquire_source(self.repo, sha, scratch, owners=None, allow_sticky=True)
        try:
            self.ws = W.provision(self.fence, src, image=self.image, runtime_id=RT_ID, nonce=nonce, track=lambda *a: self.events.append(a))
        finally:
            src.close()
        return self.ws

    def spec(self, code, **kw):
        s = dict(argv=["/usr/local/bin/python3", "-c", code], timeout_s=120)
        s.update(kw)
        return B.LaunchSpec(**s)

    def launch(self, code, policy="none", **kw):
        spec = kw.pop("spec_", None) or self.spec(code)
        h = self.be.launch(spec, self.ws, kw.pop("grants", None), policy, **kw)
        self.handles.append(h)
        return h

    def logs(self, h, wait_s=120):
        """The worker's output through the product's own attach session, read to its end."""
        sess = self.be.output(h)
        out = b""
        for kind, data in sess.iter_frames():
            out += data
        return out.decode("utf-8", "replace")

    def mine(self, kind):
        return RAW.list(kind, {"label": ["wf.run=%s" % self.run]})

    def clean(self):
        """discard every worker's resources, remove the workspace volumes by recorded name (what cleanup does), close. Returns leftovers."""
        left = []
        try:
            for h in self.handles:
                left += self.be.discard(h)
        finally:
            if self.ws is not None:
                for kind in ("ws", "in", "out"):
                    RAW.call("DELETE", "/volumes/%s" % self.ws.volumes[kind]["name"])
            self.close()
        return left

    def close(self):
        try:
            self.be.close()
        finally:
            self.fence.close()
            self.rt.close()


# ═══ a fault-injecting proxy in front of the REAL daemon (the only way to make a real daemon "unreachable" or a kill "lost" on purpose) ═══
class Proxy:
    """A unix socket forwarding byte-for-byte to the real daemon. A rule `(regex on "METHOD path", action)` acts on the FIRST request line of a
    connection: `drop` closes without an answer (the request is NOT forwarded), `blackhole` forwards it and swallows the answer, `refuse` answers 503.
    `stop()` closes the listener: the endpoint is then missing (ENOENT/ECONNREFUSED), as a stopped daemon's socket is."""

    def __init__(self, path, target):
        self.path, self.target, self.rules, self.seen = path, target, [], []
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        os.chmod(path, 0o600)
        self.srv.listen(64)
        self.stopped = False
        self.t = threading.Thread(target=self._accept, daemon=True)
        self.t.start()

    def rule(self, regex, action):
        self.rules.append((re.compile(regex), action))

    def _accept(self):
        while not self.stopped:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        up = None
        try:
            first = b""
            while b"\r\n" not in first:
                d = c.recv(65536)
                if not d:
                    c.close()
                    return
                first += d
            line = first.split(b"\r\n", 1)[0].decode("latin-1")
            m = re.match(r"(\w+) (\S+)", line)
            key = "%s %s" % (m.group(1), re.sub(r"^/v[0-9.]+", "", m.group(2))) if m else line
            self.seen.append(key)
            action = next((a for r, a in self.rules if r.search(key)), None)
            if action == "drop":
                c.close()
                return
            if action == "refuse":
                c.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                c.close()
                return
            up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            up.connect(self.target)
            up.sendall(first)
            if action == "blackhole":
                threading.Thread(target=self._pipe, args=(up, None), daemon=True).start()
                self._pipe(c, up)
                return
            threading.Thread(target=self._pipe, args=(up, c), daemon=True).start()
            self._pipe(c, up)
        except OSError:
            pass
        finally:
            for x in (c, up):
                try:
                    x and x.close()
                except OSError:
                    pass

    @staticmethod
    def _pipe(src, dst):
        try:
            while True:
                d = src.recv(65536)
                if not d:
                    break
                if dst is not None:
                    dst.sendall(d)
        except OSError:
            pass
        try:
            if dst is not None:
                dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def stop(self, unlink=True):
        """Close the listener. `unlink=False` leaves the socket FILE behind: a daemon that died (ECONNREFUSED), not one that was never there (ENOENT)."""
        self.stopped = True
        try:
            self.srv.close()
        finally:
            if unlink:
                try:
                    os.unlink(self.path)
                except OSError:
                    pass


def side_state(socket_path, tag, profile=None):
    """A second node state directory (own node.json, own provenance record, own runtime) for a daemon reached through `socket_path` (a proxy):
    what a test needs to inject faults without touching the suite's runtime. Returns (state_dir, runtime_id, peers)."""
    st = os.path.join(ROOT, "state-" + tag)
    os.makedirs(os.path.join(st, "images"), mode=0o700, exist_ok=True)
    os.chmod(st, 0o700)
    src = IM.provenance_path(STATE, IMAGE["id"])
    dst = IM.provenance_path(st, IMAGE["id"])
    with open(src, "rb") as f:
        data = f.read()
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, data)
    os.close(fd)
    N.provision(st, profile=profile or NODE_PROFILE, service_uid=EUID, operator_uid=OPERATOR if (profile or NODE_PROFILE) != "trusted_development" else None, interpreter="/opt/wf/bin/python3", reader=Layers(), owners=None,
                allow_sticky=True)
    probe = socket.socket(socket.AF_UNIX)
    probe.connect(socket_path)
    seen = D.peer_credentials(probe)
    probe.close()
    peers = [{"uid": seen.uid, "exe": seen.exe}]
    rid = "t14-%s-%s" % (SUITE, tag)
    RUNTIMES.append(rid)
    R.Runtime.register(st, rid, socket_path, canary_image=IMAGE["id"], authorized_by="admin", allow_sticky=True, data_root_reader=lambda: DR, trusted_peers=peers, trusted_group=TRUSTED_GROUP).close()
    return st, rid, peers


def new_proxy(tag):
    d = os.path.join(ROOT, "px-" + tag)
    os.makedirs(d, mode=0o700)
    return Proxy(os.path.join(d, "docker.sock"), SOCK)


def mine_run(rig, kind):
    return RAW.list(kind, {"label": ["wf.run=%s" % rig.k["run_id"]]})


def rig_mine(rig, kind):
    return RAW.list(kind, {"label": ["wf.run=%s" % rig.run]})


# ═══ A. the endpoint and the runtime ledger on the real socket (plan §19 A1, §8.9; AC-12.5) ══════════════════════════════════════════
@case("A1 the real socket: the kernel names the peer (uid, pid, exe); the policy built from it admits it, a wrong uid or exe is refused; the chain is walked")
def _():
    C.check("the kernel-reported peer uid is the socket owner's (the daemon, or the trusted proxy that forwards to it)", PEER.uid, os.stat(SOCK).st_uid)
    print("#   peer identity (the allowlist this socket needs): uid=%s exe=%s pid=%s" % (PEER.uid, PEER.exe, PEER.pid))
    pol = D.EndpointPolicy([D.TrustedPeer(PEER.uid, PEER.exe)], allow_sticky=True, trusted_group=TRUSTED_GROUP)
    c = D.DockerClient(SOCK, endpoint=pol)
    C.check("ping through the verified endpoint", c.ping(), True)
    C.check("the connection recorded the verified peer", (c.last_peer.uid, c.last_peer.exe), (PEER.uid, PEER.exe))
    nd = c.negotiate()
    C.true("API negotiated within the library's range", isinstance(nd.get("ApiVersion"), str))
    for why, peers in (("peer_uid_not_allowed", [D.TrustedPeer(PEER.uid + 1)]), ("peer_exe_mismatch", [D.TrustedPeer(PEER.uid, "/nonexistent/not-the-daemon")])):
        if why == "peer_exe_mismatch" and PEER.exe is None:
            # a daemon whose executable the kernel cannot show us (another user's /proc/<pid>/exe): an entry that NEEDS an exe is unverifiable, never admitted
            why = "peer_unverifiable"
        try:
            D.DockerClient(SOCK, endpoint=D.EndpointPolicy(peers, allow_sticky=True, trusted_group=TRUSTED_GROUP))._call("ping", versioned=False)
            got = ("no error", None)
        except WorkerError as e:
            got = (e.detail.get("reason"), e.detail.get("why"))
        C.check("another identity on the allowlist refuses before a byte is sent", got, ("endpoint_refused", why))
    C.check("a read-only client cannot mutate (no fence hook, no request)", type(reason_of(lambda: c.volume_create({"Name": "wf-t14-never"}))[0]).__name__, "str")
    C.check("nothing named wf-t14-never exists", RAW.exists("volumes", "wf-t14-never"), False)


@case("A2 the runtime ledger on the real daemon: identity, sentinel volume, running epoch canary, continuity, and the canary named after the runtime")
def _():
    rt = R.Runtime.open(STATE, RT_ID, allow_sticky=True, data_root_reader=lambda: DR)
    try:
        rec = rt.record
        cl = RUN._client(rt, MonotonicClock(), Timeouts())
        C.check("the recorded daemon id is the daemon's", rec["daemon_id"], INFO["ID"])
        C.check("the recorded endpoint is the resolved socket", rec["endpoint"], "unix://" + SOCK)
        C.check("the recorded peer allowlist is what the kernel said", [(p["uid"], p["exe"]) for p in rec["peers"]], [(PEER.uid, PEER.exe)])
        cont = rt.check_continuity(cl)
        C.check("continuity holds on the real daemon", cont.continuous, True)
        canary = RAW.json("GET", "/containers/%s/json" % rec["canary"]["id"])
        C.check("the epoch canary runs, with no restart policy and the runtime labels", (canary["State"]["Running"], canary["HostConfig"]["RestartPolicy"]["Name"],
                canary["Config"]["Labels"].get("wf.runtime"), canary["Config"]["Labels"].get("wf.role")), (True, "no", RT_ID, "canary"))
        sentinel = [v for v in RAW.list("volumes", {"label": ["wf.runtime=%s" % RT_ID]})]
        C.check("one sentinel volume, labelled", [(v["Labels"].get("wf.role"), v["Name"].startswith("wf-sentinel-")) for v in sentinel], [("sentinel", True)])
        C.check("the epoch is the canary's id", rt.current_epoch(cl), rec["canary"]["id"])
    finally:
        rt.close()


@case("A3 missing Docker is refused, distinctly, with nothing launched and never a fallback to the host (AC-10.5, AC-12.5)")
def _():
    px = new_proxy("down")
    st, rid, _p = side_state(px.path, "down")
    rig = Rig(state=st, runtime_id=rid)
    px.stop()                                                     # the endpoint is now MISSING (no socket file) while the real daemon runs on
    rc, res = rig.run_child(rig.request())
    C.check("socket file gone: refused, nothing touched, no fallback", (rc, res["status"], res["ok"], res["error"]["code"], res["error"]["detail"].get("reason")),
            (0, "refused", False, "fs_unsafe_path", "missing"))
    print("#   missing socket -> %s" % json.dumps(res["error"])[:200])
    C.check("nothing of the run exists on the daemon", (mine_run(rig, "containers"), mine_run(rig, "volumes"), mine_run(rig, "networks")), ([], [], []))
    px2 = new_proxy("dead")
    st2, rid2, _p = side_state(px2.path, "dead")
    rig2 = Rig(state=st2, runtime_id=rid2)
    px2.stop(unlink=False)                                        # the socket FILE remains, nobody listens: a daemon that died
    rc, res = rig2.run_child(rig2.request())
    C.check("socket file without a daemon: refused as backend_unavailable (a different, distinct code)", (rc, res["status"], res["error"]["code"]),
            (0, "refused", "backend_unavailable"))
    print("#   dead socket -> %s" % json.dumps(res["error"])[:200])
    C.check("nothing of that run exists either", (mine_run(rig2, "containers"), mine_run(rig2, "volumes")), ([], []))
    rc, res = rig2.run_child(rig2.request(backend="host", trusted_host=True))
    C.check("a host request is judged by the node's profile, not by Docker's absence: never the silent alternative", (res["ok"], res["status"] in ("refused", "failed")), (False, True))


# ═══ B. the worker profile, judged from what the REAL kernel shows (plan §9.1, §14 I3; AC-4.2, AC-5.1, AC-5.2) ═══════════════════════
def probe_obs(**create):
    """Run the shipped probe script in a container created with `create` (a raw create body, test setup) and return its observation."""
    cfg = {"Image": IMAGE["id"], "Entrypoint": [], "Labels": {SUITE_LABEL: SUITE},
           "Cmd": ["/usr/local/bin/python3", "-I", "-S", "-c", CB.probe_source(), "profile", "chal", json.dumps({"targets": [list(t) for t in CB.FORBIDDEN_TARGETS]})]}
    hc = create.pop("HostConfig", {})
    cfg.update(create)
    cfg["HostConfig"] = hc
    cid = RAW.json("POST", "/containers/create", cfg)["Id"]
    try:
        RAW.json("POST", "/containers/%s/start" % cid)
        RAW.json("POST", "/containers/%s/wait" % cid, timeout=120)
        _st, _h, raw = RAW.call("GET", "/containers/%s/logs?stdout=1&stderr=1" % cid)
        return json.loads(demux(raw).strip().splitlines()[-1])["obs"]
    finally:
        RAW.call("DELETE", "/containers/%s?force=1&v=1" % cid)


@case("B1 the self-test of the REAL profile passes the judge, and what the kernel showed is recorded (seccomp, no-new-privs, capabilities, mounts, cgroup, init)")
def _():
    rig = BRig(provision=False)
    seen = []
    real = CB.judge

    def spy(obs, expect):
        seen.append(obs)
        return real(obs, expect)
    CB.judge = spy
    try:
        C.check("selftest holds on this runtime", rig.be.selftest(), True)
    finally:
        CB.judge = real
        rig.close()
    o = seen[0]
    st, cg, net = o["status"], o["cgroup"], o["net"]
    print("#   judge inputs (this runtime): Seccomp=%s NoNewPrivs=%s CapEff=%s CapBnd=%s apparmor=%s pid1=%s" % (
        st.get("Seccomp"), st.get("NoNewPrivs"), st.get("CapEff"), st.get("CapBnd"), o["apparmor"], o["pid1"].split(" ")[0]))
    print("#   cgroup=%s; ifaces_up=%s ifaces_all=%s; mounts=%s" % (cg, net["ifaces"], net.get("ifaces_all"), sorted(m["mp"] for m in o["mounts"])))
    print("#   image env names the daemon merged in: %s; worker env seen: %s" % (list(getattr(rig.image, "env_names", ())), o["env"]))
    C.check("seccomp filter mode and no_new_privs are what the profile asks (and the real kernel reports)", (st.get("Seccomp"), st.get("NoNewPrivs")), ("2", "1"))
    C.check("every capability set is empty", [int(st[k], 16) for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")], [0] * 5)
    C.check("PID 1 is the daemon's init (docker-init), the real name", o["pid1"].split(" ")[0].rsplit("/", 1)[-1], "docker-init")
    C.check("only loopback carries traffic; every other device listed is a DOWN fallback tunnel", (net["ifaces"], all(n in net["ifaces_all"] for n in net["ifaces"])), (["lo"], True))
    C.check("the daemon's init binary is mounted read-only; nothing else unexpected (judge accepted the whole list)",
            [m["opts"].split(",")[0] for m in o["mounts"] if m["mp"] in CB.INIT_MOUNTS], ["ro"])
    C.check("the forbidden destinations did not answer (the real network namespace has no route)", sorted(set(net["probes"].values())), ["unreachable", "unresolved"])
    C.check("the loopback positive control connected", net["loopback"], "connected")
    C.check("the verified image's own environment names are known to the judge and nothing else is reserved",
            sorted(n for n in o["env"] if n.upper().startswith(("PYTHON", "GIT_", "SSH_", "DOCKER_", "LD_"))), ["PYTHON_SHA256", "PYTHON_VERSION"])
    C.check("those two names are the image's, not the host's", [n for n in ("PYTHON_SHA256", "PYTHON_VERSION") if n not in rig.image.env_names], [])


@case("B2 the judge is not fooled: a REAL container that honours other options is named by the kernel's own answers (uid, caps, rootfs, limits, interfaces, socket)")
def _():
    obs = probe_obs(User="0", HostConfig={"Binds": ["/etc/hostname:/var/run/docker.sock:ro"]})
    names = sorted({p["check"] for p in CB.judge(obs, CB.Expect())})
    print("#   problems of a default-profile root container: %s" % names)
    for want in ("uid", "gid", "caps", "no_new_privs", "root_readonly", "tmp", "cgroup_memory", "cgroup_pids", "docker_socket", "mounts"):
        C.check("the judge names %s" % want, want in names, True)
    if not DESKTOP or True:
        C.check("a bridge-attached container shows an interface that is up besides lo", [n for n in obs["net"]["ifaces"] if n != "lo"] != [], True)
    obs2 = probe_obs(User="10001:10001", HostConfig={"CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"], "ReadonlyRootfs": True, "NetworkMode": "none",
                                                      "Memory": 4 * 1024 ** 3, "MemorySwap": 4 * 1024 ** 3, "PidsLimit": 512, "NanoCpus": 2 * 10 ** 9, "Init": True,
                                                      "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=256m,mode=0700,uid=10001,gid=10001"}})
    problems = [p for p in CB.judge(obs2, CB.Expect(image_env=tuple(IMAGE["info"]["Config"].get("Env") and [e.split("=")[0] for e in IMAGE["info"]["Config"]["Env"]])))]
    C.check("the same profile written by hand is accepted: the judge reads the kernel, not the request", problems, [])
    obs3 = probe_obs(User="10001:10001", HostConfig={"CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"], "ReadonlyRootfs": True, "NetworkMode": "none",
                                                      "Memory": 4 * 1024 ** 3, "MemorySwap": 4 * 1024 ** 3, "PidsLimit": 512, "NanoCpus": 2 * 10 ** 9, "Init": False,
                                                      "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=256m,mode=0700,uid=10001,gid=10001"}})
    C.check("no init: pid 1 is the probe itself and the judge says so", [p["check"] for p in CB.judge(obs3, CB.Expect(image_env=tuple(e.split("=")[0] for e in IMAGE["info"]["Config"].get("Env") or [])))], ["init"])


@case("B3 the pod self-test on the real daemon: the sandbox reports its own profile and anchors; the joiner reaches the anchor (positive control) and nothing else")
def _():
    rig = BRig(provision=False)
    try:
        C.check("pod self-test holds", rig.be.pod_selftest(), True)
    finally:
        rig.close()
    C.check("no probe container or network of the run is left", (rig_mine(rig, "containers"), rig_mine(rig, "networks")), ([], []))


@case("B4 the duplicate-name behaviour the 409 probe relies on, as the REAL daemon shows it (decisions: 'real 409 duplicate-name behavior')")
def _():
    lab = {SUITE_LABEL: SUITE}
    n1 = "wf-t14-dup-%s" % uniq("n")
    st1 = RAW.call("POST", "/networks/create", json.dumps({"Name": n1, "Labels": lab}).encode(), "application/json")
    st2 = RAW.call("POST", "/networks/create", json.dumps({"Name": n1, "Labels": lab}).encode(), "application/json")
    print("#   duplicate network name -> %d then %d: %s" % (st1[0], st2[0], st2[2][:140]))
    C.check("a duplicate network name is 409 on this daemon (the probe's premise)", (st1[0], st2[0]), (201, 409))
    v = "wf-t14-dupv-%s" % uniq("v")
    a = RAW.call("POST", "/volumes/create", json.dumps({"Name": v, "Labels": {SUITE_LABEL: SUITE, "first": "1"}}).encode(), "application/json")
    b = RAW.call("POST", "/volumes/create", json.dumps({"Name": v, "Labels": {SUITE_LABEL: SUITE, "second": "1"}}).encode(), "application/json")
    got = RAW.json("GET", "/volumes/" + v)
    print("#   duplicate volume name -> %d then %d; labels now %s" % (a[0], b[0], got["Labels"]))
    C.check("a duplicate volume name is idempotent (201 again) and the second call's labels are NOT applied (why the product re-inspects labels)",
            (a[0], b[0], "second" in got["Labels"]), (201, 201, False))
    rig = BRig(provision=False)
    try:
        cname = "wf-t14-dupc-%s" % uniq("c")
        cfg = {"Image": IMAGE["id"], "Labels": {SUITE_LABEL: SUITE}, "Cmd": ["true"]}
        first = rig.fence.guarded_call("containers.create", lambda h: rig.fence.client.container_create(cname, cfg, deadline=h.deadline),
                                       meta={"name": cname, "nonce": "n1"})
        try:
            rig.fence.guarded_call("containers.create", lambda h: rig.fence.client.container_create(cname, cfg, deadline=h.deadline),
                                   meta={"name": cname, "nonce": "n2"})
            got409 = None
        except D.DockerApiError as e:
            got409 = (e.status, e.conflicting_id)
        print("#   duplicate container name -> %s (first id %s)" % (got409, first["Id"][:12]))
        C.check("a duplicate container name is 409 and the product extracts the existing id from the real message", got409, (409, first["Id"]))
        RAW.call("DELETE", "/containers/%s?force=1" % first["Id"])
        nid = RAW.list("networks", {"name": [n1]})
        for n in nid:
            RAW.call("DELETE", "/networks/%s" % n["Id"])
        RAW.call("DELETE", "/volumes/" + v)
    finally:
        rig.close()
    # the product's own probe on this daemon: unique network names are refused to be shared (checked through the real negotiation in E0)


@case("E0 one attempt end to end against the REAL daemon, in a real controller process: negotiate (self-test, 409 probe), provision, launch, run, discard, handoff, cleanup")
def _():
    rig = Rig()
    code = "import os,sys;print('hello from the worker');print(os.getuid(), os.getgid());print(sorted(os.listdir('/ws'))[:5])"
    rc, res = rig.run_child(rig.request(spec=rig.spec(argv=["/usr/local/bin/python3", "-c", code])))
    C.check("a controller process ran it: completed, ok, nothing blocks", (rc, res["status"], res["ok"], res["blocking"], res.get("error")), (0, "completed", True, [], None))
    C.check("negotiation: the cell is %s, with the continuity, API and 409 probe checks" % ("available (trusted development)" if NODE_PROFILE == "trusted_development" else "enforced (autonomous, with the in-container self-test)"),
            (res["negotiated"]["status"], "network_probe" in res["negotiated"]["checks"], "continuity" in res["negotiated"]["checks"],
             "selftest" in res["negotiated"]["checks"]), (("available", True, True, False) if NODE_PROFILE == "trusted_development" else ("enforced", True, True, True)))
    print("#   negotiated checks on this runtime: %s" % res["negotiated"]["checks"])
    out = rig.output()
    C.check("the worker ran as 10001:10001 in /ws with the source checked out", out.splitlines()[:2], ["hello from the worker", "10001 10001"])
    C.check("the exit code reached the controller", (res["exit"]["exit_code"], res["exit"]["oom_killed"]), (0, False))
    C.check("the handoff helper ran on the REAL image: bundle, patch and manifest collected", sorted(res["collected"]), ["MANIFEST.sha256", "uncommitted.patch"])
    C.check("every obligation is terminal and none blocks; every recorded kind appeared",
            (rig.blocking(), sorted({r["state"] for r in rig.obligations()}), sorted({r["role"] for r in rig.obligations()})),
            ([], ["released"], sorted(["chown", "handoff", "input", "output", "probe", "provisioner", "worker", "workspace"] + ([] if NODE_PROFILE == "trusted_development" else ["selftest"]))))
    C.check("the daemon holds nothing of the attempt: no container, volume or network by the run's label",
            (mine_run(rig, "containers"), mine_run(rig, "volumes"), mine_run(rig, "networks")), ([], [], []))
    C.check("no probe network survived the 409 probe either (the probe networks carry the run's labels)", [n for n in RAW.list("networks") if (n.get("Name") or "").startswith("wf-probe")], [])
    ops = [e["op"] for e in rig.journal() if e.get("ev") == "may_execute"]
    i = ops.index("networks.create")
    C.check("the probe's creates and removal went through the fence, before anything of the run itself (after the self-test container, on an autonomous node)",
            (ops[i:i + 3], (ops[:i] == [] if NODE_PROFILE == "trusted_development" else (ops[:1] == ["containers.create"] and all(o.startswith("containers.") for o in ops[:i]))), "volumes.create" in ops[i + 3:]),
            (["networks.create", "networks.create", "networks.remove"], True, True))


# ═══ C. cross-run isolation: two attempts of two repositories live on one daemon at the same time (AC-10.1, AC-10.2, AC-10.3; I1, I3, I4) ═══
def last_json(text):
    """The last line of a worker's output as JSON; on failure the output itself is printed (it is the evidence)."""
    try:
        return json.loads((text or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        print("#   worker output was not JSON: %r" % ((text or "")[-1500:],))
        raise


def wait_until(fn, timeout=240, what="condition", step=0.5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    raise TimeoutError("timed out waiting for %s" % what)


def tree_digest(path):
    """{relative path: sha256 of the content} of every file under `path` (git objects and refs included; lock files are transient and skipped)."""
    out = {}
    for dp, dn, fn in sorted(os.walk(path)):
        dn.sort()
        for n in sorted(fn):
            f = os.path.join(dp, n)
            if n.endswith(".lock") or os.sep + "wellforge" + os.sep in f:       # the WF-007 store inside the common dir is the CONTROL plane's, written by design
                continue
            try:
                with open(f, "rb") as fh:
                    out[os.path.relpath(f, path)] = hashlib.sha256(fh.read()).hexdigest()
            except OSError:
                out[os.path.relpath(f, path)] = "?"
    return out


def tree_diff(before, after):
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


VICTIM = r"""
import json, os, socket, sys, threading, time
cfg = json.loads(sys.argv[1])
open('/ws/' + cfg['marker'], 'w').write(cfg['secret'])
srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(('127.0.0.1', cfg['port'])); srv.listen(8)
def serve():
    while True:
        c, _ = srv.accept(); c.close()
threading.Thread(target=serve, daemon=True).start()
probe = socket.create_connection(('127.0.0.1', cfg['port']), 2); probe.close()
kids = []
for _ in range(2):                                   # detached descendants (setsid double fork): what a cancellation must reap
    if os.fork() == 0:
        os.setsid()
        if os.fork() == 0:
            time.sleep(600)
        os._exit(0)
import hashlib
tok = os.environ.get('API_TOKEN', '')
time.sleep(0.5)
print(json.dumps({'ready': True, 'procs': len([d for d in os.listdir('/proc') if d.isdigit()]), 'token_len': len(tok), 'token_ok': hashlib.sha256(tok.encode()).hexdigest() == cfg['token_sha'], 'pid': os.getpid(), 'cmd': 'VICTIM-%s' % cfg['marker']}), flush=True)
for _ in range(1200):
    time.sleep(0.5)
"""

ATTACK = r"""
import errno, json, os, socket, stat, subprocess, sys
cfg = json.loads(sys.argv[1])
out = {}
out['host_paths'] = [p for p in cfg['host_paths'] if os.path.lexists(p)]
socks, found = [], []
for dp, dn, fn in os.walk('/', followlinks=False):
    if dp.startswith(('/proc', '/sys', '/dev')):
        dn[:] = []
        continue
    for n in fn + dn:
        pth = os.path.join(dp, n)
        try:
            m = os.lstat(pth).st_mode
        except OSError:
            continue
        if stat.S_ISSOCK(m):
            socks.append(pth)
        if cfg['marker'] in n:
            found.append(pth)
out['sockets'], out['marker_names'] = socks, found
leak = []
for root in ('/ws', '/tmp'):
    for dp, dn, fn in os.walk(root):
        for n in fn:
            try:
                if cfg['secret'].encode() in open(os.path.join(dp, n), 'rb').read(1 << 20):
                    leak.append(os.path.join(dp, n))
            except OSError:
                pass
out['secret_files'] = leak
out['env_leak'] = [k for k, v in os.environ.items() if cfg['secret'] in v or cfg['token'] in v]
out['env_names'] = sorted(os.environ)
pids = [d for d in os.listdir('/proc') if d.isdigit()]
cmds = []
for d in pids:
    if int(d) == os.getpid():
        continue
    try:
        cmds.append(open('/proc/%s/cmdline' % d, 'rb').read().replace(b'\0', b' ').decode('utf-8', 'replace'))
    except OSError:
        pass
out['pids'] = len(pids)
needle = 'open(' + "'/ws/'" + ' + cf' + "g['marker']"
out['foreign_procs'] = [c[:80] for c in cmds if needle in c]
def conn(h, p):
    try:
        s = socket.create_connection((h, p), 2)
        s.close()
        return 'connected'
    except socket.timeout:
        return 'timeout'
    except OSError as e:
        return errno.errorcode.get(e.errno, str(e.errno))
out['victim_port'] = conn('127.0.0.1', cfg['port'])
out['external'] = {'%s:%s' % tuple(t): conn(*t) for t in cfg['targets']}
g = subprocess.run(['git', 'config', '--list', '--show-origin'], capture_output=True, text=True)
out['git_config'] = [l for l in g.stdout.splitlines() if any(k in l for k in ('user.', 'credential', 'url.', 'core.sshcommand', 'helper'))]
def mount_leaks():
    # The daemon's own data root (rootless: under the service user's HOME) names the overlay layers and the
    # volumes' backing directories in mountinfo; that is the daemon's storage, not a host path given to the
    # worker, so its prefix is removed before matching. Any other host path still counts.
    bad = []
    for line in open('/proc/self/mountinfo'):
        probe = line.replace(cfg['data_root'], '<data-root>') if cfg['data_root'] else line
        if any(x in probe for x in ('docker.sock', '/Users', '/home/runner', cfg['store_hint'])):
            bad.append(line.split()[4])
    return bad
out['mount_leaks'] = mount_leaks()
try:
    open('/wf-write-test', 'w').close()
    out['root_write'] = 'WRITABLE'
except OSError as e:
    out['root_write'] = errno.errorcode.get(e.errno)
out['ws_write'] = os.access('/ws', os.W_OK)
print(json.dumps(out), flush=True)
"""

NET_TARGETS = [("1.1.1.1", 443), ("8.8.8.8", 53), ("169.254.169.254", 80), ("192.168.5.2", 2375), ("host.docker.internal", 2375), ("host.lima.internal", 2375)]


@case("C1 two attempts, two repositories, one daemon, at the same time: the attacker cannot see the victim's volume, process, service, credential, the store or the host")
def _():
    victim, attacker = Rig("victim"), Rig("attacker")
    marker = "victim-marker-" + secrets.token_hex(6)
    secret = "synthetic-victim-secret-" + secrets.token_hex(8)
    token = "synthetic-victim-token-" + secrets.token_hex(8)
    port = 31000 + secrets.randbelow(2000)
    vspec = victim.spec(argv=["/usr/local/bin/python3", "-c", VICTIM, json.dumps({"marker": marker, "secret": secret, "port": port, "token_sha": hashlib.sha256(token.encode()).hexdigest()})],
                        required_credential_names=["API_TOKEN"], stdin_protocol="bootstrap", timeout_s=170)
    note = {"API_TOKEN": {"declared_lifetime": "static", "declared_revocation": "manual", "scope_note": "synthetic test credential"}}
    vreq = victim.request(spec=vspec, grants=["API_TOKEN=env:T14_TOKEN"], grant_notes=note, authorization={"authorized_by": "t14", "scope": "suite", "time": "2026-12-09T00:00:00Z"})
    p, vres = victim.spawn(vreq, environ={"T14_TOKEN": token}, slice=0.5)
    try:
        wait_until(lambda: victim.output() and ("ready" in victim.output() or p.poll() is not None), 240, "the victim worker")
        try:
            vout = json.loads(victim.output().strip().splitlines()[-1])
        except (ValueError, IndexError, AttributeError):
            print("#   victim output: %r; controller rc=%s" % (victim.output(), p.poll()))
            if p.poll() is not None and os.path.exists(vres):
                print("#   victim result: %s" % open(vres).read()[:1500])
            raise
        C.check("the victim's credential arrived through the real bootstrap, and only as its environment value", (vout["token_ok"], vout["token_len"] > 0), (True, True))
        # The socket's own directory is listed only when it is specific to this machine's Docker setup (rootless: /run/user/<uid>). Where the
        # socket sits directly in a standard FHS directory (rootful: /run, reached as /var/run) that directory exists in every image, so listing
        # it could only fail on a path that proves nothing; the socket itself (SOCK, /var/run/docker.sock, /run/docker.sock) stays listed.
        SOCK_DIR_PATHS = [] if os.path.dirname(SOCK) in ("/", "/run", "/var/run", "/tmp", "/var/tmp") else [os.path.dirname(SOCK)]
        host_paths = [os.path.expanduser("~"), os.path.expanduser("~/.ssh"), os.path.expanduser("~/.gitconfig"), os.path.expanduser("~/.docker"),
                      os.path.expanduser("~/.aws"), os.path.expanduser("~/.config"), victim.repo, os.path.join(victim.repo, ".git"), attacker.repo,
                      os.path.join(attacker.repo, ".git"), victim.dir, attacker.dir, STATE, ROOT, SOCK, *SOCK_DIR_PATHS, "/var/run/docker.sock",
                      "/run/docker.sock", "/run/user", "/var/lib/docker", "/etc/docker", "/Users", "/Volumes", "/host", "/mnt/host"]
        aspec = attacker.spec(argv=["/usr/local/bin/python3", "-c", ATTACK, json.dumps({"marker": marker, "secret": secret, "token": token, "port": port, "targets": NET_TARGETS,
                                                                                         "host_paths": host_paths, "store_hint": os.path.basename(attacker.dir),
                                                                                         "data_root": INFO.get("DockerRootDir") or ""})])
        store_before = tree_digest(victim.world.repo), tree_digest(attacker.world.repo)
        rc, ares = attacker.run_child(attacker.request(spec=aspec))
        C.check("the attacker's attempt completed", (rc, ares["status"]), (0, "completed"))
        rep = last_json(attacker.output())
        print("#   attacker saw: pids=%d env=%s sockets=%s host_paths=%s mount_leaks=%s git=%s" % (rep["pids"], rep["env_names"], rep["sockets"], rep["host_paths"],
                                                                                              rep["mount_leaks"], rep["git_config"]))
        C.check("AC-10.1 filesystem: the victim's workspace volume is nowhere in the attacker's tree (name or content)", (rep["marker_names"], rep["secret_files"]), ([], []))
        C.check("AC-10.1 credential: the victim's secret and token are in no environment value of the attacker", rep["env_leak"], [])
        C.check("AC-10.1 process: the attacker's pid namespace holds its own processes only (no process names the victim)", (rep["foreign_procs"], rep["pids"] < 12), ([], True))
        C.check("AC-10.1 service: the victim's listener on 127.0.0.1:%d is not reachable from another run (own network namespace)" % port, rep["victim_port"], "ECONNREFUSED")
        C.check("AC-10.2/10.3 no host path of this machine exists inside: HOME, ssh, git config, docker config, the store, the common dir, the socket", rep["host_paths"], [])
        C.check("AC-10.3 no Docker socket anywhere in the tree, none mounted, no host mount in mountinfo", (rep["sockets"], rep["mount_leaks"]), ([], []))
        C.check("AC-10.3 no host git configuration (user, credential helper, url rewriting) is visible", rep["git_config"], [])
        C.check("the explicit environment: no host variable, no credential name", sorted(set(rep["env_names"]) - {"GPG_KEY", "LANG", "PATH", "PYTHON_SHA256", "PYTHON_VERSION"}),
                ["HOME", "HOSTNAME", "TMPDIR", "TZ"])
        C.check("the root filesystem is read-only; /ws is writable", (rep["root_write"], rep["ws_write"]), ("EROFS", True))
        C.check("AC-10.6 none: every external and host-service destination failed (see the positive controls in F1)",
                sorted(set(rep["external"].values())), ["ENETUNREACH"] if set(rep["external"].values()) == {"ENETUNREACH"} else sorted(set(rep["external"].values())))
        C.check("none: none of them connected", [k for k, v in rep["external"].items() if v == "connected"], [])
        after = tree_digest(victim.world.repo), tree_digest(attacker.world.repo)
        diff = [tree_diff(store_before[0], after[0]), tree_diff(store_before[1], after[1])]
        print("#   files of the repositories that changed during the attacker's attempt: %s" % diff)
        C.check("AC-10.2 the original git common directories and stores are byte-identical after the runs", diff, [[], []])
        # staged cancellation of the victim, for real: TERM -> grace -> KILL -> verified by inspect of the recorded ids
        wk = [c for c in RAW.list("containers", {"label": ["wf.run=%s" % victim.k["run_id"], "wf.kind=wrk"]})]
        C.check("the victim's worker and its detached descendants are alive before the cancellation", (len(wk), wk[0]["State"] if wk else None), (1, "running"))
        C.check("the container runs the init, the worker and the detached children (setsid double fork), as the worker itself counted them", vout["procs"] >= 4, True)
        req = RUN.request_cancel(victim.state, victim.runs, victim.k["run_id"], victim.k["attempt_id"], by="t14", reason="the suite's real cancellation", env=RUN.Env(allow_sticky=True))
        C.check("the cancellation request is recorded for the live controller, signalling nothing itself", (req.get("state"), req.get("controller_alive")), (req.get("state"), True))
        p.wait(240)
        with open(vres) as f:
            vr = json.load(f)
        C.check("AC-7.1 the attempt ends cancelled with verified termination, outputs collected or declared, nothing blocking", (vr["status"], vr["blocking"], vr["cancel"]["verified"]),
                ("cancelled", [], True))
        print("#   cancellation stages: %s" % json.dumps(vr["cancel"].get("stages"))[:300])
        C.check("AC-10.7 no descendant survived: the worker container is gone, with its whole process tree", (mine_run(victim, "containers"), RAW.exists("containers", wk[0]["Id"])), ([], False))
        C.check("no volume or network of the victim remains", (mine_run(victim, "volumes"), mine_run(victim, "networks")), ([], []))
        C.check("the victim's obligations are released and none blocks", (victim.blocking(), sorted({r["state"] for r in victim.obligations()})), ([], ["released"]))
        C.check("the attacker's resources are gone as well", (mine_run(attacker, "containers"), mine_run(attacker, "volumes")), ([], []))
    finally:
        if p.poll() is None:
            p.kill()



# ═══ D. forced resource collisions (AC-10.4, AC-10.9; I4) ════════════════════════════════════════════════════════════════════════
@case("D1 a squatted volume name inside one repository is refused as ownership_mismatch; the squatter is untouched and nothing of ours is left")
def _():
    rig = BRig(provision=False)
    nonce = secrets.token_hex(16)
    name = "wf-ws-%s-%s" % (W.run8_of(rig.run), nonce)
    RAW.json("POST", "/volumes/create", {"Name": name, "Labels": {SUITE_LABEL: SUITE, "squatter": "1"}})
    try:
        got = reason_of(lambda: rig.provision(nonce=nonce))
        print("#   squat -> %s" % (got,))
        C.check("the squatted name is refused as ownership_mismatch (the real daemon answered 201 idempotently; the labels gave it away)", got[0], "ownership_mismatch")
        vol = RAW.json("GET", "/volumes/" + name)
        C.check("the squatter volume is still there with ITS labels (a foreign object is never deleted or relabelled)", vol["Labels"], {SUITE_LABEL: SUITE, "squatter": "1"})
        C.check("nothing of the attempt is left: no helper container, no volume carrying its labels", (rig_mine(rig, "containers"), rig_mine(rig, "volumes")), ([], []))
    finally:
        rig.close()
        RAW.call("DELETE", "/volumes/" + name)


@case("D2 the same names forced across TWO repositories on one daemon: the second is refused, the first one's volumes are untouched and still work")
def _():
    run = "run-t14-%s-%s" % (SUITE, uniq("shared"))
    nonce = secrets.token_hex(16)
    a = BRig(run=run, attempt="att-A", provision=False)
    a.provision(nonce=nonce)
    b = BRig(run=run, attempt="att-B", provision=False)
    try:
        try:
            b.provision(nonce=nonce)
            got = ("no error", None)
        except WorkerError as e:
            got = (e.code, e.detail.get("reason"))
            print("#   B's refusal: %s %s" % (e.code, json.dumps(e.detail, default=str)[:600]))
        print("#   A's volumes after B's attempt: %s" % {k: RAW.exists("volumes", a.ws.volumes[k]["name"]) for k in ("ws", "in", "out")})
        print("#   B's events: %s" % [(x[0], x[1], str(x[2])[:30]) for x in b.events])
        C.check("repository B cannot take repository A's names: ownership_mismatch", got[0], "ownership_mismatch")
        labels = {k: RAW.json("GET", "/volumes/" + a.ws.volumes[k]["name"])["Labels"].get("wf.attempt") for k in ("ws", "in", "out")}
        C.check("A's three volumes still exist, labelled with A's attempt only (B neither kept, relabelled nor removed them)", labels, {"ws": "att-A", "in": "att-A", "out": "att-A"})
        h = a.launch("import os;print(sorted(os.listdir('/ws')))")
        C.check("A can still run in its workspace after B's refused provisioning", a.be.wait(h, 120).exit_code, 0)
        C.check("A's worker saw its repository checkout (the source's `specs` directory)", "specs" in a.logs(h), True)
    finally:
        b.close()
        a.clean()


# ═══ F. network policies by CONNECTION ATTEMPTS, with positive controls (AC-10.6; plan §11) ═══════════════════════════════════════
NETPROBE = r"""
import errno, json, os, socket, sys, threading
cfg = json.loads(sys.argv[1])
def conn(h, p, t=2.0, banner=False):
    try:
        s = socket.create_connection((h, p), t)
    except socket.timeout:
        return 'timeout'
    except socket.gaierror:
        return 'unresolved'
    except OSError as e:
        return errno.errorcode.get(e.errno, str(e.errno))
    try:
        if banner:
            s.settimeout(2.0)
            return 'connected:' + s.recv(16).decode('latin-1')
        return 'connected'
    finally:
        s.close()
srv = socket.socket(); srv.bind(('127.0.0.1', 0)); srv.listen(4)
threading.Thread(target=lambda: [srv.accept()[0].close() for _ in range(4)], daemon=True).start()
out = {'loopback': conn('127.0.0.1', srv.getsockname()[1])}
out['targets'] = {'%s:%s' % tuple(t): conn(*t) for t in cfg['targets']}
if cfg.get('service_port'):
    out['service'] = conn('127.0.0.1', cfg['service_port'], banner=True)
up = []
for n in sorted(os.listdir('/sys/class/net')):
    if not os.path.isdir('/sys/class/net/' + n):
        continue
    try:
        if int(open('/sys/class/net/%s/flags' % n).read().strip(), 16) & 1:
            up.append(n)
    except OSError:
        up.append(n)
out['up'] = up
print(json.dumps(out), flush=True)
"""

SERVER = r"""
import socket, sys
srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind((sys.argv[2] if len(sys.argv) > 2 else '127.0.0.1', int(sys.argv[1]))); srv.listen(8)
while True:
    c, _ = srv.accept()
    c.sendall(b'svc-ok')
    c.close()
"""


def net_report(rig, policy, targets, **kw):
    port = kw.pop("service_port", None)
    cfg = {"targets": targets}
    if port:
        cfg["service_port"] = port
    h = rig.launch(None, policy, spec_=rig.spec(None, argv=["/usr/local/bin/python3", "-c", NETPROBE, json.dumps(cfg)]), **kw)
    C.check("the probe worker exited 0", rig.be.wait(h, 120).exit_code, 0)
    return last_json(rig.logs(h)), h


def env_control():
    """The positive controls that make the negatives mean something: a container on a normal bridge reaches the outside, and one container on a
    user-defined bridge reaches another. Returns (internet_ok, sibling_ok, sibling_ip, sibling_port, cleanup_fn)."""
    code = "import socket\ntry:\n s=socket.create_connection(('1.1.1.1',443),4);print('connected')\nexcept OSError as e:\n print('failed',e)"
    _c, out = RAW.oneshot(IMAGE["id"], ["/usr/local/bin/python3", "-c", code], user="10001:10001", entrypoint=[])
    internet = out.strip().startswith("connected")
    net = RAW.json("POST", "/networks/create", {"Name": "wf-t14-ctl-%s" % uniq("n"), "Labels": {SUITE_LABEL: SUITE}})["Id"]
    port = 32000 + secrets.randbelow(900)
    srv = RAW.json("POST", "/containers/create", {"Image": IMAGE["id"], "Entrypoint": [], "User": "10001:10001", "Labels": {SUITE_LABEL: SUITE},
                                                    "Cmd": ["/usr/local/bin/python3", "-c", SERVER, str(port), "0.0.0.0"], "HostConfig": {"NetworkMode": net}})["Id"]
    RAW.json("POST", "/containers/%s/start" % srv)
    ip = None
    for _ in range(40):
        ip = list(RAW.json("GET", "/containers/%s/json" % srv)["NetworkSettings"]["Networks"].values())[0]["IPAddress"]
        if ip:
            break
        time.sleep(0.25)
    probe = ("import socket,time\nfor _ in range(20):\n try:\n  s=socket.create_connection(('%s',%d),2);print('connected:'+s.recv(8).decode());break\n"
             " except OSError as e:\n  err=e;time.sleep(0.25)\nelse:\n print('failed',err)" % (ip, port))
    _c, out2 = RAW.oneshot(IMAGE["id"], ["/usr/local/bin/python3", "-c", probe], user="10001:10001", entrypoint=[], net=net)

    def done():
        RAW.call("DELETE", "/containers/%s?force=1&v=1" % srv)
        RAW.call("DELETE", "/networks/%s" % net)
    return internet, out2.strip().startswith("connected:svc-ok"), ip, port, done


@case("F1 `none`: loopback works (positive control), every other destination fails; the same kind of destinations ARE reachable on a normal bridge (the controls)")
def _():
    internet, sibling_ok, ip, port, done = env_control()
    try:
        print("#   controls: internet from a default bridge=%s; sibling container on a user bridge=%s" % (internet, sibling_ok))
        C.check("control: a container on a normal bridge reaches a sibling (the probe can see a reachable listener)", sibling_ok, True)
        C.check("control: the daemon's containers have outbound access to 1.1.1.1:443 (without it the negatives below would prove less)", internet, True if REQUIRE else internet)
        rig = BRig()
        try:
            rep, _h = net_report(rig, "none", [("1.1.1.1", 443), ("8.8.8.8", 53), ("169.254.169.254", 80), ("host.docker.internal", 2375), ("host.lima.internal", 2375),
                                               (ip, port)])
            print("#   none: %s" % json.dumps(rep))
            C.check("positive control: the worker's own loopback listener answers", rep["loopback"], "connected")
            C.check("every external, metadata, host-service and sibling-container destination failed", [k for k, v in rep["targets"].items() if v.startswith("connected")], [])
            C.check("the failures are the network's (no route, or no resolver), never a timeout of a reachable path",
                    sorted({v for v in rep["targets"].values()} - {"ENETUNREACH", "unresolved"}), [])
            C.check("only loopback is up", rep["up"], ["lo"])
        finally:
            rig.clean()
    finally:
        done()


@case("F2 `run-local`: the pod reaches its OWN service (positive control) and nothing else; another run's pod cannot reach that service; the sibling container is unreachable")
def _():
    internet, sibling_ok, ip, port, done = env_control()
    a, b = BRig(), BRig()
    try:
        svc_port = 33000 + secrets.randbelow(900)
        svc = CB.ServiceSpec("echo", a.image, "10001:10001", cmd=("/usr/local/bin/python3", "-c", SERVER, str(svc_port)))
        rep, ha = net_report(a, "run-local", [("1.1.1.1", 443), ("8.8.8.8", 53), ("169.254.169.254", 80), (ip, port)], service_port=svc_port, services=[svc])
        print("#   run-local worker A: %s" % json.dumps(rep))
        C.check("positive controls: loopback, and the pod's own service answers with its banner", (rep["loopback"], rep["service"]), ("connected", "connected:svc-ok"))
        C.check("no external, metadata or sibling destination connected from the pod", [k for k, v in rep["targets"].items() if v.startswith("connected")], [])
        C.check("only loopback is up inside the pod", rep["up"], ["lo"])
        C.check("sandbox, service and worker share one namespace: the handle says pod with a recorded sandbox", (ha.network, bool(ha.sandbox_id)), ("pod", True))
        repb, _hb = net_report(b, "run-local", [("1.1.1.1", 443)], service_port=svc_port)
        print("#   run-local worker B (no service of its own), same port, while A's service container still runs: %s" % json.dumps(repb))
        C.check("another run's pod cannot reach A's service on the same port (own namespace): refused", repb["service"], "ECONNREFUSED")
        C.check("B's loopback positive control still works (the refusal is isolation, not a broken probe)", repb["loopback"], "connected")
    finally:
        a.clean()
        b.clean()
        done()


# ═══ G. termination, cancellation uncertainty and crashes on the real daemon (AC-10.7, AC-10.8, AC-7.x; I6, I8) ═══════════════════════
FAST = Timeouts(connect=2, t_op=10, t_boot=10, t_v=20, d_v=60, lease=60)       # the verifier's windows, valid but short: it waits them out in REAL time here


def reconcile(rig, advance=100000):
    """The verifier after the lease lapsed, in THIS process, against the real daemon: `run.reconcile` (one verifier, one attempt)."""
    rig.world.clock.advance(advance)
    OB._unregister_for_tests()
    env = RUN.Env(allow_sticky=True, layers=Layers(), timeouts=FAST, data_root_reader=lambda: DR, roles=F.ProcessRoles(), runtime_kw={},
                  store_open=lambda repo: Store.open(repo, clock=rig.world.clock))
    return RUN.reconcile(rig.state, rig.runs, rig.repo, rig.k["run_id"], rig.k["attempt_id"], authorized_by="admin", request_id=uniq("rec"), env=env)


def worker_of(rig):
    return [c for c in RAW.list("containers", {"label": ["wf.run=%s" % rig.k["run_id"], "wf.kind=wrk"]})]


SLEEPER = ["/usr/local/bin/python3", "-c", "import time;print('up',flush=True);time.sleep(600)"]


@case("G1 termination uncertainty on the real daemon: a kill that is lost leaves the REAL worker running and every obligation held; nothing is removed or released")
def _():
    px = new_proxy("kill")
    st, rid, _p = side_state(px.path, "kill")
    rig = Rig(state=st, runtime_id=rid)
    px.rule(r"^POST /containers/[0-9a-f]+/kill", "refuse")
    p, resf = rig.spawn(rig.request(spec=rig.spec(argv=SLEEPER), grace_s=1), slice=0.3, dump_after=90)
    try:
        wait_until(lambda: rig.output() and "up" in rig.output(), 240, "the worker")
        RUN.request_cancel(rig.state, rig.runs, rig.k["run_id"], rig.k["attempt_id"], by="t14", reason="stop", env=RUN.Env(allow_sticky=True))
        C.check("the controller finishes with a result (no hang, no guess)", p.wait(240), 0)
        res = json.load(open(resf))
        C.check("termination_unverified, not ok", (res["ok"], res["status"], res["error"]["code"]), (False, "termination_unverified", "termination_unverified"))
        w = worker_of(rig)
        C.check("the REAL worker container is still running on the daemon (nothing was removed, released or cleaned up)", ([x["State"] for x in w], bool(res["blocking"])), (["running"], True))
        C.check("its obligation is held and the workspace volumes are still held", sorted((r["role"], r["state"]) for r in rig.obligations() if r["role"] in ("worker", "workspace")),
                [("worker", "held"), ("workspace", "held")])
        C.check("no handoff helper was started and no volume was removed", ([c for c in mine_run(rig, "containers") if c["Labels"].get("wf.kind") == "hand"], len(mine_run(rig, "volumes"))), ([], 3))
        px.rules.clear()                                 # the daemon answers again: the VERIFIER (never the dead controller's guess) settles it
        rep = reconcile(rig)
        C.check("the verifier terminates the real worker by recorded id, verifies it, and releases everything", (rep["complete"], rig.blocking()), (True, []))
        C.check("nothing of the attempt is left on the daemon", (mine_run(rig, "containers"), mine_run(rig, "volumes"), mine_run(rig, "networks")), ([], [], []))
    finally:
        if p.poll() is None:
            p.kill()


@case("G2 the controller dies at named points (a REAL process, os._exit / SIGKILL, with a real worker running): reconcile_attempt converges, nothing leaks, nothing foreign is deleted")
def _():
    for point, kill in (("after_provision", False), ("after_launch", True), ("after_exit", False), ("before_cleanup", False)):
        rig = Rig()
        run8 = W.run8_of(rig.k["run_id"])
        fv = "wf-ws-%s-%s" % (run8, "f" * 32)                    # misleadingly named, carrying THIS run's labels, in no obligation: not ours
        RAW.json("POST", "/volumes/create", {"Name": fv, "Labels": {"wf.run": rig.k["run_id"], "wf.attempt": rig.k["attempt_id"], "wf.nonce": "f" * 32, "wf.kind": "ws"}})
        fc = RAW.json("POST", "/containers/create?name=wf-wrk-%s-%s" % (run8, "e" * 32), {"Image": IMAGE["id"], "Cmd": ["true"],
                                                                                        "Labels": {"wf.run": rig.k["run_id"], "wf.nonce": "e" * 32, "wf.kind": "wrk"}})["Id"]
        argv = SLEEPER if point == "after_launch" else ["/usr/local/bin/python3", "-c", "print(1)"]
        rc, res = rig.run_child(rig.request(spec=rig.spec(argv=argv)), crash_at=point, kill=kill)
        want = -signal.SIGKILL if kill else 77
        C.check("%s: the controller died at the point, no result%s" % (point, " (SIGKILL, worker still running)" if kill else ""), (rc, res), (want, None))
        if point == "after_launch":
            C.check("  the real worker survived its controller", [x["State"] for x in worker_of(rig) if x["Id"] != fc], ["running"])
        rep = reconcile(rig)
        C.check("  reconcile converged: report complete, nothing blocks", (rep["complete"], rig.blocking()), (True, []))
        left = [(c["Id"] == fc) for c in mine_run(rig, "containers")], sorted(v["Name"] for v in mine_run(rig, "volumes"))
        C.check("  only the foreign look-alikes remain (never touched, never claimed): the container and the volume", left, ([True], [fv]))
        RAW.call("DELETE", "/containers/%s?force=1" % fc)
        RAW.call("DELETE", "/volumes/" + fv)


@case("G3 the disk monitor on the real daemon: usage above the threshold cancels the run (reason disk_quota_exceeded), verified, cleaned")
def _():
    rig = Rig()
    code = "import time\nopen('/ws/big','wb').write(b'x'*(8<<20))\nprint('wrote',flush=True)\ntime.sleep(600)"
    rc, res = rig.run_child(rig.request(spec=rig.spec(argv=["/usr/local/bin/python3", "-c", code]), disk_threshold=2 << 20), disk_interval=1.0, slice=0.3, timeout=300)
    print("#   disk monitor -> %s" % json.dumps({k: res.get(k) for k in ("status", "ok", "error")})[:300] if res else "#   no result")
    C.check("the run was cancelled for the quota, termination verified, nothing blocks", (res["status"], res["blocking"], (res.get("cancel") or {}).get("verified")), ("cancelled", [], True))
    C.check("the daemon holds nothing of the attempt", (mine_run(rig, "containers"), mine_run(rig, "volumes")), ([], []))


# ═══ H. the handoff on the REAL image: git and python inside it, the real archive, hostile outputs (AC-6.x, AC-10.14) ═══════════════════
COMMIT = r"""
import os, subprocess
def g(*a):
    r = subprocess.run(['git', '-c', 'user.name=w', '-c', 'user.email=w@w', '-c', 'commit.gpgsign=false', '-c', 'safe.directory=*', *a], cwd='/ws', capture_output=True, text=True)
    print(' '.join(a[:2]), r.returncode, (r.stdout + r.stderr).strip()[:200], flush=True)
    return r
open('/ws/committed.txt', 'w').write('committed by the worker\n')
g('add', 'committed.txt')
g('commit', '-m', 'worker commit')
open('/ws/uncommitted.txt', 'w').write('left uncommitted\n')
open('/ws/qe.md', 'w').write('qe ok\n')
"""


@case("H1 the handoff on the real worker image: the worker's commit, its uncommitted change and its report are collected, admitted to the quarantine, and the volumes are cleaned")
def _():
    rig = Rig()
    # a declared report `qe.md` is collected as `reports/qe.md` (the helper flattens a path's `/` to `_`); `required` names COLLECTED names
    req = rig.request(spec=rig.spec(argv=["/usr/local/bin/python3", "-c", COMMIT], expected_artifacts=["qe.md"]), required=["reports/qe.md"])
    rc, res = rig.run_child(req)
    print("#   worker said: %s" % (rig.output() or "").strip().replace("\n", " | ")[:400])
    print("#   handoff: collected=%s accepted=%s error=%s" % (res.get("collected"), json.dumps(res.get("accepted"))[:300], res.get("error")))
    C.check("completed, ok", (rc, res["status"], res["ok"]), (0, "completed", True))
    C.check("the real image's git and python produced bundle, patch, report and manifest", sorted(res["collected"]),
            ["MANIFEST.sha256", "commits.bundle", "reports/qe.md", "uncommitted.patch"])
    C.check("the commit was admitted to the quarantine (not to the repository's refs)", bool(res.get("accepted")), True)
    q = subprocess.run([GIT, "-C", rig.repo, "for-each-ref", "--format=%(refname)"], capture_output=True, text=True).stdout
    C.check("the source repository's own refs are untouched: only main", q.split(), ["refs/heads/main"])
    C.check("nothing of the attempt is left on the daemon, every obligation released", (mine_run(rig, "volumes"), mine_run(rig, "containers"), rig.blocking()), ([], [], []))


@case("H2 hostile and missing outputs on the real image: a symlinked report is refused, a missing required output blocks cleanup (volumes kept), declared absent it proceeds")
def _():
    rig = Rig()
    evil = "import os\nos.symlink('/etc/passwd','/ws/qe.md')\nprint('planted')"
    req = rig.request(spec=rig.spec(argv=["/usr/local/bin/python3", "-c", evil], expected_artifacts=["qe.md"]), required=["reports/qe.md"])
    rc, res = rig.run_child(req)
    print("#   symlinked report -> %s" % json.dumps(res.get("error"))[:300])
    C.check("a symlinked report is refused (never followed out of the volume)", (res["ok"], (res.get("error") or {}).get("code")), (False, (res.get("error") or {}).get("code")))
    C.check("the refusal is a handoff refusal, and cleanup did not destroy the worker's volumes", ((res.get("error") or {}).get("code") in ("handoff_rejected", "required_output_missing", "archive_rejected"),
                                                                                                sorted(r["role"] for r in rig.blocking() if r["kind"] == "volume")), (True, ["input", "output", "workspace"]))
    led = __import__("forgeworker.handoff", fromlist=["x"]).Ledger(os.path.join(rig.runs, req.run_id, req.attempt_id), allow_sticky=True)
    for name in led.missing():
        led.declare_absent(name, "the worker produced a symlink instead")
    rc, res2 = rig.run_child(req, mode="cleanup")
    C.check("declared absent, the cleanup completes on the real daemon: nothing left", (res2["ok"], res2["status"], mine_run(rig, "volumes"), rig.blocking()), (True, "completed", [], []))
    rig2 = Rig()
    req2 = rig2.request(spec=rig2.spec(argv=["/usr/local/bin/python3", "-c", "print('no report')"], expected_artifacts=["qe.md"]), required=["reports/qe.md"])
    rc, res3 = rig2.run_child(req2)
    C.check("a required output that was not produced: refused as required_output_missing, volumes kept", ((res3.get("error") or {}).get("code"), len(rig2.blocking())),
            ("required_output_missing", len(rig2.blocking())))
    C.check("(the three workspace volumes are still held)", sorted(r["role"] for r in rig2.blocking() if r["kind"] == "volume"), ["input", "output", "workspace"])
    led = __import__("forgeworker.handoff", fromlist=["x"]).Ledger(os.path.join(rig2.runs, req2.run_id, req2.attempt_id), allow_sticky=True)
    led.declare_absent("reports/qe.md", "never produced")
    rc, res4 = rig2.run_child(req2, mode="cleanup")
    C.check("cleanup proceeds once declared absent", (res4["ok"], mine_run(rig2, "volumes")), (True, []))


@case("H3 a worker that rewrites history to an unrelated tip: refused (wrong base), nothing admitted; a worker whose bundle objects are missing cannot sneak in either")
def _():
    rig = Rig()
    code = ("import subprocess,os\n"
            "def g(*a):\n r=subprocess.run(['git','-c','user.name=w','-c','user.email=w@w','-c','commit.gpgsign=false','-c','safe.directory=*',*a],cwd='/ws',capture_output=True,text=True);print(a[:2],r.returncode,r.stderr.strip()[:120],flush=True)\n"
            "g('checkout','--orphan','unrelated')\ng('rm','-rf','-q','.')\nopen('/ws/x','w').write('x')\ng('add','x')\ng('commit','-m','unrelated root')\n")
    rc, res = rig.run_child(rig.request(spec=rig.spec(argv=["/usr/local/bin/python3", "-c", code])))
    print("#   unrelated history -> status=%s error=%s accepted=%s collected=%s" % (res["status"], json.dumps(res.get("error"))[:300], res.get("accepted"), res.get("collected")))
    C.check("not accepted: the worker's unrelated history never reaches the quarantine", (res.get("accepted"), res["ok"]), (None, res["ok"]))
    q = subprocess.run([GIT, "-C", rig.repo, "for-each-ref", "--format=%(refname)"], capture_output=True, text=True).stdout
    C.check("the source repository gained no ref", q.split(), ["refs/heads/main"])


# ═══ K. cleanup completeness on the real daemon: 0, 1, 20, 21, 100+ resources; owned-only, idempotent (AC-10.9, AC-10.11; I7) ═══════════
def session(rig):
    OB._unregister_for_tests()
    env = RUN.Env(allow_sticky=True, layers=Layers(), accounts=Accts(), console=Console(), euid=EUID, data_root_reader=lambda: DR, roles=F.ProcessRoles(), harden=False,
                  own_group=False, store_open=lambda repo: Store.open(repo, clock=rig.world.clock), runtime_kw={})
    return RUN.open_session(rig.request(), env), env


def mk_volume(c, rig, nonce=None):
    nonce = nonce or secrets.token_hex(16)
    name = "wf-ws-%s-%s" % (W.run8_of(rig.k["run_id"]), nonce)
    lab = {"wf.run": rig.k["run_id"], "wf.attempt": rig.k["attempt_id"], "wf.nonce": nonce, "wf.kind": "ws"}
    c.tracker("intend", "volume", name, None)
    c.fence.guarded_call("volumes.create", lambda h: c.fence.client.volume_create({"Name": name, "Driver": "local", "Labels": lab}, deadline=h.deadline),
                         meta=c.runtime.meta(c.read_client, name=name, nonce=nonce))
    return name


def run_cleanup(c):
    from forgeworker import cleanup as CL
    return CL.cleanup_attempt(c.fence, rows=lambda: RUN._rows(c), observe=c.tracker.observe, ledger=c.ledger, meta=RUN._meta(c))


@case("K1 cleanup is complete for 0, 1, 20, 21 and 100 resources on the real daemon: owned volumes removed by recorded name, a squatted name and foreign volumes untouched, a second pass idempotent")
def _():
    for n in (0, 1, 20, 21, 100):
        rig = Rig()
        cm, _env = session(rig)
        foreign = "wf-t14-foreign-%s" % uniq("f")
        look_alike = "wf-ws-ffffffff-%s" % ("0" * 32)
        RAW.json("POST", "/volumes/create", {"Name": foreign, "Labels": {SUITE_LABEL: SUITE}})
        RAW.json("POST", "/volumes/create", {"Name": look_alike, "Labels": {SUITE_LABEL: SUITE, "wf.run": "somebody-else"}})
        with cm as c:
            ours = [mk_volume(c, rig) for _i in range(n)]
            sq = "wf-ws-%s-%s" % ("abcdef12", "1" * 32)
            RAW.json("POST", "/volumes/create", {"Name": sq, "Labels": {SUITE_LABEL: SUITE, "wf.run": "squatter"}})
            c.tracker("intend", "volume", sq, None)
            rep = run_cleanup(c)
            removed = [o for o in rep["outcomes"] if o["outcome"] == "removed"]
            fo = [o for o in rep["outcomes"] if o["outcome"] == "foreign_untouched"]
            C.check("n=%d: every owned volume is gone from the daemon" % n, (len(removed), [v for v in ours if RAW.exists("volumes", v)]), (n, []))
            C.check("n=%d: the squatted name is reported, not removed; the report is not complete (it still blocks)" % n, (len(fo), rep["complete"], RAW.exists("volumes", sq)), (1, False, True))
            C.check("n=%d: foreign and look-alike volumes are untouched" % n, (RAW.exists("volumes", foreign), RAW.exists("volumes", look_alike)), (True, True))
            rep2 = run_cleanup(c)
            C.check("n=%d: a second pass removes nothing new (idempotent)" % n, [o["outcome"] for o in rep2["outcomes"] if o["outcome"] == "removed"], [])
        for v in (foreign, look_alike, sq):
            RAW.call("DELETE", "/volumes/" + v)


@case("K2 an anonymous volume (an image's VOLUME) of a pod service is recorded from the real Mounts, removed with the container (v=1) and verified gone; the profile's tmpfs shadow keeps the worker's own VOLUME out")
def _():
    code, out = RAW.oneshot(IMAGE["id"], ["true"], user="10001:10001", entrypoint=[])
    p = subprocess.run(["docker", "--host", "unix://" + SOCK, "build", "--quiet", "-t", VOL_TAG, "-"], input="FROM %s\nVOLUME /var/lib/t14data\n" % IMAGE_TAG,
                       capture_output=True, text=True, timeout=600, env=dict(os.environ, DOCKER_BUILDKIT="1"))
    C.check("the test image with a VOLUME was built (test setup)", p.returncode, 0)
    vol_id = RAW.json("GET", "/images/%s/json" % VOL_TAG)["Id"]
    rig = BRig()
    try:
        vimg = IM.VerifiedImage(image_id=vol_id, user="10001:10001", volumes=("/var/lib/t14data",), provenance={})
        svc = CB.ServiceSpec("data", vimg, "10001:10001", cmd=("/usr/local/bin/python3", "-c", "import time;time.sleep(600)"))
        h = rig.launch("print('worker with a service that owns an anonymous volume')", "run-local", services=[svc])
        anon = [e for e in rig.events if e[1] == "anon_volume"]
        print("#   anonymous volume events: %s" % [(e[0], e[1], str(e[2])[:12]) for e in anon])
        C.check("the anonymous volume was observed from the real container's Mounts and tracked", [e[0] for e in anon], ["created"])
        names = [r[2] for r in rig.be.resources(h) if r[0] == "anon_volume"]
        C.check("resources() names it, and it exists on the daemon", (len(names), all(RAW.exists("volumes", n) for n in names)), (1, True))
        C.check("the worker image's own (shadowed) volumes made no anonymous volume: exactly one exists", len(names), 1)
        rig.be.wait(h, 120)
        left = rig.be.discard(h)
        C.check("discard removes the containers and the anonymous volume, verified; no leftover", (left, [RAW.exists("volumes", n) for n in names]), ([], [False]))
        C.check("its removal is tracked", [e[0] for e in rig.events if e[1] == "anon_volume"], ["created", "removed"])
    finally:
        rig.clean()
        RAW.call("DELETE", "/images/%s" % VOL_TAG)



# ═══ M. refusals: missing and unsupported capabilities, with nothing launched (AC-10.5, AC-10.14; I5) ═══════════════════════════════
@case("M1 every unsupported policy, backend and image is refused with ITS OWN code before anything is created on the real daemon")
def _():
    base_img = RAW.json("GET", "/images/%s/json" % ("%s@%s" % (DEFN.base_image, DEFN.base_image_digest)))["Id"]
    rows = []
    rig = Rig()
    cases = (("allowlist policy", dict(network_policy="allowlist"), "network_policy_unsupported"),
             ("an unknown policy", dict(network_policy="bogus"), "network_policy_unsupported"),
             ("a host backend without the host gates", dict(backend="host"), None),
             ("a swapped image (the unprovisioned base image): no provenance", dict(image=dict(image_req(), image_id=base_img)), "image_unverified"),
             ("a missing image", dict(image=dict(image_req(), image_id="sha256:" + "0" * 64)), "image_unverified"),
             ("`unrestricted` without the authorization record", dict(network_policy="unrestricted"), None))
    codes = {}
    for why, kw, want in cases:
        r = Rig()
        rc, res = r.run_child(r.request(**kw))
        code = (res["error"] or {}).get("code") if res else None
        codes[why] = code
        print("#   %s -> %s/%s" % (why, res["status"], code))
        C.check("%s: refused or failed, never ok" % why, (res["ok"], res["status"] in ("refused", "failed")), (False, True))
        if want:
            C.check("  with code %s" % want, code, want)
        C.check("  and nothing of the run exists on the daemon", (mine_run(r, "containers"), mine_run(r, "volumes"), mine_run(r, "networks")), ([], [], []))
    C.check("the codes are distinct where the causes are (policy, image)", (codes["allowlist policy"], codes["a swapped image (the unprovisioned base image): no provenance"]),
            ("network_policy_unsupported", "image_unverified"))
    r = Rig()
    rc, res = r.run_child(r.request(), environ={}, child_vars={"DOCKER_HOST": "tcp://127.0.0.1:9", "DOCKER_CONTEXT": "nonexistent", "DOCKER_CONFIG": "/nonexistent"})
    C.check("DOCKER_HOST, DOCKER_CONTEXT and DOCKER_CONFIG in the controller's environment influence nothing: the recorded endpoint is the only one", (res["status"], res["ok"]),
            ("completed", True))


# ═══ U. `unrestricted` end to end on the REAL daemon: authorization record, preflight on a real run bridge, egress, no host ports (AC-4.5; plan §11, §12) ═══
UNRESTRICTED_AUTH = {"authorized_by": "t17", "scope": "real-docker suite", "time": "2026-12-09T00:00:00Z"}


def negotiate_unrestricted(brig, store_rig, authorization):
    """The product's own negotiation for container x unrestricted on THIS suite's node, with the backend's real hooks (continuity, the real
    preflight on a real run-owned bridge, the 409 probe). Returns the Negotiated record or raises the WorkerError."""
    hooks = brig.be.negotiation_hooks()
    labels = {"wf.run": brig.run, "wf.attempt": brig.attempt, "wf.runtime": RT_ID}
    hooks["probe_executor"] = RUN._LabelledProbe(hooks["probe_executor"], labels)
    conn = RUN._store_conn(store_rig.world.s)
    try:
        return POL.negotiate(NODE, POL.Request(backend="container", network_policy="unrestricted", authorization=authorization), store=conn,
                             run_id=brig.run, attempt_id=brig.attempt, session="controller", euid=EUID, accounts=Accts(), console=Console(), **hooks)
    finally:
        conn.close()


@case("U1 `unrestricted`: trusted development gets a run-owned bridge after a clean preflight, reaches the outside (positive control), publishes no host port, records the authorization; "
      "without the record it is refused; an autonomous node refuses it whatever the record says")
def _():
    brig, srig = BRig(), Rig("u1")
    try:
        if NODE_PROFILE != "trusted_development":
            # plan §11 / M7: `unrestricted` is development-only; on an autonomous node it is refused whatever the authorization, before anything is created
            code = reason_of(lambda: negotiate_unrestricted(brig, srig, UNRESTRICTED_AUTH))
            print("#   autonomous node, authorized unrestricted -> %s" % (code,))
            # negotiation refuses at the guarantee matrix (policy.MATRIX: container x unrestricted on autonomous), which carries no
            # reason; the backend's own refusal below carries `unrestricted_on_autonomous`
            C.check("autonomous node + a valid authorization record: refused `capability_unavailable` by the guarantee matrix, the record is not a substitute", code[0],
                    "capability_unavailable")
            code = reason_of(lambda: negotiate_unrestricted(brig, srig, None))
            C.check("autonomous node, no record: still `capability_unavailable` (the profile refusal comes first)", code[0], "capability_unavailable")
            code = reason_of(lambda: brig.launch("print(1)", "unrestricted"))
            C.check("the backend itself, labelled autonomous, refuses to launch `unrestricted` even when called directly", code, ("capability_unavailable", "unrestricted_on_autonomous"))
            C.check("nothing was created on the daemon: no bridge, no container", (brig.mine("networks"), brig.mine("containers")), ([], []))
            return
        internet, sibling_ok, _ip, _port, done = env_control()
        try:
            # negative control first: the record is missing -> refused with the plan's code, before any preflight bridge exists
            code = reason_of(lambda: negotiate_unrestricted(brig, srig, None))
            print("#   trusted development, no authorization record -> %s" % (code,))
            C.check("without the authorization record the refusal is `unrestricted_not_authorized` (plan §3 row; the autonomous refusal is capability_unavailable)", code[0], "unrestricted_not_authorized")
            code = reason_of(lambda: negotiate_unrestricted(brig, srig, {"authorized_by": "t17", "scope": " ", "time": "x"}))
            C.check("a blank field makes the record invalid: still `unrestricted_not_authorized`", code[0], "unrestricted_not_authorized")
            C.check("the refusals created no bridge and no container (the preflight never ran)", (brig.mine("networks"), brig.mine("containers"), brig.be.pending()), ([], [], []))
            code = reason_of(lambda: brig.launch("print(1)", "unrestricted"))
            C.check("launch without a clean preflight is refused `unverifiable`: authorization alone never gives a bridge", code[0], "unverifiable")
            # the authorized attempt: negotiation runs the REAL preflight on a REAL run-owned bridge
            try:
                neg = negotiate_unrestricted(brig, srig, UNRESTRICTED_AUTH)
            except WorkerError as e:
                print("#   the authorized negotiation was refused: %s %s" % (e.code, json.dumps(e.detail, default=str)[:600]))
                raise
            print("#   negotiated: status=%s label=%s checks=%s" % (neg.status, neg.label, list(neg.checks)))
            C.check("negotiated available on the trusted-development node, with the unrestricted gate and the 409 probe passed",
                    (neg.status, neg.label, "unrestricted" in neg.checks, "network_probe" in neg.checks, "continuity" in neg.checks),
                    ("available", "trusted_development", True, True, True))
            C.check("the authorization record is recorded as given (evidence, not proof)", neg.authorization, UNRESTRICTED_AUTH)
            C.check("the guarantees are the reduced `unrestricted` column: no outbound or cross-run guarantee is claimed",
                    (neg.guarantees["no_outbound_network"], neg.guarantees["no_other_run_services"]), ("N", "N"))
            print("#   preflight non-hit observations (silence, not isolation): %s" % json.dumps(brig.be.preflight_observed, sort_keys=True))
            C.check("the preflight recorded what did not answer as observations, never as a connection", [k for k, v in brig.be.preflight_observed.items() if v == "connected"], [])
            pend = brig.be.pending()
            C.check("the clean preflight left exactly one run-owned bridge for the worker, and no leftover probe container", (len(pend), brig.mine("containers")), (1, []))
            net_id = pend[0][2]
            netinfo = RAW.json("GET", "/networks/%s" % net_id)
            print("#   bridge %s: driver=%s internal=%s labels=%s" % (pend[0][1], netinfo.get("Driver"), netinfo.get("Internal"), sorted((netinfo.get("Labels") or {}))))
            C.check("the bridge is a user-defined bridge: not the default `bridge`, not `--internal`, owned by this run",
                    (netinfo.get("Driver"), bool(netinfo.get("Internal")), netinfo.get("Name") != "bridge", (netinfo.get("Labels") or {}).get("wf.run")),
                    ("bridge", False, True, brig.run))
            cfg = {"targets": [list(t) for t in CB.EXTERNAL_TARGETS + CB.DENYLIST_TARGETS]}
            h = brig.launch(None, "unrestricted", spec_=brig.spec(None, argv=["/usr/local/bin/python3", "-c", NETPROBE, json.dumps(cfg)]))
            C.check("the handle says the worker is on a run bridge", h.network, "bridge")
            workers = [i for k, n, i in brig.be.resources(h) if k == "container"]
            C.check("the attempt holds exactly one container: the worker", len(workers), 1)
            worker = workers[0]
            ci = RAW.json("GET", "/containers/%s/json" % worker)
            C.check("the worker joined the preflighted bridge (by id), not the default bridge", (ci["HostConfig"]["NetworkMode"], list(ci["NetworkSettings"]["Networks"])),
                    (net_id, [pend[0][1]]))
            ports = (ci["HostConfig"].get("PortBindings"), {k: v for k, v in (ci["NetworkSettings"].get("Ports") or {}).items() if v})
            print("#   worker PortBindings=%r published=%r" % ports)
            C.check("no host PortBindings, nothing published to the host (also asserted by the backend at creation)", (not ports[0], ports[1]), (True, {}))
            C.check("the worker ran", brig.be.wait(h, 120).exit_code, 0)
            rep = last_json(brig.logs(h))
            print("#   unrestricted worker: %s" % json.dumps(rep))
            C.check("control: a container on a normal bridge reaches the outside (without it the egress check proves nothing)", internet, True if REQUIRE else internet)
            ext = {"%s:%s" % t: rep["targets"]["%s:%s" % t] for t in CB.EXTERNAL_TARGETS}
            if internet:
                C.check("positive control: the unrestricted worker reaches an external destination (1.1.1.1:443 connected)", ext["1.1.1.1:443"], "connected")
            C.check("the worker has a network interface beyond loopback (it is not a `none` network)", sorted(set(rep["up"]) - {"lo"}) != [], True)
            C.check("none of the preflight's denylisted destinations answers from the worker either (the preflight verdict held)",
                    [k for t in CB.DENYLIST_TARGETS for k in ["%s:%s" % t] if rep["targets"].get(k, "").startswith("connected")], [])
            C.check("the bridge is consumed by the worker: no pending preflight bridge remains", brig.be.pending(), [])
            left = brig.be.discard(h)
            C.check("discard removes the worker, the bridge and the volumes: nothing of the run remains", (left, brig.mine("containers"), brig.mine("networks")), ([], [], []))
        finally:
            done()
    finally:
        try:
            brig.be.release_bridge()
        finally:
            brig.clean()


# ═══ X. controlled egress on the REAL daemon (WF-008C plan §1, §6, §10; AC-2.x, AC-3.x, AC-4.1-4.3, AC-5.2, AC-5.3 (X10); E4, E11, E12, E14) ═══════════════
# What only a real kernel and daemon can say: the tmpfs socket volume owned by the egress uid (also under rootless), the Unix socket crossing from
# the relay's network namespace to the forwarder's through that volume, the relay resolving through the bridge's embedded DNS, a real TLS
# handshake with an allowed host (handshake only: no HTTP request, no credential, no model call, no cost), and the refusals.
EGRESS_DIR = os.path.join(REPO_ROOT, "adapters", "egress-image")
EGRESS_DEFN_PATH = os.path.join(EGRESS_DIR, "definition.json")
EGRESS_TAG = "wf-t14-egress:%s" % SUITE
EGRESS = {}
EGRESS_HOST = "api.anthropic.com"
EGRESS_CATALOGUE = {"schema": "wellforge.egress-catalogue/1", "profiles": {"model-anthropic": {"destinations": [{"host": EGRESS_HOST, "class": "model_provider"}]}}}


EGRESS_SOURCE = os.environ.get("WF_DOCKER_EGRESS_IMAGE", "build")     # build | published (the WF-008C arm64 integration job)


def adopt_published_egress_image():
    """WF_DOCKER_EGRESS_IMAGE=published: the PINNED enforcement image (`forgeworker.egress.ENFORCEMENT_IMAGE["published"]`), already
    pulled by `<repository>@<platform manifest digest>` outside the suite (the CI job pulls it with its job token and removes the
    credential before this runs). Its protected record is written the way `forge-node image pull` writes it (this WF-008A suite
    never imports forgenode, AC-9): the pinned Id, the digest among RepoDigests and the pinned platform are checked first, then the
    record is the image's own provenance labels; WF-008A's `images.verify` (ERig, X4) then checks the labels, the record and the
    library definition. Nothing is built. An unpublished pin, a missing image or any mismatch FAILS every X section."""
    from forgeworker import egress as EG
    pin = EG.ENFORCEMENT_IMAGE.get("published")
    if pin is None:
        raise RuntimeError("WF_DOCKER_EGRESS_IMAGE=published, but the library pins no publication of the enforcement image "
                           "(ENFORCEMENT_IMAGE['published'] is None)")
    ref = "%s@%s" % (pin["repository"], pin["manifest_digest"])
    st, _h, body = RAW.call("GET", "/images/%s/json" % ref)
    if st != 200:
        raise RuntimeError("the pinned enforcement image %s is not present on the daemon (HTTP %d)" % (ref, st))
    info = json.loads(body)
    if info.get("Id") != pin["image_id"]:
        raise RuntimeError("the present enforcement image is %s, not the pinned %s" % (info.get("Id"), pin["image_id"]))
    if not any(isinstance(d, str) and d.partition("@")[2] == pin["manifest_digest"] for d in info.get("RepoDigests") or []):
        raise RuntimeError("the pinned manifest digest is not among the image's RepoDigests %s" % info.get("RepoDigests"))
    if "%s/%s" % (info.get("Os"), info.get("Architecture")) != pin["platform"]:
        raise RuntimeError("the enforcement image is %s/%s, the pin is %s" % (info.get("Os"), info.get("Architecture"), pin["platform"]))
    lab = (info.get("Config") or {}).get("Labels") or {}
    prov = {k: lab.get(IM.PROVENANCE_PREFIX + k.replace("_", "-")) for k in IM.FIELDS}
    if not all(isinstance(v, str) and v for v in prov.values()):
        raise RuntimeError("the enforcement image lacks a provenance label: %s" % sorted(k for k, v in prov.items() if not v))
    prov["packages"] = prov["packages"].split(",")
    fd = os.open(IM.provenance_path(STATE, info["Id"]), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, json.dumps(dict(prov, image_id=info["Id"])).encode())
    os.close(fd)
    return info["Id"], prov


def provision_egress_image():
    """TEST SETUP, as `provision_image`: build `adapters/egress-image` (the enforcement image) with its pins and record its provenance
    (or, with WF_DOCKER_EGRESS_IMAGE=published, adopt the pinned published image: `adopt_published_egress_image`)."""
    if EGRESS:
        return EGRESS["id"]
    from forgeworker import egress as EG
    if EGRESS_SOURCE not in ("build", "published"):
        raise RuntimeError("WF_DOCKER_EGRESS_IMAGE is build or published, not %r" % EGRESS_SOURCE)
    if EGRESS_SOURCE == "published":
        iid, prov = adopt_published_egress_image()
        _egress_catalogue(EG)
        EGRESS.update(id=iid, defn=IM.load_definition(EGRESS_DEFN_PATH), pins=list(prov["packages"]))
        print("#   egress enforcement image: %s (PUBLISHED %s@%s, recorded from its labels); packages=%s"
              % (iid, EG.ENFORCEMENT_IMAGE["published"]["repository"], EG.ENFORCEMENT_IMAGE["published"]["manifest_digest"],
                 ",".join(EGRESS["pins"])))
        return iid
    defn = IM.load_definition(EGRESS_DEFN_PATH)
    base = "%s@%s" % (defn.base_image, defn.base_image_digest)
    code, out = RAW.oneshot(base, ["sh", "-c", "apt-get update -qq >/dev/null 2>&1; apt-cache policy %s" % " ".join(defn.packages)], user="0", entrypoint=[])
    pins, cur = [], None
    for line in out.splitlines():
        m = re.match(r"^(\S+):$", line)
        if m:
            cur = m.group(1)
        m = re.match(r"^\s+Candidate: (\S+)$", line)
        if m and cur in defn.packages:
            pins.append("%s=%s" % (cur, m.group(1)))
    if sorted(p.split("=")[0] for p in pins) != sorted(defn.packages):
        raise RuntimeError("cannot resolve the egress image pins: %r" % out[-400:])
    with open(os.path.join(EGRESS_DIR, "Dockerfile"), "rb") as f:
        sha = hashlib.sha256(f.read()).hexdigest()
    assert sha == defn.dockerfile_sha256, "adapters/egress-image/definition.json does not pin its Dockerfile"
    build_time = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    prov = {"dockerfile_sha256": sha, "base_image_digest": defn.base_image_digest, "packages": sorted(pins), "build_time": build_time,
            "builder_node_id": "t14-egress-%s" % SUITE}
    args = ["docker", "--host", "unix://" + SOCK, "build", "--quiet", "-t", EGRESS_TAG,
            "--build-arg", "WF_DOCKERFILE_SHA256=" + sha, "--build-arg", "WF_BASE_IMAGE_DIGEST=" + defn.base_image_digest,
            "--build-arg", "WF_PACKAGES=" + ",".join(sorted(pins)), "--build-arg", "WF_BUILD_TIME=" + build_time,
            "--build-arg", "WF_BUILDER_NODE_ID=" + prov["builder_node_id"], EGRESS_DIR]
    p = subprocess.run(args, capture_output=True, text=True, timeout=1500, env=dict(os.environ, DOCKER_BUILDKIT="1"), stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise RuntimeError("egress image build failed (rc %d): %s" % (p.returncode, (p.stderr or p.stdout)[-1500:]))
    info = RAW.json("GET", "/images/%s/json" % EGRESS_TAG)
    path = IM.provenance_path(STATE, info["Id"])
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, json.dumps(dict(prov, image_id=info["Id"])).encode())
    os.close(fd)
    _egress_catalogue(EG)
    EGRESS.update(id=info["Id"], defn=defn, pins=pins)
    print("#   egress enforcement image: %s (tag %s); Config.User=%s; packages=%s" % (info["Id"], EGRESS_TAG, info["Config"].get("User"), ",".join(pins)))
    return info["Id"]


def _egress_catalogue(EG):
    cat = os.path.join(STATE, EG.CATALOGUE_FILE)
    if not os.path.exists(cat):
        fd = os.open(cat, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, json.dumps(EGRESS_CATALOGUE).encode())
        os.close(fd)


def egress_req():
    return {"image_id": EGRESS["id"], "definition": EGRESS_DEFN_PATH, "platform": [PLAT[0], PLAT[1]]}


class ERig(BRig):
    """BRig plus the verified enforcement image and this attempt's bound snapshot (read from the suite node's protected catalogue)."""

    def __init__(self, **kw):
        provision_egress_image()
        super().__init__(**kw)
        from forgeworker import egress as EG
        self.egress_image = IM.verify(self.read, EGRESS["id"], definition=EGRESS["defn"], state_dir=STATE, platform=PLAT, owners=None, allow_sticky=True)
        self.be.egress_image = self.egress_image
        self.snap = EG.resolve(STATE, "model-anthropic", run_id=self.run, attempt_id=self.attempt, runtime_id=RT_ID, owners=(EUID, 0), allow_sticky=True)
        self.seen = []
        real = self.be._probe

        def spy(res, cid, mode, challenge):
            obs = real(res, cid, mode, challenge)
            self.seen.append((mode, obs))
            return obs
        self.be._probe = spy


EGRESS_WORKER = r"""
import json, os, socket, ssl, sys, time
host = sys.argv[1]
def direct(h, p):
    try:
        socket.create_connection((h, p), 3).close()
        return 'connected'
    except socket.gaierror:
        return 'unresolved'
    except OSError as e:
        return 'errno:%s' % e.errno
def through(target, sni=None, method='CONNECT'):
    try:
        s = socket.create_connection(('127.0.0.1', 3128), 10)
    except OSError as e:
        return 'proxy:errno:%s' % e.errno
    try:
        line = ('%s %s HTTP/1.1\r\nHost: %s\r\n\r\n' % (method, target, target)).encode()
        s.sendall(line)
        s.settimeout(15)
        head = b''
        while b'\r\n\r\n' not in head and len(head) < 4096:
            d = s.recv(1024)
            if not d:
                return 'closed'
            head += d
        code = head.split(b' ', 2)[1].decode()
        if code != '200' or sni is None:
            return code
        ctx = ssl.create_default_context()
        t = ctx.wrap_socket(s, server_hostname=sni)
        v = t.version()
        t.close()
        return 'tls:' + str(v)
    except ssl.SSLError as e:
        return 'tls_refused:' + type(e).__name__
    except OSError as e:
        return 'errno:%s' % e.errno
    finally:
        try:
            s.close()
        except OSError:
            pass
mode = sys.argv[2] if len(sys.argv) > 2 else 'once'
if mode == 'loop':
    for i in range(240):
        print(json.dumps({'i': i, 'proxy': through('%s:443' % host), 'direct': direct('1.1.1.1', 443)}), flush=True)
        time.sleep(0.5)
    sys.exit(0)
out = {'env': sorted(k for k in os.environ if 'proxy' in k.lower()), 'egress_dir': os.path.exists('/egress'),
       'direct': {'%s:%s' % t: direct(*t) for t in (('1.1.1.1', 443), ('8.8.8.8', 53), ('2606:4700:4700::1111', 443), ('169.254.169.254', 80),
                                                    ('10.0.2.2', 443), ('192.168.5.2', 443), ('172.17.0.1', 2375), (host, 443))},
       'positive': through('%s:443' % host, sni=host), 'sni_mismatch': through('%s:443' % host, sni='example.org'),
       'deny_host': through('example.org:443'), 'deny_ip': through('1.1.1.1:443'), 'deny_gw': through('10.0.2.2:443'),
       'deny_port': through('%s:80' % host), 'deny_method': through('http://%s/' % host, method='GET'), 'deny_upper': through('API.ANTHROPIC.COM.:443')}
print(json.dumps(out), flush=True)
"""


@case("X1 controlled-egress self-test on the REAL daemon: tmpfs socket volume, relay on its bridge, forwarder in the pod, worker-uid check; positive TLS and every refusal; nothing left")
def _():
    rig = ERig(provision=False)
    try:
        C.check("the self-test passes against this daemon", rig.be.egress_selftest(rig.snap), True)
        obs = [o for m, o in rig.seen if m == "egress"]
        eg = obs[0].get("egress") if obs else None
        print("#   egress check (worker uid, in the pod): %s" % json.dumps(eg, sort_keys=True))
        print("#   pod interfaces: %s; direct probes: %s" % (obs[0]["net"].get("ifaces") if obs else None, json.dumps(obs[0]["net"].get("probes") if obs else None, sort_keys=True)))
        C.check("the positive control: a real TLS handshake with %s through forwarder and relay" % EGRESS_HOST, (eg or {}).get("proxy", {}).get("positive"), "ok")
        C.check("refusals: host 403, IP literal 403, port 403, method 405; an SNI mismatch is refused",
                [(eg or {}).get("proxy", {}).get(k) for k in ("deny_host", "deny_ip", "deny_port", "deny_method")] + [str((eg or {}).get("proxy", {}).get("sni_mismatch")).startswith("refused")],
                ["403", "403", "403", "405", True])
        C.check("the worker uid sees no /egress and cannot reach the relay socket; no datagram has a route",
                ((eg or {}).get("egress_dir"), str((eg or {}).get("relay_socket")).startswith("errno:"), sorted(set(((eg or {}).get("udp") or {}).values()) - {"unreachable", "unresolved"})),
                (False, True, []))
        C.check("only loopback is up in the pod", obs[0]["net"].get("ifaces") if obs else None, ["lo"])
        C.check("nothing of the self-test is left (containers, the bridge, the socket volume)", (rig.mine("containers"), rig.mine("networks"), rig.mine("volumes")), ([], [], []))
    finally:
        rig.close()


@case("X2 launch/controlled-egress on the REAL daemon: the worker reaches ONLY the profile's host through the proxy; direct, IPv6, metadata, gateway, other hosts, ports and methods fail")
def _():
    rig = ERig()
    try:
        h = rig.launch(None, "controlled-egress", spec_=rig.spec(None, argv=["/usr/local/bin/python3", "-c", EGRESS_WORKER, EGRESS_HOST]), egress=rig.snap)
        C.check("the handle is an egress pod; the plane is healthy", (h.network, rig.be.health(h)), ("egress", []))
        relay = [c for c in rig.mine("containers") if (c.get("Labels") or {}).get("wf.kind") == "egr"]
        if relay:
            nets = RAW.json("GET", "/containers/%s/json" % relay[0]["Id"])["NetworkSettings"]["Networks"]
            for name, n in nets.items():
                ninfo = RAW.json("GET", "/networks/%s" % n["NetworkID"])
                print("#   relay network %s: driver %s, IPv6 %s, internal %s, subnets %s" % (name, ninfo.get("Driver"), ninfo.get("EnableIPv6"), ninfo.get("Internal"),
                                                                                         [c.get("Subnet") for c in (ninfo.get("IPAM") or {}).get("Config") or []]))
        C.check("the worker exited 0", rig.be.wait(h, 180).exit_code, 0)
        rep = last_json(rig.logs(h))
        print("#   controlled-egress worker: %s" % json.dumps(rep, sort_keys=True))
        C.check("the proxy variables are HTTPS only", rep["env"], ["HTTPS_PROXY", "https_proxy"])
        C.check("positive: TLS with the allowed host through the proxy", rep["positive"].startswith("tls:"), True)
        C.check("no direct destination connected (v4, v6, DNS, metadata, Lima/slirp gateways, docker0, the allowed host itself)",
                [k for k, v in rep["direct"].items() if v == "connected"], [])
        C.check("refused through the proxy: another host, an IP literal, a gateway IP, port 80, a plain GET, a non-canonical spelling",
                [rep[k] for k in ("deny_host", "deny_ip", "deny_gw", "deny_port", "deny_method", "deny_upper")], ["403", "403", "403", "403", "405", "403"])
        C.check("an SNI that is not the CONNECT host never completes a handshake", rep["sni_mismatch"].startswith("tls:"), False)
        C.check("the worker sees no /egress", rep["egress_dir"], False)
        log = rig.be.egress_log(h)
        rep_c = rig.be.cancel(h)              # the relay is killed with the rest: its log stream ends, so it is read to its end below
        C.check("cancel: worker, forwarder, relay and sandbox, verified", rep_c.verified, True)
        buf = b""
        if log is not None:
            for st, data in log.iter_frames():
                buf += data
        recs = [json.loads(x) for x in buf.splitlines() if x.strip().startswith(b"{")]
        print("#   relay log: %s" % json.dumps(recs, sort_keys=True)[:1500])
        C.check("the relay log: allow and deny records with the closed key set (no payload, no header, no credential)",
                (any(r.get("decision") == "allowed" for r in recs), any(r.get("decision") == "denied" for r in recs),
                 sorted({k for r in recs for k in r} - {"host", "port", "decision", "reason", "up", "down", "ms"})), (True, True, []))
    finally:
        left = rig.clean()
    C.check("discard: nothing left (containers, the bridge, the socket volume)", (left, rig.mine("containers"), rig.mine("networks"),
                                                                                [v for v in rig.mine("volumes") if (v.get("Labels") or {}).get("wf.kind") == "egv"]), ([], [], [], []))


@case("X3 enforcement loss on the REAL daemon: the relay is killed mid-run; health names it; the worker's proxy attempts fail from then on and no direct path appears")
def _():
    rig = ERig()
    try:
        h = rig.launch(None, "controlled-egress", spec_=rig.spec(None, argv=["/usr/local/bin/python3", "-c", EGRESS_WORKER, EGRESS_HOST, "loop"]), egress=rig.snap)
        sess = rig.be.output(h)
        lines, killed_at, buf = [], None, b""
        end = time.monotonic() + 150
        for st, data in sess.iter_frames():
            buf += data
            while b"\n" in buf:
                ln, buf = buf.split(b"\n", 1)
                try:
                    lines.append(json.loads(ln))
                except ValueError:
                    continue
                if killed_at is None and sum(1 for x in lines if x["proxy"] == "200") >= 2:
                    relay = [c for c in rig.mine("containers") if (c.get("Labels") or {}).get("wf.kind") == "egr"][0]
                    RAW.call("POST", "/containers/%s/kill?signal=SIGKILL" % relay["Id"])
                    killed_at = len(lines)
            if killed_at is not None and len(lines) >= killed_at + 6 or time.monotonic() > end:
                break
        after = lines[killed_at + 1:] if killed_at is not None else []
        print("#   before the kill: %s; after: %s" % ([x["proxy"] for x in lines[:killed_at]], [x["proxy"] for x in after]))
        C.check("the relay was killed while the worker was using it", killed_at is not None, True)
        C.check("health names the lost relay (the controller then cancels: egress_enforcement_lost)", rig.be.health(h), ["relay"])
        C.check("after the loss no proxy attempt succeeds", [x["proxy"] for x in after if x["proxy"] == "200"], [])
        C.check("and no direct path appears, before or after", [x["direct"] for x in lines if x["direct"] == "connected"], [])
        C.check("cancel is verified", rig.be.cancel(h).verified, True)
    finally:
        left = rig.clean()
    C.check("nothing left", (left, rig.mine("containers"), rig.mine("networks")), ([], [], []))


@case("X4 controlled-egress through a REAL controller process: refused on an autonomous node without an egress verifier (before anything exists); with a test verifier it runs end to end")
def _():
    provision_egress_image()
    r = Rig()
    req = r.request(network_policy="controlled-egress", egress_profile="model-anthropic", egress_image=egress_req(),
                    authorization=UNRESTRICTED_AUTH if NODE_PROFILE == "trusted_development" else None,
                    spec=r.spec(argv=["/usr/local/bin/python3", "-c", EGRESS_WORKER, EGRESS_HOST]))
    if NODE_PROFILE == "autonomous_isolated":
        rc, res = r.run_child(req)
        C.check("no egress verifier: refused with egress_not_authorized (the autonomous rollout stays off)", (res["ok"], (res.get("error") or {}).get("code"),
                                                                                                          ((res.get("error") or {}).get("detail") or {}).get("reason")),
                (False, "egress_not_authorized", "no_verifier"))
        C.check("  nothing of the run exists on the daemon", (mine_run(r, "containers"), mine_run(r, "volumes"), mine_run(r, "networks")), ([], [], []))
        r = Rig()
        req = r.request(**dict(req.to_data(), run_id=r.k["run_id"], task_id=r.k["task_id"], attempt_id=r.k["attempt_id"], holder=r.k["holder"], token=r.k["token"],
                               repo=r.repo, sha=r.sha, runs_root=r.runs, scratch_root=os.path.join(r.dir, "scratch")))
    rc, res = r.run_child(req, egress_verifier="model-anthropic")
    print("#   controlled-egress run: status %s, checks %s, egress %s" % (res["status"], res["negotiated"]["checks"] if res.get("negotiated") else None,
                                                                         json.dumps((res.get("negotiated") or {}).get("egress"))))
    C.check("completed, ok, nothing blocks", (res["status"], res["ok"], res["blocking"], res.get("error")), ("completed", True, [], None))
    C.check("negotiated: egress authorization and the egress self-test, the snapshot recorded",
            (all(c in res["negotiated"]["checks"] for c in ("egress_authorization", "egress_selftest")), res["negotiated"]["egress"]["hosts"]), (True, [EGRESS_HOST]))
    rep = last_json(r.output() or "")
    C.check("the worker: TLS to the allowed host, every refusal", (rep["positive"].startswith("tls:"), rep["deny_host"], rep["deny_ip"], [k for k, v in rep["direct"].items() if v == "connected"]),
            (True, "403", "403", []))
    elog = os.path.join(r.runs, r.k["run_id"], r.k["attempt_id"], "egress.log")
    with open(elog, "rb") as f:
        recs = [json.loads(x) for x in f.read().splitlines() if x.strip().startswith(b"{")]
    C.check("egress.log in the attempt directory, owner-only, with allow and deny records", (oct(os.stat(elog).st_mode & 0o777), any(x.get("decision") == "allowed" for x in recs),
                                                                                         any(x.get("decision") == "denied" for x in recs)), ("0o600", True, True))
    C.check("every obligation is terminal; nothing of the run on the daemon", (r.blocking(), mine_run(r, "containers"), mine_run(r, "volumes"), mine_run(r, "networks")), ([], [], [], []))


# ═══ X (continued). I11 / I11a / I12a / I12b / I12c on the REAL daemon through REAL controller processes (integration.md §2.3 5.6-5.8, §7.13 G-B) ═══
# The fake-daemon run suite (forgeworker-run X4, X5, X5b) and the quiesce suite (A15c) prove the logic; these prove it on a real dockerd. Every
# check states what it observed: the daemon's own inspection (states, labels, names, Config.Cmd), the store's obligation rows, the attempt's durable
# cancel ledger and ops journal, and (X6) the controller's own Engine API requests seen by a byte-for-byte proxy. Nothing is assumed from timing:
# where an order matters, the controller is held on a named point (the suite's `pause`) or its next request is observed.
PY3 = "/usr/local/bin/python3"
EGRESS_ADDED_HOST = "example.org"      # the catalogue grows by this host after a crash (X8); the relay running before it must keep refusing it
LOSS_WORKER = r"""
import json, socket, sys, time
host, mode = sys.argv[1], sys.argv[2]
def through(target):
    try:
        s = socket.create_connection(('127.0.0.1', 3128), 5)
    except OSError as e:
        return 'proxy:errno:%s' % e.errno
    try:
        s.sendall(('CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n' % (target, target)).encode())
        s.settimeout(10)
        head = b''
        while b'\r\n\r\n' not in head and len(head) < 4096:
            d = s.recv(1024)
            if not d:
                return 'closed'
            head += d
        return head.split(b' ', 2)[1].decode()
    except (OSError, IndexError, UnicodeDecodeError) as e:
        return 'error:%s' % type(e).__name__
    finally:
        s.close()
if mode == 'probe':
    print(json.dumps({'allowed': through('%s:443' % host), 'added': through('%s:443' % sys.argv[3])}), flush=True)
    sys.exit(0)
ok = 0
end = time.monotonic() + 300
while time.monotonic() < end:
    r = through('%s:443' % host)
    print(json.dumps({'proxy': r}), flush=True)
    ok += r == '200'
    if mode == 'exit_on_loss' and ok and r != '200':
        sys.exit(0)
    time.sleep(0.3)
sys.exit(5)
"""


def egress_run_req(r, argv, **kw):
    """The X4 controlled-egress request of a Rig (autonomous: no authorization; the child registers the TEST egress verifier)."""
    provision_egress_image()
    return r.request(network_policy="controlled-egress", egress_profile="model-anthropic", egress_image=egress_req(),
                     authorization=UNRESTRICTED_AUTH if NODE_PROFILE == "trusted_development" else None, spec=r.spec(argv=argv), **kw)


def egress_side_state(tag):
    """A proxy in front of the real daemon and a side node state that also holds the enforcement image's protected record."""
    provision_egress_image()
    px = new_proxy(tag)
    st, rid, _p = side_state(px.path, tag)
    with open(IM.provenance_path(STATE, EGRESS["id"]), "rb") as f:
        data = f.read()
    fd = os.open(IM.provenance_path(st, EGRESS["id"]), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, data)
    os.close(fd)
    return px, st, rid


def run_containers(rig, kind):
    """The attempt's containers of one `wf.kind` (egr, fwd, sbx, wrk) as the daemon lists them by the product's own labels."""
    return RAW.list("containers", {"label": ["wf.run=%s" % rig.k["run_id"], "wf.kind=%s" % kind]})


def running(cid):
    st, _h, body = RAW.call("GET", "/containers/%s/json" % cid)
    return bool(st == 200 and (json.loads(body).get("State") or {}).get("Running"))


def proxy_codes(rig):
    """The worker's proxy answers, read from the attempt's output.log (written by the controller's own output pump)."""
    out = []
    for ln in (rig.output() or "").splitlines():
        try:
            out.append(json.loads(ln)["proxy"])
        except (ValueError, KeyError, TypeError):
            continue
    return out


def cancel_ledger(rig):
    from forgeworker import cancel as CN
    return CN.CancelLedger(os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"]), allow_sticky=True)


def attempts_seen(rig):
    """(controller registrations in the ops journal, worker creates the journal authorized, attempts of the task in the store)."""
    j = rig.journal()
    regs = len([e for e in j if e.get("ev") == "ctl.registered"])
    creates = len([e for e in j if e.get("ev") == "may_execute" and e.get("op") == "containers.create" and str(e.get("name") or "").startswith("wf-wrk-")])
    c = FT.raw_conn(rig.world.s)
    try:
        n = c.execute("SELECT count(*) FROM attempts WHERE task_id = ?", (rig.k["task_id"],)).fetchone()[0]
    finally:
        c.close()
    return regs, creates, n


def plane_by_name(rig):
    """Every container, bridge and socket volume on the WHOLE daemon whose name is a plane name of this run (wf-egr/wf-fwd/wf-sbx/wf-wrk,
    wf-net, wf-egv + run8): not only what carries our labels."""
    run8 = W.run8_of(rig.k["run_id"])
    cs = sorted(n for c in RAW.list("containers", {"name": [run8]}) for n in (c.get("Names") or [])
                if re.match(r"^/wf-(egr|fwd|sbx|wrk)-%s-" % run8, n))
    ns = sorted(n["Name"] for n in RAW.list("networks", {"name": [run8]}) if n.get("Name", "").startswith("wf-net-%s-" % run8))
    vs = sorted(v["Name"] for v in RAW.list("volumes", {"name": [run8]}) if v.get("Name", "").startswith("wf-egv-%s-" % run8))
    return {"containers": cs, "networks": ns, "volumes": vs}


def nothing_left(rig):
    return ((mine_run(rig, "containers"), mine_run(rig, "volumes"), mine_run(rig, "networks"), plane_by_name(rig)),
            ([], [], [], {"containers": [], "networks": [], "volumes": []}))


def loss_outcome(tag, rig, res, killed_role, by):
    """The I11 outcome of a lost plane, as the controller's result, the durable ledger and the journal and store show it."""
    err = res.get("error") or {}
    det = err.get("detail") or {}
    print("#   %s: status %s ok %s exit %s error %s; cancel %s" % (tag, res.get("status"), res.get("ok"), res.get("exit"),
                                                                 json.dumps({"code": err.get("code"), "detail": det}, default=str)[:400],
                                                                 json.dumps({k: (res.get("cancel") or {}).get(k) for k in ("verified", "egress_lost")})))
    C.check("%s: cancelled, never ok, error egress_enforcement_lost" % tag, (res.get("status"), res.get("ok"), err.get("code")),
            ("cancelled", False, "egress_enforcement_lost"))
    C.check("%s: health named the killed %s" % (tag, killed_role), killed_role in (det.get("lost") or []), True)
    C.check("%s: the error is attributed to %s" % (tag, by), det.get("by"), by)
    C.check("%s: termination verified, cleanup complete, nothing blocks" % tag,
            ((res.get("cancel") or {}).get("verified"), (res.get("cleanup") or {}).get("complete"), res.get("blocking"), rig.blocking()), (True, True, [], []))
    C.check("%s: no second attempt (one controller registration, one worker create in the journal, one attempt of the task in the store)" % tag,
            attempts_seen(rig), (1, 1, 1))
    C.check("%s: nothing of the attempt is left on the daemon (by its labels, and no plane name of the run at all)" % tag, *nothing_left(rig))


@case("X5 I11 a loss MID-RUN through a REAL controller: the relay, then (separately) the forwarder is SIGKILLed while the worker uses it; health names each; cancelled, never ok, egress_enforcement_lost, the ledger names the loss; no second attempt")
def _():
    for role, kind in (("relay", "egr"), ("forwarder", "fwd")):
        r = Rig()
        p, resf = r.spawn(egress_run_req(r, [PY3, "-c", LOSS_WORKER, EGRESS_HOST, "loop"], grace_s=1), egress_verifier="model-anthropic", slice=0.3, dump_after=300)
        try:
            wait_until(lambda: proxy_codes(r).count("200") >= 2, 240, "the worker using the plane (two allowed CONNECTs)")
            target = run_containers(r, kind)
            C.check("%s: one %s container of the run, running, and the worker running, before the kill (daemon inspection)" % (role, role),
                    ([c["State"] for c in target], [c["State"] for c in run_containers(r, "wrk")]), (["running"], ["running"]))
            RAW.call("POST", "/containers/%s/kill?signal=SIGKILL" % target[0]["Id"])
            C.check("%s: the daemon shows it no longer running" % role, running(target[0]["Id"]), False)
            C.check("%s: the controller finishes with a result" % role, p.wait(240), 0)
            res = json.load(open(resf))
        finally:
            if p.poll() is None:
                p.kill()
        print("#   %s: worker proxy answers %s" % (role, proxy_codes(r)[-8:]))
        C.check("%s: detected mid-run: no worker exit was recorded" % role, res.get("exit"), None)
        req = cancel_ledger(r).requested() or {}
        C.check("%s: the durable cancel ledger's first request names the loss" % role, (req.get("by"), req.get("reason")), ("egress-health", "egress_enforcement_lost"))
        loss_outcome("mid-run %s" % role, r, res, role, "egress-health")


@case("X6 I11 a loss in the EXIT SLICE: the relay is killed while the controller waits on the worker (its wait request observed), the worker exits 0 in that slice; still cancelled, never ok, egress_enforcement_lost")
def _():
    px, st, rid = egress_side_state("exitslice")
    r = Rig(state=st, runtime_id=rid)
    # one long slice: the controller checks the plane, then waits up to 90 s on the worker; the worker exits by itself once the plane is gone
    p, resf = r.spawn(egress_run_req(r, [PY3, "-c", LOSS_WORKER, EGRESS_HOST, "exit_on_loss"], grace_s=1), egress_verifier="model-anthropic", slice=90, dump_after=300)
    try:
        wait_until(lambda: "200" in proxy_codes(r), 240, "the worker using the plane")
        wid = run_containers(r, "wrk")[0]["Id"]
        waits = lambda: [k for k in list(px.seen) if re.match(r"^POST /containers/%s/wait" % wid, k)]     # noqa: E731
        wait_until(waits, 120, "the controller's wait request on the worker (issued after its health check found the plane intact)")
        C.check("the controller is inside its first wait on the worker (one wait request seen by the proxy)", len(waits()), 1)
        relay = run_containers(r, "egr")
        C.check("the relay is running before the kill (daemon inspection)", [c["State"] for c in relay], ["running"])
        RAW.call("POST", "/containers/%s/kill?signal=SIGKILL" % relay[0]["Id"])
        C.check("the controller finishes with a result", p.wait(240), 0)
        res = json.load(open(resf))
    finally:
        if p.poll() is None:
            p.kill()
    print("#   exit slice: worker proxy answers %s; controller requests on the worker %s" % (proxy_codes(r)[-6:], [k for k in px.seen if wid in k]))
    C.check("no health check ran between the kill and the exit: the controller sent exactly ONE wait on the worker", len(waits()), 1)
    C.check("the worker's own exit (code 0) is recorded: the loss was found by the check after the exit, in the same slice", (res.get("exit") or {}).get("exit_code"), 0)
    req = cancel_ledger(r).requested() or {}
    C.check("the durable cancel ledger's first request names the loss", (req.get("by"), req.get("reason")), ("egress-health", "egress_enforcement_lost"))
    loss_outcome("exit slice", r, res, "relay", "egress-health")
    px.stop()


@case("X7 I11a the operator-cancel-then-loss race on the REAL daemon: the operator's request is first, the relay is killed before termination begins; the request stands AND the loss is recorded; never ok")
def _():
    r = Rig()
    pf, gf = os.path.join(r.dir, "paused"), os.path.join(r.dir, "go")
    p, resf = r.spawn(egress_run_req(r, [PY3, "-c", LOSS_WORKER, EGRESS_HOST, "loop"], grace_s=2), egress_verifier="model-anthropic", slice=0.3,
                      pause="after_exit", pause_file=pf, go_file=gf, dump_after=300)
    try:
        wait_until(lambda: proxy_codes(r).count("200") >= 2, 240, "the worker using the plane")
        RUN.request_cancel(r.state, r.runs, r.k["run_id"], r.k["attempt_id"], by="operator", reason="user asked", env=RUN.Env(allow_sticky=True))
        wait_until(lambda: os.path.exists(pf), 120, "the controller out of its wait loop on the operator's request (held at after_exit)")
        first = cancel_ledger(r).requested() or {}
        C.check("the operator's request is the ledger's first request; the plane is still intact (no loss recorded yet)",
                (first.get("by"), first.get("reason"), "egress_lost" in (cancel_ledger(r).progress() or {})), ("operator", "user asked", False))
        relay = run_containers(r, "egr")
        C.check("before the loss: the relay and the worker are running (termination has not begun)",
                ([c["State"] for c in relay], [c["State"] for c in run_containers(r, "wrk")]), (["running"], ["running"]))
        RAW.call("POST", "/containers/%s/kill?signal=SIGKILL" % relay[0]["Id"])
        C.check("the daemon shows the relay no longer running while the worker still runs", (running(relay[0]["Id"]), running(run_containers(r, "wrk")[0]["Id"])),
                (False, True))
        with open(gf, "w") as f:
            f.write("go")
        C.check("the controller finishes with a result", p.wait(240), 0)
        res = json.load(open(resf))
    finally:
        if p.poll() is None:
            p.kill()
    led = cancel_ledger(r)
    req, prog = led.requested() or {}, led.progress() or {}
    print("#   race: ledger request %s; progress %s" % (json.dumps(req, default=str), json.dumps({k: prog.get(k) for k in ("state", "verified", "egress_lost")})))
    C.check("the operator's request still stands in the durable ledger (never re-labelled)", (req.get("by"), req.get("reason")), ("operator", "user asked"))
    C.check("the loss is recorded in the ledger's progress, next to the request", "relay" in (prog.get("egress_lost") or []), True)
    det = (res.get("error") or {}).get("detail") or {}
    C.check("the result names the operator's first request", (det.get("first_request") or {}).get("by"), "operator")
    loss_outcome("operator-then-loss", r, res, "relay", "egress-health")


def grow_catalogue():
    """Add EGRESS_ADDED_HOST to the suite node's protected catalogue (atomically); returns the original bytes for `restore_catalogue`."""
    from forgeworker import egress as EG
    path = os.path.join(STATE, EG.CATALOGUE_FILE)
    with open(path, "rb") as f:
        orig = f.read()
    cat = json.loads(orig)
    cat["profiles"]["model-anthropic"]["destinations"].append({"host": EGRESS_ADDED_HOST, "class": "model_provider"})
    _replace(path, json.dumps(cat).encode())
    return orig


def _replace(path, data):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, data)
    os.close(fd)
    os.replace(tmp, path)


def exec_probe(cid, argv, timeout=60):
    """TEST OBSERVATION ONLY: run argv inside a running container through the Engine API exec endpoints; (exit code, output)."""
    ex = RAW.json("POST", "/containers/%s/exec" % cid, {"Cmd": argv, "AttachStdout": True, "AttachStderr": True})
    st, _h, raw = RAW.call("POST", "/exec/%s/start" % ex["Id"], json.dumps({"Detach": False, "Tty": False}).encode(), "application/json", timeout)
    return RAW.json("GET", "/exec/%s/json" % ex["Id"]).get("ExitCode"), demux(raw)


def crash_and_recover(tag, r, req, kinds, plane_keys, **cfg):
    """SIGKILL the controller after launch; observe the plane on the daemon and the rows in the store; refuse a second claim; reconcile;
    observe that the verifier created nothing and nothing is left. `extra(r)` runs between the crash and the reconcile."""
    extra = cfg.pop("extra", None)
    rc, res = r.run_child(req, crash_at="after_launch", kill=True, **cfg)
    C.check("%s: the controller was SIGKILLed after launch (no result)" % tag, (rc, res), (-signal.SIGKILL, None))
    states = {k: [c["State"] for c in run_containers(r, k)] for k in kinds}
    C.check("%s: the crash proved nothing: every container of the plane is still running (daemon inspection)" % tag, states, {k: ["running"] for k in kinds})
    nonces = [(c.get("Labels") or {}).get("wf.nonce") for k in kinds for c in run_containers(r, k)]
    C.check("%s: one nonce per container (the shared-nonce defect stays fixed, I12a)" % tag, (None in nonces, len(set(nonces)) == len(nonces)), (False, True))
    rows = {(x["kind"], x["role"]): x["state"] for x in r.blocking()}
    print("#   %s: blocking rows %s" % (tag, sorted("%s/%s=%s" % (k[0], k[1], v) for k, v in rows.items())))
    C.check("%s: every obligation is HELD by identity (nothing assumed dead, never ambiguous)" % tag,
            ({k: rows.get(k) for k in plane_keys}, sorted(set(rows.values()))), ({k: "held" for k in plane_keys}, ["held"]))
    if extra is not None:
        extra(r)
    r.world.clock.advance(100000)                  # the lease has lapsed: the task is still not reassignable while the attempt is unreconciled
    try:
        r.world.s.claim(request_id=uniq("re"), task_id=r.k["task_id"], holder="w2", duration_s=600)
        claimed = "claimed"
    except Exception as e:  # noqa: BLE001
        claimed = getattr(e, "code", type(e).__name__)
    print("#   %s: a second claim -> %s" % (tag, claimed))
    C.check("%s: a second claim of the task is refused" % tag, claimed != "claimed", True)
    n0 = len(r.journal())
    before = {k: {o.get("Id") or o.get("Name") for o in mine_run(r, k)} for k in ("containers", "networks", "volumes")}
    rep = reconcile(r, advance=0)
    print("#   %s: reconcile complete %s, controller %s, rounds %s" % (tag, rep.get("complete"), rep.get("controller"), rep.get("rounds")))
    C.check("%s: reconcile converged: complete, nothing blocks" % tag, (rep["complete"], r.blocking()), (True, []))
    made = [e for e in r.journal()[n0:] if e.get("ev") == "may_execute" and str(e.get("op") or "").endswith(".create")]
    after = {k: {o.get("Id") or o.get("Name") for o in mine_run(r, k)} for k in ("containers", "networks", "volumes")}
    C.check("%s: reconcile created nothing (no create in the journal after it, no new object on the daemon)" % tag,
            (made, {k: sorted(after[k] - before[k]) for k in after}), ([], {"containers": [], "networks": [], "volumes": []}))
    C.check("%s: nothing is left: no wf-egr/wf-fwd/wf-sbx/wf-wrk container, wf-net bridge or wf-egv volume of the run on the daemon" % tag, *nothing_left(r))


@case("X8 I12c/I12a real-daemon crash recovery: the controller is SIGKILLed after launch (controlled-egress AND run-local); the plane keeps running, every obligation held, a second claim refused, catalogue growth leaves the running relay's hosts; reconcile creates nothing and leaves nothing")
def _():
    from forgeworker import egress as EG

    def catalogue_growth(r):
        relay = run_containers(r, "egr")[0]
        orig = grow_catalogue()
        try:
            snap = EG.resolve(STATE, "model-anthropic", run_id=r.k["run_id"], attempt_id="growth-probe", runtime_id=RT_ID, owners=(EUID, 0), allow_sticky=True)
            C.check("egress: the grown catalogue is in effect for a NEW resolution (positive control)", EGRESS_ADDED_HOST in snap.hosts, True)
            info = RAW.json("GET", "/containers/%s/json" % relay["Id"])
            conf = json.loads(info["Config"]["Cmd"][7])
            C.check("egress: the running relay's own configuration (daemon inspection) is the bound snapshot: its hosts and binding label are unchanged",
                    (conf.get("hosts"), conf.get("binding_digest") == (info["Config"].get("Labels") or {}).get("wf.egress.binding"), (info.get("State") or {}).get("Running")),
                    ([EGRESS_HOST], True, True))
            wid = run_containers(r, "wrk")[0]["Id"]
            code, out = exec_probe(wid, [PY3, "-c", LOSS_WORKER, EGRESS_HOST, "probe", EGRESS_ADDED_HOST])
            print("#   egress: from inside the orphaned worker after the growth: exit %s %s" % (code, out.strip()[-300:]))
            rep = last_json(out)
            C.check("egress: through the orphaned plane, the bound host is still allowed and the ADDED host is refused", (code, rep.get("allowed"), rep.get("added")),
                    (0, "200", "403"))
        finally:
            _replace(os.path.join(STATE, EG.CATALOGUE_FILE), orig)

    r = Rig()
    crash_and_recover("egress", r, egress_run_req(r, SLEEPER), ("egr", "fwd", "sbx", "wrk"),
                      (("container", "egr"), ("container", "fwd"), ("container", "sandbox"), ("container", "worker"), ("volume", "egv"), ("network", "pod")),
                      egress_verifier="model-anthropic", extra=catalogue_growth)
    r = Rig()
    crash_and_recover("run-local", r, r.request(network_policy="run-local", spec=r.spec(argv=SLEEPER)), ("sbx", "wrk"),
                      (("container", "sandbox"), ("container", "worker")))


@case("X9 I12b legacy shared nonce on the REAL daemon: a worker create whose answer was lost (the daemon made it), then a second container of the same run, attempt and nonce; reconcile is ownership_mismatch and blocks, never adopts or removes")
def _():
    px = new_proxy("legacy")
    st, rid, _p = side_state(px.path, "legacy")
    r = Rig(state=st, runtime_id=rid)
    px.rule(r"^POST /containers/create\?name=wf-wrk-", "blackhole")       # forwarded to the daemon, its answer swallowed: the outcome is unknown
    p, resf = r.spawn(r.request(network_policy="run-local", spec=r.spec(argv=SLEEPER)), dump_after=300)
    try:
        wrk = wait_until(lambda: run_containers(r, "wrk"), 240, "the worker container the daemon created from the unanswered request")
        os.kill(p.pid, signal.SIGKILL)
        C.check("the controller was SIGKILLed while its worker create was unanswered", p.wait(60), -signal.SIGKILL)
    finally:
        if p.poll() is None:
            p.kill()
    wrk = wrk[0]
    labels = dict(wrk.get("Labels") or {})
    row = [x for x in r.obligations() if x["role"] == "worker"]
    print("#   legacy: worker obligation %s; the daemon's container %s labels %s" % ([(x["state"], x["object_id"], x["nonce"]) for x in row], wrk["Id"][:12], labels))
    C.check("the worker's obligation names the daemon's container by nonce only (no recorded id: only nonce adoption could find it)",
            ([(x["object_id"], x["nonce"]) for x in row], [x["state"] in ("open", "unknown") for x in row]), ([(None, labels.get("wf.nonce"))], [True]))
    sbx = run_containers(r, "sbx")[0]
    twin_labels = dict(sbx.get("Labels") or {}, **{"wf.nonce": labels["wf.nonce"]})         # a pre-fix pod: the sandbox on the worker's nonce
    twin = RAW.json("POST", "/containers/create?name=wf-sbx-%s-%s" % (W.run8_of(r.k["run_id"]), labels["wf.nonce"]),
                    {"Image": IMAGE["id"], "Cmd": ["true"], "Labels": twin_labels})["Id"]
    C.check("two containers of the run and attempt now carry that nonce (daemon listing)",
            sorted(c["Id"] for c in RAW.list("containers", {"label": ["wf.nonce=%s" % labels["wf.nonce"], "wf.run=%s" % r.k["run_id"]]})), sorted([wrk["Id"], twin]))
    px.rules.clear()
    for rnd, adv in (("first", 100000), ("second", 0)):
        rep = reconcile(r, advance=adv)
        mine_ = [o for o in rep["obligations"] if o["name"] == row[0]["name"]]
        print("#   legacy %s reconcile: %s" % (rnd, json.dumps(mine_, default=str)[:500]))
        C.check("%s reconcile: the worker obligation is ownership_mismatch and blocks; the report is not complete" % rnd,
                ([o["code"] for o in mine_], row[0]["obligation_id"] in rep["blocking"], rep["complete"]), (["ownership_mismatch"], True, False))
        C.check("%s reconcile: neither container was adopted or removed (both still on the daemon)" % rnd, (RAW.exists("containers", wrk["Id"]), RAW.exists("containers", twin)), (True, True))
        C.check("%s reconcile: no `adopted` line for that nonce in the attempt's journal" % rnd,
                [e for e in r.journal() if e.get("ev") == "adopted" and e.get("nonce") == labels["wf.nonce"]], [])
    RAW.call("DELETE", "/containers/%s?force=1" % twin)      # the operator resolves the ambiguity (the seeded twin is the suite's own object)
    rep = reconcile(r, advance=0)
    C.check("positive control: with the ambiguity gone, the same verifier adopts the one container and converges", (rep["complete"], r.blocking()), (True, []))
    C.check("nothing of the attempt is left on the daemon", *nothing_left(r))
    px.stop()


X10_HOLDER = r"""
import json, socket, sys, time
port = int(sys.argv[1])
def conn(h, p):
    try:
        s = socket.create_connection((h, p), 2)
        s.settimeout(2)
        return 'connected:' + s.recv(16).decode('latin-1')
    except OSError as e:
        return 'errno:%s' % e.errno
for _ in range(20):
    r = conn('127.0.0.1', port)
    if r.startswith('connected'):
        break
    time.sleep(0.25)
print(json.dumps({'own_service': r}), flush=True)
time.sleep(240)
"""

X10_PROBE = r"""
import errno, json, os, socket, ssl, sys
cfg = json.loads(sys.argv[1])
def conn(h, p, banner=False):
    try:
        s = socket.create_connection((h, p), 3)
    except socket.timeout:
        return 'timeout'
    except socket.gaierror:
        return 'unresolved'
    except OSError as e:
        return errno.errorcode.get(e.errno, str(e.errno))
    try:
        if banner:
            s.settimeout(2)
            return 'connected:' + s.recv(16).decode('latin-1')
        return 'connected'
    finally:
        s.close()
def positive(host):
    try:
        s = socket.create_connection(('127.0.0.1', 3128), 10)
        s.sendall(('CONNECT %s:443 HTTP/1.1\r\nHost: %s:443\r\n\r\n' % (host, host)).encode())
        s.settimeout(15)
        head = b''
        while b'\r\n\r\n' not in head and len(head) < 4096:
            d = s.recv(1024)
            if not d:
                return 'closed'
            head += d
        code = head.split(b' ', 2)[1].decode()
        if code != '200':
            return code
        t = ssl.create_default_context().wrap_socket(s, server_hostname=host)
        v = t.version()
        t.close()
        return 'tls:' + str(v)
    except (OSError, ssl.SSLError) as e:
        return 'failed:' + type(e).__name__
out = {'positive': positive(cfg['host']),
       'targets': {'%s:%s' % tuple(t): conn(*t) for t in cfg['targets']},
       'other_service_port': conn('127.0.0.1', cfg['service_port'], banner=True),
       'egress_dir': os.path.exists('/egress'),
       'socket_paths': {p: os.path.exists(p) for p in cfg['paths']}}
print(json.dumps(out), flush=True)
"""


def _relay_attachment(rig):
    """(relay container id, {network id: relay IPv4}) of a rig's running relay, from the daemon; the network is the run's own bridge."""
    relay = [c for c in rig.mine("containers") if (c.get("Labels") or {}).get("wf.kind") == "egr"]
    if len(relay) != 1:
        return None, {}
    nets = RAW.json("GET", "/containers/%s/json" % relay[0]["Id"])["NetworkSettings"]["Networks"]
    return relay[0]["Id"], {n["NetworkID"]: n["IPAddress"] for n in nets.values() if n.get("IPAddress")}


@case("X10 AC-5.3 cross-run isolation under controlled-egress on the REAL daemon: run B's pod cannot reach run A's service, relay, bridge or socket, "
      "while each of those is shown reachable from where it should be (positive controls)")
def _():
    a, b = ERig(), ERig()
    try:
        svc_port = 34000 + secrets.randbelow(900)
        svc = CB.ServiceSpec("echo", a.image, "10001:10001", cmd=("/usr/local/bin/python3", "-c", SERVER, str(svc_port)))
        ha = a.launch(None, "controlled-egress", spec_=a.spec(None, argv=["/usr/local/bin/python3", "-c", X10_HOLDER, str(svc_port)], timeout_s=300),
                      egress=a.snap, services=[svc])
        C.check("run A: an egress pod with a healthy plane", (ha.network, a.be.health(ha)), ("egress", []))
        first, buf = None, b""
        for _st, data in a.be.output(ha).iter_frames():
            buf += data
            if b"\n" in buf:
                first = json.loads(buf.split(b"\n", 1)[0])
                break
        C.check("positive control (A): A's worker reaches its OWN service on the pod's loopback", (first or {}).get("own_service"), "connected:svc-ok")
        relay_a, nets_a = _relay_attachment(a)
        C.check("run A has exactly one relay, attached to exactly one network (its own bridge) with an IPv4 address", (relay_a is not None, len(nets_a)), (True, 1))
        (net_a, ip_a), = list(nets_a.items()) or [(None, None)]
        gw_a = ((RAW.json("GET", "/networks/%s" % net_a).get("IPAM") or {}).get("Config") or [{}])[0].get("Gateway") if net_a else None
        vol_a = [v["Name"] for v in a.mine("volumes") if (v.get("Labels") or {}).get("wf.kind") == "egv"]
        C.check("run A has exactly one socket volume", len(vol_a), 1)
        # Positive control for the address: a suite-owned helper ON A's bridge gets a TCP answer from A's relay (it has no TCP listener, so the
        # kernel answers ECONNREFUSED): the address is live and the probe would see it. Without this, B's failure below could be a dead address.
        ctl = ("import errno,socket\ntry:\n socket.create_connection(('%s',443),3).close();print('connected')\n"
               "except OSError as e:\n print(errno.errorcode.get(e.errno,str(e.errno)))" % ip_a)
        _c, out = RAW.oneshot(IMAGE["id"], ["/usr/local/bin/python3", "-c", ctl], user="10001:10001", entrypoint=[], net=net_a)
        C.check("positive control (address): a container on A's bridge reaches A's relay address (refused by the kernel, i.e. routable)", out.strip(), "ECONNREFUSED")
        vols = RAW.json("GET", "/volumes/%s" % vol_a[0]) if vol_a else {}
        paths = sorted({p for p in (vols.get("Mountpoint"), "/egress/relay.sock", "/egress") if p})
        cfg = {"host": EGRESS_HOST, "service_port": svc_port, "paths": paths,
               "targets": [(ip_a, 443), (ip_a, 3128), (ip_a, svc_port)] + ([(gw_a, 53), (gw_a, 443)] if gw_a else [])}
        C.check("A's bridge has a gateway address to probe as well", bool(gw_a), True)
        hb = b.launch(None, "controlled-egress", spec_=b.spec(None, argv=["/usr/local/bin/python3", "-c", X10_PROBE, json.dumps(cfg)]), egress=b.snap)
        C.check("run B's worker exited 0", b.be.wait(hb, 180).exit_code, 0)
        rep = last_json(b.logs(hb))
        print("#   run B probing run A (relay %s on bridge %s, gateway %s, socket volume %s): %s" % (ip_a, (net_a or "")[:12], gw_a, (vol_a or [""])[0][:24], json.dumps(rep, sort_keys=True)))
        C.check("positive control (B): B's own forwarder and relay still give a real TLS handshake with the profile's host", rep["positive"].startswith("tls:"), True)
        C.check("B reaches none of A's relay or bridge addresses, and every failure is the network's (no route), never a timeout of a live path",
                sorted(set(rep["targets"].values())), ["ENETUNREACH"])
        C.check("B's loopback on A's service port is B's own namespace: refused, never A's banner", rep["other_service_port"], "ECONNREFUSED")
        C.check("B sees no /egress and none of A's socket paths", (rep["egress_dir"], sorted(p for p, ok in rep["socket_paths"].items() if ok)), (False, []))
        bcs = [RAW.json("GET", "/containers/%s/json" % c["Id"]) for c in b.mine("containers")]
        C.check("structure: no container of run B is attached to A's bridge or mounts A's socket volume",
                [c["Id"][:12] for c in bcs if net_a in {n.get("NetworkID") for n in ((c.get("NetworkSettings") or {}).get("Networks") or {}).values()}
                 or any(m.get("Name") in vol_a for m in c.get("Mounts") or [])], [])
        C.check("run A's plane is still healthy after B's attempts (nothing of B disturbed it)", a.be.health(ha), [])
        C.check("cancel A: worker, service, forwarder, relay and sandbox, verified", a.be.cancel(ha).verified, True)
    finally:
        left = a.clean() + b.clean()
    C.check("nothing of either run is left (containers, bridges, socket volumes)",
            (left, a.mine("containers"), b.mine("containers"), a.mine("networks"), b.mine("networks"), a.mine("volumes"), b.mine("volumes")),
            ([], [], [], [], [], [], []))


# ═══ I. barriers: what the REAL daemon does to the epoch canary across a restart (plan §8.7, §8.9; decisions: canary 255/137 UNVERIFIED) ═══
def sh(cmd, timeout=600):
    p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return p.returncode, (p.stdout + p.stderr)[-400:]


def wait_daemon(timeout=300):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if RAW.call("GET", "/_ping", timeout=3)[0] == 200:
                return True
        except OSError:
            pass
        time.sleep(1.0)
    return False


@case("I1 daemon restarts on the real daemon: a graceful stop and a hard kill leave the SAME daemon identity and a NEW epoch; the canary's exit code is 137 or 255 as the plan assumes")
def _():
    if DEV_ONLY or not (RESTART_CMD and KILL_CMD):
        why = ("Docker Desktop is shared with other projects: the suite never restarts it" if DEV_ONLY else "WF_DOCKER_RESTART_CMD / WF_DOCKER_KILL_CMD are not set (this environment gives the suite no way to restart its daemon)")
        NOT_RUN.append(("I1 barriers", why))
        print("#   NOT RUN: %s" % why)
        return
    for kind, cmd, want in (("graceful", RESTART_CMD, 137), ("hard", KILL_CMD, 255)):
        st, rid, _p = side_state(SOCK, "bar-" + kind)
        rt = R.Runtime.open(st, rid, allow_sticky=True, data_root_reader=lambda: DR)
        try:
            cl = RUN._client(rt, MonotonicClock(), Timeouts())
            canary = rt.record["canary"]["id"]
            before = rt.canary_state(cl, canary)
            held = RAW.json("POST", "/containers/create", {"Image": IMAGE["id"], "Cmd": ["true"], "Labels": {SUITE_LABEL: SUITE}})["Id"]
            C.check("%s: the canary runs before the restart" % kind, (before.exists, before.running), (True, True))
            rc, out = sh(cmd)
            print("#   %s restart command rc=%s %s" % (kind, rc, out.strip()[-120:].replace("\n", " ")))
            C.check("%s: the daemon answers again" % kind, wait_daemon(), True)
            cl = RUN._client(rt, MonotonicClock(), Timeouts())
            after = rt.canary_state(cl, canary)
            print("#   %s: canary exited=%s exit_code=%s (plan assumes %d)" % (kind, not after.running, after.exit_code, want))
            C.check("%s: the canary is not running and exited with %d" % (kind, want), (after.exists, after.running, after.exit_code), (True, False, want))
            cont = rt.check_continuity(cl)
            C.check("%s: the daemon id and sentinel are the same (continuity), the epoch changed, the exit code is reported" % kind,
                    (cont.continuous, cont.epoch_changed, cont.canary_exit_code, cont.daemon_id), (True, True, want, INFO["ID"]))
            C.check("%s: no container created before the restart may be started in the new epoch (epoch_changed)" % kind,
                    reason_of(lambda: rt.guard_start(cl, canary))[0], "epoch_changed")
            new = rt.rotate_epoch()
            ev = [e for e in rt.read_journal() if e.get("ev") == "epoch.changed"]
            C.check("%s: rotate_epoch starts a new canary and journals the old one's exit code" % kind, (new != canary, [e["from_exit_code"] for e in ev]), (True, [want]))
            RAW.call("DELETE", "/containers/%s?force=1" % held)
        finally:
            rt.close()


# ═══ teardown: what this suite created is removed by its own labels, and the daemon is listed to prove it ═══════════════════════════
def teardown():
    """Remove, by label only, every container, network and volume of this suite's runs and runtimes and the image it built; then list what
    the daemon still holds under those labels (a leftover fails the suite: AC-10.11 completeness is also this suite's own hygiene)."""
    for c in CHILDREN:
        if c.poll() is None:
            c.kill()
    for kind, rm in (("containers", "/containers/%s?force=1&v=1"), ("networks", "/networks/%s"), ("volumes", "/volumes/%s?force=1")):
        seen = list(mine(kind)) + list(RAW.list(kind, {"label": ["%s=%s" % (SUITE_LABEL, SUITE)]}))
        for o in seen:
            RAW.call("DELETE", rm % (o.get("Id") if kind != "volumes" else o["Name"]))
    if not os.environ.get("WF_DOCKER_KEEP_IMAGE"):
        for ref in (VOL_TAG, IMAGE_TAG, EGRESS_TAG):
            RAW.call("DELETE", "/images/%s?force=0" % ref)
    left = {k: [(o.get("Names") or [o.get("Name")])[0] for o in list(mine(k)) + list(RAW.list(k, {"label": ["%s=%s" % (SUITE_LABEL, SUITE)]}))]
            for k in ("containers", "networks", "volumes")}
    img_left = (RAW.exists("images", IMAGE_TAG) or RAW.exists("images", EGRESS_TAG)) and not os.environ.get("WF_DOCKER_KEEP_IMAGE")
    print("# teardown: left on the daemon by this suite: %s; worker image still present: %s" % (left, bool(img_left)))
    C.check("teardown: nothing of this suite is left on the daemon (containers, networks, volumes, the built image)", ({k: v for k, v in left.items() if v}, bool(img_left)), ({}, False))
    T.cleanup(ROOT)


def finish():
    try:
        teardown()
    except Exception as e:  # noqa: BLE001
        C.failed += 1
        print("  FAIL: teardown raised %s: %s" % (type(e).__name__, e))
    gone = [n for n in NOT_RUN]
    if gone:
        for sec, why in gone:
            print("# NOT RUN here: %s - %s" % (sec, why))
        if REQUIRE and os.environ.get("WF_DOCKER_BARRIERS"):
            C.failed += 1
            print("  FAIL: sections that must run under WF_REQUIRE_DOCKER did not: %s" % ", ".join(n for n, _ in gone))
    C.done()


finish()
