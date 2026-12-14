#!/usr/bin/env python3
"""forgenode install / verify / uninstall and upgrade preconditions (WF-008B T3): plan §4 (B1 provisioning commands and
bundle re-check, B3, B6, B7, B8 step order, N8, N12), AC-1 (staging install, idempotence, uninstall), AC-3 (verify after
each tamper class), AC-6 (`not_quiescent`, `schema_incompatible` on a REAL WF-007 store).

Staging only: a private temporary root, identities and service-manager commands recorded, never run. The WF-007 part
needs SQLite >= 3.51.3 (run with `.venv/bin/python`); under an older SQLite it is reported SKIPPED, never a pass."""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import bundle as BU  # noqa: E402
HP = "adapters/runtime/%s/" % BU.HARNESS_PACKAGE   # the harness package's directory (repository layout)
HPB = BU.ADAPTERS_AT + HP                          # ... and in a bundle or release
from forgenode import identity as ID  # noqa: E402
from forgenode import install as I  # noqa: E402
from forgenode import layout as L  # noqa: E402
from forgenode import lifecycle as LC  # noqa: E402
from forgeworker import closure as CL  # noqa: E402
from forgeworker import node as N  # noqa: E402

os.umask(0o022)
C = T.Checker("forgenode-install")
ROOT = T.make_tmp()
EUID, EGID = os.geteuid(), os.getegid()
OPERATOR = "operator"


class FakeLayers:
    def physical_host(self):
        return "host-1"

    def os_install(self):
        return "os-1"

    def boot_session(self):
        return "boot-1"

    def boot_time(self):
        return None


