"""Credential slots, the hand-off payload, the in-memory `Vault`, the credential CLI and the bounded runner (WF-008B
specs/20261211-autonomous-deployment/plan.md §5.1, §5.2 steps 3-4, §5.4, §5.5; ADR 20261207-credential-delivery-and-resolver).

A value lives in process memory only (best effort: Python cannot wipe a `str`). It never reaches argv, an environment,
a log line, an error, a repr, a status file or the store: every error is `credential_unavailable` (or `slot_refused`)
naming SLOTS only. The conventions are WF-008A `credentials.Prepared`'s: no repr, no pickling, no iteration and no dict
conversion of values.

- `encode_payload` / `decode_payload`: the versioned framing the macOS bootstrap writes into the hand-off pipe.
- `Vault`: filled once at service start (from that pipe, or from systemd's `$CREDENTIALS_DIRECTORY`), never consumed:
  every attempt gets either a read-only mapping for WF-008A `credentials.prepare(environ=...)` (`env:` grants) or a fresh
  pipe per grant (`fd:` grants).
- `credential_set/remove/status`: the administrator CLI (§5.5). The value travels on the child's stdin, never in argv (N6).
- `run_bounded`: the one way this package spawns a fixed system binary: `env={}`, no controlling TTY, bounded time and
  output.

Standard library only. The macOS bootstrap (root) imports this module: keep its imports minimal; `getpass` and the WF-008A
name rules (via `config.slot_problem`) are loaded lazily.
"""
from __future__ import annotations

import errno
import os
import select
import signal
import stat
import subprocess
import threading
import time
from collections import namedtuple

from . import config as CF
from .errors import NodeError
from .layout import KEYCHAIN_SERVICE, SECURITY_BIN, SYSTEM_KEYCHAIN, SYSTEMD_CREDS_BIN, systemd_credential_id

FRAMING = b"wellforge-node-credentials/1"
MAX_VALUE = 16 * 1024                     # per value, UTF-8 bytes (WF-008A MAX_VALUE)
MAX_TOTAL = 64 * 1024                     # all values together (WF-008A MAX_PAYLOAD)
MAX_SLOTS = CF.MAX_SLOTS
# header + count line + per slot "<NAME> <len>\n" and the value's trailing "\n", + the values
MAX_FRAME = len(FRAMING) + 1 + 3 + MAX_SLOTS * (64 + 1 + 5 + 1 + 1) + MAX_TOTAL
CLI_TIMEOUT = 10.0

_ACTION = "store the slot with `forge-node credential set <NAME>` (root), then restart the service"
# `security` stderr classes (plan §5.2 step 3). Only these strings are inspected; stderr is never echoed.
_NOT_FOUND = (b"could not be found", b"-25300")
_NO_INTERACTION = (b"User interaction is not allowed", b"-25308")
SECURITY_NOT_FOUND_EXIT = 44              # errSecItemNotFound as `security` reports it
PERMANENT = ("not_found", "interaction_not_allowed")

Result = namedtuple("Result", "returncode stdout stderr timed_out overflow")


def _unavailable(message, *, slots=(), reason, code="credential_unavailable"):
    return NodeError(code, message, _ACTION, {"slots": sorted(slots), "reason": reason})


def _names(names):
    if isinstance(names, (str, bytes)) or not isinstance(names, (tuple, list, set, frozenset)):
        raise TypeError("slot names are a collection of names, not one string")
    out = tuple(names)
    if len(set(out)) != len(out) or len(out) > MAX_SLOTS:
        raise _unavailable("the slot list is duplicated or too long", reason="bad_slots")
    for n in out:
        if not isinstance(n, str) or CF.slot_problem(n):
            raise _unavailable("slot %s is not a valid credential slot" % (n if isinstance(n, str) else "?"),
                               slots=[n] if isinstance(n, str) else [], reason="bad_slot")
    return out


def value_problem(v):
    """None, or why `v` cannot be a credential value: `not_text`, `empty`, `nul`, `not_utf8`, `too_large`."""
    if not isinstance(v, str):
        return "not_text"
    if not v:
        return "empty"
    if "\0" in v:
        return "nul"
    try:
        n = len(v.encode("utf-8"))
    except UnicodeEncodeError:
        return "not_utf8"
    return "too_large" if n > MAX_VALUE else None


