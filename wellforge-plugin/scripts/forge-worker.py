#!/usr/bin/env python3
"""forge-worker: the WF-008 worker-isolation command line (T3: the first stage, `check`, `doctor`; T13: the attempt commands).

Run it from the protected installation by its service definition: an absolute interpreter, `-I -S`, an empty constructed
environment. **First stage (plan §5.3)** runs before ANY forgeworker/forgerun import, using only `sys` and `posix`
(under `-S`, `os` and `stat` are not yet imported - observed on CPython 3.9.6 and 3.13.18 - hence `posix.lstat`,
`posix.environ` and literal mode bits): isolated and no-site flags set; no `PYTHON*`, `DYLD_*`, `LD_*` in the environment;
`sys.executable`, every `sys.path` entry, this script and the package directory pass the path rule up to `/`
(root- or euid-owned, not group/other-writable, symlinks followed and judged; a Linux ACL is refused - macOS ACLs need
libc and are the second stage's, `forgeworker.closure`). Only then is the package directory put on `sys.path` and the rest
imported. Failure: exit 3, `closure_unverified` naming the path, nothing else imported. This is misconfiguration
detection, not proof (the root of trust is the protected installation).

Commands (each maps 1:1 to a forgeworker library call; the CLI holds no logic of its own):
`check` (the first stage alone), `doctor --state-dir DIR [--runs-root DIR] [--store-path FILE] [--obligations]` (read-only second
stage, node identity, store rollback; the store is NOT resolved through git here: pass `--store-path`), `run --request FILE`
(`forgeworker.run.run_attempt`: one attempt in a dedicated controller process), `cleanup --request FILE` (the same, cleanup only),
`cancel --runs-root DIR --run R --attempt A --by WHO --reason TEXT` (`run.request_cancel`: records the request, signals nothing),
`reconcile --state-dir D --runs-root D --repo D --run R --attempt A --authorized-by WHO --request-id ID
[--take-over-active-lease]` (`run.reconcile`: the verifier), and `controller` (internal: what `run`/`cleanup` start).
Fully non-interactive: no terminal, no prompt, stdin is never read; a missing argument or an unreadable request is usage (2),
never a wait. Output is one JSON object on stdout. Exit codes: 0 ok | 1 refused or not ok | 2 usage | 3 closure not verified.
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
    return dispatch(argv)


def _parser():
    import argparse

    class _Parser(argparse.ArgumentParser):
        def error(self, message):                       # usage is exit 2 with a message on stderr: never a prompt, never a hang
            self.print_usage(sys.stderr)
            sys.stderr.write("%s: error: %s\n" % (self.prog, message))
            raise SystemExit(2)

    ap = _Parser(prog="forge-worker", description="WF-008 worker isolation (every command maps 1:1 to a forgeworker library call)")
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=_Parser)
    sub.add_parser("check", help="the first stage alone (already passed if this prints)")
    d = sub.add_parser("doctor", help="read-only: second-stage closure checks, node identity, store rollback")
    d.add_argument("--state-dir", required=True, help="the node state directory (holds node.json)")
    d.add_argument("--runs-root", help="the fence runs root (default: <state-dir>/runs)")
    d.add_argument("--store-path", help="the WF-007 store database file (the store is not resolved through git here)")
    d.add_argument("--obligations", action="store_true", help="list the non-terminal managed-resource obligations")
    for name, hlp in (("run", "one attempt end to end, in a dedicated controller process (forgeworker.run.run_attempt)"),
                      ("cleanup", "owned-only, idempotent cleanup of one attempt, in a dedicated controller process")):
        r = sub.add_parser(name, help=hlp)
        r.add_argument("--request", required=True, help="the request file (JSON, no credential values)")
        r.add_argument("--timeout", type=float, help="seconds to wait for the controller process (default: until it ends)")
    c = sub.add_parser("controller", help="(internal) the dedicated controller process that `run`/`cleanup` start")
    c.add_argument("--mode", choices=("run", "cleanup"), default="run")
    c.add_argument("--request", required=True)
    c.add_argument("--result", required=True)
    k = sub.add_parser("cancel", help="record a cancellation request for an attempt (signals nothing; the controller acts)")
    k.add_argument("--runs-root", required=True)
    k.add_argument("--run", required=True)
    k.add_argument("--attempt", required=True)
    k.add_argument("--by", required=True, help="who requests it")
    k.add_argument("--reason", required=True)
    v = sub.add_parser("reconcile", help="the verifier: seal, settle and report one attempt (forgeworker.reconcile.reconcile_attempt)")
    v.add_argument("--state-dir", required=True)
    v.add_argument("--runs-root", required=True)
    v.add_argument("--repo", required=True, help="the repository whose WF-007 store holds the run")
    v.add_argument("--run", required=True)
    v.add_argument("--attempt", required=True)
    v.add_argument("--authorized-by", required=True)
    v.add_argument("--request-id", required=True)
    v.add_argument("--take-over-active-lease", action="store_true",
                   help="explicitly take over an attempt whose lease is still active (recorded; never the default)")
    return ap


def _emit(obj, out):
    import json
    out.write(json.dumps(obj, sort_keys=True, default=str) + "\n")


def dispatch(argv, env=None, stdout=None):
    """Parse and run one command: no terminal, no prompt, no stdin read. Output is one JSON object on stdout; exit 0 ok | 1 refused
    or not ok | 2 usage | 3 closure not verified (the first stage, in `main`). `env` (a `forgeworker.run.Env`) is the wiring a
    library caller injects; the command line never supplies one."""
    import json
    out = stdout or sys.stdout
    args = _parser().parse_args(argv)
    if args.cmd == "check":
        _emit({"ok": True, "stage": "first"}, out)
        return 0
    if args.cmd == "doctor":
        from forgeworker import doctor
        rep = doctor.run(args.state_dir, runs_root=args.runs_root, store_path=args.store_path, obligations=args.obligations)
        _emit(rep, out)
        return 0 if rep["ok"] else 1
    from forgeworker import run as run_mod
    try:
        if args.cmd in ("run", "cleanup", "controller"):
            if args.cmd == "controller":
                res = run_mod.controller_entry(args.request, args.result, mode=args.mode, env=env)
            else:
                with open(args.request, "r", encoding="utf-8") as f:
                    req = run_mod.RunRequest.from_data(json.load(f))
                res = run_mod.run_attempt(req, mode=args.cmd, timeout=args.timeout, env=env)
        elif args.cmd == "cancel":
            res = run_mod.request_cancel(args.runs_root, args.run, args.attempt, by=args.by, reason=args.reason, env=env)
            res["ok"] = True
        else:
            res = run_mod.reconcile(args.state_dir, args.runs_root, args.repo, args.run, args.attempt, authorized_by=args.authorized_by,
                                    request_id=args.request_id, take_over_active_lease=args.take_over_active_lease, env=env)
            res["ok"] = res["complete"]
    except (ValueError, OSError) as e:                  # an unreadable or invalid request file: usage, not a refusal of the isolation
        sys.stderr.write("forge-worker: %s\n" % e)
        return 2
    except Exception as e:  # noqa: BLE001 - library refusals (worker and store codes) are results
        res = {"ok": False, "error": {"code": getattr(e, "code", type(e).__name__), "message": str(getattr(e, "message", e))[:300],
                                      "detail": getattr(e, "detail", None)}}
        _emit(res, out)
        return 1
    _emit(res, out)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
