#!/usr/bin/env python3
"""forgerun location: worktree-independent resolution, isolation, no silent fallback,
permissions, never-committed order.

Covers AC-2.5, 2.6, 2.7, 2.8, 10.8, 10.9 (storage failures). Temp repositories only; every
test asserts nothing was written outside its temp root.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgerun-location.test.py
"""
import os
import sqlite3
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgerun_testlib as T  # noqa: E402

T.need_supported_sqlite()
from forgerun import hooks, location, migrations, Store  # noqa: E402
from forgerun.errors import StoreError  # noqa: E402

C = T.Checker("forgerun-location")
ROOT = T.make_tmp()


def open_path(start):
    s = Store.open(start)
    p = s.info()["path"]
    s.close()
    return p


# ── AC-2.5 / AC-10.8: one store per repository, from anywhere ─────────────────────────
repo = T.make_repo(ROOT, "repo")
os.makedirs(os.path.join(repo, "a", "b"))
wt = T.add_worktree(repo, "repo-wt")
os.makedirs(os.path.join(wt, "deep", "er"))
common = os.path.realpath(os.path.join(repo, ".git"))
want = os.path.join(common, "wellforge", "run-state", "runstate.sqlite3")
for label, start in (("repo root", repo), ("subdirectory", os.path.join(repo, "a", "b")),
                     ("worktree root", wt), ("worktree subdirectory", os.path.join(wt, "deep", "er")),
                     ("the .git directory", os.path.join(repo, ".git"))):
    C.check("store path from %s" % label, open_path(start), want)
link = os.path.join(ROOT, "link-to-repo")
os.symlink(repo, link)
C.check("store path through a symlinked start dir is the realpath", open_path(link), want)
C.check("the store is under the realpath of the git common dir", want.startswith(common + os.sep), True)

s_main = Store.open(repo)
s_wt = Store.open(os.path.join(wt, "deep"))
C.check("both worktrees share one repository_id", s_main.repository_id, s_wt.repository_id)
C.check("a store records the caller's worktree (main)", s_main.worktree, repo)
C.check("a store records the caller's worktree (linked)", s_wt.worktree, wt)
C.check("store_kind is git", s_main.info()["store_kind"], "git")
C.check("meta holds the resolved common dir",
        s_main._conn.execute("SELECT value FROM meta WHERE key='common_dir'").fetchone()[0], common)
s_main.close()
s_wt.close()

repo2 = T.make_repo(ROOT, "repo2")
s2 = Store.open(repo2)
s1 = Store.open(repo)
C.check("two repositories have two stores", s1.info()["path"] != s2.info()["path"], True)
C.check("two repositories have two repository ids", s1.repository_id != s2.repository_id, True)
C.check("repository 2's store is inside repository 2's own .git",
        s2.info()["path"].startswith(os.path.realpath(os.path.join(repo2, ".git")) + os.sep), True)
s1.close()
s2.close()

# ── AC-2.8: never committed ──────────────────────────────────────────────────────────
C.check("git status is clean after use (main)", T.git(repo, "status", "--porcelain"), "")
C.check("git status is clean after use (worktree)", T.git(wt, "status", "--porcelain"), "")
C.check("the work trees contain no store file", T.find_dbs(repo) == [os.path.relpath(want, repo)], True)
C.check("the linked worktree contains no store file", T.find_dbs(wt), [])

# ── AC-2.7: permissions ──────────────────────────────────────────────────────────────
C.check("store directory is 0700", T.mode(os.path.dirname(want)), 0o700)
C.check("database file is 0600", T.mode(want), 0o600)
s = Store.open(repo)
s._conn.execute("CREATE TABLE IF NOT EXISTS scratch (x)")
s._conn.execute("INSERT INTO scratch VALUES (1)")
for side in ("-wal", "-shm"):
    if os.path.exists(want + side):
        C.check("%s is owner-only" % side, T.mode(want + side) & 0o077, 0)
