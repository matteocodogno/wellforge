"""The root-owned node configuration (plan §2, §5.1) and the protected-file reader every privileged path uses.

`<etc>/deployment.json` is written by the installer (root, 0644) and read by the macOS bootstrap (root), the service (the
service identity) and `doctor` (anyone). It names things only: identities, the release, credential SLOT NAMES, the
runtime socket. It never holds a credential value or hash. It is NOT WF-008A's `node.json` (that one lives in the
service-owned state directory and is the identity record); this is the deployment configuration.

Unknown keys are refused, so a configuration cannot carry a network policy, an egress switch, a target the code does not
know or any other capability (AC-10): the only targets are `scheduler` (WF-009's scheduler in the `scheduler` session, T12)
and `none` (an idle node).

`execution_profile` (optional; WF-008C installed-node integration closure) is `production` (the default, and what an absent
key means) or `synthetic-acceptance`, set only by root at install (`forge-node install --acceptance-profile synthetic`). Only
a node with the synthetic profile may offer the shipped synthetic acceptance adapter (forgenode.wiring); a production node
refuses it at configuration load and at submit. It selects an adapter, never a network or a credential.
"""
from __future__ import annotations

import errno
import json
import os
import re
import stat

from .errors import NodeError
from .layout import CONFIG_SCHEMA, PLATFORMS

MAX_CONFIG = 64 * 1024
MAX_SLOTS = 16
TARGETS = ("none", "scheduler")         # "scheduler": WF-009's scheduler session (T12, plan §10); nothing else may
REFUSED_SLOTS = {"CLAUDE_CODE_OAUTH_TOKEN": "personal_oauth", "ANTHROPIC_AUTH_TOKEN": "personal_oauth"}
_USER = re.compile(r"^[_a-z][_a-z0-9-]{0,31}$")
_RELEASE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+-]{0,63}-[0-9a-f]{12}$")
_PURPOSE = re.compile(r"^[a-z][a-z0-9:_-]{0,63}$")
_KEYS = {"schema", "platform", "service", "ops", "operator", "release_id", "credentials", "runtime", "target",
         "authorized_by"}
_OPTIONAL_KEYS = {"execution_profile"}
PRODUCTION_PROFILE = "production"
SYNTHETIC_PROFILE = "synthetic-acceptance"          # forgesched.acceptance.PROFILE (the adapter checks it again)
EXECUTION_PROFILES = (PRODUCTION_PROFILE, SYNTHETIC_PROFILE)


def _bad(message, **detail):
    return NodeError("config_invalid", message, "re-run `forge-node install` from a verified bundle", detail)


def _uid(v):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 2 ** 31


def _obj(rec, key, keys):
    v = rec.get(key)
    if not isinstance(v, dict) or set(v) != set(keys):
        raise _bad("%s must be an object with exactly %s" % (key, sorted(keys)), key=key)
    return v


def slot_problem(name):
    """None, or the reason a credential slot name is refused: WF-008A's name rules, then the personal-OAuth refusal."""
    from forgeworker import credentials as CR        # lazy: the WF-008A name rules are the one source
    p = CR.name_problem(name)
    if p:
        return p
    return REFUSED_SLOTS.get(name)


def validate(rec):
    """Return `rec` if it is a valid configuration, else raise `config_invalid` / `slot_refused`."""
    if not isinstance(rec, dict):
        raise _bad("the configuration is not an object")
    extra, missing = set(rec) - _KEYS - _OPTIONAL_KEYS, _KEYS - set(rec)
    if extra or missing:
        raise _bad("unknown or missing keys", unknown=sorted(extra), missing=sorted(missing))
    if rec["schema"] != CONFIG_SCHEMA:
        raise _bad("schema must be %s" % CONFIG_SCHEMA)
    if rec["platform"] not in PLATFORMS:
        raise _bad("unknown platform")
    svc = _obj(rec, "service", ("user", "uid", "gid"))
    ops = _obj(rec, "ops", ("group", "gid"))
    op = _obj(rec, "operator", ("user", "uid"))
    for who, v in (("service", svc), ("operator", op)):
        if not (isinstance(v["user"], str) and _USER.match(v["user"]) and _uid(v["uid"])):
            raise _bad("%s user/uid malformed" % who)
    if not (_uid(svc["gid"]) and isinstance(ops["group"], str) and _USER.match(ops["group"]) and _uid(ops["gid"])):
        raise _bad("group ids malformed")
    if 0 in (svc["uid"], svc["gid"], ops["gid"]):
        raise _bad("the service identity and the ops group must not be root")
    if svc["uid"] == op["uid"] or svc["user"] == op["user"]:
        raise _bad("the service identity must not be the operator")
    if svc["gid"] == ops["gid"]:
        raise _bad("the ops group must not be the service group")
    if not (isinstance(rec["release_id"], str) and _RELEASE.match(rec["release_id"])):
        raise _bad("release_id malformed")
    creds = rec["credentials"]
    if not isinstance(creds, list) or len(creds) > MAX_SLOTS:
        raise _bad("credentials must be a list of at most %d slots" % MAX_SLOTS)
    seen = set()
    for s in creds:
        if not isinstance(s, dict) or set(s) != {"name", "purpose"}:
            raise _bad("a slot is exactly {name, purpose}")
        name, purpose = s["name"], s["purpose"]
        if not isinstance(name, str) or not isinstance(purpose, str) or not _PURPOSE.match(purpose):
            raise _bad("slot name/purpose malformed")
        why = slot_problem(name)
        if why:
            raise NodeError("slot_refused", "credential slot %s is refused (%s)" % (name, why),
                            "declare an organizational credential such as ANTHROPIC_API_KEY", {"slot": name, "reason": why})
        if name in seen:
            raise _bad("duplicate slot", slot=name)
        seen.add(name)
    rt = _obj(rec, "runtime", ("socket", "wait_s"))
    if not (isinstance(rt["socket"], str) and os.path.isabs(rt["socket"]) and os.path.normpath(rt["socket"]) == rt["socket"]):
        raise _bad("runtime.socket must be an absolute, normalized path")
    if not (isinstance(rt["wait_s"], int) and not isinstance(rt["wait_s"], bool) and 1 <= rt["wait_s"] <= 3600):
        raise _bad("runtime.wait_s must be an integer in 1..3600")
    if rec["target"] not in TARGETS:
        raise _bad("target must be one of %s" % (TARGETS,), target=rec["target"])
    if not (isinstance(rec["authorized_by"], str) and 0 < len(rec["authorized_by"]) <= 200):
        raise _bad("authorized_by must be a non-empty string (at most 200 characters)")
    if "execution_profile" in rec and rec["execution_profile"] != SYNTHETIC_PROFILE:
        # absent means production; written only when root chose the synthetic profile, so a production file stays as before
        raise _bad("execution_profile is absent (production) or %r" % SYNTHETIC_PROFILE, key="execution_profile")
    return rec


