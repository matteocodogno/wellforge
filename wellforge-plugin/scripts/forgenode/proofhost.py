"""The real-host driver of the D2 Keychain proof (WF-008B specs/20261211-autonomous-deployment/plan.md §5.2, §5.3, §5.5,
§11 outcome 1; docs/NODE-PROVISIONING.md §4.3, §8).

`proof.keychain_report` holds the row logic. This module supplies its host callbacks for `forge-node proof keychain`,
which runs ONLY in the authorized provisioning window (root, macOS, an installation whose `deployment.json` declares the
synthetic slot `WELLFORGE_PROOF_TOKEN`). It touches only the WellForge proof item, the `dev.wellforge.node` job and its
own 0700 temporary directories, never another keychain item and never a lock state.

Every host action goes through ONE executor object: `RealExecutor` in production, a recording fake in the suite. It runs
only fixed absolute binaries through `secrets.run_bounded` (`env={}`, new session, bounded time and output); a fixed
environment is set with `/usr/bin/env -i K=V ...` in argv, so `run_bounded` stays the one spawn path. A value is held in
memory only and reaches `security` on stdin (the `credential_set` prompt path, or `security -i` for the planted
keychain), never argv or an environment.

Steps marked UNVERIFIED (window) depend on host behaviour that only the window can show; each is recorded in evidence.md.
"""
from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import stat
import tempfile
import time

from . import config as CF
from . import proof as P
from . import secrets as S
from .errors import NodeError
from .layout import KEYCHAIN_SERVICE, SECURITY_BIN, SERVICE_LABEL, SYSTEM_KEYCHAIN

ENV_BIN = "/usr/bin/env"
GETCONF = "/usr/bin/getconf"
MAX_STATUS = 64 * 1024                     # service.MAX_STATUS (not imported: service.py pulls in the runtime)
MAX_PLIST = 64 * 1024
OVERSIZE = 17 * 1024                       # row 4 `value_over_16k`: past secrets.MAX_VALUE (16 KiB)
CMD_TIMEOUT = 10.0
HOSTILE_RUN_S = 30.0                       # a direct bootstrap that hands off runs the service until this bound
RESTORE_BOUND_S = P.READY_BOUND_S
POLL_S = 0.5
DYLD_PROBE = "DYLD_WELLFORGE_PROOF"        # a DYLD_ name dyld does not interpret: only our first stage reacts to it
_FOLDERS = re.compile(r"^/private/var/folders/[^/\s]+/[^/\s]+$")
_SAFE_PATH = re.compile(r"^/[A-Za-z0-9._/-]+$")    # paths written into `security -i` command lines (no quoting needed)


# ── the executor ─────────────────────────────────────────────────────────────────────────────────────
class RealExecutor:
    """The real host. `run` refuses any binary outside a fixed set; the filesystem helpers never follow a final link."""

    def __init__(self, *, run=S.run_bounded):
        self._run = run
        self.binaries = frozenset((SECURITY_BIN, P.LAUNCHCTL, P.PS, P.SUDO, ENV_BIN, GETCONF))

    def allow_interpreter(self, path):
        """Add the installed interpreter, once `KeychainProof.bootstrap_argv` has checked it against the layout."""
        self.binaries = self.binaries | {path}

    def run(self, argv, *, input=None, timeout=CMD_TIMEOUT, max_out=65536, env=None):
        argv = list(argv)
        if not argv or argv[0] not in self.binaries:
            raise ValueError("the proof executor runs only its fixed binaries")
        if env:
            for k, v in env.items():
                if not re.match(r"^[A-Z_][A-Z0-9_]*$", k) or "\0" in v or "\n" in v:
                    raise ValueError("a fixed environment entry is malformed")
            argv = [ENV_BIN, "-i"] + ["%s=%s" % (k, env[k]) for k in sorted(env)] + argv
        return self._run(argv, input=input, timeout=timeout, max_out=max_out, new_session=True)

    @staticmethod
    def read_file(path, *, max_bytes, owner_uid):
        """Bytes of a regular, single-link file owned by `owner_uid`, at most `max_bytes`; None otherwise. The driver runs
        as root and the status file lives in a service-owned directory: the leaf is opened without following a link."""
        parent, name = os.path.split(path)
        try:
            dfd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return None
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
        except OSError:
            os.close(dfd)
            return None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != owner_uid or st.st_size > max_bytes:
                return None
            data = os.read(fd, max_bytes + 1)
            return data if len(data) <= max_bytes else None
        except OSError:
            return None
        finally:
            os.close(fd)
            os.close(dfd)

    @staticmethod
    def read_protected(path, *, max_bytes):
        return CF.read_protected(path, owners=(0,), max_bytes=max_bytes)

    @staticmethod
    def make_private_dir():
        d = os.path.realpath(tempfile.mkdtemp(prefix="wf-proof-"))
        os.chmod(d, 0o700)
        return d

    @staticmethod
    def make_dir(path):
        os.mkdir(path, 0o700)
        os.chmod(path, 0o700)

    @staticmethod
    def remove_tree(path):
        shutil.rmtree(path, ignore_errors=True)