def decode_value(raw, name):
    """A value from bytes a source produced, or `credential_unavailable` naming `name`."""
    try:
        v = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _unavailable("the value of slot %s is not UTF-8 text" % name, slots=[name], reason="not_utf8") from None
    why = value_problem(v)
    if why:
        raise _unavailable("the value of slot %s is refused (%s)" % (name, why), slots=[name], reason=why)
    return v


# ── payload framing (plan §5.2 step 4) ─────────────────────────────────────────────────────────────────
# wellforge-node-credentials/1\n<count>\n then per slot, sorted: <NAME> <byte length>\n<value>\n. Length-prefixed, so a
# value is never parsed; exactly the declared names, each once.
def encode_payload(values):
    if not isinstance(values, dict):
        raise TypeError("values are a dict of slot name -> value")
    names = _names(tuple(values))
    parts, total = [FRAMING, b"\n", b"%d\n" % len(names)], 0
    for name in sorted(names):
        why = value_problem(values[name])
        if why:
            raise _unavailable("the value of slot %s is refused (%s)" % (name, why), slots=[name], reason=why)
        raw = values[name].encode("utf-8")
        total += len(raw)
        parts += [name.encode("ascii"), b" %d\n" % len(raw), raw, b"\n"]
    if total > MAX_TOTAL:
        raise _unavailable("the slot values exceed %d bytes together" % MAX_TOTAL, slots=names, reason="too_large")
    return b"".join(parts)


def _malformed(names, why):
    return _unavailable("the credential hand-off is malformed (%s)" % why, slots=names, reason="malformed")


def _int(field, hi):
    if not field.isdigit() or (len(field) > 1 and field[:1] == b"0") or len(field) > len(str(hi)):
        return None
    n = int(field)
    return n if n <= hi else None


def decode_payload(data, *, names):
    """{name: value} for EXACTLY `names`, or `credential_unavailable` naming slots only."""
    names = _names(names)
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("the payload is bytes")
    data = bytes(data)
    if len(data) > MAX_FRAME:
        raise _unavailable("the credential hand-off exceeds %d bytes" % MAX_FRAME, slots=names, reason="too_large")
    head, nl, rest = data.partition(b"\n")
    if not nl or head != FRAMING:
        raise _malformed(names, "unknown framing")
    count_field, nl, rest = rest.partition(b"\n")
    count = _int(count_field, MAX_SLOTS)
    if not nl or count is None:
        raise _malformed(names, "bad count")
    out, total = {}, 0
    for _ in range(count):
        line, nl, rest = rest.partition(b"\n")
        name_b, sp, len_field = line.partition(b" ")
        size = _int(len_field, MAX_VALUE)
        try:
            name = name_b.decode("ascii")
        except UnicodeDecodeError:
            name = None
        if not (nl and sp and size) or name not in names:
            raise _malformed(names, "bad entry or undeclared slot")
        if name in out:
            raise _malformed(names, "slot given twice")
        if len(rest) < size + 1 or rest[size:size + 1] != b"\n":
            raise _malformed([name], "truncated value")
        out[name] = decode_value(rest[:size], name)
        total += size
        rest = rest[size + 1:]
    if rest:
        raise _malformed(names, "trailing bytes")
    if total > MAX_TOTAL:
        raise _unavailable("the slot values exceed %d bytes together" % MAX_TOTAL, slots=names, reason="too_large")
    missing = set(names) - set(out)
    if missing:
        raise _unavailable("the hand-off lacks slot(s) %s" % ", ".join(sorted(missing)), slots=missing, reason="missing")
    return out


# ── bounded descriptor I/O ───────────────────────────────────────────────────────────────────────────
def _read_bounded(fd, limit, deadline, names):
    chunks, total = [], 0
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise _unavailable("the credential hand-off did not reach EOF in time", slots=names, reason="timeout")
        try:
            ready, _, _ = select.select([fd], [], [], left)
            if not ready:
                continue
            chunk = os.read(fd, limit + 1 - total)
        except OSError:
            raise _unavailable("the credential hand-off could not be read", slots=names, reason="read_failed") from None
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        total += len(chunk)
        if total > limit:
            raise _unavailable("the credential hand-off exceeds %d bytes" % limit, slots=names, reason="too_large")


