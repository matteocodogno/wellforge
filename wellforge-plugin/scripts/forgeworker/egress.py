"""The controlled-egress policy contract (WF-008C T2; spec AC-1.2-1.4; plan §2).

The effective network policy of a `controlled-egress` run comes from the NODE, never from the request. A request names a
profile; the destinations are read from `egress.json` in the ROOT-OWNED node configuration directory (I1:
`/etc/wellforge/egress.json`, root 0644; never in service state, which the service itself could rewrite): every
directory component a real directory owned by root and not group/other-writable, the file a single-link regular file
owned by root and not group/other-writable (world-readable by design). The result is an immutable `Snapshot` with two digests:

* `policy_digest`: sha256 of the canonical JSON `{schema, profile, destinations}`. Equal policies have equal digests on
  every node.
* `binding_digest`: sha256 of the canonical JSON `{policy_digest, run_id, attempt_id, runtime_id}`. It binds the snapshot
  to one attempt. It is recorded in the negotiation result, on the relay (its command and labels), on every managed egress
  resource, and in the evidence.

v1 destinations follow AC-1.3:
* an exact canonical FQDN: lowercase LDH labels, at least 2 labels, no trailing dot, no wildcard, not an IP literal,
  total length at most 253;
* port 443 only;
* at most 16 destinations, no duplicates;
* a class from `model_provider`, `registry`, `repository`, `project`.

Anything else, including an unknown key anywhere, is refused. `canonical_host` is the same function, byte for byte, as
the relay's (`backends/egress_relay.py`); the suite pins the two to each other.

Standard library only. Nothing here reads the environment, and nothing holds a credential.
"""
from __future__ import annotations

import dataclasses
import errno
import hashlib
import ipaddress
import json
import os
import re
import stat

from . import fs
from .errors import WorkerError

CATALOGUE_FILE = "egress.json"
CATALOGUE_SCHEMA = "wellforge.egress-catalogue/1"
POLICY_SCHEMA = "wellforge.egress/1"
MAX_CATALOGUE = 64 * 1024
MAX_PROFILES = 32
MAX_DESTINATIONS = 16
PORTS = (443,)
CLASSES = ("model_provider", "registry", "repository", "project")
PROXY_PORT = 3128
PROXY_URL = "http://127.0.0.1:%d" % PROXY_PORT
_PROFILE = re.compile(r"[a-z][a-z0-9-]{0,47}\Z")
_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")


def canonical_host(text):
    """The canonical form of an exact hostname, or None. Lowercase LDH labels, >= 2 labels, <= 253 characters, no trailing dot,
    no empty label, a TLD that is not all-numeric, not parseable as an IP address. (Pinned: identical in egress.py and egress_relay.py.)"""
    if not isinstance(text, str) or not text or len(text) > 253 or not text.isascii():
        return None
    host = text.lower()
    labels = host.split(".")
    if len(labels) < 2 or not all(_LABEL.match(lab) for lab in labels) or labels[-1].isdigit():
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    return host


def _invalid(message, **detail):
    detail.setdefault("reason", "egress_catalogue_invalid")
    return WorkerError("network_policy_unsupported", message, detail)


def _canonical_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _sha256(obj):
    return hashlib.sha256(_canonical_json(obj)).hexdigest()


@dataclasses.dataclass(frozen=True)
class Destination:
    host: str
    port: int
    cls: str

    def to_data(self):
        return {"host": self.host, "port": self.port, "class": self.cls}


@dataclasses.dataclass(frozen=True)
class Snapshot:
    """The effective, immutable policy of one attempt. Never carries a credential."""
    profile: str
    destinations: tuple
    policy_digest: str
    binding_digest: str
    run_id: str
    attempt_id: str
    runtime_id: str

    @property
    def hosts(self):
        return tuple(d.host for d in self.destinations)

    def policy_data(self):
        return {"schema": POLICY_SCHEMA, "profile": self.profile, "destinations": [d.to_data() for d in self.destinations]}

    def to_data(self):
        out = self.policy_data()
        out.update({"policy_digest": self.policy_digest, "binding_digest": self.binding_digest, "run_id": self.run_id,
                    "attempt_id": self.attempt_id, "runtime_id": self.runtime_id})
        return out


