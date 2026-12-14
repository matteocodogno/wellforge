#!/usr/bin/env python3
"""The node-deployment docs are pinned to the code (WF-008B T10, AC-12, plan §4 "generated from it and pinned by a test").

* `docs/NODE-PROVISIONING.md`: every block between `<!-- BEGIN generated:<name> -->` / `<!-- END ... -->` markers equals
  its rendering from `forgenode.install.provisioning_commands` / `forgenode.identity` (placeholders below). Regenerate
  with `python3 forgenode-docs.test.py --write`.
* `docs/NODE-DEPLOYMENT.md`: the limitation statements that must never silently disappear are present.
* The paths, labels and slot names the provisioning doc names exist in `forgenode.layout`.
"""
import os
import re
import shlex
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import forgenode_testlib as T  # noqa: E402

from forgenode import identity as ID  # noqa: E402
from forgenode import install as IN  # noqa: E402
from forgenode import layout as L  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
PROV = os.path.join(REPO, "docs", "NODE-PROVISIONING.md")
DEPLOY = os.path.join(REPO, "docs", "NODE-DEPLOYMENT.md")
ZERO = "0" * 64
PLACEHOLDERS = {"digest": "<DIGEST>", "bundle": "/Users/OPERATOR/wellforge-bundle", "operator": "OPERATOR",
                "authorized_by": "AUTHORIZED_BY", "svc_id": 309, "ops_id": 310}


def render(name):
    plat = name.split(":")[1]
    lay = L.Layout(plat)
    p = PLACEHOLDERS
    if name.startswith("provisioning:"):
        lines = [c.replace(ZERO, p["digest"]) for c in IN.provisioning_commands(
            lay, digest=ZERO, bundle_src=p["bundle"], operator=p["operator"], authorized_by=p["authorized_by"])]
    else:
        cmds = (ID.group_commands(plat, lay.service_user, p["svc_id"], "service")
                + ID.group_commands(plat, lay.ops_group, p["ops_id"], "ops")
                + ID.user_commands(plat, lay.service_user, p["svc_id"], p["svc_id"], lay.home_dir)
                + ID.member_commands(plat, lay.ops_group, p["operator"]))
        lines = ["/usr/bin/sudo " + " ".join(shlex.quote(a) for a in c) for c in cmds]
    return "```sh\n" + "\n".join(lines) + "\n```"


BLOCK = re.compile(r"(<!-- BEGIN generated:(?P<name>[a-z:]+) -->\n)(?P<body>.*?)(\n<!-- END generated:(?P=name) -->)", re.S)


def regenerate(text):
    return BLOCK.sub(lambda m: m.group(1) + render(m.group("name")) + m.group(4), text)


if __name__ == "__main__" and sys.argv[1:] == ["--write"]:
    src = open(PROV, encoding="utf-8").read()
    open(PROV, "w", encoding="utf-8").write(regenerate(src))
    print("regenerated", PROV)
    sys.exit(0)

C = T.Checker("forgenode-docs")
prov = open(PROV, encoding="utf-8").read()
names = [m.group("name") for m in BLOCK.finditer(prov)]
C.check("the provisioning doc has the macOS generated blocks", sorted(names), ["identities:darwin", "provisioning:darwin"])
for m in BLOCK.finditer(prov):
    C.check("generated block %s equals its rendering from the code (regenerate with --write)" % m.group("name"),
            m.group("body"), render(m.group("name")))

dar = L.Layout("darwin")
for needle in (dar.install_root, dar.incoming_dir, dar.node_config, dar.state_dir, dar.ipc_dir, dar.bootstrap_log_dir,
               dar.service_definitions["node_plist"], dar.service_definitions["lima_plist"], L.SERVICE_LABEL, L.LIMA_LABEL,
               L.LIMA_INSTANCE, L.KEYCHAIN_SERVICE, L.SYSTEM_KEYCHAIN, dar.service_user, dar.ops_group,
               "WELLFORGE_PROOF_TOKEN", "--purge-state"):
    C.true("the provisioning doc names %s" % needle, needle in prov)
C.true("the window installs only the synthetic slot", "--slot WELLFORGE_PROOF_TOKEN:proof:d2" in prov)
C.true("the slot purpose used in the doc passes the config rule",
       __import__("forgenode.config", fromlist=["x"])._PURPOSE.match("proof:d2") is not None)
for stmt in ("reboot or logout tests", "FileVault", "no plaintext", "If row 2 (caller isolation) fails",
             "never from the development clone", "WF-009"):
    C.true("the provisioning doc states: %s" % stmt, stmt in prov)

if os.path.exists(DEPLOY):
    dep = open(DEPLOY, encoding="utf-8").read()
    for stmt in ("not real-host evidence", "same identity", "WF-008C", "WF-009", "System keychain", "UNVERIFIED",
                 "exit 0", "75", "unrestricted", "no published worker image",
                 # A19/A20 (2026-12-12): the scope amendment and the kernel-credential check must not silently disappear
                 "deferred", "autonomous_deferred", "forgeworker/support.py", "kernel credentials",
                 "SupplementaryGroups=", "failed"):
        C.true("NODE-DEPLOYMENT.md states: %s" % stmt, stmt in dep)
    # WF-008C amendment (2026-12-14): the classic image store, its enforcement, the migration and the future requirement
    from forgenode import imagestore as IS
    for stmt in ("## Image store (WF-008C amendment of 2026-12-14)", "--config-file=/etc/wellforge/docker-daemon.json",
                 '"containerd-snapshotter": false', '"storage-driver": "overlay2"', "image_store_unsupported",
                 "image_store_migration_required", "runtime_image_store", "Docker Desktop", "containerd-aware image identity",
                 "not a portability assumption", "### Migrating an existing node", "into the classic store"):
        C.true("NODE-DEPLOYMENT.md states: %s" % stmt, stmt in dep)
    for i, step in enumerate(IS.MIGRATION_PROCEDURE):
        C.true("NODE-DEPLOYMENT.md carries migration step %d exactly as the refusal does" % (i + 1),
               "%d. %s" % (i + 1, step) in dep)
else:
    C.true("docs/NODE-DEPLOYMENT.md exists", False)

C.done()
