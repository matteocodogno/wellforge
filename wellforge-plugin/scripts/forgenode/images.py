"""Pull a worker image by its authorized digest and write the WF-008A provenance record (WF-008B
specs/20261211-autonomous-deployment/plan.md §1 `images.py`, decision D5; WF-008A plan §6.1).

`pull(client, ref, ...)` is an ADMINISTRATIVE provisioning operation, run as the service identity (the state directory is
its own, owner-only). It is never on the run path: `forgeworker` only verifies. Steps:

1. `ref` must be `name@sha256:<64 hex>`: a tag (`name:tag`, `name:tag@sha256:...`) is refused, so what is pulled is exactly
   what was authorized;
2. `POST /images/create?fromImage=<name>&tag=sha256:<hex>` (the Docker CLI's own form for a digest), its progress stream
   read to the end under a deadline and a byte cap; an `error` in the stream is a refusal;
3. `GET /images/<ref>/json`: the image Id, the pinned digest among `RepoDigests`, and the `org.wellforge.provenance.*`
   labels, which must be exactly WF-008A's label set and equal the pinned definition
   (`adapters/worker-image/definition.json`: Dockerfile sha256, base image digest, package names);
4. the protected record `<state>/images/sha256-<hex>.json` (owner-only file in an owner-only directory, atomic replace) in
   exactly the shape `forgeworker.images` reads;
5. `forgeworker.images.verify` on the Id (an independent read and every WF-008A check); its result is returned. A record
   this call wrote for an image that then fails verification is removed again.

`adopt(client, ref, ...)` is `pull` without step 2, for an image the daemon already holds (the WF-008C integration CI pulls
by digest with a job-scoped credential, then removes it before any test runs): every other step and check is the same.

The WF-008A `DockerClient` deliberately has no pull operation and no generic request method (its operation table is closed).
This module does not edit it: it opens ONE connection through the client's own verified connection class
(`dockerapi._Conn`: socket chain, owner, mode and the kernel-reported peer checked against the client's `EndpointPolicy`
before a byte is sent) and its strict response class. Nothing ambient (environment, contexts, registry credentials) is
consulted (D5); authentication is only the explicit `registry_auth` above.

**Kinds and publication pins (WF-008C I4, P-DIST; integration.md §7.6).** `kind` selects the definition the image must
match: `worker` (the published worker, `worker-image-gate`: the WF-008B worker contract plus the I13-P1 gate runtime,
no harness), `enforcement` (the controlled-egress relay and forwarder) and `history-verifier`. `worker-claude` stays a
definition the release ships, but it is NEVER pulled or adopted from a registry (`not_published`): the Claude Code binary
is not redistributed, and that image is the node-local derivation of the published worker. A publication pin
`{repository, platform, manifest_digest, image_id}` (the platform manifest of an authorized private GHCR publication, never
a tag) is REQUIRED for `enforcement` and `history-verifier` and honoured for `worker` when its definition carries one; a
`worker` pin follows the gate-runtime rules: it records `gate_runtime_sha256` and is honoured only against a gate-runtime
definition (`pin_invalid` / `definition_mismatch` otherwise, before any request). With a pin the trust anchors are checked in order, each before the next is consulted:
the reference is exactly the pinned repository and platform-manifest digest (before any request), the daemon pulls
that platform (`platform=`), the inspected image Id is the pinned Id and its platform the pinned one (before any record
is written), then WF-008A provenance against the definition. The enforcement definition must also equal the WF-008A
library pin (`forgeworker.egress.ENFORCEMENT_IMAGE`), which is authoritative, including its publication pin.

**Provisioning-only registry authentication.** A private package needs a read credential. `registry_auth=(username,
token)` (the CLI reads it from stdin only: never argv, the environment or a file) is sent as the Engine API's
`X-Registry-Auth` header of the ONE pull request, to the reference's own registry. No Docker configuration file,
`credsStore` or helper is created, so nothing is left to remove; the inspect and every later request carry no
credential, and the token never reaches a record, a log, an error or any container. A daemon message that echoes it is
redacted.

Every refusal is a `NodeError` from the closed set: `artifact_unverified` (with a `reason`) for the image, its labels or the
record; `runtime_unavailable` when the daemon cannot be reached or does not answer properly; `identity_conflict` when run
as root. Standard library only.
"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import urllib.parse

from forgeworker import dockerapi as D
from forgeworker import fs
from forgeworker import images as WI
from forgeworker.clock import Deadline, MonotonicClock, Timeouts
from forgeworker.errors import WorkerError

from .errors import NodeError

PULL_TIMEOUT_S = 1800                     # a first pull of the worker image downloads its layers
INSPECT_TIMEOUT_S = 30
PULL_STREAM_CAP = 16 * 1024 * 1024        # the progress stream (JSON messages), never kept beyond the error scan
INSPECT_CAP = 1024 * 1024
_ACTION = "pull an image published for this release, by the digest its release notes authorize"

# The Docker reference grammar (distribution/reference), without tags: [domain[:port]/]path-component(/path-component)*
_DOMAIN = r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?)*(?::[0-9]{1,5})?/)?"
_COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
_REF = re.compile(r"\A(" + _DOMAIN + _COMPONENT + r"(?:/" + _COMPONENT + r")*)@(sha256:[0-9a-f]{64})\Z")
_IMAGE_ID = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
_SHA = re.compile(r"\A[0-9a-f]{64}\Z")
_PACKAGE = re.compile(r"\A[a-z0-9][a-z0-9+.-]*=[^\s,=]+\Z")
MAX_NAME = 255
MAX_AUTH = 4096
# kind -> (definition path under <release>/wellforge, a publication pin is required). The history verifier's definition
# lands with WF-008C T9a; until its file is in the release, that kind is refused (`definition_missing`).
KINDS = {"worker": ("worker-image-gate/definition.json", False),
         "worker-claude": ("worker-image-claude/definition.json", False),
         "enforcement": ("egress-image/definition.json", True),
         "history-verifier": ("history-verifier-image/definition.json", True)}
# Kinds a release ships a definition for that are never pulled or adopted from a registry (integration.md §7.6).
NEVER_PULLED = ("worker-claude",)
# Kinds whose publication pin must record the gate runtime digest (amendment I13-P1), checked before any request.
GATE_PINNED = ("worker",)
PUBLISHED_KEYS = ("image_id", "manifest_digest", "platform", "repository")
PLATFORMS = ("linux/arm64",)
_PLATFORM = {"linux/arm64": ("linux", "arm64")}


def _refused(reason, message, **detail):
    return NodeError("artifact_unverified", message, _ACTION, dict(detail, reason=reason))


def _unavailable(reason, message, **detail):
    return NodeError("runtime_unavailable", message, "check the runtime, then retry the pull", dict(detail, reason=reason))


def parse_ref(ref):
    """(name, digest) of `name@sha256:<64 hex>`; anything else (a tag, a short digest, another algorithm) is refused."""
    if not isinstance(ref, str):
        raise _refused("bad_ref", "an image reference is a string")
    m = _REF.match(ref)
    if m is None or len(m.group(1)) > MAX_NAME:
        tagged = isinstance(ref, str) and ":" in ref.split("@", 1)[0].rsplit("/", 1)[-1]
        raise _refused("tag_ref" if tagged else "bad_ref",
                       "images are pulled by name@sha256:<digest> only (no tag)" if tagged else
                       "not a name@sha256:<64 hex> reference")
    return m.group(1), m.group(2)


# ── one verified request through the WF-008A connection ──────────────────────────────────────────────
def _request(client, method, path, query, *, deadline, cap, extra_headers=None, body=None, body_length=None):
    """(status, body bytes) of one request on the client's verified endpoint. The body is read to the end, at most `cap`.
    `body` (bytes or an iterable of bytes, `body_length` bytes in total) is sent with that Content-Length, never chunked."""
    if client.daemon is None:
        try:
            client.negotiate(deadline=deadline)
        except WorkerError as e:
            raise _unavailable("negotiate", "the daemon cannot be negotiated: %s" % e.message, cause=e.code) from None
    timeouts = getattr(client, "_timeouts", None) or Timeouts()
    target = "/v%s%s" % (D.API_VERSION, path) + ("?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
                                                 if query else "")
    conn = D._Conn(client.socket_path, deadline, timeouts.connect, client.endpoint, client)
    try:
        try:
            conn.connect()                          # chain, owner, mode and peer verified here, before any byte
        except (WorkerError, OSError) as e:
            raise _unavailable("connect", "the runtime socket cannot be used: %s" % getattr(e, "message", e),
                               cause=getattr(e, "code", None), why=(getattr(e, "detail", None) or {}).get("why")) from None
        if deadline.expired():
            raise _unavailable("timeout", "the deadline expired before the request was sent")
        try:
            headers = {"Connection": "close", "Accept": "application/json"}
            headers.update(extra_headers or {})
            if body is not None:
                headers["Content-Length"] = str(len(body) if body_length is None else body_length)
            conn.request(method, target, body=body, headers=headers)
            resp = conn.getresponse()
            D.DockerClient._check_headers(resp)
            declared = resp.getheader("Content-Length")
            if declared is not None and declared.strip().isdigit() and int(declared) > cap:
                raise _unavailable("too_large", "the daemon's answer exceeds %d bytes" % cap)
            chunks, total = [], 0
            while True:
                chunk = resp.read(min(65536, cap + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                chunks.append(chunk)
                if total > cap:
                    raise _unavailable("too_large", "the daemon's answer exceeds %d bytes" % cap)
            ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
            return resp.status, ctype, b"".join(chunks)
        except NodeError:
            raise
        except D.DockerTransportError as e:
            raise _unavailable(e.detail.get("reason") or getattr(e, "reason", None) or "transport",
                               "the daemon did not answer properly: %s" % e.message) from None
        except Exception as e:  # noqa: BLE001 - socket / http.client failures: one classified refusal
            m = D._map_io(e, "during the image request")
            if m is None:
                raise
            raise _unavailable(m.reason or "transport", "the daemon did not answer properly: %s" % m.message) from None
    finally:
        with contextlib.suppress(Exception):
            conn.close()


def _stream_error(body):
    """The first `error` message of a JSON progress stream (concatenated objects), or None. Malformed is an error too."""
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return "the progress stream is not UTF-8"
    dec, i = json.JSONDecoder(), 0
    while True:
        while i < len(text) and text[i] in " \t\r\n":
            i += 1
        if i >= len(text):
            return None
        try:
            obj, i = dec.raw_decode(text, i)
        except ValueError:
            return "the progress stream is not JSON"
        if not isinstance(obj, dict):
            return "the progress stream holds a non-object"
        if obj.get("error") or obj.get("errorDetail"):
            msg = obj.get("error") or (obj.get("errorDetail") or {}).get("message") or "error"
            return str(msg)[:200]


# ── provenance from labels ───────────────────────────────────────────────────────────────────────────
_LABELS = tuple(sorted(WI.labels_for({k: ["x=1"] if k == "packages" else "x" for k in WI.FIELDS})))


def _provenance(labels, definition):
    """The provenance record's fields from the image labels, checked for shape and against the pinned definition."""
    got = {k: v for k, v in (labels or {}).items() if str(k).startswith(WI.PROVENANCE_PREFIX)}
    pfx = WI.PROVENANCE_PREFIX
    gate = pfx + WI.GATE_FIELD.replace("_", "-")
    want = tuple(sorted(_LABELS + ((gate,) if definition.gate_runtime else ())))
    if tuple(sorted(got)) != want or not all(isinstance(v, str) for v in got.values()):
        raise _refused("label_mismatch", "the image does not carry exactly the provenance labels",
                       missing=sorted(set(want) - set(got)), unknown=sorted(set(got) - set(want)))
    prov = {"dockerfile_sha256": got[pfx + "dockerfile-sha256"], "base_image_digest": got[pfx + "base-image-digest"],
            "packages": got[pfx + "packages"].split(","), "build_time": got[pfx + "build-time"],
            "builder_node_id": got[pfx + "builder-node-id"]}
    if definition.gate_runtime:             # WF-008C I13-P1: recorded as built; the runner compares it with its own digest
        if not _SHA.match(got[gate]):
            raise _refused("label_invalid", "the gate runtime label is not a sha256")
        prov[WI.GATE_FIELD] = got[gate]
    if not (_SHA.match(prov["dockerfile_sha256"]) and _IMAGE_ID.match(prov["base_image_digest"])
            and all(_PACKAGE.match(p) for p in prov["packages"])
            and all(prov[k].strip() and len(prov[k]) <= 256 for k in ("build_time", "builder_node_id"))):
        raise _refused("label_invalid", "a provenance label is malformed or empty")
    if WI.labels_for(prov) != got:
        raise _refused("label_invalid", "the provenance labels are not in canonical form (packages sorted)")
    if (prov["dockerfile_sha256"] != definition.dockerfile_sha256 or prov["base_image_digest"] != definition.base_image_digest
            or sorted(p.split("=", 1)[0] for p in prov["packages"]) != sorted(definition.packages)):
        raise _refused("label_mismatch", "the provenance labels differ from the pinned image definition")
    return prov


