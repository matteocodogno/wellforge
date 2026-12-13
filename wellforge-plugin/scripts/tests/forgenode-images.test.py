#!/usr/bin/env python3
"""forgenode images (WF-008B T6): pull a worker image by its authorized digest and write the WF-008A provenance record
(plan §1 `images.py`, D5; WF-008A plan §6.1).

Against the WF-008A fake Engine API server (`fakedocker`), extended HERE with the two routes a pull needs (`POST
/images/create` from an in-memory "registry", `GET /images/<name@digest>/json`). Nothing is pulled from a network and no image
is built or executed. Covered: tag and malformed references refused before any request; a pull stream error; a digest the
daemon does not list; provenance labels missing, extra, malformed or different from the pinned definition (the REAL
`adapters/worker-image/definition.json`); the record written in exactly WF-008A's format and accepted by
`forgeworker.images.verify`; a record removed again when WF-008A verification refuses the image; root refused; the endpoint
policy applied to the pull connection.
Run: python3 wellforge-plugin/scripts/tests/forgenode-images.test.py
"""
import json
import os
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402
import fakedocker as FD  # noqa: E402

from forgenode import images as IMG  # noqa: E402
from forgenode.errors import NodeError  # noqa: E402
from forgenode.layout import Layout  # noqa: E402
from forgeworker import dockerapi as D  # noqa: E402
from forgeworker import images as WI  # noqa: E402

