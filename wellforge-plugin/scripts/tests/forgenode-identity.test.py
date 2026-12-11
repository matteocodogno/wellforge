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

C.done()
