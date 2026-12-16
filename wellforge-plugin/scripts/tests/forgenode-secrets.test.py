#!/usr/bin/env python3
"""forgenode secrets (WF-008B T5): payload framing bounds (plan §5.2 step 4), the Vault serving N attempts without being
consumed and refusing every value-revealing conversion (§5.4), its fd and credentials-directory sources, the bounded
runner, the credential CLI never putting a value in argv (§5.5, N6), and the D2 leak scan (§5.3). Hermetic: synthetic
values, injected runners for every `security` / `systemd-creds` call (none is executed), a private temp dir."""
import copy
import os
import pickle
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import layout as L  # noqa: E402
from forgenode import proof as P  # noqa: E402
from forgenode import secrets as S  # noqa: E402
from forgeworker import credentials as CR  # noqa: E402

C = T.Checker("forgenode-secrets")
ROOT = T.make_tmp()
SLOT, SLOT2 = "ANTHROPIC_API_KEY", "CODEX_API_KEY"
VAL = "wf-synthetic-" + os.urandom(16).hex()
VAL2 = "wf-synthetic-" + os.urandom(16).hex()


def no_value(desc, err, *values):
    text = "%s %r %r" % (err, getattr(err, "detail", None), getattr(err, "message", None))
    C.true(desc + ": no value in the error", not any(v and v in text for v in (values or (VAL, VAL2))))


def read_all(fd, timeout=5.0):
    import select
    out, end = b"", time.monotonic() + timeout
    while time.monotonic() < end:
        r, _, _ = select.select([fd], [], [], end - time.monotonic())
        if r:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            out += chunk
    os.close(fd)
    return out


# ── framing ──────────────────────────────────────────────────────────────────────────────────────────
blob = S.encode_payload({SLOT: VAL, SLOT2: VAL2})
C.true("framing starts with the versioned header", blob.startswith(b"wellforge-node-credentials/1\n2\n"))
C.check("round trip", S.decode_payload(blob, names=[SLOT2, SLOT]), {SLOT: VAL, SLOT2: VAL2})
C.check("empty slot set round trips", S.decode_payload(S.encode_payload({}), names=()), {})
C.check("a value of exactly 16 KiB is accepted", len(S.decode_payload(S.encode_payload({SLOT: "x" * 16384}), names=[SLOT])[SLOT]), 16384)
C.check("multi-byte UTF-8 round trips", S.decode_payload(S.encode_payload({SLOT: "wf-é€𝄞"}), names=[SLOT]), {SLOT: "wf-é€𝄞"})
C.check("a value holding the framing's own separators round trips",
        S.decode_payload(S.encode_payload({SLOT: "a 3\nb\n" + SLOT2 + " 1\n"}), names=[SLOT]), {SLOT: "a 3\nb\n" + SLOT2 + " 1\n"})
e = C.raises("encode: 16 KiB + 1 refused", "credential_unavailable", lambda: S.encode_payload({SLOT: "x" * 16385}))
C.check("  names the slot", e and e.detail["slots"], [SLOT])
names5 = ["WF_SLOT_%d" % i for i in range(5)]
C.raises("encode: over 64 KiB in total refused", "credential_unavailable",
         lambda: S.encode_payload({n: "y" * 15000 for n in names5}))
C.raises("encode: empty value refused", "credential_unavailable", lambda: S.encode_payload({SLOT: ""}))
C.raises("encode: NUL refused", "credential_unavailable", lambda: S.encode_payload({SLOT: "a\0b"}))
C.raises("encode: lone surrogate (not UTF-8) refused", "credential_unavailable", lambda: S.encode_payload({SLOT: "a\udc80"}))
C.raises("encode: a personal OAuth slot is refused", "credential_unavailable",
         lambda: S.encode_payload({"CLAUDE_CODE_OAUTH_TOKEN": VAL}))
C.raises("encode: a reserved name is refused", "credential_unavailable", lambda: S.encode_payload({"PATH": VAL}))
C.raises_exc("encode: not a dict", TypeError, lambda: S.encode_payload([(SLOT, VAL)]))

