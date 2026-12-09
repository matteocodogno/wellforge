#!/usr/bin/env python3
"""forgeworker workspace (WF-008 T10): plan §9.1 (names, ownership, worker profile, disk monitoring), §9.2 (provisioning from an
authorized commit), §14 "Source acquisition" and "Disk monitoring" rows; AC-6.1, AC-6.4, AC-6.6, AC-3.5, AC-3.6, AC-11.4.

* Source acquisition uses the REAL git of the host, against fixture repositories this suite builds, with the hardened environment of
  §9.2. Everything planted in the source (hooks, fsmonitor, filters, includeIf, packObjectsHook, ssh/pager/editor, alternates, a
  committed .gitattributes) and in the process environment (HOME gitconfig, GIT_CONFIG_GLOBAL, GIT_EXEC_PATH, GIT_TEMPLATE_DIR) is a
  CANARY script that writes a marker file; the markers must stay absent, and a positive control proves the plants are live.
* Provisioning and disk monitoring run against the T4 fake Docker daemon through a real `Fence` (no store needed): every mutation is a
  guarded call, containers are never started by the library except the chown step and the provisioning helper, and a driver thread
  stands in for "the container ran and exited N". The provisioning helper script (`helpers/provision.py`) is exercised on the host
  against fixture bundles (trusted content; the helper is our code), including its exit codes.
Verified against a REAL Docker daemon: nothing (T14). Real git: yes, on this platform.
Run: uv run --managed-python --python 3.13 python wellforge-plugin/scripts/tests/forgeworker-workspace.test.py
"""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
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
from forgeworker import images as IM  # noqa: E402
from forgeworker import tarpolicy as TP  # noqa: E402
from forgeworker import workspace as W  # noqa: E402
from forgeworker.clock import FakeClock  # noqa: E402
from forgeworker.errors import WorkerError  # noqa: E402

C = T.Checker("forgeworker-workspace")
_wd = threading.Timer(600, lambda: (print("WATCHDOG: suite hung"), os._exit(3)))
_wd.daemon = True
_wd.start()

ROOT = T.make_tmp()
SOCKDIR = os.path.realpath(tempfile.mkdtemp(prefix="fw", dir="/tmp"))
os.chmod(SOCKDIR, 0o700)
_n = [0]
GIT = next((p for p in ("/usr/bin/git", "/usr/local/bin/git", "/opt/homebrew/bin/git") if os.path.exists(p)), None)
if GIT is None:
    print("FAIL: no git found")
    sys.exit(1)
STICKY = {"allow_sticky": True}        # fixtures live under /tmp on Linux (sticky); production passes nothing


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


def rc(fn):
    e = err_of(fn)
    if e is None:
        return ("no error", None)
    return (getattr(e, "code", type(e).__name__), getattr(e, "detail", {}).get("reason") if hasattr(e, "detail") else str(e))


# ── fixture git repositories (trusted git, a plain environment of our own) ──────────────────────────────
GENV = {"PATH": "/usr/bin:/bin", "HOME": ROOT, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "GIT_TERMINAL_PROMPT": "0"}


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
        for name, data in (files or {"README": "hello"}).items():
            p = os.path.join(d, name)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            if isinstance(data, tuple):                       # ("symlink", target)
                if os.path.lexists(p):
                    os.unlink(p)
                os.symlink(data[1], p)
            else:
                with open(p, "w") as f:
                    f.write("%s\nrev %d\n" % (data, i))
        git("add", "-A", cwd=d)
        git("commit", "-q", "-m", "c%d" % i, cwd=d)
        shas.append(git("rev-parse", "HEAD", cwd=d))
    return d, shas


def acquire(repo, sha, **kw):
    kw.setdefault("git", GIT)
    for k, v in STICKY.items():
        kw.setdefault(k, v)
    scratch = os.path.join(ROOT, uniq("scratch"))
    os.mkdir(scratch, 0o700)
    return W.acquire_source(repo, sha, scratch, **kw)


def bundle_heads(path):
    return git("bundle", "list-heads", path)


