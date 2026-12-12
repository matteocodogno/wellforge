#!/usr/bin/env python3
"""Shared helpers for the forgeworker suites (plain-Python style: check() counters, exit 1).

Standard library only; no SQLite needed. Run a suite with any Python >= 3.9, bytecode writing
left at its default (CI parity: the suites must pass with PYTHONDONTWRITEBYTECODE unset), e.g.
  uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-base.test.py
"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)


class Checker:
    def __init__(self, name):
        self.name = name
        self.passed = 0
        self.failed = 0

    def check(self, desc, got, want):
        if got == want:
            self.passed += 1
        else:
            self.failed += 1
            print("  FAIL: %s\n        want %r\n        got  %r" % (desc, want, got))

    def true(self, desc, got):
        self.check(desc, bool(got), True)

    def raises(self, desc, code, fn):
        """fn() must raise WorkerError with exactly this code; returns the error (or None)."""
        from forgeworker.errors import WorkerError
        try:
            fn()
        except WorkerError as e:
            self.check(desc, e.code, code)
            return e
        except Exception as e:  # noqa: BLE001 - report whatever came out
            self.check(desc, "%s: %s" % (type(e).__name__, e), code)
            return None
        self.check(desc, "no error", code)
        return None

    def raises_exc(self, desc, exc_type, fn):
        try:
            fn()
        except exc_type:
            self.check(desc, True, True)
            return
        except Exception as e:  # noqa: BLE001
            self.check(desc, "%s: %s" % (type(e).__name__, e), exc_type.__name__)
            return
        self.check(desc, "no error", exc_type.__name__)

    def done(self):
        print("\n%s: %d passed, %d failed" % (self.name, self.passed, self.failed))
        sys.exit(1 if self.failed else 0)


def make_tmp():
    """A private temp root with symlinks resolved (macOS /var -> /private/var)."""
    d = os.path.realpath(tempfile.mkdtemp(prefix="forgeworker-test-"))
    os.chmod(d, 0o700)
    return d


def cleanup(path):
    shutil.rmtree(path, ignore_errors=True)


def mode(path):
    return os.lstat(path).st_mode & 0o7777


def repo_root():
    return os.path.dirname(os.path.dirname(SCRIPTS))


def peer_policy(**kw):
    """The endpoint policy of the in-process fake daemon: its peer is THIS process (same euid). `allow_sticky`
    because the sockets live under /tmp (macOS: /private/tmp, sticky). Tests that exercise a refusal pass their own."""
    from forgeworker import dockerapi as D
    kw.setdefault("allow_sticky", True)
    peers = kw.pop("peers", None) or [D.TrustedPeer(uid=os.geteuid())]
    return D.EndpointPolicy(peers, **kw)


def docker_client(path, **kw):
    """A `DockerClient` of a fake daemon with the test endpoint policy (the policy is mandatory, A1)."""
    from forgeworker import dockerapi as D
    kw.setdefault("endpoint", peer_policy())
    return D.DockerClient(path, **kw)


def trusted_peers():
    """The explicit allowlist a test registers a runtime with: this process's uid (the fake daemon is in-process)."""
    return [{"uid": os.geteuid()}]


class fake_leaf_stat:
    """Context manager: the directory-relative `os.lstat(name, dir_fd=...)` of one socket leaf reports another owner, group and
    mode (what `fs.check_socket_path` reads), so a root-owned 0660 `dockerd` socket can be examined without being root.
    Nothing on disk changes; `os.lstat(path)` without a dir_fd (the connection identity check) is untouched."""

    def __init__(self, name, uid=None, gid=None, mode=None):
        self.name, self.uid, self.gid, self.mode = name, uid, gid, mode

    def __enter__(self):
        self._real = real = os.lstat

        def lstat(path, *a, **k):
            st = real(path, *a, **k)
            if k.get("dir_fd") is None or os.fspath(path) != self.name:
                return st
            f = list(st)
            if self.mode is not None:
                f[0] = (st.st_mode & ~0o7777) | self.mode
            if self.uid is not None:
                f[4] = self.uid
            if self.gid is not None:
                f[5] = self.gid
            return os.stat_result(f)
        os.lstat = lstat
        return self

    def __exit__(self, *exc):
        os.lstat = self._real


# ── WF-008B A19: the platform scope of autonomous execution ─────────────────────────────────────────────
# Production supports autonomous execution on Linux only (forgeworker.support). A suite that exercises autonomous nodes or
# the deferred native-macOS paths on whatever host it runs on calls `exercise_deferred_autonomous()` once, in-process and
# explicitly; the refusal itself is pinned by the suites' A19 cases, which run under `autonomous_platforms(...)`.
def exercise_deferred_autonomous():
    from forgeworker import support as SUP
    SUP.AUTONOMOUS_PLATFORMS = ("linux", "darwin")


class autonomous_platforms:
    """Context manager: run a block with exactly these supported platforms (production default: `("linux",)`)."""

    def __init__(self, *platforms):
        self.platforms = tuple(platforms)

    def __enter__(self):
        from forgeworker import support as SUP
        self.old, SUP.AUTONOMOUS_PLATFORMS = SUP.AUTONOMOUS_PLATFORMS, self.platforms
        return self

    def __exit__(self, *exc):
        from forgeworker import support as SUP
        SUP.AUTONOMOUS_PLATFORMS = self.old
        return False
