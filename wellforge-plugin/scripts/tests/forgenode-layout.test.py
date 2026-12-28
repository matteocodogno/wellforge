#!/usr/bin/env python3
"""forgenode layout, config and error set (WF-008B T1): plan §2 (every row, both platforms, staging prefix), §5.1 (slots),
§8 (the closed code set pinned to the plan text), AC-10 (a configuration cannot carry a capability)."""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import config as CF  # noqa: E402
from forgenode import errors as E  # noqa: E402
from forgenode import layout as L  # noqa: E402

C = T.Checker("forgenode-layout")
ROOT = T.make_tmp()
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
PLAN = os.path.join(REPO, "specs", "20261211-autonomous-deployment", "plan.md")

# ── §2 table, production paths ─────────────────────────────────────────────────────────────────────
mac, lin = L.Layout("darwin"), L.Layout("linux")
C.check("mac install root", mac.install_root, "/Library/WellForge")
C.check("linux install root", lin.install_root, "/opt/wellforge")
C.check("mac node config", mac.node_config, "/Library/WellForge/etc/deployment.json")
C.check("linux node config", lin.node_config, "/etc/wellforge/deployment.json")
C.check("mac state", mac.state_dir, "/Library/Application Support/WellForge/state")
C.check("linux state", lin.state_dir, "/var/lib/wellforge/state")
C.check("mac ipc", mac.ipc_dir, "/Library/Application Support/WellForge/ipc")
C.check("linux ipc", lin.ipc_dir, "/run/wellforge")
C.check("mac lima home", mac.lima_home, "/Library/Application Support/WellForge/lima")
C.check("linux has no lima", lin.lima_home, None)
C.check("mac bootstrap log", mac.bootstrap_log, "/Library/Logs/WellForge/bootstrap.log")
C.check("linux cred file", lin.credential_file("ANTHROPIC_API_KEY"), "/etc/wellforge/credentials/ANTHROPIC_API_KEY.cred")
C.check("mac has no cred file (keychain)", mac.credential_file("ANTHROPIC_API_KEY"), None)
C.check("linux product uuid is WF-008A's constant", lin.product_uuid, __import__("forgeworker.node", fromlist=["x"]).LINUX_HOST_UUID_FILE)
C.check("mac docker socket under the private Lima home", mac.docker_socket(401),
        "/Library/Application Support/WellForge/lima/wellforge-node/sock/docker.sock")
C.check("linux docker socket", lin.docker_socket(401), "/run/user/401/docker.sock")
C.check("mac git is CLT", mac.git, "/Library/Developer/CommandLineTools/usr/bin/git")
C.check("mac xcrun shim refused", L.REFUSED_GIT["darwin"], ("/usr/bin/git",))
C.check("identities", (mac.service_user, mac.ops_group, lin.service_user, lin.ops_group),
        ("_wellforge", "_wellforge_ops", "wellforge", "wellforge-ops"))
C.check("mac definitions", sorted(mac.service_definitions.values()),
        ["/Library/LaunchDaemons/dev.wellforge.lima.plist", "/Library/LaunchDaemons/dev.wellforge.node.plist"])
C.check("linux definitions", sorted(lin.service_definitions.values()),
        # WF-008C D1 amendment (2026-12-22): + the guest-local egress guard's unit, check unit and timer
        ["/etc/systemd/system/wellforge-egress-guard-check.service", "/etc/systemd/system/wellforge-egress-guard-check.timer",
         "/etc/systemd/system/wellforge-egress-guard.service", "/etc/systemd/system/wellforge-node.service",
         "/etc/systemd/user/wellforge-docker.service", "/etc/tmpfiles.d/wellforge.conf"])

# modes and owners (plan §2 column 4)
want = {"state": ("service", "service", 0o700), "ipc": ("service", "ops", 0o750), "incoming": ("root", "root", 0o700),
        "node_config": ("root", "root", 0o644), "credentials": ("root", "root", 0o700), "product_uuid": ("root", "root", 0o444),
        "bootstrap_logs": ("root", "root", 0o700), "lima_home": ("service", "service", 0o700)}
for lay in (mac, lin):
    for e in lay.entries():
        if e.key in want:
            C.check("%s %s owner/group/mode" % (lay.platform, e.key), (e.owner, e.group, e.mode), want[e.key])
        C.true("%s %s: no group/other write unless the ops dir" % (lay.platform, e.key), not (e.mode & 0o022))
        if e.owner == "root" and e.kind == "dir":
            C.true("%s %s: a root dir is never service-writable" % (lay.platform, e.key), e.group != "service" or not e.mode & 0o020)
    keys = [e.key for e in lay.entries()]
    C.check("%s entries unique" % lay.platform, len(keys), len(set(keys)))

# staging prefix
st = L.Layout("darwin", root=ROOT)
C.check("staging prefixes install root", st.install_root, ROOT + "/Library/WellForge")
C.true("staging prefixes every entry", all(e.path.startswith(ROOT + "/") for e in st.entries()))
C.check("keychain is never prefixed", L.SYSTEM_KEYCHAIN, "/Library/Keychains/System.keychain")
C.raises_exc("relative staging root refused", ValueError, lambda: L.Layout("darwin", root="tmp/x"))
C.raises_exc("/ as staging root refused", ValueError, lambda: L.Layout("darwin", root="/"))
C.raises("unknown platform", "unsupported_platform", lambda: L.Layout("win32"))
C.raises_exc("release id with a slash", ValueError, lambda: mac.release_dir("../x"))
C.check("exit codes (plan §6)", (L.EXIT_STOPPED, L.EXIT_FIRST_STAGE, L.EXIT_INTERNAL, L.EXIT_TRANSIENT), (0, 3, 70, 75))

