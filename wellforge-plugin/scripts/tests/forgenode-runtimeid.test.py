#!/usr/bin/env python3
"""forgenode.runtimeid (WF-008B A20): the Linux node's KERNEL credentials, judged from /proc.

Fake /proc trees (status, cgroup, uid_map, gid_map per pid) cover the real topology - the node unit, the user manager and
(sd-pam), the rootless runtime in the initial namespace (rootlesskit, slirp4netns) and inside its user namespace (dockerd,
containerd, a container) - and every way it can be wrong: an inherited supplementary group anywhere, a saved/fs id, a
capability, a namespace mapping outside the account's subordinate ranges, a process of the account in a foreign cgroup, an
unmapped host group seen through a namespace, a missing component, an unreadable or malformed /proc. On Linux the parser
also reads this process's real /proc/self.
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import runtimeid as RI  # noqa: E402

C = T.Checker("forgenode-runtimeid")
ROOT = tempfile.mkdtemp(prefix="wf-runtimeid-")
UID, GID, USER = 990, 990, "wellforge"
SUBU, SUBG = [(165536, 65536)], [(165536, 65536)]
NODE = "wellforge-node.service"
UCG = "/user.slice/user-%d.slice/user@%d.service" % (UID, UID)
HOST = "0 0 4294967295\n"
NSU = "0 %d 1\n1 165536 65536\n" % UID
NSG = "0 %d 1\n1 165536 65536\n" % GID


def status(name, uids, gids, groups=(), capprm=0, capeff=0, ppid=1):
    u = "\t".join(map(str, uids))
    g = "\t".join(map(str, gids))
    return ("Name:\t%s\nUmask:\t0077\nState:\tS (sleeping)\nTgid:\t1\nPPid:\t%d\nUid:\t%s\nGid:\t%s\nFDSize:\t64\nGroups:\t%s \n"
            "CapInh:\t0000000000000000\nCapPrm:\t%016x\nCapEff:\t%016x\nCapBnd:\t000001ffffffffff\n"
            % (name, ppid, u, g, " ".join(map(str, groups)), capprm, capeff))


def proc(spec):
    """{pid: dict(name, uids, gids, groups, cap, cg, umap, gmap)} -> a fake /proc directory."""
    d = tempfile.mkdtemp(dir=ROOT)
    for pid, p in spec.items():
        base = os.path.join(d, str(pid))
        os.makedirs(base)
        files = {"status": p.get("raw_status") or status(p["name"], p["uids"], p["gids"], p.get("groups", ()),
                                                          p.get("capprm", 0), p.get("capeff", 0)),
                 "cgroup": p.get("raw_cgroup") or "0::%s\n" % p["cg"],
                 "uid_map": p.get("umap", HOST), "gid_map": p.get("gmap", HOST)}
        for n, text in files.items():
            if text is None:
                continue
            with open(os.path.join(base, n), "w") as f:
                f.write(text)
    with open(os.path.join(d, "self"), "w") as f:         # not a pid: ignored
        f.write("x")
    return d


def svc(name, cg, **kw):
    return dict(name=name, uids=[UID] * 4, gids=[GID] * 4, groups=kw.pop("groups", [GID]), cg=cg, **kw)


def ns(name, uid_in=0, gid_in=0, groups=None, **kw):
    hu = UID if uid_in == 0 else 165536 + uid_in - 1
    hg = GID if gid_in == 0 else 165536 + gid_in - 1
    return dict(name=name, uids=[hu] * 4, gids=[hg] * 4, groups=[hg] if groups is None else groups,
                cg=kw.pop("cg", UCG + "/app.slice/docker.service"), umap=NSU, gmap=NSG, **kw)


def healthy():
    return {
        1: dict(name="systemd", uids=[0] * 4, gids=[0] * 4, groups=[], cg="/init.scope", capprm=(1 << 41) - 1, capeff=(1 << 41) - 1),
        2: dict(name="sshd", uids=[0] * 4, gids=[0] * 4, groups=[], cg="/system.slice/ssh.service"),
        3: dict(name="bash", uids=[1001] * 4, gids=[1001] * 4, groups=[4, 27, 1001], cg="/user.slice/user-1001.slice/session-1.scope"),
        100: svc("python3", "/system.slice/" + NODE, groups=[]),
        200: svc("systemd", UCG + "/init.scope"),
        201: svc("(sd-pam)", UCG + "/init.scope", groups=[]),
        300: svc("dockerd-rootless", UCG + "/app.slice/docker.service"),
        301: svc("rootlesskit", UCG + "/app.slice/docker.service"),
        302: svc("slirp4netns", UCG + "/app.slice/docker.service"),
        310: ns("exe"),
        311: ns("dockerd"),
        312: ns("containerd"),
        313: ns("containerd-shim", cg=UCG + "/user.slice/docker-abc.scope"),
        314: ns("python3", uid_in=1000, gid_in=1000, groups=[165536 + 999], cg=UCG + "/user.slice/docker-abc.scope"),
        315: ns("sleep", uid_in=0, gid_in=0, groups=[GID, 165536 + 9], cg=UCG + "/user.slice/docker-abc.scope"),
    }


def judge(spec, require=RI.REQUIRE_ALL, subu=SUBU, subg=SUBG):
    return RI.classify(RI.snapshot(proc(spec)), uid=UID, gid=GID, subuids=subu, subgids=subg, node_unit=NODE, require=require)


res = judge(healthy())
kinds = {r["pid"]: r["kind"] for r in res["processes"]}
C.check("healthy topology: ok, nothing bad, nothing missing", (res["ok"], res["bad"], res["missing"]), (True, [], []))
C.check("healthy: other users' and root's processes are out of scope", sorted(set(kinds) & {1, 2, 3}), [])
C.check("healthy: each process gets its kind", kinds, {
    100: "node_service", 200: "user_manager", 201: "user_manager", 300: "user_runtime", 301: "user_runtime",
    302: "user_runtime", 310: "userns_runtime", 311: "userns_runtime", 312: "userns_runtime", 313: "userns_runtime",
    314: "userns_runtime", 315: "userns_runtime"})
C.true("healthy: user-namespace processes are reported as such", all(r["userns"] == (r["pid"] >= 310) for r in res["processes"]))


def bad_case(desc, mutate, want_pid, want_why, require=RI.REQUIRE_ALL):
    spec = healthy()
    mutate(spec)
    r = judge(spec, require)
    C.check("%s: refused" % desc, r["ok"], False)
    C.check("%s: names pid %s (%s)" % (desc, want_pid, want_why), [(b["pid"], b.get("why")) for b in r["bad"]], [(want_pid, want_why)])
    return r


# negative controls: every in-scope process class with an inherited supplementary group
bad_case("node service with an inherited group (account database, PAM)", lambda s: s[100].update(groups=[GID, 4]), 100, "credential")
bad_case("user manager with an inherited group", lambda s: s[200].update(groups=[GID, 27]), 200, "credential")
bad_case("(sd-pam) with a root group", lambda s: s[201].update(groups=[0]), 201, "credential")
bad_case("rootlesskit with an inherited group", lambda s: s[301].update(groups=[GID, 999]), 301, "credential")
bad_case("dockerd in the namespace holding an UNMAPPED host group (kernel-visible from the host)",
         lambda s: s[311].update(groups=[GID, 4]), 311, "credential")
bad_case("a container process holding a host group outside the subordinate range",
         lambda s: s[314].update(groups=[165536 + 999, 1001]), 314, "credential")
bad_case("node service: saved uid 0", lambda s: s[100].update(uids=[UID, UID, 0, UID]), 100, "credential")
bad_case("node service: fs gid 0", lambda s: s[100].update(gids=[GID, GID, GID, 0]), 100, "credential")
bad_case("node service: a permitted capability", lambda s: s[100].update(capprm=1 << 21), 100, "credential")
bad_case("rootlesskit: an effective capability", lambda s: s[301].update(capeff=1 << 12, capprm=1 << 12), 301, "credential")
bad_case("a root process in the node unit's cgroup", lambda s: s.__setitem__(101, dict(name="helper", uids=[0] * 4, gids=[0] * 4,
                                                                                         groups=[], cg="/system.slice/" + NODE)), 101, "credential")
bad_case("a process of the account in a foreign cgroup (e.g. sudo -u from a login session)",
         lambda s: s.__setitem__(400, svc("bash", "/user.slice/user-1001.slice/session-1.scope")), 400, "unknown_process")
bad_case("an independently launched process of the account outside the units (launched by cron/at)",
         lambda s: s.__setitem__(401, svc("sh", "/system.slice/cron.service")), 401, "unknown_process")
bad_case("a namespace process outside the user manager's cgroup", lambda s: s[313].update(cg="/system.slice/containerd.service"), 313,
         "unknown_process")
bad_case("a namespace mapping onto ids outside the subordinate range (another account's or root's)",
         lambda s: s[311].update(umap="0 0 1\n1 165536 65536\n"), 311, "foreign_mapping")
bad_case("a namespace gid mapping wider than the subordinate range",
         lambda s: s[312].update(gmap="0 %d 1\n1 165536 70000\n" % GID), 312, "foreign_mapping")
bad_case("a process of ANOTHER account holding the service gid as a supplementary group",
         lambda s: s.__setitem__(402, dict(name="bash", uids=[1001] * 4, gids=[1001] * 4, groups=[1001, GID],
                                           cg="/user.slice/user-1001.slice/session-1.scope")), 402, "unknown_process")

for comp, pid in (("rootlesskit", 301), ("dockerd", 311), ("containerd", 312), ("node_service", 100)):
    spec = healthy()
    del spec[pid]
    r = judge(spec)
    C.check("missing %s: refused as missing" % comp, (r["ok"], r["missing"]), (False, [comp]))
spec = healthy()
for pid in (200, 201):
    del spec[pid]
C.check("missing user manager: refused as missing", judge(spec)["missing"], ["user_manager"])
spec = healthy()
spec[311].update(groups=[GID, 4])
C.check("an unclean dockerd does not count as present", judge(spec)["missing"], ["dockerd"])
C.check("require=() judges credentials only", judge({100: healthy()[100]}, require=())["ok"], True)

# positive control: subordinate ranges decide; without them a namespace is foreign
C.check("no subordinate ranges recorded: every namespace process is foreign",
        sorted({b["why"] for b in judge(healthy(), subu=[], subg=[])["bad"]}), ["foreign_mapping"])

# /proc reading
spec = healthy()
spec[999] = dict(raw_status="Name:\tgone\n", cg="/x")            # malformed (vanished half-way -> directory still there)
r = None
try:
    RI.snapshot(proc(spec))
    r = "read"
except RI.Unverifiable as e:
    r = e.reason
C.check("a malformed status of a live pid is unverifiable", r, "proc_malformed")
spec = healthy()
spec[998] = dict(name="x", uids=[UID] * 4, gids=[GID] * 4, raw_cgroup="1:name=systemd:/x\n", cg=None)
try:
    RI.snapshot(proc(spec))
    r = "read"
except RI.Unverifiable as e:
    r = e.reason
C.check("no cgroup v2 line is unverifiable (never guessed)", r, "proc_malformed")
d = proc(healthy())
shutil.rmtree(os.path.join(d, "312"))
os.makedirs(os.path.join(d, "312"))                                # exited: an empty directory left behind
C.check("a process that exits while read is skipped", sorted(p["pid"] for p in RI.snapshot(d) if p["pid"] >= 310), [310, 311, 313, 314, 315])
if os.geteuid() != 0:
    d = proc(healthy())
    os.chmod(os.path.join(d, "100", "status"), 0)
    try:
        RI.snapshot(d)
        r = "read"
    except RI.Unverifiable as e:
        r = e.reason
    C.check("an unreadable status (hidepid) is unverifiable", r, "proc_unreadable")
C.true("status parser: Groups may be empty", RI.parse_status(status("x", [1] * 4, [1] * 4))["groups"] == [])

# subordinate id files
def subfile(text, mode=0o644):
    p = tempfile.mktemp(dir=ROOT)
    with open(p, "w") as f:
        f.write(text)
    os.chmod(p, mode)
    return p


if os.geteuid() == 0:
    p = subfile("other:100000:65536\nwellforge:165536:65536\n990:300000:10\n")
    C.check("subid: by name and by uid", RI.read_subids(p, USER, UID), [(165536, 65536), (300000, 10)])
    os.chmod(p, 0o666)
    try:
        RI.read_subids(p, USER, UID)
        r = "read"
    except RI.Unverifiable as e:
        r = e.reason
    C.check("subid: a group/other-writable file is unverifiable", r, "subid_unsafe")
else:
    p = subfile("wellforge:165536:65536\n")
    try:
        RI.read_subids(p, USER, UID)
        r = "read"
    except RI.Unverifiable as e:
        r = e.reason
    C.check("subid: a file not owned by root is unverifiable", r, "subid_unsafe")
C.check("subid: an absent file is no range", RI.read_subids(os.path.join(ROOT, "absent"), USER, UID), [])


def ranges_reason(rs, reserved=UID):
    try:
        RI.check_ranges(rs, "/etc/subuid", reserved)
        return "accepted"
    except RI.Unverifiable as e:
        return e.reason


C.check("subid bounds: a normal range is accepted", ranges_reason([(165536, 65536)]), "accepted")
for desc, rs, reserved in (("a range containing host root", [(0, 65536)], UID),
                           ("a range below SUB_UID_MIN (system accounts)", [(1000, 65536)], UID),
                           ("a range containing the service id", [(100000, 65536)], 150000),
                           ("a range reaching (uid_t)-1", [(4294900000, 67296)], UID),
                           ("an empty range", [(200000, 0)], UID)):
    C.check("subid bounds: %s is subid_unsafe" % desc, ranges_reason(rs, reserved), "subid_unsafe")

# the service's own credential
good = {"uids": [UID] * 4, "gids": [GID] * 4, "groups": [], "capprm": 0, "capeff": 0, "uid_map": RI.HOST_MAP, "gid_map": RI.HOST_MAP}
for desc, over, want in (("exact", {}, None), ("own gid as a group", {"groups": [GID]}, None),
                         ("another group", {"groups": [GID, 4]}, "groups"), ("saved uid 0", {"uids": [UID, UID, 0, UID]}, "ids"),
                         ("a capability", {"capeff": 1}, "capabilities"), ("a namespace", {"uid_map": [(0, UID, 1)]}, "userns")):
    C.check("check_self: %s -> %s" % (desc, want), RI.check_self(dict(good, **over), uid=UID, gid=GID), want)

if sys.platform.startswith("linux"):
    me = RI.self_credential()
    C.check("real /proc/self: the parser reads this process's ids", (me["uids"][1], me["gids"][1]), (os.geteuid(), os.getegid()))
    C.true("real /proc/self: initial user namespace on the CI runner", me["uid_map"] == RI.HOST_MAP)
else:
    print("SKIPPED: not a verification (no /proc on %s; the real reads run in Linux CI and the real-host e2e)" % sys.platform)

shutil.rmtree(ROOT, ignore_errors=True)
C.done()
