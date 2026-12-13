#!/usr/bin/env python3
"""forgeworker images (WF-008 T9): plan §6.1 (worker images are provisioned elsewhere and only VERIFIED here), §12 AC-5.3,
§14 "Image verification" row. Against the T4 fake daemon; no build or pull endpoint is ever called (request spy).

The image under test is described by `adapters/worker-image/definition.json` (the pinned definition) and a provenance record
`<node state dir>/images/<Id>.json` plus `org.wellforge.provenance.*` labels, which provisioning (WF-008B) writes. Nothing here
builds, pulls or executes an image; the fake's images are dictionaries. Verified against a REAL runtime: nothing - these are
fake-daemon facts about the verification logic, not about Docker Desktop or a real image.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-images.test.py
"""
import copy
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
import fakedocker as FD  # noqa: E402

from forgeworker import images as IM  # noqa: E402

C = T.Checker("forgeworker-images")
_wd = threading.Timer(300, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

ROOT = T.make_tmp()
SOCKDIR = os.path.realpath(tempfile.mkdtemp(prefix="fi", dir="/tmp"))
os.chmod(SOCKDIR, 0o700)
IMG_DIR = os.path.join(T.repo_root(), "adapters", "worker-image")
_n = [0]
FAKES = []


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


def err_of(fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        return e
    return None


PROV = {"dockerfile_sha256": "a" * 64, "base_image_digest": "sha256:" + "b" * 64,
        "packages": ["ca-certificates=20230311", "git=1:2.39.5-0+deb12u1"],
        "build_time": "2026-12-08T10:00:00Z", "builder_node_id": "node-synthetic-1"}
DEFN = IM.Definition(dockerfile_sha256=PROV["dockerfile_sha256"], base_image="python:3.12-slim",
                     base_image_digest=PROV["base_image_digest"], packages=("ca-certificates", "git"))
PLATFORM = ("linux", "arm64")


class World:
    def __init__(self, prov=None, labels=None, config=None, repo_digests=None, file_mode=0o600, write_file=True, **image_over):
        self.fake = FD.FakeDocker(os.path.join(SOCKDIR, uniq("s")))
        self.fake.start()
        FAKES.append(self.fake)
        self.state = os.path.join(ROOT, uniq("state"))
        os.makedirs(os.path.join(self.state, "images"), mode=0o700)
        os.chmod(self.state, 0o700)
        self.prov = copy.deepcopy(prov if prov is not None else PROV)
        cfg = {"User": "10001:10001", "Env": ["PATH=/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8"], "Volumes": None,
               "Labels": IM.labels_for(self.prov) if labels is None else labels}
        cfg.update(config or {})
        self.image_id = self.fake.add_image(Config=cfg, RepoDigests=repo_digests or [], **image_over)
        self.prov_with_id = dict(self.prov, image_id=self.image_id)
        self.path = IM.provenance_path(self.state, self.image_id)
        if write_file:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, json.dumps(self.prov_with_id).encode())
            os.close(fd)
            os.chmod(self.path, file_mode)
        self.client = T.docker_client(self.fake.path)
        self.client.negotiate()
        self.base = len(self.fake.seen())

    def verify(self, **kw):
        args = dict(definition=DEFN, state_dir=self.state, platform=PLATFORM, owners=None, allow_sticky=True)
        args.update(kw)
        return IM.verify(self.client, self.image_id, **args)

    def requests(self):
        return [(r["method"], r["path"]) for r in self.fake.seen()][self.base:]

    def rewrite(self, **fields):
        rec = dict(self.prov_with_id)
        rec.update(fields)
        os.unlink(self.path)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, json.dumps(rec).encode())
        os.close(fd)


def refused(w, why=None, **kw):
    e = err_of(lambda: w.verify(**kw))
    code = getattr(e, "code", type(e).__name__ if e else "no error")
    reason = getattr(e, "detail", {}).get("reason")
    return (code, reason) if why else code