def execution_profile(rec):
    """`production` or `synthetic-acceptance` (validated configurations only)."""
    return rec.get("execution_profile", PRODUCTION_PROFILE)


def slot_names(rec):
    return tuple(s["name"] for s in rec["credentials"])


def dumps(rec):
    """The canonical bytes the installer writes and `verify` compares."""
    return (json.dumps(validate(rec), indent=2, sort_keys=True) + "\n").encode("utf-8")


# ── protected reading ─────────────────────────────────────────────────────────────────────────────────
def read_protected(path, *, owners=(0,), max_bytes=MAX_CONFIG, allow_sticky=False):
    """Bytes of a protected file: every directory from `/` owned by `owners` and not group/other-writable
    (WF-008A `fs.open_dir_chain`), the leaf a regular file (no symlink, one link) owned by `owners`, not group/other-
    writable, at most `max_bytes`. Readable by others is fine: this is configuration, not a secret."""
    from forgeworker import fs as FS
    parent, name = os.path.split(path)
    if not os.path.isabs(path) or not name:
        raise NodeError("install_unsafe", "not an absolute file path: %s" % path, "fix the installation")
    try:
        dfd = FS.open_dir_chain(parent, owners=owners, allow_sticky=allow_sticky)
    except Exception as e:  # noqa: BLE001 - WorkerError(fs_unsafe_path) or OSError: one refusal
        raise NodeError("install_unsafe", "unsafe directory chain for %s: %s" % (path, e),
                        "restore root ownership and remove group/other write on every parent", {"path": path}) from None
    try:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=dfd)
        except OSError as e:
            what = "missing" if e.errno == errno.ENOENT else "symlink" if e.errno in (errno.ELOOP, errno.EMLINK) else "unreadable"
            raise NodeError("install_unsafe", "%s: %s" % (what, path), "re-run `forge-node install`",
                            {"path": path, "reason": what}) from None
        try:
            st = os.fstat(fd)
            problem = ("not_regular" if not stat.S_ISREG(st.st_mode) else
                       "owner" if st.st_uid not in owners else
                       "mode" if st.st_mode & 0o022 else
                       "nlink" if st.st_nlink != 1 else
                       "too_large" if st.st_size > max_bytes else None)
            if problem:
                raise NodeError("install_unsafe", "%s is not protected (%s)" % (path, problem),
                                "restore the file from a verified bundle", {"path": path, "reason": problem})
            chunks, total = [], 0
            while True:
                chunk = os.read(fd, max_bytes + 1 - total)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > max_bytes:
                    raise NodeError("install_unsafe", "%s grew past %d bytes" % (path, max_bytes),
                                    "restore the file from a verified bundle", {"path": path, "reason": "too_large"})
            return b"".join(chunks)
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def load(path, *, owners=(0,), allow_sticky=False):
    raw = read_protected(path, owners=owners, allow_sticky=allow_sticky)
    try:
        rec = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _bad("the configuration is not JSON") from None
    return validate(rec)


DEFAULT_SLOTS = (("ANTHROPIC_API_KEY", "harness:claude-code"),)
DEFAULT_RUNTIME_WAIT_S = 300


def build(layout, ids, *, release_id, authorized_by, slots=DEFAULT_SLOTS, wait_s=DEFAULT_RUNTIME_WAIT_S, target="scheduler",
          execution_profile=PRODUCTION_PROFILE):
    """The deployment configuration from resolved identities (`identity.resolve_ids`) and the bundle's release id.
    Validated before it is returned: the installer never writes an unvalidated configuration. `execution_profile` is
    root's explicit install choice (`--acceptance-profile synthetic`); production writes no key."""
    if execution_profile not in EXECUTION_PROFILES:
        raise _bad("execution_profile must be one of %s" % (EXECUTION_PROFILES,), key="execution_profile")
    rec = {
        "schema": CONFIG_SCHEMA,
        "platform": layout.platform,
        "service": dict(ids["service"]),
        "ops": dict(ids["ops"]),
        "operator": dict(ids["operator"]),
        "release_id": release_id,
        "credentials": [{"name": n, "purpose": p} for n, p in slots],
        "runtime": {"socket": layout.docker_socket(ids["service"]["uid"]), "wait_s": int(wait_s)},
        "target": target,
        "authorized_by": authorized_by,
    }
    if execution_profile != PRODUCTION_PROFILE:
        rec["execution_profile"] = execution_profile
    return validate(rec)