def _destinations(profile, raw):
    if not isinstance(raw, dict) or set(raw) != {"destinations"}:
        raise _invalid("egress profile %s must be exactly {\"destinations\": [...]}" % profile, profile=profile)
    items = raw["destinations"]
    if not isinstance(items, list) or not items or len(items) > MAX_DESTINATIONS:
        raise _invalid("egress profile %s needs 1..%d destinations" % (profile, MAX_DESTINATIONS), profile=profile)
    out, seen = [], set()
    for i, d in enumerate(items):
        if not isinstance(d, dict) or not ({"host", "class"} <= set(d) <= {"host", "class", "port"}):
            raise _invalid("destination %d of %s has exactly host, class and optionally port" % (i, profile), profile=profile, index=i)
        host = canonical_host(d["host"])
        if host is None or host != d["host"]:
            raise _invalid("destination %d of %s is not an exact canonical hostname" % (i, profile), profile=profile, index=i)
        port = d.get("port", 443)
        if isinstance(port, bool) or port not in PORTS:
            raise _invalid("destination %d of %s: v1 allows port 443 only" % (i, profile), profile=profile, index=i)
        if d["class"] not in CLASSES:
            raise _invalid("destination %d of %s has an unknown class" % (i, profile), profile=profile, index=i)
        if (host, port) in seen:
            raise _invalid("destination %s:%d is listed twice in %s" % (host, port, profile), profile=profile, index=i)
        seen.add((host, port))
        out.append(Destination(host, port, d["class"]))
    return tuple(sorted(out, key=lambda x: (x.host, x.port)))