# ═══ A. the happy path and the request spy ════════════════════════════════════════════════════════════════
@case("A1 a matching image verifies: Id, provenance file, labels, user, env, volumes, platform; only one GET")
def _():
    w = World()
    v = w.verify()
    C.check("verified Id", v.image_id, w.image_id)
    C.check("user numeric non-root, volumes listed (none)", (v.user, v.volumes), ("10001:10001", ()))
    C.check("provenance carried", (v.provenance["builder_node_id"], v.provenance["packages"]), ("node-synthetic-1", PROV["packages"]))
    C.check("exactly one request: GET /images/<id>/json; no build, pull, create, tag, load, export", w.requests(),
            [("GET", "/images/%s/json" % w.image_id)])


@case("A2 a pulled image also needs its pinned digest in RepoDigests; a locally built one has none and none is pinned")
def _():
    d = "python@sha256:" + "c" * 64
    w = World(repo_digests=[d, "other@sha256:" + "d" * 64])
    C.check("pinned digest present", w.verify(repo_digest="sha256:" + "c" * 64).image_id, w.image_id)
    C.check("pinned digest absent", refused(w, True, repo_digest="sha256:" + "e" * 64), ("image_unverified", "repo_digest_missing"))
    w2 = World(repo_digests=[])
    C.check("pinned digest but the image has no RepoDigests", refused(w2, True, repo_digest="sha256:" + "c" * 64), ("image_unverified", "repo_digest_missing"))
    C.check("a malformed pin is a ValueError, not a pass", type(err_of(lambda: w2.verify(repo_digest="c" * 64))).__name__, "ValueError")


# ═══ B. mismatches: every one is image_unverified with its own reason ═════════════════════════════════════
@case("B1 Id: the daemon answering another Id, or a malformed requested Id")
def _():
    w = World()
    w.fake.images[w.image_id]["Id"] = "sha256:" + "f" * 64
    C.check("another Id answered", refused(w, True), ("image_unverified", "id_mismatch"))
    w = World()
    for bad in ("", "sha256:abc", "latest", "sha256:" + "G" * 64, "../x", "sha256:" + "a" * 64 + "/x"):
        e = err_of(lambda b=bad: IM.verify(w.client, b, definition=DEFN, state_dir=w.state, platform=PLATFORM, allow_sticky=True))
        C.check("requested %r" % bad[:20], (getattr(e, "code", None), e.detail.get("reason") if e else None), ("image_unverified", "bad_image_id"))
    C.check("none of them reached the daemon", w.requests(), [])
    w = World()
    del w.fake.images[w.image_id]
    C.check("an image the daemon does not have", refused(w, True), ("image_unverified", "image_missing"))


@case("B2 the provenance file: missing, loose mode, symlink, wrong content, another image's, extra or missing fields")
def _():
    C.check("missing", refused(World(write_file=False), True), ("image_unverified", "provenance_missing"))
    C.check("group/other-readable", refused(World(file_mode=0o644), True), ("image_unverified", "provenance_unsafe"))
    w = World()
    os.unlink(w.path)
    other = os.path.join(ROOT, uniq("elsewhere"))
    with open(other, "w") as f:
        json.dump(w.prov_with_id, f)
    os.symlink(other, w.path)
    C.check("a symlink", refused(w, True), ("image_unverified", "provenance_unsafe"))
    w = World()
    w.rewrite(image_id="sha256:" + "9" * 64)
    C.check("a record for another Id", refused(w, True), ("image_unverified", "provenance_mismatch"))
    for field in PROV:
        w = World()
        rec = {k: v for k, v in w.prov_with_id.items() if k != field}
        os.unlink(w.path)
        with open(w.path, "w") as f:
            json.dump(rec, f)
        os.chmod(w.path, 0o600)
        C.check("field %s missing" % field, refused(w, True), ("image_unverified", "provenance_invalid"))
    w = World()
    w.rewrite(extra="x")
    C.check("an unknown field", refused(w, True), ("image_unverified", "provenance_invalid"))
    w = World()
    os.unlink(w.path)
    with open(w.path, "w") as f:
        f.write("{not json")
    os.chmod(w.path, 0o600)
    C.check("not JSON", refused(w, True), ("image_unverified", "provenance_invalid"))
    w = World()
    w.rewrite(builder_node_id="")
    C.check("an empty field value", refused(w, True), ("image_unverified", "provenance_invalid"))
    w = World()
    w.rewrite(base_image_digest="sha256:short")
    C.check("a malformed digest", refused(w, True), ("image_unverified", "provenance_invalid"))


