#!/usr/bin/env python3
"""CI preflight: prove an interpreter installation is a protected, root-owned dependency closure (WF-009 CI remediation,
specs/20261211-headless-runner). Linux only. Read-only: it changes nothing and relaxes nothing - WF-008A's own check
(forge-worker.py check) is the product's judgement; this makes the CI environment's fault visible before it runs.

Judged, for the installation root and for every file, directory and symlink in it:
  - the entry and every ancestor of its RESOLVED path (symlinks followed) is owned by root, not group/other-writable;
  - no extra ACL entries (named user/group or default ACLs) on any of them (getfacl);
  - a symlink resolves (no dangling link) to somewhere under a root-owned, non-writable chain;
  - every shared library the interpreter and the installation's extension modules link (ldd), likewise.
Exit 0 and "closure verified" only when nothing failed; every failure is printed with its path and reason.

usage: check-interpreter-closure.py <installation-root> <interpreter>"""
import os
import stat
import subprocess
import sys

problems = []
seen_chain = set()
seen_node = set()


def fail(path, why):
    problems.append("%s: %s" % (path, why))


def acl_extra(path):
    """Extra ACL entries on `path` (named user/group, mask, default). Empty when getfacl is absent: then it is reported once."""
    r = subprocess.run(["getfacl", "-p", "-c", path], capture_output=True, text=True)
    if r.returncode != 0:
        return ["getfacl failed: %s" % r.stderr.strip()]
    extra = []
    for ln in r.stdout.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        parts = ln.split(":")
        if parts[0] == "default" or (parts[0] in ("user", "group") and parts[1] != "") or parts[0] == "mask":
            extra.append(ln)
    return extra


def check_node(path):
    """One real (non-symlink) path: root-owned, no group/other write, no extra ACL."""
    if path in seen_node:
        return
    seen_node.add(path)
    st = os.lstat(path)
    if st.st_uid != 0:
        fail(path, "not root-owned (uid %d)" % st.st_uid)
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        fail(path, "group/other-writable (%o)" % stat.S_IMODE(st.st_mode))
    for e in acl_extra(path):
        fail(path, "extra ACL entry %r" % e)


def check_chain(path):
    """The resolved path and every ancestor up to /."""
    q = os.path.realpath(path)
    while True:
        if q not in seen_chain:
            seen_chain.add(q)
            check_node(q)
        if q == "/":
            return
        q = os.path.dirname(q)


def main(root, interp):
    root = os.path.realpath(root)
    check_chain(root)
    check_chain(interp)
    print("interpreter %s -> %s" % (interp, os.path.realpath(interp)))
    elfs = []
    n = 0
    for dp, dn, fn in os.walk(root, followlinks=False):
        for name in dn + fn:
            p = os.path.join(dp, name)
            n += 1
            if os.path.islink(p):
                t = os.path.realpath(p)
                if not os.path.exists(t):
                    fail(p, "dangling symlink -> %s" % t)
                    continue
                check_chain(t)
                if os.path.isfile(t):
                    check_node(t)
                    if not t.startswith(root + os.sep):
                        print("symlink leaves the installation: %s -> %s" % (p, t))
            else:
                check_node(p)
                if name.endswith(".so") or ".so." in name:
                    elfs.append(p)
    libs = set()
    for target in [os.path.realpath(interp)] + elfs:
        r = subprocess.run(["ldd", target], capture_output=True, text=True)
        for ln in r.stdout.splitlines():
            ln = ln.strip()
            if "=> /" in ln:
                libs.add(ln.split("=>")[1].split()[0])
            elif ln.startswith("/"):
                libs.add(ln.split()[0])
            if "not found" in ln:
                fail(target, "unresolved library: %s" % ln)
    for lib in sorted(libs):
        check_chain(lib)
        check_node(os.path.realpath(lib))
    print("checked %d entries under %s, %d linked libraries" % (n, root, len(libs)))
    if problems:
        for p in problems:
            print("FAIL %s" % p)
        print("closure NOT verified: %d problem(s)" % len(problems))
        return 1
    print("closure verified")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
