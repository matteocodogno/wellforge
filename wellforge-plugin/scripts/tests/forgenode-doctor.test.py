#!/usr/bin/env python3
"""forgenode doctor (WF-008B T7): plan §8 checks, §6 status file, §11 boot recovery classes, B5 (unit exit 243), AC-6
(named code + action), AC-10 (cloud_connected), AC-12 (limitations reported). Every check reports ok/fail/unverifiable on a
staging Layout(root=tmp) with injected service-manager outputs, accounts and verify; doctor writes nothing."""
import collections
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402
T.exercise_deferred_autonomous()   # A19: the macOS checks stay exercised; the default refusal is pinned by the A19 cases

from forgenode import doctor as D  # noqa: E402
from forgenode import layout as L  # noqa: E402
from forgenode.errors import CODES, NodeError  # noqa: E402

C = T.Checker("forgenode-doctor")
EUID, EGID = os.geteuid(), os.getegid()
OWN = (0, EUID)
IDS = L.staging_ids()
PID = 4242
NOW = 1_800_000_000.0
SECRET = "wf-synthetic-%s" % os.urandom(6).hex()

Pw = collections.namedtuple("Pw", "pw_name pw_uid pw_gid pw_shell")
Gr = collections.namedtuple("Gr", "gr_name gr_gid gr_mem")


class Accounts:
    def __init__(self, platform, svc_groups=(), op_in_ops=True, op_admin=False, svc_uid=401, shell=None):
        lay = L.Layout(platform)
        self.pw = {lay.service_user: Pw(lay.service_user, svc_uid, 401, shell or D._SHELLS[platform][0]),
                   "operator": Pw("operator", 501, 20, "/bin/zsh")}
        admin = D._ADMIN_GROUPS[platform][0]
        mem = {lay.ops_group: ["operator"] if op_in_ops else [], admin: ["operator"] if op_admin else [], "staff": ["operator"]}
        for g in svc_groups:
            mem.setdefault(g, []).append(lay.service_user)
        gids = {lay.ops_group: 402, admin: 80, "staff": 20, lay.service_user: 401}
        self.gr = {n: Gr(n, gids.get(n, 900), mem.get(n, [])) for n in set(gids) | set(mem)}

    def getpwnam(self, n):
        return self.pw[n]

    def getgrnam(self, n):
        return self.gr[n]

    def getgrall(self):
        return list(self.gr.values())


def launchctl_out(state="running", pid=PID, last="0"):
    lines = ["system/x = {", "\tactive count = 1", "\tstate = %s" % state, "", "\tprogram = /x",
             "\tendpoints = {", "\t\t\"x\" = {", "\t\t\tstate = active", "\t\t}", "\t}"]
    if pid:
        lines.append("\tpid = %d" % pid)
    lines.append("\tlast exit code = %s" % last)
    lines.append("}")
    return "\n".join(lines) + "\n"


def systemctl_out(load="loaded", active="active", sub="running", result="success", status="0", pid=PID):
    return "LoadState=%s\nActiveState=%s\nSubState=%s\nResult=%s\nExecMainStatus=%s\nMainPID=%d\n" % (
        load, active, sub, result, status, pid)


class Runner:
    def __init__(self, table):
        self.table, self.seen = table, []

    def __call__(self, argv):
        self.seen.append(list(argv))
        r = self.table.get(tuple(argv))
        if isinstance(r, Exception):
            raise r
        return r if r is not None else (1, "", "not found")


def mac_table(node=None, lima=None, fv="FileVault is Off.\n", ssh=None):
    t = {("/bin/launchctl", "print", "system/" + L.SERVICE_LABEL): node or (0, launchctl_out(), ""),
         ("/bin/launchctl", "print", "system/" + L.LIMA_LABEL): lima or (0, launchctl_out(pid=5151), ""),
         ("/usr/bin/fdesetup", "status"): fv if isinstance(fv, tuple) else (0, fv, "")}
    if ssh is not None:
        t[("/bin/launchctl", "print-disabled", "system")] = (0, 'disabled services = {\n\t"com.openssh.sshd" => %s\n}\n' % ssh, "")
    return t


def linux_table(node=None, user=None):
    return {("/usr/bin/systemctl", "show", D.NODE_UNIT, "-p", D.UNIT_PROPS): node or (0, systemctl_out(), ""),
            ("/usr/bin/systemctl", "show", "user@401.service", "-p", D.UNIT_PROPS): user or (0, systemctl_out(pid=0), "")}


def status_rec(phase="ready", **over):
    r = {"schema": L.STATUS_SCHEMA, "phase": phase, "code": None, "reason": None, "since": NOW - 100,
         "release_id": T.RELEASE_ID, "pid": PID, "credentials": ["ANTHROPIC_API_KEY"],
         "cloud_connected": L.CLOUD_CONNECTED, "failures": 0}
    r.update(over)
    return r


