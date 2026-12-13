#!/usr/bin/env python3
"""forgeworker WF-009 amendments to WF-008A (specs/20261211-headless-runner plan §9, §17 R1/R10; tasks T2): none of them widens a refusal.

* A1 the `runner` session: attended, trusted-development only, never euid 0; refused on an autonomous node (`runner_on_autonomous`) and
     whenever unattended (`runner_unattended`); `scheduler` and `controller` exactly as before (node.check_invocation, authz.check_session).
* A2 `LaunchSpec.harness_config` = (CLAUDE_CONFIG_DIR | CODEX_HOME, path): strict data; the host backend delivers it only for an existing,
     non-symlink, euid-owned, mode-0700 directory strictly inside the request's owner-only `harness_config_root`, never the real
     `~/.claude` / `~/.codex` (real home from the password database, never `$HOME`); the container backend refuses it
     (`harness_config_host_only`); the names stay reserved as grants; the name and path are reported as a launch fact.
* A3 `RunRequest.lease_s`: `3 x (T_boot + T_op) <= lease_s <= 14400`; the controller's `Timeouts(lease=lease_s)`; `check_budget` then accepts
     `timeout_s` up to it; without it a `timeout_s` above the default lease is still refused.
* A4 head + tail output retention on both backends: first half and last half of `OUTPUT_MAX` around one marker line, redaction applied to both
     parts, output under the cap unchanged.

Unit cases run everywhere (standard library). The end-to-end cases (E*) drive a REAL controller process through the run suite's rig
(`forgeworker-run.test.py`, loaded without running its cases): they need SQLite >= 3.51.3 and are skipped otherwise (failed under WF_REQUIRE_STORE).
Run: .venv/bin/python wellforge-plugin/scripts/tests/forgeworker-runner-session.test.py
"""
import importlib.util
import json
import os
import sqlite3
import sys
import threading
import traceback
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402