def write(path, data, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    os.chmod(path, mode)


def runtime_stand_ins(omit=()):
    """WF-008C G-C: stand-ins for the runtime inventory a bundle must carry (bundle.RUNTIME_FILES + the gate closure of
    its own config/gate-runtime.json), so install and verify accept it; `omit` drops named paths."""
    files = {p: b"# runtime stand-in\n" for p in BU.RUNTIME_FILES}
    files[BU.GATE_PINS] = json.dumps({"schema": 1, "files": ["config/gate-runtime.json", "scripts/*.py"]}).encode()
    files[BU.ADAPTER_DECLARATION_AT] = json.dumps({"kind": "execution", "test_double": False, "implementation": {
        "kind": "module", "path": HP + "exec_mod/adapter.py"}}).encode()
    for f in BU.ADAPTER_PACKAGE_FILES + ("exec_mod/__init__.py", "exec_mod/adapter.py"):
        files[HPB + f] = b"# adapter stand-in\n"
    for m in BU.YAML_MODULES:
        files["%s/%s.py" % (BU.YAML_DIR, m)] = b"# yaml stand-in\n"
    files["scripts/native-gate.py"] = b"# gate closure stand-in\n"
    return {k: v for k, v in files.items() if k not in omit}


def make_bundle(d, platform="darwin", version="2.80.0", python_version="3.13.18+20261208", store_schema=2, omit=(),
                extra=None):
    files = dict(extra or {})
    files.update({
        "python/bin/python3.13": b"#!fake interpreter\n",
        "python/lib/python3.13/os.py": b"# os\n",
        "python/lib/python3.13/site-packages/README.txt": b"site\n",
        "python/lib/python3.13/lib-dynload/_fake.so": b"not an image\n",
        "wellforge/forge-node.py": b"# forge-node\n",
        "wellforge/forge-worker.py": b"# forge-worker\n",
        "wellforge/forgenode/__init__.py": b"",
        "wellforge/config/node/lima/wellforge-node.yaml": b"vmType: vz\nmounts: []\n",
    })
    for k, data in runtime_stand_ins(omit).items():
        files.setdefault(k, data)
    if platform == "darwin":
        files["lima/bin/limactl"] = b"fake limactl\n"
        files["lima/share/lima/templates/default.yaml"] = b"mounts: []\n"
    exe = ["./python/bin/python3.13", "./wellforge/forge-node.py"] + (["./lima/bin/limactl"] if platform == "darwin" else [])
    rel = {"schema": L.RELEASE_SCHEMA, "wellforge_version": version, "wellforge_commit": "0" * 40, "platform": platform,
           "arch": "arm64" if platform == "darwin" else "x86_64", "artifacts": [], "sources": [], "executables": exe,
           "python_version": python_version, "lima_version": "2.3.0" if platform == "darwin" else None,
           "store_schema_version": store_schema}
    files["release.json"] = (json.dumps(rel, indent=2, sort_keys=True) + "\n").encode()
    for p, data in files.items():
        write(os.path.join(d, p), data, 0o755 if "./" + p in exe else 0o644)
    lines = ["%s  ./%s\n" % (hashlib.sha256(files[p]).hexdigest(), p) for p in sorted(files, key=lambda x: x.encode())]
    sums = "".join(lines).encode()
    write(os.path.join(d, "SHA256SUMS"), sums)
    digest = hashlib.sha256(sums).hexdigest()
    return digest, "%s-%s" % (version, digest[:12])


def defs_for(lay):
    return {p: ("# definition %s\n" % k).encode() for k, p in sorted(lay.service_definitions.items())}


def accounts_for(lay, cfg, **over):
    svc, ops = cfg["service"], cfg["ops"]
    users = [ID.user(svc["user"], svc["uid"], svc["gid"], lay.home_dir, ID.SHELL[lay.platform]),
             ID.user(OPERATOR, cfg["operator"]["uid"], 20, "/Users/operator", "/bin/zsh")]
    groups = [ID.group(svc["user"], svc["gid"]), ID.group(ops["group"], ops["gid"], [OPERATOR])]
    return ID.Snapshot(over.get("users", users), over.get("groups", groups))


def tree(root):
    """Every path below root with kind, mode, owner and content hash: the idempotence fingerprint."""
    out = {}
    for dp, dns, fns in os.walk(root):
        for n in dns + fns:
            p = os.path.join(dp, n)
            st = os.lstat(p)
            h = None
            if os.path.isfile(p) and not os.path.islink(p):
                with open(p, "rb") as f:
                    h = hashlib.sha256(f.read()).hexdigest()
            out[os.path.relpath(p, root)] = (st.st_mode, st.st_uid, st.st_gid, h)
    return out


def reasons(findings):
    return sorted({f["reason"] for f in findings})


def staged(name, platform="darwin", **bundle_kw):
    """A staging root, a bundle, its configuration; returns (layout, bundle dir, digest, cfg)."""
    base = os.path.join(ROOT, name)
    os.makedirs(base)
    bdir = os.path.join(base, "bundle")
    digest, rid = make_bundle(bdir, platform, **bundle_kw)
    lay = L.Layout(platform, root=os.path.join(base, "stage"))
    os.makedirs(lay.root)
    cfg = T.sample_config(platform, release_id=rid)
    return lay, bdir, digest, cfg


def policy(lay):
    return CL.Policy(owners={EUID}, anchor=lay.root)


IDS = L.staging_ids()

# ── verify_bundle_dir: the in-process repeat of the B1 checks ───────────────────────────────────────────
lay, bdir, digest, cfg = staged("bundle")
C.check("a clean bundle verifies", I.verify_bundle_dir(bdir, digest), [])
C.check("a wrong expected digest", reasons(I.verify_bundle_dir(bdir, "0" * 64)), ["digest_mismatch"])
os.symlink("os.py", os.path.join(bdir, "python/lib/python3.13/link.py"))
C.check("a symlink in the bundle", reasons(I.verify_bundle_dir(bdir, digest)), ["symlink"])
os.unlink(os.path.join(bdir, "python/lib/python3.13/link.py"))
os.mkfifo(os.path.join(bdir, "wellforge/fifo"))
C.check("a FIFO in the bundle", reasons(I.verify_bundle_dir(bdir, digest)), ["special_file"])
os.unlink(os.path.join(bdir, "wellforge/fifo"))
write(os.path.join(bdir, "python/lib/python3.13/site-packages/evil.pth"), b"import evil\n")
C.check("an extra file not in SHA256SUMS", reasons(I.verify_bundle_dir(bdir, digest)), ["extra_file"])
os.unlink(os.path.join(bdir, "python/lib/python3.13/site-packages/evil.pth"))
write(os.path.join(bdir, "wellforge/forge-node.py"), b"# changed\n", 0o755)
C.check("a changed file", reasons(I.verify_bundle_dir(bdir, digest)), ["hash_mismatch"])
write(os.path.join(bdir, "wellforge/forge-node.py"), b"# forge-node\n", 0o755)
C.check("restored", I.verify_bundle_dir(bdir, digest), [])
C.raises("an unsorted SHA256SUMS is refused", "bundle_unverified",
         lambda: I.parse_sums(b"%s  ./b\n%s  ./a\n" % (b"0" * 64, b"0" * 64)))
C.raises("a path escaping the bundle is refused", "bundle_unverified", lambda: I.parse_sums(b"%s  ./../x\n" % (b"0" * 64)))
C.raises("install refuses a bundle whose digest is not the expected one", "bundle_unverified",
         lambda: I.install(lay, bdir, cfg, I.StagingExecutor(lay.root), operator=OPERATOR, ids=IDS, expect_digest="f" * 64,
                           definitions=defs_for(lay)))

# ── provisioning commands (plan §4 steps 2-4, B1) ───────────────────────────────────────────────────────
for platform in ("darwin", "linux"):
    prod = L.Layout(platform)
    cmds = I.provisioning_commands(prod, digest=digest, bundle_src="/Users/op/wf bundle")
    text = "\n".join(cmds)
    C.true("%s: every line runs a system binary by absolute path through /usr/bin/sudo" % platform,
           all(c.startswith("/usr/bin/sudo /") for c in cmds))
    for needle in ("find . -type l", "find . ! -type f ! -type d", "! -path ./SHA256SUMS | LC_ALL=C /usr/bin/sort",
                   "/usr/bin/cut -c 67- SHA256SUMS", "/usr/bin/cut -c 1-64)\" = %s" % digest, "chmod -R go-w,ugo-s",
                   "/python/bin/python3.13 -I -S -B ", "--expect-digest %s" % digest, "/incoming/%s" % digest):
        C.true("%s: provisioning lines contain %r" % (platform, needle), needle in text)
    if platform == "darwin":
        for needle in ("/usr/bin/ditto --noacl --noextattr --noqtn '/Users/op/wf bundle' ", "/bin/chmod -R -N ",
                       "/usr/bin/chflags -R 0 ", "/usr/bin/shasum -a 256 -c SHA256SUMS", "chown -R root:wheel"):
            C.true("darwin: %r" % needle, needle in text)
    else:
        for needle in ("/bin/cp -r --no-preserve=ownership,timestamps,xattr,context ", "/usr/bin/sha256sum -c SHA256SUMS", "chown -R root:root"):
            C.true("linux: %r" % needle, needle in text)
        # regression (CI run 48862751042): `--no-preserve=all` drops the mode, so the copied interpreter was not executable
        C.true("linux: the copy keeps the mode (no --no-preserve=all, no =mode)", "no-preserve=all" not in text and "mode" not in text.split("--no-preserve=")[1].split(" ")[0])
    C.true("%s: the inventory checks come before the install line" % platform, cmds[-1].split()[1].endswith("python3.13"))
    # the printed install line must be a valid `forge-node install` invocation (a missing required flag is a usage exit 2
    # in the provisioning window, discovered too late)
    from forgenode import cli as CLI
    import shlex as _sh
    argv = _sh.split(cmds[-1])
    C.check("%s: the install line runs forge-node.py from incoming/ with -I -S -B" % platform,
            (argv[2:5], argv[5].endswith("/wellforge/forge-node.py")), (["-I", "-S", "-B"], True))
    try:
        ns = CLI._parser().parse_args(argv[6:])
        parsed = (ns.cmd, ns.digest, ns.canary_image)
    except CLI._Usage as e:
        parsed = "usage: %s" % e
    C.check("%s: the install line parses with the CLI's own parser (no canary: A13)" % platform, parsed, ("install", digest, None))
C.raises_exc("a malformed digest is refused", ValueError, lambda: I.provisioning_commands(L.Layout("darwin"), digest="x", bundle_src="/b"))

# The B1 check lines themselves, run (without sudo: read-only system tools) on a staged incoming copy.
stage_lay = L.Layout(sys.platform if sys.platform in L.PLATFORMS else "linux", root=os.path.join(ROOT, "b1"))
inc = os.path.join(stage_lay.incoming_dir, digest)
os.makedirs(stage_lay.incoming_dir)
shutil.copytree(bdir, inc, symlinks=True)
checks = [c[len("/usr/bin/sudo "):] for c in I.provisioning_commands(stage_lay, digest=digest, bundle_src=bdir)
          if c.startswith("/usr/bin/sudo /bin/sh -c 'cd ")]


def b1_passes():
    return all(subprocess.run(["/bin/sh", "-c", c], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin"}).returncode == 0
               for c in checks)


if os.path.exists(I.SHASUM_BIN[stage_lay.platform]):
    C.check("the B1 check lines are the five inventory/hash/digest checks", len(checks), 5)
    C.true("the B1 checks pass on the intact copy", b1_passes())
    for desc, act, undo in (
            ("an extra file", lambda: write(os.path.join(inc, "wellforge/evil.py"), b"x"), lambda: os.unlink(os.path.join(inc, "wellforge/evil.py"))),
            ("a nested SHA256SUMS", lambda: write(os.path.join(inc, "wellforge/SHA256SUMS"), b"x"), lambda: os.unlink(os.path.join(inc, "wellforge/SHA256SUMS"))),
            ("a symlink", lambda: os.symlink("x", os.path.join(inc, "wellforge/l")), lambda: os.unlink(os.path.join(inc, "wellforge/l"))),
            ("a FIFO", lambda: os.mkfifo(os.path.join(inc, "wellforge/f")), lambda: os.unlink(os.path.join(inc, "wellforge/f"))),
            ("a changed file", lambda: write(os.path.join(inc, "wellforge/forge-node.py"), b"evil"),
             lambda: write(os.path.join(inc, "wellforge/forge-node.py"), b"# forge-node\n", 0o755))):
        act()
        C.true("the B1 checks refuse %s" % desc, not b1_passes())
        undo()
    C.true("the B1 checks pass again once restored", b1_passes())
else:
    print("  SKIPPED: the B1 command run (no %s on this host)" % I.SHASUM_BIN[stage_lay.platform])

# ── the plan: pinned order (B8), operator in ops only ────────────────────────────────────────────────────
def compressed(steps):
    out = []
    for s in steps:
        k = s.kind + (":" + s.args["key"] if s.kind == "load_service" else "")
        k = "identity" if s.kind in ("ensure_group", "ensure_user", "add_member") else k
        if not out or out[-1] != k:
            out.append(k)
    return out


lay, bdir, digest, cfg = staged("plan-mac")
steps = I.plan(lay, bdir, cfg, operator=OPERATOR, ids=IDS, definitions=defs_for(lay))
C.check("macOS step order (B8), no canary: install stops once the runtime is up (A13)", compressed(steps),
        ["identity", "mkdir", "install_python", "install_lima", "install_release", "write_file", "create_lima_instance",
         "provision_node", "load_service:lima_plist"])
C.check("macOS step order (B8), with a canary: registration then the node service",
        compressed(I.plan(lay, bdir, cfg, operator=OPERATOR, ids=IDS, definitions=defs_for(lay), canary_image="sha256:" + "c" * 64)),
        ["identity", "mkdir", "install_python", "install_lima", "install_release", "write_file", "create_lima_instance",
         "provision_node", "load_service:lima_plist", "register_runtime", "load_service:node_plist"])
C.check("identity steps: service group, service user, ops group, operator into ops ONLY",
        [(s.kind, s.args.get("name") or s.args.get("group")) for s in steps[:4]],
        [("ensure_group", "_wellforge"), ("ensure_user", "_wellforge"), ("ensure_group", "_wellforge_ops"),
         ("add_member", "_wellforge_ops")])
C.check("exactly one membership, for the operator", [s.args for s in steps if s.kind == "add_member"],
        [{"group": "_wellforge_ops", "user": OPERATOR, "platform": "darwin"}])
prov = [s for s in steps if s.kind == "provision_node"][0].args
C.check("provision uses the STABLE interpreter path (B6), the layout's git and the Lima disk",
        (prov["interpreter"], prov["git"], prov["vm_disk"], prov["profile"]),
        (lay.python("3.13.18+20261208"), L.GIT["darwin"][0], lay.lima_home + "/wellforge-node/disk", "autonomous_isolated"))
C.check("provision ids come from the configuration, never node.json (B3)", (prov["service_uid"], prov["operator_uid"]), (401, 501))
C.raises("the plan refuses a configuration naming another release", "config_invalid",
         lambda: I.plan(lay, bdir, T.sample_config("darwin"), operator=OPERATOR, ids=IDS, definitions=defs_for(lay)))
C.raises("the plan refuses another operator", "config_invalid",
         lambda: I.plan(lay, bdir, cfg, operator="root", ids=IDS, definitions=defs_for(lay)))
C.raises("the plan refuses definitions that do not cover the layout", "service_definition_mismatch",
         lambda: I.plan(lay, bdir, cfg, operator=OPERATOR, ids=IDS, definitions={}))
# WF-008C G-C: a bundle without a file the installed node reads at runtime never installs, whatever its digest says
for n, (desc, omit, named) in enumerate([
        ("forge-state.py", "wellforge/forge-state.py", "wellforge/forge-state.py"),
        ("the plan schema", "config/workflows/plan-0.1.schema.json", "config/workflows/plan-0.1.schema.json"),
        ("the claude-code declaration", "wellforge/adapters/contract/declarations/claude-code.execution.json",
         "wellforge/adapters/contract/declarations/claude-code.execution.json"),
        ("a gate-runtime closure file (its pattern selects nothing)", "scripts/native-gate.py",
         "scripts/*.py (gate-runtime closure)"),
        ("the gate-runtime pin", BU.GATE_PINS, BU.GATE_PINS),
        ("the declared adapter module", HPB + "exec_mod/adapter.py",
         HPB + "exec_mod/adapter.py"),
        ("the adapter's contract binding", HPB + "execution.py",
         HPB + "execution.py"),
        ("the bundled PyYAML", BU.YAML_DIR + "/scanner.py", BU.YAML_DIR + "/scanner.py")]):
    glay, gbdir, gdigest, gcfg = staged("incomplete-%d" % n, omit=(omit,))
    C.check("G-C: the bundle lacking %s is still self-consistent (SHA256SUMS)" % desc, I.verify_bundle_dir(gbdir, gdigest), [])
    e = C.raises("G-C: install refuses a bundle lacking %s" % desc, "bundle_unverified",
                 lambda: I.install(glay, gbdir, gcfg, I.StagingExecutor(glay.root), operator=OPERATOR, ids=IDS,
                                   expect_digest=gdigest, definitions=defs_for(glay)))
    C.check("G-C: the refusal names what is missing (%s)" % desc, (e.detail.get("missing") if e else None), [named])
    C.check("G-C: nothing was installed (%s)" % desc, os.listdir(glay.root), [])
rendered = [s for s in I.plan(lay, bdir, cfg, operator=OPERATOR, ids=IDS) if s.kind == "write_file"]
from forgenode import services as SV  # noqa: E402
want_defs = SV.render(lay, cfg, python_version="3.13.18+20261208", lima_version="2.3.0")
C.check("without explicit definitions the plan writes services.render's", {s.args["path"]: s.args["content"] for s in rendered
                                                                          if s.args["path"] in want_defs}, want_defs)
C.true("steps describe themselves without content bytes", "<" in [s for s in steps if s.kind == "write_file"][0].describe())

lin, lbdir, ldigest, lcfg = staged("plan-linux", "linux")
lsteps = I.plan(lin, lbdir, lcfg, operator=OPERATOR, ids=IDS, definitions=defs_for(lin))
C.check("Linux step order (B8), no canary", compressed(lsteps),
        ["identity", "mkdir", "install_python", "install_release", "write_file", "copy_dmi", "provision_node",
         "enable_linger", "load_service:docker_user_unit"])
C.check("Linux step order (B8), with a canary",
        compressed(I.plan(lin, lbdir, lcfg, operator=OPERATOR, ids=IDS, definitions=defs_for(lin), canary_image="sha256:" + "c" * 64)),
        ["identity", "mkdir", "install_python", "install_release", "write_file", "copy_dmi", "provision_node",
         "enable_linger", "load_service:docker_user_unit", "register_runtime", "load_service:tmpfiles",
         "load_service:node_unit"])
C.raises("activation without a canary Id is refused", "config_invalid",
         lambda: I.activation_steps(lin, lcfg, {"python_version": "3.13.18+20261208"}, ids=IDS, canary_image="", authorized_by="t"))

# ── RealExecutor refuses unless root ────────────────────────────────────────────────────────────────────
if EUID != 0:
    C.raises("RealExecutor refuses a non-root caller", "not_root", lambda: I.RealExecutor())
else:
    print("  SKIPPED: RealExecutor non-root refusal (running as root)")

# ── staging install end to end, idempotent ──────────────────────────────────────────────────────────────
ex = I.StagingExecutor(lay.root, layers=FakeLayers())
out1 = I.install(lay, bdir, cfg, ex, operator=OPERATOR, ids=IDS, expect_digest=digest, definitions=defs_for(lay))
t1 = tree(lay.root)
C.check("first apply provisions the node", dict(out1)["provision_node"], "provisioned")
ex2 = I.StagingExecutor(lay.root, layers=FakeLayers())
out2 = I.apply(steps, ex2)
C.check("second apply: same tree (idempotent)", tree(lay.root), t1)
C.check("second apply: trees, node and files already there",
        sorted({o for k, o in out2 if k in ("install_python", "install_lima", "install_release", "write_file", "provision_node")}),
        ["exists"])
rec = N.load(lay.state_dir, owners={0, EUID}, allow_sticky=True).record
C.check("node.json: autonomous profile, configured ids, stable interpreter, VM layer recorded",
        (rec["profile"], rec["service_uid"], rec["operator_uid"], rec["interpreter"], rec["layers"]["vm"]["path"]),
        ("autonomous_isolated", 401, 501, lay.python("3.13.18+20261208"), lay.lima_home + "/wellforge-node/disk"))
C.true("install without a canary loads no node service",
       ["/bin/launchctl", "bootstrap", "system", lay.service_definitions["node_plist"]] not in [c for c, _u, _e in ex.commands])
out_reg = I.register(lay, cfg, ex, ids=IDS, canary_image="sha256:" + "c" * 64, authorized_by="test")
C.check("register-runtime: registration, then the node service", [k for k, _o in out_reg], ["register_runtime", "load_service"])
cmds = [c for c, _u, _e in ex.commands]
C.true("identity commands recorded, never run (dscl create of the service user)",
       ["/usr/bin/dscl", ".", "-create", "/Users/_wellforge", "UserShell", "/usr/bin/false"] in cmds)
lima_cmd = [(c, u, e) for c, u, e in ex.commands if c[1:2] == ["create"]][0]
C.check("limactl create runs as the service uid with the fixed environment (N8)",
        (lima_cmd[1], sorted(lima_cmd[2])), (401, ["HOME", "LIMA_HOME", "PATH"]))
C.check("limactl PATH is the Lima dir then system dirs only", lima_cmd[2]["PATH"],
        lay.lima_dir("2.3.0") + "/bin:/usr/bin:/bin:/usr/sbin:/sbin")
C.true("services are bootstrapped through launchctl", ["/bin/launchctl", "bootstrap", "system", lay.service_definitions["node_plist"]] in cmds)
reg = [c for c in cmds if "register" in c][0]
C.check("runtime registration: the stable interpreter, -I -S -B (no bytecode in the root-owned tree), as the service, trusted peer = service uid",
        (reg[:4], reg[reg.index("--trusted-peer") + 1]), ([lay.python("3.13.18+20261208"), "-I", "-S", "-B"], "401"))
C.check("installed file modes: interpreter 0755, module 0644, dirs 0755",
        (T.mode(lay.python("3.13.18+20261208")), T.mode(lay.python_home("3.13.18+20261208") + "/lib/python3.13/os.py"),
         T.mode(lay.release_dir(cfg["release_id"]) + "/wellforge")), (0o755, 0o644, 0o755))
C.check("the release carries its own SHA256SUMS", os.path.isfile(lay.release_dir(cfg["release_id"]) + "/SHA256SUMS"), True)
C.check("the python tree is outside the release (B6)", os.path.isdir(lay.release_dir(cfg["release_id"]) + "/python"), False)
C.check("deployment.json is the canonical configuration", open(lay.node_config, "rb").read(), I.CF.dumps(cfg))

# ── verify: clean, then each tamper class ───────────────────────────────────────────────────────────────
ACC = accounts_for(lay, cfg)


def v(**kw):
    kw.setdefault("accounts", ACC)
    return I.verify(lay, cfg, ids=IDS, closure_policy=policy(lay), definitions=defs_for(lay), **kw)


C.check("verify: a fresh staging install is clean", v(), [])
rel = lay.release_dir(cfg["release_id"])
pyh = lay.python_home("3.13.18+20261208")
TAMPER = [
    ("an operator-writable release file", lambda: os.chmod(rel + "/wellforge/forge-worker.py", 0o666),
     lambda: os.chmod(rel + "/wellforge/forge-worker.py", 0o644), {"mode", "group_other_writable"}),
    ("an extra .pth beside the stdlib", lambda: write(pyh + "/lib/python3.13/site-packages/evil.pth", b"import x\n"),
     lambda: os.unlink(pyh + "/lib/python3.13/site-packages/evil.pth"), {"extra_file"}),
    ("an extra .so not in SHA256SUMS", lambda: write(pyh + "/lib/python3.13/lib-dynload/evil.so", b"x"),
     lambda: os.unlink(pyh + "/lib/python3.13/lib-dynload/evil.so"), {"extra_file"}),
    ("an extra module in the release", lambda: write(rel + "/wellforge/forgenode/evil.py", b"x"),
     lambda: os.unlink(rel + "/wellforge/forgenode/evil.py"), {"extra_file"}),
    ("a symlink replacing a module", lambda: (os.rename(pyh + "/lib/python3.13/os.py", ROOT + "/os.py.bak"),
                                              os.symlink("/tmp/x", pyh + "/lib/python3.13/os.py")),
     lambda: (os.unlink(pyh + "/lib/python3.13/os.py"), os.rename(ROOT + "/os.py.bak", pyh + "/lib/python3.13/os.py")),
     {"symlink", "missing"}),
    ("a changed file", lambda: write(rel + "/wellforge/forge-worker.py", b"evil\n"),
     lambda: write(rel + "/wellforge/forge-worker.py", b"# forge-worker\n"), {"hash_mismatch"}),
    ("a writable parent directory", lambda: os.chmod(lay.releases_dir, 0o777), lambda: os.chmod(lay.releases_dir, 0o755),
     {"mode", "group_other_writable"}),
    ("a writable install root", lambda: os.chmod(lay.install_root, 0o775), lambda: os.chmod(lay.install_root, 0o755),
     {"mode", "group_other_writable"}),
    ("a wrong mode on state", lambda: os.chmod(lay.state_dir, 0o755), lambda: os.chmod(lay.state_dir, 0o700), {"mode"}),
    ("a wrong mode on ipc", lambda: os.chmod(lay.ipc_dir, 0o770), lambda: os.chmod(lay.ipc_dir, 0o750),
     {"mode", "group_other_writable"}),
    ("a changed definition", lambda: write(lay.service_definitions["node_plist"], b"evil"),
     lambda: write(lay.service_definitions["node_plist"], defs_for(lay)[lay.service_definitions["node_plist"]]), {"mismatch"}),
    ("a missing deployment config", lambda: os.rename(lay.node_config, ROOT + "/cfg.bak"),
     lambda: os.rename(ROOT + "/cfg.bak", lay.node_config), {"missing"}),
]
for desc, act, undo, want in TAMPER:
    act()
    got = reasons(v())
    C.true("verify catches %s (want %s, got %s)" % (desc, sorted(want), got), want <= set(got) and got)
    undo()
    C.check("verify clean again after undoing %s" % desc, v(), [])

# WF-008C G-C: a bundle that carries the harness's test doubles or conformance suites never installs
for n, rel_ in enumerate((HPB + "fake/exec_adapter.py", HPB + "conformance/runtime_suite.py")):
    flay, fbdir, fdigest, fcfg = staged("double-%d" % n, extra={rel_: b"# a test double\n"})
    e = C.raises("G-C: install refuses a bundle carrying %s" % rel_, "bundle_unverified",
                 lambda: I.install(flay, fbdir, fcfg, I.StagingExecutor(flay.root), operator=OPERATOR, ids=IDS,
                                   expect_digest=fdigest, definitions=defs_for(flay)))
    C.check("G-C: the refusal names it (%s)" % rel_, (e.detail.get("forbidden") if e else None), [rel_])
    C.check("G-C: nothing was installed (%s)" % rel_, os.listdir(flay.root), [])

# WF-008C G-C: verify re-checks the installed release's inventory against the runtime requirement (a release staged by a
# bundle.py that shipped less is reported, not only a tampered one)
_saved = BU.RUNTIME_FILES
BU.RUNTIME_FILES = _saved + ("config/workflows/compiled/native/spike.plan.json",)
got = v()
C.check("verify: a release lacking a runtime file is runtime_incomplete",
        [(f["reason"], f.get("missing")) for f in got], [("runtime_incomplete", ["config/workflows/compiled/native/spike.plan.json"])])
BU.RUNTIME_FILES = _saved
C.check("verify clean again with the real requirement", v(), [])
# ... and reports a test double found in an installed release's inventory
_orig_forbidden = BU.runtime_forbidden
BU.runtime_forbidden = lambda paths: ["%sfake/adapter.py" % HPB] if "wellforge/forge-worker.py" in paths else []
C.check("verify: a release carrying a test double is test_double_shipped", [f["reason"] for f in v()], ["test_double_shipped"])
BU.runtime_forbidden = _orig_forbidden
C.check("verify clean again", v(), [])
# ── WF-008C I1 / A1: the optional catalogue and the attempt-authorization records ───────────────────────
from forgenode import authorizations as AZ  # noqa: E402
C.check("A1: the authorizations directory is installed root 0755", (os.path.isdir(lay.authorizations_dir),
        T.mode(lay.authorizations_dir)), (True, 0o755))
C.check("I1: no catalogue is installed by default (optional, administrator-managed)", os.path.exists(lay.egress_catalogue), False)
write(lay.egress_catalogue, b'{"schema": "x"}\n', 0o644)
C.check("I1: a present catalogue with the right owner and mode is clean (content is doctor's, not verify's)", v(), [])
os.chmod(lay.egress_catalogue, 0o664)
C.check("I1: a group-writable catalogue is a finding", reasons(v()), ["group_other_writable", "mode"])
os.unlink(lay.egress_catalogue)
os.symlink(ROOT, lay.egress_catalogue)
C.true("I1: a symlinked catalogue is a finding", "kind" in reasons(v()) or "symlink" in reasons(v()))
os.unlink(lay.egress_catalogue)
C.check("I1: verify clean again with no catalogue", v(), [])
_rec = AZ.build(request_digest="a" * 64, procedure="native-execute", attempt_seq=1, egress_profile="anthropic",
                policy_digest="b" * 64, worker_image_id="sha256:" + "1" * 64, enforcement_image_id="sha256:" + "2" * 64,
                grants=[("ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY")], ttl_s=600, now=1_800_000_000, record_id="c" * 32)
_rpath, _ = AZ.write(lay.authorizations_dir, _rec, euid=0, root_ids=(EUID, EGID))
C.check("A1: a written record is clean under verify", v(), [])
os.chmod(_rpath, 0o664)
C.check("A1: a group-writable record is a finding", reasons(v()), ["mode"])
os.chmod(_rpath, 0o644)
write(lay.authorizations_dir + "/.cccc.tmp", b"x", 0o600)
C.check("A1: a stray temporary file is a finding", reasons(v()), ["unexpected_name"])
os.unlink(lay.authorizations_dir + "/.cccc.tmp")
os.symlink(_rpath, lay.authorizations_dir + "/" + "d" * 32 + ".json")
C.check("A1: a symlinked record is a finding", reasons(v()), ["kind"])
os.unlink(lay.authorizations_dir + "/" + "d" * 32 + ".json")
os.link(_rpath, ROOT + "/hardlink")
C.check("A1: a hard-linked record is a finding", reasons(v()), ["kind"])
os.unlink(ROOT + "/hardlink")
C.check("A1: verify clean again", v(), [])

C.check("verify catches an admin service identity", reasons(v(accounts=accounts_for(
    lay, cfg, groups=[ID.group("_wellforge", 401), ID.group("_wellforge_ops", 402, [OPERATOR]), ID.group("admin", 80, ["_wellforge"])]))),
    ["admin", "supplementary_groups"])
C.check("verify reports a configured release that is not installed", reasons(I.verify(
    lay, T.sample_config("darwin", release_id="2.80.0-" + "a" * 12), ids=IDS, closure_policy=policy(lay),
    definitions=defs_for(lay), accounts=ACC))[-1:], ["unreadable"])

# an installed tree that differs from the bundle is refused by a re-apply, never overwritten silently
write(rel + "/wellforge/forge-worker.py", b"evil\n")
C.raises("re-apply over a tampered release: install_unsafe", "install_unsafe", lambda: I.apply(steps, I.StagingExecutor(lay.root, layers=FakeLayers())))
write(rel + "/wellforge/forge-worker.py", b"# forge-worker\n")

# a planted symlink where a directory belongs is refused, never followed
sl = I.StagingExecutor(lay.root)
os.makedirs(ROOT + "/elsewhere")
os.symlink(ROOT + "/elsewhere", lay.root + "/planted")
C.raises("mkdir over a symlink: install_unsafe", "install_unsafe",
         lambda: sl.run(I.Step("mkdir", path=lay.root + "/planted", mode=0o700, owner="root", group="root", uid=EUID, gid=EGID)))
C.check("... and the link target was not touched", T.mode(ROOT + "/elsewhere"), 0o755)
C.raises("staging refuses a path outside its root", "install_unsafe",
         lambda: sl.run(I.Step("mkdir", path=ROOT + "/outside", mode=0o700, owner="root", group="root", uid=EUID, gid=EGID)))

# provisioning over an existing node.json with another interpreter is an interpreter change (B6)
args = dict(prov, interpreter="/other/python3.13")
C.raises("provision over a node pinned to another interpreter: schema_incompatible", "schema_incompatible",
         lambda: I.provision_or_match(args, reader=FakeLayers(), owners={0, EUID}, allow_sticky=True))
C.raises("provision over a node of another service uid: identity_conflict", "identity_conflict",
         lambda: I.provision_or_match(dict(prov, service_uid=999), reader=FakeLayers(), owners={0, EUID}, allow_sticky=True))

# ── identity conflict refused before anything is created ────────────────────────────────────────────────
clay, cbdir, cdigest, ccfg = staged("conflict")
bad = ID.Snapshot([ID.user("_wellforge", 401, 401, clay.home_dir, "/bin/zsh")], [ID.group("_wellforge", 401)])
csteps = I.plan(clay, cbdir, ccfg, operator=OPERATOR, ids=IDS, definitions=defs_for(clay))
C.raises("an existing service account with a login shell: identity_conflict", "identity_conflict",
         lambda: I.apply(csteps, I.StagingExecutor(clay.root, accounts=bad, layers=FakeLayers())))
C.check("... and nothing was installed", os.path.exists(clay.install_root), False)
match = accounts_for(clay, ccfg)
mex = I.StagingExecutor(clay.root, accounts=match, layers=FakeLayers())
mout = I.apply(csteps, mex)
C.check("matching existing identities are reused, nothing recorded for them (N12)",
        ([o for k, o in mout[:4]], [c for c, _u, _e in mex.commands if c[0] in (ID.DSCL, ID.DSEDITGROUP)]),
        (["exists"] * 4, []))

# regression (CI run 48872439490): `uninstall` removed the interpreter tree, then `import grp` failed (a C extension in lib-dynload)
C.true("grp and pwd are loaded by importing install (uninstall deletes the interpreter's lib-dynload mid-run)",
       "grp" in sys.modules and "pwd" in sys.modules)

# regression (CI run 48872439490): the service looks its runtime up in node.json; the registration only wrote the runtime's ledger
_rt_dir = os.path.join(lay.state_dir, "runtimes", "wellforge-node")
os.makedirs(_rt_dir, 0o700, exist_ok=True)
with open(os.path.join(_rt_dir, "runtime.json"), "w") as f:
    json.dump({"daemon_id": "DAEMON-1", "endpoint": "unix:///run/user/401/docker.sock"}, f)
C.check("record_runtime_in_node adds the registered runtime to node.json",
        I.record_runtime_in_node(lay.state_dir, "wellforge-node", owners={0, EUID}, allow_sticky=True), "recorded")
C.check("node.json then names the runtime with the ledger's daemon id and endpoint",
        [(r["runtime_id"], r["daemon_id"], r["endpoint"]) for r in N.load(lay.state_dir, owners={0, EUID}, allow_sticky=True).record["runtimes"]],
        [("wellforge-node", "DAEMON-1", "unix:///run/user/401/docker.sock")])
C.check("a second call is a no-op", I.record_runtime_in_node(lay.state_dir, "wellforge-node", owners={0, EUID}, allow_sticky=True), "exists")

# regression (CI run 48869776881): /sys/class/dmi/id/product_uuid reports st_size 4096 and holds 37 bytes; copy_dmi refused it
_tmpf = os.path.join(ROOT, "dmi-source")
with open(_tmpf, "w") as f:
    f.write("00000000-1111-4222-8333-444444444444\n")
_real_fstat = os.fstat
class _Big:
    def __init__(self, st):
        self.st_mode, self.st_size = st.st_mode, 4096
os.fstat = lambda fd: _Big(_real_fstat(fd))
try:
    C.check("a sysfs-style file (st_size 4096) with 37 real bytes is read when its size is not trusted",
            I._read_regular(_tmpf, 256, trust_size=False), b"00000000-1111-4222-8333-444444444444\n")
    C.raises("the default still refuses by st_size", "bundle_unverified", lambda: I._read_regular(_tmpf, 256))
finally:
    os.fstat = _real_fstat
with open(_tmpf, "w") as f:
    f.write("x" * 300)
C.raises("an untrusted size is still bounded by the bytes read", "bundle_unverified", lambda: I._read_regular(_tmpf, 256, trust_size=False))

# ── Linux staging install: tmpfiles creates the setgid ipc dir, DMI copy, verify clean ──────────────────
lex = I.StagingExecutor(lin.root, layers=FakeLayers(), dmi_uuid="12345678-1234-4123-8123-123456789abc")
CANARY = "sha256:" + "c" * 64             # one-shot install: the canary Id is already in the runtime (A13)
I.install(lin, lbdir, lcfg, lex, operator=OPERATOR, ids=IDS, expect_digest=ldigest, definitions=defs_for(lin),
          canary_image=CANARY)
lt = tree(lin.root)
I.apply(I.plan(lin, lbdir, lcfg, operator=OPERATOR, ids=IDS, definitions=defs_for(lin), canary_image=CANARY), I.StagingExecutor(lin.root, layers=FakeLayers(), dmi_uuid="12345678-1234-4123-8123-123456789abc"))
_us = I.uninstall_plan(lin, lcfg)
C.true("linux uninstall removes the tmpfiles-created IPC dir (it is not in any installed tree)",
       any(x.kind == "remove_path" and x.args["path"] == lin.ipc_dir for x in _us))
C.true("linux uninstall ends the user manager before removing the account (disable_linger precedes remove_user)",
       [x.kind for x in _us].index("disable_linger") < [x.kind for x in _us].index("remove_user"))
C.check("linux: second apply, same tree", tree(lin.root), lt)
C.check("linux: ipc 2750 from tmpfiles", T.mode(lin.ipc_dir), 0o2750)
C.check("linux: product_uuid 0444", T.mode(lin.product_uuid), 0o444)
lcmds = [c for c, _u, _e in lex.commands]
for want in (["/usr/sbin/useradd", "--system"], ["/usr/sbin/usermod", "-aG"], ["/usr/sbin/usermod", "--add-subuids"],
             ["/usr/bin/loginctl", "enable-linger"], ["/usr/bin/systemctl", "enable"]):
    C.true("linux records %s" % " ".join(want), any(c[:len(want)] == want for c in lcmds))
C.check("linux: verify clean", I.verify(lin, lcfg, ids=IDS, closure_policy=policy(lin), definitions=defs_for(lin),
                                        accounts=accounts_for(lin, lcfg)), [])
os.chmod(lin.ipc_dir, 0o750)
C.check("linux: ipc without the setgid bit is a finding", reasons(I.verify(lin, lcfg, ids=IDS, closure_policy=policy(lin),
                                                                           definitions=defs_for(lin), accounts=accounts_for(lin, lcfg))), ["mode"])
os.chmod(lin.ipc_dir, 0o2750)

# ── uninstall: state and configuration kept (N12) unless purged ─────────────────────────────────────────
ups = I.uninstall_plan(lay, cfg)
C.check("uninstall order: unload, delete the VM, remove definitions and trees, then identities",
        [s.kind for s in ups][:3] + [s.kind for s in ups][-3:],
        ["unload_service", "unload_service", "delete_lima_instance", "remove_user", "remove_group", "remove_group"])
uex = I.StagingExecutor(lay.root, accounts=ACC)
I.apply(ups, uex)
C.check("uninstall keeps state and deployment.json, removes releases and definitions",
        (os.path.isdir(lay.state_dir), os.path.isfile(lay.node_config), os.path.exists(lay.releases_dir),
         any(os.path.exists(p) for p in lay.service_definitions.values())), (True, True, False, False))
C.check("WF-008C A1: uninstall removes every attempt authorization (a reinstall never inherits one); I1: the catalogue, "
        "configuration like deployment.json, is not in the plan", (os.path.exists(lay.authorizations_dir),
        [s.args.get("path") for s in ups if s.kind == "remove_path" and s.args.get("path") == lay.egress_catalogue]),
        (False, []))
C.true("uninstall records the identity removal", ["/usr/bin/dscl", ".", "-delete", "/Users/_wellforge"] in [c for c, _u, _e in uex.commands])
pups = I.uninstall_plan(lay, cfg, purge_state=True)
C.check("purge starts with the quiescence check", pups[0].kind, "require_quiescent")
I.apply(pups, I.StagingExecutor(lay.root))
C.check("purge removes data, configuration and install root", (os.path.exists(lay.data_root), os.path.exists(lay.install_root)), (False, False))

# ── lifecycle: interpreter change, schema rule, releases kept ───────────────────────────────────────────
C.raises("an interpreter change is refused", "schema_incompatible", lambda: LC.check_interpreter("3.13.18+20261208", "3.13.19+20270101"))
e = None
try:
    LC.check_interpreter("3.13.18+20261208", "3.13.19+20270101")
except I.NodeError as x:
    e = x
C.check("... with reason interpreter_change", e and e.detail.get("reason"), "interpreter_change")
C.check("same interpreter passes", LC.check_interpreter("3.13.18+20261208", "3.13.18+20261208"), None)
C.raises("rollback below the store's schema is refused", "schema_incompatible", lambda: LC.check_schema(1, 2))
C.check("same or newer schema passes", (LC.check_schema(2, 2), LC.check_schema(3, 2)), (None, None))
C.check("at most two releases are kept", LC.retained_releases(["a", "b", "c", "d"], "d", "c"), (["d", "c"], ["a", "b"]))
C.check("a first install keeps one", LC.retained_releases(["a", "d"], "d"), (["d"], ["a"]))

# ── lifecycle on REAL WF-007 stores ─────────────────────────────────────────────────────────────────────
if sqlite3.sqlite_version_info < (3, 51, 3):
    print("  SKIPPED: WF-007 store fixtures need SQLite >= 3.51.3 (this Python links %s); run with .venv/bin/python"
          % sqlite3.sqlite_version)
else:
    import forgerun_testlib as RT
    from forgerun import migrations

    def reason_of(fn):
        try:
            fn()
        except I.NodeError as x:
            return x.code, x.detail.get("reason"), x.detail.get("counts")
        return None

    def listing(d):
        return sorted((n, os.lstat(os.path.join(d, n)).st_size, os.lstat(os.path.join(d, n)).st_mtime_ns) for n in os.listdir(d))

    W = RT.World(ROOT, "q-fresh")
    W.task()
    W.s.close()
    p = os.path.join(W.repo, ".git", "wellforge", "run-state", "runstate.sqlite3")
    C.check("a store with a pending task is not quiescent (every task terminal)", reason_of(
        lambda: LC.check_quiescent(ROOT, store_paths=[p], now=W.clock.now()))[:2], ("not_quiescent", "open_tasks"))

    W = RT.World(ROOT, "q-attempt")
    k = W.lease()
    W.s.close()
    p = os.path.join(W.repo, ".git", "wellforge", "run-state", "runstate.sqlite3")
    before = (listing(os.path.dirname(p))[0], open(p, "rb").read())
    r = reason_of(lambda: LC.check_quiescent(ROOT, store_paths=[p], now=W.clock.now()))
    C.check("an open attempt with a held lease: not_quiescent", r[:2], ("not_quiescent", "open_attempts"))
    C.check("... counting the attempt, the held lease and the task", sorted(r[2]), ["attempts", "leases", "tasks"])
    C.check("the read-only check wrote nothing to the database (no migration, no checkpoint)",
            (listing(os.path.dirname(p))[0], open(p, "rb").read()), before)
    side = [n for n in os.listdir(os.path.dirname(p)) if n != "runstate.sqlite3"]
    C.true("SQLite's side files (if any) keep the store's owner-only mode, and the WAL holds nothing",
           all(T.mode(os.path.join(os.path.dirname(p), n)) == T.mode(p) == 0o600 for n in side)
           and all(os.path.getsize(os.path.join(os.path.dirname(p), n)) == 0 for n in side if n.endswith("-wal")))

    # held lease alone: a running task whose lease evidence is incomplete stays active (WF-007's own rule)
    W = RT.World(ROOT, "q-done")
    k = W.lease()
    W.raw_binding(k["attempt_id"])
    raw = W.raw()
    c_ob = RT.ob_insert(raw, k, "obl-c")["obligation_id"]
    v_ob = RT.ob_insert(raw, k, "obl-v", kind="volume")["obligation_id"]
    raw.execute("UPDATE resource_obligations SET state = 'never_created', revision = revision + 1 WHERE obligation_id = ?", (c_ob,))
    raw.execute("UPDATE resource_obligations SET state = 'quarantined', revision = revision + 1 WHERE obligation_id = ?", (v_ob,))
    raw.close()
    W.s.complete(request_id=W.rid(), task_id=k["task_id"], holder="w", token=k["token"], outcome="succeeded")
    W.s.close()
    p = os.path.join(W.repo, ".git", "wellforge", "run-state", "runstate.sqlite3")
    C.check("a terminal attempt with a quarantined (non-terminal) obligation: not_quiescent", reason_of(
        lambda: LC.check_quiescent(ROOT, store_paths=[p], now=W.clock.now()))[:2], ("not_quiescent", "open_obligations"))
    raw = sqlite3.connect(p, isolation_level=None)
    raw.execute("UPDATE resource_obligations SET state = 'never_created', barrier_ref = 'b-1', revision = revision + 1 "
                "WHERE obligation_id = ?", (v_ob,))
    raw.close()
    C.check("never_created obligations count as terminal: quiescent", LC.check_quiescent(ROOT, store_paths=[p], now=W.clock.now()),
            {p: migrations.SCHEMA_VERSION})
    C.check("store_user_version reads the WF-007 SCHEMA_VERSION", LC.store_user_version(p), migrations.SCHEMA_VERSION)
    C.raises("rollback to a release below the store schema: schema_incompatible", "schema_incompatible",
             lambda: LC.check_quiescent(ROOT, store_paths=[p], now=W.clock.now(), target_schema=migrations.SCHEMA_VERSION - 1))

    # `unused` (a tombstone's terminal state) is terminal too
    W2 = RT.World(ROOT, "q-unused")
    k2 = W2.lease()
    W2.raw_binding(k2["attempt_id"])
    raw = W2.raw()
    g = RT.ob_insert(raw, k2, "obl-g")["obligation_id"]
    raw.execute("UPDATE resource_obligations SET state = 'never_created', revision = revision + 1 WHERE obligation_id = ?", (g,))
    raw.close()
    W2.s.complete(request_id=W2.rid(), task_id=k2["task_id"], holder="w", token=k2["token"], outcome="succeeded")
    W2.raw_seal(k2["attempt_id"])
    raw = W2.raw()
    t_ob = RT.ob_insert(raw, k2, "obl-t", kind="tombstone", guards=g)["obligation_id"]
    p2 = os.path.join(W2.repo, ".git", "wellforge", "run-state", "runstate.sqlite3")
    C.check("an open tombstone: not_quiescent", reason_of(lambda: LC.check_quiescent(ROOT, store_paths=[p2], now=W2.clock.now()))[:2],
            ("not_quiescent", "open_obligations"))
    # the evidence marker the schema requires of `unused` (what obligations.observe writes for tombstone_unused)
    raw.execute("UPDATE resource_obligations SET state = 'unused', revision = revision + 1, evidence = ? WHERE obligation_id = ?",
                ('{"finding":["tombstone_unused",{"basis":"create_never_sent"}]}', t_ob))
    raw.close()
    W2.s.close()
    C.check("an unused tombstone counts as terminal: quiescent", sorted(LC.check_quiescent(ROOT, store_paths=[p2], now=W2.clock.now())), [p2])
    from forgerun import lifecycle as FL
    C.true("unused and never_created are WF-007 terminal obligation states", {"unused", "never_created"} <= FL.OB_TERMINAL)

    # the scheduler lock: held -> not_quiescent; Quiescence holds it in a child until released
    st = os.path.join(ROOT, "lockstate")
    os.makedirs(st, 0o700)
    with LC.sched_lock(st):
        C.check("a held sched.lock: not_quiescent lock_held", reason_of(lambda: LC.Quiescence(EUID, EGID, st, store_paths=[p]).__enter__())[:2],
                ("not_quiescent", "lock_held"))
    with LC.Quiescence(EUID, EGID, st, store_paths=[p], now=W.clock.now(), target_schema=migrations.SCHEMA_VERSION) as q:
        C.check("Quiescence reports the store versions", q.versions, {p: migrations.SCHEMA_VERSION})
        C.check("while held, nobody else takes sched.lock", reason_of(lambda: LC.sched_lock(st).__enter__())[:2],
                ("not_quiescent", "lock_held"))
    with LC.sched_lock(st):
        C.true("released after the swap", True)
    C.check("Quiescence refuses a non-quiescent store from the child", reason_of(
        lambda: LC.Quiescence(EUID, EGID, st, store_paths=[os.path.join(ROOT, "q-attempt", ".git", "wellforge", "run-state",
                                                                            "runstate.sqlite3")]).__enter__())[:2],
        ("not_quiescent", "open_attempts"))
    if EUID != 0:
        C.raises("a non-root caller cannot act as another uid", "not_root", lambda: LC.call_as_service(EUID + 1, EGID, lambda: 1))
    C.check("call_as_service returns the child's value", LC.call_as_service(EUID, EGID, lambda: 42), 42)

    # store discovery: WF-009's run repository under the state directory, through forgerun.location
    sd = os.path.join(ROOT, "state-discovery")
    os.makedirs(sd, 0o700)
    C.check("no run repository: no store", LC.store_paths(sd), [])
    RT.git(sd, "init", "-q", "--bare", "repo.git")
    from forgerun import Store
    Store.open(os.path.join(sd, "repo.git")).close()
    C.check("the run repository's store is found", LC.store_paths(sd),
            [os.path.join(os.path.realpath(sd), "repo.git", "wellforge", "run-state", "runstate.sqlite3")])

# ── A16: lifecycle.drop_to through the shared drop, and the child's failure is never silent ─────────────
import signal  # noqa: E402
from forgenode import privdrop as PD  # noqa: E402
from forgenode.errors import NodeError  # noqa: E402


class HostSeams:
    """The macOS host after setgroups([])/setgid/setuid as D4 observed it: os.getgroups() (directory) would answer
    [12,61,100,309,701]; the process credential holds `kernel`; setuid(0) -> EPERM unless `setuid0` says otherwise."""
    def __init__(self, kernel=(309,), setuid0="eperm"):
        self.kernel, self.setuid0, self.uid, self.gid = kernel, setuid0, 0, 0

    def prepare_groups(self):
        if self.kernel == "prepare_fails":
            raise PD.Unverifiable("libSystem getgroups unavailable: fake")

    def setgroups(self, g):
        if self.kernel == "prepare_fails":
            raise AssertionError("an identity call after a failed preparation")

    def setgid(self, g):
        self.gid = g

    def setuid(self, u):
        if u == 0 and self.uid != 0 and self.setuid0 == "eperm":
            raise OSError(errno.EPERM, "Operation not permitted")
        self.uid = u

    def getuid(self):
        return self.uid

    geteuid = getuid

    def getgid(self):
        return self.gid

    getegid = getgid

    def kernel_groups(self):
        if self.kernel is None:
            raise PD.Unverifiable("fake")
        return sorted(self.kernel)


def as_root_with(seams, fn):
    """fn() with lifecycle seeing euid 0 and the drop going through `seams` (no real identity change)."""
    saved = (os.geteuid, PD.REAL)
    os.geteuid, PD.REAL = (lambda: 0), seams
    try:
        return fn()
    finally:
        os.geteuid, PD.REAL = saved


import errno  # noqa: E402

C.check("A16 lifecycle host regression (D4): the forked child drops and returns its value",
        as_root_with(HostSeams(), lambda: LC.call_as_service(309, 309, lambda: "provisioned")), "provisioned")
e = C.raises("A16 lifecycle: an unexpected credential group is identity_conflict, not a silent exit", "identity_conflict",
             lambda: as_root_with(HostSeams(kernel=(309, 80)), lambda: LC.call_as_service(309, 309, lambda: "ran")))
C.check("A16 lifecycle: the detail names the condition, the safe ids, the groups and the child's exit",
        e and e.detail, {"uid": 309, "gid": 309, "ids": [309, 309, 309, 309], "groups": [80, 309],
                         "reason": "groups_after_drop", "child": {"exit_status": 1}})
e = C.raises("A16 lifecycle: unreadable credential groups fail closed", "identity_conflict",
             lambda: as_root_with(HostSeams(kernel=None), lambda: LC.call_as_service(309, 309, lambda: "ran")))
C.check("A16 lifecycle: unverifiable reason", e and e.detail.get("reason"), "groups_unverifiable")
e = C.raises("A16 lifecycle: a binding that cannot be prepared refuses before any identity call", "identity_conflict",
             lambda: as_root_with(HostSeams(kernel="prepare_fails"), lambda: LC.call_as_service(309, 309, lambda: "ran")))
C.check("... before the drop, with the safe message and the child's exit",
        e and (e.detail.get("reason"), e.detail.get("stage"), e.detail.get("why"), e.detail.get("child")),
        ("groups_unverifiable", "before_drop", "libSystem getgroups unavailable: fake", {"exit_status": 1}))
e = C.raises("A16 lifecycle: setuid(0) regained is refused", "identity_conflict",
             lambda: as_root_with(HostSeams(setuid0="succeeds"), lambda: LC.call_as_service(309, 309, lambda: "ran")))
C.check("A16 lifecycle: root-regain reason", e and e.detail.get("reason"), "setuid_root_succeeded")
e = C.raises("A16 lifecycle: in-process drop_to raises (never continues)", "identity_conflict",
             lambda: as_root_with(HostSeams(kernel=(309, 701)), lambda: LC.drop_to(309, 309)))

e = C.raises("a child that exits without a result: install_unsafe", "install_unsafe",
             lambda: LC.call_as_service(EUID, EGID, lambda: os._exit(3)))
C.check("... with its exit status", e and e.detail, {"child": {"exit_status": 3}, "result": "missing"})
e = C.raises("a child killed by a signal: install_unsafe", "install_unsafe",
             lambda: LC.call_as_service(EUID, EGID, lambda: os.kill(os.getpid(), signal.SIGKILL)))
C.check("... with its signal", e and e.detail, {"child": {"signal": signal.SIGKILL}, "result": "missing"})
e = C.raises("a child's NodeError keeps its code", "identity_unverifiable", lambda: LC.call_as_service(
    EUID, EGID, lambda: (_ for _ in ()).throw(NodeError("identity_unverifiable", "m", "a", {"k": 1}))))
C.check("... and its detail, plus the child's exit", e and e.detail, {"k": 1, "child": {"exit_status": 1}})
for desc, res in (("empty", {}), ("unknown key", {"other": 1}), ("value and error", {"value": 1, "error": {}}),
                  ("error not an object", {"error": "x"}), ("error without a code", {"error": {"message": "m"}}),
                  ("not an object", [1])):
    C.raises("a malformed child result is a failure (%s)" % desc, "install_unsafe", lambda res=res: LC._raise(res, 0))
C.raises("a value followed by a non-zero exit is a failure", "install_unsafe", lambda: LC._raise({"value": 1}, 2 << 8))
C.check("a value and exit 0", LC._raise({"value": 1}, 0), 1)
e = C.raises("an unknown child code becomes install_unsafe with its cause", "install_unsafe",
             lambda: LC._raise({"error": {"code": "nope", "message": "m"}}, 1 << 8))
C.check("... cause kept", e and e.detail, {"cause": "nope", "child": {"exit_status": 1}})

# ── A16: call_as_service(prepare=...) runs before the drop; step 25 prepares only on macOS ─────────────
MARK = os.path.join(ROOT, "a16-identity-call")


class Recorded(HostSeams):
    def setgroups(self, g):                         # runs in the forked child: leaves a mark the parent can see
        open(MARK, "w").close()


def failing_prepare():
    raise NodeError("install_unsafe", "the layer readers are unavailable", "", {"why": "fake"})


e = C.raises("A16: a failing prepare is reported, before any identity call", "install_unsafe",
             lambda: as_root_with(Recorded(), lambda: LC.call_as_service(309, 309, lambda: "ran", prepare=failing_prepare)))
C.check("... and the child made no identity call", (e and e.detail.get("why"), os.path.exists(MARK)), ("fake", False))
as_root_with(Recorded(), lambda: LC.call_as_service(309, 309, lambda: "ran", prepare=lambda: None))
C.true("(control: the same child with a passing prepare does reach setgroups)", os.path.exists(MARK))
seen = []
_cas = LC.call_as_service
LC.call_as_service = lambda uid, gid, fn, prepare=None: seen.append((uid, gid, prepare)) or "provisioned"
try:
    I.provision_in_child({"service_uid": 309, "service_gid": 309}, platform="linux")
    I.provision_in_child({"service_uid": 309, "service_gid": 309}, platform="darwin")
finally:
    LC.call_as_service = _cas
C.check("A16: step 25 prepares nothing on Linux (unchanged) and exercises the macOS layer readers on darwin",
        seen, [(309, 309, None), (309, 309, I._exercise_darwin_layers)])
C.true("A16: the real executor's step 25 is that composition",
       "provision_in_child(args)" in __import__("inspect").getsource(I.RealExecutor._do_provision_node))

# ── A16: the step-25 child with nothing importable after the drop (root-only incoming/, as on the host) ───
def restricted(mode):
    work = os.path.realpath(os.path.join(ROOT, "a16-" + mode))
    os.makedirs(work, 0o700)
    r = subprocess.run([sys.executable, "-I", "-S", "-B", os.path.join(HERE, "forgenode_a16_restricted.py"),
                        os.path.dirname(HERE), mode, work], capture_output=True, text=True, timeout=120)
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {"stdout": r.stdout[-500:], "stderr": r.stderr[-1500:]}


res = restricted("lifecycle")
C.check("A16 precondition: the installer parent has not loaded ctypes (forgeworker.node it has), as traced on the host",
        res.get("parent_loaded"), {"ctypes": False, "forgeworker.node": True})
C.check("A16: the complete step-25 child (drop, verification, provision_or_match) succeeds with imports blocked "
        "after the drop", res.get("result"), "provisioned")
C.true("... and node.json is written", res.get("node_json") is True)

T.cleanup(ROOT)
C.done()
