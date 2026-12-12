#!/usr/bin/env python3
"""D-UMASK-1 (WF-009, specs/20261211-headless-runner decisions.md): the runner's own state is owner-only whatever the
operator's umask, and unsafe pre-existing state is refused, never repaired (`forgesched/privstate.py`).

1. The original failure, reproduced: under umask 0002 a plain `git init --bare` (what `ensure_run_repo` did) leaves
   repo.git group-writable, `privstate.check_state` reports it and WF-008A's own path rule refuses `repo.git/objects`.
2. Under umask 0002, 0022 and 0077, each in its own child process (the umask is the child's, set by subprocess): the
   runner's real code creates repo.git (`ensure_run_repo`), opens the store, builds `RunRepo` and runs the repository
   operations a run performs (fetch_base, snapshot, publish, overlay_input, scratch_checkout), then the runner-side gate
   runner in that checkout. Afterwards no runner-owned entry is group/other-writable and WF-008A accepts repo.git/objects.
3. The detection rules: owner, write bits, the walked and directory-only parts, symlinks, the bounds.
4. Refusal through the CLI: `serve` refuses `state_unsafe` before anything else, `doctor` reports the failed check with the
   action and the paths; neither changes a mode.
"""
import json
import os
import sqlite3
import stat
import subprocess
import sys
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, SCRIPTS)
import forgeworker_testlib as T  # noqa: E402

from forgesched import SchedError  # noqa: E402
from forgesched import privstate as PS  # noqa: E402
from forgeworker import fs as WFS  # noqa: E402

if sqlite3.sqlite_version_info < (3, 51, 3):
    sys.stderr.write("this suite needs a Python linking SQLite >= 3.51.3 (the store); this one: %s\n" % sqlite3.sqlite_version)
    sys.exit(2)
C = T.Checker("forgesched-privstate")
ROOT = T.make_tmp()
STICKY = ROOT.startswith("/tmp/") or ROOT.startswith("/private/tmp/")
CLI = os.path.join(SCRIPTS, "forge-sched.py")
GIT_ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@invalid"] + list(args), check=True,
                          capture_output=True, text=True, env=GIT_ENV).stdout.strip()


def unsafe_entries(top):
    out = []
    for root, dirs, files in os.walk(top):
        for n in dirs + files:
            p = os.path.join(root, n)
            st = os.lstat(p)
            if not stat.S_ISLNK(st.st_mode) and st.st_mode & 0o022:
                out.append(os.path.relpath(p, top))
    return sorted(out)


def chain_ok(path):
    try:
        WFS.check_path_chain(path, allow_sticky=STICKY)
        return "ok"
    except Exception as e:  # noqa: BLE001
        return getattr(e, "code", type(e).__name__)


# a source repository with one commit (the "operator's repo" a run's base comes from)
SRC = os.path.join(ROOT, "src")
os.makedirs(SRC, 0o700)
git(SRC, "init", "-q", "-b", "main")
with open(os.path.join(SRC, "a.txt"), "w") as f:
    f.write("a\n")
git(SRC, "add", "-A")
git(SRC, "commit", "-q", "-m", "chore: base")
BASE = git(SRC, "rev-parse", "HEAD")

