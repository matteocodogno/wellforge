"""Worker image verification (WF-008 T9; plan.md §6.1, §12 AC-5.3, §14 "Image verification").

Building or pulling an image is a PROVISIONING operation (an administrator, WF-008B, any tool, never on the run path). It writes
a build-provenance record as `org.wellforge.provenance.*` image labels and as a protected file `<node state dir>/images/
sha256-<hex>.json`. This module only VERIFIES a local image against that record and the pinned definition
(`adapters/worker-image/definition.json`): it makes one read (`GET /images/<Id>/json`) and never calls a build, pull, create,
tag, load or remove endpoint, and never executes the image. A mismatch is `image_unverified` with a `reason`; a pass is not a
reproducible-build claim: identity plus provenance (plan §6.1, §ACam).

Checks: the answering Id equals the requested (recorded) Id; the provenance file is protected, names this Id, has exactly
the recorded fields and equals the definition (Dockerfile sha256, base image digest, package names); the labels equal the
file; a pulled image's pinned digest is in `RepoDigests`; `Config.User` is a numeric non-root user; `Config.Env` has no
credential-like name; every `Config.Volumes` path is shadowable (§9.1); the platform equals the daemon's.
For a gate-runtime definition (WF-008C amendment I13-P1) the record and the labels also carry `gate_runtime_sha256`, and both
must equal the digest the caller computed from its own plugin revision (`forgesched/gateruntime.py`).
For a harness definition (WF-008C §7.7: `worker-image-claude`, derived on the node from the published worker by `forge-node
image derive-harness`) the record and the labels also carry HARNESS_FIELDS (the harness name, version, binary sha256, signed
manifest sha256 and signing-key fingerprint), and each must equal the definition's `harness` pin.

Standard library only (and `fs`, for the protected file read).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

from . import fs
from .errors import WorkerError

PROVENANCE_PREFIX = "org.wellforge.provenance."
FIELDS = ("dockerfile_sha256", "base_image_digest", "packages", "build_time", "builder_node_id")
RECORD_KEYS = frozenset(FIELDS) | {"image_id"}
# WF-008C amendment I13-P1: an image that carries the native gate runtime closure (definition `gate_runtime: true`) records
# one more provenance field, the sha256 of the closure's runtime manifest (forgesched/gateruntime.py). It is required for such
# a definition and forbidden for any other, so the label set stays exact either way.
GATE_FIELD = "gate_runtime_sha256"
# WF-008C §7.7: a node-derived harness image (definition `harness: {...}`) records the pinned harness it installs. Required
# for such a definition and forbidden for any other, like GATE_FIELD; the definition's pin decides every value.
HARNESS_FIELDS = ("harness_name", "harness_version", "harness_binary_sha256", "harness_manifest_sha256",
                  "harness_signing_fingerprint")
HARNESS_PIN_KEYS = ("name", "version", "platform", "binary_sha256", "binary_size", "manifest_sha256", "signing_fingerprint")
MAX_PROVENANCE = 64 * 1024
MAX_VOLUMES = 16
_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_NUMERIC_USER = re.compile(r"^([1-9][0-9]*)(:[0-9]+)?$")
_CRED_TOKENS = frozenset({"TOKEN", "TOKENS", "SECRET", "SECRETS", "PASSWORD", "PASSWD", "PASSPHRASE", "CREDENTIAL", "CREDENTIALS",
                          "AUTH", "APIKEY"})
_CRED_PAIRS = frozenset({("API", "KEY"), ("PRIVATE", "KEY"), ("ACCESS", "KEY"), ("SECRET", "KEY")})


@dataclass(frozen=True)
class Definition:
    """The pinned definition of the worker image (adapters/worker-image/definition.json)."""
    dockerfile_sha256: str
    base_image: str
    base_image_digest: str
    packages: tuple
    gate_runtime: bool = False
    harness: tuple = ()       # a harness definition's pin as sorted (key, value) pairs (HARNESS_PIN_KEYS); () = no harness


def harness_pin(definition):
    """The definition's harness pin as a dict (HARNESS_PIN_KEYS), or None for an image without a harness."""
    return dict(definition.harness) if definition.harness else None


def harness_provenance(pin):
    """The HARNESS_FIELDS values a harness pin dictates."""
    return {"harness_name": pin["name"], "harness_version": pin["version"], "harness_binary_sha256": pin["binary_sha256"],
            "harness_manifest_sha256": pin["manifest_sha256"], "harness_signing_fingerprint": pin["signing_fingerprint"]}


