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
AUTONOMOUS_COMMANDS = ("plan", "install", "register-runtime", "image", "credential", "proof", "catalogue",
                       "authorize-attempt", "adapters")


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
        # WF-008C: a synthetic acceptance node (forgesched.acceptance offered; never a production node). Root-owned in
        # deployment.json; reinstalling without the flag makes the node a production node again.
        s.add_argument("--acceptance-profile", choices=("synthetic",))
    s = sub.add_parser("register-runtime", add_help=False)
    s.add_argument("--canary-image", required=True)
    s.add_argument("--authorized-by")
    sub.add_parser("verify", add_help=False)
    # WF-008C D1 amendment (2026-12-22): the guest-local egress guard, run by its own root units (never by hand in operation)
    s = sub.add_parser("egress-guard", add_help=False)
    s.add_argument("action", choices=("apply", "check", "recover"))   # recover: §7.60, by the root operator
    s = sub.add_parser("uninstall", add_help=False)
    s.add_argument("--purge-state", action="store_true")
    s = sub.add_parser("credential", add_help=False)
    s.add_argument("action", choices=("set", "remove", "status"))
    s.add_argument("name")
    s = sub.add_parser("image", add_help=False)
    s.add_argument("action", choices=("pull", "derive-harness"))
    s.add_argument("--kind", choices=("worker", "worker-claude", "enforcement", "history-verifier"))
    s.add_argument("--registry-auth-stdin", action="store_true")   # two lines on stdin: username, token (provisioning only)
    s.add_argument("--harness", choices=("claude-code",))          # derive-harness only (WF-008C §7.7, root)
    s.add_argument("ref", nargs="?")
    # WF-008C I1: the protected controlled-network catalogue (<etc>/egress.json), root writes, the service reads
    s = sub.add_parser("catalogue", add_help=False)
    s.add_argument("action", choices=("set", "show"))
    # WF-008C G-A: the node's execution adapters (<etc>/adapters.json), root writes, the service reads at start
    s = sub.add_parser("adapters", add_help=False)
    s.add_argument("action", choices=("set", "show"))
    # WF-008C A1: one root-owned, one-shot authorization per credential-bearing attempt
    s = sub.add_parser("authorize-attempt", add_help=False)
    s.add_argument("--request-digest", required=True)
    s.add_argument("--procedure", required=True)
    s.add_argument("--attempt-seq", required=True, type=_int_arg)
    s.add_argument("--profile", required=True)
    s.add_argument("--policy-digest")                  # optional: computed from the installed catalogue, must match if given
    s.add_argument("--worker-image", required=True)
    s.add_argument("--enforcement-image", required=True)
    s.add_argument("--grant", action="append", default=[], required=True)     # NAME=SLOT
    s.add_argument("--ttl-s", type=_int_arg, default=3600)
    s = sub.add_parser("doctor", add_help=False)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("proof", add_help=False)
    s.add_argument("what", choices=("keychain",))
    s.add_argument("--operator", required=True)
    return p


def _int_arg(text):
    try:
        return int(text, 10)
    except (TypeError, ValueError):
        raise _Usage("not a decimal integer: %r" % (text,)) from None


def _read_stdin(limit):
    """Bounded bytes from stdin; a terminal is refused (a pasted secret would be echoed and kept in scrollback)."""
    stream = sys.stdin.buffer
    if stream.isatty():
        raise _Usage("pipe the input on stdin (a terminal is refused)")
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise _Usage("stdin is larger than %d bytes" % limit)
    return data


def _registry_auth():
    """(username, token) from stdin: exactly two lines. The token is never echoed, logged or written."""
    from . import images as IM
    raw = _read_stdin(IM.MAX_AUTH + 2)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _Usage("registry authentication on stdin is UTF-8") from None
    lines = text[:-1].split("\n") if text.endswith("\n") else text.split("\n")
    if len(lines) != 2:
        raise _Usage("registry authentication on stdin is two lines: username, token")
    return lines[0], lines[1]