bad = {
    "wrong header": blob.replace(b"/1\n", b"/2\n", 1),
    "no header newline": b"wellforge-node-credentials/1",
    "count too high": blob.replace(b"\n2\n", b"\n3\n", 1),
    "count with leading zero": blob.replace(b"\n2\n", b"\n02\n", 1),
    "truncated value": blob[:-5],
    "trailing bytes": blob + b"x",
    "length with leading zero": S.encode_payload({SLOT: VAL}).replace(b" %d\n" % len(VAL), b" 0%d\n" % len(VAL)),
    "length lies (too long)": S.encode_payload({SLOT: VAL}).replace(b" %d\n" % len(VAL), b" %d\n" % (len(VAL) + 1)),
    "oversized length field": S.encode_payload({SLOT: VAL}).replace(b" %d\n" % len(VAL), b" 16385\n"),
    "zero length (empty value)": b"wellforge-node-credentials/1\n1\n" + SLOT.encode() + b" 0\n\n",
    "non-UTF-8 value": b"wellforge-node-credentials/1\n1\n" + SLOT.encode() + b" 2\n\xff\xfe\n",
    "NUL in value": b"wellforge-node-credentials/1\n1\n" + SLOT.encode() + b" 3\na\0b\n",
    "slot given twice": b"wellforge-node-credentials/1\n2\n" + (SLOT.encode() + b" 1\nx\n") * 2,
    "oversized frame": b"wellforge-node-credentials/1\n0\n" + b"x" * (S.MAX_FRAME + 1),
}
TWO = {"wrong header", "no header newline", "count too high", "count with leading zero", "truncated value", "trailing bytes"}
for desc, data in bad.items():
    want_names = [SLOT, SLOT2] if desc in TWO else [SLOT]
    e = C.raises("decode refuses: %s" % desc, "credential_unavailable", lambda d=data, n=want_names: S.decode_payload(d, names=n))
    if e:
        no_value("decode " + desc, e)
C.raises("decode: an undeclared slot in the payload is refused", "credential_unavailable",
         lambda: S.decode_payload(blob, names=[SLOT]))
e = C.raises("decode: a declared slot missing from the payload is refused", "credential_unavailable",
             lambda: S.decode_payload(S.encode_payload({SLOT: VAL}), names=[SLOT, SLOT2]))
C.check("  names the missing slot only", e and e.detail["slots"], [SLOT2])
C.raises_exc("decode: names as one string is a TypeError", TypeError, lambda: S.decode_payload(blob, names=SLOT))

# ── Vault: N attempts, both grant kinds, never consumed ─────────────────────────────────────────────────
r, w = os.pipe()
os.write(w, blob)
os.close(w)
v = S.Vault.from_fd(r, names=[SLOT, SLOT2])
C.raises_exc("from_fd closed the descriptor", OSError, lambda: os.fstat(r))
C.check("names", v.names(), (SLOT, SLOT2))
for i in range(4):
    fd = v.open_fd(SLOT)
    C.check("open_fd attempt %d serves value + newline" % (i + 1), read_all(fd), (VAL + "\n").encode())
    env = v.environ([SLOT])
    C.check("environ attempt %d serves the value" % (i + 1), env.get(SLOT), VAL)
# WF-008A's own resolver, unchanged, over both grant kinds, three attempts
for i in range(3):
    grants = CR.parse_grants(["%s=env:%s" % (SLOT, SLOT)], declared=[SLOT])
    C.check("WF-008A Resolver env: grant from the Vault, attempt %d" % (i + 1),
            CR.Resolver(v.environ([SLOT])).resolve(grants), {SLOT: VAL})
    fd = v.open_fd(SLOT2)
    grants = CR.parse_grants(["%s=fd:%d" % (SLOT2, fd)], declared=[SLOT2])
    try:
        C.check("WF-008A Resolver fd: grant from the Vault, attempt %d" % (i + 1),
                CR.Resolver({}, timeout=5.0).resolve(grants), {SLOT2: VAL2})
    finally:
        os.close(fd)
