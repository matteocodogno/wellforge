"""Cases for forgenode.imagestore, run by forgenode-services.test.py (`run(C)`; a module, not a suite of its own, so the CI
job that runs forgenode-services runs these too): the node runtime's classic image store (WF-008C amendment of WF-008B, operator decision
2026-12-14, specs/20261211-controlled-egress/decisions.md "Docker image-store compatibility", integration.md §7.16).

Docker-free: fake `/info` answers (the shapes Docker 29 reports for the classic store and for the containerd image store),
a fake client for `observe`, and the forgeworker fake daemon (a real unix-socket transport) for one end-to-end read. The
install, verify, doctor and service enforcement are pinned in their own suites (forgenode-install, -doctor, -service,
-services, -installed-acceptance).

NEGATIVE CONTROL: at 926cf07 `forgenode.imagestore` does not exist (no effective-store check anywhere), so forgenode-services
fails at this module's import.
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgenode-services.test.py
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402
import forgeworker_testlib as WT  # noqa: E402

from forgenode import imagestore as IS  # noqa: E402
from forgenode.errors import CODES  # noqa: E402


def run(C):

    # what Docker 29.10.2 reports (docker info / GET /info), per store
    CLASSIC = {"Driver": "overlay2", "ServerVersion": "29.10.2",
               "DriverStatus": [["Backing Filesystem", "extfs"], ["Supports d_type", "true"], ["Using metacopy", "false"],
                                ["Native Overlay Diff", "true"], ["userxattr", "true"]]}
    CONTAINERD = {"Driver": "overlayfs", "ServerVersion": "29.10.2", "DriverStatus": [["driver-type", "io.containerd.snapshotter.v1"]]}

    # ── the closed codes ────────────────────────────────────────────────────────────────────────────────
    C.true("both codes are node codes", {"image_store_unsupported", "image_store_migration_required"} <= CODES)

    # ── classify: only the classic store, nothing assumed ───────────────────────────────────────────────
    C.check("classic overlay2 is accepted", IS.classify(CLASSIC), None)
    C.check("classic overlay2 with an empty DriverStatus is accepted", IS.classify(dict(CLASSIC, DriverStatus=[])), None)
    for desc, info, reason in [
            ("the containerd image store (overlayfs + driver-type)", CONTAINERD, "containerd_snapshotter"),
            ("overlayfs without a DriverStatus row", dict(CONTAINERD, DriverStatus=[]), "containerd_snapshotter"),
            ("overlay2 whose DriverStatus has a driver-type row", dict(CLASSIC, DriverStatus=[["driver-type", "x"]]),
             "containerd_snapshotter"),
            ("overlay2 whose DriverStatus has a Driver-Type row (case)", dict(CLASSIC, DriverStatus=[[" Driver-Type", "x"]]),
             "containerd_snapshotter"),
            ("overlay2 whose DriverStatus names the snapshotter in a value",
             dict(CLASSIC, DriverStatus=[["Storage", "io.containerd.snapshotter.v1.overlayfs"]]), "containerd_snapshotter"),
            ("another classic driver (vfs: a silent fallback)", dict(CLASSIC, Driver="vfs", DriverStatus=[]), "driver_unsupported"),
            ("fuse-overlayfs (a rootless fallback)", dict(CLASSIC, Driver="fuse-overlayfs", DriverStatus=[]), "driver_unsupported"),
            ("no Driver", {"DriverStatus": []}, "driver_missing"),
            ("an empty Driver", dict(CLASSIC, Driver=""), "driver_missing"),
            ("a non-string Driver", dict(CLASSIC, Driver=2), "driver_missing"),
            ("no DriverStatus", {"Driver": "overlay2"}, "driver_status_missing"),
            ("a DriverStatus that is not a list", dict(CLASSIC, DriverStatus={"a": "b"}), "driver_status_malformed"),
            ("a DriverStatus row of three", dict(CLASSIC, DriverStatus=[["a", "b", "c"]]), "driver_status_malformed"),
            ("a DriverStatus row with a number", dict(CLASSIC, DriverStatus=[["a", 1]]), "driver_status_malformed"),
            ("an answer that is not an object", ["overlay2"], "info_malformed"),
            ("no answer", None, "info_malformed")]:
        C.check("classify refuses %s (%s)" % (desc, reason), IS.classify(info), reason)

    # ── require: the one decision install, doctor and the service share ─────────────────────────────────
    C.true("require(classic) -> a summary naming overlay2", "overlay2" in IS.require(dict(CLASSIC, reachable=True)))
    for desc, obs, reason in [("containerd", dict(CONTAINERD, reachable=True), "containerd_snapshotter"),
                              ("unreachable", {"reachable": False, "error": "connect_failed"}, "daemon_unreachable"),
                              ("unreachable with an odd error word", {"reachable": False, "error": "Bad Word!"}, "daemon_unreachable"),
                              ("not a dict", "overlay2", "info_malformed")]:
        e = C.raises("require refuses %s" % desc, "image_store_unsupported", lambda: IS.require(obs))
        C.check("... reason %s (%s)" % (reason, desc), e and e.detail.get("reason"), reason)
        C.true("... the action names the classic store, verify and the runtime restart (%s)" % desc,
               bool(e) and "classic image store" in e.action and "forge-node verify" in e.action
               and "restart wellforge-docker.service" in e.action)
    e = C.raises("an unprintable driver is not echoed", "image_store_unsupported",
                 lambda: IS.require({"reachable": True, "Driver": "x\ny", "DriverStatus": []}))
    C.check("... it is named <unprintable>", e and e.detail.get("driver"), "<unprintable>")
    e = C.raises("an odd error word is not echoed", "image_store_unsupported",
                 lambda: IS.require({"reachable": False, "error": "Bad Word!"}))
    C.check("... cause unknown", e and e.detail.get("cause"), "unknown")

    # ── the daemon configuration ────────────────────────────────────────────────────────────────────────
    C.check("the configuration disables the containerd snapshotter and pins overlay2", json.loads(IS.daemon_config_bytes()),
            {"features": {"containerd-snapshotter": False}, "storage-driver": "overlay2"})
    C.check("deterministic bytes", IS.daemon_config_bytes(), IS.daemon_config_bytes())
    C.check("the digest is the bytes' sha256", IS.daemon_config_sha256(), __import__("hashlib").sha256(IS.daemon_config_bytes()).hexdigest())
    C.check("the dockerd argument", IS.config_arg("/etc/wellforge/docker-daemon.json"), "--config-file=/etc/wellforge/docker-daemon.json")
    C.true("the configuration sets no data root, host or socket (the rootless defaults stay)",
           not {"data-root", "hosts", "exec-root", "group"} & set(json.loads(IS.daemon_config_bytes())))


    # ── observe: verbatim copy, read-only operations ────────────────────────────────────────────────────
    class FakeClient:
        def __init__(self, info, df=None, nets=None, fail=None):
            self.daemon = None
            self._info, self._df, self._nets, self.fail, self.ops = info, df, nets, fail, []

        def negotiate(self):
            self.ops.append("negotiate")
            if self.fail == "negotiate":
                raise WT_ERR
            self.daemon = {"ApiVersion": "1.52"}

        def info(self):
            self.ops.append("info")
            return self._info

        def system_df_volumes(self):
            self.ops.append("df")
            if self.fail == "df":
                raise WT_ERR
            return self._df

        def network_list(self):
            self.ops.append("networks")
            return self._nets


    from forgeworker.errors import WorkerError  # noqa: E402
    WT_ERR = WorkerError("backend_unavailable", "down", {"reason": "connect_failed"})
    fc = FakeClient(dict(CLASSIC, Images=2, Containers=1, ID="d1"))
    C.check("observe copies only the fields the check reads, verbatim", IS.observe(fc),
            {"reachable": True, "Driver": "overlay2", "DriverStatus": CLASSIC["DriverStatus"], "ServerVersion": "29.10.2"})
    C.check("observe negotiates, then reads /info, nothing else", fc.ops, ["negotiate", "info"])
    fc = FakeClient({"ID": "d1"})
    C.check("observe never defaults a missing field (then require refuses it)", IS.observe(fc), {"reachable": True})
    C.check("an unreachable daemon is an observation, never an exception", IS.observe(FakeClient(CLASSIC, fail="negotiate")),
            {"reachable": False, "error": "connect_failed"})
    fc = FakeClient(dict(CONTAINERD, Images=3, Containers=0), df={"Volumes": [{"Name": "v"}]},
                    nets=[{"Name": "bridge"}, {"Name": "host"}, {"Name": "none"}, {"Name": "wf-x"}])
    o = IS.observe(fc, resources=True)
    C.check("observe(resources) counts images, containers, volumes and the non-default networks",
            (o["images"], o["containers"], o["volumes"], o["networks"]), (3, 0, 1, ["wf-x"]))
    C.check("... with read-only operations only", fc.ops, ["negotiate", "info", "df", "networks"])
    o = IS.observe(FakeClient(dict(CONTAINERD, Images=0, Containers=0), df={"Volumes": None}, nets=[{"Name": "bridge"}]),
                   resources=True)
    C.check("a null volume list is zero volumes", (o["volumes"], o["networks"]), (0, []))
    o = IS.observe(FakeClient(dict(CONTAINERD, Images=0, Containers=0), df={"Volumes": "x"}, nets="x"), resources=True)
    C.check("malformed volume and network lists are unknown, never zero", (o["volumes"], o["networks"]), (None, None))
    C.check("a failing resource read makes the daemon not inspectable",
            IS.observe(FakeClient(dict(CONTAINERD), fail="df"), resources=True)["reachable"], False)

    # ── probe: as the service identity, bounded retry ───────────────────────────────────────────────────
    seen = []
    obs_seq = [{"reachable": False, "error": "connect_failed"}, {"reachable": False, "error": "connect_failed"},
               dict(CLASSIC, reachable=True)]


    def as_service(uid, gid, fn):
        seen.append((uid, gid))
        return obs_seq.pop(0)


    t = [0.0]
    o = IS.probe("/run/user/401/docker.sock", 401, 401, euid=0, wait_s=10, poll_s=1, as_service=as_service,
                 clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    C.check("probe as root: through the service-identity child, retried until the daemon answers",
            (o["Driver"], seen), ("overlay2", [(401, 401)] * 3))
    seen.clear()
    obs_seq[:] = [{"reachable": False, "error": "connect_failed"}] * 20
    t[0] = 0.0
    o = IS.probe("/s", 401, 401, euid=0, wait_s=3, poll_s=1, as_service=as_service, clock=lambda: t[0],
                 sleep=lambda s: t.__setitem__(0, t[0] + s))
    C.check("probe is bounded: an unreachable daemon is returned after wait_s", (o["reachable"], len(seen)), (False, 4))
    seen.clear()
    o = IS.probe("/s", 401, 401, euid=401, as_service=as_service,
                 client_factory=lambda p: FakeClient(dict(CLASSIC)))
    C.check("probe as the service uid: directly, no child", (o["reachable"], seen), (True, []))
    o = IS.observe_socket("/nonexistent/docker.sock")
    C.check("a socket that cannot be used is an unreachable observation (the real client's socket checks)",
            (o["reachable"], o["error"]), (False, "missing"))

    # the real transport: forgeworker's fake daemon answering /info as Docker 29 does for each store
    import fakedocker as FD  # noqa: E402

    SOCKROOT = os.path.realpath(tempfile.mkdtemp(prefix="fis", dir="/tmp"))
    os.chmod(SOCKROOT, 0o700)
    fakes = []
    try:
        for desc, body, want in [("classic", CLASSIC, None), ("containerd", CONTAINERD, "containerd_snapshotter")]:
            f = FD.FakeDocker(os.path.join(SOCKROOT, "s%d" % len(fakes)))
            f.start()
            fakes.append(f)
            data = json.dumps(dict(body, ID="fake-daemon-0001")).encode()
            f.script("GET", r"^/info$", FD.raw(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"
                                               % (len(data), data)))
            o = IS.observe_socket(f.path, client_factory=lambda p: WT.docker_client(p))
            C.check("over a real unix socket (%s): the effective store is classified from the daemon's answer" % desc,
                    (o["reachable"], IS.classify(o)), (True, want))
            C.true("... with GET /_ping, /version and /info only (%s)" % desc,
                   {r["path"] for r in f.requests} <= {"/_ping", "/version", "/info"})
    finally:
        for f in fakes:
            f.stop()
        T.cleanup(SOCKROOT)

    # ── preflight_decision: existing nodes are never switched silently ──────────────────────────────────
    EMPTY = {"images": 0, "containers": 0, "volumes": 0, "networks": []}
    C.check("an absent runtime data root is a fresh node", IS.preflight_decision("absent", False, None), "fresh")
    C.check("an empty runtime data root is a fresh node", IS.preflight_decision("empty", False, None), "fresh")
    C.check("an existing runtime already switched (the root-owned configuration is this release's): proceed",
            IS.preflight_decision("present", True, None), "classic_configured")
    C.check("an existing runtime that already runs the classic store: proceed, nothing stopped",
            IS.preflight_decision("present", False, dict(CLASSIC, reachable=True, images=4, containers=1, volumes=2, networks=["x"])),
            "classic_running")
    C.check("an EMPTY existing runtime under the containerd store: switched",
            IS.preflight_decision("present", False, dict(CONTAINERD, reachable=True, **EMPTY)), "switch_empty")
    for desc, state, obs, reason in [
            ("holds images", "present", dict(CONTAINERD, reachable=True, **dict(EMPTY, images=1)), "runtime_not_empty"),
            ("holds a container", "present", dict(CONTAINERD, reachable=True, **dict(EMPTY, containers=1)), "runtime_not_empty"),
            ("holds a volume", "present", dict(CONTAINERD, reachable=True, **dict(EMPTY, volumes=1)), "runtime_not_empty"),
            ("holds a network", "present", dict(CONTAINERD, reachable=True, **dict(EMPTY, networks=["n"])), "runtime_not_empty"),
            ("cannot be counted", "present", dict(CONTAINERD, reachable=True, images=0), "resources_unknown"),
            ("does not answer", "present", {"reachable": False, "error": "connect_failed"}, "runtime_not_inspectable"),
            ("was not asked", "present", None, "runtime_not_inspectable"),
            ("has an unknown data-root state", "weird", None, "runtime_not_inspectable"),
            ("answers malformed (no DriverStatus) with images", "present",
             {"reachable": True, "Driver": "overlay2", "images": 2, "containers": 0, "volumes": 0, "networks": []},
             "runtime_not_empty")]:
        e = C.raises("an existing runtime that %s is refused" % desc, "image_store_migration_required",
                     lambda: IS.preflight_decision(state, False, obs))
        C.check("... reason %s, with the procedure and the action (%s)" % (reason, desc),
                (e.detail.get("reason"), e.detail.get("procedure") == list(IS.MIGRATION_PROCEDURE), "nothing was changed" in e.action)
                if e else None, (reason, True, True))
    e = C.raises("the refusal counts what it found", "image_store_migration_required",
                 lambda: IS.preflight_decision("present", False, dict(CONTAINERD, reachable=True, images=3, containers=1, volumes=0,
                                                                      networks=["a", "b"])))
    C.check("... per kind", e and {k: e.detail.get(k) for k in ("images", "containers", "volumes", "networks", "store")},
            {"images": 3, "containers": 1, "volumes": 0, "networks": 2, "store": "containerd_snapshotter"})
    C.true("the migration procedure never deletes anything automatically and ends with a re-pull",
           "forge-node never deletes" in " ".join(IS.MIGRATION_PROCEDURE) and "image pull" in IS.MIGRATION_PROCEDURE[-1])

    # data_root_state
    D_ = T.make_tmp()
    try:
        C.check("data_root_state: absent", IS.data_root_state(os.path.join(D_, "nope")), "absent")
        os.makedirs(os.path.join(D_, "dr"))
        C.check("data_root_state: empty", IS.data_root_state(os.path.join(D_, "dr")), "empty")
        open(os.path.join(D_, "dr", "x"), "w").close()
        C.check("data_root_state: present", IS.data_root_state(os.path.join(D_, "dr")), "present")
        os.symlink(os.path.join(D_, "nope"), os.path.join(D_, "link"))
        C.check("data_root_state: a link at the leaf is never fresh", IS.data_root_state(os.path.join(D_, "link")), "present")
    finally:
        T.cleanup(D_)
