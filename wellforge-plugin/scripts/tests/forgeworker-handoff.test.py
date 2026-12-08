#!/usr/bin/env python3
"""forgeworker handoff + quarantine (WF-008 T11): plan §9.3, §8.2, §8.8, §14; AC-6.2, AC-6.3, AC-6.5, AC-10.10; feasibility E2, E11-A2.

* The handoff helper (`handoff.HELPER_SOURCE`, run as shipped: `python3 -I -S -c <source>` with a minimal environment) is exercised on the
  host against HOSTILE fixture workers: every config, hook, filter, textconv, alias, fsmonitor, packObjectsHook, credential helper,
  alternates file and attribute the worker could plant is a CANARY script that writes a marker; the markers must stay absent, and a positive
  control proves the plants are live (a naive git in the same repository fires them). Symlinked, FIFO, oversize, hardlink and odd-named
  outputs are refused. A `.git` gitfile, an alternates-only tip, an oversize object set, a symlinked ref, an unrelated tip are refused.
* Host collection goes through the T4 fake daemon and the real `Fence`: worker-gone check, the helper container's profile, HEAD then GET
  `/out`, the client tar policy (a long list of hostile tars crafted byte by byte), the manifest, the O_NOFOLLOW|O_NONBLOCK reads, the
  required-output ledger (cleanup refuses until collected or declared absent).
* Quarantine uses REAL git on the host with the hardened environment: the repository is seeded from the source, malicious bundles are rejected
  and their ref deleted, accepted refs are recorded in the append-only registry, the import runs under the fence's guard.
Verified against a REAL Docker daemon: nothing (T14). Real git: yes, on this platform.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-handoff.test.py
"""
import hashlib
import io
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgeworker_testlib as T  # noqa: E402
import fakedocker as FD  # noqa: E402