class Proc:
    """pid -> the kernel credential doctor reads (privdrop.process_credential's shape). Default: the verified drop."""

    def __init__(self, cfg, groups=None, uid=None, raise_=None, gone=False):
        self.uid, self.gid = (cfg["service"]["uid"] if uid is None else uid), cfg["service"]["gid"]
        self.groups, self.raise_, self.gone, self.seen = groups, raise_, gone, []

    def __call__(self, pid):
        self.seen.append(pid)
        if self.raise_:
            raise self.raise_
        if self.gone:
            return None
        u, g = self.uid, self.gid
        return {"pid": pid, "ruid": u, "euid": u, "svuid": u, "rgid": g, "svgid": g, "egid": g,
                "groups": [g] if self.groups is None else self.groups}


CAPS = ("adapters", "worker", "history-verifier", "runtime", "controlled_network", "container", "credentials",
        "authorizations")


def wiring_ok(states=None, calls=None):
    """A `forgenode.wiring.build` stand-in: every piece ok, unless `states` {name: (state, reason, action)} says otherwise."""
    from forgenode import wiring as WR

    def build(layout, cfg, **kw):
        if calls is not None:
            calls.append(kw)
        w = WR.Wiring()
        w.report = [WR._piece("execution_profile", "ok", "production")]
        for n in CAPS:
            st = (states or {}).get(n, ("ok", "ready", None))
            w.report.append(WR._piece(n, *st))
        return w
    return build


WIRING_NAMES = ["execution_profile"] + ["capability:%s" % n for n in CAPS]


class Fixture:
    """A staging deployment: config (0644), IPC dir (svc:ops 0750 / 2750), status file (0640)."""

    def __init__(self, platform="darwin", cfg_over=None, status=None, ipc_mode=None):
        self.root = T.make_tmp()
        self.lay = L.Layout(platform, root=self.root)
        self.cfg = T.sample_config(platform, **(cfg_over or {}))
        os.makedirs(self.lay.etc_dir, 0o755)
        for d in self._chain(self.lay.etc_dir):
            os.chmod(d, 0o755)
        with open(self.lay.node_config, "wb") as f:
            f.write(json.dumps(self.cfg).encode())
        os.chmod(self.lay.node_config, 0o644)
        os.makedirs(self.lay.ipc_dir)
        os.chown(self.lay.ipc_dir, -1, EGID)
        os.chmod(self.lay.ipc_dir, ipc_mode if ipc_mode is not None else (0o750 if platform == "darwin" else 0o2750))
        if status is not False:
            self.write_status(status or status_rec())

    def _chain(self, d):
        out = []
        while d != self.root:
            out.append(d)
            d = os.path.dirname(d)
        return out

    def write_status(self, rec, mode=0o640):
        p = self.lay.status_file
        with open(p, "w") as f:
            f.write(rec if isinstance(rec, str) else json.dumps(rec))
        os.chmod(p, mode)

    def run(self, table=None, accounts=None, verify=lambda lay, cfg, ids: [], **kw):
        plat = self.lay.platform
        self.runner = Runner(table if table is not None else (mac_table() if plat == "darwin" else linux_table()))
        kw.setdefault("now", NOW)
        kw.setdefault("euid", 0)                        # the wiring checks are root-only (see the WF-008C cases)
        kw.setdefault("wiring_fn", wiring_ok())
        kw.setdefault("proc", Proc(self.cfg))
        kw.setdefault("image_store", lambda cfg: dict(CLASSIC_STORE))
        kw.setdefault("guard_status", lambda uid, now: None)   # WF-008C D1 amendment: the egress guard proven
        kw.setdefault("runtime", lambda uid, gid, user, require: {"ok": True, "bad": [], "missing": [], "processes": [
            {"pid": 1, "kind": k, "name": n, "clean": True} for k, n in (
                ("node_service", "python3"), ("user_manager", "systemd"), ("user_runtime", "rootlesskit"),
                ("userns_runtime", "dockerd"), ("userns_runtime", "containerd"))]})
        return D.run(self.lay, runner=self.runner, verify_fn=verify, owners=OWN, ids=IDS,
                     accounts=accounts or Accounts(plat), **kw)

    def snapshot(self):
        out = []
        for d, dirs, files in os.walk(self.root):
            for n in sorted(dirs + files):
                st = os.lstat(os.path.join(d, n))
                out.append((os.path.join(d, n), st.st_mode, st.st_mtime_ns, st.st_size))
        return sorted(out)

    def close(self):
        T.cleanup(self.root)


def check_of(r, name):
    for c in r["checks"]:
        if c["name"] == name:
            return c
    return {"outcome": "absent", "name": name}


def shape(desc, r):
    """Every check is well-formed: a closed outcome, a closed code, and an unverifiable one names who can run it."""
    for c in r["checks"]:
        C.true("%s: %s outcome closed" % (desc, c["name"]), c["outcome"] in ("ok", "fail", "unverifiable"))
        if "code" in c:
            C.true("%s: %s code closed" % (desc, c["name"]), c["code"] in CODES)
            C.true("%s: %s code has an action" % (desc, c["name"]), c.get("action"))
        if c["outcome"] == "unverifiable":
            C.true("%s: %s names who can run it" % (desc, c["name"]), c.get("run_as"))
    C.check("%s: ok iff every check ok" % desc, r["ok"], all(c["outcome"] == "ok" for c in r["checks"]))
    C.check("%s: cloud_connected always reported (AC-10)" % desc, r["cloud_connected"], "unavailable (WF-008C)")
    C.true("%s: cloud_connected line rendered" % desc, "cloud_connected: unavailable (WF-008C)" in D.render(r))
    C.true("%s: D1 same-uid residual stated" % desc, any("same-uid runtime (D1)" in n for n in r["notes"]))
    for argv in r["commands"]:
        C.true("%s: only fixed read-only queries (%s)" % (desc, argv[:2]), argv[0] in D._ALLOWED and argv[1] in D._ALLOWED[argv[0]])


