#!/usr/bin/env python3
"""forgenode, the node side of controlled egress (WF-008C T8; specs/20261211-controlled-egress/integration.md I1, I3, A1,
§7.3).

1. A1 records (`forgenode.authorizations`): the exact v1 shape, every refusal, root-only once-only writes (never a
   replacement), the canonical bytes (sha256(file) == record digest), protected loading (owner, mode, links, symlinks,
   renamed or edited records), `find` by the exact binding with bad records reported and never trusted.
2. I1 catalogue (`forgenode.egress`): root-only atomic install of a validated catalogue, nothing written on refusal,
   protected reading, and policy digests equal to WF-008A's.
3. I3 doctor `egress` check and the capability's readiness: not configured, invalid, unpinned, not provisioned,
   unverifiable, ready; `cloud_connected` unchanged whatever the readiness.
4. The CLI: `catalogue show`, `authorize-attempt` refused without root.
Run: python3 wellforge-plugin/scripts/tests/forgenode-egress.test.py
"""
import hashlib
import io
import json
import os
import sys
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import authorizations as AZ  # noqa: E402
from forgenode import cli  # noqa: E402
from forgenode import doctor as D  # noqa: E402
from forgenode import egress as EG  # noqa: E402
from forgenode.errors import NodeError  # noqa: E402
from forgenode.layout import CLOUD_CONNECTED, Layout  # noqa: E402
from forgeworker import egress as WE  # noqa: E402
from forgeworker import images as WI  # noqa: E402

C = T.Checker("forgenode-egress")
ROOT = T.make_tmp()
EUID, EGID = os.geteuid(), os.getegid()
OWN = (0, EUID)
RIDS = (EUID, EGID)                      # staging: "root" is the test identity


def err(fn):
    try:
        fn()
    except NodeError as e:
        return e.code, e.detail.get("reason")
    except Exception as e:  # noqa: BLE001
        return type(e).__name__, str(e)[:80]
    return None, None


def staged(name, platform="linux"):
    lay = Layout(platform, root=os.path.join(ROOT, name))
    for d in (lay.etc_dir, lay.authorizations_dir, lay.state_dir):
        os.makedirs(d, exist_ok=True)
    os.chmod(lay.etc_dir, 0o755)
    os.chmod(lay.authorizations_dir, 0o755)
    os.chmod(lay.state_dir, 0o700)
    return lay


BASE = dict(request_digest="a" * 64, procedure="native-execute", attempt_seq=1, egress_profile="anthropic",
            policy_digest="b" * 64, worker_image_id="sha256:" + "1" * 64, enforcement_image_id="sha256:" + "2" * 64,
            grants=[("ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY")], ttl_s=600, now=1_800_000_000, record_id="c" * 32)
SLOTS = ("ANTHROPIC_API_KEY", "WF008C_SYNTHETIC")


def build(**over):
    kw = dict(BASE, **over)
    return AZ.build(slots=SLOTS, **kw)


# ── 1. A1 records ──────────────────────────────────────────────────────────────────────────────────────
print("# A1 records")
rec = build()
C.check("the v1 record has exactly the contract's keys", sorted(rec), sorted(AZ.KEYS))
C.check("schema, timestamps (UTC, ttl)", (rec["schema"], rec["issued_at"], rec["expires_at"]),
        ("wellforge.attempt-authorization/v1", "2027-01-15T08:00:00Z", "2027-01-15T08:10:00Z"))