CHILD = textwrap.dedent(r'''
    import importlib.util, json, os, sys
    scripts, state, src, base = sys.argv[1:5]
    sys.path.insert(0, scripts)
    sp = importlib.util.spec_from_file_location("forge_sched_cli", os.path.join(scripts, "forge-sched.py"))
    fs = importlib.util.module_from_spec(sp); sp.loader.exec_module(fs)
    from forgerun import Store
    from forgesched import delivery as DL
    sticky = state.startswith(("/tmp/", "/private/tmp/"))
    os.mkdir(state, 0o700)
    repo = fs.ensure_run_repo(os.path.join(state, "repo.git"))
    store = Store.open(repo)
    store.close()
    rr = DL.RunRepo(state, allow_sticky=sticky)
    rr.fetch_base(src, base)
    ws = os.path.join(state, "ws")
    os.mkdir(ws, 0o700)
    for name, text in (("a.txt", "a\n"), ("b.txt", "b\n")):
        with open(os.path.join(ws, name), "w") as f:
            f.write(text)
    sha = rr.snapshot(ws, base, subject="feat: b", body="", date=1700000000)
    ref = rr.publish("2026-12-12T00-00-00Z-headless-0001-demo-abcdef12", sha)
    eph = rr.overlay_input(sha, {"verdict.json": b"{}"})
    co = rr.scratch_checkout(sha)
    # the runner-side gate command (native-gate.py record-review in production) writes into that checkout: run the real
    # default gate runner with a stand-in command that creates a directory, a file and a git commit there
    from forgesched import supervisor as SV
    class _Sup:
        repo = rr
    rc, out = SV.Supervisor._default_gate_runner(_Sup(), ["sh", "-c", "mkdir -p .forge/gate && echo x > .forge/gate/f && "
        "git add -A && git -c gc.auto=0 -c maintenance.auto=false -c user.name=g -c user.email=g@invalid commit -q -m 'chore: gate'"], co)
    def _mode(p):
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            return 0
        return 0 if os.path.islink(p) else st.st_mode
    gate_unsafe = sorted(os.path.relpath(os.path.join(r, n), co) for r, ds, fs_ in os.walk(co) for n in ds + fs_
                         if _mode(os.path.join(r, n)) & 0o022)
    import shutil
    shutil.rmtree(co)
    shutil.rmtree(ws)
    print(json.dumps({"sha": sha, "ref": ref, "eph": eph, "gate_rc": rc, "gate_out": out[-500:], "gate_unsafe": gate_unsafe,
                      "umask": "%04o" % os.umask(0o077)}))
''')