def expect(desc, r, name, outcome, code=None):
    c = check_of(r, name)
    C.check("%s: %s outcome" % (desc, name), c["outcome"], outcome)
    if code is not None or outcome == "fail":
        C.check("%s: %s code" % (desc, name), c.get("code"), code)
    return c


# ── macOS: all green, and read-only ──────────────────────────────────────────────────────────────────
fx = Fixture("darwin")
before = fx.snapshot()
r = fx.run()
shape("mac green", r)
C.check("mac green: ok", r["ok"], True)
C.check("mac green: check names", [c["name"] for c in r["checks"]],
        ["platform", "config", "install", "service:dev.wellforge.node", "service:dev.wellforge.lima", "lima_identity", "identities",
         "ipc", "status", "credentials", "boot_recovery", "egress"] + WIRING_NAMES)
C.check("mac green: nothing written", fx.snapshot(), before)
C.true("mac green: render says ok", D.render(r).rstrip().endswith("doctor: ok"))
C.true("mac green: class A reported", "class A" in check_of(r, "boot_recovery")["detail"])
C.true("mac green: operator admin status reported", any("operator operator is not an administrator" in n for n in r["notes"]))

# ── lima_identity (A18): the running Lima job's KERNEL credential, never the plist ────────────────────
svc = fx.cfg["service"]
p = Proc(fx.cfg)
c = expect("lima identity: the verified drop", fx.run(proc=p), "lima_identity", "ok")
C.check("lima identity: reads the Lima job's pid (from launchctl)", p.seen, [5151])
C.true("lima identity: detail names the ids and groups", "groups [%d]" % svc["gid"] in c["detail"])
# The credential the pre-A18 definition gave the job on the window host: 309:309 plus the directory groups.
observed = sorted({svc["gid"], 12, 61, 100, 701})
r = fx.run(proc=Proc(fx.cfg, groups=observed))
shape("lima identity: directory groups", r)
c = expect("lima identity: pre-A18 credential (launchd UserName, InitGroups=false) refused", r, "lima_identity", "fail",
           "identity_conflict")
C.true("lima identity: the failure names lima-launch", "lima-launch" in c["action"])
C.check("lima identity: not ok overall", r["ok"], False)
expect("lima identity: an empty group list is within {gid}", fx.run(proc=Proc(fx.cfg, groups=[])), "lima_identity", "ok")
expect("lima identity: a root process refused", fx.run(proc=Proc(fx.cfg, uid=0)), "lima_identity", "fail",
       "identity_conflict")
from forgenode import privdrop as PD  # noqa: E402
r = fx.run(proc=Proc(fx.cfg, raise_=PD.Unverifiable("kinfo_proc layout does not match this process")))
shape("lima identity: unreadable", r)
expect("lima identity: unreadable credential is unverifiable, never ok", r, "lima_identity", "unverifiable")
expect("lima identity: pid gone", fx.run(proc=Proc(fx.cfg, gone=True)), "lima_identity", "fail", "runtime_unavailable")
p = Proc(fx.cfg)
r = fx.run(table=mac_table(lima=(0, launchctl_out(state="not running", pid=None), "")), proc=p)
expect("lima identity: job not running", r, "lima_identity", "fail", "runtime_unavailable")
C.check("lima identity: no pid read when not running", p.seen, [])
expect("lima identity: job not loaded", fx.run(table=mac_table(lima=(113, "", "not found"))), "lima_identity", "fail",
       "runtime_unavailable")

# install verify through the injected T3 function only
r = fx.run(verify=None)
shape("no verify fn", r)
c = expect("no verify fn", r, "install", "unverifiable")
C.check("no verify fn: run_as root", (c.get("run_as"), c.get("action")), ("root", "run as root: forge-node verify"))
C.check("no verify fn: not ok", r["ok"], False)
seen = []
fx.run(verify=lambda lay, cfg, ids: seen.append((lay, cfg["release_id"], ids)) or [])
C.check("verify fn gets layout, cfg and ids", seen, [(fx.lay, T.RELEASE_ID, IDS)])
r = fx.run(verify=lambda lay, cfg, ids: (_ for _ in ()).throw(NodeError("closure_unverified", "lib-dynload writable", "fix")))
expect("verify closure finding", r, "install", "fail", "closure_unverified")
r = fx.run(verify=lambda lay, cfg, ids: (_ for _ in ()).throw(NodeError("not_root", "needs root", "sudo")))
C.check("verify not_root -> unverifiable as root", (check_of(r, "install")["outcome"], check_of(r, "install").get("run_as")),
        ("unverifiable", "root"))