C.check("record ids come from 16 CSPRNG bytes", (len(AZ.new_id()), AZ.new_id(lambda n: b"\x01" * n)), (32, "01" * 16))
C.true("two ids differ", AZ.new_id() != AZ.new_id())
for desc, over, want in [
    ("an unknown procedure", {"procedure": "native-verify"}, ("config_invalid", "authorization_invalid")),
    ("a short request digest", {"request_digest": "a" * 63}, ("config_invalid", "authorization_invalid")),
    ("an uppercase policy digest", {"policy_digest": "B" * 64}, ("config_invalid", "authorization_invalid")),
    ("attempt_seq 0", {"attempt_seq": 0}, ("config_invalid", "authorization_invalid")),
    ("attempt_seq as a bool", {"attempt_seq": True}, ("config_invalid", "authorization_invalid")),
    ("a malformed profile", {"egress_profile": "Anthropic"}, ("config_invalid", "authorization_invalid")),
    ("an image Id without sha256:", {"worker_image_id": "1" * 64}, ("config_invalid", "authorization_invalid")),
    ("the same Id for worker and enforcement", {"enforcement_image_id": "sha256:" + "1" * 64},
     ("config_invalid", "authorization_invalid")),
    ("no grant", {"grants": []}, ("config_invalid", "authorization_invalid")),
    ("a duplicate grant name", {"grants": [("A_KEY", "ANTHROPIC_API_KEY"), ("A_KEY", "WF008C_SYNTHETIC")]},
     ("config_invalid", "authorization_invalid")),
    ("a slot the deployment does not declare", {"grants": [("A_KEY", "OTHER_SLOT")]}, ("slot_refused", "undeclared_slot")),
    ("a personal OAuth grant name", {"grants": [("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")]},
     ("slot_refused", "personal_oauth")),
    ("a reserved grant name", {"grants": [("PATH", "ANTHROPIC_API_KEY")]}, ("slot_refused", "reserved")),
    ("a lifetime above 24 h", {"ttl_s": 24 * 3600 + 1}, ("config_invalid", "authorization_invalid")),
    ("a zero lifetime", {"ttl_s": 0}, ("config_invalid", "authorization_invalid")),
    ("a short record id", {"record_id": "c" * 31}, ("config_invalid", "authorization_invalid")),
]:
    C.check("build refuses %s" % desc, err(lambda o=over: build(**o)), want)
bad = dict(rec, extra=1)
C.check("validate refuses an unknown key", err(lambda: AZ.validate(bad)), ("config_invalid", "authorization_invalid"))
bad = dict(rec, grants=[{"name": "B_KEY", "slot": "ANTHROPIC_API_KEY"}, {"name": "A_KEY", "slot": "ANTHROPIC_API_KEY"}])
C.check("validate refuses grants out of canonical order", err(lambda: AZ.validate(bad)), ("config_invalid", "authorization_invalid"))
bad = dict(rec, expires_at="2027-01-15T07:59:59Z")
C.check("validate refuses an expiry before issue", err(lambda: AZ.validate(bad)), ("config_invalid", "authorization_invalid"))
bad = dict(rec, issued_at="2027-01-15 08:00:00")
C.check("validate refuses a non-UTC timestamp form", err(lambda: AZ.validate(bad)), ("config_invalid", "authorization_invalid"))

lay = staged("a1")
d = lay.authorizations_dir
C.check("write refuses a non-root caller", err(lambda: AZ.write(d, rec, euid=1000, root_ids=RIDS)), ("not_root", None))
path, dig = AZ.write(d, rec, euid=0, root_ids=RIDS, slots=SLOTS)
data = open(path, "rb").read()
C.check("the record file is <record_id>.json, 0644, one link", (os.path.basename(path), T.mode(path), os.stat(path).st_nlink),
        ("c" * 32 + ".json", 0o644, 1))
C.check("the file bytes are the canonical JSON; sha256(file) == record digest", (hashlib.sha256(data).hexdigest(), dig),
        (AZ.record_digest(rec), AZ.record_digest(rec)))
C.check("no temporary file is left", sorted(os.listdir(d)), ["c" * 32 + ".json"])
C.check("a second write of the same id is refused, never a replacement",
        err(lambda: AZ.write(d, dict(rec, attempt_seq=2), euid=0, root_ids=RIDS)), ("config_invalid", "record_exists"))
C.check("... and the original bytes are unchanged", open(path, "rb").read(), data)
C.check("write refuses an invalid record before touching the directory",
        err(lambda: AZ.write(d, dict(rec, procedure="x", record_id="e" * 32), euid=0, root_ids=RIDS)),
        ("config_invalid", "authorization_invalid"))
C.check("... nothing was written", sorted(os.listdir(d)), ["c" * 32 + ".json"])
os.chmod(d, 0o775)
C.check("write refuses a group-writable directory", err(lambda: AZ.write(d, build(record_id="f" * 32), euid=0, root_ids=RIDS)),
        ("install_unsafe", "authorizations_dir"))
os.chmod(d, 0o755)

