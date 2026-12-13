#!/usr/bin/env python3
"""forgenode D2 proof driver (WF-008B plan §5.3, §5.5; docs/NODE-PROVISIONING.md §4.3): `proofhost` with a recording fake
executor that simulates the System keychain, the launchd job and the status file, and a fake clock. Nothing is run on
the host: no `security`, no `launchctl`, no sudo. Checks the exact command sequence of every case, that no value ever
reaches an argv or an environment, that cleanup runs on exceptions, the root / declared-slot refusals, and the stop
decision when row 2 fails."""
import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import cli  # noqa: E402
from forgenode import proof as P  # noqa: E402
from forgenode import proofhost as PH  # noqa: E402
from forgenode import secrets as S  # noqa: E402
from forgenode.layout import Layout  # noqa: E402
T.exercise_deferred_autonomous()   # A19: this suite exercises autonomous nodes and the deferred macOS paths on any host; the default refusal is pinned by its A19 cases

C = T.Checker("forgenode-proof")
ROOT = T.make_tmp()
CLEAN = os.path.join(ROOT, "clean")      # the leak-scan target of full runs (the host's real paths are never walked)
os.mkdir(CLEAN, 0o700)
SCRIPTS = os.path.dirname(HERE)
LAY = Layout("darwin")                   # production paths: only ever handed to the fake executor
SEC, LC, SUDO, ENV = "/usr/bin/security", "/bin/launchctl", "/usr/bin/sudo", "/usr/bin/env"
SVC, SLOT, KC = "dev.wellforge.node", "WELLFORGE_PROOF_TOKEN", "/Library/Keychains/System.keychain"
PY = LAY.python("3.13.1")
CFG = T.sample_config(credentials=[{"name": SLOT, "purpose": "proof:d2"}])
BOOT = [PY, "-I", "-S", "-B", LAY.entry_script(T.RELEASE_ID), "bootstrap", "--config", LAY.node_config]
PLIST = LAY.service_definitions["node_plist"]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeHost:
    """The executor interface over a simulated host. `calls` records (argv, env, input) for every run."""

    def __init__(self, clock, *, deny=True, refuse_acl=True, dyld_seen=True, use_planted=False, raise_on=None):
        self.clock, self.calls, self.dirs = clock, [], set()
        self.item = None                       # {"value", "trusted"} in the System keychain
        self.planted = {}                      # keychain path -> value
        self.status, self.pid, self.loaded = None, 100, True
        self.deny, self.refuse_acl, self.dyld_seen, self.use_planted = deny, refuse_acl, dyld_seen, use_planted
        self.raise_on = raise_on               # predicate(argv, env) -> raise RuntimeError
        self.allowed = set()

    def allow_interpreter(self, path):
        self.allowed.add(path)

    def _status(self, phase, code=None, digest=None):
        self.pid += 1
        rec = {"schema": "wellforge-node-status/1", "phase": phase, "code": code, "pid": self.pid, "since": str(self.pid)}
        if digest:
            rec["proof"] = {"sha256": digest}
        self.status = rec

    def _bootstrap_outcome(self, value_source):
        v = value_source()
        if v is None or (v["trusted"] == "" and self.refuse_acl) or len(v["value"].encode()) > S.MAX_VALUE:
            self._status("refused", "credential_unavailable")
        else:
            self._status("waiting_runtime", digest=P.sha256_hex(v["value"]))

    def run(self, argv, *, input=None, timeout=10.0, max_out=65536, env=None):
        self.calls.append((list(argv), dict(env or {}), input))
        self.clock.t += 0.1
        if self.raise_on and self.raise_on(argv, env or {}):
            raise RuntimeError("injected host failure")
        ok = S.Result(0, b"", b"", False, False)
        if argv[0] == SEC and argv[1] == "add-generic-password":
            line = input.split(b"\n")[0].decode()
            self.item = {"value": line, "trusted": argv[argv.index("-T") + 1]}
            return ok
        if argv[0] == SEC and argv[1] == "find-generic-password":
            return ok if self.item else S.Result(44, b"", b"could not be found", False, False)
        if argv[0] == SEC and argv[1] == "delete-generic-password":
            had, self.item = self.item, None
            return ok if had else S.Result(44, b"", b"could not be found", False, False)
        if argv[0] == SEC and argv[1:] == ["-i"]:
            lines = input.decode().splitlines()
            kc = lines[0].split()[-1]
            self.planted[kc] = lines[1].split()[-2]
            return ok
        if argv[0] == SEC and argv[1] == "delete-keychain":
            self.planted.pop(argv[2], None)
            return ok
        if SUDO in argv and SEC in argv:          # row 2 probes, also inside `launchctl asuser`
            if self.deny:
                return S.Result(44, b"", b"denied", False, False)
            return S.Result(0, (self.item["value"] + "\n").encode(), b"", False, False)
        if argv[0] == SUDO or argv[0] == "/usr/bin/getconf":
            user = argv[3] if argv[0] == SUDO else "root"
            return S.Result(0, ("/var/folders/zz/%s/T/\n" % user.strip("_")).encode(), b"", False, False)
        if argv[0] == "/bin/ps":
            return S.Result(0, b"  1 /sbin/launchd\n", b"", False, False)
        if argv[:2] == [LC, "kickstart"]:
            self._bootstrap_outcome(lambda: self.item)
            return ok
        if argv[:2] == [LC, "bootout"]:
            self.loaded = False
            return ok
        if argv[:2] == [LC, "print"]:
            return ok if self.loaded else S.Result(113, b"", b"", False, False)
        if argv[:2] == [LC, "bootstrap"]:
            self.loaded = True
            self._bootstrap_outcome(lambda: self.item)
            return ok
        if argv[0] == PY:
            assert argv[0] in self.allowed
            if any(k.startswith("DYLD_") for k in env or {}) and self.dyld_seen:
                return S.Result(0, b"", ("forge-node bootstrap: refused before start: closure_unverified %s "
                                         "(forbidden_variable)\n" % PH.DYLD_PROBE).encode(), False, False)
            if self.use_planted and self.planted:
                self._bootstrap_outcome(lambda: {"value": list(self.planted.values())[0], "trusted": SEC})
            else:
                self._bootstrap_outcome(lambda: self.item)
            return S.Result(None, b"", b"", True, False)          # the handed-off service runs until the bound
        raise AssertionError("unexpected command %r" % (argv,))

    def read_file(self, path, *, max_bytes, owner_uid):
        assert path == LAY.status_file and owner_uid == CFG["service"]["uid"]
        return None if self.status is None else json.dumps(self.status).encode()

    def read_protected(self, path, *, max_bytes):
        assert path == PLIST
        import plistlib
        return plistlib.dumps({"Label": SVC, "ProgramArguments": BOOT})

    def make_private_dir(self):
        d = "/private/var/root/wf-proof-test"
        self.dirs.add(d)
        return d

    def make_dir(self, path):
        self.dirs.add(path)

    def remove_tree(self, path):
        self.dirs = {d for d in self.dirs if not (d == path or d.startswith(path + "/"))}