def _write_bounded(fd, data, deadline):
    """The `open_fd` writer thread: write `data`, then close. A reader that never reads or went away only ends the
    thread (deadline, EPIPE); it never raises, logs or blocks past `deadline`."""
    view = memoryview(data)
    try:
        while view:
            left = deadline - time.monotonic()
            if left <= 0:
                return
            _, ready, _ = select.select([], [fd], [], left)
            if not ready:
                continue
            try:
                view = view[os.write(fd, view):]
            except BlockingIOError:
                continue
    except OSError:
        return
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


# ── the Vault (plan §5.4) ────────────────────────────────────────────────────────────────────────────
class VaultEnviron:
    """A read-only view of some Vault slots, keyed by slot name, for WF-008A `credentials.prepare(environ=...)` with
    `NAME=env:NAME` grants (its Resolver calls only `.get`). Like the Vault: no repr of values, not iterable, not picklable,
    not convertible to a dict."""
    __slots__ = ("_values",)

    def __init__(self, values):
        self._values = values

    def get(self, key, default=None):
        return self._values.get(key, default)

    def __getitem__(self, key):
        return self._values[key]

    def __contains__(self, key):
        return key in self._values

    def __len__(self):
        return len(self._values)

    @property
    def names(self):
        return tuple(self._values)

    def __repr__(self):
        return "VaultEnviron(%s)" % ", ".join(self._values)

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("a VaultEnviron holds credential values: it is not picklable")

    def __iter__(self):
        raise TypeError("a VaultEnviron holds credential values: it is not iterable")

    keys = None                          # with __iter__ raising: dict(view) is a TypeError, not a copy of the values