C.check("environ exposes only the asked names", (v.environ([SLOT]).get(SLOT2), SLOT2 in v.environ([SLOT])), (None, False))
C.raises("open_fd of an unloaded slot", "credential_unavailable", lambda: v.open_fd("OTHER_KEY"))
C.raises("environ of an unloaded slot", "credential_unavailable", lambda: v.environ(["OTHER_KEY"]))
fd = v.open_fd(SLOT)
C.check("open_fd read end is not inheritable", os.get_inheritable(fd), False)
os.close(fd)                                      # reader gone before the write: the writer thread ends on EPIPE
fd = v.open_fd(SLOT)
C.check("after a reader that went away, the next attempt still gets the value", read_all(fd), (VAL + "\n").encode())

# ── Vault: no value-revealing conversion ───────────────────────────────────────────────────────────────
env = v.environ([SLOT, SLOT2])
for obj, label in ((v, "Vault"), (env, "VaultEnviron")):
    C.true("%s repr/str names slots, no value" % label, all(x not in repr(obj) + str(obj) + "%s" % (obj,)
                                                            for x in (VAL, VAL2)) and SLOT in repr(obj))
    C.raises_exc("%s refuses pickling" % label, TypeError, lambda o=obj: pickle.dumps(o))
    C.raises_exc("%s refuses copy.copy" % label, TypeError, lambda o=obj: copy.copy(o))
    C.raises_exc("%s refuses deepcopy" % label, TypeError, lambda o=obj: copy.deepcopy(o))
    C.raises_exc("%s refuses iteration" % label, TypeError, lambda o=obj: list(o))
    C.raises_exc("%s refuses dict()" % label, TypeError, lambda o=obj: dict(o))
    C.raises_exc("%s has no __dict__ (vars)" % label, TypeError, lambda o=obj: vars(o))
C.raises("Vault({}) validates its values", "credential_unavailable", lambda: S.Vault({SLOT: ""}))
C.check("Vault.empty", (S.Vault.empty().names(), len(S.Vault.empty())), ((), 0))

# ── from_fd: bounds, timeout, TTY ──────────────────────────────────────────────────────────────────────
r, w = os.pipe()
t0 = time.monotonic()
e = C.raises("from_fd: a writer that never closes times out", "credential_unavailable",
             lambda: S.Vault.from_fd(r, names=[SLOT], timeout=0.3))
C.check("  reason", e and e.detail["reason"], "timeout")
C.true("  bounded (< 3 s)", time.monotonic() - t0 < 3)
C.raises_exc("  the descriptor was closed anyway", OSError, lambda: os.fstat(r))
os.close(w)
master, slave = os.openpty()
e = C.raises("from_fd: a terminal is refused", "credential_unavailable", lambda: S.Vault.from_fd(slave, names=[SLOT]))
C.check("  reason", e and e.detail["reason"], "tty")
C.raises_exc("  the terminal descriptor was closed", OSError, lambda: os.fstat(slave))
os.close(master)
e = C.raises("from_fd: a closed descriptor", "credential_unavailable", lambda: S.Vault.from_fd(slave, names=[SLOT]))
C.check("  reason", e and e.detail["reason"], "bad_fd")
r, w = os.pipe()
os.write(w, b"wellforge-node-credentials/1\n0\n")
os.close(w)
C.check("from_fd: an empty slot set", S.Vault.from_fd(r, names=[]).names(), ())
r, w = os.pipe()
os.write(w, S.encode_payload({SLOT: VAL})[:-3])
os.close(w)
C.raises("from_fd: a truncated payload (writer died) is refused", "credential_unavailable",
         lambda: S.Vault.from_fd(r, names=[SLOT]))
r, w = os.pipe()
os.set_blocking(w, False)
import threading  # noqa: E402


def flood():
    try:
        os.set_blocking(w, True)
        for _ in range(80):
            os.write(w, b"x" * 1024)
    except OSError:
        pass
    finally:
        os.close(w)


threading.Thread(target=flood, daemon=True).start()
e = C.raises("from_fd: more than MAX_FRAME bytes is refused", "credential_unavailable", lambda: S.Vault.from_fd(r, names=[SLOT]))
C.check("  reason", e and e.detail["reason"], "too_large")

# ── from_credentials_directory (Linux systemd LoadCredentialEncrypted=wellforge:<credentials dir>) ──────────────
# WF-008C: systemd loads the whole directory and names each credential `wellforge_<file name>` (layout.systemd_credential_id)
from forgenode.layout import systemd_credential_id as CID  # noqa: E402
C.check("the systemd credential id of a slot", CID("ANTHROPIC_API_KEY"), "wellforge_ANTHROPIC_API_KEY.cred")
cd = os.path.join(ROOT, "creds")
os.mkdir(cd, 0o700)
with open(os.path.join(cd, CID(SLOT)), "w") as f:
    f.write(VAL)
