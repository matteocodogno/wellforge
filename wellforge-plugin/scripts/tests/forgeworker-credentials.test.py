#!/usr/bin/env python3
"""forgeworker credentials (WF-008 T9): plan §10 (grants, resolver, bootstrap, redaction, exposures), §8.3
(delivery only inside the bootstrap hold), §12 AC-3.1/3.2/3.7/12.1-12.4/14.6/17.1, §14 rows I1, I2, I9.

Synthetic values only (never a real credential, never the host's environment, keychain, SSH agent or HOME).
Deterministic: the daemon is the T4 fake, clocks are injected where a fake clock can drive the code; the two
"never answers" cases (a pipe nobody writes to, an injected resolver that never returns) use a 0.3 s bound
and can only end one way. The store-bound section needs SQLite >= 3.51.3 (WF_REQUIRE_STORE=1 makes it mandatory).
The image-side bootstrap (adapters/worker-image/bootstrap.py) runs end to end only on Linux (PR_SET_DUMPABLE);
elsewhere the suite proves it fails closed. Run:
  uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-credentials.test.py
"""
import base64
import importlib.util
import io
import json
import logging
import os
import pty
import sqlite3
import subprocess
import sys
import tempfile
import threading
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
import fakedocker as FD  # noqa: E402

from forgeworker import authz as Z  # noqa: E402
from forgeworker import credentials as CR  # noqa: E402
from forgeworker import fence as F  # noqa: E402
from forgeworker.clock import FakeClock  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-credentials")
_wd = threading.Timer(600, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

ROOT = T.make_tmp()
SOCKDIR = os.path.realpath(tempfile.mkdtemp(prefix="fc", dir="/tmp"))
os.chmod(SOCKDIR, 0o700)
BOOT_PATH = os.path.join(T.repo_root(), "adapters", "worker-image", "bootstrap.py")
SECRET = "wf-synth-9f3a1c-TOKEN-A-VALUE"
SECRET_B = "wf-synth-77d0e2-TOKEN-B-VALUE"
_n = [0]
LOGS = []


class _Cap(logging.Handler):
    def emit(self, record):
        LOGS.append(record.getMessage())


logging.getLogger().addHandler(_Cap())
logging.getLogger().setLevel(logging.DEBUG)

_spec = importlib.util.spec_from_file_location("wf_bootstrap", BOOT_PATH)
BOOT = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(BOOT)


def uniq(p="x"):
    _n[0] += 1
    return "%s%d" % (p, _n[0])


def case(name):
    print("# %s" % name)

    def deco(fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            C.failed += 1
            print("  FAIL: %s raised %s: %s" % (name, type(e).__name__, e))
            if os.environ.get("WF_TRACE"):
                traceback.print_exc()
        return fn
    return deco


def err_of(fn):
    try:
        fn()
    except WorkerError as e:
        return e
    except Exception as e:  # noqa: BLE001
        return e
    return None


def code_of(fn):
    e = err_of(fn)
    return getattr(e, "code", type(e).__name__ if e else None)


def whole(e):
    """Everything an error can show a person or a log: message, str, repr, detail."""
    return "%s|%r|%s|%s" % (e, e, getattr(e, "message", ""), json.dumps(getattr(e, "detail", {}), default=str))


RESERVED = ["PATH", "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES", "PYTHONPATH", "PYTHONSTARTUP", "HTTP_PROXY",
            "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "NO_PROXY", "no_proxy", "DOCKER_HOST", "DOCKER_CONFIG",
            "GIT_SSH_COMMAND", "GIT_CONFIG_GLOBAL", "SSH_AUTH_SOCK", "SSH_ASKPASS", "HOME", "TMPDIR", "ANTHROPIC_BASE_URL",
            "OPENAI_BASE_URL", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "NODE_OPTIONS", "BASH_ENV", "ENV", "SSL_CERT_FILE",
            "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "OTEL_EXPORTER_OTLP_ENDPOINT",
            "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "UV_INDEX_URL", "NPM_CONFIG_REGISTRY", "JAVA_TOOL_OPTIONS", "PERL5OPT",
            "RUBYOPT", "ANTHROPIC_CUSTOM_HEADERS", "ZDOTDIR", "LANG", "TZ"]
OK_NAMES = ["TOKEN_A", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_API_KEY", "A", "X" * 64]
MALFORMED = ["", "token_a", "1TOKEN", "_TOKEN", "TOKEN-A", "TOKEN A", "X" * 65, "TOKÉN", "TOKEN\n", "A=B", None, 7]

# ═══ A. names: the regex, the denylist, declared names (plan §10.1; AC-3.2) ═══════════════════════════
@case("A1 every reserved name is refused as grant_reserved, in any case, before anything else")
def _():
    for n in RESERVED:
        e = err_of(lambda n=n: CR.check_name(n))
        C.check("%s refused" % n, getattr(e, "code", e), "grant_reserved")
        C.check("  reason %s" % n, getattr(e, "detail", {}).get("reason"), "reserved")


@case("A2 a malformed name is refused (grant_reserved / malformed_name); a well-formed one passes")
def _():
    for n in MALFORMED:
        e = err_of(lambda n=n: CR.check_name(n))
        C.check("%r refused" % (n,), (getattr(e, "code", e), getattr(e, "detail", {}).get("reason")),
                ("grant_reserved", "malformed_name"))
    for n in OK_NAMES:
        C.check("%s passes" % n[:12], err_of(lambda n=n: CR.check_name(n)), None)


@case("A3 the host and the image-side bootstrap apply the same name policy (one corpus, one verdict)")
def _():
    C.check("exact list", CR.RESERVED_EXACT, BOOT.RESERVED_EXACT)
    C.check("prefixes", CR.RESERVED_PREFIXES, BOOT.RESERVED_PREFIXES)
    C.check("suffixes", CR.RESERVED_SUFFIXES, BOOT.RESERVED_SUFFIXES)
    C.check("pattern", CR.NAME_PATTERN, BOOT.NAME_PATTERN)
    for n in RESERVED + OK_NAMES + MALFORMED + ["MY_PROXY", "FOO_BASE_URL", "GIT_X", "PYTHONFOO", "UV_X", "X_REGISTRY"]:
        C.check("verdict for %r" % (n,), CR.name_problem(n), BOOT.name_problem(n))


@case("A4 grants are declared names only; an undeclared one is grant_not_declared; duplicates refused")
def _():
    g = CR.parse_grants(["TOKEN_A=env:SYN_A", "TOKEN_B=fd:5"], declared=("TOKEN_A", "TOKEN_B"))
    C.check("two grants parsed", [(x.name, x.kind, x.ref) for x in g], [("TOKEN_A", "env", "SYN_A"), ("TOKEN_B", "fd", "5")])
    e = err_of(lambda: CR.parse_grants(["TOKEN_C=env:SYN_A"], declared=("TOKEN_A",)))
    C.check("undeclared", (e.code, e.detail.get("grant")), ("grant_not_declared", "TOKEN_C"))
    C.check("reserved wins over declared", code_of(lambda: CR.parse_grants(["PATH=env:X"], declared=("PATH",))), "grant_reserved")
    C.check("duplicate name", code_of(lambda: CR.parse_grants(["TOKEN_A=env:A", "TOKEN_A=env:B"], declared=("TOKEN_A",))), "grant_not_declared")
    for bad in ("TOKEN_A", "TOKEN_A=", "=env:X", "TOKEN_A=env", "TOKEN_A=env:", "TOKEN_A=env:bad name", "TOKEN_A=fd:x", "TOKEN_A=fd:-1"):
        C.check("malformed spec %r" % bad, code_of(lambda b=bad: CR.parse_grants([b], declared=("TOKEN_A",))), "ValueError")
    C.check("declared names must be a collection of names, not a string (a substring is not a declaration)",
            code_of(lambda: CR.parse_grants(["TOKEN_A=env:X"], declared="TOKEN_A_AND_MORE")), "TypeError")


# ═══ B. the resolver (plan §10.2; AC-12.2, AC-12.3) ═══════════════════════════════════════════════════
def grants(*specs):
    return CR.parse_grants(list(specs), declared=tuple(s.split("=")[0] for s in specs))


def resolver(environ=None, **kw):
    kw.setdefault("timeout", 0.3)
    return CR.Resolver(environ if environ is not None else {}, **kw)


@case("B1 env: the value comes from the caller's mapping, never from os.environ")
def _():
    os.environ["WF_SYNTH_HOSTONLY"] = SECRET
    try:
        got = resolver({"SYN_A": SECRET}).resolve(grants("TOKEN_A=env:SYN_A"))
        C.check("resolved from the mapping", got, {"TOKEN_A": SECRET})
        e = err_of(lambda: resolver({}).resolve(grants("TOKEN_A=env:WF_SYNTH_HOSTONLY")))
        C.check("a host-only variable is credential_unavailable (no fallback to os.environ)", getattr(e, "code", e), "credential_unavailable")
        C.check("  names grant and source, never the value", (e.detail["grant"], e.detail["source"], SECRET in whole(e)),
                ("TOKEN_A", "env:WF_SYNTH_HOSTONLY", False))
    finally:
        del os.environ["WF_SYNTH_HOSTONLY"]
    C.check("an empty value is unavailable", code_of(lambda: resolver({"SYN_A": ""}).resolve(grants("TOKEN_A=env:SYN_A"))), "credential_unavailable")
    C.check("a NUL byte is unavailable (an environment value cannot carry it)",
            code_of(lambda: resolver({"SYN_A": "a\0b"}).resolve(grants("TOKEN_A=env:SYN_A"))), "credential_unavailable")
    C.check("an oversize value is unavailable", code_of(lambda: resolver({"SYN_A": "x" * 20000}).resolve(grants("TOKEN_A=env:SYN_A"))),
            "credential_unavailable")


@case("B2 fd: bounded read to EOF, one trailing newline removed, a TTY refused, a silent pipe times out")
def _():
    r, w = os.pipe()
    os.write(w, (SECRET + "\n").encode())
    os.close(w)
    C.check("pipe value", resolver(fds={7: r}).resolve(grants("TOKEN_A=fd:7")), {"TOKEN_A": SECRET})
    os.close(r)
    r, w = os.pipe()
    os.write(w, b"x" * 20000)
    os.close(w)
    C.check("an oversize stream is refused, not truncated", code_of(lambda: resolver(fds={7: r}).resolve(grants("TOKEN_A=fd:7"))), "credential_unavailable")
    os.close(r)
    r, w = os.pipe()
    os.close(w)
    C.check("an empty stream is unavailable", code_of(lambda: resolver(fds={7: r}).resolve(grants("TOKEN_A=fd:7"))), "credential_unavailable")
    os.close(r)
    master, slave = pty.openpty()
    e = err_of(lambda: resolver(fds={7: slave}).resolve(grants("TOKEN_A=fd:7")))
    C.check("a terminal is credential_interactive_only", getattr(e, "code", e), "credential_interactive_only")
    os.close(master)
    os.close(slave)
    r, w = os.pipe()
    e = err_of(lambda: resolver(fds={7: r}).resolve(grants("TOKEN_A=fd:7")))
    C.check("a pipe that never answers is credential_timeout (never a hang)", getattr(e, "code", e), "credential_timeout")
    os.close(r)
    os.close(w)
    C.check("a closed descriptor is unavailable", code_of(lambda: resolver(fds={7: 987}).resolve(grants("TOKEN_A=fd:7"))), "credential_unavailable")
    C.check("fd 0/1/2 are not credential sources (stdin is /dev/null, I9)", [code_of(lambda n=n: grants("TOKEN_A=fd:%d" % n) and resolver().resolve(grants("TOKEN_A=fd:%d" % n))) for n in (0, 1, 2)],
            ["credential_source_unsupported"] * 3)


@case("B3 keychain and command sources are credential_source_unsupported in v1; so is any unknown kind")
def _():
    for spec in ("TOKEN_A=keychain:svc/acct", "TOKEN_A=command:/usr/bin/get-secret --token hunter2", "TOKEN_A=vault:x"):
        gs = CR.parse_grants([spec], declared=("TOKEN_A",))
        e = err_of(lambda gs=gs: resolver().resolve(gs))
        C.check("%s" % spec.split(":")[0], getattr(e, "code", e), "credential_source_unsupported")
        C.check("  the reference is never echoed", "hunter2" in whole(e) or "svc/acct" in whole(e), False)


@case("B4 locked, expired, interactive-only, unavailable and hanging sources via injected resolvers: each its own code, no fallback")
def _():
    calls = []

    def fault_for(exc):
        def fault(grant):
            calls.append(grant.name)
            raise exc
        return fault

    env = {"SYN_A": SECRET, "SYN_B": SECRET_B}
    for exc, code in ((CR.SourceLocked("keychain is locked"), "credential_locked"),
                      (CR.SourceExpired("expired 2026-01-01"), "credential_expired"),
                      (CR.SourceInteractive("would prompt"), "credential_interactive_only"),
                      (CR.SourceUnavailable("no such item"), "credential_unavailable")):
        calls.clear()
        e = err_of(lambda exc=exc: resolver(env, fault=fault_for(exc)).resolve(grants("TOKEN_A=env:SYN_A")))
        C.check("%s" % code, getattr(e, "code", e), code)
        C.check("  names grant and source", (e.detail["grant"], e.detail["source"]), ("TOKEN_A", "env:SYN_A"))
        C.check("  the value is in no part of the error (even though the env source holds it)", SECRET in whole(e), False)
        C.check("  the source was asked once; no second source, no host environment", calls, ["TOKEN_A"])
    e = err_of(lambda: resolver(env, fault=lambda g: threading.Event().wait()).resolve(grants("TOKEN_A=env:SYN_A")))
    C.check("a resolver that never returns is credential_timeout", getattr(e, "code", e), "credential_timeout")
    e = err_of(lambda: resolver(env, fault=lambda g: 1 / 0).resolve(grants("TOKEN_A=env:SYN_A")))
    C.check("a crashing resolver is credential_unavailable naming the class only", (getattr(e, "code", e), "ZeroDivision" in whole(e), "division" in whole(e)),
            ("credential_unavailable", True, False))


@case("B5 caller-declared expiry: an expired grant is credential_expired, an unexpired one resolves")
def _():
    clock = FakeClock(100.0)
    rs = resolver({"SYN_A": SECRET}, clock=clock)
    gs = grants("TOKEN_A=env:SYN_A")
    C.check("not yet expired", rs.resolve(gs, expiries={"TOKEN_A": 101.0}), {"TOKEN_A": SECRET})
    C.check("at the instant", code_of(lambda: rs.resolve(gs, expiries={"TOKEN_A": 100.0})), "credential_expired")
    clock.advance(5)
    C.check("after", code_of(lambda: rs.resolve(gs, expiries={"TOKEN_A": 101.0})), "credential_expired")
    C.check("an expiry for a name that is not granted is a ValueError", code_of(lambda: rs.resolve(gs, expiries={"OTHER": 1.0})), "ValueError")


@case("B6 all-or-nothing: the second grant fails, nothing is returned, the first value is in no error")
def _():
    e = err_of(lambda: resolver({"SYN_A": SECRET}).resolve(grants("TOKEN_A=env:SYN_A", "TOKEN_B=env:SYN_B")))
    C.check("the failing grant is named", (getattr(e, "code", e), e.detail["grant"]), ("credential_unavailable", "TOKEN_B"))
    C.check("the first value is in no error text", SECRET in whole(e), False)


@case("B7 a self-refreshing file credential (an OAuth blob with a refresh token) is refused (AC-12.4)")
def _():
    blob = json.dumps({"access_token": "a", "refresh_token": "r", "expires_at": 1})
    e = err_of(lambda: resolver({"SYN_A": blob}).resolve(grants("TOKEN_A=env:SYN_A")))
    C.check("refused", (getattr(e, "code", e), e.detail.get("reason")), ("credential_source_unsupported", "self_refreshing"))
    C.check("the blob is not in the error", "refresh_token" in whole(e) or '"r"' in whole(e), False)
    C.check("a plain JSON-looking token without a refresh key is still just a value", resolver({"SYN_A": '{"k":1}'}).resolve(grants("TOKEN_A=env:SYN_A")), {"TOKEN_A": '{"k":1}'})
    C.check("the supported harness credentials are data", sorted(CR.HARNESS_CREDENTIALS),
            ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_API_KEY"])


# ═══ C. prepare: the grant gate runs before any value is read (plan §10.4; AC-3.2) ═════════════════════
class Probe:
    """An environment mapping that records every key read: proves what the gate let through."""

    def __init__(self, d):
        self.d, self.reads = d, []

    def get(self, k, default=None):
        self.reads.append(k)
        return self.d.get(k, default)


def prep(specs, environ, **kw):
    args = dict(declared=tuple(s.split("=")[0] for s in specs), profile="trusted_development", network_policy="none",
                run_id="run-1", attempt_id="att-1", environ=environ, authorization={"authorized_by": "operator", "scope": "t", "time": "2026-12-08T00:00:00Z"},
                timeout=0.3)
    args.update(kw)
    return CR.prepare(specs, **args)


@case("C1 trusted-development: needs the caller's authorization record; autonomous: the T8 gate decides, before any read")
def _():
    probe = Probe({"SYN_A": SECRET})
    p = prep(["TOKEN_A=env:SYN_A"], probe)
    C.check("prepared with the record", (p.names, probe.reads), (("TOKEN_A",), ["SYN_A"]))
    probe = Probe({"SYN_A": SECRET})
    e = err_of(lambda: prep(["TOKEN_A=env:SYN_A"], probe, authorization=None))
    C.check("no record: grant_not_authorized, nothing read", (getattr(e, "code", e), probe.reads), ("grant_not_authorized", []))
    probe = Probe({"SYN_A": SECRET})
    e = err_of(lambda: prep(["TOKEN_A=env:SYN_A"], probe, profile="autonomous_isolated", registry=Z.Registry()))
    C.check("autonomous without a verifier: capability_unavailable, nothing read", (getattr(e, "code", e), probe.reads), ("capability_unavailable", []))
    e = err_of(lambda: prep(["TOKEN_A=env:SYN_A"], probe, profile="autonomous_isolated", network_policy="unrestricted", registry=Z.Registry()))
    C.check("autonomous unrestricted refused", (getattr(e, "code", e), probe.reads), ("capability_unavailable", []))
    reg = Z.Registry()
    reg.register(lambda **kw: True)
    e = err_of(lambda: prep(["TOKEN_A=env:SYN_A"], probe, profile="autonomous_isolated", registry=reg))
    C.check("a verifier alone is not enough (prerequisites unverified)", (getattr(e, "code", e), probe.reads), ("capability_unavailable", []))
    p = prep(["TOKEN_A=env:SYN_A"], probe, profile="autonomous_isolated", registry=reg, prerequisites_verified=True, enforcement_verified=True)
    C.check("verifier + prerequisites + enforcement: accepted, then read", (p.names, probe.reads), (("TOKEN_A",), ["SYN_A"]))
    probe = Probe({"SYN_A": SECRET})
    e = err_of(lambda: prep(["TOKEN_A=env:SYN_A"], probe, profile="autonomous_isolated", network_policy="allowlist", registry=reg,
                            prerequisites_verified=True, enforcement_verified=True))
    C.check("allowlist policy refused", (getattr(e, "code", e), probe.reads), ("network_policy_unsupported", []))


@case("C2 reserved / undeclared names never reach the gate or the resolver")
def _():
    probe = Probe({"SYN_A": SECRET})
    C.check("reserved", (code_of(lambda: prep(["PATH=env:SYN_A"], probe)), probe.reads), ("grant_reserved", []))
    C.check("undeclared", (code_of(lambda: prep(["TOKEN_A=env:SYN_A"], probe, declared=("OTHER",))), probe.reads), ("grant_not_declared", []))


@case("C3 a prepared value is never in repr/str/pickle/json; only names are")
def _():
    import pickle
    p = prep(["TOKEN_A=env:SYN_A"], {"SYN_A": SECRET})
    for what, text in (("repr", repr(p)), ("str", str(p)), ("names", json.dumps(p.names)), ("sources", json.dumps([list(x) for x in p.sources()]))):
        C.check("%s has no value" % what, SECRET in text, False)
    C.check("not picklable", code_of(lambda: pickle.dumps(p)), "TypeError")
    C.check("not copyable into a dict by accident", code_of(lambda: dict(p)), "TypeError")


# ═══ D. redaction: best effort, not a guarantee (plan §10.8) ═══════════════════════════════════════════
@case("D1 exact granted values are replaced in text and bytes; encoded or split values are not (a documented limit)")
def _():
    p = prep(["TOKEN_A=env:SYN_A", "TOKEN_B=env:SYN_B"], {"SYN_A": SECRET, "SYN_B": SECRET_B})
    r = p.redactor()
    out = r.redact("a %s b %s c" % (SECRET, SECRET_B))
    C.check("both replaced, by name", out, "a [REDACTED:TOKEN_A] b [REDACTED:TOKEN_B] c")
    C.check("bytes", r.redact(("x" + SECRET).encode()), b"x[REDACTED:TOKEN_A]")
    C.check("nothing to hide: unchanged", r.redact("plain"), "plain")
    b64 = base64.b64encode(SECRET.encode()).decode()
    C.check("a base64 form evades (best effort, not a guarantee)", r.redact(b64), b64)
    C.check("a split value evades", r.redact(SECRET[:10] + " " + SECRET[10:]), SECRET[:10] + " " + SECRET[10:])
    C.check("overlapping values: the longer wins", CR.Redactor({"SHORT": "abcdef", "LONG": "abcdefghij"}).redact("abcdefghij"), "[REDACTED:LONG]")
    C.check("the redactor itself does not show values", SECRET in repr(r), False)


# ═══ E. the harness command (argv carries no value) ════════════════════════════════════════════════════
@case("E1 the container command is the image's bootstrap, `-I -S`, then the harness argv; a value in argv is refused")
def _():
    p = prep(["TOKEN_A=env:SYN_A"], {"SYN_A": SECRET})
    argv = CR.bootstrap_command(["claude", "-p", "go"], p)
    C.check("fixed prefix", argv[:5], ["/usr/local/bin/python3", "-I", "-S", "/opt/wellforge/bootstrap.py", "--"])
    C.check("harness argv follows", argv[5:], ["claude", "-p", "go"])
    e = err_of(lambda: CR.bootstrap_command(["claude", "--key", SECRET], p))
    C.check("a granted value in argv refused", (type(e).__name__, SECRET in whole(e)), ("ValueError", False))
    C.check("an empty harness command refused", code_of(lambda: CR.bootstrap_command([], p)), "ValueError")


# ═══ F. the image-side bootstrap (plan §10.3; AC-3.1, AC-3.7) ══════════════════════════════════════════
def out_err():
    return io.StringIO()


@case("F1 the bootstrap refuses reserved and malformed names, whatever the payload, before any exec")
def _():
    for n in RESERVED:
        for payload in ({n: SECRET}, {"TOKEN_A": SECRET, n: SECRET_B}):
            seq, err = [], out_err()
            r, w = os.pipe()
            os.write(w, json.dumps(payload).encode())
            os.close(w)
            rc = BOOT.run(["--", "/bin/sh"], stdin_fd=r, deadline_s=1, harden=lambda: seq.append("harden"),
                          execve=lambda *a: seq.append("exec"), prepare_home=lambda env: None, stderr=err)
            C.check("%s: reserved exit, no exec" % n, (rc, seq), (BOOT.EXIT["reserved_name"], ["harden"]))
            C.check("  no value in the diagnostics" if n == "PATH" else "  quiet", SECRET in err.getvalue() or SECRET_B in err.getvalue(), False)
    for n in MALFORMED[:-2]:
        r, w = os.pipe()
        os.write(w, json.dumps({n: SECRET}).encode())
        os.close(w)
        err = out_err()
        rc = BOOT.run(["--", "/bin/sh"], stdin_fd=r, deadline_s=1, harden=lambda: None, execve=lambda *a: 1 / 0, stderr=err)
        C.check("malformed %r" % (n,), rc, BOOT.EXIT["malformed_name"])
        C.check("  a malformed name is not echoed", repr(n) in err.getvalue() and n != "", False)


@case("F2 harden runs before the first read; the payload is bounded, has a deadline and refuses a TTY")
def _():
    seq = []
    r, w = os.pipe()
    os.write(w, b"{}")
    os.close(w)
    real_read = BOOT.read_payload

    def spy_read(*a, **k):
        seq.append("read")
        return real_read(*a, **k)
    BOOT.read_payload = spy_read
    try:
        rc = BOOT.run(["--", "/bin/sh"], stdin_fd=r, deadline_s=1, harden=lambda: seq.append("harden"),
                      execve=lambda *a: seq.append("exec"), prepare_home=lambda env: None, stderr=out_err())
    finally:
        BOOT.read_payload = real_read
    C.check("order: harden, read, exec", (rc, seq), (None, ["harden", "read", "exec"]))
    C.check("hardening that fails stops everything", [BOOT.run(["--", "/bin/sh"], stdin_fd=-1, deadline_s=1,
                                                                  harden=lambda: (_ for _ in ()).throw(BOOT.BootstrapError("hardening_failed", "no")),
                                                                  execve=lambda *a: 1 / 0, stderr=out_err())], [BOOT.EXIT["hardening_failed"]])
    r = os.open(os.path.join(ROOT, "big-payload"), os.O_RDWR | os.O_CREAT, 0o600)       # a regular file: a pipe write this large would block
    os.write(r, b" " * (BOOT.MAX_PAYLOAD + 1))
    os.lseek(r, 0, os.SEEK_SET)
    C.check("over 64 KiB", BOOT.run(["--", "/bin/sh"], stdin_fd=r, deadline_s=1, harden=lambda: None, execve=lambda *a: 1 / 0, stderr=out_err()),
            BOOT.EXIT["payload_too_large"])
    r, w = os.pipe()
    os.write(w, b"{")
    C.check("a writer that never closes: timeout", BOOT.run(["--", "/bin/sh"], stdin_fd=r, deadline_s=0.3, harden=lambda: None, execve=lambda *a: 1 / 0, stderr=out_err()),
            BOOT.EXIT["stdin_timeout"])
    os.close(w)
    master, slave = pty.openpty()
    C.check("a terminal", BOOT.run(["--", "/bin/sh"], stdin_fd=slave, deadline_s=1, harden=lambda: None, execve=lambda *a: 1 / 0, stderr=out_err()),
            BOOT.EXIT["stdin_tty"])
    os.close(master)
    os.close(slave)


@case("F3 payload shape: one JSON object of name -> non-empty string; nothing else is accepted")
def _():
    good = BOOT.parse_payload(json.dumps({"TOKEN_A": SECRET}).encode())
    C.check("good", good, {"TOKEN_A": SECRET})
    C.check("empty object", BOOT.parse_payload(b"{}"), {})
    for label, data in (("not json", b"nope"), ("array", b"[]"), ("scalar", b'"x"'), ("duplicate keys", b'{"TOKEN_A":"a","TOKEN_A":"b"}'),
                        ("number value", b'{"TOKEN_A":1}'), ("null value", b'{"TOKEN_A":null}'), ("empty value", b'{"TOKEN_A":""}'),
                        ("nested", b'{"TOKEN_A":{"x":"y"}}'), ("NUL in value", b'{"TOKEN_A":"a\\u0000b"}'),
                        ("value over 16 KiB", json.dumps({"TOKEN_A": "x" * 17000}).encode()), ("NaN", b'{"TOKEN_A":NaN}'),
                        ("invalid utf-8", b'{"TOKEN_A":"\xff"}'), ("trailing data", b'{"TOKEN_A":"a"} x')):
        e = err_of(lambda d=data: BOOT.parse_payload(d))
        C.check("%s refused" % label, getattr(e, "code", type(e).__name__ if e else None), "bad_payload")
        C.check("  the diagnostic carries no value" if label == "value over 16 KiB" else "  quiet", "xxxxxxxx" in str(e) or SECRET in str(e), False)


@case("F4 the worker environment is the allowlist plus the grants, never the bootstrap's own environment")
def _():
    os.environ["WF_SYNTH_LEAK"] = "leak"
    try:
        env = BOOT.build_env({"TOKEN_A": SECRET})
    finally:
        del os.environ["WF_SYNTH_LEAK"]
    C.check("keys", sorted(env), sorted(["PATH", "LANG", "TZ", "HOME", "TMPDIR", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "TOKEN_A"]))
    C.check("HOME is run-owned tmpfs", (env["HOME"], env["CLAUDE_CONFIG_DIR"], env["CODEX_HOME"], env["TMPDIR"]),
            ("/tmp/wf-home", "/tmp/wf-home/.claude", "/tmp/wf-home/.codex", "/tmp"))
    C.check("PATH is trusted locations only", env["PATH"], "/usr/local/bin:/usr/bin:/bin")
    C.check("the grant is delivered as given", env["TOKEN_A"], SECRET)
    C.check("a grant cannot override the allowlist", code_of(lambda: BOOT.build_env({"PATH": "/x"})), "reserved_name")


@case("F5 a good payload: stdin is closed, the env is built, exec is called once with an absolute command; a missing command never execs")
def _():
    calls, err = [], out_err()
    r, w = os.pipe()
    os.write(w, json.dumps({"TOKEN_A": SECRET}).encode())
    os.close(w)
    rc = BOOT.run(["--", "/bin/echo", "hi"], stdin_fd=r, deadline_s=1, harden=lambda: None,
                  execve=lambda path, argv, env: calls.append((path, argv, env)), prepare_home=lambda env: None, stderr=err)
    C.check("exec", [(c[0], c[1]) for c in calls], [("/bin/echo", ["/bin/echo", "hi"])])
    C.check("the secret is only in the exec environment, not in argv", (calls[0][2]["TOKEN_A"], SECRET in " ".join(calls[0][1])), (SECRET, False))
    try:
        os.fstat(r)
        closed = False
    except OSError:
        closed = True
    C.check("stdin was closed", closed, True)
    C.check("nothing on stderr", err.getvalue(), "")
    for argv in ([], ["--"], ["/bin/sh"], ["--", "no-such-cmd-wf"]):
        r, w = os.pipe()
        os.write(w, b"{}")
        os.close(w)
        c2 = []
        rc = BOOT.run(argv, stdin_fd=r, deadline_s=1, harden=lambda: None, execve=lambda *a: c2.append(a), prepare_home=lambda env: None, stderr=out_err())
        C.check("%r: no exec" % (argv,), (c2, rc in (BOOT.EXIT["usage"], BOOT.EXIT["not_found"])), ([], True))


@case("F6 the real script, `python3 -I -S bootstrap.py`: fails closed where PR_SET_DUMPABLE is unavailable, runs end to end on Linux")
def _():
    py = sys.executable
    payload = json.dumps({"TOKEN_A": SECRET})

    def go(argv, data):
        return subprocess.run([py, "-I", "-S", BOOT_PATH] + argv, input=data.encode(), capture_output=True, timeout=30)

    if not sys.platform.startswith("linux"):
        p = go(["--", "/usr/bin/env"], payload)
        C.check("non-Linux: refuses to deliver (hardening unavailable), nothing exec'd", (p.returncode, SECRET.encode() in p.stdout + p.stderr, p.stdout),
                (BOOT.EXIT["hardening_failed"], False, b""))
        print("# SKIPPED: the end-to-end exec of the bootstrap needs Linux (run in the container, see decisions). This is not a verification of it.")
        return
    home = os.path.join(ROOT, "e2e-tmp")
    p = go(["--", "/usr/bin/env"], payload)
    env = dict(l.split("=", 1) for l in p.stdout.decode().splitlines() if "=" in l)
    C.check("exit 0 and exactly allowlist + grant", (p.returncode, sorted(env)), (0, sorted(["PATH", "LANG", "TZ", "HOME", "TMPDIR", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "TOKEN_A"])))
    C.check("the value arrived", env.get("TOKEN_A"), SECRET)
    p = go(["--", "/bin/sh", "-c", "readlink /proc/self/fd/0; cat /proc/self/cmdline | tr '\\0' ' '; grep -E 'Core|dumpable' /proc/self/limits | head -1"], payload)
    out = p.stdout.decode()
    C.check("stdin is /dev/null for the harness; argv has no value", ("/dev/null" in out, SECRET in out), (True, False))
    p = go(["--", "/usr/bin/env"], json.dumps({"PATH": SECRET}))
    C.check("reserved name: rc, no output, no value", (p.returncode, p.stdout, SECRET.encode() in p.stderr), (BOOT.EXIT["reserved_name"], b"", False))
    del home


# ═══ G. exposures and delivery against the fake daemon (plan §8.3, §10.5; AC-14.6, AC-17.1, AC-3.7) ═══════
print("# store + delivery")
if sqlite3.sqlite_version_info < (3, 51, 3):
    if os.environ.get("WF_REQUIRE_STORE"):
        C.check("SQLite >= 3.51.3 (WF_REQUIRE_STORE is set)", sqlite3.sqlite_version, ">= 3.51.3")
    else:
        print("# SKIPPED: the exposure/delivery sections need SQLite >= 3.51.3 (this: %s); CI sets WF_REQUIRE_STORE=1. This is not a verification."
              % sqlite3.sqlite_version)
    HAVE_STORE = False
else:
    HAVE_STORE = True

if HAVE_STORE:
    import forgerun_testlib as FT  # noqa: E402
    from forgerun import obligations as OB  # noqa: E402

    class Rig:
        """One attempt: a store with a leased, bound attempt; a fence (controller) over a fake daemon; a created container."""

        def __init__(self, seal=False):
            self.world = FT.World(os.path.join(ROOT, uniq("w")), "w")
            self.k = self.world.lease()
            OB.bind_attempt(self.world.s, attempt_id=self.k["attempt_id"], holder=self.k["holder"], token=self.k["token"], node_id=FT.NODE,
                            node_binding_digest="d" * 64, runtime_id=FT.RUNTIME, profile="autonomous_isolated")
            self.fake = FD.FakeDocker(os.path.join(SOCKDIR, uniq("s")))
            self.fake.start()
            self.image = self.fake.add_image()
            self.runs = os.path.join(ROOT, uniq("runs"))
            os.makedirs(self.runs, mode=0o700)
            clock = FakeClock()
            self.fence = F.Fence(self.runs, "run-1", "att-1", clock=clock, roles=F.ProcessRoles(), sleeper=lambda s: clock.advance(1.0),
                                 allow_sticky=True, lease_reader=lambda: F.LeaseStatus(True, 10 ** 6), binding_reader=lambda: "D1", node_digest="D1",
                                 daemon_epoch=lambda: "e1", continuity=lambda: None, seal_recorder=lambda *a: None)
            self.fence.clock = clock
            self.fence.become_controller()
            self.fence.client = T.docker_client(self.fake.path, clock=clock, timeouts=self.fence.timeouts, **self.fence.hooks())
            self.fence.client.negotiate()
            c = T.docker_client(self.fake.path, allow_unfenced=True)
            c.negotiate()
            self.cid = c.container_create(uniq("pre"), {"Image": self.image, "Cmd": CR.bootstrap_command(["/bin/sh"])})["Id"]
            self.base = len([r for r in self.fake.seen() if r["method"] in ("POST", "PUT", "DELETE")])
            self.notes = {"TOKEN_A": CR.ExposureNote("expiring", "provider_console", "synthetic scope: repo contents, read-only"),
                          "TOKEN_B": CR.ExposureNote("static", "manual", "synthetic scope: nothing")}

        def prepared(self, *names):
            specs = ["%s=env:SYN_%s" % (n, n[-1]) for n in names]
            return prep(specs, {"SYN_A": SECRET, "SYN_B": SECRET_B}, profile="autonomous_isolated", registry=self._reg(), prerequisites_verified=True,
                        enforcement_verified=True)

        def _reg(self):
            r = Z.Registry()
            r.register(lambda **kw: True)
            return r

        def expose(self, prepared, request_prefix="exp"):
            return CR.record_exposures(self.world.s, prepared, holder=self.k["holder"], token=self.k["token"], attempt_id=self.k["attempt_id"],
                                       worker_obligation_id=None, notes=self.notes, request_prefix=request_prefix)

        def rows(self):
            return [tuple(r) for r in self.world.s._conn.execute(
                "SELECT grant_name, source_kind, declared_lifetime, declared_revocation, scope_note, profile FROM credential_exposures ORDER BY grant_name")]

        def mutating(self):
            return [r for r in self.fake.seen() if r["method"] in ("POST", "PUT", "DELETE")][self.base:]

        def close(self):
            self.fence.close()
            self.fake.stop()

    def force_seal(rig, sid="forced"):
        fd = os.open(os.path.join(rig.fence.path, "seal"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, json.dumps({"seal_id": sid}).encode())
        os.close(fd)

    def scan(rig, what_extra=()):
        """Everything a credential value must be absent from, after the value was delivered."""
        needles = (SECRET.encode(), SECRET_B.encode(), base64.b64encode(SECRET.encode()))
        hay = {}
        reqs = [{k: v for k, v in r.items() if k != "stdin_received"} for r in rig.fake.seen()]
        hay["daemon requests (argv, path, query, headers)"] = json.dumps(reqs, default=str).encode()
        hay["inspect of every container"] = json.dumps(rig.fake.containers, default=str).encode()
        hay["logs"] = "\n".join(LOGS).encode()
        for dirpath, _, files in os.walk(rig.runs):
            for fn in files:
                with open(os.path.join(dirpath, fn), "rb") as f:
                    hay["run file " + fn] = f.read()
        s = rig.world.s
        hay["store dump"] = "\n".join(s._conn.iterdump()).encode()
        for dirpath, _, files in os.walk(rig.world.repo):
            for fn in files:
                p = os.path.join(dirpath, fn)
                with open(p, "rb") as f:
                    hay["repo/store file " + fn] = f.read()
        out = os.path.join(rig.runs, "export.jsonl")
        s.export_jsonl(rig.world.run_id, out)
        with open(out, "rb") as f:
            hay["export"] = f.read()
        hay["extra"] = "".join(map(str, what_extra)).encode()
        return [(w, n[:8]) for w, data in hay.items() for n in needles if n in data]

    @case("G1 exposure rows are written (names, source kind, lifetime class, revocation, scope, profile) and carry no value")
    def _():
        rig = Rig()
        p = rig.prepared("TOKEN_A", "TOKEN_B")
        receipts = rig.expose(p)
        C.check("one row per grant", rig.rows(), [
            ("TOKEN_A", "env", "expiring", "provider_console", "synthetic scope: repo contents, read-only", "autonomous_isolated"),
            ("TOKEN_B", "env", "static", "manual", "synthetic scope: nothing", "autonomous_isolated")])
        C.check("receipts name the grants", sorted(r["grant_name"] for r in receipts), ["TOKEN_A", "TOKEN_B"])
        again = rig.expose(p)
        C.check("the same request again is idempotent (no duplicate rows)", (len(rig.rows()), [r["exposure_id"] for r in again]),
                (2, [r["exposure_id"] for r in receipts]))
        rig.close()

    @case("G2 a secret-shaped scope note refuses the whole recording; a missing note refuses before any row; nothing is delivered")
    def _():
        rig = Rig()
        p = rig.prepared("TOKEN_A", "TOKEN_B")
        bad = dict(rig.notes, TOKEN_B=CR.ExposureNote("static", "manual", "token=%s" % SECRET_B))
        rig.notes = bad
        e = err_of(lambda: rig.expose(p))
        C.check("refused", type(e).__name__, "ValueError")
        C.check("  the value is not in the refusal", SECRET_B in whole(e), False)
        C.check("  and no row for TOKEN_A either (every note is validated before the first row)", rig.rows(), [])
        rig.notes = {"TOKEN_A": bad["TOKEN_A"]}
        C.check("a grant without a note", (code_of(lambda: rig.expose(p)), rig.rows()), ("ValueError", []))
        C.check("delivery after a failed recording is refused, zero daemon requests", (code_of(lambda: CR.deliver(rig.fence, p, container_id=rig.cid, creation_daemon_epoch="e1")),
                                                                                       len(rig.mutating())), ("RuntimeError", 0))
        rig.close()

    @case("G3 the delivery: exactly one JSON object on the attach stdin, inside the hold; the value is nowhere else")
    def _():
        rig = Rig()
        p = rig.prepared("TOKEN_A", "TOKEN_B")
        rig.expose(p)
        sess = CR.deliver(rig.fence, p, container_id=rig.cid, creation_daemon_epoch="e1")
        frames = list(sess.iter_frames())
        sess.close()
        got = [r for r in rig.fake.seen("POST", "attach")]
        C.check("one attach", len(got), 1)
        C.check("stdin is exactly the grants object", json.loads(rig.fake.stdin_of(got[0]).decode()), {"TOKEN_A": SECRET, "TOKEN_B": SECRET_B})
        C.check("  and at most 64 KiB", len(rig.fake.stdin_of(got[0])) <= 65536, True)
        C.check("the order of mutating ops: attach, start", [(r["method"], r["path"].rsplit("/", 1)[-1]) for r in rig.mutating() if r["path"].endswith(("attach", "start"))],
                [("POST", "attach"), ("POST", "start")])
        evs = [json.loads(l) for l in open(os.path.join(rig.fence.path, "ops.journal"), "rb").read().splitlines() if l]
        gw = [e for e in evs if e.get("ev") == "grants_written"]
        C.check("grants_written journaled with names only", [e["names"] for e in gw], [["TOKEN_A", "TOKEN_B"]])
        C.check("the exposure rows were there before the attach (they exist and were written first)", len(rig.rows()), 2)
        C.check("output streaming works after the hold", frames[0][0], "stdout")
        C.check("the lock is free (nothing is streamed under ops.lock)", rig.fence is not None and not rig.fence._hold, True)
        C.check("the container's recorded command has no value", SECRET in json.dumps(rig.fake.containers, default=str), False)
        C.check("scan: daemon requests, inspect, logs, run files, store dump, repo files, export", scan(rig), [])
        sess2 = err_of(lambda: sess.write(b"late"))
        C.check("a write after the hold is a FenceViolation (AC-14.6)", type(sess2).__name__, "FenceViolation")
        rig.close()

    @case("G4 delivery refuses without exposure receipts, for part of the grants, and for a prepared object of another set; zero requests")
    def _():
        rig = Rig()
        p = rig.prepared("TOKEN_A", "TOKEN_B")
        C.check("no exposures", (code_of(lambda: CR.deliver(rig.fence, p, container_id=rig.cid, creation_daemon_epoch="e1")), len(rig.mutating())), ("RuntimeError", 0))
        rig.expose(rig.prepared("TOKEN_A"))
        C.check("an exposure for fewer grants than delivered", (code_of(lambda: CR.deliver(rig.fence, p, container_id=rig.cid, creation_daemon_epoch="e1")),
                                                                 len(rig.mutating())), ("RuntimeError", 0))
        rig.close()

    @case("G5 sealed attempt: no credential byte, the exposure rows stay; epoch changed: refused before attach")
    def _():
        rig = Rig()
        p = rig.prepared("TOKEN_A")
        rig.expose(p)
        force_seal(rig, "s1")
        e = err_of(lambda: CR.deliver(rig.fence, p, container_id=rig.cid, creation_daemon_epoch="e1"))
        C.check("attempt_sealed", getattr(e, "code", e), "attempt_sealed")
        C.check("zero stdin bytes, zero attach", [x for x in rig.fake.seen("POST", "attach")], [])
        C.check("the exposure rows were not erased", len(rig.rows()), 1)
        C.check("scan after a refused delivery", scan(rig, [whole(e)]), [])
        rig.close()
        rig = Rig()
        p = rig.prepared("TOKEN_A")
        rig.expose(p)
        e = err_of(lambda: CR.deliver(rig.fence, p, container_id=rig.cid, creation_daemon_epoch="e0"))
        C.check("epoch_changed", getattr(e, "code", e), "epoch_changed")
        C.check("no attach, no start, no kill (nothing was started)", [r["path"] for r in rig.mutating() if r["path"].endswith(("attach", "start", "kill"))], [])
        rig.close()

    @case("G6 a failure after start kills the container by id (a new hold, the obligation stays held); a refused kill is reported, never hidden")
    def _():
        rig = Rig()
        p = rig.prepared("TOKEN_A")
        rig.expose(p)
        real_start = rig.fence.client.container_start

        def start_then_fail(cid, **kw):
            real_start(cid, **kw)
            raise WorkerError("timeout", "synthetic: the response to start was lost", {})
        rig.fence.client.container_start = start_then_fail
        e = err_of(lambda: CR.deliver(rig.fence, p, container_id=rig.cid, creation_daemon_epoch="e1"))
        C.check("the original failure surfaces", getattr(e, "code", e), "timeout")
        C.check("a kill by id followed", [r["path"].rsplit("/", 2)[-2:] for r in rig.fake.seen("POST", "kill")], [[rig.cid, "kill"]])
        C.check("  reported in the detail", e.detail.get("kill"), "sent")
        C.check("no credential byte reached the daemon (the write never ran)", [bool(x.get("stdin_received")) for x in rig.fake.seen("POST", "attach")], [False])
        C.check("scan", scan(rig, [whole(e)]), [])
        rig.close()
        rig = Rig()
        p = rig.prepared("TOKEN_A")
        rig.expose(p)
        real_start = rig.fence.client.container_start

        def start_then_seal(cid, **kw):
            real_start(cid, **kw)
            force_seal(rig, "s2")
        rig.fence.client.container_start = start_then_seal
        e = err_of(lambda: CR.deliver(rig.fence, p, container_id=rig.cid, creation_daemon_epoch="e1"))
        C.check("seal during the hold: attempt_sealed, and the kill is refused and reported", (getattr(e, "code", e), e.detail.get("kill")),
                ("attempt_sealed", "refused:attempt_sealed"))
        C.check("no stdin byte", [bool(x.get("stdin_received")) for x in rig.fake.seen("POST", "attach")], [False])
        rig.close()

    @case("G7 a payload over 64 KiB is refused at preparation (credential_unavailable / payload_too_large): no row, no request")
    def _():
        rig = Rig()
        before = len(rig.fake.seen())
        names = ["TOKEN_%s" % c for c in "ABCDE"]
        specs = ["%s=env:SYN_%s" % (n, n[-1]) for n in names]
        env = {"SYN_%s" % c: "x" * 16000 for c in "ABCDE"}
        e = err_of(lambda: prep(specs, env, profile="autonomous_isolated", registry=rig._reg(), prerequisites_verified=True, enforcement_verified=True))
        C.check("refused", (getattr(e, "code", e), e.detail.get("reason")), ("credential_unavailable", "payload_too_large"))
        C.check("nothing recorded, nothing sent", (rig.rows(), len(rig.fake.seen()) - before), ([], 0))
        rig.close()

    @case("G8 resolver failures never reach the store or the daemon: no exposure row, no request, no launch")
    def _():
        rig = Rig()
        before = len(rig.fake.seen())
        e = err_of(lambda: prep(["TOKEN_A=env:SYN_MISSING"], {}, profile="autonomous_isolated", registry=rig._reg(), prerequisites_verified=True, enforcement_verified=True))
        C.check("credential_unavailable", getattr(e, "code", e), "credential_unavailable")
        C.check("no exposure rows, no daemon request", (rig.rows(), len(rig.fake.seen()) - before), ([], 0))
        rig.close()

    @case("G9 a stale holder cannot record an exposure; the refusal carries no value")
    def _():
        rig = Rig()
        p = rig.prepared("TOKEN_A")
        e = err_of(lambda: CR.record_exposures(rig.world.s, p, holder="someone-else", token=rig.k["token"], attempt_id=rig.k["attempt_id"],
                                               worker_obligation_id=None, notes=rig.notes, request_prefix="x"))
        C.check("refused by the store", type(e).__name__, "StoreError")
        C.check("no row; value absent", (rig.rows(), SECRET in whole(e)), ([], False))
        rig.close()

_wd.cancel()
T.cleanup(ROOT)
T.cleanup(SOCKDIR)
C.done()
