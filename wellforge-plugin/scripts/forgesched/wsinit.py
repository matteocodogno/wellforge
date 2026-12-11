"""Workspace init for a host attempt (WF-009 T7; plan.md §7, §17 R11). Standalone: Python 3.9+ standard library, `-I -S` compatible.

    python3 -I -S wsinit.py --repo <abs repo.git> --sha <40hex> [--depth N] -- <abs argv0> [args...]

Runs as argv[0] of the attempt, in the workspace cwd (already checked out from `--sha` by WF-008A). It:

1. refuses a cwd that already has a `.git` (anything at that name);
2. `git init -q --template=` in cwd, with an environment built from nothing (`GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`,
   `HOME=<empty private tmp>`, `GIT_TERMINAL_PROMPT=0`, no inherited `GIT_*`) and the `-c` pins of `forgeworker.workspace.GIT_CONFIG_FLAGS`
   (copied here: this script imports nothing of ours; the test suite pins the copy);
3. `symbolic-ref HEAD refs/heads/wf/run`, fetches `--sha` (with `--depth` when given) from `file://<repo>` and `update-ref HEAD <sha>`
   (so the branch `refs/heads/wf/run` is the sha, which is what the container handoff reads too);
4. `read-tree <sha>`: the index matches the already checked-out tree;
5. writes `.git/info/exclude` = `.forge/`;
6. `os.execv(argv0, argv)`: no fork, no wait. The pid and the process group stay the same, so WF-008A supervises the real command.

`argv0` must be an absolute path (a relative one would resolve against the worker-writable workspace). Any failure exits 125 with one line
on stderr; environment values are never printed.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

EXIT_FAIL = 125
GIT_SEARCH = ("/usr/bin/git", "/usr/local/bin/git", "/opt/homebrew/bin/git")
# == forgeworker.workspace.GIT_CONFIG_FLAGS (pinned by forgesched-delivery.test.py)
GIT_CONFIG_FLAGS = ("core.fsmonitor=false", "core.hooksPath=/dev/null", "protocol.allow=never", "protocol.file.allow=always",
                    "transfer.fsckObjects=true", "gc.auto=0", "maintenance.auto=false", "core.attributesFile=/dev/null",
                    "core.sshCommand=/bin/false")
_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


class Fail(Exception):
    pass


def parse(argv):
    if "--" not in argv:
        raise Fail("usage: wsinit.py --repo <abs repo.git> --sha <hex> [--depth N] -- <abs argv0> [args...]")
    cut = argv.index("--")
    opts, cmd = argv[:cut], argv[cut + 1:]
    got = {}
    i = 0
    while i < len(opts):
        key = opts[i]
        if key not in ("--repo", "--sha", "--depth") or key in got or i + 1 >= len(opts):
            raise Fail("bad option %r" % key[:40])
        got[key] = opts[i + 1]
        i += 2
    repo, sha, depth = got.get("--repo"), got.get("--sha"), got.get("--depth")
    if not repo or not os.path.isabs(repo) or "\0" in repo:
        raise Fail("--repo must be an absolute path")
    if not sha or not _SHA.match(sha):
        raise Fail("--sha must be a full lowercase hex object id")
    if depth is not None:
        if not depth.isdigit() or int(depth) < 1 or len(depth) > 9:
            raise Fail("--depth must be a positive integer")
        depth = int(depth)
    if not cmd or not os.path.isabs(cmd[0]):
        raise Fail("the command's argv[0] must be an absolute path")
    return repo, sha, depth, cmd


def find_git():
    for p in GIT_SEARCH:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    raise Fail("no git executable in %s" % ", ".join(GIT_SEARCH))


def make_git(git, home):
    dirs = []
    for d in (os.path.dirname(git), "/usr/bin", "/bin"):
        if d not in dirs:
            dirs.append(d)
    env = {"PATH": ":".join(dirs), "HOME": home, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
           "GIT_ASKPASS": "/bin/false", "GIT_OPTIONAL_LOCKS": "0", "GIT_ATTR_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1", "LC_ALL": "C"}
    gitdir = os.path.join(os.getcwd(), ".git")

    def run(args, *, with_dir=True):
        argv = [git, "--no-pager"]
        for flag in GIT_CONFIG_FLAGS:
            argv += ["-c", flag]
        if with_dir:
            argv += ["--git-dir", gitdir]
        argv += args
        try:
            proc = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  close_fds=True, timeout=1800)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Fail("git %s could not run (%s)" % (args[0], type(e).__name__))
        if proc.returncode != 0:
            raise Fail("git %s exited %d" % (args[0], proc.returncode))
        return proc.stdout
    return run


def file_url(path):
    """`file://` + the path percent-encoded (git decodes a file URL: a literal `%41` or `#` in the path must not be read as an escape or a
    fragment). The same set as `urllib.parse.quote(path, safe="/")`, without importing urllib under `-I -S`."""
    out = []
    for b in os.fsencode(path):
        c = chr(b)
        out.append(c if (c.isascii() and (c.isalnum() or c in "/_.-~")) else "%%%02X" % b)
    return "file://" + "".join(out)


def init(repo, sha, depth):
    if os.path.lexists(".git"):
        raise Fail("the workspace already has a .git")
    git = find_git()
    home = tempfile.mkdtemp(prefix="wsinit-home-")
    try:
        run = make_git(git, home)
        fmt = "sha256" if len(sha) == 64 else "sha1"
        tpl = os.path.join(home, "tpl")
        os.mkdir(tpl, 0o700)
        run(["init", "-q", "--template=" + tpl, "--object-format=" + fmt, os.getcwd()], with_dir=False)
        run(["symbolic-ref", "HEAD", "refs/heads/wf/run"])
        fetch = ["fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules"]
        fetch.append("--depth=%d" % depth if depth is not None else "--update-shallow")   # repo.git may itself be shallow
        run(fetch + ["--", file_url(repo), "%s:refs/wf/fetched" % sha])
        if run(["rev-parse", "--verify", "refs/wf/fetched^{commit}"]).decode().strip() != sha:
            raise Fail("the fetched commit is not --sha")
        run(["update-ref", "HEAD", sha])
        run(["update-ref", "-d", "refs/wf/fetched"])
        run(["read-tree", sha])
        info = os.path.join(".git", "info")
        if not os.path.isdir(info):
            os.mkdir(info, 0o755)
        fd = os.open(os.path.join(info, "exclude"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
        try:
            os.write(fd, b".forge/\n")
        finally:
            os.close(fd)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def main(argv):
    try:
        repo, sha, depth, cmd = parse(argv)
        init(repo, sha, depth)
    except Fail as e:
        sys.stderr.write("wsinit: %s\n" % e)
        return EXIT_FAIL
    except Exception as e:  # noqa: BLE001 - any failure is 125, one line, no environment value
        sys.stderr.write("wsinit: unexpected %s\n" % type(e).__name__)
        return EXIT_FAIL
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execv(cmd[0], cmd)
    except OSError as e:
        sys.stderr.write("wsinit: exec failed (%s)\n" % (e.strerror or type(e).__name__))
    return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