def parse_catalogue(data):
    """Bytes of `egress.json` -> `{profile: (Destination, ...)}`. Strict: any deviation is `network_policy_unsupported`."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_CATALOGUE:
        raise _invalid("the egress catalogue is larger than %d bytes" % MAX_CATALOGUE)
    try:
        doc = json.loads(bytes(data).decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (ValueError, UnicodeDecodeError):
        raise _invalid("the egress catalogue is not valid JSON") from None
    if not isinstance(doc, dict) or set(doc) != {"schema", "profiles"} or doc["schema"] != CATALOGUE_SCHEMA:
        raise _invalid("the egress catalogue is exactly {\"schema\": \"%s\", \"profiles\": {...}}" % CATALOGUE_SCHEMA)
    profiles = doc["profiles"]
    if not isinstance(profiles, dict) or not profiles or len(profiles) > MAX_PROFILES:
        raise _invalid("the egress catalogue needs 1..%d profiles" % MAX_PROFILES)
    out = {}
    for name, raw in profiles.items():
        if not isinstance(name, str) or not _PROFILE.match(name):
            raise _invalid("an egress profile name is [a-z][a-z0-9-]{0,47}")
        out[name] = _destinations(name, raw)
    return out


def _no_duplicates(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


CATALOGUE_DIR = "/etc/wellforge"       # I1: the root-owned node configuration directory (Linux autonomous nodes)
CATALOGUE_OWNERS = (0,)                # root only: the service identity can never author the catalogue


def _unsafe(reason, message):
    return WorkerError("fs_unsafe_path", "egress catalogue: %s" % message, {"reason": reason, "component": CATALOGUE_FILE})


def read_catalogue(etc_dir=CATALOGUE_DIR, *, owners=CATALOGUE_OWNERS, allow_sticky=False):
    """The protected catalogue (I1): `<etc>/egress.json`, root-written, service-read. Every directory component owned by
    `owners` and not group/other-writable; the file regular, no symlink, one link, owned by `owners`, not group/other-
    WRITABLE. An absent file is `egress_catalogue_missing`; anything unsafe is `fs_unsafe_path`."""
    owners = frozenset(owners)
    dfd = fs.open_dir_chain(etc_dir, owners=owners, allow_sticky=allow_sticky)
    try:
        try:
            fd = os.open(CATALOGUE_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)
        except OSError as e:
            if e.errno == errno.ENOENT:
                raise WorkerError("network_policy_unsupported", "no egress catalogue in the node configuration directory",
                                  {"reason": "egress_catalogue_missing"}) from None
            if e.errno in (errno.ELOOP, errno.EMLINK):
                raise _unsafe("symlink", "a symlink where the catalogue is expected") from None
            raise _unsafe("open", "cannot open: %s" % errno.errorcode.get(e.errno, e.errno)) from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise _unsafe("not_regular", "not a regular file")
            if st.st_uid not in owners:
                raise _unsafe("owner", "owned by uid %d" % st.st_uid)
            if st.st_mode & 0o022:
                raise _unsafe("mode", "group- or world-writable (mode %04o)" % (st.st_mode & 0o7777))
            if st.st_nlink != 1:
                raise _unsafe("nlink", "%d hard links" % st.st_nlink)
            data = os.read(fd, MAX_CATALOGUE + 1)
        finally:
            os.close(fd)
    finally:
        os.close(dfd)
    return parse_catalogue(data)


def snapshot(catalogue, profile, *, run_id, attempt_id, runtime_id):
    """The bound snapshot of `profile`. Unknown profile: `egress_profile_unknown`."""
    for name, v in (("run_id", run_id), ("attempt_id", attempt_id), ("runtime_id", runtime_id)):
        if not isinstance(v, str) or not v:
            raise ValueError("%s is required to bind an egress snapshot" % name)
    if not isinstance(profile, str) or profile not in catalogue:
        raise WorkerError("network_policy_unsupported", "egress profile %r is not in the node catalogue" % (str(profile)[:48],),
                          {"reason": "egress_profile_unknown"})
    dests = catalogue[profile]
    policy = {"schema": POLICY_SCHEMA, "profile": profile, "destinations": [d.to_data() for d in dests]}
    pd = _sha256(policy)
    bd = _sha256({"policy_digest": pd, "run_id": run_id, "attempt_id": attempt_id, "runtime_id": runtime_id})
    return Snapshot(profile, dests, pd, bd, run_id, attempt_id, runtime_id)


def resolve(etc_dir, profile, *, run_id, attempt_id, runtime_id, owners=CATALOGUE_OWNERS, allow_sticky=False):
    return snapshot(read_catalogue(etc_dir, owners=owners, allow_sticky=allow_sticky), profile, run_id=run_id,
                    attempt_id=attempt_id, runtime_id=runtime_id)


# The enforcement image's identity (adapters/egress-image/definition.json), pinned in the LIBRARY: the request names the image, never which
# definition makes it an enforcement image. A verified image built from any other definition (a worker image above all) is refused
# (acceptance check, 2026-12-12). The suite pins these values to the adapter's definition.json.
ENFORCEMENT_IMAGE = {"base_image": "python:3.12-slim",
                     "dockerfile_sha256": "999edb5d71e2590536e100a94669cf8a117f531c51afeb6ad61717932e16e87a",
                     "base_image_digest": "sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016",
                     "packages": ("ca-certificates",),
                     # WF-008C P-DIST: the publication pin, filled from the authorized private GHCR publication of THIS
                     # definition: {"repository": "ghcr.io/<owner>/<name>", "platform": "linux/arm64", "manifest_digest":
                     # the platform manifest's "sha256:<hex>", "image_id": "sha256:<hex>"}. None = not published: the node
                     # refuses to provision the enforcement image (forgenode.images). Never a tag.
                     "published": {"repository": "ghcr.io/matteocodogno/wellforge-wf008c-egress", "platform": "linux/arm64",
                                   "manifest_digest": "sha256:0f09f96b15ea55e1680bee30f4462a08034e1e15b6413c26f1623cde43c35a1d",
                                   "image_id": "sha256:d94095e2cea298fde10c5ee46ade469ec2d73af9a156ff43c9b5d5b7de6bb2a5"}}


def enforcement_provenance_ok(prov):
    """True if a verified image's provenance record is the pinned enforcement image's (Dockerfile, base and package names)."""
    if not isinstance(prov, dict) or not isinstance(prov.get("packages"), (list, tuple)):
        return False
    return (prov.get("dockerfile_sha256") == ENFORCEMENT_IMAGE["dockerfile_sha256"]
            and prov.get("base_image_digest") == ENFORCEMENT_IMAGE["base_image_digest"]
            and tuple(sorted(str(x).split("=", 1)[0] for x in prov["packages"])) == ENFORCEMENT_IMAGE["packages"])


MAX_TTL_S = 7 * 24 * 3600


def relay_config(snap, ttl_s):
    """What the relay receives on its command line (plain data, no credential): the hosts, the port, the digests and its hard lifetime
    `ttl_s` (the relay and the forwarder exit then, whether or not a controller is still alive: review finding 2)."""
    if not isinstance(snap, Snapshot) or not _HEX64.match(snap.binding_digest) or not _HEX64.match(snap.policy_digest):
        raise ValueError("a relay configuration needs a bound snapshot")
    if isinstance(ttl_s, bool) or not isinstance(ttl_s, int) or not 1 <= ttl_s <= MAX_TTL_S:
        raise ValueError("ttl_s is an integer in [1, %d]" % MAX_TTL_S)
    return {"hosts": sorted(snap.hosts), "ports": list(PORTS), "policy_digest": snap.policy_digest,
            "binding_digest": snap.binding_digest, "ttl_s": ttl_s}