def fields_for(definition):
    """The provenance fields an image of `definition` records (FIELDS, plus GATE_FIELD for a gate-runtime image, plus
    HARNESS_FIELDS for a harness image)."""
    return FIELDS + ((GATE_FIELD,) if definition.gate_runtime else ()) + (HARNESS_FIELDS if definition.harness else ())


@dataclass(frozen=True)
class VerifiedImage:
    image_id: str
    user: str
    volumes: tuple            # paths the caller must shadow with tmpfs (§9.1)
    provenance: dict
    env_names: tuple = ()     # the NAMES of the image's own `Config.Env` (values are never carried): what the self-test must not call a leak


def _unverified(reason, message, **detail):
    return WorkerError("image_unverified", message, dict(detail, reason=reason))


def load_definition(path):
    with open(path, "rb") as f:
        d = json.loads(f.read().decode("utf-8"))
    if d.get("schema") != 1:
        raise ValueError("unsupported worker image definition schema")
    gate = d.get("gate_runtime", False)
    if not isinstance(gate, bool):
        raise ValueError("gate_runtime is a boolean")
    harness = d.get("harness")
    if harness is not None:
        harness = _check_harness_pin(harness)
        if not gate:
            raise ValueError("a harness image is derived from the gate-runtime worker (gate_runtime: true)")
    return Definition(dockerfile_sha256=d["dockerfile_sha256"], base_image=d["base_image"],
                      base_image_digest=d["base_image_digest"], packages=tuple(d["packages"]), gate_runtime=gate,
                      harness=tuple(sorted(harness.items())) if harness else ())


_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_FPR = re.compile(r"^[0-9A-F]{40}$")


def _check_harness_pin(h):
    """A definition's `harness` pin, checked for shape (ValueError otherwise)."""
    if not isinstance(h, dict) or tuple(sorted(h)) != tuple(sorted(HARNESS_PIN_KEYS)):
        raise ValueError("a harness pin is exactly %s" % (sorted(HARNESS_PIN_KEYS),))
    if not (h["name"] == "claude-code" and isinstance(h["version"], str) and _VERSION.match(h["version"])
            and h["platform"] == "linux-arm64"
            and all(isinstance(h[k], str) and _SHA.match(h[k]) for k in ("binary_sha256", "manifest_sha256"))
            and isinstance(h["binary_size"], int) and not isinstance(h["binary_size"], bool) and 0 < h["binary_size"]
            and isinstance(h["signing_fingerprint"], str) and _FPR.match(h["signing_fingerprint"])):
        raise ValueError("a harness pin names claude-code, an exact version, linux-arm64, sha256 digests, a size and a "
                         "40-hex uppercase signing-key fingerprint")
    return dict(h)


def labels_for(prov):
    """The labels provisioning writes (and verification expects) for a provenance record (GATE_FIELD only when it has one)."""
    keys = FIELDS + ((GATE_FIELD,) if GATE_FIELD in prov else ()) + tuple(k for k in HARNESS_FIELDS if k in prov)
    return {PROVENANCE_PREFIX + k.replace("_", "-"):
            ",".join(sorted(prov[k])) if k == "packages" else prov[k] for k in keys}


def provenance_path(state_dir, image_id):
    if not isinstance(image_id, str) or not _IMAGE_ID.match(image_id):
        raise ValueError("an image Id is sha256:<64 hex>")
    return os.path.join(state_dir, "images", "sha256-%s.json" % image_id.split(":", 1)[1])


def _pkg_names(pkgs):
    return sorted(p.split("=", 1)[0] for p in pkgs)