r = fx.run(verify=lambda lay, cfg, ids: ["extra module x.so not in SHA256SUMS"])
expect("verify findings list", r, "install", "fail", "install_unsafe")
r = fx.run(verify=lambda lay, cfg, ids: (_ for _ in ()).throw(PermissionError(13, "denied", "/x")), euid=501)
C.check("verify EACCES as non-root -> unverifiable", check_of(r, "install")["outcome"], "unverifiable")

# ── definitions loaded and state ─────────────────────────────────────────────────────────────────────
r = fx.run(mac_table(node=(113, "", "Could not find service")))
shape("node not loaded", r)
expect("node not loaded", r, "service:dev.wellforge.node", "fail", "service_definition_mismatch")
r = fx.run(mac_table(lima=(0, launchctl_out(state="not running", pid=None, last="78"), "")))
expect("lima not running", r, "service:dev.wellforge.lima", "fail", "runtime_unavailable")
r = fx.run(mac_table(node=OSError(2, "no launchctl")))
expect("launchctl missing", r, "service:dev.wellforge.node", "unverifiable")
C.check("parse launchctl ignores nested state", D.parse_launchctl(launchctl_out(state="waiting", pid=None, last="75")),
        {"state": "waiting", "pid": None, "last_exit": 75})

# ── status file (§6) ─────────────────────────────────────────────────────────────────────────────────
r = fx.run(mac_table(node=(0, launchctl_out(state="not running", pid=None, last="0"), "")))
c = expect("stale: ready but not running", r, "status", "fail")
C.true("stale named", "stale" in c["detail"])
r = fx.run(mac_table(node=(0, launchctl_out(pid=999), "")))
C.true("stale: pid differs from launchd's", "stale" in check_of(r, "status")["detail"])
fx.write_status(status_rec("waiting_runtime", since=NOW - 300 - D.STALE_MARGIN_S - 1))
r = fx.run()
c = expect("stale: waiting past the bounded wait", r, "status", "fail", "runtime_unavailable")
fx.write_status(status_rec("waiting_runtime", since=NOW - 10))
expect("waiting within the bound: not ready", fx.run(), "status", "fail")
fx.write_status(status_rec("refused", code="credential_unavailable", reason="not_found", credentials=[]))
r = fx.run()
shape("refused", r)
c = expect("refused carries the recorded code", r, "status", "fail", "credential_unavailable")
C.true("refused action names credential set", "forge-node credential set" in c["action"])
expect("refused: declared slot not loaded", r, "credentials", "fail", "credential_unavailable")
fx.write_status(status_rec("refused", code="profile_mismatch", reason="trusted_development"))
expect("refused profile_mismatch", fx.run(), "status", "fail", "profile_mismatch")
fx.write_status(status_rec("runtime_unavailable", failures=7))
c = expect("runtime_unavailable phase", fx.run(), "status", "fail", "runtime_unavailable")
C.true("failure count reported", "7 consecutive" in c["detail"])
fx.write_status(status_rec("stopping"))
expect("stopping is not ready", fx.run(), "status", "fail")
fx.write_status(status_rec(cloud_connected="connected"))
expect("a status claiming cloud connection fails (AC-10)", fx.run(), "status", "fail", "config_invalid")
fx.write_status(status_rec(release_id="2.81.0-ba9876543210"))
expect("ready on another release", fx.run(), "status", "fail", "service_definition_mismatch")
fx.write_status(status_rec(), mode=0o644)
expect("status file mode 0644", fx.run(), "status", "fail", "install_unsafe")
fx.write_status("{not json")
expect("status not JSON", fx.run(), "status", "fail", "install_unsafe")
fx.write_status(status_rec(schema="other/1"))
expect("status wrong schema", fx.run(), "status", "fail", "install_unsafe")
os.unlink(fx.lay.status_file)
r = fx.run()
expect("no status file", r, "status", "fail")
C.check("no status file: credentials not ok", check_of(r, "credentials")["outcome"], "fail")
other = os.path.join(fx.root, "elsewhere.json")
with open(other, "w") as f:
    json.dump(status_rec(), f)
os.symlink(other, fx.lay.status_file)
expect("status symlink refused", fx.run(), "status", "fail", "install_unsafe")
os.unlink(fx.lay.status_file)
fx.write_status(status_rec(), mode=0o000)
if EUID != 0:
    r = fx.run(euid=EUID)
    shape("unreadable status", r)
    c = expect("unreadable status", r, "status", "unverifiable")
    C.true("unreadable: names the ops group", L.Layout("darwin").ops_group in c["run_as"])
    C.check("unreadable: credentials unverifiable too", check_of(r, "credentials")["outcome"], "unverifiable")
os.chmod(fx.lay.status_file, 0o640)