with open(os.path.join(cd, SLOT), "w") as f:     # the bare slot name is not what systemd loads: never read
    f.write("wf-synthetic-bare-name")
with open(os.path.join(cd, "UNDECLARED_KEY"), "w") as f:
    f.write("wf-synthetic-other")
v2 = S.Vault.from_credentials_directory(cd, names=[SLOT])
C.check("credentials dir: the declared slot, exact content", v2.environ([SLOT]).get(SLOT), VAL)
C.check("credentials dir: an undeclared file is not read", v2.names(), (SLOT,))
e = C.raises("credentials dir: a missing slot", "credential_unavailable",
             lambda: S.Vault.from_credentials_directory(cd, names=[SLOT, SLOT2]))
C.check("  names it", e and e.detail["slots"], [SLOT2])
C.raises("credentials dir: unset ($CREDENTIALS_DIRECTORY absent)", "credential_unavailable",
         lambda: S.Vault.from_credentials_directory(None, names=[SLOT]))
C.check("credentials dir: unset with no slots is empty", S.Vault.from_credentials_directory(None, names=()).names(), ())
os.symlink(os.path.join(cd, CID(SLOT)), os.path.join(cd, CID(SLOT2)))
e = C.raises("credentials dir: a symlink slot is refused", "credential_unavailable",
             lambda: S.Vault.from_credentials_directory(cd, names=[SLOT2]))
C.check("  reason", e and e.detail["reason"], "symlink")
os.unlink(os.path.join(cd, CID(SLOT2)))
with open(os.path.join(cd, CID(SLOT2)), "w") as f:
    f.write("z" * 16385)
C.raises("credentials dir: an oversized slot is refused", "credential_unavailable",
         lambda: S.Vault.from_credentials_directory(cd, names=[SLOT2]))
with open(os.path.join(cd, CID(SLOT2)), "w") as f:
    f.write("")
C.raises("credentials dir: an empty slot is refused", "credential_unavailable",
         lambda: S.Vault.from_credentials_directory(cd, names=[SLOT2]))
os.unlink(os.path.join(cd, CID(SLOT2)))
os.mkdir(os.path.join(cd, CID(SLOT2)))
C.raises("credentials dir: a directory slot is refused", "credential_unavailable",
         lambda: S.Vault.from_credentials_directory(cd, names=[SLOT2]))

# WF-008C: the node service reads with missing_ok: a slot systemd did not load (never set, or removed) leaves the service up
# and is named by missing(); every other refusal stays. Negative control: at dda62c7 `missing_ok` does not exist (TypeError)
# and the service's vault_from_directory refused every slot, so the node service exited.
v3 = S.Vault.from_credentials_directory(cd, names=[SLOT, "OPENAI_API_KEY"], missing_ok=True)
C.check("missing_ok: the loaded slot is kept", v3.names(), (SLOT,))
C.check("missing_ok: the unloaded slot is named, never a value", v3.missing(), ("OPENAI_API_KEY",))
C.true("missing_ok: the unloaded slot is not in the vault", "OPENAI_API_KEY" not in v3)
C.check("missing_ok: no credentials directory at all (nothing stored) -> every slot missing",
        S.Vault.from_credentials_directory(None, names=[SLOT], missing_ok=True).missing(), (SLOT,))
# WF-008C round 10 (diagnostic guest, K8): systemd 255 sets $CREDENTIALS_DIRECTORY even when it loaded nothing and never creates
# the directory. Before the fix the service refused itself `credential_unavailable` (unreadable) after the last slot was removed.
_absent = os.path.join(cd, "not-created-by-systemd")
C.check("missing_ok: a credentials directory systemd named but did not create (nothing loaded) -> every slot missing",
        S.Vault.from_credentials_directory(_absent, names=[SLOT], missing_ok=True).missing(), (SLOT,))
C.raises("... without missing_ok the same absent directory is refused", "credential_unavailable",
         lambda: S.Vault.from_credentials_directory(_absent, names=[SLOT]))
