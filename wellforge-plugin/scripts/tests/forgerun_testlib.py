#!/usr/bin/env python3
"""Shared helpers for the forgerun suites (plain-Python style: check() counters, exit 1).

Also a tiny child-process driver (`python forgerun_testlib.py <command> ...`): crash hooks
are installed only here, in a test process, never by production code or an environment
variable. Commands:

  open <start_dir>                     open the store, print {"repository_id", "migrated"}
  open-wait <start_dir>                same, but block on stdin ("go") first - a barrier
                                       with no sleeping and no polling
  crash-open <point> <start_dir>       open the store, exiting 137 at the named crash point
  v2 ...                               prefix: install the synthetic v2 migration first
  effect-caller <start_dir> <json>     the caller of an external effect: record_effect_intent,
                                       print "intended", block on stdin (the effect "runs" while
                                       the parent drives another process), then confirm_effect,
                                       print "confirmed". The json holds task_id, holder, token,
                                       effect_id, kind, intent, verification, evidence.
  write-meanwhile <start_dir> <json>   a second process: open with the shortest busy timeout, record
                                       one fact on run_id and print the result - or the error code

Run the suites with a SQLite >= 3.51.3 Python, e.g.
  uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-db.test.py
"""
import json
import os
import shutil
import subprocess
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
        """fn() must raise StoreError with exactly this code."""
        from forgerun.errors import StoreError
        try:
            fn()
        except StoreError as e:
            self.check(desc, e.code, code)
            return e
        except Exception as e:  # noqa: BLE001 - report whatever came out
            self.check(desc, "%s: %s" % (type(e).__name__, e), code)
            return None
        self.check(desc, "no error", code)
        return None

    def done(self):
        print("\n%s: %d passed, %d failed" % (self.name, self.passed, self.failed))
        sys.exit(1 if self.failed else 0)


def need_supported_sqlite():
    import sqlite3
    if sqlite3.sqlite_version_info < (3, 51, 3):
        sys.stderr.write(
            "this suite needs a Python linking SQLite >= 3.51.3 (this one: %s). Run it with "
            "`uv run --managed-python --python 3.13 python <suite>`\n" % sqlite3.sqlite_version)
        sys.exit(2)


def git(cwd, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    out = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True,
                         env=env)
    if out.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), out.stderr))
    return out.stdout


def make_tmp():
    """A temp root with symlinks resolved (macOS /var -> /private/var)."""
    return os.path.realpath(tempfile.mkdtemp(prefix="forgerun-test-"))


def make_repo(root, name="repo"):
    d = os.path.join(root, name)
    os.makedirs(d)
    git(d, "init", "-q", "-b", "main")
    for k, v in (("user.email", "t@t"), ("user.name", "T"), ("commit.gpgsign", "false")):
        git(d, "config", k, v)
    os.makedirs(os.path.join(d, "specs"))
    with open(os.path.join(d, "specs", "keep.md"), "w") as f:
        f.write("x\n")
    git(d, "add", "-A")
    git(d, "commit", "-q", "-m", "init")
    return d


def add_worktree(repo, name):
    wt = os.path.join(os.path.dirname(repo), name)
    git(repo, "worktree", "add", "-q", wt, "-b", name)
    return os.path.realpath(wt)


def tree_listing(root):
    """Every path under root (files, dirs, symlinks), relative and sorted."""
    out = []
    for dp, dns, fns in os.walk(root):
        for n in dns + fns:
            out.append(os.path.relpath(os.path.join(dp, n), root))
    return sorted(out)


def find_dbs(root):
    return [p for p in tree_listing(root) if os.path.basename(p).startswith("runstate")]


def mode(path):
    return os.stat(path).st_mode & 0o777


def cleanup(root):
    for dp, dns, _ in os.walk(root):
        for n in dns:
            try:
                os.chmod(os.path.join(dp, n), 0o700)
            except OSError:
                pass
    shutil.rmtree(root, ignore_errors=True)


def spawn(args, stdin=None):
    return subprocess.Popen([sys.executable, os.path.join(HERE, "forgerun_testlib.py")] + list(args),
                            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


# ── synthetic v2 migration: lets the suites exercise v1 -> v2 and mid-migration crashes ──
def install_synthetic_v2():
    from forgerun import migrations
    if migrations.SCHEMA_VERSION >= 2:
        return
    migrations.MIGRATIONS.append(
        (2, ["CREATE TABLE synthetic_v2 (k TEXT PRIMARY KEY)",
             "INSERT INTO synthetic_v2 VALUES ('applied')"]))
    migrations.SCHEMA_VERSION = 2


def _effect_caller(start, spec):
    from forgerun import Store
    s = Store.open(start)
    common = dict(task_id=spec["task_id"], holder=spec["holder"], token=spec["token"],
                  effect_id=spec["effect_id"])
    s.record_effect_intent(request_id="ec-intent", kind=spec["kind"], intent=spec["intent"],
                           verification=spec["verification"], **common)
    # no transaction may be open here: the "effect" happens between the two calls
    print(json.dumps({"stage": "intended", "in_transaction": s._conn.in_transaction}), flush=True)
    sys.stdin.readline()
    s.confirm_effect(request_id="ec-confirm", outcome="done", evidence=spec["evidence"], **common)
    print(json.dumps({"stage": "confirmed"}), flush=True)
    s.close()
    return 0


def _write_meanwhile(start, spec):
    from forgerun import Store
    from forgerun.errors import StoreError
    s = Store.open(start, busy_timeout_ms=100)  # the shortest: a held write lock fails fast
    try:
        out = s.record_fact(request_id=spec["request_id"], run_id=spec["run_id"], kind="agent",
                            data={"by": "second-process"})
        print(json.dumps({"ok": True, "journal_id": out["journal_id"]}))
        return 0
    except StoreError as e:
        print(json.dumps({"ok": False, "error": e.code}))
        return 1
    finally:
        s.close()


def _driver(argv):
    from forgerun import hooks, Store
    from forgerun.errors import StoreError
    if argv and argv[0] == "effect-caller":
        return _effect_caller(argv[1], json.loads(argv[2]))
    if argv and argv[0] == "write-meanwhile":
        return _write_meanwhile(argv[1], json.loads(argv[2]))
    if argv and argv[0] == "v2":
        install_synthetic_v2()
        argv = argv[1:]
    cmd = argv[0]
    migrated = []
    hooks.install("mid_migration", lambda: migrated.append(1))
    if cmd == "open-wait":
        sys.stdin.readline()
    elif cmd == "crash-open":
        point = argv[1]
        hooks.install(point, lambda: os._exit(137))
    start = argv[-1]
    try:
        s = Store.open(start)
    except StoreError as e:
        print(json.dumps({"error": e.code}))
        return 3
    info = s.info()
    print(json.dumps({"repository_id": info["repository_id"], "migrated": bool(migrated),
                      "schema_version": info["schema_version"]}))
    s.close()
    return 0


if __name__ == "__main__":
    sys.exit(_driver(sys.argv[1:]))
