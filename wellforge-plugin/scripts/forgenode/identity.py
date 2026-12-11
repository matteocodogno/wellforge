"""Service and ops identities (plan §2 "Identities", §4 N12). Standard library only.

Two halves, both pure with respect to the host:
* **command plans**: the exact argv lists that create an identity (macOS `/usr/bin/dscl` + `/usr/sbin/dseditgroup`;
  Linux `useradd`/`groupadd`/`usermod`/`loginctl`), by absolute path. `install.RealExecutor` runs them (root only),
  `install.StagingExecutor` records them. Nothing here executes anything.
* **read-only verification** over an INJECTED account database (`pwd`/`grp`-like: `getpwnam`, `getpwall`, `getgrnam`,
  `getgrall`); `SystemAccounts` reads the host's. A pre-existing identity is reused only when it already has exactly the
  attributes the deployment needs (N12: kept state across a reinstall); anything else is `identity_conflict`, never
  "fixed" silently, because an existing account with an admin group or a login shell is somebody's decision.

Ids: the first uid/gid pair free in 300-499 (the service user's uid equals its primary gid), then the first other free gid
for the ops group. Both platforms use the same range with explicit ids, so the plan printed before installation names
the numbers that will be created (Linux `--system` alone would choose them only at execution).
"""
from __future__ import annotations

from collections import namedtuple

from .errors import NodeError

ID_RANGE = (300, 499)                       # inclusive
ADMIN_GROUPS = ("admin", "wheel", "sudo")   # WF-008A forgeworker.node.ADMIN_GROUPS (+ gid 0); pinned by the suite
DSCL = "/usr/bin/dscl"
DSEDITGROUP = "/usr/sbin/dseditgroup"
USERADD = "/usr/sbin/useradd"
GROUPADD = "/usr/sbin/groupadd"
USERMOD = "/usr/sbin/usermod"
USERDEL = "/usr/sbin/userdel"
GROUPDEL = "/usr/sbin/groupdel"
LOGINCTL = "/usr/bin/loginctl"
SHELL = {"darwin": "/usr/bin/false", "linux": "/usr/sbin/nologin"}
SUBID_COUNT = 65536                          # rootless Docker needs a subordinate range of this size
# Above shadow's default SUB_UID_MAX (600100000): `useradd` never hands this range to a login user, so the service's
# container ids cannot overlap an operator's (overlap would let one user's rootless containers own the other's files).
SUBID_BASE = 1000000000
REAL_NAME = {"service": "WellForge service", "ops": "WellForge operators"}

PW = namedtuple("PW", "pw_name pw_passwd pw_uid pw_gid pw_gecos pw_dir pw_shell")
GR = namedtuple("GR", "gr_name gr_passwd gr_gid gr_mem")


def _conflict(message, **detail):
    return NodeError("identity_conflict", message,
                     "remove or correct the pre-existing account by hand (the installer never changes one), "
                     "or restore the deployment configuration it was created for", detail)


# ── account databases ────────────────────────────────────────────────────────────────────────────────
class SystemAccounts:
    """The host's account database through `pwd`/`grp` (read-only)."""

    def __init__(self, pwd_mod=None, grp_mod=None):
        import grp
        import pwd
        self.pwd = pwd if pwd_mod is None else pwd_mod
        self.grp = grp if grp_mod is None else grp_mod

    def user(self, name):
        try:
            return self.pwd.getpwnam(name)
        except KeyError:
            return None

    def group(self, name):
        try:
            return self.grp.getgrnam(name)
        except KeyError:
            return None

    def users(self):
        return list(self.pwd.getpwall())

    def groups(self):
        return list(self.grp.getgrall())

    def groups_of(self, name, primary_gid):
        """(names, gids) of every group `name` belongs to (primary included)."""
        names, gids = set(), {primary_gid}
        for g in self.groups():
            if g.gr_gid == primary_gid:
                names.add(g.gr_name)
            if name in g.gr_mem:
                names.add(g.gr_name)
                gids.add(g.gr_gid)
        return names, gids


class Snapshot(SystemAccounts):
    """An injected account database: `users` are `PW`, `groups` are `GR` (tests, and the plan of a host snapshot)."""

    def __init__(self, users=(), groups=()):
        self._u, self._g = list(users), list(groups)

    def user(self, name):
        return next((u for u in self._u if u.pw_name == name), None)

    def group(self, name):
        return next((g for g in self._g if g.gr_name == name), None)

    def users(self):
        return list(self._u)

    def groups(self):
        return list(self._g)


def user(name, uid, gid, home="/var/empty", shell="/usr/bin/false"):
    return PW(name, "*", uid, gid, "", home, shell)