def run_child(state, umask):
    return subprocess.run([sys.executable, "-I", "-c", CHILD, SCRIPTS, state, SRC, BASE], capture_output=True, text=True,
                          umask=umask, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": ROOT}, timeout=300)


# ══ 1. the original failure, reproduced under umask 0002 ═══════════════════════════════════════════════════════════
print("# 1. the original failure under umask 0002")
OLD = os.path.join(ROOT, "old")
os.mkdir(OLD, 0o700)
subprocess.run(["git", "init", "-q", "--bare", os.path.join(OLD, "repo.git")], check=True, capture_output=True, env=GIT_ENV,
               umask=0o002)
os.chmod(os.path.join(OLD, "repo.git"), 0o700)          # exactly what ensure_run_repo did before the fix
f, n = PS.check_state(OLD)
C.check("old init under umask 0002: check_state reports group-writable entries inside repo.git",
        (n > 0, any(x["path"] == "repo.git/objects" and "group/other-writable" in x["why"] for x in f)), (True, True))
C.check("old init under umask 0002: WF-008A refuses repo.git/objects (the rehearsal's fs_unsafe_path)",
        chain_ok(os.path.join(OLD, "repo.git", "objects")), "fs_unsafe_path")

# ══ 2. the runner's real code under three umasks ═══════════════════════════════════════════════════════════════════
print("# 2. creation and later operations under umask 0002 / 0022 / 0077")
for um in (0o002, 0o022, 0o077):
    st = os.path.join(ROOT, "st%03o" % um)
    r = run_child(st, um)
    C.check("umask %04o: init, store, fetch_base, snapshot, publish, overlay, checkout all succeed" % um, r.returncode, 0)
    if r.returncode:
        print(r.stdout[-1500:], r.stderr[-3000:])
        continue
    out = json.loads(r.stdout.strip().splitlines()[-1])
    C.check("umask %04o: the child really ran with that umask" % um, out["umask"], "%04o" % um)
    C.check("umask %04o: the runner-side gate command ran in the scratch checkout" % um, (out["gate_rc"], out["gate_out"]), (0, ""))
    C.check("umask %04o: what the gate command created (dirs, files, git objects) is not group/other-writable" % um,
            out["gate_unsafe"], [])
    C.check("umask %04o: no group/other-writable entry anywhere under repo.git or tmp" % um,
            unsafe_entries(os.path.join(st, "repo.git")) + unsafe_entries(os.path.join(st, "tmp")), [])
    C.check("umask %04o: check_state finds nothing" % um, PS.check_state(st), ([], 0))
    C.check("umask %04o: WF-008A's path rule accepts repo.git and repo.git/objects" % um,
            (chain_ok(os.path.join(st, "repo.git")), chain_ok(os.path.join(st, "repo.git", "objects"))), ("ok", "ok"))
    C.check("umask %04o: the store's parent directory is 0700 (not left to forgerun's makedirs)" % um,
            os.stat(os.path.join(st, "repo.git", "wellforge")).st_mode & 0o777, 0o700)
    C.check("umask %04o: the published ref and objects exist (the operations wrote real data)" % um,
            git(os.path.join(st, "repo.git"), "rev-parse", out["ref"]), out["sha"])
    objs = os.path.join(st, "repo.git", "objects")
    later = [os.path.join(r_, n_) for r_, ds, fs_ in os.walk(objs) for n_ in ds + fs_
             if n_ not in ("info", "pack") and os.path.dirname(os.path.join(r_, n_)) != objs or n_.endswith(".pack")]
    C.check("umask %04o: the later operations wrote objects (packs or loose) into repo.git, none group/other-writable" % um,
            (len(later) > 0, [os.path.relpath(x, objs) for x in later if os.lstat(x).st_mode & 0o022]), (True, []))

# ══ 3. the detection rules ═════════════════════════════════════════════════════════════════════════════════════════
print("# 3. check_state rules")
ME = os.geteuid()
S3 = os.path.join(ROOT, "st077")
C.check("a clean state passes", PS.check_state(S3), ([], 0))
C.check("another euid owns everything: every entry is reported, the count is complete and the list bounded",
        (PS.check_state(S3, euid=ME + 1)[1] > PS.MAX_FINDINGS, len(PS.check_state(S3, euid=ME + 1)[0]),
         "owned by uid %d" % ME in PS.check_state(S3, euid=ME + 1)[0][0]["why"]), (True, PS.MAX_FINDINGS, True))
deep = os.path.join(S3, "repo.git", "refs", "heads")
os.chmod(deep, 0o770)
f, n = PS.check_state(S3)
C.check("a group-writable directory deep in repo.git is found", (n, f[0]["path"], f[0]["mode"]), (1, "repo.git/refs/heads", "0770"))
os.chmod(deep, 0o700)
fil = os.path.join(S3, "repo.git", "HEAD")
os.chmod(fil, 0o602)
C.check("an other-writable FILE is found too", [x["path"] for x in PS.check_state(S3)[0]], ["repo.git/HEAD"])
os.chmod(fil, 0o600)
for top, kind in (("attempts", "dir-only"), ("scratch", "dir-only"), ("harness", "dir-only")):
    d = os.path.join(S3, top)
    os.makedirs(os.path.join(d, "inner", "deeper"), 0o700)
    os.chmod(os.path.join(d, "inner", "deeper"), 0o777)          # contents of WF-008A / the harness: not walked
    C.check("%s: contents beyond its own level are not walked (WF-008A's or the harness's)" % top, PS.check_state(S3), ([], 0))
    os.chmod(d, 0o775)
    C.check("%s: the directory itself is judged" % top, [x["path"] for x in PS.check_state(S3)[0]], [top])
    os.chmod(d, 0o700)
os.chmod(os.path.join(S3, "harness", "inner"), 0o775)
C.check("harness/<adapter>: each adapter directory is judged (WF-008A requires it 0700)",
        [x["path"] for x in PS.check_state(S3)[0]], ["harness/inner"])
os.chmod(os.path.join(S3, "harness", "inner"), 0o700)
os.symlink("/", os.path.join(S3, "tmp", "link"))
C.check("a symlink's own mode is not judged and the walk does not follow it", PS.check_state(S3), ([], 0))
os.unlink(os.path.join(S3, "tmp", "link"))
os.chmod(S3, 0o770)
C.check("the state dir itself is judged", [x["path"] for x in PS.check_state(S3)[0]], ["."])
os.chmod(S3, 0o700)
f, n = PS.check_state(S3, max_entries=3)
C.check("the walk is bounded and reaching the bound is a finding (fail closed)", (n >= 1, "walk bound" in f[-1]["why"]), (True, True))
C.check("a missing state dir has nothing to report", PS.check_state(os.path.join(ROOT, "nope")), ([], 0))
before = os.stat(os.path.join(S3, "repo.git", "objects")).st_mode
os.chmod(os.path.join(S3, "repo.git", "objects"), 0o775)
spec = __import__("importlib.util").util.spec_from_file_location("forge_sched_cli", CLI)
FS = __import__("importlib.util").util.module_from_spec(spec)
spec.loader.exec_module(FS)
try:
    FS.check_private_state(S3)
    got = None
except SchedError as e:
    got = (e.code, e.detail["count"], e.detail["findings"][0]["path"], "does not repair" in e.detail["action"])
C.check("check_private_state refuses state_unsafe with the count, the paths and the action", got,
        ("state_unsafe", 1, "repo.git/objects", True))
C.check("... and changes nothing", os.stat(os.path.join(S3, "repo.git", "objects")).st_mode & 0o777, 0o775)
C.check("mkdir_private leaves an existing directory exactly as it is (no chmod)",
        (PS.mkdir_private(os.path.join(S3, "repo.git", "objects")), os.stat(os.path.join(S3, "repo.git", "objects")).st_mode & 0o777),
        (None, 0o775))

# ══ 4. through the CLI: serve refuses first, doctor reports; neither repairs ══════════════════════════════════════
print("# 4. serve and doctor")
for name, obj in (("runner.json", {"schema": "wellforge-runner/1", "adapters": {}, "node": {"backends": ["host"],
                                                                                               "node_state": os.path.join(S3, "node")}}),
                  ("operators.json", {"operators": [{"uid": ME, "roles": ["operator", "approver"]}]})):
    fd = os.open(os.path.join(S3, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, json.dumps(obj).encode())
    os.close(fd)
argv_sticky = ["--allow-sticky"] if STICKY else []
r = subprocess.run([sys.executable, "-I", CLI, "serve", "--state", S3] + argv_sticky, capture_output=True, text=True, timeout=60,
                   stdin=subprocess.DEVNULL)
try:
    rep = json.loads(r.stdout.strip().splitlines()[0])
except (ValueError, IndexError):
    rep = {"raw": r.stdout[-500:] + r.stderr[-500:]}
C.check("serve refuses state_unsafe before the node, the lock or the store (no node record exists here)",
        (rep.get("ok"), rep.get("error"), [x["path"] for x in (rep.get("detail") or {}).get("findings") or []]),
        (False, "state_unsafe", ["repo.git/objects"]))
C.check("... and created no lock or socket", sorted(n for n in os.listdir(S3) if n.endswith((".lock", ".sock"))), [])
r = subprocess.run([sys.executable, "-I", CLI, "doctor", "--state", S3] + argv_sticky, capture_output=True, text=True, timeout=60,
                   stdin=subprocess.DEVNULL)
d = json.loads(r.stdout)
row = next((c for c in d.get("checks") or [] if c["check"].startswith("runner-owned state")), {})
C.check("doctor: the runner-owned state check fails with state_unsafe, the action and the paths",
        (d.get("ok"), row.get("ok"), row.get("error"), bool(row.get("action")), [x["path"] for x in row.get("findings") or []]),
        (False, False, "state_unsafe", True, ["repo.git/objects"]))
C.check("neither serve nor doctor repaired the mode", os.stat(os.path.join(S3, "repo.git", "objects")).st_mode & 0o777, 0o775)
os.chmod(os.path.join(S3, "repo.git", "objects"), before & 0o777)
r = subprocess.run([sys.executable, "-I", CLI, "doctor", "--state", S3] + argv_sticky, capture_output=True, text=True, timeout=60,
                   stdin=subprocess.DEVNULL)
row = next((c for c in json.loads(r.stdout).get("checks") or [] if c["check"].startswith("runner-owned state")), {})
C.check("doctor: a clean state passes the check", row.get("ok"), True)

T.cleanup(ROOT)
C.done()