def _write_record(state_dir, image_id, record, owners, allow_sticky):
    """`<state>/images/sha256-<hex>.json`, owner-only, in an owner-only directory, atomically replaced."""
    try:
        os.close(fs.open_dir_chain(state_dir, private_leaf=True, owners=owners, allow_sticky=allow_sticky))
        dfd = fs.open_dir_chain(os.path.join(state_dir, "images"), create_missing=True, private_leaf=True, owners=owners,
                                allow_sticky=allow_sticky)
    except WorkerError as e:
        raise _refused("provenance_unsafe", "the state directory is not protected: %s" % e.message,
                       fs_reason=e.detail.get("reason")) from None
    name = os.path.basename(WI.provenance_path(state_dir, image_id))
    try:
        fs.write_file_durable(dfd, name, (json.dumps(record, sort_keys=True, indent=1) + "\n").encode("utf-8"), 0o600)
    finally:
        os.close(dfd)
    return os.path.join(state_dir, "images", name)


def check_published(pin):
    """`pin` if it is a well-formed publication pin, else `artifact_unverified` (`pin_invalid`)."""
    keys = tuple(sorted(set(pin) - {WI.GATE_FIELD})) if isinstance(pin, dict) else None
    if keys != PUBLISHED_KEYS:
        raise _refused("pin_invalid", "a publication pin is exactly %s (and %s for a gate-runtime image)"
                       % (list(PUBLISHED_KEYS), WI.GATE_FIELD))
    if WI.GATE_FIELD in pin and not (isinstance(pin[WI.GATE_FIELD], str) and _SHA.match(pin[WI.GATE_FIELD])):
        raise _refused("pin_invalid", "the pinned gate runtime digest is a sha256 (64 hex)")
    if pin["platform"] not in PLATFORMS:
        raise _refused("pin_invalid", "the pinned platform is one of %s" % (PLATFORMS,))
    if not all(isinstance(pin[k], str) and _IMAGE_ID.match(pin[k]) for k in ("image_id", "manifest_digest")):
        raise _refused("pin_invalid", "the pinned manifest digest and image Id are sha256:<64 hex>")
    if pin["image_id"] == pin["manifest_digest"]:
        raise _refused("pin_invalid", "the image Id and the manifest digest are different objects")
    try:
        name, _ = parse_ref("%s@%s" % (pin["repository"], pin["manifest_digest"]))
    except NodeError:
        raise _refused("pin_invalid", "the pinned repository is not an image name (a tag is never pinned)") from None
    if "/" not in name or "." not in name.split("/", 1)[0]:
        raise _refused("pin_invalid", "the pinned repository names its registry (e.g. ghcr.io/<owner>/<name>)")
    return pin