def group(name, gid, members=()):
    return GR(name, "*", gid, list(members))


# ── id choice ────────────────────────────────────────────────────────────────────────────────────────
def first_free_ids(accounts, lo=ID_RANGE[0], hi=ID_RANGE[1]):
    """(service uid == service gid, ops gid): the first uid/gid pair free in [lo, hi], then the first other free gid."""
    uids = {u.pw_uid for u in accounts.users()}
    gids = {g.gr_gid for g in accounts.groups()}
    pair = next((n for n in range(lo, hi + 1) if n not in uids and n not in gids), None)
    ops = next((n for n in range(lo, hi + 1) if n not in gids and n != pair), None) if pair is not None else None
    if pair is None or ops is None:
        raise _conflict("no free uid/gid pair in %d-%d" % (lo, hi), range=[lo, hi])
    return pair, ops


def resolve_ids(layout, accounts, *, operator, existing=None):
    """`{"service": {user, uid, gid}, "ops": {group, gid}, "operator": {user, uid}}` for the deployment configuration.

    `existing` is the deployment configuration already on the host (a reinstall), or None (fresh). With one, its ids are
    kept and every identity that exists must carry them. Fresh, a pre-existing service or ops identity is a conflict
    (nobody can say what it was made for), and ids are the first free ones."""
    op = accounts.user(operator)
    if op is None:
        raise NodeError("identity_unverifiable", "operator %r has no account" % operator,
                        "name an existing operator account with --operator", {"operator": operator})
    if op.pw_uid == 0:
        raise _conflict("the operator must not be root", operator=operator)
    svc_u, ops_g, svc_g = accounts.user(layout.service_user), accounts.group(layout.ops_group), accounts.group(layout.service_user)
    if existing is None:
        found = [n for n, x in ((layout.service_user, svc_u), (layout.ops_group, ops_g)) if x is not None]
        if found:
            raise _conflict("identities exist but no deployment configuration names them", found=found)
        pair, ops = first_free_ids(accounts)
        svc_uid = svc_gid = pair
    else:
        svc_uid, svc_gid, ops = existing["service"]["uid"], existing["service"]["gid"], existing["ops"]["gid"]
        if existing["operator"]["user"] != operator or existing["operator"]["uid"] != op.pw_uid:
            raise _conflict("the operator differs from the one in the deployment configuration", operator=operator)
    for what, rec, want in (("service user", svc_u, svc_uid), ("service group", svc_g, svc_gid), ("ops group", ops_g, ops)):
        have = None if rec is None else getattr(rec, "pw_uid", getattr(rec, "gr_gid", None))
        if rec is not None and have != want:
            raise _conflict("%s exists with id %s, the configuration needs %s" % (what, have, want), what=what)
    return {"service": {"user": layout.service_user, "uid": svc_uid, "gid": svc_gid},
            "ops": {"group": layout.ops_group, "gid": ops},
            "operator": {"user": operator, "uid": op.pw_uid}}


# ── per-step state (check before act, re-check after) ────────────────────────────────────────────────
def group_state(accounts, name, gid):
    """'absent' | 'match'; a group with this name and another gid, or this gid under another name, is a conflict."""
    g = accounts.group(name)
    if g is None:
        clash = next((x.gr_name for x in accounts.groups() if x.gr_gid == gid), None)
        if clash:
            raise _conflict("gid %d is taken by group %s" % (gid, clash), gid=gid, group=clash)
        return "absent"
    if g.gr_gid != gid:
        raise _conflict("group %s exists with gid %d, not %d" % (name, g.gr_gid, gid), group=name)
    return "match"


def user_state(accounts, platform, name, uid, gid, home):
    """'absent' | 'match'; an existing user with other ids, home, shell or ANY supplementary group is a conflict."""
    u = accounts.user(name)
    if u is None:
        clash = next((x.pw_name for x in accounts.users() if x.pw_uid == uid), None)
        if clash:
            raise _conflict("uid %d is taken by user %s" % (uid, clash), uid=uid, user=clash)
        return "absent"
    problems = user_problems(accounts, platform, u, uid=uid, gid=gid, home=home)
    if problems:
        raise _conflict("user %s exists with other attributes: %s" % (name, ", ".join(problems)), user=name, problems=problems)
    return "match"


def member_state(accounts, group_name, user_name):
    g = accounts.group(group_name)
    return "match" if g is not None and user_name in g.gr_mem else "absent"


