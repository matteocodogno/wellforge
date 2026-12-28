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
`cancel --state-dir DIR --runs-root DIR --run R --attempt A --by WHO --reason TEXT` (`run.request_cancel`: records the request, signals nothing),
`reconcile --state-dir D --runs-root D --repo D --run R --attempt A --authorized-by WHO --request-id ID
[--take-over-active-lease]` (`run.reconcile`: the verifier), `inspect --state-dir D --runs-root D --repo D --run R --attempt A`
(`run.inspect_attempt`: read-only, no lock, no seal, no write), and `controller` (internal: what `run`/`cleanup` start).
`reconcile`, `cancel` and `inspect` (`node.gate`) and the administrative commands (plan §4, §6.1, §7.7, §8.9) run the trusted-invocation check (`node.check_invocation`: euid 0 refused, the
service identity on an autonomous node) and the node binding check first: `runtime register RUNTIME_ID --state-dir D --socket PATH
--canary-image sha256:ID --authorized-by WHO --trusted-peer UID[:EXE]... [--trusted-group GID:UID,UID] [--data-root PATH]`
(`Runtime.register`), `runtime retire RUNTIME_ID --state-dir D --authorized-by WHO --evidence-class C --evidence-ref REF
--confirm-runtime RUNTIME_ID [--repo D]...` (`Runtime.retire`), `runtime cleanup RUNTIME_ID --state-dir D --authorized-by WHO
[--repo D]...` (`Runtime.cleanup`), `image verify IMAGE_ID --state-dir D --runtime-id R --definition FILE --platform OS/ARCH
[--repo-digest sha256:D]` (`images.verify`), `node provision --state-dir D --profile trusted_development --service-uid U [--operator-uid U] --interpreter PATH [--git PATH]
[--git-exec-path PATH] [--vm-disk PATH]` (`node.provision`: the first `node.json` of a trusted-development node; an autonomous node is
WF-008B's and is refused), and `node reprovision --state-dir D --authorized-by WHO --profile P --service-uid U
[--operator-uid U] --interpreter PATH [--git PATH] [--git-exec-path PATH] [--vm-disk PATH]` (`node.provision(replace=True)`).
No value on the command line is a secret; the observers of retirement classes 1 and 2 are a library seam the command line does not
supply, so those classes are refused (`evidence_unverifiable`) here and `attested_loss` is the CLI-reachable class.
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
        r.add_argument("--data-root", help="the runtime's data-root path whose identity is its continuity evidence (the node wiring passes it)")
    c = sub.add_parser("controller", help="(internal) the dedicated controller process that `run`/`cleanup` start")
    c.add_argument("--mode", choices=("run", "cleanup"), default="run")
    c.add_argument("--request", required=True)
    c.add_argument("--result", required=True)
    c.add_argument("--data-root", help="the runtime's data-root path whose identity is its continuity evidence (the node wiring passes it)")
    k = sub.add_parser("cancel", help="record a cancellation request for an attempt (signals nothing; the controller acts)")
    k.add_argument("--state-dir", required=True, help="the node state directory (holds node.json: the trusted-invocation check reads it)")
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
    v.add_argument("--data-root", help="the runtime's data-root path whose identity is its continuity evidence (the node wiring passes it)")
    i = sub.add_parser("inspect", help="read-only: what the daemon holds for one attempt's obligations (forgeworker.reconcile.inspect_attempt)")
    i.add_argument("--state-dir", required=True)
    i.add_argument("--runs-root", required=True)
    i.add_argument("--repo", required=True, help="the repository whose WF-007 store holds the run")
    i.add_argument("--run", required=True)
    i.add_argument("--attempt", required=True)
    _admin_parsers(sub, _Parser)
    return ap


def _peer(text):
    import argparse
    uid, _, exe = text.partition(":")
    if not uid.isdigit() or (exe and not exe.startswith("/")):
        raise argparse.ArgumentTypeError("a trusted peer is UID or UID:/absolute/exe, not %r" % text)
    return {"uid": int(uid), "exe": exe or None}


def _group(text):
    import argparse
    gid, sep, uids = text.partition(":")
    parts = [u for u in uids.split(",") if u]
    if not sep or not gid.isdigit() or not all(u.isdigit() for u in parts):
        raise argparse.ArgumentTypeError("a trusted group is GID:UID,UID,... not %r" % text)
    return {"gid": int(gid), "uids": [int(u) for u in parts]}


def _platform(text):
    import argparse
    os_, sep, arch = text.partition("/")
    if not sep or not os_ or not arch or "/" in arch:
        raise argparse.ArgumentTypeError("a platform is OS/ARCH, not %r" % text)
    return (os_, arch)


def _admin_parsers(sub, parser_class):
    """`runtime register|retire|cleanup`, `image verify`, `node reprovision`: argument mapping only (see the module doc)."""
    rt = sub.add_parser("runtime", help="administrative runtime ledger commands").add_subparsers(dest="action", required=True, parser_class=parser_class)
    g = rt.add_parser("register", help="record the daemon behind a socket, create its sentinel, start its canary (Runtime.register)")
    g.add_argument("runtime_id")
    g.add_argument("--state-dir", required=True)
    g.add_argument("--socket", required=True, help="the Docker socket path")
    g.add_argument("--canary-image", required=True, help="sha256:<Id> of the canary image")
    g.add_argument("--authorized-by", required=True)
    g.add_argument("--trusted-peer", action="append", type=_peer, default=[], help="UID or UID:/exe of an allowed socket peer (repeatable)")
    g.add_argument("--trusted-group", type=_group, help="GID:UID,UID the trusted group and its trusted members (plan §19.2)")
    g.add_argument("--data-root", help="the absolute path whose identity is the data-root evidence")
    t = rt.add_parser("retire", help="retire a runtime on evidence (Runtime.retire)")
    t.add_argument("runtime_id")
    t.add_argument("--state-dir", required=True)
    t.add_argument("--authorized-by", required=True)
    t.add_argument("--evidence-class", required=True)
    t.add_argument("--evidence-ref", required=True)
    t.add_argument("--confirm-runtime", required=True, help="repeat the runtime id")
    t.add_argument("--repo", action="append", default=[], help="a repository whose WF-007 store gets the audit row (repeatable)")
    c = rt.add_parser("cleanup", help="administrative cleanup of a retired runtime that still answers (Runtime.cleanup)")
    c.add_argument("runtime_id")
    c.add_argument("--state-dir", required=True)
    c.add_argument("--authorized-by", required=True)
    c.add_argument("--repo", action="append", default=[], help="a repository whose WF-007 store lists the obligations (repeatable)")
    im = sub.add_parser("image", help="worker image commands").add_subparsers(dest="action", required=True, parser_class=parser_class)
    i = im.add_parser("verify", help="verify a local image against its provenance record (images.verify)")
    i.add_argument("image_id")
    i.add_argument("--state-dir", required=True)
    i.add_argument("--runtime-id", required=True, help="the registered runtime whose daemon holds the image")
    i.add_argument("--definition", required=True, help="the pinned definition file (adapters/worker-image/definition.json)")
    i.add_argument("--platform", required=True, type=_platform, help="the daemon's OS/ARCH")
    i.add_argument("--repo-digest", help="the pinned digest of a pulled image")
    nd = sub.add_parser("node", help="node identity commands").add_subparsers(dest="action", required=True, parser_class=parser_class)
    p = nd.add_parser("provision", help="create node.json for a trusted-development node, once (node.provision); an autonomous node is WF-008B's")
    p.add_argument("--state-dir", required=True)
    p.add_argument("--profile", required=True)
    p.add_argument("--service-uid", required=True, type=int)
    p.add_argument("--operator-uid", type=int)
    p.add_argument("--interpreter", required=True)
    p.add_argument("--git")
    p.add_argument("--git-exec-path")
    p.add_argument("--vm-disk")
    n = nd.add_parser("reprovision", help="mint a new node uuid and binding; never transfers attempts (node.provision replace=True)")
    n.add_argument("--state-dir", required=True)
    n.add_argument("--authorized-by", required=True)
    n.add_argument("--profile", required=True)
    n.add_argument("--service-uid", required=True, type=int)
    n.add_argument("--operator-uid", type=int)
    n.add_argument("--interpreter", required=True)
    n.add_argument("--git")
    n.add_argument("--git-exec-path")
    n.add_argument("--vm-disk")


def _gate(state_dir, env, binding=True):
    """The trusted-invocation check (plan §5.1) and the node binding check (§8.9) before an administrative operation: `node.gate`,
    the same one `run.reconcile` and `run.request_cancel` run."""
    from forgeworker import node as node_mod
    return node_mod.gate(state_dir, euid=env.euid, accounts=env.accounts, console=env.console, layers=env.layers, owners=env.owners,
                         allow_sticky=env.allow_sticky, binding=binding)


def _rt_kw(env):
    return dict(owners=env.owners, allow_sticky=env.allow_sticky, clock=env.clock, timeouts=env.timeouts, sleeper=env.sleeper, **env.runtime_kw)


def _stores(repos, env, run_mod):
    opened = []
    try:
        for repo in repos:
            opened.append((env.store_open or run_mod._open_store)(repo))
    except BaseException:
        for s in opened:
            s.close()
        raise
    return opened


def _admin(args, env, run_mod):
    """Map one administrative command onto its library call and return its JSON result (`ok` is true when the call returned)."""
    import dataclasses
    from forgeworker import node as node_mod
    from forgeworker.errors import WorkerError
    from forgeworker import runtime as runtime_mod
    from forgeworker import images
    if args.cmd == "node":
        reprovision = args.action == "reprovision"
        if not reprovision and args.profile == "autonomous_isolated":       # WF-008B provisions autonomous nodes; this is the development path
            raise WorkerError("capability_unavailable", "an autonomous node is provisioned by WF-008B, not by this command",
                              {"reason": "autonomous_provisioning_is_wf008b"})
        if reprovision and args.profile == "autonomous_isolated":
            from forgeworker import support                                    # A19: no autonomous node.json where it is deferred
            why = support.autonomous_refusal()
            if why is not None:
                raise WorkerError("capability_unavailable", why["message"], {"reason": why["reason"], "platform": why["platform"]})
        _gate(args.state_dir, env, binding=False)
        node = node_mod.provision(args.state_dir, profile=args.profile, service_uid=args.service_uid, operator_uid=args.operator_uid,
                                  interpreter=args.interpreter, git=args.git, git_exec_path=args.git_exec_path, reader=env.layers,
                                  vm_disk=args.vm_disk, replace=reprovision, authorized_by=args.authorized_by if reprovision else None,
                                  owners=env.owners, allow_sticky=env.allow_sticky)
        return {"ok": True, "node": node.record}
    node, digest = _gate(args.state_dir, env, binding=args.action != "register")
    kw = _rt_kw(env)
    if args.cmd == "image":
        rt = runtime_mod.Runtime.open(args.state_dir, args.runtime_id, **kw)
        try:
            vi = images.verify(rt.client(), args.image_id, definition=images.load_definition(args.definition), state_dir=args.state_dir,
                               platform=args.platform, repo_digest=args.repo_digest, owners=env.owners, allow_sticky=env.allow_sticky)
        finally:
            rt.close()
        return {"ok": True, "image": dataclasses.asdict(vi)}
    if args.action == "register":
        reader = env.data_root_reader or (node_mod.identity_reader(args.data_root) if args.data_root else None)
        rt = runtime_mod.Runtime.register(args.state_dir, args.runtime_id, args.socket, canary_image=args.canary_image,
                                          authorized_by=args.authorized_by, data_root_reader=reader, trusted_peers=args.trusted_peer,
                                          trusted_group=args.trusted_group, **kw)
        try:
            return {"ok": True, "runtime": rt.record}
        finally:
            rt.close()
    rt = runtime_mod.Runtime.open(args.state_dir, args.runtime_id, **kw)
    stores = _stores(args.repo, env, run_mod)
    try:
        if args.action == "retire":
            res = rt.retire(authorized_by=args.authorized_by, evidence_class=args.evidence_class, evidence_ref=args.evidence_ref,
                            confirm_runtime=args.confirm_runtime, stores=stores, observers=None, node_binding=digest, uid=env.euid)
        else:
            res = rt.cleanup(authorized_by=args.authorized_by, stores=stores)
    finally:
        for s in stores:
            s.close()
        rt.close()
    res["ok"] = True
    return res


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
    if getattr(args, "data_root", None) and args.cmd in ("run", "cleanup", "controller", "reconcile"):
        # the data root crosses as an argument only (never a request field); an injected wiring keeps its own reader
        env = env or run_mod.Env()
        if env.data_root_reader is None and not env.data_root:
            import dataclasses
            env = dataclasses.replace(env, data_root=args.data_root)
    try:
        if args.cmd in ("run", "cleanup", "controller"):
            if args.cmd == "controller":
                res = run_mod.controller_entry(args.request, args.result, mode=args.mode, env=env)
            else:
                with open(args.request, "r", encoding="utf-8") as f:
                    req = run_mod.RunRequest.from_data(json.load(f))
                res = run_mod.run_attempt(req, mode=args.cmd, timeout=args.timeout, env=env)
        elif args.cmd in ("runtime", "image", "node"):
            res = _admin(args, env or run_mod.Env(), run_mod)
        elif args.cmd == "inspect":
            res = run_mod.inspect_attempt(args.state_dir, args.runs_root, args.repo, args.run, args.attempt, env=env)
            res["ok"] = True
        elif args.cmd == "cancel":
            res = run_mod.request_cancel(args.state_dir, args.runs_root, args.run, args.attempt, by=args.by, reason=args.reason, env=env)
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