@case("B3 the provenance against the pinned definition: Dockerfile sha256, base image digest, package set")
def _():
    for field, val in (("dockerfile_sha256", "1" * 64), ("base_image_digest", "sha256:" + "2" * 64), ("packages", ["git=1", "curl=2"]),
                       ("packages", ["git=1"])):
        prov = dict(PROV, **{field: val})
        w = World(prov=prov, labels=IM.labels_for(prov))
        C.check("%s differs from the definition" % field, refused(w, True), ("image_unverified", "definition_mismatch"))
    C.check("the same packages in another order are the same set", World(prov=dict(PROV, packages=list(reversed(PROV["packages"])))).verify().image_id is not None, True)
    w = World()
    C.check("an unpinned definition is refused, never matched against nothing", type(err_of(lambda: w.verify(definition=IM.Definition(
        dockerfile_sha256=None, base_image="python:3.12-slim", base_image_digest=None, packages=("git",))))).__name__, "ValueError")


@case("B4 the labels equal the file: any differing, missing or extra org.wellforge.provenance.* label is refused")
def _():
    good = IM.labels_for(PROV)
    for key in list(good):
        bad = dict(good)
        bad[key] = "tampered"
        C.check("%s differs" % key.rsplit(".", 1)[-1], refused(World(labels=bad), True), ("image_unverified", "label_mismatch"))
        bad = dict(good)
        del bad[key]
        C.check("%s missing" % key.rsplit(".", 1)[-1], refused(World(labels=bad), True), ("image_unverified", "label_mismatch"))
    C.check("an extra provenance label", refused(World(labels=dict(good, **{"org.wellforge.provenance.unvetted": "x"})), True), ("image_unverified", "label_mismatch"))
    C.check("other labels are not part of it", World(labels=dict(good, **{"maintainer": "x"})).verify().image_id is not None, True)
    C.check("no labels at all (null)", refused(World(labels=None, config={"Labels": None}), True), ("image_unverified", "label_mismatch"))


@case("B5 Config.User: numeric non-root only")
def _():
    for u in ("10001:10001", "10001", "1000:1000"):
        C.check("%s accepted" % u, World(config={"User": u}).verify().user, u)
    for u in ("", None, "0", "0:0", "root", "root:root", "10001:0", "node", "nobody", "-1", "10001:root"):
        C.check("%r refused" % (u,), refused(World(config={"User": u}), True), ("image_unverified", "user_not_nonroot"))


@case("B6 Config.Env carries no credential-like name; ordinary ones pass")
def _():
    for env in (["ANTHROPIC_API_KEY=x"], ["GITHUB_TOKEN=x"], ["DB_PASSWORD=x"], ["AWS_SECRET_ACCESS_KEY=x"], ["MY_CREDENTIALS=x"],
                ["SSH_PRIVATE_KEY=x"], ["npm_config__auth=x"], ["CLAUDE_CODE_OAUTH_TOKEN="], ["TOKEN"], ["api_key=x"]):
        e = err_of(lambda env=env: World(config={"Env": ["PATH=/usr/bin"] + env}).verify())
        C.check("%s refused" % env[0].split("=")[0], (getattr(e, "code", None), getattr(e, "detail", {}).get("reason")), ("image_unverified", "env_credential"))
        C.check("  and no value is echoed", "=x" in "%s|%r" % (e, getattr(e, "detail", {})), False)
    C.check("the python base image's own Env (GPG_KEY is a public key id, not a credential) passes", World(config={"Env": ["PATH=/usr/bin", "LANG=C.UTF-8", "GPG_KEY=7169605F62C751356D054A26A821E680E5FA6305", "PYTHON_VERSION=3.12.16", "PYTHON_SHA256=b5796915dc45ff745cfb4e990a7e7c93d6f546328a102ce31448d69ebc37575c"]}).verify().image_id is not None, True)
    C.check("Env null is fine", World(config={"Env": None}).verify().image_id is not None, True)


