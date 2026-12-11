#!/usr/bin/env python3
"""CI preflight: prove the staged WellForge installation is a protected, root-owned dependency closure (WF-009 CI
environment-provisioning remediation, specs/20261211-headless-runner). Linux only. Read-only: it changes nothing and relaxes
nothing - WF-008A's own check (forge-worker.py check) is the product's judgement; this makes the CI environment's fault visible
BEFORE the scenarios, for the whole installation at once instead of one prerequisite per CI run.

usage: check-interpreter-closure.py <interpreter-root> <interpreter>
           [--runtime-root DIR] [--forbid DIR]... [--identity-file FILE]... [--readiness] [--skip-import MODULE]...

Judged, for the interpreter installation and (with --runtime-root) for the staged runtime, for every file, directory and symlink:
  - the entry, and every ancestor of its RESOLVED path (symlinks followed), is owned by root, not group/other-writable;
  - no ACL entry beyond the base permissions (named user/group, mask, default ACLs) on any of them (getfacl);
  - no setuid/setgid bit, no device/socket/fifo; a symlink resolves (never dangling) and a symlink of the RUNTIME tree resolves
    inside it (a link out of the protected installation would silently reach an unprotected file);
  - every shared library the interpreter, the interpreter's extension modules and any ELF file of the runtime tree link (ldd), with
    the library's own chain judged the same way;
  - nothing resolves into a --forbid directory (the unprotected checkout): not a symlink target, not a loaded module, not a
    sys.path entry.
With --runtime-root the installation is also IMPORTED, not just inspected: the staged interpreter, `-I -S` (as WF-008A runs it)
and `-I` (as the scheduler runs), a constructed environment and a working directory that is not the checkout, imports every module of the runtime packages
(forgeworker, forgerun, forgesched, wellforge_harness; and, with site on as the scheduler runs, the interpreter's own pyyaml); every module file it loaded, every sys.path entry and every extension
module it linked must lie in the interpreter tree or the runtime tree and pass the rules above, with no .pth file in a sys.path
directory and no pyvenv.cfg beside the interpreter.
--identity-file: files the node binding reads (/etc/wellforge/product_uuid, /etc/machine-id): root-owned, not group/other-writable,
chain judged.
--readiness: run WF-008A's own `forge-worker.py check` from the STAGED path, as the invoking (non-root) user, and require ok.
Exit 0 and "closure verified" only when nothing failed; every failure is printed with its path and reason."""
import argparse
import json
import os
import stat
import subprocess
import sys

problems = []
seen_chain = set()
seen_node = set()
ELF = b"\x7fELF"

PACKAGES = ("forgeworker", "forgerun", "forgesched", "wellforge_harness", "yaml")
PROBE = r'''
import importlib, json, os, sys
root = sys.argv[1]
skip = set(sys.argv[2].split(",")) if sys.argv[2] else set()
sys.path.insert(0, os.path.join(root, "wellforge-plugin", "scripts"))
sys.path.insert(0, os.path.join(root, "adapters", "runtime"))
failed, imported = [], 0
bases = [os.path.join(root, "wellforge-plugin", "scripts"), os.path.join(root, "adapters", "runtime")]
if sys.flags.no_site == 0:                       # the scheduler's view (`-I`): site-packages of the interpreter itself
    import site
    bases += [p for p in sys.path if p.endswith("site-packages")]
for base in bases:
    for pkg in %r:
        top = os.path.join(base, pkg)
        if not os.path.isdir(top):
            continue
        for dp, dn, fn in os.walk(top):
            dn[:] = sorted(d for d in dn if d != "__pycache__")
            for f in sorted(fn):
                if not f.endswith(".py"):
                    continue
                rel = os.path.relpath(os.path.join(dp, f[:-3] if f != "__init__.py" else ""), base)
                name = rel.replace(os.sep, ".").rstrip(".")
                if name in skip or name.split(".")[-1] in skip:
                    continue
                try:
                    importlib.import_module(name)
                    imported += 1
                except BaseException as e:
                    failed.append("%%s: %%s: %%s" %% (name, type(e).__name__, e))
files = sorted({m.__file__ for m in sys.modules.values() if isinstance(getattr(m, "__file__", None), str)})
print(json.dumps({"exe": sys.executable, "path": sys.path, "files": files, "imported": imported, "failed": failed,
                  "flags": {"isolated": sys.flags.isolated, "no_site": sys.flags.no_site}, "prefix": sys.prefix,
                  "base_prefix": sys.base_prefix}))
''' % (PACKAGES,)


def fail(path, why):
    problems.append("%s: %s" % (path, why))