C = T.Checker("forgenode-images")
_wd = threading.Timer(300, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

ROOT = T.make_tmp()
SOCKDIR = os.path.realpath(tempfile.mkdtemp(prefix="fni", dir="/tmp"))
os.chmod(SOCKDIR, 0o700)
DEFN_PATH = os.path.join(T.WT.repo_root(), "adapters", "worker-image", "definition.json")
DEFN = WI.load_definition(DEFN_PATH)
NAME = "ghcr.io/wellforge/worker"
DIGEST = "sha256:" + "d" * 64
REF = NAME + "@" + DIGEST
PROV = {"dockerfile_sha256": DEFN.dockerfile_sha256, "base_image_digest": DEFN.base_image_digest,
        "packages": sorted("%s=1.0-synthetic" % p for p in DEFN.packages), "build_time": "2026-12-11T10:00:00Z",
        "builder_node_id": "ci-synthetic-1"}
_n = [0]


def uniq(p="x"):
    _n[0] += 1
    return "%s%d" % (p, _n[0])


class RegistryDocker(FD.FakeDocker):
    """The WF-008A fake daemon plus a pull: `registry[(name, digest)]` is the image a pull of `name@digest` makes local.
    `stream_error` answers the pull with an in-stream error (HTTP 200, as dockerd does)."""

    def __init__(self, path, **kw):
        super().__init__(path, **kw)
        self.registry = {}
        self.stream_error = None

    def publish(self, name=NAME, digest=DIGEST, labels=None, repo_digests=None, **cfg):
        image_id = "sha256:" + os.urandom(32).hex()
        img = {"Id": image_id, "RepoDigests": repo_digests if repo_digests is not None else ["%s@%s" % (name, digest)],
               "Architecture": "arm64", "Os": "linux",
               "Config": {"User": "10001:10001", "Env": ["PATH=/usr/bin"], "Volumes": None,
                          "Labels": dict(WI.labels_for(PROV), **{"org.opencontainers.image.title": "worker"})
                          if labels is None else labels}}
        img["Config"].update(cfg)
        self.registry[(name, digest)] = img
        return image_id

    def _route(self, method, path, version, query, headers, body, entry):
        if method == "POST" and path == "/images/create":
            entry["executed"] = True
            key = ((query.get("fromImage") or [""])[0], (query.get("tag") or [""])[0])
            if self.stream_error:
                return 200, "application/json", (json.dumps({"status": "Pulling"}) + "\r\n" +
                                                 json.dumps({"errorDetail": {"message": self.stream_error},
                                                             "error": self.stream_error}) + "\r\n").encode(), None
            img = self.registry.get(key)
            if img is None:
                return self._err(404, "manifest unknown")
            with self.lock:
                self.images[img["Id"]] = img
            return 200, "application/json", b"".join(json.dumps(m).encode() + b"\r\n" for m in (
                {"status": "Pulling from wellforge/worker", "id": key[1]}, {"status": "Digest: " + key[1]},
                {"status": "Status: Downloaded newer image for %s@%s" % key})), None
        if method == "GET" and path.startswith("/images/") and path.endswith("/json") and "@" in path:
            ref = path[len("/images/"):-len("/json")]
            with self.lock:
                for img in self.images.values():
                    if ref in img.get("RepoDigests") or ():
                        return self._j(200, img)
                    name, _, digest = ref.partition("@")
                    if self.registry.get((name, digest)) is img:   # a daemon answering for the ref with other RepoDigests
                        return self._j(200, img)
            return self._err(404, "No such image: %s" % ref)
        return super()._route(method, path, version, query, headers, body, entry)


def world():
    fake = RegistryDocker(os.path.join(SOCKDIR, uniq("s")))
    fake.start()
    state = os.path.join(ROOT, uniq("state"))
    os.makedirs(state, mode=0o700)
    return fake, state


def client(fake, **kw):
    return T.WT.docker_client(fake.path, **kw)


def err(fn):
    try:
        fn()
    except NodeError as e:
        return e.code, e.detail.get("reason")
    except Exception as e:  # noqa: BLE001
        return type(e).__name__, str(e)
    return None, None


def record_path(state, image_id):
    return WI.provenance_path(state, image_id)


# ── references ───────────────────────────────────────────────────────────────────────────────────────
print("# references")
fake, state = world()
try:
    for ref, reason in (("python:3.12-slim", "tag_ref"), (NAME + ":latest", "tag_ref"), (NAME + ":v1@" + DIGEST, "tag_ref"),
                        (NAME, "bad_ref"), (NAME + "@sha256:" + "d" * 63, "bad_ref"), (NAME + "@sha512:" + "d" * 128, "bad_ref"),
                        ("Worker@" + DIGEST, "bad_ref"), (NAME + "@" + DIGEST.upper(), "bad_ref"), ("../x@" + DIGEST, "bad_ref"),
                        (None, "bad_ref")):
        C.check("refused before any request: %r" % (ref,), err(lambda: IMG.pull(client(fake), ref, state_dir=state, definition=DEFN)),
                ("artifact_unverified", reason))
    C.check("no pull or inspect request was sent for a refused reference", fake.seen("POST"), [])
    C.check("a registry with a port and a nested path is a valid name", IMG.parse_ref("registry.local:5000/a/b-c@" + DIGEST),
            ("registry.local:5000/a/b-c", DIGEST))
    C.check("root is refused (the record belongs to the service identity)",
            err(lambda: IMG.pull(client(fake), REF, state_dir=state, definition=DEFN, euid=0)), ("identity_conflict", "root"))
finally:
    fake.stop()

# ── the pull and the record ──────────────────────────────────────────────────────────────────────────
print("# pull, provenance record, WF-008A verification")
fake, state = world()
try:
    image_id = fake.publish()
    lay = Layout("darwin", root=os.path.join(ROOT, uniq("stage")))
    vi = IMG.pull(client(fake), REF, state_dir=state, definition=DEFN_PATH)
    C.check("the pull returns WF-008A's VerifiedImage for the pulled Id", (type(vi).__name__, vi.image_id), ("VerifiedImage", image_id))
    pulls = fake.seen("POST", r"^/images/create$")
    C.check("one pull, by name and digest tag (the CLI's form), through the pinned API version",
            [(p["query"], p["version"]) for p in pulls], [("fromImage=ghcr.io%2Fwellforge%2Fworker&tag=" + DIGEST.replace(":", "%3A"), "1.43")])
    path = record_path(state, image_id)
    C.check("the record is <state>/images/sha256-<hex>.json", os.path.basename(path), "sha256-%s.json" % image_id.split(":")[1])
    C.check("record 0600, directory 0700", (T.mode(path), T.mode(os.path.dirname(path))), (0o600, 0o700))
    with open(path) as f:
        rec = json.load(f)
    C.check("the record has exactly WF-008A's fields", sorted(rec), sorted(WI.RECORD_KEYS))
    C.check("the record is the labels' provenance plus the Id", rec, dict(PROV, image_id=image_id))
    vc = client(fake)
    vc.negotiate()
    again = WI.verify(vc, image_id, definition=DEFN, state_dir=state, platform=("linux", "arm64"), repo_digest=DIGEST)
    C.check("forgeworker.images.verify accepts the record independently", again.image_id, image_id)
    vi2 = IMG.pull(client(fake), REF, layout=Layout("darwin", root="/nonexistent-root"), state_dir=state, definition=DEFN)
    C.check("a second pull of the same digest is idempotent", (vi2.image_id, os.path.exists(path)), (image_id, True))
    C.check("state_dir defaults to the layout's", lay.state_dir.endswith("/Application Support/WellForge/state"), True)
finally:
    fake.stop()

# ── refusals ─────────────────────────────────────────────────────────────────────────────────────────
print("# refusals")


def refused(desc, want, setup, ref=REF, endpoint=None):
    fake, state = world()
    try:
        image_id = setup(fake)
        c = client(fake)
        if endpoint is not None:          # negotiated through the trusted endpoint, then the policy changes under it
            c.negotiate()
            c.endpoint = endpoint
        got = err(lambda: IMG.pull(c, ref, state_dir=state, definition=DEFN))
        C.check(desc, got, want)
        images_dir = os.path.join(state, "images")
        left = os.listdir(images_dir) if os.path.isdir(images_dir) else []
        C.check("%s: no provenance record is left" % desc, left, [])
        return fake, image_id
    finally:
        fake.stop()


refused("an image the registry does not have", ("artifact_unverified", "pull_failed"), lambda f: None)


def stream_error(f):
    f.publish()
    f.stream_error = "toomanyrequests: rate limited"


refused("an error inside the pull stream (HTTP 200)", ("artifact_unverified", "pull_failed"), stream_error)
refused("the pinned digest is not among RepoDigests", ("artifact_unverified", "repo_digest_missing"),
        lambda f: f.publish(repo_digests=["%s@sha256:%s" % (NAME, "e" * 64)]))
other = dict(WI.labels_for(PROV))
other["org.wellforge.provenance.dockerfile-sha256"] = "f" * 64
refused("a Dockerfile digest that is not the pinned definition's", ("artifact_unverified", "label_mismatch"),
        lambda f: f.publish(labels=other))
other = dict(WI.labels_for(PROV))
other["org.wellforge.provenance.base-image-digest"] = "sha256:" + "0" * 64
refused("a base image digest that is not the pinned definition's", ("artifact_unverified", "label_mismatch"),
        lambda f: f.publish(labels=other))
other = dict(WI.labels_for(dict(PROV, packages=["ca-certificates=1", "curl=8"])))
refused("a package set that is not the pinned definition's", ("artifact_unverified", "label_mismatch"),
        lambda f: f.publish(labels=other))
other = {k: v for k, v in WI.labels_for(PROV).items() if not k.endswith("builder-node-id")}
refused("a missing provenance label", ("artifact_unverified", "label_mismatch"), lambda f: f.publish(labels=other))
other = dict(WI.labels_for(PROV), **{"org.wellforge.provenance.extra": "1"})
refused("an unknown provenance label", ("artifact_unverified", "label_mismatch"), lambda f: f.publish(labels=other))
other = dict(WI.labels_for(PROV), **{"org.wellforge.provenance.packages": "ca-certificates,git"})
refused("packages without versions", ("artifact_unverified", "label_invalid"), lambda f: f.publish(labels=other))
other = dict(WI.labels_for(PROV), **{"org.wellforge.provenance.build-time": " "})
refused("an empty build time", ("artifact_unverified", "label_invalid"), lambda f: f.publish(labels=other))
refused("WF-008A verification refusing the pulled image (root user): the record is removed again",
        ("artifact_unverified", "user_not_nonroot"), lambda f: f.publish(User="0"))
refused("WF-008A verification refusing a credential-like Env name", ("artifact_unverified", "env_credential"),
        lambda f: f.publish(Env=["ANTHROPIC_API_KEY=x"]))
fake, _ = refused("a pull connection whose peer is not on the endpoint allowlist", ("runtime_unavailable", "connect"),
                  lambda f: f.publish(), endpoint=T.WT.peer_policy(peers=[D.TrustedPeer(uid=os.geteuid() + 1)]))
C.check("... no pull reached the daemon", fake.seen("POST"), [])

# ── WF-008C I4: kinds, publication pins (trust order) and provisioning-only registry authentication ──────────
print("# WF-008C kinds, publication pins, registry authentication")
import base64  # noqa: E402
from forgeworker import egress as WE  # noqa: E402
EDEF_PATH = os.path.join(T.WT.repo_root(), "adapters", "egress-image", "definition.json")
EDEF = WI.load_definition(EDEF_PATH)
ENAME = "ghcr.io/example/wellforge-wf008c-egress"
EDIGEST = "sha256:" + "e" * 64
EREF = ENAME + "@" + EDIGEST
EPROV = {"dockerfile_sha256": EDEF.dockerfile_sha256, "base_image_digest": EDEF.base_image_digest,
         "packages": sorted("%s=1.0-synthetic" % p for p in EDEF.packages), "build_time": "2026-12-13T10:00:00Z",
         "builder_node_id": "gha-arm64-synthetic"}
TOKEN = "ghp_" + "Zq9" * 12                                   # synthetic: never a real registry token


def epublish(fake, **over):
    iid = fake.publish(name=ENAME, digest=EDIGEST, labels=WI.labels_for(EPROV), User="10002:10002")
    fake.registry[(ENAME, EDIGEST)].update(over)
    return iid


def epin(iid, **over):
    return dict({"repository": ENAME, "platform": "linux/arm64", "manifest_digest": EDIGEST, "image_id": iid}, **over)


def elib(pin):
    return dict(WE.ENFORCEMENT_IMAGE, published=pin)


C.check("the library pin carries a publication field (None until the authorized publication)",
        "published" in WE.ENFORCEMENT_IMAGE, True)
C.check("the release definition of the enforcement image equals the library pin",
        (EDEF.dockerfile_sha256, EDEF.base_image_digest, tuple(EDEF.packages)),
        (WE.ENFORCEMENT_IMAGE["dockerfile_sha256"], WE.ENFORCEMENT_IMAGE["base_image_digest"], WE.ENFORCEMENT_IMAGE["packages"]))
fake, state = world()
try:
    iid = epublish(fake)
    C.check("enforcement without a library publication pin: refused before any request",
            err(lambda: IMG.pull(client(fake), EREF, state_dir=state, definition=EDEF, kind="enforcement",
                                 library=dict(WE.ENFORCEMENT_IMAGE, published=None))), ("artifact_unverified", "unpublished"))
    C.check("history-verifier without a publication pin: refused", err(lambda: IMG.pull(
        client(fake), EREF, state_dir=state, definition=EDEF, kind="history-verifier")), ("artifact_unverified", "unpublished"))
    C.check("an unknown kind is refused", err(lambda: IMG.pull(client(fake), EREF, state_dir=state, definition=EDEF, kind="relay")),
            ("artifact_unverified", "kind_unknown"))
    C.check("anchor 1: another digest than the pinned platform manifest is refused before any request",
            err(lambda: IMG.pull(client(fake), ENAME + "@sha256:" + "f" * 64, state_dir=state, definition=EDEF,
                                 kind="enforcement", library=elib(epin(iid)))), ("artifact_unverified", "pin_mismatch"))
    C.check("anchor 1: another repository is refused before any request",
            err(lambda: IMG.pull(client(fake), "ghcr.io/example/other@" + EDIGEST, state_dir=state, definition=EDEF,
                                 kind="enforcement", library=elib(epin(iid)))), ("artifact_unverified", "pin_mismatch"))
    C.check("the worker definition offered as the enforcement image: refused (library pin authoritative)",
            err(lambda: IMG.pull(client(fake), EREF, state_dir=state, definition=DEFN, kind="enforcement",
                                 library=elib(epin(iid)))), ("artifact_unverified", "definition_mismatch"))
    C.check("a definition publication pin that differs from the library's: refused",
            err(lambda: IMG.pull(client(fake), EREF, state_dir=state, definition=EDEF, kind="enforcement",
                                 published=epin("sha256:" + "0" * 64), library=elib(epin(iid)))), ("artifact_unverified", "pin_mismatch"))
    C.check("no request reached the daemon for any refusal above", fake.seen("POST"), [])
    vi = IMG.pull(client(fake), EREF, state_dir=state, definition=EDEF_PATH, kind="enforcement", library=elib(epin(iid)))
    C.check("the pinned enforcement image is pulled, recorded and verified (uid 10002)", (vi.image_id, vi.user), (iid, "10002:10002"))
    q = fake.seen("POST", r"^/images/create$")[-1]["query"]
    C.check("the pull names the pinned platform", "platform=linux%2Farm64" in q, True)
    C.check("an anonymous pull sends no registry credential", "x-registry-auth" in fake.seen("POST")[-1]["headers"], False)
finally:
    fake.stop()

for desc, over, reason in (("anchor 2: the daemon's image Id is not the pinned Id", {"image_id": "sha256:" + "0" * 64}, "image_id_mismatch"),):
    fake, state = world()
    try:
        iid = epublish(fake)
        C.check(desc, err(lambda: IMG.pull(client(fake), EREF, state_dir=state, definition=EDEF, kind="enforcement",
                                           library=elib(epin(iid, **over)))), ("artifact_unverified", reason))
        C.check("%s: no record is written" % desc, os.path.isdir(os.path.join(state, "images")) and os.listdir(os.path.join(state, "images")), False)
    finally:
        fake.stop()
fake, state = world()
try:
    iid = epublish(fake, Architecture="amd64")
    C.check("anchor 2: an image of another platform than the pin is refused before any record",
            err(lambda: IMG.pull(client(fake), EREF, state_dir=state, definition=EDEF, kind="enforcement", library=elib(epin(iid)))),
            ("artifact_unverified", "platform_mismatch"))
    C.check("... no record", os.path.isdir(os.path.join(state, "images")) and os.listdir(os.path.join(state, "images")), False)
finally:
    fake.stop()
fake, state = world()
try:
    iid = epublish(fake, Config={"User": "10002:10002", "Env": ["PATH=/usr/bin"], "Volumes": None,
                                 "Labels": WI.labels_for(dict(EPROV, dockerfile_sha256="f" * 64))})
    C.check("anchor 3: right digest and Id, provenance of another definition: refused, nothing recorded",
            (err(lambda: IMG.pull(client(fake), EREF, state_dir=state, definition=EDEF, kind="enforcement", library=elib(epin(iid)))),
             os.path.isdir(os.path.join(state, "images")) and os.listdir(os.path.join(state, "images"))),
            (("artifact_unverified", "label_mismatch"), False))
finally:
    fake.stop()

for desc, pin in [("a tag in the repository", epin("sha256:" + "1" * 64, repository=ENAME + ":latest")),
                  ("no registry domain", epin("sha256:" + "1" * 64, repository="example/enforcement")),
                  ("another platform", epin("sha256:" + "1" * 64, platform="linux/amd64")),
                  ("the Id equal to the digest", epin(EDIGEST)),
                  ("an extra key", dict(epin("sha256:" + "1" * 64), tag="v1")),
                  ("a short Id", epin("sha256:" + "1" * 63))]:
    C.check("a publication pin with %s is refused" % desc, err(lambda p=pin: IMG.check_published(p)), ("artifact_unverified", "pin_invalid"))

# WF-008C amendment I13-P1: a gate-runtime image (history verifier, the published worker) carries the gate runtime digest as a
# label, the publication pin records it, the node's record keeps it; the runner compares it with its own (forgeworker)
HDEF_PATH = os.path.join(T.WT.repo_root(), "adapters", "history-verifier-image", "definition.json")
HDEF = WI.load_definition(HDEF_PATH)
HNAME = "ghcr.io/example/wellforge-wf008c-history-verifier"
HDIGEST = "sha256:" + "7" * 64
HREF = HNAME + "@" + HDIGEST
GRT = "9" * 64
HPROV = {"dockerfile_sha256": HDEF.dockerfile_sha256, "base_image_digest": HDEF.base_image_digest,
         "packages": sorted("%s=1.0-synthetic" % p for p in HDEF.packages), "build_time": "2026-12-13T10:00:00Z",
         "builder_node_id": "gha-arm64-synthetic", "gate_runtime_sha256": GRT}


def hpin(iid, **over):
    return dict({"repository": HNAME, "platform": "linux/arm64", "manifest_digest": HDIGEST, "image_id": iid,
                 "gate_runtime_sha256": GRT}, **over)


C.check("the history-verifier definition is a gate-runtime definition", HDEF.gate_runtime, True)
fake, state = world()
try:
    iid = fake.publish(name=HNAME, digest=HDIGEST, labels=WI.labels_for(HPROV))
    vi = IMG.pull(client(fake), HREF, state_dir=state, definition=HDEF_PATH, kind="history-verifier", published=hpin(iid))
    with open(record_path(state, iid)) as f:
        rec = json.load(f)
    C.check("a gate-runtime image whose label equals the publication pin is pulled; the record keeps the digest",
            (vi.image_id, vi.provenance["gate_runtime_sha256"], rec["gate_runtime_sha256"]), (iid, GRT, GRT))
finally:
    fake.stop()
for desc, labels, pin_over, reason in (
        ("the label differs from the publication pin", dict(HPROV, gate_runtime_sha256="8" * 64), {}, "gate_runtime_mismatch"),
        ("the publication pin of a gate-runtime image lacks the digest", HPROV, {"gate_runtime_sha256": None}, "gate_runtime_mismatch"),
        ("the image carries no gate-runtime label", {k: v for k, v in HPROV.items() if k != "gate_runtime_sha256"}, {}, "label_mismatch"),
        ("a malformed gate-runtime label", dict(HPROV, gate_runtime_sha256="x" * 64), {}, "label_invalid")):
    fake, state = world()
    try:
        iid = fake.publish(name=HNAME, digest=HDIGEST, labels=WI.labels_for(labels))
        pin = hpin(iid, **pin_over)
        if pin.get("gate_runtime_sha256") is None:
            pin.pop("gate_runtime_sha256")
        got = err(lambda: IMG.pull(client(fake), HREF, state_dir=state, definition=HDEF, kind="history-verifier", published=pin))
        C.check("gate runtime: %s is refused, nothing recorded" % desc,
                (got, os.path.isdir(os.path.join(state, "images")) and os.listdir(os.path.join(state, "images"))),
                (("artifact_unverified", reason), False))
    finally:
        fake.stop()
fake, state = world()
try:
    iid = epublish(fake)
    C.check("a gate runtime digest in the pin of an image without the gate runtime is refused",
            err(lambda: IMG.pull(client(fake), EREF, state_dir=state, definition=EDEF, kind="enforcement",
                                 library=elib(epin(iid, gate_runtime_sha256=GRT)))), ("artifact_unverified", "pin_invalid"))
finally:
    fake.stop()
C.check("a publication pin with a malformed gate runtime digest is refused",
        err(lambda: IMG.check_published(hpin("sha256:" + "1" * 64, gate_runtime_sha256="sha256:" + GRT))), ("artifact_unverified", "pin_invalid"))
C.check("a publication pin with a gate runtime digest is well-formed", IMG.check_published(hpin("sha256:" + "1" * 64))["gate_runtime_sha256"], GRT)

# provisioning-only registry authentication: one header on one request, never stored, never echoed
fake, state = world()
try:
    iid = epublish(fake)
    env_before = dict(os.environ)
    vi = IMG.pull(client(fake), EREF, state_dir=state, definition=EDEF, kind="enforcement", library=elib(epin(iid)),
                  registry_auth=("wellforge-provisioner", TOKEN))
    creates = fake.seen("POST", r"^/images/create$")
    auth = json.loads(base64.urlsafe_b64decode(creates[-1]["headers"]["x-registry-auth"]))
    C.check("the pull request carries X-Registry-Auth for the reference's own registry",
            auth, {"username": "wellforge-provisioner", "password": TOKEN, "serveraddress": "ghcr.io"})
    others = [e for e in fake.seen() if e is not creates[-1]]
    C.check("no other request carries a credential (inspect, version, ...)",
            [e["path"] for e in others if "x-registry-auth" in e["headers"] or TOKEN in json.dumps(e["headers"])], [])
    leaked = []
    for d, _, names in os.walk(state):
        for n in names:
            with open(os.path.join(d, n), "rb") as f:
                if TOKEN.encode() in f.read():
                    leaked.append(n)
    C.check("the token is in no file of the state (the provenance record included)", leaked, [])
    C.check("no Docker configuration was created anywhere in the state", [n for _, _, ns in os.walk(state) for n in ns
                                                                       if n == "config.json"], [])
    C.check("the environment is unchanged (no DOCKER_CONFIG, no token)", (dict(os.environ) == env_before,
            any(TOKEN in v for v in os.environ.values())), (True, False))
    C.check("the result carries no credential", TOKEN in repr(vi.__dict__) if hasattr(vi, "__dict__") else TOKEN in repr(vi), False)
finally:
    fake.stop()
fake, state = world()
try:
    epublish(fake)
    fake.stream_error = "denied: token %s is not authorized" % TOKEN
    try:
        IMG.pull(client(fake), EREF, state_dir=state, definition=EDEF, kind="enforcement",
                 library=elib(epin(fake.registry[(ENAME, EDIGEST)]["Id"])), registry_auth=("u", TOKEN))
        e = None
    except NodeError as x:
        e = x
    C.check("a daemon message echoing the token is redacted in the refusal",
            (e is not None and e.detail.get("reason"), TOKEN in json.dumps(e.to_dict()) if e else True,
             "[redacted]" in json.dumps(e.to_dict()) if e else False), ("pull_failed", False, True))
finally:
    fake.stop()
for desc, auth, ref, reason in [("a token with whitespace", ("u", "a b"), EREF, "auth_invalid"),
                                ("an empty username", ("", TOKEN), EREF, "auth_invalid"),
                                ("a list instead of a pair", ["u", TOKEN], EREF, "auth_invalid"),
                                ("a reference without its registry", ("u", TOKEN), "example/worker@" + DIGEST, "auth_registry")]:
    fake, state = world()
    try:
        fake.publish()
        C.check("registry authentication refuses %s, before any request" % desc,
                (err(lambda a=auth, r=ref: IMG.pull(client(fake), r, state_dir=state, definition=DEFN, registry_auth=a)),
                 fake.seen("POST")), ((("artifact_unverified", reason)), []))
    finally:
        fake.stop()

# ── adopt: an image the daemon already holds (WF-008C integration CI: no registry credential while tests run) ──
print("# adopt")
fake, state = world()
try:
    iid = epublish(fake)
    C.check("adopt: an image the daemon does not hold is image_missing, nothing recorded, nothing pulled",
            (err(lambda: IMG.adopt(client(fake), EREF, state_dir=state, definition=EDEF, kind="enforcement",
                                   library=elib(epin(iid)))), fake.seen("POST"),
             os.path.isdir(os.path.join(state, "images")) and os.listdir(os.path.join(state, "images"))),
            (("artifact_unverified", "image_missing"), [], False))
    n0 = len(fake.seen())
    C.check("adopt: the pin anchors hold before any request (another digest, no library publication)",
            (err(lambda: IMG.adopt(client(fake), ENAME + "@sha256:" + "f" * 64, state_dir=state, definition=EDEF,
                                   kind="enforcement", library=elib(epin(iid)))),
             err(lambda: IMG.adopt(client(fake), EREF, state_dir=state, definition=EDEF, kind="enforcement",
                                   library=dict(WE.ENFORCEMENT_IMAGE, published=None))), len(fake.seen()) - n0),
            (("artifact_unverified", "pin_mismatch"), ("artifact_unverified", "unpublished"), 0))
    C.check("adopt: refused as root, like a pull", err(lambda: IMG.adopt(client(fake), EREF, state_dir=state, definition=EDEF,
                                                                         kind="enforcement", euid=0, library=elib(epin(iid)))),
            ("identity_conflict", "root"))
    with fake.lock:
        fake.images[iid] = fake.registry[(ENAME, EDIGEST)]       # `docker pull <repository>@<digest>` happened outside
    C.check("adopt: a present image whose Id is not the pin's is refused before any record",
            (err(lambda: IMG.adopt(client(fake), EREF, state_dir=state, definition=EDEF, kind="enforcement",
                                   library=elib(epin("sha256:" + "0" * 64)))), os.path.exists(record_path(state, iid))),
            (("artifact_unverified", "image_id_mismatch"), False))
    vi = IMG.adopt(client(fake), EREF, state_dir=state, definition=EDEF_PATH, kind="enforcement", library=elib(epin(iid)))
    C.check("adopt: the present pinned image is recorded and verified exactly as a pull records it, and nothing was pulled",
            (vi.image_id, vi.user, os.path.exists(record_path(state, iid)), fake.seen("POST")),
            (iid, "10002:10002", True, []))
finally:
    fake.stop()
fake, state = world()
try:
    iid = fake.publish(name=HNAME, digest=HDIGEST, labels=WI.labels_for(dict(HPROV, gate_runtime_sha256="8" * 64)))
    with fake.lock:
        fake.images[iid] = fake.registry[(HNAME, HDIGEST)]
    C.check("adopt: a gate-runtime label that differs from the publication pin is refused, nothing recorded",
            (err(lambda: IMG.adopt(client(fake), HREF, state_dir=state, definition=HDEF, kind="history-verifier",
                                   published=hpin(iid))), os.path.exists(record_path(state, iid))),
            (("artifact_unverified", "gate_runtime_mismatch"), False))
finally:
    fake.stop()

# integration.md §7.6: the published worker (kind `worker`) is the harness-free gate-runtime image; worker-claude is never
# pulled or adopted from a registry
GDEF_PATH = os.path.join(T.WT.repo_root(), "adapters", "worker-image-gate", "definition.json")
GDEF = WI.load_definition(GDEF_PATH)
GNAME = "ghcr.io/example/wellforge-wf008c-worker"
GDIGEST = "sha256:" + "6" * 64
GREF = GNAME + "@" + GDIGEST
GPROV = {"dockerfile_sha256": GDEF.dockerfile_sha256, "base_image_digest": GDEF.base_image_digest,
         "packages": sorted("%s=1.0-synthetic" % p for p in GDEF.packages), "build_time": "2026-12-13T10:00:00Z",
         "builder_node_id": "gha-arm64-synthetic", "gate_runtime_sha256": GRT}


def gpin(iid, **over):
    return dict({"repository": GNAME, "platform": "linux/arm64", "manifest_digest": GDIGEST, "image_id": iid,
                 "gate_runtime_sha256": GRT}, **over)


C.check("the kind `worker` is the published worker: worker-image-gate, a gate-runtime definition, no harness",
        (IMG.KINDS["worker"][0], GDEF.gate_runtime, os.path.exists(os.path.join(os.path.dirname(GDEF_PATH), "harness.lock.json"))),
        ("worker-image-gate/definition.json", True, False))
fake, state = world()
try:
    iid = fake.publish(name=GNAME, digest=GDIGEST, labels=WI.labels_for(GPROV))
    vi = IMG.pull(client(fake), GREF, state_dir=state, definition=GDEF_PATH, kind="worker", published=gpin(iid))
    C.check("the published worker whose gate label equals its publication pin is pulled; the record keeps the digest",
            (vi.image_id, vi.provenance["gate_runtime_sha256"]), (iid, GRT))
finally:
    fake.stop()
for desc, defn, pin_over, labels, reason in (
        ("a worker pin without gate_runtime_sha256", GDEF, {"gate_runtime_sha256": None}, GPROV, "pin_invalid"),
        ("a worker pin honoured against a definition without the gate runtime (WF-008B's local worker)", DEFN, {}, PROV,
         "definition_mismatch"),
        ("a worker whose gate label differs from its pin", GDEF, {}, dict(GPROV, gate_runtime_sha256="8" * 64), "gate_runtime_mismatch"),
        ("a worker image without the gate label", GDEF, {}, {k: v for k, v in GPROV.items() if k != "gate_runtime_sha256"},
         "label_mismatch")):
    fake, state = world()
    try:
        iid = fake.publish(name=GNAME, digest=GDIGEST, labels=WI.labels_for(labels))
        pin = gpin(iid, **pin_over)
        if pin.get("gate_runtime_sha256") is None:
            pin.pop("gate_runtime_sha256")
        got = err(lambda: IMG.pull(client(fake), GREF, state_dir=state, definition=defn, kind="worker", published=pin))
        early = reason in ("pin_invalid", "definition_mismatch")
        C.check("published worker: %s is refused%s, nothing recorded" % (desc, " before any request" if early else ""),
                (got, os.path.isdir(os.path.join(state, "images")) and os.listdir(os.path.join(state, "images")),
                 bool(fake.seen("POST")) if early else None),
                (("artifact_unverified", reason), False, False if early else None))
    finally:
        fake.stop()
fake, state = world()
try:
    iid = fake.publish()
    vi = IMG.pull(client(fake), REF, state_dir=state, definition=DEFN_PATH)
    C.check("without a publication pin, kind `worker` still verifies WF-008B's locally built worker (no gate rule applies)",
            vi.image_id, iid)
finally:
    fake.stop()
CDEF_PATH = os.path.join(T.WT.repo_root(), "adapters", "worker-image-claude", "definition.json")
fake, state = world()
try:
    iid = fake.publish(name=GNAME, digest=GDIGEST, labels=WI.labels_for(GPROV))
    for op in ("pull", "adopt"):
        for pin in (None, gpin(iid)):
            got = err(lambda op=op, pin=pin: getattr(IMG, op)(client(fake), GREF, state_dir=state, definition=CDEF_PATH,
                                                             kind="worker-claude", published=pin))
            C.check("worker-claude is never %s from a registry (%s): not_published, before any request" %
                    ("pulled" if op == "pull" else "adopted", "with a pin" if pin else "without a pin"),
                    (got, fake.seen("POST"), fake.seen("GET", r"/images/")), (("artifact_unverified", "not_published"), [], []))
finally:
    fake.stop()
try:
    IMG.adopt(None, GREF, state_dir=ROOT, definition=CDEF_PATH, kind="worker-claude", euid=1)
    _msg = ""
except NodeError as e:
    _msg = e.message
C.check("the worker-claude refusal says why (never from a registry; the binary is not redistributed; built on the node)",
        all(w in _msg for w in ("never pulled or adopted from a registry", "not redistributed", "built on the node")), True)

T.cleanup(SOCKDIR)
T.cleanup(ROOT)
C.done()