C.check("a fresh store reports no loose permissions", s.info()["permissions"]["ok"], True)
s.close()
os.chmod(os.path.dirname(want), 0o755)
os.chmod(want, 0o644)
s = Store.open(repo)
loose = s.info()["permissions"]
C.check("loose permissions are reported", loose["ok"], False)
named = sorted(os.path.basename(p["path"]) for p in loose["loose"])
C.check("the directory, the file and the WAL/SHM files that inherited its mode are named",
        [n for n in named if n in ("runstate.sqlite3", "run-state", "wellforge")],
        ["run-state", "runstate.sqlite3"])
C.check("WAL/SHM that inherited 0644 are reported too",
        [n for n in named if n.endswith(("-wal", "-shm"))] != [], True)
C.check("the doctor flags permissions_loose",
        [c.get("code") for c in s.doctor()["checks"] if c["name"] == "permissions"], ["permissions_loose"])
s.close()
C.check("loose directory mode is not changed", T.mode(os.path.dirname(want)), 0o755)
C.check("loose file mode is not changed", T.mode(want), 0o644)
os.chmod(os.path.dirname(want), 0o700)
os.chmod(want, 0o600)

# ── fix round 2: the private boundary is `wellforge/run-state/`, the parent is shared ────────────
import json  # noqa: E402
import forgerun  # noqa: E402

CLI = os.path.join(T.SCRIPTS, "forge-run.py")