class Vault:
    """Slot values in process memory, read once at service start and never consumed (N attempts each get the value).
    `missing()` names declared slots that were not loaded (Linux, `missing_ok`): never a value, never a refusal by itself."""
    __slots__ = ("_values", "_missing")  # no __dict__: vars(vault) cannot list the values

    def __init__(self, values, missing=()):
        if not isinstance(values, dict):
            raise TypeError("a Vault is built from a dict; use a Vault.from_* constructor")
        names = _names(tuple(values))
        for n in names:
            why = value_problem(values[n])
            if why:
                raise _unavailable("the value of slot %s is refused (%s)" % (n, why), slots=[n], reason=why)
        self._values = {n: values[n] for n in sorted(names)}
        self._missing = tuple(sorted(set(missing) - set(names)))

    def missing(self):
        return self._missing

    @classmethod
    def empty(cls):
        return cls({})

    @classmethod
    def from_fd(cls, fd, *, names, timeout=10.0):
        """Read the bootstrap's framed payload from `fd` to EOF (bounded in time and size), then close `fd`, always.
        A terminal is refused: nothing is ever read interactively."""
        names = _names(names)
        try:
            try:
                st = os.fstat(fd)
            except (OSError, TypeError, ValueError):
                raise _unavailable("the credential descriptor is not open", slots=names, reason="bad_fd") from None
            if os.isatty(fd):
                raise _unavailable("the credential descriptor is a terminal", slots=names, reason="tty")
            if stat.S_ISDIR(st.st_mode):
                raise _unavailable("the credential descriptor is a directory", slots=names, reason="bad_fd")
            data = _read_bounded(fd, MAX_FRAME, time.monotonic() + float(timeout), names)
        finally:
            try:
                os.close(fd)
            except (OSError, TypeError):
                pass
        return cls(decode_payload(data, names=names))

    @classmethod
    def from_credentials_directory(cls, path, *, names, missing_ok=False):
        """Linux: systemd's `$CREDENTIALS_DIRECTORY/wellforge_<NAME>.cred` (`LoadCredentialEncrypted=wellforge:<dir>`, the
        whole credentials directory; `layout.systemd_credential_id`). Only the declared names are read; each must be a
        regular file (no symlink), bounded; the content is the value exactly as `credential set` encrypted it.
        `missing_ok` (the node service, WF-008C): a declared slot that systemd did not load (not stored, or removed) is
        left out and named by `missing()`, instead of refusing every slot; a file that is present but unusable still
        refuses."""
        names = _names(names)
        if not names:
            return cls.empty()
        if missing_ok and path is None:
            return cls({}, missing=names)          # systemd loaded nothing at all (an empty credentials directory)
        if not isinstance(path, str) or not os.path.isabs(path):
            raise _unavailable("no credentials directory was provided by the service manager", slots=names,
                               reason="no_credentials_directory")
        try:
            dfd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except OSError as e:
            # systemd (255, observed on the WF-008C diagnostic guest) sets $CREDENTIALS_DIRECTORY even when it loaded nothing
            # (every slot removed) and does not create the directory: that is "nothing loaded", not an unreadable vault.
            # Any other error, and an absent directory without missing_ok, still refuses.
            if missing_ok and e.errno == errno.ENOENT:
                return cls({}, missing=names)
            raise _unavailable("the credentials directory cannot be opened", slots=names, reason="unreadable") from None
        values, missing = {}, []
        try:
            for name in names:
                try:
                    fd = os.open(systemd_credential_id(name), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                                 dir_fd=dfd)
                except OSError as e:
                    if e.errno == errno.ENOENT:
                        missing.append(name)
                        continue
                    why = "symlink" if e.errno in (errno.ELOOP, errno.EMLINK) else "unreadable"
                    raise _unavailable("slot %s cannot be read (%s)" % (name, why), slots=[name], reason=why) from None
                try:
                    st = os.fstat(fd)
                    if not stat.S_ISREG(st.st_mode):
                        raise _unavailable("slot %s is not a regular file" % name, slots=[name], reason="not_regular")
                    if st.st_size > MAX_VALUE:
                        raise _unavailable("slot %s exceeds %d bytes" % (name, MAX_VALUE), slots=[name], reason="too_large")
                    raw = _read_bounded(fd, MAX_VALUE, time.monotonic() + 10.0, [name])
                finally:
                    os.close(fd)
                values[name] = decode_value(raw, name)
        finally:
            os.close(dfd)
        if missing and not missing_ok:
            raise _unavailable("slot(s) %s were not loaded by the service manager" % ", ".join(missing), slots=missing,
                               reason="missing")
        if sum(len(v.encode("utf-8")) for v in values.values()) > MAX_TOTAL:
            raise _unavailable("the slot values exceed %d bytes together" % MAX_TOTAL, slots=names, reason="too_large")
        return cls(values, missing=missing)

    def names(self):
        return tuple(self._values)

    def __len__(self):
        return len(self._values)

    def __contains__(self, name):
        return name in self._values

    def _require(self, names):
        missing = [n for n in names if n not in self._values]
        if missing:
            raise _unavailable("slot(s) %s are not loaded" % ", ".join(missing), slots=missing, reason="not_loaded")

    def environ(self, names):
        """A read-only mapping of exactly `names` (each must be loaded). The Vault keeps its values."""
        names = _names(names)
        self._require(names)
        return VaultEnviron({n: self._values[n] for n in names})

    def open_fd(self, name, *, timeout=10.0):
        """A fresh pipe per call: returns the read end (close-on-exec; pass it with `pass_fds`). A daemon thread writes
        `value + "\\n"` and closes the write end, bounded by `timeout`. The Vault is not consumed."""
        self._require([name])
        data = (self._values[name] + "\n").encode("utf-8")
        r, w = os.pipe()
        try:
            os.set_blocking(w, False)
            threading.Thread(target=_write_bounded, args=(w, data, time.monotonic() + float(timeout)),
                             name="wellforge-vault-writer", daemon=True).start()
        except BaseException:
            os.close(r)
            os.close(w)
            raise
        return r

    def __repr__(self):
        return "Vault(%s)" % ", ".join(self._values)

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("a Vault holds credential values: it is not picklable")

    def __iter__(self):
        raise TypeError("a Vault holds credential values: it is not iterable")

    keys = None