got, gdig = AZ.load(d, "c" * 32, owners=OWN)
C.check("load returns the record and its digest", (got, gdig), (rec, dig))
C.check("load refuses a malformed id", err(lambda: AZ.load(d, "../x", owners=OWN)), ("config_invalid", "authorization_invalid"))
C.check("load: a missing record", err(lambda: AZ.load(d, "9" * 32, owners=OWN)), ("install_unsafe", "missing"))
os.chmod(path, 0o664)
C.check("load refuses a group-writable record", err(lambda: AZ.load(d, "c" * 32, owners=OWN)), ("install_unsafe", "mode"))
os.chmod(path, 0o644)
C.check("load refuses a record (and chain) owned by someone else", err(lambda: AZ.load(d, "c" * 32, owners=(0,)))[0], "install_unsafe")
os.link(path, os.path.join(ROOT, "extra-link"))
C.check("load refuses a record with a second link", err(lambda: AZ.load(d, "c" * 32, owners=OWN)), ("install_unsafe", "nlink"))
os.unlink(os.path.join(ROOT, "extra-link"))
os.symlink(path, os.path.join(d, "d" * 32 + ".json"))
C.check("load refuses a symlinked record", err(lambda: AZ.load(d, "d" * 32, owners=OWN)), ("install_unsafe", "symlink"))
os.unlink(os.path.join(d, "d" * 32 + ".json"))
renamed = os.path.join(d, "e" * 32 + ".json")
with open(renamed, "wb") as f:
    f.write(data)
os.chmod(renamed, 0o644)
C.check("load refuses a record copied under another id", err(lambda: AZ.load(d, "e" * 32, owners=OWN)),
        ("config_invalid", "record_renamed"))
os.unlink(renamed)
edited = os.path.join(d, "e" * 32 + ".json")
with open(edited, "wb") as f:
    f.write(json.dumps(dict(rec, record_id="e" * 32), indent=1).encode())
os.chmod(edited, 0o644)
C.check("load refuses a non-canonical (hand-edited) record", err(lambda: AZ.load(d, "e" * 32, owners=OWN)),
        ("config_invalid", "record_not_canonical"))
os.unlink(edited)
with open(edited, "wb") as f:
    f.write(b'{"schema": "wellforge.attempt-authorization/v1", "schema": "x"}')
os.chmod(edited, 0o644)
C.check("load refuses duplicate keys", err(lambda: AZ.load(d, "e" * 32, owners=OWN)), ("config_invalid", "authorization_invalid"))

rev = build(record_id="7" * 32, procedure="native-review")
AZ.write(d, rev, euid=0, root_ids=RIDS)
seq2 = build(record_id="8" * 32, attempt_seq=2)
AZ.write(d, seq2, euid=0, root_ids=RIDS)
found, badl = AZ.find(d, request_digest="a" * 64, procedure="native-execute", attempt_seq=1, owners=OWN)
C.check("find: only the exact binding (execute, seq 1), never the review or the retry record",
        [r["record_id"] for r, _ in found], ["c" * 32])
C.check("find: an unloadable record is reported, never trusted", badl, [("e" * 32, "authorization_invalid")])
found, _ = AZ.find(d, request_digest="a" * 64, procedure="native-review", attempt_seq=1, owners=OWN)
C.check("find: the review attempt has its own record", [r["record_id"] for r, _ in found], ["7" * 32])
found, _ = AZ.find(d, request_digest="0" * 64, procedure="native-execute", attempt_seq=1, owners=OWN)
C.check("find: another request matches nothing", found, [])
C.check("list_ids: well-formed names only, sorted", AZ.list_ids(d), sorted(["7" * 32, "8" * 32, "c" * 32, "e" * 32]))
many = os.path.join(ROOT, "many")
os.makedirs(many)
for i in range(AZ.MAX_RECORDS + 1):
    open(os.path.join(many, "%032x.json" % i), "wb").close()
C.check("list_ids refuses a directory over the cap (never a partial scan)", err(lambda: AZ.list_ids(many)),
        ("config_invalid", "too_many_records"))
C.check("list_ids of a missing directory is empty", AZ.list_ids(os.path.join(ROOT, "none")), [])

# ── 2. I1 catalogue ────────────────────────────────────────────────────────────────────────────────────
print("# I1 catalogue")
CAT = {"schema": WE.CATALOGUE_SCHEMA, "profiles": {"anthropic": {"destinations": [{"host": "api.anthropic.com", "class": "model_provider"}]},
                                                   "synthetic": {"destinations": [{"host": "example.org", "class": "project"}]}}}
