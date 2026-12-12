"""The `forge-node` dispatcher (plan §1). Imported only after `forge-node.py`'s first stage passed.

Thin by design: each command parses its arguments and calls one forgenode function. Output is one JSON object on stdout
(or `doctor`'s human rendering); errors are `NodeError.to_dict()` and never contain a credential value. Nothing reads a
terminal except `credential set`'s no-echo prompt (secrets.credential_set). Exit codes: 0 ok, 1 refused/not ok, 2 usage.
The `layout` argument of `dispatch` is a test seam (a staging root); production always uses the host's real layout.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from .errors import NodeError
from .layout import Layout

EXIT_OK, EXIT_REFUSED, EXIT_USAGE = 0, 1, 2
# Commands that create, extend or exercise an AUTONOMOUS deployment: refused where autonomous execution is not supported
# (decision A19: native macOS is deferred). `check`, `stage`, `verify`, `doctor` and `uninstall` stay available everywhere:
# they build, inspect or remove, and an existing macOS install must remain diagnosable and removable.
AUTONOMOUS_COMMANDS = ("plan", "install", "register-runtime", "image", "credential", "proof")


class _Usage(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):                    # usage is exit 2 with a message: never a prompt, never a hang
        raise _Usage(message)


def _host_platform():
    return "darwin" if sys.platform == "darwin" else "linux" if sys.platform.startswith("linux") else sys.platform


def _parser():
    p = _Parser(prog="forge-node", add_help=False)
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("check", add_help=False)
    s = sub.add_parser("stage", add_help=False)
    s.add_argument("--out", required=True)
    s.add_argument("--platform")
    s.add_argument("--arch")
    s.add_argument("--cache")
    for name in ("plan", "install"):
        s = sub.add_parser(name, add_help=False)
        s.add_argument("--bundle", required=True)
        s.add_argument("--digest" if name == "plan" else "--expect-digest", dest="digest", required=True)
        s.add_argument("--operator", required=True)
        s.add_argument("--authorized-by", required=True)
        s.add_argument("--canary-image")         # absent: install stops once the runtime is up (A13)
        s.add_argument("--slot", action="append", default=[])
    s = sub.add_parser("register-runtime", add_help=False)
    s.add_argument("--canary-image", required=True)
    s.add_argument("--authorized-by")
    sub.add_parser("verify", add_help=False)
    s = sub.add_parser("uninstall", add_help=False)
    s.add_argument("--purge-state", action="store_true")
    s = sub.add_parser("credential", add_help=False)
    s.add_argument("action", choices=("set", "remove", "status"))
    s.add_argument("name")
    s = sub.add_parser("image", add_help=False)
    s.add_argument("action", choices=("pull",))
    s.add_argument("ref")
    s = sub.add_parser("doctor", add_help=False)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("proof", add_help=False)
    s.add_argument("what", choices=("keychain",))
    s.add_argument("--operator", required=True)
    return p


def _out(obj):
    sys.stdout.write(json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n")


def _slots(specs):
    from . import config as CF
    if not specs:
        return CF.DEFAULT_SLOTS
    out = []
    for s in specs:
        name, sep, purpose = s.partition(":")
        if not sep:
            raise _Usage("--slot is NAME:PURPOSE")
        out.append((name, purpose))
    return tuple(out)


def _existing_config(layout):
    from . import config as CF
    return CF.load(layout.node_config) if os.path.lexists(layout.node_config) else None


def _numeric_ids(layout, cfg):
    return layout.resolve_ids(service_uid=cfg["service"]["uid"], service_gid=cfg["service"]["gid"],
                              ops_gid=cfg["ops"]["gid"], root_gid=0)


def _config_for_bundle(layout, args):
    from . import config as CF
    from . import identity as ID
    from . import install as IN
    slots = _slots(args.slot)                   # usage problems first, before any file is read
    try:
        _raw, _entries, digest = IN.read_sums(args.bundle)
        release = IN.read_release(os.path.join(args.bundle, IN.RELEASE_JSON))
    except OSError as e:
        raise NodeError("bundle_unverified", "cannot read the bundle at %s: %s" % (args.bundle, e.strerror or e),
                        "pass the directory produced by `forge-node stage` (it holds SHA256SUMS and release.json)")
    ids = ID.resolve_ids(layout, ID.SystemAccounts(), operator=args.operator, existing=_existing_config(layout))
    return CF.build(layout, ids, release_id=IN.release_id(release, digest), authorized_by=args.authorized_by,
                    slots=slots)


def require_autonomous(platform):
    """Raise `unsupported_platform` (detail.reason `autonomous_deferred` on macOS) unless autonomous deployment is
    supported on `platform` (forgeworker.support, A19)."""
    from forgeworker import support as SUP
    why = SUP.autonomous_refusal(platform)
    if why is not None:
        raise NodeError("unsupported_platform", why["message"], why["action"],
                        {"reason": why["reason"], "platform": why["platform"]})


def _repo_root(package_dir):
    # package_dir is <repo>/wellforge-plugin/scripts in a development clone (stage runs only there)
    return os.path.dirname(os.path.dirname(package_dir))


def _run(args, layout, package_dir):
    from . import install as IN
    if args.cmd == "check":
        _out({"ok": True, "check": "first_stage"})
        return EXIT_OK
    if args.cmd == "stage":
        from . import bundle as BU
        import platform as _pl
        plat = args.platform or _host_platform()
        arch = args.arch or {"arm64": "arm64", "aarch64": "aarch64", "x86_64": "x86_64"}.get(_pl.machine(), _pl.machine())
        cache = args.cache or os.path.join(os.path.expanduser("~"), ".cache", "wellforge-node")
        out = BU.stage(args.out, platform=plat, arch=arch, repo_root=_repo_root(package_dir), cache_dir=cache)
        _out({"ok": True, "bundle": args.out, "result": out})
        return EXIT_OK
    if args.cmd in AUTONOMOUS_COMMANDS:
        require_autonomous(layout.platform)     # A19: before any bundle, configuration or account is read
    if args.cmd in ("plan", "install"):
        cfg = _config_for_bundle(layout, args)
        ids = _numeric_ids(layout, cfg)
        kw = {"authorized_by": args.authorized_by, "canary_image": args.canary_image}
        if args.cmd == "plan":
            steps = IN.plan(layout, args.bundle, cfg, operator=args.operator, ids=ids, **kw)
            _out({"ok": True, "commands": IN.provisioning_commands(layout, digest=args.digest, bundle_src=args.bundle,
                                                                   operator=args.operator, authorized_by=args.authorized_by,
                                                                   ),
                  "steps": [s.describe() for s in steps], "configuration": cfg})
            return EXIT_OK
        result = IN.install(layout, args.bundle, cfg, IN.RealExecutor(), operator=args.operator, ids=ids,
                            expect_digest=args.digest, **kw)
        _out({"ok": True, "applied": result})
        return EXIT_OK
    if args.cmd == "proof":                     # the D2 proof (plan §5.3): root-only, checked before any file is read
        from . import proofhost as PH
        return PH.cli_keychain(layout, args.operator, out=_out)
    cfg = _existing_config(layout)
    if args.cmd == "doctor":
        from . import doctor as DR
        res = DR.run(layout, cfg=cfg, verify_fn=IN.verify)
        if args.json:
            _out(res)
        else:
            sys.stdout.write(DR.render(res))
        return EXIT_OK if res.get("ok") else EXIT_REFUSED
    if cfg is None:
        raise NodeError("config_invalid", "no deployment configuration at %s" % layout.node_config,
                        "install the node first (forge-node install)")
    if args.cmd == "register-runtime":
        result = IN.register(layout, cfg, IN.RealExecutor(), ids=_numeric_ids(layout, cfg), canary_image=args.canary_image,
                             authorized_by=args.authorized_by)
        _out({"ok": True, "applied": result})
        return EXIT_OK
    if args.cmd == "verify":
        findings = IN.verify(layout, cfg, ids=_numeric_ids(layout, cfg))
        _out({"ok": not findings, "findings": findings})
        return EXIT_OK if not findings else EXIT_REFUSED
    if args.cmd == "uninstall":
        result = IN.apply(IN.uninstall_plan(layout, cfg, purge_state=args.purge_state), IN.RealExecutor())
        _out({"ok": True, "applied": result})
        return EXIT_OK
    if args.cmd == "image":
        return _image_pull(layout, cfg, args.ref)
    if args.cmd == "credential":
        from . import secrets as SE
        fn = {"set": SE.credential_set, "remove": SE.credential_remove, "status": SE.credential_status}[args.action]
        _out({"ok": True, "slot": args.name, "result": fn(layout, cfg, args.name)})
        return EXIT_OK
    raise _Usage("unknown command")


def _image_pull(layout, cfg, ref):
    """`image pull NAME@sha256:<hex>` as the service identity (images.pull refuses root): before `register_runtime` there
    is no registered runtime to borrow a client from, so the client is built the way WF-008A's `Runtime.register`
    builds its probe: the configured socket's real path, the caller's own uid as the only trusted peer."""
    from forgeworker import dockerapi as D
    from . import images as IM
    if os.geteuid() != cfg["service"]["uid"]:
        raise NodeError("identity_conflict", "image pull runs as the service identity %s" % cfg["service"]["user"],
                        "run it with sudo -u %s" % cfg["service"]["user"], {"reason": "not_service_identity"})
    client = D.DockerClient(os.path.realpath(cfg["runtime"]["socket"]), endpoint=D.EndpointPolicy([{"uid": os.geteuid()}]))   # a peer is {uid, exe?}, not a bare uid
    definition = os.path.join(layout.release_dir(cfg["release_id"]), "wellforge", "worker-image", "definition.json")
    verified = IM.pull(client, ref, layout=layout, definition=definition)
    _out({"ok": True, "image": ref, "id": verified.image_id})
    return EXIT_OK


def dispatch(argv, *, package_dir, layout=None):
    if argv[:1] == ["bootstrap"]:
        from . import bootstrap
        return bootstrap.main(list(argv[1:]))
    if argv[:1] == ["service"]:
        from . import service
        return service.main(list(argv[1:]))
    if argv[:1] == ["lima-launch"]:
        from . import limalaunch
        return limalaunch.main(list(argv[1:]))
    try:
        args = _parser().parse_args(argv)
        if not args.cmd:
            raise _Usage("a command is required")
        lay = layout or Layout(_host_platform())
        return _run(args, lay, package_dir)
    except _Usage as e:
        sys.stderr.write("forge-node: usage: %s\n" % e)
        return EXIT_USAGE
    except NodeError as e:
        _out({"ok": False, "error": e.to_dict()})
        return EXIT_REFUSED