# ── the bounded runner ───────────────────────────────────────────────────────────────────────────────
def run_bounded(argv, *, input=None, timeout=10.0, max_out=MAX_VALUE + 2, max_err=4096, new_session=True):
    """Run a fixed absolute binary: `env={}`, cwd `/`, umask 077, every other descriptor closed, stdin `/dev/null`
    unless `input` (bytes) is fed, a new session (no controlling TTY, so nothing can prompt on one). stdout over `max_out`
    kills the process group (`overflow`); stderr beyond `max_err` is dropped. `timed_out` after `timeout` (the group is
    killed). A spawn failure is `returncode=None`. Never raises for the child's behaviour."""
    if not argv or not os.path.isabs(argv[0]):
        raise ValueError("run_bounded runs a fixed absolute binary")
    try:
        p = subprocess.Popen(list(argv), stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={}, cwd="/", close_fds=True,
                             start_new_session=new_session, umask=0o077)
    except OSError:
        return Result(None, b"", b"", False, False)
    deadline = time.monotonic() + float(timeout)
    out, err, timed_out, overflow = [], [], False, False
    n_out = n_err = 0
    pending = memoryview(input) if input is not None else None
    readers = {p.stdout.fileno(): "out", p.stderr.fileno(): "err"}
    writer = p.stdin.fileno() if p.stdin else None
    if writer is not None:
        os.set_blocking(writer, False)
        if not pending:
            p.stdin.close()
            writer = None

    def kill():
        try:
            if new_session:
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
        except OSError:
            pass
    try:
        while readers or writer is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                timed_out = True
                kill()
                break
            rl, wl, _ = select.select(list(readers), [writer] if writer is not None else [], [], left)
            if wl:
                try:
                    pending = pending[os.write(writer, pending):]
                except BlockingIOError:
                    pass
                except OSError:              # the child closed its stdin: stop feeding
                    pending = None
                if not pending:
                    p.stdin.close()
                    writer = None
            for fd in rl:
                chunk = os.read(fd, 65536)
                if not chunk:
                    del readers[fd]
                elif readers[fd] == "out":
                    out.append(chunk)
                    n_out += len(chunk)
                    if n_out > max_out:
                        overflow = True
                        kill()
                        readers.clear()
                        if writer is not None:
                            p.stdin.close()
                            writer = None
                        break
                elif n_err < max_err:
                    err.append(chunk[:max_err - n_err])
                    n_err += len(err[-1])
        try:
            rc = p.wait(max(deadline - time.monotonic(), 0.5))
        except subprocess.TimeoutExpired:
            timed_out = True
            kill()
            rc = p.wait()
    finally:
        for f in (p.stdin, p.stdout, p.stderr):
            try:
                if f:
                    f.close()
            except OSError:
                pass
    return Result(None if (timed_out or overflow) else rc, b"".join(out), b"".join(err), timed_out, overflow)


def classify_security(returncode, stderr):
    """`not_found`, `interaction_not_allowed` (both permanent) or `other` (transient: securityd may not be ready, N3)."""
    if returncode == SECURITY_NOT_FOUND_EXIT or any(s in stderr for s in _NOT_FOUND):
        return "not_found"
    if any(s in stderr for s in _NO_INTERACTION):
        return "interaction_not_allowed"
    return "other"


def find_argv(name):
    """The bootstrap's fixed retrieval command (plan §5.2 step 3): binary, service, keychain all constants; the value
    comes back on stdout, never in argv."""
    return [SECURITY_BIN, "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", name, "-w", SYSTEM_KEYCHAIN]


# ── the administrator CLI (plan §5.5) ─────────────────────────────────────────────────────────────────
def _root_runner(argv, **kw):
    if os.geteuid() != 0:
        raise NodeError("not_root", "credential management needs root", "run it with sudo")
    return run_bounded(argv, **kw)


def _read_value_default(name):
    import sys
    if not sys.stdin.isatty():
        raw = sys.stdin.buffer.read(MAX_VALUE + 3)
        raw = raw[:-2] if raw.endswith(b"\r\n") else raw[:-1] if raw.endswith(b"\n") else raw
        return decode_value(raw, name)
    import getpass
    return getpass.getpass("value for slot %s (not echoed): " % name)


def _declared(cfg, name):
    why = CF.slot_problem(name) if isinstance(name, str) else "malformed_name"
    if why:
        raise NodeError("slot_refused", "credential slot %s is refused (%s)" % (name, why),
                        "declare an organizational credential such as ANTHROPIC_API_KEY", {"slot": name, "reason": why})
    if name not in CF.slot_names(cfg):
        raise NodeError("slot_refused", "credential slot %s is not declared in the deployment configuration" % name,
                        "declare the slot at install time", {"slot": name, "reason": "undeclared"})


def _named(name):
    from forgeworker import credentials as CR
    why = CR.name_problem(name)
    if why:
        raise NodeError("slot_refused", "not a credential slot name (%s)" % why, "use a declared slot name",
                        {"reason": why})


def _fail(name, what, r):
    reason = "timeout" if r.timed_out else ("spawn_failed" if r.returncode is None else classify_security(r.returncode, r.stderr))
    return _unavailable("%s for slot %s failed (%s)" % (what, name, reason), slots=[name], reason=reason)


