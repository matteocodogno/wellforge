#!/usr/bin/env python3
"""forgenode identities (WF-008B T3): plan §2 "Identities" and §4 N12 - the command plans (macOS dscl/dseditgroup, Linux
useradd/groupadd/usermod/loginctl), the first free uid/gid pair from an INJECTED account snapshot, reuse only with the
configuration's ids, `identity_conflict` for a pre-existing account with other attributes, read-only verification.
Nothing here creates an account: every database is a `Snapshot`."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import identity as ID  # noqa: E402
from forgenode import layout as L  # noqa: E402
from forgeworker import node as N  # noqa: E402

C = T.Checker("forgenode-identity")
mac, lin = L.Layout("darwin"), L.Layout("linux")
OP = ID.user("operator", 501, 20, home="/Users/operator", shell="/bin/zsh")
BASE = [ID.user("root", 0, 0, "/var/root", "/bin/sh"), OP]
BASE_G = [ID.group("wheel", 0, ["root"]), ID.group("staff", 20, ["operator"]), ID.group("admin", 80, ["root", "operator"])]


def snap(users=(), groups=()):
    return ID.Snapshot(BASE + list(users), BASE_G + list(groups))


def good(lay, uid=300, ops=301, members=("operator",)):
    return snap([ID.user(lay.service_user, uid, uid, lay.home_dir, ID.SHELL[lay.platform])],
                [ID.group(lay.service_user, uid), ID.group(lay.ops_group, ops, list(members))])


def cfg_for(lay, uid=300, ops=301):
    return T.sample_config(lay.platform, service={"user": lay.service_user, "uid": uid, "gid": uid},
                           ops={"group": lay.ops_group, "gid": ops})


# ── the admin set is WF-008A's ─────────────────────────────────────────────────────────────────────
C.check("admin groups are WF-008A's", ID.ADMIN_GROUPS, N.ADMIN_GROUPS)

# ── first free uid/gid pair (300-499) from the injected snapshot ──────────────────────────────────────
C.check("empty range: 300 for the pair, 301 for ops", ID.first_free_ids(snap()), (300, 301))
taken = snap([ID.user("a", 300, 20)], [ID.group("b", 301), ID.group("c", 303)])
C.check("a uid taken at 300 and a gid at 301 skip both for the pair; ops takes the first free gid", ID.first_free_ids(taken), (302, 300))
full = snap([ID.user("u%d" % n, n, 20) for n in range(300, 500)])
C.raises("no free pair in 300-499: identity_conflict", "identity_conflict", lambda: ID.first_free_ids(full))

# ── resolve_ids: fresh vs reinstall (N12) ───────────────────────────────────────────────────────────
ids = ID.resolve_ids(mac, snap(), operator="operator")
C.check("fresh install takes the first free ids", ids, {"service": {"user": "_wellforge", "uid": 300, "gid": 300},
                                                        "ops": {"group": "_wellforge_ops", "gid": 301},
                                                        "operator": {"user": "operator", "uid": 501}})
C.raises("fresh install with a pre-existing service account: identity_conflict (nobody says what it is for)",
         "identity_conflict", lambda: ID.resolve_ids(mac, good(mac), operator="operator"))
cfg = cfg_for(mac)
C.check("reinstall with the configuration's ids reuses the identities",
        ID.resolve_ids(mac, good(mac), operator="operator", existing=cfg)["service"]["uid"], 300)
C.raises("reinstall where the account has other ids: identity_conflict", "identity_conflict",
         lambda: ID.resolve_ids(mac, good(mac, uid=310), operator="operator", existing=cfg))
C.raises("an unknown operator is unverifiable", "identity_unverifiable", lambda: ID.resolve_ids(mac, snap(), operator="ghost"))
C.raises("root as operator is refused", "identity_conflict", lambda: ID.resolve_ids(mac, snap(), operator="root"))
C.raises("another operator than the configuration's is refused", "identity_conflict",
         lambda: ID.resolve_ids(mac, good(mac), operator="root", existing=cfg))

# ── per-step state: check before act; a wrong existing identity is never fixed silently ──────────────
C.check("absent user", ID.user_state(snap(), "darwin", "_wellforge", 300, 300, mac.home_dir), "absent")
C.check("matching user is reused", ID.user_state(good(mac), "darwin", "_wellforge", 300, 300, mac.home_dir), "match")
for desc, s in (
        ("an admin member", snap([ID.user("_wellforge", 300, 300, mac.home_dir, "/usr/bin/false")],
                                 [ID.group("_wellforge", 300), ID.group("admin2", 80, ["_wellforge"])])),
        ("in wheel", snap([ID.user("_wellforge", 300, 300, mac.home_dir, "/usr/bin/false")],
                          [ID.group("_wellforge", 300)] + [ID.group("sudo", 27, ["_wellforge"])])),
        ("primary gid 0", snap([ID.user("_wellforge", 300, 0, mac.home_dir, "/usr/bin/false")], [ID.group("_wellforge", 300)])),
        ("a login shell", snap([ID.user("_wellforge", 300, 300, mac.home_dir, "/bin/zsh")], [ID.group("_wellforge", 300)])),
        ("another home", snap([ID.user("_wellforge", 300, 300, "/Users/x", "/usr/bin/false")], [ID.group("_wellforge", 300)])),
        ("another uid", snap([ID.user("_wellforge", 333, 300, mac.home_dir, "/usr/bin/false")], [ID.group("_wellforge", 300)])),
        ("a supplementary group", snap([ID.user("_wellforge", 300, 300, mac.home_dir, "/usr/bin/false")],
                                       [ID.group("_wellforge", 300), ID.group("_wellforge_ops", 301, ["_wellforge"])]))):
    C.raises("existing user with %s: identity_conflict" % desc, "identity_conflict",
             lambda s=s: ID.user_state(s, "darwin", "_wellforge", 300, 300, mac.home_dir))
C.raises("the uid is taken by another user: identity_conflict", "identity_conflict",
         lambda: ID.user_state(snap([ID.user("other", 300, 20)]), "darwin", "_wellforge", 300, 300, mac.home_dir))
C.raises("a group with this name and another gid: identity_conflict", "identity_conflict",
         lambda: ID.group_state(snap([], [ID.group("_wellforge_ops", 350)]), "_wellforge_ops", 301))
C.raises("the gid is taken by another group: identity_conflict", "identity_conflict",
         lambda: ID.group_state(snap([], [ID.group("other", 301)]), "_wellforge_ops", 301))
C.check("member state", (ID.member_state(good(mac), "_wellforge_ops", "operator"),
                         ID.member_state(good(mac, members=()), "_wellforge_ops", "operator")), ("match", "absent"))

# ── command plans ───────────────────────────────────────────────────────────────────────────────────
mu = ID.user_commands("darwin", "_wellforge", 300, 300, mac.home_dir)
attrs = {a[4]: a[5] for a in mu}
C.check("macOS: dscl by absolute path", {a[0] for a in mu}, {"/usr/bin/dscl"})
C.check("macOS user attributes (hidden, no shell, no password, home, ids)", attrs,
        {"UniqueID": "300", "PrimaryGroupID": "300", "UserShell": "/usr/bin/false", "NFSHomeDirectory": mac.home_dir,
         "RealName": "WellForge service", "Password": "*", "IsHidden": "1"})
C.check("macOS group via dseditgroup", ID.group_commands("darwin", "_wellforge_ops", 301, "ops"),
        [["/usr/sbin/dseditgroup", "-o", "create", "-r", "WellForge operators", "-i", "301", "_wellforge_ops"]])
C.check("macOS operator membership in ops", ID.member_commands("darwin", "_wellforge_ops", "operator"),
        [["/usr/sbin/dseditgroup", "-o", "edit", "-a", "operator", "-t", "user", "_wellforge_ops"]])
lu = ID.user_commands("linux", "wellforge", 300, 300, lin.home_dir)
C.check("linux useradd --system, explicit ids, nologin, no home creation", lu[0],
        ["/usr/sbin/useradd", "--system", "--uid", "300", "--gid", "300", "--home-dir", lin.home_dir, "--no-create-home",
         "--shell", "/usr/sbin/nologin", "wellforge"])
C.check("linux subordinate ids above SUB_UID_MAX (never a login user's)", lu[1],
        ["/usr/sbin/usermod", "--add-subuids", "1000000000-1000065535", "--add-subgids", "1000000000-1000065535", "wellforge"])
C.check("linux groupadd --system", ID.group_commands("linux", "wellforge-ops", 301, "ops"),
        [["/usr/sbin/groupadd", "--system", "--gid", "301", "wellforge-ops"]])
C.check("linux usermod -aG for the operator", ID.member_commands("linux", "wellforge-ops", "operator"),
        [["/usr/sbin/usermod", "-aG", "wellforge-ops", "operator"]])
C.check("linger", ID.linger_commands("wellforge"), [["/usr/bin/loginctl", "enable-linger", "wellforge"]])
C.check("disabling linger also ends the user manager (userdel refuses an account with live processes)",
        ID.linger_commands("wellforge", enable=False),
        [["/usr/bin/loginctl", "disable-linger", "wellforge"], ["/usr/bin/loginctl", "terminate-user", "wellforge"]])
every = mu + lu + ID.remove_user_commands("darwin", "x") + ID.remove_group_commands("linux", "x")
C.true("every command is an absolute binary", all(a[0].startswith("/") for a in every))

# ── read-only verification ──────────────────────────────────────────────────────────────────────────
for lay in (mac, lin):
    C.check("%s: a correct snapshot verifies clean" % lay.platform, ID.verify(lay, cfg_for(lay), good(lay)), [])
reasons = lambda f: sorted(x["reason"] for x in f)  # noqa: E731
C.check("missing identities", reasons(ID.verify(mac, cfg, snap())),
        ["missing", "missing", "service_group_missing"])
adm = snap([ID.user("_wellforge", 300, 300, mac.home_dir, "/bin/bash")],
           [ID.group("_wellforge", 300), ID.group("_wellforge_ops", 301, ["_wellforge"]), ID.group("wheel2", 0, ["_wellforge"])])
C.check("admin, shell, supplementary groups, service in ops, operator not member", reasons(ID.verify(mac, cfg, adm)),
        ["admin", "operator_not_member", "service_in_ops", "shell", "supplementary_groups"])
C.check("ids differing from the configuration", reasons(ID.verify(mac, cfg_for(mac, uid=320, ops=321), good(mac))),
        ["gid", "gid", "service_group", "uid"])
C.check("operator admin status is reported", (ID.operator_is_admin(good(mac), "operator"), ID.operator_is_admin(good(mac), "nobody")),
        (True, None))

# the system reader reads the host database (read-only)
C.check("SystemAccounts reads root", ID.SystemAccounts().user("root").pw_uid, 0)
C.check("SystemAccounts: an unknown name is None", ID.SystemAccounts().user("wf-no-such-user-xyz"), None)

# the re-check after an account mutation (first macOS real host, 2026-12-11): `dseditgroup` had added the operator to
# the ops group, but the installer's own grp lookup answered from its libinfo cache, without the member, and install
# refused with `identity_unverifiable`. On macOS the re-check now reads through a fresh process; it polls only an
# absent observation, bounded; a conflict is raised at once; the mutation runs once. Linux keeps one in-process read.
import subprocess  # noqa: E402
import sys as _sys  # noqa: E402

from forgenode import install as IN  # noqa: E402


class Host(IN._Executor):
    """`_accounts()` is the installer process's view, stale for its whole lifetime once a command ran; `_fresh_accounts`
    is what a new process sees: stale for its first `lag` reads after the command, then the updated database."""

    def __init__(self, before, after, lag=0):
        super().__init__(root="")
        self.before, self.after, self.lag = before, after, lag
        self.ran, self.fresh_reads, self.slept, self.now = [], 0, 0, 0.0

    def _cmd(self, argv, **kw):
        self.ran.append(argv)

    def _accounts(self):
        return self.before                       # the in-process cache never expires

    def _fresh_accounts(self, platform, names, timeout_s):
        if platform != "darwin":
            return self._accounts()
        self.fresh_reads += 1
        return self.before if self.fresh_reads <= self.lag else self.after

    def _recheck(self, check, platform, names, **kw):
        def sleep(s):
            self.slept += 1
            self.now += s
        return super()._recheck(check, platform, names, clock=lambda: self.now, sleep=sleep)


no_member = snap(groups=[ID.group(mac.ops_group, 301)])
member = snap(groups=[ID.group(mac.ops_group, 301, ["operator"])])
add = lambda ex, plat="darwin": ex._do_add_member(mac.ops_group, "operator", plat)  # noqa: E731

ex = Host(no_member, member)
C.check("macOS, an installer cache stale for its lifetime: the fresh process sees the member -> created",
        add(ex), "created")
C.check("... the one dseditgroup command ran once, no poll", (ex.ran, ex.slept),
        (ID.member_commands("darwin", mac.ops_group, "operator"), 0))
ex = Host(no_member, member, lag=3)
C.check("the directory itself lagging: an absent observation is polled", add(ex), "created")
C.check("... bounded polls, the mutation still once", (ex.fresh_reads, ex.slept, len(ex.ran)), (4, 3, 1))
ex = Host(no_member, member, lag=10 ** 6)
e = C.raises("a membership never visible to a fresh process is still refused", "identity_unverifiable", lambda: add(ex))
C.check("... after the 15 s bound, not before or long after",
        (IN.RECHECK_S["darwin"], ex.now >= 15.0, ex.now <= 15.0 + IN.RECHECK_POLL_S, len(ex.ran)), (15.0, True, True, 1))
C.check("... and the error names the identity and the wait", e.detail if e else None,
        {"names": [mac.ops_group], "waited_s": 15.0})
clash = snap([ID.user(mac.service_user, 300, 300, mac.home_dir, "/bin/zsh")], [ID.group(mac.service_user, 300)])
ex = Host(snap(groups=[ID.group(mac.service_user, 300)]), clash)
C.raises("a conflict seen by the re-check is raised at once", "identity_conflict",
         lambda: ex._do_ensure_user(mac.service_user, 300, 300, mac.home_dir, "darwin"))
C.check("... without polling", (ex.slept, ex.fresh_reads), (0, 1))
ex = Host(snap(groups=[ID.group(lin.ops_group, 301)]), snap(groups=[ID.group(lin.ops_group, 301, ["operator"])]))
C.raises("Linux unchanged: one in-process re-check, no fresh process, no poll", "identity_unverifiable",
         lambda: ex._do_add_member(lin.ops_group, "operator", "linux"))
C.check("... (counts)", (ex.fresh_reads, ex.slept, len(ex.ran)), (0, 0, 1))

# the fresh reader itself: argv, environment, strict parsing, and a REAL new process on this host (read-only)
seen = {}


def fake_run(out=b"", rc=0, exc=None):
    def run(argv, **kw):
        seen.update(argv=argv, **kw)
        if exc:
            raise exc
        return subprocess.CompletedProcess(argv, rc, out, b"")
    return run


C.raises("a relative interpreter is refused", "identity_unverifiable", lambda: ID.fresh_reader_argv("python3", ["x"]))
C.raises("a reader that exits non-zero fails closed", "identity_unverifiable",
         lambda: IN.fresh_accounts(["x"], python="/bin/py", run=fake_run(rc=1)))
C.check("... argv: absolute interpreter, -I -S -B, the reader, the names", seen["argv"][:5] + seen["argv"][6:],
        ["/bin/py", "-I", "-S", "-B", "-c", "x"])
C.check("... empty environment, stdin /dev/null, cwd /, bounded", (seen["env"], seen["stdin"], seen["cwd"], seen["timeout"]),
        ({}, subprocess.DEVNULL, "/", IN.FRESH_READER_TIMEOUT_S))
C.raises("a reader that times out fails closed", "identity_unverifiable",
         lambda: IN.fresh_accounts(["x"], python="/bin/py", run=fake_run(exc=subprocess.TimeoutExpired("p", 1))))
for why, out in (("not JSON", b"nope"), ("another document", b'{"users":[]}'),
                 ("names not answered", b'{"users":[],"groups":[],"user":{},"group":{}}'),
                 ("a record for another name",
                  b'{"users":[],"groups":[],"user":{"x":null},"group":{"x":["y","*",5,[]]}}'),
                 ("a malformed group", b'{"users":[],"groups":[["g","*","5",[]]],"user":{"x":null},"group":{"x":null}}')):
    C.raises("reader output %s fails closed" % why, "identity_unverifiable",
             lambda out=out: IN.fresh_accounts(["x"], python="/bin/py", run=fake_run(out)))
import grp as _grp  # noqa: E402

G0 = _grp.getgrgid(0).gr_name                    # "wheel" on macOS, "root" on Linux
real = IN.fresh_accounts(["root", G0, "wf-no-such-xyz"], python=_sys.executable)
C.check("a real fresh process resolves root and the gid-0 group by name, an unknown name as absent",
        (real.user("root").pw_uid, real.group(G0).gr_gid, real.user("wf-no-such-xyz"), real.group("wf-no-such-xyz")),
        (0, 0, None, None))
C.check("... with the same answers as this process's pwd/grp",
        (real.user("root"), real.group(G0).gr_mem), (ID.SystemAccounts().user("root"), ID.SystemAccounts().group(G0).gr_mem))
C.check("... and the full enumeration the user/clash checks need", len(real.users()) > 0 and len(real.groups()) > 0, True)

C.done()
