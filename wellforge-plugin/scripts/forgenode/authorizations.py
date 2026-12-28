"""One-shot attempt authorizations (WF-008C A1; specs/20261211-controlled-egress/integration.md §7.3). Standard library
plus the WF-008A/WF-007 helpers named below.

One root-owned record per credential-bearing attempt, `<etc>/attempt-authorizations/<record_id>.json` (directory root
0755, file root 0644). An administrator writes it with `forge-node authorize-attempt` (`write`, root only); the service
only reads it (`load`, `find`). This module decides nothing about networks or credentials: it validates the record's
shape, writes it once, and reads it back under the protected-file rules. Whether a record authorizes an attempt (every
field equal, not expired, consumed exactly once in the WF-007 store) is the production verifier's decision, outside the
node package.

The record names the attempt by what an administrator knows before it exists (the exact request digest, the
procedure, the attempt sequence); the concrete run and attempt are bound when the record is consumed (§7.3,
decisions.md "A1 binding identity"). The file bytes are exactly the canonical JSON of the record, so
`sha256(file) == record_digest(record)`.

Nobody outside forgenode imports this module (AC-9): the node service hands a reader to the scheduler.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import stat
import time

from .errors import NodeError

SCHEMA = "wellforge.attempt-authorization/v1"
PROCEDURES = ("native-execute", "native-review")
RECORD_MODE = 0o644
MAX_RECORD = 8 * 1024
MAX_RECORDS = 256                     # a directory holding more is refused, never partially scanned
MAX_TTL_S = 24 * 3600
MAX_GRANTS = 8
MAX_ATTEMPT_SEQ = 1000
KEYS = ("schema", "record_id", "request_digest", "procedure", "attempt_seq", "egress_profile", "policy_digest",
        "worker_image_id", "enforcement_image_id", "grants", "issued_at", "expires_at")
_RECORD_ID = re.compile(r"\A[0-9a-f]{32}\Z")
_FILE = re.compile(r"\A([0-9a-f]{32})\.json\Z")
_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")
_IMAGE_ID = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
_PROFILE = re.compile(r"\A[a-z][a-z0-9-]{0,47}\Z")       # the WF-008A catalogue's profile grammar
_STAMP = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
_ACTION = "write a new record as root: forge-node authorize-attempt (records are never edited)"


def _bad(message, **detail):
    return NodeError("config_invalid", message, _ACTION, dict(detail, reason=detail.get("reason", "authorization_invalid")))


def record_id_of(filename):
    """The record id of a well-formed record file name, else None."""
    m = _FILE.match(filename) if isinstance(filename, str) else None
    return m.group(1) if m else None


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(t)))


def parse_stamp(s):
    if not isinstance(s, str) or not _STAMP.match(s):
        raise _bad("a timestamp is YYYY-MM-DDTHH:MM:SSZ (UTC)")
    try:
        return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        raise _bad("not a valid UTC timestamp") from None


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def grant_problem(name):
    """WF-008A's grant-name rules, then the node's personal-OAuth refusal (one source: forgenode.config.slot_problem)."""
    from . import config as CF
    return CF.slot_problem(name)


def validate(rec, *, slots=None):
    """Return `rec` if it is exactly a v1 record, else raise `config_invalid`. `slots`, when given, are the slot names the
    deployment declares: a grant naming any other slot is `slot_refused`."""
    if not isinstance(rec, dict) or set(rec) != set(KEYS):
        raise _bad("an attempt authorization has exactly the keys %s" % (list(KEYS),),
                   unknown=sorted(set(rec) - set(KEYS)) if isinstance(rec, dict) else None,
                   missing=sorted(set(KEYS) - set(rec)) if isinstance(rec, dict) else None)
    if rec["schema"] != SCHEMA:
        raise _bad("schema must be %s" % SCHEMA)
    if not isinstance(rec["record_id"], str) or not _RECORD_ID.match(rec["record_id"]):
        raise _bad("record_id is 32 lowercase hex characters")
    for k in ("request_digest", "policy_digest"):
        if not isinstance(rec[k], str) or not _HEX64.match(rec[k]):
            raise _bad("%s is 64 lowercase hex characters" % k, field=k)
    if rec["procedure"] not in PROCEDURES:
        raise _bad("procedure is one of %s" % (PROCEDURES,))
    if not _int(rec["attempt_seq"]) or not 1 <= rec["attempt_seq"] <= MAX_ATTEMPT_SEQ:
        raise _bad("attempt_seq is an integer in 1..%d" % MAX_ATTEMPT_SEQ)
    if not isinstance(rec["egress_profile"], str) or not _PROFILE.match(rec["egress_profile"]):
        raise _bad("the profile name is [a-z][a-z0-9-]{0,47}")
    for k in ("worker_image_id", "enforcement_image_id"):
        if not isinstance(rec[k], str) or not _IMAGE_ID.match(rec[k]):
            raise _bad("%s is sha256:<64 hex>" % k, field=k)
    if rec["worker_image_id"] == rec["enforcement_image_id"]:
        raise _bad("the worker and enforcement images are different images")
    grants = rec["grants"]
    if not isinstance(grants, list) or not 1 <= len(grants) <= MAX_GRANTS:
        raise _bad("grants is a list of 1..%d {name, slot}" % MAX_GRANTS)
    seen = set()
    for g in grants:
        if not isinstance(g, dict) or set(g) != {"name", "slot"} or not all(isinstance(g[k], str) for k in g):
            raise _bad("a grant is exactly {name, slot}")
        for k in ("name", "slot"):
            why = grant_problem(g[k])
            if why:
                raise NodeError("slot_refused", "grant %s %r is refused (%s)" % (k, g[k][:64], why), _ACTION,
                                {"field": k, "reason": why})
        if g["name"] in seen:
            raise _bad("a grant name appears once", grant=g["name"])
        seen.add(g["name"])
        if slots is not None and g["slot"] not in slots:
            raise NodeError("slot_refused", "slot %s is not declared by this node's deployment" % g["slot"],
                            "declare it at install (--slot NAME:PURPOSE), then set it (forge-node credential set)",
                            {"slot": g["slot"], "reason": "undeclared_slot"})
    if grants != sorted(grants, key=lambda g: (g["name"], g["slot"])):
        raise _bad("grants are sorted by name (canonical form)")
    issued, expires = parse_stamp(rec["issued_at"]), parse_stamp(rec["expires_at"])
    if not 0 < expires - issued <= MAX_TTL_S:
        raise _bad("expires_at is after issued_at and at most %d s later" % MAX_TTL_S)
    return rec


def canonical_bytes(rec):
    """The one serialization (WF-007 `forgerun.canonical`): the file's bytes and the digest's input."""
    from forgerun import canonical
    return canonical.dumps_bytes(rec)


def record_digest(rec):
    from forgerun import canonical
    return canonical.fingerprint(rec)


def build(*, request_digest, procedure, attempt_seq, egress_profile, policy_digest, worker_image_id,
          enforcement_image_id, grants, ttl_s, now, record_id, slots=None):
    """A validated record. `grants` is an iterable of (name, slot); `record_id` comes from the kernel CSPRNG (`new_id`)."""
    if not _int(ttl_s) or not 1 <= ttl_s <= MAX_TTL_S:
        raise _bad("the lifetime is an integer number of seconds in 1..%d" % MAX_TTL_S)
    rec = {"schema": SCHEMA, "record_id": record_id, "request_digest": request_digest, "procedure": procedure,
           "attempt_seq": attempt_seq, "egress_profile": egress_profile, "policy_digest": policy_digest,
           "worker_image_id": worker_image_id, "enforcement_image_id": enforcement_image_id,
           "grants": sorted(({"name": n, "slot": s} for n, s in grants), key=lambda g: (g["name"], g["slot"])),
           "issued_at": stamp(now), "expires_at": stamp(int(now) + ttl_s)}
    return validate(rec, slots=slots)


def new_id(urandom=os.urandom):
    return urandom(16).hex()


def write(directory, rec, *, slots=None, euid=None, root_ids=(0, 0)):
    """Write `rec` once, as `<directory>/<record_id>.json` (root `root_ids`, 0644): a temporary file in the same
    directory, fsynced, then linked to its final name (`link` never replaces: an existing record is refused, not
    overwritten), the temporary name removed and the directory fsynced. Root only (`euid` is the test seam).
    Returns (path, record_digest)."""
    if (os.geteuid() if euid is None else euid) != 0:
        raise NodeError("not_root", "attempt authorizations are written by root only", "run as root (sudo forge-node ...)")
    validate(rec, slots=slots)
    data = canonical_bytes(rec)
    name = rec["record_id"] + ".json"
    tmp = ".%s.tmp" % rec["record_id"]
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        dfd = os.open(directory, flags)
    except OSError as e:
        raise NodeError("install_unsafe", "the authorizations directory %s cannot be opened: %s" % (directory, e.strerror),
                        "run as root: forge-node verify", {"reason": "authorizations_dir"}) from None
    try:
        st = os.fstat(dfd)
        if (st.st_uid, st.st_gid) != tuple(root_ids) or stat.S_IMODE(st.st_mode) & 0o022:
            raise NodeError("install_unsafe", "the authorizations directory is not root-owned and protected",
                            "run as root: forge-node verify", {"reason": "authorizations_dir"})
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
        try:
            os.fchown(fd, root_ids[0], root_ids[1])
            os.fchmod(fd, RECORD_MODE)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
        except FileExistsError:
            raise _bad("a record with this id already exists (it is never replaced)", reason="record_exists") from None
        finally:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except FileNotFoundError:
                pass
        os.fsync(dfd)
    finally:
        os.close(dfd)
    return os.path.join(directory, name), record_digest(rec)


def _parse(data):
    def no_dup(pairs):
        keys = [k for k, _ in pairs]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate key")
        return dict(pairs)
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=no_dup)
    except (ValueError, UnicodeDecodeError):
        raise _bad("the record is not valid JSON") from None


def load(directory, record_id, *, owners=(0,), allow_sticky=False, read_protected=None):
    """(record, record_digest) of `<directory>/<record_id>.json`, read under the protected-file rules (every parent and
    the file owned by `owners`, not group/other-writable, a regular file with one link, bounded). The bytes must be the
    record's canonical form, and the record's own id must be its file name's."""
    if not isinstance(record_id, str) or not _RECORD_ID.match(record_id):
        raise _bad("record_id is 32 lowercase hex characters")
    if read_protected is None:
        from .config import read_protected
    data = read_protected(os.path.join(directory, record_id + ".json"), owners=owners, max_bytes=MAX_RECORD,
                          allow_sticky=allow_sticky)
    rec = validate(_parse(data))
    if rec["record_id"] != record_id:
        raise _bad("the record's id is not its file name", reason="record_renamed")
    if canonical_bytes(rec) != data:
        raise _bad("the record is not in canonical form (it was edited)", reason="record_not_canonical")
    return rec, record_digest(rec)


def list_ids(directory):
    """The record ids present (well-formed names only), sorted. More than MAX_RECORDS is refused."""
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return []
    ids = sorted(i for i in (record_id_of(n) for n in names) if i)
    if len(ids) > MAX_RECORDS:
        raise _bad("more than %d attempt authorizations: remove expired ones" % MAX_RECORDS, reason="too_many_records")
    return ids


def find(directory, *, request_digest, procedure, attempt_seq, owners=(0,), allow_sticky=False, read_protected=None):
    """Every valid record whose binding (request digest, procedure, attempt sequence) is exactly this one, as
    [(record, record_digest)]. A record that fails to load is skipped and reported in the second list
    [(record_id, reason)], never silently trusted. Expiry and consumption are the verifier's checks."""
    found, bad = [], []
    for rid in list_ids(directory):
        try:
            rec, dig = load(directory, rid, owners=owners, allow_sticky=allow_sticky, read_protected=read_protected)
        except NodeError as e:
            bad.append((rid, e.detail.get("reason") or e.code))
            continue
        if (rec["request_digest"], rec["procedure"], rec["attempt_seq"]) == (request_digest, procedure, attempt_seq):
            found.append((rec, dig))
    return found, bad