def world(**kw):
    clock = Clock()
    host = FakeHost(clock, **kw)
    host.allow_interpreter(PY)
    proof = PH.KeychainProof(LAY, CFG, host, clock=clock, sleep=clock.sleep, scan_paths=[CLEAN])
    return proof, host


def argvs(host):
    return [c[0] for c in host.calls]


def no_value_anywhere(desc, host, *values):
    forms = []
    for v in values:
        forms += [n.decode() for _, n in P.needles(v)]
    hits = [i for i, (argv, env, _inp) in enumerate(host.calls)
            if any(f in " ".join(argv) or any(f in k or f in x for k, x in env.items()) for f in forms)]
    C.check(desc, hits, [])


ADD_NORMAL = [SEC, "add-generic-password", "-U", "-s", SVC, "-a", SLOT, "-T", SEC, "-w"]
FIND = [SEC, "find-generic-password", "-s", SVC, "-a", SLOT, KC]
DELETE = [SEC, "delete-generic-password", "-s", SVC, "-a", SLOT, KC]
KICK = [LC, "kickstart", "-k", "system/" + SVC]
RESTORE = [DELETE, ADD_NORMAL, FIND]

# ── a conforming host: every row passes ────────────────────────────────────────────────────────────────
proof, host = world()
rep = proof.run()
C.check("conforming host: every row passes", [(r["requirement"], r["result"]) for r in rep["rows"]],
        [("no_gui_tty_or_authorization", "pass"), ("unauthorized_caller_denied", "pass"), ("no_leak", "pass"),
         ("explicit_failure", "pass"), ("no_redirection", "pass")])
C.check("conforming host: overall pass, cleanup ok", (rep["result"], rep["cleanup"]), ("pass", {"ok": True, "failed": []}))
C.true("the report holds no value", proof.value not in json.dumps(rep) and proof.planted not in json.dumps(rep))
no_value_anywhere("no form of the value, the planted value or the 17 KiB value in any argv or env", host,
                  proof.value, proof.planted, proof.oversize[:64])
