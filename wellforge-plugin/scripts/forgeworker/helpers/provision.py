"""WellForge workspace provisioning helper (WF-008 T10; plan.md section 9.2 step 6; AC-6.1, AC-6.4).

This file is DATA for the library: `forgeworker/workspace.py` passes its text as the command of the never-before-started
provisioning helper container (`python3 -I -S -c <this source> /in /ws`), a container of the pinned reference image with the worker
profile (uid 10001, no capabilities, no network, read-only root, no credentials). It is never imported or run on the host in
production: nothing from a repository is ever executed or interpreted on the control plane. (The test suite runs it on the host
against fixture bundles it built itself, with explicit directory arguments; the exit codes are the contract.)

Inputs, uploaded by the controller as a client-built tar into the empty `in` volume (regular files only, checked by tarpolicy):
  base.bundle   the authorized commit as `refs/wf/base` (a git bundle made from the control plane's scratch repository)
  base.sha      the authorized commit id, one line
  declared.txt  `object_format=sha1|sha256` and `depth=<n>|full`, one `key=value` per line

It builds the run's repository in the empty `ws` volume with an environment built from nothing and every behaviour switch pinned
(`--template=` so no hook is ever installed, `core.hooksPath=/dev/null`, `core.fsmonitor=false`, `transfer.fsckObjects`), verifies
the bundle, fetches `refs/wf/base` into `refs/heads/wf/run`, requires the tip to equal `base.sha`, pins the same switches in the
repository's own config, and checks the tree out. No filter, textconv or hook can run: none is configured and the only config file
is the one this script writes. Exit codes (the controller maps them): 0 ok; 64 usage; 65 bad or missing input; 66 workspace not
empty; 67 git init failed; 68 bundle verify failed; 69 fetch failed; 70 tip is not the authorized commit; 71 config or checkout failed.
Standard library only.
"""
import os
import re
import stat
import subprocess
import sys

IN = sys.argv[1] if len(sys.argv) > 1 else "/in"
WS = sys.argv[2] if len(sys.argv) > 2 else "/ws"
GIT = sys.argv[3] if len(sys.argv) > 3 else None
OK, USAGE, BAD_INPUT, NOT_EMPTY, INIT, VERIFY, FETCH, TIP, CHECKOUT = 0, 64, 65, 66, 67, 68, 69, 70, 71
FLAGS = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "transfer.fsckObjects=true", "-c", "gc.auto=0",
         "-c", "maintenance.auto=false", "-c", "core.attributesFile=/dev/null"]
SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?\Z")


def die(code, message):
    sys.stderr.write("provision: %s\n" % message)
    sys.exit(code)


def find_git():
    if GIT:
        return GIT
    for p in ("/usr/bin/git", "/usr/local/bin/git"):
        if os.path.isfile(p):
            return p
    die(USAGE, "no git executable")


GIT = find_git()
ENV = {"PATH": "%s:/usr/bin:/bin" % os.path.dirname(GIT), "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/false", "GIT_OPTIONAL_LOCKS": "0", "GIT_ATTR_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1",
       "LC_ALL": "C"}


def run(args, code, cwd=None):
    try:
        p = subprocess.run([GIT] + FLAGS + args, cwd=cwd, env=ENV, stdin=subprocess.DEVNULL, capture_output=True, timeout=1500)
    except (OSError, subprocess.SubprocessError) as e:
        die(code, "git %s: %s" % (args[0], type(e).__name__))
    if p.returncode:
        die(code, "git %s exited %d: %s" % (args[0], p.returncode, p.stderr.decode("utf-8", "replace")[:300]))
    return p.stdout.decode("utf-8", "replace").strip()


def read_input(name, limit):
    path = os.path.join(IN, name)
    try:
        st = os.lstat(path)
    except OSError:
        die(BAD_INPUT, "%s is missing" % name)
    if not stat.S_ISREG(st.st_mode):
        die(BAD_INPUT, "%s is not a regular file" % name)
    if limit is None:
        return None
    if st.st_size > limit:
        die(BAD_INPUT, "%s is too large" % name)
    with open(path, "rb") as f:
        return f.read().decode("ascii", "replace")


def main():
    sha = (read_input("base.sha", 200) or "").strip()
    declared = {}
    for line in (read_input("declared.txt", 4096) or "").splitlines():
        k, sep, v = line.partition("=")
        if not sep or k in declared:
            die(BAD_INPUT, "declared.txt is malformed")
        declared[k] = v
    read_input("base.bundle", None)
    fmt, depth = declared.get("object_format"), declared.get("depth")
    if not SHA.match(sha) or fmt not in ("sha1", "sha256") or (len(sha) == 64) != (fmt == "sha256") or not (depth == "full" or (depth or "").isdigit()):
        die(BAD_INPUT, "base.sha / declared.txt are not valid")
    try:
        if os.listdir(WS):
            die(NOT_EMPTY, "the workspace is not empty")
    except OSError:
        die(NOT_EMPTY, "the workspace cannot be listed")
    run(["init", "-q", "--template=", "--object-format=%s" % fmt, "--initial-branch=wf/stage", WS], INIT)
    if depth != "full":
        with open(os.path.join(WS, ".git", "shallow"), "w") as f:
            f.write(sha + "\n")
    bundle = os.path.join(IN, "base.bundle")
    run(["bundle", "verify", bundle], VERIFY, cwd=WS)
    run(["fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules", bundle, "refs/wf/base:refs/heads/wf/run"], FETCH, cwd=WS)
    if run(["rev-parse", "--verify", "refs/heads/wf/run^{commit}"], TIP, cwd=WS) != sha:
        die(TIP, "the fetched tip is not the authorized commit")
    run(["config", "core.hooksPath", "/dev/null"], CHECKOUT, cwd=WS)
    run(["config", "core.fsmonitor", "false"], CHECKOUT, cwd=WS)
    run(["symbolic-ref", "HEAD", "refs/heads/wf/run"], CHECKOUT, cwd=WS)
    run(["reset", "-q", "--hard", "refs/heads/wf/run"], CHECKOUT, cwd=WS)
    sys.exit(OK)


main()
