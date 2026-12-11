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

The WF-008A `DockerClient` deliberately has no pull operation and no generic request method (its operation table is closed).
This module does not edit it: it opens ONE connection through the client's own verified connection class
(`dockerapi._Conn`: socket chain, owner, mode and the kernel-reported peer checked against the client's `EndpointPolicy`
before a byte is sent) and its strict response class. Nothing ambient (environment, contexts, registry credentials) is
consulted; a registry that needs authentication is out of scope (D5: a published image is pulled anonymously by digest).

Every refusal is a `NodeError` from the closed set: `artifact_unverified` (with a `reason`) for the image, its labels or the
record; `runtime_unavailable` when the daemon cannot be reached or does not answer properly; `identity_conflict` when run
as root. Standard library only.
"""
from __future__ import annotations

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
def _request(client, method, path, query, *, deadline, cap):
    """(status, body bytes) of one request on the client's verified endpoint. The body is read to the end, at most `cap`."""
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
            conn.request(method, target, headers={"Connection": "close", "Accept": "application/json"})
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
    if tuple(sorted(got)) != _LABELS or not all(isinstance(v, str) for v in got.values()):
        raise _refused("label_mismatch", "the image does not carry exactly the provenance labels",
                       missing=sorted(set(_LABELS) - set(got)), unknown=sorted(set(got) - set(_LABELS)))
    pfx = WI.PROVENANCE_PREFIX
    prov = {"dockerfile_sha256": got[pfx + "dockerfile-sha256"], "base_image_digest": got[pfx + "base-image-digest"],
            "packages": got[pfx + "packages"].split(","), "build_time": got[pfx + "build-time"],
            "builder_node_id": got[pfx + "builder-node-id"]}
    if not (_SHA.match(prov["dockerfile_sha256"]) and _IMAGE_ID.match(prov["base_image_digest"])
            and all(_PACKAGE.match(p) for p in prov["packages"])
            and all(prov[k].strip() and len(prov[k]) <= 256 for k in ("build_time", "builder_node_id"))):
        raise _refused("label_invalid", "a provenance label is malformed or empty")
    if WI.labels_for(prov) != got:
        raise _refused("label_invalid", "the provenance labels are not in canonical form (packages sorted)")
    if (prov["dockerfile_sha256"] != definition.dockerfile_sha256 or prov["base_image_digest"] != definition.base_image_digest
            or sorted(p.split("=", 1)[0] for p in prov["packages"]) != sorted(definition.packages)):
        raise _refused("label_mismatch", "the provenance labels differ from the pinned worker image definition")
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


def _definition(definition):
    if isinstance(definition, WI.Definition):
        return definition
    if isinstance(definition, str):
        return WI.load_definition(definition)
    raise TypeError("definition is a forgeworker.images.Definition or the path of definition.json")


def pull(client, ref, *, layout=None, state_dir=None, definition, owners=None, allow_sticky=False, clock=None,
         timeout=PULL_TIMEOUT_S, euid=None):
    """Pull `ref` (`name@sha256:<hex>`), record its provenance, verify it with WF-008A. Returns `VerifiedImage`."""
    if (os.geteuid() if euid is None else euid) == 0:
        raise NodeError("identity_conflict", "image provisioning runs as the service identity, never as root",
                        "run it as the service identity", {"reason": "root"})
    if state_dir is None:
        if layout is None:
            raise TypeError("pull needs the node layout or the state directory")
        state_dir = layout.state_dir
    name, digest = parse_ref(ref)
    defn = _definition(definition)
    if defn.dockerfile_sha256 is None or defn.base_image_digest is None or not defn.packages:
        raise _refused("definition_unpinned", "the worker image definition is not pinned")
    clock = clock or MonotonicClock()

    status, _ctype, body = _request(client, "POST", "/images/create", {"fromImage": name, "tag": digest},
                                    deadline=Deadline(clock, timeout), cap=PULL_STREAM_CAP)
    if status != 200:
        raise _refused("pull_failed", "the daemon refused the pull (HTTP %d)" % status, status=status)
    err = _stream_error(body)
    if err is not None:
        raise _refused("pull_failed", "the pull did not complete", daemon_message=err)

    status, ctype, body = _request(client, "GET", "/images/%s/json" % urllib.parse.quote(ref, safe="/:@"), None,
                                   deadline=Deadline(clock, INSPECT_TIMEOUT_S), cap=INSPECT_CAP)
    if status == 404:
        raise _refused("image_missing", "the daemon has no image for the pinned digest after the pull")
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
    cfg = info.get("Config") if isinstance(info.get("Config"), dict) else {}
    prov = _provenance(cfg.get("Labels"), defn)

    path = _write_record(state_dir, image_id, dict(prov, image_id=image_id), owners, allow_sticky)
    try:
        version = client.version(deadline=Deadline(clock, INSPECT_TIMEOUT_S))
        platform = (version.get("Os"), version.get("Arch"))
        return WI.verify(client, image_id, definition=defn, state_dir=state_dir, platform=platform, repo_digest=digest,
                         owners=owners, allow_sticky=allow_sticky, deadline=Deadline(clock, INSPECT_TIMEOUT_S))
    except BaseException as e:
        with contextlib.suppress(OSError):
            os.unlink(path)
        if isinstance(e, WorkerError) and e.code == "image_unverified":
            raise _refused(e.detail.get("reason", "image_unverified"), "WF-008A verification refused the pulled image: %s"
                           % e.message, cause="image_unverified") from None
        if isinstance(e, (WorkerError, D.DockerApiError)):
            raise _unavailable("verify_failed", "the image could not be verified: %s" % e) from None
        raise