def definition_published(path):
    """The `published` pin of a definition.json, or None when it has none."""
    with open(path, "rb") as f:
        d = json.loads(f.read().decode("utf-8"))
    pub = d.get("published")
    return None if pub is None else check_published(pub)


def library_pin(kind):
    """The WF-008A library pin for `kind`, or None when the library pins no build for it."""
    if kind == "enforcement":
        from forgeworker import egress as WE
        return WE.ENFORCEMENT_IMAGE
    return None


def _auth_header(registry_auth, name):
    if registry_auth is None:
        return None, None
    if not (isinstance(registry_auth, tuple) and len(registry_auth) == 2 and all(isinstance(x, str) for x in registry_auth)):
        raise _refused("auth_invalid", "registry authentication is (username, token)")
    user, token = registry_auth
    if not user or not token or len(user) + len(token) > MAX_AUTH or any(c.isspace() for c in user + token):
        raise _refused("auth_invalid", "registry authentication needs a username and a token without whitespace")
    first = name.split("/", 1)[0]
    if "/" not in name or not ("." in first or ":" in first):
        raise _refused("auth_registry", "an authenticated pull names its registry explicitly (e.g. ghcr.io/<owner>/<name>)")
    blob = json.dumps({"username": user, "password": token, "serveraddress": first}, sort_keys=True).encode("utf-8")
    return {"X-Registry-Auth": base64.urlsafe_b64encode(blob).decode("ascii")}, token


