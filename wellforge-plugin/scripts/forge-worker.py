#!/usr/bin/env python3
"""forge-worker: the WF-008 worker-isolation command line (T3: the first stage and `check`/`doctor`; T13 extends it).

Run it from the protected installation by its service definition: an absolute interpreter, `-I -S`, an empty constructed
environment. **First stage (plan §5.3)** runs before ANY forgeworker/forgerun import, using only `sys` and `posix`
(under `-S`, `os` and `stat` are not yet imported - observed on CPython 3.9.6 and 3.13.18 - hence `posix.lstat`,
`posix.environ` and literal mode bits): isolated and no-site flags set; no `PYTHON*`, `DYLD_*`, `LD_*` in the environment;
`sys.executable`, every `sys.path` entry, this script and the package directory pass the path rule up to `/`
(root- or euid-owned, not group/other-writable, symlinks followed and judged; a Linux ACL is refused - macOS ACLs need
libc and are the second stage's, `forgeworker.closure`). Only then is the package directory put on `sys.path` and the rest
imported. Failure: exit 3, `closure_unverified` naming the path, nothing else imported. This is misconfiguration
detection, not proof (the root of trust is the protected installation).

Commands: `check` (the first stage alone), `doctor --state-dir DIR [--runs-root DIR] [--store-path FILE] [--obligations]`
(read-only second stage, node identity, store rollback; the store is NOT resolved through git here: pass `--store-path`).
Output is JSON on stdout. Exit codes: 0 ok | 1 refused (a failed check) | 2 usage | 3 closure not verified.
"""
import sys
import posix


class Refused(Exception):
    def __init__(self, path, reason):
        Exception.__init__(self, "%s: %s" % (path, reason))
        self.path, self.reason = path, reason


_FS_ENV_PREFIXES = ("PYTHON", "DYLD_", "LD_")


def _fs_norm(path):
    out = []
    for p in path.split("/"):
        if p in ("", "."):
            continue
        if p == "..":
            if out:
                out.pop()
            continue
        out.append(p)
    return "/" + "/".join(out)


def _fs_judge(path, st, ctx):
    anchor = ctx["anchor"]
    if anchor is not None and not (path == anchor or path.startswith(anchor.rstrip("/") + "/")):
        return
    if st.st_uid not in ctx["owners"]:
        raise Refused(path, "owner")
    if (st.st_mode & 0o170000) == 0o120000:
        return
    if st.st_mode & 0o022:
        raise Refused(path, "group_other_writable")
    getxattr = ctx["getxattr"]
    if getxattr is not None:
        for name in ("system.posix_acl_access", "system.posix_acl_default"):
            try:
                getxattr(path, name, follow_symlinks=False)
            except OSError as e:
                if e.errno in (61, 95, 2, 22, 38):          # ENODATA, ENOTSUP/EOPNOTSUPP, ENOENT, EINVAL, ENOSYS: none
                    continue
                raise Refused(path, "acl_unreadable")
            raise Refused(path, "acl")


def _fs_chain(path, ctx, must_exist, depth):
    """Walk `path` from `/`, judging every component; a symlink's target chain is walked too."""
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
        raise Refused(str(path), "not_absolute")
    parts = path[1:].split("/") if path != "/" else []
    for p in parts:
        if p in ("", ".", ".."):
            raise Refused(path, "not_normalized")
    if depth > 16:
        raise Refused(path, "symlink_loop")
    lstat = ctx["lstat"]
    cur = "/"
    try:
        _fs_judge("/", lstat("/"), ctx)
    except OSError:
        raise Refused("/", "unreadable")
    for i, comp in enumerate(parts):
        nxt = cur.rstrip("/") + "/" + comp
        try:
            st = lstat(nxt)
        except FileNotFoundError:
            if must_exist or i < len(parts) - 1:
                raise Refused(nxt, "missing")
            return
        except OSError:
            raise Refused(nxt, "unreadable")
        _fs_judge(nxt, st, ctx)
        mode = st.st_mode & 0o170000
        if mode == 0o120000:
            try:
                target = ctx["readlink"](nxt)
            except OSError:
                raise Refused(nxt, "unreadable")
            base = target if target.startswith("/") else cur.rstrip("/") + "/" + target
            rest = "/".join(parts[i + 1:])
            _fs_chain(_fs_norm(base + ("/" + rest if rest else "")), ctx, must_exist, depth + 1)
            return
        if i < len(parts) - 1 and mode != 0o040000:
            raise Refused(nxt, "not_directory")
        cur = nxt