# ── preconditions (the CLI's refusals) ───────────────────────────────────────────────────────────────
def check_preconditions(layout, cfg, operator, *, geteuid=os.geteuid):
    """Root, macOS, the proof slot declared (so no real credential can be touched), the named operator configured."""
    if geteuid() != 0:
        raise NodeError("identity_conflict", "the D2 proof runs as root", "run it with sudo in the authorized window",
                        {"reason": "not_root"})
    if layout.platform != "darwin":
        raise NodeError("unsupported_platform", "the Keychain proof is macOS only", "run it on the macOS node")
    if cfg is None:
        raise NodeError("config_invalid", "no deployment configuration at %s" % layout.node_config,
                        "install the node with --slot %s:proof:d2" % P.PROOF_SLOT)
    if P.PROOF_SLOT not in CF.slot_names(cfg):
        raise NodeError("slot_refused", "the deployment does not declare the proof slot %s" % P.PROOF_SLOT,
                        "install the window's node with --slot %s:proof:d2" % P.PROOF_SLOT,
                        {"slot": P.PROOF_SLOT, "reason": "proof_slot_not_declared"})
    if operator != cfg["operator"]["user"]:
        raise NodeError("identity_conflict", "operator %s is not the configured operator" % operator,
                        "pass the operator named in deployment.json", {"reason": "operator_mismatch"})