CAT_BYTES = json.dumps(CAT).encode()
lay = staged("cat")
C.check("no catalogue: read is None", EG.read(lay, owners=OWN), None)
C.check("install refuses a non-root caller", err(lambda: EG.install(lay, CAT_BYTES, euid=1000, root_ids=RIDS)), ("not_root", None))
for desc, data, reason in [("not JSON", b"{", "egress_catalogue_invalid"),
                           ("a wildcard host", json.dumps({"schema": WE.CATALOGUE_SCHEMA, "profiles": {"p": {"destinations": [
                               {"host": "*.example.org", "class": "project"}]}}}).encode(), "egress_catalogue_invalid"),
                           ("port 80", json.dumps({"schema": WE.CATALOGUE_SCHEMA, "profiles": {"p": {"destinations": [
                               {"host": "example.org", "class": "project", "port": 80}]}}}).encode(), "egress_catalogue_invalid"),
                           ("an unknown key", json.dumps(dict(CAT, unrestricted=True)).encode(), "egress_catalogue_invalid")]:
    C.check("install refuses %s" % desc, err(lambda b=data: EG.install(lay, b, euid=0, root_ids=RIDS)), ("config_invalid", reason))
C.check("... and nothing was written", os.path.exists(lay.egress_catalogue), False)
summ = EG.install(lay, CAT_BYTES, euid=0, root_ids=RIDS)
C.check("install writes 0644 and returns the profiles", (T.mode(lay.egress_catalogue), sorted(summ)), (0o644, ["anthropic", "synthetic"]))
snap = WE.snapshot(WE.parse_catalogue(CAT_BYTES), "anthropic", run_id="r", attempt_id="a", runtime_id="t")
C.check("the policy digest is WF-008A's (independent of run and attempt)", summ["anthropic"]["policy_digest"], snap.policy_digest)
data2, cat2 = EG.read(lay, owners=OWN)
C.check("read returns the installed bytes", data2, CAT_BYTES)
C.check("policy_digest of an unknown profile", err(lambda: EG.policy_digest(cat2, "nope")), ("config_invalid", "egress_profile_unknown"))
other = json.dumps({"schema": WE.CATALOGUE_SCHEMA, "profiles": {"only": {"destinations": [{"host": "example.net", "class": "project"}]}}}).encode()
EG.install(lay, other, euid=0, root_ids=RIDS)
C.check("install replaces atomically (no temporary left)", (EG.read(lay, owners=OWN)[0], sorted(os.listdir(lay.etc_dir))),
        (other, sorted(["attempt-authorizations", "egress.json"])))
os.chmod(lay.egress_catalogue, 0o666)
C.check("read refuses a world-writable catalogue", err(lambda: EG.read(lay, owners=OWN)), ("install_unsafe", "mode"))
os.chmod(lay.egress_catalogue, 0o644)
C.check("read refuses a catalogue (and chain) owned by another uid", err(lambda: EG.read(lay, owners=(0,)))[0], "install_unsafe")

# ── 3. I3 doctor check and readiness ──────────────────────────────────────────────────────────────────
print("# I3 doctor egress check")
IMG_ID = "sha256:" + "9" * 64
PIN = {"repository": "ghcr.io/example/wellforge-wf008c-egress", "platform": "linux/arm64",
       "manifest_digest": "sha256:" + "8" * 64, "image_id": IMG_ID}
lay = staged("doc")


def chk(pin=None, **kw):
    c, cap = EG.check(lay, owners=OWN, pin=pin, **kw)
    return c["outcome"], c.get("code"), cap["reason"], cap["available"]


C.check("not configured: ok, the capability is unavailable", chk(PIN), ("ok", None, "not_configured", False))
with open(lay.egress_catalogue, "wb") as f:
    f.write(b"{")
os.chmod(lay.egress_catalogue, 0o644)
C.check("an invalid catalogue: fail config_invalid", chk(PIN), ("fail", "config_invalid", "egress_catalogue_invalid", False))
os.unlink(lay.egress_catalogue)
EG.install(lay, CAT_BYTES, euid=0, root_ids=RIDS)
C.check("no publication pin in the library: fail artifact_unverified", chk(None if WE.ENFORCEMENT_IMAGE.get("published") is None else {}),
        ("fail", "artifact_unverified", "enforcement_unpinned", False))