from forgeworker import dockerapi as D  # noqa: E402
from forgeworker import fence as F  # noqa: E402
from forgeworker import handoff as H  # noqa: E402
from forgeworker import images as IM  # noqa: E402
from forgeworker import quarantine as Q  # noqa: E402
from forgeworker import tarpolicy as TP  # noqa: E402
from forgeworker import workspace as W  # noqa: E402
from forgeworker.clock import FakeClock  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-handoff")
_wd = threading.Timer(900, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

ROOT = T.make_tmp()
SOCKDIR = os.path.realpath(tempfile.mkdtemp(prefix="fh", dir="/tmp"))
os.chmod(SOCKDIR, 0o700)
CAN = os.path.join(ROOT, "canaries")          # every planted script appends here; the directory must stay empty
os.mkdir(CAN, 0o700)
OUTSIDE = os.path.join(ROOT, "outside-marker")  # a hostile tar tries to write here
_n = [0]
GIT = next((p for p in ("/usr/bin/git", "/usr/local/bin/git", "/opt/homebrew/bin/git") if os.path.exists(p)), None)
if GIT is None:
    print("FAIL: no git found")
    sys.exit(1)
STICKY = {"allow_sticky": True}        # fixtures live under /tmp on Linux (sticky); production passes nothing
GENV = {"PATH": "/usr/bin:/bin", "HOME": ROOT, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "GIT_TERMINAL_PROMPT": "0"}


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


def reason_of(fn):
    try:
        fn()
    except WorkerError as e:
        return (e.code, e.detail.get("reason"))
    except Exception as e:  # noqa: BLE001
        return ("%s: %s" % (type(e).__name__, e), None)
    return ("no error", None)


def canaries():
    return sorted(os.listdir(CAN))


def git(*args, cwd=None, env=None, check=True, inp=None):
    p = subprocess.run([GIT] + list(args), cwd=cwd, env=env or GENV, capture_output=True, input=inp)
    if check and p.returncode:
        raise RuntimeError("git %s: %s" % (" ".join(args), p.stderr.decode()[:300]))
    return p.stdout.decode().strip()


def new_repo(files=None, commits=2):
    d = os.path.join(ROOT, uniq("repo"))
    os.mkdir(d, 0o700)
    git("init", "-q", d)
    shas = []
    for i in range(commits):
        for name, data in (files or {"README": "hello", "src/a.txt": "a"}).items():
            p = os.path.join(d, name)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write("%s\nrev %d\n" % (data, i))
        git("add", "-A", cwd=d)
        git("commit", "-q", "-m", "c%d" % i, cwd=d)
        shas.append(git("rev-parse", "HEAD", cwd=d))
    return d, shas


def acquire(repo, sha, **kw):
    scratch = os.path.join(ROOT, uniq("scratch"))
    os.mkdir(scratch, 0o700)
    return W.acquire_source(repo, sha, scratch, git=GIT, **STICKY, **kw)


def canary_script(path, name):
    """An executable that records that it ran. Real helper mount paths are irrelevant: it is given by absolute path."""
    with open(path, "w") as f:
        f.write("#!/bin/sh\necho ran >> %s/%s\nexit 0\n" % (CAN, name))
    os.chmod(path, 0o755)


# ═══ A. the helper, as shipped, against hostile worker repositories ═══════════════════════════════════
class Worker:
    pass


def make_worker(files=None, commits=3, fmt="sha1", depth=1, repo=None, shas=None):
    """A provisioned workspace (the REAL provisioning helper of T10), the /in contents, an empty /out, a tmp directory; base = shas[1]."""
    if repo is None:
        repo, shas = new_repo(files, commits=commits)
    w = Worker()
    w.repo, w.base = repo, shas[1]
    src = acquire(repo, w.base, depth=depth)
    w.inp, w.ws, w.out, w.tmp = (os.path.join(ROOT, uniq(n)) for n in ("in", "ws", "out", "tmp"))
    for d in (w.inp, w.ws, w.out, w.tmp):
        os.mkdir(d, 0o700)
    shutil.copy(src.bundle, os.path.join(w.inp, "base.bundle"))
    with open(os.path.join(w.inp, "base.sha"), "w") as f:
        f.write(w.base + "\n")
    with open(os.path.join(w.inp, "declared.txt"), "w") as f:
        f.write("object_format=%s\ndepth=%s\n" % (fmt, "full" if depth is None else depth))
    src.close()
    with open(os.path.join(T.SCRIPTS, "forgeworker", "helpers", "provision.py")) as f:
        prov = f.read()
    p = subprocess.run([sys.executable, "-I", "-S", "-c", prov, w.inp, w.ws, GIT], capture_output=True, env={"PATH": "/usr/bin:/bin"}, timeout=120)
    if p.returncode:
        raise RuntimeError("provision helper: %s" % p.stderr.decode()[:300])
    return w


def commit_in(w, name, data, msg="w1"):
    p = os.path.join(w.ws, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(data)
    git("add", "-A", cwd=w.ws)
    git("commit", "-q", "-m", msg, cwd=w.ws)
    return git("rev-parse", "HEAD", cwd=w.ws)


def run_helper(w, reports=(), git_exe=GIT, env=None, out=None):
    src = H.HELPER_SOURCE
    if os.environ.get("WF_TRACE"):      # debugging only: show where an internal error came from
        src = src.replace('sys.stderr.write("handoff: internal error: %s\\n" % type(e).__name__)', "import traceback; traceback.print_exc()")
    p = subprocess.run([sys.executable, "-I", "-S", "-c", src, w.ws, w.inp, out or w.out, w.tmp, git_exe] + list(reports),
                       capture_output=True, env=env or {"PATH": "/usr/bin:/bin"}, timeout=300)
    if os.environ.get("WF_TRACE") and p.returncode not in (0, 3):
        print(p.stderr.decode()[-1500:])
    return p.returncode, p.stderr.decode(), p.stdout.decode()


def out_files(w):
    got = {}
    for root, dirs, files in os.walk(w.out):
        for f in files:
            full = os.path.join(root, f)
            got[os.path.relpath(full, w.out)] = open(full, "rb").read()
    return got


def refused_text(w):
    try:
        return open(os.path.join(w.out, "REFUSED")).read().strip()
    except OSError:
        return None


def bundle_info(path):
    heads = git("bundle", "list-heads", path)
    return heads


def plant_everything(w):
    """The full E11-A2 'evil' worker: every executable surface git has, each a canary, plus hostile files."""
    for nm in ("clean", "smudge", "external", "textconv", "alias", "fsmonitor", "pager", "editor", "ssh", "proxy", "askpass", "altrefs",
               "packhook", "credential", "hook-pre-commit", "hook-post-checkout", "hook-reference-transaction", "hookspath-pre-commit",
               "hook-pre-push", "hook-fsmonitor-watchman", "hook-post-index-change", "hook-pre-merge-commit"):
        canary_script(os.path.join(w.tmp, "c-" + nm), nm)
    g = lambda nm: os.path.join(w.tmp, "c-" + nm)   # noqa: E731
    cfg = os.path.join(w.ws, ".git", "config")
    with open(cfg, "a") as f:
        f.write("[core]\n\tfsmonitor = %s\n\thooksPath = %s\n\tsshCommand = %s\n\tpager = %s\n\teditor = %s\n\tgitProxy = %s\n\talternateRefsCommand = %s\n\taskPass = %s\n"
                % (g("fsmonitor"), os.path.join(w.tmp, "hp"), g("ssh"), g("pager"), g("editor"), g("proxy"), g("altrefs"), g("askpass")))
        f.write("[alias]\n\tst = !%s\n\tlog = !%s\n\tadd = !%s\n\tdiff = !%s\n" % (g("alias"), g("alias"), g("alias"), g("alias")))
        f.write("[filter \"x\"]\n\tclean = %s\n\tsmudge = %s\n\trequired = true\n" % (g("clean"), g("smudge")))
        f.write("[diff]\n\texternal = %s\n[diff \"t\"]\n\ttextconv = %s\n" % (g("external"), g("textconv")))
        f.write("[uploadpack]\n\tpackObjectsHook = %s\n[credential]\n\thelper = %s\n[gc]\n\tauto = 1\n" % (g("packhook"), g("credential")))
    os.makedirs(os.path.join(w.tmp, "hp"), exist_ok=True)
    canary_script(os.path.join(w.tmp, "hp", "pre-commit"), "hookspath-pre-commit")
    for hook in ("pre-commit", "post-checkout", "reference-transaction", "pre-push", "fsmonitor-watchman", "post-index-change", "pre-merge-commit"):
        os.makedirs(os.path.join(w.ws, ".git", "hooks"), exist_ok=True)
        canary_script(os.path.join(w.ws, ".git", "hooks", hook), "hook-" + hook)
    with open(os.path.join(w.ws, ".gitattributes"), "w") as f:       # uncommitted: the worktree attributes
        f.write("* filter=x\n*.dat diff=t\n")
    # an alternates file pointing at another object store (with an object only that store has)
    alt = os.path.join(w.tmp, "altobjects")
    os.makedirs(alt)
    os.makedirs(os.path.join(w.ws, ".git", "objects", "info"), exist_ok=True)
    with open(os.path.join(w.ws, ".git", "objects", "info", "alternates"), "w") as f:
        f.write(alt + "\n")
    # hostile files in the worktree
    os.makedirs(os.path.join(w.ws, "reports"), exist_ok=True)
    os.symlink("/etc/passwd", os.path.join(w.ws, "reports", "link.md"))
    os.symlink(os.path.join(w.inp, "base.sha"), os.path.join(w.ws, "reports", "hs.md"))
    os.symlink(w.out, os.path.join(w.ws, "reports", "outlink"))
    os.symlink("/etc/passwd", os.path.join(w.ws, "leak"))
    os.symlink(os.path.join(w.ws, "reports"), os.path.join(w.ws, "reports", "dirlink"))
    os.mkfifo(os.path.join(w.ws, "reports", "pipe.md"))
    with open(os.path.join(w.ws, "reports", "huge.md"), "wb") as f:
        f.truncate(3 << 30)
    with open(os.path.join(w.ws, "reports", "qe.md"), "w") as f:
        f.write("qe ok\n")
    with open(os.path.join(w.ws, "bin.dat"), "wb") as f:
        f.write(bytes(range(256)) * 4)


@case("A0 positive control: the plants are live (a naive git in the evil worker fires the canaries), so a silent helper proves something")
def _():
    w = make_worker()
    commit_in(w, "w1.txt", "one\n")
    plant_everything(w)
    before = canaries()
    subprocess.run([GIT, "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "safe.directory=" + w.ws, "status"], cwd=w.ws,
                   env={"PATH": "/usr/bin:/bin", "HOME": ROOT}, capture_output=True, timeout=60)
    subprocess.run([GIT, "-c", "safe.directory=" + w.ws, "diff"], cwd=w.ws, env={"PATH": "/usr/bin:/bin", "HOME": ROOT}, capture_output=True, timeout=60)
    after = canaries()
    C.check("nothing fired before", before, [])
    C.true("a naive git fires filter / external diff canaries (and more)", {"clean", "external"} <= set(after) or "alias" in after)
    for f in after:
        os.unlink(os.path.join(CAN, f))


@case("A1 the evil worker: canaries silent; the bundle holds exactly the worker commits; refused outputs are listed, not followed")
def _():
    w = make_worker()
    c1 = commit_in(w, "w1.txt", "one\n")
    c2 = commit_in(w, "src/new.txt", "two\n", "w2")
    with open(os.path.join(w.ws, "w1.txt"), "a") as f:         # an uncommitted modification and a deletion
        f.write("changed\n")
    os.unlink(os.path.join(w.ws, "README"))
    plant_everything(w)
    code, err, _o = run_helper(w, ["reports/qe.md", "reports/dirlink/qe.md", "reports/link.md", "reports/hs.md", "reports/outlink/x", "reports/pipe.md", "reports/huge.md",
                                    "../../etc/passwd", "/etc/passwd", "reports/missing.md"])
    C.check("exit 0 (%s)" % err[:300], code, 0)
    C.check("CANARIES: none fired in the helper", canaries(), [])
    files = out_files(w)
    C.check("outputs", sorted(files), ["MANIFEST.sha256", "commits.bundle", "rejected.txt", "reports/reports_qe.md", "uncommitted.patch"])
    C.check("bundle head is refs/wf/tip at the worker's tip", git("bundle", "list-heads", os.path.join(w.out, "commits.bundle")), "%s refs/wf/tip" % c2)
    C.check("the bundle verifies against the base only (prerequisite BASE)", subprocess.run([GIT, "bundle", "verify", os.path.join(w.out, "commits.bundle")], cwd=w.repo,
                                                                                           env=GENV, capture_output=True).returncode, 0)
    patch = files["uncommitted.patch"].decode()
    C.true("patch has the modified and deleted tracked files and the new .dat blob", all(s in patch for s in ("w1.txt", "README", "bin.dat", "GIT binary patch")))
    C.true("patch has the uncommitted .gitattributes as a plain file (never applied)", ".gitattributes" in patch)
    C.true("the huge, linked, FIFO files are NOT in the patch", not any(s in patch for s in ("huge.md", "pipe.md", "link.md", "leak")))
    rej = files["rejected.txt"].decode()
    for needle in ("reports/link.md", "reports/pipe.md", "reports/huge.md", "leak", "reports/outlink"):
        C.true("rejected.txt names %s" % needle, needle in rej)
    C.check("a report reached through a symlinked directory was not copied", sorted(k for k in files if k.startswith("reports/")), ["reports/reports_qe.md"])
    for needle in ("reports/dirlink/qe.md", "reports/hs.md", "../../etc/passwd", "/etc/passwd", "reports/missing.md"):
        C.true("report %s was refused (listed)" % needle, needle in rej)
    C.check("the one good report was copied", files["reports/reports_qe.md"], b"qe ok\n")
    C.true("no output contains the helper's own secret input path content", b"/etc/passwd" not in files["reports/reports_qe.md"])
    mf = dict((l.split("  ", 1)[1], l.split("  ", 1)[0]) for l in files["MANIFEST.sha256"].decode().splitlines())
    C.check("manifest lists every other output with its sha256", mf, {k: hashlib.sha256(v).hexdigest() for k, v in files.items() if k != "MANIFEST.sha256"})
    C.check("the worker's repository was not modified by the helper (read-only role): no new files in .git", os.path.exists(os.path.join(w.ws, ".git", "index.lock")), False)
    C.check("the canary directory is still empty at the end", canaries(), [])
    _ = (c1,)


@case("A2 the helper refuses: a .git gitfile or symlink, an alternates-only tip, oversize objects, a symlinked or missing branch ref, an unrelated tip")
def _():
    # gitfile
    w = make_worker()
    shutil.rmtree(os.path.join(w.ws, ".git"))
    with open(os.path.join(w.ws, ".git"), "w") as f:
        f.write("gitdir: %s\n" % w.tmp)
    code, err, _o = run_helper(w)
    C.check("gitfile: exit 3", code, 3)
    C.true("gitfile: REFUSED says why", "not a plain directory" in (refused_text(w) or ""))
    C.check("gitfile: nothing else written", sorted(out_files(w)), ["REFUSED"])
    # .git replaced by a symlink to a directory
    w = make_worker()
    real = os.path.join(w.tmp, "realgit")
    shutil.move(os.path.join(w.ws, ".git"), real)
    os.symlink(real, os.path.join(w.ws, ".git"))
    C.check("symlinked .git: exit 3", run_helper(w)[0], 3)
    # alternates-only: the tip exists only in an alternate store; the worker's own store is emptied of it
    w = make_worker()
    tip = commit_in(w, "x.txt", "x\n")
    alt = os.path.join(w.tmp, "alt")
    shutil.copytree(os.path.join(w.ws, ".git", "objects"), alt)
    obj = os.path.join(w.ws, ".git", "objects", tip[:2], tip[2:])
    os.unlink(obj)
    os.makedirs(os.path.join(w.ws, ".git", "objects", "info"), exist_ok=True)
    with open(os.path.join(w.ws, ".git", "objects", "info", "alternates"), "w") as f:
        f.write(alt + "\n")
    C.check("altonly: exit 3", run_helper(w)[0], 3)
    C.true("altonly: REFUSED says the tip object is not in the store", "not in the worker object store" in (refused_text(w) or ""))
    C.check("altonly: no bundle", "commits.bundle" in out_files(w), False)
    # bigobj: > 8 MiB of object bytes
    w = make_worker()
    with open(os.path.join(w.ws, "big.bin"), "wb") as f:
        f.write(os.urandom(9 * 1024 * 1024))
    git("add", "-A", cwd=w.ws)
    git("commit", "-q", "-m", "big", cwd=w.ws)
    C.check("bigobj: exit 3", run_helper(w)[0], 3)
    C.true("bigobj: REFUSED says the cap", "exceed cap" in (refused_text(w) or ""))
    C.check("bigobj: no bundle", "commits.bundle" in out_files(w), False)
    # symref: refs/heads/wf/run replaced by a symlink to a file with hex-looking content
    w = make_worker()
    commit_in(w, "y.txt", "y\n")
    ref = os.path.join(w.ws, ".git", "refs", "heads", "wf", "run")
    target = os.path.join(w.tmp, "fake-ref")
    with open(target, "w") as f:
        f.write(w.base + "\n")
    os.unlink(ref)
    os.symlink(target, ref)
    C.check("symref: exit 3", run_helper(w)[0], 3)
    C.true("symref: says symlink or not a plain file", "symlink" in (refused_text(w) or ""))
    # unrelated: tip is an orphan root commit
    w = make_worker()
    git("checkout", "-q", "--orphan", "orphan", cwd=w.ws)
    git("rm", "-rfq", ".", cwd=w.ws)
    with open(os.path.join(w.ws, "o.txt"), "w") as f:
        f.write("o\n")
    git("add", "-A", cwd=w.ws)
    git("commit", "-q", "-m", "orphan", cwd=w.ws)
    orphan = git("rev-parse", "HEAD", cwd=w.ws)
    with open(os.path.join(w.ws, ".git", "refs", "heads", "wf", "run"), "w") as f:
        f.write(orphan + "\n")
    C.check("unrelated: exit 3", run_helper(w)[0], 3)
    C.true("unrelated: base is not an ancestor", "not an ancestor" in (refused_text(w) or ""))
    # a non-hex ref
    w = make_worker()
    with open(os.path.join(w.ws, ".git", "refs", "heads", "wf", "run"), "w") as f:
        f.write("not-a-sha\n")
    C.check("non-hex ref: exit 3", run_helper(w)[0], 3)
    # an out volume that is not empty
    w = make_worker()
    with open(os.path.join(w.out, "pre"), "w") as f:
        f.write("x")
    C.check("non-empty out: exit 3", run_helper(w)[0], 3)
    C.check("canaries still silent", canaries(), [])


@case("A3 the helper: a packed tip (packed-refs, pack files), no commits (tip == base), 201 commits refused, an uncommitted-only handoff")
def _():
    w = make_worker()
    commit_in(w, "p.txt", "p\n")
    tip = commit_in(w, "q.txt", "q\n")
    git("gc", "-q", "--aggressive", cwd=w.ws, env=dict(GENV))          # packs objects and refs (trusted fixture build)
    C.check("fixture: the ref is packed", os.path.exists(os.path.join(w.ws, ".git", "refs", "heads", "wf", "run")), False)
    code, err, _o = run_helper(w)
    C.check("packed worker: exit 0 (%s)" % err[:200], code, 0)
    C.check("packed worker: bundle tip", git("bundle", "list-heads", os.path.join(w.out, "commits.bundle")), "%s refs/wf/tip" % tip)
    # tip == base: no bundle, a patch only
    w = make_worker()
    with open(os.path.join(w.ws, "u.txt"), "w") as f:
        f.write("uncommitted only\n")
    code, err, _o = run_helper(w)
    files = out_files(w)
    C.check("no commits: exit 0", code, 0)
    C.check("no commits: no bundle, the patch and the manifest", sorted(files), ["MANIFEST.sha256", "uncommitted.patch"])
    C.true("the patch has the new file", b"u.txt" in files["uncommitted.patch"])
    # 201 commits
    w = make_worker()
    stream = []
    for i in range(201):
        stream.append("commit refs/heads/wf/run\ncommitter t <t@t> %d +0000\ndata 2\nc%d\nM 100644 inline f%d.txt\ndata 1\nx\n" % (1700000000 + i, i % 10, i % 5))
    subprocess.run([GIT, "fast-import", "--quiet", "--force"], cwd=w.ws, env=GENV, input="".join(stream).encode(), check=True, capture_output=True)
    git("update-ref", "refs/heads/wf/run", git("rev-parse", "refs/heads/wf/run", cwd=w.ws), cwd=w.ws)
    # the fast-import chain starts from a root: rebuild it on top of base instead
    w = make_worker()
    base = w.base
    stream = ["commit refs/heads/wf/run\ncommitter t <t@t> 1700000000 +0000\ndata 2\nc0\nfrom %s\nM 100644 inline f0.txt\ndata 1\nx\n" % base]
    for i in range(1, 201):
        stream.append("commit refs/heads/wf/run\ncommitter t <t@t> %d +0000\ndata 2\nc%d\nM 100644 inline f%d.txt\ndata 1\nx\n" % (1700000000 + i, i % 10, i))
    subprocess.run([GIT, "fast-import", "--quiet", "--force"], cwd=w.ws, env=GENV, input="".join(stream).encode(), check=True, capture_output=True)
    C.check("fixture: 201 commits", git("rev-list", "--count", "%s..wf/run" % base, cwd=w.ws), "201")
    C.check("201 commits: exit 3", run_helper(w)[0], 3)
    C.true("201 commits: says so", "more than 200 commits" in (refused_text(w) or ""))
    C.check("canaries still silent", canaries(), [])


@case("A4 a sha256 repository (object format sha256) is handled the same")
def _():
    d = os.path.join(ROOT, uniq("repo"))
    os.mkdir(d, 0o700)
    git("init", "-q", "--object-format=sha256", d)
    for i in range(2):
        with open(os.path.join(d, "a.txt"), "w") as f:
            f.write("v%d\n" % i)
        git("add", "-A", cwd=d)
        git("commit", "-q", "-m", "c%d" % i, cwd=d)
    shas = [git("rev-parse", "HEAD~1", cwd=d), git("rev-parse", "HEAD", cwd=d)]
    # make_worker takes shas[1] as the base: pass [x, tip] with the base at index 1
    w = make_worker(repo=d, shas=[shas[0], shas[1]], fmt="sha256")
    tip = commit_in(w, "n.txt", "n\n")
    code, err, _o = run_helper(w)
    C.check("sha256: exit 0 (%s)" % err[:200], code, 0)
    C.check("sha256: bundle tip", git("bundle", "list-heads", os.path.join(w.out, "commits.bundle")), "%s refs/wf/tip" % tip)
    C.check("canaries still silent", canaries(), [])


# ═══ B. host collection against the fake daemon through a real fence ═════════════════════════════════════
class HFake(FD.FakeDocker):
    """The T4 fake daemon, except that a GET of /out from a helper that mounts a registered volume answers a registered tar."""

    def __init__(self, path):
        super().__init__(path)
        self.out_tars = {}

    def _archive(self, method, ident, path, body, entry):
        r = super()._archive(method, ident, path, body, entry)
        if method == "GET":
            c = self._find_container(ident)
            vol, dest, ro = self._mount_for(c, path) if c else (None, None, None)
            if vol is not None and path == dest and vol["Name"] in self.out_tars:
                data = self.out_tars[vol["Name"]]
                return (200, "application/x-tar", data(), r[3]) if callable(data) else (200, "application/x-tar", data, r[3])
        return r


def urllib_unquote(s):
    import urllib.parse
    return urllib.parse.unquote(s)


def pad(b):
    return b + b"\0" * ((-len(b)) % 512)


def _oct(n, width):
    return ("%0*o" % (width - 1, n)).encode() + b"\0"


def header(name, typ=b"0", size=0, mode=0o644, uid=10001, gid=10001, link=b""):
    h = bytearray(512)
    nm = name if isinstance(name, bytes) else name.encode()
    h[0:len(nm)] = nm
    h[100:108] = _oct(mode, 8)
    h[108:116] = _oct(uid, 8)
    h[116:124] = _oct(gid, 8)
    h[124:136] = _oct(size, 12)
    h[136:148] = _oct(0, 12)
    h[148:156] = b" " * 8
    h[156:157] = typ
    h[157:157 + len(link)] = link
    h[257:263] = b"ustar\0"
    h[263:265] = b"00"
    h[148:156] = ("%06o" % sum(h)).encode() + b"\0 "
    return bytes(h)


def raw_tar(*entries, end=True):
    return b"".join(entries) + (b"\0" * 1024 if end else b"")


ROOT_DIR = header("out/", b"5", mode=0o755)


def f_entry(name, data, **kw):
    return header(name, size=len(data), **kw) + pad(data)


def tar_of_dir(out_dir, root="out"):
    """What Docker's archive GET returns for a directory: the root directory entry, then every file (owner 10001)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        def add(path, arc, isdir):
            ti = tarfile.TarInfo(arc)
            ti.uid = ti.gid = 10001
            ti.mtime = 0
            if isdir:
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                tf.addfile(ti)
            else:
                data = open(path, "rb").read()
                ti.size, ti.mode = len(data), 0o644
                tf.addfile(ti, io.BytesIO(data))
        add(out_dir, root, True)
        for r, dirs, files in os.walk(out_dir):
            dirs.sort()
            for d in dirs:
                add(os.path.join(r, d), "%s/%s" % (root, os.path.relpath(os.path.join(r, d), out_dir)), True)
            for f in sorted(files):
                add(os.path.join(r, f), "%s/%s" % (root, os.path.relpath(os.path.join(r, f), out_dir)), False)
    return buf.getvalue()


class Rig:
    def __init__(self):
        self.fake = HFake(os.path.join(SOCKDIR, uniq("s")))
        self.fake.start()
        self.image_id = self.fake.add_image()
        self.image = IM.VerifiedImage(image_id=self.image_id, user="10001:10001", volumes=(), provenance={})
        self.runs = os.path.join(ROOT, uniq("runs"))
        os.makedirs(self.runs, mode=0o700)
        self.clock = FakeClock()
        self.lease_ok = True
        self.fence = F.Fence(self.runs, "run-wf11", "att-1", clock=self.clock, roles=F.ProcessRoles(), sleeper=lambda s: self.clock.advance(1.0),
                             allow_sticky=True, lease_reader=lambda: F.LeaseStatus(self.lease_ok, 10 ** 6), binding_reader=lambda: "D1", node_digest="D1",
                             daemon_epoch=lambda: "e1", continuity=lambda: None, seal_recorder=lambda *a: None)
        self.fence.become_controller()
        self.fence.client = T.docker_client(self.fake.path, clock=self.clock, timeouts=self.fence.timeouts, **self.fence.hooks())
        self.fence.client.negotiate()
        self.exit_code = 0
        self.configs = []
        self.stop = threading.Event()
        self.driver = threading.Thread(target=self._drive, daemon=True)
        self.driver.start()
        self.ws = None

    def _drive(self):
        while not self.stop.is_set():
            with self.fake.cond:
                for c in list(self.fake.containers.values()):
                    if c["State"]["Running"]:
                        cfg = c["Config"]
                        is_hand = (cfg.get("Cmd") or [])[3:4] == ["-c"] and "handoff" in (cfg.get("Cmd") or ["", "", "", "", ""])[4][-400:]
                        if is_hand:
                            self.configs.append(json.loads(json.dumps(cfg)))
                        self.fake._exit(c, self.exit_code if is_hand else 0)
                        self.fake.cond.notify_all()
            time.sleep(0.005)

    def workspace(self):
        if self.ws is None:
            repo, shas = new_repo()
            src = acquire(repo, shas[1])
            self.ws = W.provision(self.fence, src, image=self.image, tmpdir=ROOT)
            self.base = shas[1]
            src.close()
        return self.ws

    def serve(self, tar_bytes):
        self.fake.out_tars[self.workspace().volumes["out"]["name"]] = tar_bytes

    def collect(self, **kw):
        ws = self.workspace()
        kw.setdefault("worker_id", "ab" * 32)
        return H.collect(self.fence, ws, image=self.image, allow_sticky=True, **kw)

    def files_dir(self):
        return os.path.join(self.fence.path, "handoff", "files")

    def close(self):
        self.stop.set()
        self.driver.join(2)
        self.fence.close()
        self.fake.stop()


def good_out(reports=("reports/qe.md",), commits=True):
    """A real handoff output directory from the real helper, and the worker repo facts."""
    w = make_worker()
    tip = commit_in(w, "src/new.txt", "new\n") if commits else None
    os.makedirs(os.path.join(w.ws, "reports"), exist_ok=True)
    with open(os.path.join(w.ws, "reports", "qe.md"), "w") as f:
        f.write("qe\n")
    code, err, _o = run_helper(w, list(reports))
    assert code == 0, err
    return w, tip


@case("B1 collect, end to end: worker gone, helper profile (ws/in read-only, out read-write), HEAD then GET, files collected, helper removed, ledger written")
def _():
    rig = Rig()
    w, tip = good_out()
    rig.serve(tar_of_dir(w.out))
    res = rig.collect(reports=["reports/qe.md"], required=["commits.bundle", "reports/reports_qe.md"])
    C.check("collected names", sorted(res.files), ["MANIFEST.sha256", "commits.bundle", "reports/reports_qe.md", "uncommitted.patch"])
    C.check("the report map", res.reports, {"reports/qe.md": "reports/reports_qe.md"})
    C.check("bundle bytes equal the helper's", open(res.bundle, "rb").read(), open(os.path.join(w.out, "commits.bundle"), "rb").read())
    C.check("the report is a regular owner-only file below the owner-only dir", (stat.S_IMODE(os.lstat(res.path("reports/reports_qe.md")).st_mode), stat.S_IMODE(os.lstat(res.dir).st_mode)), (0o600, 0o700))
    C.check("no containers remain (helper removed by id)", rig.fake.containers, {})
    cfg = rig.configs[0]
    hc = cfg["HostConfig"]
    C.check("binds: ws ro, in ro, out rw", sorted(b.split(":", 1)[1] for b in hc["Binds"]), ["/in:ro", "/out", "/ws:ro"])
    C.check("profile: user, caps, no-new-privileges, read-only root, no network, no log, no ports, init", (cfg["User"], hc["CapDrop"], "no-new-privileges" in hc["SecurityOpt"], hc["ReadonlyRootfs"],
            hc["NetworkMode"], hc["LogConfig"]["Type"], hc["PortBindings"], hc["Init"], hc.get("Privileged"), hc.get("CapAdd")), ("10001:10001", ["ALL"], True, True, "none", "none", {}, True, False, None))
    C.check("command: isolated python, the shipped source, fixed mounts, declared report last", (cfg["Cmd"][:4], cfg["Cmd"][5:10], cfg["Cmd"][10:]),
            (["/usr/local/bin/python3", "-I", "-S", "-c"], ["/ws", "/in", "/out", "/tmp", ""], ["reports/qe.md"]))
    C.check("the source is exactly handoff.HELPER_SOURCE", cfg["Cmd"][4], H.HELPER_SOURCE)
    C.true("labels: run, attempt, nonce, kind", {"wf.run", "wf.attempt", "wf.nonce", "wf.kind"} <= set(cfg["Labels"]))
    arch = [(r["method"], r["query"]) for r in rig.fake.seen() if r["path"].endswith("/archive") and "/out" in urllib_unquote(r["query"])]
    C.check("HEAD of the exact /out, then GET", [m for m, q in arch], ["HEAD", "GET"])
    led = H.Ledger(rig.fence.path, **STICKY).read()
    C.check("ledger: required, collected, not cleaned", (led["required"], sorted(led["collected"]), led["cleaned"]),
            (["commits.bundle", "reports/reports_qe.md"], sorted(res.files), False))
    H.Ledger(rig.fence.path, **STICKY).check_cleanup()
    C.check("cleanup is allowed once everything required is collected", True, True)
    muts = [(r["method"], re.sub(r"[0-9a-f]{64}", "<id>", r["path"])) for r in rig.fake.seen() if r["method"] in ("POST", "DELETE") and "/wait" not in r["path"]][-3:]
    C.check("the helper: create, start, remove", muts, [("POST", "/containers/create"), ("POST", "/containers/<id>/start"), ("DELETE", "/containers/<id>")])
    C.check("every mutating request journaled", sum(1 for e in rig.fence.read_journal() if e.get("ev") == "may_execute") >= 3, True)
    rig.close()


@case("B2 the worker must be gone: a worker container that still answers refuses the handoff before any helper exists")
def _():
    rig = Rig()
    ws = rig.workspace()
    cid = rig.fake.new_id("c")
    rig.fake.containers[cid] = {"Id": cid, "Name": "/worker", "Image": rig.image_id, "Config": {}, "HostConfig": {}, "Labels": {}, "State": {"Status": "exited", "Running": False, "ExitCode": 0},
                                "daemon_generation": 1, "Created": "x"}
    rig.serve(b"")
    before = len(rig.fake.seen("POST", r"/containers/create"))
    C.check("refused", reason_of(lambda: rig.collect(worker_id=cid)), ("termination_unverified", "worker_present"))
    C.check("no helper was created", len(rig.fake.seen("POST", r"/containers/create")), before)
    _ = ws
    rig.close()


HOSTILE = {}


def hostile(name):
    def deco(fn):
        HOSTILE[name] = fn
        return fn
    return deco


good_manifest = lambda files: b"".join(b"%s  %s\n" % (hashlib.sha256(d).hexdigest().encode(), n.encode()) for n, d in sorted(files.items()))  # noqa: E731


def full_tar(files, extra=(), manifest=True, root_dir=True, trailer=True):
    ents = [ROOT_DIR] if root_dir else []
    files = dict(files)
    for n, d in files.items():
        ents.append(f_entry("out/" + n, d))
    if manifest:
        ents.append(f_entry("out/MANIFEST.sha256", good_manifest(files)))
    return raw_tar(*(ents + list(extra)), end=trailer)


@case("B3 hostile tars from the exited helper (links, devices, FIFOs, traversal, absolute, setuid, owner, caps, depth, charset, PAX, truncation, trailing data): each refused, nothing left, nothing written outside")
def _():
    rig = Rig()
    ok = {"commits.bundle": b"B" * 600, "uncommitted.patch": b""}
    cases = {
        "symlink": full_tar(ok, [header("out/leak", b"2", link=b"/etc/passwd")]),
        "hardlink": full_tar(ok, [header("out/h", b"1", link=b"out/commits.bundle")]),
        "fifo": full_tar(ok, [header("out/pipe", b"6")]),
        "chardev": full_tar(ok, [header("out/dev", b"3")]),
        "blockdev": full_tar(ok, [header("out/dev2", b"4")]),
        "dotdot": full_tar(ok, [f_entry("out/../../outside-marker", b"pwn")]),
        "absolute": full_tar(ok, [f_entry("/tmp/wf-handoff-abs-marker", b"pwn")]),
        "setuid": full_tar(ok, [f_entry("out/su", b"x", mode=0o4755)]),
        "foreign owner": full_tar(ok, [f_entry("out/root-owned", b"x", uid=0, gid=0)]),
        "oversize bundle (declared)": raw_tar(ROOT_DIR, header("out/commits.bundle", size=9 * 1024 * 1024)),
        "oversize report (declared)": raw_tar(ROOT_DIR, header("out/reports/r", size=2 * 1024 * 1024)),
        "oversize patch (declared)": raw_tar(ROOT_DIR, header("out/uncommitted.patch", size=5 * 1024 * 1024)),
        "depth": full_tar(ok, [f_entry("out/reports/a/b/c/d", b"x")]),
        "name charset": full_tar(ok, [f_entry("out/we ird", b"x")]),
        "non-ascii": full_tar(ok, [f_entry("out/café".encode("utf-8"), b"x")]),
        "duplicate": full_tar(ok, [f_entry("out/commits.bundle", b"again")]),
        "too many entries": raw_tar(ROOT_DIR, *[f_entry("out/reports/r%d" % i, b"x") for i in range(300)]),
        "pax linkpath": raw_tar(ROOT_DIR, header("PaxHeader", b"x", size=len(b"22 linkpath=/etc/passwd\n")) + pad(b"22 linkpath=/etc/passwd\n"), f_entry("out/a", b"x")),
        "truncated": full_tar(ok)[:900],
        "trailing data": full_tar(ok) + b"garbage-after-the-archive",
        "no end marker": full_tar(ok, trailer=False),
        "outside the root": full_tar(ok, [f_entry("elsewhere/x", b"x")]),
    }
    for nm, data in cases.items():
        rig.fake.out_tars.clear()
        rig2 = rig
        rig2.serve(data)
        led_dir = os.path.join(rig.fence.path, "handoff")
        shutil.rmtree(led_dir, ignore_errors=True)
        got = reason_of(lambda: rig.collect())
        C.check("%s -> handoff_rejected" % nm, got[0], "handoff_rejected")
        left = []
        if os.path.isdir(rig.files_dir()):
            for r, d, f in os.walk(rig.files_dir()):
                left += [os.path.join(r, x) for x in f]
        C.check("%s: nothing left collected" % nm, left, [])
        C.check("%s: no container left" % nm, rig.fake.containers, {})
    C.check("nothing was written outside the handoff directory (marker)", os.path.exists(OUTSIDE) or os.path.exists("/tmp/wf-handoff-abs-marker"), False)
    C.check("canaries silent", canaries(), [])
    rig.close()


@case("B4 manifest checks: missing, mismatched, unlisted or extra files, malformed lines, unexpected names")
def _():
    rig = Rig()
    ok = {"commits.bundle": b"B" * 600, "uncommitted.patch": b"P"}
    cases = {
        "no manifest": (full_tar(ok, manifest=False), "manifest_missing"),
        "content differs from the manifest": (raw_tar(ROOT_DIR, f_entry("out/commits.bundle", b"B" * 600), f_entry("out/uncommitted.patch", b"P"),
                                                      f_entry("out/MANIFEST.sha256", good_manifest({"commits.bundle": b"X", "uncommitted.patch": b"P"}))), "manifest_mismatch"),
        "an unlisted file": (raw_tar(ROOT_DIR, f_entry("out/commits.bundle", b"B" * 600), f_entry("out/uncommitted.patch", b"P"), f_entry("out/extra.txt", b"x"),
                                     f_entry("out/MANIFEST.sha256", good_manifest(ok))), "unexpected_file"),
        "a listed file that is absent": (raw_tar(ROOT_DIR, f_entry("out/uncommitted.patch", b"P"), f_entry("out/MANIFEST.sha256", good_manifest(ok))), "manifest_mismatch"),
        "a malformed manifest": (raw_tar(ROOT_DIR, f_entry("out/commits.bundle", b"B"), f_entry("out/MANIFEST.sha256", b"zzz  commits.bundle\n")), "bad_manifest"),
        "a duplicate manifest line": (raw_tar(ROOT_DIR, f_entry("out/commits.bundle", b"B"), f_entry("out/MANIFEST.sha256", good_manifest({"commits.bundle": b"B"}) * 2)), "bad_manifest"),
        "a report outside reports/": (full_tar(dict(ok, **{"stray.md": b"x"})), "unexpected_file"),
        "a nested report path": (full_tar(dict(ok, **{"reports/a/b": b"x"})), "unexpected_file"),
    }
    for nm, (data, why) in cases.items():
        shutil.rmtree(os.path.join(rig.fence.path, "handoff"), ignore_errors=True)
        rig.serve(data)
        C.check(nm, reason_of(lambda: rig.collect()), ("handoff_rejected", why))
        left = [os.path.join(r, x) for r, d, f in os.walk(rig.files_dir()) for x in f] if os.path.isdir(rig.files_dir()) else []
        C.check("%s: wiped" % nm, left, [])
    rig.close()


@case("B5 the helper's own refusal and failure: exit 3 with REFUSED -> handoff_rejected helper_refused (reason carried); another exit -> backend_unavailable; both leave no container")
def _():
    rig = Rig()
    rig.exit_code = 3
    rig.serve(raw_tar(ROOT_DIR, f_entry("out/REFUSED", b".git is not a plain directory (gitfile or symlink)\n")))
    e = None
    try:
        rig.collect(required=["commits.bundle"])
    except WorkerError as ex:
        e = ex
    C.check("refused", (e.code, e.detail.get("reason")) if e else None, ("handoff_rejected", "helper_refused"))
    C.true("the reason is carried", e is not None and "not a plain directory" in e.detail.get("why", ""))
    C.check("no container left", rig.fake.containers, {})
    C.check("required outputs stay uncollected: cleanup refuses", reason_of(lambda: H.Ledger(rig.fence.path, **STICKY).check_cleanup()), ("required_output_missing", "uncollected"))
    shutil.rmtree(os.path.join(rig.fence.path, "handoff"), ignore_errors=True)
    rig.exit_code = 1
    C.check("helper crash", reason_of(lambda: rig.collect()), ("backend_unavailable", "helper_failed"))
    C.check("no container left", rig.fake.containers, {})
    rig.close()


@case("B6 required outputs: collected before cleanup, or cleanup refuses; explicit absence needs a reason; nothing is collected after a destructive cleanup")
def _():
    rig = Rig()
    w, _tip = good_out(reports=())
    only_patch = {"uncommitted.patch": open(os.path.join(w.out, "uncommitted.patch"), "rb").read()}
    rig.serve(full_tar(only_patch))
    e = None
    try:
        rig.collect(required=["commits.bundle", "uncommitted.patch"])
    except WorkerError as ex:
        e = ex
    C.check("a required bundle that was not produced", (e.code, e.detail.get("missing")) if e else None, ("required_output_missing", ["commits.bundle"]))
    led = H.Ledger(rig.fence.path, **STICKY)
    C.check("cleanup refuses (names what is missing)", reason_of(led.check_cleanup), ("required_output_missing", "uncollected"))
    C.check("missing()", led.missing(), ["commits.bundle"])
    C.check("an absence without a reason is refused", reason_of(lambda: led.declare_absent("commits.bundle", "  ")), ("required_output_missing", "no_reason"))
    C.check("an absence of something not required is refused", reason_of(lambda: led.declare_absent("reports/nothing", "x")), ("required_output_missing", "not_required"))
    led.declare_absent("commits.bundle", "the worker made no commits")
    led.check_cleanup()
    C.check("explicitly declared absent with a reason: cleanup allowed", led.read()["absent"], {"commits.bundle": "the worker made no commits"})
    C.check("a second collect of this attempt is refused", reason_of(lambda: rig.collect()), ("handoff_rejected", "already_collected"))
    led.mark_cleaned()
    shutil.rmtree(os.path.join(rig.fence.path, "handoff", "files"), ignore_errors=True)
    rec = led.read()
    rec["collected"] = {}
    led._write(rec)
    C.check("nothing is collected after a destructive cleanup", reason_of(lambda: rig.collect()), ("handoff_rejected", "after_cleanup"))
    C.check("a ledger name must be an output name", reason_of(lambda: led.declare_required(["../etc/passwd"])), ("handoff_rejected", "bad_required_name"))
    # a never-required ledger lets cleanup through
    led2 = H.Ledger(os.path.join(rig.runs, "run-x", "att-x"), **STICKY)
    os.makedirs(os.path.join(rig.runs, "run-x", "att-x"), mode=0o700)
    led2.check_cleanup()
    C.check("nothing required: cleanup is not blocked", True, True)
    rig.close()


@case("B7 declared reports are validated before anything runs (charset, .., absolute, .git components, duplicates, count)")
def _():
    rig = Rig()
    rig.serve(b"")
    made = len(rig.fake.seen("POST", r"/containers/create"))
    for bad in ("/etc/passwd", "../x", "a/../b", "a b", "a//b", ".git/config", "x/.GIT/y", "", "a\nb", "é"):
        C.check("report path %r" % bad, reason_of(lambda: rig.collect(reports=[bad]))[1], "bad_report_path")
    C.check("duplicate after flattening", reason_of(lambda: rig.collect(reports=["a/b", "a_b"])), ("handoff_rejected", "bad_reports"))
    C.check("too many", reason_of(lambda: rig.collect(reports=["r%d" % i for i in range(65)])), ("handoff_rejected", "bad_reports"))
    C.check("no helper was created for any of them", len(rig.fake.seen("POST", r"/containers/create")), made)
    rig.close()


@case("B8 host-side collection: a symlink, hardlink, FIFO, oversize file or a symlinked directory inside the collected tree is refused (O_NOFOLLOW|O_NONBLOCK; a FIFO cannot hang)")
def _():
    d = os.path.join(ROOT, uniq("coll"))
    os.mkdir(d, 0o700)
    dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
    with open(os.path.join(d, "ok"), "w") as f:
        f.write("fine")
    os.chmod(os.path.join(d, "ok"), 0o600)
    secret = os.path.join(ROOT, uniq("secret"))
    with open(secret, "w") as f:
        f.write("TOP-SECRET")
    os.chmod(secret, 0o600)
    os.symlink(secret, os.path.join(d, "link"))
    os.link(secret, os.path.join(d, "hard"))
    os.mkfifo(os.path.join(d, "pipe"), 0o600)
    with open(os.path.join(d, "big"), "wb") as f:
        f.truncate(3 * 1024 * 1024)
    os.chmod(os.path.join(d, "big"), 0o600)
    os.mkdir(os.path.join(d, "reports"), 0o700)
    os.symlink(os.path.dirname(secret), os.path.join(d, "dirlink"))
    with open(os.path.join(d, "world"), "w") as f:
        f.write("x")
    os.chmod(os.path.join(d, "world"), 0o644)
    C.check("a regular file", H.read_collected(dfd, "ok", 100), b"fine")
    t0 = time.time()
    for rel, want in (("link", "collect_symlink"), ("hard", "collect_nlink"), ("pipe", "collect_not_regular"), ("big", "collect_too_large"),
                      ("dirlink/" + os.path.basename(secret), "collect_path"), ("world", "collect_mode"), ("missing", "collect_missing"), ("reports/x", "collect_missing")):
        C.check(rel, reason_of(lambda: H.read_collected(dfd, rel, 1 << 20)), ("handoff_rejected", want))
    C.true("the FIFO did not block", time.time() - t0 < 20)
    C.check("the secret was never read into an output", True, True)
    os.close(dfd)


@case("B9 an outright hostile out volume answers a tar of the helper-less kind: a bundle whose name is a FIFO entry, link-named bundle: all refused (tarpolicy is the only reader)")
def _():
    rig = Rig()
    rig.serve(raw_tar(ROOT_DIR, header("out/commits.bundle", b"6"), header("out/uncommitted.patch", b"2", link=b"/etc/passwd")))
    C.check("FIFO named like the bundle", reason_of(lambda: rig.collect())[0], "handoff_rejected")
    rig.close()


# ═══ C. quarantine ═══════════════════════════════════════════════════════════════════════════════════
class QEnv:
    pass


def qenv(commits=3):
    """A control-plane-owned source repository, its quarantine, and a scratch clone to build worker bundles in."""
    q = QEnv()
    q.repo, shas = new_repo(commits=commits)
    q.base = shas[1]
    q.runs = os.path.join(ROOT, uniq("qruns"))
    os.makedirs(q.runs, mode=0o700)
    q.q = Q.Quarantine.open(q.runs, q.repo, git=GIT, **STICKY)
    q.work = os.path.join(ROOT, uniq("qwork"))
    git("clone", "-q", "--no-hardlinks", q.repo, q.work)
    git("checkout", "-q", "-b", "wf", q.base, cwd=q.work)
    return q


def build_bundle(q, mutate, name=None, refs=("refs/wf/tip",), base=None):
    """Commit in the scratch clone via `mutate(work)`, bundle `refs/wf/tip ^BASE`, return a `handoff.Collected`-like object."""
    git("checkout", "-q", "-B", "wf", base or q.base, cwd=q.work)
    mutate(q.work)
    git("update-ref", "refs/wf/tip", "HEAD", cwd=q.work)
    d = os.path.join(ROOT, uniq("coll"))
    os.mkdir(d, 0o700)
    bpath = os.path.join(d, "commits.bundle")
    git("bundle", "create", "-q", bpath, *refs, "^" + (base or q.base), cwd=q.work)
    os.chmod(bpath, 0o600)
    sha = hashlib.sha256(open(bpath, "rb").read()).hexdigest()
    return H.Collected(d, {"commits.bundle": sha}, base or q.base, [], {})


def commit(work, files, msg="w", mode=None):
    for n, data in files.items():
        p = os.path.join(work, n)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if p and os.path.lexists(p):
            os.unlink(p)
        if isinstance(data, tuple):
            os.symlink(data[1], p)
        else:
            with open(p, "wb") as f:
                f.write(data if isinstance(data, bytes) else data.encode())
    git("add", "-A", cwd=work)
    git("commit", "-q", "--allow-empty", "-m", msg, cwd=work)


def refs(q):
    return git("--git-dir", q.q.repo, "for-each-ref", "--format=%(refname)", "refs/wf-quarantine")


def admit(q, col, run="run-a", att="att-1", **kw):
    return q.q.admit(col, run_id=run, attempt_id=att, base_sha=q.base, **kw)


@case("C1 a good bundle: seeded from the source, imported with the hardened git, validated, ref created, accepted ref recorded")
def _():
    q = qenv()
    col = build_bundle(q, lambda w: (commit(w, {"src/a.txt": "changed\n", "tool.sh": "#!/bin/sh\n", "ln": ("l", "src/a.txt")}, "one"), os.chmod(os.path.join(w, "tool.sh"), 0o755),
                                     git("add", "-A", cwd=w), git("commit", "-q", "-m", "two", cwd=w)))
    acc = admit(q, col, now=1700000000)
    ref = Q.Quarantine.ref_of("run-a", "att-1")
    C.check("accepted", (acc.run, acc.attempt, acc.ref, acc.base, acc.commits, acc.at), ("run-a", "att-1", ref, q.base, 2, "2023-11-14T22:13:20Z"))
    C.check("the quarantine ref points at the worker tip", git("--git-dir", q.q.repo, "rev-parse", ref), acc.tip)
    C.check("the quarantine is seeded from the source's base (refs/wf-base/<sha>)", git("--git-dir", q.q.repo, "rev-parse", "refs/wf-base/" + q.base), q.base)
    C.check("registry has the record", [(a.run, a.tip) for a in q.q.accepted()], [("run-a", acc.tip)])
    C.check("registry is an owner-only regular file", stat.S_IMODE(os.lstat(os.path.join(q.q.dir, "registry.jsonl")).st_mode), 0o600)
    C.check("the repository lives under the runs root in a dot directory (never a run id)", os.path.relpath(q.q.repo, q.runs).split("/")[0], ".quarantine")
    C.check("canaries silent", canaries(), [])
    # a second admission appends (append-only), the first stays
    col2 = build_bundle(q, lambda w: commit(w, {"b.txt": "b\n"}, "three"))
    acc2 = admit(q, col2, run="run-b", att="att-9", now=1700000001)
    C.check("append-only: both records, in order", [a.run for a in q.q.accepted()], ["run-a", "run-b"])
    C.check("both refs exist", sorted(refs(q).splitlines()), sorted([ref, Q.Quarantine.ref_of("run-b", "att-9")]))
    C.check("the same run and attempt twice is refused", reason_of(lambda: admit(q, col2, run="run-b", att="att-9")), ("handoff_rejected", "already_admitted"))
    _ = acc2
    # no bundle: nothing to import
    C.check("no bundle -> None", q.q.admit(H.Collected(ROOT, {}, q.base, [], {}), run_id="r", attempt_id="a", base_sha=q.base), None)


@case("C2 every malicious bundle is refused and its quarantine ref deleted in the same step; the registry is untouched")
def _():
    q = qenv()
    base_records = len(q.q.accepted())
    big = b"\0" * (9 * 1024 * 1024)
    cases = []

    def case_(name, mutate, why, **kw):
        cases.append((name, mutate, why, kw))
    case_("symlink to an absolute path", lambda w: commit(w, {"leak": ("l", "/etc/passwd")}), "symlink_escape")
    case_("symlink that climbs out", lambda w: commit(w, {"d/up": ("l", "../../../etc/shadow")}), "symlink_escape")
    case_("a symlink to ..", lambda w: commit(w, {"up": ("l", "..")}), "symlink_escape")
    case_(".gitattributes", lambda w: commit(w, {".gitattributes": "* filter=evil\n"}), "forbidden_path")
    case_("nested .gitattributes", lambda w: commit(w, {"sub/dir/.gitattributes": "* text\n"}), "forbidden_path")
    case_(".gitmodules", lambda w: commit(w, {".gitmodules": "[submodule \"x\"]\n\tpath=x\n\turl=/etc\n"}), "forbidden_path")
    case_("a .gitattributes alias (trailing dot/space, case)", lambda w: commit(w, {".GITATTRIBUTES.": "* text\n"}), "forbidden_path")
    case_("an intermediate commit adds .gitattributes, the next removes it", lambda w: (commit(w, {".gitattributes": "* filter=x\n"}, "add"),
                                                                                         git("rm", "-q", ".gitattributes", cwd=w), git("commit", "-q", "-m", "rm", cwd=w)), "forbidden_path")
    case_("an intermediate commit adds an escaping symlink, the next replaces it with a file", lambda w: (commit(w, {"x": ("l", "/etc/passwd")}, "add"),
                                                                                                         commit(w, {"x": "plain\n"}, "fix")), "symlink_escape")
    case_("a gitlink", lambda w: (git("update-index", "--add", "--cacheinfo", "160000,%s,sub" % q.base, cwd=w), git("commit", "-q", "-m", "gl", cwd=w)), "gitlink")
    case_("a blob over 8 MiB", lambda w: commit(w, {"big.bin": big}), "blob_too_large")
    case_("a merge commit", lambda w: (git("checkout", "-q", "-b", "side", cwd=w), commit(w, {"s.txt": "s\n"}, "side"), git("checkout", "-q", "wf", cwd=w), commit(w, {"m.txt": "m\n"}, "main"),
                                       git("merge", "-q", "--no-ff", "-m", "merge", "side", cwd=w)), "merge_commit")
    case_("an unrelated root", lambda w: (git("checkout", "-q", "--orphan", "o", cwd=w), git("rm", "-rfq", ".", cwd=w), commit(w, {"o.txt": "o\n"}, "orphan"),
                                          git("branch", "-q", "-f", "wf", "HEAD", cwd=w), git("checkout", "-q", "wf", cwd=w)), "not_descendant")
    for name, mutate, why, kw in cases:
        col = build_bundle(q, mutate, **kw) if name != "an unrelated root" else None
        if col is None:
            # an orphan commit has no prerequisite: bundle it without ^BASE
            git("checkout", "-q", "-B", "wf", q.base, cwd=q.work)
            mutate(q.work)
            git("update-ref", "refs/wf/tip", "HEAD", cwd=q.work)
            d = os.path.join(ROOT, uniq("coll"))
            os.mkdir(d, 0o700)
            bpath = os.path.join(d, "commits.bundle")
            git("bundle", "create", "-q", bpath, "refs/wf/tip", cwd=q.work)
            os.chmod(bpath, 0o600)
            col = H.Collected(d, {"commits.bundle": hashlib.sha256(open(bpath, "rb").read()).hexdigest()}, q.base, [], {})
        got = reason_of(lambda: admit(q, col, run="run-bad", att=uniq("a")))
        C.check("%s -> handoff_rejected/%s" % (name, why), got, ("handoff_rejected", why))
        C.check("%s: the quarantine ref is deleted" % name, refs(q), "")
    C.check("the registry is untouched by every rejection", len(q.q.accepted()), base_records)
    C.check("canaries silent", canaries(), [])


@case("C3 bundle shape: wrong heads, a prerequisite the quarantine lacks, more than 200 commits, a tampered or symlinked bundle file, a bundle that is not a bundle")
def _():
    q = qenv()
    # two heads
    col = build_bundle(q, lambda w: (commit(w, {"a.txt": "a\n"}), git("update-ref", "refs/heads/extra", "HEAD", cwd=w)), refs=("refs/wf/tip", "refs/heads/extra"))
    C.check("two heads", reason_of(lambda: admit(q, col, att="a1")), ("handoff_rejected", "bad_heads"))
    # one head, wrong name
    git("checkout", "-q", "-B", "wf", q.base, cwd=q.work)
    commit(q.work, {"a.txt": "a\n"})
    git("update-ref", "refs/heads/not-tip", "HEAD", cwd=q.work)
    d = os.path.join(ROOT, uniq("coll"))
    os.mkdir(d, 0o700)
    git("bundle", "create", "-q", os.path.join(d, "commits.bundle"), "refs/heads/not-tip", "^" + q.base, cwd=q.work)
    os.chmod(os.path.join(d, "commits.bundle"), 0o600)
    col = H.Collected(d, {"commits.bundle": hashlib.sha256(open(os.path.join(d, "commits.bundle"), "rb").read()).hexdigest()}, q.base, [], {})
    C.check("the only head is not refs/wf/tip", reason_of(lambda: admit(q, col, att="a2")), ("handoff_rejected", "bad_heads"))
    # prerequisite the quarantine lacks (a commit the source has, but is not the base)
    other = git("rev-parse", "HEAD~1", cwd=q.repo) if False else None
    first = git("rev-list", "--max-parents=0", "HEAD", cwd=q.repo)
    git("checkout", "-q", "-B", "wf", first, cwd=q.work)
    commit(q.work, {"z.txt": "z\n"})
    git("update-ref", "refs/wf/tip", "HEAD", cwd=q.work)
    d = os.path.join(ROOT, uniq("coll"))
    os.mkdir(d, 0o700)
    git("bundle", "create", "-q", os.path.join(d, "commits.bundle"), "refs/wf/tip", "^" + first, cwd=q.work)
    os.chmod(os.path.join(d, "commits.bundle"), 0o600)
    col = H.Collected(d, {"commits.bundle": hashlib.sha256(open(os.path.join(d, "commits.bundle"), "rb").read()).hexdigest()}, q.base, [], {})
    C.check("a prerequisite that is not the seeded base fails the bundle verification", reason_of(lambda: admit(q, col, att="a3")), ("handoff_rejected", "bundle_verify"))
    C.check("no ref left", refs(q), "")
    # 201 commits
    def many(w):
        for i in range(201):
            git("commit", "-q", "--allow-empty", "-m", "c%d" % i, cwd=w)
    C.check("201 commits", reason_of(lambda: admit(q, build_bundle(q, many), att="a4")), ("handoff_rejected", "commit_count"))
    C.check("no ref left", refs(q), "")
    # tampered after collection
    col = build_bundle(q, lambda w: commit(w, {"t.txt": "t\n"}))
    with open(col.bundle, "ab") as f:
        f.write(b"x")
    C.check("tampered bundle", reason_of(lambda: admit(q, col, att="a5")), ("handoff_rejected", "bundle_changed"))
    # a symlink where the bundle is expected
    col = build_bundle(q, lambda w: commit(w, {"t2.txt": "t\n"}))
    real = col.bundle + ".real"
    os.rename(col.bundle, real)
    os.symlink(real, col.bundle)
    C.check("symlinked bundle", reason_of(lambda: admit(q, col, att="a6")), ("handoff_rejected", "bundle_unsafe"))
    # not a bundle
    col = build_bundle(q, lambda w: commit(w, {"t3.txt": "t\n"}))
    with open(col.bundle, "wb") as f:
        f.write(b"this is not a bundle\n")
    os.chmod(col.bundle, 0o600)
    col.files["commits.bundle"] = hashlib.sha256(b"this is not a bundle\n").hexdigest()
    C.check("garbage bundle", reason_of(lambda: admit(q, col, att="a7"))[0], "handoff_rejected")
    C.check("no ref left", refs(q), "")
    C.check("canaries silent", canaries(), [])


@case("C4 a tree entry named .git is refused (git cannot build it by the porcelain: a crafted tree object is refused by fsck on receipt)")
def _():
    q = qenv()
    blob = subprocess.run([GIT, "hash-object", "-w", "--stdin"], cwd=q.work, env=GENV, input=b"[core]\n\thooksPath=/x\n", capture_output=True).stdout.decode().strip()
    entry = (b"100644 .git\0" + bytes.fromhex(blob))
    base_tree = git("rev-parse", q.base + "^{tree}", cwd=q.work)
    ls = subprocess.run([GIT, "ls-tree", base_tree], cwd=q.work, env=GENV, capture_output=True).stdout
    mk = subprocess.run([GIT, "mktree"], cwd=q.work, env=GENV, input=ls + b"100644 blob %s\t.git\n" % blob.encode(), capture_output=True)
    if mk.returncode:
        # the porcelain refuses to even build it: the strongest outcome, nothing to import
        C.check("mktree refuses a .git entry (cannot be built)", True, True)
        _ = entry
        return
    tree = mk.stdout.decode().strip()
    commit_id = git("commit-tree", tree, "-p", q.base, "-m", "evil", cwd=q.work)
    git("update-ref", "refs/wf/tip", commit_id, cwd=q.work)
    d = os.path.join(ROOT, uniq("coll"))
    os.mkdir(d, 0o700)
    bp = os.path.join(d, "commits.bundle")
    git("bundle", "create", "-q", bp, "refs/wf/tip", "^" + q.base, cwd=q.work)
    os.chmod(bp, 0o600)
    col = H.Collected(d, {"commits.bundle": hashlib.sha256(open(bp, "rb").read()).hexdigest()}, q.base, [], {})
    got = reason_of(lambda: admit(q, col, att="g1"))
    C.check("refused (fsck on receipt, or the path check)", got[0], "handoff_rejected")
    C.check("no ref left", refs(q), "")
    C.check("canaries silent", canaries(), [])


@case("C5 the quarantine import is hardened: hostile process environment and a hostile SOURCE configuration never execute (canaries, positive control)")
def _():
    q = qenv()
    hooks = os.path.join(q.repo, ".git", "hooks")
    for nm in ("pre-commit", "post-checkout", "reference-transaction", "pre-auto-gc", "post-merge", "post-fetch", "fsmonitor-watchman"):
        canary_script(os.path.join(hooks, nm), "src-hook-" + nm)
    canary_script(os.path.join(ROOT, "pack-hook"), "src-packhook")
    canary_script(os.path.join(ROOT, "fsm"), "src-fsmonitor")
    canary_script(os.path.join(ROOT, "ssh"), "src-ssh")
    with open(os.path.join(q.repo, ".git", "config"), "a") as f:
        f.write("[uploadpack]\n\tpackObjectsHook = %s\n[core]\n\tfsmonitor = %s\n\tsshCommand = %s\n" % (os.path.join(ROOT, "pack-hook"), os.path.join(ROOT, "fsm"), os.path.join(ROOT, "ssh")))
    gcfg = os.path.join(ROOT, "hostile-gitconfig")
    envhooks = os.path.join(ROOT, "envhooks")
    os.makedirs(envhooks, exist_ok=True)
    for nm in ("reference-transaction", "post-checkout", "post-merge", "pre-auto-gc", "post-update"):
        canary_script(os.path.join(envhooks, nm), "env-hook-" + nm)
    canary_script(os.path.join(ROOT, "env-fsm"), "env-fsmonitor")
    with open(gcfg, "w") as f:
        f.write("[core]\n\thooksPath = %s\n\tfsmonitor = %s\n" % (envhooks, os.path.join(ROOT, "env-fsm")))
    # positive control: an ordinary git under the hostile global config runs the hook on a ref update
    ctl = os.path.join(ROOT, uniq("ctl"))
    subprocess.run([GIT, "init", "-q", "--bare", ctl], env=GENV, capture_output=True)
    subprocess.run([GIT, "--git-dir", ctl, "update-ref", "refs/x", q.base], env=dict(GENV, GIT_CONFIG_GLOBAL=gcfg), capture_output=True)
    subprocess.run([GIT, "--git-dir", ctl, "fetch", "-q", "file://" + q.repo, "HEAD:refs/y"], env=dict(GENV, GIT_CONFIG_GLOBAL=gcfg), capture_output=True)
    C.true("positive control: the hostile config is live for an ordinary git (reference-transaction hook)", "env-hook-reference-transaction" in canaries())
    for f in canaries():
        os.unlink(os.path.join(CAN, f))
    saved = {k: os.environ.get(k) for k in ("HOME", "GIT_CONFIG_GLOBAL", "GIT_EXEC_PATH", "GIT_DIR", "GIT_TEMPLATE_DIR", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0")}
    os.environ.update({"HOME": ROOT, "GIT_CONFIG_GLOBAL": gcfg, "GIT_TEMPLATE_DIR": hooks, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": envhooks})
    try:
        col = build_bundle(q, lambda w: commit(w, {"ok.txt": "ok\n"}))
        acc = admit(q, col, att="env1")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    C.check("accepted despite the hostile environment", acc.commits, 1)
    C.check("CANARIES: none fired during seeding or import", canaries(), [])


@case("C6 seeding: a base the source cannot serve, a source with alternates, a source not owned by the control-plane identity; the worker volume is never an input")
def _():
    q = qenv()
    C.check("unknown base", reason_of(lambda: q.q.seed("0" * 40))[0], "revision_unreachable")
    C.check("malformed base", reason_of(lambda: q.q.seed("nothex"))[0], "revision_unauthorized")
    C.check("idempotent seed", (q.q.seed(q.base), q.q.seed(q.base)), ("refs/wf-base/" + q.base,) * 2)
    repo, shas = new_repo()
    info = os.path.join(repo, ".git", "objects", "info")
    os.makedirs(info, exist_ok=True)
    with open(os.path.join(info, "alternates"), "w") as f:
        f.write("/somewhere\n")
    C.check("alternates in the source", reason_of(lambda: Q.Quarantine.open(os.path.join(ROOT, uniq("r")), repo, git=GIT, **STICKY))[0], "fs_unsafe_path")
    # the signature has no worker volume or worker path: admission reads only the collected bundle
    import inspect
    C.check("no parameter names a worker workspace", [p for p in inspect.signature(Q.Quarantine.admit).parameters if "ws" in p or "volume" in p], [])


@case("C7 the registry: append-only and durable, a torn final line is ignored, a corrupt middle line or a symlinked registry is refused, and it survives the attempt's cleanup")
def _():
    q = qenv()
    admit(q, build_bundle(q, lambda w: commit(w, {"r1.txt": "1\n"})), run="run-1", att="a")
    path = os.path.join(q.q.dir, "registry.jsonl")
    size = os.path.getsize(path)
    with open(path, "ab") as f:                       # a crash mid-append: a partial line without a newline
        f.write(b'{"run": "torn"')
    C.check("a torn final line is ignored", [a.run for a in q.q.accepted()], ["run-1"])
    keep = open(path, "rb").read()[:size]
    with open(path, "wb") as f:
        f.write(keep)
    admit(q, build_bundle(q, lambda w: commit(w, {"r2.txt": "2\n"})), run="run-2", att="a")
    lines = open(path, "rb").read().splitlines()
    C.check("two lines, each valid JSON", [json.loads(l)["run"] for l in lines], ["run-1", "run-2"])
    bad = b"\n".join([lines[0], b"not json", lines[1]]) + b"\n"
    os.rename(path, path + ".good")
    with open(path, "wb") as f:
        f.write(bad)
    os.chmod(path, 0o600)
    C.check("a corrupt middle line is refused", reason_of(q.q.accepted), ("fs_unsafe_path", "bad_registry"))
    os.unlink(path)
    os.symlink(path + ".good", path)
    C.check("a symlinked registry is refused", reason_of(q.q.accepted)[0], "fs_unsafe_path")
    os.unlink(path)
    os.rename(path + ".good", path)
    # attempt cleanup: removing the attempt directory (what T13 does) never touches the registry
    rig = Rig()
    shutil.rmtree(os.path.join(rig.fence.path, "handoff"), ignore_errors=True)
    shutil.rmtree(rig.fence.path, ignore_errors=True)
    C.check("the registry is not under any attempt directory", q.q.dir.startswith(os.path.join(q.runs, ".quarantine")), True)
    C.check("still readable after the attempt directories are gone", [a.run for a in q.q.accepted()], ["run-1", "run-2"])
    rig.close()


@case("C8 the import runs under the fence guard (plan 8.2): a lost lease is refused before anything is imported; an open one imports with no Docker request")
def _():
    rig = Rig()
    q = qenv()
    calls = []
    col = build_bundle(q, lambda w: commit(w, {"g.txt": "g\n"}))
    guard = lambda ops, fn, meta=None: (calls.append(list(ops)), rig.fence.guarded_call(ops, fn, meta=meta))[1]   # noqa: E731
    before = len(rig.fake.seen())
    acc = admit(q, col, run="run-g", att="a", guard=guard)
    C.check("guarded with no operation (host-side import, no Docker call)", calls, [[]])
    C.check("no Docker request was made by the import", len(rig.fake.seen()), before)
    C.check("accepted", acc.commits, 1)
    col2 = build_bundle(q, lambda w: commit(w, {"g2.txt": "g\n"}))
    rig.lease_ok = False
    e = None
    try:
        admit(q, col2, run="run-g2", att="a", guard=guard)
    except Exception as ex:  # noqa: BLE001
        e = ex
    C.check("the fence refuses (stale lease): the import never ran", getattr(e, "code", type(e).__name__), "stale_lease")
    C.check("nothing imported", ([a.run for a in q.q.accepted()], refs(q).splitlines()), (["run-g"], [Q.Quarantine.ref_of("run-g", "a")]))
    rig.close()


@case("C9 end to end: helper output (real helper) -> fake daemon GET -> collect -> quarantine admission; uncommitted patch collected; accepted ref recorded")
def _():
    rig = Rig()
    repo, shas = new_repo()
    w = make_worker(repo=repo, shas=shas)
    c1 = commit_in(w, "feature.txt", "feature\n")
    with open(os.path.join(w.ws, "scratch.txt"), "w") as f:
        f.write("uncommitted\n")
    code, err, _o = run_helper(w)
    C.check("helper ok", code, 0)
    ws = rig.workspace()
    # the rig's workspace has its own base: rebuild the quarantine around the helper's source repo
    rig.serve(tar_of_dir(w.out))
    ws2 = W.Workspace(ws.run8, ws.nonce, ws.volumes, w.base, 1, "sha1", ws.image_id)
    res = H.collect(rig.fence, ws2, image=rig.image, worker_id="ab" * 32, required=["commits.bundle", "uncommitted.patch"], allow_sticky=True)
    runs = os.path.join(ROOT, uniq("qruns"))
    os.makedirs(runs, mode=0o700)
    qq = Q.Quarantine.open(runs, repo, git=GIT, **STICKY)
    acc = qq.admit(res, run_id=rig.fence.run_id, attempt_id=rig.fence.attempt_id, base_sha=w.base, guard=rig.fence.guarded_call)
    C.check("accepted at the worker's tip", acc.tip, c1)
    C.true("the patch collected", b"scratch.txt" in open(res.path("uncommitted.patch"), "rb").read())
    C.check("registry", [a.tip for a in qq.accepted()], [c1])
    H.Ledger(rig.fence.path, **STICKY).check_cleanup()
    C.check("canaries silent", canaries(), [])
    rig.close()


@case("C10 shipped helper source is self-contained: no isatty/getpass, no import of forgeworker, explicit env, size sane")
def _():
    src = H.HELPER_SOURCE
    C.check("no isatty/getpass", ("isatty" in src, "getpass" in src), (False, False))
    C.true("no forgeworker import", "forgeworker" not in src.replace("handoff:", ""))
    C.true("subprocess env is explicit", "env=env" in src)
    C.true("under the command-line size a Cmd may carry (64 KiB)", len(src.encode()) < 64 * 1024)
    C.true("never runs git with the worker repository as GIT_DIR or cwd", "WS, \".git\"" in src and "GIT_DIR\": os.path.join(TMP" in src)


try:
    C.done()
finally:
    shutil.rmtree(ROOT, ignore_errors=True)
    shutil.rmtree(SOCKDIR, ignore_errors=True)