_notdir = os.path.join(cd, CID(SLOT))
C.raises("missing_ok: a credentials 'directory' that is a file is still refused (only ENOENT means nothing loaded)",
         "credential_unavailable", lambda: S.Vault.from_credentials_directory(_notdir, names=[SLOT], missing_ok=True))
C.raises("missing_ok: a present but unusable slot is still refused", "credential_unavailable",
         lambda: S.Vault.from_credentials_directory(cd, names=[SLOT2], missing_ok=True))
C.raises("missing_ok: a relative directory is still refused", "credential_unavailable",
         lambda: S.Vault.from_credentials_directory("creds", names=[SLOT], missing_ok=True))
C.check("a vault built without missing_ok names nothing missing", v2.missing(), ())

# ── the bounded runner (real harmless system binaries) ──────────────────────────────────────────────────
res = S.run_bounded(["/usr/bin/env"])
C.check("run_bounded: the environment is empty", (res.returncode, res.stdout), (0, b""))
res = S.run_bounded(["/bin/sh", "-c", "read a; read b; printf '%s|%s' \"$a\" \"$b\""], input=b"one\ntwo\n")
C.check("run_bounded: input is fed on stdin", (res.returncode, res.stdout), (0, b"one|two"))
res = S.run_bounded(["/bin/sh", "-c", "cat"])
C.check("run_bounded: stdin is /dev/null by default", (res.returncode, res.stdout), (0, b""))
t0 = time.monotonic()
res = S.run_bounded(["/bin/sh", "-c", "sleep 30"], timeout=0.5)
C.check("run_bounded: a hang times out", (res.timed_out, res.returncode), (True, None))
C.true("  within the bound", time.monotonic() - t0 < 5)
res = S.run_bounded(["/bin/sh", "-c", "head -c 40000 /dev/zero; sleep 30"], max_out=S.MAX_VALUE + 2, timeout=10)
C.check("run_bounded: oversized stdout kills it", (res.overflow, res.returncode), (True, None))
res = S.run_bounded(["/bin/sh", "-c", "tty >/dev/null 2>&1 && echo tty || echo notty"])
C.check("run_bounded: no controlling terminal", res.stdout, b"notty\n")
C.check("run_bounded: a missing binary is returncode None", S.run_bounded(["/nonexistent/wf-bin"]).returncode, None)
C.raises_exc("run_bounded: a relative binary is refused", ValueError, lambda: S.run_bounded(["security"]))
C.check("classify: not found by exit 44", S.classify_security(44, b""), "not_found")
C.check("classify: not found by message", S.classify_security(1, b"security: SecKeychainSearchCopyNext: The specified item could not be found in the keychain."), "not_found")
C.check("classify: interaction not allowed", S.classify_security(36, b"User interaction is not allowed."), "interaction_not_allowed")
C.check("classify: anything else is other", S.classify_security(1, b"securityd is not running"), "other")
C.check("find argv is fixed", S.find_argv(SLOT), ["/usr/bin/security", "find-generic-password", "-s", "dev.wellforge.node",
                                                  "-a", SLOT, "-w", "/Library/Keychains/System.keychain"])


# ── the credential CLI: injected runner, nothing executed ───────────────────────────────────────────────
class FakeRunner:
    def __init__(self, *, present=True, add_rc=0, creates=None):
        self.calls, self.present, self.add_rc, self.creates = [], present, add_rc, creates

    def __call__(self, argv, *, input=None, timeout=None, new_session=True, max_out=None):
        self.calls.append({"argv": list(argv), "input": input, "new_session": new_session, "timeout": timeout})
        verb = argv[1]
        if verb == "add-generic-password":
            return S.Result(self.add_rc, b"", b"", False, False)
        if verb in ("find-generic-password", "delete-generic-password"):
            return S.Result(0, b"keychain: attributes", b"", False, False) if self.present else \
                S.Result(44, b"", b"The specified item could not be found in the keychain.", False, False)
        if verb == "encrypt" and self.creates:
            with open(self.creates, "w") as f:
                f.write("ciphertext")
        return S.Result(0, b"", b"", False, False)