# ── credential names, never values ───────────────────────────────────────────────────────────────────
fx.write_status(status_rec(credentials=["ANTHROPIC_API_KEY", SECRET]))
r = fx.run()
expect("malformed loaded entry", r, "credentials", "fail", "install_unsafe")
C.true("a value in the status file is never echoed", SECRET not in D.render(r) and SECRET not in json.dumps(r))
fx.write_status(status_rec(code=SECRET, phase="refused", reason=SECRET))
r = fx.run()
C.true("a value as code/reason is never echoed", SECRET not in D.render(r) and SECRET not in json.dumps(r))
two = [{"name": "ANTHROPIC_API_KEY", "purpose": "harness:claude-code"}, {"name": "OPENAI_API_KEY", "purpose": "harness:codex"}]
fx.write_status(status_rec())
c = expect("declared slot not loaded", fx.run(cfg=T.sample_config("darwin", credentials=two)), "credentials", "fail",
           "credential_unavailable")
C.true("names the missing slot", "OPENAI_API_KEY" in c["detail"] and "OPENAI_API_KEY" in c["action"])
fx.write_status(status_rec(credentials=["ANTHROPIC_API_KEY", "OTHER_KEY"]))
expect("loaded but undeclared", fx.run(), "credentials", "fail", "config_invalid")
fx.write_status(status_rec())

# ── identities ───────────────────────────────────────────────────────────────────────────────────────
r = fx.run(accounts=Accounts("darwin", svc_groups=("admin",)))
c = expect("service admin", r, "identities", "fail", "identity_conflict")
C.true("service admin named", "administrator" in c["detail"])
expect("service in a supplementary group", fx.run(accounts=Accounts("darwin", svc_groups=("_wellforge_ops",))),
       "identities", "fail", "identity_conflict")
expect("operator not in ops", fx.run(accounts=Accounts("darwin", op_in_ops=False)), "identities", "fail", "identity_conflict")
expect("service uid differs from config", fx.run(accounts=Accounts("darwin", svc_uid=499)), "identities", "fail",
       "identity_conflict")
expect("service with a login shell", fx.run(accounts=Accounts("darwin", shell="/bin/zsh")), "identities", "fail",
       "identity_conflict")
r = fx.run(accounts=Accounts("darwin", op_admin=True))
expect("operator admin is reported, not failed", r, "identities", "ok")
C.true("operator admin note", any("an administrator (admin)" in n for n in r["notes"]))

# ── IPC dir ──────────────────────────────────────────────────────────────────────────────────────────
os.chmod(fx.lay.ipc_dir, 0o755)
expect("ipc 0755", fx.run(), "ipc", "fail", "install_unsafe")
os.chmod(fx.lay.ipc_dir, 0o750)

# ── configuration ────────────────────────────────────────────────────────────────────────────────────
os.chmod(fx.lay.node_config, 0o664)
r = fx.run()
shape("config group-writable", r)
expect("config group-writable", r, "config", "fail", "install_unsafe")
C.check("config unusable: dependent checks fail, never ok", [check_of(r, n)["outcome"] for n in ("install", "identities", "credentials")],
        ["fail", "fail", "fail"])
os.chmod(fx.lay.node_config, 0o644)
bad = dict(fx.cfg, network_policy="unrestricted")
with open(fx.lay.node_config, "w") as f:
    json.dump(bad, f)
expect("config with a network policy refused (AC-10)", fx.run(), "config", "fail", "config_invalid")
expect("cfg param is validated too", fx.run(cfg=bad), "config", "fail", "config_invalid")
expect("cfg for the other platform", fx.run(cfg=T.sample_config("linux")), "config", "fail", "config_invalid")
C.check("a valid cfg param needs no file", fx.run(cfg=fx.cfg)["ok"], True)

# ── boot recovery (§11) ──────────────────────────────────────────────────────────────────────────────
r = fx.run(mac_table(fv="FileVault is On.\n", ssh="enabled"), cfg=fx.cfg)
c = expect("FileVault on + Remote Login", r, "boot_recovery", "ok")
C.true("class B", "class B" in c["detail"])
C.true("class B preboot stated UNVERIFIED", any("class B" in n and "UNVERIFIED" in n for n in r["notes"]))
r = fx.run(mac_table(fv="FileVault is On.\n", ssh="false"), cfg=fx.cfg)
C.true("older `=> false` means enabled: class B", "class B" in check_of(r, "boot_recovery")["detail"])
r = fx.run(mac_table(fv="FileVault is On.\n", ssh="disabled"), cfg=fx.cfg)
C.true("FileVault on, no Remote Login: class C", "class C" in check_of(r, "boot_recovery")["detail"])
r = fx.run(mac_table(fv="FileVault is On.\n"), cfg=fx.cfg)
C.true("FileVault on, print-disabled unavailable: class C", "class C" in check_of(r, "boot_recovery")["detail"])
r = fx.run(mac_table(fv=(1, "", "error")), cfg=fx.cfg)
expect("fdesetup failed", r, "boot_recovery", "unverifiable")
fx.close()

# ── the query allowlist ──────────────────────────────────────────────────────────────────────────────
q = D._Query(lambda argv: (0, "", ""))
for argv in (["/bin/launchctl", "bootstrap", "system", "/x"], ["/bin/launchctl", "kickstart", "system/x"],
             ["/usr/bin/systemctl", "start", "x"], ["launchctl", "print", "system/x"], ["/usr/bin/security", "find-generic-password"]):
    try:
        q(*argv)
        C.check("refused query %s" % argv[:2], "ran", "Forbidden")
    except D.Forbidden:
        C.check("refused query %s" % argv[:2], "Forbidden", "Forbidden")