# ═══ A. the hardened environment ═══════════════════════════════════════════════════════════════════════
@case("A1 the git environment is built from nothing: exactly the plan's variables, no inheritance")
def _():
    os.environ["GIT_DIR"] = "/planted"
    os.environ["GIT_EXEC_PATH"] = "/planted"
    try:
        env = W.hardened_env(GIT)
    finally:
        del os.environ["GIT_DIR"], os.environ["GIT_EXEC_PATH"]
    C.check("keys", sorted(env), ["GIT_ASKPASS", "GIT_ATTR_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_NO_REPLACE_OBJECTS",
                                  "GIT_OPTIONAL_LOCKS", "GIT_TERMINAL_PROMPT", "HOME", "LC_ALL", "PATH"])
    C.check("the plan's values", {k: env[k] for k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_TERMINAL_PROMPT", "GIT_ASKPASS", "HOME")},
            {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/false", "HOME": "/nonexistent"})
    C.check("PATH is the git's directory and the system's", env["PATH"], "%s:/usr/bin:/bin" % os.path.dirname(GIT) if os.path.dirname(GIT) not in ("/usr/bin", "/bin") else "/usr/bin:/bin")
    for flag in ("core.fsmonitor=false", "core.hooksPath=/dev/null", "protocol.file.allow=always", "transfer.fsckObjects=true"):
        C.true("-c %s" % flag, flag in W.GIT_CONFIG_FLAGS)


@case("A2 the git executable must be absolute and in a trusted (not group/other-writable) chain")
def _():
    C.check("relative", rc(lambda: W.git_executable("git"))[0], "fs_unsafe_path")
    C.check("missing", rc(lambda: W.git_executable("/nonexistent/git"))[0], "backend_unavailable")
    d = os.path.join(ROOT, uniq("wgit"))
    os.mkdir(d)
    os.chmod(d, 0o777)
    shutil.copy(GIT, os.path.join(d, "git"))
    C.check("a world-writable directory", rc(lambda: W.git_executable(os.path.join(d, "git"), **STICKY)), ("fs_unsafe_path", "mode"))
    C.check("a trusted one", W.git_executable(GIT, **STICKY), GIT)


# ═══ B. the common directory (never a worktree path) ═══════════════════════════════════════════════════
@case("B1 a linked worktree resolves to the common directory by reading files only")
def _():
    repo, shas = new_repo()
    wt = os.path.join(ROOT, uniq("wt"))
    git("worktree", "add", "-q", wt, "-b", "side", cwd=repo)
    common = os.path.realpath(os.path.join(repo, ".git"))
    C.check("from the main worktree", W.resolve_common_dir(repo, **STICKY), common)
    C.check("from the linked worktree", W.resolve_common_dir(wt, **STICKY), common)
    C.check("from the common dir itself", W.resolve_common_dir(common, **STICKY), common)
    C.check("not a repository", rc(lambda: W.resolve_common_dir(ROOT, **STICKY))[0], "fs_unsafe_path")
    # a hostile .git file: gitdir pointing at a directory that is no repository
    bad = os.path.join(ROOT, uniq("badwt"))
    os.mkdir(bad)
    with open(os.path.join(bad, ".git"), "w") as f:
        f.write("gitdir: %s\n" % ROOT)
    C.check("a .git file pointing at a non-repository", rc(lambda: W.resolve_common_dir(bad, **STICKY))[0], "fs_unsafe_path")


@case("B2 refused: alternates / http-alternates, a source not owned by the control-plane identity, a writable chain")
def _():
    repo, shas = new_repo()
    info = os.path.join(repo, ".git", "objects", "info")
    os.makedirs(info, exist_ok=True)
    for nm in ("alternates", "http-alternates"):
        p = os.path.join(info, nm)
        with open(p, "w") as f:
            f.write("/somewhere/else/objects\n")
        C.check("%s" % nm, rc(lambda: W.resolve_common_dir(repo, **STICKY)), ("fs_unsafe_path", "alternates"))
        os.unlink(p)
    C.check("clean again", os.path.basename(W.resolve_common_dir(repo, **STICKY)), ".git")
    C.check("not owned by the service identity (ancestors accepted explicitly: the leaf check itself refuses)",
            rc(lambda: W.resolve_common_dir(repo, service_uid=os.geteuid() + 1, owners={os.geteuid(), 0}, **STICKY)), ("fs_unsafe_path", "owner"))
    C.check("not owned by the service identity (default ancestors)", rc(lambda: W.resolve_common_dir(repo, service_uid=os.geteuid() + 1, **STICKY))[0], "fs_unsafe_path")
    os.chmod(os.path.join(repo, ".git"), 0o777)
    C.check("a group/other-writable common dir", rc(lambda: W.resolve_common_dir(repo, **STICKY)), ("fs_unsafe_path", "mode"))
    os.chmod(os.path.join(repo, ".git"), 0o755)
    os.chmod(os.path.join(repo, ".git", "objects"), 0o777)
    C.check("a writable objects dir", rc(lambda: W.resolve_common_dir(repo, **STICKY)), ("fs_unsafe_path", "mode"))
    os.chmod(os.path.join(repo, ".git", "objects"), 0o755)
    link = os.path.join(ROOT, uniq("lnk"))
    os.symlink(os.path.join(repo, ".git"), link)
    C.check("the resolved path is what is checked (a link to a good repo resolves to it)", W.resolve_common_dir(link, **STICKY), os.path.realpath(os.path.join(repo, ".git")))


# ═══ C. source acquisition with the real git ═══════════════════════════════════════════════════════════
@case("C1 the authorized commit only: bundle of exactly that commit (depth 1), tip == sha, dirty worktree and untracked files excluded")
def _():
    repo, shas = new_repo({"README": "hello", "src/a.txt": "a"}, commits=3)
    with open(os.path.join(repo, "README"), "w") as f:
        f.write("DIRTY UNCOMMITTED")
    with open(os.path.join(repo, ".env"), "w") as f:
        f.write("SECRET=1")                                   # untracked secret: never read, never scanned (no worktree reads)
    src = acquire(repo, shas[1])
    C.check("sha / depth / format", (src.sha, src.depth, src.object_format), (shas[1], 1, "sha1"))
    C.check("the bundle holds that commit as refs/wf/base", bundle_heads(src.bundle), "%s refs/wf/base" % shas[1])
    chk = os.path.join(ROOT, uniq("chk"))
    git("init", "-q", chk)
    with open(os.path.join(chk, ".git", "shallow"), "w") as f:
        f.write(shas[1] + "\n")
    git("fetch", "-q", src.bundle, "refs/wf/base:refs/heads/x", cwd=chk)
    C.check("exactly one commit in history (depth 1)", git("rev-list", "--count", "x", cwd=chk), "1")
    C.check("content is the committed content, not the dirty one", git("show", "x:README", cwd=chk), "hello\nrev 1")
    C.check("the scratch repository has no template hooks or info (init --template=<empty>)",
            [n for n in ("hooks", "info") if os.path.exists(os.path.join(src.scratch, "repo.git", n))], [])
    src.close()
    C.check("close removes the scratch", os.path.exists(src.scratch), False)


@case("C2 full history is a configurable option")
def _():
    repo, shas = new_repo(commits=3)
    src = acquire(repo, shas[2], depth=None)
    C.check("depth recorded", src.depth, None)
    chk = os.path.join(ROOT, uniq("chk"))
    git("init", "-q", chk)
    git("fetch", "-q", src.bundle, "refs/wf/base:refs/heads/x", cwd=chk)
    C.check("all three commits", git("rev-list", "--count", "x", cwd=chk), "3")
    src.close()


@case("C3 a worktree path is never used: the git calls run in the scratch, name only the common dir, and read no worktree")
def _():
    repo, shas = new_repo()
    wt = os.path.join(ROOT, uniq("wt"))
    git("worktree", "add", "-q", wt, "-b", "side2", cwd=repo)
    log = os.path.join(ROOT, uniq("gitlog"))
    wrapper = os.path.join(ROOT, uniq("gitwrap"))
    with open(wrapper, "w") as f:
        f.write('#!/bin/sh\nprintf "%%s\\t%%s\\n" "$PWD" "$*" >> %s\nexec %s "$@"\n' % (log, GIT))
    os.chmod(wrapper, 0o700)
    src = acquire(wt, shas[0], git=wrapper)
    calls = open(log).read()
    C.true("git was called", len(calls.splitlines()) >= 3)
    C.check("no call ran in or named the worktree", wt in calls or "worktrees" in calls, False)
    C.true("the fetch names file://<common dir>", "file://" + os.path.realpath(os.path.join(repo, ".git")) in calls)
    C.check("every call ran in the scratch", {l.split("\t")[0] for l in calls.splitlines()} <= {os.path.realpath(src.scratch)}, True)
    src.close()


@case("C4 a sha the source cannot serve is revision_unreachable; a malformed sha is refused before git runs")
def _():
    repo, shas = new_repo()
    C.check("unknown sha", rc(lambda: acquire(repo, "1" * 40)), ("revision_unreachable", "fetch_failed"))
    for bad in ("main", "HEAD", shas[0][:12], shas[0].upper(), shas[0] + "0", "--upload-pack=x", "", None, 5):
        C.check("sha %r" % (bad,), rc(lambda: acquire(repo, bad))[0], "revision_unauthorized")
    C.check("a depth that is neither 1.. nor None", rc(lambda: acquire(repo, shas[0], depth=0))[0], "revision_unauthorized")


@case("C5 CANARIES: planted hooks, fsmonitor, filters, includeIf, alternateRefsCommand, packObjectsHook, core.* and a hostile process environment never run")
def _():
    canaries = os.path.join(ROOT, uniq("canaries"))
    os.mkdir(canaries)

    def canary(name):
        p = os.path.join(ROOT, uniq("canary-%s" % name))
        with open(p, "w") as f:
            f.write("#!/bin/sh\necho ran > %s/%s\nexit 1\n" % (canaries, name))
        os.chmod(p, 0o755)
        return p

    repo, shas = new_repo({"README": "hello", ".gitattributes": "* filter=wfcanary\n*.bin diff=wfcanary\n"})
    gd = os.path.join(repo, ".git")
    inc = os.path.join(ROOT, uniq("included"))
    with open(inc, "w") as f:
        f.write("[core]\n\tfsmonitor = %s\n\thooksPath = %s\n" % (canary("include-fsmonitor"), os.path.join(ROOT, "nohooks")))
    cfg = """
[core]
\tfsmonitor = %(fsm)s
\thooksPath = %(hp)s
\tsshCommand = %(ssh)s
\tgitProxy = %(proxy)s
\tpager = %(pager)s
\teditor = %(editor)s
\talternateRefsCommand = %(alt)s
\tuntrackedCache = true
[uploadpack]
\tpackObjectsHook = %(pack)s
\tallowAnySHA1InWant = true
[filter "wfcanary"]
\tclean = %(clean)s
\tsmudge = %(smudge)s
\tprocess = %(process)s
\trequired = true
[diff "wfcanary"]
\ttextconv = %(textconv)s
\tcommand = %(diffcmd)s
[credential]
\thelper = %(cred)s
[include]
\tpath = %(inc)s
[includeIf "gitdir:%(gd)s/"]
\tpath = %(inc)s
[receive]
\tfsckObjects = false
[transfer]
\tfsckObjects = false
""" % {"fsm": canary("fsmonitor"), "hp": os.path.join(gd, "evilhooks"), "ssh": canary("ssh"), "proxy": canary("proxy"), "pager": canary("pager"),
       "editor": canary("editor"), "alt": canary("altrefs"), "pack": canary("packhook"), "clean": canary("clean"), "smudge": canary("smudge"),
       "process": canary("process"), "textconv": canary("textconv"), "diffcmd": canary("diffcmd"), "cred": canary("cred"), "inc": inc, "gd": gd}
    with open(os.path.join(gd, "config"), "a") as f:
        f.write(cfg)
    with open(os.path.join(gd, "config.worktree"), "w") as f:
        f.write("[core]\n\tfsmonitor = %s\n" % canary("config-worktree"))
    for d in ("hooks", "evilhooks"):
        os.makedirs(os.path.join(gd, d), exist_ok=True)
        for hook in ("pre-upload-pack", "post-upload-pack", "pre-receive", "post-receive", "update", "reference-transaction", "post-checkout", "post-merge",
                     "pre-auto-gc", "post-rewrite", "fsmonitor-watchman", "pre-commit", "applypatch-msg", "proc-receive", "push-to-checkout"):
            p = os.path.join(gd, d, hook)
            with open(p, "w") as f:
                f.write("#!/bin/sh\necho ran > %s/hook-%s\nexit 1\n" % (canaries, hook))
            os.chmod(p, 0o755)
    # the hostile process environment: a global gitconfig with hooks and fsmonitor, a fake exec path, a template dir, env overrides
    home = os.path.join(ROOT, uniq("home"))
    os.makedirs(home)
    hooks_global = os.path.join(ROOT, uniq("ghooks"))
    os.makedirs(hooks_global)
    for hook in ("reference-transaction", "post-checkout", "pre-auto-gc", "post-fetch", "pre-push"):
        p = os.path.join(hooks_global, hook)
        with open(p, "w") as f:
            f.write("#!/bin/sh\necho ran > %s/global-hook-%s\nexit 1\n" % (canaries, hook))
        os.chmod(p, 0o755)
    gcfg = os.path.join(home, ".gitconfig")
    with open(gcfg, "w") as f:
        f.write("[core]\n\thooksPath = %s\n\tfsmonitor = %s\n[init]\n\ttemplateDir = %s\n" % (hooks_global, canary("global-fsmonitor"), hooks_global))
    execdir = os.path.join(ROOT, uniq("execpath"))
    os.makedirs(execdir)
    for helper in ("git-upload-pack", "git-remote-file", "git-fetch-pack", "git-index-pack", "git-pack-objects", "git-unpack-objects", "git-bundle"):
        p = os.path.join(execdir, helper)
        with open(p, "w") as f:
            f.write("#!/bin/sh\necho ran > %s/execpath-%s\nexit 1\n" % (canaries, helper))
        os.chmod(p, 0o755)
    poison = {"HOME": home, "XDG_CONFIG_HOME": home, "GIT_CONFIG_GLOBAL": gcfg, "GIT_EXEC_PATH": execdir, "GIT_TEMPLATE_DIR": hooks_global,
              "GIT_PAGER": canary("env-pager"), "GIT_EDITOR": canary("env-editor"), "GIT_SSH_COMMAND": canary("env-ssh"), "GIT_SSH": canary("env-ssh2"),
              "GIT_ASKPASS": canary("env-askpass"), "GIT_PROXY_COMMAND": canary("env-proxy"), "GIT_EXTERNAL_DIFF": canary("env-extdiff"),
              "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.fsmonitor", "GIT_CONFIG_VALUE_0": canary("env-count-fsmonitor"),
              "GIT_CONFIG_KEY_1": "core.hooksPath", "GIT_CONFIG_VALUE_1": hooks_global, "GIT_CONFIG_PARAMETERS": "'core.fsmonitor'='%s'" % canary("env-params"),
              "GIT_DIR": os.path.join(ROOT, "nowhere"), "GIT_WORK_TREE": ROOT, "PATH": execdir + ":" + os.environ.get("PATH", "")}
    saved = {k: os.environ.get(k) for k in poison}
    os.environ.update(poison)
    try:
        # POSITIVE CONTROL: the plants are live - an UNHARDENED fetch from the same process environment fires at least the exec-path fake
        ctl = os.path.join(ROOT, uniq("ctl"))
        os.mkdir(ctl)
        env_ctl = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
        ctl_init = subprocess.run([GIT, "init", "-q", ctl], env=env_ctl, capture_output=True)
        if os.environ.get("WF_TRACE"):
            print("control init rc=%s stderr=%s" % (ctl_init.returncode, ctl_init.stderr.decode()[:400]))
        ctl_run = subprocess.run([GIT, "fetch", "--no-tags", "file://" + gd, shas[0]], cwd=ctl, env=env_ctl, capture_output=True)
        if os.environ.get("WF_TRACE"):
            print("control fetch rc=%s stderr=%s" % (ctl_run.returncode, ctl_run.stderr.decode()[:400]))
        fired_control = sorted(os.listdir(canaries))
        C.true("positive control: an unhardened git in this environment DOES run planted code (%s)" % fired_control, bool(fired_control))
        for fn in os.listdir(canaries):
            os.unlink(os.path.join(canaries, fn))
        src = acquire(repo, shas[0])
        C.check("acquire still produced the bundle", bundle_heads(src.bundle), "%s refs/wf/base" % shas[0])
        C.check("CANARIES SILENT: nothing planted ran", sorted(os.listdir(canaries)), [])
        src.close()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@case("C6 the tree scan: secret-file names refused (placeholders allowed), escaping symlinks, gitlinks and .git components")
def _():
    def ac(files, **kw):
        repo, shas = new_repo(files, commits=1)
        return rc(lambda: acquire(repo, shas[0], **kw))

    C.check("clean tree", ac({"README": "x", "src/main.py": "y", "docs/notes.md": "z", ".github/workflows/ci.yml": "a", ".gitignore": "b",
                              ".gitattributes": "* text=auto"}), ("no error", None))
    for name in (".env", "config/.env.production", ".env.local", "deploy/id_rsa", "id_ed25519", "certs/server.pem", "k/private.key", "a/.npmrc", ".netrc",
                 ".pypirc", ".git-credentials", "x/credentials.json", ".aws/credentials", "secrets.yaml", "x/store.p12", "x/app.jks", ".htpasswd",
                 "terraform.tfstate", "prod.tfvars"):
        C.check("secret name %s" % name, ac({name: "x"}), ("workspace_secret_file", "secret_name"))
    for name in (".env.example", ".env.sample", ".env.template", "config/.env.dist", "id_rsa.pub", "server.pem.example", "README.env"):
        C.check("placeholder/other %s allowed" % name, ac({name: "x"}), ("no error", None))
    for tgt in ("/etc/passwd", "../outside", "a/../../outside", "../../../x", "/"):
        C.check("symlink -> %s" % tgt, ac({"README": "x", "link": ("symlink", tgt)}), ("workspace_symlink_escape", "escape"))
    for tgt in ("README", "sub/inner", "./README", "sub/../README"):
        C.check("symlink -> %s stays inside" % tgt, ac({"README": "x", "sub/inner": "i", "link": ("symlink", tgt)}), ("no error", None))
    C.check("an escaping link in a subdirectory (sub/l -> ../../x)", ac({"sub/l": ("symlink", "../../x"), "README": "x"}), ("workspace_symlink_escape", "escape"))
    C.check("a link in a subdirectory that stays inside (sub/l -> ../README)", ac({"sub/l": ("symlink", "../README"), "README": "x"}), ("no error", None))
    # a gitlink and .git components
    repo, shas = new_repo({"README": "x"}, commits=1)
    git("update-index", "--add", "--cacheinfo", "160000,%s,vendor/sub" % shas[0], cwd=repo)
    git("commit", "-q", "-m", "gitlink", cwd=repo)
    C.check("gitlink", rc(lambda: acquire(repo, git("rev-parse", "HEAD", cwd=repo))), ("fs_unsafe_path", "gitlink"))
    repo, shas = new_repo({"README": "x"}, commits=1)
    git("update-index", "--add", "--cacheinfo", "100644,%s,.gitmodules" % git("hash-object", "-w", "--stdin", cwd=repo, inp=b"[submodule]"), cwd=repo)
    git("commit", "-q", "-m", "m", cwd=repo)
    C.check(".gitmodules is refused by the scan", rc(lambda: acquire(repo, git("rev-parse", "HEAD", cwd=repo))), ("fs_unsafe_path", "git_metadata"))
    # a tree that holds a `.git` entry cannot be committed by git's own porcelain; craft it with plumbing. git's fsck (transfer.fsckObjects)
    # refuses it at the fetch (revision_unreachable) before the scan sees it: either way no bundle exists.
    for name in (".git", ".GIT", "git~1", ".git ", ".git."):
        repo, shas = new_repo({"README": "x"}, commits=1)
        blob = git("hash-object", "-w", "--stdin", cwd=repo, inp=b"x")
        sub = git("mktree", cwd=repo, inp=("100644 blob %s\t%s\n" % (blob, name)).encode())
        top = git("mktree", cwd=repo, inp=("040000 tree %s\tsub\n" % sub).encode())
        sha = git("commit-tree", "-m", "m", top, cwd=repo)
        C.check("git metadata component %r never yields a bundle" % name, rc(lambda: acquire(repo, sha))[0] in ("fs_unsafe_path", "revision_unreachable"), True)
    for name in (".git", ".GIT", "git~1", ".git ", ".git.", ".git::$INDEX_ALLOCATION", ".g\u200cit", ".gitmodules", "GITMOD~1"):
        C.check("component alias %r recognised" % name, W._git_component(name), True)
    for name in (".github", ".gitignore", ".gitattributes", "git", "gitignore", ".gitkeep"):
        C.check("component %r is not git metadata" % name, W._git_component(name), False)


@case("C7 the scratch is private (0700) and a bundle is not exposed when the scan fails")
def _():
    repo, shas = new_repo({"README": "x"}, commits=1)
    src = acquire(repo, shas[0])
    C.check("scratch mode", T.mode(src.scratch), 0o700)
    src.close()
    repo, shas = new_repo({".env": "x"}, commits=1)
    scratch = os.path.join(ROOT, uniq("scratch"))
    os.mkdir(scratch, 0o700)
    e = err_of(lambda: W.acquire_source(repo, shas[0], scratch, git=GIT, **STICKY))
    C.check("refused", getattr(e, "code", None), "workspace_secret_file")
    C.check("nothing is left in the scratch root", os.listdir(scratch), [])
    open_root = os.path.join(ROOT, uniq("openroot"))
    os.mkdir(open_root, 0o755)
    repo, shas = new_repo({"README": "x"}, commits=1)
    C.check("a scratch root that is not owner-only is refused", rc(lambda: W.acquire_source(repo, shas[0], open_root, git=GIT, **STICKY)), ("fs_unsafe_path", "mode"))


@case("C8 sha-256 repositories are served with the matching object format (when this git supports them)")
def _():
    d = os.path.join(ROOT, uniq("r256"))
    os.mkdir(d, 0o700)
    p = subprocess.run([GIT, "init", "-q", "--object-format=sha256", d], env=GENV, capture_output=True)
    if p.returncode:
        print("# SKIPPED: this git has no sha256 object format. This is not a verification.")
        return
    with open(os.path.join(d, "a"), "w") as f:
        f.write("a")
    git("add", "-A", cwd=d)
    git("commit", "-q", "-m", "x", cwd=d)
    sha = git("rev-parse", "HEAD", cwd=d)
    C.check("64 hex", len(sha), 64)
    src = acquire(d, sha)
    C.check("object format", src.object_format, "sha256")
    src.close()


# ═══ D. the provisioning helper script (runs inside the helper container; exercised here on trusted fixtures) ═══
HELPER = os.path.join(T.SCRIPTS, "forgeworker", "helpers", "provision.py")


def run_helper(inp, ws, env=None):
    with open(HELPER) as f:
        src = f.read()
    p = subprocess.run([sys.executable, "-I", "-S", "-c", src, inp, ws, GIT], capture_output=True, env=env or {"PATH": "/usr/bin:/bin"}, timeout=120)
    return p.returncode, p.stderr.decode()


def stage(repo, sha, depth=1, sha_text=None, fmt="sha1", bundle=True):
    """The /in contents the controller uploads, built from a real acquisition."""
    src = acquire(repo, sha, depth=depth)
    inp = os.path.join(ROOT, uniq("in"))
    os.mkdir(inp, 0o700)
    if bundle:
        shutil.copy(src.bundle, os.path.join(inp, "base.bundle"))
    with open(os.path.join(inp, "base.sha"), "w") as f:
        f.write((sha_text or sha) + "\n")
    with open(os.path.join(inp, "declared.txt"), "w") as f:
        f.write("object_format=%s\ndepth=%s\n" % (fmt, "full" if depth is None else depth))
    ws = os.path.join(ROOT, uniq("ws"))
    os.mkdir(ws, 0o700)
    src.close()
    return inp, ws


@case("D1 the helper builds the workspace: repo at the authorized tip on wf/run, hooks and fsmonitor off, tree checked out, shallow when depth 1")
def _():
    repo, shas = new_repo({"README": "hello", "src/a.txt": "a"}, commits=3)
    inp, ws = stage(repo, shas[1])
    code, err = run_helper(inp, ws)
    C.check("exit 0 (%s)" % err[:200], code, 0)
    C.check("tip == sha", git("rev-parse", "refs/heads/wf/run", cwd=ws), shas[1])
    C.check("HEAD is wf/run", git("symbolic-ref", "HEAD", cwd=ws), "refs/heads/wf/run")
    C.check("working tree is the commit's", open(os.path.join(ws, "src", "a.txt")).read(), "a\nrev 1\n")
    C.check("hooksPath and fsmonitor are pinned in the repo config", (git("config", "core.hooksPath", cwd=ws), git("config", "core.fsmonitor", cwd=ws)), ("/dev/null", "false"))
    C.check("depth 1: one commit", git("rev-list", "--count", "HEAD", cwd=ws), "1")
    C.check("no hooks installed (empty template)", os.listdir(os.path.join(ws, ".git", "hooks")) if os.path.isdir(os.path.join(ws, ".git", "hooks")) else [], [])
    C.check("status is clean", git("status", "--porcelain", cwd=ws), "")


@case("D2 the helper refuses: a non-empty workspace (66), missing input (65), a corrupted bundle (68), a wrong tip (70), bad sha text (65)")
def _():
    repo, shas = new_repo(commits=2)
    inp, ws = stage(repo, shas[1])
    open(os.path.join(ws, "squatter"), "w").close()
    C.check("non-empty workspace", run_helper(inp, ws)[0], 66)
    inp, ws = stage(repo, shas[1], bundle=False)
    C.check("no bundle", run_helper(inp, ws)[0], 65)
    inp, ws = stage(repo, shas[1])
    with open(os.path.join(inp, "base.bundle"), "r+b") as f:
        f.seek(40)
        f.write(b"\xff" * 64)
    C.check("a corrupted bundle", run_helper(inp, ws)[0] in (68, 69), True)
    inp, ws = stage(repo, shas[1], depth=None, sha_text=shas[0])
    C.check("base.sha names another commit than the bundle's tip", run_helper(inp, ws)[0], 70)
    inp, ws = stage(repo, shas[1], sha_text=shas[0])
    C.check("a lying base.sha with a shallow marker fails the fetch", run_helper(inp, ws)[0] in (69, 70), True)
    inp, ws = stage(repo, shas[1], sha_text="not-a-sha")
    C.check("bad sha text", run_helper(inp, ws)[0], 65)
    inp, ws = stage(repo, shas[1])
    os.symlink("/etc/passwd", os.path.join(inp, "extra"))
    os.unlink(os.path.join(inp, "base.bundle"))
    os.symlink("/etc/passwd", os.path.join(inp, "base.bundle"))
    C.check("a symlink for the bundle", run_helper(inp, ws)[0], 65)


@case("D3 helper canaries: a hostile environment and a committed .gitattributes filter never run in the helper")
def _():
    canaries = os.path.join(ROOT, uniq("hc"))
    os.mkdir(canaries)
    home = os.path.join(ROOT, uniq("hhome"))
    os.mkdir(home)
    script = os.path.join(ROOT, uniq("hcanary"))
    with open(script, "w") as f:
        f.write("#!/bin/sh\necho ran > %s/ran\nexit 1\n" % canaries)
    os.chmod(script, 0o755)
    with open(os.path.join(home, ".gitconfig"), "w") as f:
        f.write("[core]\n\thooksPath = %s\n\tfsmonitor = %s\n[filter \"c\"]\n\tsmudge = %s\n\tclean = %s\n" % (canaries, script, script, script))
    repo, shas = new_repo({"README": "x", ".gitattributes": "* filter=c\n"}, commits=1)
    inp, ws = stage(repo, shas[0])
    code, err = run_helper(inp, ws, env={"PATH": "/usr/bin:/bin", "HOME": home, "GIT_CONFIG_GLOBAL": os.path.join(home, ".gitconfig"), "XDG_CONFIG_HOME": home})
    C.check("exit 0 (%s)" % err[:200], code, 0)
    C.check("CANARIES SILENT", os.listdir(canaries), [])


@case("D4 the helper source is stdlib-only, never reads the environment for git behaviour, and contains no tty probing")
def _():
    src = open(HELPER).read()
    C.check("no isatty/getpass", ("isatty" in src, "getpass" in src), (False, False))
    C.check("subprocess env is explicit", "env=ENV" in src or "env=GIT_ENV" in src, True)
    C.check("size sane (passed in Cmd)", len(src.encode()) < 32 * 1024, True)


# ═══ E. provisioning against the fake daemon through a real fence ══════════════════════════════════════════
class Rig:
    """A fake daemon, an attempt fence (controller) with a fenced client, a verified-image stand-in, and the exit driver."""

    def __init__(self, exits=None, seal=False, image_volumes=()):
        self.fake = FD.FakeDocker(os.path.join(SOCKDIR, uniq("s")))
        self.fake.start()
        self.image_id = self.fake.add_image()
        self.image = IM.VerifiedImage(image_id=self.image_id, user="10001:10001", volumes=tuple(image_volumes), provenance={})
        self.runs = os.path.join(ROOT, uniq("runs"))
        os.makedirs(self.runs, mode=0o700)
        self.clock = FakeClock()
        self.fence = F.Fence(self.runs, "run-wf10", "att-1", clock=self.clock, roles=F.ProcessRoles(), sleeper=lambda s: self.clock.advance(1.0),
                             allow_sticky=True, lease_reader=lambda: F.LeaseStatus(True, 10 ** 6), binding_reader=lambda: "D1", node_digest="D1",
                             daemon_epoch=lambda: "e1", continuity=lambda: None, seal_recorder=lambda *a: None)
        self.fence.become_controller()
        self.fence.client = T.docker_client(self.fake.path, clock=self.clock, timeouts=self.fence.timeouts, **self.fence.hooks())
        self.fence.client.negotiate()
        self.exits = exits or (lambda cfg: 0)       # exit code by container config
        self.stop = threading.Event()
        self.driver = threading.Thread(target=self._drive, daemon=True)
        self.driver.start()
        self.started = []

    def _drive(self):
        while not self.stop.is_set():
            with self.fake.cond:
                for c in list(self.fake.containers.values()):
                    if c["State"]["Running"]:
                        self.started.append(c["Id"])
                        self.fake._exit(c, self.exits(c["Config"]))
                        self.fake.cond.notify_all()
            time.sleep(0.005)

    def mutating(self):
        return [r for r in self.fake.seen() if r["method"] in ("POST", "PUT", "DELETE") and "/wait" not in r["path"] and "/_ping" not in r["path"]]

    def close(self):
        self.stop.set()
        self.driver.join(2)
        self.fence.close()
        self.fake.stop()

    def source(self, **kw):
        repo, shas = new_repo({"README": "hello"}, commits=2)
        return acquire(repo, shas[1], **kw)


def cmd_kind(cfg):
    cmd = cfg.get("Cmd") or []
    return "chown" if cmd[:2] == ["/bin/sh", "-c"] else "prov"


@case("E1 provision: three volumes, the chown step, the helper with the archive PUT, in this order, all through the fence; resources removed or kept as planned")
def _():
    rig = Rig()
    src = rig.source()
    ws = W.provision(rig.fence, src, image=rig.image, tmpdir=ROOT)
    reqs = [(r["method"], re.sub(r"[0-9a-f]{64}", "<id>", r["path"].split("?")[0]), r["path"].split("?", 1)[1] if "?" in r["path"] else "") for r in rig.mutating()]
    ops = [(m, p) for m, p, q in reqs]
    C.check("order", ops, [("POST", "/volumes/create")] * 3 + [("POST", "/containers/create"), ("POST", "/containers/<id>/start"),
                                                                 ("DELETE", "/containers/<id>"), ("POST", "/containers/create"),
                                                                 ("PUT", "/containers/<id>/archive"), ("POST", "/containers/<id>/start"),
                                                                 ("DELETE", "/containers/<id>")])
    C.check("every mutating request is journaled may_execute before its outcome",
            sum(1 for e in rig.fence.read_journal() if e.get("ev") == "may_execute"), len(reqs))
    names = sorted(rig.fake.volumes)
    C.check("volume names wf-ws|in|out-<run8>-<nonce32>", [bool(re.fullmatch(r"wf-(ws|in|out)-[0-9a-f]{8}-[0-9a-f]{32}", n)) for n in names], [True] * 3)
    C.check("all three share one run8 and one nonce", len({n.split("-", 2)[2] for n in names}), 1)
    C.check("the workspace is opaque, library-issued, names the volumes", sorted(v["name"] for v in ws.volumes.values()), names)
    C.check("sha / depth recorded", (ws.sha, ws.depth), (src.sha, 1))
    for v in rig.fake.volumes.values():
        C.check("volume labels carry run/attempt/nonce", sorted(v["Labels"]), ["wf.attempt", "wf.kind", "wf.nonce", "wf.run"])
    C.check("no containers remain (chown and helper removed by id)", rig.fake.containers, {})
    files = rig.fake.volumes[ws.volumes["in"]["name"]]["_files"]
    C.check("/in holds the uploaded tar: base.bundle, base.sha, declared.txt", sorted(files), ["base.bundle", "base.sha", "declared.txt"])
    C.check("base.sha is the authorized sha", files["base.sha"]["data"], (src.sha + "\n").encode())
    C.check("the bundle is the acquired bundle", hashlib.sha256(files["base.bundle"]["data"]).hexdigest(), hashlib.sha256(open(src.bundle, "rb").read()).hexdigest())
    C.check("no HEAD-less PUT: HEAD of the exact /in came first", [r["method"] for r in rig.fake.seen() if "archive" in r["path"]], ["HEAD", "PUT"])
    src.close()
    rig.close()


@case("E2 profile of every container: non-root, no caps, no-new-privileges, read-only root, no network, no log, no ports/host mounts/common dir; chown step exceptions only")
def _():
    configs = []
    rig = Rig(exits=lambda cfg: (configs.append(json.loads(json.dumps(cfg))) or 0))
    src = rig.source()
    ws = W.provision(rig.fence, src, image=rig.image, tmpdir=ROOT)
    C.check("two containers were created and run", len(configs), 2)
    chown, prov = (configs[0], configs[1]) if cmd_kind(configs[0]) == "chown" else (configs[1], configs[0])
    for nm, cfg in (("chown", chown), ("prov", prov)):
        hc = cfg["HostConfig"]
        C.check("%s: image is the verified Id" % nm, cfg["Image"], rig.image_id)
        C.check("%s: CapDrop ALL, no-new-privileges, read-only root" % nm, (hc["CapDrop"], "no-new-privileges" in " ".join(hc["SecurityOpt"]), hc["ReadonlyRootfs"]),
                (["ALL"], True, True))
        C.check("%s: no network, log driver none, restart no, init" % nm, (hc["NetworkMode"], hc["LogConfig"]["Type"], hc["RestartPolicy"]["Name"], hc["Init"]),
                ("none", "none", "no", True))
        C.check("%s: no privileged/devices/host namespaces/ports" % nm, (hc.get("Privileged", False), hc.get("Devices"), hc.get("PidMode"), hc.get("IpcMode"), hc.get("UTSMode"),
                                                                       hc.get("PortBindings") or {}), (False, None, None, None, None, {}))
        C.check("%s: limits" % nm, (hc["PidsLimit"], hc["Memory"], hc["MemorySwap"], hc["NanoCpus"]), (512, 4 << 30, 4 << 30, 2 * 10 ** 9))
        C.check("%s: tmpfs /tmp 256 MiB 0700 uid/gid 10001" % nm, hc["Tmpfs"]["/tmp"], "rw,noexec,nosuid,size=256m,mode=0700,uid=10001,gid=10001")
        C.true("%s: every bind is volume:path (no host path, no common dir)" % nm, all(re.fullmatch(r"wf-(ws|in|out)-[0-9a-f]{8}-[0-9a-f]{32}:/(ws|in|out)(:ro)?", b) for b in hc["Binds"]))
        C.true("%s: labels run/attempt/nonce" % nm, {"wf.run", "wf.attempt", "wf.nonce"} <= set(cfg["Labels"]))
    C.check("chown: root, CapAdd CHOWN only", (chown["User"], chown["HostConfig"]["CapAdd"]), ("0:0", ["CHOWN"]))
    sh = chown["Cmd"][2]
    C.check("chown step: chmod 0700 first, then chown 10001:10001 (order fixed)", (sh.index("chmod 0700") < sh.index("chown 10001:10001"), "&&" in sh), (True, True))
    C.check("helper: 10001:10001, no CapAdd", (prov["User"], prov["HostConfig"].get("CapAdd")), ("10001:10001", None))
    C.check("helper binds: in and ws read-write only (no out)", sorted(b.split(":", 1)[1] for b in prov["HostConfig"]["Binds"]), ["/in", "/ws"])
    C.check("helper command is the shipped helper script run isolated", prov["Cmd"][:4], ["/usr/local/bin/python3", "-I", "-S", "-c"])
    C.check("helper source is exactly helpers/provision.py", prov["Cmd"][4].encode(), open(HELPER, "rb").read())
    C.check("the chown step names all three volumes", sorted(b.split(":", 1)[1] for b in chown["HostConfig"]["Binds"]), ["/in", "/out", "/ws"])
    src.close()
    rig.close()


@case("E3 image Config.Volumes are shadowed by tmpfs (plan 9.1), unknown ones are not added")
def _():
    configs = []
    rig = Rig(exits=lambda cfg: (configs.append(json.loads(json.dumps(cfg))) or 0), image_volumes=("/data", "/var/lib/x"))
    src = rig.source()
    W.provision(rig.fence, src, image=rig.image, tmpdir=ROOT)
    for cfg in configs:
        tm = cfg["HostConfig"]["Tmpfs"]
        C.check("tmpfs paths", sorted(tm), ["/data", "/tmp", "/var/lib/x"])
    src.close()
    rig.close()


@case("E4 a partial PUT discards the volumes and reprovisions with FRESH names; the second attempt wins")
def _():
    rig = Rig()
    src = rig.source()
    rig.fake.script("PUT", r"/containers/.*/archive", FD.status(500, {"message": 'invalid entry name "x"'}), times=1)
    events = []
    ws = W.provision(rig.fence, src, image=rig.image, tmpdir=ROOT, track=lambda *a: events.append(a))
    vols = [e for e in events if e[1] == "volume" and e[0] == "created"]
    C.check("six volumes were created in total (two sets)", len(vols), 6)
    C.check("the first set is gone, the survivors are the second set's", sorted(rig.fake.volumes), sorted(v["name"] for v in ws.volumes.values()))
    C.check("fresh names (different nonce)", len({e[2].split("-", 2)[2] for e in vols}), 2)
    C.check("no containers left", rig.fake.containers, {})
    C.check("removed events for the discarded set", sum(1 for e in events if e[0] == "removed" and e[1] == "volume"), 3)
    src.close()
    rig.close()


@case("E4b a caller-supplied nonce is used for the first attempt only: a partial PUT reprovisions under a fresh one")
def _():
    rig = Rig()
    src = rig.source()
    rig.fake.script("PUT", r"/containers/.*/archive", FD.status(500, {"message": "bad"}), times=1)
    given = "b" * 32
    ws = W.provision(rig.fence, src, image=rig.image, nonce=given, tmpdir=ROOT)
    C.check("the surviving workspace has a fresh nonce", (ws.nonce != given, given in " ".join(rig.fake.volumes)), (True, False))
    src.close()
    rig.close()


@case("E5 two partial PUTs: everything is discarded, archive_rejected(partial) is raised, nothing is left on the daemon")
def _():
    rig = Rig()
    src = rig.source()
    rig.fake.script("PUT", r"/containers/.*/archive", FD.status(500, {"message": "bad"}), times=2)
    e = err_of(lambda: W.provision(rig.fence, src, image=rig.image, tmpdir=ROOT))
    C.check("code", (getattr(e, "code", None), getattr(e, "detail", {}).get("reason")), ("archive_rejected", "put_failed"))
    C.check("nothing left", (rig.fake.volumes, rig.fake.containers), ({}, {}))
    src.close()
    rig.close()


@case("E6 helper exit codes map to errors; a failed provisioning leaves no volume or container behind")
def _():
    for code, want in ((66, ("ownership_mismatch", "workspace_not_empty")), (68, ("revision_unreachable", "bundle_verify")), (69, ("revision_unreachable", "fetch")),
                       (70, ("revision_unreachable", "tip_mismatch")), (65, ("backend_unavailable", "helper_failed")), (137, ("backend_unavailable", "helper_failed"))):
        rig = Rig(exits=lambda cfg, code=code: 0 if cmd_kind(cfg) == "chown" else code)
        src = rig.source()
        C.check("exit %d" % code, rc(lambda: W.provision(rig.fence, src, image=rig.image, tmpdir=ROOT)), want)
        C.check("   nothing left", (rig.fake.volumes, rig.fake.containers), ({}, {}))
        src.close()
        rig.close()
    rig = Rig(exits=lambda cfg: 1 if cmd_kind(cfg) == "chown" else 0)
    src = rig.source()
    C.check("a failing chown step", rc(lambda: W.provision(rig.fence, src, image=rig.image, tmpdir=ROOT)), ("backend_unavailable", "chown_failed"))
    C.check("   nothing left", (rig.fake.volumes, rig.fake.containers), ({}, {}))
    C.check("   the helper was never created", [r for r in rig.fake.seen("POST", r"/containers/create")].__len__(), 1)
    src.close()
    rig.close()


@case("E7 a squatted volume name (foreign labels) is ownership_mismatch before any container exists")
def _():
    rig = Rig()
    src = rig.source()
    nonce = "a" * 32
    run8 = W.run8_of("run-wf10")
    squat = T.docker_client(rig.fake.path, allow_unfenced=True)
    squat.negotiate()
    squat.volume_create({"Name": "wf-ws-%s-%s" % (run8, nonce), "Labels": {"wf.nonce": "someoneelse"}})
    C.check("refused", rc(lambda: W.provision(rig.fence, src, image=rig.image, nonce=nonce, tmpdir=ROOT, attempts=1))[0], "ownership_mismatch")
    C.check("no container was created", rig.fake.seen("POST", r"/containers/create"), [])
    C.check("the foreign volume is untouched; ours were removed", sorted(rig.fake.volumes), ["wf-ws-%s-%s" % (run8, nonce)])
    src.close()
    rig.close()


@case("E7b a volume of ANOTHER ATTEMPT of the same run (same run label, forced nonce) is ownership_mismatch too, and is never removed (T14: a real daemon answers a duplicate create 201 with the existing volume)")
def _():
    rig = Rig()
    src = rig.source()
    nonce = "b" * 32
    run8 = W.run8_of("run-wf10")
    squat = T.docker_client(rig.fake.path, allow_unfenced=True)
    squat.negotiate()
    for kind in ("ws", "in", "out"):
        squat.volume_create({"Name": "wf-%s-%s-%s" % (kind, run8, nonce), "Labels": {"wf.run": "run-wf10", "wf.nonce": nonce, "wf.attempt": "attempt-of-somebody-else", "wf.kind": kind}})
    got = rc(lambda: W.provision(rig.fence, src, image=rig.image, nonce=nonce, tmpdir=ROOT, attempts=1))
    C.check("refused as ownership_mismatch although run and nonce labels match", got[0], "ownership_mismatch")
    C.check("no container was created", rig.fake.seen("POST", r"/containers/create"), [])
    C.check("the other attempt's three volumes are still there (a foreign object is never removed)", sorted(rig.fake.volumes),
            sorted("wf-%s-%s-%s" % (k, run8, nonce) for k in ("ws", "in", "out")))
    src.close()
    rig.close()


@case("E8 a sealed attempt refuses before any mutating request (the fence, not a courtesy)")
def _():
    rig = Rig()
    src = rig.source()
    fd = os.open(os.path.join(rig.fence.path, "seal"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, json.dumps({"seal_id": "forced"}).encode())
    os.close(fd)
    C.check("refused", rc(lambda: W.provision(rig.fence, src, image=rig.image, tmpdir=ROOT))[0], "attempt_sealed")
    C.check("zero mutating requests", rig.mutating(), [])
    src.close()
    rig.close()


@case("E9 a bad nonce or image is refused before any request")
def _():
    rig = Rig()
    src = rig.source()
    for bad in ("short", "G" * 32, "a" * 31, "a" * 33, None):
        if bad is None:
            continue
        C.check("nonce %r" % bad, rc(lambda: W.provision(rig.fence, src, image=rig.image, nonce=bad, tmpdir=ROOT))[0], "ownership_mismatch")
    C.check("an image that is not a sha256 id", rc(lambda: W.provision(rig.fence, src, image=IM.VerifiedImage("nginx:latest", "10001:10001", (), {}), tmpdir=ROOT))[0], "image_unverified")
    C.check("zero mutating requests", rig.mutating(), [])
    src.close()
    rig.close()


@case("E10 the provisioning tar over the cap is archive_rejected BEFORE the PUT, and the volumes are discarded")
def _():
    rig = Rig()
    src = rig.source()
    C.check("refused", rc(lambda: W.provision(rig.fence, src, image=rig.image, tmpdir=ROOT, max_tar=100, attempts=1))[0], "archive_rejected")
    C.check("no PUT was sent", rig.fake.seen("PUT"), [])
    C.check("nothing left", (rig.fake.volumes, rig.fake.containers), ({}, {}))
    src.close()
    rig.close()


# ═══ F. disk monitoring (AC-11.4) ══════════════════════════════════════════════════════════════════════
def put_file(fake, vol, size, name="blob"):
    fake.volumes[vol]["_files"][name] = {"type": "file", "mode": 0o644, "data": b"x" * size}


@case("F1 usage above the threshold cancels once with disk_quota_exceeded; at or below it nothing happens")
def _():
    f = FD.FakeDocker(os.path.join(SOCKDIR, uniq("s")))
    f.start()
    c = T.docker_client(f.path, before_send=lambda i: None)
    c.negotiate()
    for v in ("wf-ws-a", "wf-in-a", "wf-out-a", "wf-ws-other"):
        c.volume_create({"Name": v})
    put_file(f, "wf-ws-other", 10 ** 6)                      # another run's volume is none of our business
    cancels, reports = [], []
    m = W.DiskMonitor(c, ["wf-ws-a", "wf-in-a", "wf-out-a"], threshold=1000, cancel=lambda e: cancels.append(e), on_report=reports.append)
    put_file(f, "wf-ws-a", 600)
    r = m.poll_once()
    C.check("under: ok, no cancel", (r.state, r.total, cancels), ("ok", 600, []))
    put_file(f, "wf-out-a", 400)
    r = m.poll_once()
    C.check("exactly at the threshold: not exceeded", (r.state, r.total, cancels), ("ok", 1000, []))
    put_file(f, "wf-in-a", 1)
    r = m.poll_once()
    C.check("above: exceeded", (r.state, r.total), ("exceeded", 1001))
    C.check("cancel called once with disk_quota_exceeded", [(e.code, e.detail.get("total"), e.detail.get("threshold")) for e in cancels], [("disk_quota_exceeded", 1001, 1000)])
    m.poll_once()
    C.check("a second over-threshold poll does not cancel again", len(cancels), 1)
    C.check("every poll was reported", [x.state for x in reports], ["ok", "ok", "exceeded", "exceeded"])
    C.check("only df is read (no mutation)", [r["method"] for r in f.seen() if "system/df" in r["path"]].count("GET") >= 4 and not f.executed("POST", r"/system"), True)
    f.stop()


@case("F2 unavailable usage (Size -1, failed df, a volume missing from the answer) is REPORTED and never claimed as ok or exceeded")
def _():
    f = FD.FakeDocker(os.path.join(SOCKDIR, uniq("s")))
    f.start()
    c = T.docker_client(f.path, before_send=lambda i: None)
    c.negotiate()
    c.volume_create({"Name": "wf-ws-a"})
    cancels = []
    m = W.DiskMonitor(c, ["wf-ws-a"], threshold=10, cancel=lambda e: cancels.append(e))
    f.script("GET", r"/system/df", FD.status(200, {"Volumes": [{"Name": "wf-ws-a", "UsageData": {"Size": -1, "RefCount": 0}}]}), times=1)
    r = m.poll_once()
    C.check("Size -1", (r.state, r.reason, cancels), ("unavailable", "size_unknown", []))
    f.script("GET", r"/system/df", FD.status(500, {"message": "df failed"}), times=1)
    r = m.poll_once()
    C.check("df failed", (r.state, r.reason, cancels), ("unavailable", "df_failed", []))
    f.script("GET", r"/system/df", FD.status(200, {"Volumes": None}), times=1)
    r = m.poll_once()
    C.check("Volumes null", (r.state, r.reason), ("unavailable", "no_usage"))
    f.script("GET", r"/system/df", FD.status(200, {"Volumes": []}), times=1)
    r = m.poll_once()
    C.check("our volume missing from the answer", (r.state, r.reason), ("unavailable", "volume_missing"))
    C.check("consecutive unavailable polls are counted", m.unavailable_streak, 4)
    put_file(f, "wf-ws-a", 5)
    r = m.poll_once()
    C.check("a good poll resets the streak", (r.state, m.unavailable_streak), ("ok", 0))
    f.stop()


@case("F3 the monitor loop polls on its interval and stops; a cancel callback that raises does not kill the monitor")
def _():
    f = FD.FakeDocker(os.path.join(SOCKDIR, uniq("s")))
    f.start()
    c = T.docker_client(f.path, before_send=lambda i: None)
    c.negotiate()
    c.volume_create({"Name": "wf-ws-a"})
    put_file(f, "wf-ws-a", 50)
    hits = []

    def cancel(e):
        hits.append(e)
        raise RuntimeError("cancel failed")
    m = W.DiskMonitor(c, ["wf-ws-a"], threshold=10, interval=0.01, cancel=cancel)
    m.start()
    deadline = time.time() + 10
    while len(hits) < 1 and time.time() < deadline:
        time.sleep(0.01)
    m.stop()
    C.check("cancelled", len(hits), 1)
    C.check("the loop survived the failing cancel and reports it", m.last.state, "exceeded")
    C.check("cancel failure is recorded, not swallowed silently", m.cancel_error is not None, True)
    n = len([r for r in f.seen() if "system/df" in r["path"]])
    time.sleep(0.1)
    C.check("stopped: no further polls", len([r for r in f.seen() if "system/df" in r["path"]]), n)
    f.stop()


@case("F4 defaults and bounds: 30 s interval, 20 GiB per run; non-positive values and no volumes are refused")
def _():
    C.check("defaults", (W.DISK_INTERVAL_S, W.DISK_THRESHOLD_BYTES), (30, 20 * 1024 ** 3))
    f = FD.FakeDocker(os.path.join(SOCKDIR, uniq("s")))
    f.start()
    c = T.docker_client(f.path, before_send=lambda i: None)
    c.negotiate()
    for kw in ({"threshold": 0}, {"threshold": -1}, {"interval": 0}, {"interval": -5}, {"threshold": True}):
        try:
            W.DiskMonitor(c, ["wf-ws-a"], cancel=lambda e: None, **kw)
            C.check("refused %r" % kw, "no error", "ValueError")
        except ValueError:
            C.check("refused %r" % kw, True, True)
    try:
        W.DiskMonitor(c, [], cancel=lambda e: None)
        C.check("no volumes", "no error", "ValueError")
    except ValueError:
        C.check("no volumes", True, True)
    f.stop()


shutil.rmtree(ROOT, ignore_errors=True)
shutil.rmtree(SOCKDIR, ignore_errors=True)
C.done()