def user_problems(accounts, platform, u, *, uid, gid, home):
    out = []
    if u.pw_uid != uid:
        out.append("uid")
    if u.pw_gid != gid:
        out.append("gid")
    if u.pw_shell != SHELL[platform]:
        out.append("shell")
    if u.pw_dir != home:
        out.append("home")
    names, gids = accounts.groups_of(u.pw_name, u.pw_gid)
    if 0 in gids or names & set(ADMIN_GROUPS):
        out.append("admin")
    if gids - {u.pw_gid}:
        out.append("supplementary_groups")       # plan §2: the service identity is in no supplementary group
    return out


# ── command plans ────────────────────────────────────────────────────────────────────────────────────
def group_commands(platform, name, gid, role):
    if platform == "darwin":
        return [[DSEDITGROUP, "-o", "create", "-r", REAL_NAME[role], "-i", str(gid), name]]
    return [[GROUPADD, "--system", "--gid", str(gid), name]]


def user_commands(platform, name, uid, gid, home):
    if platform == "darwin":
        rec = "/Users/" + name
        return [[DSCL, ".", "-create", rec, "UniqueID", str(uid)],
                [DSCL, ".", "-create", rec, "PrimaryGroupID", str(gid)],
                [DSCL, ".", "-create", rec, "UserShell", SHELL["darwin"]],
                [DSCL, ".", "-create", rec, "NFSHomeDirectory", home],
                [DSCL, ".", "-create", rec, "RealName", REAL_NAME["service"]],
                [DSCL, ".", "-create", rec, "Password", "*"],
                [DSCL, ".", "-create", rec, "IsHidden", "1"]]
    lo = SUBID_BASE + (uid - ID_RANGE[0]) * SUBID_COUNT
    sub = "%d-%d" % (lo, lo + SUBID_COUNT - 1)
    return [[USERADD, "--system", "--uid", str(uid), "--gid", str(gid), "--home-dir", home, "--no-create-home",
             "--shell", SHELL["linux"], name],
            [USERMOD, "--add-subuids", sub, "--add-subgids", sub, name]]


def member_commands(platform, group_name, user_name):
    if platform == "darwin":
        return [[DSEDITGROUP, "-o", "edit", "-a", user_name, "-t", "user", group_name]]
    return [[USERMOD, "-aG", group_name, user_name]]


def linger_commands(user_name, enable=True):
    if enable:
        return [[LOGINCTL, "enable-linger", user_name]]
    # disable-linger alone leaves a running user manager (and its dockerd) behind, and `userdel` then refuses the account
    # ("currently used by process N", first real Linux uninstall, T9): end it too
    return [[LOGINCTL, "disable-linger", user_name], [LOGINCTL, "terminate-user", user_name]]


def remove_user_commands(platform, name):
    return [[DSCL, ".", "-delete", "/Users/" + name]] if platform == "darwin" else [[USERDEL, name]]


def remove_group_commands(platform, name):
    return [[DSEDITGROUP, "-o", "delete", name]] if platform == "darwin" else [[GROUPDEL, name]]


# ── read-only verification (verify / doctor) ─────────────────────────────────────────────────────────
def _f(name, reason, **extra):
    d = {"path": name, "check": "identity", "reason": reason}
    d.update(extra)
    return d


def verify(layout, cfg, accounts=None):
    """Findings (closure.finding shape) for the identities against the deployment configuration (plan §2)."""
    accounts = SystemAccounts() if accounts is None else accounts
    out = []
    svc, ops, op = cfg["service"], cfg["ops"], cfg["operator"]
    u = accounts.user(svc["user"])
    if u is None:
        out.append(_f(svc["user"], "missing"))
    else:
        out.extend(_f(svc["user"], p) for p in user_problems(accounts, layout.platform, u, uid=svc["uid"], gid=svc["gid"],
                                                              home=layout.home_dir))
    sg = accounts.group(svc["user"])
    if sg is None or sg.gr_gid != svc["gid"]:
        out.append(_f(svc["user"], "service_group" if sg is not None else "service_group_missing"))
    g = accounts.group(ops["group"])
    if g is None:
        out.append(_f(ops["group"], "missing"))
    else:
        if g.gr_gid != ops["gid"]:
            out.append(_f(ops["group"], "gid"))
        if svc["user"] in g.gr_mem:
            out.append(_f(ops["group"], "service_in_ops"))
        if op["user"] not in g.gr_mem:
            out.append(_f(ops["group"], "operator_not_member", operator=op["user"]))
    o = accounts.user(op["user"])
    if o is None or o.pw_uid != op["uid"]:
        out.append(_f(op["user"], "operator_mismatch"))
    return out


def operator_is_admin(accounts, name):
    """Reported by doctor (plan §8), never a refusal: the operator administers the host."""
    o = accounts.user(name)
    if o is None:
        return None
    names, gids = accounts.groups_of(name, o.pw_gid)
    return bool(0 in gids or names & set(ADMIN_GROUPS))