C.check("refused queries never reach the runner", q.argvs, [])

# ── Linux ────────────────────────────────────────────────────────────────────────────────────────────
CLASSIC_STORE = {"reachable": True, "Driver": "overlay2", "ServerVersion": "29.10.2",
                 "DriverStatus": [["Backing Filesystem", "extfs"], ["Supports d_type", "true"]]}
fx = Fixture("linux")
from forgenode import imagestore as IS  # noqa: E402
before = fx.snapshot()
r = fx.run()
shape("linux green", r)
C.check("linux green: ok", r["ok"], True)
C.check("linux green: nothing written", fx.snapshot(), before)
C.true("linux green: class A", "class A" in check_of(r, "boot_recovery")["detail"])
C.check("linux green: check names (platform first; runtime_identity after the unit views)", [c["name"] for c in r["checks"]],
        ["platform", "config", "install", "service:wellforge-node.service", "service:user@401.service", "runtime_identity",
         "runtime_image_store", "egress_guard", "identities", "ipc", "status", "credentials", "boot_recovery", "egress"]
        + WIRING_NAMES)
C.true("linux green: runtime_identity names the judged kinds", "userns_runtime" in check_of(r, "runtime_identity")["detail"])
r_green = r
# WF-008C D1 amendment (2026-12-22): the egress guard row, the node service's own judgement. Negative control: at f34814e
# there is no egress_guard row, so a node without an enforced guard leaves doctor green there.
C.true("egress guard: the green row names the uid and the policy digest",
       "uid 401" in check_of(r, "egress_guard")["detail"] and check_of(r, "egress_guard")["outcome"] == "ok")
seen_guard = []
r = fx.run(guard_status=lambda uid, now: seen_guard.append((uid, now)) or None)
C.check("egress guard: asked for the service uid at doctor's clock", seen_guard, [(401, NOW)])
for reason in ("status_missing", "status_stale", "policy_mismatch", "status_unsafe"):
    r = fx.run(guard_status=lambda uid, now, x=reason: x)
    c = expect("egress guard: %s" % reason, r, "egress_guard", "fail", "egress_guard_unverified")
    C.true("egress guard: %s is named with the units to look at, doctor not ok" % reason,
           bool(c) and reason in c["detail"] and "wellforge-egress-guard.service" in c["detail"] and r["ok"] is False)
# WF-008C §7.60: a durable fail-closed is its own finding, with the recovery command (never "restart the guard")
r = fx.run(guard_status=lambda uid, now: "failed_closed")
c = expect("egress guard: failed closed", r, "egress_guard", "fail", "egress_guard_failed_closed")
C.true("egress guard: failed closed names the marker and doctor is not ok",
       bool(c) and "/var/lib/wellforge-egress-guard/failed-closed.json" in c["detail"] and r["ok"] is False)
C.true("egress guard: the failed-closed remedy is the recover command",
       "forge-node egress-guard recover" in D.ACTIONS["egress_guard_failed_closed"])
# WF-008C amendment: the EFFECTIVE image store of the node's dockerd, from its own /info. Negative control: at 926cf07 there is
# no runtime_image_store row, so a containerd-store runtime leaves doctor green there.
C.true("image store: the green row names the classic store", "overlay2" in check_of(r, "runtime_image_store")["detail"])
for desc, obs, reason in [
        ("the containerd image store", {"reachable": True, "Driver": "overlayfs",
                                        "DriverStatus": [["driver-type", "io.containerd.snapshotter.v1"]]}, "containerd_snapshotter"),
        ("an unreachable daemon", {"reachable": False, "error": "connect_failed"}, "daemon_unreachable"),
        ("a malformed DriverStatus", {"reachable": True, "Driver": "overlay2", "DriverStatus": "x"}, "driver_status_malformed"),
        ("another classic driver (vfs)", {"reachable": True, "Driver": "vfs", "DriverStatus": []}, "driver_unsupported")]:
    r = fx.run(image_store=lambda cfg, o=obs: o)
    c = expect("image store: %s" % desc, r, "runtime_image_store", "fail", "image_store_unsupported")
    C.true("image store: %s names reason %s and the action" % (desc, reason),
           bool(c) and reason in c["detail"] and c["action"] == IS.ACTION_UNSUPPORTED)
    C.check("image store: %s -> doctor not ok" % desc, r["ok"], False)
r = fx.run(image_store=None, euid=501)
expect("image store: an operator (neither root nor the service) cannot reach the owner-only socket", r,
       "runtime_image_store", "unverifiable")
seen_probe = []
_probe = IS.probe
IS.probe = lambda sock, uid, gid, euid=None, **kw: seen_probe.append((sock, uid, gid, euid)) or dict(CLASSIC_STORE)
try:
    r = fx.run(image_store=None, euid=0)
finally:
    IS.probe = _probe
C.check("image store: as root doctor asks the configured socket as the service identity",
        (seen_probe, check_of(r, "runtime_image_store")["outcome"]),
        ([(fx.cfg["runtime"]["socket"], 401, fx.cfg["service"]["gid"], 0)], "ok"))
