"""`forge-node doctor`: deployment readiness (plan §8; §6 status file; §11 boot recovery; AC-6, AC-10, AC-12).

**Read-only, any user.** Nothing is created, written, loaded or started. The only processes are fixed absolute read-only
queries (`_ALLOWED`) through the injected `runner(argv) -> (rc, stdout, stderr)`; everything else is a file read. It never
raises: every problem is a check.

Each check has an `outcome`: `ok`, `fail` (with the closed `NodeError` code where one applies, and an operator `action`)
or `unverifiable` (never ok: this caller cannot read it, and `run_as` names who can). `ok` is true only when every check
is ok. The release hashes, the layout chain, the native closure, the inventory, the definitions' byte equality and the
Lima config are T3's `install.verify` (plan §4), injected as `verify_fn`: doctor does not restate them.

Checks: `config`, `install`, the service manager's view of each definition, on macOS `lima_identity` (the running Lima
job's kernel credential, A18), `identities`, `ipc`, `status`, `credentials`, `boot_recovery`, `egress` (WF-008C I3),
`execution_profile` and one `capability:<name>` per piece of the scheduler's production wiring (WF-008C G-A,
forgenode.wiring: adapters, worker and history-verifier images, runtime, controlled network, harness image, container,
credentials, authorizations; root only, else unverifiable). The execution profile is also a top-level field, and a
synthetic acceptance node is announced first in the rendered report. Always reported: `cloud_connected: unavailable (WF-008C)` (AC-10) and the same-uid
runtime residual (D1). Credential VALUES are never read here; names from the status file are echoed only when they are
well-formed names, so a value written there by mistake is never repeated.
"""
from __future__ import annotations

import calendar
import errno
import json
import os
import re
import stat
import subprocess
import time

from . import config as config_mod
from . import imagestore as IS
from .errors import CODES, NodeError
from .layout import CLOUD_CONNECTED, LIMA_LABEL, SERVICE_LABEL, STATUS_SCHEMA

LAUNCHCTL = "/bin/launchctl"
FDESETUP = "/usr/bin/fdesetup"
SYSTEMCTL = "/usr/bin/systemctl"
# argv[0] -> allowed verbs. Anything else is a programming error, refused before the runner sees it.
_ALLOWED = {LAUNCHCTL: ("print", "print-disabled"), FDESETUP: ("status",), SYSTEMCTL: ("show",)}
UNIT_PROPS = "LoadState,ActiveState,SubState,Result,ExecMainStatus,MainPID"
NODE_UNIT = "wellforge-node.service"
RUN_TIMEOUT_S = 10