def _egress_guard(layout, cfg, action, host=None, euid=None):
    """`forge-node egress-guard apply|check|recover` (root, Linux): load and/or verify the guard; one JSON line per finding
    on stderr (journald), the verdict on stdout. Exit 1 on any failure: the unit fails, and `check` has failed closed
    (durably: a marker only `recover` clears, after verifying enforcement again; §7.60)."""
    from . import egressguard as EGD
    if layout.platform != "linux":
        raise NodeError("unsupported_platform", "the egress guard is the Linux node's", "run it on the Linux node")
    if (os.geteuid() if euid is None else euid) != 0:
        raise NodeError("not_root", "the egress guard is loaded and checked by root only", "it runs from its systemd units")
    host = host or EGD.RealHost()
    lines = []

    def log(kind, outcome, detail):
        lines.append({"kind": kind, "outcome": outcome, "detail": detail})
        sys.stderr.write(json.dumps(lines[-1], sort_keys=True) + "\n")
    uid = cfg["service"]["uid"]
    ok = {"apply": EGD.apply, "check": EGD.check, "recover": EGD.recover}[action](host, uid, log)
    _out({"ok": ok, "egress_guard": action, "policy_digest": EGD.policy_digest(uid)})
    return EXIT_OK if ok else EXIT_REFUSED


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
    profile = CF.SYNTHETIC_PROFILE if args.acceptance_profile == "synthetic" else CF.PRODUCTION_PROFILE
    return CF.build(layout, ids, release_id=IN.release_id(release, digest), authorized_by=args.authorized_by,
                    slots=slots, execution_profile=profile)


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
    if args.cmd == "image":                     # before anything is read: the two actions take disjoint arguments
        if args.action == "derive-harness" and (args.harness is None or args.ref is not None or args.kind is not None
                                                or args.registry_auth_stdin):
            raise _Usage("image derive-harness takes --harness claude-code only (no reference, kind or registry credential)")
        if args.action == "pull" and (args.ref is None or args.harness is not None):
            raise _Usage("image pull takes NAME@sha256:<digest> (and no --harness)")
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
                                                                   acceptance_profile=args.acceptance_profile),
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
    if args.cmd == "egress-guard":
        return _egress_guard(layout, cfg, args.action)
    if args.cmd == "uninstall":
        result = IN.apply(IN.uninstall_plan(layout, cfg, purge_state=args.purge_state), IN.RealExecutor())
        _out({"ok": True, "applied": result})
        return EXIT_OK
    if args.cmd == "image" and args.action == "derive-harness":
        return _image_derive(layout, cfg, args.harness)
    if args.cmd == "image":
        return _image_pull(layout, cfg, args.ref, kind=args.kind or "worker",
                           registry_auth=_registry_auth() if args.registry_auth_stdin else None)
    if args.cmd == "catalogue":
        from . import egress as EG
        if args.action == "set":
            _out({"ok": True, "catalogue": layout.egress_catalogue,
                  "profiles": EG.install(layout, _read_stdin(EG.MAX_CATALOGUE_STDIN))})
            return EXIT_OK
        got = EG.read(layout)
        _out({"ok": True, "catalogue": layout.egress_catalogue,
              "profiles": None if got is None else EG.summary(got[1])})
        return EXIT_OK
    if args.cmd == "authorize-attempt":
        return _authorize_attempt(layout, cfg, args)
    if args.cmd == "adapters":
        from . import config as CF
        from . import wiring as WR
        if args.action == "set":
            _out({"ok": True, "adapters_file": layout.adapters_config, "execution_profile": CF.execution_profile(cfg),
                  "adapters": WR.install_adapters(layout, cfg, _read_stdin(WR.MAX_ADAPTERS_FILE)),
                  "note": "takes effect when the node service restarts (systemctl restart wellforge-node)"})
            return EXIT_OK
        specs = WR.read_adapters(layout, cfg)
        _out({"ok": True, "adapters_file": layout.adapters_config, "execution_profile": CF.execution_profile(cfg),
              "adapters": None if specs is None else WR.summary(specs, cfg)})
        return EXIT_OK
    if args.cmd == "credential":
        from . import secrets as SE
        fn = {"set": SE.credential_set, "remove": SE.credential_remove, "status": SE.credential_status}[args.action]
        _out({"ok": True, "slot": args.name, "result": fn(layout, cfg, args.name)})
        return EXIT_OK
    raise _Usage("unknown command")