# A20: an unclean, incomplete or unreadable runtime fails doctor with the process and an action; a stopped unit is still judged (without the node process)
from forgenode import runtimeid as RI  # noqa: E402
ROW = {"pid": 812, "ppid": 1, "name": "dockerd", "kind": "userns_runtime", "uids": [401] * 4, "gids": [401] * 4,
       "groups": [4, 401], "capprm": 0, "capeff": 0, "userns": True, "cgroup": "/x", "clean": False, "why": "credential"}
r = fx.run(runtime=lambda u, g, n, req: {"ok": False, "processes": [ROW], "bad": [ROW], "missing": ["containerd"]})
c = expect("A20 unclean runtime", r, "runtime_identity", "fail", "identity_conflict")
C.true("A20 unclean runtime: names the pid, kind, groups and the missing component",
       "pid 812 userns_runtime dockerd" in c["detail"] and "groups=4,401" in c["detail"] and "missing containerd" in c["detail"])
C.true("A20 unclean runtime: the action names the account database, NSS and PAM", "PAM" in c["action"])
C.check("A20 unclean runtime: doctor not ok", r["ok"], False)


def _unreadable(u, g, n, req):
    raise RI.Unverifiable("proc_unreadable", "hidepid")


expect("A20 /proc unreadable", fx.run(runtime=_unreadable), "runtime_identity", "unverifiable")
stopped = linux_table(node=(0, systemctl_out(active="inactive", sub="dead", pid=0), ""))
seen = []
r = fx.run(stopped, runtime=lambda u, g, n, req: seen.append(req) or {"ok": True, "bad": [], "missing": [], "processes": []})
expect("A20 node unit stopped, runtime clean: still not ready", r, "runtime_identity", "fail", "runtime_unavailable")
C.check("A20 node unit stopped: the runtime is judged without requiring the node process", seen,
        [tuple(x for x in RI.REQUIRE_ALL if x != "node_service")])
r = fx.run(stopped, runtime=lambda u, g, n, req: {"ok": False, "processes": [ROW], "bad": [ROW], "missing": []})
expect("A20 node unit stopped after a refusal: the inherited group is still diagnosed", r, "runtime_identity", "fail",
       "identity_conflict")
seen = []
fx.run(runtime=lambda u, g, n, req: seen.append((u, g, n, req)) or {"ok": True, "bad": [], "missing": [], "processes": []})
C.check("A20: judged with the configured identity", seen,
        [(fx.cfg["service"]["uid"], fx.cfg["service"]["gid"], fx.cfg["service"]["user"], RI.REQUIRE_ALL)])
# A19: the production table. macOS: `platform` fails first, with the scope amendment and a Linux action; everything else is
# still diagnosed (an existing install must be inspectable). Linux: `platform` ok.
with T.autonomous_platforms("linux"):
    mfx = Fixture("darwin")
    r = mfx.run()
    c = expect("A19 macOS", r, "platform", "fail", "unsupported_platform")
    C.true("A19 macOS: the detail names the deferral and the VM service", "deferred" in c["detail"] and "Virtualization" in c["detail"])
    C.true("A19 macOS: the action points to Linux and keeps trusted development", "Linux" in c["action"] and "trusted development" in c["action"])
    C.check("A19 macOS: doctor not ok, the other checks still run", (r["ok"], len(r["checks"])), (False, 12 + len(WIRING_NAMES)))
    C.check("A19 macOS: platform is the first check", r["checks"][0]["name"], "platform")
    mfx.close()
    expect("A19 Linux", fx.run(), "platform", "ok")
r = r_green
C.true("linux green: queries user@<service uid>, never --user",
       ["/usr/bin/systemctl", "show", "user@401.service", "-p", D.UNIT_PROPS] in r["commands"]
       and not any("--user" in a for a in r["commands"]))
r = fx.run(linux_table(node=(0, systemctl_out(active="failed", sub="failed", result="exit-code", status="243", pid=0), "")))
shape("linux 243", r)
c = expect("unit exit 243 -> credential_unavailable (B5)", r, "service:wellforge-node.service", "fail", "credential_unavailable")
C.true("243 action: forge-node credential set + slot", "forge-node credential set" in c["action"] and "ANTHROPIC_API_KEY" in c["action"])
r = fx.run(linux_table(node=(0, systemctl_out(load="not-found", active="inactive", sub="dead", pid=0), "")))
expect("unit not loaded", r, "service:wellforge-node.service", "fail", "service_definition_mismatch")
r = fx.run(linux_table(node=(0, systemctl_out(active="activating", sub="auto-restart", result="exit-code", status="75", pid=0), "")))
expect("unit restarting (transient)", r, "service:wellforge-node.service", "fail")
C.true("restarting: status ready is stale", "stale" in check_of(r, "status")["detail"])
r = fx.run(linux_table(user=(0, systemctl_out(active="inactive", sub="dead", pid=0), "")))
c = expect("no lingering user manager", r, "service:user@401.service", "fail", "runtime_unavailable")
C.true("linger action", "enable-linger" in c["action"])
r = fx.run(linux_table(node=(1, "", "Failed to connect to bus")))
expect("systemctl failed", r, "service:wellforge-node.service", "unverifiable")
os.chmod(fx.lay.ipc_dir, 0o750)
expect("linux ipc without setgid (N5)", fx.run(), "ipc", "fail", "install_unsafe")
os.chmod(fx.lay.ipc_dir, 0o2750)
os.makedirs(fx.lay.p("/etc"), exist_ok=True)
with open(fx.lay.p("/etc/crypttab"), "w") as f:
    f.write("# <name> <device> <key> <options>\ncryptroot UUID=abc none luks,discard\n")