C.true("every value reached the executor on stdin only",
       any(inp and proof.value.encode() in inp for _a, _e, inp in host.calls)
       and any(inp and proof.planted.encode() in inp for _a, _e, inp in host.calls))
C.check("the proof item is absent at the end", host.item, None)
C.check("the planted keychain is gone and the temp dirs removed", (host.planted, host.dirs), ({}, set()))
C.true("the job is loaded again at the end", host.loaded)

calls = argvs(host)
C.check("the item is set first, through credential_set's stdin path", calls[:2], [ADD_NORMAL, FIND])
C.check("row 1 kickstarts the job", calls[2], KICK)
oversize_inputs = [inp for a, _e, inp in host.calls if a[:2] == [SEC, "add-generic-password"] and inp
                   and len(inp) > 2 * S.MAX_VALUE]
C.check("the 17 KiB value is fed twice on stdin (prompt and confirmation)",
        [len(i) for i in oversize_inputs], [2 * (PH.OVERSIZE + 1)])


def case_calls(case):
    p, h = world()
    p._set()
    h.calls.clear()
    out = p.run_case(case)
    return out, argvs(h), h


out, seq, h = case_calls("slot_missing")
C.check("slot_missing: remove, kickstart, then restore", seq, [DELETE, KICK] + RESTORE)
C.check("slot_missing: refused within the bound", (out["status"]["phase"], out["elapsed_s"] <= P.FAILURE_BOUND_S),
        ("refused", True))
C.check("slot_missing: the normal item is back", h.item["trusted"], SEC)
out, seq, h = case_calls("acl_excludes_security")
C.check("acl_excludes_security: remove, add trusting no application, kickstart, restore",
        seq, [DELETE, ADD_NORMAL[:8] + ["", "-w"], FIND, KICK] + RESTORE)
C.check("acl_excludes_security: refused; restored with the normal ACL", (out["status"]["phase"], h.item["trusted"]),
        ("refused", SEC))
out, seq, h = case_calls("value_over_16k")
C.check("value_over_16k: remove, add the oversized value, kickstart, restore", seq, [DELETE, ADD_NORMAL, FIND, KICK] + RESTORE)
C.check("value_over_16k: refused; the normal value is back",
        (out["status"]["code"], len(h.item["value"]) < S.MAX_VALUE), ("credential_unavailable", True))

p, h = world()
p._set()
h.calls.clear()
hostile = p.run_hostile()
seq = argvs(h)
C.check("hostile: bootout, confirm unloaded, DYLD run, planted keychain, hostile run, cleanup, re-bootstrap",
        [a[:2] for a in seq],
        [[LC, "bootout"], [LC, "print"], [PY, "-I"], [SEC, "-i"], [PY, "-I"], [SEC, "delete-keychain"],
         [LC, "bootstrap"], [LC, "print"]])
C.check("hostile: both direct runs use the installed job's exact ProgramArguments", [seq[2], seq[4]], [BOOT, BOOT])
envs = [e for _a, e, _i in h.calls]
C.check("hostile: the DYLD run carries the hostile HOME/TMPDIR/PATH and the probe variable",
        sorted(h.calls[2][1]), sorted(["HOME", "TMPDIR", "PATH", PH.DYLD_PROBE]))
C.check("hostile: the planted-keychain run has no DYLD variable", sorted(h.calls[4][1]), ["HOME", "PATH", "TMPDIR"])
C.true("hostile: every hostile dir is driver-made below one private temp dir",
       all(v.startswith("/private/var/root/wf-proof-test/") for v in h.calls[2][1].values() if v != "1"))
C.check("hostile: DYLD refused, System value delivered, restored",
        (hostile["dyld_refused"], P.status_digest(hostile["status"]) == P.sha256_hex(p.value), hostile["restored"]),
        (True, True, True))
C.check("hostile: planted keychain deleted, temp dirs removed", (h.planted, h.dirs), ({}, set()))

# the real executor wraps a fixed environment with /usr/bin/env -i (run_bounded stays the one spawn path)
seen = []
rex = PH.RealExecutor(run=lambda argv, **kw: seen.append((argv, kw)) or S.Result(0, b"", b"", False, False))
rex.run([SEC, "-i"], input=b"x", env={"HOME": "/h", "PATH": "/p"})
C.check("real executor: env goes through env -i, sorted, new session",
        (seen[0][0], seen[0][1]["new_session"]), ([ENV, "-i", "HOME=/h", "PATH=/p", SEC, "-i"], True))