# ── the driver ───────────────────────────────────────────────────────────────────────────────────────
class KeychainProof:
    """One proof run. `run()` returns the report; the proof item is removed in a `finally`, whatever happened."""

    def __init__(self, layout, cfg, executor, *, clock=time.monotonic, sleep=time.sleep, value=None, planted=None,
                 scan_paths=None):
        self.lay, self.cfg, self.ex = layout, cfg, executor
        self.scan_paths = scan_paths            # a test seam: the suite cannot walk this host's /private/tmp
        self.clock, self.sleep = clock, sleep
        self.value = value or P.synthetic_value()
        self.planted = planted or P.synthetic_value()
        self.oversize = (P.synthetic_value() + "0" * OVERSIZE)[:OVERSIZE]
        self.cleanup_failed = []

    # the runner `proof` and `secrets` expect, over the one executor
    def runner(self, argv, *, input=None, timeout=CMD_TIMEOUT, max_out=65536, new_session=True, env=None):
        return self.ex.run(argv, input=input, timeout=timeout, max_out=max_out, env=env)

    # ── the item ──
    def _set(self):
        S.credential_set(self.lay, self.cfg, P.PROOF_SLOT, runner=self.runner, read_value=lambda _n: self.value)

    def _remove(self):
        S.credential_remove(self.lay, self.cfg, P.PROOF_SLOT, runner=self.runner)

    def _raw_add(self, value, trusted):
        """The `credential_set` stdin path without its value checks (row 4 needs an ACL trusting no application, and an
        oversized value). UNVERIFIED (window): that `security`'s no-TTY prompt accepts `-T ""` and reads 17 KiB
        unchanged; a truncated value would make the `value_over_16k` case fail, not pass."""
        r = S.add_keychain_item(P.PROOF_SLOT, value, trusted=trusted, runner=self.runner, timeout=CMD_TIMEOUT)
        return r.returncode == 0 and S.keychain_present(P.PROOF_SLOT, self.runner)

    # ── the status file ──
    def read_status(self):
        """The service's status record, or {} (absent, not ours, oversized, a link or not JSON)."""
        raw = self.ex.read_file(self.lay.status_file, max_bytes=MAX_STATUS, owner_uid=self.cfg["service"]["uid"])
        if raw is None:
            return {}
        try:
            rec = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {}
        return rec if isinstance(rec, dict) else {}

    @staticmethod
    def _mark(st):
        return (st.get("pid"), st.get("since"))

    def _await(self, start, bound, done, prev):
        """Poll until a record written AFTER `prev` satisfies `done`, or the bound passes; the last fresh record or {}."""
        last = {}
        while True:
            st = self.read_status()
            if st and self._mark(st) != self._mark(prev):
                last = st
                if done(st):
                    return st
            if self.clock() - start > bound:
                return last
            self.sleep(POLL_S)

    def _kickstart_and_wait(self, done, bound):
        prev = self.read_status()
        start = self.clock()
        r = self.runner(P.kickstart_argv(), timeout=CMD_TIMEOUT)
        st = self._await(start, bound, done, prev) if r.returncode == 0 else {}
        return st, self.clock() - start

    # ── row 4 ──
    def run_case(self, case):
        """Set the case up, kickstart, wait for `phase: refused` (within the row's bound); then restore the normal item."""
        if case not in P.FAILURE_CASES:
            raise ValueError("unknown failure case")
        try:
            self._remove()
            ok = True
            if case == "acl_excludes_security":
                ok = self._raw_add(self.value, "")
            elif case == "value_over_16k":
                ok = self._raw_add(self.oversize, SECURITY_BIN)
            if not ok:
                return {"status": {}, "elapsed_s": P.FAILURE_BOUND_S + 1}
            st, elapsed = self._kickstart_and_wait(lambda s: s.get("phase") == "refused", P.FAILURE_BOUND_S)
            return {"status": st, "elapsed_s": round(elapsed, 2)}
        finally:
            self._remove()
            self._set()

    # ── row 5 ──
    def bootstrap_argv(self):
        """The installed job's ProgramArguments, read from the root-owned plist and checked against the layout."""
        plist = self.lay.service_definitions["node_plist"]
        try:
            args = plistlib.loads(self.ex.read_protected(plist, max_bytes=MAX_PLIST)).get("ProgramArguments")
        except (ValueError, AttributeError, plistlib.InvalidFileException):
            args = None
        prefix = self.lay.install_root + "/python/"
        if not (isinstance(args, list) and len(args) == 8 and all(isinstance(a, str) for a in args)
                and args[0].startswith(prefix) and args[1:4] == ["-I", "-S", "-B"]
                and args[4] == self.lay.entry_script(self.cfg["release_id"])
                and args[5:] == ["bootstrap", "--config", self.lay.node_config]):
            raise NodeError("service_definition_mismatch", "the installed %s does not run the bootstrap" % plist,
                            "run forge-node verify", {"path": plist})
        return args

    def run_hostile(self):
        """(a) boot the job out, so there is never a second service; (b) the bootstrap run directly as root with a hostile
        HOME/TMPDIR/PATH and a DYLD_* variable must be refused by the first stage; (c) without it, with a planted user
        keychain in the hostile HOME, the status must carry the System value's digest or a refusal; (d) always: delete
        the planted keychain, remove the temp dirs, re-bootstrap the plist.

        UNVERIFIED (window): `bootout` returns only once the job has exited (checked with `launchctl print`); dyld passes
        an unknown DYLD_* name through to a non-platform interpreter (a hardened-runtime interpreter would have it pruned,
        and `dyld_refused` is then false: the row fails and is reported, not worked around); `security create-keychain`
        under `env -i HOME=<temp>` keeps the keychain out of root's search list (it is deleted in `finally` either way)."""
        plist = self.lay.service_definitions["node_plist"]
        argv = self.bootstrap_argv()
        out = {"dyld_refused": False, "status": {}}
        base = kc = None
        try:
            r = self.runner([P.LAUNCHCTL, "bootout", "system/" + SERVICE_LABEL], timeout=CMD_TIMEOUT)
            gone = self.runner([P.LAUNCHCTL, "print", "system/" + SERVICE_LABEL], timeout=CMD_TIMEOUT, max_out=1 << 20)
            if r.returncode != 0 or gone.returncode == 0:
                out["aborted"] = "job_still_loaded"
                return out
            base = self.ex.make_private_dir()
            home, tmp, path = base + "/home", base + "/tmp", base + "/bin"
            for d in (home, tmp, path, home + "/Library", home + "/Library/Keychains"):
                self.ex.make_dir(d)
            hostile = {"HOME": home, "TMPDIR": tmp, "PATH": path}

            r = self.runner(argv, timeout=HOSTILE_RUN_S, env=dict(hostile, **{DYLD_PROBE: "1"}))
            out["dyld_refused"] = (r.returncode == 0 and b"closure_unverified" in r.stderr
                                   and b"forbidden_variable" in r.stderr and DYLD_PROBE.encode() in r.stderr)

            kc = home + "/Library/Keychains/wf-planted.keychain-db"
            if not _SAFE_PATH.match(kc):
                raise NodeError("install_unsafe", "the planted keychain path needs quoting", "use a plain temp dir")
            script = ("create-keychain -p %s %s\nadd-generic-password -A -s %s -a %s -w %s %s\n"
                      % (os.urandom(16).hex(), kc, KEYCHAIN_SERVICE, P.PROOF_SLOT, self.planted, kc)).encode("utf-8")
            r = self.runner([SECURITY_BIN, "-i"], input=script, timeout=CMD_TIMEOUT, env={"HOME": home})
            if r.returncode != 0:
                out["aborted"] = "planted_keychain"
                return out

            prev = self.read_status()
            r = self.runner(argv, timeout=HOSTILE_RUN_S, env=hostile)
            st = self.read_status()
            if st and self._mark(st) != self._mark(prev):
                out["status"] = st
            elif r.returncode == 0 and b"refused" in r.stderr:      # refused before any status write: still a refusal
                out["status"] = {"phase": "refused", "code": "first_stage_or_precheck"}
            return out
        finally:
            if kc is not None:
                self._cleanup("planted_keychain", lambda: self._ok(self.runner(
                    [SECURITY_BIN, "delete-keychain", kc], timeout=CMD_TIMEOUT, env={"HOME": base + "/home"})))
            if base is not None:
                self._cleanup("temp_dirs", lambda: self.ex.remove_tree(base))
            self._cleanup("rebootstrap", lambda: self._rebootstrap(plist))
            st = self._await(self.clock(), RESTORE_BOUND_S,
                             lambda s: P.status_digest(s) == P.sha256_hex(self.value), {})
            out["restored"] = P.status_digest(st) == P.sha256_hex(self.value)

    def _rebootstrap(self, plist):
        """Load the job from its plist; success is the job being loaded afterwards (after an aborted bootout it never
        left, and `bootstrap` then fails while nothing is wrong)."""
        self.runner([P.LAUNCHCTL, "bootstrap", "system", plist], timeout=CMD_TIMEOUT)
        self._ok(self.runner([P.LAUNCHCTL, "print", "system/" + SERVICE_LABEL], timeout=CMD_TIMEOUT, max_out=1 << 20))

    @staticmethod
    def _ok(r):
        if r.returncode != 0:
            raise RuntimeError("exit %s" % r.returncode)

    def _cleanup(self, step, fn):
        try:
            fn()
        except Exception:  # noqa: BLE001 - every cleanup step runs; a failure is reported by name
            self.cleanup_failed.append(step)

    # ── row 3 ──
    def _user_folder(self, user):
        """`/private/var/folders/xx/yyyy` of `user` (its DARWIN_USER_TEMP_DIR's parent), or a path that does not exist,
        which `leak_scan` reports as `unscanned` (a scan that could not look is not a pass). UNVERIFIED (window):
        `getconf` creates the folder for `_wellforge` if it never had one."""
        argv = [GETCONF, "DARWIN_USER_TEMP_DIR"]
        if user != "root":
            argv = [P.SUDO, "-n", "-u", user] + argv
        r = self.runner(argv, timeout=CMD_TIMEOUT, max_out=4096)
        got = r.stdout.decode("utf-8", "replace").strip().rstrip("/") if r.returncode == 0 else ""
        if got.startswith("/var/"):
            got = "/private" + got
        folder = os.path.dirname(got)
        return folder if _FOLDERS.match(folder) else "/private/var/folders/unresolved-" + user

    def leak_paths(self):
        lay = self.lay
        paths = [lay.logs_dir, lay.ipc_dir, lay.state_dir, lay.bootstrap_log_dir,
                 lay.release_dir(self.cfg["release_id"]), "/private/tmp"]
        for user in ("root", self.cfg["service"]["user"], self.cfg["operator"]["user"]):
            paths.append(self._user_folder(user))
        return paths

    # ── the whole proof ──
    def run(self):
        try:
            self._set()
            report = P.keychain_report(
                value=self.value, planted_value=self.planted, runner=self.runner, read_status=self.read_status,
                run_case=self.run_case, run_hostile=self.run_hostile, service_user=self.cfg["service"]["user"],
                operator=self.cfg["operator"]["user"], operator_uid=self.cfg["operator"]["uid"],
                leak_paths=self.leak_paths() if self.scan_paths is None else list(self.scan_paths), clock=self.clock, sleep=self.sleep)
        finally:
            self._cleanup("proof_item", self._remove)
        report["cleanup"] = {"ok": not self.cleanup_failed, "failed": list(self.cleanup_failed)}
        if self.cleanup_failed and report["result"] == "pass":     # a proof that leaves the host changed is not a pass
            report["result"] = "fail"
            report["next"] = "restore the failed cleanup step(s) by hand (NODE-PROVISIONING.md §7), record it in evidence.md"
        return report


def _load_installed(path):
    return CF.load(path) if os.path.lexists(path) else None


def cli_keychain(layout, operator, *, out, executor=None, geteuid=os.geteuid, load=_load_installed, proof_kw=None):
    """`forge-node proof keychain --operator NAME`: 0 when every row passes and every cleanup step succeeded, else 1."""
    if geteuid() != 0:                      # before any file is read
        check_preconditions(layout, None, operator, geteuid=geteuid)
    cfg = load(layout.node_config)
    check_preconditions(layout, cfg, operator, geteuid=geteuid)
    executor = executor or RealExecutor()
    proof = KeychainProof(layout, cfg, executor, **(proof_kw or {}))
    executor.allow_interpreter(proof.bootstrap_argv()[0])
    report = proof.run()
    out(report)
    return 0 if report["result"] == "pass" else 1
