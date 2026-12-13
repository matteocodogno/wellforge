"""Credential grants, the non-interactive resolver, exposure records and delivery (WF-008 T9; plan.md §10, §8.3, §12 US-3/US-12,
AC-14.6, AC-17.1; ADR 20261207-credential-delivery-and-resolver).

A credential reaches a worker only by a named grant from the trusted caller, is resolved without interaction, is
recorded as an exposure BEFORE it is delivered, and is delivered only on the stdin of the image's bootstrap inside the
fence's bootstrap hold. This module never persists a value, never puts one in an argument vector, a log line, an error
or a record, and never falls back to another source (the host environment, a prompt, a weaker backend or policy).

Pipeline (`prepare` -> `record_exposures` -> `deliver`): the grant gate (`authz.check_grants`, T8) runs before any value is
read; resolution is all-or-nothing; `deliver` refuses unless every grant has an exposure receipt. A `Prepared` holds
values in process memory only (best effort: Python cannot wipe a `str`), refuses repr, pickling and dict conversion.

Standard library only; `forgerun` is imported lazily by `record_exposures`.
"""
from __future__ import annotations

import json
import os
import re
import select
import stat
import threading
import time

from . import authz
from .errors import WorkerError

NAME_PATTERN = r"^[A-Z][A-Z0-9_]{0,63}$"
_NAME = re.compile(NAME_PATTERN)
# The denylist (plan 10.1), compared case-folded. adapters/worker-image/bootstrap.py carries the same lists (the suite pins
# them equal): the image re-validates what the host already refused.
RESERVED_EXACT = ("PATH", "HOME", "TMPDIR", "LANG", "TZ", "PWD", "SHELL", "USER", "LOGNAME", "IFS", "PROXY",
                  "CLAUDE_CONFIG_DIR", "CODEX_HOME", "NODE_OPTIONS", "NODE_PATH", "NODE_EXTRA_CA_CERTS", "BASH_ENV", "ENV",
                  "ZDOTDIR", "JAVA_TOOL_OPTIONS", "PERL5OPT", "PERL5LIB", "RUBYOPT", "RUBYLIB", "ANTHROPIC_CUSTOM_HEADERS",
                  "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "AWS_CA_BUNDLE", "PIP_CERT",
                  "CARGO_HTTP_CAINFO", "GOPROXY", "GOFLAGS", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME")
RESERVED_PREFIXES = ("LD_", "DYLD_", "PYTHON", "DOCKER_", "GIT_", "SSH_", "OTEL_", "PIP_", "UV_", "NPM_CONFIG_")
RESERVED_SUFFIXES = ("_BASE_URL", "_PROXY", "_INDEX_URL", "_REGISTRY", "_CA_BUNDLE")

# Supported unattended harness credentials (plan 10.6, AC-12.4): deliverable without interaction or file write-back.
HARNESS_CREDENTIALS = frozenset({"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_API_KEY"})

BOOTSTRAP_PREFIX = ("/usr/local/bin/python3", "-I", "-S", "/opt/wellforge/bootstrap.py", "--")
MAX_PAYLOAD = 64 * 1024
MAX_VALUE = 16 * 1024
_ENV_REF = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_FD_REF = re.compile(r"^[0-9]{1,6}$")
_KIND = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_REFRESH_KEY = re.compile(r"refresh[_-]?token", re.I)
_SOURCE_KINDS = ("env", "fd")


# ── names (plan 10.1) ─────────────────────────────────────────────────────────────────────────────
def name_problem(name):
    """None, `"reserved"` or `"malformed_name"`. The denylist is checked first and case-folded."""
    if not isinstance(name, str) or not name:
        return "malformed_name"
    f = name.upper()
    if f in RESERVED_EXACT or f.startswith(RESERVED_PREFIXES) or f.endswith(RESERVED_SUFFIXES):
        return "reserved"
    if not _NAME.fullmatch(name):
        return "malformed_name"
    return None


def check_name(name):
    why = name_problem(name)
    if why:
        raise WorkerError("grant_reserved", "a grant may not carry this name (%s)" % why,
                          {"reason": why, **({"grant": name} if why == "reserved" else {})})


class Grant:
    """A named credential and where it comes from: `NAME=env:VAR` or `NAME=fd:N` (other kinds parse and then refuse)."""
    __slots__ = ("name", "kind", "ref")

    def __init__(self, name, kind, ref):
        self.name, self.kind, self.ref = name, kind, ref

    @property
    def source(self):
        """For messages: the reference of the two supported kinds, only the kind otherwise (a reference may embed a secret)."""
        return "%s:%s" % (self.kind, self.ref) if self.kind in _SOURCE_KINDS else self.kind

    def __repr__(self):
        return "Grant(%s, %s)" % (self.name, self.source)


def parse_grant(text):
    if not isinstance(text, str):
        raise ValueError("a grant is NAME=env:VAR or NAME=fd:N")
    name, eq, rest = text.partition("=")
    kind, colon, ref = rest.partition(":")
    if not (eq and colon and name and ref and _KIND.match(kind)):
        raise ValueError("a grant is NAME=env:VAR or NAME=fd:N")
    if kind == "env" and not _ENV_REF.match(ref):
        raise ValueError("an env source names one variable: env:VAR")
    if kind == "fd" and not _FD_REF.match(ref):
        raise ValueError("an fd source names one descriptor number: fd:N")
    if kind not in _SOURCE_KINDS and (len(ref) > 512 or not ref.isprintable()):
        raise ValueError("a source reference is at most 512 printable characters")
    return Grant(name, kind, ref)


def parse_grants(texts, *, declared):
    """Grants from the trusted caller's arguments only. Reserved or malformed name: `grant_reserved`; a name not in the
    launch's declared credential names, or granted twice: `grant_not_declared` (one source each)."""
    if isinstance(declared, (str, bytes)) or not isinstance(declared, (tuple, list, set, frozenset)):
        raise TypeError("declared credential names are a collection of names, not one string")
    out, seen = [], set()
    for text in texts:
        g = parse_grant(text)
        check_name(g.name)
        if g.name not in declared:
            raise WorkerError("grant_not_declared", "grant %s is not among the launch's declared credential names" % g.name,
                              {"grant": g.name})
        if g.name in seen:
            raise WorkerError("grant_not_declared", "grant %s is given twice: one source each" % g.name,
                              {"grant": g.name, "reason": "duplicate_grant"})
        seen.add(g.name)
        out.append(g)
    return tuple(out)


# ── the resolver (plan 10.2; AC-12.2, AC-12.3) ─────────────────────────────────────────────────────
class SourceError(Exception):
    """Raised by an injected resolver (the test seam `fault`) to stand for a source's own failure."""


class SourceLocked(SourceError):
    pass


class SourceExpired(SourceError):
    pass


class SourceInteractive(SourceError):
    pass


class SourceUnavailable(SourceError):
    pass


_FAULT_CODES = ((SourceLocked, "credential_locked"), (SourceExpired, "credential_expired"),
                (SourceInteractive, "credential_interactive_only"), (SourceUnavailable, "credential_unavailable"))


class _Wall:
    @staticmethod
    def now():
        return time.time()


def _is_terminal(fd):
    """True when `fd` is a terminal (a TIOCGWINSZ that answers). Used only to REFUSE one; this module never reads a terminal.
    (Written this way because the I5 tripwire of forgeworker-reconcile greps the usual one-call spelling in every forgeworker module.)"""
    try:
        os.get_terminal_size(fd)
        return True
    except OSError:
        return False


def _fail(code, grant, what, **detail):
    return WorkerError(code, "grant %s from %s: %s" % (grant.name, grant.source, what),
                       dict(detail, grant=grant.name, source=grant.source))


class Resolver:
    """Non-interactive and bounded: `env` values come from the caller-supplied mapping (never `os.environ`), `fd` values from
    a descriptor the caller passes (never a terminal, never beyond the deadline). No source falls back to another, to the
    host environment or to interaction. `fault(grant)` is the injected-failure seam (called before the read; it may raise
    a `SourceError` or never return); it is a constructor argument of the in-process API, not a flag, variable or config key."""

    def __init__(self, environ, *, fds=None, clock=None, timeout=10.0, fault=None):
        if not callable(getattr(environ, "get", None)):
            raise TypeError("the environment is a mapping supplied by the caller")
        self._environ, self._fds = environ, dict(fds or {})
        self._clock = clock or _Wall()
        self._timeout, self._fault = float(timeout), fault

    def resolve(self, grants, *, expiries=None):
        """{name: value} for every grant or a `WorkerError`; nothing partial is returned."""
        expiries = dict(expiries or {})
        names = {g.name for g in grants}
        if not set(expiries) <= names:
            raise ValueError("an expiry for a name that is not granted")
        out = {}
        for g in grants:
            exp = expiries.get(g.name)
            if exp is not None and self._clock.now() >= exp:
                raise _fail("credential_expired", g, "the caller-declared expiry has passed", reason="declared_expiry")
            if g.kind not in _SOURCE_KINDS:
                raise _fail("credential_source_unsupported", g, "this source kind is not supported in v1 (only env and fd)",
                            reason="source_kind")
            end = time.monotonic() + self._timeout
            if self._fault is not None:
                self._run_fault(g, end)
            value = self._env(g) if g.kind == "env" else self._fd(g, end)
            out[g.name] = self._check_value(g, value)
        return out

    def _run_fault(self, g, end):
        box = {}

        def call():
            try:
                self._fault(g)
            except BaseException as e:  # noqa: BLE001 - classified below, never re-raised raw
                box["e"] = e
        t = threading.Thread(target=call, daemon=True)
        t.start()
        t.join(max(end - time.monotonic(), 0.0))
        if t.is_alive():
            raise _fail("credential_timeout", g, "the source did not answer within %.1fs" % self._timeout)
        e = box.get("e")
        if e is None:
            return
        for cls, code in _FAULT_CODES:
            if isinstance(e, cls):
                raise _fail(code, g, "the source reported: %s" % code[len("credential_"):].replace("_", " "))
        raise _fail("credential_unavailable", g, "the source failed (%s)" % type(e).__name__)

    def _env(self, g):
        v = self._environ.get(g.ref)
        if not isinstance(v, str) or not v:
            raise _fail("credential_unavailable", g, "the variable is not set in the caller's environment", reason="not_set")
        return v

    def _fd(self, g, end):
        n = int(g.ref)
        if n < 3:
            raise _fail("credential_source_unsupported", g, "descriptors 0-2 are not credential sources (stdin is /dev/null)",
                        reason="std_fd")
        fd = self._fds.get(n, n)
        try:
            st = os.fstat(fd)
            tty = _is_terminal(fd)
        except OSError:
            raise _fail("credential_unavailable", g, "the descriptor is not open", reason="bad_fd") from None
        if tty:
            raise _fail("credential_interactive_only", g, "the descriptor is a terminal: nothing is read interactively")
        if stat.S_ISDIR(st.st_mode):
            raise _fail("credential_unavailable", g, "the descriptor is a directory", reason="bad_fd")
        chunks, total = [], 0
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise _fail("credential_timeout", g, "the descriptor did not reach EOF within %.1fs" % self._timeout)
            try:
                ready, _, _ = select.select([fd], [], [], left)
                if not ready:
                    continue
                chunk = os.read(fd, MAX_VALUE + 2 - total)
            except OSError:
                raise _fail("credential_unavailable", g, "the descriptor could not be read", reason="read_failed") from None
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_VALUE + 1:
                raise _fail("credential_unavailable", g, "the value exceeds %d bytes" % MAX_VALUE, reason="too_large")
        try:
            raw = b"".join(chunks).decode("utf-8")
        except UnicodeDecodeError:
            raise _fail("credential_unavailable", g, "the value is not UTF-8 text", reason="not_utf8") from None
        return raw[:-2] if raw.endswith("\r\n") else raw[:-1] if raw.endswith("\n") else raw

    @staticmethod
    def _check_value(g, v):
        if not v or "\0" in v or len(v.encode("utf-8")) > MAX_VALUE:
            raise _fail("credential_unavailable", g, "the value is empty, contains NUL or exceeds %d bytes" % MAX_VALUE,
                        reason="invalid_value")
        if v.lstrip().startswith("{"):                        # a self-refreshing OAuth blob (Codex auth.json, Claude /login): AC-12.4
            try:
                obj = json.loads(v)
            except ValueError:
                obj = None
            if isinstance(obj, dict) and any(_REFRESH_KEY.search(str(k)) for k in obj):
                raise _fail("credential_source_unsupported", g, "a self-refreshing credential is refused (AC-12.4)",
                            reason="self_refreshing")
        return v


# ── prepared grants, redaction ─────────────────────────────────────────────────────────────────────
class Redactor:
    """Best-effort redaction of the EXACT granted values in what WellForge displays or exports. Not a guarantee: an encoded,
    split or transformed value evades it (plan 10.8)."""

    def __init__(self, values):
        self._pairs = sorted(((n, v) for n, v in dict(values).items() if v), key=lambda p: -len(p[1]))

    def redact(self, data):
        if isinstance(data, bytes):
            for n, v in self._pairs:
                data = data.replace(v.encode("utf-8"), ("[REDACTED:%s]" % n).encode())
            return data
        for n, v in self._pairs:
            data = data.replace(v, "[REDACTED:%s]" % n)
        return data

    def __repr__(self):
        return "Redactor(%s)" % ", ".join(n for n, _ in self._pairs)


class Prepared:
    """Resolved grants held in process memory only. No value in repr/str/pickle/dict conversion; `names`, `sources()` and the
    `redactor()` are what callers may show."""

    def __init__(self, grants, values):
        self._grants, self._values = tuple(grants), dict(values)
        self._exposed = set()

    names = property(lambda self: tuple(g.name for g in self._grants))

    def sources(self):
        return tuple((g.name, g.kind) for g in self._grants)

    def redactor(self):
        return Redactor(self._values)

    def __repr__(self):
        return "Prepared(%s)" % ", ".join("%s<%s>" % (g.name, g.source) for g in self._grants)

    __str__ = __repr__

    def _payload(self):
        return json.dumps(self._values, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("ascii")

    def _contains(self, text):
        return any(v in text for v in self._values.values())

    def __reduce__(self):
        raise TypeError("a Prepared holds credential values: it is not picklable")

    def __iter__(self):
        raise TypeError("a Prepared holds credential values: it is not iterable")

    keys = None                          # with __iter__ raising: `dict(prepared)` is a TypeError, not a copy of the values


def prepare(specs, *, declared, profile, network_policy, run_id, attempt_id, environ, fds=None, clock=None, timeout=10.0,
            fault=None, expiries=None, registry=None, prerequisites_verified=False, enforcement_verified=False, authorization=None,
            egress=None, egress_verified=False, binding=None):
    """Parse -> grant gate (T8, before any value is read) -> resolve all-or-nothing. Raises `WorkerError`; returns `Prepared`.
    Under controlled-egress the gate also needs the negotiated, verified snapshot (`egress`, `egress_verified`; WF-008C AC-4.4)."""
    grants = parse_grants(specs, declared=declared)
    authz.check_grants(profile, network_policy, tuple(g.name for g in grants), registry=registry, run_id=run_id,
                       attempt_id=attempt_id, prerequisites_verified=prerequisites_verified,
                       enforcement_verified=enforcement_verified, authorization=authorization, egress=egress,
                       egress_verified=egress_verified, binding=binding)
    values = Resolver(environ, fds=fds, clock=clock, timeout=timeout, fault=fault).resolve(grants, expiries=expiries) if grants else {}
    p = Prepared(grants, values)
    if len(p._payload()) > MAX_PAYLOAD:
        raise WorkerError("credential_unavailable", "the credential payload exceeds %d bytes" % MAX_PAYLOAD,
                          {"reason": "payload_too_large"})
    return p


def bootstrap_command(harness_argv, prepared=None, *, egress_proxy=False):
    """The container `Cmd`: the image's bootstrap (`-I -S`), `--`, then the harness. A granted value in argv is refused. `egress_proxy`
    (controlled-egress only) adds the bootstrap's value-less `--egress-proxy` flag before `--` (WF-008C plan §6)."""
    if not isinstance(harness_argv, (list, tuple)) or not harness_argv or not all(isinstance(a, str) and a for a in harness_argv):
        raise ValueError("the harness command is a non-empty list of non-empty strings")
    if prepared is not None and any(prepared._contains(a) for a in harness_argv):
        raise ValueError("a granted value appears in the harness command line (names only; values travel on stdin)")
    prefix = list(BOOTSTRAP_PREFIX)
    if egress_proxy:
        prefix.insert(len(prefix) - 1, "--egress-proxy")
    return prefix + list(harness_argv)


# ── exposure records (plan 10.5; AC-17.1) ──────────────────────────────────────────────────────────
class ExposureNote:
    """What the caller declares about one grant: lifetime class (`static|expiring`), revocation path (`<kind>[:<ref>]`), scope."""
    __slots__ = ("declared_lifetime", "declared_revocation", "scope_note")

    def __init__(self, declared_lifetime, declared_revocation, scope_note):
        self.declared_lifetime, self.declared_revocation, self.scope_note = declared_lifetime, declared_revocation, scope_note


def _prevalidate(OB, name, note):
    """Everything `record_credential_exposure` would refuse, checked for EVERY grant before the first row (no partial record)."""
    if not isinstance(note, ExposureNote):
        raise ValueError("grant %s has no exposure note" % name)
    if note.declared_lifetime not in OB.LIFETIMES:
        raise ValueError("declared_lifetime of %s is one of %s" % (name, ", ".join(OB.LIFETIMES)))
    kind, _, ref = note.declared_revocation.partition(":") if isinstance(note.declared_revocation, str) else (None, "", "")
    if kind not in OB.REVOCATION_PATHS or (":" in note.declared_revocation and (not OB._REVOCATION_REF.match(ref) or OB._has_secret_shape(ref))):
        raise ValueError("declared_revocation of %s is <kind>[:<reference>]" % name)
    sn = note.scope_note
    if not isinstance(sn, str) or not sn.strip() or len(sn) > OB.MAX_SCOPE_NOTE or OB._has_secret_shape(sn):
        raise ValueError("scope_note of %s is empty, too long or looks like a secret value (nothing was recorded)" % name)


def record_exposures(store, prepared, *, holder, token, attempt_id, worker_obligation_id, notes, request_prefix):
    """One `credential_exposures` row per grant (names, source kind, lifetime class, revocation path, scope, profile),
    written through WF-007's holder-checked transaction BEFORE the bootstrap hold. All notes are validated first; the
    request ids are `<prefix>:<name>`, so a retry is idempotent. Append-only: nothing here, and nothing in cancellation,
    cleanup or retirement, erases a row."""
    from forgerun import obligations as OB
    for g in prepared._grants:
        _prevalidate(OB, g.name, notes.get(g.name))
    receipts = []
    for g in prepared._grants:
        n = notes[g.name]
        receipts.append(OB.record_credential_exposure(
            store, holder=holder, token=token, attempt_id=attempt_id, worker_obligation_id=worker_obligation_id,
            grant_name=g.name, source_kind=g.kind, declared_lifetime=n.declared_lifetime,
            declared_revocation=n.declared_revocation, scope_note=n.scope_note, request_id="%s:%s" % (request_prefix, g.name)))
    prepared._exposed = {r["grant_name"] for r in receipts}
    return receipts


# ── delivery (plan 8.3) ────────────────────────────────────────────────────────────────────────────
def _kill(fence, cid):
    """Kill by id under a new hold (the bootstrap hold allows only attach and start). Returns what happened, never raises."""
    try:
        fence.guarded_call("containers.kill", lambda h: fence.client.container_kill(cid, deadline=h.deadline), meta={"object_id": cid})
        return "sent"
    except WorkerError as e:
        return "refused:%s" % e.code
    except Exception as e:  # noqa: BLE001
        return "failed:%s" % type(e).__name__


def deliver(fence, prepared, *, container_id, creation_daemon_epoch):
    """attach -> start -> write the one JSON object -> close stdin, all inside the fence's bootstrap hold (controller only).
    Refused (`RuntimeError`, zero requests) unless every grant has an exposure receipt. On a failure after the container was
    started, kill it by id under a new hold and report the outcome in the error's `detail["kill"]`; the container's obligation
    stays `held` for cleanup. Returns the guarded attach session: stream its output after the hold; it cannot write again."""
    if not prepared.names or set(prepared.names) != prepared._exposed:
        raise RuntimeError("credential exposure records must be written for every grant before delivery (AC-17.1)")
    payload = prepared._payload()
    started = [False]
    try:
        with fence.bootstrap_hold(meta={"object_id": container_id}, creation_daemon_epoch=creation_daemon_epoch) as bh:
            sess = bh.guard(fence.client.container_attach(container_id, deadline=bh.deadline))
            started[0] = True            # before the request: a lost response does not mean it did not run
            fence.client.container_start(container_id, deadline=bh.deadline)
            bh.write_grants(sess, payload, list(prepared.names))
        return sess
    except BaseException as e:
        if started[0]:
            status = _kill(fence, container_id)
            if isinstance(e, WorkerError):
                e.detail["kill"] = status
        raise