PHASES = ("starting", "waiting_runtime", "ready", "refused", "runtime_unavailable", "scheduler_unavailable", "stopping")
_LIVE = ("starting", "waiting_runtime", "ready")     # phases that claim a running process: stale if it is gone
MAX_STATUS = 64 * 1024
STALE_MARGIN_S = 60
SYSTEMD_CREDENTIAL_EXIT = 243                       # systemd could not load a credential, before our code ran (B5)
_ADMIN_GROUPS = {"darwin": ("admin",), "linux": ("sudo", "wheel", "admin")}
_SHELLS = {"darwin": ("/usr/bin/false",), "linux": ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false", "/usr/bin/false")}
_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_WORD = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

ACTIONS = {
    "credential_unavailable": "run as root: forge-node credential set <NAME>, then forge-node restart",
    "slot_refused": "declare an organizational credential such as ANTHROPIC_API_KEY, then re-run forge-node install",
    "runtime_unavailable": "check the runtime (macOS: dev.wellforge.lima and <data>/logs; Linux: the lingering user unit)",
    "profile_mismatch": "re-run forge-node install from a verified bundle (the node must be autonomous_isolated)",
    "config_invalid": "re-run forge-node install from a verified bundle",
    "install_unsafe": "run as root: forge-node verify, then reinstall from a verified bundle",
    "closure_unverified": "run as root: forge-node verify, then reinstall from a verified bundle",
    "identity_conflict": "run as root: forge-node install (identities are never fixed silently)",
    "identity_unverifiable": "run as root: forge-node verify",
    "service_definition_mismatch": "run as root: forge-node install (writes and loads the definitions)",
    "image_store_unsupported": IS.ACTION_UNSUPPORTED,
    "image_store_migration_required": IS.ACTION_MIGRATION,
    "egress_guard_unverified": "run as root: systemctl restart wellforge-egress-guard.service, then forge-node doctor",
    "egress_guard_failed_closed": "the guard failed closed and stays so (WF-008C §7.60): find the cause in the guard's journal, "
                                  "then run as root: forge-node egress-guard recover, then forge-node doctor",
}


def _action(code):
    return ACTIONS.get(code, "run as root: forge-node verify")


def _c(name, outcome, detail, code=None, action=None, run_as=None):
    c = {"name": name, "outcome": outcome, "detail": detail}
    if code:
        c["code"] = code
    if action:
        c["action"] = action
    if run_as:
        c["run_as"] = run_as
    return c


def _ok(name, detail):
    return _c(name, "ok", detail)


def _fail(name, detail, code=None, action=None):
    return _c(name, "fail", detail, code, action or (_action(code) if code else None))


def _unverifiable(name, detail, run_as, action=None):
    return _c(name, "unverifiable", detail, action=action, run_as=run_as)


def default_runner(argv):
    """Run a fixed read-only query: empty environment, no stdin, bounded."""
    p = subprocess.run(argv, env={}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=RUN_TIMEOUT_S, close_fds=True)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


class Forbidden(Exception):
    """A query outside `_ALLOWED`: a defect in doctor, so it propagates instead of becoming a check."""


class _Query:
    def __init__(self, runner):
        self.runner = runner or default_runner
        self.argvs = []

    def __call__(self, *argv):
        argv = list(argv)
        if argv[0] not in _ALLOWED or len(argv) < 2 or argv[1] not in _ALLOWED[argv[0]]:
            raise Forbidden("doctor may not run %r" % (argv,))         # programming error, not a check outcome
        self.argvs.append(argv)
        return self.runner(argv)


class _Accounts:
    """The account database (pwd/grp). Tests inject an object with the same three methods."""

    @staticmethod
    def getpwnam(name):
        import pwd
        return pwd.getpwnam(name)

    @staticmethod
    def getgrnam(name):
        import grp
        return grp.getgrnam(name)

    @staticmethod
    def getgrall():
        import grp
        return grp.getgrall()


def _guard(name, fn):
    try:
        return fn()
    except NodeError as e:
        return _fail(name, e.message, e.code, e.action or _action(e.code))
    except Forbidden:
        raise
    except Exception as e:  # noqa: BLE001 - doctor never raises: an unexpected error is a failed check
        return _fail(name, "%s: %s" % (type(e).__name__, e))


# ── service manager ──────────────────────────────────────────────────────────────────────────────────
def parse_launchctl(out):
    """{state, pid, last_exit} from `launchctl print system/<label>` (top-level, one-tab keys only)."""
    r = {}
    for line in out.splitlines():
        m = re.match(r"^\t(state|pid|last exit code) = (.*)$", line)
        if m and m.group(1) not in r:
            r[m.group(1)] = m.group(2).strip()
    pid = r.get("pid")
    last = r.get("last exit code", "")
    return {"state": r.get("state"), "pid": int(pid) if pid and pid.isdigit() else None,
            "last_exit": int(last) if re.match(r"^-?\d+$", last) else None}


def parse_systemctl(out):
    r = {}
    for line in out.splitlines():
        k, sep, v = line.partition("=")
        if sep:
            r[k.strip()] = v.strip()
    return r


def _launchd_check(q, label, is_runtime):
    name = "service:" + label
    try:
        rc, out, err = q(LAUNCHCTL, "print", "system/" + label)
    except Forbidden:
        raise
    except Exception as e:  # noqa: BLE001
        return _unverifiable(name, "launchctl unavailable: %s" % type(e).__name__, "root"), None
    if rc != 0:
        return _fail(name, "not loaded in the system domain", "service_definition_mismatch"), None
    info = parse_launchctl(out)
    if info["state"] == "running":
        return _ok(name, "loaded, running (pid %s)" % info["pid"]), info
    detail = "loaded, not running (state %s, last exit code %s)" % (info["state"], info["last_exit"])
    return _fail(name, detail, "runtime_unavailable" if is_runtime else None,
                 None if is_runtime else "see the status check; the bootstrap log is root-only"), info


def _systemd_check(q, unit, cfg, linger):
    name = "service:" + unit
    try:
        rc, out, err = q(SYSTEMCTL, "show", unit, "-p", UNIT_PROPS)
    except Forbidden:
        raise
    except Exception as e:  # noqa: BLE001
        return _unverifiable(name, "systemctl unavailable: %s" % type(e).__name__, "root"), None
    if rc != 0:
        return _unverifiable(name, "systemctl show failed (rc %d)" % rc, "root"), None
    p = parse_systemctl(out)
    info = {"state": p.get("ActiveState"), "pid": int(p["MainPID"]) if p.get("MainPID", "").isdigit() and p["MainPID"] != "0" else None}
    if p.get("LoadState") not in (None, "loaded"):
        return _fail(name, "not loaded (LoadState %s)" % p.get("LoadState"), "service_definition_mismatch"), info
    if p.get("ExecMainStatus") == str(SYSTEMD_CREDENTIAL_EXIT):
        slots = ", ".join(config_mod.slot_names(cfg)) if cfg else "<NAME>"
        return _fail(name, "systemd could not load a credential (exit 243, result %s)" % p.get("Result"),
                     "credential_unavailable",
                     "run as root: forge-node credential set <NAME> for each declared slot (%s), then forge-node restart" % slots), info
    if p.get("ActiveState") == "active":
        return _ok(name, "active (%s)" % p.get("SubState")), info
    detail = "%s/%s (result %s, exit status %s)" % (p.get("ActiveState"), p.get("SubState"), p.get("Result"),
                                                   p.get("ExecMainStatus"))
    if linger:
        return _fail(name, detail + ": the service user's manager is not running", "runtime_unavailable",
                     "run as root: loginctl enable-linger <service user>, then forge-node doctor"), info
    return _fail(name, detail, None, "see the status check and `journalctl -u %s`" % unit), info


# ── identities ───────────────────────────────────────────────────────────────────────────────────────
def _identities(layout, cfg, acc, notes):
    problems = []
    svc, ops, op = cfg["service"], cfg["ops"], cfg["operator"]
    try:
        pw = acc.getpwnam(svc["user"])
    except KeyError:
        return _fail("identities", "service user %s does not exist" % svc["user"], "identity_conflict")
    if (pw.pw_uid, pw.pw_gid) != (svc["uid"], svc["gid"]):
        problems.append("service ids %d:%d differ from the configuration's %d:%d" % (pw.pw_uid, pw.pw_gid, svc["uid"], svc["gid"]))
    if pw.pw_shell not in _SHELLS[layout.platform]:
        problems.append("service shell %s is a login shell" % pw.pw_shell)
    groups = list(acc.getgrall())
    supp = sorted(g.gr_name for g in groups if svc["user"] in g.gr_mem)
    if any(g in _ADMIN_GROUPS[layout.platform] for g in supp):
        problems.append("the service identity is an administrator")
    if supp:
        problems.append("the service identity has supplementary groups %s" % supp)
    try:
        og = acc.getgrnam(ops["group"])
    except KeyError:
        og = None
        problems.append("ops group %s does not exist" % ops["group"])
    if og is not None:
        if og.gr_gid != ops["gid"]:
            problems.append("ops gid %d differs from the configuration's %d" % (og.gr_gid, ops["gid"]))
        try:
            opw = acc.getpwnam(op["user"])
        except KeyError:
            opw = None
            problems.append("operator %s does not exist" % op["user"])
        if opw is not None and op["user"] not in og.gr_mem and opw.pw_gid != og.gr_gid:
            problems.append("operator %s is not in %s" % (op["user"], ops["group"]))
    admin = sorted(g.gr_name for g in groups if g.gr_name in _ADMIN_GROUPS[layout.platform] and op["user"] in g.gr_mem)
    notes.append("operator %s is %s" % (op["user"], "an administrator (%s)" % ", ".join(admin) if admin else "not an administrator"))
    if problems:
        return _fail("identities", "; ".join(problems), "identity_conflict")
    return _ok("identities", "service %s (%d:%d, non-admin, no supplementary group); operator %s in %s"
               % (svc["user"], svc["uid"], svc["gid"], op["user"], ops["group"]))


# ── IPC directory and status file ────────────────────────────────────────────────────────────────────
def _who_reads(layout, cfg):
    return "root or a member of %s" % (cfg["ops"]["group"] if cfg else layout.ops_group)


def _ipc(layout, cfg, ids):
    path = layout.ipc_dir
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return _fail("ipc", "%s is missing" % path, "install_unsafe",
                     "run as root: forge-node install" if layout.platform == "darwin" else "run as root: systemd-tmpfiles --create")
    except PermissionError:
        return _unverifiable("ipc", "cannot stat %s" % path, _who_reads(layout, cfg))
    want_mode = 0o750 if layout.platform == "darwin" else 0o2750
    uid, gid = ids["owner"]["service"], ids["group"]["ops"]
    if not stat.S_ISDIR(st.st_mode):
        return _fail("ipc", "%s is not a directory" % path, "install_unsafe")
    got = (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode))
    if got != (uid, gid, want_mode):
        return _fail("ipc", "%s is %d:%d %o, want %d:%d %o" % ((path,) + got + (uid, gid, want_mode)), "install_unsafe")
    return _ok("ipc", "%s %d:%d %o" % ((path,) + got))