mac = L.Layout("darwin", root=ROOT + "/mac")
lin = L.Layout("linux", root=ROOT + "/lin")
cfg = T.sample_config("darwin")
cfg_lin = T.sample_config("linux")
fr = FakeRunner()
out = S.credential_set(mac, cfg, SLOT, runner=fr, read_value=lambda n: VAL)
C.check("macOS set: present", out, {"slot": SLOT, "state": "present"})
C.check("macOS set: add argv (value never in argv, -w last so security prompts)", fr.calls[0]["argv"],
        ["/usr/bin/security", "add-generic-password", "-U", "-s", "dev.wellforge.node", "-a", SLOT, "-T", "/usr/bin/security", "-w"])
C.check("macOS set: the value is fed on stdin twice (prompt + confirmation)", fr.calls[0]["input"], (VAL + "\n").encode() * 2)
C.check("macOS set: in a new session (no controlling TTY)", fr.calls[0]["new_session"], True)
C.check("macOS set: read back from the System keychain, attributes only", fr.calls[1]["argv"],
        ["/usr/bin/security", "find-generic-password", "-s", "dev.wellforge.node", "-a", SLOT, "/Library/Keychains/System.keychain"])
C.true("macOS set: no argv ever holds the value", all(VAL not in " ".join(c["argv"]) for c in fr.calls))
e = C.raises("macOS set: an item that did not land in the System keychain fails", "credential_unavailable",
             lambda: S.credential_set(mac, cfg, SLOT, runner=FakeRunner(present=False), read_value=lambda n: VAL))
C.check("  reason", e and e.detail["reason"], "not_in_system_keychain")
C.raises("macOS set: security failing", "credential_unavailable",
         lambda: S.credential_set(mac, cfg, SLOT, runner=FakeRunner(add_rc=1), read_value=lambda n: VAL))
fr = FakeRunner()
e = C.raises("set: an undeclared slot is refused before reading a value", "slot_refused",
             lambda: S.credential_set(mac, cfg, SLOT2, runner=fr, read_value=lambda n: 1 / 0))
C.check("  reason", e and e.detail["reason"], "undeclared")
C.check("  nothing ran", fr.calls, [])
C.raises("set: a personal OAuth slot is refused", "slot_refused",
         lambda: S.credential_set(mac, cfg, "CLAUDE_CODE_OAUTH_TOKEN", runner=fr, read_value=lambda n: VAL))
for desc, bad_value in (("empty", ""), ("NUL", "a\0b"), ("newline", "a\nb"), ("CR", "a\rb"), ("over 16 KiB", "x" * 16385)):
    fr = FakeRunner()
    C.raises("set: a %s value is refused" % desc, "credential_unavailable",
             lambda b=bad_value: S.credential_set(mac, cfg, SLOT, runner=fr, read_value=lambda n: b))
    C.check("  nothing ran (%s)" % desc, fr.calls, [])
os.makedirs(os.path.dirname(lin.credential_file(SLOT)), 0o700)
fr = FakeRunner(creates=lin.credential_file(SLOT))
C.check("Linux set: present", S.credential_set(lin, cfg_lin, SLOT, runner=fr, read_value=lambda n: VAL)["state"], "present")
C.check("Linux set: systemd-creds encrypt reads stdin", fr.calls[0]["argv"],
        ["/usr/bin/systemd-creds", "encrypt", "--name=wellforge_%s.cred" % SLOT, "-", lin.credential_file(SLOT)])
C.check("Linux set: the value on stdin only", fr.calls[0]["input"], VAL.encode())
os.unlink(lin.credential_file(SLOT))
C.raises("Linux set: systemd-creds exiting 0 without a file fails", "credential_unavailable",
         lambda: S.credential_set(lin, cfg_lin, SLOT, runner=FakeRunner(), read_value=lambda n: VAL))
C.check("status: macOS present", S.credential_status(mac, cfg, SLOT, runner=FakeRunner())["state"], "present")
C.check("status: macOS absent", S.credential_status(mac, cfg, SLOT, runner=FakeRunner(present=False))["state"], "absent")
C.check("status: Linux absent", S.credential_status(lin, cfg_lin, SLOT)["state"], "absent")
with open(lin.credential_file(SLOT), "w") as f:
    f.write("ciphertext")