def _keychain_present(name, run):
    r = run([SECURITY_BIN, "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", name, SYSTEM_KEYCHAIN],
            input=None, timeout=CLI_TIMEOUT, max_out=65536)        # attributes only: no -w, no -g
    if r.returncode == 0:
        return True
    if r.returncode is not None and classify_security(r.returncode, r.stderr) == "not_found":
        return False
    raise _fail(name, "the keychain lookup", r)


def add_keychain_item(name, value, *, trusted, runner, timeout=CLI_TIMEOUT):
    """`security add-generic-password` for the WellForge service item `name`, with `-w` LAST so `security` prompts and
    reads the value and its confirmation from stdin (a new session: no controlling TTY). The ONE place that builds this
    argv and stdin; `trusted` is the ACL's application list (`/usr/bin/security`, or "" for the proof's no-application
    case). The value never enters argv (N6). Returns the runner's Result; the caller checks presence."""
    line = (value + "\n").encode("utf-8")
    return runner([SECURITY_BIN, "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", name, "-T", trusted, "-w"],
                  input=line + line, timeout=timeout, new_session=True)


def keychain_present(name, runner):
    """Whether the System keychain holds the WellForge item `name` (attributes only, never the value)."""
    return _keychain_present(name, runner)


def credential_set(layout, cfg, name, *, runner=None, read_value=None):
    """Store a declared slot's value (root). macOS: `security add-generic-password` in a new session with `-w` last, so it
    prompts and reads the value and its confirmation from stdin; the item is then looked up in the System keychain.
    Linux: `systemd-creds encrypt` reading stdin. The value never enters argv, not even as a fallback (N6)."""
    _declared(cfg, name)
    value = (read_value or _read_value_default)(name)
    why = value_problem(value) or ("newline" if isinstance(value, str) and ("\n" in value or "\r" in value) else None)
    if why:
        raise _unavailable("the value for slot %s is refused (%s)" % (name, why), slots=[name], reason=why)
    run = runner or _root_runner
    if layout.platform == "darwin":
        r = add_keychain_item(name, value, trusted=SECURITY_BIN, runner=run)
        if r.returncode != 0:
            raise _fail(name, "storing the value", r)
        if not _keychain_present(name, run):
            raise _unavailable("slot %s is not in %s after storing it (the item went to another keychain)"
                               % (name, SYSTEM_KEYCHAIN), slots=[name], reason="not_in_system_keychain")
    else:
        r = run([SYSTEMD_CREDS_BIN, "encrypt", "--name=" + systemd_credential_id(name), "-", layout.credential_file(name)],
                input=value.encode("utf-8"), timeout=CLI_TIMEOUT, new_session=True)
        if r.returncode != 0 or not _file_present(layout, name):
            raise _fail(name, "encrypting the value", r)
    return {"slot": name, "state": "present"}


def _file_present(layout, name):
    try:
        return stat.S_ISREG(os.lstat(layout.credential_file(name)).st_mode)
    except PermissionError:
        raise _denied(name) from None
    except OSError:
        return False


def _denied(name):
    # the credentials directory is root 0700: without root a slot can be neither seen nor removed, never reported absent
    return _unavailable("slot %s cannot be read without root (the credentials directory is root-only); run it with sudo"
                        % name, slots=[name], reason="permission_denied")


def credential_remove(layout, cfg, name, *, runner=None, read_value=None):
    _named(name)
    run = runner or _root_runner
    if layout.platform == "darwin":
        r = run([SECURITY_BIN, "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", name, SYSTEM_KEYCHAIN],
                input=None, timeout=CLI_TIMEOUT, max_out=65536)
        if r.returncode == 0:
            return {"slot": name, "state": "absent", "removed": True}
        if r.returncode is not None and classify_security(r.returncode, r.stderr) == "not_found":
            return {"slot": name, "state": "absent", "removed": False}
        raise _fail(name, "removing the value", r)
    try:
        os.unlink(layout.credential_file(name))
        return {"slot": name, "state": "absent", "removed": True}
    except FileNotFoundError:
        return {"slot": name, "state": "absent", "removed": False}
    except PermissionError:
        raise _denied(name) from None


def credential_status(layout, cfg, name, *, runner=None, read_value=None):
    """`present` or `absent`, nothing else (never the value, its length or a hash)."""
    _named(name)
    if layout.platform == "darwin":
        present = _keychain_present(name, runner or _root_runner)
    else:
        present = _file_present(layout, name)
    return {"slot": name, "state": "present" if present else "absent",
            "declared": name in CF.slot_names(cfg)}