@case("B7 Config.Volumes: shadowable (absolute, normalized) paths are returned to be shadowed by tmpfs; anything else refuses")
def _():
    v = World(config={"Volumes": {"/data": {}, "/var/lib/x": {}}}).verify()
    C.check("returned sorted", v.volumes, ("/data", "/var/lib/x"))
    for bad in ("data", "/a/../b", "/a//b", "/", "/a/./b", "", "/a\0b", "/" + "x" * 5000):
        C.check("%r refused" % bad[:20], refused(World(config={"Volumes": {bad: {}}}), True), ("image_unverified", "volume_unshadowable"))
    many = {"/v%d" % i: {} for i in range(40)}
    C.check("more volumes than a worker profile shadows", refused(World(config={"Volumes": many}), True), ("image_unverified", "volume_unshadowable"))


@case("B8 the image platform equals the daemon's; unknown daemon platform is refused, not assumed")
def _():
    w = World()
    C.check("same", w.verify(platform=("linux", "arm64")).image_id, w.image_id)
    C.check("other architecture", refused(w, True, platform=("linux", "amd64")), ("image_unverified", "platform_mismatch"))
    C.check("other os", refused(w, True, platform=("windows", "arm64")), ("image_unverified", "platform_mismatch"))
    C.check("no daemon platform given", type(err_of(lambda: w.verify(platform=None))).__name__, "ValueError")
    w = World(Architecture="amd64")
    C.check("image amd64 on an arm64 daemon", refused(w, True), ("image_unverified", "platform_mismatch"))


@case("B9 no refusal calls anything but the one read; no refusal text carries a provenance value or label value")
def _():
    w = World(labels=dict(IM.labels_for(PROV), **{"org.wellforge.provenance.builder-node-id": "SECRET-LABEL-VALUE"}))
    e = err_of(lambda: w.verify())
    C.check("refused", getattr(e, "code", None), "image_unverified")
    C.check("only the read happened", w.requests(), [("GET", "/images/%s/json" % w.image_id)])
    C.check("label value not in the message", "SECRET-LABEL-VALUE" in "%s|%r" % (e, e.detail), False)


# ═══ C. the shipped definition and Dockerfile ═════════════════════════════════════════════════════════════
@case("C1 the shipped definition loads, is pinned, and states the Dockerfile's real sha256 and base digest (drift guard)")
def _():
    d = IM.load_definition(os.path.join(IMG_DIR, "definition.json"))
    with open(os.path.join(IMG_DIR, "Dockerfile"), "rb") as f:
        raw = f.read()
    C.check("dockerfile_sha256 is the file's", d.dockerfile_sha256, hashlib.sha256(raw).hexdigest())
    text = raw.decode()
    m = re.search(r"^FROM\s+(\S+)@(sha256:[0-9a-f]{64})\s*$", text, re.M)
    C.check("FROM is pinned by digest", bool(m), True)
    C.check("the Dockerfile and definition agree on base image and digest", (m.group(1), m.group(2)) if m else None, (d.base_image, d.base_image_digest))
    C.check("package names are listed in the definition and installed by the Dockerfile", all(re.search(r"\b%s\b" % re.escape(p), text) for p in d.packages), True)
    C.check("the definition has no extra keys", sorted(json.load(open(os.path.join(IMG_DIR, "definition.json")))),
            ["base_image", "base_image_digest", "bootstrap_path", "dockerfile_sha256", "packages", "schema", "user"])