C.raises_exc("real executor: an unlisted binary is refused", ValueError, lambda: rex.run(["/bin/sh", "-c", "true"]))
C.raises_exc("real executor: the interpreter is refused until allowed", ValueError, lambda: rex.run([PY]))
rex.allow_interpreter(PY)
rex.run([PY])
C.check("real executor: the allowed interpreter runs", seen[-1][0], [PY])
C.raises_exc("real executor: a malformed env entry is refused", ValueError,
             lambda: rex.run([SEC], env={"HOME": "/h\nX=1"}))

# the real status reader: no link, regular, one link, the service's uid, bounded
d = os.path.join(ROOT, "ipc")
os.mkdir(d, 0o700)
good = os.path.join(d, "status.json")
with open(good, "w") as f:
    f.write('{"phase": "ready"}')
C.check("status reader: a regular file of the owner is read",
        PH.RealExecutor.read_file(good, max_bytes=1024, owner_uid=os.geteuid()), b'{"phase": "ready"}')
C.check("status reader: another owner is refused", PH.RealExecutor.read_file(good, max_bytes=1024, owner_uid=os.geteuid() + 1), None)
C.check("status reader: oversized is refused", PH.RealExecutor.read_file(good, max_bytes=4, owner_uid=os.geteuid()), None)
os.symlink(good, os.path.join(d, "link.json"))
C.check("status reader: a symlink is not followed",
        PH.RealExecutor.read_file(os.path.join(d, "link.json"), max_bytes=1024, owner_uid=os.geteuid()), None)
os.link(good, os.path.join(d, "hard.json"))
C.check("status reader: a second hard link is refused", PH.RealExecutor.read_file(good, max_bytes=1024, owner_uid=os.geteuid()), None)
os.unlink(os.path.join(d, "hard.json"))
with open(good, "w") as f:
    f.write("not json")
p, h = world()
h.read_file = lambda *a, **k: b"not json"
C.check("status reader: not JSON is an empty status", p.read_status(), {})

# ── cleanup on exceptions ───────────────────────────────────────────────────────────────────────────────
p, h = world(raise_on=lambda argv, env: argv[:2] == [LC, "kickstart"] and h.item and h.item["trusted"] == "")
try:
    p.run()
    raised = False
except RuntimeError:
    raised = True
C.check("a failure inside a case propagates, and the proof item is removed anyway", (raised, h.item), (True, None))
C.check("the last keychain action is the removal", [a for a in argvs(h) if a[0] == SEC][-1], DELETE)

p, h = world(raise_on=lambda argv, env: argv[0] == PY and PH.DYLD_PROBE not in env)
p._set()
try:
    p.run_hostile()
    raised = False
except RuntimeError:
    raised = True
C.check("a failure in the hostile run: planted keychain deleted, temp dirs removed, job re-bootstrapped",
        (raised, h.planted, h.dirs, h.loaded, argvs(h)[-2][:2]), (True, {}, set(), True, [LC, "bootstrap"]))

p, h = world(raise_on=lambda argv, env: argv[:2] == [SEC, "-i"])
p._set()
try:
    p.run_hostile()
except RuntimeError:
    pass
C.check("a failure while planting: the (partial) planted keychain is still deleted",
        [a[:2] for a in argvs(h) if a[0] == SEC][-1], [SEC, "delete-keychain"])

p, h = world(raise_on=lambda argv, env: argv[:2] == [LC, "bootstrap"])
rep = p.run()
C.check("a failed re-bootstrap is reported by name and is not a pass",
        (rep["cleanup"], rep["result"]), ({"ok": False, "failed": ["rebootstrap"]}, "fail"))
C.check("... and the item is still removed", h.item, None)

# ── the row outcomes the driver must surface ────────────────────────────────────────────────────────────
p, h = world(deny=False)
rep = p.run()
C.check("row 2 failing (a caller reads the value): fail and the stop decision",
        (rep["rows"][1]["result"], rep["result"], rep["next"]),
        ("fail", "fail", "stop the macOS reference mechanism; brief the root-only file keychain alternative"))
C.true("... the report still holds no value", p.value not in json.dumps(rep))
p, h = world(dyld_seen=False)
C.check("dyld pruning the probe variable fails row 5 (reported, not worked around)", p.run()["rows"][4]["result"], "fail")
p, h = world(use_planted=True)
rep = p.run()
C.check("the planted value delivered fails row 5", (rep["rows"][4]["result"], rep["rows"][4]["evidence"]["planted_value_used"]),
        ("fail", True))
