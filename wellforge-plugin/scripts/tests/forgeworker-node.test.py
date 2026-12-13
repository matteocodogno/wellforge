#!/usr/bin/env python3
"""forgeworker node (WF-008 T3): plan §8.9 (identity layers, `node.json`, the binding check, reprovisioning, the real
data-root evidence readers T6 injects), §5.1 (trusted invocation boundary), §8.5 (the macOS/Linux clocks), §12 ACs 15.1 /
16.3 / 1.2 (the node-side parts), §14 (Node identity row). The UNVERIFIED macOS sources of §8.9 are verified against
independent tools on the host here (ioreg, diskutil, sysctl, ps); each result is an assertion, not a note.

Layers are injected (`FakeLayers`) wherever a mismatch must be provoked; the real readers run on the real host.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-node.test.py
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402

from forgeworker import clock as CK  # noqa: E402
from forgeworker import node as N  # noqa: E402
T.exercise_deferred_autonomous()   # A19: this suite exercises autonomous nodes and the deferred macOS paths on any host; the default refusal is pinned by its A19 cases
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-node")
ROOT = T.make_tmp()
_n = [0]
EUID = os.geteuid()
SVC_UID = 4242           # the service uid injected into invocation checks: never the real euid (root runs this suite too)


def uniq(prefix="x"):
    _n[0] += 1
    return "%s%d" % (prefix, _n[0])


def new_state():
    d = os.path.join(ROOT, uniq("state"))
    os.makedirs(d, mode=0o700)
    return d


class FakeLayers:
    platform = "fake"

    def __init__(self, host="host-1", os_install="os-1", boot="boot-1", boot_time="100.000000", fail=None):
        self.host, self.os_install_, self.boot, self.bt, self.fail = host, os_install, boot, boot_time, fail or {}

    def _get(self, name, v):
        if name in self.fail:
            raise self.fail[name]
        return v

    def physical_host(self):
        return self._get("physical_host", self.host)

    def os_install(self):
        return self._get("os_install", self.os_install_)

    def boot_session(self):
        return self._get("boot_session", self.boot)

    def boot_time(self):
        return self.bt


def code(fn):
    try:
        fn()
    except WorkerError as e:
        return e.code, e.detail.get("reason") or e.detail.get("layer")
    except Exception as e:  # noqa: BLE001
        return "%s: %s" % (type(e).__name__, e), None
    return None, None


def prov(state=None, layers=None, **kw):
    state = state or new_state()
    args = dict(profile="trusted_development", service_uid=EUID, operator_uid=None, interpreter="/opt/wf/bin/python3",
                git="/opt/wf/bin/git", git_exec_path="/opt/wf/libexec/git-core", reader=layers or FakeLayers(), owners={0, EUID},
                allow_sticky=True)
    args.update(kw)
    return state, N.provision(state, **args)


# ── 1. provisioning and loading ───────────────────────────────────────────────────────────────────
print("# node.json")
state, nd = prov(profile="autonomous_isolated", service_uid=EUID + 1, operator_uid=EUID + 2)
path = os.path.join(state, "node.json")
C.check("node.json is owner-only", T.mode(path), 0o600)
rec = json.load(open(path))
C.check("profile is recorded (the only source of the profile)", rec["profile"], "autonomous_isolated")
C.check("service_uid and operator_uid recorded", (rec["service_uid"], rec["operator_uid"]), (EUID + 1, EUID + 2))
C.check("interpreter, git and git exec path recorded", (rec["interpreter"], rec["git"], rec["git_exec_path"]),
        ("/opt/wf/bin/python3", "/opt/wf/bin/git", "/opt/wf/libexec/git-core"))
C.check("layers recorded", (rec["layers"]["physical_host"], rec["layers"]["os_install"]), ("host-1", "os-1"))
st = os.stat(path)
C.check("state-file identity recorded is the identity of the very file (dev, ino)", (rec["layers"]["state_file"]["dev"], rec["layers"]["state_file"]["ino"]),
        (st.st_dev, st.st_ino))
if sys.platform == "darwin":
    C.check("macOS: birthtime recorded too", rec["layers"]["state_file"]["birthtime"], repr(st.st_birthtime))
else:
    C.check("Linux: (dev, ino) only", rec["layers"]["state_file"]["birthtime"], None)
C.check("node_uuid is a UUID", len(rec["node_uuid"]), 36)
C.check("runtimes start empty", rec["runtimes"], [])
nd2 = N.load(state, owners={0, EUID}, allow_sticky=True)
C.check("load returns the record", (nd2.uuid, nd2.profile, nd2.service_uid, nd2.operator_uid), (rec["node_uuid"], "autonomous_isolated", EUID + 1, EUID + 2))
C.check("a node cannot be provisioned over an existing one", code(lambda: N.provision(state, profile="trusted_development", service_uid=EUID, interpreter="/x",
                                                                                  reader=FakeLayers(), owners={0, EUID}, allow_sticky=True)),
        ("fs_unsafe_path", "exists"))
C.raises_exc("an unknown profile is a programming error", ValueError, lambda: prov(profile="whatever"))
C.raises_exc("autonomous needs an operator_uid", ValueError, lambda: prov(profile="autonomous_isolated", operator_uid=None))

print("# load validation")
base = json.load(open(path))


def tampered(fn, mode=0o600):
    d = new_state()
    r = json.loads(json.dumps(base))
    fn(r)
    with open(os.path.join(d, "node.json"), "w") as f:
        json.dump(r, f)
    os.chmod(os.path.join(d, "node.json"), mode)
    return d


for desc, fn in (("unknown profile", lambda r: r.update(profile="root")), ("service_uid as a string", lambda r: r.update(service_uid="0")),
                 ("negative service_uid", lambda r: r.update(service_uid=-1)), ("missing layers", lambda r: r.pop("layers")),
                 ("wrong version", lambda r: r.update(version=2)), ("node_uuid not a uuid", lambda r: r.update(node_uuid="x")),
                 ("autonomous without operator_uid", lambda r: r.update(operator_uid=None)), ("runtimes not a list", lambda r: r.update(runtimes={})),
                 ("relative interpreter", lambda r: r.update(interpreter="python3"))):
    d = tampered(fn)
    C.check("invalid record (%s) -> node_identity_mismatch/bad_record" % desc, code(lambda d=d: N.load(d, owners={0, EUID}, allow_sticky=True)),
            ("node_identity_mismatch", "bad_record"))
d = tampered(lambda r: None, mode=0o644)
C.check("a group/other-readable node.json is refused", code(lambda: N.load(d, owners={0, EUID}, allow_sticky=True))[0], "fs_unsafe_path")
d = new_state()
os.symlink(path, os.path.join(d, "node.json"))
C.check("a symlinked node.json is refused", code(lambda: N.load(d, owners={0, EUID}, allow_sticky=True)), ("fs_unsafe_path", "symlink"))
d = new_state()
with open(os.path.join(d, "node.json"), "w") as f:
    f.write("{" + " " * 70000 + "}")
os.chmod(os.path.join(d, "node.json"), 0o600)
C.check("an oversize node.json is refused", code(lambda: N.load(d, owners={0, EUID}, allow_sticky=True))[0], "fs_unsafe_path")
d = new_state()
with open(os.path.join(d, "node.json"), "w") as f:
    f.write("not json")
os.chmod(os.path.join(d, "node.json"), 0o600)
C.check("malformed JSON", code(lambda: N.load(d, owners={0, EUID}, allow_sticky=True)), ("node_identity_mismatch", "bad_record"))
C.check("a missing node.json", code(lambda: N.load(new_state(), owners={0, EUID}, allow_sticky=True)), ("fs_unsafe_path", "missing"))
C.check("owners excluding the file's owner refuse it", code(lambda: N.load(state, owners={EUID + 1}, allow_sticky=True))[0], "fs_unsafe_path")

# ── 2. the binding check ──────────────────────────────────────────────────────────────────────────
print("# binding check (AC-15.1)")
state, nd = prov()
dig = nd.check_binding(FakeLayers())
C.check("matching layers: a digest", (isinstance(dig, str), len(dig)), (True, 64))
C.check("the digest is stable and equals the recorded-layer digest", (nd.check_binding(FakeLayers()), nd.binding_digest()), (dig, dig))
C.check("a boot-session change is NOT a mismatch (it is a barrier, §8.7)", nd.check_binding(FakeLayers(boot="boot-2")), dig)
C.check("a different boot TIME (stepped clock) is neither", nd.check_binding(FakeLayers(boot_time="999.0")), dig)
C.check("the digest names none of the boot data", dig == N.binding_digest(nd.record), True)
C.check("another physical host -> node_identity_mismatch (layer physical_host)", code(lambda: nd.check_binding(FakeLayers(host="host-2"))),
        ("node_identity_mismatch", "physical_host"))
C.check("another OS installation -> node_identity_mismatch (layer os_install)", code(lambda: nd.check_binding(FakeLayers(os_install="os-2"))),
        ("node_identity_mismatch", "os_install"))
C.check("an unreadable layer is `unverifiable`, never a pass", code(lambda: nd.check_binding(FakeLayers(fail={"physical_host": WorkerError("unverifiable", "no dmi")}))),
        ("unverifiable", None))
# a copied node.json (new inode, any copy tool): the state-file layer
copy_dir = new_state()
shutil.copyfile(os.path.join(state, "node.json"), os.path.join(copy_dir, "node.json"))
os.chmod(os.path.join(copy_dir, "node.json"), 0o600)
cp = N.load(copy_dir, owners={0, EUID}, allow_sticky=True)
C.check("a copy of node.json (same bytes, new inode) -> node_identity_mismatch (layer state_file)", code(lambda: cp.check_binding(FakeLayers())),
        ("node_identity_mismatch", "state_file"))
C.check("...while the original still binds", nd.check_binding(FakeLayers()), dig)
# replace by rename keeps the bytes but not the inode
tmp = os.path.join(state, "n.tmp")
shutil.copyfile(os.path.join(state, "node.json"), tmp)
os.chmod(tmp, 0o600)
os.rename(tmp, os.path.join(state, "node.json"))
C.check("replacing the file under the same name (new inode) is detected too",
        code(lambda: N.load(state, owners={0, EUID}, allow_sticky=True).check_binding(FakeLayers())), ("node_identity_mismatch", "state_file"))
# attempts bound elsewhere
state, nd = prov()
C.check("an attempt bound to this node passes", nd.require_attempt_node(nd.uuid), None)
C.check("an attempt bound to another node uuid -> wrong_node", code(lambda: nd.require_attempt_node("other-node")), ("wrong_node", None))
# VM layer
vm = os.path.join(ROOT, "diffdisk")
open(vm, "wb").close()
state, nd = prov(vm_disk=vm)
C.check("the VM disk identity is a layer", nd.record["layers"]["vm"]["path"], vm)
dg = nd.check_binding(FakeLayers())
os.rename(vm, vm + ".old")
open(vm, "wb").close()
C.check("a replaced VM disk -> node_identity_mismatch (layer vm)", code(lambda: nd.check_binding(FakeLayers())), ("node_identity_mismatch", "vm"))
os.remove(vm)
C.check("a missing VM disk -> node_identity_mismatch (layer vm)", code(lambda: nd.check_binding(FakeLayers()))[0], "node_identity_mismatch")
# runtimes
state, nd = prov()
before = nd.check_binding(FakeLayers())
nd.register_runtime("rt-1", daemon_id="d-1", endpoint="unix:///x.sock")
C.check("a registered runtime is listed", nd.record["runtimes"][0]["runtime_id"], "rt-1")
C.check("...and the identity is refreshed with the rewrite (the file the control plane itself replaced)", nd.check_binding(FakeLayers()), before)
C.check("...and survives a reload", [r["runtime_id"] for r in N.load(state, owners={0, EUID}, allow_sticky=True).record["runtimes"]], ["rt-1"])
C.check("a runtime id registers once", code(lambda: nd.register_runtime("rt-1", daemon_id="d-2", endpoint="unix:///y.sock")), ("ownership_mismatch", None))
# reprovision
state, nd = prov()
old = nd.uuid
C.raises_exc("reprovision needs the authorizing principal", ValueError, lambda: N.provision(state, profile="trusted_development", service_uid=EUID, interpreter="/x",
                                                                                         reader=FakeLayers(), owners={0, EUID}, allow_sticky=True, replace=True))
nd2 = N.provision(state, profile="trusted_development", service_uid=EUID, interpreter="/x", reader=FakeLayers(), owners={0, EUID}, allow_sticky=True,
                  replace=True, authorized_by="admin")
C.check("reprovisioning creates a NEW node uuid and keeps the old one as history", (nd2.uuid != old, nd2.record["previous_node_uuids"]), (True, [old]))
C.check("...an attempt bound to the old uuid can only be refused (never transferred)", code(lambda: nd2.require_attempt_node(old)), ("wrong_node", None))
C.check("...and the binding digest changed", nd2.binding_digest() != nd.binding_digest(), True)

# ── 3. the trusted invocation boundary (§5.1, AC-16.3) ────────────────────────────────────────────
print("# trusted invocation boundary")


class Accts:
    def __init__(self, table):
        self.table = table

    def groups(self, uid):
        if uid not in self.table:
            raise WorkerError("unverifiable", "no such account %d" % uid)
        return self.table[uid]


class Console:
    def __init__(self, uids=(), fail=None):
        self.uids, self.fail = set(uids), fail

    def owners(self):
        if self.fail:
            raise self.fail
        return set(self.uids)


SVC, OP = 3001, 3002
A = Accts({SVC: ({"svc"}, {3001}), OP: ({"op", "admin"}, {3002, 80}), 3003: ({"wheel"}, {10}), 3004: ({"sudo"}, {27}), 3005: ({"svc5"}, {0}),
           3006: ({"x"}, {3006}), 0: ({"root"}, {0})})
_, auto = prov(profile="autonomous_isolated", service_uid=SVC, operator_uid=OP)


def inv(nd, **kw):
    args = dict(euid=SVC, accounts=A, console=Console())
    args.update(kw)
    return code(lambda: N.check_invocation(nd, **args))


C.check("autonomous: euid == service uid, not admin, not on the console, not the operator -> allowed", inv(auto), (None, None))
C.check("euid 0 is refused on every profile", (inv(auto, euid=0), inv(prov()[1], euid=0)), (("identity_mismatch", "euid_0"), ("identity_mismatch", "euid_0")))
C.check("autonomous: euid != service uid -> identity_mismatch", inv(auto, euid=SVC + 50), ("identity_mismatch", "not_service_uid"))
for uid, g in ((OP, "admin"), (3003, "wheel"), (3004, "sudo"), (3005, "gid 0")):
    _, n2 = prov(profile="autonomous_isolated", service_uid=uid, operator_uid=9999)
    C.check("autonomous: service uid in %s -> identity_mismatch (admin)" % g, inv(n2, euid=uid), ("identity_mismatch", "service_uid_admin"))
C.check("autonomous: the service uid owns the console/GUI session -> identity_mismatch", inv(auto, console=Console([SVC])), ("identity_mismatch", "service_uid_console"))
C.check("autonomous: someone else on the console is fine", inv(auto, console=Console([OP])), (None, None))
_, same = prov(profile="autonomous_isolated", service_uid=3006, operator_uid=3006)
C.check("autonomous: service uid == operator uid -> identity_mismatch", inv(same, euid=3006), ("identity_mismatch", "service_uid_is_operator"))
C.check("autonomous: an unreadable console is `unverifiable` (fails the gate)", inv(auto, console=Console(fail=WorkerError("unverifiable", "no logind"))), ("unverifiable", None))
C.check("autonomous: an account that cannot be resolved is `unverifiable`", inv(auto, accounts=Accts({})), ("unverifiable", None))
dev = prov()[1]
C.check("trusted_development: an interactive controller session by the operator is fine", inv(dev, euid=SVC_UID, session="controller"), (None, None))
C.check("trusted_development: a scheduler session -> capability_unavailable", inv(dev, euid=SVC_UID, session="scheduler"), ("capability_unavailable", "scheduler_on_trusted_development"))
C.check("trusted_development: an unattended entry point -> capability_unavailable", inv(dev, euid=SVC_UID, unattended=True), ("capability_unavailable", "unattended_on_trusted_development"))
C.check("autonomous: scheduler and unattended are the point of the profile", (inv(auto, session="scheduler"), inv(auto, unattended=True)), ((None, None), (None, None)))
C.check("the profile comes from node.json only (no argument can override it)", "profile" in N.check_invocation.__code__.co_varnames[:N.check_invocation.__code__.co_argcount], False)
# A19 (WF-008B platform scope amendment): one table decides where an AUTONOMOUS node may be reached at all. With the
# production table (Linux only) a macOS host refuses an autonomous node before any identity check - whatever node.json says
# and whatever the session - while trusted development is untouched; an environment variable changes nothing.
for env in ({}, {"WELLFORGE_AUTONOMOUS_MACOS": "1", "WELLFORGE_PLATFORM": "linux"}):
    saved = dict(os.environ)
    os.environ.update(env)
    try:
        with T.autonomous_platforms("linux"):
            tag = "A19%s" % (" (environment cannot re-enable)" if env else "")
            for sess, un in (("controller", False), ("scheduler", True)):
                C.check("%s: autonomous node on macOS (%s) -> capability_unavailable autonomous_deferred" % (tag, sess),
                        inv(auto, platform="darwin", session=sess, unattended=un), ("capability_unavailable", "autonomous_deferred"))
            C.check("%s: ... even for euid 0 the euid-0 refusal still comes first" % tag, inv(auto, platform="darwin", euid=0),
                    ("identity_mismatch", "euid_0"))
            C.check("%s: an unknown platform -> autonomous_unsupported" % tag, inv(auto, platform="sunos"),
                    ("capability_unavailable", "autonomous_unsupported"))
            C.check("%s: Linux passes the platform gate (the identity checks still run)" % tag,
                    (inv(auto, platform="linux"), inv(auto, platform="linux", euid=SVC + 50)), ((None, None), ("identity_mismatch", "not_service_uid")))
            C.check("%s: trusted development on macOS is not affected" % tag,
                    (inv(dev, euid=SVC_UID, platform="darwin"), inv(dev, euid=SVC_UID, platform="darwin", session="scheduler")),
                    ((None, None), ("capability_unavailable", "scheduler_on_trusted_development")))
            C.check("%s: the default platform is the host's" % tag, inv(auto) == (None, None), sys.platform.startswith("linux"))
    finally:
        os.environ.clear()
        os.environ.update(saved)

print("# real accounts and console")
acc = N.SystemAccounts()
import grp  # noqa: E402
import pwd  # noqa: E402
try:
    pw = pwd.getpwuid(EUID)
except KeyError:
    pw = None
if pw is None:       # e.g. a container uid with no passwd entry: the groups cannot be established, so the answer is `unverifiable`
    C.check("a uid with no account entry is `unverifiable`", code(lambda: acc.groups(EUID))[0], "unverifiable")
else:
    names, gids = acc.groups(EUID)
    C.check("real accounts: the primary gid and its group name are reported", (pw.pw_gid in gids, grp.getgrgid(pw.pw_gid).gr_name in names), (True, True))
    want = {grp.getgrgid(g).gr_name for g in os.getgrouplist(pw.pw_name, pw.pw_gid) if g in {x.gr_gid for x in grp.getgrall()}}
    C.check("real accounts agree with getgrouplist", set(names) >= want, True)
C.check("an unknown uid is `unverifiable`", code(lambda: acc.groups(4_000_000_123))[0], "unverifiable")
cons = N.SystemConsole()
if sys.platform == "darwin":
    C.check("macOS console owner is /dev/console's owner", cons.owners(), {os.stat("/dev/console").st_uid})
sd = new_state()
for i, body in enumerate(("UID=1000\nSEAT=seat0\nTYPE=wayland\n", "UID=1001\nTYPE=x11\n", "UID=1002\nTYPE=tty\n", "UID=1003\nSEAT=\nTYPE=unspecified\n")):
    with open(os.path.join(sd, "s%d" % i), "w") as f:
        f.write(body)
C.check("Linux logind: SEAT= or TYPE=x11|wayland count; a plain tty or no seat does not", N.SystemConsole(platform="linux", sessions_dir=sd).owners(), {1000, 1001})
C.check("Linux: no logind (directory absent) -> no console sessions known", N.SystemConsole(platform="linux", sessions_dir=os.path.join(sd, "none")).owners(), set())
os.chmod(sd, 0)
if EUID != 0:
    C.check("Linux: an unreadable sessions directory is `unverifiable`", code(lambda: N.SystemConsole(platform="linux", sessions_dir=sd).owners())[0], "unverifiable")
os.chmod(sd, 0o700)
with open(os.path.join(sd, "s9"), "w") as f:
    f.write("UID=abc\nSEAT=seat0\n")
C.check("Linux: a malformed session file is `unverifiable`", code(lambda: N.SystemConsole(platform="linux", sessions_dir=sd).owners())[0], "unverifiable")
C.check("another platform: unverifiable", code(lambda: N.SystemConsole(platform="plan9").owners())[0], "unverifiable")

# ── 4. the real layer readers (UNVERIFIED sources, §8.9) ──────────────────────────────────────────
print("# real layer readers")
rd = N.default_layers()
if sys.platform == "darwin":
    def tool(*argv):
        return subprocess.run(argv, capture_output=True, text=True).stdout
    ioreg = tool("ioreg", "-rd1", "-c", "IOPlatformExpertDevice")
    plat = ioreg.split('"IOPlatformUUID" = "')[1].split('"')[0]
    C.check("macOS physical host: gethostuuid(2) == ioreg IOPlatformUUID", rd.physical_host().upper(), plat.upper())
    vol = [ln for ln in tool("diskutil", "info", "/").splitlines() if ln.strip().startswith("Volume UUID:")][0].split(":")[1].strip()
    C.check("macOS OS installation: getattrlist(ATTR_VOL_UUID) of / == diskutil Volume UUID", rd.os_install().upper(), vol.upper())
    C.check("macOS boot session == sysctl kern.bootsessionuuid", rd.boot_session(), tool("sysctl", "-n", "kern.bootsessionuuid").strip())
    bt = tool("sysctl", "-n", "kern.boottime")
    sec = int(bt.split("sec = ")[1].split(",")[0])
    C.check("macOS boot time (diagnostic) == kern.boottime seconds", int(float(rd.boot_time())), sec)
    C.check("the readers agree with procid's boot identity", rd.boot_session(), __import__("forgeworker.procid", fromlist=["x"]).default_reader().boot_session())
    f = os.path.join(ROOT, "birth")
    open(f, "w").close()
    out = tool("stat", "-f", "%B", f).strip()
    C.check("macOS: st_birthtime == stat(1) %B (the state-file layer)", int(os.stat(f).st_birthtime), int(out))
else:
    # no assertion about the real host's DMI/machine-id here: an unprovisioned Linux/container host must say `unverifiable`
    c1 = code(rd.physical_host)
    C.check("Linux physical host: absent root-owned DMI copy -> unverifiable (or a real value)", c1[0] in (None, "unverifiable"), True)
    if os.path.exists("/etc/machine-id") and open("/etc/machine-id").read().strip():
        C.check("Linux OS installation == /etc/machine-id", rd.os_install(), open("/etc/machine-id").read().strip())
    C.check("Linux boot session == /proc/sys/kernel/random/boot_id", rd.boot_session(), open("/proc/sys/kernel/random/boot_id").read().strip())
# Linux reader on a fixture tree (runs on every platform)
# The fixture tree lives under the temp root, which on Linux CI is the sticky world-writable /tmp: allow_sticky=True
# as every other fixture in this file passes (the sticky-chain rules themselves are pinned in the fs suite).
lt = new_state()
proc = os.path.join(lt, "proc")
os.makedirs(os.path.join(proc, "sys", "kernel", "random"))
with open(os.path.join(proc, "sys", "kernel", "random", "boot_id"), "w") as f:
    f.write("11111111-2222-3333-4444-555555555555\n")
hostf, mid = os.path.join(lt, "product_uuid"), os.path.join(lt, "machine-id")
with open(hostf, "w") as f:
    f.write("HOST-UUID\n")
with open(mid, "w") as f:
    f.write("abcdef0123456789\n")
os.chmod(hostf, 0o600)
lr = N.LinuxLayers(proc=proc, host_uuid_file=hostf, machine_id_file=mid, owners={0, EUID}, allow_sticky=True)
C.check("Linux reader (fixture): host, install, boot", (lr.physical_host(), lr.os_install(), lr.boot_session()),
        ("HOST-UUID", "abcdef0123456789", "11111111-2222-3333-4444-555555555555"))
C.check("Linux: the DMI copy missing -> unverifiable", code(N.LinuxLayers(proc=proc, host_uuid_file=hostf + ".no", machine_id_file=mid, owners={0, EUID}, allow_sticky=True).physical_host)[0], "unverifiable")
os.chmod(hostf, 0o666)
C.check("Linux: a writable DMI copy -> refused (fs_unsafe_path)", code(lr.physical_host)[0], "fs_unsafe_path")
os.chmod(hostf, 0o600)
with open(mid, "w") as f:
    f.write("\n")
C.check("Linux: an empty machine-id -> unverifiable", code(lr.os_install)[0], "unverifiable")
C.check("Linux: no boot_id -> unverifiable", code(N.LinuxLayers(proc=os.path.join(lt, "noproc"), host_uuid_file=hostf, machine_id_file=mid, owners={0, EUID}, allow_sticky=True).boot_session)[0], "unverifiable")

# ── 5. the clocks (§8.5, verified on this host) ───────────────────────────────────────────────────
print("# clocks")
mc = CK.MonotonicClock()
if sys.platform == "darwin":
    C.check("macOS deadline clock is CLOCK_MONOTONIC", (mc.source, mc.sleep_inclusive), ("CLOCK_MONOTONIC", True))
    a = time.clock_gettime(time.CLOCK_MONOTONIC)
    b = time.clock_gettime(time.CLOCK_UPTIME_RAW)
    bt = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True).stdout
    boot = int(bt.split("sec = ")[1].split(",")[0]) + int(bt.split("usec = ")[1].split(" ")[0]) / 1e6
    C.check("macOS: CLOCK_MONOTONIC tracks wall time since boot (continuous: sleep is counted), within a second",
            abs((time.time() - boot) - a) < 1.0, True)
    C.check("macOS: CLOCK_UPTIME_RAW is a separate counter, never selected", mc._id != time.CLOCK_UPTIME_RAW and abs(b - a) >= 0, True)
    C.check("macOS: time.monotonic() is mach_absolute_time (Apple: not counting sleep) and is not the deadline clock",
            (time.get_clock_info("monotonic").implementation, mc.source != "mach_absolute_time()"), ("mach_absolute_time()", True))
elif sys.platform.startswith("linux"):
    C.check("Linux deadline clock is CLOCK_BOOTTIME", (mc.source, mc.sleep_inclusive), ("CLOCK_BOOTTIME", True))
    mono_first = time.clock_gettime(time.CLOCK_MONOTONIC)
    C.check("Linux: CLOCK_BOOTTIME >= CLOCK_MONOTONIC (it also counts suspend)", time.clock_gettime(time.CLOCK_BOOTTIME) >= mono_first, True)
C.true("the clock gate: a sleep-inclusive clock passes", N.check_clock(mc) is None)
fake = CK.FakeClock()
fake.sleep_inclusive = False
C.check("the clock gate: a sleep-excluding clock is refused (unverifiable)", code(lambda: N.check_clock(fake))[0], "unverifiable")

# ── 6. the data-root evidence readers T6 injects ──────────────────────────────────────────────────
print("# data-root evidence")
dr = os.path.join(ROOT, "dataroot")
os.makedirs(dr, mode=0o700)
r1 = N.identity_reader(dr)
v1 = r1()
C.check("evidence is a non-empty string", (isinstance(v1, str), bool(v1)), (True, True))
C.check("stable while the data root is the same", r1(), v1)
os.rename(dr, dr + ".restored-from-backup")
os.makedirs(dr, mode=0o700)
C.check("a replaced/restored data root (new inode) reads differently", r1() != v1, True)
C.check("a missing data root cannot be read (T6 maps it to `unverifiable`)", code(N.identity_reader(os.path.join(ROOT, "nope")))[0], "unverifiable")
os.symlink(dr, os.path.join(ROOT, "dr-link"))
C.check("a symlinked data root is refused", code(N.identity_reader(os.path.join(ROOT, "dr-link")))[0], "unverifiable")
C.check("a relative path is refused", code(N.identity_reader("relative/dir"))[0], "unverifiable")
plain = os.path.join(ROOT, "plainfile")
open(plain, "w").close()
C.check("the evidence names the kind of thing (a file reads differently from a directory)", N.identity_reader(plain)().split(":")[0], "file")

import fakedocker as FD  # noqa: E402
from forgeworker import runtime as R  # noqa: E402
from forgeworker.clock import FakeClock  # noqa: E402

sockdir = os.path.realpath(tempfile.mkdtemp(prefix="fn", dir="/tmp"))
os.chmod(sockdir, 0o700)
fake_d = FD.FakeDocker(os.path.join(sockdir, "d.sock"), daemon_id="dm-1")
fake_d.start()
try:
    image = fake_d.add_image()
    clk = FakeClock()
    st_dir = new_state()
    kw = dict(clock=clk, sleeper=lambda s: clk.advance(1.0), allow_sticky=True, trusted_peers=T.trusted_peers())
    rdr = N.identity_reader(dr)
    rt = R.Runtime.register(st_dir, "rt-n", fake_d.path, canary_image=image, authorized_by="admin", data_root_reader=rdr, **kw)
    cl = T.docker_client(fake_d.path, clock=clk)
    cl.negotiate()
    C.check("the real reader plugs into T6 registration: continuity holds", rt.check_continuity(cl).state, "continuous")
    os.rename(dr, dr + ".2")
    os.makedirs(dr, mode=0o700)
    r = rt.check_continuity(cl)
    C.check("a restored/cloned data root -> unknown(data_root_changed)", (r.state, "data_root_changed" in r.reasons), ("unknown", True))
finally:
    fake_d.stop()
    shutil.rmtree(sockdir, ignore_errors=True)


# ══ 7. doctor (read-only) incl. store-rollback detection: needs SQLite >= 3.51.3 (WF_REQUIRE_STORE=1 makes that mandatory) ══
import sqlite3  # noqa: E402

if sqlite3.sqlite_version_info < (3, 51, 3):
    if os.environ.get("WF_REQUIRE_STORE"):
        C.failed += 1
        print("  FAIL: the doctor section needs SQLite >= 3.51.3 (this: %s) and WF_REQUIRE_STORE is set" % sqlite3.sqlite_version)
    else:
        print("# SKIPPED: the doctor section needs SQLite >= 3.51.3 (this: %s); CI sets WF_REQUIRE_STORE=1. This is not a verification."
              % sqlite3.sqlite_version)
    T.cleanup(ROOT)
    C.done()

import hashlib  # noqa: E402

import forgerun_testlib as FT  # noqa: E402
from forgerun import Store  # noqa: E402
from forgerun import obligations as OB  # noqa: E402
from forgerun.errors import StoreError  # noqa: E402
from forgerun import migrations as MIG  # noqa: E402
from forgeworker import closure as CL  # noqa: E402
from forgeworker import doctor as DOC  # noqa: E402
from forgeworker import fence as F  # noqa: E402
from forgeworker import dockerapi as D  # noqa: E402

sys.path.insert(0, os.path.join(HERE, "fixtures", "forgeworker-closure"))
import build as B  # noqa: E402

print("# doctor")


def mk(path, data=b"x", mode=0o755):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    os.chmod(path, mode)
    return path


class Flags:
    isolated = no_site = 1


def install(root):
    """A fixture 'protected installation' (a Python-shaped tree of non-runnable images) under `root`."""
    img = B.macho(deps=[("load", "/usr/lib/libSystem.B.dylib")]) if sys.platform == "darwin" else B.elf()
    exe = mk(os.path.join(root, "py", "bin", "python3"), img)
    std = os.path.join(root, "py", "lib", "python3")
    mk(os.path.join(std, "os.py"), b"#\n")
    pkg = os.path.join(root, "pkg")
    mk(os.path.join(pkg, "mod.py"), b"#\n")
    git = mk(os.path.join(root, "git", "bin", "git"), img)
    core = os.path.join(root, "git", "libexec", "git-core")
    mk(os.path.join(core, "git-x"), img)
    for d in (root, os.path.join(root, "py"), os.path.join(root, "py", "bin"), os.path.join(root, "py", "lib"), std, pkg,
              os.path.join(root, "git"), os.path.join(root, "git", "bin"), os.path.join(root, "git", "libexec"), core):
        os.chmod(d, 0o755)
    return dict(exe=exe, git=git, core=core, closure=dict(executable=exe, prefixes=[os.path.join(root, "py")], sys_paths=[std, pkg],
                                                           modules=[os.path.join(std, "os.py"), os.path.join(pkg, "mod.py")],
                                                           flags=Flags(), env={"PATH": "/usr/bin"}))


class Env:
    """One node + one installation + one store with a lease, all in a private tree."""

    def __init__(self, profile="trusted_development", layers=None, with_store=True, **node_kw):
        self.root = os.path.join(ROOT, uniq("d"))
        os.makedirs(self.root, mode=0o755)
        self.inst = install(os.path.join(self.root, "inst"))
        self.state = os.path.join(self.root, "state")
        os.makedirs(self.state, mode=0o700)
        self.runs = os.path.join(self.root, "runs")
        os.makedirs(self.runs, mode=0o700)
        self.layers = layers or FakeLayers()
        kw = dict(profile=profile, service_uid=SVC_UID, operator_uid=None if profile == "trusted_development" else SVC_UID + 1,
                  interpreter=self.inst["exe"], git=self.inst["git"], git_exec_path=self.inst["core"], reader=self.layers,
                  owners={0, EUID}, allow_sticky=True)
        kw.update(node_kw)
        self.node = N.provision(self.state, **kw)
        self.world = FT.World(os.path.join(self.root, "w"), "w") if with_store else None
        self.k = self.world.lease(dur=86400) if with_store else None
        self.policy = CL.Policy(anchor=self.root)

    def run(self, **kw):
        args = dict(runs_root=self.runs, store_path=self.world.s.location.path if self.world else None, owners={0, EUID},
                    allow_sticky=True, layers=self.layers, policy=self.policy, closure=self.inst["closure"], euid=SVC_UID,
                    accounts=Accts({SVC_UID: ({"staff"}, {20})}), console=Console())
        args.update(kw)
        return DOC.run(self.state, **args)

    def journal(self, run=None, attempt=None, lines=()):
        run, attempt = run or self.k["run_id"], attempt or self.k["attempt_id"]
        d = os.path.join(self.runs, run, attempt)
        os.makedirs(d, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(d, "ops.journal"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        for ln in lines:
            os.write(fd, (json.dumps(ln) + "\n").encode())
        os.close(fd)
        return os.path.join(d, "ops.journal")


def chk(rep, name):
    return next(c for c in rep["checks"] if c["name"] == name)


e = Env()
rep = e.run()
bad = [(c["name"], c.get("code"), c["detail"]) for c in rep["checks"] if not c["ok"]]
C.check("a consistent node, installation and store: every check ok", (rep["ok"], bad), (True, []))
C.check("the checks run", [c["name"] for c in rep["checks"]],
        ["node", "invocation", "clock", "closure", "store", "store_schema", "store_rollback"])
C.check("no obligations listing unless asked", rep["obligations"], None)

print("# doctor is read-only and never executes anything")
snap_files = []
for base in (e.state, e.runs):
    for dp, dn, fn in os.walk(base):
        for n in fn:
            p = os.path.join(dp, n)
            snap_files.append((p, os.stat(p).st_mtime_ns, hashlib.sha256(open(p, "rb").read()).hexdigest()))
db = e.world.s.location.path
db_before = hashlib.sha256(open(db, "rb").read()).hexdigest()
EV = []
WATCH = [False]


def spy(event, args):
    if WATCH[0] and event in ("subprocess.Popen", "os.exec", "os.posix_spawn", "os.spawn", "os.system", "os.fork", "os.forkpty"):
        EV.append(event)
    if WATCH[0] and event == "ctypes.dlopen" and args[0] is not None:
        EV.append(event)


sys.addaudithook(spy)
WATCH[0] = True
try:
    e.run(obligations=True)
finally:
    WATCH[0] = False
C.check("doctor spawns no process and loads no library file", EV, [])
after = []
for base in (e.state, e.runs):
    for dp, dn, fn in os.walk(base):
        for n in fn:
            p = os.path.join(dp, n)
            after.append((p, os.stat(p).st_mtime_ns, hashlib.sha256(open(p, "rb").read()).hexdigest()))
C.check("state dir and runs root files untouched (names, mtimes, bytes)", sorted(after), sorted(snap_files))
C.check("the store's database bytes untouched", hashlib.sha256(open(db, "rb").read()).hexdigest(), db_before)

print("# doctor reports every failure as a check with its code")
r = Env(layers=FakeLayers(host="h1"))
r.layers.host = "h2"
rep = r.run()
C.check("node: another host -> node_identity_mismatch", (chk(rep, "node")["ok"], chk(rep, "node")["code"]), (False, "node_identity_mismatch"))
C.check("...and the report is not ok", rep["ok"], False)
rep = e.run(euid=0)
C.check("invocation: euid 0 -> identity_mismatch", (chk(rep, "invocation")["ok"], chk(rep, "invocation")["code"]), (False, "identity_mismatch"))
a = Env(profile="autonomous_isolated")
rep = a.run(accounts=Accts({SVC_UID: ({"admin"}, {80})}))
C.check("invocation: autonomous service uid in `admin` -> identity_mismatch", (chk(rep, "invocation")["ok"], chk(rep, "invocation")["code"]), (False, "identity_mismatch"))
rep = a.run(console=Console([SVC_UID]))
C.check("invocation: autonomous service uid on the console -> identity_mismatch", chk(rep, "invocation")["code"], "identity_mismatch")
rep = a.run(euid=SVC_UID + 7)
C.check("invocation: autonomous euid != service uid -> identity_mismatch", chk(rep, "invocation")["code"], "identity_mismatch")
rep = e.run(session="scheduler")
C.check("invocation: scheduler on a trusted-development node -> capability_unavailable", chk(rep, "invocation")["code"], "capability_unavailable")
rep = e.run(unattended=True)
C.check("invocation: unattended on a trusted-development node -> capability_unavailable", chk(rep, "invocation")["code"], "capability_unavailable")
fk = CK.FakeClock()
fk.sleep_inclusive = False
rep = e.run(clock=fk)
C.check("clock: a sleep-excluding clock fails", (chk(rep, "clock")["ok"], chk(rep, "clock")["code"]), (False, "unverifiable"))
# closure
c2 = Env()
mk(os.path.join(c2.root, "inst", "pkg", "evil.pth"), b"import os\n")
rep = c2.run()
cc = chk(rep, "closure")
C.check("closure: a planted .pth -> closure_unverified naming it", (cc["ok"], cc["code"], any("evil.pth" in str(f) for f in cc["findings"])), (False, "closure_unverified", True))
c3 = Env()
c3.inst["closure"]["env"] = {"DYLD_LIBRARY_PATH": "/x"}
C.check("closure: loader environment -> closure_unverified", chk(c3.run(closure=c3.inst["closure"]), "closure")["code"], "closure_unverified")
c4 = Env(interpreter=os.path.join(ROOT, "somewhere-else", "python3"))
C.check("closure: not the interpreter recorded in node.json -> closure_unverified", chk(c4.run(), "closure")["code"], "closure_unverified")
n0 = Env()
os.remove(os.path.join(n0.state, "node.json"))
rep = n0.run()
C.check("a missing node.json: doctor does not raise, the node check fails", (rep["ok"], chk(rep, "node")["ok"], chk(rep, "node")["code"]), (False, False, "fs_unsafe_path"))
C.check("...and nothing that needs the node pretends to pass", [c["name"] for c in rep["checks"] if c["name"] in ("invocation", "closure") and c["ok"]], [])

print("# store-rollback detection (AC-15.1)")
rb = Env()
# a journal naming an attempt the store lacks (store restored from a backup while the runs root remains)
rb.journal(run="r-gone", attempt="a-gone", lines=[{"ev": "lock.acquired", "lock": "ops", "role": "controller", "run": "r-gone", "attempt": "a-gone"}])
rep = rb.run()
cr = chk(rep, "store_rollback")
C.check("a journal names an attempt the store lacks -> store_corrupted naming the journal", (cr["ok"], cr["code"], "r-gone/a-gone" in cr["detail"]),
        (False, "store_corrupted", True))
C.check("...and the whole report refuses", rep["ok"], False)
ok = Env()
ok.journal(lines=[{"ev": "lock.acquired", "lock": "ops", "role": "controller"}])
C.check("a journal of a known attempt passes", chk(ok.run(), "store_rollback")["ok"], True)
ok2 = Env()
ok2.journal(run=ok2.k["run_id"], attempt="a-other", lines=[{"ev": "lock.acquired"}])
C.check("an unknown attempt under a known run -> store_corrupted", chk(ok2.run(), "store_rollback")["code"], "store_corrupted")
ok3 = Env()
other_run = ok3.world.s.create_run(request_id="w-run2", feature="wf008b", command="implement", plan_bytes=ok3.world.plan)["run_id"]
ok3.journal(run=other_run, attempt=ok3.k["attempt_id"], lines=[{"ev": "lock.acquired"}])
C.check("an attempt that exists under ANOTHER run is not the attempt that journal names", chk(ok3.run(), "store_rollback")["code"], "store_corrupted")
ob = Env()
ob.journal(lines=[{"ev": "adopted", "name": "wf-x", "nonce": "n", "object_id": "c" * 64, "obligation": "ob-missing"}])
C.check("an `adopted` line naming an obligation the store lacks -> store_corrupted", (chk(ob.run(), "store_rollback")["code"]), "store_corrupted")
om = Env()
om.journal(lines=[{"ev": "may_execute", "op": "containers.create", "name": "wf-lost", "nonce": "n-lost", "role": "controller"}])
C.check("a may_execute naming a resource (name, nonce) with no obligation -> store_corrupted", chk(om.run(), "store_rollback")["code"], "store_corrupted")
om2 = Env()
OB.bind_attempt(om2.world.s, attempt_id=om2.k["attempt_id"], holder=om2.k["holder"], token=om2.k["token"], node_id="n", node_binding_digest=FT.DIGEST,
                runtime_id="rt-1", profile="trusted_development", request_id="b1")
obl = OB.open(om2.world.s, holder=om2.k["holder"], token=om2.k["token"], attempt_id=om2.k["attempt_id"], kind="container", role="worker", name="wf-known",
              nonce="n-known", runtime_id="rt-1", daemon_id="d1", endpoint="unix:///x", request_id="o1")["obligation_id"]
om2.journal(lines=[{"ev": "may_execute", "op": "containers.create", "name": "wf-known", "nonce": "n-known"},
                   {"ev": "adopted", "name": "wf-known", "nonce": "n-known", "object_id": "c" * 64, "obligation": obl},
                   {"ev": "may_execute", "op": "containers.start", "name": None, "nonce": None}])
C.check("known obligations (by id, and by name+nonce); a may_execute without a resource name is fine", chk(om2.run(), "store_rollback")["ok"], True)
ug = Env()
jp = ug.journal(lines=[{"ev": "lock.acquired"}])
os.chmod(jp, 0o666)
cr = chk(ug.run(), "store_rollback")
C.check("an unreadable journal blocks (never read as absent)", (cr["ok"], cr["code"]), (False, "fs_unsafe_path"))
os.chmod(jp, 0o600)
with open(jp, "ab") as f:
    f.write(b"{torn")
C.check("a torn tail is a corrupt line, not a rollback", chk(ug.run(), "store_rollback")["ok"], True)
nostore = Env(with_store=False)
rep = nostore.run(store_path=os.path.join(nostore.root, "no", "store.db"))
C.check("no store and no journals: nothing to roll back, but the store check says there is no store", (chk(rep, "store")["ok"], chk(rep, "store")["code"], chk(rep, "store_rollback")["ok"]),
        (False, "store_absent", True))
nostore.journal(run="r1", attempt="a1", lines=[{"ev": "lock.acquired"}])
rep = nostore.run(store_path=os.path.join(nostore.root, "no", "store.db"))
C.check("no store but a journal exists -> store_corrupted (the store was lost)", chk(rep, "store_rollback")["code"], "store_corrupted")

print("# a development-only v2 store from before remediation r2 is neither treated as upgraded nor touched")
old = Env()
raw = FT.raw_conn(old.world.s)
raw.execute("DROP TRIGGER meta_no_replace_upd")                     # a guard added by remediation r2 (N3)
raw.execute("UPDATE meta SET value = ? WHERE key = 'schema_contract'", (MIG.contract(raw),))
if raw.in_transaction:
    raw.commit()
raw.close()
old.world.s.close()
dbp = old.world.s.location.path
before = hashlib.sha256(open(dbp, "rb").read()).hexdigest()
try:
    Store.open(old.world.repo).close()
    opens = True
except StoreError:
    opens = False
C.check("(the hazard) Store.open accepts that store: its recorded contract matches its own, altered, objects", opens, True)
before = hashlib.sha256(open(dbp, "rb").read()).hexdigest()
rep = old.run(store_path=dbp)
cs = chk(rep, "store_schema")
C.check("doctor: not the current v2 contract -> schema_unsupported, named as not upgraded", (cs["ok"], cs["code"], "not treated as upgraded" in cs["detail"]),
        (False, "schema_unsupported", True))
C.check("...the report refuses", rep["ok"], False)
C.check("doctor did not modify or destroy it", hashlib.sha256(open(dbp, "rb").read()).hexdigest(), before)
fresh = Env()
C.check("the current contract equals a freshly migrated v2 store's", DOC.expected_contract(), MIG.contract(FT.raw_conn(fresh.world.s)))
C.check("a fresh store passes the schema check", chk(fresh.run(), "store_schema")["ok"], True)
orig = DOC.store_check_runtime
DOC.store_check_runtime = lambda: (_ for _ in ()).throw(StoreError("sqlite_unsupported", "the linked SQLite is too old"))
try:
    rep = fresh.run()
finally:
    DOC.store_check_runtime = orig
C.check("an unsupported SQLite is a failed `store` check (code sqlite_unsupported), not a crash", (chk(rep, "store")["ok"], chk(rep, "store")["code"]),
        (False, "sqlite_unsupported"))
C.check("...and nothing later reads the store", [c["name"] for c in rep["checks"] if c["name"] in ("store_schema", "store_rollback")], [])

print("# obligations (doctor --obligations)")
rep = om2.run(obligations=True)
C.check("obligations are listed through forgerun.list_obligations", [o["obligation_id"] for o in rep["obligations"]], [obl])
C.check("...read-only: the same rows the library returns", rep["obligations"], OB.list_obligations(om2.world.s))

print("# untracked running containers on a runtime (AC-15.1)")
import fakedocker as FD  # noqa: E402,F811

sockdir2 = os.path.realpath(tempfile.mkdtemp(prefix="fu", dir="/tmp"))
os.chmod(sockdir2, 0o700)
fk2 = FD.FakeDocker(os.path.join(sockdir2, "d.sock"), daemon_id="dm-u")
fk2.start()
try:
    img = fk2.add_image()
    cl2 = T.docker_client(fk2.path, allow_unfenced=True)
    cl2.negotiate()
    lab = {"wf.role": "worker", "wf.runtime": "rt-1", "wf.run": "r", "wf.attempt": "a", "wf.nonce": "n-stray"}
    cid = cl2.container_create("wf-stray", {"Image": img, "Labels": lab})["Id"]
    cl2.container_start(cid)
    other = cl2.container_create("someone-elses", {"Image": img, "Labels": {"app": "x"}})["Id"]
    cl2.container_start(other)
    rows = OB.list_obligations(om2.world.s, include_terminal=True)
    try:
        DOC.untracked_running(cl2, rows, "rt-1")
        got = None
    except StoreError as err:
        got = (err.code, cid in err.message, other in err.message)
    C.check("untracked labelled running container -> store_corrupted naming only it", got, ("store_corrupted", True, False))
    rep = om2.run(client=cl2, runtime_id="rt-1")
    C.check("doctor reports it as the `untracked_containers` check", (chk(rep, "untracked_containers")["ok"], chk(rep, "untracked_containers")["code"]), (False, "store_corrupted"))
    C.check("other runtimes' labels are not this runtime's business", DOC.untracked_running(cl2, rows, "rt-9"), None)
    cn = cl2.container_create("wf-canary-rt-1-1", {"Image": img, "Labels": {"wf.role": "canary", "wf.runtime": "rt-1", "wf.nonce": "nc"}})["Id"]
    cl2.container_start(cn)
    cl2.container_kill(cid)
    C.check("accepted after it exits - the runtime's own running canary is a ledger object, not an untracked container",
            DOC.untracked_running(cl2, rows, "rt-1"), None)
    rows2 = rows + [{"runtime_id": "rt-1", "object_id": None, "name": "wf-stray", "nonce": "n-stray"}]
    C.check("a container the store tracks by name+nonce is tracked (running or not)", DOC.untracked_running(cl2, rows2, "rt-1"), None)
    rows3 = rows + [{"runtime_id": "rt-1", "object_id": cid, "name": "x", "nonce": "y"}]
    C.check("a container the store tracks by object id is tracked", DOC.untracked_running(cl2, rows3, "rt-1"), None)
    C.check("nothing is ever deleted by the doctor", [r for r in fk2.seen() if r["method"] == "DELETE"], [])
    C.check("...the stray container still exists", cid in fk2.containers, True)
finally:
    fk2.stop()
    shutil.rmtree(sockdir2, ignore_errors=True)

T.cleanup(ROOT)
C.done()