def _redact(text, token):
    return text if not token or not isinstance(text, str) else text.replace(token, "[redacted]")


def _definition(definition):
    if isinstance(definition, WI.Definition):
        return definition
    if isinstance(definition, str):
        return WI.load_definition(definition)
    raise TypeError("definition is a forgeworker.images.Definition or the path of definition.json")


def _pin_for(kind, defn, published, library):
    """The publication pin this pull must satisfy (or None), after the definition/library agreement checks."""
    if kind not in KINDS:
        raise _refused("kind_unknown", "the image kind is one of %s" % (sorted(KINDS),))
    if kind in NEVER_PULLED:
        raise _refused("not_published", "the %s image is never pulled or adopted from a registry: the Claude Code binary is not "
                       "redistributed; it is built on the node from the published worker (integration.md §7.6)" % kind)
    if kind in GATE_PINNED and published is not None:
        if not defn.gate_runtime:
            raise _refused("definition_mismatch", "a published %s is the gate-runtime worker: its definition declares "
                           "gate_runtime" % kind)
        if WI.GATE_FIELD not in published:
            raise _refused("pin_invalid", "the %s publication pin records no %s" % (kind, WI.GATE_FIELD))
    if library is not None:
        if (defn.dockerfile_sha256, defn.base_image_digest, tuple(sorted(defn.packages))) != (
                library["dockerfile_sha256"], library["base_image_digest"], tuple(sorted(library["packages"]))):
            raise _refused("definition_mismatch", "the release's %s definition differs from the library pin" % kind)
        lib_pub = library.get("published")
        if lib_pub is None:
            raise _refused("unpublished", "the library pins no publication of the %s image" % kind)
        check_published(lib_pub)
        if published is not None and published != lib_pub:
            raise _refused("pin_mismatch", "the definition's publication pin differs from the library's")
        return lib_pub
    if published is None and KINDS[kind][1]:
        raise _refused("unpublished", "the %s image needs a publication pin (repository, platform manifest digest, Id)" % kind)
    return published