@case("C2 the Dockerfile obeys the image contract: non-root numeric user, no VOLUME, no credential ENV/ARG defaults, bootstrap installed read-only")
def _():
    text = open(os.path.join(IMG_DIR, "Dockerfile")).read()
    lines = [l.split("#")[0].strip() for l in text.splitlines()]
    C.check("USER 10001:10001 is the last USER", [l for l in lines if l.startswith("USER ")][-1], "USER 10001:10001")
    C.check("no VOLUME", [l for l in lines if l.startswith("VOLUME")], [])
    C.check("no ENTRYPOINT/CMD bakes a command or a credential (the controller sets Cmd)", [l for l in lines if l.startswith(("ENTRYPOINT", "CMD"))], [])
    envs = [l for l in lines if re.match(r"^(ENV|ARG)\s", l)]
    C.check("no credential-like ENV/ARG", [l for l in envs if re.search(r"(?i)token|secret|passw|api.?key|credential|auth", l)], [])
    C.check("bootstrap copied to /opt/wellforge/bootstrap.py", any(l.startswith("COPY") and "bootstrap.py" in l and "/opt/wellforge/bootstrap.py" in l for l in lines), True)
    C.check("bootstrap is made read-only and root-owned", any("chmod 0444" in l and "/opt/wellforge/bootstrap.py" in l for l in lines)
            or any(l.startswith("COPY") and "--chmod=0444" in l and "--chown=0:0" in l for l in lines), True)
    C.check("no network fetch piped to a shell", [l for l in lines if re.search(r"curl|wget", l) and re.search(r"\|\s*(ba)?sh", l)], [])
    C.check("provenance is passed as labels from build args", all(("org.wellforge.provenance." + k) in text for k in
                                                                ("dockerfile-sha256", "base-image-digest", "packages", "build-time", "builder-node-id")), True)


@case("C3 labels_for and the file shape agree: labels are exactly the provenance fields")
def _():
    L = IM.labels_for(PROV)
    C.check("keys", sorted(L), sorted("org.wellforge.provenance." + k for k in
                                      ("dockerfile-sha256", "base-image-digest", "packages", "build-time", "builder-node-id")))
    C.check("packages label is the sorted comma-joined list", L["org.wellforge.provenance.packages"], ",".join(sorted(PROV["packages"])))



# ═══ G. WF-008C amendment I13-P1: the gate runtime digest (required exactly for a gate-runtime definition) ══════════
GATE = "c" * 64
GPROV = dict(PROV, gate_runtime_sha256=GATE)
GDEFN = IM.Definition(dockerfile_sha256=PROV["dockerfile_sha256"], base_image="python:3.12-slim",
                      base_image_digest=PROV["base_image_digest"], packages=("ca-certificates", "git"), gate_runtime=True)


@case("G1 a gate-runtime image verifies only when record, label and the control plane's own digest agree")
def _():
    w = World(prov=GPROV)
    v = w.verify(definition=GDEFN, gate_runtime_sha256=GATE)
    C.check("verified, the digest carried in the provenance", v.provenance["gate_runtime_sha256"], GATE)
    C.check("the label set is FIELDS + gate-runtime-sha256", sorted(IM.labels_for(GPROV)),
            sorted(list(IM.labels_for(PROV)) + ["org.wellforge.provenance.gate-runtime-sha256"]))
    C.check("the control plane's digest differs (another plugin revision): refused",
            refused(w, True, definition=GDEFN, gate_runtime_sha256="d" * 64), ("image_unverified", "gate_runtime_mismatch"))
    C.check("no control-plane digest for a gate-runtime definition: a ValueError, never a pass",
            type(err_of(lambda: w.verify(definition=GDEFN))).__name__, "ValueError")
    C.check("a control-plane digest for a definition without the gate runtime: a ValueError",
            type(err_of(lambda: World().verify(gate_runtime_sha256=GATE))).__name__, "ValueError")
    C.check("a malformed control-plane digest: a ValueError",
            type(err_of(lambda: w.verify(definition=GDEFN, gate_runtime_sha256="sha256:" + GATE))).__name__, "ValueError")


@case("G2 the record and the label must both carry the same gate runtime digest")
def _():
    w = World(prov=GPROV)
    w.rewrite(gate_runtime_sha256="d" * 64)
    C.check("record differs from the label (the label is the image's own claim; the record is the node's)",
            refused(w, True, definition=GDEFN, gate_runtime_sha256="d" * 64), ("image_unverified", "label_mismatch"))
    w = World(prov=GPROV, labels=IM.labels_for(PROV))
    C.check("the image carries no gate-runtime label", refused(w, True, definition=GDEFN, gate_runtime_sha256=GATE),
            ("image_unverified", "label_mismatch"))
    w = World(prov=PROV, labels=IM.labels_for(GPROV))
    C.check("a record without the field (a pre-I13 record) for a gate-runtime definition",
            refused(w, True, definition=GDEFN, gate_runtime_sha256=GATE), ("image_unverified", "provenance_invalid"))
    w = World(prov=GPROV)
    C.check("a record WITH the field for a definition without the gate runtime (the field is never optional-extra)",
            refused(w, True), ("image_unverified", "provenance_invalid"))
    w = World(prov=dict(GPROV, gate_runtime_sha256="not-a-sha"))
    C.check("a malformed recorded digest", refused(w, True, definition=GDEFN, gate_runtime_sha256=GATE),
            ("image_unverified", "provenance_invalid"))