p, h = world(refuse_acl=False)
rep = p.run()
C.check("an ACL case that does not refuse fails row 4",
        [(c["case"], c["ok"]) for c in rep["rows"][3]["evidence"]["cases"]],
        [("slot_missing", True), ("acl_excludes_security", False), ("value_over_16k", True)])
p, h = world()
h.status = {"phase": "refused", "code": "credential_unavailable", "pid": 7, "since": "x"}
h.run = (lambda orig: lambda argv, **kw: S.Result(0, b"", b"", False, False) if argv[:2] == [LC, "kickstart"]
         else orig(argv, **kw))(h.run)
p._set()
C.check("a stale refused status (no fresh record after the kickstart) is not counted", p.run_case("slot_missing")["status"], {})

p, h = world()
paths = p.leak_paths()
C.check("leak paths: the node's paths, /private/tmp and each identity's own /private/var/folders",
        paths, [LAY.logs_dir, LAY.ipc_dir, LAY.state_dir, LAY.bootstrap_log_dir, LAY.release_dir(T.RELEASE_ID),
                "/private/tmp", "/private/var/folders/zz/root", "/private/var/folders/zz/wellforge",
                "/private/var/folders/zz/operator"])
h.run = lambda argv, **kw: S.Result(0, b"/etc/\n", b"", False, False)
C.check("leak paths: an unexpected temp dir becomes an unscannable path (fails the row), never a glob",
        p._user_folder("operator"), "/private/var/folders/unresolved-operator")

# ── refusals ─────────────────────────────────────────────────────────────────────────────────────────
C.raises("a non-root caller is refused", "identity_conflict",
         lambda: PH.check_preconditions(LAY, CFG, "operator", geteuid=lambda: 501))
C.raises("an undeclared proof slot is refused", "slot_refused",
         lambda: PH.check_preconditions(LAY, T.sample_config(), "operator", geteuid=lambda: 0))
e = None
try:
    PH.check_preconditions(LAY, T.sample_config(), "operator", geteuid=lambda: 0)
except Exception as x:  # noqa: BLE001
    e = x
C.check("... with reason proof_slot_not_declared", getattr(e, "detail", {}).get("reason"), "proof_slot_not_declared")
C.raises("another operator is refused", "identity_conflict",
         lambda: PH.check_preconditions(LAY, CFG, "mallory", geteuid=lambda: 0))
C.raises("Linux is refused", "unsupported_platform",
         lambda: PH.check_preconditions(Layout("linux"), CFG, "operator", geteuid=lambda: 0))
C.raises("no installation is refused", "config_invalid",
         lambda: PH.check_preconditions(LAY, None, "operator", geteuid=lambda: 0))

printed = []


def cli_run(host):
    return PH.cli_keychain(LAY, "operator", out=printed.append, executor=host, geteuid=lambda: 0, load=lambda _p: CFG,
                           proof_kw={"scan_paths": [CLEAN], "clock": host.clock, "sleep": host.clock.sleep})


rc = cli_run(world()[1])
C.check("cli_keychain on a conforming (fake) host: exit 0 and the report printed", (rc, printed[0]["result"]), (0, "pass"))
C.check("cli_keychain when row 2 fails: exit 1", cli_run(world(deny=False)[1]), 1)
C.raises("cli_keychain on an undeclared slot is refused before anything runs", "slot_refused",
         lambda: PH.cli_keychain(LAY, "operator", out=printed.append, executor=world()[1], geteuid=lambda: 0,
                                 load=lambda _p: T.sample_config()))

if os.geteuid() != 0:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli.dispatch(["proof", "keychain", "--operator", "operator"], package_dir=SCRIPTS,
                          layout=Layout("darwin", root=ROOT))
    C.check("forge-node proof keychain as non-root: refused (identity_conflict), exit 1",
            (rc, json.loads(out.getvalue())["error"]["code"]), (1, "identity_conflict"))
out, err = io.StringIO(), io.StringIO()
with redirect_stdout(out), redirect_stderr(err):
    rc = cli.dispatch(["proof", "keychain"], package_dir=SCRIPTS, layout=Layout("darwin", root=ROOT))
C.check("forge-node proof keychain without --operator is usage (2)", rc, 2)

T.cleanup(ROOT)
C.done()