def _prologue(ref, layout, state_dir, definition, euid, kind, published, library):
    """The checks every provisioning path makes before it touches the daemon -> (state_dir, name, digest, defn, pin)."""
    if (os.geteuid() if euid is None else euid) == 0:
        raise NodeError("identity_conflict", "image provisioning runs as the service identity, never as root",
                        "run it as the service identity", {"reason": "root"})
    if state_dir is None:
        if layout is None:
            raise TypeError("image provisioning needs the node layout or the state directory")
        state_dir = layout.state_dir
    if kind in NEVER_PULLED:                             # before anything is read: no definition makes it pullable
        _pin_for(kind, None, None, None)
    name, digest = parse_ref(ref)
    defn = _definition(definition)
    if defn.dockerfile_sha256 is None or defn.base_image_digest is None or not defn.packages:
        raise _refused("definition_unpinned", "the worker image definition is not pinned")
    if published is not None:
        check_published(published)
    pin = _pin_for(kind, defn, published, library_pin(kind) if library is None else library)
    if pin is not None:                                  # anchor 1: the exact repository and platform-manifest digest
        if (name, digest) != (pin["repository"], pin["manifest_digest"]):
            raise _refused("pin_mismatch", "only the pinned %s@<platform manifest digest> may be pulled" % pin["repository"])
    return state_dir, name, digest, defn, pin


def pull(client, ref, *, layout=None, state_dir=None, definition, owners=None, allow_sticky=False, clock=None,
         timeout=PULL_TIMEOUT_S, euid=None, kind="worker", published=None, library=None, registry_auth=None):
    """Pull `ref` (`name@sha256:<hex>`), record its provenance, verify it with WF-008A. Returns `VerifiedImage`.
    `kind` selects the trust rules (module docstring); `published` is the definition's publication pin (the CLI reads
    it from the release's definition.json) and `library` the WF-008A library pin (`library_pin(kind)` when omitted;
    tests inject one). `registry_auth` = (username, token), provisioning only."""
    state_dir, name, digest, defn, pin = _prologue(ref, layout, state_dir, definition, euid, kind, published, library)
    query = {"fromImage": name, "tag": digest}
    if pin is not None:
        query["platform"] = pin["platform"]
    headers, token = _auth_header(registry_auth, name)
    clock = clock or MonotonicClock()

    try:
        status, _ctype, body = _request(client, "POST", "/images/create", query, deadline=Deadline(clock, timeout),
                                        cap=PULL_STREAM_CAP, extra_headers=headers)
    finally:
        headers = None                                   # the credential is used by this one request only
    if status != 200:
        raise _refused("pull_failed", "the daemon refused the pull (HTTP %d)" % status, status=status)
    err = _stream_error(body)
    if err is not None:
        raise _refused("pull_failed", "the pull did not complete", daemon_message=_redact(err, token))
    token = None
    return _record_present(client, ref, digest, defn, pin, state_dir, owners, allow_sticky, clock)