def cli(start, *args):
    r = subprocess.run([sys.executable, CLI, "--start-dir", start, *args], capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def codes(report):
    return sorted(c["code"] for c in report["checks"] if not c["ok"] and c.get("code"))


# an existing `wellforge/` at 0755 - exactly what stop-verify.sh's `mkdir -p` leaves - is no finding
r13 = T.make_repo(ROOT, "repo13")
shared13 = os.path.join(os.path.realpath(os.path.join(r13, ".git")), "wellforge")
os.makedirs(shared13)
os.chmod(shared13, 0o755)
with open(os.path.join(shared13, "stop-verify.pass"), "w") as f:
    f.write("abc\n")
s13 = Store.open(r13)
store13 = s13.info()
C.check("an existing wellforge/ at 0755 is not a loose permission",
        (store13["permissions"]["ok"], store13["permissions"]["loose"]), (True, []))
C.check("...doctor has no permissions_loose for it", codes(s13.doctor()), [])
s13.close()
C.check("...its mode and the pass file next to the store are untouched",
        (T.mode(shared13), open(os.path.join(shared13, "stop-verify.pass")).read()), (0o755, "abc\n"))
C.check("...run-state/ was created 0700 and the database 0600 inside it",
        (T.mode(os.path.join(shared13, "run-state")), T.mode(store13["path"]),
         store13["path"] == os.path.join(shared13, "run-state", "runstate.sqlite3")), (0o700, 0o600, True))
C.check("...a doctor run from outside the process agrees",
        (forgerun.doctor(r13)["ok"], codes(forgerun.doctor(r13))), (True, []))

# a wellforge/ nobody created yet is made like `mkdir -p` would (umask), never narrowed to 0700
r14 = T.make_repo(ROOT, "repo14")
um = os.umask(0o022)
os.umask(um)
Store.open(r14).close()
shared14 = os.path.join(os.path.realpath(os.path.join(r14, ".git")), "wellforge")
C.check("a new shared parent follows the umask like stop-verify.sh's mkdir -p",
        (T.mode(shared14), T.mode(os.path.join(shared14, "run-state"))), (0o777 & ~um, 0o700))

# run-state/ itself loose: reported by info and doctor, never changed
os.chmod(os.path.join(shared13, "run-state"), 0o755)
s13 = Store.open(r13)
named13 = [os.path.basename(p["path"]) for p in s13.info()["permissions"]["loose"]]
C.check("run-state/ at 0755 is reported as loose (and only the boundary is)",
        ("run-state" in named13, "wellforge" in named13, s13.info()["permissions"]["ok"]), (True, False, False))
C.check("...doctor says permissions_loose", codes(s13.doctor()), ["permissions_loose"])
s13.close()
C.check("...doctor (read-only, from outside) says it too", codes(forgerun.doctor(r13)), ["permissions_loose"])
rc, out, _ = cli(r13, "doctor")
C.check("...and the CLI doctor exits 1", (rc, json.loads(out)["ok"]), (1, False))
C.check("...the mode was not changed", T.mode(os.path.join(shared13, "run-state")), 0o755)
os.chmod(os.path.join(shared13, "run-state"), 0o700)

# symlinks: neither run-state/ nor the database may redirect the store
for label, inside in (("inside .git", True), ("outside the repository", False)):
    rs = T.make_repo(ROOT, "repo-sl-%s" % ("in" if inside else "out"))
    common_ = os.path.realpath(os.path.join(rs, ".git"))
    target = os.path.join(common_, "elsewhere") if inside else os.path.join(ROOT, "sl-target-out")
    os.makedirs(target)
    os.makedirs(os.path.join(common_, "wellforge"))
    os.symlink(target, os.path.join(common_, "wellforge", "run-state"))
    C.raises("run-state/ as a symlink (%s) -> store_inaccessible" % label, "store_inaccessible",
             lambda rs=rs: Store.open(rs))
    C.check("...nothing was created in the link's target", os.listdir(target), [])
    rep = forgerun.doctor(rs)
    C.check("...doctor says store_inaccessible, not store_absent", codes(rep), ["store_inaccessible"])
    rc, out, _ = cli(rs, "info")
    C.check("...the CLI exits 3", (rc, json.loads(out)["error"]["code"]), (3, "store_inaccessible"))
    C.check("...no database anywhere", T.find_dbs(rs) + T.find_dbs(target), [])

# a dangling run-state/ symlink is not "absent"
rs6 = T.make_repo(ROOT, "repo-dangling")
os.makedirs(os.path.join(os.path.realpath(os.path.join(rs6, ".git")), "wellforge"))
os.symlink(os.path.join(ROOT, "nowhere"), os.path.join(os.path.realpath(os.path.join(rs6, ".git")),
                                                       "wellforge", "run-state"))
C.check("a dangling run-state/ symlink: doctor says store_inaccessible, not store_absent",
        codes(forgerun.doctor(rs6)), ["store_inaccessible"])
C.raises("...and opening refuses", "store_inaccessible", lambda: Store.open(rs6))
C.check("...nothing was created behind the link", os.path.exists(os.path.join(ROOT, "nowhere")), False)

# a store that already works, then run-state/ is swapped for a symlink to a copy
rs2 = T.make_repo(ROOT, "repo-swap")
Store.open(rs2).close()
rsd = os.path.join(os.path.realpath(os.path.join(rs2, ".git")), "wellforge", "run-state")
copy = os.path.join(ROOT, "swap-copy")
os.rename(rsd, copy)
os.symlink(copy, rsd)
C.raises("an existing store whose run-state/ became a symlink -> store_inaccessible", "store_inaccessible",
         lambda: Store.open(rs2))
C.check("...doctor reports it without connecting", codes(forgerun.doctor(rs2)), ["store_inaccessible"])
os.unlink(rsd)
os.rename(copy, rsd)

# the database file as a symlink
rs3 = T.make_repo(ROOT, "repo-dbl")
Store.open(rs3).close()
dbp = os.path.join(os.path.realpath(os.path.join(rs3, ".git")), "wellforge", "run-state", "runstate.sqlite3")
os.rename(dbp, os.path.join(ROOT, "moved.sqlite3"))
for ext in ("-wal", "-shm"):
    if os.path.exists(dbp + ext):
        os.remove(dbp + ext)
os.symlink(os.path.join(ROOT, "moved.sqlite3"), dbp)
moved_before = open(os.path.join(ROOT, "moved.sqlite3"), "rb").read()
C.raises("the database file as a symlink -> store_inaccessible", "store_inaccessible", lambda: Store.open(rs3))
C.check("...doctor reports store_inaccessible", codes(forgerun.doctor(rs3)), ["store_inaccessible"])
C.check("...the link's target was not opened or changed",
        (open(os.path.join(ROOT, "moved.sqlite3"), "rb").read() == moved_before,
         os.path.exists(os.path.join(ROOT, "moved.sqlite3-wal"))), (True, False))

# a -wal that is a symlink is as unsafe as the database
rs4 = T.make_repo(ROOT, "repo-walsl")
Store.open(rs4).close()
dbp4 = os.path.join(os.path.realpath(os.path.join(rs4, ".git")), "wellforge", "run-state", "runstate.sqlite3")
if os.path.exists(dbp4 + "-wal"):
    os.remove(dbp4 + "-wal")
os.symlink(os.path.join(ROOT, "wal-target"), dbp4 + "-wal")
C.raises("a -wal symlink -> store_inaccessible", "store_inaccessible", lambda: Store.open(rs4))
C.check("...and its target was not created", os.path.exists(os.path.join(ROOT, "wal-target")), False)

# ownership: a boundary that is not the caller's is refused (st_uid is compared with the euid)
rs5 = T.make_repo(ROOT, "repo-own")
Store.open(rs5).close()
real_euid = location._euid
location._euid = lambda: real_euid() + 1
try:
    e = C.raises("run-state/ owned by someone else -> store_inaccessible", "store_inaccessible",
                 lambda: Store.open(rs5))
    C.check("...the message names the owner problem", "owned by uid" in e.message, True)
    C.check("...doctor says store_inaccessible", codes(forgerun.doctor(rs5)), ["store_inaccessible"])
finally:
    location._euid = real_euid
s_own = Store.open(rs5)
C.check("...back to the real owner it opens", s_own.info()["permissions"]["ok"], True)
s_own.close()

# the earlier location: refused, reported, nothing created beside it
for n_, (label, names) in enumerate((("the database", ("runstate.sqlite3",)),
                                     ("only a -wal", ("runstate.sqlite3-wal",)),
                                     ("only a -shm", ("runstate.sqlite3-shm",)),
                                     ("database, -wal and -shm",
                                      ("runstate.sqlite3", "runstate.sqlite3-wal", "runstate.sqlite3-shm")))):
    ro = T.make_repo(ROOT, "repo-old-%d" % n_)
    sh = os.path.join(os.path.realpath(os.path.join(ro, ".git")), "wellforge")
    os.makedirs(sh)
    for nm in names:
        with open(os.path.join(sh, nm), "wb") as f:
            f.write(b"earlier store " + nm.encode())
    before = T.tree_listing(os.path.join(ro, ".git"))
    e = C.raises("an earlier-location database (%s) -> store_relocated" % label, "store_relocated",
                 lambda ro=ro: Store.open(ro))
    C.check("...the message names the old file and the new directory",
            (os.path.join(sh, names[0]) in e.message, "run-state" in e.message), (True, True))
    C.check("...nothing was created: no run-state/, no second database, the old files as they were",
            (T.tree_listing(os.path.join(ro, ".git")) == before, os.path.exists(os.path.join(sh, "run-state")),
             [open(os.path.join(sh, nm), "rb").read() for nm in names]),
            (True, False, [b"earlier store " + nm.encode() for nm in names]))
    C.check("...doctor reports store_relocated", codes(forgerun.doctor(ro)), ["store_relocated"])
    rc, out, _ = cli(ro, "info")
    C.check("...the CLI exits 3 with the code", (rc, json.loads(out)["error"]["code"]), (3, "store_relocated"))
    rc, out, _ = cli(ro, "run", "create", "--feature", "f", "--command", "c", "--plan", T.PLAN_FILE)
    C.check("...a mutating CLI verb exits 3 too and creates nothing",
            (rc, json.loads(out)["error"]["code"], os.path.exists(os.path.join(sh, "run-state"))),
            (3, "store_relocated", False))
    rc, out, _ = cli(ro, "doctor")
    C.check("...the CLI doctor exits 3 and carries the code", (rc, "store_relocated" in out), (3, True))
    wt_old = T.add_worktree(ro, "repo-old-%d-wt" % n_)
    C.raises("...a linked worktree sees the same refusal", "store_relocated", lambda wt_old=wt_old: Store.open(wt_old))

# every worktree, subdirectory and process resolves the one store - at the same time
rc_main = T.make_repo(ROOT, "repo-conc")
os.makedirs(os.path.join(rc_main, "x", "y"))
rc_wt = T.add_worktree(rc_main, "repo-conc-wt")
os.makedirs(os.path.join(rc_wt, "p", "q"))
starts = [rc_main, os.path.join(rc_main, "x", "y"), rc_wt, os.path.join(rc_wt, "p", "q")] * 3
procs = [subprocess.Popen([sys.executable, CLI, "--start-dir", d, "info"], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) for d in starts]
results = [(p.communicate(), p.returncode) for p in procs]
infos = [json.loads(o) for (o, _), rc in results if rc == 0]
C.check("12 concurrent processes from the main worktree, the linked one and their subdirectories all succeed",
        [rc for _, rc in results], [0] * 12)
C.check("...and resolved one path and one repository id",
        (len({i["path"] for i in infos}), len({i["repository_id"] for i in infos})), (1, 1))
conc_path = infos[0]["path"]
C.check("...which is <git-common-dir>/wellforge/run-state/runstate.sqlite3",
        conc_path, os.path.join(os.path.realpath(os.path.join(rc_main, ".git")), "wellforge", "run-state",
                                "runstate.sqlite3"))
C.check("...owner-only, one database in the tree, none in either work tree",
        (T.mode(os.path.dirname(conc_path)), T.mode(conc_path), len(T.find_dbs(os.path.join(rc_main, ".git"))),
         T.find_dbs(rc_main) == [os.path.relpath(conc_path, rc_main)], T.find_dbs(rc_wt)),
        (0o700, 0o600, 1, True, []))
C.check("...and doctor from the linked worktree is clean", forgerun.doctor(rc_wt)["ok"], True)

# ── D2 (QE round 1): "outside git" is decided from the tree, never from git's wording ─────────
# git 2.47 says "not a git repository: <path>" for a .git file that points nowhere; git 2.56 says
# "gitfile does not point to a valid repository". A fake git that always answers in the 2.47 voice
# reproduces the old version on any host: a broken repository must still be refused, not given a
# second, empty fallback history.
fake_bin = os.path.join(ROOT, "fake-git-bin")
os.makedirs(fake_bin)
with open(os.path.join(fake_bin, "git"), "w") as f:
    f.write("#!/bin/sh\necho 'fatal: not a git repository: /nonexistent/elsewhere' >&2\nexit 128\n")
os.chmod(os.path.join(fake_bin, "git"), 0o755)


def with_fake_git(fn):
    old = os.environ["PATH"]
    os.environ["PATH"] = fake_bin + os.pathsep + old
    try:
        return fn()
    finally:
        os.environ["PATH"] = old


broken47 = os.path.join(ROOT, "broken47")
os.makedirs(os.path.join(broken47, "sub", "deeper"))
with open(os.path.join(broken47, ".git"), "w") as f:
    f.write("gitdir: /nonexistent/elsewhere\n")
for label, start in (("its root", broken47), ("a subdirectory", os.path.join(broken47, "sub", "deeper"))):
    C.raises("a .git entry above %s + git's 2.47 'not a git repository' -> store_inaccessible" % label,
             "store_inaccessible", lambda start=start: with_fake_git(lambda: Store.open(start)))
C.check("...no fallback database anywhere", T.find_dbs(broken47), [])
C.check("...and no .forge directory", os.path.exists(os.path.join(broken47, ".forge")), False)
broken_dir = os.path.join(ROOT, "broken-dir", "sub")
os.makedirs(os.path.join(ROOT, "broken-dir", ".git"))  # a .git DIRECTORY that is not a repository
os.makedirs(broken_dir)
C.raises("an empty .git directory above the start is a broken repository too", "store_inaccessible",
         lambda: with_fake_git(lambda: Store.open(broken_dir)))
plain = os.path.join(ROOT, "plain-47")
os.makedirs(plain)
fb = with_fake_git(lambda: Store.open(plain))
C.check("no .git entry anywhere up + git says 'not a git repository' -> the fallback store",
        fb.info()["store_kind"], "fallback")
fb.close()

# ── security L4: the environment cannot talk git out of finding the repository ───────────────
C.true("GIT_CEILING_DIRECTORIES and GIT_DISCOVERY_ACROSS_FILESYSTEM are stripped for git",
       {"GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM"} <= set(location._LOCATION_ENV))
os.environ["GIT_CEILING_DIRECTORIES"] = repo   # git would stop before entering `repo` from below
os.environ["GIT_DISCOVERY_ACROSS_FILESYSTEM"] = "0"
try:
    in_repo = Store.open(os.path.join(repo, "a", "b"))
    kind, path_ = in_repo.info()["store_kind"], in_repo.info()["path"]
    in_repo.close()
finally:
    del os.environ["GIT_CEILING_DIRECTORIES"]
    del os.environ["GIT_DISCOVERY_ACROSS_FILESYSTEM"]
C.check("a ceiling set in the environment never yields a fallback inside a real repository",
        (kind, path_), ("git", want))
C.check("...and no .forge directory appeared in the repository", os.path.exists(os.path.join(repo, ".forge")), False)

# ── security L5: the fallback never writes outside its project directory ────────────────────
outside = os.path.join(ROOT, "outside-target")
os.makedirs(outside)
esc1 = os.path.join(ROOT, "esc1")
os.makedirs(esc1)
os.symlink(outside, os.path.join(esc1, ".forge"))
C.raises("a .forge symlink leading outside the project -> store_inaccessible", "store_inaccessible",
         lambda: Store.open(esc1))
esc2 = os.path.join(ROOT, "esc2")
os.makedirs(os.path.join(esc2, ".forge"))
os.symlink(outside, os.path.join(esc2, ".forge", "state"))
C.raises("a .forge/state symlink leading outside the project -> store_inaccessible", "store_inaccessible",
         lambda: Store.open(esc2))
C.check("nothing was created in the symlink's target", os.listdir(outside), [])
inner = os.path.join(ROOT, "inner-link")
os.makedirs(os.path.join(inner, "real-forge"))
os.symlink(os.path.join(inner, "real-forge"), os.path.join(inner, ".forge"))
ok_store = Store.open(inner)
C.check("a symlink that stays inside the project is fine", ok_store.info()["store_kind"], "fallback")
ok_store.close()

# ── AC-2.6 / AC-10.9: no silent fallback ─────────────────────────────────────────────
def assert_nothing_else(label, before_dbs, root=ROOT):
    C.check("%s: no other database exists anywhere under the temp root" % label,
            T.find_dbs(root), before_dbs)


# git missing (PATH without git) inside a real repository
repo3 = T.make_repo(ROOT, "repo3")
empty_bin = os.path.join(ROOT, "empty-bin")
os.makedirs(empty_bin)
before = T.tree_listing(repo3)
old_path = os.environ["PATH"]
os.environ["PATH"] = empty_bin
try:
    e = C.raises("git missing -> store_inaccessible, not a fallback", "store_inaccessible",
                 lambda: Store.open(repo3))
finally:
    os.environ["PATH"] = old_path
C.check("git missing: the repository tree is untouched (no .forge/state, no store)",
        T.tree_listing(repo3), before)

# start directory that does not exist
C.raises("missing start directory -> store_inaccessible", "store_inaccessible",
         lambda: Store.open(os.path.join(ROOT, "does-not-exist")))

# git answers something other than "not a git repository": unsafe/odd ownership surrogate -
# a .git file pointing nowhere makes git fail with 128 and a different message
broken = os.path.join(ROOT, "broken")
os.makedirs(broken)
with open(os.path.join(broken, ".git"), "w") as f:
    f.write("gitdir: /nonexistent/elsewhere\n")
C.raises("git failing for another reason is not 'outside git' -> store_inaccessible",
         "store_inaccessible", lambda: Store.open(broken))
C.check("a broken repository got no fallback store", T.find_dbs(broken), [])
C.check("a broken repository got no .forge directory", os.path.exists(os.path.join(broken, ".forge")), False)

# unreachable store directory (chmod 000)
repo4 = T.make_repo(ROOT, "repo4")
wdir = os.path.join(repo4, ".git", "wellforge")
os.makedirs(wdir)
os.chmod(wdir, 0o000)
if os.geteuid() != 0:
    C.raises("unreadable store directory -> store_inaccessible", "store_inaccessible",
             lambda: Store.open(repo4))
    C.check("no fallback .forge/state was created", os.path.exists(os.path.join(repo4, ".forge")), False)
os.chmod(wdir, 0o700)

# not a database
repo5 = T.make_repo(ROOT, "repo5")
Store.open(repo5).close()
p5 = os.path.join(os.path.realpath(os.path.join(repo5, ".git")), "wellforge", "run-state", "runstate.sqlite3")
for ext in ("-wal", "-shm"):
    if os.path.exists(p5 + ext):
        os.remove(p5 + ext)
with open(p5, "wb") as f:
    f.write(b"this is definitely not a sqlite database " * 50)
garbage = open(p5, "rb").read()
C.raises("a garbage file -> store_corrupted", "store_corrupted", lambda: Store.open(repo5))
C.check("the garbage file was not overwritten", open(p5, "rb").read(), garbage)
C.check("no fallback after corruption", os.path.exists(os.path.join(repo5, ".forge")), False)

# a real database with damaged pages (quick_check, or a read error, must say corrupted)
repo6 = T.make_repo(ROOT, "repo6")
s = Store.open(repo6)
p6 = s.info()["path"]
with s._write() as w:
    for i in range(300):
        w.execute("INSERT INTO journal (at,type,data) VALUES ('t','x',?)", ("y" * 500 + str(i),))
s._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
s.close()
size = os.path.getsize(p6)
with open(p6, "r+b") as f:
    f.seek(4096 * 3)  # inside the data pages, past the header
    f.write(b"\xff" * 4096)
C.raises("damaged pages -> store_corrupted", "store_corrupted", lambda: Store.open(repo6))
C.check("damaged database was left in place", os.path.getsize(p6), size)

# a valid SQLite file that is not ours
repo7 = T.make_repo(ROOT, "repo7")
Store.open(repo7).close()
p7 = os.path.join(os.path.realpath(os.path.join(repo7, ".git")), "wellforge", "run-state", "runstate.sqlite3")
os.remove(p7)
for ext in ("-wal", "-shm"):
    if os.path.exists(p7 + ext):
        os.remove(p7 + ext)
c = sqlite3.connect(p7)
c.execute("CREATE TABLE someone_elses (x)")
c.commit()
c.close()
C.raises("someone else's database -> store_corrupted, tables untouched", "store_corrupted",
         lambda: Store.open(repo7))
c = sqlite3.connect(p7)
C.check("their schema was not extended",
        [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")], ["someone_elses"])
c.close()

# newer schema: refused with no write
repo8 = T.make_repo(ROOT, "repo8")
Store.open(repo8).close()
p8 = os.path.join(os.path.realpath(os.path.join(repo8, ".git")), "wellforge", "run-state", "runstate.sqlite3")
c = sqlite3.connect(p8)
c.execute("PRAGMA user_version = 99")
c.close()
before_bytes = open(p8, "rb").read()
e = C.raises("a newer schema -> schema_unsupported", "schema_unsupported", lambda: Store.open(repo8))
C.check("the refusal names both versions", (e.detail["store_version"], e.detail["client_version"]), (99, 2))
C.check("the newer store was not written", open(p8, "rb").read(), before_bytes)
C.check("no other database was created for a newer schema", len(T.find_dbs(os.path.join(repo8, ".git"))) , 1)

# ── fallback: only when git itself says "not a git repository" ──────────────────────
outside = os.path.join(ROOT, "outside")
os.makedirs(outside)
state = os.path.join(outside, ".forge", "state")
order = []
hooks.install("fallback_before_database", lambda: order.append({
    "gitignore": open(os.path.join(state, ".gitignore")).read() if os.path.exists(os.path.join(state, ".gitignore")) else None,
    "db_exists": os.path.exists(os.path.join(state, "runstate.sqlite3")),
    "dir_mode": T.mode(state)}))
s = Store.open(outside)
hooks.clear()
C.check("outside git: the fallback store is <project>/.forge/state/runstate.sqlite3",
        s.info()["path"], os.path.join(state, "runstate.sqlite3"))
C.check("outside git: store_kind is fallback", s.info()["store_kind"], "fallback")
C.check("the .gitignore (containing *) existed before the database was created",
        order, [{"gitignore": "*\n", "db_exists": False, "dir_mode": 0o700}])
C.check("fallback database is 0600", T.mode(s.info()["path"]), 0o600)
C.check("fallback worktree is None", s.worktree, None)
s.close()
C.check("fallback is reachable again from the same project dir", open_path(outside), os.path.join(state, "runstate.sqlite3"))

# the same preparation inside a git repository: ignore is verified, tracked files are refused
repo9 = T.make_repo(ROOT, "repo9")
loc9 = location.Location("fallback", os.path.join(repo9, ".forge", "state"),
                         os.path.join(repo9, ".forge", "state", "runstate.sqlite3"), repo9, repo9, repo9)
seen = []
hooks.install("fallback_before_database", lambda: seen.append(os.path.exists(loc9.path)))
location.prepare(loc9)
hooks.clear()
C.check("in a repo: prepared with the database absent first", seen, [False])
C.check("in a repo: git ignores the store files",
        subprocess.run(["git", "-C", repo9, "check-ignore", "-q", ".forge/state/runstate.sqlite3"]).returncode, 0)
C.check("in a repo: git status stays clean after the store exists", T.git(repo9, "status", "--porcelain"), "")

repo10 = T.make_repo(ROOT, "repo10")
st10 = os.path.join(repo10, ".forge", "state")
os.makedirs(st10)
with open(os.path.join(st10, "runstate.sqlite3"), "w") as f:
    f.write("")
T.git(repo10, "add", "-f", ".forge/state/runstate.sqlite3")
loc10 = location.Location("fallback", st10, os.path.join(st10, "runstate.sqlite3"), repo10, repo10, repo10)
C.raises("a tracked store file -> store_tracked", "store_tracked", lambda: location.prepare(loc10))

repo11 = T.make_repo(ROOT, "repo11")
st11 = os.path.join(repo11, ".forge", "state")
os.makedirs(st11)
with open(os.path.join(st11, ".gitignore"), "w") as f:
    f.write("!*\n")  # present but does not exclude the database
loc11 = location.Location("fallback", st11, os.path.join(st11, "runstate.sqlite3"), repo11, repo11, repo11)
C.raises("a .gitignore that does not exclude the store -> refused", "store_inaccessible",
         lambda: location.prepare(loc11))
C.check("and no database was created behind it", os.path.exists(loc11.path), False)

# doctor reads without creating
repo12 = T.make_repo(ROOT, "repo12")
import forgerun  # noqa: E402
report = forgerun.doctor(repo12)
C.check("doctor on an absent store reports it", [c.get("code") for c in report["checks"] if c.get("code")], ["store_absent"])
C.check("doctor created nothing", T.find_dbs(repo12) + T.find_dbs(os.path.join(repo12, ".git")), [])
Store.open(repo12).close()
C.check("doctor on a healthy store is ok", forgerun.doctor(repo12)["ok"], True)

# nothing leaked outside the temp root: the main repo's .git is the only place with a store for repo
C.check("worktrees never got their own .git/wellforge", os.path.exists(os.path.join(wt, ".git", "wellforge")), False)

T.cleanup(ROOT)
C.done()