r = fx.run()
C.true("passphrase unlock: class C (best effort)", "class C" in check_of(r, "boot_recovery")["detail"])
C.true("class C note names the remote-unlock caveat UNVERIFIED", any("UNVERIFIED" in n for n in r["notes"]))
with open(fx.lay.p("/etc/crypttab"), "w") as f:
    f.write("cryptroot UUID=abc none luks,tpm2-device=auto\ncryptdata UUID=def /etc/keys/data.key luks\n")
C.true("TPM2/key-file unlock: class A", "class A" in check_of(fx.run(), "boot_recovery")["detail"])
fx.close()

# ── WF-008C G-A: the execution profile and the scheduler's production wiring, piece by piece ─────────────────────────────
# Negative controls: at dda62c7 doctor has no `execution_profile` field or check and no `capability:*` check, and `run`
# takes no `wiring_fn`/`state_owners` (TypeError): every case below fails there.
fx = Fixture("linux")
r = fx.run()
C.check("G-A: the execution profile is a top-level field (production by default)", r["execution_profile"], "production")
C.true("G-A: production says the synthetic adapter is refused", "refused" in check_of(r, "execution_profile")["detail"])
C.true("G-A: no synthetic banner on a production node", "SYNTHETIC" not in D.render(r))
syn = dict(fx.cfg, execution_profile="synthetic-acceptance")
r = fx.run(cfg=syn)
C.check("G-A synthetic: the field", r["execution_profile"], "synthetic-acceptance")
C.true("G-A synthetic: the check says NOT a production node", "NOT a production node" in check_of(r, "execution_profile")["detail"])
C.true("G-A synthetic: the rendered report opens with the banner",
       D.render(r).startswith("*** SYNTHETIC ACCEPTANCE PROFILE"))
C.true("G-A synthetic: the banner is the first note too", r["notes"][0].startswith("SYNTHETIC ACCEPTANCE PROFILE"))
shape("G-A synthetic", r)

calls = []
r = fx.run(euid=EUID if EUID != 0 else 501, wiring_fn=wiring_ok(calls=calls))
c = expect("G-A not root", r, "capability:wiring", "unverifiable")
C.check("G-A not root: run as root", c.get("run_as"), "root")
C.check("G-A not root: the wiring is not even built", calls, [])
C.check("G-A not root: doctor not ok", r["ok"], False)

r = fx.run(wiring_fn=wiring_ok({"worker": ("refused", "image_missing", "as the service identity: forge-node image pull ..."),
                                "credentials": ("refused", "credential_unavailable", "run as root: forge-node credential set X")}))
c = expect("G-A a refused piece", r, "capability:worker", "fail")
C.check("G-A a refused piece: its action is the fix", c.get("action"), "as the service identity: forge-node image pull ...")
expect("G-A a refused credential", r, "capability:credentials", "fail", "credential_unavailable")
C.check("G-A a refused piece: doctor not ok", r["ok"], False)
shape("G-A refused", r)

calls = []
fx.run(wiring_fn=wiring_ok(calls=calls))
C.check("G-A: doctor builds the wiring without the vault (values are never read here)", calls[0]["vault"], None)
C.check("G-A: the service state's owners are root and the service uid", calls[0]["state_owners"], (0, 401))

# the real build on this staging deployment (no release, no image record, no adapters file, no node.json): every missing
# piece is a failed check with its fix, never ok and never a traceback
r = fx.run(wiring_fn=None, state_owners=(0, EUID))
for name, reason in (("capability:adapters", "not_configured"), ("capability:worker", "definition_missing"),
                     ("capability:history-verifier", "definition_missing"), ("capability:runtime", "not_registered"),
                     ("capability:container", "worker_image_missing")):
    c = expect("G-A real build", r, name, "fail")
    C.true("G-A real build: %s says %s" % (name, reason), c["detail"].startswith(reason))
    C.true("G-A real build: %s has an action" % name, bool(c.get("action")))
expect("G-A real build", r, "capability:authorizations", "ok")
shape("G-A real build", r)

# a removed credential: the service stays ready; doctor still reports the slot credential_unavailable
fx.write_status(status_rec(credentials=[], credentials_missing=["ANTHROPIC_API_KEY"]))
fx.write_status(status_rec(credentials=[], credentials_missing=["ANTHROPIC_API_KEY"],
                           capabilities={"credentials": "refused:credential_unavailable", "worker": "ok"}))
r = fx.run()
expect("removed credential: the service is still ready", r, "status", "ok")
c = expect("removed credential", r, "credentials", "fail", "credential_unavailable")
C.true("removed credential: the detail says the service stays up", "the service stays up" in c["detail"])
fx.close()

C.done()
