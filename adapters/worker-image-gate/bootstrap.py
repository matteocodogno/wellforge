#!/usr/local/bin/python3 -I -S
"""WellForge worker image: credential bootstrap (plan.md section 10.3; ADR 20261207-credential-delivery-and-resolver).

Installed read-only in the image as /opt/wellforge/bootstrap.py and started as
    /usr/local/bin/python3 -I -S /opt/wellforge/bootstrap.py -- <harness command and arguments>
(`-I`: no environment, no user site, no cwd on the path; `-S`: no `site`). Standard library only.

It reads ONE JSON object `{"NAME": "value", ...}` (at most 64 KiB, within a deadline, never from a terminal) from
stdin, which the controller writes only inside the bootstrap hold, then closes stdin, builds the worker environment
from an explicit allowlist plus those grants, and `exec`s the harness. Nothing is read from this process's own
environment. Credential values are never written anywhere by this script (no file, no argv, no diagnostics); a
diagnostic names a reason and, for a reserved name, the name, never a value. The host applies the same name policy
(`forgeworker/credentials.py`, pinned equal by the test suite); this is the re-validation inside the image.

Hardening before the first read: `PR_SET_DUMPABLE=0` and `RLIMIT_CORE=0` (Linux). Where that cannot be applied the
script refuses to read anything (exit 68): there is no flag or variable to skip it.
"""
import json
import os
import re
import select
import stat
import sys
import time

MAX_PAYLOAD = 64 * 1024
MAX_VALUE = 16 * 1024
DEADLINE_S = 30.0
HOME = "/tmp/wf-home"
FIXED_PATH = "/usr/local/bin:/usr/bin:/bin"
ENV_ALLOWLIST = (("PATH", FIXED_PATH), ("LANG", "C.UTF-8"), ("TZ", "UTC"), ("HOME", HOME), ("TMPDIR", "/tmp"),
                 ("CLAUDE_CONFIG_DIR", HOME + "/.claude"), ("CODEX_HOME", HOME + "/.codex"))

# WF-008C: under controlled-egress the controller passes `--egress-proxy` (a flag: it carries no value, so no input reaches the
# environment through it) and the harness gets exactly these fixed variables. HTTPS only: the forwarder speaks CONNECT, and a
# plain-HTTP proxy variable would hand cleartext requests to whatever holds the port. They are a convenience, never the boundary.
EGRESS_PROXY_ENV = (("HTTPS_PROXY", "http://127.0.0.1:3128"), ("https_proxy", "http://127.0.0.1:3128"))
# I10 (WF-008C): fixed, non-secret values under controlled egress, never grants: the harness makes no non-essential request
# (telemetry, update checks, error reporting) and never tries to update itself. A destination outside the profile is refused by
# the relay anyway; these keep a harness from failing on, or retrying, traffic it does not need.
EGRESS_FIXED_ENV = (("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"), ("DISABLE_AUTOUPDATER", "1"))