C.check("a malformed pin: fail", chk({"image_id": "x"}), ("fail", "artifact_unverified", "enforcement_unpinned", False))
c, cap = EG.check(lay, owners=OWN, pin=PIN)
C.check("pinned but not provisioned: fail, with the pull command as the action",
        (c["outcome"], cap["reason"], "--kind enforcement ghcr.io/example/wellforge-wf008c-egress@sha256:" + "8" * 64 in c["action"]),
        ("fail", "enforcement_missing", True))
os.makedirs(os.path.join(lay.state_dir, "images"), mode=0o700)
with open(WI.provenance_path(lay.state_dir, IMG_ID), "w") as f:
    f.write("{}")
c, cap = EG.check(lay, owners=OWN, pin=PIN)
C.check("pinned and provisioned: ok, the capability is available", (c["outcome"], cap["reason"], cap["available"],
        cap["enforcement_image_id"], sorted(cap["profiles"])), ("ok", "ready", True, IMG_ID, ["anthropic", "synthetic"]))


def denied(p):
    raise PermissionError(13, "denied", p)


C.check("the record not readable by this caller: unverifiable, never ok", chk(PIN, lstat=denied),
        ("unverifiable", None, "unverifiable", False))
r = D.run(lay, runner=lambda argv: (1, "", ""), owners=OWN, now=0, egress_pin=PIN)
eg = [x for x in r["checks"] if x["name"] == "egress"]
C.check("doctor reports the egress check last, ready here", [(x["outcome"]) for x in eg], ["ok"])
C.check("doctor: cloud_connected unchanged with controlled egress ready", (r["cloud_connected"], "cloud_connected: %s" % CLOUD_CONNECTED in r["notes"]),
        (CLOUD_CONNECTED, True))
C.check("doctor's egress check never raises (a broken pin is a failed check)",
        [x["outcome"] for x in D.run(lay, runner=lambda argv: (1, "", ""), owners=OWN, now=0, egress_pin={"image_id": 1})["checks"]
         if x["name"] == "egress"], ["fail"])

# ── 4. CLI ───────────────────────────────────────────────────────────────────────────────────────────
print("# CLI")


def call(argv, layout):
    out = io.StringIO()
    with redirect_stdout(out):
        rc = cli.dispatch(argv, package_dir=HERE, layout=layout)
    return rc, out.getvalue()


with T.autonomous_platforms("linux"):
    clay = staged("cli")
    cfg = T.sample_config("linux")
    os.makedirs(os.path.dirname(clay.node_config), exist_ok=True)
    rc, out = call(["authorize-attempt", "--request-digest", "a" * 64, "--procedure", "native-execute", "--attempt-seq", "1",
                    "--profile", "anthropic", "--worker-image", "sha256:" + "1" * 64, "--enforcement-image", "sha256:" + "2" * 64,
                    "--grant", "ANTHROPIC_API_KEY=ANTHROPIC_API_KEY"], clay)
    C.check("authorize-attempt without a configuration is refused before anything is read", (rc, "config_invalid" in out), (1, True))
    if EUID != 0:
        from forgenode import config as CF
        with open(clay.node_config, "wb") as f:
            f.write(CF.dumps(cfg))
        os.chmod(clay.node_config, 0o644)
        _load = CF.load
        CF.load = lambda p, **kw: _load(p, owners=OWN)
        try:
            rc, out = call(["authorize-attempt", "--request-digest", "a" * 64, "--procedure", "native-execute", "--attempt-seq",
                            "1", "--profile", "anthropic", "--worker-image", "sha256:" + "1" * 64, "--enforcement-image",
                            "sha256:" + "2" * 64, "--grant", "ANTHROPIC_API_KEY=ANTHROPIC_API_KEY"], clay)
            C.check("authorize-attempt as a non-root caller: not_root, nothing written",
                    (rc, json.loads(out)["error"]["code"], os.listdir(clay.authorizations_dir)), (1, "not_root", []))
        finally:
            CF.load = _load
    rc, out = call(["authorize-attempt", "--request-digest", "a" * 64], clay)
    C.check("authorize-attempt with missing arguments is a usage error (exit 2)", rc, 2)

T.cleanup(ROOT)
C.done()