st = S.credential_status(lin, cfg_lin, SLOT)
C.check("status: Linux present, declared, nothing else", st, {"slot": SLOT, "state": "present", "declared": True})
C.check("remove: Linux", S.credential_remove(lin, cfg_lin, SLOT), {"slot": SLOT, "state": "absent", "removed": True})
C.check("remove: Linux again", S.credential_remove(lin, cfg_lin, SLOT)["removed"], False)
if os.geteuid() != 0:       # S-1..S-4 security review, S-4: a root-only credentials dir is never reported "absent"
    with open(lin.credential_file(SLOT), "w") as f:
        f.write("ciphertext")
    _cd = os.path.dirname(lin.credential_file(SLOT))
    os.chmod(_cd, 0)
    try:
        for _what, _fn in (("status", S.credential_status), ("remove", S.credential_remove)):
            try:
                _fn(lin, cfg_lin, SLOT)
                _got = "no error"
            except S.NodeError as e:
                _got = (e.code, e.detail.get("reason"))
            except Exception as e:  # noqa: BLE001 - an unclassified error is a named failure, not a crash (QE O4)
                _got = "unclassified %s" % type(e).__name__
            C.check("%s: Linux without root on a root-only dir: credential_unavailable/permission_denied (S-4)" % _what,
                    _got, ("credential_unavailable", "permission_denied"))
    finally:
        os.chmod(_cd, 0o700)
    C.check("  the slot is untouched (S-4)", os.path.exists(lin.credential_file(SLOT)), True)
    os.unlink(lin.credential_file(SLOT))
fr = FakeRunner()
C.check("remove: macOS", S.credential_remove(mac, cfg, SLOT, runner=fr)["removed"], True)
C.check("remove: macOS argv", fr.calls[0]["argv"],
        ["/usr/bin/security", "delete-generic-password", "-s", "dev.wellforge.node", "-a", SLOT, "/Library/Keychains/System.keychain"])
C.check("remove: macOS absent", S.credential_remove(mac, cfg, SLOT, runner=FakeRunner(present=False))["removed"], False)
C.raises("remove: a malformed name", "slot_refused", lambda: S.credential_remove(mac, cfg, "bad name", runner=FakeRunner()))
if os.geteuid() != 0:
    C.raises("set without an injected runner needs root", "not_root",
             lambda: S.credential_set(mac, cfg, SLOT, read_value=lambda n: VAL))

# ── leak scan (plan §5.3 row 3) ──────────────────────────────────────────────────────────────────────────
import base64  # noqa: E402
import binascii  # noqa: E402

pv = P.synthetic_value()
C.true("synthetic value shape", pv.startswith("wf-synthetic-") and len(pv) > 40)
C.check("leak scan: clean blob", P.leak_scan(pv, [b"nothing here", ("ps", "pid command")]), [])
for k in range(3):
    pre = b"Q" * k
    enc = base64.b64encode(b"prefix:" + pre + pv.encode() + b":suffix")
    found = P.leak_scan(pv, [enc])
    C.true("leak scan: base64 found at alignment %d" % k, any(f["form"] == "base64" for f in found))
    enc = base64.urlsafe_b64encode(b"\xfb\xff" + pre + pv.encode())
    C.true("leak scan: base64url found at alignment %d" % k, any(f["form"] in ("base64", "base64url")
                                                                  for f in P.leak_scan(pv, [enc])))
C.check("leak scan: raw", [f["form"] for f in P.leak_scan(pv, [b"x=" + pv.encode()])], ["raw"])
C.check("leak scan: hex", [f["form"] for f in P.leak_scan(pv, [binascii.hexlify(pv.encode())])], ["hex"])
C.check("leak scan: HEX", [f["form"] for f in P.leak_scan(pv, [binascii.hexlify(pv.encode()).upper()])], ["HEX"])
tree = os.path.join(ROOT, "tree")
os.makedirs(os.path.join(tree, "a", "b"))
with open(os.path.join(tree, "a", "b", "log"), "wb") as f:
    f.write(b"z" * ((1 << 20) - 5) + pv.encode() + b"tail")       # straddles the 1 MiB chunk boundary
with open(os.path.join(tree, "clean"), "wb") as f:
    f.write(b"clean")
