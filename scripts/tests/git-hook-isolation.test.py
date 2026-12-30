#!/usr/bin/env python3
"""Git hook isolation: a release-tag push must not let its self-tests touch the real repo.

Issue #11. In a LINKED WORKTREE git runs hooks with an absolute GIT_DIR (pointing at
<repo>/.git/worktrees/<name>) in the environment; in a normal clone it exports nothing.
gates/hooks/pre-push runs scripts/check-all.sh, whose tests build scratch repositories with
`git init`, `git config` and `git commit`. With GIT_DIR inherited, every one of those lands
in the real repository: its config, its index, its branch. That is what corrupted a release
clone when plugin-v2.84.0 was first pushed from a worktree.

This test builds a throwaway parent repository whose scripts/check-all.sh is a stub doing
exactly what those scratch tests do, wires the REAL pre-push hook under test, and pushes a
release tag (a) from the normal clone and (b) from a linked worktree. The parent's config,
refs, index and files (and the worktree's) must be byte-identical afterwards.

Controls, so the test can fail at all:
  * the same push through a copy of the hook with its scrub block removed MUST contaminate
    the worktree case (the defect, reproduced);
  * the scrub blocks of pre-push and check-all.sh, run on their own with every repo-local
    variable set, must leave none of them set.

stdlib only; no network. Run: python3 scripts/tests/git-hook-isolation.test.py
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "gates" / "hooks" / "pre-push"
CHECK_ALL = ROOT / "scripts" / "check-all.sh"
BLOCK = re.compile(r"^# >>> git-env-scrub.*?^# <<< git-env-scrub[^\n]*\n", re.S | re.M)

FAILS = 0


def case(name, ok, detail=""):
    global FAILS
    print(("  PASS  " if ok else "  FAIL  ") + name + ("" if ok else f"  -- {detail}"))
    if not ok:
        FAILS += 1


def clean_env():
    """This process's env minus anything git-local, so the fixture itself is not polluted."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return env