def _read_status(layout, ids):
    """The status record, or raises PermissionError / FileNotFoundError / NodeError(install_unsafe)."""
    path = layout.status_file
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        problem = ("not_regular" if not stat.S_ISREG(st.st_mode) else
                   "owner" if st.st_uid != ids["owner"]["service"] else
                   "mode" if stat.S_IMODE(st.st_mode) != 0o640 else
                   "too_large" if st.st_size > MAX_STATUS else None)
        if problem:
            raise NodeError("install_unsafe", "the status file is not as the service writes it (%s)" % problem,
                            "run as root: forge-node verify", {"reason": problem})
        raw = os.read(fd, MAX_STATUS + 1)
    finally:
        os.close(fd)
    try:
        rec = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise NodeError("install_unsafe", "the status file is not JSON", "run as root: forge-node restart") from None
    if not isinstance(rec, dict) or rec.get("schema") != STATUS_SCHEMA or rec.get("phase") not in PHASES:
        raise NodeError("install_unsafe", "the status file is not %s" % STATUS_SCHEMA, "run as root: forge-node restart")
    return rec


def _since(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ"):
            try:
                return float(calendar.timegm(time.strptime(v, fmt)))
            except ValueError:
                pass
    return None


def _word(v):
    return v if isinstance(v, str) and _WORD.match(v) else "(malformed)"


def _status(rec, err, layout, cfg, manager, now):
    name = "status"
    if err is not None:
        return err
    phase, code = rec["phase"], rec.get("code")
    code = code if code in CODES else None
    pid = rec.get("pid") if isinstance(rec.get("pid"), int) else None
    since = _since(rec.get("since"))
    age = "since %ds" % int(now - since) if since is not None else "since unknown"
    if rec.get("cloud_connected") != CLOUD_CONNECTED:
        return _fail(name, "the status file does not state cloud_connected %r (AC-10)" % CLOUD_CONNECTED, "config_invalid")
    if phase == "refused":
        return _fail(name, "refused (%s, reason %s, %s)" % (code or "(unknown code)", _word(rec.get("reason")), age),
                     code or "config_invalid")
    if phase == "runtime_unavailable":
        f = rec.get("failures")
        return _fail(name, "runtime unavailable (%s consecutive failures, %s)" % (f if isinstance(f, int) else "?", age),
                     "runtime_unavailable")
    if phase == "stopping":
        return _fail(name, "stopping (%s)" % age)
    # A live phase is stale when the process it names is not the one the service manager runs.
    if manager is not None:
        if manager.get("pid") is None:
            return _fail(name, "stale: phase %s (pid %s) but the service is not running" % (phase, pid))
        if pid != manager["pid"]:
            return _fail(name, "stale: phase %s names pid %s, the service manager runs pid %s" % (phase, pid, manager["pid"]))
    if phase in ("starting", "waiting_runtime") and cfg and since is not None and \
            now - since > cfg["runtime"]["wait_s"] + STALE_MARGIN_S:
        return _fail(name, "stale: %s for %ds, longer than the bounded wait (%ds)" % (phase, int(now - since),
                     cfg["runtime"]["wait_s"]), "runtime_unavailable")
    if phase != "ready":
        return _fail(name, "%s (%s): not ready yet" % (phase, age))
    rel = rec.get("release_id")
    if cfg and rel != cfg["release_id"]:
        return _fail(name, "ready on release %s, the configuration names %s" % (_word_rel(rel), cfg["release_id"]),
                     "service_definition_mismatch", "run as root: forge-node restart")
    return _ok(name, "ready (pid %s, release %s, %s)" % (pid, cfg["release_id"] if cfg else _word_rel(rel), age))


def _word_rel(v):
    return v if isinstance(v, str) and re.match(r"^[0-9A-Za-z][0-9A-Za-z.+-]{0,63}$", v) else "(malformed)"


def _credentials(rec, err, layout, cfg):
    name = "credentials"
    declared = list(config_mod.slot_names(cfg))
    if err is not None:
        if err["outcome"] == "unverifiable":
            return _unverifiable(name, "declared %s; loaded names need the status file" % (declared or "none"), err["run_as"])
        return _fail(name, "declared %s; loaded names unknown (status file unusable)" % (declared or "none"))
    raw = rec.get("credentials")
    if not isinstance(raw, list):
        return _fail(name, "the status file has no credential name list")
    malformed = sum(1 for n in raw if not (isinstance(n, str) and _NAME.match(n)))
    loaded = sorted(n for n in raw if isinstance(n, str) and _NAME.match(n))
    if malformed:      # never echoed: a malformed entry could be a value written by mistake
        return _fail(name, "%d malformed entr%s in the loaded list (not shown)" % (malformed, "y" if malformed == 1 else "ies"),
                     "install_unsafe", "run as root: forge-node restart; report this as a defect")
    missing = [n for n in declared if n not in loaded]
    extra = [n for n in loaded if n not in declared]
    if rec.get("phase") in _LIVE and rec.get("phase") != "ready" and not loaded:
        return _fail(name, "declared %s; none loaded yet (phase %s)" % (declared, rec.get("phase")))
    if missing:
        return _fail(name, "declared %s; not loaded: %s (the service stays up; an attempt that needs it is refused "
                     "credential_unavailable)" % (declared, missing), "credential_unavailable",
                     "run as root: forge-node credential set %s, then forge-node restart" % missing[0])
    if extra:
        return _fail(name, "loaded names that are not declared: %s" % extra, "config_invalid")
    return _ok(name, "declared and loaded: %s" % (declared or "none"))


# ── boot recovery (plan §11) ─────────────────────────────────────────────────────────────────────────
def _boot_recovery(layout, q, notes):
    name = "boot_recovery"
    if layout.platform == "linux":
        return _linux_boot(layout, notes)
    try:
        rc, out, err = q(FDESETUP, "status")
    except Forbidden:
        raise
    except Exception as e:  # noqa: BLE001
        return _unverifiable(name, "fdesetup unavailable: %s" % type(e).__name__, "root")
    if rc != 0:
        return _unverifiable(name, "fdesetup status failed (rc %d)" % rc, "root")
    if "FileVault is Off" in out:
        notes.append("boot recovery class A: FileVault off, a restart needs no human")
        return _ok(name, "class A (FileVault off)")
    if "FileVault is On" not in out:
        return _unverifiable(name, "unrecognised fdesetup output", "root")
    ssh = None
    try:
        rc2, out2, _ = q(LAUNCHCTL, "print-disabled", "system")
        if rc2 == 0:
            m = re.search(r'"?com\.openssh\.sshd"?\s*=>\s*(enabled|disabled|true|false)', out2)
            ssh = None if not m else m.group(1) in ("enabled", "false")      # older macOS: `=> false` means enabled
    except Forbidden:
        raise
    except Exception:  # noqa: BLE001 - best effort
        ssh = None
    if ssh:
        notes.append("boot recovery class B: FileVault on with Remote Login enabled; unlocking over SSH in preboot is an "
                     "operator-stated platform capability, UNVERIFIED on this host. Preboot has no Tailscale: a LAN path "
                     "or a LAN jump host is needed. A planned `fdesetup authrestart` is class A for that restart.")
        return _ok(name, "class B (FileVault on, Remote Login enabled: remote human authentication)")
    notes.append("boot recovery class C: FileVault on and no detected preboot network path (Remote Login %s); a restart "
                 "needs someone on site, unless a planned `fdesetup authrestart` is used"
                 % ("disabled" if ssh is False else "not detected"))
    return _ok(name, "class C (FileVault on: physical presence)")


def _linux_boot(layout, notes):
    """Best effort: a /etc/crypttab entry without a key file or a TPM2/FIDO2 token waits for a passphrase at boot."""
    path = layout.p("/etc/crypttab")
    interactive = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if not parts or parts[0].startswith("#"):
                    continue
                key = parts[2] if len(parts) > 2 else "none"
                opts = parts[3] if len(parts) > 3 else ""
                if key in ("none", "-") and not re.search(r"tpm2-device|fido2-device|pkcs11-uri", opts):
                    interactive.append(parts[0])
    except FileNotFoundError:
        pass
    except OSError:
        notes.append("boot recovery: %s unreadable; interactive disk unlock not checked" % path)
    if interactive:
        notes.append("boot recovery class C (best effort): %s unlock(s) with a passphrase at boot; a remote preboot unlock "
                     "(for example dropbear in the initramfs) would make it class B, not detected and UNVERIFIED"
                     % ", ".join(interactive))
        return _ok("boot_recovery", "class C (interactive disk unlock detected: %s)" % ", ".join(interactive))
    notes.append("boot recovery class A: no interactive disk unlock detected (best effort, %s)" % path)
    return _ok("boot_recovery", "class A (no interactive disk unlock detected)")


# ── entry point ──────────────────────────────────────────────────────────────────────────────────────
def _lima_identity(proc, cfg, info):
    """The running Lima job's credential (A18): real, effective and saved uid = the service uid, real/effective/saved gid =
    the service gid, kernel groups a subset of {gid}. Read from the kernel (sysctl), never inferred from the plist. Only
    the job's own process; helpers the OS launches for it (the Virtualization XPC service, distnoted) are not its
    descendants and are not judged here."""
    name = "lima_identity"
    if cfg is None:
        return _fail(name, "not checked: the deployment configuration is unusable", "config_invalid")
    if not info or info.get("state") != "running" or not info.get("pid"):
        return _fail(name, "not checked: dev.wellforge.lima is not running", "runtime_unavailable")
    from . import privdrop as PD
    try:
        cred = (proc or PD.process_credential)(info["pid"])
    except PD.Unverifiable as e:
        return _unverifiable(name, "the Lima process credential cannot be read: %s" % e, "root")
    if cred is None:
        return _fail(name, "pid %s is gone" % info["pid"], "runtime_unavailable")
    uid, gid = cfg["service"]["uid"], cfg["service"]["gid"]
    ids = [cred["ruid"], cred["euid"], cred["svuid"], cred["rgid"], cred["egid"], cred["svgid"]]
    detail = ("pid %s uid %s/%s/%s gid %s/%s/%s kernel groups %s (sysctl does not show the setgroups opt-out; the drop "
              "that sets it is the launcher's, A16/A18)" % tuple([info["pid"]] + ids + [cred["groups"]]))
    if ids != [uid, uid, uid, gid, gid, gid] or not set(cred["groups"]) <= {gid}:
        return _fail(name, detail + " (expected %s:%s, groups within [%s])" % (uid, gid, gid), "identity_conflict",
                     "the Lima job must start through `forge-node lima-launch` (A18): run as root: forge-node install")
    return _ok(name, detail)


def _platform(layout):
    """A19: is autonomous deployment supported on this layout's platform at all? (forgeworker.support)"""
    from . import scope as SC
    why = SC.SUP.autonomous_refusal(layout.platform)
    if why is None:
        return _ok("platform", "autonomous deployment is supported on %s" % layout.platform)
    return _fail("platform", why["message"] + " (WF-008B scope amendment 2026-12-12)", "unsupported_platform", why["action"])


def _runtime_identity(runtime, cfg, manager):
    """A20 (Linux): the kernel credentials of the node service, the user manager and the rootless runtime, including the
    processes inside its user namespace (forgenode.runtimeid). Configuration (SupplementaryGroups=) is not evidence."""
    name = "runtime_identity"
    if cfg is None:
        return _fail(name, "not checked: the deployment configuration is unusable", "config_invalid")
    from . import runtimeid as RI
    running = bool(manager) and manager.get("state") in ("running", "active") and bool(manager.get("pid"))
    # a stopped node (a refusal exits 0) is exactly when an operator needs the diagnosis: judge the runtime anyway
    require = RI.REQUIRE_ALL if running else tuple(r for r in RI.REQUIRE_ALL if r != "node_service")
    svc = cfg["service"]
    try:
        res = runtime(svc["uid"], svc["gid"], svc["user"], require) if runtime else RI.verify(
            uid=svc["uid"], gid=svc["gid"], user=svc["user"], node_unit=NODE_UNIT, require=require)
    except RI.Unverifiable as e:
        return _unverifiable(name, "the kernel credentials cannot be read: %s (%s)" % (e, e.reason), "root")
    if not running and res["ok"]:
        return _fail(name, "runtime clean (%d process(es)), but %s is not running" % (len(res["processes"]), NODE_UNIT),
                     "runtime_unavailable")
    kinds = sorted({r["kind"] for r in res["processes"]})
    if not res["ok"]:
        parts = [RI.summary(r) for r in res["bad"][:8]] + ["missing %s" % m for m in res["missing"]]
        return _fail(name, "%d process(es) judged; %s" % (len(res["processes"]), "; ".join(parts)), "identity_conflict",
                     "remove the service account's supplementary memberships (account database, NSS, PAM) and anything "
                     "running as it outside the node's units, then restart %s and user@%d.service"
                     % (NODE_UNIT, svc["uid"]))
    return _ok(name, "%d process(es) clean (%s): uid/gid %s:%s, no other group, no capability; user-namespace processes "
               "within the subordinate ranges" % (len(res["processes"]), ", ".join(kinds), svc["uid"], svc["gid"]))


def _image_store(layout, cfg, euid, image_store):
    """WF-008C amendment (Linux): the EFFECTIVE image store of the node's rootless dockerd, from its own /info (never the
    configuration file, which `install` above byte-compares). Asked as the service identity: root through a dropped
    child, the service uid directly; anyone else cannot reach the owner-only socket."""
    name = "runtime_image_store"
    if cfg is None:
        return _fail(name, "not checked: the deployment configuration is unusable", "config_invalid")
    svc = cfg["service"]
    if image_store is not None:
        obs = image_store(cfg)
    elif euid in (0, svc["uid"]):
        obs = IS.probe(cfg["runtime"]["socket"], svc["uid"], svc["gid"], euid=euid)
    else:
        return _unverifiable(name, "the runtime socket is the service identity's own", "root", "run as root: forge-node doctor")
    try:
        return _ok(name, IS.require(obs))
    except NodeError as e:
        return _fail(name, "%s (reason %s)" % (e.message, e.detail.get("reason")), e.code, e.action)


def run(layout, *, cfg=None, runner=None, verify_fn=None, euid=None, now=None, owners=(0,), ids=None, accounts=None,
        proc=None, runtime=None, egress_pin=None, state_owners=None, wiring_fn=None, image_store=None, guard_status=None):
    """The readiness report. `owners` (config file owners), `ids` ({owner,group} symbol -> number), `accounts` (pwd/grp),
    `proc` (pid -> kernel credential), `runtime` ((uid, gid, user) -> runtimeid result), `state_owners` (the service
    state's owners), `wiring_fn` (forgenode.wiring.build) and `image_store` (cfg -> imagestore.observe result) are test seams of the in-process API only; production passes
    none of them."""
    q = _Query(runner)
    euid = os.geteuid() if euid is None else euid
    now = time.time() if now is None else now
    acc = accounts or _Accounts()
    checks, notes = [], []
    checks.append(_platform(layout))                 # A19, first: everything below is diagnosis of what is installed

    # 1. configuration (root-owned, protected chain; a caller-provided record is still validated)
    try:
        cfg = config_mod.load(layout.node_config, owners=owners) if cfg is None else config_mod.validate(cfg)
        if cfg["platform"] != layout.platform:
            raise NodeError("config_invalid", "the configuration is for %s" % cfg["platform"], _action("config_invalid"))
        checks.append(_ok("config", "%s valid (release %s, target %s)" % (layout.node_config, cfg["release_id"], cfg["target"])))
    except NodeError as e:
        cfg = None
        checks.append(_fail("config", e.message, e.code, e.action or _action(e.code)))
    if ids is None and cfg is not None:
        ids = layout.resolve_ids(service_uid=cfg["service"]["uid"], service_gid=cfg["service"]["gid"], ops_gid=cfg["ops"]["gid"])

    # 2. install verify (T3): hashes, layout chain, closure, inventory, definitions byte-equal, Lima config
    if cfg is None:
        checks.append(_fail("install", "not checked: the deployment configuration is unusable", "config_invalid"))
    elif verify_fn is None:
        checks.append(_unverifiable("install", "release, layout, closure and definitions not verified here",
                                    "root", "run as root: forge-node verify"))
    else:
        checks.append(_verify(verify_fn, layout, cfg, ids, euid))

    # 3. service manager view
    manager = None
    if layout.platform == "darwin":
        c, manager = _launchd_check(q, SERVICE_LABEL, False)
        checks.append(c)
        c, lima_info = _launchd_check(q, LIMA_LABEL, True)
        checks.append(c)
        checks.append(_guard("lima_identity", lambda: _lima_identity(proc, cfg, lima_info)))
    else:
        c, manager = _systemd_check(q, NODE_UNIT, cfg, False)
        checks.append(c)
        if cfg is not None:
            checks.append(_systemd_check(q, "user@%d.service" % cfg["service"]["uid"], cfg, True)[0])
        notes.append("the rootless dockerd user unit is not queried (doctor does not enter the service user's manager); "
                     "the status file's runtime phase and runtime_identity (kernel credentials from /proc) cover it")
    if manager is not None and manager.get("state") not in ("running", "active", "activating", "reloading"):
        manager = dict(manager, pid=None)
    if layout.platform == "linux":
        checks.append(_guard("runtime_identity", lambda: _runtime_identity(runtime, cfg, manager)))
        checks.append(_guard("runtime_image_store", lambda: _image_store(layout, cfg, euid, image_store)))
        checks.append(_guard("egress_guard", lambda: _egress_guard(cfg, now, guard_status)))

    # 4. identities
    if cfg is None:
        checks.append(_fail("identities", "not checked: the deployment configuration is unusable", "config_invalid"))
    else:
        checks.append(_guard("identities", lambda: _identities(layout, cfg, acc, notes)))

    # 5. IPC and status
    if ids is None:
        checks.append(_fail("ipc", "not checked: the deployment configuration is unusable", "config_invalid"))
        rec, err = None, _fail("status", "not checked: the deployment configuration is unusable", "config_invalid")
    else:
        checks.append(_guard("ipc", lambda: _ipc(layout, cfg, ids)))
        rec, err = None, None
        try:
            rec = _read_status(layout, ids)
        except FileNotFoundError:
            err = _fail("status", "no status file: the service has not started", None,
                        "see service:%s" % (SERVICE_LABEL if layout.platform == "darwin" else NODE_UNIT))
        except PermissionError:
            err = _unverifiable("status", "cannot read %s" % layout.status_file, _who_reads(layout, cfg))
        except OSError as e:
            err = (_fail("status", "the status file is a symlink", "install_unsafe") if e.errno in (errno.ELOOP, errno.EMLINK)
                   else _fail("status", "status file unreadable: %s" % e.strerror))
        except NodeError as e:
            err = _fail("status", e.message, e.code, e.action)
    checks.append(_guard("status", lambda: _status(rec, err, layout, cfg, manager, now)))

    # 6. credential slots: declared vs loaded names (never values)
    if cfg is None:
        checks.append(_fail("credentials", "not checked: the deployment configuration is unusable", "config_invalid"))
    else:
        checks.append(_guard("credentials", lambda: _credentials(rec, err, layout, cfg)))

    # 7. boot recovery
    checks.append(_guard("boot_recovery", lambda: _boot_recovery(layout, q, notes)))

    # 8. WF-008C I3: the controlled-egress catalogue and enforcement image (readiness only; never a cloud claim)
    checks.append(_guard("egress", lambda: _egress_check(layout, owners, egress_pin)))

    # 9. WF-008C G-A: the execution profile and the scheduler's production wiring, piece by piece (the service's own view)
    profile = None
    if cfg is None:
        checks.append(_fail("execution_profile", "not checked: the deployment configuration is unusable", "config_invalid"))
    else:
        profile = config_mod.execution_profile(cfg)
        checks.append(_ok("execution_profile", _profile_detail(profile)))
        if profile == config_mod.SYNTHETIC_PROFILE:
            notes.insert(0, PROFILE_BANNER)
        try:
            checks.extend(_wiring_checks(layout, cfg, euid, owners, state_owners, egress_pin, wiring_fn))
        except Forbidden:
            raise
        except Exception as e:  # noqa: BLE001 - doctor never raises
            checks.append(_fail("capability:wiring", "%s: %s" % (type(e).__name__, e)))

    notes.append("cloud_connected: %s" % CLOUD_CONNECTED)
    notes.append("same-uid runtime (D1): the %s runs as the service identity, so a VM, hypervisor or rootlesskit escape is "
                 "a control-plane compromise" % ("Lima VM" if layout.platform == "darwin" else "rootless dockerd"))
    return {"ok": all(c["outcome"] == "ok" for c in checks), "checks": checks, "notes": notes,
            "cloud_connected": CLOUD_CONNECTED, "execution_profile": profile, "commands": q.argvs}


PROFILE_BANNER = ("SYNTHETIC ACCEPTANCE PROFILE: this node offers the synthetic acceptance adapter and is NOT a production "
                  "node (reinstall without --acceptance-profile to make it one)")


def _profile_detail(profile):
    if profile == config_mod.SYNTHETIC_PROFILE:
        return "%s: the synthetic acceptance adapter may be offered; NOT a production node" % profile
    return "%s: the synthetic acceptance adapter is refused" % profile


def _wiring_checks(layout, cfg, euid, owners, state_owners, egress_pin, wiring_fn):
    """One check per piece of `forgenode.wiring.build`, run exactly as the service runs it (the vault aside: the loaded
    credential names are the `credentials` check's). Root only: the service's state is owner-only."""
    from . import wiring as WR
    if euid != 0:
        return [_unverifiable("capability:wiring", "the service's image records and node.json are owner-only", "root",
                              "run as root: forge-node doctor")]
    from forgeworker import node as N
    so = tuple(state_owners) if state_owners is not None else (0, cfg["service"]["uid"])
    try:
        rid = WR.registered_runtime(N.load(layout.state_dir, owners=so).record, cfg)
    except Exception:  # noqa: BLE001 - node.json absent or unusable: the runtime piece says so
        rid = None
    try:
        w = (wiring_fn or WR.build)(layout, cfg, runtime_id=rid, vault=None, owners=owners, state_owners=so,
                                    enforcement_pin=egress_pin)
    except PermissionError as e:
        return [_unverifiable("capability:wiring", "permission denied: %s" % (e.filename or e), "root")]
    out = []
    for p in w.report:
        if p["name"] == "execution_profile":        # its own check, above
            continue
        name = "capability:%s" % p["name"]
        detail = "%s%s" % (p["reason"], " (%s)" % p["detail"] if p.get("detail") else "")
        if p["state"] == "ok":
            out.append(_ok(name, detail))
        else:
            code = p["reason"] if p["reason"] in CODES else None
            out.append(_fail(name, detail, code, p.get("action")))
    return out


def _egress_guard(cfg, now, status=None):
    """WF-008C D1 amendment (2026-12-22): the guest-local egress guard, from the root-owned status its units write (the same
    judgement the node service makes before ready and every dispatch). `status` (uid, now) -> reason: a test seam."""
    import time as _t
    from . import egressguard as EGD
    if cfg is None:
        return _fail("egress_guard", "not checked: the deployment configuration is unusable", "config_invalid")
    uid, at = cfg["service"]["uid"], _t.time() if now is None else now
    reason = (status or (lambda u, n: EGD.read_status(n, u)))(uid, at)
    if reason is None:
        return _ok("egress_guard", "enforced for uid %d, policy %s, verified within %ds"
                   % (uid, EGD.policy_digest(uid)[:16], EGD.STATUS_MAX_AGE_S))
    if reason == "failed_closed":
        return _fail("egress_guard", "failed closed: marker %s present (%s)" % (EGD.marker_path(), EGD.GUARD_UNIT),
                     "egress_guard_failed_closed")
    return _fail("egress_guard", "not proven enforced: %s (%s, %s, %s)" % (reason, EGD.GUARD_UNIT, EGD.CHECK_TIMER,
                                                                          EGD.STATUS_DIR), "egress_guard_unverified")


def _egress_check(layout, owners, pin):
    from . import egress as EG
    return EG.check(layout, owners=owners, pin=pin)[0]


def _verify(verify_fn, layout, cfg, ids, euid):
    try:
        r = verify_fn(layout, cfg, ids=ids)
    except NodeError as e:
        if e.code in ("not_root", "identity_unverifiable"):
            return _unverifiable("install", e.message, "root", "run as root: forge-node verify")
        return _fail("install", e.message, e.code, e.action or _action(e.code))
    except PermissionError as e:
        if euid != 0:
            return _unverifiable("install", "permission denied: %s" % (e.filename or e), "root", "run as root: forge-node verify")
        return _fail("install", "permission denied as root: %s" % (e.filename or e), "install_unsafe")
    findings = r.get("findings", []) if isinstance(r, dict) else (r or [])
    bad = isinstance(r, dict) and r.get("ok") is False
    if findings or bad:
        return _fail("install", "%d finding(s): %s" % (len(findings), "; ".join(str(f) for f in findings[:5])),
                     (r.get("code") if isinstance(r, dict) and r.get("code") in CODES else "install_unsafe"))
    return _ok("install", "release hashes, layout chain, closure, inventory and definitions verified")


def render(result):
    tag = {"ok": "ok", "fail": "FAIL", "unverifiable": "UNVERIFIABLE"}
    lines = []
    if result.get("execution_profile") == config_mod.SYNTHETIC_PROFILE:
        lines.extend(["*** %s ***" % PROFILE_BANNER, ""])
    for c in result["checks"]:
        s = "[%s] %s: %s" % (tag[c["outcome"]], c["name"], c["detail"])
        if c.get("code"):
            s += " (%s)" % c["code"]
        if c.get("run_as"):
            s += "; run as: %s" % c["run_as"]
        if c.get("action"):
            s += "\n      -> %s" % c["action"]
        lines.append(s)
    lines.append("")
    lines.extend("note: %s" % n for n in result["notes"])
    lines.append("")
    lines.append("doctor: %s" % ("ok" if result["ok"] else "NOT ok"))
    return "\n".join(lines) + "\n"