def _read_record(state_dir, image_id, owners, allow_sticky, gate_runtime=False, harness=False):
    images_dir = os.path.join(state_dir, "images")
    name = os.path.basename(provenance_path(state_dir, image_id))
    try:
        dfd = fs.open_dir_chain(images_dir, private_leaf=True, owners=owners, allow_sticky=allow_sticky)
    except WorkerError as e:
        if e.code == "fs_unsafe_path" and e.detail.get("reason") == "missing":
            raise _unverified("provenance_missing", "no provenance directory for the image") from None
        raise _unverified("provenance_unsafe", "the provenance directory is not protected", fs_reason=e.detail.get("reason")) from None
    except OSError:
        raise _unverified("provenance_missing", "no provenance directory for the image") from None
    try:
        try:
            data = fs.read_file_at(dfd, name, MAX_PROVENANCE, owners=owners)
        except WorkerError as e:
            if e.detail.get("reason") == "missing":
                raise _unverified("provenance_missing", "no provenance record for the image") from None
            raise _unverified("provenance_unsafe", "the provenance record is not a protected owner-only file",
                              fs_reason=e.detail.get("reason")) from None
        except OSError:
            raise _unverified("provenance_unsafe", "the provenance record could not be read safely") from None
    finally:
        os.close(dfd)
    try:
        rec = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _unverified("provenance_invalid", "the provenance record is not valid JSON") from None
    want = RECORD_KEYS | ({GATE_FIELD} if gate_runtime else set()) | (set(HARNESS_FIELDS) if harness else set())
    if not isinstance(rec, dict) or set(rec) != want:
        raise _unverified("provenance_invalid", "the provenance record has missing or unknown fields")
    if harness and not (all(isinstance(rec[k], str) and rec[k] and len(rec[k]) <= 256 for k in HARNESS_FIELDS)
                        and _SHA.match(rec["harness_binary_sha256"]) and _SHA.match(rec["harness_manifest_sha256"])
                        and _FPR.match(rec["harness_signing_fingerprint"])):
        raise _unverified("provenance_invalid", "a harness provenance field is malformed")
    if gate_runtime and not (isinstance(rec[GATE_FIELD], str) and _SHA.match(rec[GATE_FIELD])):
        raise _unverified("provenance_invalid", "the gate runtime digest is not a sha256")
    if not (isinstance(rec["dockerfile_sha256"], str) and _SHA.match(rec["dockerfile_sha256"])
            and isinstance(rec["base_image_digest"], str) and _DIGEST.match(rec["base_image_digest"])
            and isinstance(rec["packages"], list) and rec["packages"]
            and all(isinstance(p, str) and re.match(r"^[a-z0-9][a-z0-9+.-]*=[^\s,=]+$", p) for p in rec["packages"])
            and all(isinstance(rec[k], str) and rec[k].strip() and len(rec[k]) <= 256 for k in ("build_time", "builder_node_id"))
            and isinstance(rec["image_id"], str)):
        raise _unverified("provenance_invalid", "a provenance field is malformed or empty")
    if rec["image_id"] != image_id:
        raise _unverified("provenance_mismatch", "the provenance record names another image")
    return rec


def recorded_provenance(state_dir, image_id, *, gate_runtime=False, harness=False, owners=None, allow_sticky=False):
    """The node's protected provenance record of `image_id` (written by `forge-node image pull`), checked for shape and for
    naming this Id; `image_unverified` otherwise. A read of the record only: the image itself is verified at launch (`verify`)."""
    if not isinstance(image_id, str) or not _IMAGE_ID.match(image_id):
        raise _unverified("bad_image_id", "an image is identified by its Id, sha256:<64 hex>")
    return _read_record(state_dir, image_id, owners, allow_sticky, gate_runtime, harness)


def _credential_like(name):
    tokens = [t for t in re.split(r"[^A-Za-z0-9]+", name.upper()) if t]
    pairs = set(zip(tokens, tokens[1:]))
    return bool(set(tokens) & _CRED_TOKENS) or bool(pairs & _CRED_PAIRS)


def _check_config(cfg):
    user = cfg.get("User")
    if not isinstance(user, str) or not _NUMERIC_USER.match(user):
        raise _unverified("user_not_nonroot", "Config.User must be a numeric non-root user (names are not resolved)")
    if user.partition(":")[2] not in ("",) and int(user.partition(":")[2]) == 0:
        raise _unverified("user_not_nonroot", "Config.User must not carry the root group")
    env = cfg.get("Env") or []
    if not isinstance(env, list):
        raise _unverified("env_credential", "Config.Env is malformed")
    bad = sorted({str(e).split("=", 1)[0] for e in env if _credential_like(str(e).split("=", 1)[0])})
    if bad:
        raise _unverified("env_credential", "Config.Env has credential-like variable names (no credentials in an image)", names=bad[:8])
    vols = cfg.get("Volumes") or {}
    if not isinstance(vols, dict) or len(vols) > MAX_VOLUMES:
        raise _unverified("volume_unshadowable", "Config.Volumes is malformed or declares more than %d paths" % MAX_VOLUMES)
    for v in vols:
        if (not isinstance(v, str) or not v.startswith("/") or v == "/" or len(v) > 4096 or "\0" in v
                or os.path.normpath(v) != v):
            raise _unverified("volume_unshadowable", "a Config.Volumes path is not an absolute normalized path")
    return user, tuple(sorted(vols))