NAME_PATTERN = r"^[A-Z][A-Z0-9_]{0,63}$"
_NAME = re.compile(NAME_PATTERN)
# The denylist (plan 10.1), compared case-folded. Kept equal to forgeworker/credentials.py by the suite.
RESERVED_EXACT = ("PATH", "HOME", "TMPDIR", "LANG", "TZ", "PWD", "SHELL", "USER", "LOGNAME", "IFS", "PROXY",
                  "CLAUDE_CONFIG_DIR", "CODEX_HOME", "NODE_OPTIONS", "NODE_PATH", "NODE_EXTRA_CA_CERTS", "BASH_ENV", "ENV",
                  "ZDOTDIR", "JAVA_TOOL_OPTIONS", "PERL5OPT", "PERL5LIB", "RUBYOPT", "RUBYLIB", "ANTHROPIC_CUSTOM_HEADERS",
                  "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "AWS_CA_BUNDLE", "PIP_CERT",
                  "CARGO_HTTP_CAINFO", "GOPROXY", "GOFLAGS", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME")
RESERVED_PREFIXES = ("LD_", "DYLD_", "PYTHON", "DOCKER_", "GIT_", "SSH_", "OTEL_", "PIP_", "UV_", "NPM_CONFIG_")
RESERVED_SUFFIXES = ("_BASE_URL", "_PROXY", "_INDEX_URL", "_REGISTRY", "_CA_BUNDLE")

EXIT = {"usage": 64, "bad_payload": 65, "malformed_name": 69, "reserved_name": 66, "stdin_timeout": 67,
        "hardening_failed": 68, "payload_too_large": 70, "stdin_tty": 71, "home_unsafe": 72, "not_found": 127}


class BootstrapError(Exception):
    def __init__(self, code, message=""):
        super().__init__(message)
        self.code = code
        self.message = message or code


def name_problem(name):
    """None, "reserved" or "malformed_name". The denylist is checked first, case-folded (a lower-case proxy
    variable is reserved, not merely malformed)."""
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
        # a malformed name is never echoed (it may be anything); a reserved one is a known, non-secret identifier
        raise BootstrapError("reserved_name" if why == "reserved" else "malformed_name",
                             ("reserved name %s" % name) if why == "reserved" else "malformed grant name")


def harden():
    """PR_SET_DUMPABLE=0 and RLIMIT_CORE=0 before any credential byte is read. Linux only; fails closed elsewhere."""
    if not sys.platform.startswith("linux"):
        raise BootstrapError("hardening_failed", "PR_SET_DUMPABLE is unavailable on this platform")
    try:
        import ctypes
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(4, 0, 0, 0, 0) != 0:          # PR_SET_DUMPABLE
            raise OSError(ctypes.get_errno(), "prctl")
    except BootstrapError:
        raise
    except Exception as e:  # noqa: BLE001
        raise BootstrapError("hardening_failed", "could not apply PR_SET_DUMPABLE/RLIMIT_CORE: %s" % type(e).__name__) from None


def read_payload(fd, *, deadline_s=DEADLINE_S, max_bytes=MAX_PAYLOAD):
    """Read stdin to EOF: bounded, within a deadline, never from a terminal."""
    try:
        if os.isatty(fd):
            raise BootstrapError("stdin_tty", "stdin is a terminal: credentials are never read interactively")
    except OSError:
        raise BootstrapError("bad_payload", "stdin is not readable") from None
    end = time.monotonic() + deadline_s
    chunks, total = [], 0
    while True:
        left = end - time.monotonic()
        if left <= 0:
            raise BootstrapError("stdin_timeout", "the credential payload did not complete within the deadline")
        ready, _, _ = select.select([fd], [], [], left)
        if not ready:
            raise BootstrapError("stdin_timeout", "the credential payload did not complete within the deadline")
        chunk = os.read(fd, min(8192, max_bytes + 1 - total))
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        total += len(chunk)
        if total > max_bytes:
            raise BootstrapError("payload_too_large", "the credential payload exceeds %d bytes" % max_bytes)


def _pairs(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate")
        out[k] = v
    return out


def _no_const(_):
    raise ValueError("constant")


def parse_payload(data):
    """One JSON object of name -> non-empty string (no NUL, at most 16 KiB each). Diagnostics never carry a value."""
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_no_const)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise BootstrapError("bad_payload", "the credential payload is not one valid JSON object") from None
    if not isinstance(obj, dict):
        raise BootstrapError("bad_payload", "the credential payload is not a JSON object")
    for k, v in obj.items():
        if not isinstance(k, str) or not isinstance(v, str) or not v or "\0" in v or len(v.encode("utf-8")) > MAX_VALUE:
            raise BootstrapError("bad_payload", "a grant value is not a non-empty string within bounds")
    return obj


def build_env(grants):
    """The allowlist plus the grants. Never this process's own environment; a grant cannot shadow an allowlist key."""
    env = dict(ENV_ALLOWLIST)
    for name in grants:
        check_name(name)
        if name in env:
            raise BootstrapError("reserved_name", "reserved name %s" % name)
    env.update(grants)
    return env


def prepare_home(env):
    """The run-owned HOME, CLAUDE_CONFIG_DIR and CODEX_HOME on the tmpfs (0700, ours, no symlink). Creates nothing elsewhere."""
    old = os.umask(0o077)
    try:
        for path in (env["HOME"], env["CLAUDE_CONFIG_DIR"], env["CODEX_HOME"]):
            try:
                os.mkdir(path, 0o700)
            except FileExistsError:
                pass
            except OSError:
                raise BootstrapError("home_unsafe", "cannot create the run-owned HOME") from None
            st = os.lstat(path)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
                raise BootstrapError("home_unsafe", "the run-owned HOME is not a private directory of this user")
    finally:
        os.umask(old)


def _detach_stdin(fd):
    """Close the credential pipe; for fd 0 point it at /dev/null so the harness never inherits the pipe."""
    if fd == 0:
        null = os.open(os.devnull, os.O_RDONLY)
        os.dup2(null, 0)
        os.close(null)
    else:
        os.close(fd)


def _resolve(cmd):
    if os.sep in cmd:
        return cmd if os.access(cmd, os.X_OK) and os.path.isfile(cmd) else None
    for d in FIXED_PATH.split(":"):
        p = os.path.join(d, cmd)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def run(argv, *, stdin_fd=0, deadline_s=DEADLINE_S, harden=harden, execve=os.execve, prepare_home=prepare_home, stderr=None):
    """Returns an exit status when it does not exec. `harden`/`execve`/`prepare_home` are the test seam of the
    library function; the script's `main()` takes no flag and reads no variable."""
    err = stderr if stderr is not None else sys.stderr
    try:
        egress_proxy = bool(argv) and argv[0] == "--egress-proxy"
        if egress_proxy:
            argv = argv[1:]
        if not argv or argv[0] != "--" or len(argv) < 2:
            raise BootstrapError("usage", "usage: bootstrap.py [--egress-proxy] -- <command> [args...]")
        cmd = argv[1:]
        harden()
        grants = parse_payload(read_payload(stdin_fd, deadline_s=deadline_s))
        _detach_stdin(stdin_fd)
        env = build_env(grants)
        if egress_proxy:
            for k, _ in EGRESS_FIXED_ENV:
                if k in env:                    # a grant can never set or shadow one of the fixed values
                    raise BootstrapError("reserved_name", "reserved name %s" % k)
            env.update(EGRESS_PROXY_ENV)        # after the grants: a grant can never name these (proxy names are reserved)
            env.update(EGRESS_FIXED_ENV)
        path = _resolve(cmd[0])
        if path is None:
            raise BootstrapError("not_found", "command not found: %s" % cmd[0].split(os.sep)[-1][:64])
        prepare_home(env)
    except BootstrapError as e:
        err.write("wf-bootstrap: %s\n" % e.message)
        return EXIT[e.code]
    execve(path, [path] + cmd[1:], env)
    return None


def main():
    sys.exit(run(sys.argv[1:]))


if __name__ == "__main__":
    main()