def adopt(client, ref, *, layout=None, state_dir=None, definition, owners=None, allow_sticky=False, clock=None, euid=None,
          kind="worker", published=None, library=None):
    """`pull` for an image the daemon ALREADY holds (WF-008C integration CI: the registry credential is gone before any
    test runs, so the image is pulled by `docker pull <repository>@<platform manifest digest>` first and then adopted
    here). Every check `pull` makes is made, in the same order, except the pull request itself: the reference, the
    definition and the publication pin, then the local inspect, the RepoDigests entry, the pinned Id and platform, the
    WF-008A provenance labels and the gate runtime digest, then the protected record and `forgeworker.images.verify`.
    A missing image is `image_missing`; nothing is fetched. Returns `VerifiedImage`."""
    state_dir, _name, digest, defn, pin = _prologue(ref, layout, state_dir, definition, euid, kind, published, library)
    return _record_present(client, ref, digest, defn, pin, state_dir, owners, allow_sticky, clock or MonotonicClock())


def _record_present(client, ref, digest, defn, pin, state_dir, owners, allow_sticky, clock):
    """The image `ref` names, present in the daemon: inspect it, check anchors 2 and 3, write the protected record, verify."""
    status, ctype, body = _request(client, "GET", "/images/%s/json" % urllib.parse.quote(ref, safe="/:@"), None,
                                   deadline=Deadline(clock, INSPECT_TIMEOUT_S), cap=INSPECT_CAP)
    if status == 404:
        raise _refused("image_missing", "the daemon has no image for the pinned digest")
    if status != 200 or ctype != "application/json":
        raise _unavailable("inspect_failed", "the image inspect answered HTTP %d (%s)" % (status, ctype or "no type"))
    try:
        info = D.parse_json(body, dict)
    except D.DockerTransportError:
        raise _unavailable("inspect_malformed", "the image inspect answer is not a JSON object") from None
    image_id = info.get("Id")
    if not isinstance(image_id, str) or not _IMAGE_ID.match(image_id):
        raise _unavailable("inspect_malformed", "the image inspect answer has no sha256 Id")
    if not any(isinstance(d, str) and d.partition("@")[2] == digest for d in (info.get("RepoDigests") or [])):
        raise _refused("repo_digest_missing", "the pinned digest is not among the pulled image's RepoDigests")
    if pin is not None:                                  # anchor 2: the pinned Id and platform, before any record
        if image_id != pin["image_id"]:
            raise _refused("image_id_mismatch", "the pulled image is not the pinned image Id")
        if (info.get("Os"), info.get("Architecture")) != _PLATFORM[pin["platform"]]:
            raise _refused("platform_mismatch", "the pulled image is not the pinned platform %s" % pin["platform"])
    cfg = info.get("Config") if isinstance(info.get("Config"), dict) else {}
    prov = _provenance(cfg.get("Labels"), defn)          # anchor 3: WF-008A provenance against the definition
    gate = None
    if defn.gate_runtime:                                # WF-008C I13-P1: the publication record's gate runtime digest
        gate = prov[WI.GATE_FIELD]
        if pin is not None and pin.get(WI.GATE_FIELD) != gate:
            raise _refused("gate_runtime_mismatch", "the image's gate runtime is not the publication record's")
    elif pin is not None and WI.GATE_FIELD in pin:
        raise _refused("pin_invalid", "only a gate-runtime image's publication pin records a gate runtime digest")

    path = _write_record(state_dir, image_id, dict(prov, image_id=image_id), owners, allow_sticky)
    try:
        version = client.version(deadline=Deadline(clock, INSPECT_TIMEOUT_S))
        platform = (version.get("Os"), version.get("Arch"))
        return WI.verify(client, image_id, definition=defn, state_dir=state_dir, platform=platform, repo_digest=digest,
                         owners=owners, allow_sticky=allow_sticky, deadline=Deadline(clock, INSPECT_TIMEOUT_S),
                         gate_runtime_sha256=gate)
    except BaseException as e:
        with contextlib.suppress(OSError):
            os.unlink(path)
        if isinstance(e, WorkerError) and e.code == "image_unverified":
            raise _refused(e.detail.get("reason", "image_unverified"), "WF-008A verification refused the pulled image: %s"
                           % e.message, cause="image_unverified") from None
        if isinstance(e, (WorkerError, D.DockerApiError)):
            raise _unavailable("verify_failed", "the image could not be verified: %s" % e) from None
        raise