def _fs_real(path, lstat, readlink):
    """The path with symlinks resolved (a script reached through a link finds its package beside the real file)."""
    for _ in range(16):
        try:
            st = lstat(path)
        except OSError:
            return path
        if (st.st_mode & 0o170000) != 0o120000:
            return path
        target = readlink(path)
        path = _fs_norm(target if target.startswith("/") else path.rsplit("/", 1)[0] + "/" + target)
    return path


def first_stage(*, flags=None, environ=None, executable=None, path=None, package_dir=None, script=None, owners=None,
                anchor=None, lstat=None, readlink=None, getxattr=None):
    """Raise `Refused(path, reason)` unless the process and its installation pass §5.3's first stage. Every argument is
    injectable (tests); the defaults are this very process."""
    flags = sys.flags if flags is None else flags
    if not (flags.isolated and flags.no_site):
        raise Refused("<flags>", "not_isolated_no_site")
    for k in sorted(posix.environ if environ is None else environ):
        name = k.decode("utf-8", "replace") if isinstance(k, bytes) else k
        if name.startswith(_FS_ENV_PREFIXES):
            raise Refused(name, "forbidden_variable")
    ctx = {"owners": tuple((0, posix.geteuid())) if owners is None else tuple(owners), "anchor": anchor,
           "lstat": posix.lstat if lstat is None else lstat, "readlink": posix.readlink if readlink is None else readlink,
           "getxattr": getattr(posix, "getxattr", None) if getxattr is None else getxattr}
    exe = sys.executable if executable is None else executable
    if not exe:
        raise Refused("<sys.executable>", "empty")
    _fs_chain(exe, ctx, True, 0)
    for entry in (sys.path if path is None else path):
        if not entry.startswith("/"):
            raise Refused(entry, "not_absolute")
        _fs_chain(entry, ctx, False, 0)
    if script is not None:
        _fs_chain(script, ctx, True, 0)
    if package_dir is not None:
        _fs_chain(package_dir, ctx, True, 0)


def _fs_json(s):
    return '"' + "".join(c if (c.isalnum() and ord(c) < 128) or c in " ./_-:=+@,()" else
                         ("\\u%04x" % ord(c) if ord(c) < 0x10000 else "?") for c in str(s)) + '"'


def _fs_refusal_text(r):
    return ('{"error":{"code":"closure_unverified","detail":{"check":"first_stage","path":%s,"reason":%s},'
            '"message":%s},"ok":false}\n' % (_fs_json(r.path), _fs_json(r.reason), _fs_json("%s: %s (first stage)" % (r.path, r.reason))))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    script = __file__ if __file__.startswith("/") else _fs_norm(posix.getcwd() + "/" + __file__)
    real_script = _fs_real(script, posix.lstat, posix.readlink)
    package_dir = real_script.rsplit("/", 1)[0] or "/"
    try:
        first_stage(script=script, package_dir=package_dir)
        if real_script != script:
            first_stage(script=real_script, package_dir=package_dir)
    except Refused as r:
        sys.stdout.write(_fs_refusal_text(r))
        return 3
    # ── the first stage passed: only now is anything of ours imported ─────────────────────────
    sys.path.insert(0, package_dir)
    import argparse
    import json

    ap = argparse.ArgumentParser(prog="forge-worker", description="WF-008 worker isolation (T3: first stage, check, doctor)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="the first stage alone (already passed if this prints)")
    d = sub.add_parser("doctor", help="read-only: second-stage closure checks, node identity, store rollback")
    d.add_argument("--state-dir", required=True, help="the node state directory (holds node.json)")
    d.add_argument("--runs-root", help="the fence runs root (default: <state-dir>/runs)")
    d.add_argument("--store-path", help="the WF-007 store database file (the store is not resolved through git here)")
    d.add_argument("--obligations", action="store_true", help="list the non-terminal managed-resource obligations")
    args = ap.parse_args(argv)
    if args.cmd == "check":
        print(json.dumps({"ok": True, "stage": "first"}, sort_keys=True))
        return 0
    from forgeworker import doctor
    rep = doctor.run(args.state_dir, runs_root=args.runs_root, store_path=args.store_path, obligations=args.obligations)
    print(json.dumps(rep, sort_keys=True, default=str))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
