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

T.cleanup(SOCKDIR)
T.cleanup(ROOT)
C.done()