def _authorize_attempt(layout, cfg, args):
    """`authorize-attempt` (root): the §7.3 record for one credential-bearing attempt, bound to the installed catalogue's
    profile digest and to declared slots only. Prints the record and its digest; never a credential."""
    import time
    from . import authorizations as AZ
    from . import config as CF
    from . import egress as EG
    if os.geteuid() != 0:
        raise NodeError("not_root", "attempt authorizations are written by root only", "run as root (sudo forge-node ...)")
    got = EG.read(layout)
    if got is None:
        raise NodeError("config_invalid", "no catalogue is installed (%s)" % layout.egress_catalogue,
                        "run as root: forge-node catalogue set < catalogue.json")
    digest = EG.policy_digest(got[1], args.profile)
    if args.policy_digest is not None and args.policy_digest != digest:
        raise NodeError("config_invalid", "the policy digest is not the installed profile's",
                        "omit --policy-digest or pass the one `forge-node catalogue show` prints",
                        {"reason": "policy_digest_mismatch"})
    grants = []
    for g in args.grant:
        name, sep, slot = g.partition("=")
        if not sep:
            raise _Usage("--grant is NAME=SLOT")
        grants.append((name, slot))
    rec = AZ.build(request_digest=args.request_digest, procedure=args.procedure, attempt_seq=args.attempt_seq,
                   egress_profile=args.profile, policy_digest=digest, worker_image_id=args.worker_image,
                   enforcement_image_id=args.enforcement_image, grants=grants, ttl_s=args.ttl_s, now=time.time(),
                   record_id=AZ.new_id(), slots=CF.slot_names(cfg))
    path, rdig = AZ.write(layout.authorizations_dir, rec, slots=CF.slot_names(cfg))
    _out({"ok": True, "path": path, "record_digest": rdig, "record": rec})
    return EXIT_OK


def _image_pull(layout, cfg, ref, *, kind="worker", registry_auth=None):
    """`image pull NAME@sha256:<hex>` as the service identity (images.pull refuses root): before `register_runtime` there
    is no registered runtime to borrow a client from, so the client is built the way WF-008A's `Runtime.register`
    builds its probe: the configured socket's real path, the caller's own uid as the only trusted peer."""
    from forgeworker import dockerapi as D
    from . import images as IM
    if os.geteuid() != cfg["service"]["uid"]:
        raise NodeError("identity_conflict", "image pull runs as the service identity %s" % cfg["service"]["user"],
                        "run it with sudo -u %s" % cfg["service"]["user"], {"reason": "not_service_identity"})
    client = D.DockerClient(os.path.realpath(cfg["runtime"]["socket"]), endpoint=D.EndpointPolicy([{"uid": os.geteuid()}]))   # a peer is {uid, exe?}, not a bare uid
    definition = os.path.join(layout.release_dir(cfg["release_id"]), "wellforge", IM.KINDS[kind][0])
    if not os.path.isfile(definition):
        raise NodeError("artifact_unverified", "this release has no %s image definition" % kind,
                        "install a release that ships it", {"reason": "definition_missing", "kind": kind})
    verified = IM.pull(client, ref, layout=layout, definition=definition, kind=kind,
                       published=IM.definition_published(definition), registry_auth=registry_auth)
    registry_auth = None
    _out({"ok": True, "image": ref, "kind": kind, "id": verified.image_id})
    return EXIT_OK


def _image_derive(layout, cfg, harness):
    """`image derive-harness --harness claude-code` (root): the node-local harness image, derived from the exact published
    worker (forgenode/harness.py; integration.md §7.7). Prints the derived Id and its provenance, never a credential."""
    from . import harness as HA
    res = HA.derive(release_root=os.path.join(layout.release_dir(cfg["release_id"]), "wellforge"), state_dir=layout.state_dir,
                    service_uid=cfg["service"]["uid"], service_gid=cfg["service"]["gid"],
                    socket_path=cfg["runtime"]["socket"], builder_node_id="forge-node:%s" % cfg["release_id"],
                    harness=harness)
    _out({"ok": True, "kind": HA.HARNESSES[harness], "derived": res})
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