@case("G3 load_definition: gate_runtime is an exact boolean, absent = False")
def _():
    d = os.path.join(ROOT, uniq("defn"))
    os.makedirs(d)
    base = {"schema": 1, "dockerfile_sha256": "a" * 64, "base_image": "python:3.12-slim",
            "base_image_digest": "sha256:" + "b" * 64, "packages": ["git"]}
    for extra, want in (({}, False), ({"gate_runtime": True}, True), ({"gate_runtime": False}, False),
                        ({"gate_runtime": "yes"}, "ValueError"), ({"gate_runtime": 1}, "ValueError")):
        p = os.path.join(d, uniq("d") + ".json")
        with open(p, "w") as f:
            json.dump(dict(base, **extra), f)
        e = err_of(lambda p=p: IM.load_definition(p))
        C.check("gate_runtime %r" % extra, type(e).__name__ if e else IM.load_definition(p).gate_runtime, want)
    C.check("the gate-runtime images declare it (the published worker, worker-claude, the history verifier); WF-008B's worker and the enforcement image do not",
            [IM.load_definition(os.path.join(T.repo_root(), "adapters", n, "definition.json")).gate_runtime
             for n in ("worker-image-gate", "worker-image-claude", "history-verifier-image", "worker-image", "egress-image")],
            [True, True, True, False, False])

@case("H1 a harness image (WF-008C §7.7, node-derived): record, labels and the definition's harness pin must all agree")
def _():
    hpin = {"name": "claude-code", "version": "2.1.334", "platform": "linux-arm64", "binary_sha256": "1" * 64, "binary_size": 4096,
            "manifest_sha256": "2" * 64, "signing_fingerprint": "31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE"}
    hdefn = IM.Definition(dockerfile_sha256=GDEFN.dockerfile_sha256, base_image="ghcr.io/o/wellforge-wf008c-worker",
                          base_image_digest=GDEFN.base_image_digest, packages=GDEFN.packages, gate_runtime=True,
                          harness=tuple(sorted(hpin.items())))
    hprov = dict(GPROV, **IM.harness_provenance(hpin))
    w = World(prov=hprov)
    v = w.verify(definition=hdefn, gate_runtime_sha256=GATE)
    C.check("verified; the harness fields are in the provenance", {k: v.provenance[k] for k in IM.HARNESS_FIELDS},
            IM.harness_provenance(hpin))
    C.check("the label set is FIELDS + gate runtime + the five harness fields", sorted(IM.labels_for(hprov)),
            sorted(list(IM.labels_for(GPROV)) + ["org.wellforge.provenance.harness-%s" % k for k in
                                                ("name", "version", "binary-sha256", "manifest-sha256", "signing-fingerprint")]))
    for field, bad in (("harness_version", "2.1.333"), ("harness_binary_sha256", "3" * 64), ("harness_manifest_sha256", "4" * 64),
                       ("harness_signing_fingerprint", "A" * 40)):
        w = World(prov=dict(hprov, **{field: bad}))
        C.check("a record and labels of another %s than the pin: harness_mismatch" % field,
                refused(w, True, definition=hdefn, gate_runtime_sha256=GATE), ("image_unverified", "harness_mismatch"))
    w = World(prov=hprov, labels=IM.labels_for(dict(hprov, harness_version="9.9.9")))
    C.check("labels that differ from the record: label_mismatch", refused(w, True, definition=hdefn, gate_runtime_sha256=GATE),
            ("image_unverified", "label_mismatch"))
    w = World(prov=GPROV)
    C.check("a record without the harness fields (the published worker's) for a harness definition: provenance_invalid",
            refused(w, True, definition=hdefn, gate_runtime_sha256=GATE), ("image_unverified", "provenance_invalid"))
    w = World(prov=hprov)
    C.check("a record WITH harness fields for a definition without a harness (never optional-extra): provenance_invalid",
            refused(w, True, definition=GDEFN, gate_runtime_sha256=GATE), ("image_unverified", "provenance_invalid"))
    w = World(prov=dict(hprov, harness_binary_sha256="not-a-sha"))
    C.check("a malformed harness field: provenance_invalid", refused(w, True, definition=hdefn, gate_runtime_sha256=GATE),
            ("image_unverified", "provenance_invalid"))
    w = World(prov=hprov)
    rec = IM.recorded_provenance(w.state, w.image_id, gate_runtime=True, harness=True, allow_sticky=True)
    C.check("recorded_provenance reads a harness record when asked for one",
            {k: rec[k] for k in IM.HARNESS_FIELDS}, IM.harness_provenance(hpin))
    e = err_of(lambda: IM.recorded_provenance(w.state, w.image_id, gate_runtime=True, allow_sticky=True))
    C.check("... and refuses it as a plain gate-runtime record (the field set is exact)",
            (getattr(e, "code", None), getattr(e, "detail", {}).get("reason")), ("image_unverified", "provenance_invalid"))