# ── §8: the closed code set equals the plan's list ─────────────────────────────────────────────────────
with open(PLAN, encoding="utf-8") as f:
    text = f.read()
m = re.search(r"`NodeError` codes \(closed set\):(.*?)Each carries", text, re.S)
C.true("plan §8 lists the codes", m)
if m:
    C.check("CODES == plan §8", sorted(E.CODES), sorted(re.findall(r"`([a-z_]+)`", m.group(1))))
C.raises_exc("unknown code is a programming error", ValueError, lambda: E.NodeError("nope", "x"))

# ── config ─────────────────────────────────────────────────────────────────────────────────────────────
good = T.sample_config()
C.check("sample validates", CF.validate(good)["target"], "none")
C.check("target scheduler accepted (T12, A21)", CF.validate(dict(good, target="scheduler"))["target"], "scheduler")
C.check("slot names", CF.slot_names(good), ("ANTHROPIC_API_KEY",))
for desc, over, code in [
    ("unknown key (a network policy) refused - AC-10", {"network_policy": "unrestricted"}, "config_invalid"),
    ("unknown target refused", {"target": "controller"}, "config_invalid"),
    ("service == operator refused", {"operator": {"user": "x", "uid": 401}}, "config_invalid"),
    ("root service refused", {"service": {"user": "_wellforge", "uid": 0, "gid": 401}}, "config_invalid"),
    ("OAuth slot refused (D3)", {"credentials": [{"name": "CLAUDE_CODE_OAUTH_TOKEN", "purpose": "harness:claude-code"}]}, "slot_refused"),
    ("auth token slot refused", {"credentials": [{"name": "ANTHROPIC_AUTH_TOKEN", "purpose": "x"}]}, "slot_refused"),
    ("reserved name refused (WF-008A rules)", {"credentials": [{"name": "PATH", "purpose": "x"}]}, "slot_refused"),
    ("duplicate slot", {"credentials": [{"name": "A_KEY", "purpose": "x"}, {"name": "A_KEY", "purpose": "x"}]}, "config_invalid"),
    ("slot with a value field refused", {"credentials": [{"name": "A_KEY", "purpose": "x", "value": "s"}]}, "config_invalid"),
    ("relative socket", {"runtime": {"socket": "sock", "wait_s": 5}}, "config_invalid"),
    ("unbounded wait", {"runtime": {"socket": "/s", "wait_s": 0}}, "config_invalid"),
    ("bad release id", {"release_id": "latest"}, "config_invalid"),
]:
    C.raises(desc, code, lambda o=over: CF.validate(T.sample_config(**o)))
C.check("dumps is canonical", json.loads(CF.dumps(good)), good)

# protected reader (owners = this uid in the fixture; the chain from / must be clean)
cfgdir = os.path.join(ROOT, "etc")
os.mkdir(cfgdir, 0o755)
p = os.path.join(cfgdir, "node.json")
with open(p, "wb") as f:
    f.write(CF.dumps(good))
os.chmod(p, 0o644)
own = (0, os.geteuid())
C.check("load ok", CF.load(p, owners=own)["release_id"], T.RELEASE_ID)
os.chmod(p, 0o664)
C.raises("group-writable config refused", "install_unsafe", lambda: CF.load(p, owners=own))
os.chmod(p, 0o644)
os.chmod(cfgdir, 0o775)
C.raises("group-writable parent refused", "install_unsafe", lambda: CF.load(p, owners=own))
os.chmod(cfgdir, 0o755)
os.link(p, p + ".2")
C.raises("second hard link refused", "install_unsafe", lambda: CF.load(p, owners=own))
os.unlink(p + ".2")
os.symlink(p, os.path.join(cfgdir, "link.json"))
C.raises("symlink leaf refused", "install_unsafe", lambda: CF.load(os.path.join(cfgdir, "link.json"), owners=own))
C.raises("foreign owner refused", "install_unsafe", lambda: CF.load(p, owners=(0,)) if os.geteuid() != 0 else CF.load(p, owners=(12345,)))
C.raises("missing refused", "install_unsafe", lambda: CF.load(os.path.join(cfgdir, "none.json"), owners=own))

# build(): from resolved ids, validated, socket from the layout
ids = {"service": {"user": "_wellforge", "uid": 401, "gid": 401}, "ops": {"group": "_wellforge_ops", "gid": 402},
       "operator": {"user": "operator", "uid": 501}}
b = CF.build(mac, ids, release_id=T.RELEASE_ID, authorized_by="test", target="none")
C.check("build equals the sample", b, T.sample_config())
C.check("build defaults to target scheduler (T12, A21)", CF.build(mac, ids, release_id=T.RELEASE_ID, authorized_by="test")["target"], "scheduler")
C.raises("build refuses an OAuth slot", "slot_refused",
         lambda: CF.build(mac, ids, release_id=T.RELEASE_ID, authorized_by="t", slots=(("CLAUDE_CODE_OAUTH_TOKEN", "x"),)))

T.cleanup(ROOT)
# the runtime data-root evidence: ONE definition, registered by install and re-read by the service (T6 review)
C.check("darwin runtime data root is the Lima instance disk", L.Layout("darwin").runtime_data_root,
        "/Library/Application Support/WellForge/lima/wellforge-node/disk")
C.check("linux runtime data root is the rootless Docker data root", L.Layout("linux").runtime_data_root,
        "/var/lib/wellforge/home/.local/share/docker")
C.check("linux has no VM disk", L.Layout("linux").vm_disk, None)
C.done()