def verify(client, image_id, *, definition, state_dir, platform, repo_digest=None, owners=None, allow_sticky=False, deadline=None,
           gate_runtime_sha256=None):
    """Verify the local image `image_id` (the recorded Id). Returns `VerifiedImage` or raises `image_unverified`.
    `platform` is the daemon's `(os, architecture)` (required); `repo_digest` is the pinned digest of a pulled image.
    `gate_runtime_sha256` is required exactly for a gate-runtime definition: the digest the CONTROL PLANE computed from its own
    plugin revision (forgesched/gateruntime.py), never the image's; the protected record and the label must both equal it."""
    if platform is None or len(platform) != 2:
        raise ValueError("the daemon platform (os, architecture) is required")
    if definition.dockerfile_sha256 is None or definition.base_image_digest is None or not definition.packages:
        raise ValueError("an unpinned definition cannot verify an image")
    if definition.gate_runtime != (gate_runtime_sha256 is not None):
        raise ValueError("a gate-runtime definition needs the control plane's gate runtime digest, and only it does")
    if gate_runtime_sha256 is not None and not (isinstance(gate_runtime_sha256, str) and _SHA.match(gate_runtime_sha256)):
        raise ValueError("the gate runtime digest is a sha256 (64 hex)")
    if repo_digest is not None and not _DIGEST.match(repo_digest):
        raise ValueError("a pinned digest is sha256:<64 hex>")
    if not isinstance(image_id, str) or not _IMAGE_ID.match(image_id):
        raise _unverified("bad_image_id", "an image is identified by its Id, sha256:<64 hex>")
    try:
        info = client.image_inspect(image_id, deadline=deadline)
    except Exception as e:  # noqa: BLE001
        if getattr(e, "status", None) == 404:
            raise _unverified("image_missing", "the daemon has no such image: nothing is pulled or built") from None
        raise
    if info.get("Id") != image_id:
        raise _unverified("id_mismatch", "the daemon answered for another image Id")
    rec = _read_record(state_dir, image_id, owners, allow_sticky, definition.gate_runtime, bool(definition.harness))
    prov = {k: rec[k] for k in fields_for(definition)}
    if (prov["dockerfile_sha256"] != definition.dockerfile_sha256 or prov["base_image_digest"] != definition.base_image_digest
            or _pkg_names(prov["packages"]) != sorted(definition.packages)):
        raise _unverified("definition_mismatch", "the provenance record differs from the pinned definition")
    if definition.gate_runtime and prov[GATE_FIELD] != gate_runtime_sha256:
        raise _unverified("gate_runtime_mismatch", "the recorded gate runtime is not the control plane's own plugin revision")
    if definition.harness and {k: prov[k] for k in HARNESS_FIELDS} != harness_provenance(harness_pin(definition)):
        raise _unverified("harness_mismatch", "the recorded harness is not the definition's pinned harness")
    cfg = info.get("Config") if isinstance(info.get("Config"), dict) else {}
    labels = {k: v for k, v in (cfg.get("Labels") or {}).items() if str(k).startswith(PROVENANCE_PREFIX)}
    if labels != labels_for(prov):
        raise _unverified("label_mismatch", "the image's provenance labels differ from the provenance record")
    if repo_digest is not None and not any(str(d).partition("@")[2] == repo_digest for d in (info.get("RepoDigests") or [])):
        raise _unverified("repo_digest_missing", "the pinned digest is not among the image's RepoDigests")
    user, volumes = _check_config(cfg)
    if (info.get("Os"), info.get("Architecture")) != tuple(platform):
        raise _unverified("platform_mismatch", "the image platform is not the daemon's",
                          image=[info.get("Os"), info.get("Architecture")], daemon=list(platform))
    env_names = tuple(sorted(str(e).split("=", 1)[0] for e in (cfg.get("Env") or [])))
    return VerifiedImage(image_id, user, volumes, prov, env_names)