def git(cwd, *args, env=None, check=True, inp=None):
    r = subprocess.run(["git", *args], cwd=cwd, env=env or clean_env(), input=inp,
                       capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r


# The stub does what check-all's scratch-repo tests do, from a fresh temp dir, trusting the
# inherited environment exactly as the real tests do. It never names the parent.
STUB = r"""#!/usr/bin/env bash
set -u
[ "${1:-}" = "--quick" ] || exit 9
d=$(mktemp -d)
cd "$d" || exit 9
git init -q . 2>/dev/null
git config user.name scratch 2>/dev/null
git config user.email scratch@example.invalid 2>/dev/null
git config wf.scratch planted 2>/dev/null
echo scratch > scratch-file
git add scratch-file 2>/dev/null
git commit -q -m scratch 2>/dev/null
git tag scratch-tag 2>/dev/null
git remote add scratchremote /nonexistent 2>/dev/null
cd / && rm -rf "$d"
exit 0
"""


def tree_digest(top: Path):
    h = hashlib.sha256()
    for p in sorted(top.rglob("*")):
        rel = p.relative_to(top)
        if rel.parts and rel.parts[0] == ".git":
            continue
        h.update(str(rel).encode() + b"\0")
        if p.is_file() and not p.is_symlink():
            h.update(p.read_bytes())
    return h.hexdigest()


def q(cwd, *args):
    """A git read for a snapshot: a contaminated repo may refuse it, and that IS a change."""
    r = git(cwd, *args, check=False)
    return f"rc={r.returncode}\n{r.stdout}{r.stderr}"


def snapshot(repo: Path, wt: Path | None):
    # The parent's .git is fixed by build(); read the config file directly so a repo the
    # stub turned bare (core.bare=true) still compares, instead of refusing to answer.
    s = {
        "config": (repo / ".git" / "config").read_bytes(),
        "refs": q(repo, "for-each-ref", "--format=%(refname) %(objectname)"),
        "head": q(repo, "rev-parse", "HEAD"),
        "status": q(repo, "status", "--porcelain", "--untracked-files=all"),
        "index": q(repo, "ls-files", "-s"),
        "files": tree_digest(repo),
    }
    if wt is not None:
        s.update({
            "wt.head": q(wt, "rev-parse", "HEAD"),
            "wt.status": q(wt, "status", "--porcelain", "--untracked-files=all"),
            "wt.index": q(wt, "ls-files", "-s"),
            "wt.files": tree_digest(wt),
        })
    return s


def build(tmp: Path, hook_text: str):
    parent = tmp / "parent"
    (parent / "scripts").mkdir(parents=True)
    (parent / "gates" / "hooks").mkdir(parents=True)
    (parent / "scripts" / "check-all.sh").write_text(STUB)
    (parent / "scripts" / "check-all.sh").chmod(0o755)
    (parent / "gates" / "hooks" / "pre-push").write_text(hook_text)
    (parent / "gates" / "hooks" / "pre-push").chmod(0o755)
    (parent / "README").write_text("parent\n")
    git(parent, "init", "-q", "-b", "main", ".")
    git(parent, "add", "-A")
    git(parent, "commit", "-q", "-m", "init")
    git(parent, "config", "core.hooksPath", "gates/hooks")
    remote = tmp / "remote.git"
    git(tmp, "init", "-q", "--bare", str(remote))
    git(parent, "remote", "add", "origin", str(remote))
    wt = tmp / "wt"
    git(parent, "worktree", "add", "-q", "-b", "work", str(wt))
    return parent, wt


def push_tag(where: Path, tag: str):
    git(where, "tag", tag)
    return git(where, "push", "-q", "origin", f"refs/tags/{tag}", check=False)


def diff(a, b):
    return sorted(k for k in a if a[k] != b.get(k))


def run(hook_text: str, label: str, expect_clean: bool):
    with tempfile.TemporaryDirectory(prefix="wf-hookiso-") as t:
        tmp = Path(t).resolve()
        parent, wt = build(tmp, hook_text)
        for where, tag, kind in ((parent, "v1.0.0", "normal clone"), (wt, "v1.0.1", "linked worktree")):
            before = snapshot(parent, wt)
            r = push_tag(where, tag)
            after = snapshot(parent, wt)
            # The tag we pushed is the one intended change; drop it before comparing refs.
            after["refs"] = "".join(l + "\n" for l in after["refs"].splitlines()
                                    if not l.startswith(f"refs/tags/{tag} "))
            changed = diff(before, after)
            if expect_clean:
                case(f"{label}: {kind} push succeeds", r.returncode == 0, r.stderr.strip()[-300:])
                case(f"{label}: {kind} leaves config, refs, index and files untouched",
                     not changed, f"changed: {changed}")
            elif kind == "linked worktree":
                case(f"{label}: {kind} push contaminates the real repo (defect reproduced)",
                     bool(changed), "no contamination: the control cannot fail")


def scrub_block(path: Path):
    m = BLOCK.search(path.read_text())
    return m.group(0) if m else None


def check_scrub_block(path: Path):
    block = scrub_block(path)
    case(f"{path.relative_to(ROOT)} has a git-env-scrub block", block is not None, "marker missing")
    if block is None:
        return
    with tempfile.TemporaryDirectory(prefix="wf-scrub-") as t:
        repo = Path(t).resolve() / "r"
        repo.mkdir()
        git(repo, "init", "-q", ".")
        names = git(repo, "rev-parse", "--local-env-vars").stdout.split()
        env = clean_env()
        for n in names:
            env[n] = "/poison"
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "wf.poison"
        env["GIT_CONFIG_VALUE_0"] = "1"
        script = "ROOT=" + str(repo) + "\ncd \"$ROOT\" || exit 9\n" + block + \
                 "env | sed -n 's/^\\(GIT_[A-Z_]*\\)=.*/\\1/p'\n"
        r = subprocess.run(["bash", "-c", script], cwd=repo, env=env, capture_output=True, text=True)
        left = set(r.stdout.split()) & set(names)
        case(f"{path.relative_to(ROOT)} scrub unsets every repo-local variable",
             r.returncode == 0 and not left, f"rc={r.returncode} left={sorted(left)} {r.stderr[-200:]}")


def main():
    if shutil.which("git") is None:
        print("SKIP: git not found")
        return 0
    real = HOOK.read_text()
    print("pre-push under test:")
    run(real, "real hook", expect_clean=True)
    print("control (scrub removed):")
    stripped = BLOCK.sub("ROOT=$(git rev-parse --show-toplevel 2>/dev/null) || exit 0\n", real, count=1)
    case("control: the scrub block could be removed", stripped != real, "no block to remove")
    if stripped != real:
        run(stripped, "unscrubbed hook", expect_clean=False)
    print("scrub blocks:")
    check_scrub_block(HOOK)
    check_scrub_block(CHECK_ALL)
    print(f"\n{'FAIL' if FAILS else 'OK'}: git-hook-isolation ({FAILS} failure(s))")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