def acl_extra(path):
    """Extra ACL entries on `path` (named user/group, mask, default)."""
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
    """One real (non-symlink) path: root-owned, no group/other write, no setuid/setgid, no extra ACL."""
    if path in seen_node:
        return
    seen_node.add(path)
    st = os.lstat(path)
    if st.st_uid != 0:
        fail(path, "not root-owned (uid %d)" % st.st_uid)
    if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        fail(path, "group/other-writable (%o)" % stat.S_IMODE(st.st_mode))
    if st.st_mode & (stat.S_ISUID | stat.S_ISGID):
        fail(path, "setuid/setgid (%o)" % stat.S_IMODE(st.st_mode))
    if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
        fail(path, "neither a regular file nor a directory (mode %o)" % st.st_mode)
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


def under(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def is_elf(path):
    try:
        with open(path, "rb") as f:
            return f.read(4) == ELF
    except OSError:
        return False


def walk_tree(root, label, confine, forbid, elfs):
    """Every entry of an installation tree. `confine`: symlinks must resolve inside `root` (the runtime tree)."""
    n = 0

    def walk_error(e):
        fail(getattr(e, "filename", root), "cannot be listed: %s" % e)

    for dp, dn, fn in os.walk(root, followlinks=False, onerror=walk_error):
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
                    if is_elf(t):
                        elfs.add(t)
                if confine and not under(t, root):
                    fail(p, "symlink leaves the %s installation -> %s" % (label, t))
                elif not under(t, root):
                    print("symlink leaves the %s installation: %s -> %s" % (label, p, t))
                for f in forbid:
                    if under(t, f):
                        fail(p, "symlink resolves into the unprotected checkout -> %s" % t)
            else:
                check_node(p)
                if os.path.isfile(p) and (name.endswith(".so") or ".so." in name or is_elf(p)):
                    elfs.add(p)
    return n


def check_libs(targets):
    libs = set()
    for target in sorted(targets):
        r = subprocess.run(["ldd", target], capture_output=True, text=True)
        for ln in r.stdout.splitlines():
            ln = ln.strip()
            if "not a dynamic executable" in ln or "statically linked" in ln:
                continue
            if "=> /" in ln:
                libs.add(ln.split("=>")[1].split()[0])
            elif ln.startswith("/"):
                libs.add(ln.split()[0])
            if "not found" in ln:
                fail(target, "unresolved library: %s" % ln)
    for lib in sorted(libs):
        check_chain(lib)
        check_node(os.path.realpath(lib))
    return libs


def import_probe(interp, rt_root, interp_root, forbid, skip):
    """Import the whole staged runtime under the staged interpreter and judge what it actually loaded, in the two views the
    scenarios use: `-I -S` (WF-008A's own controllers and verifiers) and `-I` (the scheduler, its clients and the gate
    processes: site on, so the interpreter's own site-packages - the staged pyyaml - is on the path)."""
    ext = set()
    for flags in (["-I", "-S"], ["-I"]):
        ext |= _probe_once(interp, rt_root, interp_root, forbid, skip, flags)
    return ext


def _probe_once(interp, rt_root, interp_root, forbid, skip, flags):
    env = {"PATH": "/usr/bin:/bin"}
    tag = " ".join(flags)
    r = subprocess.run([interp] + flags + ["-c", PROBE, rt_root, ",".join(skip)], capture_output=True, text=True, env=env, cwd="/")
    if r.returncode != 0:
        fail("<import probe %s>" % tag, "the probe died (rc %d): %s" % (r.returncode, (r.stderr or r.stdout).strip()[-600:]))
        return set()
    try:
        d = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        fail("<import probe %s>" % tag, "unparsable output: %r" % r.stdout[-300:])
        return set()
    for f in d["failed"]:
        fail("<import %s>" % tag, "a staged module does not import: %s" % f)
    if not d["flags"]["isolated"] or bool(d["flags"]["no_site"]) != ("-S" in flags):
        fail("<flags>", "the probe %s ran with flags %r" % (tag, d["flags"]))
    if os.path.realpath(d["exe"]) != os.path.realpath(interp):
        fail(d["exe"], "the probe ran another interpreter than %s" % interp)
    allowed = (os.path.realpath(interp_root), rt_root)
    ext = set()
    for f in d["files"]:
        rp = os.path.realpath(f)
        check_chain(rp)
        if not any(under(rp, a) for a in allowed):
            fail(f, "a loaded module outside the interpreter and runtime installations (-> %s)" % rp)
        for fb in forbid:
            if under(rp, fb):
                fail(f, "a loaded module resolved into the unprotected checkout")
        if rp.endswith((".so", ".dylib")):
            ext.add(rp)
        if rp.endswith(".py"):
            # a loaded source's bytecode cache must be root-owned too (it is read back and executed)
            pc = os.path.join(os.path.dirname(rp), "__pycache__")
            if os.path.isdir(pc):
                check_chain(pc)
                for nm in os.listdir(pc):
                    check_node(os.path.join(os.path.realpath(pc), nm))
    for e in d["path"]:
        if not e:
            fail("<sys.path>", "an empty (cwd) sys.path entry")
            continue
        if not os.path.lexists(e):
            continue
        rp = os.path.realpath(e)
        check_chain(rp)
        if not any(under(rp, a) for a in allowed):
            fail(e, "a sys.path entry outside the interpreter and runtime installations (-> %s)" % rp)
        for fb in forbid:
            if under(rp, fb):
                fail(e, "a sys.path entry inside the unprotected checkout")
        if os.path.isdir(rp):
            for nm in os.listdir(rp):
                if nm.endswith(".pth"):
                    fail(os.path.join(rp, nm), ".pth file in a sys.path directory")
    for cfg in (os.path.join(os.path.dirname(interp), "pyvenv.cfg"), os.path.join(os.path.dirname(os.path.dirname(interp)), "pyvenv.cfg")):
        if os.path.lexists(cfg):
            fail(cfg, "pyvenv.cfg beside the interpreter")
    print("import probe (%s): %d staged modules imported, %d files loaded, sys.path: %s"
          % (tag, d["imported"], len(d["files"]), ", ".join(d["path"])))
    return ext


def readiness(interp, rt_root):
    """WF-008A's own first-stage check, unchanged, from the staged path, as the unprivileged invoking user."""
    if os.geteuid() == 0:
        fail("<readiness>", "run as root: the scheduler and the check never run as root")
        return
    script = os.path.join(rt_root, "wellforge-plugin", "scripts", "forge-worker.py")
    r = subprocess.run([interp, "-I", "-S", script, "check"], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, cwd="/")
    print("readiness: forge-worker.py check (%s) -> rc %d: %s" % (script, r.returncode, (r.stdout or r.stderr).strip()[:400]))
    try:
        ok = json.loads(r.stdout).get("ok") is True
    except ValueError:
        ok = False
    if r.returncode != 0 or not ok:
        fail(script, "WF-008A readiness check refused: %s" % (r.stdout or r.stderr).strip()[:400])


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("root")
    ap.add_argument("interpreter")
    ap.add_argument("--runtime-root")
    ap.add_argument("--forbid", action="append", default=[])
    ap.add_argument("--identity-file", action="append", default=[])
    ap.add_argument("--readiness", action="store_true")
    ap.add_argument("--skip-import", action="append", default=[])
    a = ap.parse_args(argv)
    root = os.path.realpath(a.root)
    forbid = [os.path.realpath(f) for f in a.forbid]
    for f in forbid:
        if under(root, f) or (a.runtime_root and under(os.path.realpath(a.runtime_root), f)):
            fail(f, "an installation lies inside the forbidden (unprotected) directory")
    check_chain(root)
    check_chain(a.interpreter)
    for t in [root] + ([os.path.realpath(a.runtime_root)] if a.runtime_root else []):
        if not os.path.isdir(t) or not os.access(t, os.R_OK | os.X_OK):
            fail(t, "not a directory the invoking user can read and traverse")
    print("interpreter %s -> %s" % (a.interpreter, os.path.realpath(a.interpreter)))
    elfs = {os.path.realpath(a.interpreter)}
    n = walk_tree(root, "interpreter", False, forbid, elfs)
    total = n
    rt = None
    if a.runtime_root:
        rt = os.path.realpath(a.runtime_root)
        check_chain(rt)
        m = walk_tree(rt, "runtime", True, forbid, elfs)
        total += m
        print("runtime tree %s: %d entries" % (rt, m))
        elfs |= import_probe(a.interpreter, rt, root, forbid, a.skip_import)
    for idf in a.identity_file:
        if not os.path.isfile(idf):
            fail(idf, "identity file missing")
            continue
        check_chain(idf)
    libs = check_libs(elfs)
    print("checked %d entries, %d ELF images, %d linked libraries, %d distinct paths judged" % (total, len(elfs), len(libs), len(seen_node)))
    if a.readiness:
        if rt is None:
            fail("<readiness>", "--readiness needs --runtime-root")
        else:
            readiness(a.interpreter, rt)
    if problems:
        for p in problems:
            print("FAIL %s" % p)
        print("closure NOT verified: %d problem(s)" % len(problems))
        return 1
    print("closure verified")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