@case("H2 load_definition: a harness pin is exact (claude-code, version, linux-arm64, digests, size, fingerprint) and needs the gate runtime")
def _():
    d = os.path.join(ROOT, uniq("hdefn"))
    os.makedirs(d)
    hpin = {"name": "claude-code", "version": "2.1.334", "platform": "linux-arm64", "binary_sha256": "1" * 64, "binary_size": 4096,
            "manifest_sha256": "2" * 64, "signing_fingerprint": "31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE"}
    base = {"schema": 1, "dockerfile_sha256": "a" * 64, "base_image": None, "base_image_digest": None, "packages": ["git"],
            "gate_runtime": True}
    for label, extra, want in (("a valid pin", {"harness": hpin}, "ok"),
                               ("no pin", {}, "none"),
                               ("a pin without the gate runtime", {"harness": hpin, "gate_runtime": False}, "ValueError"),
                               ("another harness name", {"harness": dict(hpin, name="codex")}, "ValueError"),
                               ("a version range", {"harness": dict(hpin, version="^2.1")}, "ValueError"),
                               ("another platform", {"harness": dict(hpin, platform="linux-x64")}, "ValueError"),
                               ("an uppercase digest", {"harness": dict(hpin, binary_sha256="A" * 64)}, "ValueError"),
                               ("a lowercase fingerprint", {"harness": dict(hpin, signing_fingerprint="31ddde24ddfab679f42d7bd2baa929ff1a7ecace")}, "ValueError"),
                               ("a zero size", {"harness": dict(hpin, binary_size=0)}, "ValueError"),
                               ("a boolean size", {"harness": dict(hpin, binary_size=True)}, "ValueError"),
                               ("an extra key", {"harness": dict(hpin, url="https://example.invalid")}, "ValueError"),
                               ("a missing key", {"harness": {k: v for k, v in hpin.items() if k != "manifest_sha256"}}, "ValueError")):
        p = os.path.join(d, uniq("d") + ".json")
        with open(p, "w") as f:
            json.dump(dict(base, **extra), f)
        e = err_of(lambda p=p: IM.load_definition(p))
        got = type(e).__name__ if e else ("ok" if IM.harness_pin(IM.load_definition(p)) == hpin else
                                          "none" if IM.harness_pin(IM.load_definition(p)) is None else "other")
        C.check("harness pin, %s: %s" % (label, want), got, want)
    C.check("an unpinned harness definition (base null) never verifies an image: a ValueError, never a pass",
            type(err_of(lambda: IM.verify(None, "sha256:" + "a" * 64, definition=IM.Definition(
                dockerfile_sha256="a" * 64, base_image=None, base_image_digest=None, packages=("git",), gate_runtime=True,
                harness=tuple(sorted(hpin.items()))), state_dir=ROOT, platform=PLATFORM, gate_runtime_sha256="b" * 64))).__name__,
            "ValueError")


_wd.cancel()
for f in FAKES:
    f.stop()
T.cleanup(ROOT)
T.cleanup(SOCKDIR)
C.done()