os.symlink("/target/" + pv, os.path.join(tree, "link"))
found = P.leak_scan(pv, [tree])
C.check("leak scan: a value across a chunk boundary is found once, at its offset",
        [(f["form"], f["offset"]) for f in found if f["source"].endswith("log")], [("raw", (1 << 20) - 5)])
C.true("leak scan: a symlink target is scanned", any(f["source"].endswith("link (link)") for f in found))
C.true("leak scan: no finding carries the value", all(pv not in repr(f) for f in found))
C.check("leak scan: an unreadable path is unscanned, not clean",
        [f["form"] for f in P.leak_scan(pv, [os.path.join(ROOT, "missing")])], ["unscanned"])
C.raises_exc("leak scan: a short value is refused (false positives)", ValueError, lambda: P.leak_scan("short", [b""]))

# ── the §5.3 table with injected host actions (nothing is run) ──────────────────────────────────────────
planted = P.synthetic_value()


def proof_world(*, deny=True, leak_ps=False, refuse=True, dyld=True, digest_ok=True):
    calls = []

    def runner(argv, *, input=None, timeout=None, max_out=None, new_session=True):
        calls.append(list(argv))
        if argv[0] == "/bin/ps":
            return S.Result(0, b"1 /sbin/launchd\n" + (pv.encode() if leak_ps else b""), b"", False, False)
        if "find-generic-password" in argv:
            return S.Result(44 if deny else 0, b"" if deny else pv.encode() + b"\n", b"denied" if deny else b"", False, False)
        return S.Result(0, b"", b"", False, False)
    status = {"phase": "ready", "proof": {"sha256": P.sha256_hex(pv if digest_ok else planted)}}
    rep = P.keychain_report(
        value=pv, planted_value=planted, runner=runner, read_status=lambda: status,
        run_case=lambda case: {"status": {"phase": "refused" if refuse else "ready", "code": "credential_unavailable"},
                               "elapsed_s": 3.0},
        run_hostile=lambda: {"dyld_refused": dyld, "status": status},
        service_user="_wellforge", operator="operator", operator_uid=501, leak_paths=[tree + "/clean"],
        clock=iter(range(0, 1000)).__next__, sleep=lambda s: None)
    return rep, calls


rep, calls = proof_world()
C.check("proof: every row passes in a conforming world", [(r["requirement"], r["result"]) for r in rep["rows"]],
        [("no_gui_tty_or_authorization", "pass"), ("unauthorized_caller_denied", "pass"), ("no_leak", "pass"),
         ("explicit_failure", "pass"), ("no_redirection", "pass")])
C.check("proof: overall pass", (rep["result"], rep["slot"]), ("pass", "WELLFORGE_PROOF_TOKEN"))
C.true("proof: the report never holds the value", pv not in repr(rep))
C.true("proof: probes run as both identities through sudo -n, and via launchctl asuser",
       ["/usr/bin/sudo", "-n", "-u", "_wellforge"] == calls[1][:4] and ["/usr/bin/sudo", "-n", "-u", "operator"] == calls[2][:4]
       and calls[3][:3] == ["/bin/launchctl", "asuser", "501"])
C.check("proof: kickstart argv", calls[0], ["/bin/launchctl", "kickstart", "-k", "system/dev.wellforge.node"])
rep, _ = proof_world(deny=False)
C.check("proof: an unauthorized caller that reads the value fails row 2 and stops the mechanism",
        (rep["rows"][1]["result"], rep["result"], rep["next"].startswith("stop")), ("fail", "fail", True))
C.true("proof: even then the report holds no value", pv not in repr(rep))
C.check("proof: a value in a ps snapshot fails the leak row", proof_world(leak_ps=True)[0]["rows"][2]["result"], "fail")
C.check("proof: a failure case that does not refuse fails row 4", proof_world(refuse=False)[0]["rows"][3]["result"], "fail")
C.check("proof: DYLD_* not refused fails row 5", proof_world(dyld=False)[0]["rows"][4]["result"], "fail")
r5 = proof_world(digest_ok=False)[0]
C.check("proof: the planted value delivered fails rows 1 and 5", (r5["rows"][0]["result"], r5["rows"][4]["result"]), ("fail", "fail"))

T.cleanup(ROOT)
C.done()