from forgeworker import authz as AZ  # noqa: E402
from forgeworker import credentials as CR  # noqa: E402
from forgeworker import images as IM  # noqa: E402
from forgeworker import node as N  # noqa: E402
from forgeworker import run as RUN  # noqa: E402
from forgeworker.backends import base as B  # noqa: E402
from forgeworker.backends import container as CB  # noqa: E402
from forgeworker.backends import host as HB  # noqa: E402
from forgeworker.clock import Timeouts  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-runner-session")
_wd = threading.Timer(900, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

EUID, SVC, OP = os.geteuid(), 4242, 4243
ROOT = T.make_tmp()
_n = [0]


def uniq(p="x"):
    _n[0] += 1
    return "%s%d" % (p, _n[0])


def case(name):
    def deco(fn):
        print("# %s" % name)
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            C.failed += 1
            print("  FAIL: %s raised %s: %s" % (name, type(e).__name__, e))
            if os.environ.get("WF_TRACE"):
                traceback.print_exc()
        return fn
    return deco


def reason_of(fn):
    try:
        fn()
    except WorkerError as e:
        return (e.code, e.detail.get("reason"))
    except B.LaunchSpecInvalid as e:
        return ("LaunchSpecInvalid", e.reason)
    except ValueError as e:
        return ("ValueError", None)
    except Exception as e:  # noqa: BLE001
        return ("%s: %s" % (type(e).__name__, e), None)
    return ("no error", None)


def mkdir(path, mode=0o700):
    os.makedirs(path, exist_ok=True)
    os.chmod(path, mode)
    return path


# ═══ A1. the `runner` session ════════════════════════════════════════════════════════════════════════════
TRUSTED = {"profile": "trusted_development", "service_uid": None, "operator_uid": None}
AUTON = {"profile": "autonomous_isolated", "service_uid": SVC, "operator_uid": OP}


class Accts:
    def groups(self, uid):
        return ({"svc"}, {uid})


class Console:
    def owners(self):
        return set()


def inv(node, **kw):
    kw.setdefault("platform", "linux")    # autonomous results below are Linux ones; macOS is A19-deferred (case A1.4)
    kw.setdefault("accounts", Accts())
    kw.setdefault("console", Console())
    return reason_of(lambda: N.check_invocation(node, **kw))


def sess(node, **kw):
    kw.setdefault("platform", "linux")    # autonomous results below are Linux ones; macOS is A19-deferred (case A1.4)
    kw.setdefault("accounts", Accts())
    kw.setdefault("console", Console())
    return reason_of(lambda: AZ.check_session(node, **kw))


@case("A1.1 runner on trusted-development: allowed attended as a non-root uid; unattended and euid 0 refused")
def _():
    for label, f in (("node.check_invocation", inv), ("authz.check_session", sess)):
        C.check("[%s] runner, attended, euid %d: allowed" % (label, EUID), f(TRUSTED, session="runner", unattended=False, euid=EUID), ("no error", None))
        C.check("[%s] runner, attended, another non-root uid: allowed" % label, f(TRUSTED, session="runner", euid=SVC), ("no error", None))
        C.check("[%s] runner + unattended: refused" % label, f(TRUSTED, session="runner", unattended=True, euid=EUID),
                ("capability_unavailable", "runner_unattended"))
        C.check("[%s] runner as euid 0: refused (identity_mismatch, as every session)" % label, f(TRUSTED, session="runner", euid=0),
                ("identity_mismatch", "euid_0"))


@case("A1.2 runner on an autonomous node: refused (runner_on_autonomous) even as the service uid; unattended refused there too")
def _():
    for label, f in (("node.check_invocation", inv), ("authz.check_session", sess)):
        C.check("[%s] runner as the service uid: runner_on_autonomous" % label, f(AUTON, session="runner", euid=SVC),
                ("capability_unavailable", "runner_on_autonomous"))
        C.check("[%s] runner as another uid: still refused" % label, f(AUTON, session="runner", euid=EUID)[0], "capability_unavailable")
        C.check("[%s] runner + unattended on autonomous: refused" % label, f(AUTON, session="runner", unattended=True, euid=SVC),
                ("capability_unavailable", "runner_unattended"))
        C.check("[%s] runner as euid 0 on autonomous: euid_0" % label, f(AUTON, session="runner", euid=0), ("identity_mismatch", "euid_0"))


@case("A1.3 scheduler and controller: exactly as before")
def _():
    for label, f in (("node.check_invocation", inv), ("authz.check_session", sess)):
        C.check("[%s] trusted scheduler" % label, f(TRUSTED, session="scheduler", euid=EUID), ("capability_unavailable", "scheduler_on_trusted_development"))
        C.check("[%s] trusted controller" % label, f(TRUSTED, session="controller", euid=EUID), ("no error", None))
        C.check("[%s] trusted controller unattended" % label, f(TRUSTED, session="controller", unattended=True, euid=EUID),
                ("capability_unavailable", "unattended_on_trusted_development"))
        C.check("[%s] trusted scheduler unattended" % label, f(TRUSTED, session="scheduler", unattended=True, euid=EUID),
                ("capability_unavailable", "scheduler_on_trusted_development"))
        C.check("[%s] autonomous scheduler, service uid, unattended" % label, f(AUTON, session="scheduler", unattended=True, euid=SVC), ("no error", None))
        C.check("[%s] autonomous controller, service uid" % label, f(AUTON, session="controller", euid=SVC), ("no error", None))
        C.check("[%s] autonomous controller, wrong uid" % label, f(AUTON, session="controller", euid=EUID), ("identity_mismatch", "not_service_uid"))
        C.check("[%s] autonomous, service uid is the operator" % label, f(dict(AUTON, operator_uid=SVC), session="scheduler", euid=SVC),
                ("identity_mismatch", "service_uid_is_operator"))
        C.check("[%s] euid 0, scheduler" % label, f(TRUSTED, session="scheduler", euid=0), ("identity_mismatch", "euid_0"))


@case("A1.4 autonomous on macOS: deferred before any identity check (WF-008B A19), whatever the session")
def _():
    for label, f in (("node.check_invocation", inv), ("authz.check_session", sess)):
        C.check("[%s] darwin scheduler, service uid: autonomous_deferred" % label,
                f(AUTON, session="scheduler", unattended=True, euid=SVC, platform="darwin"), ("capability_unavailable", "autonomous_deferred"))
        C.check("[%s] darwin runner: still runner_on_autonomous (checked first)" % label,
                f(AUTON, session="runner", euid=SVC, platform="darwin"), ("capability_unavailable", "runner_on_autonomous"))


# ═══ A2. the harness config directory ════════════════════════════════════════════════════════════════════
def spec(**kw):
    d = {"argv": [sys.executable, "-c", "print(1)"], "timeout_s": 60}
    d.update(kw)
    return B.LaunchSpec.from_data(d)


@case("A2.1 LaunchSpec.harness_config is strict data: [name, absolute path], name CLAUDE_CONFIG_DIR or CODEX_HOME only; unknown fields still refused")
def _():
    s = spec(harness_config=["CLAUDE_CONFIG_DIR", "/a/b"])
    C.check("a JSON list becomes a tuple", s.harness_config, ("CLAUDE_CONFIG_DIR", "/a/b"))
    C.check("CODEX_HOME accepted", spec(harness_config=("CODEX_HOME", "/a/b")).harness_config, ("CODEX_HOME", "/a/b"))
    C.check("absent: None (every existing spec unchanged)", spec().harness_config, None)
    for bad, why in ((["HOME", "/a"], "HOME"), (["PATH", "/a"], "PATH"), (["XDG_CONFIG_HOME", "/a"], "XDG_CONFIG_HOME"), (["claude_config_dir", "/a"], "lower case"),
                     (["CLAUDE_CONFIG_DIR"], "one item"), (["CLAUDE_CONFIG_DIR", "/a", "/b"], "three items"), (["CLAUDE_CONFIG_DIR", "a/b"], "relative"),
                     (["CLAUDE_CONFIG_DIR", "/a/../b"], "'..'"), (["CLAUDE_CONFIG_DIR", "/a/./b"], "'.'"), (["CLAUDE_CONFIG_DIR", "/a\0b"], "NUL"),
                     (["CLAUDE_CONFIG_DIR", 5], "not a string"), ("CLAUDE_CONFIG_DIR=/a", "a string"), ({"CLAUDE_CONFIG_DIR": "/a"}, "an object"),
                     (["CLAUDE_CONFIG_DIR", "/" + "a" * 2000], "too long")):
        C.check("refused: %s" % why, reason_of(lambda: spec(harness_config=bad)), ("LaunchSpecInvalid", "harness_config"))
    C.check("unknown fields are still refused", reason_of(lambda: spec(env={"CLAUDE_CONFIG_DIR": "/a"})), ("LaunchSpecInvalid", "unknown_field"))
    C.check("unknown fields are still refused (harness_config_dir is not the field name)", reason_of(lambda: spec(harness_config_dir="/a")),
            ("LaunchSpecInvalid", "unknown_field"))


@case("A2.2 the grant denylist is unchanged: CLAUDE_CONFIG_DIR and CODEX_HOME still cannot be grants")
def _():
    for n in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        C.check("%s is in RESERVED_EXACT" % n, n in CR.RESERVED_EXACT, True)
        C.check("%s as a grant name: reserved" % n, CR.name_problem(n), "reserved")
        C.raises("%s as a grant: grant_reserved" % n, "grant_reserved", lambda: CR.check_name(n))


class HostWorld:
    """A host backend with a root, a config directory inside it and an injected real home: every check passes until one is broken."""

    def __init__(self, **kw):
        self.dir = mkdir(os.path.join(ROOT, uniq("h")))
        self.root = mkdir(os.path.join(self.dir, "harness"))
        self.cfg = mkdir(os.path.join(self.root, "claude-code"))
        self.home = mkdir(os.path.join(self.dir, "home"))
        self.scratch = mkdir(os.path.join(self.dir, "scratch"))
        self.ws_path = mkdir(os.path.join(self.dir, "ws"))
        self.events = []
        hkw = dict(run_id="r1", attempt_id="a1", scratch_root=self.scratch, trusted_host=True, profile="trusted_development", lease_budget=180,
                   euid=EUID, track=lambda *a: self.events.append(a), harness_config_root=self.root, home_of=lambda uid: self.home, allow_sticky=True)
        hkw.update(kw)
        self.be = HB.HostBackend(**hkw)
        self.ws = self.be.issue_workspace(self.ws_path)

    def launch(self, path, name="CLAUDE_CONFIG_DIR", argv=None, timeout_s=60):
        s = spec(harness_config=[name, path], argv=argv or [sys.executable, "-c", "import os;print('CFG=%s' % os.environ.get('" + name + "', '<none>'))"],
                 timeout_s=timeout_s)
        return self.be.launch(s, self.ws, None, "unrestricted")

    def refused(self, path, **kw):
        before = sorted(os.listdir(self.scratch))
        r = reason_of(lambda: self.launch(path, **kw))
        side = (sorted(os.listdir(self.scratch)) != before) or bool(self.be._procs) or bool(self.events)
        return r, side


def out_of(be, h):
    be.wait(h, 60)
    with open(be.output_path(h), "rb") as f:
        return f.read().decode()


@case("A2.3 host backend: a valid config directory is delivered as that one extra variable, after the allowlist; the fact is recorded")
def _():
    w = HostWorld()
    h = w.launch(w.cfg)
    C.check("the child sees CLAUDE_CONFIG_DIR = the (resolved) directory", out_of(w.be, h).strip(), "CFG=%s" % os.path.realpath(w.cfg))
    C.check("the backend records (name, path) for the caller's journal", w.be.harness_config, ("CLAUDE_CONFIG_DIR", os.path.realpath(w.cfg)))
    w2 = HostWorld()
    cx = mkdir(os.path.join(w2.root, "codex"))
    h = w2.launch(cx, name="CODEX_HOME")
    C.check("CODEX_HOME delivered the same way", out_of(w2.be, h).strip(), "CFG=%s" % cx)
    w3 = HostWorld()
    argv = [sys.executable, "-c", "import os,json;print(json.dumps(sorted(os.environ)))"]
    h = w3.launch(w3.cfg, argv=argv)
    names = json.loads(out_of(w3.be, h))
    allowed = {"PATH", "LANG", "TZ", "HOME", "TMPDIR", "CLAUDE_CONFIG_DIR"}
    C.check("the child's environment is the allowlist plus exactly that name (macOS may add __CF_USER_TEXT_ENCODING)",
            sorted(set(names) - {"__CF_USER_TEXT_ENCODING", "PWD", "SHLVL", "_"}), sorted(allowed))
    h = w3.be.launch(spec(argv=argv), w3.ws, None, "unrestricted")
    C.check("without harness_config nothing extra is set (unchanged behaviour)", "CLAUDE_CONFIG_DIR" in json.loads(out_of(w3.be, h)), False)
    C.check("and no fact is recorded for that launch", w3.be.harness_config, None)


@case("A2.4 host backend refusals, each before any side effect (no process, no directory, no obligation)")
def _():
    w = HostWorld()
    link = os.path.join(w.root, "link")
    os.symlink(w.cfg, link)
    C.check("a symlinked config directory", w.refused(link), (("fs_unsafe_path", "harness_config_symlink"), False))
    lroot = os.path.join(w.dir, "lroot")
    os.symlink(w.root, lroot)
    C.check("a config directory reached through a symlinked parent outside the root's own spelling", w.refused(os.path.join(lroot, "claude-code")),
            (("fs_unsafe_path", "harness_config_outside_root"), False))
    for m in (0o750, 0o755, 0o500, 0o1700, 0o777):
        d = mkdir(os.path.join(w.root, uniq("m")), m)
        C.check("mode %s (exactly 0700 is required)" % oct(m), w.refused(d), (("fs_unsafe_path", "harness_config_mode"), False))
        os.chmod(d, 0o700)
    f = os.path.join(w.root, "file")
    open(f, "w").close()
    C.check("a regular file", w.refused(f), (("fs_unsafe_path", "harness_config_not_dir"), False))
    C.check("a missing directory", w.refused(os.path.join(w.root, "nope")), (("fs_unsafe_path", "harness_config_missing"), False))
    outside = mkdir(os.path.join(w.dir, "outside"))
    C.check("a directory outside the root", w.refused(outside), (("fs_unsafe_path", "harness_config_outside_root"), False))
    C.check("the root itself", w.refused(w.root), (("fs_unsafe_path", "harness_config_outside_root"), False))
    sib = mkdir(w.root + "-sibling")
    C.check("a sibling sharing the root's prefix", w.refused(sib), (("fs_unsafe_path", "harness_config_outside_root"), False))

    # wrong owner: this process cannot chown, so the backend is told the euid is another uid (the directory stays ours)
    wo = HostWorld(euid=EUID + 1)
    C.check("a directory not owned by the euid (injected euid)", wo.refused(wo.cfg), (("fs_unsafe_path", "harness_config_owner"), False))
    real_lstat = os.lstat

    def lstat_other(path, *a, **k):
        st = real_lstat(path, *a, **k)
        if os.fspath(path) == w.cfg:
            fl = list(st)
            fl[4] = EUID + 7
            return os.stat_result(fl)
        return st
    os.lstat = lstat_other
    try:
        C.check("a directory owned by another uid (injected lstat)", w.refused(w.cfg), (("fs_unsafe_path", "harness_config_owner"), False))
    finally:
        os.lstat = real_lstat

    # the root
    for label, mk in (("group-readable root", lambda: mkdir(os.path.join(ROOT, uniq("root")), 0o750)),
                      ("world-readable root", lambda: mkdir(os.path.join(ROOT, uniq("root")), 0o755))):
        r = mk()
        cfg = mkdir(os.path.join(r, "cc"))
        wr = HostWorld(harness_config_root=r)
        C.check("a %s" % label, wr.refused(cfg), (("fs_unsafe_path", "harness_config_root_unsafe"), False))
    real_root = mkdir(os.path.join(ROOT, uniq("realroot")))
    cfg = mkdir(os.path.join(real_root, "cc"))
    sroot = os.path.join(ROOT, uniq("symroot"))
    os.symlink(real_root, sroot)
    wr = HostWorld(harness_config_root=sroot)
    C.check("a symlinked root", wr.refused(os.path.join(sroot, "cc")), (("fs_unsafe_path", "harness_config_root_unsafe"), False))
    wr = HostWorld(harness_config_root=None)
    C.check("no harness_config_root configured", wr.refused(wr.cfg), (("capability_unavailable", "harness_config_root_unset"), False))
    wr = HostWorld(harness_config_root=os.path.join(ROOT, "missing-root"))
    C.check("a root that does not exist", wr.refused(wr.cfg), (("fs_unsafe_path", "harness_config_root_unsafe"), False))


@case("A2.5 the operator's real ~/.claude and ~/.codex: refused when equal or inside; the real home is the password database's, never $HOME")
def _():
    # the injected real home IS the root, so `<home>/.claude` lies inside the root and only the home check can refuse it
    w = HostWorld()
    w.be._home_of = lambda uid: w.root
    for sub in (".claude", ".codex"):
        top = mkdir(os.path.join(w.root, sub))
        inner = mkdir(os.path.join(top, "inner"))
        C.check("~/%s itself" % sub, w.refused(top), (("fs_unsafe_path", "harness_config_operator_home"), False))
        C.check("inside ~/%s" % sub, w.refused(inner), (("fs_unsafe_path", "harness_config_operator_home"), False))
    other = mkdir(os.path.join(w.root, ".claude-not"))
    C.check("a sibling named .claude-not is not ~/.claude", w.refused(other), (("no error", None), True))
    # the home is reached through a symlink: the real path is compared too
    w2 = HostWorld()
    link_home = os.path.join(w2.dir, "linkhome")
    os.symlink(w2.root, link_home)
    w2.be._home_of = lambda uid: link_home
    d = mkdir(os.path.join(w2.root, ".claude"))
    C.check("a home given through a symlink still protects its real ~/.claude", w2.refused(d), (("fs_unsafe_path", "harness_config_operator_home"), False))
    # unknown euid in the password database: refused
    w3 = HostWorld()
    w3.be._home_of = None
    w3.be._euid = 2 ** 31 - 7
    C.check("an euid with no password entry: the home cannot be established (the owner check comes first, so it is checked directly)",
            reason_of(lambda: HB.check_harness_config(w3.cfg, w3.root, euid=2 ** 31 - 7, home_of=None)),
            ("fs_unsafe_path", "harness_config_owner"))
    real_lstat = os.lstat

    def own_all(path, *a, **k):
        st = real_lstat(path, *a, **k)
        fl = list(st)
        fl[4] = 2 ** 31 - 7
        return os.stat_result(fl)
    os.lstat = own_all
    try:
        C.check("an euid with no password entry: harness_config_home_unknown",
                reason_of(lambda: HB.check_harness_config(w3.cfg, w3.root, euid=2 ** 31 - 7, home_of=None)), ("fs_unsafe_path", "harness_config_home_unknown"))
    finally:
        os.lstat = real_lstat
    C.check("a home resolver that fails: harness_config_home_unknown",
            reason_of(lambda: HB.check_harness_config(w3.cfg, w3.root, euid=EUID, home_of=lambda uid: (_ for _ in ()).throw(KeyError(uid)))),
            ("fs_unsafe_path", "harness_config_home_unknown"))
    # $HOME is not read: pointing $HOME at a fake home whose .claude is the config directory changes nothing (the real home is elsewhere)
    w4 = HostWorld(home_of=None)
    fake_claude = mkdir(os.path.join(w4.root, ".claude"))
    saved = os.environ.get("HOME")
    os.environ["HOME"] = w4.root
    try:
        import pwd
        real_home = pwd.getpwuid(EUID).pw_dir
        C.true("(precondition) the real home is not the fake $HOME", os.path.realpath(real_home) != os.path.realpath(w4.root))
        C.check("$HOME/.claude is not treated as the operator's home: accepted, the real home decides",
                reason_of(lambda: HB.check_harness_config(fake_claude, w4.root, euid=EUID)), ("no error", None))
    finally:
        if saved is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = saved


@case("A2.6 the container backend refuses any harness_config: capability_unavailable / harness_config_host_only, before anything else")
def _():
    fence = types.SimpleNamespace(client=object(), run_id="r1", attempt_id="a1")
    img = IM.VerifiedImage(image_id="sha256:" + "0" * 64, user="10001:10001", volumes=(), provenance={})
    for label in ("trusted_development", "autonomous_isolated"):
        be = CB.ContainerBackend(fence, image=img, epoch=lambda: "e", label=label, lease_budget=180)
        for pol in ("none", "run-local", "unrestricted"):
            C.check("[%s, %s] refused" % (label, pol), reason_of(lambda: be.launch(spec(harness_config=["CLAUDE_CONFIG_DIR", "/x/y"]), None, None, pol)),
                    ("capability_unavailable", "harness_config_host_only"))
        C.check("[%s] CODEX_HOME refused too" % label, reason_of(lambda: be.launch(spec(harness_config=["CODEX_HOME", "/x/y"]), None, None, "none")),
                ("capability_unavailable", "harness_config_host_only"))
        C.check("[%s] without harness_config the launch goes on to its usual checks (here: the workspace is not this backend's)" % label,
                reason_of(lambda: be.launch(spec(), None, None, "none"))[0] != "capability_unavailable", True)


# ═══ A3. lease_s ═════════════════════════════════════════════════════════════════════════════════════════
def base_request(**kw):
    d = dict(run_id="r1", task_id="t1", attempt_id="a1", holder="h", token=1, repo="/r", sha="0" * 40, state_dir=os.path.join(ROOT, "st"), runs_root=os.path.join(ROOT, "runs"),
             spec={"argv": ["x"], "timeout_s": 60}, backend="host", network_policy="unrestricted", trusted_host=True, scratch_root=os.path.join(ROOT, uniq("sc")))
    d.update(kw)
    return d


@case("A3.1 RunRequest.lease_s: optional, a number in [3 x (T_boot + T_op), 14400]; strict parsing unchanged")
def _():
    low = 3 * (Timeouts().t_boot + Timeouts().t_op)
    C.check("(the default lease is the lower bound)", (low, Timeouts().lease), (180, 180))
    C.check("absent: None", RUN.RunRequest.from_data(base_request()).lease_s, None)
    for ok in (None, 180, 180.0, 900, 3600.5, 14400):
        C.check("accepted: %r" % (ok,), RUN.RunRequest.from_data(base_request(lease_s=ok)).lease_s, ok)
    for bad in (179, 179.99, 0, -1, 14400.01, 14401, 10 ** 9, float("inf"), float("nan"), True, False, "900", [900], {"s": 900}):
        C.check("refused: %r" % (bad,), reason_of(lambda: RUN.RunRequest.from_data(base_request(lease_s=bad)))[0], "ValueError")
    C.check("refused on direct construction too", reason_of(lambda: RUN.RunRequest(**dict(base_request(), lease_s=10)))[0], "ValueError")
    C.check("round trip keeps it", RUN.RunRequest.from_data(RUN.RunRequest.from_data(base_request(lease_s=900)).to_data()).lease_s, 900)
    C.check("unknown fields still refused", reason_of(lambda: RUN.RunRequest.from_data(base_request(lease=900)))[0], "ValueError")
    for bad in (5, "rel/dir", True):
        C.check("harness_config_root refused: %r" % (bad,), reason_of(lambda: RUN.RunRequest.from_data(base_request(harness_config_root=bad)))[0], "ValueError")
    C.check("harness_config_root accepted: absolute", RUN.RunRequest.from_data(base_request(harness_config_root="/s/harness")).harness_config_root, "/s/harness")


@case("A3.2 the controller's Timeouts take lease_s; check_budget then accepts timeout_s up to it; without it the default lease still refuses")
def _():
    no = RUN.RunRequest.from_data(base_request())
    yes = RUN.RunRequest.from_data(base_request(lease_s=900))
    C.check("no lease_s: the default lease (180 s)", RUN.controller_timeouts(no, RUN.Env()).lease, 180)
    C.check("lease_s 900: the controller's lease is 900", RUN.controller_timeouts(yes, RUN.Env()).lease, 900)
    t = Timeouts(connect=1, t_op=10, t_boot=20, t_v=40, d_v=100)
    C.check("injected Timeouts keep their other values, lease replaced", [getattr(RUN.controller_timeouts(yes, RUN.Env(timeouts=t)), k) for k in
                                                                         ("connect", "t_op", "t_boot", "t_v", "d_v", "lease")], [1, 10, 20, 40, 100, 900])
    C.check("injected Timeouts without lease_s: unchanged", RUN.controller_timeouts(no, RUN.Env(timeouts=t)).lease, 90)
    s600 = spec(timeout_s=600)
    C.check("timeout_s 600 against the default lease: refused (timeout_over_lease)",
            reason_of(lambda: s600.check_budget(RUN.controller_timeouts(no, RUN.Env()).lease)), ("LaunchSpecInvalid", "timeout_over_lease"))
    C.check("timeout_s 600 with lease_s 900: accepted", reason_of(lambda: s600.check_budget(RUN.controller_timeouts(yes, RUN.Env()).lease)), ("no error", None))
    C.check("timeout_s 900 with lease_s 900: accepted (up to it)", reason_of(lambda: spec(timeout_s=900).check_budget(900)), ("no error", None))
    C.check("timeout_s 901 with lease_s 900: refused", reason_of(lambda: spec(timeout_s=901).check_budget(900)), ("LaunchSpecInvalid", "timeout_over_lease"))
    w = HostWorld()
    C.check("host backend with the default lease: timeout_s 600 refused at launch, before any side effect",
            w.refused(w.cfg, timeout_s=600), (("LaunchSpecInvalid", "timeout_over_lease"), False))


@case("A3.3 lease_s crosses to the dedicated controller process: the request file carries it and the child's Timeouts use it")
def _():
    seen = []

    class Spy:
        def __init__(self, argv, **kw):
            rp = argv[argv.index("--request") + 1]
            with open(rp) as f:
                seen.append(json.load(f))
            with open(argv[argv.index("--result") + 1], "w") as f:
                json.dump({"ok": True, "status": "completed", "spied": True}, f)
            self.pid = 1

        def wait(self, timeout=None):
            return 0
    req = RUN.RunRequest.from_data(base_request(lease_s=1200, harness_config_root="/s/harness"))
    res = RUN.run_attempt(req, popen=Spy, env=RUN.Env(allow_sticky=True), environ={})
    C.check("spawned, result returned", res.get("spied"), True)
    child = RUN.RunRequest.from_data(seen[0])
    C.check("the child's request carries lease_s and harness_config_root", (child.lease_s, child.harness_config_root), (1200, "/s/harness"))
    C.check("the child's controller Timeouts use it (Env() as forge-worker.py builds it)", RUN.controller_timeouts(child, RUN.Env()).lease, 1200)


# ═══ A4. head + tail output retention ═══════════════════════════════════════════════════════════════════
def marker(n):
    return b"\n[wellforge: output truncated: %d bytes omitted]\n" % n


class Frames:
    def __init__(self, chunks):
        self.chunks = chunks

    def iter_frames(self):
        for c in self.chunks:
            yield "stdout", c


def pump(chunks, redactor=None, cap=100, pre=b""):
    path = os.path.join(ROOT, uniq("out") + ".log")
    if pre:
        with open(path, "wb") as f:
            f.write(pre)
    saved = RUN.OUTPUT_MAX
    RUN.OUTPUT_MAX = cap
    try:
        p = RUN.OutputPump(Frames(chunks), path, redactor).start()
        p.join()
    finally:
        RUN.OUTPUT_MAX = saved
    with open(path, "rb") as f:
        return f.read(), p


@case("A4.1 the container OutputPump: under the cap unchanged; over it first half + marker + last half; bytes and mode")
def _():
    data, p = pump([b"a" * 30, b"b" * 70])
    C.check("exactly the cap: unchanged", (data, p.bytes, p.omitted), (b"a" * 30 + b"b" * 70, 100, 0))
    data, p = pump([b"hello\n", b"world\n"])
    C.check("small: unchanged", data, b"hello\nworld\n")
    data, p = pump([b"", b""])
    C.check("empty: empty", data, b"")
    stream = bytes(range(256)) * 4                  # 1024 bytes
    chunks = [stream[i:i + 37] for i in range(0, len(stream), 37)]
    data, p = pump(chunks)
    C.check("over: head 50 + marker + tail 50", data, stream[:50] + marker(1024 - 100) + stream[-50:])
    C.check("the reported size is the file's; the omitted count is exact", (p.bytes, p.omitted, len(data)), (len(data), 924, 100 + len(marker(924))))
    C.check("the file is owner-only", T.mode(os.path.join(ROOT, "out%d.log" % _n[0])), 0o600)
    data, _ = pump([stream])
    C.check("one big frame: the same", data, stream[:50] + marker(924) + stream[-50:])
    data, _ = pump([b"x"] * 101)
    C.check("one byte over: one byte omitted", data, b"x" * 50 + marker(1) + b"x" * 50)
    data, _ = pump([b"H" * 60, b"m" * 1000, b"TERMINAL-EVENT\n"])
    C.check("the terminal event at the end survives (plan §17 R10)", data.endswith(b"TERMINAL-EVENT\n"), True)
    data, _ = pump([b"X" * 200], cap=101)
    C.check("an odd cap: head 50, tail 51", data, b"X" * 50 + marker(99) + b"X" * 51)
    data, _ = pump([b"z" * 300], pre=b"PREVIOUS")
    C.check("an existing file keeps what it held before this pump", data, b"PREVIOUS" + b"z" * 50 + marker(200) + b"z" * 50)


@case("A4.2 the container OutputPump redacts both parts")
def _():
    red = CR.Redactor({"API_TOKEN": "S3CRET-VALUE"})
    head = b"start S3CRET-VALUE end\n"
    tail = b"last S3CRET-VALUE\n"
    data, _ = pump([head, b"." * 500, tail], red, cap=120)
    C.check("no granted value in either part", b"S3CRET-VALUE" in data, False)
    C.check("the head's value is redacted", data.startswith(b"start [REDACTED:API_TOKEN] end\n"), True)
    C.check("the tail's value is redacted", data.endswith(b"last [REDACTED:API_TOKEN]\n"), True)
    C.check("one marker", data.count(b"[wellforge: output truncated:"), 1)


class _HostCtx:
    def __init__(self):
        self.fence = types.SimpleNamespace(path=mkdir(os.path.join(ROOT, uniq("att"))))


def host_out(raw, prepared=None, cap=100, margin=None):
    c = _HostCtx()
    src = os.path.join(ROOT, uniq("raw"))
    with open(src, "wb") as f:
        f.write(raw)
    be = types.SimpleNamespace(output_path=lambda h: src)
    saved = (RUN.OUTPUT_MAX, RUN.REDACT_MARGIN)
    RUN.OUTPUT_MAX = cap
    if margin is not None:
        RUN.REDACT_MARGIN = margin
    try:
        n = RUN._host_output(c, be, None, prepared)
    finally:
        RUN.OUTPUT_MAX, RUN.REDACT_MARGIN = saved
    p = os.path.join(c.fence.path, "output.log")
    with open(p, "rb") as f:
        return f.read(), n, T.mode(p)


@case("A4.3 the host output: under the cap unchanged; over it first half + marker + last half; the size returned")
def _():
    data, n, m = host_out(b"hello\n")
    C.check("small: unchanged, owner-only", (data, n, m), (b"hello\n", 6, 0o600))
    data, n, _ = host_out(b"q" * 100)
    C.check("exactly the cap: unchanged", (data, n), (b"q" * 100, 100))
    stream = bytes(range(256)) * 4
    data, n, _ = host_out(stream)
    C.check("over: head + marker + tail", (data, n), (stream[:50] + marker(924) + stream[-50:], 100 + len(marker(924))))
    data, _, _ = host_out(b"H" * 60 + b"m" * 10000 + b"TERMINAL-EVENT\n")
    C.check("the terminal event survives", data.endswith(b"TERMINAL-EVENT\n"), True)
    data, _, _ = host_out(b"y" * 101)
    C.check("one byte over", data, b"y" * 50 + marker(1) + b"y" * 50)


@case("A4.4 the host output redacts both parts, including a value straddling either cut")
def _():
    prep = types.SimpleNamespace(redactor=lambda: CR.Redactor({"API_TOKEN": "S3CRET-VALUE"}))
    raw = b"S3CRET-VALUE " + b"a" * 30 + b"S3CRET-VALUE" + b"." * 500 + b"S3CRET-VALUE" + b"b" * 30 + b" S3CRET-VALUE\n"
    data, _, _ = host_out(raw, prep, cap=100)
    C.check("no granted value, whole or in part at a cut, in the output", any(frag in data for frag in (b"S3CRET", b"CRET-VALUE", b"S3CRET-VALUE")), False)
    C.check("both parts carry the redaction placeholder", (data[:50].count(b"[REDACTED:API_TOKEN]") >= 1, data[-50:].count(b"[REDACTED:API_TOKEN]") >= 1), (True, True))
    C.check("one marker", data.count(b"[wellforge: output truncated:"), 1)
    under = b"x S3CRET-VALUE y\n"
    C.check("under the cap: redacted as before", host_out(under, prep)[0], b"x [REDACTED:API_TOKEN] y\n")


# ═══ E. end to end, in a real controller process (the run suite's rig) ═══════════════════════════════════
def e2e():
    if sqlite3.sqlite_version_info < (3, 51, 3):
        if os.environ.get("WF_REQUIRE_STORE"):
            C.failed += 1
            print("  FAIL: the end-to-end cases need SQLite >= 3.51.3 (this: %s) and WF_REQUIRE_STORE is set" % sqlite3.sqlite_version)
            return None
        print("# SKIPPED (E*): needs SQLite >= 3.51.3 (this: %s). This is not a verification of the end-to-end cases." % sqlite3.sqlite_version)
        return None
    os.environ["WF_RUN_LIB"] = "1"
    s = importlib.util.spec_from_file_location("forgeworker_run_rig", os.path.join(HERE, "forgeworker-run.test.py"))
    rt = importlib.util.module_from_spec(s)
    s.loader.exec_module(rt)
    return rt


RT = e2e()


def e2e_case(name):
    if RT is None:
        return lambda fn: fn
    return case(name)


def output_log(rig):
    with open(os.path.join(rig.runs, rig.k["run_id"], rig.k["attempt_id"], "output.log"), "rb") as f:
        return f.read()


SIM = RT is not None and not RT.LINUX_REAL           # macOS: Linux group semantics through `ps`, so a host run can complete (the run suite's `sim`)
DONE = ("completed", True)


@e2e_case("E1 a host run with a harness config directory: the worker sees it, the result reports the name and path; a bad one fails before launch")
def _():
    rig = RT.HostRig(sim=SIM)
    root = mkdir(os.path.join(rig.dir, "harness"))
    cfg = mkdir(os.path.join(root, "claude-code"))
    argv = [sys.executable, "-c", "import os;print('CFG=' + os.environ.get('CLAUDE_CONFIG_DIR', '<none>'))"]
    rc, res = rig.run_child(rig.host_request(spec={"argv": argv, "harness_config": ["CLAUDE_CONFIG_DIR", cfg]}, harness_config_root=root), sim=rig.sim)
    C.check("completed", (res["status"], res["ok"]), DONE)
    C.check("the worker saw CLAUDE_CONFIG_DIR", output_log(rig).strip(), ("CFG=" + os.path.realpath(cfg)).encode())
    C.check("the result reports the launch fact (name, path)", res.get("harness_config"), {"name": "CLAUDE_CONFIG_DIR", "path": os.path.realpath(cfg)})
    rig.close()
    rig = RT.HostRig(sim=SIM)
    root = mkdir(os.path.join(rig.dir, "harness"))
    cfg = mkdir(os.path.join(root, "claude-code"), 0o755)
    rc, res = rig.run_child(rig.host_request(spec={"argv": argv, "harness_config": ["CLAUDE_CONFIG_DIR", cfg]}, harness_config_root=root), sim=rig.sim)
    C.check("mode 0755: failed with fs_unsafe_path / harness_config_mode", (res["status"], res["error"]["code"], res["error"]["detail"].get("reason")),
            ("failed", "fs_unsafe_path", "harness_config_mode"))
    C.check("no worker obligation was ever opened, nothing blocks", ([r for r in rig.host_rows()], res["blocking"]), ([], []))
    rig.close()
    rig = RT.HostRig(sim=SIM)
    cfg = mkdir(os.path.join(rig.dir, "harness", "claude-code"))
    rc, res = rig.run_child(rig.host_request(spec={"argv": argv, "harness_config": ["CLAUDE_CONFIG_DIR", cfg]}), sim=rig.sim)
    C.check("no harness_config_root in the request: capability_unavailable / harness_config_root_unset",
            (res["status"], res["error"]["code"], res["error"]["detail"].get("reason")), ("failed", "capability_unavailable", "harness_config_root_unset"))
    rig.close()


@e2e_case("E2 a container run with a harness config directory: refused (harness_config_host_only), no worker container, nothing blocks")
def _():
    rig = RT.Rig()
    rig.fake.worker_code = 0
    root = mkdir(os.path.join(rig.dir, "harness"))
    cfg = mkdir(os.path.join(root, "claude-code"))
    rc, res = rig.run_child(rig.request(spec=rig.spec(harness_config=["CLAUDE_CONFIG_DIR", cfg]), harness_config_root=root))
    C.check("failed: capability_unavailable / harness_config_host_only", (res["status"], res["error"]["code"], res["error"]["detail"].get("reason")),
            ("failed", "capability_unavailable", "harness_config_host_only"))
    C.check("no worker container was created", [c for c in rig.fake.containers.values() if c["Name"].lstrip("/").startswith("wf-wrk-")], [])
    C.check("nothing blocks", rig.blocking(), [])
    rig.close()


@e2e_case("E3 lease_s end to end: timeout_s above the default lease is refused without it, accepted with it")
def _():
    argv = [sys.executable, "-c", "print('ran')"]
    rig = RT.HostRig(sim=SIM)
    rc, res = rig.run_child(rig.host_request(spec={"argv": argv, "timeout_s": 600}), sim=rig.sim)
    C.check("timeout_s 600, no lease_s: failed, timeout_over_lease, the worker never ran", (res["status"], res["error"]["code"], "timeout_over_lease" in res["error"]["message"],
                                                                                        rig.host_rows()), ("failed", "LaunchSpecInvalid", True, []))
    rig.close()
    rig = RT.HostRig(sim=SIM)
    rc, res = rig.run_child(rig.host_request(spec={"argv": argv, "timeout_s": 600}, lease_s=900), sim=rig.sim)
    C.check("timeout_s 600, lease_s 900: completed", (res["status"], res["ok"], output_log(rig)), ("completed", True, b"ran\n"))
    rig.close()
    rig = RT.HostRig(sim=SIM)
    rc, res = rig.run_child(rig.host_request(spec={"argv": argv, "timeout_s": 901}, lease_s=900), sim=rig.sim)
    C.check("timeout_s 901, lease_s 900: failed", (res["status"], res["error"]["code"]), ("failed", "LaunchSpecInvalid"))
    rig.close()


@e2e_case("E4 a host worker writing more than OUTPUT_MAX: the first half, one marker, the last half (the terminal line survives), granted values redacted")
def _():
    rig = RT.HostRig(sim=SIM)
    src = ("import os, sys\nw = sys.stdout.buffer\nw.write(b'HEAD-START token=' + os.environ['API_TOKEN'].encode() + b'\\n')\n"
           "line = b'x' * 1023 + b'\\n'\nfor _ in range(9 * 1024):\n    w.write(line)\n"
           "w.write(b'tail token=' + os.environ['API_TOKEN'].encode() + b'\\nTERMINAL-EVENT\\n')\n")
    req = rig.host_request(spec={"argv": [sys.executable, "-c", src], "required_credential_names": ["API_TOKEN"], "stdin_protocol": "bootstrap"},
                           grants=["API_TOKEN=env:SRC_TOKEN"],
                           grant_notes={"API_TOKEN": {"declared_lifetime": "static", "declared_revocation": "manual", "scope_note": "synthetic test credential"}})
    rc, res = rig.run_child(req, sim=rig.sim, environ={"SRC_TOKEN": "synthetic-secret-E4"})
    if os.environ.get("WF_TRACE"):
        print(json.dumps(res, default=str)[:2000])
    data = output_log(rig)
    total = len(b"HEAD-START token=synthetic-secret-E4\n") + 9 * 1024 * 1024 + len(b"tail token=synthetic-secret-E4\nTERMINAL-EVENT\n")
    C.check("completed", (res["status"], res["ok"]), DONE)
    C.check("starts with the head, ends with the terminal event", (data[:40].startswith(b"HEAD-START token=[REDACTED:API_TOKEN]"), data.endswith(b"TERMINAL-EVENT\n")),
            (True, True))
    C.check("no granted value anywhere", b"synthetic-secret-E4" in data, False)
    C.check("the tail's value is redacted", b"tail token=[REDACTED:API_TOKEN]\nTERMINAL-EVENT\n" in data[-200:], True)
    C.check("exactly one marker, naming the raw bytes omitted", data.count(b"[wellforge: output truncated:"), 1)
    C.check("the marker sits after the first half", data[RUN.OUTPUT_MAX // 2:RUN.OUTPUT_MAX // 2 + len(marker(total - RUN.OUTPUT_MAX))], marker(total - RUN.OUTPUT_MAX))
    C.check("the size stays within OUTPUT_MAX plus the marker, and the result says so", (len(data) <= RUN.OUTPUT_MAX + len(marker(total)), res["output_bytes"]),
            (True, len(data)))
    rig.close()


if RT is not None:
    for f in RT.FAKES:
        f.stop()
    for p_ in RT.CHILDREN:
        if p_.poll() is None:
            p_.kill()
    T.cleanup(RT.ROOT)
T.cleanup(ROOT)
C.done()
